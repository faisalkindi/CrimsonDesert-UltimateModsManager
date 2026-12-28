"""Adding items to a made-up save's bag: which can be, where they go, that
the save comes out as one put together by hand, and that nothing else in it
changes."""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import dlc_gate
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine.dlc_gate import DlcAccess
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

WHEN = 1700000000


class Catalog(Y.FakeCatalog):
    """One whose offers no other test has read."""


@pytest.fixture(autouse=True)
def _apart(tmp_path, monkeypatch):
    """No test sees the real saves or CDUMM's own folder."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)


@pytest.fixture
def make(tmp_path):
    def slot(items=None, counter: int = 5000, types=Y.TYPES) -> S.Slot:
        return S.Slot("Slot 0", Y.write_slot(
            tmp_path / "saves" / "1" / "slot0",
            save=Y.save_body(items, types=types),
            lobby=Y.lobby_body(counter=counter)))
    return slot


@pytest.fixture
def doc(make) -> S.OpenSave:
    return S.open_save(make(), Catalog())


def new(key: int, no: int, slot: int, count: int = 1, *, level: int = 0,
        timed: bool = False, held=(), opened: int = 0, wait: int = 0,
        uses: int = 1, wear: int = 65535, held_wear: int = 65535
        ) -> tuple[str, dict]:
    """A new item as the notes on the format describe it, by hand."""
    values = {
        "_saveVersion": 1, "_itemNo": no, "_itemKey": key, "_slotNo": slot,
        "_stackCount": count, "_endurance": wear, "_maxSocketCount": 5,
        "_socketSaveDataList": [
            ("ItemSocketSaveData", {"_currentEndurance": held_wear,
                                    "_itemKey": held[i]}
             if i < len(held) else {}) for i in range(5)],
        "_transferredItemKey": key, "_maxChargeUseableCount": uses,
        "_chargedUseableCount": 0 if timed else 2 * wait or uses,
        "_timeWhenPushItem": WHEN, "_isNewMark": 1}
    if timed or wait:
        values["_coolTimePerCharge"] = wait or Y.NO_NUMBER
    if level:
        values["_enchantLevel"] = level
    if opened:
        values["_validSocketCount"] = opened
    return "ItemSaveData", values


def body(slot: S.Slot) -> bytes:
    return F.decode((slot.folder / S.SAVE).read_bytes())


def why(doc: S.OpenSave, key: int) -> str:
    before = doc.changes()
    with pytest.raises(S.SaveProblem) as e:
        doc.add(key)
    assert doc.changes() == before
    return str(e.value)


# ── what is offered ────────────────────────────────────────────────────


def test_what_can_be_added():
    known = I.offers(Catalog())
    assert set(known.items) == {
        Y.OATS, Y.SWORD, Y.HIDE, Y.TWIN, Y.RING, Y.BREAD, Y.AXE, Y.BRICK, 11,
        Y.GEM, Y.FEAST, Y.LURE, Y.POTION, Y.HELM, Y.SHIELD, Y.DAGGER, Y.DLC}
    assert known.items[Y.BREAD] == I.Offer(
        Y.BREAD, I.MOST_ON_A_STACK, 0, 0, 0, (), True)
    assert known.items[Y.AXE] == I.Offer(
        Y.AXE, 1, 10, 2, 3, (Y.GEM, Y.OATS), False,
        held_wear=(65535, 65535))
    # how a new one is stored is in its record, whatever kind it is
    assert known.items[Y.FEAST].timed and not known.items[Y.FEAST].wait
    assert known.items[Y.HELM] == I.Offer(
        Y.HELM, 1, 10, 3, 1, (Y.DAGGER,), False, wait=10_000,
        held_wear=(100,))
    assert known.items[Y.SHIELD].uses == 3
    assert known.items[Y.DAGGER].wear == 100
    assert [k for k, o in known.items.items() if o.dlc] == [Y.DLC]


def test_a_dlc_that_cannot_be_read_takes_only_its_own_away():
    cat = Catalog()
    cat.record_names = lambda stem, dlc=False: {} if dlc \
        else Y.FakeCatalog.record_names(cat, stem)
    cat.item_sources = lambda dlc=False: {} if dlc \
        else Y.FakeCatalog.item_sources(cat)
    known = I._read_offers(cat)
    assert Y.OATS in known.items and Y.DLC not in known.items
    assert "no shop" in known.whys[Y.DLC]


@pytest.mark.parametrize(("key", "text"), [
    (1, "money"), (Y.POUCH, "money"), (12, "money"), (13, "money"),
    (Y.PEARL_HAT, "special edition"),
    (Y.QUEST, "quest"), (Y.RIDDLE, "quest"),
    (Y.ARTIFACT, "for good"), (9, "for good"), (Y.VITALITY, "for good"),
    (Y.PAPER, "keys"), (Y.NAMELESS, "no name"), (Y.FLY, "creature"),
    (Y.STRANGE, "special mount"), (Y.HONOR, "contribution"),
    (Y.SPOON, "no shop"), (Y.GIFT, "no shop"),
    (Y.FISH, "creature"), (Y.CHEST, "for certain"),
    (Y.FULL, "for certain"), (Y.ODD, "for certain"),
    (10, "for certain"), (123456, "no such item")])
def test_the_others_say_why_not(doc, key, text):
    assert text in why(doc, key)
    assert not doc.changes()


@pytest.mark.parametrize(("how", "more", "said"), [
    ({"category": 2402, "kind": 0}, {"_useImmediately": 1}, ""),
    ({"category": 2402, "kind": 35}, {"_useImmediately": 1}, "opened as"),
    ({"category": 3201}, {"_useImmediately": 1}, "opened as soon"),
    ({"category": 5001, "kind": 54, "stack": 10}, {}, ""),
    ({"category": 10501, "kind": 54}, {}, "keys can open"),
    ({"category": 4001, "kind": 54}, {}, "keys can open"),
    ({"category": 5001}, {}, "things to set up"),
    ({"category": 5001}, {"_isHousingOnly": 1}, "only for your house"),
    ({"category": 205, "kind": 103, "stack": 1}, {}, ""),
    ({"category": 1110, "kind": 50}, {}, "special mount")])
def test_the_reason_fits_the_item(how, more, said):
    """Arrows, pills that revive and special gear can be added, and what
    only looks like them says what it is."""
    name, internal, r = Y._record("Thing", **how)

    class Odd(Catalog):
        records = Catalog.records | {801: (name, internal, r | more)}
    known = I._read_offers(Odd())
    if said:
        assert said in known.whys[801]
    else:
        assert known.items[801].stack == (
            1 if how.get("stack") == 1 else I.MOST_ON_A_STACK)


def test_a_game_that_cannot_be_read_adds_nothing(make):
    for change in ({"names_read": False},
                   {"record_names": lambda _s, _stem, dlc=False: {}},
                   {"other_fields": lambda _s, *_a: None}):
        cat = type("Broken", (Y.FakeCatalog,), change)()
        assert "couldn't read" in why(S.open_save(make(), cat), Y.OATS)


# ── what the save becomes ──────────────────────────────────────────────


def test_added_items_come_out_as_ones_made_by_hand(make):
    slot = make()
    doc = S.open_save(slot, Catalog())
    lobby = (slot.folder / S.LOBBY).read_bytes()
    bread, axe, brick, sword = (
        doc.add(Y.BREAD, 7), doc.add(Y.AXE), doc.add(Y.BRICK),
        doc.add(Y.SWORD, 3))
    plain = doc.add(Y.SWORD, 0)
    assert [c.text for c in doc.changes()] == [
        "Bread: 7 added", "Old Axe: added with refine level 2",
        "Brick: added", "Sydmon Sword: added with refine level 3",
        "Sydmon Sword: added with refine level 0"]
    assert [it.id for it in doc.bag[-5:]] == [bread, axe, brick, sword, plain]
    assert all(it.added for it in doc.bag[-5:])
    assert not any(it.added for it in doc.bag[:-5])
    assert doc.item(axe).about == ("A new one has this abyss gear in its "
                                   "sockets: Keen Gem, Oats.")
    assert doc.item(brick).settings == ()
    done, backup = S.save(doc)
    assert body(slot) == Y.save_body([
        *Y.bag_items(),
        new(Y.BREAD, 5000, 14, 7, timed=True),
        new(Y.AXE, 4999, 15, level=2, held=(Y.GEM, Y.OATS), opened=3),
        new(Y.BRICK, 4998, 16), new(Y.SWORD, 4997, 17, level=3),
        new(Y.SWORD, 4996, 18)])
    assert (slot.folder / S.LOBBY).read_bytes() == lobby
    # they are items like any other now
    assert not done.changes()
    assert [(it.key, it.count, it.refine, it.added) for it in done.bag[-5:]] \
        == [(Y.BREAD, 7, 0, False), (Y.AXE, 1, 2, False),
            (Y.BRICK, 1, 0, False), (Y.SWORD, 1, 3, False),
            (Y.SWORD, 1, 0, False)]
    assert done.in_slot(doc.slot_of(sword)) == done.bag[-2].id
    done.set(done.bag[-5].id, S.COUNT, 9)
    done.add(Y.BRICK)
    S.save(done)
    # and a backup takes all of it back
    S.restore(slot, backup)
    assert body(slot) == Y.save_body()


def test_every_way_a_new_item_is_stored(make):
    """One with its own time to recharge, one with three uses, one that
    wears out and one of a kind no list names."""
    slot = make()
    doc = S.open_save(slot, Catalog())
    for key in (Y.HELM, Y.SHIELD, Y.DAGGER, Y.POTION):
        doc.add(key)
    _done, backup = S.save(doc)
    assert body(slot) == Y.save_body([
        *Y.bag_items(),
        new(Y.HELM, 5000, 14, level=3, opened=1, wait=10_000,
            held=(Y.DAGGER,), held_wear=100),
        new(Y.SHIELD, 4999, 15, uses=3), new(Y.DAGGER, 4998, 16, wear=100),
        new(Y.POTION, 4997, 17)])
    S.restore(slot, backup)
    assert body(slot) == Y.save_body()


# ── what comes with the DLC ────────────────────────────────────────────


@pytest.fixture
def dlc(monkeypatch):
    """What the DLC's gate says, to change."""
    state = {"why": "", "asked": []}

    def access(_cat, theirs, *, tables=()):
        state["asked"].append((tuple(theirs), tuple(tables)))
        return DlcAccess(1, "Charting the Unknown", state["why"], True)
    monkeypatch.setattr(dlc_gate, "access", access)
    return state


