"""Deliver one checked worker result to the window's existing QProcess slots, show what the
guard stopped, and do the window's work on the library and on temp folders."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from collections import deque
from itertools import islice
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QByteArray, QObject, QProcess, QProcessEnvironment, QTimer, Qt, QUrl, SIGNAL, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from cdumm import fork_policy
from cdumm.fork_reports import error_text

_log = logging.getLogger(__name__)


def failure_line(verb, text):
    if verb == "inspect":
        return {"type": "done", "error": text}
    if verb == "diagnose":
        return {"type": "done", "report": text}
    if verb in ("import_batch", "reimport_batch"):
        name = "Batch import" if verb == "import_batch" else "Reimport"
        return {"type": "batch_item", "index": -1, "name": name, "error": text}
    return {"type": "error", "msg": text}


def judge(finals, faults, code, crashed):
    errors = [error_text(msg) for msg in finals if msg.get("type") == "error"]
    errors.extend(dict.fromkeys(faults))
    if crashed:
        errors.append(f"The background task stopped unexpectedly (code {code}).")
    if len(finals) > 1:
        errors.append("The background task sent more than one final message.")
    elif not finals and not crashed:
        errors.append("The background task ended without reporting a result.")
    elif finals and finals[0].get("type") != "error":
        if finals[0].get("type") != "done" or finals[0].get("ok") is not True:
            errors.append("The background task did not confirm success (ok must be true).")
        if code and not crashed:
            errors.append(f"The background task reported success but exited with code {code}.")
    if errors:
        return None, "\n".join(errors)
    return finals[0], None


class WorkerReader(QObject):
    """Filter reads in place. The caller already connected its finished slot."""

    def __init__(self, proc, verb):
        super().__init__(proc)
        self.proc = proc
        self.verb = verb
        self.run_id = str(uuid4())
        self.failed = self.stopped = self._closed = self._ran = False
        self._partial = b""
        self._out = bytearray()
        self._finals = []
        self._faults = []
        env = proc.processEnvironment()
        if env.isEmpty():
            env = QProcessEnvironment.systemEnvironment()
        env.insert("CDUMM_RUN_ID", self.run_id)
        proc.setProcessEnvironment(env)
        proc.readAllStandardOutput = self.take
        proc.kill = self.kill
        proc.terminate = self.terminate
        proc._cdumm_reader = self
        proc.readChannelFinished.connect(self._finish)
        proc.stateChanged.connect(self._state)
        proc.errorOccurred.connect(self._error)

    def take(self) -> QByteArray:
        if not self._closed:
            self._feed(QProcess.readAllStandardOutput(self.proc).data())
        data = QByteArray(bytes(self._out))
        self._out.clear()
        return data

    def _feed(self, data):
        lines = (self._partial + data).split(b"\n")
        self._partial = lines.pop()
        for line in lines:
            line = line.strip()
            try:
                msg = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                msg = None
            if not isinstance(msg, dict):
                self._faults.append("The background task sent an invalid JSON message.")
            elif msg.get("run_id") != self.run_id:
                self._faults.append("A background message had a missing or incorrect run_id.")
            elif msg.get("type") in ("done", "error"):
                self._finals.append(msg)
            elif self._finals:
                self._faults.append("The background task sent output after its final message.")
            else:
                self._out.extend(line + b"\n")

    def _state(self, state):
        if state == QProcess.Running:
            self._ran = True
        elif state == QProcess.NotRunning and self._ran:
            self._finish()

    def _deliver(self, msg):
        self._out.extend(json.dumps(msg).encode() + b"\n")
        self.proc.readyReadStandardOutput.emit()

    def _finish(self):
        # Both signals precede finished. Only the first may release the result.
        if self._closed or self.proc.state() != QProcess.NotRunning:
            return
        self._closed = True
        self._feed(QProcess.readAllStandardOutput(self.proc).data())
        if self._partial:
            self._faults.append("The background task left an incomplete last line.")
        crashed = self.proc.exitStatus() != QProcess.NormalExit
        done, text = judge(self._finals, self._faults, self.proc.exitCode(), crashed)
        self.failed = self.stopped or done is None
        if not self.stopped:
            self._deliver(done if done is not None else failure_line(self.verb, text))

    def kill(self):
        self.stopped = True
        QProcess.kill(self.proc)

    def terminate(self):
        self.stopped = True
        QProcess.terminate(self.proc)

    def _error(self, err):
        if self._closed or err != QProcess.FailedToStart:
            return
        if self.proc.receivers(SIGNAL("errorOccurred(QProcess::ProcessError)")) > 1:
            self._closed = self.failed = True  # The caller already handled this.
        else:
            self.fail_start("The background task could not start.")

    def fail_start(self, text):
        if self._closed:
            return
        self._closed = self.failed = True

        def notify():
            self._deliver(failure_line(self.verb, text))
            self.proc.finished.emit(1, QProcess.NormalExit)

        QTimer.singleShot(0, self, notify)


def attach(proc, verb):
    return WorkerReader(proc, verb)


def remove_mods(manager, ids):
    """Remove these mods. Returns how many are gone, and one line for each that isn't."""
    names = {mod["id"]: mod["name"] for mod in manager.list_mods()}
    gone, stayed = 0, []
    for mid in ids:
        if mid not in names:
            continue
        try:
            manager.remove_mod(mid)
            gone += 1
        except Exception as exc:  # noqa: BLE001 - the player is told
            _log.warning("Could not remove mod %d", mid, exc_info=True)
            stayed.append(f"{names[mid]}: {exc or type(exc).__name__}")
    return gone, stayed


