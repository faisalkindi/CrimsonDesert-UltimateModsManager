"""characterinfo and sublevelinfo in DMM's names, on a real game 2.07.0x:
experience, equipment, rewards, trust lists and the two looks.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import struct

import pytest

from cdumm import i18n
from cdumm.engine import table_codec_206 as C

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, built, lazies, replayed, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

NO_TEXT = 3938836851
CHARS = "characterinfo"
#: every language of the app but English
LANGS = sorted(code for code, _name in i18n.available_languages()
               if code != "en")


def field(t, key: int, name: str):
    return C.to_py(t.tree(key))[name]


def leaves(v) -> list:
    """A field's elements, whatever one-member wrappers it has."""
    while isinstance(v, dict) and set(v) == {"v"}:
        v = v["v"]
    return v


def both(name: str, stem: str = CHARS, most: int = 20) -> list[int]:
    """Records with something in the list ``name`` and the same bytes of it
    in the DLC's copy."""
    base, dlc = lazies(stem)
    i = base.field_names().index(name)
    out = []
    for r in base.table.records:
        if not dlc.table.has(r.key):
            continue
        f = base.table.vanilla_field(r, i)
        got = C.to_py(f)
        if leaves(got) and f.encode() == dlc.table.vanilla_field(
                dlc.table.record(r.key), i).encode():
            out.append(r.key)
            if len(out) == most:
                break
    assert out
    return out


def one(key: int, path: str, new, **kw) -> dict:
    return {"op": "set", "key": key, "field": path, "new": new, **kw}


def ok(stem: str, *mods, **kw):
    """The base table and the DLC's copy with ``mods`` on them."""
    res = build(stem, *mods, **kw)
    assert not res.refused, res.refused
    dlc, _touched = replayed(stem, res)
    return built(stem, res), dlc.table


def why(stem: str, *mods, **kw) -> str:
    res = build(stem, *mods, **kw)
    assert res.refused
    return res.refused[0][1]


def texts():
    keys = {e.key for stem in ("stringinfo", "stringinfo.dlc_01")
            for e in C.parse_header_206(*reversed(table(stem))).entries}
    return keys, lambda stem, k: stem != "stringinfo" or k in keys


# ── experience ──────────────────────────────────────────────────────────

def test_the_three_experiences_of_a_level():
    base, dlc = lazies("sublevelinfo")
    key = next(r.key for r in base.table.records if dlc.table.has(r.key)
               and any(field(base.table, r.key, "_exp")))
    old = {id(t): field(t, key, "_exp") for t in (base.table, dlc.table)}
    for t, was in zip(ok("sublevelinfo", [one(key, "exp_a", 11)],
                         [one(key, "exp_c", 1 << 40)]), old.values(),
                      strict=True):
        got = field(t, key, "_exp")
        assert struct.unpack_from("<3Q", got) == (
            11, struct.unpack_from("<Q", was, 8)[0], 1 << 40)
        assert got[24:] == was[24:]


def test_the_experience_of_a_characters_level():
    key = both("_characterLevelDataList")[0]
    base, _dlc = lazies(CHARS)
    was = leaves(field(base.table, key, "_characterLevelDataList"))[0]["m0"]
    for t in ok(CHARS, [one(
            key, "character_level_data_list[0].experience", 12345)]):
        got = leaves(field(t, key, "_characterLevelDataList"))[0]["m0"]
        assert got[4:12] == struct.pack("<Q", 12345)
        assert got[:4] + got[12:] == was[:4] + was[12:]


def test_the_experience_of_a_level_the_dlc_has_otherwise():
    """307 levels, the heroes' among them, have other bytes in the DLC's
    copy, and are the same level all the same."""
    name = "_characterLevelDataList"
    base, dlc = (lz.table for lz in lazies(CHARS))
    for key in (1, 4, 6):
        was = [leaves(field(t, key, name)) for t in (base, dlc)]
        assert was[0][0] != was[1][0]
        n = len(was[0]) - 1         # the last level goes to the last too
        for t, old in zip(ok(CHARS, [
                one(key, f"character_level_data_list[{i}].experience", 9 + i)
                for i in (0, n)]), was, strict=True):
            got = leaves(field(t, key, name))
            for i in (0, n):
                m0 = old[i]["m0"]
                assert got[i] == {**old[i], "m0": m0[:4] + struct.pack(
                    "<Q", 9 + i) + m0[12:]}
            assert got[1:n] == old[1:n]


