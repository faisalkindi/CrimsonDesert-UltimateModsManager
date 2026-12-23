"""The mod maker's screen (``mod_maker_view``) on made-up data: loading,
typing, the list of changes, making and saving, and shutting down.

Runs headless (offscreen); the data side has its own tests.
"""
from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QEventLoop, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D

SHOP, BOTH_SHOP, DLC_SHOP, LOOT = 100, 101, 102, 200
ITEMS = {1: ("Money_Copper", "Copper"), 10: ("Arrow_Normal", "Arrow"),
         11: ("Food_Bread", "Bread"), 12: ("Food_Wine", "Wine")}
ROWS = {
    (D.SHOPS, SHOP): [
        D.Row(0, 10, D.BUY, {"stock": 60}), D.Row(0, 11, D.BUY, {"stock": 5}),
        D.Row(9, 77, D.BUY, {"stock": 9}),
        D.Row(0, 1, D.SELL, {"stock": D.NO_NUMBER})],
    (D.SHOPS, BOTH_SHOP): [D.Row(0, 1, D.SELL, {"stock": D.NO_NUMBER})],
    (D.SHOPS, DLC_SHOP): [D.Row(0, 10, D.BUY, {"stock": 3})],
    (D.LOOT, LOOT): [
        D.Row(0, 10, "", {"rate": 700_000, "fewest": 5, "most": 9}),
        D.Row(0, 12, "", {"rate": 300_000, "fewest": 1, "most": 1})],
}
ITEM = {"stack": 100, "durability": D.NO_DURABILITY, "charges": 1,
        "cooldown": 1500, "price:1": 5, "_isDyeable": 0, "_itemTier": 2}
ARROW, BREAD = "0:10:buy", "0:11:buy"


class FakeLazy:
    """A table (or its DLC copy) that only knows which records it holds."""

    def __init__(self, keys, dlc=None) -> None:
        self.keys, self.dlc, self.table = keys, dlc, self

    def has(self, key: int) -> bool:
        return key in self.keys


class FakeCatalog(D.Catalog):
    """A catalog of ``ITEMS`` and ``ROWS``, with no game behind it."""

    def __init__(self, game_dir, many: int = 0) -> None:
        self.game_dir, self.notes = game_dir, ()
        self._lock = threading.RLock()
        self._models = {}

        self._thing_names = {"gimmickinfo": {77: "gimmick_Oak_Table"}}
        self._texts, self._thing_pictures = {}, {}

        def entry(kind, key, title, internal, item=None):
            return D.Entry(kind, key, title, internal, item,
                           f"{title}\n{internal}".casefold(),
                           key == DLC_SHOP)
        items = [entry(D.ITEMS, k, t, i, k) for k, (i, t) in ITEMS.items()]
        items += [entry(D.ITEMS, 1000 + i, f"Thing {i}", f"Thing_{i}")
                  for i in range(many)]
        self._entries = {
            D.ITEMS: tuple(items),
            D.SHOPS: (entry(D.SHOPS, SHOP, "Hernand General",
                            "Store_Her_General"),
                      entry(D.SHOPS, BOTH_SHOP, "Camp", "Store_Camp"),
                      entry(D.SHOPS, DLC_SHOP, "New Shop", "Store_New")),
            D.LOOT: (entry(D.LOOT, LOOT, "Priest", "DropSet_Priest"),)}
        self._by_key = {k: {e.key: e for e in v}
                        for k, v in self._entries.items()}
        self._simple = (
            D._SimpleField("_isDyeable", "Is dyeable", "switch", 0, 1, None),
            D._SimpleField("_itemTier", "Item tier", "number", 0, 5, None))
        base = FakeLazy({SHOP, BOTH_SHOP, LOOT, *ITEMS})
        self.tables = dict.fromkeys(D.STEMS.values(), base)
        self._dlc = {"storeinfo": [(FakeLazy({DLC_SHOP}, "dlc_01"), b"")]}

    def item_values(self, table, key):
        return dict(ITEM)

    def picture(self, item_key, size=96):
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
def opened(_qapp, tmp_path, monkeypatch):
    """Makes a view on the made-up data, loaded and shown."""
    monkeypatch.setattr(D, "table_rows",
                        lambda kind, _lz, _t, key: ROWS[(kind, key)])
    monkeypatch.setattr(D, "load_catalog",
                        lambda game, **_kw: FakeCatalog(game))
    monkeypatch.setattr(M, "install_blocker", lambda _g: None)
    monkeypatch.setattr(M, "default_draft_path",
                        lambda: tmp_path / "default.json")
    views = []

    def open_view():
        from cdumm.gui.pages.mod_maker_view import ModMakerView
        v = ModMakerView()
        views.append(v)
        v.resize(1000, 640)
        v.set_context(game_dir=tmp_path, db_path=tmp_path / "t.db",
                      deltas_dir=tmp_path / "deltas", cdmods=None,
                      app_data_dir=tmp_path)
        v.show()
        wait(lambda: v._load is None)
        return v
    yield open_view
    for v in views:
        assert v.stop()
        v.close()


