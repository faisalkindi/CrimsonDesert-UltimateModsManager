"""The quick reader of single fields against the codec it stands in for."""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.engine.skill_tree import _Rows
from cdumm.engine.table_values import reader
from cdumm.semantic import pabgb_types
from cdumm.semantic.table_frame import Frame206, IndexEntry, build_header_206
from tests.test_save_editor_real import cat, needs_game  # noqa: F401

pytestmark = pytest.mark.save_editor

FIELDS = [
    ("_n", "u32"), ("_raw", "[u8;3]"), ("_text", "CString"),
    ("_maybe", "COptional<u16>"), ("_many", "CArray<u32>"),
    ("_names", "CArray<CString>"), ("_two", "[u16;2]"),
    ("_flat", "test/flat"), ("_flats", "CArray<test/flat>"),
    ("_mixed", "CArray<test/mixed>"), ("_kind", "CArray<test/kind>"),
    ("_loc", "LocalizableString"), ("_f", "f32"), ("_last", "i64")]


def s(raw: bytes) -> bytes:
    return struct.pack("<I", len(raw)) + raw


def flat(a: int, b: float) -> bytes:
    return struct.pack("<hf", a, b) + b"\x01\x02"


#: one of another kind holds one of its own kind
KINDS = [b"\0", b"\1" + b"\7" + flat(-3, 2.5),
         b"\1" + b"\x08" + flat(9, -1.0),
         b"\2" + b"\x09" + b"\1" + b"\x05" + flat(1, 0.5)]
LOC = b"\1" + bytes(range(8)) + s(b"a name")


def record(n: int) -> bytes:
    some = [flat(i, i / 2) for i in range(n)]
    return b"".join((
        struct.pack("<I", n), b"abc", s(b"x" * n),
        b"\1\x05\0" if n % 2 else b"\0",
        struct.pack(f"<{n + 1}I", n, *range(n)),
        struct.pack("<I", n), *(s(b"y" * i) for i in range(n)),
        struct.pack("<2H", n, 7), flat(-n, 1.5),
        struct.pack("<I", n), *some,
        struct.pack("<I", n), *(s(b"z") + f + b"\x04" for f in some),
        struct.pack("<I", len(KINDS[1:]) if n else 0),
        *(KINDS[1:] if n else ()), LOC,
        struct.pack("<fq", n + .25, -n)))


@pytest.fixture
def table(monkeypatch) -> C.Table:
    monkeypatch.setitem(pabgb_types.SUBSTRUCT_DEFS, "test/flat", [
        ("a", "i16"), ("b", "f32"), ("c", "[u8;2]")])
    monkeypatch.setitem(pabgb_types.SUBSTRUCT_DEFS, "test/mixed", [
        ("name", "CString"), ("flat", "test/flat"), ("end", "u8")])
    monkeypatch.setitem(pabgb_types.TAGGED_VARIANT_DEFS, "test/kind", {
        "discriminator": "u8", "fixed_prefix": [("pre", "u8")],
        "variants": {1: "test/flat", 2: "test/kind"}})
    body, entries = bytearray(), []
    for n in range(5):
        raw = struct.pack("<2I", 100 + n, n) + record(n)
        entries.append(IndexEntry(100 + n, b"r%d" % n, len(body), len(raw)))
        body += raw
    return C.frame_table(bytes(body), build_header_206(
        Frame206(2, 4, tuple(entries))), FIELDS, 4)


def the_codecs(table: C.Table, rec: C.Record, wanted: list[int]) -> list:
    return [n if n is None else C.to_py(n)
            for n in table.vanilla_fields(rec, wanted)]


def test_every_field_is_what_the_codec_gives(table):
    every = [*range(len(FIELDS))]
    whole = reader(table, every)
    for rec in table.records:
        assert None not in whole(rec)
        assert whole(rec) == the_codecs(table, rec, every)
        for i in every:
            for wanted in ([i], [every[-1], i], [i, 0]):
                assert reader(table, wanted)(rec) == the_codecs(
                    table, rec, wanted)
    assert reader(table, [])(table.records[0]) == []
    assert table.decoded == 0


@pytest.mark.parametrize("cut", [1, 9, 20, 40, 77, 120])
def test_what_cant_be_read_is_none_and_all_after_it(table, cut):
    """The record ends too early, wherever that is."""
    rec = table.records[4]
    at, size = rec.span
    rec.span = at, size - cut
    every = [*range(len(FIELDS))]
    got = reader(table, every)(rec)
    assert got[-1] is None and got[0] == 4
    assert got == the_codecs(table, rec, every)
    for i in every:
        assert reader(table, [i])(rec) == [got[i]]


def test_a_kind_nobody_knows(table):
    body = bytearray(table.body)
    at = body.index(KINDS[1], table.records[1].span[0])
    body[at] = 77
    table.body = bytes(body)
    got = reader(table, [8, 10, 13])(table.records[1])
    assert got == the_codecs(table, table.records[1], [8, 10, 13])
    assert got[0] and got[1:] == [None, None]


@needs_game
@pytest.mark.parametrize(("stem", "fields"), [
    ("conditioninfo", ["_gameCondition"]),
    ("missioninfo", ["_challengeEventList", "_parentQuest", "_uiDesc"]),
    ("knowledgeinfo", ["_knowledgeLevelDataList", "_isDefault"]),
    ("dropsetinfo", ["_list"]), ("storeinfo", ["_stockDataList"]),
    ("iteminfo", ["_inventoryChangeData"])])
def test_on_the_games_own_tables(cat, stem, fields):  # noqa: F811
    rows = _Rows(cat, stem)
    for table in filter(None, (rows.base, rows.dlc)):
        order = [n for n, _d in table.fields]
        wanted = [order.index(f) for f in fields if f in order]
        assert wanted
        read, some = reader(table, wanted), table.records[::7]
        for rec in some:
            got = read(rec)
            assert None not in got
            assert repr(got) == repr(the_codecs(table, rec, wanted))
