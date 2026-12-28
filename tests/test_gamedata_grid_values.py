"""Game Data: a game 2.06+ table grid shows its decoded values, read-only.

On 2.07 every table grid showed ``_key`` and ``_name`` and then
``(unverified)`` in every other cell (iteminfo: 57,500 of 57,500), while
the note said the columns "account for every byte". The values were
there and right; one gate hid them for display and for editing alike.
Now the table codec decodes the rows shown, each to exactly its bytes,
and the grid shows them greyed with a tooltip; nothing becomes editable.

The same reader fixes three more views:

- characterinfo (27.8 MB) and gimmickinfo (17 MB) said "too large to
  preview inline". The codec frames the pair and decodes only the rows
  the grid shows, so size no longer matters.
- factionnode, inventory and dyeingcolorpalleteinfo opened as a
  misframed word dump with no reason (they have a layout of their own
  now, 2.07.02.json). A pair that frames the 2.06 way
  now always opens as a table: every key and name, and why its fields
  aren't shown.
- A .staticinfoheader opened as a word dump. It now lists its entries:
  key, name, and where each record sits in the body.

The worker tests serve committed game 2.06 tables in place of an index;
the page test builds a small index over a fake install and runs on
Windows and on a simulated Mac. The last tests read a real game copy
(every table in 0008) and skip without CDUMM_GAME_DIR.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from cdumm.engine import game_index as gi
from cdumm.engine import table_codec_206 as C
from cdumm.i18n import tr
from cdumm.semantic import build_layouts as BL
from cdumm.semantic.record_header import KEY_ORDINAL
from cdumm.semantic.table_frame import parse_header_206
from tests.fixture_loaders import load_vanilla_b26949954

BODY = "gamedata/{}.staticinfobody"
HEAD = "gamedata/{}.staticinfoheader"


def _load206(table: str) -> tuple[bytes, bytes]:
    return (load_vanilla_b26949954(f"{table}.pabgb"),
            load_vanilla_b26949954(f"{table}.pabgh"))


def _grown(table: str) -> tuple[bytes, bytes]:
    """A real 2.06 table with one byte added to its last record, header
    and all: still framed the 2.06 way, but no layout reads it any more,
    as a later patch that grows a record would leave it."""
    body, header = _load206(table)
    fr = parse_header_206(header, body)
    out = bytearray(len(fr.entries).to_bytes(fr.count_width, "little"))
    for e in fr.entries:
        size = e.size + (1 if e is fr.entries[-1] else 0)
        out += (e.key.to_bytes(fr.key_size, "little")
                + len(e.name).to_bytes(4, "little") + e.name
                + e.offset.to_bytes(4, "little") + size.to_bytes(4, "little"))
    return body + b"\x00", bytes(out)


def _gdp():
    from cdumm.gui.pages import game_data_page
    return game_data_page


def _preview(monkeypatch, tmp_path, path: str, serve: dict,
             table_limit: int = 8 * 1024 * 1024) -> dict:
    """``_PreviewWorker.run`` on ``path``, ``serve`` ({path: bytes})
    standing in for the game index, and the result it emits."""
    gdp = _gdp()
    monkeypatch.setattr(gdp.game_index, "get_asset", lambda _c, p, **_k: (
        {"ext": "." + p.rsplit(".", 1)[-1], "orig_size": len(serve[p]),
         "archive": "0008", "compressed": 1, "encrypted": 0}
        if p in serve else None))

    def extract(_c, p, _gd, **_k):
        if p not in serve:
            raise KeyError(p)
        return serve[p]
    monkeypatch.setattr(gdp.game_index, "extract_asset", extract)
    # The worker opens the index read-only, so an (empty) file must exist.
    sqlite3.connect(str(tmp_path / "index.sqlite")).close()
    worker = gdp._PreviewWorker(
        str(tmp_path / "index.sqlite"), str(tmp_path), path, 1,
        byte_limit=1 << 26, table_limit=table_limit, image_limit=1 << 26,
        text_cap=1 << 16, hex_cap=1 << 16)
    got: list[dict] = []
    worker.ready.connect(got.append)
    worker.run()
    assert len(got) == 1
    return got[0]


def _pair(stem: str, body: bytes, header: bytes) -> dict:
    return {BODY.format(stem): body, HEAD.format(stem): header}


def _codec_rows(stem: str, body: bytes, header: bytes, build: str) -> dict:
    """``{key: {field: cell text}}`` for every scalar field of every
    record, decoded by the codec on its own: a string as text, raw bytes
    as hex."""
    gdp = _gdp()
    fields, ks = C.layout_fields(stem, build)
    t = C.decode_table(body, header, fields, ks, table=stem)
    out = {}
    for r in t.records:
        vals = {}
        for (name, _d), ch in zip(fields, r.tree.children):
            if ch.children is None:
                v = ch.value
                if isinstance(v, bytes):
                    v = (v.decode("utf-8", "replace")
                         if ch.kind == C.CSTRING else v.hex())
                vals[name] = gdp._cell(v)
        out[r.key] = vals
    return out


# ── the worker on committed game 2.06 tables ─────────────────────────

@pytest.mark.parametrize("stem", ["bankinfo", "wantedinfo", "inventory"])
def test_a_2_06_table_shows_its_values_not_unverified(
        monkeypatch, tmp_path, stem):
    body, header = _load206(stem)
    res = _preview(monkeypatch, tmp_path, BODY.format(stem),
                   _pair(stem, body, header))
    cols, rows = res["cols"], res["rows"]
    assert len(cols) > 2 and rows
    assert not any(v == "(unverified)" for r in rows for v in r)
    assert res["kind"] == "table" and res.get("values_read_only")
    build = res["schema"].build
    assert BL.framing_of(build) == KEY_ORDINAL and res["key_ordinal"] is True
    # Every scalar cell is what the codec reads for that record.
    want = _codec_rows(stem, body, header, build)
    checked = 0
    for r in rows:
        for c, name in enumerate(cols):
            if name in want[int(r[0])]:
                assert r[c] == want[int(r[0])][name], (r[0], name)
                checked += 1
    assert checked
    # Still nothing to edit: the edit gate is the verified list.
    gdp = _gdp()
    assert gdp.GameDataPage._editable_columns(None, cols, res["schema"]) == {}


def test_the_note_says_the_values_are_read_only_and_names_the_layout(
        monkeypatch, tmp_path):
    gdp = _gdp()
    body, header = _load206("bankinfo")
    res = _preview(monkeypatch, tmp_path, BODY.format("bankinfo"),
                   _pair("bankinfo", body, header))
    note = gdp._table_note(res)
    assert f"game {res['schema'].build}'s" in note and "read-only" in note
    assert "(unverified)" not in note and "strongest signal" not in note


def test_a_table_over_the_size_cap_still_opens_as_a_grid(
        monkeypatch, tmp_path):
    """characterinfo (27.8 MB) was over the 8 MiB cap: the codec reads
    only the rows shown, so the cap no longer applies to 2.06+ tables."""
    body, header = _load206("bankinfo")
    res = _preview(monkeypatch, tmp_path, BODY.format("bankinfo"),
                   _pair("bankinfo", body, header), table_limit=16)
    assert res["kind"] == "table" and res.get("values_read_only")
    assert res["total"] == len(parse_header_206(header, body).entries)


def test_only_the_first_rows_by_key_are_decoded(monkeypatch, tmp_path):
    gdp = _gdp()
    monkeypatch.setattr(gdp, "_GRID_ROW_CAP", 3)
    decoded = []
    orig = C.Table.tree

    def tree(self, key):
        decoded.append(key)
        return orig(self, key)
    monkeypatch.setattr(C.Table, "tree", tree)
    body, header = _load206("wantedinfo")
    res = gdp._table_view_206("wantedinfo", body, header)
    keys = sorted(e.key for e in parse_header_206(header, body).entries)
    assert [int(r[0]) for r in res["rows"]] == keys[:3]
    assert sorted(decoded) == keys[:3]
    assert res["total"] == len(keys) > 3


def test_a_2_06_table_no_layout_reads_lists_keys_and_names_and_why(
        monkeypatch, tmp_path):
    gdp = _gdp()
    body, header = _grown("wantedinfo")
    res = _preview(monkeypatch, tmp_path, BODY.format("wantedinfo"),
                   _pair("wantedinfo", body, header))
    assert res["kind"] == "table" and not res.get("values_read_only")
    assert res["cols"] == ["_key", "_name"]
    assert res["total"] == len(res["rows"]) == 35
    assert ["262", "Wanted_Murder_1"] in res["rows"]
    assert "layout doesn't read it" in res.get("refused", "")
    note = gdp._table_note(res)
    assert "can't read this table's fields" in note
    assert res.get("refused", "") in note


def test_a_2_06_table_with_no_layout_at_all_lists_keys_and_names(
        monkeypatch, tmp_path):
    """No schema and no layout names it, so the table branch was skipped
    and it opened as a word dump (as dyeingcolorpalleteinfo did before it
    had a layout)."""
    body, header = _load206("bankinfo")
    stem = "zzznosuchtableinfo"
    res = _preview(monkeypatch, tmp_path, BODY.format(stem),
                   _pair(stem, body, header))
    assert res["kind"] == "table" and res["table"] == stem
    assert res["cols"] == ["_key", "_name"]
    assert res["total"] == len(parse_header_206(header, body).entries)
    assert "no layout CDUMM ships has a table called" in res.get("refused", "")


def test_a_table_header_lists_its_entries(monkeypatch, tmp_path):
    body, header = _load206("wantedinfo")
    res = _preview(monkeypatch, tmp_path, HEAD.format("wantedinfo"),
                   _pair("wantedinfo", body, header))
    assert res["kind"] == "header"
    assert res["cols"] == ["key", "name", "offset", "size"]
    fr = parse_header_206(header, body)
    assert res["total"] == len(fr.entries)
    assert res["rows"] == [[str(e.key), e.name.decode(), str(e.offset),
                            str(e.size)] for e in fr.entries]


def test_a_header_without_its_body_keeps_the_struct_view(
        monkeypatch, tmp_path):
    _body, header = _load206("wantedinfo")
    res = _preview(monkeypatch, tmp_path, HEAD.format("wantedinfo"),
                   {HEAD.format("wantedinfo"): header})
    assert res["kind"] in ("struct", "hex")


def test_hidden_columns_get_no_verdict_on_how_they_fit():
    """Every field column reads (unverified): "the strongest signal ...
    this layout fits" was about values nobody could see."""
    gdp = _gdp()
    fit = SimpleNamespace(broken=False, checked=200, usable=True,
                          exact=True)
    shown = gdp._table_note({"layout": fit, "values_hidden": False})
    assert "strongest signal" in shown
    hidden = gdp._table_note({"layout": fit, "values_hidden": True})
    assert "strongest signal" not in hidden