# ── equipment and rewards ───────────────────────────────────────────────

def test_an_equipment_is_an_item_or_a_drop_set_and_seven_rates():
    items = {e.key for e in C.parse_header_206(
        *reversed(table("iteminfo"))).entries}
    never = n = 0
    for lz in lazies(CHARS):
        i = lz.field_names().index("_equipItemInfoList")
        for r in lz.table.records:
            for e in leaves(C.to_py(lz.table.vanilla_field(r, i))):
                item, drops, *rates = struct.unpack("<2I7q", e)
                n += 1
                assert not (item and drops)
                assert (rates[0] == 0) == (rates[1] == 0)
                assert rates[0] <= rates[1]
                never += rates[0] == 0
                assert lz.stem != CHARS or not item or item in items
    assert n > 9000 and never > 2000


def test_equipment_that_never_drops():
    base, _dlc = lazies(CHARS)
    key, i = next(
        (k, i) for k in both("_equipItemInfoList") for i, e in enumerate(
            leaves(field(base.table, k, "_equipItemInfoList")))
        if any(e[8:24]))
    at = f"equip_item_info_list[{i}]"
    was = leaves(field(base.table, key, "_equipItemInfoList"))[i]
    for t in ok(CHARS, [one(key, f"{at}.p0", 0), one(key, f"{at}.p1", 0)]):
        assert leaves(field(t, key, "_equipItemInfoList"))[i] == \
            was[:8] + bytes(16) + was[24:]
    assert "can only be 0, not 5" in why(CHARS, [one(key, f"{at}.p0", 5)])
    assert why(CHARS, [one(key, f"{at}.p4", 0)])


def test_the_item_of_an_equipment_must_exist():
    key = both("_equipItemInfoList")[0]
    said = why(CHARS, [one(key, "equip_item_info_list[0].equip_item_info",
                           4000000001)],
               live_in=lambda stem, k: stem != "iteminfo")
    assert "is a key of iteminfo" in said


def test_the_parts_of_a_reward():
    base, _dlc = lazies(CHARS)
    key = both("_characterRewardDataList")[0]
    was = leaves(field(base.table, key, "_characterRewardDataList"))[0]
    at = "character_reward_data_list[0]"
    # two mods, two parts of one reward
    for t in ok(CHARS, [one(key, f"{at}.repeat_count", 3)],
                [one(key, f"{at}.reward_tag_type_flag", 1033)]):
        assert leaves(field(t, key, "_characterRewardDataList"))[0] == \
            was[:4] + struct.pack("<2I", 1033, 3)


def test_a_character_has_two_lists_of_knowledge_that_give_trust():
    n = 0
    for lz in lazies(CHARS):
        i = lz.field_names().index("_characterFriendlyKnowledgeDataList")
        for r in lz.table.records:
            v = leaves(C.to_py(lz.table.vanilla_field(r, i)))
            n += len(v["m0"]) + len(v["m1"])
            assert v["m2"] == []
    assert n > 100
    base, _dlc = lazies(CHARS)
    name = "character_friendly_knowledge_data_list"
    key, was = next((k, v) for k in both(
        "_characterFriendlyKnowledgeDataList", most=2000) for v in [leaves(
            field(base.table, k, "_characterFriendlyKnowledgeDataList"))]
        if v["m0"] or v["m1"])
    lists = [[x.hex() for x in was[f"m{i}"]] for i in range(3)]
    side = next(i for i in (0, 1) if lists[i])
    lists[side] = lists[side][1:]
    # the whole of it, with the third list as the game has it
    for t in ok(CHARS, [one(key, name, {
            f"knowledge_list_{i}": v for i, v in enumerate(lists)})]):
        got = leaves(field(t, key, "_characterFriendlyKnowledgeDataList"))
        assert [[x.hex() for x in got[f"m{i}"]] for i in range(3)] == lists
    third = f"{name}.knowledge_list_2"
    res = build(CHARS, [one(key, third, [])])
    assert not res.refused and not res.changes
    res = build(CHARS, [{"op": "set", "match": {"key": key, third: []},
                         "field": "character_weight", "new": 1}])
    assert not res.refused and res.changes
    given = was[f"m{side}"][0].hex()
    for bad in ([given], 5):
        assert "knowledge_list_2 can only be an empty list" in why(
            CHARS, [one(key, third, bad)])


