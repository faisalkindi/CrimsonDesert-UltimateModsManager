"""The Journal of a save: on made-up ones, and on real saves with the game's
own tables (skipped without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see
``test_save_editor_real``)."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import quest_edits as QE
from cdumm.engine import quest_finish as QF
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as W
from cdumm.engine import skill_tree as T
from cdumm.engine.knowledge_rule import early
from cdumm.engine.mod_maker_data import BadValue
from tests import journal_synthetic as Q
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    """The DLC gate says what the test wants."""
    state = {"dlc": P.OPEN_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def make(counter: int = 5000, **how) -> S.OpenSave:
        at = Y.write_slot(tmp_path / "save" / "1" / "slot0",
                          save=Q.save_body(**how),
                          lobby=Y.lobby_body(counter=counter))
        doc = S.open_save(S.Slot("Slot 0", at), Q.Catalog())
        assert doc.journal is None
        assert doc.open_journal() is doc.journal is not None
        return doc
    return make


def opened(key: int) -> str:
    return f"{N.OPEN}{key}"


def ready(key: int) -> str:
    return f"{N.READY}{key}"


def end(key: int) -> str:
    return f"{N.END}{key}"


def know(key: int) -> str:
    return f"{N.KNOW}{key}"


def body(doc: S.OpenSave) -> F.Body:
    return F.parse(F.decode((doc.slot.folder / S.SAVE).read_bytes()))


def shown(x: F.Obj) -> dict:
    """The fields of a row that are there."""
    return {f.name: v if f.kind == 3 else int.from_bytes(v, "little")
            for f, v in zip(x.type.fields, x.values)
            if v is not None and f.name not in ("_key", "_itemKey")}


def rows(b: F.Body) -> dict[int, dict]:
    return {x.int("_key"): shown(x)
            for x in b.block("QuestSaveData").list("_missionStateList")}


def quest_items(b: F.Body) -> list[tuple[int, int, int]]:
    """(item, slot, number) of the quest items."""
    bag = next(x for x in b.block("InventorySaveData").list("_inventorylist")
               if x.int("_inventoryKey") == 5)
    return [(x.int("_itemKey"), x.int("_slotNo"), x.int("_itemNo"))
            for x in bag.list("_itemList")]


def changed_rows(old: F.Body, new: F.Body) -> dict[int, dict]:
    was, now = rows(old), rows(new)
    assert list(now)[:len(was)] == list(was)        # in the order they were
    return {k: v for k, v in now.items() if was.get(k) != v}


#: how the game writes a finished and a started row, at the newest time
ENDED = {"_state": 5, "_completedTime": 900,
         "_usedTagList": Q.tags(Q.START, Q.DONE), "_newAlarm": 0}
STARTED = {"_state": 2, "_uiState": 1, "_branchedTime": 900,
           "_usedTagList": Q.tags(Q.START), "_newAlarm": 0}


# ── reading ────────────────────────────────────────────────────────────


def tile(doc: S.OpenSave, key: int) -> J.Tile:
    return doc.journal._tiles[key]


def test_how_a_tile_is(make):
    s = Q.step
    doc = make(missions=Q.rows(
        _102=Q.ENDED, _10300=Q.ENDED, _10301=Q.RUNS,
        _10400=Q.ENDED, _10401=Q.ENDED, _10402=Q.RUNS,
        _106=None, _107={"_state": 1}, _12100={"_uiState": 0}),
        held=((Q.SEAL + Q.HAVE, 0),))
    assert {k: doc.journal.was(tile(doc, k)) for k in (
        Q.ONE, Q.TWO, Q.SEVEN, Q.HAVE, Q.ODD, Q.SOON, Q.FIRST, Q.PLACE)} == {
        Q.ONE: N.LOCKED, Q.TWO: N.DONE, Q.SEVEN: N.RUNNING,
        Q.HAVE: N.WAITING, Q.ODD: N.ABSENT, Q.SOON: N.ABSENT,
        Q.FIRST: N.RUNNING, Q.PLACE: N.LOCKED}
    t = tile(doc, Q.SEVEN)
    assert [doc.journal.step_state(t, x) for x in t.steps[:3]] == [
        N.DONE, N.RUNNING, N.LOCKED]
    assert s(Q.SEVEN, 1) == t.steps[1].key
    # what is finished is so whatever its steps say
    t = tile(doc, Q.TWO)
    assert {doc.journal.step_state(t, x) for x in t.steps} == {N.DONE}
    assert [doc.journal.percent(c) for c in doc.journal.categories] == [
        0, 100 // 6, 0]


def test_without_the_dlc_its_challenges_arent_there(make, gate):
    gate["dlc"] = P.SHUT_DLC
    doc = make()
    assert [c.title for c in doc.journal.categories] == ["Exploration",
                                                         "Mastery"]
    assert doc.journal.learned_of(Q.CREATURES) == (0, 2)
    assert doc.journal.why_not(know(Q.WHALE)) == "Not here."
    gate["dlc"] = P.OPEN_DLC
    doc = make()
    assert len(doc.journal.categories) == 3
    assert doc.journal.learned_of(Q.CREATURES) == (0, 3)
    doc.journal.set(know(Q.WHALE), True)
    assert doc.journal.uses_dlc()
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(S.SaveProblem, match="Journal use the DLC"):
        S.save(doc)


def test_a_count_is_never_past_the_goal(make):
    doc = make(missions=Q.rows(_10101={**Q.RUNS, "_completeCount": 2},
                               _10201={**Q.RUNS, "_completeCount": 50}))
    of = {s.key: s for k in (Q.ONE, Q.TWO) for s in tile(doc, k).steps}
    assert [doc.journal.count(of[k]) for k in (10100, 10101, 10201)] == [
        0, 2, 3]


# ── opening and making ready ───────────────────────────────────────────


def test_opening_a_challenge(make):
    doc = make(held=((777, 0), (778, 2)))
    was = body(doc)
    j = doc.journal
    j.set(opened(Q.ONE), True)
    assert j.tile_state(tile(doc, Q.ONE)) == N.RUNNING
    assert [j.step_state(tile(doc, Q.ONE), s)
            for s in tile(doc, Q.ONE).steps] == [N.DONE, N.RUNNING, N.LOCKED]
    assert [c.text for c in doc.changes()] == ["Sword, Trial 101: opened"]
    done, _backup = S.save(doc)
    now = body(doc)
    assert changed_rows(was, now) == {
        10100: {**ENDED, "_uiState": 1}, 10101: STARTED}
    # in the first free slot, and with a number the game has gone past
    assert quest_items(now) == [
        (777, 0, 4000), (Q.SEAL + Q.ONE, 1, 5000), (778, 2, 4002)]
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now)} == {"QuestSaveData", "InventorySaveData"}
    assert done.journal.was(tile(done, Q.ONE)) == N.RUNNING
    assert done.journal.why_not(opened(Q.ONE)) == "This is open already."
    assert not done.changes()


@pytest.mark.parametrize("key, feats", [(Q.TWO, 2), (Q.SEVEN, 7)])
def test_feats_that_start_together(make, key, feats):
    doc = make()
    was = body(doc)
    doc.journal.set(opened(key), True)
    S.save(doc)
    got = changed_rows(was, body(doc))
    assert got.pop(Q.step(key, 0))["_state"] == 5
    assert got == {Q.step(key, i): STARTED for i in range(1, feats + 1)}


def test_a_feat_that_was_begun_keeps_its_count(make):
    doc = make(missions=Q.rows(_10101={"_completeCount": 2, "_newAlarm": 1}))
    doc.journal.set(opened(Q.ONE), True)
    S.save(doc)
    assert rows(body(doc))[10101] == {**STARTED, "_completeCount": 2}


@pytest.mark.parametrize("last", [
    None, {"_state": 1}, {"_state": 1, "_delayedTime": 5,
                          "_delayedFromMissionKey": 77}])
def test_making_ready_to_finish(make, last):
    doc = make(missions=Q.rows(
        _10201={**Q.ENDED, "_completeCount": 1},
        _10202={"_completeCount": 1, "_newAlarm": 1}, _10203=last))
    was = body(doc)
    j = doc.journal
    j.set(ready(Q.TWO), True)
    assert j.tile_state(tile(doc, Q.TWO)) == N.WAITING
    assert [j.step_state(tile(doc, Q.TWO), s) for s in tile(
        doc, Q.TWO).steps] == [N.DONE] * 3 + [N.RUNNING]
    assert "ready to finish" in doc.changes()[0].text
    done, _backup = S.save(doc)
    now = body(doc)
    # the feat that was finished stays as the game wrote it
    assert changed_rows(was, now) == {
        10200: {**ENDED, "_uiState": 1},
        10202: {**ENDED, "_uiState": 1, "_branchedTime": 900,
                "_completeCount": 1},
        10203: STARTED}
    assert rows(now)[Q.TWO] == rows(was)[Q.TWO]
    assert [k for k, _s, _n in quest_items(now)] == [Q.SEAL + Q.TWO]
    assert done.journal.was(tile(done, Q.TWO)) == N.WAITING
    assert "Use its sealed artifact" in done.journal.why_not(ready(Q.TWO))
    # nothing says that a reward was paid
    assert not any(Q.tags(Q.PAID) in v.get("_usedTagList", b"")
                   for v in rows(now).values())


def test_an_open_challenge_is_made_ready(make):
    doc = make(missions=Q.rows(_10100=Q.ENDED, _10101={
        **Q.RUNS, "_completeCount": 1}), held=((Q.SEAL + Q.ONE, 0),))
    was = body(doc)
    doc.journal.set(ready(Q.ONE), True)
    S.save(doc)
    now = body(doc)
    assert changed_rows(was, now).keys() == {10101, 10102}
    assert quest_items(now) == quest_items(was)     # it is held already


def test_ready_takes_the_place_of_open(make):
    doc = make()
    j = doc.journal
    j.set(opened(Q.ONE), True)
    j.set(ready(Q.ONE), True)
    assert [c.card for c in doc.changes()] == [ready(Q.ONE)]
    j.set(opened(Q.ONE), True)
    assert [c.card for c in doc.changes()] == [opened(Q.ONE)]
    assert j.new_items() == 1
    j.set(opened(Q.ONE), False)
    assert not doc.changes() and j.new_items() == 0


@pytest.mark.parametrize("key, how, why_open, why_ready", [
    (Q.PLACE, {}, "no sealed artifact", "no sealed artifact"),
    (Q.FIRST, {}, "changes a place", "changes a place"),
    (Q.HAVE, {}, "counts what you have done", ""),
    (Q.ODD, {}, "can't tell how", "can't tell how"),
    (Q.SOON, {}, "available yet", "available yet"),
    (Q.ONE, {"_101": None}, "available yet", "available yet"),
    (Q.ONE, {"_10100": None}, "available yet", "available yet"),
    (Q.ONE, {"_101": Q.ENDED}, "Finished.", "Finished."),
    (Q.ONE, {"_10101": {"_completeCount": 3}}, "done what this one", ""),
    (Q.ONE, {"_10101": Q.ENDED}, "done what this one", ""),
    (Q.TWO, {"_10202": {"_completeCount": 9}}, "done what this one", ""),
    (999, {}, "no such", "no such")])
def test_what_isnt_opened(make, key, how, why_open, why_ready):
    j = make(missions=Q.rows(**how)).journal
    for card, why in ((opened(key), why_open), (ready(key), why_ready)):
        assert why in j.why_not(card) and bool(why) == bool(j.why_not(card))
        if why:
            with pytest.raises(BadValue, match=why):
                j.set(card, True)
    j.set(ready(Q.SEVEN), True)


def test_no_room_for_an_artifact(make):
    doc = make(held=[(777, i) for i in range(299)])
    doc.journal.set(opened(Q.ONE), True)
    assert "no room" in doc.journal.why_not(opened(Q.TWO))
    # but it can still be changed to the other one
    doc.journal.set(ready(Q.ONE), True)
    S.save(doc)
    assert quest_items(body(doc))[-1][:2] == (Q.SEAL + Q.ONE, 299)
    # one that is held needs none
    j = make(held=[(Q.SEAL + Q.TWO, i) for i in range(300)]).journal
    assert j.why_not(opened(Q.ONE)) and not j.why_not(opened(Q.TWO))


# ── completing ─────────────────────────────────────────────────────────


def test_completing_a_challenge(make):
    """Its feats are done and its artifact isn't there: the game ends the
    last step on the next load."""
    doc = make(held=((777, 0),))
    was, j = body(doc), doc.journal
    j.set(end(Q.TWO), True)
    t = tile(doc, Q.TWO)
    assert j.tile_state(t) == N.COMING and j.new_items() == 0
    assert [j.step_state(t, s) for s in t.steps] == [N.DONE] * 3 + [
        N.RUNNING]
    assert [c.text for c in doc.changes()] == ["Sword, Trial 102: completed"]
    done, _backup = S.save(doc)
    now = body(doc)
    began = {**ENDED, "_uiState": 1, "_branchedTime": 900}
    assert changed_rows(was, now) == {
        10200: {**ENDED, "_uiState": 1}, 10201: began, 10202: began,
        10203: STARTED}
    assert quest_items(now) == quest_items(was)
    # the game has yet to do its part, and the player can still do it himself
    j = done.journal
    assert j.was(tile(done, Q.TWO)) == N.COMING and done._quests_wait()
    assert "when you load the save" in j.why_not(end(Q.TWO))
    assert "when you load the save" in j.why_not(opened(Q.TWO))
    was = body(done)
    j.set(ready(Q.TWO), True)
    again, _backup = S.save(done)
    assert again.journal.was(tile(again, Q.TWO)) == N.WAITING
    assert not changed_rows(was, body(done))
    assert [k for k, _s, _n in quest_items(body(done))] == [
        777, Q.SEAL + Q.TWO]


@pytest.mark.parametrize("over", [False, True])
def test_completing_one_whose_artifact_is_held(make, over):
    """It is taken out, as when the player used it."""
    doc = make(missions=Q.rows(_10100=Q.ENDED, _10101=Q.ENDED if over
                               else Q.RUNS, _10102=Q.RUNS if over else {}),
               held=((777, 0), (Q.SEAL + Q.ONE, 1), (778, 2)))
    j, was = doc.journal, doc._body.to_bytes()
    assert j.was(tile(doc, Q.ONE)) == (N.WAITING if over else N.RUNNING)
    j.set(end(Q.ONE), True)
    j.set(opened(Q.TWO), True)              # and one comes in its place
    done, _backup = S.save(doc)
    assert done.journal.was(tile(done, Q.ONE)) == N.COMING
    assert [k for k, _s, _n in quest_items(body(doc))] == [
        777, 778, Q.SEAL + Q.TWO]
    assert done._quests_wait()
    for c in doc.changes():
        doc.undo(c.id)
    assert S._edited_body(doc, doc._edits, [])[0] == was


def test_what_isnt_completed(make):
    j = make(held=((Q.SEAL + Q.ONE, 0), (Q.SEAL + Q.ONE, 1))).journal
    assert "take its sealed artifact" in j.why_not(end(Q.ONE))
    assert "can't tell how" in j.why_not(end(Q.ODD))
    assert "available yet" in j.why_not(end(Q.SOON))
    j._tiles[Q.TWO] = replace(j._tiles[Q.TWO], gifts=None)
    assert "can't tell what this one pays" in j.why_not(end(Q.TWO))
    assert not j.why_not(ready(Q.TWO)) and not j.why_not(end(Q.SEVEN))


@pytest.fixture
def games(monkeypatch):
    """The Journal has challenges that can be completed without an
    artifact."""
    book = Q.book
    monkeypatch.setattr(Q, "book", lambda: Q.plain(book()))


@pytest.mark.parametrize("key", [Q.WIN, Q.STARS, Q.PRIZE])
def test_completing_one_that_isnt_sealed(games, make, key):
    """Only the challenge itself is finished, as a step of a quest is. Its
    steps, their rewards and the marks are left to the game."""
    doc = make()
    was, j = body(doc), doc.journal
    t = tile(doc, key)
    assert j.was(t) == j.tile_state(t) == N.RUNNING and not j.short_why(t)
    assert "no sealed artifact" in j.why_not(ready(key))
    j.set(end(key), True)
    assert j.tile_state(t) == N.COMING and j.new_items() == 0
    assert j.pay_slots() == (key == Q.PRIZE)
    assert [j.step_state(t, s) for s in t.steps] == [
        N.DONE, N.DONE, N.LOCKED]
    assert [c.text for c in doc.changes()] == [f"Games, Game {key}: completed"]
    done, backup = S.save(doc)
    now = body(doc)
    assert changed_rows(was, now) == {
        key: {"_state": 5, "_completedTime": 900, "_newAlarm": 0}}
    assert quest_items(now) == quest_items(was)
    # the game has yet to do its part, and it can't be done twice
    j = done.journal
    assert j.was(tile(done, key)) == N.COMING and done._quests_wait()
    assert "when you load the save" in j.why_not(end(key))
    assert j.finished(tile(done, k) for k in (key,)) == (0, 1)
    assert j.pay_slots() == (key == Q.PRIZE)
    S.restore(doc.slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_one_that_the_game_has_finished(games, make):
    """All of its steps are over then, but for those that needn't be."""
    steps = {f"_{Q.step(Q.WIN, i)}": Q.ENDED for i in (0, 1)}
    j = make(missions=Q.rows(_131=Q.ENDED, **steps)).journal
    assert j.was(j.tile(Q.WIN)) == N.DONE
    assert j.why_not(end(Q.WIN)) == "Finished."


