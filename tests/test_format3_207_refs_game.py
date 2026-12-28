"""A change naming a record whose add was refused is left out with it,
on game 2.07.0x's own tables (the reference catalog, format3_207_refs.REFS).

* the committed catalog is what the generator gives on the copy, every
  value the game has is a key of the tables its member lists, and every
  REFS entry is its member's only target there;
* every member the map lists holds, on every record of the game's base
  table and of every DLC copy of it, a key of the table it names (base
  table or a DLC copy);
* the shapes the real mods that left references dangling used: an item
  group naming a refused item, an item naming a refused gimmick (and a
  group naming that item), a character naming a refused interaction, an
  item naming a refused string, a material list naming a refused drop
  set, a drop naming a refused item, an interaction's child list naming
  a refused interaction (one table, settled), an item group naming a
  refused item group;
* every way a store row or a store's exchange items name an item, an
  inventory a craft tool group names, a drop set an 8-byte number names
  in its low half, and a character's equipment naming a drop set;
* another mod's refused add, numbers that only look like keys, keys a
  DLC copy holds, and one Apply through expand_format3_into_aggregated;
* members the map doesn't list (named ones, conditions, 8-byte halves,
  self pointers, members naming several tables, members the game never
  fills, string ids, u8s) and a variant's tag switched after its payload.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
"""
from __future__ import annotations

import copy
import json
import os
import struct
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import format3_207_catalog as CAT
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

WANT = ("iteminfo", "itemgroupinfo", "stringinfo", "gimmickinfo",
        "interactioninfo", "characterinfo", "dropsetinfo", "multichangeinfo",
        "storeinfo", "patterndescriptioninfo", "itemuseinfo", "inventory",
        "crafttoolgroupinfo")
LABEL = "game 2.07.03"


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


_LAZY: dict[str, object] = {}


def _lazy(tables, stem):
    if stem not in _LAZY:
        lz, why = open_lazy(stem, *tables[stem])
        assert lz is not None, why
        _LAZY[stem] = lz
    return _LAZY[stem]


def _keys(tables, stem) -> set[int]:
    return {r.key for r in _lazy(tables, stem).table.records}


def _dlc_keys(stem) -> set[int]:
    from cdumm.engine.runtime_apply import dlc_copy_keys
    return dlc_copy_keys(GAME, stem)


def _build(tables, stem, *mods: list[dict], failed=None,
           item_keys=None) -> E.TableResult:
    """Build ``stem`` with each mod's intents (mod 1, mod 2, ...: the
    last has the highest priority)."""
    batch = []
    for m, raw in enumerate(mods, start=1):
        for it in _parse_intents_block(copy.deepcopy(raw)):
            batch.append(E.BatchIntent(m, f"mod{m}", len(batch), it))
    body, header = tables[stem]
    return E.build_table_207(f"{stem}.pabgb", body, header, batch,
                             game=LABEL, failed=failed, item_keys=item_keys)


def _failed(tables, stem, res, failed=None) -> dict[int, E.FailedAdd]:
    return E.failed_adds(res, _keys(tables, stem) | _dlc_keys(stem), failed)


def _why(res) -> list[str]:
    return [w for _bi, w in res.refused]


def _clone(src: int, new: int, name: str, *patches: tuple[str, object]
           ) -> dict:
    return {"op": "clone_record", "source_key": src, "new_key": new,
            "patches": [{"path": "string_key", "new": name}]
            + [{"path": p, "new": v} for p, v in patches]}


# refused: the game's record has one place for the three
COOLTIME = {"a": 10000, "b": 20000, "c": 10000}
ITEM_SRC = 2600036        # the item 4216 copies
POT_SRC = 1002182         # the item 4320 copies
GIMMICK_SRC = 1008625     # the gimmick 4320 copies (its 'tail' is refused)
GROUP = 18167             # ItemGroup_Category_Equipment
CHAR = 30507              # the character 3999 gives interactions
ITEM_DROPS = 175001       # DropSet_Faction_Graymane: drop 0 is an item drop
KNOWLEDGE = 175019        # drop 0 is a tag-4 (knowledge) drop
MC = 1                    # multichangeinfo Arrow


# ── the map holds on the game ───────────────────────────────────────────

def _walk(n: C.Node, path: str, out: list) -> None:
    if n.children is None:
        out.append((path, n))
        return
    if n.kind in (C.LIST, C.ARRAY):
        for c in n.children:
            _walk(c, path + "[]", out)
        return
    for name, c in zip(n.names, n.children):
        _walk(c, f"{path}.{name}" if path else name, out)


_NONE = {0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}
BODY, HEAD = ".staticinfobody", ".staticinfoheader"
_DLC: dict[str, dict] = {}


def _dlc_entries() -> dict[str, dict]:
    """DLC name -> file name -> pamt entry, for every DLC folder of the
    install (``dlc/<dlc>/0008/0.pamt``, as ``dlc_copy_keys`` reads)."""
    if not _DLC and (GAME / "dlc").is_dir():
        from cdumm.archive.paz_parse import parse_pamt
        for d in sorted(p for p in (GAME / "dlc").iterdir() if p.is_dir()):
            pamt = d / "0008" / "0.pamt"
            if pamt.is_file():
                ents = parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                                  full_paths=True)
                _DLC[d.name.lower()] = {
                    e.path.rsplit("/", 1)[-1].lower(): e for e in ents}
    return _DLC


def _vanilla(stem) -> tuple[bytes, bytes] | None:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    e = _find_pamt_entry(f"{stem}.pabgb", GAME)
    h = _find_pamt_entry(header_path_for(f"{stem}.pabgb"), GAME)
    if e is None or h is None:
        return None
    return _extract_from_paz(e), _extract_from_paz(h)


def _copies(stem, dlc: bool = True) -> list[tuple[str, object]]:
    """``[(copy name, lazy table)]``: the base table and (``dlc``) every
    DLC copy of ``stem`` (``iteminfo``, ``iteminfo.dlc_01``). A table only
    a DLC has (``factionmanagement``) is that DLC's alone."""
    from cdumm.engine.format3_206 import dlc_only
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.engine.runtime_apply import dlc_only_pair
    from cdumm.engine.table_lazy_206 import open_lazy_dlc
    base = _vanilla(stem)
    only = dlc_only(stem)
    if only is not None:
        assert base is None, stem
        pair = dlc_only_pair(GAME, stem) if dlc else None
        if pair is None:
            return []
        lz, why = open_lazy(stem, *pair)
        assert lz is not None, (stem, why)
        return [(f"{stem}.{only}", lz)]
    assert base is not None, stem
    lz, why = open_lazy(stem, *base)
    assert lz is not None, (stem, why)
    out = [(stem, lz)]
    for name, by_fn in _dlc_entries().items() if dlc else ():
        be, he = by_fn.get(f"{stem}.{name}{BODY}"), by_fn.get(
            f"{stem}.{name}{HEAD}")
        if be is None or he is None:
            continue
        dz, why = open_lazy_dlc(stem, name, _extract_from_paz(be),
                                _extract_from_paz(he), *base)
        assert dz is not None, (stem, name, why)
        out.append((f"{stem}.{name}", dz))
    return out


def _target_keys(stem) -> set[int]:
    """Every key of ``stem``: its base table's (when the game has one)
    and every DLC copy's."""
    keys = _dlc_keys(stem)
    base = _vanilla(stem)
    if base is not None:
        lz, _why = open_lazy(stem, *base)
        if lz is not None:
            keys |= {r.key for r in lz.table.records}
        else:
            from cdumm.semantic.record_header import parse_key_ordinal_index
            idx = parse_key_ordinal_index(base[1], base[0])
            assert idx is not None, stem
            keys |= {e.key for e in idx.entries}
    return keys


#: Members of tables only the DLC has whose few records give them one or
#: two keys: the names of those records in the target table, which say
#: what the member is as three keys do elsewhere.
FEW: dict[tuple[str, str], dict[int, bytes]] = {
    ("factionmanagement", "_needsDataList[].m4"):
        {1012801: b"gimmick_management_needs_box_01"},
    ("factionmanagement", "_workerDataList[].m12[]"):
        {3540: b"NHM_Citizen_3540"},
    ("managementbuffinfo", "_buffWrapper.value.value[].m0"):
        {1000342: b"BuffLevel_Management_AnimationSpeed",
         1000343: b"BuffLevel_Management_StatBuff"},
    # NpcName_Human_* and NpcName_Troll_Scholar
    ("npcnameinfo", "_npcLastNameData.m0[]"):
        {16983: b"Job_Noble", 17134: b"Job_NobleRider"},
    ("npcnameinfo", "_useJobInfoList[]"): {16986: b"Job_Scholar"},
}


