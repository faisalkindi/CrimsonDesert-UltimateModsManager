"""Conditions of interactions and quests, set with DMM's trees, on a real
game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read only;
a macOS copy may be given as the folder that holds ``packages``). An
install without the DLC runs what the base tables can show. The
first tests prove what condition_tree_207 and the aliases say about the
game's bytes; the others apply mod-shaped intents and read them back.
"""
from __future__ import annotations

import copy
import re
from collections import Counter

import pytest

from cdumm.engine import condition_tree_207 as CT
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc

from .test_condition_tree_207 import either, equip
from .test_format3_207_dmm_names2_game import GAME

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

G = "game 2.07.03"
KLIFF_MASK = 1000806
#: the interactions that ask for the mask: key -> the entry that does
THIEF = {
    1000034: 3, 1000024: 3, 1000324: 3, 1000203: 3, 1000204: 3, 10027: 2,
    1000178: 3, 1000281: 3, 1000114: 2, 1000137: 4, 399: 1, 398: 1,
    1000070: 1, 1000209: 1, 1000089: 1, 1000250: 1, 1000166: 1,
    1000251: 1, 153: 1, 154: 1, 151: 2, 1000049: 4, 1000313: 3, 1000140: 3}
#: an interaction only the DLC copy holds, whose [3].cond_b asks for a
#: marriage
WITCH = 1000425
SHOP = 1000396
#: Quest_Faction_Graymane_LoveStory_Bari, DLC only too
LOVE = 1000854


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    want = ("interactioninfo", "conditioninfo", "questinfo")
    out: dict[str, tuple[bytes, bytes]] = {}
    for pamt in (GAME / "0008" / "0.pamt",
                 GAME / "dlc" / "dlc_01" / "0008" / "0.pamt"):
        got: dict[str, dict] = {}
        if "dlc_01" in pamt.parts and not pamt.is_file():
            continue            # an install without the DLC
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, k in ((".staticinfobody", "b"),
                           (".staticinfoheader", "h")):
                if fn.endswith(ext) and fn.split(".", 1)[0] in want:
                    got.setdefault(fn[:-len(ext)], {})[k] = e
        for stem, d in got.items():
            out[stem] = (_extract_from_paz(d["b"]), _extract_from_paz(d["h"]))
    return out


def _lazy(tables, stem: str, *, dlc: bool = False):
    if dlc:
        if f"{stem}.dlc_01" not in tables:
            pytest.skip("needs an install with the DLC")
        lz, why = open_lazy_dlc(stem, "dlc_01", *tables[f"{stem}.dlc_01"],
                                *tables[stem])
    else:
        lz, why = open_lazy(stem, *tables[stem])
    assert lz is not None, why
    return lz


def _keys(lz) -> set[int]:
    return {r.key for r in lz.table.records}


def _build(tables, stem: str, *mods: list[dict], **kw) -> E.TableResult:
    batch = [E.BatchIntent(m, f"mod{m}", i, it)
             for m, raw in enumerate(mods, start=1)
             for i, it in enumerate(_parse_intents_block(copy.deepcopy(raw)))]
    if f"{stem}.dlc_01" in tables:
        dl = _lazy(tables, stem, dlc=True)
        kw = {"dlc_keys": lambda: _keys(dl),
              "dlc_copies": lambda: [("dlc_01", *tables[f"{stem}.dlc_01"])],
              **kw}
    elif any(it.intent.key in (WITCH, LOVE) for it in batch):
        pytest.skip("needs an install with the DLC")
    return E.build_table_207(
        f"{stem}.pabgb", *tables[stem], batch, game=G, **kw)


def _reopen(lz, body: bytes, header: bytes) -> C.Table:
    return C.frame_table(body, header, lz.table.fields,
                         lz.table.frame.key_size, table=f"{lz.stem}#chk")


def _results(tables, stem: str, res: E.TableResult):
    """``(old, new)`` of the base table and of the DLC copy, if any."""
    out = []
    if res.new_body:
        lz = _lazy(tables, stem)
        out.append((lz.table, _reopen(lz, res.new_body, res.new_header)))
    if f"{stem}.dlc_01" not in tables:
        return out
    lz = _lazy(tables, stem, dlc=True)
    nb, nh, _t, _n, bad = E.replay_on(_lazy(tables, stem, dlc=True),
                                      copy.deepcopy(res.ops), G)
    assert not bad, bad
    out.append((lz.table, _reopen(lz, nb, nh)))
    return out


