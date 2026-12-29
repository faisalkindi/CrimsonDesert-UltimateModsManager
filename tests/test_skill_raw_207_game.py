"""A raw region of a skill (``_buff_data_raw``) whose surroundings the game
changed since, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). The regions are made from the game's own records, with what older
versions had otherwise put back.
"""
from __future__ import annotations

import struct

import pytest

from cdumm import i18n

from .test_character_names_207_game import LANGS, ok, why
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, built, lazies
from .test_skill_buffs_207_game import body, find, raw

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: the empty condition: a byte now, a number in older versions
NOW, WAS = b"\0", bytes.fromhex("48feffff")


def region(key: int, old: bytes, at: int, new: bytes) -> list[dict]:
    return [{"op": "set", "key": key, "field": "_buff_data_raw",
             "old": old.hex(),
             "new": (old[:at] + new + old[at + len(new):]).hex()}]


def costs(t, key: int) -> list[bytes]:
    return [c.encode() for c in t.tree(key).child(
        "_useResourceStatList").children]


def with_cost() -> tuple[int, bytes]:
    """A skill in both copies with one cost, and the cost."""
    base, dlc = lazies("skill")
    for r in base.table.records:
        if dlc.table.has(r.key):
            got = costs(base.table, r.key)
            if len(got) == 1 and got == costs(dlc.table, r.key) \
                    and struct.unpack_from("<q", got[0], 6)[0] < -256:
                return r.key, got[0]
    raise AssertionError


def test_a_cost_whose_neighbours_changed():
    key, cost = with_cost()
    # nothing around the cost is what the game has there
    old = b"\xaa" * 30 + cost + b"\xbb" * 30
    for t in ok("skill", region(key, old, 36, struct.pack("<q", -1))):
        assert costs(t, key) == [cost[:6] + struct.pack("<q", -1) + cost[14:]]


def test_a_cost_the_game_changed_is_not_made():
    key, cost = with_cost()
    now = struct.unpack_from("<q", cost, 6)[0]
    older = cost[:6] + struct.pack("<q", now - 1000) + cost[14:]
    old = b"\xaa" * 30 + older + b"\xbb" * 30
    said = why("skill", region(key, old, 36, struct.pack("<q", -1)))
    assert (f"was made for a cost of {now - 1000}, and the game's own cost "
            f"there is {now} on game 2.07.03, so it wasn't made") in said
    # another cost altogether says nothing about this one
    other = bytes([older[0]]) + b"\x01\x02\x03\x04" + older[5:]
    old = b"\xaa" * 30 + other + b"\xbb" * 30
    assert "aren't in this record" in why(
        "skill", region(key, old, 36, struct.pack("<q", -1)))


def leaves(node):
    for c in node.children or ():
        yield from leaves(c)
    if not node.children:
        yield node


def older(b: bytes, tree) -> bytes:
    """A buff's bytes as an older version had them: another number for
    its kind, and its empty condition as a number."""
    cond = tree.child("m0").child("value").child("pre").child("m10")
    if cond.encode() != NOW:        # (one with a condition reads the same)
        return b[:1] + bytes([b[1] + 1]) + b[2:]
    at = 0
    for leaf in leaves(tree):
        if leaf is cond or leaf is next(leaves(cond)):
            break
        at += len(leaf.encode())
    assert b[at:at + 1] == NOW
    return b[:1] + bytes([b[1] + 1]) + b[2:at] + WAS + b[at + 1:]


def test_a_buff_whose_kind_and_condition_moved():
    at = find(12)
    key, i, j = at
    base, _dlc = lazies("skill")
    tree = base.table.tree(key).child("_buffLevelList").children[i].child(
        "m0").children[j]
    was = body(base.table, at)
    b = older(tree.encode(), tree)
    end = len(b) - len(was)
    for cut in (0, 8):          # the region may start inside the buff
        old = (b"" if cut else b"\xaa" * 20) + b[cut:] + b"\xbb" * 20
        place = (0 if cut else 20) + end - cut + 4
        for t in ok("skill", region(key, old, place,
                                    struct.pack("<q", 777))):
            assert body(t, at) == was[:4] + struct.pack("<q", 777) + was[12:]
            # and nothing else
            now, orig = raw(t, key), raw(base.table, key)
            now[i][j] = orig[i][j] = b""
            assert now == orig


