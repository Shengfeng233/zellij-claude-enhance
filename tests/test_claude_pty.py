"""Ctrl+Y handling of the claude-zellij PTY proxy.

Zellij 0.46 delivers Ctrl+Y as ESC [ 121 ; 5 u once the pane's program enables
the kitty keyboard protocol (0.45 sent the raw byte), so the proxy has to
recognize both.
"""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import pty
import select
import signal
import sys
import tempfile
import time
import unittest

TOOL = Path(__file__).resolve().parents[1] / "claude-zellij-pty.py"
_loader = SourceFileLoader("claude_zellij_pty", str(TOOL))
proxy = module_from_spec(spec_from_loader("claude_zellij_pty", _loader))
_loader.exec_module(proxy)


class KeyTests(unittest.TestCase):
    def test_key_encodings(self):
        find = proxy.find_key
        self.assertEqual(find(b"ab\x19cd", 0x19), (2, 3))
        self.assertEqual(find(b"ab\x1b[121;5u", 0x19), (2, 10))  # kitty keyboard protocol
        self.assertEqual(find(b"\x1b[121;69u", 0x19), (0, 9))  # with caps lock
        self.assertEqual(find(b"\x1b[121;5:1u", 0x19), (0, 10))  # press event
        # Russian layout, kitty flag 4 reports the base-layout key (issue #4)
        self.assertEqual(find(b"\x1b[1085::121;5u", 0x19), (0, 14))
        self.assertEqual(find(b"\x1b[1085:1053:121;5u", 0x19), (0, 18))
        self.assertIsNone(find(b"\x1b[1085::121u", 0x19))  # no Ctrl
        self.assertIsNone(find(b"\x1b[121;5:2u", 0x19))  # key repeat
        self.assertIsNone(find(b"\x1b[121;6u", 0x19))  # Ctrl+Shift+Y
        self.assertIsNone(find(b"\x1b[121;3u", 0x19))  # Alt+Y
        self.assertEqual(find(b"\x1b[27;5;121~", 0x19), (0, 11))  # xterm modifyOtherKeys
        self.assertIsNone(find(b"\x1b[121;5:3u", 0x19))  # key release
        self.assertIsNone(find(b"\x1b[121;7u", 0x19))  # Ctrl+Alt+Y
        self.assertIsNone(find(b"\x1b[121u", 0x19))  # plain y
        self.assertIsNone(find(b"y", 0x19))


# Shuts down like Claude on SIGTERM: writes the sequences that restore the
# terminal, then leaves raw mode with tcsetattr(TCSADRAIN). On macOS that call
# (and the close of the terminal at exit) waits until the proxy has read them.
CLAUDE_LIKE_CHILD = r'''
import os, signal, sys, termios, tty
def shutdown(*_):
    os.write(1, b"\x1b[?1049l\x1b[?2004l\x1b[>4m" * 20)
    termios.tcsetattr(0, termios.TCSADRAIN, saved)
    sys.exit(143)
saved = termios.tcgetattr(0)
tty.setraw(0)
signal.signal(signal.SIGTERM, shutdown)
os.write(1, b"READY\r\n")
while True:
    os.read(0, 1024)
'''

# Busy, hung or "suspended" (Ctrl+Z): in raw mode but not reading its input.
# Still writes output. Dies at once on SIGTERM.
DEAF_CHILD = r'''
import os, time, tty
tty.setraw(0)
os.write(1, b"READY\r\n")
time.sleep(2)
for i in range(200):
    os.write(1, b"tick %d\r\n" % i)
time.sleep(60)
'''