def test_the_dlcs_items_with_and_without_it(make, dlc):
    slot = make()
    doc = S.open_save(slot, Catalog())
    assert "this save already needs it" in doc.plan(Y.DLC).note
    # its lobby.save lists the DLC, and the gate is asked with that
    assert dlc["asked"][-1] == ((1,), I.DLC_TABLES)
    assert doc.read_offers()[Y.DLC] == ""
    card = doc.add(Y.DLC, 2)
    dlc["why"] = "It isn't installed."
    assert why(doc, Y.DLC) == "It isn't installed."
    assert doc.read_offers()[Y.DLC] == "It isn't installed."
    assert doc.read_offers()[Y.OATS] == ""
    # nor is it saved when it was taken away in between
    with pytest.raises(S.SaveProblem, match="use the DLC. It isn't inst"):
        S.save(doc)
    assert body(slot) == Y.save_body()
    doc.undo(next(c.id for c in doc.changes() if c.card == card))
    doc.add(Y.BRICK)
    done, _b = S.save(doc)                  # that needs no DLC
    dlc["why"] = ""
    done.add(Y.DLC, 2)
    S.save(done)
    assert body(slot) == Y.save_body([
        *Y.bag_items(), new(Y.BRICK, 5000, 14),
        new(Y.DLC, 4999, 15, level=2)])


