# Contributing to wise-claude

This document is the single source of truth for **how** to contribute to the
`wise` plugin in this marketplace. The READMEs describe *what* the plugins do;
[`plugins/wise/CLAUDE.md`](./plugins/wise/CLAUDE.md) records per-plugin
invariants in a short form suitable for AI agents; this file holds the full
procedures.

Read the section that matches your task. Skim the rest — the "Things to
avoid" lists have been written from real mistakes.

---

## 1. Repo layout

```
wise-claude/
├── .claude-plugin/
│   └── marketplace.json          # Claude Code marketplace index → plugins/wise
├── CONTRIBUTING.md               # this file
├── README.md                     # marketplace-level user docs
├── docs/
│   └── wise/                      # wise plugin architecture docs
├── justfile                       # task runner: validate / test / check
├── scripts/
│   └── validate_repo.py          # structural validation (run by CI)
└── plugins/
    └── wise/                      # THE plugin — canonical, hand-edited source
        ├── .claude-plugin/plugin.json   # manifest — the single version source
        ├── CLAUDE.md · README.md · AGENTS.md
        ├── .mcp.json             # empty; wise-init manages host registration
        ├── agents/               # SDLC role roster (plugin subagents)
        ├── references/           # shared prose routines
        ├── scripts/              # catalog, wise-helpers.py, bootstrap-deps.sh, init*
        ├── hooks/                # the SessionEnd insights hook
        ├── workflows/            # bundled workflow definitions
        ├── tests/                # engine test suite (pytest)
        └── skills/
            ├── wise/SKILL.md     # the natural-language helper
            └── wise-<name>/SKILL.md  # every action skill is a flat /wise-<name> slash command
```

Since **v4.0.0** the repo targets Claude Code only. `plugins/wise/` is
the canonical, hand-edited source of truth — there is no generation
step and no generated files. Edit the plugin directly and commit what
you edited.

(This marketplace currently hosts a single plugin, `wise` — the PRD/TRD
authors are skills *inside* it (`wise-prd-architect`, `wise-trd-architect`),
not separate plugins. The marketplace-wide conventions in §2–§3 are written
to apply to any plugin added here.)

The plugin is self-contained under `plugins/wise/`. Nothing above that
path should be plugin-specific.

`wise` is a **standalone plugin**: it owns the workflow engine, shared
scripts, and the natural-language `/wise` helper. Every user-facing action
is a flat `/wise-*` slash command.

---

## 2. Conventions that apply to every plugin

These are marketplace-wide. They apply before any per-plugin rule.

- **Plugin and skill names** use `kebab-case`. A plugin skill is invoked as
  `/<plugin>:<skill>` — plugin skills are *always* namespaced, there is no
  way around that. Claude Code will also expose an unprefixed alias
  (`/<skill>`) when the name is unambiguous across installed plugins, but
  you cannot rely on the unprefixed form being available. Document the
  namespaced form and let the unprefixed form be a convenience.
