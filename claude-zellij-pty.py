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
import tty


REBOOT_KEY = 0x19  # Ctrl+Y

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


def terminate_child(pid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        try:
            os.waitpid(pid, 0)
            return
        except ChildProcessError:
            return
        except InterruptedError:
            continue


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
        os.execvp(child_cmd[0], child_cmd)

    signal.signal(signal.SIGWINCH, handle_sigwinch)
    apply_winsize(master_fd, get_winsize(stdin_fd))
    tty.setraw(stdin_fd)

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

            readable, _, _ = select.select([stdin_fd, master_fd], [], [], 0.25)
            if not readable:
                continue

            if stdin_fd in readable:
                data = os.read(stdin_fd, 1024)
                if not data:
                    terminate_child(pid)
                    return 0

                reboot_key = find_key(data, REBOOT_KEY)
                if reboot_key is not None:
                    prefix = data[: reboot_key[0]]
                    if prefix:
                        os.write(master_fd, prefix)
                    terminate_child(pid)
                    restore_tty(stdin_fd, old_tty)
                    clear_zellij_pane()
                    os.write(stdout_fd, KITTY_KEYBOARD_POP)
                    os.write(stdout_fd, b"\r\n[claude-zellij] rebooting current Claude session...\r\n")
                    os.execv(wrapper, [wrapper, "--zellij-marker", marker, *wrapper_args])

                os.write(master_fd, data)

            if master_fd in readable:
                try:
                    output = os.read(master_fd, 4096)
                except OSError:
                    output = b""

                if not output:
                    return wait_exit_code(pid)

                os.write(stdout_fd, output)
    finally:
        restore_tty(stdin_fd, old_tty)
        try:
            os.close(master_fd)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
