"""A drop that ends in the pre-checks must not hand its import context
to the next import.

``_import_with_prechecks`` arms per-import state on the window: an
accepted 'Update Mod?' parks the installed row as '<name> (updating)'
and stores its priority, enabled state, group and selected_labels;
the variant branches store ``_configurable_source`` and
``_variant_leaf_rel``. Only the import worker's launch and its
``_on_finished`` used to consume that state, so a drop that ended
without the worker (a cancelled picker, or a variant pack imported
in-process by ``import_multi_variant``) left it behind:

* the parked row kept its '(updating)' name, and the next import that
  reached the worker deleted it and took its priority, enabled state,
  group and labels;
* an accepted update through the in-process variant branches added
  the new version as a second, disabled row and left the old one
  enabled at the winning priority;
* the next plain import was marked configurable with the variant
  pack's archive as its source, and the mutex-folder leaf was glued
  onto its drop_name.

The worker's failure handler had the same gap: it gave a parked row
its name back but left the snapshotted selected_labels and a variant
pack's bundled .asi list on the window, so the next import to succeed
through the worker took the old mod's picks or installed that .asi.

These tests drive the real ``_import_with_prechecks`` (with the real
dup detection, preset/mutex detection and ``import_multi_variant``),
the real ``_launch_import_worker`` and its ``_on_finished``, and the
real Database, ModManager and Apply aggregation; the multi-pick case
also drives the real ``_queue_import`` and ``_process_next_import``.
Only the Qt dialogs, InfoBar, the tooltip, QTimer and QProcess are
stubbed; the fake QProcess stands in for the worker subprocess, whose
row the test writes before feeding CDUMM the worker's real 'done' line.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from PySide6 import QtCore

import cdumm.engine.variant_handler as vh
import cdumm.gui.fluent_window as fw
import cdumm.gui.preset_picker as pp
from cdumm.engine.apply_engine import aggregate_json_mods_into_synthetic_patches
from cdumm.engine.json_patch_handler import _apply_byte_patches
from cdumm.engine.mod_manager import ModManager
from cdumm.storage.database import Database

GAME_FILE = "gamedata/ctxtest.pabgb"
_SLOTS = (
    "_pending_update_remove_mid", "_pending_update_old_name",
    "_update_priority", "_update_enabled", "_update_group_id",
    "_pending_selected_labels", "_configurable_source",
    "_variant_leaf_rel",
)
# A worker import that ends, failed or not, also ends the variant .asi
# list. A failed one leaves the variant pre-extract folder where it is,
# as before: the Inspect page's diagnostic reads the failed path after
# the failure, and the next successful import removes the folder.
_FAILED_SLOTS = (*_SLOTS, "_pending_asi_from_variant")
_WORKER_SLOTS = (*_FAILED_SLOTS, "_pending_variant_cleanup")


# ---------------------------------------------------------------- Qt fakes
class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def disconnect(self, fn):
        self.slots.remove(fn)

    def emit(self, *a):
        for fn in list(self.slots):
            fn(*a)


class _FakeProc:
    """Stands in for the --worker import subprocess."""
    NormalExit = 0
    CrashExit = 1
    instances: ClassVar[list] = []
    # How many of the next starts fail. On Windows, Qt emits
    # errorOccurred(FailedToStart) from inside start() and never emits
    # finished(), so the fake does the same.
    start_fails: ClassVar[int] = 0

    class ExitStatus:
        NormalExit = 0
        CrashExit = 1

    class ProcessError:
        FailedToStart = 0

    def __init__(self, parent=None):
        self.readyReadStandardOutput = _Sig()
        self.readyReadStandardError = _Sig()
        self.finished = _Sig()
        self.errorOccurred = _Sig()
        self._out = b""
        self.args = []
        _FakeProc.instances.append(self)

    def setCreateProcessArgumentsModifier(self, fn):
        pass

    def start(self, exe, args):
        self.args = list(args)
        if _FakeProc.start_fails:
            _FakeProc.start_fails -= 1
            self.errorOccurred.emit(self.ProcessError.FailedToStart)

    def processId(self):
        return 4242

    def readAllStandardOutput(self):
        data, self._out = self._out, b""
        return SimpleNamespace(data=lambda: data)

    def readAllStandardError(self):
        return SimpleNamespace(data=lambda: b"")

    def deleteLater(self):
        pass

    def state(self):
        return 0

    def kill(self):
        pass

    def worker_done(self, msg: dict):
        self._out = (json.dumps(msg) + "\n").encode()
        self.readyReadStandardOutput.emit()
        self.finished.emit(0, _FakeProc.NormalExit)

    def worker_fails(self, how: str):
        """'error line': the worker reports an error, as it does for a
        corrupt archive. 'crash': it dies without reporting anything.
        'script': it refuses to run the mod's script without consent."""
        if how in ("error line", "script"):
            msg = {"type": "error", "msg": "Corrupt archive"}
            if how == "script":
                msg = {"type": "error", "msg": "Script needs consent",
                       "needs_script_consent": "install.py"}
            self._out = (json.dumps(msg) + "\n").encode()
            self.readyReadStandardOutput.emit()
            self.finished.emit(1, _FakeProc.NormalExit)
        elif how == "crash":
            self.finished.emit(-1073741819, _FakeProc.CrashExit)
        else:
            raise AssertionError(how)


class _FakeTimer:
    def __init__(self, parent=None):
        self.timeout = _Sig()

    def setInterval(self, ms):
        pass

    def start(self, *a):
        pass

    def stop(self):
        pass

    @staticmethod
    def singleShot(ms, fn):
        pass


class _InfoBar:
    @staticmethod
    def success(**k): pass

    @staticmethod
    def warning(**k): pass

    @staticmethod
    def error(**k): pass

    @staticmethod
    def info(**k): pass


class _YesBox:
    """'Update Mod?' -> the user clicks Yes."""
    titles: ClassVar[list] = []

    def __init__(self, title, body, parent=None):
        _YesBox.titles.append(title)
        self.yesButton = SimpleNamespace(setText=lambda t: None)
        self.cancelButton = SimpleNamespace(setText=lambda t: None)

    def exec(self):
        return True


class _CancelPicker:
    """Any drop-time picker -> the user clicks Cancel."""
    def __init__(self, *a, **k):
        self.selected_data = None
        self.selected_presets = None
        self.selected_paths = []

    def exec(self):
        return False


class _TickAllPresets:
    allow_all = False

    def __init__(self, presets, parent=None, **k):
        self.selected_presets = list(presets)

    def exec(self):
        return True


class _PickFirstFolder:
    def __init__(self, folders, parent=None, **k):
        self.selected_paths = [folders[0]]

    def exec(self):
        return True


class _Win:
    """Minimal stand-in for CdummWindow carrying the real methods."""
    _import_with_prechecks = fw.CdummWindow._import_with_prechecks
    _launch_import_worker = fw.CdummWindow._launch_import_worker
    _find_existing_mod = fw.CdummWindow._find_existing_mod
    _get_drop_version = fw.CdummWindow.__dict__["_get_drop_version"]
    _store_nexus_metadata_on_row = fw.CdummWindow._store_nexus_metadata_on_row
    _sync_db = fw.CdummWindow._sync_db
    _log_activity = fw.CdummWindow._log_activity

    def __init__(self, game: Path, cdmods: Path, db, mm):
        self._active_worker = None
        self._active_progress = None
        self._game_dir = game
        self._cdmods_dir = cdmods
        self._deltas_dir = cdmods / "deltas"
        self._db = db
        self._mod_manager = mm
        self._snapshot = SimpleNamespace(has_snapshot=lambda: True)
        self._import_queue = []
        self._activity_log = None
        self._nexus_updates = None

    def _process_next_import(self):
        pass

    def _refresh_all(self):
        pass

    def _make_state_tooltip(self, title):
        return SimpleNamespace(setContent=lambda *a: None,
                               setState=lambda *a: None)


# ------------------------------------------------------------ mod content
def _patch(name: str, ver: str, offset: int, val: str, label=None,
           game_file: str = GAME_FILE) -> dict:
    change = {"offset": offset, "original": "00", "patched": val}
    if label:
        change["label"] = label
    return {"name": name, "version": ver,
            "patches": [{"game_file": game_file, "changes": [change]}]}


def _pack_files(branch: str, ver: str) -> dict[str, dict]:
    """The first preset patches offset 16 with 0x11 in v1 and 0x22 in
    v2, so the byte at 16 after Apply tells which version won."""
    first = "11" if ver == "1" else "22"
    if branch == "preset":
        return {
            "Preset A.json": _patch("Preset A", ver, 16, first),
            "Preset B.json": _patch("Preset B", ver, 32, "33"),
        }
    if branch == "archive_mutex":
        return {
            "Cat A/Gear_1.json": _patch("Gear 1", ver, 16, first),
            "Cat A/Gear_2.json": _patch("Gear 2", ver, 16, "a2"),
            "Cat B/Ring_1.json": _patch("Ring 1", ver, 16, "b1"),
        }
    if branch == "mutex_folder":
        return {
            "Cat A/Gear_1.json": _patch("Gear 1", ver, 16, first),
            "Cat A/Gear_2.json": _patch("Gear 2", ver, 16, "a2"),
            "Cat B/Ring_1.json": _patch("Ring 1", ver, 64, "b1"),
            "Cat B/Ring_2.json": _patch("Ring 2", ver, 64, "b2"),
        }
    raise AssertionError(branch)


