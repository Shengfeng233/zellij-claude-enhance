#!/usr/bin/env bash
# End-to-end smoke test against a real Zellij, in a scratch HOME.
# Used by CI on Linux and macOS; safe to run by hand: it never touches your
# own HOME and, with a private socket directory, only kills its own server.
#
#   1. upgrade-zellij.sh installs the pinned release (checksum, binary runs).
#   2. install.sh --with-layout patches the config Zellij actually reads.
#   3. A background session runs claude-zellij (stub claude) in a pane; the
#      serialized layout must show the wrapper with its lower-case marker,
#      i.e. the PTY proxy, command discovery and the hook work.
#   4. The status-bar fixer must see that session as running (cache dir and
#      pgrep pattern), and the dispatcher's server lookup must find the
#      session's server from inside a pane (/proc on Linux, ps on macOS).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRATCH="$(mktemp -d)"
SESSION="ci-smoke-$$"
export HOME="$SCRATCH/home"
mkdir -p "$HOME" "$SCRATCH/stubs"
export PATH="$HOME/.local/bin:$SCRATCH/stubs:$PATH"
# A private, short socket directory (macOS limits socket paths to 104 bytes):
# every server this test starts, and nothing else, has it in its command line.
export ZELLIJ_SOCKET_DIR="$(mktemp -d /tmp/zs.XXXXXX)"
unset ZELLIJ ZELLIJ_SESSION_NAME ZELLIJ_CONFIG_DIR XDG_CONFIG_HOME XDG_CACHE_HOME \
    CLAUDECODE CLAUDE_CODE_CHILD_SESSION 2>/dev/null || true

