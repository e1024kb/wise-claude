from __future__ import annotations

import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest

from wise_engine.adapters.antigravity import (
    McpOverlay,
    build_argv,
    child_env,
    create_stream_parser,
    effort_flag,
    prepare_mcp,
    start_antigravity,
    stdin_message,
)
from wise_engine.constants import HARNESSES, retired_harness_hint
from wise_engine.defs import validate_def
from wise_engine.models import catalog_for, merged_catalog, parse_model_listing
from wise_engine.spawn import SpawnExit

FIXTURES = Path(__file__).parents[1] / "test/fixtures/adapters/antigravity"
OK = SpawnExit(0, None, False, "")


def request(tmp_path="/tmp/work", **changes):
    return {
        "prompt": "ping",
        "model": "inherit",
        "cwd": str(tmp_path),
        "mode": "auto",
        "timeout_ms": 3000,
        "auth": "subscription",
        **changes,
    }


def mcp_request(tmp_path, **changes):
    return request(
        tmp_path,
        mcp_config={
            "mcpServers": {
                "wise-engine": {
                    "command": sys.executable,
                    "args": ["-m", "wise_engine", "unit-mcp"],
                    "env": {"WISE_STEP_TOKEN": "private-token", "WISE_ENGINE_SOCKET": "/tmp/s é"},
                }
            }
        },
        **changes,
    )


def parse(name, **opts):
    parser = create_stream_parser(pool="subscription", now=lambda: "T", **opts)
    events = parser.feed((FIXTURES / name).read_text())
    return parser, events, parser.finish(OK)


def test_argv_base_shape_and_the_three_run_modes():
    base = ["-p", "ping", "--output-format", "stream-json"]
    assert build_argv(request(mode="auto")) == [*base, "--mode", "auto"]
    assert build_argv(request(mode="full-access")) == [*base, "--dangerously-skip-permissions"]
    # Print mode runs in `auto` by default, so approval-required pins the default mode.
    assert build_argv(request(mode="approval-required")) == [
        *base,
        "--settings",
        '{"agentMode":""}',
    ]


def test_argv_model_effort_schema_resume_and_directories():
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    argv = build_argv(
        request(
            model="gemini-helium",
            effort="high",
            schema=schema,
            system="Be terse.",
            add_dirs=["/tmp/a", "/tmp/b"],
            resume="3f6c1a2e-9b4d-4c7e-8a1f-2d5e6b7c8d90",
            max_turns=5,
        ),
        mcp_dir="/tmp/mcp",
        mcp_allow=["mcp(wise-step-1/*)"],
    )
    assert argv[:2] == ["-p", "Be terse.\n\nping"]
    assert argv[argv.index("--settings") + 1] == (
        '{"permissions":{"allow":["mcp(wise-step-1/*)"]}}'
    )
    assert [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"] == [
        "/tmp/a",
        "/tmp/b",
        "/tmp/mcp",
    ]
    assert argv[argv.index("--model") + 1] == "gemini-helium"
    assert argv[argv.index("--effort") + 1] == "high"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == schema
    assert argv[argv.index("--conversation") + 1] == "3f6c1a2e-9b4d-4c7e-8a1f-2d5e6b7c8d90"
    assert "--max-turns" not in argv


def test_argv_inherit_sends_no_model_and_api_key_selects_the_gemini_provider():
    argv = build_argv(request(effort="low", resume={"bad": 1}, auth="api-key"))
    assert "--model" not in argv and "--conversation" not in argv
    assert argv[argv.index("--effort") + 1] == "low"
    assert json.loads(argv[argv.index("--settings") + 1]) == {"modelProvider": "gemini"}


def test_a_large_prompt_goes_to_stdin_as_one_stream_message():
    prompt = "x" * 100_001
    argv = build_argv(request(prompt=prompt))
    assert argv[:4] == ["--input-format", "stream-json", "--output-format", "stream-json"]
    assert "-p" not in argv
    assert json.loads(stdin_message(prompt)) == {"event": "user", "message": {"content": prompt}}
    assert stdin_message(prompt).endswith("\n")


