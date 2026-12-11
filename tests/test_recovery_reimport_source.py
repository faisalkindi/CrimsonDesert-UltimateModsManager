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
Apply. For a folder-variant mod the archived folder only counts as the
variant the user picked, because the startup configurable scan can fill
it with the whole archive.

Real ModsPage, ModManager, Database, RecoveryFlow and configurable
scan. Faked: the worker QProcess, InfoBar, RecoveryFlow._begin_apply
(recorded, not run) and the main window (a QWidget stand-in whose
_make_state_tooltip returns a MagicMock).
"""
from __future__ import annotations

import shutil
import struct
import zipfile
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
            "source_path, json_source, drop_name, configurable) "
            "VALUES (?, ?, 'paz', 1, ?, ?, ?, ?, ?)",
            (r["id"], r["name"], r["id"], r.get("source_path"),
             r.get("json_source"), r.get("drop_name"),
             r.get("configurable", 0)))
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
    """CDMods/sources/<id>/ as the import leaves it: a copy of the
    imported files (for a variant mod, the picked variant's files)."""
    src = game / "CDMods" / "sources" / str(mod_id)
    (src / "0009").mkdir(parents=True)
    (src / "0009" / "0.paz").write_bytes(b"variant paz bytes")
    return src


def _source_path(db, mod_id: int) -> str:
    return db.connection.execute(
        "SELECT source_path FROM mods WHERE id = ?", (mod_id,)).fetchone()[0]


def _wrapped_variant_zip(
        path: Path, variants: tuple[str, ...] = ("VariantA", "VariantB"),
) -> None:
    """Two variants under one wrapper folder, each holding 0009/0.paz
    and 0009/0.pamt, so the startup scan leaves source_path on the zip."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for variant in variants:
            for name in ("0.paz", "0.pamt"):
                zf.writestr(f"VariantMod/{variant}/0009/{name}",
                            f"{variant} {name}".encode())


def _clear_utf8_flags(zp: Path) -> None:
    """Clear the UTF-8 name flag (bit 11) in every local and central
    header, as plenty of Windows archivers leave it off UTF-8 names."""
    data = bytearray(zp.read_bytes())
    with zipfile.ZipFile(zp) as zf:
        infos = zf.infolist()
        pos = zf.start_dir
    for info in infos:
        off = info.header_offset + 6
        struct.pack_into("<H", data, off,
                         struct.unpack_from("<H", data, off)[0] & ~0x800)
    for _ in infos:
        assert data[pos:pos + 4] == b"PK\x01\x02"
        struct.pack_into("<H", data, pos + 8,
                         struct.unpack_from("<H", data, pos + 8)[0] & ~0x800)
        n, m, k = struct.unpack_from("<HHH", data, pos + 28)
        pos += 46 + n + m + k
    zp.write_bytes(bytes(data))


def _cp437_reading(name: str) -> str:
    """What zipfile's default decoding makes of a UTF-8 name stored
    without the UTF-8 flag."""
    return name.encode("utf-8").decode("cp437")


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
    CDMods/sources/<id>/ is still there, and the mod's drop_name records
    no variant pick. The reimport queues that copy and reports nothing
    as left out."""
    gone_zip = tmp_path / "Downloads" / "SomeMod-123.zip"
    db, game, _win, page = _setup(tmp_path, qtbot, [
        {"id": 2, "name": "Some Mod", "source_path": str(gone_zip)}])
    archived = _archived_copy(game, 2)

    unqueued = page._ctx_batch_reimport([2], skip_confirm=True)

    assert len(_FakeProcess.launched) == 1, "no reimport worker was started"
    assert _FakeProcess.launched[0].queued() == [(2, str(archived))]
    assert unqueued == []
    db.close()


def test_recovery_reimports_every_mod_it_counts_as_reimportable(
        tmp_path, qtbot, shown):
    """A mixed selection: a mod with a live source folder, and a mod
    whose drop is gone and that records no variant pick. Recovery
    counts both as reimportable, so both must reach the worker."""
    gone_zip = tmp_path / "Downloads" / "SomeMod-123.zip"
    good = _live_folder(tmp_path, "srcA")
    db, game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 1, "name": "Good Mod", "source_path": str(good)},
        {"id": 2, "name": "Some Mod", "source_path": str(gone_zip)}])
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


# ── a folder-variant mod: only the variant the user picked ───────────

