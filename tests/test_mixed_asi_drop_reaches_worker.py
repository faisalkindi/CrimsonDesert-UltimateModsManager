"""A drop that ships an ASI plugin next to game files must install both
halves, whatever the container, and a pure ASI drop must keep going to
the ASI installer.

_has_game_content looked for game files only where each container
happened to look, and never at a .json once an .asi was present. A .7z
or folder with NNNN/ trees, a zip with the trees under a wrapper folder,
a Crimson Browser files/ tree and a Format 3 .field.json all came back
False. Both drop paths then handed the mod to the ASI-only installer:
the .asi/.ini reached bin64, the game files were dropped, and the user
was told "ASI installed". The gate now counts positive game signals in
every container. A folder that does reach the worker also gets its
loaders staged, so it no longer loses the .asi instead.
"""
from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6 import QtCore

import cdumm.gui.fluent_window as fw
import cdumm.worker_process as wp
from cdumm.asi.asi_manager import AsiManager
from cdumm.engine.import_handler import (
    import_from_folder,
    set_import_progress_cb,
)
from cdumm.gui.fluent_window import _has_game_content

ASI = b"MZ" + b"\0" * 126           # inert stand-in bytes, never loaded
INI = b"[General]\nEnabled=1\n"
HUD = b"<?xml version='1.0'?><hud scale='2'/>"
F3 = json.dumps({"format": 3, "target": "skillinfo.pabgb",
                 "intents": [{"entry": "Sprint", "field": "stamina",
                              "op": "set", "new": 0}]}).encode()
BYTE_PATCH = json.dumps({
    "name": "Stamina x2",
    "patches": [{"game_file": "gamedata/playerinfo.pabgb",
                 "changes": [{"offset": 16, "original": "01",
                              "patched": "02"}]}],
}).encode()


@pytest.fixture(autouse=True)
def _english():
    """The notices are checked by their text, so don't depend on an earlier
    test having loaded the translations."""
    from cdumm.i18n import load
    load("en")


def _character_creator() -> dict[str, bytes]:
    """Character Creator 7.7's shape: a wrapper folder holding the ASI,
    mod.json, a Format 3 module and per-race unpacked 0009/0012 trees,
    with no .paz/.pamt anywhere."""
    w = "Character Creator/"
    files = {
        w + "CharacterCreatorHead.asi": ASI,
        w + "mod.json": b'{"modinfo": {"title": "Character Creator"}}',
        w + "Female Animations.field.json": F3,
    }
    for race in ("Human Female", "Goblin Male"):
        files[f"{w}{race}/0009/character/descriptors/player_001.xml"] = b"<x/>"
        files[f"{w}{race}/0012/ui/icon_race.dds"] = b"DDS " + b"\0" * 124
    return files


MIXED = {
    "root_numbered": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
        "0012/ui/hud.xml": HUD,
    },
    "wrapped_numbered": {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/0012/ui/hud.xml": HUD,
    },
    "crimson_browser": {
        "MyPlugin.asi": ASI,
        "manifest.json": json.dumps({"format": "crimson_browser_mod_v1",
                                     "id": "HudMod",
                                     "files_dir": "files"}).encode(),
        "files/0012/ui/hud.xml": HUD,
    },
    # Crimson Browser resolves files/ entries by name, so the tree need
    # not carry a numbered dir.
    "crimson_browser_unnumbered": {
        "MyPlugin.asi": ASI,
        "manifest.json": b'{"id": "HudMod"}',
        "files/ui/hud.xml": HUD,
    },
    "format3_json": {
        "MyPlugin.asi": ASI,
        "stamina.field.json": F3,
    },
    "byte_patch_json": {
        "MyPlugin.asi": ASI,
        "Stamina x2.json": BYTE_PATCH,
    },
    "character_creator": _character_creator(),
    # A game-data .ini inside a numbered dir is game content; its stem
    # matches no loader.
    "ini_in_numbered_dir": {
        "MyPlugin.asi": ASI,
        "0008/foo.ini": b"[x]\n",
    },
    # Loose replacement at the engine's internal path, no NNNN/ dir.
    "loose_game_path": {
        "MyPlugin.asi": ASI,
        "gamedata/binary__/client/bin/iteminfo.pabgb": b"\0" * 16,
    },
    # A standalone mod folder, numbered above the vanilla 0000-0035.
    "standalone_0036": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
        "0036/0.paz": b"\0" * 16,
        "0036/0.pamt": b"\0" * 16,
    },
}

