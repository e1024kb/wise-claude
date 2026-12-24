---
name: wise-ship
description: >-
  Ship the current branch with one command: commit every working-tree
  change, push, create or refresh the PR, watch the PR until CI is
  green and the review comments are handled, then merge it. When the
  base branch needs an approval from another person, it does not merge
  and does not bypass the rule: it stops and reports that the PR is
  green and that the merge waits for that approval. Invoked as `/wise-ship` (bare alias) or
  `/wise:wise-ship` (canonical). Use this skill whenever the user asks
  for the full path from local changes to a merged PR, even when they
  list the steps one by one: "ship it", "ship this", "commit and
  ship", "commit, push, babysit the PR and merge when green", "get
  this merged", "land this", "push it, make CI green, handle the PR
  comments, then merge", or types `/wise-ship`. Also use it when there
  are uncommitted changes and the user answers a "should I commit?"
  question with a request to ship. For a commit and a push
  only, use `/wise-commit-push`. For an open PR that needs only the
  watch and the merge, use `/wise-pr-watch-auto`.
argument-hint: "[<max-fix-attempts>] [--minutes <n>]"
allowed-tools: Read, Write, Edit, Task, AskUserQuestion, TodoWrite, Bash(git:*), Bash(gh:*), Bash(bash:*), Bash(cat:*), Bash(head:*), Bash(mkdir:*), Bash(test:*), Bash(date:*), Bash(printf:*)
---

# /wise-ship - commit, push, PR, watch, merge

