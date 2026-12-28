"""The bag as the game shows it: the worn gear, the details and the slots
next to each other, the groups, and what can only be looked at.

Runs headless (offscreen) on made-up saves; what a slot shows of an item is
tested with the engine.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QWidget

from cdumm import i18n
from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_look as K
from cdumm.gui.pages import save_editor_page as SP
from cdumm.gui.pages import slot_art as A
from cdumm.gui.pages.item_grid import GroupBar, Slot, SlotGrid
from cdumm.gui.pages.mod_maker_widgets import Pictures
from cdumm.gui.pages.worn_view import WornView
from tests import save_editor_synthetic as Y
from tests import test_save_look as L

pytestmark = pytest.mark.save_editor
WIDE, NARROW = 1300, 1000


class Catalog(L.Catalog):
    def picture(self, _key, _size=96):
        return None


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def rtl(_qapp):
    _qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    yield
    _qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def wait(until, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        assert time.monotonic() < end, "timed out"


def spin() -> None:
    for _ in range(3):
        QApplication.processEvents()


@pytest.fixture
def make(_qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    pages = []

    def make(width: int = WIDE, items=None, height: int = 800):
        Y.write_slot(tmp_path / "save" / "123" / "slot0",
                     save=L._body(items))
        p = SP.SaveEditorPage()
        pages.append(p)
        p.game = lambda: (Path("a game"), None, Catalog())
        p.resize(width, height)
        p.show()
        wait(lambda: not p._tasks)
        QTest.mouseClick(p._slots.cards[0].open, Qt.MouseButton.LeftButton)
        wait(lambda: not p._tasks)
        assert p._doc is not None, p._said.text()
        p.show_kind("bag")
        spin()
        return p
    yield make
    for p in pages:
        assert p.stop()
        Y.throw_away(p)


def titles(p) -> list[str]:
    m = p._list.entries
    return [m.index(i).data(m.EntryRole).title for i in range(m.rowCount())]


def thing(p, title: str, of: str = "listed"):
    got = getattr(p._doc, of)
    return next(it for it in (got() if callable(got) else got)
                if it.title == title)


def words(w) -> list[str]:
    spin()
    return [x.text() for x in w.findChildren(QLabel) if x.isVisible()]


def place(p, w):
    """Where ``w`` is in the page, from the left edge to the right one."""
    x = w.mapTo(p, w.rect().topLeft()).x()
    return x, x + w.width()


# ── the parts ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("width", [1150, WIDE, 1900])
def test_a_wide_page_has_the_worn_gear_the_details_and_the_slots(make, width):
    p = make(width)
    at = [place(p, w) for w in (p._worn, p._editor, p._side)]
    assert p.width() == width and at[0][0] >= 0 and at[-1][1] <= width
    assert at[0][1] < at[1][0] and at[1][1] < at[2][0]
    assert p._kind_buttons["worn"].isHidden()


@pytest.mark.parametrize("width", [NARROW, 1149])
def test_a_narrow_page_has_the_worn_gear_as_a_part_of_its_own(make, width):
    p = make(width)
    assert p.width() == width and p._worn.isHidden()
    at = [place(p, w) for w in (p._editor, p._side)]
    assert at[0][1] < at[1][0] and at[1][1] <= width
    QTest.mouseClick(p._kind_buttons["worn"], Qt.MouseButton.LeftButton)
    spin()
    assert p._side.isHidden() and not p._worn.isHidden()
    at = [place(p, w) for w in (p._worn, p._editor)]
    assert at[0][1] < at[1][0] and at[1][1] <= width


def test_the_storage_has_the_details_and_the_slots(make):
    p = make()
    p.show_kind("storage")
    spin()
    assert p._worn.isHidden()
    assert place(p, p._editor)[1] < place(p, p._side)[0]


def test_right_to_left_is_the_other_way_round(rtl, make):
    p = make()
    at = [place(p, w) for w in (p._side, p._editor, p._worn)]
    assert at[0][0] >= 0 and at[-1][1] <= p.width()
    assert at[0][1] < at[1][0] and at[1][1] < at[2][0]
    # the character has the same hands in every language
    slots = {s.place.slot: s for s in p._worn.ring.slots}
    left = min(K.PLACES, key=lambda x: x.x)
    right = max(K.PLACES, key=lambda x: x.x)
    assert slots[left.slot].x() < slots[right.slot].x()


def test_a_page_that_gets_narrower_keeps_the_worn_thing_in_sight(make):
    p = make()
    slot = next(s for s in p._worn.ring.slots
                if s.item is not None and s.item.worn)
    slot.click()
    title = slot.item.title
    assert p._kind == "bag" and p._editor.model.title == title
    p.resize(NARROW, 800)
    spin()
    assert p._kind == "worn" and not p._worn.isHidden()
    assert p._editor.model.title == title
    p.resize(WIDE, 800)
    spin()
    assert p._kind == "bag" and p._editor.model.title == title
    assert slot.isChecked()
    p.show_kind("money")
    p.resize(NARROW, 800)
    spin()
    assert p._kind == "money" and p._worn.isHidden()


# ── the groups ─────────────────────────────────────────────────────────


def test_a_group_shows_what_the_game_puts_in_it(make):
    p = make()
    everything = titles(p)
    assert [t.text() for t in p._groups.tabs][:2] == ["All", "Equipment"]
    assert p._group_name.text() == "All"
    QTest.mouseClick(p._groups.tabs[1], Qt.MouseButton.LeftButton)
    assert titles(p) == ["Buckler"] and p._group_name.text() == "Equipment"
    assert not p._list.free()
    p._groups.tabs[0].click()
    assert titles(p) == everything


def test_the_groups_can_be_reached_with_the_keyboard(make):
    p = make()
    p.activateWindow()
    tabs = p._groups.tabs
    assert [t.focusPolicy() == Qt.FocusPolicy.StrongFocus
            for t in tabs] == [True] + [False] * 5
    assert all(t.accessibleName() and t.toolTip() for t in tabs)
    tabs[0].setFocus()
    QTest.keyClick(tabs[0], Qt.Key.Key_Right)
    if not tabs[1].isChecked():             # the arrow only moves the focus
        QTest.keyClick(tabs[1], Qt.Key.Key_Space)
    assert p._group == tabs[1].group.key


def test_the_search_says_when_another_group_has_it(make):
    p = make()
    p._groups.tabs[1].click()
    p._search.setText("wool")
    assert titles(p) == [] and not p._found.isHidden()
    assert p._found.text() == \
        "Nothing here has that name. In other groups: 1."
    p._groups.tabs[0].click()
    assert titles(p) == ["Wool"] and p._found.isHidden()


def test_a_change_in_another_group_is_shown(make):
    p = make()
    it = thing(p, "Wool")
    p._groups.tabs[1].click()
    p._go_to(it.id)
    assert p._group == K.ALL and p._editor.model.title == "Wool"
    assert p._list.current_key() is not None


def test_without_pictures_the_groups_are_words(_qapp):
    art = A.SlotArt()
    bar = GroupBar(art)
    groups = [K.Group(i, f"A long group name {i}", f"none_{i}")
              for i in range(6)]
    bar.resize(300, 100)
    bar.show_groups(groups)
    bar._place()
    assert not bar.pictured()
    for t in bar.tabs:
        assert bar.rect().contains(t.geometry())
        assert t.width() >= t.fontMetrics().horizontalAdvance(t.text())
    im = QImage(16, 16, QImage.Format.Format_ARGB32)
    im.fill(Qt.GlobalColor.white)
    art.put({g.sprite: im for g in groups})
    assert bar.pictured() and len({t.y() for t in bar.tabs}) == 1
    bar.deleteLater()


# ── what can only be looked at ─────────────────────────────────────────


@pytest.mark.parametrize("of, title, about", [
    ("special", "Buckler", "Special Goods"), ("key_items", "Note",
                                              "Key Item")])
def test_special_goods_and_key_items_can_only_be_looked_at(make, of, title,
                                                           about):
    p = make()
    it = thing(p, title, of)
    p._go_to(it.id)
    m = p._editor.model
    assert m.title == title and m.internal == about and not any(
        c.settings for c in m.cards)
    assert any("CDUMM only shows this item" in w for w in words(p._editor))
    assert p._move.isHidden()
    p.move_item()
    assert not p._doc.changes() and p._doc.item(it.id) is not None
    slot = p._list.currentIndex()
    p._list.entries.show(p._in_group(p._entries()["bag"]), set())
    assert slot.row() < 4                   # they go first


def test_what_the_game_writes_about_it_is_there(make, monkeypatch):
    p = make()
    monkeypatch.setattr(K, "describe", lambda _c, key: f"About {key}")
    p._go_to(thing(p, "Wool").id)
    assert f"About {L.WOOL}" in words(p._editor)
    # what is in a letter that wasn't read is for the game to say
    p._go_to(thing(p, "Note", "key_items").id)
    assert not any(w.startswith("About") for w in words(p._editor))


def test_the_games_text_is_plain(monkeypatch):
    class Some:
        text = "A sword.<br/>It gives {Staticinfo:Knowledge:Hp#Health}."

        def item_text(self, _n):
            return self.text
    monkeypatch.setattr(K, "look", lambda _c, _k: K.Look(about=3))
    some = Some()
    assert K.describe(some, 1) == "A sword. It gives Health."
    some.text = "It has {0} left."
    assert K.describe(some, 1) == ""


# ── the worn gear ──────────────────────────────────────────────────────


def test_each_worn_slot_can_be_reached_and_says_what_it_holds(make):
    p = make()
    slots = p._worn.ring.slots
    assert len([s for s in slots if not s.listed]) == len(K.PLACES)
    assert all(s.accessibleName() for s in slots)
    held = {s.item.title: s for s in slots
            if s.item is not None and s.item.worn}
    # nothing worn is left out, whatever slot it says it is in
    assert len([s for s in slots if s.item is not None and s.item.worn]) \
        == len(p._doc.worn)
    assert "Refine level 10" in held["Buckler"].accessibleName()
    assert held["Two Uses"].listed and not held["Buckler"].listed
    assert "empty" in next(s for s in slots
                           if s.item is None).accessibleName()
    assert sum(s.focusPolicy() == Qt.FocusPolicy.StrongFocus
               for s in slots) == 1
    held["Note"].setFocus()
    assert held["Note"].focusPolicy() == Qt.FocusPolicy.StrongFocus \
        or not held["Note"].hasFocus()
    held["Note"].click()
    assert p._editor.model.title == "Note" and p._move.isHidden()
    p.move_item()
    assert not p._doc.changes()
    for a in slots:
        assert p._worn.ring.rect().contains(a.geometry())


def test_an_empty_slot_says_so(make):
    p = make()
    s = next(s for s in p._worn.ring.slots if s.item is None)
    s.click()
    assert p._editor.model is None
    assert s.accessibleName() in words(p._editor)


def test_the_bag_and_the_worn_gear_have_one_chosen_thing(make):
    p = make()
    s = next(s for s in p._worn.ring.slots
             if s.item is not None and s.item.worn)
    s.click()
    assert p._list.current_key() is None and s.isChecked()
    p._list.setCurrentIndex(p._list.entries.index(0))
    assert not s.isChecked() and p._part() == "bag"
    assert p._editor.model.title == titles(p)[0]


def test_the_search_dims_the_worn_gear(make):
    p = make()
    p._search.setText("buckler")
    assert {s.item.title for s in p._worn.ring.slots if s.found} == \
        {"Buckler"}
    p._search.clear()
    assert all(s.found for s in p._worn.ring.slots)


def ammo_slot(p):
    return next(s for s in p._worn.ring.slots if s.place.slot == K.AMMO)


def with_arrows(p, monkeypatch, title: str = "Wool") -> str:
    """Let the slot of the arrows show a stack in the bag."""
    card = thing(p, title).id
    monkeypatch.setattr(p._doc, "_ammo", card)
    p._after_edit()
    assert ammo_slot(p).item.id == card
    return card


@pytest.mark.parametrize("width", [NARROW, WIDE])
def test_the_arrow_keys_walk_past_the_arrows(make, monkeypatch, width):
    p = make(width)
    p.activateWindow()
    if width == NARROW:
        p.show_kind("worn")
    kind = p._kind
    card = with_arrows(p, monkeypatch)
    p._groups.tabs[1].click()
    p._search.setText("buckler")
    slots = {s.place.slot: s for s in p._worn.ring.slots}
    for start, key, then in ((9, Qt.Key.Key_Down, 13),
                             (13, Qt.Key.Key_Up, 9)):
        slots[start].setFocus()
        slots[start].click()
        QTest.keyClick(slots[start], key)
        assert ammo_slot(p).isChecked() and p._card() == card
        assert p._editor.model.title == "Wool" and p._move.isHidden()
        assert p._kind == kind and not p._worn.isHidden()
        assert p._search.text() == "buckler"
        assert p._group == p._groups.tabs[1].group.key
        QTest.keyClick(ammo_slot(p), key)
        assert slots[then].isChecked()


@pytest.mark.parametrize("how", ["mouse", Qt.Key.Key_Space,
                                 Qt.Key.Key_Return])
def test_choosing_the_arrows_goes_to_them_in_the_bag(make, monkeypatch, how):
    p = make(NARROW)
    p.show_kind("worn")
    card = with_arrows(p, monkeypatch)
    if how == "mouse":
        QTest.mouseClick(ammo_slot(p), Qt.MouseButton.LeftButton)
    else:
        QTest.keyClick(ammo_slot(p), how)
    assert p._kind == "bag" and p._card() == card
    assert p._list.current_key() is not None


def test_the_arrows_can_be_changed_and_lost_while_they_are_shown(
        make, monkeypatch):
    p = make()
    card = with_arrows(p, monkeypatch, "Oats")
    p._choose_worn(K.AMMO)
    p._on_text(D.ITEM_CARD, S.COUNT, "7")
    assert p._card() == card and p._doc.item(card).count == 7
    assert ammo_slot(p).isChecked() and ammo_slot(p).item.count == 7
    p.resize(NARROW, 800)
    spin()
    assert p._kind == "worn" and p._card() == card
    monkeypatch.setattr(p._doc, "_ammo", None)
    p._after_edit()
    assert p._card() == "" and p._editor.model is None


def test_the_search_finds_the_arrows(make, monkeypatch):
    p = make()
    with_arrows(p, monkeypatch)
    p._search.setText("wool")
    assert ammo_slot(p).found
    p._search.setText("buckler")
    assert not ammo_slot(p).found


def test_a_wide_page_says_what_was_found_in_the_worn_gear(make):
    p = make()
    p._choose(p._list.entries.keys()[0])
    worn = next(it for it in p._doc.worn if it.title == "Two Uses")
    p._search.setText(worn.title)
    assert titles(p) == [] and not p._found.isHidden()
    assert p._found.text() == "Nothing here has that name. Worn gear: 1."
    QTest.keyClick(p._search, Qt.Key.Key_Return)
    assert p._editor.model.title == worn.title and p._part() == "worn"
    # the button says it in a narrow one
    p.show_kind("bag")
    p.resize(NARROW, 800)
    spin()
    p.show_kind("bag")
    assert p._found.text() == "Nothing here has that name."


def test_tab_goes_from_the_search_to_the_groups_and_the_slots(make):
    p = make()
    p.activateWindow()
    p._go_to(thing(p, "Oats").id)
    spin()                                  # its settings are on screen now
    p._search.setFocus()
    parts = (("search", p._search), ("worn", p._worn), ("groups", p._groups),
             ("slots", p._list), ("details", p._editor), ("move", p._move))
    seen = []
    for back in (False, True):
        for _ in range(40):
            at = QApplication.focusWidget()
            name = next((n for n, w in parts
                         if w is at or w.isAncestorOf(at)), "")
            if not name:
                break
            if name not in seen[-1:]:
                seen.append(name)
            QTest.keyClick(at, Qt.Key.Key_Backtab if back
                           else Qt.Key.Key_Tab)
        p._move.setFocus()
    names = [n for n, _w in parts]
    assert seen == [*names, *names[-2::-1]]


# ── under the slots, and the count ─────────────────────────────────────


def test_the_numbers_under_the_slots(make):
    p = make()
    assert p._keys.text() == "Key Items: 3"
    fill = p._doc.fill()
    assert fill.split > fill.things and not fill.tight
    assert p._room.text() == (
        f"{fill.split} of {p._doc.bag_size} slots used. "
        "The game counts large stacks as several slots.")
    assert p._list.free() == p._doc.bag_size - fill.split
    p.show_kind("storage")
    assert p._keys.isHidden()


def test_a_bag_the_game_calls_full_has_no_free_slots(make):
    p = make(items=[Y.item(Y.OATS, 25, 100 * 60, 0)])
    assert p._doc.fill().tight and not p._list.free()
    assert p._room.text() == (
        f"{p._doc.fill().split} slots are taken, but the bag only has "
        f"{p._doc.bag_size}. The game counts large stacks as several slots. "
        "These take the most: Oats (60). In the game you can't pick up new items until enough slots are "
        "free.")


def test_a_lot_of_money_says_how_many_slots_it_takes(make):
    p = make()
    p.show_kind("money")

    def said() -> list[str]:
        return [n for n in p._model().notes if "counts this money" in n]
    p._doc.set(S.MONEY, S.MONEY, 100_000)
    assert not said()                       # one slot, like anything else
    p._on_text(D.ITEM_CARD, SP.SILVER, "99480")
    assert said() == [
        ("The game counts this money as 100 slots of the bag, one for every "
         "1,000 Silver.")]
    wait(lambda: any("as 100 slots" in w for w in words(p._editor)))
    p._on_text(D.ITEM_CARD, SP.SILVER, "900")
    wait(lambda: not any("this money as" in w for w in words(p._editor)))


def test_a_count_over_the_stack_size_says_what_the_game_does(make):
    p = make()
    p._go_to(thing(p, "Oats").id)

    def hint() -> str:
        return next(s.hint for c in p._model().cards for s in c.settings
                    if s.name == S.COUNT)
    assert "stack size" not in hint()
    p._on_text(D.ITEM_CARD, S.COUNT, "100")
    assert "stack size" not in hint()
    p._on_text(D.ITEM_CARD, S.COUNT, "950")
    assert "stack size" in hint() and "as 10 slots" in hint()
    assert any("as 10 slots" in w for w in words(p._editor))
    assert p._list.current_key() is not None


# ── drawing ────────────────────────────────────────────────────────────


def drawn(draw) -> QImage:
    im = QImage(84, 84, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(0)
    p = QPainter(im)
    draw(p)
    p.end()
    return im


def test_what_the_game_shows_can_be_told_apart_without_its_pictures(_qapp):
    art, pictures = A.SlotArt(), Pictures(None)
    r = QRectF(0, 0, 84, 84)
    got = [drawn(lambda p, s=s: art.thing(p, r, s, None))
           for s in (K.Shown(), K.Shown(colour=K.KEY),
                     K.Shown(colour=K.SPECIAL), K.Shown(colour=K.TRADE),
                     K.Shown(count=1), K.Shown(refine=3),
                     K.Shown(refine=10), K.Shown(new=True),
                     K.Shown(unread=True))]
    assert all(a != b for i, a in enumerate(got) for b in got[:i])
    round_, square = (next(x for x in K.PLACES if x.round == want)
                      for want in (True, False))
    for at in (round_, square):
        empty, full, socket = (drawn(lambda p, s=s, at=at: art.worn(
            p, r, at, s, pictures, None)) for s in (
                None, K.Shown(refine=2), K.Shown(sockets=(None, None))))
        assert empty != full and socket != full
    pictures.deleteLater()


def test_a_thing_without_a_picture_has_no_question_mark(_qapp, monkeypatch):
    """That sign says it wasn't read yet."""
    names = []
    art, pictures = A.SlotArt(), Pictures(None)
    monkeypatch.setattr(art, "sprite", lambda _p, name, *_a: names.append(
        name) or False)
    monkeypatch.setattr(A, "draw_stand_in",
                        lambda _p, kind, _r: names.append(kind))
    r = QRectF(0, 0, 84, 84)
    drawn(lambda p: art.thing(p, r, K.Shown(tabs=(18163,)), None))
    assert names == ["cd_uitexture_tab_icon_inventory_Document", D.LOOT]
    names.clear()
    drawn(lambda p: art.worn(p, r, K.PLACES[0], K.Shown(), pictures, None))
    assert names == [K.PLACES[0].sprite, D.LOOT]
    assert K.Shown().stand_in in K.sprites()
    pictures.deleteLater()


