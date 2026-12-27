"""Completing everything at once: what is counted, the order it is done in,
what is left and why, and the page that shows it. On made-up saves, and on
real saves with the game's own tables (skipped without ``CDUMM_TEST_SAVES``
and ``CDUMM_GAME_DIR``; see ``test_save_editor_real``)."""
from __future__ import annotations

import random
from dataclasses import replace
from types import SimpleNamespace

import pytest

from cdumm.engine import dlc_gate
from cdumm.engine import quest_edits as QE
from cdumm.engine import save_editor as S
from cdumm.engine import save_everything as E
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from cdumm.engine import save_people as P
from cdumm.engine.quest_finish import Space
from cdumm.i18n import tr
from tests import journal_synthetic as Q
from tests import map_synthetic as W
from tests import save_editor_synthetic as Y
from tests.test_save_editor_everything import one_book, written
from tests.test_save_editor_parts import (  # noqa: F401 - fixtures
    ANNA,
    _qapp,
    body,
    gate,
    know,
    make,
    page,
    read_all,
    show,
    wait,
)
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor

ALL = E.Ways()


def look(doc, ways: E.Ways = ALL) -> E.Everything:
    got = E.look(doc.twin(), ways)
    for a in got.areas:                     # nothing is lost in between
        assert a.why or a.total == a.have + a.chosen + a.adds + sum(
            n for n, _why in a.left), a
    return got


def area(got: E.Everything, name: str) -> E.Area:
    return next(a for a in got.areas if a.id == name)


def saved(doc) -> S.OpenSave:
    done, _backup = S.save(doc)
    read_all(done)
    return done


# ── what a save has, and what is added ─────────────────────────────────


def test_a_look_changes_nothing(make):  # noqa: F811
    doc = make(one_book)
    doc.people.set(ANNA, 40)
    was, edits = written(doc), doc.changes_now()
    got = look(doc)
    assert got.new and got.changes != edits
    assert doc.changes_now() == edits and written(doc) == was


def test_every_area_is_counted_once(make):  # noqa: F811
    got = look(make(one_book))
    assert [a.id for a in got.areas] == list(E.AREAS)
    assert all(a.title and a.total for a in got.areas)
    assert not any(a.why for a in got.areas) and not got.failed
    assert all(a.adds >= 0 and a.chosen == 0 for a in got.areas)
    for a in got.areas:
        for _n, why in a.left:
            assert why[0].isupper() and why.endswith(".")


def test_what_was_shown_is_what_is_done(make):  # noqa: F811
    doc = make(one_book)
    got = look(doc)
    doc.take_over(got.changes)
    again = look(doc)
    assert not again.new and again.changes == doc.changes_now()
    for a, b in zip(got.areas, again.areas):
        assert (b.have, b.chosen, b.adds, b.total) == (
            a.have, a.chosen + a.adds, 0, a.total)
    done = saved(doc)
    for a, b in zip(got.areas, look(done).areas):
        if a.id != E.KNOWLEDGE:             # more may come with the rest
            assert b.have >= a.have + a.adds, a.id


def test_the_changes_before_it_are_kept(make):  # noqa: F811
    doc = make(one_book)
    doc.set(S.MONEY, S.MONEY, 4321)
    doc.journal.set(know(next(iter(doc.journal.can_add()))), True)
    got = look(doc)
    assert area(got, E.KNOWLEDGE).chosen == 1
    doc.take_over(got.changes)
    assert any(c.text.startswith("Money") for c in doc.changes())


def test_all_of_it_can_be_taken_back_line_by_line(make):  # noqa: F811
    doc = make(one_book)
    was = written(doc)
    doc.take_over(look(doc).changes)
    left = [c.id for c in doc.changes()]
    assert len(left) <= 25                  # a list that can be read
    random.Random(1).shuffle(left)
    while left:
        doc.undo(left.pop())
        there = {c.id for c in doc.changes()}
        left = [c for c in left if c in there]
    assert not doc.changes() and written(doc) == was


