"""The size of the bag on the Save Editor page: its line and button by the
list, the question with a number and Max, and the mod that goes with more than
240 slots. On made-up saves, headless (offscreen); the engine has its own
tests in ``test_save_bag``.
"""
from __future__ import annotations

import re
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from cdumm.engine import save_bag as B
from cdumm.engine.mod_maker_data import MakerError
from cdumm.gui.pages import bag_dialog as V
from cdumm.gui.pages import save_editor_page as P
from tests import save_editor_synthetic as Y
from tests.test_journal_view import (  # noqa: F401 - fixtures
    _qapp,
    changes,
    click,
    make,
    wait,
)
from tests.test_save_storage import with_chest

pytestmark = pytest.mark.save_editor

#: what is in the bag, when some of its stacks are too big
STACKS = ("{} of {} slots used. "
          "The game counts large stacks as several slots.")

SIZE = "Change bag size\u2026"


def words(w) -> str:
    return "\n".join(x.text() for x in w.findChildren(QLabel)
                     if x.isVisibleTo(w))


@pytest.fixture
def ask(monkeypatch):
    """Answers the question: ``do(box)`` uses it and says whether it is
    accepted. Gives what each said then."""
    said: list[str] = []

    def use(do) -> list[str]:
        def exec_(box) -> int:
            box.show()
            yes = bool(do(box))
            said.append(words(box))
            if yes:
                assert box.yesButton.isEnabled() and box.validate()
            box.done(int(yes))
            return int(yes)
        monkeypatch.setattr(V.BagDialog, "exec", exec_)
        return said
    return use


@pytest.fixture
def mods(monkeypatch, tmp_path):
    """CDUMM's list of mods, made up: what is asked of it, and its answer."""
    got = SimpleNamespace(asked=[], answer=B.BagMod("Bigger bag", False, True),
                          thread=None)

    def worker(game, *, db_path, deltas_dir):
        got.asked.append((game, db_path, deltas_dir))
        got.thread = threading.current_thread()
        if isinstance(got.answer, Exception):
            raise got.answer
        return got.answer
    monkeypatch.setattr(B, "make_mod_in_worker", worker)
    monkeypatch.setattr(P, "install_blocker", lambda _g: None)

    def on(p):
        got.signals = []
        p.mods = lambda: (tmp_path / "db", tmp_path / "deltas")
        p.making.connect(lambda on: got.signals.append(on))
        p.mod_made.connect(lambda: got.signals.append("made"))
        p.open_mods.connect(lambda: got.signals.append("open"))
        return p
    got.on = on
    return got


def typed(text: str):
    def do(box) -> bool:
        edit = box.field.edit
        edit.selectAll()
        QTest.keyClicks(edit, text)
        return True
    return do


def test_a_number_up_to_240(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))
    assert p._room.text() == STACKS.format(23, 50)
    assert p._size.isVisible() and p._size.text() == SIZE
    said = ask(typed("120"))
    click(p._size)
    assert "needs no mod" in said[0] and "Bigger bag" not in said[0]
    assert "when you use them later, up to 240" in said[0]
    assert "nobody has tried this" in said[0]
    assert changes(p) == ["Bag: 50 \u2192 120 slots"]
    assert p._room.text() == \
        STACKS.format(23, 50) + " 120 slots once you save."
    assert "120 slots are in your changes" in p._said.text()
    # undone like every other change
    p._undo(p._doc.changes()[0].id)
    assert not changes(p) and p._room.text() == STACKS.format(23, 50)
    assert not mods.asked and not mods.signals


def test_max_goes_to_240_first(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))
    seen = []

    def do(box) -> bool:
        for _i in range(2):
            seen.append(box.most.text())
            click(box.most)
            seen.append(box.slots)
        assert not box.most.isEnabled()
        return False
    said = ask(do)
    click(p._size)
    assert seen == ["Max (240)", 240, "Max (1,000)", 1000]
    for part in ("two things that belong together", "Bigger bag",
                 "Turn it on there and click Apply before you load",
                 "should make the bag 240 slots again, and probably saves",
                 "most new things won't fit", "take them out before",
                 "stays in your PAZ Mods tab if you undo",
                 "add none any more", "one you use may be gone for nothing",
                 "only puts things in the first 240",
                 "nobody has tried this in the running game"):
        assert part in said[0]
    assert not changes(p) and not mods.asked


