"""An ASI mod's whole folder lands in bin64, and leaves with it.

ASI mods ship more than a .asi and its .ini: data folders (Seasons of
Pywel puts ``bin64/Seasons/data``), .json / .toml configs, DLLs the
plugin loads. AsiManager.install used to copy only the .asi / .addon64,
.ini files and absent loader DLLs, dropping everything else without a
word, and a bundled loader it kept out was never mentioned.

Now a folder install copies the plugin's tree (relative to the plugin,
or to a ``bin64`` folder inside the mod), records every file and folder
it made in the sidecar, never overwrites a file in bin64 that CDUMM
didn't put there, shares a file another mod installed with the same
bytes, and lists everything it didn't copy in ``last_skipped`` with a
reason the GUI shows. Uninstall removes exactly those files, spares the
ones another mod's sidecar also lists, and removes the folders it made
once they are empty. Every test works in tmp_path; no game folder.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cdumm.asi.asi_manager import (
    SIDECAR_SUFFIX,
    SKIP_DOCUMENTATION,
    SKIP_DUPLICATE,
    SKIP_GAME_FILE,
    SKIP_LOADER_PRESENT,
    SKIP_OTHER_MOD,
    SKIP_OUTSIDE,
    SKIP_PROGRAM,
    SKIP_UNSAFE,
    AsiManager,
    summarize_installed,
)

ASI = b"MZ" + b"\0" * 62  # inert stand-in bytes, never loaded


def _bin64(tmp_path: Path) -> Path:
    """A vanilla-looking bin64 with the files a real one has."""
    bin64 = tmp_path / "game" / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "CrimsonDesert.exe").write_bytes(b"MZ game")
    (bin64 / "steam_api64.dll").write_bytes(b"MZ vanilla steam")
    return bin64


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _snapshot(bin64: Path) -> dict[str, bytes | None]:
    """Every path under bin64 -> bytes (None for a folder)."""
    return {p.relative_to(bin64).as_posix():
            (p.read_bytes() if p.is_file() else None)
            for p in bin64.rglob("*")}


def _sidecar(bin64: Path, name: str) -> dict:
    return json.loads((bin64 / f"{name}{SIDECAR_SUFFIX}").read_text("utf-8"))


def _plugin(mgr: AsiManager, name: str):
    return next(p for p in mgr.scan() if p.name == name)


# ── Seasons of Pywel layout: bin64/ inside the archive ────────────────

SEASONS = {
    "SeasonsOfPywel/bin64/Seasons.asi": ASI,
    "SeasonsOfPywel/bin64/Seasons.ini": b"[General]\nOn=1\n",
    "SeasonsOfPywel/bin64/Seasons/data/weather.json": b'{"rain": 3}',
    "SeasonsOfPywel/bin64/Seasons/data/sky/dawn.bin": b"\x01\x02",
    "SeasonsOfPywel/README.txt": b"put bin64 in the game folder",
}


def test_data_subfolder_is_installed_and_removed(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", SEASONS)
    mgr = AsiManager(bin64)

    installed = mgr.install(src)

    assert (bin64 / "Seasons.asi").read_bytes() == ASI
    assert (bin64 / "Seasons/data/weather.json").read_bytes() == b'{"rain": 3}'
    assert (bin64 / "Seasons/data/sky/dawn.bin").read_bytes() == b"\x01\x02"
    assert sorted(installed) == [
        "Seasons.asi", "Seasons.ini",
        "Seasons/data/sky/dawn.bin", "Seasons/data/weather.json"]
    side = _sidecar(bin64, "Seasons")
    assert sorted(side["files"]) == sorted(installed)
    assert sorted(side["dirs"]) == [
        "Seasons", "Seasons/data", "Seasons/data/sky"]
    assert mgr.last_skipped == [
        ("SeasonsOfPywel/README.txt", SKIP_DOCUMENTATION)]

    deleted = mgr.uninstall(_plugin(mgr, "Seasons"))

    assert "Seasons/data/weather.json" in deleted
    assert _snapshot(bin64) == before


def test_plugin_folder_without_bin64_maps_onto_bin64(tmp_path):
    """No bin64 folder in the mod: the plugin's own folder is bin64."""
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "drop", {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/MyPlugin/presets/a.json": b"{}",
    })
    AsiManager(bin64).install(src)
    assert (bin64 / "MyPlugin.asi").is_file()
    assert (bin64 / "MyPlugin/presets/a.json").is_file()
    assert not (bin64 / "MyMod").exists()