def _make_zip(drops: Path, branch: str, ver: str) -> Path:
    z = drops / f"Gilds Gear v{ver}.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for rel, data in _pack_files(branch, ver).items():
            zf.writestr(rel, json.dumps(data))
    return z


@pytest.fixture
def env(tmp_path, monkeypatch):
    systemp = tmp_path / "systemp"
    systemp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(systemp))
    _FakeProc.instances.clear()
    _FakeProc.start_fails = 0
    _YesBox.titles.clear()
    monkeypatch.setattr(fw, "MessageBox", _YesBox)
    monkeypatch.setattr(fw, "InfoBar", _InfoBar)
    monkeypatch.setattr(fw, "QTimer", _FakeTimer)
    monkeypatch.setattr(QtCore, "QProcess", _FakeProc)
    monkeypatch.setattr(QtCore, "QTimer", _FakeTimer)
    monkeypatch.setattr(fw, "worker_command",
                        lambda a: ("fake-worker.exe", list(a)))
    monkeypatch.setattr(pp, "PresetPickerDialog", _TickAllPresets)
    monkeypatch.setattr(pp, "FolderVariantDialog", _PickFirstFolder)

    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    cdmods = game / "CDMods"
    (cdmods / "deltas").mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    mm = ModManager(db, cdmods / "deltas")
    drops = tmp_path / "drops"
    drops.mkdir()
    yield SimpleNamespace(win=_Win(game, cdmods, db, mm), db=db, mm=mm,
                          drops=drops, cdmods=cdmods)
    db.close()


def _rows(db):
    return db.connection.execute(
        "SELECT id, name, enabled, priority, version, group_id FROM mods "
        "ORDER BY id").fetchall()


