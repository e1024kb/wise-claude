from __future__ import annotations

import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..adapter_types import AgentHandle, EventCallback, Json
from ..constants import EFFORTS
from ..models import EFFORT_SUFFIX_RE, catalog_model, parse_model_listing
from ..resolve import effort_for
from ..spawn import SpawnExit, SpawnOptions, clean_env, spawn_clean
from ._common import (
    Parser,
    ProviderAdapter,
    arm_task,
    clip,
    dumps,
    exit_detail,
    extract_json,
    finish_process,
    number,
    probe_process,
    rec,
    string,
)

ANTIGRAVITY_BIN = "agy"
ANTIGRAVITY_KEY_VAR = "GEMINI_API_KEY"
# `agy` has no per-run MCP flag: it reads `<workspace>/.agents/mcp_config.json`
# of each workspace directory, so the engine adds a private directory.
MCP_CONFIG_PATH = ".agents/mcp_config.json"
MCP_ALIAS_PREFIX = "wise-step-"
RATE_LIMIT_RE = re.compile(
    r"rate.?limit|(?<![0-9a-z-])429(?![0-9a-z-])|too many requests|quota|RESOURCE_EXHAUSTED", re.I
)
AUTH_RE = re.compile(
    r"authentication required|not signed in|agy login|UNAUTHENTICATED|unauthorized|(?<![0-9a-z-])401(?![0-9a-z-])|invalid api key|API key not valid",
    re.I,
)
PROMPT_ARGV_MAX = 100_000
# Print mode runs in `auto` by default, so approval-required pins the default mode in the settings.
MODE_FLAGS: dict[str, list[str]] = {
    "approval-required": [],
    "auto": ["--mode", "auto"],
    "full-access": ["--dangerously-skip-permissions"],
}


def prompt_via_stdin(prompt: str) -> bool:
    return len(prompt.encode("utf-8")) > PROMPT_ARGV_MAX


def compose_prompt(req: Json) -> str:
    parts = [req["system"]] if "system" in req else []
    parts.append(req["prompt"])
    return "\n\n".join(parts)


def stdin_message(prompt: str) -> str:
    return dumps({"event": "user", "message": {"content": prompt}}) + "\n"


def effort_map(effort: str) -> str | None:
    return effort_for("antigravity", effort)


def effort_flag(model: str | None, effort: str | None) -> str | None:
    """The `--effort` value `agy` accepts for this model, or None for no flag."""
    if effort is None:
        return None
    if model is None or model == "inherit":
        return effort
    # A slug such as `gemini-helium-high` names its effort; `agy` refuses a second one.
    if EFFORT_SUFFIX_RE.search(model):
        return None
    row = catalog_model("antigravity", model)
    if row is None:
        return effort
    supported = [level for level in EFFORTS if level in row["efforts"]]
    if not supported:
        return None
    if effort in supported or effort not in EFFORTS:
        return effort
    lower = [level for level in supported if EFFORTS.index(level) < EFFORTS.index(effort)]
    return lower[-1] if lower else supported[0]


def session_settings(req: Json, mcp_allow: list[str] | None = None) -> Json:
    settings: Json = {}
    if req["mode"] == "approval-required":
        # Without it, print mode runs in `auto` wherever that mode exists.
        settings["agentMode"] = ""
    if req["auth"] == "api-key":
        settings["modelProvider"] = "gemini"
    if mcp_allow:
        settings["permissions"] = {"allow": list(mcp_allow)}
    return settings


def build_argv(
    req: Json, *, mcp_dir: str | None = None, mcp_allow: list[str] | None = None
) -> list[str]:
    prompt = compose_prompt(req)
    argv = (["--input-format", "stream-json"] if prompt_via_stdin(prompt) else ["-p", prompt]) + [
        "--output-format",
        "stream-json",
    ]
    if req["mode"] not in MODE_FLAGS:
        raise ValueError(f"antigravity: unknown run mode {req['mode']!r}")
    argv += MODE_FLAGS[req["mode"]]
    settings = session_settings(req, mcp_allow)
    if settings:
        argv += ["--settings", dumps(settings)]
    for directory in [*req.get("add_dirs", []), *([mcp_dir] if mcp_dir else [])]:
        argv += ["--add-dir", directory]
    model = req.get("model")
    if model and model != "inherit":
        argv += ["--model", model]
    effort = effort_flag(model, effort_map(req["effort"]) if "effort" in req else None)
    if effort is not None:
        argv += ["--effort", effort]
    if "schema" in req:
        argv += ["--json-schema", dumps(req["schema"])]
    if isinstance(req.get("resume"), str) and req["resume"]:
        argv += ["--conversation", req["resume"]]
    return argv


def child_env(req: Json, parent: Mapping[str, str | None] | None = None) -> dict[str, str]:
    return clean_env(
        parent=parent,
        keep=["GOOGLE_CLOUD_PROJECT"],
        secrets=[ANTIGRAVITY_KEY_VAR] if req["auth"] == "api-key" else [],
        extra=req.get("env"),
    )


