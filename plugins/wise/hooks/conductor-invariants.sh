#!/usr/bin/env bash
# wise conductor hook (SessionStart).
#
# Gives the conductor session its invariants again after a start, a resume or
# a compaction: one ticket one thread, verify before report, thread model and
# effort, merge policy. The helper (`wise-helpers.py conductor init` and
# `conductor invariants`) writes the text to one file per conductor session.
# This hook only prints that file.
#
# HARD CONSTRAINTS - keep them true (see CONTRIBUTING.md §2.4):
#   • No conductor on this machine: read the Wise root and test the
#     directory in bash, then exit.
#   • No LLM, no network, no Python, no dependency bootstrap.
#   • Bounded work: read the session id from the payload, print one small file.
#   • A session that is not a conductor gets no output: the file name is the
#     session id, so a thread of the conductor never gets the text.
#   • ALWAYS exits 0 and never blocks the session.
#   • Opt-out: WISE_CONDUCTOR_HOOK=off (also 0, false, no) prints nothing.
#   • Bash 3.2 compatible (macOS default).

set +e

# The Wise root: WISE_HOME, then XDG_DATA_HOME, then the first line of the pointer
# file ~/.wise/root, then the default ~/.wise.
# The old default ~/.local/share/wise serves until /wise-init moves it to ~/.wise.
ROOT="${WISE_HOME:-}"
if [ -z "$ROOT" ] && [ -n "${XDG_DATA_HOME:-}" ]; then
  ROOT="$XDG_DATA_HOME/wise"
fi
if [ -z "$ROOT" ] && [ -f "$HOME/.wise/root" ]; then
  IFS= read -r ROOT < "$HOME/.wise/root" 2>/dev/null
fi
case "$ROOT" in
  /*) ;;
  *)
    ROOT="$HOME/.wise"
    if [ -d "$HOME/.local/share/wise" ] && [ ! -e "$HOME/.local/share/wise/moved-to" ]; then
      ROOT="$HOME/.local/share/wise"
    fi
    ;;
esac
DIR="$ROOT/conductor/active"
if [ ! -d "$DIR" ] || [ "${1:-SessionStart}" != "SessionStart" ]; then
  cat >/dev/null 2>&1
  exit 0
fi
case "$(printf '%s' "${WISE_CONDUCTOR_HOOK:-on}" | tr '[:upper:]' '[:lower:]')" in
  off|0|false|no) cat >/dev/null 2>&1; exit 0 ;;
esac

# The payload is one JSON object. Take the session id with sed: no Python.
SID="$(sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' 2>/dev/null | head -n 1)"
# Same token rule as the helper: a plain name, never a path or a dot-name.
case "$SID" in
  ""|.|..|[!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) exit 0 ;;
esac
FILE="$DIR/$SID"
[ -f "$FILE" ] || exit 0

# The helper writes plain ASCII with no double quote and no backslash.
# Refuse any other content: it would break the JSON.
CONTEXT="$(head -c 4000 "$FILE" 2>/dev/null | tr -d '\n\r')"
case "$CONTEXT" in
  ""|*\"*|*\\*) exit 0 ;;
esac

printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$CONTEXT"
exit 0
