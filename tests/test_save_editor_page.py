"""The Save Editor page on made-up saves, through its own widgets: picking a
save, changing it, saving, restoring, and closing CDUMM meanwhile.

Runs headless (offscreen); the engine has its own tests.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from qfluentwidgets import MessageBox

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

ACCOUNT = "123456789"
GAME = Path("a game")


class Catalog(Y.FakeCatalog):
    game_dir = GAME

    def picture(self, _key, _size=96):
        return None


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


def wait(until, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        assert time.monotonic() < end, "timed out"


@pytest.fixture
def place(tmp_path, monkeypatch) -> Path:
    """The account's folder in the game's own place, all of it made up."""
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    return tmp_path / "save" / ACCOUNT


@pytest.fixture
def opened(_qapp, place):
    """Makes a page that has listed the saves."""
    pages = []

    def make(game=GAME, catalog=None):
        from cdumm.gui.pages.save_editor_page import SaveEditorPage
        p = SaveEditorPage()
        pages.append(p)
        p.game = lambda: (game, None, catalog or (Catalog() if game else
                                                  None))
        p.resize(1050, 700)
        p.show()
        wait(lambda: not p._tasks)
        return p
    yield make
    for p in pages:
        assert p.stop()
        Y.throw_away(p)


def click(b) -> None:
    assert b.isEnabled()
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)


def said(p) -> str:
    return p._said.text()


def open_first(p) -> None:
    click(p._slots.cards[0].open)
    wait(lambda: not p._tasks)
    assert p._doc is not None, said(p)


def pick(p, key: int, nth: int = 0) -> None:
    from cdumm.gui.pages.save_editor_page import _row
    it = [it for it in p._doc.bag if it.key == key][nth]
    if p._kind != "bag":
        click(p._kind_buttons["bag"])
    p._list.setCurrentIndex(p._list.entries.index_of(_row(it.id)))


def type_in(p, name: str, text: str) -> None:
    f = p._editor.field(D.ITEM_CARD, name)
    f.edit.setFocus()
    f.edit.selectAll()
    QTest.keyClicks(f.edit, text)


def lines(p) -> list:
    return [p._lines.itemAt(i).widget() for i in range(p._lines.count())]


def texts(p) -> str:
    """Everything a user can read on the page."""
    out = []
    for w in p.findChildren(QLabel) + p.findChildren(QPushButton):
        out += [w.text(), w.toolTip(), w.accessibleName(),
                w.accessibleDescription()]
    for row in range(p._list.entries.rowCount()):
        i = p._list.entries.index(row)
        out += [str(i.data(Qt.ItemDataRole.ToolTipRole)),
                str(i.data(Qt.ItemDataRole.AccessibleTextRole))]
    return "\n".join(filter(None, out))


def answer(p, name: str) -> list[str]:
    """Click ``name`` in the question that comes next; what it asks."""
    asked = []

    def go():
        box = p.window().findChild(MessageBox)
        # a click while it still fades in can leave it open
        if box is None or box.graphicsEffect() is not None:
            QTimer.singleShot(20, go)
            return
        asked.append(box.titleLabel.text())
        next(b for b in (box.yesButton, box.cancelButton)
             if b.text() == name).click()
    QTimer.singleShot(20, go)
    return asked


# ── the list ───────────────────────────────────────────────────────────


def test_the_saves_are_listed_without_the_account(opened, place):
    Y.write_slot(place / "slot0")
    Y.write_slot(place / "slot1", lobby=Y.lobby_body("", 1700009999))
    (Y.write_slot(place / "slot2") / "save.save").write_bytes(b"SAVE")
    p = opened()
    first, second, damaged = p._slots.cards
    assert first.accessibleName() == "Before the bridge"
    assert second.accessibleName() == "Slot 1"
    seen = texts(p)
    assert "345 Silver 67 Copper" in seen and "November 2023" in seen
    assert seen.count("Newest") == 1
    assert not damaged.open.isEnabled() and damaged.backups.isEnabled()
    assert "damaged" in seen
    open_first(p)
    p._show_changes(True)
    seen += texts(p)
    click(p._doc_backups)
    wait(lambda: not p._tasks)
    seen += texts(p)
    assert ACCOUNT not in seen and str(place.parent) not in seen


def test_no_saves_then_a_folder_that_has_some(opened, place, tmp_path,
                                              monkeypatch):
    from cdumm.gui.pages import save_editor_page as P
    p = opened()
    assert p._pages.currentIndex() == P.STATE
    assert "No saves found" in texts(p)
    other = tmp_path / "copied"
    Y.write_slot(other / "slot7")
    monkeypatch.setattr(P, "pick_directory", lambda *_a: str(other))
    click(p._choose_folder)
    wait(lambda: not p._tasks)
    assert [c.accessibleName() for c in p._slots.cards] \
        == ["Before the bridge"]
    assert str(other) not in texts(p)
    click(p._own_folder)
    wait(lambda: not p._tasks)
    assert p._pages.currentIndex() == P.STATE
    assert p._own_folder.isHidden()


def test_a_save_of_another_kind_does_not_hide_the_others(opened, place):
    Y.write_slot(place / "slot0")
    for i, (file, data) in enumerate(Y.odd_saves().items(), 1):
        Y.write_slot(place / f"slot{i}", **{file: data})
    p = opened()
    assert [c.open.isEnabled() for c in p._slots.cards] \
        == [True, False, False]
    assert "newer CDUMM" in texts(p)


def test_a_list_that_fails_is_not_called_empty(opened, place, monkeypatch):
    Y.write_slot(place / "slot0")
    p = opened()

    def fail(*_a):
        raise RuntimeError(str(place))
    monkeypatch.setattr(S, "list_backups", fail)
    click(p._slots.cards[0].backups)
    wait(lambda: not p._tasks)
    assert p._state_title.text() == "The backups couldn't be listed"
    monkeypatch.setattr(S, "find_slots", fail)
    click(p._refresh)
    wait(lambda: not p._tasks)
    assert p._state_title.text() == "Your saves couldn't be listed"
    assert ACCOUNT not in texts(p)


def test_a_save_that_is_gone_is_restored_from_the_page(opened, place):
    folder = Y.write_slot(place / "slot0")
    before = (folder / "save.save").read_bytes()
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")
    click(p._save)
    wait(lambda: not p._tasks)
    shutil.rmtree(place)
    p.close_save()
    wait(lambda: not p._tasks)
    (card,) = p._slots.cards
    assert not card.open.isEnabled() and ACCOUNT not in texts(p)
    click(card.backups)
    wait(lambda: not p._tasks)
    click(p._kept.itemAt(0).widget().restore)
    wait(lambda: not p._tasks)
    assert (folder / "save.save").read_bytes() == before
    click(p._said_button)
    wait(lambda: not p._tasks)
    assert p._doc.money.value == 34567


def test_where_the_place_is_not_known_it_says_so(opened, place, monkeypatch):
    monkeypatch.setattr(S, "default_save_folder", lambda: None)
    p = opened()
    assert "doesn't know where" in p._state_text.text()


def test_a_save_that_breaks_after_it_was_listed(opened, place):
    folder = Y.write_slot(place / "slot0")
    p = opened()
    (folder / "save.save").write_bytes(b"")
    click(p._slots.cards[0].open)
    wait(lambda: not p._tasks)
    assert p._doc is None and "damaged" in said(p)


# ── changing ───────────────────────────────────────────────────────────


def test_money_goes_in_as_silver_and_copper(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "20")
    assert p._doc.money.value == 2067
    type_in(p, "copper", "5")
    assert p._doc.money.value == 2005
    click(p._editor.field(D.ITEM_CARD, "copper").less)
    assert p._doc.money.value == 2004
    type_in(p, "silver", "100000")          # and 4 Copper: over the limit
    assert p._doc.money.value == 2004
    assert "0 to 99,999" in p._editor.field(D.ITEM_CARD, "silver").bad
    assert "lower Copper to 0 first" in texts(p)
    type_in(p, "copper", "0")
    assert "CDUMM doesn't raise money above 100,000 Silver" in texts(p)
    type_in(p, "silver", "100000")
    assert p._doc.money.value == S.MOST_COPPER == 10_000_000
    assert not p._editor.field(D.ITEM_CARD, "copper").more.isEnabled()
    assert "Lower Silver first" in texts(p)
    assert "lower Copper" not in texts(p)
    # the heading over the boxes doesn't go on showing the old amount
    seen = [w.text() for w in p._editor.findChildren(QLabel)]
    assert "In your bag" in seen
    assert not any(x.startswith("345 Silver") for x in seen)


def test_more_money_than_the_limit_can_only_go_down(opened, place):
    Y.write_slot(place / "slot0", save=Y.save_body(
        [Y.item(1, 58, 25_000_067, 1)]))
    p = opened()
    open_first(p)
    assert p._doc.money.value == 25_000_067     # shown and kept
    assert not p._editor.field(D.ITEM_CARD, "silver").more.isEnabled()
    type_in(p, "silver", "249999")
    assert p._doc.money.value == 24_999_967


def test_a_late_games_money_can_go_up(opened, place):
    """More than the 100,000 Copper the game's table has for a stack."""
    Y.write_slot(place / "slot0", save=Y.save_body(
        [Y.item(1, 58, 450_067, 1)]))
    p = opened()
    open_first(p)
    type_in(p, "silver", "9000")
    assert p._doc.money.value == 900_067


