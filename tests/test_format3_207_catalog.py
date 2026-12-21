"""The reference catalog's context paths, views and judgement
(format3_207_catalog), and the rules of its generator
(tools/derive_ref_catalog_207.py) on made-up tables, with no install.
"""
from __future__ import annotations

import importlib.util
import struct
import sys
from pathlib import Path

import pytest

from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_207_refs import Ref
from cdumm.semantic import pabgb_types as PT

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    name = "derive_ref_catalog_207"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "tools" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def u8(v):
    return struct.pack("<B", v)


def u16(v):
    return struct.pack("<H", v)


def u32(v):
    return struct.pack("<I", v)


def u64(v):
    return struct.pack("<Q", v)


def cstr(b: bytes) -> bytes:
    return u32(len(b)) + b


@pytest.fixture
def defs(monkeypatch):
    """A struct holding two VARIANTs and a u32, a VARIANT of u32 or
    u16."""
    S, V = PT.SUBSTRUCT_DEFS, PT.TAGGED_VARIANT_DEFS
    monkeypatch.setitem(V, "cattest/v", {
        "discriminator": "u8", "variants": {0: "u32", 1: "u16"}})
    monkeypatch.setitem(S, "cattest/s", [("_a", "cattest/v"),
                                         ("_b", "cattest/v"),
                                         ("_x", "u32")])
    C.clear_plan_cache()
    yield
    C.clear_plan_cache()


FIELDS = [("_head", "cattest/s"), ("_opt", "COptional<u32>"),
          ("_list", "CArray<cattest/v>"), ("_name", "LocalizableString"),
          ("_big", "u64"), ("_blob", "[u8;300]")]
BLOB = b"".join(u32(1000 + i) for i in range(75))


def _record():
    payload = (u8(0) + u32(5) + u8(1) + u16(7) + u32(9)
               + u8(1) + u32(11)
               + u32(2) + u8(0) + u32(13) + u8(1) + u16(15)
               + u8(0) + u64(77 | 88 << 32) + cstr(b"x")
               + u64(3 | 4 << 32)
               + BLOB)
    return C.decode_record(FIELDS, payload)


def test_context_paths_from_the_top_and_from_the_leaf_agree(defs):
    t = _record()
    out: list = []
    CAT.walk(t, "", out)
    ctxs = [c for c, _l in out]
    assert ctxs == [
        "_head{_a=0,_b=1}._a<0>.value", "_head{_a=0,_b=1}._b<1>.value",
        "_head{_a=0,_b=1}._x", "_opt.value", "_list[]<0>.value",
        "_list[]<1>.value", "_name.index", "_big", "_blob"], ctxs
    for c, leaf in out:
        assert CAT.ctx_of(leaf) == c
    # a tag, a flag, a string's text are no members
    head = C.get(t, "_head")
    assert CAT.ctx_of(head.children[0].children[0]) is None
    assert CAT.ctx_of(C.get(t, "_opt").children[0]) is None
    assert CAT.ctx_of(C.get(t, "_name").children[2]) is None
    # a node out of the tree has none
    el = C.get(t, "_list").children[0]
    C.get(t, "_list").children.remove(el)
    assert CAT.ctx_of(el.children[1]) is None


def test_a_tag_write_scopes_the_struct_that_holds_the_variant(defs):
    t = _record()
    head = C.get(t, "_head")
    assert CAT.scope_of(head.children[0].children[0]) is head
    opt = C.get(t, "_opt")
    assert CAT.scope_of(opt.children[0]) is t        # held by the record
    var = C.get(t, "_list").children[1]
    assert CAT.scope_of(var.children[0]) is var
    leaf = head.children[2]
    assert CAT.scope_of(leaf) is leaf


