"""More of DMM's names on game 2.07 tables: the docking, character-copy,
mission UI, drop-set and skill raw-region names, proven on the game's
bytes and applied through ``build_table_207``.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
Each test proves the place a name lands on with data the game ships (or
an old CDUMM reader's values of the same records), then applies a
mod-shaped intent and reads the result back from the new bytes; a name
that isn't proven must be refused with its reason.
"""
from __future__ import annotations

import copy
import os
import struct
import zlib
from collections import Counter
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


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

WANT = ("iteminfo", "dropsetinfo", "characterinfo", "missioninfo",
        "conditioninfo", "stageinfo", "skill", "spawningpoolautospawninfo")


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
    body, header = tables[stem]
    lz, why = open_lazy(stem, body, header)
    assert lz is not None, why
    return lz


def _batch(*mods: list[dict]) -> list[E.BatchIntent]:
    out = []
    for m, raw in enumerate(mods, start=1):
        for i, it in enumerate(_parse_intents_block(copy.deepcopy(raw))):
            out.append(E.BatchIntent(m, f"mod{m}", i, it))
    return out


def _build(tables, stem, *mods) -> E.TableResult:
    """Build ``stem`` with each mod (a Format 3 document): its intents
    name their record by key, given its entry name as a mod would."""
    body, header = tables[stem]
    lz = _lazy(tables, stem)
    lists = []
    for doc in mods:
        its = copy.deepcopy(doc["intents"])
        for it in its:
            it.setdefault("entry", lz.entry_name(it["key"]))
        lists.append(its)
    return E.build_table_207(f"{stem}.pabgb", body, header, _batch(*lists),
                             game="game 2.07.03")


def _tree(tables, stem, res: E.TableResult, key: int) -> C.Node:
    lz = _lazy(tables, stem)
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table=stem)
    return t2.tree(key)


def _py(lz, tree: C.Node, name: str):
    return C.to_py(tree.children[lz.field_names().index(name)])


def _key(lz, name: bytes) -> int:
    return next(r.key for r in lz.table.records if r.name == name)


def _skipped(res: E.TableResult) -> list[str]:
    return [why for _bi, why in res.refused]


# ── iteminfo: DockingChildData ──────────────────────────────────────────

def _old_docking() -> dict[int, dict]:
    """iteminfo_native_parser's docking_child_data on vanilla 2.03."""
    from cdumm.engine import iteminfo_native_parser as P
    from cdumm.semantic.parser import parse_pabgh_index
    fx = FIXTURES / "vanilla_b25116796"
    body = zlib.decompress((fx / "iteminfo.pabgb.zlib").read_bytes())
    header = zlib.decompress((fx / "iteminfo.pabgh.zlib").read_bytes())
    _ks, offs = parse_pabgh_index(header, "iteminfo", body)
    starts = sorted(set(offs.values()))
    fields = P.detect_iteminfo_layout(body, starts)
    if isinstance(fields, tuple):
        fields = fields[-1]
    items = P.parse_iteminfo_from_bytes(body, starts, fields=fields)
    return {int(it["key"]): it["docking_child_data"] for it in items
            if not it.get("_opaque_record")
            and isinstance(it.get("docking_child_data"), dict)}


def test_docking_flags_hold_the_old_readers_values(tables):
    """The three two-valued docking flags hold the old reader's value of
    the same item on every joined item, with enough of each value."""
    old = _old_docking()
    lz = _lazy(tables, "iteminfo")
    names = {"is_item_equip_docking_gimmick": "m8",
             "is_summoner_team": "m12", "is_player_only": "m13"}
    hits = Counter()
    vals: dict[str, Counter] = {n: Counter() for n in names}
    joined = 0
    for r in lz.table.records:
        if r.key not in old:
            continue
        d = _py(lz, lz.tree(r.key), "_dockingChildData")
        if not d or not d.get("flag"):
            continue
        joined += 1
        for n, m in names.items():
            hits[n] += int(old[r.key][n]) == d["value"][m]
            vals[n][d["value"][m]] += 1
    assert joined >= 300, joined
    for n in names:
        assert hits[n] == joined, (n, hits[n], joined)
        common = vals[n].most_common(1)[0][1]
        assert joined - common >= 30, (n, vals[n])