def entry(pick) -> tuple[int, int, tuple]:
    """The first equipment both copies have that ``pick`` takes: the
    character, its place and its (item, drop set, p0, p1)."""
    base, _dlc = lazies(CHARS)
    for k in both("_equipItemInfoList", most=2000):
        for i, e in enumerate(leaves(field(
                base.table, k, "_equipItemInfoList"))):
            v = struct.unpack_from("<2I2q", e)
            if pick(*v):
                return k, i, v
    raise AssertionError


def test_an_equipment_that_is_a_drop_set_takes_no_item():
    key, i, (_item, drops, *_r) = entry(lambda item, drops, *_: drops)
    at = f"equip_item_info_list[{i}].equip_item_info"
    said = why(CHARS, [one(key, at, 200998)])
    assert f"is drop set {drops}" in said and "never both" in said
    assert not build(CHARS, [one(key, at, 0)]).refused


@pytest.mark.parametrize("name", ["p0", "p1"])
def test_one_rate_alone_is_not_set_to_0(name):
    key, i, _v = entry(lambda _i, _d, a, b: a and b)
    at = f"equip_item_info_list[{i}]"
    assert "0 together or not at all" in why(CHARS, [one(
        key, f"{at}.{name}", 0)])
    other = {"p0": "p1", "p1": "p0"}[name]
    # the other one may come from another mod
    ok(CHARS, [one(key, f"{at}.{name}", 0)], [one(key, f"{at}.{other}", 0)])


def test_the_drop_set_of_a_reward_must_exist():
    key = both("_characterRewardDataList")[0]
    sets = {e.key for e in C.parse_header_206(
        *reversed(table("dropsetinfo"))).entries}

    def live(stem: str, k: int) -> bool:
        return stem != "dropsetinfo" or k in sets
    name = "character_reward_data_list"
    new = {"reward_tag_type_flag": 4, "repeat_count": 3}
    for v in (5, 0, 5.0):
        for it in (one(key, f"{name}[0].drop_set_info", v),
                   {"op": "list_append", "key": key, "field": name,
                    "new": {"drop_set_info": v, **new}}):
            assert "drop_set_info is a key of dropsetinfo" in why(
                CHARS, [it], live_in=live)
    # one a mod of this Apply adds
    res = build(CHARS, [one(key, f"{name}[0].drop_set_info", 5)],
                live_in=live, new_in=lambda stem, k: (stem, k) == (
                    "dropsetinfo", 5))
    assert not res.refused, res.refused


def test_the_value_a_mod_expects_is_the_names_own():
    """'old' is compared with the part of the value the name is."""
    base, _dlc = lazies(CHARS)
    key = both("_characterLevelDataList")[0]
    was = struct.unpack_from("<Q", leaves(field(
        base.table, key, "_characterLevelDataList"))[0]["m0"], 4)[0]
    at = "character_level_data_list[0].experience"
    ok(CHARS, [one(key, at, 12345, old=was)])
    assert f"expected {was + 1} here, found {was}" in why(
        CHARS, [one(key, at, 12345, old=was + 1)])
    key, i, (item, *_r) = entry(lambda item, *_: item)
    at = f"equip_item_info_list[{i}].equip_item_info"
    ok(CHARS, [one(key, at, 200998, old=item)])
    ok(CHARS, [one(key, at, 200998, old=[1, item])])     # (any of them)
    assert why(CHARS, [one(key, at, 200998, old=1)])


# ── looks ───────────────────────────────────────────────────────────────

LOOKS = [("lookup_22", "_appearanceName"),
         ("lookup_25", "_skeletonVariationName")]
#: a look by every name a mod may give it
SPELT = [n for name, f in LOOKS for n in (name, f, f.lstrip("_"))] + [
    "appearance_name", "skeleton_variation_name"]


