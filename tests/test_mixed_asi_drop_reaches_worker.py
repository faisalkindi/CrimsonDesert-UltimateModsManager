"""A drop that ships an ASI plugin next to game files must reach the
import worker, whatever the container.

_has_game_content used to count a few game signals and treat everything
else as pure ASI. A .7z or folder with NNNN/ trees, a zip with the trees
under a wrapper folder, a Crimson Browser files/ tree and a Format 3
.field.json all came back False. Both drop paths then handed the mod to
the ASI-only installer: the .asi/.ini reached bin64, the game files were
dropped, and the user was told "ASI installed". The same files as a zip
with NNNN/ at the root went to the worker. A drop now counts as pure ASI
only when every file in it is a loader, an .ini/.dll outside the numbered
dirs, CDUMM metadata, or readme/screenshot junk.
"""
from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import cdumm.gui.fluent_window as fw
from cdumm.asi.asi_manager import AsiManager
from cdumm.gui.fluent_window import _has_game_content

ASI = b"MZ" + b"\0" * 126           # inert stand-in bytes, never loaded
HUD = b"<?xml version='1.0'?><hud scale='2'/>"
F3 = json.dumps({"format": 3, "target": "skillinfo.pabgb",
                 "intents": [{"entry": "Sprint", "field": "stamina",
                              "op": "set", "new": 0}]}).encode()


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
        "MyPlugin.ini": b"[General]\nEnabled=1\n",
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
    "format3_json": {
        "MyPlugin.asi": ASI,
        "stamina.field.json": F3,
    },
    "character_creator": _character_creator(),
    # A game-data .ini inside a numbered dir is game content, not a
    # plugin config.
    "ini_in_numbered_dir": {
        "MyPlugin.asi": ASI,
        "0008/foo.ini": b"[x]\n",
    },
    # Loose replacement at the engine's internal path, no NNNN/ dir.
    "loose_game_path": {
        "MyPlugin.asi": ASI,
        "gamedata/binary__/client/bin/iteminfo.pabgb": b"\0" * 16,
    },
}

PURE = {
    "asi_and_ini": {
        "MyPlugin.asi": ASI,
        "MyPlugin.ini": b"[General]\nEnabled=1\n",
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


def test_7z_folder_entries_do_not_count_as_files(tmp_path):
    """The 7z branch lists folder entries too; they must be skipped, or
    every wrapped ASI .7z would be sent to the worker."""
    import py7zr
    drop = _make("7z", tmp_path, "wrapped",
                 PURE["wrapped_with_loader_and_readme"])
    with py7zr.SevenZipFile(drop, "r") as zf:
        assert any(i.is_directory for i in zf.list())
    assert _has_game_content(drop) is False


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


def test_batch_drop_sends_mixed_to_worker_and_installs_pure(
        tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    bars = _Bars()
    monkeypatch.setattr(fw, "InfoBar", bars)
    mixed_7z = _make("7z", tmp_path, "hud7z", MIXED["root_numbered"])
    mixed_dir = _make("folder", tmp_path, "cb", MIXED["crimson_browser"])
    pure_zip = _make("zip", tmp_path, "plugin", PURE["asi_and_ini"])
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
            win, [mixed_7z, mixed_dir, pure_zip])

    assert hit.value.args[0] == [mixed_7z, mixed_dir]
    # Only the pure plugin was installed directly; the mixed drops' .asi
    # files wait for the worker, which stages them with the game files.
    bin64 = sorted(p.name for p in (game / "bin64").iterdir())
    assert bin64 == ["MyPlugin.asi", "MyPlugin.cdumm-files.json",
                     "MyPlugin.ini"]
    assert ("success", "1 ASI plugin(s) installed.") in bars.log
