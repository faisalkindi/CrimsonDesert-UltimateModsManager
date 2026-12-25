"""Mods dropped on the window are imported or named in a message, and a
batch uninstall removes only what this Apply was started for.

* A batch that held only mods that are installed already, or only ASI
  plugins, ended without starting the mods still waiting for a picker.
* Mods dropped during an Apply, a rescan or a batch reimport stayed in
  the queue until the next drop.
* An ASI archive that could not be unpacked was only mentioned in the log.
* The list of a batch uninstall outlived an Apply that failed or never
  started, so the next Apply removed mods the user had turned back on.

The real window methods run here; Qt's timer, dialogs and the worker
process are stubbed.
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

import cdumm.gui.fluent_window as fw
from cdumm.asi import asi_manager
from cdumm.engine.mod_manager import ModManager
from cdumm.gui import recovery_flow as rf
from cdumm.storage.database import Database

W = fw.CdummWindow


class _Win:
    _launch_batch_import = W._launch_batch_import
    _install_asi_mod = W._install_asi_mod
    _note_import_error = W._note_import_error
    _resume_import_queue = W._resume_import_queue
    _resume_timers = W._resume_timers
    _on_apply = W._on_apply
    _remove_mods = W._remove_mods

    def __init__(self, game: Path, mm=None):
        self._game_dir = game
        self._vanilla_dir = game / "vanilla"
        self._db = SimpleNamespace(db_path="x.db")
        self._mod_manager = mm
        self._active_worker = None
        self._import_queue = []
        self._startup_context = None
        self.next_imports = 0
        self.apply_done = None
        self.log = []

    def _process_next_import(self):
        self.next_imports += 1

    def _find_existing_mod(self, p):
        return (1, "Mod", None)

    def _get_drop_version(self, p):
        return "1.0"

    def _run_qprocess(self, args, tip, on_done, on_msg=None):
        self.apply_done = on_done

    def _log_activity(self, *a):
        self.log.append(a)

    def _check_game_running(self):
        return True

    def _make_state_tooltip(self, title):
        return None

    def _nothing(self, *a, **k):
        pass

    _refresh_all = _sync_db = _snapshot_applied_state = _nothing
    _post_apply_verify = _prompt_macos_steam_launch_options = _nothing
    _warn_asi_build_specific = _store_asi_version = _warn_asi_skipped = _nothing
    _applied_state: ClassVar[dict] = {}


@pytest.fixture
def bars(monkeypatch):
    shown = []

    class Bar:
        pass

    for kind in ("success", "warning", "error", "info"):
        setattr(Bar, kind, staticmethod(
            lambda kind=kind, **k: shown.append((kind, k["content"]))))
    monkeypatch.setattr(fw, "InfoBar", Bar)
    monkeypatch.setattr(fw, "QTimer", SimpleNamespace(
        singleShot=lambda ms, fn: fn()))
    monkeypatch.setattr(asi_manager, "asi_supported", lambda g: True)
    return shown


@pytest.fixture
def game(tmp_path):
    (tmp_path / "game" / "bin64").mkdir(parents=True)
    return tmp_path / "game"


@pytest.fixture
def library(tmp_path):
    db = Database(tmp_path / "test.db")
    db.initialize()
    for name in ("A", "B"):
        db.connection.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority, version) "
            "VALUES (?, 'paz', 0, 0, '1.0')", (name,))
    db.connection.commit()
    yield ModManager(db, tmp_path / "deltas")
    db.close()


def _broken_asi_zip(folder: Path) -> Path:
    """Lists fine, but its content fails the zip's own checksum."""
    z = folder / "Broken.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("plugin.asi", b"MZ-plugin-content")
    z.write_bytes(z.read_bytes().replace(b"MZ-plugin", b"XX-plugin", 1))
    return z


def _good_asi_zip(folder: Path) -> Path:
    z = folder / "Good.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("plugin.asi", b"MZ-plugin-content")
    return z


def test_queue_goes_on_after_a_batch_of_installed_mods(bars, game, library, tmp_path):
    win = _Win(game, library)
    win._launch_batch_import([tmp_path / "A.zip"])
    assert win.next_imports == 1


