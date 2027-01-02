"""Mods can be added without dragging: the "Add mod" button hands what was
chosen to the same code as a drop, and the Mods page says it when Windows
blocks drops because UAC raised CDUMM."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QWidget
from qfluentwidgets import CheckBox, PushButton

from cdumm import elevation, i18n
from cdumm.gui import file_dialogs
from cdumm.gui.components import add_mod
from cdumm.gui.fluent_window import CdummWindow
from cdumm.gui.pages import asi_page
from cdumm.gui.pages.mods_page import ModsPage
from cdumm.i18n import tr

from .test_pages_built_on_first_open import made  # noqa: F401

LANGUAGES = [code for code, _name in i18n.available_languages()]
PICKED = ["D:/mods/b.zip", "D:/mods/a.json", "D:/mods/c.asi"]


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    i18n.load("en")
    page = ModsPage()
    page.resize(950, 650)
    page.show()
    app.processEvents()
    yield page
    i18n.load("en")
    page.close()
    page.deleteLater()


class _Window:
    """The import side of the main window, with an import running."""

    _db = _game_dir = _active_worker = object()
    _import_queue: list
    _on_import_dropped = CdummWindow._on_import_dropped
    _queue_import = CdummWindow._queue_import

    def __init__(self) -> None:
        self._import_queue = []


def _press(button, monkeypatch, entry: int) -> None:
    """Click ``button`` and then the ``entry`` of its menu."""
    monkeypatch.setattr(
        add_mod.RoundMenu, "exec",
        lambda menu, *_a, **_k: menu.menuActions()[entry].trigger())
    button.click()


def _buttons(page):
    return page._add_mod_btn, page._hero_add_btn


@pytest.mark.parametrize("which", (0, 1))
def test_chosen_files_take_the_way_of_a_drop_in_their_order(
        page, monkeypatch, which):
    asked = []

    def pick(parent, title, filters, start_dir=""):
        asked.append((parent, title, filters))
        return list(PICKED)
    monkeypatch.setattr(add_mod, "pick_files", pick)
    by_button, by_drop = _Window(), _Window()
    page.file_dropped.connect(by_button._on_import_dropped)
    _press(_buttons(page)[which], monkeypatch, 0)

    class Drop:
        def mimeData(self):
            return self

        def hasUrls(self):
            return True

        def urls(self):
            return [QUrl.fromLocalFile(p) for p in PICKED]
    by_drop._drop_overlay = type("O", (), {"hide_overlay": lambda s: None})()
    CdummWindow.dropEvent(by_drop, Drop())

    assert by_button._import_queue == [Path(p) for p in PICKED]
    assert by_button._import_queue == by_drop._import_queue
    (_parent, title, filters), = asked
    assert title == tr("mod_list.add_mod")
    for ext in add_mod.MOD_FILES:
        assert f"*{ext}" in filters
    assert filters.endswith("(*)")


def test_a_chosen_folder_takes_the_same_way(page, monkeypatch):
    monkeypatch.setattr(add_mod, "pick_directory", lambda *_a: "D:/mods/Pack")
    got = []
    page.file_dropped.connect(got.append)
    _press(page._add_mod_btn, monkeypatch, 1)
    assert got == [Path("D:/mods/Pack")]


@pytest.mark.parametrize("entry", (0, 1))
def test_cancelling_adds_nothing(page, monkeypatch, entry):
    monkeypatch.setattr(add_mod, "pick_files", lambda *_a: [])
    monkeypatch.setattr(add_mod, "pick_directory", lambda *_a: "")
    got = []
    page.file_dropped.connect(got.append)
    _press(page._add_mod_btn, monkeypatch, entry)
    assert got == []


def test_the_window_treats_the_pages_choice_as_a_drop():
    """Also before a game folder is set: a drop says that it isn't ready."""
    src = (Path(__file__).parents[1] / "src/cdumm/gui/fluent_window.py"
           ).read_text(encoding="utf-8")
    line = "        self.{}.file_dropped.connect(self._on_import_dropped)\n"
    for name in ("paz_mods_page", "asi_plugins_page"):
        assert "\n" + line.format(name) in src      # in no "if"


