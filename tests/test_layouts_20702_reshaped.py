"""Game 2.07.02's reshaped list elements (``schemas/layouts/2.07.02.json``).

Since 2.07.02 the game stores a u32 LocalStringInfo key where 2.07 and
2.07.01 stored a whole LocalizableString (u8 category, u64 index, CString)
in two list elements: InventoryInfo._inventoryMoveDataList (element fields
5, 6, 7 and 10) and FactionNodeInfo._factionScheduleInfoList (element field
8, 18 fixed bytes and the text). The 2.07.02 build file carries only those
two classes and the six 2.07 has no layout for (test_dlc_only_tables_207);
the write policy's factionnode and inventory entries name it
(``"layouts": "2.07.02"``).

These tests need no game: they build tables in both shapes from the layout
specs themselves and check which layout reads them, and that a write policy
entry that names the 2.07.02 layout is walked on it.
"""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent
from cdumm.semantic import build_layouts as BL

_LAYOUTS = Path(__file__).resolve().parents[1] / "schemas" / "layouts"
#: Values that, read as a list count, are far above the walker's count cap,
#: so a wrong-shape read can't tile by accident.
_KEY = 0x7F00_0001
_CATEGORY, _INDEX = 0x05, 0x1122_3344_5566_7788


def _layout(build: str) -> dict:
    return json.loads((_LAYOUTS / f"{build}.json").read_text(
        encoding="utf-8-sig"))


def _build(build: str) -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == build)


# ── the build file ───────────────────────────────────────────────────────


def test_the_2_07_02_build_carries_the_reshaped_and_the_new_classes():
    new, old = _layout("2.07.02"), _layout("2.07")
    assert new["build"] == "2.07.02" and new["record_header"] == "key_ordinal"
    assert new["paver"]["version"] == "2.7.2.1"
    reshaped = {"InventoryInfo", "FactionNodeInfo"}
    added = {s: t["class"] for s, t in {**new["tables"],
                                        **new["dlc_only_tables"]}.items()
             if t["class"] not in reshaped}
    assert added == {
        "dyeingcolorpalleteinfo": "DyeingColorPalleteInfo",
        "factionmanagement": "FactionManagementInfo",
        "managementbuffinfo": "ManagementBuffInfo",
        "managementneedssynergyinfo": "ManagementNeedsSynergyInfo",
        "npcfriendlyinfo": "NpcFriendlyInfo", "npcnameinfo": "NpcNameInfo"}
    assert set(new["classes"]) == reshaped | set(added.values())
    assert not set(added.values()) & set(old["classes"])
    assert set(new["dlc_tables"]) == {"inventory", "factionnode"}
    assert set(new["tables"]) == {*new["dlc_tables"],
                                  "dyeingcolorpalleteinfo"}
    assert new["condition"] == old["condition"] and new["readers"] == {}
    assert [(c["class"], c["field"]) for c in new["changes_from_2.07"]] == [
        ("InventoryInfo", "_inventoryMoveDataList"),
        ("FactionNodeInfo", "_factionScheduleInfoList")]
    b = _build("2.07.02")
    assert BL.framing_of("2.07.02") == BL.framing_of("2.07")
    assert {s: t.cls for s, t in b.tables.items()} == {
        "inventory": "InventoryInfo", "factionnode": "FactionNodeInfo",
        **added}


def test_only_the_named_element_slots_change():
    new, old = _layout("2.07.02")["classes"], _layout("2.07")["classes"]
    for cls, field, swap in (
            ("InventoryInfo", "_inventoryMoveDataList",
             (("str", 9), ("fixed", 4))),
            ("FactionNodeInfo", "_factionScheduleInfoList",
             (("str", 27), ("fixed", 22)))):
        assert [n for n, _s in new[cls]] == [n for n, _s in old[cls]]
        for (n, a), (_n, b) in zip(old[cls], new[cls]):
            if n != field:
                assert a == b, (cls, n)
                continue
            ea, eb = _element(cls, a), _element(cls, b)
            diffs = [(x, y) for x, y in zip(ea, eb) if x != y]
            assert len(ea) == len(eb) and diffs, cls
            assert {(tuple(x), tuple(y)) for x, y in diffs} == {swap}
        slots = [i for i, (x, y) in enumerate(zip(
            _element(cls, dict(old[cls])[field]),
            _element(cls, dict(new[cls])[field]))) if x != y]
        assert slots == ([4, 5, 6, 9] if cls == "InventoryInfo" else [7])


def _element(cls: str, spec: list) -> list:
    """The element specs of a reshaped list field."""
    assert spec[0] == "plist"
    if cls == "InventoryInfo":
        ((kind, parts),) = spec[1]
        assert kind == "parts"
        return parts
    return spec[1]


# ── synthetic tables in both shapes ──────────────────────────────────────


