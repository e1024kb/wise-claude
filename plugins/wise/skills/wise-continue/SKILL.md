---
name: wise-continue
description: >-
  Continue the work of this session after an interruption (a network
  drop, a crash, a closed laptop, a usage limit, a stopped turn):
  check the real state first, list every open question with a Q code
  so the user can answer them, then continue each task that does not
  wait for an answer. An interrupted step is never repeated from
  memory: the skill checks if it finished, half-finished or did not
  start. Invoked as `/wise-continue` (bare alias) or
  `/wise:wise-continue` (canonical). Use whenever the user says "we
  were interrupted", "continue from where you left off", "pick up
  where you stopped", "carry on", "resume the work", "the connection
  dropped, go on", "what is still open, then continue", or types
  `/wise-continue`. For a paused engine run alone use
  `/wise-workflow-resume`; for a status report with no further work
  use `/wise-report`; for a forked session use `/wise-fork`.
argument-hint: "[<what to do first>]"
allowed-tools: Read, Bash(git rev-parse --is-inside-work-tree), Bash(git status --porcelain), Bash(git branch --show-current), Bash(git log -5 --oneline), Bash(gh pr view:*), Bash(gh pr checks:*)
---

# /wise-continue - continue after an interruption

Before executing, follow [model fallback](../../references/workflow-host-control.md#model-fallback)
for unavailable models or delegation routes, including in autonomous procedures.

At every skill start, identify your main/child role and the current client
and GUI/TUI question tools, then read and follow the
[question lifecycle](../../references/workflow-host-control.md#keep-asynchronous-questions-open).
Keep asynchronous prompts open until answered; this rule does not authorize
questions in autonomous or otherwise prompt-free procedures.

## Why this skill exists

A session can stop in the middle of its work. The network drops at
night, the laptop sleeps, a usage limit ends the turn. The user comes
back and types the same sentence each time: "we were interrupted,
continue from where you left off, and give me the open questions".

That sentence hides two risks. The agent can repeat a step that had
already finished (a second commit, a second PR comment, a second
push). The agent can also continue and leave a question unanswered
that it asked hours ago, so the user does not know that work waits
for them. This skill makes the restart safe and makes the open
questions visible.

This skill is the opposite of `/wise-fork`. After a fork, the work
before the fork belongs to the other session. After an interruption,
all of the work still belongs to this session.

## Invocation

```
/wise-continue
/wise-continue <what to do first>
/wise:wise-continue [<what to do first>]   # canonical namespaced form
```

## Arguments

Read `$ARGUMENTS`. All of it is free-form text: what the user wants
first, or a change to the plan ("skip the docs", "start with the
failing test"). There are no flags. When the text is empty, continue
in the order that the work had before the interruption.

Before any other work, reject a text that is only a placeholder: an
angle-bracket form (`<what to do first>`), a shell variable (`$X`,
`${X}`), a curly-bracket form (`{text}`), or the literal `TODO`,
`FIXME`, `...` or `?`. Print this and stop:

```
"<the text>" is a placeholder, not an instruction.
Usage: /wise-continue [<what to do first>]
```

Do not ask for a new value. All other text is valid.

The text can change the order and the scope of the work. It is not
an approval for an action that needs one (see step 4).

## Procedure

### 1. Find where the work stopped

Read the conversation above this invocation. If the context was
compacted, use the summary and the task list, and read a saved
handoff file when the summary names one. Make three lists:

- **Tasks in flight**: each task that the user asked for and that is
  not complete, with its last known step.
- **The last step**: the tool call or command that ran, or was about
  to run, when the session stopped. Its result can be absent.
- **Open questions**: each question to the user that has no answer,
  each decision that the user must make, and each approval that the
  work waits for. Include a question from much earlier in the session
  if no answer came.

Do not treat the invocation of this skill as the answer to an open
question. "Continue" tells you to continue the work. It does not say
"yes" to a merge, a deploy, a delete or a design choice.

### 2. Check the real state

What you remember about the last step is not evidence. A step with
no result can be finished, half-finished or not started. Check the
state that the tasks in flight depend on, and no more than that:

- **Working tree**. Detect a repository with
  `git rev-parse --is-inside-work-tree`. On a failure or `false`,
  skip this check silently. Inside a working tree, run exactly:

  ```bash
  git status --porcelain && git branch --show-current && git log -5 --oneline
  ```

  Compare the result with the last step. Look for a commit that
  already exists, an edit that is half-written, a merge or rebase
  that is in progress, and a branch that is not the one you expect.
- **Pull request**, when a task has one: `gh pr view` for its state,
  head commit and review decision, and `gh pr checks` for CI. A PR
  can be merged, closed or changed by another person in the
  meantime.
- **Background work**: shells, watchers, subagents, delegated
  sessions and scheduled tasks that this session started. Most of
  them do not survive an interruption. List the tasks of the session
  with the tools that the host gives you, and find which are alive,
  which finished and which are gone.
- **Workflow runs** on the wise engine that this session conducted:
  read the run status with the engine's status tool.
- **Messages**: with Wise messaging on, read the messages that
  arrived during the interruption.
- **Files that you were writing**: read each one again before you
  edit it. A file can hold half of an edit.

When a check is not possible, say so in the report. Do not guess.

### 3. Report

Print one short report before you continue. Keep it brief: the user
reads it to see that the restart is safe and to find their questions.

```
Continue: <one sentence - where the work stopped>

State
- <what the checks found, one line per finding that matters>

Next
- <each task that continues now, in order>

Open questions
- Q1. <question> - <your recommendation, when you have one>
- Q2. ...
```

Rules for the report:

- Give each open question a code (`Q1`, `Q2`, ...). If a question
  had a code earlier in the session, keep that code.
- Write each question so that the user can answer it with no scroll
  back: name the thing, the choice and the effect of each answer.
- For each question, say which task waits for it, or say that no
  task waits.
- When there are no open questions, write `Open questions: none`.
- Put the open questions last in the report, because the user reads
  the end of a message first.

### 4. Continue

Continue each task in flight that does not wait for an answer. Apply
the text from `$ARGUMENTS` to the order and the scope.

- **Redo only what the check shows as not done.** A step that
  finished stays finished. For a half-finished step, complete the
  part that is missing. Do not repeat a commit, a push, a PR, a
  merge, a posted comment or a sent message because its result is
  absent from the conversation.
- **Start background work again only when a task needs it.** Start
  the watcher, the subagent or the delegated session again with the
  same job. Do not start a second copy of one that is alive.
- **An interrupted workflow run**: read
  `${CLAUDE_PLUGIN_ROOT}/skills/wise-workflow-resume/SKILL.md` and
  follow it as a procedure for that run. Do not call it through the
  `Skill` tool.
- **Approvals.** An approval that the user gave before the
  interruption stays valid for the same action on the same target.
  Check the target again first (for a merge: the PR is open, CI is
  green, the head commit is the one that you expect). An action that
  had no approval gets none from this skill: put it in the open
  questions and do not do it.
- **A task that waits for an answer** stays stopped. Continue the
  other tasks.

When no task was in flight, say so, print the open questions and
stop. Do not start new work and do not propose a plan that the user
did not ask for.

When each task in flight waits for an answer, print the report and
stop. The open questions are then the full output.

### 5. Close the turn

At the end of the turn, give the result of the continued work in the
usual form. Then repeat the questions that are still open, with the
same codes, as the last part of the message. Leave out a question
that the user answered in the meantime.

## Guardrails

- The skill itself changes nothing. Its own tool use is the
  read-only checks of step 2. Its `allowed-tools` list holds the
  exact git commands of that step, with no free arguments, because
  `git branch`, `git log` and `git diff` can also delete or write.
  A check that needs one more command gets the normal permission
  prompt of the session. The continued work runs after it,
  under the normal permissions and rules of the session, as if the
  user had typed the request again.
- Do not repeat a step with an outward effect before you check its
  state. A duplicate comment, commit or message costs more than the
  check.
- Do not answer an open question for the user, and do not read the
  invocation as consent. Defaults are not answers.
- Do not drop a question because it is old. A question leaves the
  list when the user answers it or when the work makes it obsolete.
  In the second case, say that in one line.
- Do not widen the work. Continue what was in flight. New ideas go
  to the user as a question, not into the task list.
- If the conversation shows that this session is a fork, stop and
  name `/wise-fork`. The work before a fork belongs to the other
  session.
- The rules of the session stay in force after the interruption:
  project instructions, the active profile, no-prompt rules of an
  autonomous procedure, and the user's standing instructions.
