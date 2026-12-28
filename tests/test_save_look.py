"""What a slot shows of an item, on made-up saves and tables: the order and
the colours of the game's bag, and that the special goods and the key items
are only ever shown."""
from __future__ import annotations

import struct
from typing import ClassVar

import pytest

from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_look as K
from cdumm.engine.mod_maker_data import Catalog as RealCatalog
from cdumm.engine.mod_maker_data import ItemGroup
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

EQUIPMENT, FOOD, MATERIAL, DOCUMENT, OTHERS = \
    18167, 18171, 18172, 18163, 18177
SHIELDS, BOOKS, LETTERS, MEALS, LURES, FISHES, INGREDIENTS, PROJECTILES = \
    18280, 18305, 18299, 18306, 18325, 17021, 18309, 18320
BUCKLER, NOTE, OLD_NOTE, MAP, WOOL, HAT, BREAM, STEW, TWO_USES, ARROW = \
    range(801, 811)
SCALES, NO_SIGN = 117025019, 3938836851
UNKNOWN, KNOWN = 91, 92


def _item(name: str, *groups: int, price: int = 5, sign: int = NO_SIGN,
          reads: tuple[int, ...] = (), **more) -> tuple:
    got = Y._record(name, **more)
    got[2].update(
        _itemGroupInfoList=list(groups), _emojiTextureID=sign,
        # another kind of money first: only Copper counts
        _priceList=[struct.pack("<IQ", 12, 1), struct.pack("<IQ", 1, price)],
        _inspectDataList={"flag": 1, "value": [{"m8": k} for k in reads]})
    return got


class Catalog(Y.FakeCatalog):
    """The same with some kinds of items to tell apart."""

    records: ClassVar[dict] = Y.FakeCatalog.records | {
        Y.OATS: _item("Oats", MATERIAL, INGREDIENTS, price=5),
        Y.HIDE: _item("Long Hair Hide", MATERIAL, price=1),
        BUCKLER: _item("Buckler", SHIELDS, EQUIPMENT, stack=1, bag=4,
                       levels=11, timed=1),
        TWO_USES: _item("Two Uses", EQUIPMENT, stack=1, timed=1,
                        uses=(2, 2, 2)),
        NOTE: _item("Note", DOCUMENT, LETTERS, stack=1, bag=5,
                    reads=(0, UNKNOWN), price=27),
        OLD_NOTE: _item("Old Note", DOCUMENT, BOOKS, stack=1, bag=5,
                        reads=(KNOWN, KNOWN), price=26),
        MAP: _item("Map", DOCUMENT, LETTERS, stack=1, bag=5, kind=46,
                   reads=(UNKNOWN,)),
        WOOL: _item("Wool", OTHERS, kind=62, sign=SCALES, price=8),
        HAT: _item("Scholar's Hat", stack=1, bag=5),
        BREAM: _item("Bream", FISHES, INGREDIENTS, FOOD, stack=50, price=5),
        STEW: _item("Stew", MEALS, FOOD, price=5),
        ARROW: _item("Arrow", PROJECTILES, price=2)}

    def item_groups(self):
        return {
            EQUIPMENT: ItemGroup("Equipment", 1, False, 2),
            DOCUMENT: ItemGroup("Papers", 4, False, 2),
            FOOD: ItemGroup("", 2, False, 2),
            SHIELDS: ItemGroup("Shield", 1400, True, 2),
            BOOKS: ItemGroup("Book", 4000, True, 2),
            LETTERS: ItemGroup("Letter", 4400, True, 2),
            MEALS: ItemGroup("Meal", 4700, True, 2),
            INGREDIENTS: ItemGroup("Ingredient", 6000, True, 2),
            FISHES: ItemGroup("Fish", 65535, False, 1)}

    def equip_type_name(self, key):
        return "Lamp" if key == 2546137832 else ""


