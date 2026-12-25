"""Writes of an Apply below bin64. Nothing there may reach a file through a second name or a link."""
from __future__ import annotations

import os
import stat
from contextlib import suppress
from pathlib import Path

from cdumm import fork_guard, fork_policy


def _temp(path: Path) -> Path:
    return path.with_name(path.name + ".tmp")


def free_name(path) -> None:
    """Take a leftover temporary name away. The file behind it keeps its content and its other names."""
    if not os.path.lexists(path):
        return
    try:
        os.unlink(path)
    except OSError as exc:
        fork_policy.refuse(f"CDUMM could not take {os.path.basename(path)} away ({exc.strerror}). "
                           "Remove it, then try again.", event="runtime_temp", paths=(path,))


def write_new(path: Path, fill, mode=None) -> None:
    """Replace ``path`` with a new file that ``fill`` writes. Never opens a file that is there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = _temp(path)
    free_name(temp)
    try:
        stream = open(temp, "xb")  # noqa: SIM115 - closed below, where a failure means another thing
    except OSError as exc:
        fork_policy.refuse(f"CDUMM could not create {temp.name} ({exc.strerror}).",
                           event="runtime_temp", paths=(temp,))
    try:
        with stream:
            fill(stream)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temp)     # ours: "x" made it
        raise


def _refuse_link(path) -> None:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and fork_guard._link_kind(info)):
        fork_policy.refuse(f"CDUMM stopped because {os.path.basename(path)} is a link. "
                           "Remove the link, then try again.", event="runtime_link", paths=(path,))


def prepare(runtime: Path, files: Path, targets) -> None:
    """Look for whatever can stand in the way of an Apply, before its first change."""
    fork_policy.require_loader(runtime.parent)
    if os.path.lexists(runtime):
        _refuse_link(runtime)
    # The clean-up at the end deletes below files, so no link may lead out of it.
    pending = [files] if os.path.lexists(files) else []
    while pending:
        path = pending.pop()
        _refuse_link(path)
        if os.path.isdir(path):
            with os.scandir(path) as entries:
                pending.extend(entry.path for entry in entries)
    for target in targets:
        free_name(_temp(target))
