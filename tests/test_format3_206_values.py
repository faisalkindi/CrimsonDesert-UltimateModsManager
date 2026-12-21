"""Format 3 "set" intents write values into game 2.06 tables (#458).

Game 2.06 frames every table ``[key][u32 ordinal][payload]`` and keeps
the names and sizes in the .pabgh (``semantic.table_frame``). The
generic Format 3 set path now writes into a 2.06 table when:

* the table is on ``schemas/layouts/writable/2.06.json``, and the
  table's .pabgb and .pabgh are byte for byte the ones that list was
  measured on (sha256 and size): there the 2.04.08 layout tiles every
  record, every record's u32 is its position, and the 2.06 executable
  reads exactly the layout's fields for the class;
* the intent sets one top-level field to a value of the same encoded
  width: a whole number that fits a fixed-width integer, or a CString of
  the same byte length.

Anything else is refused with a reason, and nothing about the table
changes size. The tests use the real 2.06 tables committed in
fixtures/vanilla_b26949954, which are the pinned bytes.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_apply import expand_format3_into_aggregated
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.json_patch_handler import _apply_byte_patches
from cdumm.semantic import pabgb_types as PT
from cdumm.semantic.build_layouts import schema_for_bytes
from cdumm.semantic.parser import parse_records_display
from cdumm.semantic.record_header import IndexEntry
from cdumm.semantic.table_frame import (
    Frame206,
    build_header_206,
    is_frame_206,
    ordinals_are_positions,
    parse_header_206,
    patch_header_206,
    payload_start,
)
from cdumm.storage.database import Database

_FX = Path(__file__).resolve().parent / "fixtures"
_206 = "vanilla_b26949954"
#: Game 2.06.1 (Steam build 27031466) fixtures: 2.06 framing too, not "older".
_2061 = "vanilla_b27031466"
_TABLES_206 = ("equipslotinfo", "fieldlevelnametableinfo", "gamestartinfo",
               "keymap", "regioninfo", "relationinfo", "statusgroupinfo",
               "validscheduleaction", "vehicleinfo", "wantedinfo")
_LISTED = (
    "activitypresetinfo", "allygroupinfo", "bankinfo", "board", "buffinfo",
    "detectinfo", "dyecolorgroupinfo", "equipslotinfo",
    "factionspawndatainfo", "failmessageinfo", "fieldinfo",
    "fieldlevelnametableinfo", "gamestartinfo", "gameversiondatainfo",
    "globalgameevent", "inventory", "keymap", "minigamedatainfo",
    "npcactivityinfo", "regioninfo", "skillgroupinfo", "statusgroupinfo",
    "statusinfo", "validscheduleaction", "vehicleinfo", "wantedinfo",
)
_POLICY_PATH = (Path(__file__).resolve().parents[1] / "schemas" / "layouts"
                / "writable" / "2.06.json")


def _load(folder: str, stem: str) -> tuple[bytes, bytes]:
    d = _FX / folder
    return (zlib.decompress((d / f"{stem}.pabgb.zlib").read_bytes()),
            zlib.decompress((d / f"{stem}.pabgh.zlib").read_bytes()))


def _older_fixtures() -> list[tuple[str, str]]:
    out = []
    for d in sorted(_FX.iterdir()):
        if not d.is_dir() or d.name in (_206, _2061):
            continue
        for p in sorted(d.glob("*.pabgh.zlib")):
            stem = p.name[:-len(".pabgh.zlib")]
            if (d / f"{stem}.pabgb.zlib").exists():
                out.append((d.name, stem))
    return out


def _fields(stem: str, body: bytes, header: bytes, key: int):
    """``[(name, descriptor, body offset, length)]`` of record ``key``,
    walked with the 2.04.08 layout from its first payload byte."""
    pin = F.load_policy().tables[stem]
    frame = parse_header_206(header, body, pin.key_size)
    e = frame.by_key()[key]
    schema = schema_for_bytes(stem, body, header)
    p = payload_start(frame, e)
    out = []
    for f in schema.fields:
        n = PT.consume_bytes(f.type_descriptor, body, p, e.offset + e.size)
        out.append((f.name, f.type_descriptor, p, n))
        p += n
    assert p == e.offset + e.size
    return out


def _intent(key, field, new, op="set", entry="", **kw) -> Format3Intent:
    return Format3Intent(entry=entry, key=key, field=field, op=op, new=new,
                         **kw)


def _apply(body: bytes, changes: list[dict]) -> bytes:
    buf = bytearray(body)
    applied, mismatched, _ = _apply_byte_patches(buf, changes,
                                                 vanilla_data=body)
    assert (applied, mismatched) == (len(changes), 0)
    return bytes(buf)


def _expand(tmp_path, target: str, intents: list[dict], body: bytes,
            header: bytes, calls: list | None = None):
    """One Format 3 mod through the real expansion, in memory."""
    mod = {"modinfo": {"title": "M", "version": "1", "author": "t",
                       "description": "t"},
           "format": 3, "target": target, "intents": intents}
    src = tmp_path / "m.json"
    src.write_text(json.dumps(mod), encoding="utf-8")
    db = Database(tmp_path / "t.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "json_source) VALUES (1, 'M', 'paz', 1, 1, ?)", (str(src),))
    db.connection.commit()
    aggregated: dict = {}
    warnings: list[str] = []

    def extractor(t):
        if calls is not None:
            calls.append(t)
        return body, header

    expand_format3_into_aggregated(aggregated, {}, db, extractor,
                                   warnings_out=warnings)
    db.close()
    return aggregated, warnings


# ── table_frame ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("stem", _TABLES_206)
def test_frame_parse_build_patch_identity(stem):
    body, header = _load(_206, stem)
    frame = parse_header_206(header, body)
    assert frame is not None
    assert is_frame_206(body, header)
    assert ordinals_are_positions(body, frame)
    assert build_header_206(frame) == header
    same = {e.key: (e.offset, e.size) for e in frame.entries}
    assert patch_header_206(header, frame, same) == header
    # With the key width given, the same frame.
    assert parse_header_206(header, body, frame.key_size) == frame
    for e in frame.entries:
        assert payload_start(frame, e) == e.offset + frame.key_size + 4


def test_frame_patch_moves_only_offsets_and_sizes():
    body, header = _load(_206, "wantedinfo")
    frame = parse_header_206(header, body)
    moved = {e.key: (e.offset + 3, e.size + 1) for e in frame.entries}
    out = patch_header_206(header, frame, moved)
    rebuilt = build_header_206(Frame206(frame.count_width, frame.key_size,
                                        tuple(dataclasses.replace(
                                            e, offset=e.offset + 3,
                                            size=e.size + 1)
                                            for e in frame.entries)))
    assert out == rebuilt and len(out) == len(header)
    missing = dict(moved)
    missing.pop(frame.entries[-1].key)
    assert patch_header_206(header, frame, missing) is None


@pytest.mark.parametrize("folder,stem", _older_fixtures())
def test_frame_refuses_every_older_fixture(folder, stem):
    body, header = _load(folder, stem)
    assert parse_header_206(header, body) is None
    assert not is_frame_206(body, header)


def test_frame_refuses_corruption():
    body, header = _load(_206, "vehicleinfo")
    frame = parse_header_206(header, body)
    ks = frame.key_size
    assert parse_header_206(header + b"\0", body) is None       # header tail
    assert parse_header_206(header, body + b"\0") is None       # body tail
    assert parse_header_206(header, body[:-1]) is None
    flipped = bytearray(body)
    flipped[frame.entries[3].offset] ^= 1                       # body key
    assert parse_header_206(header, bytes(flipped)) is None
    # An offset one byte off.
    e = frame.entries[2]
    off_by_one = {x.key: (x.offset, x.size) for x in frame.entries}
    off_by_one[e.key] = (e.offset + 1, e.size)
    assert parse_header_206(patch_header_206(header, frame, off_by_one),
                            body) is None
    # The wrong key width.
    assert parse_header_206(header, body, ks + 1) is None
    # A record whose u32 isn't its position frames, but isn't a base table.
    reord = bytearray(body)
    struct.pack_into("<I", reord, frame.entries[1].offset + ks, 7)
    assert parse_header_206(header, bytes(reord)) is not None
    assert not is_frame_206(bytes(reord), header)


# ── the policy ──────────────────────────────────────────────────────────


def test_policy_loads_and_pins_the_fixtures():
    pol = F.load_policy()
    assert pol is not None and pol.game == "2.06"
    assert pol.steam_build == 26949954 and pol.layouts == "2.06"
    for stem in _LISTED:
        body, header = _load(_206, stem)
        pin = pol.tables[stem]
        assert pin.pabgb_sha256 == hashlib.sha256(body).hexdigest()
        assert pin.pabgh_sha256 == hashlib.sha256(header).hexdigest()
        assert (pin.pabgb_size, pin.pabgh_size) == (len(body), len(header))
        assert F.listed(stem)
    for stem in ("interactioninfo", "characterinfo", "formationinfo",
                 "uimaptextureinfo"):
        assert F.listed(stem) and stem not in pol.excluded
    for stem in ("detectdetailinfo", "frameeventattrgroupinfo"):
        assert not F.listed(stem) and stem in pol.excluded


def test_policy_counts():
    raw = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    assert raw["format"] == F.POLICY_FORMAT
    assert len(raw["tables"]) == 135
    assert sum(t["records"] for t in raw["tables"].values()) == 311436
    assert sum(t["settable_fields"] for t in raw["tables"].values()) == 1375


# ── writes that are accepted ────────────────────────────────────────────


def test_set_int_writes_only_that_field_and_reads_back(tmp_path):
    body, header = _load(_206, "wantedinfo")
    before = parse_records_display("wantedinfo", body, header)
    key = 518
    flds = {n: (d, o, ln) for n, d, o, ln in _fields("wantedinfo", body,
                                                    header, key)}
    desc, off, n = flds["_increasePrice"]
    assert (desc, n) == ("u64", 8)
    changes, refused = F.intents_to_changes_206(
        "wantedinfo.pabgb", body, header,
        [_intent(key, "increase_price", 4321)])
    assert refused == [] and len(changes) == 1
    c = changes[0]
    assert c["offset"] == off and c["record_key"] == key
    assert c["original"] == body[off:off + 8].hex()
    assert c["patched"] == (4321).to_bytes(8, "little").hex()
    assert "entry" not in c          # 2.06 has no name index to anchor on
    out = _apply(body, changes)
    assert len(out) == len(body)
    assert out[:off] == body[:off] and out[off + 8:] == body[off + 8:]
    after = parse_records_display("wantedinfo", out, header)
    assert after[key]["_increasePrice"] == 4321
    for k, rec in before.items():
        for f, v in rec.items():
            if (k, f) != (key, "_increasePrice"):
                assert after[k][f] == v, (k, f)
    assert schema_for_bytes("wantedinfo", out, header) is not None


def test_set_by_entry_name_when_no_key(tmp_path):
    body, header = _load(_206, "vehicleinfo")
    changes, refused = F.intents_to_changes_206(
        "vehicleinfo.pabgb", body, header,
        [_intent(0, "_maxVehicleSeat", 3, entry="BearWarMachine")])
    assert refused == [] and changes[0]["record_key"] == 16998
    out = _apply(body, changes)
    assert parse_records_display(
        "vehicleinfo", out, header)[16998]["_maxVehicleSeat"] == 3


def test_set_same_length_string_and_round_trip_on_every_listed_fixture():
    """For every listed fixture: each settable integer of its first six
    records, and each non-empty CString of any record, is changed; only
    its bytes move, the reader reads it back, and the table still tiles."""
    n_int = n_str = n_float = n_blind = 0
    for stem in _LISTED:
        body, header = _load(_206, stem)
        frame = parse_header_206(header, body)
        for i, e in enumerate(frame.entries):
            for name, desc, off, n in _fields(stem, body, header, e.key):
                old = body[off:off + n]
                if desc == "CString":
                    if n == 4:
                        continue
                    new = "X" * (n - 4) if old[4:] != b"X" * (n - 4) \
                        else "Y" * (n - 4)
                    n_str += 1
                elif desc in ("u8", "u16", "u32", "u64") and i < 6:
                    new = (int.from_bytes(old, "little") + 1) % (1 << 8 * n)
                    n_int += 1
                else:
                    continue
                changes, refused = F.intents_to_changes_206(
                    f"{stem}.pabgb", body, header, [_intent(e.key, name,
                                                            new)])
                if refused and "number type is unknown" in refused[0][1]:
                    n_blind += 1
                    continue
                if refused and "floating-point" in refused[0][1]:
                    n_float += 1
                    continue
                assert refused == [], (stem, e.key, name, refused)
                out = _apply(body, changes)
                assert len(out) == len(body)
                assert out[:off] == body[:off]
                assert out[off + n:] == body[off + n:]
                assert parse_records_display(
                    stem, out, header)[e.key][name] == new
                assert schema_for_bytes(stem, out, header) is not None
    # Across the 26 listed 2.06 fixtures: 1047 whole-number cases, 84 of
    # them on fields that hold floats (refused; 18 of those are fieldinfo's
    # three float32-pair fields on its first 6 records), 44 on fields
    # whose values are all 0 or all ones (refused, number type unknown),
    # and 31 non-empty CStrings.
    assert (n_int, n_float, n_blind, n_str) == (1047, 84, 44, 31), (
        n_int, n_float, n_blind, n_str)
    assert 0 < n_float < n_int


@pytest.mark.parametrize("stem,key,field,refused", [
    ("regioninfo", 1, "_overriedMaxHeight", True),      # -1.0f
    ("vehicleinfo", 16998, "_maxAllowableHeight", True),  # FLT_MAX
    ("vehicleinfo", 16998, "_uiMapTextureInfo", False),   # a key
    ("vehicleinfo", 16998, "_vehicleTypeNameHash", False),  # a hash
    ("wantedinfo", 262, "_increasePrice", False),         # u64 prices
    # 8 bytes holding two float32s, never a double: (-15359.0f, -9215.0f)
    # on record 1, (-65.0f, -65.0f) on others; 8 of 8 values are pairs.
    ("fieldinfo", 1, "_boundaryPositionMin", True),
    ("fieldinfo", 1, "_boundaryPositionMax", True),
])
def test_whole_numbers_are_refused_on_fields_that_hold_floats(
        stem, key, field, refused):
    body, header = _load(_206, stem)
    changes, why = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header, [_intent(key, field, 7)])
    if refused:
        assert changes == [] and "floating-point" in why[0][1]
        assert "number type is unknown" not in why[0][1]
        pair = "a double or two 32-bit floats"
        assert (pair in why[0][1]) == field.startswith("_boundary"), why
    else:
        assert why == [] and len(changes) == 1


@pytest.mark.parametrize("stem,field", [
    ("regioninfo", "_fogClearCondition"),   # 0 / -1 on 1014 of 1014
    ("statusinfo", "_buffInfo"),            # 0 / -1 on 90 of 90
    ("bankinfo", "_maxAmountForInterest"),  # 8 bytes, 0 / -1 on 2 of 2
])
def test_a_field_with_no_value_but_0_or_all_ones_is_refused(stem, field):
    body, header = _load(_206, stem)
    frame = parse_header_206(header, body)
    t, _why = F.open_table(stem, body, header)
    idx = [f.name for f in t.schema.fields].index(field)
    assert F._number_kind(t, idx) == "blind"
    for e in frame.entries:
        loc = F._locate(t, body, e, idx)
        assert body[loc[0]:loc[0] + loc[1]] in (bytes(loc[1]),
                                                b"\xff" * loc[1])
    changes, why = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header,
        [_intent(frame.entries[0].key, field, 7)])
    assert changes == [] and "number type is unknown" in why[0][1]


def test_looks_float():
    assert F._looks_float(struct.pack("<f", -1.0))
    assert F._looks_float(struct.pack("<f", 0.055))
    assert F._looks_float(struct.pack("<d", 1.5))
    for i in (0, 1, 255, 0xFFFF, (1 << 24) - 1, 0xFFFFFFFF, 0xFFFFFFFB):
        assert not F._looks_float(i.to_bytes(4, "little"))
    assert not F._looks_float(struct.pack("<f", 3.0e38))   # too big
    assert F._looks_float(bytes.fromhex("ffff7f7f"))       # FLT_MAX
    assert F._looks_float(bytes.fromhex("ffff7fff"))       # -FLT_MAX
    assert F._looks_float(struct.pack("<d", 1.7976931348623157e308))
    assert not F._looks_float(b"\x01\x02")


def test_an_8_byte_value_of_two_float32s_looks_float():
    pair = bytes.fromhex("00fc6fc600fc0fc6")      # fieldinfo key 1
    assert struct.unpack("<ff", pair) == (-15359.0, -9215.0)
    assert not F._looks_float(pair)               # not a double
    assert F._value_looks_float(pair)
    assert F._value_looks_float(struct.pack("<ff", 0.0, 5.5))
    assert F._value_looks_float(struct.pack("<d", 1.5))
    for whole in (1, 1000000, (1 << 32) + 1, 0x0000000100000001):
        assert not F._value_looks_float(whole.to_bytes(8, "little"))
    assert not F._value_looks_float(bytes(8))
    assert not F._value_looks_float(b"\xff" * 4 + bytes(4))
    assert not F._value_looks_float(struct.pack("<f", 1.0) + b"\x07\0\0\0")


def test_expand_routes_a_206_table_through_the_new_path(tmp_path):
    body, header = _load(_206, "vehicleinfo")
    calls: list = []
    agg, warnings = _expand(tmp_path, "vehicleinfo.pabgb", [
        {"key": 16998, "field": "_maxVehicleSeat", "op": "set", "new": 2},
        {"key": 16999, "field": "max_parent_link_attach_count", "op": "set",
         "new": 1},
        {"key": 16999, "field": "_maxVehicleSeat", "op": "set",
         "new": 1.5},
    ], body, header, calls)
    assert calls == ["vehicleinfo.pabgb"]           # fetched once
    assert list(agg) == ["vehicleinfo.pabgb"]       # no .pabgh change
    changes = agg["vehicleinfo.pabgb"]
    assert len(changes) == 2
    assert all(c["_source_mod_id"] == 1 for c in changes)
    out = _apply(body, changes)
    rec = parse_records_display("vehicleinfo", out, header)
    assert rec[16998]["_maxVehicleSeat"] == 2
    assert rec[16999]["_maxParentLinkAttachCount"] == 1
    assert len(warnings) == 1 and "1 of 3 intent(s)" in warnings[0]
    assert "isn't a whole number" in warnings[0]


def test_expand_on_older_bytes_keeps_the_old_path(tmp_path):
    """A listed table on 2.04.08 bytes: the 2.06 path isn't taken, the
    bytes are fetched once, and the old path's own outcome is what the
    mod gets. Both paths write nothing here, so the warning tells them
    apart: the 2.06 path would refuse the bytes as not 2.06's."""
    body, header = _load("vanilla20408", "vehicleinfo")
    calls: list = []
    agg, warnings = _expand(tmp_path, "vehicleinfo.pabgb", [
        {"key": 16998, "field": "_maxVehicleSeat", "op": "set", "new": 2},
    ], body, header, calls)
    assert calls == ["vehicleinfo.pabgb"]
    assert agg == {}
    assert warnings and not any("refused on this game version" in w
                                for w in warnings), warnings
    assert any("0 byte changes" in w for w in warnings), warnings


