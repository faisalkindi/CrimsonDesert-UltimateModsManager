"""ReShade preset packs: which installed pack a drop updates.

Many packs ship a ``ReShadePreset.ini`` under a generic title, so neither
says two downloads are the same pack; the Nexus mod id does, and without
one the user is asked. Every test works in tmp_path, never a real game dir.
"""
from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import reshade_pack as rp

PRESET = "Techniques=Bloom@Bloom.fx\n[Bloom.fx]\nThreshold=0.5\n"
A = {"ReShadePreset.ini": PRESET + "A=1\n", "Shaders/AuthorA.fx": "//A"}
B = {"ReShadePreset.ini": PRESET + "B=1\n", "Shaders/AuthorB.fx": "//B"}


@pytest.fixture
def game(tmp_path) -> Path:
    bin64 = tmp_path / "game" / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "dxgi.dll").write_bytes(b"MZ fake reshade")
    return tmp_path / "game"


@pytest.fixture
def db() -> SimpleNamespace:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
    return SimpleNamespace(connection=con)


def _zip(path: Path, files: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in files.items():
            zf.writestr(rel, text)
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def _shaders(game: Path) -> set[str]:
    return {p.name for p in game.rglob("*.fx")}


def _packs(db) -> set[str]:
    return set(rp.installed_packs(rp.load_registry(db)))


# ---- Two Nexus ids -----------------------------------------------------------

@pytest.mark.parametrize("tuned", [False, True])
@pytest.mark.parametrize(("first", "second", "title"), [
    ("ReShade Preset-111-1-0-1760000000.zip",
     "ReShade Preset-222-1-0-1770000000.zip", "ReShade Preset"),
    ("Preset 3941 1 2026-10-31T18-11Z vEjq5ZqS9.zip",
     "Preset 4100 1.2 2026-11-09T02-45Z 5M3ctPNGm.zip", "Preset"),
], ids=["dashes", "spaces"])
def test_packs_of_two_nexus_mods_never_replace_each_other(
        tmp_path, game, db, first, second, title, tuned) -> None:
    bin64 = game / "bin64"
    rp.install_pack_from_path(_zip(tmp_path / first, A), game, db)
    if tuned:
        (bin64 / "ReShadePreset.ini").write_text(PRESET + "Mine=1\n")
    before = _tree(game)

    res = rp.install_pack_from_path(_zip(tmp_path / second, B), game, db)
    assert res.name == f"{title} (2)"
    assert _packs(db) == {title, f"{title} (2)"}
    after = _tree(game)
    assert {k: after.get(k) for k in before} == before
    assert _shaders(game) == {"AuthorA.fx", "AuthorB.fx"}
    assert "B=1" in (bin64 / "ReShadePreset (2).ini").read_text()

    # Removing the second leaves the first whole.
    reg = rp.load_registry(db)
    rp.remove_preset_pack(res.name, reg)
    assert _tree(game) == before


def test_an_update_finds_its_own_pack_among_two_of_one_title(
        tmp_path, game, db) -> None:
    rp.install_pack_from_path(
        _zip(tmp_path / "Preset-111-1-0-1760000000.zip", A), game, db)
    rp.install_pack_from_path(
        _zip(tmp_path / "Preset-222-1-0-1760000001.zip", B), game, db)
    b2 = _zip(tmp_path / "Preset-222-2-0-1770000000.zip",
              {"ReShadePreset.ini": PRESET + "B=2\n", "Shaders/B2.fx": "//"})
    assert rp.install_pack_from_path(b2, game, db).name == "Preset (2)"
    assert _shaders(game) == {"AuthorA.fx", "B2.fx"}

    # Also once the first one is gone and its name is free again.
    reg = rp.load_registry(db)
    rp.remove_preset_pack("Preset", reg)
    rp.save_registry(db, reg)
    b3 = _zip(tmp_path / "Preset-222-3-0-1780000000.zip", B)
    assert rp.install_pack_from_path(b3, game, db).name == "Preset (2)"
    assert _packs(db) == {"Preset (2)"}
    assert _shaders(game) == {"AuthorB.fx"}


# ---- One Nexus id ------------------------------------------------------------

def test_one_nexus_id_updates_a_preset_named_after_its_version(
        tmp_path, game, db) -> None:
    rp.install_pack_from_path(
        _zip(tmp_path / "VR-111-1-0-1760000000.zip",
             {"VR 1.0.ini": PRESET, "Shaders/V.fx": "//1"}), game, db)
    res = rp.install_pack_from_path(
        _zip(tmp_path / "VR-111-1-1-1770000000.zip",
             {"VR 1.1.ini": PRESET + "X=1\n", "Shaders/V.fx": "//2"}),
        game, db)
    assert res.name == "VR"
    assert _packs(db) == {"VR"}
    assert {p.name for p in (game / "bin64").glob("*.ini")} == {"VR 1.1.ini"}


def test_an_optional_file_of_the_same_mod_page_is_its_own_pack(
        tmp_path, game, db) -> None:
    rp.install_pack_from_path(
        _zip(tmp_path / "VR-111-1-0-1760000000.zip",
             {"VR.ini": PRESET, "Shaders/V.fx": "//"}), game, db)
    rp.install_pack_from_path(
        _zip(tmp_path / "VR Night-111-1-0-1760000001.zip",
             {"Night.ini": PRESET, "Shaders/N.fx": "//"}), game, db)
    assert _packs(db) == {"VR", "VR Night"}
    assert _shaders(game) == {"V.fx", "N.fx"}


def test_a_version_in_the_title_of_one_nexus_mod_is_asked_about(
        tmp_path, game, db) -> None:
    v1 = _zip(tmp_path / "VR 1.0-111-1-0-1760000000.zip",
              {"VR 1.0.ini": PRESET, "Shaders/V.fx": "//1"})
    v2 = _zip(tmp_path / "VR 1.1-111-1-1-1770000000.zip",
              {"VR 1.1.ini": PRESET, "Shaders/V.fx": "//2"})
    empty = _tree(game)
    rp.install_pack_from_path(v1, game, db)
    before = _tree(game)
    with pytest.raises(rp.PresetPackExists) as ei:
        rp.install_pack_from_path(v2, game, db)
    assert ei.value.name == "VR 1.0"
    assert _tree(game) == before

    res = rp.install_pack_from_path(v2, game, db, on_same_name="replace")
    assert res.name == "VR 1.1"
    assert _packs(db) == {"VR 1.1"}
    assert {p.name for p in (game / "bin64").glob("*.ini")} == {"VR 1.1.ini"}
    reg = rp.load_registry(db)
    rp.remove_preset_pack("VR 1.1", reg)
    assert _tree(game) == empty
    assert reg == rp.new_registry()


# ---- No id on one side or both -------------------------------------------------

@pytest.mark.parametrize(("first", "second"), [
    ("Preset.zip", "Preset.zip"),
    ("Preset-111-1-0-1760000000.zip", "Preset.zip"),
    ("Preset.zip", "Preset-111-1-0-1760000000.zip"),
], ids=["neither", "first", "second"])
def test_without_both_ids_other_contents_are_never_replaced_unasked(
        tmp_path, game, db, first, second) -> None:
    a, b = _zip(tmp_path / "a" / first, A), _zip(tmp_path / "b" / second, B)
    rp.install_pack_from_path(a, game, db)
    before, reg = _tree(game), rp.load_registry(db)
    with pytest.raises(rp.PresetPackExists) as ei:
        rp.install_pack_from_path(b, game, db)
    assert ei.value.name == "Preset"
    assert _tree(game) == before
    assert rp.load_registry(db) == reg

    res = rp.install_pack_from_path(b, game, db, on_same_name="beside")
    assert res.name == "Preset (2)"
    assert _shaders(game) == {"AuthorA.fx", "AuthorB.fx"}


@pytest.mark.parametrize(("name", "nexus_id"), [
    ("Cinematic v1-2-111-1-0-1760000000", None),
    ("Cinematic v1-2-111-1-0-1760000000 (1)", None),
    ("Preset-2-15-1-1760000000", None),
    ("Preset-2-Night-111-1-0-1760000000", None),
    ("Realistic-2026-111-1-0-1760000000", None),
    ("Preset-111-1-0-1760000000", 111),
    ("Preset-111-2-1760000000", 111),
    ("Preset-111-1-10-2-1760000000", 111),
    ("Preset-111-2-07-03-1760000000", 111),
    ("Preset - 2-111-1-0-1760000000", 111),
    ("Cinematic v1.2-111-1-0-1760000000", 111),
    ("Cinematic v1-2 111 200.1 2026-10-31T18-11Z vEjq5ZqS9", 111),
])
def test_a_mod_id_is_used_only_when_the_name_is_clear(name, nexus_id) -> None:
    assert rp._pack_identity(Path(f"{name}.zip"))[1] == nexus_id


@pytest.mark.parametrize("title", ["Cinematic v1-2", "Preset-2-Night"])
def test_a_dashed_number_in_the_title_is_not_taken_for_the_mod_id(
        tmp_path, game, db, title) -> None:
    a = _zip(tmp_path / f"{title}-111-1-0-1760000000.zip", A)
    b = _zip(tmp_path / f"{title}-222-1-0-1760000009.zip", B)
    name = rp.install_pack_from_path(a, game, db).name
    before, reg = _tree(game), rp.load_registry(db)
    with pytest.raises(rp.PresetPackExists) as ei:
        rp.install_pack_from_path(b, game, db)
    assert ei.value.name == name
    assert _tree(game) == before
    assert rp.load_registry(db) == reg

    rp.install_pack_from_path(b, game, db, on_same_name="beside")
    assert _shaders(game) == {"AuthorA.fx", "AuthorB.fx"}


def test_the_same_pack_again_is_not_asked_about(tmp_path, game, db) -> None:
    nexus = _zip(tmp_path / "Preset-111-1-0-1760000000.zip", A)
    rp.install_pack_from_path(nexus, game, db)
    (game / "bin64" / "ReShadePreset.ini").unlink()
    res = rp.install_pack_from_path(
        _zip(tmp_path / "Preset.zip", A), game, db)
    assert res.name == "Preset"
    assert (game / "bin64" / "ReShadePreset.ini").is_file()
    # It is still known as that Nexus mod, so its next release updates it.
    v2 = _zip(tmp_path / "Preset-111-2-0-1770000000.zip", B)
    assert rp.install_pack_from_path(v2, game, db).name == "Preset"
    assert _packs(db) == {"Preset"}


# ---- The page ------------------------------------------------------------------

@pytest.mark.parametrize(("answer", "packs", "shaders"), [
    ("cancel", {"Preset"}, {"AuthorA.fx"}),
    ("replace", {"Preset"}, {"AuthorB.fx"}),
    ("beside", {"Preset", "Preset (2)"}, {"AuthorA.fx", "AuthorB.fx"}),
])
def test_page_asks_whether_it_is_a_new_version(
        qtbot, tmp_path, game, db, monkeypatch, answer, packs,
        shaders) -> None:
    from cdumm.gui.pages import reshade_page as page_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    page = page_mod.ReshadePage()
    qtbot.addWidget(page)
    page._db, page._game_dir = db, game
    for kind in ("success", "error", "warning"):
        monkeypatch.setattr(page, f"_show_infobar_{kind}", lambda t, b: None)
    asked: list[str] = []

    def _modal(box) -> bool:
        asked.append(box.contentLabel.text())
        button = {"cancel": box.cancelButton, "replace": box.yesButton,
                  "beside": box.besideButton}[answer]
        with qtbot.waitSignal(box.finished):  # after its fade-out
            button.click()
        return bool(box.result())

    monkeypatch.setattr(page_mod, "_run_modal", _modal)
    assert page.install_pack(_zip(tmp_path / "a" / "Preset.zip", A))
    assert asked == []
    assert page.install_pack(
        _zip(tmp_path / "b" / "Preset.zip", B)) is (answer != "cancel")
    assert len(asked) == 1
    assert _packs(db) == packs
    assert _shaders(game) == shaders