def _labels(db, mod_id):
    row = db.connection.execute(
        "SELECT selected_labels FROM mod_config WHERE mod_id = ?",
        (mod_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def _left_on_window(win, slots=_SLOTS):
    return {s: getattr(win, s, None) for s in slots
            if getattr(win, s, None) is not None}


def _assert_no_context_left(win):
    assert _left_on_window(win) == {}


def _import_unrelated(e):
    """Drop an unrelated plain JSON mod; it goes to the import worker,
    which writes a fresh row (next free priority, enabled)."""
    b_path = e.drops / "Lantern Glow.json"
    b_path.write_text(json.dumps(_patch(
        "Lantern Glow", "2.0", 8, "07", game_file="gamedata/other.pabgb")),
        encoding="utf-8")
    before = len(_FakeProc.instances)
    e.win._import_with_prechecks(b_path)
    assert len(_FakeProc.instances) == before + 1, "B goes to the worker"
    proc = _FakeProc.instances[-1]
    c = e.db.connection
    b_prio = e.mm.get_next_priority()
    b_id = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Lantern Glow', 'paz', 1, ?, '2.0')", (b_prio,)).lastrowid
    c.commit()
    proc.worker_done({"type": "done", "name": "Lantern Glow",
                      "mod_id": b_id})
    b = c.execute(
        "SELECT name, enabled, priority, group_id, configurable, "
        "source_path, drop_name FROM mods WHERE id = ?", (b_id,)).fetchone()
    return proc._cdumm_ctx, b_id, b_prio, b


def _assert_clean_launch(ctx):
    for k in ("update_priority", "update_enabled", "update_group_id",
              "configurable_source", "configurable_labels",
              "variant_leaf_rel"):
        assert ctx[k] is None, (k, ctx[k])


def _bytes_after_apply(db):
    synth, summary = aggregate_json_mods_into_synthetic_patches(db)
    vanilla = bytes(128)
    buf = bytearray(vanilla)
    for p in synth["patches"]:
        if p["game_file"] == GAME_FILE:
            _apply_byte_patches(buf, p["changes"],
                                signature=p.get("signature"),
                                vanilla_data=vanilla)
    return bytes(buf), [s["mod_id"] for s in summary]


# -------------------------------------------- cancel after 'Update Mod?'
def _install_old_by_hand(e):
    """An installed 'Gilds Gear' v1: enabled, in a folder group, with
    saved picks, deltas and an archived source."""
    c = e.db.connection
    gid = c.execute("INSERT INTO mod_groups (name) VALUES ('Gear')"
                    ).lastrowid
    mid = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version, "
        "group_id) VALUES ('Gilds Gear', 'paz', 1, 1, '1', ?)",
        (gid,)).lastrowid
    labels = {"[Speed] faster": True}
    c.execute("INSERT INTO mod_config (mod_id, selected_labels) "
              "VALUES (?, ?)", (mid, json.dumps(labels)))
    deltas = e.cdmods / "deltas" / str(mid)
    deltas.mkdir()
    (deltas / "x.bsdiff").write_bytes(b"delta")
    c.execute("INSERT INTO mod_deltas (mod_id, file_path, delta_path) "
              "VALUES (?, ?, ?)", (mid, GAME_FILE, str(deltas / "x.bsdiff")))
    sources = e.cdmods / "sources" / str(mid)
    sources.mkdir(parents=True)
    (sources / "Gilds Gear.json").write_text("{}", encoding="utf-8")
    c.commit()
    return mid, gid, labels, deltas, sources


def _labelled_update(e) -> Path:
    """A v2 JSON drop of 'Gilds Gear' whose labels open the toggle
    picker after 'Update Mod?'."""
    p = e.drops / "Gilds Gear.json"
    data = _patch("Gilds Gear", "2", 0, "01", label="[Speed] faster")
    data["patches"][0]["changes"].append(
        {"offset": 4, "original": "00", "patched": "02",
         "label": "[Stamina] more"})
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _cancel_drop(e, picker: str, monkeypatch) -> Path:
    """A v2 drop shaped so ``picker`` fires after 'Update Mod?', and
    that picker set to Cancel."""
    if picker == "toggle":
        monkeypatch.setattr(pp, "TogglePickerDialog", _CancelPicker)
        return _labelled_update(e)
    if picker == "preset":
        monkeypatch.setattr(pp, "PresetPickerDialog", _CancelPicker)
        d = e.drops / "Gilds Gear"
        d.mkdir()
        for nm, val in (("Fast", "01"), ("Faster", "02")):
            (d / f"{nm}.json").write_text(json.dumps(
                _patch(f"Gilds Gear {nm}", "2", 0, val)), encoding="utf-8")
        return d
    monkeypatch.setattr(pp, "FolderVariantDialog", _CancelPicker)
    return _make_zip(e.drops, "mutex_folder", "2")


@pytest.mark.parametrize("picker", ["toggle", "preset", "folder"])
def test_cancelled_update_gives_the_old_mod_back(env, monkeypatch, picker):
    e = env
    mid, gid, labels, deltas, sources = _install_old_by_hand(e)

    e.win._import_with_prechecks(_cancel_drop(e, picker, monkeypatch))

    assert _YesBox.titles == ["Update Mod?"]
    assert _FakeProc.instances == [], "a cancel launches no worker"
    assert _rows(e.db) == [(mid, "Gilds Gear", 1, 1, "1", gid)]
    _assert_no_context_left(e.win)

    # A later, unrelated import neither deletes the old mod nor takes
    # its place, state or picks.
    ctx, b_id, b_prio, b = _import_unrelated(e)
    _assert_clean_launch(ctx)
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    assert deltas.is_dir() and sources.is_dir()
    assert e.db.connection.execute(
        "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ?",
        (mid,)).fetchone()[0] == 1
    assert _labels(e.db, mid) == labels
    assert b[:4] == ("Lantern Glow", 1, b_prio, None)
    assert _labels(e.db, b_id) is None


# ------------------------------ variant packs imported without the worker
def _install_v1(e, branch: str):
    """Install v1 through the same branch, then enable it, file it in a
    folder group and give it saved picks."""
    e.win._import_with_prechecks(_make_zip(e.drops, branch, "1"))
    rows = _rows(e.db)
    assert len(rows) == 1 and _YesBox.titles == [], rows
    old_id = rows[0][0]
    c = e.db.connection
    e.mm.set_enabled(old_id, True)
    gid = c.execute("INSERT INTO mod_groups (name) VALUES ('Gear')"
                    ).lastrowid
    c.execute("UPDATE mods SET group_id = ? WHERE id = ?", (gid, old_id))
    labels = {"Gear_1.json": ["Abyss Gear 1"]}
    c.execute("INSERT INTO mod_config (mod_id, selected_labels) "
              "VALUES (?, ?)", (old_id, json.dumps(labels)))
    c.commit()
    return old_id, gid, labels


@pytest.mark.parametrize("branch", ["preset", "archive_mutex", "mutex_folder"])
def test_variant_update_replaces_the_old_version(env, branch):
    e = env
    old_id, gid, labels = _install_v1(e, branch)
    old_prio = _rows(e.db)[0][3]

    e.win._import_with_prechecks(_make_zip(e.drops, branch, "2"))

    assert _YesBox.titles == ["Update Mod?"]
    assert _FakeProc.instances == [], "variant packs import in-process"
    rows = _rows(e.db)
    assert len(rows) == 1, rows
    new_id = rows[0][0]
    assert new_id != old_id
    # v2 took v1's place: enabled, v1's load-order slot, v1's group and
    # v1's saved picks.
    assert rows[0][1:] == ("Gilds Gear", 1, old_prio, "2", gid)
    assert _labels(e.db, new_id) == labels
    _assert_no_context_left(e.win)
    out, contributors = _bytes_after_apply(e.db)
    assert contributors == [new_id]
    assert out[16] == 0x22, "v2's byte lands"

    # The next, unrelated import starts clean and leaves v2 alone.
    ctx, b_id, b_prio, b = _import_unrelated(e)
    _assert_clean_launch(ctx)
    assert _rows(e.db)[0] == (new_id, "Gilds Gear", 1, old_prio, "2", gid)
    assert b == ("Lantern Glow", 1, b_prio, None, 0, None,
                 "Lantern Glow.json")
    assert _labels(e.db, b_id) is None


@pytest.mark.parametrize("route", ["in-process", "worker"])
def test_an_old_version_that_cannot_be_removed_is_switched_off(
        env, monkeypatch, route):
    """The update is installed, but removing the old row fails. The old
    row used to stay as 'Gilds Gear (updating)', on beside the new
    version, with no message."""
    e = env
    warned = []
    monkeypatch.setattr(_InfoBar, "warning",
                        staticmethod(lambda **k: warned.append(k["content"])))
    if route == "worker":
        old_id, *_ = _install_old_by_hand(e)
    else:
        old_id, *_ = _install_v1(e, "preset")
    old_prio = _rows(e.db)[0][3]

    def _locked(mod_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(e.mm, "remove_mod", _locked)
    if route == "worker":
        e.win._import_with_prechecks(_update_drop(e, "2"))
        new_id = _finish_with_new_row(
            e, _FakeProc.instances[-1], "Gilds Gear", "2")
    else:
        e.win._import_with_prechecks(_make_zip(e.drops, "preset", "2"))
        new_id = _rows(e.db)[-1][0]

    assert new_id != old_id
    assert [r[:4] for r in _rows(e.db)] == [
        (old_id, "Gilds Gear (old version)", 0, old_prio),
        (new_id, "Gilds Gear", 1, old_prio)]
    assert warned == [
        fw.tr("main.update_old_not_removed", name="Gilds Gear")]
    assert "Gilds Gear" in warned[0]
    _assert_no_context_left(e.win)
    # The next update takes the place of the new version, not of this row.
    assert e.win._find_existing_mod(_update_drop(e, "3"))[:2] == (
        new_id, "Gilds Gear")


@pytest.mark.parametrize("route", ["in-process", "worker"])
@pytest.mark.parametrize("switched_on", [False, True])
def test_a_locked_database_only_delays_switching_the_old_version_off(
        env, monkeypatch, route, switched_on):
    """Another program holds the database while the old row should go, so
    neither it nor the new row can be written: the old one stayed on, and
    the new one off. Both are written once the database is free, but not
    while a task runs, nor over a switch the player used since."""
    e = env
    later = []
    monkeypatch.setattr(_FakeTimer, "singleShot",
                        staticmethod(lambda ms, fn: later.append(fn)))

    def _later():
        due = [fn for fn in later if getattr(
            getattr(fn, "func", None), "__name__", "") == "_write_update_state"]
        later.clear()
        for fn in due:
            fn()

    if route == "worker":
        old_id, *_ = _install_old_by_hand(e)
    else:
        old_id, *_ = _install_v1(e, "preset")
    old_prio = _rows(e.db)[0][3]
    c = e.db.connection
    c.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(e.db.db_path, isolation_level=None)
    remove = e.mm.remove_mod

    def _remove(mod_id):
        other.execute("BEGIN IMMEDIATE")
        remove(mod_id)

    monkeypatch.setattr(e.mm, "remove_mod", _remove)
    if route == "worker":
        e.win._import_with_prechecks(_update_drop(e, "2"))
        proc = _FakeProc.instances[-1]
        # The importers leave a new row switched off.
        new_id = c.execute(
            "INSERT INTO mods (name, mod_type, priority, version) "
            "VALUES ('Gilds Gear', 'paz', 9, '2')").lastrowid
        c.commit()
        proc.worker_done(
            {"type": "done", "name": "Gilds Gear", "mod_id": new_id})
    else:
        e.win._import_with_prechecks(_make_zip(e.drops, "preset", "2"))
        new_id = _rows(e.db)[-1][0]
    before = _rows(e.db)
    assert before[0][1:3] == ("Gilds Gear (updating)", 1)

    _later()                                    # still locked
    assert _rows(e.db) == before
    other.execute("ROLLBACK")
    other.close()
    e.win._active_worker = object()             # an Apply runs
    _later()
    assert _rows(e.db) == before
    e.win._active_worker = None
    new_prio = old_prio
    if switched_on:
        new_prio = before[1][3]
        e.mm.set_enabled(new_id, True)
    _later()
    assert [r[:4] for r in _rows(e.db)] == [
        (old_id, "Gilds Gear (old version)", 0, old_prio),
        (new_id, "Gilds Gear", 1, new_prio)]
    assert later == []
    assert c.execute("PRAGMA busy_timeout").fetchone() == (50,)


@pytest.mark.parametrize("branch", ["preset", "archive_mutex", "mutex_folder"])
def test_failed_variant_update_gives_the_old_mod_back(
        env, monkeypatch, branch):
    e = env
    old_id, _gid, labels = _install_v1(e, branch)
    before = _rows(e.db)

    def _fail(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(vh, "import_multi_variant", _fail)
    e.win._import_with_prechecks(_make_zip(e.drops, branch, "2"))

    assert _YesBox.titles == ["Update Mod?"]
    assert _rows(e.db) == before
    assert before[0][1] == "Gilds Gear"
    assert _labels(e.db, old_id) == labels
    _assert_no_context_left(e.win)


def test_cancel_after_folder_pick_leaves_nothing_for_the_next_import(
        env, monkeypatch):
    """Pick a folder variant, then cancel the toggle picker that
    follows. The pick had stashed the variant leaf and the archive's
    bundled .asi; neither may reach the next import."""
    e = env
    monkeypatch.setattr(pp, "TogglePickerDialog", _CancelPicker)
    z = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("helper.asi", b"MZ")
        for i, folder in enumerate(("Variant A", "Variant B")):
            zf.writestr(f"{folder}/0036/0.paz", b"PAZ")
            zf.writestr(f"{folder}/opt.json", json.dumps({
                "name": f"Speed {folder}", "version": "1",
                "patches": [{"game_file": f"gamedata/speed{i}.pabgb",
                             "changes": [
                                 {"offset": 0, "original": "00",
                                  "patched": "01", "label": "[Speed] fast"},
                                 {"offset": 4, "original": "00",
                                  "patched": "02", "label": "[Stamina] more"},
                             ]}]}))

    e.win._import_with_prechecks(z)
    assert _FakeProc.instances == [] and _rows(e.db) == []
    asi_left = getattr(e.win, "_pending_asi_from_variant", None)

    ctx, _b_id, b_prio, b = _import_unrelated(e)
    # The next import neither installs the cancelled pack's .asi nor
    # carries its variant leaf on its drop_name.
    asi_installed = (e.win._game_dir / "bin64" / "helper.asi").exists()
    assert (asi_installed, b[6]) == (False, "Lantern Glow.json")
    assert b == ("Lantern Glow", 1, b_prio, None, 0, None,
                 "Lantern Glow.json")
    _assert_clean_launch(ctx)
    assert asi_left is None


@pytest.mark.parametrize("branch", ["preset", "mutex_folder"])
def test_variant_import_leaves_nothing_for_the_next_import(env, branch):
    e = env
    e.win._import_with_prechecks(_make_zip(e.drops, branch, "1"))
    assert len(_rows(e.db)) == 1
    _assert_no_context_left(e.win)

    ctx, _b_id, b_prio, b = _import_unrelated(e)
    _assert_clean_launch(ctx)
    # Not configurable, no source borrowed from the variant pack, no
    # variant leaf on its drop_name, its own name kept.
    assert b == ("Lantern Glow", 1, b_prio, None, 0, None,
                 "Lantern Glow.json")


# --------------------------- update through a multi-pick folder picker
class _TickAllFolders:
    def __init__(self, folders, parent=None, **k):
        self.selected_paths = list(folders)

    def exec(self):
        return True


class _QueueWin(_Win):
    """Also carries the real import queue. With no worker running,
    ``_queue_import`` starts a folder picker's extra pick straight away,
    inside the drop that opened the picker, as it does in the app."""
    _queue_import = fw.CdummWindow._queue_import
    _process_next_import = fw.CdummWindow._process_next_import

    # An empty queue after a failure shows the errors on the Inspect page.
    def _run_diagnostic_then_show(self, errors, mod_path, error):
        pass

    def _show_import_errors(self, errors):
        pass


def _drop_multi_pick_update(e, monkeypatch, cancelled: str):
    """Update by dropping a pack whose two category folders patch
    different game files, tick both in the folder picker, and cancel
    the toggle picker for one of them. The other pick goes to the
    worker; the worker's proc is returned with the old mod's details.

    'extra pick': Cat B is cancelled inside the first drop's picker
    loop, then Cat A goes to the worker. 'first pick': Cat B goes to
    the worker from inside that loop, then Cat A is cancelled while
    Cat B's worker is still running."""
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    monkeypatch.setattr(pp, "FolderVariantDialog", _TickAllFolders)
    monkeypatch.setattr(pp, "TogglePickerDialog", _CancelPicker)
    old = _install_old_by_hand(e)

    labelled = "Cat B" if cancelled == "extra pick" else "Cat A"
    z = e.drops / "Gilds Gear v2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for folder, stem, gf in (("Cat A", "Armor", "gamedata/a.pabgb"),
                                 ("Cat B", "Ring", "gamedata/b.pabgb")):
            data = _patch(stem, "2", 0, "01", game_file=gf)
            if folder == labelled:
                data["patches"][0]["changes"] = [
                    {"offset": 0, "original": "00", "patched": "01",
                     "label": "[Speed] fast"},
                    {"offset": 4, "original": "00", "patched": "02",
                     "label": "[Stamina] more"}]
            zf.writestr(f"{folder}/{stem}.json", json.dumps(data))

    e.win._queue_import(z)

    assert _YesBox.titles == ["Update Mod?"]
    assert len(_FakeProc.instances) == 1, "the picked folder not cancelled"
    return _FakeProc.instances[0], old


@pytest.mark.parametrize("cancelled", ["extra pick", "first pick"])
def test_multi_pick_update_replaces_the_old_version(
        env, monkeypatch, cancelled):
    """The pick that reaches the worker must still replace the old
    version (see _drop_multi_pick_update)."""
    e = env
    proc, (_mid, gid, labels, _deltas, _sources) = _drop_multi_pick_update(
        e, monkeypatch, cancelled)
    c = e.db.connection
    new_id = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Gear', 'paz', 1, ?, '2')",
        (e.mm.get_next_priority(),)).lastrowid
    c.commit()
    proc.worker_done({"type": "done", "name": "Gear", "mod_id": new_id})

    # One row left: the new version, enabled in the old one's load-order
    # slot and group, with its saved picks.
    rows = _rows(e.db)
    assert [r[0] for r in rows] == [new_id], rows
    assert rows[0][2:] == (1, 1, "2", gid)
    assert _labels(e.db, new_id) == labels
    _assert_no_context_left(e.win)


# ------------------------------------------------- a worker that fails
# The worker's failure handler gives a parked row its name back. It
# must also end the rest of the drop's context, as the success handler
# does, or the next import that reaches the worker takes it.
@pytest.mark.parametrize("how", ["error line", "crash", "failed to start"])
def test_failed_update_leaves_nothing_for_the_next_import(env, how):
    """Accept 'Update Mod?' for a plain JSON mod and let its worker
    fail. The old mod's saved picks must not land on the next mod."""
    e = env
    mid, gid, labels, deltas, sources = _install_old_by_hand(e)
    p = e.drops / "Gilds Gear.json"
    p.write_text(json.dumps(_patch("Gilds Gear", "2", 0, "01")),
                 encoding="utf-8")
    if how == "failed to start":
        _FakeProc.start_fails = 1

    e.win._import_with_prechecks(p)
    assert _YesBox.titles == ["Update Mod?"]
    assert len(_FakeProc.instances) == 1, "the update goes to the worker"
    if how != "failed to start":
        _FakeProc.instances[0].worker_fails(how)
    assert e.win._active_worker is None
    # The old mod is back under its own name, as before.
    assert _rows(e.db) == [(mid, "Gilds Gear", 1, 1, "1", gid)]
    left = _left_on_window(e.win, _FAILED_SLOTS)

    ctx, b_id, b_prio, b = _import_unrelated(e)
    assert _labels(e.db, b_id) is None, "the old mod's picks moved"
    assert b[:4] == ("Lantern Glow", 1, b_prio, None)
    _assert_clean_launch(ctx)
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    assert _labels(e.db, mid) == labels
    assert deltas.is_dir() and sources.is_dir()
    assert left == {}


def _variant_extracts():
    return sorted(d.name for d in
                  Path(tempfile.gettempdir()).glob("cdumm_variant_*"))


def _make_asi_variant_pack(e) -> Path:
    z = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("helper.asi", b"MZ")
        for folder in ("Variant A", "Variant B"):
            zf.writestr(f"{folder}/0036/0.paz", b"PAZ")
    return z


@pytest.mark.parametrize("how", ["error line", "crash"])
def test_failed_variant_import_leaves_no_asi_for_the_next_import(env, how):
    """Pick a folder variant of a pack that bundles an .asi and let its
    worker fail. The next mod imported must not install that .asi. The
    pack's extract folder stays until that next import succeeds, as
    before, so the diagnostic can still read the failed folder."""
    e = env
    e.win._import_with_prechecks(_make_asi_variant_pack(e))
    assert len(_FakeProc.instances) == 1, "the picked variant goes on"
    _FakeProc.instances[0].worker_fails(how)
    left = _left_on_window(e.win, _FAILED_SLOTS)
    extracts_after_failure = _variant_extracts()

    ctx, _b_id, b_prio, b = _import_unrelated(e)
    asi_installed = (e.win._game_dir / "bin64" / "helper.asi").exists()
    assert asi_installed is False, "the failed pack's .asi was installed"
    assert b == ("Lantern Glow", 1, b_prio, None, 0, None,
                 "Lantern Glow.json")
    _assert_clean_launch(ctx)
    assert left == {}
    assert len(extracts_after_failure) == 1, "removed at the failure"
    assert _variant_extracts() == []


class _RecordingTimer(_FakeTimer):
    """Keeps QTimer.singleShot callbacks so the test can run them."""
    pending: ClassVar[list] = []

    @staticmethod
    def singleShot(ms, fn):
        _RecordingTimer.pending.append(fn)


def test_failed_variant_import_leaves_its_folder_for_the_diagnostic(
        env, monkeypatch):
    """When the queue is empty after a failed import, the Inspect page's
    diagnostic runs on the failed path. For a folder-variant pick that
    path is the picked folder inside the pack's extract, so the extract
    must still be there when the diagnostic starts."""
    from cdumm.engine.mod_diagnostics import diagnose_mod

    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    _RecordingTimer.pending.clear()
    monkeypatch.setattr(fw, "QTimer", _RecordingTimer)
    seen = []

    def _diagnose(errors, mod_path, error):
        mod_path = Path(mod_path)
        seen.append((mod_path, mod_path.is_dir(), diagnose_mod(
            mod_path, e.win._game_dir, e.db.db_path, error)))

    e.win._run_diagnostic_then_show = _diagnose
    e.win._show_import_errors = lambda errors: seen.append(None)

    e.win._import_with_prechecks(_make_asi_variant_pack(e))
    assert len(_FakeProc.instances) == 1, "the picked variant goes on"
    _FakeProc.instances[0].worker_fails("error line")
    # The failure handler's QTimer.singleShot(100, _process_next_import)
    for fn in list(_RecordingTimer.pending):
        fn()

    assert len(seen) == 1 and seen[0] is not None, seen
    mod_path, existed, report = seen[0]
    assert mod_path.parent.name.startswith("cdumm_variant_"), mod_path
    assert existed, "the diagnostic ran on a deleted folder"
    assert "does not exist" not in report, report


@pytest.mark.parametrize("cancelled", ["extra pick", "first pick"])
def test_multi_pick_update_failed_worker_gives_the_old_mod_back(
        env, monkeypatch, cancelled):
    """As test_multi_pick_update_replaces_the_old_version, but the pick
    that reaches the worker fails. In 'first pick', Cat A's cancel left
    the context to Cat B's running worker; its failure must end it."""
    e = env
    proc, (mid, gid, labels, deltas, sources) = _drop_multi_pick_update(
        e, monkeypatch, cancelled)

    proc.worker_fails("error line")

    assert _rows(e.db) == [(mid, "Gilds Gear", 1, 1, "1", gid)]
    assert _labels(e.db, mid) == labels
    left = _left_on_window(e.win, _FAILED_SLOTS)
    ctx, b_id, b_prio, b = _import_unrelated(e)
    assert _labels(e.db, b_id) is None, "the old mod's picks moved"
    assert b[:4] == ("Lantern Glow", 1, b_prio, None)
    _assert_clean_launch(ctx)
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    assert deltas.is_dir() and sources.is_dir()
    assert left == {}


@pytest.mark.parametrize("fails", ["extra pick", "first pick"])
def test_a_failed_pick_leaves_the_running_pick_its_context(
        env, monkeypatch, fails):
    """Tick both category folders of a pack that bundles an .asi. The
    extra pick's worker starts inside the picker loop and the first
    pick's starts after it, so both run at once. Whichever fails first,
    the other keeps its extracted folder, and its success installs the
    pack's .asi, as before."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    monkeypatch.setattr(pp, "FolderVariantDialog", _TickAllFolders)
    z = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("helper.asi", b"MZ")
        zf.writestr("Cat A/0036/0.paz", b"PAZ")
        zf.writestr("Cat B/0037/0.paz", b"PAZ")

    e.win._queue_import(z)
    assert len(_FakeProc.instances) == 2, "both picks go to the worker"
    extra, first = _FakeProc.instances
    assert (Path(extra.args[2]).name, Path(first.args[2]).name) == (
        "Cat B", "Cat A")
    failed, running = ((extra, first) if fails == "extra pick"
                       else (first, extra))
    running_path = Path(running.args[2])

    failed.worker_fails("error line")
    assert running_path.is_dir(), "the running worker's folder was deleted"

    c = e.db.connection
    new_id = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Speed Pack', 'paz', 1, ?, '1')",
        (e.mm.get_next_priority(),)).lastrowid
    c.commit()
    running.worker_done({"type": "done", "name": "Speed Pack",
                         "mod_id": new_id})
    assert (e.win._game_dir / "bin64" / "helper.asi").exists(), (
        "the pack's .asi was not installed")
    assert not running_path.exists(), "removed after the running import"
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


class _ToggleWhileExtraPickFails:
    """Cat A's toggle picker. While it is open, Cat B's worker (the
    extra pick's, started inside the folder picker loop) fails, so its
    finished signal arrives in the dialog's event loop. Then the user
    clicks Install ('confirm') or Cancel ('cancel')."""
    confirm: ClassVar[bool] = True
    seen: ClassVar[dict] = {}

    def __init__(self, data, parent=None):
        self._data = data
        self._win = parent
        self.selected_data = None
        self.selected_labels = None

    def exec(self):
        extra = _FakeProc.instances[0]
        cat_a = Path(extra.args[2]).parent / "Cat A"
        extra.worker_fails("error line")
        _ToggleWhileExtraPickFails.seen.update(
            cat_a_kept=cat_a.is_dir(),
            asi_list=getattr(self._win, "_pending_asi_from_variant", None))
        if not self.confirm:
            return False
        self.selected_data = self._data
        self.selected_labels = ["[Speed] fast", "[Stamina] more"]
        return True


@pytest.mark.parametrize("then", ["confirm", "cancel"])
def test_extra_pick_failing_while_the_first_pick_is_in_its_picker(
        env, monkeypatch, then):
    """Tick both category folders of a pack that bundles an .asi: Cat B
    holds a PAZ folder (the extra pick, whose worker starts inside the
    picker loop) and Cat A one labelled JSON (the first pick, which
    then opens the toggle picker). Cat B's worker fails while that
    picker is open. Cat A's folder and the pack's .asi list must stay
    for Cat A's import; if Cat A is cancelled instead, its exit ends
    the context and the next import gets none of it."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    monkeypatch.setattr(pp, "FolderVariantDialog", _TickAllFolders)
    monkeypatch.setattr(pp, "TogglePickerDialog", _ToggleWhileExtraPickFails)
    monkeypatch.setattr(_ToggleWhileExtraPickFails, "confirm",
                        then == "confirm")
    monkeypatch.setattr(_ToggleWhileExtraPickFails, "seen", {})
    z = e.drops / "Speed Pack.zip"
    data = _patch("Armor", "1", 0, "01", game_file="gamedata/a.pabgb")
    data["patches"][0]["changes"] = [
        {"offset": 0, "original": "00", "patched": "01",
         "label": "[Speed] fast"},
        {"offset": 4, "original": "00", "patched": "02",
         "label": "[Stamina] more"}]
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("helper.asi", b"MZ")
        zf.writestr("Cat A/Armor.json", json.dumps(data))
        zf.writestr("Cat B/0037/0.paz", b"PAZ")

    e.win._queue_import(z)
    seen = _ToggleWhileExtraPickFails.seen
    assert Path(_FakeProc.instances[0].args[2]).name == "Cat B"
    assert seen["cat_a_kept"], "Cat A's folder was deleted in its picker"
    assert seen["asi_list"], "the pack's .asi list was dropped"

    if then == "cancel":
        assert len(_FakeProc.instances) == 1
        assert _left_on_window(e.win, _FAILED_SLOTS) == {}
        ctx, _b_id, b_prio, b = _import_unrelated(e)
        assert not (e.win._game_dir / "bin64" / "helper.asi").exists()
        assert b == ("Lantern Glow", 1, b_prio, None, 0, None,
                     "Lantern Glow.json")
        _assert_clean_launch(ctx)
        return

    assert len(_FakeProc.instances) == 2, "Cat A goes to the worker"
    c = e.db.connection
    new_id = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Armor', 'paz', 1, ?, '1')",
        (e.mm.get_next_priority(),)).lastrowid
    c.commit()
    _FakeProc.instances[1].worker_done(
        {"type": "done", "name": "Armor", "mod_id": new_id})
    assert (e.win._game_dir / "bin64" / "helper.asi").exists(), (
        "the pack's .asi was not installed")
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}
    assert _variant_extracts() == []


