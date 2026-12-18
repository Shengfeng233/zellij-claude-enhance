#!/usr/bin/env bash
# Shared test helpers. Source this from each test runner.
PASS=0
FAIL=0

assert_eq() {
    local desc="$1" expected="$2" actual="$3"
    if [[ "$expected" == "$actual" ]]; then
        echo "  PASS: $desc"
        PASS=$((PASS + 1))
    else
        echo "  FAIL: $desc"
        echo "    expected: [$expected]"
        echo "    actual:   [$actual]"
        FAIL=$((FAIL + 1))
    fi
}

assert_contains() {
    local desc="$1" needle="$2" haystack="$3"
    if [[ "$haystack" == *"$needle"* ]]; then
        echo "  PASS: $desc"
        PASS=$((PASS + 1))
    else
        echo "  FAIL: $desc"
        echo "    expected to contain: [$needle]"
        echo "    in:                  [$haystack]"
        FAIL=$((FAIL + 1))
    fi
}

assert_file_contains() {
    local desc="$1" needle="$2" file="$3"
    if [[ -f "$file" ]] && grep -qF -- "$needle" "$file"; then
        echo "  PASS: $desc"
        PASS=$((PASS + 1))
    else
        echo "  FAIL: $desc"
        echo "    expected file to contain: [$needle]"
        echo "    file: $file"
        FAIL=$((FAIL + 1))
    fi
}

report() {
    echo "  → $PASS passed, $FAIL failed"
    [[ "$FAIL" -eq 0 ]]
}

# Apple's python3 caches bytecode under $HOME/Library/Caches/com.apple.python.
# The tests point HOME at a scratch dir, and an opencode-zellij watcher can
# outlive its wrapper by one poll (~3 s), so python could recreate files there
# while the test deletes the dir ("Directory not empty" on macOS).
export PYTHONDONTWRITEBYTECODE=1

# remove_tree DIR...: rm -rf, retried while a lingering watcher finishes.
remove_tree() {
    local i
    for ((i = 0; i < 20; i++)); do
        rm -rf "$@" 2>/dev/null && return 0
        sleep 0.5
    done
    rm -rf "$@"
}