def is_locked(db) -> bool:
    """Whether another process writes to the library right now. The worker of a big folder
    does until its last file is through. A write here would wait 5 seconds and then fail."""
    connection = getattr(db, "connection", None)
    if not isinstance(connection, sqlite3.Connection):
        return False
    timeout, = connection.execute("PRAGMA busy_timeout").fetchone()
    connection.execute("PRAGMA busy_timeout=0")
    try:
        if connection.in_transaction:
            connection.commit()
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
    except sqlite3.OperationalError as exc:
        return "locked" in str(exc)
    finally:
        connection.execute(f"PRAGMA busy_timeout={timeout}")
    return False


def delete_unused(folders, paths) -> set:
    """Delete each temp folder that none of ``paths`` lies in. Returns those that stay,
    also one that another program holds: it is tried again with the next import."""
    used = {folder for path in map(Path, paths) for folder in (path, *path.parents)}
    stay = set()
    for folder in folders:
        if folder not in used:
            shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            stay.add(folder)
    return stay


_SCHEMES = ("http", "https", "file", "mailto")
_claimed = set()
_notes = deque(maxlen=1)


def claim(sequence):
    if sequence is not None:
        _claimed.add(sequence)


def note(address, public, *, copy_on_tick):
    # open_external can be called off the UI thread. Only tick touches Qt.
    _notes.append((address, public, copy_on_tick))


class Reports(QObject):
    """Collect in-process refusals, including those before the first window."""

    def __init__(self, app):
        super().__init__(app)
        self.cursor = self.lost = 0
        self.items = {}
        self._busy = self._dirty = self._followup = False
        self._next_show = 0.
        self._bar = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(400)

    def handle_links(self):
        for scheme in _SCHEMES:
            QDesktopServices.setUrlHandler(scheme, self, "open_link")
        self.parent().aboutToQuit.connect(self.release_links)

    def release_links(self):
        for scheme in _SCHEMES:
            QDesktopServices.unsetUrlHandler(scheme)

    @Slot(QUrl)
    def open_link(self, url):
        fork_policy.open_external(url)

    def _absorb(self, records):
        fresh = False
        for record in records:
            gap = record.sequence - self.cursor - 1
            if gap > 0:
                self.lost += gap
                fresh = True
            self.cursor = record.sequence
            _log.warning("%s %s", record.message, " ".join(record.paths))
            if record.sequence in _claimed:
                _claimed.remove(record.sequence)
                continue
            key = record.message, record.paths
            self.items[key] = self.items.pop(key, 0) + 1
            fresh = True
        return fresh

    def _summary(self):
        total = self.lost + sum(self.items.values())
        more = total
        lines = []
        for (message, paths), count in islice(reversed(self.items.items()), 6):
            lines.append(message + (f" (x{count})" if count > 1 else ""))
            lines.extend(paths)
            more -= count
        if more:
            lines.append(f"and {more} more in cdumm.log")
        if total == 1:
            lines.append("This change was not made.")
            return "CDUMM Companion stopped 1 change", "\n".join(lines)
        lines.append("These changes were not made.")
        return f"CDUMM Companion stopped {total} changes", "\n".join(lines)

    def tick(self):
        if self._busy:
            return
        parent = next((w for w in QApplication.topLevelWidgets()
                       if w.isVisible() and hasattr(w, "navigationInterface")), None)
        if parent is None:
            return
        if self._absorb(fork_policy.blocked_actions(self.cursor)):
            self._dirty = True
            self._followup = False
        due = self._dirty and monotonic() >= self._next_show
        if not due and not _notes:
            return
        self._busy = True
        try:
            if due:
                self._dirty = False
                self._next_show = monotonic() + 2
                self.show(parent, *self._summary(), -1)
            if _notes:
                address, public, copy_on_tick = _notes.pop()
                body = f"Address: {public}"
                try:
                    clipboard = QApplication.clipboard()
                    if copy_on_tick:
                        clipboard.setText(address)
                    copied = clipboard.text() == address
                except (AttributeError, RuntimeError):
                    copied = False
                if copied:
                    body += "\nIt is on your clipboard."
                self.show(parent, "CDUMM Companion does not open links or folders.", body, 8000)
        except Exception:
            _log.exception("Could not display the companion notice")
        finally:
            # A refusal caused by showing the bar gets just one retry.
            if self._absorb(fork_policy.blocked_actions(self.cursor)) and not self._followup:
                self._dirty = self._followup = True
            self._busy = False

    def show(self, parent, title, body, duration):
        from qfluentwidgets import InfoBar, InfoBarPosition
        from shiboken6 import isValid

        if duration == -1 and self._bar is not None and isValid(self._bar):
            self._bar.close()
        # InfoBar normally sets AutoText in its constructor, before we can
        # select plain text. Do not give it a path or URL until then.
        bar = InfoBar.warning(title=title, content=" ", duration=duration,
                              position=InfoBarPosition.TOP, parent=parent)
        bar.contentLabel.setTextFormat(Qt.PlainText)
        bar.content = body
        bar._adjustText()
        if duration == -1:
            self._bar = bar
