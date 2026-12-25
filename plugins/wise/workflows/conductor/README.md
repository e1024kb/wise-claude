# conductor

<!-- This README is the source of truth for how the workflow
     LOOKS to users. Keep it in sync with workflow.yaml and the
     /wise-conductor skill. See CONTRIBUTING.md §9.6 for the
     invariant. -->

A conductor session coordinates many parallel threads from one
main session. Each thread handles one ticket or one topic. A thread is a
child session in the Claude Code desktop app, a T3 thread in T3 Code, and
a background agent or an engine run in other clients: see
[Threads](../../references/thread.md). The conductor
and its threads send messages in both directions. The user stays in
the conductor session for the whole effort, which can last days and
cover dozens of tickets, an epic, or loose topics.

`/wise-conductor` is the entry point. This workflow is its setup: it
asks the conductor's policy questions once and records them in
persistent conductor state. It runs no model and changes no file in the
project. Every ticket thread then runs `ticket-auto` with the setup
fully pre-answered, so no thread asks again.

## Design decision

The conductor is a skill that calls `ticket-auto`, plus this small setup
workflow. It is not a new mode of `ticket-auto` and it does not fork
`ticket-auto` logic.

- Threads, sidebar nesting and session messages belong to the
  main harness. A headless engine child cannot start or message a Claude
  Desktop session, so the conductor loop must run in the main
  conversation: the `/wise-conductor` skill.
- `ticket-auto` stays the unit of work for one ticket. Each ticket thread
  starts one `ticket-auto` run with the `wise_run` arguments the
  conductor generates.
- The conductor is autonomous by default. A request that names tickets
  approves the whole run of each ticket: start, PR, review, fixes and the
  merge when green. Neither the conductor nor a thread asks about these.
- `merge_policy: never` is the opt-in policy that keeps a PR unmerged for
  manual review. `pr_state: draft-then-ready` only opens the PR as a draft
  and does not stop the merge. Both reach `ticket-auto` as settled
  decisions in the run context (`merge_policy: never` or `merge`, and
  `pr_draft: yes` or `no`). A plain `ticket-auto` run passes neither, so its pre-flight and its
  merge are unchanged.
- The state the conductor must keep for days (setup, ledger, per-project
  rules) is tested engine code in `wise_engine/conductor.py`, exposed as
  `wise-helpers.py conductor <action>`.

## When to use

- You work through a release or a list of tickets and want one thread
  for each ticket that you name, in parallel.
- You want to mix ticket work with loose investigation topics and keep
  one ledger of all of it.
- You want each ticket taken from start to merge without questions, in
  dependency order, on the right release branch, with green CI and no
  open review thread.

## When not to use

- One ticket: run `/wise-workflow-run ticket-auto` directly.
- You want the epic's child tickets to run as one engine run with a
  dependency graph: run `ticket-auto` with the epic ref. It fans out
  inside one run.

## Prerequisites

- The wise engine (`/wise-init`), `gh` logged in, and every harness the
  `ticket-auto` tuning uses logged in. The conductor checks this before
  the setup questions (L2).
- A tracker this session can reach (MCP, CLI or a public URL). The
  conductor fetches every ticket itself (L1).
- Claude Desktop for the sidebar tree and session messages, or T3 Code
  for delegated T3 threads. Other clients use the fallback (below).

## Flow

```mermaid
flowchart TD
    P[Step 0: initial prompt<br/>parse tickets, epics, URLs, topics] --> M[detect runtime<br/>desktop, t3 or fallback]
    M --> A[access check<br/>engine preflight, harness logins]
    A --> S1[conductor pre-flight<br/>policy questions]
    S1 --> R[record-setup<br/>bash: validate and write state + project rules]
    R --> S2[ticket-auto pre-flight<br/>harness, permissions, model, effort once]
    S2 --> N[Step 2: plan<br/>dependency order, start the runnable tickets]
    N --> L{loop}
    L -->|ticket| T[fetch ticket, resolve base,<br/>ledger row, brief, start thread]
    L -->|topic| O[ledger row, brief, start thread]
    L -->|report| V[verify PR: state, draft, base,<br/>CI counts, review threads]
    L -->|check the review comments| F[fan out review threads to the owning threads]
    L -->|status| ST[verified table + human items]
    L -->|merged| NX[conductor next:<br/>start or resume the unblocked rows]
    L -->|feedback| RP[new ticket, hold dependents,<br/>revisit the plan]
    NX --> L
    RP --> L
    T --> L
    O --> L
    V --> L
    F --> V
    ST --> L
```

