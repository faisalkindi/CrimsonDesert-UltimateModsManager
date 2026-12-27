"""Tables framed without decoding every record (``table_codec_206.frame_table``
and ``table_lazy_206``), without a game.

A lazy table decodes a record only when ``Table.tree`` is asked for it;
encoding it writes every other record back from its span, and
``number_kind`` reads one top-level field per record instead of whole
trees. The answers must equal those of a table decoded eagerly.
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.semantic.record_header import IndexEntry
from cdumm.semantic.table_frame import Frame206, build_header_206


def u8(v): return struct.pack("<B", v)
def u32(v): return struct.pack("<I", v)
def u64(v): return struct.pack("<Q", v)
def f32(v): return struct.pack("<f", v)
def cstr(s): return u32(len(s)) + s


FIELDS = [("_flag", "u8"), ("_s", "CString"), ("_f", "u32"),
          ("_l", "CArray<u32>"), ("_d", "u64")]


def _rec(flag, s, f, lst, d):
    return (u8(flag) + cstr(s) + f + u32(len(lst)) + b"".join(lst) + d)


ROWS = [
    (0, b"a", f32(1.5), [f32(250.0), f32(7.25)], u64(1)),
    (1, b"bbb", f32(-40.0), [u32(5)], u64(1 << 40)),
    (0, b"", u32(0), [f32(0.5)], u64(0)),
    (2, b"dd", f32(3.0), [], u64(9)),
]


def _table():
    body, entries = bytearray(), []
    for i, r in enumerate(ROWS):
        off = len(body)
        k = 100 + i
        body += u32(k) + u32(i) + _rec(*r)
        entries.append(IndexEntry(k, b"r%d" % i, off, len(body) - off))
    return bytes(body), build_header_206(Frame206(2, 4, tuple(entries)))


def test_an_untouched_lazy_table_encodes_to_its_own_bytes():
    body, header = _table()
    t = C.frame_table(body, header, FIELDS, 4, table="t")
    assert all(r.tree is None and not r.changed for r in t)
    assert C.encode_table(t) == (body, header)
    assert t.decoded == 0


def test_only_touched_records_are_decoded():
    body, header = _table()
    t = C.frame_table(body, header, FIELDS, 4)
    C.set_value(t.tree(101), "_s", "longer string")
    C.list_append(t.tree(101), "_l", u32(77))
    assert t.decoded == 1
    assert [r.tree is not None for r in t] == [False, True, False, False]
    nb, nh = C.encode_table(t)
    eager = C.decode_table(body, header, FIELDS, 4)
    C.set_value(eager.record(101).tree, "_s", "longer string")
    C.list_append(eager.record(101).tree, "_l", u32(77))
    assert (nb, nh) == C.encode_table(eager)
    back = C.decode_table(nb, nh, FIELDS, 4)
    assert C.get_value(back.record(101).tree, "_s") == b"longer string"
    assert C.get_value(back.record(101).tree, "_l") == [5, 77]


def test_record_lookup_is_by_key_and_follows_record_ops():
    body, header = _table()
    t = C.frame_table(body, header, FIELDS, 4)
    assert t.record(102).key == 102
    with pytest.raises(KeyError):
        t.record(999)
    t.clone_record(100, 500, "r500")
    assert t.record(500).key == 500 and t.has(500)
    t.delete_record(103)
    assert not t.has(103)
    nb, nh = C.encode_table(t)
    back = C.decode_table(nb, nh, FIELDS, 4)
    assert [r.key for r in back] == [100, 500, 101, 102]
    assert back.record(500).tree.encode() == back.record(100).tree.encode()


def test_number_kind_on_a_lazy_table_equals_the_eager_answer():
    body, header = _table()
    lazy = C.frame_table(body, header, FIELDS, 4)
    eager = C.decode_table(body, header, FIELDS, 4)
    for key, path in ((100, "_f"), (101, "_l[0]"), (100, "_d"),
                      (100, "_l[1]")):
        assert lazy.number_kind(key, path) == eager.number_kind(key, path)
    assert lazy.number_kind(100, "_f") == "float"
    assert lazy.number_kind(100, "_d") == "int"
    # Only the record asked about was decoded; the others were read one
    # field at a time.
    assert lazy.decoded == 2
    # A changed record still counts with its vanilla value.
    C.set_value(lazy.tree(102), "_f", 9)
    lazy._kinds.clear()
    assert lazy.number_kind(100, "_f") == "float"
    with pytest.raises(C.CodecError, match="floating-point"):
        lazy.set_value(100, "_f", 3)


def test_vanilla_field_reads_one_field_of_an_undecoded_record():
    body, header = _table()
    t = C.frame_table(body, header, FIELDS, 4)
    n = t.vanilla_field(t.record(101), 3)
    assert C.to_py(n) == [5]
    assert t.decoded == 0
    assert t.field_span(t.record(101), 1)[1] == 4 + 3


def test_several_fields_in_one_walk_are_the_same_ones():
    body, header = _table()
    t = C.frame_table(body, header, FIELDS, 4)
    for rec in t.records:
        for wanted in ([3], [3, 0], [1, 2, 3], []):
            assert [*map(C.to_py, t.vanilla_fields(rec, wanted))] == [
                C.to_py(t.vanilla_field(rec, i)) for i in wanted]
    assert t.decoded == 0
