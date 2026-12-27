"""Completing and resetting quests in the Save Editor's Journal, on a made-up
save through its own widgets and dialogs. Runs headless (offscreen); the
engine has its own tests in ``test_save_finish``.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox

from cdumm.engine import dlc_gate
from cdumm.engine import quest_edits as E
from cdumm.gui.pages import journal_view as V
from cdumm.gui.pages import quest_dialogs as D
from cdumm.gui.pages.quest_tree_view import ENDS, STARTS_ANEW
from tests import journal_synthetic as Q
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y
from tests.test_journal_view import (  # noqa: F401 - fixtures
    _qapp,
    changes,
    click,
    make,
    wait,
    words,
)
from tests.test_quest_guard import _bad, scene  # noqa: F401 - fixtures
from tests.test_quest_view import NEW, opened, painted, seen
from tests.test_save_finish import BOTH

pytestmark = pytest.mark.save_editor


@pytest.fixture
def answer(monkeypatch):
    """Answers the dialogs: ``do(box)`` looks at one and returns whether it
    is accepted. Gives the list of what each said."""
    said: list[str] = []

    def use(do=lambda _box: True) -> list[str]:
        def exec_(box) -> int:
            box.show()
            if isinstance(box, D.AllDialog):
                wait(lambda: box._got)
            yes = do(box)
            said.append("\n".join((box.accessibleName(), seen(box), *(
                b.text() for b in box.findChildren(QCheckBox)))))
            assert not yes or box.yesButton.isEnabled()
            box.done(int(bool(yes)))
            return int(bool(yes))
        for d in (D.FinishDialog, D.ResetDialog, D.AllDialog):
            monkeypatch.setattr(d, "exec", exec_)
        return said
    return use


def test_complete_and_take_back(make, answer):  # noqa: F811
    said = answer()
    p, q = opened(make)
    assert q.finish.isEnabled() and q.undo.isHidden()
    assert q.finish.accessibleName() == "Complete quest: A New Camp"
    assert "the save loaded in the game" in seen(q.panel)
    q.finish.setFocus()
    click(q.finish)
    (text,) = said
    assert text.startswith("Complete A New Camp?")
    for part in ("when you next load the save", "You skip its scenes",
                 "The game takes what the quest asks for",
                 "CDUMM adds what you are missing: 3 Bread.",
                 "Steam may give you achievements",
                 "part of the main story", "Experimental"):
        assert part in text, part
    assert "won't get" not in text and "before it" not in text
    assert changes(p) == [
        "A New Camp: completed, with 3 Bread added for it"]
    assert "Save, then load this save in the game." in p._said.text()
    n = q.tree.nodes[Q.CAMP]
    assert n.state == ENDS and "Will be completed" in n.line
    assert "Will be completed" in seen(q.panel)
    assert q.finish.isHidden() and q.reset.isHidden()
    assert q.undo.hasFocus() and not q.tree.grab().isNull()
    click(q.undo)
    assert not changes(p) and q.finish.hasFocus()
    assert q.tree.nodes[Q.CAMP].state == "now"


def test_saying_no_changes_nothing(make, answer):  # noqa: F811
    said = answer(lambda _box: False)
    p, q = opened(make)
    click(q.finish)
    click(q.all)
    q.go(Q.AMBUSH)
    click(q.reset)
    assert len(said) == 3 and not changes(p)


def test_reset(make, answer):  # noqa: F811
    said = answer()
    p, q = opened(make)
    q.go(Q.AMBUSH)
    assert not q.finish.isEnabled()
    assert "You have finished this quest." in seen(q.panel)
    assert q.finish.accessibleDescription() == "You have finished this quest."
    click(q.reset)
    for part in ("Reset Ambush?", "starts again from its first step",
                 "You keep its rewards, and get them again",
                 "What you handed in doesn't come back",
                 "people you know still know you", "use \u201cComplete quest",
                 "The rest of the story doesn't go back"):
        assert part in said[0], part
    assert changes(p) == ["Ambush: reset"]
    assert q.tree.nodes[Q.AMBUSH].state == STARTS_ANEW
    # with those after it
    click(q.undo)
    assert "Take it back" not in seen(q.panel)

    def with_more(box) -> bool:
        assert box._box.text() == ("Also reset the 2 later quests you have "
                                   "started: A Favor and A New Camp")
        assert not box._box.isChecked() and box._box.hasFocus()
        QTest.keyClick(box._box, Qt.Key.Key_Space)
        return True
    answer(with_more)
    click(q.reset)
    assert sorted(changes(p)) == [
        "A Favor: reset", "A New Camp: reset", "Ambush: reset"]


def test_after_saving_it_says_what_the_game_does(make, answer):  # noqa: F811
    answer()
    p, q = opened(make)
    click(q.finish)
    q.go(Q.AMBUSH)
    click(q.reset)
    click(p._save)
    wait(lambda: not p._tasks and p._journal.loading is None)
    assert not changes(p)
    assert "Will start again when you load the save" in seen(q.panel)
    # it keeps its name, and a card has room for few words
    n = q.tree.nodes[Q.AMBUSH]
    assert (n.title, n.line) == ("Ambush", "Ch 1  \u00b7  Restarts on load")
    q.go(Q.CAMP)
    assert q.tree.nodes[Q.CAMP].line == "Ch 2  \u00b7  Completed"
    assert "The game finishes it when you load the save" in seen(q.panel)
    assert not q.finish.isEnabled()
    assert q.tree.nodes[Q.CAMP].state == ENDS
    # what was completed here has its name, and is counted
    assert q.tree.nodes[Q.CAMP].title == "A New Camp"
    assert q.much.text().endswith(" done, 1 more completed here")


def test_what_isnt_met_isnt_named(make, answer):  # noqa: F811
    said = answer(lambda _box: False)
    p, q = opened(make)
    q.go(Q.SIEGE)
    click(q.finish)
    assert "Complete this quest?" in said[-1]
    assert "Also complete the quest before it: A New Camp" in said[-1]
    assert "places you would have freed" in said[-1]
    q.go(Q.FISH)
    click(q.finish)
    assert ("You won't get: 2 rewards you haven't come to yet. Only extra "
            "goals give that. Tick \u201cShow") in said[-1]
    assert "It keeps the quest itself open." in said[-1]
    assert "Steam may" not in said[-1]      # so nothing is given for it
    assert "One step stays open" in said[-1]
    assert "CDUMM adds what you are missing." in said[-1]
    q.go(Q.REWARD)
    assert not q.finish.isEnabled()
    assert "A step of it needs something" in seen(q.panel)
    click(q.all)

    def list_it(box) -> bool:
        for main in (False, True):
            box._main.setChecked(main)
            if not box._listed:
                click(box._list)
                assert box._list.text() == "Hide the list"
                assert box._list.hasFocus()
        return False
    answer(list_it)
    click(q.all)
    assert not [w for w in NEW for s in (*said, words(q)) if w in s]
    # with the switch it says all of it
    click(p._journal._switch)
    assert "Meet the guild\u201d needs" in seen(q.panel)
    q.go(Q.FISH)
    answer(lambda _box: False)
    click(q.finish)
    assert "Complete The Lone Fisher?" in said[-1]
    assert "Prison Key, 600 Hernand contribution" in said[-1]
    assert "Catch a fish" in said[-1] and "5 Oats" in said[-1]
    click(p._journal._switch)
    assert not [w for w in NEW if w in seen(q)
                or w in q.finish.accessibleDescription()]


def test_saving_names_only_what_was_completed(make, answer):  # noqa: F811
    def both(box) -> bool:
        box._main.setChecked(True)
        return True
    answer(both)
    p, q = opened(make)
    much = q.much.text()
    click(q.all)
    click(p._save)
    wait(lambda: not p._tasks and p._journal.loading is None)
    q = p._journal.quests
    for tab in ("main", "faction"):
        p._journal.show_tab(tab)
        for key in list(q.tree.nodes):
            q.tree.pick(key)
            said = words(q) + painted(q)
            # the player completed these, so they have a name by now
            for k, x in q._quests.book.quests.items():
                if q._quests.work.will_finish(k):
                    said = said.replace(x.title, "")
            assert not [w for w in NEW if w in said], key
    q.go(Q.FISH)
    assert "Its steps finish when you load the save" in seen(q.panel)
    assert "Steps completed" in painted(q)
    q.go(Q.CAMP)
    assert q.much.text().startswith(f"{much}, ")
    assert q.much.text().endswith(" more completed here")


def test_the_switch_names_the_changes(make, answer):  # noqa: F811
    answer()
    p, q = opened(make)
    q.go(Q.SIEGE)
    click(q.finish)
    click(p._see)
    assert "The Traitor Falls" not in seen(p._changes)
    click(p._journal._switch)
    assert "The Traitor Falls: completed" in seen(p._changes)
    p._journal.show_tab("challenges")
    click(p._journal._switch)
    assert "The Traitor Falls" not in seen(p._changes)


def test_a_reset_that_takes_another_along(make, answer):  # noqa: F811
    said = answer()
    p, q = opened(make, **BOTH)
    q.go(Q.SIEGE)
    click(q.reset)
    assert ("This also resets A Favor. It gives something that is needed "
            "again and that CDUMM can't add.") in said[0]
    assert sorted(changes(p)) == ["A Favor: reset",
                                  "The Traitor Falls: reset"]
    click(q.undo)
    assert not changes(p)
    # those after it bring theirs when they are ticked
    q.go(Q.CAMP)

    def look(box) -> bool:
        assert "also resets" not in seen(box)
        box._box.setChecked(True)
        assert "This also resets A Favor." in seen(box)
        return True
    answer(look)
    click(q.reset)
    assert len(changes(p)) == 3


def test_leaving_before_it_is_worked_out(make, monkeypatch):  # noqa: F811
    p, q = opened(make)

    def leave(box) -> int:
        box.show()
        assert "Working out" in seen(box) and not box.yesButton.isEnabled()
        box.done(0)
        return 0
    monkeypatch.setattr(D.AllDialog, "exec", leave)
    click(q.all)
    wait(lambda: not p._journal._helpers)
    assert not changes(p)
    click(q.all)                            # and while the page goes away
    assert p.stop()


def test_the_quests_before_it(make, answer):  # noqa: F811
    def alone(box) -> bool:
        assert box._box.isChecked() and box._box.hasFocus()
        assert "stay open" not in seen(box)
        QTest.keyClick(box._box, Qt.Key.Key_Space)
        assert "The story may be out of order." in seen(box)
        return True
    answer(alone)
    p, q = opened(make)
    q.go(Q.SIEGE)
    click(q.finish)
    # the one that gives what it takes comes along all the same
    assert len(changes(p)) == 2
    click(q.undo)
    assert not changes(p)
    answer()
    click(q.finish)
    assert len(changes(p)) == 3 and q.tree.nodes[Q.CAMP].state == ENDS


def test_all(make, answer):  # noqa: F811
    texts = []

    def look(box) -> bool:
        assert box._main.hasFocus() and box._faction.isChecked()
        assert not box._main.isChecked()
        box._faction.setChecked(False)
        assert not box.yesButton.isEnabled()
        assert "Choose at least one." in seen(box)
        box._main.setChecked(True)
        box._faction.setChecked(True)
        texts.append(box.yesButton.text())
        # no word of the story where there is nothing of it
        assert "story is skipped" in seen(box)
        box._main.setChecked(False)
        assert "story is skipped" not in seen(box)
        box._main.setChecked(True)
        return True
    said = answer(look)
    p, q = opened(make)
    assert q.all.isEnabled() and q.all.text() == "Complete all quests"
    click(q.all)
    assert texts == ["Complete quests"]
    assert "4 quests will be completed." in said[0]
    assert "Steam may give you achievements" in said[0]
    assert "1 quest will have its steps done, but the game keeps it open." \
        in said[0]
    assert "Left out: 1 quest that CDUMM can't complete, 1 step with" \
        in said[0]
    assert len(changes(p)) == 5
    # a second time nothing is left
    answer(lambda box: box.yesButton.isEnabled())
    click(q.all)
    assert "None of these can be completed." in said[1]


def test_all_without_the_dlc(make, answer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: P.SHUT_DLC)
    said = answer()
    p, q = opened(make)
    click(q.all)
    assert "1 quest of the DLC" in said[0]
    assert len(changes(p)) == 2

    def main_only(box) -> bool:
        box._faction.setChecked(False)
        box._main.setChecked(True)
        return False
    answer(main_only)
    click(q.all)
    assert "of the DLC" not in said[1]


def test_no_room(make, answer):  # noqa: F811
    _p, q = opened(make, counter_items=[
        Y.item(Y.BREAD, 200 + i, 100, i) for i in range(14, 50)])
    said = answer(lambda _box: False)
    assert q.chosen == Q.CAMP and not q.finish.isEnabled()
    assert "Your bag needs 1 free slot for the rewards. It has 0." \
        in seen(q.panel)
    # not with it then
    q.go(Q.SIEGE)
    click(q.finish)
    assert "before it stay open" in said[0]
    click(q.all)
    assert "without room in your bag" in said[1] or \
        "can't complete" in said[1]


def test_how_much_room_the_others_need(make, answer):  # noqa: F811
    _p, q = opened(make)
    seen_ = []

    def look(box) -> bool:
        for later in (0, 1, 138):
            D._clear(box._said)
            box._left_out(E.Preview((Q.FAVOR,), out={Q.CAMP: "no room"},
                                    no_room=1, later=later))
            seen_.append(seen(box))
        return False
    answer(look)
    click(q.all)
    none, one, many = seen_
    assert "make room in your bag, save there" in none
    assert "free slot" not in none
    assert "They need about 1 more free slot in all." in one
    assert "They need about 138 more free slots in all." in many


def test_the_list_of_changes_leads_to_it(make, answer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "_MANY", 2)
    answer()
    p, q = opened(make)
    j = p._journal
    q.go(Q.SIEGE)
    click(q.finish)
    j.show_tab("challenges")
    p._go_to(E.FINISH_WITH)
    assert j._tab in ("main", "faction") and q.chosen in (Q.CAMP, Q.FAVOR)
    j.show_tab("challenges")
    p._go_to(f"{E.FINISH}{Q.SIEGE}")
    assert j._tab == "main" and q.chosen == Q.SIEGE
    p._undo(f"{E.FINISH}{Q.SIEGE}|on")
    assert not changes(p)
    click(q.all)
    j.show_tab("knowledge")
    p._go_to(E.ALL)
    assert j._tab == "faction" and q.tree.nodes[q.chosen].state == ENDS
    p.discard()
    assert not changes(p)
    p._bring_back()
    assert changes(p) == ["Quests: 2 completed, 1 with their steps done"]


def test_nothing_when_it_cant_be_read(make):  # noqa: F811
    types = [(n, [f for f in fs if f[0] != "_delayedFromQuestKey"])
             for n, fs in Q.TYPES]
    _p, q = opened(make, types=types)
    assert not q.all.isEnabled() and not q.finish.isEnabled()
    assert seen(q).count(E.NOT_READ) == 3
    assert q.all.accessibleDescription() == E.NOT_READ


def test_the_dialogs_fit_a_small_window(make, answer):  # noqa: F811
    p, q = opened(make)
    p.resize(640, 420)
    q.go(Q.SIEGE)

    def fits(box) -> bool:
        assert box.widget.width() <= p.window().width()
        assert box.widget.height() <= p.window().height()
        assert box._scroll.verticalScrollBar().maximum() > 0
        return False
    said = answer(fits)
    click(q.finish)
    click(q.all)
    assert len(said) == 2


def test_the_words_no_longer_say_it_cant(make):  # noqa: F811
    p, _q = opened(make)
    for tab in V._TABS:
        p._journal.show_tab(tab)
        said = words(p._journal)
        assert "never finishes" not in said and "doesn't finish q" not in said


def test_main_quests_that_have_to_be_played(make, answer, scene):  # noqa: F811
    scene()

    def main(box) -> bool:
        assert "another character there" not in seen(box)
        box._main.setChecked(True)
        assert box.yesButton.isEnabled()
        return True
    said = answer(main)
    p, q = opened(make)
    click(q.all)
    assert "Main quests: up to A New Camp. After that comes" in said[0]
    assert "1 you haven't met yet" in said[0]
    assert "save, load the save in the game, play" in said[0]
    assert "The Traitor Falls" not in said[0]
    assert "leaves main quests in which you play another character to " \
        "you" in said[0]
    p.discard()
    click(p._journal._switch)
    click(q.all)
    assert "After that comes The Traitor Falls." in said[1]
    p.discard()
    q.go(Q.SIEGE)
    assert not q.finish.isEnabled()
    assert "You play another character in this quest" in seen(q.panel)


def test_only_main_quests_that_have_to_be_played(make, answer, scene):  # noqa: F811
    scene((Q.CAMP, Q.SIEGE))

    def main(box) -> bool:
        box._main.setChecked(True)
        box._faction.setChecked(False)
        assert not box.yesButton.isEnabled()
        return False
    said = answer(main)
    _p, q = opened(make)
    click(q.all)
    assert ("The story comes to \u201cA New Camp\u201d and a quest you "
            "haven't met yet now. You play another character in the second "
            "one, so do both in the game.") in said[0]


def test_main_quests_without_room_before_those_to_play(make, answer):  # noqa: F811
    """What comes next then isn't what has to be played."""
    got = E.Preview((Q.AMBUSH,), out={Q.CAMP: "no room"}, no_room=1,
                    play=(Q.SIEGE,), behind=1)

    def look(box) -> bool:
        D._clear(box._said)
        box._stops_at(got)
        return False
    said = answer(look)
    _p, q = opened(make)
    click(q.all)
    assert ("The next main quests can't be completed yet: your bag has no "
            "room for their rewards.") in said[0]
    assert "After that come" not in said[0] and "you play" not in said[0]


