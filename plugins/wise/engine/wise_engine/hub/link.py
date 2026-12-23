"""The link of one MCP process to the hub: one connection, endless reconnect, heartbeat."""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from ..client import Client, ConnectError
from ..protocol import RPC_CLIENT_DISCONNECTED
from ..rpc import RpcError, domain_code
from . import SESSION_ID_NEEDED, host_session_id
from .client import call_confirmed, ensure_hub
from .settings import enabled_marker

HEARTBEAT_S = 10.0
BACKOFF_MIN_S = 0.1
BACKOFF_MAX_S = 5.0
CALL_HEADROOM_MS = 15_000


class HubLink:
    def __init__(
        self,
        options: Mapping[str, Any] | None = None,
        *,
        connector: Callable[..., Awaitable[Client]] | None = None,
        heartbeat_s: float = HEARTBEAT_S,
    ) -> None:
        self.options = dict(options or {})
        self._connect = connector or ensure_hub
        self._heartbeat_s = heartbeat_s
        self._client: Client | None = None
        self._opening: asyncio.Task[Client] | None = None
        self._beat: asyncio.Task[None] | None = None
        self._closed = False
        self.failures = 0
        self.last_error: str | None = None
        self.resyncs = 0
        env = self.options.get("env", os.environ)
        self.base = {
            "client_kind": "mcp",
            "cwd": os.getcwd(),
            "harness": env.get("WISE_HOST") or "unknown",
        }
        session = host_session_id(env)
        if session:
            self.base["session_id"] = session

    def enabled(self) -> bool:
        """Messaging is on, and this process is not a child that the workflow engine started."""
        env = self.options.get("env", os.environ)
        if env.get("WISE_STEP_TOKEN") or env.get("WISE_COMM", "").lower() == "off":
            return False
        return enabled_marker(self.options.get("env"), self.options.get("data_root")).exists()

    async def _open(self) -> Client:
        if self._closed:
            raise RpcError(RPC_CLIENT_DISCONNECTED, "connection closed")
        if self._opening is None:

            async def opening() -> Client:
                try:
                    client = await self._connect(**{**self.options, "client": "wise-comm mcp"})
                    client.on_notification(self._notified)
                    self._client = client
                    return client
                finally:
                    self._opening = None

            self._opening = asyncio.create_task(opening())
            self._opening.add_done_callback(
                lambda task: task.exception() if not task.cancelled() else None
            )
        return await asyncio.shield(self._opening)

    def _notified(self, message: dict[str, Any]) -> None:
        if message.get("method") == "resync":
            # The hub leaves for a newer build. Drop the connection; the next call opens a new one.
            self.resyncs += 1
            self._drop()

    def _drop(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()

    async def call(
        self, method: str, params: dict[str, Any] | None = None, *, timeout_ms: float | None = None
    ) -> Any:
        payload = {**self.base, **(params or {})}
        if method in ("publish", "request", "reply") and not payload.get("idempotency_key"):
            # The retry below sends the call again. The key makes the hub store one message.
            payload["idempotency_key"] = f"link-{uuid.uuid4()}"
        for attempt in (1, 2):
            client = self._client if self._client is not None else await self._open()
            if client.rpc.is_closed:
                self._drop()
                client = await self._open()
            try:
                if method in ("read", "request", "await_reply"):
                    result = await call_confirmed(client, method, payload, timeout_ms=timeout_ms)
                else:
                    result = await client.call(method, payload, timeout_ms=timeout_ms)
                self.failures = 0
                if method == "join" and payload.get("session_id"):
                    # A new connection must name the same session again.
                    self.base["session_id"] = payload["session_id"]
                return result
            except RpcError as error:
                if error.code != RPC_CLIENT_DISCONNECTED or attempt == 2:
                    raise
                self._drop()
        raise RpcError(RPC_CLIENT_DISCONNECTED, "connection closed")

    def start(self) -> None:
        if self._beat is None:
            self._beat = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self) -> None:
        """Keep the lease of this session. Never stop: retry with backoff and jitter."""
        delay = BACKOFF_MIN_S
        while not self._closed:
            if not self.enabled():
                await asyncio.sleep(self._heartbeat_s)
                continue
            try:
                await self.call("heartbeat", timeout_ms=5000)
                delay = BACKOFF_MIN_S
                self.last_error = None
                await asyncio.sleep(self._heartbeat_s)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if domain_code(error) == SESSION_ID_NEEDED:
                    # The hub is healthy. Only a join with the session id can end this state.
                    self.last_error = f"{SESSION_ID_NEEDED}: {error}"
                    await asyncio.sleep(self._heartbeat_s)
                    continue
                self.failures += 1
                self.last_error = (
                    f"{domain_code(error) or type(error).__name__}: {error}"
                    if isinstance(error, (RpcError, ConnectError))
                    else repr(error)
                )
                self._drop()
                await asyncio.sleep(delay * random.uniform(0.5, 1.5))
                delay = min(delay * 2, BACKOFF_MAX_S)

    async def close(self) -> None:
        self._closed = True
        tasks = [task for task in (self._beat, self._opening) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        client = self._client
        self._drop()
        if client is not None:
            await client.rpc.task
