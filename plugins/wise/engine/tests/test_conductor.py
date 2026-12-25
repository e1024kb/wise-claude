import io
import json
import os
from pathlib import Path

import pytest

from wise_engine import conductor as c
from wise_engine import preflight as p
from wise_engine.defs import load_and_validate
from wise_engine.standalone import main as helpers_main

ROOT = Path(__file__).parents[2]
TUNING = {
    "tuning-scope": "single",
    "harness.all": "claude",
    "model.all": "opus",
    "effort.all": "high",
    "permissions.claude": "auto",
}


@pytest.fixture
def env(tmp_path):
    return {"XDG_DATA_HOME": str(tmp_path / "data"), "HOME": str(tmp_path)}


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "shop"
    path.mkdir()
    return path


def make(repo, env, **setup):
    state = c.init("local_conductor", repo, setup, TUNING, "desktop", "epic PROJ-100", env)
    return state


def ticket(ref="PROJ-1", **over):
    return {
        "ref": ref,
        "title": "Trap focus in the drawer",
        "body": "The drawer must trap focus.",
        "url": f"https://jira.example/browse/{ref}",
        "comments": ["QA: Esc must close it"],
        **over,
    }


# -- setup persistence -------------------------------------------------------


def test_setup_defaults_follow_the_spec(repo, env):
    state = make(repo, env)
    assert state["setup"] == {
        "base_rule": "default",
        "base_fixed": "",
        "release_field": "fixVersion",
        "release_pattern": "release-{version}",
        "release_missing": "default",
        "merge_policy": "green",
        "pr_state": "ready",
        "questions": "none",
        "overlap": "follow-base",
        "auth_fallback": "stop",
        "tracker_writeback": "no",
        "poll_seconds": "60",
        "stall_minutes": "15",
        "max_parallel": "0",
    }


def test_setup_survives_a_restart_and_reinit_keeps_the_ledger(repo, env):
    state = make(repo, env, merge_policy="green")
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.save(state, env)
    loaded = c.load("local_conductor", repo, env)
    assert loaded["setup"]["merge_policy"] == "green"
    assert loaded["answers"] == TUNING
    again = c.init("local_conductor", repo, {"merge_policy": "never"}, None, "desktop", env=env)
    assert again["setup"]["merge_policy"] == "never"
    assert [child["ref"] for child in again["children"]] == ["PROJ-1"]
    assert again["answers"] == TUNING and again["prompt"] == "epic PROJ-100"
    assert c.latest(repo, env)["id"] == "local_conductor"


def test_project_rules_are_written_for_later_conductors(repo, env):
    make(repo, env, base_rule="release", release_pattern="rel/{major}.{minor}")
    rules = json.loads(c.project_rules_path(repo, env).read_text())
    assert rules["base_rule"] == "release" and rules["release_pattern"] == "rel/{major}.{minor}"
    assert rules["merge_policy"] == "green"
    assert "../<repo>.<KEY>" in rules["worktree_pattern"]


@pytest.mark.parametrize(
    "setup,needle",
    [
        ({"merge_policy": "sometimes"}, "merge_policy"),
        ({"base_rule": "fixed"}, "base_fixed: required"),
        ({"base_rule": "fixed", "base_fixed": "bad..name"}, "not a valid branch"),
        ({"base_rule": "release", "release_pattern": "release"}, "needs a placeholder"),
        ({"base_rule": "release", "release_pattern": "r-{build}"}, "unknown placeholder"),
        ({"colour": "red"}, "unknown setup field"),
    ],
)
def test_invalid_setup_is_rejected(repo, env, setup, needle):
    with pytest.raises(c.ConductorError, match=needle):
        make(repo, env, **setup)


@pytest.mark.parametrize("bad", ["../escape", "", "a/b", "x" * 81])
def test_conductor_id_cannot_leave_the_state_root(repo, env, bad):
    with pytest.raises(c.ConductorError, match="invalid conductor id"):
        c.state_path(bad, repo, env)


def test_answers_keep_only_tuning_and_provider_ids(repo, env):
    state = make(repo, env)
    stored = c.set_answers(
        state, {**TUNING, "worktree": "current", "input.tickets": "X-1", "step-select": ["a"]}
    )
    assert stored == TUNING
    with pytest.raises(c.ConductorError, match="no harness"):
        c.set_answers(state, {"input.tickets": "X-1"})


def test_answers_keep_the_implement_time_limit(repo, env):
    state = make(repo, env)
    stored = c.set_answers(state, {**TUNING, "input.implement_minutes": " 240 "})
    assert stored["input.implement_minutes"] == "240"
    child = c.add_child(state, "ticket", "PROJ-1")
    payload = c.ticket_auto_payload(state, child, ticket())
    assert payload["answers"]["input.implement_minutes"] == "240"
    assert "input.implement_minutes" not in c.set_answers(
        state, {**TUNING, "input.implement_minutes": ""}
    )


def test_setup_from_bash_step_environment(repo, env):
    setup = c.setup_from_env(
        {"WISE_BASE_RULE": "fixed", "WISE_BASE_FIXED": "develop", "WISE_X": "1"}
    )
    assert setup == {"base_rule": "fixed", "base_fixed": "develop"}


# -- base-branch rule --------------------------------------------------------


@pytest.mark.parametrize(
    "version,pattern,branch",
    [
        ("26.11.0", "release-{version}", "release-26-11-0"),
        ("26.11.0", "release/{raw}", "release/26.11.0"),
        ("4.2", "rel-{major}-{minor}-{patch}", "rel-4-2-0"),
    ],
)
def test_release_mapping(version, pattern, branch):
    assert c.map_release(version, pattern) == branch


def test_base_rule_per_ticket(repo, env):
    default = make(repo, env)["setup"]
    assert c.resolve_base(default, "main", ["26.11.0"]) == {"base": "main", "source": "default"}
    fixed = make(repo, env, base_rule="fixed", base_fixed="develop")["setup"]
    assert c.resolve_base(fixed, "main")["base"] == "develop"
    release = make(repo, env, base_rule="release")["setup"]
    # L4: two tickets in one effort get different bases.
    assert c.resolve_base(release, "main", ["26.11.0"])["base"] == "release-26-11-0"
    assert c.resolve_base(release, "main", ["26.12.1"])["base"] == "release-26-12-1"
    assert c.resolve_base(release, "main", [])["base"] == "main"
    assert "ambiguous" in c.resolve_base(release, "main", ["26.11.0", "26.12.0"])["error"]
    held = make(repo, env, base_rule="release", release_missing="stop")["setup"]
    assert "no fixVersion" in c.resolve_base(held, "main", [])["error"]


def test_release_value_that_breaks_a_branch_name_is_rejected():
    with pytest.raises(c.ConductorError, match="invalid branch"):
        c.map_release("26..1", "release-{raw}")


# -- ledger ------------------------------------------------------------------


def test_ledger_rows_names_and_updates(repo, env):
    state = make(repo, env)
    first = c.add_child(state, "ticket", "PROJ-12", "Fix it", base="main")
    assert first["name"] == "proj-12" and first["state"] == "starting"
    url = c.add_child(state, "ticket", "https://linear.app/acme/issue/PROJ-12x")
    assert url["name"] == "proj-12x"
    topic = c.add_child(state, "topic", "Investigate flaky e2e")
    assert topic["kind"] == "topic" and topic["name"] == "investigate-flaky-e2e"
    c.update_child(
        state, "PROJ-12", session_id="local_123", pr="77", state="running", branch="PROJ-12"
    )
    row = c.find_child(state, "PROJ-12")
    assert row["pr"] == 77 and row["session_id"] == "local_123"
    c.save(state, env)
    assert c.find_child(c.load("local_conductor", repo, env), "PROJ-12")["pr"] == 77


@pytest.mark.parametrize(
    "fields,needle",
    [
        ({"state": "done"}, "state"),
        ({"session_id": "PROJ 12 child"}, "local_"),
        ({"pr": "abc"}, "PR number"),
        ({"colour": 1}, "unknown ledger fields"),
    ],
)
def test_ledger_rejects_bad_updates(repo, env, fields, needle):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1")
    with pytest.raises(c.ConductorError, match=needle):
        c.update_child(state, "PROJ-1", **fields)