def _bytes(spec: list, reshaped_field: str | None = None) -> bytes:
    """The smallest bytes ``spec`` reads: zero widths and empty lists, a
    condition that is absent. A key slot (``fixed 4`` / the last 4 of
    ``fixed 22`` in the reshaped elements) and a LocalizableString get
    values no other shape reads cleanly."""
    k = spec[0]
    if k == "fixed":
        return bytes(spec[1])
    if k == "str":
        if spec[1] == 9:
            return (struct.pack("<BQ", _CATEGORY, _INDEX)
                    + struct.pack("<I", 2) + b"ok")
        if spec[1] == 27:
            return bytes(18) + _bytes(["str", 9])
        return bytes(spec[1]) + struct.pack("<I", 0)
    if k in ("list", "slist", "plist"):
        return struct.pack("<I", 0)
    if k == "parts":
        return b"".join(_bytes(x) for x in spec[1])
    if k == "cond":
        return b"\x00"
    raise AssertionError(f"no synthetic bytes for {k!r}")


def _element_bytes(cls: str, spec: list) -> bytes:
    out = b""
    for i, part in enumerate(_element(cls, spec)):
        if part == ["fixed", 4] and cls == "InventoryInfo" and i in (4, 5, 6, 9):
            out += struct.pack("<I", _KEY + i)
        elif part == ["fixed", 22]:
            out += bytes(18) + struct.pack("<I", _KEY)
        else:
            out += _bytes(part)
    return out


def _payload(build: str, cls: str, elements: int) -> bytes:
    out = b""
    for name, spec in _layout(build)["classes"][cls]:
        if name in ("_inventoryMoveDataList", "_factionScheduleInfoList"):
            out += struct.pack("<I", elements) + b"".join(
                _element_bytes(cls, spec) for _ in range(elements))
        else:
            out += _bytes(spec)
    return out


def _table(build: str, cls: str, key_size: int, elements: int = 2,
           records: int = 3) -> tuple[bytes, bytes]:
    """``(body, header)``: ``records`` records framed the 2.06 way, the
    header a u16 count (as both real tables) and per record [key][u32 name
    length][name][u32 offset][u32 size]."""
    body = bytearray()
    header = bytearray(struct.pack("<H", records))
    for i in range(records):
        key = (1000 + i).to_bytes(key_size, "little")
        rec = key + struct.pack("<I", i) + _payload(build, cls, elements + i)
        name = f"synthetic_{i}".encode()
        header += key + struct.pack("<I", len(name)) + name
        header += struct.pack("<II", len(body), len(rec))
        body += rec
    return bytes(body), bytes(header)


_CASES = [("inventory", "InventoryInfo", 2), ("factionnode", "FactionNodeInfo", 4)]


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_each_layout_reads_only_its_own_shape(stem, cls, key_size):
    new_body, new_header = _table("2.07.02", cls, key_size)
    old_body, old_header = _table("2.07", cls, key_size)
    assert new_body != old_body
    got = BL.schema_for_bytes(stem, new_body, new_header)
    assert got is not None and got.build == "2.07.02"
    got = BL.schema_for_bytes(stem, old_body, old_header)
    assert got is not None and got.build == "2.07"
    # Each layout refuses the other shape outright.
    assert BL.schema_for_bytes(stem, new_body, new_header, "2.07") is None
    assert BL.schema_for_bytes(stem, old_body, old_header, "2.07.02") is None


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_empty_lists_read_the_same_in_both_shapes(stem, cls, key_size):
    body, header = _table("2.07.02", cls, key_size, elements=0, records=1)
    assert body == _table("2.07", cls, key_size, elements=0, records=1)[0]
    for build in ("2.07.02", "2.07"):
        got = BL.schema_for_bytes(stem, body, header, build)
        assert got is not None and got.build == build


# ── a write policy entry that names the 2.07.02 layout ──────────────────


