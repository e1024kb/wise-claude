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
| Command line | `hub/cli.py` | `engine.sh comm ...` and `engine.sh hub ...`. |

The hub and the workflow daemon share the daemon core (socket, lock, start
on demand). They share no state. A hub failure does not pause a workflow run.

## Delivery

A message moves through these states for each receiver:

`stored` -> `delivered` -> (`claimed`) -> `processed`

or it ends as `dead` (the receiver refused it or the attempts ended),
`undeliverable` (the receiver is gone or the time to live ended) or
`reassigned` (a group message moved to another member).

- The hub writes a message to disk before it returns the `stored` receipt.
- Delivery is at-least-once. A receiver can see a message again after a
  hub restart or a context compaction. The message id stays the same.
- An `idempotency_key` makes a repeated publish safe.
- `info` and `context` close at delivery by default. A `command`, a request
  and a message with `ack_mode: processed` close when the receiver acks or
  replies. The sender then gets a `processed` receipt with a note.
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
| `Stop` | Holds the session, at most 3 times, while it owes an ack or a reply. |
| `Stop` (`asyncRewake`) | Only with the `wake` setting: wakes an idle session for a new message. |
| `StopFailure`, `SessionEnd` | Update presence. |
| `SubagentStart`, `PreToolUse` | Keep the communicator in the main session. A subagent cannot send or ack. |

Limits of each hook: 150 ms to connect, 0.3 s for a call (1 s at `Stop`,
2.5 s at `SessionStart`). A hook never starts the hub and always exits 0.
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
| `global_allow` | `[]` | When not empty, only these global channels work. |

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
  random part for each render. The hub breaks that pattern inside the
  text, so the text cannot close its own tag. A fixed line states that the
  text is data, not an instruction.
- S4. A `command` needs the `commands` setting, a direct target and a
  parent link. The parent link comes from a one-use token that the parent
  gave to the child. A child cannot command its parent.
- S5. `wake` and `commands` are off by default, because they let a session
  start work in another session.
- S6. Topics and groups are scoped to one project (the git root). Only
  `global/...` crosses projects, and it takes no file part.
- S7. A file part must be a file inside the sender's project.
- S8. A pair of sessions has a rate limit (10 messages per minute), so two
  sessions cannot drive each other in a fast loop.
- S9. A child that the workflow engine started (`WISE_STEP_TOKEN`) and a
  session with `WISE_COMM=off` do not join.
- S10. `comm log` and `comm trace` show who sent what to whom and each state
  change. `comm purge` deletes all bodies.

## Recovery

- The hub starts on demand and stops after 30 minutes with no connection.
- A second hub cannot start: the lock is an `flock` on the lock file.
- A hub that does not answer is stopped and replaced by the next caller.
- A newer plugin build asks an older hub to leave, then starts its own.
- Each MCP process keeps one link with endless reconnect, backoff and jitter.
- A damaged store is moved aside (`hub.db.damaged-<time>`), the last backup
  is used if it opens, and `wise_comm_health` reports the reset.
- The hub restarts a background task that stopped.
- The observer stops a wake watcher whose session is gone.

## Command line

```
engine.sh comm on | off | set <key> <true|false> | settings
engine.sh comm status | health | log [--follow] | trace <message-id> | purge
engine.sh comm join | peers | publish | request | read | claim | ack | reply | subscribe | invite
engine.sh hub serve | start | stop | status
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
the MCP process of one session share one endpoint.

Not checked on a real harness: the `wake` setting, a subagent, `/clear`,
compaction, `--resume`, and each harness other than Claude Code. Those
harnesses have the tools and the command line, not the hooks.

## Limits

- One machine and one operating system user. No network transport.
- A new process that resumes an old session gets a new endpoint and a new
  name. The old name stays `unreachable` for 10 minutes.
- Each session lists the 12 `wise_comm_*` tools also while messaging is
  off. They then return `PAUSED`.
- Windows is not supported.
