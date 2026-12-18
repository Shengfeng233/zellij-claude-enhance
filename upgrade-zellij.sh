#!/usr/bin/env bash
# Install the tested upstream scrollback fix without stopping existing servers.
set -euo pipefail

VERSION=0.46.1
# SHA-256 of each release archive. The zellij binary inside each one matches
# the checksum Zellij publishes next to it (zellij-<target>.sha256sum).
case "$(uname -s)/$(uname -m)" in
    Linux/x86_64)
        ASSET=zellij-x86_64-unknown-linux-musl.tar.gz
        SHA256=1633211357c236053b51d1ae6415c23f7ff71aaae8e087315e499ceca1b17fa4
        ;;
    Darwin/arm64)
        ASSET=zellij-aarch64-apple-darwin.tar.gz
        SHA256=97ace8e179b98576debd963870424cf208e1ef4fc9bd6180e3c73ff1d798087d
        ;;
    Darwin/x86_64)
        ASSET=zellij-x86_64-apple-darwin.tar.gz
        SHA256=39230d4f8306643c6051e76884bb5b1f038e0d41291862da62c9b1830c9a1504
        ;;
    *)
        ASSET=""
        SHA256=""
        ;;
esac
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$HOME/.local/share/zellij-improve"
ARCHIVE=""
case "${1:-}" in
    --archive)
        [[ $# == 2 ]] || { echo "Usage: $0 [--archive FILE]" >&2; exit 1; }
        ARCHIVE="$2"
        ;;
    -h|--help)
        echo "Usage: $0 [--archive FILE]"
        echo "Installs Zellij $VERSION for Linux x86_64 or macOS (Apple silicon or Intel);"
        echo "retains the previous binary for live sessions."
        exit 0
        ;;
    "") ;;
    *) echo "Usage: $0 [--archive FILE]" >&2; exit 1 ;;
esac

[[ -n "$ASSET" ]] || {
    echo "This pinned release installer supports Linux x86_64 and macOS (arm64, x86_64)." >&2
    exit 1
}

# Compare the archive's SHA-256 with the pinned one. Recent macOS has a BSD
# sha256sum without GNU's --check/--status, older macOS only shasum, so only
# the plain "<hash>  <file>" output of either is relied on.
sha256_check() {
    local actual
    if command -v sha256sum > /dev/null 2>&1; then
        actual="$(sha256sum "$2" | awk '{print $1}')"
    else
        actual="$(shasum -a 256 "$2" | awk '{print $1}')"
    fi
    [[ "$actual" == "$1" ]]
}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
if [[ -n "$ARCHIVE" ]]; then
    cp "$ARCHIVE" "$tmp/$ASSET"
else
    curl --fail --location --retry 3 \
        "https://github.com/zellij-org/zellij/releases/download/v$VERSION/$ASSET" \
        --output "$tmp/$ASSET"
fi
sha256_check "$SHA256" "$tmp/$ASSET" || {
    echo "Checksum mismatch for $ASSET" >&2
    exit 1
}
tar -xzf "$tmp/$ASSET" -C "$tmp" zellij
[[ "$("$tmp/zellij" --version)" == "zellij $VERSION" ]]

mkdir -p "$ROOT/versions/$VERSION" "$HOME/.local/bin"
# The dispatcher can be reinstalled without mistaking itself for a legacy binary.
existing="$(command -v zellij || true)"
if [[ -n "$existing" ]] && ! grep -q '^# Use the upgraded Zellij outside sessions\.' "$existing"; then
    old_version="$("$existing" --version)"
    old_version="${old_version#zellij }"
    [[ "$old_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
        echo "Unrecognized existing Zellij version: $old_version" >&2
        exit 1
    }
    if [[ "$old_version" != "$VERSION" ]]; then
        mkdir -p "$ROOT/versions/$old_version"
        cp "$existing" "$ROOT/versions/$old_version/zellij"
        chmod +x "$ROOT/versions/$old_version/zellij"
        ln -sfn "versions/$old_version" "$ROOT/previous"
    fi
fi

# Replace atomically: the prior binary may still be executing.
install -m 755 "$tmp/zellij" "$ROOT/versions/$VERSION/zellij.new"
mv "$ROOT/versions/$VERSION/zellij.new" "$ROOT/versions/$VERSION/zellij"
ln -sfn "versions/$VERSION" "$ROOT/current"
install -m 755 "$SCRIPT_DIR/zellij-dispatch" "$HOME/.local/bin/zellij.new"
mv "$HOME/.local/bin/zellij.new" "$HOME/.local/bin/zellij"

echo "Installed Zellij $VERSION at $ROOT/current/zellij"
echo "New terminals use the upgraded Zellij via ~/.local/bin/zellij."
echo "Running sessions keep their existing server and client version until recreated."
echo "For an existing shell, run 'hash -r' to refresh command lookup."
