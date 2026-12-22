"""Same-size top-level Format 3 writes on the 14 core tables on 2.06 (#458).

On older games these tables' intents go to a dedicated writer (iteminfo,
inventory, knowledgeinfo, skill, dropsetinfo, buffinfo, storeinfo, npcinfo,
statusinfo, statusgroupinfo, stringinfo, multichangeinfo, equipslotinfo,
dyecolorgroupinfo). Those writers refuse game 2.06, and still do; on pinned
2.06 bytes ``format3_206`` is the only path, and it takes only same-size
top-level ``set`` intents:

* nested/list/op/size-changing intents are refused per intent;
* tables whose 2.06 exe field list differs from 2.06.json (characterinfo,
  interactioninfo) remain refused;
* pre-2.06 bytes still route through the existing dedicated writers unchanged.
"""
from __future__ import annotations

import json
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_apply import expand_format3_into_aggregated
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.json_patch_handler import _apply_byte_patches
from cdumm.semantic.build_layouts import schema_for_bytes
from cdumm.semantic.parser import parse_records_display
from cdumm.storage.database import Database

_FX = Path(__file__).resolve().parent / "fixtures"
_206 = _FX / "vanilla_b26949954"
_20408 = _FX / "vanilla20408"

_CORE_14 = (
    "buffinfo", "dropsetinfo", "dyecolorgroupinfo", "equipslotinfo",
    "inventory", "iteminfo", "knowledgeinfo", "multichangeinfo",
    "npcinfo", "skill", "statusgroupinfo", "statusinfo", "storeinfo",
    "stringinfo",
)
_CORE_206_FIXTURES = (
    "buffinfo", "dyecolorgroupinfo", "equipslotinfo",
    "inventory", "statusgroupinfo", "statusinfo",
)


def _load(folder: Path, stem: str) -> tuple[bytes, bytes]:
    return (zlib.decompress((folder / f"{stem}.pabgb.zlib").read_bytes()),
            zlib.decompress((folder / f"{stem}.pabgh.zlib").read_bytes()))


def _apply(body: bytes, changes: list[dict]) -> bytes:
    buf = bytearray(body)
    applied, mismatched, relocated = _apply_byte_patches(buf, changes)
    assert (applied, mismatched, relocated) == (len(changes), 0, 0)
    return bytes(buf)


def test_all_core_and_resolved_tables_are_listed_and_removed_tables_excluded():
    pol = F.load_policy()
    assert pol is not None
    for stem in _CORE_14 + ("characterinfo", "interactioninfo",
                            "formationinfo", "uimaptextureinfo"):
        assert F.listed(stem, pol), stem
        assert stem not in pol.excluded, stem
    for stem in ("detectdetailinfo", "frameeventattrgroupinfo"):
        assert not F.listed(stem, pol), stem
        assert stem in pol.excluded, stem


def test_inventory_slot_counts_write_through_expand_206_and_read_back(tmp_path):
    body, header = _load(_206, "inventory")
    before = parse_records_display("inventory", body, header)
    assert before[2]["_defaultSlotCount"] == 50
    assert before[2]["_maxSlotCount"] == 240

    mod_path = tmp_path / "inv_space.json"
    mod_path.write_text(json.dumps({
        "format": 3,
        "target": "inventory.pabgb",
        "intents": [
            {"op": "set", "key": 2, "entry": "Character",
             "field": "default_slot_count", "new": 240},
            {"op": "set", "key": 2, "entry": "Character",
             "field": "max_slot_count", "new": 500},
            {"op": "set", "key": 2, "field": "_inventoryMoveDataList[0].x",
             "new": 1},
        ],
    }), encoding="utf-8")

    db = Database(tmp_path / "test.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "json_source) VALUES (1, 'InvSpace', 'paz', 1, 1, ?)",
        (str(mod_path),))
    db.connection.commit()
    agg: dict[str, list[dict]] = {}
    warnings: list[str] = []
    refused_206: list[dict] = []
    calls = 0

    def extractor(target: str):
        nonlocal calls
        calls += 1
        assert target == "inventory.pabgb"
        return body, header

    try:
        expand_format3_into_aggregated(
            agg, {}, db, extractor, warnings_out=warnings,
            refused_206_out=refused_206)
    finally:
        db.close()

    assert calls == 1
    assert "inventory.pabgh" not in agg
    assert len(agg["inventory.pabgb"]) == 2
    assert len(refused_206) == 1 and refused_206[0]["refused"] == 1
    # The 2.07 layout doesn't name the move-data struct's members, so
    # the mod's "x" is refused with the names it does have.
    assert "address a member as m0" in refused_206[0]["reasons"][0]

    out = _apply(body, agg["inventory.pabgb"])
    assert len(out) == len(body)
    after = parse_records_display("inventory", out, header)
    assert after[2]["_defaultSlotCount"] == 240
    assert after[2]["_maxSlotCount"] == 500
    assert schema_for_bytes("inventory", out, header) is not None


