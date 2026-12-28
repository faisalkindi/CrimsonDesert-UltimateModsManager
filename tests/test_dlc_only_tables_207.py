"""The tables only a DLC has (factionmanagement, managementbuffinfo,
managementneedssynergyinfo, npcfriendlyinfo, npcnameinfo) and
dyeingcolorpalleteinfo, end to end.

No base table of the five names exists: the game reads
``gamedata/binarystaticinfo__/bin/<table>.dlc_01.staticinfobody`` out of
``dlc/dlc_01/0008``. A mod names one like any table. On the runtime plugin
route CDUMM serves the changed pair at that path; on a game without the DLC,
or on a route that changes the game's own files, the changes are left out by
name and the rest of the Apply goes on.

The first part runs on made-up tables in a made-up game, with a write
policy that pins them. The last part reads a real copy (set CDUMM_GAME_DIR
to a game 2.07.03 folder, or a macOS copy's ``packages``; read only) and
applies to a made-up game that holds the copy's six tables.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy
from cdumm.semantic.table_frame import parse_header_206

from .test_runtime_apply import (
    _add_json_mod,
    _build_nested_pamt,
    _make_signed_game,
    _run_apply,
)

BIN = "gamedata/binarystaticinfo__/bin"
DLC = "dlc_01"
SIX = ("dyeingcolorpalleteinfo", "factionmanagement", "managementbuffinfo",
       "managementneedssynergyinfo", "npcfriendlyinfo", "npcnameinfo")
MISSING = "which this game doesn't have"


# ── made-up tables ───────────────────────────────────────────────────────


def _text(s: str) -> bytes:
    return struct.pack("<I", len(s)) + s.encode()


def _loc(index: int) -> bytes:
    return struct.pack("<BQ", 5, index) + _text("")


def _u16s(*v: int) -> bytes:
    return struct.pack(f"<I{len(v)}H", len(v), *v)


def _table(key_fmt: str, records: list[tuple[int, str, bytes]]
           ) -> tuple[bytes, bytes]:
    body, header = b"", struct.pack("<H", len(records))
    for i, (key, name, payload) in enumerate(records):
        rec = struct.pack(key_fmt + "I", key, i) + payload
        header += (struct.pack(key_fmt, key) + _text(name)
                   + struct.pack("<II", len(body), len(rec)))
        body += rec
    return body, header


def _friends() -> tuple[bytes, bytes]:
    """npcfriendlyinfo: blocked, to, from, type; the key is from and to."""
    return _table("<Q", [
        ((40 + i) << 32 | 7, f"Friend_{i}",
         struct.pack("<BIIB", 0, 7, 40 + i, 1)) for i in range(3)])


def _synergies() -> tuple[bytes, bytes]:
    """managementneedssynergyinfo: blocked, icon, two texts and a list of
    (count, buffs)."""
    return _table("<H", [
        (500 + i, f"Synergy_{i}", struct.pack("<BI", 0, 9) + _loc(1 + i)
         + _loc(50 + i) + struct.pack("<I", 1) + struct.pack("<I", 2 + i)
         + _u16s(11, 12)) for i in range(2)])


def _u32_pairs(*rows: tuple[int, int]) -> bytes:
    return struct.pack("<I", len(rows)) + b"".join(
        struct.pack("<II", *r) for r in rows)


def _buffs() -> tuple[bytes, bytes]:
    """managementbuffinfo: one record of buff kind 1 (characters, groups,
    three numbers), one of kind 3 (buff and level)."""
    head = struct.pack("<BBI", 0, 0, 9) + _loc(3) + _loc(4) \
        + struct.pack("<Q", 2000)
    return _table("<H", [
        (600, "Buff_1", head + struct.pack("<BBIHI", 1, 1, 0, 0, 1)
         + struct.pack("<2I", 1, 77) + _u16s() + struct.pack("<3I", 5, 2, 0)),
        (601, "Buff_3", head + struct.pack("<BBIH", 1, 3, 0, 500)
         + _u32_pairs((1000342, 1)))])


WORKER, TAG = 3204568473, 594916798


def _faction() -> tuple[bytes, bytes]:
    """factionmanagement: one record, every field its zero value but the
    level list and the gimmick tag names."""
    level = struct.pack("<4I", 0, 0, 1, 3) + _u32_pairs(
        (WORKER, 2), (WORKER + 1, 1)) + struct.pack(
        "<ff3I", 0.8, 1.0, 0, 1, 2) + struct.pack("<I", 0) + struct.pack(
        "<IBI", 1, 1, 3) + _loc(8) + struct.pack("<B3I", 99, 0, 0, 0)
    own = {"_levelDataList": struct.pack("<I", 1) + level,
           "_managementGimmickTagNameList": _u32_pairs((TAG, 66730967))}
    fields, _ks = C.layout_fields("factionmanagement", "2.07.02")
    return _table("<H", [(700, "Faction_0", b"".join(
        own.get(n) or C._zero(d, set()) for n, d in fields))])


MADE_UP = {"npcfriendlyinfo": _friends(),
           "managementneedssynergyinfo": _synergies(),
           "managementbuffinfo": _buffs(),
           "factionmanagement": _faction()}
FRIEND = 41 << 32 | 7


@pytest.fixture
def pinned(monkeypatch):
    """The newest write policy with the made-up tables' own pins."""
    raw = json.loads((Path(__file__).resolve().parents[1] / "schemas"
                      / "layouts" / "writable" / "2.07.02.json"
                      ).read_text(encoding="utf-8"))
    for stem, (body, header) in MADE_UP.items():
        raw["dlc_only_tables"][DLC][stem] |= {
            "records": len(parse_header_206(header, body).entries),
            "pabgb_size": len(body), "pabgh_size": len(header),
            "pabgb_sha256": hashlib.sha256(body).hexdigest(),
            "pabgh_sha256": hashlib.sha256(header).hexdigest()}
    policies = [F.policy_from_dict(raw)]
    monkeypatch.setattr(F, "load_policies", lambda: policies)