def listed(key: int, edit=lambda levels: levels, form=older
           ) -> tuple[bytes, dict]:
    """The list of levels of a skill as an older version had it, and where
    each buff (level, its place there) starts. ``edit`` changes the levels
    first, ``form`` each buff."""
    tree = lazies("skill")[0].table.tree(key)
    levels = edit([[form(b.encode(), b) for b in lv.child("m0").children]
                   for lv in tree.child("_buffLevelList").children])
    out, at = struct.pack("<I", len(levels)), {}
    for i, lv in enumerate(levels):
        out += struct.pack("<I", len(lv))
        for j, b in enumerate(lv):
            at[i, j] = len(out)
            out += b
    return out, at


def twice() -> int:
    """A skill with the same first buff on both of its levels, and the
    same record in both copies."""
    base, dlc = (lz.table for lz in lazies("skill"))
    for r in base.records:
        got = raw(base, r.key)
        if dlc.has(r.key) and got == raw(dlc, r.key) and len(got) == 2 \
                and all(got) and got[0][0] == got[1][0] \
                and got[0][0][1] != 0 and any(got[0][0][12:20]):
            return r.key
    raise AssertionError


def qword(key: int, *levels: int, edit=lambda x: x, start: int = 0
          ) -> list[dict]:
    """The raw change of the first buff's qword_a on ``levels``."""
    old, at = listed(key, edit)
    new = bytearray(old)
    for lv in levels:
        p = at[lv, 0] + 12
        new[p:p + 8] = struct.pack("<Q", 55555 + lv)
    return [{"op": "set", "key": key, "field": "_buff_data_raw",
             "old": old[start:].hex(), "new": bytes(new[start:]).hex()}]


def qwords(t, key: int) -> list[int]:
    return [struct.unpack_from("<Q", lv[0], 12)[0] for lv in raw(t, key)]


def test_the_same_buff_on_two_levels():
    key = twice()
    was = qwords(lazies("skill")[0].table, key)
    for levels in ((0,), (1,), (0, 1)):
        want = [55555 + i if i in levels else v for i, v in enumerate(was)]
        for t in ok("skill", qword(key, *levels)):
            assert qwords(t, key) == want
    # a region without the list's head doesn't show which level it is
    _old, at = listed(key)
    assert "doesn't show for certain" in why(
        "skill", qword(key, 1, start=at[1, 0]))


@pytest.mark.parametrize("raw_last", [True, False])
@pytest.mark.parametrize("level", [0, 1])
def test_another_mods_change_moves_nothing_to_another_level(level, raw_last):
    """An earlier mod's change of the buff left only the other level's
    looking as the region has it."""
    key = twice()
    was = qwords(lazies("skill")[0].table, key)
    named = [{"op": "set", "key": key, "new": 777,
              "field": f"buff_level_list[{level}][0].base.qword_a"}]
    mods = [named, qword(key, level)]
    want = list(was)
    want[level] = 55555 + level if raw_last else 777
    for t in ok("skill", *(mods if raw_last else mods[::-1])):
        assert qwords(t, key) == want


def test_a_level_the_game_changed_since():
    """The older version had one buff on both levels, and the game changed
    the second level's: what was made for that one isn't made on the
    first."""
    base, dlc = (lz.table for lz in lazies("skill"))
    key = next(r.key for r in base.records if dlc.has(r.key)
               for got in [raw(base, r.key)]
               if len(got) == 2 and all(got) and got == raw(dlc, r.key)
               and got[0][0] != got[1][0] and any(got[0][0][12:20])
               and got[0][0][40:44] == got[1][0][40:44])

    def same(levels):
        return [levels[0], [levels[0][0], *levels[1][1:]]]
    for levels in ((1,), (0, 1)):
        assert "so where it goes isn't known" in why(
            "skill", qword(key, *levels, edit=same))
    for t in ok("skill", qword(key, 0, edit=same)):
        assert qwords(t, key) == [55555, qwords(base, key)[1]]


def test_levels_the_game_added_or_removed():
    key = twice()
    for edit in (lambda lv: [lv[0], *lv], lambda lv: lv[1:]):
        assert "doesn't show for certain" in why(
            "skill", qword(key, 0, edit=edit))


