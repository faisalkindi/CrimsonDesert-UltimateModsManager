"""JSON byte patches on game 2.06+ tables, translated into field edits
(``engine.bytepatch_translate``), without a game.

The installed table is the committed 2.06 ``regioninfo`` fixture, which
the 2.07 write policy opens (``table_lazy_206.open_lazy``). An "older
build" is made from it here: the same records in the pre-2.04 framing
(``[key][u32 name_len][name]payload`` and a ``[count][key][offset]``
.pabgh), read with the installed table's own layout. A byte offset into
that copy names a field the same way an old mod's offset does, so each
case below is one an old mod can produce, built byte by byte.
"""
from __future__ import annotations

import dataclasses
import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.json_patch_handler import own_signature
from cdumm.engine.source_bank import SourceTable
from cdumm.engine.table_lazy_206 import open_lazy

FIX = Path(__file__).parent / "fixtures" / "vanilla_b26949954"
GF = "gamedata/regioninfo.pabgb"
#: A mod's words naming the installed game ("game 2.07" below): a handful
#: of bytes on the installed table is too little evidence by itself.
LIVE = "for game 2.07"


def _z(name: str) -> bytes:
    return zlib.decompress((FIX / f"{name}.zlib").read_bytes())


@pytest.fixture(scope="module")
def live():
    lz, why = open_lazy("regioninfo", _z("regioninfo.pabgb"),
                        _z("regioninfo.pabgh"))
    assert lz is not None, why
    return lz


class _Bank:
    """A source bank holding the given tables."""

    def __init__(self, *tables: SourceTable) -> None:
        self._t = list(tables)

    def tables(self, stem: str) -> list[SourceTable]:
        return [t for t in self._t if t.stem == stem]


def _records(lz) -> list[tuple[int, bytes, bytes]]:
    """``(key, name, payload)`` of every record, in body order."""
    ks = lz.table.frame.key_size
    body = lz.table.body
    return [(e.key, e.name, body[e.offset + ks + 4:e.offset + e.size])
            for e in sorted(lz.table.frame.entries, key=lambda e: e.offset)]


def _old(recs, label="1.00", lz=None) -> tuple[SourceTable, dict[int, int]]:
    """The pre-2.04 build of ``recs``; also ``{key: payload offset}``."""
    body, header = bytearray(), bytearray(struct.pack("<H", len(recs)))
    at = {}
    for key, name, payload in recs:
        header += struct.pack("<II", key, len(body))
        body += struct.pack("<II", key, len(name)) + name
        at[key] = len(body)
        body += payload
    t = SourceTable(label, "regioninfo", bytes(body), bytes(header),
                    fields=list(lz.table.fields))
    return t, at


def _leaves(lz, key, width=4):
    """Value leaves of record ``key`` that are ``width`` bytes: ``(path,
    offset in the payload)``."""
    tree = lz.tree(key)
    rec = lz.table.record(key)
    base = rec.span[0] + lz.table.frame.key_size + 4
    out = []
    for path, n in C.iter_paths(tree):
        if n.children is None and n.kind == C.INT and n.end - n.start == width:
            p = n.parent
            if p is not None and p.kind in (C.OPT, C.VARIANT) \
                    and p.children and p.children[0] is n:
                continue
            out.append((path, n.start - base))
    return out


def _change(buf: bytes, off: int, new: bytes) -> dict:
    return {"offset": off, "original": buf[off:off + len(new)].hex(),
            "patched": new.hex()}


def _bump(b: bytes) -> bytes:
    return bytes([(b[0] + 1) % 256]) + b[1:]


def _run(lz, changes, *bank, stated="", mod="Old Mod"):
    return T.translate_group(7, mod, GF, changes, lz, bank=_Bank(*bank),
                             stated=stated, game="game 2.07")


def _built(lz, res):
    batch = [E.BatchIntent(7, "Old Mod", i, em.intent)
             for i, em in enumerate(res.emitted)]
    out = E.build_table_207("regioninfo.pabgb", lz.table.body,
                            lz.table.header, batch, game="game 2.07")
    assert not out.refused, out.refused
    return C.frame_table(out.new_body, out.new_header, lz.table.fields,
                         lz.table.frame.key_size, table="regioninfo")