CATALOG = Catalog()
KNOWLEDGE = [
    ("KnowledgeSaveData", [("_list", Y.OBJ, 6, 0)]),
    ("KnowledgeElementSaveData", [("_key", "KnowledgeKey", 0, 4)])]


def _types() -> list:
    more = [("_inventoryType", "InventoryKey", 0, 2),
            ("_inventorySlotNo", "TInventorySlotNo", 0, 2),
            ("_useItemReserveSlotKey", "ReserveSlotKey", 0, 4),
            ("_itemKey", "ItemKey", 0, 4)]
    return [(n, [*f, *more] if n.startswith("UseItem") else f)
            for n, f in Y.TYPES] + KNOWLEDGE


def _held(inventory: int, *things) -> tuple[str, dict]:
    return "InventoryElementSaveData", {
        "_inventoryKey": inventory, "_itemList": list(things)}


def _body(items=None, arrows: dict | None = None) -> bytes:
    if items is None:
        items = [Y.item(1, 58, 250_000, 0), Y.item(Y.HIDE, 20, 130, 1),
                 Y.item(WOOL, 21, 1, 2, _isNewMark=1),
                 Y.item(BREAM, 22, 51, 3), Y.item(STEW, 23, 1, 4),
                 Y.item(HAT, 24, 1, 5), Y.item(Y.OATS, 25, 7, 6)]
    gear = [Y.item(BUCKLER, 90, 1, 1, 10, _validSocketCount=3,
                   _isNewMark=1, _socketSaveDataList=[
                       ("ItemSocketSaveData", {"_itemKey": Y.GEM}),
                       ("ItemSocketSaveData", {}),
                       ("ItemSocketSaveData", {"_itemKey": Y.DAGGER}),
                       ("ItemSocketSaveData", {})]),
            Y.item(TWO_USES, 91, 1, 24)]
    no_slot = Y.item(NOTE, 92)
    del no_slot[1]["_slotNo"]
    return Y.body([
        ("EquipmentSaveData", {
            "_list": [("EquipElementSaveData", {"_item": x})
                      for x in (*gear, no_slot)],
            "_useItemSaveList": [("UseItemReserveSlotElementSaveData", {
                "_useItemReserveSlotKey": 1000014, "_inventoryType": 2,
                "_inventorySlotNo": 2}),
                ("UseItemReserveSlotElementSaveData", {
                    "_useItemReserveSlotKey": 1000000, "_inventoryType": 2,
                    **(arrows or {})})]}),
        ("InventorySaveData", {"_platformUniqueId": 1, "_inventorylist": [
            _held(5, Y.item(NOTE, 31, 1, 3), Y.item(MAP, 32, 1, 1),
                  Y.item(OLD_NOTE, 33, 1, 0)),
            Y.chest([Y.item(WOOL, 41, 3, 0), Y.item(Y.OATS, 42, 5, 1)]),
            ("InventoryElementSaveData", {
                "_inventoryKey": 2, "_varyExpandSlotCount": 0,
                "_itemList": items}),
            _held(4, Y.item(BUCKLER, 51, 1, 0, _isNewMark=1))]}),
        ("KnowledgeSaveData", {"_list": [
            ("KnowledgeElementSaveData", {"_key": KNOWN})]})], _types())


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def run(catalog=CATALOG, **more) -> S.OpenSave:
        slot = S.Slot("Slot 0", Y.write_slot(
            tmp_path / "saves" / "1" / "slot0", save=_body(**more)))
        return S.open_save(slot, catalog)
    return run


def _of(doc: S.OpenSave, key: int) -> S.SavedItem:
    return next(it for it in doc.listed() if it.key == key)


