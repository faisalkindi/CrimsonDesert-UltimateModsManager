"""Format 3 intents routed to a table's DLC copy only (format3_207).

When the DLC loads, the game merges ``<table>.dlc_01`` into its table
record by record: a DLC record replaces the base record of the same key,
and a key only the DLC copy holds is added (the 2.07.03 executable's
``mergeKeyWithDLC``; every DLC copy's u32 after the key is the record's
position in base + DLC keys). So an intent on a record only the DLC copy
holds belongs there, and only there: the base build leaves it out, its op
log carries it (``"dlc": true``), and the DLC replay applies it.

The fixtures are the real game 2.06.1 bytes of vehicleinfo and its dlc_01
copy (``tests/fixtures/vanilla_b27031466``): the copy holds 8 vehicles the
base doesn't (Shark, key 16971, among them).
"""
from __future__ import annotations

import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import runtime_apply as ra
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.table_lazy_206 import open_lazy_dlc
from cdumm.semantic.record_header import parse_key_ordinal_index

from .test_runtime_dlc_mirror import (
    BASE_BODY,
    DLC_BODY,
    DLC_HDR,
    HORSE,
    _game,
)

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
SHARK = 16971
GAME = "game 2.06.01"


def _fx(name: str) -> bytes:
    return zlib.decompress((FX / name).read_bytes())


@pytest.fixture(scope="module")
def tables():
    return {
        "vb": _fx("vehicleinfo.pabgb.zlib"),
        "vh": _fx("vehicleinfo.pabgh.zlib"),
        "db": _fx("vehicleinfo.dlc_01.pabgb.zlib"),
        "dh": _fx("vehicleinfo.dlc_01.pabgh.zlib"),
    }


def _keys(header: bytes, body: bytes) -> set[int]:
    idx = parse_key_ordinal_index(header, body)
    assert idx is not None
    return {e.key for e in idx.entries}


def _build(t: dict, *intents: Format3Intent, copies=True
           ) -> E.TableResult:
    batch = [E.BatchIntent(1, "mod1", i, it) for i, it in enumerate(intents)]
    return E.build_table_207(
        "vehicleinfo.pabgb", t["vb"], t["vh"], batch, game=GAME,
        dlc_keys=lambda: _keys(t["dh"], t["db"]),
        dlc_copies=(lambda: [("dlc_01", t["db"], t["dh"])]) if copies is True
        else copies)


def _set(key: int, entry: str, new, field: str = "_uiMapTextureInfo"
         ) -> Format3Intent:
    return Format3Intent(entry=entry, key=key, field=field, op="set",
                         new=new)


def _value(t: dict, body: bytes, header: bytes, key: int) -> int:
    lz, why = open_lazy_dlc("vehicleinfo", "dlc_01", t["db"], t["dh"],
                            t["vb"], t["vh"])
    assert lz is not None, why
    from cdumm.engine import table_codec_206 as C
    tb = C.frame_table(body, header, lz.table.fields,
                       lz.table.frame.key_size, table="vehicleinfo#chk")
    names = [n for n, _d in lz.table.fields]
    return int(tb.tree(key).children[names.index("_uiMapTextureInfo")]
               .value)


def test_the_dlc_u32_is_a_position_in_base_and_dlc_keys(tables):
    """The proof the routing rests on, on these bytes too: the u32 after
    each key of the DLC copy is unique and below the number of base + DLC
    keys, and the DLC-only records hold the last positions."""
    t = tables
    base = parse_key_ordinal_index(t["vh"], t["vb"])
    dlc = parse_key_ordinal_index(t["dh"], t["db"])
    ks = dlc.key_size
    ords = {e.key: int.from_bytes(
        t["db"][e.offset + ks:e.offset + ks + 4], "little")
        for e in dlc.entries}
    union = {e.key for e in base.entries} | set(ords)
    assert len(set(ords.values())) == len(ords)
    assert max(ords.values()) + 1 == len(union)


