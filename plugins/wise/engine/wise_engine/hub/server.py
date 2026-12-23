"""The hub daemon `wise-hubd`: the hub core behind a unix socket.

It is a separate process from the workflow daemon. It shares the daemon core
(socket, flock, start on demand) and nothing else, so a hub error never pauses
a workflow run.
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import signal
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import procinfo
from ..daemon import (
    Daemon,
    DaemonError,
    DaemonPaths,
    DaemonRuntime,
    parse_daemon_args,
    path_opts_from,
    start_daemon,
)
from ..ledger import utc_now
from ..protocol import RPC_INVALID_PARAMS
from ..rpc import CallContext, Connection, RpcError, RpcHandlerMap, domain_error
from ..scheduler import UNDEFINED
from ..version import plugin_version
from . import HUB_NAME, PROTOCOL, SESSION_ID_NEEDED, host_id
from .core import HOOK_BUDGET, QUIET_S, Hub, HubError, Identity
from .render import render, session_intro, summary
from .settings import hub_dir, read_settings

WAIT_MAX_S = 45.0
WAKE_GAP_S = 60.0
TICK_S = 1.0
OBSERVER_S = 30.0
STOP_RESERVE = 1000
SESSION_ID_TEXT = (
    "More than one session runs in this process. Call wise_comm_join with the session_id of this "
    "session (in Claude Code: the shell variable CLAUDE_CODE_SESSION_ID)."
)
WRAPPER_RE = re.compile(
    r"(python[0-9.]*|Python|sh|bash|zsh|dash|fish|ksh|env|uv|uvx|timeout|nohup|sudo|login|"
    r"pytest|engine\.sh|wise-engine)$"
)
INIT_RE = re.compile(
    r"(launchd|systemd|init|tini|dumb-init|docker-init|s6-svscan|runit|catatonit)$"
)
# The program name of each harness. The hub reads it from the owner process of a connection.
HARNESS_PROGRAMS = {
    "claude": "claude",
    "codex": "codex",
    "grok": "grok",
    "agy": "antigravity",
    "antigravity": "antigravity",
}
MUTATING_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolBatch", "Stop")


def version_tuple(value: Any) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", str(value).split("+")[0].split("-")[0])
    return tuple(int(number) for number in numbers[:3])


def anchor_of(pid: int | None) -> tuple[int | None, str | None]:
    """Find the process that owns a connection: the first parent that is not a wrapper.

    A hook, the MCP process and a CLI call of one session all start below the
    same harness process. Shells and Python launchers between them do not count.
    Process 1 counts only when it is not an init program: in a container the
    harness can be process 1.
    """
    if pid is None:
        return None, None
    chain = procinfo.ancestors(pid)
    if chain and chain[-1].pid == 1 and INIT_RE.fullmatch(Path(chain[-1].comm).name):
        chain = chain[:-1]
    if not chain:
        return None, None
    for info in chain[1:]:
        if not WRAPPER_RE.fullmatch(Path(info.comm).name):
            return info.pid, info.start
    top = chain[-1]
    return top.pid, top.start


def harness_of(identity: Identity) -> str | None:
    """Name the harness from the program of the owner process, when the hub knows the program."""
    if identity.anchor_pid is None or identity.anchor_start in (None, "test"):
        return None
    info = procinfo.proc_info(identity.anchor_pid)
    if info is None or info.start != identity.anchor_start:
        return None
    return HARNESS_PROGRAMS.get(Path(info.comm).name.lower())


@dataclass
class Peer:
    identity: Identity
    pid: int | None
    client: str = ""
    endpoint: str | None = None
    session_id: str | None = None
    connection: Connection | None = None


class HubService:
    def __init__(
        self,
        runtime: DaemonRuntime,
        *,
        env: Mapping[str, str] | None = None,
        trust_hello_anchor: bool = False,
        clock: Any = None,
        tick_s: float = TICK_S,
    ) -> None:
        self.runtime = runtime
        self.env = env
        self.data_root = runtime.paths.data_root
        self._trust = trust_hello_anchor
        self._tick_s = tick_s
        self.peers: dict[int, Peer] = {}
        self._events: dict[str, set[asyncio.Event]] = {}
        self._watchers: dict[str, Peer] = {}
        self._last_wake: dict[str, float] = {}
        self._orphans: list[tuple[int, str, float]] = []
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._beats: dict[str, float] = {}
        self._stopping = False
        self.daemon: Daemon | None = None
        self.hub = Hub(
            str(hub_dir(data_root=self.data_root) / "hub.db"),
            clock=clock,
            settings=self.settings,
            process_alive=procinfo.same_process,
            on_change=self._changed,
            on_gone=self._gone,
            log=runtime.log,
        )

    # ----- plumbing --------------------------------------------------------

    def settings(self) -> dict[str, Any]:
        return read_settings(data_root=self.data_root)

    def _changed(self, endpoint: str) -> None:
        for event in self._events.get(endpoint, ()):
            event.set()

    def _gone(self, endpoint: str) -> None:
        self._last_wake.pop(endpoint, None)
        watcher = self._watchers.pop(endpoint, None)
        if watcher is not None:
            self._retire(watcher)
        self._changed(endpoint)
        for peer in self.peers.values():
            if peer.endpoint == endpoint:
                peer.endpoint = None

    def _retire(self, watcher: Peer) -> None:
        """Let a wake watcher go. The observer stops its process if it stays alive.

        The caller removed it from `_watchers` and calls `_changed`, so its `watch` call returns
        a result. A closed connection looks like a lost hub, and the hook then connects again.
        """
        info = procinfo.proc_info(watcher.pid) if watcher.pid else None
        if info is not None and watcher.pid != os.getpid():
            self._orphans.append((info.pid, info.start, self.hub.clock.now() + 5.0))

    def accept(self, connection: Connection, writer: asyncio.StreamWriter) -> None:
        pid = procinfo.peer_pid(writer.get_extra_info("socket"))
        anchor_pid, anchor_start = anchor_of(pid)
        self.peers[connection.context.connection_id] = Peer(
            Identity(anchor_pid, anchor_start, "cli"), pid, connection=connection
        )

    def disconnect(self, connection: Connection) -> None:
        peer = self.peers.pop(connection.context.connection_id, None)
        if peer is None:
            return
        for endpoint, watcher in list(self._watchers.items()):
            if watcher is peer:
                self._watchers.pop(endpoint, None)

    def hello_check(self, record: dict[str, Any]) -> dict[str, Any]:
        if record.get("protocol") != PROTOCOL:
            raise domain_error(
                "HUB_PROTOCOL_MISMATCH",
                f"hub protocol {PROTOCOL} does not match client protocol {record.get('protocol')}",
                {
                    "hub_protocol": PROTOCOL,
                    "hub_version": self.runtime.version,
                    "pid": self.runtime.pid,
                },
            )
        return {"protocol": PROTOCOL, "instance_id": self.hub.instance_id}

    def _peer(self, ctx: CallContext) -> Peer:
        return self.peers[ctx.connection_id]

    def _greet(self, params: dict[str, Any], ctx: CallContext) -> Peer:
        """Read the client kind, and in tests the anchor, from the first call of a connection."""
        peer = self._peer(ctx)
        kind = params.get("client_kind")
        if kind in ("mcp", "hook", "cli", "watch") and kind != peer.identity.kind:
            peer.identity = Identity(peer.identity.anchor_pid, peer.identity.anchor_start, kind)
        if self._trust and isinstance(params.get("test_anchor"), int):
            peer.identity = Identity(params["test_anchor"], "test", peer.identity.kind)
        if isinstance(params.get("session_id"), str) and params["session_id"]:
            peer.session_id = params["session_id"]
        return peer

    def _harness(self, peer: Peer, params: dict[str, Any], default: str) -> str:
        """Name the harness of a caller: its owner process first, then what the call says."""
        return harness_of(peer.identity) or str(params.get("harness") or default)

    def _endpoint(self, params: dict[str, Any], ctx: CallContext, create: bool = True) -> str:
        """Return the endpoint of the caller. A session that never joined gets one."""
        peer = self._greet(params, ctx)
        if peer.endpoint is None:
            peer.endpoint = self.hub.resolve(peer.identity, peer.session_id)
        if peer.endpoint is None:
            if not create:
                raise HubError("NOT_JOINED", "this session has no endpoint; call wise_comm_join")
            self._one_session(peer)
            peer.endpoint = self.hub.open_session(
                peer.identity,
                cwd=str(params.get("cwd") or os.getcwd()),
                harness=self._harness(peer, params, "unknown"),
                session_id=peer.session_id,
            )["endpoint_id"]
        try:
            self.hub.touch(peer.endpoint, activity=params.get("heartbeat") is not True)
        except HubError:
            peer.endpoint = None
            if not create:
                raise
            return self._endpoint(params, ctx, create)
        return peer.endpoint

    def _one_session(self, peer: Peer) -> None:
        """Refuse a caller that can be one of several sessions. A new endpoint would be a third."""
        if host_id(peer.session_id):
            # The id of the host tells the threads of one host process apart.
            return
        if self.hub.ambiguous(peer.identity) and not self.hub.resolve(
            peer.identity, peer.session_id
        ):
            raise HubError(SESSION_ID_NEEDED, SESSION_ID_TEXT)

    def _require_enabled(self) -> dict[str, Any]:
        settings = self.settings()
        if not settings["enabled"]:
            raise HubError(
                "PAUSED", "Wise messaging is off; the user turns it on with `wise-engine comm on`"
            )
        return settings

    async def _wait(self, endpoint: str, seconds: float, ctx: CallContext) -> None:
        # Each wait has its own event. One wait cannot clear the notice of another wait.
        event = asyncio.Event()
        self._events.setdefault(endpoint, set()).add(event)
        waits = [asyncio.create_task(event.wait()), asyncio.create_task(ctx.signal.wait())]
        try:
            await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Remove the event first: a disconnect can cancel this call in the `gather` below.
            waiting = self._events.get(endpoint)
            if waiting is not None:
                waiting.discard(event)
                if not waiting:
                    self._events.pop(endpoint, None)
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)

    # ----- handlers --------------------------------------------------------

    def handlers(self) -> RpcHandlerMap:
        def wrap(
            function: Callable[[dict[str, Any], CallContext], Any | Awaitable[Any]],
        ) -> Callable[[Any, CallContext], Awaitable[Any]]:
            async def handler(params: Any, ctx: CallContext) -> Any:
                record = {} if params is UNDEFINED or params is None else params
                if not isinstance(record, dict):
                    raise RpcError(RPC_INVALID_PARAMS, "params must be an object")
                try:
                    result = function(record, ctx)
                    if asyncio.iscoroutine(result):
                        result = await result
                    return result
                except HubError as error:
                    raise domain_error(error.code, str(error), error.data) from error
                except (TypeError, ValueError) as error:
                    raise RpcError(RPC_INVALID_PARAMS, str(error)) from error

            return handler

        return {
            name: wrap(function)
            for name, function in {
                "hook": self.hook,
                "join": self.join,
                "heartbeat": self.heartbeat,
                "peers": self.peers_call,
                "subscribe": self.subscribe,
                "unsubscribe": self.unsubscribe,
                "publish": self.publish,
                "request": self.request,
                "await_reply": self.await_reply,
                "read": self.read,
                "received": self.received,
                "claim": self.claim,
                "ack": self.ack,
                "reply": self.reply,
                "status": self.status,
                "health": self.health,
                "spawn_token": self.spawn_token,
                "watch": self.watch,
                "overview": self.overview,
                "trace": self.trace,
                "log": self.log,
                "purge": self.purge,
                "replace": self.replace,
            }.items()
        }

    def join(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        peer = self._greet(params, ctx)
        self._one_session(peer)
        result = self.hub.open_session(
            peer.identity,
            cwd=str(params.get("cwd") or os.getcwd()),
            harness=self._harness(peer, params, "unknown"),
            session_id=peer.session_id,
            name=params.get("name"),
            parent_token=params.get("parent_token"),
        )
        peer.endpoint = result["endpoint_id"]
        result.pop("endpoint_id", None)
        return result

    def heartbeat(self, params: dict[str, Any], ctx: CallContext) -> Any:
        if not self.settings()["enabled"]:
            return {"enabled": False}
        endpoint = self._endpoint({**params, "heartbeat": True}, ctx)
        return {"enabled": True, "name": self.hub.peers(endpoint)["self"]["name"]}

    def peers_call(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        result = self.hub.peers(self._endpoint(params, ctx))
        result["self"].pop("endpoint_id", None)
        return result

    def subscribe(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        return self.hub.subscribe(
            self._endpoint(params, ctx), params["channel"], params.get("mode", "member")
        )

    def unsubscribe(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.unsubscribe(self._endpoint(params, ctx), params["channel"])

    def _publish(self, endpoint: str, params: dict[str, Any], **forced: Any) -> dict[str, Any]:
        options = {
            key: params[key]
            for key in (
                "to",
                "type",
                "parts",
                "context_id",
                "in_reply_to",
                "expects_reply",
                "ack_mode",
                "ttl_s",
                "ack_wait_s",
                "request_deadline_s",
                "idempotency_key",
            )
            if params.get(key) is not None
        }
        options.update(forced)
        return self.hub.publish(endpoint, body=params.get("body", ""), **options)

    def publish(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        return self._publish(self._endpoint(params, ctx), params)

    async def request(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        endpoint = self._endpoint(params, ctx)
        self._wait_s(params)
        sent = self._publish(endpoint, params, expects_reply=True)
        return await self._reply_wait(endpoint, sent["message_id"], params, ctx, sent, owed=True)

    @staticmethod
    def _wait_s(params: dict[str, Any], default: float = 30) -> float:
        try:
            return min(max(0.0, float(params.get("wait_s", default))), WAIT_MAX_S)
        except (TypeError, ValueError):
            raise HubError("BAD_WAIT", "wait_s is a number of seconds") from None

    async def await_reply(self, params: dict[str, Any], ctx: CallContext) -> Any:
        endpoint = self._endpoint(params, ctx)
        sent = self.hub.status(endpoint, params["message_id"])
        return await self._reply_wait(endpoint, params["message_id"], params, ctx, sent)

    async def _reply_wait(
        self,
        endpoint: str,
        message_id: str,
        params: dict[str, Any],
        ctx: CallContext,
        sent: dict[str, Any],
        owed: bool = False,
    ) -> dict[str, Any]:
        wait_s = self._wait_s(params)
        deadline = asyncio.get_running_loop().time() + wait_s
        mark = self.hub.delivery_mark()
        while True:
            found = self.hub.reply_for(endpoint, message_id, params.get("receipt") is True)
            status = self.hub.status(endpoint, message_id)
            if found is not None:
                return {**status, "reply": found["messages"][0], **self._receipt(found)}
            left = deadline - asyncio.get_running_loop().time()
            closed = status.get("request") in ("timeout", "failed")
            if left <= 0 or ctx.signal.is_set() or closed:
                ended = (
                    "no receiver can reply; see the receivers"
                    if status.get("request") == "failed"
                    else "the reply deadline ended; do not wait. A late reply can still arrive "
                    "in your context."
                )
                return {
                    **status,
                    "reply": None,
                    "next": ended
                    if closed
                    else "the reply arrives in your context, or call wise_comm_request "
                    "with message_id to wait more",
                }
            if wait_s > 0 and self.hub.arrived_after(endpoint, mark, message_id, owed):
                # Two sessions that wait for each other must not hold each other to the deadline.
                return {
                    **status,
                    "reply": None,
                    "interrupted": True,
                    "next": "a request or a command arrived for you before the reply, and its "
                    "sender can wait for you. Read it with wise_comm_read and answer it. Then call "
                    "wise_comm_request with message_id to wait more.",
                }
            await self._wait(endpoint, left, ctx)

    @staticmethod
    def _receipt(fetched: dict[str, Any]) -> dict[str, Any]:
        return {"receipt": fetched["receipt"]} if "receipt" in fetched else {}

    def received(self, params: dict[str, Any], ctx: CallContext) -> Any:
        """The client has the messages of the last result. See `Hub.received`."""
        endpoint = self._endpoint(params, ctx, create=False)
        return self.hub.received(endpoint, params.get("deliveries"), params.get("events"))

    async def read(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        endpoint = self._endpoint(params, ctx)
        wait_s = self._wait_s(params, 0)
        deadline = asyncio.get_running_loop().time() + wait_s
        while True:
            result = self.hub.fetch(
                endpoint,
                limit=int(params.get("limit", 20)),
                include_open=params.get("include_open") is True,
                message_id=params.get("message_id"),
                receipt=params.get("receipt") is True,
            )
            left = deadline - asyncio.get_running_loop().time()
            if result["messages"] or result["events"] or left <= 0 or ctx.signal.is_set():
                return result
            await self._wait(endpoint, left, ctx)

    def claim(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.claim(self._endpoint(params, ctx), params["message_id"])

    def ack(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.ack(
            self._endpoint(params, ctx),
            params["message_id"],
            status=params.get("status", "ok"),
            note=params.get("note"),
            epoch=params.get("epoch"),
        )

    def reply(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        endpoint = self._endpoint(params, ctx)
        return self._publish(
            endpoint,
            {key: value for key, value in params.items() if key != "to"},
            in_reply_to=params["message_id"],
            epoch=params.get("epoch"),
        )

    def status(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.status(self._endpoint(params, ctx), params["message_id"])

    def spawn_token(self, params: dict[str, Any], ctx: CallContext) -> Any:
        self._require_enabled()
        return self.hub.spawn_token(self._endpoint(params, ctx), params["name"])

    def health(self, params: dict[str, Any], ctx: CallContext) -> Any:
        peer = self._greet(params, ctx)
        result = self.hub.health()
        result.update(
            hub_pid=self.runtime.pid,
            hub_version=self.runtime.version,
            protocol=PROTOCOL,
            socket=self.runtime.paths.socket_path,
            data_root=self.data_root,
            tasks={name: not task.done() for name, task in self._tasks.items()},
        )
        advice = []
        if not result["settings"]["enabled"]:
            advice.append("Messaging is off. The user turns it on with `wise-engine comm on`.")
        endpoint = peer.endpoint or self.hub.resolve(peer.identity, peer.session_id)
        if endpoint is None:
            advice.append(
                SESSION_ID_TEXT
                if self.hub.ambiguous(peer.identity)
                else "This session has no endpoint yet. Call wise_comm_join."
            )
        else:
            try:
                me = self.hub.peers(endpoint)["self"]
                me.pop("endpoint_id", None)
                me["wake_watcher"] = endpoint in self._watchers
                result["self"] = me
            except HubError:
                advice.append("The endpoint of this session is gone. Call wise_comm_join.")
        if "store_reset" in result:
            advice.append(
                "The store was reset. Messages from before the reset can be lost. "
                "Send again what still matters."
            )
        result["advice"] = advice or ["The communicator is healthy."]
        return result

    # ----- hooks -----------------------------------------------------------

    def hook(self, params: dict[str, Any], ctx: CallContext) -> Any:
        """One call for one hook event. The hub renders the text, so the hook stays small."""
        event = params.get("event")
        settings = self.settings()
        if not settings["enabled"]:
            return {}
        peer = self._greet({**params, "client_kind": "hook"}, ctx)
        cwd = str(params.get("cwd") or os.getcwd())
        receipt = params.get("receipt") is True
        if event == "SessionStart":
            source = params.get("source")
            opened = self.hub.open_session(
                peer.identity,
                cwd=cwd,
                harness=self._harness(peer, params, "claude"),
                session_id=peer.session_id,
                hooks=True,
                permission_mode=params.get("permission_mode"),
                fresh=source in ("startup", "fork"),
            )
            peer.endpoint = opened["endpoint_id"]
            self.hub.touch(peer.endpoint, busy=False)
            text = session_intro(opened, settings)
            if opened.get("notice"):
                text += f"\n[Wise messaging] {opened['notice']}. Send again what still matters."
            fetched = self.hub.fetch(
                peer.endpoint,
                budget=HOOK_BUDGET - len(text) - 1,
                include_open=source == "compact",
                receipt=receipt,
            )
            more = render(opened["name"], fetched)
            return {
                "context": text + ("\n" + more if more else ""),
                "name": opened["name"],
                **self._receipt(fetched),
            }
        endpoint = peer.endpoint or self.hub.resolve(peer.identity, peer.session_id)
        if endpoint is None:
            if event not in MUTATING_HOOK_EVENTS:
                return {}
            endpoint = self.hub.open_session(
                peer.identity,
                cwd=cwd,
                harness=self._harness(peer, params, "claude"),
                session_id=peer.session_id,
                hooks=True,
                permission_mode=params.get("permission_mode"),
            )["endpoint_id"]
        peer.endpoint = endpoint
        if event == "SessionEnd":
            return self.hub.close_session(endpoint, str(params.get("reason") or "other"))
        if event in ("Interrupt", "StopFailure"):
            self.hub.touch(endpoint, busy=False)
            self._changed(endpoint)
            return {"watch": settings["wake"]}
        name = self.hub.peers(endpoint)["self"]["name"]
        if event in ("UserPromptSubmit", "PostToolBatch"):
            self.hub.touch(endpoint, busy=True)
            if not settings["push"]:
                return {}
            fetched = self.hub.fetch(endpoint, budget=HOOK_BUDGET, receipt=receipt)
            return {
                "context": render(name, fetched),
                "summary": summary(fetched),
                **self._receipt(fetched),
            }
        if event == "Stop":
            self.hub.touch(endpoint)
            pending = self.hub.pending(endpoint)
            if settings["push"] and (pending["stored"] or pending["owed"]):
                if self.hub.count_block(endpoint):
                    fetched = self.hub.fetch(
                        endpoint, budget=HOOK_BUDGET - STOP_RESERVE, receipt=receipt
                    )
                    owed = self.hub.pending(endpoint)["owed"]
                    rendered = render(name, fetched)
                    lines = [rendered] if rendered else []
                    if owed:
                        lines.append(self._owed_text(owed, HOOK_BUDGET - len(rendered or "") - 1))
                    if lines:
                        return {
                            "block": "\n".join(lines),
                            "summary": summary(fetched),
                            **self._receipt(fetched),
                        }
            self.hub.touch(endpoint, busy=False)
            self._changed(endpoint)
            return {"watch": settings["wake"]}
        return {}

    @staticmethod
    def _owed_text(owed: list[dict[str, Any]], budget: int) -> str:
        """List what the session must finish before it stops, in at most `budget` characters."""
        head = "[Wise messaging] Before you stop, finish these messages:"
        tail = "If you cannot do one, call wise_comm_ack with status failed."
        more = "- and {} more: wise_comm_read(include_open=true) lists them"
        left = budget - len(head) - len(tail) - len(more) - 10
        lines: list[str] = []
        for item in owed:
            need = (
                "wise_comm_reply with this id (wise_comm_publish does not answer it)"
                if item["needs"] == "reply"
                else "wise_comm_ack (after wise_comm_claim for a command)"
            )
            line = f"- {item['message_id']} from {item['from']} needs {need}"
            left -= len(line) + 1
            if left < 0:
                lines.append(more.format(len(owed) - len(lines)))
                break
            lines.append(line)
        return "\n".join([head, *lines, tail])

    async def watch(self, params: dict[str, Any], ctx: CallContext) -> Any:
        """The wake watcher waits here until its idle session has a message."""
        peer = self._greet({**params, "client_kind": "watch"}, ctx)
        endpoint = self.hub.resolve(peer.identity, peer.session_id)
        if endpoint is None or not self.settings()["wake"]:
            return {"wake": False, "reason": "off"}
        peer.endpoint = endpoint
        older = self._watchers.get(endpoint)
        self._watchers[endpoint] = peer
        if older is not None and older is not peer:
            self._retire(older)
            self._changed(endpoint)
        try:
            while not ctx.signal.is_set():
                settings = self.settings()
                if not settings["wake"] or not settings["enabled"]:
                    return {"wake": False, "reason": "off"}
                if self._watchers.get(endpoint) is not peer:
                    return {"wake": False, "reason": "replaced"}
                try:
                    due = self.hub.wake_due(endpoint) and bool(self.hub.peers(endpoint))
                except HubError:
                    return {"wake": False, "reason": "gone"}
                now = self.hub.clock.now()
                gap = WAKE_GAP_S - (now - self._last_wake.get(endpoint, 0.0))
                if due and gap <= 0:
                    self._last_wake[endpoint] = now
                    return {"wake": True}
                await self._wait(endpoint, max(1.0, gap) if due else 300.0, ctx)
            return {"wake": False, "reason": "closed"}
        finally:
            if self._watchers.get(endpoint) is peer:
                self._watchers.pop(endpoint, None)

    # ----- user commands ---------------------------------------------------

    def overview(self, params: dict[str, Any], ctx: CallContext) -> Any:
        result = self.hub.overview()
        result["hub"].update(
            hub_pid=self.runtime.pid,
            hub_version=self.runtime.version,
            socket=self.runtime.paths.socket_path,
            connections=len(self.peers),
            wake_watchers=len(self._watchers),
        )
        return result

    def trace(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.trace(params["message_id"])

    def log(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return {
            "rows": self.hub.log_rows(int(params.get("after", 0)), int(params.get("limit", 100)))
        }

    def purge(self, params: dict[str, Any], ctx: CallContext) -> Any:
        return self.hub.purge()

    def replace(self, params: dict[str, Any], ctx: CallContext) -> Any:
        """A newer plugin build asks this hub to leave. An older build gets a refusal."""
        theirs = (int(params.get("protocol", 0)), version_tuple(params.get("version", "0")))
        ours = (PROTOCOL, version_tuple(self.runtime.version))
        if theirs <= ours:
            return {"accepted": False, "hub_version": self.runtime.version, "protocol": PROTOCOL}
        self.runtime.log(f"{HUB_NAME}: replaced by build {params.get('version')}")
        for peer in self.peers.values():
            if peer.connection is not None:
                peer.connection.notify("resync", {"reason": "hub replaced by a newer build"})
        if self.daemon is not None:
            daemon = self.daemon
            asyncio.get_running_loop().call_soon(
                lambda: asyncio.create_task(daemon.close("replaced"))
            )
        return {"accepted": True}

    # ----- background tasks ------------------------------------------------

    def start(self, daemon: Daemon) -> None:
        self.daemon = daemon
        for name, step, period in (
            ("timers", self.hub.tick, self._tick_s),
            ("observer", self._observe, OBSERVER_S),
        ):
            self._tasks[name] = asyncio.create_task(self._loop(name, step, period))
        self._tasks["supervisor"] = asyncio.create_task(self._supervise())

    async def _loop(self, name: str, step: Callable[[], None], period: float) -> None:
        while not self._stopping:
            self._beats[name] = asyncio.get_running_loop().time()
            step()
            await asyncio.sleep(period)

    async def _supervise(self) -> None:
        """Restart a background task that stopped. One task error must not stop the hub."""
        periods = {"timers": self._tick_s, "observer": OBSERVER_S}
        steps: dict[str, Callable[[], None]] = {"timers": self.hub.tick, "observer": self._observe}
        while not self._stopping:
            await asyncio.sleep(max(self._tick_s, 0.05) * 5)
            for name, period in periods.items():
                task = self._tasks.get(name)
                if task is None or not task.done() or self._stopping:
                    continue
                error = task.exception() if not task.cancelled() else None
                self.runtime.log(f"{HUB_NAME}: task {name} stopped ({error!r}); restarting it")
                await asyncio.sleep(random.uniform(0.05, 0.5))
                self._tasks[name] = asyncio.create_task(self._loop(name, steps[name], period))

    def _observe(self) -> None:
        """Stop a wake watcher whose session is gone and that did not exit by itself."""
        now = self.hub.clock.now()
        if now - self.hub.started_at < QUIET_S:
            return
        waiting = []
        current = {peer.pid for peer in self._watchers.values()}
        for pid, start, due in self._orphans:
            if pid in current:
                continue
            if now < due:
                waiting.append((pid, start, due))
            elif procinfo.same_process(pid, start) and self._is_watcher(pid):
                self.runtime.log(f"{HUB_NAME}: observer stops orphan wake watcher pid {pid}")
                procinfo.stop_process(pid, start, grace_s=0.5)
        self._orphans = waiting

    @staticmethod
    def _is_watcher(pid: int) -> bool:
        try:
            import subprocess

            command = subprocess.run(
                ["ps", "-ww", "-o", "command=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return "hookcli.py" in command and command.split()[-1:] == ["Watch"]

    async def stop(self) -> None:
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.hub.close()


async def start_hub(
    *,
    trust_hello_anchor: bool = False,
    clock: Any = None,
    tick_s: float = TICK_S,
    version: str | None = None,
    **options: Any,
) -> tuple[Daemon, HubService]:
    """Start the hub daemon in this process. The caller awaits `daemon.closed`."""
    service: HubService | None = None

    def factory(runtime: DaemonRuntime) -> RpcHandlerMap:
        nonlocal service
        service = HubService(
            runtime,
            env=options.get("env"),
            trust_hello_anchor=trust_hello_anchor,
            clock=clock,
            tick_s=tick_s,
        )
        return service.handlers()

    def accept(connection: Connection, writer: asyncio.StreamWriter) -> None:
        if service is not None:
            service.accept(connection, writer)

    def disconnect(connection: Connection) -> None:
        if service is not None:
            service.disconnect(connection)

    def hello_check(record: dict[str, Any]) -> dict[str, Any]:
        assert service is not None
        return service.hello_check(record)

    def recover(_paths: DaemonPaths, _log: Callable[[str], None]) -> None:
        return None

    daemon = await start_daemon(
        **options,
        name=HUB_NAME,
        version=version or plugin_version(),
        handlers=factory,
        base_handlers=lambda _runtime: {},
        recover=recover,
        active=lambda: 0,
        hello_check=hello_check,
        open_methods=frozenset(("hello", "replace")),
        on_accept=accept,
        on_disconnect=disconnect,
    )
    assert service is not None
    service.start(daemon)
    return daemon, service


HUB_USAGE = """wise-engine hub <serve|start|stop|status> [options]

  serve    run the message hub wise-hubd in the foreground
  start    start a detached hub if none answers; prints its status
  stop     stop the hub (messages stay in the store)
  status   socket alive, pid, version

