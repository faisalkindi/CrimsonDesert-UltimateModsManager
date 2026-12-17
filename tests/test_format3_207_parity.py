"""The 2.06+ engine gives the same bytes the old same-size writer did.

``format3_207.build_table_207`` replaced ``format3_206.
intents_to_changes_206`` for every intent on a listed table. For the
intents the old writer took (a top-level ``set`` to a value of the
field's width), the engine must return a ``same_size`` result whose
changes are exactly the old ones: same offsets, bytes, record keys,
record offsets and labels. Checked on every table of the committed game
2.06 and 2.06.1 fixtures both writers can open, for every fixed-width
whole-number field and every CString of the first records: the value
set is the field's own value plus one (wrapping), or a same-length
string.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207 as E
from cdumm.engine.format3_handler import Format3Intent

_FX = Path(__file__).resolve().parent / "fixtures"
_FOLDERS = ("vanilla_b26949954", "vanilla_b27031466")
_INTS = {"u8": "<B", "u16": "<H", "u32": "<I", "u64": "<Q",
         "i8": "<b", "i16": "<h", "i32": "<i", "i64": "<q"}
_KEYS = ("offset", "original", "patched", "record_key", "record_rel_offset",
         "label")


def _tables() -> list[tuple[str, str]]:
    out = []
    for folder in _FOLDERS:
        d = _FX / folder
        for p in sorted(d.glob("*.pabgh.zlib")):
            stem = p.name[:-len(".pabgh.zlib")]
            if (d / f"{stem}.pabgb.zlib").exists():
                out.append((folder, stem))
    return out


def _load(folder: str, stem: str) -> tuple[bytes, bytes]:
    d = _FX / folder
    return (zlib.decompress((d / f"{stem}.pabgb.zlib").read_bytes()),
            zlib.decompress((d / f"{stem}.pabgh.zlib").read_bytes()))


def _intents(t, body: bytes, per_table: int = 6) -> list[Format3Intent]:
    out = []
    for e in t.frame.entries[:per_table]:
        name = e.name.decode("utf-8", "replace")
        for idx, f in enumerate(t.schema.fields):
            loc = F._locate(t, body, e, idx)
            if loc is None:
                break
            off, n = loc
            desc = f.type_descriptor
            raw = body[off:off + n]
            if desc in _INTS and struct.calcsize(_INTS[desc]) == n:
                v = struct.unpack(_INTS[desc], raw)[0]
                bits = 8 * n
                new = (v + 1) % (1 << bits) if desc.startswith("u") else (
                    v + 1 if v + 1 < 1 << (bits - 1) else -(1 << (bits - 1)))
            elif desc == "CString" and n > 4:
                s = raw[4:].decode("utf-8", "replace")
                if not s.isascii() or not s:
                    continue
                new = s[::-1]
            else:
                continue
            out.append(Format3Intent(entry=name, key=e.key, field=f.name,
                                     op="set", new=new))
    return out


@pytest.mark.parametrize(("folder", "stem"), _tables())
def test_same_bytes_as_the_old_writer(folder, stem):
    body, header = _load(folder, stem)
    t, why = F.open_table(stem, body, header)
    if t is None:
        pytest.skip(f"no write policy opens {stem} in {folder}: {why}")
    intents = _intents(t, body)
    if not intents:
        pytest.skip("no fixed-width field in the first records")
    old, old_refused = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header, intents)
    took = {id(i) for i in intents} - {id(i) for i, _w in old_refused}
    taken = [i for i in intents if id(i) in took]
    if not taken:
        pytest.skip("the old writer refused every intent")
    batch = [E.BatchIntent(1, "m", n, it) for n, it in enumerate(taken)]
    res = E.build_table_207(f"{stem}.pabgb", body, header, batch,
                            game="game 2.06")
    assert not res.refused, res.refused[:3]
    assert res.shape == "same_size"
    got = [{k: c[k] for k in _KEYS} for c in res.changes]
    want = [{k: c[k] for k in _KEYS} for c in old]
    assert got == want
    # Every change is tagged for the in-place and runtime routes.
    from cdumm.engine.inplace_install import F3_206_TAG
    assert all(c.get(F3_206_TAG) for c in res.changes)
    # Only the records the intents named were decoded.
    assert len(res.touched) <= 6


def test_old_writer_refusals_are_still_refused_by_the_engine():
    """A value that doesn't fit stays refused (with the field's width)."""
    folder, stem = _FOLDERS[0], "statusgroupinfo"
    body, header = _load(folder, stem)
    t, _ = F.open_table(stem, body, header)
    assert t is not None
    e = t.frame.entries[0]
    for idx, f in enumerate(t.schema.fields):
        if f.type_descriptor == "u8":
            break
    else:
        pytest.skip("no u8 field")
    it = Format3Intent(entry="", key=e.key, field=f.name, op="set", new=256)
    res = E.build_table_207(f"{stem}.pabgb", body, header,
                            [E.BatchIntent(1, "m", 0, it)], game="game 2.06")
    assert res.shape == "none"
    assert len(res.refused) == 1
    assert "doesn't fit" in res.refused[0][1]
    del idx