@pytest.mark.parametrize("how, why", [
    ({"missions": {"_131": None}}, "available yet"),
    ({"missions": {"_131": {"_state": 1}}}, "available yet"),
    ({"quests": {Q.GAMES: 1}}, "available yet")])
def test_not_before_the_game_has_begun_it(games, make, how, why):
    if "missions" in how:
        how = {"missions": Q.rows(**how["missions"])}
    j = make(**how).journal
    assert why in j.why_not(end(Q.WIN))
    assert j.short_why(j.tile(Q.WIN)) == "Not available yet"


def test_why_the_others_are_left_to_the_player(make):
    j = make().journal
    for kind, short, many in (
            (J.PLACE, "changes the world", "change places"),
            (J.ANIMAL, "meet an animal", "would miss them"),
            (J.OWN, "reward would be lost", "wouldn't give you the rewards"),
            (J.UNSURE, "Do it in the game", "can't tell what else")):
        t = j._tiles[Q.PLACE] = replace(j._tiles[Q.PLACE], play=kind)
        why = j.why_not(end(Q.PLACE))
        assert why.endswith("Do it in the game.") or "Do it" in why
        assert short in j.short_why(t) and many in j.why_played([t, t])
    assert not j.why_played([j.tile(Q.ONE)])


def test_without_the_quests_only_sealed_ones(games, make):
    """Nobody can tell then what the game would start."""
    j = make().journal
    j.work = None
    assert "couldn't read the quests" in j.why_not(end(Q.WIN))
    assert j.short_why(j.tile(Q.WIN)) == "Can't be completed"
    assert not j.why_not(end(Q.ONE))


