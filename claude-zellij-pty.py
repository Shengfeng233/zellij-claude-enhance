#!/usr/bin/env python3
"""PTY proxy for claude-zellij with an in-band Ctrl+Y reboot hotkey."""

from __future__ import annotations

import os
import pty
import re
import select
import signal
import fcntl
import subprocess
import sys
import termios
import time
import tty
from pathlib import Path


REBOOT_KEY = 0x19  # Ctrl+Y
# Claude needs about 0.8 s to shut down on SIGTERM.
KILL_GRACE = 3.0
EXIT_WAIT = 2.0
# Input held for a child that does not read (hung or stopped). Past this, new
# input is dropped; Ctrl+Y is still recognized.
MAX_PENDING_INPUT = 1 << 20

# Zellij (0.46+) sends keys in the kitty keyboard protocol (CSI u) to a pane
# whose program asked for it, so Ctrl+Y can arrive as ESC [ 121 ; 5 u instead
# of the raw byte. Same matching as ssh-zellij.
# Fields: key[:shifted[:base-layout key]][;modifiers[:event]][;text]. With a
# non-Latin layout, kitty flag 4 reports the base-layout key: Ctrl+Y on the Y
# key of a Russian layout arrives as ESC[1085::121;5u (issue #4).
CSI_U_RE = re.compile(
    rb"\x1b\[(?P<key>\d+)(?::(?P<shifted>\d*)(?::(?P<base>\d+))?)?"
    rb"(?:;(?P<mods>\d+)(?::(?P<event>\d))?)?(?:;[\d:]*)?u"
)
MODIFY_OTHER_KEYS_RE = re.compile(rb"\x1b\[27;(\d+);(\d+)~")
# Pop the kitty keyboard mode a killed Claude may have left pushed.
KITTY_KEYBOARD_POP = b"\x1b[<u"


def ctrl_only(modifiers: int) -> bool:
    # Kitty encodes modifiers as 1 + bits; caps lock (64) and num lock (128)
    # do not change which key was meant.
    return (modifiers - 1) & ~(64 | 128) == 4


def find_key(data: bytes, code: int) -> tuple[int, int] | None:
    """Locate Ctrl+<key> in terminal input; return its (start, end) or None."""
    hits = []
    raw = data.find(bytes([code]))
    if raw >= 0:
        hits.append((raw, raw + 1))
    point = ord(chr(code + 0x40).lower())
    for match in CSI_U_RE.finditer(data):
        modifiers = int(match["mods"] or 1)
        keys = (int(match["key"]), int(match["base"] or 0))
        # Only a press: a held key's repeats (event 2) would restart it again
        # and again, and a release (event 3) is not a new key press.
        if point in keys and ctrl_only(modifiers) and match["event"] in (None, b"1"):
            hits.append(match.span())
            break
    for match in MODIFY_OTHER_KEYS_RE.finditer(data):
        if int(match.group(2)) == point and ctrl_only(int(match.group(1))):
            hits.append(match.span())
            break
    return min(hits) if hits else None


def get_winsize(fd: int) -> bytes | None:
    try:
        return fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
    except OSError:
        return None


def apply_winsize(fd: int, winsize: bytes | None) -> None:
    if winsize is None:
        return
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except OSError:
        pass


MARKER_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
ANSI_ESCAPE = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]")
RESUME_HINT = re.compile(
    rb"Resume this session with:\s*claude\s+--resume\s+"
    rb"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})"
)


def marker_path(marker: str) -> Path | None:
    if not MARKER_RE.fullmatch(marker):
        return None
    return Path.home() / ".local/share/claude-zellij/markers" / marker


def record_tty(marker: str) -> None:
    """Name of the inner PTY's slave, for the watcher to find Claude by.

    A session switch that opens another folder's session can replace Claude
    with a new process that is no longer a child of the proxy; it still holds
    this PTY.
    """
    path = marker_path(marker)
    if path is None:
        return
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.with_name(path.name + ".tty").write_text(os.ttyname(0) + "\n")
    except OSError:
        pass


def resume_hint(output: bytes) -> str:
    """Session ID from the hint Claude prints on exit: it is always the current one."""
    found = RESUME_HINT.search(ANSI_ESCAPE.sub(b"", output))
    return found.group(1).decode() if found else ""


def remember_hint(marker: str, sid: str) -> None:
    """Store the ID Claude named on exit: the watcher may have missed a switch."""
    path = marker_path(marker)
    if path is None or not MARKER_RE.fullmatch(sid):
        return
    try:
        if path.read_text().strip() == sid:
            return
        path.write_text(sid + "\n")
    except OSError:
        pass


def parse_argv(argv: list[str]) -> tuple[str, str, list[str], list[str]]:
    if len(argv) < 4 or argv[0] != "--wrapper" or argv[2] != "--marker":
        raise SystemExit("usage: claude-zellij-pty.py --wrapper <path> --marker <id> [wrapper args...] -- <child cmd...>")

    wrapper = argv[1]
    marker = argv[3]
    remainder = argv[4:]
    if "--" not in remainder:
        raise SystemExit("missing -- separator")

    sep = remainder.index("--")
    wrapper_args = remainder[:sep]
    child_cmd = remainder[sep + 1 :]
    if not child_cmd:
        raise SystemExit("missing child command")
    return wrapper, marker, wrapper_args, child_cmd


