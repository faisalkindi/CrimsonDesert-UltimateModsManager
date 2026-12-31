"""What a player reads when a Format 3 mod's changes to a 2.06+ table are
refused: first that the mod's new items aren't there, and every reason once,
however many changes it stopped."""
from __future__ import annotations

import types

import pytest

from cdumm import i18n
from cdumm.engine import format3_apply as F
from cdumm.engine.format3_handler import _parse_intents_block


def _bis(mod_id: int, *raws) -> list:
    return [types.SimpleNamespace(mod_id=mod_id, seq=n, intent=it)
            for n, it in enumerate(_parse_intents_block(list(raws)))]


def _add(key: int) -> dict:
    return {"op": "clone_record", "source_key": 1, "new_key": key,
            "entry": f"New_{key}", "patches": []}


def _set(name: str, key: int) -> dict:
    return {"op": "set", "entry": name, "key": key, "field": "f", "new": 1}


def _say(target: str, items: list, refused: list, name="My Mod",
         added=()) -> tuple[list[str], list[dict]]:
    res = types.SimpleNamespace(refused=refused, written={}, notes=[],
                                changes=[], added=added)
    warned: list[str] = []
    left: list[dict] = []
    F._emit_206(target, {"vanilla": (b"", b""), "items": items,
                         "mods": {1: (name, len(items))}},
                res, {}, warned, None, left)
    return warned, left


def test_one_reason_is_said_once():
    bis = _bis(1, *(_set(f"R{i}", i) for i in range(24)))
    (msg,), (left,) = _say("interactioninfo.pabgb", bis,
                           [(b, "no such field") for b in bis[:23]]
                           + [(bis[23], "too big")])
    assert msg.endswith("R0.f, R1.f, R2.f, and 20 more: no such field; "
                        "R23.f: too big")
    assert "24 of 24 intent(s)" in msg
    # the bug report still has them all
    assert len(left["reasons"]) == 24


@pytest.mark.parametrize("gone, says", [
    (4, "'My Mod': CDUMM can't add this mod's 4 new item(s) to the game yet"),
    (1, "'My Mod': CDUMM can't add 1 of this mod's 4 new items to the game"),
    (0, None),
])
def test_missing_new_items_come_first(gone, says):
    bis = _bis(1, *(_add(900 + i) for i in range(4)), _set("Old", 5))
    _w, left = _say("iteminfo.pabgb", bis,
                    [(b, "why") for b in bis[:gone]] + [(bis[4], "x")])
    got = F.missing_new_items(left)
    assert len(got) == (says is not None)
    assert says is None or got[0].startswith(says)


def test_an_item_another_mod_adds_is_there():
    bis = _bis(1, _add(900), _add(901))
    _w, left = _say("iteminfo.pabgb", bis, [(b, "why") for b in bis],
                    added=(900,))
    (note,) = F.missing_new_items(left)
    assert "1 of this mod's 2 new items" in note
    _w, left = _say("iteminfo.pabgb", bis, [(b, "why") for b in bis],
                    added=(900, 901))
    assert F.missing_new_items(left) == []


def test_a_mod_that_changed_nothing_gets_each_reason_once():
    from cdumm.engine.apply_engine import _build_206_format3_message
    bis = _bis(1, *(_set(f"R{i}", i) for i in range(24)))
    _w, left = _say("interactioninfo.pabgb", bis,
                    [(b, "no such field") for b in bis])
    msg = _build_206_format3_message(
        [{"mod_id": 1, "mod_name": "My Mod"}], [], left)
    assert msg.count("no such field") == 1 and "more reasons" not in msg


def test_they_stand_above_the_warnings():
    from cdumm.engine.apply_engine import _table_warnings_message
    left = {"mod_name": "A", "target": "iteminfo.pabgb",
            "new_records": (2, 2)}
    got = _table_warnings_message([f"w{i}" for i in range(7)], [left])
    lines = got.split("\n\n")
    assert lines[0] == F.missing_new_items([left])[0]
    assert lines[1] == "7 Format 3 warning(s):" and lines[2] == "- w0"
    assert lines[-1].startswith("…and 2 more")
    assert _table_warnings_message(["w"], []).startswith("1 Format 3")


def test_new_records_of_other_tables_are_no_items():
    bis = _bis(1, _add(7))
    _w, left = _say("dropsetinfo.pabgb", bis, [(bis[0], "why")])
    assert F.missing_new_items(left) == []


@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_the_player_reads_it_in_their_language(lang):
    left = [{"mod_name": "My; Mod", "target": "iteminfo.pabgb",
             "new_records": n} for n in ((4, 4), (4, 1))]
    try:
        i18n.load(lang)
        for text in F.missing_new_items(left):
            got = i18n.localize(text)
            assert "My; Mod" in got and "4" in got
            for word in ("CDUMM can't", "this mod", "every table"):
                assert word not in got, got
    finally:
        i18n.load("en")