def _pairs(tables: dict, dlc: str | None = None) -> list[tuple[str, bytes]]:
    tail = f".{dlc}" if dlc else ""
    return [(f"{BIN}/{stem}{tail}.{ext}", data)
            for stem, pair in tables.items()
            for ext, data in zip(("staticinfobody", "staticinfoheader"),
                                 pair)]


def _game(tmp_path: Path, dlc_tables: dict | None,
          base: dict | None = None) -> dict:
    env = _make_signed_game(
        tmp_path, install_binaries=True,
        extra_entries=_pairs({"iteminfo": (b"items", b"\0\0"),
                              **(base or {})}))
    if dlc_tables is not None:
        d = env["game"] / "dlc" / DLC / "0008"
        d.mkdir(parents=True)
        pamt, paz = _build_nested_pamt(_pairs(dlc_tables, DLC))
        (d / "0.pamt").write_bytes(pamt)
        (d / "0.paz").write_bytes(paz)
    return env


def _mod(*targets: tuple[str, list[dict]]) -> dict:
    return {"format": 3, "modinfo": {"title": "Made up"},
            "targets": [{"file": f, "intents": i} for f, i in targets]}


def _apply(env: dict, *mods: dict):
    src = env["cdmods"] / "src"
    src.mkdir(exist_ok=True)
    for n, m in enumerate(mods):
        _add_json_mod(env["db_path"], src, f"Mod {n}", m, priority=n + 1)
    return _run_apply(env)


def _served(env: dict) -> dict[str, bytes]:
    root = env["game"] / "bin64" / "cdumm" / "files"
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()} if root.is_dir() else {}


def _pair_of(env: dict, stem: str, vanilla: dict) -> tuple[bytes, bytes]:
    got = _served(env)
    tail = f"/{stem}.{DLC}.staticinfo"
    out = []
    for ext, old in zip(("body", "header"), vanilla[stem]):
        hits = [b for p, b in got.items() if p.endswith(tail + ext)]
        out.append(hits[0] if hits else old)
    return out[0], out[1]


def _table_of(stem: str, body: bytes, header: bytes) -> C.Table:
    from cdumm.semantic import build_layouts as BL
    cls = next(b for b in BL.builds() if b.build == "2.07.02").tables[stem].cls
    fields, ks = C.layout_fields(stem, "2.07.02")
    assert cls
    return C.frame_table(body, header, fields, ks, table=stem)


def _values(stem: str, pair: tuple[bytes, bytes], key: int) -> dict:
    t = _table_of(stem, *pair)
    names = [n for n, _d in C.layout_fields(stem, "2.07.02")[0]]
    return dict(zip(names, (c.value if c.children is None else c
                            for c in t.tree(key).children)))


def _build(stem: str, *intents: dict, pair=None):
    """The table with ``intents`` applied (one mod), and the reasons of
    the refused ones."""
    from cdumm.engine import format3_207 as E
    from cdumm.engine.format3_handler import _parse_intents_block
    pair = pair or MADE_UP[stem]
    lazy, why = open_lazy(stem, *pair)
    assert lazy is not None, why
    named = [i if "entry" in i or "key" not in i
             else {**i, "entry": lazy.entry_name(i["key"])} for i in intents]
    res = E.build_table_207(f"{stem}.pabgb", *pair, [
        E.BatchIntent(1, "Made up", n, it)
        for n, it in enumerate(_parse_intents_block(named))])
    table = _table_of(stem, res.new_body or pair[0], res.new_header or pair[1])
    return table, [why for _bi, why in res.refused]


def _py(table: C.Table, key: int, path: str):
    return C.to_py(C.get(table.tree(key), path))


SET = [{"op": "set", "key": FRIEND, "entry": "Friend_1",
        "field": "_friendlyType", "new": 3}]


@pytest.mark.parametrize("name", [
    "npcfriendlyinfo.pabgb", "npcfriendlyinfo.dlc_01.staticinfobody"])