def _entries(tree: C.Node) -> list[C.Node]:
    return tree.child("_interactionConditionDataList").children


def _tree_at(entry: C.Node, which: str) -> C.Node | None:
    try:
        return C.get(entry, f"m1.{which}.v.value.m0.value.m0")
    except C.PathError:
        return None


def _calls(n: C.Node) -> list[int]:
    """The function numbers of a tree's calls, in the text's order."""
    t = int(n.children[0].value)
    v = n.children[1]
    if t in (0, 1):
        return _calls(v.children[0]) + _calls(v.children[1])
    if t == 2:
        return _calls(v)
    return [int(v.children[0].value) if t == 3 else -1]


def _intent(key: int, field: str, new, **kw) -> dict:
    return {"entry": "", "key": key, "op": "set", "field": field,
            "new": new, **kw}


# -- proofs --------------------------------------------------------------


def _shape_of_nodes(n: C.Node):
    t = int(n.children[0].value)
    v = n.children[1]
    if t in (0, 1):
        return ("||", "&&")[t], *map(_shape_of_nodes, v.children)
    return ("!", _shape_of_nodes(v)) if t == 2 else "call"


def _text_tokens(s: str) -> list[str]:
    out: list[str] = []
    word = ""
    i = 0

    def end() -> None:
        nonlocal word
        if word.strip():
            out.append("call")
        word = ""
    while i < len(s):
        c = s[i]
        if s[i:i + 2] in ("||", "&&"):
            end()
            out.append(s[i:i + 2])
            i += 2
            continue
        if c == "!" and s[i + 1:i + 2] != "=" and not word.strip():
            out.append("!")
        elif c == "(" and word.strip():
            depth = 0
            while i < len(s):
                word += s[i]
                depth += {"(": 1, ")": -1}.get(s[i], 0)
                if not depth:
                    break
                i += 1
        elif c in "()":
            end()
            out.append(c)
        else:
            word += c
        i += 1
    end()
    return out


def _shape_of_text(s: str):
    toks = _text_tokens(s)

    def one():
        t = toks.pop(0)
        if t == "!":
            return "!", one()
        if t == "(":
            e = level("||")
            assert toks.pop(0) == ")"
            return e
        assert t == "call"
        return t

    def level(op: str):
        below = one if op == "&&" else lambda: level("&&")
        e = below()
        while toks and toks[0] == op:
            toks.pop(0)
            e = op, e, below()
        return e
    e = level("||")
    assert not toks
    return e


def test_the_games_own_texts_name_the_operators_and_the_calls(tables):
    lz = _lazy(tables, "conditioninfo")
    same, other, named = 0, [], {}
    for r in lz.table.records:
        t = lz.tree(r.key)
        text = bytes(t.child("_originalString").value).decode("utf-8")
        node = C.get(t, "_gameCondition.v.value.m0")
        try:
            want = _shape_of_text(text)
        except (AssertionError, IndexError):
            want = None
        if _shape_of_nodes(node) != want:
            other.append(r.key)
            continue
        same += 1
        names = re.findall(r"([A-Za-z_]\w*)\s*\(", text)
        calls = _calls(node)
        if len(names) == len(calls):
            for nm, f in zip(names, calls):
                named.setdefault(f, Counter())[nm.lower()] += 1
    # 1000058 misses an ||, 1015610 a ): both texts are the game's typos
    assert (same, other) == (8133, [1000058, 1015610])
    for name, (fid, _args) in CT.CALLS.items():
        if fid in named:
            assert set(named[fid]) == {name.split("_", 1)[1].lower()}
    assert set(named) >= {11, 14, 36, 70, 72}
    # the very form a mod that adds masks writes
    two = C.get(lz.tree(1003782), "_gameCondition.v.value.m0")
    assert bytes(lz.tree(1003782).child("_originalString").value) == (
        b"CheckEquipItem(Marni_Laser_Helm) || "
        b"CheckEquipItem(Marni_Laser_Helm_Upgrade)")
    assert two.encode() == CT.encode_tree(either(equip(1001400),
                                                 equip(1002284)))