def test_reshade_addon_brings_its_shader_folder(tmp_path):
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "drop", {
        "MyAddon.addon64": ASI,
        "reshade-shaders/Shaders/MyAddon.fx": b"// shader",
        "reshade-shaders/Textures/lut.png": b"\x89PNG",
    })
    mgr = AsiManager(bin64)
    mgr.install(src)
    assert (bin64 / "reshade-shaders/Shaders/MyAddon.fx").is_file()
    assert (bin64 / "reshade-shaders/Textures/lut.png").is_file()
    mgr.uninstall(_plugin(mgr, "MyAddon"))
    assert not (bin64 / "reshade-shaders").exists()


# ── Config files ──────────────────────────────────────────────────────

def test_config_files_are_installed_and_tracked(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", {
        "MyPlugin.asi": ASI,
        "MyPlugin.json": b'{"hotkey": "F5"}',
        "config.toml": b"scale = 1.5\n",
        "settings/profiles.ini": b"[a]\n",
        "Resolutions/2560/MyPlugin.ini": b"[r]\n",
    })
    mgr = AsiManager(bin64)
    installed = mgr.install(src)

    for rel in ("MyPlugin.json", "config.toml", "settings/profiles.ini",
                "Resolutions/2560/MyPlugin.ini"):
        assert (bin64 / rel).read_bytes() == (src / rel).read_bytes()
        assert rel in installed
        assert rel in _sidecar(bin64, "MyPlugin")["files"]
    assert mgr.last_skipped == []

    mgr.uninstall(_plugin(mgr, "MyPlugin"))
    assert _snapshot(bin64) == before


# ── Companion DLLs and bundled loaders ────────────────────────────────

def test_companion_dll_installed_and_bundled_loader_reported(tmp_path):
    bin64 = _bin64(tmp_path)
    (bin64 / "winmm.dll").write_bytes(b"MZ user's loader")
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", {
        "MyPlugin.asi": ASI,
        "MyPluginHelper.dll": b"MZ helper",
        "winmm.dll": b"MZ bundled loader",
    })
    mgr = AsiManager(bin64)
    installed = mgr.install(src)

    assert (bin64 / "MyPluginHelper.dll").read_bytes() == b"MZ helper"
    assert "MyPluginHelper.dll" in _sidecar(bin64, "MyPlugin")["files"]
    # The loader already there is kept, and the skip is said.
    assert (bin64 / "winmm.dll").read_bytes() == b"MZ user's loader"
    assert "winmm.dll" not in installed
    assert mgr.last_skipped == [("winmm.dll", SKIP_LOADER_PRESENT)]

    mgr.uninstall(_plugin(mgr, "MyPlugin"))
    assert _snapshot(bin64) == before


def test_an_identical_bundled_loader_is_not_reported(tmp_path):
    bin64 = _bin64(tmp_path)
    (bin64 / "winmm.dll").write_bytes(b"MZ loader")
    src = _tree(tmp_path / "drop", {"P.asi": ASI, "winmm.dll": b"MZ loader"})
    mgr = AsiManager(bin64)
    mgr.install(src)
    assert mgr.last_skipped == []


def test_absent_loader_is_installed_but_not_owned(tmp_path):
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "drop", {"P.asi": ASI, "winmm.dll": b"MZ loader"})
    mgr = AsiManager(bin64)
    assert "winmm.dll" in mgr.install(src)
    assert "winmm.dll" not in _sidecar(bin64, "P")["files"]
    mgr.uninstall(_plugin(mgr, "P"))
    assert (bin64 / "winmm.dll").is_file()  # other plugins need it


