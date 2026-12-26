#!/usr/bin/env python3
"""Repair known stock-UI serialization defects without rewriting custom layouts.

Also points saved status bars at the installed one (stock or Move Tab hint),
and names saved coding-agent panes after their conversation.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import time

# The status bar with the Move Tab hint (status-bar/ in this repository).
PATCHED_STATUS_BAR = r'location="file:[^"]*/zellij-improve/plugins/status-bar\.wasm"'
# Zellij 0.46 merged the tab, status and compact bars into one plugin,
# zellij:bars, that picks its bar from a "role" setting; the old zellij:<role>
# names still load it. A file: copy has no such alias and needs the role.
BAR_ROLES = r'(tab-bar|status-bar|compact-bar)'
ROLE_ONLY_BLOCK = r'\s*\{\s*role\s+"%s"\s*;?\s*\}'
STATUS_BAR_PERMISSIONS = (
    'ReadApplicationState',
    'ChangeApplicationState',
    'RunActionsAsUser',
    'Reconfigure',
)


def repair_layout(text, status_bar=None):
    """Repair a serialized layout; status_bar selects the patched bar's path.

    Returns the text unchanged when the repair would only respell bars
    (zellij:bars { role "status-bar" } and zellij:status-bar are the same
    plugin), so files are not rewritten and backed up on every run.
    """
    repaired = _repair(text, status_bar)
    if _bar_spelling_key(repaired) == _bar_spelling_key(text):
        return text
    return repaired


def _repair(text, status_bar):
    text = re.sub(
        r'location="%s"' % BAR_ROLES,
        r'location="zellij:\1"',
        text,
    )
    # Repair in the stock spelling, then switch every status bar (live panes
    # and swap-layout slots alike) to the installed one, so the strings match.
    text = re.sub(
        r'location="zellij:bars"' + ROLE_ONLY_BLOCK % BAR_ROLES,
        r'location="zellij:\1"',
        text,
    )
    text = re.sub(
        PATCHED_STATUS_BAR + '(?:' + ROLE_ONLY_BLOCK % 'status-bar' + ')?',
        'location="zellij:status-bar"',
        text,
    )
    text = repair_stock_layout(text)
    if status_bar is not None:
        # Bars with their own settings block are custom; leave them alone.
        text = re.sub(
            r'location="zellij:status-bar"(?!\s*\{)',
            lambda _: f'location="file:{status_bar}" {{ role "status-bar"; }}',
            text,
        )
    return text


def _bar_spelling_key(text):
    """The layout with every spelling of the same bar plugin made equal."""
    text = re.sub(
        PATCHED_STATUS_BAR + ROLE_ONLY_BLOCK % 'status-bar', '<patched-status-bar>', text
    )
    text = re.sub(
        r'location="zellij:bars"' + ROLE_ONLY_BLOCK % BAR_ROLES, r'<zellij:\1>', text
    )
    text = re.sub(r'location="zellij:%s"' % BAR_ROLES, r'<zellij:\1>', text)
    return re.sub(r'[\s;]+', ' ', text)


def repair_stock_layout(text):
    # A restored stock session can lose its new-tab UI and acquire the layout's
    # common-root cwd. Only repair this exact broken shape when existing tabs
    # already use the stock tab bar; leave custom new-tab templates alone.
    if 'plugin location="zellij:tab-bar"' not in text:
        return text
    pattern = r'(?m)^([ \t]*)new_tab_template\s*\{\s*pane\s+cwd="/"\s*;?\s*\}'

    def template(match):
        indent = match.group(1)
        lines = [
            'new_tab_template {',
            '    pane size=1 borderless=true {',
            '        plugin location="zellij:tab-bar"',
            '    }',
            '    pane',
            '    pane size=1 borderless=true {',
            '        plugin location="zellij:status-bar"',
            '    }',
            '}',
        ]
        return '\n'.join(indent + line for line in lines)

    text = re.sub(pattern, template, text)
    stock_template = (
        r'new_tab_template\s*\{\s*'
        r'pane\s+size=1\s+borderless=true\s*\{\s*plugin\s+location="zellij:tab-bar"\s*;?\s*\}\s*'
        r'pane\s*;?\s*'
        r'pane\s+size=1\s+borderless=true\s*\{\s*plugin\s+location="zellij:status-bar"\s*;?\s*\}\s*\}'
    )
    common_root = r'(?m)^(layout\s*\{\s*\n)[ \t]*cwd "/"[ \t]*\n'
    if re.search(stock_template, text) and re.search(common_root, text):
        # A dump's common ancestor is useful for shortening pane paths, but
        # loading it applies '/' to new_tab_template too. Make the explicit
        # saved pane paths absolute, then let new tabs inherit the active cwd.
        text = re.sub(r'cwd="(?!/)((?:\\.|[^"\\])*)"', r'cwd="/\1"', text)
        text = re.sub(common_root, r'\1', text, count=1)
    return text


UUID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
KDL_STRING = r'"(?:\\.|[^"\\])*"'
# A pane with a command and its args, as Zellij serializes it.
PANE_WITH_ARGS = re.compile(
    r'(?m)^([ \t]*pane[ \t]+)([^\n{]*?)([ \t]*\{[ \t]*\n[ \t]*args((?:[ \t]+'
    + KDL_STRING + r')+)[ \t]*$)'
)
# Claude transcripts can be large; the title entries are re-appended as the
# conversation goes on, so the tail nearly always has the latest one.
TITLE_TAIL = 8 << 20
TITLE_FULL_LIMIT = 64 << 20


def name_agent_panes(text, home=None):
    """Give saved Claude/Codex panes without a name their conversation title.

    Zellij restores a layout name as the pane's fallback title, so a restored
    pane shows which conversation it will resume while it waits, and the
    tool's own title once it runs. The patched Zellij (agent-badge/) saves
    these names itself; this covers layouts saved by a stock server and
    panes that were never running while the server saved.
    """
    home = Path(home) if home is not None else Path.home()
    root = _layout_root_cwd(text)

    def name(match):
        attrs = match.group(2)
        if re.search(r'(?:^|\s)name=', attrs):
            return match.group(0)
        command = re.search(r'(?:^|\s)command=(' + KDL_STRING + ')', attrs)
        if not command:
            return match.group(0)
        cwd = re.search(r'(?:^|\s)cwd=(' + KDL_STRING + ')', attrs)
        cwd = _kdl_value(cwd.group(1)) if cwd else root
        if cwd and not cwd.startswith('/'):
            cwd = os.path.join(root or '/', cwd)
        args = [_kdl_value(a) for a in re.findall(KDL_STRING, match.group(4))]
        try:
            title = agent_pane_title(_kdl_value(command.group(1)), args, cwd, home)
        except OSError:
            title = None
        if not title:
            return match.group(0)
        quoted = '"' + title.replace('\\', '\\\\').replace('"', '\\"') + '"'
        attrs = attrs[:command.end()] + ' name=' + quoted + attrs[command.end():]
        return match.group(1) + attrs + match.group(3)

    return PANE_WITH_ARGS.sub(name, text)


def agent_pane_title(command, args, cwd, home):
    """The conversation title for a saved agent pane's command, if known."""
    program = os.path.basename(command)
    if re.fullmatch(r'python[0-9.]*', program) and args:
        program, args = os.path.basename(args[0]), args[1:]
    program = re.sub(r'\.py$', '', program)
    if program == 'claude-zellij-pty':
        sid = _read_marker(home / '.local/share/claude-zellij/markers', _option(args, '--marker'))
        if not sid and '--' in args:
            child = args[args.index('--') + 1:]
            sid = _option(child, '--resume') or _option(child, '--session-id')
        return claude_title(home, sid)
    if program == 'claude-zellij':
        return claude_title(home, _read_marker(
            home / '.local/share/claude-zellij/markers', _option(args, '--zellij-marker')))
    if program == 'claude':
        return claude_title(home, _option(args, '--resume') or _option(args, '-r')
                            or _option(args, '--session-id'))
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex')
    if program == 'codex-zellij':
        return codex_title(codex, _read_marker(
            home / '.local/share/codex-zellij/markers', _option(args, '--zellij-marker')))
    if program == 'codex' and 'resume' in args:
        rest = args[args.index('resume') + 1:]
        target = next((a for a in rest if re.fullmatch(UUID, a)), None)
        if target:
            return codex_title(codex, target)
        if '--last' in rest:
            # resume --last picks this directory's latest conversation.
            cwd = _option(args, '--cd') or _option(args, '-C') or cwd
            return codex_title(codex, _latest_codex_session(codex, cwd))
    return None


