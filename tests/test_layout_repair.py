import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    'layout_repair', Path(__file__).resolve().parents[1] / 'zellij-layout-repair.py'
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
repair = module.repair_layout
grant = module.grant_status_bar

STATUS_BAR = '/home/user/.local/share/zellij-improve/plugins/status-bar.wasm'
PATCHED = f'location="file:{STATUS_BAR}"'


class LayoutRepairTests(unittest.TestCase):
    prefix = 'layout {\n    tab { pane { plugin location="zellij:tab-bar"; } }\n'

    def test_restored_tab_template_keeps_ui_and_inherits_cwd(self):
        original = self.prefix + '    new_tab_template {\n        pane cwd="/"\n    }\n}\n'
        fixed = repair(original)
        template = fixed.split('new_tab_template', 1)[1]
        self.assertIn('zellij:tab-bar', template)
        self.assertIn('zellij:status-bar', template)
        self.assertNotIn('cwd=', template)
        self.assertEqual(repair(fixed), fixed)

    def test_custom_template_is_preserved(self):
        original = self.prefix + '    new_tab_template { pane cwd="/projects"; }\n}\n'
        self.assertEqual(repair(original), original)

    def test_custom_minimal_session_is_preserved(self):
        original = 'layout {\n    new_tab_template { pane cwd="/"; }\n}\n'
        self.assertEqual(repair(original), original)

    def test_common_root_does_not_override_new_tab_cwd(self):
        original = self.prefix.replace('layout {\n', 'layout {\n    cwd "/"\n')
        original += '    tab name="Project" { pane cwd="home/user/project"; }\n'
        original += '    new_tab_template { pane cwd="/"; }\n}\n'
        fixed = repair(original)
        self.assertNotIn('    cwd "/"', fixed)
        self.assertIn('cwd="/home/user/project"', fixed)
        self.assertEqual(repair(fixed), fixed)

    def test_default_fixed_layout_does_not_change(self):
        original = (Path(__file__).resolve().parents[1] / 'statusbar-fixed.kdl').read_text()
        self.assertEqual(repair(original), original)


class StatusBarSwitchTests(unittest.TestCase):
    fixed_layout = (Path(__file__).resolve().parents[1] / 'statusbar-fixed.kdl').read_text()

    def test_saved_bars_follow_the_installed_one(self):
        # Live panes and swap-layout slots must carry the same string.
        patched = repair(self.fixed_layout, STATUS_BAR)
        stock = 'location="zellij:status-bar"'
        self.assertNotIn(stock, patched)
        self.assertEqual(patched.count(PATCHED), self.fixed_layout.count(stock))
        self.assertEqual(repair(patched, STATUS_BAR), patched)
        self.assertEqual(repair(patched), self.fixed_layout)

    def test_restored_template_gets_the_installed_bar(self):
        original = LayoutRepairTests.prefix + '    new_tab_template {\n        pane cwd="/"\n    }\n}\n'
        template = repair(original, STATUS_BAR).split('new_tab_template', 1)[1]
        self.assertIn(PATCHED, template)

    def test_common_root_repair_applies_with_patched_bar(self):
        original = (
            'layout {\n    cwd "/"\n'
            '    tab name="Project" {\n'
            '        pane size=1 borderless=true { plugin location="zellij:tab-bar"; }\n'
            '        pane cwd="home/user/project"\n'
            f'        pane size=1 borderless=true {{ plugin {PATCHED}; }}\n'
            '    }\n'
            '    new_tab_template {\n'
            '        pane size=1 borderless=true { plugin location="zellij:tab-bar"; }\n'
            '        pane\n'
            f'        pane size=1 borderless=true {{ plugin {PATCHED}; }}\n'
            '    }\n}\n'
        )
        fixed = repair(original, STATUS_BAR)
        self.assertNotIn('    cwd "/"', fixed)
        self.assertIn('cwd="/home/user/project"', fixed)
        self.assertEqual(fixed.count(PATCHED), 2)


def bars(role, indent=8):
    """A bar as Zellij 0.46 serializes it: the shared plugin plus its role."""
    pad = ' ' * indent
    return (
        f'{pad}pane size=1 borderless=true {{\n'
        f'{pad}    plugin location="zellij:bars" {{\n'
        f'{pad}        role "{role}"\n'
        f'{pad}    }}\n'
        f'{pad}}}\n'
    )


SERIALIZED_PATCHED = (
    '        pane size=1 borderless=true {\n'
    f'            plugin location="file:{STATUS_BAR}" {{\n'
    '                role "status-bar"\n'
    '            }\n'
    '        }\n'
)