# ------------------------------- a drop while another drop still imports
# Two import workers can run at once with no dialog open: a cog variant
# swap or config apply launches its worker without checking
# _active_worker, and a multi-pick drop runs one per pick. When one of
# them finishes it sets _active_worker to None while the other still
# runs, so the next drop starts. Each drop's context belongs to that
# drop's own imports: the other drop's worker neither keeps it on the
# window nor takes it.
def _start_import_of_another_mod(e):
    """Drop an unrelated plain JSON mod and leave its worker running."""
    p = e.drops / "Lantern Glow.json"
    p.write_text(json.dumps(_patch(
        "Lantern Glow", "2.0", 8, "07", game_file="gamedata/other.pabgb")),
        encoding="utf-8")
    before = len(_FakeProc.instances)
    e.win._import_with_prechecks(p)
    assert len(_FakeProc.instances) == before + 1, "it goes to the worker"
    return _FakeProc.instances[-1]


def _swap_variant_of_another_mod(e) -> int:
    """Swap another installed mod's folder variant from its cog, the way
    mods_page does it (set the window's update slots, then launch the
    worker), and let that worker finish."""
    c = e.db.connection
    prio = e.mm.get_next_priority()
    sid = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Swap Mod', 'paz', 1, ?, '1')", (prio,)).lastrowid
    c.commit()
    leaf = e.drops / "swapleaf"
    (leaf / "0036").mkdir(parents=True)
    (leaf / "0036" / "0.paz").write_bytes(b"PAZ")
    e.win._update_priority = prio
    e.win._update_enabled = 1
    e.win._launch_import_worker(leaf, existing_mod_id=sid)
    _FakeProc.instances[-1].worker_done(
        {"type": "done", "name": "Swap Mod", "mod_id": sid})
    assert e.win._active_worker is None
    return sid