PURE = {
    "asi_and_ini": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
    },
    "wrapped_with_loader_and_readme": {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/MyPlugin.ini": b"[General]\n",
        "MyMod/winmm.dll": b"MZ",
        "MyMod/README.txt": b"read me",
        "MyMod/LICENSE": b"MIT",
        "MyMod/screenshots/shot.png": b"\x89PNG",
    },
    # Crimson Weather 0.6.0: a ReShade add-on with its own .ini plus an
    # unrelated second one.
    "addon64_two_inis": {
        "CrimsonWeather.addon64": ASI,
        "CrimsonWeather.ini": b"[General]\n",
        "ReShade.ini": b"[GENERAL]\n",
    },
    "asi_with_modinfo": {
        "MyPlugin.asi": ASI,
        "modinfo.json": b'{"name": "My Plugin"}',
    },
    "addon64_with_mod_json": {
        "CrimsonWeather.addon64": ASI,
        "mod.json": b'{"modinfo": {"title": "Crimson Weather"}}',
    },
    # Files a plugin ships that no allow-list would think of. None of
    # them is game content, so none may push the drop off the ASI route.
    "readme_html": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
        "Readme.html": b"<html>read me</html>",
    },
    "json_configs": {
        "MyPlugin.asi": ASI,
        "MyPlugin.json": b'{"hotkey": "F5", "scale": 1.5}',
        "config.json": b'{"patches": "none", "format": 2}',
    },
    "toml_pdb_licence": {
        "MyPlugin.asi": ASI,
        "MyPlugin.toml": b"hotkey = 'F5'\n",
        "MyPlugin.pdb": b"\0" * 8,
        "LICENSE-MIT": b"MIT",
    },
    "root_install_bat": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
        "install.bat": b"@echo off\r\ncopy *.asi ..\\bin64\r\n",
    },
    "reshade_shaders": {
        "MyAddon.addon64": ASI,
        "reshade-shaders/Shaders/MyAddon.fx": b"// shader",
        "reshade-shaders/Textures/lut.png": b"\x89PNG",
    },
    # Per-resolution configs in folders named after a screen width. 2560/
    # and 3440/ are not game folders, so the .ini files stay with the
    # plugin.
    "resolution_dirs": {
        "MyPlugin.asi": ASI,
        "Resolutions/2560/MyPlugin.ini": INI,
        "Resolutions/3440/MyPlugin.ini": INI,
    },
    # Screen-resolution folders are four digits too, but never below
    # 1000, so a preview image or a .json config in one stays with the
    # plugin.
    "resolution_dir_preview": {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/MyPlugin.ini": INI,
        "MyMod/Resolutions/2560/preview.png": b"\x89PNG",
    },
    "resolution_dir_json": {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/Resolutions/3440/x.json": b'{"scale": 1.5}',
    },
    # Finder's "Compress" adds .DS_Store and an AppleDouble twin of every
    # file under __MACOSX/.
    "mac_finder": {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/MyPlugin.ini": INI,
        "MyMod/.DS_Store": b"\0\0\0\1Bud1",
        "__MACOSX/MyMod/._MyPlugin.asi": b"\0\5\26\7",
        "__MACOSX/MyMod/._MyPlugin.ini": b"\0\5\26\7",
        "__MACOSX/MyMod/._.DS_Store": b"\0\5\26\7",
    },
}


def _write_tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    """Write the zip the way 7-Zip and Explorer do, with an explicit
    entry for every folder."""
    dirs = sorted({rel.rsplit("/", i)[0] + "/"
                   for rel in files for i in range(1, rel.count("/") + 1)})
    with zipfile.ZipFile(path, "w") as zf:
        for d in dirs:
            zf.writestr(zipfile.ZipInfo(d), b"")
        for rel, data in files.items():
            zf.writestr(rel, data)
    return path


