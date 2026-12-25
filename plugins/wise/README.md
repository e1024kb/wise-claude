# wise — a Claude Code copilot

A Claude Code plugin that ships everyday git / PR / ticket-planning /
workflow automation as a suite of first-class, autocomplete-visible
slash commands. Every command is flat (`/wise-init`, `/wise-workflow-run`,
`/wise-pr-create`, …); the bare `/wise` command is a discovery aid and
natural-language classifier, not a dispatcher.

`wise` ships a workflow engine, shared scripts, and every action skill
(`/wise-init`, `/wise-workflow-*`, `/wise-skills-*`, `/wise-pr-*`,
`/wise-commit-*`, `/wise-insights-*`, `/wise-feedback`) plus the
`wise-estimation`, `wise-markitdown`, and `wise-code-comments`
reference skills, the
`wise-human-writing` and `wise-tickets` hybrid skills (auto-consulted
references + `/wise-human-writing` rewrite and `/wise-tickets`
restructure commands), and the
`/wise` natural-language helper. The `/wise-insights-*` trio is a local self-improvement loop
that learns reusable skills from your own session history — see
[`docs/wise/insights.md`](../../docs/wise/insights.md). Turning a
tracker ticket into a plan — or autonomously all the way into a PR —
is handled by the `ticket-plan` / `ticket-auto` bundled workflows
(see Workflows below).

