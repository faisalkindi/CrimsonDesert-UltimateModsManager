"""Game 2.06 frames every table a new way, and CDUMM reads it (#458).

2.06 moved each record's name out of the .pabgb and into the .pabgh, and
gave the .pabgh every record's size::

    .pabgh  [count : u8, u16 or u32]
            count x [key][u32 name_len][name][u32 offset][u32 size]
    .pabgb  [key][u32 ordinal] + what followed the name before

(``record_header.KEY_ORDINAL``.) Two oracles, neither of them CDUMM:

* the real 2.06 tables in fixtures/vanilla_b26949954, read with a small
  decoder written here (``_oracle``) that shares no code with CDUMM: it
  has to find exactly one framing, and CDUMM's index has to match it key
  for key, offset for offset and name for name;
* 2.06-shaped copies of every committed pre-2.06 fixture
  (``to_key_ordinal``): a reader handed the copy must read the same
  records as it reads from the original. That mapping is exact on real
  bytes: the 2.04.08 vehicleinfo fixture converts to the 2.06 vehicleinfo
  byte for byte, both files.

Nothing writes a 2.06 table: every writer refuses one, with a reason that
names the table and game 2.06.
"""
from __future__ import annotations

import logging
import os
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine.characterinfo_writer import build_characterinfo_changes
from cdumm.engine.dyecolorgroupinfo_writer import (
    DyecolorgroupinfoWriteRefused,
    build_dyecolorgroupinfo_changes,
)
from cdumm.engine.equipslotinfo_writer import (
    EquipslotWriteRefused,
    build_equipslotinfo_changes,
)
from cdumm.engine.format3_apply import _intents_to_v2_changes, _payload_offset
from cdumm.engine.format3_handler import (
    Format3Intent,
    apply_clone_to_pabgb_bytes,
    apply_delete_to_pabgb_bytes,
    apply_intents_to_pabgb_bytes,
    parse_format3_mod,
    validate_intents,
)
from cdumm.engine.interactioninfo_writer import build_interactioninfo_changes
from cdumm.engine.inventory_writer import build_inventory_changes
from cdumm.engine.iteminfo_writer import build_iteminfo_intent_change
from cdumm.engine.knowledgeinfo_writer import build_knowledgeinfo_changes
from cdumm.engine.npcinfo_writer import (
    NpcinfoWriteRefused,
    build_npcinfo_changes,
)
from cdumm.engine.schema_verify import layout_fit, schema_for_table
from cdumm.engine.skill_writer import _get_parser, build_skill_intent_change
from cdumm.engine.stat_names import parse_stat_names
from cdumm.engine.statusgroupinfo_writer import (
    build_statusgroupinfo_changes,
    parse_record_full,
)
from cdumm.engine.statusinfo_writer import build_statusinfo_changes
from cdumm.engine.storeinfo_native_parser import _entry_key, _entry_payload
from cdumm.engine.storeinfo_writer import (
    StoreinfoWriteRefused,
    build_storeinfo_changes,
)
from cdumm.engine.stringinfo_writer import build_stringinfo_changes, parse_pabgh
from cdumm.semantic import build_layouts as BL
from cdumm.semantic.parser import (
    _parse_entry_header,
    parse_pabgh_index,
    parse_records,
    parse_records_display,
)
from cdumm.semantic.record_header import (
    KEY_FIRST,
    KEY_ORDINAL,
    NAME_FIRST,
    KeyOrdinalIndex,
    header_end,
    is_name_first,
    key_ordinal_refusal,
    looks_key_ordinal,
    parse_key_ordinal_index,
    read_header,
    table_header_order,
    writer_refusal,
)
from tests.fixture_loaders import (
    load_vanilla110,
    load_vanilla113,
    load_vanilla115,
    load_vanilla_b24994088,
    load_vanilla_b25116796,
    load_vanilla_b26949954,
    to_key_ordinal,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures"
_206 = "vanilla_b26949954"


@pytest.fixture(autouse=True)
def _2_06_is_the_newest_key_ordinal_build(monkeypatch):
    """These tests pin how a layout is chosen for 2.06 bytes while 2.06 is
    the newest build read the 2.06 way. The 2.07 layout pins or tiles many
    of the same bytes and, being newer, comes first; that choice is tested
    in test_format3_207_policies.py."""
    real = BL.builds()
    monkeypatch.setattr(BL, "builds",
                        lambda: [b for b in real if b.build != "2.07"])

#: Each committed 2.06 table: (count width, key width, records), as
#: ``_oracle`` reads them. All three count widths occur.
_TABLES_206 = {
    "equipslotinfo": (2, 4, 22),
    "gamestartinfo": (1, 1, 1),
    "keymap": (2, 4, 1),
    "regioninfo": (2, 2, 1014),
    "statusgroupinfo": (2, 4, 9),
    "validscheduleaction": (4, 4, 25),
    "vehicleinfo": (2, 2, 34),
    "wantedinfo": (2, 2, 35),
}

#: The ones the shipped 2.04.08 layout also tiles on 2.06. equipslotinfo
#: changed on 2.06, and only its 2.06 layout fits.
_TILED_206 = sorted(set(_TABLES_206) - {"equipslotinfo"})

#: The 2.04.08 fixtures that the 2.06 layout also tiles once framed the
#: 2.06 way (to_key_ordinal), measured: their records didn't change in
#: 2.06. The other 12 (detectdetailinfo isn't in 2.06) fall back to the
#: 2.04.08 layout.
_SAME_IN_206 = frozenset({
    "characterchange", "gameglobaleffectinfo", "houseinfo", "npcinfo",
    "regioninfo", "specialmode", "statusgroupinfo", "vehicleinfo",
    "wantedinfo"})


def _load206(table: str) -> tuple[bytes, bytes]:
    return (load_vanilla_b26949954(f"{table}.pabgb"),
            load_vanilla_b26949954(f"{table}.pabgh"))


def _oracle(header: bytes, body: bytes):
    """Every framing that reads ``header`` whole and tiles ``body`` with
    the header's keys, as ``[(count width, key width, [(key, name,
    offset, size)] in offset order)]``. Written here, not in CDUMM."""
    hits = []
    for cw in (1, 2, 4):
        for kw in range(1, 17):
            n = int.from_bytes(header[:cw], "little")
            p, ents = cw, []
            try:
                for _ in range(n):
                    key = header[p:p + kw]
                    (nl,) = struct.unpack_from("<I", header, p + kw)
                    q = p + kw + 4 + nl
                    off, size = struct.unpack_from("<II", header, q)
                    ents.append((int.from_bytes(key, "little"),
                                 header[p + kw + 4:q], off, size, key))
                    p = q + 8
            except struct.error:
                continue
            if not n or p != len(header):
                continue
            ents.sort(key=lambda e: e[2])
            pos = 0
            for _k, _n, off, size, key in ents:
                if off != pos or body[off:off + kw] != key:
                    break
                pos = off + size
            else:
                if pos == len(body):
                    hits.append((cw, kw, [e[:4] for e in ents]))
    return hits


def _pre_206_tables() -> list[tuple[str, str]]:
    out = []
    for d in sorted(p for p in _FIXTURES.iterdir()
                    if p.is_dir() and p.name not in (_206, "vanilla_b27031466")):
        for b in sorted(d.glob("*.pabgb.zlib")):
            t = b.name.split(".")[0]
            if (d / f"{t}.pabgh.zlib").exists():
                out.append((d.name, t))
    return out


_PRE_206 = _pre_206_tables()


def _ends(offsets: dict[int, int], body_len: int) -> dict[int, int]:
    """``{record offset: where the record ends}``: the next offset, or
    the end of the body."""
    starts = sorted(offsets.values())
    return dict(zip(starts, starts[1:] + [body_len]))


def _load_pre(build: str, table: str) -> tuple[bytes, bytes]:
    d = _FIXTURES / build
    return (zlib.decompress((d / f"{table}.pabgb.zlib").read_bytes()),
            zlib.decompress((d / f"{table}.pabgh.zlib").read_bytes()))


# ── the header, against the oracle ───────────────────────────────────────

@pytest.mark.parametrize("table", sorted(_TABLES_206))
def test_cdumm_indexes_each_2_06_table_as_the_oracle_does(table):
    body, header = _load206(table)
    hits = _oracle(header, body)
    assert len(hits) == 1, (table, [(h[0], h[1]) for h in hits])
    cw, kw, ents = hits[0]
    assert (cw, kw, len(ents)) == _TABLES_206[table]

    ks, offs = parse_pabgh_index(header, table, body=body)
    assert isinstance(offs, KeyOrdinalIndex)
    assert (offs.count_width, ks, offs.key_size) == (cw, kw, kw)
    assert dict(offs) == {k: off for k, _n, off, _s in ents}
    assert offs.names() == {k: n.decode("utf-8") for k, n, _o, _s in ents}
    assert [(e.offset, e.size) for e in offs.entries] == [
        (off, size) for _k, _n, off, size in ents]
    assert table_header_order(body, offs, ks) == KEY_ORDINAL


def test_all_three_count_widths_are_in_the_fixtures():
    assert {cw for cw, _kw, _n in _TABLES_206.values()} == {1, 2, 4}


@pytest.mark.parametrize("width", [1, 2, 4])
def test_a_header_reads_the_same_at_any_count_width(width):
    body, header = to_key_ordinal(*_load_pre("vanilla20408", "wantedinfo"),
                                  "wantedinfo", count_width=width)
    ks, offs = parse_pabgh_index(header, "wantedinfo", body=body)
    assert offs.count_width == width and len(offs) == 35 and ks == 2
    assert table_header_order(body, offs, ks) == KEY_ORDINAL


def test_a_header_two_framings_read_whole_needs_the_body():
    """keymap's one-record header reads whole both as u16 count + 4-byte
    key and as u8 count + 5-byte key. Without the body that is refused,
    as an ambiguous pre-2.06 index is; the body settles it."""
    body, header = _load206("keymap")
    assert parse_pabgh_index(header, "keymap") == (0, {})
    assert parse_key_ordinal_index(header) is None
    ks, offs = parse_pabgh_index(header, "keymap", body=body)
    assert (offs.count_width, ks, len(offs)) == (2, 4, 1)


@pytest.mark.parametrize("table", sorted(set(_TABLES_206) - {"keymap"}))
def test_the_header_alone_settles_the_other_tables(table):
    body, header = _load206(table)
    assert parse_pabgh_index(header, table) == parse_pabgh_index(
        header, table, body=body)


def test_the_converter_is_2_06s_own_framing():
    """2.04.08's vehicleinfo, framed by ``to_key_ordinal``, is 2.06's
    vehicleinfo byte for byte. wantedinfo's body is too; its header
    differs only in the 35 names 2.06 filled in."""
    got = to_key_ordinal(*_load_pre("vanilla20408", "vehicleinfo"),
                         "vehicleinfo")
    assert got == _load206("vehicleinfo")
    body, header = to_key_ordinal(*_load_pre("vanilla20408", "wantedinfo"),
                                  "wantedinfo")
    real_body, real_header = _load206("wantedinfo")
    assert body == real_body
    # With every name empty, more than one framing reads the header whole.
    assert parse_pabgh_index(header, "wantedinfo") == (0, {})
    _ks, mine = parse_pabgh_index(header, "wantedinfo", body=body)
    _ks, real = parse_pabgh_index(real_header, "wantedinfo")
    assert dict(mine) == dict(real)
    assert set(mine.names().values()) == {""}
    assert all(real.names().values())


# ── what is not a 2.06 table ─────────────────────────────────────────────

@pytest.mark.parametrize("build,table", _PRE_206)
def test_no_pre_2_06_header_reads_as_a_2_06_one(build, table):
    _body, header = _load_pre(build, table)
    assert not looks_key_ordinal(header)


def test_a_header_with_a_byte_left_over_is_not_2_06():
    _body, header = _load206("wantedinfo")
    assert not looks_key_ordinal(header + b"\x00")


def test_offsets_with_a_gap_are_not_2_06():
    _body, header = _load206("gamestartinfo")
    _ks, offs = parse_pabgh_index(header, "gamestartinfo")
    (e,) = offs.entries
    bad = bytearray(header)
    # the only record now starts one byte in: offsets don't tile from 0
    struct.pack_into("<I", bad, len(bad) - 8, e.offset + 1)
    assert not looks_key_ordinal(bytes(bad))


def _header206(entries, count_width=2, key_size=2) -> bytes:
    """A 2.06 header for ``[(key, name, offset, size)]``, built here."""
    out = len(entries).to_bytes(count_width, "little")
    for key, name, off, size in entries:
        out += (key.to_bytes(key_size, "little") + struct.pack("<I", len(name))
                + name + struct.pack("<II", off, size))
    return out


def test_a_header_that_repeats_a_key_is_not_2_06():
    good = _header206([(7, b"Alpha", 0, 10), (8, b"Beta", 10, 10)])
    assert looks_key_ordinal(good)
    assert not looks_key_ordinal(
        _header206([(7, b"Alpha", 0, 10), (7, b"Beta", 10, 10)]))


def test_a_record_too_small_for_its_key_and_u32_is_not_2_06():
    """A 2-byte key and the u32 after it take 6 bytes; a 5-byte record
    can't hold them."""
    assert looks_key_ordinal(_header206([(7, b"Alpha", 0, 6)]))
    assert not looks_key_ordinal(_header206([(7, b"Alpha", 0, 5)]))


@pytest.mark.parametrize("damage", ["short", "long", "key"])
def test_a_body_that_disagrees_with_its_header_has_no_order(damage):
    body, header = _load206("wantedinfo")
    ks, offs = parse_pabgh_index(header, "wantedinfo")
    bad = {"short": body[:-1], "long": body + b"\x00",
           "key": bytes([body[0] ^ 1]) + body[1:]}[damage]
    assert table_header_order(bad, offs, ks) is None
    # With the body the index isn't made at all.
    assert parse_pabgh_index(header, "wantedinfo", body=bad) == (0, {})
    # Nothing reads it as a table, and nothing writes it.
    assert parse_records("wantedinfo", bad, header) == {}
    assert parse_records_display("wantedinfo", bad, header) == {}
    assert BL.schema_for_bytes("wantedinfo", bad, header) is None
    assert writer_refusal(bad, header, "wantedinfo") == key_ordinal_refusal(
        "wantedinfo.pabgb")


def test_the_readers_backstop_a_caller_that_leaves_the_body_out(monkeypatch):
    """Every reader passes ``body=`` to parse_pabgh_index, which then
    makes no index for a body that disagrees, so the readers' own check
    is a backstop. Here the index is made from the header alone, as a
    caller that left the body out would get it, and each reader still
    reads nothing from the disagreeing body."""
    import cdumm.engine.schema_verify as SV
    import cdumm.semantic.parser as P
    real = P.parse_pabgh_index

    def header_only(header, table="", body=None):
        return real(header, table)

    monkeypatch.setattr(P, "parse_pabgh_index", header_only)
    monkeypatch.setattr(SV, "parse_pabgh_index", header_only)

    body, header = _load206("wantedinfo")
    bad = bytes([body[0] ^ 1]) + body[1:]
    assert parse_records("wantedinfo", body, header)
    assert parse_records("wantedinfo", bad, header) == {}
    assert parse_records_display("wantedinfo", bad, header) == {}
    assert SV._framed_index("wantedinfo", bad, header)[1:] == ({}, None)

    sb, sh = _copy(load_vanilla113, "statusinfo")
    assert parse_stat_names(sb, sh)
    assert parse_stat_names(bytes([sb[0] ^ 1]) + sb[1:], sh) == {}


def test_the_order_is_read_off_the_index_not_the_offsets():
    """The same offsets in a plain dict never read as 2.06: the KEY_ORDINAL
    verdict needs the sizes the header gave, which only the index has."""
    body, header = _load206("wantedinfo")
    ks, offs = parse_pabgh_index(header, "wantedinfo")
    assert table_header_order(body, dict(offs), ks) != KEY_ORDINAL
    assert table_header_order(body, offs, ks + 1) is None


# ── payloads ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("table", sorted(_TABLES_206))
def test_every_payload_starts_after_the_key_and_the_u32(table):
    body, header = _load206(table)
    ks, offs = parse_pabgh_index(header, table, body=body)
    ordinals = []
    for i, e in enumerate(offs.entries):
        assert header_end(body, e.offset, ks, KEY_ORDINAL) == e.offset + ks + 4
        assert read_header(body, e.offset, ks, KEY_ORDINAL) == (
            e.key, b"", e.offset + ks + 4)
        assert _payload_offset(body, e.offset, ks, no_null_skip=True,
                               header_order=KEY_ORDINAL) == e.offset + ks + 4
        ordinals.append(struct.unpack_from("<I", body, e.offset + ks)[0] == i)
    assert all(ordinals)    # on base tables the u32 is the position


@pytest.mark.parametrize("build,table", _PRE_206)
def test_a_2_06_copy_reads_the_same_records(build, table):
    """Every committed pre-2.06 fixture, framed the 2.06 way: the same
    keys, names, ids and field values, payload for payload."""
    body, header = _load_pre(build, table)
    ks, offs = parse_pabgh_index(header, table)
    order = table_header_order(body, offs, ks)
    assert order in (KEY_FIRST, NAME_FIRST)
    cb, ch = to_key_ordinal(body, header, table)
    cks, coffs = parse_pabgh_index(ch, table, body=cb)
    assert cks == ks and set(coffs) == set(offs)
    assert table_header_order(cb, coffs, cks) == KEY_ORDINAL
    names = coffs.names()
    end_of = _ends(offs, len(body))
    for e in coffs.entries:
        off = offs[e.key]
        end = end_of[off]
        eid, name, ps = _parse_entry_header(body[off:end], 0, ks, order)
        ceid, cname, cps = _parse_entry_header(
            cb[e.offset:e.offset + e.size], 0, cks, KEY_ORDINAL)
        assert (ceid, cname) == (eid, "")
        assert names[e.key] == name
        assert cb[e.offset + cps:e.offset + e.size] == body[off + ps:end]
    assert parse_records(table, cb, ch) == parse_records(table, body, header)


# ── layouts: 2.06's own first, 2.04.08's only by tiling ──────────────────

@pytest.mark.parametrize("table", sorted(_TABLES_206))
def test_a_2_06_table_gets_the_2_06_layout_with_nothing_verified(table):
    """The 2.04.08 layout tiles 7 of these too (``_TILED_206``); the 2.06
    one comes first (test_build_layouts_206.py)."""
    body, header = _load206(table)
    s = BL.schema_for_bytes(table, body, header)
    assert s is not None and s.build == "2.06"
    assert s.verified_fields == frozenset()
    assert schema_for_table(table, body, header) is s
    assert BL.reads_key_ordinal(table, body, header)
    assert not BL.reads_name_first(table, body, header)
    fit = layout_fit(table, body, header)
    assert fit.exact == fit.checked > 0


@pytest.mark.parametrize("table", _TILED_206)
def test_the_2_04_08_layout_still_tiles_these_2_06_tables(table):
    body, header = _load206(table)
    ks, offs = parse_pabgh_index(header, table, body=body)
    (b,) = [b for b in BL.builds() if b.build == "2.04.08"]
    assert BL.tiles(b.schema(table, pinned=False), body, offs, ks, KEY_ORDINAL)


def _grown(table: str) -> tuple[bytes, bytes]:
    """A real 2.06 table with one byte added to its last record, header
    and all: still framed the 2.06 way, but no longer tiled by its layout,
    as a later patch that grows a record would leave it."""
    body, header = _load206(table)
    ks, offs = parse_pabgh_index(header, table, body=body)
    out = bytearray(len(offs).to_bytes(offs.count_width, "little"))
    names = {e.key: e.name for e in offs.entries}
    for e in offs.entries:
        size = e.size + (1 if e is offs.entries[-1] else 0)
        out += (e.key.to_bytes(ks, "little") + struct.pack("<I", len(names[e.key]))
                + names[e.key] + struct.pack("<II", e.offset, size))
    return body + b"\x00", bytes(out)


def test_a_2_06_table_its_layout_doesnt_tile_gets_none():
    body, header = _load206("equipslotinfo")
    assert BL.reads_key_ordinal("equipslotinfo", body, header)
    ks, offs = parse_pabgh_index(header, "equipslotinfo", body=body)
    (b,) = [b for b in BL.builds() if b.build == "2.04.08"]
    assert not BL.tiles(b.schema("equipslotinfo", pinned=False), body, offs,
                        ks, KEY_ORDINAL)
    assert BL.schema_for_bytes("equipslotinfo", body, header).build == "2.06"
    body, header = _grown("wantedinfo")
    assert BL.reads_key_ordinal("wantedinfo", body, header)
    assert BL.schema_for_bytes("wantedinfo", body, header) is None
    assert schema_for_table("wantedinfo", body, header).build is None


def test_a_2_06_copy_of_a_proven_table_is_not_its_pinned_bytes():
    """Converted to 2.06, a 2.04.08 fixture tiles, and keeps none of the
    verified fields its own bytes have."""
    body, header = _load_pre("vanilla20408", "wantedinfo")
    assert BL.schema_for_bytes("wantedinfo", body, header).verified_fields
    cb, ch = to_key_ordinal(body, header, "wantedinfo")
    s = BL.schema_for_bytes("wantedinfo", cb, ch)
    # Not 2.06's bytes either, so the 2.06 layout fits it by tiling.
    assert s.build == "2.06" and s.verified_fields == frozenset()


@pytest.mark.parametrize("table", sorted(
    p.name.split(".")[0]
    for p in (_FIXTURES / "vanilla20408").glob("*.pabgb.zlib")))
def test_every_2_04_08_fixture_framed_the_2_06_way_tiles_and_decodes_alike(
        table):
    """The 2.06 layout where 2.06 kept the records, else 2.04.08's by
    tiling: the 2.06 layout tiles none of the 12 that changed."""
    body, header = _load_pre("vanilla20408", table)
    cb, ch = to_key_ordinal(body, header, table)
    s = BL.schema_for_bytes(table, cb, ch)
    assert s is not None
    assert s.build == ("2.06" if table in _SAME_IN_206 else "2.04.08")
    assert s.verified_fields == frozenset()
    assert parse_records_display(table, cb, ch) == parse_records_display(
        table, body, header)


def test_wantedinfo_on_2_06_shows_its_prices_and_names():
    body, header = _load206("wantedinfo")
    recs = parse_records_display("wantedinfo", body, header)
    assert len(recs) == 35
    assert {r["_increasePrice"] for r in recs.values()} == {
        30, 50, 100, 500, 1500}
    assert recs[262]["_name"] == "Wanted_Murder_1"
    assert all(r["_name"] for r in recs.values())


# ── the Game Data grid ───────────────────────────────────────────────────

def _grid():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from cdumm.gui.pages import game_data_page
    return game_data_page


def test_the_grid_uses_the_layout_where_it_tiles_and_offers_no_edits():
    gdp = _grid()
    body, header = _load206("wantedinfo")
    schema, no_layout = gdp._grid_schema("wantedinfo", body, header)
    assert schema.build == "2.06" and not no_layout
    recs = parse_records_display("wantedinfo", body, header)
    cols, _rows, _total, _h = gdp._shape_records(recs, schema)
    assert gdp.GameDataPage._editable_columns(None, cols, schema) == {}


def test_a_2_06_table_no_layout_fits_is_flagged_and_unverified():
    """The pre-2.04 columns, none verified, nothing editable, and the flag
    the page turns into its "no layout fits" note; the names still come
    from the 2.06 header."""
    gdp = _grid()
    body, header = _grown("wantedinfo")
    schema, no_layout = gdp._grid_schema("wantedinfo", body, header)
    assert no_layout and schema.build is None
    assert schema.verified_fields == frozenset()
    recs = parse_records_display("wantedinfo", body, header)
    assert recs[262]["_name"] == "Wanted_Murder_1"
    cols, rows, total, _h = gdp._shape_records(recs, schema)
    assert total == 35
    assert {r[cols.index("_increasePrice")] for r in rows} == {"(unverified)"}
    assert gdp.GameDataPage._editable_columns(None, cols, schema) == {}


def test_a_misframed_2_06_table_is_no_grid_at_all():
    """A body that doesn't agree with its 2.06 header decodes no records,
    so the grid shows the raw view, not rows framed the old way."""
    body, header = _load206("wantedinfo")
    assert parse_records_display("wantedinfo", body[:-1], header) == {}


# ── the other readers ────────────────────────────────────────────────────

def test_statusgroupinfo_parses_every_2_06_record():
    body, header = _load206("statusgroupinfo")
    ks, offs = parse_pabgh_index(header, "statusgroupinfo", body=body)
    order = table_header_order(body, offs, ks)
    assert order == KEY_ORDINAL
    got = [parse_record_full(body, e.offset, e.offset + e.size, order)
           for e in offs.entries]
    assert all(g is not None for g in got) and len(got) == 9


def test_storeinfo_reads_the_key_and_payload_of_a_2_06_entry():
    body, header = _load_pre("vanilla_b25116796", "storeinfo")
    cb, ch = to_key_ordinal(body, header, "storeinfo")
    _ks, offs = parse_pabgh_index(header, "storeinfo")
    _cks, coffs = parse_pabgh_index(ch, "storeinfo", body=cb)
    end_of = _ends(offs, len(body))
    for e in coffs.entries:
        off = offs[e.key]
        assert _entry_key(cb, e.offset, KEY_ORDINAL) == e.key
        assert (cb[_entry_payload(cb, e.offset, KEY_ORDINAL):
                   e.offset + e.size]
                == body[_entry_payload(body, off):end_of[off]])


def test_stat_names_come_from_the_2_06_header():
    body, header = load_vanilla113("statusinfo.pabgb"), load_vanilla113(
        "statusinfo.pabgh")
    cb, ch = to_key_ordinal(body, header, "statusinfo")
    assert parse_stat_names(cb, ch) == parse_stat_names(body, header)


# ── writers: every one refuses a 2.06 table ──────────────────────────────

def _copy(load, table: str) -> tuple[bytes, bytes]:
    return to_key_ordinal(load(f"{table}.pabgb"), load(f"{table}.pabgh"),
                          table)


def _intent(entry, key, field, new, op="set"):
    return Format3Intent(entry=entry, key=key, field=field, op=op, new=new)


def _why(table: str) -> str:
    return key_ordinal_refusal(f"{table}.pabgb")


def test_the_refusal_names_the_table_and_the_game_version():
    why = _why("storeinfo")
    assert why.startswith("storeinfo.pabgb: ")
    assert "this game version isn't supported" in why
    assert "nothing was written" in why


@pytest.mark.parametrize("table", sorted(_TABLES_206))
def test_writer_refusal_refuses_every_2_06_fixture(table):
    body, header = _load206(table)
    assert writer_refusal(body, header, table) == _why(table)
    assert is_name_first(body, header, table) is False


def test_writer_refusal_leaves_older_tables_as_they_were():
    body, header = _load_pre("vanilla113", "inventory")
    assert writer_refusal(body, header, "inventory") is None
    body, header = _load_pre("vanilla20408", "inventory")
    assert writer_refusal(body, header, "inventory") == (
        "inventory.pabgb: game 2.04 isn't supported for this table yet (its "
        "records open name first), so nothing was written")


def test_inventory():
    body, header = _copy(load_vanilla113, "inventory")
    intents = [_intent("CampWareHouse", 0, "default_slot_count", 1000)]
    assert build_inventory_changes(body, header, intents) == (
        [], [(intents[0], _why("inventory"))])


def test_characterinfo():
    body, header = _copy(load_vanilla113, "characterinfo")
    refusals: list[str] = []
    assert build_characterinfo_changes(
        body, header, [("Kliff", 1, "lookup_25", 3511542393)],
        refusals_out=refusals) == []
    assert refusals == [_why("characterinfo")]


def test_iteminfo(caplog):
    body, header = _copy(load_vanilla110, "iteminfo")
    with caplog.at_level(logging.WARNING):
        assert build_iteminfo_intent_change(
            body, [_intent("", 2200, "max_stack_count", 4321)],
            vanilla_header=header) is None
    assert _why("iteminfo") in caplog.text


def test_storeinfo():
    body, header = _copy(load_vanilla_b25116796, "storeinfo")
    with pytest.raises(StoreinfoWriteRefused) as refused:
        build_storeinfo_changes(
            body, header, [_intent("", 3101, "stock_data_list[0].raw_c", 999)])
    assert str(refused.value) == _why("storeinfo")


def test_stringinfo(caplog):
    vb, vh = load_vanilla110("stringinfo.pabgb"), load_vanilla110(
        "stringinfo.pabgh")
    key = sorted(parse_pabgh(vh), key=lambda kv: kv[1])[10][0]
    body, header = to_key_ordinal(vb, vh, "stringinfo")
    with caplog.at_level(logging.WARNING):
        assert build_stringinfo_changes(
            body, header, [("", key, "buffer", "marker")]) == ([], None)
    assert _why("stringinfo") in caplog.text


def test_interactioninfo():
    body, header = _copy(load_vanilla115, "interactioninfo")
    intents = [_intent("", 1000004, "interaction_pivot_list[0].raw_a",
                       1084227584)]
    assert build_interactioninfo_changes(body, header, intents) == (
        [], [(intents[0], _why("interactioninfo"))])


def test_statusgroupinfo_on_the_real_2_06_table():
    body, header = _load206("statusgroupinfo")
    intents = [_intent("StatOnActivateByItem", 1000006, "status_info_list[3]",
                       1000011)]
    assert build_statusgroupinfo_changes(body, header, intents) == (
        [], [(intents[0], _why("statusgroupinfo"))])


def test_knowledgeinfo():
    body, header = _copy(load_vanilla115, "knowledgeinfo")
    intents = [_intent("", 1000092, "is_default", 1)]
    assert build_knowledgeinfo_changes(body, header, intents) == (
        [], [(intents[0], _why("knowledgeinfo"))])


def test_statusinfo():
    body, header = _copy(load_vanilla113, "statusinfo")
    intents = [_intent("MoveSpeedRate", 1000011, "stat_level_data[1]",
                       2_500_000_000)]
    assert build_statusinfo_changes(body, header, intents) == (
        [], [(intents[0], _why("statusinfo"))])


def test_npcinfo():
    body, header = _copy(load_vanilla_b24994088, "npcinfo")
    intents = [SimpleNamespace(
        key=1000221, entry="", field="dye_color_group_data_list",
        op="array_append",
        new={"dye_color_group_key": 3693560950, "dye_target_key": 0})]
    with pytest.raises(NpcinfoWriteRefused) as refused:
        build_npcinfo_changes(body, header, intents)
    assert str(refused.value) == _why("npcinfo")


def test_dyecolorgroupinfo():
    body, header = _copy(load_vanilla_b24994088, "dyecolorgroupinfo")
    intents = [SimpleNamespace(
        key=1586656, entry="", field="dye_color_data_list", op="array_append",
        new={"raw_color": 4278255513, "texture_lookup": 1008648})]
    with pytest.raises(DyecolorgroupinfoWriteRefused) as refused:
        build_dyecolorgroupinfo_changes(body, header, intents)
    assert str(refused.value) == _why("dyecolorgroupinfo")


def test_equipslotinfo_on_the_real_2_06_table():
    body, header = _load206("equipslotinfo")
    intents = [_intent("", 1, "entries[0].etl_hashes",
                       [1584411264, 2594511993, 2327795645, 1187101662])]
    with pytest.raises(EquipslotWriteRefused) as refused:
        build_equipslotinfo_changes(body, header, intents)
    assert str(refused.value) == _why("equipslotinfo")


def test_skill(caplog):
    vb, vh = load_vanilla113("skill.pabgb"), load_vanilla113("skill.pabgh")
    parser = _get_parser()
    if parser is None:
        pytest.skip("skill parser not loadable")
    skill = next(e for e in parser.parse_all(vh, vb)
                 if e.get("_useResourceStatList"))
    cost = skill["_useResourceStatList"][0]["value"]
    intents = [_intent(skill.get("name", ""), skill["key"],
                       "use_resource_stat_list[0].d",
                       (cost + 1) & (2 ** 64 - 1))]
    body, header = to_key_ordinal(vb, vh, "skill")
    with caplog.at_level(logging.WARNING):
        assert build_skill_intent_change(body, header, intents) is None
    assert _why("skill") in caplog.text


def test_dropset_through_the_format3_path(caplog):
    body, header = _copy(load_vanilla113, "dropsetinfo")
    mod = _FIXTURES / "format3" / "dropsetinfo_5x_drops.json"
    _target, intents = parse_format3_mod(mod)
    supported = validate_intents("dropsetinfo.pabgb", intents).supported[:5]
    with caplog.at_level(logging.WARNING):
        assert _intents_to_v2_changes(
            "dropsetinfo.pabgb", body, header, supported) == []
    assert _why("dropsetinfo") in caplog.text


@pytest.mark.parametrize("op", ["apply", "clone", "delete"])
def test_the_format3_byte_writers_refuse_too(op, caplog):
    """These rebuild records key first and had no order check: before
    this change a 2.06 header gave them no usable index, and now it does,
    so they are refused here instead."""
    body, header = _load206("vehicleinfo")
    _ks, offs = parse_pabgh_index(header, "vehicleinfo")
    key = next(iter(offs))
    with caplog.at_level(logging.WARNING):
        if op == "apply":
            assert apply_intents_to_pabgb_bytes(
                "vehicleinfo", body, header,
                [_intent("", key, "_vehicleType", 1)]) == body
        elif op == "clone":
            assert apply_clone_to_pabgb_bytes(
                "vehicleinfo", body, header,
                {"source_key": key, "new_key": 60000}) is None
        else:
            assert apply_delete_to_pabgb_bytes(
                "vehicleinfo", body, header, key) is None
    assert _why("vehicleinfo") in caplog.text


def _unique_window(body: bytes, start: int, end: int, width=4) -> bytes:
    for p in range(start, end - width + 1):
        w = body[p:p + width]
        if body[start:end].count(w) == 1:
            return w
    raise AssertionError("no unique window")


def test_the_raw_record_route_refuses(caplog):
    """Format 3's raw-record replacement (``old`` + ``new`` hex) on a
    table with no schema: its rel_offset is measured from a key-first
    name, which a 2.06 record doesn't have."""
    body, header = _load206("vehicleinfo")
    ks, offs = parse_pabgh_index(header, "vehicleinfo")
    e = offs.entries[0]
    old = _unique_window(body, e.offset + ks + 4, e.offset + e.size)
    new = bytes(b ^ 0xFF for b in old)
    intents = [Format3Intent(entry="", key=e.key, field="_buff_data_raw",
                             op="set", old=old.hex(), new=new.hex())]
    with caplog.at_level(logging.WARNING):
        assert _intents_to_v2_changes(
            "synth206noschema.pabgb", body, header, intents) == []
    assert _why("synth206noschema") in caplog.text


def test_the_buffinfo_route_refuses(caplog):
    from cdumm.engine.format3_apply import _buffinfo_intents_to_changes
    body, header = to_key_ordinal(*_load_pre("vanilla20408", "buffinfo"),
                                  "buffinfo")
    _ks, offs = parse_pabgh_index(header, "buffinfo", body=body)
    assert isinstance(offs, KeyOrdinalIndex)
    with caplog.at_level(logging.WARNING):
        assert _buffinfo_intents_to_changes(
            body, header, [_intent("", next(iter(offs)), "_minLevel", 2)]) == []
    assert _why("buffinfo") in caplog.text


def test_the_semantic_merge_serializer_refuses(caplog):
    from cdumm.semantic.changeset import TableChangeset
    from cdumm.semantic.engine import SemanticEngine
    body, header = _load206("wantedinfo")
    with caplog.at_level(logging.WARNING):
        assert SemanticEngine().build_merged_body(
            "wantedinfo", body, header, TableChangeset("wantedinfo")) is None
    assert _why("wantedinfo") in caplog.text


def test_the_json_patch_indexes_refuse(caplog):
    """v2 JSON patches: the name index (Import, mount and convert all
    build it through ``_build_name_offsets_for_v2``) and convert's
    record-offset map. A 2.06 record has no name to anchor on."""
    from cdumm.engine.json_patch_handler import (
        _build_name_offsets_for_v2,
        _record_offsets_for_v2,
    )
    game_file = "gamedata/binary__/client/bin/wantedinfo.pabgb"
    body, header = _load206("wantedinfo")
    with caplog.at_level(logging.WARNING):
        assert _build_name_offsets_for_v2(
            game_file, body, header, key_size=2) is None
        assert _record_offsets_for_v2(game_file, header) == (2, {})
    assert caplog.text.count(_why("wantedinfo")) == 2
    # An older table gets what it always got.
    from cdumm.engine.json_patch_handler import _build_name_offsets_generic
    game_file = "gamedata/binary__/client/bin/statusinfo.pabgb"
    ob, oh = _load_pre("vanilla113", "statusinfo")
    ks, offs = parse_pabgh_index(oh, "statusinfo")
    assert _record_offsets_for_v2(game_file, oh) == (ks, offs)
    names = _build_name_offsets_for_v2(game_file, ob, oh, key_size=ks)
    assert names and names == _build_name_offsets_generic(ob, oh, key_size=ks)


# ── the post-update canary ───────────────────────────────────────────────

def _canary(serve: dict[str, bytes]):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "post_update_check",
        Path(__file__).resolve().parents[1] / "scripts" / "post_update_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def load(_game_dir, name):
        if name not in serve:
            raise FileNotFoundError(name)
        return serve[name]
    mod._load = load
    return mod


def _serve_206() -> dict[str, bytes]:
    out = {}
    for t in _TABLES_206:
        out[f"{t}.pabgb"], out[f"{t}.pabgh"] = _load206(t)
    return out


def test_the_canary_counts_2_06_tables_on_their_own_line():
    ok, detail = _canary(_serve_206()).check_build_layouts(Path("unused"))
    assert ok, detail
    assert ("8 of 8 2.06-framed get the 2.06 layout (8 byte-identical to its "
            "own, 0 by tiling; 0 fit only an older layout, 0 no layout)") in (
        detail)
    assert "0 key-first (pre-2.04)" in detail
    assert "0 framed in a way nothing recognises" in detail


def test_2_04_08_records_framed_the_2_06_way_fail_the_canary():
    """Every one gets a layout, but 12 only 2.04.08's: on a real 2.06
    install that is the 2.06 layout no longer fitting, which the check
    exists to catch."""
    serve = {}
    for p in (_FIXTURES / "vanilla20408").glob("*.pabgb.zlib"):
        t = p.name.split(".")[0]
        serve[f"{t}.pabgb"], serve[f"{t}.pabgh"] = to_key_ordinal(
            *_load_pre("vanilla20408", t), t)
    ok, detail = _canary(serve).check_build_layouts(Path("unused"))
    assert not ok, detail
    # 135 tables in 2.06 + the six new in 2.07 + detectdetailinfo (present in
    # the 2.04.08 fixture set); frameeventattrgroupinfo was retired in 2.06 and is excluded from
    # MISSING on KEY_ORDINAL installs.
    assert detail.startswith("142 tables: 0 byte-identical"), detail
    # 4 of the 9 convert to 2.06's own bytes (vehicleinfo among them), so
    # they match the 2.06 pins.
    assert ("9 of 21 2.06-framed get the 2.06 layout (4 byte-identical to "
            "its own, 5 by tiling; 12 fit only an older layout, 0 no "
            "layout)") in detail
    assert "LOST 2.06: buffinfo, conditioninfo" in detail


def test_a_framing_nothing_recognises_fails_the_canary():
    """It used to be counted key-first, and the check passed."""
    serve = _serve_206()
    serve["wantedinfo.pabgh"] = b"\x05\x00" + b"\xff" * 7
    ok, detail = _canary(serve).check_build_layouts(Path("unused"))
    assert not ok
    assert "1 framed in a way nothing recognises" in detail
    assert "UNRECOGNISED: wantedinfo" in detail


def test_the_canary_reads_2_06_statusgroupinfo():
    ok, detail = _canary({}).check_statusgroupinfo(*_load206("statusgroupinfo"))
    assert ok, detail
    assert detail.startswith("9/9 records parse")