Options: --data-root <dir> --socket <path> --lock <path> --log <path> --idle-ms <n> --json
"""


async def hub_command(argv: list[str], io: Any) -> int:
    import json

    from ..client import daemon_status
    from .client import ensure_hub, hub_options, stop_hub

    args = parse_daemon_args(argv)
    env = io.env if getattr(io, "env", None) is not None else os.environ
    options = hub_options(**path_opts_from(args, env))
    output_json = args["flags"].get("json") is True
    try:
        if args["sub"] == "serve":
            serve = {
                key: value
                for key, value in options.items()
                if key in ("env", "data_root", "socket_path", "lock_path", "log_path", "idle_ms")
            }
            try:
                daemon, service = await start_hub(
                    **serve, log=lambda line: io.out(f"{utc_now()} {line}\n")
                )
            except DaemonError as error:
                if error.code == "ALREADY_RUNNING":
                    io.err(f"{HUB_NAME}: {error}\n")
                    return 75
                raise
            loop = asyncio.get_running_loop()
            installed = []
            try:
                for sig in (signal.SIGTERM, signal.SIGINT):
                    loop.add_signal_handler(
                        sig, lambda: asyncio.create_task(daemon.close("signal"))
                    )
                    installed.append(sig)
                reason = await daemon.closed
                return 130 if reason == "signal" else 0
            finally:
                for sig in installed:
                    loop.remove_signal_handler(sig)
                await service.stop()
                await daemon.close()
        if args["sub"] == "start":
            client = await ensure_hub(**options)
            hello = client.hello
            client.close()
            value = {"alive": True, **hello, "socket": client.socket_path}
            io.out(
                json.dumps(value, separators=(",", ":")) + "\n"
                if output_json
                else f"hubd running: pid {hello['pid']}, v{hello['version']}, {client.socket_path}\n"
            )
            return 0
        if args["sub"] == "stop":
            result = await stop_hub(**options)
            text = "hubd not running\n"
            if result["was_running"]:
                text = "hubd stopped\n" if result["stopped"] else "hubd did not stop\n"
            io.out(json.dumps(result, separators=(",", ":")) + "\n" if output_json else text)
            return 0 if result["stopped"] else 1
        if args["sub"] == "status":
            status = await daemon_status(**options)
            text = f"hubd not running ({status['socketPath']})\n"
            if status["alive"]:
                text = f"hubd running: pid {status.get('pid')}, v{status.get('version')}, {status['socketPath']}\n"
            io.out(json.dumps(status, separators=(",", ":")) + "\n" if output_json else text)
            return 0 if status["alive"] else 1
        if args["sub"] in ("help", "--help", "-h"):
            io.out(HUB_USAGE)
            return 0
        io.err(f"wise-engine hub: unknown subcommand '{args['sub']}'\n\n{HUB_USAGE}")
        return 64
    except Exception as error:
        io.err(f"wise-engine hub: {error}\n")
        return 70
