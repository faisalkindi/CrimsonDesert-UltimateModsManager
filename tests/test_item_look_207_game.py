"""Effects that name no text, and new items whose special look can't be
added, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import json
import struct

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, table
from .test_whole_apply_207_game import applied

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: a sword; an effect
SWORD, EFFECT = 200998, 1000424
NO_NAME = 0xEAC5E173


def opened(stem: str):
    lz, why = open_lazy(stem, *table(stem))
    assert lz is not None, why
    return lz


def build(stem: str, *mods, **kw) -> E.TableResult:
    return E.build_table_207(f"{stem}.pabgb", *table(stem), batch(*mods),
                             game="game 2.07.03", **kw)


def after(lz, res) -> C.Table:
    assert not res.refused, res.refused
    return C.frame_table(res.new_body, res.new_header, lz.table.fields,
                         lz.table.frame.key_size, table=res.stem)


def clone(src: int, new: int, **patches) -> dict:
    return {"op": "clone_record", "source_key": src, "new_key": new,
            "patches": [{"path": "string_key", "new": f"My_{new}"}, *(
                {"path": p, "new": v} for p, v in patches.items())]}


def strings() -> set[int]:
    return {e.key for e in C.parse_header_206(
        *reversed(table("stringinfo"))).entries}


def test_every_effect_names_texts():
    lz, have, n = opened("effectinfo"), strings(), 0
    for r in lz.table.records:
        for e in C.to_py(lz.tree(r.key))["_effectDataList"]:
            for x in struct.unpack("<6I", e["m0"]["v"]["m3"]):
                assert x == NO_NAME or x in have, r.key
                n += 1
    assert n > 10000


def test_an_effect_that_names_no_text_is_refused():
    have = strings()
    res = build("effectinfo", [clone(
        EFFECT, 1960002, **{"effect_data[0].lookups_c[0]": 1773968097})],
        live_in=lambda s, k: s == "stringinfo" and k in have)
    assert "aren't a text of game 2.07.03 (1773968097)" in res.refused[0][1]
    assert "needs an update by its author" in res.refused[0][1]


def item_build(*mods, **kw):
    failed = {"effectinfo": {1960002: E.FailedAdd("it is broken",
                                                  ((1, "mod1"),))}}
    return build("iteminfo", *mods, failed=failed, **kw)


def test_new_items_keep_without_the_look_that_cant_be_added():
    lz = opened("iteminfo")
    res = item_build([clone(SWORD, 1960010 + i, item_effect_info=1960002,
                            max_stack_count=7 + i) for i in range(4)])
    t = after(lz, res)
    src = C.to_py(lz.tree(SWORD))
    for i in range(4):
        got = C.to_py(t.tree(1960010 + i))
        assert got["_maxStackCount"] == 7 + i
        assert got["_itemEffectInfo"] == src["_itemEffectInfo"]
    note = [n for n in res.notes if "special look" in n]
    assert len(note) == 1 and "4 new item(s)" in note[0]
    assert "it is broken" in note[0] and "and 1 more" in note[0]
    # what the DLC replay gets is what was written
    ops = [o for v in res.ops.values() for o in v]
    assert len(ops) == 4 and "1960002" not in str(ops)


def test_a_game_item_that_only_gets_the_look_is_refused():
    res = item_build([{"op": "set", "key": SWORD, "new": 1960002,
                       "field": "item_effect_info"}])
    assert "it names effect 1960002" in res.refused[0][1]


def test_a_refused_text_costs_only_the_effect_that_names_it(tmp_path):
    """The table was built again and again until it was given up, with
    every other effect of every mod in it."""
    text = 861075125
    assert text not in strings()
    path = tmp_path / "m.field.json"
    path.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "m"}, "targets": [
            {"file": "stringinfo.pabgb", "intents": [
                {"op": "new_record", "new_key": text, "template": {
                    "key": text, "is_blocked": 0, "string_key": "",
                    "buffer": "half \ud800"}}]},
            {"file": "effectinfo.pabgb", "intents": [
                clone(EFFECT, 1960050,
                      **{"effect_data[0].lookups_c[0]": text}),
                clone(EFFECT, 1970050)]}]}), "utf-8")
    results, served = applied(path)
    (bi, why), = results["effectinfo.pabgb"].refused
    assert bi.intent.clone["new_key"] == 1960050
    assert f"it names string {text}, which this mod adds" in why
    assert "broken Unicode" in why
    assert results["effectinfo.pabgb"].added == {1970050}
    assert "effectinfo.staticinfobody" in served
