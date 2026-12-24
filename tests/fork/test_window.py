"""Offscreen contract between the companion worker and the upstream UI."""
from __future__ import annotations

import ast
import inspect
import json
import logging
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from PySide6.QtCore import QEvent, QObject, QProcess, QByteArray, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget

from cdumm import fork_policy as policy

DONE = {"type": "done", "ok": True}
ERROR = {"type": "error", "msg": "Stopped", "blocked": [
    {"message": "Stopped", "paths": ["file.dat"]}]}
CRASH = "The background task stopped unexpectedly (code 7)."
FAILED = "Did not finish. See the message."
_qt_open_url = QDesktopServices.openUrl


@pytest.fixture(autouse=True)
def app(monkeypatch):
    application = QApplication.instance() or QApplication([])
    exceptions = []
    monkeypatch.setattr(sys, "excepthook", lambda *exc: exceptions.append(exc))
    yield application
    application.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not exceptions


@pytest.fixture
def window():
    from cdumm import fork_window
    return fork_window


@pytest.mark.parametrize("finals,code,crash,reason", [
    ([DONE], 0, False, None),
    ([], 0, False, "without reporting a result"),
    ([DONE], 3, False, "3"),
    ([DONE], 0, True, "unexpectedly"),
    ([ERROR], 1, False, "Stopped\nfile.dat"),
    ([ERROR, DONE], 0, False, "final"),
    ([DONE, DONE], 0, False, "final"),
    ([{"type": "done"}], 0, False, "ok"),
    ([dict(DONE, ok=1)], 0, False, "ok"),
    ([dict(DONE, ok=False)], 0, False, "ok"),
    ([dict(DONE, ok=None)], 0, False, "ok"),
])
def test_judge(window, finals, code, crash, reason):
    done, text = window.judge(finals, [], code, crash)
    if reason is None:
        assert done == DONE and not text
    else:
        assert done is None and reason in text
        if ERROR in finals:
            assert text.startswith("Stopped\nfile.dat")


@pytest.mark.parametrize("verb,expected", [
    ("inspect", dict(type="done", error="T")),
    ("diagnose", dict(type="done", report="T")),
    ("import_batch", dict(type="batch_item", index=-1, name="Batch import", error="T")),
    ("reimport_batch", dict(type="batch_item", index=-1, name="Reimport", error="T")),
    ("verify", dict(type="error", msg="T")),
])
def test_failure_line(window, verb, expected):
    assert window.failure_line(verb, "T") == expected


def test_error_text(window):
    records = ERROR["blocked"] * 500 + [dict(message="Unmatched", paths=["other.dat"])]
    msg = dict(ERROR, msg="Before\n" + "Stopped\n" * 500 + "After", blocked=records)
    assert window.error_text(msg).splitlines() == [
        "Before", "Stopped", "file.dat", "After", "Unmatched", "other.dat"]
    assert len(window.error_text({"msg": "X\n" * 500 + "\n".join(map(str, range(50)))}).splitlines()) <= 12


def wire(proc, obj):
    tag = proc.processEnvironment().value("CDUMM_RUN_ID")
    return json.dumps({"run_id": tag, **obj}).encode() + b"\r\n"


def listen(proc):
    events = []

    def read():
        events.extend(json.loads(line) for line in proc.readAllStandardOutput().data().splitlines())

    proc.readyReadStandardOutput.connect(read)
    proc.finished.connect(lambda code, status: events.append((code, status)))
    return events


@pytest.fixture
def pipe(window, monkeypatch):
    proc = QProcess()
    events = listen(proc)
    data = bytearray()

    def drain(_proc):
        raw = QByteArray(bytes(data))
        data.clear()
        return raw

    def send(chunk):
        data.extend(chunk)
        proc.readyReadStandardOutput.emit()

    monkeypatch.setattr(QProcess, "readAllStandardOutput", drain)
    reader = window.attach(proc, "verify")
    return proc, reader, send, events


@pytest.mark.parametrize("verb", ["import_batch", "reimport_batch"])
def test_batch_final_error_keeps_its_path(pipe, window, verb):
    """The worker settles item errors itself. What it still reports at the end is shown whole."""
    proc, reader, send, events = pipe
    reader.verb = verb
    item = dict(type="batch_item", index=0, name="sample", error="Stopped")
    send(wire(proc, item))
    send(wire(proc, ERROR))
    reader._finish()
    assert reader.failed and policy.end_text(proc, "complete") == FAILED
    assert events == [dict(item, run_id=reader.run_id), window.failure_line(verb, "Stopped\nfile.dat")]