def test_the_dlcs_items_in_the_bag(make, dlc):
    slot = make([*Y.bag_items(), new(Y.DLC, 4000, 14)])
    dlc["why"] = "It isn't installed."
    it = S.open_save(slot, Catalog()).bag[-1]
    assert (it.note, it.settings) == ("It isn't installed.", ())
    dlc["why"] = ""
    doc = S.open_save(slot, Catalog())
    doc.set(doc.bag[-1].id, S.REFINE, 5)
    dlc["why"] = "It isn't installed."
    with pytest.raises(S.SaveProblem, match="use the DLC"):
        S.save(doc)
    dlc["why"] = ""
    S.save(doc)
    assert body(slot) == Y.save_body([
        *Y.bag_items(), new(Y.DLC, 4000, 14, level=5)])


def test_what_only_the_dlc_gives(make, dlc, monkeypatch):
    """The base game has the item, but nobody gets it there."""
    monkeypatch.setattr(I, "_DLC_GIVES", {Y.SPOON, Y.OATS})
    monkeypatch.setattr(I, "_finished", lambda _r: True)
    monkeypatch.setattr(I.O, "read", lambda *_a: I.O.Origins())
    slot = make()
    doc = S.open_save(slot, Catalog())
    assert "Charting the Unknown gives this." in doc.plan(Y.SPOON).note
    doc.add(Y.SPOON, 2)
    oats = next(it for it in doc.bag if it.key == Y.OATS)
    dlc["why"] = "It isn't installed."
    assert why(doc, Y.SPOON) == "It isn't installed."
    assert doc.read_offers()[Y.SPOON] == "It isn't installed."
    with pytest.raises(S.SaveProblem, match="use the DLC"):
        S.save(doc)
    doc.discard()
    # and what is in the bag
    doc.set(oats.id, S.COUNT, oats.count + 1)
    with pytest.raises(S.SaveProblem, match="use the DLC"):
        S.save(doc)
    assert body(slot) == Y.save_body()
    assert next(it for it in S.open_save(slot, Catalog()).bag
                if it.key == Y.OATS).note == "It isn't installed."