def test_a_set_is_served_at_the_dlcs_own_path(tmp_path, pinned, name):
    env = _game(tmp_path, MADE_UP)
    ok, errors, warnings = _apply(env, _mod((name, SET)))
    assert ok and not errors, errors
    assert not warnings
    got = _served(env)
    # Only the body changed, so only it is served.
    assert [p.rsplit("/", 1)[-1] for p in got] == [
        "npcfriendlyinfo.dlc_01.staticinfobody"]
    pair = _pair_of(env, "npcfriendlyinfo", MADE_UP)
    assert _values("npcfriendlyinfo", pair, FRIEND)["_friendlyType"] == 3
    manifest = (env["game"] / "bin64" / "cdumm" / "manifest.tsv")
    if manifest.is_file():
        assert f"{BIN}/npcfriendlyinfo.dlc_01.staticinfobody" \
            in manifest.read_text(encoding="utf-8")


SLOTS = "_levelDataList[0]._openWorkerSlotCountList"
TAGS = "_managementGimmickTagNameList"


def test_a_row_of_two_numbers_takes_no_plain_number(pinned):
    """Three lists hold two 4-byte numbers a row: one number for a whole
    row would change both."""
    for stem, key, field in (("factionmanagement", 700, f"{SLOTS}[0]"),
                             ("factionmanagement", 700, f"{TAGS}[0]"),
                             ("managementbuffinfo", 601,
                              "_buffWrapper.value.value[0]")):
        for f, new in ((field, 2), (field[:-3], [2])):
            _t, why = _build(stem, {"op": "set", "key": key, "field": f,
                                    "new": new})
            assert len(why) == 1, (stem, f)


def test_each_half_of_such_a_row_is_set_by_its_name(pinned):
    table, why = _build(
        "factionmanagement",
        {"op": "set", "key": 700, "field": f"{SLOTS}[0].open_slot_count",
         "new": 4},
        {"op": "set", "key": 700, "field": f"{TAGS}[0].name_local_string_info",
         "new": 106425126},
        {"op": "list_append", "key": 700, "field": SLOTS,
         "new": {"worker_spawn_data_key": 5, "open_slot_count": 6}})
    assert not why, why
    assert _py(table, 700, "_levelDataList[0].m4") == [
        {"m0": WORKER, "m1": 4}, {"m0": WORKER + 1, "m1": 1},
        {"m0": 5, "m1": 6}]
    assert _py(table, 700, TAGS) == [{"m0": TAG, "m1": 106425126}]
    table, why = _build(
        "managementbuffinfo", {
            "op": "set", "key": 601,
            "field": "_buffWrapper.value.value[0].level", "new": 5})
    assert not why, why
    assert _py(table, 601, "_buffWrapper.value.value") == [
        {"m0": 1000342, "m1": 5}]


def test_the_exes_names_of_nested_members_work(pinned):
    table, why = _build(
        "managementbuffinfo",
        {"op": "list_append", "key": 600,
         "field": "_buffWrapper.value.value[0]._characterInfoList",
         "new": 78},
        {"op": "set", "key": 600,
         "field": "_buffWrapper.value.value[0]._summonCount", "new": 3})
    assert not why, why
    row, = _py(table, 600, "_buffWrapper.value.value")
    assert row == {"m0": [77, 78], "m1": [], "m2": 5, "m3": 3, "m4": 0}
    table, why = _build("factionmanagement", {
        "op": "set", "key": 700, "field": "_levelDataList[0]."
        "_countConditionList[0]._gameEventExecuteData._gameEventType",
        "new": 98})
    assert not why, why
    assert _py(table, 700, "_levelDataList[0].m11[0].m3") == {
        "m0": 98, "m1": 0, "m2": 0, "m3": 0}


def test_a_change_naming_a_refused_new_synergy_is_refused(tmp_path, pinned):
    """A buff's synergy is a managementneedssynergyinfo key (REFS), also
    where another table has a record of that number."""
    from cdumm.engine import format3_207 as E
    from cdumm.engine import format3_207_catalog as CAT
    cat = CAT.catalog_for("managementbuffinfo", "2.07.02")
    assert cat.get("_buffWrapper.value<2>.pre.m1") \
        == ("managementneedssynergyinfo",)
    assert cat.get("_buffWrapper.value<1>.value[].m2") is CAT.UNKNOWN
    assert "managementneedssynergyinfo" in E.ref_targets(
        "managementbuffinfo", None, "2.07.02")
    env = _game(tmp_path, MADE_UP)
    # 700 is a factionmanagement record; the synergy 700 can't be made.
    _ok, errors, warnings = _apply(env, _mod(
        ("managementneedssynergyinfo.pabgb", [
            {"op": "clone_record", "source_key": 500, "new_key": 700,
             "new_name": "New", "patches": [{"field": "_nothing",
                                             "new": 1}]}]),
        ("managementbuffinfo.pabgb", [
            {"op": "set", "key": 601, "entry": "Buff_3",
             "field": "_buffWrapper.pre.needs_synergy_info", "new": 700},
            {"op": "set", "key": 600, "entry": "Buff_1",
             "field": "_buffWrapper.pre.needs_synergy_info", "new": 501}])))
    said = "\n".join(errors + warnings)
    assert "Buff_3" in said and "700" in said, said
    pair = _pair_of(env, "managementbuffinfo", MADE_UP)
    table = _table_of("managementbuffinfo", *pair)
    assert _py(table, 601, "_buffWrapper.value.pre.m1") == 500
    assert _py(table, 600, "_buffWrapper.value.pre.m1") == 501