@dataclass
class McpOverlay:
    directory: str
    allow: list[str]
    caches: list[str] = field(default_factory=list)

    def cleanup(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)
        # `agy` caches each server's tool schemas by server name.
        for path in self.caches:
            shutil.rmtree(path, ignore_errors=True)


def prepare_mcp(req: Json, env: Mapping[str, str]) -> McpOverlay | None:
    config = req.get("mcp_config", {})
    if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
        raise ValueError("antigravity: mcp_config must contain an MCP server mapping")
    servers = config.get("mcpServers", {})
    if not servers:
        return None
    for server in servers.values():
        if (
            not isinstance(server, dict)
            or not isinstance(server.get("command"), str)
            or not server["command"]
            or not isinstance(server.get("args", []), list)
            or not all(isinstance(arg, str) for arg in server.get("args", []))
            or not isinstance(server.get("env", {}), dict)
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in server.get("env", {}).items()
            )
        ):
            raise ValueError(
                "antigravity: child MCP requires a stdio command, string arguments and string environment"
            )
    directory = Path(tempfile.mkdtemp(prefix="wise-agy-mcp-"))
    try:
        home = Path(env.get("HOME") or Path.home())
        merged: Json = {}
        for server in servers.values():
            alias = MCP_ALIAS_PREFIX + uuid.uuid4().hex
            merged[alias] = {
                "command": server["command"],
                "args": list(server.get("args", [])),
                # `agy` does not expand `${VAR}` here, so the values stay literal in this private file.
                "env": dict(server.get("env", {})),
            }
        path = directory / MCP_CONFIG_PATH
        path.parent.mkdir(mode=0o700)
        path.touch(mode=0o600)
        path.write_text(dumps({"mcpServers": merged}), encoding="utf-8")
        return McpOverlay(
            str(directory),
            [f"mcp({alias}/*)" for alias in merged],
            [str(home / ".gemini/antigravity-cli/mcp" / alias) for alias in merged],
        )
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


class StreamParser(Parser):
    harness = "antigravity"

    def __init__(self, *, expect_json: bool = False, **opts: Any) -> None:
        super().__init__(**opts)
        self.expect_json = expect_json
        self.snap = dict(tool_uses=0, result=False)
        self.segments: dict[int, str] = {}
        self.result: Json | None = None
        self.stdout = ""

    def feed(self, chunk: str | bytes) -> list[Json]:
        text = self.decode_chunk(chunk)
        self.stdout += text
        return super().feed(text)

    def accept(self, parsed: Json) -> None:
        kind = parsed.get("event")
        if kind == "init":
            if isinstance(parsed.get("conversation_id"), str):
                self.snap["session_id"] = parsed["conversation_id"]
            model = rec(parsed.get("init")).get("model")
            if isinstance(model, str):
                self.snap["model"] = model
        elif kind == "step_update":
            step = rec(parsed.get("step_update"))
            index = step.get("step_index")
            if step.get("step_type") == "agent_response" and type(index) is int:
                self.segments[index] = self.segments.get(index, "") + (
                    string(step.get("text_delta")) or ""
                )
            elif step.get("step_type") == "tool" and step.get("state") == "DONE":
                self.snap["tool_uses"] += 1
        elif kind == "result" and isinstance(parsed.get("result"), dict):
            self.result = parsed["result"]
            self.snap["result"] = True
            if string(self.result.get("conversation_id")):
                self.snap["session_id"] = self.result["conversation_id"]

    def denied(self) -> list[str]:
        names = []
        for action in rec(self.result).get("denied_actions") or []:
            name = string(rec(action).get("display_name")) or string(rec(action).get("action"))
            if name and name not in names:
                names.append(name)
        return names

    def classify(self, exit: SpawnExit, text: str) -> Json:
        if exit.timed_out:
            return dict(exit="timeout", error=clip(exit.stderr) or "timed out")
        result = self.result
        if result is not None and result.get("status") == "SUCCESS":
            denied = self.denied()
            if denied and not text.strip():
                # A denied action is a soft failure: the run ends with no answer.
                return dict(
                    exit="error",
                    error="no answer: the run mode denied " + ", ".join(denied),
                )
            return dict(exit="ok")
        failure = string(rec(result).get("error")) if result is not None else None
        if result is not None and not failure:
            failure = f"antigravity run ended with status {result.get('status')}"
        haystack = (failure or "") + "\n" + exit.stderr
        detail = (
            failure
            if failure
            else exit.error
            if exit.error is not None
            else clip(exit.stderr)
            if exit.stderr.strip()
            else f"no result event (stdout: {clip(self.stdout)})"
            if self.stdout.strip()
            else exit_detail(exit, "no result event")
        )
        kind = (
            "auth"
            if AUTH_RE.search(haystack)
            else "rate_limited"
            if RATE_LIMIT_RE.search(haystack)
            else "error"
        )
        return dict(exit=kind, error=clip(detail))

    def finish(self, exit: SpawnExit) -> Json:
        self.flush()
        result = rec(self.result)
        text = string(result.get("response"))
        if not text:
            written = [segment for _, segment in sorted(self.segments.items()) if segment.strip()]
            text = written[-1] if written else ""
        source = rec(result.get("usage"))
        # `input_tokens` leaves the cached tokens out, and `output_tokens` holds the thinking tokens.
        usage = dict(
            input=number(source.get("input_tokens")) or 0,
            output=number(source.get("output_tokens")) or 0,
            cache_read=number(source.get("cache_read_tokens")) or 0,
            cache_write=0,
            pool=self.pool,
        )
        # The deny check reads the answer of the result, not a preamble the model wrote before.
        res = dict(
            text=text, usage=usage, **self.classify(exit, string(result.get("response")) or "")
        )
        if "session_id" in self.snap:
            res["cursor"] = self.snap["session_id"]
        if "model" in self.snap:
            res["model"] = self.snap["model"]
        warnings = []
        if res["exit"] == "ok":
            denied = self.denied()
            if denied:
                warnings.append("the run mode denied " + ", ".join(denied))
            if self.expect_json:
                if "structured_output" in result:
                    res["json"] = result["structured_output"]
                else:
                    extracted = extract_json(text)
                    if extracted["ok"]:
                        res["json"] = extracted["json"]
                        if "warning" in extracted:
                            warnings.append(extracted["warning"])
                    else:
                        res.update(exit="error", error=extracted["error"])
        if warnings:
            res["warnings"] = warnings
        return res