@pytest.mark.parametrize(("name", "fname"), LOOKS)
def test_a_look_is_a_text_of_the_game(name, fname):
    keys, live = texts()
    base, dlc = lazies(CHARS)
    seen: dict[int, int] = {}
    for lz in (base, dlc):
        i = lz.field_names().index(fname)
        for r in lz.table.records:
            v = leaves(C.to_py(lz.table.vanilla_field(r, i)))
            assert v in keys or (v == NO_TEXT and name == "lookup_25")
            assert v
            if lz is base and dlc.table.has(r.key):
                seen.setdefault(v, r.key)
    new, (_v, key) = next(iter(seen)), list(seen.items())[1]
    for t in ok(CHARS, [one(key, name, new)], live_in=live):
        assert leaves(field(t, key, fname)) == new


@pytest.mark.parametrize("name", SPELT)
def test_a_look_the_game_no_longer_has_says_so(name):
    _keys, live = texts()
    key = lazies(CHARS)[0].table.records[0].key
    # (a tool may write a whole number as 3511542393.0)
    for v in (3511542393, 3511542393.0, 0, 0.0):
        said = why(CHARS, [one(key, name, v)], live_in=live)
        assert f"game 2.07.03 doesn't have any more ({int(v)})" in said
        assert "needs an update by its author" in said


def test_a_look_of_the_dlc_without_the_dlc():
    keys, _live = texts()
    base = {e.key for e in C.parse_header_206(
        *reversed(table("stringinfo"))).entries}
    dlcs = min(keys - base)

    def live(stem, k):
        return stem != "stringinfo" or k in base
    live.no_dlc = True
    said = why(CHARS, [one(1, "lookup_22", dlcs)], live_in=live)
    assert f"isn't in game 2.07.03 without its DLC ({dlcs})" in said
    assert "which isn't installed" in said and "its author" not in said
    for lang in LANGS:
        told = i18n._load_file(lang)["said.f3_look_no_dlc"]
        i18n.load(lang)
        try:
            assert i18n.localize("1.lookup_22: " + said) == \
                "1.lookup_22: " + told.format(
                    name="lookup_22", n=dlcs,
                    game=i18n.localize("game 2.07.03"))
        finally:
            i18n.load("en")


def test_a_skeleton_variation_may_be_none():
    _keys, live = texts()
    base, dlc = lazies(CHARS)
    i = base.field_names().index("_skeletonVariationName")
    key = next(r.key for r in base.table.records if dlc.table.has(r.key)
               and C.to_py(base.table.vanilla_field(r, i)) != NO_TEXT)
    for t in ok(CHARS, [one(key, "lookup_25", NO_TEXT)], live_in=live):
        assert field(t, key, "_skeletonVariationName") == NO_TEXT
    assert "doesn't have any more" in why(
        CHARS, [one(key, "lookup_22", NO_TEXT)], live_in=live)


# ── what earlier checks found ───────────────────────────────────────────

def test_a_level_in_a_list_op():
    base, _dlc = lazies(CHARS)
    name = "_characterLevelDataList"
    key, at, was = next(
        (k, i, x) for k in both(name, most=9000)
        for exps in [[struct.unpack_from("<Q", e["m0"], 4)[0]
                      for e in leaves(field(base.table, k, name))]]
        for i, x in enumerate(exps) if i and exps.count(x) == 1)
    it = {"op": "list_set", "key": key, "field": "character_level_data_list",
          "new": {"experience": 55}}
    for how in ({"where": {"experience": was}}, {"index": at}):
        for t in ok(CHARS, [{**it, **how}]):
            assert struct.unpack_from("<Q", leaves(field(
                t, key, name))[at]["m0"], 4)[0] == 55


@pytest.mark.parametrize("name", ["lookup_22", "appearance_name",
                                  "_appearanceName", "character_weight"])
def test_the_expected_value_of_a_number_in_a_wrapper(name):
    base, dlc = lazies(CHARS)
    f = "_defaultActionActionIndex" if name == "character_weight" \
        else "_appearanceName"
    key, was = next((r.key, v) for r in base.table.records
                    if dlc.table.has(r.key)
                    for v in [leaves(field(base.table, r.key, f))])
    new = next(v for r in base.table.records
               if (v := leaves(field(base.table, r.key, f))) != was)
    for t in ok(CHARS, [one(key, name, new, old=was)]):
        assert leaves(field(t, key, f)) == new
    assert f"expected {was + 1} here, found {was} " in why(
        CHARS, [one(key, name, new, old=was + 1)])


