"""An import that breaks off after 'Update Mod?' gives the installed mod back.

Real queue, pre-checks, worker launch, finished handler, database and mod manager, on the
stand-ins of the upstream tests of the import context. The error is an ordinary one: the
dropped folder can't be read any more once the update was accepted.
"""
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import qfluentwidgets
from PySide6.QtWidgets import QApplication

from cdumm.platform import worker_command
from tests import test_import_context_without_worker as up
from tests.test_import_context_without_worker import env  # noqa: F401 - the fixture

GAME_FILE = "gamedata/{}.pabgb"


class _Window(up._QueueWin):
    def __init__(self, *args):
        super().__init__(*args)
        self.shown = []
        self.no_launch = None

    def _make_state_tooltip(self, title):
        if self.no_launch and self.no_launch in title:
            raise RuntimeError("no longer readable")
        return super()._make_state_tooltip(title)

    def _show_import_errors(self, errors):
        self.shown.extend(errors)

    def _run_diagnostic_then_show(self, errors, mod_path, error):
        self.shown.extend(errors)


@pytest.fixture(params=["1", "0"], ids=["companion", "policy off"])
def e(env, monkeypatch, request):  # noqa: F811
    monkeypatch.setenv("CDUMM_FORK_POLICY", request.param)
    env.win = _Window(env.win._game_dir, env.cdmods, env.db, env.mm)
    monkeypatch.setattr(up.fw, "worker_command", worker_command)
    # The companion asks the process for its error. This stand-in never has one.
    monkeypatch.setattr(up._FakeProc, "error", lambda proc: None, raising=False)
    monkeypatch.setattr(up._FakeProc, "FailedToStart", up._FakeProc.ProcessError.FailedToStart,
                        raising=False)
    monkeypatch.setattr(up.fw, "QTimer", up._RecordingTimer)
    up._RecordingTimer.pending.clear()
    monkeypatch.setattr(up.pp, "FolderVariantDialog", up._TickAllFolders)
    monkeypatch.setattr(up.pp, "TogglePickerDialog", up._ConfirmWhileAnotherDropStarts)
    monkeypatch.setattr(up._ConfirmWhileAnotherDropStarts, "during", staticmethod(lambda: None))
    env.monkeypatch = monkeypatch
    return env


def _timers():
    while up._RecordingTimer.pending:
        up._RecordingTimer.pending.pop(0)()


def _install(e, name, priority, enabled):
    """An installed mod with everything an update hands on or could lose."""
    con = e.db.connection
    group = con.execute("INSERT INTO mod_groups (name) VALUES (?)", (name + " group",)).lastrowid
    mid = con.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version, group_id) "
        "VALUES (?, 'paz', ?, ?, '1', ?)", (name, enabled, priority, group)).lastrowid
    labels = {f"[{name}] on": True}
    con.execute("INSERT INTO mod_config (mod_id, selected_labels) VALUES (?, ?)",
                (mid, json.dumps(labels)))
    files = [e.cdmods / "deltas" / str(mid) / "x.bsdiff",
             e.cdmods / "sources" / str(mid) / "_game_files" / "only copy"]
    for file in files:
        file.parent.mkdir(parents=True)
        file.write_bytes(name.encode())
    con.execute("INSERT INTO mod_deltas (mod_id, file_path, delta_path) VALUES (?, ?, ?)",
                (mid, up.GAME_FILE, str(files[0])))
    con.commit()
    return SimpleNamespace(id=mid, name=name, labels=labels, files=files,
                           state=(enabled, priority, group))


def _row(e, mid):
    return e.db.connection.execute(
        "SELECT name, enabled, priority, group_id FROM mods WHERE id = ?", (mid,)).fetchone()


def _assert_untouched(e, mod):
    assert _row(e, mod.id) == (mod.name, *mod.state)
    assert up._labels(e.db, mod.id) == mod.labels
    assert [file.read_bytes() for file in mod.files] == [mod.name.encode()] * 2
    assert e.db.connection.execute("SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ?",
                                   (mod.id,)).fetchone() == (1,)


def _assert_replaced(e, mod, new_id):
    """The new version took the place of ``mod``, with its state and picks."""
    assert _row(e, mod.id) is None
    assert _row(e, new_id) == (mod.name, *mod.state)
    assert up._labels(e.db, new_id) == mod.labels


def _assert_fresh(e, new_id, name):
    """A mod of its own: switched on by the worker, last in the order, no group, no picks."""
    last = e.db.connection.execute("SELECT MAX(priority) FROM mods").fetchone()[0]
    assert _row(e, new_id) == (name, 1, last, None)
    assert up._labels(e.db, new_id) is None