def test_docking_flag_is_written_and_a_constant_only_kept(tables):
    lz = _lazy(tables, "iteminfo")
    lantern = 10026
    d0 = _py(lz, lz.tree(lantern), "_dockingChildData")["value"]
    assert d0["m8"] == 1 and d0["m13"] == 1
    mod = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": lantern, "field": "docking_child_data.is_player_only",
         "op": "set", "new": 0},
        {"key": lantern, "field": "docking_child_data.is_bag_docking",
         "op": "set", "new": d0["m19"]},
        {"key": lantern, "field": "docking_child_data.enable_collision",
         "op": "set", "new": 1 - d0["m20"]},
    ]}
    res = _build(tables, "iteminfo", mod)
    d1 = _py(lz, _tree(tables, "iteminfo", res, lantern),
             "_dockingChildData")["value"]
    # is_player_only fits m13 with only 35 items off the commonest value
    # (under the bar), so like a constant it only keeps what m13 holds
    assert d1["m13"] == 1
    assert d1["m20"] == d0["m20"]
    sk = _skipped(res)
    assert len(sk) == 2, sk
    assert any("35 are off" in w for w in sk), sk
    assert any("placed by position only" in w for w in sk), sk


def test_docking_constant_refused_on_a_new_struct(tables):
    lz = _lazy(tables, "iteminfo")
    key = 1000083
    assert not _py(lz, lz.tree(key), "_dockingChildData").get("flag")
    mod = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "docking_child_data.is_bag_docking",
         "op": "set", "new": 0}]}
    res = _build(tables, "iteminfo", mod)
    sk = _skipped(res)
    assert len(sk) == 1 and "this value is new" in sk[0], sk


def test_equipablehash_is_equipAbleHash(tables):
    lz = _lazy(tables, "iteminfo")
    key = lz.table.records[0].key
    mod = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "equipablehash", "op": "set", "new": 0}]}
    res = _build(tables, "iteminfo", mod)
    assert not res.refused, _skipped(res)
    assert _py(lz, _tree(tables, "iteminfo", res, key), "_equipAbleHash") == 0


# ── iteminfo: the PrefabData export ─────────────────────────────────────

def _shown(lst):
    return [e for e in lst if e["m8"] != 3]


def test_prefab_list_in_dmms_four_names_keeps_the_hidden_elements(tables):
    """A set of the shown elements, as DMM's export gives them, leaves
    the list as it is; an element of another item's prefab is built from
    that element."""
    lz = _lazy(tables, "iteminfo")
    lists = {r.key: _py(lz, lz.tree(r.key), "_prefabDataList")
             for r in lz.table.records}
    key = next(k for k, v in lists.items()
               if len(v) >= 2 and v[-1]["m8"] == 3 and len(_shown(v)) == 1)
    lst = lists[key]
    # a prefab held by one non-hidden element in the whole table
    seen = Counter(tuple(e["m1"]) for v in lists.values() for e in _shown(v))
    other = next(e for k, v in lists.items() if k != key
                 for e in _shown(v)
                 if seen[tuple(e["m1"])] == 1 and e["m6"] == 0
                 and e["m7"] == 0)

    def dmm(e):
        return {"prefab_names": list(e["m1"]),
                "equip_slot_list": list(e["m3"]),
                "tribe_gender_list": list(e["m4"]),
                "is_craft_material": 0}

    same = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "prefab_data_list", "op": "set",
         "new": [dmm(e) for e in _shown(lst)]}]}
    res = _build(tables, "iteminfo", same)
    assert not res.refused, _skipped(res)
    assert _py(lz, _tree(tables, "iteminfo", res, key),
               "_prefabDataList") == lst

    more = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "prefab_data_list", "op": "set",
         "new": [dmm(e) for e in _shown(lst)] + [dmm(other)]}]}
    res = _build(tables, "iteminfo", more)
    assert not res.refused, _skipped(res)
    got = _py(lz, _tree(tables, "iteminfo", res, key), "_prefabDataList")
    assert got == _shown(lst) + [other] + [e for e in lst if e["m8"] == 3]