# ── Collisions with files CDUMM didn't install ────────────────────────

def test_existing_game_file_is_never_overwritten_or_removed(tmp_path):
    bin64 = _bin64(tmp_path)
    (bin64 / "data").mkdir()
    (bin64 / "data" / "vanilla.txt").write_bytes(b"vanilla")
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", {
        "MyPlugin.asi": ASI,
        "steam_api64.dll": b"MZ modded steam",
        "data/vanilla.txt": b"modded",
        "data/new.json": b"{}",
    })
    mgr = AsiManager(bin64)
    installed = mgr.install(src)

    assert (bin64 / "steam_api64.dll").read_bytes() == b"MZ vanilla steam"
    assert (bin64 / "data/vanilla.txt").read_bytes() == b"vanilla"
    assert (bin64 / "data/new.json").is_file()
    assert sorted(mgr.last_skipped) == [
        ("data/vanilla.txt", SKIP_GAME_FILE),
        ("steam_api64.dll", SKIP_GAME_FILE)]
    side = _sidecar(bin64, "MyPlugin")
    assert "steam_api64.dll" not in side["files"]
    assert "data/vanilla.txt" not in side["files"]
    assert "data" not in side.get("dirs", [])  # vanilla folder, not ours
    assert "steam_api64.dll" not in installed

    mgr.uninstall(_plugin(mgr, "MyPlugin"))
    assert _snapshot(bin64) == before


def test_existing_folder_in_the_way_of_a_file_is_left_alone(tmp_path):
    bin64 = _bin64(tmp_path)
    (bin64 / "Thing").mkdir()
    src = _tree(tmp_path / "drop", {"P.asi": ASI, "Thing": b"file"})
    mgr = AsiManager(bin64)
    mgr.install(src)
    assert (bin64 / "Thing").is_dir()
    assert mgr.last_skipped == [("Thing", SKIP_GAME_FILE)]


def test_reinstall_overwrites_its_own_files(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {"P.asi": ASI, "P/data.json": b"1"}))
    mgr.install(_tree(tmp_path / "v2", {"P.asi": ASI, "P/data.json": b"2"}))
    assert (bin64 / "P/data.json").read_bytes() == b"2"
    assert mgr.last_skipped == []


def test_uninstall_removes_files_an_update_no_longer_shipped(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "P.asi": ASI, "P/old/gone.json": b"1", "P/kept.json": b"1"}))
    mgr.install(_tree(tmp_path / "v2", {"P.asi": ASI, "P/kept.json": b"2"}))
    # The update leaves the file (it may be the user's settings) and
    # keeps it on the record.
    assert (bin64 / "P/old/gone.json").read_bytes() == b"1"
    assert (bin64 / "P/kept.json").read_bytes() == b"2"
    assert sorted(_sidecar(bin64, "P")["files"]) == [
        "P.asi", "P/kept.json", "P/old/gone.json"]
    mgr.uninstall(_plugin(mgr, "P"))
    assert _snapshot(bin64) == before


# ── Two mods, one file ────────────────────────────────────────────────

