"""A drop whose archive the guard refuses, with the window's real queue and pre-checks.

Only Qt's boxes, the timer and the launch of the worker are stand-ins. The refusal is
the real one: without the hook no RAR may be unpacked, reading its list is allowed.
"""
import json
import zipfile
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMimeData, QUrl

from cdumm import fork_policy as policy, fork_process
from cdumm.engine.mod_manager import ModManager
from cdumm.gui import fluent_window as gui, preset_picker
from cdumm.storage.database import Database
from tests.fork.test_guard_rar import ENTRY, HEADER, result

REASON = "CDUMM only writes to its own folders and to files you chose"


class _Box:
    """Every question is answered with yes. ``during`` runs while it is open."""
    titles, during = [], None

    def __init__(self, title, body, parent=None):
        self.titles.append(title)
        self.yesButton = self.cancelButton = SimpleNamespace(setText=lambda text: None)

    def exec(self):
        during, _Box.during = _Box.during, None
        if during:
            during()
        return True


class _CancelledPicker:
    def __init__(self, *args):
        self.selected_presets = None

    def exec(self):
        return False


class _Window:
    _queue_import = gui.CdummWindow._queue_import
    _process_next_import = gui.CdummWindow._process_next_import
    _import_with_prechecks = gui.CdummWindow._import_with_prechecks
    _on_import_dropped = gui.CdummWindow._on_import_dropped
    _find_existing_mod = gui.CdummWindow._find_existing_mod
    _get_drop_version = gui.CdummWindow.__dict__["_get_drop_version"]
    dropEvent = gui.CdummWindow.dropEvent

    def __init__(self, root, db, manager):
        self._game_dir, self._db, self._mod_manager = root / "game", db, manager
        (self._game_dir / "bin64").mkdir(parents=True)
        self._active_worker = None
        self._snapshot = SimpleNamespace(has_snapshot=lambda: True)
        self._drop_overlay = SimpleNamespace(hide_overlay=lambda: None)
        self.launched, self.contexts, self.shown, self.later = [], [], [], []

    def _launch_import_worker(self, path, existing_mod_id=None):
        self._active_worker = object()
        self.launched.append(path.name)
        self.contexts.append([getattr(self, slot, None) for slot in (
            "_pending_update_remove_mid", "_pending_update_old_name", "_update_priority",
            "_update_enabled", "_update_group_id", "_pending_selected_labels")])
        gui._hand_on_import_context(self)

    def _launch_batch_import(self, paths):
        self._active_worker = object()
        self.launched.extend(path.name for path in paths)

    def _show_import_errors(self, errors):
        self.shown.append(errors)

    def drop(self, *paths):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        self.dropEvent(SimpleNamespace(mimeData=lambda: mime))

    def run(self):
        """Let every worker end and every timer fire until nothing is left to do."""
        for _ in range(20):
            if not self.later and not self._active_worker:
                return
            due, self.later = self.later, []
            for action in due:
                action()
            if self._active_worker:
                self._active_worker = None
                self._process_next_import()
        raise AssertionError("the queue never ends")


@pytest.fixture
def window(tmp_path, monkeypatch):
    db = Database(tmp_path / "library.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, version) "
        "VALUES (1, 'Cool Mod', 'paz', 1, 7, '1')")
    db.connection.commit()
    (tmp_path / "deltas").mkdir()
    win = _Window(tmp_path, db, ModManager(db, tmp_path / "deltas"))
    monkeypatch.setattr(_Box, "titles", [])
    monkeypatch.setattr(_Box, "during", None)
    monkeypatch.setattr(gui, "MessageBox", _Box)
    monkeypatch.setattr(preset_picker, "PresetPickerDialog", _CancelledPicker)
    monkeypatch.setattr(gui, "QTimer", SimpleNamespace(
        singleShot=lambda ms, action: win.later.append(action)))

    def seven_zip(argv, **kwargs):
        assert argv[1] == "l", "tried to unpack"
        listing = HEADER.replace("Blocks = 1", "Blocks = 2") + "".join(
            ENTRY.replace("Path = a", f"Path = {name}") for name in ("one.json", "two.json"))
        return result(out=listing.encode())

    monkeypatch.setattr(fork_process.subprocess, "run", seven_zip)
    yield win
    db.close()