def test_prefab_of_no_element_is_refused(tables):
    lz = _lazy(tables, "iteminfo")
    key = lz.table.records[0].key
    mod = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "prefab_data_list", "op": "set",
         "new": [{"prefab_names": ["no_such_prefab.pac"],
                  "equip_slot_list": [], "tribe_gender_list": [],
                  "is_craft_material": 0}]}]}
    res = _build(tables, "iteminfo", mod)
    sk = _skipped(res)
    assert len(sk) == 1 and "no element of the game's table" in sk[0], sk


def test_an_intent_nested_in_new_is_refused(tables):
    lz = _lazy(tables, "iteminfo")
    key = lz.table.records[0].key
    mod = {"format": 3, "target": "iteminfo.pabgb", "intents": [
        {"key": key, "field": "enchant_data_list", "op": "set",
         "new": [{"entry": "x", "key": key, "field": "enchant_data_list",
                  "op": "set", "new": []}]}]}
    res = _build(tables, "iteminfo", mod)
    sk = _skipped(res)
    assert len(sk) == 1 and "itself a Format 3 intent" in sk[0], sk


# ── dropsetinfo ─────────────────────────────────────────────────────────

def test_drop_condition_string_is_the_empty_hash(tables):
    lz = _lazy(tables, "dropsetinfo")
    vals = Counter(_py(lz, lz.tree(r.key), "_dropConditionString")
                   for r in lz.table.records)
    assert vals == Counter({E.EMPTY_HASH: len(lz.table.records)})
    key = lz.table.records[0].key
    ok = {"format": 3, "target": "dropsetinfo.pabgb", "intents": [
        {"key": key, "field": "drop_condition_string", "op": "set",
         "new": ""}]}
    res = _build(tables, "dropsetinfo", ok)
    assert not res.refused, _skipped(res)
    bad = {"format": 3, "target": "dropsetinfo.pabgb", "intents": [
        {"key": key, "field": "drop_condition_string", "op": "set",
         "new": "Level > 3"}]}
    sk = _skipped(_build(tables, "dropsetinfo", bad))
    assert len(sk) == 1 and "only the empty text" in sk[0], sk


def test_rates_100_of_a_new_drop_is_derived_or_refused(tables):
    """DMM's drop element gives rates_100 = rates / 10,000 next to the
    rate (2.07 has no slot for it): left out when it is that, refused
    when it isn't."""
    lz = _lazy(tables, "dropsetinfo")
    key = lz.table.records[0].key

    def mod(r100):
        return {"format": 3, "target": "dropsetinfo.pabgb", "intents": [
            {"key": key, "field": "drops", "op": "set", "new": [
                {"item_key": 101, "rates": 540000, "rates_100": r100,
                 "min_amt": 1, "max_amt": 1}]}]}

    res = _build(tables, "dropsetinfo", mod(54))
    assert not res.refused, _skipped(res)
    assert any("rates / 10,000" in n for n in res.notes), res.notes
    t = _tree(tables, "dropsetinfo", res, key)
    drops = t.children[lz.field_names().index("_list")]
    assert len(drops.children) == 1
    rates = N.resolve_in(cls=lz.cls, build=lz.layout,
                         node=drops.children[0], shape="DropSetInfo._list[]",
                         path="rates").node
    assert rates.value == 540000
    sk = _skipped(_build(tables, "dropsetinfo", mod(55)))
    assert len(sk) == 1 and "rates_100" in sk[0], sk


# ── characterinfo: the character-copy names ─────────────────────────────

#: the values the character-copy mods give each name, and the one 2.07
#: field that holds each of them (on Damian's records)
_COPY = {
    "upper_chart.group_lookup": (1767116530,
                                 "_upperActionChartPackageGroupName"),
    "lower_chart.group_lookup": (3755051597,
                                 "_lowerActionChartPackageGroupName"),
    "lookup_24": (2831867940, "_skeletonName"),
    "default_action_action_index": (1287066785, "_defaultActionActionIndex"),
}


