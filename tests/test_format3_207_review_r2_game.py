"""Format 3 on game 2.07.0x: what the review of the real-mod round 2
found, on the game's own tables.

* a whole drop list set (DMM's DropSets export names five members of
  each drop) keeps the set's own drop of the same key, and completes a
  new item drop as every 2.07 item drop is (its key twice, 65,535 after
  its amounts), instead of leaving the payload 0;
* a store count goes out with the row changes it counts;
* two mods that add the same record key: the higher priority one's is
  used, and the other's changes to that record go out with its clone;
* two mods that append the same element add it once;
* a value naming a record whose add failed is refused;
* a raw byte region another mod changed first is placed by the game's
  bytes.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy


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

WANT = ("iteminfo", "dropsetinfo", "characterinfo", "storeinfo", "skill")
DROP = "m0.v.value.v"


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import _extract_from_paz, _find_pamt_entry
    out = {}
    for stem in WANT:
        e = _find_pamt_entry(f"{stem}.pabgb", GAME)
        h = _find_pamt_entry(header_path_for(f"{stem}.pabgb"), GAME)
        if e is not None and h is not None:
            out[stem] = (_extract_from_paz(e), _extract_from_paz(h))
    return out


def _lazy(tables, stem):
    lz, why = open_lazy(stem, *tables[stem])
    assert lz is not None, why
    return lz


def _batch(*mods: list[dict]) -> list[E.BatchIntent]:
    out = []
    for m, raw in enumerate(mods, start=1):
        for it in _parse_intents_block(copy.deepcopy(raw)):
            out.append(E.BatchIntent(m, f"mod{m}", len(out), it))
    return out


def _build(tables, stem, *mods, **kw) -> E.TableResult:
    """Build ``stem`` with each mod's intents (a list), in priority
    order: the last mod has the highest priority."""
    body, header = tables[stem]
    lz = _lazy(tables, stem)
    lists = []
    for its in mods:
        its = copy.deepcopy(its)
        for it in its:
            if "key" in it:
                it.setdefault("entry", lz.entry_name(it["key"]))
        lists.append(its)
    return E.build_table_207(f"{stem}.pabgb", body, header, _batch(*lists),
                             game="game 2.07.03", **kw)


def _tree(tables, stem, res, key) -> C.Node:
    lz = _lazy(tables, stem)
    t = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                      lz.table.frame.key_size, table=stem)
    return t.tree(key)


def _field(lz, tree, name) -> C.Node:
    return tree.children[lz.field_names().index(name)]


def _drop(el: C.Node) -> dict:
    return C.to_py(el)["m0"]["v"]["value"]["v"]


def _skipped(res) -> list[str]:
    return [why for _bi, why in res.refused]


def _set_of(lz, pred):
    for r in lz.table.records:
        els = _field(lz, lz.tree(r.key), "_list").children
        if pred(r.key, [_drop(e) for e in els]):
            return r.key
    raise AssertionError("no such drop set")


# ── drops ───────────────────────────────────────────────────────────────

def _dmm(v: dict, rates: int, lo: int, hi: int) -> dict:
    """A drop as DMM's DropSets export gives it."""
    return {"item_key": v, "rates": rates, "rates_100": rates // 10000,
            "min_amt": lo, "max_amt": hi}


def test_vanilla_item_drops_hold_their_key_twice_and_65535(tables):
    lz = _lazy(tables, "dropsetinfo")
    rolls = lz.field_names().index("_dropRollCount")
    seen = bad = 0
    for r in lz.table.records:
        t = lz.tree(r.key)
        els = [_drop(e) for e in _field(lz, t, "_list").children]
        multi = len(els) > 1 or C.to_py(t.children[rolls])
        for v in els:
            if v["m1"]["tag"] == 0:
                assert v["m0"] == v["m1"]["value"]
            if multi:
                seen += 1
                bad += v["m1"]["pre"]["m8"] != 65535
    assert seen >= 5000 and bad == 0, (seen, bad)


