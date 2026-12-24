#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
HOOK="$REPO/zellij-resurrect-hook.sh"
source "$HERE/../lib/assert.sh"

echo "agy hook rules"

# agy-zellij resumes its own conversation from the marker: unchanged.
assert_eq "agy-zellij unchanged" \
    "agy-zellij --zellij-marker abc123 --model x" \
    "$(RESURRECT_COMMAND="agy-zellij --zellij-marker abc123 --model x" "$HOOK")"

# A bash wrapper is discovered with its interpreter in front.
assert_eq "bash agy-zellij unchanged" \
    "/bin/bash /home/user/.local/bin/agy-zellij --zellij-marker abc" \
    "$(RESURRECT_COMMAND="/bin/bash /home/user/.local/bin/agy-zellij --zellij-marker abc" "$HOOK")"

# Plain agy has no per-pane record; left as it is.
assert_eq "bare agy unchanged" \
    "agy" \
    "$(RESURRECT_COMMAND="agy" "$HOOK")"

report