def test_changes_are_listed_undone_and_brought_back(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    assert not p._save.isEnabled()
    type_in(p, "silver", "1")
    pick(p, Y.OATS)
    type_in(p, S.COUNT, "99")
    pick(p, Y.SWORD)
    type_in(p, S.REFINE, "10")
    assert p._count.text() == "3 changes"
    click(p._see)
    assert [x.text.text() for x in lines(p)] == [
        "Money: 345 Silver 67 Copper \u2192 1 Silver 67 Copper",
        "Oats: count 10 \u2192 99", "Sydmon Sword: refine level 2 \u2192 10"]
    row = p._list.currentIndex()
    assert "refine level 10" in row.data(
        Qt.ItemDataRole.ToolTipRole).casefold()

    click(lines(p)[2].undo)
    assert p._editor.field(D.ITEM_CARD, S.REFINE).edit.text() == "2"
    p._search.setText("sword")
    click(lines(p)[1].go)
    assert p._editor.model.title == "Oats"
    click(p._discard)
    assert not p._doc.changes() and p._save.isEnabled() is False
    assert p._editor.field(D.ITEM_CARD, S.COUNT).edit.text() == "10"
    click(p._said_button)
    assert len(p._doc.changes()) == 2
    assert p._editor.field(D.ITEM_CARD, S.COUNT).edit.text() == "99"


def test_search_and_what_cannot_be_changed(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    assert p._kind == "money" and p._side.isHidden()
    assert p._editor.model.title == "Money"
    click(p._kind_buttons["bag"])
    assert not p._side.isHidden() and p._editor.model is None
    p._search.setText("sword")
    assert p._kind_buttons["bag"].text() == "Bag (2)"
    click(p._kind_buttons["worn"])
    assert p._kind_buttons["worn"].text() == "Worn gear (1)"
    p._take_first()
    assert "Worn gear can't be changed" in texts(p)
    assert p._editor.field(D.ITEM_CARD, S.REFINE) is None
    p._search.setText("nothing like it")
    assert p._found.text() == "Nothing here has that name."
    p._search.clear()
    click(p._kind_buttons["bag"])
    pick(p, Y.ARTIFACT)
    assert p._editor.model.cards[0].settings == ()
    assert "adds to your character" in texts(p)


def test_a_number_that_is_not_taken_is_not_saved(opened, place):
    folder = Y.write_slot(place / "slot0")
    before = (folder / "save.save").read_bytes()
    p = opened()
    open_first(p)
    type_in(p, "silver", "5")
    pick(p, Y.OATS)
    type_in(p, S.COUNT, "10000")
    click(p._save)
    assert not p._tasks and "Count isn't right yet" in said(p)
    assert (folder / "save.save").read_bytes() == before


def test_without_the_game_only_money_can_be_changed(opened, place):
    Y.write_slot(place / "slot0")
    p = opened(game=None)
    open_first(p)
    assert "in Settings" in p._notice_text.text()
    pick(p, Y.OATS)
    assert p._editor.model.title == f"Item {Y.OATS}"
    assert p._editor.model.cards[0].settings == ()
    click(p._kind_buttons["money"])
    type_in(p, "silver", "3")
    assert p._save.isEnabled()


def test_the_games_items_are_read_once_and_may_fail(opened, place,
                                                    monkeypatch):
    Y.write_slot(place / "slot0")
    calls = []

    def load(game, **_kw):
        calls.append(game)
        if len(calls) == 1:
            raise D.MakerError("This isn't a game version it knows.")
        return Catalog()
    monkeypatch.setattr(D, "load_catalog", load)
    p = opened()
    p.game = lambda: (GAME, None, None)
    for n in range(3):
        open_first(p)
        assert (p._doc.bag[0].title == "Oats") is (n > 0)
        assert ("version it knows" in p._notice_text.text()) is (n == 0)
        p.close_save()
        wait(lambda: not p._tasks)
    assert calls == [GAME, GAME]


def test_the_items_are_read_again_in_another_language(opened, place,
                                                      monkeypatch):
    Y.write_slot(place / "slot0")
    monkeypatch.setattr(D, "name_groups", lambda _g: ["0027", "0020"])
    calls = []

    def load(_game, **_kw):
        cat = Catalog()
        cat.asked = tuple(D.name_groups(GAME))
        calls.append(cat.asked)
        return cat
    monkeypatch.setattr(D, "load_catalog", load)
    p = opened()
    p.game = lambda: (GAME, None, None)
    for groups in (["0027", "0020"], ["0027", "0020"], ["0026", "0020"]):
        monkeypatch.setattr(D, "name_groups", lambda _g, g=groups: g)
        open_first(p)
        p.close_save()
        wait(lambda: not p._tasks)
    assert calls == [("0027", "0020"), ("0026", "0020")]


# ── writing ────────────────────────────────────────────────────────────


def test_save_and_restore_from_the_page(opened, place):
    folder = Y.write_slot(place / "slot0")
    before = (folder / "save.save").read_bytes()
    p = opened()
    open_first(p)
    type_in(p, "silver", "999")
    click(p._save)
    assert not p._save.isEnabled() and not p._pages.isEnabled()
    wait(lambda: not p._tasks)
    assert said(p).startswith("Saved in Slot 0. In the game's list") and "Steam" in said(p)
    assert p._count.text() == "No changes" and p._pages.isEnabled()
    assert S.summary(S.Slot("", folder)).money == 99_967
    assert (folder / "save.save").read_bytes() != before

    click(p._said_button)
    wait(lambda: not p._tasks)
    row = p._kept.itemAt(0).widget()
    assert p._kept.count() == 1
    click(row.restore)
    wait(lambda: not p._tasks)
    assert said(p).startswith("Restored") and p._kept.count() == 2
    assert (folder / "save.save").read_bytes() == before
    click(p._said_button)
    wait(lambda: not p._tasks)
    assert p._doc.money.value == 34567


def test_the_game_running_is_said_and_nothing_is_written(opened, place,
                                                         monkeypatch):
    folder = Y.write_slot(place / "slot0")
    before = (folder / "save.save").read_bytes()
    monkeypatch.setattr(S, "game_running", lambda: True)
    p = opened()
    open_first(p)
    assert "The game is open" in p._notice_text.text()
    type_in(p, "silver", "1")
    click(p._save)
    wait(lambda: not p._tasks)
    assert "running" in said(p) and len(p._doc.changes()) == 1
    assert (folder / "save.save").read_bytes() == before


def test_a_save_the_game_wrote_meanwhile_is_opened_again(opened, place):
    folder = Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")
    Y.write_slot(folder, save=Y.save_body([Y.item(1, 58, 500, 1)]))
    click(p._save)
    wait(lambda: not p._tasks)
    assert "changed after it was opened" in said(p)
    asked = answer(p, "Open it again")
    click(p._said_button)
    wait(lambda: not p._tasks)
    assert asked and p._doc.money.value == 500 and not p._doc.changes()


def test_an_unexpected_error_is_logged_without_its_text(
        opened, place, monkeypatch, caplog):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")

    def fail(_doc):
        raise OSError(13, "no", str(place / "slot0" / "save.save"))
    monkeypatch.setattr(S, "save", fail)
    with caplog.at_level(logging.DEBUG):
        click(p._save)
        wait(lambda: not p._tasks)
    assert "left as it was" in said(p) and p._save.isEnabled()
    assert "PermissionError" in caplog.text
    assert ACCOUNT not in caplog.text + texts(p)


# ── closing ────────────────────────────────────────────────────────────


def test_leaving_or_closing_asks_before_changes_are_lost(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    assert p.may_close()
    open_first(p)
    assert p.may_close()
    type_in(p, "silver", "1")
    asked = answer(p, "Go back")
    assert not p.may_close()
    assert asked == ["Close CDUMM without saving?"]
    assert len(p._doc.changes()) == 1
    answer(p, "Go back")
    p.close_save()
    assert p._doc is not None
    answer(p, "Close without saving")
    assert p.may_close()


@pytest.mark.parametrize("fails", [False, True])
def test_closing_while_a_save_is_written(opened, place, monkeypatch, fails):
    folder = Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")
    go, real = threading.Event(), S.save

    def slow(doc):
        go.wait(20)
        if fails:
            raise S.SaveProblem("The disk is full.")
        return real(doc)
    monkeypatch.setattr(S, "save", slow)
    click(p._save)
    threading.Timer(0.1, go.set).start()
    assert p.may_close() is not fails
    assert (S.summary(S.Slot("", folder)).money == 167) is not fails
    if fails:
        assert said(p) == "The disk is full." and p._doc.changes()
    QApplication.processEvents()            # the thread's own signal, late
    assert not p._tasks


def test_nothing_else_starts_while_a_save_is_written(
        opened, place, monkeypatch):
    folder = Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")
    go, real = threading.Event(), S.save

    def slow(doc):
        go.wait(20)
        return real(doc)
    monkeypatch.setattr(S, "save", slow)
    click(p._save)
    for b in (p._see, p._discard, p._save):
        assert not b.isEnabled()
        b.click()                           # does nothing while it is off
    assert len(p._tasks) == 1
    go.set()
    wait(lambda: not p._tasks)
    assert S.summary(S.Slot("", folder)).money == 167
    assert not p._doc.changes() and not p._save.isEnabled()


def with_picker(p, do, kind: str = "bag") -> None:
    """Click Add an item and do ``do(picker)`` in the window that comes,
    which must close it."""
    from cdumm.gui.pages.save_editor_page import AddPicker
    problems = []

    def go():
        box = p.window().findChild(AddPicker)
        # closed while it still fades in it can stay open
        if box is None or box.graphicsEffect() is not None:
            QTimer.singleShot(20, go)
            return
        try:
            do(box)
        except BaseException as e:  # noqa: BLE001 - raised again below
            problems.append(e)
            box.reject()
        done.append(1)
    done = []
    QTimer.singleShot(20, go)
    p.show_kind(kind)
    click(p._add)
    wait(lambda: done and not p._tasks)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert p.window().findChild(AddPicker) is None
    if problems:
        raise problems[0]


def pick_row(box, key: int) -> None:
    box.list.setCurrentIndex(box.list.entries.index_of(key))


def rows(p) -> dict[int, D.Entry]:
    from cdumm.gui.pages.mod_maker_widgets import EntryModel
    m = p._list.entries
    return {e.key: e for i in range(m.rowCount())
            if (e := m.index(i).data(EntryModel.EntryRole))}


def test_the_picker_says_where_things_come_from(opened, place, monkeypatch):
    from cdumm.engine import item_origins as O
    from cdumm.engine import save_items as I
    monkeypatch.setattr(O, "read", lambda _c, wanted, _s: O.Origins(
        {Y.SPOON: {O.QUEST}, Y.GIFT: {O.WORN}}))
    monkeypatch.setattr(I, "_finished", lambda _r: True)
    monkeypatch.setattr(I, "_STORE_LISTS", I.re.compile("^nothing$"))

    class Odd(Catalog):
        records = Catalog.records | {Y.GIFT: Y._record("Twitch Gift")}

        def item_text(self, _number):
            return "A gift."
    Y.write_slot(place / "slot0")
    odd = Odd()
    odd.nowhere, odd.promoted = {Y.SPOON, Y.GIFT}, set()
    p = opened(catalog=odd)
    open_first(p)

    def look(box):
        rows = box.list.entries
        said = {e.key: e.internal for i in range(rows.rowCount())
                if (e := rows.index(i).data(rows.EntryRole))}
        assert said[Y.SPOON] == "Up to 9,999 in one slot. A quest gives this"
        assert said[Y.GIFT] == "Careful: unknown origin. Up to 9,999 in one slot"
        assert list(said)[-1] == Y.GIFT             # after all the others
        pick_row(box, Y.SPOON)
        assert box._note.text() == "A quest gives this."
        assert box._warning.isHidden()
        pick_row(box, Y.GIFT)
        assert not box._warning.isHidden() and box.yesButton.isEnabled()
        assert box._warning.text().startswith("Careful: someone in the game")
        pick_row(box, Y.BREAD)
        assert box._warning.isHidden()
        box.reject()
    with_picker(p, look)


def test_adding_items_from_the_page(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)

    def bread(box):
        assert box.list.entries.rowCount() == 15    # what can be added
        assert not box.yesButton.isEnabled()        # nothing is chosen
        box.accept()
        assert "Click an item" in box.message.text()
        QTest.keyClicks(box.search, "bread")
        assert box.list.current_key() == Y.BREAD
        f = box._field
        assert f.label == "Count (Bread)" and f.edit.text() == "1"
        click(f.more)
        f.edit.setFocus()
        f.edit.selectAll()
        QTest.keyClicks(f.edit, "40000")
        click(box.yesButton)
        assert "from 1 to 9,999" in box.message.text() and box.card == ""
        f.edit.selectAll()
        QTest.keyClicks(f.edit, "40")
        click(box.yesButton)
        assert box.card
    with_picker(p, bread)
    assert "Bread is on the list" in said(p)
    assert p._editor.model.title == "Bread"
    assert p._editor.field(D.ITEM_CARD, S.COUNT).edit.text() == "40"
    row = p._at["bag"]
    assert rows(p)[row].tag == "Added"
    assert "added" in p._list.entries.index_of(row).data(
        Qt.ItemDataRole.AccessibleTextRole)
    assert p._kind_buttons["bag"].text() == "Bag (14)"
    type_in(p, S.COUNT, "41")

    def axe(box):
        pick_row(box, Y.AXE)
        assert "Keen Gem, Oats" in box._note.text()
        assert box._field.edit.text() == "2"
        click(box._field.less)
        box.accept()
    with_picker(p, axe)
    assert "Keen Gem" in texts(p)
    assert p._count.text() == "2 changes"
    p._show_changes(True)
    assert [ln.text.text() for ln in lines(p)] == [
        "Bread: 41 added", "Old Axe: added with refine level 1"]

    # undone, brought back, and one taken back for good
    click(p._discard)
    assert p._kind_buttons["bag"].text() == "Bag (13)"
    assert p._editor.model is None
    click(p._said_button)
    assert p._kind_buttons["bag"].text() == "Bag (15)"
    click(lines(p)[0].undo)
    assert p._kind_buttons["bag"].text() == "Bag (14)"
    click(lines(p)[0].go)
    assert p._editor.model.title == "Old Axe"

    click(p._save)
    wait(lambda: not p._tasks)
    assert "Saved" in said(p)
    # what was shown still is, as an item of the save
    assert p._editor.model.title == "Old Axe"
    assert p._at["bag"] >= 0
    assert not any(e.tag for e in rows(p).values())
    assert p._doc.bag[-1].key == Y.AXE and p._doc.bag[-1].refine == 1


def test_an_added_item_moves_the_places_of_the_others(opened, place):
    """What is shown stays the same thing after saving."""
    Y.write_slot(place / "slot0", save=Y.save_body(
        [x for x in Y.bag_items() if x[1]["_slotNo"] != 3]))
    p = opened()
    open_first(p)
    with_picker(p, lambda box: (pick_row(box, Y.BRICK), box.accept()))
    pick(p, Y.SWORD, 1)
    before = p._at["bag"]
    click(p._save)
    wait(lambda: not p._tasks)
    assert p._at["bag"] == before + 1
    assert p._editor.model.title == "Sydmon Sword"
    assert p._doc.item(p._card()).key == Y.SWORD


def test_the_picker_says_why_not(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    hide = next(it for it in p._doc.bag if it.key == Y.HIDE)
    p._doc.set(hide.id, S.COUNT, 9999)

    def look(box):
        for text, why in (("fruit fly", "creature"),
                          ("ship bell", "isn't installed"),
                          ("vitality", "for good"), ("hide", "above 9,999")):
            box.search.setText(text)
            assert box.list.entries.rowCount() == 1
            assert why in box.message.text() and box.message.isVisible()
            assert box._field is None
            assert not box.yesButton.isEnabled()
            for do in (box.yesButton.click, box.accept,
                       lambda: QTest.keyClick(box, Qt.Key.Key_Return),
                       lambda: box.list.doubleClicked.emit(
                           box.list.currentIndex())):
                do()
                assert why in box.message.text() and box.card == ""
                assert box.isVisible()
        box.search.setText("fruit")
        assert "Can't be added. CDUMM doesn't know how" in str(
            box.list.entries.index(0).data(Qt.ItemDataRole.ToolTipRole))
        # what can be added comes first, and a whole name is chosen
        def names():
            m = box.list.entries
            return [m.index(i).data(Qt.ItemDataRole.DisplayRole)
                    for i in range(m.rowCount())]

        def refused():
            m = box.list.entries
            return ["Can't be added" in str(m.index(i).data(
                Qt.ItemDataRole.ToolTipRole)) for i in range(m.rowCount())]
        box.search.setText("g")
        assert refused() == sorted(refused()) and len(set(refused())) == 2
        assert box.yesButton.isEnabled()
        everything = names()
        box._only.click()
        assert not any(refused()) and names() == [
            n for n in everything if n in names()]
        box.search.setText("Twitch gift ")
        assert "Untick the box" in box.message.text()
        assert not box.yesButton.isEnabled()
        box._only.click()
        assert box.list.current_key() == Y.GIFT
        assert "no shop" in box.message.text()
        box.search.setText("nothing has this name")
        assert "No item has that name" in box.message.text()
        box.search.setText("brick")
        assert box.message.isHidden() and box._field is None
        box.search.setText("oats")
        assert "You have 10" in box._note.text()
        click(box.yesButton)
    with_picker(p, look)
    # more oats went on the stack that is there
    assert p._editor.model.title == "Oats"
    assert p._editor.field(D.ITEM_CARD, S.COUNT).edit.text() == "11"
    assert not any(e.tag for e in rows(p).values())
    with_picker(p, lambda box: click(box.cancelButton))
    assert p._count.text() == "2 changes"       # the hides and the oats


def test_the_picker_tells_items_with_one_name_apart(opened, place):
    """Without the names inside the game, which it doesn't look through
    either."""
    class Twins(Catalog):
        records = Catalog.records | {
            k: Y._record("Healer's Pack", f"Hidden_{k}")
            for k in (801, 802, 803)}
    Y.write_slot(place / "slot0")
    p = opened(catalog=Twins())
    open_first(p)

    def look(box):
        m = box.list.entries

        def said():
            return [m.index(i).data(m.EntryRole).internal
                    for i in range(m.rowCount())]
        box.search.setText("pack healer")
        assert said() == [f"No. {n} of 3. Up to 9,999 in one slot"
                          for n in (1, 2, 3)]
        for text in ("hidden", "sydmon_sword", "pet_slot"):
            box.search.setText(text)
            assert not said(), text
        box.search.setText("nameless")      # the game has no name for it
        assert not said()
        assert "No item has that name" in box.message.text()
        box.search.setText("sydmon")
        assert said() == ["Refine level 0 of 10"]
        box.reject()
    with_picker(p, look)


def test_the_picker_with_a_full_bag(opened, place):
    """It says so from the start, and lists only what still can be added."""
    Y.write_slot(place / "slot0", save=Y.save_body([
        *Y.bag_items(), *(Y.item(Y.BRICK, 1000 + n, slot=n)
                          for n in range(14, 240))]))
    p = opened()
    open_first(p)

    def look(box):
        def keys():
            m = box.list.entries
            return [i for i in p._catalog.records if m.index_of(i).isValid()]
        top = [w.text() for w in box.widget.findChildren(QLabel)
               if "Your bag is full" in w.text()]
        assert len(top) == 1 and "only add more" in top[0]
        assert keys() == [Y.OATS, Y.HIDE]
        box._only.click()
        box.search.setText("sydmon")
        assert keys() == [] and not box.yesButton.isEnabled()
        assert "Untick the box" in box.message.text()
        box._only.click()
        box.search.setText("r")             # many have one
        assert len(keys()) > 5
        box.search.setText("sydmon")
        assert "for the reason at the top" in box.message.text()
        assert "Can't be added. Your bag is full" in str(
            box.list.entries.index(0).data(Qt.ItemDataRole.ToolTipRole))
        # another reason is still said in full
        box.search.setText("fruit fly")
        assert "creature" in box.message.text()
        box.search.setText("oats")
        click(box.yesButton)
        assert box.card
    with_picker(p, look)
    assert p._editor.field(D.ITEM_CARD, S.COUNT).edit.text() == "11"
    for it in p._doc.bag:
        if it.key in (Y.OATS, Y.HIDE):
            p._doc.set(it.id, S.COUNT, 9999)

    def none(box):
        assert box.list.entries.rowCount() == 0
        assert "Nothing can be added right now" in box.message.text()
        assert not box.yesButton.isEnabled()
        box.accept()
        box.reject()
    with_picker(p, none)


def test_when_nothing_can_be_added_it_says_so(opened, place):
    Y.write_slot(place / "slot0")
    broken = type("Broken", (Catalog,), {"names_read": False})()
    p = opened(catalog=broken)
    open_first(p)
    p.show_kind("bag")
    click(p._add)
    wait(lambda: not p._tasks)
    assert "item names" in said(p)
    assert not p._save.isEnabled() and not p._discard.isEnabled()
    q = opened(game=None)
    open_first(q)
    q.show_kind("bag")
    click(q._add)
    assert "can't be added right now" in said(q)
    q.show_kind("worn")
    assert q._add.isHidden()


def test_all_are_asked_to_stop_before_the_first_is_waited_for(opened):
    from cdumm.gui.pages.mod_maker_widgets import Task
    p, asked = opened(), []

    class Reader(Task):
        def cancel(self):
            asked.append(f"stop {self.objectName()}")
            super().cancel()

        def wait(self, *a):
            asked.append(f"wait {self.objectName()}")
            return super().wait(*a)
    for v in (p._map, p._people, p._journal):
        v._tasks.append(Reader(lambda _t: None, v))
        v._tasks[-1].setObjectName(type(v).__name__)
    assert p.stop()
    first = next(i for i, x in enumerate(asked) if x.startswith("wait"))
    assert len(set(asked[:first])) == 3


@pytest.mark.parametrize("which", ["items", "faces"])
def test_a_picture_that_is_read_doesnt_hold_up_closing(_qapp, which):
    """The first one reads the list of all pictures, which takes seconds
    while the game's tables are read too."""
    from cdumm.gui.pages.mod_maker_widgets import Pictures
    from cdumm.gui.pages.people_canvas import Portraits
    started = threading.Event()

    def forever(*_a):
        while True:
            started.set()
            D.go_on()
            time.sleep(.001)
    q = (Pictures if which == "items" else Portraits)(_qapp)
    q.use(SimpleNamespace(picture=forever, get=forever, done=lambda: None))
    q.get(1 if which == "items" else "a face")
    assert started.wait(10)
    q.end()
    assert q.wait(5000)


def test_the_list_of_an_archives_files_can_be_left(tmp_path):
    from cdumm.archive.paz_parse import parse_pamt
    from tests.pamt_synth import build_pamt
    f = tmp_path / "0.pamt"
    f.write_bytes(build_pamt([
        {"name": f"{i}.dds", "offset": 0, "comp_size": 1, "orig_size": 1,
         "flags": 0}
        for i in range(1000)]))
    assert len(parse_pamt(str(f))) == 1000
    asked = []

    def go_on():
        asked.append(1)
        if len(asked) == 2:
            raise D.LoadCancelled
    with pytest.raises(D.LoadCancelled):
        parse_pamt(str(f), go_on=go_on)
    assert len(asked) == 2


def test_the_window_is_gone_before_the_readers_are_waited_for():
    import inspect

    from cdumm.gui.fluent_window import CdummWindow
    code = inspect.getsource(CdummWindow.closeEvent)
    assert code.index("may_close()") < code.index("saveGeometry()") \
        < code.index("self.hide()") < code.index("save_editor_page.stop()")


def test_stopping_while_a_save_is_opened(opened, place, monkeypatch):
    Y.write_slot(place / "slot0")
    started = threading.Event()

    def load(_game, *, cancelled, **_kw):
        started.set()
        while not cancelled():
            time.sleep(0.01)
        raise D.LoadCancelled
    monkeypatch.setattr(D, "load_catalog", load)
    p = opened()
    p.game = lambda: (GAME, None, None)
    click(p._slots.cards[0].open)
    assert started.wait(20)
    assert p.may_close() and p.stop()
    QApplication.processEvents()
    assert p._doc is None


def test_a_minimized_window_comes_back_to_ask(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    type_in(p, "silver", "1")
    p.showMinimized()
    answer(p, "Go back")
    assert not p.may_close() and not p.isMinimized()


@pytest.mark.parametrize("starts", [True, False])
def test_restarting_asks_before_anything_is_started(opened, place,
                                                    monkeypatch, starts):
    import subprocess

    from cdumm import main
    from cdumm.gui.notifications import restart_app
    Y.write_slot(place / "slot0")
    p = opened()
    # it is its own window here
    monkeypatch.setattr(p, "save_editor_page", p, raising=False)
    open_first(p)
    type_in(p, "silver", "1")
    did = []

    def start(*_a, **_k):
        did.append("started")
        if not starts:
            raise OSError
    monkeypatch.setattr(main, "release_gui_lock",
                        lambda: did.append("released"))
    monkeypatch.setattr(main, "try_acquire_gui_lock",
                        lambda _p: did.append("locked"))
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(QApplication, "quit", lambda: did.append("quit"))
    asked = answer(p, "Go back")
    restart_app()
    assert asked and not did and p._doc.changes()
    answer(p, "Close without saving")
    restart_app()
    if starts:
        assert did == ["released", "started", "quit"]
        assert p.may_close()                    # the window doesn't ask again
    else:
        assert did == ["released", "started", "locked"]
        asked = answer(p, "Go back")
        assert not p.may_close() and asked


def test_the_window_stays_open_when_the_page_says_so(_qapp):
    from cdumm.gui import fluent_window as W
    cls = next(c for c in vars(W).values() if isinstance(c, type)
               and "closeEvent" in vars(c) and c.__module__ == W.__name__)
    did = []
    window = SimpleNamespace(
        save_editor_page=SimpleNamespace(may_close=lambda: False))
    cls.closeEvent(window, SimpleNamespace(ignore=lambda: did.append(1)))
    assert did == [1]


def test_every_language_names_the_page():
    import cdumm
    files = list((Path(cdumm.__file__).parent / "translations").glob(
        "*.json"))
    assert len(files) > 10
    for f in files:
        assert json.loads(f.read_text(encoding="utf-8")).get(
            "nav.save_editor"), f.name


def test_the_list_says_what_opening_a_save_is_for(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    said = [w.text() for w in p.findChildren(QLabel) if w.isVisible()]
    assert said[said.index("Pick a save") + 1] == (
        "Open a save to change its money, camp resources, bag, Private "
        "Storage, skills, map, people's Trust and Journal, and to see its "
        "worn gear.")


def test_the_grid_shows_the_free_slots_the_save_has(opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    click(p._kind_buttons["bag"])
    doc = p._doc
    # a stack that is too big takes the room of several
    assert p._list.free() == doc.bag_size - doc.fill().split > 0
    p._search.setText("no such thing")
    assert p._list.free() == 0          # they aren't what was looked for
    p._search.setText("")
    assert p._list.free() == doc.bag_size - doc.fill().split
    click(p._kind_buttons["worn"])
    assert p._list.free() == 0


def test_a_slot_shows_the_count_that_was_typed(opened, place):
    from cdumm.gui.pages.mod_maker_widgets import EntryModel
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    it = next(x for x in p._doc.bag
              if any(s.name == S.COUNT for s in x.settings))
    pick(p, it.key)
    type_in(p, S.COUNT, "77")
    e = p._list.currentIndex().data(EntryModel.EntryRole)
    assert (e.count, e.refine) == (77, it.refine)