def test_a_drops_set_keeps_the_sets_own_drops(tables):
    """DMM's set names item_key, rates, rates_100 and the amounts: a drop
    the set holds (same key) keeps every other byte, whatever its kind,
    and a new item drop holds its key twice and 65,535."""
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _set_of(lz, lambda k, els: len(els) >= 2
                  and any(v["m1"]["tag"] == 4 for v in els)
                  and any(v["m1"]["tag"] == 0 for v in els))
    van = _field(lz, lz.tree(key), "_list").children
    have = {_drop(e)["m0"] for e in van}
    new_item = next(k for k in sorted(items) if k not in have and k > 100)
    want = [_dmm(_drop(e)["m0"], 330000, 2, 3) for e in van]
    want.append(_dmm(new_item, 340000, 1, 1))
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set", "new": want}],
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    got = _field(lz, _tree(tables, "dropsetinfo", res, key), "_list").children
    assert len(got) == len(van) + 1
    for old, new in zip(van, got):
        a, b = _drop(old), _drop(new)
        assert b["m1"]["tag"] == a["m1"]["tag"]
        assert b["m1"]["value"] == a["m1"]["value"]
        assert b["m1"]["pre"]["m4"] == 330000
        for m in ("m0", "m1", "m2", "m3", "m5", "m8"):
            assert b["m1"]["pre"][m] == a["m1"]["pre"][m], m
    last = _drop(got[-1])
    assert last["m0"] == last["m1"]["value"] == new_item
    assert last["m1"]["tag"] == 0 and last["m1"]["pre"]["m8"] == 65535


def test_a_new_drop_must_be_an_item(tables):
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _set_of(lz, lambda k, els: len(els) >= 2)
    want = [_dmm(_drop(e)["m0"], 500000, 1, 1)
            for e in _field(lz, lz.tree(key), "_list").children]
    want.append(_dmm(4_000_000_001, 10000, 1, 1))
    sk = _skipped(_build(tables, "dropsetinfo",
                         [{"key": key, "field": "drops", "op": "set",
                           "new": want}], item_keys=lambda: items))
    assert len(sk) == 1 and "isn't an item" in sk[0], sk


def test_a_new_drop_in_a_one_drop_unrolled_set_is_refused(tables):
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    rolls = lz.field_names().index("_dropRollCount")
    key = _set_of(lz, lambda k, els: len(els) == 1
                  and els[0]["m1"]["pre"]["m8"] != 65535
                  and not C.to_py(lz.tree(k).children[rolls]))
    other = next(k for k in sorted(items) if k > 100
                 and k != _drop(_field(lz, lz.tree(key),
                                       "_list").children[0])["m0"])
    sk = _skipped(_build(tables, "dropsetinfo",
                         [{"key": key, "field": "drops", "op": "set",
                           "new": [_dmm(other, 1000000, 1, 1)]}],
                         item_keys=lambda: items))
    assert len(sk) == 1 and "one unrolled drop" in sk[0], sk


# ── record adds by two mods ─────────────────────────────────────────────

def test_the_higher_priority_mods_record_add_is_used(tables):
    lz = _lazy(tables, "dropsetinfo")
    a, b = (r.key for r in lz.table.records[:2])
    new = 4_000_000_123

    def mod(src):
        return [{"op": "clone_record", "source_key": src, "new_key": new,
                 "new_name": "DropSet_Review_Copy"},
                {"key": new, "field": "_dropRollCount", "op": "set",
                 "new": 7}]
    res = _build(tables, "dropsetinfo", mod(a), mod(b))
    t = _tree(tables, "dropsetinfo", res, new)
    want = _lazy(tables, "dropsetinfo").tree(b)
    assert _field(lz, t, "_list").encode() == \
        _field(lz, want, "_list").encode()
    sk = [(bi.mod_id, w) for bi, w in res.refused]
    assert len(sk) == 2 and all(m == 1 for m, _w in sk), sk
    assert all("higher priority" in w for _m, w in sk), sk


# ── the same element from two mods ──────────────────────────────────────

