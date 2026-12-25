"""The faster way with qfluentwidgets' style sheets gives every widget the
sheet the library itself gives it, with far less work.

Each scenario runs twice in one process, first with the library as it is and
then with ``fluent_speed`` on, and the sheets of all steps are compared.
"""
from __future__ import annotations

import weakref

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
from qfluentwidgets.common import style_sheet as ss

from cdumm.gui import fluent_speed

REPLACED = ("updateStyleSheet", "CustomStyleSheetWatcher",
            "DirtyStyleSheetWatcher", "getStyleSheetFromFile", "renderQss")
SETTERS = ("setCustomStyleSheet", "setLightStyleSheet", "setDarkStyleSheet")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def library(qapp, monkeypatch):
    """The library as installed, put back afterwards, with no widget yet."""
    from qfluentwidgets import qconfig
    monkeypatch.setattr(fluent_speed, "_ON", False)
    monkeypatch.setattr(ss.styleSheetManager, "widgets",
                        weakref.WeakKeyDictionary())
    for name in REPLACED:
        monkeypatch.setattr(ss, name, getattr(ss, name))
    for name in SETTERS:
        monkeypatch.setattr(ss.CustomStyleSheet, name,
                            getattr(ss.CustomStyleSheet, name))
    kept = qconfig.theme, qconfig.get(qconfig.themeColor), list(
        qconfig.get(qconfig.fontFamilies))
    yield ss
    monkeypatch.undo()
    ss.setTheme(kept[0])
    ss.setThemeColor(kept[1])
    qconfig.set(qconfig.fontFamilies, kept[2], save=False)


def _walk(qapp) -> list[str]:
    """The sheets of a few widgets after every step of a busy life."""
    import qfluentwidgets as q
    custom = ss.CustomStyleSheet
    seen: list[str] = []
    ss.setTheme(q.Theme.LIGHT)
    ss.setThemeColor("#2878D0")
    q.setFontFamilies(["Segoe UI"])
    box = QWidget()
    box.resize(400, 700)
    lay = QVBoxLayout(box)
    label = q.BodyLabel("a")
    label.setTextColor("#123456", "#abcdef")
    button, own, plain = q.PrimaryPushButton("b"), q.PushButton("c"), QLabel("d")
    widgets = [label, button, own, plain, q.CheckBox("e"), q.LineEdit(),
               q.ComboBox(), q.CardWidget()]

    def step(name: str) -> None:
        qapp.processEvents()
        seen.extend(f"{name} {i} {w.styleSheet()}|{w.property('dirty-qss')}"
                    f"|{w.palette().windowText().color().name()}"
                    for i, w in enumerate(widgets))

    def later(widget: QWidget) -> None:
        lay.addWidget(widget)
        widgets.append(widget)
    for w in widgets:
        lay.addWidget(w)
    box.show()
    step("open")
    red, green = "PushButton{color:#aa0000}", "PushButton{color:#00aa00}"
    q.setCustomStyleSheet(own, red, green)
    step("custom")
    own.setStyleSheet("PushButton{color:blue}")
    step("covered")
    q.setCustomStyleSheet(own, red, green)
    step("the same again changes nothing")
    custom(own).setLightStyleSheet(green)
    step("light only")
    custom(own).setDarkStyleSheet(red)
    step("dark only")
    q.setCustomStyleSheet(plain, "QLabel{color:red}", "QLabel{color:lime}")
    step("a widget the library doesn't know")
    q.setStyleSheet(plain, ss.FluentStyleSheet.LABEL)
    step("now it does")
    q.setCustomStyleSheet(plain, "QLabel{color:blue}", "")
    step("and hears of a custom sheet")
    ss.addStyleSheet(button, ss.FluentStyleSheet.CHECK_BOX)
    ss.addStyleSheet(label, "QLabel{}", register=False)
    step("added")
    for theme, accent in ((q.Theme.DARK, "#c0392b"), (q.Theme.LIGHT, "#2ecc71"),
                          (q.Theme.DARK, "#2ecc71")):
        ss.setTheme(theme)
        step(f"theme {theme}")
        ss.setThemeColor(accent)
        step(f"accent {accent}")
        later(q.PrimaryPushButton("late"))
        step("late")
    q.setFontFamilies(["Arial", "Segoe UI"])
    later(q.TitleLabel("another font"))
    step("font")
    # a lazy change waits for the next paint of what isn't on screen
    box.hide()
    ss.setTheme(q.Theme.LIGHT, lazy=True)
    ss.setThemeColor("#8800ff", lazy=True)
    step("lazy, hidden")
    later(q.PushButton("made while others wait"))
    box.show()
    box.grab()
    step("lazy, shown")
    q.setCustomStyleSheet(own, "", "")
    step("custom taken away")
    box.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return seen


def test_every_step_gives_the_sheets_of_the_library(qapp, library):
    before = _walk(qapp)
    assert fluent_speed.start()
    after = _walk(qapp)
    assert len(before) == len(after) > 200
    assert [a for a, b in zip(after, before, strict=True) if a != b] == []