def show(v, kind: str, key: int) -> None:
    v.show_kind(kind)
    v._list.setCurrentIndex(v._list.entries.index_of(key))
    wait(lambda: not v._editor._waiting)


def type_in(v, card: str, name: str, text: str, *, done: bool = True):
    f = v._editor.field(card, name)
    f.edit.setFocus()
    f.edit.selectAll()
    QTest.keyClicks(f.edit, text)
    if done:
        QTest.keyClick(f.edit, Qt.Key.Key_Return)
    return f


def texts(v) -> list[str]:
    return [c.text for c in v._draft.changes()]


# ── loading ─────────────────────────────────────────────────────────


def test_nothing_is_read_before_it_is_shown(_qapp, tmp_path, monkeypatch):
    from cdumm.gui.pages.mod_maker_view import ModMakerView
    monkeypatch.setattr(D, "load_catalog", lambda *_a, **_k: pytest.fail())
    v = ModMakerView()
    v.set_context(game_dir=tmp_path, db_path=None, deltas_dir=None,
                  cdmods=None, app_data_dir=tmp_path)
    assert v._load is None
    assert v.stop()


def test_no_game_folder_says_what_to_do(_qapp, tmp_path):
    from cdumm.gui.pages.mod_maker_view import ModMakerView
    v = ModMakerView()
    v.set_context(game_dir=None, db_path=None, deltas_dir=None, cdmods=None,
                  app_data_dir=tmp_path)
    v.show()
    assert v._stack.currentIndex() == 0
    assert "folder in Settings" in v._state_text.text()
    assert v.stop()


def test_a_failure_is_said_and_can_be_tried_again(opened, monkeypatch):
    good = D.load_catalog

    def broken(game, **_kw):
        raise D.MakerError("The files were changed.")
    monkeypatch.setattr(D, "load_catalog", broken)
    v = opened()
    assert v._stack.currentIndex() == 0
    assert v._state_text.text() == "The files were changed."
    monkeypatch.setattr(D, "load_catalog", good)
    v._state_button.click()
    wait(lambda: v._load is None)
    assert v._stack.currentIndex() == 1


def test_loading_is_off_the_ui_thread_and_stops_with_the_app(
        opened, monkeypatch, tmp_path):
    from cdumm.gui.pages.mod_maker_view import ModMakerView
    seen = {}

    def slow(game, *, cancelled, progress, **_kw):
        seen["thread"] = threading.current_thread()
        progress(10, "Reading shops")
        while not cancelled():
            time.sleep(0.005)
        raise D.LoadCancelled
    monkeypatch.setattr(D, "load_catalog", slow)
    v = ModMakerView()
    v.set_context(game_dir=tmp_path, db_path=None, deltas_dir=None,
                  cdmods=None, app_data_dir=tmp_path)
    v.show()
    wait(lambda: v._state_text.text() == "Reading shops")
    assert seen["thread"] is not threading.main_thread()
    assert v.stop(5000)
    assert not v._tasks or not v._tasks[0].isRunning()


# ── the lists ───────────────────────────────────────────────────────


def test_search_finds_both_names_and_keeps_each_tabs_text(opened):
    v = opened()
    v._search.setText("food_")
    assert v._list.entries.rowCount() == 2
    v._search.setText("arrow")
    assert v._list.entries.rowCount() == 1
    v._kind_buttons[D.SHOPS].click()
    assert v._search.text() == "" and v._list.entries.rowCount() == 3
    v._search.setText("nothing like it")
    assert "No shop" in v._found.text()
    v._kind_buttons[D.ITEMS].click()
    assert v._search.text() == "arrow"