def test_more_brings_the_mod(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))
    ask(typed("600"))
    click(p._size)
    wait(lambda: not p._tasks)
    assert len(mods.asked) == 1 and mods.signals == [True, False, "made"]
    assert mods.thread is not threading.main_thread()
    assert changes(p) == [("Bag: 50 \u2192 600 slots (more than 240 needs a "
                          "mod like Bigger bag)")]
    assert "is in your PAZ Mods tab. Turn it on there and click Apply before " \
           "you load" in p._said.text()
    assert p._said_button.text() == "Go to Mods"
    click(p._said_button)
    assert mods.signals[-1] == "open"
    click(p._save)
    wait(lambda: not p._tasks)
    assert "Before you load it, the mod Bigger bag has to be on in your " \
           "PAZ Mods tab. If you haven't yet, click Apply" in p._said.text()
    assert p._kind == "bag" and p._room.text().startswith(
        STACKS.format(23, 600) + " The game only gives more than 240 while a mod "
        "like Bigger bag is on, and CDUMM only puts things in the first 240.")


def test_a_mod_that_is_there_and_on(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))
    mods.answer = B.BagMod("My bag", True)
    ask(typed("300"))
    click(p._size)
    wait(lambda: not p._tasks)
    assert mods.signals == [True, False]
    assert "The mod My bag is in your PAZ Mods tab and turned on" in p._said.text()
    click(p._save)
    wait(lambda: not p._tasks)
    assert "the mod My bag has to be on" in p._said.text()
    assert "Bigger bag" not in p._said.text()


def test_nothing_is_cut_in_a_low_window(make, ask, mods):  # noqa: F811
    """The text by the list keeps its start, and the rest can be scrolled
    to; with room there is nothing to scroll."""
    p = mods.on(make("bag", counter_items=[Y.item(Y.GEM, 400, 1, 299)]))
    ask(typed("600"))
    click(p._size)
    wait(lambda: not p._tasks)
    room, text = p._room, p._room._label
    p.resize(1230, 900)
    wait(lambda: room.height() == text.heightForWidth(text.width()))
    assert not room.verticalScrollBar().maximum()
    p.resize(940, 560)
    p._show_changes(True)
    # whatever font there is, this is too much for the room
    room.setText(" ".join([text.text()] * 6))
    bar = room.verticalScrollBar()
    wait(lambda: bar.maximum() > 0
         and text.height() >= text.heightForWidth(text.width()))
    assert not bar.value() and text.y() == 0
    assert room.height() >= 2 * text.fontMetrics().lineSpacing()
    assert bar.maximum() + room.viewport().height() >= text.height()


@pytest.mark.parametrize(("error", "text"), [
    (MakerError("No mod today."), "No mod today."),
    (OSError("D:/somewhere"), "the size of your bag stays as it was")])
def test_without_the_mod_the_size_stays(make, ask, mods, error, text):  # noqa: F811
    p = mods.on(make("bag"))
    mods.answer = error
    ask(typed("300"))
    click(p._size)
    wait(lambda: not p._tasks)
    assert text in p._said.text() and "somewhere" not in p._said.text()
    assert not changes(p) and mods.signals == [True, False]
    assert not p._save.isEnabled()


@pytest.mark.parametrize("why", ["folder", "mac", "busy"])
def test_when_no_mod_can_be_added(make, ask, mods, why, monkeypatch):  # noqa: F811
    p = make("bag")
    if why != "folder":
        mods.on(p)
    if why == "mac":
        monkeypatch.setattr(P, "install_blocker", lambda _g: "no")
    if why == "busy":
        p.busy = lambda: "Something else is going on."

    def do(box) -> bool:
        click(box.most)
        assert box.yesButton.isEnabled()        # 240 needs none
        click(box.most)
        assert not box.yesButton.isEnabled() and not box.validate()
        return False
    said = ask(do)
    click(p._size)
    assert {"folder": "in Settings first", "mac": "on a Mac yet",
            "busy": "Something else"}[why] in said[0]


