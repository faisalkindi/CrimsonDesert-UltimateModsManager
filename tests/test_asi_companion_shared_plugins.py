"""Every plugin an ASI mod ships is installed, and nothing another mod
needs goes with it.

CDUMM can't tell a new version that adds, drops or swaps a plugin from
another mod that bundles the same one. So it never refuses a plugin over
who installed it before: the incoming mod's plugins all go in, as they did
before whole folders were installed, and a replaced one that another
install record lists is named. Files can be on several records, and the
last one uninstalled removes them. A data file is replaced only while it is
as CDUMM installed it, which the record's hash tells.

Every test works in tmp_path; no game folder.
"""
from __future__ import annotations

import os
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cdumm.asi.asi_manager import (
    NOTE_REPLACED,
    SIDECAR_SUFFIX,
    SKIP_CHANGED,
    SKIP_GAME_FILE,
    SKIP_OTHER_MOD,
    SKIP_SINGLE_FILE,
    AsiManager,
)


@pytest.fixture(autouse=True)
def _english():
    """The notices are checked by their text, so don't depend on an earlier
    test having loaded the translations."""
    from cdumm.i18n import load
    load("en")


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


def _uninstall(mgr: AsiManager, name: str) -> list[str]:
    return mgr.uninstall(next(p for p in mgr.scan() if p.name == name))


def _uninstall_all(mgr: AsiManager) -> None:
    """Every row, and once more those the first pass kept."""
    for _ in range(2):
        for p in mgr.scan():
            mgr.uninstall(p)


def _old_record(bin64: Path, name: str, files: dict[str, bytes]) -> None:
    """Files and a record as v3.17 left them."""
    _tree(bin64, files)
    (bin64 / f"{name}{SIDECAR_SUFFIX}").write_text(
        json.dumps({"version": 1, "files": sorted(files)}), encoding="utf-8")


def _drop(mgr: AsiManager, folder: Path, route: str) -> None:
    if route == "folder":
        mgr.install(folder)
    else:
        for asi in sorted(folder.glob("*.asi")):
            mgr.install(asi)


PLUGIN_SETS = [
    # v1, v2
    (["Foo.asi"], ["Foo.asi", "Bar.asi"]),
    (["Foo.asi", "Foo.ini"], ["Foo.asi", "Foo.ini", "Zed.asi"]),
    (["Foo.asi", "Bar.asi"], ["Foo.asi"]),
    (["Foo.asi", "Foo.ini", "Bar.asi", "Bar.ini"], ["Foo.asi", "Foo.ini"]),
    (["Foo.asi", "Foo/d.bin", "Bar.asi"], ["Foo.asi", "Foo/d.bin"]),
    (["Foo.asi", "Bar.asi"], ["Foo.asi", "Baz.asi"]),
    (["Foo.asi", "Foo.ini", "Bar.asi", "Bar.ini"],
     ["Foo.asi", "Foo.ini", "Baz.asi", "Baz.ini"]),
    (["Foo.addon64", "Foo/s.fx", "Bar.asi"], ["Foo.addon64", "Foo/s.fx"]),
    (["Camera.asi", "Foo_v1.asi", "Foo/d.bin"],
     ["Camera.asi", "Foo_v2.asi", "Foo/d.bin"]),
]


@pytest.mark.parametrize("route", ["folder", "one by one", "v3.17"])
@pytest.mark.parametrize("v1, v2", PLUGIN_SETS)
def test_new_version_with_other_plugins_updates_everything(
        tmp_path, bin64, v1, v2, route):
    mgr = AsiManager(bin64)
    first = dict.fromkeys(v1, b"1")
    if route == "v3.17":
        # It copied no data folders, and named the record after the first
        # plugin in walk order.
        first = {n: d for n, d in first.items() if "/" not in n}
        name = min(n for n in first if n.endswith((".asi", ".addon64")))
        _old_record(bin64, Path(name).stem, first)
    else:
        _drop(mgr, _tree(tmp_path / "v1", first), route)
    have = _show(bin64)
    for data in (b"2", b"3"):
        mod = dict.fromkeys(v2, data)
        mgr.install(_tree(tmp_path / data.decode(), mod))
        have.update(mod)
        assert mgr.last_skipped == []
        assert _show(bin64) == have  # all new, and nothing deleted
    _uninstall_all(mgr)
    assert sorted(p.name for p in bin64.iterdir()) == ["CrimsonDesert.exe"]


