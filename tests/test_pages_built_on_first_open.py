"""Pages other than Mods and ASI are built when they are first opened, and the
bug report is written when it is looked at or asked for. Nothing that reaches
for a page before that may notice."""
import time

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import shiboken6
from PySide6.QtWidgets import QApplication, QWidget

from cdumm.storage.config import Config
from cdumm.storage.database import Database

LATE = {"activity_page", "settings_page", "about_page", "verify_state_page",
        "check_mods_page", "find_culprit_page", "inspect_mod_page",
        "fix_everything_page", "rescan_page", "game_data_page",
        "reshade_page", "bug_report_page", "save_editor_page"}


@pytest.fixture
def made(tmp_path, monkeypatch):
    """(window, reports): the main window of a made-up game that holds
    nothing, and a list that gets an item for each report written."""
    from qfluentwidgets.common.theme_listener import SystemThemeListener

    from cdumm.engine import nexus_api
    from cdumm.gui import bug_report
    from cdumm.gui.fluent_window import CdummWindow
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "lad"))
    monkeypatch.setattr(SystemThemeListener, "start", lambda self, *a: None)
    monkeypatch.setattr(nexus_api, "check_mod_updates",
                        lambda *a, **k: pytest.fail("network"))
    for name in ("_deferred_startup", "_run_nexus_update_check",
                 "_check_for_updates", "_process_pending_nxm",
                 "_load_applied_state"):
        monkeypatch.setattr(CdummWindow, name, lambda self, *a, **k: None)
    reports: list = []
    monkeypatch.setattr(
        bug_report, "generate_bug_report",
        lambda *a: reports.append(a) or f"REPORT {len(reports)}\n")
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    Config(db).set("asi_auto_install_loader", "false")
    win = CdummWindow(db=db, game_dir=game, app_data_dir=tmp_path / "data",
                      startup_context={"has_snapshot": True})
    yield win, reports
    win.close()
    app.processEvents()
    # All of it now: what a window object still holds when Python ends can
    # take the process down with it, after the last test has passed.
    shiboken6.delete(win)
    vars(win).clear()
    db.close()


def _built(win) -> set:
    return {n for n in LATE if n in vars(win)}


def _click(win, route: str) -> QWidget:
    win.navigationInterface.widget(route).clicked.emit(True)
    return win.stackedWidget.currentWidget()


def test_only_mods_and_asi_are_built_at_the_start(made):
    win, reports = made
    assert _built(win) == set()
    assert win.paz_mods_page and win.asi_plugins_page
    assert reports == []
    assert win.stackedWidget.count() == 2


def test_every_sidebar_item_opens_its_own_page(made):
    from cdumm.gui import fluent_window
    win, _ = made
    assert set(fluent_window._LATE_PAGES) == LATE
    for name, route in fluent_window._LATE_PAGES.items():
        page = _click(win, route)
        assert page is vars(win)[name]
        assert page.objectName() == route
        assert _click(win, route) is page  # built once
        assert win.findChild(QWidget, route) is page
    assert win.stackedWidget.count() == 2 + len(LATE)
    assert _built(win) == LATE


def test_the_looks_signs_in_the_sidebar_build_no_page(made):
    from cdumm.gui import fluent_window
    from cdumm.gui.look import art, skin
    win, _ = made
    skin._nav_icons(win)
    assert _built(win) == set()
    for route in ("ModsPage", *fluent_window._LATE_PAGES.values()):
        icon = win.navigationInterface.widget(route).itemWidget._icon
        assert isinstance(icon, art.LookIcon), route


def test_reaching_for_a_page_builds_it(made):
    win, _ = made
    assert getattr(win, "inspect_mod_page", None) is not None
    assert hasattr(win, "fix_everything_page")
    assert _built(win) == {"inspect_mod_page", "fix_everything_page"}
    assert win.inspect_mod_page._game_dir == win._game_dir
    assert win.inspect_mod_page._db is win._db


def test_other_missing_names_are_still_missing(made):
    win, _ = made
    assert not hasattr(win, "no_such_page")
    with pytest.raises(AttributeError, match="no_such_page"):
        win.no_such_page  # noqa: B018


def test_an_update_found_before_about_was_opened_is_shown_there(made):
    win, _ = made
    win._on_update_available(
        {"tag": "v99.0.0", "url": "https://example.invalid/", "body": "notes"})
    assert _built(win) == set()
    texts = [w.text() for w in _click(win, "AboutPage").findChildren(QWidget)
             if callable(getattr(w, "text", None))]
    assert any("99.0.0" in t for t in texts), texts


