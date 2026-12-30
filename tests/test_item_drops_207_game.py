"""New drop sets that give an item through a drop copied from one that
gives a knowledge, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, lazies, replayed, table
from .test_match_207_game import build as build_dlc

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: a set whose one drop gives knowledge 1000700
KNOWLEDGE_SET, KNOWLEDGE = 175122, 1000700
NEW, ITEM, OWN = 1990001, 200998, 1999001
BIN = "gamedata/binarystaticinfo__/bin"
SPOKEN = "copied from a drop that gives a knowledge"


@pytest.fixture(scope="module")
def lazy():
    lz, why = open_lazy("dropsetinfo", *table("dropsetinfo"))
    assert lz is not None, why
    return lz


def keys(stem: str) -> set[int]:
    return {e.key for e in C.parse_header_206(*reversed(table(stem))).entries}


@pytest.fixture(scope="module")
def known():
    return {s: keys(s) for s in ("iteminfo", "knowledgeinfo")}


def build(known, *mods, live: bool = True, **kw) -> E.TableResult:
    have = {**known, "iteminfo": known["iteminfo"] | {OWN}}
    return E.build_table_207(
        "dropsetinfo.pabgb", *table("dropsetinfo"), batch(*mods),
        game="game 2.07.03", item_keys=lambda: have["iteminfo"],
        live_in=(lambda s, k: k in have.get(s, ())) if live else None, **kw)


def drop_set(first: int, second: int | None = None) -> dict:
    patches = [{"path": "string_key", "new": "My_Set"},
               {"path": "list[0].variant.lookup", "new": first}]
    if second is not None:
        patches.append({"path": "list[0].raw_at_120", "new": second})
    return {"op": "clone_record", "source_key": KNOWLEDGE_SET,
            "new_key": NEW, "patches": patches}


def drop(t, key: int) -> dict:
    return C.to_py(t.tree(key))["_list"][0]["m0"]["v"]["value"]["v"]


@pytest.mark.parametrize("item", [ITEM, OWN])
def test_the_drop_is_made_one_of_an_item(lazy, known, item):
    res = build(known, [drop_set(item, item)])
    assert not res.refused, res.refused
    t = C.frame_table(res.new_body, res.new_header, lazy.table.fields,
                      lazy.table.frame.key_size, table="dropsetinfo")
    old, new = drop(lazy, KNOWLEDGE_SET), drop(t, NEW)
    assert old["m1"]["tag"] == 4
    assert new == {"m0": item, "m1": {**old["m1"], "tag": 0, "value": item}}
    said = [n for n in res.notes if SPOKEN in n]
    assert len(said) == 1 and f"My_Set: item {item}" in said[0]
    # an item drop of the game has the same shape
    assert any(drop(lazy, r.key)["m1"].keys() == new["m1"].keys()
               and drop(lazy, r.key)["m1"]["tag"] == 0
               and drop(lazy, r.key)["m1"]["pre"] == new["m1"]["pre"]
               for r in lazy.table.records
               if len(C.to_py(lazy.tree(r.key))["_list"]) == 1
               and C.to_py(lazy.tree(r.key))["_list"][0]["m0"]["v"]["flag"])


@pytest.mark.parametrize("item", [ITEM, OWN])
def test_the_log_builds_the_same_table_again(known, item):
    """The final gate of the Apply builds the table again from the op log,
    without the game's items and knowledges, nor the mods' new items."""
    res = build(known, [drop_set(item, item)])
    changes = [*res.changes, res.header_change]
    ops = ra.f3_206_ops([{"game_file": f"{BIN}/dropsetinfo.staticinfobody",
                          "changes": changes}])
    planned = [ra.PlannedRuntimeEntry(p, "0008", p, data, ["mod1"])
               for p, data in (
                   (f"{BIN}/dropsetinfo.staticinfobody", res.new_body),
                   (f"{BIN}/dropsetinfo.staticinfoheader", res.new_header))]
    assert ra.table_write_refusals(GAME, planned, None, ops) == []
    # the log says which drop, and a drop of another kind isn't one
    (op,) = ops["dropsetinfo"]
    assert op["intent"]["clone"][E.ITEM_DROPS_KEY] == [0]
    for bad in ([1], [-1], [0, 0]):
        op["intent"]["clone"][E.ITEM_DROPS_KEY] = bad
        said = ra.table_write_refusals(GAME, planned, None, ops)
        assert "isn't a drop that gives a knowledge" in said[0]


@pytest.mark.parametrize(("args", "kw"), [
    ((ITEM,), {}),                  # one copy of the key only
    ((ITEM, KNOWLEDGE), {}),        # two different keys
    ((5, 5), {}),                   # no item
    ((KNOWLEDGE, KNOWLEDGE), {}),   # a knowledge
    ((ITEM, ITEM), {"live": False}),  # the game's knowledge isn't known
])
def test_anything_less_plain_stays_refused(known, args, kw):
    res = build(known, [drop_set(*args)], **kw)
    assert res.refused and not res.changes
    assert "proven only on drops of an item" in res.refused[0][1]
    assert not any(SPOKEN in n for n in res.notes)


def test_an_item_whose_add_was_refused_says_so(known):
    res = build({**known, "iteminfo": known["iteminfo"] - {OWN}},
                [drop_set(1999002, 1999002)],
                failed={"iteminfo": {1999002: E.FailedAdd(
                    "it is broken", ((1, "mod1"),))}})
    assert "it names item 1999002" in res.refused[0][1]
    assert "it is broken" in res.refused[0][1]


def test_an_item_only_the_dlc_has(known):
    """``item_keys`` has the base game's items, ``live_in`` the DLC's too.
    A number that is one of its knowledges as well stays refused."""
    own = keys("iteminfo.dlc_01") - known["iteminfo"]
    knows = known["knowledgeinfo"] | keys("knowledgeinfo.dlc_01")
    have = {"iteminfo": known["iteminfo"] | own, "knowledgeinfo": knows}
    for item, fine in ((min(own - knows), True), (min(own & knows), False)):
        res = E.build_table_207(
            "dropsetinfo.pabgb", *table("dropsetinfo"),
            batch([drop_set(item, item)]), game="game 2.07.03",
            item_keys=lambda: known["iteminfo"],
            live_in=lambda s, k: k in have.get(s, ()))
        assert bool(res.refused) is not fine, res.refused
        assert any(f"item {item}" in n for n in res.notes) is fine


# ── what is said of records only the DLC has ────────────────────────────

LEVEL = "the enchant level (raw_56) the mod gives"


def leveled(key: int) -> list[dict]:
    return [{"op": "set", "key": key, "field": f, "new": v}
            for f, v in (("list[0].raw_56", 5), ("drop_roll_count", 3))]


def test_a_level_in_a_set_only_the_dlc_has_is_said_too():
    base, dlc = lazies("dropsetinfo")

    def one(t, r) -> bool:
        d = C.to_py(t.tree(r.key))
        return len(d["_list"]) == 1 and not d["_dropRollCount"] \
            and d["_list"][0]["m0"]["v"]["value"]["v"]["m1"]["tag"] == 0
    own = next(r.key for r in dlc.table.records
               if not base.table.has(r.key) and one(dlc, r))
    both = next(r.key for r in base.table.records
                if dlc.table.has(r.key) and one(base, r) and one(dlc, r))
    for key in (own, both):
        res = build_dlc("dropsetinfo", leveled(key))
        assert not res.refused, res.refused
        assert sum(LEVEL in n for n in res.notes) == 1, res.notes
    # once for each, and none twice
    res = build_dlc("dropsetinfo", leveled(own) + leveled(both))
    assert sum(LEVEL in n for n in res.notes) == 2
    assert all("1 drop set(s)" in n for n in res.notes if LEVEL in n)


def test_a_value_filled_in_on_an_item_only_the_dlc_has_is_said():
    base, dlc = lazies("iteminfo")
    key = next(r.key for r in dlc.table.records if not base.table.has(r.key)
               and C.to_py(dlc.tree(r.key))["_prefabDataList"])
    given = [{"scale": [1.0, 1.0, 1.0], "prefab_names": e["m1"],
              "animation_path_list": e["m2"], "equip_slot_list": e["m3"],
              "tribe_gender_list": e["m4"], "use_gimmick_prefab": 0,
              "is_craft_material": 0, "prefab_data_type": 0}
             for e in C.to_py(dlc.tree(key))["_prefabDataList"]]
    res = build_dlc("iteminfo", [{"op": "set", "key": key, "new": given,
                                  "field": "prefab_data_list"}])
    assert not res.refused, res.refused
    assert sum("the same on every such element" in n
               for n in res.notes) == 1, res.notes


@pytest.mark.parametrize("group", [0, 41248863])
def test_an_item_use_only_the_dlc_has_takes_a_group(group):
    base, dlc = lazies("itemuseinfo")
    key = next(r.key for r in dlc.table.records if not base.table.has(r.key))
    res = build_dlc("itemuseinfo", [{"op": "set", "key": key, "new": group,
                                     "field": "base.group_id"}])
    assert not res.refused, res.refused
    assert not any("base.group_id" in n for n in res.notes), res.notes
    got, _touched = replayed("itemuseinfo", res)
    data = C.get(got.tree(key), "_itemUseInfoData.value.m0").encode()
    assert int.from_bytes(data[14:18], "little") == group
