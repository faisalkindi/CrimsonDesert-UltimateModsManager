"""Review fixes for whole-folder ASI installs (test_asi_companion_files).

An adversarial review of the first version found ways the new install
record could lose or take over other mods' files. Each test here is one
of those cases, checked the right way round:

* two mods bundling one helper plugin no longer share an install record,
  so installing the second can't prune the first mod's data;
* a mod whose update changes a file it shares with another mod updates it
  for both, says so, and it leaves with the last of them;
* a mod installed under its old record name is updated in place;
* uninstall never deletes a plugin file another mod's record lists, and
  says so;
* CDUMM's own runtime plugin is never overwritten;
* proxy DLLs the game loads by name are not installed as companions;
* only documentation next to the plugin is skipped, not data deeper down;
* a plugin's .ini one folder above it still installs;
* a single dropped .asi says what it left behind;
* a failed update puts back the files it had replaced;
* a damaged install record still protects the files it names;
* a loader-named DLL inside a data folder stays in that folder.

Every test works in tmp_path; no game folder.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from cdumm.asi.asi_manager import (
    SIDECAR_SUFFIX,
    SKIP_CDUMM_FILE,
    SKIP_CHANGED,
    SKIP_DOCUMENTATION,
    SKIP_OUTSIDE,
    SKIP_PROXY_DLL,
    SKIP_SINGLE_FILE,
    AsiManager,
)

ASI = b"MZ" + b"\0" * 62  # inert stand-in bytes, never loaded


def _bin64(tmp_path: Path) -> Path:
    bin64 = tmp_path / "game" / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "CrimsonDesert.exe").write_bytes(b"MZ game")
    return bin64


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _snapshot(bin64: Path) -> dict[str, bytes | None]:
    return {p.relative_to(bin64).as_posix():
            (p.read_bytes() if p.is_file() else None)
            for p in bin64.rglob("*")}


def _sidecars(bin64: Path) -> list[str]:
    return sorted(p.name[: -len(SIDECAR_SUFFIX)]
                  for p in bin64.glob(f"*{SIDECAR_SUFFIX}"))


def _files(bin64: Path, name: str) -> list[str]:
    return json.loads((bin64 / f"{name}{SIDECAR_SUFFIX}").read_text(
        "utf-8"))["files"]


def _plugin(mgr: AsiManager, name: str):
    return next(p for p in mgr.scan() if p.name == name)


def test_two_mods_bundling_one_helper_plugin_keep_their_own_records(tmp_path):
    """Core.asi sorts first in both mods. The second install used to take
    over the first mod's record and prune its Weather data. Each record is
    named after the mod's main plugin, the one with files of its name."""
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "A/Core.asi": ASI, "A/Weather.asi": ASI,
        "A/Weather/data/w.json": b"w", "A/Weather.toml": b"t"}))
    mgr.install(_tree(tmp_path / "b", {
        "B/Core.asi": ASI, "B/Seasons.asi": ASI,
        "B/Seasons/data/s.json": b"s"}))

    assert (bin64 / "Weather/data/w.json").read_bytes() == b"w"
    assert (bin64 / "Weather.toml").read_bytes() == b"t"
    assert _sidecars(bin64) == ["Seasons", "Weather"]
    assert "Weather.toml" in _files(bin64, "Weather")
    assert sorted(_files(bin64, "Seasons")) == [
        "Core.asi", "Seasons.asi", "Seasons/data/s.json"]

    # Removing mod A keeps the helper mod B still uses.
    mgr.uninstall(_plugin(mgr, "Weather"))
    assert (bin64 / "Core.asi").is_file()
    assert mgr.last_kept == ["Core.asi"]
    assert not (bin64 / "Weather").exists()
    assert not (bin64 / "Weather.toml").exists()
    assert not (bin64 / "Weather.asi").exists()
    mgr.uninstall(_plugin(mgr, "Seasons"))
    assert _snapshot(bin64) == before