def test_replaced_plugin_of_another_mod_is_installed_and_named(
        tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {
        "Weather.asi": b"A", "Weather.toml": b"A", "Core.asi": b"A"}))
    b = _tree(tmp_path / "b", {"Seasons.asi": b"B", "Core.asi": b"B"})
    mgr.install(b)
    assert mgr.last_skipped == []
    assert mgr.last_replaced == [("Core.asi", ["Weather"])]
    assert mgr.last_notes == [("Core.asi (Weather)", NOTE_REPLACED)]
    assert _show(bin64)["Core.asi"] == b"B"
    mgr.install(b)  # the same again replaces nothing
    assert mgr.last_notes == []
    _uninstall(mgr, "Seasons")
    assert _show(bin64) == {
        "Weather.asi": b"A", "Weather.toml": b"A", "Core.asi": b"B"}


@pytest.mark.parametrize("single", [False, True])
@pytest.mark.parametrize("old", [False, True])
def test_standalone_plugin_over_a_mod_that_bundles_it(
        tmp_path, bin64, single, old):
    """That mod's record is named Core. The standalone Core takes the name;
    uninstalling it must not take Weather along, nor Core.asi, which Weather
    may load."""
    mgr = AsiManager(bin64)
    mod = {"Core.asi": b"A", "Weather.asi": b"A", "Weather.ini": b"A"}
    if old:
        _old_record(bin64, "Core", mod)
    else:
        mgr.install(_tree(tmp_path / "a", {
            **mod, "Core.ini": b"A", "data/w.bin": b"A"}))
        (bin64 / "Core.ini").unlink()
    have = _show(bin64)
    core = _tree(tmp_path / "c", {"Core.asi": b"C"})
    mgr.install(core / "Core.asi" if single else core)
    assert mgr.last_replaced == [("Core.asi", ["Weather"])]
    assert _records(bin64) == ["Core", "Weather"]
    assert _uninstall(mgr, "Core") == []
    assert mgr.last_kept == ["Core.asi"] and mgr.last_kept_by == ["Weather"]
    assert _show(bin64) == {**have, "Core.asi": b"C"}
    _uninstall(mgr, "Weather")
    assert _show(bin64) == {}


def test_uninstall_leaves_what_a_staying_plugin_may_use(tmp_path, bin64):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "a", {"Core.asi": b"c"}) / "Core.asi")
    mgr.install(_tree(tmp_path / "b", {
        "Bmain.asi": b"b", "Bmain.toml": b"b", "Bmain/d.bin": b"b",
        "Core.asi": b"c", "Core_keys.json": b"k", "Core/d.bin": b"k",
        "presets/x.json": b"x"}))
    _uninstall(mgr, "Bmain")
    # Bmain's own files go. Core's stay, and so does one that could be
    # either's; Core's record has them now.
    left = {"Core.asi": b"c", "Core_keys.json": b"k", "Core/d.bin": b"k",
            "presets/x.json": b"x"}
    assert _show(bin64) == left
    assert mgr.last_kept_by == ["Core"]
    _uninstall(mgr, "Core")
    assert sorted(p.name for p in bin64.iterdir()) == ["CrimsonDesert.exe"]


def test_settings_the_user_changed(tmp_path, bin64):
    """An .ini follows the old rule (the mod's replaces it). Any other file
    was never installed before, so a changed one stays and is reported, on
    each update, until the user deletes it."""
    mgr = AsiManager(bin64)
    names = ("Foo.asi", "Foo.ini", "Foo.json", "Foo/d.bin", "helper.dll")
    mgr.install(_tree(tmp_path / "v1", dict.fromkeys(names, b"1")))
    for n in ("Foo.ini", "Foo.json", "helper.dll"):
        (bin64 / n).write_bytes(b"tuned")
    for v in (b"2", b"3"):
        src = _tree(tmp_path / v.decode(), dict.fromkeys(names, v))
        mgr.install(src)
        assert mgr.last_skipped == [("Foo.json", SKIP_CHANGED)]
        assert _show(bin64) == {**dict.fromkeys(names, v),
                                "Foo.json": b"tuned"}
    (bin64 / "Foo.json").unlink()
    mgr.install(src)
    assert _show(bin64) == dict.fromkeys(names, b"3")