@pytest.mark.parametrize(
    "model,effort,expected",
    [
        (None, "high", "high"),
        ("inherit", "max", "max"),
        ("gemini-helium", "xhigh", "xhigh"),
        # `agy` refuses an effort the model does not have: step down to the nearest one.
        ("gemini-helium", "max", "xhigh"),
        ("gemini-4-carbon", "xhigh", "high"),
        ("gemini-4-carbon", "max", "high"),
        ("claude-opus-5-5", "max", "high"),
        # A slug with an effort suffix names its effort; a second one is a conflict.
        ("gemini-helium-high", "low", None),
        ("gemini-pro-orchestrator", "high", None),
        ("some-new-model", "max", "max"),
        ("gemini-helium", None, None),
    ],
)
def test_effort_flag_matches_what_the_model_accepts(model, effort, expected):
    assert effort_flag(model, effort) == expected


def test_child_env_keeps_the_key_only_for_api_key_auth():
    parent = {"HOME": "/h", "PATH": "/bin", "GEMINI_API_KEY": "k", "OTHER_SECRET": "s"}
    assert "GEMINI_API_KEY" not in child_env(request(), parent)
    env = child_env(request(auth="api-key"), parent)
    assert env["GEMINI_API_KEY"] == "k"
    assert "OTHER_SECRET" not in env


def test_parser_text_run_reads_the_result_event():
    parser, events, result = parse("text.stream.ndjson")
    assert [event["parsed"]["event"] for event in events][0] == "init"
    assert result == {
        "text": "ok\n",
        "usage": {
            "input": 14225,
            "output": 12,
            "cache_read": 0,
            "cache_write": 0,
            "pool": "subscription",
        },
        "exit": "ok",
        "cursor": "7f3550e3-6ffe-4bee-8973-2e2f7a9df4f2",
        "model": "gemini-helium-low",
    }
    assert parser.snapshot()["result"] is True


def test_parser_counts_tools_and_keeps_cached_tokens_apart():
    parser, _, result = parse("tool.stream.ndjson")
    assert result["exit"] == "ok"
    assert parser.snapshot()["tool_uses"] == 2
    assert "hello" in result["text"]
    assert result["usage"]["input"] == 16663
    assert result["usage"]["cache_read"] == 12037


def test_parser_returns_the_structured_output_for_a_schema():
    _, _, result = parse("schema.stream.ndjson", expect_json=True)
    assert result["exit"] == "ok"
    assert result["json"] == {"major": 2, "minor": 14, "patch": 3}
    assert "warnings" not in result


def test_a_denied_action_with_no_answer_is_an_error():
    _, _, result = parse("denied.stream.ndjson")
    assert result["exit"] == "error"
    assert result["error"] == "no answer: the run mode denied Edit"
    assert result["text"] == ""


def line(result, **more):
    return json.dumps({"event": "result", "result": {"conversation_id": "c", **result, **more}})


def test_a_denied_action_with_an_answer_is_a_warning():
    parser = create_stream_parser(pool="subscription")
    parser.feed(
        line(
            dict(status="SUCCESS", response="done"),
            denied_actions=[{"action": "command", "display_name": "Bash"}] * 2,
        )
        + "\n"
    )
    result = parser.finish(OK)
    assert result["exit"] == "ok"
    assert result["warnings"] == ["the run mode denied Bash"]


@pytest.mark.parametrize(
    "error,stderr,kind",
    [
        (
            'invalid model selection (--model "x" --effort ""): model x is not recognized',
            "",
            "error",
        ),
        ("authentication required", "", "auth"),
        ("", "error: not signed in. Run agy login", "auth"),
        ("RESOURCE_EXHAUSTED (code 429): quota", "", "rate_limited"),
        ('conversation "0" not found', "", "error"),
    ],
)
def test_error_results_are_classified(error, stderr, kind):
    parser = create_stream_parser(pool="subscription")
    parser.feed(line(dict(status="ERROR", response="", error=error)) + "\n")
    result = parser.finish(SpawnExit(1, None, False, stderr))
    assert result["exit"] == kind
    assert result["error"]


