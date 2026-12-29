"""The game 2.06+ record codec (``engine.table_codec_206``), without a game.

A small layout in the 2.07.json grammar is compiled by the real
``build_layouts._Compiler`` (under its own ``codectest/`` prefix), so the
descriptors are the ones the shipped layouts produce: fixed ints and
blobs, every ``str`` form, ``list``/``slist``/``plist``, ``opt``,
``optloc``, ``optinner``, ``nullflag``, ``union``, ``tagswitch``, a
3-byte ``tagswitchd`` (a trie of u8 variants), ``cond`` (a small
condition model in the same grammar), a self-recursive ``ref``, nested
plists and a ``refuse``. Records are built byte by byte here, decoded,
changed through the path API and checked by decoding the result again.

The committed game 2.06 fixtures are round-tripped under the shipped
2.06 layout too, and checked against ``pabgb_types.consume_bytes``.
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.semantic import build_layouts as BL
from cdumm.semantic import pabgb_types as PT
from cdumm.semantic.record_header import IndexEntry
from cdumm.semantic.table_frame import Frame206, build_header_206

from .fixture_loaders import load_vanilla_b26949954

PREFIX = "codectest"


def u8(v): return struct.pack("<B", v)
def u16(v): return struct.pack("<H", v)
def u32(v): return struct.pack("<I", v)
def u64(v): return struct.pack("<Q", v)
def cstr(s): return u32(len(s)) + s
def loc(cat, idx, s): return u8(cat) + u64(idx) + cstr(s)


LAYOUT = {
    "classes": {"Thing": [
        ["_isBlocked", ["fixed", 1]],
        ["_u16", ["fixed", 2]],
        ["_u32", ["fixed", 4]],
        ["_u64", ["fixed", 8]],
        ["_blob", ["fixed", 3]],
        ["_title", ["str", 0]],
        ["_loc", ["str", 9]],
        ["_keyed", ["str", 4]],
        ["_ids", ["list", 4]],
        ["_names", ["slist", 0]],
        ["_rows", ["plist", [["fixed", 2], ["str", 0], ["list", 1],
                             ["optinner", ["parts", [["fixed", 4],
                                                     ["list", 2]]]]]]],
        ["_opt", ["opt", 4]],
        ["_optloc", ["optloc"]],
        ["_null", ["nullflag", ["fixed", 4]]],
        ["_union", ["union", ["fixed", 1],
                    [[0, ["fixed", 4]], [1, ["str", 0]], [2, ["parts", []]]],
                    None]],
        ["_switch", ["tagswitch", 2, ["fixed", 1],
                     [[0, ["fixed", 2]], [513, ["list", 4]]]]],
        ["_trie", ["tagswitchd", 3, ["parts", []],
                   [[0, ["parts", []]], [65536, ["list", 4]]], ["fixed", 2]]],
        ["_cond", ["cond"]],
        ["_ref", ["ref", "sub_test"]],
        ["_nested", ["plist", [["plist", [["fixed", 1], ["list", 2]]]]]],
        ["_refused", ["optinner", ["refuse", "not modelled"]]],
        ["_name", ["fixed", 1]],
    ]},
    "readers": {"sub_test": ["parts", [["fixed", 4],
                                       ["optinner", ["ref", "sub_test"]]]]},
    "condition": {
        "logic": ["gate", [["node"], ["flag"]]],
        "logic_body": ["gate", [["node"], ["flag"]]],
        "node_types": {"0": ["pair"], "3": ["func"], "4": ["value"],
                       "6": ["take", 4]},
        "functions": {"0": {"reads": [["take", 1]], "tail": "target98"},
                      "7": {"reads": [], "special": "f286"}},
        "f286_widths": {"0": 4, "1": 0},
        "node4_values": {"0": [["take", 1]], "12": [["take", 4], ["cstr"]]},
        "caps": {},
    },
}

ROW0 = u16(1) + cstr(b"a") + u32(2) + b"\x01\x02" + u8(0)
ROW1 = (u16(2) + cstr(b"bb") + u32(0)
        + u8(1) + u32(9) + u32(1) + u16(3))
COND = (u8(1) + u8(0) + u8(6) + b"\xaa\xbb\xcc\xdd"
        + u8(3) + u16(0) + u8(5) + u8(0) + u8(1))
PARTS = [
    u8(0), u16(0x1234), u32(7), u64(1 << 40), b"abc",
    cstr(b"hello"), loc(1, 99, b"Loc"), u32(5) + cstr(b"k"),
    u32(2) + u32(10) + u32(11),
    u32(1) + cstr(b"n1"),
    u32(2) + ROW0 + ROW1,
    u8(1) + u32(44),
    u8(1) + loc(0, 1, b"x"),
    u8(0) + u32(3),
    u8(1) + u8(0x7f) + cstr(b"u"),
    u16(513) + u8(0x10) + u32(1) + u32(77),
    b"\x00\x00\x01" + u32(1) + u32(5),
    COND,
    u32(1) + u8(1) + u32(2) + u8(0),
    u32(1) + u32(2) + (u8(1) + u32(1) + u16(9)) + (u8(2) + u32(0)),
    u8(0),
    u8(4),
]
PAYLOAD = b"".join(PARTS)


@pytest.fixture(scope="module")
def fields():
    BL.builds()  # the shipped builds register first, as in the app
    comp = BL._Compiler(PREFIX, LAYOUT)
    out = comp.compile_classes()["Thing"]
    yield out
    for d in (PT.SUBSTRUCT_DEFS, PT.TAGGED_VARIANT_DEFS):
        for k in [k for k in d if k.startswith(PREFIX + "/")]:
            del d[k]
    C.clear_plan_cache()


def _again(fields, tree):
    """Encode, decode the bytes again, and check both encoders agree."""
    data = C.encode_record(tree)
    back = C.decode_record(fields, data)
    assert C.encode_record(back, fresh=True) == data
    return data, back


# ── decoding ────────────────────────────────────────────────────────────


def test_every_kind_round_trips_byte_exact(fields):
    tree = C.decode_record(fields, PAYLOAD)
    assert C.encode_record(tree) == PAYLOAD
    assert C.encode_record(tree, fresh=True) == PAYLOAD
    assert [n for n, _d in fields][-1] == "_name#2"
    assert tree.names == tuple(n for n, _d in fields)
    for (name, desc), part, node in zip(fields, PARTS, tree.children):
        assert node.desc == desc
        assert node.raw == part, name
        assert node.end - node.start == PT.consume_bytes(
            desc, PAYLOAD, node.start, len(PAYLOAD)), name


def test_the_tree_mirrors_the_layout(fields):
    t = C.decode_record(fields, PAYLOAD)
    kinds = {n: C.get(t, n).kind_name for n, _d in fields}
    assert kinds == {
        "_isBlocked": "int", "_u16": "int", "_u32": "int", "_u64": "int",
        "_blob": "bytes", "_title": "cstring", "_loc": "struct",
        "_keyed": "struct", "_ids": "list", "_names": "list",
        "_rows": "list", "_opt": "opt", "_optloc": "opt",
        "_null": "variant", "_union": "variant", "_switch": "variant",
        "_trie": "variant", "_cond": "struct", "_ref": "struct",
        "_nested": "list", "_refused": "opt", "_name#2": "int"}
    assert C.get_value(t, "_u16") == 0x1234
    assert C.get_value(t, "_u64") == 1 << 40
    assert C.get_value(t, "_blob") == b"abc"
    assert C.get(t, "_title").text == "hello"
    assert C.get_value(t, "_loc") == {"category": 1, "index": 99,
                                      "text": b"Loc"}
    assert C.get_value(t, "_keyed.m0") == 5
    assert C.get_value(t, "_keyed.m1") == b"k"
    assert C.get_value(t, "_ids") == [10, 11]
    assert C.get_value(t, "_ids[-1]") == 11
    assert C.get_value(t, "_names[0]") == b"n1"
    # plist members are unnamed in the layout: m0.., or #n by position
    assert C.get_value(t, "_rows[1].m1") == b"bb"
    assert C.get(t, "_rows[1].#1") is C.get(t, "_rows[1].m1")
    assert C.get_value(t, "_rows[0].m2") == [1, 2]
    assert C.get(t, "_rows[0].m3").names == ("flag",)
    assert C.get_value(t, "_rows[1].m3.value.m1[0]") == 3
    assert C.get_value(t, "_opt.value") == 44
    assert C.get_value(t, "_optloc.value.text") == b"x"
    assert C.get_value(t, "_null.tag") == 0
    assert C.get_value(t, "_null.value") == 3
    assert C.get_value(t, "_union") == {"tag": 1, "pre": 0x7f,
                                        "value": b"u"}
    assert C.get_value(t, "_switch.tag") == 513
    assert C.get_value(t, "_switch.value") == [77]
    assert C.get_value(t, "_trie.#0") == 0
    assert C.get_value(t, "_ref.v.m0") == 1
    assert C.get_value(t, "_ref.v.m1.value.v.m0") == 2
    assert C.get(t, "_ref.v.m1.value.v.m1").names == ("flag",)
    assert C.get_value(t, "_nested[0].m0[1].m1") == []
    assert C.get_value(t, "_name#2") == 4
    paths = dict(C.iter_paths(t))
    assert paths["_rows[1].m3.value.m1[0]"] is C.get(t, "_rows[1].m3.value.m1[0]")
    with pytest.raises(C.PathError):
        C.get(t, "_rows[2]")
    with pytest.raises(C.PathError):
        C.get(t, "_rows[0].m3.value")
    with pytest.raises(C.PathError):
        C.get(t, "_nope")


def test_the_condition_tree_decodes(fields):
    t = C.decode_record(fields, PAYLOAD)
    cond = C.get(t, "_cond")
    assert cond.raw == COND
    gate = C.get(t, "_cond.v")
    assert gate.kind_name == "variant" and C.get_value(gate, "tag") == 1
    node = C.get(gate, "value.m0")
    assert C.get_value(node, "tag") == 0          # a pair
    leaf, func = C.get(node, "value.m0"), C.get(node, "value.m1")
    assert C.get_value(leaf, "value") == 0xddccbbaa
    assert C.get_value(func, "value.tag") == 0    # function 0
    C.set_value(leaf, "value", 1)
    _data, back = _again(fields, t)
    assert C.get_value(back, "_cond.v.value.m0.value.m0.value") == 1


def test_bytes_that_dont_fit_are_refused(fields):
    with pytest.raises(C.DecodeError):
        C.decode_record(fields, PAYLOAD + b"\x00")
    with pytest.raises(C.DecodeError):
        C.decode_record(fields, PAYLOAD[:-1])
    # a refuse spec: present is a tag with no case
    bad = b"".join(PARTS[:-2]) + u8(1) + u8(0) + PARTS[-1]
    with pytest.raises(C.DecodeError, match="has no case"):
        C.decode_record(fields, bad)
    # a union tag the layout has no case for (no default)
    i = [n for n, _d in fields].index("_union")
    bad = b"".join(PARTS[:i] + [u8(9) + u8(0)] + PARTS[i + 1:])
    with pytest.raises(C.DecodeError):
        C.decode_record(fields, bad)


def test_an_opaque_descriptor_round_trips_unchanged(monkeypatch):
    # A descriptor the codec has no case for but consume_bytes walks.
    def consume(desc, body, off, end):
        return 3 if desc == "Mystery" else orig(desc, body, off, end)
    orig = PT.consume_bytes
    monkeypatch.setattr(PT, "consume_bytes", consume)
    t = C.decode_record([("a", "u8"), ("m", "Mystery"), ("z", "u8")],
                        b"\x01xyz\x02")
    assert C.get(t, "m").kind_name == "opaque"
    assert C.encode_record(t, fresh=True) == b"\x01xyz\x02"
    with pytest.raises(C.CodecError):
        C.set_value(t, "m", b"abc")


# ── changing values ─────────────────────────────────────────────────────


def test_setting_an_int_rewrites_only_its_bytes(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.set_value(t, "_u32", 0xdeadbeef)
    data, back = _again(fields, t)
    i = len(b"".join(PARTS[:2]))
    assert data == PAYLOAD[:i] + u32(0xdeadbeef) + PAYLOAD[i + 4:]
    assert C.get_value(back, "_u32") == 0xdeadbeef
    for bad in (-1, 1 << 32, 1.5, True, "1"):
        with pytest.raises(C.CodecError):
            C.set_value(t, "_u32", bad)
    with pytest.raises(C.CodecError):
        C.set_value(t, "_blob", b"ab")
    C.set_value(t, "_blob", b"xyz")
    assert C.get_value(C.decode_record(fields, C.encode_record(t)),
                       "_blob") == b"xyz"


def test_a_string_can_change_length(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.set_value(t, "_title", "hello, world")
    C.set_value(t, "_rows[1].m1", b"")
    C.set_value(t, "_loc.text", "Localised")
    data, back = _again(fields, t)
    assert len(data) == len(PAYLOAD) + 7 - 2 + 6
    assert C.get(back, "_title").text == "hello, world"
    assert C.get_value(back, "_rows[1].m1") == b""
    assert C.get_value(back, "_loc") == {"category": 1, "index": 99,
                                         "text": b"Localised"}
    assert C.get_value(back, "_rows[1].m3.value.m1") == [3]


def test_lists_grow_and_shrink(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.list_append(t, "_ids", u32(12))
    C.list_insert(t, "_ids", 0, None)
    C.list_remove(t, "_ids", 1)                    # the old 10
    row = C.get(t, "_rows[1]")
    C.list_append(t, "_rows", row)                 # a copy, not the node
    C.list_remove(t, "_rows", 0)
    C.list_append(t, "_rows[0].m2", u8(7))
    C.list_append(t, "_nested[0].m0")              # a zero inner element
    C.list_append(t, "_nested[0].m0[1].m1", u16(65535))
    data, back = _again(fields, t)
    assert len(data) == len(PAYLOAD) - len(ROW0) + len(ROW1) + 1 + 4 + 5 + 2
    assert C.get_value(back, "_ids") == [0, 11, 12]
    assert len(C.get(back, "_rows")) == 2
    head = u16(2) + cstr(b"bb")
    assert C.get(back, "_rows[0]").raw \
        == head + u32(1) + u8(7) + ROW1[len(head) + 4:]
    assert C.get_value(back, "_rows[0].m2") == [7]
    assert C.get(back, "_rows[1]").raw == ROW1
    assert C.get_value(back, "_nested[0].m0") == [
        {"m0": 1, "m1": [9]}, {"m0": 2, "m1": [65535]}, {"m0": 0, "m1": []}]
    with pytest.raises(C.PathError):
        C.list_remove(t, "_ids", 5)
    with pytest.raises(C.CodecError):
        C.list_append(t, "_u32")
    with pytest.raises(C.CodecError):
        C.list_append(t, "_ids", C.get(t, "_title"))


def test_set_a_list_element_and_replace_a_subtree(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.set_value(t, "_rows[0]", C.get(t, "_rows[1]"))
    C.replace(t, "_ref", u32(8) + u8(0))
    _data, back = _again(fields, t)
    assert C.get(back, "_rows[0]").raw == ROW1 == C.get(back, "_rows[1]").raw
    assert C.get_value(back, "_ref") == {"v": {"m0": 8, "m1": {"flag": 0}}}


def test_an_opt_flag_adds_or_drops_its_value(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.set_value(t, "_opt.flag", 0)
    C.set_value(t, "_rows[0].m3.flag", 1)
    C.set_value(t, "_rows[0].m3.value.m0", 6)
    _data, back = _again(fields, t)
    assert C.get(back, "_opt").raw == u8(0)
    assert C.get(back, "_rows[0].m3").raw == u8(1) + u32(6) + u32(0)
    with pytest.raises(C.CodecError, match="no case"):
        C.set_value(t, "_refused.flag", 1)    # a refuse has no value
    assert C.get(t, "_refused").raw == u8(0)


def test_a_variant_tag_reshapes_its_payload(fields):
    t = C.decode_record(fields, PAYLOAD)
    C.set_value(t, "_union.tag", 0)
    C.set_value(t, "_union.value", 0x01020304)
    C.set_value(t, "_switch.tag", 0)
    C.set_value(t, "_null.tag", 1)          # nullflag: nonzero = null
    _data, back = _again(fields, t)
    assert C.get(back, "_union").raw == u8(0) + u8(0x7f) + u32(0x01020304)
    assert C.get(back, "_switch").raw == u16(0) + u8(0x10) + u16(0)
    assert C.get(back, "_null").raw == u8(1)
    with pytest.raises(C.CodecError):
        C.set_value(t, "_union.tag", 9)
    with pytest.raises(C.CodecError):
        C.replace(t, "_union.tag", u8(1))


def test_default_and_copy(fields):
    desc = dict(fields)["_rows"][len("CArray<"):-1]
    z = C.default_node(desc)
    assert z.raw == u16(0) + u32(0) + u32(0) + u8(0)
    t = C.decode_record(fields, PAYLOAD)
    c = C.copy_node(C.get(t, "_rows[1]"))
    assert c.parent is None and c.raw == ROW1
    C.set_value(c, "m0", 5)
    assert C.get(t, "_rows[1]").raw == ROW1


# ── tables ──────────────────────────────────────────────────────────────

TFIELDS = [("_isBlocked", "u8"), ("_list", "CArray<u32>"), ("_s", "CString")]


def _payload(n, s):
    return u8(0) + u32(n) + b"".join(u32(i) for i in range(n)) + cstr(s)


def _table(ordinals=None, count_width=2):
    recs = [(10, b"ten", _payload(1, b"a")), (20, b"", _payload(0, b"")),
            (30, b"thirty", _payload(3, b"xyz"))]
    body, entries = bytearray(), []
    for i, (k, name, p) in enumerate(recs):
        off = len(body)
        o = i if ordinals is None else ordinals[i]
        body += u32(k) + u32(o) + p
        entries.append(IndexEntry(k, name, off, len(body) - off))
    header = build_header_206(Frame206(count_width, 4, tuple(entries)))
    return bytes(body), header


def test_an_unchanged_table_encodes_to_the_same_bytes():
    body, header = _table()
    t = C.decode_table(body, header, TFIELDS, 4, table="t")
    assert [(r.key, r.name, r.ordinal) for r in t] == [
        (10, b"ten", 0), (20, b"", 1), (30, b"thirty", 2)]
    assert C.encode_table(t) == (body, header)


def test_a_record_that_grows_shifts_the_ones_after_it():
    body, header = _table()
    t = C.decode_table(body, header, TFIELDS, 4)
    C.list_append(t.record(20).tree, "_list", u32(99))
    C.set_value(t.record(20).tree, "_s", "longer")
    nb, nh = C.encode_table(t)
    t2 = C.decode_table(nb, nh, TFIELDS, 4)
    old = {e.key: e for e in t.frame.entries}
    new = {e.key: e for e in t2.frame.entries}
    assert new[10] == old[10]
    assert new[20].size == old[20].size + 4 + 6
    assert new[30].offset == old[30].offset + 10
    assert nb[new[30].offset:] == body[old[30].offset:]
    assert C.get_value(t2.record(20).tree, "_list") == [99]
    assert len(nh) == len(header)


def test_records_can_be_added_cloned_and_deleted():
    body, header = _table()
    t = C.decode_table(body, header, TFIELDS, 4)
    t.clone_record(10, 15, "fifteen")
    t.add_record(40, b"", _payload(2, b"q"))
    t.delete_record(20)
    nb, nh = C.encode_table(t)
    t2 = C.decode_table(nb, nh, TFIELDS, 4)
    assert [(r.key, r.name, r.ordinal) for r in t2] == [
        (10, b"ten", 0), (15, b"fifteen", 1), (30, b"thirty", 2),
        (40, b"", 3)]
    assert t2.record(15).tree.raw == t.record(10).tree.raw
    with pytest.raises(C.CodecError):
        t.add_record(30, b"dup")


def test_dlc_style_ordinals_refuse_adding_and_deleting():
    body, header = _table(ordinals=[7, 3, 9])
    t = C.decode_table(body, header, TFIELDS, 4)
    assert not t.ordinals_are_positions
    with pytest.raises(C.TableRefused, match="position"):
        t.add_record(40, b"")
    with pytest.raises(C.TableRefused):
        t.delete_record(10)
    C.set_value(t.record(30).tree, "_s", "")
    nb, nh = C.encode_table(t)
    assert [r.ordinal for r in C.decode_table(nb, nh, TFIELDS, 4)] == [7, 3, 9]


def test_a_count_width_overflow_is_refused():
    body, header = _table(count_width=1)
    t = C.decode_table(body, header, TFIELDS, 4)
    for k in range(100, 353):
        t.add_record(k, b"")
    with pytest.raises(C.TableRefused, match="count"):
        C.encode_table(t)


def test_a_table_the_layout_doesnt_read_is_refused():
    body, header = _table()
    with pytest.raises(C.TableRefused) as e:
        C.decode_table(body, header, TFIELDS[:2], 4, table="t")
    assert e.value.key == 10 and e.value.table == "t"
    with pytest.raises(C.TableRefused, match="frame"):
        C.decode_table(body + b"\x00", header, TFIELDS, 4)


# ── review findings: refusals leave things as they were ─────────────────


@pytest.fixture
def loop_defs(monkeypatch):
    """A variant whose tag 1 case can't have a finite value (a struct
    that holds itself), and one whose tag 0 case is a pair of itself."""
    S, V = PT.SUBSTRUCT_DEFS, PT.TAGGED_VARIANT_DEFS
    monkeypatch.setitem(S, "codectest/loop", [("a", "u8"),
                                              ("b", "codectest/loop")])
    monkeypatch.setitem(V, "codectest/v", {
        "discriminator": "u8",
        "variants": {0: "u32", 1: "codectest/loop", 2: ""}})
    monkeypatch.setitem(S, "codectest/pair", [("l", "codectest/n"),
                                              ("r", "codectest/n")])
    monkeypatch.setitem(V, "codectest/n", {
        "discriminator": "u8",
        "variants": {0: "codectest/pair", 3: "u8", 5: "u16"}})
    C.clear_plan_cache()
    yield
    C.clear_plan_cache()


def test_a_refused_tag_change_leaves_the_tree_as_it_was(loop_defs):
    t = C.decode_record([("x", "codectest/v"), ("y", "u8")],
                        u8(0) + u32(5) + u8(9))
    v = C.get(t, "x")
    before = (list(v.children), t.encode(fresh=True))
    with pytest.raises(C.CodecError, match="finite"):
        C.set_value(t, "x.tag", 1)
    assert list(v.children) == before[0]
    assert t.encode(fresh=True) == before[1]
    assert not t.dirty and C.get_value(t, "x.tag") == 0
    # The tree still works after the refusal.
    C.set_value(t, "x.tag", 2)
    assert C.encode_record(t) == u8(2) + u8(9)


def test_a_zero_value_avoids_a_case_that_holds_itself(loop_defs):
    # Tag 0 is a pair of nodes, so the zero node is the lowest tag whose
    # case ends: 3 (a u8).
    assert C.default_node("codectest/n").raw == u8(3) + u8(0)
    z = C.default_node("codectest/pair")
    assert z.raw == (u8(3) + u8(0)) * 2
    t = C.decode_record([("n", "codectest/n")], u8(5) + u16(7))
    C.set_value(t, "n.tag", 0)
    assert C.encode_record(t) == u8(0) + (u8(3) + u8(0)) * 2
    assert C.encode_record(C.decode_record([("n", "codectest/n")],
                                           C.encode_record(t)),
                           fresh=True) == C.encode_record(t)


def test_a_descriptor_asked_about_before_it_is_registered(monkeypatch):
    # As with a compiled 2.07 name before build_layouts.builds() runs.
    name = "codectest/late"
    C.clear_plan_cache()
    try:
        with pytest.raises(C.CodecError):
            C.default_node(name)
        monkeypatch.setitem(PT.SUBSTRUCT_DEFS, name, [("a", "u8"),
                                                      ("b", "u16")])
        n = C.decode_value(name, u8(1) + u16(2))
        assert n.kind_name == "struct"
        C.set_value(n, "b", 9)
        assert n.raw == u8(1) + u16(9)
        assert C.default_node(name).raw == bytes(3)
    finally:
        C.clear_plan_cache()


def test_list_insert_refuses_a_place_past_either_end(fields):
    t = C.decode_record(fields, PAYLOAD)
    for bad in (3, 10000, -3, -10000, True, "1"):
        with pytest.raises(C.PathError):
            C.list_insert(t, "_ids", bad, u32(1))
    assert not t.dirty and C.get_value(t, "_ids") == [10, 11]
    C.list_insert(t, "_ids", 2, u32(12))
    C.list_insert(t, "_ids", -3, u32(9))
    assert C.get_value(t, "_ids") == [9, 10, 11, 12]


def test_paths_are_read_strictly(fields):
    t = C.decode_record(fields, PAYLOAD)
    assert C.get_value(t, "_rows[0].m0") == 1
    assert C.get_value(C.get(t, "_ids"), "[1]") == 11
    for bad in ("_rows[0]m0", " _u32", "_u32 ", "._u32", "_u32.",
                "_rows[0]. m0", "_rows..m0", "_rows[x]", ""):
        with pytest.raises(C.PathError):
            C.get(t, bad)


def _named_table(names=(b"ten", b"twenty", b"thirty")):
    recs = [(10, names[0], _payload(1, b"a")), (20, names[1], _payload(0, b"")),
            (30, names[2], _payload(3, b"xyz"))]
    body, entries = bytearray(), []
    for i, (k, name, p) in enumerate(recs):
        off = len(body)
        body += u32(k) + u32(i) + p
        entries.append(IndexEntry(k, name, off, len(body) - off))
    return bytes(body), build_header_206(Frame206(2, 4, tuple(entries)))


def test_replacing_a_records_tree_is_written():
    body, header = _named_table()
    t = C.decode_table(body, header, TFIELDS, 4)
    r = t.record(20)
    r.tree = C.decode_record(TFIELDS, _payload(2, b"new"))
    assert r.changed and not r.tree.dirty
    nb, nh = C.encode_table(t)
    t2 = C.decode_table(nb, nh, TFIELDS, 4)
    assert t2.record(20).tree.raw == _payload(2, b"new")
    assert t2.record(30).tree.raw == t.record(30).tree.raw
    # A tree that isn't a whole record of the table is refused.
    t = C.decode_table(body, header, TFIELDS, 4)
    t.record(20).tree = C.decode_value("u8", b"\x01")
    with pytest.raises(C.TableRefused, match="whole record"):
        C.encode_table(t)
    t.record(20).tree = C.decode_record(TFIELDS[:2], u8(0) + u32(0))
    with pytest.raises(C.TableRefused, match="whole record"):
        C.encode_table(t)


def test_names_stay_unique_where_every_record_has_its_own():
    body, header = _named_table()
    t = C.decode_table(body, header, TFIELDS, 4)
    assert t.names_unique
    with pytest.raises(C.CodecError, match="new one"):
        t.clone_record(10, 15)
    with pytest.raises(C.CodecError, match="already called"):
        t.clone_record(10, 15, "ten")
    with pytest.raises(C.CodecError, match="give the record one"):
        t.add_record(40, b"")
    assert len(t) == 3 and not t._reshaped
    t.clone_record(10, 15, "fifteen")
    nb, nh = C.encode_table(t)
    assert [r.name for r in C.decode_table(nb, nh, TFIELDS, 4)] == [
        b"ten", b"fifteen", b"twenty", b"thirty"]
    # Where names repeat or are empty, a clone keeps its source's name.
    body, header = _table()
    t = C.decode_table(body, header, TFIELDS, 4)
    assert not t.names_unique
    assert t.clone_record(10, 15).name == b"ten"


def test_the_name_and_key_lookups_follow_every_change():
    body, header = _named_table()
    t = C.decode_table(body, header, TFIELDS, 4)
    t.clone_record(10, 15, "fifteen")
    with pytest.raises(C.CodecError, match="record 15 is already called"):
        t.clone_record(10, 16, "fifteen")
    # a new name is taken at once, and the old one free again
    t.record(15).name = b"other"
    with pytest.raises(C.CodecError, match="record 15 is already called"):
        t.clone_record(10, 16, "other")
    t.clone_record(15, 16, "fifteen")
    t.delete_record(16)
    with pytest.raises(KeyError):
        t.record(16)
    t.clone_record(15, 17, "fifteen")
    # an undo puts the records back as they were
    was, keys = len(t.journal), [r.key for r in t]
    t.clone_record(10, 18, "eighteen")
    t.delete_record(20)
    t.add_record(40, "forty")
    t.undo_records(was, True)
    assert not t.has(18) and not t.has(40)
    assert [r.key for r in t] == t.header_order == keys
    assert t.record(20).name == b"twenty"
    t.clone_record(10, 19, "eighteen")
    assert [r.key for r in t] == t.header_order == [10, 19, 15, 17, 20, 30]


def test_a_clone_goes_after_its_source_in_body_and_header():
    """Also where the header lists the records in another order."""
    body, header = _named_table()
    t = C.decode_table(body, header, TFIELDS, 4)
    t.header_order[:] = [30, 10, 20]
    t.clone_record(10, 15, "fifteen")
    t.clone_record(30, 35, "thirty-five")
    assert [r.key for r in t] == [10, 15, 20, 30, 35]
    assert t.header_order == [30, 35, 10, 15, 20]


def test_a_record_can_be_renamed():
    body, header = _named_table()
    t = C.decode_table(body, header, TFIELDS, 4)
    t.record(20).name = "twenty-two"
    nb, nh = C.encode_table(t)
    assert nb == body
    t2 = C.decode_table(nb, nh, TFIELDS, 4)
    assert [(r.key, r.name, r.ordinal) for r in t2] == [
        (10, b"ten", 0), (20, b"twenty-two", 1), (30, b"thirty", 2)]
    assert len(nh) == len(header) + 4
    t = C.decode_table(body, header, TFIELDS, 4)
    t.record(20).name = b"thirty"
    with pytest.raises(C.TableRefused, match="already called"):
        C.encode_table(t)


FFIELDS = [("_f", "u32"), ("_z", "u32"), ("_n", "u32"), ("_l", "CArray<u32>"),
           ("_d", "u64")]


def _f32(v):
    return struct.pack("<f", v)


def test_table_set_value_keeps_format3_206s_number_refusals():
    rows = [(_f32(1.5), u32(0), u32(3), [_f32(250.0), _f32(7.25)],
             struct.pack("<d", 12.5)),
            (_f32(-40.0), u32(0xFFFFFFFF), u32(70000), [u32(5)],
             u64(1 << 40)),
            (u32(0), u32(0), u32(1), [_f32(0.5)], u64(0))]
    body, entries = bytearray(), []
    for i, (f, z, n, lst, d) in enumerate(rows):
        off = len(body)
        k = 100 + i
        body += u32(k) + u32(i) + f + z + n + u32(len(lst)) + b"".join(lst) + d
        entries.append(IndexEntry(k, b"r%d" % i, off, len(body) - off))
    header = build_header_206(Frame206(2, 4, tuple(entries)))
    t = C.decode_table(bytes(body), header, FFIELDS, 4)
    assert t.number_kind(100, "_f") == "float"
    assert t.number_kind(100, "_z") == "blind"
    assert t.number_kind(100, "_n") == "int"
    assert t.number_kind(101, "_l[0]") == "float"    # 3 of 4 elements
    with pytest.raises(C.CodecError, match="floating-point"):
        t.set_value(100, "_f", 3)
    with pytest.raises(C.CodecError, match="0 or all ones"):
        t.set_value(102, "_z", 3)
    with pytest.raises(C.CodecError, match="floating-point"):
        t.set_value(101, "_l[0]", 3)
    assert not any(r.changed for r in t)
    t.set_value(102, "_n", 4)
    assert C.get_value(t.record(102).tree, "_n") == 4
    # The kind comes from the bytes the table was decoded from, not from
    # values written since.
    C.set_value(t.record(100).tree, "_f", 1)
    C.set_value(t.record(101).tree, "_f", 2)
    t._kinds.clear()
    assert t.number_kind(100, "_f") == "float"
    # The module-level set_value has no such guard (by design).
    C.set_value(t.record(100).tree, "_z", 3)


# ── real 2.06 tables (committed fixtures) ───────────────────────────────


def _fixture_stems():
    import pathlib
    d = pathlib.Path(__file__).resolve().parent / "fixtures" \
        / "vanilla_b26949954"
    return sorted({p.name.split(".")[0] for p in d.glob("*.pabgb.zlib")})


def test_committed_2_06_tables_round_trip():
    b206 = next(b for b in BL.builds() if b.build == "2.06")
    done = 0
    for stem in _fixture_stems():
        if stem not in b206.tables:
            continue
        body = load_vanilla_b26949954(f"{stem}.pabgb")
        header = load_vanilla_b26949954(f"{stem}.pabgh")
        fields, ks = C.layout_fields(stem, "2.06")
        t = C.decode_table(body, header, fields, ks, table=stem)
        assert len(t) == b206.tables[stem].records, stem
        for r in t:
            so, ss = r.span
            payload = body[so + ks + 4:so + ss]
            assert r.tree.encode(fresh=True) == payload, (stem, r.key)
            p = so + ks + 4
            for (_n, d), node in zip(fields, r.tree.children):
                assert node.end - node.start == PT.consume_bytes(
                    d, body, p, so + ss), (stem, r.key, _n)
                p = node.end
        assert C.encode_table(t) == (body, header), stem
        done += 1
    assert done >= 20