# ── refusals ────────────────────────────────────────────────────────────


def _refused(stem, intents, body=None, header=None, policy=None):
    if body is None:
        body, header = _load(_206, stem)
    changes, refused = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header, intents, policy=policy)
    assert changes == []
    assert len(refused) == len(intents)
    return [why for _i, why in refused]


def test_refuses_a_table_not_on_the_list():
    body, header = _load(_206, "wantedinfo")
    changes, refused = F.intents_to_changes_206(
        "detectdetailinfo.pabgb", body, header, [_intent(262, "_isBlocked", 1)])
    assert changes == [] and len(refused) == 1
    why = refused[0][1]
    # The newest policy that excludes it gives the reason (2.07.02 since it
    # shipped; detectdetailinfo isn't in 2.06, 2.06.1, 2.07, 2.07.01 or
    # 2.07.02).
    assert "isn't on CDUMM's list" in why and "isn't in game 2.07.02" in why
    assert "nothing was written" in why


def test_refuses_bytes_that_dont_match_the_pins():
    body, header = _load(_206, "wantedinfo")
    for b, h in ((body[:-1] + bytes([body[-1] ^ 1]), header),
                 (body, header[:-1] + bytes([header[-1] ^ 1])),
                 (body + b"\0", header)):
        (why,) = _refused("wantedinfo", [_intent(262, "_isBlocked", 1)],
                          b, h)
        assert "checked on" in why and "Steam build 26949954" in why