## Steps

| Step | Type | Description |
|---|---|---|
| `record-setup` | `bash` | Runs `wise-helpers.py conductor init --from-env`. It validates every answer (allowed values, a valid fixed branch, a release pattern with known placeholders that gives a valid branch name) and writes `<wise-data>/conductor/<cwd-slug>/<conductor_id>/state.json` and the per-project rules `project.json`. A rerun replaces the setup and keeps the ledger and the stored `ticket-auto` answers. |

## Inputs (the setup questions)

Defaults come first in every choice.

| Input | Values | Default | Meaning |
|---|---|---|---|
| `conductor_id` | `[A-Za-z0-9._-]`, max 80 | - | The conductor session id (or a short name). The skill sets it. |
| `conductor_mode` | `desktop` \| `t3` \| `fallback` | `fallback` | Where threads run. The skill sets it from the tools it has. |
| `base_rule` | `default` \| `fixed` \| `release` | `default` | The base branch rule, resolved per ticket (L4). |
| `base_fixed` | branch name | blank | The fixed base, for `base_rule: fixed`. |
| `release_field` | field name | `fixVersion` | The ticket's release field, for `base_rule: release`. |
| `release_pattern` | pattern | `release-{version}` | Release to branch. `{version}` replaces dots with dashes, `{raw}` keeps the value, `{major}` / `{minor}` / `{patch}` pick parts. `26.11.0` maps to `release-26-11-0`. |
| `release_missing` | `default` \| `stop` | `default` | A ticket without a release value: use the default branch and record it, or hold the ticket. Two different release values hold the ticket. |
| `merge_policy` | `green` \| `never` | `green` | Merge when CI is green and every review comment is handled, or keep the PR for manual review. |
| `pr_state` | `ready` \| `draft-then-ready` | `ready` | Ready for review when opened, or draft during the thread's run and ready at the end (L7). |
| `questions` | `none` \| `allowed` | `none` | `none` is fully unattended: every question is pre-answered in the brief (L8). |
| `overlap` | `follow-base` \| `stop` | `follow-base` | Follow the convention on the base branch, never undo another ticket's fix, record each conflict in an `Overlap` section of the PR body (L9). |
| `auth_fallback` | `stop` \| `direct` | `stop` | When `ticket-auto` cannot run (a logged-out harness or a stopped engine at the pre-flight check, or `AUTH_REQUIRED` in a thread): report once and start no ticket thread, or use direct mode: a new thread per ticket that does the ticket itself with the same gates (L2). |
| `tracker_writeback` | `no` \| `yes` | `no` | Post tracker comments or not. |
| `poll_seconds` | 15 to 3600 | `60` | The tracker checks every thread and its PR at this interval. |
| `stall_minutes` | 1 to 1440 | `15` | A thread with no report and no push for this time is stalled. The conductor pings it. |
| `max_parallel` | 0 to 50 | `0` | How many threads can work at the same time. `0` is no limit. With a limit, the conductor holds the other tickets until a thread ends, and asks nothing. |

The harness, model and effort for each `ticket-auto` step come from the
`ticket-auto` pre-flight, asked once in the same setup. "One choice for
all step groups" is its first option. The skill stores those answers with
`conductor set-answers`. Per-thread answers (`worktree`, `input.*`) are
never stored: the conductor sets them for each thread. The exception is
`input.implement_minutes`, the implement time limit that every thread reuses.

## Outputs

