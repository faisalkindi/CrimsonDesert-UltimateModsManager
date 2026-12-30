"""The names a mod that adds an item to a shop uses, on game 2.07.03.

Such a mod copies an item, adds its refining recipes
(``multichangeinfo``), what those give (``dropsetinfo``), its texts'
keys (``stringinfo``), its dye slots (``partprefabdyeslotinfo``) and a
shop row (``storeinfo``). The first half proves on the game's own bytes
where each name lands; the second applies a made-up mod's intents, reads
the result back from the new bytes, and checks that a value whose
meaning isn't proven is refused.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
"""
from __future__ import annotations

import copy
import os
import re
import struct
from collections import Counter
from pathlib import Path

import pytest

from cdumm.archive.hashlittle import hashlittle
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

WANT = ("iteminfo", "dropsetinfo", "multichangeinfo", "stringinfo",
        "partprefabdyeslotinfo", "storeinfo", "npcinfo")


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: keys no record of the game has
ITEM, DROP, RECIPE = 1999001, 299900101, 299900100
MESH = "character/model/test/zz_test_boot_0001.pac"
MESH_NAME = "zz_test_boot_0001"
TEXT = "zz_test_boot_0001"


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import _extract_from_paz, _find_pamt_entry
    out = {}
    for stem in WANT:
        e = _find_pamt_entry(f"{stem}.pabgb", GAME)
        h = _find_pamt_entry(header_path_for(f"{stem}.pabgb"), GAME)
        out[stem] = (_extract_from_paz(e), _extract_from_paz(h))
    return out


@pytest.fixture(scope="module")
def lazies(tables) -> dict:
    out = {}
    for stem, (body, header) in tables.items():
        lz, why = open_lazy(stem, body, header)
        assert lz is not None, why
        out[stem] = lz
    return out


def _values(lz):
    """(record, its fields as plain values) of every record."""
    for r in lz.table.records:
        yield r, C.to_py(lz.tree(r.key))


def _build(tables, lazies, stem, intents, items=(ITEM,)) -> E.TableResult:
    body, header = tables[stem]
    batch = [E.BatchIntent(1, "mod", i, it) for i, it in
             enumerate(_parse_intents_block(copy.deepcopy(intents)))]
    keys = {r.key for r in lazies["iteminfo"].table.records} | set(items)
    return E.build_table_207(f"{stem}.pabgb", body, header, batch,
                             game="game 2.07.03", item_keys=lambda: keys)


def _new(lazies, stem, res: E.TableResult, key: int):
    lz = lazies[stem]
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table=stem)
    # nothing else of the table changed
    assert {r.key for r in t2.records} - {r.key for r in lz.table.records} \
        <= {key}
    return C.to_py(t2.tree(key))


def _why(res: E.TableResult) -> str:
    assert not res.changes
    assert len(res.refused) == 1, res.refused
    return res.refused[0][1]


def _drop(value: dict) -> dict:
    return value["m0"]["v"]["value"]["v"]


# ── where the names land, on the game's own records ─────────────────────


def _item_sets(lz) -> dict[int, tuple[int, int, dict]]:
    """key -> (item, enchant level, drop) of the sets of one drop."""
    out = {}
    for r, v in _values(lz):
        if len(v["_list"]) == 1 and v["_list"][0]["m0"]["v"]["flag"]:
            d = _drop(v["_list"][0])
            if d["m1"]["tag"] == 0:
                out[r.key] = (d["m0"], d["m1"]["pre"]["m8"], d)
    return out


def test_a_drop_sets_own_text_names_its_numbers(lazies):
    """``Item(a,b,c,d);`` is a drop of item a with b, c, d in the slots
    of raw_56, raw_40 and raw_48, on every set that has such a text."""
    n = 0
    for _r, v in _values(lazies["dropsetinfo"]):
        m = re.fullmatch(rb"Item\((\d+),(\d+),(\d+),(\d+)\);",
                         v["_originalString"])
        if not m:
            continue
        n += 1
        (d,) = map(_drop, v["_list"])
        pre = d["m1"]["pre"]
        assert tuple(map(int, m.groups())) == (
            d["m0"], pre["m8"], pre["m6"], pre["m7"])
        assert pre["m3"] == pre["m5"] == 0
        assert pre["m4"] == v["_totalDropRate"]
    assert n > 11_000


def test_a_recipes_material_is_laid_out_as_named(lazies):
    """count at 12, coupon_count at 20, enchant_level at 28: a material
    that names an item has a count, one that names none has a coupon, and
    a refining recipe gives the item it takes at a higher level."""
    sets = _item_sets(lazies["dropsetinfo"])
    items = {r.key for r in lazies["iteminfo"].table.records}
    kinds: Counter = Counter()
    steps: Counter = Counter()
    for _r, v in _values(lazies["multichangeinfo"]):
        for raw in v["_fixedMaterialDataList"]:
            it, a, b, count, coupon, level = struct.unpack("<IIIQQH", raw)
            assert a == b == 0
            assert it == 0 or it in items
            kinds[(it != 0, count > 0, coupon)] += 1
            for k in v["_resultDropInfoList"]:
                if k in sets and sets[k][0] == it:
                    steps[sets[k][1] - level] += 1
                    assert sets[k][1] > level
    assert set(kinds) == {(True, True, 0), (False, False, 1)}, kinds
    assert min(kinds.values()) > 4_000
    assert steps[1] > 19_000


