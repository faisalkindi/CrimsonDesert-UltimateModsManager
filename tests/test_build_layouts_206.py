"""Game 2.06's table layouts (``schemas/layouts/2.06.json``), read-only.

2.06.json is 2.04.08.json with the 2.06 changes it lists in
``changes_from_2.04.08`` applied, proven by tiling every record of all 135
base and 71 DLC 2.06 tables under 2.06's framing (``KEY_ORDINAL``: the
walk starts after the key and the u32 ordinal). Per table it pins the
record count, the sha256 of both files and a digest of every field's end
offset in every record (``field_ends_sha256``, taken from that payload
start). The oracle here is that walk, re-done on the committed 2.06
fixtures (``fixtures/vanilla_b26949954``, 26 tables) with a field-ends
digest written in this file, plus the file's own pins.

What the pins don't give is meaning: tiling can't see two same-width
fields swapped, and no 2.06 value was checked against the game, so the
file lists no ``verified`` field and every 2.06 column reads
``(unverified)``. Pinned bytes skip the tiling walk; they don't make a
field verified.

Selection: name-first bytes (2.04) never get the 2.06 layout; 2.06 bytes
get it first, pinned or tiled; only 2.06 bytes it doesn't fit fall back to
the 2.04.08 layout, by tiling alone.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine.schema_verify import layout_fit, schema_for_table
from cdumm.semantic import build_layouts as BL
from cdumm.semantic import pabgb_types as PT
from cdumm.semantic.parser import parse_pabgh_index, parse_records_display
from cdumm.semantic.record_header import (
    KEY_ORDINAL,
    NAME_FIRST,
    KeyOrdinalIndex,
    header_end,
)
from tests.fixture_loaders import (
    load_vanilla20408,
    load_vanilla_b26949954,
    to_key_ordinal,
)

_REPO = Path(__file__).resolve().parents[1]
_FIXTURES = _REPO / "tests" / "fixtures"
_LAYOUTS = _REPO / "schemas" / "layouts"

_TABLES_206 = sorted(p.name.split(".")[0] for p in
                     (_FIXTURES / "vanilla_b26949954").glob("*.pabgb.zlib"))
_TABLES_204 = sorted(p.name.split(".")[0] for p in
                     (_FIXTURES / "vanilla20408").glob("*.pabgb.zlib"))

#: The committed 2.06 tables the 2.04.08 layout doesn't tile: on 39b31ba
#: the grid showed these with the pre-2.04 columns or raw.
_ONLY_206 = frozenset({
    "activitypresetinfo", "allygroupinfo", "bankinfo", "board", "buffinfo",
    "detectinfo", "dyecolorgroupinfo", "equipslotinfo",
    "factionspawndatainfo", "failmessageinfo", "fieldinfo",
    "gameversiondatainfo", "globalgameevent", "interactioninfo", "inventory",
    "minigamedatainfo", "npcactivityinfo", "skillgroupinfo", "statusinfo"})

#: 2.04.08 fixtures whose records 2.06 kept: the 2.06 layout tiles their
#: name-first bytes too (measured; test_record_header_206._SAME_IN_206).
_SAME_IN_206 = frozenset({
    "characterchange", "gameglobaleffectinfo", "houseinfo", "npcinfo",
    "regioninfo", "specialmode", "statusgroupinfo", "vehicleinfo",
    "wantedinfo"})


def _data() -> dict:
    return json.loads((_LAYOUTS / "2.06.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _2_06_is_the_newest_key_ordinal_build(monkeypatch):
    """These tests pin how a layout is chosen for 2.06 bytes while 2.06 is
    the newest build read the 2.06 way. The 2.07 layout pins or tiles many
    of the same bytes and, being newer, comes first; that choice is tested
    in test_format3_207_policies.py."""
    real = BL.builds()
    monkeypatch.setattr(BL, "builds",
                        lambda: [b for b in real
                                 if b.build not in ("2.07", "2.07.02")])


def _b206() -> BL.BuildLayouts:
    (b,) = [b for b in BL.builds() if b.build == "2.06"]
    return b


def _b204() -> BL.BuildLayouts:
    (b,) = [b for b in BL.builds() if b.build == "2.04.08"]
    return b


def _load(stem: str) -> tuple[bytes, bytes]:
    return (load_vanilla_b26949954(f"{stem}.pabgb"),
            load_vanilla_b26949954(f"{stem}.pabgh"))


def _field_ends(descs: list[str], body: bytes, index: KeyOrdinalIndex,
                key_size: int) -> tuple[int, str]:
    """(records that tile, digest of every field end) under 2.06's framing.

    The digest is the build file's ``field_ends_sha256``: per record, in
    offset order, u32le of the field count, then each field's end
    relative to the payload start (the key, then the u32) as u32le. The
    record runs to the end the .pabgh size gives. A record that fails to
    walk adds nothing.
    """
    h = hashlib.sha256()
    tiled = 0
    nf = len(descs)
    for e in index.entries:
        pay = p = e.offset + key_size + 4
        end = e.offset + e.size
        ends = []
        for d in descs:
            n = PT.consume_bytes(d, body, p, end)
            if n is None:
                break
            p += n
            ends.append(p - pay)
        else:
            h.update(struct.pack("<I", nf) + struct.pack(f"<{nf}I", *ends))
            tiled += p == end
    return tiled, h.hexdigest()


def _resized(stem: str, delta: int) -> tuple[bytes, bytes]:
    """A real 2.06 table whose last record is ``delta`` bytes longer (or
    shorter), header and all: still framed the 2.06 way, as a later patch
    that changed a record would leave it."""
    body, header = _load(stem)
    ks, offs = parse_pabgh_index(header, stem, body=body)
    last = offs.entries[-1]
    out = bytearray(len(offs).to_bytes(offs.count_width, "little"))
    names = {e.key: e.name for e in offs.entries}
    for e in offs.entries:
        size = e.size + (delta if e is last else 0)
        out += (e.key.to_bytes(ks, "little")
                + struct.pack("<I", len(names[e.key])) + names[e.key]
                + struct.pack("<II", e.offset, size))
    assert last.offset + last.size == len(body)
    new_body = body + b"\x00" * delta if delta > 0 else body[:delta]
    return new_body, bytes(out)


# ── the file and what it compiles to ───────────────────────────────────────

def test_the_build_file_covers_every_2_06_table():
    data = _data()
    assert data["format"] == BL.FORMAT
    assert data["build"] == "2.06"
    assert data["paver"]["version"] == "2.6.0.1"
    assert data["record_header"] == KEY_ORDINAL
    assert len(data["tables"]) == 135
    assert sum(t["records"] for t in data["tables"].values()) == 311_436
    assert len(data["dlc_tables"]) == 71
    assert sum(t["records"] for t in data["dlc_tables"].values()) == 238_965
    # Every class is one a 2.06 table uses: nothing 2.06 never proved
    # (2.04.08's DetectDetailInfo, FrameEventAttrGroupInfo) rides along.
    assert {t["class"] for t in data["tables"].values()} == set(data["classes"])
    assert {t["class"] for t in data["dlc_tables"].values()} <= set(
        data["classes"])
    # 2.06 has no detectdetailinfo or frameeventattrgroupinfo.
    old = json.loads((_LAYOUTS / "2.04.08.json").read_text(encoding="utf-8"))
    assert set(old["tables"]) - set(data["tables"]) == {
        "detectdetailinfo", "frameeventattrgroupinfo"}
    assert set(data["tables"]) <= set(old["tables"])


def test_no_2_06_table_lists_a_verified_field():
    data = _data()
    tabs = list(data["tables"].values()) + list(data["dlc_tables"].values())
    assert not any(t.get("verified") for t in tabs)
    assert all(not t.verified for t in _b206().tables.values())


def test_the_2_06_build_is_read_with_2_06_framing_and_2_04_08_name_first():
    assert _b206().framing == KEY_ORDINAL
    assert _b204().framing == NAME_FIRST
    assert BL.framing_of("2.06") == KEY_ORDINAL
    assert BL.framing_of("2.04.08") == NAME_FIRST
    assert BL.framing_of("1.16") is None
    with pytest.raises(ValueError):
        BL.BuildLayouts({"format": BL.FORMAT, "build": "x",
                         "record_header": "key_first", "tables": {},
                         "classes": {}})


def test_every_compiled_2_06_descriptor_is_one_the_walker_knows():
    b = _b206()
    pref = b.build + "/"
    descs = [d for fields in b.fields.values() for _n, d in fields]
    for name, members in PT.SUBSTRUCT_DEFS.items():
        if name.startswith(pref):
            descs += [d for _m, d in members]
    for name, v in PT.TAGGED_VARIANT_DEFS.items():
        if name.startswith(pref):
            descs += [d for _m, d in v.get("fixed_prefix", [])]
            descs += [d for d in v["variants"].values() if d]
    unknown = sorted({d for d in descs if not PT.is_known_type(d)})
    assert not unknown, unknown[:10]
    for cls, fields in b.fields.items():
        names = [n for n, _d in fields]
        assert len(names) == len(set(names)), cls
        assert not {"_key", "_name"} & set(names), cls


def test_condition_function_ids_from_144_moved_up_one():
    """2.06 inserted a condition function at 144: every 2.04.08 function
    from 144 up reads the same at its id + 1, those below at the same id,
    and 144 and 503 are the two new ones."""
    old = json.loads((_LAYOUTS / "2.04.08.json").read_text(
        encoding="utf-8"))["condition"]["functions"]
    new = _data()["condition"]["functions"]
    moved = {str(int(f) + 1 if int(f) >= 144 else int(f)): e
             for f, e in old.items()}
    assert set(new) - set(moved) == {"144", "503"}
    assert set(moved) <= set(new)
    assert all(new[f] == e for f, e in moved.items())
    assert _data()["condition"]["caps"]["function_id_max"] == 503


def test_the_renumbering_is_what_lets_inventory_tile():
    """inventory's fields didn't change; one record's condition uses a
    function id past 144. With 2.04.08's condition model under the 2.06
    classes, that record doesn't walk."""
    body, header = _load("inventory")
    ks, offs = parse_pabgh_index(header, "inventory", body=body)
    data = _data()
    cls = data["tables"]["inventory"]["class"]
    old = json.loads((_LAYOUTS / "2.04.08.json").read_text(encoding="utf-8"))
    for model, want in ((data["condition"], True), (old["condition"], False)):
        mini = dict(data, build=f"test206-cond-{want}",
                    tables={"inventory": data["tables"]["inventory"]},
                    dlc_tables={}, classes={cls: data["classes"][cls]},
                    condition=model)
        b = BL.BuildLayouts(mini)
        assert BL.tiles(b.schema("inventory", pinned=False), body, offs, ks,
                        KEY_ORDINAL) is want


