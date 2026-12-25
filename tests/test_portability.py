"""Portability between Linux/WSL and macOS.

macOS ships bash 3.2 as /bin/bash, BSD userland tools, no /proc, no flock(1),
an upper-case uuidgen and different Zellij directories. These tests drive the
scripts with stub CLIs in a scratch HOME and pass on both systems; on macOS CI
they run with /bin/bash first on PATH.
"""
import fcntl
import os
from pathlib import Path
import platform
import pty
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
UPPER_UUID = "0A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"
LOWER_UUID = UPPER_UUID.lower()
LIVE_SID = "99999999-8888-4777-8666-555555555555"


def zellij_cache_dir(home: Path) -> Path:
    if platform.system() == "Darwin":
        return home / "Library/Caches/org.Zellij-Contributors.Zellij"
    return Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "zellij"


def write_stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def remove_tree(path, attempts=20):
    """rmtree, retried while a watcher left by a wrapper finishes its last poll."""
    for _ in range(attempts - 1):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.5)
    shutil.rmtree(path, ignore_errors=True)


class ScratchHome(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(remove_tree, self.root)
        self.home = self.root / "home"
        self.home.mkdir()
        self.stubs = self.root / "stubs"
        self.stubs.mkdir()
        self.log = self.root / "log"
        write_stub(self.stubs / "uuidgen", f'echo "{UPPER_UUID}"\n')
        self.env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("ZELLIJ", "CLAUDE", "XDG_", "CODEX"))
        }
        # Apple's python3 caches bytecode under $HOME/Library/Caches; without
        # this a watcher outliving its wrapper writes there during cleanup.
        self.env.update(HOME=str(self.home), PATH=f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
                        PYTHONDONTWRITEBYTECODE="1")

    def run_script(self, *args, check=True, env=None, cwd=None):
        # Output goes to files, not pipes: the wrappers leave watchers behind
        # that keep inherited pipes open, and a watcher only ends once the
        # wrapper has been reaped, which subprocess.run does after EOF.
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            completed = subprocess.run(
                [str(a) for a in args], env=env or self.env, cwd=cwd or self.root,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=60,
            )
            out.seek(0)
            err.seek(0)
            result = subprocess.CompletedProcess(completed.args, completed.returncode, out.read(), err.read())
        if check and result.returncode != 0:
            self.fail(f"{args} exited {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")
        return result