- **Flat slash commands + a natural-language helper.** Every user-facing
  action is a flat, autocomplete-visible slash command —
  `/wise-workflow-run`, `/wise-pr-create`, etc. No dispatcher-style
  routing. The plugin additionally hosts one skill named the same as the
  plugin (`skills/wise/SKILL.md`, invoked as `/wise`) — but that skill is
  a **natural-language helper**, not a dispatcher: bare `/wise` prints the
  catalog of every `/wise-*` slash command; `/wise <free-form text>`
  classifies intent against the catalog and proposes a matching command
  via `AskUserQuestion` before invoking it through the `Skill` tool. See
  [§2.1](#21-skill-shapes) for the two skill shapes plus the helper's
  narrow remit.
- **State lives in `${CLAUDE_PLUGIN_DATA}`.** Never write to the user's
  home, the workspace, or a `.claude/` dir inside another project. Plugin
  data survives updates and is wiped on uninstall by the runtime; that's
  exactly what we want.
- **`allowed-tools` is narrowly scoped.** Grant the minimum set of tools
  and Bash patterns the skill actually needs. Broad wildcards get rejected
  in review.
- **Validate arguments before any work.** Every skill that accepts
  arguments must validate them at the top of its procedure, reject
  malformed input with a clear error, and stop. A provided-but-invalid
  argument is an error — do **not** silently "helpfully interpret" it as
  absent, do not fall through to a prompt to recover. Only a legitimately
  absent argument may fall through to a prompt or default. See [§4.1](#41-action-skill--the-common-case) for
  the shape each skill's validation step should take.
- **Hooks are opt-in and exceptional.** A plugin that's already behind
  explicit slash commands almost never needs a hook — hooks tax every
  session and make behaviour implicit. No new hook (of any event) ships
  without the discussion and constraints in [§2.4](#24-hooks). `wise`
  currently ships exactly one: the SessionEnd insights-ingest hook.
- **No lifecycle assumptions.** Claude Code has no `PostInstall`,
  `PostUpdate`, or `PreUninstall` hook. Anything that needs to run on
  first-use-after-install must be idempotent and lazy.
- **Don't commit developer-specific absolute paths** (e.g.
  `/Users/<you>/Projects/...`) to any file that ships with the plugin.
  Documentation examples are fine; actual state is not.

### 2.1 Skill shapes

Every skill in the `wise` plugin is one of two shapes. The plugin also
hosts a single third artefact — the natural-language helper — with a
narrow, well-defined remit that is not reused for any other skill.

**Standalone slash-command skills** — *the default shape for every
new action skill.* User-invocable, shown in the slash menu as
`/wise:<skill-name>` with a bare `/<skill-name>` alias when
unambiguous. The directory name on disk equals the slash command:
`plugins/wise/skills/wise-workflow-run/SKILL.md` is invoked as
`/wise-workflow-run` (bare) or `/wise:wise-workflow-run` (canonical).

- Lives at `plugins/wise/skills/<skill-name>/SKILL.md`. The
  directory name matches the frontmatter `name:` field verbatim
  and doubles as the slash command.
- Frontmatter keys: `name:`, `description:`, `argument-hint:`,
  `allowed-tools:`. Put preferred model/effort in the body, not startup
  frontmatter pins, so an unavailable provider cannot prevent the fallback
  picker from loading. Every skill links to
  `references/workflow-host-control.md#model-fallback`; it requires a real
  main-harness GUI/TUI selection from that route's executable models before
  substitution, including in autonomous procedures. `user-invocable:` must not be set at
  all — the default (`true`) is the only supported value. No
  `command:` / `subcommand:` / `subcommand-aliases:` /
  `arguments:` — those were v1 dispatcher-routing fields and have
  no meaning in v2. `scripts/validate_repo.py` enforces this key
  set.
- `argument-hint:` is the compact menu hint users see in the slash
  menu (e.g. `"[<workflow-name>]"`, `"[--check]"`). May be an empty
  string for skills that accept no arguments.
- The skill body self-parses `$ARGUMENTS` — the raw string Claude
  Code passes through when the user types `/<skill-name> …`. By
  convention: first whitespace-separated token is the positional,
  remainder is the tail or ignored. Simple on/off flags can be
  detected by substring; richer grammars should be documented in
  the SKILL.md body.
- If the user invokes the skill with empty `$ARGUMENTS`, the skill
  may fall through to an interactive picker / prompt. A
  provided-but-invalid argument is always an error — never silently
  re-prompt (see [§2](#2-conventions-that-apply-to-every-plugin)).

**Reference / guidance skills** — description-triggered docs. Pick
this shape when the skill is a bundle of knowledge Claude should
consult when the user's prose matches the description (e.g.
`wise-estimation` firing on "estimate this ticket"), *not* an action
the user invokes by name.

- Lives at `plugins/wise/skills/<skill-name>/SKILL.md`, same
  layout as standalone skills.
- Frontmatter keys: `name:`, `description:`, `allowed-tools:`. No
  `argument-hint:` — the absence of that key is what distinguishes
  a reference skill from a standalone action skill at catalog-emit
  time (`scripts/engine.py list-skills` buckets on this).
  `user-invocable:` stays at the default (`true`) so Claude can
  auto-consult the skill.
- Body is reference material — tables, code samples, rules of thumb
  — not numbered procedure steps. No `--copy` / `--check` style
  args because the skill isn't invoked by name.
- `description:` should be "pushy" — explicit about the keywords
  and contexts where Claude should auto-consult. Understated
  descriptions under-trigger.

**The natural-language helper** — exactly one, always named the same
as the plugin (`skills/wise/SKILL.md`, invoked as `/wise`). This is a
third category with a narrow, specific job:

- Discovers the catalog via
  `bash ${CLAUDE_PLUGIN_ROOT}/scripts/engine.sh list-skills`, which
  execs into `scripts/engine.py list-skills` and returns a JSON
  document listing every standalone and reference skill.
- When the user types `/wise` bare, renders the catalog as a
  human-readable listing.
- When the user types `/wise <free-form text>`, classifies the intent
  against the catalog (pure LLM judgement — no fuzzy library),
  proposes a matching `/wise-<skill>` command via `AskUserQuestion`,
  and invokes the pick through the `Skill` tool on confirmation.
  Never runs anything silently.
- Frontmatter: `disable-model-invocation: true`. Users invoke it
  explicitly; Claude never auto-runs it. `allowed-tools` includes
  `Skill` (to invoke the chosen action), `AskUserQuestion` (to
  confirm the pick), and a narrowly-scoped
  `Bash(${CLAUDE_PLUGIN_ROOT}/scripts/engine.sh:*)` for the
  catalog-emit.
- There is exactly one `disable-model-invocation: true` skill in the
  plugin, and it is this helper.
- See `plugins/wise/skills/wise/SKILL.md` for the reference
  implementation.

**Why this design.** The v2 flat-commands + helper split solves the
same problems the old dispatcher solved, without the per-invocation
routing cost:

1. **Autocomplete replaces routed help.** Typing `/wise-` into
   Claude Code's slash menu fans out to every action. Discovery is a
   Tab press, not a routed slash command. The `/wise` helper exists
   for users who'd rather describe what they want than remember
   command names, and for long-form intent classification.
2. **Every action is first-class.** No hidden
   `user-invocable: false` action skills. Every skill is directly
   invokable.
3. **Adding an action is a one-step operation.** Drop a skill
   directory under `skills/wise-<name>/`. The next time the `/wise`
   helper runs, `scripts/engine.py list-skills` picks it up
   automatically. No registration, no dispatcher code change.
4. **Typo recovery lives in the helper.** If a user types
   `/wise-workflow-ru` by accident, Claude Code's own fuzzy match
   over the slash menu handles it. If a user types a free-form
   request the helper can't classify, it falls back to the full
   catalog listing — no silent wrong-command execution.

**Cross-plugin name collisions.** The bare alias `/<skill-name>`
only works when no other installed plugin ships a skill of the same
name. `wise` avoids collisions by prefixing every skill with `wise-`.
The canonical namespaced form `/wise:<skill-name>` always works
regardless.

### 2.2 Bundled-tooling convention

Third-party dependencies that a `wise` skill needs to work — MCP
servers, other plugins, CLI binaries, language runtimes — are bundled
into the plugin, not left to the user. A user installing the plugin
gets everything its skills need in one step; they never paste JSON
into settings or run `brew install` for a tool a skill silently
depends on.

Three mechanisms by dependency kind:

- **Another plugin** → the plugin's
  `.claude-plugin/plugin.json` `"dependencies": [...]` array. Claude
  Code (v2.1.110+) auto-installs listed plugins transitively. See
  https://code.claude.com/docs/en/plugin-dependencies.md — **but read
  §2.3 before declaring one**: a marketplace-qualified dependency
  breaks plugin loading in the Claude desktop app, so `wise`
  currently declares none and relies on run-time degradation
  instead (e.g. the simplify pass runs inline per
  `references/simplify-instructions.md` when the `code-simplifier`
  agent is absent, which is always the case on non-Claude harnesses).
- **MCP server** → the plugin's `.mcp.json` (currently empty).
  Claude Code auto-registers any `mcpServers` the plugin declares
  when it loads. **MCP tool ids are derived from the plugin name**
  (`mcp__plugin_<plugin>_<server>__<tool>`) — both the `.mcp.json`
  entry and the `allowed-tools` list of every consuming skill must
  stay in sync.
- **CLI / runtime / OS package** (Python, brew packages, system
  binaries) → Claude Code has no built-in installer for these. The
  plugin hosts `scripts/bootstrap-deps.sh`, which probes at run time
  and surfaces a one-shot install prompt via `AskUserQuestion` on
  missing deps.

When adding a skill with a new external dependency:

1. Pick the right mechanism above.
2. Add the entry to the plugin's file (`.mcp.json`, or `plugin.json`'s
   `dependencies:`).
3. Update the **Bundled tooling** table in `plugins/wise/README.md`
   with one row: dependency name, kind, registered-in path, and the
   skill(s) that use it.
4. If the dependency has a notable first-run cost (large download,
   permission prompt, network call), document it in the consuming
   skill's SKILL.md so users aren't surprised.
5. Bump the plugin's `plugin.json` `version` — adding bundled
   tooling is user-visible and is a minor bump.

Why this convention exists: the moment we ask a user to copy a JSON
blob into their Claude Code config to make a skill work, many of them
won't, and the skill silently under-performs. Bundling makes skills
actually work on first use.

### 2.3 Plugin-to-plugin dependencies are OFF until desktop loading is fixed

`wise` uses the `code-simplifier` plugin (it ships the
`code-simplifier` agent the per-commit simplify pass dispatches),
which lives in the separate `claude-plugins-official` marketplace.
v4.7.0 declared it as a `plugin.json` dependency —
`{ "name": "code-simplifier", "marketplace": "claude-plugins-official" }`
plus the marketplace's `allowCrossMarketplaceDependenciesOn`
allow-list — and that combination silently removed wise from every
Claude desktop app session (v4.7.1 reverted it).

Why: the desktop app passes each installed plugin to its bundled
Claude Code CLI as a `--plugin-dir` flag. Inline (`--plugin-dir`)
plugins override the marketplace-installed copies and lose their
marketplace identity, so `code-simplifier@claude-plugins-official`
no longer resolves — the loader reports `dependency-unsatisfied`
("Dependency … is not installed") and drops wise, with no visible
error. The terminal CLI, which loads plugins through the
marketplace-install path, is unaffected — which is what made the
regression easy to miss.

Until Claude Code resolves dependencies for inline plugins by name
(or desktop stops stripping marketplace identity), do NOT add
entries to `plugin.json` `dependencies:`. Instead, make the
consuming skill degrade gracefully when the dependency is absent —
the simplify pass in `references/simplify-pass.md` is the reference
pattern — and document the optional plugin in the **Bundled
tooling** table so users know what to install for full
functionality.

### 2.4 Hooks

The default remains **no hooks** — a plugin behind explicit slash commands
should not also run implicit per-session code. Adding a hook is a deliberate
decision that must be argued in the PR, not slipped in. This section IS the
"discussion" the §2 bullet requires; it records the four sanctioned hooks and
the bar any future one must clear.

`wise` ships four hooks:

- **SessionEnd → `hooks/session-end-ingest.sh`.** On session end it reads the
  `transcript_path` from the hook's stdin payload and hands that single file to
  `scripts/insights.py ingest`, which appends a compact, redacted record to the
  insights ledger (see [§5](#5-plugin-state)). This is what makes the
  `/wise-insights-mine` self-improvement loop work without the user having to
  remember to capture anything.

Hard constraints on this hook — and the bar for any hook that is ever proposed:

- **No LLM, no network.** Pure local parsing.
- **No dependency bootstrap.** `bootstrap-deps.sh` can prompt/install and must
  never run from a hook. The ingest engine is therefore **Python-stdlib-only**,
  so the hook works even before `/wise-init`.
- **Bounded work.** It touches exactly the one transcript that just ended —
  never a full scan. The expensive clustering/drafting stays in the
  `/wise-insights-mine` skill, behind an explicit invocation.
- **Never blocks or fails the session.** The script is `set +e`, swallows all
  errors, and always exits 0. A SessionEnd hook cannot block teardown and must
  not try to.
- **Idempotent.** Re-firing on the same session is a no-op (keyed on
  `session_id` + transcript mtime).
- **Bash 3.2 compatible** (macOS default) and `hooks/hooks.json` is
  auto-discovered — no `plugin.json` `hooks` field, no matcher.

- **SessionStart + SubagentStart → `hooks/session-start-style.sh`.** It prints
  one fixed JSON object whose `additionalContext` is a short ASD-STE100
  writing rule (the full rules live in `references/ste100.md`). This is what
  makes the wise writing style work right after `/plugin install`, with no
  manual `CLAUDE.md` edit. It runs in subagents too, because a subagent does
  not inherit the main session's context.

The style hook meets the same bar, adjusted for a start hook:

- **No LLM, no network, no Python.** Plain bash that prints constant text.
  Startup cost is one `bash` process and about 300 tokens of context.
- **Opt-out.** `WISE_STE=off` (also `0`, `false`, `no`) prints nothing.
- **Always exits 0** and has a 5-second timeout, so it never blocks a
  session start.
- **No matcher.** It fires on every start source (startup, resume, clear,
  compact, fork), so the rule survives `/clear` and compaction.

- **SessionStart, UserPromptSubmit, PostToolBatch, Stop, StopFailure,
  SessionEnd, SubagentStart, PreToolUse → `hooks/comm.sh`.** This is the push
  path of [Wise messaging](docs/wise/messaging.md): it puts the messages that
  other sessions sent into a session's context, and holds a session at its
  stop while it owes a reply. A push needs a hook, because no MCP server can
  add text to a session that did not call a tool. The feature is **off by
  default**, and the hook is built so that an install that never uses it pays
  almost nothing.

The messaging hook meets the bar this way:

- **Off by default, two file tests.** The script reads the Wise root (one
  test for the pointer file). While `<data root>/hub/enabled` is
  absent, the script drains stdin and exits in bash. No Python, no socket.
  The user turns messaging on with `/wise-communicator on`.
- **No LLM, no network.** It talks to a unix socket on the same machine.
- **No dependency bootstrap.** `hub/hookcli.py` is Python-stdlib-only and
  runs with `python3 -I -S`. It never imports the engine.
- **Bounded work.** It never starts the hub. It connects in at most 150 ms
  and waits at most 0.3 s for a call (1 s at `Stop`, 2.5 s at
  `SessionStart`), then at most 0.3 s to confirm the result. After a failed connect it skips the next 30 seconds.
- **Never fails the session.** It always exits 0 with no output on an error.
  Two outputs are deliberate: the `Stop` block while a reply is owed (at
  most 3 times in a row until the next prompt or tool use), and exit 2 of the `asyncRewake` watcher, which runs
  only when the user set `wake`.
- **Narrow matcher.** `PreToolUse` matches only `mcp__.*__wise_comm_.*`, and
  it denies those tools only inside a subagent.
- **Opt-out per session.** `WISE_COMM=off`. A child of the workflow engine
  (`WISE_STEP_TOKEN`) never joins.

- **SessionStart → `hooks/conductor-invariants.sh`.** It gives a
  `/wise-conductor` session its invariants again (one ticket one thread,
  verify before report, the thread model and effort, the merge policy). A
  conductor lives for days and through many compactions. After a
  compaction it had its rules only from its own summary, and it then broke
  them. Only a start hook can put text into a session at that moment.

The conductor hook meets the bar this way:

- **Two tests.** The script reads the Wise root (one test for the pointer
  file). While `<data root>/conductor/active/` is absent
  (no conductor ever ran on this machine), the script drains stdin and
  exits in bash.
- **No LLM, no network, no Python.** It reads the `session_id` of the
  payload with `sed` and prints one small file.
- **Only the conductor session.** The file name is the session id of the
  session that ran `conductor init` or `conductor invariants`. A thread of
  the conductor, and each other session, gets no output.
- **Fixed, safe text.** The helper writes the file as plain ASCII with no
  double quote and no backslash. The hook refuses any other content. Files
  older than 30 days are removed on the next write.
- **Opt-out.** `WISE_CONDUCTOR_HOOK=off` (also `0`, `false`, `no`).
- **Always exits 0**, has a 5-second timeout, and is Bash 3.2 compatible.

Any other `SessionStart` hook remains disallowed without the same argument:
start hooks tax every session.

---

## 3. Adding a new plugin to the marketplace

1. Create `plugins/<name>/.claude-plugin/plugin.json` with `name`,
   `version` (start at `0.0.1`), `description`, and `author`.
2. Create `plugins/<name>/README.md` (user docs) and
   `plugins/<name>/CLAUDE.md` (agent invariants — keep it short; link here
   for procedures).
3. Add at least one skill under `plugins/<name>/skills/`.
4. Register the plugin in `.claude-plugin/marketplace.json` — add an entry
   to the `plugins` array with `name`, `source` (`./plugins/<name>`), and
   `description`.
5. Add a row to the marketplace `README.md` plugin table.
6. Smoke-test locally (see [§6](#6-local-development)).
7. Open a PR (see [§7](#7-commit-and-pr-conventions)).

---

## 4. Adding an action to a plugin

Adding a new `/wise-<action>` slash command needs one new skill
directory under `plugins/wise/skills/` plus two doc touches: a row in
`plugins/wise/README.md`'s Commands table and a mention in
`plugins/wise/CLAUDE.md` (validate_repo.py's doc-sync check fails CI
otherwise). No dispatcher code change, no `scripts/engine.py` edit —
the `/wise` natural-language helper discovers the new skill on its
next catalog emit via `scripts/engine.py list-skills`.

The directory name IS the slash command. A skill at
`plugins/wise/skills/wise-workflow-run/SKILL.md` with frontmatter
`name: wise-workflow-run` is invoked as `/wise-workflow-run` (bare
alias) or `/wise:wise-workflow-run` (canonical namespaced). There is
no translation layer.

**Preferred path: the scaffold wizard.** Don't hand-author frontmatter.
Run `/wise-skills-create <skill-name> [<description>]` from a clone of
the marketplace. The wizard scaffolds the skill into
`plugins/wise/skills/<skill-name>/SKILL.md`, then delegates to Claude
Code's `skill-creator`, which asks whether the skill is a standalone
action or a reference/guidance skill and writes the file.

`/wise-skills-edit <name>` is the companion wizard for modifying an
existing skill.

The handwritten procedure below is useful as a reference for what the
wizard produces, or for one-off cases where the wizard's output
needs manual adjustment.

### 4.1 Action skill — the common case

Every action skill in v2 is a **standalone slash command** ([§2.1](#21-skill-shapes)).
The frontmatter is small, the body self-parses `$ARGUMENTS`, and
the skill is immediately visible in the Claude Code slash menu —
no hidden-action intermediate shape.

1. Create `plugins/wise/skills/<skill-name>/SKILL.md`. The
   directory name equals the frontmatter `name:` field and doubles
   as the slash command — pick the name carefully, rename commits
   are breaking.

2. Start from this frontmatter template:

   ```yaml
   ---
   name: <skill-name>                # e.g. wise-workflow-run
   description: >-
     <One user-facing sentence describing what the skill does>.
     Invoked as `/<skill-name>` (bare alias) or `/wise:<skill-name>`
     (canonical). Use when the user says <trigger words>, "<synonym>",
     or types `/<skill-name>`.
   argument-hint: "[<arg>]"          # autocomplete hint; "" when no args
   allowed-tools: Read, Write, AskUserQuestion, Bash(<narrow-pattern>:*)
   ---
   ```

   Rules:

   - **`name:` equals the directory name.** Match verbatim. Renames
     are breaking changes — flag them in the PR.
   - **`description:` first sentence is user-facing.** It shows up
     in the `/wise` helper's catalog listing and in the slash menu's
     preview. Follow the first sentence with a trigger-phrase hint
     ("Use when the user says …") so the LLM-based intent
     classifier and Claude Code's own auto-triggering both have
     something to match.
   - **`argument-hint:` is the autocomplete hint.** Keep it short —
     `"[<workflow-name>]"`, `"[--check]"`, `"[path]"`. The presence
     of this key is what marks the skill as a standalone action (as
     opposed to a reference skill); `scripts/engine.py list-skills`
     buckets on it. Use an empty string `""` for action skills that
     accept no arguments.
   - **`allowed-tools:` is narrowly scoped.** Grant only the tools
     the skill actually uses, and scope `Bash(...)` to specific
     command prefixes. Broad wildcards get rejected in review.
   - **Do NOT add** `command:` / `subcommand:` / `subcommand-aliases:` /
     `arguments:` / `user-invocable: false` — those were v1
     dispatcher-routing fields and have no meaning in v2.
     `disable-model-invocation: true` is reserved for the `/wise`
     helper alone.

3. Body structure that has worked well:
   - `## Why this skill exists` — one paragraph.
   - `## Arguments` — document each positional / flag the skill
     accepts. Names describe the raw token form (`<workflow-name>`,
     `--check`) since the skill parses `$ARGUMENTS` itself.
   - `## Procedure` — numbered, deterministic steps, **in this order**:
     1. **Parse `$ARGUMENTS`.** Read the raw string Claude Code
        passes when the user types `/<skill-name> …`. By
        convention: the first whitespace-separated token is the
        positional, the remainder is the tail (or ignored, per the
        skill's grammar). For simple on/off flags, a substring
        check is fine (`[[ "$ARGUMENTS" == *"--check"* ]]`); for
        richer grammars, document the parser in the SKILL body.
     2. **Semantic validation of provided values.** Reject
        placeholder-looking strings (`<path>`, `$VAR`, `{path}`,
        `TODO`, `FIXME`, `...`, `?`), check filesystem existence,
        verify git repo membership, etc. Provided-but-invalid is an
        **error** — do not prompt to recover. Only a legitimately
        absent argument may fall through to a later prompt step or
        an interactive picker.
     3. **The actual work.** Numbered deterministic steps.
   - `## Guardrails` — explicit "do not X". Never prompt as
     fallback for invalid input. Never invoke another action skill
     directly (the `/wise` helper is the only skill that does); if
     two actions share logic, extract it into `scripts/` (see
     [§2.1](#21-skill-shapes) invariants). Workflow conductors call the
     engine; provider children execute their steps.

4. That's it. No engine.py or dispatcher edit needed —
   `scripts/engine.py list-skills` globs `skills/*/SKILL.md` and
   picks up the new action the next time the `/wise` helper runs.
   The slash menu fans out to the new command the moment Claude
   Code reloads its plugin cache. Only the first sentence of the
   frontmatter `description` appears in the catalog listing
   (subsequent sentences are operational / trigger hints for the
   LLM), so write the description with that in mind.

5. Update the Commands table in `plugins/wise/README.md` AND
   mention the new command in `plugins/wise/CLAUDE.md` (actions
   list + layout tree) so humans reading the repo see it — the
   auto-discovery helps at runtime but is not a substitute for
   docs, and `scripts/validate_repo.py`'s skill doc-sync check
   fails CI when either is missing.

### 4.2 Natural-language helper — rarely touched

The plugin has exactly one `disable-model-invocation: true` skill,
`skills/wise/SKILL.md`, invoked as `/wise`. You don't create a
new helper when adding an action — the existing one discovers the
new skill automatically via `scripts/engine.py list-skills`. You
only edit the helper when:

- Changing the catalog rendering (adding a new section, reordering).
- Changing the intent-classification prompt (tightening one-match
  vs ambiguous thresholds).

`scripts/engine.py` is a catalog emitter, nothing more. Its only
supported subcommand is `list-skills`, which walks `skills/` and
emits a JSON document bucketed into `standalone`, `reference`, and
`siblings_installed` (always empty — `wise` is a single plugin).

### 4.3 For any skill

- If an existing skill has equivalent structure, copy its frontmatter
  as the starting point rather than writing from scratch.
- Run [§6.2](#62-syntax-and-structural-checks) checks before opening the PR.

---

## 5. Plugin state

`wise` keeps two kinds of persistent state, both off the project
tree:

- **Init registry** — `${CLAUDE_PLUGIN_ROOT}/.wise-init-registry.yaml`,
  written by `/wise-init` and by `scripts/bootstrap-deps.sh`. It
  caches dependency probe results (Python / provider CLI / gh paths and
  versions) so workflow engine skills can fast-path past the full
  probe. It lives in the install dir on purpose — every
  `/plugin install wise@…` wipes it, giving natural invalidation —
  and is `.gitignore`d.
- **Workflow run state** — `~/.local/share/wise/runs/<cwd-slug>/<run-ulid>/`
  (honours `XDG_DATA_HOME`). Per-workspace by design; see
  [§9](#9-workflow-subsystem).
- **Insights store** — `~/.local/share/wise/insights/` (honours
  `XDG_DATA_HOME`; via `wise_data_root()`). Holds the self-improvement loop's
  `ledger.jsonl` (one redacted record per ingested session), `candidates.json`
  (the derived, frequency-ranked patterns), `decisions.json` (the
  promote/dismiss/retire suppression list), `skill-backups/<ts>/<name>/`
  (copies of skills retired by `/wise-insights-refine`, so a merge is always
  reversible), and `snapshots/<ts>/{index,skills}/` (restore points written by
  `/wise-insights-reset`). Written by the SessionEnd hook ([§2.4](#24-hooks)),
  `/wise-insights-mine`, `/wise-insights-refine`, and `/wise-insights-reset`.
  `/wise-insights-reset` is the **reversible** cleanup (snapshot-then-clear,
  rollback via `restore`); `scripts/insights.py purge --yes` is the separate
  **irreversible** wipe of the whole store (snapshots included).

There is **no persisted project registry**. A workflow run resolves
the project it operates on from the current context — see
`project-selection` in [`docs/wise/workflows.md`](./docs/wise/workflows.md):
`current` auto-detects the project from the current git repository,
`prompt` auto-detects then asks the user to confirm or override, and
`any` skips project resolution. The `{{project.path}}` /
`{{project.name}}` / `{{project.kind}}` template variables are
populated from that resolution, not from a stored file.

---

## 6. Local development

### 6.1 Install the plugin from a clone

Claude Code:

```
/plugin marketplace add /Users/<you>/Projects/wise-claude
/plugin install wise@wise-claude
```

Codex, from a terminal:

```bash
codex plugin marketplace add /Users/<you>/Projects/wise-claude
codex plugin add wise@wise-claude
```

Re-running the host's install command after an edit picks up changes. Claude Code
accepts `--keep-data` on uninstall to preserve workflow definitions:
`/plugin uninstall wise --keep-data`. Codex commands run in the shell, not as
slash commands inside its prompt.

### 6.2 Syntax and structural checks

Run `just install` once to create the pinned development environment, then
`just check` before opening a PR. It uses the pinned Python development
environment for repository validation, pytest, Ruff and mypy. The engine
requires Python 3.11 or newer; its dependency files are under
`plugins/wise/engine/`. Do not install engine packages into system Python.

For targeted syntax checks:

```bash
python3 -m json.tool .claude-plugin/marketplace.json > /dev/null
python3 -m json.tool plugins/wise/.claude-plugin/plugin.json > /dev/null
for f in plugins/wise/engine/engine.sh plugins/wise/scripts/*.sh plugins/wise/hooks/*.sh; do bash -n "$f"; done
python3 -m py_compile plugins/wise/scripts/*.py scripts/*.py
```

CI also checks the plugin version: changes under `plugins/wise/` must follow
[§8](#8-versioning). Engine tests use fake providers and temporary repositories;
they must not create real tracker issues, push remote branches, or open PRs.

### 6.3 Skill smoke tests

There is no Vitest/Codeception-style harness for skills. After
`/plugin install wise@wise-claude`, verify manually:

- `/wise-init` walks through the Python + provider CLI + `gh` dep probes and
  writes `${CLAUDE_PLUGIN_ROOT}/.wise-init-registry.yaml`.
- **Bare `/wise`** (helper, no args) prints the full catalog of
  `/wise-*` slash commands plus reference skills.
- **`/wise <free-form>`** (helper, with text) — e.g.
  `/wise open a PR for this branch` — proposes `/wise-pr-create`
  via `AskUserQuestion` before invoking it.
- **Helper gating:** ask Claude, outside of a slash command, "can
  you run the wise helper for me?" It should decline because
  `skills/wise/SKILL.md` has `disable-model-invocation: true`.
- **Slash menu:** typing `/wise-` fans out to every action.
- `/wise-workflow-run example-workflow` runs the reference workflow
  end-to-end.

---

## 7. Commit and PR conventions

### 7.1 Commits

Conventional-commit style with plugin scope:

- `feat(wise): add /wise-tickets-create`
- `fix(wise): normalise relative paths in /wise-pr-create`
- `chore(wise): bump to 2.x.y` (patch-only, docs tweak)
- `docs: clarify backup policy in CONTRIBUTING.md`

Scope is the plugin name (`wise`) for anything inside `plugins/wise/`, or
`marketplace` / `docs` / `chore` for cross-cutting changes.

Keep commits focused. If a change has an incidental README tweak, fold it
in; if it has a genuinely unrelated refactor, split.

### 7.2 PRs

- One coherent change per PR. If in doubt, split.
- Describe *why* in the body; the diff already shows *what*.
- Mention any invariant changes (skill removals, frontmatter
  additions). Reviewers grep for these.
- Run [§6.2](#62-syntax-and-structural-checks) before requesting review.

---

## 8. Versioning

Each plugin has its own `version` in `plugin.json`. The marketplace has its
own `version` in `marketplace.json` — they are independent.

Per-plugin semver for the `wise` plugin:

- **Patch (`x.y.z`)** — bug fixes, doc changes, non-behaviour-visible tweaks.
- **Minor (`x.y.0`)** — new skills, new optional behaviour, non-breaking
  improvements. Adding bundled tooling is a minor bump.
- **Major (`x.0.0`)** — breaking changes: removed skills, renamed or
  removed skills, changed CLI invocation form.

Bump the `version` in the same PR as the change it describes.

**MUST:** every bump also updates the version badge in the root
[`README.md`](./README.md) (`badge/version-<x.y.z>-blue`) to the new
`plugin.json` version, in the same change. The badge is the first thing
readers see; a stale badge misreports the release.
`scripts/validate_repo.py` fails when the two differ.

There is no separate changelog file — the git history is the record.
Feature docs describe the *current* behaviour; don't sprinkle
`wise X.Y.Z introduced …` into the rest of the docs.

---

## 9. Workflow subsystem

The Python v2 engine owns workflow scheduling and execution. The conversation
collects decisions and context, follows events, and answers gates through MCP
or the CLI. It does not execute the workflow DAG itself.

User-facing reference: [`docs/wise/workflows.md`](./docs/wise/workflows.md).

### 9.1 Moving parts

- `plugins/wise/engine/engine.sh` launches Python 3.11+ through the managed,
  versioned environment outside the installed plugin. Pinned requirements and
  the bootstrap lock prevent partial environments from becoming ready.
- `engine/wise_engine/defs.py`, `scheduler.py`, `executor.py` and `ledger.py`
  own definition validation, the DAG, execution and persisted JSON state.
- `engine/wise_engine/adapters/`, `steps/` and `phases/` run provider CLIs,
  individual steps and resumable unit pipelines. Prompts are package resources.
- `scripts/wise-helpers.py` exposes standalone session/profile/history and
  supervision commands using the canonical package. Insights imports the
  stdlib-only `wise_engine.paths` helper and needs no MCP dependencies.
- `workflows/<name>/workflow.yaml` and sibling `prompts/` contain bundled
  definitions and their workflow-specific artifacts.
- `agents/<role>.md` contains the SDLC role cards, catalogued in `AGENTS.md`.

User definitions live under `<plugin-data>/workflows/definitions/`; run state
lives under `<wise-data>/runs/<cwd-slug>/<run-id>/state.json`, with ordered
`events.jsonl`, step logs and unit ledgers beside it. `wise_engine.paths`
resolves XDG and harness-neutral data-root overrides.

### 9.2 Invariants

- Only schema version 2 executes. The `migrate` command imports v1 definitions;
  it cannot resume or execute a v1 `state.yaml` run. Preserve historical files
  and review prior side effects before starting a new run.
- Folder and flat definition storage remain supported. Folder form wins
  within one root; user definitions win over bundled definitions.
- Skills call `wise_*` MCP tools or `engine/engine.sh`; canonical Python owns
  YAML parsing, validation, scheduling and state changes.
- Provider CLIs run headless under the selected harness's subscription login
  or API authentication. Harness availability and authentication are separate
  checks; choosing one harness does not require installing every provider.
- Keep standalone supervision separate from the engine's child stale watch.
- Host registration uses the stable managed launcher. Per-step child MCP
  registration belongs to provider adapters; see the [workflow reference](docs/wise/workflows.md)
  and [host control](plugins/wise/references/workflow-host-control.md).

### 9.3 Definition schema (v2)

`wise_engine.defs` is authoritative. Definitions declare `version: 2`, a
non-empty name, and unique step IDs. The supported types are `agent`, `bash`,
`approval`, `ask` and `units`. Dependencies may refer to any declared step;
cycles and unresolved IDs fail validation.

Agent steps carry their prompt and optional harness/model/effort, schema and
outputs. Bind tuning groups through `group:`. `preflight`, `profiles`,
`inputs` and `step-select` use the v2 shapes in the
[workflow reference](docs/wise/workflows.md). Invalid fields fail validation
with migration hints where applicable. Templating uses literal replacements;
`when` expressions are parsed by the canonical scheduler.

### 9.4 Public command contract

`bash plugins/wise/engine/engine.sh <command>` exposes compilation, preflight,
run control, status, migration and MCP. See the
[CLI reference](docs/wise/workflows.md#cli) for exact arguments and exit codes.
The managed launcher is the stable entrypoint; callers never choose a runtime
or import an executor themselves.

`python3 plugins/wise/scripts/wise-helpers.py <command>` supplies
`runs-root`, `current-session-id`, `session-path`, `session-label`,
`profile-set`, `profile-get`, `list-runs`, `dump-state`,
`list-resumable-runs`, `find-runs-by-session`, `prune-runs`,
`worker-heartbeat`, `stale-workers` and `supervise-config`.

The old `workflows.py` execution/state-mutation CLI and prose conductor are
retired. Definition conversion is an explicit import operation with dry-run
by default, backups for in-place writes, retained comments and manual warnings.
This removal is a breaking CLI/runtime change, not a transparent patch.

### 9.5 Adding a step type

1. Define its schema and failure/output semantics in `wise_engine/defs.py`
   and the workflow reference.
2. Implement its runner and executor dispatch in the canonical Python package.
3. Add focused validation, execution and resume tests using fake providers.
4. Update the bundled example and its README when the new type fits that example.
5. Bump the plugin version under [§8](#8-versioning).

### 9.6 Adding or editing a bundled workflow

**For ADDING a workflow:**

1. Create `plugins/wise/workflows/<name>/workflow.yaml` — the folder
   form is the default for all new bundled workflows. Sibling
   `templates/` and `prompts/` directories are optional and
   addressable from steps via `{{workflow.dir}}`.
2. **Ship a `README.md` alongside `workflow.yaml`.** Every
   bundled workflow has one, following the consistent shape the
   existing workflows use: title + summary → When to use → When
   not to use → Prerequisites → Flow (mermaid flowchart) →
   Steps table → Inputs → Outputs → Examples → Related. The
   `/wise-workflow-create` wizard generates a scaffolded README
   automatically; for hand-authored workflows, copy the shape from
   one of the existing bundled workflow READMEs
   (`plugins/wise/workflows/*/README.md`). Link the new workflow
   from the "Bundled workflows" table in `plugins/wise/README.md`
   in the same PR.

**For EDITING an existing workflow** (changing `workflow.yaml`
or any `prompts/*.md`): also update the workflow's `README.md` in the
same PR. The Flow mermaid, Steps table, Inputs/Outputs tables, and
Related-links section must reflect the new shape. A stale README is
worse than none — readers trust it. The invariant is codified in
[`plugins/wise/CLAUDE.md`](./plugins/wise/CLAUDE.md)'s Invariants
section.

After either, run `bash plugins/wise/engine/engine.sh compile-check <name>`
and `just check`. Confirm declared dependencies and bump the version.

### 9.7 Testing a workflow change locally

```bash
bash plugins/wise/engine/engine.sh compile-check example-workflow
bash plugins/wise/engine/engine.sh preflight example-workflow
just check
```

The checks validate definitions without launching a model. An interactive
end-to-end run uses `/wise-workflow-run example-workflow` after plugin reload;
select and authenticate the intended provider first.

### 9.8 Adding a required dep to `/wise-init`

When a `wise` skill acquires a new CLI / runtime dependency that's
worth caching up-front (rare — most new deps belong either in
`.mcp.json` or `plugin.json`'s `dependencies:` array), the
three-step procedure is:

1. **Add a probe to `plugins/wise/scripts/init.sh`.** New subcommand
   `probe-<name>` following the `probe-python` /
   `probe-gh` pattern. Must emit `STATUS=ok|missing`, `BINARY=`,
   `VERSION=`, plus any dep-specific fields. No Python dependency in
   this script — it runs before Python is confirmed.
2. **Update `plugins/wise/skills/wise-init/SKILL.md`** to walk the
   user through the new dep in its usual order. Include installer
   options with concrete commands to paste; don't run installers
   from the wizard.
3. **If the new dep is hard-required by the workflow engine**, add it
   to `REQUIRED_DEPS_FAST_PATH` in
   `plugins/wise/scripts/init-registry.py`. If it's only needed by
   specific skills or workflow steps, skip this.

Bump the plugin's `version` (minor — new runtime requirement is a
user-visible change).

### 9.9 Explicitly deferred

Cross-workflow composition and age-based worktree cleanup are not implemented.
Host-specific setup and registration acceptance belongs to P6 of the
[Python engine plan](docs/plans/python-workflow-engine.md).

### 9.10 The agent roster

`plugins/wise/agents/*.md` is a plugin-level roster of SDLC role
subagents (catalogued in `plugins/wise/AGENTS.md`). They are real Claude
Code plugin subagents — auto-discovered on install, invocable as
`subagent_type: wise:<name>` — that a Claude agent child can adopt or delegate to.

**To add or edit a role:**

1. Add/edit the card `plugins/wise/agents/<role>.md` — frontmatter is
   `name` (= filename stem), `description` (concrete enough to drive
   role selection), `tools`, `model: inherit`, `effort`, and
   `color`, then the role's system prompt as the body. Plugin
   subagents **ignore** `hooks` / `mcpServers` / `permissionMode` —
   never add them.
2. Add/update the role's row in `plugins/wise/AGENTS.md` AND the repo-root
   `AGENTS.md` table.
3. Run `just validate`; canonical roster checks validate the card.
4. Minor version bump (new roles are additive).

`plugins/wise/agents/*.md` is the canonical source; the repo-root
`AGENTS.md` and `plugins/wise/AGENTS.md` are *project-instructions*
docs (not loadable registries) whose roster tables mirror it — keep
them in sync the same way workflow READMEs track their YAML.

V2 workflow steps use `type: agent` and an explicit prompt. V1 roster bindings
are folded into prompts by the importer; they are not a second dispatch path.

### 9.11 Supervised execution

Claude Code's `Task` has no timeout or heartbeat: a subagent that hangs
mid-tool-call hangs the conductor indefinitely, and a background teammate that
finishes a turn goes idle and waits forever unless messaged. **Supervised
execution** is wise's watchdog answer — a leader loop that detects a stalled or
idle-but-unfinished worker, nudges it, and escalates if it stays stuck. It is
the automation of the manual "ping all your subagents, are you on track?" nudge.

The single source of truth for the routine is
`plugins/wise/references/supervise-loop.md`. It is consumed by:

- the `implement-plan.md §2a` executor fan-out under `SUPERVISE=yes` (the
  `-auto` orchestrators pass it; the default is plain blocking `Task`);
- the standalone `/wise-supervise [team]` skill — attach the loop to any
  already-running team (e.g. an ad-hoc `ticket-pr-run`).

**The hard invariant:** a live watchdog is only possible when workers are
addressable BACKGROUND teammates (`Agent(team_name, name, run_in_background:
true)`), so the conductor's turn stays free to poll + `SendMessage`.
The standalone supervisor watches conversation teammates. The Python workflow
engine independently runs headless provider children and monitors their
activity through `wise_engine.channel`.

**Liveness contract.** Workers heartbeat via
`wise-helpers.py worker-heartbeat <run-dir> <name> [phase] [task]` (writes
`<run-dir>/workers/<name>.hb`); the supervisor polls via
`wise-helpers.py stale-workers <run-dir> [expected-csv]` (silent when all fresh —
Monitor-safe) and reads thresholds via `wise-helpers.py supervise-config`. The
knobs are distinct from the session-staleness knob on purpose: `WISE_WORKER_STALE_SECS`
(180s, worker-hang) is NOT `WISE_SESSION_STALE_SECS` (1800s, run-abandonment);
plus `WISE_WORKER_POLL_SECS` / `_MAX_NUDGES` / `_MAX_RESPAWNS`.

**To change the supervisor's behaviour,** edit `supervise-loop.md` (the routine)
and/or the `wise_engine.supervision` `worker-heartbeat` / `stale-workers` / `supervise-config`
subcommands — never fork a divergent copy into a skill. Minor version bump
(supervised execution is additive — the blocking-`Task` path stays the default
everywhere except the `-auto` implement phase).

---

## Things to avoid (cumulative, learned from real mistakes)

- Adding a `SessionStart` hook to "run something automatically on every
  session." Every added hook is a permission-prompt tax and a source of
  "why did Claude do that?" reports.
- Storing plugin state anywhere other than `${CLAUDE_PLUGIN_DATA}` (or
  the two documented exceptions — the init registry and per-workspace
  workflow run state). The rationale is in `plugins/wise/CLAUDE.md` —
  read it before proposing a change here.
- Letting a `/wise:*` skill invoke another `/wise:*` skill directly.
  Skills are user-facing entry points. Extract shared logic into
  `scripts/` and have both skills call it.
- Broadening `allowed-tools` to make a skill "just work." Every permission
  is a prompt the user will see — be precise.
