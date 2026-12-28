"""The camp's Private Storage: what is in it, what can be added, and what moves
there from the bag, by hand or because rewards need the room. On made-up
saves, and on real ones with the game's own tables (skipped without
``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see ``test_save_editor_real``).
"""
from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from cdumm.engine import item_origins as O
from cdumm.engine import quest_edits as E
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_storage as R
from cdumm.engine.save_everything import Ways, look
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_finish import finish, written
from tests.test_save_journal import (  # noqa: F401 - fixtures
    body,
    end,
    gate,
    make,
)

pytestmark = pytest.mark.save_editor


@pytest.fixture(autouse=True)
def no_conditions(monkeypatch):
    """The made-up game has none that ask for an item."""
    real = R.asked_for
    monkeypatch.setattr(R, "asked_for", lambda c: frozenset() if isinstance(
        c, Y.FakeCatalog) else real(c))


NO_LIST = (Y.chest(listed=False),)
#: something in it, which shows that the player has it
MASK = Y.item(Y.SHIELD, 900, 1, 3)
#: one loose thing for each free slot of the bag of 50, the last the oldest
FULL = [Y.item(Y.GEM, 200 + i, 1, i, _timeWhenPushItem=1000 - i)
        for i in range(14, 50)]


def held(b: F.Body, place: int) -> list[F.Obj]:
    return next(x for x in b.block("InventorySaveData").list("_inventorylist")
                if x.int("_inventoryKey") == place).list("_itemList")


def in_order(b: F.Body) -> None:
    """No slot or number is there twice, and the storage's list goes by the
    slots. (The made-up bag has two the wrong way round from the start.)"""
    numbers = []
    for place in (I.BAG, R.STORAGE):
        slots = [x.int("_slotNo", 0) for x in held(b, place)]
        assert len(slots) == len(set(slots))
        numbers += [x.int("_itemNo") for x in held(b, place)]
    assert slots == sorted(slots)
    assert len(set(numbers) - {70}) == len([n for n in numbers if n != 70])


def but_its_slot(x: F.Obj) -> list:
    return [v for f, v in zip(x.type.fields, x.values) if f.name != "_slotNo"]


def with_chest(*items, more=(), known=False, **how) -> dict:
    """A save with the storage, and what is in it."""
    if known:
        how["known"] = {**how.get("known", {}), R.KNOWN: (1, 9)}
    return {"chest": (Y.chest(items),), "more": more, **how}


# ── how big it is ──────────────────────────────────────────────────────


@pytest.mark.parametrize(("levels", "slots"), [
    ({}, 240), ({"lv0": 1}, 240), ({"lv0": 1, "lv1": 1}, 340),
    ({"lv0": 1, "lv1": 1, "lv2": 1}, 440), ({"lv3": 1}, 540),
    ({"lv4": 1}, 640), ({"lv5": 1}, 1000),
    ({"lv0": 1, "lv3": 1}, 540),            # the highest counts, with gaps
    ({"lv2": 1, "lv5": 0}, 440)])           # there, and off
def test_how_big_it_is(make, levels, slots):  # noqa: F811
    doc = make(**with_chest(MASK, more=(Y.camp(**levels),)))
    assert (doc.storage_size, doc.storage_note) == (slots, "")
    assert doc.storage_used == 1


def test_never_more_than_the_game_has_a_place_for(make, monkeypatch):  # noqa: F811
    lv5 = (Y.camp(lv5=1),)
    monkeypatch.setattr(Y.FakeCatalog, "chest_slots", 900)
    assert make(**with_chest(MASK, more=lv5)).storage_size == 1000


def test_a_camp_that_isnt_known(make, monkeypatch):  # noqa: F811
    names = Y.FakeCatalog.record_names

    def other(self, stem, dlc=False):
        got = names(self, stem, dlc)
        return got | {Y.LEVEL_0 + 2: "BaseCamp_Lv3"} \
            if stem == "gameplayvariableinfo" else got
    monkeypatch.setattr(Y.FakeCatalog, "record_names", other)
    doc = make(**with_chest(MASK))
    assert doc.storage_size is None and "how big" in doc.storage_note
    assert [it.key for it in doc.storage] == [Y.SHIELD]     # still shown
    with pytest.raises(S.SaveProblem, match="how big"):
        doc.add(Y.AXE, place=R.STORAGE)