def test_refuses_when_the_policy_is_missing_or_drops_the_table():
    raw = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    del raw["tables"]["wantedinfo"]
    pol = F.policy_from_dict(raw)
    (why,) = _refused("wantedinfo", [_intent(262, "_isBlocked", 1)],
                      policy=pol)
    assert "isn't on CDUMM's list" in why


def test_refuses_a_changed_layout_class():
    raw = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    raw["tables"]["wantedinfo"]["layout_fields_sha256"] = "0" * 64
    (why,) = _refused("wantedinfo", [_intent(262, "_isBlocked", 1)],
                      policy=F.policy_from_dict(raw))
    assert "layout for WantedInfo isn't the one" in why


@pytest.mark.parametrize("new,expect", [
    (256, "doesn't fit"), (-1, "doesn't fit"), (1.5, "whole number"),
    (1.0, "whole number"), (True, "whole number"), ("1", "whole number"),
    (None, "whole number"),
])
def test_refuses_a_value_of_another_width(new, expect):
    (why,) = _refused("vehicleinfo", [_intent(16998, "_maxVehicleSeat",
                                              new)])
    assert expect in why


def test_refuses_a_string_of_another_length():
    body, header = _load(_206, "gamestartinfo")
    (why,) = _refused("gamestartinfo", [_intent(64, "_name#2", "x")])
    assert "keep the record's size" in why
    (why,) = _refused("gamestartinfo", [_intent(64, "_name#2", 5)])
    assert "isn't a string" in why
    # The same length (empty) is accepted.
    changes, refused = F.intents_to_changes_206(
        "gamestartinfo.pabgb", body, header, [_intent(64, "_name#2", "")])
    assert refused == [] and len(changes) == 1


