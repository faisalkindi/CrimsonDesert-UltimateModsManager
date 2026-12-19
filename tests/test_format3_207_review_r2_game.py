"""Format 3 on game 2.07.0x: what the review of the real-mod round 2
found, on the game's own tables.

* a store count goes out with the row changes it counts;
* two mods that add the same record key: the higher priority one's is
  used, and the other's changes to that record go out with its clone;
* two mods that append the same element add it once;
* a value naming a record whose add failed is refused.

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


def _skipped(res) -> list[str]:
    return [why for _bi, why in res.refused]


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
    lz = _lazy(tables, "characterinfo")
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
