"""The Journal in the Save Editor page, on a made-up one through its own
widgets. Runs headless (offscreen); the engine has its own tests.
"""
from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import save_editor as S
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from tests import journal_synthetic as Q
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

GAME = Path("a game")
SKY = f"{M.TRAVEL}sky"


class Catalog(Q.Catalog):
    game_dir = GAME

    def picture(self, _key, _size=96):
        return None


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


def wait(until, seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        assert time.monotonic() < end, "timed out"


@pytest.fixture
def make(_qapp, tmp_path, monkeypatch):
    """Makes a page with a made-up save open, on its Journal."""
    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: P.OPEN_DLC)
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    pages = []

    def make(kind="journal", change=lambda _cat: None, tab="challenges",
             counter=0, **how):
        lobby = {"lobby": Y.lobby_body(counter=counter)} if counter else {}
        Y.write_slot(tmp_path / "save" / "1" / "slot0",
                     save=Q.save_body(**how), **lobby)
        p = SaveEditorPage()
        pages.append(p)
        p.cat = Catalog()
        change(p.cat)
        p.game = lambda: (GAME, None, p.cat)
        p.resize(1100, 720)
        p.show()
        wait(lambda: not p._tasks)
        click(p._slots.cards[0].open)
        wait(lambda: not p._tasks)
        click(p._kind_buttons[kind])
        ready(p)
        if tab and kind == "journal":
            p._journal.show_tab(tab)
        return p
    yield make
    for p in pages:
        assert p.stop()
        Y.throw_away(p)


def ready(p) -> None:
    wait(lambda: p._map.loading is None and p._journal.loading is None)


def click(b) -> None:
    assert b.isEnabled() and not b.isHidden()
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)


def titles(p) -> list[str]:
    return [b.look.title for b in p._journal.board.cards]


def go(p, title: str) -> None:
    click(next(b for b in p._journal.board.cards if b.look.title == title))


def words(w: QWidget) -> str:
    """Everything of it that can be seen, heard or hovered."""
    out = []
    for x in w.findChildren(QWidget):
        if isinstance(x, (QLabel, QPushButton)):
            out.append(x.text())
        out += [x.toolTip(), x.accessibleName(), x.accessibleDescription()]
    return "\n".join(filter(None, out))


def panel(p) -> str:
    return "\n".join(x.text() for x in p._journal._panel.findChildren(QWidget)
                     if isinstance(x, (QLabel, QPushButton))
                     and x.isVisibleTo(p._journal._panel))


def changes(p) -> list[str]:
    return [c.text for c in p._doc.changes()]


def all_of_it(p) -> str:
    """The words on every page of the Journal, painted too."""
    j, out = p._journal, []

    def look() -> None:
        j.grab()
        for b in list(j.board.cards):
            if b.isCheckable():
                click(b)
                out.append(words(j))
        out.append(words(j))
    for tab in ("challenges", "knowledge"):
        j.show_tab(tab)
        look()
        todo = [(b.look.kind, b.look.key) for b in j.board.cards]
        for at in todo:
            j.show_tab(tab)
            click(j.board.find(*at))
            look()
            for inner in [(b.look.kind, b.look.key) for b in j.board.cards
                          if not b.isCheckable()]:
                click(j.board.find(*inner))
                look()
                j.go_back()
    return "\n".join(out)


# ── looking ────────────────────────────────────────────────────────────


def test_the_challenges(make):
    p = make(missions=Q.rows(_103=Q.ENDED, _10200=Q.ENDED, _10201={
        **Q.RUNS, "_completeCount": 2}, _10202=Q.RUNS))
    j = p._journal
    assert titles(p) == ["The Abyss", "Secret Places", "Sword",
                         "Later", "Voyage"]
    sword = j.board.cards[2].look
    assert sword.part == (1, 5) and sword.open == 1 and not sword.done
    assert [s.side.title for s in j.board.sections] == [
        "Exploration", "Mastery", "Charting the Unknown"]
    assert "8 sealed challenges, and the save loaded" in j._about.text()
    assert "Click Complete below a challenge" in j._about.text()
    assert "complete and reset quests under Main Quests" in j._about.text()
    assert "have to be done in the game" in j._about.text()
    go(p, "Sword")
    assert titles(p) == ["Not found yet", "Trial 102", "Trial 103",
                         "Not found yet", "Not found yet"]
    assert j._much.text() == "1 of 5 finished"
    # it shows the first one that was found
    assert "Trial 102" in panel(p) and "2 / 3" in panel(p)
    assert j.board.cards[1].look.part == (2, 6)
    go(p, "Trial 103")
    assert "Finished" in panel(p) and j._do[N.READY][0].isHidden()
    click(j._back)
    assert j.board.cards[2].hasFocus() and j._crumb.isHidden()