def test_a_save_without_the_camp(make):  # noqa: F811
    for how in ({}, {"chest": NO_LIST}, with_chest()):
        doc = make(counter_items=FULL, **how)
        assert doc.storage_note == R.NONE_YET and doc.storage == ()
        with pytest.raises(S.SaveProblem, match="until the camp has it"):
            doc.add(Y.AXE, place=R.STORAGE)
        with pytest.raises(S.SaveProblem, match="until the camp has it"):
            doc.move("bag/14")
        # and quests are as they always were
        bag = doc._bag_for_quests()
        assert (bag.movable, bag.chest, bag.stores) == (0, 0, frozenset())
        assert doc.journal.work.why_finish(Q.CAMP) == (
            "Your bag needs 1 free slot for the rewards. It has 0.")


# ── what is in it ──────────────────────────────────────────────────────


def test_what_is_in_it(make):  # noqa: F811
    doc = make(**with_chest(Y.item(Y.BREAD, 901, 5, 2), MASK,
                            Y.item(Y.QUEST, 902, 1, 700)))
    assert [(it.id, it.title, doc.slot_of(it.id), it.stored)
            for it in doc.storage] == [
        ("store/0", "Bread", 2, True), ("store/1", "Ringing Shield", 3, True),
        ("store/2", "Replenishing Arrows", 700, True)]
    assert doc.storage[2].note and not doc.storage[2].settings
    assert [it.id for it in doc.search("bread")] == ["store/0"]
    assert doc.in_slot(2) == "bag/2"
    assert doc.in_slot(2, R.STORAGE) == "store/0"
    # that one is past the end: it stays, and nothing new goes there
    assert {doc.slot_of(doc.add(k, place=R.STORAGE))
            for k in (Y.AXE, Y.GEM, Y.BRICK)} == {0, 1, 4}


def test_change_what_is_in_it(make):  # noqa: F811
    doc = make(**with_chest(Y.item(Y.BREAD, 901, 5, 2), MASK))
    doc.set("store/0", S.COUNT, 60)
    doc.set("store/1", S.REFINE, 4)
    assert [c.text for c in doc.changes()] == [
        "Bread, in Private Storage: count 5 \u2192 60",
        "Ringing Shield, in Private Storage: refine level 0 \u2192 4"]
    done, _backup = S.save(doc)
    assert [(it.count, it.refine) for it in done.storage] == [(60, 0), (1, 4)]
    assert not done.changes()


def test_add_to_it(make):  # noqa: F811
    doc = make(**with_chest(Y.item(Y.BREAD, 901, 5, 2), MASK))
    # more of a stack that is there goes on it, the bag's own stays apart
    p = doc.plan(Y.BREAD, R.STORAGE)
    assert p.onto == "store/0" and "in Private Storage" in p.note
    assert doc.add(Y.BREAD, 9994, R.STORAGE) == "store/0"
    with pytest.raises(S.SaveProblem, match="in Private Storage holds 9,999"):
        doc.add(Y.BREAD, 1, R.STORAGE)
    card = doc.add(Y.HIDE, 7, R.STORAGE)    # the bag has a stack of it
    axe = doc.add(Y.AXE, 2, R.STORAGE)
    there = doc.add(Y.AXE, 2)
    assert [doc.place_of(c) for c in (card, axe, there)] == [
        (0, R.STORAGE), (1, R.STORAGE), (14, I.BAG)]
    assert doc.changes()[1].text == \
        "Long Hair Hide: 7 added to Private Storage"
    done, _backup = S.save(doc)
    in_order(done._body)
    assert [(it.title, it.count) for it in done.storage] == [
        ("Long Hair Hide", 7), ("Old Axe", 1), ("Bread", 9999),
        ("Ringing Shield", 1)]


def test_what_the_storage_doesnt_take(make, monkeypatch):  # noqa: F811
    name, internal, r = Y.FakeCatalog.records[Y.AXE]
    monkeypatch.setitem(Y.FakeCatalog.records, Y.AXE, (name, internal, {
        **r, "_itemPushInventoryContentsType": struct.pack(
            "<12H", 2, *[255] * 11)}))
    doc = make(**with_chest(MASK), counter_items=[Y.item(Y.AXE, 200, 1, 14)])
    assert "Private Storage" in doc.read_offers(R.STORAGE)[Y.AXE]
    assert doc.read_offers()[Y.AXE] == ""
    with pytest.raises(S.SaveProblem, match="doesn't keep this"):
        doc.add(Y.AXE, place=R.STORAGE)
    assert "doesn't keep this" in doc.why_not_move("bag/14")
    assert "bag/14" not in doc._movable()


