"""A mod whose files had cards of their own becomes a mod in parts, or the
other way round: no change is made twice, and what is no longer there is
named. New game files in a part follow the rule for every other mod.

Made-up mods on the synthetic game of ``test_new_files_beside_field_json``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdumm.engine import mod_companions as mc
from cdumm.engine import mod_parts as mp
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.engine.temp_workspace import make_temp_dir
from cdumm.gui import fluent_window as fw
from cdumm.i18n import current_language, load, localize
from tests.test_import_keeps_every_part import (
    BODY,
    HEADER,
    Bench,
    _byte_patch,
    _f3,
)
from tests.test_import_updates_the_right_card import THING, _hand_over
from tests.test_new_files_beside_field_json import (  # noqa: F401
    DATA,
    NEW,
    added,
    folder,
)

OTHER = "gamedata/props/zz_other.prefab"


def _keys() -> list[int]:
    from cdumm.engine.table_lazy_206 import open_lazy
    lz, _why = open_lazy("formationinfo", BODY, HEADER)
    return [r.key for r in lz.table.records[:3]]


def _part(title: str, nth: int, new: int = 7) -> str:
    return _f3(title, new, _keys()[nth])


def _install(b: Bench, files: dict, ticked, mod_id=None, name="Made Up"):
    """Drop a mod in parts, with these ticked."""
    b.n += 1
    root = b.tmp / f"drop{b.n}" / name
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    choice = mp.write_choice(make_temp_dir(mp.CHOICE_TEMP) / mp.PARTS_FILE,
                             ticked, root=root, title=name)
    return mp.import_pack(choice, b.game.dir, b.db, SnapshotManager(b.db),
                          b.game.cdmods / "deltas", existing_mod_id=mod_id)


def _update(b: Bench, window: bool, old: int, run) -> tuple[int, str]:
    """An update on the mod's own card, or as the window does it. Returns
    the mod's card and what the player is told."""
    r = (run(None) if window
         else mp.updating_without_parts(b.db, old, lambda: run(old)))
    assert r.error is None, r.error
    said = r.info or ""
    if window:
        done = _hand_over(b, old, r.mod_id, "Made Up")
        said = "\n".join([said, *fw._hand_over_notes(done)])
        assert done.state_goes_on
        b.mm.set_enabled(r.mod_id, True)
    return r.mod_id, said


both = pytest.mark.parametrize(
    "window", [False, True], ids=["same card", "window"])

PACK = {"Main (required)/m.field.json": _part("Core", 0),
        "Extra/x.field.json": _part("Extra", 1)}


# ── new game files in a part ────────────────────────────────────────────

def test_a_new_file_of_a_part_is_added_and_named_once(
        folder, tmp_path):  # noqa: F811
    r = _install(folder, {**PACK, f"Main (required)/files/{NEW}": DATA,
                          f"Extra/files/{OTHER}": DATA}, ["Extra"])
    assert r.error is None, r.error
    assert sorted(added(folder, tmp_path)[r.mod_id]) == sorted([NEW, OTHER])
    assert len(folder.cards()) == 1
    assert r.info.count(NEW) == r.info.count(OTHER) == 1, r.info
    assert "not installed" not in r.info


def test_a_part_that_is_not_ticked_adds_nothing(
        folder, tmp_path):  # noqa: F811
    r = _install(folder, {**PACK, f"Main (required)/files/{NEW}": DATA,
                          f"Extra/files/{OTHER}": DATA}, [])
    assert added(folder, tmp_path) == {r.mod_id: [NEW]}


def test_an_update_of_the_parts_does_not_pile_up_archives(
        folder, tmp_path):  # noqa: F811
    files = {**PACK, f"Main (required)/files/{NEW}": DATA}
    r = _install(folder, files, [])
    r = _install(folder, files, ["Extra"], r.mod_id)
    assert added(folder, tmp_path) == {r.mod_id: [NEW]}
    assert "gone from this mod" not in (r.info or "")


@pytest.mark.parametrize("bad", ["props2/zz.prefab", NEW.replace("up", "?")])
def test_a_new_file_that_is_left_out_is_named_once_with_the_reason(
        folder, tmp_path, bad):  # noqa: F811
    if "?" in bad:
        files = {"Main (required)/m.json": _byte_patch("Core"),
                 "Extra/x.field.json": _part("Extra", 1)}
        bad = NEW                   # no Format 3 file beside it
    else:
        files = PACK
    r = _install(folder, {**files, f"Main (required)/files/{bad}": DATA}, [])
    assert r.error is None, r.error
    assert added(folder, tmp_path) == {}
    assert r.info.count(bad) == 1, r.info
    assert f"{bad} (" in r.info


# ── cards that become parts ─────────────────────────────────────────────