@pytest.mark.parametrize("picked", ["VariantA", "VariantB"])
def test_recovery_reimports_the_picked_variant_after_the_startup_scan(
        tmp_path, qtbot, shown, picked):
    """The import copied only the picked variant to sources/2 and
    recorded it in drop_name. At one CDUMM start while the zip still
    existed, the configurable scan replaced that copy with the whole
    archive and, the zip being wrapped, left source_path on it. The user
    then deleted the zip. Recovery must queue the picked variant's
    folder, not the folder that holds both."""
    from cdumm.engine.configurable_scanner import scan_configurable_mods

    zip_path = tmp_path / "Downloads" / "VariantMod-123.zip"
    _wrapped_variant_zip(zip_path)
    db, game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 2, "name": "Variant Mod", "source_path": str(zip_path),
         "configurable": 1,
         "drop_name": f"VariantMod-123.zip||VariantMod/{picked}"}])
    sources = _archived_copy(game, 2)

    scan_configurable_mods(db, game / "CDMods" / "sources")
    assert _source_path(db, 2) == str(zip_path)
    assert (sources / "VariantMod" / "VariantA").is_dir()
    assert (sources / "VariantMod" / "VariantB").is_dir()
    zip_path.unlink()

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._skipped_mods == []
    assert win._active_worker is not None, "no reimport worker was started"
    assert win._active_worker.queued() == [
        (2, str(sources / "VariantMod" / picked))]
    db.close()


def test_recovery_disables_a_variant_mod_whose_archived_copy_cannot_show_the_pick(
        tmp_path, qtbot, shown):
    """The zip was deleted before CDUMM started again, so sources/2
    still holds only the files copied at import. drop_name says
    VariantB, but a cog swap reimports without recopying them, so they
    could be VariantA's. Recovery must disable and name the mod rather
    than reimport a variant the user may not be using."""
    gone_zip = tmp_path / "Downloads" / "VariantMod-123.zip"
    good = _live_folder(tmp_path, "srcA")
    db, game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 1, "name": "Good Mod", "source_path": str(good)},
        {"id": 2, "name": "Variant Mod", "source_path": str(gone_zip),
         "configurable": 1,
         "drop_name": "VariantMod-123.zip||VariantMod/VariantB"}])
    _archived_copy(game, 2)

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._reimportable_ids == [1]
    assert [m["id"] for m in flow._skipped_mods] == [2]
    assert win._active_worker.queued() == [(1, str(good))]

    win._active_worker = None          # the worker for mod 1 finished
    flow._on_reimport_finished()

    assert _enabled(db, 2) == 0, "the mod must not go into Apply"
    assert _enabled(db, 1) == 1
    flow._begin_apply.assert_called_once()
    warnings = [c for kind, _t, c in shown if kind == "warning"]
    assert any("Variant Mod" in c for c in warnings), shown
    db.close()


@pytest.mark.parametrize("picked", ["여성", "남성"])
def test_recovery_finds_a_pick_recorded_from_a_zip_without_the_utf8_flag(
        tmp_path, qtbot, shown, picked):
    """Korean variant folders in a wrapped zip that stores UTF-8 names
    without the UTF-8 flag. The import's variant picker extracts the zip
    with zipfile's default decoding, which reads those names as cp437,
    so drop_name records the cp437 reading. The startup scan extracts it
    with _open_zip_utf8, so sources/2 holds the real names. Once the zip
    is deleted, Recovery must still queue the picked variant's folder."""
    from cdumm.engine.configurable_scanner import scan_configurable_mods
    from cdumm.engine.safe_extract import safe_extract_zip

    zip_path = tmp_path / "Downloads" / "VariantMod-123.zip"
    _wrapped_variant_zip(zip_path, ("여성", "남성"))
    _clear_utf8_flags(zip_path)

    # The picker's extraction: a plain zipfile.ZipFile and
    # safe_extract_zip, then the picked folder's path from the scan root.
    picker_dir = tmp_path / "picker"
    with zipfile.ZipFile(zip_path) as zf:
        safe_extract_zip(zf, picker_dir)
    rel = f"VariantMod/{_cp437_reading(picked)}"
    assert (picker_dir / rel).is_dir()
    assert not (picker_dir / "VariantMod" / picked).exists()

    db, game, win, _page = _setup(tmp_path, qtbot, [
        {"id": 2, "name": "Variant Mod", "source_path": str(zip_path),
         "configurable": 1,
         "drop_name": f"VariantMod-123.zip||{rel}"}])
    sources = _archived_copy(game, 2)

    scan_configurable_mods(db, game / "CDMods" / "sources")
    assert _source_path(db, 2) == str(zip_path)
    assert (sources / "VariantMod" / picked).is_dir()
    assert not (sources / "VariantMod" / _cp437_reading(picked)).exists()
    zip_path.unlink()

    flow = _flow(win)
    flow._begin_reimport()
    flow._stop_poll()

    assert flow._skipped_mods == []
    assert win._active_worker is not None, "no reimport worker was started"
    assert win._active_worker.queued() == [
        (2, str(sources / "VariantMod" / picked))]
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