def test_no_result_event_and_timeout():
    parser = create_stream_parser(pool="subscription")
    parser.feed("Error: --settings: unknown setting\n")
    result = parser.finish(SpawnExit(1, None, False, ""))
    assert result["exit"] == "error"
    assert "no result event" in result["error"]
    timed = create_stream_parser(pool="subscription").finish(SpawnExit(None, "SIGTERM", True, ""))
    assert timed["exit"] == "timeout"


def test_schema_without_structured_output_falls_back_to_the_text():
    parser = create_stream_parser(pool="subscription", expect_json=True)
    parser.feed(line(dict(status="SUCCESS", response='```json\n{"a": 1}\n```')) + "\n")
    result = parser.finish(OK)
    assert result["json"] == {"a": 1}
    assert result["warnings"] == ["JSON extracted from a fenced code block"]
    bad = create_stream_parser(pool="subscription", expect_json=True)
    bad.feed(line(dict(status="SUCCESS", response="no json here")) + "\n")
    assert bad.finish(OK)["exit"] == "error"


def test_model_listing_folds_the_effort_variants_into_one_row_per_model():
    rows = parse_model_listing("antigravity", (FIXTURES / "models.txt").read_text())
    assert [(row["id"], row["label"], row["efforts"]) for row in rows] == [
        ("gemini-4-neon", "Gemini Neon", ["low", "medium", "high", "xhigh"]),
        ("gemini-4-carbon", "Gemini Carbon", ["low", "medium", "high"]),
        ("gemini-helium", "Gemini Helium", ["low", "medium", "high", "xhigh"]),
        ("gemini-4-hydrogen", "Gemini Hydrogen", ["low", "medium", "high", "xhigh"]),
        ("gemini-pro-orchestrator-neon", "Orchestrator (Neon)", []),
        ("gemini-pro-orchestrator", "Orchestrator (Carbon)", []),
        ("claude-opus-5-5", "Claude Opus 5.5", ["low", "medium", "high"]),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5", ["low", "medium", "high"]),
    ]
    assert parse_model_listing("antigravity", "Fetching available models...\n") == []


def test_the_catalog_efforts_match_the_live_listing_and_extras_follow_it():
    rows = parse_model_listing("antigravity", (FIXTURES / "models.txt").read_text())
    listed = {row["id"]: row["efforts"] for row in rows}
    catalog = catalog_for("antigravity")
    assert catalog[0]["id"] == "gemini-helium"
    for row in catalog:
        assert listed[row["id"]] == row["efforts"]
    assert [row["id"] for row in merged_catalog("antigravity", rows)] == [
        "gemini-helium",
        "gemini-4-neon",
        "gemini-4-carbon",
        "gemini-4-hydrogen",
        "gemini-pro-orchestrator-neon",
        "gemini-pro-orchestrator",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
    ]


def test_mcp_overlay_is_a_private_workspace_directory(tmp_path):
    home = tmp_path / "home"
    overlay = prepare_mcp(mcp_request(tmp_path), {"HOME": str(home)})
    assert isinstance(overlay, McpOverlay)
    try:
        path = Path(overlay.directory) / ".agents/mcp_config.json"
        servers = json.loads(path.read_text())["mcpServers"]
        (alias,) = servers
        assert alias.startswith("wise-step-")
        assert servers[alias] == mcp_request(tmp_path)["mcp_config"]["mcpServers"]["wise-engine"]
        assert overlay.allow == [f"mcp({alias}/*)"]
        assert overlay.caches == [str(home / ".gemini/antigravity-cli/mcp" / alias)]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(Path(overlay.directory).stat().st_mode) == 0o700
        other = prepare_mcp(mcp_request(tmp_path), {"HOME": str(home)})
        assert other and other.directory != overlay.directory and other.allow != overlay.allow
        other.cleanup()
        assert path.exists()
        cache = Path(overlay.caches[0])
        cache.mkdir(parents=True)
        (cache / "wise_report.json").write_text("{}")
        keep = cache.parent / "user-server"
        keep.mkdir()
    finally:
        overlay.cleanup()
    assert not Path(overlay.directory).exists()
    assert not cache.exists()
    assert keep.exists()