@pytest.mark.parametrize("final", [DONE, ERROR], ids=["done", "error"])
def test_batch_item_in_last_read(pipe, window, monkeypatch, final):
    proc, reader, _, events = pipe
    reader.verb = "import_batch"
    item = dict(type="batch_item", index=0, name="sample", error="Stopped")
    pending = wire(proc, item) + wire(proc, final)
    monkeypatch.setattr(QProcess, "readAllStandardOutput", lambda _: QByteArray(pending))
    reader._finish()
    assert reader.failed == (final is ERROR)
    assert events == [dict(item, run_id=reader.run_id),
                      dict(DONE, run_id=reader.run_id) if final is DONE
                      else window.failure_line("import_batch", "Stopped\nfile.dat")]


@pytest.mark.parametrize("where", ["item", "outside"])
@pytest.mark.parametrize("site", ["import", "reimport"])
def test_refused_batch_reaches_player(app, tmp_path, monkeypatch, qtbot, site, where):
    """Real worker process, real reader, real callers: three mods, one refusal."""
    from cdumm.engine import mod_source_path
    from cdumm.gui import fluent_window as gui
    from cdumm.gui.pages import mods_page as mods
    from tests.fork.test_reports import _BATCH, _SETUP, _batch_args

    _batch_args(tmp_path, "import_batch")
    paths = [tmp_path / f"{name}.zip" for name in ("one", "two", "three")]
    script = _SETUP + _BATCH + textwrap.dedent("""
        refuse_item = lambda result: %s
        real = Database.initialize
        Database.initialize = lambda self: (%s, real(self))
        worker.worker_main(sys.argv[1:])
    """ % (("deny()", "None") if where == "item" else ("None", "swallow()")))
    start = QProcess.start
    monkeypatch.setattr(QProcess, "start", lambda proc, exe, args: start(
        proc, exe, ["-B", "-X", "utf8", "-c", script, *args[args.index("--worker") + 1:]]))
    host = QObject()
    host.window = lambda: host
    host._game_dir = host._deltas_dir = tmp_path
    host._db = SimpleNamespace(db_path=tmp_path / "library.db")
    host._active_worker, host._import_errors, host._import_queue = None, [], []
    host._mod_manager = None
    for attr in ("_refresh_all", "_sync_db", "_log_activity", "_process_next_import",
                 "_make_state_tooltip", "_resume_timers"):
        setattr(host, attr, Mock())
    tip, bar = host._make_state_tooltip.return_value, Mock()
    for module in (gui, mods):
        monkeypatch.setattr(module, "InfoBar", bar)
    if site == "import":
        gui.CdummWindow._launch_batch_import(host, paths)
    else:
        host._mod_manager = Mock()
        host._mod_manager.list_mods.return_value = [
            {"id": i, "name": path.stem} for i, path in enumerate(paths, 1)]
        monkeypatch.setattr(mod_source_path, "resolve_reimport_source",
                            lambda m, *a, **kw: str(paths[m["id"] - 1]))
        mods.ModsPage._ctx_batch_reimport(host, [1, 2, 3], skip_confirm=True)
    qtbot.waitUntil(lambda: host._active_worker is None, timeout=20000)

    refusal = "CDUMM: stopped\nMühle/日本\nout"
    name = "two.zip" if where == "item" else "Batch import" if site == "import" else "Reimport"
    done = 2 if where == "item" else 3
    bar.success.assert_not_called()
    bar.warning.assert_called_once()
    content = bar.warning.call_args.kwargs["content"]
    if site == "import":
        assert host._import_errors == [f"{name}: {refusal}"]
        assert content == f"{done} imported, 1 failed."
        assert tip.setContent.call_args.args[0] == f"Completed! {done}/3 imported"
    else:
        assert f"{name}: {refusal}" in content and content.count("CDUMM: stopped") == 1
        assert content.startswith(mods.tr("reimport.issues_body", done=done, failed=1, errors=""))
        assert tip.setContent.call_args.args[0] == mods.tr("reimport.finished_tip", done=done, total=3)


def test_partial_and_one_final(pipe):
    proc, reader, send, events = pipe
    tag = proc.processEnvironment().value("CDUMM_RUN_ID")
    assert UUID(tag).version == 4 and reader.parent() is proc
    progress = {"type": "progress", "msg": "working"}
    data = wire(proc, progress) + wire(proc, DONE)
    send(data[:10])
    assert not events
    send(data[10:-1])
    send(data[-1:])
    assert events == [dict(progress, run_id=tag)]
    proc.stateChanged.emit(QProcess.Running)
    proc.stateChanged.emit(QProcess.NotRunning)
    assert events[-1] == dict(DONE, run_id=tag)
    proc.readChannelFinished.emit()
    reader._finish()
    assert len(events) == 2 and not reader.failed


