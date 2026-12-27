"""Where the camp is, on the page: under the money, beside "Complete
everything", and what is said when the camp moves. On made-up saves, headless
(offscreen); the engine has its own tests in ``test_save_place``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from cdumm.engine import save_editor as S
from cdumm.engine import save_place as L
from cdumm.gui.pages.everything_view import PLACE
from cdumm.i18n import tr
from tests import journal_synthetic as Q
from tests import test_save_editor_parts as parts
from tests.test_quest_finish_view import answer  # noqa: F401 - a fixture
from tests.test_save_editor_page import click
from tests.test_save_editor_parts import (  # noqa: F401 - fixtures
    _qapp,
    page,
    show,
    wait,
)
from tests.test_save_finish import finish
from tests.test_save_place import (  # noqa: F401 - a fixture
    place,
    quests,
    stands,
    the_quest,
    with_places,
)
from tests.test_save_supplies_view import drawn

pytestmark = pytest.mark.save_editor


@pytest.fixture
def stood(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(parts, "TYPES", with_places(parts.TYPES))

    def stood(**how):
        got = stands(**how)
        del got["types"]
        return page(**got)
    return stood


def texts(p) -> list[str]:
    return [c.text for c in p._doc.changes()]


def test_it_is_under_the_money(stood):
    p = stood()
    b = p._editor._buttons[tr(PLACE)]
    text = drawn(p)
    for part in ("Your camp is at Howling Hill.", "walk around freely",
                 "horse and companions aren't moved",
                 "Nobody has tried this in the game yet"):
        assert part in text
    assert b.text() == "Move my character there" and b.isEnabled()
    click(b)
    assert texts(p) == ["Your character: moved to your camp at Howling Hill"]
    assert b.text() == "Don't move my character" and b.isEnabled()
    assert "The game should put you there when you load" in drawn(p)
    assert "Nothing is written until you save" in p._said.text()
    click(p._said_button)                   # take it back
    assert not texts(p) and b.text() == "Move my character there"
    click(b)
    click(b)
    assert not texts(p)


def test_the_change_leads_to_the_camp(stood):
    """In a low window the money alone fills the part."""
    p = stood()
    p.resize(940, 560)
    click(p._editor._buttons[tr(PLACE)])
    show(p, "bag")
    p._go_to(L.CARD)
    b = p._editor._buttons[tr(PLACE)]
    wait(lambda: p._editor._goto is None)
    assert p._kind == "money"
    assert b.visibleRegion().boundingRect().height() == b.height()


def test_why_it_isnt_offered(stood):
    p = stood(at=place((0.0, 1800.0, 0.0)))
    assert not p._editor._buttons[tr(PLACE)].isEnabled()
    assert L.ABYSS in drawn(p)
    p = stood(at=place(L.CITY.position), quests=quests(5))
    assert not p._editor._buttons[tr(PLACE)].isEnabled()
    text = drawn(p)
    # the save doesn't say where he stands
    assert "should already put you there when you load this save" in text
    assert "stands" not in text
    p = stood(levels=())
    assert L.NONE_YET in drawn(p)
    assert tr(PLACE) not in p._editor._buttons


def test_in_the_city(stood):
    p = stood(quests=quests(5))
    text = drawn(p)
    assert "Your camp is in the City of Pailune. It isn't at Howling Hill" \
        in text


def test_completing_the_quest_says_it_and_offers_it(stood, answer):  # noqa: F811
    said = answer()
    p = stood()
    show(p, "journal")
    p._journal.show_tab("main")
    p._journal._on_complete(Q.CAMP)
    assert "Your camp moves from Howling Hill to the City of Pailune. The " \
           "game does that when you load the save." in said[-1]
    assert (f"{p._said.text()}").endswith(
        "Your camp moves too: it will be in the City of Pailune.")
    assert p._said_button.text() == "Move my character there"
    click(p._said_button)
    assert "Your character: moved to your camp in the City of Pailune" \
        in texts(p)
    show(p, "money")
    text = drawn(p)
    assert "Your camp will be in the City of Pailune. The game moves it " \
           "there by itself when you load this save." in text
    # taken back there, the page says it at once
    p._doc.journal.set(finish(Q.CAMP), False)
    p._after_edit()
    assert "Your camp is at Howling Hill." in drawn(p)
    assert texts(p) == ["Your character: moved to your camp at Howling Hill"]


@pytest.mark.parametrize("again", [True, False])
def test_only_a_change_moves_it(stood, answer, again):  # noqa: F811
    """In a save where the quest is done and the game has yet to move the
    camp, nothing else that is done says that it moves."""
    answer()
    p = stood()
    show(p, "journal")
    p._doc.journal.set(finish(Q.CAMP), True)
    if again:
        S.save(p._doc)
        p.open_save(p._doc.slot)
    else:
        p._after_edit()
        p.save()
    wait(lambda: not p._tasks)
    assert p._doc.camp_place.moves and not texts(p)
    show(p, "journal")
    p._on_told("Something else was done.")
    assert p._said.text() == "Something else was done."
    p._on_completed(p._doc.changes_now())
    assert "camp" not in p._said.text()


def test_beside_complete_everything(stood):
    p = stood()
    show(p, "everything")
    e = p._everything
    wait(lambda: e.loading is None)
    assert "Your camp is at Howling Hill." in e._place_text.text()
    click(e.place_button)
    assert texts(p) == ["Your character: moved to your camp at Howling Hill"]
    assert e.place_button.text() == "Don't move my character"