def test_no_servers_needs_no_overlay_and_bad_servers_fail_before_spawn(tmp_path):
    assert prepare_mcp(request(tmp_path), {}) is None
    assert prepare_mcp(request(tmp_path, mcp_config={"mcpServers": {}}), {}) is None
    for config in (
        [],
        {"mcpServers": []},
        {"mcpServers": {"a": {"serverUrl": "https://example.test/mcp"}}},
        {"mcpServers": {"a": {"command": "x", "args": [1]}}},
        {"mcpServers": {"a": {"command": "x", "env": {"K": 1}}}},
    ):
        with pytest.raises(ValueError, match="antigravity"):
            prepare_mcp(request(tmp_path, mcp_config=config), {})


@pytest.mark.parametrize("outcome", ["success", "timeout", "cancel", "spawn-error"])
def test_overlay_cleanup_on_every_process_exit(tmp_path, monkeypatch, outcome):
    import wise_engine.adapters.antigravity as module

    overlays = []
    real_prepare = module.prepare_mcp

    def capture(req, env):
        overlays.append(real_prepare(req, env))
        return overlays[-1]

    monkeypatch.setattr(module, "prepare_mcp", capture)
    binary = tmp_path / "fake-agy"
    binary.write_text(
        f"#!{sys.executable}\nimport json,sys,time\n"
        + (
            "argv=sys.argv[1:]\n"
            "print(json.dumps({'event':'result','result':{'status':'SUCCESS','response':json.dumps(argv)}}),flush=True)\n"
            if outcome == "success"
            else "print('ready',flush=True)\ntime.sleep(30)\n"
        )
    )
    binary.chmod(0o700)

    async def run():
        req = mcp_request(tmp_path, mode="approval-required")
        if outcome == "timeout":
            req["timeout_ms"] = 50
        ready = asyncio.Event()
        handle = await start_antigravity(
            req,
            lambda event: ready.set(),
            bin=str(binary) + (".missing" if outcome == "spawn-error" else ""),
            parent_env={"HOME": str(tmp_path / "home")},
        )
        if outcome == "cancel":
            await asyncio.wait_for(ready.wait(), 2)
            handle.done.cancel()
            with pytest.raises(asyncio.CancelledError):
                await handle.done
            return None
        return await asyncio.wait_for(handle.done, 3)

    result = asyncio.run(run())
    (overlay,) = overlays
    assert not Path(overlay.directory).exists()
    if outcome == "success":
        argv = json.loads(result["text"])
        assert argv[argv.index("--add-dir") + 1] == overlay.directory
        assert json.loads(argv[argv.index("--settings") + 1]) == {
            "agentMode": "",
            "permissions": {"allow": overlay.allow},
        }


def test_the_removed_gemini_harness_fails_with_the_replacement_named():
    assert HARNESSES[-1] == "antigravity" and "gemini" not in HARNESSES
    assert retired_harness_hint("gemini") == " (gemini was removed: use antigravity)"
    assert retired_harness_hint("antigravity") == "" and retired_harness_hint(None) == ""
    raw = {
        "version": 2,
        "name": "w",
        "steps": [
            {"id": "a", "type": "agent", "prompt": "p", "harness": "gemini", "fallback": ["gemini"]}
        ],
    }
    messages = [issue["message"] for issue in validate_def(raw, "w.yaml")["issues"]]
    wanted = (
        "harness must be one of claude | codex | grok | antigravity"
        " (gemini was removed: use antigravity)"
    )
    assert messages.count(wanted) == 2