def test_two_mods_appending_the_same_reward_add_it_once(tables):
    key = 1003777       # NHM_Greyfur_Spy_2, a character NPC Wardrobe uses
    ds = _lazy(tables, "dropsetinfo").table.records[0].key
    it = {"key": key, "op": "array_append",
          "field": "character_reward_data_list",
          "value": {"drop_set_info": ds, "reward_tag_type_flag": 1,
                    "repeat_count": 1}}
    one = _build(tables, "characterinfo", [it])
    two = _build(tables, "characterinfo", [it], [it])
    assert not one.refused and not two.refused, _skipped(two)
    assert _tree(tables, "characterinfo", one, key).encode() == \
        _tree(tables, "characterinfo", two, key).encode()
    assert any("wasn't added twice" in n for n in two.notes), two.notes


# ── references to records whose add failed ──────────────────────────────

def test_a_reward_naming_a_drop_set_that_wasnt_added_is_refused(tables):
    key = 1003777
    ok = _lazy(tables, "dropsetinfo").table.records[0].key

    def it(ds):
        return {"key": key, "op": "array_append",
                "field": "character_reward_data_list",
                "value": {"drop_set_info": ds, "reward_tag_type_flag": 1,
                          "repeat_count": 1}}
    failed = {"dropsetinfo": {883300267: E.FailedAdd(
        "a drop of a tag-4 kind", ((9, "other"),))}}
    res = _build(tables, "characterinfo", [it(ok), it(883300267)],
                 failed=failed)
    sk = _skipped(res)
    assert len(sk) == 1 and "883300267" in sk[0], sk
    assert "was refused" in sk[0] and "tag-4" in sk[0]


def test_failed_adds_are_the_refused_clones_of_new_keys(tables):
    lz = _lazy(tables, "dropsetinfo")
    a = lz.table.records[0].key
    res = _build(tables, "dropsetinfo", [
        {"op": "clone_record", "source_key": 1, "new_key": 4_000_000_200},
        {"op": "clone_record", "source_key": a, "new_key": 4_000_000_201,
         "new_name": "DropSet_Review_Copy"},
        {"op": "clone_record", "source_key": a,
         "new_key": lz.table.records[1].key, "new_name": "DropSet_X"}])
    got = E.failed_adds(res, {r.key for r in lz.table.records})
    assert set(got) == {4_000_000_200}, got


# ── store counts go out with their rows ─────────────────────────────────

def test_a_count_whose_rows_were_refused_is_refused(tables):
    """Rows refused before a build (``dropped``, as build_table_207 hands
    them on): the same mod's count of that store's rows goes with them."""
    lz = _lazy(tables, "storeinfo")
    store = 203
    row, count = _batch([
        {"key": store, "op": "array_append", "field": "stock_data_list",
         "value": {"item": 1}, "entry": lz.entry_name(store)},
        {"key": store, "op": "add", "field": "buyable_stock_count",
         "new": 1, "entry": lz.entry_name(store)}])
    body, header = tables["storeinfo"]
    res = E._build_once("storeinfo", body, header, [count], "game 2.07.03",
                        None, None, dropped=[(row, "row refused")])
    assert [bi.seq for bi, _w in res.refused] == [count.seq], res.refused
    sk = _skipped(res)
    assert "count that goes with them" in sk[0] and "row refused" in sk[0], sk
    t = _tree(tables, "storeinfo", res, store) if res.new_body else \
        lz.tree(store)
    assert C.to_py(_field(lz, t, "_buyableStockCount")) == \
        C.to_py(_field(lz, lz.tree(store), "_buyableStockCount"))


# ── a raw region another mod changed first ──────────────────────────────

def test_a_raw_region_after_another_mods_change_is_placed(tables):
    lz = _lazy(tables, "skill")
    key = 11810
    tree = lz.tree(key)
    payload = b"".join(c.encode() for c in tree.children)
    lst = _field(lz, tree, "_useResourceStatList")
    elem = lst.children[0].encode()
    at = payload.index(elem)
    lo, hi = max(0, at - 40), at + len(elem) + 40
    old = payload[lo:hi]

    def mod(x):
        new = bytearray(old)
        new[at - lo + 4] ^= x
        return [{"key": key, "field": "_buff_data_raw", "op": "set",
                 "old": old.hex(), "new": bytes(new).hex()}]
    res = _build(tables, "skill", mod(0x01), mod(0x02))
    assert not res.refused, _skipped(res)
    got = _field(lz, _tree(tables, "skill", res, key),
                 "_useResourceStatList").children[0].encode()
    want = bytearray(elem)
    want[4] ^= 0x02
    assert got == bytes(want)
    assert any("placed by the game's own bytes" in n for n in res.notes)