class RebootTests(unittest.TestCase):
    def run_proxy(self, key, child=("sleep", "30"), before=b"", from_wrapper=True):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "wrapper-args"
            wrapper = Path(tmp) / "wrapper"
            wrapper.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {record}\n')
            wrapper.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")}
            pid, fd = pty.fork()
            if pid == 0:
                if from_wrapper:  # what claude-zellij exports before its exec
                    env["CLAUDE_ZELLIJ_PROXY_PID"] = str(os.getpid())
                os.execve(
                    "/usr/bin/env",
                    ["env", "python3", str(TOOL), "--wrapper", str(wrapper), "--marker", "M",
                     "--model", "x", "--", *child],
                    env,
                )
            try:
                time.sleep(1.0)
                os.set_blocking(fd, False)
                # Input the child never reads first; then the key. The proxy
                # must keep reading its stdin, or the key is never seen.
                stream = before + key
                deadline = time.monotonic() + 5
                while stream and time.monotonic() < deadline:
                    try:
                        stream = stream[os.write(fd, stream[:256]):]
                    except BlockingIOError:
                        pass
                    try:
                        os.read(fd, 4096)
                    except (BlockingIOError, OSError):
                        time.sleep(0.01)
                os.set_blocking(fd, True)
                deadline = time.monotonic() + 8
                while not record.exists() and time.monotonic() < deadline:
                    if select.select([fd], [], [], 0.1)[0]:
                        try:
                            os.read(fd, 4096)
                        except OSError:
                            break
                return record.read_text().split() if record.exists() else None
            finally:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                # Close first: on macOS a process exits only once its unread
                # terminal output is read or discarded.
                os.close(fd)
                os.waitpid(pid, 0)

    def test_proxy_not_started_by_the_wrapper_hands_over_to_it(self):
        # A restored pane that saved the proxy's command line: no watcher was
        # started for it, so it must not run the saved "claude --resume".
        self.assertEqual(self.run_proxy(b"", from_wrapper=False),
                         ["--zellij-marker", "M", "--model", "x"])

    def test_raw_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x19"), ["--zellij-marker", "M", "--model", "x"])

    def test_non_latin_layout_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x1b[1085::121;5u"), ["--zellij-marker", "M", "--model", "x"])

    def test_kitty_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x1b[121;5u"), ["--zellij-marker", "M", "--model", "x"])

    def test_reboots_child_that_drains_its_output_on_exit(self):
        # Froze the pane on macOS: the proxy sat in waitpid() while the child
        # waited for the proxy to read its last output.
        child = (sys.executable, "-c", CLAUDE_LIKE_CHILD)
        self.assertEqual(self.run_proxy(b"\x1b[121;5u", child), ["--zellij-marker", "M", "--model", "x"])

    def test_reboots_child_that_stopped_reading_input(self):
        # A macOS PTY holds about 1 KB of unread input. A blocking write of more
        # stalled the proxy, which then never read the Ctrl+Y behind it.
        child = (sys.executable, "-c", DEAF_CHILD)
        mouse = b"\x1b[<35;40;12M" * 400
        self.assertEqual(self.run_proxy(b"\x19", child, before=mouse), ["--zellij-marker", "M", "--model", "x"])

    def test_child_output_keeps_flowing_while_input_is_backed_up(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")}
        pid, fd = pty.fork()
        if pid == 0:
            env["CLAUDE_ZELLIJ_PROXY_PID"] = str(os.getpid())
            os.execve("/usr/bin/env", ["env", "python3", str(TOOL), "--wrapper", "/bin/true",
                                       "--marker", "M", "--", sys.executable, "-c", DEAF_CHILD], env)
        try:
            os.set_blocking(fd, False)
            out = b""
            deadline = time.monotonic() + 8
            while b"READY" not in out and time.monotonic() < deadline:
                try:
                    out += os.read(fd, 65536)
                except (BlockingIOError, OSError):
                    time.sleep(0.01)
            backlog = b"x" * 8192  # in raw mode now, and never read by the child
            while b"tick 199" not in out and time.monotonic() < deadline:
                if backlog:
                    try:
                        backlog = backlog[os.write(fd, backlog[:512]):]
                    except BlockingIOError:
                        pass
                try:
                    out += os.read(fd, 65536)
                except BlockingIOError:
                    time.sleep(0.01)
                except OSError:
                    break
            self.assertIn(b"tick 199", out)
        finally:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(fd)
            os.waitpid(pid, 0)

if __name__ == "__main__":
    unittest.main()