def _json(e, name, version="2", labelled=False):
    """A drop of one JSON patch. With labels it opens the toggle picker."""
    data = up._patch(name, version, 0, "01", label="[A] on" if labelled else None,
                     game_file=GAME_FILE.format(name.replace(" ", "")))
    if labelled:
        data["patches"][0]["changes"].append(
            {"offset": 4, "original": "00", "patched": "02", "label": "[B] more"})
    path = e.drops / f"{name}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _breaks_when_accepted(e, mod, how="folder"):
    """From 'Update Mod?' on, reading the mod's picks or the dropped folder fails, or the
    start of the worker does."""
    if how == "launch":
        e.win.no_launch = mod.name
        return

    def parked():
        return _row(e, mod.id)[0] != mod.name

    if how == "folder":
        real = Path.iterdir

        def iterdir(self):
            if self.name == mod.name and parked():
                raise PermissionError("no longer readable")
            return real(self)
        e.monkeypatch.setattr(Path, "iterdir", iterdir)
        return
    snapshot = up.fw._snapshot_selected_labels

    def labels(db, mid):
        if mid == mod.id:
            raise PermissionError("no longer readable")
        return snapshot(db, mid)
    e.monkeypatch.setattr(up.fw, "_snapshot_selected_labels", labels)


def _broken_drop(e, mod, how="folder"):
    folder = e.drops / mod.name
    (folder / "0036").mkdir(parents=True)
    (folder / "0036" / "0.paz").write_bytes(b"PAZ")
    _breaks_when_accepted(e, mod, how)
    return folder


ERROR = "Cool Mod: no longer readable"
WAYS = pytest.mark.parametrize("how", ["labels", "folder", "launch"])


@WAYS
def test_broken_update(e, how):
    cool = _install(e, "Cool Mod", 1, 1)
    e.win._queue_import(_broken_drop(e, cool, how))
    assert up._YesBox.titles == ["Update Mod?"] and up._FakeProc.instances == []
    _assert_untouched(e, cool)
    assert up._left_on_window(e.win, up._WORKER_SLOTS) == {}

    e.win._import_queue.append(_json(e, "Plain Mod"))
    _timers()       # the failed import starts the next one itself
    plain, = up._FakeProc.instances
    up._assert_clean_launch(plain._cdumm_ctx)
    _assert_fresh(e, up._finish_with_new_row(e, plain, "Plain Mod"), "Plain Mod")
    _timers()
    _assert_untouched(e, cool)
    assert e.win.shown == [ERROR]


@WAYS
def test_broken_update_inside_another_update(e, how):
    """The outer drop is an update too and goes on: it keeps its own old version and state,
    also when the queue starts one more import in its picker after the broken one."""
    sky, cool = _install(e, "Blue Sky", 1, 0), _install(e, "Cool Mod", 2, 1)
    broken = _broken_drop(e, cool, how)

    def during():
        e.win._queue_import(broken)
        e.win._import_queue.append(_json(e, "Plain Mod"))
        _timers()
        _assert_untouched(e, cool)
        assert _row(e, sky.id)[0] == "Blue Sky (updating)"
        assert e.win._pending_update_remove_mid == sky.id
    e.monkeypatch.setattr(up._ConfirmWhileAnotherDropStarts, "during", staticmethod(during))
    outer = _json(e, "Blue Sky", labelled=True)
    e.win._queue_import(outer)

    assert up._YesBox.titles == ["Update Mod?"] * 2
    plain, proc = up._FakeProc.instances
    up._assert_clean_launch(plain._cdumm_ctx)
    assert proc._cdumm_ctx["original_drop_path"] == outer
    assert (proc._cdumm_ctx["update_enabled"], proc._cdumm_ctx["update_priority"],
            proc._cdumm_ctx["update_group_id"]) == sky.state
    assert proc._cdumm_ctx["configurable_source"] == str(outer)
    _assert_fresh(e, up._finish_with_new_row(e, plain, "Plain Mod"), "Plain Mod")
    assert _row(e, sky.id)[0] == "Blue Sky (updating)"
    _assert_replaced(e, sky, up._finish_with_new_row(e, proc, "Blue Sky", "2"))
    _timers()
    _assert_untouched(e, cool)
    assert e.win.shown == [ERROR]
    assert up._left_on_window(e.win, up._WORKER_SLOTS) == {}