def test_with_other_changes_and_into_the_first_empty_slots(make):
    items = [x for x in Y.bag_items() if x[1]["_slotNo"] not in (3, 6)]
    slot = make(items)
    doc = S.open_save(slot, Catalog())
    doc.set(S.MONEY, S.MONEY, 5)
    late = next(it for it in doc.bag if it.key == Y.SWORD and not it.refine)
    doc.set(late.id, S.REFINE, 9)
    cards = [doc.add(k) for k in (Y.BRICK, Y.HIDE, Y.AXE)]
    assert [doc.slot_of(c) for c in cards] == [3, 6, 14]
    assert [it.id for it in doc.bag if it.added] == cards
    assert [doc.slot_of(it.id) for it in doc.bag] == [
        n for n in range(15) if n != 1]             # 1 is the money
    S.save(doc)
    want = [(k, dict(v)) for k, v in items]
    want[1][1]["_stackCount"] = 5
    next(v for _k, v in want if v["_itemNo"] == 93)["_enchantLevel"] = 9
    want.insert(3, new(Y.BRICK, 5000, 3))
    want.insert(6, new(Y.HIDE, 4999, 6))
    # the made-up list isn't in order at its end: 13 comes before 12
    want.append(new(Y.AXE, 4998, 14, level=2, held=(Y.GEM, Y.OATS),
                    opened=3))
    assert body(slot) == Y.save_body(want)


def test_what_an_added_item_has_can_be_changed_and_undone(doc):
    bread, sword = doc.add(Y.BREAD), doc.add(Y.SWORD)
    doc.set(bread, S.COUNT, 12)
    doc.step(bread, S.COUNT, 1)
    doc.set_text(sword, S.REFINE, "4")
    for card, name, value in ((bread, S.COUNT, 10_000), (bread, S.COUNT, 0),
                              (sword, S.REFINE, 11)):
        with pytest.raises(S.BadValue):
            doc.set(card, name, value)
    with pytest.raises(S.SaveProblem):
        doc.set(bread, S.REFINE, 1)
    first, second = doc.changes()
    assert (first.text, first.card) == ("Bread: 13 added", bread)
    assert second.text == "Sydmon Sword: added with refine level 4"
    assert [it.id for it in doc.search("bread")] == [bread]
    doc.undo(first.id)
    assert doc.item(bread) is None and doc.slot_of(bread) is None
    assert [c.card for c in doc.changes()] == [sword]
    # its slot and number are free again, and its card isn't used again
    axe = doc.add(Y.AXE)
    assert axe != bread and doc.slot_of(axe) == 14
    doc.undo(second.id)
    doc.undo(doc.changes()[0].id)
    assert not doc.changes()
    with pytest.raises(S.SaveProblem, match="no changes"):
        S.save(doc)