# ── the committed 2.06 tables, against the pins ────────────────────────────

def test_the_fixtures_are_the_bytes_the_2_06_layouts_were_proven_on():
    assert len(_TABLES_206) == 28, _TABLES_206
    assert _ONLY_206 <= set(_TABLES_206)
    for stem in _TABLES_206:
        body, header = _load(stem)
        t = _b206().tables[stem]
        assert hashlib.sha256(body).hexdigest() == t.pabgb_sha256, stem
        assert hashlib.sha256(header).hexdigest() == t.pabgh_sha256, stem


@pytest.mark.parametrize("stem", _TABLES_206)
def test_every_2_06_record_tiles_and_ends_each_field_where_the_pin_says(stem):
    body, header = _load(stem)
    b = _b206()
    t = b.tables[stem]
    ks, offs = parse_pabgh_index(header, stem, body=body)
    assert isinstance(offs, KeyOrdinalIndex) and len(offs) == t.records
    assert ks == t.key_size
    descs = [d for _n, d in b.fields[t.cls]]
    tiled, digest = _field_ends(descs, body, offs, ks)
    assert tiled == t.records, (stem, tiled, t.records)
    assert digest == t.field_ends_sha256, stem
    assert BL.tiles(b.schema(stem, pinned=False), body, offs, ks, KEY_ORDINAL)