def test_the_list_goes_by_place_and_then_by_price(make):
    doc = make()
    # the same price goes by the kind, and a price of 1 to the end
    assert [it.key for it in doc.listed()] == [
        BUCKLER, MAP, OLD_NOTE, NOTE, STEW, BREAM, Y.OATS, HAT, WOOL, Y.HIDE]
    before = [it.id for it in doc.listed()]
    doc.set(_of(doc, Y.OATS).id, S.COUNT, 900)
    doc.set(_of(doc, Y.HIDE).id, S.COUNT, 1)
    assert [it.id for it in doc.listed()] == before
    # without a game the bag keeps its own order
    assert [it.key for it in make(None).listed()][-6:] == [
        Y.HIDE, WOOL, BREAM, STEW, HAT, Y.OATS]


def test_the_storage_is_listed_by_price_too(make):
    doc = make()
    assert [it.key for it in doc.listed(S.STORAGE)] == [Y.OATS, WOOL]
    doc.move(_of(doc, STEW).id)
    assert [it.key for it in doc.listed(S.STORAGE)] == [STEW, Y.OATS, WOOL]
    assert STEW not in [it.key for it in doc.listed()]


def test_each_thing_has_the_colour_and_the_signs_of_the_game(make):
    doc = make()
    wool = doc.shown(_of(doc, WOOL))
    assert wool == K.Shown(
        K.TRADE, (OTHERS,), "", 1,
        sign="cd_icon_common_auction_balance_scale", new=True)
    assert doc.shown(_of(doc, BUCKLER)) == K.Shown(
        K.SPECIAL, (EQUIPMENT,), "Shield", new=True)
    # in the bag the place counts, not where the hat belongs
    assert doc.shown(_of(doc, HAT)).colour == K.PLAIN
    assert doc.shown(_of(doc, HAT)).tabs == ()
    bream = doc.shown(_of(doc, BREAM))
    assert (bream.tabs, bream.kind, bream.count, bream.slots) == (
        (FOOD,), "Ingredient", 51, 2)
    assert bream.cage == "cd_icon_common_frame_inventory_fish_00"
    stored = doc.listed(S.STORAGE)[1]
    assert (doc.shown(stored).colour, doc.shown(stored).count) == (
        K.TRADE, 3)


def test_only_an_unread_paper_has_the_question_mark(make):
    doc = make()
    assert [it.key for it in doc.listed() if doc.shown(it).unread] == [NOTE]
    assert {doc.shown(it).colour for it in doc.key_items} == {K.KEY}


def test_a_paper_that_is_partly_known_is_left_unmarked(make):
    more = Catalog()
    more.records = {**Catalog.records, NOTE: _item(
        "Note", LETTERS, stack=1, bag=5, reads=(UNKNOWN, KNOWN))}
    doc = make(more)
    assert not any(doc.shown(it).unread for it in doc.key_items)
    more = Catalog()
    # no picture shows a meal's or a treasure's paper with it
    more.records = {**Catalog.records, NOTE: _item(
        "Note", MEALS, stack=1, bag=5, reads=(UNKNOWN,))}
    assert not any(doc.shown(it).unread for it in make(more).key_items)


def test_worn_gear_has_its_slot_its_sockets_and_its_charge(make):
    doc = make()
    assert [(it.key, it.worn_at) for it in doc.worn] == [
        (BUCKLER, 1), (TWO_USES, 24), (NOTE, 0)]
    shield, other, _note = map(doc.shown, doc.worn)
    # no '!', no sign and no count on what is worn
    assert shield == K.Shown(K.SPECIAL, (EQUIPMENT,), "Shield", None, 10,
                             sockets=(Y.GEM, 0, Y.DAGGER), uses=1)
    assert shield.tier == "cd_icon_item_tier_10"
    # what is written for more than one charge isn't known
    assert (other.uses, other.tier) == (0, "")
    assert not doc.item(doc.worn[0].id).settings