def test_discard_and_bring_back(make):
    slot = make()
    doc = S.open_save(slot, Catalog())
    doc.set(S.MONEY, S.MONEY, 1)
    bread = doc.add(Y.BREAD, 3)
    doc.add(Y.AXE, 1)
    was, bag = doc.changes(), doc.bag
    kept = doc.discard()
    assert not doc.changes() and not any(it.added for it in doc.bag)
    doc.add(Y.BRICK)                        # in the slot the bread had
    doc.bring_back(kept)
    assert doc.changes() == was and doc.bag == bag
    assert doc.slot_of(bread) == 14
    S.save(doc)
    assert body(slot) == Y.save_body([
        (k, {**v, "_stackCount": 1} if v["_itemNo"] == 58 else v)
        for k, v in Y.bag_items()] + [
            new(Y.BREAD, 5000, 14, 3, timed=True),
            new(Y.AXE, 4999, 15, level=1, held=(Y.GEM, Y.OATS), opened=3)])


# ── stacks, slots and numbers ──────────────────────────────────────────


def test_more_of_what_the_bag_has_goes_on_its_stack(doc):
    # the game's table says 100 for all of these, but that is no limit
    p = doc.plan(Y.OATS)
    assert (p.setting.value, p.setting.lo, p.setting.hi) == (1, 1, 9989)
    assert "You have 10" in p.note
    with pytest.raises(S.BadValue):
        doc.add(Y.OATS, 9990)
    card = doc.add(Y.OATS, 340)
    assert card == p.onto and not doc.item(card).added
    assert [c.text for c in doc.changes()] == ["Oats: count 10 \u2192 350"]
    assert doc.plan(Y.OATS).setting.hi == 9649
    doc.add(Y.OATS, 9649)       # then the bag's other stack of oats
    doc.add(Y.OATS, doc.plan(Y.OATS).setting.hi)
    assert why(doc, Y.OATS) == (
        "Your stack of Oats holds 9,999. CDUMM doesn't add to a stack above "
        "9,999.")
    # more of what was just added too
    bread = doc.add(Y.BREAD, 60)
    assert doc.plan(Y.BREAD).setting.hi == 9939
    assert doc.add(Y.BREAD, 9939) == bread
    assert "above 9,999" in why(doc, Y.BREAD)
    assert len(doc.changes()) == 3
    # and of a stack that holds more than the table says
    assert doc.add(Y.HIDE, 70) == doc.plan(Y.HIDE).onto
    assert "You have 200" in doc.plan(Y.HIDE).note


def test_a_limit_of_the_games_own_stays(monkeypatch):
    """Where the table says that its stack is one, it is; quests go by the
    same number."""
    cat = Catalog()
    assert I.handed(cat, Y.OATS)[1] == I.MOST_ON_A_STACK
    name, internal, r = Catalog.records[Y.OATS]
    # nor is more known to go on one with the quest items
    monkeypatch.setattr(Catalog, "records", Catalog.records | {
        Y.OATS: (name, internal, r | {"_itemPushInventoryContentsType":
                                      struct.pack("<12H", I.QUEST_BAG,
                                                  *[8] * 11)})})
    home, stack, offer, _gift = I.handed(Catalog(), Y.OATS)
    assert (home, stack, offer.stack) == (I.QUEST_BAG, 100, 100)
    monkeypatch.setattr(Catalog, "records", Catalog.records | {
        Y.OATS: (name, internal, r | {"_applyMaxStackCap": 1})})
    cat = Catalog()
    assert I.handed(cat, Y.OATS)[1] == 100
    assert not I.rule(cat, Y.OATS).stack
    assert Y.OATS not in I._read_offers(cat).items


def test_a_stack_that_cannot_be_changed_is_not_added_to(make):
    doc = S.open_save(make(), Catalog())        # two with one number
    assert "tell this item apart" in why(doc, Y.TWIN)


def test_a_stack_in_a_quick_slot(make, monkeypatch):
    cat = Catalog()
    known = I.offers(cat)
    ring = known.items[Y.RING]
    # the quick slot of the made-up save has a ring: let rings stack
    monkeypatch.setitem(known.items, Y.RING, I.Offer(
        ring.key, 5, 0, 0, 0, (), False))
    doc = S.open_save(make(Y.bag_items()[:3]), cat)
    assert "is in a quick slot" in why(doc, Y.RING)
    # with a copy of it in the bag
    doc = S.open_save(make(), cat)
    assert "also in a quick slot" in why(doc, Y.RING)