def test_every_offered_kind_of_file_is_one_a_drop_takes(tmp_path):
    from cdumm.asi.asi_manager import AsiManager
    from cdumm.engine.import_handler import detect_format
    from cdumm.engine.reshade_pack import looks_like_preset_pack
    patch = {"patches": [{"game_file": "gamedata/x.pabgb", "changes": [
        {"offset": 0, "original": "00", "patched": "01"}]}]}
    for ext in add_mod.MOD_FILES:
        f = tmp_path / f"mod{ext}"
        f.write_text(json.dumps(patch) if ext == ".json" else
                     "Techniques=A@a.fx\nTechniqueSorting=A@a.fx\n"
                     "PreprocessorDefinitions=\n[a.fx]\nx=1\n",
                     encoding="utf-8")
        assert (detect_format(f) != "unknown" or AsiManager.contains_asi(f)
                or looks_like_preset_pack(f)), ext


def test_the_asi_page_without_plugins_has_the_button_too(
        tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(asi_page, "IS_MACOS", False)
    monkeypatch.setattr(asi_page, "IS_LINUX", False)
    monkeypatch.setattr(asi_page.AsiPluginsPage, "_install_bundled_loader",
                        lambda self: None)
    monkeypatch.setattr(add_mod, "pick_files", lambda *_a: list(PICKED))
    i18n.load("en")
    bin64 = tmp_path / "bin64"
    bin64.mkdir()
    page = asi_page.AsiPluginsPage()
    try:
        page.set_managers(game_dir=tmp_path)
        page.show()
        page.refresh()
        app.processEvents()
        assert page._add_mod_btn.isVisible()
        assert tr("mod_list.add_mod") in page._empty_label.text()
        got = []
        page.file_dropped.connect(got.append)
        _press(page._add_mod_btn, monkeypatch, 0)
        assert got == [Path(p) for p in PICKED]
        (bin64 / "First.asi").write_bytes(b"MZ")
        page.refresh()
        assert not page._empty_box.isVisible()
        # the one beside New Folder stays, with plugins in the list
        assert page._row_add_btn.isVisible()
        got.clear()
        _press(page._row_add_btn, monkeypatch, 0)
        assert got == [Path(p) for p in PICKED]
        (bin64 / "First.asi").unlink()
        page.refresh()
        assert page._empty_box.isVisible()
        assert page._scroll_layout.indexOf(page._empty_box) >= 0
    finally:
        page.close()
        page.deleteLater()


def test_the_asi_page_has_no_button_before_a_game_folder_is_set(monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(asi_page, "IS_MACOS", False)
    monkeypatch.setattr(asi_page, "IS_LINUX", False)
    page = asi_page.AsiPluginsPage()
    try:
        page.show()
        page.refresh()
        assert not page._row_add_btn.isVisible()
        assert not page._add_mod_btn.isVisible()
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("lag", (0, 40, 120))
def test_a_click_right_after_changing_the_page_opens_the_menu(
        made, monkeypatch, lag):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    win, _reports = made
    win.resize(1200, 800)
    win.show()
    # off the sidebar: a tooltip there would take the press back
    QTest.mouseMove(win.windowHandle(), QPoint(600, 790))
    win.switchTo(win.asi_plugins_page)
    QApplication.processEvents()
    opened = []
    monkeypatch.setattr(add_mod.RoundMenu, "exec",
                        lambda *_a, **_k: opened.append(1))
    win.switchTo(win.paz_mods_page)
    button = win.paz_mods_page._add_mod_btn
    at = button.mapTo(win, QPoint(20, 5))
    for act in (QTest.mousePress, QTest.mouseRelease):
        act(win.windowHandle(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, at)
        QTest.qWait(lag)
    assert opened == [1]


# ── the file dialog ────────────────────────────────────────────────────


def test_windows_own_file_dialog_is_used_on_windows(monkeypatch):
    monkeypatch.setattr(file_dialogs, "is_wine", lambda: False)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(
        lambda parent, title, start, filters: (list(PICKED), filters)))
    assert file_dialogs.pick_files(None, "Add", "All (*)") == PICKED


@pytest.mark.parametrize("ok", (True, False))
def test_under_wine_the_file_dialog_shows_hidden_folders(monkeypatch, ok):
    from PySide6.QtCore import QDir
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(file_dialogs, "is_wine", lambda: True)
    seen = {}

    def run(self):
        seen.update(
            qt=self.testOption(QFileDialog.Option.DontUseNativeDialog),
            hidden=bool(self.filter() & QDir.Filter.Hidden),
            several=self.fileMode() == QFileDialog.FileMode.ExistingFiles)
        return ok
    monkeypatch.setattr(QFileDialog, "exec", run)
    monkeypatch.setattr(QFileDialog, "selectedFiles", lambda _s: list(PICKED))
    assert file_dialogs.pick_files(None, "Add", "All (*)") == (
        PICKED if ok else [])
    assert seen == {"qt": True, "hidden": True, "several": True}


# ── drops that Windows blocks ──────────────────────────────────────────


@pytest.mark.parametrize("windows, wine, kind, blocked", (
    (True, False, 2, True),         # raised by UAC
    (True, False, 1, False),        # UAC off, or the built-in Administrator
    (True, False, 3, False),        # not raised
    (True, True, 2, False),
    (False, False, 2, False),       # Mac and Linux
    (True, False, OSError("no"), False),
))
def test_drops_are_blocked_only_when_uac_raised_cdumm(
        monkeypatch, windows, wine, kind, blocked):
    def read():
        if isinstance(kind, Exception):
            raise kind
        return kind
    monkeypatch.setattr(elevation.platform, "IS_WINDOWS", windows)
    monkeypatch.setattr(elevation.platform, "is_wine", lambda: wine)
    monkeypatch.setattr(elevation, "token_elevation_type", read)
    assert elevation.drops_blocked() is blocked


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows token")
def test_windows_tells_the_type_of_the_own_token():
    assert elevation.token_elevation_type() in (1, 2, 3)


def test_the_notice_is_part_of_the_page_and_stays_closed(page):
    app = QApplication.instance()
    assert page._drops_blocked_bar is None
    page.tell_drops_blocked()
    page.tell_drops_blocked()
    app.processEvents()
    assert len(page.findChildren(add_mod.DropsBlockedBar)) == 1
    bar = page._drops_blocked_bar
    assert bar.isVisible()
    assert tr("mod_list.add_mod") in bar.contentLabel.text()
    assert page._left.indexOf(bar) == 0
    # all of the text is on the screen, above the title
    label = bar.contentLabel
    assert label.height() >= label.heightForWidth(label.width())
    assert bar.geometry().bottom() < page._section_title.geometry().top()
    bar.closeButton.click()
    app.processEvents()
    assert page._drops_blocked_bar is None
    page.retranslate_ui()


@pytest.fixture(params=(True, False))
def blocked(request, monkeypatch):
    monkeypatch.setattr(elevation, "drops_blocked", lambda: request.param)
    return request.param


def test_the_window_shows_the_notice_only_when_drops_are_blocked(
        blocked, made):  # noqa: F811
    win, _reports = made
    win.show()
    QApplication.instance().processEvents()
    bars = win.findChildren(add_mod.DropsBlockedBar)
    assert [bar.isVisible() for bar in bars] == ([True] if blocked else [])


# ── languages and room ─────────────────────────────────────────────────


KEYS = ("mod_list.add_mod", "mod_list.add_files", "mod_list.add_folder",
        "mod_list.mod_files", "mod_list.drops_blocked_title",
        "mod_list.drops_blocked", "mods.drop_subtitle", "asi.no_plugins")


@pytest.mark.parametrize("lang", LANGUAGES)
def test_every_language_has_the_texts(lang):
    folder = i18n.TRANSLATIONS_DIR
    texts = json.loads((folder / f"{lang}.json").read_text(encoding="utf-8"))
    english = json.loads((folder / "en.json").read_text(encoding="utf-8"))
    for key in KEYS:
        assert texts[key].count("{button}") == english[key].count("{button}")
        if lang != "en" and key != "mod_list.mod_files":
            assert texts[key] != english[key], key
    # a "(" would end the name of the filter
    assert "(" not in texts["mod_list.mod_files"]


def test_a_language_change_reaches_all_of_it(page):
    page.tell_drops_blocked()
    i18n.load("de")
    page.retranslate_ui()
    add = "Mod hinzufügen"
    assert [b.text() for b in _buttons(page)] == [add, add]
    assert add in page._hero_texts[1].text()
    assert page._hero_texts[3].text() == tr("mods.drop_hint")
    assert page._conflicts_btn.text() == "Konflikte anzeigen"
    bar = page._drops_blocked_bar
    assert bar.titleLabel.text() == tr("mod_list.drops_blocked_title")
    assert add in bar.contentLabel.text()


@pytest.mark.parametrize("running", (False, True))
def test_a_language_change_reaches_update_all(page, running):
    page._outdated, page._update_all_running = 12, running
    texts = []
    for lang in ("en", "de"):
        i18n.load(lang)
        page.retranslate_ui()
        texts.append(page._update_all_btn.text())
    assert texts == (["Updating...", "Wird aktualisiert..."] if running else
                     ["Update All (12)", "Alle aktualisieren (12)"])


def _whole(widget) -> bool:
    """All of the text is on the screen. A check box may be made narrower
    than its text, so its smallest size tells nothing."""
    return widget.width() >= widget.sizeHint().width()


@pytest.mark.parametrize("lang", LANGUAGES)
def test_beside_the_config_panel_no_text_of_the_row_is_cut(page, lang):
    app = QApplication.instance()
    page._config_panel.show_mod(1, "Mod", "", "1", "active", 0, [
        {"label": "One", "enabled": True}], [])
    slide = page._config_panel._anim
    slide.setCurrentTime(slide.duration())
    i18n.load(lang)
    page._outdated = 12
    page.retranslate_ui()
    page._update_all_btn.setVisible(True)
    widgets = (page._select_all_cb, page._add_mod_btn, page._new_folder_btn,
               page._conflicts_btn, page._update_all_btn)
    for width in range(1800, 600, -20):
        page.resize(width, 650)
        app.processEvents()
        for w in widgets:
            assert _whole(w), (width, w.text(), w.width())


def test_buttons_go_on_two_lines_before_any_is_cut_off():
    app = QApplication.instance() or QApplication([])
    groups, buttons = [], []
    for texts in (("Mod hinzufügen", "Neuer Ordner", "Alle auswählen"),
                  ("Konflikte anzeigen", "Alle aktualisieren (12)")):
        group = QHBoxLayout()
        for text in texts:
            b = (CheckBox if text == "Alle auswählen" else PushButton)(text)
            buttons.append(b)
            group.addWidget(b)
        groups.append(group)
    page = QWidget()
    page.resize(1200, 200)
    row = add_mod.ButtonRow(*groups)
    row.setParent(page)
    row.show()
    page.show()
    try:
        a, b = (g.sizeHint().width() for g in groups)
        assert groups[0].minimumSize().width() < a      # the check box
        assert row.minimumSizeHint().width() == max(a, b)
        for width, lines in ((a + b + 40, 1), (a + b - 5, 2),
                             (max(a, b) + 10, 2), (a + b + 40, 1)):
            row.resize(width, 90)
            app.processEvents()
            tops = {g.geometry().bottom() for g in groups}
            assert len(tops) == lines
            assert all(map(_whole, buttons))
        # another button on the line, or a longer text on one
        buttons[0].setText("A much longer text than the one before")
        app.processEvents()
        app.processEvents()
        assert all(map(_whole, buttons))
    finally:
        page.deleteLater()