@pytest.mark.slow
def test_every_ref_is_a_record_key_on_the_game():
    """Every value at every listed member, on every record of the game's
    base table and of every DLC copy of it: a key of the table it names
    (base or a DLC copy), with at least 3 different keys, or the ones
    ``FEW`` names. The walk's path
    is the engine's (``ref_path``, checked on a sample per copy), and a
    ``view`` reads a byte value or an 8-byte whole number it fits in (a
    member whose elements also hold 4-byte numbers, as buffinfo's buff
    data does, is read only where it fits). On a macOS copy (its
    ``packages`` folder) only the base tables are walked, for misses,
    paths and views: the proof of the DLC copies, and that every member
    is seen with 3 keys, is the Windows install's (the target keys are
    still read from every DLC copy's header)."""
    bad = []
    walk_dlc = GAME.name.lower() != "packages"
    keys: dict[str, set[int]] = {}
    for src, paths in sorted(E.REFS.items()):
        refs = {p: E._refs_at(src, p) for p in paths}
        tops = {p.split(".", 1)[0].split("[", 1)[0] for p in refs}
        for t in {r.target for rs in refs.values() for r in rs}:
            if t not in keys:
                keys[t] = _target_keys(t)
        nodes = dict.fromkeys(refs, 0)
        seen = {(p, i): set() for p, rs in refs.items()
                for i in range(len(rs))}
        fits = dict.fromkeys(seen, False)
        for cp, lz in _copies(src, walk_dlc):
            checked = dict.fromkeys(refs, 0)
            miss = {}
            for rec in lz.table.records:
                root = lz.tree(rec.key)
                for name, c in zip(root.names, root.children):
                    if name not in tops:
                        continue
                    out: list = []
                    _walk(c, name, out)
                    for path, leaf in out:
                        rs = refs.get(path)
                        if rs is None:
                            continue
                        nodes[path] += 1
                        if checked[path] < 25:
                            if E.ref_path(leaf) != path:
                                bad.append((cp, path, "path",
                                            E.ref_path(leaf)))
                            checked[path] += 1
                        for i, ref in enumerate(rs):
                            if ref.view is not None:
                                size = len(leaf.value) \
                                    if leaf.kind == C.BYTES else \
                                    struct.calcsize(leaf.plan[1]) \
                                    if leaf.kind == C.INT else 0
                                if (leaf.kind == C.BYTES or size == 8) \
                                        and ref.view + 4 <= size:
                                    fits[(path, i)] = True
                                elif E._ref_value(leaf, ref) is not None:
                                    bad.append((cp, path, "view", ref.view,
                                                leaf.kind, size))
                            v = E._ref_value(leaf, ref)
                            if v is None or v in _NONE or (
                                    ref.view is None and leaf.kind == C.INT
                                    and v == (1 << 8 * struct.calcsize(
                                        leaf.plan[1])) - 1):
                                continue        # 0 or all ones: no record
                            seen[(path, i)].add(v)
                            if v not in keys[ref.target]:
                                miss.setdefault((path, ref.target), []) \
                                    .append((rec.key, v))
            for (path, target), m in miss.items():
                bad.append((cp, path, target, "miss", len(m), m[:5]))
        for p, rs in refs.items() if walk_dlc else ():
            if not nodes[p]:
                bad.append((src, p, "never seen"))
            for i, ref in enumerate(rs):
                if ref.view is not None and not fits[(p, i)]:
                    bad.append((src, p, ref.target, "view never fits",
                                ref.view))
                few = FEW.get((src, p))
                if few is not None and seen[(p, i)] == set(few):
                    named = {r.key: r.name
                             for _cp, lz in _copies(ref.target)
                             for r in lz.table.records if r.key in few}
                    if named != few:
                        bad.append((src, p, ref.target, "names", named))
                elif len(seen[(p, i)]) < 3:
                    bad.append((src, p, ref.target, ref.tag, ref.sibling_tag,
                                ref.view, "distinct", len(seen[(p, i)])))
    assert not bad, bad[:40]


# ── the shapes the real mods used ───────────────────────────────────────

def test_an_item_group_naming_a_refused_item_is_refused(tables):
    """4216: the item's copy is refused (its cooltime), its six item
    groups named it anyway."""
    item = 990244
    res = _build(tables, "iteminfo", [
        _clone(ITEM_SRC, item, "Refs_Sandals", ("cooltime", COOLTIME))])
    assert item not in res.added and len(res.refused) == 1
    failed = {"iteminfo": _failed(tables, "iteminfo", res)}
    assert set(failed["iteminfo"]) == {item}
    grp = _build(tables, "itemgroupinfo", [
        {"op": "array_append", "key": GROUP, "field": "item_info_list",
         "value": item},
        {"op": "array_append", "key": GROUP, "field": "item_info_list",
         "value": POT_SRC}], failed=failed)
    assert [bi.seq for bi, _w in grp.refused] == [0], grp.refused
    why = grp.refused[0][1]
    assert why.startswith(
        "it names item 990244, which this mod adds, but that add was "
        "refused ("), why
    assert "two values" in why and "so this change was left out" in why
    assert grp.written == {1: 1}


def test_a_refused_gimmick_refuses_its_item_and_the_items_groups(tables):
    """4320: the gimmick's copy is refused (bytes of another game); the item
    naming it, and the item group naming the item, go with it."""
    gim, item = 7520001, 75200001
    g = _build(tables, "gimmickinfo", [
        _clone(GIMMICK_SRC, gim, "Refs_Pot_Gimmick",
               ("tail", {"kind": "Raw", "_b64": "AA=="}))])
    says = "carries this record as bytes"
    assert len(g.refused) == 1 and says in g.refused[0][1]
    failed = {"gimmickinfo": _failed(tables, "gimmickinfo", g)}
    it = _build(tables, "iteminfo", [
        _clone(POT_SRC, item, "Refs_Pot", ("gimmick_info", gim))],
        failed=failed)
    assert item not in it.added and len(it.refused) == 1
    assert "names gimmick 7520001, which this mod adds" in it.refused[0][1]
    failed["iteminfo"] = _failed(tables, "iteminfo", it, failed)
    fa = failed["iteminfo"][item]
    assert fa.via == ("gimmickinfo", gim) and says in fa.why
    grp = _build(tables, "itemgroupinfo", [
        {"key": GROUP, "field": "item_info_list", "op": "list_extend",
         "new": [item]}], failed=failed)
    assert len(grp.refused) == 1
    assert ("names item 75200001, which this mod adds, but that add was "
            "refused because the gimmick 7520001 it names wasn't added "
            "(") in grp.refused[0][1]
    # without the refused gimmick the item is added
    ok = _build(tables, "iteminfo", [
        _clone(POT_SRC, item, "Refs_Pot", ("gimmick_info", GIMMICK_SRC))],
        failed=failed)
    assert item in ok.added and not ok.refused


def test_a_character_naming_a_refused_interaction_is_refused(tables):
    """3999: one interaction copy is refused, the other added; the
    character's list gets only the one that is there."""
    r = _build(tables, "interactioninfo", [
        _clone(303, 1900201, "Refs_Ride_A",
               ("interaction_pivot_list[0].no_such_part", "B_Rider_01")),
        _clone(1000145, 1900202, "Refs_Ride_B")])
    assert r.added == {1900202} and len(r.refused) == 1
    failed = {"interactioninfo": _failed(tables, "interactioninfo", r)}
    assert set(failed["interactioninfo"]) == {1900201}
    ch = _build(tables, "characterinfo", [
        {"key": CHAR, "op": "list_append", "field": "interaction_info_list",
         "new": 1900201},
        {"key": CHAR, "op": "list_append", "field": "interaction_info_list",
         "new": 1900202}], failed=failed)
    assert [bi.seq for bi, _w in ch.refused] == [0], ch.refused
    assert "names interaction 1900201, which this mod adds" in \
        ch.refused[0][1]
    assert ch.written == {1: 1}


