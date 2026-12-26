#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
errors=$(mktemp)
trap 'rm -f "$errors"' EXIT
export PYTHONMALLOC=debug G_DEBUG=fatal-criticals GLOBAL_MENU_TEST_BUS=1
timeout 120 dbus-run-session -- python3 -X faulthandler -u tests/dbus_stress.py 2>"$errors" || {
    echo "stress exited $?"
    cat "$errors" >&2
    exit 1
}
cat "$errors" >&2
if grep -Eq 'Traceback|Fatal Python error|AssertionError|SystemError|malloc\(|CRITICAL' "$errors"; then
    exit 1
fi