def test_queue_goes_on_after_a_batch_of_asi_mods(bars, game, tmp_path):
    win = _Win(game)
    win._launch_batch_import([_good_asi_zip(tmp_path)])
    assert (game / "bin64" / "plugin.asi").exists()
    assert win.next_imports == 1


def test_broken_asi_archive_in_a_batch_is_named(bars, game, tmp_path):
    win = _Win(game)
    win._launch_batch_import([_broken_asi_zip(tmp_path)])
    assert len(win._import_errors) == 1
    assert win._import_errors[0].startswith("Broken.zip: ")
    assert win.next_imports == 1


def test_broken_asi_archive_alone_is_named(bars, game, tmp_path):
    win = _Win(game)
    win._install_asi_mod(_broken_asi_zip(tmp_path))
    assert win._import_errors[0].startswith("Broken.zip: ")
    assert not (game / "bin64" / "plugin.asi").exists()
    # not "no ASI files found in this archive"
    assert not any("No .asi" in text for _, text in bars)


def test_mods_dropped_during_a_task_start_when_it_ends(bars, game):
    win = _Win(game)
    win._import_queue = [Path("dropped.zip")]
    win._resume_timers()
    assert win.next_imports == 1


@pytest.mark.parametrize("why", ["nothing waits", "another task runs"])
def test_nothing_starts_without_need(bars, game, why):
    win = _Win(game)
    if why == "another task runs":
        win._import_queue = [Path("dropped.zip")]
        win._active_worker = object()
    win._resume_timers()
    assert win.next_imports == 0


def test_a_recovery_is_not_interrupted(bars, game):
    win = _Win(game)
    win._import_queue = [Path("dropped.zip")]
    flow = win._recovery_flow = rf.RecoveryFlow(object())
    flow._started = True
    flow._current_step = rf.STEP_REIMPORT
    win._resume_timers()
    assert win.next_imports == 0
    flow._current_step = rf.STEP_DONE
    win._resume_import_queue()
    assert win.next_imports == 1


def _ids(mm):
    return {m["name"]: m["id"] for m in mm.list_mods()}


@pytest.fixture
def apply_allowed(monkeypatch):
    from cdumm.engine import version_detector
    from cdumm.gui import apply_watchdog
    monkeypatch.setattr(
        apply_watchdog, "is_apply_blocked_by_stale_snapshot", lambda c: False)
    monkeypatch.setattr(
        apply_watchdog, "is_apply_blocked_by_live_game_change",
        lambda **k: False)
    monkeypatch.setattr(version_detector, "detect_game_version", lambda g: "v")


@pytest.mark.parametrize("why", ["failed", "busy", "game running"])
def test_a_later_apply_does_not_remove_the_mods(
        bars, game, library, apply_allowed, why):
    win = _Win(game, library)
    win._pending_removals = [_ids(library)["A"]]
    if why == "busy":
        win._active_worker = object()
    elif why == "game running":
        win._check_game_running = lambda: False
    win._on_apply()
    if why == "failed":
        win.apply_done([{"type": "error", "msg": "no"}])
    win._active_worker = None
    win._check_game_running = lambda: True

    win._on_apply()
    win.apply_done([{"type": "done"}])
    assert set(_ids(library)) == {"A", "B"}


def test_the_uninstalls_own_apply_removes_the_mods(
        bars, game, library, apply_allowed):
    win = _Win(game, library)
    win._pending_removals = [_ids(library)["A"]]
    win._on_apply()
    win.apply_done([{"type": "done"}])
    assert set(_ids(library)) == {"B"}


def test_a_mod_that_cannot_be_removed_is_named_and_the_rest_go(
        bars, game, library, monkeypatch):
    ids = _ids(library)
    real = ModManager.remove_mod

    def remove(self, mid):
        if mid == ids["A"]:
            raise OSError("database is locked")
        real(self, mid)

    monkeypatch.setattr(ModManager, "remove_mod", remove)
    win = _Win(game, library)
    assert win._remove_mods([ids["A"], ids["B"]]) == 1
    assert set(_ids(library)) == {"A"}
    assert ("error", "A: database is locked") in bars
