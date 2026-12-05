"""Start Recovery must reimport, or disable and name, every mod it
counts as reimportable.

Recovery picked its mods with ``resolve_mod_source_path``, which also
accepts the ``CDMods/sources/<id>/`` copy archived at import. The batch
reimport it then called (``ModsPage._ctx_batch_reimport`` with
``skip_confirm=True``) only accepted ``json_source`` or ``source_path``.
A configurable mod keeps its original drop in ``source_path``, so once
the user deleted that zip, Recovery counted the mod as reimportable, the
reimport left it out without a word, and Apply ran with the mod still
enabled on its pre-update deltas.

Both now use ``resolve_reimport_source``, and any mod the reimport still
cannot queue is handed back, so Recovery disables and names it before
Apply. Real ModsPage, ModManager, Database and RecoveryFlow; only the
worker QProcess and InfoBar are faked.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QWidget


class _FakeProcess:
    """Stands in for QProcess: records the reimport worker launch."""

    launched: ClassVar[list[_FakeProcess]] = []

    class ProcessState:
        NotRunning = 0

    def __init__(self, parent=None):
        self.readyReadStandardOutput = MagicMock()
        self.finished = MagicMock()
        self.errorOccurred = MagicMock()
        self.args: list[str] = []
        _FakeProcess.launched.append(self)

    def setCreateProcessArgumentsModifier(self, _fn):
        pass

    def start(self, _exe, args):
        self.args = list(args)

    def state(self):
        return 0

    def processId(self):
        return 0

    def queued(self) -> list[tuple[int, str]]:
        """(mod_id, source) pairs from the worker's paths file."""
        paths_file = Path(self.args[self.args.index("reimport_batch") + 1])
        lines = paths_file.read_text(encoding="utf-8").splitlines()
        paths_file.unlink()
        return [(int(mid), src) for mid, src in
                (ln.split("\t", 1) for ln in lines)]


class _Window(QWidget):
    """Top-level widget, so the real ModsPage.window() returns it."""

    def __init__(self, db, game_dir: Path):
        super().__init__()
        self._db = db
        self._game_dir = game_dir
        self._deltas_dir = game_dir / "CDMods" / "deltas"
        self._active_worker = None
        self._active_progress = None
        self.paz_mods_page = None

    def _make_state_tooltip(self, *_a, **_k):
        return MagicMock()

    def _refresh_all(self):
        pass


@pytest.fixture
def shown(monkeypatch):
    """Fake the worker process and record every InfoBar shown."""
    from PySide6 import QtCore

    from cdumm.gui import recovery_flow
    from cdumm.gui.pages import mods_page

    _FakeProcess.launched.clear()
    monkeypatch.setattr(QtCore, "QProcess", _FakeProcess)
    seen: list[tuple[str, str, str]] = []

    class _InfoBar:
        def __getattr__(self, kind):
            def _show(*_a, **kw):
                seen.append((kind, str(kw.get("title", "")),
                             str(kw.get("content", ""))))
                return MagicMock()
            return _show

    monkeypatch.setattr(mods_page, "InfoBar", _InfoBar())
    monkeypatch.setattr(recovery_flow, "InfoBar", _InfoBar())
    return seen


def _setup(tmp_path: Path, qtbot, rows: list[dict]):
    from cdumm.engine.mod_manager import ModManager
    from cdumm.gui.pages.mods_page import ModsPage
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    game.mkdir()
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    for r in rows:
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority, "
            "source_path, json_source) VALUES (?, ?, 'paz', 1, ?, ?, ?)",
            (r["id"], r["name"], r["id"], r.get("source_path"),
             r.get("json_source")))
    db.connection.commit()

    win = _Window(db, game)
    qtbot.addWidget(win)
    page = ModsPage(parent=win)
    page._mod_manager = ModManager(db, win._deltas_dir)
    page._db = db
    page._game_dir = game
    win.paz_mods_page = page
    return db, game, win, page


def _archived_copy(game: Path, mod_id: int) -> Path:
    """CDMods/sources/<id>/ as the import leaves it."""
    src = game / "CDMods" / "sources" / str(mod_id)
    (src / "0009").mkdir(parents=True)
    (src / "0009" / "0.paz").write_bytes(b"variant paz bytes")
    return src


