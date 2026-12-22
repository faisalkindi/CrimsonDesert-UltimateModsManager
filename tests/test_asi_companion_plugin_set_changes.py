"""A mod's new version may add, drop or swap a plugin of any name.

An install record named after a plugin the incoming mod ships counts as
that mod's earlier version, so its plugins update together. It could also
be another mod whose plugin this one bundles, so nothing the new version
doesn't ship is deleted, and a helper plugin no record is named after stays
protected.

Every test works in tmp_path; no game folder.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cdumm.asi.asi_manager import SIDECAR_SUFFIX, SKIP_OTHER_MOD, AsiManager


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


@pytest.mark.parametrize("v1, v2, record", [
    (["Foo.asi", "Foo.ini"], ["Foo.asi", "Foo.ini", "Bar.asi"], "Foo"),
    (["Foo.asi", "Foo.ini"], ["Foo.asi", "Foo.ini", "Zed.asi"], "Foo"),
    (["Foo.asi", "Foo.ini", "Bar.asi"],
     ["Foo.asi", "Foo.ini", "Baz.asi"], "Foo"),
    (["Foo.asi", "Foo/d.bin", "Bar.asi"],
     ["Foo.asi", "Foo/d.bin", "Zed.asi"], "Foo"),
    (["Foo.asi", "FooA.asi"], ["Foo.asi", "FooB.asi"], "Foo"),
    (["Foo.addon64", "Foo/s.fx"],
     ["Foo.addon64", "Foo/s.fx", "Bar.addon64"], "Foo"),
    (["Foo.asi", "Foo_x64.dll", "Bar.asi"],
     ["Bar.asi", "Foo_x64.dll", "Baz.asi"], "Bar"),
])
def test_version_that_adds_or_swaps_a_plugin(tmp_path, bin64, v1, v2, record):
    mgr = AsiManager(bin64)
    left = dict.fromkeys(v1, b"1")
    mgr.install(_tree(tmp_path / "v1", left))
    # And it keeps updating, not just once.
    for data in (b"2", b"3"):
        mgr.install(_tree(tmp_path / data.decode(), dict.fromkeys(v2, data)))
        assert mgr.last_skipped == []
        # A plugin no longer shipped stays, on the same record.
        assert _show(bin64) == {**left, **dict.fromkeys(v2, data)}
        assert _records(bin64) == [record]
    _uninstall(mgr, record)
    assert _show(bin64) == {}


def test_record_an_older_cdumm_wrote(tmp_path, bin64):
    """No "folder" mark in it, and more on it than one plugin."""
    old = {"Foo.asi": b"1", "Foo.ini": b"1", "FooA.asi": b"1"}
    _tree(bin64, old)
    (bin64 / f"Foo{SIDECAR_SUFFIX}").write_text(
        json.dumps({"version": 1, "files": sorted(old)}), encoding="utf-8")
    mgr = AsiManager(bin64)
    v2 = {"Foo.asi": b"2", "Foo.ini": b"2", "Bar.asi": b"2"}
    mgr.install(_tree(tmp_path / "v2", v2))
    assert mgr.last_skipped == []
    assert _show(bin64) == {**old, **v2}
    assert _records(bin64) == ["Foo"]


def test_plugin_that_changes_only_in_a_later_version(tmp_path, bin64):
    """v2 adds Bar beside an unchanged Foo, v3 changes both."""
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {"Foo.asi": b"1", "Foo/d": b"1"}))
    for i, foo in ((2, b"1"), (3, b"3")):
        files = {"Foo.asi": foo, "Foo/d": b"%d" % i, "Bar.asi": b"%d" % i}
        mgr.install(_tree(tmp_path / f"v{i}", files))
        assert mgr.last_skipped == []
        assert _show(bin64) == files


def test_nothing_the_new_version_does_not_ship_is_deleted(tmp_path, bin64):
    """The "Core" record could be another mod's: its other plugin, its data
    and the settings the user changed stay, and stay on that record."""
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "Core.asi": b"A", "Core.ini": b"A", "Core/d.bin": b"A",
        "Extra.asi": b"A", "Extra.ini": b"A"}))
    (bin64 / "Core.ini").write_bytes(b"tuned")
    (bin64 / "Extra.ini").write_bytes(b"tuned")
    mgr.install(_tree(tmp_path / "b", {"Core.asi": b"B", "Weather.asi": b"B"}))
    assert mgr.last_skipped == []
    assert _show(bin64) == {
        "Core.asi": b"B", "Weather.asi": b"B", "Core.ini": b"tuned",
        "Core/d.bin": b"A", "Extra.asi": b"A", "Extra.ini": b"tuned"}
    files = json.loads((bin64 / f"Core{SIDECAR_SUFFIX}").read_text())["files"]
    assert set(files) == set(_show(bin64))


def test_helper_that_names_no_record_stays_protected(tmp_path, bin64):
    mgr = AsiManager(bin64)
    a = {"Weather.asi": b"A", "Weather.toml": b"A", "Core.asi": b"A"}
    mgr.install(_tree(tmp_path / "a", a))
    b = {"Seasons.asi": b"B", "Seasons.toml": b"B"}
    mgr.install(_tree(tmp_path / "b", {**b, "Core.asi": b"B"}))
    assert mgr.last_skipped == [("Core.asi", SKIP_OTHER_MOD)]
    assert _show(bin64) == {**a, **b}
    assert _records(bin64) == ["Seasons", "Weather"]


def test_loose_plugin_then_the_whole_mod_is_named_after_it(tmp_path, bin64):
    """Not after the helper, which another mod may bundle as well."""
    mgr = AsiManager(bin64)
    zed = _tree(tmp_path / "z", {
        "Zed.asi": b"1", "Zed/d": b"1", "Common.asi": b"1"})
    mgr.install(zed / "Zed.asi")
    mgr.install(zed)
    assert _records(bin64) == ["Zed"]
    mgr.install(_tree(tmp_path / "a", {
        "Alpha.asi": b"2", "Alpha/d": b"2", "Common.asi": b"2"}))
    assert mgr.last_skipped == [("Common.asi", SKIP_OTHER_MOD)]
    assert _records(bin64) == ["Alpha", "Zed"]


def test_named_plugin_a_third_mod_lists_keeps_its_config_too(tmp_path, bin64):
    """Core.asi can't change while Bmain lists it, so its .ini mustn't."""
    mgr = AsiManager(bin64)
    core = {"Core.asi": b"1", "Core.ini": b"1", "Core/d": b"1"}
    mgr.install(_tree(tmp_path / "a", core))
    mgr.install(_tree(tmp_path / "b", {"Bmain.asi": b"b", "Core.asi": b"1"}))
    mgr.install(_tree(tmp_path / "c", {
        "Cmain.asi": b"c", **dict.fromkeys(core, b"2")}))
    assert sorted(mgr.last_skipped) == [
        (n, SKIP_OTHER_MOD) for n in sorted(core)]
    assert _show(bin64) == {"Bmain.asi": b"b", "Cmain.asi": b"c", **core}
    assert _records(bin64) == ["Bmain", "Cmain", "Core"]


@pytest.mark.parametrize("route", ["zip", "rar"])
def test_import_of_a_version_that_adds_a_plugin(tmp_path, monkeypatch, route):
    import cdumm.engine.import_handler as ih
    import cdumm.gui.fluent_window as fw
    from tests.test_mixed_asi_drop_reaches_worker import _gui_window
    win, _bars = _gui_window(tmp_path, monkeypatch)
    skipped: list = []
    content: dict[str, bytes] = {}

    def extract(_archive, out) -> None:
        _tree(Path(out) / "Mod", content)

    monkeypatch.setattr(ih, "_find_7z", lambda: "7z")
    monkeypatch.setattr(ih, "_extract_rar", extract)
    monkeypatch.setattr(win, "_store_asi_version", lambda *a: None,
                        raising=False)
    win._warn_asi_skipped = skipped.extend

    def drop(files: dict[str, bytes]) -> None:
        content.clear()
        content.update(files)
        archive = tmp_path / f"Mod.{route}"
        if route == "rar":
            archive.write_bytes(b"Rar!")
            fw.CdummWindow._import_with_prechecks(win, archive)
            return
        with zipfile.ZipFile(archive, "w") as zf:
            for name, data in files.items():
                zf.writestr(f"Mod/{name}", data)
        fw.CdummWindow._launch_batch_import(win, [archive])

    v2 = {"Foo.asi": b"2", "Foo.ini": b"2", "Bar.asi": b"2"}
    try:
        drop({"Foo.asi": b"1", "Foo.ini": b"1"})
        drop(v2)
    finally:
        win._db.close()
    got = _show(win._game_dir / "bin64")
    assert {n: got.get(n) for n in v2} == v2
    assert skipped == []