def test_the_flags_are_the_same_on_every_condition_with_these_calls(tables):
    known = {fid for fid, _a in CT.CALLS.values()}
    seen: Counter = Counter()

    def scan(n: C.Node) -> None:
        if CT.is_node(n):
            for f in set(_calls(n)) & known:
                seen[f, CT.flags_of(n)] += 1
            return
        for c in n.children or ():
            scan(c)
    for stem in ("interactioninfo", "conditioninfo", "questinfo"):
        for dlc in (False, True):
            if f"{stem}.dlc_01" in tables or not dlc:
                lz = _lazy(tables, stem, dlc=dlc)
                for r in lz.table.records:
                    scan(lz.tree(r.key))
    assert {f for f, _fl in seen} == known
    assert {fl for _f, fl in seen} == {CT.FLAGS}


@pytest.mark.parametrize("dlc", [False, True])
def test_cond_a_of_the_named_entry_asks_for_the_mask_and_no_other_does(
        tables, dlc):
    lz = _lazy(tables, "interactioninfo", dlc=dlc)
    mask = CT.encode_tree(equip(KLIFF_MASK))
    for key, i in THIEF.items():
        entries = _entries(lz.tree(key))
        hits = [(j, w) for j, e in enumerate(entries) for w in ("m0", "m1")
                if (n := _tree_at(e, w)) is not None
                and any(c[1:3] == b"\x0b\x00" for c in CT.calls_of(n))]
        assert hits == [(i, "m0")], key
        assert _tree_at(entries[i], "m0").encode() == mask


def test_cond_b_holds_the_marriage_check(tables):
    for key, dlc in ((SHOP, False), (WITCH, True)):
        e = _entries(_lazy(tables, "interactioninfo", dlc=dlc).tree(key))[3]
        assert _tree_at(e, "m0") is None
        n = _tree_at(e, "m1")
        assert int(n.children[0].value) == 1
        assert _calls(n) == [14, 14, 487, 488, 486, 486]


# -- writes --------------------------------------------------------------


def test_masks_added_to_every_thief_interaction(tables):
    new = either(*map(equip, [KLIFF_MASK, *range(884912832, 884912854)]))
    res = _build(tables, "interactioninfo", [
        _intent(k, f"cond_data_list[{i}].cond_a.tree", new)
        for k, i in THIEF.items()])
    assert not res.refused, res.refused
    assert res.touched == set(THIEF)
    raw = CT.encode_tree(new)
    both = _results(tables, "interactioninfo", res)
    assert len(both) == 1 + ("interactioninfo.dlc_01" in tables)
    for old, now in both:
        assert [r.key for r in old.records] == [r.key for r in now.records]
        for r in old.records:
            a, b = old.tree(r.key), now.tree(r.key)
            if r.key not in THIEF:
                assert a.encode() == b.encode()
                continue
            path = (f"_interactionConditionDataList[{THIEF[r.key]}]"
                    f".m1.m0.v.value.m0.value.m0")
            assert C.get(b, path).encode() == raw
            # the old condition put back, the record is the game's again
            C.replace(b, path, C.get(a, path).encode())
            assert a.encode() == b.encode()


def test_the_runtime_route_takes_the_change_to_both_tables(tables):
    from cdumm.engine import runtime_apply as RA

    from .test_format3_207_storeinfo_game import _vfs
    new = either(equip(KLIFF_MASK), equip(884912832))
    res = _build(tables, "interactioninfo",
                 [_intent(1000034, "cond_data_list[3].cond_a.tree", new)])
    names = [_vfs("interactioninfo", x)
             for x in (".staticinfobody", ".staticinfoheader")]
    ops = RA.f3_206_ops([
        {"game_file": names[0], "changes": res.changes},
        {"game_file": names[1], "changes": [res.header_change]}])
    planned = [RA.PlannedRuntimeEntry(n, "0008", n, b, ["mod1"])
               for n, b in zip(names, (res.new_body, res.new_header))]
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    out, _notes = RA.add_dlc_mirrors(GAME, planned, (), ops)
    by = {e.game_path.rsplit("/", 1)[-1]: e.body for e in out}
    t = _reopen(_lazy(tables, "interactioninfo", dlc=True),
                by["interactioninfo.dlc_01.staticinfobody"],
                by["interactioninfo.dlc_01.staticinfoheader"])
    assert _tree_at(_entries(t.tree(1000034))[3], "m0").encode() == \
        CT.encode_tree(new)