def test_what_isnt_found_is_never_named(make):
    p = make()
    said = all_of_it(p).replace("About A New Camp.", "")    # that is met
    for name in ("Trial", "Isle 11", "Feat", "Lynx", "Dog", "Pets", "Stew",
                 "Deep Blue", "Permit", "Traitor", "A Clue", "Whale",
                 "About"):
        # The Abyss runs from the start here
        assert (name in said) == (name == "Isle 11"), name
    assert "Unknown Animals" in said and "Abyss Artifact" in said
    j = p._journal
    for tab in ("challenges", "knowledge"):
        j.show_tab(tab)
        for text in ("trial", "lynx", "a"):
            j._search.setText(text)
            assert not [t for t in titles(p) if "Isle" not in t
                        and t != "Precipice"], text
    j._search.setText("lynx")
    assert "Nothing you have found has that name." in words(j)


def test_the_switch_names_the_story_too(make):
    p = make()
    j = p._journal
    assert not j._switch.isChecked()
    j._switch.setChecked(True)
    said = all_of_it(p)
    for name in ("Trial 101", "Feat 1", "Lynx", "Pets", "Stew Manual",
                 "Traitor", "Clue"):
        assert name in said
    j.show_tab("knowledge")
    j._search.setText("traitor")
    assert titles(p) == ["The Traitor"]
    j._search.clear()
    assert "Not found yet" not in titles(p)
    click(j.board.cards[2])
    # greyed until they are known, with their names and pictures
    assert len(titles(p)) == 2 and "Not found yet" not in titles(p)
    e = p._doc.journal.book.entries
    for card, key in zip(j.board.cards, (Q.HERO, Q.CLUE), strict=True):
        assert card.look.dim and not card.look.shut
        assert card.look.picture == e[key].picture
    # without the switch nothing of them is told
    j._switch.setChecked(False)
    assert not {"The Traitor", "A Clue"} & set(titles(p))
    j._switch.setChecked(True)
    click(j.board.cards[0])
    b = j._do[N.KNOW][0]
    assert b.text() == "Unlock" and "tells the story" in panel(p)
    b.setFocus()
    QTest.keyClick(b, Qt.Key.Key_Space)
    assert titles(p)[0] == "The Traitor"
    assert "About The Traitor." in panel(p) and b.text() == "Take it back"
    # a quest that waits for one can't do without the player
    click(j.board.cards[1])
    assert b.isHidden() and "waits for you to find this" in panel(p)


def test_search(make):
    p = make(known={Q.CAT: (1, 5), Q.HERO: (1, 5)})
    j = p._journal
    j.show_tab("knowledge")
    QTest.keyClicks(j._search, " LYNX ")
    assert titles(p) == ["Lynx"] and "You know this" in panel(p)
    j._search.setText("traitor")
    assert titles(p) == ["The Traitor"]             # it is known by now
    click(j._back)
    assert not j._search.text() and len(titles(p)) == 3
    j._search.setText("<b>")
    assert not titles(p) and "\u201c<b>\u201d" in j._where.text()


def test_the_keyboard(make):
    p = make()
    j = p._journal
    first = j.board.cards[0]
    first.setFocus()
    QTest.keyClick(first, Qt.Key.Key_Right)
    assert j.board.cards[1].hasFocus()
    QTest.keyClick(j.board.cards[1], Qt.Key.Key_Down)
    assert j.board.cards[3].hasFocus()
    QTest.keyClick(j.board.cards[3], Qt.Key.Key_Up)
    QTest.keyClick(j.board.cards[1], Qt.Key.Key_Left)
    QTest.keyClick(first, Qt.Key.Key_Left)
    assert first.hasFocus()
    # the Tab key comes to one card only
    assert sum(bool(b.focusPolicy() & Qt.FocusPolicy.TabFocus)
               for b in j.board.cards) == 1
    QTest.keyClick(first, Qt.Key.Key_End)
    QTest.keyClick(first, Qt.Key.Key_Return)
    assert j._where.text() == "The Abyss" and j.board.cards[0].hasFocus()
    QTest.keyClick(j.board.cards[0], Qt.Key.Key_End)
    QTest.keyClick(j.board.cards[1], Qt.Key.Key_Space)
    assert j._picked == ("tile", Q.SECOND)
    QTest.keyClick(j.board.cards[1], Qt.Key.Key_Escape)
    assert j.board.cards[0].hasFocus() and j._crumb.isHidden()


@pytest.mark.parametrize("width", [620, 1000, 1900])
def test_sizes_and_long_names(make, width):
    def longer(cat) -> None:
        for key in (Q.CAT, Q.DOG):
            e = cat._journal_book.entries[key]
            cat._journal_book.entries[key] = replace(
                e, name="Extraordinarily" * 3 + " long name" * 9)
    p = make(change=longer, known={Q.CAT: (1, 5)})
    j = p._journal
    p.resize(width, 700)
    QApplication.processEvents()
    for page in ("home", "sword", "pets"):
        if page == "sword":
            go(p, "Sword")
        elif page == "pets":
            j.show_tab("knowledge")
            go(p, "Creatures")
            go(p, "Pets")
        j.grab()
        room = j._scroll.viewport().width()
        for b in j.board.cards:
            assert b.x() + b.width() <= max(room, b.width() + 250), page
        assert j.board.height() >= max(b.geometry().bottom()
                                       for b in j.board.cards)
    # a name that is cut off can be read with the mouse
    assert "long name" in j.board.cards[0].toolTip()