@pytest.mark.parametrize("op, value", [
    ("set", 1e40), ("set", 10 ** 400), ("set", float("nan")),
    ("set", float("inf")), ("add", 1e39), ("add", 10 ** 400),
    ("scale", 1e300), ("scale", float("nan"))])
def test_a_number_a_float_cant_hold_is_refused_alone(pinned, op, value):
    """It raised before, which cost every change to the table."""
    at = {"op": op, "key": 700, "field": "_levelDataList[0]._traffic",
          ("factor" if op == "scale" else "new"): value}
    table, why = _build(
        "factionmanagement", at,
        {"op": "set", "key": 700, "field":
         "_levelDataList[0]._housingPresetRefundRate", "new": 1.5})
    assert len(why) == 1 and ("too large" in why[0]
                              or "can hold" in why[0]), why
    assert _py(table, 700, "_levelDataList[0].m6") \
        == struct.unpack("<I", struct.pack("<f", 1.5))[0]
    assert _py(table, 700, "_levelDataList[0].m5") \
        == struct.unpack("<I", struct.pack("<f", 0.8))[0]


@pytest.mark.parametrize("value", [1e400, 10 ** 400])
def test_scaling_a_whole_number_past_any_is_refused_alone(pinned, value):
    table, why = _build(
        "managementbuffinfo",
        {"op": "scale", "key": 601, "field": "_duration", "factor": value},
        {"op": "set", "key": 600, "field": "_duration", "new": 5})
    assert len(why) == 1
    assert _py(table, 600, "_duration") == 5
    assert _py(table, 601, "_duration") == 2000


def test_a_friendly_records_key_is_its_two_characters(pinned):
    stem = "npcfriendlyinfo"
    new = 99 << 32 | 8
    clone = {"op": "clone_record", "source_key": FRIEND,
             "new_name": "Friend_New"}
    chars = [{"field": "_fromCharacterInfo", "new": 99},
             {"field": "_toCharacterInfo", "new": 8}]
    keep = {"op": "set", "key": FRIEND, "field": "_friendlyType", "new": 3}
    for bad, key in (
            ({"op": "set", "key": FRIEND, **chars[1]}, 41 << 32 | 8),
            ({"op": "set", "key": FRIEND, **chars[0]}, 99 << 32 | 7),
            ({**clone, "new_key": 60001}, FRIEND),
            ({**clone, "new_key": 60001, "patches": chars}, new)):
        table, why = _build(stem, bad, keep)
        assert len(why) == 1 and f"whose key is {key}." in why[0], why
        assert [r.key for r in table.records] == [
            40 << 32 | 7, FRIEND, 42 << 32 | 7]
        assert _py(table, FRIEND, "_friendlyType") == 3
        assert _py(table, FRIEND, "_toCharacterInfo") == 7
        assert _py(table, FRIEND, "_fromCharacterInfo") == 41
    # with its own key, the characters in the clone or set after it
    for intents in (
            [{**clone, "new_key": new, "patches": chars}],
            [{**clone, "new_key": new},
             *({"op": "set", "key": new, "entry": "Friend_New", **c}
               for c in chars)]):
        table, why = _build(stem, *intents)
        assert not why, why
        assert _py(table, new, "_toCharacterInfo") == 8
        assert _py(table, new, "_fromCharacterInfo") == 99


def test_a_buff_kinds_names_hold_for_that_kind_only(pinned):
    _t, why = _build("managementbuffinfo", {
        "op": "set", "key": 601,
        "field": "_buffWrapper.value.value[0]._spawnRate", "new": 5})
    assert len(why) == 1 and "_spawnRate" in why[0]
    _t, why = _build("managementbuffinfo", {
        "op": "set", "key": 600, "field": "_buffWrapper.value.value[0].level",
        "new": 5})
    assert len(why) == 1 and "level" in why[0]