def test_a_full_storage(make):  # noqa: F811
    doc = make(**with_chest(*[Y.item(Y.GEM, 1000 + i, 1, i)
                              for i in range(239)]))
    assert doc.place_of(doc.add(Y.AXE, place=R.STORAGE)) == (239, R.STORAGE)
    with pytest.raises(S.SaveProblem, match="all of its 240 slots"):
        doc.add(Y.AXE, place=R.STORAGE)
    assert "all of its 240 slots" in doc.why_not_move("bag/2")
    assert doc.no_room(R.STORAGE) and not doc.no_room()


def test_its_things_come_out_as_the_game_writes_them(make):  # noqa: F811
    """A new one built for the storage is what the one there is."""
    doc = make(**with_chest(known=True))
    doc.add(Y.HELM, 5, R.STORAGE)
    doc.add(Y.HELM, 5)
    done, _backup = S.save(doc)
    (there,), here = held(done._body, R.STORAGE), held(done._body, I.BAG)[-1]
    # besides the slot only the number is another
    assert [f.name for f, a, b in zip(there.type.fields, there.values,
                                      here.values) if a != b] == [
        "_itemNo", "_slotNo"]


# ── moving by hand ─────────────────────────────────────────────────────


def test_a_move_changes_only_the_slot(make):  # noqa: F811
    dyed = Y.item(Y.SWORD, 200, 1, 14, 3, _characterConversionData=(
        "ItemSocketSaveData", {"_itemKey": 5}), _isNewMark=1)
    doc = make(**with_chest(MASK), counter_items=[dyed])
    was = body(doc)
    doc.move("bag/14")
    doc.move("bag/3")
    assert [c.text for c in doc.changes()] == [
        "Sydmon Sword: moved to Private Storage",
        "Long Hair Hide: moved to Private Storage"]
    assert {it.id for it in doc.storage if it.moved} == {"bag/14", "bag/3"}
    assert not {"bag/14", "bag/3"} & {it.id for it in doc.bag}
    now, wanted = S._edited_body(doc, doc._edits, [])
    assert sorted(p[-1] for p in wanted) == [F.GONE] * 2 + [F.NEW] * 2
    assert F.differences(was, F.parse(now), *S._moved(wanted)) == wanted
    done, _backup = S.save(doc)
    in_order(done._body)
    old = {x.int("_itemNo"): x for x in held(was, I.BAG)}
    new = {x.int("_itemNo"): x for x in held(done._body, R.STORAGE)}
    assert {n: x.int("_slotNo") for n, x in new.items()} == {
        200: 0, 86: 1, 900: 3}
    for n in (200, 86):
        assert but_its_slot(new[n]) == but_its_slot(old[n])
    assert len(held(done._body, I.BAG)) == len(old) - 2 + 1     # one twice


def test_undo_a_move(make):  # noqa: F811
    doc = make(**with_chest(MASK))
    was = written(doc).to_bytes()
    doc.move("bag/2")
    axe = doc.add(Y.AXE)                    # in the slot that is free now
    assert doc.slot_of(axe) == 2
    kept = doc.changes_now()
    doc.undo("bag/2|moved")
    assert doc.slot_of(axe) == 14 and doc.slot_of("bag/2") == 2
    in_order(written(doc))
    doc.undo(f"{axe}|{S.ADDED}")
    assert not doc.changes() and written(doc).to_bytes() == was
    doc.bring_back(kept)
    assert [it.id for it in doc.storage] == ["bag/2", "store/0"]
    again = doc.twin()
    assert again.changes_now() == kept
    assert written(again).to_bytes() == written(doc).to_bytes()
    doc.discard()
    assert written(doc).to_bytes() == was
    doc.take_over(again.changes_now())
    assert doc.changes_now() == kept