def _rar(root, name="Cool Mod"):
    path = root / f"{name}.rar"
    path.write_bytes(b"sample")
    return path


def _zip(root, name, members=("a.txt",)):
    path = root / f"{name}.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for member in members:
            zf.writestr(member, json.dumps(
                {"name": member, "patches": [{"game_file": "a/b.pabgb", "changes": [
                    {"offset": 0, "original": "00", "patched": "01"}]}]}))
    return path


def _assert_kept(win, shown=("Cool Mod.rar",)):
    """The installed mod is as it was, and nothing of the refused update waits on the window."""
    assert win._db.connection.execute(
        "SELECT id, name, enabled, priority, version FROM mods").fetchall() == [
            (1, "Cool Mod", 1, 7, "1")]
    for slot in gui._DROP_CONTEXT_SLOTS:
        if slot != "_original_drop_path":
            assert getattr(win, slot, None) is None, slot
    errors = [error for batch in win.shown for error in batch]
    assert len(errors) == len(shown), errors
    for name, error in zip(shown, errors):
        assert error.startswith(name + ": ") and error.count(REASON) == 1


def test_refused_update_keeps_installed_mod(window, tmp_path):
    window.drop(_rar(tmp_path))
    window.run()
    assert _Box.titles == ["Update Mod?"]
    assert window.launched == []
    _assert_kept(window)
    window.drop(_zip(tmp_path, "Other"))
    window.run()
    assert window.launched == ["Other.zip"] and window.contexts == [[None] * 6]
    _assert_kept(window)


@pytest.mark.parametrize("name", ["Cool Mod", "New Mod"])
def test_refused_drop_loses_no_other_file(window, tmp_path, name):
    window.drop(_rar(tmp_path, name), _zip(tmp_path, "Other"), _zip(tmp_path, "Third"))
    window.run()
    assert window.launched == ["Other.zip", "Third.zip"]
    assert window.contexts == [[None] * 6] * len(window.contexts)
    _assert_kept(window, (name + ".rar",))
    assert not window._import_queue


def test_refused_update_after_cancelled_picker(window, tmp_path):
    """The first import ends inside its pre-checks, so the second runs inside them."""
    presets = _zip(tmp_path, "Presets", ("one.json", "two.json"))
    window._active_worker = object()
    window.drop(presets, _rar(tmp_path))
    assert len(window._import_queue) == 2
    window.run()
    _assert_kept(window)
    window.drop(_zip(tmp_path, "Last"))
    window.run()
    assert window.launched == ["Last.zip"] and window.contexts == [[None] * 6]
    _assert_kept(window)


def test_refused_update_during_open_question(window, tmp_path):
    """A download can finish while another drop still asks something."""
    window._db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, version) "
        "VALUES (2, 'Blue Sky', 'paz', 0, 8, '1')")
    window._db.connection.commit()
    rar = _rar(tmp_path)
    _Box.during = lambda: window._queue_import(rar)
    window.drop(_zip(tmp_path, "Blue Sky"))
    assert _Box.titles == ["Update Mod?"] * 2
    assert window.launched == ["Blue Sky.zip"]
    assert window.contexts == [[2, "Blue Sky", 8, 0, None, None]]
    assert window._db.connection.execute(
        "SELECT name FROM mods ORDER BY id").fetchall() == [("Cool Mod",), ("Blue Sky (updating)",)]
    window.run()
    errors = [error for batch in window.shown for error in batch]
    assert len(errors) == 1 and errors[0].startswith("Cool Mod.rar: ")


def test_refused_peek_reaches_the_worker(window, tmp_path, monkeypatch):
    """The list of a file on a share can be refused too. The queue goes on."""
    def refuse(*args):
        policy.refuse("a network path", event="7zip", paths=())

    monkeypatch.setattr(policy, "run_7zip", refuse)
    window._active_worker = object()
    window.drop(_zip(tmp_path, "First"), _rar(tmp_path, "Shared"))
    window.run()
    assert window.launched == ["First.zip", "Shared.rar"] and not window._import_queue
    window.drop(_zip(tmp_path, "Later"))
    window.run()
    assert window.launched == ["First.zip", "Shared.rar", "Later.zip"] and window.shown == []
