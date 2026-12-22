"""ReShade preset packs: removal never takes ReShade's own files, only
preset / shader / texture files are installed, and failures leave nothing
behind.

Regression tests for the review of the preset pack installer. Engine and
page level; every test works in tmp_path, never a real game dir.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import reshade_pack as rp

PRESET = "Techniques=Bloom@Bloom.fx\n[Bloom.fx]\nThreshold=0.5\n"


def _game(tmp_path: Path, ini_text: str | None = None) -> Path:
    game = tmp_path / "game"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "dxgi.dll").write_bytes(b"MZ fake reshade")
    if ini_text is not None:
        (bin64 / "ReShade.ini").write_text(ini_text, encoding="utf-8")
    return game


def _targets(game: Path, base: Path | None = None) -> rp.SearchTargets:
    bin64 = game / "bin64"
    ini = bin64 / "ReShade.ini"
    return rp.read_search_targets(bin64, ini if ini.is_file() else None,
                                  presets_dir=base)


def _mk(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix()
            for p in root.rglob("*") if p.is_file()}


def _rewrite_later(p: Path, data: bytes) -> None:
    """Someone else (ReShade's installer) writes ``p`` after CDUMM did.
    The mtime is pushed a second on, as a later write would have it; the
    file system clock is too coarse to rely on within one test."""
    st = p.stat() if p.exists() else None
    p.write_bytes(data)
    if st is not None:
        later = st.st_mtime_ns + 1_000_000_000
        os.utime(p, ns=(later, later))


class _FakeDb:
    def __init__(self) -> None:
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute(
            "CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")


# ---- 1. Removal never deletes ReShade's own files --------------------------

def test_reshade_rewriting_a_pack_file_keeps_it_on_remove(tmp_path) -> None:
    """Pack installed before ReShade's effects; ReShade's installer then
    puts its own ReShade.fxh (same bytes) at the same path."""
    game = _game(tmp_path)
    t = _targets(game)
    reg = rp.new_registry()
    fxh = b"// ReShade.fxh\n"
    rp.install_preset_pack(_mk(tmp_path / "P", {
        "P.ini": PRESET.encode(), "Shaders/ReShade.fxh": fxh,
        "Shaders/Bloom.fx": b"bloom"}), "P", t, reg)
    _rewrite_later(t.shaders_dir / "ReShade.fxh", fxh)
    (t.shaders_dir / "Vignette.fx").write_bytes(b"reshade vignette")

    res = rp.remove_preset_pack("P", reg)
    assert (t.shaders_dir / "ReShade.fxh").read_bytes() == fxh
    assert (t.shaders_dir / "ReShade.fxh") in res.kept_modified
    assert (t.shaders_dir / "Vignette.fx").is_file()
    assert not (t.shaders_dir / "Bloom.fx").exists()  # the pack's own file


def test_remove_after_reshade_was_removed_and_reinstalled(tmp_path) -> None:
    """'Remove ReShade' deletes reshade-shaders/; ReShade is installed
    again with its own ReShade.fxh. Removing the pack keeps that file,
    with or without the registry being told about the deletion."""
    fxh = b"// ReShade.fxh shipped by ReShade 6\n"
    for forget in (True, False):
        root = tmp_path / ("forget" if forget else "stale")
        game = _game(root)
        t = _targets(game)
        reg = rp.new_registry()
        rp.install_preset_pack(_mk(root / "P", {
            "P.ini": PRESET.encode(), "Shaders/ReShade.fxh": fxh,
            "Shaders/Bloom.fx": b"bloom"}), "P", t, reg)
        old = (t.shaders_dir / "ReShade.fxh").stat()
        shutil.rmtree(game / "bin64" / "reshade-shaders")
        if forget:
            assert rp.forget_missing_files(reg) == 2
        t.shaders_dir.mkdir(parents=True)
        new_fxh = t.shaders_dir / "ReShade.fxh"
        new_fxh.write_bytes(fxh)
        later = old.st_mtime_ns + 1_000_000_000
        os.utime(new_fxh, ns=(later, later))
        (t.shaders_dir / "Vignette.fx").write_bytes(b"v")

        res = rp.remove_preset_pack("P", reg)
        assert new_fxh.read_bytes() == fxh, forget
        assert new_fxh not in res.deleted
        assert (t.shaders_dir / "Vignette.fx").is_file()
        assert (game / "bin64" / "P.ini").is_file() is False


# ---- 2. Only preset, shader and texture files are installed ----------------

@pytest.mark.parametrize("search", [r".\**", "**", r".\\"])
def test_dlls_in_a_pack_never_land_next_to_the_game_exe(
        tmp_path, search) -> None:
    game = _game(tmp_path, f"[GENERAL]\nEffectSearchPaths={search}\n"
                           f"TextureSearchPaths={search}\n")
    t = _targets(game)
    bin64 = game / "bin64"
    src = _mk(tmp_path / "P", {"P.ini": PRESET.encode(),
                               "Shaders/Bloom.fx": b"bloom",
                               "Shaders/version.dll": b"MZ evil",
                               "Shaders/run.exe": b"MZ evil",
                               "Textures/winmm.dll": b"MZ evil2",
                               "Textures/lut.png": b"png"})
    res = rp.install_preset_pack(src, "P", t, rp.new_registry())
    assert not (bin64 / "version.dll").exists()
    assert not (bin64 / "winmm.dll").exists()
    assert not any(p.suffix in (".dll", ".exe") and p.name != "dxgi.dll"
                   for p in game.rglob("*"))
    assert {"Shaders/version.dll", "Shaders/run.exe",
            "Textures/winmm.dll"} <= set(res.skipped)
    if search.endswith("**"):
        # Recursive search of bin64 itself: the pack's files go into
        # reshade-shaders/ below it, which ReShade still searches.
        assert t.shaders_dir == bin64 / "reshade-shaders" / "Shaders"
        assert (t.shaders_dir / "Bloom.fx").is_file()
    else:
        assert t.shaders_dir == bin64
        assert (bin64 / "Bloom.fx").is_file()


def test_archive_with_a_dll_is_not_routed_as_a_preset_pack(tmp_path) -> None:
    z = tmp_path / "pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("P.ini", PRESET)
        zf.writestr("Shaders/Bloom.fx", b"//")
        zf.writestr("dinput8.dll", b"MZ")
    assert rp.looks_like_preset_pack(z) is False
    folder = _mk(tmp_path / "f", {"P.ini": PRESET.encode(),
                                  "Shaders/version.dll": b"MZ"})
    assert rp.looks_like_preset_pack(folder) is False


@pytest.mark.parametrize("junk", ["Thumbs.db", ".DS_Store", "desktop.ini"])
def test_os_junk_files_are_not_installed_and_do_not_block_packs(
        tmp_path, junk) -> None:
    game = _game(tmp_path)
    t = _targets(game)
    reg = rp.new_registry()
    for name in ("A", "B"):
        rp.install_preset_pack(_mk(tmp_path / name, {
            f"{name}.ini": PRESET.encode(),
            f"Textures/{name.lower()}.png": name.encode(),
            f"Textures/{junk}": f"junk from {name}".encode(),
            f"Shaders/{junk}": f"junk from {name}".encode(),
            junk: b"root junk"}), name, t, reg)
    assert not any(p.name == junk for p in game.rglob("*"))
    assert set(rp.installed_packs(reg)) == {"A", "B"}


# ---- 4. A different pack with the same file name does not replace it ------

def test_unrelated_pack_with_the_same_file_name_is_kept_apart(
        tmp_path) -> None:
    game = _game(tmp_path)
    db = _FakeDb()
    single = _mk(tmp_path / "dl1", {"Foo.ini": PRESET.encode()}) / "Foo.ini"
    rp.install_pack_from_path(single, game, db)
    z = tmp_path / "dl2" / "Foo.zip"
    z.parent.mkdir()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Bar.ini", PRESET.replace("0.5", "0.9"))
        zf.writestr("Shaders/Bloom.fx", b"b")
    res = rp.install_pack_from_path(z, game, db)

    assert res.name == "Foo (2)"
    assert (game / "bin64" / "Foo.ini").is_file()
    assert (game / "bin64" / "Bar.ini").is_file()
    assert set(rp.installed_packs(rp.load_registry(db))) == {"Foo", "Foo (2)"}

    # A new version of the same pack (same preset name) can still update it.
    v2 = _mk(tmp_path / "dl3", {
        "Foo.ini": PRESET.replace("0.5", "0.7").encode()}) / "Foo.ini"
    assert rp.install_pack_from_path(
        v2, game, db, on_same_name="replace").name == "Foo"
    assert set(rp.installed_packs(rp.load_registry(db))) == {"Foo", "Foo (2)"}
    assert "0.7" in (game / "bin64" / "Foo.ini").read_text(encoding="utf-8")


# ---- 5. A failed reinstall puts everything back ----------------------------

def test_failed_reinstall_restores_the_previous_version(
        tmp_path, monkeypatch) -> None:
    game = _game(tmp_path)
    t = _targets(game)
    reg = rp.new_registry()
    v1 = _mk(tmp_path / "v1", {"P.ini": PRESET.encode(),
                               "Shaders/A.fx": b"A v1",
                               "Shaders/B.fx": b"B v1"})
    v2 = _mk(tmp_path / "v2", {"P.ini": PRESET.encode(),
                               "Shaders/A.fx": b"A v2",
                               "Shaders/B.fx": b"B v2",
                               "Shaders/C.fx": b"C new"})
    rp.install_preset_pack(v1, "P", t, reg)
    before_tree = _tree(game)
    before_reg = repr(reg)
    real_replace = os.replace
    failed = []

    def flaky(a, b):
        if str(b).endswith("B.fx") and str(a).endswith(".cdumm-tmp") \
                and not failed:
            failed.append(b)
            raise OSError("disk full / locked")
        return real_replace(a, b)
    monkeypatch.setattr(rp.os, "replace", flaky)
    with pytest.raises(OSError):
        rp.install_preset_pack(v2, "P", t, reg)
    monkeypatch.setattr(rp.os, "replace", real_replace)

    assert failed
    assert _tree(game) == before_tree  # no .cdumm-tmp/.cdumm-bak, no C.fx
    assert (t.shaders_dir / "A.fx").read_bytes() == b"A v1"
    assert (t.shaders_dir / "B.fx").read_bytes() == b"B v1"
    assert repr(reg) == before_reg

    res = rp.remove_preset_pack("P", reg)
    assert res.kept_modified == []
    assert _tree(game) == {"bin64/dxgi.dll"}


# ---- 6. Variant presets of one name -----------------------------------------

def test_variant_presets_with_one_name_are_both_installed(tmp_path) -> None:
    game = _game(tmp_path)
    src = _mk(tmp_path / "VR", {
        "Performance/Visual Redux.ini": PRESET.encode(),
        "Quality/Visual Redux.ini": PRESET.replace("0.5", "0.7").encode(),
        "Copy/Visual Redux.ini": PRESET.encode(),  # same bytes: one preset
        "reshade-shaders/Shaders/Bloom.fx": b"b"})
    reg = rp.new_registry()
    res = rp.install_preset_pack(src, "VR", _targets(game), reg)
    names = sorted(p.name for p in res.presets)
    assert len(names) == 2
    assert "Visual Redux (Quality).ini" in names
    assert (names[0].startswith("Visual Redux (")
            and names[1].startswith("Visual Redux ("))
    rp.remove_preset_pack("VR", reg)
    assert _tree(game) == {"bin64/dxgi.dll"}


# ---- 7. Skipped files are reported -------------------------------------------

def test_loose_files_are_reported_as_skipped(tmp_path) -> None:
    game = _game(tmp_path)
    src = _mk(tmp_path / "P", {"P.ini": PRESET.encode(),
                               "MyLUT.png": b"png", "Bloom.fx": b"b",
                               "readme.txt": b"r"})
    res = rp.install_preset_pack(src, "P", _targets(game), rp.new_registry())
    assert {"MyLUT.png", "readme.txt"} <= set(res.skipped)


# ---- 8. A preset picked from ReShade's own folder ---------------------------

def test_preset_already_in_reshade_folder_is_refused(tmp_path) -> None:
    game = _game(tmp_path)
    own = game / "bin64" / "Mine.ini"
    own.write_text(PRESET, encoding="utf-8")
    reg = rp.new_registry()
    with pytest.raises(rp.PresetPackError) as ei:
        rp.install_preset_pack(own, "Mine", _targets(game), reg)
    assert ei.value.code == "already_there"
    assert rp.installed_packs(reg) == {}
    assert own.is_file()


# ---- 9. Which search path folder is used -------------------------------------

def test_absent_search_path_outside_the_game_is_never_created(
        tmp_path) -> None:
    other = tmp_path / "elsewhere" / "Shaders"
    game = _game(tmp_path, "[GENERAL]\nEffectSearchPaths="
                 + r".\reshade-shaders\Shaders," + f"{other}\\**\n")
    t = _targets(game)
    assert t.shaders_dir == game / "bin64" / "reshade-shaders" / "Shaders"
    rp.install_preset_pack(_mk(tmp_path / "P", {
        "P.ini": PRESET.encode(), "Shaders/Bloom.fx": b"b"}),
        "P", t, rp.new_registry())
    assert not (tmp_path / "elsewhere").exists()

    # Only absent entries outside the game: the default folder is used.
    game2 = _game(tmp_path / "g2", "[GENERAL]\nEffectSearchPaths="
                  + f"{other}\\**\n")
    assert _targets(game2).shaders_dir == (
        game2 / "bin64" / "reshade-shaders" / "Shaders")

    # An existing folder outside the game is used: ReShade looks there.
    other.mkdir(parents=True)
    assert _targets(game2).shaders_dir == other


def test_relative_search_paths_resolve_against_the_base_path(
        tmp_path) -> None:
    """ReShade reads ReShade.ini from its base path and resolves relative
    search paths against it (resolve_path, g_reshade_base_path)."""
    game = _game(tmp_path, "[INSTALL]\nBasePath=..\\rs\n")
    base = game / "rs"
    base.mkdir()
    (base / "ReShade.ini").write_text(
        "[GENERAL]\nEffectSearchPaths=.\\fx\\**\n"
        "TextureSearchPaths=.\\tex\\**\n", encoding="utf-8")
    t = _targets(game, base=base)
    assert t.presets_dir == base
    assert t.shaders_dir == base / "fx"
    assert t.textures_dir == base / "tex"


def test_environment_variables_in_search_paths_are_expanded(
        tmp_path, monkeypatch) -> None:
    """ReShade's resolve_path expands environment variables too."""
    target = tmp_path / "envshaders"
    target.mkdir()
    monkeypatch.setenv("CDUMM_TEST_RS", str(target))
    game = _game(tmp_path, "[GENERAL]\nEffectSearchPaths=%CDUMM_TEST_RS%\n"
                 if os.name == "nt" else
                 "[GENERAL]\nEffectSearchPaths=$CDUMM_TEST_RS\n")
    assert _targets(game).shaders_dir == target


# ---- 10. ReShade page --------------------------------------------------------

def test_page_reports_translated_errors_skips_and_keeps_packs_listed(
        qtbot, tmp_path, monkeypatch) -> None:
    from qfluentwidgets import BodyLabel

    from cdumm.gui.pages import reshade_page as page_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    game = _game(tmp_path)
    bin64 = game / "bin64"
    db = SimpleNamespace(connection=sqlite3.connect(":memory:"))
    db.connection.execute(
        "CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
    shown: list[tuple[str, str]] = []
    page = page_mod.ReshadePage()
    qtbot.addWidget(page)
    page._db = db
    page._game_dir = game
    for kind in ("success", "error", "warning"):
        monkeypatch.setattr(page, f"_show_infobar_{kind}",
                            lambda t, b, k=kind: shown.append((k, b)))

    # A pack with no preset: a translated message, not str(ValueError).
    z = tmp_path / "NoPreset.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Shaders/Bloom.fx", "//")
    assert page.install_pack(z) is False
    assert shown[-1] == ("error", page_mod.tr(
        "reshade.pack_err_no_preset", name="NoPreset.zip"))
    assert shown[-1][1].startswith("NoPreset.zip holds no ReShade preset")

    # A pack with a loose texture: installed, and the skip is reported.
    z2 = tmp_path / "Look.zip"
    with zipfile.ZipFile(z2, "w") as zf:
        zf.writestr("Look.ini", PRESET)
        zf.writestr("Shaders/Bloom.fx", "//")
        zf.writestr("MyLUT.png", "PNG")
    assert page.install_pack(z2) is True
    assert shown[-1][0] == "warning"
    assert "MyLUT.png" in shown[-1][1]

    # ReShade removed: the pack is still listed and removable.
    (bin64 / "dxgi.dll").unlink()
    page.refresh()
    texts = [w.text() for w in page.findChildren(BodyLabel)]
    assert "Look" in texts
    monkeypatch.setattr(page_mod, "_run_modal", lambda _box: True)
    page._on_remove_pack_clicked("Look")
    assert not (bin64 / "Look.ini").exists()
    assert rp.installed_packs(rp.load_registry(db)) == {}