def test_two_equal_costs_in_the_region():
    key, cost = with_cost()
    old = b"\xaa" * 30 + cost + b"\xbb" * 30 + cost + b"\xcc" * 30
    for at in (36, 36 + 30 + len(cost)):
        assert "doesn't show for certain" in why("skill", region(
            key, old, at, struct.pack("<q", -1)))


def test_the_games_own_cost_is_the_games():
    """Not the one an earlier mod gave."""
    key, cost = with_cost()
    now = struct.unpack_from("<q", cost, 6)[0]
    was = cost[:6] + struct.pack("<q", now - 1000) + cost[14:]
    old = b"\xaa" * 30 + was + b"\xbb" * 30
    res = build("skill", [{"op": "set", "key": key, "new": -77,
                           "field": "_useResourceStatList[0].d"}],
                region(key, old, 36, struct.pack("<q", -1)))
    said = res.refused[0][1]
    assert f"the game's own cost there is {now} on" in said
    assert "-77" not in said and "so it wasn't made" in said
    assert costs(built("skill", res), key) == [
        cost[:6] + struct.pack("<q", -77) + cost[14:]]
    for lang in LANGS:
        told = i18n._load_file(lang)["said.f3_raw_cost"]
        i18n.load(lang)
        try:
            assert i18n.localize("1._buff_data_raw: " + said) == \
                "1._buff_data_raw: " + told.format(
                    n=36, old=now - 1000, new=now,
                    game=i18n.localize("game 2.07.03"))
        finally:
            i18n.load("en")


def test_the_other_mods_change_beside_it_stays():
    key, cost = with_cost()
    old = b"\xaa" * 30 + cost + b"\xbb" * 30
    res = build("skill", [{"op": "set", "key": key, "new": 77,
                           "field": "_useResourceStatList[0].f"}],
                region(key, old, 36, struct.pack("<q", -1)))
    assert not res.refused, res.refused
    assert costs(built("skill", res), key) == [
        cost[:6] + struct.pack("<qII", -1, struct.unpack_from(
            "<I", cost, 14)[0], 77)]


# ── fields around the list of levels ────────────────────────────────────

def parts(t, key: int) -> dict[str, bytes]:
    names = lazies("skill")[0].field_names()
    return {n: c.encode() for n, c in zip(
        names, t.tree(key).children, strict=True)}


def given(key: int, name: str, new: bytes, at: int = 0, *,
          whole: bool = False, **older: bytes) -> dict:
    """The raw change of field ``name``, with the fields ``older`` as an
    older version had them. The region starts with the list of levels, or
    with the record."""
    was = {**parts(lazies("skill")[0].table, key), **older}
    names = list(was)
    first = 0 if whole else names.index("_buffLevelList")
    old = b"".join(was[n] for n in names[first:])
    p = at + len(b"".join(was[n] for n in names[first:names.index(name)]))
    return {"op": "set", "key": key, "field": "_buff_data_raw",
            "old": old.hex(),
            "new": (old[:p] + new + old[p + len(new):]).hex()}


def longer() -> list[int]:
    """Skills with more buffs in the DLC's copy."""
    base, dlc = (lz.table for lz in lazies("skill"))
    return [r.key for r in base.records if dlc.has(r.key) and len(
        raw(base, r.key)) == 1 and len(raw(dlc, r.key)[0]) > len(
            raw(base, r.key)[0])]


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize(("name", "new", "at"), [
    ("_needUpgradeItemCountGraph", struct.pack("<I", 3), 8),
    ("_useBatteryStat", struct.pack("<q", 7), 0),
    ("_maxLevel", b"\x09", 0)])
def test_a_field_outside_the_list_where_the_dlc_has_more_buffs(
        name, new, at, whole):
    """It isn't what lies as far behind the start of the buff there."""
    if name == "_maxLevel" and not whole:
        return                          # (it is before the list)
    keys = longer()
    assert 66008 in keys and len(keys) > 20
    was = [{k: parts(lz.table, k) for k in keys} for lz in lazies("skill")]
    for t, had in zip(ok("skill", [given(k, name, new, at, whole=whole)
                                   for k in keys]), was, strict=True):
        for k in keys:
            b = had[k][name]
            assert parts(t, k) == {
                **had[k], name: b[:at] + new + b[at + len(new):]}