TWO = {"m.field.json": _part("Core", 0), "x.field.json": _part("Extra", 1)}


@both
@pytest.mark.parametrize("ticked", [["Extra"], []], ids=["on", "off"])
def test_the_card_of_a_part_is_switched_off(
        folder, window, ticked):  # noqa: F811
    old = folder.drop(TWO).mod_id
    _a, card = folder.enabled()
    for i in folder.enabled():
        folder.mm.set_enabled(i, True)
    mid, said = _update(folder, window, old,
                        lambda m: _install(folder, PACK, ticked, m))
    assert folder.enabled() == {mid: 1, card: 0}
    assert ("Part of this mod now" if ticked else "aren't ticked") in said
    assert "Extra" in said
    assert "no longer has the file" not in said


@both
def test_a_card_whose_file_is_gone_is_switched_off(
        folder, window):  # noqa: F811
    old = folder.drop({**TWO, "y.field.json": _part("Horse", 2)}).mod_id
    for i in folder.enabled():
        folder.mm.set_enabled(i, True)
    _a, extra, horse = folder.enabled()
    mid, said = _update(folder, window, old,
                        lambda m: _install(folder, PACK, ["Extra"], m))
    assert folder.enabled() == {mid: 1, extra: 0, horse: 0}
    assert "has no file for these cards" in said and "Horse" in said


@both
def test_a_card_nobody_can_place_stays_on(folder, window):  # noqa: F811
    old = folder.drop({**TWO, "y.field.json": _part("Horse", 2)}).mod_id
    for i in folder.enabled():
        folder.mm.set_enabled(i, True)
    _a, extra, horse = folder.enabled()
    pack = {**PACK, "Cape/c.field.json": _part("Cape", 2)}
    mid, said = _update(folder, window, old,
                        lambda m: _install(folder, pack, ["Extra"], m))
    assert folder.enabled() == {mid: 1, extra: 0, horse: 1}
    assert "could not tell whether this mod still has" in said


@both
def test_a_game_file_the_parts_lack_is_named(
        folder, tmp_path, window):  # noqa: F811
    old = folder.drop({"m.field.json": _part("Core", 0), NEW: DATA}).mod_id
    folder.mm.set_enabled(old, True)
    mid, said = _update(folder, window, old,
                        lambda m: _install(folder, PACK, [], m))
    assert added(folder, tmp_path).get(mid) is None
    assert "gone from this mod" in said and NEW in said


@both
def test_a_game_file_in_a_part_that_is_not_ticked_is_named(
        folder, window):  # noqa: F811
    old = folder.drop({"m.field.json": _part("Core", 0), NEW: DATA}).mod_id
    folder.mm.set_enabled(old, True)
    pack = {**PACK, f"Extra/files/{NEW}": DATA}
    _mid, said = _update(folder, window, old,
                         lambda m: _install(folder, pack, [], m))
    assert "aren't ticked" in said and NEW in said


@both
def test_a_card_the_user_switched_off_stays_off_without_a_word(
        folder, window):  # noqa: F811
    old = folder.drop(TWO).mod_id
    folder.mm.set_enabled(old, True)
    _a, extra = folder.enabled()
    folder.mm.set_enabled(extra, False)
    mid, said = _update(folder, window, old,
                        lambda m: _install(folder, PACK, ["Extra"], m))
    assert folder.enabled() == {mid: 1, extra: 0}
    assert "Part of this mod now" not in said


@both
@pytest.mark.parametrize("off_by", ["user", "cdumm"])
def test_the_card_of_a_part_stays_on_while_the_mod_is_off(
        folder, window, off_by):  # noqa: F811
    """What it changes would be off otherwise. A mod only CDUMM had
    switched off goes on again, and makes the change itself."""
    old = folder.drop(TWO).mod_id
    _a, extra = folder.enabled()
    folder.mm.set_enabled(extra, True)
    folder.mm.set_enabled(old, off_by == "cdumm")
    if off_by == "cdumm":
        mc._switch_off(folder.db, old)
    r = _install(folder, PACK, ["Extra"], None if window else old)
    said = r.info or ""
    if window:
        done = _hand_over(folder, old, r.mod_id, "Made Up")
        said = "\n".join(fw._hand_over_notes(done))
        assert done.switch_on == (off_by == "cdumm")
    if off_by == "cdumm":
        assert folder.enabled()[extra] == 0
        assert "Part of this mod now" in said
        return
    assert folder.enabled()[extra] == 1
    assert "This mod is off" in said and "Extra" in said
    # with the mod on, its next version makes the change instead
    folder.mm.set_enabled(r.mod_id, True)
    mid, said = _update(folder, window, r.mod_id,
                        lambda m: _install(folder, PACK, ["Extra"], m))
    assert folder.enabled() == {mid: 1, extra: 0}


