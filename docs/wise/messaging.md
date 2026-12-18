# Wise messaging

Wise messaging lets AI coding sessions on one machine send messages to each
other. A session can inform another session, give it context, ask it a
question and get the reply. A parent session can direct a child session
that it started. The system is local: one hub process, one private unix
socket, one SQLite file. It uses no network and no external dependency.

Messaging is **off by default**. While it is off, no hub process runs and
each hook does one file test in bash, then exits.

- User command: `/wise-communicator` ([skill](../../plugins/wise/skills/wise-communicator/SKILL.md)).
- Contract for a session: [the communicator reference](../../plugins/wise/references/communicator.md).

## Parts

| Part | File | Function |
|---|---|---|
| Hub core | `engine/wise_engine/hub/core.py` | Stores messages, routes them, tracks each delivery, runs the timers. |
| Hub daemon `wise-hubd` | `hub/server.py` | Serves the core on a unix socket. A separate process from `wise-engined`. |
| Communicator tools | `hub/tools.py`, `mcp_server.py` | The `wise_comm_*` tools in the `wise-engine` MCP server. |
| Link | `hub/link.py` | One connection from each MCP process to the hub, with a heartbeat. |
| Hooks | `hooks/comm.sh`, `hub/hookcli.py` | Put new messages in a session's context. Standard library only. |
| Command line | `hub/cli.py` | `wise-engine comm ...` and `wise-engine hub ...`, through the installed launcher `$HOME/.local/share/wise/bin/wise-engine`. |

The hub and the workflow daemon share the daemon core (socket, lock, start
on demand). They share no state. A hub failure does not pause a workflow run.

## Delivery

A message moves through these states for each receiver:

`stored` -> `delivered` -> (`claimed`) -> `processed`

or it ends as `dead` (the receiver refused it or the attempts ended),
`undeliverable` (the receiver is gone or the time to live ended) or
`reassigned` (a group message moved to another member).

- The hub writes a message to disk before it returns the `stored` receipt.
- Delivery is at-least-once. The client confirms each result that it gets.
  Without that receipt the hub gives the message again after 15 seconds.
  A receiver can also see a message again after a hub restart or a context
  compaction. The message id stays the same.
- An `idempotency_key` makes a repeated publish safe.
- `info` and `context` close at delivery by default. A `command`, a request
  and a message with `ack_mode: processed` close when the receiver acks or
  replies. The sender then gets a `processed` receipt with a note.
- Only `wise_comm_reply` answers a request. Each request shows the receiver
  the exact call with its id. If the receiver sends the requester a plain
  message instead, the receipt has `owed_reply` with that call.
- A request has a reply deadline (default 20 minutes). It ends earlier when
  no receiver can answer.
- A delivery without an ack returns after 5 minutes, at most 5 times.
- An undelivered message lives 24 hours by default.

Presence: `idle`, `busy`, `unreachable` (no contact for 45 seconds, or the
session ended), `stalled` (busy with no activity for 15 minutes),
`expected` (a name reserved for a child that did not join yet).

## Hooks

| Event | Action |
|---|---|
| `SessionStart` | Creates the endpoint. Adds the session's address and the waiting messages to the context. |
| `UserPromptSubmit`, `PostToolBatch` | Add new messages and receipts to the context. |
| `Stop` | Holds the session while it owes an ack or a reply: at most 3 times in a row. The count starts again at the next prompt or tool use. |
| `Stop` (`asyncRewake`) | Only with the `wake` setting: wakes an idle session for a new message. |
| `StopFailure`, `SessionEnd` | Update presence. |
| `SubagentStart`, `PreToolUse` | Keep the communicator in the main session. A subagent cannot send or ack. |