def test_a_record_only_the_dlc_copy_holds_is_routed(tables):
    res = _build(tables, _set(SHARK, "Shark", 5385))
    assert not res.refused, res.refused
    assert list(res.routed) == [(1, 0)]
    assert "in a DLC copy of vehicleinfo only" in res.routed[(1, 0)][1]
    # the base table doesn't change; the op log rides on a change that
    # writes its first byte again
    assert res.new_body == tables["vb"] and not res.touched
    (c,) = res.changes
    assert c["original"] == c["patched"] and c["offset"] == 0
    (op,) = c[E.OPS_KEY]
    assert op["dlc"] is True and op["key"] == SHARK and op["ids"] == []


def test_without_dlc_copies_it_is_refused_as_before(tables):
    res = _build(tables, _set(SHARK, "Shark", 5385), copies=None)
    assert not res.routed
    assert "in a DLC copy of vehicleinfo only" in res.refused[0][1]



def test_a_routed_value_naming_a_refused_add_is_refused_not_routed(
        tables, monkeypatch):
    """The DLC replay checks a routed intent's values as the base build
    does: one naming a record whose every add was refused (``failed``,
    at a member the reference catalog says names that table) is refused,
    not written to the copy."""
    bad = 200       # _cargoSeatIndexList holds u8s
    cats = {"vehicleinfo": {"_cargoSeatIndexList[]": ("faketable",)}}
    monkeypatch.setattr(CAT, "catalog_for",
                        lambda stem, layouts: cats.get(stem, {}))
    it = Format3Intent(entry="Shark", key=SHARK, field="_cargoSeatIndexList",
                       op="list_append", new=bad)
    batch = [E.BatchIntent(1, "mod1", 0, it)]

    def build(failed):
        return E.build_table_207(
            "vehicleinfo.pabgb", tables["vb"], tables["vh"], batch,
            game=GAME, dlc_keys=lambda: _keys(tables["dh"], tables["db"]),
            dlc_copies=lambda: [("dlc_01", tables["db"], tables["dh"])],
            failed=failed)

    assert list(build(None).routed) == [(1, 0)]
    res = build({"faketable": {bad: E.FailedAdd("bad", ((1, "mod1"),))}})
    assert not res.routed and len(res.refused) == 1
    why = res.refused[0][1]
    assert "on vehicleinfo.dlc_01" in why
    assert "names faketable record 200, which this mod adds" in why

def test_a_routed_intent_the_dlc_copy_refuses_is_refused(tables):
    res = _build(tables, _set(SHARK, "Shark", "not a number"))
    assert not res.routed and len(res.refused) == 1
    assert "on vehicleinfo.dlc_01" in res.refused[0][1]


def test_no_readable_dlc_copy_refuses_the_route(tables):
    def broken():
        raise OSError("corrupt")
    res = _build(tables, _set(SHARK, "Shark", 5385), copies=broken)
    assert not res.routed
    assert "can't read them (corrupt)" in res.refused[0][1]
    res = _build(tables, _set(SHARK, "Shark", 5385), copies=list)
    assert "there is none" in res.refused[0][1]


def test_a_dlc_only_record_isnt_deleted(tables):
    res = _build(tables, Format3Intent(entry="Shark", key=SHARK, field="",
                                       op="delete_record", new=None))
    assert not res.routed
    assert "can't be deleted from a DLC copy" in res.refused[0][1]


def test_runtime_replays_the_routed_intent_onto_the_dlc_copy(tmp_path,
                                                             tables):
    t = tables
    game = _game(tmp_path, t)
    res = _build(t, _set(SHARK, "Shark", 5385), _set(HORSE, "Horse", 5386))
    assert not res.refused and list(res.routed) == [(1, 0)]
    patches = [{"game_file": BASE_BODY, "changes": res.changes}]
    ops = ra.f3_206_ops(patches)
    assert sorted(o["key"] for o in ops["vehicleinfo"]) == [HORSE, SHARK]
    planned = [ra.PlannedRuntimeEntry(BASE_BODY, "0008", BASE_BODY,
                                      res.new_body, ["mod1"])]
    # the base table is built again without the routed op
    assert ra.table_write_refusals(game, planned, None, ops) == []
    out, notes = ra.add_dlc_mirrors(game, planned, (), ops)
    by = {e.game_path: e.body for e in out}
    assert set(by) == {BASE_BODY, DLC_BODY}
    assert _value(t, by[DLC_BODY], t["dh"], SHARK) == 5385
    assert _value(t, by[DLC_BODY], t["dh"], HORSE) == 5386
    assert len(notes) == 1 and str(SHARK) in notes[0]