def test_those_that_arent_sealed_only_when_asked(games, make):
    doc = make()
    j = doc.journal
    got = j.look_ahead()
    assert (got.ended, got.more, got.plain, got.play) == (5, 4, 0, 2)
    got = j.look_ahead(more=True)
    assert (got.ended, got.more, got.plain, got.slots) == (9, 0, 4, 6)
    # they can't be made ready, only completed
    got = j.look_ahead(end=False, more=True)
    assert (got.ended, got.plain, got.ready) == (4, 4, 5)
    assert j.look_ahead(Q.GAMES, more=True) == N.Sealed(
        ended=4, slots=1, plain=4, space=QF.Space(1, 36))
    fill(doc, 1)                            # room for one reward
    j.set(end(Q.ONE), True)
    got = j.finish_sealed(Q.GAMES, more=True)
    assert (got.ended, got.full, got.lacks) == (3, 1, 1)
    assert "no room in your bag" in j.why_not(end(Q.PRIZE))
    assert "ready" not in j.why_not(end(Q.PRIZE))
    assert j.short_why(j.tile(Q.PRIZE)) == "No room in your bag"
    j.set(end(Q.ONE), False)
    done, _backup = S.save(doc)
    assert [done.journal.was(tile(done, k)) for k in (
        Q.WIN, Q.RACE, Q.STARS, Q.PRIZE)] == [N.COMING] * 3 + [N.RUNNING]


def fill(doc: S.OpenSave, but: int) -> None:
    """Fill the bag, but for so many slots."""
    for _i in range(doc.journal._bag(False).room - but):
        doc.add(Y.AXE)


def test_rewards_need_room_in_the_bag(make):
    doc = make()
    j = doc.journal
    fill(doc, 2)
    j.set(end(Q.ONE), True)
    j.set(end(Q.TWO), True)
    assert j.pay_slots() == 2
    assert "Make 1 slot free in the game first" in j.why_not(end(Q.SEVEN))
    assert "rewards of quests or challenges" in doc.no_room()
    j.set(end(Q.TWO), False)
    doc.add(Y.AXE)
    j.set(ready(Q.TWO), True)               # this needs none
    assert "are for the rewards" in doc.no_room()
    done, _backup = S.save(doc)
    # what the game has yet to pay keeps its room
    assert "are for the rewards" in done.no_room()
    done.discard()


def test_a_bag_that_was_filled_after_it(make):
    doc = make()
    j = doc.journal
    fill(doc, 1)
    j.set(end(Q.ONE), True)
    kept = doc.discard()
    fill(doc, 0)
    j.set(ready(Q.ONE), True)
    doc._edits.clear()
    doc._edits.update(kept[0])
    with pytest.raises(S.SaveProblem, match="They need 1 more slot in"):
        S.save(doc)


def test_the_room_for_what_was_completed_before(make):
    """Also when the Journal isn't open."""
    doc = make()
    doc.journal.set(end(Q.ONE), True)
    S.save(doc)
    doc = S.open_save(doc.slot, Q.Catalog())
    assert doc.journal is None and doc._quests_wait()
    while not doc.no_room():
        doc.add(Y.AXE)
    with pytest.raises(S.SaveProblem, match="Take out 1 thing you added"):
        S.save(doc)
    doc.undo(doc.changes()[-1].id)
    S.save(doc)


