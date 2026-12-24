from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

ENGINE_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = ENGINE_ROOT.parent


# The user can move all that Wise writes to one folder: the Wise root.
ROOT_VAR = "WISE_HOME"
# A text file in the default root. Its first line is the path of the Wise root.
ROOT_POINTER = "root"


def default_root(env: Mapping[str, str] | None = None) -> Path:
    """The root when the user selected none: `$XDG_DATA_HOME/wise` or `~/.local/share/wise`."""
    values = os.environ if env is None else env
    base = values.get("XDG_DATA_HOME") or str(
        Path(values.get("HOME", str(Path.home()))) / ".local/share"
    )
    return Path(base) / "wise"


def read_pointer(path: Path) -> Path | None:
    try:
        with path.open(encoding="utf-8") as handle:
            line = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return Path(line) if line.startswith("/") else None


def configured_root(env: Mapping[str, str] | None = None) -> Path | None:
    """The root that the user selected: `WISE_HOME`, then the pointer file. None for the default.

    The pointer is in the default root of the given environment. A test that sets
    `XDG_DATA_HOME` or `HOME` to a temporary folder never reads the pointer of the user.
    """
    values = os.environ if env is None else env
    named = (values.get(ROOT_VAR) or "").strip()
    if named:
        return Path(named).expanduser().absolute()
    return read_pointer(default_root(values) / ROOT_POINTER)


def wise_data_root(env: Mapping[str, str] | None = None) -> Path:
    values = os.environ if env is None else env
    return configured_root(values) or default_root(values)


def plugin_data_root(env: Mapping[str, str] | None = None) -> Path:
    """Where the Python environment and the user workflows are. A selected root wins."""
    values = os.environ if env is None else env
    selected = configured_root(values)
    if selected is not None:
        return selected
    override = values.get("CLAUDE_PLUGIN_DATA") or values.get("WISE_DATA_DIR")
    return Path(override) if override else default_root(values)


def home_root(home: Path) -> Path:
    """The root for one home folder. It reads the process environment only for the real home.

    The launcher, `installations.json` and the init registry stay in `~/.local/share/wise`
    by default and do not follow `XDG_DATA_HOME`. A selected root moves them.
    """
    real = home.absolute() == Path.home().absolute()
    values = {k: v for k, v in os.environ.items() if k != "HOME"} if real else {}
    return configured_root({**values, "HOME": str(home)}) or home / ".local/share/wise"


def config_file(env: Mapping[str, str] | None = None) -> Path:
    """The engine settings file: `engine.json` in a selected root, else `~/.config/wise/`."""
    values = os.environ if env is None else env
    selected = configured_root(values)
    if selected is not None:
        return selected / "engine.json"
    base = values.get("XDG_CONFIG_HOME") or Path(values.get("HOME", str(Path.home()))) / ".config"
    return Path(base) / "wise/engine.json"


def cwd_slug(cwd: str | Path | None = None) -> str:
    return str(Path(cwd or Path.cwd()).resolve()).replace("/", "-")


def runs_root(cwd: str | Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    return wise_data_root(env) / "runs" / cwd_slug(cwd)