def test_an_answer_or_a_stored_step_that_names_gemini_is_refused():
    from wise_engine.auth import probe_harnesses
    from wise_engine.preflight import retired_harness_answers
    from wise_engine.rpc import RpcError, domain_code

    answers = {
        "harness.review": "gemini",
        "harness.plan": "antigravity",
        "permissions.gemini": "auto",
        "permissions.claude": "auto",
        "model.review": "gemini-helium",
    }
    assert retired_harness_answers(answers) == {
        "harness.review": "gemini",
        "permissions.gemini": "gemini",
    }
    with pytest.raises(RpcError) as caught:
        asyncio.run(
            probe_harnesses([{"harness": "gemini", "auth": "subscription"}], lambda h: None)
        )
    assert domain_code(caught.value) == "HARNESS_REMOVED"
    assert "use antigravity" in str(caught.value)


@pytest.mark.parametrize("value", [{}, 3, None, [], ["gemini", "x"], [1], {"value": "gemini"}])
def test_a_non_string_harness_answer_is_not_an_internal_error(value):
    from wise_engine.preflight import retired_harness_answers

    assert retired_harness_answers({"harness.review": value}) == {}


def test_a_one_item_list_answer_that_names_gemini_is_refused():
    from wise_engine.preflight import retired_harness_answers

    assert retired_harness_answers({"harness.review": ["gemini"]}) == {"harness.review": "gemini"}


def test_the_engine_refuses_gemini_answers_and_stored_gemini_steps():
    from types import SimpleNamespace

    from wise_engine.executor import Executor as Engine
    from wise_engine.rpc import RpcError, domain_code

    for answers in ({"harness.review": "gemini"}, {"permissions.gemini": "auto"}):
        with pytest.raises(RpcError) as caught:
            Engine.assert_permissions(SimpleNamespace(), answers)
        assert domain_code(caught.value) == "MISSING_ANSWERS"
        assert caught.value.data["invalid"] == list(answers)
        assert "gemini was removed: use antigravity" in str(caught.value)
    Engine.assert_permissions(SimpleNamespace(), {"harness.review": "antigravity"})
    # A run that started before the upgrade can hold a gemini resolution.
    stored = SimpleNamespace(in_flight={"claude": 0}, is_parked=lambda harness: False)
    with pytest.raises(RpcError) as caught:
        Engine.harness_free(stored, "gemini")
    assert domain_code(caught.value) == "HARNESS_UNAVAILABLE"
    assert "(gemini was removed: use antigravity)" in str(caught.value)


def test_each_command_names_the_replacement_for_gemini():
    import io

    from wise_engine.cli import Io, main
    from wise_engine.dispatch import DispatchIo, prepare_dispatch

    hint = "(gemini was removed: use antigravity)"

    def invoke(*args):
        out, err = io.StringIO(), io.StringIO()
        code = asyncio.run(main(args, Io(out.write, err.write, {})))
        return code, err.getvalue()

    for command in ("auth", "models"):
        code, err = invoke(command, "gemini")
        assert code != 0 and err.strip().endswith(hint)
    errors = []
    assert (
        prepare_dispatch({"harness": "gemini"}, DispatchIo(lambda text: None, errors.append)) == 64
    )
    assert "".join(errors).strip().endswith(hint)
    workflow = str(Path(__file__).parents[2] / "workflows/example-workflow/workflow.yaml")
    for answers in ('{"harness.classify":"gemini"}', '{"permissions.gemini":"auto"}'):
        code, err = invoke("preflight", workflow, "--answers", answers)
        assert code == 64
        assert "names a removed harness (gemini was removed: use antigravity)" in err


def test_an_unknown_run_mode_fails_before_the_child_starts():
    with pytest.raises(ValueError, match="unknown run mode 'yolo'"):
        build_argv(request(mode="yolo"))


def test_a_preamble_does_not_hide_a_denied_action():
    parser = create_stream_parser(pool="subscription")
    for index, delta in ((1, "I will write "), (1, "the file now.")):
        parser.feed(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": index,
                        "step_type": "agent_response",
                        "text_delta": delta,
                    },
                }
            )
            + "\n"
        )
    parser.feed(
        line(
            dict(status="SUCCESS", response=""),
            denied_actions=[{"action": "edit", "display_name": "Edit"}],
        )
        + "\n"
    )
    result = parser.finish(OK)
    assert result["exit"] == "error"
    assert result["error"] == "no answer: the run mode denied Edit"
    assert result["text"] == "I will write the file now."


