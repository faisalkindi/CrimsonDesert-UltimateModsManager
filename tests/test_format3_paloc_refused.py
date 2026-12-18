"""A Format 3 target that is a game string table (.paloc) is refused with
the true reason, and the mod's other targets still parse."""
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


def test_a_paloc_target_is_refused_with_the_reason():
    v = validate_intents("localizationstring_eng.paloc",
                         [_str("883000126", "Cloth Helm")])
    assert not v.supported
    (_i, why), = v.skipped
    assert "string tables (.paloc)" in why
    assert ".staticinfobody on game 2.07" in why
    assert "game 2.07.03 has no localizationstring_eng.paloc" in why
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


def test_another_paloc_name_doesnt_claim_the_2_07_layout():
    why = paloc_reason("gamedata/item.paloc")
    assert "has no" not in why