class BarsPluginTests(unittest.TestCase):
    """Zellij 0.46 saves bars as zellij:bars with a role."""

    def session(self, root_cwd, status_bar=None):
        status = status_bar or bars('status-bar')
        root = f'    cwd "{root_cwd}"\n' if root_cwd else ''
        return (
            'layout {\n' + root
            + '    tab name="Project" {\n' + bars('tab-bar')
            + '        pane cwd="home/user/project"\n' + status + '    }\n'
            + '    new_tab_template {\n' + bars('tab-bar') + '        pane\n'
            + status + '    }\n}\n'
        )

    def test_common_root_is_removed(self):
        fixed = repair(self.session('/'))
        self.assertNotIn('    cwd "/"', fixed)
        self.assertIn('cwd="/home/user/project"', fixed)
        self.assertEqual(repair(fixed), fixed)

    def test_respelling_alone_leaves_the_file_unchanged(self):
        original = self.session('/home/user')
        self.assertEqual(repair(original), original)

    def test_stock_bar_switches_to_patched_with_role(self):
        fixed = repair(self.session('/home/user'), STATUS_BAR)
        self.assertEqual(fixed.count(f'{PATCHED} {{ role "status-bar"; }}'), 2)
        self.assertNotIn('role "status-bar"\n', fixed)
        self.assertEqual(fixed.count('tab-bar'), 2)

    def test_serialized_patched_bar_is_left_alone(self):
        original = self.session('/home/user', SERIALIZED_PATCHED)
        self.assertEqual(repair(original, STATUS_BAR), original)
        stock = repair(original)
        self.assertNotIn(STATUS_BAR, stock)
        self.assertEqual(stock.count('location="zellij:status-bar"'), 2)

    def test_patched_bar_without_role_gets_one(self):
        # Saved by Zellij 0.45, whose patched bar was a status bar on its own.
        old = '        pane size=1 borderless=true { plugin %s; }\n' % PATCHED
        fixed = repair(self.session('/home/user', old), STATUS_BAR)
        self.assertEqual(fixed.count(f'{PATCHED} {{ role "status-bar"; }}'), 2)

    def test_status_bar_with_settings_is_custom(self):
        custom = (
            '        pane size=1 borderless=true {\n'
            '            plugin location="zellij:status-bar" { classic "true"; }\n'
            '        }\n'
        )
        original = self.session('/home/user', custom)
        self.assertEqual(repair(original, STATUS_BAR), original)


class StatusBarGrantTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name) / 'permissions.kdl'

    def test_grant_is_added_once(self):
        self.assertTrue(grant(self.cache, STATUS_BAR))
        text = self.cache.read_text()
        self.assertIn(f'"{STATUS_BAR}" {{', text)
        self.assertIn('ReadApplicationState', text)
        self.assertIn('ChangeApplicationState', text)
        self.assertFalse(grant(self.cache, STATUS_BAR))
        self.assertEqual(self.cache.read_text(), text)

    def test_other_grants_are_kept_and_partial_grant_completed(self):
        self.cache.write_text(
            '"/other/plugin.wasm" {\n    RunCommands\n}\n'
            f'"{STATUS_BAR}" {{\n    ReadApplicationState\n}}\n'
        )
        self.assertTrue(grant(self.cache, STATUS_BAR))
        text = self.cache.read_text()
        self.assertIn('"/other/plugin.wasm" {\n    RunCommands\n}', text)
        self.assertEqual(text.count(f'"{STATUS_BAR}"'), 1)
        self.assertIn('ChangeApplicationState', text)


if __name__ == '__main__':
    unittest.main()