def test_single_nexuses_come_back_with_their_kind(make):  # noqa: F811
    doc = make(one_book)
    kind = next(c for c in doc.map.choices()
                if c.id.startswith(M.TRAVEL) and c.adds)
    know_ = next(iter(doc.map._plan(kind.id).learn))
    doc.map.set(f"{M.ONE}{know_}", True)
    doc.take_over(look(doc).changes)
    assert doc.map.chosen().count(f"{M.ONE}{know_}") == 0
    doc.map.set(kind.id, False)
    assert f"{M.ONE}{know_}" in doc.map.chosen()


def quest_line(doc) -> str:
    """The change with the quests that were completed."""
    return next(c.id for c in doc.changes() if c.card.startswith(QE.FINISH))


def waits_for(doc, got: E.Everything, key: int) -> None:
    """Have a step of a completed quest wait for this knowledge."""
    work = doc.journal.work
    doc.journal.book.wanted[key] = (next(
        s.key for q in got.quests.quests
        for s in work.book.works.quests[q].steps
        if work._rows.steps.get(s.key) != 5),)


def test_what_was_only_safe_with_the_quests_goes_with_them(make):  # noqa: F811
    """Knowledge and people a quest waits for are fine to add while that
    quest is completed too, and not without it."""
    doc = make(one_book)
    new = next(k for k in doc.journal.can_add()
               if k not in doc.people.book.people)
    met = doc.people.to_mark()[0][0]
    for k in (new, met):
        waits_for(doc, look(doc), k)
    assert new not in doc.journal.can_add()
    got = look(doc)
    doc.take_over(got.changes)
    doc.people.set_all(P.HIGH, unmet=True)
    assert doc.journal.is_known(new) and doc.people.is_marked(met)
    assert not doc.settle() and not doc.went()
    while any(c.card.startswith(QE.FINISH) for c in doc.changes()):
        doc.undo(quest_line(doc))
    assert not doc.journal.is_known(new) and not doc.people.is_known(met)
    assert not any(doc.people.trust(c).changed
                   for c in doc.people.cards(met))
    said = doc.went()
    assert said.startswith("1 piece of knowledge and 1 person marked as met "
                           "were taken out too") and not doc.went()
    done = saved(doc)
    assert not done.journal.is_known(new) and not done.people.is_known(met)


def test_a_reset_quest_takes_what_it_waits_for_along(make):  # noqa: F811
    doc = make(one_book)
    j, work = doc.journal, doc.journal.work
    quest = next(k for k in work.book.quests if not work.why_restart(k)
                 and work._rows.quests.get(k) == 5)
    new = j.can_add()[0]
    j.book.wanted[new] = tuple(
        s.key for s in work.book.works.quests[quest].steps
        if work._rows.steps.get(s.key) == 5)[:1]
    assert j.book.wanted[new] and not j.why_not(know(new))
    j.set(know(new), True)
    work.restart(quest)
    assert not any(c.card == know(new) for c in doc.changes())
    assert doc.went().startswith("1 piece of knowledge was taken out too")


def test_nothing_goes_unseen_when_it_is_saved(make):  # noqa: F811
    """Whoever saves without looking at the changes again is told."""
    doc = make(one_book)
    new = doc.journal.can_add()[0]
    waits_for(doc, look(doc), new)
    doc.take_over(look(doc).changes)
    was = (doc.slot.folder / S.SAVE).read_bytes()
    doc.undo(quest_line(doc))
    with pytest.raises(S.SaveProblem, match="taken out too.*Look at your"):
        S.save(doc)
    assert (doc.slot.folder / S.SAVE).read_bytes() == was
    S.save(doc)


def test_what_was_chosen_before_is_never_made_less(make):  # noqa: F811
    doc = make(one_book)
    doc.journal.finish_sealed(more=True)
    doc.people.set_all(P.HIGH, gifts=False, unmet=True)
    was = doc.changes_now()[0]
    got = look(doc)
    assert all(a.adds >= 0 for a in got.areas)
    now = got.changes[0]
    for at, v in was.items():
        if at[0].startswith(N.END) or at[1] == P.TRUST_ALL:
            assert now.get(at) == v


# ── what is never done, and what is said of it ─────────────────────────


