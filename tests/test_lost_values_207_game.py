"""When two mods change one list or one object, the mod whose values go
is named, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import sys

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import lost_changes_207 as L

from .test_character_names_207_game import field, leaves, one
from .test_condition_tree_207_game import KLIFF_MASK, either, equip
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, built, children, lazies

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STEM, KEY, AT = "interactioninfo", 1000350, "child_interaction_info_list"
A, B = 1000351, 1000001
DROPS, ITEMS = 175501, (700001, 740001, 30041)
SET, OWN = 175016, (1000952, 1000644, 1000454, 610004)


def now() -> list[int]:
    return children(lazies(STEM)[0], KEY)


def op(name: str, **kw) -> dict:
    return {"op": name, "key": KEY, "field": AT, **kw}


def losses(res) -> list[str]:
    return [n for n in res.notes if "is lost" in n]


def after(stem: str, res, key: int, name: str):
    return leaves(field(built(stem, res), key, name))


def test_a_list_given_whole_says_whose_element_goes():
    """The lower mod adds an element, the higher one gives the whole list
    without it."""
    here = now()
    for added in (op("list_append", new=A), op("list_union", new=[A]),
                  op("list_insert", index=0, new=A),
                  op("set", new=[*here, A])):
        res = build(STEM, [added], [op("set", new=[*here, B])])
        assert not res.refused, res.refused
        assert after(STEM, res, KEY, "_childInteractionInfoList") == \
            [*here, B]
        said, = losses(res)
        assert said.startswith("'mod 2' and 'mod 1' both change ")
        assert "of 1 record(s) (" in said
        assert "at least part of what 'mod 1' changes there is lost" in said


def test_a_list_that_keeps_the_element_loses_nothing():
    here = now()
    for higher in (op("set", new=[*here, A, B]), op("list_append", new=B),
                   op("list_union", new=[A, B])):
        res = build(STEM, [op("list_append", new=A)], [higher])
        assert not res.refused, res.refused
        assert after(STEM, res, KEY, "_childInteractionInfoList") == \
            [*here, A, B]
        assert not losses(res), res.notes


def test_a_mods_own_list_is_no_loss():
    """One mod that adds an element and then gives the whole list knows
    what it does, whatever other records other mods change."""
    here = now()
    other = next(r.key for r in lazies(STEM)[0].table.records
                 if r.key != KEY)
    res = build(STEM, [op("list_append", new=A), op("set", new=here)],
                [{**op("list_append", new=A), "key": other}])
    assert not losses(res), res.notes


def test_an_element_put_back_or_taken_out():
    """What the lower mod took out is in the higher one's list again, and
    the other way round."""
    here = now()
    res = build(STEM, [op("list_remove", index=0)],
                [op("set", new=[*here, B])])
    assert not res.refused, res.refused
    said, = losses(res)
    assert "'mod 1'" in said
    # both take it out: they agree
    res = build(STEM, [op("list_remove", index=0)],
                [op("set", new=[*here[1:], B])])
    assert not losses(res), res.notes


def test_what_a_mod_puts_back_itself_is_no_loss():
    """What counts is what the list holds in the end: two copies of one mod
    that gives the list whole and then adds to it lose nothing, nor does a
    mod whose element the other takes out and puts back."""
    here, add = now(), op("list_append", new=A)
    whole = [op("set", new=here), add]
    first = one(8502, "prefab_data_list", [prefab()])
    scale = one(8502, "prefab_data_list[0].scale", [2.0, 2.0, 2.0])
    for stem, lower, higher in (
            (STEM, whole, whole), (STEM, [add], whole),
            (STEM, [add], [op("set", new=[]), op("set", new=[*here, A])]),
            (STEM, [add, op("set", new=here)], [add]),
            ("iteminfo", [first, scale], [first, scale])):
        res = build(stem, lower, higher)
        assert not res.refused, res.refused
        assert not losses(res), res.notes


def test_part_of_what_a_mod_changes():
    here = now()
    res = build(STEM, [op("list_union", new=[A, B])],
                [op("set", new=[*here, B])])
    said, = losses(res)
    assert "at least part of what 'mod 1' changes there is lost" in said


def groups(table, key: int) -> list[int]:
    return leaves(field(table, key, "_itemGroupInfoList"))


def test_two_mods_that_each_leave_out_another_element():
    """Both give the whole list: the higher one's has what the lower one
    took out."""
    had = groups(lazies("iteminfo")[0].table, 2200)
    f = "item_group_info_list"
    for higher, lost in ([had[0], *had[2:]], 1), (had, 1), (had[2:], 0):
        res = build("iteminfo", [one(2200, f, had[1:])],
                    [one(2200, f, higher)])
        assert not res.refused, res.refused
        assert len(losses(res)) == lost, res.notes


def test_many_records_are_one_message():
    """However many records two mods both change, each two mods and field
    get one message, and the others stay in sight."""
    lz = lazies("iteminfo")[0]
    f = "item_group_info_list"
    # the game's lists hold what the higher mod leaves in
    keys = [r.key for r in list(lz.table.records)[:80]
            if {17157, 17159} < {*groups(lz.table, r.key)}][:40]
    assert len(keys) == 40
    res = build("iteminfo", [one(k, f, [17157]) for k in keys],
                [one(k, f, [17159]) for k in keys])
    assert not res.refused, res.refused
    said, = losses(res)
    assert "_itemGroupInfoList of 40 record(s) (" in said
    assert " and 37 more)" in said


def prefab(**kw) -> dict:
    return {"scale": [1.0, 1.0, 1.0], "prefab_names": [818953538],
            "animation_path_list": [], "equip_slot_list": [],
            "tribe_gender_list": [],
            "docking_prefab_switch_name": 3938836851,
            "use_gimmick_prefab": 0, "is_craft_material": 0,
            "prefab_data_type": 3, **kw}


def test_a_value_in_a_list_given_whole():
    """The lower mod changes one value of an element, the higher one gives
    the elements with another value, or with the same."""
    f = "prefab_data_list"
    first = one(8502, f, [prefab()])
    lower = one(8502, f"{f}[0].scale", [2.0, 2.0, 2.0])
    for scale, lost in ([1.5, 1.5, 1.5], 1), ([2.0, 2.0, 2.0], 0):
        res = build("iteminfo", [first, lower],
                    [one(8502, f, [prefab(scale=scale)])])
        assert not res.refused, res.refused
        said = [n for n in res.notes if n.startswith("'mod 2'")
                and "'mod 1'" in n]
        assert len(said) == lost, res.notes


def sharp(**kw) -> dict:
    return {"max_sharpness": 40, "craft_tool_info": 40001, "stat_data": {
        "max_stat_list": [], "regen_stat_list": [],
        "stat_list_static": [{"stat": 1000003, "change_mb": 2500}],
        "stat_list_static_level": []}, **kw}


def test_an_object_given_whole():
    """The higher mod's object has another number than the lower one's."""
    lz = lazies("iteminfo")[0]
    key = next(r.key for r in lz.table.records
               if field(lz.table, r.key, "_sharpnessData")["flag"])
    f = "sharpness_data"
    for lower in one(key, f, sharp(max_sharpness=44)), one(
            key, f"{f}.max_sharpness", 44):
        for number, lost in (40, 1), (44, 0):
            res = build("iteminfo", [lower],
                        [one(key, f, sharp(max_sharpness=number))])
            assert not res.refused, res.refused
            said = [n for n in res.notes if n.startswith("'mod 2'")
                    and "'mod 1'" in n]
            assert len(said) == lost, res.notes


def test_a_part_that_is_emptied():
    """The higher mod takes out the whole part the lower one changed."""
    lz = lazies("iteminfo")[0]
    key = next(r.key for r in lz.table.records
               if field(lz.table, r.key, "_sharpnessData")["flag"])
    res = build("iteminfo", [one(key, "sharpness_data.max_sharpness", 44)],
                [one(key, "sharpness_data", None)])
    assert not res.refused, res.refused
    said, = losses(res)
    assert "'mod 1'" in said


def test_a_record_only_the_dlc_has():
    """The DLC's copy is judged the same way, and the message names it."""
    base, dlc = lazies(STEM)
    key = next(r.key for r in dlc.table.records
               if not base.table.has(r.key))
    here = children(dlc, key)
    add = {**op("list_append", new=A), "key": key}
    res = build(STEM, [add], [{**op("set", new=[*here, B]), "key": key}])
    assert not res.refused, res.refused
    said, = losses(res)
    assert f"of 1 record(s) of {dlc.stem} (" in said
    assert "at least part of what 'mod 1' changes there is lost" in said
    whole = [{**op("set", new=here), "key": key}, add]
    for lower in whole, [add]:
        res = build(STEM, lower, whole)
        assert not res.refused, res.refused
        assert not losses(res), res.notes