def _live_folder(tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "0.paz").write_bytes(b"mod")
    return folder


def _enabled(db, mod_id: int) -> int:
    return db.connection.execute(
        "SELECT enabled FROM mods WHERE id = ?", (mod_id,)).fetchone()[0]


def _flow(win):
    from cdumm.gui.recovery_flow import RecoveryFlow
    flow = RecoveryFlow(win)
    flow._begin_apply = MagicMock()
    return flow


# ── the batch reimport reads the archived copy ───────────────────────

def test_batch_reimport_queues_archived_copy_when_drop_is_gone(
        tmp_path, qtbot, shown):
    """source_path names a Downloads zip the user deleted; the copy in
    CDMods/sources/<id>/ is still there. The reimport queues that copy
    and reports nothing as left out."""
    gone_zip = tmp_path / "Downloads" / "VariantMod-123.zip"
    db, game, _win, page = _setup(tmp_path, qtbot, [
        {"id": 2, "name": "Variant Mod", "source_path": str(gone_zip)}])
    archived = _archived_copy(game, 2)

    unqueued = page._ctx_batch_reimport([2], skip_confirm=True)

    assert len(_FakeProcess.launched) == 1, "no reimport worker was started"
    assert _FakeProcess.launched[0].queued() == [(2, str(archived))]
    assert unqueued == []
    db.close()


def test_recovery_reimports_every_mod_it_counts_as_reimportable(
        tmp_path, qtbot, shown):
    """Mixed selection from the QC report: a mod with a live source
    folder and a variant mod whose drop is gone. Recovery counts both
    as reimportable, so both must reach the worker."""
    gone_zip = tmp_path / "Downloads" / "VariantMod-123.zip"
    good = _live_folder(tmp_path, "srcA")
    db, game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 1, "name": "Good Mod", "source_path": str(good)},
        {"id": 2, "name": "Variant Mod", "source_path": str(gone_zip)}])
    archived = _archived_copy(game, 2)

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._reimportable_ids == [1, 2]
    assert flow._skipped_mods == []
    assert win._active_worker is _FakeProcess.launched[0]
    assert win._active_worker.queued() == [
        (1, str(good)), (2, str(archived))]
    db.close()


# ── a mod the reimport still can't queue is disabled and named ───────

def _source_vanishes_after_candidates(monkeypatch, path: Path):
    """reimport_candidates sees the source; it is gone by the time the
    batch reimport resolves it (the user cleans up mid-recovery)."""
    import cdumm.engine.recovery_candidates as rc
    real = rc.reimport_candidates

    def _candidates(db, game_dir):
        result = real(db, game_dir)
        shutil.rmtree(path)
        return result

    monkeypatch.setattr(rc, "reimport_candidates", _candidates)


def test_recovery_disables_and_names_a_mod_the_reimport_cannot_queue(
        tmp_path, qtbot, shown, monkeypatch):
    good = _live_folder(tmp_path, "srcA")
    vanishing = _live_folder(tmp_path, "srcB")
    db, _game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 1, "name": "Good Mod", "source_path": str(good)},
        {"id": 2, "name": "Vanished Mod", "source_path": str(vanishing)}])
    _source_vanishes_after_candidates(monkeypatch, vanishing)

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._reimportable_ids == [1, 2]
    assert win._active_worker.queued() == [(1, str(good))]
    assert [m["id"] for m in flow._skipped_mods] == [2]

    win._active_worker = None          # the worker for mod 1 finished
    flow._on_reimport_finished()

    assert _enabled(db, 2) == 0, "unqueued mod must not go into Apply"
    assert _enabled(db, 1) == 1
    flow._begin_apply.assert_called_once()
    warnings = [c for kind, _t, c in shown if kind == "warning"]
    assert any("Vanished Mod" in c for c in warnings), shown
    db.close()