# ── parts that get another version ──────────────────────────────────────

@both
@pytest.mark.parametrize("part", ["Main (required)", "Extra"])
@pytest.mark.parametrize("file", [NEW, THING], ids=["new", "known"])
def test_a_game_file_the_next_version_lacks_is_named(
        folder, window, part, file):  # noqa: F811
    old = _install(folder, {**PACK, f"{part}/files/{file}": DATA},
                   ["Extra"]).mod_id
    _mid, said = _update(folder, window, old,
                         lambda m: _install(folder, PACK, ["Extra"], m))
    assert "gone from this mod" in said and said.count(file) == 1, said


@both
def test_a_game_file_that_moved_to_an_unticked_part_is_named(
        folder, window):  # noqa: F811
    old = _install(folder, {**PACK, f"Main (required)/files/{NEW}": DATA},
                   []).mod_id
    pack = {**PACK, f"Extra/files/{NEW}": DATA}
    _mid, said = _update(folder, window, old,
                         lambda m: _install(folder, pack, [], m))
    assert "aren't ticked" in said and NEW in said


@both
@pytest.mark.parametrize("still_there", [True, False])
def test_a_file_of_a_part_the_user_unticked_is_not_missed(
        folder, window, still_there):  # noqa: F811
    pack = {**PACK, f"Extra/files/{NEW}": DATA}
    old = _install(folder, pack, ["Extra"]).mod_id
    _mid, said = _update(
        folder, window, old, lambda m: _install(
            folder, pack if still_there else PACK, [], m))
    assert NEW not in said


# ── parts that become a plain mod ───────────────────────────────────────

@both
@pytest.mark.parametrize(("files", "lost"), [
    ({"m.field.json": _part("Core", 0, 9)}, True),
    (TWO, False),
    ({"m.field.json": _part("Core", 0, 9),
      "other name.field.json": _part("Another title", 1, 9)}, False),
], ids=["gone", "there", "renamed"])
def test_ticked_parts_the_new_version_lacks_are_named(
        folder, window, files, lost):  # noqa: F811
    old = _install(folder, PACK, ["Extra"]).mod_id
    folder.mm.set_enabled(old, True)
    _mid, said = _update(folder, window, old,
                         lambda m: folder.drop(files, mod_id=m))
    assert ("parts you had ticked" in said and "Extra" in said) == lost, said


@both
def test_a_part_that_was_not_ticked_is_not_missed(
        folder, window):  # noqa: F811
    old = _install(folder, PACK, []).mod_id
    _mid, said = _update(
        folder, window, old,
        lambda m: folder.drop({"m.field.json": _part("Core", 0)}, mod_id=m))
    assert "parts you had ticked" not in said


@both
@pytest.mark.parametrize("ships", [True, False])
def test_a_parts_game_file_is_looked_for_too(
        folder, window, ships):  # noqa: F811
    pack = {"Main (required)/m.field.json": _part("Core", 0),
            f"Extra/files/{NEW}": DATA}
    old = _install(folder, pack, ["Extra"]).mod_id
    new = {"m.field.json": _part("Core", 0), **({NEW: DATA} if ships else {})}
    _mid, said = _update(folder, window, old,
                         lambda m: folder.drop(new, mod_id=m))
    assert ("parts you had ticked" in said) != ships, said


@both
def test_the_plugin_of_a_lost_part_is_named(folder, window):  # noqa: F811
    old = _install(folder, {**PACK, "Extra/cam.asi": b"MZ"}, ["Extra"]).mod_id
    _mid, said = _update(
        folder, window, old,
        lambda m: folder.drop({"m.field.json": _part("Core", 0)}, mod_id=m))
    assert "stay installed: cam.asi" in said


# ── the words ───────────────────────────────────────────────────────────

def test_the_notes_are_translated():
    before = current_language()
    texts = [t.format(names="Extra; Cape") for t in mc._PACK_NOTES] + [
        ("This version doesn't have everything from the parts you had "
         "ticked. What is missing no longer changes the game: Extra"),
        ("These plugins came with parts of the version you had and stay "
         "installed: a.asi. Turn them off or remove them on the ASI Mods "
         "page if you don't want them."),
        '"Sword Damage" was replaced by "Horse Speed" on the same card.',
        "2 game file(s) of this mod were not installed: a (why); b (why)"]
    try:
        for f in sorted((Path(mc.__file__).parents[1] / "translations"
                         ).glob("*.json")):
            if f.stem == "en":
                continue
            assert json.loads(f.read_text("utf-8"))
            load(f.stem)
            for text in texts:
                assert localize(text) != text, (f.stem, text)
    finally:
        load(before)
