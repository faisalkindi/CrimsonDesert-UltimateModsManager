"""Imports that overlap, with real worker processes on a made-up game.

Every plain method of the real window on a QObject, so there is no window. Only Qt's boxes, bars
and pickers are answered here. A worker is held back by suspending its process, so it is certain
which one ends first. test_import_owner.py goes through the other orders with stand-ins.
"""
import tempfile
import zipfile
from contextlib import suppress
from pathlib import Path
from types import FunctionType, SimpleNamespace
from typing import ClassVar

import psutil
import pytest
from PySide6.QtCore import QMimeData, QObject, QProcess, QTimer, QUrl
from PySide6.QtWidgets import QApplication

from cdumm import fork_guard
from cdumm.engine.mod_manager import ModManager
from cdumm.gui import fluent_window as gui
from cdumm.gui import preset_picker
from cdumm.storage.database import Database
from tests.fork.bed import make_20703_game
from tests.test_runtime_apply import _build_nested_pamt

METHODS = {name: value for name, value in gui.CdummWindow.__dict__.items()
           if isinstance(value, (FunctionType, staticmethod, classmethod))
           and (name == "dropEvent" or not name.endswith(("Event", "event", "eventFilter")))
           and name != "__init__"}


class _Box:
    """Every question is answered with yes. ``during`` runs while it is open."""
    asked, during = [], None

    def __init__(self, title, body, parent=None):
        self.asked.append(body.splitlines()[0])
        self.yesButton = self.cancelButton = SimpleNamespace(setText=lambda text: None)

    def exec(self):
        during, _Box.during = _Box.during, None
        if during:
            during()
        return True


class _Folders:
    """The folder picker. ``cancel``: the pack whose picker is cancelled, by its first folder."""
    cancel, one_of = None, ()

    def __init__(self, folders, parent=None):
        self.folders, self.selected_paths = list(folders), []

    def exec(self):
        first = self.folders[0].name
        self.selected_paths = self.folders[:1] if first in self.one_of else self.folders
        return first != self.cancel


@pytest.fixture
def win(tmp_path, monkeypatch, qtbot):
    monkeypatch.setenv("CDUMM_FORK_POLICY", "1")
    app = QApplication.instance() or QApplication([])
    temp = tmp_path / "Temp"
    temp.mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    bed = make_20703_game(tmp_path / "bed")
    db = Database(bed.database)
    db.initialize()
    quiet = SimpleNamespace(**dict.fromkeys(
        ("success", "warning", "error", "info"), lambda **kw: None))
    monkeypatch.setattr(gui, "InfoBar", quiet)
    monkeypatch.setattr(gui, "MessageBox", _Box)
    monkeypatch.setattr(_Box, "asked", [])
    monkeypatch.setattr(_Box, "during", None)
    monkeypatch.setattr(preset_picker, "FolderVariantDialog", _Folders)
    window = type("Window", (QObject,), METHODS | {
        "_make_state_tooltip": lambda self, title: SimpleNamespace(
            setContent=lambda *a: None, setState=lambda *a: None),
        "_refresh_all": lambda self: None,
        "_show_import_errors": lambda self, errors: self.shown.extend(errors),
        "_run_diagnostic_then_show": lambda self, errors, *args: self.shown.extend(errors)})()
    window._db, window._mod_manager = db, ModManager(db, bed.deltas)
    window._game_dir, window._cdmods_dir = bed.root, bed.library
    window._deltas_dir, window._vanilla_dir = bed.deltas, bed.vanilla
    window._snapshot = SimpleNamespace(has_snapshot=lambda: True)
    window._active_worker = window._active_progress = None
    window._activity_log = window._nexus_updates = None
    window._drop_overlay = SimpleNamespace(hide_overlay=lambda: None)
    window.bed, window.shown, window.temp, window.qtbot = bed, [], temp, qtbot
    window.monkeypatch = monkeypatch
    monkeypatch.setattr(_Held, "processes", [])
    yield window
    for process in _Held.processes:
        with suppress(psutil.NoSuchProcess):
            process.kill()
    for worker in window.findChildren(QProcess):
        worker.kill()
        worker.waitForFinished(5000)
    for timer in window.findChildren(QTimer):
        timer.stop()
    window.deleteLater()
    app.processEvents()
    db.close()


def _mod(speed):
    pamt, paz = _build_nested_pamt([("ui/hud/config.xml", (
        f"<config><speed>{speed}</speed><label>vanilla</label></config>\n").encode())])
    return {"0008/0.pamt": pamt, "0008/0.paz": paz}


BROKEN = {"0099/0.pamt": b"cut off"}


def _zip(win, name, **folders):
    path = win.bed.source / str(len(list(win.bed.source.iterdir()))) / f"{name}.zip"
    path.parent.mkdir()
    with zipfile.ZipFile(path, "w") as zf:
        for folder, files in folders.items():
            for member, data in files.items():
                zf.writestr(f"{folder.replace('_', ' ')}/{member}", data)
    return path