@pytest.mark.parametrize("fault", ["junk", "nonobject", "run_id", "untagged", "cut", "after", "two", "error"])
def test_bad_stream(pipe, fault):
    proc, reader, send, events = pipe
    done = wire(proc, DONE)
    data, reason = {
        "junk": (b"junk\n" + done, "JSON"),
        "nonobject": (b"[]\n" + done, "JSON"),
        "run_id": (wire(proc, {"type": "progress", "run_id": "wrong"}) + done, "run_id"),
        "untagged": (b'{"type":"progress"}\n' + done, "run_id"),
        "cut": (done.rstrip(), "line"),
        "after": (done + wire(proc, {"type": "progress"}), "after"),
        "two": (done + done, "final"),
        "error": (wire(proc, ERROR) + done, "Stopped\nfile.dat"),
    }[fault]
    send(data)
    assert not events
    reader._finish()
    reader._finish()
    assert reader.failed and len(events) == 1
    assert events[0]["type"] == "error" and reason in events[0]["msg"]


@pytest.mark.parametrize("stop", ["kill", "terminate"])
def test_watchdog(pipe, stop):
    proc, reader, send, events = pipe
    send(wire(proc, DONE))
    getattr(proc, stop)()
    reader._finish()
    assert reader.failed and not events


@pytest.mark.parametrize("handled", [False, True])
def test_bad_working_directory(app, window, handled, tmp_path):
    proc = QProcess()
    events = listen(proc)
    if handled:
        proc.errorOccurred.connect(lambda err: events.append(err))
    window.attach(proc, "fix")
    # The process fixture permits only Python. Force the same OS start
    # failure by giving Python a nonexistent working directory.
    proc.setWorkingDirectory(str(tmp_path / "missing"))
    proc.start(sys.executable, ["-B", "-c", "pass"])
    proc.waitForStarted(2000)
    app.processEvents()
    assert proc.error() == QProcess.FailedToStart
    assert policy.end_text(proc, "ok") == FAILED
    if handled:
        assert events == [QProcess.FailedToStart]
    else:
        assert len(events) == 2 and events[1] == (1, QProcess.NormalExit)
        assert "could not start" in events[0]["msg"]


@pytest.mark.parametrize("verb", ["verify", "inspect"])
def test_refused_start(app, monkeypatch, verb):
    proc = QProcess()
    events = listen(proc)
    monkeypatch.setattr(proc, "start", Mock(side_effect=AssertionError))
    policy.start_worker(proc, sys.executable, ["--worker", verb])
    assert not events
    app.processEvents()
    assert len(events) == 2 and events[-1] == (1, QProcess.NormalExit)
    record = policy.blocked_actions()[-1]
    if verb == "inspect":
        assert events[0] == dict(type="done", error=record.message)
    else:
        assert events[0] == dict(type="error", msg=record.message)
    from cdumm import fork_window
    reports = fork_window.Reports(app)
    reports.timer.stop()
    reports._absorb([record])
    assert not reports.items
    reports.deleteLater()


@pytest.mark.parametrize("argument", ["file\0suffix", Path("file"), 7, None])
def test_invalid_worker_argument(argument):
    from cdumm.platform import worker_command

    proc = Mock(spec_set=["start"])
    args = worker_command(["--worker", "verify", argument])
    with pytest.raises(policy.PolicyRefusal):
        policy.start_worker(proc, *args)
    proc.start.assert_not_called()


def test_policy_off(app, monkeypatch):
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    register = Mock()
    monkeypatch.setattr(QDesktopServices, "setUrlHandler", register)
    proc = Mock(spec_set=["start"])
    policy.start_worker(proc, "original", ["args"])
    proc.start.assert_called_once_with("original", ["args"])
    assert policy.end_text(proc, "complete") == "complete"
    policy.attach_reports(app)
    register.assert_not_called()
    assert not hasattr(app, "_cdumm_reports")


CHILD = """import os, json
print(json.dumps(dict(type='done', ok=True, run_id=os.environ['CDUMM_RUN_ID'])), flush=True)
"""


@pytest.mark.parametrize("mode", ["success", "crash", "empty"])
def test_real_exit(window, mode):
    proc = QProcess()
    events = listen(proc)
    reader = window.attach(proc, "verify")
    code = {"success": CHILD, "empty": "pass",
            "crash": "import ctypes; ctypes.windll.kernel32.ExitProcess(0xC0000005)"
            if sys.platform == "win32" else "import signal, os; os.kill(os.getpid(), signal.SIGKILL)"}[mode]
    proc.start(sys.executable, ["-B", "-c", code])
    assert proc.waitForFinished(10000)
    assert len(events) == 2 and events[1] == (proc.exitCode(), proc.exitStatus())
    assert reader.failed == (mode != "success")
    if mode == "success":
        assert events[0]["type"] == "done"
    else:
        assert events[0]["type"] == "error"
        assert ("unexpectedly" if mode == "crash" else "without reporting") in events[0]["msg"]


def test_close_while_running(app, window):
    import shiboken6
    parent = QWidget()
    proc = QProcess(parent)
    events = listen(proc)
    reader = window.attach(proc, "verify")
    proc.start(sys.executable, ["-B", "-c", CHILD + "import time; time.sleep(15)"])
    assert proc.waitForReadyRead(5000)
    parent.close()
    proc.kill()
    proc.waitForFinished(5000)
    assert reader.failed and events == [(proc.exitCode(), proc.exitStatus())]
    pending = QProcess(parent)
    late = listen(pending)
    window.attach(pending, "verify").fail_start("cancelled")
    parent.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(reader) and not late


