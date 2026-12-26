"""One mod on several tables through everything an Apply on the runtime
route does with tables: the build of the whole mod, the op log, the final
check that builds each table again from the log, and the DLC's copies.

A build can be whole on its own and the Apply still refuse it, or leave
the DLC's copy, the one in play, as it was. Needs an install: set
CDUMM_GAME_DIR to a game 2.07.0x folder (read only).
"""
from __future__ import annotations

import json
import sqlite3
import struct
from types import SimpleNamespace

import pytest

from cdumm.archive.table_ext import header_path_for
from cdumm.engine import match_207 as M
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_apply import expand_format3_into_aggregated
from cdumm.engine.v2_to_format3 import _load_vanilla_table

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import lazies

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

BIN = "gamedata/binarystaticinfo__/bin"
ITEM, DROPS = 1999101, 1990101
#: an item, and a drop set whose one drop gives a knowledge
FROM_ITEM, FROM_DROPS = 200998, 175122
TRUST = "character_friendly_item_data_list[0].reward_friendly"
#: a character both tables hold, with a reward
REWARDED, REWARD = 1002193, "character_reward_data_list[0].drop_set_info"
LOW = {TRUST: {"$gt": 0, "$lt": 100}}

MOD = {"format": 3, "modinfo": {"title": "Made up"}, "targets": [
    {"file": "dropsetinfo.pabgb", "intents": [
        {"op": "clone_record", "source_key": FROM_DROPS, "new_key": DROPS,
         "new_name": "Made_Up_Drops", "patches": [
             {"path": "list[0].variant.lookup", "new": ITEM},
             {"path": "list[0].raw_at_120", "new": ITEM}]}]},
    {"file": "iteminfo.pabgb", "intents": [
        {"op": "clone_record", "source_key": FROM_ITEM, "new_key": ITEM,
         "new_name": "Made_Up_Item", "patches": [
             {"path": "max_stack_count", "new": 77}]}]},
    {"file": "characterinfo.pabgb", "intents": [
        {"op": "set", "match": LOW, "field": TRUST, "new": 100},
        {"op": "set", "key": REWARDED, "field": REWARD, "new": DROPS}]}]}


def applied(path) -> tuple[dict, dict[str, bytes]]:
    """``(target -> its TableResult, file name -> the bytes served)``."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE mods (id INTEGER, name TEXT, json_source TEXT, "
                "priority INTEGER, enabled INTEGER)")
    con.execute("INSERT INTO mods VALUES (1, 'Made up', ?, 1, 1)",
                (str(path),))
    read: dict = {}

    def vanilla(target: str):
        if target not in read:
            read[target] = (_load_vanilla_table(GAME, target),
                            _load_vanilla_table(GAME,
                                                header_path_for(target)))
        return read[target]
    agg: dict = {}
    results: dict = {}
    expand_format3_into_aggregated(
        agg, {}, SimpleNamespace(connection=con), vanilla, game_dir=GAME,
        results_out=results)
    con.close()
    ops = ra.f3_206_ops([{"game_file": k, "changes": v}
                         for k, v in agg.items()])
    planned = []
    for target, (_items, res) in results.items():
        stem = target.split(".")[0]
        for ext, new, old in zip(
                ("body", "header"), (res.new_body, res.new_header),
                read[target], strict=True):
            if new and new != old:
                p = f"{BIN}/{stem}.staticinfo{ext}"
                planned.append(ra.PlannedRuntimeEntry(p, "0008", p, new,
                                                      ["Made up"]))
    assert ra.table_write_refusals(GAME, planned, None, ops) == []
    served, _notes = ra.add_dlc_mirrors(GAME, planned, (), ops)
    return ({t: r for t, (_i, r) in results.items()},
            {e.game_path.rsplit("/", 1)[-1]: e.body for e in served})


@pytest.fixture(scope="module")
def apply_(tmp_path_factory):
    path = tmp_path_factory.mktemp("mod") / "made_up.field.json"
    path.write_text(json.dumps(MOD), encoding="utf-8")
    return applied(path)


def test_the_whole_mod_passes_the_final_check(apply_):
    results, served = apply_
    assert {t: r.refused for t, r in results.items()} == {
        "dropsetinfo.pabgb": [], "iteminfo.pabgb": [],
        "characterinfo.pabgb": []}
    for stem in ("dropsetinfo", "iteminfo"):
        assert {f"{stem}.staticinfobody", f"{stem}.staticinfoheader"} <= \
            set(served)


def test_the_new_drop_gives_the_new_item(apply_):
    _results, served = apply_
    from .test_item_drops_207_game import drop, open_lazy, table
    lz, why = open_lazy("dropsetinfo", *table("dropsetinfo"))
    assert lz is not None, why
    t = C.frame_table(served["dropsetinfo.staticinfobody"],
                      served["dropsetinfo.staticinfoheader"],
                      lz.table.fields, lz.table.frame.key_size,
                      table="dropsetinfo")
    got = drop(t, DROPS)
    assert (got["m0"], got["m1"]["tag"], got["m1"]["value"]) == (ITEM, 0,
                                                                ITEM)


def test_a_reward_can_be_the_new_drop_set(apply_):
    _results, served = apply_
    for lz in lazies("characterinfo"):
        name = lz.stem
        t = C.frame_table(
            served[f"{name}.staticinfobody"], lz.table.header,
            lz.table.fields, lz.table.frame.key_size, table=name)
        n = t.tree(REWARDED).child("_characterRewardDataList")
        while n.kind != C.LIST:
            n = n.children[-1]
        assert struct.unpack_from("<I", n.children[0].value)[0] == DROPS


def test_the_match_changes_what_each_copy_holds(apply_):
    """Records both tables hold and both match are changed in both."""
    _results, served = apply_
    base, dlc = lazies("characterinfo")
    cond = M.compile_match(LOW)
    keys = {}
    for lz, name in ((base, "characterinfo"), (dlc, "characterinfo.dlc_01")):
        keys[name] = {r.key for r in M.Matcher(lz, "g").select(cond)}
        t = C.frame_table(
            served[f"{name}.staticinfobody"], lz.table.header,
            lz.table.fields, lz.table.frame.key_size, table=name)
        i = lz.field_names().index("_characterFriendlyItemDataList")
        for k in keys[name]:
            gifts = t.tree(k).children[i].children[0].children[0]
            held = gifts.children[0].child("m2").value
            assert struct.unpack_from("<q", held, 4)[0] == 100, (name, k)
    both = keys["characterinfo"] & keys["characterinfo.dlc_01"]
    assert both