def test_the_marks_that_are_no_progress_stay_out(make):  # noqa: F811
    doc = make(one_book)
    chosen = doc.twin()
    E.look(chosen, ALL)
    kinds = {k.id: k.good for k in M.M.KINDS}
    for c in chosen.map.chosen():
        assert c not in (M.HINTS, M.UNMARK)
        assert not c.startswith(M.POINTS) or kinds[c[len(M.POINTS):]]


def test_challenges_nobody_tried_are_asked_for(make):  # noqa: F811
    doc = make(one_book)
    without, with_ = look(doc), look(doc, replace(ALL, plain=True))
    more = without.sealed.more
    assert area(with_, E.CHALLENGES).adds - area(
        without, E.CHALLENGES).adds == with_.sealed.plain <= more
    if more:
        assert any("nobody has tried" in why for _n, why in area(
            without, E.CHALLENGES).left)


def test_cressets_are_asked_for_by_themselves(make):  # noqa: F811
    doc = make(one_book)
    j = doc.journal
    tile = next(t for t in map(j.tile, j.card_of)
                if not t.sealed and not t.cresset)
    j._tiles[tile.key] = Q.cresset(tile.key)
    doc.twin = lambda changes=None, was=doc.twin: _with(was(changes), tile.key,
                                                        j._tiles[tile.key])
    got = look(doc, replace(ALL, plain=True))
    assert got.sealed.unlit == 2 and got.more
    assert any("tick the Abyss Cressets" in why
               for _n, why in area(got, E.CHALLENGES).left)
    assert tile.key not in N.completed(got.changes[0])
    lit = look(doc, replace(ALL, cressets=True))
    assert (lit.sealed.unlit, lit.sealed.cressets) == (0, 2)
    assert tile.key in N.completed(lit.changes[0])
    assert area(lit, E.CHALLENGES).adds == area(
        look(doc), E.CHALLENGES).adds + 2


def rows(got: E.Everything, name: str, why: str) -> int:
    return sum(n for n, x in area(got, name).left if x.startswith(why))


@pytest.mark.parametrize("ways", [
    ALL, replace(ALL, plain=True), replace(ALL, plain=True, cressets=True)])
def test_a_full_bag_is_counted_the_same_everywhere(make, ways):  # noqa: F811
    """The table and the steps below it: what wasn't asked for doesn't wait
    for room."""
    doc = make(one_book)
    while doc.journal._bag(False).room > 1:
        doc.add(Y.AXE)
    got = look(doc, ways)
    assert got.sealed.full
    assert rows(got, E.CHALLENGES, tr(E._NO_ROOM)) == got.sealed.full
    assert rows(got, E.CHALLENGES, "About an Abyss Cresset") \
        == got.sealed.unlit
    assert rows(got, E.CHALLENGES, "No sealed artifact") == got.sealed.more
    assert rows(got, E.STORY, tr(E._NO_ROOM)) + rows(
        got, E.FACTION, tr(E._NO_ROOM)) == got.quests.no_room


def test_full_quest_items_arent_called_a_full_bag():
    pytest.importorskip("PySide6")
    from cdumm.gui.pages.everything_view import EverythingDialog
    said = []
    box = SimpleNamespace(
        _say=lambda text, *_a: said.append(text), _point=said.append,
        _room_from=lambda *_a: None)
    got = E.Everything(
        tuple(E.Area(a, 0, 0, 0, 0) for a in E.AREAS), (),
        sealed=N.Sealed(ended=1, cressets=1, full=2, full_cressets=1,
                        other=((3, N._NO_ITEMS),)))
    EverythingDialog._explain(box, got)
    text = "\n".join(said)
    assert "1 Abyss Cresset can't be completed in this round" in text
    assert f"3 challenges left out. {N._NO_ITEMS}" in text


def _with(doc, key: int, tile):
    doc.journal._tiles[key] = tile
    return doc


