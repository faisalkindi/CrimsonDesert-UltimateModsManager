"""Completing and resetting quests: on made-up saves, and on real ones with
the game's own tables (skipped without ``CDUMM_TEST_SAVES`` and
``CDUMM_GAME_DIR``; see ``test_save_editor_real``). ``Load`` does with a
written save what the program of the game was read to do with it."""
from __future__ import annotations

import random
import struct
from collections import Counter
from dataclasses import replace

import pytest

from cdumm.engine import quest_edits as E
from cdumm.engine import quest_finish as Z
from cdumm.engine import quest_work as K
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_storage as R
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.quest_tables import QuestBook
from tests import journal_synthetic as Q
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y
from tests.test_save_editor_everything import STEPS as OTHERS
from tests.test_save_editor_everything import read_all
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_journal import (  # noqa: F401 - fixtures
    body,
    changed_rows,
    gate,
    make,
    rows,
    shown,
)

pytestmark = pytest.mark.save_editor

MISSIONS, QUESTS, FIGHTS, SCENES, PLACES = (
    "_missionStateList", "_questStateList", "_questGaugeStateList",
    "_stageStateData", "_factionNodeElementSaveDataList")


def finish(key: int) -> str:
    return f"{E.FINISH}{key}"


def restart(key: int) -> str:
    return f"{E.RESTART}{key}"


def written(doc: S.OpenSave) -> F.Body:
    return F.parse(S._edited_body(doc, doc._edits,
                                  list(doc._added.values()))[0])


def quest_rows(b: F.Body) -> dict[int, dict]:
    return {x.int("_questKey"): {k: v for k, v in shown(x).items()
                                 if k != "_questKey"}
            for x in b.block("QuestSaveData").list(QUESTS)}


def of_list(b: F.Body, name: str) -> dict[int, dict]:
    if name == PLACES:
        return {x.int("_ownerFactionKey"): shown(x)
                for x in b.block("FactionSaveData").list(name)}
    return {x.int("_key"): shown(x)
            for x in b.block("QuestSaveData").list(name)}


def things(b: F.Body) -> tuple[Counter, Counter]:
    """How many of each item there are in the bag and with the quest items,
    and how many slots they take."""
    n, slots = Counter(), Counter()
    for bag in b.block("InventorySaveData").list("_inventorylist"):
        if bag.int("_inventoryKey") in (I.BAG, I.QUEST_BAG):
            for x in bag.list("_itemList"):
                n[x.int("_itemKey")] += x.int("_stackCount", 1)
                slots[x.int("_itemKey")] += 1
    return n, slots


class Load:
    """What the game does with the quests of a save when it loads it: the
    marked rewards of what is finished (its list A), then what finished
    steps still need (list C), then the quests that end with it."""

    def __init__(self, b: F.Body, book: QuestBook):
        works = book.works
        self.tasks = {t.key: t for w in works.quests.values()
                      for t in w.tasks()}
        tops = {s.key: s for w in works.quests.values() for s in w.steps}
        q = b.block("QuestSaveData")
        order = [x.int("_key") for x in q.list(MISSIONS)]
        self.state = {x.int("_key"): x.int("_state")
                      for x in q.list(MISSIONS)}
        self.quests = {x.int("_questKey"): x.int("_state")
                       for x in q.list(QUESTS)}
        self.count, _slots = things(b)
        self.paid: Counter = Counter()          # (step, number of its result)
        self.failed: list[int] = []
        self.knows: set[int] = set()
        for x in q.list(MISSIONS):
            t = self.tasks.get(x.int("_key"))
            if t is None or x.int("_state") != 5:
                continue
            paid = struct.iter_unpack("<I", x.raw("_usedTagList") or b"")
            paid = {k for k, in paid}
            for i, r in enumerate(t.results):
                self.knows.update(r.knows)
                if r.is_due(paid):
                    self._do(t, i, r)
        for k in order:
            if k not in tops or self.state[k] != 5:
                continue
            for g in tops[k].goals:
                if not g.optional and self.state.get(g.key) != 5:
                    self.state[g.key] = 5
                    # one that can't be taken stops all of its results
                    has = Counter(self.count)
                    for r in g.results:
                        has.update(dict(r.items))
                        has[r.item] -= r.count
                    if any(r.insists and has[r.item] < 0
                           for r in g.results):
                        self.failed.append(g.key)
                        continue
                    for i, r in enumerate(g.results):
                        self._do(g, i, r)
        for key, w in works.quests.items():
            if self.quests.get(key) == 2 and all(
                    s.optional or self.state.get(s.key) == 5
                    for s in w.steps):
                self.quests[key] = 5

    def _do(self, t: K.Task, i: int, r: K.Result) -> None:
        self.paid[t.key, i] += 1
        if r.kind == K.TAKES:
            self.count[r.item] -= min(r.count, self.count[r.item])
        self.knows.update(r.knows)
        for item, n in r.items:
            self.count[item] += n


# ── one quest ──────────────────────────────────────────────────────────


