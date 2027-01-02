"""One click on an update: the new version is downloaded next to the running
program, takes its place under the same name and is started. Whatever goes
wrong, the old one is still there and a file GitHub doesn't list is never
used."""
from __future__ import annotations

import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QObject, QProcess, QThread
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from cdumm.engine import self_update as S
from cdumm.engine import update_checker as U
from cdumm.gui import fluent_window as F

OLD, NEW = b"MZ the old one", b"MZ the new program" * 9000
ASSET, URL = "CDUMM3.exe", "https://github.com/x/CDUMM3.exe"


@pytest.fixture
def built(tmp_path, monkeypatch):
    """The program that runs, under a name the user gave it."""
    (tmp_path / "data").mkdir()
    at = tmp_path / "app" / "my mod manager.exe"
    at.parent.mkdir()
    at.write_bytes(OLD)
    monkeypatch.setattr(S, "program", lambda: at)
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(S, "_begun", threading.Event())
    monkeypatch.setattr(S, "IS_MACOS", False)
    monkeypatch.setattr(S, "_PATIENCE", 20)
    return at


@pytest.fixture
def github(monkeypatch):
    says = {"file": NEW, "release": {"assets": [{"name": "other"}, {
        "name": ASSET, "size": len(NEW),
        "digest": "sha256:" + hashlib.sha256(NEW).hexdigest()}]}}

    def reply(url):
        if url == URL:
            return io.BytesIO(says["file"])
        assert url.endswith("/releases/tags/v9.0.0")
        return io.BytesIO(json.dumps(says["release"]).encode())
    monkeypatch.setattr(S, "_open", reply)
    return says


@pytest.fixture
def started(monkeypatch):
    """Stands in for the new program, which says that it runs."""
    done = []
    monkeypatch.setattr(S, "start", lambda *w: (done.append(w), S.say_up()))
    return done


def fetch(stop=lambda: False):
    seen = []
    S.get("v9.0.0", ASSET, URL, lambda n, of: seen.append((n, of)), stop)
    return seen


def names(at: Path) -> list[str]:
    return sorted(p.name for p in at.parent.iterdir())


# ── getting it and putting it in place ─────────────────────────────────


def test_the_new_one_takes_the_old_ones_name(built, github, started):
    seen = fetch()
    assert seen[-1] == (len(NEW), len(NEW)) and seen == sorted(seen)
    assert built.read_bytes() == OLD         # not touched while CDUMM runs
    S.put_in_place()
    assert built.read_bytes() == NEW and started == [(S.UPDATED,)]
    assert not S._up().exists()
    S._begun.clear()                         # the new program starts
    S.tidy(0)
    assert names(built) == [built.name]


def test_what_is_being_downloaded_is_not_tidied_away(built, github):
    fetch()
    S.tidy(0)
    assert names(built) == [built.name, built.name + S._NEW]


@pytest.mark.parametrize("what", ["other", "short", "long", "no sum",
                                  "not there", "no room", "no connection"])
def test_a_file_that_cant_be_used(built, github, monkeypatch, what):
    a = github["release"]["assets"][1]
    if what in ("other", "short", "long"):
        github["file"] = {"other": NEW[:-1] + b"?", "short": NEW[:-1],
                          "long": NEW + b"?"}[what]
    elif what == "no sum":
        a["digest"] = None
    elif what == "not there":
        a["name"] = "CDUMM-9.0.0-macos-arm64.dmg"
    elif what == "no room":
        monkeypatch.setattr(S.shutil, "disk_usage",
                            lambda _p: types.SimpleNamespace(free=1000))
    else:
        monkeypatch.setattr(S, "_open", lambda _u: (_ for _ in ()).throw(
            OSError("no connection")))
    with pytest.raises((S.UpdateError, OSError)):
        fetch()
    assert names(built) == [built.name] and built.read_bytes() == OLD


def test_closing_cdumm_ends_the_download(built, github):
    with pytest.raises(S.Stopped):
        fetch(lambda: True)
    assert names(built) == [built.name]


def test_a_program_it_needs_is_ended_with_cdumm():
    words = (sys.executable, "-I", "-c", "import time; time.sleep(60)")
    start = time.monotonic()
    with pytest.raises(S.Stopped):
        S._run(words, lambda: time.monotonic() > start + .5)
    assert time.monotonic() < start + 20
    with pytest.raises(S.UpdateError):
        S._run((sys.executable, "-I", "-c", "raise SystemExit(2)"),
               lambda: False)
    S._run((sys.executable, "-I", "-c", ""), lambda: False)


