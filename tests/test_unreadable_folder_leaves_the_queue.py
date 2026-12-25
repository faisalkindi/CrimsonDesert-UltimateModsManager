"""A folder that can't be read doesn't hold up the import queue.

The queue looked into every folder before it took anything off, so one the
system doesn't let the player open raised there: nothing was said, it stayed
in the queue, and each later drop stopped at it again.

The window is a stand-in with CdummWindow's own queue and batch code. Only
the worker process and the part that asks the player are fakes; the folder is
a real one without the right to list it.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6 import QtCore

import cdumm.gui.fluent_window as fw
from cdumm import i18n


class _Proc:
    def __init__(self, _parent=None):
        self.args = None
        for name in ("readyReadStandardOutput", "readyReadStandardError",
                     "finished", "errorOccurred"):
            setattr(self, name, SimpleNamespace(connect=lambda fn: None))

    def setCreateProcessArgumentsModifier(self, fn):
        pass

    def processId(self):
        return 1

    def start(self, _exe, args):
        self.args = args


class _Win:
    _queue_import = fw.CdummWindow._queue_import
    _process_next_import = fw.CdummWindow._process_next_import
    _launch_batch_import = fw.CdummWindow._launch_batch_import
    _note_import_error = fw.CdummWindow._note_import_error

    def __init__(self, tmp_path: Path):
        self._game_dir = tmp_path / "game"
        (self._game_dir / "bin64").mkdir(parents=True)
        self._db = SimpleNamespace(db_path=tmp_path / "cdumm.db")
        self._deltas_dir = tmp_path / "deltas"
        self._mod_manager = None
        self._active_worker = None
        self._import_queue = []
        self.asked = []
        self.told = []

    def _import_with_prechecks(self, path):
        self.asked.append(path.name)

    def _show_import_errors(self, errors):
        self.told.extend(errors)

    def _make_state_tooltip(self, _title):
        return SimpleNamespace(setContent=lambda *a: None)

    def batch(self) -> list[str]:
        """The names the import worker was started with."""
        listing = Path(self._active_worker.args[2])
        return [Path(p).name for p in
                listing.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setattr(QtCore, "QProcess", _Proc)
    monkeypatch.setattr(fw, "worker_command", lambda a: ("worker", list(a)))
    return _Win(tmp_path)


@pytest.fixture(params=["the folder", "one inside it"])
def denied(tmp_path, request):
    """A mod folder this user may not list, or with such a folder in it."""
    mod = tmp_path / "Locked Mod"
    shut = mod if request.param == "the folder" else mod / "0036"
    shut.mkdir(parents=True)
    (shut / "a.json").write_text("{}", encoding="utf-8")
    if sys.platform == "win32":
        import getpass
        who = getpass.getuser()
        subprocess.run(["icacls", str(shut), "/deny", f"{who}:(RD)"],
                       check=True, capture_output=True)
    else:
        shut.chmod(0)
    try:
        try:
            next(shut.iterdir(), None)
        except PermissionError:
            yield mod, shut.name
        else:
            pytest.skip("this user may read every folder")
    finally:
        if sys.platform == "win32":
            subprocess.run(["icacls", str(shut), "/remove:d", who],
                           check=True, capture_output=True)
        else:
            shut.chmod(0o700)


def _json_mod(folder: Path, name: str) -> Path:
    p = folder / f"{name}.json"
    p.write_text(json.dumps({"name": name, "version": "1", "patches": [{
        "game_file": f"gamedata/{name}.pabgb", "changes": [
            {"offset": 0, "original": "00", "patched": "01"}]}]}),
        encoding="utf-8")
    return p


def _said(name: str) -> list[str]:
    said = (f"Locked Mod: CDUMM can't read {name}. Check that you can open "
            "it, then drop the mod again.")
    return [said]


def test_the_others_are_imported_and_the_folder_is_named(
        win, tmp_path, denied):
    folder, name = denied
    win._import_queue = [
        folder, _json_mod(tmp_path, "Lantern"), _json_mod(tmp_path, "Torch")]

    win._process_next_import()
    assert win.batch() == ["Lantern.json", "Torch.json"]
    assert win._import_queue == []

    win._active_worker = None           # the batch ends
    win._process_next_import()
    assert win.told == _said(name)
    assert folder.is_dir()


def test_dropped_alone_it_is_named_and_the_next_drop_works(
        win, tmp_path, denied):
    folder, name = denied
    win._queue_import(folder)
    assert win.told == _said(name)
    assert win._import_queue == [] and win.asked == []

    win._queue_import(_json_mod(tmp_path, "Lantern"))
    assert win.asked == ["Lantern.json"]
    assert win.told == _said(name), "told twice"


def test_a_folder_that_can_be_read_is_imported(win, tmp_path):
    mod = tmp_path / "Open Mod"
    (mod / "files" / "deep").mkdir(parents=True)
    win._queue_import(mod)
    assert win.asked == ["Open Mod"] and win.told == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_a_junction_back_to_the_folder_is_no_unreadable_folder(win, tmp_path):
    mod = tmp_path / "Loop Mod"
    mod.mkdir()
    loop = mod / "loop"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(loop), str(mod)],
                   check=True, capture_output=True)
    try:
        win._queue_import(mod)
        assert win.asked == ["Loop Mod"] and win.told == []
    finally:
        loop.rmdir()        # the junction, not what it leads to


def test_the_message_is_shown_in_the_players_language():
    before = i18n.current_language()
    try:
        for code, _name in i18n.available_languages():
            i18n.load(code)
            shown = i18n.localize(_said("0036")[0])
            assert "0036" in shown and shown.startswith("Locked Mod: ")
            assert (shown == _said("0036")[0]) == (code == "en"), code
    finally:
        i18n.load(before)
