"""Game Data: every action acts on the asset that is previewed, by row id.

- A new search refilled the result cells under the live selection without a
  selection signal. The highlighted row became another file while the pane
  still showed the old one, and Extract saved the new row's bytes under the
  old file's name (iteminfo's name, skill's bytes). Play and Export WAV had
  the same mismatch.
- One path can be indexed once per archive (each language's .paloc, the
  texture tiers); 132,521 paths do on 2.07.03. The rows carried only the
  path and the index looked it up with LIMIT 1, so every row previewed and
  extracted the first archive's copy.

The page tests build a small index over a fake install (two archives, plain
stored bytes) and run on Windows and on a simulated Mac. The last two tests
read a real game copy and skip without CDUMM_GAME_DIR.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdumm.engine import game_index as gi

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")


# ── helpers ──────────────────────────────────────────────────────────

def _entry(path, paz, off, size):
    return SimpleNamespace(path=path, paz_file=paz, offset=off,
                           comp_size=size, orig_size=size,
                           compressed=False, encrypted=False)


def _fake_install(root: Path, files: dict) -> Path:
    """``files`` is {archive: {path: bytes}}. Writes each archive's 0.paz
    and an index at root/app/game_index.sqlite; returns the game dir."""
    game = root / "game"
    app = root / "app"
    app.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(app / "game_index.sqlite"))
    gi.create_schema(con)
    for arc, members in files.items():
        (game / arc).mkdir(parents=True, exist_ok=True)
        paz = game / arc / "0.paz"
        blob, ents = b"", []
        for path, data in members.items():
            ents.append(_entry(path, str(paz), len(blob), len(data)))
            blob += data
        paz.write_bytes(blob)
        gi.insert_archive(con, arc, ents)
    gi.finalize(con)
    gi.write_stats(con)
    con.close()
    return game


@pytest.fixture(scope="module")
def _qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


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


def _page(gdp, game: Path):
    page = gdp.GameDataPage()
    page.set_managers(db=None, game_dir=game,
                      app_data_dir=str(game.parent / "app"))
    return page


def _search(app, page, text):
    page._search.setText(text)
    app.processEvents()


def _select(app, page, row, timeout=60.0):
    """Click result ``row`` and wait for its preview to land."""
    got = []
    orig = page._on_preview_ready

    def cap(res):
        got.append(res)
        orig(res)
    page._on_preview_ready = cap
    try:
        page._table.clearSelection()
        page._table.selectRow(row)
        gen = page._pv_gen
        assert _pump(app, lambda: any(r.get("gen") == gen for r in got),
                     timeout), "preview never finished"
    finally:
        del page._on_preview_ready         # back to the class method
    _pump(app, lambda: not page._pv_jobs, 30)
    return [r for r in got if r.get("gen") == gen][-1]


def _row_of(page, archive=None, name=None):
    t = page._table
    for r in range(t.rowCount()):
        if archive is not None and t.item(r, 2).text() != archive:
            continue
        if name is not None and t.item(r, 0).text() != name:
            continue
        return r
    raise AssertionError(f"no row for archive={archive} name={name}")


def _extract_to(page, monkeypatch, out: Path):
    """Run Extract raw with the save dialog answering ``out``; return the
    file name the dialog offered."""
    import cdumm.gui.pages.game_data_page as page_mod
    seen = {}

    def fake_save(_parent, _cap, default, _filt):
        seen["default"] = default
        return (str(out), "")
    monkeypatch.setattr(page_mod.QFileDialog, "getSaveFileName",
                        staticmethod(fake_save))
    page._extract_raw()
    return seen.get("default")


# ── the index engine ─────────────────────────────────────────────────

def _two_copies():
    con = sqlite3.connect(":memory:")
    gi.create_schema(con)
    gi.insert_archive(con, "0001", [_entry("ui/a.txt", "p1", 0, 3)])
    gi.insert_archive(con, "0002", [_entry("ui/a.txt", "p2", 10, 5)])
    gi.finalize(con)
    return con


def test_search_rows_carry_a_rowid_per_copy():
    con = _two_copies()
    rows = gi.search_assets(con, query="a.txt")
    assert [r["archive"] for r in rows] == ["0001", "0002"]
    assert len({r["rowid"] for r in rows}) == 2
    for r in rows:
        got = gi.get_asset(con, "ui/a.txt", rowid=r["rowid"])
        assert got["archive"] == r["archive"]
        assert got["rowid"] == r["rowid"]


def test_get_asset_picks_a_copy_by_rowid_or_archive():
    con = _two_copies()
    second = gi.search_assets(con, query="a.txt")[1]["rowid"]
    assert gi.get_asset(con, "ui/a.txt")["archive"] == "0001"   # first copy
    assert gi.get_asset(con, "ui/a.txt", archive="0002")["offset"] == 10
    assert gi.get_asset(con, "ui/a.txt", archive="0003") is None
    # A rowid that belongs to another path never returns the wrong file.
    assert gi.get_asset(con, "ui/b.txt", rowid=second) is None
    assert gi.asset_copies(con, "ui/a.txt") == 2
    assert gi.asset_copies(con, "ui/b.txt") == 0


def test_extract_asset_reads_the_copy_asked_for(tmp_path):
    game = _fake_install(tmp_path, {
        "0001": {"loc/bank.paloc": b"ENGLISH"},
        "0002": {"loc/bank.paloc": b"DEUTSCH!"},
    })
    con = sqlite3.connect(str(tmp_path / "app" / "game_index.sqlite"))
    try:
        rows = gi.search_assets(con, query="bank")
        got = {r["archive"]: gi.extract_asset(con, r["path"], str(game),
                                              rowid=r["rowid"])
               for r in rows}
        assert got == {"0001": b"ENGLISH", "0002": b"DEUTSCH!"}
        assert gi.extract_asset(con, "loc/bank.paloc", str(game),
                                archive="0002") == b"DEUTSCH!"
        with pytest.raises(KeyError):
            gi.extract_asset(con, "loc/bank.paloc", str(game),
                             archive="0009")
    finally:
        con.close()


def test_the_index_has_a_path_and_archive_index():
    con = _two_copies()
    cols = [r[2] for r in con.execute(
        "PRAGMA index_info('ix_assets_path_archive')")]
    assert cols == ["path", "archive"]


# ── the page: duplicate paths ────────────────────────────────────────

def test_each_duplicate_row_previews_and_extracts_its_own_copy(
        _qapp, gdp, tmp_path, monkeypatch):
    game = _fake_install(tmp_path, {
        "0001": {"ui/strings/readme.txt": b"ENGLISH TEXT copy in 0001\n"},
        "0002": {"ui/strings/readme.txt": b"GERMAN TEXT copy in 0002\n"},
    })
    page = _page(gdp, game)
    _search(_qapp, page, "readme")
    assert page._table.rowCount() == 2
    for arc, word in (("0001", "ENGLISH"), ("0002", "GERMAN")):
        res = _select(_qapp, page, _row_of(page, archive=arc))
        assert res["row"]["archive"] == arc
        assert word in res["text"]
        assert f"archive {arc}" in page._pv_title.text()
        assert f"archive {arc}" in page._pv_meta.text()
        out = tmp_path / f"out_{arc}.txt"
        default = _extract_to(page, monkeypatch, out)
        assert out.read_bytes().startswith(word.encode())
        assert os.path.basename(default) == "readme.txt"


def test_a_single_copy_keeps_the_plain_title(_qapp, gdp, tmp_path):
    game = _fake_install(tmp_path, {"0001": {"ui/only.txt": b"just one\n"}})
    page = _page(gdp, game)
    _search(_qapp, page, "only")
    _select(_qapp, page, 0)
    assert page._pv_title.text() == "only.txt"


# ── the page: a new search under a live selection ────────────────────

def _two_files(tmp_path):
    return _fake_install(tmp_path, {
        "0008": {"gamedata/iteminfo.txt": b"ITEMINFO bytes\n",
                 "gamedata/skill.txt": b"SKILL bytes, not iteminfo\n"},
    })


def test_a_new_search_does_not_retarget_extract(
        _qapp, gdp, tmp_path, monkeypatch):
    page = _page(gdp, _two_files(tmp_path))
    _search(_qapp, page, "iteminfo")
    _select(_qapp, page, 0)
    assert page._pv_title.text() == "iteminfo.txt"
    gen = page._pv_gen

    _search(_qapp, page, "skill")          # row 0 is skill.txt now
    _pump(_qapp, lambda: not page._pv_jobs, 5)
    assert page._table.item(0, 0).text() == "skill.txt"
    # Nothing highlighted claims to be what the pane shows, and no preview
    # of the new row was started behind the user's back.
    assert page._table.selectedItems() == []
    assert page._pv_gen == gen
    assert page._pv_title.text() == "iteminfo.txt"

    out = tmp_path / "saved.bin"
    default = _extract_to(page, monkeypatch, out)
    assert os.path.basename(default) == "iteminfo.txt"
    assert out.read_bytes() == b"ITEMINFO bytes\n"


def test_a_new_search_highlights_the_previewed_row_again(
        _qapp, gdp, tmp_path):
    page = _page(gdp, _two_files(tmp_path))
    _search(_qapp, page, "skill")
    _select(_qapp, page, 0)
    gen = page._pv_gen
    _search(_qapp, page, "gamedata/")      # both; skill.txt is row 1 now
    assert _row_of(page, name="skill.txt") == 1
    rows = {i.row() for i in page._table.selectedItems()}
    assert rows == {1}
    assert page._pv_gen == gen             # highlighted, not re-previewed


def test_export_wav_uses_the_previewed_asset(
        _qapp, gdp, tmp_path, monkeypatch):
    game = _fake_install(tmp_path, {
        "0008": {"sound/a.wem": b"WEM-A", "sound/b.wem": b"WEM-B"},
    })
    page = _page(gdp, game)
    decoded = []

    def fake_convert(data, out, src_ext=".wem"):
        decoded.append(data)
        Path(out).write_bytes(data)
        return True
    monkeypatch.setattr(gi, "convert_to_wav", fake_convert)
    _search(_qapp, page, "a.wem")
    page._table.selectRow(0)
    _pump(_qapp, lambda: not page._pv_jobs, 30)
    _search(_qapp, page, "b.wem")
    out = tmp_path / "a.wav"
    monkeypatch.setattr(gdp.QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    page._on_export_wav()
    assert decoded == [b"WEM-A"]
    assert out.read_bytes() == b"WEM-A"


def test_play_uses_the_previewed_asset(_qapp, gdp, tmp_path, monkeypatch):
    game = _fake_install(tmp_path, {
        "0001": {"sound/v.wem": b"WEM-0001"},
        "0002": {"sound/v.wem": b"WEM-0002"},
    })
    page = _page(gdp, game)
    seen = []

    def fake_convert(data, out, src_ext=".wem"):
        seen.append(data)
        return False                       # stop before any player runs
    monkeypatch.setattr(gi, "convert_to_wav", fake_convert)
    _search(_qapp, page, "v.wem")
    page._table.selectRow(_row_of(page, archive="0002"))
    _pump(_qapp, lambda: not page._pv_jobs, 30)
    page._table.blockSignals(True)
    page._table.clearSelection()
    page._table.selectRow(_row_of(page, archive="0001"))   # no preview
    page._table.blockSignals(False)
    page._on_play_audio()
    assert _pump(_qapp, lambda: not page._pv_jobs and seen, 30)
    assert seen == [b"WEM-0002"]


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


def _index_real(game: Path, out: Path, keep, *, need_bytes: bool) -> int:
    """Index the archives of ``game``, keeping only the paths ``keep``
    accepts (and, with ``need_bytes``, whose .paz is in this copy). Returns
    the number of rows."""
    from cdumm.archive.paz_parse import parse_pamt
    out.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(out))
    n = 0
    try:
        gi.create_schema(con)
        for arc in gi.archive_dirs(str(game)):
            base = game / arc
            if need_bytes and not any(base.glob("*.paz")):
                continue
            ents = [e for e in parse_pamt(str(base / "0.pamt"),
                                          paz_dir=str(base))
                    if keep(e.path)
                    and (not need_bytes or os.path.exists(e.paz_file))]
            n += gi.insert_archive(con, arc, ents)
        gi.finalize(con)
        gi.write_stats(con)
    finally:
        con.close()
    return n


@needs_game
def test_real_paloc_rows_show_their_own_archive_and_size(
        _qapp, gdp, tmp_path):
    app = tmp_path / "app"
    # Only the row is needed: the title and meta line come from it even
    # when a trimmed copy lacks the language archives' .paz files.
    _index_real(GAME, app / "game_index.sqlite",
                lambda p: p.endswith("bank.paloc"), need_bytes=False)
    con = sqlite3.connect(str(app / "game_index.sqlite"))
    rows = con.execute("SELECT path, archive, orig_size FROM assets "
                       "ORDER BY rowid").fetchall()
    con.close()
    paths = {p for p, _a, _s in rows}
    if len(rows) < 2 or len(paths) != 1:
        pytest.skip("this copy has no bank.paloc in two archives")
    page = gdp.GameDataPage()
    page.set_managers(db=None, game_dir=GAME, app_data_dir=str(app))
    _search(_qapp, page, "bank.paloc")
    assert page._table.rowCount() == len(rows)
    sizes = {a: s for _p, a, s in rows}
    for vis in range(page._table.rowCount()):
        arc = page._table.item(vis, 2).text()
        res = _select(_qapp, page, vis)
        assert res["row"]["archive"] == arc
        assert res["row"]["orig_size"] == sizes[arc]
        assert f"archive {arc}" in page._pv_title.text()
        assert f"{sizes[arc]:,} bytes" in page._pv_meta.text()


@needs_game
def test_real_tables_extract_the_previewed_table_after_a_new_search(
        _qapp, gdp, tmp_path, monkeypatch):
    app = tmp_path / "app"
    want = ("gamedata/iteminfo.", "gamedata/skill.")
    _index_real(GAME, app / "game_index.sqlite",
                lambda p: p.startswith(want) and "body" in p,
                need_bytes=True)
    page = gdp.GameDataPage()
    page.set_managers(db=None, game_dir=GAME, app_data_dir=str(app))
    _search(_qapp, page, "gamedata/iteminfo.")
    if page._table.rowCount() != 1:
        pytest.skip("this copy has no single iteminfo body")
    first = page._row_ref(0)
    _select(_qapp, page, 0, timeout=300)
    _search(_qapp, page, "gamedata/skill.")
    if page._table.rowCount() != 1:
        pytest.skip("this copy has no single skill body")
    assert page._table.selectedItems() == []
    out = tmp_path / "saved.bin"
    default = _extract_to(page, monkeypatch, out)
    assert os.path.basename(default) == os.path.basename(first[0])
    con = sqlite3.connect(str(app / "game_index.sqlite"))
    try:
        item = gi.extract_asset(con, first[0], str(GAME), rowid=first[1])
    finally:
        con.close()
    assert out.read_bytes() == item