def test_the_list_makes_no_widget_per_row(opened, monkeypatch):
    monkeypatch.setattr(D, "load_catalog",
                        lambda game, **_kw: FakeCatalog(game, many=15_000))
    v = opened()
    assert v._list.entries.rowCount() == 15_004
    assert len(v._list.findChildren(QWidget)) < 30


# ── editing ─────────────────────────────────────────────────────────


def test_typing_marks_counts_and_undoes(opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    f = type_in(v, ARROW, "stock", "200", done=False)
    assert v._count.text() == "1 change"             # while it is typed
    assert f.edit.text() == "200"
    assert f.edit.property("state") == "changed"
    assert v._editor._cards[ARROW].property("state") == "changed"
    assert v._list.entries.is_changed(SHOP)
    v._see.click()
    line, = v._lines.values()
    assert line.text.text() == "Hernand General, Arrow: in stock 60 \u2192 200"
    line.undo.click()
    assert v._count.text() == "0 changes" and not v._lines
    assert f.edit.text() == "60" and f.edit.property("state") == ""


def test_a_number_that_isnt_taken(opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    f = type_in(v, ARROW, "stock", "2x", done=False)
    assert "In stock must be a whole number from 1 to 9,999." == f.bad
    assert not f.message.isHidden()
    assert not len(v._draft)            # nor left at the "2" before the x
    v._name.setText("Mod")
    v._on_name("Mod")
    v._draft.set(D.SHOPS, SHOP, BREAD, "stock", 6)
    v._after_edit()
    v._make.click()
    assert v._job is None
    assert v._said.text() == "In stock (Arrow) isn't right yet. Fix it first."
    f.edit.selectAll()
    QTest.keyClicks(f.edit, "70")
    assert not f.bad and f.message.isHidden()
    assert v._draft.view(D.SHOPS, SHOP).setting(ARROW, "stock").value == 70


def test_typing_the_most_leaves_the_fewest_alone_until_done(opened):
    v = opened()
    show(v, D.LOOT, LOOT)
    f = type_in(v, "0:10", "most", "20", done=False)   # over 5 through "2"
    assert not len(v._draft)
    QTest.keyClick(f.edit, Qt.Key.Key_Return)
    assert texts(v) == ["Priest, Arrow: most 9 \u2192 20"]
    type_in(v, "0:10", "most", "3")
    assert v._editor.field("0:10", "fewest").edit.text() == "3"


def test_half_typed_number_counts_before_another_edit(opened):
    v = opened()
    show(v, D.LOOT, LOOT)
    type_in(v, "0:10", "most", "20", done=False)
    v._editor.field("0:12", "rate").more.click()
    assert v._draft.view(D.LOOT, LOOT).setting("0:10", "most").value == 20
    assert v._draft.view(D.LOOT, LOOT).setting("0:12", "rate").text == "35"


def test_buttons_stop_at_the_limits(opened):
    v = opened()
    show(v, D.LOOT, LOOT)
    f = v._editor.field("0:12", "fewest")
    assert not f.less.isEnabled() and f.more.isEnabled()
    f.more.click()                               # moves the most along
    assert v._editor.field("0:12", "most").edit.text() == "2"
    assert f.less.isEnabled()


def test_remove_put_back_and_add(opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    card = v._editor._cards[ARROW]
    card.away.click()
    assert card.away.text() == "Put back"
    assert not card.fields["stock"].isEnabled()
    card.away.click()
    assert not len(v._draft) and card.away.text() == "Remove"
    assert v.add_item(12) == ""
    assert "already sells Wine" in v.add_item(12)
    new = v._editor._cards["+12"]
    assert new.tag.text() == "New"
    new.away.click()
    assert "+12" not in v._editor._cards and not len(v._draft)


def test_a_side_the_shop_didnt_have_comes_and_goes(opened):
    v = opened()
    show(v, D.SHOPS, BOTH_SHOP)
    v.add_item(12)
    assert "+12" in v._editor._cards
    assert set(v._editor._grids) == {D.BUY, D.SELL}
    v._editor._cards["+12"].away.click()
    assert set(v._editor._grids) == {D.SELL}


def test_what_isnt_an_item_says_what_it_is(opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    card = v._editor._cards["9:77:buy"]
    assert card.name.text() == "Oak Table"
    assert "Placed object" in [lb.text() for lb in card.findChildren(QLabel)]
    assert "gimmick_Oak_Table" in card.name.toolTip()
    assert card.fields["stock"].edit.text() == "9"
    # the shop only buys copper, and has no number for it
    assert not v._editor._cards["0:1:sell"].fields


def test_cards_with_the_same_name_say_which_is_which(opened):
    v = opened()
    v._catalog.item_title = lambda key: "Map" if key in (10, 11) else "Other"
    show(v, D.SHOPS, SHOP)
    cards = v._editor._cards
    assert [cards[c].internal.text().replace("\u200b", "")
            for c in (ARROW, BREAD)] == ["Arrow_Normal", "Food_Bread"]
    assert cards[ARROW].internal.isVisibleTo(cards[ARROW])
    assert not cards["0:1:sell"].internal.isVisibleTo(cards["0:1:sell"])


def test_a_note_comes_and_goes_with_an_edit(opened, monkeypatch):
    v = opened()
    show(v, D.LOOT, LOOT)

    def notes() -> list[str]:
        lay = v._editor._notes
        return [lay.itemAt(i).widget().text() for i in range(lay.count())]
    assert notes() == [D.rate_note()]
    card = v._editor._cards["0:10"]
    entry = v._catalog.entry
    monkeypatch.setattr(
        v._catalog, "entry", lambda kind, key: M.replace(
            entry(kind, key), dlc=True) if (kind, key) == (D.ITEMS, 11)
        else entry(kind, key))
    monkeypatch.setattr(v._catalog, "in_dlc", lambda _k, _key: True)
    v._catalog._models.clear()
    v._draft.add(D.LOOT, LOOT, 11)
    v._after_edit()
    [rate, note] = notes()
    assert rate == D.rate_note() and note.startswith("1 of the 3 things here")
    assert v._editor._cards["0:10"] is card     # nothing was built again
    v._draft.remove(D.LOOT, LOOT, "+11")
    v._after_edit()
    assert notes() == [D.rate_note()]


def test_cards_are_never_on_top_of_each_other_while_a_shop_fills(
        opened, monkeypatch):
    many = [D.Row(0, 1000 + i, D.BUY, {"stock": 5}) for i in range(90)]
    monkeypatch.setitem(ROWS, (D.SHOPS, SHOP), many)
    v = opened()
    v.show_kind(D.SHOPS)
    v._list.setCurrentIndex(v._list.entries.index_of(SHOP))
    e, seen = v._editor, 0
    while e._waiting:
        e._fill_some()
        [grid] = e._grids.values()
        rects = [c.geometry() for c in grid.cards if not c.isHidden()]
        assert len(rects) == len(grid.cards)
        assert not any(a.intersects(b) for i, a in enumerate(rects)
                       for b in rects[i + 1:])
        assert all(grid.height() > r.bottom() for r in rects)
        seen += 1
    assert seen > 3


def test_what_comes_with_the_dlc_is_marked(opened):
    v = opened()
    v.show_kind(D.SHOPS)
    assert v._found.text() == "3 shops, 1 of them from the DLC."
    said = Qt.ItemDataRole.AccessibleTextRole
    at = v._list.entries
    assert "comes with the DLC" in at.data(at.index_of(DLC_SHOP), said)
    assert "DLC" not in at.data(at.index_of(SHOP), said)

    def marks():
        return [lb for lb in v._editor._page.findChildren(QLabel)
                if lb.text() == "DLC"]
    show(v, D.SHOPS, DLC_SHOP)
    assert len(marks()) == 1
    show(v, D.SHOPS, SHOP)
    assert not marks()
    v._list.grab()          # paints the mark in the list


def test_items_and_their_other_settings(opened):
    v = opened()
    show(v, D.ITEMS, 10)
    ed = v._editor
    assert set(ed._settings) == {"stack", "cooldown", "price:1"}
    type_in(v, D.ITEM_CARD, "cooldown", "0.5")
    ed._more_button.click()
    ed.field(D.ITEM_CARD, "_isDyeable").switch.setChecked(True)
    assert texts(v) == ["Arrow: cooldown 1.5 \u2192 0.5 seconds",
                        "Arrow: is dyeable Off \u2192 On"]
    ed._more_button.click()
    assert "1 changed" in ed._more_button.text()


def test_a_bad_number_under_more_settings_is_brought_into_view(opened):
    v = opened()
    show(v, D.ITEMS, 10)
    v._draft.set(D.ITEMS, 10, D.ITEM_CARD, "stack", 7)
    v._draft.name = "x"
    v._editor._more_button.click()
    f = type_in(v, D.ITEM_CARD, "_itemTier", "junk", done=False)
    v._editor._more_button.click()
    assert not f.isVisible()
    v._make.click()
    assert v._said.text() == "Item tier isn't right yet. Fix it first."
    assert f.isVisible()


def test_a_long_change_is_shown_whole(opened):
    """The panel makes room for a sentence that takes two lines."""
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "200")
    v._see.click()
    line, = v._lines.values()
    wait(lambda: line.height() > 0)
    short = v._changes.height()
    c, = v._draft.changes()
    long = SimpleNamespace(id=c.id, text="Long name " * 25, stale=False)
    v._list_changes([long])
    for _ in range(5):
        QApplication.processEvents()
    line, = v._lines.values()
    needs = line.text.heightForWidth(line.text.width())
    assert needs > line.text.fontMetrics().height() * 1.5
    assert v._changes.height() >= needs > 0
    assert v._changes.height() > short


def test_show_goes_to_the_change(opened):
    v = opened()
    show(v, D.ITEMS, 10)
    v._draft.set(D.ITEMS, 10, D.ITEM_CARD, "_itemTier", 3)
    show(v, D.SHOPS, SHOP)
    v._search.setText("camp")
    v._see.setEnabled(True)
    v._show_changes(True)
    next(iter(v._lines.values())).go.click()
    assert (v._kind, v._at[D.ITEMS]) == (D.ITEMS, 10)
    wait(lambda: "_itemTier" in v._editor._settings)


def test_discard_can_be_taken_back(opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "200")
    v._discard.click()
    assert not len(v._draft)
    assert v._editor.field(ARROW, "stock").edit.text() == "60"
    v._said_buttons[0][0].click()
    assert len(v._draft) == 1
    assert v._editor.field(ARROW, "stock").edit.text() == "200"


# ── kept for next time ──────────────────────────────────────────────


def test_changes_survive_closing(opened, tmp_path):
    v = opened()
    show(v, D.SHOPS, SHOP)
    v._on_name("Kept")
    type_in(v, ARROW, "stock", "200", done=False)
    assert v.stop()
    assert (tmp_path / "mod_maker_draft.json").is_file()
    again = opened()
    assert texts(again) == ["Hernand General, Arrow: in stock 60 \u2192 200"]
    assert again._name.text() == "Kept"
    assert "still here" in again._said.text()


def test_a_damaged_draft_only_says_so(opened, tmp_path):
    (tmp_path / "mod_maker_draft.json").write_text("{oh", encoding="utf-8")
    v = opened()
    assert v._stack.currentIndex() == 1
    assert "damaged" in v._notice_text.text()
    assert not v._notice.isHidden()


def test_opening_the_page_writes_nothing(opened, tmp_path, monkeypatch):
    """A draft another program holds for a moment used to be deleted by
    the save that opening it started."""
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "200")
    assert v.stop()
    file = tmp_path / "mod_maker_draft.json"
    before = file.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(M, "_read_draft",
                  lambda _p: (_ for _ in ()).throw(PermissionError(13, "x")))
        v = opened()
    assert not v._saver.isActive()
    assert "couldn't be opened" in v._notice_text.text()
    v._save_draft()
    assert file.read_bytes() == before
    v._said_buttons[0][0].click()                     # Try again
    wait(lambda: v._load is None and v._catalog is not None)
    assert len(v._draft) == 1 and v._notice.isHidden()


def test_another_game_keeps_the_draft(opened, tmp_path):
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "200")
    v.set_context(game_dir=tmp_path / "other", db_path=None, deltas_dir=None,
                  cdmods=None, app_data_dir=None)
    wait(lambda: v._load is None)
    assert v._catalog.game_dir == tmp_path / "other"
    assert len(v._draft) == 1


# ── making and saving ───────────────────────────────────────────────


def ready(opened, name: str = "My mod"):
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "200")
    v._name.setText(name)
    v._on_name(name)
    return v