def _call(kind: str, fid: int, **body) -> dict:
    return {"case": "ConditionData", "data": {
        "base": {"tag": fid},
        "option_block": {"option_present": 0, "option_data": None},
        "variant": {"type": f"ConditionData_{kind}", "body": body}}}


def test_one_side_of_a_condition_in_base_and_dlc(tables):
    """``tree.left`` leaves the right side; a record only the DLC copy
    holds is written there."""
    left = {"case": "BinaryOpB",
            "left": either(
                _call("CheckTribe", 14, tribe_key=457470046, flag=0),
                _call("CheckTribe", 14, tribe_key=3938398738, flag=0)),
            "right": _call("IsMarriageable", 487)}
    res = _build(tables, "interactioninfo", [
        _intent(k, "cond_data_list[3].cond_b.tree.left", left)
        for k in (SHOP, WITCH)])
    assert not res.refused, res.refused
    assert list(res.routed) == [(1, 1)]
    (b0, b1), (d0, d1) = _results(tables, "interactioninfo", res)
    assert WITCH not in {r.key for r in b0.records}
    for old, now, key in ((b0, b1, SHOP), (d0, d1, SHOP), (d0, d1, WITCH)):
        a = _tree_at(_entries(old.tree(key))[3], "m1").children[1]
        b = _tree_at(_entries(now.tree(key))[3], "m1").children[1]
        assert b.children[0].encode() == CT.encode_tree(left)
        assert b.children[1].encode() == a.children[1].encode()


def test_a_quests_player_condition(tables):
    key = LOVE
    path = "_factionStateData.m1.v.value.m0.value.m0"
    lz = _lazy(tables, "questinfo", dlc=True)
    new = {"case": "BinaryOpB",
           "left": _call("CompleteQuest", 70, field_at_24=1000336),
           "right": _call("CompleteMission", 72, field_at_24=1000176)}
    # the game's: the same two, and one more check
    old = C.get(lz.tree(key), path)
    assert old.children[1].children[0].encode() == CT.encode_tree(new)
    res = _build(tables, "questinfo", [_intent(
        key, "faction_state_data.player_condition_info.tree", new)])
    assert not res.refused, res.refused
    _old, now = _results(tables, "questinfo", res)[-1]
    assert C.get(now.tree(key), path).encode() == CT.encode_tree(new)


@pytest.mark.parametrize("field, new, why", [
    # another entry of the list than the mod's build had
    ("cond_data_list[0].cond_a.tree", either(equip(KLIFF_MASK), equip(5)),
     "made for another game version or another entry"),
    ("cond_data_list[3].cond_b.tree", equip(KLIFF_MASK),
     "no condition there"),
    ("cond_data_list[3].cond_a.tree", equip(5),
     "none of the checks"),
    ("cond_data_list[99].cond_a.tree", equip(KLIFF_MASK), "element"),
    ("cond_data_list[3].cond_a.tree.left", equip(KLIFF_MASK),
     "isn't an && or"),
    ("cond_data_list[3].cond_a.tree.child", equip(KLIFF_MASK),
     "isn't a !"),
    ("cond_data_list[3].cond_a.tree",
     _call("CheckHaveItem", 39, item_key=1), "isn't proven"),
    ("cond_data_list[3].cond_a.tree", 1000055, "with a 'case'"),
])
def test_refused(tables, field, new, why):
    res = _build(tables, "interactioninfo", [_intent(1000034, field, new)])
    assert len(res.refused) == 1 and why in res.refused[0][1]
    assert not res.changes


def test_a_mask_whose_item_wasnt_added_isnt_asked_for(tables):
    """The conditions are left as they are when the items the mod adds
    were refused in the same Apply."""
    new = either(equip(KLIFF_MASK), equip(884912832))
    fa = E.FailedAdd("no such donor", ((1, "mod1"),))
    res = _build(tables, "interactioninfo",
                 [_intent(1000034, "cond_data_list[3].cond_a.tree", new)],
                 failed={"iteminfo": {884912832: fa}}, layouts="2.07.02",
                 live_in=lambda t, v: False, live_any=lambda v: False)
    assert len(res.refused) == 1 and "no such donor" in res.refused[0][1]
    assert not res.changes