@pytest.mark.parametrize("whole", [False, True])
def test_one_buff_where_the_dlc_has_one_more_behind_it(whole):
    base, dlc = (lz.table for lz in lazies("skill"))
    keys = [r.key for r in base.records if dlc.has(r.key)
            and [len(lv) for lv in raw(base, r.key)] == [1]
            and [len(lv) for lv in raw(dlc, r.key)] == [2]
            and raw(base, r.key)[0][0] == raw(dlc, r.key)[0][0]]
    assert keys                 # (the logging skills)
    for key in keys:
        old, at = listed(key, form=as_now)
        place = at[0, 0] + 2
        if whole:
            tree = base.tree(key)
            names = [n for n, _d in base.fields]
            start = sum(len(c.encode()) for c in
                        tree.children[:names.index("_buffLevelList")])
            old, place = tree.encode(), place + start
        new = bytes(b ^ 0x5a for b in old[place:place + 4])
        for t, was in zip(ok("skill", region(key, old, place, new)),
                          (base, dlc), strict=True):
            now, orig = raw(t, key), raw(was, key)
            assert now[0][0] == orig[0][0][:2] + new + orig[0][0][6:]
            assert now[0][1:] == orig[0][1:]


def test_a_field_after_the_last_buff_is_not_placed_by_its_distance():
    key = 10030
    had = [parts(lz.table, key) for lz in lazies("skill")]
    cost = had[0]["_useResourceStatList"]
    assert len(cost) == 26
    # the older version's cost was one of another stat
    other = cost[:5] + struct.pack("<I", 1000001) + cost[9:10] \
        + struct.pack("<q", -5000) + cost[18:]
    assert cost[5:9] != other[5:9]
    for whole in (True, False):
        assert "so where it goes isn't known" in why("skill", [given(
            key, "_useResourceStatList", struct.pack("<q", -1), 10,
            whole=whole, _useResourceStatList=other)])
    # it had one character more that can use the skill
    for t, was in zip(ok("skill", [given(
            key, "_useBatteryStat", struct.pack("<q", 7),
            _usableCharacterInfoList=struct.pack("<2I", 1, 1))]), had,
            strict=True):
        assert parts(t, key) == {**was, "_useBatteryStat": struct.pack(
            "<q", 7)}


def test_a_level_that_had_no_buff():
    """The buffs after it are not those of the levels before."""
    key = 1011
    levels = raw(lazies("skill")[0].table, key)
    assert [len(lv) for lv in levels] == [1] * 9
    levels[2] = []
    old = struct.pack("<I", 9)
    for i, lv in enumerate(levels):
        old += struct.pack("<I", len(lv))
        if i == 3:
            p = len(old) + 12
        old += b"".join(lv)
    assert "doesn't show for certain" in why("skill", [{
        "op": "set", "key": key, "field": "_buff_data_raw", "old": old.hex(),
        "new": (old[:p] + b"abcdefgh" + old[p + 8:]).hex()}])


def test_a_named_change_over_a_raw_one_is_said():
    key = twice()
    named = [{"op": "set", "key": key, "new": 777,
              "field": "buff_level_list[0][0].base.qword_a"}]
    for mods in ([qword(key, 0), named], [named, qword(key, 0)]):
        said = [n for n in build("skill", *mods).notes if "overrides" in n]
        assert len(said) == 1 and "'mod 2' overrides 'mod 1' on" in said[0]
    # another buff's isn't overridden
    named[0]["field"] = "buff_level_list[1][0].base.qword_a"
    assert not [n for n in build("skill", qword(key, 0), named).notes
                if "overrides" in n]


# ── the older version's buffs were others ───────────────────────────────

QWORD = struct.pack("<Q", 55555)


def put_in(key: int, old: bytes, at: int) -> list[dict]:
    """The raw change of the qword_a of the buff at ``at``."""
    return region(key, old, at + 12, QWORD)