def test_data_of_other_mods_and_the_user_stays(tmp_path, bin64):
    mgr = AsiManager(bin64)
    core = {"Core.asi": b"c", "config.json": b"A"}
    mgr.install(_tree(tmp_path / "a", core))
    (bin64 / "config.json").write_bytes(b"tuned")
    (bin64 / "mine.toml").write_bytes(b"mine")
    (bin64 / "settings.ini").write_bytes(b"mine")
    # B bundles the same Core, C shares no plugin.
    mgr.install(_tree(tmp_path / "b", {
        "B.asi": b"B", "Core.asi": b"c", "config.json": b"B",
        "mine.toml": b"B", "settings.ini": b"B"}))
    assert sorted(mgr.last_skipped) == [
        ("config.json", SKIP_CHANGED), ("mine.toml", SKIP_GAME_FILE),
        ("settings.ini", SKIP_GAME_FILE)]
    mgr.install(_tree(tmp_path / "c", {"C.asi": b"C", "config.json": b"C"}))
    assert mgr.last_skipped == [("config.json", SKIP_OTHER_MOD)]
    _uninstall(mgr, "C")
    _uninstall(mgr, "Core")
    assert _show(bin64)["config.json"] == b"tuned"  # B lists it too
    _uninstall(mgr, "B")
    assert _show(bin64) == {"mine.toml": b"mine", "settings.ini": b"mine"}


def test_loose_plugin_then_the_whole_mod(tmp_path, bin64):
    """The record is named after the main plugin when it can be, not after
    a helper that sorts first and that another mod may bundle too."""
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "z", {
        "Zed.asi": b"1", "Zed/d": b"1", "Common.asi": b"1"}))
    assert _records(bin64) == ["Zed"]
    # Dropped one by one afterwards, then as a folder again.
    v2 = {"Zed.asi": b"2", "Common.asi": b"2"}
    _drop(mgr, _tree(tmp_path / "v2", v2), "one by one")
    v3 = {"Zed.asi": b"3", "Common.asi": b"3", "Zed/d": b"3"}
    mgr.install(_tree(tmp_path / "v3", v3))
    assert mgr.last_skipped == []
    assert _show(bin64) == v3


def test_records_of_an_earlier_test_build(tmp_path, bin64):
    """They may carry "folder" and "refused", and have no hashes."""
    mgr = AsiManager(bin64)
    _tree(bin64, {"A.asi": b"1", "Core.asi": b"1", "Main.asi": b"1",
                  "Main/d": b"1"})
    for name, rec in {
            "A": {"version": 1, "files": ["A.asi", "Core.asi"],
                  "folder": True},
            "Main": {"version": 2, "files": ["Main.asi", "Main/d"],
                     "dirs": ["Main"], "folder": True,
                     "refused": ["core.asi"]}}.items():
        (bin64 / f"{name}{SIDECAR_SUFFIX}").write_text(json.dumps(rec))
    mgr.install(_tree(tmp_path / "m", {
        "Main.asi": b"2", "Core.asi": b"2", "Main/d": b"1"}))
    assert mgr.last_skipped == []
    assert _show(bin64) == {"A.asi": b"1", "Core.asi": b"2",
                            "Main.asi": b"2", "Main/d": b"1"}
    _uninstall_all(mgr)
    assert sorted(p.name for p in bin64.iterdir()) == ["CrimsonDesert.exe"]


@pytest.mark.parametrize("folder", [False, True])
def test_new_asi_under_another_name_keeps_the_old_versions_data(
        tmp_path, bin64, folder):
    mgr = AsiManager(bin64)
    mgr.install(_tree(tmp_path / "v1", {
        "Foo_v1.asi": b"1", "Foo.ini": b"i", "Foo_v1.ini": b"o",
        "Foo/d": b"d", "keys.json": b"k"}))
    v2 = _tree(tmp_path / "v2", {"Foo_v2.asi": b"2"})
    mgr.install(v2 if folder else v2 / "Foo_v2.asi")
    _uninstall(mgr, "Foo_v1")
    assert _show(bin64) == {"Foo_v2.asi": b"2", "Foo.ini": b"i",
                            "Foo/d": b"d", "keys.json": b"k"}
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
        assert len(_records(b)) == 1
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


