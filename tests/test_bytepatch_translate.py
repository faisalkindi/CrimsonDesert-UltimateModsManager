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

import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.source_bank import SourceTable
from cdumm.engine.table_lazy_206 import open_lazy

FIX = Path(__file__).parent / "fixtures" / "vanilla_b26949954"
GF = "gamedata/regioninfo.pabgb"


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
    res = _run(live, [_change(body, at, new)])
    assert res.translated == 1 and not res.refusals
    assert res.source is None
    (em,) = res.emitted
    assert (em.key, em.path) == (key, path)
    assert em.intent.op == "set" and em.intent.new == {"$raw": new.hex()}
    assert C.get(_built(live, res).tree(key), path).raw == new


def test_an_old_builds_offsets_map_onto_the_installed_fields(live):
    """Four records, one 4-byte field each, made for "game 1.00": the
    offsets are the old framing's, the values land on 2.07's fields."""
    src, at = _old(_records(live), lz=live)
    picks = _pick(live, 4)
    changes = [_change(src.body, at[k] + off, _bump(
        src.body[at[k] + off:at[k] + off + 4])) for k, _p, off in picks]
    res = _run(live, changes, src)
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
    res = _run(live, [_change(body, at + 1, bytes([(body[at + 1] + 1) % 256]))])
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
    res = _run(live, [_change(live.table.body, e.offset + 1, b"\x7f")])
    assert res.counts() == {"R-HEADER": 1}


def test_a_patch_across_two_records_is_refused(live):
    e = sorted(live.table.frame.entries, key=lambda e: e.offset)[3]
    end = e.offset + e.size
    body = live.table.body
    res = _run(live, [_change(body, end - 2, b"\x01\x02\x03\x04")])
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
    res = _run(live, [_change(body, count_at, _bump(body[count_at:count_at + 1]))])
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
    res = _run(live, chs, src, stated="1.00")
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