def test_a_record_of_strings_and_dye_slots_is_keyed_by_its_text(lazies):
    for r, v in _values(lazies["stringinfo"]):
        assert r.key == hashlittle(v["_buffer"], 0xC5EDE)
        assert r.name == b""
        assert v["_isBlocked"] == 0
    for r, v in _values(lazies["partprefabdyeslotinfo"]):
        mesh = v["_meshFileName"]
        assert r.key == hashlittle(mesh, 0xC5EDE)
        assert r.name == mesh.rsplit(b"/", 1)[-1].removesuffix(b".pac")
        assert v["_isBlocked"] == 0


def test_a_sub_meshs_bytes_are_its_dye_slots_and_their_grime(lazies):
    """m5's byte k is set only when k is one of the three dye slots in
    m1, so byte k is dye slot k's; no other order of the bytes fits."""
    n = 0
    swapped = 0
    for _r, v in _values(lazies["partprefabdyeslotinfo"]):
        for e in v["_subMeshList"]:
            n += 1
            slots = set(e["m1"])
            assert slots <= {*range(12), 255}
            assert e["m5"][12] == 255
            assert set(e["m5"][:12]) <= {0, 1}
            on = {k for k in range(12) if e["m5"][k]}
            assert on <= slots
            swapped += not {{0: 1, 1: 0}.get(k, k) for k in on} <= slots
    assert n > 6_000 and swapped > 1_000


def test_every_docking_block_holds_the_values_a_new_one_may_give(lazies):
    from cdumm.engine.table_aliases_207 import _DOCK_FRESH
    blocks = [v["_dockingChildData"]["value"]
              for _r, v in _values(lazies["iteminfo"])
              if v["_dockingChildData"]["flag"]]
    assert len(blocks) > 400
    off = Counter()
    for b in blocks:
        for m, want in _DOCK_FRESH.items():
            got = b[m]
            if isinstance(want, str):
                want = want.encode()
            elif isinstance(want, list):
                want = struct.pack("<4I", *want)
            off[m] += got != want
    assert {m for m, n in off.items() if n} == {"m13", "m18", "m20"}, off
    assert max(off.values()) < len(blocks) / 10


def test_every_shop_row_holds_65535_in_raw_g(lazies):
    n = 0
    for _r, v in _values(lazies["storeinfo"]):
        for row in v["_stockDataList"]:
            n += 1
            assert row["m12"]["v"]["value"]["v"]["m1"]["pre"]["m8"] == 65535
    assert n > 7_000


# ── a made-up mod's intents ─────────────────────────────────────────────


def _drop_intent(lazies, level=3, **over) -> dict:
    src = next(k for k, (_i, lv, _d) in
               _item_sets(lazies["dropsetinfo"]).items() if lv == level)
    d = {"dispatch_tag": 0, "lookup_4": None, "lookup_6": None,
         "lookup_8": None, "raw_12": 0, "raw_16": 1000000, "raw_32": 0,
         "raw_40": 2, "raw_48": 5, "raw_56": level, "raw_at_120": ITEM,
         "variant": {"lookup": ITEM, "tag": 0}}
    d.update(over)
    text = f"Item({ITEM},{level},2,5);"
    return {"op": "clone_record", "source_key": src, "new_key": DROP,
            "patches": [{"path": "string_key", "new": text},
                        {"path": "original_string", "new": text},
                        {"path": "list", "new": [d]}]}


@pytest.mark.parametrize("level", [0, 3])
def test_a_drop_named_in_full_is_written(tables, lazies, level):
    res = _build(tables, lazies, "dropsetinfo", [_drop_intent(lazies, level)])
    assert not res.refused, res.refused
    # the source's drop isn't the game's record's: nothing "left out"
    assert not res.notes, res.notes
    v = _new(lazies, "dropsetinfo", res, DROP)
    (d,) = map(_drop, v["_list"])
    pre = d["m1"]["pre"]
    assert (d["m0"], d["m1"]["value"], d["m1"]["tag"]) == (ITEM, ITEM, 0)
    assert [pre[f"m{i}"] for i in range(3, 9)] == [0, 1000000, 0, 2, 5,
                                                   level]
    assert v["_totalDropRate"] == 1000000