def test_more_cards_than_at_once(make, monkeypatch):
    from cdumm.gui.pages import journal_view
    monkeypatch.setattr(journal_view, "_MOST", 2)
    p = make(known={Q.RECIPE: (1, 5), Q.DISH: (1, 5), Q.COLOUR: (1, 5)})
    j = p._journal
    j.show_tab("knowledge")
    go(p, "Crafting Manuals")
    assert len(titles(p)) == 2 and "1 left" in j._more.text()
    click(j._more)
    assert len(titles(p)) == 3 and j._more.isHidden()
    assert j.board.cards[2].hasFocus()


# ── changing ───────────────────────────────────────────────────────────


def test_opening_and_making_ready(make):
    p = make()
    j = p._journal
    go(p, "Sword")
    assert "Tick \u201cShow what I haven't found\u201d" in panel(p)
    b, about = j._do[N.OPEN]
    assert b.text() == "Open" and "quest items" in about.text()
    assert "one player completed 8 sealed challenges" in panel(p)
    click(b)
    assert changes(p) == ["Sword, Trial 101: opened"]
    # what was opened is named
    assert titles(p)[0] == "Trial 101" and "Feat 1 of 101" in panel(p)
    assert j.board.cards[0].look.tag == "Opens when you save"
    click(j._do[N.READY][0])
    assert changes(p) == ["Sword, Trial 101: ready to finish"]
    assert j._do[N.READY][0].text() == "Don't make it ready"
    click(j._do[N.READY][0])
    assert not changes(p) and titles(p)[0] == "Not found yet"
    click(j._do[N.OPEN][0])
    click(p._save)
    wait(lambda: not p._tasks)
    assert "Saved in Slot 0" in p._said.text()
    ready(p)
    assert titles(p)[0] == "Trial 101" and not changes(p)
    assert "Open" in panel(p) and j._do[N.OPEN][0].isHidden()


def test_a_cresset_is_completed_and_its_puzzle_stays(make, sealed):
    p = make()
    j = p._journal
    go(p, "Secret Places")
    assert "Nobody has tried this with an Abyss Cresset" in panel(p)
    assert "Its puzzle stays unsolved in the world" in panel(p)
    b, about = j._do[N.END]
    assert "gives you the reward" in about.text()
    assert j._do[N.OPEN][0].isHidden() and j._do[N.READY][0].isHidden()
    click(b)
    assert changes(p) == ["Secret Places, Precipice: completed"]
    click(b)
    # and all of the card, with nothing to tick: that is what it is for
    j.go_back()
    assert foot(p, "Secret Places").do.text() == "Complete 1"
    click(foot(p, "Secret Places").do)
    said = sealed["said"][-1]
    assert "1 challenge will be completed" in said
    assert "stay unsolved in the world" in said
    assert "Nobody has tried it with Abyss Cressets yet" in said
    assert "8 sealed" not in said
    assert changes(p) == ["Challenges, Secret Places: 1 completed"]


def test_cressets_have_a_tick_of_their_own(make, monkeypatch):
    from cdumm.gui.pages.bulk_dialogs import SealedDialog
    said, tick = [], []

    def ask(box) -> bool:
        assert "1 Abyss Cresset (the puzzles stay unsolved" \
            in box._lit.text() and not box._lit.isChecked()
        box._lit.setChecked(bool(tick))
        said.append("\n".join(w.text() for w in box.findChildren(QLabel)))
        return True
    monkeypatch.setattr(SealedDialog, "exec", ask)
    p = make()
    j = p._journal
    assert "1 more about Abyss Cressets can be completed when you tick" \
        in j._all_text.text()
    click(j._all_do)
    assert changes(p) == ["Challenges: 5 completed"]
    assert "Cressets stay" not in said[-1]
    click(j._all_do)
    tick.append(True)
    click(j._all_do)
    assert changes(p) == ["Challenges: 6 completed"]
    assert "Abyss Cressets stay unsolved in the world" in said[-1]
    assert "Nobody has tried it with Abyss Cressets yet" in said[-1]


def test_the_button_says_what_happens(make, monkeypatch):
    """Those that aren't sealed are completed in either way."""
    from cdumm.gui.pages.bulk_dialogs import SealedDialog
    said = []

    def ask(box) -> bool:
        said.append(box.yesButton.text())
        box._ways[1].setChecked(True)
        said.append(box.yesButton.text())
        box._lit.setChecked(True)
        said.append(box.yesButton.text())
        return False
    monkeypatch.setattr(SealedDialog, "exec", ask)
    click(make()._journal._all_do)
    assert said == ["Complete them", "Make them ready", "Complete them"]