def test_two_mods_sharing_an_identical_file(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    shared = b'{"lib": 1}'
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": ASI, "Common/lib.json": shared}))
    mgr.install(_tree(tmp_path / "b", {"B.asi": ASI, "Common/lib.json": shared}))
    assert mgr.last_skipped == []
    assert "Common/lib.json" in _sidecar(bin64, "A")["files"]
    assert "Common/lib.json" in _sidecar(bin64, "B")["files"]

    mgr.uninstall(_plugin(mgr, "A"))
    assert (bin64 / "Common/lib.json").read_bytes() == shared  # B needs it

    mgr.uninstall(_plugin(mgr, "B"))
    assert _snapshot(bin64) == before


def test_two_mods_with_different_bytes_for_one_file(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": ASI, "Common/lib.json": b"A"}))
    mgr.install(_tree(tmp_path / "b", {"B.asi": ASI, "Common/lib.json": b"B"}))
    assert (bin64 / "Common/lib.json").read_bytes() == b"A"
    assert mgr.last_skipped == [("Common/lib.json", SKIP_OTHER_MOD)]
    assert "Common/lib.json" not in _sidecar(bin64, "B")["files"]

    mgr.uninstall(_plugin(mgr, "B"))
    assert (bin64 / "Common/lib.json").read_bytes() == b"A"
    mgr.uninstall(_plugin(mgr, "A"))
    assert _snapshot(bin64) == before


def test_shared_folder_removed_by_whichever_mod_leaves_last(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": ASI, "Common/a.json": b"a"}))
    mgr.install(_tree(tmp_path / "b", {"B.asi": ASI, "Common/b.json": b"b"}))
    mgr.uninstall(_plugin(mgr, "A"))
    assert (bin64 / "Common/b.json").is_file()
    mgr.uninstall(_plugin(mgr, "B"))
    assert _snapshot(bin64) == before


# ── Disable / enable ──────────────────────────────────────────────────

def test_disable_enable_keeps_companions_and_uninstall_clears_all(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "drop", SEASONS))
    installed = _snapshot(bin64)

    mgr.disable(_plugin(mgr, "Seasons"))
    assert (bin64 / "Seasons.asi.disabled").is_file()
    assert not (bin64 / "Seasons.asi").exists()
    # The data and config don't load on their own; they stay put.
    assert (bin64 / "Seasons/data/weather.json").is_file()

    mgr.enable(_plugin(mgr, "Seasons"))
    assert _snapshot(bin64) == installed

    mgr.disable(_plugin(mgr, "Seasons"))
    mgr.uninstall(_plugin(mgr, "Seasons"))
    assert _snapshot(bin64) == before


def test_update_while_disabled_keeps_it_disabled_with_companions(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", SEASONS))
    mgr.disable(_plugin(mgr, "Seasons"))
    mgr.install(_tree(tmp_path / "v2", SEASONS))
    assert (bin64 / "Seasons.asi.disabled").is_file()
    assert not (bin64 / "Seasons.asi").exists()
    assert (bin64 / "Seasons/data/weather.json").is_file()
    mgr.uninstall(_plugin(mgr, "Seasons"))
    assert _snapshot(bin64) == before


# ── What is never copied ──────────────────────────────────────────────

def test_docs_programs_and_os_clutter_are_skipped_and_reported(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", {
        "MyMod/MyPlugin.asi": ASI,
        "MyMod/LICENSE-MIT": b"MIT",
        "MyMod/Readme.html": b"<html/>",
        "MyMod/preview.png": b"\x89PNG",
        "MyMod/screenshots/shot.png": b"\x89PNG",
        "MyMod/install.bat": b"@echo off",
        "MyMod/MyPlugin.pdb": b"\0" * 8,
        "MyMod/.DS_Store": b"\0",
        "__MACOSX/MyMod/._MyPlugin.asi": b"\0\5\26\7",
        "notes.json": b"{}",
    })
    mgr = AsiManager(bin64)
    installed = mgr.install(src)

    assert sorted(installed) == ["MyPlugin.asi", "MyPlugin.pdb"]
    assert sorted(mgr.last_skipped) == sorted([
        ("MyMod/LICENSE-MIT", SKIP_DOCUMENTATION),
        ("MyMod/Readme.html", SKIP_DOCUMENTATION),
        ("MyMod/preview.png", SKIP_DOCUMENTATION),
        ("MyMod/screenshots/shot.png", SKIP_DOCUMENTATION),
        ("MyMod/install.bat", SKIP_PROGRAM),
        ("notes.json", SKIP_OUTSIDE),
    ])
    # The AppleDouble twin is not a second plugin.
    assert [p.name for p in mgr.scan()] == ["MyPlugin"]
    mgr.uninstall(_plugin(mgr, "MyPlugin"))
    assert _snapshot(bin64) == before


def test_a_mod_cannot_plant_a_cdumm_sidecar(tmp_path):
    """A sidecar shipped in the mod would tell a later uninstall to
    delete whatever it lists."""
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "drop", {
        "P.asi": ASI,
        f"Other{SIDECAR_SUFFIX}": json.dumps(
            {"version": 1, "files": ["CrimsonDesert.exe"]}).encode(),
    })
    mgr = AsiManager(bin64)
    mgr.install(src)
    assert not (bin64 / f"Other{SIDECAR_SUFFIX}").exists()
    assert mgr.last_skipped == [(f"Other{SIDECAR_SUFFIX}", SKIP_UNSAFE)]


def test_two_plugin_folders_with_a_clashing_file(tmp_path):
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "drop", {
        "A/A.asi": ASI, "A/config.json": b"a",
        "B/B.asi": ASI, "B/config.json": b"b",
    })
    mgr = AsiManager(bin64)
    mgr.install(src)
    assert (bin64 / "config.json").read_bytes() == b"a"
    assert mgr.last_skipped == [("B/config.json", SKIP_DUPLICATE)]