@pytest.mark.parametrize(("over", "says"), [
    ({"raw_12": 7}, "raw_12 can only be 0"),
    ({"raw_32": 7}, "raw_32 can only be 0"),
    ({"dispatch_tag": 4}, "dispatch_tag can only be 0"),
    ({"variant": {"lookup": ITEM, "tag": 4}}, "variant.tag can only be 0"),
    ({"lookup_4": 77}, "conditions can't be written"),
    ({"variant": {"lookup": ITEM, "tag": 0, "extra": 5}}, "'variant'"),
    ({"variant": {"lookup": ITEM + 1, "tag": 0}}, "holds its key twice"),
])
def test_a_drop_with_a_value_of_unknown_meaning_is_refused(
        tables, lazies, over, says):
    res = _build(tables, lazies, "dropsetinfo",
                 [_drop_intent(lazies, **over)], items=(ITEM, ITEM + 1))
    assert says in _why(res)


def _full(level=0, item=ITEM, **over) -> dict:
    """A drop with every name an export spells out."""
    return {"dispatch_tag": 0, "lookup_4": None, "lookup_6": None,
            "lookup_8": None, "raw_12": 0, "raw_16": 1000, "raw_32": 0,
            "raw_40": 2, "raw_48": 5, "raw_56": level, "raw_at_120": item,
            "variant": {"lookup": item, "tag": 0}, **over}


def _game_set(lazies, n: int) -> tuple[int, list[int]]:
    """(key, items) of a set of the game of ``n`` item drops, no roll
    count."""
    return next(
        (r.key, [_drop(e)["m0"] for e in v["_list"]])
        for r, v in _values(lazies["dropsetinfo"])
        if len(v["_list"]) == n and not v["_dropRollCount"]
        and all(e["m0"]["v"]["flag"] and _drop(e)["m1"]["tag"] == 0
                for e in v["_list"])
        and (n > 1 or _drop(v["_list"][0])["m1"]["pre"]["m8"] != 65535))


def _edit(key: int, op: str, field: str, value) -> dict:
    return {"op": op, "key": key, "entry": "", "field": field, "new": value}


def _drops_of(lazies, res, key) -> list[tuple]:
    """(item, m3, rate, m5, min, max, level) of each drop."""
    out = []
    for d in map(_drop, _new(lazies, "dropsetinfo", res, key)["_list"]):
        assert d["m0"] == d["m1"]["value"] and d["m1"]["tag"] == 0
        out.append((d["m0"], *(d["m1"]["pre"][f"m{i}"] for i in range(3, 9))))
    return out


@pytest.mark.parametrize("n", [1, 3])
@pytest.mark.parametrize("level", [0, 65535])
def test_a_drop_named_in_full_goes_into_a_set_of_the_game(
        tables, lazies, n, level):
    key, held = _game_set(lazies, n)
    res = _build(tables, lazies, "dropsetinfo",
                 [_edit(key, "array_append", "list", _full(level))])
    assert not res.refused, res.refused
    got = _drops_of(lazies, res, key)
    assert [d[0] for d in got] == [*held, ITEM]
    assert got[-1] == (ITEM, 0, 1000, 0, 2, 5, 65535)
    assert all(d[-1] == 65535 for d in got)
    # a level the mod gives and the set can't hold isn't lost unsaid
    said = [x for x in res.notes if "enchant level (raw_56)" in x]
    assert len(said) == (level == 0), res.notes


@pytest.mark.parametrize("n", [1, 3])
def test_a_set_of_the_game_takes_a_list_of_drops_named_in_full(
        tables, lazies, n):
    key, _held = _game_set(lazies, n)
    res = _build(tables, lazies, "dropsetinfo", [_edit(
        key, "set", "list", [_full(65535), _full(65535, 1003828)])])
    assert not res.refused, res.refused
    assert [(d[0], d[-1]) for d in _drops_of(lazies, res, key)] == [
        (ITEM, 65535), (1003828, 65535)]


@pytest.mark.parametrize("name", ["raw_12", "raw_32"])
def test_a_0_given_over_the_games_0_changes_nothing(tables, lazies, name):
    key, _held = _game_set(lazies, 3)
    res = _build(tables, lazies, "dropsetinfo",
                 [_edit(key, "set", f"list[0].{name}", 0)])
    assert not res.refused and not res.changes, res.refused
    # another number there is still refused
    assert f"{name} can only be 0" in _why(_build(
        tables, lazies, "dropsetinfo",
        [_edit(key, "set", f"list[0].{name}", 1)]))


def test_a_number_in_a_field_of_unknown_type_is_refused_but_0(
        tables, lazies):
    """0 is the same bytes as a whole number and as a float."""
    key, _held = _game_set(lazies, 3)
    path = "_list[0].m0.v.value.v.m1.pre.m3"
    for value in (0, 0.0):
        res = _build(tables, lazies, "dropsetinfo",
                     [_edit(key, "set", path, value)])
        assert not res.refused and not res.changes, res.refused
    assert "number type is unknown" in _why(_build(
        tables, lazies, "dropsetinfo", [_edit(key, "set", path, 5)]))


LEVEL = "have the enchant level (raw_56) the mod gives"