wise also bundles companion tooling (dependent plugins) that its skills
rely on, so `/plugin install wise@wise-claude` sets up
everything a wise skill needs in one step. See
[**Bundled tooling**](#bundled-tooling) below.

## Install

Claude Code:

```
/plugin marketplace add e1024kb/wise-claude
/plugin install wise@wise-claude
```

Codex, from a terminal rather than the Codex prompt:

```bash
codex plugin marketplace add e1024kb/wise-claude
codex plugin add wise@wise-claude
```

Update in place:

```
/plugin uninstall wise --keep-data
/plugin install wise@wise-claude
/reload-plugins
```

For Codex, refresh the marketplace and reinstall from a terminal:

```bash
codex plugin marketplace upgrade wise-claude
codex plugin remove wise@wise-claude
codex plugin add wise@wise-claude
```

`--keep-data` preserves your workflow definitions across the reinstall.

### First-time setup

Run once after installing:

```
/wise-init
```

The engine requires Python 3.11+ and manages its pinned packages in an external
versioned environment. Install and authenticate the provider CLI you select;
`gh` is required for GitHub phases. Standalone session/profile/supervision and
insights helpers remain stdlib-only. Host-specific setup and MCP registration
instructions are finalized in P6 of the
[Python engine plan](../../docs/plans/python-workflow-engine.md). The
engine daemon (`wise-engined`) starts on demand from the managed host
registration for `wise-engine`; a `DAEMON_UNAVAILABLE` error from any
`wise_*` tool means the runtime is missing: run `/wise-init`.

## Commands

Every skill follows [model fallback](references/workflow-host-control.md#model-fallback)
when its preferred model or delegation route is unavailable. The main harness
offers the current model and verified alternatives through its GUI/TUI; children
relay that decision. This required selection is an exception to routine no-prompt
behavior, not permission to bypass review, commit or merge gates.

Every action is its own flat slash command. Typing `/wise-` and
hitting Tab in Claude Code's slash menu fans out to every command
below.

| Invocation | Description |
|---|---|
| `/wise-init` | Setup and dependency checks. Host-specific registration guidance is finalized with the P6 setup work. |
| `/wise-skills-create <skill-name>` | Scaffold a new action or reference skill via Claude Code's `skill-creator`. Marketplace-repo only. |
| `/wise-skills-edit <skill-name>` | Modify an existing wise skill. Refuses to edit the `/wise` helper. Marketplace-repo only. |
| `/wise-workflow-list` | List bundled + user workflow definitions. |
| `/wise-workflow-create <prompt>` | Infer steps from a prompt, select harness/model/effort per step, then validate and save. |
| `/wise-workflow-run [<workflow-name>]` | Start a workflow run on the wise engine. The main conversation is the conductor: pre-flight questions, run context, one line per event, gates. |
| `/wise-workflow-resume [<run-ulid>]` | Resume a paused or failed engine run, or answer a gated one, then follow it. |
| `/wise-workflow-status [<run-ulid>]` | List engine runs, or show one run and its open gate. |
| `/wise-workflow-remove <name>` | Delete a user workflow (bundled ones are immutable). |
| `/wise-commit-message [--copy]` | Draft a Conventional-Commits subject line from the pending diff. Read-only — drafts and hands back. |
| `/wise-commit` | Stage every working-tree change (`git add -A`), draft the subject, run `git commit`. Local only. |
| `/wise-commit-push` | Same as `/wise-commit`, then `git push`. Refuses `main` / `master`. |
| `/wise-pr-create` | Create or refresh a PR for the current branch. |
| `/wise-pr-add-reviewers` | Request human reviewers (CODEOWNERS, recent authors, org members) on the current branch's PR. Never requests a review bot. |
| `/wise-pr-watch` | Watch CI + drive fixes to green; handle comments from review bots configured on the repo and run wise's local review on each new head. |
| `/wise-code-review [working \| branch \| <pr-number> \| <pr-url>] [--base <branch>] [--apply \| --report \| --comment]` | Review the branch's commits, the branch plus uncommitted work, or a PR of this repository with wise's 3-lens code review team (correctness, security, tests), a curator and an optional verifier - conducts the bundled `code-review` workflow, so pre-flight asks harness, model and effort per role. Then applies the kept findings, writes them to a file, or posts them as one PR comment review. Never pushes, never requests a remote review bot. |
| `/wise-pr-create-auto` | Autonomous `/wise-pr-create` — create/refresh a PR with no prompts (base = repo default branch). |
| `/wise-pr-watch-auto [<max-fix-attempts>] [--minutes <n>]` | Autonomous `/wise-pr-watch` - conducts the bundled `pr-watch` workflow: the engine polls CI and any review bot configured on the repo, runs wise's local review (the 3-lens code review team) once per new head, fixes what they raise, pushes, and merges when green, locally reviewed and quiet (branch protection respected). Never triggers or requests a remote review. Pre-flight asks harness, model and effort per phase (watch, fix, review, report); a human comment stands the run down. |
| `/wise-ship [<max-fix-attempts>] [--minutes <n>]` | Ship the current branch with one command: commit every change, push (sets the upstream of a new branch), create or refresh the PR, then conduct the bundled `pr-watch` workflow until the PR is merged. On `main` / `master` / the default branch it first moves the work to a new feature branch; it refuses `release*`. A required approval is never bypassed: the run ends as `SHIP: waiting-approval` and reports that the PR is green and waits for another person. Pre-flight asks harness, model and effort per phase; a comment from another person stands the run down (a comment from your own GitHub account does not). |
| `/wise-implement-plan-auto [<plan-file>]` | Autonomously implement a `PLAN-*.md` on the checked-out branch — conducts the bundled `impl-plan` workflow: task waves as atomic commits, each task tidied and validated, nothing pushed. Pre-flight asks harness, model and effort for the implementer. |
| `/wise-simplify-auto` | Autonomously simplify recently-modified code and commit it — the lightweight per-commit tier of the two-tier quality model as a standalone, decision-free building block (the `code-simplifier` agent on Claude Code when installed, otherwise the same cleanup inline on the current model, then drafts a Conventional-Commits subject and commits). Works on every harness. NO prompts, never pushes. |
| `/wise-ste [<draft, file, or pointer>]` | Rewrite a draft, a file, or the last response in ASD-STE100 Simplified Technical English and return it without posting. The shared rules live in `references/ste100.md`; the session hook and the `wise:ste` output style apply the same rules. |
| `/wise-human-writing [<draft or pointer>]` | Rewrite a draft into the plugin's human-first outbound style — the command half of the `wise-human-writing` hybrid skill (see [§ Skills](#skills)). |
| `/wise-tickets [<ticket-ref or draft>]` | Restructure an oversized ticket or draft to the canonical ticket shape, and — when asked — apply it back to the tracker; the command half of the `wise-tickets` hybrid skill (see [§ Skills](#skills)). |
| `/wise-conductor [<free-form prompt> \| --resume [<id>]]` | Coordinate many parallel threads from one main session: one `ticket-auto` thread per tracker ticket, one plain thread per topic. A thread is a child session of the conductor (a T3 thread in T3 Code), and a plain "thread" from the user means a conductor thread first. Asks the setup once (harness, model and effort per step, base branch rule per ticket, merge policy, PR state, unattended questions, overlap, tracker write-back) and reuses it for every thread. Autonomous: runs each named ticket from start to merge in dependency order, with no questions, and reports each merge. Turns feedback into new tickets and holds the dependent work. Keeps a persistent ledger and verifies each PR before it reports. In Claude Desktop the threads nest under the conductor in the sidebar; elsewhere they run as background agents or engine runs. Finished threads are archived by the conductor itself: it asks each thread whose PR is merged or closed if all is done, verifies the `DONE: yes` against GitHub, archives the thread and reports it with one `ARCHIVED` line. |
| `/wise-supervise [<team-name>]` | Attach a watchdog / supervisor loop to a running team of background agents — probe each member, nudge the idle-but-unfinished or off-goal ones, escalate the persistently stuck. The automation of manually typing "ping all your subagents, are you on track?". |
| `/wise-revise [<what to improve / which scope>]` | Investigate a scope (folder · component · whole project) against a free-form improvement intent, read-only; rank findings by leverage; write self-contained `PLAN-*.md` plans + an index into `docs/plans/` for you to execute later. Never edits source, never runs a plan. |
| `/wise-grill [<ticket-or-doc-url \| ticket-id \| free-form prompt>] [<extra guidance>]` | Deep-research ANY underspecified subject — a tracker ticket, a doc link (Confluence / Notion / RFC / Google Doc), or a free-form prompt / question — across every reachable source: tracker comments + screenshots, wiki, Slack, Drive, design files, the codebase + git history. Classifies the input first, then forks by type: a ready `docs/plans/PLAN-<ref>.md`; a `BLUEPRINT-<ref>.md` with targeted questions (per-person for tickets / docs, asked inline for prompts); or, for a pure question, a researched `ANSWER-<ref>.md` (re-run with the answers to upgrade a blueprint). Facts get researched; only decisions get asked (budget 5, cap 7). Read-only against every external system. |
| `/wise-feedback [<feedback-text>]` | File a feedback / bug / suggestion issue against `e1024kb/wise-claude` via `gh` — drafts Problem / Summary / Proposal from your prompt + current Claude Code session context, auto-attaches OS / Claude Code version / current git project, previews before submit. Tags `feedback`, assigns to `@e1024kb`. |
| `/wise-exec-on-harness [--on <harness>] [--model <id>] [--effort <e>] [--mode ask\|auto\|full] [--p\|--prompt] <prompt>` | Run one free-form prompt as a headless child on any supported harness (`claude`, `codex`, `grok`, `antigravity`) via the engine's `dispatch --relay`. First action is a host inventory (which supported harnesses are installed and logged in): a `--on` value is validated against it, otherwise the ready harnesses are offered as a picker. Every other omitted option (model, effort, permission mode) is asked through a GUI/TUI picker, and a missing prompt is asked last as free text; otherwise the prompt is the trailing text or the value of `--p` / `--prompt`. Gates relay to you; the child's answer is printed in full. |
| `/wise-profile [low\|medium\|max]` | Set the session's token-budget profile — read by profile-sensitive skills and workflows to scale model tiers, optional research scope, reviewer-panel size, and retry caps. `medium` (default) = the standard behavior; budget only, never correctness rules (commit conventions, refusals, review gates unchanged). Bare invocation shows a picker. |
| `/wise-communicator [on \| off \| status \| health \| log \| set <key> <true\|false> \| <what to send to whom>]` | Turn Wise messaging on or off, show the connected sessions, and send or ask through this session's communicator. Sessions on this machine exchange info, context, requests and (parent to child, opt-in) commands through the local hub `wise-hubd`, with stored, processed and dead receipts. Off by default, no network. See [Wise messaging](../../docs/wise/messaging.md). |
| `/wise-fork [<new goal>]` | Reorient a forked session — inherited context becomes read-only background, every in-flight task/promise from before the fork is dropped (the original session owns them), remembered file state is distrusted (parallel session may touch the same tree), and a fresh git baseline is snapshotted. Optionally starts straight on a new goal. |
| `/wise-continue [<what to do first>]` | Continue the work of the session after an interruption (network drop, crash, usage limit, stopped turn). Checks the real state first (git, the PR, background work, engine runs), so a step that had finished is not repeated. Prints every open question with a `Q` code, then continues each task that does not wait for an answer. The command is not an approval: an action that waited for one stays in the open questions. |
| `/wise-report [--full] [--save]` | Verified session status report — recalls claims from memory/context, verifies each against git, `gh` PR/CI state, wise workflow runs, and files, then emits a ref-coded report (F facts, A actions, Q questions, R risks, L leftovers, P postponed) with evidence tags; unproven claims marked `(unverified)`. `--full` expands detail, `--save` writes a handoff file that survives compaction. |
| `/wise-insights-mine [--here] [--since <N>d] [--min-count <N>] [--include-automated]` | The self-improvement loop (harvest). Mines your local Claude Code session history for recurring task patterns and, once one recurs across enough distinct sessions, drafts it into a reusable skill under `~/.claude/skills/` — after you approve each candidate. Fully local; nothing leaves your machine. See [§ Self-improvement loop](#self-improvement-loop). |
| `/wise-insights-refine [--dry-run] [--min-jaccard <X>] [--include-external]` | The self-improvement loop (garden). Finds overlapping learned skills and, with your approval, merges them into one and retires the originals (reversibly). Acts only on wise-managed skills; never deletes hand-written ones. |
| `/wise-insights-reset [--skills] [--index] [--dry-run] [--restore <ts>]` | Reversible cleanup + rollback. Snapshots then removes the auto-created skills and/or the insights index, and restores any snapshot. Only wise-managed skills; never hard-deletes. |

### Self-improvement loop

> Both `/wise-insights-mine` and `/wise-insights-refine` require setup: run
> **`/wise-init`** once first. Until then they refuse to run. (The SessionEnd
> capture hook keeps recording in the background regardless, so the ledger is
> ready the moment you finish setup.)

`wise` learns from how you actually use Claude Code. A single SessionEnd
hook (`hooks/session-end-ingest.sh` — local, no LLM, no network, never
blocks exit) quietly records each finished session into a local ledger
under `~/.wise/insights/`, keeping only **redacted** prompt
text and tool **names** (never tool inputs).

Run `/wise-insights-mine` whenever you like. It clusters those sessions
by a deterministic recurring-vocabulary fingerprint, counts how many
distinct sessions each pattern appears in, hides machine-generated /
headless prompts, and surfaces the strongest recurring patterns over a
frequency threshold (default 3 sessions). For each candidate you choose
**Draft** (writes a starter skill to `~/.claude/skills/<name>/`),
**Dismiss** (suppressed forever), or **Skip**. Promoted and dismissed
patterns never resurface.

Drafted skills are written with `user-invocable: false`, so they stay **out
of your `/` slash-command menu** — Claude auto-invokes them in the background
when their `description` matches, but they never clutter your command list.
(Delete a skill's directory to remove it, or flip that frontmatter field if
you ever want to type it directly.)

Once you've accumulated learned skills, **`/wise-insights-refine`** is the
*garden* pass to mine's *harvest*: it enumerates your skills, finds overlapping
ones (deterministic token overlap, with the merge confirmed by you), and —
per-group — **merges** redundant skills into one aggregated skill and
**retires** the originals. Retirement is reversible: each retired skill is
copied to `~/.wise/insights/skill-backups/` first, and only
wise-managed skills (those carrying the provenance marker) are ever retired —
hand-written skills are suggestion-only. `--dry-run` shows the plan without
touching anything.

To clean up — or undo — the whole loop, **`/wise-insights-reset`** snapshots the
auto-created skills and/or the index (ledger, candidates, decisions) into a
timestamped restore point and then clears them. It's reversible: roll any reset
back with `/wise-insights-reset --restore <ts>` (existing skills are never
clobbered). Use `--skills` or `--index` to scope it. For an *irreversible* wipe
of the entire store (restore points included), the separate escape hatch is
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/insights.py" purge --yes`.

### The `/wise` natural-language helper

The bare `/wise` command is a discovery aid, not a router:

- **`/wise`** (no arguments) — prints the full catalog of every
  `/wise-*` command the plugin exposes, plus the reference skills
  Claude auto-consults. Useful when you know what the plugin can do
  in the abstract but can't remember the command name.
- **`/wise <free-form text>`** — e.g. `/wise open a PR`, `/wise show
  me running workflows`. Classifies the request against the live
  catalog via LLM judgement, proposes the best-matching `/wise-*`
  command through `AskUserQuestion`, and — on your confirmation —
  invokes it. Never routes silently; you always see the proposal
  before anything runs.

The catalog the helper reads is emitted by `scripts/engine.py
list-skills`.

## Workflows

A **workflow** in wise is a named, reusable, multi-step procedure
defined in YAML (schema version 2) and run by the Python engine
under [`engine/`](./engine/). You compose harness children, shell
commands and gates into a single `/wise-workflow-run <name>`
invocation. The engine runs as a per-user daemon (`wise-engined`,
started on demand by the plugin's `wise-engine` MCP server), spawns the
vendor CLIs headless (`claude -p`, `codex exec`, `grok -p`, `agy -p`)
under your existing logins, schedules the step DAG (steps whose
dependencies are all done run together), and persists every run under
`~/.wise/runs/<cwd-slug>/<run-ulid>/` (`state.json` +
`events.jsonl`, honours `XDG_DATA_HOME`). The main Claude, Codex, Grok,
or T3 Code harness is a thin conductor: it renders every pre-flight question
through its native GUI/TUI picker or rendered MCP forms. Every skill starts by
identifying its main/child role and current client controls. If no native tool
or rendered form is usable, the main harness asks in plain text and waits for
explicit answers, never opens a terminal. Codex init can offer to enable its
experimental native-question feature after consent, with a client restart required.
It hands the run
what it already knows (ticket bodies, guidance, decisions), prints one
line per engine event and answers gates. It never sees step output.
Interrupted runs resume from the ledger via
`/wise-workflow-resume <run-ulid>`.

Five step types: `agent` (one headless harness child with a `prompt`,
an optional JSON `schema` and named `outputs`), `bash` (deterministic
shell), `approval` (gate: approve / reject), `ask` (gate that records an
answer as an output), and `units` (the ticket -> PR and plan -> PR
pipelines as engine code: claim, worktree, plan, implement, review /
fix, push, PR, request review, watch, merge, cleanup).

Every fresh pre-flight first asks whether changes belong in the current checkout
or a separate worktree. Every `agent` step and every `units` phase binds to a **tuning group**
(`{harness, model, effort}` plus optional presets) that the pre-flight
questionary offers; **budget profiles** (`low` / `medium` / `max`, the
`/wise-profile` vocabulary) override groups and set the caps the
pipelines read. Models resolve through a retired-id table, a capability
clamp and a policy ceiling (Opus 5.5 and Opus 5.6 top out at `high`; override with
`WISE_EFFORT_CEILING`). The claude adapter expands the `opus`, `sonnet`,
`haiku` and `fable` aliases to the catalog ids before it starts a child.
Children run under the vendor's
subscription login unless a step says `auth: api-key`.

**Full reference** - the v2 schema, step-type semantics, the `when`
grammar, templating, harness / model / effort resolution, the gate
protocol, the run directory, the child channel tools, the unit
pipelines, the engine CLI and the v1 migration rules - lives in
[**`docs/wise/workflows.md`**](../../docs/wise/workflows.md). Start
there when writing your first workflow.

### Bundled workflows

Each bundled workflow ships with a README (linked below) that
documents what it does, its flow diagram, inputs, outputs, and
related skills.

| Workflow | Invocation | Summary |
|---|---|---|
| [`example-workflow`](./workflows/example-workflow/README.md) | `/wise-workflow-run example-workflow` | Reference workflow exercising every v2 step type, two tuning groups asked in stages, an input and a parallel wave. Safe to run. |
| [`code-review`](./workflows/code-review/README.md) | `/wise-code-review` (or `/wise-workflow-run code-review`) | Review the branch (`origin/<base>..HEAD`), the branch plus uncommitted work, or a PR's head: three parallel read-only reviewers (correctness, security, tests), a curator, an optional adversarial verification pass, then a fixer that applies the kept findings (`report` mode writes the findings file only, `comment` mode posts it as one PR comment review). Harness, model and effort per agent at pre-flight; never pushes, never requests a review bot. |
| [`ticket-plan`](./workflows/ticket-plan/README.md) | `/wise-workflow-run ticket-plan` | Tracker ticket → detect tracker + probe access → type-routed parallel research (design spec + related items + grill multi-source context sweep + codebase audit) → gap check (on gaps: a `BLUEPRINT-<ref>.md` with targeted questions) → autonomous decisions → SP-estimated implementation plan → setup. Every decision is a pre-flight input with an `ask` escape value. |
| [`ticket-auto`](./workflows/ticket-auto/README.md) | `/wise-workflow-run ticket-auto` | Autonomous ticket → PR pipeline as one `units` step: per ticket claim a branch and worktree, plan, implement, review / fix loop, push, PR, watch CI and any review bot configured on the repo, review each new head locally, fix, merge when green and quiet. No prompts after launch; one PR per ticket; anything not merged stays open for a human with its worktree kept. |
| [`conductor`](./workflows/conductor/README.md) | `/wise-conductor` | The setup of a conductor session: asks the policy questions once (base branch rule with release-field mapping, merge policy, draft PR, questions, overlap, auth fallback, tracker write-back) and records them, with the ledger, in persistent conductor state. Runs no model. |
| [`impl-plan-auto`](./workflows/impl-plan-auto/README.md) | `/wise-workflow-run impl-plan-auto` | The same `units` pipeline fed ready `PLAN-*.md` files (for example from `/wise-revise`): re-plan the seed at HEAD, implement, review, PR, watch, merge. |
| [`pr-watch`](./workflows/pr-watch/README.md) | `/wise-pr-watch-auto` (or `/wise-workflow-run pr-watch`) | Watch the checked-out branch's open PR on the engine: CI and any configured review bot polled, local review of each new head, fixes pushed, merge when green and quiet. Never triggers a remote review. Current checkout only. |
| [`impl-plan`](./workflows/impl-plan/README.md) | `/wise-implement-plan-auto <plan>` (or `/wise-workflow-run impl-plan`) | Implement one `PLAN-*.md` on the checked-out branch: task waves as atomic commits, nothing pushed. Harness, model and effort for the implementer at pre-flight. |

## Agent roster

`wise` ships a plugin-level roster of **SDLC role subagents** under
[`agents/`](./agents/), catalogued in [`AGENTS.md`](./AGENTS.md). Each is
a real Claude Code plugin subagent — after install they appear in
`/agents` and are invocable as `subagent_type: wise:<name>`:

| | | |
|---|---|---|
| `wise:ceo` | `wise:cto` | `wise:product-manager` |
| `wise:engineering-manager` | `wise:architect` | `wise:software-engineer` |
| `wise:qa-engineer` | `wise:security-engineer` | `wise:devops-engineer` |
| `wise:sre` | `wise:ux-designer` | `wise:technical-writer` |
| `wise:code-reviewer` | | |

The YAML v2 engine has no roster binding field: an `agent` step is one
headless harness child, and a Claude child reaches the roster through its
own `Task` / `Agent` tool when the prompt asks it to ("Act as the wise
`architect` agent", or "run three reviewers as `wise:code-reviewer`,
`wise:security-engineer`, `wise:qa-engineer`"). Each role carries scoped
`tools`, `model: inherit`, and a default `effort` tuned to its cognitive
load; add or edit a role per the procedure in [`AGENTS.md`](./AGENTS.md).
`plugins/wise/agents/*.md` is the single canonical source; the repo-root
[`AGENTS.md`](../../AGENTS.md) documents the roster for any agent reading
the repo's project instructions.

## Skills

A **skill** is the unit of work or reference content wise ships.
The plugin uses two shapes (see the Design notes section below for
the longer rationale):

- **Standalone slash-command skills** — the default shape for every
  action. User-invocable, shown in Claude Code's slash menu as
  `/<skill-name>` (e.g. `/wise-workflow-run`, `/wise-commit-message`).
  Frontmatter carries an `argument-hint:`; the skill body self-parses
  `$ARGUMENTS` as a raw string.
- **Reference / guidance skills** — auto-triggered by the user's
  prose (e.g. `wise-estimation` firing on "story points", or
  `wise-markitdown` firing on "extract the text from this PDF"). Not
  user-invocable; Claude consults them when the `description:` matches.
  `wise-code-comments` is one of these: the standing contract for
  every code comment and docstring wise writes - ELI5 wording,
  concise, present-tense facts only, no history.

Two skills are hybrids of the two shapes:

- **`wise-human-writing`** is the standing style contract for every
  outbound human-facing message: ticket descriptions and comments in
  any tracker, PR/MR comments on any code host, doc pages, chat
  messages. It auto-triggers whenever such content is being drafted,
  and is also invocable as `/wise-human-writing [<draft>]` to rewrite
  ("de-slop") an existing draft without posting it. Its sentences
  follow the shared ASD-STE100 rules in `references/ste100.md`.
- **`wise-tickets`** is the standing structure contract for every
  ticket created, edited, or broken down in any issue tracker:
  canonical sections (Summary, Goal, Scope with out-of-scope,
  Acceptance criteria, References, Labels, Estimate), per-repo/service
  breakdown with sensible aggregation, and estimates linked to
  `wise-estimation`. It auto-triggers on ticket work - reading and
  writing tickets through whatever tracker tooling the session has -
  and is also invocable as `/wise-tickets [<ticket-ref or draft>]` to
  restructure an oversized ticket (applied back to the tracker only on
  request). It composes with
  `wise-human-writing`: that skill governs voice and markup,
  `wise-tickets` governs ticket structure and scoping.

Two of the auto-triggered skills are full document-authoring
workflows rather than short reference docs:

- **`wise-prd-architect`** — drives a structured five-phase process
  for writing Product Requirements Documents. Auto-triggers on "PRD",
  "product spec", "feature spec", and similar prose.
- **`wise-trd-architect`** — the engineering counterpart, for
  Technical Requirements Documents. Auto-triggers on "TRD",
  "technical design", "architecture document", "system design".

Each ships its own `agents/` and `references/` files inside its
skill directory.

**You don't write skill frontmatter by hand** — that's what
`/wise-skills-create <name> [<...free-form description>]` is for.
It's a wizard that delegates to Claude Code's `skill-creator`, asks
you which of the two shapes fits (defaulting to standalone),
enforces the wise frontmatter conventions (narrow `allowed-tools`,
correct shape-specific fields), and writes the new SKILL.md into
`plugins/wise/skills/<name>/`. You can even **migrate an existing
Claude Code skill** into the plugin by pasting its intent and path
into the free-form tail.

To modify an existing skill, use `/wise-skills-edit <skill-name>`.
Same wizard, target the existing SKILL.md.

**Full author guide** — frontmatter rules per shape, the wizard
walkthrough, how to migrate a third-party skill — lives in
[**`docs/wise/skills-authoring.md`**](../../docs/wise/skills-authoring.md)
and [**`CONTRIBUTING.md §4`**](../../CONTRIBUTING.md#4-adding-an-action-to-a-plugin).

## Deeper reading

The plugin's architecture, data shapes, and workflow subsystem are
documented under [`docs/wise/`](../../docs/wise/):

- [`dispatcher.md`](../../docs/wise/dispatcher.md) — how the `/wise`
  natural-language helper classifies intent and the
  `scripts/engine.py list-skills` catalog protocol.
- [`skills-authoring.md`](../../docs/wise/skills-authoring.md) —
  adding or modifying wise skills via `/wise-skills-create` /
  `/wise-skills-edit`.
- [`workflows.md`](../../docs/wise/workflows.md) — the workflow
  engine: YAML v2 schema, step types, tuning and profiles, harness /
  model / effort resolution, gate protocol, run directory, unit
  pipelines, MCP tools, CLI, v1 migration.
- [`insights.md`](../../docs/wise/insights.md) — the self-improvement
  loop: `/wise-insights-mine` / `-refine` / `-reset`, the SessionEnd
  capture hook, the ledger / candidates / decisions data model, the
  provenance marker, the privacy/redaction model, and the engine CLI.

## Bundled tooling

wise is opinionated about dependencies: **anything a wise skill needs
to work, wise installs itself.** Users should never have to configure
a separate MCP server or plugin out of band just because a wise skill
wants to use one.

This is a load-bearing convention: every PR that adds a new wise skill
with an external tool dependency must also add that dependency to one
of the following mechanisms, and update the table below.

### What ships with wise today

| Dependency | Kind | Registered in | Used by |
|---|---|---|---|
| Python 3.11+ | Runtime for the Python v2 workflow engine; pinned packages in a managed environment outside the plugin | `engine/engine.sh` and `wise_engine.bootstrap` | Workflow execution, discovery, validation and migration |
| `wise-engine` MCP server | Eight parent workflow tools; starts the daemon on demand | Managed host registration through `/wise-init`; bundled `.mcp.json` is empty | Workflow conductor skills |
| `claude` CLI login (`claude auth login`); optionally `codex login`, `grok login`, `agy login` | CLI binaries - the harnesses the engine spawns headless under your subscription | probed by the engine before every run (`AUTH_REQUIRED` carries the login command); `/wise-init` checks every harness | every `agent` step and `units` phase |
| [`gh` CLI](https://cli.github.com) + `gh auth login` | CLI binary — authenticated GitHub client | `plugins/wise/scripts/init.sh` + `bootstrap-deps.sh` probes; registry cached by `/wise-init` | the `wise-pr-*` family of skills and the `ticket-auto` workflow |
| [`markitdown`](https://github.com/microsoft/markitdown) (`markitdown[all]` via `uv tool install`) | CLI binary — file → markdown text extraction (PDF, DOCX, XLSX, PPTX, images, audio, EPUB, ZIP, …) | `plugins/wise/scripts/init.sh` `probe-markitdown`; installed + registry-cached by `/wise-init` §5 (one-shot `uvx` fallback when skipped) | the `wise-markitdown` reference skill |
| [`code-simplifier` plugin](https://github.com/anthropics/claude-plugins-official) (`claude-plugins-official`) — ships the `code-simplifier` agent | Plugin-to-plugin — **optional, install manually**: `/plugin install code-simplifier@claude-plugins-official` (not declared in `plugin.json` `dependencies:`; see CONTRIBUTING §2.3) | documented here only | the per-commit simplify pass (`references/simplify-pass.md`) on Claude Code: the commit routine (`/wise-commit`, `/wise-commit-push`), the implement phase, `/wise-simplify-auto`. Without it, and on every other harness, the pass runs inline per `references/simplify-instructions.md` |

`code-simplifier` is wise's only plugin-to-plugin dependency, and it
is deliberately NOT declared in `plugin.json` `dependencies:` — a
marketplace-qualified dependency silently breaks wise loading in the
Claude desktop app (CONTRIBUTING §2.3 has the full story). The
`ticket-plan` / `ticket-auto` workflows work with any task tracker, so
instead of pre-declaring a tracker plugin the conductor fetches every
ticket through this session's channels before the first pre-flight
question, and the run's `ensure-access` step re-checks first thing and
stops the run with the fix when a ticket is still unreachable. If the `code-simplifier` agent is
absent (Codex, Grok and Antigravity children never have it), the
simplify pass runs the same cleanup inline on the current model per
`references/simplify-instructions.md`; no step blocks on the missing
agent.

### How each dependency kind is bundled

- **Plugin-to-plugin** → currently documented in the table above and
  installed manually, NOT declared in `plugin.json`'s
  `"dependencies": [...]` array — a marketplace-qualified entry makes
  the Claude desktop app drop wise silently at session start
  (CONTRIBUTING §2.3). The consuming skill must degrade gracefully
  when the plugin is absent.
- **MCP server**: `wise-engine` uses one managed host registration installed by
  `/wise-init`; the bundled `.mcp.json` is empty. Additional plugin-owned MCP
  dependencies may use that manifest, but must not duplicate the managed engine.
- **CLI binary or language runtime** that neither of the above can
  install (Python, `brew` packages, system tools) → a bootstrap
  script probes at run time and, if missing, surfaces a one-shot
  install prompt via `AskUserQuestion`. The consuming skill runs the
  bootstrap as its first step. See `scripts/bootstrap-deps.sh` for
  the reference implementation.

### Why this convention

Two reasons:

1. **Single install step.** A user who wants to try a wise skill
   shouldn't also need to read an MCP install block, paste a JSON
   blob into their Claude Code config, and restart. The moment we ask
   a user to do manual config, many of them won't, and the skill
   silently under-performs.
2. **Reproducibility and versioning.** If the dependency config is
   bundled with wise, a given wise version pins specific tooling.
   Upgrades are atomic — you `/plugin install` and get the matching
   tooling. No "works on my machine" drift.

## Contributing

See the repo's [`CONTRIBUTING.md`](../../CONTRIBUTING.md) for the full
contributor guide — adding actions, commit and PR conventions, local
testing. Invariants for agents editing the plugin are in
[`CLAUDE.md`](./CLAUDE.md).

## Design notes

- **Autocomplete over routing.** Every action is a first-class
  slash command so Claude Code's completer does the discovery work
  that a dispatcher used to do. No text-token parsing, no fuzzy
  matcher, no hidden action skills — typing `/wise-` fans out the
  full menu inline.
- **Natural-language helper as the fallback.** `/wise` bare + `/wise
  <free-form>` is the answer for users who'd rather describe what
  they want than memorise names. It classifies against the live
  catalog (from `engine.py list-skills`), proposes one match via
  `AskUserQuestion`, and never routes silently.
- **Adding an action** is a single-step operation: drop a skill
  directory into `plugins/wise/skills/<name>/` with `argument-hint:`
  frontmatter. It appears in autocomplete as `/<name>` on the next
  `/reload-plugins`.
- **Workflows are a first-class subsystem, not a bolt-on.** The
  engine is a daemon behind an MCP server; the conversation only asks
  and answers; state is a per-run ledger off the project tree;
  parallelism is the engine's scheduler under per-harness concurrency
  caps; harness logins are probed (never performed) before a run.
