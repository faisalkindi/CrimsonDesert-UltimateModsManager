"""Byte patches translated onto a real game 2.07.0x table.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
The round trip from an older build also needs that build: set
CDUMM_SOURCE_BANK to a read-only game 2.06 copy (the same variable the
Apply reads its extra source builds from).

* Patches made on the installed bytes themselves translate, with no
  source build, and every field reads back what the patch wrote.
* Whole-value patches made on game 2.06's iteminfo (40 records) are
  translated or refused; every value written reads back exactly as the
  patch meant, and nothing outside the touched records changes.
* Game 1.13's iteminfo (the committed fixture, read with the native
  parser): ``max_endurance`` patches land on 2.07's ``_maxEndurance``.
* Game 1.13's skill table has no exact reader in CDUMM: refused.
* A small mod made on game 2.06 whose text also names the installed
  game ("not for 2.07.03 yet") isn't written into it.
* dropsetinfo's own rules hold for translated patches: the total drop
  rate, the 65535 after a rolled drop's amounts, the twin item key.
* Native values: two changes inside one value both land; a float's sign
  bit alone (0.0 -> -0.0) is a change.
"""
from __future__ import annotations

import json
import os
import random
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.source_bank import (
    SourceBank,
    SourceTable,
    _copy_root,
    _from_game_copy,
)
from cdumm.engine.table_lazy_206 import open_lazy

FIXTURES = Path(__file__).parent / "fixtures"


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    root = _copy_root(Path(raw))
    if root is None:
        return None
    try:
        paver = (root / "meta" / "0.paver").read_bytes()
    except OSError:
        return None
    return root if paver[:4] == b"\x02\x00\x07\x00" else None


GAME = _game_root()

needs_207 = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

pytestmark = needs_207


@pytest.fixture(scope="module")
def items():
    pair = _from_game_copy(GAME, "iteminfo")
    assert pair is not None
    lz, why = open_lazy("iteminfo", *pair)
    assert lz is not None, why
    return lz


def _value_leaves(tree, width=4):
    for path, n in C.iter_paths(tree):
        if n.children is not None or n.kind != C.INT \
                or n.end - n.start != width:
            continue
        p = n.parent
        if p is not None and p.kind in (C.OPT, C.VARIANT) and p.children \
                and p.children[0] is n:
            continue
        yield path, n


def _check_built(lz, res):
    """Build the emitted intents; every value must read back as emitted
    and every other record must be unchanged."""
    batch = [E.BatchIntent(1, res.mod_name, i, em.intent)
             for i, em in enumerate(res.emitted)]
    out = E.build_table_207(lz.stem + ".pabgb", lz.table.body,
                            lz.table.header, batch, game="game 2.07")
    assert not out.refused, out.refused
    nt = C.frame_table(out.new_body, out.new_header, lz.table.fields,
                       lz.table.frame.key_size, table=lz.stem)
    for em in res.emitted:
        assert C.get(nt.tree(em.key), em.path).raw == em.expected, em.path
    touched = {em.key for em in res.emitted}
    old, new = lz.table.frame.by_key(), nt.frame.by_key()
    for k, e in old.items():
        if k in touched:
            continue
        n = new[k]
        assert (lz.table.body[e.offset:e.offset + e.size]
                == out.new_body[n.offset:n.offset + n.size]), k


def test_patches_on_the_installed_bytes_read_back(items):
    rng = random.Random(207)
    keys = rng.sample(sorted(items.table.frame.by_key()), 30)
    body = items.table.body
    changes = []
    for k in keys:
        leaves = list(_value_leaves(items.tree(k)))
        if not leaves:
            continue
        _path, n = rng.choice(leaves)
        new = bytes([(body[n.start] + 1) % 256]) + body[n.start + 1:n.end]
        changes.append({"offset": n.start,
                        "original": body[n.start:n.end].hex(),
                        "patched": new.hex()})
    res = T.translate_group(1, "Live Tweak", "gamedata/iteminfo.pabgb",
                            changes, items, game="game 2.07",
                            stated="for game 2.07")
    assert res.source is None
    assert res.translated == len(changes), res.messages("game 2.07")
    _check_built(items, res)


