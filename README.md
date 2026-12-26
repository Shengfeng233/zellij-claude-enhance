# zellij-claude-enhance

Crash-proof [Zellij](https://zellij.dev/) panes for [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Codex CLI](https://github.com/openai/codex), [opencode](https://opencode.ai/) and `ssh`. Works on Linux (WSL included) and macOS.

When Zellij crashes, WSL shuts down or the server is killed, Zellij can bring the panes back, but it restarts each tool from scratch. With these wrappers, every pane comes back to its own conversation.

![Four panes restored after kill -9](figures/recovery.png)

*Captured from Zellij 0.46.1: four panes ran `claude-zellij`, `codex-zellij`, `opencode-zellij` and plain `ssh server`; the server was killed with `kill -9` and the session reattached. Each pane is waiting to resume its own session, and the `ssh` pane was upgraded to `ssh-zellij`. Press Enter in a pane to resume it.*

## Features

| | What it does |
|---|---|
| **Per-pane recovery** | `claude-zellij`, `codex-zellij`, `agy-zellij` and `opencode-zellij` remember which session each pane is in, including after `/resume` or `/clear`, and resume exactly that session after a crash. Inside Zellij, a typed `codex` or `agy` runs its wrapper. |
| **Fallback for plain commands** | Plain `claude`, `codex` and `opencode` panes resume the latest session in their directory. |
| **Ctrl+Y in Claude** | Restarts Claude in place, in the same conversation, so it picks up changed settings, `CLAUDE.md` or MCP servers. |
| **Ctrl+Y in ssh** | `ssh-zellij` drops a frozen connection and reconnects in the same pane; lost connections reconnect by themselves. Inside Zellij, a typed `ssh` runs `ssh-zellij`. |
| **Status bar fixes** | Keeps the status bar at the bottom after a session is restored, and adds the missing **Move Tab** (`Alt i` / `Alt o`) hint. |
| **Agent badges** | Optional Zellij build that marks each pane's agent (`✻ claude`, `◎ codex`, `▲ agy`, `◇ opencode`) at the right end of the frame, next to the session name, and keeps the conversation name on panes waiting to restart. Saved sessions get the names even without the build: before a session is restored, Claude and Codex panes are named after their conversation. |
| **Zellij upgrade** | `upgrade-zellij.sh` installs a checksum-verified Zellij 0.46.1, needed for full Codex scrollback. |

## Install

Requirements: Zellij 0.43 or newer (0.46.1 recommended), Python 3, `uuidgen`, and the CLIs you use. A wrapper is installed only when its CLI is on your PATH.

```bash
git clone https://github.com/Shengfeng233/zellij-claude-enhance.git
cd zellij-claude-enhance
./upgrade-zellij.sh          # optional: Zellij 0.46.1 into ~/.local
./install.sh --with-layout   # or ./install.sh for recovery only
./agent-badge/build.sh       # optional, after upgrade-zellij.sh: agent badges (~10 min build)
```

Put `~/.local/bin` first on your PATH (in `~/.bashrc`, or `~/.zshrc` on macOS), then run `hash -r` or open a new terminal:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

### macOS

1. Install Python 3 with `xcode-select --install`. Without the Command Line Tools, `/usr/bin/python3` only offers to install them.
2. Install Zellij with `./upgrade-zellij.sh` (Apple silicon or Intel) or `brew install zellij`. With `upgrade-zellij.sh`, put `~/.local/bin` before Homebrew on your PATH.
3. Let the Option key act as Alt, for Zellij's `Alt` shortcuts. In Terminal: Settings > Profiles > Keyboard > *Use Option as Meta key*. In iTerm2: Profiles > Keys > *Left Option key: Esc+*.

The bash and Python that come with macOS are enough. The installer patches the config Zellij actually reads (`~/.config/zellij`, or `~/Library/Application Support/org.Zellij-Contributors.Zellij` if that is the one in use). Zellij's cache is in `~/Library/Caches/org.Zellij-Contributors.Zellij`.

## Usage

Run the wrappers instead of the plain commands. They take the same arguments.

```bash
claude-zellij                 # also: claude-zellij --model sonnet, --dangerously-skip-permissions, ...
codex-zellij                  # also: codex-zellij --full-auto
agy-zellij                    # also: agy-zellij --model <model>
opencode-zellij               # also: opencode-zellij -m <model>, <project dir>
ssh-zellij user@host          # anything ssh accepts
```

Inside Zellij, typing `codex` or `agy` in a shell runs `codex-zellij` or `agy-zellij` (the installer adds shell functions for this, like the one for `ssh`). `agy-zellij` also names the pane after the agy conversation, since agy sets no title itself.

Type them in a shell pane. Zellij only rewrites commands that run inside a shell, so a pane started directly with a command (`zellij run -- claude-zellij`, or `command=` in a layout) is restored as its raw command and may not resume its session.

One-shot and management commands such as `claude-zellij -p ...`, `codex-zellij exec ...` and `opencode-zellij run ...` go straight to the real CLI, since there is nothing to resume.

After a crash, reattach and press Enter in each pane:

```bash
zellij attach <session>
```

![Claude panes after recovery](figures/claude-resumed.png)

*Four Claude panes after recovery, each back in its own conversation (an earlier capture from a real Claude Code setup on WSL).*

### Ctrl+Y

In a `claude-zellij` pane, **Ctrl+Y** stops Claude and starts it again on the same conversation.

In an `ssh-zellij` pane, **Ctrl+Y** drops the connection, even a frozen one, and reconnects:

![ssh-zellij reconnecting after the link froze](figures/ssh-reconnect.png)

*Captured from Zellij 0.46.1 against a local sshd: the connection was frozen (the `ls` typed after it never echoed), then Ctrl+Y reconnected the pane.*

`ssh-zellij` also notices a dead link within about 40 seconds and reconnects by itself, with backoff. After an authentication or host-key error, after `~.`, or when a remote command was given, it waits for Ctrl+Y or Enter instead. A reconnect starts a new remote login, so run long jobs in `tmux` on the server.

| Variable | Default | Meaning |
|---|---|---|
| `SSH_ZELLIJ_KEY` | `^Y` | Reconnect key: `^A`..`^Z`, `^]`, `^\`, or `none` |
| `SSH_ZELLIJ_AUTO` | interactive only | `1`: also reconnect sessions with a remote command; `0`: never reconnect without a key press |

### Status bar

With `--with-layout`, new sessions use the `statusbar-fixed` layout, which keeps the status bar at the bottom after a session is restored. On Zellij 0.46.x the bar also lists Move Tab, in normal mode (top) and tab mode (bottom):

![Status bar with the Move Tab hint](figures/status-bar.png)

`./install.sh --with-layout --stock-status-bar` keeps the layout with Zellij's own bar.

### Agent badges

`./agent-badge/build.sh` builds Zellij with a small patch (`agent-badge/agent-badge.patch`) and makes it the Zellij new sessions use. Each pane running a coding agent gets a badge at the right end of its frame. The title on the left, which Claude and Codex set to the session name, is left alone:

```
┌ PR-Review ─────────────────────────────────────── ✻ claude ┐
┌ ∴ LBM | JAX-melt ● ─────────────────────────────── ◎ codex ┐
┌ ~/claude_code/zellij_improve ● ──────────────────── ▲ agy ┐
```

The badge follows the pane's foreground command, so it appears for an agent started from a shell too and disappears about a second after the agent exits. The build also saves an agent pane's title (the conversation name) with the session, so after a crash each pane waiting to restart shows which conversation it will resume:

```
┌ LBM | JAX-melt ───────────────────── ◎ codex ┐┌ PR-Review ───────────────────── ✻ claude ┐
│  Waiting to run: codex-zellij --zellij-ma…   ││  Waiting to run: claude-zellij --zellij…   │
```
 It needs git, curl and a C compiler; Rust is downloaded into a temporary directory. Running sessions keep their server until they are recreated. `./upgrade-zellij.sh` switches back to the stock release.

## How it works

1. Each wrapper gives its pane a marker ID and puts it on its own command line, so Zellij saves `claude-zellij --zellij-marker <id>` with the session.
2. The real CLI runs as a child. A background watcher writes the CLI's current session ID to `~/.local/share/<wrapper>/markers/<id>`.
3. On restore, Zellij passes every saved command through `zellij-resurrect-hook.sh`. The hook turns saved proxy commands back into the wrapper, upgrades `ssh` to `ssh-zellij`, and makes plain `claude`, `codex` and `opencode` continue their latest session.
4. The wrapper reads the marker and resumes that session. If the session no longer exists (Claude deletes sessions after about 30 days), it starts a new one instead of failing.

Ctrl+Y works through small PTY proxies (`claude-zellij-pty.py`, `ssh-zellij`) that sit between Zellij and the CLI. [CLAUDE.md](CLAUDE.md) describes the details.

The installer sets these options in Zellij's `config.kdl`, after backing it up:

| Setting | Why |
|---|---|
| `session_serialization true` | Save each pane's command |
| `on_force_close "detach"` | Keep the session when the terminal closes |
| `post_command_discovery_hook "<path>"` | Rewrite saved commands on restore |
| `mouse_mode true`, `pane_frames true`, `pane_frame_style "full"` | Scroll each pane with the wheel; keep frames and scroll position |

It stops instead of replacing an existing `post_command_discovery_hook` of yours. It also repairs inherited "no color" settings in interactive panes (`zellij-color-env.sh`, sourced from `~/.bashrc` and `~/.zshrc`) and fixes saved layouts of sessions that are not running (`zellij-fix-statusbar.sh`).

## Troubleshooting

| Problem | Fix |
|---|---|
| `command not found` | Put `~/.local/bin` on your PATH, then `hash -r`. |
| `post_command_discovery_hook already exists` | Another hook is configured. Merge or remove it in `config.kdl`, then run `./install.sh` again. |
| A pane starts a new conversation after a crash | Use the wrapper, not the plain command. Several plain `claude` panes in one directory all continue the same latest session. |
| Ctrl+Y does nothing | Start the pane with `claude-zellij` or `ssh-zellij`, and keep Zellij in normal mode. |
| An `ssh` pane froze | Press Ctrl+Y. A plain ssh started before the installer added the `ssh` function (open a new shell or `source ~/.bashrc`): type `Enter ~ .` and reconnect. |
| The status bar jumps into the panes | Run `zellij-fix-statusbar.sh` and use `--with-layout`. Running sessions are fixed after they restart. |
| The status bar asks for permissions | Run `zellij-fix-statusbar.sh`, then open a new session. |
| Codex history is cut off when scrolling | Use Zellij 0.44.1 or newer (`./upgrade-zellij.sh`), then start a new Zellij session: a running server keeps its old version. Don't turn on Codex raw output mode. |
| `zellij --version` shows the old version | Run `hash -r` in the outer shell, outside Zellij. |
| Codex and Claude lost their colors | Start Zellij through `~/.local/bin/zellij`; restart running tools after reinstalling. |
| An opencode pane doesn't resume | opencode creates a session only after the first message, so a pane with no message starts fresh. Two panes started in the same directory within a few seconds can pick up the same session. |

## Development

```bash
python3 -m unittest discover -s tests -v   # unit, PTY and portability tests
bash tests/run-tests.sh                    # opencode wrapper and hook tests
bash tests/ci/smoke.sh                     # real Zellij in a scratch HOME: install, crash, restore
RESURRECT_COMMAND="ssh host" ./zellij-resurrect-hook.sh   # try a hook rule
```

CI runs all of these on Ubuntu and macOS. To rebuild the status bar for a new Zellij release, update `status-bar/ZELLIJ_VERSION` and run `./status-bar/build.sh`, then `./agent-badge/build.sh` if you use the badges.

## Uninstall

```bash
rm -f ~/.local/bin/{claude-zellij,claude-zellij-pty.py,codex-zellij,agy-zellij,opencode-zellij,ssh-zellij}
rm -f ~/.local/bin/{zellij-resurrect-hook.sh,zellij-fix-statusbar.sh,zellij-layout-repair.py,zellij-color-env.sh}
rm -rf ~/.local/share/{claude-zellij,codex-zellij,agy-zellij,opencode-zellij}
rm -f ~/.config/zellij/layouts/statusbar-fixed.kdl ~/.local/share/zellij-improve/plugins/status-bar.wasm
```

Then restore `config.kdl` from its `config.kdl.backup.<timestamp>`, and remove the `zellij-improve` lines from `~/.bashrc` and `~/.zshrc`. If you used `upgrade-zellij.sh`, `~/.local/bin/zellij` and `~/.local/share/zellij-improve` are the upgraded Zellij.

## License

MIT