def says(monkeypatch, *refused, warnings=()):
    ran = []

    def check(draft, *, cancelled=None):
        ran.append(threading.current_thread())
        return M.CheckResult(tuple(refused), tuple(warnings),
                             M._fingerprint(draft))
    monkeypatch.setattr(M, "check", check)
    return ran


@pytest.mark.parametrize(("changed", "name", "said"), [
    (False, "x", "Change something first."),
    (True, " ", "Give your mod a name first.")])
def test_nothing_to_make(opened, changed, name, said):
    v = opened()
    if changed:
        v._draft.set(D.SHOPS, SHOP, ARROW, "stock", 1)
    v._on_name(name)
    for b in (v._make, v._save):
        b.click()
        assert v._said.text() == said and v._job is None


def test_a_refused_change_says_why_and_makes_nothing(opened, monkeypatch):
    v = ready(opened)
    c, = v._draft.changes()
    ran = says(monkeypatch, M.Refusal(c.id, c.text, "It can't be."))
    monkeypatch.setattr(M, "make_mod_in_worker",
                        lambda *_a, **_k: pytest.fail("made"))
    v._make.click()
    wait(lambda: v._job is None)
    assert ran[0] is not threading.main_thread()
    assert v._said.text().startswith("1 change can't be made")
    assert v._lines[c.id].why.text() == "It can't be."
    card = v._editor._cards[ARROW]
    assert card.why.text() == "It can't be."
    assert card.property("state") == "bad"
    v._editor.field(ARROW, "stock").more.click()      # another number
    assert card.why.isHidden() and not v._refused