def _pick(lz, n=1, width=4):
    """``n`` records with a ``width``-byte leaf: ``[(key, path, off)]``."""
    got = []
    for key, _name, _p in _records(lz):
        ls = _leaves(lz, key, width)
        if ls:
            got.append((key, *ls[0]))
        if len(got) == n:
            return got
    raise AssertionError("not enough leaves")


# ── translating ──────────────────────────────────────────────────────

def test_a_patch_on_the_installed_bytes_is_a_field_edit(live):
    (key, path, off), = _pick(live)
    rec = live.table.record(key)
    at = rec.span[0] + live.table.frame.key_size + 4 + off
    body = live.table.body
    new = _bump(body[at:at + 4])
    res = _run(live, [_change(body, at, new)], stated=LIVE)
    assert res.translated == 1 and not res.refusals
    assert res.source is None
    (em,) = res.emitted
    assert (em.key, em.path) == (key, path)
    assert em.intent.op == "set" and em.intent.new == {"$raw": new.hex()}
    # the value it was made against, checked when the batch is built
    assert em.intent.old == {"$raw": body[at:at + 4].hex()}
    assert C.get(_built(live, res).tree(key), path).raw == new


def test_an_old_builds_offsets_map_onto_the_installed_fields(live):
    """Four records, one 4-byte field each, made for "game 1.00": the
    offsets are the old framing's, the values land on 2.07's fields."""
    src, at = _old(_records(live), lz=live)
    picks = _pick(live, 4)
    changes = [_change(src.body, at[k] + off, _bump(
        src.body[at[k] + off:at[k] + off + 4])) for k, _p, off in picks]
    res = _run(live, changes, src, stated="for game 1.00")
    assert res.translated == 4, res.messages("game 2.07")
    assert res.source == "1.00"
    built = _built(live, res)
    for (k, path, _off), ch in zip(picks, changes):
        assert C.get(built.tree(k), path).raw.hex() == ch["patched"]


def test_too_little_evidence_for_an_old_build_is_refused(live):
    src, at = _old(_records(live), lz=live)
    (k, _path, off), = _pick(live)
    o = at[k] + off
    ch = _change(src.body, o, _bump(src.body[o:o + 4]))
    res = _run(live, [ch], src)
    assert res.counts() == {"R-EVIDENCE": 1}
    # The mod naming that game version is evidence enough.
    res = _run(live, [ch], src, stated="Made for Crimson Desert 1.00")
    assert res.translated == 1 and res.source == "1.00"


def test_a_partial_leaf_patch_keeps_the_other_bytes(live):
    (key, path, off), = _pick(live)
    rec = live.table.record(key)
    at = rec.span[0] + live.table.frame.key_size + 4 + off
    body = live.table.body
    res = _run(live, [_change(body, at + 1,
                              bytes([(body[at + 1] + 1) % 256]))],
               stated=LIVE)
    assert res.translated == 1
    want = bytearray(body[at:at + 4])
    want[1] = (want[1] + 1) % 256
    assert C.get(_built(live, res).tree(key), path).raw == bytes(want)


# ── refusals ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("change, code", [
    ({"type": "insert", "offset": 40, "bytes": "00"}, "R-INSERT"),
    ({"offset": 40, "patched": "05"}, "R-NOORIG"),
    ({"offset": 40, "original": "00", "patched": "0505"}, "R-RESIZE"),
], ids=["insert", "no-original", "resize"])
def test_a_change_of_the_wrong_shape_refuses_its_group(live, change, code):
    ok = _change(live.table.body, 41, b"\x07")
    res = _run(live, [change, ok])
    assert res.translated == 0
    assert res.counts()[code] == 2   # the other change goes with it
    assert not res.emitted


def test_bytes_no_build_holds_are_refused(live):
    res = _run(live, [{"offset": 40, "original": "77", "patched": "05"}])
    assert res.counts() == {"R-NOSOURCE": 1}
    msgs = res.messages("game 2.07")
    assert "'Old Mod'" in msgs[0] and GF in msgs[0]
    assert "offset 40" in msgs[0] and "[R-NOSOURCE]" in msgs[0]
    assert msgs[-1] == (f"'Old Mod': {GF}: 0 of 1 change(s) applied as "
                        f"field edits on game 2.07.")


def test_a_patch_on_the_key_or_ordinal_is_refused(live):
    e = sorted(live.table.frame.entries, key=lambda e: e.offset)[3]
    res = _run(live, [_change(live.table.body, e.offset + 1, b"\x7f")],
               stated=LIVE)
    assert res.counts() == {"R-HEADER": 1}


