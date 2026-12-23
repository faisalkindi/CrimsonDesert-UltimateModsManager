"""ReShade preset packs: game mods with an optional preset stay with the
importer, packs update across releases, and files already in ReShade's
folders never block a pack for good.

Every test works in tmp_path, never a real game dir.
"""
from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import cdumm.gui.fluent_window as fw
from cdumm.engine import reshade_pack as rp

PRESET = "Techniques=Bloom@Bloom.fx\n[Bloom.fx]\nThreshold=0.5\n"
SEARCHED = ("[GENERAL]\n"
            "EffectSearchPaths=.\\reshade-shaders\\Shaders\\**\n"
            "TextureSearchPaths=.\\reshade-shaders\\Textures\\**\n")


def _game(tmp_path: Path, ini: str | None = SEARCHED) -> Path:
    game = tmp_path / "game"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "dxgi.dll").write_bytes(b"MZ fake reshade")
    if ini is not None:
        (bin64 / "ReShade.ini").write_text(ini, encoding="utf-8")
    return game


def _db() -> SimpleNamespace:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
    return SimpleNamespace(connection=con)


def _folder(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="")
    return root


def _zip(path: Path, files: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in files.items():
            zf.writestr(rel, text)
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


# ---- Routing ---------------------------------------------------------------

@pytest.mark.parametrize("files", [
    {"ui/texture/a.dds": "DDS ", "character/texture/b.dds": "DDS "},
    {"character/textures/b.dds": "DDS "},
    {"gamedata/weather.xml": "<a/>"},
    {"sound/x.wem": "1"},
    {"character/m.pac": "1"},
    {"Main mod.zip": "PK"},
    {"install.py": "x"},
    {"Shaders/Main mod.7z": "7z"},
], ids=["dds", "dds-in-game-textures", "xml", "wem", "pac", "nested-zip",
        "script", "nested-7z"])
def test_game_mod_with_an_optional_preset_goes_to_the_importer(
        tmp_path, files) -> None:
    files = {**files, "Optional ReShade/Cine.ini": PRESET}
    folder = _folder(tmp_path / "HD Mod", files)
    assert fw._is_reshade_preset_pack(folder) is False
    assert fw._is_reshade_preset_pack(
        _zip(tmp_path / "HD Mod.zip", files)) is False


def test_a_pack_with_readmes_screenshots_and_dds_textures_is_still_a_pack(
        tmp_path) -> None:
    files = {"VR/VR.ini": PRESET, "VR/ReShade.ini": "[GENERAL]\n",
             "VR/readme.txt": "r", "VR/LICENSE": "l", "VR/shot.PNG": "p",
             "VR/Bloom.fx": "//", "VR/desktop.ini": "x",
             "VR/modinfo.json": "{}",
             "VR/reshade-shaders/Shaders/qUINT/a.fxh": "//",
             "VR/reshade-shaders/Shaders/notes.cfg": "x",
             "VR/reshade-shaders/Textures/lut.dds": "DDS "}
    assert fw._is_reshade_preset_pack(_folder(tmp_path / "VR", files))
    assert fw._is_reshade_preset_pack(_zip(tmp_path / "VR.zip", files))


# ---- Updates ---------------------------------------------------------------

def test_a_new_nexus_release_updates_the_installed_pack(tmp_path) -> None:
    game, db = _game(tmp_path), _db()
    v1 = _zip(tmp_path / "Visual Redux-2100-1-0-1760000000.zip",
              {"VR.ini": PRESET, "Shaders/B.fx": "//1", "Shaders/C.fx": "//c"})
    v2 = _zip(tmp_path / "Visual Redux-2100-1-1-1770000000.zip",
              {"VR.ini": PRESET + "X=1\n", "Shaders/B.fx": "//2"})
    rp.install_pack_from_path(v1, game, db)
    res = rp.install_pack_from_path(v2, game, db)

    shaders = game / "bin64" / "reshade-shaders" / "Shaders"
    assert res.name == "Visual Redux"
    assert (shaders / "B.fx").read_text() == "//2"
    assert not (shaders / "C.fx").exists()
    reg = rp.load_registry(db)
    assert {Path(p).name for p in rp.installed_packs(reg)["Visual Redux"]} == {
        "VR.ini", "B.fx"}
    assert len(reg["files"]) == 2


def test_a_preset_the_user_tuned_is_kept_and_never_blocks_the_pack(
        tmp_path) -> None:
    game, db = _game(tmp_path), _db()
    bin64 = game / "bin64"
    v1 = _folder(tmp_path / "1" / "VR", {"VR.ini": PRESET,
                                         "Shaders/B.fx": "//1"})
    v2 = _folder(tmp_path / "2" / "VR", {"VR.ini": PRESET + "X=2\n",
                                         "Shaders/B.fx": "//2"})
    v3 = _folder(tmp_path / "3" / "VR", {"VR.ini": PRESET + "X=3\n",
                                         "Shaders/B.fx": "//3"})
    rp.install_pack_from_path(v1, game, db)
    (bin64 / "VR.ini").write_text(PRESET + "Mine=1\n", encoding="utf-8")

    res = rp.install_pack_from_path(v2, game, db, on_same_name="replace")
    assert res.renamed == [(bin64 / "VR.ini", bin64 / "VR (2).ini")]
    assert "Mine=1" in (bin64 / "VR.ini").read_text()
    assert "X=2" in (bin64 / "VR (2).ini").read_text()

    # The next version replaces CDUMM's own copy, not the user's.
    rp.install_pack_from_path(v3, game, db, on_same_name="replace")
    assert "Mine=1" in (bin64 / "VR.ini").read_text()
    assert "X=3" in (bin64 / "VR (2).ini").read_text()
    assert not (bin64 / "VR (3).ini").exists()

    reg = rp.load_registry(db)
    rp.remove_preset_pack("VR", reg)
    rp.save_registry(db, reg)
    assert set(_tree(bin64)) == {"dxgi.dll", "ReShade.ini", "VR.ini"}
    assert rp.install_pack_from_path(v1, game, db).presets == [
        bin64 / "VR (2).ini"]


def test_a_renamed_preset_never_takes_the_name_of_another_in_the_pack(
        tmp_path) -> None:
    game, db = _game(tmp_path), _db()
    bin64 = game / "bin64"
    (bin64 / "VR.ini").write_text("mine", encoding="utf-8")
    pack = _folder(tmp_path / "P", {"VR.ini": PRESET + "A=1\n",
                                    "VR (2).ini": PRESET + "B=1\n"})
    rp.install_pack_from_path(pack, game, db)
    assert (bin64 / "VR.ini").read_text() == "mine"
    assert "B=1" in (bin64 / "VR (2).ini").read_text()
    assert "A=1" in (bin64 / "VR (3).ini").read_text()


# ---- Shaders that exist in another version ----------------------------------

def test_existing_shaders_can_be_kept_and_the_rest_installed(
        tmp_path) -> None:
    game, db = _game(tmp_path), _db()
    shaders = game / "bin64" / "reshade-shaders" / "Shaders"
    _folder(shaders, {"ReShade.fxh": "// 6.4"})
    pack = _folder(tmp_path / "P", {"P.ini": PRESET,
                                    "Shaders/ReShade.fxh": "// 6.3",
                                    "Shaders/Bloom.fx": "//"})
    before = _tree(game)
    with pytest.raises(rp.PresetPackConflict) as ei:
        rp.install_pack_from_path(pack, game, db)
    assert ei.value.can_keep and ei.value.packs == []
    assert _tree(game) == before

    res = rp.install_pack_from_path(pack, game, db, keep_existing=True)
    assert res.kept_existing == [shaders / "ReShade.fxh"]
    assert (shaders / "ReShade.fxh").read_text() == "// 6.4"
    assert (shaders / "Bloom.fx").is_file()

    reg = rp.load_registry(db)
    rp.remove_preset_pack("P", reg)
    assert _tree(game) == before


def test_a_kept_shader_of_another_pack_stays_until_both_are_removed(
        tmp_path) -> None:
    game, db = _game(tmp_path), _db()
    shared = game / "bin64" / "reshade-shaders" / "Shaders" / "Common.fxh"
    for name in ("A", "B"):
        _folder(tmp_path / name, {f"{name}.ini": PRESET,
                                  "Shaders/Common.fxh": f"// {name}"})
    rp.install_pack_from_path(tmp_path / "A", game, db)
    with pytest.raises(rp.PresetPackConflict) as ei:
        rp.install_pack_from_path(tmp_path / "B", game, db)
    assert ei.value.packs == ["A"]
    rp.install_pack_from_path(tmp_path / "B", game, db, keep_existing=True)

    reg = rp.load_registry(db)
    rp.remove_preset_pack("A", reg)
    assert shared.read_text() == "// A"
    rp.remove_preset_pack("B", reg)
    assert not shared.exists()


# ---- Search paths ------------------------------------------------------------

@pytest.mark.parametrize("exists", [True, False])
def test_a_listed_shader_folder_beats_the_game_exe_folder(
        tmp_path, exists) -> None:
    game = _game(tmp_path, "[GENERAL]\nEffectSearchPaths="
                 ".\\,.\\reshade-shaders\\Shaders\n")
    bin64 = game / "bin64"
    shaders = bin64 / "reshade-shaders" / "Shaders"
    if exists:
        shaders.mkdir(parents=True)
    t = rp.read_search_targets(bin64, bin64 / "ReShade.ini")
    assert t.shaders_dir == shaders


def test_folders_reshade_does_not_search_are_reported(tmp_path) -> None:
    game = _game(tmp_path, "[GENERAL]\nEffectSearchPaths=.\\\n"
                 "TextureSearchPaths=.\\\n")
    bin64 = game / "bin64"
    pack = _folder(tmp_path / "P", {"P.ini": PRESET, "Shaders/Top.fx": "//",
                                    "Shaders/qUINT/Bloom.fx": "//",
                                    "Shaders/inc/common.fxh": "//",
                                    "Textures/l.png": "x"})
    res = rp.install_pack_from_path(pack, game, _db())
    assert res.unsearched_dirs == [bin64 / "qUINT"]
    assert res.presets == [bin64 / "P.ini"]

    searched = _game(tmp_path / "ok")
    assert rp.install_pack_from_path(
        pack, searched, _db()).unsearched_dirs == []


# ---- The registry can't be saved ---------------------------------------------

@pytest.mark.parametrize("update", [False, True])
def test_files_are_taken_back_when_the_registry_cannot_be_saved(
        tmp_path, monkeypatch, update) -> None:
    game, db = _game(tmp_path), _db()
    v1 = _folder(tmp_path / "1" / "P", {"P.ini": PRESET,
                                        "Shaders/A.fx": "//1",
                                        "Shaders/Gone.fx": "//g"})
    v2 = _folder(tmp_path / "2" / "P", {"P.ini": PRESET + "X=2\n",
                                        "Shaders/A.fx": "//2"})
    if update:
        rp.install_pack_from_path(v1, game, db)
    before, reg_before = _tree(game), rp.load_registry(db)

    def _locked(_db, _reg):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(rp, "save_registry", _locked)
        with pytest.raises(sqlite3.OperationalError):
            rp.install_pack_from_path(v2, game, db, on_same_name="replace")
    assert _tree(game) == before
    assert rp.load_registry(db) == reg_before

    # A retry owns its files, so Remove takes them all back.
    rp.install_pack_from_path(v2, game, db, on_same_name="replace")
    reg = rp.load_registry(db)
    rp.remove_preset_pack("P", reg)
    assert set(_tree(game)) == {"bin64/dxgi.dll", "bin64/ReShade.ini"}


# ---- The page ------------------------------------------------------------------

@pytest.fixture
def page(qtbot, tmp_path, monkeypatch):
    from cdumm.gui.pages import reshade_page as page_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    p = page_mod.ReshadePage()
    qtbot.addWidget(p)
    p._db = _db()
    p.shown = []
    for kind in ("success", "error", "warning"):
        monkeypatch.setattr(p, f"_show_infobar_{kind}",
                            lambda t, b, k=kind: p.shown.append((k, b)))
    return p


def test_page_asks_before_keeping_existing_shaders(
        page, tmp_path, monkeypatch) -> None:
    from cdumm.gui.pages import reshade_page as page_mod
    game = _game(tmp_path)
    page._game_dir = game
    _folder(game / "bin64" / "reshade-shaders" / "Shaders",
            {"ReShade.fxh": "// 6.4"})
    pack = _folder(tmp_path / "P", {"P.ini": PRESET,
                                    "Shaders/ReShade.fxh": "// 6.3"})
    asked: list[str] = []

    def _answer(yes):
        return lambda box: asked.append(box.contentLabel.text()) or yes

    monkeypatch.setattr(page_mod, "_run_modal", _answer(False))
    assert page.install_pack(pack) is False
    assert "ReShade.fxh" in asked[0]
    assert not (game / "bin64" / "P.ini").exists()

    monkeypatch.setattr(page_mod, "_run_modal", _answer(True))
    assert page.install_pack(pack) is True
    assert (game / "bin64" / "P.ini").is_file()
    assert page.shown[-1][0] == "warning"
    assert "were kept" in page.shown[-1][1]


def test_page_names_the_new_file_of_a_renamed_preset(page, tmp_path) -> None:
    game = _game(tmp_path)
    page._game_dir = game
    (game / "bin64" / "P.ini").write_text("mine", encoding="utf-8")
    assert page.install_pack(_folder(tmp_path / "P", {"P.ini": PRESET}))
    assert "P.ini -> P (2).ini" in page.shown[-1][1]


def test_page_does_not_suggest_reshade_on_the_native_macos_game(
        page, tmp_path) -> None:
    packages = tmp_path / "Crimson Desert" / "packages"
    packages.mkdir(parents=True)
    exe = (tmp_path / "Crimson Desert" / "CrimsonDesert_Steam.app"
           / "Contents" / "MacOS" / "CrimsonDesert_Steam")
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe")
    page._game_dir = packages
    assert page.install_pack(_folder(tmp_path / "P", {"P.ini": PRESET})) is False
    assert page.shown[-1][0] == "error"
    assert "macOS" in page.shown[-1][1]
    assert "Install ReShade" not in page.shown[-1][1]