@pytest.mark.parametrize(("n", "op", "field", "value"), [
    (1, "array_append", "list", _full(3)),
    (3, "array_append", "list", _full(3)),
    (1, "set", "list", [_full(3), _full(3, 1003828)]),
    (3, "set", "list[0].raw_56", 3),
])
def test_an_enchant_level_is_written_as_given_and_said(tables, lazies, n, op,
                                                       field, value):
    """No set of the game with more than one drop gives a level; the
    drops the mod gives none keep 65535, as the game's do."""
    key, _held = _game_set(lazies, n)
    res = _build(tables, lazies, "dropsetinfo",
                 [_edit(key, op, field, value)])
    assert not res.refused, res.refused
    got = [d[-1] for d in _drops_of(lazies, res, key)]
    want = {"array_append": [65535] * n + [3], "set": [3, 3]}[op] \
        if field == "list" else [3, 65535, 65535]
    assert got == want
    said = [x for x in res.notes if LEVEL in x]
    assert len(said) == 1 and f"{want.count(3)} drop(s) of 1 drop set(s)" \
        in said[0] and ": 3)" in said[0], res.notes


def test_a_new_set_of_two_drops_with_levels(tables, lazies):
    it = _drop_intent(lazies)
    it["patches"][2]["new"] = [_full(3), _full(0, 1003828)]
    res = _build(tables, lazies, "dropsetinfo", [it])
    assert not res.refused, res.refused
    assert [d[-1] for d in _drops_of(lazies, res, it["new_key"])] == [
        3, 65535]
    assert any(LEVEL in x for x in res.notes)


def test_an_enchant_level_with_a_roll_count_after_it(tables, lazies):
    key, _held = _game_set(lazies, 1)
    res = _build(tables, lazies, "dropsetinfo", [
        _edit(key, "set", "list[0].raw_56", 3),
        _edit(key, "set", "drop_roll_count", 1)])
    assert not res.refused, res.refused
    assert [d[-1] for d in _drops_of(lazies, res, key)] == [3]
    assert any(LEVEL in x for x in res.notes)


def test_an_enchant_level_alone_is_written_in_a_set_of_one_drop(
        tables, lazies):
    key, _held = _game_set(lazies, 1)
    res = _build(tables, lazies, "dropsetinfo",
                 [_edit(key, "set", "list[0].raw_56", 7)])
    assert not res.refused and not res.notes, (res.refused, res.notes)
    assert [d[-1] for d in _drops_of(lazies, res, key)] == [7]


def test_a_level_stays_when_another_change_adds_a_drop(tables, lazies):
    """The level fits the set as its own intent leaves it; a later drop
    makes the set one the game gives no levels, and the note says so."""
    key, _held = _game_set(lazies, 1)
    res = _build(tables, lazies, "dropsetinfo", [
        _edit(key, "set", "list[0].raw_56", 7),
        _edit(key, "array_append", "list", _full(65535))])
    assert not res.refused, res.refused
    assert [d[-1] for d in _drops_of(lazies, res, key)] == [7, 65535]
    said = [x for x in res.notes if LEVEL in x]
    assert len(said) == 1 and "1 drop(s)" in said[0] \
        and ": 7)" in said[0], res.notes


def _recipe(lazies, **over) -> dict:
    src = next(r.key for r, v in _values(lazies["multichangeinfo"])
               if len(v["_fixedMaterialDataList"]) == 1)
    mat = {"item_info": ITEM, "gimmick_info": 0, "character_info": 0,
           "count": 4, "coupon_count": 0, "enchant_level": 6}
    mat.update(over)
    coupon = {"item_info": 0, "gimmick_info": 0, "character_info": 0,
              "count": 0, "coupon_count": 1, "enchant_level": 0}
    return {"op": "clone_record", "source_key": src, "new_key": RECIPE,
            "patches": [{"path": "string_key", "new": "Test_Refine_1"},
                        {"path": "fixed_material_data_list",
                         "new": [mat, coupon]},
                        {"path": "result_drop_info_list", "new": [DROP]}]}


def test_a_recipes_materials_are_written(tables, lazies):
    res = _build(tables, lazies, "multichangeinfo", [_recipe(lazies)])
    assert not res.refused, res.refused
    v = _new(lazies, "multichangeinfo", res, RECIPE)
    assert [struct.unpack("<IIIQQH", m) for m in
            v["_fixedMaterialDataList"]] == [(ITEM, 0, 0, 4, 0, 6),
                                             (0, 0, 0, 0, 1, 0)]
    assert v["_resultDropInfoList"] == [DROP]


@pytest.mark.parametrize("name", ["gimmick_info", "character_info"])
def test_a_recipes_gimmick_or_character_is_refused(tables, lazies, name):
    res = _build(tables, lazies, "multichangeinfo",
                 [_recipe(lazies, **{name: 1000005})])
    assert f"{name} can only be 0" in _why(res)