def test_refuses_a_missing_key_and_an_ambiguous_or_wrong_name():
    (why,) = _refused("wantedinfo", [_intent(7, "_isBlocked", 1)])
    assert "no record has key 7" in why
    (why,) = _refused("vehicleinfo", [_intent(0, "_isBlocked", 1,
                                              entry="NoSuchVehicle")])
    assert "no record is named 'NoSuchVehicle' and the intent gives no key" \
        in why
    (why,) = _refused("vehicleinfo", [_intent(16998, "_isBlocked", 1,
                                              entry="Wrong")])
    assert "is named 'BearWarMachine'" in why


def test_a_key_and_a_name_of_two_records_is_refused():
    """Key 16998 is BearWarMachine and the name is record 16999's: the
    key decides which record is meant, and the two disagree, so neither
    record is written."""
    body, header = _load(_206, "vehicleinfo")
    t, _why = F.open_table("vehicleinfo", body, header)
    assert t.by_name["CarmabirdSaurusWarMachine"] == [16999]
    (why,) = _refused("vehicleinfo", [_intent(
        16998, "_maxVehicleSeat", 3, entry="CarmabirdSaurusWarMachine")])
    assert "key 16998 is named 'BearWarMachine'" in why


# ── key 0 is the parser's "no key" ──────────────────────────────────────