@pytest.mark.parametrize("ends", ["in the picker", "last"])
def test_broken_update_while_another_drop_imports(e, ends):
    """Blue Sky's worker runs, Plain Mod's picker is open, and in it Cool Mod breaks off."""
    sky, cool = _install(e, "Blue Sky", 1, 0), _install(e, "Cool Mod", 2, 1)
    e.win._queue_import(_json(e, "Blue Sky"))
    running, = up._FakeProc.instances
    swap = up._swap_variant_of_another_mod(e)       # frees the queue, as a cog swap does
    broken, new = _broken_drop(e, cool), {}

    def finish_running():
        new["sky"] = up._finish_with_new_row(e, running, "Blue Sky", "2")
        _assert_replaced(e, sky, new["sky"])

    def during():
        e.win._queue_import(broken)
        _assert_untouched(e, cool)
        assert _row(e, sky.id)[0] == "Blue Sky (updating)"
        if ends == "in the picker":
            finish_running()
    e.monkeypatch.setattr(up._ConfirmWhileAnotherDropStarts, "during", staticmethod(during))
    outer = _json(e, "Plain Mod", labelled=True)
    e.win._queue_import(outer)

    proc = up._FakeProc.instances[-1]
    assert proc._cdumm_ctx["original_drop_path"] == outer
    assert proc._cdumm_ctx["update_priority"] is None
    plain = up._finish_with_new_row(e, proc, "Plain Mod", "2")
    assert _row(e, plain)[3] is None and up._labels(e.db, plain) == ["[A] on", "[B] more"]
    if ends == "last":
        finish_running()
    _timers()
    _assert_untouched(e, cool)
    assert _row(e, swap)[0] == "Swap Mod" and _row(e, plain)[0] == "Plain Mod"
    assert e.win.shown == [ERROR]
    assert up._left_on_window(e.win, up._WORKER_SLOTS) == {}


def _pack(e, *folders):
    source = e.drops / "Big Pack.zip"
    with zipfile.ZipFile(source, "w") as zf:
        for i, folder in enumerate(folders):
            zf.writestr(f"{folder}/{36 + i:04}/0.paz", b"PAZ")
    return source


@pytest.mark.parametrize("outcome", ["succeeds", "fails"])
def test_broken_first_pick_leaves_the_running_one_alone(e, outcome):
    """The extra pick's worker carries the update of the pack on, so the pack stays parked
    until that worker ends."""
    pack = _install(e, "Big Pack", 1, 0)
    e.win.no_launch = "Cat A"
    e.win._queue_import(_pack(e, "Cat A", "Cat B"))
    running, = up._FakeProc.instances
    assert "Cat B" in [Path(arg).name for arg in running.args]
    assert _row(e, pack.id)[0] == "Big Pack (updating)"
    if outcome == "succeeds":
        _assert_replaced(e, pack, up._finish_with_new_row(e, running, "Big Pack", "2"))
    else:
        running.worker_fails("error line")
        _assert_untouched(e, pack)
    _timers()
    assert e.win.shown == ["Big Pack.zip: no longer readable",
                           "Cat B: Corrupt archive"][:1 + (outcome == "fails")]
    assert up._left_on_window(e.win, up._FAILED_SLOTS) == {}


@WAYS
@pytest.mark.parametrize("pack_installed", [True, False])
def test_broken_extra_pick(e, pack_installed, how):
    """Two folders of a pack are ticked. The second one updates a mod of its own and breaks
    off inside the first one's pre-checks. Both belong to one drop and share its context."""
    pack = _install(e, "Big Pack", 1, 0) if pack_installed else None
    cool = _install(e, "Cool Mod", 2, 1)
    _breaks_when_accepted(e, cool, how)
    source = _pack(e, "Cat A", "Cool Mod")
    e.win._queue_import(source)

    assert up._YesBox.titles == ["Update Mod?"] * (1 + pack_installed)
    _assert_untouched(e, cool)
    proc, = up._FakeProc.instances
    assert "Cat A" in [Path(arg).name for arg in proc.args]
    ctx = proc._cdumm_ctx
    assert ctx["variant_leaf_rel"] == "Cat A" and ctx["configurable_source"] == str(source)
    assert (ctx["update_enabled"], ctx["update_priority"], ctx["update_group_id"]) == (
        pack.state if pack else (None, None, None))
    _timers()       # the queue goes on while the first pick imports
    new_id = up._finish_with_new_row(e, proc, "Big Pack", "2")
    if pack:
        _assert_replaced(e, pack, new_id)
    else:
        _assert_fresh(e, new_id, "Big Pack")
    _timers()
    _assert_untouched(e, cool)
    assert e.win.shown == [ERROR]
    assert up._left_on_window(e.win, up._WORKER_SLOTS) == {}


class _PickAll(up._TickAllFolders):
    """The pack's folders are all ticked. The picker inside Cool Mod is cancelled."""

    def __init__(self, folders, parent=None):
        super().__init__(folders)
        self.cancelled = folders[0].parent.name == "Cool Mod"

    def exec(self):
        return not self.cancelled


class _VariantBox:
    """The base of the first variant picker, which _import_with_prechecks builds itself."""

    def __init__(self, parent=None):
        self.widget = self.viewLayout = self.yesButton = self.cancelButton = Mock()

    def exec(self):
        return False