def test_an_item_naming_a_refused_string_is_refused(tables):
    """3990: a new string whose key isn't the hash of its text is refused,
    and is counted by its key; the item whose icon names it goes with it."""
    s = 2051751626
    st = _build(tables, "stringinfo", [
        {"op": "new_record", "new_key": s,
         "template": {"key": s, "string_key": "", "is_blocked": 0,
                      "buffer": "ItemIcon_Refs"}}])
    assert len(st.refused) == 1
    failed = {"stringinfo": _failed(tables, "stringinfo", st)}
    assert set(failed["stringinfo"]) == {s}
    it = _build(tables, "iteminfo", [
        _clone(POT_SRC, 991341, "Refs_Angel",
               ("item_icon_list[0].icon_path", s))], failed=failed)
    assert 991341 not in it.added
    assert "names string 2051751626, which this mod adds" in \
        it.refused[0][1]
    assert "is the hash of" in it.refused[0][1]


def test_a_material_list_naming_a_refused_drop_set_is_refused(tables):
    """3364: the drop set copies are refused, the material lists
    naming them go with them."""
    ds = 4_000_000_300
    d = _build(tables, "dropsetinfo", [
        _clone(ITEM_DROPS, ds, "Refs_DS", ("no_such_field", 1))])
    failed = {"dropsetinfo": _failed(tables, "dropsetinfo", d)}
    assert set(failed["dropsetinfo"]) == {ds}
    mc = _build(tables, "multichangeinfo", [
        _clone(MC, 4_000_000_400, "Refs_MC_A",
               ("result_drop_info_list", [ds])),
        _clone(MC, 4_000_000_401, "Refs_MC_B",
               ("result_drop_info_list", [ITEM_DROPS]))], failed=failed)
    assert mc.added == {4_000_000_401}, mc.refused
    assert "names drop set 4000000300, which this mod adds" in \
        mc.refused[0][1]


def test_a_drop_of_a_refused_item_is_refused_and_another_kind_isnt(tables):
    """An item drop's two copies of its item key name the item; a tag-4
    drop holding the same number names something else."""
    item = 990244
    failed = {"iteminfo": {item: E.FailedAdd("its copy was refused",
                                             ((1, "mod1"),))}}
    res = _build(tables, "dropsetinfo", [
        {"key": ITEM_DROPS, "field": "list[0].raw_at_120", "op": "set",
         "new": item},
        {"key": ITEM_DROPS, "field": "list[0].variant.lookup", "op": "set",
         "new": item},
        {"key": KNOWLEDGE, "field": "list[0].m0.v.value.v.m1.value",
         "op": "set", "new": item},
        {"key": KNOWLEDGE, "field": "list[0].m0.v.value.v.m0", "op": "set",
         "new": item}], failed=failed)
    assert [bi.seq for bi, _w in res.refused] == [0, 1], res.refused
    assert all("names item 990244" in w for w in _why(res))
    assert res.written == {1: 2}
    # without the failed add every one is written
    assert not _build(tables, "dropsetinfo", [
        {"key": ITEM_DROPS, "field": "list[0].raw_at_120", "op": "set",
         "new": item}]).refused


def test_a_fixed_material_naming_a_refused_item_is_refused(tables):
    item = 990244
    failed = {"iteminfo": {item: E.FailedAdd("its copy was refused",
                                             ((1, "mod1"),))}}
    res = _build(tables, "multichangeinfo", [
        _clone(MC, 4_000_000_410, "Refs_MC_Item",
               ("fixed_material_data_list[0].item_info", item)),
        _clone(MC, 4_000_000_411, "Refs_MC_Vanilla",
               ("fixed_material_data_list[0].item_info", POT_SRC))],
        failed=failed)
    assert res.added == {4_000_000_411}, res.refused
    assert "names item 990244" in res.refused[0][1]


def test_another_mods_refused_add_is_named_in_the_reason(tables):
    item = 990244
    res = _build(tables, "iteminfo", [
        _clone(ITEM_SRC, item, "Refs_Sandals", ("cooltime", COOLTIME))])
    failed = {"iteminfo": _failed(tables, "iteminfo", res)}
    grp = _build(tables, "itemgroupinfo", [], [
        {"op": "array_append", "key": GROUP, "field": "item_info_list",
         "value": item}], failed=failed)
    assert len(grp.refused) == 1
    assert "names item 990244, which 'mod1' adds" in grp.refused[0][1]


# ── numbers that only look like keys ────────────────────────────────────

def _row(n: int) -> dict:
    """A new stock row of Store_Her_Costume (201), the shape 4216 gives,
    with ``n`` as its amounts."""
    return {"lookup_a": 201, "raw_a": 1000000, "raw_b": 1000000,
            "raw_c": 1, "low_price_threshold_count_116": 4294967295,
            "raw_d": n, "raw_e": n, "order_index_113": 4294967295,
            "flag_a": 1, "flag_b": 0, "flag_c": 1, "is_restore_item": 0,
            "value": {"raw_q": POT_SRC, "disc": 0, "lookup_a": 0,
                      "lookup_b": 0, "lookup_c": 0, "raw_a": 0, "raw_b": 0,
                      "raw_d": 0, "raw_e": 1, "raw_f": 0, "raw_g": 65535,
                      "payload": {"type": "Disc0", "body": POT_SRC}},
            "lookup_b": 0, "lookup_c": 0, "sub_data": None,
            "max_refill_condition_201": 0, "effect_list": []}


def test_a_refused_inventory_touches_no_amount_of_25(tables):
    inv = _build(tables, "inventory", [
        _clone(13, 25, "Refs_Inv",
               ("pushable_item_type_list", [{"item_group": 1}]))])
    failed = {"inventory": _failed(tables, "inventory", inv)}
    assert set(failed["inventory"]) == {25}
    for stem, its in (
            ("dropsetinfo", [{"key": ITEM_DROPS, "field": "list[0].max_amt",
                              "op": "set", "new": 25}]),
            ("iteminfo", [{"key": POT_SRC, "field": "max_stack_count",
                           "op": "set", "new": 25}]),
            ("storeinfo", [{"key": 201, "field": "stock_data_list",
                            "op": "array_append", "value": _row(25)}])):
        res = _build(tables, stem, its, failed=failed)
        assert not res.refused, (stem, res.refused)


def test_a_refused_item_touches_no_stat_of_that_number(tables):
    vanilla = _keys(tables, "iteminfo")
    k = next(x for x in range(100, 128) if x not in vanilla)
    failed = {"iteminfo": {k: E.FailedAdd("refused", ((1, "mod1"),))}}
    res = _build(tables, "iteminfo", [
        {"key": ITEM_SRC, "op": "set", "field":
         "enchant_data_list[0].enchant_stat_data.stat_list_static_level",
         "new": [{"stat": 1000007, "change_mb": k}]}], failed=failed)
    assert not res.refused, res.refused


def test_a_refused_drop_set_is_told_apart_from_a_material_list_key(tables):
    """Drop set D's add was refused, multichangeinfo's D was added: a
    material list's result naming drop set D is refused, an item naming
    material list D isn't."""
    d = 4_000_000_500
    failed = {"dropsetinfo": {d: E.FailedAdd("refused", ((1, "mod1"),))}}
    mc = _build(tables, "multichangeinfo", [
        _clone(MC, d, "Refs_MC_D"),
        _clone(MC, 4_000_000_501, "Refs_MC_E",
               ("result_drop_info_list", [d]))], failed=failed)
    assert mc.added == {d}, mc.refused
    failed["multichangeinfo"] = _failed(tables, "multichangeinfo", mc,
                                        failed)
    assert d not in failed["multichangeinfo"]
    it = _build(tables, "iteminfo", [
        {"key": POT_SRC, "op": "set", "field": "multi_change_info_list",
         "new": [d]}], failed=failed)
    assert not it.refused, it.refused


def test_a_key_a_dlc_copy_holds_is_never_a_failed_add(tables):
    dlc = _dlc_keys("iteminfo") - _keys(tables, "iteminfo")
    if not dlc:
        pytest.skip("no DLC copy of iteminfo with items of its own here")
    key = min(dlc)
    res = _build(tables, "iteminfo", [
        _clone(ITEM_SRC, key, "Refs_Dlc", ("cooltime", COOLTIME))])
    assert len(res.refused) == 1
    assert key not in _failed(tables, "iteminfo", res)


# ── one Apply ───────────────────────────────────────────────────────────