def _finish_with_new_row(e, proc, name: str, version: str = "1") -> int:
    """The worker writes a fresh row, then reports it done."""
    c = e.db.connection
    new_id = c.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES (?, 'paz', 1, ?, ?)",
        (name, e.mm.get_next_priority(), version)).lastrowid
    c.commit()
    proc.worker_done({"type": "done", "name": name, "mod_id": new_id})
    return new_id


def test_cancelled_update_while_another_drop_imports(env, monkeypatch):
    """Another drop's worker runs; a cog swap's worker finishes; the next
    drop is an accepted update whose toggle picker is cancelled. Its
    exit gives the old mod back, and the other drop's worker leaves the
    old mod, its files and its picks alone when it succeeds."""
    e = env
    mid, gid, labels, deltas, sources = _install_old_by_hand(e)
    other = _start_import_of_another_mod(e)
    _swap_variant_of_another_mod(e)

    e.win._import_with_prechecks(_cancel_drop(e, "toggle", monkeypatch))
    assert _YesBox.titles == ["Update Mod?"]
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    left = _left_on_window(e.win, _FAILED_SLOTS)

    b_id = _finish_with_new_row(e, other, "Lantern Glow", "2.0")
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid), (
        "the other drop's import removed the old mod")
    assert deltas.is_dir() and sources.is_dir()
    assert _labels(e.db, mid) == labels
    assert _labels(e.db, b_id) is None, "the old mod's picks moved"
    assert left == {}


def test_failed_update_while_another_drop_imports(env):
    """As above, but the update reaches its worker and that fails. The
    other drop's worker must not take the old mod's picks."""
    e = env
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    other = _start_import_of_another_mod(e)
    _swap_variant_of_another_mod(e)
    p = e.drops / "Gilds Gear.json"
    p.write_text(json.dumps(_patch("Gilds Gear", "2", 0, "01")),
                 encoding="utf-8")

    e.win._import_with_prechecks(p)
    assert _YesBox.titles == ["Update Mod?"]
    update = _FakeProc.instances[-1]
    assert update is not other
    update.worker_fails("error line")
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    left = _left_on_window(e.win, _FAILED_SLOTS)

    b_id = _finish_with_new_row(e, other, "Lantern Glow", "2.0")
    assert _labels(e.db, b_id) is None, "the old mod's picks moved"
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)
    assert _labels(e.db, mid) == labels
    assert left == {}