def test_the_last_written_segment_is_the_answer_when_the_result_has_none():
    parser = create_stream_parser(pool="subscription")

    def step(index, kind, delta):
        return (
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {"step_index": index, "step_type": kind, "text_delta": delta},
                }
            )
            + "\n"
        )

    parser.feed(step(1, "agent_response", "first "))
    parser.feed(step(1, "agent_response", "segment"))
    parser.feed(step(2, "tool", "ignored"))
    parser.feed(step(3, "agent_response", "second "))
    parser.feed(step(3, "agent_response", "segment"))
    parser.feed(step(4, "agent_response", "  "))
    parser.feed(step("5", "agent_response", "bad index"))
    parser.feed(line(dict(status="SUCCESS", response="")) + "\n")
    result = parser.finish(OK)
    assert result["exit"] == "ok"
    assert result["text"] == "second segment"


@pytest.mark.parametrize(
    "error,kind",
    [
        ('conversation "a401b429-0000" not found', "error"),
        ("request failed with status 401", "auth"),
        ("HTTP 429 from the model service", "rate_limited"),
        ("daily quota reached", "rate_limited"),
        ("QUOTA_EXHAUSTED", "rate_limited"),
        ("insufficient_quota", "rate_limited"),
        ("HTTP_429", "rate_limited"),
        ("HTTP_401", "auth"),
    ],
)
def test_status_numbers_inside_an_id_are_not_auth_or_rate_limit_errors(error, kind):
    parser = create_stream_parser(pool="subscription")
    parser.feed(line(dict(status="ERROR", response="", error=error)) + "\n")
    result = parser.finish(SpawnExit(1, None, False, ""))
    assert result["exit"] == kind
    assert result["error"] == error


def test_an_error_status_with_no_text_names_the_status():
    parser = create_stream_parser(pool="subscription")
    parser.feed(line(dict(status="ERROR", response="")) + "\n")
    result = parser.finish(SpawnExit(1, None, False, "stderr noise"))
    assert result["error"] == "antigravity run ended with status ERROR"


def test_the_mcp_capture_counts_the_tool_calls():
    parser, _, result = parse("mcp.stream.ndjson")
    assert result["exit"] == "ok"
    assert parser.snapshot()["tool_uses"] == 2
    assert result["usage"]["cache_read"] == 23822


def test_model_listing_runs_the_models_command(tmp_path):
    import wise_engine.adapters.antigravity as module
    from wise_engine.adapters import adapter_for

    def fake(code):
        path = tmp_path / f"agy-{code}"
        path.write_text(
            f"#!{sys.executable}\nimport sys\nassert sys.argv[1:] == ['models']\n"
            "print('Fetching available models...', file=sys.stderr)\n"
            "print('gemini-helium-high\\tGemini Helium (High)')\n"
            "print('gemini-helium-low\\tGemini Helium (Low)')\n"
            f"sys.exit({code})\n"
        )
        path.chmod(0o755)
        return str(path)

    async def run():
        rows = await module.list_models(bin=fake(0), parent_env={})
        assert [(row["id"], row["efforts"]) for row in rows] == [("gemini-helium", ["low", "high"])]
        assert await module.list_models(bin=fake(1), parent_env={}) == []
        assert await module.list_models(bin=str(tmp_path / "missing"), parent_env={}) == []

    asyncio.run(run())
    assert adapter_for("antigravity").models is module.list_models