| Output | Where | Description |
|---|---|---|
| Conductor state | `<wise-data>/conductor/<cwd-slug>/<id>/state.json` | Setup, `ticket-auto` answers, ledger, learned expected CI jobs per base branch. |
| Project rules | `<wise-data>/conductor/<cwd-slug>/project.json` | Base rule and mapping, merge policy, PR state, worktree pattern, expected CI jobs. A later conductor of the same workspace starts from them. |

`<wise-data>` is `$XDG_DATA_HOME/wise`, else `~/.wise`.

## Threads

| Kind | Started when | What it runs |
|---|---|---|
| Ticket thread | The user names a ticket that the tracker knows (Jira, Linear, GitHub Issues, or any tracker this session can reach) | `ticket-auto` with the setup, fully pre-answered |
| Topic thread | The user asks for a session on any other subject | A plain session with the user's brief, no workflow |

Both kinds get the same two-way messaging with the conductor.

### One ticket, one thread

A new ticket or a new topic always gets a new thread. The conductor never
sends a new ticket to an existing thread, also when that thread is idle or
its ticket is merged (L14). The rule is an invariant: it wins over a
handover brief, a stored project rule, a prompt text, and cost or speed
reasons.

- A ticket in flight stays in its thread until the merge.
- A thread owns its ticket and every subtask and child ticket of that
  ticket, and does them all in itself. The user decides the unit: each
  ticket that the user names is one thread. A named epic is one thread
  that does all its child tickets. For one thread per story, the user
  names the stories.
- A thread starts no threads. Only the conductor starts a thread.
- The conductor sends an existing thread only a status ping, a pause or a
  resume, a review round, and a follow-up on the ticket that the thread
  owns.
- Threads can send messages to each other about overlapping work. Such a
  message never moves a ticket to another thread.

The helper holds the rule:

- `conductor add-thread` and `conductor update-thread` exit non-zero for a
  `session_id` that another row owns, unless that row is still `queued`.
  The message names the owning row. There is no override.
- `conductor status` prints `WARNING session-reused`, and the tracker
  prints `EVENT session-reused` one time, for two rows that share a
  session and for a row at work that got a brief but has no session of its
  own.
- `conductor title` gives each thread the title
  `<code> <ticket>: <short title>`, so the sidebar shows which thread does
  which ticket.
- `conductor brief --context-from <ref>` copies the facts of a sibling row
  (repository, base, branch, PR, pins, open decisions, notes) into the
  brief of a new thread, marked as data. A warm thread is then no reason
  for reuse.
- Each brief tells the thread its scope: its ticket and the subtasks of
  it, no other ticket, no new threads.

### Direct mode

When `ticket-auto` cannot run (the harness CLI is logged out, the engine
is down) and `auth_fallback` is `direct`, the conductor uses direct mode.
Each ticket still gets its own new thread. `conductor brief --mode direct`
writes a brief that names no workflow: the thread does the ticket itself
and passes the same gates in order (plan, implement, local review, PR, CI
green, 0 unresolved review threads, merge per policy). The row records
the mode (`run_mode`), and `conductor payload` refuses such a row. The
conductor tells the user once which mode is active and why. With
`auth_fallback: stop`, the conductor starts no ticket thread and reports
the login command.

### Invariants and handover

`conductor.invariants` derives the rules that hold for the whole effort
from the setup and the answers: one ticket one thread, verify before
report, the thread model and effort, the merge policy, "the skill
wins", "start threads without a question" and "archive finished
threads". Each save stores them in `state.json`. `conductor show`,
`conductor status` and `conductor watch-health` print them, so a
conductor reads them again after a compaction. In Claude Code, the
SessionStart hook `hooks/conductor-invariants.sh` prints them for the
session that ran `conductor init` or `conductor invariants`, and for no
other session.

`conductor handover` writes the takeover brief for a new conductor
session from the ledger and the invariants. It replaces a free-text
brief. On `--resume`, and when a prompt text contradicts an invariant, the
skill wins and the conductor tells the user the conflict in one line.

### Ticket thread brief

`conductor brief` writes a self-contained brief:

1. The ticket key, title, description and comments, fetched by the
   conductor (L1).
2. The worktree rules. `ticket-auto` (worktree_mode `new`) fetches
   `origin/<base>` and adds the worktree itself. A thread that implements
   directly first runs `git fetch origin <base>` and
   `git worktree add ../<repo>.<KEY> -b <KEY> origin/<base>` (L3).
3. The full setup as fixed answers, including the exact `wise_run`
   arguments for `ticket-auto`. Every `ticket-auto` pre-flight question
   is answered, so `wise_run` never returns `MISSING_ANSWERS`.
4. The overlap rule and the sibling PRs the conductor knows in the same
   area (L9).
5. The definition of done: a PR on the right base, green CI with every
   expected job, merged when green (or kept unmerged under the `never`
   policy), a test that fails on the old code for each fix, no end of
   turn while CI runs, and a report of what changed and what was not
   verified by hand (L5, L6, L11, L13).
6. The autonomy contract, the thread scope (L14), the thread's code and
   the conductor's session id. The thread asks nothing about the start,
   the PR, the review or the merge. It stops and reports only for the stop
   cases (see Autonomy).

Optional parts: the facts of sibling rows (`--context-from`), and the
direct-mode gates in place of the `ticket-auto` arguments (`--mode direct`).

### `ticket-auto` with the conductor policy

The thread's run context carries `decisions.merge_policy` and
`decisions.pr_draft`. With `pr_draft: yes` the unit opens the PR with
`--draft`. With `merge_policy: never` the watch loop runs as usual (CI,
bot review threads, local review per head, fixes) and, at the point where it
would merge, runs `gh pr ready` (draft PRs only) and ends the unit with
the verdict `ready`. The worktree is kept. No merge guard can fire on a
draft, and nothing is merged.

## Wise messaging

When the user turned on [Wise messaging](../../../../docs/wise/messaging.md)
and the conductor session has the `wise_comm_*` tools, `conductor mode`
reports `messaging: true`. It needs the `push` setting too, and no
`WISE_COMM=off`. The conductor then uses the message hub:

1. The conductor calls `wise_comm_invite` for each thread (not in fallback
   mode, where a background agent cannot join) and stores the
   reserved name in the row (`comm_name`). `conductor brief --comm-name N
   --comm-token T` adds the join step and the report rules to the brief.
2. A thread sends its run id, its PR URL, each blocker and its result to
   `@parent` while it works. A conductor that is in a turn gets these
   lines in its context at once. An idle conductor gets them at its next
   turn (`wake` is off by default): a tracker line, a user message or the
   thread's turn-end report starts that turn.
3. The conductor sends to `session/<comm_name>`, or to `@children` for
   all threads. With the `commands` setting on, a pause, a resume and a
   review round go as a `command`, and the thread's reply confirms it.
   With `commands` off they go through the host route, because a thread
   does not make a change for a plain message.
4. A busy thread reads a message when its tool call ends. An idle session
   does not read a message by itself, so the conductor also sends one
   line through the host route (session message, `t3_thread_send`). A
   thread never waits in a request for an idle conductor: it puts its
   question in its turn-end report too.
5. Each session shows the messages as marked blocks in its chat (the
   `show` setting), so the user can follow the conversation.

A message is a claim. The conductor still verifies each PR on GitHub. The
conductor never changes the messaging settings. With `messaging: false`
the conductor works as before, through the host route only. A headless
engine child of `ticket-auto` does not join the hub: it reports through
`wise_report`, and the session that conducts the run relays what matters.

## Claude Desktop behavior

1. Detection at runtime: `conductor mode --tools <names>` reports
   `desktop` when `mcp__ccd_session__start_session` and a session
   messaging tool are both available. Environment variables are not used.
2. Each thread starts with `mcp__ccd_session__start_session`,
   `initiation: "user_asked"`, so the sidebar shows it nested under the
   conductor session.
3. Each thread gets a short stable name (the lowercased ticket key, for
   example `proj-12`) and the title of `conductor title`:
   `<code> <ticket>: <short title>`, under 60 characters.