def test_a_raw_region_after_another_mods_change_writes_its_whole_value(
        tables):
    """The later mod's change is placed by the game's bytes: it writes its
    whole value, not only its bytes that differ from its 'old', or the
    earlier mod's other bytes stay and the value is neither mod's."""
    lz = _lazy(tables, "skill")
    key = 11810
    tree = lz.tree(key)
    spans: list = []
    payload = b"".join(E._leaf_spans(c, 0, spans, base)
                       for c, base in E._bases(tree))
    s0, s1, _leaf = next(s for s in spans if s[2].kind == C.INT
                         and s[1] - s[0] == 4 and s[0] >= 40
                         and s[1] + 40 <= len(payload)
                         and payload[s[0]:s[0] + 2] != b"\xff\xff")
    lo, hi = s0 - 40, s1 + 40
    old = payload[lo:hi]

    def mod(*flips):
        new = bytearray(old)
        for at, x in flips:
            new[s0 - lo + at] ^= x
        return [{"key": key, "field": "_buff_data_raw", "op": "set",
                 "old": old.hex(), "new": bytes(new).hex()}]
    # the earlier mod changes bytes 0 and 1 of the value, the later one
    # byte 0 only (its byte 1 is the game's)
    res = _build(tables, "skill", mod((0, 0x01), (1, 0x01)), mod((0, 0x02)))
    assert not res.refused, _skipped(res)
    t = _tree(tables, "skill", res, key)
    got = b"".join(c.encode() for c in t.children)[s0:s1]
    want = bytearray(payload[s0:s1])
    want[0] ^= 0x02
    assert got == bytes(want), (got.hex(), bytes(want).hex())


def _place(node, top, name: str) -> str:
    parts = []
    while node is not top:
        p = node.parent
        i = next(j for j, c in enumerate(p.children) if c is node)
        parts.append("[]" if p.kind in (C.LIST, C.ARRAY) else
                     f"@{int(p.children[0].value)}" if p.kind == C.VARIANT
                     else f".{p.names[i]}")
        node = p
    return name + "".join(reversed(parts))


def _raw_blob(lz, place: str, width: int):
    """The first record with a ``width``-byte blob at ``place`` (variant
    cases as @tag) whose bytes, with 40 on each side, are in it once:
    (key, payload, blob start)."""
    names = lz.field_names()
    for rec in lz.table.records:
        tree = lz.tree(rec.key)
        spans: list = []
        payload = b"".join(E._leaf_spans(c, 0, spans, base)
                           for c, base in E._bases(tree))
        tops = list(tree.children)
        for s0, s1, leaf in spans:
            if leaf.kind != C.BYTES or s1 - s0 != width or s0 < 40 \
                    or s1 + 40 > len(payload):
                continue
            top = leaf
            while top.parent is not tree:
                top = top.parent
            at = _place(leaf, top, names[tops.index(top)])
            if at == place and payload.count(payload[s0 - 40:s1 + 40]) == 1:
                return rec.key, payload, s0
    pytest.skip(f"no {width}-byte {place} with unique bytes around it")


def _raw_mod(key, payload, s0, width, sets):
    lo, hi = s0 - 40, s0 + width + 40
    old = payload[lo:hi]
    new = bytearray(old)
    for at, data in sets:
        new[s0 - lo + at:s0 - lo + at + len(data)] = data
    return [{"key": key, "field": "_buff_data_raw", "op": "set",
             "old": old.hex(), "new": bytes(new).hex()}]


