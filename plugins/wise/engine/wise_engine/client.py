from __future__ import annotations

import asyncio
import errno
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import procinfo
from .daemon import DaemonPaths, count_active_runs, daemon_paths, read_lock, rotate_log
from .paths import ENGINE_ROOT
from .protocol import RPC_CLIENT_DISCONNECTED, RPC_CLIENT_TIMEOUT
from .rpc import RpcClient, RpcError, domain_code, domain_error
from .scheduler import UNDEFINED
from .version import source_build_id


class ConnectError(Exception):
    def __init__(self, code: str, message: str, cause_code: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.cause_code = cause_code


def _paths(options: dict[str, Any]) -> DaemonPaths:
    return daemon_paths(
        **{
            key: options[key]
            for key in ("env", "home", "data_root", "socket_path", "lock_path", "log_path", "name")
            if key in options
        }
    )


async def raw_connect(
    socket_path: str, timeout_ms: float
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    try:
        return await asyncio.wait_for(asyncio.open_unix_connection(socket_path), timeout_ms / 1000)
    except TimeoutError:
        raise ConnectError("CONNECT_TIMEOUT", f"connect to {socket_path} timed out") from None
    except OSError as error:
        raise ConnectError(
            "DAEMON_UNAVAILABLE", f"{socket_path}: {error}", errno.errorcode.get(error.errno or 0)
        ) from error


async def socket_alive(socket_path: str, timeout_ms: float) -> bool:
    try:
        _, writer = await raw_connect(socket_path, timeout_ms)
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


@dataclass
class Client:
    rpc: RpcClient
    hello: dict[str, Any]
    socket_path: str

    async def call(
        self, method: str, params: Any = UNDEFINED, *, timeout_ms: float | None = None
    ) -> Any:
        return await self.rpc.call(method, params, timeout_ms=timeout_ms)

    def close(self) -> None:
        self.rpc.close()

    def on_notification(self, listener: Any) -> Any:
        return self.rpc.on_notification(listener)


async def connect(**options: Any) -> Client:
    paths = _paths(options)
    timeout = options.get("connect_timeout_ms", 2000)
    reader, writer = await raw_connect(paths.socket_path, timeout)
    rpc = RpcClient(reader, writer, timeout_ms=options.get("timeout_ms", 30000))
    try:
        hello = await rpc.call(
            "hello",
            {
                **options.get("hello_extra", {}),
                "version": options["version"] if "version" in options else source_build_id(),
                "client": options.get("client", "wise-engine"),
            },
            timeout_ms=timeout,
        )
        return Client(rpc, hello, paths.socket_path)
    except BaseException as error:
        if isinstance(error, RpcError) and error.code == RPC_CLIENT_TIMEOUT:
            info = await _peer_process(reader, writer)
            error.process = (info.pid, info.start) if info is not None else None
        rpc.close()
        await asyncio.shield(rpc.task)
        raise


_SPAWNED: set[subprocess.Popen[bytes]] = set()


def spawn_daemon(**options: Any) -> dict[str, Any]:
    paths = _paths(options)
    Path(paths.data_root).mkdir(parents=True, exist_ok=True, mode=0o700)
    rotate_log(paths.log_path)
    fd = os.open(paths.log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    entry = options.get("entry")
    if entry is None:
        entry = [
            "-c",
            f"import sys,runpy;sys.path.insert(0,{str(ENGINE_ROOT)!r});runpy.run_module('wise_engine',run_name='__main__')",
            *options.get("serve_args", ("daemon", "serve")),
        ]
    args = [
        sys.executable,
        "-u",
        *entry,
        "--data-root",
        paths.data_root,
        "--socket",
        paths.socket_path,
        "--lock",
        paths.lock_path,
        "--log",
        paths.log_path,
    ]
    if "idle_ms" in options:
        args += ["--idle-ms", str(options["idle_ms"])]
    try:
        child = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            env=dict(options.get("env", os.environ)),
        )
        _SPAWNED.add(child)

        def reap() -> None:
            if child.poll() is None:
                asyncio.get_running_loop().call_later(1, reap)
            else:
                _SPAWNED.discard(child)

        try:
            asyncio.get_running_loop().call_later(1, reap)
        except RuntimeError:
            pass
        for process in tuple(_SPAWNED):
            if process.poll() is not None:
                _SPAWNED.discard(process)
        return {"pid": child.pid}
    except OSError:
        return {}
    finally:
        os.close(fd)


HUNG_ATTEMPTS = 3


async def daemon_process(
    paths: DaemonPaths, timeout_ms: float, error: Exception | None = None
) -> procinfo.ProcInfo | None:
    """Return the process that listens on the socket, when it is also the lock holder.

    `error` is the timeout of an earlier call. Its process must be the one that listens now:
    a daemon that started after that call did not hang.
    """
    try:
        reader, writer = await raw_connect(paths.socket_path, timeout_ms)
    except ConnectError:
        return None
    try:
        info = await _peer_process(reader, writer)
    finally:
        writer.close()
    holder = read_lock(paths.lock_path)
    if info is None or (holder is not None and info.pid != holder):
        return None
    hung = getattr(error, "process", None)
    return info if hung is None or hung == (info.pid, info.start) else None


async def _peer_process(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> procinfo.ProcInfo | None:
    """Read the identity of the peer while its connection is open, so its pid is not reused."""
    pid = procinfo.peer_pid(writer.get_extra_info("socket"))
    info = procinfo.proc_info(pid) if pid is not None else None
    await asyncio.sleep(0.01)
    return None if reader.at_eof() or writer.is_closing() else info


async def kill_daemon(paths: DaemonPaths, info: procinfo.ProcInfo, label: str) -> None:
    """Stop one daemon process. The next daemon removes the socket after it has the lock."""
    if not await asyncio.to_thread(procinfo.stop_process, info.pid, info.start):
        raise domain_error(
            "DAEMON_HUNG",
            f"{label} (pid {info.pid}) on {paths.socket_path} does not stop; "
            "stop the process by hand",
            {"pid": info.pid},
        )


async def replace_hung_daemon(error: Exception, **options: Any) -> Client | None:
    """Stop a daemon that accepts a connection and does not answer `hello`.

    Return a client when a later attempt gets an answer: the daemon is not hung.
    """
    paths = _paths(options)
    timeout = options.get("connect_timeout_ms", 2000)
    for _ in range(max(0, options.get("hung_attempts", HUNG_ATTEMPTS) - 1)):
        try:
            client = await connect(**options)
        except RpcError as retry:
            if (
                retry.code == RPC_CLIENT_DISCONNECTED
                or domain_code(retry) == "DAEMON_VERSION_MISMATCH"
            ):
                # The daemon left, or it answers with another build. The caller handles both.
                return None
            if retry.code != RPC_CLIENT_TIMEOUT:
                raise
            error = retry
            continue
        except ConnectError as retry:
            if retry.code != "CONNECT_TIMEOUT":
                return None
            continue
        return client
    info = await daemon_process(paths, timeout)
    hung = getattr(error, "process", None)
    if info is not None and hung is not None and hung != (info.pid, info.start):
        # Another daemon took the place of the one that did not answer.
        return None
    pid = info.pid if info is not None else None
    label = f"wise-{options.get('name', 'engined')}"
    guard = options.get("hung_guard")
    active = guard() if guard is not None else count_active_runs(paths.runs_root)
    if info is None or active:
        reason = (
            f"it serves {active} active run(s); stop it with `daemon stop --now --force`"
            if active
            else "its pid is not known"
        )
        raise domain_error(
            "DAEMON_HUNG",
            f"{label} on {paths.socket_path} does not answer ({error}); {reason}",
            {"pid": pid, "active_runs": active},
        ) from error
    await kill_daemon(paths, info, label)
    return None


async def ensure_daemon(**options: Any) -> Client:
    try:
        return await connect(**options)
    except RpcError as error:
        if error.code == RPC_CLIENT_TIMEOUT:
            answered = await replace_hung_daemon(error, **options)
            if answered is not None:
                return answered
            return await ensure_daemon(**{**options, "hung_attempts": 1})
        # A daemon that died between the connect and the hello closes the connection.
        dropped = error.code == RPC_CLIENT_DISCONNECTED
        if not dropped and domain_code(error) != "DAEMON_VERSION_MISMATCH":
            raise
        result = {"stopped": True} if dropped else await stop_daemon(**options)
        if not result["stopped"]:
            # Never force it: the busy daemon serves active runs to the end,
            # then exits on the idle request above and the next call starts
            # this version.
            data = error.data if isinstance(error.data, dict) else {}
            raise RpcError(
                error.code,
                f"{error}; it serves {result['active_runs']} active run(s) and "
                "restarts on this version once they finish",
                data,
            ) from error
    except ConnectError as error:
        if error.code == "CONNECT_TIMEOUT":
            answered = await replace_hung_daemon(error, **options)
            if answered is not None:
                return answered
            return await ensure_daemon(**{**options, "hung_attempts": 1})
    paths = _paths(options)
    spawn_daemon(**options)
    timeout = options.get("start_timeout_ms", 5000)
    deadline = asyncio.get_running_loop().time() + timeout / 1000
    last_error = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            return await connect(**options)
        except ConnectError as error:
            last_error = error
        except RpcError as error:
            if error.code != RPC_CLIENT_DISCONNECTED:
                raise
        await asyncio.sleep(0.1)
    detail = f" ({last_error}); see {paths.log_path}" if last_error else ""
    raise ConnectError(
        "START_TIMEOUT",
        f"wise-engined did not answer on {paths.socket_path} within {timeout} ms{detail}",
    )


async def daemon_status(**options: Any) -> dict[str, Any]:
    paths = _paths(options)
    status: dict[str, Any] = {
        "alive": False,
        "socketPath": paths.socket_path,
        "lockPid": read_lock(paths.lock_path),
    }
    try:
        client = await connect(**options)
        client.close()
        status.update(
            alive=True,
            pid=client.hello["pid"],
            version=client.hello["version"],
            started_at=client.hello["started_at"],
        )
    except RpcError as error:
        if domain_code(error) == "DAEMON_VERSION_MISMATCH":
            status.update(alive=True, version_mismatch=True)
            data = error.data
            if isinstance(data.get("daemon_version"), str):
                status["version"] = data["daemon_version"]
            if isinstance(data.get("pid"), (int, float)):
                status["pid"] = data["pid"]
    except Exception:
        pass
    return status


async def stop_daemon(**options: Any) -> dict[str, Any]:
    paths = _paths(options)
    timeout = options.get("connect_timeout_ms", 2000)
    try:
        reader, writer = await raw_connect(paths.socket_path, timeout)
    except Exception:
        return {"stopped": True, "was_running": False, "active_runs": 0}
    rpc = RpcClient(reader, writer, timeout_ms=timeout)
    try:
        request: dict[str, Any] = {"when": "now" if options.get("now") else "idle"}
        if options.get("force"):
            request["force"] = True
        result = await rpc.call("shutdown", request)
        active_runs = result.get("active_runs", 0)
    except RpcError as error:
        if error.code != RPC_CLIENT_TIMEOUT or not (options.get("now") and options.get("force")):
            raise
        # A hung daemon cannot answer. `--now --force` is the explicit request to end it.
        hung = await _peer_process(reader, writer)
        info = await daemon_process(paths, timeout)
        if info is None or info != hung:
            raise
        await kill_daemon(paths, info, f"wise-{options.get('name', 'engined')}")
        return {"stopped": True, "was_running": True, "active_runs": 0, "killed": True}
    finally:
        rpc.close()
    if result.get("accepted") is False:
        return {"stopped": False, "was_running": True, "active_runs": active_runs, "refused": True}
    deadline = asyncio.get_running_loop().time() + options.get("stop_timeout_ms", 5000) / 1000
    while asyncio.get_running_loop().time() < deadline:
        if not await socket_alive(paths.socket_path, timeout):
            return {"stopped": True, "was_running": True, "active_runs": active_runs}
        await asyncio.sleep(0.05)
    return {"stopped": False, "was_running": True, "active_runs": active_runs}