def test_relationinfo_fixture_is_listed_and_has_a_record_0():
    body, header = _load(_206, "relationinfo")
    pin = F.load_policy().tables["relationinfo"]
    assert pin.pabgb_sha256 == hashlib.sha256(body).hexdigest()
    assert pin.pabgh_sha256 == hashlib.sha256(header).hexdigest()
    t, why = F.open_table("relationinfo", body, header)
    assert why is None
    assert t.by_key[0].name == b"Battle"
    assert t.by_name["Override1"] == [49]


def test_a_name_only_intent_reaches_its_record_on_a_table_with_key_0(
        tmp_path):
    """The parser turns a missing key into key 0. On relationinfo record 0
    exists ('Battle'), and a name-only intent for 'Override1' has to reach
    record 49, not be read as key 0 and refused for the name."""
    body, header = _load(_206, "relationinfo")
    agg, warnings = _expand(tmp_path, "relationinfo.pabgb", [
        {"entry": "Override1", "field": "_isBlocked", "op": "set", "new": 1},
    ], body, header)
    assert warnings == []
    (c,) = agg["relationinfo.pabgb"]
    assert c["record_key"] == 49
    out = _apply(body, [c])
    rec = parse_records_display("relationinfo", out, header)
    assert rec[49]["_isBlocked"] == 1
    assert rec[0]["_isBlocked"] == parse_records_display(
        "relationinfo", body, header)[0]["_isBlocked"]