def test_views_cover_8_byte_halves_and_every_4_byte_step_of_a_long_byte_run(
        defs):
    t = _record()
    big = CAT.views(C.get(t, "_big"))
    assert big == [("", 3 | 4 << 32, (1 << 64) - 1), ("@0", 3, 0xFFFFFFFF),
                   ("@4", 4, 0xFFFFFFFF)]
    blob = CAT.views(C.get(t, "_blob"))
    assert [s for s, _v, _o in blob] == [f"@{o}" for o in range(0, 300, 4)]
    assert blob[-1] == ("@296", 1074, 0xFFFFFFFF)
    # 0 and all ones are the sentinels a caller skips
    n = C.decode_record([("_x", "u16")], u16(0xFFFF)).children[0]
    assert CAT.views(n) == [("", 0xFFFF, 0xFFFF)]
    neg = C.decode_record([("_x", "i32")], struct.pack("<i", -1)).children[0]
    assert CAT.views(neg) == [("", 0xFFFFFFFF, 0xFFFFFFFF)]


FAILED = {"itemt": {50: "x"}, "dropt": {50: "y", 60: "z"}}


def _live(where: dict[str, set[int]]):
    return (lambda t, v: v in where.get(t, set()),
            lambda v: any(v in s for s in where.values()))


@pytest.mark.parametrize("entry,v,live,want", [
    ((), 50, None, None),                               # not a reference
    (("itemt",), 50, {"other": {50}}, "itemt"),         # alone: refused
    (("itemt",), 51, None, None),                       # not failed
    (("itemt", "other"), 50, {"other": {50}}, None),    # live in the other
    (("itemt", "other"), 50, {"third": {50}}, "itemt"),  # live nowhere it may
    (("itemt", "other"), 50, {}, "itemt"),
    (("itemt", "dropt"), 50, {}, "itemt"),              # both failed
    (("~itemt",), 50, {"x": {50}}, None),               # loose, live
    (("~itemt",), 50, {}, "itemt"),                     # loose, live nowhere
    (("~dropt",), 51, {}, None),
    (("~other", "~dropt"), 60, {}, "dropt"),            # loose, two tables
    (("~other", "~dropt"), 60, {"x": {60}}, None),
    (("~other", "~itemt"), 61, {}, None),
    (None, 60, {"x": {60}}, None),                      # unknown, live
    (None, 60, {}, "dropt"),                            # unknown, nowhere
    (None, 50, {}, "dropt"),                            # first by name
    (("itemt", "other"), 50, "strict", "itemt"),        # no live: strict
    (("~itemt",), 50, "strict", "itemt"),
    (None, 60, "strict", "dropt"),
])
def test_judge(entry, v, live, want):
    if live == "strict":
        got = CAT.judge(entry, v, FAILED)
    else:
        li, la = _live(live or {})
        got = CAT.judge(entry, v, FAILED, li, la)
    assert got == want


def test_a_missing_catalog_is_empty():
    assert CAT.load("0.0.0-none") == {}
    assert CAT.catalog_for("iteminfo", None) == {}


def test_with_no_catalog_every_pinned_and_dlc_table_still_counts_as_live(
        monkeypatch, tmp_path):
    """A build no catalog ships for (or one that doesn't load): "a record
    of no table" is still asked of every table the write policy pins
    and every table a DLC folder holds, not only of the catalog's
    (which is empty), so a vanilla key is never taken for a dangling
    one."""
    from types import SimpleNamespace

    from cdumm.engine import format3_apply as FA
    monkeypatch.setattr(CAT, "load", lambda _l: {})
    pol = SimpleNamespace(tables={"iteminfo": 1, "storeinfo": 1},
                          dlc_tables={"dlc_01": {"storeinfo": 1,
                                                 "skillinfo": 1}})
    monkeypatch.setattr(FA, "_dlc_stems", lambda _g: {"dlconlyinfo"})
    got = FA._live_stems("9.99", pol, tmp_path)
    assert got == ["dlconlyinfo", "iteminfo", "skillinfo", "storeinfo"]
    # no policy and no game folder: nothing to read, nothing invented
    assert FA._live_stems("9.99") == []


