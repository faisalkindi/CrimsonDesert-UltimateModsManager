"""DMM's names on game 2.07 tables, proven on the game's bytes and
applied through ``build_table_207``.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
Every name below was taken from what real mods write; each test proves
the place the name lands on with data the game ships (or an old CDUMM
reader's values of the same records), then applies a mod-shaped intent
and reads the result back from the new bytes.
"""
from __future__ import annotations

import copy
import os
import struct
import zlib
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

WANT = ("iteminfo", "dropsetinfo", "characterinfo", "storeinfo",
        "multichangeinfo", "itemgroupinfo", "gimmickinfo", "buffinfo",
        "inventory")


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    """The base tables, found the way Apply finds them."""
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


def _build(tables, stem, *mods, **kw) -> E.TableResult:
    body, header = tables[stem]
    return E.build_table_207(f"{stem}.pabgb", body, header, _batch(*mods),
                             game="game 2.07.03", **kw)


def _tree(tables, stem, res: E.TableResult, key: int) -> C.Node:
    lz = _lazy(tables, stem)
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table=stem)
    return t2.tree(key)


def _field(lz, tree: C.Node, name: str) -> C.Node:
    return tree.children[lz.field_names().index(name)]


# ── iteminfo: drop_default_data (the socket mods) ───────────────────────

def _old_drop_default_data() -> dict[int, dict]:
    """iteminfo_native_parser's drop_default_data on vanilla 2.03."""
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
    return {int(it["key"]): it["drop_default_data"] for it in items
            if not it.get("_opaque_record")
            and isinstance(it.get("drop_default_data"), dict)}


def test_the_socket_names_hold_on_the_games_bytes(tables):
    """Each DMM socket name, resolved by the aliases, holds the old
    reader's value of the same item on >= 99% of the joined items."""
    old = _old_drop_default_data()
    lz = _lazy(tables, "iteminfo")
    names = {"drop_enchant_level": lambda o: o["drop_enchant_level"],
             "socket_item_list": lambda o: list(o["socket_item_list"]),
             "add_socket_material_item_list": lambda o: [
                 (e["item"], e["value"])
                 for e in o["add_socket_material_item_list"]],
             "socket_valid_count": lambda o: o["socket_valid_count"],
             "use_socket": lambda o: o["use_socket"]}
    hits = dict.fromkeys(names, 0)
    joined = 0
    distinct: dict[str, set] = {n: set() for n in names}
    for r in lz.table.records:
        if r.key not in old:
            continue
        tree = lz.tree(r.key)
        opt = _field(lz, tree, "_dropDefaultData")
        if len(opt.children) < 2:
            continue
        joined += 1
        for nm, want in names.items():
            res = N.resolve(cls=lz.cls, build=lz.layout, game="game 2.07",
                            stem="iteminfo", field_names=lz.field_names(),
                            tree=tree, path=f"drop_default_data.{nm}")
            assert not res.positional, nm
            n = res.node
            if n.kind == C.LIST and nm == "add_socket_material_item_list":
                got = []
                for el in n.children:
                    i = N.resolve_in(cls=lz.cls, build=lz.layout, node=el,
                                     shape=res.shape + "[]", path="item")
                    v = N.resolve_in(cls=lz.cls, build=lz.layout, node=el,
                                     shape=res.shape + "[]", path="value")
                    got.append((
                        struct.unpack_from("<I", el.value,
                                           i.view.offset)[0],
                        struct.unpack_from("<Q", el.value,
                                           v.view.offset)[0]))
            elif n.kind == C.LIST:
                got = [c.value for c in n.children]
            else:
                got = n.value
            distinct[nm].add(repr(got))
            hits[nm] += got == want(old[r.key])
    assert joined >= 1000, joined
    for nm in names:
        assert hits[nm] >= 0.99 * joined, (nm, hits[nm], joined)
    # the values aren't one constant: the join tells the places apart
    assert len(distinct["socket_valid_count"]) >= 4
    assert len(distinct["use_socket"]) == 2
    assert len(distinct["add_socket_material_item_list"]) >= 5


def _socket_mod(key: int, entry: str) -> list[dict]:
    """The intents pinapana's socket mods write (DMM's export)."""
    return [
        {"entry": entry, "key": key,
         "field": "drop_default_data.add_socket_material_item_list",
         "op": "set", "new": [{"item": 1, "value": v}
                              for v in (500, 1000, 2000, 3000, 4000)]},
        {"entry": entry, "key": key,
         "field": "drop_default_data.socket_valid_count", "op": "set",
         "new": 5},
        {"entry": entry, "key": key, "field": "drop_default_data.use_socket",
         "op": "set", "new": 1},
    ]