def test_failed_copy_rolls_back_files_and_folders(tmp_path):
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    src = _tree(tmp_path / "drop", {
        "P.asi": ASI, "P/a/one.json": b"1", "P/b/two.json": b"2"})
    import shutil
    real_copy = shutil.copy2

    def _copy(s, d, *a, **k):
        if str(s).endswith("two.json"):
            raise OSError("disk full")
        return real_copy(s, d, *a, **k)

    with patch("cdumm.asi.asi_manager.shutil.copy2", _copy), \
            pytest.raises(OSError):
        AsiManager(bin64).install(src)
    assert _snapshot(bin64) == before


def test_macos_game_still_refuses_a_tree_and_creates_nothing(tmp_path):
    from cdumm.asi.asi_manager import AsiUnsupportedError
    root = tmp_path / "mac"
    exe = root / "CrimsonDesert_Steam.app/Contents/MacOS/CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    (root / "packages" / "meta").mkdir(parents=True)
    bin64 = root / "packages" / "bin64"
    with pytest.raises(AsiUnsupportedError):
        AsiManager(bin64).install(_tree(tmp_path / "drop", SEASONS))
    assert not bin64.exists()


# ── What the user is told ─────────────────────────────────────────────

def test_summary_names_folders_once():
    assert summarize_installed([
        "Seasons.asi", "Seasons.ini", "Seasons/data/a.json",
        "Seasons/data/b.json"]) == (
        "Seasons.asi, Seasons.ini, Seasons/ (2 files)")


def test_skipped_files_warning_groups_by_reason():
    pytest.importorskip("pytestqt")
    from cdumm.gui.fluent_window import CdummWindow
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr
    load_translations("en")
    with patch("cdumm.gui.fluent_window.InfoBar") as bar:
        CdummWindow._warn_asi_skipped(SimpleNamespace(), [
            ("steam_api64.dll", SKIP_GAME_FILE),
            ("winmm.dll", SKIP_LOADER_PRESENT),
            ("README.txt", SKIP_DOCUMENTATION),
        ])
    kw = bar.warning.call_args.kwargs
    assert kw["title"] == tr("asi.skipped_title")
    content = kw["content"]
    assert "steam_api64.dll (" + tr("asi.skip_reason_game_file") + ")" in content
    assert "winmm.dll (" + tr("asi.skip_reason_loader_present") + ")" in content
    assert "README.txt" in content


def test_every_skip_reason_has_english_and_german_text():
    import cdumm.asi.asi_manager as am
    tdir = Path(am.__file__).resolve().parents[1] / "translations"
    codes = [v for k, v in vars(am).items() if k.startswith("SKIP_")]
    for lang in ("en", "de"):
        d = json.loads((tdir / f"{lang}.json").read_text(encoding="utf-8"))
        for code in codes:
            assert d.get(f"asi.skip_reason_{code}"), (lang, code)
        assert "{details}" in d["asi.skipped_msg"], lang
