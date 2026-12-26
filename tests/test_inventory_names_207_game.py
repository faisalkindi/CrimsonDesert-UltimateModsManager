"""inventory's item type lists on a real game 2.07.0x, and a mod that
gives its changes a second time for the DLC's copy of a table.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). ``test_the_dlcs_copy_*`` don't.
"""
from __future__ import annotations

import json

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import (
    parse_format3_mod_targets,
    validate_intents,
)
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, table
from .test_whole_apply_207_game import applied

need_game = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

DRESSER, SUBSTRATE = 15, 13


def types(t, key: int) -> list[tuple[int, int]]:
    return [(int.from_bytes(e[:2], "little"), e[2]) for e in
            C.to_py(t.tree(key))["_pushableItemTypeList"]]


def build(*mods, **kw) -> E.TableResult:
    return E.build_table_207("inventory.pabgb", *table("inventory"),
                             batch(*mods), game="game 2.07.03", **kw)


def groups() -> set[int]:
    return {e.key for e in C.parse_header_206(
        *reversed(table("itemgroupinfo"))).entries}


@pytest.fixture(scope="module")
def lazy():
    if GAME is None:
        pytest.skip("no game")
    lz, why = open_lazy("inventory", *table("inventory"))
    assert lz is not None, why
    return lz


def after(lazy, res) -> C.Table:
    assert not res.refused, res.refused
    return C.frame_table(res.new_body, res.new_header, lazy.table.fields,
                         lazy.table.frame.key_size, table="inventory")


@need_game
def test_every_group_is_an_item_group_or_none(lazy):
    have, n = groups(), 0
    for r in lazy.table.records:
        rec = C.to_py(lazy.tree(r.key))
        for f in ("_pushableItemTypeList", "_excludedItemTypeList"):
            for e in rec[f]:
                g = int.from_bytes(e[:2], "little")
                assert g == 0 or g in have
                n += 1
    assert n >= 50


@need_game
def test_append_item_types(lazy):
    old = types(lazy, DRESSER)
    g = sorted(groups() - {g for g, _t in old})[:2]
    res = build([{"op": "list_append", "key": DRESSER,
                  "field": "pushable_item_type_list",
                  "new": {"item_group": x, "item_type": 105}} for x in g])
    assert types(after(lazy, res), DRESSER) == [*old, *((x, 105) for x in g)]


@need_game
def test_a_clone_with_its_own_item_types(lazy):
    want = [{"item_group": 0, "item_type": t} for t in (5, 10, 103)]
    res = build([{"op": "clone_record", "source_key": SUBSTRATE,
                  "new_key": 250, "patches": [
                      {"path": "string_key", "new": "My_Pot"},
                      {"path": "max_slot_count", "new": 1400},
                      {"path": "pushable_item_type_list", "new": want}]}])
    t = after(lazy, res)
    assert types(t, 250) == [(0, 5), (0, 10), (0, 103)]
    assert C.to_py(t.tree(250))["_maxSlotCount"] == 1400


@need_game
@pytest.mark.parametrize(("new", "says"), [
    ({"item_group": 65000, "item_type": 5}, "is a key of itemgroupinfo"),
    ({"item_group": 0, "item_type": 256}, "256"),
    ({"item_type": 5}, "item_group"),
    ({"item_group": 0, "item_type": 5, "colour": 1}, "colour"),
])
def test_a_wrong_item_type_is_refused(new, says):
    have = groups()
    res = build([{"op": "list_append", "key": DRESSER, "new": new,
                  "field": "pushable_item_type_list"}],
                live_in=lambda s, k: s == "itemgroupinfo" and k in have)
    assert res.refused and not res.changes
    assert says in res.refused[0][1]


# ── a group the same mod adds ───────────────────────────────────────────

NEW_GROUP, NEW_POT = 50001, 250
WITH_GROUP = {"item_group": NEW_GROUP, "item_type": 5}
INVENTORY = {
    "append": {"op": "list_append", "key": DRESSER, "new": WITH_GROUP,
               "field": "pushable_item_type_list"},
    "set": {"op": "set", "key": DRESSER, "new": [WITH_GROUP],
            "field": "pushable_item_type_list"},
    "clone": {"op": "clone_record", "source_key": SUBSTRATE,
              "new_key": NEW_POT, "patches": [
                  {"path": "string_key", "new": "My_Pot"},
                  {"path": "pushable_item_type_list", "new": [WITH_GROUP]}]}}