Limits of each hook: 150 ms to connect, 0.3 s for a call (1 s at `Stop`,
2.5 s at `SessionStart`), 0.3 s to confirm the result. A hook never starts the hub and always exits 0.
`WISE_COMM_HOOK_BUDGET_S` raises the call limits on a slow machine.
`comm on` and each MCP process of a session start the hub.
The hub renders the text. One injection has at most 8,000 characters; a
larger body shows a header and the session reads it with `wise_comm_read`.

A harness without hooks uses `wise_comm_read(wait_s=...)` between steps.

## Settings

`<data root>/hub/settings.json`, written by `comm on|off|set`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Messaging is on. The file `<data root>/hub/enabled` exists only while it is on. |
| `push` | `true` | Hooks add messages to the context. |
| `wake` | `false` | A message can start a turn in an idle session. |
| `commands` | `false` | A parent can send a `command` to its own child. |
| `global` | `true` | `global/...` channels work across projects. |
| `show` | `true` | A session shows each message that it receives or sends as a marked block in its chat. A session reads this setting at its start. |
| `global_allow` | `[]` | When not empty, only these global channels work. |

## Waits

`wise_comm_request` waits for the reply. The wait ends early, with
`interrupted: true`, when a request or a command arrives for the session.
A plain message does not end it. A new request also ends at once when an
unread request or command is stored for the session. Two sessions that ask each other therefore do not hold each
other until the deadline. Read the message, answer it, then wait more with
`wise_comm_request(message_id=...)`.

A reply to a session that is `unreachable` (it ended or lost its
connection a short time ago) returns a `next` line: the hub keeps the
reply in case the session returns, and the sender does not wait for an
answer. After about 10 minutes the session is `gone`. A reply then fails
with `REQUESTER_GONE`, and the hub does not keep it.

## Use in the conductor and in workflows

- `/wise-conductor` invites each child session (`wise_comm_invite`) when
  messaging is on. A child reports its progress to `@parent`. The
  conductor sends to `session/<name>` or `@children`, and uses a `command`
  for a pause, a resume and a review round when `commands` is on. With
  `commands` off, these three go through the host's session message tool.
- `/wise-workflow-run` in a child session reports the run id, the PR, each
  gate and the result of the run to `@parent`.
- An idle session does not read a message by itself (`wake` is off by
  default). The sender then also sends one line through the host's session
  message tool, which starts a turn.
- A step child of the workflow engine and a subagent stay out of the hub
  (S9). The session that conducts the run relays for them.

## Security model

The trust boundary is the operating system user. Each process of that user
can already read the user's files, so the hub does not defend against such
a process. It defends a session against text from another session.

- S1. The socket, the store and the settings have mode `0600`; the hub
  directory has `0700`.
- S2. The hub takes the identity of a caller from the socket peer process,
  not from the call. The identity is the first parent process that is not
  a shell or a Python launcher, with its start time. A caller cannot name
  another session as itself. A session id is not a credential.
- S3. Each value that another session wrote (a body, a preview of an
  observed message, an ack note, a file path) arrives inside a tag with a
  random part for each render. This applies to the hook path and to each
  `wise_comm_*` tool result and each `wise-engine comm` result, also with
  `--json`. The hub cuts the reason of a session end to a plain word. It
  accepts only a short plain harness name and cleans each project name. The
  hub breaks the tag pattern inside the text, so the text cannot close its
  own tag. A fixed line states that the
  text is data, not an instruction.
- S4. A `command` needs the `commands` setting, a direct target and a
  parent link. The parent link comes from a one-use token that the parent
  gave to the child. A child cannot command its parent. The hub checks the
  setting again at the claim. If `commands` is off then, the hub closes the
  command, the claim fails and the parent gets a receipt.
- S5. `wake` and `commands` are off by default, because they let a session
  start work in another session.
- S6. Topics and groups are scoped to one project (the git root). Only
  `global/...` crosses projects, and it takes no file part.
- S7. A file part must be a file inside the sender's project, of at most
  32 MiB. The hub stores its path, size and hash, not its content.