def test_with_a_catalog_its_tables_and_the_pins_both_count_as_live(
        monkeypatch):
    from types import SimpleNamespace

    from cdumm.engine import format3_apply as FA
    monkeypatch.setattr(CAT, "load", lambda _l: {
        "srcinfo": {"_x": ("alphainfo",), "_y": ("~betainfo",)}})
    pol = SimpleNamespace(tables={"iteminfo": 1}, dlc_tables={})
    assert FA._live_stems("2.07.02", pol) == [
        "alphainfo", "betainfo", "iteminfo", "srcinfo"]


def test_the_build_order_falls_back_to_the_newest_catalog(monkeypatch):
    """No catalog for the running build: the builds are still ordered by
    the newest catalog's single-table entries (order only; the check
    reads the running build's own, empty, catalog)."""
    from cdumm.engine import format3_207 as E
    cats = {"2.07.02": {"srcinfo": {"_x": ("alphainfo",)}}}
    monkeypatch.setattr(CAT, "load", lambda lay: cats.get(lay, {}))
    monkeypatch.setattr(CAT, "latest", lambda: "2.07.02")
    assert CAT.plan_id("2.07.02") == "2.07.02"
    assert CAT.plan_id("9.99") == "2.07.02"
    assert CAT.plan_id(None) == "2.07.02"
    # None and a build with no catalog give the same edges
    assert E.ref_targets("srcinfo", None, "9.99") == {"alphainfo"}
    assert E.ref_targets("srcinfo", None, None) == {"alphainfo"}
    assert E.ref_plan(["srcinfo", "alphainfo"], None, "9.99") == [
        ["alphainfo"], ["srcinfo"]]
    # judging never borrows it
    assert CAT.catalog_for("srcinfo", "9.99") == {}


# ── the generator's rules ───────────────────────────────────────────────

def _w(refs=None):
    return _tool().Walk(refs=refs or {})


def _rec(fields, payload):
    return C.decode_record(fields, payload)


def _add(w, stem, rows, name="_x", desc="u32", pack=u32, copy=""):
    """Records of ``stem`` (of DLC copy ``copy``, else the base table):
    ``rows`` is [(key, value)]."""
    for k, v in rows:
        w.add_record(stem, k, _rec([(name, desc)], pack(v)), copy)


def _derive(w):
    return _tool().derive(w)[0]


def test_cover_lists_every_table_holding_all_values():
    w = _w()
    w.add_keys("alphainfo", range(100, 106))
    w.add_keys("betainfo", [100, 101, 102, 200])    # a DLC-only table
    w.add_keys("gammainfo", [100, 101])
    w.add_keys("srcinfo", [1, 2, 3])
    _add(w, "srcinfo", [(1, 100), (2, 101), (3, 102)])
    assert _derive(w)["srcinfo"]["_x"] == ["alphainfo", "betainfo"]


def test_a_name_narrows_only_to_a_table_already_listed():
    w = _w()
    w.add_keys("missioninfo", [1_000_001, 1_000_002, 1_000_003])
    w.add_keys("multichangeinfo", range(1_000_000, 1_000_010))
    w.add_keys("questinfo", [1, 2, 3])
    rows = [(1, 1_000_001), (2, 1_000_002), (3, 1_000_003)]
    _add(w, "questinfo", rows, name="_missionList")
    _add(w, "questinfo", rows, name="_otherList")
    _add(w, "questinfo", [(1, 1_000_004), (2, 1_000_005), (3, 1_000_006)],
         name="_startMission")
    got = _derive(w)["questinfo"]
    assert got["_missionList"] == ["missioninfo"]
    assert got["_otherList"] == ["missioninfo", "multichangeinfo"]
    # the name's table doesn't hold the values: no narrowing
    assert got["_startMission"] == ["multichangeinfo"]


