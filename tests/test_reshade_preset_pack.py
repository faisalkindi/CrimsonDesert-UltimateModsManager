"""ReShade preset packs: preset .ini + Shaders/ + Textures/ installed as one
mod, tracked so removal deletes exactly what CDUMM put down.

Engine-level; no Qt. Every test works in tmp_path, never a real game dir.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from cdumm.engine import reshade_pack as rp

PRESET = "Techniques=Bloom@Bloom.fx,LUT@LUT.fx\n[Bloom.fx]\nThreshold=0.5\n"


def _game(tmp_path: Path, ini_text: str | None = None) -> Path:
    """A fake game folder with ReShade installed in bin64."""
    game = tmp_path / "game"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "dxgi.dll").write_bytes(b"MZ fake reshade")
    if ini_text is not None:
        (bin64 / "ReShade.ini").write_text(ini_text, encoding="utf-8")
    return game


def _pack(root: Path, name: str = "Visual Redux", *,
          bloom: bytes = b"// bloom v1\n",
          extra_shader: tuple[str, bytes] | None = None) -> Path:
    """A pack laid out like Visual Redux: preset + reshade-shaders/."""
    pack = root / name
    (pack / "reshade-shaders" / "Shaders" / "qUINT").mkdir(parents=True)
    (pack / "reshade-shaders" / "Textures").mkdir(parents=True)
    (pack / f"{name}.ini").write_text(PRESET, encoding="utf-8")
    (pack / "readme.txt").write_text("install me", encoding="utf-8")
    shaders = pack / "reshade-shaders" / "Shaders"
    (shaders / "Bloom.fx").write_bytes(bloom)
    (shaders / "ReShade.fxh").write_bytes(b"// common header\n")
    (shaders / "qUINT" / "qUINT_common.fxh").write_bytes(b"// quint\n")
    if extra_shader:
        (shaders / extra_shader[0]).write_bytes(extra_shader[1])
    (pack / "reshade-shaders" / "Textures" / "lut.png").write_bytes(b"PNG lut")
    return pack


def _targets(game: Path) -> rp.SearchTargets:
    bin64 = game / "bin64"
    ini = bin64 / "ReShade.ini"
    return rp.read_search_targets(bin64, ini if ini.is_file() else None)


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix()
            for p in root.rglob("*") if p.is_file()}


# ---- Install -------------------------------------------------------------

def test_pack_installs_presets_shaders_and_textures(tmp_path: Path) -> None:
    game = _game(tmp_path)
    pack = _pack(tmp_path / "dl")
    reg = rp.new_registry()

    result = rp.install_preset_pack(pack, "Visual Redux", _targets(game), reg)

    bin64 = game / "bin64"
    assert (bin64 / "Visual Redux.ini").read_text() == PRESET
    sh = bin64 / "reshade-shaders" / "Shaders"
    assert (sh / "Bloom.fx").read_bytes() == b"// bloom v1\n"
    assert (sh / "ReShade.fxh").is_file()
    assert (sh / "qUINT" / "qUINT_common.fxh").is_file()
    assert (bin64 / "reshade-shaders" / "Textures" / "lut.png").is_file()
    # The readme is not installed anywhere.
    assert "readme.txt" in result.skipped
    assert not any(p.name == "readme.txt" for p in bin64.rglob("*"))
    assert result.presets == [bin64 / "Visual Redux.ini"]
    assert len(result.written) == 5
    assert rp.installed_packs(reg).keys() == {"Visual Redux"}
    # The new preset is one the ReShade page lists.
    from cdumm.engine.reshade_detect import detect_reshade_install
    assert (bin64 / "Visual Redux.ini") in detect_reshade_install(game).presets


def test_pack_from_zip_archive(tmp_path: Path) -> None:
    game = _game(tmp_path)
    pack = _pack(tmp_path / "dl")
    zpath = tmp_path / "Visual Redux-123-1-0.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for f in pack.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(pack.parent).as_posix())

    assert rp.looks_like_preset_pack(zpath)
    reg = rp.new_registry()
    with rp.open_pack(zpath) as root:
        rp.install_preset_pack(root, rp.pack_name_for(zpath),
                               _targets(game), reg)
    assert (game / "bin64" / "reshade-shaders" / "Shaders" / "Bloom.fx").is_file()
    assert list(rp.installed_packs(reg)) == ["Visual Redux-123-1-0"]


# ---- Removal -------------------------------------------------------------

def test_remove_deletes_exactly_what_was_installed(tmp_path: Path) -> None:
    ini = "[GENERAL]\nPresetPath=.\\Old.ini\n"
    game = _game(tmp_path, ini)
    bin64 = game / "bin64"
    # ReShade's own shader pack is already there, with one file identical
    # to the pack's ReShade.fxh. Neither may be deleted on removal.
    shipped = bin64 / "reshade-shaders" / "Shaders"
    shipped.mkdir(parents=True)
    (shipped / "ReShade.fxh").write_bytes(b"// common header\n")
    (shipped / "Vignette.fx").write_bytes(b"// reshade's own\n")
    (bin64 / "Old.ini").write_text(PRESET, encoding="utf-8")
    before = _tree(bin64)

    pack = _pack(tmp_path / "dl")
    reg = rp.new_registry()
    res = rp.install_preset_pack(pack, "Visual Redux", _targets(game), reg)
    assert shipped / "ReShade.fxh" in res.already_present
    assert shipped / "ReShade.fxh" not in res.written

    out = rp.remove_preset_pack("Visual Redux", reg)

    assert _tree(bin64) == before
    assert (shipped / "ReShade.fxh").read_bytes() == b"// common header\n"
    assert shipped / "ReShade.fxh" in out.kept_not_ours
    # Folders CDUMM made are gone again; the ones that were there stay.
    assert not (shipped / "qUINT").exists()
    assert not (bin64 / "reshade-shaders" / "Textures").exists()
    assert shipped.is_dir()
    assert rp.installed_packs(reg) == {}
    assert reg["files"] == {} and reg["dirs"] == {}


def test_remove_keeps_a_file_the_user_changed(tmp_path: Path) -> None:
    game = _game(tmp_path)
    reg = rp.new_registry()
    rp.install_preset_pack(_pack(tmp_path / "dl"), "VR", _targets(game), reg)
    preset = game / "bin64" / "Visual Redux.ini"
    preset.write_text(PRESET + "[LUT.fx]\nIntensity=0.8\n", encoding="utf-8")

    out = rp.remove_preset_pack("VR", reg)

    assert preset.is_file()
    assert preset in out.kept_modified
    assert not (game / "bin64" / "reshade-shaders" / "Shaders" / "Bloom.fx").exists()


def test_shared_shader_stays_until_last_pack_is_removed(tmp_path: Path) -> None:
    game = _game(tmp_path)
    targets = _targets(game)
    reg = rp.new_registry()
    rp.install_preset_pack(_pack(tmp_path / "a", "Pack A"), "Pack A",
                           targets, reg)
    res_b = rp.install_preset_pack(
        _pack(tmp_path / "b", "Pack B", extra_shader=("Only B.fx", b"b")),
        "Pack B", targets, reg)
    bloom = game / "bin64" / "reshade-shaders" / "Shaders" / "Bloom.fx"
    assert bloom in res_b.already_present

    out_a = rp.remove_preset_pack("Pack A", reg)
    assert bloom.is_file()
    assert bloom in out_a.kept_shared
    assert not (game / "bin64" / "Pack A.ini").exists()
    assert (game / "bin64" / "Pack B.ini").is_file()

    out_b = rp.remove_preset_pack("Pack B", reg)
    assert bloom in out_b.deleted
    assert not bloom.exists()
    assert not (game / "bin64" / "reshade-shaders").exists()
    assert reg["files"] == {}


# ---- Collisions ----------------------------------------------------------

def test_existing_different_file_refuses_the_whole_install(tmp_path: Path) -> None:
    game = _game(tmp_path)
    sh = game / "bin64" / "reshade-shaders" / "Shaders"
    sh.mkdir(parents=True)
    (sh / "Bloom.fx").write_bytes(b"// someone else's bloom\n")
    before = _tree(game)
    reg = rp.new_registry()

    with pytest.raises(rp.PresetPackConflict) as ei:
        rp.install_preset_pack(_pack(tmp_path / "dl"), "VR",
                               _targets(game), reg)

    assert ei.value.conflicts == [sh / "Bloom.fx"]
    assert _tree(game) == before
    assert (sh / "Bloom.fx").read_bytes() == b"// someone else's bloom\n"
    assert rp.installed_packs(reg) == {}


def test_second_pack_with_a_different_shared_shader_is_refused(
        tmp_path: Path) -> None:
    game = _game(tmp_path)
    targets = _targets(game)
    reg = rp.new_registry()
    rp.install_preset_pack(_pack(tmp_path / "a", "Pack A"), "Pack A",
                           targets, reg)
    with pytest.raises(rp.PresetPackConflict):
        rp.install_preset_pack(
            _pack(tmp_path / "b", "Pack B", bloom=b"// bloom v2\n"),
            "Pack B", targets, reg)
    assert not (game / "bin64" / "Pack B.ini").exists()
    assert list(rp.installed_packs(reg)) == ["Pack A"]


def test_reinstalling_a_pack_updates_its_own_files(tmp_path: Path) -> None:
    game = _game(tmp_path)
    targets = _targets(game)
    reg = rp.new_registry()
    rp.install_preset_pack(_pack(tmp_path / "v1", "VR",
                                 extra_shader=("Gone.fx", b"old")),
                           "VR", targets, reg)
    rp.install_preset_pack(_pack(tmp_path / "v2", "VR",
                                 bloom=b"// bloom v2\n"),
                           "VR", targets, reg)
    sh = game / "bin64" / "reshade-shaders" / "Shaders"
    assert (sh / "Bloom.fx").read_bytes() == b"// bloom v2\n"
    assert not (sh / "Gone.fx").exists()
    rp.remove_preset_pack("VR", reg)
    assert not (game / "bin64" / "reshade-shaders").exists()


# ---- Search paths ----------------------------------------------------------

def test_custom_effect_and_texture_search_paths(tmp_path: Path) -> None:
    custom = tmp_path / "MyShaders"
    (custom / "Shaders").mkdir(parents=True)  # an existing folder is used
    ini = ("[GENERAL]\n"
           f"EffectSearchPaths=.\\fx\\top,\"{custom}\\Shaders\\**\"\n"
           "TextureSearchPaths=.\\tex\\**\n"
           "PresetPath=.\\Visual Redux.ini\n")
    game = _game(tmp_path, ini)
    bin64 = game / "bin64"
    targets = _targets(game)
    # The existing recursive entry wins, so the qUINT/ subfolder is found.
    assert targets.shaders_dir == custom / "Shaders"
    assert targets.textures_dir == bin64 / "tex"
    assert targets.presets_dir == bin64

    reg = rp.new_registry()
    rp.install_preset_pack(_pack(tmp_path / "dl"), "VR", targets, reg)
    assert (custom / "Shaders" / "qUINT" / "qUINT_common.fxh").is_file()
    assert (bin64 / "tex" / "lut.png").is_file()
    assert not (bin64 / "reshade-shaders").exists()


def test_default_search_paths_without_ini_keys(tmp_path: Path) -> None:
    game = _game(tmp_path, "[GENERAL]\nPresetPath=\n")
    t = _targets(game)
    assert t.shaders_dir == game / "bin64" / "reshade-shaders" / "Shaders"
    assert t.textures_dir == game / "bin64" / "reshade-shaders" / "Textures"


# ---- Single dropped preset .ini -------------------------------------------

def test_dropped_single_preset_ini(tmp_path: Path) -> None:
    game = _game(tmp_path)
    ini = tmp_path / "dl" / "Cinematic.ini"
    ini.parent.mkdir()
    ini.write_text(PRESET, encoding="utf-8")
    not_preset = tmp_path / "dl" / "SomePlugin.ini"
    not_preset.write_text("[Settings]\nSpeed=2\n", encoding="utf-8")
    reshade_cfg = tmp_path / "dl" / "ReShade.ini"
    reshade_cfg.write_text(PRESET, encoding="utf-8")

    assert rp.looks_like_preset_pack(ini)
    assert not rp.looks_like_preset_pack(not_preset)
    assert not rp.looks_like_preset_pack(reshade_cfg)

    db = _FakeDb()
    res = rp.install_pack_from_path(ini, game, db)
    assert res.presets == [game / "bin64" / "Cinematic.ini"]
    assert list(rp.installed_packs(rp.load_registry(db))) == ["Cinematic"]

    reg = rp.load_registry(db)
    rp.remove_preset_pack("Cinematic", reg)
    assert not (game / "bin64" / "Cinematic.ini").exists()
    assert ini.is_file()


def test_install_refused_without_reshade(tmp_path: Path) -> None:
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    ini = tmp_path / "Cinematic.ini"
    ini.write_text(PRESET, encoding="utf-8")
    with pytest.raises(rp.ReshadeNotInstalled):
        rp.install_pack_from_path(ini, game, _FakeDb())
    assert not (game / "bin64" / "Cinematic.ini").exists()


def test_mods_with_loaders_or_game_files_are_not_packs(tmp_path: Path) -> None:
    pack = _pack(tmp_path / "dl")
    assert rp.looks_like_preset_pack(pack)
    (pack / "Plugin.asi").write_bytes(b"MZ")
    assert not rp.looks_like_preset_pack(pack)
    (pack / "Plugin.asi").unlink()
    (pack / "0.paz").write_bytes(b"x")
    assert not rp.looks_like_preset_pack(pack)
    # A shader folder without any preset is not a preset pack either.
    bare = tmp_path / "bare" / "Shaders"
    bare.mkdir(parents=True)
    (bare / "x.fx").write_bytes(b"x")
    assert not rp.looks_like_preset_pack(bare.parent)


class _FakeDb:
    """Just enough of Database for storage.config.Config."""

    def __init__(self) -> None:
        import sqlite3
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute(
            "CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