def test_missing_exe_and_app_exit(tmp_path):
    """Run a separate Qt event loop so quitting cannot close pytest's app."""
    script = """
import sys
from pathlib import Path
from PySide6.QtCore import QProcess, QTimer
from PySide6.QtWidgets import QApplication, QWidget
from cdumm import fork_window

app = QApplication([])
parent = QWidget()
missing = Path.cwd() / "nonexistent.exe"
assert not missing.exists()
for handled in (False, True):
    proc = QProcess(parent)
    events = []
    proc.readyReadStandardOutput.connect(lambda: events.append(bytes(proc.readAllStandardOutput())))
    proc.finished.connect(lambda *args: events.append("finished"))
    if handled:
        proc.errorOccurred.connect(lambda error: events.append(error))
    fork_window.attach(proc, "verify")
    proc.start(str(missing), [])
    proc.waitForStarted(2000)
    app.processEvents()
    if handled:
        assert events == [QProcess.FailedToStart], events
    else:
        assert len(events) == 2 and b"could not start" in events[0] and events[1] == "finished", events

worker = QProcess(parent)
reader = fork_window.attach(worker, "verify")
worker.start(sys.executable, ["-B", "-c", "import time; time.sleep(10)"])
assert worker.waitForStarted(3000)
def shutdown():
    worker.kill()
    worker.waitForFinished(3000)
    parent.deleteLater()
app.aboutToQuit.connect(shutdown)
QTimer.singleShot(0, app.quit)
app.exec()
assert reader.failed
"""
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=tmp_path,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "Traceback" not in result.stderr, result.stderr


@pytest.fixture
def reports(app, window, monkeypatch):
    records = []
    widget = QWidget()
    widget.navigationInterface = object()
    monkeypatch.setattr(QApplication, "topLevelWidgets", lambda: [widget])
    monkeypatch.setattr(policy, "blocked_actions",
                        lambda cursor: [r for r in records[-2000:] if r.sequence > cursor])
    monkeypatch.setattr(window, "_claimed", set())
    window._notes.clear()
    clock = [10.]
    monkeypatch.setattr(window, "monotonic", lambda: clock[0])
    obj = window.Reports(app)
    assert obj.timer.interval() == 400
    obj.timer.stop()
    obj.show = Mock()
    yield obj, records, widget, clock
    obj.deleteLater()
    widget.deleteLater()


def record(n, msg="Denied"):
    return policy.BlockedAction(n, "write", ("file.dat",), msg)


def test_hyperlink_buttons(app, monkeypatch):
    from qfluentwidgets import HyperlinkButton

    links = ["http://example.invalid/", "https://example.invalid/help",
             "file:///example/folder", "mailto:help@example.invalid"]
    schemes = {QUrl(link).scheme() for link in links}
    register = Mock(wraps=QDesktopServices.setUrlHandler)
    monkeypatch.setattr(QDesktopServices, "setUrlHandler", register)
    opened = Mock(return_value=False)
    monkeypatch.setattr(policy, "open_external", opened)
    policy.attach_reports(app)
    policy.attach_reports(app)
    reports = app._cdumm_reports
    try:
        # Only use native dispatch after verifying all four schemes are captured.
        assert {call.args[0] for call in register.call_args_list} == schemes
        assert register.call_count == 4
        assert all(call.args[1] is reports for call in register.call_args_list)
        monkeypatch.setattr(QDesktopServices, "openUrl", _qt_open_url)
        for link in links:
            button = HyperlinkButton(link, "Example")
            button.click()
            opened.assert_called_once_with(QUrl(link))
            opened.reset_mock()
    finally:
        for scheme in schemes:
            QDesktopServices.unsetUrlHandler(scheme)
        reports.timer.stop()
        reports.deleteLater()
        del app._cdumm_reports


def test_about_card_and_folder(reports, app, window, monkeypatch, qtbot):
    """The button of an About card and a folder address end in one notice each."""
    from cdumm.gui.pages import about_page

    obj, _, widget, _ = reports
    widget.show()
    obj.handle_links()
    try:
        monkeypatch.setattr(QDesktopServices, "openUrl", _qt_open_url)
        card = about_page._LinkCard(about_page.FluentIcon.HELP, "about.title", "about.title",
                                    "https://example.invalid/x")
        qtbot.addWidget(card)
        app.clipboard().setText("previous")
        qtbot.mouseClick(card._link_btn, Qt.LeftButton)
        obj.tick()
        obj.tick()
        obj.show.assert_called_once()
        assert obj.show.call_args.args[2] == (
            "Address: https://example.invalid/x\nIt is on your clipboard.")
        assert app.clipboard().text() == "https://example.invalid/x"
        QDesktopServices.openUrl(QUrl.fromLocalFile("C:/sample folder"))
        obj.tick()
        assert obj.show.call_count == 2
        assert app.clipboard().text() == "file:///C:/sample folder"
    finally:
        obj.release_links()