def test_resolver_finds_the_recorded_variant_by_the_end_of_its_path(tmp_path):
    """The cog can record a variant path that starts below the archive's
    wrapper folder. Folder names with glob characters still match, and
    a path that matches no folder, or more than one, gives None."""
    from cdumm.engine.mod_source_path import resolve_reimport_source

    game = tmp_path / "game"
    game.mkdir()
    src = game / "CDMods" / "sources" / "7"
    for variant in ("[1.5x] Fast", "[2x] Fast"):
        (src / "Wrapper" / variant / "0009").mkdir(parents=True)
        (src / "Wrapper" / variant / "0009" / "0.paz").write_bytes(b"x")
    picked = src / "Wrapper" / "[2x] Fast"

    def pick(rel):
        return resolve_reimport_source(
            {"id": 7, "drop_name": f"Fast.zip||{rel}"}, game)

    assert pick("Wrapper/[2x] Fast") == str(picked)
    assert pick("[2x] Fast") == str(picked)
    assert pick("Wrapper/[3x] Fast") is None
    assert pick("0009") is None          # two folders end in 0009


def test_resolver_undoes_a_cp437_reading_of_the_recorded_variant(tmp_path):
    """A pick recorded from a zip without the UTF-8 flag can hold the
    cp437 reading of a UTF-8 name, while sources/<id> holds the real
    name. When the recorded path matches no folder, the resolver tries
    it once more with that reading undone. ASCII names, and names that
    have no such reading, match only as recorded, and when they match
    no folder the resolver gives None instead of raising."""
    from cdumm.engine.mod_source_path import resolve_reimport_source

    game = tmp_path / "game"
    game.mkdir()
    src = game / "CDMods" / "sources" / "7"
    for variant in ("여성", "남성", "Größe", "Plain"):
        (src / "Wrapper" / variant / "0009").mkdir(parents=True)
        (src / "Wrapper" / variant / "0009" / "0.paz").write_bytes(b"x")

    def pick(rel):
        return resolve_reimport_source(
            {"id": 7, "drop_name": f"Cjk.zip||{rel}"}, game)

    assert pick("Wrapper/" + _cp437_reading("여성")) == str(src / "Wrapper" / "여성")
    assert pick(_cp437_reading("남성")) == str(src / "Wrapper" / "남성")
    # The real name (a flagged zip, a 7z, or a pick made in the cog on
    # sources/<id>) has no cp437 reading and matches as before.
    assert pick("Wrapper/여성") == str(src / "Wrapper" / "여성")
    # A name from a zip that really is cp437: its cp437 bytes are not
    # UTF-8, so there is nothing to undo.
    assert pick("Größe") == str(src / "Wrapper" / "Größe")
    assert pick("Plain") == str(src / "Wrapper" / "Plain")
    assert pick(_cp437_reading("기본")) is None
    # Missing picks that have no cp437 reading to undo: a Korean name
    # can't be encoded as cp437, and the cp437 bytes of Grüße aren't
    # UTF-8. Both reach the retry and must give None, not an error.
    assert pick("Wrapper/없음") is None
    assert pick("Grüße") is None


def test_resolver_does_not_guess_a_configurable_mods_variant(tmp_path):
    """A configurable mod that records no variant: the archived folder
    can't show which option the user has, so it isn't a source."""
    from cdumm.engine.mod_source_path import resolve_reimport_source

    game = tmp_path / "game"
    game.mkdir()
    archived = _archived_copy(game, 7)

    assert resolve_reimport_source(
        {"id": 7, "configurable": 1}, game) is None
    assert resolve_reimport_source(
        {"id": 7, "configurable": 0}, game) == str(archived)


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