def test_a_bad_change_refused_for_its_old_costs_no_good_one():
    """The second mod's change is refused for its 'old' only while the
    first one's is there."""
    base, _dlc = lazies(CHARS)
    levels = set(both("_characterLevelDataList", most=9000))
    key, i, p0 = next(
        (k, i, v[2]) for k in both("_equipItemInfoList", most=9000)
        if k in levels for i, e in enumerate(leaves(field(
            base.table, k, "_equipItemInfoList")))
        for v in [struct.unpack_from("<2I2q", e)] if v[2] and v[3])
    exp = "character_level_data_list[0].experience"
    at = f"equip_item_info_list[{i}].p0"
    res = build(CHARS, [one(key, exp, 77), one(key, at, 0)],
                [one(key, at, 0, old=p0)])
    assert [bi.intent.field for bi, _w in res.refused] == [at, at]
    assert all("0 together or not at all" in w for _bi, w in res.refused)
    lv = leaves(field(built(CHARS, res), key, "_characterLevelDataList"))[0]
    assert struct.unpack_from("<Q", lv["m0"], 4)[0] == 77


def test_two_mods_on_two_parts_override_nothing():
    key, i, _v = entry(lambda _i, _d, a, b: a and b)
    at = f"equip_item_info_list[{i}]"
    two = [one(key, f"{at}.p0", 0), one(key, f"{at}.p1", 0)]
    res = build(CHARS, two[:1], two[1:])
    assert not [n for n in res.notes if "overrides" in n]
    # nor on one value both want
    res = build(CHARS, two, two)
    assert not [n for n in res.notes if "overrides" in n]
    exp = "character_level_data_list[0].experience"
    key = both("_characterLevelDataList")[0]
    res = build(CHARS, [one(key, exp, 5)], [one(key, exp, 6)])
    said, = [n for n in res.notes if "overrides" in n]
    assert said.endswith("(5 -> 6)")


def in_every_language(said: str, text: str, **held) -> None:
    """The message ``said`` is the text ``text`` in each language."""
    assert held
    for lang in LANGS:
        told = i18n._load_file(lang)[text]
        i18n.load(lang)
        try:
            assert i18n.localize("1.x: " + said) == "1.x: " + told.format(
                game=i18n.localize("game 2.07.03"), **held)
        finally:
            i18n.load("en")


def test_the_rules_of_an_equipment_in_every_language():
    base, _dlc = lazies(CHARS)
    key, i, (_item, drops, *_r) = entry(lambda item, drops, *_: drops)
    at = f"equip_item_info_list[{i}]"
    in_every_language(
        why(CHARS, [one(key, f"{at}.equip_item_info", 200998)]),
        "said.f3_equip_both", n=i, name=base.entry_name(key) or key,
        total=drops, old=200998)
    key, i, v = entry(lambda _i, _d, a, b: a and b)
    in_every_language(
        why(CHARS, [one(key, f"equip_item_info_list[{i}].p0", 0)]),
        "said.f3_equip_rates", n=i, name=base.entry_name(key) or key,
        old=0, new=v[3])


def test_an_old_another_mod_changed_is_held_against_the_games_value():
    key = both("_characterLevelDataList")[0]
    exp = "character_level_data_list[0].experience"
    base, _dlc = lazies(CHARS)
    blob = leaves(field(base.table, key, "_characterLevelDataList"))[0]["m0"]
    was = struct.unpack_from("<Q", blob, 4)[0]
    first = [one(key, exp, 1234567)]
    assert f"expected {was + 1} here, found {was} (the mod was made for " \
        "other values)" in why(CHARS, first, [one(key, exp, 5, old=was + 1)])
    res = build(CHARS, first, [one(key, exp, 5, old=was)])
    assert not res.refused, res.refused
    lv = leaves(field(built(CHARS, res), key, "_characterLevelDataList"))[0]
    assert struct.unpack_from("<Q", lv["m0"], 4)[0] == 5