def test_make_mod(opened, monkeypatch, tmp_path):
    v = ready(opened)
    says(monkeypatch, warnings=["Mind the DLC."])
    got, made, making = {}, [], []

    def make(draft, name, *, db_path, deltas_dir, checked):
        got.update(name=name, n=len(draft), db=db_path, checked=checked,
                   thread=threading.current_thread(), again=draft.made)
        return M.Made("My mod", 3, "My mod.json", got["again"] is not None,
                      got["again"] is not None)
    monkeypatch.setattr(M, "make_mod_in_worker", make)
    v.mod_made.connect(lambda: made.append(1))
    v.making.connect(making.append)
    v._make.click()
    assert not v._make.isEnabled() and not v._editor.isEnabled()
    wait(lambda: made)
    assert (got["name"], got["n"], got["db"]) == ("My mod", 1,
                                                  tmp_path / "t.db")
    assert got["checked"].ok
    assert got["thread"] is not threading.main_thread()
    assert making == [True, False]
    assert v._said.text() == ("My mod is in your Mods tab. Turn it on there, "
                              "then click Apply. Mind the DLC.")
    assert not len(v._draft) and v._name.text() == ""
    assert v._make.isEnabled() and v._make.text() == "Make mod"
    v._said_buttons[1][0].click()                     # Keep changing it
    assert len(v._draft) == 1 and v._name.text() == "My mod"
    # it goes into the same mod, also after closing
    assert v._make.text() == "Update mod"
    assert v.stop()
    v = opened()
    assert v._make.text() == "Update mod"
    v.mod_made.connect(lambda: made.append(2))
    v._make.click()
    wait(lambda: made == [1, 2])
    assert got["again"] == (3, "My mod.json")
    assert v._said.text().startswith(
        "My mod is updated in your Mods tab. Click Apply there")
    assert v._make.text() == "Make mod" and v._draft.made is None