def _7z(path: Path, files: dict[str, bytes], stage: Path) -> Path:
    """Write the 7z with folder entries, as 7-Zip does."""
    import py7zr
    _write_tree(stage, files)
    with py7zr.SevenZipFile(path, "w") as zf:
        for item in sorted(stage.iterdir()):
            if item.is_dir():
                zf.writeall(item, item.name)
            else:
                zf.write(item, item.name)
    return path


def _make(kind: str, tmp_path: Path, name: str,
          files: dict[str, bytes]) -> Path:
    src = tmp_path / "drops"
    src.mkdir(exist_ok=True)
    if kind == "zip":
        return _zip(src / f"{name}.zip", files)
    if kind == "7z":
        return _7z(src / f"{name}.7z", files, tmp_path / f"stage_{name}")
    return _write_tree(src / name, files)


@pytest.mark.parametrize("layout", sorted(MIXED))
@pytest.mark.parametrize("kind", ["zip", "7z", "folder"])
def test_mixed_drop_counts_as_game_content(tmp_path, kind, layout):
    drop = _make(kind, tmp_path, layout, MIXED[layout])
    assert AsiManager.contains_asi(drop) is True
    assert _has_game_content(drop) is True


@pytest.mark.parametrize("layout", sorted(PURE))
@pytest.mark.parametrize("kind", ["zip", "7z", "folder"])
def test_pure_asi_drop_stays_on_the_asi_route(tmp_path, kind, layout):
    drop = _make(kind, tmp_path, layout, PURE[layout])
    assert AsiManager.contains_asi(drop) is True
    assert _has_game_content(drop) is False


@pytest.mark.parametrize("name, game", [
    ("0012/ui/hud.xml", True),     # a vanilla folder
    ("0036/ui/hud.xml", True),     # a mod's standalone folder
    ("0999/ui/hud.xml", True),
    ("1024/preview.png", False),   # a screen resolution
    ("7680/0.paz", True),          # a packed archive counts anywhere
])
def test_only_game_folder_numbers_count(name, game):
    assert fw._listing_has_game_content(
        ["MyPlugin.asi", name], lambda _jsons: False) is game


def test_7z_folder_entries_do_not_count_as_files(tmp_path):
    """The 7z branch lists folder entries too; they must be skipped."""
    import py7zr
    drop = _make("7z", tmp_path, "wrapped",
                 PURE["wrapped_with_loader_and_readme"])
    with py7zr.SevenZipFile(drop, "r") as zf:
        assert any(i.is_directory for i in zf.list())
    assert _has_game_content(drop) is False


@pytest.mark.parametrize("kind", ["zip", "7z", "folder"])
def test_json_too_big_to_read_counts_as_game_content(
        tmp_path, monkeypatch, kind):
    """A .json over the read limit is not parsed at drop time. It goes to
    the worker, which reads it properly."""
    monkeypatch.setattr(fw, "_GATE_JSON_READ_LIMIT", 16)
    drop = _make(kind, tmp_path, "big", PURE["json_configs"])
    assert _has_game_content(drop) is True


class _ReachedWorker(Exception):
    """Raised by the first call past the ASI gate."""


class _Bars:
    """Stands in for InfoBar and records each call."""

    def __init__(self):
        self.log: list[tuple[str, str]] = []

    def __getattr__(self, kind):
        def _f(*_a, **kw):
            self.log.append((kind, str(kw.get("content"))))
        return _f


def _single_drop_route(tmp_path: Path, drop: Path) -> str:
    def _past_gate():
        raise _ReachedWorker

    routed: list[Path] = []
    win = SimpleNamespace(
        _active_worker=None,
        _game_dir=tmp_path / "game",
        _snapshot=SimpleNamespace(has_snapshot=_past_gate),
        _mod_manager=None,
        _process_next_import=lambda: None,
        _install_asi_mod=lambda p, mgr=None: routed.append(p),
    )
    try:
        fw.CdummWindow._import_with_prechecks(win, drop)
    except _ReachedWorker:
        assert routed == []
        return "worker"
    assert routed == [drop]
    return "asi_only"