def test_a_stop_listed_name_never_narrows():
    w = _w()
    w.add_keys("iteminfo", [1, 2, 3, 4])
    w.add_keys("inventory", [1, 2, 3, 5])
    w.add_keys("srcinfo", [10, 11, 12])
    _add(w, "srcinfo", [(10, 1), (11, 2), (12, 3)], name="_itemCount")
    assert _derive(w)["srcinfo"]["_itemCount"] == ["inventory", "iteminfo"]


def test_a_ref_narrows_its_member_to_its_target():
    w = _w({"srcinfo": {"_x": Ref("betainfo", proof="t")}})
    w.add_keys("alphainfo", [100, 101, 102])
    w.add_keys("betainfo", [100, 101, 102])
    w.add_keys("srcinfo", [1, 2, 3])
    _add(w, "srcinfo", [(1, 100), (2, 101), (3, 102)])
    assert _derive(w)["srcinfo"]["_x"] == ["betainfo"]


def test_the_generator_fails_when_a_ref_target_is_not_covered():
    T = _tool()
    w = _w({"srcinfo": {"_x": Ref("gammainfo", proof="t")}})
    w.add_keys("alphainfo", [100, 101, 102])
    w.add_keys("gammainfo", [100, 101])
    w.add_keys("srcinfo", [1, 2, 3])
    _add(w, "srcinfo", [(1, 100), (2, 101), (3, 102)])
    with pytest.raises(T.CatalogError, match="gammainfo"):
        T.derive(w)


def test_own_key_values_split_off_to_the_own_table():
    w = _w()
    w.add_keys("alphainfo", [100, 101, 102])
    w.add_keys("srcinfo", [500, 501, 502, 503])
    # two records name alpha keys, one names itself
    _add(w, "srcinfo", [(500, 100), (501, 101), (502, 502), (503, 102)])
    tables, stats = _tool().derive(w)
    assert tables["srcinfo"]["_x"] == ["alphainfo", "srcinfo"]
    assert [r[5] for r in stats if r[1] == "_x"] == ["identity"]


def test_a_pure_self_pointer_names_its_own_table():
    w = _w()
    w.add_keys("alphainfo", [100, 101])
    w.add_keys("srcinfo", [500, 501, 502])
    _add(w, "srcinfo", [(500, 501), (501, 502), (502, 502)])
    assert _derive(w)["srcinfo"]["_x"] == ["srcinfo"]


def test_a_string_id_naming_its_own_record_is_not_a_reference():
    w = _w()
    w.add_keys("srcinfo", [500, 501, 502])
    w.add_keys("stringinfo", [7, 8, 9])
    for k in (500, 501, 502):
        w.add_record("srcinfo", k, _rec(
            [("_desc", "LocalizableString"), ("_text", "LocalizableString")],
            u8(0) + u64(k) + cstr(b"a") + u8(0) + u64(k - 493) + cstr(b"b")))
    got = _derive(w)["srcinfo"]
    assert got["_desc.index"] == [] and got["_desc.index@0"] == []
    assert "_desc.index@4" not in got              # never holds a value
    assert got["_text.index"] == ["stringinfo"]


def test_a_string_ids_own_key_values_count_when_one_table_holds_them_all():
    """A string id holding its own record's key and other values: every
    value is covered first (as at any member); the own-key ids are left
    out only when no table holds them all."""
    w = _w()
    w.add_keys("srcinfo", [500, 501, 502])
    w.add_keys("alphainfo", [7, 8])
    w.add_keys("stringinfo", [7, 8, 9, 500])
    w.add_keys("dstinfo", [600, 601, 602])
    w.add_keys("betainfo", [17, 18])
    w.add_keys("gammainfo", [17, 18, 19])
    for k, v in ((500, 500), (501, 7), (502, 8)):
        w.add_record("srcinfo", k, _rec([("_desc", "LocalizableString")],
                                        u8(0) + u64(v) + cstr(b"a")))
    for k, v in ((600, 600), (601, 17), (602, 18)):
        w.add_record("dstinfo", k, _rec([("_desc", "LocalizableString")],
                                        u8(0) + u64(v) + cstr(b"a")))
    tables, stats = _tool().derive(w)
    # 500 is a stringinfo key too: every value covered, one table
    assert tables["srcinfo"]["_desc.index"] == ["stringinfo"]
    # 600 is no key of a table but dstinfo: the own id is left out, and
    # dstinfo itself is never added
    assert tables["dstinfo"]["_desc.index"] == ["betainfo", "gammainfo"]
    rules = {(r[0], r[1]): r[5] for r in stats}
    assert rules[("srcinfo", "_desc.index")] == "cover"
    assert rules[("dstinfo", "_desc.index")] == "string id"