@pytest.mark.parametrize("how", ["undo and discard", "the button"])
def test_a_new_mod_doesnt_replace_the_one_made_before(opened, monkeypatch,
                                                      how):
    v = ready(opened)
    v._draft.made = (3, "My mod.json")
    v._after_edit()
    assert v._make.text() == "Update mod" and not v._updates.isHidden()
    if how == "the button":
        v._apart.click()
        assert len(v._draft) == 1
    else:
        v._undo(v._draft.changes()[0].id)
        assert not len(v._draft) and v._draft.made is not None
        v._discard.click()
    assert v._draft.made is None
    assert v._make.text() == "Make mod" and v._updates.isHidden()
    assert v._said.text().startswith("Make mod adds a new mod now.")


def test_a_draft_that_never_opened_is_named_when_set_aside(
        opened, tmp_path, monkeypatch):
    v = ready(opened)
    v._save_draft()
    old = v._draft_path.read_bytes()
    assert v.stop()
    monkeypatch.setattr(M, "_read_draft", lambda _p: (_ for _ in ()).throw(
        PermissionError("in use")))
    v = opened()
    assert v._draft.unread and "Try again" in v._said_buttons[0][0].text()
    v._draft.name = "Another"
    v._save_draft()
    aside = M.unopened_path(v._draft_path)
    assert aside.read_bytes() == old
    assert not v._notice.isHidden() and str(aside) in v._notice_text.text()