def claude_title(home, sid):
    """The latest /rename title of a Claude session, else its generated one."""
    if not sid or not re.fullmatch(UUID, sid):
        return None
    for path in (home / '.claude/projects').glob('*/' + sid + '.jsonl'):
        size = path.stat().st_size
        with path.open('rb') as f:
            f.seek(max(0, size - TITLE_TAIL))
            title = _claude_title_in(f.read())
            if title is None and TITLE_TAIL < size <= TITLE_FULL_LIMIT:
                f.seek(0)
                title = _claude_title_in(f.read())
        if title:
            return title
    return None


def _claude_title_in(data):
    generated = None
    for line in reversed(data.split(b'\n')):
        if b'"custom-title"' in line or (generated is None and b'"ai-title"' in line):
            entry = _json(line)
            if entry.get('type') == 'custom-title' and entry.get('customTitle'):
                return _clean_title(entry['customTitle'])
            if entry.get('type') == 'ai-title' and entry.get('aiTitle'):
                generated = _clean_title(entry['aiTitle'])
    return generated


def codex_title(codex, sid):
    """The thread name Codex keeps for a conversation."""
    if not sid:
        return None
    title = None
    try:
        with (codex / 'session_index.jsonl').open('rb') as f:
            for line in f:
                if sid.encode() in line:
                    entry = _json(line)
                    if entry.get('id') == sid and entry.get('thread_name'):
                        title = _clean_title(entry['thread_name'])
    except OSError:
        return None
    return title


