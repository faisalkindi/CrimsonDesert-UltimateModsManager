"""A batch uninstall removes its mods after the Apply it started, or not at all.

Real page method, _on_apply, _run_qprocess, database and mod manager. The worker is a small
Python process that says what an Apply worker says.
"""
import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QProcess, QTimer
from PySide6.QtWidgets import QApplication

from cdumm import fork_guard
from cdumm.engine.mod_manager import ModManager
from cdumm.gui import apply_watchdog, fluent_window as gui
from cdumm.gui.pages import mods_page
from cdumm.gui.pages.mods_page import ModsPage
from cdumm.i18n import tr
from cdumm.storage.database import Database

WORKER = """
import json, os, sys, time
def say(**msg):
    print(json.dumps(msg | {"run_id": os.environ.get("CDUMM_RUN_ID")}), flush=True)
how = sys.argv[1]
if how == "success":
    say(type="done", ok=True)
elif how == "error":
    say(type="error", msg="could not write")
    sys.exit(1)
elif how == "crash":
    import ctypes
    ctypes.windll.kernel32.ExitProcess(0xC0000005)
else:
    say(type="progress", pct=1, msg="working")
    time.sleep(30)
"""


class _Window(QObject):
    """Window and page in one."""
    _on_apply = gui.CdummWindow._on_apply
    _run_qprocess = gui.CdummWindow._run_qprocess
    _resume_timers = gui.CdummWindow._resume_timers
    _sync_db = gui.CdummWindow._sync_db
    _ctx_batch_uninstall = ModsPage._ctx_batch_uninstall

    def window(self):
        return self


@pytest.fixture(params=["1", "0"], ids=["companion", "policy off"])
def window(tmp_path, monkeypatch, request):
    import qfluentwidgets

    monkeypatch.setenv("CDUMM_FORK_POLICY", request.param)
    app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "library.db")
    db.initialize()
    for mid in (1, 2, 3):
        db.connection.execute("INSERT INTO mods (id, name, mod_type, enabled, priority) "
                              "VALUES (?, ?, 'paz', 1, ?)", (mid, f"mod {mid}", mid))
    db.connection.commit()
    (tmp_path / "deltas").mkdir()
    win = _Window()
    win._db, win._mod_manager = db, ModManager(db, tmp_path / "deltas")
    win._game_dir = win._vanilla_dir = tmp_path
    win._active_worker, win._startup_context, win._applied_state = None, {}, {}
    win._check_game_running = Mock(return_value=True)
    for name in ("_make_state_tooltip", "_snapshot_applied_state", "_log_activity", "_refresh_all",
                 "_post_apply_verify", "_prompt_macos_steam_launch_options", "refresh",
                 "_snapshot_stamped_version"):
        setattr(win, name, Mock())
    win.how = "success"
    win.bar = Mock()
    monkeypatch.setattr(gui, "InfoBar", win.bar)
    monkeypatch.setattr(mods_page, "InfoBar", win.bar)
    monkeypatch.setattr(qfluentwidgets, "MessageBox", Mock())
    start = QProcess.start

    def start_worker(proc, exe, args):
        if win.how == "missing":
            monkeypatch.setattr(proc, "error", lambda: QProcess.FailedToStart)
            proc.errorOccurred.emit(QProcess.FailedToStart)
        else:
            start(proc, sys.executable, ["-B", "-c", WORKER, win.how])

    monkeypatch.setattr(QProcess, "start", start_worker)
    win.monkeypatch, win.removed = monkeypatch, []
    remove = win._mod_manager.remove_mod
    win._mod_manager.remove_mod = lambda mid: (win.removed.append(mid), remove(mid))
    yield win
    worker = win._active_worker
    if isinstance(worker, QProcess):
        worker.kill()
        worker.waitForFinished(5000)
    for timer in win.findChildren(QTimer):
        timer.stop()
    win.deleteLater()
    app.processEvents()
    db.close()


def _mods(win):
    return win._db.connection.execute("SELECT id, enabled FROM mods ORDER BY id").fetchall()


def _idle(win, qtbot):
    qtbot.waitUntil(lambda: win._active_worker is None, timeout=15000)


def _on_again_then_apply(win, qtbot):
    """The player switches the mods on again. A later Apply that works must leave them there."""
    assert _mods(win) == [(1, 0), (2, 0), (3, 1)]
    for mid in (1, 2):
        win._mod_manager.set_enabled(mid, True)
    win.how = "success"
    win._post_apply_verify.reset_mock()
    win._on_apply()
    _idle(win, qtbot)
    win._post_apply_verify.assert_called_once()     # it did work
    assert win.removed == [] and _mods(win) == [(1, 1), (2, 1), (3, 1)]


def test_uninstall_removes_once(window, qtbot):
    window._ctx_batch_uninstall([1, 2])
    assert window.removed == [] and len(_mods(window)) == 3
    _idle(window, qtbot)
    assert window.removed == [1, 2] and _mods(window) == [(3, 1)]
    window._on_apply()
    _idle(window, qtbot)
    assert window.removed == [1, 2] and _mods(window) == [(3, 1)]