def _drop(win, *paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    win.dropEvent(SimpleNamespace(mimeData=lambda: mime))


def _worker(win, name):
    """The running worker that imports the folder or file ``name``."""
    return next((w for w in win._import_workers if name in [Path(a).name for a in w.arguments()]),
                None)


class _Held:
    """A worker that stands still until it is let go on."""
    processes: ClassVar[list] = []

    def __init__(self, worker):
        assert worker.waitForStarted(10000)
        self.tree = [psutil.Process(worker.processId())]
        self.tree[0].suspend()      # it starts no other process from here on
        self.tree += self.tree[0].children(recursive=True)
        self.processes += self.tree
        for process in self.tree[1:]:
            process.suspend()

    def go_on(self):
        for process in reversed(self.tree):
            process.resume()


def _idle(win):
    def nothing_left():
        assert win._active_worker is None and not win._import_queue and not win._import_workers
    win.qtbot.waitUntil(nothing_left, timeout=60000)
    win.qtbot.wait(250)     # the timer that shows the errors
    win.qtbot.waitUntil(nothing_left, timeout=60000)


def _library(win):
    rows = win._db.connection.execute(
        "SELECT id, name, enabled, priority, group_id FROM mods ORDER BY id").fetchall()
    assert len({row[1] for row in rows}) == len(rows), rows
    return {name: (mid, state) for mid, name, *state in rows}


def _install(win, name, speed):
    _drop(win, _zip(win, name, **{name.replace(" ", "_"): _mod(speed)}))
    _idle(win)
    con = win._db.connection
    group = con.execute("INSERT INTO mod_groups (name) VALUES ('Favourites')").lastrowid
    con.execute("UPDATE mods SET enabled = 1, group_id = ? WHERE name = ?", (group, name))
    con.commit()
    assert win.shown == []
    return _library(win)[name]


def _files(win, mid):
    return {path.relative_to(win._cdmods_dir): path.read_bytes()
            for kind in ("deltas", "sources")
            for path in (win._cdmods_dir / kind / str(mid)).rglob("*") if path.is_file()}


@pytest.mark.parametrize("ends_last", ["Cat A", "Cat B"])
def test_update_of_a_pack(win, ends_last):
    """Four folders of a pack are ticked, everything is good, and Cat B updates an installed
    mod. Cat C and Cat D wait and go through one batch worker, while one of the others stands
    still."""
    old, state = _install(win, "Cat B", 1)
    _drop(win, _zip(win, "Big Pack", **{f"Cat_{c}": _mod(n) for n, c in enumerate("ABCD", 3)}))
    assert _Box.asked == ["'Cat B' is already installed."]
    worker = _worker(win, ends_last)
    held = _Held(worker)
    win.qtbot.waitUntil(lambda: "Cat D" in _library(win), timeout=60000)
    win.qtbot.waitUntil(lambda: win._import_workers == {worker}, timeout=60000)
    held.go_on()
    _idle(win)
    assert win.shown == []
    library = _library(win)
    assert sorted(library) == ["Cat A", "Cat B", "Cat C", "Cat D"]
    new, new_state = library["Cat B"]
    assert new != old and new_state == state and _files(win, new) and not _files(win, old)
    assert list(win.temp.glob("cdumm_*")) == []


def test_refused_start_of_an_extra_pick(win):
    """The guard doesn't let Cat B's worker start. Cat A is imported all the same."""
    old, state = _install(win, "Cat B", 1)
    files, answers = _files(win, old), [True]
    with win.monkeypatch.context() as patch:
        patch.setattr(fork_guard, "stage_only", lambda: bool(answers and answers.pop()))
        _drop(win, _zip(win, "Big Pack", Cat_A=_mod(3), Cat_B=_mod(4)))
        assert answers == []
        _idle(win)
    assert [line.split(":")[0] for line in win.shown] == ["Cat B"]
    library = _library(win)
    assert sorted(library) == ["Cat A", "Cat B"]
    assert library["Cat B"] == (old, state) and _files(win, old) == files


@pytest.mark.parametrize("new_version", ["good", "broken"])
def test_queue_runs_on_inside_an_update(win, new_version):
    """Four packs are dropped at once. While the player is asked about Green Tea, a worker of
    the first pack ends, so the queue starts Red Pack on top of the question. The player
    cancels it, and Blue Pack is imported. Then Green Tea goes on, and one more mod follows."""
    old, state = _install(win, "Green Tea", 1)
    files = _files(win, old)
    win.monkeypatch.setattr(_Folders, "cancel", "Red 1")
    win.monkeypatch.setattr(_Folders, "one_of", ("Normal", "Blue 1"))
    tea = _mod(9) if new_version == "good" else BROKEN
    _drop(win, _zip(win, "First Pack", Cat_A=_mod(2), Cat_B=_mod(3)),
          _zip(win, "Green Tea", Normal=tea, Strong=tea),
          _zip(win, "Red Pack", Red_1=_mod(4), Red_2=_mod(5)),
          _zip(win, "Blue Pack", Blue_1=_mod(6), Blue_2=_mod(7)))
    held, inside = _Held(_worker(win, "Cat A")), []

    def during():
        held.go_on()
        win.qtbot.waitUntil(lambda: "Blue Pack" in _library(win), timeout=60000)
        inside.append(_library(win)["Blue Pack"][1])

    _Box.during = during
    _idle(win)
    assert _Box.asked == ["'Green Tea' is already installed."]
    assert inside and inside[0][0] == 0 and inside[0][2] is None    # nothing of Green Tea's state
    library = _library(win)
    assert sorted(library) == ["Blue Pack", "Cat A", "Cat B", "Green Tea"]
    if new_version == "good":
        assert win.shown == []
        new, new_state = library["Green Tea"]
        assert new != old and new_state == state and not _files(win, old)
    else:
        assert [line.split(":")[0] for line in win.shown] == ["Normal"]
        assert library["Green Tea"] == (old, state) and _files(win, old) == files
    _drop(win, _zip(win, "Later", Later=_mod(8)))
    _idle(win)
    assert _library(win) == library | {"Later": _library(win)["Later"]}
    assert list(win.temp.glob("cdumm_*")) == []