def test_records_and_lists_change_too_and_two_mods_compose(tmp_path, pinned):
    env = _game(tmp_path, MADE_UP)
    ok, errors, warnings = _apply(
        env,
        _mod(("npcfriendlyinfo.pabgb", SET + [
            {"op": "clone_record", "source_key": FRIEND,
             "new_key": 99 << 32 | 7, "new_name": "Friend_New",
             "patches": [{"field": "_friendlyType", "new": 5},
                         {"field": "_fromCharacterInfo", "new": 99}]},
            {"op": "delete_record", "key": 40 << 32 | 7,
             "entry": "Friend_0"}])),
        _mod(("managementneedssynergyinfo.pabgb", [
            {"op": "array_append", "key": 500, "entry": "Synergy_0",
             "field": "_bonusDataList[0]._managementBuffInfoList",
             "value": 13},
            {"op": "set", "key": 501, "entry": "Synergy_1",
             "field": "_bonusDataList[0].count", "new": 8}])))
    assert ok and not errors, errors
    assert not warnings, warnings
    assert len(_served(env)) == 4
    body, header = _pair_of(env, "npcfriendlyinfo", MADE_UP)
    fr = parse_header_206(header, body)
    assert {e.key for e in fr.entries} == {FRIEND, 42 << 32 | 7, 99 << 32 | 7}
    assert [struct.unpack_from("<I", body, e.offset + 8)[0]
            for e in fr.entries] == [0, 1, 2]
    assert _values("npcfriendlyinfo", (body, header),
                   99 << 32 | 7)["_friendlyType"] == 5
    pair = _pair_of(env, "managementneedssynergyinfo", MADE_UP)
    want = {500: (2, [11, 12, 13]), 501: (8, [11, 12])}
    for key, (count, buffs) in want.items():
        row, = _values("managementneedssynergyinfo", pair,
                       key)["_bonusDataList"].children
        assert row.children[0].value == count
        assert [c.value for c in row.children[1].children] == buffs


def test_without_the_dlc_its_changes_are_left_out_by_name(tmp_path, pinned):
    """Another mod's byte patch still applies, and nothing under the DLC's
    name is served."""
    env = _game(tmp_path, None)
    other = {"name": "Speed", "patches": [{
        "game_file": "ui/hud/config.xml",
        "changes": [{"offset": env["xml_plain"].index(b"100"),
                     "original": b"100".hex(), "patched": b"900".hex()}]}]}
    ok, errors, warnings = _apply(env, _mod(("npcfriendlyinfo.pabgb", SET)),
                                  other)
    assert ok and not errors, errors
    assert any("'Mod 0'" in w and "npcfriendlyinfo" in w and DLC in w
               and MISSING in w for w in warnings), warnings
    got = _served(env)
    assert len(got) == 1 and b"<speed>900" in next(iter(got.values()))


def test_a_mod_that_only_changes_a_missing_dlc_says_so(tmp_path, pinned):
    env = _game(tmp_path, None)
    _ok, errors, warnings = _apply(env,
                                   _mod(("npcfriendlyinfo.pabgb", SET)))
    said = "\n".join(errors + warnings)
    assert MISSING in said and "change only tables that belong to a DLC" \
        in said, said
    assert "has a new layout on this game version" not in said
    assert _served(env) == {}


@pytest.mark.parametrize("name", [
    "npcfriendlyinfo.pabgb", "npcfriendlyinfo.pabgh",
    f"{BIN}/npcfriendlyinfo.dlc_01.staticinfobody"])
def test_a_byte_patch_to_a_missing_dlcs_table_is_left_out_by_name(
        tmp_path, pinned, name):
    body = MADE_UP["npcfriendlyinfo"][0]
    old = {"name": "Old", "patches": [{"game_file": name, "changes": [
        {"offset": len(body) - 1, "original": "01", "patched": "03"}]}]}

    def told(env: dict, *mods: dict) -> list[str]:
        _ok, errors, warnings = _apply(env, *mods)
        said = "\n".join(errors + warnings)
        assert "Byte-patch mod 'Mod 0': 1 change(s) to " \
            "'npcfriendlyinfo.pabgb' left out" in said, said
        assert MISSING in said and "Fix Everything" not in said, said
        return list(_served(env).values())
    for n in "ab":
        (tmp_path / n).mkdir()
    env = _game(tmp_path / "a", None)
    assert told(env, old) == []
    env = _game(tmp_path / "b", None)
    other = {"name": "Speed", "patches": [{
        "game_file": "ui/hud/config.xml",
        "changes": [{"offset": env["xml_plain"].index(b"100"),
                     "original": b"100".hex(), "patched": b"900".hex()}]}]}
    got, = told(env, old, other)
    assert b"<speed>900" in got


def test_getting_the_dlc_later_runs_the_apply_again(tmp_path, pinned):
    from cdumm.engine.apply_engine import ApplyWorker
    env = _game(tmp_path, None)

    def fingerprint() -> str:
        from cdumm.storage.database import Database
        w = ApplyWorker(env["game"], env["vanilla"], env["db_path"])
        w._db = Database(env["db_path"])
        w._db.initialize()
        w._runtime_root = env["game"] / "bin64" / "cdumm"
        try:
            return w._compute_apply_fingerprint()
        finally:
            w._db.close()
    before = fingerprint()
    d = env["game"] / "dlc" / DLC / "0008"
    d.mkdir(parents=True)
    (d / "0.pamt").write_bytes(b"x")
    assert fingerprint() != before