def test_cressets_only_when_asked(games, make):
    doc = make()
    was, j = body(doc), doc.journal
    got = j.look_ahead(more=True)
    assert (got.ended, got.unlit, got.cressets, got.play) == (9, 1, 0, 2)
    got = j.look_ahead(cressets=True)
    assert (got.ended, got.unlit, got.cressets, got.plain, got.more) == (
        6, 0, 1, 0, 4)
    assert j.finish_sealed(Q.PLACES, cressets=True) == N.Sealed(
        ended=1, slots=1, cressets=1, space=QF.Space(1, 36))
    assert N.completed(doc._edits) == {Q.PLACE}
    done, backup = S.save(doc)
    # the game does the step and pays it, and nothing of it is written
    assert changed_rows(was, body(doc)) == {
        Q.PLACE: {"_state": 5, "_completedTime": 900, "_newAlarm": 0}}
    assert quest_items(body(doc)) == quest_items(was)
    assert done.journal.was(tile(done, Q.PLACE)) == N.COMING
    S.restore(doc.slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_cressets_never_take_the_room_of_another(games, make):
    doc = make()
    fill(doc, 6)
    got = doc.journal.look_ahead(more=True, cressets=True)
    assert (got.ended, got.cressets, got.full) == (9, 0, 1)
    fill(doc, 0)
    assert "no room in your bag" in doc.journal.why_not(end(Q.PLACE))


def test_a_cressets_reward_needs_room_with_the_quest_items(make):
    """It says so, and what else goes there counts too."""
    j = make(held=[(777, i) for i in range(300)]).journal
    assert "with your quest items" in j.why_not(end(Q.PLACE))
    got = j.finish_sealed(Q.PLACES, cressets=True)
    assert got.ended == 0 and [n for n, why in got.other
                               if "with your quest items" in why] == [1]
    doc = make(held=[(777, i) for i in range(299)])
    j = doc.journal
    j.set(end(Q.PLACE), True)
    assert "no room" in j.why_not(ready(Q.ONE))
    j.set(end(Q.PLACE), False)
    j.set(ready(Q.ONE), True)
    assert "with your quest items" in j.why_not(end(Q.PLACE))
    j.set(ready(Q.ONE), False)
    j.set(end(Q.PLACE), True)
    done, _backup = S.save(doc)             # it keeps its room until it's paid
    assert "no room" in done.journal.why_not(ready(Q.ONE))
    assert not done.journal.why_not(end(Q.ONE))


def test_a_cresset_before_the_game_has_begun_it(make):
    j = make(quests={Q.PLACES: 1}).journal
    assert "available yet" in j.why_not(end(Q.PLACE))
    assert j.look_ahead(cressets=True).cressets == 0


def test_all_at_once(make):
    doc = make(missions=Q.rows(_103=Q.ENDED))
    j, was = doc.journal, doc._body.to_bytes()
    j.set(opened(Q.ONE), True)
    ahead = j.look_ahead()
    assert [c.card for c in doc.changes()] == [opened(Q.ONE)]
    got = j.finish_sealed()
    assert got == ahead == N.Sealed(
        ended=4, slots=4, done=1, early=1, play=2, unlit=1,
        space=QF.Space(4, 36), other=(
            (1, ("CDUMM can't tell how the game opens this one, so it leaves "
                 "it alone.")),))
    [line] = doc.changes()
    assert (line.card, line.text) == (f"{N.SEALED}0",
                                      "Challenges: 4 completed")
    assert j.has_sealed() and not j.has_sealed(Q.SWORD) and j.uses_dlc()
    # there is nothing more to do, and one after it is a line of its own
    assert j.finish_sealed() == got
    j.set(ready(Q.TWO), True)
    assert {c.text for c in doc.changes()} == {
        "Challenges: 3 completed", "Sword, Trial 102: ready to finish"}
    assert j.look_ahead(end=False).there == 1
    done, _backup = S.save(doc)
    assert {done.journal.was(tile(done, k)) for k in (
        Q.ONE, Q.HAVE, Q.DLC)} == {N.COMING}
    assert done.journal.was(tile(done, Q.TWO)) == N.WAITING
    assert done.journal.look_ahead().ended == 1     # the one that is ready
    # undone, what was chosen before is there again
    doc.undo(f"{N.SEALED}0|{N.ON}")
    assert {c.card for c in doc.changes()} == {opened(Q.ONE), ready(Q.TWO)}
    kept = doc.discard()
    assert S._edited_body(doc, doc._edits, [])[0] == was
    doc.bring_back(kept)
    assert len(doc.changes()) == 2


def test_all_of_one_card_only_made_ready(make):
    doc = make()
    j = doc.journal
    got = j.finish_sealed(Q.SWORD, end=False)
    assert (got.ready, got.ended, got.play, got.dlc) == (4, 0, 0, 0)
    assert doc.changes()[0].text == "Challenges, Sword: 4 ready to finish"
    assert j.finish_sealed().ended == 5     # all goes in its place
    assert [c.text for c in doc.changes()] == ["Challenges: 5 completed"]
    j.set(end(Q.ONE), False)                # one of them taken out
    assert doc.changes()[0].text == "Challenges: 4 completed"


def test_all_as_far_as_there_is_room(make, gate):
    doc = make()
    j = doc.journal
    fill(doc, 3)
    got = j.finish_sealed()
    assert (got.ended, got.full, got.lacks, got.slots) == (3, 2, 2, 3)
    S.save(doc)
    # and as far as there is room for the artifacts
    j = make(held=[(777, i) for i in range(298)]).journal
    got = j.finish_sealed(end=False)
    assert got.ready == 2 and [n for n, why in got.other
                               if "no room" in why] == [3]
    gate["dlc"] = P.SHUT_DLC
    j = make().journal
    got = j.finish_sealed()
    assert (got.ended, got.dlc) == (4, 1) and not j.uses_dlc()


def test_a_quest_and_a_challenge_that_pay_the_same(make):
    """Both go on one stack, which has room for either but not for both."""
    def start(room: int) -> S.OpenSave:
        doc = make(counter_items=[Y.item(Y.BREAD, 200, 94, 14)],
                   missions=Q.rows(_511=Q.RUNS, _5111=Q.RUNS), quests={
                       P.QUEST: 2, Q.SWORD: 2, Q.SEA: 2, Q.ABYSS: 2,
                       Q.PLACES: 2, Q.LATER: 1, Q.AMBUSH: 2})
        j = doc.journal
        bread = j.work.book.works.things[Y.BREAD]
        j._tiles[Q.ONE] = replace(j._tiles[Q.ONE], gifts=((bread, 5),))
        fill(doc, room)
        return doc
    quest = f"{QE.FINISH}{Q.AMBUSH}"            # two more
    doc = start(0)
    j = doc.journal
    j.set(end(Q.ONE), True)
    assert not j.pay_slots() and "needs 1 free slot" in j.why_not(quest)
    j.set(end(Q.ONE), False)
    j.set(quest, True)
    assert "Make 1 slot free" in j.why_not(end(Q.ONE))
    got = j.finish_sealed(Q.SWORD)
    assert (got.ended, got.full) == (0, 4) and got.lacks == 4
    # the bag may have changed since they were chosen
    j._edits[end(Q.ONE), N.ON] = 1
    with pytest.raises(S.SaveProblem, match="needs 1 free slot"):
        S.save(doc)
    doc = start(1)
    j = doc.journal
    j.set(end(Q.ONE), True)
    j.set(quest, True)
    assert "are for the rewards" in doc.no_room()
    assert "Make 1 slot free" in j.why_not(end(Q.TWO))
    S.save(doc)


def test_what_comes_isnt_there_for_a_quest_to_take(make):
    """The game may pay the challenge after the quest took its bread."""
    doc = make()
    j = doc.journal
    bread = j.work.book.works.things[Y.BREAD]
    j._tiles[Q.ONE] = replace(j._tiles[Q.ONE], gifts=((bread, 5),))
    j.set(end(Q.ONE), True)
    j.set(f"{QE.FINISH}{Q.CAMP}", True)
    assert j.plan().added == {Y.BREAD: 3}


def test_ready_ones_without_room_stay_ready(make):
    doc = make()
    j = doc.journal
    j.finish_sealed(end=False)
    fill(doc, 2)
    ahead = j.look_ahead()
    assert (ahead.ended, ahead.full, ahead.kept, ahead.lacks) == (2, 0, 3, 3)
    assert j.finish_sealed() == ahead
    assert "Challenges: 2 completed, 3 ready to finish" in {
        c.text for c in doc.changes()}
    S.save(doc)


def test_a_bag_with_more_slots_than_the_games(make):
    doc = make(counter_items=[Y.item(Y.AXE, 300, 1, 900)])
    j = doc.journal
    fill(doc, 0)
    got = j.look_ahead()
    assert got.full == 5 and got.first == j._bag(False).first == 50
    assert "counts the first 50 slots" in j.why_not(end(Q.ONE))
    assert "counts the first 50 slots" not in make().journal.why_not(
        end(Q.SOON))


def test_the_dlcs_challenges_only_with_it(make, gate):
    doc = make()
    doc.journal.set(end(Q.DLC), True)
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(S.SaveProblem, match="Journal use the DLC"):
        S.save(doc)


def numbers(b: F.Body) -> Counter:
    return Counter(x.int("_itemNo")
                   for x in b.block("InventorySaveData").walk()
                   if x.type.name == "ItemSaveData")


def test_items_for_the_bag_and_the_journal_get_other_numbers(make):
    doc = make()
    old = numbers(body(doc))
    doc.add(Y.BREAD, 3)
    doc.journal.set(opened(Q.ONE), True)
    doc.add(Y.AXE)
    doc.journal.set(ready(Q.TWO), True)
    was = doc.discard()
    doc.bring_back(was)
    S.save(doc)
    b = body(doc)
    new = numbers(b) - old
    assert sorted(new.values()) == [1] * 4 and len(quest_items(b)) == 2


def test_no_more_numbers_than_there_are(make):
    """The bag's things have most of the numbers up to 21."""
    taken = [Y.item(Y.BRICK, n, 1, 20 + n) for n in range(1, 17)]
    doc = make(counter=20, counter_items=taken)     # 17 and 20 are left
    doc.journal.set(opened(Q.ONE), True)
    doc.add(Y.AXE)
    assert "too few item numbers" in doc.journal.why_not(opened(Q.TWO))
    with pytest.raises(S.SaveProblem, match="none left over"):
        doc.add(Y.AXE)
    S.save(doc)


def test_numbers_for_artifacts_and_quests(make):
    """Quests get what the artifacts leave, and the other way round."""
    taken = [Y.item(Y.BRICK, n, 1, 20 + n) for n in range(1, 17)]
    doc = make(counter=20, counter_items=taken)     # two are left
    j, quest = doc.journal, f"{QE.FINISH}{Q.CAMP}"      # it needs bread
    got = j.finish_sealed(end=False)
    assert got.ready == 2
    assert [(n, "its sealed artifact" in why) for n, why in got.other
            if "numbers" in why] == [(3, True)]
    assert "too few left over" in j.why_not(quest)
    all_ = j.work.preview_all(True, True)
    assert Q.CAMP not in all_.quests and all_.no_numbers
    assert "too few item numbers" in all_.out[Q.CAMP]
    # what gets around that is stopped with the reason
    j._edits[quest, N.ON] = 1
    with pytest.raises(S.SaveProblem, match="need 3 numbers, and this save "
                                            "has 2 left. Take back some"):
        S.save(doc)
    j.finish_sealed(end=False)
    doc.undo(f"{N.SEALED}0|{N.ON}")
    assert not j.why_not(quest)
    j.finish_sealed(end=False)
    assert not j.problem()
    S.save(doc)


# ── knowledge ──────────────────────────────────────────────────────────


def known(b: F.Body) -> dict[int, tuple]:
    return {x.int("_key"): (x.int("_level"), x.int("_learnedFieldTime"),
                            x.int("_isNewMark"))
            for x in b.block("KnowledgeSaveData").list("_list")}


def test_adding_knowledge(make):
    doc = make()
    was = known(body(doc))
    doc.journal.set(know(Q.CAT), True)
    assert doc.journal.learned_of(Q.CREATURES) == (1, 3)
    assert [c.text for c in doc.changes()] == ["Knowledge: Lynx unlocked"]
    done, _backup = S.save(doc)
    now = known(body(doc))
    assert now == {**was, Q.CAT: (1, 200, 1)} and list(now)[-1] == Q.CAT
    assert "already" in done.journal.why_not(know(Q.CAT))


def test_partners_come_and_go_together(make):
    doc = make()
    j = doc.journal
    j.set(know(Q.RECIPE), True)
    assert j.learned(doc._edits) == {Q.RECIPE, Q.DISH}
    doc.undo(f"{know(Q.RECIPE)}|{N.ON}")
    assert not doc.changes()
    j.set(know(Q.DISH), True)
    j.set(know(Q.RECIPE), True)
    j.set(know(Q.RECIPE), False)        # the dish was there on its own
    assert j.learned(doc._edits) == {Q.DISH}
    j.set(know(Q.RECIPE), True)
    j.set(know(Q.DISH), False)
    assert not doc.changes()


def test_a_whole_group(make):
    doc = make()
    j = doc.journal
    keys = j.can_add(Q.CREATURES)
    assert keys == [Q.WHALE, Q.CAT, Q.DOG]
    assert j.group_note(keys) == (
        "Some challenges count these, so one may finish sooner. "
        "Icons may appear on your map.")
    assert j.group_note([Q.RECIPE]) == (
        "Books and recipes for what you know no longer drop or get sold.")
    assert j.group_note([Q.DISH, Q.COLOUR]) == ""
    assert j.add_all(Q.CREATURES) == 3 and j.add_all(Q.CREATURES) == 0
    j.set(know(Q.SHOP), True)
    j.set(know(Q.SHOP), False)
    j.book.entries[Q.SHOP] = replace(j.book.entries[Q.SHOP], kind=J.ASKED)
    assert j.add_all(Q.MANUALS) == 3
    assert j.can_add(Q.MANUALS) == [] and j.learned_of(Q.MANUALS) == (3, 4)
    assert j.left(Q.MANUALS) == [
        (1, "that you should get by playing", False)]
    j.set(opened(Q.ONE), True)
    assert len(doc.changes()) == 7
    # many of one group are one line, and go together
    more = [entry(9900 + i, Q.PETS) for i in range(4)]
    j._edits.update({(know(e.key), N.ON): 1 for e in more})
    j.book.entries |= {e.key: e for e in more}
    j._top |= {e.key: Q.CREATURES for e in more}
    assert doc.changes()[0].text == (
        "Knowledge, Creatures: 7 unlocked")
    doc.undo(doc.changes()[0].id)
    assert j.learned(doc._edits) == {Q.RECIPE, Q.DISH, Q.COLOUR}


def test_everything_at_once(make):
    doc = make()
    was = (doc.slot.folder / S.SAVE).read_bytes()
    before = known(body(doc))
    j = doc.journal
    keys = j.can_add()
    # all but the one a quest waits for
    assert keys == [Q.WHALE, Q.CAT, Q.DOG, Q.RECIPE, Q.DISH, Q.COLOUR,
                    Q.SHOP, Q.HERO]
    assert j.left() == [(1, "that a quest or challenge waits for", False)]
    j.set(know(Q.CAT), True)            # one that was picked before
    assert j.add_all() == 7 and not j.can_add()
    assert [(c.card, c.text) for c in doc.changes()] == [
        (know(Q.CAT), "Knowledge: Lynx unlocked"),
        (N.ALL, "Knowledge: 7 unlocked at once")]
    assert set(j.new_in()) == set(keys)
    assert set(j.new_in(Q.PETS)) == {Q.CAT, Q.DOG}
    # one line takes back what came with it, and nothing else
    doc.undo(f"{N.ALL}|{N.ON}")
    assert j.learned(doc._edits) == {Q.CAT}
    j.add_all()
    j.take_back(Q.MANUALS)
    assert j.learned(doc._edits) == {Q.WHALE, Q.CAT, Q.DOG, Q.HERO}
    gone = doc.discard()
    assert not doc.changes()
    doc.bring_back(gone)
    j.take_back()
    assert not doc._edits
    assert (doc.slot.folder / S.SAVE).read_bytes() == was
    j.add_all()
    S.save(doc)
    assert known(body(doc)) == before | {k: (1, 200, 1) for k in keys}


def test_everything_together_with_the_map(make):
    """What the map adds stays the map's, whichever came first."""
    doc = make()
    doc.open_map()
    j = doc.journal
    j.book.entries[P.TOWN] = J.Entry(
        P.TOWN, "Town", group=Q.PETS, kind=J.AREA, level=2)
    j.book.groups[Q.PETS] = replace(
        j.book.groups[Q.PETS], entries=(Q.CAT, P.TOWN))
    j.add_all()
    assert j.level(P.TOWN) == j.new_level(P.TOWN) == 2
    doc.map.set(W.AREAS, True)
    assert j.is_elsewhere(P.TOWN) and "Map part" in j.why_not(know(P.TOWN))
    n = len(j.learned(doc._edits))
    assert P.TOWN not in j.learned(doc._edits)
    assert f"Knowledge: {n} unlocked at once" in [
        c.text for c in doc.changes()]
    doc.undo(f"{N.ALL}|{N.ON}")         # also what the map hides
    doc.map.set(W.AREAS, False)
    assert not doc._edits
    j.add_all()
    S.save(doc)
    assert known(body(doc))[P.TOWN][0] == 2


def test_what_every_game_starts_with(make):
    doc = make()
    j = doc.journal
    b = doc.journal.book
    b.entries[Q.CAT] = replace(b.entries[Q.CAT], kind=J.DEFAULT,
                               default=True)
    b.entries[Q.WHALE] = replace(b.entries[Q.WHALE], kind=J.DEFAULT,
                                 default=True)      # the DLC's
    j = N.JournalEdits(doc._body, b, {}, P.SHUT_DLC)
    assert j.is_known(Q.CAT) and j.level(Q.CAT) == 1 and not j.is_new(Q.CAT)
    assert not j.is_known(Q.WHALE) and not j.in_game(Q.WHALE)
    assert "Every game starts" in j.why_not(know(Q.CAT))
    assert Q.CAT not in j.can_add()


# ── what may be added early ────────────────────────────────────────────


def asks(kind: str, *, wanted=(), counts=(), dlc: bool = False,
         why: str = "", **states):
    """The rule for one entry; ``states`` is ``s1=2``, None for a save
    whose quests can't be read."""
    of = J.JournalBook(entries={7: J.Entry(7, "It", kind=kind, dlc=dlc)},
                       sorted=True, wanted={7: tuple(wanted)},
                       counts={7: tuple(counts)})
    step = None if states.pop("unread", False) else {
        int(k[1:]): v for k, v in states.items()}.get
    return early(of, 7, step, why)


@pytest.mark.parametrize("kind", [
    J.READ, J.RECIPE, J.DYE, J.SHOP, J.HOUSE, J.AREA, J.PARTNER, J.STORY])
def test_what_may_be_added(kind):
    got = asks(kind)
    assert not got.why and not got.alone
    assert bool(got.warn) == (kind == J.STORY)
    # what a step waits to see learned stays out until that is finished,
    # what one counts only while it runs
    assert not asks(kind, wanted=[1, 2], s1=5, s2=5).why
    assert "stuck" in asks(kind, wanted=[1, 2], s1=5, s2=2).why
    for state in (None, 0, 4):
        assert "haven't got to" in asks(kind, wanted=[1, 2], s1=5,
                                        s2=state).why
    assert not asks(kind, counts=[1, 2], s2=5).why
    assert "counts this" in asks(kind, counts=[1, 2], s2=2).why
    # nor is it added when nobody can tell
    assert asks(kind, wanted=[1], unread=True).why
    assert asks(kind, counts=[1], unread=True).why
    assert not asks(kind, unread=True).why
    assert asks(kind, dlc=True, why="Not yours.").why == "Not yours."


@pytest.mark.parametrize("kind", [
    J.SKILL, J.NEXUS, J.DEFAULT, J.HIDDEN, J.ASKED])
def test_what_is_never_added(kind):
    got = asks(kind)
    assert got.why and got.many


@pytest.mark.parametrize("kind", [J.PAPER, J.REMATCH])
def test_what_is_only_added_by_itself(make, kind):
    assert asks(kind).alone and asks(kind).warn and not asks(kind).why
    doc = make()
    j = doc.journal
    j.book.entries[Q.CAT] = replace(j.book.entries[Q.CAT], kind=kind)
    assert Q.CAT not in j.can_add()
    assert (1, asks(kind).many, True) in j.left()
    assert asks(kind).warn in j.note(Q.CAT)
    j.set(know(Q.CAT), True)
    assert j.is_new(Q.CAT) and (1, asks(kind).many, True) not in j.left()


def test_what_a_quest_needs():
    """Only once every step that asks for it is behind the player."""
    assert asks(J.QUEST).why
    assert asks(J.QUEST, wanted=[1]).why == \
        "A quest needs you to find this in the game."
    assert "stuck" in asks(J.QUEST, wanted=[1, 2], s1=5, s2=2).why
    assert asks(J.QUEST, wanted=[1, 2], s1=5).why
    assert asks(J.QUEST, wanted=[1], unread=True).why
    assert not asks(J.QUEST, wanted=[1, 2], s1=5, s2=5).why


def test_the_rule_without_an_answer():
    assert "no such" in early(J.JournalBook(), 7, None).why
    of = J.JournalBook(entries={7: J.Entry(7, "It", kind=J.READ)})
    assert "can't tell" in early(of, 7, None).why


def entry(key: int, group: int, *partners: int) -> J.Entry:
    return J.Entry(key, f"Entry {key}", group=group, partners=partners,
                   kind=J.PARTNER if partners else J.READ)


#: four manuals that teach something of another first-page group
MANUALS, LESSONS = range(9910, 9914), range(9920, 9924)


@pytest.fixture
def taught(monkeypatch):
    """A book with those in it."""
    of = Q.book()
    of.entries |= {e.key: e for m, p in zip(MANUALS, LESSONS) for e in (
        entry(m, Q.MANUALS, p), entry(p, Q.PETS))}
    for group, keys in ((Q.MANUALS, MANUALS), (Q.PETS, LESSONS)):
        g = of.groups[group]
        of.groups[group] = replace(g, entries=(*g.entries, *keys))
    monkeypatch.setattr(Q, "book", lambda: of)


@pytest.mark.parametrize("group", [Q.CREATURES, Q.MANUALS])
def test_undoing_a_line_leaves_nobody_without_a_partner(make, taught, group):
    doc = make()
    j = doc.journal
    for m in MANUALS:
        j.set(know(m), True)
    j.set(know(Q.CAT), True)
    j.set(know(Q.COLOUR), True)
    line, other = [f"{N.MANY}{g}" for g in (
        group, Q.CREATURES + Q.MANUALS - group)]
    assert {line, other} <= {c.card for c in doc.changes()}
    doc.undo(f"{line}|{N.ON}")
    assert j.learned(doc._edits) == {
        Q.COLOUR if group == Q.CREATURES else Q.CAT}


def test_a_lesson_of_its_own_stays(make, taught):
    doc = make()
    j = doc.journal
    j.set(know(LESSONS[0]), True)
    for m in MANUALS:
        j.set(know(m), True)
    doc.undo(f"{N.MANY}{Q.MANUALS}|{N.ON}")
    assert j.learned(doc._edits) == {LESSONS[0]}
    # a whole group is asked for, also what one of it brought first
    doc.discard()
    j.set(know(MANUALS[0]), True)
    doc.bring_back(doc.discard())
    j.set(know(MANUALS[0]), False)
    assert not doc.changes()
    j.add_all(Q.MANUALS)
    j.set(know(Q.RECIPE), False)
    assert Q.DISH in j.learned(doc._edits)
    assert LESSONS[0] in j.learned(doc._edits)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_that_teach_the_same(make, taught, order):
    doc = make()
    j = doc.journal
    second = replace(j.book.entries[MANUALS[1]], partners=(LESSONS[0],))
    j.book.entries[second.key] = second
    j._teachers[LESSONS[0]].append(second.key)
    for i in (0, 1):
        j.set(know(MANUALS[i]), True)
    a, b = order
    j.set(know(MANUALS[a]), False)
    assert j.learned(doc._edits) == {MANUALS[b], LESSONS[0]}
    j.set(know(MANUALS[b]), False)
    assert not doc.changes()


def test_a_new_one_without_its_partner_isnt_written(make):
    doc = make()
    doc._edits[know(Q.RECIPE), N.ON] = 1
    was = (doc.slot.folder / S.SAVE).read_bytes()
    with pytest.raises(S.SaveProblem, match="as asked"):
        S.save(doc)
    assert (doc.slot.folder / S.SAVE).read_bytes() == was


def test_what_a_running_challenge_counts_is_left(make):
    # the game may only count what is learned while it runs
    doc = make(missions=Q.rows(_10400=Q.ENDED, _10401=Q.RUNS))
    j = doc.journal
    assert "could get stuck" in j.why_not(know(Q.CAT))
    assert j.can_add(Q.CREATURES) == [Q.WHALE]
    # before it starts and after it is finished nothing can happen
    for how in ({}, {"_10400": Q.ENDED, "_10401": Q.ENDED}):
        j = make(missions=Q.rows(**how)).journal
        assert j.can_add(Q.CREATURES) == [Q.WHALE, Q.CAT, Q.DOG]


@pytest.mark.parametrize("card", ["", know(Q.CAT), ready(Q.ONE)])
def test_a_skill_taken_back_in_the_same_save(make, card):
    """Its row goes, and what it brought. That isn't the Journal's to
    find fault with."""
    doc = make()
    doc.skills.set_level(X.KICK, 0)
    if card:
        doc.journal.set(card, True)
    done, _backup = S.save(doc)
    assert X.KICK not in known(body(doc))
    assert done.skills.level(X.KICK) == 0
    assert not card or done.journal.why_not(card)


@pytest.mark.parametrize("key, why", [
    (Q.CLUE, "waits for you to find this"), (12, "no such")])
def test_knowledge_that_isnt_added(make, key, why):
    j = make().journal
    assert why in j.why_not(know(key))
    with pytest.raises(BadValue, match=why):
        j.set(know(key), True)
    assert j.can_add(Q.TALES) == [Q.HERO]


def test_a_teacher_whose_lesson_is_waited_for(make):
    doc = make()
    doc.journal.book.wanted[Q.DISH] = (Q.step(Q.PLACE, 0),)
    assert "waits for you" in doc.journal.why_not(know(Q.RECIPE))
    assert doc.journal.can_add(Q.MANUALS) == [Q.COLOUR, Q.SHOP]


def test_not_the_goal_of_a_challenge_that_is_still_locked(make):
    """It has counted some already, though it hasn't started."""
    doc = make()
    j, later = doc.journal, Q.step(Q.SOON, 1)
    j.book.wanted |= {Q.CAT: (later,), Q.DOG: (later,)}
    if later in j._rows:
        put(j._rows[later], "_state", 0)
    assert j._state(later) in (None, 0)
    for k in (Q.CAT, Q.DOG):
        assert "haven't got to" in j.why_not(know(k))
        with pytest.raises(BadValue):
            j.set(know(k), True)
    assert (2, "that a later challenge needs you to find", False) in j.left()
    j.add_all()
    assert not {Q.CAT, Q.DOG} & j.learned(doc._edits)


def test_not_the_goal_of_a_step_that_runs(make):
    doc = make()
    doc.journal.book.wanted[Q.CAT] = (Q.step(Q.PLACE, 0),)
    assert "waits for you" in doc.journal.why_not(know(Q.CAT))
    assert Q.CAT not in doc.journal.can_add(Q.CREATURES)


def test_nothing_is_added_when_its_use_isnt_known(make):
    doc = make()
    doc.journal.book.sorted = False
    assert "can't tell what is safe" in doc.journal.knowledge_note
    assert not doc.journal.can_add(Q.CREATURES)


def test_the_same_knowledge_from_two_parts(make):
    """A skill, the map and the Journal write one list, each thing once."""
    doc = make(known={k: v for k, v in X.KNOWN.items() if k != X.SPIN})
    doc.open_map()
    book = doc.journal.book
    for key in (X.SPIN, P.TOWN):
        book.entries[key] = J.Entry(key, f"Both {key}", kind=J.READ)
    doc.skills.set_level(X.SLASH, 3)            # brings SPIN
    doc.journal.set(know(X.SPIN), True)
    doc.journal.set(know(P.TOWN), True)
    doc.journal.set(know(Q.CAT), True)
    doc.map.set(W.AREAS, True)                  # TOWN, and more
    done, _backup = S.save(doc)
    rows = [x.int("_key") for x in body(doc).block(
        T.BLOCK).list("_list")]
    assert len(rows) == len(set(rows))
    assert {X.SPIN, P.TOWN, Q.CAT} <= set(rows)
    assert done.skills.level(X.SLASH) == 3


# ── catching up The Abyss ──────────────────────────────────────────────


def test_a_nexus_that_is_known_is_ticked(make):
    # P.KNOWN is known from the start
    doc = make()
    was = body(doc)
    j = doc.journal
    assert j.catch_up_steps() == {Q.step(Q.SECOND, 1)}
    j.set(N.CATCH_UP, True)
    assert [c.text for c in doc.changes()] == ["The Abyss: 1 step ticked"]
    assert [j.step_state(tile(doc, Q.SECOND), s) for s in tile(
        doc, Q.SECOND).steps] == [N.RUNNING, N.DONE, N.RUNNING]
    done, _backup = S.save(doc)
    assert changed_rows(was, body(doc)) == {Q.step(Q.SECOND, 1): {
        **ENDED, "_uiState": 1, "_branchedTime": 700}}
    assert "No challenge" in done.journal.why_not(N.CATCH_UP)


def test_nexuses_opened_in_the_same_save_count(make):
    doc = make()
    doc.open_map()
    doc.map.set(f"{W.ONE}{P.OPEN}", True)
    doc.map.set(f"{W.TRAVEL}sky", True)
    j = doc.journal
    assert len(j.catch_up_steps()) == 3
    j.set(N.CATCH_UP, True)
    doc.map.set(f"{W.TRAVEL}sky", False)
    assert "2 steps" in doc.changes()[-1].text
    done, _backup = S.save(doc)
    assert not done.journal.catch_up_steps()


def test_it_goes_with_the_nexuses_it_was_for(make):
    doc = make(known={X.SLASH: (1, 5)})
    doc.open_map()
    assert "No challenge" in doc.journal.why_not(N.CATCH_UP)
    doc.map.set(f"{W.ONE}{P.OPEN}", True)
    doc.journal.set(N.CATCH_UP, True)
    doc.map.set(f"{W.ONE}{P.OPEN}", False)
    assert not doc.changes()
    with pytest.raises(S.SaveProblem, match="no changes"):
        S.save(doc)


@pytest.mark.parametrize("how", [
    {f"_{Q.SECOND}": {"_state": 5}},                    # the tile is finished
    {f"_{Q.step(Q.SECOND, 1)}": {"_state": 1}},         # it doesn't run yet
    {f"_{Q.step(Q.SECOND, 2)}": None},                  # what follows is gone
    {f"_{Q.step(Q.SECOND, 0)}": {"_state": 5},          # it is the last one
     f"_{Q.step(Q.SECOND, 2)}": {"_state": 5}}])
def test_steps_that_are_left_alone(make, how):
    assert not make(missions=Q.rows(**how)).journal.catch_up_steps()


# ── all together ───────────────────────────────────────────────────────


def test_a_look_changes_nothing(make):
    doc = make()
    was = (doc.slot.folder / S.SAVE).read_bytes()
    with pytest.raises(S.SaveProblem, match="no changes"):
        S.save(doc)
    doc.set(S.MONEY, S.MONEY, 5)
    S.save(doc)
    a, b = F.parse(F.decode(was)), body(doc)
    assert {a.blocks[at[0]].type.name for at in F.differences(a, b)} == {
        "InventorySaveData"}


def change_all(doc: S.OpenSave) -> None:
    doc.open_map()
    doc.set(S.MONEY, S.MONEY, 5)
    doc.add(Y.BREAD, 2)
    doc.skills.set_level(X.THROW, 1)
    doc.map.set(f"{W.ONE}{P.OPEN}", True)
    for card in (opened(Q.ONE), ready(Q.TWO), know(Q.CAT), N.CATCH_UP):
        doc.journal.set(card, True)


def test_every_part_in_one_save_and_undo(make):
    doc = make()
    was = body(doc)
    change_all(doc)
    texts = [c.text for c in doc.changes()]
    assert len(texts) == 8
    kept = doc.discard()
    assert not doc.changes()
    doc.bring_back(kept)
    assert [c.text for c in doc.changes()] == texts
    done, _backup = S.save(doc)
    now = body(doc)
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now)} == {"InventorySaveData", "KnowledgeSaveData",
                       "QuestSaveData", W._FOUND}
    assert done.journal is not None and not done.changes()

    doc = make()
    change_all(doc)
    for c in doc.changes():
        doc.undo(c.id)
    assert not doc.changes()


