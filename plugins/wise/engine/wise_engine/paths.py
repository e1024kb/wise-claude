from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

ENGINE_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = ENGINE_ROOT.parent


# The Wise root is the one folder where Wise puts all that it writes. The user can move it.
ROOT_VAR = "WISE_HOME"
ROOT_NAME = ".wise"
# The default before `~/.wise`. An install that still has it uses it until `/wise-init` moves it.
LEGACY_ROOT = ".local/share/wise"
# A text file in `~/.wise`. Its first line is the path of the root that the user selected.
ROOT_POINTER = "root"
# A text file in the old default. The move to another root writes it, and the old
# default then serves no more. A stray empty `~/.wise` does not end its use.
LEGACY_MOVED = "moved-to"


def _home(values: Mapping[str, str]) -> Path:
    return Path(values.get("HOME") or str(Path.home()))


def preferred_root(env: Mapping[str, str] | None = None) -> Path:
    """The default root of a new install: `~/.wise`."""
    return _home(os.environ if env is None else env) / ROOT_NAME


def legacy_root(env: Mapping[str, str] | None = None) -> Path | None:
    """The old default `~/.local/share/wise`, while it exists and was not moved."""
    old = _home(os.environ if env is None else env) / LEGACY_ROOT
    return old if old.is_dir() and not (old / LEGACY_MOVED).exists() else None


def default_root(env: Mapping[str, str] | None = None) -> Path:
    """The root when the user selected none: `~/.wise`, or the old default until its move."""
    values = os.environ if env is None else env
    return legacy_root(values) or preferred_root(values)


def read_pointer(path: Path) -> Path | None:
    try:
        with path.open(encoding="utf-8") as handle:
            line = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return Path(line) if line.startswith("/") else None


def selected_root(env: Mapping[str, str] | None = None) -> Path | None:
    """The root that the user named: `WISE_HOME`, then the pointer file `~/.wise/root`."""
    values = os.environ if env is None else env
    named = (values.get(ROOT_VAR) or "").strip()
    if named:
        return Path(named).expanduser().absolute()
    if values.get("XDG_DATA_HOME"):
        # The environment wins over the stored pointer. A test that sets `XDG_DATA_HOME`
        # to a temporary folder then never reads the pointer of the user.
        return None
    return read_pointer(preferred_root(values) / ROOT_POINTER)


def configured_root(env: Mapping[str, str] | None = None) -> Path | None:
    """A root that is not the default: a named root, then `$XDG_DATA_HOME/wise`."""
    values = os.environ if env is None else env
    named = selected_root(values)
    if named is not None:
        return named
    return Path(values["XDG_DATA_HOME"]) / "wise" if values.get("XDG_DATA_HOME") else None


def root_source(env: Mapping[str, str] | None = None) -> str:
    values = os.environ if env is None else env
    if (values.get(ROOT_VAR) or "").strip() or values.get("XDG_DATA_HOME"):
        return "env"
    if configured_root(values) is not None:
        return "pointer"
    return "legacy" if legacy_root(values) else "default"


def wise_data_root(env: Mapping[str, str] | None = None) -> Path:
    values = os.environ if env is None else env
    return configured_root(values) or default_root(values)


def plugin_data_root(env: Mapping[str, str] | None = None) -> Path:
    """Where the Python environment and the user workflows are. A named root wins."""
    values = os.environ if env is None else env
    named = selected_root(values)
    if named is not None:
        return named
    override = values.get("CLAUDE_PLUGIN_DATA") or values.get("WISE_DATA_DIR")
    return Path(override) if override else wise_data_root(values)


def home_root(home: Path) -> Path:
    """The root for one home folder. It reads the process environment only for the real home.

    The launcher, `installations.json` and the init registry do not follow
    `XDG_DATA_HOME`: a harness starts the launcher with no shell environment.
    """
    real = home.absolute() == Path.home().absolute()
    values = {"HOME": str(home)}
    if real and (os.environ.get(ROOT_VAR) or "").strip():
        values[ROOT_VAR] = os.environ[ROOT_VAR]
    return wise_data_root(values)


def config_file(env: Mapping[str, str] | None = None) -> Path:
    """The engine settings file: `engine.json` in the Wise root.

    `XDG_CONFIG_HOME` still selects `wise/engine.json` in it. The old file
    `~/.config/wise/engine.json` is read while the root has no `engine.json`.
    """
    values = os.environ if env is None else env
    if values.get("XDG_CONFIG_HOME") and selected_root(values) is None:
        return Path(values["XDG_CONFIG_HOME"]) / "wise/engine.json"
    current = wise_data_root(values) / "engine.json"
    old = _home(values) / ".config/wise/engine.json"
    return old if old.is_file() and not current.exists() else current


def cwd_slug(cwd: str | Path | None = None) -> str:
    return str(Path(cwd or Path.cwd()).resolve()).replace("/", "-")


def runs_root(cwd: str | Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    return wise_data_root(env) / "runs" / cwd_slug(cwd)