def test_a_move_with_no_way_back(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    doc.move("bag/20")
    axe = doc.add(Y.AXE)
    with pytest.raises(S.SaveProblem, match="Old Axe is new and now in its old slot"):
        doc.undo("bag/20|moved")
    doc.undo(f"{axe}|{S.ADDED}")
    doc.undo("bag/20|moved")
    assert not doc.changes()


def test_a_list_that_was_never_used(make):  # noqa: F811
    doc = make(chest=NO_LIST, known={R.KNOWN: (1, 9)})
    assert not doc.storage_note
    was = written(doc).to_bytes()
    doc.move("bag/2")
    doc.add(Y.AXE, place=R.STORAGE)
    done, _backup = S.save(doc)
    assert [it.title for it in done.storage] == ["Sydmon Sword", "Old Axe"]
    doc.discard()
    assert written(doc).to_bytes() == was


def test_what_cant_be_moved(make):  # noqa: F811
    doc = make(**with_chest(Y.item(Y.HIDE, 901, 5, 2)))
    assert "tell it apart" in doc.why_not_move("bag/9")
    assert "already" in doc.why_not_move("bag/3")
    assert doc.why_not_move("bag/6")        # one of the quest items
    doc._quick.add(Y.SWORD)
    assert "quick slot" in doc.why_not_move("bag/2")
    doc.move("bag/11")
    assert doc.why_not_move("bag/11") and doc.why_not_move("store/0")
    with pytest.raises(S.SaveProblem):
        doc.move("bag/11")


def test_everything_at_once(make):  # noqa: F811
    """A move with a count of its own, new things in both, and what a quest
    is handed."""
    doc = make(**with_chest(MASK), counter_items=[
        Y.item(Y.BREAD, 200, 1, 14), Y.item(Y.HELM, 201, 1, 15, 2)])
    doc.set("bag/3", S.COUNT, 9)
    doc.move("bag/3")
    doc.set("bag/15", S.REFINE, 7)
    new = doc.add(Y.AXE)
    assert doc.slot_of(new) == 3
    doc.add(Y.SHIELD, 1, R.STORAGE)
    doc.journal.set(finish(Q.CAMP), True)
    done, _backup = S.save(doc)
    in_order(done._body)
    assert [(it.title, it.count) for it in done.storage] == [
        ("Long Hair Hide", 9), ("Ringing Shield", 1), ("Ringing Shield", 1)]
    assert {it.title: it.count for it in done.bag}["Bread"] == 3
    assert done.item(done.in_slot(3)).title == "Old Axe"


# ── room for rewards ───────────────────────────────────────────────────


def test_just_the_room_that_rewards_need(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    w = doc.journal.work
    assert not w.why_finish(Q.CAMP)
    got = w.preview_finish(Q.CAMP)
    assert (got.space.needed, got.space.free, got.space.moves) == (1, 0, 1)
    # what is there the longest, and nothing is known of when it came
    assert [it.title for it in doc.first_to_move(1)] == ["Sydmon Sword"]
    doc.journal.set(finish(Q.CAMP), True)
    assert [c.text for c in doc.changes()][-1] == (
        "1 thing from your bag moved to Private Storage, to make room for "
        "rewards")
    line = doc.changes()[-1]
    assert line.follows and line.card == S.ROOM
    doc.undo(line.id)                       # it goes with the quest
    assert doc.changes()[-1] == line and not doc.journal.problem()
    assert doc.place_of("bag/2") == (0, R.STORAGE)
    was = body(doc)
    done, _backup = S.save(doc)
    in_order(done._body)
    assert [it.title for it in done.storage] == ["Sydmon Sword",
                                                 "Ringing Shield"]
    assert len(held(done._body, I.BAG)) == len(held(was, I.BAG)) - 1 + 1


def test_rewards_that_the_game_has_yet_to_pay(make, monkeypatch):  # noqa: F811
    """They come into the bag first. When nothing else can move, he is told
    that the storage can take them after that."""
    # the bread it takes is there, and the axe it gives has the last slot
    doc = make(**with_chest(MASK), counter_items=[
        Y.item(Y.BREAD, 200, 9, 14),
        *(Y.item(Y.AXE, 200 + i, 1, i) for i in range(15, 49))])
    doc.journal.set(finish(Q.CAMP), True)
    done, _backup = S.save(doc)
    monkeypatch.setattr(S.OpenSave, "_movable", lambda *_a: [])
    why = done.journal.work.why_finish(Q.VOYAGE)
    assert "The game puts their rewards there when you load" in why
    assert "move many of them to Private Storage" in why


def test_the_moves_go_with_the_quest(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    was = written(doc).to_bytes()
    doc.journal.set(finish(Q.CAMP), True)
    doc.journal.set(end(Q.ONE), True)
    assert len(doc.making_room()) == 2
    kept = doc.changes_now()
    assert [it.id for it in doc.twin().making_room()] == [
        it.id for it in doc.making_room()]
    doc.undo(f"{finish(Q.CAMP)}|on")
    assert len(doc.making_room()) == 1
    doc.undo(f"{end(Q.ONE)}|{N.ON}")
    assert not doc.making_room() and written(doc).to_bytes() == was
    doc.bring_back(kept)
    assert len(doc.making_room()) == 2
    # room that he makes himself is used first
    doc.move("bag/30")
    assert len(doc.making_room()) == 1


def test_a_challenge_makes_room(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    assert not doc.journal.why_not(end(Q.ONE))
    got = doc.journal.look_ahead(more=True)
    assert got.space.moves == got.space.needed > 0 and not got.full
    doc.journal.finish_sealed(more=True)
    done, _backup = S.save(doc)
    in_order(done._body)
    assert done.storage_used == 1 + got.space.moves


def test_never_the_ones_that_must_stay(make):  # noqa: F811
    doc = make(**with_chest(Y.item(Y.HIDE, 901, 5, 2)), counter_items=[
        Y.item(Y.BREAD, 200, 5, 14),        # a quest takes it
        Y.item(Y.FLY, 201, 1, 15),          # so does another
        Y.item(Y.SPOON, 202, 1, 16),        # and that
        Y.item(Y.HELM, 203, 1, 17), Y.item(Y.HELM, 204, 1, 18),
        Y.item(Y.HELM, 205, 1, 60)])        # past the slots that count
    assert doc._movable()[-1] != "bag/17"
    doc.set("bag/17", S.REFINE, 4)          # he looked at this one himself
    keys = {doc.item(c).key for c in doc._movable()}
    assert not keys & {S.COPPER, Y.QUEST, Y.TWIN, Y.BREAD, Y.FLY, Y.SPOON,
                       Y.OATS,              # a stack that a reward goes on
                       Y.HIDE}              # and one that is there already
    assert {Y.SWORD, Y.HELM, Y.RING} <= keys
    assert "bag/19" not in doc._movable()
    assert doc._movable()[-1] == "bag/17"   # so it is the last one to move
    doc._quick.add(Y.RING)
    assert Y.RING not in {doc.item(c).key for c in doc._movable()}


@pytest.mark.parametrize("more", [
    {"category": 4001}, {"kind": 54}, {"category": 2402}, {"kind": 14},
    {"group": 2}, {"group": 99}])
def test_what_the_game_looks_for_in_the_bag(make, monkeypatch, more):  # noqa: F811
    """Papers, keys, what brings you back to life, ammunition, and what is
    for a special mount: only the player moves them."""
    doc = make(**with_chest(MASK), counter_items=FULL)
    assert "bag/20" in doc._movable()
    monkeypatch.setitem(Y.FakeCatalog.records, Y.GEM,
                        Y._record("Keen Gem", stack=1, **more))
    doc = make(**with_chest(MASK), counter_items=FULL)
    assert not {f"bag/{i}" for i in range(14, 50)} & set(doc._movable())
    assert "bag/4" not in doc._movable()    # the artifacts
    doc.move("bag/20")


@pytest.mark.parametrize("asked", [frozenset({Y.GEM}), None])
def test_what_a_condition_asks_for_stays(make, monkeypatch, asked):  # noqa: F811
    """A quest can look whether the player has something. When CDUMM can't
    read what they look for, nothing moves by itself."""
    monkeypatch.setattr(R, "asked_for", lambda _c: asked)
    doc = make(**with_chest(MASK), counter_items=FULL)
    assert "bag/20" not in doc._movable()
    assert bool(doc._movable()) == (asked is not None)


def test_what_a_condition_asks_for_by_its_group_stays(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(R, "asked_for", lambda _c: frozenset(
        {"itemgroup_main"}))
    assert not make(**with_chest(MASK), counter_items=FULL)._movable()


def test_the_conditions_name_items_and_groups(monkeypatch):
    texts = ("CheckHaveItemGroupPrice(ItemGroup_Trade)>=Money_Copper(5)",
             "!CheckHaveItem(Old_Axe)", "ItemGroupKey(ItemGroup_Plate)",
             "CheckMainMercenaryHaveItemGroupPrice( ItemGroup_Packed )")
    monkeypatch.setattr(O._Reader, "rows", lambda *_a, **_k: (
        (i, {"_originalString": t.encode()}) for i, t in enumerate(texts)))
    got = O.asked_for(Y.FakeCatalog())
    assert Y.AXE in got
    assert {"itemgroup_trade", "itemgroup_packed"} <= got
    assert "itemgroup_plate" not in got     # it is about another thing


def test_a_quest_that_starts_again_needs_its_things(make):  # noqa: F811
    doc = make(**with_chest(MASK),
               quests={Q.AMBUSH: 5, Q.CAMP: 5, Q.FAVOR: 5, Q.SIEGE: 5})
    takes, _gives = doc.journal.still_moves()
    assert Y.BREAD not in takes
    doc.journal.set(f"{E.RESTART}{Q.CAMP}", True)
    takes, _gives = doc.journal.still_moves()
    assert Y.BREAD in takes


def test_both_are_full(make):  # noqa: F811
    # ten slots are left to the game, and the marked money needs none
    gems = [Y.item(Y.GEM, 1000 + i, 1, i) for i in range(240)]
    for free, why in ((10, True), (11, False)):
        doc = make(**with_chest(*gems[free:]), counter_items=FULL)
        said = doc.journal.work.why_finish(Q.CAMP)
        assert bool(said) == why
        assert not why or said == (
            "Your bag needs 1 free slot for the rewards. It has 0.")
        assert bool(doc.journal.why_not(end(Q.ONE))) or not why
    # what isn't enough is said too
    doc = make(**with_chest(*gems[11:]), counter_items=FULL)
    doc.journal.set(finish(Q.CAMP), True)
    assert "There is no room in your bag" in doc.journal.why_not(end(Q.ONE))
    # and nothing else goes in the last slots
    with pytest.raises(S.SaveProblem, match="are for the things"):
        doc.add(Y.AXE, place=R.STORAGE)
    assert "are for the things" in doc.why_not_move("bag/30")
    done, _backup = S.save(doc)
    assert max(x.int("_slotNo") for x in held(done._body, R.STORAGE)) == 239


def test_one_that_was_changed_moves_as_it_is_then(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=[
        Y.item(Y.HELM, 200 + i, 1, i) for i in range(14, 50)])
    doc._quick |= {it.key for it in doc.bag} - {Y.HELM}
    for card in doc._movable():
        doc.set(card, S.REFINE, 3)
    doc.journal.set(finish(Q.CAMP), True)
    (it,) = doc.making_room()
    want = (it.title, it.count, it.refine)
    assert it.refine == 3
    done, _backup = S.save(doc)
    in_order(done._body)
    assert want in {(x.title, x.count, x.refine) for x in done.storage}


def test_marked_rewards_may_go_there_by_themselves(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    works = doc.journal.work.book.works
    camp = works.quests[Q.CAMP]
    last = camp.steps[-1]
    works.quests[Q.CAMP] = replace(camp, steps=(*camp.steps[:-1], replace(
        last, results=(replace(last.results[0], items=((Y.AXE, 2),)),))))
    got = doc.journal.work.preview_finish(Q.CAMP)
    # the bag has room for them all the same
    assert (got.plan.sent, got.space.moves) == (2, 3)
    bag = doc._bag_for_quests()
    assert got.plan.space(replace(bag, chest=4)).lacks == 1
    assert not got.plan.space(replace(bag, chest=5)).lacks


def with_a_brick(doc: S.OpenSave) -> S.OpenSave:
    """One of the camp's extra goals gives a brick, which CDUMM hands out."""
    works = doc.journal.work.book.works
    works.things[Y.BRICK] = replace(works.things[Y.AXE], key=Y.BRICK,
                                    offer=I.Offer(Y.BRICK, 1, 0, 0, 0, (),
                                                  False), gift=True)
    camp = works.quests[Q.CAMP]
    first = camp.steps[1]
    works.quests[Q.CAMP] = replace(camp, steps=(
        camp.steps[0], replace(first, goals=(*first.goals, replace(
            first.goals[0], key=5223, optional=True, results=(
                replace(first.goals[0].results[1], items=((Y.BRICK, 1),)),
            )))), *camp.steps[2:]))
    return doc


def test_a_gift_goes_there_by_itself(make):  # noqa: F811
    """What CDUMM hands out for a reward that the game wouldn't give takes no
    room in a full bag, as nothing takes it again."""
    doc = with_a_brick(make(**with_chest(MASK), counter_items=FULL))
    doc.journal.set(finish(Q.CAMP), True)
    s = doc.journal.space()
    assert (s.gifts, s.moves, s.lacks) == (1, 1, 0)
    done, _backup = S.save(doc)
    in_order(done._body)
    assert {it.title for it in done.storage} == {
        "Brick", "Sydmon Sword", "Ringing Shield"}
    # with room in the bag it goes where it always went
    doc = with_a_brick(make(**with_chest(MASK)))
    doc.journal.set(finish(Q.CAMP), True)
    assert not doc.journal.space().gifts
    done, _backup = S.save(doc)
    assert "Brick" in {it.title for it in done.bag}


def test_nothing_moves_unasked(make):  # noqa: F811
    """A save that still waits for rewards opens without any change, however
    full its bag is, and it isn't made fuller than they allow."""
    doc = make(**with_chest(MASK), counter_items=FULL[:-1])
    doc.journal.set(end(Q.ONE), True)
    done, _backup = S.save(doc)
    assert not done.changes()
    with pytest.raises(S.SaveProblem, match="are for the rewards"):
        done.add(Y.AXE)
    done._added["new/1"] = S._Added(I.Offer(Y.AXE, 1, 0, 0, 0, (), False),
                                    49, 5, 1, 0)
    done._slots["new/1"] = 49
    assert len(done.changes()) == 1 and not done.making_room()
    assert "Take out 1 thing you added" in done.journal.problem()
    # what is completed now makes room for both
    done.journal.set(end(Q.TWO), True)
    assert len(done.making_room()) == 2 and not done.journal.problem()


def test_complete_everything_makes_room(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    without = look(make(counter_items=FULL).twin(), Ways(plain=True))
    doc = make(**with_chest(MASK), counter_items=FULL)
    got = look(doc.twin(), Ways(plain=True))
    assert len(got.quests.quests) > len(without.quests.quests)
    assert without.space.moves == 0 and not without.moved
    assert got.space.moves == len(got.moved) > 0 and not got.lacks
    doc.take_over(got.changes)
    assert tuple(it.title for it in doc.making_room()) == got.moved
    done, _backup = S.save(doc)
    in_order(done._body)
    assert done.storage_used == 1 + got.space.moves


# ── real saves ─────────────────────────────────────────────────────────


def test_a_real_storage(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    if doc.storage_note:
        assert not doc.storage
        pytest.skip("this save has no Private Storage yet")
    assert doc.storage_size in {240 + n for n in R.EXTRA}
    was = {x.int("_itemNo"): x for x in held(doc._body, I.BAG)}
    cards = [it.id for it in doc.bag if not doc.why_not_move(it.id)][:20]
    for c in cards:
        doc.move(c)
    assert len(cards) == 20
    done, _backup = S.save(doc)
    in_order(done._body)
    now = {x.int("_itemNo"): x for x in held(done._body, R.STORAGE)}
    for n in was.keys() & now.keys():
        assert but_its_slot(was[n]) == but_its_slot(now[n])
    assert len(was.keys() & now.keys()) == 20


def test_a_real_one_makes_room(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    doc.open_journal()
    if doc.storage_note:
        pytest.skip("this save has no Private Storage yet")
    w = doc.journal.work
    bag = doc._bag_for_quests()
    got = w.preview_all(True, True)
    less = E.Q.fit(w.book, w._rows_now(), replace(
        w._bag(), movable=0, chest=0), got.quests)[0]
    assert len(got.quests) >= len(less.quests)
    if not got.quests:
        pytest.skip("no quest is left to complete here")
    w.finish_all(got)
    assert not doc.journal.problem()
    moves = doc.making_room()
    assert len(moves) == max(0, got.space.needed - bag.room
                             ) - got.space.gifts
    used = doc.storage_used
    done, _backup = S.save(doc)
    in_order(done._body)
    assert done.storage_used == used + len(moves) + got.space.gifts
    assert max((x.int("_slotNo") for x in held(done._body, R.STORAGE)
                if x.int("_itemNo") in {
                    y.int("_itemNo") for y in held(doc._body, I.BAG)}),
               default=0) < done.storage_size
