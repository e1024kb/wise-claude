"""The Wise root: the one folder where Wise puts all that it writes.

The folder holds the launcher, the Python environment, the settings, the run
state and the data of each feature. The default is `~/.local/share/wise`. A user
on a managed machine can select a folder where programs are permitted to run.

Standard library only: `/wise-init` runs this before the Python environment exists.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .paths import ROOT_POINTER, ROOT_VAR, configured_root, default_root

# A unix socket path has a limit of about 104 bytes on macOS and 108 on Linux.
SOCKET_PATH_LIMIT = 100
# Entries that a move leaves in the old root. `/wise-init` builds them again in the
# new root: a Python environment and a launcher hold absolute paths.
NOT_MOVED = ("python", "bin", "launcher.py", "installations.json", "setup.lock", ROOT_POINTER)
NOT_MOVED_SUFFIXES = (".sock", ".lock", ".log", ".log.1")
DAEMON_SOCKETS = ("engined.sock", "hubd.sock")


class RootError(ValueError):
    pass


def _values(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def show(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    values = _values(env)
    default = default_root(values)
    selected = configured_root(values)
    if (values.get(ROOT_VAR) or "").strip():
        source = "env"
    elif selected is not None:
        source = "pointer"
    else:
        source = "default"
    return {
        "root": str(selected or default),
        "source": source,
        "default": str(default),
        "pointer": str(default / ROOT_POINTER),
    }


def _runs_program(folder: Path) -> str | None:
    """Run one small script in the folder. A managed machine can refuse it."""
    script = folder / f".wise-root-check-{os.getpid()}.sh"
    try:
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o700)
        result = subprocess.run([str(script)], capture_output=True, timeout=10)
        if result.returncode != 0:
            return f"a program in {folder} ended with status {result.returncode}"
    except (OSError, subprocess.SubprocessError) as error:
        return f"a program in {folder} cannot run: {error}"
    finally:
        try:
            script.unlink()
        except OSError:
            pass
    return None


def check(path: str | Path, env: Mapping[str, str] | None = None) -> list[str]:
    """Every reason why the folder cannot be the Wise root. An empty list is a pass."""
    values = _values(env)
    text = str(path).strip()
    if not text.startswith(("/", "~")):
        return [f"{text!r} is not an absolute path"]
    if "\n" in text or "\r" in text:
        return ["the path has a line break"]
    folder = Path(text).expanduser().absolute()
    errors = []
    if folder.exists() and not folder.is_dir():
        return [f"{folder} is not a folder"]
    longest = max(len(str(folder / name).encode()) for name in DAEMON_SOCKETS)
    if not values.get("XDG_RUNTIME_DIR") and longest > SOCKET_PATH_LIMIT:
        errors.append(
            f"the path is too long for a unix socket ({longest} bytes,"
            f" the limit is {SOCKET_PATH_LIMIT}): select a shorter path"
        )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".wise-root-check-"):
            pass
    except OSError as error:
        return [*errors, f"{folder} is not writable: {error}"]
    problem = _runs_program(folder)
    if problem:
        errors.append(problem)
    return errors


def _live(path: Path) -> bool:
    if not path.exists():
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(0.3)
        try:
            client.connect(str(path))
        except OSError:
            return False
    return True


def running_daemons(root: Path) -> list[str]:
    return [name.removesuffix(".sock") for name in DAEMON_SOCKETS if _live(root / name)]


def _movable(entry: Path) -> bool:
    return entry.name not in NOT_MOVED and not entry.name.endswith(NOT_MOVED_SUFFIXES)


def move_data(old: Path, new: Path) -> dict[str, list[str]]:
    """Move the data entries of the old root. An entry that the new root has is kept."""
    moved: list[str] = []
    kept: list[str] = []
    if not old.is_dir():
        return {"moved": moved, "kept": kept}
    for entry in sorted(old.iterdir()):
        if not _movable(entry):
            continue
        if (new / entry.name).exists():
            kept.append(entry.name)
            continue
        shutil.move(str(entry), str(new / entry.name))
        moved.append(entry.name)
    return {"moved": moved, "kept": kept}


def _write_pointer(pointer: Path, target: Path | None) -> None:
    if target is None:
        pointer.unlink(missing_ok=True)
        return
    pointer.parent.mkdir(parents=True, exist_ok=True)
    temporary = pointer.with_name(f"{pointer.name}.{os.getpid()}.tmp")
    temporary.write_text(f"{target}\n", encoding="utf-8")
    os.replace(temporary, pointer)


def set_root(
    path: str | Path, env: Mapping[str, str] | None = None, move: bool = False
) -> dict[str, Any]:
    """Select the Wise root. The default path removes the pointer."""
    values = _values(env)
    if (values.get(ROOT_VAR) or "").strip():
        raise RootError(
            f"{ROOT_VAR} is set in the environment and wins over a stored root: change it there"
        )
    errors = check(path, values)
    if errors:
        raise RootError("; ".join(errors))
    new = Path(str(path).strip()).expanduser().absolute()
    default = default_root(values)
    old = configured_root(values) or default
    result: dict[str, Any] = {"root": str(new), "previous": str(old), "moved": [], "kept": []}
    if new == old:
        return result
    if move:
        busy = running_daemons(old)
        if busy:
            raise RootError(
                f"{', '.join(busy)} still runs on {old}: stop it first"
                " (`engine.sh daemon stop`, `engine.sh hub stop`), then try again"
            )
        result.update(move_data(old, new))
    _write_pointer(default / ROOT_POINTER, None if new == default else new)
    return result


def cli(argv: list[str], env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wise-helpers.py root", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="print the Wise root and where it comes from")
    for name, text in (("check", "test a folder"), ("set", "select the Wise root")):
        command = commands.add_parser(name, help=text)
        command.add_argument("path")
    commands.choices["set"].add_argument(
        "--move", action="store_true", help="move the data of the present root to the new one"
    )
    commands.add_parser("reset", help="go back to the default root")
    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            out: Any = show(env)
        elif args.command == "check":
            errors = check(args.path, env)
            out = {"path": args.path, "ok": not errors, "errors": errors}
        elif args.command == "set":
            out = set_root(args.path, env, args.move)
        else:
            out = set_root(default_root(_values(env)), env)
    except RootError as error:
        print(f"root: {error}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if args.command != "check" or out["ok"] else 1
