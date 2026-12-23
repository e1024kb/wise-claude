"""`wise-engine comm`: the user's controls for Wise messaging, and a shell communicator."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

from ..client import ConnectError
from ..daemon import parse_daemon_args, path_opts_from
from ..rpc import RpcError, domain_code
from . import host_session_id
from .client import call_confirmed, connect_hub, ensure_hub, stop_hub
from .render import PEER_KEYS, frame
from .settings import DEFAULTS, hub_dir, read_settings, write_settings

COMM_USAGE = """wise-engine comm <command> [options]

  Controls (for the user):
    on | off                 turn Wise messaging on or off for this machine (default: off)
    set <key> <true|false>   push | wake | commands | global | show
    settings                 show the settings
    status                   sessions, presence, open messages, dead letters
    health                   hub and store state
    log [--follow]           the audit log: who sent what to whom, and what happened
    trace <message-id>       every state change of one message
    purge                    delete all stored message bodies

  Communicator (for a session without the MCP tools, or for a script):
    join [--name <n>] [--parent-token <t>]
    peers
    publish --to <address> --body <text> [--type info|context|command] [--key <k>]
    request --to <address> --body <text> [--wait <s>]
    request --id <message-id> [--wait <s>]      wait more for the reply to a request
    read [--wait <s>] [--id <message-id>] [--open]
    claim <message-id> | ack <message-id> [--failed] [--note <text>]
    reply <message-id> --body <text>
    subscribe <channel> [--mode member|observe|off]
    invite <name>