@pytest.mark.parametrize("stem", _CORE_206_FIXTURES)
def test_core_206_fixture_top_level_set_round_trips(stem):
    body, header = _load(_206, stem)
    t, why = F.open_table(stem, body, header)
    assert t is not None and why is None, (stem, why)
    rec = next(e for e in t.frame.entries if e.key != 0)
    changes, refused = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header,
        [Format3Intent("", rec.key, "_isBlocked", "set", 1)])
    assert refused == [] and len(changes) == 1
    out = _apply(body, changes)
    assert len(out) == len(body)
    assert parse_records_display(stem, out, header)[rec.key]["_isBlocked"] == 1
    assert schema_for_bytes(stem, out, header) is not None


def test_interactioninfo_writes_top_level_and_refuses_zero_byte_placeholder():
    body, header = _load(_206, "interactioninfo")
    t, why = F.open_table("interactioninfo", body, header)
    assert t is not None and why is None, why
    rec = next(e for e in t.frame.entries if e.key != 0)
    changes, refused = F.intents_to_changes_206(
        "interactioninfo.pabgb", body, header,
        [Format3Intent("", rec.key, "_isBlocked", "set", 1),
         Format3Intent("", rec.key, "_dialogSetInfo", "set", 1)])
    assert len(changes) == 1 and len(refused) == 1
    assert "[u8;0]" in refused[0][1]
    out = _apply(body, changes)
    assert len(out) == len(body)
    assert parse_records_display("interactioninfo", out, header)[rec.key][
        "_isBlocked"] == 1
    assert schema_for_bytes("interactioninfo", out, header) is not None


def test_pre_206_whole_table_target_keeps_dedicated_writer_path(
        tmp_path, caplog):
    """On 2.04.08 (name-first) bytes, statusgroupinfo must NOT take the
    2.06 path even though it is listed in the 2.06 write policy."""
    body, header = _load(_20408, "statusgroupinfo")
    mod_path = tmp_path / "sg.json"
    mod_path.write_text(json.dumps({
        "format": 3,
        "target": "statusgroupinfo.pabgb",
        "intents": [{"op": "set", "key": 1, "field": "status_info_list[0]",
                     "new": 999}],
    }), encoding="utf-8")

    db = Database(tmp_path / "test.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "json_source) VALUES (1, 'SG', 'paz', 1, 1, ?)", (str(mod_path),))
    db.connection.commit()
    agg: dict[str, list[dict]] = {}
    warnings: list[str] = []
    refused_206: list[dict] = []
    calls = 0

    def extractor(_target: str):
        nonlocal calls
        calls += 1
        return body, header

    try:
        with caplog.at_level("WARNING"):
            expand_format3_into_aggregated(
                agg, {}, db, extractor, warnings_out=warnings,
                refused_206_out=refused_206)
    finally:
        db.close()

    # Fetched once in the per-mod loop and once in whole-table dispatch.
    assert calls == 2
    assert refused_206 == []
    assert any("statusgroupinfo writer refused" in r.message
               and "game 2.04" in r.message for r in caplog.records)
    assert not any("refused on this game version" in w for w in warnings)


def _writer(stem):
    """The dedicated writer an older game's Format 3 intents on ``stem``
    reach, as ``(changes, ...) = writer(body, header, intents)``."""
    from cdumm.engine import format3_apply as FA
    if stem == "buffinfo":
        return lambda b, h, i: (FA._intents_to_v2_changes(
            "buffinfo.pabgb", b, h, i),)
    mod = __import__(f"cdumm.engine.{stem}_writer", fromlist=["x"])
    return getattr(mod, f"build_{stem}_changes")


@pytest.mark.parametrize("stem,intent", [
    ("buffinfo", Format3Intent("", 1, "buff_data_list[0].data.f01", "set",
                               1)),
    ("dyecolorgroupinfo", Format3Intent("", 1, "color_list", "set", [])),
    ("equipslotinfo", Format3Intent("", 1, "entries[0].etl_hashes", "set",
                                    [])),
    ("inventory", Format3Intent("", 2, "default_slot_count", "set", 60)),
    ("statusgroupinfo", Format3Intent("", 1, "status_info_list[0]", "set",
                                      1)),
    ("statusinfo", Format3Intent("", 1, "stat_level_data[0]", "set", 1)),
])
def test_the_dedicated_writers_still_refuse_the_206_bytes(stem, intent,
                                                         caplog):
    """The 2.06 path is the only one: called on the same pinned 2.06
    bytes, each table's dedicated writer still writes nothing, and says
    this game version is why (raised, returned with the dropped intents, or
    logged, as each writer reports a refusal)."""
    body, header = _load(_206, stem)
    with caplog.at_level("WARNING"):
        try:
            got = _writer(stem)(body, header, [intent])
        except Exception as e:  # noqa: BLE001 - the refusal some raise
            assert "this game version isn't supported" in str(e), e
            return
    assert not got[0], (stem, got)
    assert "this game version isn't supported" in caplog.text + repr(got[1:])