def _apply(tables, tmp_path, mods: dict[str, list[tuple[str, list[dict]]]]
           ) -> tuple[dict, list[str], dict[tuple[str, str], dict]]:
    """One Apply (``expand_format3_into_aggregated``) of ``mods`` (name
    -> [(target file, intents)]; the first has the highest priority):
    the aggregated changes, the warnings, and per (mod, target) what was
    written and refused."""
    from cdumm.engine.format3_apply import expand_format3_into_aggregated
    from cdumm.storage.database import Database
    db = Database(tmp_path / "t.db")
    db.initialize()
    for n, (name, targets) in enumerate(mods.items(), start=1):
        src = tmp_path / f"{name}.json"
        src.write_text(json.dumps({
            "modinfo": {"title": name, "version": "1", "author": "t",
                        "description": "t"},
            "format": 3,
            "targets": [{"file": f, "intents": its} for f, its in targets]}),
            encoding="utf-8")
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority, "
            "json_source) VALUES (?, ?, 'paz', 1, ?, ?)",
            (n, name, 10 - n, str(src)))
    db.connection.commit()
    agg: dict = {}
    warnings: list[str] = []
    refused: list[dict] = []

    def extractor(t):
        return tables.get(t.rsplit("/", 1)[-1].rsplit(".", 1)[0])

    try:
        expand_format3_into_aggregated(agg, {}, db, extractor,
                                       warnings_out=warnings,
                                       refused_206_out=refused)
    finally:
        db.close()
    by = {(r["mod_name"], r["target"]): r for r in refused}
    assert len(by) == len(refused), refused
    return agg, warnings, by


def _op_keys(agg, target) -> list[int]:
    return [op["key"] for c in agg.get(target, ())
            for op in c.get(E.OPS_KEY) or []]


def test_an_apply_builds_items_again_when_their_material_list_fails(
        tables, tmp_path):
    """Mod A copies item I naming material list M, and copies M with a
    patch that is refused; mod B puts I in an item group. Items are
    built first, so I is added in the first build; M then fails, the
    items are built again without I, and B's group change goes too."""
    item, mcl = 75200011, 4_000_000_600
    mods = {
        "A": [("iteminfo.pabgb", [
                  _clone(POT_SRC, item, "Refs_Apply_Item",
                         ("multi_change_info_list", [mcl])),
                  {"key": POT_SRC, "op": "set", "field": "max_stack_count",
                   "new": 77}]),
              ("multichangeinfo.pabgb", [
                  _clone(MC, mcl, "Refs_Apply_MC", ("no_such_field", 1))])],
        "B": [("itemgroupinfo.pabgb", [
                  {"op": "array_append", "key": GROUP,
                   "field": "item_info_list", "value": item},
                  {"op": "array_append", "key": GROUP,
                   "field": "item_info_list", "value": POT_SRC}])],
    }
    agg, _warnings, by = _apply(tables, tmp_path, mods)
    a_item = by[("A", "iteminfo.pabgb")]
    assert a_item["written"] == 1 and a_item["refused"] == 1
    assert "names multichangeinfo record 4000000600, which this mod adds" \
        in a_item["reasons"][0]
    b = by[("B", "itemgroupinfo.pabgb")]
    assert b["written"] == 1 and b["refused"] == 1
    assert "names item 75200011, which 'A' adds, but that add was refused " \
        "because the multichangeinfo record 4000000600 it names wasn't " \
        "added" in b["reasons"][0]
    items = agg["iteminfo.pabgb"]
    ops = [op for c in items for op in c.get(E.OPS_KEY) or []]
    assert [op["key"] for op in ops] == [POT_SRC], ops
    assert item.to_bytes(4, "little") not in b"".join(
        bytes.fromhex(c["patched"]) for c in items)
    groups = agg["itemgroupinfo.pabgb"]
    assert [op["key"] for c in groups for op in c.get(E.OPS_KEY) or []] \
        == [GROUP], groups


def test_an_interactions_child_list_naming_its_refused_copy_is_refused(
        tables, tmp_path):
    """4664: the mod's copy of an interaction is refused, and it unions
    the copy's key into two interactions' child lists. One table names
    its own records: the union is written in the first build, the copy's
    key then fails, and the table is built again without it."""
    new = 1967100
    agg, _w, by = _apply(tables, tmp_path, {"A": [("interactioninfo.pabgb", [
        _clone(303, new, "Refs_Child",
               ("interaction_pivot_list[0].no_such_part", "B_Rider_01")),
        {"key": 1000350, "op": "list_union",
         "field": "_childInteractionInfoList", "new": [new]},
        {"key": 1000351, "op": "list_union",
         "field": "_childInteractionInfoList", "new": [1000182]}])]})
    a = by[("A", "interactioninfo.pabgb")]
    assert a["written"] == 1 and a["refused"] == 2, a
    assert any("names interaction 1967100, which this mod adds" in w
               for w in a["reasons"]), a["reasons"]
    assert _op_keys(agg, "interactioninfo.pabgb") == [1000351]
    assert new.to_bytes(4, "little") not in b"".join(
        bytes.fromhex(c["patched"]) for c in agg["interactioninfo.pabgb"])


def test_an_item_group_naming_a_refused_item_group_is_refused(tables):
    g = next(x for x in range(60000, 65535)       # a 2-byte key
             if x not in _keys(tables, "itemgroupinfo"))
    r = _build(tables, "itemgroupinfo", [
        _clone(18171, g, "Refs_Group", ("no_such_field", 1))])
    assert g not in r.added and len(r.refused) == 1
    failed = {"itemgroupinfo": _failed(tables, "itemgroupinfo", r)}
    assert set(failed["itemgroupinfo"]) == {g}
    res = _build(tables, "itemgroupinfo", [
        {"key": GROUP, "op": "list_append", "field": "_itemGroupInfoList",
         "new": g},
        {"key": GROUP, "op": "list_append", "field": "_itemGroupInfoList",
         "new": 17096}], failed=failed)
    assert [bi.seq for bi, _w in res.refused] == [0], res.refused
    assert f"names item group {g}, which this mod adds" in \
        res.refused[0][1]
    assert res.written == {1: 1}


# ── stores, inventories, 8-byte numbers ─────────────────────────────────

STORE = 3101              # row 0 is an item row (tag 0), item 6001
CHAR_STORE = 4203         # row 0 is a character row (tag 1)


def _store(tables, *its, failed):
    items = _keys(tables, "iteminfo")
    return _build(tables, "storeinfo", list(its), failed=failed,
                  item_keys=lambda: items)


def test_an_existing_store_rows_item_naming_a_refused_item_is_refused(
        tables):
    """Every spelling of a store row's item, an exchange item and a
    store's copy naming the refused item are refused; a vanilla item is
    written; a character row's value is a character, never an item."""
    k = 990244
    assert k not in _keys(tables, "iteminfo")
    failed = {"iteminfo": {k: E.FailedAdd("its cooltime isn't a whole "
                                          "number", ((9, "Sandals"),))}}
    row = "stock_data_list[0].value"
    for its in (
            [{"key": STORE, "op": "set", "field": f"{row}.payload.body",
              "new": k}],
            [{"key": STORE, "op": "set", "field": f"{row}.raw_q", "new": k}],
            [{"key": STORE, "op": "set", "field": f"{row}.raw_q", "new": k},
             {"key": STORE, "op": "set", "field": f"{row}.payload.body",
              "new": k}],
            [{"key": STORE, "op": "set", "new": k,
              "field": "_stockDataList[0].m12.v.value.v.m1.value"}],
            [{"key": STORE, "op": "set", "new": k,
              "field": "_stockDataList[0].m12.v.value.v.m0"}],
            [{"key": STORE, "op": "set", "new": k,
              "field": "exchange_item_info_for_buy"}],
            [{"key": STORE, "op": "set", "new": [k],
              "field": "exchange_item_info_list_for_sell"}]):
        res = _store(tables, *its, failed=failed)
        assert len(res.refused) == len(its), (its, res.refused)
        assert all(w.startswith("it names item 990244, which 'Sandals' adds")
                   for w in _why(res)), (its, _why(res))
        assert not res.written.get(1), its
    ok = _store(tables, {"key": STORE, "op": "set", "new": POT_SRC,
                         "field": f"{row}.payload.body"}, failed=failed)
    assert not ok.refused and ok.written == {1: 1}, ok.refused
    # a store's copy whose row names it: refused, and its key fails
    new = 65000
    c = _store(tables, {"op": "clone_record", "source_key": STORE,
                        "new_key": new, "patches": [
                            {"path": "string_key", "new": "Refs_Store"},
                            {"path": f"{row}.payload.body", "new": k},
                            {"path": f"{row}.raw_q", "new": k}]},
               failed=failed)
    assert new not in c.added and len(c.refused) == 1, c.refused
    assert "names item 990244" in c.refused[0][1]
    assert set(_failed(tables, "storeinfo", c, failed)) == {new}
    # a character row: the same number names a character there
    chars = _keys(tables, "characterinfo")
    who = next(x for x in sorted(chars) if x > 1003768
               and x not in _keys(tables, "iteminfo"))
    failed2 = {"iteminfo": {who: E.FailedAdd("refused", ((1, "mod1"),))}}
    ch = _store(tables, {"key": CHAR_STORE, "op": "set", "new": who,
                         "field": "_stockDataList[0].m12.v.value.v.m1.value"},
                failed=failed2)
    assert not ch.refused and ch.written == {1: 1}, ch.refused


