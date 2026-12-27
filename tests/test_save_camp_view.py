"""The button that gives the Private Storage its 1,000 slots: in the list of
the storage and beside "Complete everything". On made-up saves, headless
(offscreen); the engine has its own tests in ``test_save_camp``.
"""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from cdumm.engine import save_camp as C
from cdumm.gui.pages import bulk_dialogs as B
from cdumm.gui.pages import everything_view as V
from cdumm.gui.pages.mod_maker_widgets import breakable
from tests import save_editor_synthetic as Y
from tests.test_journal_view import (  # noqa: F401 - fixtures
    _qapp,
    changes,
    click,
    make,
    wait,
)
from tests.test_quest_view import seen
from tests.test_save_camp import in_the_game, ready, turn_on
from tests.test_save_editor_parts import page, show  # noqa: F401 - a fixture
from tests.test_save_storage import with_chest
from tests.test_save_storage_view import storage

pytestmark = pytest.mark.save_editor


@pytest.fixture
def asked(monkeypatch):
    """Says yes or no (``answer``) to the question. Gives what each said."""
    said: list[str] = []
    said_yes = {"to": True}

    def exec_(box) -> int:
        box.show()
        said.append(f"{box.accessibleName()}\n{seen(box)}")
        box.done(int(said_yes["to"]))
        return int(said_yes["to"])
    monkeypatch.setattr(B.CampDialog, "exec", exec_)
    said_yes["said"] = said
    return said_yes


def everything(p):
    show(p, "everything")
    assert p._everything._got is not None
    return p._everything


def saved(p) -> None:
    click(p._save)
    wait(lambda: not p._tasks)


def test_the_button_asks_first(make, asked):  # noqa: F811
    p = make(**ready())
    storage(p)
    assert p._size.isVisible() and p._size.text() == \
        "Make storage 1,000 slots\u2026"
    asked["to"] = False
    click(p._size)
    (text,) = asked["said"]
    for part in ("goes from 440 to 1,000 slots", "becomes the full-size camp",
                 "skip 3 building jobs", "4,500 Greymane Contribution",
                 "2 livestock capacity increases", "in the game instead",
                 "only uses the first 440 slots", "take this back",
                 "nobody has tried this", "keeps a backup"):
        assert part in text
    assert not changes(p)


def test_yes_and_back_before_saving(make, asked):  # noqa: F811
    p = make(**ready())
    storage(p)
    click(p._size)
    assert changes(p) == [
        "Private Storage: 440 \u2192 1,000 slots, with the full-size camp"]
    assert "1,000 slots once you save" in p._room.text()
    assert "load this save in the game" in p._said.text()
    assert p._size.text() == "Keep 440 slots"
    click(p._size)                          # no question for that
    assert not changes(p) and len(asked["said"]) == 1
    assert p._room.text() == "1 of 440 slots used"


def test_only_for_the_jobs_he_didnt_do(make, asked):  # noqa: F811
    p = make(**ready(levels=("lv0", "lv1", "lv2", "lv3", "lv4")))
    storage(p)
    click(p._size)
    assert "from 640 to 1,000" in asked["said"][0]
    assert "skip 1 building job and what you would pay for it" in \
        asked["said"][0]
    assert "the reward for it: 2,000 Greymane Contribution and 1 livestock " \
           "capacity increase." in asked["said"][0]


def test_back_after_saving(make, asked):  # noqa: F811
    p = make(**ready())
    storage(p)
    click(p._size)
    saved(p)
    storage(p)
    assert p._room.text().startswith("1 of 1,000 slots used. CDUMM only uses "
                                     "the first 440 until")
    assert p._size.text() == "Back to 440 slots\u2026"
    click(p._size)
    assert "goes from 1,000 to 440 slots" in asked["said"][-1]
    assert "building jobs that CDUMM skipped" in asked["said"][-1]
    # nobody but CDUMM can have built this one
    assert "yourself in the game?" not in asked["said"][-1]
    assert p._size.text() == "Keep 1,000 slots"
    saved(p)
    storage(p)
    assert p._room.text() == "1 of 440 slots used"


