"""The camp's resources on the page: under the money, and the button for them
beside "Complete everything". On made-up saves, headless (offscreen); the
engine has its own tests in ``test_save_supplies``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_supplies as U
from tests import save_editor_synthetic as Y
from tests import test_save_editor_parts as parts
from tests.test_quest_view import seen
from tests.test_save_camp import ready
from tests.test_save_editor_page import click, type_in
from tests.test_save_editor_parts import (  # noqa: F401 - fixtures
    _qapp,
    page,
    show,
    wait,
)
from tests.test_save_supplies import FUNDS, POINTS, ROWS, STONE, texts, values

pytestmark = pytest.mark.save_editor

CLOSED = {k: None for k in ROWS}


@pytest.fixture
def camped(page, monkeypatch):  # noqa: F811
    """Makes a page with a save open that has the camp's resources.
    ``changed`` are other counts, or None for no such row."""
    monkeypatch.setattr(parts.Catalog, "records",
                        parts.Catalog.records | Y.camp_records())

    def camped(changed=None, **how):
        rows = {k: n for k, n in {**ROWS, **(changed or {})}.items()
                if n is not None}
        got = ready(**how)
        got["chest"] = (*got["chest"], Y.purse(*rows.items()))
        got["more"] = (*got["more"], Y.reached(40))
        return page(**got)
    monkeypatch.setattr(parts, "TYPES", [*parts.TYPES, *Y.LEVELS])
    return camped


def fill(p):
    return p._editor._buttons["Camp resources"]


def drawn(p) -> str:
    """What the right side says, once it is laid out."""
    for _ in range(5):
        QApplication.processEvents()
    return seen(p._editor)


def settled(p) -> None:
    wait(lambda: all(v.loading is None for v in p._readers.values()))


# ── under the money ────────────────────────────────────────────────────


def test_they_are_under_the_money(camped):
    p = camped()
    text = drawn(p).replace("Camp Food, Timber", "")
    order = [text.index(x) for x in (
        "What you can change", "Silver", "Camp resources", "for your bag, not",
        "Nobody has tried changed camp resources in the game yet",
        "Camp Funds", "Camp Food", "Camp Timber", "Camp Stone",
        "Camp Weapons", "Greymane Contribution")]
    assert order == sorted(order)
    assert fill(p).text() == "Fill all" and fill(p).isEnabled()
    click(p._kind_buttons["bag"])
    assert "Camp resources" not in drawn(p)


def test_typing_and_steps(camped):
    p = camped()
    money = p._doc.money.value
    type_in(p, FUNDS, "5000")
    f = p._editor.field(D.ITEM_CARD, FUNDS)
    click(f.more)
    assert values(p._doc)[FUNDS] == 6000 and f.edit.text() == "6000"
    assert p._doc.money.value == money
    assert texts(p._doc) == ["Camp Funds: 1,234 \u2192 6,000"]
    type_in(p, "silver", "7")
    assert values(p._doc)[FUNDS] == 6000
    assert p._doc.money.value == 700 + money % 100
    click(p._editor.field(D.ITEM_CARD, POINTS).more)
    assert values(p._doc)[POINTS] == 6


@pytest.mark.parametrize("text", ["0", "-4", "10000001", "lots"])
def test_what_isnt_taken_isnt_saved(camped, text):
    p = camped()
    type_in(p, "silver", "7")
    type_in(p, FUNDS, text)
    assert "10,000,000" in p._editor.field(D.ITEM_CARD, FUNDS).message.text()
    click(p._save)
    assert p._said.text() == "Camp Funds isn't right yet. Fix it first."
    assert values(p._doc)[FUNDS] == 1234


def test_fill_all_and_take_it_back(camped):
    p = camped()
    type_in(p, STONE, "77")
    click(fill(p))
    assert p._doc.stock_full and not fill(p).isEnabled()
    assert p._editor.field(D.ITEM_CARD, FUNDS).edit.text() == "10000000"
    assert p._said.text() == "Filled. Nothing is written until you save."
    # what was changed since stays
    p._doc.skills.set_level(parts.X.THROW, 1)
    more = len(p._doc.changes()) - 6
    click(p._said_button)
    assert values(p._doc)[STONE] == 77 and values(p._doc)[FUNDS] == 1234
    assert len(p._doc.changes()) == 1 + more and more > 0
    assert fill(p).isEnabled()


def test_saving_them(camped):
    p = camped()
    click(fill(p))
    full = values(p._doc)
    click(p._save)
    wait(lambda: not p._tasks)
    assert p._said.text().startswith("Saved in")
    assert values(p._doc) == full and not p._doc.changes()
    assert not fill(p).isEnabled()


def test_a_line_leads_to_them(camped):
    p = camped()
    p._doc.set(POINTS, S.COUNT, 9)
    p._after_edit()
    show(p, "journal")
    p._go_to(next(c.card for c in p._doc.changes()))
    card = p._editor._settings[POINTS]
    wait(lambda: not card.visibleRegion().isEmpty())
    assert p._kind == "money"


@pytest.mark.parametrize("on_money", [False, True])
@pytest.mark.parametrize("of", ROWS)
def test_show_scrolls_to_them_in_a_small_window(camped, of, on_money):
    p = camped()
    p.window().resize(1000, 700)
    p.fill_camp()
    p._show_changes(True)
    show(p, "money" if on_money else "journal")
    drawn(p)
    names = [c.card for c in p._doc.changes()]
    line = p._lines.itemAt(names.index(f"{U.CARD}{of}")).widget()
    line.go.click()
    drawn(p)
    card = p._editor._settings[f"{U.CARD}{of}"]
    wait(lambda: card.visibleRegion().boundingRect().height()
         == card.height())


def test_why_there_are_none(camped, page):  # noqa: F811
    p = camped(CLOSED)
    assert U.EMPTY in drawn(p)
    assert "Camp resources" not in p._editor._buttons
    p._kind_buttons["money"].click()
    p.fill_camp()
    assert not p._doc.changes()


def test_one_that_he_has_none_of(camped):
    p = camped({Y.TIMBER: None})
    assert f"Camp Timber: {U.NONE_NOW}" in drawn(p)
    assert f"{U.CARD}{Y.TIMBER}" not in p._editor._settings
    click(fill(p))
    assert p._doc.stock_full and len(p._doc.changes()) == 5


@pytest.mark.parametrize("game, why", [
    (None, U.NO_GAME), ("a game", "couldn't read the game's items")])
def test_without_the_games_items(camped, monkeypatch, game, why):
    p = camped()

    def fails(*_a, **_k):
        raise D.MakerError("no")
    monkeypatch.setattr(D, "load_catalog", fails)
    p.find_saves()
    wait(lambda: not p._tasks)
    p.game, p._catalog = lambda: (game, None, None), None
    parts.open_one(p, 0)
    assert why in drawn(p) and not p._doc.stock


# ── beside "Complete everything" ───────────────────────────────────────


def test_to_load_the_save_first_is_still_said(camped):
    """Also when the resources are filled before that."""
    p = camped()
    show(p, "everything")
    v = p._everything
    p._doc.take_over(v._got.changes)
    p._after_edit()
    settled(p)
    click(p._save)
    wait(lambda: not p._tasks)
    settled(p)
    title = v._title.text()
    before = seen(v._steps_box)
    assert title == "Load this save in the game first"
    assert "yet to finish" in before and "Press Save first" not in before
    click(v.camp_button)
    settled(p)
    now = seen(v._steps_box)
    assert v._title.text() == title and "yet to finish" in now
    assert now.index("Press Save first") < now.index("yet to finish")


def test_the_button_beside_everything(camped):
    p = camped()
    show(p, "everything")
    v = p._everything
    assert v._camp_box.isVisible() and v.camp_button.isVisible()
    assert "doesn't do this" in v._camp_text.text()
    assert "Greymane Contribution" in v._camp_text.text()
    click(v.camp_button)
    assert p._doc.stock_full and v.camp_button.isHidden()
    assert "in your changes" in v._camp_text.text()     # at once
    settled(p)
    click(p._said_button)
    assert not p._doc.changes() and v.camp_button.isVisible()
    settled(p)


def test_the_box_when_there_is_nothing_to_press(camped):
    p = camped(CLOSED)
    show(p, "everything")
    v = p._everything
    assert v._camp_text.text() == U.EMPTY and v.camp_button.isHidden()


def test_the_box_with_a_full_camp(camped):
    p = camped({k: U.MOST for k in U.RESOURCES} | {Y.POINTS: 40})
    show(p, "everything")
    assert p._everything.camp_button.isHidden()
    assert "as much as CDUMM gives" in p._everything._camp_text.text()


def test_the_box_names_what_he_has_none_of(camped):
    p = camped({k: U.MOST for k in U.RESOURCES} | {
        Y.POINTS: 40, Y.TIMBER: None})
    show(p, "everything")
    text = p._everything._camp_text.text()
    assert text == ("You have as much as CDUMM gives of the others. Camp "
                    "Timber stays as it is: the Money page says why.")
    p = camped({Y.TIMBER: None})
    show(p, "everything")
    click(p._everything.camp_button)
    text = p._everything._camp_text.text()
    assert "in your changes" in text and "Camp Timber stays" in text
    settled(p)


def test_the_box_with_more_than_cdumm_gives(camped):
    """What he lowers goes back to what it was, not to the limit."""
    p = camped({Y.FUNDS: 20_000_000, Y.POINTS: 60})
    p._doc.set(FUNDS, S.COUNT, 15_000_000)
    p._doc.set(POINTS, S.COUNT, 50)
    show(p, "everything")
    text = p._everything._camp_text.text()
    assert "each: Camp Food, Camp Timber, Camp Stone and Camp Weapons." in \
        text
    assert "Camp Funds goes back to 20,000,000, as it was." in text
    assert "Greymane Contribution goes back to 60, as it was." in text
    assert "level you have reached" not in text
    click(p._everything.camp_button)
    assert values(p._doc)[FUNDS] == 20_000_000
    assert values(p._doc)[POINTS] == 60
    settled(p)


@pytest.mark.parametrize("left, said, not_said", [
    ({Y.TIMBER: None}, "Camp Timber stays as it is", "for: Camp Timber"),
    ({k: U.MOST for k in U.RESOURCES}, "Greymane Contribution goes back",
     "Camp Funds"),
    ({Y.POINTS: 40}, "Camp Funds", "Greymane Contribution")])
def test_the_box_names_what_it_fills(camped, left, said, not_said):
    p = camped(left)
    show(p, "everything")
    text = p._everything._camp_text.text()
    assert said in text and not_said not in text


# ── its size ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("wide", [760, 952, 1500])
@pytest.mark.parametrize("kind", ["money", "everything"])
def test_nothing_is_cut_off(camped, wide, kind):
    """The letters are almost twice as wide here as on a real screen."""
    p = camped({Y.TIMBER: None})
    show(p, kind)
    p.resize(wide, 700)
    drawn(p)
    area = p._editor if kind == "money" else p._everything
    for w in area.findChildren(QLabel) + area.findChildren(QPushButton):
        if not w.isVisible() or not w.text():
            continue
        if isinstance(w, QLabel) and w.wordWrap():
            assert w.height() >= w.heightForWidth(w.width()), w.text()
        else:
            assert w.width() >= w.sizeHint().width(), w.text()