DOCK = {
    "gimmick_info_key": 1004431, "character_key": 0, "item_key": 0,
    "attach_parent_socket_name": "Test Socket",
    "attach_child_socket_name": "",
    "docking_tag_name_hash": [77, 0, 0, 0], "docking_equip_slot_no": 65535,
    "spawn_distance_level": 4294967295, "is_item_equip_docking_gimmick": 0,
    "send_damage_to_parent": 0, "is_body_part": 0, "docking_type": 0,
    "is_summoner_team": 0, "is_player_only": 0, "player_condition": 0,
    "owner_condition": 0, "is_sync_break_parent": 0, "hit_part": 0,
    "detected_by_npc": 0, "is_bag_docking": 0, "enable_collision": 0,
    "disable_collision_with_other_gimmick": 1, "docking_slot_key": "",
    "inherit_summoner": 0, "summon_tag_name_hash": [0, 0, 0, 0],
    "animation_root_bone_name": "", "use_cool_time": 1}


def _item(lazies, *patches) -> dict:
    src = next(r.key for r, v in _values(lazies["iteminfo"])
               if not v["_dockingChildData"]["flag"])
    return {"op": "clone_record", "source_key": src, "new_key": ITEM,
            "patches": [{"path": "string_key", "new": "Test_Boot"},
                        *({"path": p, "new": v} for p, v in patches)]}


def test_an_items_triples_and_docking_block_are_written(tables, lazies):
    res = _build(tables, lazies, "iteminfo", [_item(
        lazies, ("cooltime", {"a": 100, "b": 100, "c": 100}),
        ("max_charged_useable_count", {"a": 99, "b": 99, "c": 99}),
        ("docking_child_data", DOCK))])
    assert not res.refused, res.refused
    v = _new(lazies, "iteminfo", res, ITEM)
    assert v["_cooltime"]["value"] == struct.pack("<3Q", 100, 100, 100)
    assert v["_maxChargedUseableCount"] == struct.pack("<3I", 99, 99, 99)
    b = v["_dockingChildData"]["value"]
    # the block a game item has, with the mod's three values
    game = next(x["_dockingChildData"]["value"]
                for _r, x in _values(lazies["iteminfo"])
                if x["_dockingChildData"]["flag"]
                and b"Footsteps" in x["_dockingChildData"]["value"]["m3"])
    assert (b["m0"], b["m3"], b["m5"]) == (
        1004431, b"Test Socket", struct.pack("<4I", 77, 0, 0, 0))
    assert {k: x for k, x in b.items() if k not in ("m0", "m3", "m5")} \
        == {k: x for k, x in game.items() if k not in ("m0", "m3", "m5")}


def test_a_docking_block_is_written_on_an_item_of_the_game(tables, lazies):
    key = _item(lazies)["source_key"]
    res = _build(tables, lazies, "iteminfo",
                 [_edit(key, "set", "docking_child_data", DOCK)])
    assert not res.refused, res.refused
    clone = _build(tables, lazies, "iteminfo",
                   [_item(lazies, ("docking_child_data", DOCK))])
    got = _new(lazies, "iteminfo", res, key)
    assert got["_dockingChildData"] == _new(
        lazies, "iteminfo", clone, ITEM)["_dockingChildData"]
    old = C.to_py(lazies["iteminfo"].tree(key))
    assert {k for k in old if old[k] != got[k]} == {"_dockingChildData"}


def test_a_guessed_docking_value_on_an_item_of_the_game_is_refused(
        tables, lazies):
    key = _item(lazies)["source_key"]
    assert "can only be 0, not 5" in _why(_build(
        tables, lazies, "iteminfo", [_edit(
            key, "set", "docking_child_data",
            {**DOCK, "character_key": 5})]))


@pytest.mark.parametrize(("path", "value", "says"), [
    ("cooltime", {"a": 1, "b": 2, "c": 1}, "two values"),
    ("cooltime", {"a": 1, "b": 1}, "has the parts a, b, c"),
    ("cooltime", {"a": 1, "b": 1, "c": 1, "d": 1}, "has the parts a, b, c"),
    ("docking_child_data", {**DOCK, "is_bag_docking": 1},
     "can only be 0, not 1"),
    ("docking_child_data", {**DOCK, "use_cool_time": 2},
     "can only be one of 0, 1, not 2"),
    ("docking_child_data",
     {k: v for k, v in DOCK.items() if k != "docking_equip_slot_no"},
     "all 27 of its values, and it gives 26"),
])
def test_an_items_guessed_values_are_refused(tables, lazies, path, value,
                                             says):
    res = _build(tables, lazies, "iteminfo", [_item(lazies, (path, value))])
    assert says in _why(res)


STRING = {"op": "new_record", "new_key": hashlittle(TEXT.encode(), 0xC5EDE),
          "template": {"key": hashlittle(TEXT.encode(), 0xC5EDE),
                       "is_blocked": 0, "string_key": "", "buffer": TEXT}}


def test_a_string_record_is_built_from_its_text(tables, lazies):
    res = _build(tables, lazies, "stringinfo", [STRING])
    assert not res.refused, res.refused
    assert _new(lazies, "stringinfo", res, STRING["new_key"]) == {
        "_isBlocked": 0, "_buffer": TEXT.encode()}