def test_every_slot_has_one_place_in_the_field():
    assert len({p.slot for p in K.PLACES}) == len(K.PLACES) == 22
    assert {p.slot for p in K.PLACES} == {K.AMMO, *range(21)}
    wide, high = K.FIELD
    for i, p in enumerate(K.PLACES):
        assert 0 <= p.x <= wide - p.side and 0 <= p.y <= high - p.side
        assert p.sprite.startswith("icon_common_emptyslot_")
        for q in K.PLACES[:i]:
            assert p.x + p.side <= q.x or q.x + q.side <= p.x \
                or p.y + p.side <= q.y or q.y + q.side <= p.y


def test_slots_have_the_games_names():
    assert K.slot_name(CATALOG, 1) == K.slot_name(CATALOG, 23) == "Shield"
    assert K.slot_name(CATALOG, 15) == "Lamp"
    assert K.slot_name(CATALOG, 99) == K.slot_name(None, 1) == ""


def test_the_groups_have_the_games_names_or_our_own():
    got = K.groups(CATALOG)
    assert [(g.key, g.name) for g in got] == [
        (K.ALL, "All"), (EQUIPMENT, "Equipment"), (FOOD, "Consumable"),
        (MATERIAL, "Materials"), (DOCUMENT, "Papers"), (OTHERS, "Others")]
    assert got[0].sprite == "cd_uitexture_tab_icon_inventory_bag"
    assert [g.name for g in K.groups(None)][4] == "Document"


def test_the_arrows_are_a_stack_of_the_bag(make):
    # a slot that isn't written is the first one, which here is the money
    assert make().ammo is None
    bag = [Y.item(Y.OATS, 20, 7, 0), Y.item(ARROW, 21, 30, 6)]
    for named in ({}, {"_itemKey": ARROW}):
        doc = make(items=bag, arrows={"_inventorySlotNo": 6, **named})
        assert doc.ammo.key == ARROW
    doc.set(doc.ammo.id, S.COUNT, 99)
    assert doc.ammo.count == 99
    assert make(items=bag, arrows={"_inventorySlotNo": 6,
                             "_itemKey": STEW}).ammo is None
    assert make(items=bag, arrows={"_inventorySlotNo": 6,
                             "_inventoryType": 5}).ammo is None


def test_what_took_the_place_of_the_arrows_is_not_shown_as_them(make):
    bag = [Y.item(Y.OATS, 20, 7, 0), Y.item(ARROW, 21, 30, 6)]
    # the save names the slot, with or without the item in it
    for arrows in ({}, {"_inventorySlotNo": 0},
                   {"_inventorySlotNo": 0, "_itemKey": Y.OATS}):
        assert make(items=bag, arrows=arrows).ammo is None


def test_the_numbers_under_the_bag(make):
    doc = make()
    # 250,000 Copper are three stacks, 130 hides two and 51 breams two
    assert doc.fill() == K.Fill(things=7, keys=3, size=50, split=11)
    assert not doc.fill().tight
    doc.set(_of(doc, Y.OATS).id, S.COUNT, 9_999)
    got = doc.fill()
    assert (got.things, got.split, got.tight) == (7, 110, True)
    assert "as 100 slots" in doc.item(_of(doc, Y.OATS).id).settings[0].hint
    doc.set(S.MONEY, S.MONEY, 100_000)
    doc.move(_of(doc, STEW).id)
    assert doc.fill() == K.Fill(6, 3, 50, 107)
    assert make(None).fill() == K.Fill(7, 3, None, 7)


def test_a_new_thing_is_drawn_like_the_others(make):
    doc = make()
    axe = doc.item(doc.add(Y.AXE))
    assert (axe.new, axe.sockets) == (True, (Y.GEM, Y.OATS, 0))
    assert doc.shown(axe).new and doc.shown(axe).count is None
    bread = doc.item(doc.add(Y.BREAD, 250))
    assert doc.shown(bread).slots == 3
    assert "as 3 slots" in bread.settings[0].hint
    assert not doc.item(doc.add(Y.LURE, 100)).settings[0].hint