@pytest.mark.parametrize("stem", _TABLES_206)
def test_a_2_06_table_gets_the_2_06_layout(stem):
    body, header = _load(stem)
    s = schema_for_table(stem, body, header)
    assert s is BL.schema_for_bytes(stem, body, header)
    assert s.build == "2.06" and s is _b206().schema(stem, pinned=True)
    assert s.verified_fields == frozenset()
    assert s.no_null_skip and not s.no_entry_header
    fit = layout_fit(stem, body, header)
    assert fit.checked and fit.exact == fit.checked == fit.complete
    recs = parse_records_display(stem, body, header)
    _ks, offs = parse_pabgh_index(header, stem, body=body)
    assert set(recs) == set(offs)
    names = offs.names()
    assert all(r["_name"] == names[k] for k, r in recs.items())


@pytest.mark.parametrize("stem", sorted(_ONLY_206))
def test_the_2_04_08_layout_doesnt_tile_the_tables_only_2_06_reads(stem):
    body, header = _load(stem)
    ks, offs = parse_pabgh_index(header, stem, body=body)
    assert not BL.tiles(_b204().schema(stem, pinned=False), body, offs, ks,
                        KEY_ORDINAL)
    assert BL.schema_for_bytes(stem, body, header).build == "2.06"


# ── pins, tiling, and refusal ──────────────────────────────────────────────