def test_a_failed_import_is_told_on_the_inspect_page(made):
    win, _ = made
    win._show_import_errors_with_diagnostic(
        ["Made-up mod: made-up fault"], "made-up diagnosis")
    page = win.stackedWidget.currentWidget()
    assert page is win.inspect_mod_page
    said = " ".join(
        w.text() if hasattr(w, "text") else w.toPlainText()
        for w in page.findChildren(QWidget)
        if hasattr(w, "text") or hasattr(w, "toPlainText"))
    assert "made-up fault" in said and "made-up diagnosis" in said


def test_a_dropped_preset_pack_reaches_the_reshade_page(
        made, monkeypatch, tmp_path):
    from cdumm.gui.pages.reshade_page import ReshadePage
    win, _ = made
    got = []
    monkeypatch.setattr(ReshadePage, "install_pack",
                        lambda self, path: got.append((self, path)))
    win._install_reshade_pack(tmp_path / "pack.zip")
    assert got == [(win.reshade_page, tmp_path / "pack.zip")]


def test_refresh_language_theme_and_folder_leave_unbuilt_pages_alone(
        made, tmp_path):
    win, reports = made
    win._refresh_all()
    win._retranslate_ui()
    win._on_theme_changed_global(None)
    assert _built(win) == set()
    other = tmp_path / "game2"
    (other / "bin64").mkdir(parents=True)
    win._on_game_dir_changed(other)
    assert _built(win) == set()
    assert reports == []
    assert _click(win, "VerifyStatePage")._game_dir == other
    assert _click(win, "reshade_page")._game_dir == other


def test_a_page_that_fails_is_logged_and_built_by_the_next_click(
        made, monkeypatch, caplog):
    from cdumm.gui import fluent_window
    win, _ = made
    real = fluent_window.AboutPage

    def broken(*a):
        raise AttributeError("made-up fault")
    monkeypatch.setattr(fluent_window, "AboutPage", broken)
    with pytest.raises(RuntimeError, match="made-up fault"):
        getattr(win, "about_page", None)
    assert "about_page could not be built" in caplog.text
    monkeypatch.setattr(fluent_window, "AboutPage", real)
    assert _click(win, "AboutPage") is win.about_page


def test_a_page_that_fails_partway_leaves_nothing_and_the_user_is_told(
        made, monkeypatch):
    from qfluentwidgets import InfoBar

    from cdumm.gui import fluent_window
    win, _ = made
    real = fluent_window.AboutPage

    class Half(real):
        def __init__(self, *a):
            super().__init__(*a)
            raise ValueError("made-up fault")
    monkeypatch.setattr(fluent_window, "AboutPage", Half)
    assert _click(win, "AboutPage") is win.paz_mods_page
    assert win.navigationInterface.panel.currentItem() is \
        win.navigationInterface.widget("ModsPage")
    assert "made-up fault" in [b.content for b in win.findChildren(InfoBar)]
    assert win.findChildren(QWidget, "AboutPage") == []
    monkeypatch.setattr(fluent_window, "AboutPage", real)
    page = _click(win, "AboutPage")
    assert win.findChildren(QWidget, "AboutPage") == [page]


def test_the_page_it_needed_first_stays_when_the_save_editor_fails(
        made, monkeypatch):
    from cdumm.gui.pages import save_editor_page
    win, _ = made
    real = save_editor_page.SaveEditorPage

    def broken(*a):
        raise ValueError("made-up fault")
    monkeypatch.setattr(save_editor_page, "SaveEditorPage", broken)
    _click(win, "SaveEditorPage")
    assert _click(win, "GameDataPage") is win.game_data_page
    monkeypatch.setattr(save_editor_page, "SaveEditorPage", real)
    assert _click(win, "SaveEditorPage") is win.save_editor_page


def test_the_save_editor_is_off_until_settings_turns_it_on(made):
    win, _ = made
    item = win.navigationInterface.widget("SaveEditorPage")
    assert item.isHidden() and not win._save_editor_on()
    switch = _click(win, "SettingsPage")._save_editor_switch
    assert not switch.isChecked()
    switch.setChecked(True)
    assert not item.isHidden() and win._save_editor_on()
    assert "save_editor_page" not in _built(win)
    switch.setChecked(False)
    assert item.isHidden() and not win._save_editor_on()


def test_the_save_editor_stays_while_it_has_unsaved_changes(
        made, monkeypatch):
    win, _ = made
    item = win.navigationInterface.widget("SaveEditorPage")
    switch = _click(win, "SettingsPage")._save_editor_switch
    switch.setChecked(True)
    page = _click(win, "SaveEditorPage")
    assert not page.in_use()
    monkeypatch.setattr(page, "in_use", lambda: True)
    switch.setChecked(False)
    assert switch.isChecked() and win._save_editor_on()
    assert not item.isHidden()
    monkeypatch.setattr(page, "in_use", lambda: False)
    switch.setChecked(False)
    assert not switch.isChecked() and item.isHidden()