def _with(intent: dict, **over) -> dict:
    out = copy.deepcopy(intent)
    out["template"].update(over)
    out["template"] = {k: v for k, v in out["template"].items()
                       if v is not ...}
    return out


def test_a_value_every_string_holds_may_be_left_out(tables, lazies):
    res = _build(tables, lazies, "stringinfo",
                 [_with(STRING, is_blocked=...)])
    assert not res.refused, res.refused
    assert _new(lazies, "stringinfo", res, STRING["new_key"])[
        "_isBlocked"] == 0
    assert any("leave out" in n and "_isBlocked" in n for n in res.notes)


@pytest.mark.parametrize(("over", "says"), [
    ({"buffer": TEXT + "x"}, "is the hash of its buffer"),
    ({"buffer": ""}, "is the hash of its buffer"),
    ({"is_blocked": 1}, "_isBlocked can only be 0"),
    ({"buffer": ...}, "missing: _buffer"),
    ({"string_key": "Name"}, "name must be ''"),
    ({"key": 5}, "isn't its new_key"),
    ({"other": 5}, "no field 'other'"),
])
def test_a_string_record_that_isnt_whole_is_refused(tables, lazies, over,
                                                    says):
    assert says in _why(_build(tables, lazies, "stringinfo",
                               [_with(STRING, **over)]))


def test_a_text_with_a_broken_character_costs_only_its_own_change(
        tables, lazies):
    """Half a surrogate pair (JSON can hold one) has no UTF-8 bytes."""
    bad = "half \ud800"
    says = "broken Unicode character"
    name = _item(lazies)
    name["patches"][0]["new"] = bad
    for stem, it in (("stringinfo", _with(STRING, buffer=bad)),
                     ("stringinfo", _with(STRING, string_key=bad)),
                     ("iteminfo", name),
                     ("iteminfo", {**_item(lazies), "new_name": bad})):
        assert says in _why(_build(tables, lazies, stem, [it]))
    res = _build(tables, lazies, "stringinfo",
                 [_with(STRING, buffer=bad), STRING])
    assert [says in w for _bi, w in res.refused] == [True]
    assert _new(lazies, "stringinfo", res, STRING["new_key"])[
        "_buffer"] == TEXT.encode()


def _sub(**over) -> dict:
    out = {"name": MESH_NAME, "flag_d": 1, "flag_e": 1, "flag_f": 0,
           "flag_g_112": 255, "model_property_list": [], "flag_a": 0,
           "texture_a": "leather", "flag_b": 1, "texture_b": "cloth",
           "flag_c": 7, "texture_c": "metal",
           **{f"use_dye_grime_{k}": int(k == 7) for k in range(3, 12)}}
    out.update(over)
    return {k: v for k, v in out.items() if v is not ...}


DYE = {"op": "new_record", "new_key": hashlittle(MESH.encode(), 0xC5EDE),
       "template": {"key": hashlittle(MESH.encode(), 0xC5EDE),
                    "is_blocked": 0, "string_key": MESH_NAME,
                    "mesh_file_name": MESH, "sub_mesh_list": [_sub()]}}


def test_a_dye_slot_record_is_built_from_its_fields(tables, lazies):
    res = _build(tables, lazies, "partprefabdyeslotinfo", [DYE])
    assert not res.refused, res.refused
    assert _new(lazies, "partprefabdyeslotinfo", res, DYE["new_key"]) == {
        "_isBlocked": 0, "_meshFileName": MESH.encode(),
        "_subMeshList": [{
            "m0": MESH_NAME.encode(), "m1": bytes([0, 1, 7]),
            "m2": b"leather", "m3": b"cloth", "m4": b"metal",
            "m5": bytes([1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 255]),
            "m6": []}]}
    # what the data can't confirm is said
    assert any("can't confirm which letter is which" in n
               for n in res.notes), res.notes


@pytest.mark.parametrize("name", ["", ...])
def test_a_dye_slot_record_without_a_name_gets_its_mesh_files(tables, lazies,
                                                              name):
    """Newer exports give ``"string_key": ""``: the game's records are all
    called what their mesh file is."""
    whole = _build(tables, lazies, "partprefabdyeslotinfo", [DYE])
    res = _build(tables, lazies, "partprefabdyeslotinfo",
                 [_with(DYE, string_key=name)])
    assert not res.refused, res.refused
    assert (res.new_body, res.new_header) == (
        whole.new_body, whole.new_header)
    assert any("give no name" in n and MESH_NAME in n for n in res.notes)
    # the log of the change names it, so a build again does the same
    log = [op for ops in res.ops.values() for op in ops]
    assert MESH_NAME in repr(log)


