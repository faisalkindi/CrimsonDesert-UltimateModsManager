"""The parts of ``test_format3_207_new_item_names_game`` that need no game."""
from __future__ import annotations

from cdumm.engine import format3_207 as E
from cdumm.engine import table_names_207 as N
from cdumm.engine.format3_handler import (
    _parse_intents_block,
    validate_intents,
)

TEMPLATE = {"key": 77, "is_blocked": 0, "string_key": "", "buffer": "x"}


def _one(raw: dict):
    (it,) = _parse_intents_block([raw])
    return it


def test_a_record_given_whole_keeps_its_fields_through_the_op_log():
    """DMM's ``new_record`` with a ``template`` object: every field reaches
    the engine, and the DLC replay."""
    it = _one({"op": "new_record", "new_key": 77, "template": TEMPLATE})
    assert it.clone == {"new_key": 77, "template": TEMPLATE, "patches": []}
    again = E.intent_from_json(E.intent_to_json(it))
    assert again.clone["template"] == TEMPLATE


def test_a_record_to_copy_wins_over_a_template_object():
    it = _one({"op": "new_record", "new_key": 77, "source_key": 5,
               "template": TEMPLATE})
    assert it.clone["source_key"] == 5 and "template" not in it.clone


def test_a_record_given_whole_is_refused_where_the_codec_isnt_used():
    it = _one({"op": "new_record", "new_key": 77, "template": TEMPLATE})
    res = validate_intents("stringinfo.pabgb", [it])
    assert not res.supported
    assert "source_key" in res.skipped[0][1]


def test_only_two_tables_hold_a_new_record_to_extra_values():
    from cdumm.engine.table_aliases_207 import aliases_for
    spec = {c for c in aliases_for("2.07") if N.new_record_spec("2.07", c)}
    assert spec == {"StringInfo", "PartPrefabDyeSlotInfo"}


def test_what_the_player_is_told_is_translated():
    """Each new text is known to ``localize``, inside the message the
    Apply shows it in."""
    from cdumm import i18n
    notes = [(
        "'My; Mod': 4 shop row(s) it adds give raw_g 0, and were written "
        "with 65535 instead, the value every row of game 2.07.03's shops "
        "holds (item 1999001, item 1999002 and 2 more)"), (
        "'My; Mod': 2 new record(s) name flag_a, flag_b. Those were written "
        "in the order of their letters, which is how the values lie in game "
        "2.07.03's table, but the game's data can't confirm which letter is "
        "which, so check the look in the game"), (
        "'My; Mod': 2 drop(s) it gives an enchant level (raw_56) are in "
        "sets with more than one drop or a roll count, and were written "
        "with 65535 instead, the value every drop of such a set holds on "
        "game 2.07.03 (Item(1999001,3,2,5);: 3; 299900101: 0, 3; and 2 "
        "more)"), (
        "'My; Mod': 2 new record(s) leave out fields that hold one value on "
        "every record of game 2.07.03's table, and that value was written "
        "(299900101: _isBlocked, _needWeight)"), (
        "'My; Mod': 2 new record(s) give another name than the one their "
        "own fields give every record of game 2.07.03's table, and got that "
        "one instead (a: a; b: b)"), (
        "'My; Mod': 1 new record(s) give a key that isn't the one of their "
        "mesh file, so the game would never find them. They were written "
        "under the right key instead (a: a)")]
    try:
        for lang in ("de", "ja"):
            i18n.load(lang)
            for note in notes:
                said = i18n.localize(
                    f"Format 3 on 'storeinfo.pabgb' (game 2.07.03): {note}")
                assert "written" not in said, said
                assert "record(s)" not in said, said
                assert "My; Mod" in said
    finally:
        i18n.load("en")