def with_group(tmp_path, how: str, item: bool, bad: bool):
    """An Apply of a mod that adds an item group and names it in an
    inventory. ``item``: a new item too, which has the inventory built
    before the group. ``bad``: the group can't be added."""
    path = tmp_path / "m.field.json"
    intents = {"itemgroupinfo": {
        "op": "clone_record", "source_key": min(groups()),
        "new_key": NEW_GROUP, "patches": [
            {"path": "string_key", "new": "My_Group"},
            *([{"path": "nope", "new": 1}] if bad else [])]},
        "inventory": INVENTORY[how]}
    if item:
        intents["iteminfo"] = {
            "op": "clone_record", "source_key": 200998, "new_key": 1960100,
            "patches": [{"path": "string_key", "new": "My_Item"}]}
    path.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "m"}, "targets": [
            {"file": f"{t}.pabgb", "intents": [i]}
            for t, i in intents.items()]}), "utf-8")
    return applied(path)


@need_game
@pytest.mark.parametrize("item", [False, True])
@pytest.mark.parametrize("how", list(INVENTORY))
def test_a_group_the_mod_adds_can_be_named(lazy, tmp_path, how, item):
    results, served = with_group(tmp_path, how, item, bad=False)
    assert {t: r.refused for t, r in results.items() if r.refused} == {}
    t = C.frame_table(served["inventory.staticinfobody"],
                      served.get("inventory.staticinfoheader",
                                 lazy.table.header),
                      lazy.table.fields, lazy.table.frame.key_size,
                      table="inventory")
    assert types(t, NEW_POT if how == "clone" else DRESSER)[-1] == (
        NEW_GROUP, 5)


@need_game
@pytest.mark.parametrize("item", [False, True])
@pytest.mark.parametrize("how", list(INVENTORY))
def test_a_group_that_cant_be_added_isnt_named(tmp_path, how, item):
    """The inventory pointed at a group the game doesn't have, and nothing
    was said."""
    results, served = with_group(tmp_path, how, item, bad=True)
    assert "inventory.staticinfobody" not in served
    (_bi, why), = results["inventory.pabgb"].refused
    assert f"it names item group {NEW_GROUP}, which this mod adds" in why
    assert "nope" in why


# ── the DLC's own copy ──────────────────────────────────────────────────

def mod(tmp_path, *targets):
    p = tmp_path / "m.field.json"
    p.write_text(json.dumps({
        "format": 3, "format_minor": 1, "modinfo": {"title": "m"},
        "targets": [{"file": f, "intents": i} for f, i in targets]}), "utf-8")
    return parse_format3_mod_targets(p)


def add_type(key: int, new: int) -> dict:
    return {"entry": f"Group_{key}", "key": key, "op": "list_append",
            "field": "category_type_list", "new": new}


def test_the_dlcs_copy_of_the_same_changes_is_covered(tmp_path):
    ints = [add_type(5, 3), add_type(6, 3)]
    got = mod(tmp_path, ("itemgroupinfo.dlc_01.pabgb", ints),
              ("itemgroupinfo.pabgb", ints))
    assert [(t, [i.key for i in its]) for t, its in got] == [
        ("itemgroupinfo.pabgb", [5, 6])]


def test_the_dlcs_copy_alone_is_refused(tmp_path):
    got = mod(tmp_path, ("itemgroupinfo.pabgb", [add_type(5, 3)]),
              ("gamedata/itemgroupinfo.dlc_01.staticinfobody",
               [add_type(5, 3), add_type(5, 3), add_type(6, 3)]))
    assert [(t, [i.key for i in its]) for t, its in got][1:] == [
        ("gamedata/itemgroupinfo.dlc_01.staticinfobody", [5, 6])]
    out = validate_intents(*got[1])
    assert not out.supported and len(out.skipped) == 2
    assert "only for the DLC's own copy of itemgroupinfo.pabgb" \
        in out.skipped[0][1]


def test_the_dlcs_copy_of_a_table_only_it_has_is_the_table(tmp_path):
    ints = [add_type(5, 3)]
    got = mod(tmp_path, ("factionmanagement.dlc_01.pabgb", ints),
              ("factionmanagement.pabgb", ints))
    assert len(got) == 2