def test_a_sheet_is_read_and_filled_in_once(library, monkeypatch):
    from qfluentwidgets import CaptionLabel
    read, filled = [], []
    monkeypatch.setattr(ss, "getStyleSheetFromFile", lambda f, _r=(
        ss.getStyleSheetFromFile): (read.append(f), _r(f))[1])
    monkeypatch.setattr(fluent_speed, "_as_expected", lambda _s: True)
    monkeypatch.setattr(ss, "renderQss", lambda q, _r=ss.renderQss: (
        filled.append(q), _r(q))[1])
    assert fluent_speed.start()
    labels = [CaptionLabel(str(i)) for i in range(50)]
    assert len(read) == 1
    assert len(filled) == len(set(filled)) <= 3
    assert len({w.styleSheet() for w in labels}) == 1


def test_no_filter_at_a_widget_until_a_lazy_change(library):
    from qfluentwidgets import CaptionLabel, Theme
    dirty = ss.DirtyStyleSheetWatcher
    old = CaptionLabel("the library's own way")
    assert len([c for c in old.children() if "Watcher" in type(c).__name__]) == 2
    ss.styleSheetManager.widgets.clear()
    assert fluent_speed.start()
    label = CaptionLabel("x")
    assert not [c for c in label.children() if "Watcher" in type(c).__name__]
    for _ in range(2):
        ss.setTheme(Theme.DARK, lazy=True)
        ss.setTheme(Theme.LIGHT, lazy=True)
    assert [type(c) for c in label.children()
            if "Watcher" in type(c).__name__] == [dirty]


def test_the_installed_library_is_known(library):
    assert fluent_speed._as_expected(ss)


@pytest.mark.parametrize("name", ["updateStyleSheet", "renderQss"])
def test_another_library_is_left_alone(library, monkeypatch, name):
    monkeypatch.setattr(ss, name, lambda *a, **k: something_new())  # noqa: F821
    now = [getattr(ss, n) for n in REPLACED]
    assert not fluent_speed.start()
    assert [getattr(ss, n) for n in REPLACED] == now
    monkeypatch.delattr(ss, name)
    assert not fluent_speed.start()


def test_not_once_widgets_are_there(library):
    from qfluentwidgets import CaptionLabel
    label = CaptionLabel("x")
    assert not fluent_speed.start()
    assert label.styleSheet()


def test_nobody_sets_the_custom_sheets_past_the_library():
    """``fluent_speed`` hears of a custom sheet in the library's setters."""
    from pathlib import Path

    import qfluentwidgets

    import cdumm
    found = {p.name for root in (cdumm, qfluentwidgets)
             for p in Path(root.__file__).parent.rglob("*.py")
             if any(k in (text := p.read_text(encoding="utf-8"))
                    for k in ("CustomQss", "dirty-qss", "_QSS_KEY"))
             and "setProperty" in text}
    assert found == {"style_sheet.py", "fluent_speed.py"}


# ── the list of mods ───────────────────────────────────────────────────


class _Moves(QObject):
    """Counts how often a card's parts get another parent."""

    def __init__(self) -> None:
        super().__init__()
        self.n = 0

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ParentChange:
            self.n += 1
        return False


def _page(tmp_path):
    from cdumm.engine.mod_manager import ModManager
    from cdumm.gui.pages.mods_page import ModsPage
    from cdumm.storage.database import Database
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mod_groups(id,name,sort_order) VALUES(1,'Folder',1)")
    for i, group in ((1, 1), (2, None), (3, 1), (4, 77)):
        db.connection.execute(
            "INSERT INTO mods(id,name,mod_type,enabled,priority,version,"
            "group_id) VALUES(?,?,'paz',1,?,'1.0',?)", (i, f"Mod {i}", i, group))
    db.connection.commit()
    page = ModsPage()
    page.set_managers(ModManager(db, tmp_path / "deltas"), None, db,
                      game_dir=tmp_path)
    return db, page


def test_cards_are_made_where_they_stay(qapp, tmp_path, monkeypatch):
    from cdumm.gui.components import mod_card
    moves = _Moves()
    layout_of = mod_card.FolderGroup.add_mod_card

    def add(self, card):
        card.installEventFilter(moves)
        layout_of(self, card)
    monkeypatch.setattr(mod_card.FolderGroup, "add_mod_card", add)
    db, page = _page(tmp_path)
    try:
        assert moves.n == 0
        groups = page._folder_groups
        # a folder that is gone counts as none
        assert groups[1].get_mod_ids() == [1, 3]
        assert groups[None].get_mod_ids() == [2, 4]
        for card in page._mod_cards:
            for part in (card._checkbox, card._order_label, card._name_label,
                         card._name_edit, card._author_label,
                         card._status_badge, card._pending_badge,
                         card._version_pill):
                assert part.parentWidget() is card
                assert not part.isWindow()
    finally:
        page.deleteLater()
        db.close()


def test_old_cards_go_with_their_folders(qapp, tmp_path):
    from shiboken6 import isValid

    from cdumm.gui.components.mod_card import ModCard
    db, page = _page(tmp_path)
    try:
        page.resize(900, 600)
        page.show()
        qapp.processEvents()
        old = list(page._mod_cards)
        alone = ModCard(9, 9, "in no folder", "", "1", "active", 0,
                        parent=page._scroll_content)
        page._mod_cards.append(alone)
        page.refresh()
        assert len(page.findChildren(ModCard)) == 4
        assert not any(page.isAncestorOf(c) or c.isVisible() for c in old)
        assert not page.isAncestorOf(alone)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not any(isValid(c) for c in (*old, alone))
        assert all(isValid(c) for c in page._mod_cards)
    finally:
        page.deleteLater()
        db.close()