@pytest.mark.parametrize("place,width,first,later,want", [
    # a resource-stat element: the earlier mod's i64 @6 stays when the
    # later one changes only the u8 flag @5 next to it
    ("_useResourceStatList[]", 22,
     [(6, (12345).to_bytes(8, "little"))], [(5, b"\x07")],
     [(5, b"\x07"), (6, (12345).to_bytes(8, "little"))]),
    # a buff value: the earlier mod's key @0 stays, the later mod's i64
    # @4 is all its own (its byte 6 is the game's, not the earlier 0x03)
    ("_buffLevelList[].m0[].m0@0@12", 28,
     [(0, b"\x11"), (4, (200000).to_bytes(8, "little"))],
     [(4, (50000).to_bytes(8, "little")[:2])],
     [(0, b"\x11"), (4, None)]),
])
def test_a_raw_change_after_another_mods_writes_only_its_own_number(
        tables, place, width, first, later, want):
    """The later mod's change is placed by the game's bytes: the number
    that holds it is written whole, as that mod gives it, and the blob's
    other numbers keep the earlier mod's changes."""
    lz = _lazy(tables, "skill")
    key, payload, s0 = _raw_blob(lz, place, width)
    blob = payload[s0:s0 + width]
    res = _build(tables, "skill", _raw_mod(key, payload, s0, width, first),
                 _raw_mod(key, payload, s0, width, later))
    assert not res.refused, _skipped(res)
    t = _tree(tables, "skill", res, key)
    got = b"".join(c.encode() for c in t.children)[s0:s0 + width]
    exp = bytearray(blob)
    for at, data in want:
        if data is None:
            # the later mod's whole i64: its two bytes, the rest the game's
            data = bytearray(blob[at:at + 8])
            data[:2] = (50000).to_bytes(8, "little")[:2]
        exp[at:at + len(data)] = data
    assert got == bytes(exp), (got.hex(), bytes(exp).hex())
    assert any("the number that holds each is written as this mod gives"
               in n for n in res.notes), res.notes


def test_a_raw_change_in_a_blob_of_unknown_layout_another_mod_changed(
        tables):
    """A blob whose numbers aren't known (a 13-byte buff value of case
    49): the later mod's change isn't written over bytes of the blob the
    earlier mod changed, as which number holds it isn't known."""
    lz = _lazy(tables, "skill")
    key, payload, s0 = _raw_blob(lz, "_buffLevelList[].m0[].m0@0@49", 13)
    res = _build(tables, "skill",
                 _raw_mod(key, payload, s0, 13, [(6, b"\x7f")]),
                 _raw_mod(key, payload, s0, 13, [(4, b"\x55")]))
    assert [w for _b, w in res.refused
            if "which of the blob's numbers holds it isn't known" in w], \
        _skipped(res)


def test_a_refused_winning_add_leaves_the_key_to_the_next_mod(tables):
    """The higher priority mod's clone of a key is refused: no record of
    it is in the table, so the lower priority mod's own clone is used, and
    its changes to it go out with it."""
    lz = _lazy(tables, "dropsetinfo")
    a, b = (r.key for r in lz.table.records[:2])
    new = 4_000_000_124
    low = [{"op": "clone_record", "source_key": a, "new_key": new,
            "new_name": "DropSet_Review_Low"},
           {"key": new, "field": "_dropRollCount", "op": "set", "new": 7}]
    high = [{"op": "clone_record", "source_key": b, "new_key": new,
             "new_name": "DropSet_Review_High", "patches": [
                 {"field": "no_such_field_anywhere", "new": 1}]}]
    res = _build(tables, "dropsetinfo", low, high)
    t = _tree(tables, "dropsetinfo", res, new)
    assert _field(lz, t, "_list").encode() == \
        _field(lz, lz.tree(a), "_list").encode()
    assert C.to_py(_field(lz, t, "_dropRollCount")) == 7
    sk = [(bi.mod_id, w) for bi, w in res.refused]
    assert len(sk) == 1 and sk[0][0] == 2, sk
    assert "higher priority" not in sk[0][1], sk