@pytest.mark.parametrize("at, stays", [(0, True), (6, False)])
def test_a_byte_patch_beside_a_number_another_mod_set(at, stays):
    """A byte patch gives a whole blob. A number of it that a lower mod set
    by name stays when the patch leaves it alone, and is the patch's when
    it changes part of it: never half of each."""
    key = both("_characterLevelDataList")[0]
    base, _dlc = lazies(CHARS)
    was = leaves(field(base.table, key, "_characterLevelDataList"))[0]["m0"]
    new = bytearray(was)
    new[at] ^= 1
    at_list = C.get(base.tree(key), "_characterLevelDataList")
    path = "_characterLevelDataList"
    while at_list.kind == C.STRUCT:
        at_list, path = at_list.children[0], f"{path}.{at_list.names[0]}"
    patch = one(key, f"{path}[0].m0", {"$raw": new.hex()},
                old={"$raw": was.hex()})
    exp = one(key, "character_level_data_list[0].experience", 0x0102030405)
    res = build(CHARS, [exp], [patch])
    assert not res.refused, res.refused
    got = leaves(field(built(CHARS, res), key,
                       "_characterLevelDataList"))[0]["m0"]
    if stays:
        new[4:12] = struct.pack("<Q", 0x0102030405)
    assert got == bytes(new)
    assert bool([n for n in res.notes if "overrides" in n]) is not stays
    # a third mod that sets the number wins over both, and the note names
    # the one whose number it was
    top = one(key, "character_level_data_list[0].experience", 77)
    res = build(CHARS, [exp], [patch], [top])
    assert not res.refused, res.refused
    assert [n.split(" on ")[0] for n in res.notes if "'mod 3' over" in n] \
        == [f"'mod 3' overrides 'mod {1 if stays else 2}'"]
    got = leaves(field(built(CHARS, res), key,
                       "_characterLevelDataList"))[0]["m0"]
    assert struct.unpack_from("<Q", got, 4)[0] == 77
    assert got[0] == new[0]


@pytest.mark.parametrize("given", [
    {"op": "add", "new": 1000}, {"op": "set", "new": 1000}])
def test_a_number_stays_whichever_way_the_lower_mod_gave_it(given):
    key = both("_characterLevelDataList")[0]
    base, _dlc = lazies(CHARS)
    exp = {"key": key, "field": "character_level_data_list[0].experience",
           **given}
    alone = leaves(field(built(CHARS, build(CHARS, [exp])), key,
                         "_characterLevelDataList"))[0]["m0"]
    node = C.get(base.tree(key), "_characterLevelDataList")
    path = "_characterLevelDataList"
    while node.kind == C.STRUCT:
        node, path = node.children[0], f"{path}.{node.names[0]}"
    was = node.children[0].child("m0").raw
    patch = one(key, f"{path}[0].m0",
                {"$raw": (bytes([was[0] ^ 1]) + was[1:]).hex()},
                old={"$raw": was.hex()})
    res = build(CHARS, [exp], [patch])
    assert not res.refused, res.refused
    assert leaves(field(built(CHARS, res), key, "_characterLevelDataList")
                  )[0]["m0"] == bytes([was[0] ^ 1]) + alone[1:]


@pytest.mark.parametrize("at", [0, 8, 16])
def test_a_number_held_three_times_is_never_two(at):
    """An item's cooltime is in it three times. A byte patch that changes
    one of them is the whole value's: no mix of the two mods'."""
    base, _dlc = lazies("iteminfo")
    path = "_cooltime.value"
    was = C.get(base.tree(1001335), path).raw
    assert was[:8] == was[8:16] == was[16:]
    new = bytearray(was)
    new[at] ^= 1
    res = build("iteminfo", [one(1001335, "_cooltime.a", 777)], [one(
        1001335, path, {"$raw": new.hex()}, old={"$raw": was.hex()})])
    assert not res.refused, res.refused
    assert C.get(built("iteminfo", res).tree(1001335), path).raw == \
        bytes(new)


@pytest.mark.parametrize("name", [
    "lookup_22", "_appearanceName", "lookup_25"])
def test_two_mods_with_another_look_each(name):
    a, b = 24919842, 2612608204
    res = build(CHARS, [one(9502, name, b)], [one(9502, name, a)])
    assert not res.refused
    said, = [n for n in res.notes if "overrides" in n]
    assert f"({b} -> {a})" in said
    res = build(CHARS, [one(9502, name, a)], [one(9502, name, a)])
    assert not [n for n in res.notes if "overrides" in n]