def test_a_member_mostly_keys_of_one_table_is_loose():
    w = _w()
    w.add_keys("alphainfo", range(100, 109))
    w.add_keys("srcinfo", range(1, 11))
    vals = list(range(100, 109)) + [7_777_777]      # 9 of 10 alpha keys
    _add(w, "srcinfo", list(zip(range(1, 11), vals)))
    tables, stats = _tool().derive(w)
    assert tables["srcinfo"]["_x"] == ["~alphainfo"]
    assert [r[5] for r in stats if r[1] == "_x"] == ["loose"]


def test_one_below_the_threshold_is_not_a_reference():
    w = _w()
    w.add_keys("alphainfo", range(100, 108))
    w.add_keys("srcinfo", range(1, 11))
    vals = list(range(100, 108)) + [7_777_777, 7_777_778]   # 8 of 10
    _add(w, "srcinfo", list(zip(range(1, 11), vals)))
    assert _derive(w)["srcinfo"]["_x"] == []


def test_a_copy_whose_every_value_is_a_key_keeps_its_table_as_loose():
    """factionspawndatainfo's patrol member: every base value is a
    charactergroupinfo key, a DLC copy holds other values there too. The
    DLC's values don't disprove the base table's: the member names
    charactergroupinfo (loose), where the cover rule alone says it names
    nothing."""
    w = _w()
    groups = [11001 + 93 * i for i in range(529)]   # 529 keys, 11001..60197
    w.add_keys("groupinfo", groups)
    w.add_keys("srcinfo", range(1, 30))
    _add(w, "srcinfo", [(k, groups[3 * k]) for k in range(1, 21)])
    _add(w, "srcinfo", [(21, groups[1]), (22, groups[2]), (23, 0x26E643CF),
                        (24, 0x26E643D0), (25, 0x26E643D1)], copy="dlc_01")
    tables, stats = _tool().derive(w)
    assert tables["srcinfo"]["_x"] == ["~groupinfo"]
    assert [r[5] for r in stats if r[1] == "_x"] == ["loose"]


def test_a_copy_with_fewer_than_3_values_vouches_for_no_table():
    w = _w()
    w.add_keys("groupinfo", [11001 + 93 * i for i in range(529)])
    w.add_keys("srcinfo", range(1, 30))
    _add(w, "srcinfo", [(1, 11094), (2, 11187)])
    _add(w, "srcinfo", [(21, 5_000_001), (22, 5_000_002),
                        (23, 5_000_003)], copy="dlc_01")
    assert _derive(w)["srcinfo"]["_x"] == []


#: 125 keys spread over 32 bits, as equiptypeinfo's hashes are
HASHES = [0x01234567 + i * 34_000_037 for i in range(125)]


def test_a_copy_of_small_numbers_in_a_dense_band_vouches_for_nothing():
    """statusinfo's DLC copy holds 82..90 at a member, all keys of a
    table whose keys fill that band: chance gives that, so the copy
    doesn't make the member a reference."""
    w = _w()
    w.add_keys("denseinfo", range(1, 200))
    w.add_keys("srcinfo", range(1, 30))
    _add(w, "srcinfo", [(1, 5_000_001), (2, 5_000_002), (3, 5_000_003)])
    _add(w, "srcinfo", [(k, 80 + k) for k in range(1, 10)], copy="dlc_01")
    assert _derive(w)["srcinfo"]["_x"] == []


