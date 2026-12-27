"""The map in the Save Editor page, on a made-up one through its own
widgets, and the game's painted map (skipped without ``CDUMM_GAME_DIR``, a
game 2.07.03 folder).

Runs headless (offscreen).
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

from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from cdumm.engine import dlc_gate
from cdumm.engine import map_tables as T
from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_map as M
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

GAME = Path("a game")
GROUND, SKY, SEA = (f"{M.TRAVEL}{k}" for k in ("ground", "sky", "sea"))
CHESTS, ORES = f"{M.POINTS}chests", f"{M.POINTS}ores"


class Catalog(P.Catalog):
    game_dir = GAME

    def __init__(self):
        super().__init__()
        book = self._map_book
        # each at a place of its own, to be clicked
        self._map_book = replace(book, points=tuple(
            replace(p, x=-9000 + 900.0 * (i % 14), z=-4000 + 700.0 * (i % 5))
            if p.kind != "ores" else p for i, p in enumerate(book.points)),
            looks={P.NEXUS: ("Abyss Nexus", "none"),
                   P.CHEST: ("Treasure Chest", "none")},
            left_out=((3, "bridges: part of a puzzle"),))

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
def gate(monkeypatch):
    state = {"dlc": P.SHUT_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def page(_qapp, tmp_path, monkeypatch, gate):
    """The page with a made-up save open, on its map."""
    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    for n in (0, 1):
        Y.write_slot(tmp_path / "save" / "1" / f"slot{n}",
                     save=P.save_body())
    p = SaveEditorPage()
    p.cat = Catalog()
    p.game = lambda: (GAME, None, p.cat)
    p.resize(1050, 640)
    p.show()
    wait(lambda: not p._tasks)
    open_map(p)
    yield p
    assert p.stop()
    Y.throw_away(p)


def open_map(p, slot: int = 0) -> None:
    from cdumm.gui.pages.save_editor_page import MAP
    click(p._slots.cards[slot].open)
    wait(lambda: not p._tasks)
    click(p._kind_buttons[MAP])
    ready(p)


def ready(p) -> None:
    wait(lambda: p._map._edits is not None and p._map.loading is None)


def click(b) -> None:
    assert b.isEnabled()
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)


def tick(p, card: str) -> None:
    c = p._map._rows[card].check
    p._map._scroll.ensureWidgetVisible(c)
    QTest.mouseClick(c, Qt.MouseButton.LeftButton, pos=QPoint(8, 12))


def pick(p, card: str, know: int = 0) -> None:
    c = p._map.canvas
    pin = next(x for x in c.pins if x.card == card
               and x.place.point.know == know)
    c.go_to(pin)
    c.selected = None
    QTest.mouseClick(c, Qt.MouseButton.LeftButton,
                     pos=c.to_screen(pin.x, pin.y).toPoint())
    assert c.selected is not None and c.selected.card == card


def said(p, card: str) -> str:
    r = p._map._rows[card]
    return "\n".join(w.text() for w in (r.tag, r.count, r.about, r.held)
                     if not w.isHidden())


def states(p, card: str) -> list[str]:
    return [x.state for x in p._map.canvas.pins if x.card == card]


def test_what_it_says(page):
    p, v = page, page._map
    assert p._side.isHidden() and p._editor.isHidden() and v.isVisible()
    texts = "\n".join(w.text() for w in v._panel.findChildren(QLabel))
    assert "Nobody has tried the rest there yet" in texts
    assert "a quest or challenge checks them" in texts
    assert "Recommended" not in said(p, M.LORE)
    assert "Spoilers:" in said(p, M.LORE)
    for card in (M.LORE, M.AREAS):
        assert "place may still show ???" in said(p, card)
    assert "still show" not in said(p, M.SHOPS)
    assert "Quests and challenges stay as they are" in texts
    assert "3 bridges: part of a puzzle." in texts
    assert v._note.isVisible() and v._note_text.text() == "Not here."
    assert "Recommended" in said(p, M.FOG)
    assert "Some of the map is still covered." in said(p, M.FOG)
    assert "%" not in said(p, M.FOG)    # the game counts something else
    assert "What only The DLC has stays covered" in said(p, M.FOG)
    assert "Opens 1. 1 is there already." in said(p, GROUND)
    # a quest can tell of the story: it's named only for the picked point
    assert "1 left out: a quest you haven't finished" in said(p, GROUND)
    assert "A Long Way" not in texts
    assert said(p, SEA).startswith("Locked: only in The DLC.")
    assert not v._rows[SEA].check.isEnabled()
    assert "1 more only in The DLC: locked." in said(p, CHESTS)
    assert "Adds 1. 1 is there already." in said(p, CHESTS)


def test_with_the_dlc(_qapp, page, gate):
    gate["dlc"] = P.OPEN_DLC
    p, v = page, page._map
    p.close_save()
    wait(lambda: not p._tasks)
    open_map(p)
    assert v._note.isHidden() and v._rows[SEA].check.isEnabled()
    assert v._veils[0].shut is None and v._shut_row.isHidden()


def test_tick_undo_discard_and_save(page):
    from cdumm.gui.pages.world_map_canvas import WANT
    p, v = page, page._map
    before = v.canvas.veil
    tick(p, M.FOG)
    assert p._count.text() == "1 change" and p._save.isEnabled()
    assert v.canvas.veil is not before and v.canvas.veil.gain is not None
    assert states(p, ORES) == []
    tick(p, ORES)
    assert set(states(p, ORES)) <= {WANT, M.HAVE}   # shown to see it
    assert v._filters[ORES].isChecked()
    tick(p, ORES)
    assert p._count.text() == "1 change"
    click(p._discard)
    assert v.canvas.veil is before and not v._rows[M.FOG].check.isChecked()
    click(p._said_button)                           # bring them back
    assert v._rows[M.FOG].check.isChecked()
    click(v._good)
    assert not v._good.isEnabled()
    assert v._good.text() == "Recommended ones ticked"
    assert v._rows[GROUND].check.isChecked()
    assert not v._rows[SKY].check.isChecked()
    old = p._doc
    click(p._save)
    wait(lambda: not p._tasks)
    ready(p)
    assert p._doc is not old and v._doc is p._doc
    assert v._good.text() == "Nothing left to recommend"
    assert "already" in v._rows[GROUND].count.text()
    assert "nothing changes" in v._rows[M.FOG].count.text()
    assert states(p, GROUND).count(M.HAVE) == 2


def test_open_a_single_point(page):
    from cdumm.gui.pages.world_map_canvas import WANT
    p, v = page, page._map
    pick(p, GROUND, P.OPEN)
    assert v._card.isVisible() and v._card_name.text() == "Abyss Nexus"
    assert v._one.text() == "Open this one"
    click(v._one)
    assert v._one.text() == "Leave it closed"
    assert v.canvas.selected.state == WANT
    assert p._doc.changes()[0].text.startswith("Map: Abyss Nexus")
    click(v._one)
    assert p._count.text() == "No changes"
    # by keyboard: Enter on what is picked, Escape puts it away
    v.canvas.setFocus()
    QTest.keyClick(v.canvas, Qt.Key.Key_Return)
    assert p._count.text() == "1 change"
    QTest.keyClick(v.canvas, Qt.Key.Key_Escape)
    assert v._card.isHidden()
    # Show leads back to it, from another part too
    p.show_kind("money")
    p._go_to(f"{M.ONE}{P.OPEN}")
    assert v.isVisible() and v.canvas.selected.place.point.know == P.OPEN
    # with all of them it goes with those
    tick(p, GROUND)
    assert v._one.isHidden() and "with all" in v._card_text.text()
    assert p._doc.map.chosen() == [GROUND]


def test_points_that_cant_be_opened(page):
    p, v = page, page._map
    pick(p, GROUND, P.HELD)
    assert "A Long Way" in v._card_text.text() and v._one.isHidden()
    QTest.keyClick(v.canvas, Qt.Key.Key_Return)
    pick(p, SEA, P.DEEP)
    assert v._card_text.text() == "Not here." and v._one.isHidden()
    pick(p, GROUND, P.KNOWN)
    assert "open in this save already" in v._card_text.text()
    pick(p, SKY, P.SKY)
    assert "the story hasn't opened" in v._card_text.text()
    pick(p, CHESTS)
    assert v._one.isHidden()
    assert p._count.text() == "No changes"


def test_move_zoom_and_filter(page):
    p, v = page, page._map
    c = v.canvas
    c.setFocus()
    start = c.zoom
    QTest.keyClick(c, Qt.Key.Key_Plus)
    assert c.zoom > start
    QTest.keyClick(c, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(c, Qt.Key.Key_Home)
    assert c.zoom == pytest.approx(start)
    # what is under the wheel stays there
    at = QPointF(200, 150)
    under = c.to_map(at)
    QApplication.sendEvent(c, QWheelEvent(
        at, c.mapToGlobal(at), QPoint(), QPoint(0, 240),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False))
    now = c.to_map(at)
    assert abs(now.x() - under.x()) + abs(now.y() - under.y()) < .01
    # a drag picks nothing
    middle = QPointF(c.middle)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(200, 200))
    QTest.mouseMove(c, QPoint(150, 180))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(150, 180))
    assert c.middle.x() > middle.x() and c.selected is None
    # the arrows go from pin to pin
    QTest.keyClick(c, Qt.Key.Key_Home)
    QTest.keyClick(c, Qt.Key.Key_Right)
    first = c.selected
    QTest.keyClick(c, Qt.Key.Key_Right)
    assert first is not None and c.selected.x > first.x
    # a kind that isn't shown can't stay picked
    pick(p, GROUND, P.OPEN)
    v._fold_legend(False)
    click(v._filters[GROUND])
    assert states(p, GROUND) == [] and c.selected is None
    assert v._card.isHidden()


def covered(v, pin) -> bool:
    at = v.canvas.to_screen(pin.x, pin.y).toPoint()
    return any(w.isVisible() and w.geometry().contains(at)
               for w in (v._legend, v._card, v._zoom))


@pytest.mark.parametrize("folded", [False, True])
@pytest.mark.parametrize("size", [(1300, 800), (1500, 900), (1050, 700),
                                  (800, 560)])
def test_nothing_lies_on_what_is_shown(page, size, folded):
    p, v = page, page._map
    c = v.canvas
    for card in (SKY, SEA, CHESTS):
        v._filter(card, True)
    p.resize(*size)
    v._fold_legend(folded)
    for pin in list(c.pins):
        c.pick(None)
        c.fit()
        for n in c.pins:            # the land is beside the open legend
            assert n.place.point.dlc or not v._legend.geometry().contains(
                c.to_screen(n.x, n.y).toPoint()) or folded
        c.pick(pin)
        assert v._card.isVisible() and not covered(v, c.selected)
        assert c.rect().contains(c.to_screen(pin.x, pin.y).toPoint())
    # Show in the list of changes goes the same way
    c.fit()
    v.go_to(f"{M.ONE}{P.OPEN}")
    assert not covered(v, c.selected)


def test_the_map_moves_aside_for_the_legend(page):
    p, v = page, page._map
    p.resize(1300, 800)
    v._fold_legend(True)
    v.canvas.fit()
    wide = v.canvas.zoom
    v._fold_legend(False)
    assert v.canvas.zoom < wide
    v._fold_legend(True)
    assert v.canvas.zoom == pytest.approx(wide)
    v.canvas.zoom_by(2)             # but not once it was moved by hand
    now = v.canvas.zoom
    v._fold_legend(False)
    assert v.canvas.zoom == now


def test_zoomed_right_out_in_a_window_that_grows(page):
    v = page._map
    v.canvas.zoom_by(.001)
    wait(lambda: not v.canvas._sharpen.isActive())
    before = v.canvas.zoom
    page.resize(1900, 1300)
    wait(lambda: not v.canvas._sharpen.isActive())
    assert v.canvas._farthest() > before
    # to a whole pixel of a square
    assert v.canvas.zoom >= v.canvas._farthest() * .98


def test_a_long_reason_fits_on_the_card(page):
    v = page._map
    page.resize(1000, 620)
    pick(page, GROUND, P.OPEN)
    v._card_text.setText("A quest you haven't finished needs this. " * 12)
    v._place_floats()
    assert v._card.height() >= \
        v._card.layout().totalHeightForWidth(v._card.width())
    assert v.canvas.geometry().height() >= v._card.height()


def test_the_card_after_zooming(page):
    v = page._map
    c = v.canvas
    v._filter(ORES, True)
    pin = next(x for x in c.pins if x.card == ORES)
    c.pick(pin)
    assert "more are close by" in v._card_text.text()
    c.zoom_by(50, c.to_screen(pin.x, pin.y))
    wait(lambda: not c._sharpen.isActive() and not c.missing)
    assert c.selected.place.point is pin.place.point
    assert c.selected.many == 1
    assert "close by" not in v._card_text.text()
    c.fit()
    assert c.selected.many > 1 and "close by" in v._card_text.text()


def test_marks_are_only_offered_for_removal_when_there_are_any(page,
                                                               tmp_path):
    p, v = page, page._map
    assert v._rows[M.UNMARK].check.parentWidget().isHidden()
    p.close_save()
    wait(lambda: not p._tasks)
    Y.write_slot(tmp_path / "save" / "1" / "slot0", save=P.save_body(
        marks=[(P.CRESSET, 10, {})]))
    open_map(p)
    assert said(p, M.UNMARK) == "Removes 1.\nMarks you found yourself stay."
    tick(p, f"{M.POINTS}ruins")
    row = v._rows[M.UNMARK]
    assert not row.check.isEnabled() and "together with" in row.count.text()


def test_marks_that_are_removed_show_it(page, tmp_path):
    from cdumm.gui.pages.world_map_canvas import GONE
    p, v = page, page._map
    hints = f"{M.POINTS}ruins"
    p.close_save()
    wait(lambda: not p._tasks)
    Y.write_slot(tmp_path / "save" / "1" / "slot0", save=P.save_body(
        marks=[(P.CRESSET, 10, {}), (P.CRESSET, 11, {"_isCompleted": 1}),
               (P.NEXUS, 5, {}), (P.NEXUS, 6, {})]))
    open_map(p)
    assert v._gone_row.isHidden() and not states(p, hints)
    tick(p, M.UNMARK)
    assert not v._gone_row.isHidden()
    assert sorted(states(p, hints)) == sorted([GONE, M.HAVE, M.ADD])
    pin = next(x for x in v.canvas.pins if x.state == GONE)
    assert pin.place.point.uuid == P.uuid(10)
    assert v._pin_text(pin).endswith("Removed when you save")
    v.canvas.pick(pin)
    assert v._card_text.text() == "It's removed when you save."
    v.grab()                            # it can be drawn, small and big
    v.canvas.go_to(pin)
    v.grab()
    pick(p, GROUND, P.HELD)             # that of a nexus is said there
    assert "It can't be opened" in v._card_text.text()
    assert "grey question mark is removed" in v._card_text.text()
    pick(p, GROUND, P.OPEN)
    assert "grey question mark is removed" in v._card_text.text()
    click(v._one)                       # opened, it stays
    assert "question mark" not in v._card_text.text()
    tick(p, M.UNMARK)
    assert GONE not in states(p, hints) and v._gone_row.isHidden()
    # Show leads to them
    tick(p, M.UNMARK)
    v._filter(hints, False)
    p._go_to(M.UNMARK)
    assert GONE in states(p, hints)


def test_a_clean_up_with_nothing_left_can_be_unticked(page, tmp_path):
    p, v = page, page._map
    p.close_save()
    wait(lambda: not p._tasks)
    Y.write_slot(tmp_path / "save" / "1" / "slot0", save=P.save_body(
        marks=[(P.NEXUS, 5, {})]))
    open_map(p)
    tick(p, M.UNMARK)
    tick(p, GROUND)
    row = v._rows[M.UNMARK]
    assert "you're opening, so they stay" in row.count.text()
    assert row.check.isChecked() and row.check.isEnabled()
    assert p._count.text() == "1 change"
    tick(p, M.UNMARK)
    assert not row.check.isChecked() and not row.check.isEnabled()


def test_the_hints_say_what_they_are(page):
    from cdumm.gui.pages.world_map_canvas import WANT
    p, v = page, page._map
    hints = f"{M.POINTS}ruins"
    text = said(p, hints)
    assert "Adds 3." in text and "Recommended" not in text
    assert "only when that Cresset's challenge is finished" in text
    assert "Journal part" in text
    tick(p, hints)
    assert [v._state(hints, x) for x in v._edits.places(hints)] == [WANT] * 3


def test_the_dlcs_points_without_its_files(page):
    p, v = page, page._map
    p.close_save()
    wait(lambda: not p._tasks)
    book = p.cat._map_book
    p.cat._map_book = replace(book, points=tuple(
        x for x in book.points if not x.dlc))
    open_map(p)
    assert said(p, SEA).startswith("Locked: only in The DLC.")
    assert v._filters[SEA].text().endswith("(locked)")
    assert not v._filters[SEA].isEnabled()


def test_a_game_that_was_updated_is_read_again(page, monkeypatch):
    p = page
    old, new = p.cat, Catalog()
    monkeypatch.setattr(dlc_gate, "changed", lambda c: c is old)
    monkeypatch.setattr(D, "load_catalog", lambda *_a, **_k: new)
    p.close_save()
    wait(lambda: not p._tasks)
    open_map(p)
    assert p._catalog is new and p._map._art_of is new


def test_the_plain_map_in_every_language():
    from cdumm.gui.pages.world_map_canvas import SEA as WATER
    from cdumm.gui.pages.world_map_canvas import QColor, _region_picture
    book = replace(P.book(), regions={7: "Stadt", 8: "Au\u00dferhalb"},
                   away=frozenset({8}))
    im, sea = _region_picture(book), QColor(WATER).rgb()
    assert im.pixel(0, 0) != sea
    assert im.pixel(im.width() - 1, im.height() - 1) == sea


def test_near_ones_are_one_pin(page):
    v = page._map
    v._filter(ORES, True)
    pins = [x for x in v.canvas.pins if x.card == ORES]
    assert len(pins) == 1 and pins[0].many > 1
    assert "more close by" in v._pin_text(pins[0])
    assert v.canvas.region(1700, 100) == "Town"


def test_every_size_and_no_pictures(page):
    p, v = page, page._map
    assert not v._art.painted and v._art.regions is not None
    for size in ((900, 600), (1700, 950), (760, 480), (1050, 700)):
        p.resize(*size)
        QApplication.processEvents()
        pick(p, GROUND, P.OPEN)
        room = v.canvas.rect()
        assert room.contains(v._zoom.geometry())
        assert room.contains(v._card.geometry())
        assert room.contains(v._legend.geometry())
        assert not v._card.geometry().intersects(v._zoom.geometry())
        inner = v._scroll.widget()
        assert inner.width() <= v._scroll.viewport().width()
        p.grab()
        wait(lambda: not v.canvas.missing)


def test_another_save_while_it_reads(page, monkeypatch):
    """The map that comes in is the one of the save that is open."""
    p, v = page, page._map
    real = S.OpenSave.open_map

    def slow(self, *a):
        time.sleep(.3)
        return real(self, *a)
    monkeypatch.setattr(S.OpenSave, "open_map", slow)
    p.close_save()
    wait(lambda: not p._tasks)
    click(p._slots.cards[0].open)
    wait(lambda: not p._tasks)
    p.show_kind("map")
    first = p._doc
    assert v.loading is not None
    p.close_save()
    wait(lambda: not p._tasks)
    click(p._slots.cards[1].open)
    wait(lambda: not p._tasks)
    p.show_kind("map")
    ready(p)
    assert v._doc is p._doc is not first and v._edits is p._doc.map


def test_no_game_and_no_map(_qapp, page, monkeypatch):
    v = page._map
    v.show_map(page._doc, None)
    assert "Choose your Crimson Desert folder" in v._wait_text.text()
    monkeypatch.setattr(S.OpenSave, "open_map", lambda *_a: None)
    v.show_map(page._doc, Catalog())
    wait(lambda: v.loading is None)
    assert "couldn't read the map" in v._wait_text.text()


# ── the game's own ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def real(_qapp, tmp_path_factory):
    folder = os.environ.get("CDUMM_GAME_DIR", "")
    if not folder:
        pytest.skip("CDUMM_GAME_DIR is not set")
    from cdumm.gui.pages.world_map_canvas import load_art
    cat = D.load_catalog(folder, cdmods=tmp_path_factory.mktemp("cdmods"))
    book = T.load_map(cat)
    art = load_art(cat, book)
    if not art.painted:
        pytest.skip("this game folder has no pictures")
    return book, art


def _on_land(art, points, dx: float = 0, stretch: float = 1) -> int:
    from cdumm.gui.pages import world_map_canvas as C
    n = 0
    for px, py in points:
        x = ((px - C._LEFT) * stretch + dx) / C._SQUARE
        y = ((py - C._TOP) * stretch) / C._SQUARE
        got = art.layers["land"].get((int(x), int(y)), 0)
        if isinstance(got, QImage):
            got = got.pixelColor(int(x % 1 * C._KEPT) + C._MORE,
                                 int(y % 1 * C._KEPT) + C._MORE).red()
        n += got >= 128
    return n


def test_the_painted_map_lies_where_its_things_are(real):
    book, art = real
    spots = [p.pixel for p in book.points if not p.dlc]
    here = _on_land(art, spots)
    assert here > .95 * len(spots)
    for off in ({"dx": -12}, {"dx": 12}, {"stretch": .99}, {"stretch": 1.01}):
        assert _on_land(art, spots, **off) < here


def test_the_things_have_the_games_names_and_icons(real):
    book, art = real
    types = {p.type for p in book.points}
    assert types <= set(book.looks) and types <= set(art.icons)
    assert all(name for name, _picture in book.looks.values())
    assert set(art.layers) == {"land", "height", "mountain", "road", "wagon"}


def test_squares_meet(real):
    """Beside each other the squares go on without a step."""
    from cdumm.gui.pages.world_map_canvas import paint_square
    _book, art = real
    for side in (61, 180, 400):
        a, b = (paint_square(art, x, 12, side) for x in (9, 10))
        step = sum(abs(a.pixelColor(side - 1, y).lightness()
                       - b.pixelColor(0, y).lightness())
                   for y in range(side)) / side
        inside = sum(abs(a.pixelColor(side - 2, y).lightness()
                         - a.pixelColor(side - 1, y).lightness())
                     for y in range(side)) / side
        assert step < inside + 6
