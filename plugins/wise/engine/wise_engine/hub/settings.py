from __future__ import annotations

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
    merged = read_settings(env, data_root)
    for key, default in DEFAULTS.items():
        if key in values and isinstance(values[key], type(default)):
            merged[key] = values[key]
    path = settings_path(env, data_root)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(merged, indent=2) + "\n")
    os.replace(temporary, path)
    marker = enabled_marker(env, data_root)
    if merged["enabled"]:
        marker.touch(mode=0o600, exist_ok=True)
    else:
        marker.unlink(missing_ok=True)
    return merged