def _make_asi_category_pack(e) -> Path:
    z = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("helper.asi", b"MZ")
        zf.writestr("Cat A/0036/0.paz", b"PAZ")
        zf.writestr("Cat B/0037/0.paz", b"PAZ")
    return z


@pytest.mark.parametrize("extra_pick", ["succeeds", "fails"])
def test_cancelled_update_while_a_multi_pick_drop_imports(
        env, monkeypatch, extra_pick):
    """Tick both category folders of a pack that bundles an .asi, so
    two workers run, and queue an update drop. When the extra pick's
    worker ends, the queue starts the update while the first pick's
    worker still runs; its toggle picker is cancelled. The update's exit
    gives the old mod back, and the first pick's success leaves the old
    mod alone. If the extra pick failed, the pack's context stayed for
    the first pick, and the cancelled update must not end it: the first
    pick still installs the pack's .asi."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    monkeypatch.setattr(pp, "FolderVariantDialog", _TickAllFolders)
    mid, gid, labels, deltas, sources = _install_old_by_hand(e)
    e.win._queue_import(_make_asi_category_pack(e))
    assert len(_FakeProc.instances) == 2, "both picks go to the worker"
    extra, first = _FakeProc.instances
    update = _cancel_drop(e, "toggle", monkeypatch)
    e.win._queue_import(update)
    assert e.win._import_queue == [update]

    if extra_pick == "succeeds":
        _finish_with_new_row(e, extra, "Cat B")
    else:
        extra.worker_fails("error line")
    assert e.win._active_worker is None
    # The handler's QTimer.singleShot(100, _process_next_import):
    e.win._process_next_import()
    assert _YesBox.titles == ["Update Mod?"]
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid)

    fid = _finish_with_new_row(e, first, "Cat A")
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid), (
        "the first pick's import removed the old mod")
    assert deltas.is_dir() and sources.is_dir()
    assert _labels(e.db, mid) == labels
    assert _labels(e.db, fid) is None, "the old mod's picks moved"
    assert (e.win._game_dir / "bin64" / "helper.asi").exists(), (
        "the pack's .asi was not installed")
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


class _ToggleWhileAnotherImportEnds:
    """The update's toggle picker. While it is open, ``during`` runs:
    another drop's worker finishes in the dialog's event loop. Then the
    user clicks Install."""
    during: ClassVar = None

    def __init__(self, data, parent=None):
        self._data = data
        self.selected_data = None
        self.selected_labels = None

    def exec(self):
        _ToggleWhileAnotherImportEnds.during()
        self.selected_data = self._data
        self.selected_labels = ["[Speed] faster", "[Stamina] more"]
        return True


@pytest.mark.parametrize("other_import", ["fails", "succeeds"])
def test_another_drops_worker_ending_inside_the_update_picker(
        env, monkeypatch, other_import):
    """Another drop's worker runs; a cog swap's worker finishes; the next
    drop accepts 'Update Mod?', and while its toggle picker is open the
    other drop's worker ends. That end must leave the update's context
    (the parked row, its picks, its load-order slot) to the update,
    whose worker then replaces the old version."""
    e = env
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    other = _start_import_of_another_mod(e)
    _swap_variant_of_another_mod(e)
    seen = {}

    def _other_ends():
        if other_import == "fails":
            other.worker_fails("error line")
        else:
            seen["other_id"] = _finish_with_new_row(
                e, other, "Lantern Glow", "2.0")
        seen["rows"] = _rows(e.db)

    monkeypatch.setattr(_ToggleWhileAnotherImportEnds, "during",
                        staticmethod(_other_ends))
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _ToggleWhileAnotherImportEnds)

    e.win._import_with_prechecks(_labelled_update(e))
    assert _YesBox.titles == ["Update Mod?"]
    assert (mid, "Gilds Gear (updating)") in [r[:2] for r in seen["rows"]], (
        "the other import's end settled the update's parked row")
    update = _FakeProc.instances[-1]
    assert update is not other

    new_id = _finish_with_new_row(e, update, "Gilds Gear", "2")
    rows = {r[0]: r[1:] for r in _rows(e.db)}
    assert mid not in rows, "the old version was not removed"
    assert rows[new_id] == ("Gilds Gear", 1, 1, "2", gid)
    assert _labels(e.db, new_id) == labels
    if other_import == "succeeds":
        assert _labels(e.db, seen["other_id"]) is None
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_a_variant_swap_finishing_leaves_a_running_update_alone(env):
    """Accept 'Update Mod?' for a plain JSON mod; while its worker runs,
    a cog swap of another mod runs and finishes first. The swap's
    success must not remove the parked row or take its picks; the
    update's own success does that."""
    e = env
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    p = e.drops / "Gilds Gear.json"
    p.write_text(json.dumps(_patch("Gilds Gear", "2", 0, "01")),
                 encoding="utf-8")
    e.win._import_with_prechecks(p)
    assert _YesBox.titles == ["Update Mod?"]
    update = _FakeProc.instances[-1]

    sid = _swap_variant_of_another_mod(e)
    assert (mid, "Gilds Gear (updating)") in [r[:2] for r in _rows(e.db)], (
        "the swap's success settled the update's parked row")
    assert _labels(e.db, sid) is None, "the old mod's picks moved"

    new_id = _finish_with_new_row(e, update, "Gilds Gear", "2")
    rows = {r[0]: r[1:] for r in _rows(e.db)}
    assert mid not in rows, "the old version was not removed"
    assert rows[new_id] == ("Gilds Gear", 1, 1, "2", gid)
    assert _labels(e.db, new_id) == labels
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_failed_variant_import_while_another_drop_imports(env):
    """Pick a folder variant of a pack that bundles an .asi; a cog swap
    finishes; an unrelated drop goes to its worker; then the variant's
    worker fails. The unrelated import's success must not install the
    failed pack's .asi. The pack's extract folder outlives the failure,
    for the diagnostic, and goes with that next successful import."""
    e = env
    e.win._import_with_prechecks(_make_asi_variant_pack(e))
    assert len(_FakeProc.instances) == 1, "the picked variant goes on"
    variant = _FakeProc.instances[0]
    _swap_variant_of_another_mod(e)
    other = _start_import_of_another_mod(e)

    variant.worker_fails("error line")
    extracts_after_failure = _variant_extracts()

    _finish_with_new_row(e, other, "Lantern Glow", "2.0")
    assert not (e.win._game_dir / "bin64" / "helper.asi").exists(), (
        "the failed pack's .asi was installed")
    assert len(extracts_after_failure) == 1, "removed at the failure"
    assert _variant_extracts() == []
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


@pytest.mark.parametrize(
    "meanwhile", ["nothing", "another drop", "another drop's picker"])
def test_script_consent_relaunch_keeps_the_update(env, monkeypatch, meanwhile):
    """Accept 'Update Mod?'; the worker refuses the mod's script until the
    user agrees, and on Yes the handler relaunches the same import with
    its context 100 ms later. The relaunch's success replaces the old
    version. 'another drop': an unrelated mod is dropped and imported
    before the relaunch runs. "another drop's picker": the relaunch runs
    while that drop's toggle picker is open. Neither import takes the
    other's context."""
    e = env
    _RecordingTimer.pending.clear()
    monkeypatch.setattr(fw, "QTimer", _RecordingTimer)
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    p = e.drops / "Gilds Gear.json"
    p.write_text(json.dumps(_patch("Gilds Gear", "2", 0, "01")),
                 encoding="utf-8")
    e.win._import_with_prechecks(p)
    _FakeProc.instances[-1].worker_fails("script")
    assert len(_YesBox.titles) == 2, "'Update Mod?', then the consent prompt"
    relaunch = list(_RecordingTimer.pending)
    _RecordingTimer.pending.clear()
    assert len(relaunch) == 1

    if meanwhile == "another drop":
        ctx, b_id, b_prio, b = _import_unrelated(e)
        _assert_clean_launch(ctx)
        assert b[:4] == ("Lantern Glow", 1, b_prio, None)
        assert _labels(e.db, b_id) is None, "the old mod's picks moved"
        assert (mid, "Gilds Gear (updating)") in [
            r[:2] for r in _rows(e.db)], "the parked row was settled"
        relaunch[0]()
        again = _FakeProc.instances[-1]
    elif meanwhile == "another drop's picker":
        monkeypatch.setattr(_ToggleWhileAnotherImportEnds, "during",
                            staticmethod(relaunch[0]))
        monkeypatch.setattr(pp, "TogglePickerDialog",
                            _ToggleWhileAnotherImportEnds)
        q = e.drops / "Lantern Glow.json"
        data = _patch("Lantern Glow", "2.0", 8, "07", label="[Glow] on",
                      game_file="gamedata/other.pabgb")
        data["patches"][0]["changes"].append(
            {"offset": 12, "original": "00", "patched": "08",
             "label": "[Tint] warm"})
        q.write_text(json.dumps(data), encoding="utf-8")
        e.win._import_with_prechecks(q)
        assert len(_FakeProc.instances) == 3, "the relaunch ran in the picker"
        again, lantern = _FakeProc.instances[-2:]
        # Each launch took its own drop's context.
        assert lantern._cdumm_ctx["original_drop_path"] == q
        assert lantern._cdumm_ctx["update_priority"] is None
        assert again._cdumm_ctx["original_drop_path"] == p
        assert again._cdumm_ctx["update_priority"] == 1
        b_id = _finish_with_new_row(e, lantern, "Lantern Glow", "2.0")
        assert _rows(e.db)[-1][0] == b_id
        assert _rows(e.db)[-1][5] is None, "the old mod's group moved"
        assert (mid, "Gilds Gear (updating)") in [
            r[:2] for r in _rows(e.db)], "the parked row was settled"
    else:
        relaunch[0]()
        again = _FakeProc.instances[-1]

    assert "--allow-scripts" in again.args
    new_id = _finish_with_new_row(e, again, "Gilds Gear", "2")
    rows = {r[0]: r[1:] for r in _rows(e.db)}
    assert mid not in rows, "the old version was not removed"
    assert rows[new_id] == ("Gilds Gear", 1, 1, "2", gid)
    assert _labels(e.db, new_id) == labels
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