def test_record_0_is_written_only_when_named():
    body, header = _load(_206, "relationinfo")
    changes, refused = F.intents_to_changes_206(
        "relationinfo.pabgb", body, header,
        [_intent(0, "_isBlocked", 1, entry="Battle")])
    assert refused == [] and changes[0]["record_key"] == 0
    (why,) = _refused("relationinfo", [_intent(0, "_isBlocked", 1)])
    assert "without a key" in why and "'Battle'" in why
    (why,) = _refused("relationinfo", [_intent(0, "_isBlocked", 1,
                                               entry="NoSuchRelation")])
    assert "no record is named 'NoSuchRelation'" in why


def test_the_payload_name_field_is_refused_with_its_spelling():
    """gamestartinfo's layout has a payload field the game calls _name;
    the schema spells it _name#2 (the record header owns _name). A plain
    _name or name is refused and told the spelling; _name#2 is written."""
    body, header = _load(_206, "gamestartinfo")
    for field in ("_name", "name"):
        (why,) = _refused("gamestartinfo", [_intent(64, field, "")])
        assert "ambiguous" in why and "addressed as '_name#2'" in why
        assert "has no field" not in why
    changes, refused = F.intents_to_changes_206(
        "gamestartinfo.pabgb", body, header, [_intent(64, "_name#2", "")])
    assert refused == [] and len(changes) == 1


