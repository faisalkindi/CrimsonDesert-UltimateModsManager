"""A mod with several ASI plugins updates as a whole, however it was
installed before.

* the import route installs an import's staged plugins together, so the mod
  gets one install record and its next version finds every plugin on it;
* plugins dropped one by one have a record each, and the mod's next version
  as a folder takes those over;
* a mod whose every plugin another mod holds installs nothing, and a plugin
  that stayed at its old version is named;
* an earlier version's data stays while a newer .asi under another file
  name uses it.

Every test works in tmp_path; no game folder.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cdumm.asi.asi_manager import (
    SIDECAR_SUFFIX,
    SKIP_DOCUMENTATION,
    SKIP_NOTHING_INSTALLED,
    SKIP_OTHER_MOD,
    SKIP_SINGLE_FILE,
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
    return {p.relative_to(bin64).as_posix(): p.read_bytes()
            for p in bin64.rglob("*")
            if p.is_file() and p.name != "CrimsonDesert.exe"
            and not p.name.endswith(SIDECAR_SUFFIX)}


def _records(bin64: Path) -> list[str]:
    return sorted(p.name[: -len(SIDECAR_SUFFIX)]
                  for p in bin64.glob(f"*{SIDECAR_SUFFIX}"))


def _uninstall(mgr: AsiManager, name: str) -> None:
    mgr.uninstall(next(p for p in mgr.scan() if p.name == name))


def _drop_each(mgr: AsiManager, folder: Path) -> None:
    for asi in sorted(folder.glob("*.asi")):
        mgr.install(asi)


@pytest.mark.parametrize("names", [("Foo", "FooHelper"), ("Bar", "Foo")])
@pytest.mark.parametrize("off", [False, True])
def test_folder_update_of_plugins_installed_one_by_one(
        tmp_path, bin64, names, off):
    mgr = AsiManager(bin64)
    v1, v2 = ({**{f"{n}.{ext}": v for n in names for ext in ("asi", "ini")}}
              for v in (b"1", b"2"))
    _drop_each(mgr, _tree(tmp_path / "v1", v1))
    assert _records(bin64) == sorted(names)
    if off:
        mgr.disable(next(p for p in mgr.scan() if p.name == names[1]))
    mgr.install(_tree(tmp_path / "v2", {**v2, "data/d.bin": b"2"}))
    assert mgr.last_skipped == []
    want = {**v2, "data/d.bin": b"2"}
    if off:
        want[f"{names[1]}.asi.disabled"] = want.pop(f"{names[1]}.asi")
    assert _show(bin64) == want
    assert _records(bin64) == [names[0]]
    _uninstall(mgr, names[0])
    assert _show(bin64) == {} and _records(bin64) == []


def test_records_an_older_cdumm_wrote_for_loose_drops(tmp_path, bin64):
    """The same, with the records exactly as v3.17 wrote them."""
    for n in ("Bar", "Foo"):
        (bin64 / f"{n}.asi").write_bytes(b"1")
        (bin64 / f"{n}{SIDECAR_SUFFIX}").write_text(
            json.dumps({"version": 1, "files": [f"{n}.asi"]}), "utf-8")
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v2", {"Bar.asi": b"2", "Foo.asi": b"2"}))
    assert mgr.last_skipped == []
    assert _show(bin64) == {"Bar.asi": b"2", "Foo.asi": b"2"}


def test_folder_update_that_adds_a_plugin_to_a_loose_one(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {"Foo.asi": b"1"}) / "Foo.asi")
    v2 = {"Foo.asi": b"2", "Helper.asi": b"2", "Foo.ini": b"2",
          "Foo/d": b"2"}
    mgr.install(_tree(tmp_path / "v2", v2))
    assert mgr.last_skipped == []
    assert _show(bin64) == v2
    _uninstall(mgr, "Foo")
    assert _show(bin64) == {}


def test_folder_then_loose_then_folder(tmp_path, bin64):
    mgr = AsiManager(bin64)
    names = ("Foo.asi", "FooHelper.asi")
    mgr.install(_tree(tmp_path / "v1", {
        **dict.fromkeys(names, b"1"), "Foo/d": b"1"}))
    _drop_each(mgr, _tree(tmp_path / "v2", dict.fromkeys(names, b"2")))
    v3 = {**dict.fromkeys(names, b"3"), "Foo/d": b"3"}
    mgr.install(_tree(tmp_path / "v3", v3))
    assert mgr.last_skipped == []
    assert _show(bin64) == v3


def test_the_same_plugin_from_another_mod_is_shared_not_taken_over(
        tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"Core.asi": b"c"}) / "Core.asi")
    mgr.install(_tree(tmp_path / "b", {"Bmain.asi": b"b", "Core.asi": b"c"}))
    assert _records(bin64) == ["Bmain", "Core"]
    _uninstall(mgr, "Bmain")
    assert _show(bin64) == {"Core.asi": b"c"}


def test_a_plugin_two_mods_list_is_not_taken_over(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"Core.asi": b"c"}) / "Core.asi")
    mgr.install(_tree(tmp_path / "b", {
        "Bmain.asi": b"b", "Core.asi": b"c", "B/d": b"b"}))
    mgr.install(_tree(tmp_path / "x", {"Cmain.asi": b"x", "Core.asi": b"x"}))
    assert mgr.last_skipped == [("Core.asi", SKIP_OTHER_MOD)]
    assert _show(bin64)["Core.asi"] == b"c"
    assert _records(bin64) == ["Bmain", "Cmain", "Core"]


def test_record_is_not_named_after_a_refused_plugin(tmp_path, bin64):
    """It would have no row in the list to uninstall the mod by."""
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": b"a", "Zz.asi": b"1"}))
    zed = _tree(tmp_path / "z", {"Zed.asi": b"z", "Zz.asi": b"2", "Z/d": b"z"})
    mgr.install(zed / "Zed.asi")
    mgr.install(zed)
    assert mgr.last_skipped == [("Zz.asi", SKIP_OTHER_MOD)]
    assert _records(bin64) == ["A", "Zed"]
    _uninstall(mgr, "Zed")
    assert _show(bin64) == {"A.asi": b"a", "Zz.asi": b"1"}


@pytest.mark.parametrize("second", [b"1", b"3"])
def test_mod_with_a_refused_helper_still_updates(tmp_path, bin64, second):
    """Another mod holds Zz.asi in a different version. This mod's own
    plugin and data must update all the same, each time."""
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"A.asi": b"a", "Zz.asi": b"1"}))
    mgr.install(_tree(tmp_path / "m1", {
        "Main.asi": b"1", "Zz.asi": b"2", "Main/d": b"1"}))
    assert mgr.last_skipped == [("Zz.asi", SKIP_OTHER_MOD)]
    mgr.install(_tree(tmp_path / "m", {"Main.asi": b"x"}) / "Main.asi")
    mgr.install(_tree(tmp_path / "m2", {
        "Main.asi": b"2", "Zz.asi": second, "Main/d": b"2"}))
    assert mgr.last_skipped == (
        [] if second == b"1" else [("Zz.asi", SKIP_OTHER_MOD)])
    assert _show(bin64) == {
        "A.asi": b"a", "Zz.asi": b"1", "Main.asi": b"2", "Main/d": b"2"}
    assert _records(bin64) == ["A", "Main"]


def test_split_records_stay_when_the_new_one_cannot_be_written(
        tmp_path, bin64):
    mgr = AsiManager(bin64)
    names = ("Bar.asi", "Foo.asi")
    _drop_each(mgr, _tree(tmp_path / "v1", dict.fromkeys(names, b"1")))
    with patch("cdumm.asi.asi_manager.os.replace", side_effect=OSError(28)):
        mgr.install(_tree(tmp_path / "v2", dict.fromkeys(names, b"2")))
    assert _records(bin64) == ["Bar", "Foo"]


def test_a_mod_whose_only_plugin_is_refused_installs_nothing(tmp_path, bin64):
    mgr = AsiManager(bin64)
    a = {"A.asi": b"a", "A.ini": b"a", "Core.asi": b"1", "Core.toml": b"1"}
    mgr.install(_tree(tmp_path / "a", a))
    assert mgr.install(_tree(tmp_path / "b", {
        "M/Core.asi": b"2", "M/Core.toml": b"2", "M/Core/new.bin": b"2",
        "M/winmm.dll": b"l", "M/readme.txt": b"hi"})) == []
    assert _show(bin64) == a
    assert _records(bin64) == ["A"]
    assert dict(mgr.last_skipped) == {
        "M/readme.txt": SKIP_DOCUMENTATION,
        **dict.fromkeys(("M/Core.asi", "M/Core.toml", "M/Core/new.bin",
                         "M/winmm.dll"), SKIP_NOTHING_INSTALLED)}


def test_versioned_main_plugin_after_a_helper(tmp_path, bin64):
    mgr = AsiManager(bin64)
    for v in (b"1", b"2"):
        mod = {"Camera.asi": v, f"Foo_v{v.decode()}.asi": v, "Foo/d": v}
        mgr.install(_tree(tmp_path / v.decode(), mod))
        assert mgr.last_skipped == []
        assert mod.items() <= _show(bin64).items()


@pytest.mark.parametrize("folder", [False, True])
def test_new_asi_under_another_name_keeps_the_old_versions_data(
        tmp_path, bin64, folder):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "Foo_v1.asi": b"1", "Foo.ini": b"i", "Foo_v1.ini": b"o",
        "Foo/d": b"d"}))
    v2 = _tree(tmp_path / "v2", {"Foo_v2.asi": b"2"})
    mgr.install(v2 if folder else v2 / "Foo_v2.asi")
    _uninstall(mgr, "Foo_v1")
    assert _show(bin64) == {
        "Foo_v2.asi": b"2", "Foo.ini": b"i", "Foo/d": b"d"}
    _uninstall(mgr, "Foo_v2")
    assert sorted(p.name for p in bin64.iterdir()) == ["CrimsonDesert.exe"]


# ── The import route ──────────────────────────────────────────────────


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("names", [("Foo", "FooHelper"), ("Bar", "Foo")])
def test_rar_drop_then_zip_of_the_next_version(
        tmp_path, monkeypatch, names, batch):
    """GUI handlers and the real worker entry point; only the .rar
    unpacking is stood in for."""
    pytest.importorskip("pytestqt")
    import cdumm.engine.import_handler as ih
    import cdumm.gui.fluent_window as fw
    from tests.test_mixed_asi_drop_reaches_worker import _gui_window
    win, bars = _gui_window(tmp_path, monkeypatch)
    skipped: list = []
    win._warn_asi_skipped = skipped.extend
    monkeypatch.setattr(ih, "_find_7z", lambda: "7z")
    monkeypatch.setattr(
        ih, "_extract_rar",
        lambda _a, out: _tree(Path(out), {
            f"Mod/{n}.asi": b"1" for n in names}) and None)
    rar = tmp_path / "Mod.rar"
    rar.write_bytes(b"Rar!")
    b = win._game_dir / "bin64"
    try:
        if batch:
            fw.CdummWindow._launch_batch_import(win, [rar])
        else:
            fw.CdummWindow._import_with_prechecks(win, rar)
            assert any("+ 2 ASI plugin(s) installed" in text
                       for _kind, text in bars.log)
            assert not list((win._deltas_dir / "_asi_staging").iterdir())
        assert _records(b) == [names[0]]
        with zipfile.ZipFile(tmp_path / "Mod.zip", "w") as zf:
            for n in names:
                zf.writestr(f"Mod/{n}.asi", b"2")
        fw.CdummWindow._launch_batch_import(win, [tmp_path / "Mod.zip"])
    finally:
        win._db.close()
    assert skipped == []
    assert _show(b) == {f"{n}.asi": b"2" for n in names}


def test_gather_puts_picked_plugins_with_the_staged_ones(tmp_path):
    from cdumm.engine.import_handler import gather_loose_loaders
    deltas = tmp_path / "deltas"
    staged = _tree(deltas / "_asi_staging" / "abc", {
        "Main.asi": b"picked", "Main.ini": b"picked"})
    pack = _tree(tmp_path / "pack", {
        "Other/Main.asi": b"other", "Other/Main.ini": b"other",
        "Top/Extra.asi": b"e", "Top/Extra.ini": b"e", "Top/winmm.dll": b"l",
        "Top/unrelated.ini": b"u", "Top/Extra/d.bin": b"d"})
    mine = [staged / "Main.asi", staged / "Main.ini"]
    # Everything already staged together: that folder, as it is.
    assert gather_loose_loaders(
        [*mine, pack / "Other/Main.asi"], deltas) == (staged, [])
    folder, left = gather_loose_loaders(
        [*mine, pack / "Other/Main.asi", pack / "Top/Extra.asi"], deltas)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        "Main.asi": b"picked", "Main.ini": b"picked", "Extra.asi": b"e",
        "Extra.ini": b"e", "winmm.dll": b"l"}
    assert left == [("Extra/", SKIP_SINGLE_FILE)]
    assert folder.parent == staged.parent
    assert (pack / "Top/Extra.asi").is_file()
    assert gather_loose_loaders([tmp_path / "gone.asi"], deltas) == (None, [])


def test_warning_names_a_plugin_that_stayed_at_its_version():
    pytest.importorskip("pytestqt")
    from cdumm.gui.fluent_window import CdummWindow
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr
    load_translations("en")
    kept = tr("asi.skipped_plugin_kept", names="Mod/Foo.asi")
    for skipped, expected in (
            ([("Mod/Foo.asi", SKIP_OTHER_MOD), ("d", SKIP_OTHER_MOD)], True),
            ([("d.json", SKIP_OTHER_MOD)], False),
            ([("Mod/Foo.asi", SKIP_NOTHING_INSTALLED)], False)):
        with patch("cdumm.gui.fluent_window.InfoBar") as bar:
            CdummWindow._warn_asi_skipped(SimpleNamespace(), skipped)
        content = bar.warning.call_args.kwargs["content"]
        assert (kept in content) is expected