def test_from_source_nothing_is_replaced():
    assert S.program() is None and not S.possible()
    S.tidy()


@pytest.mark.parametrize("at", [
    "/private/var/folders/x/AppTranslocation/1/d/CDUMM.app",
    "/Volumes/CDUMM/CDUMM.app"])
def test_an_app_that_was_never_moved_is_not_replaced(monkeypatch, at):
    monkeypatch.setattr(S, "program", lambda: _Shown(at))
    assert not S.possible()


class _Shown:
    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


# ── when the new one doesn't work ──────────────────────────────────────


@pytest.mark.parametrize("how", ["start", "rename"])
def test_the_old_one_comes_back(built, monkeypatch, how):
    built.with_name(built.name + S._NEW).write_bytes(NEW)
    if how == "start":
        monkeypatch.setattr(S, "start", lambda *_a: (_ for _ in ()).throw(
            OSError("blocked")))
    else:
        real = S._rename

        def rename(a, b):
            if b == built and a.name.endswith(S._NEXT):
                raise PermissionError
            real(a, b)
        monkeypatch.setattr(S, "_rename", rename)
    with pytest.raises(S.UpdateError) as e:
        S.put_in_place()
    assert not isinstance(e.value, S.NotBack)
    assert built.read_bytes() == OLD
    assert S._OLD not in "".join(names(built))


@pytest.mark.parametrize("code", ["raise SystemExit(0)",
                                  "import time; time.sleep(60)"])
def test_one_that_never_starts(built, monkeypatch, code):
    """It ends at once, or hangs behind an error box of its own."""
    built.with_name(built.name + S._NEW).write_bytes(NEW)
    monkeypatch.setattr(S, "_PATIENCE", 1.5)
    going = []

    def start(*_a):
        going.append(subprocess.Popen([sys.executable, "-I", "-c", code]))
        return going[0]
    monkeypatch.setattr(S, "start", start)
    with pytest.raises(S.UpdateError):
        S.put_in_place()
    going[0].wait(10)
    assert built.read_bytes() == OLD


def test_where_the_old_one_is_when_it_cant_come_back(built, monkeypatch):
    built.with_name(built.name + S._NEW).write_bytes(NEW)
    real = S._rename

    def rename(a, b):
        if b == built or b.name.endswith(S._BAD):
            raise PermissionError
        real(a, b)
    monkeypatch.setattr(S, "_rename", rename)
    with pytest.raises(S.NotBack) as e:
        S.put_in_place()
    assert e.value.old.read_bytes() == OLD and e.value.name == built.name


def test_without_a_new_one_nothing_is_touched(built):
    with pytest.raises(S.UpdateError):
        S.put_in_place()
    assert names(built) == [built.name] and built.read_bytes() == OLD


def test_the_new_one_doesnt_use_what_this_one_unpacked(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "program", lambda: Path(sys.executable))
    monkeypatch.setattr(S, "IS_MACOS", False)
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setenv("_MEIPASS2", "x")
    code = ("import os, sys; sys.exit(3 if not any(k.startswith(('_PYI', "
            "'_MEI')) for k in os.environ) else 4)")
    assert S.start("-I", "-c", code).wait(30) == 3


# ── the download worker ────────────────────────────────────────────────


def worker(dest, in_place=("v9.0.0", ASSET)):
    w, said = U.UpdateDownloadWorker(URL, str(dest), in_place), []
    w.done.connect(lambda p: said.append(("done", p)))
    w.failed.connect(lambda r: said.append(("failed", r)))
    w.finished.connect(lambda: said.append("finished"))
    return w, said


def test_the_worker_has_it_next_to_the_program(built, github, tmp_path):
    w, said = worker(tmp_path / ASSET)
    w.run()
    assert said == [("done", ""), "finished"]
    assert not (tmp_path / ASSET).exists()
    assert built.with_name(built.name + S._NEW).read_bytes() == NEW


def test_without_access_it_goes_to_downloads(built, github, tmp_path,
                                             monkeypatch):
    monkeypatch.setattr(S, "program", lambda: tmp_path / "gone" / "a.exe")

    class Reply(io.BytesIO):
        headers = types.MappingProxyType({})
    monkeypatch.setattr(U.urllib.request, "urlopen",
                        lambda *_a, **_k: Reply(NEW))
    w, said = worker(tmp_path / ASSET)
    w.run()
    assert said == [("done", str(tmp_path / ASSET)), "finished"]
    assert (tmp_path / ASSET).read_bytes() == NEW


