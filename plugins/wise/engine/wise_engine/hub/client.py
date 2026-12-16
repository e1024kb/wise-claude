"""Connect to the hub daemon, start it when it is absent, replace an older one."""

from __future__ import annotations

import asyncio
from typing import Any

from ..client import (
    kill_daemon,
    Client,
    ConnectError,
    _paths,
    connect,
    daemon_process,
    ensure_daemon,
    raw_connect,
    socket_alive,
)
from ..protocol import RPC_CLIENT_TIMEOUT
from ..rpc import RpcClient, RpcError, domain_code, domain_error
from ..version import plugin_version
from . import HUB_NAME, PROTOCOL
from .server import version_tuple


def hub_options(**options: Any) -> dict[str, Any]:
    return {
        "client": "wise-comm",
        "version": plugin_version(),
        **options,
        "name": HUB_NAME,
        "hello_extra": {"protocol": PROTOCOL},
        "serve_args": ("hub", "serve"),
        "hung_guard": lambda: 0,
    }


async def _replace(options: dict[str, Any]) -> bool:
    """Ask an older hub to leave. Its messages stay in the store."""
    paths = _paths(options)
    timeout = options.get("connect_timeout_ms", 2000)
    try:
        reader, writer = await raw_connect(paths.socket_path, timeout)
    except ConnectError:
        return True
    rpc = RpcClient(reader, writer, timeout_ms=timeout)
    try:
        answer = await rpc.call("replace", {"protocol": PROTOCOL, "version": options["version"]})
    except RpcError:
        return False
    finally:
        rpc.close()
    if not answer.get("accepted"):
        return False
    deadline = asyncio.get_running_loop().time() + options.get("stop_timeout_ms", 5000) / 1000
    while asyncio.get_running_loop().time() < deadline:
        if not await socket_alive(paths.socket_path, timeout):
            return True
        await asyncio.sleep(0.05)
    return False


async def ensure_hub(**options: Any) -> Client:
    """Return a client of a hub that speaks this protocol. Start or replace the hub if needed."""
    options = hub_options(**options)
    try:
        client = await ensure_daemon(**options)
    except RpcError as error:
        if domain_code(error) != "HUB_PROTOCOL_MISMATCH":
            raise
        data = error.data if isinstance(error.data, dict) else {}
        newer = domain_error(
            "HUB_NEWER",
            "a hub of a newer Wise build runs; reconnect the wise-engine MCP server "
            "or start a new session to use it",
            data,
        )
        if PROTOCOL <= int(data.get("hub_protocol", 0)):
            raise newer from error
        await _replace(options)
        try:
            # Another caller can have put the right hub there. Ask the hub that listens now.
            return await ensure_daemon(**options)
        except RpcError as again:
            if domain_code(again) != "HUB_PROTOCOL_MISMATCH":
                raise
            raise newer from again
    if version_tuple(options["version"]) > version_tuple(client.hello["version"]):
        client.close()
        await _replace(options)
        client = await ensure_daemon(**options)
    return client


async def connect_hub(**options: Any) -> Client:
    return await connect(**hub_options(**options))


async def call_confirmed(
    client: Client, method: str, params: dict[str, Any], *, timeout_ms: float | None = None
) -> Any:
    """Call a method that hands out messages, then tell the hub that the result is here.

    When the result or the confirmation is lost, the hub gives the messages again.
    """
    result = await client.call(method, {**params, "receipt": True}, timeout_ms=timeout_ms)
    receipt = result.pop("receipt", None) if isinstance(result, dict) else None
    if receipt:
        try:
            await client.call("received", {**params, **receipt}, timeout_ms=5000)
        except (RpcError, OSError):
            pass
    return result


async def stop_hub(**options: Any) -> dict[str, Any]:
    options = hub_options(**options)
    paths = _paths(options)
    timeout = options.get("connect_timeout_ms", 2000)
    try:
        client = await connect(**options)
    except ConnectError as error:
        if error.code == "CONNECT_TIMEOUT":
            # A socket that does not accept in time is not a proof that no hub runs.
            return {"stopped": False, "was_running": True, "reason": str(error)}
        return {"stopped": True, "was_running": False}
    except RpcError as error:
        # A hub that hangs, or a hub of another protocol, cannot take the shutdown call.
        if error.code != RPC_CLIENT_TIMEOUT and domain_code(error) != "HUB_PROTOCOL_MISMATCH":
            raise
        info = await daemon_process(paths, timeout, error)
        if info is None:
            raise
        await kill_daemon(paths, info, "wise-hubd")
        return {"stopped": True, "was_running": True, "killed": True}
    try:
        await client.call("shutdown", {"when": "now", "force": True})
    finally:
        client.close()
    deadline = asyncio.get_running_loop().time() + options.get("stop_timeout_ms", 5000) / 1000
    while asyncio.get_running_loop().time() < deadline:
        if not await socket_alive(paths.socket_path, timeout):
            return {"stopped": True, "was_running": True}
        await asyncio.sleep(0.05)
    return {"stopped": False, "was_running": True}