class AgentPaneNameTests(unittest.TestCase):
    """Saved Claude/Codex panes without a name get their conversation title."""

    CLAUDE_MARKER = '11111111-1111-4111-8111-111111111111'
    CLAUDE_SID = '22222222-2222-4222-8222-222222222222'
    CODEX_MARKER = '33333333-3333-4333-8333-333333333333'
    CODEX_SID = '01a29e76-76f8-74d0-9fbf-3084143315f2'
    OTHER_SID = '01a2a240-9594-7333-9a9b-4a7ccd913496'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        h = self.home
        (h / '.local/share/claude-zellij/markers').mkdir(parents=True)
        (h / '.local/share/claude-zellij/markers' / self.CLAUDE_MARKER).write_text(self.CLAUDE_SID + '\n')
        (h / '.local/share/codex-zellij/markers').mkdir(parents=True)
        (h / '.local/share/codex-zellij/markers' / self.CODEX_MARKER).write_text(self.CODEX_SID + '\n')
        project = h / '.claude/projects/-home-user-proj'
        project.mkdir(parents=True)
        (project / f'{self.CLAUDE_SID}.jsonl').write_text(
            '{"type":"ai-title","aiTitle":"Generated","sessionId":"x"}\n'
            '{"type":"custom-title","customTitle":"Old name","sessionId":"x"}\n'
            '{"type":"user","message":"hi"}\n'
            '{"type":"custom-title","customTitle":"Paper \\"v2\\"","sessionId":"x"}\n'
        )
        codex = h / '.codex'
        (codex / 'sessions/2026/12/22').mkdir(parents=True)
        (codex / 'session_index.jsonl').write_text(
            f'{{"id":"{self.CODEX_SID}","thread_name":"First"}}\n'
            f'{{"id":"{self.OTHER_SID}","thread_name":"Other dir"}}\n'
            f'{{"id":"{self.CODEX_SID}","thread_name":"LBM"}}\n'
        )
        for sid, cwd, mtime in ((self.CODEX_SID, '/data/proj', 100), (self.OTHER_SID, '/elsewhere', 200)):
            rollout = codex / f'sessions/2026/12/22/rollout-2026-12-22T00-00-00-{sid}.jsonl'
            rollout.write_text(f'{{"type":"session_meta","payload":{{"id":"{sid}","cwd":"{cwd}"}}}}\n')
            os.utime(rollout, (mtime, mtime))
        self.env = mock.patch.dict(os.environ, {'CODEX_HOME': ''})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def name(self, text):
        return module.name_agent_panes(text, home=self.home)

    def test_wrapper_panes_get_their_titles(self):
        text = (
            'layout {\n'
            '    tab name="T" {\n'
            '        pane command="/home/u/.local/bin/claude-zellij" cwd="/p" size="50%" {\n'
            f'            args "--zellij-marker" "{self.CLAUDE_MARKER}"\n'
            '        }\n'
            '        pane command="codex-zellij" cwd="/p" {\n'
            f'            args "--zellij-marker" "{self.CODEX_MARKER}"\n'
            '            start_suspended true\n'
            '        }\n'
            '    }\n'
            '}\n'
        )
        named = self.name(text)
        self.assertIn('pane command="/home/u/.local/bin/claude-zellij" name="Paper \\"v2\\"" cwd="/p"', named)
        self.assertIn('pane command="codex-zellij" name="LBM" cwd="/p" {', named)
        self.assertEqual(self.name(named), named)

    def test_proxy_pane_uses_the_marker_before_the_saved_session(self):
        text = (
            '        pane command="python3" cwd="data/proj" size="36%" {\n'
            '            args "/x/claude-zellij-pty.py" "--wrapper" "/x/claude-zellij" "--marker" '
            f'"{self.CLAUDE_MARKER}" "--" "claude" "--resume" "44444444-4444-4444-8444-444444444444"\n'
            '        }\n'
        )
        self.assertIn('name="Paper \\"v2\\""', self.name(text))

    def test_codex_resume_last_names_the_directory_latest(self):
        text = (
            'layout {\n'
            '    cwd "/"\n'
            '    tab {\n'
            '        pane command="codex" cwd="data/proj" {\n'
            '            args "resume" "--last"\n'
            '        }\n'
            '    }\n'
            '}\n'
        )
        self.assertIn('pane command="codex" name="LBM" cwd="data/proj"', self.name(text))

    def test_existing_names_and_unknown_panes_are_left_alone(self):
        text = (
            '        pane command="/x/claude-zellij" name="Mine" {\n'
            f'            args "--zellij-marker" "{self.CLAUDE_MARKER}"\n'
            '        }\n'
            '        pane command="python3" name="Worker 0" {\n'
            '            args "/x/ssh-zellij" "host"\n'
            '        }\n'
            '        pane command="/x/claude-zellij" {\n'
            '            args "--zellij-marker" "55555555-5555-4555-8555-555555555555"\n'
            '        }\n'
            '        pane command="claude" {\n'
            '            args "--continue"\n'
            '        }\n'
        )
        self.assertEqual(self.name(text), text)

    def test_generated_title_when_never_renamed(self):
        project = self.home / '.claude/projects/-home-user-proj'
        (project / f'{self.CLAUDE_SID}.jsonl').write_text(
            '{"type":"ai-title","aiTitle":"Fix the solver","sessionId":"x"}\n'
        )
        text = ('        pane command="claude" {\n'
                f'            args "--resume" "{self.CLAUDE_SID}"\n'
                '        }\n')
        self.assertIn('pane command="claude" name="Fix the solver" {', self.name(text))