class _NoForCoolMod(up._YesBox):
    def __init__(self, title, body, parent=None):
        super().__init__(title, body, parent)
        self.answer = "'Cool Mod'" not in body

    def exec(self):
        return self.answer


# How an extra pick that updates Cool Mod ends in its pre-checks, and what is in its folder.
ENDS = {
    "variant picker": ("V1/0036/0.paz", "V2/0036/0.paz"),
    "folder picker": ("V1/x.paz", "V2/x.paz"),
    "preset picker": ("one.json", "two.json"),
    "toggle picker": ("one.json",),
    "no": ("0037/0.paz",),
    "in-process": ("one.json", "two.json"),
}


def _extra_pick(e, *members):
    """Drop a pack of Cat A and Cool Mod with both ticked. Cool Mod's pre-checks run inside
    those of Cat A, the first pick, which then goes to its worker."""
    source = e.drops / "Big Pack.zip"
    data = up._patch("Ring", "2", 0, "01", label="[A] on", game_file=GAME_FILE.format("ring"))
    data["patches"][0]["changes"].append(
        {"offset": 4, "original": "00", "patched": "02", "label": "[B] more"})
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("Cat A/0036/0.paz", b"PAZ")
        for member in members:
            zf.writestr(f"Cool Mod/{member}", json.dumps(data) if member.endswith("json") else "PAZ")
    e.win._queue_import(source)
    return source


def _names(e):
    return [name for name, in e.db.connection.execute("SELECT name FROM mods ORDER BY id")]


@pytest.mark.parametrize("pack_installed", [True, False])
@pytest.mark.parametrize("how", ENDS)
def test_extra_pick_ends_without_a_worker(e, how, pack_installed):
    pack = _install(e, "Big Pack", 1, 0) if pack_installed else None
    cool = _install(e, "Cool Mod", 2, 1)
    app = QApplication.instance() or QApplication([])
    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", _PickAll)
    e.monkeypatch.setattr(up.pp, "TogglePickerDialog", up._CancelPicker)
    e.monkeypatch.setattr(up.pp, "PresetPickerDialog",
                          up._TickAllPresets if how == "in-process" else up._CancelPicker)
    e.monkeypatch.setattr(qfluentwidgets, "MessageBoxBase", _VariantBox)
    if how == "no":
        e.monkeypatch.setattr(up.fw, "MessageBox", _NoForCoolMod)

    source = _extra_pick(e, *ENDS[how])
    assert up._YesBox.titles == ["Update Mod?"] * (1 + pack_installed)
    if how == "in-process":
        new_cool, = [mid for mid, in e.db.connection.execute(
            "SELECT id FROM mods WHERE id > ?", (cool.id,))]
        assert _row(e, cool.id) is None and not any(file.exists() for file in cool.files)
        assert _row(e, new_cool)[1:] == cool.state
        assert up._labels(e.db, new_cool) == cool.labels
    else:
        _assert_untouched(e, cool)
    proc, = up._FakeProc.instances
    ctx = proc._cdumm_ctx
    assert ctx["original_drop_path"] == source and ctx["configurable_source"] == str(source)
    assert ctx["variant_leaf_rel"] == "Cat A"
    assert (ctx["update_enabled"], ctx["update_priority"], ctx["update_group_id"]) == (
        pack.state if pack else (None, None, None))

    new_id = up._finish_with_new_row(e, proc, "Big Pack", "2")
    _timers()
    if pack:
        _assert_replaced(e, pack, new_id)
    else:
        _assert_fresh(e, new_id, "Big Pack")
    if how == "in-process":
        assert _row(e, new_cool)[1:] == cool.state
    else:
        _assert_untouched(e, cool)
    assert len(_names(e)) == 2 and "updating" not in str(_names(e))
    assert e.win.shown == [] and up._left_on_window(e.win, up._WORKER_SLOTS) == {}
    del app


@pytest.mark.parametrize("updates", ["the pack", "Cool Mod"])
def test_extra_pick_with_a_worker(e, updates):
    """One of the two is installed: the extra pick's worker carries that update on."""
    old = _install(e, "Big Pack" if updates == "the pack" else "Cool Mod", 1, 0)
    _extra_pick(e, "0037/0.paz")
    assert up._YesBox.titles == ["Update Mod?"]
    extra, first = up._FakeProc.instances
    assert _row(e, old.id)[0] == old.name + " (updating)"
    _assert_replaced(e, old, up._finish_with_new_row(e, extra, old.name, "2"))
    _assert_fresh(e, up._finish_with_new_row(e, first, "Cat A", "2"), "Cat A")
    _timers()
    assert _names(e) == [old.name, "Cat A"]
    assert e.win.shown == [] and up._left_on_window(e.win, up._WORKER_SLOTS) == {}
