"""The mod maker on the game's own tables: every kind of edit, alone and
together on one record, comes out as exactly what was asked, with every
other record's bytes untouched.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read only;
a macOS copy may be given as the folder that holds ``packages``). The
built tables are read back with the record codec alone, not with the mod
maker's own readers.
"""
from __future__ import annotations

import copy
import functools
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.engine import runtime_apply as RA
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import parse_format3_mod_targets
from cdumm.engine.table_lazy_206 import open_lazy_dlc
from cdumm.i18n import tr

from .test_format3_207_storeinfo_game import _vfs

game_path = functools.lru_cache(_vfs)
SIGNED = 1 << 64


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


@pytest.fixture(scope="module")
def cat(tmp_path_factory) -> D.Catalog:
    return D.load_catalog(GAME, cdmods=tmp_path_factory.mktemp("cdmods"))


@pytest.fixture
def draft(cat) -> M.Draft:
    return M.Draft(cat)


def key_of(cat: D.Catalog, kind: str, internal: str) -> int:
    return next(e.key for e in cat.entries(kind) if e.internal == internal)


def others(cat: D.Catalog, m: D.RecordModel, n: int) -> list[int]:
    """``n`` items the record doesn't hold in any form, none from a DLC."""
    have = {c.raw_key for c in m.cards}
    return [e.key for e in cat.entries(D.ITEMS)
            if e.key not in have and not e.dlc][5:5 + n]


def of_the_dlc(cat: D.Catalog, kind: str, *, like=lambda _m: True) -> int:
    """A record only the DLC has."""
    for e in cat.entries(kind):
        if e.dlc and like(cat.record(kind, e.key)):
            return e.key
    pytest.skip("no DLC here")


# ── reading a table back, on its own ────────────────────────────────


def raw_record(table: C.Table, key: int) -> dict:
    names = [n for n, _d in table.fields]
    rec = table.record(key)
    return {n: C.to_py(table.vanilla_field(rec, i))
            for i, n in enumerate(names)}


def shop_rows(rec: dict) -> list[tuple]:
    out = []
    for r in rec["_stockDataList"]:
        inner = r["m12"]["v"]["value"]["v"]
        out.append((inner["m1"]["tag"], inner["m0"], r["m10"], r["m9"],
                    r["m3"]))
    return sorted(out)