cleanup() {
    zellij kill-session "$SESSION" > /dev/null 2>&1 || true
    zellij delete-session "$SESSION" --force > /dev/null 2>&1 || true
    rm -rf "$SCRATCH" "$ZELLIJ_SOCKET_DIR"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
wait_for() {  # wait_for <seconds> <command...>
    local deadline=$((SECONDS + $1)); shift
    until "$@"; do
        ((SECONDS < deadline)) || return 1
        sleep 1
    done
}

if [[ "$(uname -s)" == Darwin ]]; then
    CACHE="$HOME/Library/Caches/org.Zellij-Contributors.Zellij"
else
    CACHE="$HOME/.cache/zellij"
fi

echo "== bash $BASH_VERSION, $(python3 --version), $(uname -sm)"

echo "== upgrade-zellij.sh"
bash "$REPO/upgrade-zellij.sh"
hash -r
[[ "$(zellij --version)" == "zellij 0.46.1" ]] || fail "dispatcher does not run 0.46.1"

# Minimal Linux images lack uuidgen (util-linux); macOS always has it.
if ! command -v uuidgen > /dev/null; then
    printf '#!/bin/sh\nexec python3 -c "import uuid; print(uuid.uuid4())"\n' > "$SCRATCH/stubs/uuidgen"
    chmod +x "$SCRATCH/stubs/uuidgen"
fi

# A claude that stays up long enough to be serialized.
cat > "$SCRATCH/stubs/claude" <<'STUB'
#!/usr/bin/env bash
echo "stub claude $*"
sleep 300
STUB
chmod +x "$SCRATCH/stubs/claude"

echo "== install.sh --with-layout"
bash "$REPO/install.sh" --with-layout > "$SCRATCH/install.log" 2>&1 || { cat "$SCRATCH/install.log"; fail "install.sh"; }
CONFIG="$HOME/.config/zellij/config.kdl"
grep -q "post_command_discovery_hook \"$HOME/.local/bin/zellij-resurrect-hook.sh\"" "$CONFIG" \
    || fail "hook not in $CONFIG"
# Serialize every second instead of every minute.
echo 'serialization_interval 1' >> "$CONFIG"
grep -q "status-bar.wasm" "$HOME/.config/zellij/layouts/statusbar-fixed.kdl" || fail "Move Tab bar not in layout"
grep -q "status-bar.wasm" "$CACHE/permissions.kdl" || fail "status bar not granted in $CACHE"

echo "== background session"
zellij attach --create-background "$SESSION"
SERVER_RE="zellij --serve[r] $ZELLIJ_SOCKET_DIR/contract_version_1/"
server_running() { pgrep -f "$SERVER_RE" > /dev/null; }
wait_for 20 server_running || fail "no server for $SESSION"
session_listed() { zellij list-sessions --no-formatting 2> /dev/null | grep -q "^$SESSION "; }
wait_for 20 session_listed || fail "$SESSION not listed"
sleep 3  # actions sent before the first tab exists are dropped

# A pane that resolves its server the way the dispatcher does.
probe="$SCRATCH/probe.sh"
{
    echo '#!/usr/bin/env bash'
    sed -n '/^server_executable()/,/^}/p;/^parent_pid()/,/^}/p' "$REPO/zellij-dispatch"
    cat <<PROBE
p=\$PPID
for ((i = 0; i < 64 && p > 1; i++)); do
    exe="\$(server_executable "\$p")"
    if [[ -n "\$exe" ]]; then echo "\$exe" > "$SCRATCH/server-exe"; break; fi
    p="\$(parent_pid "\$p")"
done
touch "$SCRATCH/probe-done"
PROBE
} > "$probe"
chmod +x "$probe"
zellij -s "$SESSION" run -- "$probe"
wait_for 20 test -e "$SCRATCH/probe-done" || {
    zellij -s "$SESSION" action dump-layout || true
    fail "probe pane did not run"
}
expected="$(cd "$HOME/.local/share/zellij-improve/current" && pwd -P)/zellij"
actual="$(cat "$SCRATCH/server-exe" 2>/dev/null || true)"
[[ -n "$actual" ]] || fail "dispatcher lookup found no server above the pane"
[[ "$(cd "$(dirname "$actual")" && pwd -P)/zellij" == "$expected" ]] \
    || fail "dispatcher lookup found $actual, expected $expected"
echo "   server from a pane: $actual"

zellij -s "$SESSION" run -- claude-zellij
MARKER_RE='[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
# The pane leader is the PTY proxy; its command line carries the marker.
layout_has_proxy() {
    grep -hqE "claude-zellij-pty\.py\".*\"--marker\" \"$MARKER_RE\"" \
        "$CACHE"/contract_version_1/session_info/*/session-layout.kdl 2> /dev/null
}
if ! wait_for 60 layout_has_proxy; then
    cat "$CACHE"/contract_version_1/session_info/*/session-layout.kdl 2> /dev/null || true
    fail "serialized layout does not show the claude-zellij proxy with a lower-case marker"
fi
marker="$(ls "$HOME/.local/share/claude-zellij/markers" | grep -E "^$MARKER_RE\$" | head -1)"
[[ -n "$marker" ]] || fail "no lower-case marker file"
echo "   marker: $marker"

echo "== status-bar fixer sees the running session"
out="$("$HOME/.local/bin/zellij-fix-statusbar.sh")"
echo "$out" | sed 's/^/   /'
[[ "$out" == *"skipped 1 running session(s)"* ]] || fail "fixer did not recognise the live session"

echo "== crash and resurrect"
pkill -9 -f "$SERVER_RE" || fail "could not kill the server"
server_gone() { ! server_running; }
wait_for 20 server_gone || fail "server survived kill -9"
zellij attach --create-background "$SESSION"
wait_for 20 server_running || fail "session was not resurrected"
sleep 3
resurrected="$(zellij -s "$SESSION" action dump-layout)"
if ! grep -q "command=\"$HOME/.local/bin/claude-zellij\"" <<< "$resurrected" \
    || ! grep -q "\"--zellij-marker\" \"$marker\"" <<< "$resurrected"; then
    echo "$resurrected"
    fail "resurrected pane does not run claude-zellij --zellij-marker $marker"
fi
grep -E "\"--zellij-marker\"" <<< "$resurrected" | head -1 | sed 's/^ */   resurrected: /'

echo "SMOKE TEST PASSED"
