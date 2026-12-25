"""The fork never looks for, downloads or installs another CDUMM: that one has no safeguards."""
from __future__ import annotations

import ast
import inspect
import json
import textwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QLabel, QWidget

from cdumm import fork_policy as policy
from cdumm.engine import update_checker as updates
from cdumm.gui import fluent_window as gui
from tests.fork.bed import tree_state

Window = gui.CdummWindow
NEWER = {"tag": "v99.0.0", "url": "https://example.invalid/releases/99", "body": "New"}
TEXT = "CDUMM Companion does not look for or install another version of itself."


@pytest.fixture
def refusals():
    start = policy.refusal_checkpoint()
    return lambda: [record.message for record in policy.blocked_actions(start)]


@pytest.fixture
def web(monkeypatch):
    """A release page that has a newer version, and its file. Lists every address asked for."""
    asked = []

    class Answer:
        def __init__(self, request):
            asked.append(request if isinstance(request, str) else request.full_url)
            release = {"tag_name": NEWER["tag"], "html_url": NEWER["url"], "body": NEWER["body"]}
            self.data = [json.dumps(release).encode()]
            self.headers = {"Content-Length": str(len(self.data[0]))}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size=None):
            return self.data.pop() if self.data else b""

    monkeypatch.setattr(updates.urllib.request, "urlopen", lambda request, **kwargs: Answer(request))
    return asked


@pytest.fixture
def started(monkeypatch):
    """The threads and workers for a check or a download. None may be made."""
    made = Mock()
    for owner, name in ((gui, "QThread"), (updates, "UpdateCheckWorker"),
                        (updates, "UpdateDownloadWorker")):
        monkeypatch.setattr(owner, name, getattr(made, name))
    monkeypatch.setattr("PySide6.QtCore.QThread", made.QThread)
    return made


# ------------------------------------------------------------------ the window

