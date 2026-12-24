#!/usr/bin/env bash
# wise messaging hook (the communicator's push path).
#
# Gives a session the messages that other sessions sent to it, through the
# local hub wise-hubd. The hub renders the text; this hook only carries it.
#
# HARD CONSTRAINTS - keep them true (see CONTRIBUTING.md §2.4):
#   • Messaging is OFF by default. While it is off this script does two file
#     tests in bash (the root pointer, the marker) and exits: no Python, no
#     socket, no output.
#   • No LLM, no network, no dependency bootstrap. The Python part uses the
#     standard library only and talks to a unix socket on this machine.
#   • It never starts the hub and never waits for it: 150 ms connect limit,
#     0.3 s call limit (1 s at Stop, 2.5 s at SessionStart).
#   • ALWAYS exits 0 with no output on any error. The one exception is the
#     Watch event (asyncRewake): exit 2 wakes an idle session for a message.
#   • A child that the workflow engine started (WISE_STEP_TOKEN is set) and a
#     session with WISE_COMM=off do not join: same fast exit.
#   • Bash 3.2 compatible (macOS default).

set +e

# The Wise root: WISE_HOME, then the first line of the pointer file, then the default.
ROOT="${WISE_HOME:-}"
DEFAULT_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/wise"
if [ -z "$ROOT" ] && [ -f "$DEFAULT_ROOT/root" ]; then
  IFS= read -r ROOT < "$DEFAULT_ROOT/root" 2>/dev/null
fi
case "$ROOT" in /*) ;; *) ROOT="$DEFAULT_ROOT" ;; esac
MARKER="$ROOT/hub/enabled"
if [ ! -e "$MARKER" ] || [ -n "${WISE_STEP_TOKEN:-}" ] || [ "${WISE_COMM:-}" = "off" ]; then
  cat >/dev/null 2>&1
  exit 0
fi

PYTHON="${WISE_PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  cat >/dev/null 2>&1
  exit 0
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$PYTHON" -I -S "$HERE/../engine/wise_engine/hub/hookcli.py" "${1:-}"
STATUS=$?
if [ "${1:-}" = "Watch" ] && [ "$STATUS" -eq 2 ]; then
  exit 2
fi
exit 0