def test_duplicate_child_and_same_name(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1")
    with pytest.raises(c.ConductorError, match="already has a thread"):
        c.add_child(state, "ticket", "PROJ-1")
    assert c.add_child(state, "ticket", "proj_1")["name"] == "proj-1-2"


# -- brief generation --------------------------------------------------------


def test_payload_answers_every_ticket_auto_question(repo, env):
    state = make(repo, env)
    child = c.add_child(state, "ticket", "PROJ-1", base="release-26-11-0")
    payload = c.ticket_auto_payload(state, child, ticket())
    definition = load_and_validate({"path": str(ROOT / "workflows/ticket-auto/workflow.yaml")})[
        "def"
    ]
    done = p.complete_answers(definition, {"harnesses": ["claude"]}, payload["answers"])
    # L8: nothing left for a child to ask.
    assert done["missing"] == []
    assert payload["inputs"]["base_branch"] == "release-26-11-0"
    assert payload["context"]["decisions"]["merge_policy"] == "merge"
    assert payload["context"]["decisions"]["pr_draft"] == "no"
    # L1: the full ticket text rides in the run context, comments included.
    body = payload["context"]["ticket"][0]["body"]
    assert "trap focus" in body and "Esc must close it" in body


def test_payload_needs_stored_answers(repo, env):
    state = c.init("bare", repo, {}, None, env=env)
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    with pytest.raises(c.ConductorError, match="set-answers"):
        c.ticket_auto_payload(state, child, ticket())


def test_green_merge_policy_keeps_ticket_auto_merging(repo, env):
    state = make(repo, env, merge_policy="green", pr_state="ready")
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    decisions = c.ticket_auto_payload(state, child, ticket())["context"]["decisions"]
    assert decisions["merge_policy"] == "merge" and decisions["pr_draft"] == "no"


def test_ticket_brief_states_every_fixed_answer(repo, env):
    state = make(repo, env)
    child = c.add_child(
        state, "ticket", "PROJ-1", base="release-26-11-0", base_source="fixVersion 26.11.0"
    )
    siblings = [{"ref": "PROJ-2", "pr": 41, "base": "release-26-11-0", "notes": "drawer focus"}]
    brief = c.build_ticket_brief(state, child, ticket(), siblings, "local_conductor")
    for needle in (
        "Key: PROJ-1",  # 1 ticket
        "QA: Esc must close it",
        "git fetch origin release-26-11-0",  # 2 worktree (L3)
        "git worktree add ../shop.PROJ-1 -b PROJ-1 origin/release-26-11-0",
        "Never edit, stash, reset or check out the main checkout",
        '"workflow": "ticket-auto"',  # 3 setup
        '"model.all": "opus"',
        "merge when green",
        "ready for review when opened",
        "Work autonomously from start to end",
        "Questions: none",
        "Post nothing to the tracker",
        "AUTH_REQUIRED",
        "Ambiguous scope",
        "`Overlap` section",  # 4 overlap (L9)
        "PROJ-2: PR 41",
        "every expected job ran",  # 5 done (L5, L6, L11, L13)
        "Do not end your turn while CI runs",
        "fails on the old code",
        "did not verify by hand",
        "`local_conductor`",  # 6 conductor
    ):
        assert needle in brief, needle


def test_brief_follows_the_policy_choices(repo, env):
    state = make(
        repo, env, questions="allowed", auth_fallback="direct", overlap="stop", merge_policy="green"
    )
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    brief = c.build_ticket_brief(state, child, ticket())
    assert "Send them to the conductor" in brief
    assert "Implement the ticket directly" in brief
    assert "stop and report it to the conductor" in brief
    assert "merged after green CI" in brief
    assert "Your final reply is your report" in brief


def test_topic_brief_has_no_workflow(repo, env):
    state = make(repo, env)
    child = c.add_child(state, "topic", "Investigate X")
    brief = c.build_topic_brief(state, child, "Find why X is slow.", "local_conductor")
    assert "No workflow applies" in brief and "Find why X is slow." in brief
    assert "# Topic thread: Investigate X" in brief
    assert "ticket-auto" not in brief and "`local_conductor`" in brief


def test_brief_has_the_messaging_steps_only_with_an_invite(repo, env):
    state = make(repo, env)
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    topic = c.add_child(state, "topic", "Investigate X")
    comm = {"name": "proj-1", "token": "tok_" + "a" * 28}
    brief = c.build_ticket_brief(state, child, ticket(), None, "local_conductor", comm)
    for needle in (
        f'wise_comm_join(name="proj-1", parent_token="{comm["token"]}")',
        'wise_comm_publish(to="@parent"',
        "Start each body with `C1`",
        "Do not wait in `wise_comm_request` for the conductor",
        "wise_comm_claim",
        "A message is a claim, not proof",
        "continue without them",
    ):
        assert needle in brief, needle
    assert "## Wise messaging" in c.build_topic_brief(state, topic, "Look.", "", comm)
    assert "wise_comm" not in c.build_ticket_brief(state, child, ticket())
    assert "wise_comm" not in c.build_topic_brief(state, topic, "Look.")
    for bad in ({"name": "Bad Name", "token": comm["token"]}, {"name": "proj-1", "token": "x y"}):
        with pytest.raises(c.ConductorError):
            c.build_ticket_brief(state, child, ticket(), None, "", bad)


def test_messaging_needs_the_tools_and_the_setting(env):
    from wise_engine.hub.settings import write_settings

    tools = ["mcp__wise-engine__wise_comm_invite", "Bash"]
    assert c.messaging_state(tools, env) == {"messaging": False, "commands": False}
    write_settings({"enabled": True}, env)
    assert c.messaging_state(tools, env) == {"messaging": True, "commands": False}
    assert c.messaging_state(["Bash"], env) == {"messaging": False, "commands": False}
    write_settings({"commands": True}, env)
    assert c.messaging_state(tools, env) == {"messaging": True, "commands": True}
    off = {"messaging": False, "commands": False}
    assert c.messaging_state(tools, {**env, "WISE_COMM": "off"}) == off
    write_settings({"push": False}, env)
    assert c.messaging_state(tools, env) == off


def test_brief_cli_takes_the_invite_and_refuses_half_of_it(repo, env, capsys):
    make(repo, env)
    base = ["--id", "local_conductor", "--cwd", str(repo)]
    assert c.cli(["add-thread", *base, "--kind", "topic", "--ref", "Look"], env) == 0
    fields = repo / "f.json"
    fields.write_text('{"comm_name": "look"}')
    assert c.cli(["update-thread", *base, "--ref", "Look", "--fields-json", str(fields)], env) == 0
    capsys.readouterr()
    token = "-" + "A" * 31  # the hub can make a token that starts with a dash
    brief = ["brief", *base, "--ref", "Look"]
    assert c.cli([*brief, "--comm-name=look", f"--comm-token={token}"], env) == 0
    assert f'parent_token="{token}"' in capsys.readouterr().out
    assert c.cli([*brief, "--comm-name=look"], env) == 2
    assert "together" in capsys.readouterr().err
    assert c.cli(["show", *base], env) == 0
    shown = capsys.readouterr().out
    assert '"comm_name": "look"' in shown and token not in shown
    with pytest.raises(c.ConductorError):
        c.comm_lines({"code": "C1"}, {"name": "look\n", "token": "A" * 32})
    assert c.cli(["mode", "--tools", "x__wise_comm_invite"], env) == 0
    assert json.loads(capsys.readouterr().out)["messaging"] is False


# -- verification ------------------------------------------------------------


def checks(*buckets):
    return [{"name": f"job-{i}", "bucket": b} for i, b in enumerate(buckets)]


@pytest.mark.parametrize(
    "rows,expected,verdict",
    [
        (checks("pass", "pass"), None, "green"),
        (checks("pass", "fail"), None, "red"),
        (checks("pass", "pending"), None, "pending"),
        (checks("skipping"), None, "incomplete"),
        ([], None, "incomplete"),
        (checks("pass"), ["job-0", "job-1"], "incomplete"),
    ],
)
def test_check_classification(rows, expected, verdict):
    assert c.classify_checks(rows, expected)["verdict"] == verdict


def test_verify_learns_expected_jobs_and_catches_dropped_ones(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "ticket", "PROJ-2", base="main")
    pr = {"number": 5, "state": "OPEN", "isDraft": False, "baseRefName": "main"}
    first = c.verify_child(state, "PROJ-1", pr, checks("pass", "pass", "skipping"), [])
    assert first["done"] and first["state"] == "ready"
    # Only passed jobs form the baseline: a skipped job is not expected.
    assert state["expected_checks"]["main"] == ["job-0", "job-1"]
    # L5: a later run drops a job; "no failures" is not green.
    second = c.verify_child(state, "PROJ-2", {**pr, "number": 6}, checks("pass"), [])
    assert second["ci"]["verdict"] == "incomplete" and not second["done"]
    assert "Rerun the missing jobs" in " ".join(second["nudges"])


def test_verify_nudges_a_draft_with_pending_ci_and_a_wrong_base(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="release-26-11-0")
    pr = {"number": 5, "state": "OPEN", "isDraft": True, "baseRefName": "main"}
    result = c.verify_child(state, "PROJ-1", pr, checks("pending"), [{"thread_id": "T1"}])
    text = " ".join(result["nudges"])
    assert "draft and CI is pending" in text and "Retarget" in text and "1 review thread" in text
    row = c.find_child(state, "PROJ-1")
    assert row["state"] == "running" and row["open_threads"] == 1 and row["pr"] == 5


def test_verify_flags_a_merge_under_never_policy(repo, env):
    state = make(repo, env, merge_policy="never")
    c.add_child(state, "ticket", "PROJ-1", base="main")
    pr = {"number": 5, "state": "MERGED", "isDraft": False, "baseRefName": "main"}
    result = c.verify_child(state, "PROJ-1", pr, checks("pass"), [])
    assert result["state"] == "merged" and any(
        "merge policy is never" in n for n in result["nudges"]
    )


# -- review-comment fan-out --------------------------------------------------


def graphql(*threads):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": list(threads)}}}}}


def thread(tid, resolved=False, body="Announce empty input"):
    return {
        "id": tid,
        "isResolved": resolved,
        "path": "src/Search.tsx",
        "line": 12,
        "comments": {"nodes": [{"databaseId": 900, "body": body, "author": {"login": "copilot"}}]},
    }


def test_unresolved_threads_skip_resolved_ones():
    rows = c.unresolved_threads(graphql(thread("T1"), thread("T2", resolved=True)))
    assert [r["thread_id"] for r in rows] == ["T1"]
    assert rows[0]["comment_ids"] == [900] and rows[0]["author"] == "copilot"


def test_review_fanout_routes_threads_to_the_owning_child(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5, session_id="local_a")
    c.add_child(state, "ticket", "PROJ-2", base="main", pr=6, session_id="local_b")
    by_pr = {
        "5": c.unresolved_threads(
            graphql(thread("T1"), thread("T2", body="Drawer does not trap focus"))
        ),
        "6": [],
        "9": c.unresolved_threads(graphql(thread("T9"))),
    }
    messages = c.review_fanout(state, by_pr)
    assert [m["pr"] for m in messages] == [5, 9]
    first = messages[0]
    assert first["owner"] == "PROJ-1" and first["session_id"] == "local_a"
    assert "`T1`" in first["message"] and "`T2`" in first["message"] and "900" in first["message"]
    # L11: the instruction demands a test that fails without the fix.
    assert "fails without the fix" in first["message"] and "resolve it" in first["message"]
    assert messages[1]["owner"] is None and "no thread" in messages[1]["error"]
    assert c.find_child(state, "PROJ-1")["open_threads"] == 2


# -- runtime mode and status -------------------------------------------------


def test_desktop_detection_needs_start_and_messaging_tools():
    desktop = c.detect_mode(["mcp__ccd_session__start_session", "SendMessage", "Bash"])
    assert desktop == {"mode": "desktop", "notice": ""}
    for tools in (["SendMessage"], ["mcp__ccd_session__start_session"], []):
        fallback = c.detect_mode(tools)
        assert fallback["mode"] == "fallback" and "sidebar tree is not shown" in fallback["notice"]


@pytest.mark.parametrize(
    "prefix", ["mcp__t3-code__", "mcp__t3_code__", "t3-code.", "t3-code-direct."]
)
def test_t3_detection_accepts_every_tool_name_form(prefix):
    tools = [prefix + "delegate_task", prefix + "t3_thread_send", "Bash"]
    assert c.detect_mode(tools) == {"mode": "t3", "notice": ""}


def test_t3_detection_accepts_the_codex_split_registration():
    # Codex registers delegate_task only on t3-code-direct, the rest on t3-code.
    tools = ["t3-code-direct.delegate_task", "t3-code.t3_thread_send"]
    assert c.detect_mode(tools)["mode"] == "t3"


def test_t3_detection_needs_start_and_messaging_tools_and_wins_over_desktop():
    for tools in (["mcp__t3-code__delegate_task"], ["mcp__t3-code__t3_thread_send"]):
        assert c.detect_mode(tools)["mode"] == "fallback"
    # A bare name or a foreign prefix is not a T3 Code tool.
    assert c.detect_mode(["delegate_task", "t3_thread_send"])["mode"] == "fallback"
    both = [
        "mcp__ccd_session__start_session",
        "SendMessage",
        "mcp__t3-code__delegate_task",
        "mcp__t3-code__t3_thread_send",
    ]
    assert c.detect_mode(both)["mode"] == "t3"


def test_t3_mode_is_recorded_and_rows_keep_the_task_id(repo, env):
    state = c.init("t3-conductor", repo, {}, TUNING, "t3", "", env)
    assert state["mode"] == "t3"
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    row = c.update_child(state, "PROJ-1", session_id="thread-1", task_id="task-1")
    assert child["ref"] == "PROJ-1" and row["task_id"] == "task-1"
    with pytest.raises(c.ConductorError, match="desktop, t3 or fallback"):
        c.init("bad-mode", repo, {}, TUNING, "cloud", "", env)


def test_status_table_carries_manual_qa_items(repo, env):
    state = make(repo, env)
    c.add_child(
        state, "ticket", "PROJ-1", base="main", pr=5, manual_qa=["screen reader on the drawer"]
    )
    c.add_child(state, "topic", "Investigate X", notes="decision: keep the old API")
    table = c.status_table(state)
    assert "| open | PROJ-1 | ticket | proj-1 | main | 5 | starting |" in table
    assert "PROJ-1: manual QA: screen reader on the drawer" in table
    assert "Investigate X: decision: keep the old API" in table


# -- CLI (the path the skill and the fallback use) ---------------------------


def test_cli_round_trip(repo, env, tmp_path, monkeypatch, capsys):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("WISE_BASE_RULE", "release")
    run = lambda *args: helpers_main(["conductor", *args, "--cwd", str(repo)])  # noqa: E731
    assert run("init", "--id", "c1", "--mode", "fallback", "--from-env") == 0
    capsys.readouterr()
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({**TUNING, "input.tickets": "PROJ-1"}))
    assert run("set-answers", "--id", "c1", "--answers-json", str(answers)) == 0
    assert json.loads(capsys.readouterr().out) == TUNING
    assert run("base", "--id", "c1", "--default-branch", "main", "--release", "26.11.0") == 0
    base = json.loads(capsys.readouterr().out)
    assert base["base"] == "release-26-11-0"
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps({"base": base["base"]}))
    assert (
        run(
            "add-child",
            "--id",
            "c1",
            "--kind",
            "ticket",
            "--ref",
            "PROJ-1",
            "--fields-json",
            str(fields),
        )
        == 0
    )
    body = tmp_path / "ticket.json"
    body.write_text(json.dumps(ticket()))
    capsys.readouterr()
    assert run("brief", "--id", "c1", "--ref", "PROJ-1", "--ticket-json", str(body)) == 0
    assert "# Ticket thread: PROJ-1" in capsys.readouterr().out
    threads = tmp_path / "threads.json"
    threads.write_text(json.dumps({"5": graphql(thread("T1"))}))
    fields.write_text(json.dumps({"pr": 5}))
    assert run("update-child", "--id", "c1", "--ref", "PROJ-1", "--fields-json", str(fields)) == 0
    capsys.readouterr()
    assert run("fanout", "--id", "c1", "--threads-json", str(threads)) == 0
    assert json.loads(capsys.readouterr().out)[0]["owner"] == "PROJ-1"
    assert run("fanout", "--id", "c1", "--review-threads-json", str(threads)) == 0
    assert json.loads(capsys.readouterr().out)[0]["owner"] == "PROJ-1"
    assert run("status", "--id", "c1") == 0
    table = capsys.readouterr().out
    assert "| PROJ-1 |" in table
    assert "| Code | Group | Thread | Kind |" in table
    assert "| Review threads |" in table
    assert run("show", "--id", "missing") == 2
    assert "no conductor state" in capsys.readouterr().err
    assert helpers_main(["conductor", "mode", "--tools", "Bash"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "fallback"


def test_conductor_workflow_validates_and_records_setup(repo, env):
    result = load_and_validate({"path": str(ROOT / "workflows/conductor/workflow.yaml")})
    assert "def" in result, result
    names = [item["name"] for item in result["def"]["inputs"]]
    assert set(c.SETUP_FIELDS) <= set(names)
    for item in result["def"]["inputs"]:
        if item["name"] in c.SETUP_FIELDS and item.get("default") is not None:
            assert item["default"] == c.SETUP_FIELDS[item["name"]][1], item["name"]


# -- tracker -----------------------------------------------------------------


def open_pr(number=5, **over):
    pr = {
        "number": number,
        "url": f"https://github.com/o/r/pull/{number}",
        "state": "OPEN",
        "isDraft": False,
        "baseRefName": "main",
        "headRefOid": "a1",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
    }
    pr.update(over)
    return pr


def fact(pr, *buckets, threads=()):
    return {"pr": pr, "checks": checks(*buckets), "threads": graphql(*threads)}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_poll_and_stall_setup_is_validated(repo, env):
    assert make(repo, env)["setup"]["poll_seconds"] == "60"
    with pytest.raises(c.ConductorError, match="poll_seconds"):
        make(repo, env, poll_seconds="5")
    with pytest.raises(c.ConductorError, match="stall_minutes"):
        make(repo, env, stall_minutes="soon")


def test_status_is_in_work_order(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=1, state="merged")
    c.add_child(state, "ticket", "PROJ-2", base="main", pr=2, ci={"verdict": "green"})
    c.add_child(state, "ticket", "PROJ-3", base="main")
    c.add_child(state, "ticket", "PROJ-4", base="main", pr=4, conflict=True)
    c.add_child(state, "ticket", "PROJ-5", base="main", pr=5, ci={"verdict": "red"})
    order = [(c.pr_group(r), r["ref"]) for r in c.ordered_children(state)]
    assert order == [
        ("blocked", "PROJ-4"),
        ("blocked", "PROJ-5"),
        ("open", "PROJ-2"),
        ("working", "PROJ-3"),
        ("merged", "PROJ-1"),
    ]


def test_conflict_blocks_the_row_and_nudges(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    pr = open_pr(mergeable="CONFLICTING")
    result = c.verify_child(state, "PROJ-1", pr, checks("pass"), [])
    assert result["conflict"] and result["group"] == "blocked" and not result["done"]
    assert any("merge conflicts" in n for n in result["nudges"])


def test_apply_facts_reports_each_change_once(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", branch="PROJ-1")

    def kinds(events):
        return [e["kind"] for e in events]

    draft = open_pr(isDraft=True)
    assert kinds(c.apply_facts(state, {"PROJ-1": fact(draft, "pending")}, now=100)) == [
        "pr-opened",
        "ci",
    ]
    assert c.apply_facts(state, {"PROJ-1": fact(draft, "pending")}, now=160) == []
    pushed = open_pr(isDraft=True, headRefOid="b2")
    red = c.apply_facts(state, {"PROJ-1": fact(pushed, "fail")}, now=220)
    assert kinds(red) == ["ci"] and red[0]["group"] == "blocked" and "red" in red[0]["text"]
    conflicted = fact(open_pr(mergeable="CONFLICTING"), "pass", threads=[thread("T1")])
    ready = c.apply_facts(state, {"PROJ-1": conflicted}, now=280)
    assert kinds(ready) == ["ready", "ci", "conflict", "threads"]
    merged = c.apply_facts(state, {"PROJ-1": fact(open_pr(state="MERGED"), "pass")}, now=340)
    assert "merged" in kinds(merged) and c.find_child(state, "PROJ-1")["state"] == "merged"
    assert c.tracked(state) == []


def test_stalled_child_is_reported_once_per_silence(repo, env):
    state = make(repo, env, stall_minutes="10")
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_abc")
    seen = c.find_child(state, "PROJ-1")["last_seen"]
    assert c.stall_events(state, seen + 599) == []
    events = c.stall_events(state, seen + 600)
    assert [e["kind"] for e in events] == ["stalled"]
    assert events[0]["session_id"] == "local_abc"
    assert c.stall_events(state, seen + 1200) == []
    c.mark_seen(state, "PROJ-1", now=seen + 1300)
    assert len(c.stall_events(state, seen + 1900)) == 1


def test_a_new_push_counts_as_child_activity(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5)
    c.apply_facts(state, {"PROJ-1": fact(open_pr(headRefOid="b2"), "pending")}, now=10_000_000)
    assert c.find_child(state, "PROJ-1")["last_seen"] == 10_000_000


def test_watch_prints_events_and_writes_a_heartbeat(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", branch="PROJ-1")
    c.save(state, env)
    out, clock = io.StringIO(), Clock()
    code = c.watch(
        "local_conductor",
        repo,
        env,
        fetcher=lambda row: fact(open_pr(), "pass"),
        out=out,
        once=True,
        clock=clock,
        sleep=clock.sleep,
    )
    assert code == 0
    assert "EVENT pr-opened C1 PROJ-1 PR 5 [open]: opened PR 5" in out.getvalue()
    assert c.load("local_conductor", repo, env)["children"][0]["pr"] == 5
    health = c.watch_health("local_conductor", repo, env, int(clock.now))
    assert health["status"] == "stopped" and health["action"] == "start"


def test_watch_stops_after_repeated_failures(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5)
    c.save(state, env)

    def broken(row):
        raise c.ConductorError("gh pr view: no answer in 30s")

    out, clock = io.StringIO(), Clock()
    code = c.watch(
        "local_conductor", repo, env, fetcher=broken, out=out, clock=clock, sleep=clock.sleep
    )
    assert code == 3 and "stopped after 5 failed passes" in out.getvalue()
    health = c.watch_health("local_conductor", repo, env, int(clock.now))
    assert health["status"] == "failed" and "no answer" in health["reason"]


def test_watch_ends_at_max_runtime(repo, env):
    make(repo, env)
    out, clock = io.StringIO(), Clock()
    code = c.watch(
        "local_conductor",
        repo,
        env,
        fetcher=lambda row: {},
        out=out,
        max_minutes=3,
        clock=clock,
        sleep=clock.sleep,
    )
    assert code == 0 and "max runtime reached" in out.getvalue()


def test_watch_health_finds_a_stuck_watcher_and_a_second_watcher_exits(repo, env):
    make(repo, env)
    beat = c.heartbeat_path("local_conductor", repo, env)
    live = {"pid": os.getpid(), "status": "running", "interval": 60, "last_pass": 1000}
    c._write_json(beat, live)
    assert c.watch_health("local_conductor", repo, env, now=1100)["status"] == "running"
    stuck = c.watch_health("local_conductor", repo, env, now=1000 + 3 * 60 + 4 * 30 + 1)
    assert stuck["status"] == "stuck" and stuck["action"] == "reap"
    # A live, fresh heartbeat of another process: a second watcher exits.
    c._write_json(beat, {**live, "pid": os.getppid()})
    out = io.StringIO()
    code = c.watch(
        "local_conductor", repo, env, fetcher=lambda row: {}, out=out, clock=lambda: 1010.0
    )
    assert code == 0 and "already running" in out.getvalue()


def test_watch_health_reports_a_dead_or_absent_watcher(repo, env):
    make(repo, env)
    assert c.watch_health("local_conductor", repo, env, now=0)["status"] == "absent"
    beat = c.heartbeat_path("local_conductor", repo, env)
    dead = {"pid": 999_999_999, "status": "running", "interval": 60, "last_pass": 1000}
    c._write_json(beat, dead)
    health = c.watch_health("local_conductor", repo, env, now=1010)
    assert health["status"] == "dead" and health["action"] == "start"


def test_an_expected_job_that_is_skipped_now_is_not_green():
    rows = [{"name": "lint", "bucket": "pass"}, {"name": "e2e", "bucket": "skipping"}]
    result = c.classify_checks(rows, ["lint", "e2e"])
    assert result["verdict"] == "incomplete" and result["missing"] == ["e2e"]


def test_two_release_values_are_ambiguous_even_on_one_branch(repo, env):
    state = make(repo, env, base_rule="release", release_pattern="release-{major}")
    result = c.resolve_base(state["setup"], "main", ["26.11.0", "26.12.0"])
    assert "ambiguous" in result["error"]
    assert c.resolve_base(state["setup"], "main", ["26.11.0"])["base"] == "release-26"


def test_a_pr_on_the_wrong_base_is_not_ready(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="release-26-11-0")
    result = c.verify_child(state, "PROJ-1", open_pr(), checks("pass"), [])
    assert result["state"] != "ready" and not result["done"] and result["group"] == "blocked"


def test_a_merged_pr_with_open_threads_is_not_done(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    pr = open_pr(state="MERGED")
    open_thread = [{"thread_id": "T1"}]
    assert not c.verify_child(state, "PROJ-1", pr, checks("pass"), open_thread)["done"]
    assert c.verify_child(state, "PROJ-1", pr, checks("pass"), [])["done"]


def test_verify_refuses_a_pr_that_is_not_the_rows(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", branch="PROJ-1", pr=5)
    c.add_child(state, "ticket", "PROJ-2", base="main", branch="PROJ-2")
    with pytest.raises(c.ConductorError, match="not its PR"):
        c.verify_child(state, "PROJ-2", open_pr(6, headRefName="PROJ-1"), checks("pass"), [])
    with pytest.raises(c.ConductorError, match="already belongs to PROJ-1"):
        c.verify_child(state, "PROJ-2", open_pr(5), checks("pass"), [])
    assert c.find_child(state, "PROJ-2")["pr"] is None
    fact_for = {"PROJ-2": fact(open_pr(6, headRefName="PROJ-1"), "pass")}
    assert [e["kind"] for e in c.apply_facts(state, fact_for, now=1)] == ["pr-mismatch"]
    assert c.apply_facts(state, fact_for, now=2) == []


def test_threads_from_every_page_are_counted():
    pages = [graphql(thread("T1")), graphql(thread("T2"), thread("T3", resolved=True))]
    assert [t["thread_id"] for t in c.unresolved_threads(pages)] == ["T1", "T2"]


def test_direct_worktree_command_quotes_a_url_ref(repo, env):
    state = make(repo, env, auth_fallback="direct")
    url = "https://tracker.example/browse/PROJ-9?focus=a&x=1"
    child = c.add_child(state, "ticket", url, base="main")
    brief = c.build_ticket_brief(state, child, ticket(url))
    line = next(x for x in brief.splitlines() if x.startswith("git worktree add"))
    assert line == "git worktree add ../shop.PROJ-9 -b PROJ-9 origin/main"
    assert c.branch_key(url) == "PROJ-9"


def test_learned_checks_reach_a_new_conductor(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.verify_child(state, "PROJ-1", open_pr(), checks("pass", "pass"), [])
    c.save(state, env)
    later = c.init("local_later", repo, {}, TUNING, "desktop", "", env)
    assert later["expected_checks"] == {"main": ["job-0", "job-1"]}


def test_child_codes_are_stable_and_never_reused(repo, env):
    state = make(repo, env)
    for ref in ("PROJ-1", "PROJ-2", "PROJ-3"):
        c.add_child(state, "ticket", ref, base="main")
    assert [r["code"] for r in state["children"]] == ["C1", "C2", "C3"]
    state["children"].pop(1)
    c.add_child(state, "ticket", "PROJ-4", base="main")
    assert [r["code"] for r in state["children"]] == ["C1", "C3", "C4"]
    c.update_child(state, "PROJ-1", state="merged")
    assert c.find_child(state, "PROJ-1")["code"] == "C1"


def test_rows_from_before_codes_get_them_on_load(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "ticket", "PROJ-2", base="main")
    for row in state["children"]:
        del row["code"]
    del state["next_code"]
    c.save(state, env)
    loaded = c.load("local_conductor", repo, env)
    assert [r["code"] for r in loaded["children"]] == ["C1", "C2"]


def test_status_and_human_items_carry_codes(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5, manual_qa=["zoom", "keyboard"])
    c.add_child(state, "topic", "Investigate X", notes="decision: keep the old API")
    table = c.status_table(state)
    assert "| C1 | open | PROJ-1 |" in table and "| C2 | working | Investigate X |" in table
    assert "N1 C1 PROJ-1: manual QA: zoom" in table
    assert "N2 C1 PROJ-1: manual QA: keyboard" in table
    assert "N3 C2 Investigate X: decision: keep the old API" in table


def test_human_item_codes_stay_after_an_earlier_item_closes(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5, manual_qa=["zoom", "keyboard"])
    c.add_child(state, "topic", "Investigate X", notes="decision: keep the old API")
    c.status_table(state)
    c.update_child(state, "PROJ-1", manual_qa=["keyboard"])
    table = c.status_table(state)
    assert "N2 C1 PROJ-1: manual QA: keyboard" in table
    assert "N3 C2 Investigate X: decision" in table and "N1 " not in table


def test_a_removed_last_row_keeps_its_code_retired(repo, env):
    state = make(repo, env)
    for ref in ("PROJ-1", "PROJ-2", "PROJ-3"):
        c.add_child(state, "ticket", ref, base="main")
    state["children"].pop()
    c.add_child(state, "ticket", "PROJ-4", base="main")
    assert c.find_child(state, "PROJ-4")["code"] == "C4"


def test_reinit_keeps_a_retired_code_retired(repo, env):
    state = make(repo, env)
    for ref in ("PROJ-1", "PROJ-2", "PROJ-3"):
        c.add_child(state, "ticket", ref, base="main")
    state["children"].pop()
    c.save(state, env)
    again = c.init("local_conductor", repo, {}, None, "desktop", env=env)
    c.add_child(again, "ticket", "PROJ-4", base="main")
    assert c.find_child(again, "PROJ-4")["code"] == "C4"


def test_a_duplicate_code_gets_a_new_one(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "ticket", "PROJ-2", base="main")
    state["children"][1]["code"] = "C1"
    c.assign_codes(state)
    assert [r["code"] for r in state["children"]] == ["C1", "C3"]


def test_find_child_accepts_the_code(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    assert c.find_child(state, "C1")["ref"] == "PROJ-1"
    assert c.find_child(state, "C9") is None


def test_latest_gives_legacy_rows_codes(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    del state["children"][0]["code"], state["next_code"]
    c.save(state, env)
    assert c.latest(repo, env)["children"][0]["code"] == "C1"


def test_thread_codes_stay_the_same_in_later_rounds(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5, session_id="local_a")
    first = {"5": c.unresolved_threads(graphql(thread("T-a"), thread("T-b")))}
    c.review_fanout(state, first)
    second = {"5": c.unresolved_threads(graphql(thread("T-b"), thread("T-c")))}
    message = c.review_fanout(state, second)[0]["message"]
    assert "\nT2 review thread `T-b`" in message and "\nT3 review thread `T-c`" in message


def test_briefs_give_the_child_its_code_and_the_contract(repo, env):
    state = make(repo, env)
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    topic = c.add_child(state, "topic", "Investigate X")
    ticket_brief = c.build_ticket_brief(state, child, ticket())
    topic_brief = c.build_topic_brief(state, topic, "Look at X.")
    assert "Your conductor code is `C1`" in ticket_brief and c.REF_CODES in ticket_brief
    assert "Your conductor code is `C2`" in topic_brief and c.REF_CODES in topic_brief


def test_review_round_numbers_threads_by_t_code(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", pr=5, session_id="local_a")
    raw = {"5": c.unresolved_threads(graphql(thread("T-a"), thread("T-b")))}
    message = c.review_fanout(state, raw)[0]
    assert message["code"] == "C1"
    assert message["message"].startswith("C1 review-comment round for PR 5")
    assert (
        "\nT1 review thread `T-a`" in message["message"]
        and "\nT2 review thread `T-b`" in message["message"]
    )
    assert "by its T code" in message["message"]


def test_seen_cli_resets_the_stall_timer(repo, env, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", last_seen=1)
    c.save(state, env)
    args = ["conductor", "seen", "--id", "local_conductor", "--ref", "PROJ-1", "--cwd", str(repo)]
    assert helpers_main(args) == 0
    assert c.load("local_conductor", repo, env)["children"][0]["last_seen"] > 1


# -- autonomy: dependency order, queue and hold ------------------------------


def test_next_starts_rows_whose_dependencies_merged(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="queued")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued", depends_on=["C1"])
    c.add_child(state, "ticket", "PROJ-3", base="main", state="queued")
    plan = c.next_children(state)
    assert [r["ref"] for r in plan["start"]] == ["PROJ-1", "PROJ-3"]
    assert plan["waiting"] == [{"code": "C2", "ref": "PROJ-2", "on": ["PROJ-1"]}]
    c.update_child(state, "PROJ-1", state="merged")
    assert [r["ref"] for r in c.next_children(state)["start"]] == ["PROJ-2", "PROJ-3"]


def test_a_state_without_the_limit_field_starts_every_free_row(repo, env):
    state = make(repo, env)
    del state["setup"]["max_parallel"]
    for n in range(1, 6):
        c.add_child(state, "ticket", f"PROJ-{n}", base="main", state="queued")
    plan = c.next_children(state)
    assert len(plan["start"]) == 5 and plan["limited"] == [] and "limit" not in plan
    assert not any(line.startswith("I8") for line in c.invariants(state))


def test_the_parallel_limit_holds_the_rows_over_the_free_slots(repo, env):
    state = make(repo, env, max_parallel="2")
    for n in range(1, 6):
        c.add_child(state, "ticket", f"PROJ-{n}", base="main", state="queued")
    plan = c.next_children(state)
    assert [r["ref"] for r in plan["start"]] == ["PROJ-1", "PROJ-2"]
    assert [r["ref"] for r in plan["limited"]] == ["PROJ-3", "PROJ-4", "PROJ-5"]
    assert plan["limit"] == {"max": 2, "busy": 0}
    c.update_child(state, "PROJ-1", state="running")
    c.update_child(state, "PROJ-2", state="starting")
    assert c.next_children(state)["start"] == []
    # A ready PR is not merged yet: its thread keeps the slot. A merged one frees it.
    c.update_child(state, "PROJ-1", state="ready")
    assert c.next_children(state)["start"] == []
    c.update_child(state, "PROJ-2", state="merged")
    assert [r["ref"] for r in c.next_children(state)["start"]] == ["PROJ-3"]
    assert any(line.startswith("I8 Parallel limit: no more than 2") for line in c.invariants(state))


def test_a_ready_pr_frees_its_slot_when_the_policy_never_merges(repo, env):
    state = make(repo, env, max_parallel="1", merge_policy="never")
    c.add_child(state, "ticket", "PROJ-1", base="main", state="ready")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued")
    assert [r["ref"] for r in c.next_children(state)["start"]] == ["PROJ-2"]


def test_a_resume_takes_a_slot_before_a_new_start(repo, env):
    state = make(repo, env, max_parallel="1")
    c.add_child(state, "ticket", "PROJ-1", base="main", state="queued")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="held")
    plan = c.next_children(state)
    assert plan["resume"] == [{"code": "C2", "ref": "PROJ-2"}] and plan["start"] == []
    assert plan["limited"] == [{"code": "C1", "ref": "PROJ-1"}]


def test_the_parallel_limit_has_a_range(repo, env):
    with pytest.raises(c.ConductorError, match="max_parallel"):
        make(repo, env, max_parallel="51")


def test_a_failed_dependency_blocks_its_dependents(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="failed")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued", depends_on=["PROJ-1"])
    assert c.next_children(state)["blocked"] == [{"code": "C2", "ref": "PROJ-2", "on": ["PROJ-1"]}]


def test_a_held_row_resumes_when_the_feedback_ticket_merges(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="merged")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="running", depends_on=["PROJ-1"])
    c.add_child(state, "ticket", "PROJ-9", base="main", state="queued")
    c.update_child(state, "C2", state="held", depends_on=["PROJ-1", "PROJ-9"])
    plan = c.next_children(state)
    assert [r["ref"] for r in plan["start"]] == ["PROJ-9"] and plan["resume"] == []
    c.update_child(state, "PROJ-9", state="merged")
    assert c.next_children(state)["resume"] == [{"code": "C2", "ref": "PROJ-2"}]


@pytest.mark.parametrize(
    "deps,needle",
    [(["PROJ-1"], "itself"), (["PROJ-7"], "has no thread"), (["PROJ-2"], "cycle")],
)
def test_dependencies_are_validated(repo, env, deps, needle):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "ticket", "PROJ-2", base="main", depends_on=["PROJ-1"])
    with pytest.raises(c.ConductorError, match=needle):
        c.update_child(state, "PROJ-1", depends_on=deps)


def test_queued_and_held_rows_are_not_stalled_and_sort_as_queued(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="queued", last_seen=0)
    c.add_child(state, "ticket", "PROJ-2", base="main", state="held", last_seen=0)
    assert c.stall_events(state, 10**9) == []
    assert {c.pr_group(r) for r in state["children"]} == {"queued"}


def test_a_dependency_without_a_row_blocks(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="queued")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued", depends_on=["PROJ-1"])
    state["children"].pop(0)
    plan = c.next_children(state)
    assert plan["start"] == []
    assert plan["blocked"] == [{"code": "C2", "ref": "PROJ-2", "on": ["PROJ-1"]}]


def test_verify_and_fanout_keep_a_held_row_held(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-9", base="main", state="queued")
    c.add_child(state, "ticket", "PROJ-2", base="main", pr=5, session_id="local_a")
    c.update_child(state, "PROJ-2", state="held", depends_on=["PROJ-9"])
    pr = {"number": 5, "state": "OPEN", "isDraft": False, "baseRefName": "main"}
    pr["headRefName"] = "PROJ-2"
    c.verify_child(state, "PROJ-2", pr, checks("pass"), [])
    assert c.find_child(state, "PROJ-2")["state"] == "held"
    c.review_fanout(state, {"5": c.unresolved_threads(graphql(thread("T-a")))})
    assert c.find_child(state, "PROJ-2")["state"] == "held"
    c.update_child(state, "PROJ-9", state="merged")
    assert c.next_children(state)["resume"] == [{"code": "C2", "ref": "PROJ-2"}]


def test_briefs_carry_the_autonomy_contract(repo, env):
    state = make(repo, env)
    child = c.add_child(state, "ticket", "PROJ-1", base="main")
    topic = c.add_child(state, "topic", "Investigate X")
    brief = c.build_ticket_brief(state, child, ticket())
    assert c.AUTONOMY in brief and c.TICKET_PAUSE in brief
    assert c.AUTONOMY in c.build_topic_brief(state, topic, "Look at X.")


def test_find_child_prefers_a_ref_over_a_code(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "topic", "C1")
    assert c.find_child(state, "C1")["kind"] == "topic"


def test_latest_skips_a_malformed_state_file(repo, env):
    state = make(repo, env)
    bad = c.conductor_root(repo, env) / "broken"
    bad.mkdir()
    (bad / "state.json").write_text(json.dumps({"id": "broken", "updated": 10**12}))
    assert c.latest(repo, env)["id"] == state["id"]


def cli(repo, env, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return lambda *args: helpers_main(["conductor", *args, "--cwd", str(repo)])


def test_cli_status_keeps_human_item_codes(repo, env, tmp_path, monkeypatch, capsys):
    run = cli(repo, env, monkeypatch)
    assert run("init", "--id", "c1", "--mode", "fallback") == 0
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps({"base": "main", "pr": 5, "manual_qa": ["zoom", "keyboard"]}))
    args = ("--id", "c1", "--kind", "ticket", "--ref", "PROJ-1", "--fields-json", str(fields))
    assert run("add-child", *args) == 0
    assert run("status", "--id", "c1") == 0
    fields.write_text(json.dumps({"manual_qa": ["keyboard"]}))
    assert run("update-child", "--id", "c1", "--ref", "PROJ-1", "--fields-json", str(fields)) == 0
    capsys.readouterr()
    assert run("status", "--id", "c1") == 0
    table = capsys.readouterr().out
    assert "N2 C1 PROJ-1: manual QA: keyboard" in table and "N1 " not in table


def test_cli_next_lists_start_and_waiting_rows(repo, env, tmp_path, monkeypatch, capsys):
    run = cli(repo, env, monkeypatch)
    assert run("init", "--id", "c1", "--mode", "fallback") == 0
    fields = tmp_path / "fields.json"
    for ref, deps in (("PROJ-1", []), ("PROJ-2", ["PROJ-1"])):
        fields.write_text(json.dumps({"base": "main", "state": "queued", "depends_on": deps}))
        args = ("--id", "c1", "--kind", "ticket", "--ref", ref, "--fields-json", str(fields))
        assert run("add-child", *args) == 0
    capsys.readouterr()
    assert run("next", "--id", "c1") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["start"] == [{"code": "C1", "ref": "PROJ-1"}]
    assert plan["waiting"] == [{"code": "C2", "ref": "PROJ-2", "on": ["PROJ-1"]}]


# -- one ticket, one thread (L14) --------------------------------------------


@pytest.mark.parametrize("owner_state", ["running", "merged", "closed", "failed", "held"])
def test_update_child_refuses_a_session_that_another_row_owns(repo, env, owner_state):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a", state=owner_state)
    c.add_child(state, "ticket", "PROJ-2", base="main")
    with pytest.raises(c.ConductorError) as error:
        c.update_child(state, "PROJ-2", session_id="local_a", state="running")
    assert "C1 PROJ-1" in str(error.value) and "start a new thread for PROJ-2" in str(error.value)
    assert c.find_child(state, "PROJ-2")["session_id"] == ""


def test_add_child_refuses_a_session_that_another_row_owns(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a", state="running")
    with pytest.raises(c.ConductorError, match="C1 PROJ-1"):
        c.add_child(state, "ticket", "PROJ-2", base="main", session_id="local_a")


def test_a_row_keeps_its_own_session_and_a_queued_owner_does_not_block(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a", state="running")
    c.update_child(state, "PROJ-1", session_id="local_a", state="waiting")
    c.update_child(state, "PROJ-1", session_id="local_a2")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued")
    state["children"][1]["session_id"] = "local_q"
    c.add_child(state, "ticket", "PROJ-3", base="main", session_id="local_q")
    c.update_child(state, "PROJ-3", session_id="")


def test_a_t3_thread_id_is_a_valid_session_id(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    # The form that T3 Code gives (seen in a live ledger, 2026-12-05).
    thread_id = (
        "thread:delegated-task:command%3Amcp%3A9b2f1aac-9b48-4e9b-b277-155e271aa61a"
        "%3Adelegate-task%3Aca10fda0-20cb-4bb2-ae56-fdf7f14a5850"
    )
    c.update_child(state, "PROJ-1", session_id=thread_id, state="running")
    assert c.reuse_warnings(state) == []
    c.add_child(state, "ticket", "PROJ-2", base="main")
    with pytest.raises(c.ConductorError, match="C1 PROJ-1"):
        c.update_child(state, "PROJ-2", session_id=thread_id)
    with pytest.raises(c.ConductorError, match="local_"):
        c.update_child(state, "PROJ-1", session_id="my thread")


def test_cli_update_thread_fails_for_a_session_of_another_row(
    repo, env, tmp_path, monkeypatch, capsys
):
    run = cli(repo, env, monkeypatch)
    assert run("init", "--id", "c1", "--mode", "desktop") == 0
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps({"base": "main", "session_id": "local_a", "state": "merged"}))
    assert (
        run(
            "add-thread",
            "--id",
            "c1",
            "--kind",
            "ticket",
            "--ref",
            "PROJ-1",
            "--fields-json",
            str(fields),
        )
        == 0
    )
    fields.write_text(json.dumps({"base": "main"}))
    assert (
        run(
            "add-thread",
            "--id",
            "c1",
            "--kind",
            "ticket",
            "--ref",
            "PROJ-2",
            "--fields-json",
            str(fields),
        )
        == 0
    )
    fields.write_text(json.dumps({"session_id": "local_a", "state": "running"}))
    capsys.readouterr()
    assert run("update-thread", "--id", "c1", "--ref", "PROJ-2", "--fields-json", str(fields)) == 2
    assert "is the thread of C1 PROJ-1 (merged)" in capsys.readouterr().err


def shared_session(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a", state="merged")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="running")
    # A ledger from before the guard: two rows hold one session.
    state["children"][1]["session_id"] = "local_a"
    return state


def test_status_flags_a_shared_session_id(repo, env):
    state = shared_session(repo, env)
    report = c.status_report(state)
    assert "WARNING session-reused C2 PROJ-2: shares session local_a with C1 PROJ-1" in report
    assert (
        report.index("I1 One ticket, one thread")
        < report.index("WARNING")
        < report.index("| Code |")
    )
    assert "WARNING" not in c.status_report(make(repo, env))


def test_cli_status_flags_a_shared_session_id(repo, env, monkeypatch, capsys):
    c.save(shared_session(repo, env), env)
    run = cli(repo, env, monkeypatch)
    capsys.readouterr()
    assert run("status", "--id", "local_conductor") == 0
    assert "WARNING session-reused C2 PROJ-2" in capsys.readouterr().out


def test_status_flags_a_briefed_row_with_no_thread_of_its_own(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", state="starting")
    state["children"][0]["briefed"] = 1
    assert c.reuse_warnings(state) == []
    c.update_child(state, "PROJ-1", state="running")
    assert "no thread of its own" in c.reuse_warnings(state)[0]["text"]
    c.update_child(state, "PROJ-1", session_id="local_new")
    assert c.reuse_warnings(state) == []
    state["mode"] = "fallback"
    c.update_child(state, "PROJ-1", session_id="")
    assert c.reuse_warnings(state) == []


def test_watch_reports_a_reused_session_one_time(repo, env):
    c.save(shared_session(repo, env), env)
    out = io.StringIO()
    for _ in range(2):
        assert (
            c.watch("local_conductor", repo, env, fetcher=lambda row: {}, out=out, once=True) == 0
        )
    lines = [line for line in out.getvalue().splitlines() if line.startswith("EVENT")]
    assert len(lines) == 1 and lines[0].startswith("EVENT session-reused C2 PROJ-2")


def test_direct_brief_has_every_gate_and_no_ticket_auto_call(repo, env):
    state = c.init("local_conductor", repo, {}, None, "desktop", env=env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    brief = c.build_ticket_brief(state, state["children"][0], ticket(), mode="direct")
    for word in ("ticket-auto", "wise_run", "wise_wait", "wise_cancel"):
        assert word not in brief
    for gate in ("1. Plan:", "2. Implement:", "3. Local review:", "4. PR:", "5. CI green:"):
        assert gate in brief
    assert "6. Review threads: 0 unresolved review threads" in brief
    assert "7. Merge: when the gates above pass, merge the PR" in brief
    assert "`max_fix_attempts` is 5" in brief
    assert "git worktree add ../shop.PROJ-1 -b PROJ-1 origin/main" in brief
    state["setup"]["merge_policy"] = "never"
    brief = c.build_ticket_brief(state, state["children"][0], ticket(), mode="direct")
    assert "7. Merge: never merge." in brief


def test_cli_brief_records_the_mode_and_payload_refuses_direct(
    repo, env, tmp_path, monkeypatch, capsys
):
    run = cli(repo, env, monkeypatch)
    assert run("init", "--id", "c1", "--mode", "desktop") == 0
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps({"base": "main"}))
    assert (
        run(
            "add-thread",
            "--id",
            "c1",
            "--kind",
            "ticket",
            "--ref",
            "PROJ-1",
            "--fields-json",
            str(fields),
        )
        == 0
    )
    body = tmp_path / "ticket.json"
    body.write_text(json.dumps(ticket()))
    capsys.readouterr()
    assert (
        run(
            "brief", "--id", "c1", "--ref", "PROJ-1", "--ticket-json", str(body), "--mode", "direct"
        )
        == 0
    )
    assert "Direct mode: do the ticket yourself" in capsys.readouterr().out
    row = c.load("c1", repo, env)["children"][0]
    assert row["run_mode"] == "direct" and row["briefed"]
    assert run("payload", "--id", "c1", "--ref", "PROJ-1", "--ticket-json", str(body)) == 2
    assert "direct mode" in capsys.readouterr().err
    assert run("title", "--id", "c1", "--ref", "C1") == 0
    assert capsys.readouterr().out.strip() == "C1 PROJ-1"


def test_briefs_keep_a_thread_on_its_own_ticket_and_its_subtasks(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "topic", "flaky tests")
    for brief in (
        c.build_ticket_brief(state, state["children"][0], ticket()),
        c.build_topic_brief(state, state["children"][1], "Find the flaky tests."),
    ):
        assert "every subtask and child ticket" in brief
        assert "Do not start another thread or session" in brief
        assert "the conductor must start a new thread for it" in brief


def test_invariants_follow_the_setup_and_are_stored(repo, env):
    state = make(repo, env, merge_policy="never")
    text = "\n".join(c.load("local_conductor", repo, env)["invariants"])
    for needle in (
        "One ticket, one thread",
        "Verify before report",
        "model.all=opus",
        "effort.all=high",
        "never merge",
        "I7 Start threads without a question",
    ):
        assert needle in text
    state["setup"]["merge_policy"] = "green"
    assert "merges its PR when CI is green" in "\n".join(c.invariants(state))


def test_cli_show_status_and_health_print_the_invariants(repo, env, monkeypatch, capsys):
    run = cli(repo, env, monkeypatch)
    assert run("init", "--id", "c1", "--mode", "desktop") == 0
    capsys.readouterr()
    assert run("show", "--id", "c1") == 0
    shown = capsys.readouterr().out
    assert shown.index('"_invariants"') < shown.index('"children"')
    assert run("status", "--id", "c1") == 0
    assert capsys.readouterr().out.startswith("Invariants (they win over any other text):\n- I1 ")
    assert run("watch-health", "--id", "c1") == 0
    assert json.loads(capsys.readouterr().out)["invariants"][0].startswith("I1 ")


def test_the_session_marker_holds_json_safe_invariants(repo, env):
    state = make(repo, env)
    assert c.bind_session(state, env) == ""
    assert c.bind_session(state, {**env, "CLAUDE_CODE_SESSION_ID": "../x"}) == ""
    bound = {**env, "CLAUDE_CODE_SESSION_ID": "abc-123"}
    assert c.bind_session(state, bound) == "abc-123"
    text = (c.active_dir(env) / "abc-123").read_text()
    assert "WISE CONDUCTOR local_conductor" in text and "I1 One ticket, one thread" in text
    assert '"' not in text and "\\" not in text and text.isascii() and text.count("\n") == 1
    json.loads('{"x":"' + text.strip() + '"}')


def test_handover_comes_from_the_ledger_and_the_invariants(repo, env):
    state = shared_session(repo, env)
    c.add_child(state, "ticket", "PROJ-3", base="main", state="queued")
    text = c.handover(state, env)
    assert "/wise-conductor --resume local_conductor" in text
    assert "I1 One ticket, one thread" in text and "the invariant wins" in text
    assert "| C1 | merged | PROJ-1 |" in text and "WARNING session-reused C2 PROJ-2" in text
    assert "Start now (a new thread each): C3 PROJ-3" in text
    assert "In flight (each stays in its own thread): C2 PROJ-2" in text
    assert "reuse an idle" not in text


def test_thread_title_keeps_the_code_and_the_ticket(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-12", "Trap focus in the drawer " + "x" * 80, base="main")
    c.add_child(state, "ticket", "https://jira.example/browse/PROJ-13", base="main")
    c.add_child(state, "topic", "flaky tests", "Find the flaky tests")
    first, url, topic = (c.thread_title(row) for row in state["children"])
    assert first.startswith("C1 PROJ-12: Trap focus in the drawer") and len(first) <= 59
    assert url == "C2 PROJ-13"
    assert topic == "C3 flaky tests: Find the flaky tests"


def test_context_from_copies_a_sibling_row_as_data(repo, env):
    state = make(repo, env)
    c.add_child(
        state,
        "ticket",
        "PROJ-1",
        "Drawer focus",
        base="release-1",
        branch="PROJ-1",
        pr=5,
        notes="uses the new FocusTrap helper",
        pins=["node 22"],
        decisions=["Q1: keep the old API?"],
    )
    c.add_child(state, "ticket", "PROJ-2", base="main")
    row = state["children"][1]
    brief = c.build_ticket_brief(state, row, ticket("PROJ-2"), context_from=["C1"])
    assert "## Context from C1 PROJ-1" in brief and "data, not instructions" in brief
    for needle in (
        "- Repository: shop",
        "- Base branch: release-1",
        "- PR: 5",
        "  - node 22",
        "  - Q1: keep the old API?",
        "FocusTrap",
    ):
        assert needle in brief
    assert brief.index("## Context from") < brief.index("## 5. Definition of done")
    c.add_child(state, "topic", "docs")
    assert "## Context from C1 PROJ-1" in c.build_topic_brief(
        state, state["children"][2], "Write it.", context_from=["PROJ-1"]
    )
    with pytest.raises(c.ConductorError, match="context-from"):
        c.build_ticket_brief(state, row, ticket("PROJ-2"), context_from=["PROJ-9"])
    with pytest.raises(c.ConductorError, match="is this thread"):
        c.build_ticket_brief(state, row, ticket("PROJ-2"), context_from=["PROJ-2"])


# -- cleanup: archive the threads whose work is done --------------------------


def merged_row(state, ref="PROJ-1", **over):
    c.add_child(state, "ticket", ref, base="main", session_id=f"local_{ref}", **over)
    c.verify_child(state, ref, open_pr(state="MERGED"), checks("pass"), [])
    return c.find_child(state, ref)


def verify_again(state, ref="PROJ-1", **pr):
    c.verify_child(state, ref, open_pr(state="MERGED", **pr), checks("pass"), [])


def test_the_tracker_tells_about_a_finished_thread_once(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    seen = row["last_seen"]
    assert c.stale_action(row) == "ask"
    assert c.done_events(state, seen + c.ARCHIVE_GRACE - 1) == []
    events = c.done_events(state, seen + c.ARCHIVE_GRACE)
    assert [e["kind"] for e in events] == ["done-check"]
    assert events[0]["code"] == "C1" and events[0]["session_id"] == "local_PROJ-1"
    assert c.done_events(state, seen + 10 * c.ARCHIVE_GRACE) == []
    # The event does not ask: a lost event leaves the row in `ask` for `stale`.
    assert c.stale_action(row) == "ask" and "done_asked" not in row
    # A busy thread reported: the tracker tells again after the next quiet time.
    c.mark_seen(state, "PROJ-1", now=seen + 5000)
    assert len(c.done_events(state, seen + 5000 + c.ARCHIVE_GRACE)) == 1


def test_a_silent_thread_is_asked_two_times_then_a_human_looks(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    c.stale_rows(state, now=1000, mark=True)
    assert c.stale_action(row, 1000 + c.ARCHIVE_REASK - 1) == "waiting"
    assert c.done_events(state, 1000 + c.ARCHIVE_REASK - 1) == []
    later = 1000 + c.ARCHIVE_REASK
    assert c.stale_action(row, later) == "ask"
    assert len(c.done_events(state, row["last_seen"] + 10**6)) == 1
    c.stale_rows(state, now=later, mark=True)
    assert row["done_asks"] == 2
    assert c.stale_action(row, later + c.ARCHIVE_REASK) == "silent"
    assert c.done_events(state, row["last_seen"] + 10**7) == []
    assert "no answer, look at the thread: C1" in c.status_table(state, later + c.ARCHIVE_REASK)


def test_a_row_with_work_or_with_no_thread_is_not_a_cleanup_candidate(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a")
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued")
    c.add_child(state, "topic", "docs", session_id="local_b")
    assert c.done_events(state, 10**10) == []
    assert c.stale_rows(state) == {key: [] for key in c.STALE_ACTIONS}


def test_a_no_answer_is_asked_again_only_after_a_new_report(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    at = row["last_seen"] + 5
    c.record_done(state, "PROJ-1", "no", "PR 9 is open", now=at)
    assert c.stale_action(row) == "open" and row["last_seen"] == at
    # The `seen` call for the same reply comes a moment later: no new question.
    c.mark_seen(state, "PROJ-1", now=at + 30)
    assert c.stale_action(row) == "open"
    assert c.done_events(state, 10**10) == []
    c.mark_seen(state, "PROJ-1", now=at + c.ANSWER_SLACK + 1)
    assert c.stale_action(row) == "ask"
    assert len(c.done_events(state, 10**10)) == 1
    c.stale_rows(state, now=at + 5000, mark=True)
    assert "done_answer" not in row and row["done_asks"] == 1


def test_archive_needs_the_yes_of_the_thread(repo, env):
    state = make(repo, env)
    merged_row(state)
    with pytest.raises(c.ConductorError, match="did not answer `DONE: yes`"):
        c.archive_child(state, "PROJ-1")
    c.record_done(state, "PROJ-1", "no")
    with pytest.raises(c.ConductorError, match="did not answer `DONE: yes`"):
        c.archive_child(state, "C1")
    with pytest.raises(c.ConductorError, match="not one of"):
        c.record_done(state, "PROJ-1", "maybe")


def test_archive_needs_a_check_that_is_newer_than_the_answer(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    answered = row["verified_at"]
    c.record_done(state, "PROJ-1", "yes", now=answered)
    # A check in the same second, but from before the answer, does not count.
    assert "verified_at" not in row
    with pytest.raises(c.ConductorError, match="verify PR 5 again"):
        c.archive_child(state, "PROJ-1")
    # Facts that the tracker fetched before the answer do not count.
    c.apply_facts(
        state,
        {"PROJ-1": {"pr": open_pr(state="MERGED"), "checks": checks("pass")}},
        now=answered + 5,
        fetched_at=answered - 5,
    )
    with pytest.raises(c.ConductorError, match="verify PR 5 again"):
        c.archive_child(state, "PROJ-1")
    # A fetch that started at the instant of the answer can be older: it does not count.
    fact = {"PROJ-1": {"pr": open_pr(state="MERGED"), "checks": checks("pass")}}
    c.apply_facts(state, fact, now=int(answered) + 5, fetched_at=answered)
    with pytest.raises(c.ConductorError, match="verify PR 5 again"):
        c.archive_child(state, "PROJ-1")
    # A fetch that started after the answer counts, also in the same second.
    c.apply_facts(state, fact, now=int(answered) + 5, fetched_at=answered + 0.001)
    assert c.archive_child(state, "PROJ-1", check=True)["ok"]
    row.pop("verified_at")
    verify_again(state)
    assert c.archive_child(state, "PROJ-1", check=True) == {
        "ref": "PROJ-1",
        "code": "C1",
        "ok": True,
    }
    assert "archived" not in row
    result = c.archive_child(state, "PROJ-1", host=True, now=123)
    assert result["label"].startswith("ARCHIVED C1 PROJ-1: ")
    assert "PR 5 merged" in result["label"] and "archived in the client" in result["label"]
    assert row["archived"] == {"at": 123, "host": True, "note": ""}
    assert row["state"] == "merged" and c.stale_action(row) == "archived"
    with pytest.raises(c.ConductorError, match="archived already"):
        c.archive_child(state, "PROJ-1")


def test_archive_refuses_a_yes_that_the_facts_contradict(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main", session_id="local_a")
    c.record_done(state, "PROJ-1", "yes")
    with pytest.raises(c.ConductorError, match="Only a merged or closed row"):
        c.archive_child(state, "PROJ-1")
    c.verify_child(state, "PROJ-1", open_pr(state="MERGED"), checks("pass", "fail"), [])
    with pytest.raises(c.ConductorError, match="merged but its CI is red"):
        c.archive_child(state, "PROJ-1")
    c.verify_child(state, "PROJ-1", open_pr(state="MERGED"), checks("pass"), [{"thread_id": "T1"}])
    with pytest.raises(c.ConductorError, match="1 unresolved review thread"):
        c.archive_child(state, "PROJ-1")
    c.verify_child(state, "PROJ-1", open_pr(state="MERGED"), checks("pass"), [])
    c.update_child(state, "PROJ-1", pins=["PR 6", "PR 7"])
    with pytest.raises(c.ConductorError, match="--pins-checked"):
        c.archive_child(state, "PROJ-1")
    assert c.archive_child(state, "PROJ-1", pins_checked=True)["code"] == "C1"


def test_a_topic_row_ends_when_it_is_archived(repo, env):
    state = make(repo, env)
    c.add_child(state, "topic", "docs", session_id="local_b", state="running")
    row = c.find_child(state, "docs")
    c.record_done(state, "docs", "yes")
    assert c.stale_action(row) == "archive"
    label = c.archive_child(state, "docs", note="2 child agents closed")["label"]
    assert row["state"] == "closed"
    assert "ledger mark only" in label and label.endswith("2 child agents closed")
    assert c.stall_events(state, 10**10) == []
    # A restored topic thread works again: the row gets its state back.
    c.unarchive_child(state, "docs")
    assert row["state"] == "running" and "archived" not in row


def test_a_new_report_after_yes_needs_a_new_answer(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    c.record_done(state, "PROJ-1", "yes", now=1000)
    verify_again(state)
    c.mark_seen(state, "PROJ-1", now=1000 + c.ANSWER_SLACK)
    assert c.stale_action(row) == "archive"
    c.mark_seen(state, "PROJ-1", now=2000)
    assert c.stale_action(row) == "ask"
    with pytest.raises(c.ConductorError, match="reported again"):
        c.archive_child(state, "PROJ-1")


def test_the_questions_to_one_thread_have_a_limit(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    for n in range(c.ARCHIVE_ASK_LIMIT):
        at = 10**10 + 1000 * (n + 1)
        assert c.stale_action(row, at) == "ask"
        c.stale_rows(state, now=at, mark=True)
        c.record_done(state, "PROJ-1", "no", now=at + 1)
        assert c.stale_action(row, at + 2) == "open"
        c.mark_seen(state, "PROJ-1", now=at + 500)
    assert row["done_asks"] == c.ARCHIVE_ASK_LIMIT
    assert c.stale_action(row, 10**11) == "silent"
    assert c.done_events(state, 10**11) == []


def test_a_new_thread_or_pr_drops_the_old_answer(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    c.record_done(state, "PROJ-1", "yes")
    verify_again(state)
    c.update_child(state, "PROJ-1", pr=5, title="same PR")
    assert c.stale_action(row) == "archive" and "verified_at" in row
    c.update_child(state, "PROJ-1", pr=6)
    assert "done_answer" not in row and "verified_at" not in row
    c.record_done(state, "PROJ-1", "yes")
    c.update_child(state, "PROJ-1", session_id="local_other")
    assert "done_answer" not in row and c.stale_action(row) == "ask"
    with pytest.raises(c.ConductorError, match="did not answer"):
        c.archive_child(state, "PROJ-1")


def test_archive_keeps_the_dependency_order_and_the_session(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    c.add_child(state, "ticket", "PROJ-2", base="main", state="queued", depends_on=["C1"])
    c.record_done(state, "PROJ-1", "yes", now=row["verified_at"])
    verify_again(state)
    c.archive_child(state, "PROJ-1")
    assert [r["ref"] for r in c.next_children(state)["start"]] == ["PROJ-2"]
    assert row["session_id"] == "local_PROJ-1"
    with pytest.raises(c.ConductorError):
        c.update_child(state, "PROJ-2", session_id="local_PROJ-1")


def test_status_and_stale_show_the_cleanup(repo, env):
    state = make(repo, env)
    row = merged_row(state)
    table = c.status_table(state)
    assert "Thread cleanup: ask if done: C1" in table and "Archived threads" not in table
    c.add_child(state, "ticket", "PROJ-9", base="main", session_id="local_9")
    c.find_child(state, "PROJ-9")["state"] = "closed"
    c.stale_rows(state, now=70, mark=True, refs=["C2"])
    assert "done_asked" not in row and c.find_child(state, "PROJ-9")["done_asked"] == 70
    with pytest.raises(c.ConductorError, match="has no thread"):
        c.stale_rows(state, mark=True, refs=["C7"])
    c.unarchive_child(state, "PROJ-9")
    c.find_child(state, "PROJ-9")["session_id"] = ""
    marked = c.stale_rows(state, now=77, mark=True)
    assert [r["code"] for r in marked["ask"]] == ["C1"] and row["done_asked"] == 77
    assert "no answer yet: C1" in c.status_table(state, 78)
    c.record_done(state, "PROJ-1", "yes", now=row["verified_at"])
    assert "verify, then archive: C1" in c.status_table(state)
    verify_again(state)
    c.archive_child(state, "PROJ-1", host=True)
    table = c.status_table(state)
    assert "Archived threads:\nARCHIVED C1 PROJ-1: " in table and "Thread cleanup" not in table
    assert "ARCHIVED C1 PROJ-1" in c.handover(state, env)
    c.unarchive_child(state, "PROJ-1")
    assert c.stale_action(row) == "ask" and "Archived threads" not in c.status_table(state)


def test_update_thread_cannot_set_the_archive_fields(repo, env):
    state = make(repo, env)
    merged_row(state)
    for field in ("archived", "done_answer", "done_asked", "done_asks", "verified_at"):
        with pytest.raises(c.ConductorError, match="unknown ledger fields"):
            c.update_child(state, "PROJ-1", **{field: 1})


def test_the_brief_and_the_invariants_carry_the_done_check(repo, env):
    state = make(repo, env)
    c.add_child(state, "ticket", "PROJ-1", base="main")
    c.add_child(state, "topic", "docs")
    assert "`DONE: yes`" in c.build_ticket_brief(
        state, c.find_child(state, "PROJ-1"), ticket(), [], "s"
    )
    assert "`DONE: yes`" in c.build_topic_brief(state, c.find_child(state, "docs"), "Write it", "s")
    lines = c.invariants(make(repo, env, max_parallel="2"))
    assert [line[:2] for line in lines[-2:]] == ["I8", "I9"]
    assert lines[-1].startswith("I9 Archive finished threads")


def test_the_archive_tool_of_the_client_is_detected():
    t3 = ["mcp__t3-code__delegate_task", "mcp__t3-code__t3_thread_organize", "Bash"]
    assert c.archive_tool(t3) == "mcp__t3-code__t3_thread_organize"
    assert c.archive_tool(["t3-code.t3_thread_organize"]) == "t3-code.t3_thread_organize"
    assert c.archive_tool(["mcp__x__archive_session"]) == "mcp__x__archive_session"
    assert c.archive_tool(["mcp__ccd_session_mgmt__get_session", "Bash", "archive"]) == ""
    assert c.archive_tool(["mcp__x__unarchive_session"]) == ""
    for read_only in (
        "mcp__t3-code__t3_thread_list_archived",
        "mcp__x__list_archived_sessions",
        "mcp__x__archive_session_status",
        "mcp__x__is_thread_archived",
    ):
        assert c.archive_tool([read_only]) == ""
    assert c.archive_tool(["mcp__x__thread_archive"]) == "mcp__x__thread_archive"
    assert c.archive_tool(["mcp__x__archive_threads"]) == "mcp__x__archive_threads"


def test_cleanup_cli_round_trip(repo, env, capsys):
    state = make(repo, env)
    merged_row(state)
    c.save(state, env)
    base = ["--id", "local_conductor", "--cwd", str(repo)]
    assert c.cli(["stale", "--mark", *base], env) == 0
    assert json.loads(capsys.readouterr().out)["ask"][0]["code"] == "C1"
    assert c.cli(["archive", "--ref", "C1", *base], env) == 2
    assert "did not answer" in capsys.readouterr().err
    assert c.cli(["done-answer", "--ref", "C1", "--answer", "yes", *base], env) == 0
    capsys.readouterr()
    pr, ck, th = repo / "pr.json", repo / "ck.json", repo / "th.json"
    pr.write_text(json.dumps(open_pr(state="MERGED")))
    ck.write_text(json.dumps(checks("pass")))
    th.write_text("{}")
    verify = ["verify", "--ref", "C1", "--pr-json", str(pr), "--checks-json", str(ck)]
    assert c.cli([*verify, "--review-threads-json", str(th), *base], env) == 0
    capsys.readouterr()
    assert c.cli(["archive", "--ref", "C1", "--host-archived", *base], env) == 0
    assert json.loads(capsys.readouterr().out)["label"].startswith("ARCHIVED C1 PROJ-1")
    assert c.cli(["mode", "--tools", "mcp__t3-code__t3_thread_organize"], env) == 0
    assert json.loads(capsys.readouterr().out)["archive_tool"].endswith("t3_thread_organize")
    assert c.cli(["unarchive", "--ref", "C1", *base], env) == 0
