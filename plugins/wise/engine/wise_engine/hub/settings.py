from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..paths import wise_data_root

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "push": True,
    "wake": False,
    "commands": False,
    "global": True,
    "show": True,
    "global_allow": [],
}


def hub_dir(env: Mapping[str, str] | None = None, data_root: str | None = None) -> Path:
    root = Path(data_root) if data_root is not None else wise_data_root(env)
    return root / "hub"


def settings_path(env: Mapping[str, str] | None = None, data_root: str | None = None) -> Path:
    return hub_dir(env, data_root) / "settings.json"


def enabled_marker(env: Mapping[str, str] | None = None, data_root: str | None = None) -> Path:
    """A file that exists only while messaging is on. Hooks test it before Python starts."""
    return hub_dir(env, data_root) / "enabled"


def read_settings(
    env: Mapping[str, str] | None = None, data_root: str | None = None
) -> dict[str, Any]:
    result = dict(DEFAULTS)
    try:
        loaded = json.loads(settings_path(env, data_root).read_text())
    except (OSError, ValueError):
        return result
    if isinstance(loaded, dict):
        for key, default in DEFAULTS.items():
            value = loaded.get(key)
            if isinstance(value, type(default)):
                result[key] = value
    return result


def write_settings(
    values: Mapping[str, Any], env: Mapping[str, str] | None = None, data_root: str | None = None
) -> dict[str, Any]:
    directory = hub_dir(env, data_root)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # One writer at a time: two `comm set` calls must not lose the change of each other.
    lock = os.open(directory / "settings.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        merged = read_settings(env, data_root)
        for key, default in DEFAULTS.items():
            if key in values and isinstance(values[key], type(default)):
                merged[key] = values[key]
        path = settings_path(env, data_root)
        marker = enabled_marker(env, data_root)
        if not merged["enabled"]:
            # Off must not fail open: remove the marker before the file says off.
            marker.unlink(missing_ok=True)
        temporary = path.with_name(f"settings.{os.getpid()}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(json.dumps(merged, indent=2) + "\n")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        if merged["enabled"]:
            marker.touch(mode=0o600, exist_ok=True)
        return merged
    finally:
        os.close(lock)
