"""Game Data index rebuilds are safe: the old index survives a failed or
cancelled build, readers never see a half-built one, the page locks what
reads the index while it builds, and closing CDUMM mid-build exits cleanly.

The engine and page tests run without a game: the PAMT parser is replaced
by one that reads a tiny text listing, so a test can make an archive fail
or hold the build in the middle. The page tests run on Windows and on a
simulated Mac. The last tests read a real game copy and skip without
CDUMM_GAME_DIR.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdumm.engine import game_index as gi

# ── a fake install and PAMT parser ───────────────────────────────────

# A listing line "BLOCK" holds the parse until the test sets this gate;
# "FAIL" raises the way a corrupt PAMT does.
_GATE = threading.Event()


def _fake_parse(pamt, paz_dir=None):
    out = []
    for line in Path(pamt).read_text(encoding="utf-8").splitlines():
        if line == "FAIL":
            raise ValueError("corrupt PAMT")
        if line == "BLOCK":
            assert _GATE.wait(60), "test never released the build"
            continue
        path, off, size = line.split("|")
        out.append(SimpleNamespace(
            path=path, paz_file=str(Path(paz_dir) / "0.paz"),
            offset=int(off), comp_size=int(size), orig_size=int(size),
            compressed=False, encrypted=False))
    return out


@pytest.fixture
def fake_parser(monkeypatch):
    from cdumm.archive import paz_parse
    _GATE.clear()
    monkeypatch.setattr(paz_parse, "parse_pamt", _fake_parse)
    yield
    _GATE.set()                       # never leave a build thread parked


def _write_archive(game: Path, arc: str, files: dict, extra=()) -> None:
    d = game / arc
    d.mkdir(parents=True, exist_ok=True)
    blob, lines = b"", []
    for path, data in files.items():
        lines.append(f"{path}|{len(blob)}|{len(data)}")
        blob += data
    (d / "0.paz").write_bytes(blob)
    (d / "0.pamt").write_text("\n".join([*lines, *extra]), encoding="utf-8")


def _game(root: Path) -> Path:
    """A two-archive install at root/game, plus root/app, the app-data
    folder CDUMM always has."""
    game = root / "game"
    _write_archive(game, "0001", {"ui/a.txt": b"alpha", "ui/b.txt": b"beta"})
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>"})
    (root / "app").mkdir(exist_ok=True)
    return game


def _reader(path) -> sqlite3.Connection:
    assert os.path.isfile(path), f"no index at {path}"
    return sqlite3.connect(str(path))


def _count(path) -> int:
    con = _reader(path)
    try:
        return con.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    finally:
        con.close()


# ── the engine ───────────────────────────────────────────────────────

def test_failed_rebuild_keeps_the_old_index(tmp_path, fake_parser):
    game = _game(tmp_path)
    out = tmp_path / "app" / "game_index.sqlite"
    gi.build_index(str(game), str(out))
    assert _count(out) == 3
    _write_archive(game, "0000", {"z.txt": b"z"}, extra=["FAIL"])
    with pytest.raises(ValueError, match="corrupt PAMT"):
        gi.build_index(str(game), str(out))
    assert _count(out) == 3                       # the good index is intact
    assert not os.path.exists(str(out) + ".building")


def test_cancel_stops_before_the_next_archive(tmp_path, fake_parser):
    game = _game(tmp_path)
    out = tmp_path / "game_index.sqlite"
    gi.build_index(str(game), str(out))
    _write_archive(game, "0003", {"z.txt": b"z"})
    stop = threading.Event()
    seen = []

    def progress(arc, _n):
        seen.append(arc)
        stop.set()                    # the user clicks Cancel after 0001
    with pytest.raises(gi.BuildCancelled):
        gi.build_index(str(game), str(out), progress=progress, cancel=stop)
    assert seen == ["0001"]
    assert _count(out) == 3
    assert not os.path.exists(str(out) + ".building")


def test_readers_never_see_a_half_built_index(tmp_path, fake_parser):
    game = _game(tmp_path)
    out = tmp_path / "game_index.sqlite"
    gi.build_index(str(game), str(out))
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>",
                                  "gamedata/y.xml": b"<y/>"},
                   extra=["BLOCK"])
    held = _reader(out)                           # a preview reading it
    errors, done = [], threading.Event()
    first = threading.Event()

    def build():
        try:
            gi.build_index(str(game), str(out),
                           progress=lambda a, n: first.set())
        except Exception as ex:  # noqa: BLE001
            errors.append(ex)
        done.set()
    t = threading.Thread(target=build, daemon=True)
    t.start()
    try:
        assert first.wait(30)          # 0001 is in, 0002 is parked
        # A new reader mid-build gets the old, complete index.
        assert _count(out) == 3
        assert held.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 3
        _GATE.set()
        time.sleep(0.5)                # the build reaches the replace
    finally:
        held.close()                   # the preview ends
    assert done.wait(30)
    assert errors == []                # no WinError 32 on Windows
    assert _count(out) == 4


def test_readonly_open_never_creates_a_file(tmp_path):
    missing = tmp_path / "nowhere.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        gi.connect_readonly(str(missing))
    assert not missing.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_readonly_uri_keeps_network_paths_openable():
    # Path.as_uri() gave file://server/share/..., which SQLite rejects
    # ("invalid uri authority"); the authority must stay empty.
    assert (gi._readonly_uri(r"\\server\share\i d#x.sqlite")
            == "file:////server/share/i%20d%23x.sqlite?mode=ro")
    assert (gi._readonly_uri(r"D:\Mods\game_index.sqlite")
            == "file:///D:/Mods/game_index.sqlite?mode=ro")


@pytest.mark.skipif(os.name != "nt", reason="Windows admin share")
def test_readonly_open_reads_an_index_on_a_network_path(tmp_path):
    db = tmp_path / "i d#x.sqlite"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE assets(x)")
    con.execute("INSERT INTO assets VALUES (1)")
    con.commit()
    con.close()
    drive, rest = os.path.splitdrive(str(db))
    unc = "\\\\127.0.0.1\\" + drive[0] + "$" + rest
    if not os.path.exists(unc):
        pytest.skip("no admin share on this machine")
    con = gi.connect_readonly(unc)
    try:
        assert con.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1
    finally:
        con.close()
    missing = unc + ".missing"
    with pytest.raises(sqlite3.OperationalError):
        gi.connect_readonly(missing)
    assert not os.path.exists(missing)


def test_build_makes_the_folder_and_names_a_bad_one(tmp_path, fake_parser):
    game = _game(tmp_path)
    deep = tmp_path / "new" / "deeper" / "game_index.sqlite"
    gi.build_index(str(game), str(deep))
    assert _count(deep) == 3
    blocker = tmp_path / "a_file"
    blocker.write_text("not a folder")
    bad = blocker / "sub" / "game_index.sqlite"
    with pytest.raises(OSError) as info:
        gi.build_index(str(game), str(bad))
    assert str(blocker / "sub") in str(info.value)


# ── the page ─────────────────────────────────────────────────────────

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")


@pytest.fixture(scope="module")
def _qapp():
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


@pytest.fixture(params=["windows", "mac"])
def gdp(request, monkeypatch):
    import cdumm.gui.pages.game_data_page as page_mod
    import cdumm.platform as plat
    mac = request.param == "mac"
    for mod in (plat, page_mod):
        monkeypatch.setattr(mod, "IS_MACOS", mac, raising=False)
        monkeypatch.setattr(mod, "IS_WINDOWS", not mac, raising=False)
    return page_mod


def _pump(app, cond, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _page(gdp, game: Path, db=None):
    page = gdp.GameDataPage()
    page.show_view(maker=False)
    page.set_managers(db=db, game_dir=game,
                      app_data_dir=str(game.parent / "app"))
    return page


def _build(app, page, timeout=60.0):
    page._on_run_clicked()
    assert _pump(app, lambda: page._thread is None, timeout), "build hung"
    for _ in range(10):
        app.processEvents()


def _cards(page):
    out = []
    for i in range(page._results_layout.count()):
        w = page._results_layout.itemAt(i).widget()
        if w is not None:
            out.append(w._title_label.text())
    return out


def _db(d: Path):
    from cdumm.storage.database import Database
    d.mkdir(parents=True, exist_ok=True)
    db = Database(d / "cdumm.db")
    db.initialize()
    return db


# Everything that reads or moves the index waits for the build.
_LOCKED = ("_change_btn", "_search", "_type_combo", "_limit_combo", "_table",
           "_pv_pane")


def test_page_locks_index_readers_while_building(_qapp, gdp, tmp_path,
                                                 fake_parser, monkeypatch):
    game = _game(tmp_path)
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>"},
                   extra=["BLOCK"])
    page = _page(gdp, game)
    page._on_run_clicked()
    try:
        assert _pump(_qapp, lambda: page._progress_detail.text()
                     .startswith("Indexed 0001"))
        for name in _LOCKED:
            assert not getattr(page, name).isEnabled(), name
        assert page._cancel_btn.isVisibleTo(page)
        assert page._cancel_btn.isEnabled()
        # Even a direct call (a shortcut, say) can't move the index now.
        built = page._index_path
        monkeypatch.setattr(
            gdp.QFileDialog, "getSaveFileName",
            staticmethod(lambda *a, **k: (str(tmp_path / "moved.sqlite"), "")))
        page._choose_location()
        assert page._index_path == built
    finally:
        _GATE.set()
    assert _pump(_qapp, lambda: page._thread is None)
    for name in _LOCKED:
        assert getattr(page, name).isEnabled(), name
    assert not page._cancel_btn.isVisibleTo(page)
    assert page._status_label.text() == "Index built."


def test_cancel_button_keeps_the_old_index(_qapp, gdp, tmp_path, fake_parser):
    game = _game(tmp_path)
    page = _page(gdp, game)
    _build(_qapp, page)
    assert _count(page._index_path) == 3
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>"},
                   extra=["BLOCK"])
    _write_archive(game, "0003", {"z.txt": b"z"})
    page._on_run_clicked()
    assert _pump(_qapp, lambda: page._progress_detail.text()
                 .startswith("Indexed 0001"))
    page._cancel_btn.click()
    _GATE.set()
    assert _pump(_qapp, lambda: page._thread is None)
    assert page._status_label.text() == "Index build cancelled."
    assert _cards(page) == ["Cancelled"]
    assert _count(page._index_path) == 3
    assert not os.path.exists(page._index_path + ".building")


def test_rebuild_right_after_done_keeps_its_cancel(_qapp, gdp, tmp_path,
                                                  fake_parser):
    game = _game(tmp_path)
    page = _page(gdp, game)
    page._on_run_clicked()
    # Build is clickable again as soon as the page says so, before the old
    # thread's finished signal has arrived.
    assert _pump(_qapp, lambda: page._status_label.text() == "Index built.")
    old = page._thread
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>"},
                   extra=["BLOCK"])
    _write_archive(game, "0003", {"z.txt": b"z"})
    page._on_run_clicked()
    new = page._thread
    try:
        assert new is not None and new is not old
        for _ in range(50):           # let the old finished arrive
            _qapp.processEvents()
            time.sleep(0.01)
        assert page._thread is new
        assert page._build_cancel is not None
        page._cancel_btn.click()
        _GATE.set()
        assert _pump(_qapp, lambda: page._thread is None)
        assert page._status_label.text() == "Index build cancelled."
    finally:
        _GATE.set()
        _pump(_qapp, lambda: page._thread is None)


def test_failed_rebuild_in_the_page_keeps_the_index(_qapp, gdp, tmp_path,
                                                    fake_parser):
    game = _game(tmp_path)
    page = _page(gdp, game)
    _build(_qapp, page)
    tiles = page._stat_assets._value.text()
    _write_archive(game, "0000", {"z.txt": b"z"}, extra=["FAIL"])
    _build(_qapp, page)
    assert page._status_label.text() == "Index failed."
    assert _count(page._index_path) == 3
    assert page._stat_assets._value.text() == tiles == "3"
    page._search.setText("txt")
    _qapp.processEvents()
    assert page._hits.text().startswith("2 match")


def test_done_reads_the_file_it_built(_qapp, gdp, tmp_path, fake_parser):
    """Even if the save location changes while a build runs, the page reads
    the file the build wrote and never creates an empty one elsewhere."""
    game = _game(tmp_path)
    _write_archive(game, "0002", {"gamedata/x.xml": b"<x/>"},
                   extra=["BLOCK"])
    page = _page(gdp, game)
    built = page._index_path
    page._on_run_clicked()
    assert _pump(_qapp, lambda: page._progress_detail.text()
                 .startswith("Indexed 0001"))
    elsewhere = tmp_path / "moved" / "my_index.sqlite"
    elsewhere.parent.mkdir()
    page._index_path = str(elsewhere)      # e.g. a re-wire mid-build
    _GATE.set()
    assert _pump(_qapp, lambda: page._thread is None)
    assert _count(built) == 3
    assert page._type_combo.count() > 1     # filled from the built index
    assert not elsewhere.exists()


def test_rebuild_while_a_preview_reads_the_index(_qapp, gdp, tmp_path,
                                                 fake_parser, monkeypatch):
    game = _game(tmp_path)
    page = _page(gdp, game)
    _build(_qapp, page)
    orig = gdp._PreviewWorker._work

    def slow_work(self, con, res):          # a big table holds the index
        time.sleep(1.5)
        orig(self, con, res)
    monkeypatch.setattr(gdp._PreviewWorker, "_work", slow_work)
    page._search.setText("a.txt")
    _qapp.processEvents()
    page._table.selectRow(0)
    _qapp.processEvents()
    assert page._pv_jobs, "preview did not start"
    _write_archive(game, "0003", {"z.txt": b"z"})
    _build(_qapp, page)
    assert page._status_label.text() == "Index built.", _cards(page)
    assert _count(page._index_path) == 4
    assert _pump(_qapp, lambda: not page._pv_jobs)


def test_missing_saved_folder_falls_back_to_default(_qapp, gdp, tmp_path,
                                                    fake_parser):
    from cdumm.storage.config import Config
    db = _db(tmp_path / "db")
    gone = tmp_path / "usb" / "game_index.sqlite"
    Config(db).set("game_index_path", str(gone))
    game = _game(tmp_path)
    page = _page(gdp, game, db=db)
    default = str(tmp_path / "app" / "game_index.sqlite")
    assert page._index_path == default
    _build(_qapp, page)
    assert page._status_label.text() == "Index built."
    assert _count(default) == 3
    assert not gone.parent.exists()


def test_folder_removed_before_build_falls_back(_qapp, gdp, tmp_path,
                                                fake_parser):
    game = _game(tmp_path)
    page = _page(gdp, game)
    chosen = tmp_path / "picked" / "idx.sqlite"
    chosen.parent.mkdir()
    page._index_path = str(chosen)          # as Change… sets it
    shutil.rmtree(chosen.parent)            # then the folder goes away
    _build(_qapp, page)
    assert page._status_label.text() == "Index built."
    assert _cards(page)[0] == "Save location not found"
    assert page._index_path == str(tmp_path / "app" / "game_index.sqlite")
    assert _count(page._index_path) == 3


# ── closing CDUMM while a build runs ─────────────────────────────────

_CHILD = r'''
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import cdumm.archive.paz_parse as paz_parse

def slow_parse(pamt, paz_dir=None):
    time.sleep(0.2)
    return []
paz_parse.parse_pamt = slow_parse

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
from cdumm.gui.pages.game_data_page import GameDataPage
win = QWidget()                     # the main window
page = GameDataPage(win)
page.set_managers(db=None, game_dir=Path(sys.argv[2]),
                  app_data_dir=sys.argv[3])
page._on_run_clicked()
end = time.monotonic() + 30
while not page._progress_detail.text().startswith("Indexed"):
    app.processEvents()
    time.sleep(0.01)
    assert time.monotonic() < end, "build never started"
if sys.argv[4] == "close-event":
    assert page.stop_build(), "build did not stop"   # what closeEvent does
win.deleteLater()                   # the window and the page are torn down
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
print("CLEAN EXIT", flush=True)
'''


@pytest.mark.parametrize("how", ["close-event", "teardown"])
def test_closing_during_a_build_exits_cleanly(tmp_path, how):
    game = tmp_path / "game"
    for i in range(200):                    # about 40 s of slow archives
        (game / f"{i:04d}").mkdir(parents=True)
        (game / f"{i:04d}" / "0.pamt").write_bytes(b"")
    (tmp_path / "app").mkdir()
    child = tmp_path / "close_child.py"
    child.write_text(_CHILD, encoding="utf-8")
    src = str(Path(__file__).resolve().parents[1] / "src")
    t0 = time.monotonic()
    r = subprocess.run(
        [sys.executable, str(child), src, str(game), str(tmp_path / "app"),
         how],
        capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0, (r.returncode, r.stdout[-600:], r.stderr[-600:])
    assert "CLEAN EXIT" in r.stdout
    assert time.monotonic() - t0 < 30       # stopped, not run to the end
    assert not (tmp_path / "app" / "game_index.sqlite").exists()
    assert not (tmp_path / "app" / "game_index.sqlite.building").exists()


# ── a real game copy ─────────────────────────────────────────────────

def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        if (root / "0008" / "0.pamt").is_file():
            return root
    return None


GAME = _game_root()
needs_game = pytest.mark.skipif(
    GAME is None, reason="set CDUMM_GAME_DIR to a game install (read only)")


def _small_copy(root: Path) -> Path:
    """Copy the two smallest 0.pamt files of the game into ``root`` (the
    index needs only the PAMTs). The game copy is only read."""
    groups = sorted(gi.archive_dirs(str(GAME)),
                    key=lambda g: (GAME / g / "0.pamt").stat().st_size)[:2]
    for g in groups:
        (root / g).mkdir(parents=True)
        shutil.copy2(GAME / g / "0.pamt", root / g / "0.pamt")
    return root


@needs_game
def test_real_rebuild_while_reading_and_after_a_failure(tmp_path):
    game = _small_copy(tmp_path / "game")
    out = tmp_path / "game_index.sqlite"
    stats = gi.build_index(str(game), str(out))
    n = stats["assets_total"]
    assert n > 0 and _count(out) == n
    held = _reader(out)
    errors = []
    t = threading.Thread(
        target=lambda: _run_into(errors, game, out), daemon=True)
    t.start()
    time.sleep(1.0)
    assert held.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == n
    held.close()
    t.join(120)
    assert not t.is_alive() and errors == []
    assert _count(out) == n
    # A half-written PAMT makes the next build fail; the index stays.
    src = next(game.iterdir()) / "0.pamt"
    bad = game / "000"          # sorts, so is parsed, first
    bad.mkdir()
    data = src.read_bytes()
    (bad / "0.pamt").write_bytes(data[: len(data) // 3])
    with pytest.raises(Exception):  # noqa: B017 — any parse error will do
        gi.build_index(str(game), str(out))
    assert _count(out) == n
    assert not os.path.exists(str(out) + ".building")


def _run_into(errors, game, out):
    try:
        gi.build_index(str(game), str(out))
    except Exception as ex:  # noqa: BLE001
        errors.append(ex)