@pytest.mark.parametrize("direction", [Qt.LayoutDirection.LeftToRight,
                                       Qt.LayoutDirection.RightToLeft])
def test_the_scroll_bar_covers_no_slot(_qapp, direction):
    host = QWidget()
    pictures = Pictures(None)
    g = SlotGrid(pictures, "Bag", host)
    host.resize(457, 400)
    g.resize(457, 400)
    host.show()
    host.setLayoutDirection(direction)      # after it was made, too
    g.entries.show([Slot(D.ITEMS, n, "Thing", "", n) for n in range(200)],
                   set())
    spin()
    view = g.viewport().geometry()
    assert view.left() <= 5 and g.width() - view.right() - 1 >= 8
    host.close()
    host.deleteLater()
    pictures.deleteLater()


def test_a_full_grid_is_painted_at_once(_qapp):
    pictures = Pictures(None)
    g = SlotGrid(pictures, "Bag")
    pic = QPixmap(96, 96)
    pic.fill(QColor("#884422"))
    pictures.get = lambda *_a: pic
    g.resize(560, 700)
    g.show()
    g.entries.show([Slot(D.ITEMS, n, f"Thing {n}", "", n, look=K.Shown(
        count=n, refine=n % 11, new=True)) for n in range(1, 300)], set())
    g.viewport().grab()
    took = []
    for _ in range(10):
        start = time.perf_counter()
        g.viewport().grab()
        took.append(time.perf_counter() - start)
    # 5 ms on a slow PC; this only finds one that is far off
    assert min(took) < .06
    g.close()
    g.deleteLater()
    pictures.deleteLater()