def test_the_story_is_left_when_it_is_to_be_played(make):  # noqa: F811
    doc = make(one_book)
    got = look(doc, replace(ALL, story=False))
    story = area(got, E.STORY)
    assert story.adds == 0
    assert {why for _n, why in story.left} <= {
        "You want to play the main quests yourself."}
    book = doc.journal.work.book.quests
    assert not any(book[k].story for k in got.quests.quests)


def test_who_owes_a_gift_stops_below_the_top(make):  # noqa: F811
    doc = make(one_book)
    got, full = look(doc), look(doc, replace(ALL, gifts=True))
    assert got.trust.full == 0
    assert full.trust.held <= got.trust.held
    for ways, n in ((ALL, P.SAFE), (replace(ALL, gifts=True), P.HIGH)):
        twin = doc.twin()
        E.look(twin, ways)
        t = [t for k in twin.people.book.people
             for t in map(twin.people.trust, twin.people.cards(k))
             if t.given is False and t.changed]
        assert all(x.value == min(n, x.top) for x in t)
    if got.trust.held:
        assert any("Still owes you a gift" in why
                   for _n, why in area(got, E.TRUST).left)


def test_all_who_owe_a_gift_are_asked_for(make):  # noqa: F811
    """Also those who stand just below the top already."""
    doc = make(one_book)
    first = look(doc)
    full = look(doc, replace(ALL, gifts=True))
    assert first.owed == full.trust.full > 0 and first.more
    doc.take_over(first.changes)
    again = look(doc)
    assert not again.new and again.trust.held == 0
    assert again.owed == first.owed and again.more
    assert look(doc, replace(ALL, gifts=True)).trust.full == first.owed


def test_what_else_changes_is_told(make):  # noqa: F811
    doc = make(one_book)
    j = doc.journal
    k = j.can_add()[0]
    j.book.entries[k] = replace(j.book.entries[k], stops=True)
    got = look(doc)
    assert any("no longer drop or get sold" in x for x in got.notes)
    points = [c for c in got.changes[0] if c[0].startswith(M.POINTS)]
    assert len(points) == len(got.marks) and all(n > 0 for _t, n in got.marks)
    doc.take_over(got.changes)
    assert not look(doc).notes and not look(doc).marks


def test_a_save_that_may_log_out_counts_less(make, monkeypatch):  # noqa: F811
    doc = make(one_book)
    doc.take_over(look(doc).changes)
    done = saved(doc)
    before = look(done)
    assert before.waiting
    monkeypatch.setattr(QE.QuestEdits, "danger", "Don't load this save.")
    monkeypatch.setattr(QE.QuestEdits, "problem", lambda self: self.danger)
    got = look(done)
    assert got.why == "Don't load this save."
    for name in (E.STORY, E.FACTION):
        assert area(got, name).have <= area(before, name).have
    assert sum(n for name in (E.STORY, E.FACTION, E.CHALLENGES)
               for n, why in area(got, name).left
               if "hasn't finished it" in why) == got.waiting


def test_trust_that_a_save_wont_help(make):  # noqa: F811
    """Only who another part adds gets a Trust after saving."""
    doc = make(one_book)
    p = doc.people
    p.mark(p.to_mark()[0][0])
    (card,) = [c for k in p._marked(p._edits) for c in p.cards(k)][:1]
    who = p.book.people[p.person_of(card)]
    twice = replace(who, who=(*who.who, *who.who))
    p.book.people[who.key] = twice
    whys = {w for _n, w in E._trust(doc)[2]()}
    assert any(w.startswith("Talk to them once") for w in whys)
    assert not any(w.startswith("Save, then open") for w in whys)


def test_nothing_of_a_locked_dlc_is_done(make, gate):  # noqa: F811
    gate["dlc"] = W.SHUT_DLC
    doc = make(one_book)
    got = look(doc)
    doc.take_over(got.changes)
    assert not doc.map.uses_dlc() and not doc.people.uses_dlc()
    assert not doc.journal.uses_dlc()
    # and it isn't among what is left, but said once
    assert not any(W.SHUT_DLC.why.rstrip(".") in why
                   for a in got.areas for _n, why in a.left)
    if doc.journal.work.locked:
        assert got.locked.count(W.SHUT_DLC.why) == 1