def test_a_socket_mod_applies(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    entry = lz.entry_name(key)
    res = _build(tables, "iteminfo", _socket_mod(key, entry))
    assert not res.refused, res.refused
    tree = _tree(tables, "iteminfo", res, key)
    dd = _field(lz, tree, "_dropDefaultData").children[1]
    assert [struct.unpack("<IQ", e.value) for e in dd.children[2].children] \
        == [(1, v) for v in (500, 1000, 2000, 3000, 4000)]
    assert dd.children[4].value == 5
    assert dd.children[5].value == 1


def test_a_socket_element_must_name_every_part(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    mod = [{"entry": lz.entry_name(key), "key": key,
            "field": "drop_default_data.add_socket_material_item_list",
            "op": "set", "new": [{"item": 1}]}]
    res = _build(tables, "iteminfo", mod)
    assert len(res.refused) == 1
    assert "must give every part of its 12 bytes" in res.refused[0][1]
    assert "item, value" in res.refused[0][1]


# ── iteminfo: enchant, price, passive skill, prefab and icon lists ──────

def _flat_bytes(x) -> bytes:
    return bytes.fromhex(x) if isinstance(x, str) else bytes(x)


def test_the_iteminfo_list_names_hold_on_the_games_bytes(tables):
    """The old reader's EnchantData / ItemPriceInfo / PassiveSkillLevel /
    PrefabData / ItemIconData of vanilla 2.03, joined by key (elements
    by position), against the places the aliases name on the game."""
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
    old = {int(it["key"]): it
           for it in P.parse_iteminfo_from_bytes(body, starts, fields=fields)
           if not it.get("_opaque_record")}
    lz = _lazy(tables, "iteminfo")
    tot: dict[str, int] = {}
    hit: dict[str, int] = {}

    def chk(name, got, want):
        tot[name] = tot.get(name, 0) + 1
        hit[name] = hit.get(name, 0) + (got == want)

    def res(tree, path):
        r = N.resolve(cls=lz.cls, build=lz.layout, game="game 2.07",
                      stem="iteminfo", field_names=lz.field_names(),
                      tree=tree, path=path)
        assert not r.positional, path
        return r

    def items(r):
        n = r.node
        if n.kind == C.OPT:
            return n.children[1].children if len(n.children) > 1 else []
        return n.children

    def part(r, el, name):
        v = N.resolve_in(cls=lz.cls, build=lz.layout, node=el,
                         shape=r.shape + "[]", path=name)
        raw = _flat_bytes(el.value) if el.kind == C.BYTES \
            else struct.pack("<Q", el.value)
        return struct.unpack_from(E._INT_FMT[v.view.ntype], raw,
                                  v.view.offset)[0]

    for rec in lz.table.records:
        o = old.get(rec.key)
        if o is None:
            continue
        tree = lz.tree(rec.key)
        oel = o.get("enchant_data_list") or []
        try:
            n_el = len(items(res(tree, "enchant_data_list")))
        except N.NameRefused:
            n_el = 0
        if oel and n_el == len(oel):
            for i, oe in enumerate(oel):
                p = f"enchant_data_list[{i}]"
                chk("level", res(tree, f"{p}.level").node.value, oe["level"])
                bp = res(tree, f"{p}.buy_price_list")
                chk("buy_price_list", [
                    (part(bp, e, "key"), part(bp, e, "price.price"),
                     part(bp, e, "price.sym_no"),
                     part(bp, e, "price.item_info_wrapper"))
                    for e in bp.node.children], [
                    (z["key"], z["price"]["price"], z["price"]["sym_no"],
                     z["price"]["item_info_wrapper"])
                    for z in oe["buy_price_list"]])
                eb = res(tree, f"{p}.equip_buffs")
                chk("equip_buffs", [(part(eb, e, "buff"), part(eb, e, "level"))
                                    for e in eb.node.children],
                    [(z["buff"], z["level"]) for z in oe["equip_buffs"]])
                for nm in ("max_stat_list", "regen_stat_list",
                           "stat_list_static", "stat_list_static_level"):
                    sl = res(tree, f"{p}.enchant_stat_data.{nm}")
                    chk(nm, [(part(sl, e, "stat"), part(sl, e, "change_mb"))
                             for e in sl.node.children],
                        [(z["stat"], z["change_mb"])
                         for z in oe["enchant_stat_data"][nm]])
        pl = res(tree, "price_list")
        if len(pl.node.children) == len(o.get("price_list") or []):
            for e, z in zip(pl.node.children, o["price_list"]):
                chk("price_list.key", part(pl, e, "key"), z["key"])
                chk("price_list.item_info_wrapper",
                    part(pl, e, "price.item_info_wrapper"),
                    z["price"]["item_info_wrapper"])
        try:
            ps = res(tree, "equip_passive_skill_list")
            got = [(part(ps, e, "skill"), part(ps, e, "level"))
                   for e in items(ps)]
        except N.NameRefused:
            got = []
        chk("equip_passive_skill_list", got,
            [(z["skill"], z["level"])
             for z in o.get("equip_passive_skill_list") or []])
        opd = o.get("prefab_data_list") or []
        pd = res(tree, "prefab_data_list").node
        if len(pd.children) == len(opd):
            for i, z in enumerate(opd):
                p = f"prefab_data_list[{i}]"
                sc = res(tree, f"{p}.scale")
                assert sc.transform == "f32list"
                chk("scale", list(struct.unpack("<3f", sc.node.value)),
                    [float(x) for x in z["scale"]])
                for nm in ("prefab_names", "tribe_gender_list",
                           "equip_slot_list"):
                    chk(nm, [c.value for c in res(tree, f"{p}.{nm}")
                             .node.children], list(z[nm]))
                chk("unk_flag_b", res(tree, f"{p}.unk_flag_b").node.value,
                    z["unk_flag_b"])
                chk("prefab_data_type",
                    res(tree, f"{p}.prefab_data_type").node.value,
                    z["unk_flag_c"])
                chk("animation_path_list", [
                    c.value for c in res(tree, f"{p}.animation_path_list")
                    .node.children], list(z["animation_path_list"]))
        oic = o.get("item_icon_list") or []
        ic = res(tree, "item_icon_list").node
        if len(ic.children) == len(oic):
            for i, z in enumerate(oic):
                chk("icon_path",
                    res(tree, f"item_icon_list[{i}].icon_path").node.value,
                    z["icon_path"])
                if "unk_a" in z:
                    chk("icon unk_a",
                        res(tree, f"item_icon_list[{i}].unk_a").node.value,
                        z["unk_a"])
        odd = o.get("drop_default_data")
        dd = lz.tree(rec.key).children[
            lz.field_names().index("_dropDefaultData")]
        if isinstance(odd, dict) and len(dd.children) == 2:
            dsi = C.to_py(res(tree, "drop_default_data.default_sub_item")
                          .node)
            ods = odd["default_sub_item"]
            chk("default_sub_item", (dsi["tag"], dsi.get("value")),
                (ods["type_id"], ods["value"]))
    for nm, n in tot.items():
        assert n >= 1000 or nm in ("unk_flag_b",), (nm, n)
        assert hit[nm] >= 0.99 * n, (nm, hit[nm], n)
    assert tot["default_sub_item"] == hit["default_sub_item"] == 1054


def _item_mod(key: int, entry: str, field: str, new, op: str = "set"):
    return {"entry": entry, "key": key, "field": field, "op": op,
            "new": new}


def test_price_enchant_and_passive_skill_values_apply(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    price = {"key": 1, "price": {"price": 12345, "sym_no": 0,
                                 "item_info_wrapper": 1}}
    mod = [_item_mod(key, e, "price_list", [price]),
           _item_mod(key, e, "enchant_data_list[0].buy_price_list", [price]),
           _item_mod(key, e, "enchant_data_list[1].enchant_stat_data",
                     {"max_stat_list": [], "regen_stat_list": [],
                      "stat_list_static": [{"stat": 1000002,
                                            "change_mb": 9000}],
                      "stat_list_static_level": [{"stat": 1000010,
                                                  "change_mb": -3}]}),
           _item_mod(key, e, "enchant_data_list[2].equip_buffs",
                     [{"buff": 1000141, "level": 2}]),
           _item_mod(key, e, "equip_passive_skill_list",
                     [{"skill": 70138, "level": 3}])]
    res = _build(tables, "iteminfo", mod)
    assert not res.refused, res.refused
    tree = _tree(tables, "iteminfo", res, key)
    want = struct.pack("<IQII", 1, 12345, 0, 1)
    assert [bytes(x.value) for x in
            _field(lz, tree, "_priceList").children] == [want]
    ench = _field(lz, tree, "_enchantDataList").children[1].children
    assert [bytes(x.value) for x in
            ench[0].children[0].children[2].children] == [want]
    sd = ench[1].children[0].children[1]
    assert [bytes(x.value) for x in sd.children[2].children] == \
        [struct.pack("<Iq", 1000002, 9000)]
    assert [bytes(x.value) for x in sd.children[3].children] == \
        [struct.pack("<Ib", 1000010, -3)]
    assert [x.value for x in ench[2].children[0].children[3].children] == \
        [1000141 | 2 << 32]
    ps = _field(lz, tree, "_equipPassiveSkillList").children[1]
    assert [x.value for x in ps.children] == [70138 | 3 << 32]


def test_the_cooltime_triplet_is_one_value(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "cooltime.a", 1000),
        _item_mod(key, e, "cooltime.b", 1000),
        _item_mod(key, e, "cooltime.c", 1000),
        _item_mod(key, e, "max_charged_useable_count", 4)])
    assert not res.refused, res.refused
    tree = _tree(tables, "iteminfo", res, key)
    ct = _field(lz, tree, "_cooltime").children[1]
    assert struct.unpack("<3Q", ct.value) == (1000, 1000, 1000)
    mc = _field(lz, tree, "_maxChargedUseableCount")
    assert struct.unpack("<3I", mc.value) == (4, 4, 4)
    # one name alone sets all three (Ultimate_Lantern_Reborn's cooltime)
    res = _build(tables, "iteminfo", [_item_mod(key, e, "cooltime", 1)])
    assert not res.refused, res.refused
    ct = _field(lz, _tree(tables, "iteminfo", res, key), "_cooltime")
    assert struct.unpack("<3Q", ct.children[1].value) == (1, 1, 1)


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_two_values_for_the_cooltime_group_write_neither(tables, order):
    """A mod giving a=1 and b=2 has neither written, in either order:
    the triplet keeps the game's value (no value the mod didn't give)."""
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    before = _field(lz, lz.tree(key), "_cooltime").children[1].value
    a, b = order
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "cooltime.a", a),
        _item_mod(key, e, "cooltime.b", b),
        _item_mod(key, e, "max_charged_useable_count", 4)])
    assert len(res.refused) == 2
    assert all("two values" in why for _bi, why in res.refused)
    tree = _tree(tables, "iteminfo", res, key)
    assert _field(lz, tree, "_cooltime").children[1].value == before
    mc = _field(lz, tree, "_maxChargedUseableCount")
    assert struct.unpack("<3I", mc.value) == (4, 4, 4)


