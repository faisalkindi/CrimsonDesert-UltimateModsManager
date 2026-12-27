"""The quests and the notifications of a save, and what the game shows on
screen: on made-up saves, and on real ones with the game's own tables
(skipped without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from cdumm.engine import save_alerts as A
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_journal as N
from cdumm.engine import save_quests as R
from cdumm.engine.mod_maker_data import BadValue
from tests import journal_synthetic as Q
from tests import map_synthetic as P
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_journal import body, gate, make  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor


def track(key: int) -> str:
    return f"{N.TRACK}{key}"


def states(q: R.SaveQuests) -> dict[int, str]:
    return {k: q.state(x) for k, x in q.book.quests.items()}


def test_how_far_each_quest_is(make):  # noqa: F811
    q = make().journal.quests
    assert not q.note and not q.track_note
    assert states(q) == {
        Q.AMBUSH: R.DONE, Q.CAMP: R.NOW, Q.SIEGE: R.UNMET, Q.FAVOR: R.NOW,
        Q.REWARD: R.UNMET, Q.FISH: R.UNMET, Q.VOYAGE: R.NOW}
    camp = q.book.quests[Q.CAMP]
    assert [q.step_state(s) for s in camp.steps] == [
        R.DONE, R.NOW, R.UNMET]
    assert q.steps(camp) == (1, 3)
    assert [o.key for o in q.trackable(camp)] == [Q.GUARD, Q.SCOUT]
    assert not q.trackable(q.book.quests[Q.SIEGE])
    assert q.tracked == q.was_tracked == Q.GUARD


def test_all_steps_done_is_done(make):  # noqa: F811
    """The game keeps a quest like "Tales of ..." open for good."""
    q = make(missions=Q.rows(_541=Q.ENDED)).journal.quests
    favor = q.book.quests[Q.FAVOR]
    assert q.state(favor) == R.DONE and not q.is_finished(favor)
    assert q.is_finished(q.book.quests[Q.AMBUSH])
    # one with something to do comes before one that waits for its next step
    of = [Q.CAMP, Q.VOYAGE]
    late = Q.rows(_522={"_state": 1}, _521={"_branchedTime": 9000})
    q = make(tracked=None, missions=late).journal.quests
    assert q.state(q.book.quests[Q.CAMP]) == R.NOW
    assert q.current(of) == Q.VOYAGE


def test_a_text_of_a_step_only_once_it_is_met(make):  # noqa: F811
    q = make().journal.quests
    a, b, c = q.book.quests[Q.CAMP].steps
    # its own first, as the made-up ones have
    camp = q.book.quests[Q.CAMP]
    assert q.shown(camp, False) == ("About A New Camp.", "quest")
    camp = replace(camp, about="", picture="", steps=(
        replace(c, picture="far"), replace(b, picture="near"), a))
    assert q.shown(camp, False) == ("How to Keep watch.", "near")
    assert q.shown(camp, True) == ("How to Leave the hills.", "far")
    assert q.shown(replace(camp, steps=camp.steps[:1]), False) == ("", "")


def test_the_quest_to_start_with(make):  # noqa: F811
    q = make().journal.quests
    assert q.current([Q.AMBUSH, Q.CAMP, Q.SIEGE]) == Q.CAMP
    assert q.current([Q.FAVOR, Q.FISH]) == Q.FAVOR
    assert q.current([Q.SIEGE, Q.AMBUSH]) == Q.AMBUSH
    assert q.current([Q.FISH, Q.REWARD]) == Q.FISH
    assert q.current([]) == 0
    # the one that began last, when none of them is followed
    late = Q.rows(_571={"_branchedTime": 900})
    q = make(tracked=None, missions=late).journal.quests
    assert q.tracked == 0
    assert q.current([Q.CAMP, Q.VOYAGE, Q.FAVOR]) == Q.VOYAGE


def test_following_another_line(make):  # noqa: F811
    doc = make()
    j, was = doc.journal, body(doc)
    j.set(track(Q.SCOUT), True)
    j.set(track(Q.WHEAT), True)
    assert j.quests.tracked == Q.WHEAT and not j.uses_dlc()
    # one at a time
    assert [(c.card, c.text) for c in doc.changes()] == [
        (track(Q.WHEAT), "Now tracked: Bring the wheat (A Favor)")]
    done, _backup = S.save(doc)
    ((at, (old, new)),) = F.differences(was, body(doc)).items()
    assert at[1:] == ("_savedTraceMissionKey",)
    assert (int.from_bytes(old, "little"), int.from_bytes(new, "little")) \
        == (Q.GUARD, Q.WHEAT)
    assert done.journal.quests.was_tracked == Q.WHEAT
    assert not done.changes()


def test_going_back_is_no_change(make):  # noqa: F811
    doc = make()
    doc.journal.set(track(Q.SCOUT), True)
    doc.journal.set(track(Q.GUARD), True)
    assert not doc.changes() and doc.journal.quests.tracked == Q.GUARD
    doc.journal.set(track(Q.SCOUT), True)
    doc.undo(track(Q.SCOUT))
    assert not doc.changes() and doc.journal.quests.tracked == Q.GUARD


def test_a_save_that_follows_nothing(make):  # noqa: F811
    doc = make(tracked=None)
    was = body(doc)
    doc.journal.set(track(Q.SCOUT), True)
    S.save(doc)
    ((at, (old, _new)),) = F.differences(was, body(doc)).items()
    assert at[1:] == ("_savedTraceMissionKey",) and old is None
    assert body(doc).block("QuestSaveData").int(at[1]) == Q.SCOUT


@pytest.mark.parametrize("key, how, why", [
    (5211, {}, "done"), (5311, {}, "hasn't given"), (5231, {}, "hasn't given"),
    (Q.SCOUT, {"_5222": {"_uiState": 0}}, "hasn't given"),
    (Q.SCOUT, {"_522": {"_state": 1}}, "hasn't given"),
    (Q.SCOUT, {"_5222": None}, "hasn't given"),
    # a step isn't a line, and there is no such one
    (522, {}, "no such"), (99, {}, "no such")])
def test_what_cant_be_followed(make, key, how, why):  # noqa: F811
    j = make(missions=Q.rows(**how)).journal
    assert why in j.why_not(track(key))
    with pytest.raises(BadValue):
        j.set(track(key), True)
    assert not j.changes()


def test_a_line_of_the_dlc(make, gate):  # noqa: F811
    doc = make()
    doc.journal.set(track(Q.SAIL), True)
    assert doc.journal.uses_dlc()
    # the DLC went away in the meantime
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(S.SaveProblem, match="use the DLC"):
        S.save(doc)
    j = make().journal
    assert Q.VOYAGE not in j.quests.book.quests
    assert j.why_not(track(Q.SAIL)) == "There is no such step."


@pytest.mark.parametrize("field, size, note", [
    ("_savedTraceMissionKey", 0, False), ("_savedTraceMissionKey", 8, False),
    ("_savedTraceSelfDestinationData", 0, False), ("_questKey", 8, True)])
def test_a_save_that_keeps_it_otherwise(make, field, size, note):  # noqa: F811
    """A size of 0 stands for no such field."""
    types = [(n, [(*f[:3], size) if f[0] == field else f for f in fs
                  if size or f[0] != field]) for n, fs in Q.TYPES]
    j = make(types=types, tracked=None).journal
    assert bool(j.quests.note) is note and j.quests.track_note
    assert not any(j.quests.trackable(q)
                   for q in j.quests.book.quests.values())
    if note:
        assert set(states(j.quests).values()) == {R.UNMET}


def test_a_spot_of_the_players_own(make):  # noqa: F811
    doc = make()
    block = doc._body.block("QuestSaveData")
    block.values[block.type.index["_savedTraceSelfDestinationData"]] \
        = bytes(12)
    j = N.JournalEdits(doc._body, doc.journal.book, {}, P.OPEN_DLC)
    assert "spot of your own" in j.why_not(track(Q.SCOUT))


# ── the notifications ──────────────────────────────────────────────────


def alert(kind: int, when: int, **more: int) -> dict:
    return {"_alertType": kind, "_generatedLocalTime": when, **more}


def test_the_notifications(make):  # noqa: F811
    j = make(alerts=[
        alert(0, 50, _knowledgeKey=Q.CAT, _level=1),
        alert(3, 90, _missionKey=521), alert(8, 90, _missionKey=Q.SCOUT),
        alert(30, 10, _missionKey=5211), alert(11, 60, _varyValue=5),
        alert(11, 61, _varyValue=(1 << 64) - 5),
        alert(12, 62, _itemKey=5), alert(14, 63, _expandVaryCount=3),
        alert(0, 64, _knowledgeKey=99, _level=2), alert(33, 65),
        alert(200, 66)]).journal
    assert [(a.when, a.group, a.title, a.text) for a in j.alerts] == [
        (90, "Quests", "New goal", "Send a scout"),
        (90, "Quests", "Step finished", "Pitch the tents"),
        (66, "Other", "Notification", ""), (65, "Places", "Place found", ""),
        (64, "Knowledge", "New knowledge, level 2", A.NO_NAME),
        (63, "Items", "More room in your bag", "+3 slots"),
        (62, "Items", "Item", j.alerts[6].text),
        (61, "People", "Trust went down", "-5"),
        (60, "People", "Trust went up", "+5"),
        (50, "Knowledge", "New knowledge", "Lynx"),
        (10, "Quests", "Goal reached", "Find some wood")]
    assert j.alerts[6].text
    assert {a.group for a in j.alerts} <= set(A.GROUPS)


def test_a_step_without_a_name_says_why(make, gate):  # noqa: F811
    of = [alert(30, 9, _missionKey=Q.SAIL), alert(30, 8, _missionKey=77),
          alert(30, 7)]
    assert [a.text for a in make(alerts=of).journal.alerts] == [
        "Set sail", A.NO_NAME, ""]
    gate["dlc"] = P.SHUT_DLC
    assert [a.text for a in make(alerts=of).journal.alerts] == [
        A.OF_THE_DLC, A.NO_NAME, ""]


def test_notifications_kept_otherwise(make):  # noqa: F811
    assert make().journal.alerts == []
    types = [(n, [(f[0], f[1], f[2], 4) if f[0] == "_generatedLocalTime"
                  else f for f in fs]) for n, fs in Q.TYPES]
    j = make(types=types, alerts=[alert(3, 9)]).journal
    assert j.alerts is None and j.quests is not None


# ── real saves ─────────────────────────────────────────────────────────


def test_following_on_a_real_save(slot, cat, gate):  # noqa: F811
    gate["dlc"] = P.SHUT_DLC
    doc = S.open_save(slot, cat)
    j = doc.open_journal()
    q = j.quests
    assert not q.note and not q.track_note and j.alerts
    of = q.book.quests
    # a quest that was met has all behind it that must be done first
    assert not [k for k in q.book.links if k.whole and not k.part
                and k.how != "place" and q.is_met(k.after)
                and q.state(of[k.before]) != R.DONE]
    assert {R.DONE, R.NOW, R.UNMET} == set(states(q).values())
    # what the game shows now is something that could be chosen here
    # unless it is a goal of the DLC
    assert q.follows_unknown and q.tracked in j.book.quests_dlc.names \
        or q.line(q.tracked) and not q.why_track(q.tracked)
    other = [o.key for x in of.values() for o in q.trackable(x)
             if o.key != q.was_tracked]
    was = body(doc)
    j.set(track(other[0]), True)
    done, _backup = S.save(doc)
    assert [at[1:] for at in F.differences(was, body(doc))] == [
        ("_savedTraceMissionKey",)]
    assert done.journal.quests.tracked == other[0]