def test_the_worn_view_without_a_save(_qapp):
    v = WornView(A.SlotArt(), Pictures(None))
    v.resize(300, 400)
    v.show()
    spin()
    assert v.current() is None and v.said() == ""
    v.close()
    v.deleteLater()


# ── little room ────────────────────────────────────────────────────────


@pytest.mark.parametrize("size", [(744, 640), (950, 650), (1150, 700)])
def test_the_count_is_in_sight_in_a_small_window(make, monkeypatch, size):
    monkeypatch.setattr(K, "describe", lambda *_a: "A long story. " * 40)
    p = make()
    p.resize(*size)
    p._go_to(thing(p, "Oats").id)
    QTest.qWait(50)
    view = p._editor.viewport()
    field = next(w for w in p._editor.findChildren(QLineEdit)
                 if w.isVisibleTo(p))
    assert field.mapTo(view, field.rect().bottomLeft()).y() < view.height()
    told = next(w for w in p._editor.findChildren(QLabel)
                if w.text().startswith("A long story."))
    assert told.mapTo(view, QPoint()).y() > field.mapTo(view, QPoint()).y()


def test_a_low_window_leaves_out_the_title_of_the_settings(make):
    p = make()
    p.resize(744, 640)
    for name in ("Oats", "Oats"):       # new each time, at the same size
        p._show_item()
        p._go_to(thing(p, name).id)
        QTest.qWait(50)
        assert p._editor.height() < 330 and not p._editor._title.isVisible()
    p.resize(1500, 900)
    QTest.qWait(50)
    assert p._editor._title.isVisible()