def test_links_released_at_exit(tmp_path):
    """Qt must not keep a handler of an object that goes away with the app."""
    script = """
from PySide6.QtCore import QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from cdumm import fork_policy

taken, released = [], []
take, release = QDesktopServices.setUrlHandler, QDesktopServices.unsetUrlHandler
QDesktopServices.setUrlHandler = lambda scheme, *args: (taken.append(scheme), take(scheme, *args))
QDesktopServices.unsetUrlHandler = lambda scheme: (released.append(scheme), release(scheme))
app = QApplication([])
fork_policy.attach_reports(app)
fork_policy.attach_reports(app)
assert sorted(taken) == ["file", "http", "https", "mailto"], taken
QTimer.singleShot(0, lambda: (print("running", released), app.quit()))
app.exec()
print("ended", sorted(released))
"""
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=tmp_path,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "Traceback" not in result.stderr, result.stderr
    assert result.stdout.splitlines() == [
        "running []", "ended ['file', 'http', 'https', 'mailto']"]


def test_attach_once(app, window, monkeypatch):
    policy.attach_reports(app)
    policy.attach_reports(app)
    reports = app._cdumm_reports
    assert isinstance(reports, window.Reports)
    assert app.findChildren(window.Reports) == [reports]
    reports.timer.stop()
    reports.deleteLater()
    del app._cdumm_reports


def test_single_change(reports):
    obj, records, widget, _ = reports
    widget.show()
    records.append(record(1))
    obj.tick()
    _, title, body, _ = obj.show.call_args.args
    assert title == "CDUMM Companion stopped 1 change"
    assert body.endswith("This change was not made.")


def test_reports_once(reports, caplog):
    obj, records, widget, clock = reports
    records.extend([record(1), record(2)])
    obj.tick()
    assert obj.cursor == 0
    widget.show()
    for _ in range(3):
        obj.tick()
        clock[0] += 3
    obj.show.assert_called_once()
    parent, title, body, duration = obj.show.call_args.args
    assert parent is widget and duration == -1
    assert title == "CDUMM Companion stopped 2 changes"
    assert body.count("Denied") == 1 and "2" in body and "file.dat" in body
    assert body.endswith("These changes were not made.")
    assert caplog.text.count("Denied") == 2
    records.append(record(3))
    clock[0] = 11
    obj.tick()
    assert obj.show.call_count == 1
    clock[0] = 12
    obj.tick()
    assert obj.show.call_count == 2


def test_show_refuses(reports):
    obj, records, widget, clock = reports
    widget.show()
    records.append(record(1))

    def refuse(*args):
        records.append(record(len(records) + 1))
        obj.tick()
        raise policy.PolicyRefusal("Denied", len(records))

    obj.show.side_effect = refuse
    for _ in range(6):
        obj.tick()
        clock[0] += 3
    assert obj.show.call_count == 2 and obj.cursor == 3
    assert sum(obj.items.values()) == 3


def test_refresh_rearms_after_next_refusal(reports):
    obj, records, widget, clock = reports
    widget.show()

    def refuse_during_show(*args):
        records.append(record(len(records) + 1))

    obj.show.side_effect = refuse_during_show
    for cycle in (1, 2):
        records.append(record(len(records) + 1))
        for _ in range(3):
            obj.tick()
            clock[0] += 3
        assert obj.show.call_count == 2 * cycle


def test_recent_refusals(reports):
    obj, records, widget, clock = reports
    widget.show()
    records.extend(record(i, f"Denied {i}") for i in range(1, 8))
    obj.tick()
    assert obj.show.call_args.args[2].splitlines()[::2][:6] == [
        f"Denied {i}" for i in range(7, 1, -1)]
    records.append(record(8, "Denied 1"))
    clock[0] += 3
    obj.tick()
    _, title, body, _ = obj.show.call_args.args
    assert "8 changes" in title
    assert body.splitlines()[:2] == ["Denied 1 (x2)", "file.dat"]
    assert body.splitlines()[::2][:6] == [
        "Denied 1 (x2)", "Denied 7", "Denied 6", "Denied 5", "Denied 4", "Denied 3"]
    assert "and 1 more in cdumm.log" in body


def test_reports_overflow(reports):
    obj, records, widget, clock = reports
    widget.show()
    records.extend(record(i, f"Denied {i}") for i in range(1, 5001))
    obj.tick()
    assert obj.lost == 3000 and obj.cursor == 5000
    _, title, body, _ = obj.show.call_args.args
    assert "5000" in title and body.count("Denied") == 6
    assert "and 4994 more in cdumm.log" in body