def test_a_main_quest_apart_from_those_to_play(make, answer, scene):  # noqa: F811
    scene((Q.CAMP, Q.SIEGE))

    def main(box) -> bool:
        box._main.setChecked(True)
        return False
    said = answer(main)
    p, q = opened(make)
    of = p._doc.journal.work.book.quests
    of[Q.FISH] = replace(of[Q.FISH], story=True)
    click(q.all)
    assert "The main story comes to \u201cA New Camp\u201d" in said[0] \
        or "The main story comes to A New Camp and 1 you" in said[0]
    assert "No main quest can be completed" not in said[0]


def test_two_that_belong_together(make, answer, scene):  # noqa: F811
    """Only the second of the two is played as another character."""
    scene((Q.CAMP, Q.SIEGE))

    def main(box) -> bool:
        box._main.setChecked(True)
        return False
    said = answer(main)
    p, q = opened(make)
    click(q.all)
    assert ("You play another character in the second one, and completing "
            "these quests here can") in said[0]
    assert "The Traitor Falls" not in said[0]
    assert "more than once" not in said[0]
    click(p._journal._switch)
    click(q.all)
    assert "After that come A New Camp and The Traitor Falls. You play " \
        "another character in The Traitor Falls, and" in said[1]


def test_a_reset_that_leaves_one_finished(make, answer, scene):  # noqa: F811
    scene()

    def more(box) -> bool:
        assert "stays finished" not in seen(box)
        box._box.setChecked(True)
        assert "The Traitor Falls stays finished" in seen(box)
        return True
    answer(more)
    p, q = opened(make, quests={Q.AMBUSH: 5, Q.CAMP: 5, Q.SIEGE: 5},
                  missions=Q.rows(_531=Q.ENDED, _5311=Q.ENDED),
                  scenes=[(821, 4)])
    q.go(Q.AMBUSH)
    click(q.reset)
    assert "The Traitor Falls: reset" not in changes(p)
    assert "Ambush: reset" in changes(p)


def test_a_save_the_game_may_not_load(make, scene):  # noqa: F811
    scene()
    p, q = opened(make, **_bad())
    assert p._notice.isVisibleTo(p)
    assert p._notice_text.text().startswith("Don't load this save in the game")
    assert "Open Backups and restore the save from before." \
        in p._notice_text.text()
    assert not q.all.isEnabled() and E.DANGER in seen(q)
    p, _q = opened(make)
    assert p._notice.isHidden()