def test_a_full_bag(make):
    cat = Catalog()
    cat.slots = 51                              # 51 + 190 is 1 too many
    doc = S.open_save(make(), cat)
    for _i in range(240 - 14):
        doc.add(Y.BRICK)
    assert "its first 240 slots, and all of them" in why(doc, Y.BRICK)
    assert "A mod may" not in why(doc, Y.BRICK)
    assert "full" in why(doc, Y.BREAD)
    doc.add(Y.OATS, 1)                          # that takes no slot
    doc.undo(doc.changes()[-1].id)
    doc.add(Y.BREAD)
    assert {doc.slot_of(it.id) for it in doc.bag} | {1} == set(range(240))
    done, _b = S.save(doc)
    assert "full" in why(done, Y.BRICK)
    numbers = [x.int("_itemNo") for x in _bag(done._body)]
    assert len(numbers) == 240
    assert len(set(numbers)) == 239             # the made-up twins share one


def test_what_is_offered_is_what_can_be_added_now(make, dlc):
    """The list says of each item what adding it would, also while the bag
    is full or no number is left."""
    cat = Catalog()
    known = I.offers(cat)

    def offered(doc) -> set[int]:
        got = doc.read_offers()
        assert set(got) == {e.key for e in cat.entries("items")}
        for key, said in got.items():
            try:
                doc.plan(key)
            except S.SaveProblem as e:
                assert said == str(e)
            else:
                assert said == ""
        return {k for k, w in got.items() if not w}
    doc = S.open_save(make(), cat)
    # it can't tell the twins apart
    assert offered(doc) == set(known.items) - {Y.TWIN}
    assert doc.no_room() == ""
    bread = doc.add(Y.BREAD)
    while not doc.no_room():
        doc.add(Y.BRICK)
    assert "Your bag is full" in doc.no_room()
    assert offered(doc) == {Y.OATS, Y.HIDE, Y.BREAD}
    doc.set(bread, S.COUNT, I.MOST_ON_A_STACK)
    assert offered(doc) == {Y.OATS, Y.HIDE}
    dlc["why"] = "It isn't installed."
    assert offered(doc) == {Y.OATS, Y.HIDE}
    assert doc.read_offers()[Y.DLC] == "It isn't installed."
    # with a free slot again, all of them are back
    doc.undo(next(c.id for c in doc.changes() if c.text == "Brick: added"))
    dlc["why"] = ""
    assert offered(doc) == set(known.items) - {Y.TWIN, Y.BREAD}
    doc = S.open_save(make(counter=1), cat)
    doc.add(Y.BRICK)
    assert "none left over" in doc.no_room()
    assert offered(doc) == {Y.OATS, Y.HIDE}


def test_a_bag_a_mod_made_bigger(make):
    """Things past the slots the game's table knows are left alone, and no
    new one is put there."""
    cat = Catalog()
    cat.slots = 51
    doc = S.open_save(make([*Y.bag_items(), Y.item(
        Y.BRICK, 4000, slot=300)]), cat)
    for _i in range(240 - 14):
        doc.add(Y.BRICK)
    said = why(doc, Y.BRICK)
    assert "Free one of those in the game first" in said
    assert "A mod may have made it bigger" in said
    done, _b = S.save(doc)
    assert 300 in {done.slot_of(it.id) for it in done.bag}


def test_when_the_numbers_run_out(make):
    """Every number up to the counter that anything has is skipped: 5 is in
    another bag, 44 and 58 in this one, 90 worn, 92 also in a shop."""
    slot = make(counter=10)
    doc = S.open_save(slot, Catalog())
    cards = [doc.add(Y.BRICK) for _i in range(9)]
    assert [doc._added[c].number for c in cards] == [10, 9, 8, 7, 6, 4, 3, 2,
                                                     1]
    said = why(doc, Y.BRICK)
    assert "none left over" in said
    doc.undo(doc.changes()[2].id)
    assert doc._added[doc.add(Y.AXE)].number == 8
    done, _b = S.save(doc)
    assert why(done, Y.BRICK) == said
    # nothing is written in lobby.save to get more
    assert (slot.folder / S.LOBBY).read_bytes() == doc._lobby