def test_a_patch_across_two_records_is_refused(live):
    e = sorted(live.table.frame.entries, key=lambda e: e.offset)[3]
    end = e.offset + e.size
    body = live.table.body
    res = _run(live, [_change(body, end - 2, b"\x01\x02\x03\x04")],
               stated=LIVE)
    assert res.counts() == {"R-CROSS": 1}


def test_a_patch_on_a_list_count_is_refused(live):
    for key, _n, _p in _records(live):
        tree = live.tree(key)
        for _path, n in C.iter_paths(tree):
            if n.kind in (C.LIST,) and n.children:
                count_at = n.start
                break
        else:
            continue
        break
    else:
        pytest.skip("no list in the fixture")
    body = live.table.body
    res = _run(live, [_change(body, count_at,
                              _bump(body[count_at:count_at + 1]))],
               stated=LIVE)
    assert res.counts() == {"R-STRUCT": 1}, res.messages("g")


def test_a_value_the_game_changed_is_refused_with_its_record(live):
    """The old build's value differs from 2.07's: the patch meant to
    change a value that is no longer there. A second change to the same
    record goes with it; one to another record is kept."""
    recs = _records(live)
    (k1, _p1, off1), (k2, _p2, off2) = _pick(live, 2)
    leaves1 = _leaves(live, k1)
    assert len(leaves1) >= 2
    off1b = leaves1[1][1]
    i = next(i for i, r in enumerate(recs) if r[0] == k1)
    key, name, payload = recs[i]
    p = bytearray(payload)
    p[off1] = (p[off1] + 9) % 256           # the game changed this value
    recs = recs[:i] + [(key, name, bytes(p))] + recs[i + 1:]
    src, at = _old(recs, lz=live)
    chs = [_change(src.body, at[k1] + off1, b"\x01\x00\x00\x00"),
           _change(src.body, at[k1] + off1b, b"\x02\x00\x00\x00"),
           _change(src.body, at[k2] + off2, b"\x03\x00\x00\x00")]
    res = _run(live, chs, src, stated="game 1.00")
    c = res.counts()
    assert c["R-VALUECHANGED"] == 1 and c["R-SIBLING"] == 1, c
    assert res.translated == 1
    assert [(em.key) for em in res.emitted] == [k2]


def test_a_record_the_game_dropped_is_refused(live):
    recs = _records(live)
    gone = (0x7FFF_FFF0, b"Gone_Region", recs[0][2])
    src, at = _old(recs + [gone], lz=live)
    (k, _p, off), = _pick(live)
    chs = [_change(src.body, at[gone[0]] + off, b"\x01\x00\x00\x00"),
           _change(src.body, at[k] + off, b"\x02\x00\x00\x00")]
    res = _run(live, chs, src, stated="game 1.00")
    assert res.counts()["R-RECORDGONE"] == 1, res.messages("g")
    assert res.translated == 1


def test_some_changes_matching_an_old_build_is_refused(live):
    src, at = _old(_records(live), lz=live)
    picks = _pick(live, 4)
    chs = [_change(src.body, at[k] + off, b"\x01\x00\x00\x00")
           for k, _p, off in picks]
    chs[0]["original"] = "deadbeef"
    res = _run(live, chs, src, stated="1.00")
    assert res.counts() == {"R-PARTIALMATCH": 4}, res.messages("g")


# ── the engine's raw value form ──────────────────────────────────────

def test_the_engine_writes_raw_bytes_into_a_whole_value(live):
    (key, path, _off), = _pick(live)
    it = Format3Intent("", key, path, "set", {"$raw": "78563412"})
    out = E.build_table_207("regioninfo.pabgb", live.table.body,
                            live.table.header,
                            [E.BatchIntent(1, "m", 0, it)], game="g")
    assert not out.refused
    nt = C.frame_table(out.new_body, out.new_header, live.table.fields,
                       live.table.frame.key_size, table="regioninfo")
    assert C.get(nt.tree(key), path).raw == bytes.fromhex("78563412")


def test_the_engine_refuses_raw_bytes_of_the_wrong_width(live):
    (key, path, _off), = _pick(live)
    it = Format3Intent("", key, path, "set", {"$raw": "7856"})
    out = E.build_table_207("regioninfo.pabgb", live.table.body,
                            live.table.header,
                            [E.BatchIntent(1, "m", 0, it)], game="g")
    assert out.refused and not out.changes