def test_completing_a_quest(make):  # noqa: F811
    doc = make()
    j, w, was = doc.journal, doc.journal.work, body(doc)
    assert not w.shut and not w.why_finish(Q.CAMP)
    j.set(finish(Q.CAMP), True)
    (line,) = doc.changes()
    assert (line.card, line.text) == (finish(Q.CAMP), (
        "A New Camp: completed, with 3 Bread added for it"))
    assert w.card(Q.CAMP) == finish(Q.CAMP) and not j.problem()
    done, backup = S.save(doc)
    now = body(doc)
    # only its steps: what is finished and its goals stay as they are, the
    # row that was there keeps its mark, and a new one has none
    assert changed_rows(was, now) == {
        522: {"_state": 5, "_uiState": 1, "_branchedTime": 700,
              "_completedTime": 901, "_usedTagList": Q.tags(Q.START),
              "_newAlarm": 0},
        523: {"_state": 5, "_uiState": 1, "_branchedTime": 902,
              "_completedTime": 902, "_newAlarm": 0}}
    assert quest_rows(was) == quest_rows(now)       # it ran before
    assert things(now)[0] - things(was)[0] == Counter({Y.BREAD: 3})
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now)} == {"QuestSaveData", "InventorySaveData"}
    game = Load(now, w.book)
    assert game.quests[Q.CAMP] == 5 and not game.failed
    assert Q.COLOUR in game.knows
    assert game.count == things(was)[0] + Counter({Y.AXE: 1, 1: 500})
    # what the page says then
    again = done.journal.work
    assert again.will_finish(Q.CAMP) and not done.changes()
    assert "when you load" in again.why_finish(Q.CAMP)
    S.restore(doc.slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_one_that_never_began(make):  # noqa: F811
    doc = make(places={**Q.HELD, Q.TOWN: {"_factionState": 2}})
    was = body(doc)
    doc.journal.set(finish(Q.SIEGE), True)
    # what it takes only the favor gives, so that comes along
    assert doc.journal.work.finishing == {
        Q.SIEGE: E.PICKED, Q.FAVOR: E.CAME_WITH}
    now = written(doc)
    assert quest_rows(now)[Q.SIEGE]["_state"] == 2
    assert rows(now)[531]["_state"] == rows(now)[541]["_state"] == 5
    assert things(now)[0][Y.SPOON] == 2
    assert of_list(now, FIGHTS) == {Q.FIGHT: {"_state": 5}}
    # the place is free as those of finished quests are, the others stay
    assert of_list(now, PLACES) == {
        **of_list(was, PLACES), Q.FORT: {
            "_ownerFactionKey": Q.FORT, "_factionState": 2,
            "_researchProgress": 7, "_blockadingFactionKey": 1000000}}
    game = Load(now, doc.journal.work.book)
    assert not game.failed and game.quests[Q.SIEGE] == 5
    # the one that brought it takes it along
    doc.undo(f"{finish(Q.SIEGE)}|on")
    assert not doc.changes() and written(doc).to_bytes() == was.to_bytes()
    doc.journal.set(finish(Q.SIEGE), True)
    doc.undo(f"{finish(Q.FAVOR)}|on")
    assert not doc.changes()


@pytest.mark.parametrize("state", [None, 0, 1, 3, 4])
def test_the_row_of_a_quest(make, state):  # noqa: F811
    more = {} if state is None else {Q.FAVOR: {
        "_state": state, "_delayedFromQuestKey": Q.AMBUSH, "_delayTime": 5,
        "_completedTime": 6}}
    doc = make(quests={Q.AMBUSH: 5, **more})
    doc.journal.set(finish(Q.FAVOR), True)
    now = quest_rows(written(doc))
    assert now[Q.FAVOR] == {"_state": 2, "_branchedTime": 901}
    assert list(now) == [Q.AMBUSH, Q.FAVOR]


def test_a_place_that_another_quest_fights_for(make):  # noqa: F811
    doc = make()
    doc.journal.set(finish(Q.SIEGE), True)
    now = of_list(written(doc), PLACES)
    assert now[Q.FORT]["_factionState"] == 2
    assert now[Q.TOWN] == {**now[Q.TOWN], "_isBlock": 1, "_factionState": 3}
    # that one is finished
    doc = make(quests={Q.SIEGE: 2, Q.REWARD: 5}, fights={Q.FIGHT: 4})
    doc.journal.set(finish(Q.SIEGE), True)
    b = written(doc)
    assert of_list(b, PLACES)[Q.TOWN]["_factionState"] == 2
    assert of_list(b, FIGHTS) == {Q.FIGHT: {"_state": 4}}


def test_a_step_left_for_the_player_and_extra_goals(make):  # noqa: F811
    doc = make()
    w = doc.journal.work
    p = w.preview_finish(Q.FISH).plan
    assert p.left == {Q.FISH: [(561, Q.FLY)]}
    assert w.lost_texts(p, [Q.FISH]) == ([], 2)
    w.everything = True
    assert w.lost_texts(p, [Q.FISH]) == (
        ["Prison Key", "600 Hernand contribution"], 0)
    w.everything = False
    doc.journal.set(finish(Q.FISH), True)
    # not her name: nobody has met her
    assert [c.text for c in doc.changes()] == [
        ("A quest you haven't met yet: its steps done, with what it needs "
         "added")]
    was, now = body(doc), written(doc)
    new = changed_rows(was, now)
    # the one without a name stays open, the goal that gives something is
    # done, and the one that gives nothing isn't there
    assert {k: v["_state"] for k, v in new.items()} == {
        560: 2, 5622: 5, 562: 5}
    assert "_completedTime" not in new[560]
    game = Load(now, w.book)
    assert game.quests[Q.FISH] == 2 and not game.failed
    assert game.count == things(was)[0] + Counter({Y.OATS: 5, 1: 100})


def test_with_the_creature_in_the_bag_the_step_is_done(make):  # noqa: F811
    doc = make(counter_items=[Y.item(Q.FLY, 300, 1, 30)])
    w = doc.journal.work
    assert not w.why_finish(Q.REWARD)
    doc.journal.set(finish(Q.FISH), True)
    assert not w.plan().left
    assert Load(written(doc), w.book).count[Q.FLY] == 0
    # there is only one of it, and the fisher can do without it
    doc.journal.set(finish(Q.REWARD), True)
    assert w.plan().left == {Q.FISH: [(561, Q.FLY)]} and not w.problem()


@pytest.mark.parametrize("key, how, why", [
    (Q.AMBUSH, {}, "You have finished this quest."),
    (Q.REWARD, {}, (
        "The step \u201cMeet the guild\u201d needs Fruit Fly, and CDUMM can't "
        "add that. Do this step in the game, or get that there and complete "
        "the quest here again.")),
    (Q.SIEGE, {"quests": {Q.FAVOR: 5}},
     ("You need Strange Hat for this, and CDUMM can't add it. You get it in "
      "\u201cA Favor\u201d.")),
    # its row comes before that of the one that gives it
    (Q.SIEGE, {"missions": Q.rows(_541=None, _5411=None)},
     ("You need Strange Hat for this, and CDUMM can't add it. You get it in "
      "\u201cA Favor\u201d. Complete that one first, load the save, save in "
      "the game and open it here again.")),
    (Q.FAVOR, {"missions": Q.rows(_541=Q.ENDED, _5411=Q.ENDED)},
     "All its steps are done already."),
    (Q.FAVOR, {"missions": Q.rows(_541=Q.ENDED)},
     "This quest finishes when you load the save in the game."),
    (99, {}, "There is no such quest.")])
def test_why_one_cant_be_completed(make, key, how, why):  # noqa: F811
    j = make(**how).journal
    if "needs" in why or "need " in why:
        # steps, items and quests the player hasn't come to aren't named
        said = j.why_not(finish(key))
        assert "Tick" in said and "Meet" not in said and "Hat" not in said
        j.work.everything = True
    assert j.why_not(finish(key)) == why
    with pytest.raises(BadValue):
        j.set(finish(key), True)
    assert not j.changes()


def test_no_room_in_the_bag(make):  # noqa: F811
    full = [Y.item(Y.BREAD, 200 + i, 100, i) for i in range(14, 50)]
    # the slot 13 is taken, and three breads go on the stack
    doc = make(counter_items=full)
    w = doc.journal.work
    assert w.why_finish(Q.CAMP) == (
        "Your bag needs 1 free slot for the rewards. It has 0.")
    got = w.preview_all(True, True)
    assert set(got.out) >= {Q.CAMP} and Q.CAMP not in got.quests
    assert got.no_room and Q.FAVOR in got.quests
    # with that many slots there is room for the others, and with one less
    # there isn't
    for free, fits in ((got.later, True), (got.later - 1, False)):
        now = make(counter_items=full[:-free]).journal.work.preview_all(
            True, True)
        assert (now.no_room, now.later) == (0, 0) if fits else now.later
    doc = make(counter_items=full[:-1])
    w = doc.journal.work
    assert not w.why_finish(Q.CAMP)
    doc.journal.set(finish(Q.CAMP), True)
    # the last one is spoken for
    assert "rewards of quests" in doc.no_room()
    with pytest.raises(S.SaveProblem, match="rewards of quests"):
        doc.add(Y.AXE, 1)
    doc.undo(f"{finish(Q.CAMP)}|on")
    doc.add(Y.AXE, 1)
    assert "It has 0" in w.why_finish(Q.CAMP)


def test_the_bag_changes_after_it(make):  # noqa: F811
    doc = make(counter_items=[Y.item(Y.BREAD, 200, 7, 20)])
    doc.journal.set(finish(Q.CAMP), True)
    assert [c.text for c in doc.changes()] == ["A New Camp: completed"]
    doc.set("bag/14", S.COUNT, 1)
    assert "with 2 Bread added" in doc.changes()[-1].text
    was = body(doc)
    S.save(doc)
    assert things(body(doc))[0][Y.BREAD] == 3
    assert things(was)[1] == things(body(doc))[1]       # on its stack


def test_no_number_left(make):  # noqa: F811
    doc = make(counter=1)               # one is left
    assert not doc.journal.why_not(finish(Q.CAMP))
    one = Y.item(Y.GEM, 1, 1, 30)
    doc = make(counter=1, counter_items=[one])
    assert "number of its own" in doc.journal.why_not(finish(Q.CAMP))
    # one that puts nothing in the save goes
    doc = make(counter=1, counter_items=[
        one, Y.item(Y.BREAD, 200, 7, 20)])
    doc.journal.set(finish(Q.CAMP), True)
    assert Load(written(doc), doc.journal.work.book).quests[Q.CAMP] == 5


def test_a_quick_slot_holds_it(make):  # noqa: F811
    doc = make()
    doc._quick.add(Y.BREAD)
    assert "quick slot" in doc.journal.why_not(finish(Q.CAMP))


# ── those before it, and all of them ───────────────────────────────────


def test_the_quests_before_it(make):  # noqa: F811
    doc = make()
    w = doc.journal.work
    assert w.before(Q.SIEGE) == [Q.CAMP]
    assert set(w.before(Q.REWARD)) == {Q.CAMP, Q.SIEGE, Q.FAVOR}
    got = w.preview_finish(Q.SIEGE, True)
    assert set(got.quests) == {Q.CAMP, Q.SIEGE, Q.FAVOR}
    assert got.needed == (Q.FAVOR,) and not got.why
    w.finish(Q.SIEGE, True)
    assert w.finishing == {Q.CAMP: E.CAME_WITH, Q.SIEGE: E.WITH_MORE,
                           Q.FAVOR: E.CAME_WITH}
    # one that is picked too stays when the other goes
    w.finish(Q.CAMP)
    w.take_back(finish(Q.SIEGE))
    assert w.finishing == {Q.CAMP: E.PICKED}


def test_all_at_once(make):  # noqa: F811
    doc = make()
    w, was = doc.journal.work, body(doc)
    none = w.preview_all(False, False)
    assert none.why and not none.quests
    w.everything = True                     # or it doesn't say which one
    story, faction = w.preview_all(True, False), w.preview_all(False, True)
    # what the main one takes comes from a faction quest
    assert story.quests == (Q.CAMP,) and "A Favor" in story.out[Q.SIEGE]
    assert set(faction.quests) == {Q.FAVOR, Q.FISH, Q.VOYAGE}
    assert "Fruit Fly" in faction.out[Q.REWARD]
    both = w.preview_all(True, True)
    assert set(both.quests) == {Q.CAMP, Q.SIEGE, Q.FAVOR, Q.FISH, Q.VOYAGE}
    w.finish_all(both)
    assert len(doc.changes()) == 5 and not doc.journal.problem()
    game = Load(written(doc), w.book)
    assert not game.failed and max(game.paid.values()) == 1
    assert [k for k, s in game.quests.items() if s == 5 and k > 50] == [
        Q.AMBUSH, Q.CAMP, Q.SIEGE, Q.FAVOR, Q.VOYAGE]
    assert w.preview_all(True, True).why
    # nothing of a challenge moved
    a, b = rows(was), rows(written(doc))
    assert all(a[k] == b[k] for k in a if k not in w.book.works.quest_of)
    done, backup = S.save(doc)
    assert not done.changes()
    S.restore(doc.slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_many_are_one_line(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "_MANY", 2)
    doc = make()
    w = doc.journal.work
    w.finish(Q.SIEGE, True)
    assert [(c.id, c.text) for c in doc.changes()] == [
        (f"{E.FINISH_WITH}|on",
         "Quests that go with another: 2 completed"),
        (f"{finish(Q.SIEGE)}|on",
         "A quest you haven't met yet: completed")]
    # without the one that gives what it takes it can't be
    doc.undo(f"{E.FINISH_WITH}|on")
    assert not doc.changes()
    w.finish_all(w.preview_all(True, True))
    (line,) = doc.changes()
    assert (line.card, line.text) == (
        E.ALL, "Quests: 4 completed, 1 with their steps done")
    doc.undo(line.id)
    assert not doc._edits


def test_a_quest_of_the_dlc(make, gate):  # noqa: F811
    doc = make()
    doc.journal.set(finish(Q.VOYAGE), True)
    assert doc.journal.uses_dlc()
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(S.SaveProblem, match="use the DLC"):
        S.save(doc)
    w = make().journal.work
    assert w.why_finish(Q.VOYAGE) == "There is no such quest."
    # it is a faction quest
    assert [w.preview_all(*of).dlc for of in (
        (True, True), (False, True), (True, False))] == [1, 1, 0]


# ── starting anew ──────────────────────────────────────────────────────


def test_resetting_a_quest(make):  # noqa: F811
    doc = make(quests={Q.AMBUSH: {"_state": 5, "_branchedTime": 3,
                                  "_completedTime": 4}, Q.CAMP: 2})
    j, was = doc.journal, body(doc)
    j.set(restart(Q.AMBUSH), True)
    assert [c.text for c in doc.changes()] == ["Ambush: reset"]
    done, backup = S.save(doc)
    now = body(doc)
    assert quest_rows(now)[Q.AMBUSH] == {
        "_state": 1, "_delayedFromQuestKey": Q.AMBUSH}
    a, b = rows(was), rows(now)
    assert a.keys() - b.keys() == {511, 5111}
    assert all(a[k] == b[k] for k in b)
    assert list(of_list(now, SCENES)) == [1]
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now, gone=[(i, n, k) for i, x in enumerate(was.blocks)
                        for n in (MISSIONS, SCENES)
                        if x.type.name == "QuestSaveData"
                        for k, r in enumerate(x.list(n))
                        if r.int("_key") in (511, 5111, *Q.SCENES)])
            } == {"QuestSaveData"}
    again = done.journal.work
    assert again.will_restart(Q.AMBUSH)
    assert "starts again when" in again.why_restart(Q.AMBUSH)
    # it can still be completed instead
    done.journal.set(finish(Q.AMBUSH), True)
    game = Load(written(done), again.book)
    assert game.quests[Q.AMBUSH] == 5
    assert game.count == things(was)[0] + Counter({Y.BREAD: 2})
    S.restore(doc.slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_those_after_it(make):  # noqa: F811
    doc = make()
    w = doc.journal.work
    # the ones the player hasn't started aren't asked about
    assert w.after(Q.AMBUSH) == [Q.FAVOR, Q.CAMP]
    assert w.why_restart(Q.SIEGE) == "You haven't started this quest."
    with pytest.raises(BadValue):
        w.restart(Q.SIEGE)
    w.restart(Q.AMBUSH, True)
    assert w.restarting == {Q.FAVOR: E.CAME_WITH, Q.CAMP: E.CAME_WITH,
                            Q.AMBUSH: E.WITH_MORE}
    assert not {522, 5221, 541, 511} & rows(written(doc)).keys()
    w.take_back(restart(Q.AMBUSH))
    assert not doc._edits


def test_one_or_the_other(make):  # noqa: F811
    doc = make()
    w = doc.journal.work
    w.finish(Q.CAMP)
    w.restart(Q.CAMP)
    assert not w.finishing and w.card(Q.CAMP) == restart(Q.CAMP)
    assert "Take that back" in w.why_finish(Q.CAMP)
    # it isn't completed on the side either
    assert Q.CAMP not in w.before(Q.SIEGE)
    assert Q.CAMP not in w.preview_all(True, True).quests
    # the reset one doesn't give what the other takes
    w.take_back(restart(Q.CAMP))
    w.finish(Q.SIEGE)
    w.restart(Q.FAVOR)
    assert not w.finishing


#: both are done, and what one gave the other took
BOTH = {"quests": {Q.AMBUSH: 5, Q.CAMP: 5, Q.SIEGE: 5, Q.FAVOR: 5},
        "missions": Q.rows(**{f"_{k}": Q.ENDED for k in (
            522, Q.GUARD, Q.SCOUT, 523, 5231, 531, 5311, 541, Q.WHEAT)})}


def test_what_only_a_finished_quest_gives(make):  # noqa: F811
    """A quest that takes it can't be done again without that one."""
    doc = make(**BOTH)
    was = body(doc)
    w = doc.journal.work
    assert not w.why_restart(Q.SIEGE)
    assert w.needed_again(Q.SIEGE) == [Q.FAVOR]
    assert not w.needed_again(Q.FAVOR) and not w.needed_again(Q.CAMP)
    w.restart(Q.SIEGE)
    assert w.restarting == {Q.FAVOR: E.CAME_WITH, Q.SIEGE: E.PICKED}
    # neither stays without the other
    w.take_back(restart(Q.FAVOR))
    assert not doc._edits
    w.restart(Q.SIEGE)
    w.take_back(restart(Q.SIEGE))
    assert not doc._edits
    # one that was picked itself does
    w.restart(Q.FAVOR)
    w.restart(Q.SIEGE)
    w.take_back(restart(Q.SIEGE))
    assert w.restarting == {Q.FAVOR: E.PICKED}
    w.restart(Q.SIEGE)
    done, _backup = S.save(doc)
    # and what the dialog says holds: completing it goes
    again = done.journal.work
    assert not again.why_finish(Q.SIEGE)
    again.finish(Q.SIEGE)
    game = Load(written(done), again.book)
    assert not game.failed
    assert game.quests[Q.SIEGE] == game.quests[Q.FAVOR] == 5
    assert game.count[Q.SECRET] == things(was)[0][Q.SECRET]


def test_it_stays_when_the_item_is_there(make):  # noqa: F811
    w = make(**BOTH, held=[(Q.SECRET, 3)]).journal.work
    assert not w.needed_again(Q.SIEGE)
    # or still comes: that one goes on
    w = make(quests={**BOTH["quests"], Q.FAVOR: 2}, missions=Q.rows(
        _531=Q.ENDED, _5311=Q.ENDED)).journal.work
    assert not w.needed_again(Q.SIEGE)


def test_one_that_gives_it_and_cant_be_reset(make, monkeypatch):  # noqa: F811
    w = make(**BOTH).journal.work
    why = w._why_not_again
    monkeypatch.setattr(w, "_why_not_again", lambda k: "No." if k == Q.FAVOR
                        else why(k))
    assert w.why_restart(Q.SIEGE) == (
        "This quest needs something that only \u201cA Favor\u201d gives, "
        "and that one can't be reset.")
    assert Q.SIEGE not in w.after(Q.CAMP)


def test_those_after_it_that_were_to_be_completed(make):  # noqa: F811
    """None is lost on the way, whatever was chosen before."""
    w = make().journal.work
    for before in ((Q.CAMP,), (Q.FAVOR,), (Q.CAMP, Q.FAVOR), (Q.SIEGE,)):
        for k in before:
            w.finish(k)
        w.restart(Q.AMBUSH, True)
        assert w.restarting == {Q.FAVOR: E.CAME_WITH, Q.CAMP: E.CAME_WITH,
                                Q.AMBUSH: E.WITH_MORE}, before
        assert not w.finishing
        w.take_back(restart(Q.AMBUSH))
        assert not w._edits


# ── completed and saved, and the game hasn't loaded it ─────────────────


def test_a_quest_that_still_gives_something(make):  # noqa: F811
    doc = make()
    doc.journal.set(finish(Q.SIEGE), True)
    done, _backup = S.save(doc)
    w = done.journal.work
    assert w.will_finish(Q.SIEGE) and w.will_finish(Q.FAVOR)
    assert w.why_restart(Q.FAVOR) == (
        "\u201cThe Traitor Falls\u201d gets something from this quest when "
        "you load the save. Load the save in the game first.")
    with pytest.raises(BadValue):
        w.restart(Q.FAVOR)
    # those after the first can't take it along either
    assert Q.FAVOR not in w.after(Q.AMBUSH)
    w.restart(Q.AMBUSH, True)
    assert not done.journal.problem()
    assert not Load(written(done), w.book).failed
    w.take_back(restart(Q.AMBUSH))
    assert "in Backups" in w.why_restart(Q.SIEGE)     # it never began
    # one that gives nothing to the others can
    w.finish(Q.CAMP)
    w.restart(Q.CAMP)
    assert not done.journal.problem()


@pytest.mark.parametrize("journal", [True, False], ids=["open", "shut"])
def test_what_it_takes_has_to_stay(make, journal):  # noqa: F811
    """Also when the Journal wasn't opened since."""
    doc = make()
    doc.journal.set(finish(Q.CAMP), True)
    S.save(doc)
    doc = S.open_save(doc.slot, doc._catalog)
    if journal:
        assert not doc.open_journal().problem()
    card = next(x.id for x in doc.bag if x.key == Y.BREAD)
    doc.set(card, S.COUNT, 2)
    was = body(doc).to_bytes()
    with pytest.raises(S.SaveProblem, match=(
            "\u201cA New Camp\u201d takes Bread when you load the save in the "
            "game, and your changes leave too few")):
        S.save(doc)
    assert body(doc).to_bytes() == was
    # more of it is no harm, nor is anything else
    doc.set(card, S.COUNT, 4)
    doc.set(S.MONEY, S.MONEY, 5)
    done, _backup = S.save(doc)
    assert not Load(body(doc), done.journal.work.book).failed


def test_a_save_that_lacked_it_before(make):  # noqa: F811
    """Other changes aren't stopped by what they didn't do."""
    doc = make(missions=Q.rows(_522={**Q.RUNS, "_state": 5}))
    w = doc.journal.work
    assert w.will_finish(Q.CAMP) and w.plan().short
    doc.set(S.MONEY, S.MONEY, 5)
    assert not doc.journal.problem()
    S.save(doc)


def test_the_room_its_rewards_need(make):  # noqa: F811
    # the bread it takes is there, and the axe it gives has the last slot
    doc = make(counter_items=[
        Y.item(Y.BREAD, 200, 9, 14),
        *(Y.item(Y.AXE, 200 + i, 1, i) for i in range(15, 49))])
    doc.journal.set(finish(Q.CAMP), True)
    done, _backup = S.save(doc)
    assert not done.journal.problem()
    assert "rewards of quests" in done.no_room()
    # one that wants more is told whose the room is
    w = done.journal.work
    assert w.why_finish(Q.VOYAGE).startswith(
        "Quests you completed before need 1 of the 1 free slots in your bag. "
        "Load this save in the game first")
    got = w.preview_all(False, True)
    assert got.no_room and got.slots == 0 and got.later
    # a change that gets around that is stopped when it is saved
    done.journal, journal = None, done.journal
    done.add(Y.AXE, 1)
    done.journal = journal
    with pytest.raises(S.SaveProblem, match="need more free slots"):
        S.save(done)


def test_who_was_met_stays_so(make):  # noqa: F811
    """What CDUMM writes tells the player nothing new, and takes nothing
    away."""
    doc = make()
    q = doc.journal.quests

    def how(q) -> dict[int, tuple]:
        return {k: (q.is_met(k), q.state(x), q.steps(x))
                for k, x in q.book.quests.items()}
    was = how(q)
    w = doc.journal.work
    w.finish_all(w.preview_all(True, True))
    done, _backup = S.save(doc)
    q = done.journal.quests
    assert how(q) == was
    assert {k for k in q.book.quests if q.work.will_finish(k)} == {
        Q.CAMP, Q.SIEGE, Q.FAVOR, Q.FISH, Q.VOYAGE}
    assert {k for k in q.book.quests if q.work.will_finish(k)
            and not q.work.ends(k)} == {Q.FISH}
    # and one that starts again keeps its name
    done.journal.set(restart(Q.AMBUSH), True)
    done, _backup = S.save(done)
    q = done.journal.quests
    assert q.is_met(Q.AMBUSH) and q.steps(q.book.quests[Q.AMBUSH]) == (0, 1)


def test_one_whose_steps_are_all_that_ends(make):  # noqa: F811
    doc = make(counter_items=[Y.item(Q.FLY, 300, 1, 30)])
    w = doc.journal.work
    w.finish(Q.FISH)
    assert w.keeps_open(Q.FISH) and not w.ends(Q.FISH)
    assert not w.keeps_open(Q.CAMP)
    done, _backup = S.save(doc)
    assert done.journal.why_not(finish(Q.FISH)) == (
        "Its steps finish when you load the save in the game.")
    # when the game did its part
    doc = make(quests={Q.FISH: 2}, missions=Q.rows(
        _560=Q.RUNS, **{f"_{k}": Q.ENDED for k in (561, 5611, 562, 5621)}))
    assert doc.journal.why_not(finish(Q.FISH)) == (
        "All its steps are done already. The game keeps this quest open.")


def test_rewards_that_are_lost_are_all_counted(make):  # noqa: F811
    w = make().journal.work
    w.everything = True
    p = Z.Finish(lost={
        Q.CAMP: [Z.Lost(Z.WORLD, task=522), Z.Lost(Z.WORLD, task=523),
                 Z.Lost(Z.ITEM, Y.PAPER, task=523)],
        Q.SIEGE: [Z.Lost(Z.WORLD, task=531),
                  Z.Lost(Z.ANOTHER_STEP, task=531),
                  Z.Lost(Z.ITEM, Y.PAPER, task=531)]})
    both = [Q.CAMP, Q.SIEGE]
    assert w.lost_texts(p, both) == ([
        "2 changes in the world (A New Camp)", "2 Prison Key",
        "a change in the world (The Traitor Falls)",
        "an extra step (The Traitor Falls)"], 0)
    assert w.lost_texts(p, [Q.CAMP]) == (
        ["2 changes in the world", "Prison Key"], 0)
    # of a quest the player is in, only the steps he has come to
    w.everything = False
    assert w.lost_texts(p, both) == (["a change in the world (A New Camp)"], 5)


def test_what_is_added_for_a_step_not_come_to(make):  # noqa: F811
    doc = make(missions=Q.rows(_522=None, _5221=None, _5222=None))
    w = doc.journal.work
    w.finish(Q.CAMP)
    assert w.added_texts(w.plan(), [Q.CAMP]) == ("", True)
    assert [c.text for c in doc.changes()] == [
        "A New Camp: completed, with what it needs added"]
    w.everything = True
    assert "3 Bread added" in doc.changes()[0].text


# ── with the rest of the Journal ───────────────────────────────────────


def test_what_the_game_shows_on_screen(make):  # noqa: F811
    doc = make()
    j = doc.journal
    j.set(f"{N.TRACK}{Q.SCOUT}", True)
    j.set(finish(Q.CAMP), True)
    assert [c.card for c in doc.changes()] == [finish(Q.CAMP)]
    assert j.why_not(f"{N.TRACK}{Q.SCOUT}") == "You complete this quest."
    j.set(finish(Q.CAMP), False)
    j.set(f"{N.TRACK}{Q.WHEAT}", True)
    j.set(restart(Q.CAMP), True)
    assert j.quests.chosen() == Q.WHEAT             # of another quest
    assert j.why_not(f"{N.TRACK}{Q.SCOUT}") == "You reset this quest."


def test_knowledge_a_quest_waits_for(make):  # noqa: F811
    doc = make()
    j = doc.journal
    j.book.wanted[Q.CLUE] = (5231, 5311)
    del j._rows[5311]
    clue, colour = f"{N.KNOW}{Q.CLUE}", f"{N.KNOW}{Q.COLOUR}"
    assert "quest needs" in j.why_not(clue) and not j.why_not(colour)
    j.work.finish(Q.SIEGE, True)
    assert not j.why_not(clue)
    assert j.why_not(colour) == "This comes with the quest you complete."
    j.set(finish(Q.SIEGE), False)
    assert "quest needs" in j.why_not(clue)
    # a step that was finished counts as open again
    j.book.wanted[Q.CLUE] = (5111,)
    assert not j.why_not(clue)
    j.set(restart(Q.AMBUSH), True)
    assert "quest needs" in j.why_not(clue)


def test_an_extra_goal_of_a_finished_quest_is_over(make):  # noqa: F811
    w = make().journal.work
    assert w.planned(5111, 4) == 5 and w.planned(5111, None) is None
    assert w.planned(5411, 4) == 4 and w.planned(12345, 2) == 2
    w.finish(Q.FISH)
    assert [w.planned(k, None) for k in (5621, 5623, 561, 5611)] == [
        5, 5, None, None]


def test_with_a_sealed_challenge(make):  # noqa: F811
    """Both change the same list, and one takes rows out of it."""
    doc = make()
    was = body(doc)
    j = doc.journal
    j.set(f"{N.READY}{Q.ONE}", True)
    j.set(restart(Q.AMBUSH), True)
    j.set(finish(Q.SIEGE), True)
    done, _backup = S.save(doc)
    assert done.journal.was(j.tile(Q.ONE)) == N.WAITING
    assert done.journal.work.will_restart(Q.AMBUSH)
    held = things(body(doc))[0] - things(was)[0]
    assert held == Counter({Y.SPOON: 2, Q.SEAL + Q.ONE: 1})


def test_undo_discard_and_bring_back(make):  # noqa: F811
    doc = make()
    was = body(doc).to_bytes()
    doc.journal.work.finish(Q.SIEGE, True)
    doc.journal.set(restart(Q.AMBUSH), True)
    doc.add(Y.AXE, 2)
    texts, after = [c.text for c in doc.changes()], written(doc).to_bytes()
    kept = doc.discard()
    assert not doc.changes() and written(doc).to_bytes() == was
    doc.bring_back(kept)
    assert [c.text for c in doc.changes()] == texts
    assert written(doc).to_bytes() == after


# ── what can't be read ─────────────────────────────────────────────────


@pytest.mark.parametrize("field, size", [
    ("_delayedFromQuestKey", 0), ("_delayTime", 4), ("_isBlock", 0),
    ("_questGaugeStateList", 0), ("_blockadingFactionKey", 8)])
def test_a_save_that_keeps_it_otherwise(make, field, size):  # noqa: F811
    def other(fs):
        return [(*f[:3], size) if f[0] == field else f
                for f in fs if size or f[0] != field]
    types = [(n, other(fs)) for n, fs in Q.TYPES]
    gone = {f for n, fs in Q.TYPES for f, *_x in fs} - {
        f for n, fs in types for f, *_x in fs}
    places = {k: {f: v for f, v in x.items() if f not in gone}
              for k, x in Q.HELD.items()}
    if "_questGaugeStateList" in gone:
        pytest.skip("the made-up save always has that list")
    j = make(types=types, places=places).journal
    assert j.why_not(finish(Q.CAMP)) == j.why_not(restart(Q.AMBUSH)) \
        == j.work.preview_all(True, True).why == E.NOT_READ
    # the rest of the page works
    assert not j.quests.note and not j.why_not(f"{N.TRACK}{Q.SCOUT}")


def test_without_the_work_of_the_quests(make):  # noqa: F811
    doc = make()
    book = doc.journal.book
    j = N.JournalEdits(doc._body, replace(
        book, quests_dlc=replace(book.quests_dlc, works=None)), {},
        P.OPEN_DLC)
    assert j.work.shut == E.NOT_READ and not j.changes()
    assert j.why_not(finish(Q.CAMP)) == E.NOT_READ
    assert not j.quests.note and j.planned(5111, 4) == 4


def test_no_way_to_tell_the_bag(make):  # noqa: F811
    doc = make()
    j = N.JournalEdits(doc._body, doc.journal.book, {}, P.OPEN_DLC)
    assert "read your bag" in j.why_not(finish(Q.CAMP))
    assert "read your bag" in j.work.preview_all(True, True).why


# ── the plan itself ────────────────────────────────────────────────────


def test_the_order_of_the_quests():
    book = Q.quests(True)
    order = Z.order(book)
    assert set(order) == book.quests.keys()
    # the favor gives what the traitor takes
    assert order.index(Q.FAVOR) < order.index(Q.SIEGE)
    assert all(order.index(k.before) < order.index(k.after)
               for k in book.links)


def test_the_rows_of_a_save_can_be_in_any_order():
    """What a step gives isn't there yet for one whose row comes first."""
    book = Q.quests()
    chosen = {Q.SIEGE, Q.FAVOR}
    late = Z.Rows({}, {531: 2, 541: 2})
    p = Z.plan(book, late, Z.Bag(room=9, quest_room=9), chosen)
    # nothing can give the first what it takes in time
    assert p.bad and set(p.quests) == {Q.FAVOR}
    # and nobody asked for the other then
    p = Z.plan(book, late, Z.Bag(room=9, quest_room=9), {Q.SIEGE})
    assert p.bad and not p.quests and not p.needs
    p = Z.plan(book, Z.Rows({}, {541: 2, 531: 2}),
               Z.Bag(room=9, quest_room=9), chosen)
    assert not p.bad and p.added == {Y.SPOON: 2}


# ── real saves ─────────────────────────────────────────────────────────


def _paid_once(w: E.QuestEdits, was: F.Body, now: F.Body,
               p: Z.Finish) -> None:
    """The game does everything that was still to do, once, and what it
    doesn't give is named."""
    game = Load(now, w.book)
    assert not game.failed and (not game.paid
                                or max(game.paid.values()) == 1)
    state = {x.int("_key"): x.int("_state")
             for x in was.block("QuestSaveData").list(MISSIONS)}
    works, things_ = w.book.works, w.book.works.things
    for q in p.quests:
        left = {s for s, _item in p.left.get(q, ())}
        lost = Counter()
        for s in works.quests[q].steps:
            if s.key in left:
                assert state.get(s.key) == game.state.get(s.key)
                continue
            for t in (s, *s.goals):
                if state.get(t.key) == 5:
                    assert not any(k == t.key for k, _i in game.paid)
                    continue
                skipped = s.optional and s.key not in p.steps
                for i, r in enumerate(t.results):
                    if game.paid[t.key, i] or r.kind == K.TAKES \
                            and (t.optional or skipped):
                        continue
                    if r.kind == K.GIVES and not r.pays:
                        continue
                    assert t.optional or skipped or t is s, (q, t.key, i)
                    lost.update(k for k, _n in r.items
                                if not things_[k].gift)
                    if t.key in p.steps:
                        assert set(r.knows) <= game.knows
        said = Counter(x.item for x in p.lost.get(q, ())
                       if x.what == Z.ITEM)
        assert lost == said, q
        if not left and all(s.named or s.goals
                            for s in works.quests[q].steps):
            assert game.quests[q] == 5
    # exactly what is needed was added
    want = things(was)[0] + Counter(p.added)
    want.subtract(p.taken)
    for q in p.quests:
        for t in works.quests[q].tasks():
            for i, r in enumerate(t.results):
                if game.paid[t.key, i]:
                    want.update(dict(r.items))
    game.count.update(moved_out(was, now))
    assert {k: n for k, n in game.count.items() if n} == {
        k: n for k, n in want.items() if n}


def moved_out(was: F.Body, now: F.Body) -> Counter:
    """What went to the Private Storage."""
    def stored(b: F.Body) -> Counter:
        n: Counter = Counter()
        for bag in b.block("InventorySaveData").list("_inventorylist"):
            if bag.int("_inventoryKey") == R.STORAGE:
                for x in bag.list("_itemList"):
                    n[x.int("_itemKey")] += x.int("_stackCount", 1)
        return n
    assert not stored(was) - stored(now)
    return stored(now) - stored(was)


def _untouched(w: E.QuestEdits, was: F.Body, now: F.Body) -> None:
    """No row of anything but the shown quests changed."""
    works = w.book.works
    a, b = rows(was), rows(now)
    mine = works.quest_of
    assert [k for k in a if k not in mine] == [k for k in b if k not in mine]
    assert all(a[k] == b[k] for k in a if k not in mine)
    x, y = quest_rows(was), quest_rows(now)
    assert all(x.get(k) == y[k] for k in y if k not in works.quests)
    # goals and marks are the game's
    for w_ in works.quests.values():
        for s in w_.steps:
            for g in s.goals:
                if not g.optional and g.key in b:
                    assert a[g.key] == b[g.key]
    assert all(v.get("_usedTagList") == a.get(k, {}).get("_usedTagList")
               for k, v in b.items())


@pytest.mark.parametrize("dlc", [P.OPEN_DLC, P.SHUT_DLC], ids=["dlc", "base"])
def test_all_on_a_real_save(slot, cat, gate, dlc):  # noqa: F811
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    j, was = doc.open_journal(), body(doc)
    w = j.work
    assert not w.shut and len(w.book.quests) > 250
    p = w.preview_all(True, True)
    # with that much more room all of them fit, bar what goes on the way
    bag = doc._bag_for_quests()
    assert bool(p.later) <= bool(p.no_room)
    if p.no_room and not p.no_numbers:
        roomy = replace(bag, room=p.plan.slots + p.later,
                        quest_room=999, numbers=999)
        late = [k for k in p.out if k not in p.plan.bad]
        assert Z.plan(w.book, w._rows, roomy, {*p.quests, *late}, w._may
                      ).fits(roomy)
    assert p.quests and (p.dlc == 0) == dlc.open
    w.finish_all(p)
    assert not j.problem()
    assert w.plan().added == p.plan.added
    done, backup = S.save(doc)
    now = body(doc)
    _paid_once(w, was, now, p.plan)
    _untouched(w, was, now)
    assert all(done.journal.work.why_finish(k) for k in p.quests)
    S.restore(slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


@pytest.mark.parametrize("more", [False, True], ids=["alone", "with"])
def test_each_quest_of_a_real_save(slot, cat, gate, more):  # noqa: F811
    """Planned for every one with more room than it needs, and written for
    some of them."""
    gate["dlc"] = P.OPEN_DLC
    doc = S.open_save(slot, cat)
    j, was = doc.open_journal(), body(doc)
    w = j.work
    keys = [k for k in w.book.quests if not w._why_never(k)]
    bag = doc._bag_for_quests()
    roomy = replace(bag, room=999, quest_room=999, numbers=999)
    for k in keys:
        chosen = {k, *(w.before(k) if more else ())}
        p = Z.plan(w.book, w._rows, roomy, chosen, w._may)
        assert k in p.quests or k in p.bad
        assert not p.bad or bag.count.get(p.bad[k].item, 0) < 99
        assert not {x.key for q in p.quests
                    for s in w.book.works.quests[q].steps
                    for x in s.goals if not x.optional} & p.steps.keys()
    can = [k for k in keys if not w.preview_finish(k, more).why]
    assert can
    for k in random.Random(5).sample(can, min(4, len(can))):
        w.finish(k, more)
        now = written(doc)
        _paid_once(w, was, now, w.plan())
        _untouched(w, was, now)
        w.take_back(finish(k))
        assert not doc._edits


def test_resetting_on_a_real_save(slot, cat, gate):  # noqa: F811
    gate["dlc"] = P.SHUT_DLC
    doc = S.open_save(slot, cat)
    j, was = doc.open_journal(), body(doc)
    w = j.work
    can = [k for k in w.book.quests if not w.why_restart(k)]
    assert can
    for k in random.Random(3).sample(can, min(4, len(can))):
        w.restart(k)
    done, backup = S.save(doc)
    now = body(doc)
    _untouched(w, was, now)
    of = {t.key for k in w.restarting
          for t in w.book.works.quests[k].tasks()}
    assert rows(was).keys() - rows(now).keys() == of & rows(was).keys()
    assert not of & rows(now).keys()
    assert all(done.journal.work.will_restart(k) for k in w.restarting)
    S.restore(slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_no_reset_leaves_a_quest_stuck(slot, cat):  # noqa: F811
    """With room in the bag, each that starts anew can be completed."""
    doc = S.open_save(slot, cat)
    w = doc.open_journal().work
    roomy = replace(doc._bag_for_quests(), room=999, quest_room=999,
                    numbers=999)
    for k in [k for k in w.book.quests if not w.why_restart(k)]:
        w.restart(k)
        rows_ = w._rows_now()
        p = Z.plan(w.book, rows_, roomy, {k},
                   lambda q, r=rows_: r.quests.get(q) != 5)
        assert k in p.quests, (k, p.bad)
        w.take_back(restart(k))
        assert not doc._edits


def test_before_the_game_loads_a_real_save(slot, cat):  # noqa: F811
    """Completed and saved: the same quests are met, and nothing takes away
    what they still need."""
    doc = S.open_save(slot, cat)
    q = doc.open_journal().quests
    was = {k: (q.is_met(k), q.steps(x)) for k, x in q.book.quests.items()}
    assert not q.work._waiting              # the game leaves none like this
    q.work.finish_all(q.work.preview_all(True, True))
    got = set(q.work.finishing)
    done, backup = S.save(doc)
    q = done.journal.quests
    w = q.work
    assert {k: (q.is_met(k), q.steps(x)) for k, x in q.book.quests.items()
            } == was
    assert w._waiting == got
    assert not done.journal.problem() and not w.plan().short
    rng, room = random.Random(2), done._bag_for_quests().room
    assert w.plan().slots <= room
    can = [k for k in sorted(got) if not w.why_restart(k)]
    for k in rng.sample(can, min(6, len(can))):
        w.restart(k)
        # what it takes again stays in the bag, which may have no room for it
        if why := done.journal.problem():
            assert why.endswith("Take back the quest you start again, or "
                                "load the save in the game first.")
        else:
            assert not Load(written(done), w.book).failed
        w.take_back(restart(k))
        assert not done.journal.problem()
    # the ones that are refused for it would take something away
    for k in sorted(k for k in got if "gets something" in w.why_restart(k)):
        done._edits[restart(k), E.ON] = E.PICKED
        assert Load(written(done), w.book).failed, k
        done._edits.clear()
    S.restore(slot, backup)


@pytest.mark.parametrize("seed", range(3))
def test_with_every_other_part_of_a_real_save(slot, cat, seed):  # noqa: F811
    """Items, knowledge, people, the map and the skills in some order with
    them, and all taken back in another."""
    doc = S.open_save(slot, cat)
    read_all(doc)
    w, was = doc.journal.work, body(doc).to_bytes()
    can = [k for k in w.book.quests if not w.why_restart(k)]
    rng = random.Random(seed)
    again = rng.sample(can, min(3, len(can)))

    def more_items(doc: S.OpenSave) -> None:
        offers = I.offers(cat).items
        for k in rng.sample(sorted(offers), 30):
            if len(doc._added) < 3:
                try:
                    doc.add(k)
                except S.SaveProblem:
                    continue

    def quests(_doc: S.OpenSave) -> None:
        w.finish_all(w.preview_all(seed != 1, True))

    def resets(_doc: S.OpenSave) -> None:
        for k in again:
            w.restart(k)
            # what it takes again stays in the bag, and that is said
            if why := doc.journal.problem():
                assert why.startswith("There is no room for the quests")
                assert "Take back" in why
                w.take_back(restart(k))
                assert not doc.journal.problem()
    order = [*OTHERS.values(), more_items, quests, resets]
    rng.shuffle(order)
    for do in order:
        do(doc)
    assert not doc.journal.problem()
    planned, first = doc.journal.plan(), F.parse(was)
    done, backup = S.save(doc)              # compares every difference
    read_all(done)
    now = body(doc)
    _untouched(w, first, now)
    assert not Load(now, w.book).failed
    assert set(planned.quests) == set(w.finishing)
    S.restore(slot, backup)
    left = [c.id for c in doc.changes()]
    rng.shuffle(left)
    while left:
        doc.undo(left.pop())
        there = {c.id for c in doc.changes()}
        left = [c for c in left if c in there]
    assert not doc._edits and not doc._added
    assert written(doc).to_bytes() == was