4. Conductor to thread: messages go to the thread's `local_...` session id,
   never to a display name.
5. Thread to conductor: the thread's turn-end report reaches the conductor
   on its own. A blocked thread messages the conductor's session id.
   With Wise messaging on, the thread also sends each progress line to
   `@parent` (see "Wise messaging" above).
6. The conductor binds every thread PR to its own session (`bind_pr`) as
   soon as the PR exists, so its PR panel lists every PR of the effort.
   The client sets the panel order. The status report gives the work
   order (blocked, open, working, merged, closed).
7. The tracker runs under the `Monitor` tool, so each `EVENT` line wakes
   the conductor. Without `Monitor`, it runs as a background shell
   command, and the conductor reads its output on each turn.

## T3 Code behavior

Researched at `pingdotgg/t3code@7ddc81d6`. Not tested live yet.

1. Detection at runtime: `conductor mode --tools <names>` reports `t3`
   when the T3 Code tools `delegate_task` and `t3_thread_send` are both
   available, in any form (`mcp__t3-code__<tool>`, `mcp__t3_code__<tool>`,
   `t3-code.<tool>`). `t3` wins over `desktop`. Under Codex,
   `delegate_task` and `t3_thread_wait` exist only as
   `t3-code-direct.<tool>`.
2. Each thread starts with `delegate_task`, `mode: "async"` and
   `isolation: "shared"`. `ticket-auto` makes the worktree, because
   `delegate_task` cannot pick a base branch. The thread inherits the
   conductor's provider and model.
3. The ledger row stores the T3 thread id as `session_id` and the
   task id as `task_id`. A send to a finished thread starts a new task, so
   the conductor records the new `task_id`.
4. Conductor to thread: `t3_thread_send` to the T3 thread id, with
   `mode: "auto"`.
5. Thread to conductor: the thread's final reply wakes the conductor session.
   The conductor does not poll a running thread. A thread question also
   wakes it. The conductor answers with `t3_pending_request`.
6. The stall check reads `task_status`. `task_cancel` stops only the T3
   thread. A pause cancels the thread's `ticket-auto` run with `wise_cancel`
   and its `run_id` before the row becomes `held`.
7. The conductor does not call `link_pull_request`, because that tool
   links the PR to the conductor session and settles it on merge.
8. Archive: `t3_thread_organize` with `action: "archive"` and the T3
   thread id of the row. The conductor calls it only after the thread's
   final reply to the done check arrived.

## Fallback behavior

Outside Claude Desktop and T3 Code (plain CLI, other harnesses) the conductor prints
once that the sidebar tree is not available. Threads run as background
agents (named after the ledger row) or as `ticket-auto` engine runs
started from `conductor payload`. The ledger, the briefs, verification,
the status report and the review-comment round stay the same.

## Conductor duties

- One ticket, one thread: a new thread for each new ticket or topic,
  never a new ticket in an existing thread (L14).
- Ledger: one row per thread with ticket or topic, session id and name,
  worktree, branch, base branch, PR number, run mode, pins, open
  decisions, state (`queued`, `starting`,
  `running`, `waiting`, `held`, `ready`, `merged`, `closed`, `failed`),
  dependencies (`depends_on`), last verified CI result, open review
  threads, manual QA items and notes.
- Archive finished threads: the tracker prints `EVENT done-check` for a
  row whose PR is merged or closed, 10 minutes after the last report of
  its thread. The conductor asks the thread "is all of your work done?".
  The thread first closes what it started, then answers `DONE: yes` or
  `DONE: no`. After `DONE: yes` the conductor verifies the row again and
  runs `conductor archive`, which refuses until the answer and the PR
  facts agree. Then it archives the thread in the client (`archive_tool`
  of `conductor mode`; with no such tool the row gets a ledger mark only)
  and tells the user with one `ARCHIVED` line. No question to the user,
  and only threads of this ledger (L15). `conductor stale` lists the
  rows on demand, `conductor unarchive` restores a row. A thread gets
  the question two times at most with no answer, and five times in all.
  After that the row is `silent` and the status report lists it for the
  user. A new report of the thread makes its answer old.