def test_why_one_cant_be_opened(make):
    p = make()
    j = p._journal
    go(p, "The Abyss")
    assert "Do it in the game." in panel(p)
    assert not j._untried.isVisibleTo(j)
    j.go_back()
    go(p, "Voyage")                         # the DLC's work like the others
    assert j._do[N.END][0].isVisibleTo(j)


@pytest.fixture
def sealed(monkeypatch):
    """Answers the question about many challenges; what it said."""
    from cdumm.gui.pages.bulk_dialogs import SealedDialog
    state = {"yes": True, "way": 0, "said": []}

    def ask(box) -> bool:
        box.show()
        QApplication.processEvents()
        box.hide()
        if box._ways:                       # none where nothing is sealed
            box._ways[state["way"]].setChecked(True)
        state["said"].append("\n".join(
            w.text() for w in box.findChildren(QLabel)))
        assert box.yesButton.isEnabled()
        return state["yes"]
    monkeypatch.setattr(SealedDialog, "exec", ask)
    return state


def test_completing_one(make):
    p = make()
    j = p._journal
    go(p, "Sword")
    b, about = j._do[N.END]
    assert b.text() == "Complete" and "when you load the save" in about.text()
    click(b)
    assert changes(p) == ["Sword, Trial 101: completed"]
    assert j.board.cards[0].look.tag == "Completed when you load it"
    assert "The game finishes it when you load the save" in panel(p)
    assert b.text() == "Don't complete it"
    click(b)
    assert not changes(p)


def test_completing_them_all(make, sealed):
    p = make()
    j = p._journal
    assert j._all_do.text() == "Complete all challenges"
    assert "5 challenges can be completed right now, for free" \
        in j._all_text.text()
    sealed["yes"] = False
    click(j._all_do)
    assert not changes(p)
    said = sealed["said"][0]
    assert "5 challenges will be completed." in said
    assert "The rewards need 5 slots of your bag" in said
    assert "1 the game hasn't made available yet" in said
    assert "2 challenges have to be done in the game: they change" in said
    assert "complete one challenge first" in said and "Trial" not in said
    sealed["yes"] = True
    click(j._all_do)
    assert changes(p) == ["Challenges: 5 completed"]
    assert j._all_do.text() == "Take it back"
    assert "load this save in the game" in p._said.text()
    go(p, "Sword")                          # each card has its own button
    # those that weren't found aren't named by it
    assert set(titles(p)) == {"Not found yet"} and "Trial" not in panel(p)
    assert "on this card" in j._all_title.text()
    assert "part of your changes" in j._all_text.text()
    assert not j._all_do.isVisible()
    click(j._do[N.END][0])                  # one of them taken out
    assert changes(p) == ["Challenges: 4 completed"]
    sealed["way"] = 1
    click(j._all_do)
    assert "1 challenge will be ready to finish" in sealed["said"][-1]
    assert "Challenges, Sword: 1 ready to finish" in changes(p)
    p.show_kind("money")
    p._go_to(f"{N.SEALED}0")
    assert j._crumb.isHidden() and j._all_do.hasFocus()
    p._undo(f"{N.SEALED}0|{N.ON}")
    assert changes(p) == ["Challenges, Sword: 1 ready to finish"]
    p._go_to(f"{N.SEALED}{Q.SWORD}")
    assert j._where.text() == "Sword" and j._all_do.hasFocus()
    click(j._all_do)
    assert not changes(p)
    j.go_back()
    go(p, "The Abyss")                      # none of its own can be done
    assert j._all_box.isVisible() and j._all_do.isHidden()
    assert j._all_title.text() == "Do these in the game"
    assert "change places in the world" in j._all_text.text()


def foot(p, title: str, nth: int = 0):
    """What is below a card: its button, and the words where it has none."""
    j = p._journal
    b = [b for b in j.board.cards if b.look.title == title][nth]
    f = j.board.feet[b]
    assert f.do.isHidden() or f.note.isHidden()
    return f


def test_a_button_below_every_card(make, sealed):
    p = make()
    j = p._journal
    f = foot(p, "Sword")
    assert f.do.isVisible() and f.do.text() == "Complete 4"
    assert f.do.accessibleName() == "Complete 4: Sword"
    assert f.do.y() >= f.card.geometry().bottom()
    # and where there is none, why
    for title, short, why in (
            ("The Abyss", "Do these in the game", "change places"),
            ("Later", "Not available yet", "hasn't made these available")):
        x = foot(p, title)
        assert x.do.isHidden() and x.note.text() == short
        assert why in x.note.toolTip()
        assert why in x.card.accessibleDescription()
    click(f.do)
    assert changes(p) == ["Challenges, Sword: 4 completed"]
    assert j._crumb.isHidden()              # the page is the same
    assert foot(p, "Sword").do.text() == "Take back"
    click(foot(p, "Sword").do)
    assert not changes(p)


