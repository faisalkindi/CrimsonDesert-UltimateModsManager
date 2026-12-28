"""The Private Storage on the Save Editor page: its list, adding to it,
moving things there, and what the page says before the bag makes room for
rewards. On made-up saves, headless (offscreen); the engine has its own tests
in ``test_save_storage``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QLabel, QPushButton

from cdumm.engine import save_journal as N
from cdumm.engine import save_storage as R
from cdumm.gui.pages import bulk_dialogs as B
from cdumm.gui.pages import quest_dialogs as D
from cdumm.gui.pages.mod_maker_widgets import breakable
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_journal_view import (  # noqa: F401 - fixtures
    _qapp,
    changes,
    click,
    go,
    make,
    wait,
)
from tests.test_quest_view import opened, seen
from tests.test_save_editor_page import pick_row, with_picker
from tests.test_save_storage import (  # noqa: F401 - a fixture
    FULL,
    MASK,
    no_conditions,
    with_chest,
)

pytestmark = pytest.mark.save_editor

BREADS = Y.item(Y.BREAD, 901, 5, 2)
MOVES = "CDUMM moves 1 thing from your bag to Private Storage, and the " \
        "rewards then go in your bag."


@pytest.fixture
def dialogs(monkeypatch):
    """Answers the dialogs like a player who reads them: ``do(box)`` looks at
    one and returns whether it is accepted. Gives what each said."""
    said: list[str] = []

    def use(do=lambda _box: True) -> list[str]:
        def exec_(box) -> int:
            box.show()
            if isinstance(box, D.AllDialog):
                wait(lambda: box._got)
            yes = do(box)
            said.append(f"{box.accessibleName()}\n{seen(box)}")
            box.done(int(yes))
            return int(yes)
        for d in (D.FinishDialog, D.AllDialog, B.SealedDialog, B.RoomDialog):
            monkeypatch.setattr(d, "exec", exec_)
        return said
    return use


def storage(p) -> None:
    click(p._kind_buttons["bag"])
    click(p._place_buttons["storage"])


def rows(p) -> dict[str, str]:
    """What is on the list -> its tag."""
    assert p._list.entries.rowCount() == len(p._entries()[p._kind])
    return {e.title: e.tag for e in p._entries()[p._kind]}


def choose(p, title: str) -> None:
    row = next(e.key for e in p._entries()[p._kind] if e.title == title)
    p._list.setCurrentIndex(p._list.entries.index_of(row))


def about(p) -> str:
    """The line below the name of what is chosen."""
    text = p._model().internal
    assert breakable(text) in {
        x.text() for x in p._editor.findChildren(QLabel)}
    return text


def test_no_storage_yet(make):  # noqa: F811
    p = make("bag")
    assert p._add.isVisible() and p._room.text() == (
        "Things in the bag: 13, slots: 50. "
        "The game counts large stacks as several slots.")
    storage(p)
    assert p._room.text() == R.NONE_YET
    assert not rows(p) and p._found.isHidden()
    assert p._add.isHidden() and p._move.isHidden()
    click(p._place_buttons["bag"])
    choose(p, "Long Hair Hide")
    click(p._move)
    assert p._said.text() == R.NONE_YET and not changes(p)


def test_look_search_and_change(make):  # noqa: F811
    p = make("bag", **with_chest(BREADS, MASK, more=(Y.camp(lv0=1, lv2=1),)))
    choose(p, "Long Hair Hide")
    storage(p)
    # the storage is the bag's second list
    assert p._kind_buttons["bag"].isChecked()
    assert p._place_buttons["storage"].text() == "Private Storage (2)"
    assert p._room.text().startswith("2 of 440 slots used.")
    assert set(rows(p)) == {"Bread", "Ringing Shield"}
    assert p._model() is None               # the bag's choice is the bag's
    choose(p, "Bread")
    assert about(p) == "In your Private Storage" and p._move.isHidden()
    p._doc.set(p._card(), "count", 60)
    p._after_edit()
    assert changes(p) == ["Bread, in Private Storage: count 5 \u2192 60"]
    p._search.setText("hide")
    assert not rows(p)
    assert p._found.text() == "Nothing here has that name. Your bag has 1."
    p._go_to("store/0")
    assert p._kind == "storage" and p._model().title == "Bread"
    p._search.setText("ringing")
    click(p._place_buttons["bag"])
    assert p._found.text() == \
        "Nothing here has that name. Private Storage has 1."
    p._search.clear()
    assert p._model().title == "Long Hair Hide"


def test_add_to_it(make):  # noqa: F811
    p = make("bag", **with_chest(BREADS))
    storage(p)

    def take(box) -> None:
        text = seen(box)
        assert "It goes in the Private Storage of this save." in text
        pick_row(box, Y.AXE)
        click(box.yesButton)
    with_picker(p, take, "storage")
    assert "It goes in your Private Storage when you save." in p._said.text()
    assert p._kind == "storage" and rows(p)["Old Axe"] == "Added"
    assert about(p) == "New in your Private Storage once you save"
    assert p._room.text().startswith("2 of 240 slots used.")
    # the same item is still chosen once it is saved
    click(p._save)
    wait(lambda: not p._tasks)
    assert p._kind == "storage" and p._model().title == "Old Axe"
    assert p._card() == "store/0" and not changes(p)
    p._doc.add(Y.AXE, place=R.STORAGE)
    p._after_edit()
    p._go_to("new/1")
    p._undo("new/1|added")
    assert p._model() is None               # it is gone


def test_move_and_back(make):  # noqa: F811
    p = make("bag", **with_chest(BREADS))
    assert not p._move.isEnabled()
    choose(p, "Long Hair Hide")
    click(p._move)
    assert "goes to your Private Storage" in p._said.text()
    assert "Long Hair Hide" not in rows(p) and p._model() is None
    assert changes(p) == ["Long Hair Hide: moved to Private Storage"]
    p._go_to("bag/3")
    assert p._kind == "storage" and rows(p) == {
        "Bread": "", "Long Hair Hide": "Moved"}
    assert about(p) == "Moves to your Private Storage once you save"
    assert p._move.text() == "Move back to the bag"
    click(p._move)
    assert not changes(p) and "stays in your bag" in p._said.text()
    p._go_to("bag/3")
    assert p._kind == "bag" and p._move.text() == "Move to storage"
    click(p._move)
    p._go_to("bag/3")
    click(p._save)
    wait(lambda: not p._tasks)
    assert p._model().title == "Long Hair Hide" and p._kind == "storage"
    assert p._move.isHidden()


def test_a_move_that_cant_go_back(make):  # noqa: F811
    p = make("bag", **with_chest(MASK), counter_items=FULL)
    p._doc.move("bag/20")
    axe = p._doc.add(Y.AXE)
    p._after_edit()
    p._undo("bag/20|moved")
    assert "Old Axe is new and now in its old slot" in p._said.text()
    assert len(changes(p)) == 2 and p._doc.item(axe)


def test_a_quest_asks_before_things_move(make, dialogs):  # noqa: F811
    said = dialogs()
    p, q = opened(make, **with_chest(MASK), counter_items=FULL)
    click(q.finish)
    (text,) = said
    for part in ("The rewards need 1 slot. Your bag has 0. " + MOVES,
                 "This moves: Sydmon Sword.", "It stays as it is",
                 "Nobody has tried this in the game yet",
                 "The game may put some of the rewards in Private Storage"):
        assert part in text, part
    assert changes(p)[-1] == (
        "1 thing from your bag moved to Private Storage, to make room for "
        "rewards")
    # it has no Undo of its own, and shows what moves
    p._show_changes(True)
    line = p._lines.itemAt(p._lines.count() - 1).widget()
    assert line.undo.isHidden()
    click(line.go)
    assert p._kind == "bag"
    assert [e.key for e in p._entries()["bag"] if e.tag == "Moves"] == [2]
    p._go_to("bag/2")
    assert about(p).endswith("to make room for rewards")
    p._undo(p._doc.changes()[0].id)
    assert about(p) == "In your bag"
    assert not changes(p) and "undone too" not in p._said.text()


def test_all_quests_show_what_moves(make, dialogs):  # noqa: F811
    asked = []

    def look(box) -> bool:
        box._main.setChecked(True)
        b = box._moves_button
        if b is not None:
            assert b.text() == "Show what moves"
            click(b)
            assert box._moves_button.text() == "Hide what moves"
        asked.append(box.got.space.moves)
        return True
    said = dialogs(look)
    p, q = opened(make, **with_chest(MASK), counter_items=FULL)
    click(q.all)
    (n,), (text,) = asked, said
    assert n > 1 and f"CDUMM moves {n:,} things from your bag" in text
    moved = [it.title for it in p._doc.making_room()]
    assert len(moved) == n and all(t in text for t in moved)


def test_with_room_nothing_is_said(make, dialogs):  # noqa: F811
    said = dialogs()
    p, q = opened(make, **with_chest(MASK))
    click(q.finish)
    assert "Private Storage" not in said[0] and len(changes(p)) == 1


@pytest.mark.parametrize("yes", [True, False])
def test_one_challenge_asks_too(make, dialogs, yes):  # noqa: F811
    said = dialogs(lambda _box: yes)
    p = make(**with_chest(MASK), counter_items=FULL)
    j = p._journal
    j._on_act("tile", Q.ONE)
    (text,) = said
    assert MOVES in text and "This moves: Sydmon Sword." in text
    assert text.startswith("Complete ")
    assert len(changes(p)) == 2 * yes
    if yes:                                 # to take it back needs no question
        j._on_act("tile", Q.ONE)
        assert not changes(p) and len(said) == 1


def test_the_panels_button_asks_the_same(make, dialogs):  # noqa: F811
    answer = [False]
    said = dialogs(lambda _box: answer[0])
    p = make(**with_chest(MASK), counter_items=FULL)
    j = p._journal
    go(p, p._doc.journal.card_of[Q.ONE].title)
    click(j.board.find("tile", Q.ONE))
    b = j._do[N.END][0]
    click(b)
    assert len(said) == 1 and "This moves: Sydmon Sword." in said[0]
    assert not changes(p)
    answer[0] = True
    click(b)
    assert len(said) == 2 and len(changes(p)) == 2
    click(b)                                # to take it back asks nothing
    assert not changes(p) and len(said) == 2


def test_the_list_says_what_more_comes(make, dialogs):  # noqa: F811
    dialogs()
    p = make(**with_chest(MASK), counter_items=FULL)
    p._journal._on_act("tile", Q.ONE)
    storage(p)
    assert p._room.text().startswith(
        "1 of 240 slots used. 1 more thing moves here when you save, to make "
        "room for rewards")
    p._undo(p._doc.changes()[0].id)
    assert "when you save" not in p._room.text()


def test_all_challenges_say_it(make, dialogs):  # noqa: F811
    said = dialogs()
    p = make(**with_chest(MASK), counter_items=FULL)
    p._journal._complete_card(0)
    n = len(p._doc.making_room())
    assert n > 1 and f"CDUMM moves {n:,} things from your bag" in said[0]


def test_everything_says_it(make):  # noqa: F811
    from cdumm.engine import save_everything as E
    from cdumm.gui.pages.everything_view import EverythingDialog, steps_for
    p = make(**with_chest(MASK), counter_items=FULL)
    got = E.look(p._doc.twin(), E.Ways())
    n = got.space.moves
    assert n == len(got.moved) > 1
    assert f"CDUMM moves {n:,} things from your bag to Private Storage" \
        in steps_for(got, str)[0]
    box = EverythingDialog(got, lambda _w: None, "", p.window())
    box.show()
    try:
        text = seen(box)
        assert f"CDUMM moves {n:,} things from your bag" in text
        assert text.count("The rewards need") == 1
        assert box.findChildren(QPushButton)
    finally:
        box.done(0)
        box.deleteLater()