def restore_tty(fd: int, attrs: list) -> None:
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
    except termios.error:
        pass


def wait_exit_code(pid: int) -> int:
    _, status = os.waitpid(pid, 0)
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 1


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
        except BlockingIOError:
            select.select([], [fd], [])
            continue
        view = view[written:]


def read_master(master_fd: int) -> bytes | None:
    """Output of the child: None if there is none yet, b"" once the PTY is closed."""
    try:
        return os.read(master_fd, 65536)
    except BlockingIOError:
        return None
    except OSError:  # EIO: every slave descriptor is closed
        return b""


def flush_input(master_fd: int, pending: bytearray) -> None:
    """Write queued input to the child as far as its PTY takes it, without blocking.

    The input queue of a macOS PTY holds about 1 KB. A blocking write that waits
    for the child to read stops this loop from reading the child's output, and
    a child that waits for its output to be read (tcsetattr TCSADRAIN when it
    leaves raw mode, see terminate_child) never reads again.
    """
    while pending:
        try:
            written = os.write(master_fd, pending)
        except BlockingIOError:
            return
        except OSError:
            pending.clear()
            return
        del pending[:written]


def terminate_child(pid: int, master_fd: int, stdout_fd: int) -> None:
    """SIGTERM the child, SIGKILL its process group after KILL_GRACE.

    Keep relaying its output meanwhile. On SIGTERM Claude writes the sequences
    that restore the terminal and leaves raw mode with tcsetattr(TCSADRAIN). On
    macOS that call, and the close of the terminal when the session leader
    exits (even after SIGKILL), block until the master side has read every
    byte; Linux returns at once. A plain waitpid() here waits forever on macOS,
    with the pane frozen and Ctrl+Y doing nothing.
    """
    for sig in (signal.SIGCONT, signal.SIGTERM):  # SIGCONT: a stopped child
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            break
    deadline = time.monotonic() + KILL_GRACE
    killed = False
    master_open = True
    while True:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if done:
            return
        now = time.monotonic()
        if now >= deadline:
            if killed:
                return  # never hang the pane on a child that will not go
            killed = True
            deadline = now + EXIT_WAIT
            try:
                os.killpg(pid, signal.SIGKILL)  # pty.fork: the child leads its own group
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        if master_open and select.select([master_fd], [], [], 0.05)[0]:
            output = read_master(master_fd)
            if output:
                write_all(stdout_fd, output)
            elif output == b"":
                master_open = False
        elif not master_open:
            time.sleep(0.05)


def clear_zellij_pane() -> None:
    if "ZELLIJ" not in os.environ:
        return
    try:
        subprocess.run(
            ["zellij", "action", "clear"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pass


def main() -> int:
    wrapper, marker, wrapper_args, child_cmd = parse_argv(sys.argv[1:])

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_tty = termios.tcgetattr(stdin_fd)
    pending_resize = False

    def handle_sigwinch(_signum: int, _frame: object) -> None:
        nonlocal pending_resize
        pending_resize = True

    pid, master_fd = pty.fork()
    if pid == 0:
        record_tty(marker)
        os.execvp(child_cmd[0], child_cmd)

    signal.signal(signal.SIGWINCH, handle_sigwinch)
    apply_winsize(master_fd, get_winsize(stdin_fd))
    tty.setraw(stdin_fd)
    os.set_blocking(master_fd, False)
    pending = bytearray()  # input the child has not taken yet
    tail = b""

    try:
        while True:
            if pending_resize:
                pending_resize = False
                winsize = get_winsize(stdin_fd)
                apply_winsize(master_fd, winsize)
                try:
                    os.kill(pid, signal.SIGWINCH)
                except ProcessLookupError:
                    pass

            writers = [master_fd] if pending else []
            readable, _, _ = select.select([stdin_fd, master_fd], writers, [], 0.25)

            if stdin_fd in readable:
                data = os.read(stdin_fd, 1024)
                if not data:
                    terminate_child(pid, master_fd, stdout_fd)
                    return 0

                reboot_key = find_key(data, REBOOT_KEY)
                if reboot_key is not None:
                    pending += data[: reboot_key[0]]
                    flush_input(master_fd, pending)
                    terminate_child(pid, master_fd, stdout_fd)
                    restore_tty(stdin_fd, old_tty)
                    clear_zellij_pane()
                    os.write(stdout_fd, KITTY_KEYBOARD_POP)
                    os.write(stdout_fd, b"\r\n[claude-zellij] rebooting current Claude session...\r\n")
                    os.execv(wrapper, [wrapper, "--zellij-marker", marker, *wrapper_args])

                if len(pending) < MAX_PENDING_INPUT:
                    pending += data

            flush_input(master_fd, pending)

            if master_fd in readable:
                output = read_master(master_fd)
                if output == b"":
                    remember_hint(marker, resume_hint(tail))
                    return wait_exit_code(pid)
                if output:
                    write_all(stdout_fd, output)
                    tail = (tail + output)[-65536:]
    finally:
        restore_tty(stdin_fd, old_tty)
        try:
            os.close(master_fd)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