def test_a_typed_part_refuses_a_value_out_of_its_range(tables):
    """change_mb (i8) takes -128..127 and an equip buff's level (u32)
    0..2**32-1; nothing out of range is wrapped (200 would read -56)."""
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    for val in (128, 200, 255, -129):
        res = _build(tables, "iteminfo", [_item_mod(
            key, e, "enchant_data_list[1].enchant_stat_data",
            {"max_stat_list": [], "regen_stat_list": [],
             "stat_list_static": [],
             "stat_list_static_level": [{"stat": 1000010,
                                         "change_mb": val}]})])
        assert len(res.refused) == 1, val
        assert "doesn't fit a i8 (-128 to 127)" in res.refused[0][1]
    res = _build(tables, "iteminfo", [_item_mod(
        key, e, "enchant_data_list[2].equip_buffs",
        [{"buff": 1000141, "level": -1}])])
    assert len(res.refused) == 1
    assert "doesn't fit a u32" in res.refused[0][1]


def _prefab(**kw):
    el = {"scale": [1.0, 1.0, 1.0], "prefab_names": [818953538],
          "animation_path_list": [], "equip_slot_list": [],
          "tribe_gender_list": [], "docking_prefab_switch_name": 3938836851,
          "use_gimmick_prefab": 0, "is_craft_material": 0,
          "prefab_data_type": 3}
    el.update(kw)
    return el


