"""A Format 3 target that is a game string table (.paloc) parses with the
mod's other targets, and where the game has no per-language string tables
its strings are refused with the true reason (paloc_strings_207 writes
them on game 2.06+)."""
from __future__ import annotations

from cdumm.engine.format3_apply import _paloc_names
from cdumm.engine.format3_handler import (
    Format3Intent,
    paloc_reason,
    validate_intents,
)


def _str(entry: str, text: str) -> Format3Intent:
    return Format3Intent(entry=entry, key=0, field="value", op="new_record",
                         new=text, old=None, match=None, clone=None)


def test_a_string_without_its_category_is_refused_with_the_reason():
    v = validate_intents("localizationstring_eng.paloc",
                         [_str("883000126", "Cloth Helm")])
    assert not v.supported
    (_i, why), = v.skipped
    assert "needs its category as 'key'" in why


def test_the_reason_without_per_language_tables():
    why = paloc_reason("localizationstring_eng.paloc")
    assert "string tables (.paloc)" in why
    assert "gamedata/stringtable/binary__/<lang>/<name>.paloc" in why
    assert "this install doesn't have them" in why
    assert "data tables still apply" in why


def test_the_reason_counts_the_strings_the_mods_records_name():
    """NPC Wardrobe Unlocked's clones name its new strings by index: the
    reason says those records will show without that text."""
    clone = Format3Intent(
        entry="", key=0, field="", op="clone_record", new=None, old=None,
        match=None, clone={"source_key": 1, "new_key": 2, "patches": [
            {"field": "item_name.index", "new": 3700000000000000000},
            {"field": "item_desc.index", "new": 3700000000000000001}]})
    pairs = [("iteminfo.pabgb", [clone]),
             ("localizationstring_eng.paloc", [
                 _str("3700000000000000000", "Cloth Helm"),
                 _str("3700000000000000001", "A helm."),
                 _str("3700000000000000002", "Unused")])]
    got = _paloc_names(pairs)
    assert got == {"localizationstring_eng.paloc": (3, 2)}
    why = paloc_reason("localizationstring_eng.paloc", strings=3, named=2)
    assert "the 3 string(s)" in why
    assert "2 of these strings are named by this mod's changes" in why
    assert "without that text" in why


def test_the_reason_names_the_target():
    why = paloc_reason("gamedata/item.paloc")
    assert why.startswith("'gamedata/item.paloc' is one of")
