"""Synthetic first-start preflight used only by fork tests."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


class TrialPreflightError(RuntimeError):
    pass


@dataclass(frozen=True)
class TrialResult:
    started: bool
    crashed: bool
    changed_files: tuple[str, ...]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _has_link(path: Path) -> bool:
    current = path.absolute()
    for item in (current, *current.parents):
        try:
            attributes = getattr(item.stat(), "st_file_attributes", 0)
            if item.is_symlink() or attributes & 0x400:
                return True
        except OSError:
            return True
    return False


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def trial_profile(
    *,
    run_root: Path,
    state_root: Path,
    game_root: Path,
    library_root: Path,
    trial_root: Path,
    backup_root: Path,
    real_game_root: Path,
    discovery: Callable[[], list[Path]],
    spawn: Callable[[Path, Path], None],
) -> TrialResult:
    """Validate a fake profile before calling the injected spawn stub."""
    paths = (run_root, state_root, game_root, library_root, trial_root,
             backup_root, real_game_root)
    if any(_has_link(path) for path in paths):
        raise TrialPreflightError("linked root")

    run_root, state_root, game_root, library_root, trial_root, backup_root, real_game_root = (
        path.resolve() for path in paths
    )
    scratch_roots = (state_root, game_root, library_root, trial_root, backup_root)
    if any(not _inside(path, run_root) for path in scratch_roots):
        raise TrialPreflightError("scratch path escaped run root")
    if _inside(real_game_root, run_root) or _inside(run_root, real_game_root):
        raise TrialPreflightError("protected game overlaps scratch")
    for index, left in enumerate(scratch_roots):
        if any(_inside(left, right) or _inside(right, left)
               for right in scratch_roots[index + 1:]):
            raise TrialPreflightError("scratch roots overlap")

    pointer = state_root / "game_dir.txt"
    library_pointer = state_root / "cdmods_path.txt"
    marker = state_root / ".wizard_done"
    legacy = (state_root / "cdumm.db", state_root.parent / "cdmm" / "cdumm.db")
    trial_exe = trial_root / "CDUMM.exe"
    if any(_has_link(path) for path in (pointer, library_pointer, marker, trial_exe)):
        raise TrialPreflightError("linked profile input")

    def validate_inputs() -> None:
        required = (state_root, game_root, library_root, trial_root, backup_root,
                    game_root / "bin64", real_game_root / "bin64",
                    real_game_root / "meta", trial_exe)
        if any(not path.exists() for path in required):
            raise TrialPreflightError("missing trial input")
        if marker.read_text(encoding="utf-8").strip() != "done":
            raise TrialPreflightError("wizard marker missing")
        if pointer.read_text(encoding="utf-8").strip() != str(game_root):
            raise TrialPreflightError("game pointer mismatch")
        if library_pointer.read_text(encoding="utf-8").strip() != str(library_root):
            raise TrialPreflightError("library pointer mismatch")
        if any(path.exists() for path in legacy):
            raise TrialPreflightError("legacy database exists")
        if (game_root / "bin64" / "CrimsonDesert.exe").read_text(
                encoding="ascii").strip() != "inert":
            raise TrialPreflightError("game executable is not inert")
        if any(library_root.iterdir()):
            raise TrialPreflightError("library is not empty")
        if trial_exe.stat().st_size == 0:
            raise TrialPreflightError("trial executable is empty")

    loader = real_game_root / "bin64" / "winmm.dll"
    index = real_game_root / "meta" / "0.papgt"
    saved_loader = backup_root / "winmm.dll"
    if any(_has_link(path) for path in (loader, index, saved_loader)):
        raise TrialPreflightError("linked protected file or backup")
    try:
        validate_inputs()
        protected_before_probe = {loader: _sha256(loader), index: _sha256(index)}
        discovered = discovery()
    except TrialPreflightError:
        raise
    except Exception as error:
        raise TrialPreflightError("discovery probe failed") from error
    if discovered != []:
        raise TrialPreflightError("unexpected discovery results")

    if any(_sha256(path) != digest
           for path, digest in protected_before_probe.items()):
        raise TrialPreflightError("protected file changed during discovery")
    if not saved_loader.is_file() or _sha256(saved_loader) != protected_before_probe[loader]:
        raise TrialPreflightError("loader backup mismatch")

    before = protected_before_probe
    validate_inputs()
    if any(_has_link(path) for path in paths):
        raise TrialPreflightError("linked root appeared during preflight")

    started = False
    crashed = False
    try:
        spawn(trial_exe, trial_root)
        started = True
    except BaseException:  # noqa: BLE001 - any end of the start must still compare both files
        started = True
        crashed = True

    changed_paths = []
    for path, digest in before.items():
        try:
            changed = not path.is_file() or _sha256(path) != digest
        except OSError:
            changed = True
        if changed:
            changed_paths.append(path.name)
    changed = tuple(changed_paths)
    return TrialResult(started, crashed, changed)