def test_a_prefab_element_takes_only_zero_flags(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "prefab_data_list", [_prefab()])])
    assert not res.refused, res.refused
    pd = _field(lz, _tree(tables, "iteminfo", res, key), "_prefabDataList")
    el = pd.children[0]
    assert el.children[0].value == struct.pack("<3f", 1.0, 1.0, 1.0)
    assert [c.value for c in el.children[1].children] == [818953538]
    assert [c.value for c in el.children[5:]] == [3938836851, 0, 0, 3]
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "prefab_data_list", [_prefab(is_craft_material=1)])])
    assert len(res.refused) == 1
    assert "only 0" in res.refused[0][1]
    assert "which one isn't proven" in res.refused[0][1]
    assert "has no place" not in res.refused[0][1]


def test_two_names_of_one_prefab_slot_given_two_values(tables):
    """docking_prefab_switch_name and unk_prefab_hash are one u32, and
    prefab_data_type and unk_flag_c one u8: two values are refused, in
    one element or in two intents; one value is fine."""
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    res = _build(tables, "iteminfo", [_item_mod(
        key, e, "prefab_data_list", [_prefab(unk_prefab_hash=5)])])
    assert len(res.refused) == 1
    assert "two values" in res.refused[0][1]
    res = _build(tables, "iteminfo", [_item_mod(
        key, e, "prefab_data_list", [_prefab(unk_flag_c=3)])])
    assert not res.refused, res.refused
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "prefab_data_list[0].prefab_data_type", 3),
        _item_mod(key, e, "prefab_data_list[0].unk_flag_c", 1)])
    assert len(res.refused) == 2
    assert all("two values" in why for _bi, why in res.refused)


# ── NPC Wardrobe Unlocked's grammar: drop sets, rewards, recipes ────────

def _item_drop_sets(lz) -> dict[int, int]:
    """dropsetinfo keys of the sets named Item(K,a,b,c); -> K."""
    import re
    out = {}
    for r in lz.table.records:
        m = re.fullmatch(r"Item\((\d+),\d+,\d+,\d+\);",
                         lz.entry_name(r.key) or "")
        if m:
            out[r.key] = int(m.group(1))
    return out


def _drop_item(lz, tree: C.Node) -> tuple[int, int]:
    el = _field(lz, tree, "_list").children[0]
    inner = C.to_py(el)["m0"]["v"]["value"]["v"]
    return inner["m0"], inner["m1"]["value"]


def test_a_drop_sets_item_key_is_held_twice(tables):
    lz = _lazy(tables, "dropsetinfo")
    sets = _item_drop_sets(lz)
    assert len(sets) > 10_000
    for key, item in sets.items():
        tree = lz.tree(key)
        if len(_field(lz, tree, "_list").children) == 1:
            assert _drop_item(lz, tree) == (item, item), key


def test_a_dmm_drop_set_clone_applies(tables):
    lz = _lazy(tables, "dropsetinfo")
    src = next(iter(_item_drop_sets(lz)))
    new_key = max(r.key for r in lz.table.records) + 1
    clone = {"op": "clone_record", "source_key": src, "new_key": new_key,
             "patches": [
                 {"path": "string_key", "new": "Item(883000126,1,1,0);"},
                 {"path": "list[0].variant.lookup", "new": 883000126},
                 {"path": "list[0].raw_at_120", "new": 883000126},
                 {"path": "original_string",
                  "new": "Item(883000126,1,1,0);"}]}
    res = _build(tables, "dropsetinfo", [clone])
    assert not res.refused, res.refused
    assert new_key in res.added
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table="dropsetinfo")
    assert _drop_item(lz, t2.tree(new_key)) == (883000126, 883000126)
    assert t2.record(new_key).name == b"Item(883000126,1,1,0);"
    # one copy given a different value than the other: refused
    clone["patches"][1]["new"] = 883000127
    res = _build(tables, "dropsetinfo", [clone])
    assert len(res.refused) == 1


