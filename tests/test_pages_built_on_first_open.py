"""Pages other than Mods and ASI are built when they are first opened, and the
bug report is written when it is looked at or asked for. Nothing that reaches
for a page before that may notice."""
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
        "reshade_page", "bug_report_page"}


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