# ------------------- a drop that starts inside another drop's picker
# A picker's exec() runs a nested event loop. An nxm:// download that
# finishes there (_finish_nxm_download comes in through a queued
# QMetaObject.invokeMethod call) or another worker's
# QTimer.singleShot(100, _process_next_import) reaches the queue, which
# starts that file's pre-checks at once when no worker is running:
# inside the open drop's own pre-checks. That second drop is a drop of
# its own. Whether it ends without the worker or reaches it, the open
# drop keeps what it had set before its picker, and the second drop
# neither takes it nor leaves its own behind.
class _AsiQueueWin(_QueueWin):
    """Also installs a pure-ASI download the way the app does."""
    _install_asi_mod = fw.CdummWindow._install_asi_mod
    _store_asi_version = fw.CdummWindow._store_asi_version

    def _warn_asi_build_specific(self):
        pass


class _ConfirmWhileAnotherDropStarts:
    """The open drop's preset or toggle picker. While it is open,
    ``during`` runs: another file is queued for import. Then the user
    confirms the first preset, or every toggle option."""
    during: ClassVar = None

    def __init__(self, choices, parent=None, **k):
        self._choices = choices
        self.selected_data = None
        self.selected_labels = None
        self.selected_presets = None

    def exec(self):
        _ConfirmWhileAnotherDropStarts.during()
        if isinstance(self._choices, dict):  # TogglePickerDialog
            self.selected_data = self._choices
            self.selected_labels = _toggle_labels(self._choices)
        else:  # PresetPickerDialog
            self.selected_presets = [self._choices[0]]
        return True


def _toggle_labels(data: dict) -> list:
    return [c["label"] for p in data["patches"] for c in p["changes"]
            if c.get("label")]


def _asi_download(e) -> Path:
    """A pure-ASI mod, as an nxm:// download would hand it on."""
    b = e.drops / "Quick Plugin.zip"
    with zipfile.ZipFile(b, "w") as zf:
        zf.writestr("QuickPlugin.asi", b"MZ")
    return b


def _labelled_mod(e) -> Path:
    q = e.drops / "Lantern Glow.json"
    data = _patch("Lantern Glow", "2.0", 8, "07", label="[Glow] on",
                  game_file="gamedata/other.pabgb")
    data["patches"][0]["changes"].append(
        {"offset": 12, "original": "00", "patched": "08",
         "label": "[Tint] warm"})
    q.write_text(json.dumps(data), encoding="utf-8")
    return q


def _labelled_variant_pack(e) -> Path:
    """Two variant folders, each a PAZ folder plus one labelled JSON, so
    the toggle picker opens after the folder pick."""
    z = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for i, folder in enumerate(("Variant A", "Variant B")):
            zf.writestr(f"{folder}/0036/0.paz", b"PAZ")
            data = _patch(f"Speed {folder}", "1", 0, "01",
                          label="[Speed] fast",
                          game_file=f"gamedata/speed{i}.pabgb")
            data["patches"][0]["changes"].append(
                {"offset": 4, "original": "00", "patched": "02",
                 "label": "[Stamina] more"})
            zf.writestr(f"{folder}/opt.json", json.dumps(data))
    return z


def _open_drop(e, picker: str, monkeypatch) -> tuple[Path, str | None]:
    """The drop whose picker is open, and the folder it picked."""
    if picker == "preset":
        monkeypatch.setattr(pp, "PresetPickerDialog",
                            _ConfirmWhileAnotherDropStarts)
        d = e.drops / "Gilds Gear"
        d.mkdir()
        for nm, val in (("Fast", "01"), ("Faster", "02")):
            (d / f"{nm}.json").write_text(json.dumps(
                _patch(f"Gilds Gear {nm}", "2", 0, val)), encoding="utf-8")
        return d, None
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _ConfirmWhileAnotherDropStarts)
    if picker == "toggle":
        return _labelled_mod(e), None
    return _labelled_variant_pack(e), "Variant A"


