#!/usr/bin/env bash
# Build Zellij with agent badges and make it the Zellij new sessions use.
#
# A pane running Claude Code, Codex, agy or opencode shows "✻ claude",
# "◎ codex", "▲ agy" or "◇ opencode" at the right end of its frame title,
# next to the pane's own title (session name), which stays as it is.
#
# Fetches the Zellij release in ../status-bar/ZELLIJ_VERSION (the release
# upgrade-zellij.sh installs), applies agent-badge.patch and builds it with
# the Rust toolchain that release pins (~10 min). rustup and the toolchain go
# into a temporary directory. The binary is installed as
# ~/.local/share/zellij-improve/versions/<release>-agent-badge/zellij and
# "current" is pointed at it; running sessions keep their server.
# Back to the stock release: ./upgrade-zellij.sh (it relinks "current").
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(<"$HERE/../status-bar/ZELLIJ_VERSION")"
ROOT="$HOME/.local/share/zellij-improve"

grep -q '^# Use the upgraded Zellij outside sessions\.' "$HOME/.local/bin/zellij" 2>/dev/null || {
    echo "Run ./upgrade-zellij.sh first: new sessions must start through ~/.local/bin/zellij." >&2
    exit 1
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git clone --quiet --depth 1 --branch "v$VERSION" \
    https://github.com/zellij-org/zellij.git "$work/zellij"
git -C "$work/zellij" apply "$HERE/agent-badge.patch"

toolchain="$(sed -n 's/^channel = "\(.*\)"$/\1/p' "$work/zellij/rust-toolchain.toml")"
export RUSTUP_HOME="$work/rustup" CARGO_HOME="$work/cargo" RUSTUP_TOOLCHAIN="$toolchain"
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --quiet \
    --no-modify-path --profile minimal --default-toolchain "$toolchain"

(cd "$work/zellij" && "$CARGO_HOME/bin/cargo" build --release --locked --bin zellij)
binary="$work/zellij/target/release/zellij"
[[ "$("$binary" --version)" == "zellij $VERSION" ]]

dest="$ROOT/versions/$VERSION-agent-badge"
mkdir -p "$dest"
# Replace atomically: a server started from the previous build may be running.
install -m 755 "$binary" "$dest/zellij.new"
mv "$dest/zellij.new" "$dest/zellij"
ln -sfn "versions/$VERSION-agent-badge" "$ROOT/current"
echo "Installed Zellij $VERSION with agent badges at $ROOT/current/zellij"
echo "New sessions show the badges; running sessions keep their server until recreated."