@pytest.mark.parametrize("kind", ["zip", "7z", "folder"])
def test_single_drop_routes_mixed_to_worker_and_pure_to_asi(tmp_path, kind):
    mixed = _make(kind, tmp_path, "cc", MIXED["character_creator"])
    pure = _make(kind, tmp_path, "plugin", PURE["asi_and_ini"])
    assert _single_drop_route(tmp_path, mixed) == "worker"
    assert _single_drop_route(tmp_path, pure) == "asi_only"


@pytest.mark.parametrize("layout", ["readme_html", "root_install_bat"])
@pytest.mark.parametrize("kind", ["zip", "7z", "folder"])
def test_pure_asi_drop_with_extra_file_updates_a_disabled_plugin(
        tmp_path, monkeypatch, kind, layout):
    """The ASI installer, not the worker's plain copy, must handle these:
    updating a disabled plugin keeps it disabled instead of leaving
    MyPlugin.asi next to MyPlugin.asi.disabled."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(fw, "InfoBar", _Bars())
    bin64 = tmp_path / "game" / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "MyPlugin.asi.disabled").write_bytes(b"old build")
    drop = _make(kind, tmp_path, layout, PURE[layout])

    def _past_gate():
        raise _ReachedWorker

    versions: list[list[str]] = []
    win = SimpleNamespace(
        _active_worker=None,
        _game_dir=tmp_path / "game",
        _snapshot=SimpleNamespace(has_snapshot=_past_gate),
        _mod_manager=None,
        _process_next_import=lambda: None,
        _get_drop_version=lambda _p: None,
        _store_asi_version=lambda _p, installed: versions.append(installed),
        _warn_asi_build_specific=lambda: None,
    )
    win._install_asi_mod = (
        lambda p, mgr=None: fw.CdummWindow._install_asi_mod(win, p, mgr))
    win._warn_asi_skipped = (
        lambda skipped: fw.CdummWindow._warn_asi_skipped(win, skipped))
    fw.CdummWindow._import_with_prechecks(win, drop)

    assert sorted(p.name for p in bin64.iterdir()) == [
        "MyPlugin.asi.disabled", "MyPlugin.cdumm-files.json",
        "MyPlugin.ini"]
    # The file left out is named, not dropped silently.
    extra = next(n for n in PURE[layout] if not n.startswith("MyPlugin."))
    assert any(kind == "warning" and extra in text
               for kind, text in fw.InfoBar.log)
    assert (bin64 / "MyPlugin.asi.disabled").read_bytes() == ASI
    assert [sorted(v) for v in versions] == [
        ["MyPlugin.asi.disabled", "MyPlugin.ini"]]


def test_batch_drop_sends_mixed_to_worker_and_installs_pure(
        tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    bars = _Bars()
    monkeypatch.setattr(fw, "InfoBar", bars)
    mixed_7z = _make("7z", tmp_path, "hud7z", MIXED["root_numbered"])
    mixed_dir = _make("folder", tmp_path, "cb", MIXED["crimson_browser"])
    pure_zip = _make("zip", tmp_path, "plugin", PURE["asi_and_ini"])
    pure_dir = _make("folder", tmp_path, "addon", PURE["reshade_shaders"])
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)

    def _launch(_text):
        raise _ReachedWorker(list(win._batch_paths))

    win = SimpleNamespace(
        _active_worker=None,
        _mod_manager=None,
        _game_dir=game,
        _store_asi_version=lambda *_a: None,
        _warn_asi_build_specific=lambda: None,
        _refresh_all=lambda: None,
        _make_state_tooltip=_launch,
    )
    with pytest.raises(_ReachedWorker) as hit:
        fw.CdummWindow._launch_batch_import(
            win, [mixed_7z, mixed_dir, pure_zip, pure_dir])

    assert hit.value.args[0] == [mixed_7z, mixed_dir]
    # Only the pure drops were installed directly; the mixed drops'
    # loaders are left for the worker to stage with the game files.
    bin64 = sorted(p.name for p in (game / "bin64").iterdir())
    # The add-on's reshade-shaders/ folder comes along with it.
    assert bin64 == ["MyAddon.addon64", "MyAddon.cdumm-files.json",
                     "MyPlugin.asi", "MyPlugin.cdumm-files.json",
                     "MyPlugin.ini", "reshade-shaders"]
    assert (game / "bin64" / "reshade-shaders" / "Shaders"
            / "MyAddon.fx").is_file()
    assert ("success", "2 ASI plugin(s) installed.") in bars.log


# ── A mixed folder reaching the worker installs both halves ────────────

VANILLA_ALPHA = b'<?xml version="1.0" encoding="utf-8"?>\n<Alpha><Val v="1"/></Alpha>\n'
MODDED_ALPHA = b'<?xml version="1.0" encoding="utf-8"?>\n<Alpha><Val v="42"/></Alpha>\n'


def _mini_game(tmp_path: Path):
    """A game dir with one real PAZ/PAMT pair (0008/gamedata/alpha.xml),
    its snapshot rows, and CDMods/ holding the database and deltas."""
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.engine.snapshot_manager import hash_file
    from cdumm.storage.database import Database
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    (game / "0008").mkdir()
    paz, pamt, _ = build_overlay(
        [(VANILLA_ALPHA, {"entry_path": "gamedata/alpha.xml",
                          "pamt_dir": "0008", "compression_type": 2})],
        game_dir=game)
    (game / "0008" / "0.paz").write_bytes(paz)
    (game / "0008" / "0.pamt").write_bytes(pamt)
    cdmods = game / "CDMods"
    deltas = cdmods / "deltas"
    deltas.mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    for rel in ("0008/0.paz", "0008/0.pamt"):
        digest, size = hash_file(game / rel)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size) "
            "VALUES (?, ?, ?)", (rel, digest, size))
    db.connection.commit()
    return game, cdmods, deltas, db


def _mixed_folder(tmp_path: Path) -> Path:
    return _write_tree(tmp_path / "drops" / "AlphaPlusAsi", {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": INI,
        "0008/gamedata/alpha.xml": MODDED_ALPHA,
    })


def _delta_paths(db, mod_id) -> list[str]:
    return [r[0] for r in db.connection.execute(
        "SELECT file_path FROM mod_deltas WHERE mod_id = ?", (mod_id,))]


def test_import_from_folder_stages_copies_of_the_bundled_loaders(tmp_path):
    from cdumm.engine.snapshot_manager import SnapshotManager
    game, _cdmods, deltas, db = _mini_game(tmp_path)
    drop = _mixed_folder(tmp_path)
    try:
        res = import_from_folder(drop, game, db, SnapshotManager(db), deltas)
        assert res.error is None
        assert res.mod_id is not None
        assert any(p.startswith("0008/") for p in _delta_paths(db, res.mod_id))
        staged = [Path(p) for p in res.asi_staged]
        assert sorted(p.name for p in staged) == ["MyPlugin.asi",
                                                  "MyPlugin.ini"]
        assert all(p.parent.parent == deltas / "_asi_staging"
                   and p.is_file() for p in staged)
        # Copied, not moved: the dropped folder is the user's own.
        assert (drop / "MyPlugin.asi").read_bytes() == ASI
        assert (drop / "MyPlugin.ini").read_bytes() == INI
    finally:
        db.close()


class _Sig:
    def __init__(self):
        self._slots = []

    def connect(self, fn):
        self._slots.append(fn)

    def disconnect(self, fn):
        self._slots.remove(fn)

    def emit(self, *a):
        for fn in list(self._slots):
            fn(*a)


class _Timer:
    """QTimer without an event loop: single shots are dropped."""

    def __init__(self, *_a):
        self.timeout = _Sig()

    def __getattr__(self, _name):
        return lambda *_a, **_k: None

    @staticmethod
    def singleShot(*_a):
        pass


def _in_process_worker(monkeypatch):
    """A QProcess stand-in whose start() runs the real worker entry point
    in this process and feeds its JSON lines back to the GUI handlers."""
    real = QtCore.QProcess

    class _Bytes:
        def __init__(self, b):
            self._b = b

        def data(self):
            return self._b

    class _Proc:
        CrashExit = real.ExitStatus.CrashExit
        ExitStatus = real.ExitStatus
        ProcessError = real.ProcessError

        def __init__(self, *_a):
            self.readyReadStandardOutput = _Sig()
            self.readyReadStandardError = _Sig()
            self.finished = _Sig()
            self.errorOccurred = _Sig()
            self._out = b""

        def __getattr__(self, _name):
            return lambda *_a, **_k: None

        def readAllStandardOutput(self):
            out, self._out = self._out, b""
            return _Bytes(out)

        def readAllStandardError(self):
            return _Bytes(b"")

        def start(self, _exe, args):
            i = args.index("--worker")
            run = {"import": wp._run_import,
                   "import_batch": wp._run_batch_import}[args[i + 1]]
            lines: list[dict] = []
            with monkeypatch.context() as m:
                m.setattr(wp, "_emit", lines.append)
                try:
                    run(*args[i + 2:i + 6])
                finally:
                    set_import_progress_cb(None)
            self._out = "".join(json.dumps(x) + "\n" for x in lines).encode()
            self.readyReadStandardOutput.emit()
            self.finished.emit(0, real.ExitStatus.NormalExit)

    monkeypatch.setattr(QtCore, "QProcess", _Proc)
    monkeypatch.setattr(QtCore, "QTimer", _Timer)
    monkeypatch.setattr(fw, "QTimer", _Timer)


def _gui_window(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    bars = _Bars()
    monkeypatch.setattr(fw, "InfoBar", bars)
    _in_process_worker(monkeypatch)
    game, cdmods, deltas, db = _mini_game(tmp_path)
    tip = SimpleNamespace(setContent=lambda *_: None,
                          setState=lambda *_: None)
    win = SimpleNamespace(
        _active_worker=None,
        _game_dir=game,
        _cdmods_dir=cdmods,
        _deltas_dir=deltas,
        _db=db,
        _snapshot=SimpleNamespace(has_snapshot=lambda: True),
        _mod_manager=None,
        _activity_log=None,
        _process_next_import=lambda: None,
        _refresh_all=lambda: None,
        _sync_db=lambda: None,
        _queue_import=lambda *_a, **_k: None,
        _store_nexus_metadata_on_row=lambda *_a, **_k: None,
        _make_state_tooltip=lambda *_a, **_k: tip,
        _get_drop_version=lambda *_a: None,
        _store_asi_version=lambda *_a: None,
        _warn_asi_build_specific=lambda: None,
        _log_activity=lambda *_a, **_k: None,
    )
    win._launch_import_worker = (
        lambda p, mid=None: fw.CdummWindow._launch_import_worker(win, p, mid))
    win._install_asi_mod = lambda *_a: pytest.fail("routed ASI-only")
    return win, bars


def test_mixed_folder_single_drop_installs_plugin_and_game_files(
        tmp_path, monkeypatch):
    win, bars = _gui_window(tmp_path, monkeypatch)
    drop = _mixed_folder(tmp_path)
    try:
        fw.CdummWindow._import_with_prechecks(win, drop)

        bin64 = win._game_dir / "bin64"
        assert sorted(p.name for p in bin64.iterdir()) == [
            "MyPlugin.asi", "MyPlugin.cdumm-files.json", "MyPlugin.ini"]
        (mod_id, name), = win._db.connection.execute(
            "SELECT id, name FROM mods").fetchall()
        assert any(p.startswith("0008/") for p in _delta_paths(win._db, mod_id))
        assert ("success",
                f"{name} imported + 1 ASI plugin(s) installed.") in bars.log
        assert (drop / "MyPlugin.asi").is_file()
    finally:
        win._db.close()


def test_mixed_folder_batch_drop_installs_plugin_and_game_files(
        tmp_path, monkeypatch):
    win, bars = _gui_window(tmp_path, monkeypatch)
    drop = _mixed_folder(tmp_path)
    try:
        fw.CdummWindow._launch_batch_import(win, [drop])

        bin64 = win._game_dir / "bin64"
        assert sorted(p.name for p in bin64.iterdir()) == [
            "MyPlugin.asi", "MyPlugin.cdumm-files.json", "MyPlugin.ini"]
        (mod_id,), = win._db.connection.execute(
            "SELECT id FROM mods").fetchall()
        assert any(p.startswith("0008/") for p in _delta_paths(win._db, mod_id))
        assert ("success", "1 mod(s) imported successfully.") in bars.log
        assert (drop / "MyPlugin.asi").is_file()
    finally:
        win._db.close()


def test_picked_variant_with_its_own_plugin_installs_it_once(
        tmp_path, monkeypatch):
    """An archive of variant folders whose picked leaf holds the plugin.
    The worker stages the leaf's loaders and the variant picker lists the
    leaf's .asi as well, so without a check the one plugin is copied twice
    and reported as two."""
    import cdumm.gui.preset_picker as pp

    class _PickBright:
        def __init__(self, folders, _parent, **_k):
            self.selected_paths = [f for f in folders if f.name == "Bright"]

        def exec(self):
            return True

    monkeypatch.setattr(pp, "FolderVariantDialog", _PickBright)
    win, bars = _gui_window(tmp_path, monkeypatch)
    drop = _make("zip", tmp_path, "Variants", {
        "Bright/MyPlugin.asi": ASI,
        "Bright/MyPlugin.ini": INI,
        "Bright/0008/gamedata/alpha.xml": MODDED_ALPHA,
        "Dim/0008/gamedata/alpha.xml": MODDED_ALPHA.replace(b"42", b"7"),
    })
    try:
        fw.CdummWindow._import_with_prechecks(win, drop)

        bin64 = win._game_dir / "bin64"
        assert sorted(p.name for p in bin64.iterdir()) == [
            "MyPlugin.asi", "MyPlugin.cdumm-files.json", "MyPlugin.ini"]
        (mod_id,), = win._db.connection.execute(
            "SELECT id FROM mods").fetchall()
        assert any(p.startswith("0008/") for p in _delta_paths(win._db, mod_id))
        # The bar names the picked folder; the count is what matters.
        done = [text for kind, text in bars.log if kind == "success"]
        assert len(done) == 1
        assert done[0].endswith(" imported + 1 ASI plugin(s) installed.")
    finally:
        win._db.close()


@pytest.mark.parametrize("pick", ["Bright", "Dim"])
def test_picked_variant_installs_its_own_build_of_a_shared_plugin(
        tmp_path, monkeypatch, pick):
    """Both variant folders ship MyPlugin.asi and MyPlugin.ini, with
    different bytes. The picker lists every .asi under the drop, the
    other folder's too, so bin64 must get the build the worker staged
    from the picked folder. Picking each folder in turn catches the wrong
    build whichever order the picker's listing comes in."""
    import cdumm.gui.preset_picker as pp

    class _Pick:
        def __init__(self, folders, _parent, **_k):
            self.selected_paths = [f for f in folders if f.name == pick]

        def exec(self):
            return True

    monkeypatch.setattr(pp, "FolderVariantDialog", _Pick)
    win, bars = _gui_window(tmp_path, monkeypatch)
    builds = {v: (b"MZ" + v.encode() + b"\0" * 64,
                  f"[General]\nBuild={v}\n".encode())
              for v in ("Bright", "Dim")}
    drop = _make("zip", tmp_path, "Variants", {
        "Bright/MyPlugin.asi": builds["Bright"][0],
        "Bright/MyPlugin.ini": builds["Bright"][1],
        "Bright/0008/gamedata/alpha.xml": MODDED_ALPHA,
        "Dim/MyPlugin.asi": builds["Dim"][0],
        "Dim/MyPlugin.ini": builds["Dim"][1],
        "Dim/0008/gamedata/alpha.xml": MODDED_ALPHA.replace(b"42", b"7"),
    })
    try:
        fw.CdummWindow._import_with_prechecks(win, drop)

        bin64 = win._game_dir / "bin64"
        assert sorted(p.name for p in bin64.iterdir()) == [
            "MyPlugin.asi", "MyPlugin.cdumm-files.json", "MyPlugin.ini"]
        assert (bin64 / "MyPlugin.asi").read_bytes() == builds[pick][0]
        assert (bin64 / "MyPlugin.ini").read_bytes() == builds[pick][1]
        done = [text for kind, text in bars.log if kind == "success"]
        assert len(done) == 1
        assert done[0].endswith(" imported + 1 ASI plugin(s) installed.")
    finally:
        win._db.close()
