"""Pins the contract of `conductor-invariants.sh`
(plugins/wise/hooks/conductor-invariants.sh): it always exits 0, prints the
stored invariants as one JSON object only for the session that is a
conductor, and prints nothing for any other session, event or opt-out.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
HOOK = REPO / "plugins" / "wise" / "hooks" / "conductor-invariants.sh"
TEXT = "WISE CONDUCTOR c1: I1 One ticket, one thread. 100% of the tickets, 'quoted'."


def _run(data: Path, session: str, *args: str, env_extra: dict | None = None):
    env = {**os.environ, "XDG_DATA_HOME": str(data)}
    env.pop("WISE_CONDUCTOR_HOOK", None)
    env.update(env_extra or {})
    payload = json.dumps({"session_id": session, "cwd": "/x", "source": "compact"})
    return subprocess.run(
        ["/bin/bash", str(HOOK), *args],
        input=payload.encode(),
        capture_output=True,
        env=env,
        timeout=10,
    )


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "wise" / "conductor" / "active"
    folder.mkdir(parents=True)
    (folder / "abc-123").write_text(TEXT + "\n")
    return tmp_path


def test_the_conductor_session_gets_its_invariants(data):
    result = _run(data, "abc-123", "SessionStart")
    assert result.returncode == 0
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out == {"hookEventName": "SessionStart", "additionalContext": TEXT}


@pytest.mark.parametrize("session", ["other", "", "../abc-123", ".", "abc 123"])
def test_another_session_gets_nothing(data, session):
    result = _run(data, session, "SessionStart")
    assert result.returncode == 0 and result.stdout == b""


def test_no_conductor_and_other_events_print_nothing(data, tmp_path):
    assert _run(tmp_path / "empty", "abc-123", "SessionStart").stdout == b""
    result = _run(data, "abc-123", "SubagentStart")
    assert result.returncode == 0 and result.stdout == b""


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no"])
def test_opt_out_prints_nothing(data, value):
    result = _run(
        data, "abc-123", "SessionStart", env_extra={"WISE_CONDUCTOR_HOOK": value}
    )
    assert result.returncode == 0 and result.stdout == b""


@pytest.mark.parametrize("bad", ['say "hi"', "back\\slash"])
def test_text_that_would_break_the_json_is_refused(data, bad):
    (data / "wise" / "conductor" / "active" / "abc-123").write_text(bad + "\n")
    result = _run(data, "abc-123", "SessionStart")
    assert result.returncode == 0 and result.stdout == b""
