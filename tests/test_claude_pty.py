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


class RebootTests(unittest.TestCase):
    def run_proxy(self, key):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "wrapper-args"
            wrapper = Path(tmp) / "wrapper"
            wrapper.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {record}\n')
            wrapper.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")}
            pid, fd = pty.fork()
            if pid == 0:
                os.execve(
                    "/usr/bin/env",
                    ["env", "python3", str(TOOL), "--wrapper", str(wrapper), "--marker", "M",
                     "--model", "x", "--", "sleep", "30"],
                    env,
                )
            try:
                time.sleep(0.5)
                os.write(fd, key)
                deadline = time.monotonic() + 5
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
                os.waitpid(pid, 0)
                os.close(fd)

    def test_raw_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x19"), ["--zellij-marker", "M", "--model", "x"])

    def test_non_latin_layout_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x1b[1085::121;5u"), ["--zellij-marker", "M", "--model", "x"])

    def test_kitty_ctrl_y_reboots(self):
        self.assertEqual(self.run_proxy(b"\x1b[121;5u"), ["--zellij-marker", "M", "--model", "x"])


if __name__ == "__main__":
    unittest.main()