def test_character_copy_values_are_held_in_one_field(tables):
    lz = _lazy(tables, "characterinfo")
    fn = lz.field_names()
    for name, (v, field) in _COPY.items():
        where = Counter()
        for r in lz.table.records:
            for f, ch in zip(fn, lz.tree(r.key).children):
                x = C.to_py(ch)
                if isinstance(x, dict) and set(x) == {"v"}:
                    x = x["v"]
                if x == v:
                    where[f] += 1
        assert set(where) == {field}, (name, where)


def test_character_copy_grammar(tables):
    lz = _lazy(tables, "characterinfo")
    kliff = _key(lz, b"Kliff")
    legacy = {"format": 3, "target": "characterinfo.pabgb", "intents": [
        {"key": kliff, "field": "skeleton_name", "op": "set",
         "new": 2831867940},
        {"key": kliff, "field": "upper_chart.group_lookup", "op": "set",
         "new": 1767116530}]}
    res = _build(tables, "characterinfo", legacy)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "characterinfo", res, kliff)
    assert _py(lz, t, "_skeletonName") == 2831867940
    assert _py(lz, t, "_upperActionChartPackageGroupName") == 1767116530

    # 7.6's export is told by f36 / lookup_24, names the older one lacks
    v76 = {"format": 3, "target": "characterinfo.pabgb", "intents": [
        {"key": kliff, "field": "appearance_name", "op": "set",
         "new": 1767116530},
        {"key": kliff, "field": "skeleton_name", "op": "set",
         "new": 3000129643},
        {"key": kliff, "field": "f36", "op": "set", "new": 2},
        {"key": kliff, "field": "lookup_25", "op": "set",
         "new": 3511542393}]}
    res = _build(tables, "characterinfo", v76)
    t = _tree(tables, "characterinfo", res, kliff)
    assert _py(lz, t, "_upperActionChartPackageGroupName") == 1767116530
    gp = _py(lz, t, "_characterGamePlayDataName")
    assert (gp["v"] if isinstance(gp, dict) else gp) == 3000129643
    assert _py(lz, t, "_skeletonName") == \
        _py(lz, lz.tree(kliff), "_skeletonName")
    assert _py(lz, t, "_appearanceName") == \
        _py(lz, lz.tree(kliff), "_appearanceName")
    sk = _skipped(res)
    assert len(sk) == 1 and "3511542393" in sk[0], sk


def test_appearance_name_without_76s_names_is_the_games_field(tables):
    """appearance_name is a real 2.07 field: only a mod in DMM 7.6's
    export (f36 or lookup_24 named) means the upper action chart by it."""
    lz = _lazy(tables, "characterinfo")
    kliff = _key(lz, b"Kliff")
    damian = _py(lz, lz.tree(_key(lz, b"Damian")), "_appearanceName")
    mod = {"format": 3, "target": "characterinfo.pabgb", "intents": [
        {"key": kliff, "field": "appearance_name", "op": "set",
         "new": damian}]}
    res = _build(tables, "characterinfo", mod)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "characterinfo", res, kliff)
    assert _py(lz, t, "_appearanceName") == damian
    assert _py(lz, t, "_upperActionChartPackageGroupName") == \
        _py(lz, lz.tree(kliff), "_upperActionChartPackageGroupName")


def test_76s_names_in_a_character_copys_patches(tables):
    """A 7.6 character copy (new_record) gives appearance_name and f36 in
    its patches: they are the mod's names as much as a set's, so the copy's
    upper action chart is written, not its _appearanceName."""
    lz = _lazy(tables, "characterinfo")
    kliff = _key(lz, b"Kliff")
    damian = _py(lz, lz.tree(_key(lz, b"Damian")),
                 "_upperActionChartPackageGroupName")
    gender = _py(lz, lz.tree(kliff), "_gender")
    new = 4_000_000_321
    its = [{"op": "new_record", "source_key": kliff, "new_key": new,
            "new_name": "Kliff_Review_Copy", "patches": [
                {"field": "appearance_name", "new": damian},
                {"field": "f36", "new": gender}]}]
    body, header = tables["characterinfo"]
    res = E.build_table_207("characterinfo.pabgb", body, header,
                            _batch(its), game="game 2.07.03")
    assert not res.refused, _skipped(res)
    t = _tree(tables, "characterinfo", res, new)
    up = _py(lz, t, "_upperActionChartPackageGroupName")
    assert (up["v"] if isinstance(up, dict) else up) == damian
    assert _py(lz, t, "_appearanceName") == \
        _py(lz, lz.tree(kliff), "_appearanceName")