@pytest.mark.parametrize("picker", ["toggle", "preset", "folder, then toggle"])
def test_an_import_ending_without_the_worker_inside_a_picker(
        env, monkeypatch, picker):
    """While the open drop's picker is open, a pure-ASI download
    arrives: it installs at once and ends without the worker. The open
    drop's launch must still carry the configurable source, variant
    leaf and drop path it had set before its picker, and its picks, and
    its row must end configurable from that source."""
    e = env
    e.win = _AsiQueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    b = _asi_download(e)
    before = {}

    def _download_arrives():
        before.update(_left_on_window(e.win, (
            "_configurable_source", "_variant_leaf_rel",
            "_original_drop_path")))
        e.win._queue_import(b, nexus_real_file_id=111, nexus_mod_id=222)

    monkeypatch.setattr(_ConfirmWhileAnotherDropStarts, "during",
                        staticmethod(_download_arrives))
    a, leaf = _open_drop(e, picker, monkeypatch)

    e.win._queue_import(a)

    assert (e.win._game_dir / "bin64" / "QuickPlugin.asi").exists(), (
        "the download was not installed")
    assert before["_original_drop_path"] == a
    assert before.get("_variant_leaf_rel") == leaf
    source = before["_configurable_source"]
    assert len(_FakeProc.instances) == 1, "the open drop goes to the worker"
    proc = _FakeProc.instances[0]
    ctx = proc._cdumm_ctx
    labels = (None if picker == "preset"
              else ["[Glow] on", "[Tint] warm"] if picker == "toggle"
              else ["[Speed] fast", "[Stamina] more"])
    assert ctx["configurable_source"] == source, ctx
    assert ctx["configurable_labels"] == labels
    assert ctx["variant_leaf_rel"] == leaf
    assert ctx["original_drop_path"] == a, "it took the download's path"

    new_id = _finish_with_new_row(e, proc, a.stem, "2")
    row = e.db.connection.execute(
        "SELECT configurable, source_path, drop_name FROM mods "
        "WHERE id = ?", (new_id,)).fetchone()
    assert row == (1, source, a.name if leaf is None
                   else f"{a.name}||{leaf}")
    assert _labels(e.db, new_id) == labels
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_an_import_reaching_the_worker_inside_an_update_picker(
        env, monkeypatch):
    """Accept 'Update Mod?' for a labelled mod; while its toggle picker
    is open, an unrelated plain mod arrives and goes to its worker. That
    worker's launch must not take the update, and its success, which
    comes first here, must leave the parked row alone. The update then
    replaces the old version, configurable from its own file."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    b = e.drops / "Quick Mod.json"
    b.write_text(json.dumps(_patch(
        "Quick Mod", "1", 8, "07", game_file="gamedata/other.pabgb")),
        encoding="utf-8")
    monkeypatch.setattr(
        _ConfirmWhileAnotherDropStarts, "during",
        staticmethod(lambda: e.win._queue_import(b)))
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _ConfirmWhileAnotherDropStarts)
    a = _labelled_update(e)

    e.win._queue_import(a)

    assert _YesBox.titles == ["Update Mod?"]
    assert len(_FakeProc.instances) == 2, "both drops go to the worker"
    other, update = _FakeProc.instances
    assert other._cdumm_ctx["original_drop_path"] == b
    assert other._cdumm_ctx["update_priority"] is None, (
        "the other drop's launch took the update")
    assert other._cdumm_ctx["configurable_source"] is None
    assert update._cdumm_ctx["update_priority"] == 1
    assert update._cdumm_ctx["configurable_source"] == str(a)
    assert update._cdumm_ctx["original_drop_path"] == a

    b_id = _finish_with_new_row(e, other, "Quick Mod")
    assert (mid, "Gilds Gear (updating)") in [r[:2] for r in _rows(e.db)], (
        "the other drop's success settled the update's parked row")
    assert _labels(e.db, b_id) is None, "the old mod's picks moved"
    new_id = _finish_with_new_row(e, update, "Gilds Gear", "2")
    rows = {r[0]: r[1:] for r in _rows(e.db)}
    assert mid not in rows, "the old version was not removed"
    assert rows[new_id] == ("Gilds Gear", 1, 1, "2", gid)
    assert rows[b_id][4] is None, "the old mod's group moved"
    assert e.db.connection.execute(
        "SELECT configurable, source_path FROM mods WHERE id = ?",
        (new_id,)).fetchone() == (1, str(a))
    assert _labels(e.db, new_id) == labels
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_a_cancelled_update_inside_another_drops_picker(env, monkeypatch):
    """While a fresh labelled mod's toggle picker is open, an update of
    an installed mod arrives: 'Update Mod?' is accepted and its preset
    picker cancelled. Its exit must give the old mod back at once, and
    the open drop's import must neither carry that update nor remove
    the old mod when it succeeds."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    mid, gid, labels, deltas, sources = _install_old_by_hand(e)
    b = _cancel_drop(e, "preset", monkeypatch)
    seen = {}

    def _update_arrives():
        e.win._queue_import(b)
        seen["rows"] = _rows(e.db)

    monkeypatch.setattr(_ConfirmWhileAnotherDropStarts, "during",
                        staticmethod(_update_arrives))
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _ConfirmWhileAnotherDropStarts)
    a = _labelled_mod(e)

    e.win._queue_import(a)

    assert _YesBox.titles == ["Update Mod?"]
    assert seen["rows"] == [(mid, "Gilds Gear", 1, 1, "1", gid)], (
        "the cancelled update left the old mod parked")
    assert len(_FakeProc.instances) == 1, "the open drop goes to the worker"
    proc = _FakeProc.instances[0]
    assert proc._cdumm_ctx["update_priority"] is None, (
        "the open drop's launch took the cancelled update")
    assert proc._cdumm_ctx["configurable_source"] == str(a)
    a_id = _finish_with_new_row(e, proc, "Lantern Glow", "2.0")
    assert _rows(e.db)[0] == (mid, "Gilds Gear", 1, 1, "1", gid), (
        "the open drop's import removed the old mod")
    assert deltas.is_dir() and sources.is_dir()
    assert _labels(e.db, mid) == labels
    assert _labels(e.db, a_id) == ["[Glow] on", "[Tint] warm"]
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_a_queued_extra_pick_ending_inside_the_first_picks_picker(
        env, monkeypatch):
    """Tick three category folders. Cat B, a PAZ folder, goes to its
    worker from inside the folder picker loop; Cat C, an ASI plugin
    with its config, waits in the queue behind it; Cat A, one labelled
    JSON, opens the toggle picker. While that is open, Cat B's worker
    fails and its QTimer.singleShot(100, _process_next_import) fires,
    so Cat C installs there and ends without the worker. Cat A's launch
    must still carry the variant leaf and configurable source it set
    before its picker."""
    e = env
    e.win = _AsiQueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    _RecordingTimer.pending.clear()
    monkeypatch.setattr(fw, "QTimer", _RecordingTimer)
    monkeypatch.setattr(pp, "FolderVariantDialog", _TickAllFolders)
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _ConfirmWhileAnotherDropStarts)
    before = {}

    def _cat_b_fails():
        before.update(_left_on_window(e.win, (
            "_configurable_source", "_variant_leaf_rel")))
        _FakeProc.instances[0].worker_fails("error line")
        while _RecordingTimer.pending:
            _RecordingTimer.pending.pop(0)()

    monkeypatch.setattr(_ConfirmWhileAnotherDropStarts, "during",
                        staticmethod(_cat_b_fails))
    z = e.drops / "Speed Pack.zip"
    data = _patch("Armor", "1", 0, "01", game_file="gamedata/a.pabgb")
    data["patches"][0]["changes"] = [
        {"offset": 0, "original": "00", "patched": "01",
         "label": "[Speed] fast"},
        {"offset": 4, "original": "00", "patched": "02",
         "label": "[Stamina] more"}]
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Cat A/Armor.json", json.dumps(data))
        zf.writestr("Cat B/0037/0.paz", b"PAZ")
        zf.writestr("Cat C/plugin.asi", b"MZ")
        zf.writestr("Cat C/plugin.json", json.dumps({"hotkey": "F5"}))

    e.win._queue_import(z)

    assert Path(_FakeProc.instances[0].args[2]).name == "Cat B"
    assert (e.win._game_dir / "bin64" / "plugin.asi").exists(), (
        "Cat C was not installed in the picker")
    assert before["_variant_leaf_rel"] == "Cat A"
    assert len(_FakeProc.instances) == 2, "Cat A goes to the worker"
    cat_a = _FakeProc.instances[1]
    ctx = cat_a._cdumm_ctx
    assert ctx["variant_leaf_rel"] == "Cat A", ctx
    assert ctx["configurable_source"] == before["_configurable_source"]
    assert ctx["configurable_labels"] == ["[Speed] fast", "[Stamina] more"]
    new_id = _finish_with_new_row(e, cat_a, "Armor")
    row = e.db.connection.execute(
        "SELECT configurable, source_path, drop_name FROM mods "
        "WHERE id = ?", (new_id,)).fetchone()
    assert row[:2] == (1, before["_configurable_source"])
    assert row[2].endswith("||Cat A"), row
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


def test_the_queued_import_a_cancel_starts(env, monkeypatch):
    """Pick a folder variant of a pack that bundles an .asi; while the
    toggle picker that follows is open, another file is in the queue;
    then cancel. The cancel's exit starts that file's import at once,
    inside the cancelled drop's pre-checks. It starts clean, and its
    success removes the cancelled pack's extract, as the next
    successful import always has."""
    e = env
    e.win = _QueueWin(e.win._game_dir, e.cdmods, e.db, e.mm)
    q = e.drops / "Lantern Glow.json"
    q.write_text(json.dumps(_patch(
        "Lantern Glow", "2.0", 8, "07", game_file="gamedata/other.pabgb")),
        encoding="utf-8")

    class _QueueThenCancel(_CancelPicker):
        def exec(self):
            e.win._import_queue.append(q)
            return False

    monkeypatch.setattr(pp, "TogglePickerDialog", _QueueThenCancel)
    z = _labelled_variant_pack(e)
    with zipfile.ZipFile(z, "a") as zf:
        zf.writestr("helper.asi", b"MZ")

    e.win._queue_import(z)

    assert len(_FakeProc.instances) == 1, "the queued file goes to the worker"
    proc = _FakeProc.instances[0]
    _assert_clean_launch(proc._cdumm_ctx)
    assert proc._cdumm_ctx["original_drop_path"] == q
    assert len(_variant_extracts()) == 1
    b_id = _finish_with_new_row(e, proc, "Lantern Glow", "2.0")
    assert not (e.win._game_dir / "bin64" / "helper.asi").exists()
    assert e.db.connection.execute(
        "SELECT drop_name FROM mods WHERE id = ?", (b_id,)).fetchone() == (
        "Lantern Glow.json",)
    assert _variant_extracts() == [], "the cancelled pack's extract stayed"
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}


# ------------------- a second update of a mod that is still updating
def _update_drop(e, ver: str) -> Path:
    d = e.drops / f"v{ver}"
    d.mkdir()
    p = d / "Gilds Gear.json"
    p.write_text(json.dumps(_patch("Gilds Gear", ver, 0, "0" + ver)),
                 encoding="utf-8")
    return p


@pytest.mark.parametrize("outcome", ["both fail", "both succeed"])
def test_a_second_update_while_the_first_still_imports(
        env, monkeypatch, outcome):
    """Accept 'Update Mod?' for v2; a cog swap finishes while its worker
    runs, so the queue starts the next drop: v3 of the same mod. Its
    only match is the row v2's import has parked, a near match by name.
    Once the user picks updating it, v3 is turned away with the busy
    message instead of parking that row a second time. The mod then
    ends as one row under its own name, whatever v2's import does. If a
    second update worker does start, the test gives it the same outcome
    as v2's."""
    e = env
    warned = []
    monkeypatch.setattr(_InfoBar, "warning",
                        staticmethod(lambda **k: warned.append(k["title"])))
    mid, gid, labels, _deltas, _sources = _install_old_by_hand(e)
    e.win._import_with_prechecks(_update_drop(e, "2"))
    first = _FakeProc.instances[-1]
    _swap_variant_of_another_mod(e)
    before = len(_FakeProc.instances)

    e.win._import_with_prechecks(_update_drop(e, "3"))

    second = _FakeProc.instances[before:]
    for proc, ver in ((first, "2"), *((p, "3") for p in second)):
        if outcome == "both fail":
            proc.worker_fails("error line")
        else:
            _finish_with_new_row(e, proc, "Gilds Gear", ver)
    gilds = [r for r in _rows(e.db) if r[1].startswith("Gilds Gear")]
    if outcome == "both fail":
        assert gilds == [(mid, "Gilds Gear", 1, 1, "1", gid)]
        assert _labels(e.db, mid) == labels
    else:
        assert len(gilds) == 1, gilds
        assert gilds[0][1:] == ("Gilds Gear", 1, 1, "2", gid)
        assert _labels(e.db, gilds[0][0]) == labels
    assert second == [], "the second update went to the worker"
    assert _YesBox.titles == [
        "Update Mod?", fw.tr("import.similar_mod_title")]
    assert warned == [fw.tr("main.busy")]
    assert _left_on_window(e.win, _WORKER_SLOTS) == {}