def test_pinned_2_06_bytes_are_accepted_without_a_walk(monkeypatch):
    def no_walk(*_a, **_k):
        raise AssertionError("tiled pinned bytes")
    monkeypatch.setattr(BL, "tiles", no_walk)
    for stem in _TABLES_206:
        body, header = _load(stem)
        assert BL.schema_for_bytes(stem, body, header) is _b206().schema(
            stem, pinned=True)


def test_other_2_06_bytes_that_still_tile_get_the_layout_by_tiling():
    """A changed value (wantedinfo's first price byte) keeps every field
    end where it was, so the layout still fits, but not as the pinned
    bytes: nothing would be verified either way on 2.06."""
    body, header = _load("wantedinfo")
    ks, offs = parse_pabgh_index(header, "wantedinfo", body=body)
    first = offs.entries[0].offset
    price = header_end(body, first, ks, KEY_ORDINAL) + 2
    changed = bytearray(body)
    changed[price] ^= 0x01
    s = BL.schema_for_bytes("wantedinfo", bytes(changed), header)
    assert s is _b206().schema("wantedinfo", pinned=False)
    assert s.verified_fields == frozenset()
    recs = parse_records_display("wantedinfo", bytes(changed), header)
    assert recs[offs.entries[0].key]["_increasePrice"] != (
        parse_records_display("wantedinfo", body, header)[
            offs.entries[0].key]["_increasePrice"])


@pytest.mark.parametrize("delta", [1, -1])
@pytest.mark.parametrize("stem", ["skillgroupinfo", "bankinfo", "statusinfo"])
def test_a_2_06_record_a_byte_longer_or_shorter_gets_no_layout(stem, delta):
    """Still framed the 2.06 way, but no layout tiles it: the grid falls
    back as before rather than read misaligned columns."""
    body, header = _resized(stem, delta)
    assert BL.reads_key_ordinal(stem, body, header)
    assert BL.schema_for_bytes(stem, body, header) is None
    try:
        s = schema_for_table(stem, body, header)
    except KeyError:              # no pre-2.04 schema to fall back to
        return
    assert s.build is None


def test_a_doctored_condition_byte_is_refused():
    """bankinfo's _activeBankCondition is an inline condition on 2.06. Its
    leading gate byte is 0 or 1; a 2 is no condition the game reads, so no
    record walks and the table gets no layout."""
    body, header = _load("bankinfo")
    ks, offs = parse_pabgh_index(header, "bankinfo", body=body)
    b = _b206()
    fields = b.schema("bankinfo", pinned=False).fields
    names = [f.name for f in fields]
    i = names.index("_activeBankCondition")
    e = offs.entries[0]
    p = header_end(body, e.offset, ks, KEY_ORDINAL)
    for f in fields[:i]:
        p += PT.consume_bytes(f.type_descriptor, body, p, e.offset + e.size)
    assert body[p] in (0, 1)
    doctored = bytearray(body)
    doctored[p] = 2
    assert BL.schema_for_bytes("bankinfo", bytes(doctored), header) is None


# ── which build's layout ───────────────────────────────────────────────────

@pytest.mark.parametrize("stem", _TABLES_204)
def test_name_first_bytes_keep_the_2_04_08_layout(stem):
    """2.04.08's own fixtures get its pinned layout and verified fields,
    exactly as before the 2.06 layout shipped."""
    body, header = load_vanilla20408(f"{stem}.pabgb"), load_vanilla20408(
        f"{stem}.pabgh")
    s = BL.schema_for_bytes(stem, body, header)
    assert s is _b204().schema(stem, pinned=True)
    assert s.verified_fields == _b204().tables[stem].verified