def _latest_codex_session(codex, cwd):
    if not cwd:
        return None
    rollouts = sorted((codex / 'sessions').glob('*/*/*/rollout-*.jsonl'),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    for path in rollouts[:500]:
        with path.open('rb') as f:
            meta = _json(f.readline()).get('payload') or {}
        if isinstance(meta, dict) and meta.get('cwd') == cwd and meta.get('id'):
            return meta['id']
    return None


def _read_marker(directory, marker):
    if not marker or not re.fullmatch(UUID, marker):
        return None
    try:
        value = (directory / marker).read_text().strip()
    except OSError:
        return None
    return value or None


def _option(args, flag):
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(flag + '='):
            return arg[len(flag) + 1:]
    return None


def _clean_title(title):
    title = re.sub(r'[\x00-\x1f\x7f]', ' ', str(title)).strip()
    return title[:120] or None


def _json(line):
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _kdl_value(quoted):
    try:
        return json.loads(quoted)
    except ValueError:
        return quoted[1:-1]


def _layout_root_cwd(text):
    match = re.search(r'(?m)^layout\s*\{\s*\n[ \t]*cwd (' + KDL_STRING + ')', text)
    return _kdl_value(match.group(1)) if match else None


def grant_status_bar(permissions, status_bar):
    """Pre-grant the patched bar; Zellij keys grants by the plugin's path.

    Without a grant it asks in its own pane, which is one row high and never
    focused, so the question could not be answered.
    """
    try:
        text = permissions.read_text()
    except FileNotFoundError:
        text = ''
    name = '"' + str(status_bar).replace('\\', '\\\\').replace('"', '\\"') + '"'
    node = re.compile(r'(?m)^' + re.escape(name) + r'\s*\{([^}]*)\}\n?')
    match = node.search(text)
    if match and set(STATUS_BAR_PERMISSIONS) <= set(match.group(1).split()):
        return False
    text = node.sub('', text)
    if text and not text.endswith('\n'):
        text += '\n'
    text += name + ' {\n' + ''.join(f'    {p}\n' for p in STATUS_BAR_PERMISSIONS) + '}\n'
    replace_file(permissions, text)
    return True


def replace_file(path, text):
    temporary = path.with_name(path.name + '.tmp.' + str(os.getpid()))
    try:
        temporary.write_text(text)
        if path.exists():
            temporary.chmod(path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('layout', type=Path, nargs='?')
    parser.add_argument('--status-bar', type=Path,
                        help='installed patched status bar (default: stock zellij:status-bar)')
    parser.add_argument('--grant', type=Path, metavar='PERMISSIONS_KDL',
                        help="pre-grant --status-bar in Zellij's permission cache")
    args = parser.parse_args()
    if args.grant and not args.status_bar:
        parser.error('--grant requires --status-bar')
    if args.grant and grant_status_bar(args.grant, args.status_bar):
        print(f'granted status bar permissions in {args.grant}')
    if args.layout is None:
        return
    original = args.layout.read_text()
    repaired = name_agent_panes(repair_layout(original, args.status_bar))
    if repaired == original:
        return
    backup = args.layout.with_name(args.layout.name + '.backup.' + str(time.time_ns()))
    shutil.copy2(args.layout, backup)
    replace_file(args.layout, repaired)
    print(f'fixed: {args.layout.parent.name} (backup: {backup.name})')


if __name__ == '__main__':
    main()