# ── the backstops, reached with doctored bytes and a re-pinned policy ───


def _repinned(stem: str, body: bytes, header: bytes):
    """The shipped policy with ``stem`` pinned to these bytes instead."""
    raw = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    raw["tables"][stem].update(
        pabgb_size=len(body), pabgh_size=len(header),
        pabgb_sha256=hashlib.sha256(body).hexdigest(),
        pabgh_sha256=hashlib.sha256(header).hexdigest())
    return F.policy_from_dict(raw)


def test_repinned_vanilla_bytes_still_open():
    body, header = _load(_206, "wantedinfo")
    t, why = F.open_table("wantedinfo", body, header,
                          _repinned("wantedinfo", body, header))
    assert why is None and t is not None


def test_open_refuses_a_record_whose_u32_isnt_its_position():
    body, header = _load(_206, "wantedinfo")
    frame = parse_header_206(header, body)
    bad = bytearray(body)
    struct.pack_into("<I", bad, frame.entries[1].offset + frame.key_size, 7)
    bad = bytes(bad)
    t, why = F.open_table("wantedinfo", bad, header,
                          _repinned("wantedinfo", bad, header))
    assert t is None and "don't frame as a table of this game version" in why


@pytest.mark.parametrize("build", [None, "2.04.08", "2.04.07"])
def test_open_refuses_a_schema_not_from_the_pinned_build(monkeypatch, build):
    body, header = _load(_206, "wantedinfo")
    real = schema_for_bytes("wantedinfo", body, header)
    fake = None if build is None else dataclasses.replace(real, build=build)
    monkeypatch.setattr(F, "schema_for_bytes", lambda *_a: fake)
    t, why = F.open_table("wantedinfo", body, header)
    assert t is None and "doesn't tile every record" in why


def test_a_failed_self_check_refuses_every_change(monkeypatch):
    body, header = _load(_206, "vehicleinfo")
    monkeypatch.setattr(F, "_self_check", lambda *_a: "self-check said no")
    changes, refused = F.intents_to_changes_206(
        "vehicleinfo.pabgb", body, header,
        [_intent(16998, "_maxVehicleSeat", 2),
         _intent(16999, "_maxVehicleSeat", 2)])
    assert changes == [] and len(refused) == 2
    assert all(why == "self-check said no" for _i, why in refused)


def test_tiles_needs_the_walk_to_end_on_the_records_end():
    body, header = _load(_206, "vehicleinfo")
    t, _why = F.open_table("vehicleinfo", body, header)
    e = t.by_key[16998]
    assert F._tiles(t, body, e)
    longer = dataclasses.replace(e, size=e.size + 1)
    assert not F._tiles(t, body, longer)


def test_frame_refuses_two_count_widths_that_both_fit(monkeypatch):
    """With the key width given, exactly one count width may read the
    header; two that both fit are None, not the first of them."""
    import cdumm.semantic.table_frame as TF
    body, header = _load(_206, "wantedinfo")
    frame = parse_header_206(header, body)
    monkeypatch.setattr(TF, "_read_206", lambda *_a: frame.entries)
    monkeypatch.setattr(TF, "_body_fits", lambda *_a: True)
    assert parse_header_206(header, body, frame.key_size) is None


def test_refuses_what_would_change_a_records_size_or_shape():
    whys = _refused("vehicleinfo", [
        _intent(16998, "_maxVehicleSeat", 1, op="delete_record"),
        _intent(16998, "_maxVehicleSeat", 1, op="array_append"),
        _intent(16998, "_maxVehicleSeat", 1, op="scale"),
        _intent(0, "_maxVehicleSeat", 1, match={"_isBlocked": 0}),
        _intent(16998, "_maxVehicleSeat", "02", old="01"),
        _intent(16998, "_list[0].x", 1),
        _intent(16998, "_noSuchField", 1),
    ])
    assert "op 'delete_record'" in whys[0]
    assert "op 'array_append'" in whys[1] and "op 'scale'" in whys[2]
    assert "'match' selector" in whys[3]
    assert "raw 'old'/'new'" in whys[4]
    assert "top-level field" in whys[5]
    assert "has no field '_noSuchField'" in whys[6]