# ── the page, on Windows and a simulated Mac ─────────────────────────

@pytest.fixture(scope="module")
def _qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(params=["windows", "mac"])
def page_mod(request, monkeypatch):
    import cdumm.gui.pages.game_data_page as mod
    import cdumm.platform as plat
    mac = request.param == "mac"
    for m in (plat, mod):
        monkeypatch.setattr(m, "IS_MACOS", mac, raising=False)
        monkeypatch.setattr(m, "IS_WINDOWS", not mac, raising=False)
    return mod


def _fake_install(root: Path, members: dict) -> Path:
    game, app = root / "game", root / "app"
    (game / "0008").mkdir(parents=True)
    app.mkdir(parents=True)
    paz = game / "0008" / "0.paz"
    blob, ents = b"", []
    for path, data in members.items():
        ents.append(SimpleNamespace(
            path=path, paz_file=str(paz), offset=len(blob),
            comp_size=len(data), orig_size=len(data), compressed=False,
            encrypted=False))
        blob += data
    paz.write_bytes(blob)
    con = sqlite3.connect(str(app / "game_index.sqlite"))
    gi.create_schema(con)
    gi.insert_archive(con, "0008", ents)
    gi.finalize(con)
    gi.write_stats(con)
    con.close()
    return game


def _pump(app, cond, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _open(app, page, path: str) -> dict:
    got = []
    orig = page._on_preview_ready

    def cap(res):
        got.append(res)
        orig(res)
    page._on_preview_ready = cap
    try:
        page._search.setText(path.rsplit("/", 1)[-1])
        app.processEvents()
        t = page._table
        row = next(r for r in range(t.rowCount())
                   if t.item(r, 0).text() == path.rsplit("/", 1)[-1])
        t.clearSelection()
        t.selectRow(row)
        gen = page._pv_gen
        assert _pump(app, lambda: any(r.get("gen") == gen for r in got))
    finally:
        del page._on_preview_ready
    _pump(app, lambda: not page._pv_jobs, 30)
    return [r for r in got if r.get("gen") == gen][-1]


def test_the_page_greys_the_values_and_offers_no_edits(
        _qapp, page_mod, tmp_path):
    from PySide6.QtCore import Qt
    body, header = _load206("bankinfo")
    game = _fake_install(tmp_path, _pair("bankinfo", body, header))
    page = page_mod.GameDataPage()
    page.show_view(maker=False)
    page.set_managers(db=None, game_dir=game,
                      app_data_dir=str(game.parent / "app"))
    res = _open(_qapp, page, BODY.format("bankinfo"))
    assert res["kind"] == "table"
    grid = page._pv_grid
    assert grid.isVisibleTo(page) and grid.rowCount() == len(res["rows"])
    assert grid.columnCount() == len(res["cols"]) > 2
    key = grid.item(0, 0)
    assert key.toolTip() == ""
    for c in range(2, grid.columnCount()):
        it = grid.item(0, c)
        assert it.text() != "(unverified)"
        assert it.toolTip() == tr(page_mod._READ_ONLY_TIP)
        assert it.foreground().color() != key.foreground().color()
        assert not it.flags() & Qt.ItemFlag.ItemIsEditable
    assert grid.horizontalHeaderItem(2).toolTip() == tr(page_mod._READ_ONLY_TIP)
    assert not page._mm_make_btn.isVisibleTo(page)
    assert "read-only" in page._pv_meta.text()

    res = _open(_qapp, page, HEAD.format("bankinfo"))
    assert res["kind"] == "header" and grid.isVisibleTo(page)
    assert grid.rowCount() == res["total"]
    assert "table header" in page._pv_meta.text()


# ── a real game copy ─────────────────────────────────────────────────

def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        # u16 major, u16 minor: game 2.07.0x
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME = _game_root()
needs_207 = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: The base tables only the 2.07.02 layout reads.
ON_THE_20702_LAYOUT = {"factionnode", "inventory", "dyeingcolorpalleteinfo"}
#: The tables only a DLC has: their stem and that DLC.
DLC_ONLY = {"factionmanagement": "dlc_01", "managementbuffinfo": "dlc_01",
            "managementneedssynergyinfo": "dlc_01",
            "npcfriendlyinfo": "dlc_01", "npcnameinfo": "dlc_01"}


@pytest.fixture(scope="module")
def real_tables(tmp_path_factory):
    """``(index path, [table body paths])`` over the copy's 0008."""
    from cdumm.archive.paz_parse import parse_pamt
    out = tmp_path_factory.mktemp("gd207") / "game_index.sqlite"
    con = sqlite3.connect(str(out))
    try:
        gi.create_schema(con)
        for name in gi.archive_dirs(str(GAME)):
            if name != "0008" and not name.startswith("dlc/"):
                continue
            base = GAME / name
            ents = [e for e in parse_pamt(str(base / "0.pamt"),
                                          paz_dir=str(base))
                    if e.path.startswith("gamedata/")
                    and e.path.endswith((".staticinfobody",
                                         ".staticinfoheader"))]
            gi.insert_archive(con, name, ents)
        gi.finalize(con)
        gi.write_stats(con)
        paths = [r[0] for r in con.execute(
            "SELECT path FROM assets WHERE path LIKE '%.staticinfobody' "
            "AND archive = '0008' ORDER BY path")]
    finally:
        con.close()
    return str(out), paths


def _work(index: str, path: str) -> tuple[dict, float]:
    gdp = _gdp()
    pg = gdp.GameDataPage
    w = gdp._PreviewWorker(index, str(GAME), path, 1,
                           pg._PREVIEW_SIZE_LIMIT, pg._TABLE_SIZE_LIMIT,
                           pg._IMAGE_SIZE_LIMIT, pg._PREVIEW_TEXT_CAP,
                           pg._PREVIEW_HEX_CAP)
    res = {"gen": 1, "path": path}
    con = sqlite3.connect(index)
    try:
        t0 = time.monotonic()
        w._work(con, res)
        return res, time.monotonic() - t0
    finally:
        con.close()


@needs_207
def test_every_2_07_table_opens_as_a_grid_with_its_values(real_tables):
    """All of 0008's tables: every one opens as a table, every one a
    2.07 layout reads shows values in every row (none ``(unverified)``),
    and each scalar cell is what the older display decoder reads for it,
    which is independent of the codec."""
    from cdumm.semantic.parser import parse_records_display
    index, paths = real_tables
    assert len(paths) > 100
    con = sqlite3.connect(index)
    bad, compared = [], 0
    for path in paths:
        stem = path.rsplit("/", 1)[-1].split(".")[0]
        res, _secs = _work(index, path)
        if res.get("kind") != "table":
            bad.append(f"{stem}: {res.get('kind')} {res.get('error')}")
            continue
        if not res.get("values_read_only") or res.get("refused"):
            bad.append(f"{stem}: no values ({res.get('refused')})")
            continue
        if any(v == "(unverified)" for r in res["rows"] for v in r):
            bad.append(f"{stem}: (unverified) cells")
            continue
        if res["total"] > 0 and gi.get_asset(con, path)["orig_size"] \
                > 8 * 1024 * 1024:
            continue    # the older decoder takes seconds on these
        body = gi.extract_asset(con, path, str(GAME))
        header = gi.extract_asset(
            con, path.replace(".staticinfobody", ".staticinfoheader"),
            str(GAME))
        old = parse_records_display(stem, body, header)
        fields, ks = C.layout_fields(stem, res["schema"].build)
        t = C.frame_table(body, header, fields, ks, table=stem)
        ci = {c: i for i, c in enumerate(res["cols"])}
        for row in res["rows"]:
            key = int(row[0])
            rec = old.get(key)
            assert rec is not None, (stem, key)
            # Leaf fields only: the older decoder flattens a struct or a
            # list its own way.
            leaves = {n for (n, _d), ch in zip(fields, t.tree(key).children)
                      if ch.children is None}
            for name in leaves & set(ci) - {"_key", "_name"}:
                v = rec.get(name)
                if isinstance(v, (int, float, str)):
                    if row[ci[name]] != _gdp()._cell(v):
                        bad.append(f"{stem} {key} {name}: grid "
                                   f"{row[ci[name]][:40]!r} vs "
                                   f"{_gdp()._cell(v)[:40]!r}")
                    compared += 1
    con.close()
    assert not bad, bad[:20]
    assert compared > 100_000


@needs_207
@pytest.mark.parametrize("stem", ["characterinfo", "gimmickinfo"])
def test_the_largest_tables_open_without_the_size_cap(real_tables, stem):
    index, _paths = real_tables
    res, secs = _work(index, BODY.format(stem))
    assert res["kind"] == "table" and res.get("values_read_only")
    assert len(res["rows"]) == min(res["total"], _gdp()._GRID_ROW_CAP)
    assert secs < 10, secs


@needs_207
def test_tables_of_the_2_07_02_layout_show_their_values(real_tables):
    index, _paths = real_tables
    for stem in sorted(ON_THE_20702_LAYOUT):
        res, _secs = _work(index, BODY.format(stem))
        assert res["kind"] == "table" and not res.get("refused"), stem
        assert res["values_read_only"] and res["rows"], stem
        assert res["schema"].build == "2.07.02", stem


@needs_207
def test_a_dlc_s_tables_open_as_grids_too(real_tables):
    """The tables only a DLC has, and a DLC's copy of a base table."""
    index, _paths = real_tables
    if not (GAME / "dlc" / "dlc_01" / "0008" / "0.pamt").is_file():
        pytest.skip("this copy has no dlc_01")
    for stem, dlc in {**DLC_ONLY, "vehicleinfo": "dlc_01"}.items():
        res, _secs = _work(index, BODY.format(f"{stem}.{dlc}"))
        assert res["kind"] == "table" and not res.get("refused"), stem
        assert res["table"] == stem and res["values_read_only"], stem
        assert res["rows"] and len(res["cols"]) > 3, stem


@needs_207
def test_every_2_07_table_header_lists_its_entries(real_tables):
    index, paths = real_tables
    con = sqlite3.connect(index)
    try:
        for path in paths:
            hpath = path.replace(".staticinfobody", ".staticinfoheader")
            res, _secs = _work(index, hpath)
            assert res["kind"] == "header", hpath
            fr = parse_header_206(
                gi.extract_asset(con, hpath, str(GAME)),
                gi.extract_asset(con, path, str(GAME)))
            assert res["total"] == len(fr.entries)
            assert res["rows"][0][0] == str(fr.entries[0].key)
    finally:
        con.close()
