"""The item values DMM's newer exports name (push_inventory_type_N_116,
an icon's five members, sharpness, use_cool_time, the whole enchant level)
on a real game 2.07.0x: the game's own values in the base table and in the
DLC's copy, then made-up items.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import struct
from collections import Counter

import pytest

from cdumm.engine import table_codec_206 as C

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, built, lazies, replayed, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

ITEM = 1999001
NO_NAME = 3938836851
_ALL: dict = {}


def values() -> dict[str, dict[int, dict]]:
    """Every item's values, of the base table and of the DLC's copy."""
    if not _ALL:
        for name, lz in zip(("base", "dlc"), lazies("iteminfo"), strict=True):
            _ALL[name] = {r.key: C.to_py(lz.tree(r.key))
                          for r in lz.table.records}
    return _ALL


def rows(v: dict, field: str) -> list:
    """The elements of a list field, absent or not."""
    got = v[field]
    return got if isinstance(got, list) else got.get("value") or []


@pytest.fixture(params=["base", "dlc"])
def items(request) -> dict[int, dict]:
    return values()[request.param]


def test_the_push_slots_hold_only_the_values_a_mod_may_give(items):
    from cdumm.engine.table_aliases_207 import ALIASES
    views = ALIASES["2.07"]["ItemInfo"]["views"][
        "ItemInfo._itemPushInventoryContentsType"]
    held = [struct.unpack("<12H", v["_itemPushInventoryContentsType"])
            for v in items.values()]
    assert {h[0] for h in held} <= set(views["type_0"]["only"])
    assert {h[2] for h in held} <= set(views["type_2"]["only"])


def test_an_icons_members_hold_their_kinds_of_value(items):
    n = Counter()
    for v in items.values():
        for icon in rows(v, "_itemIconList"):
            e = icon["m0"]
            assert e["m2"] in (0, 1) and e["m4"] in (0, 1)
            assert isinstance(e["m3"], list)
            n["other icon"] += e["m1"] != NO_NAME
    assert n["other icon"] > 100


def test_the_values_one_name_is_held_to(items):
    n = Counter()
    for v in items.values():
        for e in rows(v, "_enchantDataList"):
            assert e["m0"]["m4"] == [] and e["m0"]["m5"] == 0
            n["level"] += 1
        for e in rows(v, "_prefabDataList"):
            assert e["m5"] == NO_NAME
            n["prefab"] += 1
        if v["_sharpnessData"]["flag"]:
            s = v["_sharpnessData"]["value"]
            assert s["m1"] in (40000, 40001) and s["m0"] <= 100
            assert s["m2"] == s["m3"] == s["m5"] == []
            n["sharp"] += 1
    assert n["level"] > 13_000 and n["prefab"] > 12_000 and n["sharp"] > 100


def test_a_pattern_line_names_a_pattern_description(items):
    from cdumm.engine.table_codec_206 import parse_header_206
    body, header = table("patterndescriptioninfo")
    keys = {e.key for e in parse_header_206(header, body).entries}
    names = [e["m0"] for v in items.values()
             for e in rows(v, "_patternDescriptionDataList")]
    assert len(names) > 20 and set(names) <= keys


# ── a made-up item ──────────────────────────────────────────────────────

def _clone(source: int, *patches) -> dict:
    return {"op": "clone_record", "source_key": source, "new_key": ITEM,
            "patches": [{"path": "string_key", "new": "Test_Blade"},
                        *({"path": p, "new": v} for p, v in patches)]}


def _source(want) -> int:
    dlc = values()["dlc"]
    return next(k for k, v in values()["base"].items()
                if want(v) and k in dlc)


def made(*mods) -> dict:
    """The new item, which goes into the base table only."""
    res = build("iteminfo", *mods)
    assert not res.refused, res.refused
    assert replayed("iteminfo", res)[1] == set()
    return C.to_py(built("iteminfo", res).tree(ITEM))


def why(*patches, source: int | None = None) -> str:
    src = source or _source(lambda v: v["_sharpnessData"]["flag"])
    res = build("iteminfo", [_clone(src, *patches)])
    assert len(res.refused) == 1
    return res.refused[0][1]


def test_an_item_in_the_names_of_a_whole_export():
    src = _source(lambda v: v["_sharpnessData"]["flag"]
                  and rows(v, "_enchantDataList"))
    old = values()["base"][src]
    stat = {"stat": 1000003, "change_mb": 2500}
    level = {
        "level": 0, "equip_buffs": [], "equip_passive_buffs": [],
        "unk_u32_112": 0, "buy_price_list": [{"key": 1, "price": {
            "price": 7, "sym_no": 0, "item_info_wrapper": 1}}],
        "enchant_stat_data": {
            "max_stat_list": [], "regen_stat_list": [],
            "stat_list_static": [stat], "stat_list_static_level": []}}
    v = made([_clone(
        src, ("push_inventory_type_0_116", 5),
        ("push_inventory_type_2_116", 255),
        ("item_icon_list", [{
            "icon_path": 1712259589, "highlight_icon_path": NO_NAME,
            "check_exist_sealed_data": 0, "gimmick_state_list": [],
            "check_usable": 0}]),
        ("enchant_data_list", [level]),
        ("sharpness_data", {
            "max_sharpness": 40, "craft_tool_info": 40001, "stat_data": {
                "max_stat_list": [], "regen_stat_list": [],
                "stat_list_static": [stat], "stat_list_static_level": []}}),
    )])
    raw = struct.pack("<Iq", 1000003, 2500)
    push = struct.unpack("<12H", v["_itemPushInventoryContentsType"])
    was = struct.unpack("<12H", old["_itemPushInventoryContentsType"])
    assert push == (5, was[1], 255, *was[3:])
    assert v["_itemIconList"] == [{"m0": {
        "m0": 1712259589, "m1": NO_NAME, "m2": 0, "m3": [], "m4": 0}}]
    assert v["_sharpnessData"]["value"] == {
        "m0": 40, "m1": 40001, "m2": [], "m3": [], "m4": [raw], "m5": []}
    assert [e["m0"]["m1"]["m2"] for e in rows(v, "_enchantDataList")] == [[raw]]
    changed = {k for k in old if v[k] != old[k]}
    assert changed <= {
        "_itemPushInventoryContentsType", "_itemIconList",
        "_enchantDataList", "_sharpnessData"}, changed


@pytest.mark.parametrize("value", [0, 1])
def test_use_cool_time_is_written_both_ways(value):
    from .test_format3_207_new_item_names_game import DOCK
    src = _source(lambda v: not v["_dockingChildData"]["flag"])
    v = made([_clone(src, ("docking_child_data",
                           {**DOCK, "use_cool_time": value}))])
    assert v["_dockingChildData"]["value"]["m26"] == value


STATS = {"max_stat_list": [], "regen_stat_list": [],
         "stat_list_static": [{"stat": 1000003, "change_mb": 2500}],
         "stat_list_static_level": []}
SHARP = {"max_sharpness": 40, "craft_tool_info": 40001, "stat_data": STATS}


@pytest.mark.parametrize(("path", "value", "says"), [
    ("docking_child_data.use_cool_time", 1, "all 27 of its values"),
    ("docking_child_data.use_cool_time", 0, "all 27 of its values"),
    ("docking_child_data", {"use_cool_time": 1}, "all 27 of its values"),
    ("docking_child_data", {"gimmick_info_key": 1002041, "use_cool_time": 1},
     "Missing: character_key, item_key"),
    ("sharpness_data.max_sharpness", 40, "Missing: craft_tool_info, stat"),
    ("sharpness_data", {"max_sharpness": 40}, "all 6 of its values"),
    ("sharpness_data", {}, "Missing: max_sharpness, craft_tool_info"),
    ("sharpness_data.craft_tool_info", 40000, "Missing: max_sharpness, "),
    ("sharpness_data.stat_data.stat_list_static", STATS["stat_list_static"],
     "Missing: max_sharpness, craft_tool_info"),
    ("sharpness_data", {**SHARP, "stat_data": {
        "stat_list_static": STATS["stat_list_static"]}},
     "Missing: stat_data.max_stat_list"),
])
def test_an_item_gets_a_block_it_lacks_only_whole(path, value, says):
    """One value alone made a block of zeros around it: an item with craft
    tool 0, or docked by gimmick 0, which no item of the game is."""
    src = _source(lambda v: not v["_dockingChildData"]["flag"]
                  and not v["_sharpnessData"]["flag"])
    assert says in why((path, value), source=src)
    res = build("iteminfo", [{"op": "set", "key": src, "field": path,
                              "new": value}])
    assert says in res.refused[0][1] and not res.changes


def test_an_item_gets_sharpness_whole_in_one_object_or_part_by_part():
    src = _source(lambda v: not v["_sharpnessData"]["flag"])
    one = made([_clone(src, ("sharpness_data", SHARP))])
    each = made([_clone(src, *(
        (f"sharpness_data.{n}", v) for n, v in (
            ("max_sharpness", 40), ("craft_tool_info", 40001),
            *((f"stat_data.{n}", v) for n, v in STATS.items()))))])
    assert one["_sharpnessData"] == each["_sharpnessData"] == {
        "flag": 1, "value": {
            "m0": 40, "m1": 40001, "m2": [], "m3": [],
            "m4": [struct.pack("<Iq", 1000003, 2500)], "m5": []}}


def test_one_sharpness_value_changes_on_an_item_that_has_it():
    src = _source(lambda v: v["_sharpnessData"]["flag"])
    old = values()["base"][src]["_sharpnessData"]["value"]
    v = made([_clone(src, ("sharpness_data.max_sharpness", 41))])
    assert v["_sharpnessData"]["value"] == {**old, "m0": 41}


@pytest.mark.parametrize(("path", "value", "says"), [
    ("push_inventory_type_2_116", 7, "can only be one of 1, 2, 3, 8, 13"),
    ("push_inventory_type_1_116", 8, "push_inventory_type_1_116"),
    ("item_icon_list[0].check_usable", 2, "can only be one of 0, 1"),
    ("enchant_data_list[0].equip_passive_buffs", [{"buff": 1, "level": 1}],
     "can only be an empty list"),
    ("enchant_data_list[0].unk_u32_112", 3, "can only be 0"),
    ("sharpness_data.craft_tool_info", 5, "can only be one of 40000, 40001"),
])
def test_a_value_the_game_never_holds_there_is_refused(path, value, says):
    assert says in why((path, value))


def test_two_mods_change_two_parts_of_the_push_types():
    key = _source(lambda v: v["_itemPushInventoryContentsType"][4] == 8)
    old = values()["base"][key]["_itemPushInventoryContentsType"]
    res = build("iteminfo", *([{
        "op": "set", "key": key, "field": f, "new": n}] for f, n in (
            ("push_inventory_type_0_116", 5),
            ("push_inventory_type_2_116", 255))))
    assert not res.refused, res.refused
    lz = built("iteminfo", res)
    dlc, _touched = replayed("iteminfo", res)
    want = struct.pack("<H", 5) + old[2:4] + struct.pack("<H", 255) + old[6:]
    for t in (lz, dlc):
        assert C.to_py(t.tree(key))["_itemPushInventoryContentsType"] == want


def test_a_prefab_list_without_the_switch_name_gets_the_one_every_item_has():
    """Exports older than the member leave it out of each element."""
    key = _source(lambda v: len(rows(v, "_prefabDataList")) > 1)
    old = values()["base"][key]["_prefabDataList"]
    given = [{"scale": [1.0, 1.0, 1.0], "prefab_names": e["m1"],
              "animation_path_list": e["m2"], "equip_slot_list": e["m3"],
              "tribe_gender_list": e["m4"], "use_gimmick_prefab": 0,
              "is_craft_material": 0, "prefab_data_type": 0} for e in old]
    change = {"op": "set", "key": key, "field": "prefab_data_list",
              "new": given}
    res = build("iteminfo", [change])
    assert not res.refused, res.refused
    dlc, _touched = replayed("iteminfo", res)
    for t in (built("iteminfo", res), dlc):
        got = C.to_py(t.tree(key))["_prefabDataList"]
        assert [e["m5"] for e in got] == [NO_NAME] * len(old)
        assert [e["m1"] for e in got] == [e["m1"] for e in old]
    assert any("the same on every such element" in n for n in res.notes)
    # any other member still has to be given
    del given[0]["tribe_gender_list"]
    res = build("iteminfo", [change])
    assert "missing: m4" in res.refused[0][1]