def drop_rows(rec: dict) -> list[tuple]:
    out = []
    for r in rec["_list"]:
        inner = r["m0"]["v"]["value"]["v"]
        pre = inner["m1"]["pre"]
        out.append((inner["m1"]["tag"], inner["m0"], pre["m4"],
                    *((v - SIGNED if v >= SIGNED // 2 else v)
                      for v in (pre["m6"], pre["m7"]))))
    return sorted(out)


def build(draft: M.Draft, tmp_path: Path
          ) -> dict[str, tuple[C.Table, C.Table]]:
    """Check the draft, save it, and build each table from the saved file
    the way Apply does: kind -> (vanilla table, built table), and the same
    for the DLC's copy under ``"dlc " + kind``. Both are compared with what
    the screen shows, and nothing else in them may change."""
    res = M.check(draft)
    assert res.ok, res.refused
    path = M.save_file(draft, "Test", tmp_path / "t.field.json", checked=res)
    items = {r.key for r in draft.catalog.tables["iteminfo"].table.records}

    def item_keys():
        return items
    item_keys.dlc_only = lambda: RA.dlc_copy_keys(GAME, "iteminfo") - items
    out = {}
    for target, intents in parse_format3_mod_targets(path):
        kind = next(k for k, s in D.STEMS.items() if target == f"{s}.pabgb")
        stem = D.STEMS[kind]
        lz = draft.catalog.tables[stem]
        body, header = draft.catalog.table_bytes(kind)
        copies = RA.dlc_copy_tables(GAME, stem)
        got = E.build_table_207(
            target, body, header,
            [E.BatchIntent(1, "t", i, it) for i, it in enumerate(intents)],
            item_keys=item_keys,
            dlc_keys=lambda s=stem: RA.dlc_copy_keys(GAME, s),
            dlc_copies=lambda c=copies: c)
        assert not got.refused, got.refused
        new_body, new_header = got.new_body or body, got.new_header or header
        built = C.frame_table(new_body, new_header, lz.table.fields,
                              lz.table.frame.key_size, table=lz.stem)
        changed = [k for ki, k in draft._edits if ki == kind]
        same_but(lz.table, built, {k for k in changed if lz.table.has(k)
                                   and in_base(draft, kind, k)})
        out[kind] = (lz.table, built)
        # Apply's own checks of the base table, and its DLC copy
        names = [game_path(stem, f".staticinfo{x}") for x in ("body", "header")]
        ops = RA.f3_206_ops([{"game_file": names[0],
                              "changes": got.changes}])
        planned = [RA.PlannedRuntimeEntry(n, "0008", n, data, ["t"])
                   for n, data in zip(names, (new_body, new_header),
                                      strict=True)] if got.touched else []
        assert RA.table_write_refusals(GAME, planned, None, ops) == []
        mirrored, _notes = RA.add_dlc_mirrors(GAME, planned, (), ops)
        by = {e.game_path.rsplit("/", 1)[-1]: e.body for e in mirrored}
        for name, db, dh in copies:
            dlc, why = open_lazy_dlc(stem, name, db, dh, body, header)
            assert dlc is not None, why
            new = C.frame_table(
                by.get(f"{stem}.{name}.staticinfobody", db),
                by.get(f"{stem}.{name}.staticinfoheader", dh),
                dlc.table.fields, dlc.table.frame.key_size, table=dlc.stem)
            same_but(dlc.table, new, {k for k in changed
                                      if dlc.table.has(k)})
            out[f"dlc {kind}"] = (dlc.table, new)
        if kind != D.ITEMS:
            for k in changed:
                m = draft.view(kind, k)
                held = [f for f in (kind, f"dlc {kind}")
                        if f in out and out[f][1].has(k)]
                assert held
                for f in held:
                    rec = raw_record(out[f][1], k)
                    rows = (shop_rows if kind == D.SHOPS else drop_rows)(rec)
                    assert rows == on_screen(draft, m, f != kind), (f, k)
    return out


def in_base(draft: M.Draft, kind: str, key: int) -> bool:
    """The draft changes the base table's record, too."""
    if kind == D.ITEMS:
        return True
    return any((c.changed or c.removed) if c.base_index is not None else
               c.added and not draft.catalog.entry(D.ITEMS, c.raw_key).dlc
               for c in draft.view(kind, key).cards)


def on_screen(draft: M.Draft, m: D.RecordModel, dlc: bool) -> list[tuple]:
    """The rows the screen shows, as :func:`shop_rows` and
    :func:`drop_rows` read them: all of them in the DLC's copy, and in the
    base table those that don't come with the DLC."""
    out = []
    for c in m.cards:
        if c.removed or not dlc and c.base_index is None and not (
                c.added and not draft.catalog.entry(D.ITEMS, c.raw_key).dlc):
            continue
        v = {s.name: s.value for s in c.settings}
        if m.kind == D.SHOPS:
            sides = {D.BUY: (1, 0), D.SELL: (0, 1), D.BOTH: (1, 1)}[c.side]
            out.append((c.tag, c.raw_key, *sides,
                        v.get("stock", D.NO_NUMBER)))
        else:
            out.append((c.tag, c.raw_key, v["rate"], v.get("fewest"),
                        v.get("most")))
    if m.kind == D.LOOT:            # one amount isn't shown on some things
        out = [(*r[:3], *(0 if x is None else x for x in r[3:]))
               for r in out]
    return sorted(out)


def same_but(old: C.Table, new: C.Table, changed: set[int]) -> None:
    assert [r.key for r in old.records] == [r.key for r in new.records]
    touched = set()
    for a, b in zip(old.records, new.records, strict=True):
        ao, an = a.span
        bo, bn = b.span
        if old.body[ao:ao + an] != new.body[bo:bo + bn]:
            touched.add(a.key)
    assert touched == changed


# ── items ───────────────────────────────────────────────────────────


def item_with(cat: D.Catalog, *names: str) -> int:
    for e in cat.entries(D.ITEMS):
        if e.dlc:
            continue
        card = cat.record(D.ITEMS, e.key).cards[0]
        if all(card.setting(n) for n in names):
            return e.key
    raise AssertionError(names)


def test_every_item_setting_alone(cat, draft, tmp_path):
    key = item_with(cat, "cooldown", "price:1")
    dur = item_with(cat, "durability")
    many = item_with(cat, "charges")
    for k, name, value, field, want in (
            (key, "stack", 1234, "_maxStackCount", lambda _o: 1234),
            (dur, "durability", 77, "_maxEndurance", lambda _o: 77),
            (key, "cooldown", 2500, "_cooltime",
             lambda o: {**o, "value": (2500).to_bytes(8, "little") * 3}),
            (many, "charges", 44, "_maxChargedUseableCount",
             lambda _o: (44).to_bytes(4, "little") * 3)):
        d = M.Draft(cat)
        d.set(D.ITEMS, k, "item", name, value)
        old, new = build(d, tmp_path)[D.ITEMS]
        a, b = raw_record(old, k), raw_record(new, k)
        a[field] = want(a[field])
        assert _plain(a) == _plain(b), name


def _plain(rec: dict) -> dict:
    return {k: bytes(v) if isinstance(v, (bytes, bytearray)) else v
            for k, v in rec.items()}


def test_an_items_settings_together(cat, draft, tmp_path):
    key = item_with(cat, "cooldown", "price:1")
    before = cat.record(D.ITEMS, key)
    draft.set(D.ITEMS, key, "item", "stack", 5000)
    draft.set(D.ITEMS, key, "item", "price:1", 123_456)
    draft.set_text(D.ITEMS, key, "item", "cooldown", "0")
    simple = {s.name: s.hi if s.value != s.hi else s.lo for s in before.more}
    for name, value in simple.items():
        draft.set(D.ITEMS, key, "item", name, value)
    old, new = build(draft, tmp_path)[D.ITEMS]
    a, b = raw_record(old, key), raw_record(new, key)
    a.update(simple)
    a["_maxStackCount"] = 5000
    a["_cooltime"]["value"] = bytes(24)
    a["_priceList"] = [
        p[:4] + (123_456).to_bytes(8, "little") + p[12:]
        if p[:4] == (1).to_bytes(4, "little") else p for p in a["_priceList"]]
    assert _plain(a) == _plain(b)


# ── shops ───────────────────────────────────────────────────────────


def expect_shop(m: D.RecordModel, rows: list[tuple], *, sets=(), gone=(),
                new=()) -> list[tuple]:
    """``rows`` with edits on cards of ``m``, worked out by hand."""
    out = list(rows)

    def at(card: D.Card) -> int:
        side = {D.BUY: (1, 0), D.SELL: (0, 1), D.BOTH: (1, 1)}[card.side]
        return next(i for i, r in enumerate(out)
                    if r[:4] == (card.tag, card.raw_key, *side))
    for card, n in sets:
        i = at(card)
        out[i] = (*out[i][:4], n)
    for card in gone:
        del out[at(card)]
    return sorted([*out, *new])


def stocked(m: D.RecordModel) -> list[D.Card]:
    return [c for c in m.cards if c.settings]


@pytest.mark.parametrize("shop", [
    "Store_Her_General", "Store_Her_BlackMarket",
    "Store_Salt_BlackMarket", "Store_Food_TradeManager"])
@pytest.mark.parametrize("what", ["set", "remove", "add", "all"])
def test_a_shops_edits(cat, draft, tmp_path, shop, what):
    key = key_of(cat, D.SHOPS, shop)
    m = cat.record(D.SHOPS, key)
    cards = [c for c in stocked(m) if c.base_index is not None]
    sets = [(cards[len(cards) // 2], 61), (cards[-1], 62)] if what in ("set", "all") else []
    last = [c for c in m.cards if c.base_index is not None][-1]
    gone = [cards[0], last] if what in ("remove", "all") else []
    if what == "all" and gone[1].id == cards[-1].id:
        gone.pop()
    new = others(cat, m, 2) if what in ("add", "all") else []
    # newest first, to be sure the order they were made in doesn't matter
    for n, item in enumerate(new):
        draft.set(D.SHOPS, key, draft.add(D.SHOPS, key, item), "stock", 8 + n)
    for c in gone:
        draft.remove(D.SHOPS, key, c.id)
    for c, n in sets:
        draft.set(D.SHOPS, key, c.id, "stock", n)
    old, built = build(draft, tmp_path)[D.SHOPS]
    sell = int(m.add_side == D.BOTH)
    a, b = raw_record(old, key), raw_record(built, key)
    assert shop_rows(b) == expect_shop(
        m, shop_rows(a), sets=sets, gone=gone,
        new=[(0, item, 1, sell, 8 + n) for n, item in enumerate(new)])
    own = {"_stockDataList", "_sellableStockCount", "_buyableStockCount"}
    assert {k: v for k, v in a.items() if k not in own} == \
        {k: v for k, v in b.items() if k not in own}


def both_sided(cat: D.Catalog) -> tuple[int, D.Card, D.Card]:
    for e in cat.entries(D.SHOPS):
        cards = [c for c in cat.record(D.SHOPS, e.key).cards
                 if c.base_index is not None]
        for c in cards:
            twin = next((o for o in cards if o.raw_key == c.raw_key
                         and o.side == D.SELL and c.side == D.BUY), None)
            if twin is not None and c.settings:
                return e.key, c, twin
    raise AssertionError("no shop lists an item on both sides")


def test_an_item_on_both_sides_of_a_shop(cat, tmp_path):
    key, bought, sold = both_sided(cat)
    m = cat.record(D.SHOPS, key)
    d = M.Draft(cat)
    d.set(D.SHOPS, key, bought.id, "stock", 9)
    d.remove(D.SHOPS, key, sold.id)
    old, new = build(d, tmp_path)[D.SHOPS]
    rows = shop_rows(raw_record(old, key))
    assert shop_rows(raw_record(new, key)) == expect_shop(
        m, rows, sets=[(bought, 9)], gone=[sold])
    d = M.Draft(cat)
    d.remove(D.SHOPS, key, bought.id)
    old, new = build(d, tmp_path)[D.SHOPS]
    assert shop_rows(raw_record(new, key)) == expect_shop(
        m, rows, gone=[bought])


def test_an_empty_shop_and_an_emptied_one(cat, draft, tmp_path):
    empty = next(e.key for e in cat.entries(D.SHOPS)
                 if not e.dlc and not cat.record(D.SHOPS, e.key).cards)
    full = key_of(cat, D.SHOPS, "Store_Her_General")
    draft.set(D.SHOPS, empty, draft.add(D.SHOPS, empty, 2200), "stock", 3)
    for c in cat.record(D.SHOPS, full).cards:
        draft.remove(D.SHOPS, full, c.id)
    _old, new = build(draft, tmp_path)[D.SHOPS]
    assert shop_rows(raw_record(new, empty)) == [(0, 2200, 1, 0, 3)]
    assert shop_rows(raw_record(new, full)) == []


# ── what only comes with the DLC ────────────────────────────────────


def furniture(cat: D.Catalog) -> tuple[int, list[D.Card], list[D.Card]]:
    """A shop both tables hold: its key, the rows both have, and the
    DLC's own."""
    if not cat.has_dlc:
        pytest.skip("no DLC here")
    key = key_of(cat, D.SHOPS, "Store_Bei_Furniture")
    cards = cat.record(D.SHOPS, key).cards
    return key, [c for c in cards if not c.dlc], [c for c in cards if c.dlc]


def test_the_dlcs_rows_are_there(cat):
    _key, both, new = furniture(cat)
    assert (len(both), len(new)) == (17, 18)
    assert all(c.is_item for c in new)
    for kind, n in ((D.ITEMS, 1296), (D.SHOPS, 29), (D.LOOT, 1773)):
        assert cat.dlc_count(kind) == n


def test_a_shop_says_how_many_things_the_dlc_adds(cat):
    key, both, new = furniture(cat)
    [note] = cat.record(D.SHOPS, key).notes
    assert note.startswith(f"{len(new)} of the {len(both) + len(new)} things "
                           f"here come with the DLC")


@pytest.mark.parametrize("what", ["set", "remove", "add", "all"])
@pytest.mark.parametrize("whose", ["both", "dlc"])
def test_a_shop_with_rows_from_the_dlc(cat, draft, tmp_path, what, whose):
    key, both, new = furniture(cat)
    cards = both if whose == "both" else new
    if what in ("set", "all"):
        draft.set(D.SHOPS, key, cards[1].id, "stock", 41)
        draft.set(D.SHOPS, key, cards[-1].id, "stock", 42)
    if what in ("remove", "all"):
        draft.remove(D.SHOPS, key, cards[0].id)
        draft.remove(D.SHOPS, key, cards[5].id)
    if what in ("add", "all"):
        item = others(cat, cat.record(D.SHOPS, key), 1)[0] \
            if whose == "both" else next(
                e.key for e in cat.entries(D.ITEMS) if e.dlc
                and e.key not in {c.raw_key for c in both + new})
        draft.set(D.SHOPS, key, draft.add(D.SHOPS, key, item), "stock", 43)
    out = build(draft, tmp_path)
    stocks = {r[4] for r in shop_rows(raw_record(out["dlc shops"][1], key))}
    assert ({41, 42} <= stocks) == (what in ("set", "all"))
    assert (43 in stocks) == (what in ("add", "all"))
    if whose == "dlc":                  # the base table stays as it is
        old, built = out[D.SHOPS]
        assert old.body == built.body


def test_one_mod_with_everything_from_the_dlc(cat, draft, tmp_path):
    key, both, new = furniture(cat)
    draft.set(D.SHOPS, key, both[3].id, "stock", 51)
    draft.set(D.SHOPS, key, new[3].id, "stock", 52)
    draft.remove(D.SHOPS, key, new[4].id)
    shop = of_the_dlc(cat, D.SHOPS, like=lambda m: len(stocked(m)) > 2)
    a, b, *_ = stocked(cat.record(D.SHOPS, shop))
    draft.set(D.SHOPS, shop, a.id, "stock", 53)
    draft.remove(D.SHOPS, shop, b.id)
    draft.add(D.SHOPS, shop, others(cat, cat.record(D.SHOPS, shop), 1)[0])
    item = of_the_dlc(cat, D.ITEMS, like=lambda m: {
        "stack", "price:1"} <= {s.name for s in m.cards[0].settings})
    draft.set(D.ITEMS, item, "item", "stack", 54)
    draft.set(D.ITEMS, item, "item", "price:1", 55)
    draft.set(D.ITEMS, 2200, "item", "stack", 56)
    loot = of_the_dlc(cat, D.LOOT, like=lambda m: len(m.cards) > 3 and all(
        c.is_item for c in m.cards))
    c, d, *_ = cat.record(D.LOOT, loot).cards
    draft.set_text(D.LOOT, loot, c.id, "rate", "12.5")
    draft.remove(D.LOOT, loot, d.id)
    dlc_item = next(e.key for e in cat.entries(D.ITEMS) if e.dlc and
                    e.key not in {x.raw_key for x in
                                  cat.record(D.LOOT, loot).cards})
    draft.add(D.LOOT, loot, dlc_item)
    both_lists = next(
        e.key for e in cat.entries(D.LOOT) if not e.dlc
        and cat.in_dlc(D.LOOT, e.key)
        and len(cat.record(D.LOOT, e.key).cards) > 2
        and dlc_item not in {x.raw_key for x in
                             cat.record(D.LOOT, e.key).cards})
    draft.add(D.LOOT, both_lists, dlc_item)
    out = build(draft, tmp_path)
    old, built = out["dlc items"]
    a, b = raw_record(old, item), raw_record(built, item)
    a["_maxStackCount"] = 54
    a["_priceList"] = [
        p[:4] + (55).to_bytes(8, "little") + p[12:]
        if p[:4] == (1).to_bytes(4, "little") else p for p in a["_priceList"]]
    assert _plain(a) == _plain(b)
    # one the DLC's copy holds too lands in both
    for name in ("items", "dlc items"):
        assert not out[name][1].has(2200) or raw_record(
            out[name][1], 2200)["_maxStackCount"] == 56
    assert not out[D.LOOT][1].has(loot)
    old, built = out[D.LOOT]
    assert old.body == built.body


def test_a_dlc_item_in_place_of_a_lists_only_drop(cat, draft, tmp_path):
    key = next((e.key for e in cat.entries(D.LOOT) if not e.dlc
                and cat.in_dlc(D.LOOT, e.key)
                and LISTS["one drop"](cat.record(D.LOOT, e.key).cards)), None)
    if key is None:
        pytest.skip("no DLC here")
    draft.remove(D.LOOT, key, cat.record(D.LOOT, key).cards[0].id)
    draft.add(D.LOOT, key, of_the_dlc(cat, D.ITEMS))
    res = M.check(draft)
    assert res.ok, res.refused
    assert "for players without the DLC nothing changes" in res.warnings[1]
    [t] = M.to_format3(draft, "x")["targets"]
    assert [i["where"]["dlc"] for i in t["intents"]] == [True]


@pytest.mark.parametrize("n", [1, 2])
def test_dlc_items_in_place_of_several_drops(cat, draft, tmp_path, n):
    """All of a list's drops go, and ``n`` DLC items come: only the DLC's
    copy can hold those, so the base table's list is left empty, and that
    is said."""
    e = next((e for e in cat.entries(D.LOOT) if not e.dlc
              and cat.in_dlc(D.LOOT, e.key)
              and len(cat.record(D.LOOT, e.key).cards) > 2
              and all(c.is_item for c in cat.record(D.LOOT, e.key).cards)),
             None)
    if e is None:
        pytest.skip("no DLC here")
    for c in cat.record(D.LOOT, e.key).cards:
        draft.remove(D.LOOT, e.key, c.id)
    new = [i.key for i in cat.entries(D.ITEMS) if i.dlc][:n]
    for i in new:
        draft.add(D.LOOT, e.key, i)
    [warning] = M.check(draft).warnings
    assert "for players without the DLC this is left empty" in warning
    [t] = M.to_format3(draft, "x")["targets"]
    assert not any("dlc" in i.get("where", {}) for i in t["intents"])
    out = build(draft, tmp_path)
    assert drop_rows(raw_record(out[D.LOOT][1], e.key)) == []
    assert drop_rows(raw_record(out["dlc loot"][1], e.key)) == sorted(
        (0, i, D.NEW_RATE, 1, 1) for i in new)


def test_a_dlc_item_where_the_dlc_has_no_copy(cat, draft):
    item = of_the_dlc(cat, D.ITEMS)
    for kind in (D.SHOPS, D.LOOT):
        key = next(e.key for e in cat.entries(kind)
                   if not cat.in_dlc(kind, e.key))
        with pytest.raises(D.BadValue, match="isn't in the DLC's data"):
            draft.add(kind, key, item)
        # one put in by hand is refused by the engine as well
        draft._put(M._Edit(
            M.ADD, kind, key, f"+{item}", item=item,
            side=cat.record(kind, key).add_side,
            values=dict(M._NEW_VALUES[kind])))
    res = M.check(draft)
    assert len(res.refused) == 2
    assert all("comes with the DLC" in r.why for r in res.refused), \
        res.refused


def test_every_stock_number_of_every_shop(cat, draft):
    """Each one is changed, all in one mod."""
    n = {True: 0, False: 0}
    for e in cat.entries(D.SHOPS):
        for c in cat.record(D.SHOPS, e.key).cards:
            for s in c.settings:
                draft._put(M._Edit(M.SET, D.SHOPS, e.key, c.id, s.name,
                                   s.value + 1 if s.value < s.hi else 1))
                n[c.dlc or e.dlc] += 1
    assert n[False] > 3000
    assert n[True] > 400 or not cat.has_dlc
    res = M.check(draft)
    assert res.ok, res.refused[:5]


def test_a_player_without_the_dlc(cat, draft, tmp_path):
    """The mod's DLC changes are refused by name there, the others are
    made, and nothing else changes."""
    key, both, new = furniture(cat)
    draft.set(D.SHOPS, key, both[0].id, "stock", 61)
    draft.set(D.SHOPS, key, new[0].id, "stock", 62)
    draft.remove(D.SHOPS, key, new[1].id)
    draft.set(D.SHOPS, of_the_dlc(cat, D.SHOPS, like=stocked), stocked(
        cat.record(D.SHOPS, of_the_dlc(cat, D.SHOPS, like=stocked)))[0].id,
        "stock", 63)
    path = M.save_file(draft, "Test", tmp_path / "t.field.json")
    [(target, intents)] = parse_format3_mod_targets(path)
    body, header = cat.table_bytes(D.SHOPS)
    # as the import and Apply ask on a game without a dlc folder
    val, got = E.dry_run(target, body, header, intents,
                         dlc_keys=lambda: RA.dlc_copy_keys(
                             tmp_path, "storeinfo"),
                         dlc_copies=lambda: RA.dlc_copy_tables(
                             tmp_path, "storeinfo"))
    assert len(val.supported) == 1 and len(val.skipped) == 3
    whys = [why for _it, why in val.skipped]
    assert sum("this game has no DLC copy of storeinfo" in w
               for w in whys) == 2
    assert not got.routed
    built = C.frame_table(got.new_body, got.new_header or header,
                          cat.tables["storeinfo"].table.fields,
                          cat.tables["storeinfo"].table.frame.key_size,
                          table="storeinfo")
    same_but(cat.tables["storeinfo"].table, built, {key})


# ── drops ───────────────────────────────────────────────────────────


def list_like(cat: D.Catalog, want) -> int:
    for e in cat.entries(D.LOOT):
        if not e.dlc and want(cat.record(D.LOOT, e.key).cards):
            return e.key
    raise AssertionError("no such list")


def with_twins(cards) -> bool:
    return len({(c.tag, c.raw_key) for c in cards}) < len(cards) - 1 \
        and len(cards) > 4 and all(c.is_item for c in cards)


LISTS = {
    "named": lambda cards: len(cards) == 4 and all(c.is_item for c in cards),
    "the same item twice": with_twins,
    "things that aren't items": lambda cards: len(cards) > 1 and any(
        c.tag for c in cards),
    "one drop": lambda cards: len(cards) == 1 and cards[0].is_item,
    "empty": lambda cards: not cards,
}


@pytest.mark.parametrize("like", LISTS)
@pytest.mark.parametrize("what", ["set", "remove", "add", "all"])
def test_a_drop_lists_edits(cat, draft, tmp_path, like, what):
    key = list_like(cat, LISTS[like])
    m = cat.record(D.LOOT, key)
    cards = list(m.cards)
    if what in ("set", "remove") and not cards:
        pytest.skip("nothing in it")
    old_rows = [None] * len(cards)
    for c in cards:
        v = {s.name: s.value for s in c.settings}
        raw = cat_row(cat, key, c.index)
        assert (c.tag, c.raw_key, v["rate"]) == raw[:3]
        old_rows[c.index] = raw
    want = list(old_rows)
    new = others(cat, m, 2) if what in ("add", "all") else []
    for item in new:
        a = draft.add(D.LOOT, key, item)
        draft.set_text(D.LOOT, key, a, "rate", "33.25")
        draft.set(D.LOOT, key, a, "most", 6)
        want.append((0, item, 332_500, 1, 6))
    if what in ("set", "all") and cards:
        for c in {cards[-1].id: cards[-1], cards[len(cards) // 2].id:
                  cards[len(cards) // 2]}.values():
            draft.set(D.LOOT, key, c.id, "rate", 4_321)
            row = [*want[c.index][:2], 4_321, *want[c.index][3:]]
            if c.setting("fewest") and c.is_item:
                draft.set(D.LOOT, key, c.id, "most", 90)
                draft.set(D.LOOT, key, c.id, "fewest", 80)
                row[3:] = [80, 90]
            want[c.index] = tuple(row)
    if what == "remove" or (what == "all" and len(cards) > 2):
        for c in cards[:2] if len(cards) > 3 else cards[:1]:
            draft.remove(D.LOOT, key, c.id)
            want[c.index] = None
    old, built = build(draft, tmp_path)[D.LOOT]
    a, b = raw_record(old, key), raw_record(built, key)
    want = sorted(r for r in want if r is not None)
    assert drop_rows(b) == want
    assert b["_totalDropRate"] == sum(r[2] for r in want)
    own = {"_list", "_totalDropRate"}
    assert {k: v for k, v in a.items() if k not in own} == \
        {k: v for k, v in b.items() if k not in own}


def cat_row(cat: D.Catalog, key: int, index: int) -> tuple:
    rec = raw_record(cat.tables["dropsetinfo"].table, key)
    one = {"_list": [rec["_list"][index]]}
    return drop_rows(one)[0]


@pytest.mark.parametrize("like", ["one drop", "named"])
def test_replacing_every_drop_by_one(cat, draft, tmp_path, like):
    key = list_like(cat, LISTS[like])
    m = cat.record(D.LOOT, key)
    for c in m.cards:
        draft.remove(D.LOOT, key, c.id)
    item = others(cat, m, 1)[0]
    draft.add(D.LOOT, key, item)
    [warning] = M.check(draft).warnings
    assert "takes the place of" in warning
    _old, new = build(draft, tmp_path)[D.LOOT]
    assert drop_rows(raw_record(new, key)) == [(0, item, D.NEW_RATE, 1, 1)]


def test_replacing_a_single_thing_that_isnt_an_item_is_refused(cat, draft):
    lz = cat.tables["dropsetinfo"]
    key = next(e.key for e in cat.entries(D.LOOT)
               if not e.dlc
               and [c.tag for c in cat.record(D.LOOT, e.key).cards] == [7]
               and not raw_record(lz.table, e.key)["_dropRollCount"])
    draft.remove(D.LOOT, key, cat.record(D.LOOT, key).cards[0].id)
    draft.add(D.LOOT, key, 2200)
    draft.set(D.ITEMS, 2200, "item", "stack", 7)
    res = M.check(draft)
    [bad] = res.refused
    assert ": added" in bad.change
    assert "single thing" in bad.why
    assert bad.detail
    with pytest.raises(M.Refused):
        M.save_file(draft, "x", GAME / "never written.json", checked=res)
    draft.undo(bad.id)
    assert M.check(draft).ok


def test_a_refused_edit_says_nothing_about_its_neighbours(cat, draft):
    key = key_of(cat, D.LOOT, "DropSet_Character_Priest")
    a, b, c, *_ = cat.record(D.LOOT, key).cards
    draft.set(D.LOOT, key, a.id, "rate", 500_000)
    draft.remove(D.LOOT, key, b.id)
    top = c.setting("most").value
    draft.set(D.LOOT, key, c.id, "fewest", top + 4)     # moves the most
    draft.undo(f"loot/{key}/{c.id}/most")
    draft.set(D.ITEMS, 2200, "item", "stack", 999)
    stale = M._Edit(M.SET, D.ITEMS, 2200, "item", "_goneByNow", 1,
                    text="old change")
    draft._put(stale)
    # one under a removal: both on a row that is gone
    draft._put(M._Edit(M.SET, D.LOOT, key, "0:1", "rate", 5))
    draft._put(M._Edit(M.REMOVE, D.LOOT, key, "0:1", text="gone"))
    res = M.check(draft)
    assert {(r.id, r.why) for r in res.refused} == {
        (f"loot/{key}/{c.id}/fewest", "The fewest is more than the most."),
        (stale.id, tr(M._STALE_WHY)), (f"loot/{key}/0:1/-", tr(M._STALE_WHY))}
    assert not res.covers(M.Draft(cat))
    assert res.covers(draft)                    # and the draft is as it was


# ── everything in one mod ───────────────────────────────────────────


def one_of_each(draft: M.Draft) -> None:
    cat = draft.catalog
    draft.set(D.ITEMS, 2200, "item", "stack", 999)
    shop = key_of(cat, D.SHOPS, "Store_Her_General")
    draft.set(D.SHOPS, shop, stocked(cat.record(D.SHOPS, shop))[0].id,
              "stock", 200)
    draft.add(D.SHOPS, shop, others(cat, cat.record(D.SHOPS, shop), 1)[0])
    loot = key_of(cat, D.LOOT, "DropSet_Character_Priest")
    draft.remove(D.LOOT, loot, cat.record(D.LOOT, loot).cards[1].id)
    draft.add(D.LOOT, loot, 2200)


def test_a_check_leaves_the_catalog_alone(cat, draft):
    before = [cat.table_bytes(k) for k in D.KINDS]
    one_of_each(draft)
    first = M.check(draft)
    assert first.ok
    assert M.check(draft) == first
    assert [cat.table_bytes(k) for k in D.KINDS] == before


def test_every_simple_field_has_a_range_the_game_uses(cat):
    m = cat.record(D.ITEMS, 2200)
    assert len(m.more) > 20
    for s in m.more:
        assert s.lo < s.hi
        assert s.lo <= s.value <= s.hi or s.value == s.unset
        assert not s.label.startswith("_")


def test_unknown_table_bytes_are_never_shown_as_the_original(cat, tmp_path,
                                                             monkeypatch):
    from cdumm.engine import json_patch_handler as J
    real = J._extract_from_paz

    def changed(entry, *a, **k):
        data = bytearray(real(entry, *a, **k))
        if "iteminfo.staticinfobody" in entry.path.lower():
            data[1000] ^= 1
        return bytes(data)
    monkeypatch.setattr(J, "_extract_from_paz", changed)
    with pytest.raises(D.MakerError, match="original data"):
        D.load_catalog(GAME, cdmods=tmp_path / "none")


def _real_db(path: Path):
    from cdumm.storage.database import Database
    db = Database(path)
    db.initialize()
    return db


def test_make_mod_adds_it_through_the_import(cat, draft, tmp_path,
                                             monkeypatch):
    from cdumm.engine import json_patch_handler as J
    from cdumm.engine import v2_to_format3
    # the import finds its tables through an index cache kept in the game
    # folder; hand it the same bytes without one
    seen = {f"{s}.{ext}": data for k, s in D.STEMS.items()
            for ext, data in zip(("pabgb", "pabgh"), cat.table_bytes(k),
                                 strict=True)}
    monkeypatch.setattr(v2_to_format3, "_load_vanilla_table",
                        lambda _g, name: seen[name])
    entry = MagicMock(paz_file=str(GAME / "0008" / "0.paz"), offset=100,
                      comp_size=50, path="iteminfo.pabgb")
    monkeypatch.setattr(J, "_find_pamt_entry", lambda _n, _g: entry)
    monkeypatch.setattr(M, "install_blocker", lambda _g: None)
    one_of_each(draft)
    db = _real_db(tmp_path / "t.db")
    deltas = tmp_path / "CDMods" / "deltas"
    try:
        def mods():
            return db.connection.execute(
                "SELECT id, name, enabled, description, json_source "
                "FROM mods ORDER BY id").fetchall()

        def targets(file):
            return json.loads(Path(file).read_text(encoding="utf-8")
                              )["targets"]

        def make(d, name):
            return M.make_mod(d, name, db=db, snapshot=MagicMock(),
                              deltas_dir=deltas)
        res = make(draft, "Loot 10x")
        [row] = mods()
        # listed as it was typed, not as a download's file name is tidied
        assert row[:3] == (res.mod_id, "Loot 10x", 0)
        assert (res.name, res.file) == (row[1], row[4])
        assert not res.updated and not res.enabled
        assert "all 5 intent(s)" in res.info
        assert targets(res.file) == M.to_format3(draft, "x")["targets"]
        assert not list(deltas.glob("cdumm_modmaker_*"))
        # made again, it is the same mod with the new numbers
        db.connection.execute("UPDATE mods SET enabled = 1")
        db.connection.commit()
        draft.made = (res.mod_id, res.file)
        draft.set(D.ITEMS, 2200, "item", "stack", 5000)
        draft.set(D.ITEMS, 2200, "item", "price:1", 77)
        again = make(draft, "v2.0")
        assert again.updated and again.enabled
        assert mods() == [(res.mod_id, "v2.0", 1,
                           "6 changes made with CDUMM's mod maker", res.file)]
        assert targets(res.file) == M.to_format3(draft, "x")["targets"]
        assert db.connection.execute(
            "SELECT COUNT(*) FROM mod_deltas").fetchone()[0] == 3
        # another mod under that number is left alone
        draft.made = (res.mod_id, "something else.json")
        third = make(draft, "Third")
        assert not third.updated and third.mod_id != res.mod_id
        db.connection.execute("DELETE FROM mods WHERE id = ?",
                              (third.mod_id,))
        db.connection.commit()
        # the game's files are no longer the ones that were checked
        old = copy.copy(seen)
        seen["storeinfo.pabgb"] = old["storeinfo.pabgb"] + b"\0"
        with pytest.raises(D.MakerError, match="files changed"):
            M.make_mod(draft, "Second", db=db, snapshot=MagicMock(),
                       deltas_dir=deltas)
        assert db.connection.execute(
            "SELECT COUNT(*) FROM mods").fetchone()[0] == 1
    finally:
        db.connection.close()


def test_a_shop_the_game_leaves_empty_says_so(cat):
    said = []
    for e in cat.entries(D.SHOPS):
        m = cat.record(D.SHOPS, e.key)
        empty = not any(s.cards for s in m.sections)
        assert empty == any("list nothing here" in n for n in m.notes)
        said += [e.internal] * empty
    assert "Store_Alfonso_ContactOffice" in said