def test_update_changing_a_shared_file_updates_it_for_both(tmp_path):
    """Refusing it left mod A half updated."""
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a1", {
        "A/A.asi": ASI, "A/Common/lib.json": b"v1"}))
    mgr.install(_tree(tmp_path / "b1", {
        "B/B.asi": ASI, "B/Common/lib.json": b"v1"}))
    mgr.install(_tree(tmp_path / "a2", {
        "A/A.asi": ASI, "A/Common/lib.json": b"v2"}))

    assert mgr.last_skipped == []
    assert mgr.last_replaced == [("Common/lib.json", ["B"])]
    assert (bin64 / "Common/lib.json").read_bytes() == b"v2"
    mgr.uninstall(_plugin(mgr, "B"))
    assert (bin64 / "Common/lib.json").read_bytes() == b"v2"
    mgr.uninstall(_plugin(mgr, "A"))
    assert not (bin64 / "Common").exists()


def test_reinstall_finds_the_record_an_older_cdumm_named(tmp_path):
    """The old code named the record after the first plugin in walk
    order (Zed here); a re-install updates that record, not a second one.
    It has no hash of cfg.json, so nobody can tell whether the user changed
    it: the file stays, and is reported."""
    bin64 = _bin64(tmp_path)
    for name, data in (("Zed.asi", ASI), ("Alpha.asi", ASI),
                       ("cfg.json", b"1")):
        (bin64 / name).write_bytes(data)
    (bin64 / f"Zed{SIDECAR_SUFFIX}").write_text(json.dumps(
        {"version": 1, "files": ["Alpha.asi", "Zed.asi", "cfg.json"]}),
        encoding="utf-8")
    mgr = AsiManager(bin64)
    v2 = _tree(tmp_path / "v2", {
        "Zed.asi": ASI, "sub/Alpha.asi": ASI + b"2", "sub/cfg.json": b"2"})
    mgr.install(v2)

    assert (bin64 / "Alpha.asi").read_bytes() == ASI + b"2"
    assert mgr.last_skipped == [("sub/cfg.json", SKIP_CHANGED)]
    assert (bin64 / "cfg.json").read_bytes() == b"1"
    assert _sidecars(bin64) == ["Zed"]
    # What the note says to do works.
    (bin64 / "cfg.json").unlink()
    mgr.install(v2)
    assert mgr.last_skipped == []
    assert (bin64 / "cfg.json").read_bytes() == b"2"
    mgr.uninstall(_plugin(mgr, "Zed"))
    assert not (bin64 / "cfg.json").exists()


def test_uninstall_keeps_a_plugin_file_another_mod_lists(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "A/Core.asi": ASI, "A/Core/data.json": b"1"}))
    mgr.install(_tree(tmp_path / "b", {"B/Bmain.asi": ASI, "B/Core.asi": ASI}))
    assert "Core.asi" in _files(bin64, "Bmain")

    mgr.uninstall(_plugin(mgr, "Core"))
    assert (bin64 / "Core.asi").is_file()
    # Its data stays with it, on the record of the mod that keeps it.
    assert (bin64 / "Core/data.json").is_file()
    assert "Core/data.json" in _files(bin64, "Bmain")
    # With no record of its own left (the legacy path), still kept.
    mgr.uninstall(_plugin(mgr, "Core"))
    assert (bin64 / "Core.asi").is_file()
    assert mgr.last_kept == ["Core.asi"]
    mgr.uninstall(_plugin(mgr, "Bmain"))
    assert not (bin64 / "Core.asi").exists()
    assert not (bin64 / "Core").exists()