def test_a_button_below_every_challenge(make):
    p = make(missions=Q.rows(_103=Q.ENDED))
    j = p._journal
    go(p, "Sword")
    first = foot(p, "Not found yet")
    assert first.do.text() == "Complete" and first.do.isVisible()
    done = foot(p, "Trial 103")
    assert done.do.isHidden() and done.note.isHidden()
    odd = foot(p, "Not found yet", 3)
    assert odd.do.isHidden() and odd.note.text() == "Can't be completed"
    assert "can't tell how the game opens" in odd.note.toolTip()
    click(first.do)                         # it is picked with it
    assert changes(p) == ["Sword, Trial 101: completed"]
    assert j._picked == ("tile", Q.ONE) and first.do.text() == "Take back"
    first.do.setFocus()
    QTest.keyClick(first.do, Qt.Key.Key_Space)
    assert not changes(p) and first.do.text() == "Complete"
    # one that was made ready is completed by it too
    j._edits.set(f"{N.READY}{Q.ONE}", True)
    j.changed.emit()
    click(first.do)
    assert changes(p) == ["Sword, Trial 101: completed"]
    j.show_tab("challenges")
    go(p, "The Abyss")
    x = foot(p, titles(p)[0])
    assert x.note.isVisible() and x.note.text() == "It changes the world"


def test_the_button_is_in_the_search_too(make):
    p = make(missions=Q.rows(_10200=Q.ENDED, _10201=Q.RUNS))
    p._journal._search.setText("trial 102")
    click(foot(p, "Trial 102").do)
    assert changes(p) == ["Sword, Trial 102: completed"]


def test_the_tab_key_comes_to_the_button_of_a_card(make):
    p = make()
    j = p._journal
    go(p, "Sword")
    cards, feet = j.board.cards, j.board.feet
    cards[1].setFocus()
    with_tab = [f.do for f in feet.values()
                if f.do.focusPolicy() & Qt.FocusPolicy.TabFocus]
    assert with_tab == [feet[cards[1]].do]
    QTest.keyClick(cards[1], Qt.Key.Key_Tab)
    assert feet[cards[1]].do.hasFocus()


def test_the_button_of_all_comes_first(make):
    p = make()
    j = p._journal
    p.resize(1000, 620)
    QApplication.processEvents()
    assert j._all_box.y() < j._about.y() < j.board.y()
    assert not j._all_do.visibleRegion().isEmpty()
    # and in the panel nothing stands between the name and the button
    go(p, "Sword")
    b = j._do[N.END][0]
    assert j._state.geometry().bottom() < b.y() < j._text.y()


def test_challenges_that_arent_sealed(make, monkeypatch):
    from cdumm.gui.pages.bulk_dialogs import SealedDialog
    book, said, tick = Q.book, [], []
    monkeypatch.setattr(Q, "book", lambda: Q.plain(book()))

    def ask(box) -> bool:
        if tick:
            box._also.setChecked(True)
        said.append("\n".join(w.text() for w in (
            *box.findChildren(QLabel),
            *([box._also] if box._also else []))))
        assert box.yesButton.isEnabled()
        return True
    monkeypatch.setattr(SealedDialog, "exec", ask)
    p = make()
    j = p._journal
    assert "4 more without a sealed artifact can be completed too" \
        in j._all_text.text()
    assert foot(p, "Games").do.text() == "Complete all 4"
    click(foot(p, "Games").do)              # a card of nothing else
    assert "4 challenges will be completed" in said[-1]
    assert "Nobody has tried it with challenges without a sealed" in said[-1]
    assert "ready" not in said[-1] and "8 sealed" not in said[-1]
    assert changes(p) == ["Challenges, Games: 4 completed"]
    click(foot(p, "Games").do)
    # with the sealed ones only when it is ticked
    click(j._all_do)
    assert "Also complete 4 challenges without" in said[-1]
    assert "8 sealed challenges" in said[-1]
    assert changes(p) == ["Challenges: 5 completed"]
    click(j._all_do)
    tick.append(True)
    click(j._all_do)
    assert "Nobody has tried it with challenges" in said[-1]
    assert changes(p) == ["Challenges: 9 completed"]
    click(j._all_do)
    go(p, "Games")
    assert j._all_do.text() == "Complete these"
    for key, about in ((Q.WIN, "It has no reward."),
                       (Q.STARS, "gives you the reward."),
                       (Q.PRIZE, "puts the reward in your bag.")):
        click(j.board.find("tile", key))
        assert about in j._do[N.END][1].text()
        assert j._do[N.READY][0].isHidden() and j._do[N.OPEN][0].isHidden()
        assert "Nobody has tried this change" in panel(p)
    click(j._do[N.END][0])
    assert changes(p) == [f"Games, Game {Q.PRIZE}: completed"]