def test_routed_only_changes_mirror_without_a_base_entry(tmp_path, tables):
    """A mod whose only change is on a DLC-only record leaves the base
    table alone: the mirror still serves the DLC copy."""
    t = tables
    game = _game(tmp_path, t)
    res = _build(t, _set(SHARK, "Shark", 5385))
    ops = ra.f3_206_ops([{"game_file": BASE_BODY, "changes": res.changes}])
    out, notes = ra.add_dlc_mirrors(game, [], (), ops)
    assert [e.game_path for e in out] == [DLC_BODY]
    assert out[0].mods == ["mod1"]
    assert _value(t, out[0].body, t["dh"], SHARK) == 5385
    assert notes and DLC_HDR not in [e.game_path for e in out]


def _dlc_marked(op: str = "list_set", key: int = HORSE, entry: str = "Horse",
                mark=True) -> Format3Intent:
    return Format3Intent(entry=entry, key=key, field="_cargoSeatIndexList",
                         op=op, new=1, where={"dlc": mark, "index": 0})


@pytest.mark.parametrize("op", ["list_set", "list_remove"])
def test_a_change_for_a_dlc_row_needs_the_dlcs_copy(tables, op):
    """``"dlc": true`` in ``where`` names a row only the DLC's copy of a
    record both tables hold has: without that copy it is refused by name,
    never tried on the base table's rows."""
    t = tables
    batch = [E.BatchIntent(1, "mod1", 0, _dlc_marked(op))]
    res = E.build_table_207("vehicleinfo.pabgb", t["vb"], t["vh"], batch,
                            game=GAME)
    assert not res.routed and not res.touched
    why = res.refused[0][1]
    assert "only the DLC's copy" in why and "(Horse)" in why
    assert "this game has no DLC copy of vehicleinfo" in why


def test_the_dlc_mark_is_checked(tables):
    res = _build(tables, _dlc_marked(mark=1), _dlc_marked("list_append"))
    assert not res.routed
    assert "can only be true" in res.refused[0][1]
    assert "not list_append" in res.refused[1][1]


def test_replay_applies_a_routed_op_as_the_mod_gave_it(tables):
    """A routed op has no base element ids: the replay doesn't look for
    any (an index is the DLC record's own)."""
    t = tables
    lz, why = open_lazy_dlc("vehicleinfo", "dlc_01", t["db"], t["dh"],
                            t["vb"], t["vh"])
    assert lz is not None, why
    op = {"key": SHARK, "mod_id": 1, "mod_name": "mod1", "seq": 0,
          "intent": E.intent_to_json(_set(SHARK, "Shark", 5385)),
          "ids": [], "dlc": True}
    refused: list = []
    nb, nh, touched, _notes, why = E.replay_on(lz, {SHARK: [op]}, GAME,
                                               refused_out=refused)
    assert not why and not refused and touched == {SHARK}
    assert _value(t, nb, nh, SHARK) == 5385


def test_the_in_place_route_refuses_changes_for_the_dlc_copy(tables):
    """The in-place route never writes a DLC copy, so a mod whose changes
    are routed there is refused on it, with the reason."""
    from cdumm.engine import inplace_install as IP
    res = _build(tables, _set(SHARK, "Shark", 5385))
    why = IP.byte_patch_refusals(
        [{"game_file": BASE_BODY, "changes": res.changes}], {1: "mod1"},
        lambda gf: True)
    assert len(why) == 1 and "DLC copy only" in why[0]
    res = _build(tables, _set(HORSE, "Horse", 5386))
    assert IP.byte_patch_refusals(
        [{"game_file": BASE_BODY, "changes": res.changes}], {1: "mod1"},
        lambda gf: True) == []