# ── certainty (the 2026-12-18 reviews) ───────────────────────────────

def _coincidence(live, src, at):
    """A 4-byte value of an older build ``src`` whose bytes the installed
    table holds at the same offset but reads as another value: ``(the
    change, its record key in src)``."""
    lb = live.table.body
    for key, _n, _p in _records(live):
        for _path, off in _leaves(live, key):
            o = at[key] + off
            if src.body[o:o + 4] != lb[o:o + 4]:
                continue
            ch = _change(src.body, o, _bump(src.body[o:o + 4]))
            chs, _bad = T._shape([ch], "m", GF)
            outs = []
            for t in (src, T.SourceTable("2.07", "regioninfo", lb,
                                          live.table.header, live=True)):
                ctx = T._Ctx("m", GF, "game 2.07", t, live)
                sl, _r = T._translate_from(ctx, chs, {0: o})
                outs.append(sorted((k, bytes(v[1])) for k, v in sl.items()))
            if outs[0] and outs[1] and outs[0] != outs[1]:
                return ch, key
    pytest.skip("no coincidence between the two framings here")


def test_the_installed_game_does_not_win_by_matching(live):
    """An old build's change whose bytes the installed table holds at the
    same offset under another value: no longer read as made for the
    installed game. Two builds reading it differently refuse it, even
    when the mod names one; with only the installed game held, one
    change is too little evidence."""
    src, at = _old(_records(live), lz=live)
    ch, _key = _coincidence(live, src, at)
    res = _run(live, [ch], src)
    assert res.counts() == {"R-AMBIGUOUS": 1}, res.messages("g")
    assert not res.emitted
    res = _run(live, [ch], src, stated="for game 1.00")
    assert res.counts() == {"R-AMBIGUOUS": 1}, res.messages("g")
    res = _run(live, [ch])
    assert res.counts() == {"R-EVIDENCE": 1}, res.messages("g")
    assert "bits of evidence" in res.messages("g")[0]


def test_many_uncommon_originals_are_evidence_enough(live):
    """No version named: changes whose original bytes are rare in the
    table prove the build by themselves."""
    body = live.table.body
    changes = []
    for key, _n, _p in _records(live):
        rec = live.table.record(key)
        base = rec.span[0] + live.table.frame.key_size + 4
        for _path, off in _leaves(live, key):
            at = base + off
            if body.count(body[at:at + 4]) <= 4 and len(changes) < 12:
                changes.append(_change(body, at, _bump(body[at:at + 4])))
    assert len(changes) == 12
    res = _run(live, changes)
    assert res.translated == 12, res.messages("g")
    assert res.source is None


@pytest.mark.parametrize("text, label, said", [
    ("for game 1.13", "1.13", True),
    ("Crimson Desert v1.13.00 balance", "1.13", True),
    ("works on patch 1.13", "1.13", True),
    ("game 1.13.00", "1.13", True),
    ("Mod version 1.13", "1.13", False),       # the mod's own number
    ("1.13", "1.13", False),
    ("for game 2.07.03", "2.07", False),       # another build
    ("for game 2.07", "2.07.03", False),
    ("for game 2.07.02",
     "2.07.02 (or a later build with the same table bytes)", True),
    ("for game 1.130", "1.13", False),
    ("made for game 2.06.01", "2.06.1", True),
    ("Infinite Stamina v1.0 for game 1.13", "1.13", True),
    ("Infinite Stamina (Crimson Desert 1.13)", "1.13", True),
    ("No Cooldown for game 1.13\nMod version 1.0.2", "1.13", True),
    # another version beside it: which one it was made on isn't said
    ("Made for game 2.06. Not compatible with game 2.07.03 yet.",
     "2.07.03", False),
    ("Made for game 2.06. Not compatible with game 2.07.03 yet.",
     "2.06", False),
    ("Made for game 2.06. Will be updated for patch 2.07.03 soon.",
     "2.07.03", False),
    ("Made for game 2.07.03. Not tested on 2.06", "2.07.03", False),
    ("Changelog\npatch 2.07.03: offsets redone\npatch 2.07.02: first",
     "2.07.03", False),
    ("for game 1.13 / 1.14", "1.13", False),
    ("Crimson Desert 1.13-1.16", "1.13", False),
    ("for game 2.07.03, Steam build 26949954", "2.07.03", False),
    # a range isn't one build
    ("for game 2.07.03+", "2.07.03", False),
    ("for game 2.07.03 or later", "2.07.03", False),
    ("for game 2.07.x", "2.07", False),
    # the one version it names, turned round
    ("Not compatible with game 2.07.03", "2.07.03", False),
    ("Doesn't work on patch 2.07.03", "2.07.03", False),
    ("Incompatible with Crimson Desert 2.07.03", "2.07.03", False),
    ("Works until patch 2.07.03", "2.07.03", False),
    ("Will be updated for patch 2.07.03 soon", "2.07.03", False),
    ("Patch 2.07.03 is out. Mod not updated yet.", "2.07.03", False),
    ("Patch 2.07.03 broke this mod.", "2.07.03", False),
    ("Nicht kompatibel mit Crimson Desert 2.07.03", "2.07.03", False),
])
def test_a_stated_version_must_name_the_game_build(text, label, said):
    assert T._stated(text, label) is said