def test_what_is_only_shown_cant_be_changed(make):
    doc = make()
    things = (*doc.special, *doc.key_items)
    assert [it.id for it in things] == ["special/0", "key/0", "key/1",
                                        "key/2"]
    before = doc.changes_now()
    for it in things:
        assert doc.item(it.id) == it and it.only_shown and it.note
        assert not it.settings and not it.changed
        for name in (S.COUNT, S.REFINE, S.MONEY):
            with pytest.raises(S.SaveProblem):
                doc.set(it.id, name, 2)
            with pytest.raises(S.SaveProblem):
                doc.step(it.id, name, 1)
        assert doc.why_not_move(it.id)
        with pytest.raises(S.SaveProblem):
            doc.move(it.id)
        for change in (S.COUNT, S.MOVED, S.ADDED):
            doc.undo(f"{it.id}|{change}")
        assert doc.slot_of(it.id) is None and doc.place_of(it.id) is None
        assert it.id not in doc._at
    assert doc.changes_now() == before and not doc.changes()
    ids = {it.id for it in things}
    assert ids.isdisjoint(it.id for it in (
        *doc.bag, *doc.storage, *doc.making_room(),
        *doc.first_to_move(99), *doc.search("")))
    assert [it.key for it in doc.search("note")] == [NOTE]    # it is worn
    assert [it.key for it in doc.search("note", only_shown=True)] == [
        OLD_NOTE, NOTE, NOTE]


def test_a_saved_change_leaves_them_as_they_were(make):
    doc = make()
    doc.set(_of(doc, Y.OATS).id, S.COUNT, 900)
    doc.move(_of(doc, STEW).id)
    doc.add(Y.AXE)

    def shown_only(d: S.OpenSave) -> list:
        return [x for x in d._body.block("InventorySaveData").list(
            "_inventorylist") if x.int("_inventoryKey") in (4, 5)]
    done, _backup = S.save(doc)
    assert shown_only(done) == shown_only(doc)
    assert (done.special, done.key_items) == (doc.special, doc.key_items)


def test_an_opened_save_comes_back_the_same(make):
    doc = make()
    for it in (*doc.listed(), *doc.worn):
        doc.shown(it)
    doc.fill()
    data = _body()
    assert doc._body.to_bytes() == data
    assert S._edited_body(doc, {}, [])[0] == data


def test_nothing_is_left_to_read_when_it_is_drawn(make):
    asked = []

    class Counting(Catalog):
        def item_fields(self, key, names, dlc=False):
            asked.append(key)
            return super().item_fields(key, names, dlc)

        def item_groups(self):
            asked.append("groups")
            return super().item_groups()
    cat = Counting()
    doc = make(cat)
    assert asked.count("groups") == 1
    asked.clear()
    for it in (*doc.listed(), *doc.listed(S.STORAGE), *doc.worn):
        doc.shown(it)
    doc.fill()
    K.groups(cat)
    assert not asked


def test_an_item_that_cant_be_read_is_plain(make):
    class Broken(Catalog):
        def item_fields(self, key, names, dlc=False):
            if "_emojiTextureID" in names:
                raise K.MakerError("no")
            return super().item_fields(key, names, dlc)
    doc = make(Broken())
    assert {doc.shown(it).colour for it in doc.bag} == {K.PLAIN}
    assert doc.shown(_of(doc, BREAM)).count == 51


def test_a_groups_name_is_found_by_its_key():
    cat = object.__new__(RealCatalog)
    cat._texts = {"itemgroup.paloc": {18280 << 32 | 128: "Round\nShield"},
                  "equiptype.paloc": {2546137832 << 32 | 736: "Lamp"}}
    assert cat._said("itemgroup.paloc", 18280, 128) == "Round Shield"
    assert cat.equip_type_name(2546137832) == "Lamp"
    assert cat.equip_type_name(5) == ""


def test_the_body_of_these_tests_is_a_whole_save():
    assert F.parse(_body()).to_bytes() == _body()