@pytest.mark.parametrize("route", ["zip", "rar"])
def test_import_of_a_version_that_swaps_a_plugin(tmp_path, monkeypatch, route):
    """All of the new version goes in, and one notice says what replaced a
    file that is on another record."""
    pytest.importorskip("pytestqt")
    import cdumm.engine.import_handler as ih
    import cdumm.gui.fluent_window as fw
    from cdumm.i18n import tr
    from tests.test_mixed_asi_drop_reaches_worker import _gui_window
    win, bars = _gui_window(tmp_path, monkeypatch)
    content: dict[str, bytes] = {}
    monkeypatch.setattr(ih, "_find_7z", lambda: "7z")
    monkeypatch.setattr(ih, "_extract_rar", lambda _a, out: _tree(
        Path(out) / "Mod", content) and None)
    win._warn_asi_skipped = (
        lambda notes: fw.CdummWindow._warn_asi_skipped(win, notes))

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

    v1 = dict.fromkeys(("Foo.asi", "Foo.ini", "Bar.asi", "Bar.ini"), b"1")
    v2 = dict.fromkeys(("Foo.asi", "Foo.ini", "Baz.asi", "Baz.ini"), b"2")
    try:
        drop(v1)
        bars.log.clear()
        drop(v2)
    finally:
        win._db.close()
    assert _show(win._game_dir / "bin64") == {**v1, **v2}
    notes = [text for kind, text in bars.log
             if kind == "warning" and "Foo.asi" in text]
    assert len(notes) == 1
    assert "Foo.asi (Bar)" in notes[0] and "Foo.ini (Bar)" in notes[0]
    assert tr("asi.skipped_msg", details="") not in notes[0]


def test_warning_for_replaced_and_skipped_files():
    pytest.importorskip("pytestqt")
    from cdumm.gui.fluent_window import CdummWindow
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr
    load_translations("en")
    replaced = ("Core.asi (Weather)", NOTE_REPLACED)
    told = tr("asi.replaced_msg", files="Core.asi (Weather)")
    for notes, title, expected in (
            ([replaced], "asi.replaced_title", told),
            ([("x.json", SKIP_CHANGED), replaced], "asi.skipped_title",
             tr("asi.skipped_msg", details="x.json ("
                + tr("asi.skip_reason_changed") + ")") + " " + told)):
        with patch("cdumm.gui.fluent_window.InfoBar") as bar:
            CdummWindow._warn_asi_skipped(SimpleNamespace(), notes)
        kw = bar.warning.call_args.kwargs
        assert kw["title"] == tr(title)
        assert kw["content"] == expected


@pytest.mark.parametrize(("first", "second", "leaves"), [
    ({"Bar.asi"}, set(), "Foo"),            # v2 drops a helper
    (set(), {"Bar.asi"}, "Bar"),            # v2 adds one
    (set(), {"Bar.asi"}, "Foo"),
])
def test_uninstalling_one_plugin_keeps_what_is_known_of_shared_data(
        bin64, tmp_path, first, second, leaves):
    """The record that stays learns how the data file was last installed.
    With only the older version's hash, the next version took an untouched
    file for one the user changed and kept it."""
    mgr = AsiManager(bin64)
    base = {"Foo.asi", "Foo.json", "Foo/d.bin"}

    def version(n: int, names: set[str]) -> dict[str, bytes]:
        files = dict.fromkeys(names, b"%d" % n)
        mgr.install(_tree(tmp_path / f"v{n}", files))
        return files

    version(1, base | first)
    version(2, base | second)
    _uninstall(mgr, leaves)
    v3 = version(3, base | second)
    assert mgr.last_skipped == []
    assert v3.items() <= _show(bin64).items()

    # One the user did change is still kept.
    (bin64 / "Foo.json").write_bytes(b"mine")
    _uninstall(mgr, leaves)
    version(4, base | second)
    if (bin64 / "Foo.json").read_bytes() != b"4":
        assert (bin64 / "Foo.json").read_bytes() == b"mine"
        assert ("Foo.json", SKIP_CHANGED) in mgr.last_skipped


def test_versions_of_one_size_and_time_are_told_apart(tmp_path, bin64):
    """Archives often give every file the same time."""
    mgr = AsiManager(bin64)
    trees = [_tree(tmp_path / n, {"Core.asi": n.encode()}) for n in "ab"]
    for tree in trees:
        os.utime(tree / "Core.asi", ns=(10**18, 10**18))
    a, b = trees
    mgr.install(a)
    mgr.install(a)      # the same again
    os.utime(bin64 / "Core.asi", ns=(10**18, 10**18))
    mgr.install(b)
    assert _show(bin64)["Core.asi"] == b"b"
    (a / "Core.asi").write_bytes(b"c")      # an update of the same size
    (bin64 / "Core.asi").write_bytes(b"a")
    for p in (a / "Core.asi", bin64 / "Core.asi"):
        os.utime(p, ns=(10**18, 10**18))
    mgr.install(a)
    assert _show(bin64)["Core.asi"] == b"c"