@pytest.mark.parametrize("counter", [0, (1 << 64) - 1])
def test_a_counter_that_makes_no_sense(make, counter):
    doc = S.open_save(make(counter=counter), Catalog())
    assert why(doc, Y.BRICK)


@pytest.mark.parametrize("change", [
    ("_transferredItemKey", 0, 8), ("_varyExpandSlotCount", 0, 4),
    ("_currentEndurance", 0, 4)])
def test_a_save_that_keeps_items_another_way(make, change):
    """Then nothing can be added, and the rest works as before."""
    slot = make(types=Y.stored_as(*change))
    doc = S.open_save(slot, Catalog())
    assert "doesn't know how this save keeps new items" in why(doc, Y.BRICK)
    doc.set(S.MONEY, S.MONEY, 3)
    done, _b = S.save(doc)
    assert done.money.value == 3


def test_without_the_game_nothing_can_be_added(make):
    assert "Settings" in why(S.open_save(make()), Y.BRICK)


# ── the last check before the save is replaced ─────────────────────────


def _bag(b: F.Body) -> list[F.Obj]:
    return b.block("InventorySaveData").list("_inventorylist")[1].raw(
        "_itemList").items


def _put(x: F.Obj, name: str, value: int) -> None:
    x.values[x.type.index[name]] = x.bytes_for(name, value)


WRONG = {
    "another count": lambda b: _put(_bag(b)[14], "_stackCount", 8),
    "another number": lambda b: _put(_bag(b)[14], "_itemNo", 18),
    "another socket": lambda b: _put(_bag(b)[15].list(
        "_socketSaveDataList")[4], "_itemKey", 9),
    "one missing": lambda b: _bag(b).pop(),
    "one twice": lambda b: _bag(b).append(_bag(b)[15]),
    "the wrong places": lambda b: _bag(b).insert(14, _bag(b).pop()),
    "an old one gone": lambda b: _bag(b).pop(3),
    "an old one changed": lambda b: _put(_bag(b)[13], "_stackCount", 5),
    "an old one of another bag": lambda b: _put(
        b.block("InventorySaveData").list("_inventorylist")[0].list(
            "_itemList")[0], "_stackCount", 5),
}


@pytest.mark.parametrize("wrong", WRONG)
def test_a_save_with_anything_else_in_it_is_thrown_away(make, monkeypatch,
                                                        wrong):
    slot = make()
    doc = S.open_save(slot, Catalog())
    doc.add(Y.BREAD, 7)
    doc.add(Y.AXE)
    before, encode = body(slot), F.encode

    def off(like: bytes, data: bytes) -> bytes:
        b = F.parse(data)
        WRONG[wrong](b)
        assert b.to_bytes() != data
        return encode(like, b.to_bytes())
    monkeypatch.setattr(F, "encode", off)
    with pytest.raises(S.SaveProblem, match="didn't come out as asked"):
        S.save(doc)
    assert body(slot) == before and len(doc.changes()) == 2
    monkeypatch.setattr(F, "encode", encode)
    S.save(doc)
    assert len(body(slot)) > len(before)


def test_differences_with_new_objects():
    a = F.parse(Y.save_body())
    items = Y.bag_items()
    items[4][1]["_stackCount"] = 9
    items.insert(2, new(Y.BRICK, 1, 2))
    b = F.parse(Y.save_body(items))
    at = (1, "_inventorylist", 1, "_itemList")
    got = F.differences(a, b, [(*at, 2)])
    assert set(got) == {(*at, 2, F.NEW), (*at, 4, "_stackCount")}
    assert got[(*at, 2, F.NEW)][1].int("_itemKey") == Y.BRICK
    # said to be somewhere else, or not at all, it is more than one
    assert len(F.differences(a, b, [(*at, 3)])) > 2
    assert (*at, "length or next id") in F.differences(a, b)
    # and what was taken out, with the rest still in its place
    less = F.differences(b, a, (), [(*at, 2)])
    assert less == {(*at, 2, F.GONE): (got[(*at, 2, F.NEW)][1], None),
                    (*at, 5, "_stackCount"): got[(*at, 4, "_stackCount")][
                        ::-1]}
    assert (*at, "length or next id") in F.differences(
        a, b, [(*at, 2), (*at, 3)])