def _rewards(lz, tree: C.Node) -> list[bytes]:
    lst = _field(lz, tree, "_characterRewardDataList")
    while lst.kind == C.STRUCT:
        lst = lst.children[0]
    return [bytes(x.value) for x in lst.children]


def test_a_reward_element_names_its_drop_set(tables):
    lz = _lazy(tables, "characterinfo")
    sets = {r.key for r in _lazy(tables, "dropsetinfo").table.records}
    seen = 0
    for r in lz.table.records:
        for b in _rewards(lz, lz.tree(r.key)):
            ds, _x, third = struct.unpack("<3I", b)
            assert ds in sets and third == 1, (r.key, b.hex())
            seen += 1
    assert seen > 10_000


def test_a_reward_append_applies(tables):
    lz = _lazy(tables, "characterinfo")
    key = next(r.key for r in lz.table.records
               if _rewards(lz, lz.tree(r.key)))
    e = lz.entry_name(key)
    ds = next(iter(r.key for r in _lazy(tables, "dropsetinfo").table.records))
    before = _rewards(lz, lz.tree(key))
    el = {"drop_set_info": ds, "reward_tag_type_flag": 1033,
          "repeat_count": 2}
    res = _build(tables, "characterinfo", [
        _item_mod(key, e, "character_reward_data_list", el,
                  op="array_append")])
    assert not res.refused, res.refused
    got = _rewards(lz, _tree(tables, "characterinfo", res, key))
    assert got == before + [struct.pack("<3I", ds, 1033, 2)]
    del el["repeat_count"]
    res = _build(tables, "characterinfo", [
        _item_mod(key, e, "character_reward_data_list", el,
                  op="array_append")])
    assert len(res.refused) == 1
    assert "must give every part of its 12 bytes" in res.refused[0][1]


def test_a_recipe_materials_item_is_an_item(tables):
    lz = _lazy(tables, "multichangeinfo")
    items = {r.key for r in _lazy(tables, "iteminfo").table.records}
    n = 0
    for r in lz.table.records:
        for el in _field(lz, lz.tree(r.key), "_fixedMaterialDataList").children:
            it, ch, gi = struct.unpack_from("<3I", bytes(el.value))
            assert it == 0 or it in items, (r.key, it)
            assert ch == 0 and gi == 0
            n += 1
    assert n > 50_000


def test_a_recipe_clone_sets_its_material_item(tables):
    lz = _lazy(tables, "multichangeinfo")
    src = next(r.key for r in lz.table.records
               if _field(lz, lz.tree(r.key),
                         "_fixedMaterialDataList").children)
    new_key = max(r.key for r in lz.table.records) + 1
    res = _build(tables, "multichangeinfo", [
        {"op": "clone_record", "source_key": src, "new_key": new_key,
         "patches": [{"path": "string_key", "new": "Recipe_Test_Copy"},
                     {"path": "fixed_material_data_list[0].item_info",
                      "new": 883000126}]}])
    assert not res.refused, res.refused
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table="multichangeinfo")
    el = _field(lz, t2.tree(new_key), "_fixedMaterialDataList").children[0]
    assert struct.unpack_from("<I", bytes(el.value))[0] == 883000126


def test_an_item_names_default_is_its_text(tables):
    lz = _lazy(tables, "iteminfo")
    for r in lz.table.records:
        n = _field(lz, lz.tree(r.key), "_itemName")
        d = dict(zip(n.names, (c.value for c in n.children), strict=True))
        assert d["text"] == str(d["index"]).encode(), r.key
    new_key = max(r.key for r in lz.table.records) + 1
    res = _build(tables, "iteminfo", [
        {"op": "clone_record", "source_key": 8502, "new_key": new_key,
         "patches": [{"path": "string_key", "new": "Item_Test_Copy"},
                     {"path": "item_name.index", "new": 12345},
                     {"path": "item_name.default", "new": "12345"}]}])
    assert not res.refused, res.refused
    n = _field(lz, _tree(tables, "iteminfo", res, new_key), "_itemName")
    assert dict(zip(n.names, (c.value for c in n.children),
                    strict=True))["text"] == b"12345"


def test_an_item_names_default_must_be_its_index(tables):
    """Only text equal to str(index) is proven: words are refused, and a
    default the mod's own index makes true is written."""
    lz = _lazy(tables, "iteminfo")
    key = 8502
    e = lz.entry_name(key)
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "item_name.default", "Fancy Sword")])
    assert len(res.refused) == 1
    assert "str(index)" in res.refused[0][1]
    assert not res.changes
    res = _build(tables, "iteminfo", [
        _item_mod(key, e, "item_name.default", "3700000000000000000"),
        _item_mod(key, e, "item_name.index", 3700000000000000000)])
    assert not res.refused, res.refused
    n = _field(lz, _tree(tables, "iteminfo", res, key), "_itemName")
    d = dict(zip(n.names, (c.value for c in n.children), strict=True))
    assert (d["index"], d["text"]) == (3700000000000000000,
                                       b"3700000000000000000")