def test_a_craft_tool_group_naming_a_refused_inventory_is_refused(tables):
    inv = _build(tables, "inventory", [
        _clone(13, 25, "Refs_Inv",
               ("pushable_item_type_list", [{"item_group": 1}]))])
    failed = {"inventory": _failed(tables, "inventory", inv)}
    assert set(failed["inventory"]) == {25}
    res = _build(tables, "crafttoolgroupinfo", [
        {"key": 16961, "op": "list_append",
         "field": "_materialInventoryInfoList", "new": 25},
        {"key": 16961, "op": "list_append",
         "field": "_materialInventoryInfoList", "new": 2}], failed=failed)
    assert [bi.seq for bi, _w in res.refused] == [0], res.refused
    assert "names inventory 25, which this mod adds" in res.refused[0][1]
    assert res.written == {1: 1}


def test_a_drop_set_in_the_low_half_of_an_8_byte_number_is_seen(tables):
    """gimmickinfo's drop set list holds 8-byte numbers whose first u32
    is the drop set: one naming the refused drop set is refused whatever
    its high half, a vanilla one is written."""
    d = 4_000_000_900
    failed = {"dropsetinfo": {d: E.FailedAdd("refused", ((1, "mod1"),))}}
    for v in (d, d | 7 << 32):
        res = _build(tables, "gimmickinfo", [
            {"key": 1001304, "op": "set", "field": "_dropSetInfoList.value[0]",
             "new": v}], failed=failed)
        assert len(res.refused) == 1, (hex(v), res.refused)
        assert "names drop set 4000000900" in res.refused[0][1]
    ok = _build(tables, "gimmickinfo", [
        {"key": 1001304, "op": "set", "field": "_dropSetInfoList.value[0]",
         "new": ITEM_DROPS}], failed=failed)
    assert not ok.refused and ok.written == {1: 1}, ok.refused


def test_a_characters_equipment_naming_a_refused_drop_set_is_refused(
        tables):
    """characterinfo's equipment elements hold an item at byte 0 and a
    drop set at byte 4."""
    d = 4_000_000_901
    failed = {"dropsetinfo": {d: E.FailedAdd("refused", ((1, "mod1"),))}}
    lz = _lazy(tables, "characterinfo")
    el = lz.tree(1).children[lz.field_names().index("_equipItemInfoList")] \
        .children[0].children[0].value
    bad = bytearray(el)
    bad[4:8] = d.to_bytes(4, "little")
    good = bytearray(el)
    good[0:4] = POT_SRC.to_bytes(4, "little")
    assert good != el
    res = _build(tables, "characterinfo", [
        {"key": 1, "op": "set", "field": "_equipItemInfoList.v[0]",
         "new": bytes(bad).hex()},
        {"key": 1, "op": "set", "field": "_equipItemInfoList.v[0]",
         "new": bytes(good).hex()}], failed=failed)
    assert [bi.seq for bi, _w in res.refused] == [0], res.refused
    assert "names drop set 4000000901" in res.refused[0][1]
    assert res.written == {1: 1}


def test_an_apply_with_no_refused_add_never_reads_the_keys_again(
        tables, tmp_path, monkeypatch):
    """No add refused: nothing can have failed, so the vanilla and DLC
    keys aren't read for it."""
    from cdumm.engine import format3_apply as FA

    def boom(*_a, **_k):
        raise AssertionError("keys read with no refused add")
    monkeypatch.setattr(FA, "_failed_keys", boom)
    agg, _warnings, by = _apply(tables, tmp_path, {"A": [
        ("iteminfo.pabgb", [{"key": POT_SRC, "op": "set",
                             "field": "max_stack_count", "new": 77}]),
        ("itemgroupinfo.pabgb", [{"op": "array_append", "key": GROUP,
                                  "field": "item_info_list",
                                  "value": POT_SRC}])]})
    assert all(r["refused"] == 0 and r["written"] == 1
               for r in by.values()), by
    assert _op_keys(agg, "iteminfo.pabgb") == [POT_SRC]
    assert _op_keys(agg, "itemgroupinfo.pabgb") == [GROUP]


@pytest.mark.parametrize("live", [True, False], ids=["live", "nowhere"])
def test_with_no_catalog_a_key_another_table_holds_is_still_written(
        tables, tmp_path, monkeypatch, live):
    """A build no reference catalog ships for (or one that doesn't
    load): every member is one that may name any table, so a change
    naming a refused add is left out only when no table of the game
    holds the key. A key that is a gimmick of the game is written; one
    no table holds is refused."""
    monkeypatch.setattr(CAT, "load", lambda _l: {})
    items = _keys(tables, "iteminfo") | _dlc_keys("iteminfo")
    k = next(g for g in sorted(_keys(tables, "gimmickinfo"))
             if g not in items) if live else K_FREE
    agg, _warnings, by = _apply(tables, tmp_path, {"A": [
        ("iteminfo.pabgb", [_clone(ITEM_SRC, k, "Refs_Sandals",
                                   ("cooltime", COOLTIME))]),
        ("itemgroupinfo.pabgb", [{"op": "array_append", "key": GROUP,
                                  "field": "item_info_list",
                                  "value": k}])]})
    assert by[("A", "iteminfo.pabgb")]["refused"] == 1
    grp = by.get(("A", "itemgroupinfo.pabgb"), {"refused": 0, "written": 1})
    if live:
        assert grp["refused"] == 0, grp
        assert _op_keys(agg, "itemgroupinfo.pabgb") == [GROUP]
    else:
        assert grp["refused"] == 1, grp
        assert _op_keys(agg, "itemgroupinfo.pabgb") == []


# ── the catalog (format3_207_catalog) ───────────────────────────────────
# The members that can name a record come from the committed catalog,
# generated from game 2.07.03's own tables. These tests generate it
# again, check every value the game has against it, and write a key
# whose add was refused into the members the REFS map doesn't list.

ROOT = Path(__file__).resolve().parents[1]
POLICY = "2.07.02"
K_FREE = 127999205        # a key no table of the game has


def _tool():
    import importlib.util
    import sys
    name = "derive_ref_catalog_207"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "tools" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def _windows_copy() -> None:
    if GAME.name.lower() == "packages":
        pytest.skip("the catalog is generated from the Windows copy")


@pytest.fixture(scope="module")
def walk():
    """The generator's walk of every table of the copy, base and every
    DLC copy (about five minutes)."""
    _windows_copy()
    T = _tool()
    w = T.collect([GAME], log=lambda _m: None)
    assert not [e for e in w.errors if "didn't decode" in e], w.errors
    return T, w


@pytest.mark.slow
def test_the_catalog_is_what_the_game_gives(walk):
    T, w = walk
    tables, _stats = T.derive(w)
    doc = T.read(ROOT / "schemas" / "refs" / f"{POLICY}.json.gz")
    assert doc["policy"] == T.policy_of(w) == POLICY
    old = doc["tables"]
    diff = [(s, c, old.get(s, {}).get(c), tables.get(s, {}).get(c))
            for s in sorted(set(old) | set(tables))
            for c in sorted(set(old.get(s, {})) | set(tables.get(s, {})))
            if old.get(s, {}).get(c) != tables.get(s, {}).get(c)]
    assert not diff, diff[:20]
    cat = CAT.load(POLICY)
    assert {s: {c: list(e) for c, e in m.items()} for s, m in cat.items()} \
        == tables