def test_a_mod_naming_the_installed_version_goes_through_one_apply(tmp_path):
    """Two bytes are too little evidence of the version a patch was made
    for, so the mod's text decides: the Apply reads the install's own
    version (the write policy pinning the same table bytes names an
    earlier one). vehicleinfo has a dlc_01 copy holding the same value,
    so the edit isn't kept out for it."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine import format3_apply as fa
    label = F.game_label(GAME)
    title = f"Small Seat Mod for {label}"
    pair = _from_game_copy(GAME, "vehicleinfo")
    lz, why = open_lazy("vehicleinfo", *pair)
    assert lz is not None, why
    n = C.get(lz.tree(16960), "_uiMapTextureInfo")
    ch = {"offset": n.start, "original": n.raw.hex(),
          "patched": (bytes([n.raw[0] ^ 1]) + n.raw[1:]).hex()}
    gf = "gamedata/vehicleinfo.pabgb"
    src = tmp_path / "seat.json"
    src.write_text(json.dumps(
        {"name": title, "patches": [{"game_file": gf, "changes": [ch]}]}),
        encoding="utf-8")
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE mods (id INTEGER PRIMARY KEY, name TEXT, "
                "json_source TEXT, enabled INT, mod_type TEXT, "
                "priority INT, disabled_patches TEXT, custom_values TEXT)")
    con.execute("INSERT INTO mods VALUES (1, ?, ?, 1, 'paz', 1, NULL, NULL)",
                (title, str(src)))
    agg = {gf: [dict(ch, _source_mod_id=1)]}
    warns: list[str] = []
    fa.expand_format3_into_aggregated(
        agg, {}, SimpleNamespace(connection=con),
        vanilla_extractor=lambda t: (
            pair if t.rsplit("/", 1)[-1].startswith("vehicleinfo") else None),
        warnings_out=warns, game_dir=GAME)
    assert not warns, warns
    got = bytearray(pair[0])
    for c in (c for cs in agg.values() for c in cs):
        pb = bytes.fromhex(c["patched"])
        got[c["offset"]:c["offset"] + len(pb)] = pb
    want = bytearray(pair[0])
    want[n.start] ^= 1
    assert got == want


def test_patches_made_on_206_mean_the_same_values_on_207(items):
    bank = SourceBank.from_env()
    src = next((t for t in bank.tables("iteminfo") if t.label == "2.06"),
               None)
    if src is None:
        pytest.skip("set CDUMM_SOURCE_BANK to a game 2.06 copy")
    if src.sha == SourceTable("x", "iteminfo", items.table.body,
                                items.table.header).sha:
        pytest.skip("2.06's iteminfo is this install's")
    dec, why = src.decoder()
    assert dec is not None, why
    rng = random.Random(206)
    recs = list(src.records().values())
    picks = rng.sample(recs, 40)
    changes, meant = [], {}
    for rec in picks:
        tree = dec.tree(src, rec)
        leaves = list(_value_leaves(tree))
        if not leaves:
            continue
        path, n = rng.choice(leaves)
        at = rec.payload + n.start
        old = src.body[at:at + 4]
        new = struct.pack("<I", (struct.unpack("<I", old)[0] + 1) & 0xFFFFFFFF)
        changes.append({"offset": at, "original": old.hex(),
                        "patched": new.hex()})
        meant[(rec.key, path)] = new
    res = T.translate_group(1, "Made For 2.06", "gamedata/iteminfo.pabgb",
                            changes, items, bank=bank, game="game 2.07",
                            stated="for game 2.06")
    assert res.source == "2.06", res.messages("game 2.07")
    assert res.translated + len(res.refused_changes()) == len(changes)
    assert res.translated > len(changes) // 2, res.messages("game 2.07")
    allowed = {"R-VALUECHANGED", "R-ELEMCHANGED", "R-FIELDGONE",
               "R-FIELDTYPE", "R-RECORDGONE", "R-SIBLING", "R-NOMAP"}
    assert set(res.counts()) <= allowed, res.messages("game 2.07")
    # Each emitted value is the one the patch wrote, on the same record.
    for em in res.emitted:
        assert any(k == em.key and v == em.expected
                   for (k, _p), v in meant.items()), em.path
    _check_built(items, res)


def _native_offset(src, dec, rec, name):
    """Where ``name`` starts in ``rec`` (whole-record offset), found by
    changing one byte at a time until only that field changes."""
    whole = bytes(src.body[rec.start:rec.end])
    base = dec.record(rec)
    for p in range(len(whole)):
        b = bytearray(whole)
        b[p] ^= 0x01
        try:
            got, end = dec.parse(bytes(b))
        except Exception:  # noqa: BLE001, S112 - a shape change: not this byte
            continue
        if end != len(whole):
            continue
        diff = [k for k in base if base[k] != got.get(k)]
        if diff == [name]:
            return p
    return None


def test_113_max_endurance_lands_on_207s_field(items):
    bank = SourceBank([FIXTURES / "vanilla113"])
    src = next((t for t in bank.tables("iteminfo") if t.label == "1.13"),
               None)
    assert src is not None
    dec, why = src.decoder()
    assert dec is not None and dec.kind == "native", why
    kind = dict(dec.spec())["max_endurance"]
    fmt, w = T._NATIVE_W[kind]
    live_keys = set(items.table.frame.by_key())
    changes = []
    for rec in src.records().values():
        if rec.key not in live_keys or dec.record(rec)["max_endurance"] == 0:
            continue
        p = _native_offset(src, dec, rec, "max_endurance")
        if p is None:
            continue
        at = rec.start + p
        old = src.body[at:at + w]
        new = struct.pack(fmt, struct.unpack(fmt, old)[0] - 1)
        changes.append({"offset": at, "original": old.hex(),
                        "patched": new.hex()})
        if len(changes) == 12:
            break
    assert len(changes) == 12
    res = T.translate_group(1, "Durability 1.13", "gamedata/iteminfo.pabgb",
                            changes, items, bank=bank, game="game 2.07",
                            stated="for game 1.13")
    assert res.source == "1.13", res.messages("game 2.07")
    assert res.translated == 12, res.messages("game 2.07")
    assert {em.path for em in res.emitted} == {"_maxEndurance"}
    for em, ch in zip(res.emitted, changes):
        assert em.expected.hex() == ch["patched"]
    _check_built(items, res)


def test_113_skill_has_no_exact_reader(items):
    pair = _from_game_copy(GAME, "skill")
    lz, why = open_lazy("skill", *pair)
    if lz is None:
        pytest.skip(f"skill isn't writable here: {why}")
    bank = SourceBank([FIXTURES / "vanilla113"])
    src = next(t for t in bank.tables("skill") if t.label == "1.13")
    recs = list(src.records().values())[:4]
    changes = [{"offset": r.payload + 4,
                "original": src.body[r.payload + 4:r.payload + 8].hex(),
                "patched": "01000000"} for r in recs]
    res = T.translate_group(1, "Skill 1.13", "gamedata/skill.pabgb",
                            changes, lz, bank=bank, game="game 2.07",
                            stated="for 1.13")
    assert res.translated == 0
    assert set(res.counts()) == {"R-NODECODER"}, res.messages("game 2.07")


def _native_case(items, name, pred, w):
    """The 1.13 fixture's iteminfo, one live record whose native ``name``
    satisfies ``pred``: ``(bank, src, dec, rec, offset of name)``. The
    installed table holds other bytes at that offset (else it, too, would
    be a build the change could be for)."""
    bank = SourceBank([FIXTURES / "vanilla113"])
    src = next(t for t in bank.tables("iteminfo") if t.label == "1.13")
    dec, why = src.decoder()
    assert dec is not None, why
    live_keys = set(items.table.frame.by_key())
    for rec in src.records().values():
        if rec.key in live_keys and pred(dec.record(rec)[name]):
            p = _native_offset(src, dec, rec, name)
            if p is None:
                continue
            at = rec.start + p
            if any(items.table.body[at + i] != src.body[at + i]
                   for i in range(w)):
                return bank, src, dec, rec, at
    pytest.skip(f"no 1.13 record with such a {name}")


def test_113_two_changes_inside_one_value_both_land(items):
    """A byte-diff tool writes 6400 -> ffff as two one-byte changes: the
    value built is ffff, not 64ff."""
    w = 2
    bank, src, dec, _rec, at = _native_case(
        items, "max_endurance",
        lambda v: v and (v & 0xFF) != 0xFF and v >> 8 != 0xFF, w)
    assert T._NATIVE_W[dict(dec.spec())["max_endurance"]][1] == w
    changes = [{"offset": at + i, "original": src.body[at + i:at + i + 1].hex(),
                "patched": "ff"} for i in range(w)]
    res = T.translate_group(1, "Split 1.13", "gamedata/iteminfo.pabgb",
                            changes, items, bank=bank, game="game 2.07",
                            stated="for game 1.13")
    assert res.translated == w, res.messages("game 2.07")
    (em,) = res.emitted
    assert em.expected == b"\xff" * w
    _check_built(items, res)


def test_113_a_float_sign_bit_alone_is_a_change(items):
    """0.0 -> -0.0 compares equal as a number; as bytes it is a change,
    and it is written."""
    kinds = dict(SourceBank([FIXTURES / "vanilla113"]).tables("iteminfo")[0]
                 .decoder()[0].spec())
    name = next((n for n, k in kinds.items() if k == "f32"), None)
    if name is None:
        pytest.skip("no f32 field in the 1.13 reader")
    bank, _src, _dec, _rec, at = _native_case(
        items, name, lambda v: v == 0.0 and struct.pack("<f", v)
        == b"\x00\x00\x00\x00", 4)
    ch = {"offset": at, "original": "00000000", "patched": "00000080"}
    res = T.translate_group(1, "Sign 1.13", "gamedata/iteminfo.pabgb",
                            [ch], items, bank=bank, game="game 2.07",
                            stated="for game 1.13")
    if res.counts().get("R-NOMAP") or res.counts().get("R-VALUECHANGED"):
        pytest.skip(f"{name} doesn't map onto 2.07 here")
    assert res.translated == 1, res.messages("game 2.07")
    (em,) = res.emitted
    assert em.expected[-4:] == b"\x00\x00\x00\x80"
    _check_built(items, res)


@pytest.mark.parametrize("text", [
    "Made for game 2.06. Not compatible with game 2.07.03 yet.",
    "Made for game 2.06. Will be updated for patch 2.07.03 soon.",
    "patch 2.07.03: offsets redone. patch 2.06: first version.",
])
def test_a_mod_naming_two_versions_isnt_read_as_the_installed_games(text):
    """One-change mods whose original bytes the installed skill table
    holds at the same offset, on common values: no evidence at all."""
    lz, why = open_lazy("skill", *_from_game_copy(GAME, "skill"))
    if lz is None:
        pytest.skip(f"skill isn't writable here: {why}")
    body = lz.table.body
    rng = random.Random(11)
    n = 0
    for key in rng.sample(sorted(lz.table.frame.by_key()), 40):
        leaves = [x for _p, x in _value_leaves(lz.tree(key))
                  if x.raw in (bytes(4), b"\x01\x00\x00\x00")]
        if not leaves:
            continue
        x = rng.choice(leaves)
        ch = {"offset": x.start, "original": body[x.start:x.end].hex(),
              "patched": "02000000"}
        res = T.translate_group(1, "Small", "gamedata/skill.pabgb", [ch],
                                lz, game="game 2.07.03", stated=text)
        assert not res.emitted, res.messages("g")
        assert set(res.counts()) <= {"R-EVIDENCE", "R-STRUCT"}
        n += "R-EVIDENCE" in res.counts()
    assert n


# ── the table's own rules, beside what the patch wrote ──────────────────

DROP = "_list[0].m0.v.value.v"


def _dropset(edit: dict[str, int]):
    """A one-drop, unrolled dropsetinfo set patched on the installed
    bytes: ``(what the record held, what it holds built, notes)`` as
    ``{path: value}`` of its values."""
    lz, why = open_lazy("dropsetinfo", *_from_game_copy(GAME, "dropsetinfo"))
    if lz is None:
        pytest.skip(f"dropsetinfo isn't writable here: {why}")
    names = lz.field_names()

    def fits(k):
        t = lz.tree(k)
        if len(t.children[names.index("_list")].children) != 1 \
                or int(t.children[names.index("_dropRollCount")].value):
            return False
        try:
            return C.get(t, f"{DROP}.m1.pre.m8").value < 100 \
                and C.get(t, f"{DROP}.m1.value").kind == C.INT
        except C.CodecError:
            return False
    key = next(k for k in sorted(lz.table.frame.by_key()) if fits(k))

    def values(tree):
        return {p: n.raw for p, n in C.iter_paths(tree) if n.children is None}
    body, tree = lz.table.body, lz.tree(key)
    was = values(tree)
    changes = []
    for path, v in edit.items():
        n = C.get(tree, path)
        assert body[n.start:n.end] == n.raw
        changes.append({"offset": n.start, "original": n.raw.hex(),
                        "patched": v.to_bytes(len(n.raw), "little").hex()})
    res = T.translate_group(1, "Drops", "gamedata/dropsetinfo.pabgb",
                            changes, lz, game="game 2.07",
                            stated="for game 2.07")
    assert res.translated == len(edit), res.messages("game 2.07")
    out = E.build_table_207(
        "dropsetinfo.pabgb", body, lz.table.header,
        [E.BatchIntent(1, "Drops", i, em.intent)
         for i, em in enumerate(res.emitted)], game="game 2.07")
    assert not out.refused, out.refused
    nt = C.frame_table(out.new_body, out.new_header, lz.table.fields,
                       lz.table.frame.key_size, table="dropsetinfo")
    now = values(nt.tree(key))
    for path, v in edit.items():
        assert int.from_bytes(now[path], "little") == v
    extra = {p: int.from_bytes(now[p], "little") for p in now
             if now[p] != was.get(p) and p not in edit}
    return extra, " ".join(out.notes)


def test_a_patched_drop_rate_brings_the_total_with_it():
    extra, notes = _dropset({f"{DROP}.m1.pre.m4": 123_456})
    assert extra == {"_totalDropRate": 123_456}
    assert "total drop rate" in notes


def test_a_total_the_patch_writes_itself_is_kept():
    extra, _n = _dropset({f"{DROP}.m1.pre.m4": 123_456,
                          "_totalDropRate": 2_000_000})
    assert extra == {}


def test_a_patched_roll_count_fills_the_drops_last_number():
    extra, notes = _dropset({"_dropRollCount": 3})
    assert extra == {f"{DROP}.m1.pre.m8": 65535}
    assert "65535" in notes


def test_a_patched_drop_item_changes_both_copies_of_its_key(items):
    new = next(k for k in sorted(items.table.frame.by_key()) if k > 1000)
    extra, notes = _dropset({f"{DROP}.m1.value": new})
    assert extra == {f"{DROP}.m0": new}
    assert "held twice" in notes