def test_two_names_of_the_same_bytes_are_one_version():
    """Every version whose table bytes are the build's names it."""
    text = "for game 2.07.02 and patch 2.07.03"
    assert T._stated(text, ["2.07.03", "2.07.02"])
    assert not T._stated(text, "2.07.03")


@pytest.mark.parametrize("text", [
    "Made for game 1.00. Not compatible with game 2.07 yet.",
    "Made for game 1.00. Will be updated for patch 2.07 soon.",
    "patch 2.07: new offsets\npatch 1.00: first version",
])
def test_a_text_naming_two_versions_proves_neither(live, text):
    """A small old patch whose original bytes sit at the same offset of
    the installed table by chance: a second version in the mod's text
    never makes it one for the installed game (or for the old build)."""
    src, at = _old(_records(live), lz=live)
    ch, _key = _coincidence(live, src, at)
    res = _run(live, [ch], stated=text)
    assert res.counts() == {"R-EVIDENCE": 1}, res.messages("g")
    assert not res.emitted
    (k, _path, off), = _pick(live)
    o = at[k] + off
    ch = _change(src.body, o, _bump(src.body[o:o + 4]))
    res = _run(live, [ch], src, stated=text)
    assert res.counts() == {"R-EVIDENCE": 1}, res.messages("g")


def test_a_patch_whose_signature_no_build_has_is_refused(live):
    body = live.table.body
    chs = own_signature({"signature": "0900000043686172", "changes": [
        _change(body, 40, b"\x05"), _change(body, 41, b"\x06")]})
    res = T.translate_group(7, "Sig Mod", GF, chs, live, game="game 2.07",
                            stated=LIVE)
    assert res.counts() == {"R-NOSOURCE": 2}
    assert not res.emitted


def test_two_changes_to_the_same_bytes_are_refused(live):
    """Last-wins and the byte patcher's first-that-still-matches differ:
    a mod writing one place twice, differently, is refused (with the rest
    of its record). The same change twice is harmless."""
    (key, _path, off), = _pick(live)
    rec = live.table.record(key)
    at = rec.span[0] + live.table.frame.key_size + 4 + off
    body = live.table.body
    a = _change(body, at, _bump(body[at:at + 4]))
    b = _change(body, at, b"\x01\x02\x03\x04")
    res = _run(live, [a, b], stated=LIVE)
    assert res.counts() == {"R-OVERLAP": 2}, res.messages("g")
    assert not res.emitted
    # overlapping, not at the same offset
    c = _change(body, at + 2, b"\x09\x09")
    res = _run(live, [a, c], stated=LIVE)
    assert res.counts() == {"R-OVERLAP": 2}, res.messages("g")
    res = _run(live, [a, dict(a)], stated=LIVE)
    assert res.translated == 2 and not res.refusals
    assert [em.expected for em in res.emitted] == [_bump(body[at:at + 4])]


def test_two_changes_inside_one_value_both_land(live):
    """A byte-diff tool splits a change around an unchanged byte."""
    (key, path, off), = _pick(live)
    rec = live.table.record(key)
    at = rec.span[0] + live.table.frame.key_size + 4 + off
    body = live.table.body
    res = _run(live, [_change(body, at, b"\xff"),
                      _change(body, at + 2, b"\xee")], stated=LIVE)
    assert res.translated == 2, res.messages("g")
    want = b"\xff" + body[at + 1:at + 2] + b"\xee" + body[at + 3:at + 4]
    assert C.get(_built(live, res).tree(key), path).raw == want