@pytest.mark.parametrize("wrong", [
    lambda b: rows_of(b).pop(),
    lambda b: put(rows_of(b)[0], "_state", 5),
    lambda b: put(b.block("KnowledgeSaveData").list("_list")[0], "_level",
                  9),
    lambda b: put(b.block("InventorySaveData").list("_inventorylist")[0].list(
        "_itemList")[0], "_stackCount", 2)])
def test_anything_else_in_the_new_save_throws_it_away(
        make, monkeypatch, wrong):
    doc = make(held=((777, 0),))
    old = (doc.slot.folder / S.SAVE).read_bytes()
    doc.journal.set(opened(Q.ONE), True)
    write = N.JournalEdits.write

    def writes(self, b, *a, **k):
        got = write(self, b, *a, **k)
        wrong(b)
        return got
    monkeypatch.setattr(N.JournalEdits, "write", writes)
    with pytest.raises(S.SaveProblem, match="didn't come out as asked"):
        S.save(doc)
    assert (doc.slot.folder / S.SAVE).read_bytes() == old


def rows_of(b: F.Body) -> list[F.Obj]:
    return b.block("QuestSaveData").list("_missionStateList")


def put(x: F.Obj, name: str, value: int) -> None:
    x.values[x.type.index[name]] = x.bytes_for(name, value)