def test_no_room_for_one_that_isnt_sealed(make, monkeypatch):
    """It can't be made ready either, and nobody is told that it can."""
    book = Q.book
    monkeypatch.setattr(Q, "book", lambda: Q.plain(book()))
    p = make()
    j = p._journal
    for key in (Q.WIN, Q.RACE, Q.STARS):
        j._edits.set(f"{N.END}{key}", True)
    for _i in range(j._edits._bag(False).room):
        p._doc.add(Y.AXE)
    j.changed.emit()
    x = foot(p, "Games")
    assert x.do.isHidden() and x.note.text() == "No room in your bag"
    assert "1 needs 1 more free slot in your bag for the rewards." \
        in x.note.toolTip()
    go(p, "Games")
    assert j._all_do.isHidden() and "ready" not in j._all_text.text()
    assert foot(p, f"Game {Q.PRIZE}").note.text() == "No room in your bag"


def test_the_reason_of_those_left_out(make, sealed):
    """With few numbers for items left, not all can be made ready."""
    p = make(counter=20, counter_items=[
        Y.item(Y.BRICK, n, 1, 20 + n) for n in range(1, 17)])
    sealed["way"] = 1
    click(p._journal._all_do)
    assert "3 challenges left out. This save has too few item numbers left" \
        in sealed["said"][0] and "quest" not in sealed["said"][0]
    assert changes(p) == ["Challenges: 2 ready to finish"]


def test_all_challenges_with_a_full_bag(make, sealed, monkeypatch):
    """They can't be completed, so making them ready is offered first."""
    from cdumm.gui.pages.bulk_dialogs import SealedDialog
    p = make()
    j, ways = p._journal, []
    for _i in range(j._edits._bag(False).room - 2):
        p._doc.add(Y.AXE)
    n = len(p._doc.changes())

    def ask(box) -> bool:
        ways.append(box.end)
        for c in reversed(box._ways):
            c.setChecked(True)
            sealed["said"].append("\n".join(
                w.text() for w in box.findChildren(QLabel)))
        ways.append(box.yesButton.isEnabled())
        box._ways[1].setChecked(True)
        return True
    monkeypatch.setattr(SealedDialog, "exec", ask)
    j.refresh()
    assert "2 challenges can be completed right now" in j._all_text.text()
    assert "3 more need 3 more free slots in your bag" in j._all_text.text()
    click(j._all_do)                        # there is room for two
    assert ways == [True, True]
    assert "3 challenges left out, because your bag has no room" \
        in sealed["said"][-1] and "that needs no room" in sealed["said"][-1]
    assert len(p._doc.changes()) == n + 1
    click(j._all_do)
    for _i in range(2):
        p._doc.add(Y.AXE)
    j.refresh()
    assert j._all_do.text() == "Make all ready"
    assert "None can be completed now. 5 need 5 more free slots" \
        in j._all_text.text()
    click(j._all_do)                        # and now for none
    assert ways[2:] == [False, False]
    assert "CDUMM can only make them ready now. To complete them, first " \
        "make 5 more slots" in sealed["said"][-1]
    assert "Challenges: 5 ready to finish" in changes(p)
    assert j._all_text.text() == (
        "5 ready to finish when you save. Then use each sealed artifact in "
        "the game.")
    assert "use the sealed artifacts" in p._said.text()


def test_the_button_of_a_card_in_a_low_window(make):
    p = make()
    j = p._journal
    p.resize(1000, 560)
    QApplication.processEvents()
    go(p, "Sword")
    QApplication.processEvents()
    assert j._scroll.verticalScrollBar().value() == 0
    assert not j._all_do.visibleRegion().isEmpty()


def test_undo_from_the_list_and_going_there(make):
    p = make()
    j = p._journal
    e = j._edits
    e.set(f"{N.READY}{Q.TWO}", True)
    e.set(f"{N.KNOW}{Q.CAT}", True)
    e.set(N.CATCH_UP, True)
    j.changed.emit()
    p.show_kind("money")
    p._go_to(f"{N.READY}{Q.TWO}")
    assert j._picked == ("tile", Q.TWO)
    assert j.board.find("tile", Q.TWO).hasFocus()
    p._go_to(f"{N.KNOW}{Q.CAT}")
    assert titles(p) == ["Lynx"]
    assert j._where.text() == "Creatures  \u203a  Pets"
    p._undo(f"{N.KNOW}{Q.CAT}|{N.ON}")
    assert not titles(p) and not j._panel.isVisible()
    p._go_to(N.CATCH_UP)
    assert j._where.text() == "The Abyss" and j._box_do.hasFocus()
    click(j._box_do)
    assert changes(p) == ["Sword, Trial 102: ready to finish"]


@pytest.fixture
def asked(monkeypatch):
    """What the page asks, and what is answered."""
    from cdumm.gui.pages.journal_view import JournalView
    state = {"yes": True, "asked": []}

    def ask(_self, *words: str) -> bool:
        state["asked"].append(words)
        return state["yes"]
    monkeypatch.setattr(JournalView, "_ask", ask)
    return state