@pytest.mark.slow
def test_every_value_in_the_game_is_covered_by_its_entry(walk):
    """Every value at every listed member, in the base table and every
    DLC copy, is a key of every table the member lists. A member listing
    its own table beside others holds its own record's key, the rest
    being keys of the others. A loose member holds keys of each of its
    tables for at least half of its values (and 3 of them; own keys
    counting for the table itself), or for every value of one copy (3
    or more)."""
    _T, w = walk
    keys = w.keys()
    bad = []
    for stem, m in sorted(CAT.load(POLICY).items()):
        for ctx, entry in sorted(m.items()):
            nv = w.vals.get((stem, ctx), set())
            ov = w.own.get((stem, ctx), set())
            if not entry:
                continue
            if entry[0].startswith(CAT.LOOSE):
                # own keys count as keys of the table itself, except at
                # a string id
                lv = nv if (stem, ctx) in w.loc else nv | ov
                for t in (e[len(CAT.LOOSE):] for e in entry):
                    kt = keys.get(t, set())
                    n = len(lv & kt)
                    one = any(len(cv) >= 3 and cv <= kt for cv in
                              w.cvals.get((stem, ctx), {}).values())
                    if not one and (n < 3 or n < 0.5 * len(lv)):
                        bad.append((stem, ctx, t, "loose", n, len(lv)))
                continue
            if stem in entry and len(entry) > 1:
                want = {t: nv for t in entry if t != stem}
            else:
                vals = nv if (stem, ctx) in w.loc else nv | ov
                want = {t: vals for t in entry}
            for t, vals in want.items():
                miss = vals - keys.get(t, set())
                if miss:
                    bad.append((stem, ctx, t, len(miss), sorted(miss)[:5]))
    assert not bad, bad[:20]


@pytest.mark.slow
def test_every_listed_ref_is_its_members_only_target_in_the_catalog(walk):
    """Each REFS entry narrows the contexts it holds on to its own
    target, and each holds on a leaf of the base table or a DLC copy. The
    catalog has the tables with a base; the engine reads REFS itself for
    one only a DLC has, which the test above walks."""
    from cdumm.engine.format3_206 import dlc_only
    _T, w = walk
    cat = CAT.load(POLICY)
    bad = []
    for (stem, ctx), refs in sorted(w.ref_at.items(), key=str):
        (ref,) = {r.target for r in refs}
        if cat.get(stem, {}).get(ctx) != (ref,):
            bad.append((stem, ctx, ref, cat.get(stem, {}).get(ctx)))
    for stem, paths in sorted(E.REFS.items()):
        if dlc_only(stem) is not None:
            assert stem not in cat, stem
            continue
        for path in paths:
            for ref in E._refs_at(stem, path):
                if not w.ref_seen[(stem, path, ref)]:
                    bad.append((stem, path, ref.target, "never holds"))
    assert not bad, bad[:20]


def _concrete(n: C.Node, path: str, out: list) -> None:
    """Every leaf of ``n`` with the field path an intent writes it at."""
    if n.children is None:
        out.append((path, n))
        return
    if n.kind in (C.LIST, C.ARRAY):
        for i, c in enumerate(n.children):
            _concrete(c, f"{path}[{i}]", out)
        return
    for name, c in zip(n.names, n.children):
        _concrete(c, f"{path}.{name}" if path else name, out)


def test_context_paths_agree_on_every_leaf_of_the_game():
    """On every record of the 20 largest tables, the context the check
    reads from a leaf (walking up) is the one the generator gave it
    (walking down)."""
    _windows_copy()
    T = _tool()
    from cdumm.engine.json_patch_handler import _extract_from_paz
    base = T._base_entries(GAME)
    big = sorted((s for s in base if "b" in base[s] and "h" in base[s]),
                 key=lambda s: -base[s]["b"].orig_size)[:20]
    bad, n = [], 0
    for stem in big:
        lz, _why = open_lazy(stem, _extract_from_paz(base[stem]["b"]),
                             _extract_from_paz(base[stem]["h"]))
        if lz is None:
            continue
        for r in lz.table.records:
            out: list = []
            CAT.walk(lz.table.tree(r.key), "", out)
            for ctx, leaf in out:
                n += 1
                if CAT.ctx_of(leaf) != ctx:
                    bad.append((stem, r.key, ctx, CAT.ctx_of(leaf)))
            r.tree = None
    assert n > 1_000_000 and not bad, (n, bad[:10])


# ── probes: a key whose add was refused, where REFS doesn't look ────────

_TBL: dict[str, tuple[bytes, bytes]] = {}
_ALL: list[set[int]] = []


def _tbl(stem) -> tuple[bytes, bytes]:
    if stem not in _TBL:
        got = _vanilla(stem)
        assert got is not None, stem
        _TBL[stem] = got
    return _TBL[stem]


def _all_keys() -> set[int]:
    """Every key of every table of the copy (base and DLC copies)."""
    if not _ALL:
        T = _tool()
        from cdumm.engine.json_patch_handler import _extract_from_paz
        from cdumm.semantic.record_header import parse_key_ordinal_index
        acc: set[int] = set()
        for stem, ent in T._base_entries(GAME).items():
            acc |= _dlc_keys(stem)
            if "b" in ent and "h" in ent:
                idx = parse_key_ordinal_index(_extract_from_paz(ent["h"]),
                                              _extract_from_paz(ent["b"]))
                if idx is not None:
                    acc |= {e.key for e in idx.entries}
        _ALL.append(acc)
    return _ALL[0]


def _gbuild(stem, *mods: list[dict], failed, live: bool = False,
            item_keys=None) -> E.TableResult:
    """Build ``stem`` from the copy; ``live``: with the keys the copy
    has (as an Apply passes them), else strict."""
    batch = []
    for m, raw in enumerate(mods, start=1):
        for it in _parse_intents_block(copy.deepcopy(raw)):
            batch.append(E.BatchIntent(m, f"mod{m}", len(batch), it))
    kw = {}
    if live:
        lk: dict[str, set[int]] = {}

        def live_in(t, v):
            if t not in lk:
                lk[t] = _target_keys(t)
            return v in lk[t]
        kw = {"live_in": live_in, "live_any": lambda v: v in _all_keys()}
    return E.build_table_207(f"{stem}.pabgb", *_tbl(stem), batch,
                             game=LABEL, failed=failed, item_keys=item_keys,
                             **kw)


def _fa(why="refused for the test", mod=(9, "Sandals")):
    return E.FailedAdd(why, (mod,))


def _first(stem, want: str, pick=None):
    """(record key, field path, leaf) of the first leaf whose context
    is ``want`` (and that ``pick`` takes)."""
    lz = _gbuild_lazy(stem)
    for r in lz.table.records:
        out: list = []
        _concrete(lz.tree(r.key), "", out)
        for path, leaf in out:
            if CAT.ctx_of(leaf) == want and (pick is None or pick(leaf)):
                return r.key, path, leaf
    raise AssertionError(f"no {stem} leaf at {want}")


_GL: dict[str, object] = {}


def _gbuild_lazy(stem):
    if stem not in _GL:
        lz, why = open_lazy(stem, *_tbl(stem))
        assert lz is not None, why
        _GL[stem] = lz
    return _GL[stem]


def _entry(stem, ctx):
    return CAT.load(POLICY).get(stem, {}).get(ctx, CAT.UNKNOWN)


def _ctx_ending(stem, tail):
    """The one catalogued context of ``stem`` that is ``tail`` (less its
    leading dot) or ends with it (behind a struct's tag marker)."""
    got = [c for c in CAT.load(POLICY).get(stem, {})
           if c == tail[1:] or c.endswith("}" + tail)]
    assert len(got) == 1, got
    return got[0]


def _refused(res, n=1) -> None:
    assert len(res.refused) == n and not sum(res.written.values()), (
        res.refused, res.written)


def _written(res, n=1) -> None:
    assert not res.refused and sum(res.written.values()) == n, (
        res.refused, res.written)