@pytest.mark.parametrize("stay", [(2,), (1, 2), ()], ids=["one stays", "both stay", "none stays"])
def test_uninstall_tells_what_stayed(window, qtbot, stay):
    """Deleting a mod's rows can fail. What is counted as removed is gone, and the player
    reads which mods are still there, and why."""
    con = window._db.connection
    con.execute("CREATE TRIGGER stay BEFORE DELETE ON mods WHEN OLD.id IN "
                f"({', '.join(map(str, stay)) or 0}) BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    window._ctx_batch_uninstall([1, 2])
    _idle(window, qtbot)
    assert _mods(window) == [(mid, 0) for mid in stay] + [(3, 1)]
    told = [call.args for call in window._log_activity.call_args_list if call.args[0] == "remove"]
    gone, lines = 2 - len(stay), [f"mod {mid}: disk full" for mid in stay]
    counted = [("remove", tr("activity.msg_removed_after_revert", count=gone))] * bool(gone)
    if stay:
        window.bar.error.assert_called_once()
        shown = window.bar.error.call_args.kwargs
        assert shown["title"] == tr("main.uninstall_failed") and shown["duration"] == -1
        assert shown["content"].splitlines() == lines
        counted.append(("remove", tr("main.uninstall_failed"), "\n".join(lines)))
    else:
        window.bar.error.assert_not_called()
    assert told == counted
    window._post_apply_verify.assert_called_once()


def test_many_mods_that_stay(window):
    """The bar names ten of them. The activity list has them all."""
    con = window._db.connection
    con.execute("DELETE FROM mods")
    con.executemany("INSERT INTO mods (id, name, mod_type, enabled, priority) "
                    "VALUES (?, ?, 'paz', 0, ?)", [(i, f"mod {i}", i) for i in range(1, 41)])
    con.execute("CREATE TRIGGER stay BEFORE DELETE ON mods "
                "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    con.commit()
    window._ctx_batch_uninstall(list(range(1, 41)))
    assert len(_mods(window)) == 40
    lines = [f"mod {i}: disk full" for i in range(1, 41)]
    assert window.bar.error.call_args.kwargs["content"].splitlines() == [
        *lines[:10], tr("conflicts.and_n_more", count=30)]
    assert window._log_activity.call_args.args[2].splitlines() == lines


def test_disabled_mod_that_cannot_be_removed(window, qtbot):
    """Mods that are off go without an Apply. One that stays doesn't keep the others."""
    con = window._db.connection
    con.execute("UPDATE mods SET enabled = 0 WHERE id IN (1, 2)")
    con.execute("CREATE TRIGGER stay BEFORE DELETE ON mods WHEN OLD.id = 1 "
                "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    con.commit()
    window._ctx_batch_uninstall([1, 2, 3])
    assert _mods(window) == [(1, 0), (3, 0)]
    _idle(window, qtbot)
    assert _mods(window) == [(1, 0)]
    window.bar.error.assert_called_once()
    assert window.bar.error.call_args.kwargs["content"] == "mod 1: disk full"


@pytest.mark.parametrize("how", ["error", "crash", "missing", "refused", "stalled"])
def test_failed_apply_ends_the_uninstall(window, qtbot, how):
    if how == "refused" and gui.fork_policy.enabled() is False:
        pytest.skip("nothing is refused with the policy off")
    window.how = how
    with window.monkeypatch.context() as patch:
        if how == "refused":
            patch.setattr(fork_guard, "stage_only", lambda: True)
        if how == "stalled":
            patch.setattr(apply_watchdog, "is_apply_stalled", lambda **kw: True)
        window._ctx_batch_uninstall([1, 2])
        if how == "stalled":
            assert window._active_worker.waitForStarted(5000)
            watchdog, = [t for t in window.findChildren(QTimer) if t.interval() == 10000]
            watchdog.timeout.emit()
        _idle(window, qtbot)
    window.bar.error.assert_called()
    window._post_apply_verify.assert_not_called()
    _on_again_then_apply(window, qtbot)


@pytest.mark.parametrize("why", ["not ready", "game updated", "game running", "tooltip"])
def test_apply_that_never_starts_ends_the_uninstall(window, qtbot, why):
    if why == "not ready":
        game, window._game_dir = window._game_dir, None
    elif why == "game updated":
        window._startup_context = {"game_updated": True}
    elif why == "game running":
        window._check_game_running.return_value = False
    else:
        window._make_state_tooltip.side_effect = RuntimeError("no parent")
    try:
        window._ctx_batch_uninstall([1, 2])
    except RuntimeError:
        assert why == "tooltip"
    assert window._active_worker is None
    if why == "not ready":
        window._game_dir = game
    window._startup_context = {}
    window._check_game_running.return_value = True
    window._make_state_tooltip.side_effect = None
    _on_again_then_apply(window, qtbot)


def test_uninstall_while_another_apply_runs(window, qtbot):
    """That Apply still holds the mods in the game, so its success must not remove them."""
    window._on_apply()
    running = window._active_worker
    window._ctx_batch_uninstall([1, 2])
    window.bar.warning.assert_called_once()
    assert window._active_worker is running
    _idle(window, qtbot)
    window._post_apply_verify.assert_called_once()
    assert window.removed == [] and _mods(window) == [(1, 0), (2, 0), (3, 1)]
    _on_again_then_apply(window, qtbot)