def test_cdumm_runtime_plugin_is_never_replaced_or_a_record_name(tmp_path):
    from cdumm.engine.runtime_apply import PLUGIN_FILENAME
    assert PLUGIN_FILENAME == "CdummRuntime.asi"
    bin64 = _bin64(tmp_path)
    (bin64 / PLUGIN_FILENAME).write_bytes(b"MZ cdumm runtime")
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "x", {
        "X/bin64/Xmod.asi": ASI, f"X/bin64/{PLUGIN_FILENAME}": b"MZ old"}))
    assert (bin64 / PLUGIN_FILENAME).read_bytes() == b"MZ cdumm runtime"
    assert mgr.last_skipped == [(f"X/bin64/{PLUGIN_FILENAME}",
                                 SKIP_CDUMM_FILE)]
    assert _sidecars(bin64) == ["Xmod"]
    # A dropped runtime plugin on its own is refused the same way.
    mgr.install(_tree(tmp_path / "y", {PLUGIN_FILENAME: b"MZ old"})
                / PLUGIN_FILENAME)
    assert (bin64 / PLUGIN_FILENAME).read_bytes() == b"MZ cdumm runtime"
    assert mgr.last_skipped == [(PLUGIN_FILENAME, SKIP_CDUMM_FILE)]
    mgr.uninstall(_plugin(mgr, "Xmod"))
    assert (bin64 / PLUGIN_FILENAME).is_file()


def test_proxy_dlls_are_not_installed_as_companions(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    installed = mgr.install(_tree(tmp_path / "w", {
        "W/bin64/Weather.asi": ASI,
        "W/bin64/dxgi.dll": b"MZ reshade",
        "W/bin64/d3d12.dll": b"MZ hook",
        "W/bin64/WeatherHelper.dll": b"MZ helper"}))
    assert sorted(installed) == ["Weather.asi", "WeatherHelper.dll"]
    assert not (bin64 / "dxgi.dll").exists()
    assert not (bin64 / "d3d12.dll").exists()
    assert sorted(mgr.last_skipped) == [
        ("W/bin64/d3d12.dll", SKIP_PROXY_DLL),
        ("W/bin64/dxgi.dll", SKIP_PROXY_DLL)]


def test_only_documentation_next_to_the_plugin_is_skipped(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "s", {
        "M/bin64/Sky.asi": ASI,
        "M/bin64/Sky/data/images/sky_day.dds": b"DDS",
        "M/bin64/Sky/preview/thumb_cache.bin": b"x",
        "M/bin64/Sky/data/credits_roll.json": b"{}",
        "M/bin64/Sky/license.key": b"k",
        "M/bin64/readme.txt": b"read me",
        "M/bin64/docs/manual.txt": b"manual"}))
    for rel in ("Sky/data/images/sky_day.dds", "Sky/preview/thumb_cache.bin",
                "Sky/data/credits_roll.json", "Sky/license.key"):
        assert (bin64 / rel).is_file(), rel
    assert sorted(mgr.last_skipped) == [
        ("M/bin64/docs/manual.txt", SKIP_DOCUMENTATION),
        ("M/bin64/readme.txt", SKIP_DOCUMENTATION)]


def test_plugin_ini_one_folder_above_the_plugin_still_installs(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    installed = mgr.install(_tree(tmp_path / "f", {
        "Foo.ini": b"[a]", "Other.ini": b"[b]", "Foo/Foo.asi": ASI}))
    assert sorted(installed) == ["Foo.asi", "Foo.ini"]
    assert (bin64 / "Foo.ini").read_bytes() == b"[a]"
    assert mgr.last_skipped == [("Other.ini", SKIP_OUTSIDE)]
    mgr.uninstall(_plugin(mgr, "Foo"))
    assert not (bin64 / "Foo.ini").exists()


def test_single_asi_drop_names_what_it_left_behind(tmp_path):
    bin64 = _bin64(tmp_path)
    src = _tree(tmp_path / "d", {
        "S/Seasons.asi": ASI, "S/Seasons.ini": b"[a]",
        "S/Seasons/data/w.json": b"{}", "S/Seasons.toml": b"a=1",
        "S/readme.txt": b"hi"})
    mgr = AsiManager(bin64)
    installed = mgr.install(src / "S" / "Seasons.asi")
    assert sorted(installed) == ["Seasons.asi", "Seasons.ini"]
    assert sorted(mgr.last_skipped) == [
        ("Seasons.toml", SKIP_SINGLE_FILE), ("Seasons/", SKIP_SINGLE_FILE)]


def test_single_asi_drop_over_a_whole_mod_keeps_its_record(tmp_path):
    """Dropping just the updated .asi must not forget the mod's data,
    or a later uninstall would leave it behind."""
    bin64 = _bin64(tmp_path)
    before = _snapshot(bin64)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "S/S.asi": ASI, "S/S/data.json": b"1"}))
    mgr.install(_tree(tmp_path / "v2", {"S.asi": ASI + b"2"}) / "S.asi")
    assert sorted(_files(bin64, "S")) == ["S.asi", "S/data.json"]
    mgr.uninstall(_plugin(mgr, "S"))
    assert _snapshot(bin64) == before