@pytest.mark.parametrize("field, card, still", [
    ("_usedTagList", opened(Q.ONE), know(Q.DISH)),
    ("_isNewMark", know(Q.CAT), None),
    ("_branchedTime", ready(Q.TWO), know(Q.DISH))])
def test_a_save_that_keeps_it_otherwise(make, field, card, still):
    """A field stored in another way shuts only what needs it."""
    types = [(n, [(f, t, 1, 4) if f == field and n in (
        "MissionStateData", "KnowledgeElementSaveData") else (f, t, k, s)
        for f, t, k, s in fields]) for n, fields in Q.TYPES]
    doc = make(types=types, missions={
        k: {f: v for f, v in r.items() if f != field}
        for k, r in Q.rows().items()})
    assert "doesn't know the way" in doc.journal.why_not(card)
    assert still is None or not doc.journal.why_not(still)
    # what a challenge may be counting isn't added when nobody can tell
    assert doc.journal.why_not(know(Q.CAT))


def test_two_rows_with_one_key(make):
    types = Q.TYPES
    doc = make(types=types, known={1: (1, 5)})
    b = body(doc)
    held = b.block("QuestSaveData").raw("_missionStateList")
    held.items.append(held.items[0])
    j = N.JournalEdits(b, doc.journal.book, {}, P.OPEN_DLC)
    assert j.quests_note and "way" in j.why_not(opened(Q.ONE))
    assert not j.catch_up_steps() and j.was(tile(doc, Q.ONE)) == N.ABSENT