# ── BrizMod / NPC Trust Gain: [*], where, guard_max, drop amounts ──────

def _amounts(el_py: dict) -> tuple[int, int]:
    pre = el_py["m1"]["pre"]
    return pre["m6"], pre["m7"]


def test_the_friendly_drop_amounts_are_raw_40_and_raw_48(tables):
    lz = _lazy(tables, "dropsetinfo")
    key = 9500002
    assert lz.entry_name(key) == "DropSet_Friendly_Talk"
    el = C.to_py(_field(lz, lz.tree(key), "_list").children[0])
    inner = el["m0"]["v"]["value"]["v"]
    assert _amounts(inner) == (5, 5)
    assert inner["m1"]["pre"]["m4"] == 1_000_000
    # NPC Trust Gain x2: raw_40 = raw_48 = 10
    res = _build(tables, "dropsetinfo", [
        _item_mod(key, "DropSet_Friendly_Talk", "list[0].raw_40", 10),
        _item_mod(key, "DropSet_Friendly_Talk", "list[0].raw_48", 11)])
    assert not res.refused, res.refused
    el = C.to_py(_field(lz, _tree(tables, "dropsetinfo", res, key),
                        "_list").children[0])
    assert _amounts(el["m0"]["v"]["value"]["v"]) == (10, 11)


def test_star_scales_every_element_where_picks(tables):
    lz = _lazy(tables, "dropsetinfo")
    key = 9500002
    n = len(_field(lz, lz.tree(key), "_list").children)
    assert n == 2
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Talk", "key": key,
         "field": "list[*].raw_40", "op": "scale", "factor": 3,
         "where": {"raw_at_120": 0}}])
    assert not res.refused, res.refused
    assert res.written == {1: 2}
    lst = _field(lz, _tree(tables, "dropsetinfo", res, key), "_list")
    for el in lst.children:
        assert _amounts(C.to_py(el)["m0"]["v"]["value"]["v"]) == (15, 5)
    # where that picks nothing writes nothing
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Talk", "key": key,
         "field": "list[*].raw_40", "op": "scale", "factor": 3,
         "where": {"raw_at_120": 1}}])
    assert not res.refused and not res.changes


DROPS4 = 175001         # DropSet_Faction_Graymane: four drops
ITEMS4 = {30010: 2, 103: 1, 1000974: 2, 795052: 1}


def _on_drops4(field: str, op: str, **kw) -> dict:
    return {"entry": "DropSet_Faction_Graymane", "key": DROPS4,
            "field": field, "op": op, **kw}


def _new_drop(item: int, amount: int) -> dict:
    return _on_drops4("list", "list_append", new={
        "dispatch_tag": 0, "lookup_4": None, "lookup_6": None,
        "lookup_8": None, "raw_12": 0, "raw_16": 40, "raw_32": 0,
        "raw_40": amount, "raw_48": amount, "raw_56": 65535,
        "raw_at_120": item, "variant": {"lookup": item, "tag": 0}})


def _drops4(tables, res) -> dict[int, int]:
    """item -> amount, as ``res`` leaves the set (built from its op log
    too, as the Apply's final check does)."""
    log = [E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                         E.intent_from_json(op["intent"]))
           for op in res.ops[DROPS4]]
    again = E.build_table_207("dropsetinfo.pabgb", *tables["dropsetinfo"],
                              log, game="game 2.07.03")
    assert not again.refused and again.new_body == res.new_body
    lz = _lazy(tables, "dropsetinfo")
    out = {}
    for el in _field(lz, _tree(tables, "dropsetinfo", res, DROPS4),
                     "_list").children:
        inner = C.to_py(el)["m0"]["v"]["value"]["v"]
        out[inner["m0"]] = _amounts(inner)[0]
    return out


@pytest.mark.parametrize("star_first", [True, False])
@pytest.mark.parametrize("item", [103, 1000974, 795052, None])
def test_star_after_another_mod_removed_an_element(tables, item, star_first):
    """The place of an element counts in the mod's own view of the list,
    and the star gave its place in the list as it was then: the drop next
    to the picked one was changed, with nothing said."""
    star = _on_drops4("list[*].raw_40", "scale", factor=5)
    if item:
        star["where"] = {"raw_at_120": item}
    gone = _on_drops4("list", "list_remove", index=0)
    res = _build(tables, "dropsetinfo",
                 *([[star], [gone]] if star_first else [[gone], [star]]))
    assert not res.refused, res.refused
    assert _drops4(tables, res) == {
        k: n * 5 if item in (k, None) else n
        for k, n in ITEMS4.items() if k != 30010}


def test_star_sets_what_where_picks_after_a_removal(tables):
    res = _build(tables, "dropsetinfo",
                 [_on_drops4("list", "list_remove", index=1)],
                 [_on_drops4("list[*].raw_40", "set", new=9,
                             where={"raw_at_120": 1000974})])
    assert not res.refused, res.refused
    assert _drops4(tables, res) == {30010: 2, 1000974: 9, 795052: 1}


