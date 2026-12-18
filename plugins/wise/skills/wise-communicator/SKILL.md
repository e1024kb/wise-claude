---
name: wise-communicator
description: >-
  Turn Wise messaging between AI coding sessions on or off, show who is
  connected and what is undelivered, and teach this session how to use its
  communicator: send info, context or a request to another session, answer
  messages, start a child session that reports back. Local only: a hub
  process on this machine, no network. Off by default. Invoked as
  `/wise-communicator` (bare alias) or `/wise:wise-communicator`
  (canonical). Use when the user says "message the other session", "talk to
  my other Claude", "turn on wise messaging", "who is connected", "ask the
  child session", or types `/wise-communicator`.
argument-hint: "[on | off | status | health | log | set <key> <true|false> | <what to send to whom>]"
allowed-tools: Read, ToolSearch, AskUserQuestion, Bash(bash:*)
---

# /wise-communicator - messaging between sessions

Preferred model: the current model; preferred effort: `low`. Resolve availability before work;
do not silently substitute.

Before executing, follow [model fallback](../../references/workflow-host-control.md#model-fallback)
for unavailable models or delegation routes, including in autonomous procedures.

At every skill start, identify your main/child role and the current client
and GUI/TUI question tools, then read and follow the
[question lifecycle](../../references/workflow-host-control.md#keep-asynchronous-questions-open).
Keep asynchronous prompts open until answered; this rule does not authorize
questions in autonomous or otherwise prompt-free procedures.

Read [the communicator reference](../../references/communicator.md) first.
It holds the rules, the addresses and the tools. This skill does not repeat it.

The command line of the hub is `bash "$HOME/.local/share/wise/bin/wise-engine" comm <command>`
(the installed launcher; `CLAUDE_PLUGIN_ROOT` is not set in the host shell).
It is named `comm` below.

If `comm` answers `unknown command`, the installed launcher is older than
this plugin. Tell the user to run `/wise:wise-init`, and stop.

## Step 1 - read the argument

| Argument | Action |
|---|---|
| empty | Run `comm settings`. If messaging is off, go to Step 2. If it is on, run `comm status` and show the result. |
| `on` | Go to Step 2. |
| `off` | Run `comm off`. Tell the user that stored messages stay on disk. |
| `status`, `health`, `log` | Run that `comm` command and show the result. |
| `set <key> <value>` | Go to Step 3. |
| other text | It is a request to send or to ask. Go to Step 4. |

## Step 2 - turn messaging on

Messaging changes each session on this machine: each session then gets
messages from other sessions in its context. Only the user decides this.

1. If the user typed `on`, that is the decision. Otherwise ask one question
   with the active client's question tool: "Turn Wise messaging on for this
   machine?" with the options "Turn on" and "Keep off".
2. If the answer is "Keep off", stop here. Do not run `comm on` and do not
   change a setting.
3. Run `comm on` only after the `on` argument or the "Turn on" answer.
4. Tell the user these facts in four short lines:
   - Sessions that are open now join at their next prompt. A new session joins at its start.
   - Messages stay on this machine. The hub is a local process with a private socket.
   - Commands from a parent session to its child stay off until `/wise-communicator set commands true`.
   - `/wise-communicator off` stops it.

## Step 3 - change a setting

| Key | Default | Meaning |
|---|---|---|
| `push` | `true` | Hooks put new messages in the session's context. |
| `wake` | `false` | A message can start a new turn in an idle session. |
| `commands` | `false` | A parent session can send a command to its own child. |
| `global` | `true` | Sessions can use `global/...` channels across projects. |
| `show` | `true` | Each session shows the messages that it receives and sends as marked blocks in its chat. |

`wake` and `commands` let another session start work in a session with no
user prompt. Before you set one of them to `true`, state that in one
sentence and ask the user to confirm, unless the user typed the exact
`set` command. Then run `comm set <key> <value>`.

## Step 4 - send or ask

1. Load the `wise_comm_*` tools with `ToolSearch` if they are not loaded.
   If the session has no such tools, use the `comm` command line.
2. If a tool returns `PAUSED`, stop and offer Step 2.
3. Call `wise_comm_peers`. Match the user's words to one address. If two
   or more sessions match, ask the user which one.
4. Send with `wise_comm_publish`, or with `wise_comm_request` when the user
   wants an answer. Write the body in the user's words. Add the context
   that the receiver needs, because the receiver does not see this session.
5. Report the receipt in one line: the receiver, its presence and, for a
   request, the reply.

Do not send a `command` unless the user asked this session to direct its
own child session.