def _timer_lines():
    """The statements of the window's own start that name the check, compiled as they stand."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(Window.__init__)))
    body = [node for node in tree.body[0].body if any(
        isinstance(part, ast.Attribute) and part.attr in ("_check_for_updates", "_update_timer")
        for part in ast.walk(node))]
    assert body, "the window's start no longer names the update check: adjust this test"
    return compile(ast.Module(body, type_ignores=[]), "window start", "exec")


def test_no_auto_check(monkeypatch, web, started, refusals):
    timer = Mock()
    monkeypatch.setattr(gui, "QTimer", timer)
    window = SimpleNamespace(_check_for_updates=lambda: Window._check_for_updates(window))
    exec(_timer_lines(), gui.__dict__, {"self": window})
    assert not timer.mock_calls, "a timer for the update check was started"
    Window._resume_timers(window)       # after every worker
    assert not timer.mock_calls and not hasattr(window, "_update_timer")
    Window._check_for_updates(window)
    assert not started.mock_calls and not web and not refusals()
    assert not hasattr(window, "_update_thread")


def test_nothing_to_announce():
    """An answer from somewhere else, or an update found earlier, is not shown."""
    window = Mock(_db=None)
    Window._on_update_available(window, NEWER)
    assert not window.mock_calls, "banner, badge or About page"


def test_no_banner(qtbot):
    class Host(QWidget):
        titleBar = SimpleNamespace(height=lambda: 32)
        _show_update_banner = Window._show_update_banner
        _apply_update_banner_style = Window._apply_update_banner_style
        _position_update_banner = Window._position_update_banner
        _on_dismiss_update_banner = Window._on_dismiss_update_banner

    host = Host()
    qtbot.addWidget(host)
    host._show_update_banner(NEWER["tag"], NEWER["url"])
    assert host.findChild(QWidget, "updateBanner") is None
    host._position_update_banner()      # every resize and page change


@pytest.mark.parametrize("downloads", ["absent", "files", "blocked"])
def test_forced_download(qtbot, monkeypatch, tmp_path, web, started, refusals, downloads):
    home = tmp_path / "home"
    home.mkdir()
    if downloads == "files":
        (home / "Downloads").mkdir()
        for name in ("CDUMM3.exe", "CDUMM3.exe.part", "CDUMM3.exe.old"):
            (home / "Downloads" / name).write_bytes(b"mine")
    elif downloads == "blocked":
        (home / "Downloads").write_bytes(b"not a folder")
    monkeypatch.setenv("USERPROFILE", str(home))
    links, tip, bar = Mock(), Mock(), Mock()
    monkeypatch.setattr(policy, "open_external", links)
    monkeypatch.setattr(gui, "StateToolTip", tip)
    monkeypatch.setattr(gui, "InfoBar", bar)
    window = QWidget()
    qtbot.addWidget(window)
    before = tree_state(home)
    with pytest.raises(policy.PolicyRefusal, match="does not look for"):
        Window._start_direct_update_download(window, NEWER["tag"], "CDUMM3.exe", NEWER["url"])
    assert tree_state(home) == before and refusals() == [TEXT]
    assert not (started.mock_calls or web or links.mock_calls or tip.mock_calls or bar.mock_calls)


# ------------------------------------------------------------------ the workers

def _signals(worker):
    events = []
    for name in ("update_available", "progress", "done", "failed", "finished"):
        if hasattr(worker, name):
            getattr(worker, name).connect(lambda *args, name=name: events.append((name, *args)))
    return events


def test_direct_check(web, refusals):
    with pytest.raises(policy.PolicyRefusal, match="does not look for"):
        updates.check_for_update("3.0.0")
    assert not web and refusals() == [TEXT]


def test_direct_workers(web, refusals, tmp_path):
    worker = updates.UpdateCheckWorker("3.0.0")
    events = _signals(worker)
    worker.run()
    assert events == [("finished",)] and not web and refusals() == [TEXT]

    target = tmp_path / "CDUMM3.exe"
    for path in (target, tmp_path / "CDUMM3.exe.part", tmp_path / "CDUMM3.exe.old"):
        path.write_bytes(b"mine")
    before = tree_state(tmp_path)
    worker = updates.UpdateDownloadWorker("https://example.invalid/CDUMM3.exe", str(target))
    events = _signals(worker)
    worker.run()
    assert events == [("failed", TEXT), ("finished",)]
    assert tree_state(tmp_path) == before and not web and refusals() == [TEXT] * 2


# ------------------------------------------------------------------ the About page

def test_about_says_nothing(qtbot):
    from cdumm.gui.pages.about_page import AboutPage

    page = AboutPage()
    qtbot.addWidget(page)
    page.show()

    def claims():
        return [label.text() for label in page.findChildren(QLabel) if label.isVisible()
                and any(word in label.text().lower() for word in ("up to date", "available"))]

    cards = page._layout.count()
    assert not claims() and page._update_status.isHidden()
    page.retranslate_ui()
    assert not claims() and page._update_status.isHidden()
    page.set_update_status(NEWER["tag"], NEWER["url"], NEWER["body"])
    page.retranslate_ui()
    assert not claims() and page._update_status.isHidden()
    assert page._layout.count() == cards, "a card with a download link"


# ------------------------------------------------------------------ the start of the program

def test_old_file_stays(tmp_path):
    """The start stops at the one-instance check, long before any window."""
    from tests.fork.test_reports import _child

    old = tmp_path / "CDUMM3.exe.old"
    old.write_bytes(b"the player's own copy")
    result = _child(tmp_path, """
        import PySide6.QtWidgets
        PySide6.QtWidgets.QApplication = Mock(side_effect=AssertionError("no window here"))
        from cdumm import main
        main.try_acquire_gui_lock = lambda folder: (False, "closed for this test")
        sys.frozen, sys.executable = True, str(Path.cwd() / "CDUMM3.exe")
        assert policy.enabled()
        assert main.main() == 0
        assert not policy.blocked_actions(1)
        print("stopped at the lock")
    """)
    assert result.returncode == 0 and "stopped at the lock" in result.stdout, result.stderr
    assert "closed for this test" in result.stdout + result.stderr
    assert old.read_bytes() == b"the player's own copy"


# ------------------------------------------------------------------ what stays

def test_notes_and_nexus(monkeypatch, qtbot, web):
    """Checking mods for updates and the notes about this version are no self-update."""
    from cdumm.engine import nexus_api
    from cdumm.gui import changelog

    asked = []

    def answer(endpoint, key):
        asked.append(endpoint)
        if "updated.json" in endpoint:
            return [{"mod_id": 12, "latest_file_update": 2_000_000_000, "latest_mod_activity": 0}]
        return {"files": [{"file_id": 2, "name": "Speed", "version": "2.0", "category_id": 1,
                           "category_name": "MAIN", "uploaded_timestamp": 2_000_000_000,
                           "file_name": "Speed-12-2-0-2000000000.zip"}], "file_updates": []}

    monkeypatch.setattr(nexus_api, "_api_request", answer)
    found, checked, *_ = nexus_api.check_mod_updates(
        [{"id": 1, "name": "Speed", "version": "1.0", "nexus_mod_id": 12,
          "nexus_last_checked_at": 0, "nexus_real_file_id": 0, "drop_name": "Speed"}], "key")
    assert [(status.local_key, status.latest_version) for status in found] == [(("mod", 1), "2.0")]
    assert checked and len(asked) == 2 and "updated.json" in asked[0] and "/12/files" in asked[1]

    thread = Mock()
    monkeypatch.setattr("threading.Thread", thread)
    window = SimpleNamespace(_db=Mock(), _nexus_rate_limited_until=0)
    window._db.connection.execute.return_value.fetchall.side_effect = [
        [(1, "Speed", "1.0", 12, 0, 0, "Speed")], []]
    monkeypatch.setattr("cdumm.storage.config.Config.get", lambda self, key: "key")
    Window._run_nexus_update_check(window)
    thread.return_value.start.assert_called_once_with()

    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(900, 700)
    notes = changelog.PatchNotesDialog(parent, latest_only=True)
    assert notes.titleLabel.text() and not web


def test_no_new_way_to_a_release():
    """A place that a later upstream adds must be looked at before this list grows."""
    from tests.fork.test_loader_policy import places

    window = "gui/fluent_window.CdummWindow."
    assert places({"GITHUB_REPO", "RELEASES_URL", "_release_asset_url", "check_for_update", "urlopen",
                   "urlretrieve", "UpdateCheckWorker", "UpdateDownloadWorker", ".old", ".part",
                   "_check_for_updates", "_on_update_available", "_show_update_banner",
                   "_start_direct_update_download", "set_update_status"}) == {
        "engine/update_checker", "engine/update_checker._release_asset_url",
        "engine/update_checker.check_for_update", "engine/update_checker.UpdateCheckWorker",
        "engine/update_checker.UpdateCheckWorker.run", "engine/update_checker.UpdateDownloadWorker",
        "engine/update_checker.UpdateDownloadWorker.run", "main.main", window + "__init__",
        window + "_check_for_updates", window + "_on_update_available",
        window + "_show_update_banner", window + "_start_direct_update_download",
        "gui/pages/about_page.AboutPage.set_update_status",
        # other downloads: mods and their data from Nexus, and a sound tool the fork refuses
        "engine/nexus_api._api_request", window + "_handle_nxm_url._worker",
        "engine/game_index.download_vgmstream._get"}