def _game_folder(tmp_path, name: str, on: bool):
    """Another game folder, whose own settings have the Save Editor on or
    not."""
    from cdumm.engine.cdmods_paths import get_cdmods_root
    game = tmp_path / name
    (game / "bin64").mkdir(parents=True)
    root = get_cdmods_root(None, game)
    assert root.is_relative_to(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    db = Database(root / "cdumm.db")
    db.initialize()
    Config(db).set("save_editor", "true" if on else "false")
    db.close()
    return game


@pytest.mark.parametrize("settings_open", [True, False])
def test_the_sidebar_follows_the_settings_of_another_game_folder(
        made, tmp_path, settings_open):
    win, _ = made
    item = win.navigationInterface.widget("SaveEditorPage")
    if settings_open:
        _click(win, "SettingsPage")
    for name, on in (("a", True), ("b", False), ("c", True)):
        win._on_game_dir_changed(_game_folder(tmp_path, name, on))
        assert item.isHidden() is not on
        assert win._save_editor_on() is on
        assert win.settings_page._save_editor_switch.isChecked() is on
    win._db.close()


def test_unsaved_changes_keep_the_save_editor_in_another_game_folder(
        made, tmp_path, monkeypatch):
    win, _ = made
    item = win.navigationInterface.widget("SaveEditorPage")
    switch = _click(win, "SettingsPage")._save_editor_switch
    switch.setChecked(True)
    page = _click(win, "SaveEditorPage")
    monkeypatch.setattr(page, "in_use", lambda: True)
    win._on_game_dir_changed(_game_folder(tmp_path, "other", False))
    assert switch.isChecked() and win._save_editor_on()
    assert not item.isHidden() and win.save_editor_page is page
    monkeypatch.setattr(page, "in_use", lambda: False)
    switch.setChecked(False)
    assert item.isHidden() and not win._save_editor_on()
    win._db.close()


def test_open_tool_pages_keep_their_grey_text_on_a_theme_change(made):
    from qfluentwidgets import Theme, setTheme

    from cdumm.gui import fluent_window
    win, _ = made
    setTheme(Theme.DARK)
    try:
        pages = [_click(win, fluent_window._LATE_PAGES[n])
                 for n in fluent_window._TOOL_PAGES]
        for theme in (Theme.LIGHT, Theme.DARK):
            setTheme(theme)
            got = [p._desc_label.styleSheet() for p in pages]
            for p in pages:
                p._apply_desc_style()
            assert got == [p._desc_label.styleSheet() for p in pages]
    finally:
        setTheme(Theme.LIGHT)


def _wait_ahead(win, quiet: bool = True) -> None:
    """One look of PagesAhead, with or without quiet before it."""
    ahead = win._pages_ahead
    ahead._quiet()  # finds the native window
    ahead._last_input = -1e9 if quiet else time.monotonic()
    ahead._look()


def test_slow_pages_are_built_while_nobody_uses_the_window(made, monkeypatch):
    from cdumm.gui import pages_ahead
    win, _ = made
    win._pages_ahead._timer.stop()
    _wait_ahead(win)
    assert _built(win) == set()  # not on the screen yet
    win.show()
    _wait_ahead(win, quiet=False)
    assert _built(win) == set()
    win._active_worker = object()
    _wait_ahead(win)
    win._active_worker = None
    assert _built(win) == set()
    shown = win.stackedWidget.currentWidget()
    for n in range(1, len(pages_ahead._AHEAD) + 1):
        _wait_ahead(win)
        assert _built(win) == set(pages_ahead._AHEAD[:n])
    assert win.stackedWidget.currentWidget() is shown
    assert [p for p in LATE & _built(win)
            if getattr(win, p).isVisible()] == []
    page = win.settings_page
    assert _click(win, "SettingsPage") is page
    win._pages_ahead._look()
    assert win._pages_ahead._handle is None  # and no filter left


def test_input_puts_building_ahead_off(made):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, _ = made
    win.show()
    ahead = win._pages_ahead
    ahead._timer.stop()
    ahead._quiet()
    for act in (lambda: QTest.keyClick(win.windowHandle(), Qt.Key.Key_Shift),
                lambda: QTest.mouseMove(win.windowHandle())):
        ahead._last_input = -1e9
        act()
        QApplication.processEvents()
        ahead._look()
        assert _built(win) == set()


def test_nothing_is_built_ahead_behind_a_dialog_or_during_a_tool_run(made):
    from qfluentwidgets import MessageBox
    win, _ = made
    win._pages_ahead._timer.stop()
    win.show()
    box = MessageBox("title", "text", win)  # a child, not a modal window
    box.show()
    _wait_ahead(win)
    assert _built(win) == set()
    box.hide()
    win._import_queue = ["a mod that waits"]
    _wait_ahead(win)
    win._import_queue = []
    assert _built(win) == set()
    tool = win.rescan_page
    tool._set_running(True)
    try:
        _wait_ahead(win)
    finally:
        tool._set_running(False)
    assert _built(win) == {"rescan_page"}
    _wait_ahead(win)
    assert _built(win) == {"rescan_page", "settings_page"}


def test_a_window_back_from_the_tray_is_left_alone_first(made):
    win, _ = made
    ahead = win._pages_ahead
    ahead._timer.stop()
    win.show()
    ahead._quiet()
    win.hide()
    ahead._last_input = -1e9
    ahead._look()
    win.show()
    ahead._look()
    assert _built(win) == set()


def test_a_page_that_fails_ahead_is_left_to_the_click(made, monkeypatch):
    from cdumm.gui import fluent_window
    win, _ = made
    win._pages_ahead._timer.stop()
    real = fluent_window.SettingsPage
    monkeypatch.setattr(fluent_window, "SettingsPage",
                        lambda *a: 1 / 0)
    win.show()
    _wait_ahead(win)
    assert _built(win) == set()
    _wait_ahead(win)
    assert _built(win) == {"game_data_page"}
    monkeypatch.setattr(fluent_window, "SettingsPage", real)
    assert _click(win, "SettingsPage") is win.settings_page


def test_close_with_no_page_opened(made):
    win, _ = made
    win.close()
    assert _built(win) == set()


def test_the_report_is_written_when_asked_for(made):
    win, reports = made
    page = win.bug_report_page
    assert reports == []
    page._severity.setCurrentIndex(1)  # nothing to show it in yet
    assert reports == []
    assert "REPORT 1" in page._compose_report()
    page._compose_report()
    assert len(reports) == 1


def test_the_report_is_written_when_the_page_is_shown(made):
    win, reports = made
    win.show()
    page = _click(win, "BugReportPage")
    QApplication.processEvents()
    assert len(reports) == 1
    assert "REPORT 1" in page._preview.toPlainText()


def test_a_report_after_a_folder_change_is_a_new_one(made, tmp_path):
    win, reports = made
    page = win.bug_report_page
    page._compose_report()
    page.set_managers(db=win._db, game_dir=tmp_path, app_data_dir=tmp_path)
    assert "REPORT 2" in page._compose_report()
    assert reports[-1][1] == tmp_path


def _log(win, n: int) -> list:
    for i in range(n):
        win._activity_log.log(("apply", "error")[i % 2], f"entry {i}", "more")
    return win._activity_log.get_entries()


def test_no_cards_are_added_while_a_long_log_is_scrolled(made):
    win, _ = made
    _log(win, 60)
    win.show()
    page = _click(win, "ActivityPage")
    QApplication.processEvents()
    there, bar = len(page._cards), page.verticalScrollBar()
    assert bar.maximum() > page.height() + 40
    bar.setValue(30)
    page._add_waiting()
    assert len(page._cards) == there and page._waiting_timer.isActive()
    page._add_waiting()  # at rest again
    assert len(page._cards) > there
    there = len(page._cards)
    bar.setValue(bar.maximum())
    page._add_waiting()  # moving, but the end is near
    assert len(page._cards) > there


def _fill(page) -> None:
    while page._waiting:
        page._add_waiting()


def test_a_long_log_is_filled_in_steps_and_ends_up_the_same(made):
    from cdumm.gui.pages.activity_page import _FIRST_CARDS
    win, _ = made
    entries = _log(win, 47)
    win.show()
    page = _click(win, "ActivityPage")
    QApplication.processEvents()
    assert len(page._cards) == _FIRST_CARDS
    assert str(len(entries)) in page._stats_label.text()
    _fill(page)
    QApplication.processEvents()
    assert [c._entry for c in page._cards] == entries
    assert not page._waiting_timer.isActive()

    def places():
        QApplication.processEvents()
        return [(c.isVisible(), c.geometry()) for c in page._cards], \
            page._container.size()
    in_steps = places()
    page.refresh()  # all at once
    assert not page._waiting and len(page._cards) == len(entries)
    assert places() == in_steps


@pytest.mark.parametrize("act", ["filter", "search", "refresh"])
def test_what_replaces_the_list_drops_the_cards_still_to_come(made, act):
    win, _ = made
    entries = _log(win, 47)
    page = win.activity_page
    assert page._waiting
    if act == "filter":
        page._on_filter_chip("error")
        want = [e for e in entries if e["category"] == "error"]
    elif act == "search":
        page._on_search("entry 46")
        want = [e for e in entries if e["message"] == "entry 46"]
    else:
        page.refresh()
        want = entries
    assert not page._waiting and not page._waiting_timer.isActive()
    assert [c._entry["message"] for c in page._cards] == \
        [e["message"] for e in want]