def test_everything_at_once(make, asked):
    p = make()
    j = p._journal
    j.show_tab("knowledge")
    assert j._box_title.text() == "8 entries CDUMM can unlock"
    assert j._box_do.text() == "Unlock everything"
    asked["yes"] = False
    click(j._box_do)
    assert not changes(p)
    title, text, yes = asked["asked"][0]
    assert (title, yes) == ("Unlock everything?", "Unlock 8 entries")
    assert "This unlocks 8 entries. You will see names and pictures from " \
        "later in the story." in text
    assert "Nobody has tried this change" in text
    asked["yes"] = True
    j._box_do.setFocus()
    QTest.keyClick(j._box_do, Qt.Key.Key_Space)
    assert changes(p) == ["Knowledge: 8 unlocked at once"]
    assert j._box_title.text() == "8 entries unlocked when you save"
    assert j._box_text.text() == (
        "Left alone: 1 that a quest or challenge waits for.")
    assert titles(p) == ["Creatures", "Crafting Manuals", "Quests"]
    p._go_to(N.ALL)
    assert j._tab == "knowledge" and not j._path
    click(j._box_do)                                # Take it back
    assert not changes(p) and len(asked["asked"]) == 2
    assert j._box_do.text() == "Unlock everything"


def test_the_question(make, monkeypatch):
    from cdumm.gui.pages import journal_view as V
    seen = []

    def shown(box) -> int:
        seen.append((box.titleLabel.text(), box.yesButton.text(),
                     box.cancelButton.text()))
        return 0
    monkeypatch.setattr(V.MessageBox, "exec", shown)
    p = make(tab="knowledge")
    click(p._journal._box_do)
    assert seen == [("Unlock everything?", "Unlock 8 entries", "Go back")]
    assert not changes(p)


def test_adding_knowledge(make, asked):
    p = make()
    j = p._journal
    j.show_tab("knowledge")
    go(p, "Not found yet")                          # Creatures
    assert j._box_title.text() == \
        "3 entries CDUMM can unlock in this group"
    click(j._box_do)
    assert asked["asked"][0][0] == "Unlock this whole group?"
    assert "Some challenges count" in asked["asked"][0][1]
    assert titles(p) == ["Pets", "Whale"] and len(changes(p)) == 3
    assert j._much.text() == "3 of 3 known"
    assert j._box_do.text() == "Take it back"
    go(p, "Whale")
    b = j._do[N.KNOW][0]
    assert b.text() == "Take it back"
    click(b)
    assert titles(p) == ["Pets"] and len(changes(p)) == 2
    j._switch.setChecked(True)
    assert titles(p) == ["Pets", "Whale"]
    go(p, "Whale")
    assert b.text() == "Unlock"
    click(b)
    assert len(changes(p)) == 3


def test_an_entry_that_brings_another(make):
    p = make()
    j = p._journal
    j._switch.setChecked(True)
    j.show_tab("knowledge")
    go(p, "Crafting Manuals")
    go(p, "Stew Manual")
    assert "Comes with Stew. Books and recipes for what" in panel(p)
    click(j._do[N.KNOW][0])
    assert changes(p) == ["Knowledge: Stew unlocked",
                          "Knowledge: Stew Manual unlocked"]
    go(p, "Trade Permit")
    assert j._do[N.KNOW][0].text() == "Unlock"


def test_what_belongs_to_another_part(make):
    def with_a_nexus(cat) -> None:
        b = cat._journal_book
        b.entries[P.OPEN] = J.Entry(P.OPEN, "A Nexus", group=Q.PETS,
                                    kind=J.NEXUS)
        b.groups[Q.PETS] = replace(b.groups[Q.PETS], entries=(P.OPEN,))
    p = make(change=with_a_nexus)
    j = p._journal
    j._switch.setChecked(True)
    j._search.setText("nexus")
    j.show_tab("knowledge")
    j._search.setText("nexus")
    b = j._do[""][0]
    assert "You open it in the Map part" in panel(p)
    click(b)
    ready(p)
    assert p._kind == "map"
    assert p._map.canvas.selected.place.point.know == P.OPEN


# ── The Abyss, after nexuses were opened ───────────────────────────────


def test_the_map_leads_to_the_journal(make):
    p = make("map", known={1: (1, 5)})
    assert p._map._abyss.isHidden() and p._doc.journal is None
    p._map._set(SKY, True)
    assert not p._map._abyss.isHidden()
    assert "may still wait" in p._map._abyss_text.text()
    click(p._map._abyss.findChild(QPushButton))
    ready(p)
    j = p._journal
    assert p._kind == "journal" and j._where.text() == "The Abyss"
    assert j._box_do.hasFocus() and "(1)" in j._box_text.text()
    click(j._box_do)
    assert changes(p)[-1] == "The Abyss: 1 step ticked"
    assert "Catches up when you save" in [
        b.look.tag for b in j.board.cards]
    click(p._kind_buttons["map"])
    ready(p)
    assert "catch up when you save" in p._map._abyss_text.text()
    click(p._save)
    wait(lambda: not p._tasks)
    ready(p)
    assert p._map._abyss.isHidden()                 # nothing waits