def test_a_refused_winning_adds_other_changes_stay_with_it(tables):
    """The higher priority mod's clone of a key is refused, and the lower
    priority mod's clone is used: the refused mod's other changes to the
    key were for its own record, so they are refused with it, not
    written onto the other mod's record."""
    lz = _lazy(tables, "dropsetinfo")
    a, b = (r.key for r in lz.table.records[:2])
    new = 4_000_000_125
    low = [{"op": "clone_record", "source_key": a, "new_key": new,
            "new_name": "DropSet_Review_Low"}]
    high = [{"op": "clone_record", "source_key": b, "new_key": new,
             "new_name": "DropSet_Review_High", "patches": [
                 {"field": "no_such_field_anywhere", "new": 1}]},
            {"key": new, "field": "_dropRollCount", "op": "set", "new": 7}]
    res = _build(tables, "dropsetinfo", low, high)
    t = _tree(tables, "dropsetinfo", res, new)
    assert _field(lz, t, "_list").encode() == \
        _field(lz, lz.tree(a), "_list").encode()
    assert C.to_py(_field(lz, t, "_dropRollCount")) == \
        C.to_py(_field(lz, lz.tree(a), "_dropRollCount"))
    sk = [(bi.mod_id, bi.intent.op, w) for bi, w in res.refused]
    assert len(sk) == 2 and all(m == 2 for m, _o, _w in sk), sk
    roll = [w for _m, op, w in sk if op == "set"]
    assert roll and "add of record" in roll[0] and "was refused" in \
        roll[0], sk
    assert res.written.get(2, 0) == 0, res.written


def test_a_drops_set_writes_the_total_as_the_sum_of_its_rates(tables):
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _set_of(lz, lambda k, els: len(els) >= 2)
    van = _field(lz, lz.tree(key), "_list").children
    want = [_dmm(_drop(e)["m0"], 330000 + 10000 * i, 1, 1)
            for i, e in enumerate(van)]
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set", "new": want}],
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "dropsetinfo", res, key)
    rates = [_drop(e)["m1"]["pre"]["m4"]
             for e in _field(lz, t, "_list").children]
    assert rates == [330000 + 10000 * i for i in range(len(van))]
    assert C.to_py(_field(lz, t, "_totalDropRate")) == sum(rates)
    assert any("sum of the drops' rates" in n for n in res.notes), res.notes
    # a total the mod sets itself is kept
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set", "new": want},
                  {"key": key, "field": "_totalDropRate", "op": "set",
                   "new": 1234}], item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "dropsetinfo", res, key)
    assert C.to_py(_field(lz, t, "_totalDropRate")) == 1234


def _one_unrolled(lz):
    rolls = lz.field_names().index("_dropRollCount")
    return _set_of(lz, lambda k, els: len(els) == 1
                   and els[0]["m1"]["tag"] == 0
                   and els[0]["m1"]["pre"]["m8"] != 65535
                   and not C.to_py(lz.tree(k).children[rolls]))


def test_a_one_drop_set_made_multi_fills_its_kept_drop(tables):
    """No 2.07.03 set of more than one drop holds a drop without 65,535
    after its amounts: the kept drop of a set of one unrolled drop gets it
    when a new drop joins it."""
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _one_unrolled(lz)
    kept = _drop(_field(lz, lz.tree(key), "_list").children[0])["m0"]
    other = next(k for k in sorted(items) if k > 100 and k != kept)
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set",
                   "new": [_dmm(kept, 500000, 1, 1),
                           _dmm(other, 500000, 1, 1)]}],
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    got = [_drop(e) for e in _field(lz, _tree(tables, "dropsetinfo", res,
                                              key), "_list").children]
    assert [v["m0"] for v in got] == [kept, other]
    assert all(v["m1"]["pre"]["m8"] == 65535 for v in got), got


def test_a_new_drop_reads_the_roll_count_the_mod_sets_after_it(tables):
    """DMM's DropSets mods set drops before drop_roll_count: a new drop in
    a set the mod makes rolled is completed with 65,535."""
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _one_unrolled(lz)
    kept = _drop(_field(lz, lz.tree(key), "_list").children[0])["m0"]
    other = next(k for k in sorted(items) if k > 100 and k != kept)
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set",
                   "new": [_dmm(other, 1000000, 1, 1)]},
                  {"key": key, "field": "drop_roll_count", "op": "set",
                   "new": 1}], item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "dropsetinfo", res, key)
    got = [_drop(e) for e in _field(lz, t, "_list").children]
    assert [v["m0"] for v in got] == [other]
    assert got[0]["m1"]["pre"]["m8"] == 65535
    assert C.to_py(_field(lz, t, "_dropRollCount")) == 1