class ClaudeWrapperTests(ScratchHome):
    """claude-zellij runs its PTY proxy, so it needs a terminal."""

    def run_in_pty(self, args, timeout=15.0):
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.root)
            os.execve(str(REPO / "claude-zellij"), [str(REPO / "claude-zellij"), *args], self.env)
        output = b""
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    break
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        output += os.read(fd, 4096)
                    except OSError:
                        pass
            else:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
                self.fail(f"claude-zellij did not exit:\n{output.decode(errors='replace')}")
        finally:
            os.close(fd)
        return output.decode(errors="replace")

    def test_fresh_session_uses_lower_case_uuids(self):
        write_stub(self.stubs / "claude", f'printf "%s\\n" "$@" > "{self.log}"\n')
        self.run_in_pty([])
        self.assertEqual(self.log.read_text().split(), ["--session-id", LOWER_UUID])
        markers = list((self.home / ".local/share/claude-zellij/markers").iterdir())
        self.assertIn(LOWER_UUID, [m.name for m in markers])

    def test_watcher_follows_registry_of_a_grandchild(self):
        # claude as a grandchild of the proxy (a shim layout) makes the watcher
        # walk parent pids: /proc on Linux, ps on macOS.
        registry = self.home / ".claude/sessions"
        registry.mkdir(parents=True)
        write_stub(
            self.stubs / "claude",
            f'bash -c \'printf "{{\\"sessionId\\":\\"{LIVE_SID}\\"}}" > "{registry}/$$.json"; sleep 4\'\n',
        )
        self.run_in_pty([])
        marker_dir = self.home / ".local/share/claude-zellij/markers"
        self.assertEqual((marker_dir / LOWER_UUID).read_text().strip(), LIVE_SID)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(),
                         "the watcher finds a relaunched Claude by /proc/<pid>/fd on Linux")
    def test_watcher_follows_relaunched_claude_by_tty(self):
        # A session switch that opens another folder's session restarts Claude
        # as a new process, no longer a child of the proxy, while the old one
        # stays an unreaped zombie with its registry frozen on the old session.
        old_sid = "11111111-2222-4333-8444-555555555555"
        new_sid = "66666666-7777-4888-9999-aaaaaaaaaaaa"
        registry = self.home / ".claude/sessions"
        registry.mkdir(parents=True)
        second = self.root / "second.py"
        second.write_text(
            "import json, os, signal, time\n"
            "from pathlib import Path\n"
            "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
            "try:\n    os.setsid()\nexcept OSError:\n    pass\n"
            f"Path({str(registry)!r}, f'{{os.getpid()}}.json').write_text(json.dumps({{'sessionId': {new_sid!r}}}))\n"
            "time.sleep(30)\n"
        )
        claude = self.stubs / "claude"
        claude.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, signal, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "sid = args[args.index('--session-id') + 1] if '--session-id' in args else 'missing'\n"
            f"registry = Path({str(registry)!r})\n"
            "(registry / f'{os.getpid()}.json').write_text(json.dumps({'sessionId': sid}))\n"
            "print('READY', flush=True)\n"
            "while sys.stdin.readline().strip() != 'quit':\n    pass\n"
            "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
            f"subprocess.Popen([sys.executable, {str(second)!r}])\n"
        )
        claude.chmod(0o755)
        marker_dir = self.home / ".local/share/claude-zellij/markers"
        marker_file = marker_dir / LOWER_UUID
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.root)
            os.execve(str(REPO / "claude-zellij"), [str(REPO / "claude-zellij")], self.env)

        def cleanup():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            for entry in registry.glob("*.json"):
                try:
                    os.kill(int(entry.stem), signal.SIGKILL)
                except (OSError, ValueError):
                    pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

        self.addCleanup(cleanup)
        try:
            output = b""
            deadline = time.monotonic() + 15
            while b"READY" not in output and time.monotonic() < deadline:
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        output += os.read(fd, 4096)
                    except OSError:
                        break
            self.assertIn(b"READY", output, output.decode(errors="replace"))
            self.assertEqual(marker_file.read_text().strip(), LOWER_UUID)
            os.write(fd, b"quit\r")
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and marker_file.read_text().strip() != new_sid:
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        os.read(fd, 4096)
                    except OSError:
                        pass
            self.assertEqual(marker_file.read_text().strip(), new_sid)
        finally:
            os.close(fd)


CODEX_SID = "01a29c72-32d9-7d62-8b04-3bcfb54ed2e3"


class CodexWrapperTests(ScratchHome):
    def setUp(self):
        super().setUp()
        write_stub(self.stubs / "codex", f'printf "%s\\n" "$@" > "{self.log}"\n')
        self.markers = self.home / ".local/share/codex-zellij/markers"

    def argv(self):
        return self.log.read_text().split()

    def store_session(self, sid, rollout=True):
        self.markers.mkdir(parents=True)
        (self.markers / "m").write_text(sid + "\n")
        if rollout:
            day = self.home / ".codex/sessions/2026/12/22"
            day.mkdir(parents=True)
            (day / f"rollout-2026-12-22T10-00-00-{sid}.jsonl").write_text("{}\n")

    def test_fresh_without_arguments(self):
        self.run_script(REPO / "codex-zellij")
        self.assertEqual(self.argv(), [])

    def test_fresh_keeps_arguments(self):
        self.run_script(REPO / "codex-zellij", "-m", "o3", "fix it")
        self.assertEqual(self.argv(), ["-m", "o3", "fix", "it"])

    def test_resume_without_arguments(self):
        self.store_session(CODEX_SID)
        self.run_script(REPO / "codex-zellij", "--zellij-marker", "m")
        self.assertEqual(self.argv(), ["resume", CODEX_SID])

    def test_resume_keeps_cd(self):
        self.store_session(CODEX_SID)
        self.run_script(REPO / "codex-zellij", "--zellij-marker", "m", "-m", "o3", "-C", "/tmp")
        self.assertEqual(self.argv(), ["resume", CODEX_SID, "-C", "/tmp"])

    def test_deleted_session_starts_fresh(self):
        self.store_session(CODEX_SID, rollout=False)
        self.run_script(REPO / "codex-zellij", "--zellij-marker", "m", "-m", "o3")
        self.assertEqual(self.argv(), ["-m", "o3"])

    def test_empty_marker_starts_fresh(self):
        self.markers.mkdir(parents=True)
        (self.markers / "m").write_text("")
        self.run_script(REPO / "codex-zellij", "--zellij-marker", "m")
        self.assertEqual(self.argv(), [])

    def test_subcommand_passes_through(self):
        self.run_script(REPO / "codex-zellij", "resume", "--last")
        self.assertEqual(self.argv(), ["resume", "--last"])