def test_a_mod_finished_while_the_page_closes_isnt_offered_again(
        opened, monkeypatch, tmp_path):
    v = ready(opened)
    says(monkeypatch)
    go = threading.Event()

    def make(*_a, **_k):
        go.wait(10)
        return M.Made("My mod", 3, "x")
    monkeypatch.setattr(M, "make_mod_in_worker", make)
    v._make.click()
    wait(lambda: v._making)
    threading.Timer(0.2, go.set).start()
    assert v.stop()
    assert not (tmp_path / "mod_maker_draft.json").exists()


def test_a_failed_import_keeps_the_changes(opened, monkeypatch):
    v = ready(opened)
    says(monkeypatch)

    def make(*_a, **_k):
        raise D.MakerError("The game's files changed.")
    monkeypatch.setattr(M, "make_mod_in_worker", make)
    making = []
    v.making.connect(making.append)
    v._make.click()
    wait(lambda: making == [True, False])
    assert v._said.text() == "The game's files changed."
    assert len(v._draft) == 1


def test_nothing_is_made_while_the_app_is_busy(opened):
    v = ready(opened)
    v.busy = lambda: "Please wait."
    v._make.click()
    assert v._said.text() == "Please wait." and v._job is None


def test_work_started_during_the_check_is_not_made_over(opened, monkeypatch):
    v = ready(opened)
    said = [""]
    v.busy = lambda: said[0]
    says(monkeypatch)
    monkeypatch.setattr(M, "make_mod_in_worker",
                        lambda *_a, **_k: pytest.fail("made"))
    v.making.connect(lambda _on: pytest.fail("took the slot"))
    v._make.click()
    assert v._job is not None
    said[0] = "Apply is running."
    wait(lambda: v._job is None)
    assert v._said.text() == "Apply is running." and len(v._draft) == 1


def test_save_as_file(opened, monkeypatch, tmp_path):
    from cdumm.gui.pages import mod_maker_view as V
    v = ready(opened)
    says(monkeypatch)
    out = tmp_path / "my.field.json"
    asked = []
    monkeypatch.setattr(
        V.QFileDialog, "getSaveFileName",
        lambda _p, _t, name, _f: (asked.append(name), (str(out), ""))[1])
    v._save.click()
    wait(lambda: v._job is None and asked)
    assert asked[0].endswith(".field.json")
    mod = json.loads(out.read_text(encoding="utf-8"))
    assert mod["targets"][0]["file"] == "storeinfo.pabgb"
    assert "Saved as my.field.json. To use it" in v._said.text()
    assert len(v._draft) == 1
    # "my": the dialog never asked about my.field.json
    before, out = out.read_bytes(), tmp_path / "my"
    type_in(v, ARROW, "stock", "201")
    v._save.click()
    wait(lambda: v._job is None and len(asked) == 2)
    assert v._said.text().startswith("Not saved: there is a my.field.json")
    assert (tmp_path / "my.field.json").read_bytes() == before


def test_a_build_that_cant_install_still_saves(opened, monkeypatch,
                                               tmp_path):
    monkeypatch.setattr(M, "install_blocker", lambda _g: "Not on a Mac yet.")
    v = ready(opened)
    assert v._blocked_text.text() == "Not on a Mac yet."
    assert not v._make.isEnabled() and v._save.isEnabled()
    says(monkeypatch)
    from cdumm.gui.pages import mod_maker_view as V
    picked = [""]
    monkeypatch.setattr(V.QFileDialog, "getSaveFileName",
                        lambda *_a: (picked[0], ""))
    v._save.click()
    wait(lambda: v._job is None)
    assert v._said.text() == "Not saved."
    picked[0] = str(tmp_path / "a.json")
    v._save.click()
    wait(lambda: v._job is None)
    assert v._said.text() == "Saved as a.json. You can share it."
    assert not v._make.isEnabled()