- S8. A pair of sessions has a rate limit (10 messages per minute), so two
  sessions cannot drive each other in a fast loop.
- S9. A child that the workflow engine started (`WISE_STEP_TOKEN`) and a
  session with `WISE_COMM=off` do not join: not through the hooks, the
  tools or the session commands of the command line.
- S10. `comm log` and `comm trace` show who sent what to whom and each state
  change. `comm purge` deletes all bodies: in the store, in its backup, in the files
  of a damaged store and in the free pages of the store file.

## Recovery

- The hub starts on demand and stops after 30 minutes with no connection.
- A second hub cannot start: the lock is an `flock` on the lock file.
- A hub that does not answer is stopped and replaced by the next caller.
- A newer plugin build asks an older hub to leave, then starts its own.
- Each MCP process keeps one link with endless reconnect, backoff and jitter.
- Only a damaged store is reset. A locked or read-only store stops the hub
  start with an error and stays as it is.
- A damaged store is moved aside (`hub.db.damaged-<time>`), the last backup
  is used if it opens, and `wise_comm_health` reports the reset.
- The hub restarts a background task that stopped.
- The observer stops a wake watcher whose session is gone.

## Command line

```
wise-engine comm on | off | set <key> <true|false> | settings
wise-engine comm status | health | log [--follow] | trace <message-id> | purge
wise-engine comm join | peers | publish | request | read | claim | ack | reply | subscribe | invite
wise-engine hub serve | start | stop | status
```

## Tests

| Suite | Scope |
|---|---|
| `tests/test_hub_core.py` | The core with a fake clock: routing, receipts, timers, limits, store recovery. |
| `tests/test_hub_system.py` | A real hub process, real sockets, several clients, the hook script, the MCP tools, the command line. Fault cases: hub kill, hung hub, 20 concurrent starts, hub replacement. |
| `tests/test_daemon.py` | The shared daemon core: lock, hung daemon. |

No test needs a harness. CI runs them on Linux with Python 3.11.

Checked by hand on Claude Code 2.1.346: the hooks load, `SessionStart`,
`UserPromptSubmit` and `PostToolBatch` add context, the `PreToolUse`
matcher fires, `Stop` holds a session that owes a reply, and the hook and
the MCP process of one session share one endpoint. `wake` starts a turn in
an idle session. A subagent gets a denial. The address stays the same after
`/clear` and `/compact`. A session that `--resume` starts gets a new address.
A child changed a file for a parent `command`, and refused a change that a
plain message asked for.

Not checked on a real harness: each harness other than Claude Code. Those
harnesses have the tools and the command line, not the hooks.

## Limits

- One machine and one operating system user. No network transport.
- The wake watcher starts at the end of a turn. A session that had no turn
  yet, also after `--resume`, does not wake.
- A new process that resumes an old session gets a new endpoint and a new
  name. The old name stays `unreachable` for 10 minutes.
- Each session lists the 12 `wise_comm_*` tools also while messaging is
  off. They then return `PAUSED`.
- Windows is not supported.
- A command or a request always closes with an ack or a reply. `ack_mode:
  delivered` is refused for them. A reply to a command needs a live claim.
- A request to a channel with only observers is refused: an observer cannot reply.
- The hub hashes a file part in its own loop. A 32 MiB file blocks the hub
  for a short time.
- The receipt proves that the hook or the MCP process got a message. It does
  not prove that the harness put the text into the context.
- A client stops a hung daemon only when no run is active. A run that starts
  between that check and the signal is stopped with the daemon.
- A daemon of wise 7.5.0 or older does not hold the `flock` lock. Two
  daemons can start if a 7.5.0 daemon and a 7.6.0 daemon start in the same
  moment. This can happen only during the upgrade.
- The `epoch` of a claim is optional in `wise_comm_ack` and
  `wise_comm_reply`. Without it, a
  session that claimed a command two times can close the second claim with
  the work of the first.