@pytest.mark.parametrize("changed", [True, False])
def test_link_note(reports, monkeypatch, changed):
    obj, records, widget, clock = reports
    widget.show()
    clip = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clip)
    address = "https://example.invalid/folder"
    policy.open_external("old")
    policy.open_external(address)
    clip.text.return_value = "new" if changed else address
    obj.tick()
    obj.tick()
    obj.show.assert_called_once()
    _, title, body, duration = obj.show.call_args.args
    assert duration == 8000 and "does not open links or folders" in title + body
    assert "Address: " + address in body and ("on your clipboard" in body) != changed
    policy.open_external(address + "?private=hidden")
    obj.tick()
    assert "[private address]" in obj.show.call_args.args[2]
    assert "hidden" not in obj.show.call_args.args[2]


def test_sso_clipboard_on_ui_thread(reports, app, caplog):
    obj, _, widget, _ = reports
    widget.show()
    caplog.set_level(logging.INFO)
    address = "https://example.invalid/sso?id=private-id"
    clip = app.clipboard()
    clip.setText("previous")
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(policy.open_external, address).result() is False
    assert clip.text() == "previous"
    obj.tick()
    assert clip.text() == address
    _, title, body, _ = obj.show.call_args.args
    assert body == "Address: [private address]\nIt is on your clipboard."
    assert "private-id" not in caplog.text + title + body


def test_notice_leaves_later_clipboard_alone(reports, app):
    """The bug report goes to the clipboard after its address was offered."""
    obj, _, widget, _ = reports
    widget.show()
    policy.open_external("https://example.invalid/issues")
    app.clipboard().setText("the bug report")
    obj.tick()
    assert app.clipboard().text() == "the bug report"
    assert obj.show.call_args.args[2] == "Address: https://example.invalid/issues"


@pytest.mark.parametrize("address,private", [
    ("https://example.invalid/Accessory", False),
    ("https://sso-tools.invalid/path", False),
    ("file:///C:/sso/Accessory", False),
    ("C:/sso/Accessory", False),
    ("C:/sso/Folder#1", False),
    ("x://user:password@example.invalid/help", True),
    ("login?key=secret", True),
    ("https://SSO.example.invalid/login", True),
    ("https://example.invalid/login/SSO/start", True),
    ("https://example.invalid/help#account", True),
    ("https://:password@example.invalid/help", True),
    ("https://user:password@example.invalid/help", True),
])
def test_address_visibility(reports, caplog, address, private):
    obj, _, widget, _ = reports
    widget.show()
    caplog.set_level(logging.INFO)
    policy.open_external(address)
    obj.tick()
    body = obj.show.call_args.args[2]
    for output in (caplog.text, body):
        assert "password" not in output and "user:" not in output
        assert ("[private address]" in output) == private
        assert (address in output) != private


@pytest.mark.parametrize("enabled", [True, False])
def test_free_download_text(app, monkeypatch, enabled):
    """Nothing was opened, so nothing may say so."""
    import queue
    import webbrowser
    from cdumm import i18n
    from cdumm.gui import fluent_window as gui

    monkeypatch.setenv("CDUMM_FORK_POLICY", str(int(enabled)))
    monkeypatch.setattr(webbrowser, "open", Mock(return_value=True))
    address = "https://example.invalid/mods/7?tab=files"
    app.clipboard().setText("previous")
    host = SimpleNamespace(_nxm_completion_queue=queue.Queue(), _log_activity=Mock())
    host._nxm_completion_queue.put((None, ("premium_required", address), 7, 8, None))
    bar = Mock()
    monkeypatch.setattr(gui, "InfoBar", bar)
    gui.CdummWindow._finish_nxm_download(host)
    bar.info.assert_called_once()
    host._log_activity.assert_called_once()
    content = bar.info.call_args.kwargs["content"]
    activity = host._log_activity.call_args.args[1]
    if not enabled:
        webbrowser.open.assert_called_once_with(address)
        assert content.startswith("Opened the mod's Files tab") and "opening Nexus page" in activity
        return
    assert app.clipboard().text() == address
    for text in (bar.info.call_args.kwargs["title"] + content, activity):
        assert "open" not in text.lower().replace("open it in your browser", "")
    assert content == activity == (
        "The address of the mod's Files tab is on your clipboard. Open it in your "
        "browser and click Mod Manager Download there.")
    i18n.load("de")
    try:
        assert "Zwischenablage" in i18n.tr("main.nxm_files_tab_copied")
    finally:
        i18n.load("en")


def test_no_clipboard(reports, monkeypatch):
    obj, _, widget, _ = reports
    widget.show()
    monkeypatch.setattr(QApplication, "clipboard", Mock(side_effect=RuntimeError))
    policy.open_external("https://example.invalid")
    obj.tick()
    assert obj.show.call_args.args[2] == "Address: https://example.invalid"