def test_a_damaged_download_is_saved_nowhere(built, github, tmp_path):
    github["file"] = NEW[:-1] + b"?"
    w, said = worker(tmp_path / ASSET)
    w.run()
    assert [s[0] for s in said] == ["failed", "f"]
    assert names(built) == [built.name] and not (tmp_path / ASSET).exists()


def test_a_stopped_worker_downloads_nothing_else(built, github, tmp_path):
    w, said = worker(tmp_path / ASSET)
    w.stop()
    w.run()
    assert said == ["finished"] and names(built) == [built.name]
    assert not (tmp_path / ASSET).exists()


# ── the window ─────────────────────────────────────────────────────────


class Window(QWidget):
    """What the update needs of the main window."""
    _update_all_busy = F.CdummWindow._update_all_busy
    _busy_for_update = F.CdummWindow._busy_for_update
    _on_update_ready = F.CdummWindow._on_update_ready
    _install_when_idle = F.CdummWindow._install_when_idle
    _way_to_update = F.CdummWindow._way_to_update


@pytest.fixture
def window(monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(F.QApplication, "quit", lambda: None)
    w = Window()
    w.resize(900, 600)
    w.show()
    yield w
    w.close()
    w.deleteLater()


def test_it_closes_to_install_when_nothing_runs(window):
    window._on_update_ready()
    assert window.isVisible() and not hasattr(window, "install_update")
    window._install_when_idle()              # maybe between two steps
    assert window.isVisible() and not hasattr(window, "install_update")
    window._install_when_idle()
    assert window.install_update and not window.isVisible()
    assert not window._update_ready_timer.isActive()


@pytest.mark.parametrize("job", [
    "apply", "queue", "update all", "nexus", "second nexus", "nexus came",
    "recovery", "culprit", "tool",
    "thread", "question", "hidden"])
def test_it_waits_for_what_runs(window, job, monkeypatch):
    """Closing would end it in the middle."""
    window._on_update_ready()
    end = lambda: None
    if job == "apply":
        window._active_worker = QObject()
        end = lambda: setattr(window, "_active_worker", None)
    elif job == "queue":
        window._import_queue = [Path("a.zip")]
        end = window._import_queue.clear
    elif job == "update all":
        window._update_all_active = True
        end = lambda: setattr(window, "_update_all_active", False)
    elif job == "nexus":
        window._nxm_download_banner = QObject()
        end = lambda: setattr(window, "_nxm_download_banner", None)
    elif job == "second nexus":              # the first took the banner along
        go_on = threading.Event()
        t = threading.Thread(target=go_on.wait, args=(60,), name="cdumm-nxm")
        t.start()
        end = lambda: (go_on.set(), t.join(20))
    elif job == "nexus came":
        window._nxm_completion_queue = q = queue.Queue()
        q.put(1)
        end = q.get
    elif job == "recovery":                  # it is kept when it has ended
        window._recovery_flow = flow = types.SimpleNamespace(running=True)
        end = lambda: setattr(flow, "running", False)
    elif job == "culprit":
        page = types.SimpleNamespace(_bisect_worker=object())
        monkeypatch.setattr(F, "_built_page", lambda _w, name: page if
                            name == "find_culprit_page" else None)
        end = lambda: setattr(page, "_bisect_worker", None)
    elif job == "tool":
        p = QProcess(QWidget(window))
        p.start(sys.executable, ["-I", "-c", "import time; time.sleep(60)"])
        assert p.waitForStarted(20000)
        end = lambda: (p.kill(), p.waitForFinished(20000))
    elif job == "thread":
        t = QThread(window)
        t.start()
        end = lambda: (t.quit(), t.wait(20000))
    elif job == "question":
        box = QDialog(window)
        box.setModal(True)
        box.show()
        end = box.close
    else:
        window.hide()
        end = window.show
    for _ in range(3):
        window._install_when_idle()
    assert not hasattr(window, "install_update")
    assert window._update_ready_timer.isActive()
    end()
    window._install_when_idle()
    window._install_when_idle()
    assert window.install_update


def test_the_listener_for_the_theme_is_no_job(window):
    window._theme_listener = t = QThread(window)
    t.start()
    assert not window._busy_for_update()
    t.quit()
    t.wait(20000)


def test_the_mod_makers_pictures_are_no_job(window):
    """Their thread runs from the first look at Game Data until the end."""
    from cdumm.gui.pages.mod_maker_widgets import Pictures
    class Runs(Pictures):
        def __init__(self, parent):
            QThread.__init__(self, parent)

        def run(self):
            self.exec()
    t = Runs(window)
    t.start()
    assert t.isRunning() and not window._busy_for_update()
    t.quit()
    t.wait(20000)


def test_the_old_version_stays_until_the_new_one_has_its_window():
    import inspect

    from cdumm import main as M
    code = inspect.getsource(M.main)
    assert code.index("say_up()\n    # Fix") < code.index("window.show()") \
        < code.index("self_update.tidy")


def test_the_button_says_what_it_does(window, monkeypatch):
    clicked = []
    window._start_direct_update_download = lambda *a: clicked.append(a)
    monkeypatch.setattr(U, "asset_for_current_platform", lambda _t: ASSET)
    info = {"tag": "v9.0.0", "url": "page"}
    texts = {}
    for can in (True, False):
        monkeypatch.setattr(S, "possible", lambda can=can: can)
        texts[can], go = window._way_to_update(info)
        go()
    assert texts == {True: F.tr("update.now"), False: F.tr("main.download")}
    assert clicked == [("v9.0.0", ASSET, "page")] * 2
    monkeypatch.setattr(U, "asset_for_current_platform", lambda _t: None)
    assert window._way_to_update(info) is None      # Linux: the page


@pytest.mark.parametrize("ends", ["ready", "damaged"])
def test_from_the_click_to_the_restart(window, built, github, monkeypatch,
                                       ends):
    """The whole way, with the real worker on its own thread."""
    from PySide6.QtGui import QDesktopServices
    pages = []
    monkeypatch.setattr(QDesktopServices, "openUrl", pages.append)
    monkeypatch.setattr(U, "_release_asset_url", lambda *_a: URL)
    monkeypatch.setattr(Path, "home", lambda: built.parents[1])
    monkeypatch.setattr(F.QTimer, "setInterval", lambda *_a: None)
    if ends == "damaged":
        github["file"] = NEW[:-1]
    start = F.CdummWindow._start_direct_update_download
    for _ in range(3):                       # an impatient one
        start(window, "v9.0.0", ASSET, "https://example.invalid/")
    until = time.monotonic() + 20
    while not (pages or hasattr(window, "install_update")):
        assert time.monotonic() < until
        QApplication.processEvents()
        time.sleep(.005)
    there = built.with_name(built.name + S._NEW).exists()
    assert there == (ends == "ready") == (not pages)
    assert window.isVisible() == (ends == "damaged")
    assert built.read_bytes() == OLD
    assert not list((built.parents[1] / "Downloads").iterdir())


# ── after the window is closed ─────────────────────────────────────────


@pytest.mark.parametrize("error, text, again", [
    (None, None, []),
    (S.UpdateError("x"), "update.not_installed", [()]),
    (S.NotBack(Path("C:/a/b.exe.old"), "b.exe"), "b.exe.old", [])])
def test_what_main_does(monkeypatch, error, text, again):
    from PySide6.QtWidgets import QMessageBox

    from cdumm import main as M
    did, opened = [], []

    def put():
        did.append("put")
        if error:
            raise error
    monkeypatch.setattr(M, "IS_MACOS", False)
    monkeypatch.setattr(M, "release_gui_lock", lambda: did.append("lock"))
    monkeypatch.setattr(S, "put_in_place", put)
    monkeypatch.setattr(S, "start", lambda *w: opened.append(w))
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda _p, _t, said: did.append(said))
    M._install_update()
    assert did[:2] == ["lock", "put"]        # or the new one ends at once
    if text is None:
        assert len(did) == 2
    else:
        assert (F.tr(text) if text.startswith("update.") else text) in did[2]
    assert opened == again


def test_every_language_has_the_texts():
    files = list((Path(F.__file__).parents[1] / "translations").glob("*.json"))
    assert len(files) == 16
    en = json.loads(next(f for f in files if f.stem == "en").read_text("utf-8"))
    keys = [k for k in en if k.startswith("update.")]
    for f in files:
        texts = json.loads(f.read_text("utf-8"))
        for k in keys:
            assert texts[k], (f.stem, k)
            for field in ("{asset}", "{file}", "{name}"):
                assert (field in texts[k]) == (field in en[k]), (f.stem, k)