def _twice(src):
    """``(record a, its payload offset of a 4-byte run, record b, b's
    payload offset of the same bytes)``, two records of ``src``."""
    recs = sorted(src.records().values(), key=lambda r: r.start)
    for ra in recs:
        for i in range(ra.payload, ra.end - 4):
            w = src.body[i:i + 4]
            if not any(w) or w.count(w[:1]) == 4:
                continue
            for rb in recs:
                if rb is ra or not rb.name:
                    continue
                j = src.body.find(w, rb.payload, rb.end)
                if j >= 0:
                    return ra, i, rb, j
    pytest.skip("no value held by two records")


def test_anchors_pointing_at_two_places_are_refused(live):
    src, _at = _old(_records(live), lz=live)
    ra, i, rb, j = _twice(src)
    ch = {"record_key": ra.key, "record_rel_offset": i - ra.start,
          "entry": rb.name, "rel_offset": j - rb.payload,
          "original": src.body[i:i + 4].hex(), "patched": "01020304"}
    res = _run(live, [ch], src, stated="for game 1.00")
    assert res.counts() == {"R-WHERE": 1}, res.messages("g")


def test_an_anchored_change_never_falls_back_to_its_offset(live):
    """``offset`` beside an ``entry`` that resolves is often the relative
    offset again: it isn't read as absolute, even where it matches."""
    src, at = _old(_records(live), lz=live)
    k, off = next((k, off) for k, _n, _p in _records(live)
                  for _path, off in _leaves(live, k)
                  if src.body[at[k] + off + 1:at[k] + off + 5]
                  != src.body[at[k] + off:at[k] + off + 4])
    name = src.by_key(k).name
    o = at[k] + off
    ch = {"entry": name, "rel_offset": off + 1, "offset": o,
          "original": src.body[o:o + 4].hex(), "patched": "01020304"}
    res = _run(live, [ch], src, stated="for game 1.00")
    assert "R-NOSOURCE" in res.counts() or "R-PARTIALMATCH" in res.counts()
    ch["rel_offset"] = off
    res = _run(live, [ch], src, stated="for game 1.00")
    assert res.translated == 1, res.messages("g")


# ── the value it was made against ────────────────────────────────────

def _translated(live):
    (key, path, off), = _pick(live)
    rec = live.table.record(key)
    at = rec.span[0] + live.table.frame.key_size + 4 + off
    body = live.table.body
    res = _run(live, [_change(body, at, _bump(body[at:at + 4]))],
               stated=LIVE)
    (em,) = res.emitted
    return key, path, em


def test_a_translated_edit_goes_over_a_value_an_earlier_mod_changed(live):
    key, path, em = _translated(live)
    first = Format3Intent("", key, path, "set", {"$raw": "0a0b0c0d"})
    out = E.build_table_207("regioninfo.pabgb", live.table.body,
                            live.table.header,
                            [E.BatchIntent(1, "Earlier", 0, first),
                             E.BatchIntent(7, "Old Mod", 1, em.intent)],
                            game="game 2.07")
    assert not out.refused, out.refused
    assert any("'Old Mod' overrides 'Earlier'" in n for n in out.notes)
    got = C.frame_table(out.new_body, out.new_header, live.table.fields,
                        live.table.frame.key_size, table="chk")
    assert C.get(got.tree(key), path).raw == em.expected


def test_a_dlc_copy_holding_another_value_refuses_the_replay(live):
    """The DLC mirror replays the op log on each copy: a copy whose value
    isn't the one the patch was made against refuses it."""
    key, path, em = _translated(live)
    ops = {key: [{"intent": E.intent_to_json(em.intent), "mod_id": 7,
                  "mod_name": "Old Mod", "seq": 0, "ids": []}]}
    same, _w = open_lazy("regioninfo", _z("regioninfo.pabgb"),
                         _z("regioninfo.pabgh"))
    _b, _h, touched, _n, refusals = E.replay_on(same, ops, "g")
    assert not refusals and touched == {key}
    # a copy whose value differs (a DLC copy holds its own values)
    copy, _w = open_lazy("regioninfo", _z("regioninfo.pabgb"),
                         _z("regioninfo.pabgh"))
    C.set_node(C.get(copy.tree(key), path), 0x0D0C0B0A)
    _b, _h, _t, _n, refusals = E.replay_on(copy, ops, "g")
    assert refusals and "expected the bytes" in refusals[0]


