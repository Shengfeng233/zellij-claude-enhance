#!/usr/bin/env bash
# zellij-fix-statusbar.sh
# Heal serialized session layouts so the status/tab bar survives resurrection.
#
# zellij (<= 0.43.x) serializes live plugin panes with canonical URLs
# ("zellij:status-bar") but swap-layout slots with the unprefixed alias
# ("status-bar"). After resurrection the location strings no longer match, so
# the first swap-layout application treats the bars as regular panes and
# sweeps the status bar into the tiled grid.
#
# This script normalizes both spellings to the canonical "zellij:" form in the
# cached session-layout.kdl of every session that is not currently running.
# Live sessions are skipped: their in-memory layout is already parsed and the
# server would overwrite the file on its next serialization tick anyway.
#
# When the status bar with the Move Tab hint is installed (install.sh
# --with-layout), saved status bars are switched to it, and back to the stock
# bar once it is removed. It is a file: plugin, so its permissions are granted
# here too: the dispatcher runs this script before any new server starts.

set -euo pipefail

# The resurrection hook (zellij-resurrect-hook.sh) launches this script in the
# background on EVERY command discovery, i.e. many times per second across
# sessions and panes. Without a guard that is a fork bomb: each instance loops
# over all session layouts forking a pgrep per session. flock-protect so only
# one instance does the work. The hook passes --if-idle: its duplicates exit
# at once, which is safe because the work is idempotent and the next run picks
# up anything skipped. Other callers (the dispatcher before a new server reads
# saved layouts, the installer) wait for the running instance instead.
# The lock lives next to the caches it guards, so the hook (server env) and
# the dispatcher (user shell) agree on it even when their TMPDIR differs.

# Zellij's cache directory (the `directories` crate's cache_dir for
# org/Zellij Contributors/Zellij): XDG on Linux, ~/Library/Caches on macOS.
zellij_cache_dir() {
    if [[ "$(uname -s)" == Darwin ]]; then
        printf '%s\n' "$HOME/Library/Caches/org.Zellij-Contributors.Zellij"
    else
        printf '%s\n' "${XDG_CACHE_HOME:-$HOME/.cache}/zellij"
    fi
}

# Take an exclusive lock on fd 9, waiting up to $1 seconds (0: don't wait).
# flock(1) is util-linux and missing on macOS; there python3 takes the same
# flock(2) lock on the inherited fd, which stays held while this shell keeps
# fd 9 open.
lock_fd_9() {
    if command -v flock > /dev/null 2>&1; then
        if [[ "$1" == 0 ]]; then flock -n 9; else flock -w "$1" 9; fi
        return
    fi
    python3 -c '
import fcntl, sys, time
deadline = time.monotonic() + float(sys.argv[1])
while True:
    try:
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except OSError:
        if time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(0.2)
' "$1"
}

cache_dir="$(zellij_cache_dir)"
mkdir -p "$cache_dir"
exec 9>"$cache_dir/.zellij-fix-statusbar.lock"
if [[ "${1:-}" == --if-idle ]]; then
    lock_fd_9 0 || exit 0
else
    lock_fd_9 60 || { echo "zellij-fix-statusbar.sh: another run holds the lock, skipped" >&2; exit 0; }
fi

shopt -s nullglob

fixed=0
skipped_live=0
repair_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/zellij-layout-repair.py"
status_bar="$HOME/.local/share/zellij-improve/plugins/status-bar.wasm"

status_bar_args=()
if [[ -f "$status_bar" ]]; then
    status_bar_args=(--status-bar "$status_bar")
    mkdir -p "$cache_dir"
    python3 "$repair_script" --status-bar "$status_bar" --grant "$cache_dir/permissions.kdl"
fi

for layout_file in "$cache_dir"/*/session_info/*/session-layout.kdl; do
    # The cache directory is named like the server's socket: the session name
    # up to 0.45, a hash of it since 0.46. Either way it matches the server.
    socket_name="$(basename "$(dirname "$layout_file")")"
    cache_version="$(basename "$(dirname "$(dirname "$(dirname "$layout_file")")")")"

    # Skip sessions whose server is alive ([r] avoids matching ourselves)
    # Old/new Zellij versions can have independent sessions with the same name.
    # Escape only POSIX ERE metacharacters: re.escape() also escapes "-",
    # and "\-" is undefined in an ERE (macOS pgrep's regex may reject it).
    server_suffix="$(python3 -c 'import re, sys; print(re.sub(r"([.[\]()*+?{}|^$\\])", r"\\\1", sys.argv[1]))' "/$cache_version/$socket_name")"
    if pgrep -f "zellij --serve[r] .*${server_suffix}\$" > /dev/null 2>&1; then
        skipped_live=$((skipped_live + 1))
        continue
    fi

    # Pre-0.45 servers keep caches under their release number and may resume
    # them; the patched bar is built for the current release, so keep theirs.
    # ${a[@]+"${a[@]}"}: an empty array is "unbound" under set -u in
    # bash < 4.4, which includes the bash 3.2 that macOS ships.
    bar_args=(${status_bar_args[@]+"${status_bar_args[@]}"})
    if [[ "$cache_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        bar_args=()
    fi
    result="$(python3 "$repair_script" ${bar_args[@]+"${bar_args[@]}"} "$layout_file")"
    if [[ -n "$result" ]]; then
        echo "$result"
        fixed=$((fixed + 1))
    fi
done

if [[ "$skipped_live" -gt 0 ]]; then
    echo "skipped $skipped_live running session(s) - re-run after they exit if needed"
fi
echo "$fixed serialized session layout(s) normalized"
