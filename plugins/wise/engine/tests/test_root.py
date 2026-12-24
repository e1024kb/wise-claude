"""The Wise root: one folder for all that Wise writes."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from wise_engine import paths, root
from wise_engine.host_setup import location

PLUGIN = Path(__file__).resolve().parents[2]


@pytest.fixture
def env(tmp_path):
    # The temporary paths of pytest are long: a runtime folder turns the socket limit off.
    return {
        "HOME": str(tmp_path / "home"),
        "PATH": "/usr/bin:/bin",
        "XDG_RUNTIME_DIR": str(tmp_path / "run"),
    }


def hookcli():
    spec = importlib.util.spec_from_file_location(
        "hookcli_copy", PLUGIN / "engine/wise_engine/hub/hookcli.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_default_root_is_unchanged(env, tmp_path):
    default = tmp_path / "home/.local/share/wise"
    assert paths.wise_data_root(env) == default
    assert paths.configured_root(env) is None
    assert root.show(env)["source"] == "default"
    assert paths.plugin_data_root({**env, "CLAUDE_PLUGIN_DATA": "/plugin/data"}) == Path(
        "/plugin/data"
    )
    assert paths.config_file(env) == tmp_path / "home/.config/wise/engine.json"


def test_a_stored_root_moves_every_folder(env, tmp_path):
    target = tmp_path / "apps/wise"
    result = root.set_root(target, env)
    assert result["root"] == str(target)
    assert paths.wise_data_root(env) == target
    # The Python environment follows the root, also under Claude Code.
    assert paths.plugin_data_root({**env, "CLAUDE_PLUGIN_DATA": "/plugin/data"}) == target
    assert paths.config_file(env) == target / "engine.json"
    assert paths.runs_root("/x", env).is_relative_to(target)
    assert paths.home_root(tmp_path / "home") == target
    assert location(tmp_path / "home") == target
    assert hookcli().data_root(dict(env)) == target
    assert root.show(env) == {
        "root": str(target),
        "source": "pointer",
        "default": str(tmp_path / "home/.local/share/wise"),
        "pointer": str(tmp_path / "home/.local/share/wise/root"),
    }


def test_the_environment_variable_wins_and_blocks_a_stored_change(env, tmp_path):
    root.set_root(tmp_path / "stored", env)
    named = {**env, "WISE_HOME": str(tmp_path / "named")}
    assert paths.wise_data_root(named) == tmp_path / "named"
    assert hookcli().data_root(named) == tmp_path / "named"
    assert root.show(named)["source"] == "env"
    with pytest.raises(root.RootError, match="WISE_HOME"):
        root.set_root(tmp_path / "other", named)


def test_an_isolated_environment_does_not_read_the_pointer_of_the_user(env, tmp_path):
    root.set_root(tmp_path / "stored", env)
    isolated = {**env, "XDG_DATA_HOME": str(tmp_path / "data")}
    assert paths.wise_data_root(isolated) == tmp_path / "data/wise"
    assert hookcli().data_root(isolated) == tmp_path / "data/wise"
    # A home that is not the real one never reads WISE_HOME of the process.
    assert paths.home_root(tmp_path / "elsewhere") == tmp_path / "elsewhere/.local/share/wise"


def test_a_bad_pointer_falls_back_to_the_default(env, tmp_path):
    default = tmp_path / "home/.local/share/wise"
    default.mkdir(parents=True)
    (default / "root").write_text("relative/path\n")
    assert paths.wise_data_root(env) == default
    assert hookcli().data_root(dict(env)) == default


def test_check_refuses_a_bad_folder(env, tmp_path):
    assert root.check("relative", env) == ["'relative' is not an absolute path"]
    file = tmp_path / "file"
    file.write_text("x")
    assert root.check(file, env) == [f"{file} is not a folder"]
    long = tmp_path / ("d" * 120)
    no_runtime = {k: v for k, v in env.items() if k != "XDG_RUNTIME_DIR"}
    assert any("too long for a unix socket" in e for e in root.check(long, no_runtime))
    assert root.check(long, env) == []
    assert root.check(tmp_path / "good", env) == []
    assert list((tmp_path / "good").iterdir()) == []


def test_check_reports_a_folder_where_no_program_runs(env, tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Operation not permitted")

    monkeypatch.setattr(subprocess, "run", refuse)
    errors = root.check(tmp_path / "blocked", env)
    assert len(errors) == 1 and "cannot run" in errors[0]


def test_a_move_takes_the_data_and_leaves_what_is_built_again(env, tmp_path):
    old = tmp_path / "home/.local/share/wise"
    for name in ("runs/a", "hub", "python/abc", "bin"):
        (old / name).mkdir(parents=True)
    for name in ("installations.json", "launcher.py", "engined.log", "setup.lock"):
        (old / name).write_text("x")
    (old / "hub/hub.db").write_text("db")
    new = tmp_path / "apps/wise"
    (new / "hub").mkdir(parents=True)
    result = root.set_root(new, env, move=True)
    assert result["moved"] == ["runs"] and result["kept"] == ["hub"]
    assert (new / "runs/a").is_dir() and (old / "hub/hub.db").is_file()
    assert sorted(p.name for p in old.iterdir()) == [
        "bin",
        "engined.log",
        "hub",
        "installations.json",
        "launcher.py",
        "python",
        "root",
        "setup.lock",
    ]


def test_a_move_stops_when_a_daemon_runs(env, tmp_path, monkeypatch):
    monkeypatch.setattr(root, "running_daemons", lambda _root: ["engined"])
    with pytest.raises(root.RootError, match="engined still runs"):
        root.set_root(tmp_path / "apps/wise", env, move=True)
    assert paths.configured_root(env) is None


def test_reset_removes_the_pointer(env, tmp_path, capsys):
    assert root.cli(["set", str(tmp_path / "apps/wise")], env) == 0
    assert root.cli(["reset"], env) == 0
    assert not (tmp_path / "home/.local/share/wise/root").exists()
    assert root.cli(["check", "relative"], env) == 1
    capsys.readouterr()
    assert root.cli(["show"], env) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "default"


@pytest.mark.parametrize("hook", ["comm.sh", "conductor-invariants.sh"])
def test_the_hooks_read_the_root(hook, env, tmp_path):
    target = tmp_path / "apps/wise"
    root.set_root(target, env)
    session = "local_abc"
    (target / "conductor/active").mkdir(parents=True)
    (target / "conductor/active" / session).write_text("WISE CONDUCTOR c1: invariants\n")
    payload = json.dumps({"session_id": session})
    run = subprocess.run(
        ["bash", str(PLUGIN / "hooks" / hook), "SessionStart"],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert run.returncode == 0
    if hook == "conductor-invariants.sh":
        assert "WISE CONDUCTOR c1" in run.stdout
    else:
        # Messaging is off in the new root: the hook leaves with no output.
        assert run.stdout == ""
