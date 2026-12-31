"""JSON patches with a ``signature`` on a data table: their offsets are read
in the game build the mod was made for, and become field edits on the
installed table (``engine.bytepatch_translate``).

Game 1.13's ``inventory`` is the old table and game 2.06's the installed
one, both committed fixtures.
"""
from __future__ import annotations

import zlib
from pathlib import Path

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.json_patch_handler import own_signature
from cdumm.engine.source_bank import SourceTable
from cdumm.engine.table_lazy_206 import open_lazy

FIX = Path(__file__).parent / "fixtures"
GF = "gamedata/inventory.pabgb"


def _pair(build: str) -> tuple[bytes, bytes]:
    return tuple(zlib.decompress(
        (FIX / build / f"inventory.{ext}.zlib").read_bytes())
        for ext in ("pabgb", "pabgh"))


@pytest.fixture(scope="module")
def live():
    lz, why = open_lazy("inventory", *_pair("vanilla_b26949954"))
    assert lz is not None, why
    return lz


@pytest.fixture(scope="module")
def old():
    return SourceTable("1.13", "inventory", *_pair("vanilla113"))


class _Bank:
    def __init__(self, *tables):
        self._t = tables

    def tables(self, _stem):
        return list(self._t)


def _slots_at(old, name: str) -> int:
    """Where the record's two slot counts are in the old table."""
    rec = old.by_name(name)
    dec, why = old.decoder()
    assert dec is not None, why
    return rec.payload + C.get(dec.tree(old, rec), "_defaultSlotCount").start


def _patch(old, sig_at: int, sig_len: int, at: int, new: str) -> list[dict]:
    """The changes of a patch writing ``new`` at ``at`` of the old table,
    counted from the signature it has at ``sig_at``."""
    new = bytes.fromhex(new)
    return own_signature({
        "signature": old.body[sig_at:sig_at + sig_len].hex(),
        "changes": [{"offset": at - sig_at - sig_len,
                     "original": old.body[at:at + len(new)].hex(),
                     "patched": new.hex()}]})


def _run(live, changes, *bank, stated=""):
    return T.translate_group(1, "Bag Mod", GF, changes, live,
                             bank=_Bank(*bank), stated=stated,
                             game="game 2.06")


def _written(live, res) -> dict[tuple[str, str], int]:
    """What the translated edits make of the installed table."""
    batch = [E.BatchIntent(1, "Bag Mod", i, em.intent)
             for i, em in enumerate(res.emitted)]
    out = E.build_table_207("inventory.pabgb", live.table.body,
                            live.table.header, batch, game="game 2.06")
    assert not out.refused, out.refused
    got = C.frame_table(out.new_body, out.new_header, live.table.fields,
                        live.table.frame.key_size, table="inventory")
    now = {}
    for e in live.table.frame.entries:
        for f in live.table.fields:
            a, b = (C.get(t.tree(e.key), f[0]) for t in (live.table, got))
            if a.raw != b.raw:
                now[e.name.decode() if isinstance(e.name, bytes) else e.name,
                    f[0]] = int.from_bytes(b.raw, "little")
    return now


# ── the old inventory table ─────────────────────────────────────────────


def test_every_record_of_the_old_inventory_reads(old):
    dec, why = old.decoder()
    assert dec is not None, why
    slots = {}
    for rec in old.records().values():
        tree = dec.tree(old, rec)
        assert tree.end == rec.end - rec.payload
        slots[rec.name] = tuple(C.get(tree, f).value for f in (
            "_defaultSlotCount", "_maxSlotCount"))
    assert len(slots) == 20
    assert slots["Character"] == (50, 240)
    assert slots["CampWareHouse"] == (240, 1000)


def test_an_inventory_it_does_not_read_has_no_layout(old):
    rec = old.by_name("Quest")
    body = bytearray(old.body)
    body[rec.payload + 1] = 9       # a list of nine that isn't there
    dec, why = SourceTable("1.0", "inventory", bytes(body),
                           old.header).decoder()
    assert dec is None and "no layout" in why