AGY_SID = "7e866a59-7df7-4f38-ad7c-cc9138f1756a"


class AgyWrapperTests(ScratchHome):
    """agy-zellij: exact resume via --conversation, conversation id from
    agy's own --log-file, pane named after the conversation title."""

    def setUp(self):
        super().setUp()
        # `agy conversations list` prints the table agy 1.6 prints; a run
        # records its argv and, when AGY_LOG_LINE is set, logs it to the
        # --log-file the wrapper passed, then stays up for the watcher.
        write_stub(self.stubs / "agy", f"""
if [[ "$1" == conversations ]]; then
    echo "ID                                    SIZE      MODIFIED          STATUS  TITLE"
    echo "{AGY_SID}  1.9 MB    2026-12-22 23:54  idle    Free-Surface LBM HPC Evaluation"
    exit 0
fi
printf "%s\\n" "$@" > "{self.log}"
if [[ "$1" == --log-file && -n "${{AGY_LOG_LINE:-}}" ]]; then
    echo "$AGY_LOG_LINE" >> "$2"
    sleep 3
fi
""")
        self.zellij_log = self.root / "zellij.log"
        write_stub(self.stubs / "zellij", f'echo "$*" >> "{self.zellij_log}"\n')
        self.markers = self.home / ".local/share/agy-zellij/markers"

    def argv(self):
        return self.log.read_text().splitlines()

    def store_conversation(self, sid, exists=True):
        self.markers.mkdir(parents=True)
        (self.markers / "m").write_text(sid + "\n")
        if exists:
            conversations = self.home / ".gemini/antigravity-cli/conversations"
            conversations.mkdir(parents=True)
            (conversations / f"{sid}.db").write_text("")

    def log_file(self, marker="m"):
        return str(self.home / f".local/share/agy-zellij/logs/{marker}.log")

    def test_fresh_keeps_arguments(self):
        self.run_script(REPO / "agy-zellij", "--model", "x")
        self.assertEqual(self.argv(), ["--log-file", self.log_file(LOWER_UUID), "--model", "x"])

    def test_resume_keeps_options_but_not_the_initial_prompt(self):
        self.store_conversation(AGY_SID)
        self.run_script(REPO / "agy-zellij", "--zellij-marker", "m", "--model", "x", "-i", "do it")
        self.assertEqual(self.argv(), ["--log-file", self.log_file(), "--conversation", AGY_SID, "--model", "x"])

    def test_deleted_conversation_starts_fresh(self):
        self.store_conversation(AGY_SID, exists=False)
        self.run_script(REPO / "agy-zellij", "--zellij-marker", "m")
        self.assertEqual(self.argv(), ["--log-file", self.log_file()])
        self.assertFalse((self.markers / "m").exists())

    def test_print_and_subcommands_pass_through(self):
        self.run_script(REPO / "agy-zellij", "-p", "hi")
        self.assertEqual(self.argv(), ["-p", "hi"])
        self.run_script(REPO / "agy-zellij", "--continue")
        self.assertEqual(self.argv(), ["--continue"])
        self.run_script(REPO / "agy-zellij", "mcp", "list")
        self.assertEqual(self.argv(), ["mcp", "list"])

    def test_records_conversation_and_names_the_pane(self):
        env = dict(self.env, ZELLIJ="0", ZELLIJ_PANE_ID="7",
                   AGY_LOG_LINE=f"I1224 manager.go:1599] Full redraw completed (RerenderAll) for conversation {AGY_SID} (epoch 1)")
        self.run_script(REPO / "agy-zellij", "--zellij-marker", "m", env=env)
        self.assertEqual((self.markers / "m").read_text().strip(), AGY_SID)
        actions = self.zellij_log.read_text().splitlines()
        self.assertEqual(actions[0], "action rename-pane Free-Surface LBM HPC Evaluation --pane-id terminal_7")
        self.assertEqual(actions[-1], "action undo-rename-pane --pane-id terminal_7")

    def test_sub_agent_conversations_are_ignored(self):
        env = dict(self.env, AGY_LOG_LINE=f"I1224 server.go:1579] Created conversation {AGY_SID} (backend=X)")
        self.run_script(REPO / "agy-zellij", "--zellij-marker", "m", env=env)
        self.assertFalse((self.markers / "m").exists())