def test_a_ticked_step_shows_on_a_locked_challenge(make):
    # the game leaves such a tile hidden, and so does CDUMM
    p = make(missions=Q.rows(_11200={"_uiState": 0}, _11201={"_uiState": 0},
                             _11202={"_uiState": 0}))
    j = p._journal
    assert "still look locked until you play them" in j._box_text.text()
    click(j._box_do)
    assert "still look locked until you play them" in j._box_text.text()
    j._on_card("card", Q.ABYSS)
    click(j.board.find("tile", Q.SECOND))
    assert "Locked, 1 of 3 steps done" in panel(p)
    click(p._save)
    wait(lambda: not p._tasks)
    ready(p)
    assert "Locked, 1 of 3 steps done" in panel(p)
    click(j.board.find("tile", Q.FIRST))
    assert "steps done" not in panel(p)


def test_no_part_makes_the_window_wider(make):
    """Two parts beside each other, even for a moment, would."""
    p = make()
    def alone(kind: str) -> int:
        p.show_kind(kind)
        ready(p)
        QApplication.processEvents()
        p.resize(300, 720)
        return p.width()
    needs = dict.fromkeys(p._kind_buttons, 0)
    for a in needs:                 # labels that wrap only say what they need
        for b in needs:             # once they were seen a few times
            needs[a] = max(needs[a], alone(a))
            p.show_kind(b)
            QApplication.processEvents()
    for a, wide in needs.items():
        for b, other in needs.items():
            alone(a)
            p.show_kind(b)
            QApplication.processEvents()
            assert p.width() <= max(wide, other), (a, b)


def test_the_map_still_says_so_after_saving(make):
    p = make("map", known={1: (1, 5)})
    p._map._set(SKY, True)
    click(p._save)
    wait(lambda: not p._tasks)
    ready(p)
    assert not changes(p) and not p._map._abyss.isHidden()
    click(p._map._abyss.findChild(QPushButton))
    ready(p)
    click(p._journal._box_do)
    assert changes(p) == ["The Abyss: 1 step ticked"]


def test_nothing_to_catch_up_is_said(make):
    p = make("map", known={1: (1, 5)}, missions={})
    p._map._set(SKY, True)
    click(p._map._abyss.findChild(QPushButton))
    ready(p)
    assert "No challenge of The Abyss waits" in p._said.text()


# ── when something is missing ──────────────────────────────────────────


def test_without_the_games_tables(make):
    p = make(change=lambda cat: setattr(cat, "_journal_book", None))
    assert "couldn't read the Journal" in p._journal._wait_text.text()
    assert p._journal._pages.currentIndex() == 0


@pytest.mark.parametrize("gone, tab", [
    ("base", "knowledge"), ("entries", "challenges")])
def test_one_half_without_the_other(make, gone, tab):
    def drop(cat) -> None:
        setattr(cat._journal_book, gone, None)
        if gone == "base":
            cat._journal_book.with_dlc = None
        else:
            cat._journal_book.groups, cat._journal_book.tops = {}, ()
    p = make(change=drop, tab=None)
    assert p._journal._tab == "main"
    p._journal.show_tab(tab)
    assert p._journal._tab == tab and titles(p)
    assert [t for t, b in p._journal._tabs.items() if b.isEnabled()
            ] == ["main", "faction", tab, "alerts"]


def test_a_save_that_keeps_it_otherwise(make):
    types = [(n, [f for f in fields if f[0] != "_usedTagList"])
             for n, fields in Q.TYPES]
    p = make(types=types, missions={
        k: {f: v for f, v in r.items() if f != "_usedTagList"}
        for k, r in Q.rows().items()})
    assert "doesn't know the way this save" in p._journal._about.text()


def test_with_pictures(make):
    """Painted with the game's own art, or any of it that is there."""
    from cdumm.gui.pages import journal_board as B
    p = make(missions=Q.rows(_103=Q.ENDED, _10200=Q.ENDED))
    j = p._journal
    im = QImage(40, 60, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(0x80ff0000)
    j._art.pictures |= {n: im for n in (*B.FIXED, "trial", "know", "icon",
                                        "cat", "card")}
    j._switch.setChecked(True)
    assert all_of_it(p)
    j.board.renew()
    assert not j.grab().isNull()


def test_closing_while_it_reads(make, monkeypatch):
    import threading
    gate, real = threading.Event(), J.load_journal

    def slow(catalog, cancelled):
        while not gate.is_set() and not cancelled():
            time.sleep(.01)
        return real(catalog, cancelled)
    monkeypatch.setattr(J, "load_journal", slow)
    p = make("money")
    click(p._kind_buttons["journal"])
    assert "about 15 seconds the first time" in p._journal._wait_text.text()
    assert p._journal.loading is not None
    assert p.stop()