MISSED = [         # members the REFS map doesn't list (residual probe)
    ("questinfo", "_missionList[0]", 1000038, "missioninfo"),
    ("questinfo", "_startMission", 1000038, "missioninfo"),
    ("gameeventhandler", "_eventCondition", 16975, "conditioninfo"),
    ("gameeventhandler", "_playerCondition", 17124, "conditioninfo"),
    ("gameeventhandler", "_targetCondition", 17124, "conditioninfo"),
    ("missioninfo", "_repeatCondition", 4294966449, "conditioninfo"),
    ("questinfo", "_npcDialogMustCondition", 1000117, "conditioninfo"),
    ("skill", "_usableCondition[0]", 65447, "conditioninfo"),
    ("stageinfo", "_scheduleCompleteCondition", 1004042, "conditioninfo"),
    ("globalstagesequencerinfo", "_playCondition", 1000064,
     "conditioninfo"),
    ("knowledgegroupinfo", "_aiDialogTypeKey", 2, "aidialogtypeinfo"),
    ("knowledgeinfo", "_knowledgeGroupList[0]", 1000424,
     "knowledgegroupinfo"),
    ("characterinfo",
     "_characterInteractionOverrideDataList.v.value[0].m0.value.m0",
     1001873, "interactioninfo"),
    ("factionreblockadinginfo", "_reoccupationQuestDataList[0].m0", 16960,
     "questinfo"),
    ("missioninfo", "_fieldReviveList[0]", 1000157, "fieldreviveinfo"),
    ("missioninfo", "_giveUpFieldReviveList[0]", 1000002,
     "fieldreviveinfo"),
    ("mercenaryinfo", "_statusUIList[0]", 64, "statusinfo"),
    ("reserveslot", "_enableItemGroupList[0]", 1000028, "itemgroupinfo"),
    ("gimmickinfo", "_weakPointEffectDataList.value[0].m0", 1001023,
     "effectinfo"),
    ("characterinfo", "_characterThreatDialogInfo.v", 3002,
     "aidialogstringinfo"),
]


@pytest.mark.parametrize("stem,field,key,target", MISSED,
                         ids=[f"{s}.{f}" for s, f, _k, _t in MISSED])
def test_a_member_refs_misses_naming_a_refused_add_is_refused(
        stem, field, key, target):
    _windows_copy()
    k = 61234 if stem == "reserveslot" else K_FREE     # a u16 there
    assert k not in _all_keys()
    res = _gbuild(stem, [{"key": key, "op": "set", "field": field,
                          "new": k}], failed={target: {k: _fa()}})
    _refused(res)
    assert f" {k}, which 'Sandals' adds" in res.refused[0][1]


def test_a_named_member_is_refused_even_when_the_key_is_live_elsewhere():
    """questinfo's mission members name missions: a refused mission add
    whose key is a live multichangeinfo record is refused there."""
    mc = _target_keys("multichangeinfo")
    k = next(x for x in sorted(mc) if x > 1_000_000
             and x not in _target_keys("missioninfo"))
    for field in ("_missionList[0]", "_startMission"):
        res = _gbuild("questinfo", [{"key": 1000038, "op": "set",
                                     "field": field, "new": k}],
                      failed={"missioninfo": {k: _fa()}}, live=True)
        _refused(res)
        assert f"names mission {k}" in res.refused[0][1]


def test_an_8_byte_half_naming_a_refused_skill_is_refused():
    """itemuseinfo holds skills in the low half of 8-byte numbers."""
    ctxs = [c for c, e in CAT.load(POLICY)["itemuseinfo"].items()
            if c.endswith("@0") and e == ("skill",)]
    assert ctxs
    key, path, leaf = _first("itemuseinfo", ctxs[0][:-2])
    new = (int(leaf.value) & ~0xFFFFFFFF) | K_FREE
    res = _gbuild("itemuseinfo", [{"key": key, "op": "set", "field": path,
                                   "new": new}],
                  failed={"skill": {K_FREE: _fa()}})
    _refused(res)
    assert f"names skill {K_FREE}" in res.refused[0][1]


def test_an_amount_of_25_in_a_drop_is_no_reference():
    """dropsetinfo's raw_40 holds a min and max amount in its halves:
    the low half is no reference, the high half is 0 everywhere in the
    game (a member that may name any table), and 25 is a live
    inventory, so an Apply writes it."""
    failed = {"inventory": {25: _fa()}, "iteminfo": {25: _fa()}}
    res = _gbuild("dropsetinfo", [{"key": ITEM_DROPS, "op": "set",
                                   "field": "list[0].raw_40",
                                   "new": 25 | 25 << 32}], failed=failed,
                  live=True)
    _written(res)


def test_a_self_pointer_names_its_own_table():
    """skill's group key is a skill (its own key in most records): a
    refused skill is refused, its own key written."""
    key, path, _leaf = _first("skill", "_skillGroupKey")
    failed = {"skill": {K_FREE: _fa()}}
    _refused(_gbuild("skill", [{"key": key, "op": "set", "field": path,
                                "new": K_FREE}], failed=failed))
    _written(_gbuild("skill", [{"key": key, "op": "set", "field": path,
                                "new": key}], failed=failed))
    ctx = _ctx_ending("iteminfo", "._inspectDataList.value[].m0")
    assert _entry("iteminfo", ctx) == ("iteminfo",)


def test_a_member_naming_several_tables_refuses_only_a_key_live_nowhere():
    """knowledgeinfo's level data names gimmicks or other tables: a
    refused gimmick that is a live multichangeinfo record can't be told
    apart and is written; one live nowhere is refused; a refused item,
    which the member never names, is written."""
    want = "_knowledgeLevelDataList[].m4[]"
    assert len(_entry("knowledgeinfo", want)) > 1
    key, path, _leaf = _first("knowledgeinfo", want,
                              lambda n: int(n.value) not in _NONE)
    mc = _target_keys("multichangeinfo")
    gi = _target_keys("gimmickinfo")
    dense = next(k for k in sorted(mc) if k > 1_000_000 and k not in gi)

    def build(k, t):
        return _gbuild("knowledgeinfo", [{"key": key, "op": "set",
                                          "field": path, "new": k}],
                       failed={t: {k: _fa()}}, live=True)
    _written(build(dense, "gimmickinfo"))
    _refused(build(K_FREE, "gimmickinfo"))
    _written(build(K_FREE, "iteminfo"))


def test_a_member_with_no_value_in_the_game_refuses_a_key_live_nowhere():
    """A tag-16 drop's slot holds nothing in the game: a refused item
    live nowhere is refused there, one that is a live record of another
    table is written."""
    lz = _gbuild_lazy("dropsetinfo")
    hit = None
    for r in lz.table.records:
        out: list = []
        _concrete(lz.tree(r.key), "", out)
        for path, leaf in out:
            ctx = CAT.ctx_of(leaf)
            if ctx and path.endswith(".m0.v.value.v.m0") \
                    and "m1=16}" in ctx \
                    and _entry("dropsetinfo", ctx) is CAT.UNKNOWN:
                hit = (r.key, path)
                break
        if hit:
            break
    assert hit is not None
    key, path = hit
    mc = _target_keys("multichangeinfo")
    dense = next(k for k in sorted(mc) if k > 1_000_000
                 and k not in _target_keys("iteminfo"))

    def build(k):
        return _gbuild("dropsetinfo", [{"key": key, "op": "set",
                                        "field": path, "new": k}],
                       failed={"iteminfo": {k: _fa()}}, live=True)
    _refused(build(K_FREE))
    _written(build(dense))


def test_a_string_id_holding_its_own_records_key_is_no_reference():
    """Stormsteel: a clone's own description id carries its key; another
    mod's add of that key being refused doesn't refuse the clone."""
    k = 4_000_007_001
    assert k not in _all_keys()
    lz = _gbuild_lazy("iteminfo")
    idx = int(C.get(lz.tree(POT_SRC), "_itemDesc.index").value)
    assert _entry("iteminfo", _ctx_ending("iteminfo",
                                          "._itemDesc.index@4")) == ()
    res = _gbuild("iteminfo", [{
        "op": "clone_record", "source_key": POT_SRC, "new_key": k,
        "patches": [{"path": "string_key", "new": "Refs_Desc"},
                    {"path": "_itemDesc.index",
                     "new": (k & 0xFFFFFFFF) << 32 | idx & 0xFFFFFFFF}]}],
        failed={"iteminfo": {k: _fa()}})
    assert res.added == {k}, res.refused


def test_a_small_key_live_in_another_candidate_is_written():
    """regioninfo's forbidden mercenaries hold u8s: 254, a refused
    knowledge group add but a live record of another table it may
    name, is written."""
    key, path, _leaf = _first("regioninfo", "_forbiddenMercenaryKeyList[]")
    e = _entry("regioninfo", "_forbiddenMercenaryKeyList[]")
    assert e is CAT.UNKNOWN or "knowledgegroupinfo" not in e, e
    assert 254 in _all_keys()
    res = _gbuild("regioninfo", [{"key": key, "op": "set", "field": path,
                                  "new": 254}],
                  failed={"knowledgegroupinfo": {254: _fa()}}, live=True)
    _written(res)