def test_a_mods_own_json_cannot_use_the_raw_form(live):
    (key, path, _off), = _pick(live)
    it = Format3Intent("", key, path, "set", {"$raw": "78563412"})
    val, _res = E.dry_run("regioninfo.pabgb", live.table.body,
                          live.table.header, [it], game="g")
    assert not val.supported
    assert "internal form" in val.skipped[0][1]


def test_a_refused_field_edit_takes_its_records_other_edits_along(live):
    """In the joint batch: the byte-patch mod's edit of a value the game
    holds another of is refused, and its other edit to the same record is
    left out too (the record isn't half-changed). The Format 3 mod's value
    stays."""
    from cdumm.engine import format3_apply as fa
    (key, p1, o1), = _pick(live)
    ls = _leaves(live, key)
    _p2, o2 = ls[1]
    body = live.table.body
    base = live.table.record(key).span[0] + live.table.frame.key_size + 4
    res = _run(live, [_change(body, base + o1, _bump(body[base + o1:
                                                          base + o1 + 4])),
                      _change(body, base + o2, b"\x07\x07\x07\x07")],
               stated=LIVE)
    assert len(res.emitted) == 2, res.messages("g")
    res.emitted[0].intent = dataclasses.replace(
        res.emitted[0].intent, old={"$raw": "0d0c0b0a"})
    a = Format3Intent("", key, p1, "set", {"$raw": "0a0b0c0d"})
    items = [E.BatchIntent(1, "Format Mod", 0, a)]
    items += [E.BatchIntent(7, "Old Mod", i + 1, em.intent)
              for i, em in enumerate(res.emitted)]
    b = {"vanilla": (body, live.table.header), "items": items,
         "mods": {1: ["Format Mod", 1], 7: ["Old Mod", 2]},
         "bytepatch": {id(em.intent) for em in res.emitted}}
    agg: dict = {}
    warns: list = []
    refused: list = []
    written = fa._expand_206_batch("regioninfo.pabgb", b, agg, warns, None,
                                   refused, lambda: None)
    assert written.get(1) and not written.get(7)
    (mine,) = [r for r in refused if r["mod_id"] == 7]
    assert mine["refused"] == 2
    assert any("left out with another refused change" in x
               for x in mine["reasons"])
    assert any(w.startswith("Byte-patch mod 'Old Mod'") for w in warns)
    new = bytearray(body)
    for c in agg.get("regioninfo.pabgb", []):
        o = int(c["offset"])
        pb = bytes.fromhex(c["patched"])
        new[o:o + len(pb)] = pb
    assert new[base + o2:base + o2 + 4] == body[base + o2:base + o2 + 4]


def test_an_unheld_neighbouring_build_needs_the_version_named(
        live, monkeypatch):
    """A 2.06+ table that differs on a game version CDUMM holds no copy
    of: a mod for that version would match the installed bytes almost
    wholly, so evidence alone doesn't settle it; naming the version
    does."""
    body = live.table.body
    changes = []
    for key, _n, _p in _records(live):
        base = live.table.record(key).span[0] + live.table.frame.key_size + 4
        for _path, off in _leaves(live, key):
            at = base + off
            if body.count(body[at:at + 4]) <= 4 and len(changes) < 12:
                changes.append(_change(body, at, _bump(body[at:at + 4])))
    monkeypatch.setattr(T, "_unheld_neighbours", lambda *_a: ["2.06"])
    res = _run(live, changes)
    assert res.counts() == {"R-UNHELD": 12}, res.messages("g")
    assert "game 2.06" in res.messages("g")[0]
    res = _run(live, changes, stated="for game 2.06. Not on game 2.07 yet")
    assert res.counts() == {"R-UNHELD": 12}, res.messages("g")
    res = _run(live, changes, stated=LIVE)
    assert res.translated == 12, res.messages("g")


def test_unheld_neighbours_come_from_the_write_policies(live):
    """The fixture is the bytes every shipped policy pins for regioninfo:
    none differ. Other bytes under a 2.06+ header differ from them all."""
    t = T.SourceTable("2.07", "regioninfo", live.table.body,
                      live.table.header, live=True)
    assert T._unheld_neighbours(t, [t]) == []
    other = T.SourceTable("x", "regioninfo", live.table.body + b"\0",
                          live.table.header)
    assert T._unheld_neighbours(other, [other])
    assert "2.07.02" in T._labels_of(t)