def test_drawn_pictures_are_kept_up_to_a_size(_qapp, monkeypatch):
    monkeypatch.setattr(A, "KEPT", 100 * 100 * 4 * 3)
    art = A.SlotArt()
    for i in range(10):
        art._keep((i,), lambda: QPixmap(100, 100))
        assert art._held == 40_000 * len(art._kept) <= A.KEPT


def test_the_view_only_note_follows_the_language(make):
    p = make()
    p._go_to(p._doc.key_items[0].id)
    english = p._model().sections[0].title
    i18n.load("de")
    try:
        assert p._model().sections[0].title != english
    finally:
        i18n.load("en")


def test_the_field_stays_in_sight_while_a_big_count_is_typed(make):
    p = make()
    p.resize(744, 640)
    p._go_to(thing(p, "Oats").id)
    QTest.qWait(50)
    field = next(w for w in p._editor.findChildren(QLineEdit)
                 if w.isVisibleTo(p))
    p.activateWindow()
    field.setFocus()
    field.selectAll()
    QTest.keyClicks(field, "9999")
    QTest.qWait(50)
    view = p._editor.viewport()
    assert 0 <= field.mapTo(view, QPoint()).y()
    assert field.mapTo(view, field.rect().bottomLeft()).y() < view.height()


def test_the_name_has_the_same_letters_after_a_small_window(make):
    p = make()
    p._go_to(thing(p, "Oats").id)
    p.resize(1500, 900)
    QTest.qWait(50)
    was = QFont(p._editor._name.words.font())
    p.resize(950, 640)
    QTest.qWait(50)
    small = p._editor._name.words.font()
    assert small.pixelSize() < was.pixelSize()
    assert (small.families(), small.weight()) == (was.families(),
                                                  was.weight())
    p.resize(1500, 900)
    QTest.qWait(50)
    assert p._editor._name.words.font() == was
