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
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import parse_format3_mod_targets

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
    """``n`` items the record doesn't hold in any form."""
    have = {c.raw_key for c in m.cards}
    return [e.key for e in cat.entries(D.ITEMS) if e.key not in have][5:5 + n]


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
    the way Apply does: kind -> (vanilla table, built table)."""
    res = M.check(draft)
    assert res.ok, res.refused
    path = M.save_file(draft, "Test", tmp_path / "t.field.json", checked=res)
    out = {}
    for target, intents in parse_format3_mod_targets(path):
        kind = next(k for k, s in D.STEMS.items() if target == f"{s}.pabgb")
        lz = draft.catalog.tables[D.STEMS[kind]]
        body, header = draft.catalog.table_bytes(kind)
        got = E.build_table_207(
            target, body, header,
            [E.BatchIntent(1, "t", i, it) for i, it in enumerate(intents)],
            item_keys=lambda: {e.key for e in
                               draft.catalog.entries(D.ITEMS)})
        assert not got.refused, got.refused
        new_body = got.new_body
        new_header = got.new_header or header
        if not new_body:
            # same-size sets: the changes are the new bytes themselves
            _v, dry = E.dry_run(target, body, header, intents)
            new_body, new_header = dry.new_body, dry.new_header or header
        assert new_body
        built = C.frame_table(new_body, new_header, lz.table.fields,
                              lz.table.frame.key_size, table=lz.stem)
        changed = {k for ki, k in draft._edits if ki == kind}
        same_but(lz.table, built, changed)
        out[kind] = (lz.table, built)
    return out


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
    cards = stocked(m)
    sets = [(cards[len(cards) // 2], 61), (cards[-1], 62)] if what in ("set", "all") else []
    gone = [cards[0], m.cards[-1]] if what in ("remove", "all") else []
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
        cards = cat.record(D.SHOPS, e.key).cards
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
                 if not cat.record(D.SHOPS, e.key).cards)
    full = key_of(cat, D.SHOPS, "Store_Her_General")
    draft.set(D.SHOPS, empty, draft.add(D.SHOPS, empty, 2200), "stock", 3)
    for c in cat.record(D.SHOPS, full).cards:
        draft.remove(D.SHOPS, full, c.id)
    _old, new = build(draft, tmp_path)[D.SHOPS]
    assert shop_rows(raw_record(new, empty)) == [(0, 2200, 1, 0, 3)]
    assert shop_rows(raw_record(new, full)) == []


def test_an_item_the_dlcs_copy_of_a_shop_already_sells(cat, draft):
    lz = cat.tables["storeinfo"]
    for dlc, _header in cat.dlc_tables("storeinfo"):
        for e in cat.entries(D.SHOPS):
            if not dlc.table.has(e.key):
                continue
            base = {r[:4] for r in shop_rows(raw_record(lz.table, e.key))}
            for row in shop_rows(raw_record(dlc.table, e.key)):
                if row[:4] not in base and row[0] == 0 and row[2:4] == (1, 0) \
                        and cat.entry(D.ITEMS, row[1]) \
                        and cat.record(D.SHOPS, e.key).add_side == D.BUY:
                    draft.add(D.SHOPS, e.key, row[1])
                    res = M.check(draft)
                    assert res.ok, res.refused
                    [warning] = res.warnings
                    assert "With the DLC" in warning
                    return
    pytest.skip("no DLC here, or it adds no such row")


# ── drops ───────────────────────────────────────────────────────────


def list_like(cat: D.Catalog, want) -> int:
    for e in cat.entries(D.LOOT):
        if want(cat.record(D.LOOT, e.key).cards):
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
               if [c.tag for c in cat.record(D.LOOT, e.key).cards] == [7]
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
        (stale.id, M._STALE_WHY), (f"loot/{key}/0:1/-", M._STALE_WHY)}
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