@pytest.mark.parametrize(("over", "says"), [
    ({"mesh_file_name": MESH + "x"}, "is the hash of its meshFileName"),
    ({"string_key": "", "mesh_file_name": MESH + "x"},
     "is the hash of its meshFileName"),
    ({"string_key": "", "mesh_file_name": ...}, "missing: _meshFileName"),
    ({"string_key": "other", "mesh_file_name": "a/other_mesh.pac"},
     "is the hash of its meshFileName"),
    ({"sub_mesh_list": [_sub(flag_a=40)]}, "flag_a can only be one of 0"),
    ({"sub_mesh_list": [_sub(flag_g_112=0)]}, "flag_g_112 can only be 255"),
    ({"sub_mesh_list": [_sub(use_dye_grime_5=2)]},
     "use_dye_grime_5 can only be one of 0, 1"),
    ({"sub_mesh_list": [_sub(use_dye_grime_5=...)]}, "a part of m5"),
    ({"sub_mesh_list": [_sub(texture_b=...)]}, "missing: m3"),
])
def test_a_dye_slot_record_that_isnt_whole_is_refused(tables, lazies, over,
                                                      says):
    assert says in _why(_build(tables, lazies, "partprefabdyeslotinfo",
                               [_with(DYE, **over)]))


def _logged(tables, res):
    """The table built again from the log of ``res``, in the order of the
    changes, as the runtime route does."""
    log = sorted((op for c in res.changes for op in c.get(E.OPS_KEY) or ()),
                 key=lambda op: op["seq"])
    return E.build_table_207(
        "partprefabdyeslotinfo.pabgb", *tables["partprefabdyeslotinfo"], [
            E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                          E.intent_from_json(op["intent"])) for op in log])


@pytest.mark.parametrize(("over", "says"), [
    ({"string_key": "other"}, "give another name than the one"),
    ({"key": 5}, "were written under the right key instead"),
])
def test_a_dye_slot_record_with_a_wrong_name_or_key_is_put_right(
        tables, lazies, over, says):
    """The mesh file and one of the two agree, so the other is known."""
    whole = _build(tables, lazies, "partprefabdyeslotinfo", [DYE])
    it = {**_with(DYE, **over), "new_key": over.get("key", DYE["new_key"])}
    res = _build(tables, lazies, "partprefabdyeslotinfo", [it])
    assert not res.refused, res.refused
    assert (res.new_body, res.new_header) == (
        whole.new_body, whole.new_header)
    assert any(says in n and MESH_NAME in n for n in res.notes), res.notes
    again = _logged(tables, res)
    assert (again.new_body, again.new_header) == (
        whole.new_body, whole.new_header)


def _dye_copy(lazies, key: int, name: str | None, mesh: str = MESH) -> dict:
    src = lazies["partprefabdyeslotinfo"].table.records[0].key
    return {"op": "clone_record", "source_key": src, "new_key": key,
            "patches": [*([{"path": "string_key", "new": name}]
                          if name else []),
                        {"path": "mesh_file_name", "new": mesh}]}


def test_a_copy_of_a_dye_slot_record_is_named_by_its_mesh(tables, lazies):
    stem, key = "partprefabdyeslotinfo", DYE["new_key"]
    good = _build(tables, lazies, stem, [_dye_copy(lazies, key, MESH_NAME)])
    assert not good.refused and not good.notes, (good.refused, good.notes)
    taken = lazies[stem].table.records[5].name.decode()
    for k, name, says in ((key, taken, "give another name"),
                          (key, None, "give no name"),
                          (5, MESH_NAME, "under the right key")):
        res = _build(tables, lazies, stem, [_dye_copy(lazies, k, name)])
        assert not res.refused, res.refused
        assert res.new_body == good.new_body
        assert any(says in n and MESH_NAME in n for n in res.notes)
        assert _logged(tables, res).new_body == good.new_body
    why = _why(_build(tables, lazies, stem, [_dye_copy(lazies, 5, "other")]))
    assert "is the hash of its meshFileName" in why


def test_a_dye_copy_keeps_its_name_where_its_meshs_is_taken(tables, lazies):
    """A mesh file with the name of one of the game's, in another folder:
    no two records share a name, so the copy keeps its own."""
    stem = "partprefabdyeslotinfo"
    taken = lazies[stem].table.records[5].name.decode()
    mesh = f"character/model/other/{taken}.pac"
    key = hashlittle(mesh.encode(), 0xC5EDE)
    res = _build(tables, lazies, stem, [_dye_copy(lazies, key, "own", mesh)])
    assert not res.refused and not res.notes, (res.refused, res.notes)
    assert res.added == {key}
    assert _logged(tables, res).new_body == res.new_body