def _policy(stem: str, cls: str, key_size: int, body: bytes, header: bytes,
            layouts: str | None) -> F.WritePolicy:
    entry = {
        "class": cls, "key_size": key_size, "count_width": 2, "records": 3,
        "pabgb_size": len(body), "pabgh_size": len(header),
        "pabgb_sha256": hashlib.sha256(body).hexdigest(),
        "pabgh_sha256": hashlib.sha256(header).hexdigest(),
        "layout_fields_sha256": F._layout_fields_sha(layouts or "2.07", cls),
    }
    if layouts:
        entry["layouts"] = layouts
    return F.policy_from_dict({
        "format": F.POLICY_FORMAT, "game": "synthetic", "steam_build": 1,
        "layouts": "2.07", "tables": {stem: entry}})


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_a_policy_entry_with_its_own_layouts_is_walked_on_it(stem, cls,
                                                             key_size):
    body, header = _table("2.07.02", cls, key_size)
    pol = _policy(stem, cls, key_size, body, header, "2.07.02")
    pin = pol.tables[stem]
    assert pin.layouts == "2.07.02" and pol.layouts_for(pin) == "2.07.02"
    t, why = F.open_table(stem, body, header, policy=pol)
    assert why is None and t.schema.build == "2.07.02"
    field = "_isBlocked"
    changes, refused = F.intents_to_changes_206(
        f"gamedata/{stem}.pabgb", body, header,
        [Format3Intent(entry="", key=1001, field=field, op="set", new=1)],
        policy=pol)
    assert refused == [] and len(changes) == 1
    (c,) = changes
    assert (c["record_key"], c["original"], c["patched"]) == (1001, "00", "01")


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_the_policy_layout_alone_refuses_the_reshaped_bytes(stem, cls,
                                                            key_size):
    body, header = _table("2.07.02", cls, key_size)
    t, why = F.open_table(stem, body, header,
                          policy=_policy(stem, cls, key_size, body, header,
                                         None))
    assert t is None and "the 2.07 layout doesn't tile every record" in why


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_an_entry_naming_2_07_02_refuses_the_old_shape(stem, cls, key_size):
    body, header = _table("2.07", cls, key_size)
    t, why = F.open_table(stem, body, header,
                          policy=_policy(stem, cls, key_size, body, header,
                                         "2.07.02"))
    assert t is None and "the 2.07.02 layout doesn't tile every record" in why


def test_an_entry_pinning_the_wrong_class_spec_is_refused():
    body, header = _table("2.07.02", "InventoryInfo", 2)
    pol = _policy("inventory", "InventoryInfo", 2, body, header, "2.07.02")
    pin = pol.tables["inventory"]
    import dataclasses
    stale = dataclasses.replace(
        pol, tables={"inventory": dataclasses.replace(
            pin, layout_fields_sha256=F._layout_fields_sha(
                "2.07", "InventoryInfo"))})
    t, why = F.open_table("inventory", body, header, policy=stale)
    assert t is None and "the shipped 2.07.02 layout for InventoryInfo" in why


# ── a DLC copy's pin must name its base pin's layout ────────────────────


def _entry(cls: str, key_size: int, body: bytes, header: bytes,
           layouts: str | None, sha_layouts: str | None = None) -> dict:
    entry = {
        "class": cls, "key_size": key_size, "count_width": 2, "records": 3,
        "pabgb_size": len(body), "pabgh_size": len(header),
        "pabgb_sha256": hashlib.sha256(body).hexdigest(),
        "pabgh_sha256": hashlib.sha256(header).hexdigest(),
        "layout_fields_sha256": F._layout_fields_sha(
            sha_layouts or layouts or "2.07", cls),
    }
    if layouts:
        entry["layouts"] = layouts
    return entry


def _dlc_policy(stem: str, cls: str, key_size: int, base: tuple, dlc: tuple,
                base_layouts: str | None, dlc_layouts: str | None,
                ) -> F.WritePolicy:
    # Both pins carry the 2.07.02 class spec sha, so only the named build
    # can differ between them.
    return F.policy_from_dict({
        "format": F.POLICY_FORMAT, "game": "synthetic", "steam_build": 1,
        "layouts": "2.07",
        "tables": {stem: _entry(cls, key_size, *base, base_layouts,
                                "2.07.02")},
        "dlc_tables": {"dlc_01": {stem: _entry(cls, key_size, *dlc,
                                               dlc_layouts, "2.07.02")}}})


@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_a_dlc_copy_naming_its_base_pin_s_layout_opens_on_it(
        stem, cls, key_size, monkeypatch):
    base = _table("2.07.02", cls, key_size)
    dlc = _table("2.07.02", cls, key_size, elements=1)
    assert dlc != base
    pol = _dlc_policy(stem, cls, key_size, base, dlc, "2.07.02", "2.07.02")
    monkeypatch.setattr(F, "load_policies", lambda: [pol])
    t, why = F.open_dlc_copy(stem, "dlc_01", *dlc, *base)
    assert why is None and t.schema.build == "2.07.02"
    assert len(t.frame.entries) == 3


@pytest.mark.parametrize("dlc_layouts,base_layouts", [
    (None, "2.07.02"),       # the DLC pin drops the base pin's layout
    ("2.07.02", None),       # the DLC pin names a layout its base doesn't
    ("2.07", "2.07.02"),     # the DLC pin names another build outright
])
@pytest.mark.parametrize("stem,cls,key_size", _CASES)
def test_a_dlc_pin_naming_another_layout_than_its_base_is_refused(
        stem, cls, key_size, dlc_layouts, base_layouts, monkeypatch):
    base = _table("2.07.02", cls, key_size)
    dlc = _table("2.07.02", cls, key_size, elements=1)
    pol = _dlc_policy(stem, cls, key_size, base, dlc, base_layouts,
                      dlc_layouts)
    monkeypatch.setattr(F, "load_policies", lambda: [pol])
    t, why = F.open_dlc_copy(stem, "dlc_01", *dlc, *base)
    assert t is None and "the DLC pin doesn't match the base table's " \
        "class or the shipped" in why, why