def test_recovery_with_nothing_queued_disables_instead_of_applying(
        tmp_path, qtbot, shown, monkeypatch):
    """When the reimport queues nothing, no worker starts. Recovery
    must not read that as 'reimport finished' and apply stale deltas."""
    from cdumm.gui.recovery_flow import STEP_ALL_SKIPPED

    vanishing = _live_folder(tmp_path, "srcB")
    db, _game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 2, "name": "Vanished Mod", "source_path": str(vanishing)}])
    _source_vanishes_after_candidates(monkeypatch, vanishing)

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._reimportable_ids == [2]
    assert _FakeProcess.launched == []
    assert flow._check_reimport_done() is True     # no worker = done
    qtbot.waitUntil(lambda: flow._begin_apply.called
                    or flow._current_step == STEP_ALL_SKIPPED, timeout=2000)

    assert _enabled(db, 2) == 0
    flow._begin_apply.assert_not_called()
    assert flow._current_step == STEP_ALL_SKIPPED
    assert any("Vanished Mod" in c for _k, _t, c in shown), shown
    db.close()


# ── the shared resolver ──────────────────────────────────────────────

def test_resolver_prefers_json_source_then_source_path_then_archive(tmp_path):
    from cdumm.engine.mod_source_path import resolve_reimport_source

    game = tmp_path / "game"
    game.mkdir()
    archived = _archived_copy(game, 7)
    folder = _live_folder(tmp_path, "drop")
    archive = tmp_path / "mod.zip"
    archive.write_bytes(b"PK")
    preset = tmp_path / "source.json"
    preset.write_text("{}")
    gone = str(tmp_path / "gone.zip")

    def pick(**row):
        return resolve_reimport_source({"id": 7, **row}, game)

    assert pick(json_source=str(preset), source_path=str(folder)) == str(preset)
    assert pick(source_path=str(folder)) == str(folder)
    # An archive is handed to the worker as is, not its parent folder.
    assert pick(source_path=str(archive)) == str(archive)
    assert pick(source_path=gone, json_source=gone) == str(archived)
    assert pick(source_path=None) == str(archived)


def test_resolver_rejects_empty_folders(tmp_path):
    from cdumm.engine.mod_source_path import resolve_reimport_source

    game = tmp_path / "game"
    game.mkdir()
    empty_drop = tmp_path / "drop"
    empty_drop.mkdir()
    (game / "CDMods" / "sources" / "7").mkdir(parents=True)

    assert resolve_reimport_source(
        {"id": 7, "source_path": str(empty_drop)}, game) is None


def test_resolver_honors_cdmods_path_override(tmp_path):
    from cdumm.engine.mod_source_path import resolve_reimport_source
    from cdumm.storage.config import Config
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    game.mkdir()
    custom = tmp_path / "custom_cdmods"
    src = custom / "sources" / "7"
    src.mkdir(parents=True)
    (src / "0.paz").write_bytes(b"mod")
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    config = Config(db)
    config.set("cdmods_path", str(custom))

    assert resolve_reimport_source(
        {"id": 7, "source_path": None}, game, config=config) == str(src)
    db.close()


def test_candidates_skip_a_mod_whose_only_source_is_an_empty_folder(tmp_path):
    """The other way the two rules disagreed: Recovery counted an empty
    source folder as reimportable, and the reimport dropped it."""
    from cdumm.engine.recovery_candidates import reimport_candidates
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    game.mkdir()
    empty_drop = tmp_path / "drop"
    empty_drop.mkdir()
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, source_path) "
        "VALUES (3, 'Empty', 'paz', 1, 0, ?)", (str(empty_drop),))
    db.connection.commit()

    reimportable, skipped = reimport_candidates(db, game)
    assert reimportable == []
    assert [m["id"] for m in skipped] == [3]
    db.close()


def test_candidates_count_a_json_mod_by_its_json_source(tmp_path):
    """A JSON-patch mod whose folders are gone still reimports from its
    json_source file, so Recovery must not disable it."""
    from cdumm.engine.recovery_candidates import reimport_candidates
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    game.mkdir()
    preset = tmp_path / "source.json"
    preset.write_text("{}")
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "source_path, json_source) VALUES (4, 'Json', 'paz', 1, 0, ?, ?)",
        (str(tmp_path / "gone"), str(preset)))
    db.connection.commit()

    reimportable, skipped = reimport_candidates(db, game)
    assert [m["id"] for m in reimportable] == [4]
    assert skipped == []
    db.close()