def test_star_on_a_drop_another_mod_removed_says_so(tables):
    res = _build(tables, "dropsetinfo",
                 [_on_drops4("list", "list_remove", index=1)],
                 [_on_drops4("list[*].raw_40", "scale", factor=5,
                             where={"raw_at_120": 103})])
    [(bi, why)] = res.refused
    assert bi.mod_id == 2 and "was removed by 'mod1'" in why


@pytest.mark.parametrize("at", [None, 0])
def test_star_leaves_what_another_mod_adds(tables, at):
    new = _new_drop(50011, 3)
    if at is not None:
        new.update(op="list_insert", index=at)
    star = _on_drops4("list[*].raw_40", "scale", factor=5)
    res = _build(tables, "dropsetinfo", [new], [star])
    assert not res.refused, res.refused
    assert _drops4(tables, res) == {**{k: n * 5 for k, n in ITEMS4.items()},
                                    50011: 3}
    assert any("'mod2'" in n and "elements other mods add to 1 record" in n
               for n in res.notes), res.notes
    # a change that picks only such an element does nothing, and says so
    res = _build(tables, "dropsetinfo", [new],
                 [{**star, "where": {"raw_at_120": 50011}}])
    [(bi, why)] = res.refused
    assert bi.mod_id == 2 and "another mod adds" in why


def test_star_takes_in_the_mods_own_new_element(tables):
    res = _build(tables, "dropsetinfo",
                 [_new_drop(50011, 3),
                  _on_drops4("list[*].raw_40", "scale", factor=5)])
    assert not res.refused, res.refused
    assert _drops4(tables, res) == {**{k: n * 5 for k, n in ITEMS4.items()},
                                    50011: 15}


def test_trust_loss_amounts_are_signed(tables):
    """DropSet_Friendly_Threat holds -200 (as two's complement u64): a
    trust loss. raw_40 reads it signed, so where and scale see -200 and
    BrizMod's x100 under guard_max 100000 writes -20000."""
    lz = _lazy(tables, "dropsetinfo")
    key = next(r.key for r in lz.table.records
               if lz.entry_name(r.key) == "DropSet_Friendly_Threat")
    el = C.to_py(_field(lz, lz.tree(key), "_list").children[0])
    assert _amounts(el["m0"]["v"]["value"]["v"]) == (2**64 - 200,
                                                     2**64 - 200)
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Threat", "key": key,
         "field": "list[*].raw_40", "op": "scale", "factor": 100,
         "where": {"raw_40": -200}, "guard_max": 100000},
        {"entry": "DropSet_Friendly_Threat", "key": key,
         "field": "list[0].raw_48", "op": "set", "new": -400}])
    assert not res.refused, res.refused
    el = C.to_py(_field(lz, _tree(tables, "dropsetinfo", res, key),
                        "_list").children[0])
    m6, m7 = _amounts(el["m0"]["v"]["value"]["v"])
    assert (m6 - 2**64, m7 - 2**64) == (-20000, -400)
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Threat", "key": key,
         "field": "list[0].raw_40", "op": "set", "new": 2**63}])
    assert len(res.refused) == 1
    assert "doesn't fit a i64" in res.refused[0][1]


def test_an_item_key_isnt_written_into_a_drop_of_another_kind(tables):
    """raw_at_120/variant.lookup are proven on Item drops (tag 0); on a
    trust drop (tag 7) they read (where) but aren't written."""
    key = 9500002
    for path in ("list[0].raw_at_120", "list[0].variant.lookup"):
        res = _build(tables, "dropsetinfo", [
            _item_mod(key, "DropSet_Friendly_Talk", path, 883000001)])
        assert len(res.refused) == 1, path
        assert "is written only where" in res.refused[0][1]
        assert "case tag 0" in res.refused[0][1]


def test_star_after_the_mods_own_remove_sees_the_list_as_it_is(tables):
    key = 9500002
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Talk", "key": key, "field": "list",
         "op": "list_remove", "index": 0},
        {"entry": "DropSet_Friendly_Talk", "key": key,
         "field": "list[*].raw_40", "op": "scale", "factor": 2}])
    assert not res.refused, res.refused
    lz = _lazy(tables, "dropsetinfo")
    lst = _field(lz, _tree(tables, "dropsetinfo", res, key), "_list")
    assert len(lst.children) == 1
    assert _amounts(C.to_py(lst.children[0])["m0"]["v"]["value"]["v"]) \
        == (10, 5)


def test_a_dlc_only_record_is_refused_with_that_reason(tables):
    from cdumm.engine.runtime_apply import dlc_copy_keys
    dlc = dlc_copy_keys(GAME, "iteminfo")
    lz = _lazy(tables, "iteminfo")
    base = {r.key for r in lz.table.records}
    if not dlc - base:
        pytest.skip("no DLC copy of iteminfo with items of its own here")
    key = min(dlc - base)
    res = _build(tables, "iteminfo", [
        _item_mod(key, "Leviathan_Scale", "max_stack_count", 5)],
        dlc_keys=lambda: dlc)
    assert len(res.refused) == 1
    assert "is in a DLC copy of iteminfo only" in res.refused[0][1]