def test_a_table_that_isnt_the_pinned_one_is_refused(tmp_path, pinned):
    body, header = MADE_UP["npcfriendlyinfo"]
    env = _game(tmp_path, {**MADE_UP, "npcfriendlyinfo": (
        body[:-1] + b"\x07", header)})
    _ok, errors, warnings = _apply(env, _mod(("npcfriendlyinfo.pabgb", SET)))
    assert _served(env) == {}
    assert "npcfriendlyinfo" in "\n".join(errors + warnings)


def test_the_final_gate_builds_the_pair_again(tmp_path, pinned):
    """A pair the op log doesn't give is refused whole."""
    env = _game(tmp_path, MADE_UP)
    body, header = MADE_UP["npcfriendlyinfo"]
    with pytest.raises(ra.RuntimeApplyRefused, match="npcfriendlyinfo"):
        ra.plan_dlc_only_tables(env["game"], [{
            "stem": "npcfriendlyinfo", "body": body[:-1] + b"\x07",
            "header": header, "mods": ["x"], "ops": []}])
    with pytest.raises(ra.RuntimeApplyRefused, match="isn't a table only"):
        ra.plan_dlc_only_tables(env["game"], [{
            "stem": "iteminfo", "body": b"", "header": b"", "mods": [],
            "ops": []}])


def test_routes_that_change_game_files_leave_the_table_out(tmp_path, pinned):
    from cdumm.engine.apply_engine import (
        DLC_ONLY_ROUTE_WHY,
        _expand_format3_into_synth_data,
    )
    from cdumm.storage.database import Database
    env = _game(tmp_path, MADE_UP)
    src = env["cdmods"] / "src"
    src.mkdir()
    _add_json_mod(env["db_path"], src, "Friends",
                  _mod(("npcfriendlyinfo.pabgb", SET)))
    db = Database(env["db_path"])
    db.initialize()
    try:
        for out in (None, []):
            synth, warned, refused = {"patches": []}, [], []
            _expand_format3_into_synth_data(
                synth, db, env["vanilla"], env["game"],
                lambda *a: None, lambda *a: None, warnings_out=warned,
                refused_206_out=refused, dlc_only_out=out)
            assert synth["patches"] == []
            if out is None:
                assert len(warned) == 1 and DLC_ONLY_ROUTE_WHY in warned[0]
                assert "'Friends'" in warned[0]
                assert refused[0]["target"] == "npcfriendlyinfo.pabgb"
            else:
                assert not warned and not refused
                assert [t["stem"] for t in out] == ["npcfriendlyinfo"]
                assert out[0]["mods"] == ["Friends"] and out[0]["ops"]
    finally:
        db.close()


def _import(env: dict, tmp_path: Path, mod: dict):
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    src = tmp_path / "friends.field.json"
    src.write_text(json.dumps(mod), encoding="utf-8")
    db = Database(env["db_path"])
    db.initialize()
    try:
        res = import_from_natt_format_3(src, env["game"], db,
                                        SnapshotManager(db), env["deltas"])
        rows = db.connection.execute(
            "SELECT file_path, byte_start, byte_end, entry_path "
            "FROM mod_deltas ORDER BY id").fetchall()
    finally:
        db.close()
    return res, rows


def test_a_mod_imports_and_its_row_names_no_dlc_archive(tmp_path, pinned):
    env = _game(tmp_path, MADE_UP)
    res, rows = _import(env, tmp_path, _mod(
        ("npcfriendlyinfo.pabgb", SET),
        ("managementneedssynergyinfo.pabgb", [
            {"op": "set", "key": 501, "entry": "Synergy_1",
             "field": "_bonusDataList[0].count", "new": 8}])))
    assert not res.error, res.error
    assert rows == [("0008/0.paz", None, None, "npcfriendlyinfo.pabgb"),
                    ("0008/0.paz", None, None,
                     "managementneedssynergyinfo.pabgb")]
    from cdumm.storage.database import Database
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors, errors
    assert not warnings, warnings
    assert len(_served(env)) == 2


def test_import_says_when_the_game_lacks_the_dlc(tmp_path, pinned):
    env = _game(tmp_path, None)
    res, rows = _import(env, tmp_path, _mod(("npcfriendlyinfo.pabgb", SET)))
    assert MISSING in res.error and not rows


def test_a_bad_change_is_refused_at_import(tmp_path, pinned):
    from cdumm.engine.format3_handler import _parse_intents_block
    from cdumm.engine.import_handler import validate_format3_target
    env = _game(tmp_path, MADE_UP)
    got = validate_format3_target(
        "npcfriendlyinfo.pabgb",
        _parse_intents_block(SET + [{**SET[0], "new": 999},
                                    {**SET[0], "field": "_nothing"}]),
        env["game"])
    assert len(got.supported) == 1 and len(got.skipped) == 2


def test_the_dlcs_folder_and_its_tables_are_read(tmp_path, pinned):
    env = _game(tmp_path, MADE_UP)
    # What the DLC folder holds: here the table itself, not a copy.
    assert ra.dlc_copy_tables(env["game"], "npcfriendlyinfo") == [
        (DLC, *MADE_UP["npcfriendlyinfo"])]
    assert ra.dlc_copy_tables(env["game"], "iteminfo") == []
    assert ra.installed_dlcs(env["game"]) == [DLC]
    assert ra.dlc_only_pair(env["game"], "npcfriendlyinfo.pabgb") \
        == MADE_UP["npcfriendlyinfo"]
    assert ra.dlc_only_pair(env["game"], "iteminfo.pabgb") is None