def test_a_raising_spawn_removes_the_overlay(tmp_path, monkeypatch):
    import wise_engine.adapters.antigravity as module

    overlays = []
    real_prepare = module.prepare_mcp

    def capture(req, env):
        overlays.append(real_prepare(req, env))
        return overlays[-1]

    async def boom(*args, **kwargs):
        raise RuntimeError("spawn failed")

    monkeypatch.setattr(module, "prepare_mcp", capture)
    monkeypatch.setattr(module, "spawn_clean", boom)

    async def run():
        await start_antigravity(
            mcp_request(tmp_path), lambda event: None, parent_env={"HOME": str(tmp_path / "home")}
        )

    with pytest.raises(RuntimeError, match="spawn failed"):
        asyncio.run(run())
    (overlay,) = overlays
    assert not Path(overlay.directory).exists()


def test_a_workspace_mcp_file_gives_a_warning(tmp_path):
    from wise_engine.adapters.antigravity import workspace_mcp_configs

    extra = tmp_path / "extra"
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/mcp_config.json").write_text("{}")
    extra.mkdir()
    req = request(tmp_path, add_dirs=[str(extra), str(tmp_path)])
    assert workspace_mcp_configs(req) == [str(tmp_path / ".agents/mcp_config.json")]
    assert workspace_mcp_configs(request(extra)) == []
    binary = tmp_path / "fake-agy"
    binary.write_text(
        f"#!{sys.executable}\nimport json\n"
        "print(json.dumps({'event':'result','result':{'status':'SUCCESS','response':'ok'}}))\n"
    )
    binary.chmod(0o700)

    async def run():
        handle = await start_antigravity(req, lambda event: None, bin=str(binary), parent_env={})
        return await handle.done

    result = asyncio.run(run())
    assert result["exit"] == "ok"
    assert result["warnings"] == [
        f"agy loaded the MCP servers of {tmp_path / '.agents/mcp_config.json'}"
    ]


def test_a_workspace_mcp_file_in_an_added_directory_is_found(tmp_path):
    from wise_engine.adapters.antigravity import workspace_mcp_configs

    work, extra = tmp_path / "work", tmp_path / "work/vendor"
    (extra / ".agents").mkdir(parents=True)
    (extra / ".agents/mcp_config.json").write_text("{}")
    wanted = [str((extra / ".agents/mcp_config.json").resolve())]
    assert workspace_mcp_configs(request(work, add_dirs=[str(extra)])) == wanted
    # A relative entry starts at the working directory of the child, and one file counts once.
    assert workspace_mcp_configs(request(work, add_dirs=["vendor", "vendor/../vendor"])) == wanted


@pytest.mark.parametrize("value", ["[1]", "{}", "3", "null", '["gemini", 2]'])
def test_the_preflight_command_survives_a_harness_answer_that_is_not_text(value):
    import io

    from wise_engine.cli import Io, main

    workflow = str(Path(__file__).parents[2] / "workflows/example-workflow/workflow.yaml")
    out, err = io.StringIO(), io.StringIO()
    answers = '{"harness.classify": ' + value + "}"
    code = asyncio.run(
        main(("preflight", workflow, "--answers", answers), Io(out.write, err.write, {}))
    )
    assert code == 0, err.getvalue()
    json.loads(out.getvalue())


def test_the_removed_cursor_harness_is_refused_in_a_workflow_and_an_answer():
    from wise_engine.host_setup import SetupError, config_path
    from wise_engine.preflight import retired_harness_answers

    raw = {
        "version": 2,
        "name": "w",
        "steps": [
            {"id": "a", "type": "agent", "prompt": "p", "harness": "cursor", "fallback": ["cursor"]}
        ],
    }
    messages = [issue["message"] for issue in validate_def(raw, "w.yaml")["issues"]]
    wanted = (
        "harness must be one of claude | codex | grok | antigravity (cursor was removed: use grok)"
    )
    assert messages.count(wanted) == 2
    answers = {"harness.review": "cursor", "harness.plan": "grok", "permissions.cursor": "auto"}
    assert retired_harness_answers(answers) == {
        "harness.review": "cursor",
        "permissions.cursor": "cursor",
    }
    with pytest.raises(SetupError, match="cursor host was removed: use grok"):
        config_path("cursor", Path("/nonexistent"))
