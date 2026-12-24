# profile-read — resolve the session token-budget profile

Before model-backed work, follow [model fallback](workflow-host-control.md#model-fallback).
Unavailable models or delegation routes require a main-harness GUI/TUI selection,
including in autonomous paths. Preserve the procedure's other gates and limits.

Shared preamble for every profile-sensitive wise skill. Resolves the
level `/wise-profile` stored for THIS session — `low`, `medium`, or
`max` — with silent degradation: any failure at any stage (no store,
no session id, no python, garbage content) yields `medium`, which by
contract equals the consumer's pre-profile behavior. Never print a
warning for a missing profile — most users never set one.

## The read

Fire this in the same assistant message as the caller's own first
data calls (one message, no text between tool uses — the same pattern
as `init-check.md`):

```bash
sid="${CLAUDE_CODE_SESSION_ID:-${WISE_SESSION_ID:-}}"
[ -z "$sid" ] && sid="$(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/wise-helpers.py" current-session-id 2>/dev/null)"
# Same token rule as wise_engine.profile.profile_safe_sid(): plain token,
# alnum first char, [A-Za-z0-9._-] only, never a path or dot-name.
case "$sid" in ""|.|..|[!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) sid= ;; esac
root="$(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/wise-helpers.py" root path 2>/dev/null)"
level="$(cat "${root:-${WISE_HOME:-$HOME/.wise}}/profile/${sid:-none}" 2>/dev/null)"
# no external trim tool (consumers only grant cat/python3): command
# substitution strips trailing newlines, and the case guard rejects
# anything else anyway
case "$level" in low|medium|max) ;; *) level=medium ;; esac
echo "PROFILE_LEVEL=$level"
```

Pure shell on the happy path (env var + `cat`) so it works before
Python is installed; the `wise-helpers.py current-session-id` fallback
covers older Claude Code builds without the env var, and its failure
falls through to `medium` like everything else.

## Interpretation rules

These mappings select the preferred model, not an implicit cross-harness
substitution. If unavailable, use the shared model-fallback picker.

- `PROFILE_LEVEL` scales **token budget only**: model tiers, optional
  research scope, reviewer effort, team size, and retry caps.
  Each consuming skill owns its concrete mapping table — this fragment
  never prescribes one.
- The profile never changes the Opus model. Where a consumer's mapping
  table says "opus" for a `Task` `model:`, pass the `opus` alias at every
  level. The host resolves that alias.
- The invariant every mapping honors: **profiles never change
  correctness rules** — commit conventions, dirty-tree refusals, the
  existence of review gates, push refusals are identical at every
  level.
- A consumer that also accepts a per-run `--profile <level>` argument
  gives that argument precedence over the session store (the store
  stays untouched — the override is for that one invocation).
- Session-id drift across harnesses (a store written under an env-var
  id, read later via a different resolution path) simply misses the
  file and degrades to `medium` — safe by design.