def test_a_loss_in_both_tables_is_told_once():
    """A record the DLC's copy holds too: one message, not one for each."""
    res = build(STEM, [op("set", field=AT + "[*]", new=A)],
                [op("set", new=[*now(), B])])
    assert not res.refused, res.refused
    assert len(losses(res)) == 1, res.notes


def test_three_mods_and_the_order():
    """Each mod whose element goes is named, and the mod that keeps its
    own element isn't."""
    here = now()
    res = build(STEM, [op("list_append", new=A)], [op("list_append", new=B)],
                [op("set", new=[*here, B])])
    said, = losses(res)
    assert "'mod 1'" in said and "'mod 2'" not in said
    res = build(STEM, [op("set", new=[*here, B])], [op("list_append", new=A)])
    assert after(STEM, res, KEY, "_childInteractionInfoList") == [*here, B, A]
    assert not losses(res), res.notes


def test_two_parts_of_one_value_override_nothing():
    stem, name = "buffinfo", "_buffDataList"
    lz = lazies(stem)[0]
    key, j = next((r.key, j) for r in lz.table.records
                  for j, e in enumerate(leaves(field(lz.table, r.key, name)))
                  if e["m1"]["value"]["tag"] == 12)
    f = f"buff_data_list[{j}].data.variant.body."
    res = build(stem, [one(key, f + "f00", 1000037)],
                [one(key, f + "f01", -12345)])
    assert not res.refused, res.refused
    assert not [n for n in res.notes if "'mod 1'" in n], res.notes