def test_the_messages_are_translated_everywhere(monkeypatch):
    from cdumm import i18n
    why = ra.dlc_only_missing(None, "npcfriendlyinfo.pabgb")
    texts = [f"{what} 'npcfriendlyinfo.pabgb' left out: {why}"
             for what in ("Format 3 mod 'Made up': 2 intent(s) on",
                          "Byte-patch mod 'Made up': 2 change(s) to")]
    left = "Mod 'Made up': its whole npcfriendlyinfo table was left out: "
    from cdumm.engine.apply_engine import DLC_ONLY_ROUTE_WHY
    texts += [f"{left}{DLC_ONLY_ROUTE_WHY}",
              f"{left}{why}. The rest of the mod was applied.",
              (f"{left}{why}. Its card holds nothing else, so nothing was "
               f"applied for this mod.")]
    try:
        for code, _name in i18n.available_languages():
            i18n.load(code)
            for said in texts:
                out = i18n.localize(said)
                assert "Made up" in out and "npcfriendlyinfo" in out, code
                if code != "en":
                    assert "left out" not in out and MISSING not in out, code
    finally:
        i18n.load("en")


# ── a real copy of game 2.07.03 ──────────────────────────────────────────


GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")
if not (GAME / "0008").is_dir() and (GAME / "packages" / "0008").is_dir():
    GAME = GAME / "packages"
needs_dlc = pytest.mark.skipif(
    not (GAME / "dlc" / DLC / "0008" / "0.pamt").is_file(),
    reason="set CDUMM_GAME_DIR to a game 2.07.03 install with dlc_01 "
           "(read only)")


@pytest.fixture(scope="module")
def real() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.engine.v2_to_format3 import _load_vanilla_table
    out = {s: ra.dlc_only_pair(GAME, s) for s in SIX[1:]}
    out[SIX[0]] = tuple(_load_vanilla_table(GAME, SIX[0] + ext)
                        for ext in (".pabgb", ".pabgh"))
    return out


@needs_dlc
@pytest.mark.parametrize("stem", SIX)
def test_every_record_decodes_and_encodes_to_its_own_bytes(real, stem):
    body, header = real[stem]
    lazy, why = open_lazy(stem, body, header)
    assert lazy is not None, why
    table = _table_of(stem, body, header)
    key_size = C.layout_fields(stem, "2.07.02")[1]
    fr = parse_header_206(header, body)
    assert len(table.records) == len(fr.entries) > 0
    end = 0
    for i, (e, r) in enumerate(zip(fr.entries, table.records)):
        assert e.offset == end and r.ordinal == i
        end = e.offset + e.size
        head = len(body[e.offset:end]) - len(
            table.tree(r.key).encode(fresh=True))
        assert body[e.offset + head:end] \
            == table.tree(r.key).encode(fresh=True)
        assert head == key_size + 4
    assert end == len(body)


@needs_dlc
def test_the_real_tables_are_served_changed_and_read_back(tmp_path, real):
    """A value, a list and a cloned record in each of the six."""
    base = {SIX[0]: real[SIX[0]]}
    dlc = {s: real[s] for s in SIX[1:]}
    env = _game(tmp_path, dlc, base)

    def first(stem: str):
        lz, why = open_lazy(stem, *real[stem])
        assert lz is not None, why
        r = lz.table.records[0]
        return r.key, lz.entry_name(r.key)

    lists = {
        "dyeingcolorpalleteinfo": {
            "field": "_dyeingColorGroupList[0]._name", "new": "Made_Up"},
        "factionmanagement": {
            "field": "_levelDataList[0]._traffic", "new": 1.25},
        "managementneedssynergyinfo": {
            "field": "_bonusDataList[0]._count", "new": 9},
        "npcfriendlyinfo": {"field": "_friendlyType", "new": 2},
        "npcnameinfo": {
            "field": "_npcFirstNameData._nameList[0]._genderType", "new": 1},
        "managementbuffinfo": {"field": "_duration", "new": 1234567}}
    targets = []
    new_keys = dict.fromkeys(SIX, 60001)
    for stem in SIX:
        key, entry = first(stem)
        clone = {"op": "clone_record", "source_key": key,
                 "new_key": 60001, "new_name": "Made_Up_Record"}
        if stem == "npcfriendlyinfo":
            # its key is the two characters: the first pair, the other way
            to, frm = key & 0xFFFFFFFF, key >> 32
            new_keys[stem] = clone["new_key"] = to << 32 | frm
            clone["patches"] = [
                {"field": "_fromCharacterInfo", "new": to},
                {"field": "_toCharacterInfo", "new": frm}]
        targets.append((f"{stem}.pabgb", [
            {"op": "set", "key": key, "entry": entry, **lists[stem]},
            clone]))
    ok, errors, warnings = _apply(env, _mod(*targets))
    assert ok and not errors, errors
    assert not warnings, warnings
    got = _served(env)
    assert len(got) == 12
    for stem in SIX:
        tail = "" if stem == SIX[0] else f".{DLC}"
        pair = tuple(next(b for p, b in got.items() if p.endswith(
            f"/{stem}{tail}.staticinfo{x}")) for x in ("body", "header"))
        old = parse_header_206(real[stem][1], real[stem][0]).entries
        new = parse_header_206(pair[1], pair[0]).entries
        assert {e.key for e in new} == {*(e.key for e in old),
                                        new_keys[stem]}, stem
        table = _table_of(stem, *pair)
        for e in new:
            table.tree(e.key)
        # Every record no intent named keeps its bytes.
        # (but its position, the u32 after the key).
        at = {e.key: e for e in new}
        head = C.layout_fields(stem, "2.07.02")[1] + 4
        for a in old[1:]:
            b = at[a.key]
            assert real[stem][0][a.offset + head:a.offset + a.size] \
                == pair[0][b.offset + head:b.offset + b.size], stem