- Verify before reporting: `conductor verify` folds `gh pr view`,
  `gh pr checks` and the GraphQL review threads into the row. CI is green
  only when nothing fails or is pending and every expected job ran. The
  first green run on a base records its job names, so a later run that
  drops a job is `incomplete` (L5). A draft with pending CI gets a nudge
  (L6). A merge under the never policy is a warning.
- Review-comment round: `conductor fanout` turns the unresolved review threads of
  every open PR into one message per owning thread, with review thread ids and
  comment ids, and the instruction to check each finding, fix valid ones
  with a test that fails without the fix, reply with evidence on invalid
  ones, resolve the review thread and wait for green CI (L10, L11).
- Reference codes: every ledger row has a stable code (`C1`, `C2`, ...)
  that never changes. The status table, the tracker events and every
  message carry it. Items that need a human are `N1`, `N2`. Each thread
  brief gives the thread its code and the reference-code contract. The
  thread codes its findings, decisions, questions, risks and actions
  (`F1`, `D1`, `Q1`, `R1`, `A1`). It answers review threads by `T` code.
- Status report: a table of all threads with the verified state, then
  the items that need a human: manual QA, decisions, cleanup (L13). The
  rows are in work order: `blocked` (CI red or incomplete, merge conflict,
  wrong base, failed thread), `open` (waiting for CI, review or merge),
  `working` (no PR yet), `queued` (not started or held), `merged`,
  `closed`.
- Autonomy: a request that names tickets is the approval for each whole
  run. The conductor does not ask whether to start, open a PR, review,
  fix comments or merge. The `/wise-conductor` request is also the
  standing request to start threads: the conductor starts each thread of
  the effort by itself, never asks the user to confirm a start, and never
  asks the user to start a thread or a session by hand (invariant I7).
  It stops a ticket and reports only in these
  cases: the fix attempts run out with CI still red, a conflict has no safe
  resolution, branch protection needs a human approval, the ticket is too
  vague to implement, or a login or an access is missing. A stopped
  ticket holds its dependents. Independent tickets continue.
- Dependency order: the conductor reads ticket links, the epic structure
  and the code areas, and records `depends_on` for each row. Tickets with
  no open dependency run in parallel. The `max_parallel` answer of the
  setup is the only limit: `conductor next` then lists no more rows than
  the free slots and puts the other rows in `limited` (invariant I8). A
  row in `starting`, `running` or `waiting` takes a slot. A `ready` row
  takes a slot until its merge, and takes none with the `never` policy. `conductor next` lists
  the rows to start or resume after each merge. A dependent ticket starts
  from the updated base.
- Feedback and replanning: feedback on finished work becomes a new
  ticket. The conductor tells the user the new ticket and when it runs.
  When the feedback changes a running ticket, the conductor holds that
  ticket (`held`, a dependency on the new ticket) and resumes it after the
  new ticket merges.
- Alignment check: when the whole epic or topic is done, the conductor
  sends one summary with the manual QA items. It may ask the user to
  confirm that the result meets the initial requirements. This check
  never holds other work.
- Tracker: `conductor watch` runs in the background for the whole effort.
  Each `poll_seconds` it fetches every open PR and finds the PR of a thread
  branch that has none yet. It folds the facts into the ledger and prints
  one `EVENT` line for each change: PR opened, ready, merged or closed, CI
  change, merge conflict, new review threads, a thread that is stalled,
  and a row that breaks "one ticket, one thread" (`session-reused`).
  The conductor reacts to each line, tells the user, and pings a stalled
  thread for its progress. Thread reports and messages still reach the
  conductor directly, and `conductor seen` resets the stall timer.