# ── a bag mod ───────────────────────────────────────────────────────────


def test_a_bag_mod_writes_the_two_slot_counts(live, old):
    at = _slots_at(old, "Character")
    res = _run(live, _patch(old, at - 40, 12, at, "f401 5203"), old)
    assert not res.refusals, res.messages("game 2.06")
    assert res.source == "1.13"
    assert _written(live, res) == {("Character", "_defaultSlotCount"): 500,
                                   ("Character", "_maxSlotCount"): 850}


def test_each_patch_counts_from_its_own_signature(live, old):
    a, b = _slots_at(old, "Character"), _slots_at(old, "CampWareHouse")
    res = _run(live, _patch(old, old.by_name("Character").start, 15, a,
                            "f401 5203")
               + _patch(old, old.by_name("CampWareHouse").start, 19, b,
                        "b004 b004"), old)
    assert not res.refusals, res.messages("game 2.06")
    assert _written(live, res) == {
        ("Character", "_defaultSlotCount"): 500,
        ("Character", "_maxSlotCount"): 850,
        ("CampWareHouse", "_defaultSlotCount"): 1200,
        ("CampWareHouse", "_maxSlotCount"): 1200}


def test_without_the_old_table_it_says_which_would_help(live, old):
    at = _slots_at(old, "Character")
    res = _run(live, _patch(old, at - 40, 12, at, "f401 5203"))
    assert res.counts() == {"R-NOSOURCE": 1} and not res.emitted
    assert res.fetch_reason() == "R-NOSOURCE"


def test_offsets_that_are_plain_ones_are_read_so(live, old):
    """Some mods carry a signature their offsets don't count from."""
    at = _slots_at(old, "Character")
    chs = _patch(old, at - 40, 12, at, "f401 5203")
    chs[0]["offset"] = at
    res = _run(live, chs, old, stated="for game 1.13")
    assert not res.refusals, res.messages("game 2.06")
    assert _written(live, res)[("Character", "_maxSlotCount")] == 850
    # but then the signature shows nothing, and two numbers aren't proof
    assert _run(live, chs, old).counts() == {"R-EVIDENCE": 1}


def test_offsets_that_fit_both_ways_are_refused(live, old):
    a, b = _slots_at(old, "Quest"), _slots_at(old, "Quest") + 2
    assert old.body[a:a + 2] == old.body[b:b + 2]
    # two bytes at the very start: counted from them, `a` is read as `b`
    chs = own_signature({"signature": old.body[:2].hex(), "changes": [
        {"offset": a, "original": old.body[a:a + 2].hex(),
         "patched": "f401"}]})
    res = _run(live, chs, old, stated="for game 1.13")
    assert res.counts() == {"R-SIGNATURE": 1} and not res.emitted


def test_a_build_that_is_not_the_mods_does_not_refuse_it(live, old):
    """One change fits both ways on the installed table, which doesn't hold
    the mod's other change."""
    body = live.table.body
    end = next(e for e in range(8, 400)
               if (sig := body[e - 8:e]) and body.find(sig) == e - 8
               and body[33] == body[33 + e])
    flag = own_signature({"signature": body[end - 8:end].hex(), "changes": [
        {"offset": 33, "original": body[33:34].hex(), "patched": "10"}]})
    assert _run(live, flag).counts() == {"R-SIGNATURE": 1}
    at = _slots_at(old, "Character")
    res = _run(live, flag + _patch(old, at - 40, 12, at, "f401 5203"))
    assert set(res.counts()) <= {"R-NOSOURCE", "R-PARTIALMATCH"}
    assert res.fetch_reason()