# ── missioninfo: _uiDesc ────────────────────────────────────────────────

def test_ui_desc_slots_hold_their_kind_of_key(tables):
    mi, ci, si = (_lazy(tables, s) for s in
                  ("missioninfo", "conditioninfo", "stageinfo"))
    conds = {r.key for r in ci.table.records}
    stages = {r.key for r in si.table.records}
    at16, lst = Counter(), Counter()
    for r in mi.table.records:
        u = _py(mi, mi.tree(r.key), "_uiDesc")
        v = struct.unpack_from("<I", bytes(u["m0"]), 16)[0]
        if v:
            at16[v in conds] += 1
        for x in u["m1"]:
            lst[x in stages] += 1
    assert at16[True] >= 1000 and at16[False] == 0, at16
    assert lst[True] >= 1000 and lst[False] == 0, lst


def test_ui_desc_names_are_written(tables):
    lz = _lazy(tables, "missioninfo")
    key = 1001689
    mod = {"format": 3, "target": "missioninfo.pabgb", "intents": [
        {"key": key, "field": "ui_desc.lookup_b", "op": "set", "new": 0},
        {"key": key, "field": "ui_desc.list_a", "op": "set", "new": []},
        {"key": key, "field": "ui_desc.flag_a", "op": "set", "new": 1}]}
    res = _build(tables, "missioninfo", mod)
    u = _py(lz, _tree(tables, "missioninfo", res, key), "_uiDesc")
    assert bytes(u["m0"])[16:20] == b"\0\0\0\0" and u["m1"] == []
    sk = _skipped(res)
    assert len(sk) == 1 and "flag_a" in sk[0], sk


# ── skill: DMM's raw byte region ────────────────────────────────────────

def test_buff_data_raw_is_placed_by_its_context(tables):
    lz = _lazy(tables, "skill")
    key = 11810
    tree = lz.tree(key)
    payload = b"".join(c.encode() for c in tree.children)
    lst = tree.children[lz.field_names().index("_useResourceStatList")]
    elem = lst.children[0].encode()
    at = payload.index(elem)
    lo, hi = max(0, at - 40), at + len(elem) + 40
    old = payload[lo:hi]
    new = bytearray(old)
    new[at - lo + 4] ^= 0x01
    mod = {"format": 3, "target": "skill.pabgb", "intents": [
        {"key": key, "field": "_buff_data_raw", "op": "set",
         "old": old.hex(), "new": bytes(new).hex()}]}
    res = _build(tables, "skill", mod)
    assert not res.refused, _skipped(res)
    t = _tree(tables, "skill", res, key)
    got = t.children[lz.field_names().index("_useResourceStatList")]
    want = bytearray(elem)
    want[4] ^= 0x01
    assert got.children[0].encode() == bytes(want)

    gone = bytearray(old)
    gone[0] ^= 0xFF
    gone[-1] ^= 0xFF
    bad = {"format": 3, "target": "skill.pabgb", "intents": [
        {"key": key, "field": "_buff_data_raw", "op": "set",
         "old": bytes(gone).hex(), "new": bytes(new).hex()}]}
    sk = _skipped(_build(tables, "skill", bad))
    assert len(sk) == 1 and "aren't in this record" in sk[0], sk


# ── spawningpoolautospawninfo ───────────────────────────────────────────

def test_spawn_raw_names_are_refused(tables):
    lz = _lazy(tables, "spawningpoolautospawninfo")
    key = next(r.key for r in lz.table.records
               if _py(lz, lz.tree(r.key), "_spawnList"))
    mod = {"format": 3, "target": "spawningpoolautospawninfo.pabgb",
           "intents": [{"key": key, "field": "_spawnList[0].raw_e",
                        "op": "set", "new": 50.0}]}
    sk = _skipped(_build(tables, "spawningpoolautospawninfo", mod))
    assert len(sk) == 1 and "raw_a..raw_g" in sk[0], sk