def test_refuses_a_compound_field():
    body, header = _load(_206, "regioninfo")
    compound = next(n for n, d, _o, _n in _fields("regioninfo", body, header,
                                                 1)
                    if d not in ("u8", "u16", "u32", "u64", "CString"))
    (why,) = _refused("regioninfo", [_intent(1, compound, 1)])
    assert "only fixed-width integers and same-length strings" in why


def test_a_later_intent_on_the_same_field_wins():
    body, header = _load(_206, "vehicleinfo")
    first = _intent(16998, "_maxVehicleSeat", 2)
    changes, refused = F.intents_to_changes_206(
        "vehicleinfo.pabgb", body, header,
        [first, _intent(16998, "_maxVehicleSeat", 3)])
    assert len(changes) == 1 and changes[0]["patched"] == "03"
    assert refused[0][0] is first and "later one is kept" in refused[0][1]


def test_self_check_refuses_a_change_that_doesnt_fit():
    body, header = _load(_206, "vehicleinfo")
    t, why = F.open_table("vehicleinfo", body, header)
    assert why is None
    e = t.by_key[16998]
    off = payload_start(t.frame, e)
    bad_original = [{"offset": off, "original": "ff", "patched": "01",
                     "record_key": 16998}]
    assert "didn't match" in F._self_check(t, body, bad_original)
    # A u32 list count bumped in place: same size, but the record no
    # longer tiles.
    fields = _fields("vehicleinfo", body, header, 16998)
    lst = next((o, n) for _nm, d, o, n in fields if d.startswith("CArray"))
    old = body[lst[0]:lst[0] + 4]
    bumped = [{"offset": lst[0], "original": old.hex(),
               "patched": (int.from_bytes(old, "little") + 1)
               .to_bytes(4, "little").hex(), "record_key": 16998}]
    assert "no longer tiles" in F._self_check(t, body, bumped)


def test_index_entry_is_what_the_frame_holds():
    body, header = _load(_206, "keymap")
    frame = parse_header_206(header, body)
    assert frame is not None and isinstance(frame.entries[0], IndexEntry)
    assert frame.count_width in (1, 2, 4)


def test_field_names_take_the_generic_paths_four_spellings_only():
    """The spellings every other game's Format 3 path accepts (exact, a
    leading ``_``, snake to camel, both), and no looser match: a name the
    2.04 path wouldn't resolve doesn't reach a 2.06 field either."""
    body, header = _load(_206, "vehicleinfo")
    for field in ("_showCountOnUI", "showCountOnUI"):
        changes, refused = F.intents_to_changes_206(
            "vehicleinfo.pabgb", body, header, [_intent(16998, field, 1)])
        assert refused == [] and len(changes) == 1, refused
        assert changes[0]["label"].endswith("._showCountOnUI")
    (why,) = _refused("vehicleinfo", [_intent(16998, "show_count_on_ui", 1)])
    assert "has no field 'show_count_on_ui'" in why
    (why,) = _refused("gamestartinfo", [_intent(64, "name", "")])
    assert "ambiguous" in why and "addressed as '_name#2'" in why


@pytest.mark.parametrize("stem", ["regioninfo", "fieldinfo"])
def test_single_pass_holds_floats_matches_per_field_walk(stem):
    body, header = _load(_206, stem)
    t, why = F.open_table(stem, body, header)
    assert why is None and t is not None
    F._FLOATS_CACHE.clear()
    F._FLOATS_TABLES_SCANNED.clear()
    for i, f in enumerate(t.schema.fields):
        if f.type_descriptor not in ("u32", "u64"):
            continue
        got = F._holds_floats(t, i)
        seen = look = 0
        for e in t.frame.entries:
            loc = F._locate(t, t.body, e, i)
            if loc is None:
                continue
            raw = t.body[loc[0]:loc[0] + loc[1]]
            if raw in (bytes(len(raw)), b"\xff" * len(raw)):
                continue
            seen += 1
            look += F._value_looks_float(raw)
        assert got == (bool(seen) and 2 * look >= seen), f.name