def test_a_drops_set_says_which_of_the_sets_drops_it_removes(tables):
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _set_of(lz, lambda k, els: len(els) >= 3
                  and len({v["m0"] for v in els}) == len(els))
    van = [_drop(e) for e in _field(lz, lz.tree(key), "_list").children]
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drops", "op": "set",
                   "new": [_dmm(van[0]["m0"], 1000000, 1, 1)]}],
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    note = [n for n in res.notes if "were removed" in n]
    assert len(note) == 1, res.notes
    assert all(str(v["m0"]) in note[0] for v in van[1:]), note
    # what the list leaves out, not a guess at why
    assert f"leave out {len(van) - 1} of the elements" in note[0], note
    assert "older game build" not in note[0], note


def test_a_roll_count_alone_fills_the_sets_drop(tables):
    """A mod that only gives a set of one unrolled drop a roll count
    makes it a rolled set, and every drop of a rolled set holds 65,535
    after its amounts: in the build and in the replay of its op log (the
    DLC copies)."""
    lz = _lazy(tables, "dropsetinfo")
    key = _one_unrolled(lz)
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": "drop_roll_count", "op": "set",
                   "new": 1}])
    assert not res.refused, _skipped(res)
    got = [_drop(e) for e in _field(lz, _tree(tables, "dropsetinfo", res,
                                              key), "_list").children]
    assert [v["m1"]["pre"]["m8"] for v in got] == [65535], got
    assert any("all their drops hold 65535" in n for n in res.notes), \
        res.notes
    ops: dict = {}
    for c in res.changes:
        # a record's log is on its first change, the others' are empty
        ops.setdefault(c["record_key"], []).extend(c[E.OPS_KEY])
    nb, nh, _t, _n, refusals = E.replay_on(_lazy(tables, "dropsetinfo"),
                                           ops, "game 2.07.03")
    assert not refusals, refusals
    t2 = C.frame_table(nb, nh, lz.table.fields, lz.table.frame.key_size,
                       table="dropsetinfo")
    got = [_drop(e) for e in _field(lz, t2.tree(key), "_list").children]
    assert [v["m1"]["pre"]["m8"] for v in got] == [65535], got


def test_a_total_set_by_a_lower_mod_gives_way_to_a_higher_mods_rates(
        tables):
    """The total is the sum of the rates unless the highest priority mod
    that wrote the rates or the total wrote the total; the note is only
    for the mods that changed the rates."""
    lz = _lazy(tables, "dropsetinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    key = _set_of(lz, lambda k, els: len(els) >= 2)
    van = _field(lz, lz.tree(key), "_list").children
    want = [_dmm(_drop(e)["m0"], 330000 + 10000 * i, 1, 1)
            for i, e in enumerate(van)]
    total = [{"key": key, "field": "_totalDropRate", "op": "set",
              "new": 777}]
    drops = [{"key": key, "field": "drops", "op": "set", "new": want}]
    res = _build(tables, "dropsetinfo", total, drops,
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "dropsetinfo", res, key)
    assert C.to_py(_field(lz, t, "_totalDropRate")) == \
        sum(330000 + 10000 * i for i in range(len(van)))
    sums = [n for n in res.notes if "sum of the drops' rates" in n]
    assert len(sums) == 1 and sums[0].startswith("'mod2'"), res.notes
    # the higher mod's own total is kept over the lower mod's rates
    res = _build(tables, "dropsetinfo", drops, total,
                 item_keys=lambda: items)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "dropsetinfo", res, key)
    assert C.to_py(_field(lz, t, "_totalDropRate")) == 777


@pytest.mark.parametrize("name", ["drop_roll_count", "_dropRollCount",
                                  "DropRollCount"])
def test_a_roll_count_the_field_cant_hold_is_refused(tables, name):
    """A roll count is a u32: -5 isn't wrapped into 4,294,967,291."""
    lz = _lazy(tables, "dropsetinfo")
    key = _one_unrolled(lz)
    res = _build(tables, "dropsetinfo",
                 [{"key": key, "field": name, "op": "set", "new": -5}])
    assert [w for w in _skipped(res) if "doesn't fit a u32" in w], \
        _skipped(res)
    assert not res.written, res.written
