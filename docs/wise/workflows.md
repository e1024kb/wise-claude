# wise workflows

A workflow is a YAML v2 definition the wise engine runs: a DAG of steps
(`agent`, `bash`, `approval`, `ask`, `units`) with a pre-flight
questionary (harness, permission floor, model and effort, plus optional
steps and inputs).
The engine is Python under `plugins/wise/engine`. The `engine/engine.sh`
launcher selects Python 3.11+ and installs pinned dependencies into a managed
versioned environment outside the plugin. It runs as a per-user daemon
(`wise-engined`) that spawns vendor CLIs headless (`claude -p`,
`codex exec`, `grok -p`, `agy -p`) and exposes MCP tools to the
Claude Code, Claude Desktop, Codex, Grok, or T3 Code conversation through
the managed `wise-engine` registration created by `/wise-init`. The conversation
is a thin conductor: it renders
questions, forwards context, prints one line per event and answers
gates. It never sees step output.

Source of truth for this page: `plugins/wise/engine/wise_engine/*.py`
(`defs.py` schema, `scheduler.py` DAG, `executor.py` run loop,
`units.py` and `phases/` pipelines, `adapters/` harnesses,
`migrate.py` v1 rewrite).

## Commands

| Invocation | Purpose |
|---|---|
| `/wise-workflow-run [<name> [<inputs...>]]` | Pre-flight questions, `wise_run`, event loop, gates, final report. |
| `/wise-workflow-resume [<run-ulid>]` | Resume a `paused` or `failed` run, or answer a `gated` one, then follow it. |
| `/wise-workflow-status [<run-ulid>]` | List runs, or show one run and its open gate. |
| `/wise-workflow-list` | List bundled and user definitions. |
| `/wise-workflow-create [--name <name>] <prompt>` | Infer steps, ask harness/model/effort per step, then validate and save a user definition. |
| `/wise-workflow-remove <name>` | Delete a user definition. Bundled ones are immutable. |
| `"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" <command>` | The engine CLI (see [CLI](#cli)). |

The runtime requires Python 3.11+, the selected provider CLI and its login,
and `gh` for GitHub phases. Set `WISE_HOST` to the current conductor (`claude`,
`codex` or `grok`); this does not select the child provider.
Follow [host setup and control](../../plugins/wise/references/workflow-host-control.md)
for registration, upgrade refresh, diagnostics and explicit interactive choices.
A host reload cannot fix an unresolved path or failed daemon startup.

Standalone skills and their shared handlers use the
[model-fallback contract](../../plugins/wise/references/workflow-host-control.md#model-fallback)
when a preferred model or native agent route is unavailable. The main client
offers its current model and other verified executable models through GUI/TUI,
then waits for an actual selection. Children relay the question to that client.
No model choice is inferred from defaults or plain text, and selecting a model
does not authorize additional actions. Native child
catalogs and engine-provider catalogs are checked separately. Engine workflow
steps remain engine-owned and retain their existing preflight/recovery contract.

## Where things live

| Thing | Path |
|---|---|
| Bundled definitions | `${CLAUDE_PLUGIN_ROOT}/workflows/<name>/workflow.yaml` |
| User definitions | `<plugin data>/workflows/definitions/<name>/workflow.yaml`, where plugin data is `$CLAUDE_PLUGIN_DATA`, else `$WISE_DATA_DIR`, else the data root |
| Data root (the Wise root) | `$WISE_HOME`, else `$XDG_DATA_HOME/wise`, else the first line of the pointer file `~/.wise/root` that `/wise-init` writes, else `~/.wise`. The old default `~/.local/share/wise` serves in place of `~/.wise` while it exists and has no `moved-to` file. `/wise-init` moves it. The root also holds the launcher and `engine.json`. A root from `WISE_HOME` or the pointer also holds the plugin data. |
| Run directories | `<data root>/runs/<cwd-slug>/<run-ulid>/` (`<cwd-slug>` = realpath of the cwd with `/` replaced by `-`) |
| Daemon socket | `$XDG_RUNTIME_DIR/wise/engined.sock`, else `<data root>/engined.sock` |
| Daemon lock and log | `<data root>/engined.lock`, `<data root>/engined.log` (rotated at 10 MB to `.1`) |
| Engine config | `<data root>/engine.json`. `$XDG_CONFIG_HOME/wise/engine.json` when that variable is set and no root is named. The old file `~/.config/wise/engine.json` is read while the root has no `engine.json`. |
| Message hub | `<data root>/hub/` (`hub.db`, `settings.json`, `enabled`), socket `$XDG_RUNTIME_DIR/wise/hubd.sock`, else `<data root>/hubd.sock`, plus `hubd.lock` and `hubd.log`. See [Wise messaging](messaging.md). |
| Session profile | `<data root>/profile/<session-id>` (one word, written by `/wise-profile`; read by skills, never by workflows) |

Layouts per root: folder form `<name>/workflow.yaml` (preferred, may
ship `README.md`, `prompts/`, `templates/` addressed via
`{{workflow.dir}}`) or flat form `<name>.yaml` (`{{workflow.dir}}` is
empty). Folder form wins over flat in one root. The user root shadows
the bundled root. A `<workflow>` argument to the CLI is a name or a
path to a `.yaml` file.

Every bundled workflow ships a `README.md`: summary, when to use, when
not to, prerequisites, flow (mermaid from the step DAG), steps table,
inputs, outputs, examples, related. Keep it in sync with the YAML.

## Definition

Top-level keys (`defs.py` `TOP_KEYS`). Unknown keys warn; `agents` is a
v1 error.

| Key | Required | Value |
|---|---|---|
| `version` | yes | `2`. Missing or `1` is an error with a migration hint. |
| `name` | yes | kebab-case, matches the folder or file name. |
| `description` | no | Free text. |
| `author` | no | Free text. |
| `project-selection` | no | `current` (default) \| `ask` \| `none`. |
| `preflight` | no | `{control-mode, worktree, permissions}` defaults and pins. |
| `requires` | no | `{plugins: [...], tools: [...]}`. |
| `tuning` | no | `{groups: [...]}`. |
| `profiles` | no | Mapping keyed `low` \| `medium` \| `max`; only `medium` is applied. |
| `inputs` | no | List of input definitions. |
| `step-select` | no | `{prompt?, optional?: [step ids]}`. |
| `steps` | yes | List of steps. |

Minimal example:

```yaml
version: 2
name: release-check
description: Classify the release, run the tests, ask for approval.

preflight:
  control-mode: interactive
  worktree: current

tuning:
  groups:
    - id: classify
      label: "Classification"
      default: { harness: claude, model: sonnet, effort: low }
      fallback: [codex]

profiles:
  medium:
    caps: { max_review_cycles: 3 }

inputs:
  - name: focus
    prompt: "What should the release notes focus on?"
    optional: true
    from-context: guidance

steps:
  - id: classify
    type: agent
    group: classify
    prompt: |
      Project {{project.name}} ({{project.kind}}) at {{project.path}}.
      Given `git log`, is this release patch, minor or major?
      Return the field directly: release_kind.
    schema:
      type: object
      properties:
        release_kind: { type: string, enum: [patch, minor, major] }
      required: [release_kind]
      additionalProperties: false
    outputs: [release_kind]
    max_turns: 3

  - id: tests
    type: bash
    run: npm test
    timeout: 600
    depends_on: [classify]

  - id: approve
    type: approval
    message: "Release kind {{release_kind}}, tests green. Tag it?"
    depends_on: [tests]
    trigger-rule: all-success
```

### `project-selection`

`current` detects the project from the run `cwd`: `path` = cwd, `name`
= basename, `kind` = `node` (`package.json`) \| `python`
(`pyproject.toml` or `setup.py`) \| `go` (`go.mod`) \| `rust`
(`Cargo.toml`) \| `other`. `ask` and `none` are accepted by the
validator (v1 `prompt` and `any` are errors with rename hints). The
engine detects the project from `cwd` for every value in this build.

### `requires`

```yaml
requires:
  plugins: [some-plugin]      # installed_plugins.json keys `<name>@<marketplace>`,
                              # or a dir holding .claude-plugin/plugin.json
  tools: [gh, codex]          # binaries on PATH
```

The v1 list form (`- plugin: x`) is an error. `wise_preflight` returns
the unmet entries as `requires_missing` (`plugin:<name>`,
`tool:<name>`); `wise_run` refuses with `REQUIRES_MISSING` while any
is unmet, before the auth probes and before a run directory exists.

### `preflight`

| Key | Values | Effect |
|---|---|---|
| `control-mode` | `interactive` (default) \| `synchronous` | `synchronous` auto-approves every `approval` gate (warn plus `step.done` "auto-approved (control-mode synchronous)") and answers child `wise_ask` calls from `context.decisions`, else fails them with `needs-human`. `interactive` parks the run at every gate. |
| `worktree` | `current` (default) \| `new` | Default for the required worktree question. `new` creates branch `wise/<workflow>-<run-id>` at sibling path `<cwd>.wise-<run-id>` for ordinary workflows and retains it after the run. Workflows with a `worktree_mode` input or `units` step apply the same answer through their own worktree handling. |
| `lock-worktree` | `true` \| `false` (default) | `true` skips the worktree question and applies `worktree` (the `pr` / `implement` units pipelines run in the checkout by construction). |
| `permissions` | `allowlist` \| `full` | Legacy global pin. `full` maps every provider to `full-access`; `allowlist` maps every provider to `approval-required`. New workflows should omit it and use the per-provider pre-flight questions. |

v1 keys `rename_session`, `tuning`, `step-select` are errors, as are
`wave-sync`, `auto-advance`, `prompt`. A legacy run answer `permissions`
overrides the global pin; a `permissions.<harness>` answer is preferred.

### `tuning`

Three staged questions per unlocked group at pre-flight (harness,
model, effort; see [Pre-flight questionary](#pre-flight-questionary)).
A step binds with `group: <id>`; `units` steps bind phases through
`groups:`.

```yaml
tuning:
  groups:
    - id: plan                       # SLUG_RE ^[a-z][a-z0-9-]*$, unique
      label: "Plan phase"
      description: "Who writes the plan"
      default: { harness: claude, model: opus, effort: high }   # mapping, required
      fallback: [codex, grok]        # harnesses tried after a rate limit
      locked: true                   # no question; default stands
```

| Field | Notes |
|---|---|
| `default` | `{harness?, model?, effort?}`. A string (`"opus / high"`) is a v1 error. |
| `fallback` | Harness list. Used when the primary is parked by a rate limit; a fallback runs with `model: inherit`. |
| `locked` | Question emitted with `locked: true`; the conductor skips it. |
| `options` | Parsed and ignored: pre-flight offers the engine's model catalog instead of presets. |
| `steps` | v1 error. Bind from the step with `group:`. |

Resolution per step: pre-flight answers for an unlocked group (harness,
model, effort) > `profiles.medium.tuning` for the group > group
default. A step's own `harness` / `model` / `effort` override the
group.

### `profiles`

Kept for the `caps` a `units` step reads. Pre-flight no longer asks a
budget level: the run is fixed to `medium`, and the model and effort
come from the questionary. `low` and `max` still parse and are ignored.

```yaml
profiles:
  medium:
    tuning:
      authoring: { effort: high }   # group id -> partial default, merged over the group's
    caps:                           # positive ints, CAP_RE ^[a-z][a-z0-9_]*$
      max_review_cycles: 3
      tokens: 2000000               # per-run ceiling; see the gate below
```

v1 keys `step-preset`, `skip`, `team-mode` and the tuning value
`"default"` are errors.

`caps` land in `state.caps`; a `units` step reads the names it lists.
`caps.tokens` sets a per-run token ceiling that parks the run at a gate
(`Gate.ceiling = {used, limit}`).

### `inputs`

```yaml
inputs:
  - name: ticket_id                  # INPUT_NAME_RE ^[a-z][a-z0-9_]*$
    prompt: "Which ticket?"          # default "Value for <name>?"
    description: "URL or key"
    optional: true                   # else the run refuses to start without it
    default: defaults
    from-context: ticket[].ref       # pre-fill from the run context
    extract: "([A-Z]+-\\d+)"         # first capture group (else whole match) becomes the value
    validate: "^(defaults|ask)$"     # full match after extract
  - name: base_branch
    prompt: "Base branch?"
    options-from: branches           # choice list computed from the checkout; free text allowed
  - name: watch_minutes
    default: "10"
    validate: "^[1-9][0-9]*$"
    suggest: ["10", "20", "45", "60"] # picker rows; any other value passing validate as free text
  - name: gap_mode
    default: defaults
    validate: "^(defaults|ask)$"
    needs-steps: [gap-analysis]      # asked only when step-select keeps one of these steps
    unless-fanout: ticket_id         # not asked when ticket_id fans out
  - name: concurrency
    default: "2"
    validate: "^(1|2|3|4)$"
    needs-fanout: ticket_id          # asked only when ticket_id fans out
```

`needs-steps` lists optional `step-select` steps. Pre-flight asks the input
after the step-select answer, and only when at least one listed step stays
selected. Otherwise the input is not asked and its `default:` applies. Each
listed id must be a step-select optional step, and the input needs a
`default:` or `optional: true`.

`needs-fanout: <input>` asks the input only when that input fans out: it
holds more than one ref, or a run-context ticket carries `children` (the
conductor expanded an epic). `unless-fanout: <input>` is the inverse: the
input is asked only for a single-ticket run and is forced to its `default:`
in a fan-out run, whatever was answered. Either key names another declared
input, needs a `default:` or `optional: true`, and an input takes only one of
them. When a workflow declares either key, pre-flight also predicts the
`fanout` output (`yes` / `no`) the expansion step produces at run time, so a
`when: "fanout != 'yes'"` gate drops its tuning questions. An input named
`concurrency` is offered with default `1` when the tree is `current`, and an
answer above `1` there is rejected and asked again.

`suggest:` renders the question as a choice whose options are the listed
values, in order, with `allow_text: true`: the picker offers the rows and
accepts any other value as free text. Pre-flight still checks every answer
against `validate:`. Values must be unique, non-empty and pass `validate:`.
An optional input also gets a `Leave unset` row. `suggest:` excludes
`options-from:` and `extract:`.

`options-from: branches` renders the question as a choice whose options
the engine reads from the checkout it pre-flights in (`engine/wise_engine/branches.py`):
the checked-out branch first when it is `main` / `master` / `release*`,
then the repository default branch, then the five most recent `release*`
branches (local and `origin/`), deduplicated. The default is the first
option. The question carries `allow_text: true`, so the MCP form, the TUI and
the conductor accept any other branch name as free text. Outside
a git checkout the question falls back to plain text. The answer must be
a plain git branch name (letters, digits, `.`, `_`, `/`, `+`, `-`, no `..`);
anything else is rejected at pre-flight. The `ticket` and `plan` pipelines
read the `base_branch` input as the base every ticket branch is cut from and
every PR targets; it must exist on origin (`origin/<base_branch>`), a
local-only branch stops the unit at `worktree` because a PR cannot target
it. The `pr` and `implement` pipelines attach to the checked-out branch and
do not read it: an existing PR keeps its own base, and a local-only base is
accepted there for the diff range.

`from-context` grammar: `guidance` \| `ticket[].ref` \| `ticket[].title`
\| `ticket[].body` \| `ticket[].url` \| `links[]` \| `decisions.<key>`.
Ticket fields join with `, `, links with newlines. Order: positional
argument from the conductor, else the `input.<name>` answer, else the
context value, else `default`. A non-optional input with no value fails
`wise_run` with `MISSING_ANSWERS`. `validate` failures report
`INVALID:no-match` or `INVALID:validate`. v1 `options:` is an error:
use `validate` with an alternation, or an `ask` step.

Inputs are templating variables (`{{ticket_id}}`) and are also copied
into `state.outputs` at run start, so `when:` can read them by bare
name.

### `step-select`

```yaml
step-select:
  prompt: "Which research stages should run?"
  optional: [analyze-design, research-context]   # step ids; else steps with `optional: true`
```

One `multi` question, label from each step's `description`, all
selected by default. Deselected steps are skipped before the first
wave with verdict `skipped: deselected in pre-flight`. Downstream
consolidation steps use `trigger-rule: none-failed`. v1 `presets` and
object entries are errors.

## Steps

Common fields (`StepBase` and `StepOverrides`):

| Field | Types | Notes |
|---|---|---|
| `id` | all | `^[a-z][a-z0-9_-]*$`, unique. |
| `type` | all | `agent` \| `bash` \| `approval` \| `ask` \| `units`. v1 `prompt`, `skill`, `interactive`, `supervised-prompt` are errors with hints. |
| `description` | all | Shown as the step-select label. |
| `optional` | all | Offered in step-select when `step-select.optional` is absent. |
| `depends_on` | all | Step ids. Self or unknown id is an error. Steps whose deps are all terminal run together. |
| `trigger-rule` | all | See below. Default `all-success`. |
| `when` | all | Expression, see below. A list is a v1 error. |
| `group` | agent, units | Tuning group id. Warns "no effect" on bash / approval / ask. |
| `harness` | agent, units | `claude` \| `codex` \| `grok` \| `antigravity`. Overrides the group. |
| `model`, `effort` | agent, units | Override the group. `effort`: `low` \| `medium` \| `high` \| `xhigh` \| `max`. |
| `auth` | agent, units | `subscription` (default) \| `api-key`. |
| `fallback` | agent, units | Harness list, overrides the group's. |
| `mode` | agent, units | `approval-required` \| `auto` (default) \| `full-access`. |
| `resume` | agent, units | `fresh` (default) \| `unit`. `unit` resumes the previous attempt's session cursor. A cursor never crosses harnesses: a `units` fixer whose group resolves to a different harness than the reviewer's starts clean (logged as `fix: fresh session`). |
| `max_turns` | agent, units | Passed to Claude and grok `--max-turns`. |
| `timeout` | agent, bash, units | Seconds. Default 1800 for agent and bash; per-phase defaults for units. |
| `stale_after` | agent, units | Idle seconds before the stale policy acts. Default 600. |
| `allowed_tools` | agent, units | Claude permission rules (`Bash(git:*)`, `WebFetch`) pre-granted to the child; grok gets them as `--allow`. |
| `mcp` | agent, units | `inherit` (default) \| `engine-only`. Which MCP servers a Claude child loads: the `claude` CLI's own (user, project, plugin, claude.ai connectors) plus the engine's channel server, or the engine's only (`--strict-mcp-config`) for steps that need no outside tool, such as report writers. |
| `allow-api` | agent, units | Landing in the same release (M6.2). |

### `agent`

```yaml
- id: classify
  type: agent
  group: classify
  prompt: |
    ... {{project.name}} ... Return the field directly: release_kind.
  schema:
    type: object
    properties: { release_kind: { type: string, enum: [patch, minor, major] } }
    required: [release_kind]
    additionalProperties: false
  outputs: [release_kind]
  max_turns: 3
  allowed_tools: ["Bash(git:*)"]
```

| Field | Notes |
|---|---|
| `prompt` | Required unless `skill`. Rendered, sent as the child's first user message. |
| `skill` | Sugar: `prompt: "Run /<skill>"`, forces `harness: claude`. Exclusive with `prompt`; a non-claude harness is an error. |
| `schema` | JSON schema for the structured result (native schema flags where supported). On `grok`, the engine uses the native `--json-schema` flag with an xAI login or an API key. A cursor.com login rejects `--json-schema`, so the engine then uses a prompt instruction plus JSON extraction. Required when `outputs` is set. |
| `outputs` | Names copied from the structured result into run outputs. Each must be a schema property. A missing name fails the step: `schema result lacks <name>`. |
| `until` | Deprecated. Accepted on `agent` for one release with a warning; an error on other types. `wise-engine migrate` turns a plain enum regex into `schema` plus `outputs`. |

Every agent receives a harness-independent system contract containing the
applicable user-level and ancestor CLAUDE.md, .claude/CLAUDE.md and AGENTS.md files.
Symlinked instruction files and symlinked configuration directories are not loaded.
The contract
requires the child to discover closer files before touching nested paths and to
pass the same instructions recursively to any subagent it creates. This keeps
project rules consistent across Claude, Codex, Grok and Antigravity instead
of relying on each CLI's native filename support.

Interactive CLI preflight returns `REQUIRES_MISSING` with a nonzero exit code
when dependencies are unavailable. It preserves pending questions and collected
answers in the error payload rather than reporting completed collection.

Verdict: first non-empty line of the child's text (200 chars), else the
JSON headline, else `ok`. Exit classes: `ok`, `error`, `rate_limited`,
`auth`, `timeout`, `max_turns`, plus `missing_output`. `rate_limited`
parks the harness and returns the step to `pending` (see [Fallback and
rate limits](#fallback-and-rate-limits)); `auth` fails the run.

### `bash`

```yaml
- id: stamp
  type: bash
  run: |
    set -eu
    date -u +%Y-%m-%dT%H:%M:%SZ
  outputs: [stamp]
  timeout: 15
```

`bash -c <run>` in the run cwd under the clean child environment, with
every input and prior output also exported as `WISE_<NAME>` (upper-cased,
non-alphanumerics to `_`): read values from those variables (`"$WISE_PLAN"`)
rather than interpolating `{{name}}` into shell source, where a crafted
value can break out of quotes or a here-document.
Success is exit code 0 without timeout. `outputs`: the first name gets
the whole trimmed stdout (1 MiB cap). Verdict: last non-empty stdout
line, else `ok`; on failure `failed: <last stderr line or exit code>`.
v1 `command` (rename `run`), `cwd` (prefix the script with `cd`),
`success` are errors.

### `approval`

```yaml
- id: approve
  type: approval
  message: "Tests green. Tag {{release_kind}}?"
```

Opens a gate with options `approve` / `reject`. `approve` completes the
step (verdict `approved`), `reject` fails it (verdict `rejected`). Under
`control-mode: synchronous` the gate is auto-approved.

### `ask`

```yaml
- id: pick-next
  type: ask
  message: "Which improvement next?"
  options: [tests, docs, performance]
  allow_text: true           # default: true when `options` is empty, else false
  output: next_focus         # CAP_RE; default: the step id
```

Opens a gate; the answer is recorded as the output and as the verdict
`<output>=<value>`. An empty answer, or a value outside `options` when
`allow_text` is false, is refused (`INVALID_PARAMS`), the gate stays
open. `ask` never fails. v1 `question` (rename `message`), `header`,
`skip_label`, `confirm_label` are errors.

### `units`

The per-unit pipeline (ticket or plan file) as code. See [Unit
pipelines](#unit-pipelines).

```yaml
- id: process
  type: units
  pipeline: ticket                 # ticket | plan | pr | implement | ticket-plan
  items: "{{items}}"               # rendered, then parsed
  groups: { plan: plan, implement: implement, review: review, fix: implement, watch: watch }
  caps: [max_review_cycles, max_fix_attempts, watch_minutes, watch_poll_seconds, watch_stable_passes]
  reviewers: [jdoe]                # default []; review bots are always skipped
  parallel: 2                      # units at once, default 1
  resume: unit                     # fixer resumes the reviewer's session
```

| Field | Notes |
|---|---|
| `pipeline` | `ticket` (unit = ticket ref or URL) \| `plan` (unit = `PLAN-*.md` path, relative to cwd) \| `pr` (unit = the checked-out branch with its open PR) \| `implement` (unit = a `PLAN-*.md` implemented on the checked-out branch) \| `ticket-plan` (unit = an epic child: `claim`, `worktree`, `plan`, `cleanup`; ends `plan-written`). `pr` and `implement` always run in the current checkout. |
| `items` | String. After rendering: a JSON array of strings or item specs, else split on `,` `;` newline. A text that starts with `[` must be a JSON array, or the step fails. Deduplicated by ref. An item spec is `{ref, url?, title?, state?, parent?, repo?, depends_on?, serialize?}`; see [Epic fan-out](#epic-fan-out). |
| `groups` | Non-empty mapping phase -> tuning group id for `plan`, `implement`, `review`, `fix`, `watch`. Unknown phase warns. `fix` falls back to `implement`'s group. |
| `caps` | Cap names the step reads from `state.caps`. Warns when no profile sets a listed name. A workflow input named after a listed cap overrides it when it holds a number (`pr-watch`: `max_fix_attempts`, `watch_minutes`; `ticket-auto` and `impl-plan-auto`: `implement_minutes`). `/wise-workflow-run` never fills `implement_minutes` from a positional token, so the other positional slots of `ticket-auto` and `impl-plan-auto` keep their meaning. |
| `reviewers` | Human GitHub logins for `gh pr edit --add-reviewer`. Default `[]`; review bots (`copilot-pull-request-reviewer`, `Copilot`, `coderabbitai`) are always skipped. The bundled workflows list none. |
| `parallel` | Positive int. The `concurrency` input (`1`-`4`) overrides it. `current` tree: always 1. Git operations are serialised per step. |
| `resume` | `unit` reuses cursors inside a review / fix cycle when review and fix run on the same harness (sessions never cross harnesses, so a fixer on another one starts clean); `fresh` (default) starts each child clean. |

Outputs: `{units: UnitRow[]}` (`{{units}}` renders the rows as JSON, in
item order). Verdict: `units=N merged=N open=N failed=N skipped=N`, plus
` no-pr=N`, ` plan-written=N` and ` blocked=N` when non-zero (see [No
GitHub remote](#no-github-remote), [Epic fan-out](#epic-fan-out)).

### `trigger-rule`

Set on the dependent step. Evaluated once every `depends_on` entry is
terminal (`completed` \| `failed` \| `skipped` \| `cancelled`).

| Rule | Runs when | Skips when |
|---|---|---|
| `all-success` (default) | every dep `completed` | any dep failed, skipped or cancelled |
| `one-success` | at least one dep `completed` | none completed |
| `all-done` | every dep terminal | never |
| `none-failed` | no dep failed or cancelled (all skipped is fine) | any dep failed or cancelled |
| `none-failed-min-one-success` | `none-failed` and at least one `completed` | as `none-failed`, or all skipped |

Skip verdict: `trigger-rule <rule> not satisfied: <dep>=<status>, ...`.
Prefer `none-failed` behind step-select so a deselected stage does not
skip-propagate.

### `when`

Evaluated after the trigger rule. False skips the step with verdict
`when: <expr> is false`.

```
or      := and ('||' and)*
and     := eq ('&&' eq)*
eq      := unary (('==' | '!=') unary)*
unary   := '!' unary | primary
primary := '(' or ')' | 'text' | "text" | number | true | false | identifier
```

Identifiers are dotted names resolved against `outputs`, `inputs`,
`answers` (a bare name is looked up in that order; `answers.gap_mode`,
`inputs.gap_mode` address one root). An unset identifier is undefined:
`==` against anything is false, `!=` is true. Numbers and booleans
compare with strings by text. Truthy: non-empty string, non-zero
number, `true`, non-empty array. An unparseable expression is treated
as true and emits `warn` `when-unparseable:<step>:...`.

```yaml
when: "readiness == 'gaps' && gap_mode == 'ask'"
```

Order the guarding condition first: an output that was never recorded
is undefined, so `x != ''` alone is true.

## Templating

`render.py` replaces, in this order and by plain text substitution:

| Placeholder | Value |
|---|---|
| `${CLAUDE_PLUGIN_ROOT}` | The plugin root (children have no such variable). Every agent child also gets the plugin root and the run dir as `--add-dir`, so the `references/` and `agents/` files a prompt cites are readable. |
| `{{workflow.dir}}` | Absolute folder of the definition; empty for flat form. |
| `{{run.dir}}` | The run directory. |
| `{{run.id}}` | The run ULID. |
| `{{project.path}}`, `{{project.name}}`, `{{project.kind}}` | From `state.project`. |
| `{{<name>}}` | `state.outputs` merged over `state.inputs` (an output wins). Non-string values render as JSON. |

No expressions. Unresolved placeholders stay verbatim (the bundled
`report` steps rely on this to detect a step that never ran). Rendering
recurses into every string, list and mapping of the step, including
`schema`, `items`, `message`, `run`. Use `{{run.dir}}` for run-scoped
files (`{{run.dir}}/plans/PLAN-<ref>.md`, `{{run.dir}}/research/*.md`,
`{{run.dir}}/report.md`).

## Harness, model and effort

### Which harness runs a step

`step.harness` > `group.default.harness` > `claude`. Every harness a
run needs is probed before the run directory exists; a missing login
fails `wise_run` with `AUTH_REQUIRED` and `login_cmd`.

| Harness | Binary | Subscription probe | Login command | API-key variable | Config dir variable |
|---|---|---|---|---|---|
| `claude` | `claude` | `claude auth status` (`loggedIn: true`) | `claude auth login` | `ANTHROPIC_API_KEY` | `CLAUDE_CONFIG_DIR` |
| `codex` | `codex` | `codex login status` | `codex login` | `OPENAI_API_KEY` | `CODEX_HOME` |
| `grok` | `grok` | `grok whoami --format json` (`isAuthenticated: true`) | `grok login` | `XAI_API_KEY` | `GROK_HOME` |
| `antigravity` | `agy` | `agy login --status` (exit 0) | `agy login` | `GEMINI_API_KEY` (with `modelProvider: gemini`) | none |

The table order is the picker order: every harness question, the `auth`
inventory and the `models` listing offer harnesses as claude, codex,
grok, antigravity.

The `gemini` harness was removed. Antigravity (`agy`) replaces it. A workflow,
a pre-flight answer or a command that names `gemini` fails with a message that names
`antigravity`. A stored run with a `gemini` step fails at that step with the same hint.

The `cursor` harness was removed. Grok Build (`grok`) replaces it. A workflow,
a pre-flight answer or a command that names `cursor` fails with a message that names
`grok`. A stored run with a `cursor` step fails at that step with the same hint.
The `cursor` conductor host was removed too. Run `/wise-init` in Grok Build to register
the `grok` host. `setup-host --host cursor` fails with a message that names `grok`.

`auth: api-key` copies the key variable into the child; `subscription`
(default) never does. Usage is folded per pool (`subscription`,
`api-key`), per harness and per step.

### Model and effort resolution

`resolve.py`, applied at run start per enabled `agent` step and per
`units` phase (`state.resolved[<step>]` and `[<step>.<phase>]`):

1. Retired id swap: a known retired full id (`claude-opus-4-1-20250805`
   and the like) becomes its alias, with `reason`.
2. Capability clamp (`MODEL_EFFORT_SUPPORT`): `opus`, `fable`, `sonnet`
   and `haiku` take every effort.
3. Policy ceiling (`MODEL_EFFORT_CEILING`): `opus`, `claude-opus-5-5` and
   `claude-opus-5-6` (dated snapshots `-YYYYMMDD` included) cap at `high`;
   anything else has no ceiling.
   Override with `WISE_EFFORT_CEILING="opus=xhigh,claude-opus-5-5=medium"`,
   `"<model>=off"`, or bare `off`. Unparseable pairs are ignored.

`model: inherit` (or no pin) omits `--model`, the child uses its own
default. The claude adapter expands a bare alias (`opus`, `sonnet`, `haiku`,
`fable`) to its catalog id, so the Claude CLI never picks the version. An empty effort omits the flag.

### Effort per harness

| wise effort | claude `--effort` | codex `model_reasoning_effort` | grok `--reasoning-effort` | antigravity `--effort` |
|---|---|---|---|---|
| `low` | low | low | low | low |
| `medium` | medium | medium | medium | medium |
| `high` | high | high | high | high |
| `xhigh` | xhigh | xhigh | xhigh | xhigh |
| `max` | max | max | xhigh | max |

Antigravity refuses an effort that the model does not have. The adapter then
sends the nearest lower effort of that model. It sends no `--effort` flag for
a model with no effort levels, or for a model id that ends with an effort
(`gemini-helium-high`). The `dispatch` command refuses such an effort before
the child starts.

### Mode per harness (`mode`)

| wise mode | claude `--permission-mode` | codex `-s` sandbox | grok | antigravity (`agy`) |
|---|---|---|---|---|
| `approval-required` | `default` | `read-only` | `--permission-mode dontAsk` | `--settings '{"agentMode":""}'` |
| `auto` (default) | `acceptEdits` | `workspace-write` | `--permission-mode acceptEdits` | `--mode auto` |
| `full-access` | `bypassPermissions` | `danger-full-access` | `--always-approve` | `--dangerously-skip-permissions` |

An Antigravity child has no person to approve an action. In
`approval-required` mode it denies each file write and each command. When the
run then has no answer, the step fails with `no answer: the run mode denied
<action>`. When the run has an answer, the denied actions become a warning.

Pre-flight asks for a floor once per active provider. The effective mode is
the stronger of that floor and the step or unit phase's mode, so a caller's
selection is never weakened. `auto` is the recommended default; `Bypass
permissions` selects `full-access`. Declared fallback providers get their own
question before the run starts. The legacy global `permissions: full` answer
still maps every provider to `full-access`.

### Child MCP servers and permissions

A Claude child gets `--allowedTools mcp__wise-engine,<allowed_tools>`,
`--add-dir <run dir>` (a unit child also gets its worktree) and an
`--mcp-config` holding the engine's channel server (D19). Since
v5.0.0-rc.3 (D18 revised) it also inherits every MCP server the
`claude` CLI itself has: user and project config, plugin servers,
claude.ai connectors. The CLI defers MCP tool schemas until a tool is
looked up, so the inherited inventory costs a child about 3k prompt
tokens, not the 27k measured before deferral. `mcp: engine-only` on a
step restores `--strict-mcp-config` for children that need nothing
outside the engine.

The inventory is the CLI's, not the conductor's: a connector that only
the desktop app holds, or a server `claude mcp list` reports as "Needs
authentication", is unreachable from every child until it is
authorized for the CLI (`claude mcp`, or `/mcp` in an interactive
terminal session). `/wise-init` probes this (`probe-mcp`) from the
engine's child environment. Ticket content never depends on it: the
conductor fetches tickets before `wise_run` and the engine writes them
to `<run dir>/context/tickets/` (see "Run context").

Headless children cannot answer permission prompts themselves, so the
engine is the permission host: every Claude child runs with
`--permission-prompt-tool stdio`, the engine sends the SDK's
`initialize` control request before the first user message, and each
tool call the child's mode would prompt for arrives on stdout as a
`control_request` (`can_use_tool`) that the engine answers on stdin.
The policy (`permissions.py`) is shape-based so it holds for any server
the child inherits: read-only built-ins (`Read`, `Glob`, `Grep`,
`WebFetch`, `WebSearch`, `ToolSearch`, ...) and read-shaped MCP tools
(a `get` / `list` / `search` / `read` / `fetch` / `view` / `query` verb
first, or second behind a vendor prefix: `getJiraIssue`,
`slack_read_channel`, `query-docs`) are allowed with the input
unchanged. In `approval-required`, other requests are denied. In `auto`,
ordinary local edits and a curated set of workspace-relative inspection commands
are accepted. Repository-controlled task runners, shell wrappers and mutating
external MCP calls remain denied unless explicitly pre-granted.
`full-access` bypasses the broker. Rules in `allowed_tools` never prompt, so
they never reach the policy. Decisions appear in the step log; denials also
appear as a warning on the result.

Codex gets `--add-dir`; grok gets `--allow <rule>` per
`allowed_tools`.

### Child environment

Children start from an empty environment plus `HOME`, `PATH`, `LANG`,
`LC_ALL`, `TERM`, `TMPDIR`, `SHELL`, `USER`, every `XDG_*`, what git
and gh need to reach a remote (`SSH_AUTH_SOCK`, `SSH_AGENT_PID`,
`GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_CONFIG_GLOBAL`, `GNUPGHOME`,
`GPG_TTY`, `GH_HOST`, `GH_CONFIG_DIR`, the `*_PROXY` variables,
`SSL_CERT_FILE`, `SSL_CERT_DIR`; never `GH_TOKEN`), the harness
config-dir variable when set, the key variable only under `api-key`,
and the engine channel variables. `CLAUDECODE`, `CLAUDE_CODE_*` and
`CLAUDE_*SESSION*` are never inherited. The same allowlist applies to
bash steps and to the engine's own git and gh calls in the unit
phases.

### Fallback and rate limits

A child exit classified `rate_limited` parks that harness with
exponential backoff (1, 2, 4, 8 minutes, cap 30), returns the step to
`pending` and emits `warn`. While parked, a step whose `fallback`
(step, else group) names another harness runs there with
`model: inherit`; the fallback is auth-probed on first use and skipped
with `warn` when logged out. An `auth` exit fails the run and kills its
other children.

### Concurrency

Children in flight are capped globally and per harness: global 4,
`claude` 2, `codex` 1, `grok` 1, `antigravity` 1. Override in
`~/.wise/engine.json` (the engine config of [Where things live](#where-things-live)):

```json
{ "concurrency": { "global": 6, "claude": 3, "codex": 2 } }
```

## Pre-flight questionary

`wise_preflight {workflow, cwd, answers?, context?, interactive?}` returns
`{workflow, version, questions, defaults, requires_missing}`. Noninteractive
CLI preflight returns the same fields and uses the same dependency probe.
UI mode is the default. With `interactive: true`, the MCP server presents every question through the
host's form elicitation UI and returns `questions: []` plus `answers`.
Without it, question ids double as answer keys and the raw questionary
is staged: the answers so far decide which questions come next, so an
API client calls it again with everything answered until `questions` is
empty. An answered question is never repeated.

| Id | Kind | Options | Default |
|---|---|---|---|
| `worktree` | `choice` | current checkout, separate worktree | workflow `preflight.worktree`, else current checkout |
| `tuning-scope` | `choice` | `single` (same harness, model and effort for every step), `per-group` (chosen per tuning group); asked only when more than one group is unlocked | `per-group` |
| `step-select` | `multi` | optional step ids, labelled by `description` | all |
| `input.<name>` | `choice` for strict literal enums without extraction, for `options-from: branches` and for `suggest:` (free text allowed for the last two); otherwise `text` | enum values, plus `Leave unset` for optional enums; the checkout's base-branch candidates for `options-from: branches`; the `suggest:` values in order, plus `Leave unset` when optional; none for text | context value, else `default`, else empty when optional; the checked-out base branch else the default branch for `options-from: branches` |
| `harness.<group>` | `choice` | the group's default harness first, then every other installed harness (adapter present, CLI on PATH) in the order claude, codex, grok, antigravity; a logged-out one carries its login command in the option description | the group's default harness |
| `permissions.<harness>` | `choice` | `Bypass permissions`, `Auto`, `Approval required`; once for every selected or fallback provider, in the order claude, codex, grok, antigravity | `auto`, or the mapped legacy workflow pin |
| `model.<group>` | `choice` | every predefined catalog entry for the chosen harness (`engine/wise_engine/models.py`, option `source: catalog`) in catalog order, then every additional model the installed harness reports (`source: harness`, in the harness's own order, no effort flag, deduplicated against the catalog) | the group's pinned model when the catalog has it, else the catalog's first entry |
| `effort.<group>` | `choice` | the chosen model's efforts in the order medium, high, xhigh, low, max | the group's effort when the model takes it, else the closest lower one, else the lowest |

`worktree` comes first when asked (a workflow with `lock-worktree` omits it), then `tuning-scope`.
With `single`, every tuning stage below is asked once under the pseudo-group
`all` (`harness.all`, `model.all`, `effort.all`, defaults from the first
unlocked group) and the answer applies to every unlocked group; each group
keeps its own fallback. `all` is therefore a reserved group id. A run given
per-group tuning answers without `tuning-scope` is treated as `per-group`,
one given `*.all` answers as `single`.
`step-select` and `input.<name>` follow
after it: the workflow-specific inputs in their declared order, then the shared
`base_branch` and `guidance`. An input with `needs-steps` waits for the `step-select` answer. The tuning stages wait for the `step-select` answer (which steps
run decides which groups matter) and are asked only for the groups a
step that will run binds (`group:` on an agent step, a `units` phase).
A step will run when `step-select` keeps it and its `when:` is not
already false on the inputs known so far (the `input.<name>` answer,
else the context pre-fill, else the declared default): the engine
evaluates the gate three-valued, so `review_mode == 'ask' && ...` with
`review_mode` on `auto` rules the step out, while a gate on a run
output (`findings != 0`) stays open and keeps its group. A group no
step binds is always asked; a group only ruled-out steps bind asks
nothing and keeps its declared value. Groups are asked in a fixed order: the workflow-specific groups first in their
declared order, then the shared `plan`, `implement`, `fix`, `review`, `watch`,
`support`. Per such group the
stages run in order: every `harness.<group>` first, then each unique
`permissions.<harness>` in the picker order claude, codex, grok, antigravity,
then model and effort as a chain: the first group's `model.<group>` alone,
then every next page holds the previous group's `effort.<group>` (its options
depend on the model just chosen) with the next group's `model.<group>`, and the
last page the last group's `effort.<group>` alone. A model question is asked
only when the catalog has more than one entry and an effort question only when
the model takes more than one effort. A stage with one possible value is
settled silently; every other stage MUST be answered. A locked group asks
nothing and runs its default.

Every response carries `pages`: the returned question ids grouped into the
pages the conductor renders, at most four per page, never straddling a stage
(inputs, harness, permissions, model/effort). Page composition depends only on
the workflow and the answers so far, so the same page holds the same
questions on every run. Option lists never move: the default option carries
the ` (default)` marker in its label and stays in its fixed slot.

`claude-opus-5-5` (the `opus` alias, and the catalog default for claude)
needs a Claude Code build that recognises the id.

The predefined catalog (2026-12-21), in picker order: claude
`claude-fable-5-2`, `claude-opus-5-5`, `claude-opus-5-6` (low, medium, high),
`claude-sonnet-5-6` (low, medium), `claude-haiku-5-5` (low, medium, high);
the first four are the rows a four-option host shows, the
rest are named in the question text; codex
`gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna` (low, medium, high);
grok `grok-4.7`, `grok-4.6`, `composer-2.5`, `grok-4.5` (low, medium, high, xhigh);
antigravity `gemini-helium`, `gemini-4-neon`,
`gemini-4-hydrogen` (low, medium, high, xhigh), `gemini-4-carbon` (low, medium, high).

`claude-fable-5-1`, `claude-opus-5`, `claude-sonnet-5-5`, `claude-sonnet-5`, antigravity `claude-opus-5-5`, `claude-sonnet-5-5` (low,
medium, high), `gemini-pro-orchestrator-neon`, `gemini-pro-orchestrator` (no effort) and codex `gpt-6.2-astra`, `gpt-6-astra`, `gpt-6.1-sol`, `gpt-6-sol`, `gpt-5.6-sol`, `gpt-5.6-luna`, `gpt-5.5` (low,
medium, high) are typed-only: no picker lists them, but a model answer or pin
that names one is accepted.

The predefined entries are always offered. On top of them, once the model
stage is reached, the engine asks the harness chosen for each tuning group for
its live model list when that harness has a listing command
(`grok models`, `agy models`; Claude Code and Codex expose
none) and appends every id the catalog does not already contain, in the order
the harness listed them, with `source: harness`, so the same host always
produces the same option list.
`grok models` reports more models than the catalog (Claude, GPT, Gemini, Muse, Kimi, GLM and
others). The list depends on the plan.
A failed or timed-out listing adds nothing. A harness-reported id is a valid
`model.<group>` answer; it runs without an effort flag, unless the harness lists
its efforts (`agy models` does). Every model that `grok models` reports takes
low, medium, high and xhigh. The conductor renders
every option of every choice question, not only model lists: it shows as
many rows as the host allows and, beyond the host's cap, names every
remaining value in the question text on a host with a custom-answer box
(Claude Code) or pages the list with `More…` / `Back` on a host without one
(T3 Code, for example), so no option is ever dropped or left unreachable.

The conductor uses its native structured picker when available, or requests
`interactive: true` so the MCP server renders one question at a time through the
host's form UI. If neither route is usable, the main harness collects explicit
answers in readable chat and submits cumulative answers with `interactive: false`.
Every fresh preflight starts
by asking whether changes belong in the current checkout or a separate worktree.

Codex 0.154.0 exposes its native Default-mode question tool behind the
`default_mode_request_user_input` feature, which may be disabled. A CLI session
started with `codex --enable default_mode_request_user_input` was verified to
render a native choice picker. To enable that feature for clients using the same
Codex configuration, add `default_mode_request_user_input = true` under the
existing `[features]` table in `~/.codex/config.toml`, then fully restart the
client. During `/wise-init`, Wise checks support and offers to run
`codex features enable default_mode_request_user_input` after explicit consent
to the global experimental-setting change. It honors the active configuration
location and preserves recorded skips. Ordinary workflow starts do not change
this setting. Init reports restart required, not verified UI readiness.
Desktop rendering must be tested independently; CLI success does not establish
Desktop support. Other clients, including T3 Code, use their own exposed question
tools rather than inheriting this Codex-specific setup. A working MCP status call does not prove that
either native questions or MCP forms are available in the current mode.

The conductor in the main harness owns every prompt; child harnesses and agents
can only request that it ask on their behalf.
A host without MCP form support may use its native structured picker against the raw
questionary. `choice` questions use single-select controls; `multi` questions use
native multi-select or a sequence of clickable Include/Exclude choices when the
host only supports single-select. Known options belong in the tool's options
field, not just its question text. Permission-mode choices follow the same rule:
use a structured tool whose own instructions permit approval questions. A
restriction on one question tool does not disable another permitted picker.
Host execution approvals remain separate and must still be respected.
With native controls, free text is reserved for open-ended content
or an explicitly allowed custom answer. Strict literal input enums such as
`^(auto|ask)$` without extraction become choice questions; general validation
patterns and extracted inputs stay text. Optional enums retain a clickable
`Leave unset` choice.
MCP multi-select forms encode each option as a required boolean field and map the
accepted booleans back to the engine's string array. This works in clients that
do not render MCP array-enum fields.
An asynchronous picker acknowledgement is not an answer: the
conductor keeps its turn active until the user responds, because ending the
turn may dismiss the pending form. At every skill start, identify the main/child
role, current client and GUI/TUI question tools. If no permitted control is
available, use main-harness text fallback without opening a terminal. The engine's
standalone terminal TUI is only for explicitly requested standalone CLI use.
Children relay questions through Wise to the main harness, including when it
uses text fallback. Chat questions retain all declared choices and constraints,
never dump raw JSON or auto-submit defaults, and pause until the user responds.
Confirmed cancellation stops collection; an MCP decline alone does not prove
the form was rendered. The questionnaire test reports `PASS_NATIVE`,
`PASS_TEXT_FALLBACK`, `CANCELLED`, or `FAIL`; fallback success does not verify
native UI. See the
[host question lifecycle](../../plugins/wise/references/workflow-host-control.md#keep-asynchronous-questions-open).
The terminal client also provides an integrated start-and-follow TUI with
`run --interactive`. Locked
questions and inputs filled positionally are skipped. The conductor
then calls `wise_run {workflow, cwd, answers, context, inputs}`. `wise_run` walks
the same staged questionary over the answers it was given and refuses
with `MISSING_ANSWERS` (listing the open questions) when any `worktree`,
`step-select`, `input.<name>`, `harness.<group>`, `permissions.<harness>`,
`model.<group>` or `effort.<group>` question was left unanswered; the
engine never fills a tuning stage with its default on the conductor's
behalf. The CLI's `run` fills defaults itself before calling the
daemon, for scripted use. Answers, per-provider permission floors, inputs,
context and the resolved caps are persisted in `state.json`, so resume never re-asks.

A `harness.<group>` answer other than the default runs the group's
steps on that harness with the model and effort chosen from its
catalog. Steps that pin `harness:` themselves (and the `skill:` sugar)
are unaffected.

### Run context

`context` is what the children may not refetch from the transcript:
`ticket[] {ref, title?, body?, url?, state?, parent?, children?,
blocked_by?, repo?}`, `guidance`, `decisions {key: value}`, `links[]`.
Children read it with `wise_context`. The epic fields are set when the
conductor expanded an epic: the epic entry carries `children`, each child
its `state`, `parent`, `blocked_by` and `repo`; they land in the ticket
file's front matter.

The conductor fetches every ticket before `wise_run` (its MCP
connectors, a CLI, or a public URL) and passes the content once as
`body`: description, acceptance criteria, comments, links and
attachments as markdown sections. At run creation the engine writes
each body to `<run dir>/context/tickets/<ref>.md` (front matter `ref`,
`title`, `url`, `fetched_at`, `source`; the ref URI-encoded) plus a
`context/index.md`, and keeps `{ref, title, url, path}` in
`state.context`. Prompts and `wise_context` carry the path, never the
body; a child `Read`s the file, whole or by section, when it needs it.
A ticket passed without a body stays as given. `context/` is open to
later steps that want to leave markdown for the steps after them.

## Run lifecycle and gate protocol

### Statuses

| Status | Meaning |
|---|---|
| `initializing` | Run directory being created. |
| `running` | Scheduler active. |
| `gated` | Parked on an `approval` / `ask` gate or a child `wise_ask`. Answer it; not resumable. |
| `paused` | Daemon restarted with the run in flight; `wise_resume` continues it. |
| `completed` | Terminal. |
| `failed` | A step failed, a gate was rejected, or the run errored. Resumable. |
| `cancelled` | Terminal. |

Step statuses: `pending`, `running`, `completed`, `failed`, `skipped`,
`cancelled`. Every step execution gets a fresh step run ULID; a
resumed `running` step goes back to `pending` and keeps its cursor.

### Events

`events.jsonl`, one line per event with a `seq`. Fields: `type`,
`step?`, `verdict?` (200 chars), `outputs?`, `usage?`, `harness?`,
`model?`, `effort?`, `message?`, `kind?`, `data?`.

| Type | When |
|---|---|
| `run.started` | Verdict `<name> control=<mode> steps=<enabled>/<total>`. |
| `step.started` | Carries harness, model, effort for agent steps; `message` is the step's `description` when it has one. |
| `step.progress` | Live child status `turn N, tool X <target>, Nk tokens, <elapsed>: <latest assistant text>`, emitted when the tool changes, when its target changes (at most one per 5 s), else one per 30 s; and child `wise_report` lines (`kind` progress \| blocker \| decision \| finding). |
| `step.done` | Verdict plus clipped primitive outputs. |
| `unit.phase`, `unit.done` | `units` steps: phase start with harness and model; unit verdict and reason. |
| `usage` | Tokens folded into `state.usage` per pool, harness and step. |
| `gate.opened`, `gate.answered` | Gate lifecycle. |
| `warn` | Rate limit, stale child, auto-approval, unparseable `when`, daemon restart. |
| `run.done`, `run.failed` | Terminal (`run.done` also on cancel with verdict `cancelled`). |

### Gates

One gate is open at a time. `wise_wait {run_id, after?, timeout_ms?}`
long-polls (default 110 s, max 600 s, progress notification every 30 s)
and returns `{events, status, gate?, done}`. Gate shape: `{gate_id,
step, kind: approval | ask, message, options?, allow_text?}`. The
conductor asks the user and calls `wise_answer {run_id, gate_id,
value}`; `value` is the option value, free text when `allow_text`, or a
string array for multi. `GATE_STALE`: the gate closed, wait again. A
child `wise_ask` opens an `ask` gate the same way; the answer is
delivered to the child as a tool result (and as a nudge on Claude).
The main harness conductor owns every user interaction. Child harnesses and
nested agents never open their own GUI, TUI, terminal prompt, or chat
questionnaire; they route questions through `wise_ask` for the conductor to
present in the main harness.

### Stale children

After `stale_after` seconds without output the engine nudges the child
(Claude only: "You have been idle for N minutes. Finish with your
structured result now."), then kills it after another window. Verdict
`failed: stale (no activity, killed)`; the cursor is kept for `resume:
unit`.

### Resume, cancel, daemon

`wise_resume {run_id}`: refused for `completed`, `cancelled` and `gated`
(answer instead); `running` is a no-op; `paused` / `failed` reset
in-flight steps to `pending` and reschedule with `warn` "run resumed".
Completed steps never re-run. `wise_cancel {run_id, reason?}` kills the
child process groups, marks running steps `cancelled`, emits `run.done`.

The daemon starts on demand (MCP server or CLI), one per user (lock
file), exits after 30 idle minutes (gated and paused runs do not keep
it alive), rotates its log at 10 MB. On restart every `running` run
becomes `paused` with `warn` "daemon restarted, run paused" and the
recorded child process group (`<run dir>/daemon.json`) is killed. A
client with another plugin version gets `DAEMON_VERSION_MISMATCH`; the
client asks the old daemon to exit when idle and, while it still serves
active runs, reports that it restarts on the new version once they
finish. It never forces the restart. `shutdown` with `when: now` is
refused while runs are active unless `force: true` (CLI: `daemon stop
--now --force`), so a concurrent client cannot kill a long epic run.

Run history: each run that starts prunes the completed and cancelled runs
of the same cwd beyond the newest `WISE_RUN_HISTORY_CAP` (default 25).
The daemon log lists the pruned runs. These runs are never pruned:

- a run that is not ended, a failed run and a legacy run
- a run that ended less than 24 hours ago (`WISE_RUN_HISTORY_MIN_AGE_S`)
- a run folder that holds a git checkout (a worktree or a clone)
- a run that a run which is not ended refers to (a plan, a context file)
- a run whose `state.json` cannot be read

A folder with no state file is pruned only after one hour.
`WISE_RUN_HISTORY_CAP=off` (or `0`) keeps all history. The daemon reads
both variables when it starts, so restart it after a change
(`wise-engine daemon stop`). To prune without a new run, use
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/wise-helpers.py" prune-runs`:
`--dry-run` lists the runs and deletes nothing, `--all` covers every
project on this machine.

## Run directory

```
<data root>/runs/<cwd-slug>/<run-ulid>/
├── state.json                     # the ledger: status, answers, inputs, context, resolved,
│                                  #   caps, usage, steps, outputs, gate (atomic write)
├── events.jsonl                   # one event per line, seq ascending
├── daemon.json                    # daemon pid and child pgid (crash recovery)
├── logs/
│   ├── <step>.<step-run-ulid>.raw.jsonl   # vendor event stream
│   └── <step>.<step-run-ulid>.log         # header (harness, model, effort, mode, exit,
│                                          #   usage, tools) plus text and JSON excerpts
├── units/
│   ├── <branch>.json              # UnitLedger: unit, last_phase, verdict, reason, review,
│   │                              #   watch, cleaned, blueprint, plan_path, cursors, usage
│   └── <branch>.findings.md       # review / CI / bot findings handed to the fixer
├── plans/PLAN-<ref>.md            # engine-written plans (BLUEPRINT-<ref>.md on gaps)
├── worktrees/<branch>/            # one worktree per unit; removed on `merged`
├── checkpoints/<step>.json        # wise_checkpoint payloads
├── research/                      # workflow convention (ticket-plan writes here)
└── report.md                      # workflow convention (the bundled report steps)
```

`state.json` is the truth; `wise_status` and `wise-engine report` are
derived from it. Never under the project tree. Old ended runs are pruned
(see "Run history" above).

## Child channel

Each agent step receives a child MCP server using the current managed Python
interpreter with `-m wise_engine unit-mcp`. Its environment carries the engine
package path, daemon socket and token scoped to that step. An invalid or expired
token produces `TOKEN_INVALID`. Provider-specific server names keep the child
channel separate from an inherited conductor server.

| Provider | Per-step registration |
|---|---|
| Claude | Its native `--mcp-config` argument supplies the child server. |
| Codex | Per-invocation config overrides add a unique server; `env_vars` forwards the token through the process environment. User config and authentication stay in place. |
| Grok | A private provider-home overlay adds a unique server. The original auth path and persistent sessions remain available; the leader socket is isolated. Only the four child tools receive explicit grants. |
| Antigravity | A private temporary directory holds `.agents/mcp_config.json` with a unique server. The adapter adds that directory with `--add-dir` and allows only that server in the run settings. The user's own `agy` settings and login stay in place. |

The Codex and Grok adapters forward injected token values through
process environments; private configuration files contain references to those values.
Antigravity does not expand variables in a server environment, so its private file
(mode 0600, in a 0700 directory) holds the token value for the time of the run. Temporary files are removed after exit,
timeout, cancellation or startup failure. The Antigravity adapter also removes the tool cache that `agy` writes for the temporary server.
Antigravity accepts `mcp: engine-only` but cannot apply it: the child also loads the
MCP servers of the user's own `agy` configuration.
`agy` also starts the servers of a `.agents/mcp_config.json` file in the working directory
or in an added directory, with no trust step. The step result then has a warning that names the file.
Do not run an Antigravity step on a checkout that you do not trust.
Grok rejects explicit
`mcp: engine-only` because its supported registration route also inherits
provider-configured servers. This field remains a Claude-specific isolation
control; it is not a portable promise across providers.

| Tool | Params | Result |
|---|---|---|
| `wise_report` | `kind` progress \| blocker \| decision \| finding, `text` (200 chars), `data?` (1 kB) | `{accepted, seq}`; appears as `step.progress`. |
| `wise_ask` | `question`, `options?`, `allow_text?` | `{value}`. Interactive runs: an `ask` gate to the conductor. Synchronous runs: answered from `context.decisions` (exact key, partial key, an option named in a value, else the first option), else error `needs-human` with a `warn`. |
| `wise_context` | `key`: `ticket`, `guidance`, `decisions`, `links`, a dotted path (`ticket.0.path`), an output name, a step id, an input name | `{value}` or `{value: null}`. A ticket entry is `{ref, title?, url?, path?}`; `path` is the engine-written file to `Read`, `body` appears only when no file was written. |
| `wise_checkpoint` | `data` | `{path}` of `checkpoints/<step>.json`. |

Main to child: `wise_nudge {run_id, step, message}` writes a user
message into a Claude child's stdin (`--input-format stream-json`);
the other provider adapters currently return `delivered: false`.

## Unit pipelines

`units.py` and `phases/` run the ticket -> PR and plan -> PR loops the
v1 prose orchestrators used to describe. Phases in order:

| Phase | Kind | Does |
|---|---|---|
| `claim` | code | Ownership gate: our ledger = ours (resume); merged PR = shipped; an open same-repo PR on `<branch>` or `<branch>-N` by the `gh` user is adopted (the unit takes its branch and base and resumes at `watch`), one by someone else skips the unit (`open-pr-exists`); a branch that exists locally, on origin or in a worktree moves the unit to the first free `<branch>-N`. Resolves `base`. |
| `worktree` | code | `new`: `git worktree add` under `<run dir>/worktrees/`, applies `.worktreeinclude` once (`includes-done`). `current`: uses `cwd`, refusing dirty branch switches. |
| `plan` | model | Writes `<run dir>/plans/PLAN-<ref>.md` (plan pipeline: re-plans the seed at HEAD). |
| `implement` | model | Task waves, one commit per task, in the worktree. |
| `review` | model | Three-lens panel (correctness, security, tests) writing `units/<branch>.findings.md`. |
| `fix` | model | Applies findings from review, CI or bot comments; commits. |
| `push` | code | First push only: rebase onto the freshly fetched base (skipped once the branch is on origin; a conflict fails the unit), then a numbered file the branch adds whose number the base already uses in that directory (migrations, ADRs) goes to one `fix` pass (source `sequence`); a collision that survives fails the unit. Then `git push -u origin <branch>`. |
| `pr` | code | `gh pr create` with the repo template filled, or reuse. |
| `request-review` | code | `gh pr edit --add-reviewer` per login the workflow explicitly lists in `reviewers`; review bots are always skipped. Nothing to do when the list is empty (every bundled workflow). |
| `watch` | model | One pass: CI state, review threads from bots configured on the repo, human comments, merged flag. Never posts a comment or requests a review. A human-comment stand-down needs a `User`-type, non-bot commenter on GitHub since the watch started; a merged flag counts only when `gh pr view` reports `MERGED`. |
| `cleanup` | code | On `merged` in `new` mode: remove worktree, delete local branch, `cleaned: true`. `current` retains the checkout and branch. Runs after a failure too. |

The `pr` pipeline runs `claim -> watch -> cleanup` and the `implement`
pipeline `claim -> implement -> cleanup`. Their `claim` attaches to the
checked-out branch instead of creating one: a detached HEAD or a
protected branch fails the unit; `pr` also needs the branch to match
the item and to carry an open PR (`MERGED` -> `merged`, closed ->
`skipped`; the base is the PR's), `implement` needs the plan file. Both
force `worktree_mode: current`. `implement` records `all-green` with
`implemented: <done> of <tasks> tasks in <n> commits (failed <f>)`.

Branch and worktree naming (`phases/common.py`): a ticket ref with a
project key (`PROJ-777`) is the branch verbatim; a bare number becomes
`abstract-task-<n>`; a URL is reduced to its key. A plan branch is the
file name without `PLAN-` and `.md`, sanitised (`plan-<n>` for digits).
New worktree: `<run dir>/worktrees/<branch>`. The shared `worktree` pre-flight
question supplies `worktree_mode: current | new` to the ticket workflows and is
asked first for every workflow. Ticket-specific branch handling and units use
that answer. `ticket-plan` returns the selected `work_path` from setup.
For `ticket-auto`, ticket intake determines branch names. Its
`current` mode runs units sequentially in `cwd`, refuses dirty branch switches,
and retains the checkout and branches even after merge. The default remains
`current` for ticket-plan and `new` for ticket-auto. Current-tree workflows
hold one checkout lock across all steps and open questions. Another current-tree
run cannot use that checkout until the run ends and its children have exited.
Resuming a run reacquires the lock before scheduling work.

### Epic fan-out

An expansion step (an agent following `references/epic-expansion.md`) turns
an epic or parent work item into item specs; the `units` step schedules them
as a dependency DAG in `_run_units_step`:

- `depends_on` names blockers by ref or URL. A child starts once every blocker
  in the run reached its pipeline's success verdict (`merged`; `plan-written`
  for `ticket-plan`; `all-green` for `implement`). A blocker that ended
  anything else marks its dependents `blocked` with `blocked_by`, transitively.
  A blocker outside the run is logged and not waited for; a cycle fails the step.
- Up to `concurrency` children run at once. Children that share a `serialize`
  key in the same checkout never overlap.
- `on_child_failure: stop` starts no new child after a `failed`, `partial` or
  `exhausted` one; the rest end `skipped` with the reason.
- A terminal tracker `state` (Done, Canceled, Duplicate, ...) skips the child.
- `repo` targets another repository: the `repo_paths` input
  (`owner/name=/abs/path`), else a sibling of the project checkout whose
  `origin` matches. That child runs in `<run dir>/worktrees/<repo>/<branch>`
  off its repository's default branch, with ledger key `<repo>/<branch>`. No
  checkout found: `skipped`, never cloned.

### No GitHub remote

Before any unit runs, `_run_units_step` classifies the `origin` remote
once (`phases/remote.py`, `detect_remote`) and stores it on
`config["remote"] = {kind, host}`, logging one line:

- `remote: origin is GitHub (<host>)` - `kind: github`.
- `remote: no origin remote; push, pr, request-review and watch are skipped` - `kind: none`.
- `remote: origin is <host>, not GitHub; pr, request-review and watch are skipped` - `kind: other`.

`github` is `github.com` / `www.github.com` / `ssh.github.com`, any
`*.ghe.com`, or a host `gh auth status --hostname <host>` accepts (a
GHES the user is logged into). An SSH host alias is resolved with
`ssh -G` first. The URL is never logged (it can embed credentials); only
the host is. Phases read the result via `remote_of(ctx)`, which defaults
to `github`, so a direct phase test or an older caller keeps today's
behavior. Resume re-detects, so adding a GitHub `origin` and resuming
continues into `push` / `pr`.

For the branch-owning pipelines (`ticket`, `plan`) the units loop skips
phases by kind:

| Kind | Phases skipped | Result |
|---|---|---|
| `github` | none | full pipeline |
| `other` | `pr`, `request-review`, `watch` | branch pushed to origin, no PR; verdict `no-pr` |
| `none` | `push`, `pr`, `request-review`, `watch` | branch committed locally, no push; verdict `no-pr` |

`claim` and `worktree` adjust too: with `none`, `claim` skips the
`gh pr list` merged probe and the `git ls-remote` "taken" probe (local
branch / worktree only), and `worktree` skips `git fetch origin` and
accepts a local-only base (the "push it to origin first" refusal is
`github`-only because only a GitHub PR needs the base on origin).
`resolve_base` calls `gh repo view` only for `github`, else falls back
to `origin/HEAD`, then local `main` / `master`. The `pr` pipeline's
`claim` ends the unit `skipped` (`no-github-remote: ...`) before any
`gh pr view`. Each `no-pr` unit keeps its worktree; the step summary
appends ` no-pr=N`.

### Model phases

| Phase | Mode | Default timeout | Pinned default when no group | Pre-granted tools |
|---|---|---|---|---|
| `plan` | `auto` | 30 min | claude / opus / high | Read, Glob, Grep, Write, Edit, `Bash(git:*)`, `Bash(gh:*)`, `Bash(ls:*)`, WebFetch, WebSearch |
| `implement` | `full-access` | 180 min (`implement_minutes`) | claude / opus / high | edit tools, build tools (`git`, `npm`, `npx`, `pnpm`, `yarn`, `bun`, `make`, `just`, `go`, `cargo`, `python3`, `pytest`, `cd`, `cat`, `ls`), Task, Agent |
| `review` | `auto` | 30 min | claude / opus / medium under `low`, else high | Read, Glob, Grep, Write, Task, read-only `git` subcommands |
| `fix` | `full-access` | 45 min | implement's group | edit and build tools, `Bash(gh:*)` |
| `watch` | `full-access` | 15 min | claude / haiku | edit tools, `Bash(gh:*)`, `Bash(git:*)`, `Bash(date:*)` |

The step's `timeout` and `max_turns` apply to every phase. The `implement_minutes` cap wins over `timeout` for the `implement` phase. Prompts are
templates under `engine/wise_engine/prompts/units/` (`ticket/plan.md`,
`plan/plan.md`, `shared/{implement,review,fix,watch}.md`); the
workflow hands them `guidance`, `decisions`, the ticket block or seed
plan, and paths. Structured results:

| Phase | Schema |
|---|---|
| `plan` | `{plan_path, status: ready \| insufficient-context \| no-access, blueprint_path?}`. `no-access` fails with `plan-no-access`; `insufficient-context` fails with `plan-insufficient-context` and records the `BLUEPRINT-<ref>.md`. |
| `implement` | `{waves, tasks, done, failed, commits}`. `done == 0` or no new commits fails the unit. |
| `review` | `{findings, blocking, verdict: approve \| changes-requested}`. |
| `fix` | `{fixed, skipped, commits}`. Commits are counted by git, not trusted. |
| `watch` | `{ci: green \| red \| pending, bot_reviews: resolved \| open \| stuck \| pending, human_comment, merged, verdict: ready \| wait \| fix \| blocked \| needs-human}`. |

### Loops and caps

| Cap | Default (`CAP_DEFAULTS`) | Used by |
|---|---|---|
| `max_review_cycles` | 2 | review -> fix cycles before pushing anyway (`review.converged: false`). |
| `max_fix_attempts` | 3 | fix + push rounds in the watch loop; exhaustion -> `exhausted`. |
| `watch_minutes` | 45 | wall clock of the watch loop; at the cap: `all-green` when the last CI was green, else `exhausted`. |
| `watch_poll_seconds` | 60 | sleep between watch passes. |
| `watch_stable_passes` | 2 | consecutive passes with CI green, the local review approved for the head and no open bot item before merging. |
| `implement_minutes` | 180 | time limit of the `implement` phase child, in minutes. When set, it wins over the step's `timeout`. |

A cap applies only when the step lists it in `caps` and
`profiles.medium.caps` sets it; otherwise the default. Watch loop per
pass: `merged` -> `merged`; human comment or `needs-human` ->
`human-intervention`;
`blocked` -> `blocked`; red CI or open bot reviews -> fix and push (a
fix without a commit -> `partial`). Before each watch-loop push the
engine checks that HEAD descends from `origin/<branch>`; a fix pass that
rebased or amended pushed commits is rebuilt without force (back to
`origin/<branch>`, the base merged in when the fix brought it in, with
conflicts taking the fix pass's resolution, then the fix commits origin
lacks, by patch id, cherry-picked on top); a replay whose tree differs
from the rewritten head's publishes that tree as one commit on
`origin/<branch>` instead; a failed replay restores the rewritten head
and ends the unit `non-fast-forward`. The engine never triggers a remote
review: it only observes the state of each review bot configured on the
repo for the head (`phases/verify.py`, rules in
`references/pr/review-verification.md`; ledger
`watch.verification.<provider>.<head>`) and holds the pass while that
bot's own review runs or a trigger someone else posted is unanswered
(15 minutes); a silent or stuck bot blocks nothing. Once per new head,
when CI is green and no bot item is open, the `review` phase runs the
local review (the 3-lens panel, same prompt as the pre-push gate; in
`ticket` / `plan` a converged pre-push review already covers the first
pushed head): `changes-requested` -> fix and push (counts against
`max_fix_attempts`), `approve` covers the head (`watch.reviewed_sha`).
A pass counts toward the stable target only with CI green, the local
review approved for the head and no open bot item; stable target
reached -> `gh pr merge --squash` (then `--merge` when squash is
disallowed) -> `merged`, else `all-green`.

Verdicts: `merged` \| `all-green` \| `blocked` \| `partial` \|
`exhausted` \| `non-fast-forward` \| `human-intervention` \| `failed` \|
`skipped` \| `no-pr` (no GitHub remote; see
[No GitHub remote](#no-github-remote)). `non-fast-forward`: a fix pass
after the first push rewrote commits origin already had and the engine
could not replay its commits on `origin/<branch>` (it never force-pushes;
the rewritten head stays in the worktree). Only
`merged` removes the worktree; every other verdict keeps it for a human.
On resume `claim` and `worktree` re-run, other completed phases are
skipped, a unit with a verdict is skipped.

## MCP tools

Server `wise-engine` uses a fixed managed launcher under
`$HOME/.wise/bin/wise-engine`. `/wise-init` registers it for the
current host. The bundled `.mcp.json` is empty to avoid duplicate transports.
The tool schemas and descriptions are in `engine/wise_engine/mcp_server.py`.

| Tool | Params | Returns |
|---|---|---|
| `wise_preflight` | `workflow`, `cwd`, `answers?`, `context?`, `interactive?` | By default, opens MCP form UI for each question and returns `questions: []` plus `answers`; pass conversation context on every staged call so input defaults remain available. Fails with `INTERACTIVE_UI_REQUIRED` when the host lacks form support. `interactive: false` returns the raw `{workflow, version, questions, defaults, requires_missing}` questionary for API clients. Read-only. |
| `wise_run` | `workflow`, `cwd`, `answers`, `context`, `inputs` | `{run_id, status: running}`. Errors: `WORKFLOW_NOT_FOUND`, `WORKFLOW_INVALID {issues[]}`, `REQUIRES_MISSING {missing[]}`, `MISSING_ANSWERS {missing[], questions[]}`, `AUTH_REQUIRED {login_cmd}`. |
| `wise_wait` | `run_id`, `after?`, `timeout_ms?` | `{events, status, gate?, done}`. Returns at once for `gated` and `paused`. |
| `wise_answer` | `run_id`, `gate_id`, `value` | `{accepted}`; `GATE_STALE`. |
| `wise_status` | `run_id?`, `limit?`, `cwd?` | One `RunSummary` (`run_id, workflow, status, started_at, last_activity_at, completed_at?, cwd, gate?, children?, usage_total?`) or, without `run_id`, the runs that still work or wait and the newest completed or cancelled runs (`limit`, default 50, at most 1000), newest activity first. `cwd` keeps the runs of one project. |
| `wise_cancel` | `run_id`, `reason?` | `{status: cancelled}`. |
| `wise_nudge` | `run_id`, `step`, `message` | `{delivered}`. |
| `wise_resume` | `run_id` | `{run_id, status}`. |

Errors come back as `{"error": {code, message, ...}}`. Codes:
`WORKFLOW_NOT_FOUND`, `WORKFLOW_INVALID`, `RUN_NOT_FOUND`, `GATE_STALE`,
`HARNESS_UNAVAILABLE`, `AUTH_REQUIRED`, `BUDGET_EXCEEDED`,
`WORKTREE_CREATE_FAILED`,
`DAEMON_VERSION_MISMATCH`, `NOT_IMPLEMENTED`, `ALREADY_RUNNING`,
`TOKEN_INVALID`, plus `DAEMON_UNAVAILABLE` and `STALE_INSTALLATION` from the MCP
server itself. `STALE_INSTALLATION` comes from `wise_preflight` and `wise_run`
when the host binding now selects another install than the one this MCP process
loaded at launch, for example after `claude plugin update`. The error names both
roots. Reconnect the `wise-engine` server or start a new session. Other tools
keep working, so runs that already started stay reachable.

## CLI

`"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" <command>` uses the managed
Python runtime. Standalone session/profile/history/supervision commands use
`python3 "$WISE_PLUGIN_ROOT/scripts/wise-helpers.py" <command>`, where
`WISE_PLUGIN_ROOT` is the loaded installation resolved through host control.

| Command | Purpose |
|---|---|
| `preflight <workflow> [--answers <json>] [--context <json>] [--cwd] [--interactive]` | The questionary spec for the answers so far. `--interactive` collects every staged answer in the terminal TUI and returns them without starting a run. |
| `compile-check <workflow>...` | Validate definitions; exit 1 on any error. Issues carry `path`, `level`, `message`, `hint`. |
| `migrate <workflow.yaml> [--write] [--out <path>]` | Rewrite v1 as v2. Dry run by default; `--write` keeps `<file>.v1.bak`; exit 1 when the result still has errors. |
| `list-defs` | Bundled and user definitions (`name`, `source`, `path`). |
| `run <workflow> [--cwd] [--answers <json>] [--context <json>] [--input k=v] [--interactive] [--follow] [--timeout-ms]` | Start a run through the daemon. `--interactive` asks every preflight question in the terminal instead of filling defaults for a script; `--follow` streams events and answers gates from stdin. |
| `wait <run_id> [--after] [--timeout-ms]`, `status [run_id]`, `answer <run_id> <gate_id> <value>`, `cancel <run_id> [--reason]`, `resume <run_id>`, `report <run_id>` | Daemon client commands. `report` prints verdicts, units and usage per pool. |
| `daemon serve\|start\|stop [--now]\|status` | The background daemon. Its handshake id is `<plugin version>+<10-hex sha1 of engine/src>`, so any engine code change (a reinstall, a branch checkout) makes the next client stop the old daemon when idle and start the current code. A long-lived MCP server re-reads that id from disk before every `wise_preflight` / `wise_run`, so a plugin update under an open desktop session also replaces the daemon. |
| `setup-host --host <host> --plugin-root <path> [--apply]` | Preview or apply managed host registration. |
| `refresh-host --host <host> --plugin-root <path>` | Refresh an unchanged Wise-owned registration from the loaded skill after upgrade. For Claude it also migrates a pinned binding to a `source` binding that follows `installed_plugins.json`. |
| `host-doctor --host <host>` | Inspect local registration; native host connection requires a separate probe. |
| `host-rollback <transaction>` | Restore exact prior config bytes if files have not changed. |
| `nudge <run_id> <step> <message>` | Forward user steering to a running step. |
| `mcp [--no-start]` | The stdio MCP server used by managed host registration. |
| `unit-mcp [--token <t>]` | The child-side MCP server. |
| `auth [harness...] [--json]` | Per harness: binary on PATH, subscription login, login command. Exit 1 when `claude` is missing or logged out. Read by `/wise-init`. |
| `models [harness...] [--text] [--catalog-only]` | The models per harness: `id`, `label`, `description`, `efforts`, `source`. The predefined catalog rows come first, then the models an installed harness reports (`grok models`, `agy models`), in the harness's own order; `--catalog-only` skips the harness probes. Read by the `--on` dispatch reference (`references/dispatch.md`) so skills never hardcode a model list. |
| `dispatch --harness <h> --prompt-file <path> [--model <id>] [--effort <e>] [--mode <m>] [--cwd <dir>] [--timeout-s <n>] [--add-dir <dir>] [--allowed-tools <a,b>] [--text] [--relay]` | `--relay` is mandatory for skill `--on` dispatch: returns a daemon run ID immediately and gives the child the normal Wise question channel. The main harness follows `wait`, collects gate answers through native UI or permitted text fallback, and uses `answer` or `cancel`. On completion, `status.dispatch_result` contains the provider result. No automatic provider retry or fallback. Without `--relay`, the legacy noninteractive command prints one JSON result (`ok`, `exit`, `verdict`, `text`, `usage`, `warnings`) without a daemon or question channel. Unsupported effort is a usage error. |
| `version`, `help` | |

Options: `--json` (default) \| `--text`, `--user-root <dir>`,
`--bundled-root <dir>`, `--data-root`, `--socket`, `--no-start`. Exit
codes: 0 ok, 1 error or run failed / cancelled, 2 not found, 64 usage,
69 daemon unavailable, 70 internal, 75 daemon already running.

## Environment

| Variable | Effect |
|---|---|
| `WISE_HOME` | The Wise root: one folder for the launcher, the Python environment, the settings and the data. It wins over each other source (see [Where things live](#where-things-live)). |
| `XDG_DATA_HOME`, `XDG_CONFIG_HOME`, `XDG_RUNTIME_DIR` | Data root, engine config, socket location. |
| `CLAUDE_PLUGIN_DATA`, `WISE_DATA_DIR` | User definitions root (see [Where things live](#where-things-live)). |
| `WISE_EFFORT_CEILING` | Policy ceiling overrides. |
| `WISE_RUN_HISTORY_CAP` | Completed and cancelled runs kept per cwd, default 25. `off` or `0` keeps all. |
| `WISE_RUN_HISTORY_MIN_AGE_S` | An ended run is never pruned before this age in seconds, default 86400. |
| `WISE_SESSION_STALE_SECS` | Seconds since `last_activity_at` after which a non-terminal run tagged with the same harness session counts as abandoned rather than a conflict, default 1800. |
| `CLAUDE_CODE_SESSION_ID`, `WISE_SESSION_ID` | Session id the profile store is keyed on (else newest transcript, else `local-<cwd-slug>`); skills only. |
| `WISE_STEP_TOKEN`, `WISE_ENGINE_SOCKET`, `WISE_DATA_ROOT` | Set by the engine in every child for `unit-mcp`. |

## Authoring

`/wise-workflow-create <free-form prompt>` automatically derives the name,
settings, steps and dependencies. For example,
`/wise-workflow-create Review the current branch, fix findings, and run tests`
drafts those steps, then asks harness, model and supported effort for each model
step in order. These questions prefer the host's GUI/TUI single-choice
pickers, just like predefined workflow preflight, with selectable options. If no
permitted picker or rendered MCP form is usable, the main harness collects
explicit text answers with the same catalog and ordering. No partial workflow
is saved. Non-model steps need no tuning. Models without effort controls
omit effort. Use `--name <name> <prompt>` to supply a name; the legacy lone name
uses the workflow description from the conversation.

After those selections, the skill validates and saves `workflow.yaml` and
`README.md` in the user definition root without further authoring questions.
Bundled storage requires an explicit request. Runtime inputs and provider
permissions remain run preflight questions; creation never starts a run.

To author a definition manually:

1. `mkdir <user root>/<name>` and write `workflow.yaml`.
2. `"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" compile-check <path>`
   until it prints no errors. Warnings (`until`, `group` on a bash
   step, unknown keys) are allowed but mean something is ignored.
3. `"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" preflight <name>` to
   see the questionary a conductor will render.
4. Run it with `/wise-workflow-run <name>`.

Rules that keep runs cheap and resumable: children see only their
prompt, so hand results between steps through `schema` outputs and
files under `{{run.dir}}`; ask every user decision at pre-flight
(inputs with `validate`, an `ask` escape value, `when:` guards on the
mid-run `ask` step); pin `control-mode: synchronous` only when the
workflow has no `approval` step that needs a human. The repo validator
(`just validate`) calls the canonical Python definition validator on every
bundled definition. Bundled workflows:
`example-workflow` (every step type), `ticket-plan`, `ticket-auto`,
`impl-plan-auto`, `pr-watch`, `impl-plan`, `code-review` (see their
READMEs).

## Resume limits

`resume` changes interrupted `running` steps to `pending` and continues the DAG.
It preserves completed work and steps already marked `failed`; it does not retry
failed steps. A failed run with no runnable pending work immediately fails again.
Review previous side effects before correcting the cause and starting a new run.
Answer a gated run's gate instead of resuming it.

## Migration from v1

```
"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" migrate <workflow.yaml>            # dry run: prints the v2 YAML and the notes
"$HOME/.wise/bin/wise-engine" --wise-host "$WISE_HOST" migrate <workflow.yaml> --write    # in place, original kept as <file>.v1.bak
```

Rules (`migrate.py`):

| v1 | v2 |
|---|---|
| `version: 1` or missing | `version: 2` |
| `project-selection: prompt` / `any` | `ask` / `none` |
| `agents:` | dropped |
| `requires: [{plugin: x}]` | `requires: {plugins: [x]}` |
| `preflight.rename_session`, `.tuning`, `.step-select` | dropped |
| `control-mode: wave-sync` / `auto-advance` / `prompt` | `interactive` |
| `preflight.worktree: prompt` | `current` (warning) |
| tuning group `default: "opus / high"` | `default: {harness: claude, model: opus, effort: high}` |
| tuning group `steps: [a, b]` | dropped; `group: <id>` set on steps `a`, `b`; a missing default is derived from a bound step's pins, else `{harness: claude}` with a MANUAL note |
| profile tuning `"default"`, `step-preset`, `skip`, `team-mode` | dropped (warning) |
| input `options: [a, b]` | `validate: ^(a\|b)$`, labels folded into `prompt` |
| input named `ticket`, `ticket_id`, `tickets` / `guidance`, `config_prompt` | `from-context: ticket[].ref` / `guidance` |
| `step-select.optional` objects, `presets` | ids only, `label` to the step's `description`; presets dropped; a multi-step entry is MANUAL |
| `type: prompt` / `interactive` / `supervised-prompt` / `skill` | `type: agent` |
| `agent: <role>` | prompt prefix "Act as the wise `<role>` agent (see `${CLAUDE_PLUGIN_ROOT}/agents/<role>.md`)"; a team is folded to the lead plus lenses with a MANUAL note; `auto` / `off` dropped |
| `until: "^(a\|b)$"` | `schema {properties: {<output>: {enum: [a, b]}}}` plus `outputs`, prompt instruction appended; a non-enum regex keeps `until` with a warning |
| `max_iterations: n` (1..10) | `max_turns: n`, else dropped |
| `command` | `run` |
| `cwd` other than `{{project.path}}` | `cd "<cwd>" \|\| exit 1` prefixed to `run` |
| `success` | dropped (exit code 0) |
| `question` | `message` |
| `header` | dropped |
| `skip_label`, `confirm_label`, `confirm_value` | `options` (plus `allow_text: true` when no confirm label) with a MANUAL note about `when:` guards |
| `when: [a, b]` | `when: "a && b"` |
| step `model` / `effort` / `harness` equal to the group's | dropped; `model: inherit` dropped |
| `surface` | dropped |
| `skill` with `payload` | prompt "Run /<skill> with: <payload>", `harness: claude`; without payload the `skill:` sugar stays |

Manual after migration: `interactive` bodies that asked the user
mid-run (use `wise_ask` from the child, or pre-flight inputs plus
`when:`); `supervised-prompt` watchdog settings (use `timeout` and
`stale_after`); teams (one lead child, or several `agent` steps in one
wave); `surface` output review (write a file under `{{run.dir}}` and
mention it in the verdict); anything the notes mark MANUAL. Legacy v1
runs (`state.yaml`) are unsupported for execution or resume. Their files are
preserved unchanged. Review completed side effects, migrate the definition and
start a new run. The importer preserves source comments, keeps dry-run as the
default and reports unsupported conversions with manual warnings. The old
`workflows.py` mutation commands and prose conductor are retired.