def test_name_first_bytes_never_reach_the_2_06_layout(monkeypatch):
    """The 2.06 layout tiles 9 of the 2.04.08 fixtures read name first,
    and still isn't offered them: with only the 2.06 build shipped they
    get no layout at all."""
    tiled = []
    for stem in _TABLES_204:
        if stem not in _b206().tables:
            continue
        body, header = load_vanilla20408(f"{stem}.pabgb"), load_vanilla20408(
            f"{stem}.pabgh")
        ks, offs = parse_pabgh_index(header, stem)
        if BL.tiles(_b206().schema(stem, pinned=False), body, offs, ks,
                    NAME_FIRST):
            tiled.append(stem)
    assert set(tiled) == _SAME_IN_206
    only = [_b206()]
    monkeypatch.setattr(BL, "builds", lambda: only)
    for stem in tiled:
        body, header = load_vanilla20408(f"{stem}.pabgb"), load_vanilla20408(
            f"{stem}.pabgh")
        assert BL.schema_for_bytes(stem, body, header) is None


def test_2_06_bytes_the_2_06_layout_doesnt_fit_fall_back_to_2_04_08():
    """2.04.08's equipslotinfo, framed the 2.06 way: 2.06 changed that
    table, so the 2.06 layout doesn't tile it, and the 2.04.08 one does,
    by tiling only, with nothing verified."""
    body, header = (load_vanilla20408("equipslotinfo.pabgb"),
                    load_vanilla20408("equipslotinfo.pabgh"))
    cb, ch = to_key_ordinal(body, header, "equipslotinfo")
    ks, offs = parse_pabgh_index(ch, "equipslotinfo", body=cb)
    assert not BL.tiles(_b206().schema("equipslotinfo", pinned=False), cb,
                        offs, ks, KEY_ORDINAL)
    s = BL.schema_for_bytes("equipslotinfo", cb, ch)
    assert s is _b204().schema("equipslotinfo", pinned=False)


# ── the Game Data grid and the canary ──────────────────────────────────────

def _gdp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from cdumm.gui.pages import game_data_page
    return game_data_page


@pytest.mark.parametrize("stem", sorted(_ONLY_206))
def test_the_grid_shows_2_06_columns_unverified_and_offers_no_edits(stem):
    gdp = _gdp()
    body, header = _load(stem)
    schema, no_layout = gdp._grid_schema(stem, body, header)
    assert schema.build == "2.06" and not no_layout
    recs = parse_records_display(stem, body, header)
    cols, _rows, total, _h = gdp._shape_records(recs, schema)
    assert total == len(recs) and cols[:2] == ["_key", "_name"]
    assert gdp.GameDataPage._editable_columns(None, cols, schema) == {}


def test_the_grid_note_says_how_the_layout_fits():
    gdp = _gdp()
    own_204 = gdp._build_layout_note("2.04.08", False)
    assert own_204 == (
        "\nfield names and order are game 2.04.08's own, read from its "
        "executable — columns marked (unverified) haven't had their "
        "values checked, and nothing here can be edited on this build yet")
    on_206 = gdp._build_layout_note("2.06", True)
    assert "game 2.06's" in on_206 and "'s own" not in on_206
    old_on_206 = gdp._build_layout_note("2.04.08", True)
    assert "only by tiling" in old_on_206 and "'s own" not in old_on_206
    assert "no current-game layout" in old_on_206


def _preview(monkeypatch, tmp_path, stem: str, body: bytes,
             header: bytes) -> dict:
    """``_PreviewWorker.run`` on one table, the bytes served in place of
    the game index (no game install), and the result it emits."""
    gdp = _gdp()
    path = f"gamedata/binary__/client/bin/{stem}.pabgb"
    serve = {path: body, path[:-1] + "h": header}
    monkeypatch.setattr(gdp.game_index, "get_asset", lambda _c, p, **_k: (
        {"ext": ".pabgb", "orig_size": len(serve[p]), "archive": "0008",
         "compressed": 1, "encrypted": 0} if p in serve else None))
    monkeypatch.setattr(gdp.game_index, "extract_asset",
                        lambda _c, p, _gd, **_k: serve[p])
    # The worker opens the index read-only, so an (empty) file must exist.
    sqlite3.connect(str(tmp_path / "index.sqlite")).close()
    worker = gdp._PreviewWorker(
        str(tmp_path / "index.sqlite"), str(tmp_path), path, 1,
        byte_limit=1 << 26, table_limit=1 << 26, image_limit=1 << 26,
        text_cap=1 << 16, hex_cap=1 << 16)
    got: list[dict] = []
    worker.ready.connect(got.append)
    worker.run()
    assert len(got) == 1 and got[0]["kind"] == "table", got
    return got[0]


