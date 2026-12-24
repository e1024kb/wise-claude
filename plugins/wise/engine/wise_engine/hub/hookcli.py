"""The hook side of the communicator. Standard library only, blocking sockets.

A hook must be fast and must never fail a session. This module does not import
the engine, does not start the hub, and exits with no output on any error.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROTOCOL = 1
CONNECT_S = 0.15
BUDGET_S = {"SessionStart": 2.5, "Stop": 1.0, "Watch": 0.0}
DEFAULT_BUDGET_S = 0.3
RECEIPT_S = 0.3
SKIP_S = 30.0
WATCH_RETRIES = 120
WATCH_RETRY_S = 5.0
WAKE_LINE = "Wise messaging: this session has new messages. Call wise_comm_read."
SUBAGENT_LINE = (
    "[Wise messaging] The parent session owns the communicator. A subagent does not read, "
    "ack or send Wise messages."
)
SUBAGENT_DENIED = re.compile(
    r"wise_comm_(publish|request|reply|ack|claim|join|subscribe|unsubscribe|read|await_reply|"
    r"invite|spawn_token)$"
)


def data_root(env: dict[str, str]) -> Path:
    # A standard library copy of `paths.wise_data_root`: this file never imports the engine.
    named = (env.get("WISE_HOME") or "").strip()
    if named:
        return Path(named).expanduser().absolute()
    if env.get("XDG_DATA_HOME"):
        return Path(env["XDG_DATA_HOME"]) / "wise"
    home = Path(env.get("HOME") or str(Path.home()))
    default = home / ".wise"
    try:
        with (default / "root").open(encoding="utf-8") as handle:
            line = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        line = ""
    if line.startswith("/"):
        return Path(line)
    old = home / ".local/share/wise"
    return old if old.is_dir() and not (old / "moved-to").exists() else default


def socket_path(env: dict[str, str]) -> str:
    runtime = env.get("XDG_RUNTIME_DIR")
    if env.get("WISE_HUB_SOCKET"):
        return env["WISE_HUB_SOCKET"]
    return str(Path(runtime) / "wise/hubd.sock" if runtime else data_root(env) / "hubd.sock")


class HubLine:
    """A minimal JSON-RPC client for one or two calls."""

    def __init__(self, path: str, connect_s: float) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(connect_s)
        self.sock.connect(path)
        self.buffer = b""
        self.next_id = 0

    def call(self, method: str, params: dict[str, Any], deadline: float | None) -> Any:
        self.next_id += 1
        request = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        self.sock.settimeout(None if deadline is None else max(0.01, deadline - time.monotonic()))
        self.sock.sendall((json.dumps(request) + "\n").encode())
        while True:
            while b"\n" not in self.buffer:
                self.sock.settimeout(
                    None if deadline is None else max(0.01, deadline - time.monotonic())
                )
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise OSError("hub closed the connection")
                self.buffer += chunk
            line, self.buffer = self.buffer.split(b"\n", 1)
            message = json.loads(line)
            if message.get("id") != self.next_id:
                continue
            if message.get("error"):
                raise OSError(str(message["error"].get("message")))
            return message.get("result")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def hub_call(
    env: dict[str, str],
    method: str,
    params: dict[str, Any],
    budget_s: float | None,
    retry_s: float,
    deliver: Callable[[Any], None] | None = None,
) -> Any:
    """Call the hub. `deliver` gives the answer to the harness before the hub gets the receipt."""
    start = time.monotonic()
    deadline = None if budget_s is None else start + budget_s
    while True:
        try:
            line = HubLine(socket_path(env), CONNECT_S)
            break
        except OSError:
            if time.monotonic() - start >= retry_s:
                raise
            time.sleep(0.1)
    try:
        line.call(
            "hello", {"version": "hook", "client": "wise-comm hook", "protocol": PROTOCOL}, deadline
        )
        answer = line.call(method, params, deadline)
        if deliver is not None:
            deliver(answer)
            if isinstance(answer, dict) and answer.get("receipt"):
                try:
                    line.call(
                        "received", {**params, **answer["receipt"]}, time.monotonic() + RECEIPT_S
                    )
                except (OSError, ValueError):
                    pass  # The hub gives the messages again.
        return answer
    finally:
        line.close()


def emit(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()


def context(event: str, text: str, note: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": text}
    }
    if note:
        result["systemMessage"] = note
    return result


def deliver(event: str, answer: Any) -> None:
    if not isinstance(answer, dict):
        return
    if event == "Stop" and answer.get("block"):
        emit({"decision": "block", "reason": answer["block"]})
    elif event in ("SessionStart", "UserPromptSubmit", "PostToolBatch") and answer.get("context"):
        emit(context(event, answer["context"], answer.get("summary")))


def run(event: str, payload: dict[str, Any], env: dict[str, str]) -> int:
    root = data_root(env) / "hub"
    if not (root / "enabled").exists():
        return 0
    subagent = bool(payload.get("agent_id"))
    if event == "SubagentStart":
        emit(context(event, SUBAGENT_LINE))
        return 0
    if event == "PreToolUse":
        if subagent and SUBAGENT_DENIED.search(str(payload.get("tool_name", ""))):
            emit(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": SUBAGENT_LINE,
                    }
                }
            )
        return 0
    if subagent:
        return 0
    skip = root / "hook-skip"
    if event not in ("SessionStart", "Watch"):
        try:
            if time.time() - skip.stat().st_mtime < SKIP_S:
                return 0
        except OSError:
            pass
    params = {
        "event": event,
        "client_kind": "watch" if event == "Watch" else "hook",
        "session_id": payload.get("session_id"),
        "cwd": payload.get("cwd") or os.getcwd(),
        "source": payload.get("source"),
        "reason": payload.get("reason"),
        "permission_mode": payload.get("permission_mode"),
        "harness": env.get("WISE_HOST") or "claude",
    }
    if env.get("WISE_HUB_TEST_ANCHOR", "").isdigit():
        params["test_anchor"] = int(env["WISE_HUB_TEST_ANCHOR"])
    try:
        if event == "Watch":
            try:
                if json.loads((root / "settings.json").read_text()).get("wake") is not True:
                    return 0
            except (OSError, ValueError):
                return 0
            # The watcher stays while the hub is away: a hub restart must not end the wake path.
            lost = 0
            while lost < WATCH_RETRIES:
                try:
                    answer = hub_call(env, "watch", params, None, 2.0)
                except (OSError, ValueError):
                    lost += 1
                    time.sleep(WATCH_RETRY_S)
                    if not (root / "enabled").exists():
                        return 0
                    continue
                if answer and answer.get("wake"):
                    sys.stderr.write(WAKE_LINE + "\n")
                    return 2
                return 0
            return 0
        budget = BUDGET_S.get(event, DEFAULT_BUDGET_S)
        try:
            # A slow machine can raise every limit. No value makes a limit shorter.
            budget = max(budget, float(env.get("WISE_COMM_HOOK_BUDGET_S", "0")))
        except ValueError:
            pass
        hub_call(
            env,
            "hook",
            {**params, "receipt": True},
            budget,
            2.0 if event == "SessionStart" else 0.0,
            lambda answer: deliver(event, answer),
        )
    except (OSError, ValueError):
        if event not in ("SessionStart", "Watch"):
            try:
                skip.touch()
            except OSError:
                pass
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        return run(args[0] if args else "", payload, dict(os.environ))
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