def test_replace_persistent_bar(reports, qtbot):
    from qfluentwidgets import InfoBar

    obj, records, widget, clock = reports
    widget.resize(900, 600)
    widget.show()
    del obj.show
    for i in (1, 2):
        records.append(record(i))
        clock[0] += 3
        obj.tick()

    def check_visible():
        visible = [bar for bar in widget.findChildren(InfoBar) if bar.isVisible()]
        assert len(visible) == 1
        assert "Denied (x2)" in visible[0].contentLabel.text()

    qtbot.waitUntil(check_visible, timeout=2000)  # Allow the old bar to fade out.


def test_bar_plain_text(reports, window):
    obj, records, widget, clock = reports
    widget.resize(900, 600)
    widget.show()
    text = "<b>M\u00fcnchen & Co</b>"
    records.append(record(1, text))
    del obj.show
    obj.tick()
    from qfluentwidgets import InfoBar
    bar, = widget.findChildren(InfoBar)
    assert bar.contentLabel.textFormat() == Qt.PlainText
    assert text in bar.contentLabel.text()
    bar.close()


def test_no_migration(tmp_path, monkeypatch):
    from cdumm.gui import fluent_window as gui
    monkeypatch.setattr(gui, "IS_WINDOWS", True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    host = SimpleNamespace(_app_data_dir=tmp_path, _vanilla_dir=tmp_path / "dest",
                           _deltas_dir=tmp_path / "other", _db=None)
    old = tmp_path / "vanilla"
    old.mkdir()
    gui.CdummWindow._migrate_from_appdata(host)
    assert old.exists() and not host._vanilla_dir.exists()


def apply_callback(gui, host):
    """Use the real on_done handler without doing the pre-launch game checks."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(gui.CdummWindow._on_apply)))
    callback, = [n for n in tree.body[0].body if getattr(n, "name", "") == "on_apply_done"]
    scope = dict(vars(gui), self=host, pending=[])
    exec(compile(ast.Module([callback], []), gui.__file__, "exec"), scope)
    return scope["on_apply_done"]


@pytest.mark.parametrize("case", ["refusal", "crash", "success", "refused_start", "missing"])
@pytest.mark.parametrize("site", [
    "verify", "check", "fix", "inspect", "diagnosis", "dialog",
    "import", "apply", "batch", "reimport",
])
def test_caller(site, case, monkeypatch, tmp_path, app, request):
    from cdumm.gui import fluent_window as gui
    from cdumm.gui.pages import mods_page as mods, tool_page as tools
    from cdumm.engine import mod_source_path

    class Host(QObject):
        _on_verify_error = tools.VerifyStatePage._on_verify_error
        _on_verify_done = tools.VerifyStatePage._on_verify_done
        _on_check_error = tools.CheckModsPage._on_check_error
        _on_check_done = tools.CheckModsPage._on_check_done
        _on_inspect_done_from_process = tools.InspectModPage._on_inspect_done_from_process
        _show_import_errors_with_diagnostic = gui.CdummWindow._show_import_errors_with_diagnostic

        def window(self):
            return self

    host = Host()

    def stop_watchdogs():
        # A synchronous FailedToStart can arrive before the caller starts its timer.
        for timer in host.findChildren(QTimer):
            timer.stop()
        assert not [timer.interval() for timer in host.findChildren(QTimer) if timer.isActive()]
        host.deleteLater()

    request.addfinalizer(stop_watchdogs)
    host._game_dir = host._vanilla_dir = host._deltas_dir = tmp_path
    host._db = SimpleNamespace(db_path=tmp_path / "fake.db")
    host._active_worker = host._mod_manager = None
    host._import_errors = []
    host._applied_state = {}
    host._steam_verified = False
    host.inspect_mod_page = host
    for attr in ("_snapshot", "_stat_last", "_stat_state", "_can_run", "_clear_results",
                 "_set_running", "_set_status", "_set_progress", "_add_result_card",
                 "_add_diagnostic_card", "_log_activity", "_refresh_all", "_resume_timers",
                 "_sync_db", "_process_next_import", "_make_state_tooltip", "_progress_detail",
                 "_show_diagnostic_report", "switchTo", "_snapshot_applied_state",
                 "_post_apply_verify", "_prompt_macos_steam_launch_options"):
        setattr(host, attr, Mock())
    tip = host._make_state_tooltip.return_value
    bar = Mock()
    for module in (gui, tools, mods):
        monkeypatch.setattr(module, "tr", lambda key, **kw: key + " " + str(kw))
    monkeypatch.setattr(gui, "InfoBar", bar)
    monkeypatch.setattr(mods, "InfoBar", bar)
    monkeypatch.setattr(gui, "localize", lambda text: text)
    monkeypatch.setattr(gui, "_probe_console_state", Mock())
    monkeypatch.setattr(gui, "_quiet_qprocess", Mock())
    monkeypatch.setattr(gui, "_end_failed_import", Mock())
    monkeypatch.setattr(gui, "_is_reshade_preset_pack", lambda p: False)
    path = tmp_path / "sample.dat"
    monkeypatch.setattr(tools.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(mod_source_path, "resolve_reimport_source", lambda *a, **kw: str(path))
    started = []

    def start(proc, exe, args):
        started.append(proc)
        if case == "missing":
            monkeypatch.setattr(proc, "error", lambda: QProcess.FailedToStart)
            proc.errorOccurred.emit(QProcess.FailedToStart)

    monkeypatch.setattr(QProcess, "start", start)
    if case == "refused_start":
        from cdumm import fork_guard
        monkeypatch.setattr(fork_guard, "stage_only", lambda: True)
    pages = dict(verify=tools.VerifyStatePage, check=tools.CheckModsPage,
                 fix=tools.FixEverythingPage, inspect=tools.InspectModPage)
    cls = gui.CdummWindow
    if site in pages:
        pages[site]._on_run_clicked(host)
    elif site == "diagnosis":
        cls._run_diagnostic_then_show(host, ["sample.dat: bad"], path, "bad")
    elif site == "dialog":
        cls._diagnose_failed_mod(host, path, "bad")
    elif site == "import":
        cls._launch_import_worker(host, path)
    elif site == "apply":
        cls._run_qprocess(host, ["apply"], tip, apply_callback(gui, host))
    elif site == "batch":
        cls._launch_batch_import(host, [path])
    else:
        host._mod_manager = Mock()
        host._mod_manager.list_mods.return_value = [{"id": 1, "name": "sample"}]
        mods.ModsPage._ctx_batch_reimport(host, [1], skip_confirm=True)

    ok = case == "success"
    crashed = case == "crash"
    if case == "refused_start":
        assert not started
        app.processEvents()
        expected = policy.blocked_actions()[-1].message
    elif case == "missing":
        app.processEvents()
        expected = "The background task could not start."
        if site in ("batch", "import", "apply"):
            assert host._active_worker is None
            if site == "apply":
                # The upstream start handler and its on_done each show a bar.
                launch, result = bar.error.call_args_list
                assert "failed to start" in launch.kwargs["title"]
                assert "apply_failed" in result.kwargs["title"]
            else:
                assert len(host._import_errors) == 1
                assert "failed to start" in host._import_errors[0]
            return
    else:
        proc, = started
        code = 7 if crashed else int(not ok)
        status = QProcess.CrashExit if crashed else QProcess.NormalExit
        monkeypatch.setattr(proc, "exitCode", lambda: code)
        monkeypatch.setattr(proc, "exitStatus", lambda: status)
        payload = b""
        if ok and site in ("batch", "reimport"):
            payload += wire(proc, dict(type="batch_item", index=0, name="sample"))
        if not crashed:
            payload += wire(proc, dict(DONE, report="analysis") if ok else ERROR)
        raw = Mock(side_effect=[QByteArray(payload), QByteArray(), QByteArray()])
        monkeypatch.setattr(QProcess, "readAllStandardOutput", raw)
        proc.readyReadStandardOutput.emit()
        proc.readChannelFinished.emit()
        proc.finished.emit(code, status)
        expected = "analysis" if ok else CRASH if crashed else "Stopped\nfile.dat"
    assert host._active_worker is None
    if site in pages:
        host._set_running.assert_called_with(False)
        text, color = host._set_status.call_args.args
        assert color == ("#A3BE8C" if ok else "#BF616A")
        if site == "inspect":
            card = host._add_result_card.call_args
            assert card.kwargs["color"] == color
            if not ok:
                assert card.args[1] == expected
        elif not ok:
            assert expected in text.replace("\\n", "\n")
    elif site == "diagnosis":
        host._set_running.assert_called_with(False)
        assert host._add_result_card.call_args.args[1] == "sample.dat\nbad"
        host._add_diagnostic_card.assert_called_once_with(expected, "sample.dat")
    elif site == "dialog":
        host._show_diagnostic_report.assert_called_once_with("sample.dat", expected)
    elif site in ("import", "apply"):
        assert tip.setContent.call_args.args[0] == ("progress.completed {}" if ok else FAILED)
        if site == "import":
            assert host._import_errors == ([] if ok else ["sample.dat: " + expected])
            assert bar.success.called == ok
        elif ok:
            host._post_apply_verify.assert_called_once()
            bar.error.assert_not_called()
        else:
            call = bar.error.call_args.kwargs
            assert "apply_failed" in call["title"]
            assert ("Apply worker crashed" if crashed else expected) in call["content"]
    elif ok:
        bar.success.assert_called_once()
        assert "1" in bar.success.call_args.kwargs["content"]
        bar.warning.assert_not_called()
    else:
        bar.success.assert_not_called()
        warning = bar.warning.call_args.kwargs
        if site == "batch":
            assert host._import_errors == ["Batch import: " + expected]
            assert "batch_imported_failed" in warning["content"] and "'fail': 1" in warning["content"]
        else:
            assert warning["duration"] == -1
            assert "Reimport: " + expected in warning["content"].replace("\\n", "\n")