def test_a_member_mostly_keys_of_a_hash_keyed_table_is_loose():
    """equipslotinfo ``_list[].m0.m8``: 35 of 43 values are equiptypeinfo
    keys. Its 125 keys are hashes spread over 32 bits, so chance gives a
    match about once in 30 million values: 7 of 10 is no chance."""
    w = _w()
    w.add_keys("hashinfo", HASHES)
    w.add_keys("srcinfo", range(1, 11))
    vals = HASHES[:7] + [0x7777_7777, 0x8888_8881, 0x9999_9992]
    _add(w, "srcinfo", list(zip(range(1, 11), vals)))
    assert _derive(w)["srcinfo"]["_x"] == ["~hashinfo"]


def test_own_keys_count_toward_a_loose_share_of_the_own_table():
    """equiptypeinfo ``_equipAbleHashList[]``: each type lists its own
    hash and some hashes no table holds. Its own keys are keys of the
    table itself: 7 of 10 values, hashes, so the member names its own
    table (loose)."""
    w = _w()
    w.add_keys("hashtypeinfo", HASHES)
    for k in HASHES[:7]:
        _add(w, "hashtypeinfo", [(k, k)])
    _add(w, "hashtypeinfo", [(HASHES[7], 0x7777_7777),
                             (HASHES[8], 0x8888_8881),
                             (HASHES[9], 0x9999_9992)])
    assert _derive(w)["hashtypeinfo"]["_x"] == ["~hashtypeinfo"]


def test_half_the_values_keys_of_a_dense_table_is_no_reference():
    """7 of 10 values keys of a table whose keys fill their range (counts
    and amounts match such keys by chance): not a reference."""
    w = _w()
    w.add_keys("denseinfo", range(1, 200))
    w.add_keys("srcinfo", range(1, 11))
    vals = list(range(3, 10)) + [400, 500, 600]
    _add(w, "srcinfo", list(zip(range(1, 11), vals)))
    assert _derive(w)["srcinfo"]["_x"] == []


def test_under_half_keys_of_a_hash_keyed_table_is_no_reference():
    w = _w()
    w.add_keys("hashinfo", HASHES)
    w.add_keys("srcinfo", range(1, 11))
    vals = HASHES[:4] + [0x7777_7770 + i for i in range(6)]
    _add(w, "srcinfo", list(zip(range(1, 11), vals)))
    assert _derive(w)["srcinfo"]["_x"] == []


def test_a_member_with_no_value_is_unknown_unless_its_name_names_a_table():
    w = _w()
    w.add_keys("gimmickinfo", [1, 2, 3])
    w.add_keys("srcinfo", [1, 2])
    _add(w, "srcinfo", [(1, 0), (2, 0)], name="_x")
    _add(w, "srcinfo", [(1, 0), (2, 0xFFFFFFFF)], name="_gimmick")
    got = _derive(w)["srcinfo"]
    assert "_x" not in got
    assert got["_gimmick"] == ["gimmickinfo"]


def test_the_file_bytes_are_stable():
    T = _tool()
    doc = T.document({"a": {"_x": ["b"]}}, "2.07.02", ["2.07.03"])
    assert T.dump(doc) == T.dump(dict(doc))
    import gzip
    import json
    assert json.loads(gzip.decompress(T.dump(doc))) == doc


def test_the_generator_refuses_a_game_install():
    T = _tool()
    assert T._install(Path("E:/SteamLibrary/steamapps/common/Crimson Desert"))
    assert T._install(Path("E:/SteamLibrary/steamapps/common/Crimson Desert/"
                           "0008"))
    assert not T._install(Path("D:/Projects/cd-game-copies/2.07.03"))