def scales(*xs: float) -> list[dict]:
    """Pyeonjeon_Arrow's two prefabs, each with a scale."""
    return [prefab(scale=[x] * 3, prefab_names=[n], prefab_data_type=t)
            for x, n, t in zip(xs, (2206749818, 675919462), (0, 3),
                               strict=True)]


def test_each_mod_that_takes_a_part_away_is_named():
    """One mod's two elements go to two others: a message for each."""
    here = now()
    res = build(STEM, [op("set", new=[*here, A, B])],
                [op("set", new=[*here, B])], [op("set", new=here)])
    assert not res.refused, res.refused
    said = [n for n in losses(res) if "and 'mod 1' both" in n]
    assert len(said) == 2, res.notes
    for who in "'mod 2'", "'mod 3'":
        n, = (n for n in said if n.startswith(who))
        assert "at least part of what 'mod 1' changes there is lost" in n


def test_a_value_told_already_hides_no_other():
    """A higher mod changes one value, which has a note of its own, and
    the same or another mod gives the whole list with another value where
    the lower mod changed a second one."""
    f = "prefab_data_list"
    lower = [one(2200, f"{f}[{i}].scale", [2.0] * 3) for i in (0, 1)]
    first, whole = one(2200, f"{f}[0].scale", [3.0] * 3), \
        one(2200, f, scales(3, 4))
    for higher, who in ([[first], [whole]], 3), ([[first, whole]], 2):
        res = build("iteminfo", lower, *higher)
        assert not res.refused, res.refused
        said = [n for n in losses(res) if "'mod 1'" in n]
        assert len(said) == 1 and said[0].startswith(f"'mod {who}'"), res.notes
        assert "part of what 'mod 1'" in said[0]
        assert len([n for n in res.notes if "overrides 'mod 1'" in n]) == 1
    # only the value that is told
    res = build("iteminfo", lower[:1], [first])
    assert not losses(res), res.notes


def test_a_condition_is_told_once():
    res = build(STEM, *([one(1000034, "cond_data_list[3].cond_a.tree",
                             either(equip(KLIFF_MASK), equip(n)))]
                        for n in (7, 8)))
    assert not res.refused, res.refused
    assert len([n for n in res.notes if "'mod 1'" in n]) == 1, res.notes
    assert not losses(res), res.notes