def test_who_built_it_is_asked_once_the_game_saved(make, monkeypatch):  # noqa: F811
    seen_, tick = [], [False]

    def exec_(box) -> int:
        box.show()
        if box._not_me is not None:
            assert not box._not_me.isChecked()
            assert not box.yesButton.isEnabled()
            box._not_me.setChecked(tick[0])
        seen_.append(seen(box))
        yes = box.yesButton.isEnabled()
        box.done(int(yes))
        return int(yes)
    monkeypatch.setattr(B.CampDialog, "exec", exec_)
    p = make(**ready())
    storage(p)
    click(p._size)
    saved(p)
    p._doc = in_the_game(p._doc)
    p._after_edit()
    click(p._size)
    assert "Did you do these jobs yourself in the game?" in seen_[-1]
    assert "press Cancel" in seen_[-1] and not changes(p)
    tick[0] = True
    click(p._size)
    assert "press Cancel" not in seen_[-1] and len(changes(p)) == 1


def test_a_note_that_cant_be_read_is_told(page, asked):  # noqa: F811
    from cdumm.engine import save_editor as S
    p = page(**ready())
    storage(p)
    click(p._size)
    saved(p)
    S._camp_file(p._doc.slot).write_bytes(b"{")
    p._doc = S.open_save(p._doc.slot, p._catalog)
    p._after_edit()
    assert C.UNREAD in p._room.text() and p._size.isHidden()
    assert "only uses the first 440 slots" in p._room.text()
    assert V.size_text(p._doc) == ""


def test_why_it_cant_go_back(make, asked):  # noqa: F811
    p = make(**ready())
    storage(p)
    click(p._size)
    saved(p)
    p._doc = in_the_game(p._doc, turn_on(1000002))
    p._after_edit()
    assert p._room.text() == "1 of 1,000 slots used"
    click(p._size)
    assert breakable(p._said.text()).startswith(breakable(
        "You have the farm at your camp now"))
    assert len(asked["said"]) == 1 and not changes(p)


def test_why_it_isnt_offered(page):  # noqa: F811
    p = page(**ready(without=(1001057,)))
    storage(p)
    assert p._size.isHidden()
    assert "It can have 1,000. The game doesn't offer the last building " \
           "jobs" in p._room.text()
    v = everything(p)
    assert v._size_box.isVisible() and v.size_button.isHidden()
    assert "doesn't offer the last building jobs" in v._size_text.text()


def test_the_offer_beside_everything(page, asked):  # noqa: F811
    p = page(**ready())
    v = everything(p)
    assert v._size_box.isVisible()
    assert "doesn't do this" in v._size_text.text()
    click(v.size_button)
    assert p._doc.storage_next == 1000 and len(asked["said"]) == 1
    assert "It is in your changes" in v._size_text.text()   # at once
    assert v.size_button.text() == "Keep 440 slots"
    click(v.size_button)
    assert not changes(p) and "doesn't do this" in v._size_text.text()


def test_complete_everything_leaves_it(page, asked, monkeypatch):  # noqa: F811
    def yes(box) -> int:
        wait(lambda: box.got is not None)
        return 1
    monkeypatch.setattr(V.EverythingDialog, "exec", yes)
    p = page(**ready())
    v = everything(p)
    click(v.button)
    assert changes(p) and p._doc.camp_change is None and not asked["said"]


def test_no_offer_without_need(page):  # noqa: F811
    p = page()                              # no storage
    assert everything(p)._size_box.isHidden()
    p = page(**with_chest(Y.item(Y.GEM, 900, 3, 0), more=(Y.camp(lv5=1),)))
    assert everything(p)._size_box.isHidden()
    storage(p)
    assert p._size.isHidden() and p._room.text() == "1 of 1,000 slots used"


def test_its_line_leads_to_the_storage(make, asked):  # noqa: F811
    p = make(**ready())
    p._doc.set_camp(True)
    p._go_to(C.CARD)
    assert p._size.isVisible() and p._place_buttons["storage"].isChecked()
    p._doc.undo(p._doc.changes()[0].id)
    assert not changes(p)
