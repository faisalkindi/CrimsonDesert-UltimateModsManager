"""Updates, partial drops and damaged records of whole-folder ASI installs.

* an update never deletes a file the new version doesn't ship (settings,
  or the data folder when only the new .asi was packed), and uninstall
  still removes it;
* the .rar and variant-pack routes, which stage only plugins and their
  .ini, don't undo a whole-folder install, and say what they left out;
* a new version that adds a plugin or renames its .asi updates its files;
* uninstalling a mod's second plugin keeps its .ini with it;
* a plugin whose own record is damaged can be uninstalled;
* a failed copy leaves no half-written plugin or loader DLL;
* a plugin shipped turned off isn't installed beside the enabled one;
* a mod whose only plugin is already there counts as installed.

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
    SKIP_OTHER_MOD,
    AsiManager,
)


@pytest.fixture
def bin64(tmp_path) -> Path:
    b = tmp_path / "game" / "bin64"
    b.mkdir(parents=True)
    (b / "CrimsonDesert.exe").write_bytes(b"MZ game")
    return b


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _show(bin64: Path) -> dict[str, bytes]:
    """Every file but the game's and CDUMM's own records."""
    return {p.relative_to(bin64).as_posix(): p.read_bytes()
            for p in bin64.rglob("*")
            if p.is_file() and p.name != "CrimsonDesert.exe"
            and not p.name.endswith(SIDECAR_SUFFIX)}


def _plugin(mgr: AsiManager, name: str):
    return next(p for p in mgr.scan() if p.name == name)


def _left(bin64: Path) -> list[str]:
    return sorted(p.name for p in bin64.iterdir())


SEASONS = {"Seasons.asi": b"1", "Seasons.ini": b"i", "Seasons.toml": b"t",
           "Seasons/data/s.json": b"{}"}


def test_update_with_only_the_asi_keeps_settings_and_data(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", SEASONS))
    (bin64 / "Seasons.ini").write_bytes(b"tuned")
    mgr.install(_tree(tmp_path / "v2", {"Seasons.asi": b"2"}))
    assert _show(bin64) == {**SEASONS, "Seasons.asi": b"2",
                            "Seasons.ini": b"tuned"}
    mgr.uninstall(_plugin(mgr, "Seasons"))
    assert _left(bin64) == ["CrimsonDesert.exe"]


def test_staged_routes_do_not_undo_a_whole_folder_install(tmp_path, bin64):
    from cdumm.engine.import_handler import (
        _stage_asi_files,
        install_companion_asis,
    )
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "mod", SEASONS))
    staged = _stage_asi_files(_tree(tmp_path / "rar", SEASONS),
                              tmp_path / "deltas")
    mgr.install(Path(staged[0]).parent)
    assert _show(bin64) == SEASONS
    install_companion_asis(_tree(tmp_path / "pack", SEASONS), mgr)
    assert _show(bin64) == SEASONS
    mgr.uninstall(_plugin(mgr, "Seasons"))
    assert _left(bin64) == ["CrimsonDesert.exe"]


def test_variant_pack_plugin_that_was_refused_is_reported(tmp_path, bin64):
    from cdumm.engine.import_handler import install_companion_asis
    seen: list = []
    install_companion_asis(
        _tree(tmp_path / "pack", {"Foo.asi": b"1", "CdummRuntime.asi": b"x"}),
        AsiManager(bin64), on_skipped=seen.extend)
    assert seen == [("CdummRuntime.asi", SKIP_CDUMM_FILE)]


@pytest.mark.parametrize("v1, v2", [
    (["Foo"], ["Foo", "FooHelper"]),
    (["Foo", "Common", "Extra"], ["Foo", "Common"]),
])
def test_update_that_adds_or_drops_a_plugin(tmp_path, bin64, v1, v2):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        **{f"{n}.asi": b"1" for n in v1}, "Foo/data.bin": b"1"}))
    mgr.install(_tree(tmp_path / "v2", {
        **{f"{n}.asi": b"2" for n in v2}, "Foo/data.bin": b"2"}))
    assert mgr.last_skipped == []
    got = _show(bin64)
    assert {n: got[n] for n in (*(f"{n}.asi" for n in v2), "Foo/data.bin")
            } == dict.fromkeys([*(f"{n}.asi" for n in v2), "Foo/data.bin"],
                               b"2")
    assert len(list(bin64.glob(f"*{SIDECAR_SUFFIX}"))) == 1


def test_an_unrelated_mod_bundling_a_helper_is_still_refused(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "Amain.asi": b"A", "Amain.ini": b"A",
        "Core.asi": b"A", "Core/d.bin": b"A"}))
    mgr.install(_tree(tmp_path / "b", {
        "Core.asi": b"B", "Weather.asi": b"B", "Core/d.bin": b"B"}))
    assert sorted(mgr.last_skipped) == [
        ("Core.asi", SKIP_OTHER_MOD), ("Core/d.bin", SKIP_OTHER_MOD)]
    assert _show(bin64)["Core.asi"] == b"A"


@pytest.mark.parametrize("old, new", [
    ("Foo_v1", "Foo_v2"), ("Foo", "Foo-1.2.0"), ("Foov30", "Foov31")])
@pytest.mark.parametrize("first_out", [0, 1])
def test_version_in_the_plugin_name(tmp_path, bin64, old, new, first_out):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        f"{old}.asi": b"1", "Foo.toml": b"1", "Foo/d.bin": b"1"}))
    mgr.install(_tree(tmp_path / "v2", {
        f"{new}.asi": b"2", "Foo.toml": b"2", "Foo/d.bin": b"2"}))
    assert mgr.last_skipped == []
    assert _show(bin64)["Foo/d.bin"] == b"2"
    names = [old, new]
    mgr.uninstall(_plugin(mgr, names.pop(first_out)))
    # The version that stays keeps its data.
    assert _show(bin64)["Foo/d.bin"] == b"2"
    assert _show(bin64)["Foo.toml"] == b"2"
    mgr.uninstall(_plugin(mgr, names[0]))
    assert _left(bin64) == ["CrimsonDesert.exe"]


def test_numbered_plugins_are_not_versions_of_each_other(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"Part1.asi": b"1", "C/x.bin": b"1"}))
    mgr.install(_tree(tmp_path / "b", {"Part2.asi": b"1", "C/x.bin": b"2"}))
    assert mgr.last_skipped == [("C/x.bin", SKIP_OTHER_MOD)]


def test_second_plugin_of_a_mod_keeps_its_config(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mod = {"Foo.asi": b"1", "Foo.ini": b"i", "Helper.asi": b"h",
           "Helper.ini": b"hi"}
    mgr.install(_tree(tmp_path / "mod", mod))
    assert mgr.uninstall(_plugin(mgr, "Helper")) == []
    assert _show(bin64) == mod
    assert mgr.last_kept == ["Helper.asi"]
    assert mgr.last_kept_by == ["Foo"]
    # With Foo.asi deleted by hand there is no Foo row left to uninstall.
    (bin64 / "Foo.asi").unlink()
    mgr.uninstall(_plugin(mgr, "Helper"))
    assert _show(bin64) == {"Foo.ini": b"i"}


def test_plugin_with_its_own_damaged_record_can_be_uninstalled(
        tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "mod", {"Foo.asi": b"1", "Foo.ini": b"x"}))
    rec = bin64 / f"Foo{SIDECAR_SUFFIX}"
    rec.write_text(rec.read_text("utf-8")[:-6], encoding="utf-8")
    mgr.uninstall(_plugin(mgr, "Foo"))
    assert mgr.last_kept == []
    assert _left(bin64) == ["CrimsonDesert.exe"]


def test_failed_record_write_leaves_the_old_record(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mod = _tree(tmp_path / "mod", {"Foo.asi": b"1"})
    mgr.install(mod)
    rec = bin64 / f"Foo{SIDECAR_SUFFIX}"
    before = rec.read_bytes()
    _tree(mod, {"new.json": b"n"})
    with patch("cdumm.asi.asi_manager.os.replace", side_effect=OSError(28)):
        mgr.install(mod)
    assert rec.read_bytes() == before
    assert not list(bin64.glob("*.tmp"))


@pytest.mark.parametrize("single", [False, True])
@pytest.mark.parametrize("victim", ["Foo.asi", "winmm.dll"])
def test_disk_full_leaves_no_truncated_file(tmp_path, bin64, victim, single):
    src = _tree(tmp_path / "mod", {"Foo.asi": b"12345", "winmm.dll": b"12345"})
    real = shutil.copy2

    def _full(s, d, *a, **k):
        if Path(s).name == victim:
            Path(d).write_bytes(b"123")
            raise OSError(28, "No space left on device")
        return real(s, d, *a, **k)

    with patch("cdumm.asi.asi_manager.shutil.copy2", _full), \
            pytest.raises(OSError):
        AsiManager(bin64).install(src / "Foo.asi" if single else src)
    assert _left(bin64) == ["CrimsonDesert.exe"]


@pytest.mark.parametrize("ext", ["asi", "addon64"])
def test_plugin_shipped_disabled_takes_the_installed_ones_state(
        tmp_path, bin64, ext):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "Foo.asi": b"1", f"Opt.{ext}.disabled": b"1"}))
    assert _show(bin64)[f"Opt.{ext}.disabled"] == b"1"
    mgr.enable(_plugin(mgr, "Opt"))
    v2 = _tree(tmp_path / "v2", {"Foo.asi": b"2",
                                 f"Opt.{ext}.disabled": b"2"})
    mgr.install(v2)
    assert _show(bin64) == {"Foo.asi": b"2", f"Opt.{ext}": b"2"}
    mgr.disable(_plugin(mgr, "Opt"))
    mgr.install(v2)
    assert _show(bin64) == {"Foo.asi": b"2", f"Opt.{ext}.disabled": b"2"}
    mgr.uninstall(_plugin(mgr, "Foo"))
    assert _left(bin64) == ["CrimsonDesert.exe"]


def test_a_mod_whose_only_plugin_is_already_there_is_installed(
        tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": b"1", "Helper.asi": b"h"}))
    assert mgr.install(_tree(tmp_path / "b", {"Helper.asi": b"h"})) == [
        "Helper.asi"]


@pytest.mark.parametrize("batch", [False, True])
def test_rar_drop_names_what_it_left_out_and_keeps_a_disabled_plugin_off(
        tmp_path, monkeypatch, batch):
    """The .rar route end to end (GUI handlers, real worker entry point;
    only the unpacking itself is stood in for)."""
    pytest.importorskip("pytestqt")
    import cdumm.engine.import_handler as ih
    import cdumm.gui.fluent_window as fw
    from tests.test_mixed_asi_drop_reaches_worker import _gui_window
    win, bars = _gui_window(tmp_path, monkeypatch)
    monkeypatch.setattr(ih, "_find_7z", lambda: "7z")
    monkeypatch.setattr(
        ih, "_extract_rar",
        lambda _a, out: _tree(Path(out), {
            **{f"Mod/{k}": v for k, v in SEASONS.items()},
            "Mod/readme.txt": b"hi"}) and None)
    monkeypatch.setattr(win, "_warn_asi_skipped", lambda *_a: None,
                        raising=False)
    drop = tmp_path / "Seasons.rar"
    drop.write_bytes(b"Rar!")
    b = win._game_dir / "bin64"
    (b / "Seasons.asi.disabled").write_bytes(b"old")
    try:
        if batch:
            fw.CdummWindow._launch_batch_import(win, [drop])
        else:
            fw.CdummWindow._import_with_prechecks(win, drop)
    finally:
        win._db.close()
    assert _show(b) == {"Seasons.asi.disabled": b"1", "Seasons.ini": b"i"}
    rec = json.loads((b / f"Seasons{SIDECAR_SUFFIX}").read_text("utf-8"))
    assert sorted(rec["files"]) == ["Seasons.asi.disabled", "Seasons.ini"]
    note = " ".join(t for kind, t in bars.log if kind == "warning")
    assert "Mod/Seasons.toml" in note and "Mod/Seasons/data/s.json" in note
    assert "readme.txt" not in note