This skill has no model preference of its own. The commit stage runs on
the current model and the watch stage asks harness, model and effort
at the engine's pre-flight. Before executing, follow
[model fallback](../../references/workflow-host-control.md#model-fallback)
for unavailable models or delegation routes.

At every skill start, identify your main/child role and the current client
and GUI/TUI question tools, then read and follow the
[question lifecycle](../../references/workflow-host-control.md#keep-asynchronous-questions-open).
Keep asynchronous prompts open until answered; this rule does not authorize
questions beyond the engine's pre-flight in this procedure.

## Why this skill exists

The usual end of a piece of work is one long sentence: "commit, push,
babysit the PR, make sure that CI is green and the comments are
handled, then merge". Each part has a wise command, but the user must
type each one and wait between them. `/wise-ship` runs the full
path with one command.

The skill is a combination of three existing skills. It adds no new
rules: it reads the `SKILL.md` of each one and follows its procedure,
in sequence.

| Stage | Skill that owns the stage |
|---|---|
| Commit | `/wise-commit` |
| PR | `/wise-pr-create-auto` |
| Watch and merge | `/wise-pr-watch-auto` |

Change a rule in the skill that owns it, not here. This skill owns
only four things: the checks before the commit, the push, the sequence
and the final report. The push is here and not taken from
`/wise-commit-push` because that skill refuses a branch that has no
upstream, and a new branch is the usual case for a ship.

A skill file is read as a procedure. It is not invoked through the
`Skill` tool, so the run stays one command with one final report.

## Arguments

Read `$ARGUMENTS` and split it into whitespace-separated tokens:

- `--minutes <n>`: the wall-clock budget of the watch stage. `n` must
  be an integer in `1..1440` with no leading zero. Default: `60`.
- The first remaining token, if present, is `max_fix_attempts`: the
  cap on fix and push rounds. It must match `^[1-9][0-9]*$`.
  Default: `10`.

Anything else is an error: an extra token, a `--minutes` with no value,
a value out of range. Stop before any change with the matching message
and no `SHIP:` line, because no stage started:

```
Unknown argument(s): <the extra tokens>
Usage: /wise-ship [<max-fix-attempts>] [--minutes <n>]
```

```
Unknown --minutes value: <value> (must be an integer 1-1440)
Usage: /wise-ship [<max-fix-attempts>] [--minutes <n>]
```

```
Unknown max-fix-attempts value: <value> (must be a positive integer)
Usage: /wise-ship [<max-fix-attempts>] [--minutes <n>]
```

Both values always go to the workflow as inputs, so pre-flight does not
ask them. The default of 60 minutes is longer than the default of
`/wise-pr-watch-auto` because a ship run has to wait for the first CI
run of a new PR.

## Procedure

Stop at the first stage that fails. A later stage never repairs an
earlier one: a push that failed is not a reason to open a PR.

### 1. Checks before any change

Do these checks first, because the commit stage commits before it
finds a branch problem.

1. Read `${CLAUDE_PLUGIN_ROOT}/references/pr/github-remote.md` and run
   its check. If the outcome is `none` or `other`, print the `watch`
   line from its table, then stop with
   `SHIP: skip reason="origin is not a GitHub repository"`. Do not
   commit and never call `gh pr`.
2. Read the branch:

   ```bash
   git rev-parse --show-toplevel
   git symbolic-ref --quiet --short HEAD
   gh repo view --json defaultBranchRef --jq .defaultBranchRef.name
   date -u +%Y-%m-%dT%H:%M:%SZ
   ```

   The third line is the default branch of the repository, for
   example `develop`. Treat it as `main` below. The last line is the
   start time of this run: step 5 needs it.

   - No branch (detached HEAD): stop with
     `SHIP: failed stage=check reason="detached HEAD; check out a branch first"`.
   - `release*`: stop with
     `SHIP: failed stage=check reason="<branch> is a release branch; check out a feature branch first"`.
     A PR from a new branch would target the default branch, which is
     not what a release branch needs.
   - `main`, `master` or the default branch: after check 3, create a
     feature branch (step 1a), then continue on it.
   - Any other branch: continue.

3. Read `${CLAUDE_PLUGIN_ROOT}/skills/wise-workflow-run/SKILL.md` and
   run its §1 init check now. The watch stage needs the engine, and a
   missing engine must stop the run before the commit, not after the
   PR is open. On a failure, stop with
   `SHIP: failed stage=check reason="<the check's reason>"`.

#### 1a. Create a feature branch from `main`, `master` or the default branch

The user wants one command also when the work started on the default
branch. A push to that branch is never an option, so move the work to
a new branch.

1. If `git status --porcelain` prints nothing and
   `git rev-list --count "origin/<branch>..HEAD"` is `0`, stop with
   `SHIP: skip reason="nothing to ship on <branch>"`.
2. Pick the name:
   - A ticket reference is known (from the conversation, or the one
     that the commit stage would use as the scope): read
     `${CLAUDE_PLUGIN_ROOT}/references/branch-naming.md` and use its
     rule.
   - No ticket: `<type>/<slug>`. `<type>` is the Conventional-Commits
     type of the change (`feat`, `fix`, `chore`, `docs`, ...). `<slug>`
     is 2 to 5 lowercase words about the change, joined with `-`.
     Never invent a ticket reference.
   - If the name exists locally or on `origin`, add `-2`, `-3`, ...
     until a name is free.
3. `git switch -c <name>`. The uncommitted changes and the local
   commits come with it. Tell the user the name.
4. If `<branch>` had local commits that are not on `origin`, say so:
   they are now on the new branch and ship with it, and the local
   `<branch>` still holds them. Do not reset `<branch>`.

### 2. Commit

Read `${CLAUDE_PLUGIN_ROOT}/skills/wise-commit/SKILL.md` and follow its
procedure. It stages every change, drafts the subject and commits. It
does not push: step 3 does.

- `COMMIT: ok ...`: continue.
- `COMMIT: skip reason="nothing to commit"`: continue. The branch can
  have commits from earlier work that are not pushed or not merged.
- `COMMIT: failed ...`: stop with
  `SHIP: failed stage=commit reason="<the reason from the commit stage>"`.

Then confirm that the tree is clean:

```bash
git status --porcelain
```

Output here means that a commit hook changed or made files after the
commit. The watch stage refuses a checkout that is not clean, so stop
now, before the push:
`SHIP: failed stage=commit reason="the working tree is not clean after the commit"`.
List the files for the user.

### 3. Push

Make sure first that there is something to ship:

```bash
BASE="$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)"
git fetch --quiet origin "$BASE"
git rev-list --count "origin/$BASE..HEAD"
gh pr list --head "<branch>" --state open --json number --limit 1
```

If the count is `0` and there is no open PR, stop with
`SHIP: skip reason="nothing to ship: <branch> has no commits over <base>"`.
Nothing was pushed.

Then push the branch to the branch of the same name:

```bash
git push -u origin "<branch>"
```

Always name the remote and the branch. A bare `git push` follows the
upstream, and a branch made with `git switch -c <name> origin/main`
has `origin/main` as its upstream: the push would then go to `main`.
The user asked to ship this branch, so the first push with an upstream
is part of the request.

If the push fails, stop with
`SHIP: failed stage=push reason="<verbatim git error, one line>"`. Do
not retry, pull, rebase or force. The commit stays local and the user
decides.

### 4. Create or refresh the PR

Read `${CLAUDE_PLUGIN_ROOT}/skills/wise-pr-create-auto/SKILL.md` and
follow its procedure from its §1. Its §0 remote check is done (step 1
here) and its `--on` section does not apply. It drafts the body from
the project's PR template and mandates a read of
`${CLAUDE_PLUGIN_ROOT}/skills/wise-human-writing/SKILL.md`. Do not skip
that read.

The procedure ends with `PR-CREATE: number=<n> url=<url>`. Print the PR
url. Ignore its hint to run `/wise-pr-watch-auto`: step 5 does that.
If the procedure fails, stop with
`SHIP: failed stage=pr reason="<reason>"`.

### 5. Watch and merge

Read the approval state first, so the user knows the possible end
before the long stage starts:

```bash
gh pr view --json number,url,state,baseRefName,reviewDecision
```

When `reviewDecision` is `REVIEW_REQUIRED`, tell the user now: the run
will drive the PR to green but cannot merge it until another person
approves.

Then read `${CLAUDE_PLUGIN_ROOT}/skills/wise-pr-watch-auto/SKILL.md`
and follow its §1 (verify the PR) and §2 (conduct the `pr-watch`
workflow). Pass `max_fix_attempts` and `--minutes` from the arguments
of this skill or their defaults, as if the user gave both: pre-flight
then asks only harness, permissions, model and effort per phase.

The engine counts a human comment only from the start of its run, so
a comment that arrives while the user answers the pre-flight is not
seen. Close that gap: after the pre-flight answers and immediately
before the start of the run, read

```bash
gh pr view --json comments,reviews
gh api user --jq .login
```

If a person (not a bot, not your own login) left a comment or a
review after the start time of step 1, do not start the run. Stop
with `SHIP: needs-human pr=<url> reason="<login> commented on the PR"`.

Do the same read one more time when the wait loop shows the first
watch pass of the `process` step. Do not do it earlier: the start call
returns before the watch begins, and the engine sets its comment
boundary only at that point. The read then covers the full interval
from step 1 to the boundary. The engine needs two stable passes, one
poll interval apart, before it merges, so this read comes before any
merge. If it finds a comment or a review from another person, cancel
the run (`wise_cancel`) and stop with the same `SHIP: needs-human`
line.

The engine does the watch: it polls CI and each review bot that the
repo runs, reviews each new head locally with the 3-lens team, fixes
what they raise, pushes, and merges when the PR is green, reviewed and
quiet. It never requests a remote review.

### 6. Report

The run ends with a `verdict` and a `reason` (§3 of
`/wise-pr-watch-auto` lists them). Read the live PR before you report, because the row can be older than the
PR:

```bash
gh pr view --json state,mergedAt,url,reviewDecision,mergeStateStatus
```

Write a short summary (what was committed, the PR link, the number of
watch passes and fix rounds, what was fixed), then one final line,
alone on its own line. Take the first row that matches:

| Live state, verdict and reason | Final line |
|---|---|
| `state` is `MERGED` | `SHIP: merged pr=<url>` |
| `all-green`, the reason starts with `merge blocked`, `reviewDecision` is `REVIEW_REQUIRED`, and no other cause shows (see below) | `SHIP: waiting-approval pr=<url>` |
| `all-green` and `reviewDecision` is `CHANGES_REQUESTED` | `SHIP: needs-human pr=<url> reason="a reviewer requested changes"` |
| any other `all-green` (the wall clock, a failed local review, a merge queue, another branch rule) | `SHIP: needs-human pr=<url> reason="<the row's reason>"` |
| `blocked`, `partial`, `exhausted`, `non-fast-forward`, `human-intervention` | `SHIP: needs-human pr=<url> reason="<the row's reason>"` |
| `failed` or `skipped` | `SHIP: failed stage=watch reason="<the row's reason>"` |
| no row: the user cancelled the pre-flight, or the run failed before the `process` step | `SHIP: failed stage=watch reason="<the run's error>"` |

`waiting-approval` needs all of these conditions. The engine also
gives `all-green` when the time ran out or its own review failed, and a
PR that still needs an approval can be in that state too. The engine
also puts `merge blocked` before each merge error, not only before a
missing approval. Another cause shows when one of these is true:

- The text after `merge blocked:` names something else: a conflict, a
  head commit that does not match, a merge queue, a required check, an
  authentication or network error.
- `gh pr view --json mergeable,mergeStateStatus,isDraft` gives
  `CONFLICTING`, a `mergeStateStatus` other than `BLOCKED`, or a draft.
- `gh pr checks` shows a check that is not green.
- The PR has a review thread that is not resolved.
- You cannot read one of these values.

Then the outcome is `needs-human` with the row's reason. In doubt,
use `needs-human`: a wrong `waiting-approval` tells the user to wait
for a person when something else is broken. GitHub's refusal text is
often generic ("the base branch policy prohibits the merge"), so the
text alone does not prove the cause. `REVIEW_REQUIRED` is GitHub's own
statement that an approval is missing, and the checks above rule out
the other usual causes. In each case, print the text after
`merge blocked:` in the summary, so the user can see what GitHub said.

For `waiting-approval`, say it in plain words before the final line:
the PR is green, all checks passed, the review comments are handled,
and the merge waits for an approval from another person. Suggest
`/wise-pr-add-reviewers` when the PR has no reviewer. Tell the user
the next step: after the approval, merge on GitHub or run `/wise-ship`
again. This outcome is a success of the run, not an error: the
remaining step belongs to another person.

For `needs-human` and for a watch failure, the PR stays open. Give the
reason and the next step: the findings file for `blocked`, the PR for
a human comment, `--minutes` for a run that the wall clock stopped.

## Examples

**Example 1** - feature branch, new work, no branch protection.

```
$ /wise-ship
[feat/PROJ-812-a11y-panel abc1234] feat(PROJ-812): add a11y audit panel
branch 'feat/PROJ-812-a11y-panel' set up to track 'origin/feat/PROJ-812-a11y-panel'
PR-CREATE: number=412 url=https://github.com/owner/repo/pull/412
... pre-flight, 6 watch passes, 1 fix round (lint) ...

SHIP: merged pr=https://github.com/owner/repo/pull/412
```

**Example 2** - the base branch needs one approval.

```
$ /wise-ship --minutes 30
...
The PR is green: all checks passed and the 2 review bot threads are
resolved. The merge waits for 1 approval from another person.

SHIP: waiting-approval pr=https://github.com/owner/repo/pull/413
```

**Example 3** - the user is on `main` with uncommitted changes and no
ticket.

```
$ /wise-ship
Switched to a new branch 'fix/login-redirect-loop'
[fix/login-redirect-loop abc1234] fix: stop the redirect loop after login
...
SHIP: merged pr=https://github.com/owner/repo/pull/414
```

## Guardrails

- Never bypass branch protection: no `gh pr merge --admin`, no approval
  of the PR by its author, no change of a repo rule. A required
  approval ends the run as `waiting-approval`.
- Never merge from this skill. The engine's watch stage owns the merge
  and binds it to the head that it validated.
- Never `--force`, `--force-with-lease`, `--no-verify`, `--amend`, pull
  or rebase. Never push to `main`, `master`, the default branch or
  `release*`: on the first three the work moves to a new branch first.
- Never trigger or request a review bot (Copilot code review,
  CodeRabbit). The engine never does either.
- The only questions are the engine's pre-flight and a gate that the
  run opens. Never answer one yourself and never ask anything else.
- A comment or review from another person on the PR stands the run
  down. Report it as `needs-human`. A comment from the GitHub account
  that runs the skill does not stop the run: to stop it, cancel the
  run. Do not answer the comment and do not start the watch
  again without the user.
- Sonar issues are not part of the engine loop. Point the user to
  `/wise-pr-watch` for a PR that Sonar gates.
- Never execute a workflow step here: the engine's provider children
  run the watch, fix and review phases.
- Never invoke another wise action skill through the `Skill` tool. The
  three skill files are read as procedures. Their guardrails apply to
  their stages.
- Without a GitHub remote, stop at step 1. Never call `gh pr`.
- `/wise-workflow-resume <run_id>` continues a watch stage that was
  interrupted. A new `/wise-ship` is also safe: each stage finds the
  work that is already done.
- Profile-insensitive by design: the session token-budget profile
  (`/wise-profile`) does not change this skill. Pre-flight asks model
  and effort for the watch stage.