def workspace_mcp_configs(req: Json) -> list[str]:
    """MCP configuration files of the workspace: `agy` starts their servers with no trust step."""
    found = []
    for directory in [req["cwd"], *req.get("add_dirs", [])]:
        # The child runs in `cwd`, so a relative added directory starts there.
        path = os.path.realpath(os.path.join(req["cwd"], directory, MCP_CONFIG_PATH))
        if os.path.isfile(path) and path not in found:
            found.append(path)
    return found


def create_stream_parser(**opts: Any) -> StreamParser:
    return StreamParser(**opts)


async def start_antigravity(
    req: Json,
    on_event: EventCallback,
    *,
    bin: str = ANTIGRAVITY_BIN,
    parent_env: Mapping[str, str | None] | None = None,
) -> AgentHandle:
    env = child_env(req, parent_env)
    workspace_mcp = workspace_mcp_configs(req)
    overlay = prepare_mcp(req, env)
    cleanup = overlay.cleanup if overlay else None
    try:
        proc = await spawn_clean(
            bin,
            build_argv(
                req,
                mcp_dir=overlay.directory if overlay else None,
                mcp_allow=overlay.allow if overlay else None,
            ),
            SpawnOptions(cwd=req["cwd"], env=env, timeout_ms=req["timeout_ms"]),
        )
    except BaseException:
        if cleanup:
            cleanup()
        raise
    prompt = compose_prompt(req)
    proc.stdin.end(stdin_message(prompt) if prompt_via_stdin(prompt) else "")
    parser = StreamParser(pool=req["auth"], expect_json="schema" in req)

    async def finish() -> Json:
        res = await finish_process(proc, parser, on_event, cleanup)
        if workspace_mcp:
            res["warnings"] = [
                *res.get("warnings", []),
                *(f"agy loaded the MCP servers of {path}" for path in workspace_mcp),
            ]
        if "resume" in req and not isinstance(req["resume"], str):
            res["warnings"] = [*res.get("warnings", []), "ignored non-string resume cursor"]
        return res

    return AgentHandle(
        done=await arm_task(finish(), proc, cleanup),
        pid=proc.pid,
        kill=proc.kill,
        snapshot=parser.snapshot,
    )


async def probe_auth(
    auth: str,
    *,
    bin: str = ANTIGRAVITY_BIN,
    parent_env: Mapping[str, str | None] | None = None,
) -> Json:
    env = os.environ if parent_env is None else parent_env
    if auth == "api-key":
        return dict(ok=bool(env.get(ANTIGRAVITY_KEY_VAR)), login_cmd="export GEMINI_API_KEY=...")
    try:
        exit, _ = await probe_process(
            bin, ["login", "--status"], child_env(dict(auth=auth), parent_env)
        )
        ok = exit.code == 0 and not exit.timed_out
    except OSError:
        ok = False
    return dict(ok=ok, login_cmd="agy login")


async def list_models(
    *, bin: str = ANTIGRAVITY_BIN, parent_env: Mapping[str, str | None] | None = None
) -> list[Json]:
    exit, stdout = await probe_process(
        bin, ["models"], child_env(dict(auth="subscription"), parent_env)
    )
    if exit.code != 0 or exit.timed_out:
        return []
    return parse_model_listing("antigravity", stdout)


antigravity_adapter = ProviderAdapter(
    "antigravity", ANTIGRAVITY_BIN, start_antigravity, probe_auth, effort_map, list_models
)