def test_two_mods_on_one_condition(tables):
    """The later one is used, the Apply says so, and it is still held
    against the game's condition, not the first mod's."""
    f = "cond_data_list[3].cond_a.tree"
    one, two = (either(equip(KLIFF_MASK), equip(i)) for i in (7, 8))
    res = _build(tables, "interactioninfo", [_intent(1000034, f, one)],
                 [_intent(1000034, f, two)], [_intent(1000034, f, equip(8))])
    assert [bi.mod_id for bi, _w in res.refused] == [3]
    note, = [n for n in res.notes if "overrides" in n]
    assert note == ("'mod2' overrides 'mod1' on a condition both change "
                    "(Gimmick_PickUp_Thief); the one from 'mod2' is used")
    for _old, now in _results(tables, "interactioninfo", res):
        n = _tree_at(_entries(now.tree(1000034))[3], "m0")
        assert n.encode() == CT.encode_tree(two)


TRIBES = either(_call("CheckTribe", 14, tribe_key=457470046, flag=0),
                _call("CheckTribe", 14, tribe_key=3938398738, flag=0))
MARRY = {"case": "BinaryOpB", "left": TRIBES,
         "right": _call("IsMarriageable", 487)}
#: the game's last check on SHOP and WITCH, under a !
LAST = {"case": "UnaryOp", "child": _call(
    "CheckMaritalState", 486, f0=2, f1=0, f2=0, f3=1)}
TREE_B = "cond_data_list[3].cond_b.tree"


def _shop(tables, res, key: int = SHOP) -> tuple[C.Node, C.Node]:
    """The game's and the built condition of ``key``."""
    old, now = _results(tables, "interactioninfo", res)[-1]
    return tuple(_tree_at(_entries(t.tree(key))[3], "m1")
                 for t in (old, now))


@pytest.mark.parametrize("key", [SHOP, WITCH])
def test_a_part_then_the_whole_condition_by_another_mod(tables, key):
    """WITCH is only in the DLC copy, and the note comes for it too."""
    res = _build(tables, "interactioninfo",
                 [_intent(key, TREE_B + ".left", MARRY)],
                 [_intent(key, TREE_B, TRIBES)])
    assert not res.refused, res.refused
    assert [n.split(" (")[0] for n in res.notes if "overrides" in n] == [
        "'mod2' overrides 'mod1' on a condition both change"]
    assert _shop(tables, res, key)[1].encode() == CT.encode_tree(TRIBES)


def test_the_whole_condition_then_a_part_by_another_mod(tables):
    """The part goes into the game's condition, not into the first
    mod's, and the first mod's other change goes with the overridden
    one."""
    res = _build(tables, "interactioninfo",
                 [_intent(SHOP, TREE_B, either(MARRY, equip(5))),
                  _intent(SHOP, TREE_B + ".right", TRIBES)],
                 [_intent(SHOP, TREE_B + ".left", MARRY)])
    assert not res.refused, res.refused
    assert len([n for n in res.notes if "overrides" in n]) == 1
    old, now = _shop(tables, res)
    assert now.encode() == b"\x01" + CT.encode_tree(MARRY) + \
        CT.part_of(old, ("right",)).encode()


def test_two_mods_on_separate_parts_are_both_used(tables):
    res = _build(tables, "interactioninfo",
                 [_intent(SHOP, TREE_B + ".left", MARRY)],
                 [_intent(SHOP, TREE_B + ".right", either(LAST, equip(5)))])
    assert not res.refused, res.refused
    assert any("both changes are used" in n for n in res.notes)
    assert not any("overrides" in n for n in res.notes)
    assert _shop(tables, res)[1].encode() == b"\x01" + \
        CT.encode_tree(MARRY) + CT.encode_tree(either(LAST, equip(5)))


def test_a_part_only_the_other_mods_condition_has_is_refused(tables):
    f = "cond_data_list[3].cond_a.tree"
    one = either(equip(KLIFF_MASK), equip(77))
    res = _build(tables, "interactioninfo", [_intent(1000034, f, one)],
                 [_intent(1000034, f + ".right", equip(77))])
    assert [(bi.mod_id, "no 'right'" in w) for bi, w in res.refused] == [
        (2, True)]
    now = _results(tables, "interactioninfo", res)[0][1]
    assert _tree_at(_entries(now.tree(1000034))[3], "m0").encode() == \
        CT.encode_tree(one)