def test_a_number_that_isnt_taken(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))

    def do(box) -> bool:
        typed("20")(box)
        assert box.field.bad and not box.yesButton.isEnabled()
        assert not box.validate()
        # the message below the number doesn't move the button
        assert box.field.message.isVisible()
        assert box.most.geometry().center().y() == \
            box.field.edit.geometry().center().y()
        click(box.most)                     # Max clears it
        assert not box.field.bad and box.slots == 240
        assert box.field.edit.text() == "240"
        return True
    ask(do)
    click(p._size)
    assert changes(p) == ["Bag: 50 \u2192 240 slots"]


def test_things_past_the_games_slots_are_told(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag", counter_items=[Y.item(Y.GEM, 400, 1, 299)]))
    assert p._room.text() == (
        STACKS.format(24, 50) + " 1 thing is past those. Most new things won't "
        "fit before fewer than 50 slots are used.")
    seen = []

    def do(box) -> bool:
        seen.append((box.slots, box.most.text()))
        return True
    ask(do)
    click(p._size)
    wait(lambda: not p._tasks)
    assert seen == [(300, "Max (1,000)")] and p._doc.bag_next == 300
    assert "Take it out in the game before you turn such a mod off" in \
        p._room.text()


def test_more_things_than_slots(make):  # noqa: F811
    p = make("bag", counter_items=[Y.item(Y.GEM, 400 + i, 1, 240 + i)
                                   for i in range(40)])
    assert p._doc.bag_used > p._doc.bag_size
    assert p._doc.bag_past == 40
    # it says once that nothing new fits
    assert re.fullmatch(
        r"63 slots are taken, but the bag only has 50\. The game counts large "
        r"stacks as several slots\. These take the most: .+ \(\d+\)\. In the "
        r"game you can't pick up new items until enough slots are free\.",
        p._room.text())


def test_backpacks_between_need_the_mod(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))
    said = ask(lambda box: typed("600")(box) and False)
    click(p._size)
    assert "up to 1,000, but only while the mod is on" in said[0]


@pytest.mark.parametrize("how", ["undo", "discard", "smaller", "as it was"])
def test_the_mod_that_is_left_is_told(make, ask, mods, how):  # noqa: F811
    left = "The mod My bag is still in your PAZ Mods tab."
    p = mods.on(make("bag"))
    mods.answer = B.BagMod("My bag", False)
    ask(typed("600"))
    click(p._size)
    wait(lambda: not p._tasks)
    assert left not in p._said.text()
    if how == "undo":
        p._undo(p._doc.changes()[0].id)
    elif how == "discard":
        p.discard()
    else:
        ask(typed("120" if how == "smaller" else "50"))
        click(p._size)
    assert left in p._said.text() and p._said_row.isVisibleTo(p)
    assert bool(changes(p)) == (how == "smaller")
    if how == "discard":                    # and it is needed again
        p._bring_back()
        assert p._doc.bag_needs_mod and left not in p._said.text()
        return
    # a size that never needed the mod says nothing of it
    ask(typed("130"))
    click(p._size)
    p._undo(p._doc.changes()[0].id)
    assert left not in p._said.text()


def test_the_change_leads_to_the_bag(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag", **with_chest()))
    ask(typed("100"))
    click(p._size)
    click(p._place_buttons["storage"])
    assert p._size.text() != SIZE           # the storage has its own
    p._go_to(p._doc.changes()[0].card)
    assert p._kind == "bag" and p._size.text() == SIZE


def test_the_window_holds_other_work_back():
    from cdumm.gui.fluent_window import CdummWindow
    page = object()
    w = SimpleNamespace(_active_worker=None, _import_queue=[])
    CdummWindow._on_maker_making(w, True, page)
    assert w._active_worker is page
    CdummWindow._on_maker_making(w, False, page)
    assert w._active_worker is None


def test_enter_takes_what_was_typed(make, ask, mods):  # noqa: F811
    p = mods.on(make("bag"))

    def do(box) -> bool:
        typed("77")(box)
        QTest.keyClick(box.field.edit, Qt.Key.Key_Return)
        return True
    ask(do)
    click(p._size)
    assert p._doc.bag_next == 77