def drop(item: int, **kw) -> dict:
    return {"item_key": item, "rates": 1000, "min_value": 1,
            "max_value": 1, **kw}


def test_an_element_that_is_back_with_other_values():
    """The game's drop the lower mod took out is in the higher one's list,
    with another rate."""
    res = build("dropsetinfo", [
        {"op": "list_remove", "key": DROPS, "field": "drops", "index": 0}],
        [one(DROPS, "drops", [drop(i) for i in ITEMS])])
    assert not res.refused, res.refused
    said, = losses(res)
    assert "at least part of what 'mod 1' changes there is lost" in said


def test_adding_to_a_number_loses_no_value_but_its_own():
    """The higher mod adds to one drop's number: the lower mod's value of
    that drop is in the sum, the one of another drop is lost."""
    lower = [one(DROPS, f"drops[{i}].max_value", 7) for i in (0, 1)]
    whole = one(DROPS, "drops", [drop(i) for i in ITEMS])

    def add(i: int) -> dict:
        return {"op": "add", "key": DROPS, "field": f"drops[{i}].max_value",
                "new": 1}
    res = build("dropsetinfo", lower, [whole, add(2)])
    assert not res.refused, res.refused
    said, = losses(res)
    assert "'mod 1'" in said
    res = build("dropsetinfo", lower, [add(0)])
    assert not res.refused, res.refused
    assert not losses(res), res.notes


def test_a_third_order():
    """The lower mod reverses a list, the higher one gives a third order."""
    lz = lazies("itemgroupinfo")[0]
    key, (a, b, c) = next(
        (r.key, had) for r in lz.table.records
        if len(had := leaves(field(lz.table, r.key, "_itemInfoList"))) == 3)
    f = "item_info_list"
    for higher, lost in ([b, a, c], "part of what"), ([a, b, c], "part of what"), (
            [c, b, a], None):
        res = build("itemgroupinfo", [one(key, f, [c, b, a])],
                    [one(key, f, higher)])
        assert not res.refused, res.refused
        said = losses(res)
        assert len(said) == (lost is not None), res.notes
        assert lost is None or lost in said[0]


def test_many_mods():
    """Every mod gives the list whole: each one's is lost to the next."""
    here = now()
    res = build(STEM, *([op("set", new=[*here, n])]
                        for n in range(1000002, 1000014)))
    assert not res.refused, res.refused
    said = losses(res)
    assert len(said) == 11, res.notes
    for i in range(1, 12):
        assert any(n.startswith(f"'mod {i + 1}' and 'mod {i}' both")
                   for n in said)


@pytest.mark.parametrize("lower, higher", [
    ("item_key", "rates"), ("rates", "item_key")])
def test_an_item_swapped_beside_another_change(lower, higher):
    """One mod puts another item in a drop, one changes its rate: both are
    in the table, so nothing is lost, whatever is added behind it."""
    new = {"item_key": 700001, "rates": 777}
    for more in [], [{**op("list_append", new=drop(30041)), "key": SET,
                      "field": "drops"}]:
        res = build("dropsetinfo",
                    [one(SET, f"drops[0].{lower}", new[lower])],
                    [one(SET, f"drops[0].{higher}", new[higher]), *more])
        assert not res.refused, res.refused
        assert not losses(res), res.notes


def test_an_item_both_mods_swap_is_told_once():
    """The game holds the item of a drop twice; it is one change."""
    res = build("dropsetinfo", *([one(SET, "drops[0].item_key", i)]
                                 for i in (700001, 740001)))
    assert not res.refused, res.refused
    assert not losses(res), res.notes
    assert len([n for n in res.notes if "overrides 'mod 1'" in n]) == 1


@pytest.mark.parametrize("most", [5, 6])
def test_another_item_in_the_place_of_one(most):
    """The higher mod's list has other items; that one of them holds the
    number the lower mod gave the item before it keeps nothing."""
    other = [drop(i, max_value=most)
             for i in (700001, 740001, 30041, 1)]
    res = build("dropsetinfo", [one(SET, "drops[1].max_value", 5)],
                [one(SET, "drops", other)])
    assert not res.refused, res.refused
    assert len(losses(res)) == 1, res.notes