def test_a_step_that_goes_wrong_is_left_out(make, monkeypatch):  # noqa: F811
    doc = make(one_book)
    from cdumm.engine.mod_maker_data import BadValue

    def no(*_a, **_k):
        raise BadValue("Not today.")
    monkeypatch.setattr(P.PeopleEdits, "set_all", no)
    got = look(doc)
    assert got.failed == ("Trust: Not today.",)
    assert got.new and not any(name == P.TRUST_ALL
                               for _c, name in got.changes[0])


def test_a_save_that_cant_be_saved_is_left_alone(make,  # noqa: F811
                                                 monkeypatch):
    doc = make(one_book)
    monkeypatch.setattr(N.JournalEdits, "problem",
                        lambda _self: "Load it first.")
    got = look(doc)
    assert got.why == "Load it first." and not got.new
    assert got.changes == doc.changes_now()


def test_a_part_that_cant_be_read_says_so(make):  # noqa: F811
    doc = make(one_book)
    doc.map = doc.skills = None
    twin = doc.twin()
    twin.skills = None
    got = E.look(twin, ALL)
    for name in (E.SKILLS, E.NEXUSES, E.MAP):
        assert "couldn't read" in area(got, name).why
    assert area(got, E.MET).total


def test_a_look_can_be_stopped(make):  # noqa: F811
    assert E.look(make(one_book).twin(), ALL, lambda: True) is None


# ── an area that teaches more ──────────────────────────────────────────


@pytest.mark.parametrize("known, free", [(False, False), (True, True)])
def test_an_area_whose_rest_is_known(make, known, free):  # noqa: F811
    doc = make(known={W.CLAN: (1, 5)} if known else {})
    rest = W.CLAN if known else 987654
    doc.map.book.holds[W.TOWN] = (M.M.Hold(
        "walking in teaches more than the area", along=frozenset({rest})),)
    c = doc.map.choice(M.AREAS)
    assert (W.TOWN in doc.map._plan(M.AREAS).learn) == free
    assert any("teaches more" in why for _n, why in c.held) != free


# ── the steps for the player ───────────────────────────────────────────


def fake(**what) -> SimpleNamespace:
    from cdumm.engine.quest_edits import Preview
    base = {"waiting": 0, "new": False, "lacks": 0, "rounds": True,
            "unsaved": False, "space": Space(),
            "quests": Preview(), "sealed": N.Sealed()}
    return SimpleNamespace(**base | what)


def test_the_steps_say_what_to_do_next():
    pytest.importorskip("PySide6")
    from cdumm.engine.quest_edits import Preview
    from cdumm.gui.pages.everything_view import steps_for
    assert steps_for(fake(rounds=False), lambda _k: "") == []
    got = steps_for(fake(new=True, lacks=9, quests=Preview(
        no_room=2, play=(7,)), sealed=N.Sealed(full=1)), lambda _k: "")
    assert len(got) == 5 and "Save" in got[0] and "Load the save" in got[1]
    assert "3 more quests and challenges wait" in got[2] and "9 slots" in \
        got[2]
    assert "\u201c" not in got[3]           # no name before he comes to it
    named = steps_for(fake(quests=Preview(play=(7,))), lambda _k: "The Duel")
    assert "\u201cThe Duel\u201d" in named[0]
    first = steps_for(fake(waiting=1, new=True), lambda _k: "")
    assert first[0].startswith("This save has 1 quest or challenge that")
    # chosen, and not saved yet: that comes first
    for more in ({}, {"waiting": 3}):
        mine = steps_for(fake(unsaved=True, lacks=2, quests=Preview(
            no_room=2), **more), lambda _k: "")
        assert mine[0] == "Press Save." and "Load the save" in mine[1]
        assert "Make room" in mine[2]


def test_of_two_quests_only_the_second_plays_another():
    pytest.importorskip("PySide6")
    from cdumm.engine.quest_edits import Preview
    from cdumm.gui.pages.everything_view import steps_for
    pair = fake(quests=Preview(play=(7, 8)))
    names = {7: "The Duel", 8: "The Fall"}
    said = steps_for(pair, lambda k: names[k] * (k == 7))[0]
    assert "\u201cThe Duel\u201d and the quest right after it" in said
    assert "another character in the second one, so do both" in said
    said = steps_for(pair, names.get)[0]
    assert "another character in \u201cThe Fall\u201d, so do both" in said