def _mesh_key(mesh: str) -> int:
    return hashlittle(mesh.encode(), 0xC5EDE)


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("first", ["renamed", "refused"])
def test_a_dye_record_that_keeps_its_name_keeps_it_from_the_log(
        tables, lazies, first, whole):
    """What made a record keep its name (one that asked for it and was
    refused, or was put right itself) isn't in the op log, and the table
    built again from the log has to be the same all the same."""
    stem = "partprefabdyeslotinfo"
    mesh = "zz/b/zz_q.pac"
    key = _mesh_key(mesh)
    if first == "renamed":
        asked = _dye_copy(lazies, _mesh_key("zz/a/zz_p.pac"), "zz_q",
                          "zz/a/zz_p.pac")
    else:
        asked = {**_dye_copy(lazies, _mesh_key("zz/a/zz_q.pac"), "zz_q",
                             "zz/a/zz_q.pac"), "source_key": 99}
    kept = {"op": "new_record", "new_key": key, "template": {
        **DYE["template"], "key": key, "string_key": "own",
        "mesh_file_name": mesh}} if whole else \
        _dye_copy(lazies, key, "own", mesh)
    res = _build(tables, lazies, stem, [asked, kept])
    assert len(res.refused) == (first == "refused"), res.refused
    log = [op["intent"] for op in sorted(
        (op for ops in res.ops.values() for op in ops),
        key=lambda op: op["seq"])]
    assert [E.OWN_NAME_KEY in (it.get("clone") or {}) for it in log] == [
        False, True][-len(log):]
    again = _logged(tables, res)
    assert not again.refused, again.refused
    assert (again.new_body, again.new_header) == (
        res.new_body, res.new_header)


def test_a_mod_cant_say_that_a_dye_record_keeps_its_name(tables, lazies):
    it = {**_dye_copy(lazies, DYE["new_key"], "own"), E.OWN_NAME_KEY: True}
    res = _build(tables, lazies, "partprefabdyeslotinfo", [it])
    assert any("give another name" in n for n in res.notes), res.notes


def test_a_refused_dye_copys_changes_stay_off_the_games_record(
        tables, lazies):
    """A copy under a wrong key with a mesh file of the game's: the add is
    refused, and so is what the mod wrote for it."""
    stem = "partprefabdyeslotinfo"
    rec = lazies[stem].table.records[5]
    mesh = lazies[stem].table.tree(rec.key).child("_meshFileName")
    res = _build(tables, lazies, stem, [
        _dye_copy(lazies, 5, rec.name.decode(), mesh.value.decode()),
        {"op": "set", "entry": "", "key": 5, "field": "is_blocked",
         "new": 1}])
    assert len(res.refused) == 2, res.refused
    assert not res.touched and not res.added


def test_a_change_to_a_dye_record_follows_its_key(tables, lazies):
    stem = "partprefabdyeslotinfo"
    res = _build(tables, lazies, stem, [
        _dye_copy(lazies, 5, MESH_NAME),
        {"op": "set", "entry": MESH_NAME, "key": 5, "field": "is_blocked",
         "new": 1}])
    assert not res.refused, res.refused
    assert _new(lazies, stem, res, DYE["new_key"])["_isBlocked"] == 1
    # and so does a copy of it
    other = MESH.replace(MESH_NAME, "other_mesh")
    copy2 = {**_dye_copy(lazies, hashlittle(other.encode(), 0xC5EDE),
                         "other_mesh", other), "source_key": 5}
    res = _build(tables, lazies, stem, [
        _dye_copy(lazies, 5, MESH_NAME), copy2])
    assert not res.refused, res.refused
    assert len(res.added) == 2


def test_a_record_that_leaves_fields_out_names_them(tables, lazies):
    res = _build(tables, lazies, "npcinfo", [
        {"op": "new_record", "new_key": 299900102,
         "template": {"key": 299900102, "string_key": "X"}}])
    why = _why(res)
    assert "missing: " in why and "_dyeColorGroupDataList" in why


def _row(raw_g) -> dict:
    return {"op": "array_append", "key": 3101, "entry": "Store_Her_General",
            "field": "stock_data_list", "value": {
                "lookup_a": 3101, "raw_a": 1000000, "raw_b": 1000000,
                "raw_c": 1, "flag_a": 1, "flag_b": 0, "flag_c": 1,
                "sub_data": None, "effect_list": [],
                "value": {"raw_q": ITEM, "disc": 0, "raw_e": 1,
                          "raw_g": raw_g,
                          "payload": {"type": "Disc0", "body": ITEM}}}}


def test_a_shop_row_with_raw_g_0_is_written_with_65535_and_says_so(
        tables, lazies):
    res = _build(tables, lazies, "storeinfo", [_row(0)])
    assert not res.refused, res.refused
    lz = lazies["storeinfo"]
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table="storeinfo")
    rows = [r["m12"]["v"]["value"]["v"] for r in
            C.to_py(t2.tree(3101))["_stockDataList"]]
    assert [r["m1"]["pre"]["m8"] for r in rows if r["m0"] == ITEM] == [65535]
    said = [n for n in res.notes if "raw_g 0" in n]
    assert len(said) == 1 and "65535 instead" in said[0] \
        and str(ITEM) in said[0], res.notes


@pytest.mark.parametrize("raw_g", [1, 65534, False, "0"])
def test_a_shop_row_with_another_raw_g_is_refused(tables, lazies, raw_g):
    assert "value.raw_g must be 65535" in _why(
        _build(tables, lazies, "storeinfo", [_row(raw_g)]))


def test_a_shop_row_with_65535_has_no_note(tables, lazies):
    res = _build(tables, lazies, "storeinfo", [_row(65535)])
    assert not res.refused, res.refused
    assert not any("raw_g" in n for n in res.notes), res.notes