def test_an_item_flag_is_not_shown_by_its_signature():
    """Game 1.13 and the next builds have other flags at the same offset
    from an item's name: a patch made on one fits the other's bytes."""
    pairs = {b: [zlib.decompress((FIX / b / f"iteminfo.{e}.zlib").read_bytes())
                 for e in ("pabgb", "pabgh")]
             for b in ("vanilla113", "vanilla_b24773079")}
    mine, held = (SourceTable(lb, "iteminfo", *pairs[b]) for lb, b in (
        ("1.13", "vanilla113"), ("1.16.2", "vanilla_b24773079")))
    sig = b"OrcuMer_Fabric_Gloves_I\0"
    at = [t.body.find(sig) + len(sig) + 341 for t in (mine, held)]
    assert mine.body[at[0]:at[0] + 3] == held.body[at[1]:at[1] + 3] \
        == b"\1\1\0"
    ch = T._Change(0, {"offset": 341}, b"\1\1\0", b"\0\0\1", sig)
    assert not T._signature_shows(held, [ch], {0: at[1]},
                                  {(1004882, "_isDyeable"): None})


# ── when a signature shows where a change belongs ───────────────────────


@pytest.mark.parametrize("case", [
    "both", "one of two alike", "another record", "signature twice",
    "list entry", "a flag", "placed by its record"])
def test_a_signature_shows_only_so_much(live, old, case):
    quest = _slots_at(old, "Quest")
    if case == "both":                  # 300 and 300: there once together
        chs = _patch(old, old.by_name("Quest").start, 11, quest, "f401 f401")
        assert not _run(live, chs, old).refusals
        return
    if case == "one of two alike":      # the other 300 fits as well
        chs = _patch(old, old.by_name("Quest").start, 11, quest, "f401")
    elif case == "another record":
        at = _slots_at(old, "Character")
        chs = _patch(old, old.by_name("Money").start, 11, at, "f401 5203")
    elif case == "signature twice":
        at = _slots_at(old, "Money")
        sig = old.body.find(b"\x28\x80\x02")
        assert old.body.count(b"\x28\x80\x02") > 1 and sig < at
        chs = _patch(old, sig, 3, at, "1500 f100")
    elif case == "a flag":              # not a slot count
        rec, (dec, _why) = old.by_name("Bank"), old.decoder()
        n = C.get(dec.tree(old, rec), "_needSaveSlotCount")
        chs = _patch(old, rec.start, 10, rec.payload + n.start, "00")
    elif case == "placed by its record":    # not by its signature
        rec = old.by_name("Quest")
        chs = _patch(old, rec.start, 11, quest, "f401 f401")
        chs[0].update(record_key=rec.key, offset=0,
                      record_rel_offset=quest - rec.start)
    else:
        rec, (dec, _why) = old.by_name("Housing_Dresser"), old.decoder()
        n = C.get(dec.tree(old, rec), "_pushableItemTypeList[0]")
        chs = _patch(old, rec.start, 21, rec.payload + n.start, "c54469")
    res = _run(live, chs, old)
    assert res.counts() == {"R-EVIDENCE": 1}, res.messages("game 2.06")
    assert not res.emitted
    assert not _run(live, chs, old, stated="for game 1.13").refusals


def test_a_signature_is_no_proof_on_a_newer_build(live):
    """Neighbouring 2.06+ builds share most bytes: the mod has to name the
    game version, as without a signature."""
    now = SourceTable("2.06", "inventory", live.table.body, live.table.header)
    rec = now.by_name("Character")
    at = C.get(live.tree(rec.key), "_defaultSlotCount").start
    assert now.body[at:at + 2] == b"\x32\x00"
    # both slot counts, and the text id between them as it is
    res = _run(live, _patch(now, rec.start, 11, at, "f401"
                            + now.body[at + 2:at + 6].hex() + "5203"))
    assert res.counts() == {"R-EVIDENCE": 1} and not res.emitted


def test_a_signed_change_is_not_at_a_plain_place(live, old):
    at = _slots_at(old, "Character")
    (ch,), _bad = T._shape(_patch(old, at - 40, 12, at, "f401"), "M", GF)
    assert T._plain_spans([ch], {0: at}) == []
    ch.raw["offset"] = at
    assert T._plain_spans([ch], {0: at}) == [(at, at + 2)]