- Tracker guards: every `gh` call has a 30-second timeout. A heartbeat
  file records each pass. A second watcher of the same conductor exits.
  Five failed passes in a row stop the watcher with a reason. After 240
  minutes it exits so that a fresh one starts. `conductor watch-health`
  reports `running`, `stuck` (alive, no pass for too long) or stopped,
  and `--reap` stops a stuck one. The conductor checks the health on each
  turn and starts the watcher again when it is not running.

## Lessons from the field

Each lesson is a requirement. The code in brackets says where it applies.

- **L1 [ticket thread]**: A subagent inside `ticket-auto` could not reach
  the tracker connector. The conductor fetches the ticket and passes the
  full text (comments included) into the run context.
- **L2 [ticket thread]**: `ticket-auto` failed with `AUTH_REQUIRED` when the
  harness CLI was not logged in. The conductor runs the pre-flight check
  before it starts threads. `auth_fallback` chooses stop or direct mode.
  Direct mode is a brief for a new thread, never a new ticket in an
  existing thread.
- **L3 [worktree]**: A thread forked from a session in a plain checkout
  shares that checkout. Every ticket gets its own worktree from a freshly
  fetched remote base. Nothing touches the user's main checkout.
- **L4 [base branch]**: Tickets in one effort can target different release
  branches. The base is resolved per ticket.
- **L5 [CI]**: The CI provider sometimes drops jobs. "No failures" is not
  green: the expected jobs must have run.
- **L6 [thread lifecycle]**: Threads ended their turn with CI pending and
  the PR in draft. The brief forbids it, and the conductor nudges.
- **L7 [merge]**: `ticket-auto` merged by default. Under never-merge the PR
  stays a draft during the run and becomes ready at the end.
- **L8 [questions]**: Unattended means every question is pre-answered,
  including overlap and ambiguous scope. Defaults are recorded in the PR
  body.
- **L9 [overlap]**: Tickets of one epic touch the same components. The
  thread searches the tracker and the base history first, follows what is
  merged, and records conflicts in an `Overlap` section.
- **L10 [review]**: Bot reviewers found real bugs after green CI. The
  review-comment round is a core feature.
- **L11 [tests]**: A regression test that passes without the fix is
  worthless. Each fix's test must fail on the old code.
- **L12 [state]**: Long efforts outlive the context window. Setup, ledger
  and per-project rules live in persistent state.
- **L13 [manual QA]**: Threads cannot do manual keyboard, zoom or
  screen-reader checks. Every report names what was not verified by hand,
  and the status report carries those items.
- **L14 [threads]**: A conductor sent more than 10 tickets in a row to the
  same 4 threads, because an idle thread looked cheaper than a new one and
  a handover text said to prefer it. Reuse is harmful. The session title
  names an old ticket, so the user cannot see which thread does which
  ticket. The ledger has several rows for one session. The context of the
  thread grows with each ticket and mixes them. The user cannot stop or
  review one ticket alone. Each ticket and each topic gets a new thread.
  The helper refuses a session that another row owns, and the invariants
  win over a handover brief, a stored rule, and cost or speed reasons.

- **L15 [cleanup]**: Finished threads stayed in the client for days. The
  user could not see which threads still had work. The conductor asks
  each thread whose PR is merged or closed if all is done, verifies the
  `DONE: yes` against GitHub, archives the thread and reports it with a
  fixed `ARCHIVED` line. A thread's "yes" alone is a claim: the helper
  refuses an archive that the PR facts contradict. An archive deletes
  nothing.

## Examples

```text
/wise-conductor We will work through epic PROJ-100 and some extra tickets.
/wise-conductor Fix these three tickets: PROJ-1, PROJ-2, PROJ-3.
/wise-conductor Let's work on the release 4.2 bugs.
/wise-conductor --resume
```

## Related

- [`/wise-conductor`](../../skills/wise-conductor/SKILL.md): the procedure.
- [`ticket-auto`](../ticket-auto/README.md): the unit of work of each ticket thread.
- [`/wise-workflow-run`](../../skills/wise-workflow-run/SKILL.md): pre-flight, ticket fetch and the wait loop the skill reuses.
- [Workflow reference](../../../../docs/wise/workflows.md).
