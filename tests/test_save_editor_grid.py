"""The bag, the storage and the worn gear as a grid of slots."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cdumm.engine import mod_maker_data as D
from cdumm.gui.pages.item_grid import LEAST, Slot, SlotGrid
from cdumm.gui.pages.mod_maker_widgets import Pictures

pytestmark = pytest.mark.save_editor


def slot(key: int, **more) -> Slot:
    return Slot(D.ITEMS, key, f"Thing {key}", "", None, **more)


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def grid(_qapp):
    pictures = Pictures(None)
    g = SlotGrid(pictures, "Bag")
    g.resize(500, 300)
    g.show()
    yield g
    g.close()
    g.deleteLater()
    pictures.deleteLater()
    QCoreApplication.processEvents()


def show(g, n: int, free: int = 0) -> None:
    g.entries.show([slot(k) for k in range(n)], set())
    g.set_free(free)
    QCoreApplication.processEvents()


def rect(g, i: int):
    return g.visualRect(g.entries.index(i))


def test_the_slots_fill_the_line_and_go_on_below(grid):
    show(grid, 40)
    n = grid.in_a_line()
    assert n > 3 and grid.gridSize().width() >= LEAST
    assert rect(grid, 1).x() > rect(grid, 0).x()
    assert rect(grid, n - 1).y() == rect(grid, 0).y()
    assert rect(grid, n).x() == rect(grid, 0).x()
    assert rect(grid, n).y() > rect(grid, 0).y()
    assert rect(grid, n - 1).right() <= grid.viewport().width()


def test_a_wider_window_has_more_in_a_line(grid):
    show(grid, 40)
    before = grid.in_a_line()
    grid.resize(900, 300)
    QCoreApplication.processEvents()
    n = grid.in_a_line()
    assert n > before and rect(grid, n - 1).y() == rect(grid, 0).y()


def test_the_free_slots_follow_what_is_there(grid):
    show(grid, 2, free=3)
    free = grid.free_slots()
    assert len(free) == 3
    side = grid.gridSize().width()
    assert [r.x() for r in free] == [2 * side, 3 * side, 4 * side]
    assert not any(r.intersects(rect(grid, i)) for r in free for i in (0, 1))


@pytest.mark.parametrize("used, free", [(0, 200), (13, 200), (100, 9)])
def test_every_free_slot_can_be_scrolled_to(grid, used, free):
    show(grid, used, free)
    bar = grid.verticalScrollBar()
    bar.setValue(bar.maximum())
    QCoreApplication.processEvents()
    n = grid.in_a_line()
    last = grid.free_slots()[-1]
    assert last.x() == (used + free - 1) % n * grid.gridSize().width()
    assert last.bottom() <= grid.viewport().rect().bottom()
    grid.set_free(0)
    assert not grid.free_slots()


def test_free_slots_go_from_right_to_left_too(grid):
    grid.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    show(grid, 1, free=1)
    assert rect(grid, 0).x() > grid.free_slots()[0].x()


def test_a_click_and_the_arrow_keys_choose(grid):
    show(grid, 30)
    got = []
    grid.chosen.connect(got.append)
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton,
                     pos=rect(grid, 2).center())
    QTest.keyClick(grid, Qt.Key.Key_Right)
    QTest.keyClick(grid, Qt.Key.Key_Down)
    assert got == [2, 3, 3 + grid.in_a_line()]


def test_a_click_on_a_free_slot_chooses_nothing(grid):
    show(grid, 1, free=4)
    got = []
    grid.chosen.connect(got.append)
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton,
                     pos=grid.free_slots()[2].center())
    assert got == []


def test_the_slot_shows_its_numbers_and_marks(grid):
    def seen(**more) -> QImage:
        marked = {0} if more.pop("changed", False) else set()
        grid.entries.show([slot(0, **more)], marked)
        QCoreApplication.processEvents()
        return grid.viewport().grab(rect(grid, 0)).toImage()

    plain = seen()
    assert seen(count=1) == plain
    looks = [seen(count=43), seen(refine=3), seen(tag="added"),
             seen(changed=True)]
    assert all(x != plain for x in looks)
    assert all(a != b for i, a in enumerate(looks) for b in looks[:i])


@pytest.mark.parametrize("used", [0, 3, 60])
def test_the_place_is_kept_when_the_grid_is_laid_out_again(grid, used):
    show(grid, used, free=200)
    bar = grid.verticalScrollBar()
    bar.setValue(bar.maximum() - 40)
    was = bar.value()
    grid.updateGeometries()
    assert bar.value() == was
    grid.resize(500, 310)                  # a line of text went away
    QCoreApplication.processEvents()
    assert bar.value() == was
    if used:
        grid.entries.renew([slot(used - 1, count=9)])
        QCoreApplication.processEvents()
        assert bar.value() == was
    grid.set_free(0)
    QCoreApplication.processEvents()
    assert bar.value() <= bar.maximum()


def test_left_and_right_are_left_and_right_in_arabic(grid):
    grid.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    show(grid, 5)
    grid.setCurrentIndex(grid.entries.index(1))
    x = rect(grid, 1).x()
    QTest.keyClick(grid, Qt.Key.Key_Left)
    assert grid.visualRect(grid.currentIndex()).x() < x
    QTest.keyClick(grid, Qt.Key.Key_Right)
    assert grid.visualRect(grid.currentIndex()).x() == x


def test_the_tooltip_says_what_the_sign_means(grid):
    grid.entries.show([slot(0, tag="Moved"), slot(1)], set())
    tips = [grid.entries.index(i).data(Qt.ItemDataRole.ToolTipRole)
            for i in (0, 1)]
    assert "Moved" in tips[0].splitlines()
    assert "Moved" not in tips[1]


def test_a_long_count_stays_inside_its_slot(grid):
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPainter
    out = QImage(200, 60, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    grid.itemDelegate()._number(
        p, QRect(100, 10, 56, 40), "12,345,678", "#ffffff", "#000000",
        Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
    p.end()
    drawn = [x for x in range(200) for y in range(60)
             if out.pixelColor(x, y).alpha()]
    assert drawn and 97 <= min(drawn) and max(drawn) <= 158