@pytest.mark.parametrize("a, b", [(0.5, 2.0), (1.5, 6.0), (0.5, 3.0)])
def test_numbers_with_bytes_in_common(a, b):
    res = build("iteminfo", [one(2200, "prefab_data_list[0].scale", [a] * 3)],
                [one(2200, "prefab_data_list", scales(b, 1.0))])
    assert not res.refused, res.refused
    assert len(losses(res)) == 1, res.notes


def test_adding_to_one_number_explains_no_other():
    """7 to 8 is the higher mod's sum in one drop, its own value in the
    other."""
    res = build("dropsetinfo",
                [one(SET, f"drops[{i}].max_value", 7) for i in (0, 1)],
                [one(SET, "drops", [
                    drop(i, max_value=7 + (n == 1))
                    for n, i in enumerate(OWN)]),
                 {"op": "add", "key": SET, "field": "drops[0].max_value",
                  "new": 1}])
    assert not res.refused, res.refused
    assert len([n for n in losses(res) if "'mod 1'" in n]) == 1, res.notes


def test_two_sides_of_a_condition():
    """The mod between changed the other side: it took nothing."""
    f = "cond_data_list[3].cond_a.tree"
    res = build(STEM, [one(1000034, f + ".left", equip(KLIFF_MASK))],
                [one(1000034, f + ".right", equip(7))],
                [one(1000034, f + ".left", equip(KLIFF_MASK))])
    assert not losses(res), res.notes


def test_a_record_a_higher_mod_adds():
    """The changes to it come after its add, so the lower mod's stay, and
    the message says why."""
    new = 1990001
    res = build(STEM, [one(new, "interaction_type", 3)], [
        {"op": "clone_record", "source_key": KEY, "new_key": new,
         "patches": [{"path": "string_key", "new": "My_New"},
                     {"path": "interaction_type", "new": 2}]}])
    assert not res.refused, res.refused
    said, = losses(res)
    assert said.startswith("'mod 1' and 'mod 2' both change ")
    assert "'mod 2' adds, and 'mod 1' changes, the record" in said
    assert "priority" not in said


@pytest.mark.parametrize("taker", [3, 4, 13])
def test_the_right_one_of_many_mods(taker):
    """Whichever of 13 later mods leaves the element out is named."""
    here = now()
    later = [[op("set", new=[*here, *([A] if n < taker else []),
                             1000002 + n])] for n in range(2, 15)]
    res = build(STEM, [op("list_append", new=A)], *later)
    assert not res.refused, res.refused
    said, = (n for n in losses(res) if "and 'mod 1' both" in n)
    assert said.startswith(f"'mod {taker}' ")


@pytest.mark.parametrize("f, i, new", [
    ("_elementalMaterialInfoList.v", 0, 1964818886470615700),
    ("_characterFriendlyItemDataList.v.v", 2, {
        "m0": "00000000ae42", "m1": [],
        "m2": "0000000005000000000000000300000000000000"}),
    ("_characterFriendlyItemDataList.v.v", 4, {
        "m0": "00000000ae42", "m1": [],
        "m2": "0000000014000000000000000600000000000000"})])
def test_another_element_that_names_the_same(f, i, new):
    """The element the lower mod took out stays out; the one the higher
    mod adds only has a reference in common with it."""
    at = {"key": 1000619, "field": f}
    res = build("characterinfo", [{"op": "list_remove", "index": i, **at}],
                [{"op": "list_append", "new": new, **at}])
    assert not res.refused, res.refused
    assert not losses(res), res.notes


@pytest.mark.parametrize("where, name", [
    (L, "compare"), (L, "tokens"), (L, "note"), (E._Run, "record_key")])
def test_an_error_in_the_messages_costs_no_mod(monkeypatch, where, name):
    """The tables are the same when what is lost can't be worked out."""
    here = now()
    mods = ([op("list_append", new=A)], [op("set", new=[*here, B])])
    want = after(STEM, build(STEM, *mods), KEY, "_childInteractionInfoList")
    real = getattr(where, name)

    def fails(*args, **kw):
        if name != "record_key" or sys._getframe(1).f_code.co_name == "share":
            raise ValueError("boom")
        return real(*args, **kw)
    monkeypatch.setattr(where, name, fails)
    res = build(STEM, *mods)
    assert not res.refused, res.refused
    assert after(STEM, res, KEY, "_childInteractionInfoList") == want
    assert not losses(res)