@pytest.mark.parametrize("disabled", [False, True])
def test_failed_update_puts_back_what_it_replaced(tmp_path, disabled):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "S/S.asi": ASI, "S/S.ini": b"user", "S/d/a.json": b"1",
        "S/d/z.json": b"1"}))
    if disabled:
        mgr.disable(_plugin(mgr, "S"))
    before = _snapshot(bin64)
    real_copy = shutil.copy2

    def _copy(s, d, *a, **k):
        # The update's .ini sorts after its plugin and data: everything
        # before it has been replaced when the copy fails.
        if "v2" in Path(s).parts and Path(d).name == "S.ini":
            raise OSError("disk full")
        return real_copy(s, d, *a, **k)

    src = _tree(tmp_path / "v2", {
        "S/S.asi": ASI + b"2", "S/S.ini": b"new", "S/d/a.json": b"2",
        "S/d/z.json": b"2", "S/d/new.json": b"n"})
    with patch("cdumm.asi.asi_manager.shutil.copy2", _copy), \
            pytest.raises(OSError):
        mgr.install(src)
    assert _snapshot(bin64) == before


@pytest.mark.parametrize("damage", ["truncated", "garbage"])
def test_damaged_record_still_protects_the_files_it_names(tmp_path, damage):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "A/A.asi": ASI, "A/Common/lib.json": b"same"}))
    mgr.install(_tree(tmp_path / "b", {
        "B/B.asi": ASI, "B/Common/lib.json": b"same"}))
    text = (bin64 / f"B{SIDECAR_SUFFIX}").read_text("utf-8")
    text = text[:-3] if damage == "truncated" else "{not json"
    (bin64 / f"B{SIDECAR_SUFFIX}").write_text(text, encoding="utf-8")
    mgr.uninstall(_plugin(mgr, "A"))
    assert (bin64 / "Common/lib.json").read_bytes() == b"same"
    assert not (bin64 / "A.asi").exists()


def test_loader_named_dll_inside_a_data_folder_stays_there(tmp_path):
    bin64 = _bin64(tmp_path)
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "d", {
        "S/S.asi": ASI, "S/tools/x64/version.dll": b"MZ tool"}))
    assert not (bin64 / "version.dll").exists()
    assert (bin64 / "tools/x64/version.dll").read_bytes() == b"MZ tool"
    mgr.uninstall(_plugin(mgr, "S"))
    assert not (bin64 / "tools").exists()


def test_kept_files_note_names_them():
    pytest.importorskip("pytestqt")
    from types import SimpleNamespace

    from cdumm.gui.pages.asi_page import AsiPluginsPage
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr
    load_translations("en")
    fake = SimpleNamespace(window=lambda: None)
    with patch("qfluentwidgets.InfoBar") as bar:
        AsiPluginsPage._note_kept(fake, [], [])
        assert not bar.info.called
        AsiPluginsPage._note_kept(fake, ["Core.asi"], {"Weather"})
    kw = bar.info.call_args.kwargs
    assert kw["title"] == tr("asi.uninstall_kept_title")
    assert "Core.asi" in kw["content"] and "Weather" in kw["content"]