def one_changed(key: int, level: int, no: int, change: list[dict]) -> None:
    """``change`` sets that buff's qword_a in each copy that has the
    skill, and no more."""
    had = [(parts(lz.table, key), raw(lz.table, key))
           if lz.table.has(key) else None for lz in lazies("skill")]
    assert had[0]
    for t, one in zip(ok("skill", change), had, strict=True):
        if one is None:
            continue
        was, levels = one
        b = levels[level][no]
        levels[level][no] = b[:12] + QWORD + b[20:]
        assert raw(t, key) == levels
        assert {**parts(t, key), "_buffLevelList": b""} == {
            **was, "_buffLevelList": b""}


def as_now(b: bytes, _tree) -> bytes:
    return b


def swapped(level: int):
    def edit(levels):
        a, b, *rest = levels[level]
        return [*levels[:level], [b, a, *rest], *levels[level + 1:]]
    return edit


def test_a_level_more_than_the_game_has_now():
    """The region starts in the second level: it has as many buffs as one
    of this version that starts in the first."""
    key = 1001
    assert [len(lv) for lv in raw(lazies("skill")[0].table, key)] == [1] * 9
    for form in (as_now, older):
        old, at = listed(key, lambda lv: [*lv, lv[-1]], form)
        start = at[1, 0] + 60
        for level in (2, 5):
            assert "doesn't show for certain" in why("skill", put_in(
                key, old[start:], at[level, 0] - start))
    # with the levels of this version it starts in the first
    old, at = listed(key)
    start = at[0, 0] + 60
    one_changed(key, 2, 0, put_in(key, old[start:], at[2, 0] - start))


def test_a_buff_more_than_the_game_has_now():
    """On a skill with one level the names say which buff is which, unless
    they are the same."""
    key = 11003
    first, second = raw(lazies("skill")[0].table, key)[0]
    assert "doesn't show for certain" in why("skill", put_in(
        key, first[-12:] + second + first, 12))
    key = 40011
    first, second, third = raw(lazies("skill")[0].table, key)[0]
    one_changed(key, 0, 1, put_in(
        key, first[-12:] + second + third + first, 12))


@pytest.mark.parametrize("start", [0, 40])
def test_buffs_the_game_put_in_another_order(start):
    key = 40011
    assert len(raw(lazies("skill")[0].table, key)[0]) == 3
    old, at = listed(key, lambda lv: [lv[0][::-1]])
    # (the region has the first buff without its start, and so no name)
    if start:
        start += at[0, 0]
        assert why("skill", region(key, old[start:], 20, QWORD))
        one_changed(key, 0, 0, put_in(key, old[start:], at[0, 2] - start))
        return
    for j in range(3):
        one_changed(key, 0, 2 - j, put_in(key, old, at[0, j]))


def test_a_buff_the_game_replaced():
    """Its change isn't one of the buff that is there now."""
    key = 40011
    text = "기력".encode()
    for form in (as_now, older):
        # (all else is the same but its name)
        old, at = listed(key, lambda lv: [[lv[0][0], lv[0][1].replace(
            text, "마력".encode()), lv[0][2]]], form)
        assert text not in old
        assert "so where it goes isn't known" in why(
            "skill", put_in(key, old, at[0, 1]))
        for j in (0, 2):
            one_changed(key, 0, j, put_in(key, old, at[0, j]))


def test_the_last_buff_of_a_region_is_no_field_after_the_list():
    key = 60055
    tree = lazies("skill")[0].table.tree(key)
    names = lazies("skill")[0].field_names()
    rest = b"".join(c.encode() for c in tree.children[
        names.index("_buffLevelList") + 1:])
    old, at = listed(key, swapped(2))
    one_changed(key, 2, 0, put_in(key, old + rest, at[2, 1]))
    # a last buff the game doesn't have there any more
    gone = raw(lazies("skill")[0].table, 11003)[0][1]
    old, at = listed(key, lambda lv: [*lv[:2], [lv[2][0], gone]])
    assert why("skill", put_in(key, old + rest, at[2, 1]))


def test_a_region_cut_off_in_the_next_buffs_name():
    key = 76004
    old, at = listed(key)
    start, p = at[0, 0] + 33, at[0, 1]
    one_changed(key, 0, 1, put_in(key, old[start:], p - start))
    assert why("skill", put_in(key, old[start:p + 37], p - start))