# ── the page ───────────────────────────────────────────────────────────


def ask(p, do) -> list:
    """Press the button, and do that in the question."""
    from PySide6.QtCore import QTimer

    from cdumm.gui.pages.everything_view import EverythingDialog
    asked = []

    def go():
        box = p.window().findChild(EverythingDialog)
        if box is None or box.graphicsEffect() is not None:
            QTimer.singleShot(20, go)
            return
        asked.append(box)
        do(box)
    QTimer.singleShot(20, go)
    p._everything.button.click()
    return asked


def words(w) -> str:
    from PySide6.QtWidgets import QLabel
    return "\n".join(x.text() for x in w.findChildren(QLabel)
                     if x.isVisible())


def test_the_page_asks_for_cressets(page):  # noqa: F811
    """And says how many have no room when they are chosen."""
    p = page()
    show(p, "journal")
    while p._doc.journal._bag(False).room > 5:
        p._doc.add(Y.AXE)
    show(p, "everything")
    said = []

    def tick(box):
        assert not box._lit.isChecked() and not box.ways.cressets
        said.append(words(box))
        box._lit.setChecked(True)
        assert box.ways.cressets
        wait(lambda: box.got is not None and box.yesButton.isEnabled())
        said.append(words(box))
        box.cancelButton.click()
    assert ask(p, tick)
    assert "Cresset" not in said[0]
    assert "1 Abyss Cresset can't be completed in this round" in said[1]


def test_the_page_shows_it_and_does_it(page):  # noqa: F811
    p = page()
    show(p, "everything")
    v = p._everything
    assert v.button.isEnabled() and "Step by step" in words(v)
    text = words(v)
    for title in ("Main quests", "Challenges", "Knowledge", "Trust at 100"):
        assert title in text
    said = []

    def yes(box):
        said.append(words(box))
        box.yesButton.click()
    assert ask(p, yes)
    assert "This completes" in said[0] and "Steam may give" in said[0]
    assert "Nothing is written until you save" in said[0]
    wait(lambda: v.loading is None)
    assert p._doc.changes() and v.button.isEnabled() == v._got.more
    assert "in your changes" in words(v) and "1.\nPress Save." in words(v)
    p._said_button.click()                  # take it back
    assert not p._doc.changes()
    wait(lambda: v.loading is None)
    assert v.button.isEnabled()


def test_tab_stays_in_the_question(page):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    p = page()
    show(p, "everything")

    def go(box):
        seen = []
        box._first.setFocus()
        for key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            for _ in range(8):
                at = QApplication.focusWidget() or box.focusWidget()
                assert box.isAncestorOf(at), at
                seen.append(at)
                QTest.keyClick(at, key)
        assert {box.yesButton, box.cancelButton} <= set(seen)
        box.cancelButton.click()
    assert ask(p, go)


def test_a_yes_for_a_save_that_is_gone_does_nothing(page):  # noqa: F811
    p = page()
    show(p, "everything")
    doc = p._doc

    def go(box):
        p._everything.forget()
        box.yesButton.click()
    assert ask(p, go)
    assert not doc.changes()


def test_the_choices_stay_open_when_the_rest_is_done(page):  # noqa: F811
    p = page()
    show(p, "everything")
    v = p._everything
    ask(p, lambda box: box.yesButton.click())
    wait(lambda: v.loading is None)
    assert not v._got.new and v._got.more and v.button.isEnabled()

    def more(box):
        assert not box.yesButton.isEnabled()
        box._gifts.setChecked(True)
        wait(lambda: box.got is not None)
        assert box.yesButton.isEnabled()
        box.yesButton.click()
    assert ask(p, more)
    wait(lambda: v.loading is None)
    assert v._got.owed == 0