def test_the_worker_uses_its_own_connection(tmp_path, monkeypatch):
    """The window's connection only works on the window's thread."""
    from cdumm.storage.database import Database
    seen = []

    def make(_draft, _name, *, db, snapshot, deltas_dir, checked):
        db.connection.execute(
            "INSERT INTO mods (name, mod_type) VALUES ('x', 'paz')")
        db.connection.commit()
        seen.append(snapshot.has_snapshot())
    monkeypatch.setattr(M, "make_mod", make)
    mine = Database(tmp_path / "t.db")
    mine.initialize()
    try:
        t = threading.Thread(target=M.make_mod_in_worker, args=(None, "x"),
                             kwargs={"db_path": mine.db_path,
                                     "deltas_dir": tmp_path})
        t.start()
        t.join()
        assert seen == [False]
        assert mine.connection.execute(
            "SELECT COUNT(*) FROM mods").fetchone()[0] == 1
    finally:
        mine.close()


# ── picking an item ─────────────────────────────────────────────────


def test_the_picker_stays_open_until_an_item_is_added(opened):
    from cdumm.gui.pages.mod_maker_widgets import ItemPicker
    v = opened()
    show(v, D.SHOPS, SHOP)
    p = ItemPicker(v._catalog, v._pictures, "To it.", v.add_item, v)
    p.show()
    p.accept()
    assert p.message.text() == "Click an item first." and p.item is None
    p.search.setText("arrow")
    p.accept()
    assert "already sells Arrow" in p.message.text() and p.item is None
    p.search.setText("wine")
    assert p.message.isHidden()
    p.accept()
    assert p.item == 12
    assert texts(v) == ["Hernand General, Wine: added, 1 in stock"]


def test_a_closed_picker_is_gone(opened, monkeypatch):
    from cdumm.gui.pages.mod_maker_widgets import ItemPicker
    v = opened()
    show(v, D.SHOPS, SHOP)
    monkeypatch.setattr(ItemPicker, "exec", lambda self: 0)
    for _i in range(3):
        v._on_add()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not v.window().findChildren(ItemPicker)


# ── the page and the window around it ───────────────────────────────


def test_the_page_switches_between_the_two_views(opened, tmp_path):
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    page.resize(950, 650)
    page.show()
    assert page.maker.isVisible() and not page._search.isVisible()
    assert page.maker.height() > 400              # it fills the page
    page._browse_tab.click()
    assert page._search.isVisible() and not page.maker.isVisible()
    page._maker_tab.click()
    page.set_managers(game_dir=tmp_path, app_data_dir=tmp_path)
    wait(lambda: page.maker._catalog is not None)
    assert page.verticalScrollBar().maximum() == 0
    assert page.stop_maker() and page.stop_build()
    page.close()


def test_the_window_holds_other_work_back_while_a_mod_is_made():
    from cdumm.gui.fluent_window import CdummWindow
    maker, done = object(), []
    w = SimpleNamespace(
        _active_worker=None, _import_queue=[],
        game_data_page=SimpleNamespace(maker=maker),
        _sync_db=lambda: done.append("sync"),
        _refresh_all=lambda: done.append("refresh"))
    CdummWindow._on_maker_making(w, True)
    assert w._active_worker is maker
    CdummWindow._on_maker_making(w, False)
    assert w._active_worker is None
    w._active_worker = other = object()
    CdummWindow._on_maker_making(w, True)       # never another's place
    assert w._active_worker is other
    CdummWindow._on_maker_making(w, False)
    assert w._active_worker is other
    CdummWindow._on_maker_mod_made(w)
    assert done == ["sync", "refresh"]


def test_the_help_belongs_to_the_mod_maker(_qapp):
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    assert page._maker_help.isHidden() and not page._maker_help_btn.isHidden()
    page._maker_help_btn.click()
    assert not page._maker_help.isHidden()
    page.show_view(maker=False)
    assert page._maker_help.isHidden() and page._maker_help_btn.isHidden()
    page.show_view(maker=True)
    assert not page._maker_help.isHidden()
    assert page.stop_maker()