@needs_dlc
def test_every_friendly_records_key_is_its_two_characters(real):
    table = _table_of("npcfriendlyinfo", *real["npcfriendlyinfo"])
    assert len(table.records) == 153
    for r in table.records:
        assert r.key == _py(table, r.key, "_fromCharacterInfo") << 32 \
            | _py(table, r.key, "_toCharacterInfo")


@needs_dlc
def test_a_worker_slot_row_and_a_tag_name_are_two_numbers(real):
    """Setting only the count keeps the worker's key, on the game's own
    rows, whose keys are workers' _spawnDataKeys."""
    stem = "factionmanagement"
    table = _table_of(stem, *real[stem])
    workers = {w["m6"] for r in table.records
               for w in _py(table, r.key, "_workerDataList")}
    rows = [(r.key, f"_levelDataList[{i}].", row) for r in table.records
            for i, lv in enumerate(_py(table, r.key, "_levelDataList"))
            for row in lv["m4"]]
    assert len(rows) == 97 and {row["m0"] for *_a, row in rows} <= workers
    assert {row["m1"] for *_a, row in rows} == {1, 2}
    key, at, was = rows[0]
    new, why = _build(stem, {
        "op": "set", "key": key, "new": was["m1"] + 1, "field":
        at + "_openWorkerSlotCountList[0].open_slot_count"}, pair=real[stem])
    assert not why, why
    assert _py(new, key, at + "m4[0]") == {**was, "m1": was["m1"] + 1}


@needs_dlc
def test_an_order_branch_is_set_by_the_exes_names(real):
    stem = "factionmanagement"
    table = _table_of(stem, *real[stem])
    key, lst, i, j = next(
        (r.key, f, i, j) for r in table.records
        for f in ("_customerDataList", "_workerDataList")
        for i, row in enumerate(_py(table, r.key, f))
        for j, order in enumerate(row["m0"]) if order["m13"])
    at = f"{lst}[{i}]._orderList[{j}].m13[0]"
    new, why = _build(stem, {"op": "set", "key": key,
                             "field": f"{at}._branchOrderKey", "new": 9},
                      pair=real[stem])
    assert not why, why
    was = _py(table, key, at.replace("_orderList", "m0"))
    assert _py(new, key, at.replace("_orderList", "m0")) == {**was, "m1": 9}


@needs_dlc
def test_every_reference_listed_for_the_new_tables_resolves(real):
    """REFS for them: each non-zero value is a key of the table named."""
    import re

    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.format3_207_refs import REFS
    from cdumm.engine.json_patch_handler import _extract_from_paz
    want = {r.target for s in SIX for r in REFS.get(s, {}).values()}
    keys: dict[str, set[int]] = {t: set() for t in want}
    for folder, tail in (("0008", ""), (f"dlc/{DLC}/0008", f".{DLC}")):
        by = {e.path.rsplit("/", 1)[-1].lower(): e for e in parse_pamt(
            str(GAME / folder / "0.pamt"), paz_dir=str(GAME / folder),
            full_paths=True)}
        for t in want:
            b = by.get(f"{t}{tail}.staticinfobody")
            if b is not None:
                h = by[f"{t}{tail}.staticinfoheader"]
                keys[t] |= {e.key for e in parse_header_206(
                    _extract_from_paz(h), _extract_from_paz(b)).entries}
    seen = 0
    for stem in SIX:
        refs = dict(REFS.get(stem, {}))
        table = _table_of(stem, *real[stem])
        for r in table.records:
            for path, n in C.iter_paths(table.tree(r.key)):
                ref = refs.get(re.sub(r"\[\d+\]", "[]", path))
                if ref is not None and n.children is None and n.value:
                    assert n.value in keys[ref.target], (stem, path, n.value)
                    seen += 1
    assert seen > 2000