def test_the_page_says_what_went_with_the_quests(page):  # noqa: F811
    p = page()
    show(p, "everything")
    doc = p._doc
    new = doc.journal.can_add()[0]
    waits_for(doc, look(doc), new)
    doc.take_over(look(doc).changes)
    p._after_edit()
    p._undo(quest_line(doc))
    assert "piece of knowledge was taken out too" in p._said.text()


def test_no_is_no(page):  # noqa: F811
    p = page()
    show(p, "everything")
    assert ask(p, lambda box: box.cancelButton.click())
    assert not p._doc.changes()


def test_another_choice_is_worked_out_anew(page):  # noqa: F811
    p = page()
    show(p, "everything")

    def other(box):
        first = box.got
        tick = box._plain or box._gifts or box._story
        tick.setChecked(not tick.isChecked())
        assert box.got is None and not box.yesButton.isEnabled()
        wait(lambda: box.got is not None)
        assert box.yesButton.isEnabled() == box.got.new
        assert box.got is not first
        box.yesButton.click()
    assert ask(p, other)
    assert p._doc.changes()


def test_what_is_left_is_shown_when_asked(page):  # noqa: F811
    p = page()
    show(p, "everything")
    v = p._everything
    a = next(a for a in v._got.areas if a.left)
    assert a.left[0][1] not in words(v._table)
    v._toggle(a.id)
    assert a.left[0][1] in words(v._table)
    v._toggle(a.id)
    assert a.left[0][1] not in words(v._table)


def test_it_keeps_in_step_and_saves(page):  # noqa: F811
    p = page()
    show(p, "everything")
    v = p._everything
    p._doc.people.mark_everybody()
    p._after_edit()
    wait(lambda: v.loading is None)
    assert area(v._got, E.MET).chosen == len(
        p._doc.people._marked(p._doc._edits))
    ask(p, lambda box: box.yesButton.click())
    wait(lambda: v.loading is None)
    p._save.click()
    wait(lambda: not p._tasks and v.loading is None)
    assert not p._doc.changes() and p._kind == "everything"
    assert v._got is not None and not any(a.chosen for a in v._got.areas)


@pytest.mark.parametrize("size", [(1232, 772), (1000, 652)])
def test_it_never_widens_the_window(page, size):  # noqa: F811
    p = page()
    p.resize(*size)
    show(p, "everything")
    v = p._everything
    for a in v._got.areas:
        if a.left:
            v._toggle(a.id)
    wait(lambda: v.loading is None)
    assert (p.width(), p.height()) == size
    area_ = v._pages.widget(1)
    assert area_.widget().width() <= area_.viewport().width()


# ── real saves ─────────────────────────────────────────────────────────


def test_everything_in_a_real_save_goes_on_until_nothing_is_left(
        slot, cat, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dlc_gate, "steam_says", lambda *_a: "",
                        raising=False)
    doc = S.open_save(slot, cat)
    read_all(doc)
    got = look(doc)
    if got.why:
        assert not got.new
        return
    assert not got.failed
    for _round in range(4):
        doc.take_over(got.changes)
        assert not doc.changes() or len(doc.changes()) <= 60
        if not doc.changes():
            break
        doc = saved(doc)
        was, got = got, look(doc)
        for a, b in zip(was.areas, got.areas):
            # Trust and knowledge that wait for a save only add up
            assert b.have + b.adds >= a.have + a.adds, a.id
    assert not got.new


def test_the_quests_alone_taken_back_in_a_real_save(slot, cat):  # noqa: F811
    doc = S.open_save(slot, cat)
    read_all(doc)
    got = look(doc)
    if not got.quests.quests:
        return
    doc.take_over(got.changes)
    for c in doc.changes():
        if c.card.startswith(QE.FINISH):
            doc.undo(c.id)
    doc.changes()
    mine = doc.discard()
    # each piece of it is fine by itself, as the save is
    asked = [int(c.rpartition("/")[2]) for c, _n in mine[0]
             if c.startswith((N.KNOW, P.MET))]
    assert not {k for k in asked if doc.journal.rule(k).why}
    doc.bring_back(mine)
    if doc.changes():
        saved(doc)