Options: --json   --session <id>   --harness <name>   --data-root <dir>   --socket <path>
"""
BOOL_KEYS = tuple(key for key, value in DEFAULTS.items() if isinstance(value, bool))


SESSION_SUBS = (
    "join",
    "peers",
    "publish",
    "request",
    "read",
    "claim",
    "ack",
    "reply",
    "subscribe",
    "invite",
)


def _positional(argv: list[str]) -> list[str]:
    values, skip = [], False
    for index, token in enumerate(argv[1:], start=1):
        if skip:
            skip = False
        elif token.startswith("--"):
            skip = (
                "=" not in token
                and index + 1 < len(argv)
                and not argv[index + 1].startswith("--")
                and token not in ("--json", "--follow", "--open", "--failed")
            )
        else:
            values.append(token)
    return values


def _show(io: Any, value: Any, as_json: bool, text: str | None = None) -> None:
    if as_json or text is None:
        io.out(json.dumps(value, indent=None if as_json else 2, default=str) + "\n")
    else:
        io.out(text if text.endswith("\n") else text + "\n")


def _status_text(result: dict[str, Any]) -> str:
    hub = result["hub"]
    lines = [
        f"hub pid {hub.get('hub_pid')} v{hub.get('hub_version')}  "
        f"sessions {len(result['endpoints'])}  deliveries {hub.get('deliveries')}"
    ]
    for entry in result["endpoints"]:
        parent = f"  parent {entry['parent']}" if entry.get("parent") else ""
        lines.append(
            f"  session/{entry['name']:<24} {entry['presence']:<12} open {entry['open']:<3} "
            f"{entry.get('harness', '')}  {entry.get('project', '')}{parent}"
        )
    for dead in result["dead_letters"]:
        lines.append(
            f"  {dead['state']}: {dead['message_id']} {dead['from']} -> {dead['to']} "
            f"({dead['reason']})"
        )
    return "\n".join(lines)


TOOL_CALL_RE = re.compile(r'wise_comm_([a-z_]+)\((?:message_id="([^"]*)")?([^)]*)\)')
TOOL_NAME_RE = re.compile(r"wise_comm_([a-z_]+)")


def _call_text(match: re.Match[str]) -> str:
    name, message_id, rest = match.group(1), match.group(2), match.group(3)
    if not message_id:
        return f"`comm {name}{' --open' if 'include_open' in rest else ''}`"
    if name in ("read", "request"):
        return f"`comm {name} --id {message_id}`"
    return f"`comm {name} {message_id}{' --body <text>' if name == 'reply' else ''}`"


def cli_words(value: Any) -> Any:
    """Name the `comm` command in each hint of a result, not the MCP tool.

    The hub writes its hints for a session with the tools. A command line caller has none.
    A value that another session wrote stays as it is: only the hub's own text changes.
    """
    if isinstance(value, dict):
        return {key: item if key in PEER_KEYS else cli_words(item) for key, item in value.items()}
    if isinstance(value, list):
        return [cli_words(item) for item in value]
    if isinstance(value, str) and "wise_comm_" in value:
        calls = TOOL_CALL_RE.sub(_call_text, value)
        return TOOL_NAME_RE.sub(lambda match: f"`comm {match.group(1)}`", calls)
    return value


def _log_line(row: dict[str, Any]) -> str:
    extra = {
        key: value
        for key, value in row.items()
        if key not in ("id", "at", "kind", "endpoint", "message_id") and value is not None
    }
    return (
        f"{row['at']:.3f} {row['kind']:<18} {row.get('endpoint') or '-':<20} "
        f"{row.get('message_id') or '-'} {json.dumps(extra, default=str) if extra else ''}"
    )


def frame_cli(value: Any) -> Any:
    return frame(cli_words(value))


async def comm_command(argv: list[str], io: Any) -> int:
    args = parse_daemon_args(argv)
    flags, sub = args["flags"], args["sub"]
    for switch in ("json", "follow", "open", "failed"):
        # A switch takes no value. The word after it is a positional, for example the id.
        if isinstance(flags.get(switch), str):
            flags[switch] = True
    positional = _positional(argv)
    env = io.env if getattr(io, "env", None) is not None else os.environ
    paths = path_opts_from(args, env)
    scope: dict[str, Any] = {"env": env, "data_root": paths.get("data_root")}
    as_json = flags.get("json") is True

    def text(flag: str) -> str | None:
        value = flags.get(flag)
        return value if isinstance(value, str) else None

    if sub in ("help", "--help", "-h"):
        io.out(COMM_USAGE)
        return 0
    try:
        if sub in ("on", "off"):
            settings = write_settings({"enabled": sub == "on"}, **scope)
            if sub == "on":
                # Start the hub now, so the next hook of each open session finds it.
                (hub_dir(**scope) / "hook-skip").unlink(missing_ok=True)
                (await ensure_hub(**paths)).close()
            if sub == "off":
                # The store keeps its messages. The hub leaves so that no process stays behind.
                stopped = await stop_hub(**paths)
                if not stopped["stopped"]:
                    io.err(
                        "Wise messaging is off, but the hub process did not stop"
                        f" ({stopped.get('reason', 'it still answers')}). Run `comm off` again.\n"
                    )
                    return 1
            _show(io, settings, as_json, f"Wise messaging is {sub}.")
            return 0
        if sub == "set":
            if len(positional) != 2 or positional[0] not in BOOL_KEYS[1:]:
                io.err(f"usage: wise-engine comm set <{'|'.join(BOOL_KEYS[1:])}> <true|false>\n")
                return 64
            if positional[1] not in ("true", "false", "on", "off"):
                io.err("the value must be true or false\n")
                return 64
            settings = write_settings({positional[0]: positional[1] in ("true", "on")}, **scope)
            _show(io, settings, as_json, f"{positional[0]} = {settings[positional[0]]}")
            return 0
        if sub == "settings":
            _show(io, read_settings(**scope), as_json)
            return 0
        if not read_settings(**scope)["enabled"]:
            io.err("Wise messaging is off. Turn it on with `wise-engine comm on`.\n")
            return 1
        if sub in SESSION_SUBS and (
            env.get("WISE_STEP_TOKEN") or str(env.get("WISE_COMM", "")).lower() == "off"
        ):
            io.err(
                "This session does not use Wise messaging "
                "(WISE_COMM=off, or a child of the workflow engine).\n"
            )
            return 1
        base: dict[str, Any] = {"client_kind": "cli", "cwd": os.getcwd()}
        # The launcher fills WISE_HOST with the default host when no harness named itself.
        named = None if env.get("WISE_HOST_DEFAULTED") else env.get("WISE_HOST")
        base["harness"] = text("harness") or named or "shell"
        if str(env.get("WISE_HUB_TEST_ANCHOR", "")).isdigit():
            base["test_anchor"] = int(env["WISE_HUB_TEST_ANCHOR"])
        session = text("session") or host_session_id(env)
        if session:
            base["session_id"] = session
        if sub in ("status", "health", "log", "trace", "purge"):
            try:
                client = await connect_hub(**paths)
            except ConnectError:
                io.err("The hub does not run. It starts with the first session that uses it.\n")
                return 1
        else:
            client = await ensure_hub(**paths)
        try:
            if sub == "status":
                result = await client.call("overview", base)
                _show(io, result, as_json, _status_text(result))
            elif sub == "health":
                _show(io, frame_cli(await client.call("health", base)), as_json)
            elif sub == "trace":
                _show(
                    io,
                    frame_cli(await client.call("trace", {**base, "message_id": positional[0]})),
                    as_json,
                )
            elif sub == "purge":
                _show(io, await client.call("purge", base), as_json)
            elif sub == "log":
                after = 0
                while True:
                    rows = (await client.call("log", {**base, "after": after, "limit": 200}))[
                        "rows"
                    ]
                    for row in rows:
                        after = row["id"]
                        io.out((json.dumps(row, default=str) if as_json else _log_line(row)) + "\n")
                    if flags.get("follow") is not True and len(rows) < 200:
                        break
                    if not rows:
                        await asyncio.sleep(1)
            elif sub == "join":
                params = {**base, "name": text("name"), "parent_token": text("parent-token")}
                _show(io, frame_cli(await client.call("join", params)), as_json)
            elif sub == "peers":
                _show(io, frame_cli(await client.call("peers", base)), as_json)
            elif sub == "request" and text("id"):
                wait = float(text("wait") or 30)
                params = {**base, "message_id": text("id"), "wait_s": wait}
                _show(
                    io,
                    frame_cli(
                        await call_confirmed(
                            client, "await_reply", params, timeout_ms=wait * 1000 + 15_000
                        )
                    ),
                    as_json,
                )
            elif sub in ("publish", "request"):
                params = {
                    **base,
                    "to": text("to"),
                    "body": text("body") or "",
                    "type": text("type"),
                    "idempotency_key": text("key"),
                }
                wait = float(text("wait") or 30)
                if sub == "request":
                    params["wait_s"] = wait
                _show(
                    io,
                    frame_cli(
                        await call_confirmed(client, sub, params, timeout_ms=wait * 1000 + 15_000)
                        if sub == "request"
                        else await client.call(sub, params, timeout_ms=15_000)
                    ),
                    as_json,
                )
            elif sub == "read":
                wait = float(text("wait") or 0)
                params = {
                    **base,
                    "wait_s": wait,
                    "message_id": text("id"),
                    "include_open": flags.get("open") is True,
                }
                _show(
                    io,
                    frame_cli(
                        await call_confirmed(
                            client, "read", params, timeout_ms=wait * 1000 + 15_000
                        )
                    ),
                    as_json,
                )
            elif sub == "claim":
                _show(
                    io,
                    frame_cli(await client.call("claim", {**base, "message_id": positional[0]})),
                    as_json,
                )
            elif sub == "ack":
                params = {
                    **base,
                    "message_id": positional[0],
                    "status": "failed" if flags.get("failed") is True else "ok",
                    "note": text("note"),
                }
                _show(io, frame_cli(await client.call("ack", params)), as_json)
            elif sub == "reply":
                params = {**base, "message_id": positional[0], "body": text("body") or ""}
                _show(io, frame_cli(await client.call("reply", params)), as_json)
            elif sub == "subscribe":
                mode = text("mode") or "member"
                method = "unsubscribe" if mode == "off" else "subscribe"
                params = {**base, "channel": positional[0]}
                if mode != "off":
                    params["mode"] = mode
                _show(io, frame_cli(await client.call(method, params)), as_json)
            elif sub == "invite":
                _show(
                    io,
                    frame_cli(await client.call("spawn_token", {**base, "name": positional[0]})),
                    as_json,
                )
            else:
                io.err(f"wise-engine comm: unknown command '{sub}'\n\n{COMM_USAGE}")
                return 64
            return 0
        finally:
            client.close()
    except IndexError:
        io.err(f"wise-engine comm {sub}: an argument is missing\n\n{COMM_USAGE}")
        return 64
    except RpcError as error:
        io.err(f"wise-engine comm: {domain_code(error) or error.code}: {cli_words(str(error))}\n")
        return 1
    except Exception as error:
        io.err(f"wise-engine comm: {error}\n")
        return 70