# ── real saves ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("card", [N.OPEN, N.READY])
def test_all_of_it_on_a_real_save(slot, cat, gate, card):  # noqa: F811
    gate["dlc"] = P.SHUT_DLC
    doc = S.open_save(slot, cat)
    j = doc.open_journal()
    assert not j._shut and not doc.changes()
    tiles = [t for t in j._tiles.values() if not j.why_not(
        f"{card}{t.key}")]
    # one that has been played for long has fewer left
    early_on = not any(j.was(t) == N.DONE for t in j._tiles.values())
    assert len(tiles) >= (100 if early_on else 40)
    assert all(t.sealed for t in tiles)
    for t in tiles:
        # a save can have few numbers for items left
        if not j.why_not(f"{card}{t.key}"):
            j.set(f"{card}{t.key}", True)
    assert j.new_items() > 10
    for g in j.book.tops:
        j.add_all(g)
        assert not j.can_add(g)
    assert len(j.learned(doc._edits)) > (1000 if early_on else 0)
    assert not j.uses_dlc()
    was = body(doc)
    done, _backup = S.save(doc)
    now = body(doc)
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now)} == {"InventorySaveData", "KnowledgeSaveData",
                       "QuestSaveData"}
    # what a step that runs counts is left for the player to find
    new = known(now).keys() - known(was).keys()
    assert not [k for k in new for s in j.book.counts.get(k, ())
                if j._state(s) == 2]
    assert all(j.book.entries[k].partners == () or set(
        j.book.entries[k].partners) <= known(now).keys() for k in new)
    a, b = rows(was), rows(now)
    assert list(b)[:len(a)] == list(a)
    # no challenge itself is touched, and no reward is marked as paid
    for t in j._tiles.values():
        assert a.get(t.key) == b.get(t.key)
    paid = Q.tags(Q.PAID)
    assert [k for k, v in b.items() if paid in v.get("_usedTagList", b"")] \
        == [k for k, v in a.items() if paid in v.get("_usedTagList", b"")]
    assert not done.changes()