def test_a_member_only_a_dlc_copy_fills_still_names_its_table():
    """globalgameevent's tag-5 execute data holds characters only in the
    DLC copy (the base table has no leaf there): the DLC copy's values
    still make it a member naming characters, so a refused character
    there is refused, not judged as a member that may name any table."""
    ctx = "_executeData.value<5>.value.m3[]"
    e = _entry("globalgameevent", ctx)
    assert e == ("characterinfo",), e
    lz = _gbuild_lazy("globalgameevent")
    for r in lz.table.records:
        out: list = []
        CAT.walk(lz.tree(r.key), "", out)
        assert all(c != ctx for c, _leaf in out), r.key
    failed = {"characterinfo": {K_FREE: _fa()}}
    assert CAT.judge(e, K_FREE, failed, lambda t, v: False,
                     lambda v: v in _all_keys()) == "characterinfo"
    # a live record of another table is no excuse at a one-table member
    chars = _target_keys("characterinfo")
    other = next(k for k in sorted(_all_keys()) if k > 1_000_000
                 and k not in chars)
    assert CAT.judge(e, other, {"characterinfo": {other: _fa()}},
                     lambda t, v: True, lambda v: True) == "characterinfo"


def test_the_largest_loose_member_refuses_only_a_key_live_nowhere():
    """knowledgeinfo's level text ids are nearly all strings (the
    largest loose member by distinct values): a refused string live
    nowhere is refused there, one that is a live record of another
    table is written."""
    want = "_knowledgeLevelDataList[].m9[].m3"
    assert _entry("knowledgeinfo", want) == ("~stringinfo",)
    key, path, _leaf = _first("knowledgeinfo", want,
                              lambda n: int(n.value) not in _NONE)
    strings = _target_keys("stringinfo")
    other = next(k for k in sorted(_target_keys("iteminfo"))
                 if k not in strings and k < 1 << 31)

    def build(k):
        return _gbuild("knowledgeinfo", [{"key": key, "op": "set",
                                          "field": path, "new": k}],
                       failed={"stringinfo": {k: _fa()}}, live=True)
    _refused(build(K_FREE))
    _written(build(other))


HOLES = [   # members round 3's catalog called "not a reference"
    # every base value a character group; dlc_01 holds other values too
    ("factionspawndatainfo", "_patrolSpawnData.value.m1[].m2[].m1[]", 4,
     "charactergroupinfo"),
    # mostly equip types, whose keys are hashes spread over 32 bits
    ("equipslotinfo", "_list[].m0.m8", None, "equiptypeinfo"),
    ("quickslotinfo", "_slotList[].m7", None, "equiptypeinfo"),
    ("equiptypeinfo", "_equipAbleHashList[]", None, "equiptypeinfo"),
]


@pytest.mark.parametrize("stem,ctx,view,target", HOLES,
                         ids=[h[0] for h in HOLES])
def test_a_member_one_copy_or_chance_proves_refuses_a_refused_add(
        stem, ctx, view, target):
    """The verifier's catalog holes: each member names its table
    (loose), so a key whose add was refused and that no table holds is
    refused there, and one that is a live record is written.
    equiptypeinfo's list reads as floats to the writer (which refuses a
    whole number there for that), so it is judged on the catalog."""
    _windows_copy()
    m = ctx + (f"@{view}" if view is not None else "")
    e = _entry(stem, m)
    assert e is not CAT.UNKNOWN and CAT.LOOSE + target in e, e
    key, path, leaf = _first(stem, ctx, lambda n: (
        int.from_bytes(n.value[view:view + 4], "little") if view is not None
        else int(n.value)) not in _NONE)
    assert K_FREE not in _all_keys()
    old = (int.from_bytes(leaf.value[view:view + 4], "little")
           if view is not None else int(leaf.value))
    other = next(v for v in sorted(_target_keys(target))
                 if v != old and v not in _NONE and v < 1 << 32)
    if stem == "equiptypeinfo":
        tk = _target_keys(target)
        assert CAT.judge(e, K_FREE, {target: {K_FREE: _fa()}},
                         lambda t, v: v in tk,
                         lambda v: v in _all_keys()) == target
        assert CAT.judge(e, other, {target: {other: _fa()}},
                         lambda t, v: v in tk,
                         lambda v: v in _all_keys()) is None
        return

    def new(k):
        if view is None:
            return k
        b = bytearray(leaf.value)
        b[view:view + 4] = k.to_bytes(4, "little")
        return b.hex()
    res = _gbuild(stem, [{"key": key, "op": "set", "field": path,
                          "new": new(K_FREE)}],
                  failed={target: {K_FREE: _fa()}}, live=True)
    _refused(res)
    assert f" {K_FREE}, which 'Sandals' adds" in res.refused[0][1]
    assert res.ref_hits == {(1, 0): (target, K_FREE)}
    # a live record of the table (counted failed here): the loose
    # member writes it
    res = _gbuild(stem, [{"key": key, "op": "set", "field": path,
                          "new": new(other)}],
                  failed={target: {other: _fa()}}, live=True)
    _written(res)


# ── a tag switched after its payload (the verifier's probes) ────────────

K_ITEM = 990244          # an item whose add was refused (Sandals)
STOCK = "_stockDataList[0].m12.v.value.v"
DROP = "_list[0].m0.v.value.v"


def _store_failed():
    return {"iteminfo": {K_ITEM: _fa("its cooltime isn't a whole number")}}


def _tree_of(stem, res, key):
    if not res.new_body:
        return _gbuild_lazy(stem).tree(key)
    lz = _gbuild_lazy(stem)
    t2 = C.frame_table(res.new_body, res.new_header or _tbl(stem)[1],
                       lz.table.fields, lz.table.frame.key_size, table=stem)
    return t2.tree(key)


@pytest.mark.parametrize("name,its,refused", [
    ("T1", [("m1.value", K_ITEM), ("m1.tag", 0)], [1]),
    ("T2", [("m1.value", K_ITEM), ("m0", K_ITEM), ("m1.tag", 0)], [2]),
    ("T3", [("m1.tag", 0), ("m1.value", K_ITEM)], [1]),
])
def test_a_store_rows_tag_switched_to_an_item_is_refused(name, its,
                                                         refused):
    """Store 4203's row 0 is a character row (tag 1): a refused item's
    key written there names a character; the intent switching the row
    to an item row (or writing the item after the switch) is refused,
    and nothing in the result names the item."""
    items = _target_keys("iteminfo")
    res = _gbuild("storeinfo", [
        {"key": CHAR_STORE, "op": "set", "field": f"{STOCK}.{f}", "new": v}
        for f, v in its], failed=_store_failed(), item_keys=lambda: items)
    assert [bi.seq for bi, _w in res.refused] == refused, res.refused
    assert "names item 990244, which 'Sandals' adds" in res.refused[0][1]
    row = C.get(_tree_of("storeinfo", res, CHAR_STORE), STOCK)
    if int(C.get(row, "m1.tag").value) == 0:
        assert int(C.get(row, "m1.value").value) != K_ITEM


@pytest.mark.parametrize("name,mods,refused", [
    ("D1", [[("m1.value", K_ITEM), ("m0", K_ITEM), ("m1.tag", 0)]],
     [(1, 2)]),
    ("D2", [[("m1.tag", 0), ("m1.value", K_ITEM), ("m0", K_ITEM)]],
     [(1, 1), (1, 2)]),
    ("D3", [[("m1.value", K_ITEM), ("m0", K_ITEM)], [("m1.tag", 0)]],
     [(2, 2)]),
])
def test_a_drops_tag_switched_to_an_item_is_refused(name, mods, refused):
    """Drop set 175019's drop 0 is a knowledge drop (tag 4): the same,
    by one mod or two; the reason names the mod whose add was refused."""
    res = _gbuild("dropsetinfo", *[
        [{"key": KNOWLEDGE, "op": "set", "field": f"{DROP}.{f}", "new": v}
         for f, v in its] for its in mods], failed=_store_failed())
    assert [(bi.mod_id, bi.seq) for bi, _w in res.refused] == refused, \
        res.refused
    assert all("which 'Sandals' adds" in w for w in _why(res))
    drop = C.get(_tree_of("dropsetinfo", res, KNOWLEDGE), DROP)
    if int(C.get(drop, "m1.tag").value) == 0:
        assert K_ITEM not in (int(C.get(drop, "m1.value").value),
                              int(C.get(drop, "m0").value))