def test_the_grid_says_a_2_04_08_layout_fits_2_06_bytes_only_by_tiling(
        monkeypatch, tmp_path):
    """The note the page shows comes from what the worker emits: on 2.06
    bytes only the 2.04.08 layout tiles, the worker says the bytes are
    framed the 2.06 way, and the note doesn't call that layout the
    bytes' own (the #511 review point)."""
    gdp = _gdp()
    body, header = (load_vanilla20408("equipslotinfo.pabgb"),
                    load_vanilla20408("equipslotinfo.pabgh"))
    cb, ch = to_key_ordinal(body, header, "equipslotinfo")
    res = _preview(monkeypatch, tmp_path, "equipslotinfo", cb, ch)
    assert res["key_ordinal"] is True
    assert res["schema"].build == "2.04.08"
    note = gdp._layout_source_note(res)
    assert "only by tiling" in note and "'s own" not in note
    assert "no current-game layout" in note


def test_the_grid_names_the_2_06_layout_on_2_06_bytes(monkeypatch, tmp_path):
    gdp = _gdp()
    body, header = _load("bankinfo")
    res = _preview(monkeypatch, tmp_path, "bankinfo", body, header)
    assert res["key_ordinal"] is True and res["schema"].build == "2.06"
    note = gdp._layout_source_note(res)
    assert "game 2.06's" in note and "tiling" not in note
    assert "'s own" not in note


def test_the_grid_calls_2_04_08_bytes_the_2_04_08_layouts_own(
        monkeypatch, tmp_path):
    gdp = _gdp()
    body, header = (load_vanilla20408("equipslotinfo.pabgb"),
                    load_vanilla20408("equipslotinfo.pabgh"))
    res = _preview(monkeypatch, tmp_path, "equipslotinfo", body, header)
    assert res["key_ordinal"] is False and res["schema"].build == "2.04.08"
    assert gdp._layout_source_note(res) == gdp._build_layout_note(
        "2.04.08", False)


def _canary(serve: dict[str, bytes]):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "post_update_check", _REPO / "scripts" / "post_update_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def load(_game_dir, name):
        if name not in serve:
            raise FileNotFoundError(name)
        return serve[name]
    mod._load = load
    return mod


def _serve(tables, override=None) -> dict[str, bytes]:
    out = {}
    for t in tables:
        out[f"{t}.pabgb"], out[f"{t}.pabgh"] = _load(t)
    out.update(override or {})
    return out


def test_the_canary_reports_2_06_tables_against_the_2_06_layout():
    ok, detail = _canary(_serve(_TABLES_206)).check_build_layouts(
        Path("unused"))
    assert ok, detail
    assert ("tables: 0 byte-identical to a name-first layout's own, 0 fit by "
            "tiling, 0 name-first with no fitting layout, 28 of 28 "
            "2.06-framed") in detail
    assert ("28 of 28 2.06-framed get the 2.06 layout (28 byte-identical to "
            "its own, 0 by tiling; 0 fit only an older layout, 0 no "
            "layout)") in detail
    assert "LOST" not in detail


def test_a_2_06_table_the_2_06_layout_no_longer_fits_fails_the_canary():
    body, header = _resized("wantedinfo", 1)
    serve = _serve(_TABLES_206, {"wantedinfo.pabgb": body,
                                 "wantedinfo.pabgh": header})
    ok, detail = _canary(serve).check_build_layouts(Path("unused"))
    assert not ok
    assert "27 of 28 2.06-framed get the 2.06 layout" in detail
    assert "0 fit only an older layout, 1 no layout" in detail
    assert "LOST 2.06: wantedinfo" in detail


@pytest.mark.parametrize("spec", ["cdumm.spec", "cdumm-macos.spec"])
def test_the_frozen_builds_ship_every_layout_file(spec):
    """The specs list each layout file by name; one left out is silently
    absent from the exe, and ``builds()`` just finds one build fewer."""
    text = (_REPO / spec).read_text(encoding="utf-8")
    for p in sorted(_LAYOUTS.glob("*.json")):
        assert f"('schemas/layouts/{p.name}', 'schemas/layouts')" in text, (
            spec, p.name)


def test_fixtures_stay_small():
    total = sum(p.stat().st_size for p in
                (_FIXTURES / "vanilla_b26949954").glob("*.zlib"))
    assert total < 200_000, total
    # zlib, as every other fixture
    for p in (_FIXTURES / "vanilla_b26949954").glob("*.zlib"):
        zlib.decompress(p.read_bytes())