def test_guard_max_refuses_only_what_it_would_touch(tables):
    key = 9500002
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Talk", "key": key,
         "field": "list[*].raw_48", "op": "scale", "factor": 100,
         "guard_max": 400}])
    assert len(res.refused) == 2
    assert "guard_max 400" in res.refused[0][1]
    res = _build(tables, "dropsetinfo", [
        {"entry": "DropSet_Friendly_Talk", "key": key,
         "field": "list[*].raw_48", "op": "scale", "factor": 100,
         "guard_max": 1000}])
    assert not res.refused, res.refused


def test_a_gimmicks_drop_amounts_scale_by_dmm_name(tables):
    lz = _lazy(tables, "gimmickinfo")
    names = lz.field_names()
    i = names.index("_dropInfoDataList")
    key = next(r.key for r in lz.table.records
               if len(lz.tree(r.key).children[i].children) > 1
               and lz.tree(r.key).children[i].children[1].children)
    e = lz.entry_name(key)
    before = [_amounts(C.to_py(el)["m0"]["value"]["v"])
              for el in lz.tree(key).children[i].children[1].children]
    res = _build(tables, "gimmickinfo", [
        {"entry": e, "key": key, "op": "scale", "factor": 5,
         "field": "tail.drop_info_data_list[*].min_value",
         "guard_max": 1_000_000},
        {"entry": e, "key": key, "op": "scale", "factor": 5,
         "field": "tail.drop_info_data_list[*].max_value",
         "guard_max": 1_000_000}])
    assert not res.refused, res.refused
    t = _tree(tables, "gimmickinfo", res, key)
    after = [_amounts(C.to_py(el)["m0"]["value"]["v"])
             for el in t.children[i].children[1].children]
    assert after == [(a * 5, b * 5) for a, b in before]


# ── NPC Trust Gain: a buff body's f01 (tag 104 on 2.07) ────────────────

def _buff_bodies(lz, tree: C.Node) -> list[tuple[int, bytes]]:
    out = []
    for el in _field(lz, tree, "_buffDataList").children:
        inner = C.to_py(el)["m1"]["value"]
        out.append((inner["tag"], bytes(inner["value"]["v"])
                    if isinstance(inner["value"].get("v"), bytes) else b""))
    return out


def test_the_tag_104_body_is_old_tag_105s(tables):
    """vanilla 1.15's tag-105 bodies (u8 f00, u32 f01) are 2.07.03's
    tag-104 bodies, element for element."""
    import sys
    sys.path.insert(0, str(ROOT))
    from tools import derive_aliases_207 as D
    lz = _lazy(tables, "buffinfo")
    old = D.old_buffinfo("vanilla115")
    keys = {r.key for r in lz.table.records}
    n = 0
    for key, rec in old.records.items():
        if key not in keys or "buff_data_list" not in rec.lists:
            continue
        for o, (tag, body) in zip(rec.lists["buff_data_list"].elems,
                                  _buff_bodies(lz, lz.tree(key)),
                                  strict=False):
            if tag != 104:
                continue
            assert o["data.variant.type"][0] == 105
            assert len(body) == 5
            assert o["data.variant.body.f00"][0] == body[0]
            assert o["data.variant.body.f01"][0] == \
                struct.unpack_from("<I", body, 1)[0]
            n += 1
    assert n == 38


def test_npc_trusts_f01_applies_only_on_tag_104(tables):
    lz = _lazy(tables, "buffinfo")
    key = 1000099
    assert lz.entry_name(key) == "BuffLevel_AdditionalFriendly"
    n = len(_field(lz, lz.tree(key), "_buffDataList").children)
    res = _build(tables, "buffinfo", [
        _item_mod(key, "BuffLevel_AdditionalFriendly",
                  f"buff_data_list[{i}].data.variant.body.f01", 5)
        for i in range(n)])
    assert not res.refused, res.refused
    got = _buff_bodies(lz, _tree(tables, "buffinfo", res, key))
    assert [(t, b[0], struct.unpack_from("<I", b, 1)[0]) for t, b in got] \
        == [(104, 2, 5)] * n
    other = next(r.key for r in lz.table.records
                 if _buff_bodies(lz, lz.tree(r.key))
                 and _buff_bodies(lz, lz.tree(r.key))[0][0] != 104)
    res = _build(tables, "buffinfo", [
        _item_mod(other, lz.entry_name(other),
                  "buff_data_list[0].data.variant.body.f01", 5)])
    assert len(res.refused) == 1
    assert "proven only where m1.value.tag is 12 or 104" in res.refused[0][1]


def test_inventory_slot_renames_hold_on_its_2_07_02_layout(tables):
    """inventory walks layout 2.07.02 (reshaped list elements); 2.07's
    top-level renames (default_slots, max_slots) still apply there."""
    lz = _lazy(tables, "inventory")
    assert lz.layout == "2.07.02"
    key = next(r.key for r in lz.table.records
               if lz.entry_name(r.key) == "Character")
    res = _build(tables, "inventory", [
        _item_mod(key, "Character", "default_slots", 321),
        _item_mod(key, "Character", "max_slots", 654)])
    assert not res.refused, res.refused
    t = _tree(tables, "inventory", res, key)
    assert _field(lz, t, "_defaultSlotCount").value == 321
    assert _field(lz, t, "_maxSlotCount").value == 654
    res = _build(tables, "inventory", [
        _item_mod(key, "Character", "need_save_slots", 1)])
    assert len(res.refused) == 1