class OpencodeWrapperTests(ScratchHome):
    def test_fresh_without_arguments_marks_lower_case(self):
        write_stub(self.stubs / "opencode", (
            'if [[ "$1" == session ]]; then echo "[]"; exit 0; fi\n'
            f'printf "RUN %s\\n" "$*" > "{self.log}"\n'
        ))
        self.run_script(REPO / "opencode-zellij")
        self.assertEqual(self.log.read_text().strip(), "RUN")
        markers = self.home / ".local/share/opencode-zellij/markers"
        self.assertEqual([m.name for m in markers.iterdir()], [LOWER_UUID])


class FixStatusbarTests(ScratchHome):
    broken = (
        'layout {\n    tab { pane { plugin location="zellij:tab-bar"; } }\n'
        '    new_tab_template {\n        pane cwd="/"\n    }\n}\n'
    )

    def setUp(self):
        super().setUp()
        self.cache = zellij_cache_dir(self.home)
        self.layout = self.cache / "contract_version_1/session_info/0123456789ab/session-layout.kdl"
        self.layout.parent.mkdir(parents=True)
        self.layout.write_text(self.broken)
        # The installed layout: the fixer finds zellij-layout-repair.py next to itself.
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("zellij-fix-statusbar.sh", "zellij-layout-repair.py"):
            shutil.copy2(REPO / name, self.bin / name)

    def path_without_flock(self):
        # Every command on PATH except flock(1), as on macOS.
        nolock = self.root / "nolock"
        nolock.mkdir()
        for directory in self.env["PATH"].split(os.pathsep):
            if not os.path.isdir(directory):
                continue
            for entry in os.listdir(directory):
                link = nolock / entry
                if entry != "flock" and not os.path.lexists(link):
                    os.symlink(os.path.join(directory, entry), link)
        return dict(self.env, PATH=str(nolock))

    def test_repairs_dead_session_in_platform_cache_dir(self):
        result = self.run_script(self.bin / "zellij-fix-statusbar.sh")
        self.assertIn("1 serialized session layout(s) normalized", result.stdout)
        self.assertIn("zellij:status-bar", self.layout.read_text())

    def test_without_flock_command(self):
        result = self.run_script(self.bin / "zellij-fix-statusbar.sh", env=self.path_without_flock())
        self.assertIn("1 serialized session layout(s) normalized", result.stdout)

    def test_if_idle_yields_to_a_running_instance(self):
        lock = self.cache / ".zellij-fix-statusbar.lock"
        for env in (self.env, self.path_without_flock()):
            with open(lock, "w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                result = self.run_script(self.bin / "zellij-fix-statusbar.sh", "--if-idle", env=env)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.layout.read_text(), self.broken)


class InstallerConfigDirTests(ScratchHome):
    def setUp(self):
        super().setUp()
        write_stub(self.stubs / "zellij", 'if [[ "$1" == --version ]]; then echo "zellij 0.46.1"; fi\nexit 0\n')
        self.hook = f'post_command_discovery_hook "{self.home}/.local/bin/zellij-resurrect-hook.sh"'

    def install(self, env=None):
        return self.run_script(REPO / "install.sh", env=env)

    def test_default_is_home_dot_config(self):
        self.install()
        config = (self.home / ".config/zellij/config.kdl").read_text()
        self.assertIn(self.hook, config)
        self.assertIn('on_force_close "detach"', config)
        self.assertTrue((self.home / ".local/bin/claude-zellij").exists())

    def test_existing_platform_dir_is_used(self):
        if platform.system() == "Darwin":
            platform_dir = self.home / "Library/Application Support/org.Zellij-Contributors.Zellij"
            env = self.env
        else:
            platform_dir = self.root / "xdg-config/zellij"
            env = dict(self.env, XDG_CONFIG_HOME=str(self.root / "xdg-config"))
        platform_dir.mkdir(parents=True)
        (platform_dir / "config.kdl").write_text("// mine\n")
        self.install(env)
        self.assertIn(self.hook, (platform_dir / "config.kdl").read_text())
        self.assertFalse((self.home / ".config/zellij").exists())

    def test_zellij_config_dir_wins(self):
        chosen = self.root / "chosen config"
        self.install(dict(self.env, ZELLIJ_CONFIG_DIR=str(chosen)))
        self.assertIn(self.hook, (chosen / "config.kdl").read_text())


if __name__ == "__main__":
    unittest.main()