def test_a_check_only_the_other_mod_has_doesnt_count(tables):
    """The game's left side has no item 77; the first mod's has."""
    res = _build(tables, "interactioninfo",
                 [_intent(SHOP, TREE_B + ".left", either(MARRY, equip(77)))],
                 [_intent(SHOP, TREE_B + ".left", equip(77))])
    assert [(bi.mod_id, "none of the checks" in w)
            for bi, w in res.refused] == [(2, True)]
    assert _shop(tables, res)[1].children[1].children[0].encode() == \
        CT.encode_tree(either(MARRY, equip(77)))


def test_a_mod_can_change_a_part_of_its_own_condition(tables):
    f = "cond_data_list[3].cond_a.tree"
    res = _build(tables, "interactioninfo", [
        _intent(1000034, f, either(equip(KLIFF_MASK), equip(7))),
        _intent(1000034, f + ".right", equip(8)),
        _intent(1000034, f + ".left", equip(9))])
    # the last one would leave none of the game's checks
    assert [bi.seq for bi, _w in res.refused] == [2]
    assert not res.notes
    now = _results(tables, "interactioninfo", res)[0][1]
    assert _tree_at(_entries(now.tree(1000034))[3], "m0").encode() == \
        CT.encode_tree(either(equip(KLIFF_MASK), equip(8)))


@pytest.mark.parametrize("field, new", [
    ("cond_data_list[0].cond_a", None),
    ("cond_data_list[3].cond_a", 0),
    ("cond_data_list[0].cond_b", 4294967295),
    ("cond_data_list[3]", {"cond_a": None}),
    ("cond_data_list", []),
])
def test_a_condition_isnt_removed_by_its_place(tables, field, new):
    res = _build(tables, "interactioninfo", [_intent(1000034, field, new)])
    assert len(res.refused) == 1
    assert "may not be the one" in res.refused[0][1]
    assert not res.changes


def test_no_condition_where_the_game_has_none_is_fine(tables):
    res = _build(tables, "interactioninfo",
                 [_intent(1000034, "cond_data_list[3].cond_b", None)])
    assert not res.refused, res.refused


def test_an_entry_isnt_removed_by_its_place(tables):
    res = _build(tables, "interactioninfo", [
        {"entry": "", "key": 1000034, "op": "list_remove",
         "field": "cond_data_list", "index": 0}])
    assert len(res.refused) == 1
    assert "may not be the one" in res.refused[0][1]


def test_a_quests_condition_isnt_removed(tables):
    res = _build(tables, "questinfo", [_intent(
        1000854, "faction_state_data.player_condition_info", None)])
    assert len(res.refused) == 1
    assert "may not be the one" in res.refused[0][1]


def test_checks_a_condition_leaves_out_are_listed(tables):
    """One note per mod, for the base table's and the DLC's own records;
    none when every check of the game is kept."""
    res = _build(tables, "interactioninfo",
                 [_intent(k, TREE_B + ".left", MARRY) for k in (SHOP, WITCH)],
                 [_intent(1000034, "cond_data_list[3].cond_a.tree",
                          either(equip(KLIFF_MASK), equip(7)))])
    assert not res.refused, res.refused
    note, = res.notes
    assert note.startswith(
        "'mod1': 2 condition(s) it changes leave out checks the game makes "
        "there: CheckMaritalState(0, 0, 1, 0), check 488 (in "
        "Affinity_Start_Shop, ")


def test_the_list_of_a_record_the_mod_adds_is_its_own(tables):
    """There the whole list may be set; a condition changed in it before
    is gone and in no note."""
    new = 1999999
    res = _build(tables, "interactioninfo", [
        {"op": "clone_record", "source_key": SHOP, "new_key": new,
         "new_name": "X_Shop"},
        _intent(new, TREE_B, TRIBES),
        _intent(new, "cond_data_list", [])])
    assert not res.refused, res.refused
    assert res.added == {new}
    assert not any("leave out" in n for n in res.notes)
    t = _reopen(_lazy(tables, "interactioninfo"), res.new_body,
                res.new_header)
    assert _entries(t.tree(new)) == []