@pytest.mark.parametrize("dlc", [P.OPEN_DLC, P.SHUT_DLC], ids=["dlc", "base"])
@pytest.mark.parametrize("ends", [True, False], ids=["end", "ready"])
def test_all_challenges_on_a_real_save(
        slot, cat, gate, dlc, ends):  # noqa: F811
    """Only those change that are sealed or can be done without. Their rewards have room, and the row of none
    says that it is over or paid: that is the game's part."""
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    j = doc.open_journal()
    was, had = body(doc), {k: j.was(t) for k, t in j._tiles.items()}
    asked = {"end": ends, "more": ends, "cressets": ends}
    before = j.look_ahead(**asked)
    room = doc.journal._bag(False).room
    got = j.finish_sealed(**asked)
    assert got == before and (got.dlc == 0) == (dlc is P.OPEN_DLC)
    sealed = [t for t in j._tiles.values() if t.sealed or t.plain]
    assert got.ended + got.ready + got.full + got.there + got.early \
        + got.more + got.unlit + sum(
        n for n, _why in got.other) + sum(
        had[t.key] == N.DONE for t in sealed) == len(sealed)
    assert got.slots <= room + got.space.moves
    if not got.ended and not got.ready:
        assert not doc.changes()
        return
    assert [c.follows for c in doc.changes()] == [
        False] + [True] * bool(got.space.moves)
    assert j.pay_slots() >= got.slots
    done, backup = S.save(doc)
    now, again = body(doc), done.open_journal()
    changed = {k: again.was(t) for k, t in again._tiles.items()
               if again.was(t) != had[k]}
    assert Counter(changed.values()) == Counter(
        {N.COMING: got.ended, N.WAITING: got.ready}) - Counter()
    assert all(again._tiles[k].sealed or ends and again._tiles[k].plain
               for k in changed)
    a, b = rows(was), rows(now)
    old_quests, new_quests = ({
        x.int("_questKey"): shown(x)
        for x in y.block("QuestSaveData").list("_questStateList")}
        for y in (was, now))
    assert old_quests == new_quests
    for t in j._tiles.values():
        if t.key in changed and t.plain:
            assert b[t.key]["_state"] == 5
            assert Q.tags(Q.DONE) not in b[t.key].get(
                "_usedTagList", b"")
            assert all(a.get(s.key) == b.get(s.key) for s in t.steps)
            continue
        assert a.get(t.key) == b.get(t.key)
        if t.key not in changed:
            assert all(a.get(s.key) == b.get(s.key) for s in t.steps)
        elif changed[t.key] == N.COMING:
            assert t.sealed_item.key not in again._held
            assert b[t.steps[-1].key]["_state"] == 2
            assert all(b[s.key]["_state"] == 5 for s in t.steps[:-1])
    paid = Q.tags(Q.PAID)
    assert [k for k, v in b.items() if paid in v.get("_usedTagList", b"")] \
        == [k for k, v in a.items() if paid in v.get("_usedTagList", b"")]
    assert {was.blocks[at[0]].type.name for at in F.differences(
        was, now)} <= {"InventorySaveData", "QuestSaveData"}
    if got.ended:                               # and nothing more is left
        assert done._quests_wait()
        assert again.look_ahead(**asked).ended == 0
    S.restore(slot, backup)
    assert body(doc).to_bytes() == was.to_bytes()


def test_no_artifact_is_named_anywhere_else(slot, cat, gate):  # noqa: F811
    """One can be taken out: nothing in the save goes by its number."""
    doc = S.open_save(slot, cat)
    j, b = doc.open_journal(), body(doc)
    keys = {t.sealed_item.key for t in j._tiles.values() if t.sealed_item}
    mine = {x.int("_itemNo") for x in b.block("InventorySaveData").walk()
            if x.type.name == "ItemSaveData" and x.int("_itemKey") in keys}
    if not mine:
        pytest.skip("no artifact is held")
    for block in b.blocks:
        for x in block.walk():
            for f, v in zip(x.type.fields, x.values):
                if v is not None and "itemno" in f.name.lower() \
                        and f.kind != 3 and x.type.name != "ItemSaveData":
                    assert int.from_bytes(v, "little") not in mine


def test_a_new_artifact_is_like_the_games_own(slot, cat, gate):  # noqa: F811
    """Those a save has are what CDUMM would put there, but for the mark
    that they are new, which goes when the player has looked."""
    doc = S.open_save(slot, cat)
    b = body(doc)
    mine = {t.sealed_item.key: t.sealed_item
            for t in doc.open_journal()._tiles.values() if t.sealed_item}
    for x in next(x for x in b.block("InventorySaveData").list(
            "_inventorylist") if x.int("_inventoryKey") == 5).list(
            "_itemList"):
        offer = mine.get(x.int("_itemKey"))
        if offer is None:
            continue
        made = I.new_item(
            b.types, offer, number=x.int("_itemNo"), slot=x.int("_slotNo"),
            count=1, level=0, when=x.int("_timeWhenPushItem"))
        assert [f.name for f, v, w in zip(
            x.type.fields, x.values, made.values)
            if v != w and f.name != "_isNewMark"] == []


@pytest.mark.parametrize("dlc", [P.OPEN_DLC, P.SHUT_DLC], ids=["dlc", "base"])
def test_everything_at_once_on_a_real_save(slot, cat, gate, dlc):  # noqa: F811
    """With what the map adds too. Only the list of knowledge changes, each
    thing is in it once, and no quest or challenge has a step the less."""
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    j = doc.open_journal()
    old, was = body(doc), known(body(doc))
    keys = j.can_add()
    # a save that has most of what there is has little left
    assert len(keys) > (0 if len(was) > 5000 else 500) and j.add_all() == len(keys)
    assert not j.can_add() and j.uses_dlc() == (dlc is P.OPEN_DLC)
    assert len(doc.changes()) == 1
    # one of each kind that is only unlocked by itself
    alone = {e.kind: k for k, e in j.book.entries.items()
             if e.kind in (J.PAPER, J.REMATCH) and not j.is_known(k)
             and not j.why_not(know(k))}
    assert J.PAPER in alone
    for k in alone.values():
        j.set(know(k), True)
    doc.open_map().set(W.AREAS, True)
    done, backup = S.save(doc)
    b = body(doc)
    now = known(b)
    assert len(now) == len(b.block("KnowledgeSaveData").list("_list"))
    assert set(now) >= was.keys() | set(keys) | set(alone.values())
    assert all(now[k] == was[k] for k in was)
    assert {old.blocks[at[0]].type.name for at in F.differences(old, b)
            } == {"KnowledgeSaveData"}
    # no step still waits for something that is new, and none that runs
    # counts it. Extra goals of a quest that is over don't wait any more.
    j = done.open_journal()
    new = now.keys() - was.keys()
    assert all(j.planned(s, j._state(s)) == 5 for k in new for s in j.book.wanted.get(k, ()))
    assert not any(j._state(s) == 2 for k in new
                   for s in j.book.counts.get(k, ()))
    assert not j.can_add()
    S.restore(slot, backup)
    assert body(doc).to_bytes() == old.to_bytes()
