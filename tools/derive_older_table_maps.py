"""Generate the maps of the older versions of each table
(``schemas/older/<policy>.zip``, read by ``cdumm.engine.older_tables``,
which describes the format).

A dev tool, not shipped behaviour. Run it after adding a write policy for
a new game version (``schemas/layouts/writable/``). Give it an unmodified
copy of every game version the write policies pin, the new one included::

    python tools/derive_older_table_maps.py GAMES/2.06 GAMES/2.06.1 \\
        GAMES/2.07 GAMES/2.07.01 GAMES/2.07.02 --out schemas/older/2.07.02.zip

then delete the file of the version before: only maps against the
installed table count. ``--check FILE`` instead checks a file against the
copies.

* The current version is the newest write policy. Every other version of a
  table that a policy pins gets a map, so nothing is left out.
* A table is used only when its body and header have exactly the SHA-256
  a write policy pins. Anything else in a copy stops the run. A copy in a
  Steam install is never read.
* bsdiff finds where the older table's bytes moved to. Whatever it finds,
  each map is then compared with the two real tables: the bytes it calls
  different must be exactly the bytes that are.
* The file holds offsets, lengths and SHA-256s. The same copies and the
  same bsdiff4 release give the same file.
"""
from __future__ import annotations

import argparse
import bz2
import hashlib
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

import bsdiff4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from cdumm.engine import format3_206 as F
from cdumm.engine.older_tables import OlderMap, parse_map
from cdumm.engine.source_bank import _from_game_copy

#: Shortest moved run listed. A shorter one costs more than the differing
#: runs it stands for; its bytes are listed under ``differs`` instead.
MIN_MOVED = 8
_NONZERO = bytes([0]) + bytes([1]) * 255


def _xor(a: bytes, b: bytes) -> bytes:
    """1 where ``a`` and ``b`` (of one length) differ, else 0."""
    x = int.from_bytes(a, "little") ^ int.from_bytes(b, "little")
    return x.to_bytes(len(a), "little").translate(_NONZERO)


def _runs_of(marks: bytes, value: int) -> list[tuple[int, int]]:
    """``(start, end)`` of each run of ``value`` in ``marks`` (0s, 1s)."""
    out, at = [], 0
    while (i := marks.find(value, at)) >= 0:
        at = marks.find(1 - value, i)
        if at < 0:
            at = len(marks)
        out.append((i, at))
    return out


def differing(cur: bytes, old: bytes) -> bytes:
    """1 at each offset both tables have where their bytes differ."""
    n = min(len(cur), len(old))
    return _xor(cur[:n], old[:n])


def mask(m: OlderMap, cur: bytes) -> bytes:
    """What ``m`` says ``differing`` is."""
    n = min(len(cur), m.size)
    out = bytearray(n)
    for a, s, e in zip(m.moved_at, m.moved_shift, m.moved_end):
        e = min(e, n)
        if a < e:
            out[a:e] = _xor(cur[a:e], cur[a + s:e + s])
    for a, e in zip(m.differs_at, m.differs_end):
        out[a:e] = b"\1" * (e - a)
    return bytes(out)


def _gaps(runs: list[tuple[int, int]]) -> list[int]:
    ends = [0] + [e for _a, e in runs]
    return [a - p for (a, _e), p in zip(runs, ends)]


def _bsdiff(cur: bytes, old: bytes) -> tuple[list[tuple[int, ...]], bytes]:
    """The control triples and the diff bytes of a bsdiff patch from
    ``cur`` to ``old``. Read from the patch, whose format is fixed: what
    ``bsdiff4.core.diff`` returns differs between releases."""
    p = bsdiff4.diff(cur, old)
    size, diff = struct.unpack_from("<2q", p, 8)
    raw = bz2.decompress(p[32:32 + size])
    # numbers are a sign bit and a magnitude, not two's complement
    flat = [v if v < 1 << 63 else (1 << 63) - v
            for v in struct.unpack(f"<{len(raw) // 8}Q", raw)]
    return (list(zip(*[iter(flat)] * 3, strict=True)),
            bz2.decompress(p[32 + size:32 + size + diff]))


def make_map(cur: bytes, old: bytes) -> dict:
    """The map of ``old`` against ``cur``, in its JSON form. Raises when
    it doesn't say exactly which bytes differ."""
    want = differing(cur, old)
    n = len(want)
    control, diff = _bsdiff(cur, old)
    left = bytearray(want)
    moved: list[tuple[int, int]] = []
    shifts: list[int] = []
    o = c = d = 0
    for copied, added, seek in control:
        if o != c:
            for i, j in _runs_of(diff[d:d + copied].translate(_NONZERO), 0):
                a, e = o + i, min(o + j, n)
                if e - a >= MIN_MOVED and any(want[a:e]):
                    moved.append((a, e))
                    shifts.append(c - o)
                    left[a:e] = bytes(e - a)
        d += copied
        o += copied + added
        c += copied + seek
    rest = _runs_of(bytes(left), 1)
    raw = {"size": len(old),
           "moved": [_gaps(moved),
                     [s - p for s, p in zip(shifts, [0, *shifts])],
                     [e - a for a, e in moved]],
           "differs": [_gaps(rest), [e - a for a, e in rest]]}
    if mask(parse_map(raw, len(cur)), cur) != want:
        raise SystemExit("a map doesn't match the tables it was made from")
    return raw


def wanted(policies: list[F.WritePolicy]) -> dict[str, tuple[str, set[str]]]:
    """``{table: (its current sha256, the older versions')}`` for each
    table with an older version."""
    out = {}
    for stem, pin in policies[0].tables.items():
        older = {p.tables[stem].pabgb_sha256 for p in policies[1:]
                 if stem in p.tables} - {pin.pabgb_sha256}
        if older:
            out[stem] = (pin.pabgb_sha256, older)
    return dict(sorted(out.items()))


def tables_of(stem: str, games: list[Path]) -> dict[str, bytes]:
    """``{sha256: body}`` of ``stem`` in the game copies, each one exactly
    a pinned table."""
    out = {}
    for g in games:
        pair = _from_game_copy(g, stem)
        if pair is None:
            raise SystemExit(f"{g} has no {stem}")
        if F.policy_for(stem, *pair) is None:
            raise SystemExit(f"{g}: {stem} isn't the unmodified table of any "
                             f"game version the write policies pin")
        out[hashlib.sha256(pair[0]).hexdigest()] = pair[0]
    return out


def dump(doc: dict[str, dict]) -> bytes:
    """The file's bytes: one JSON per table, no dates."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_LZMA) as z:
        for stem in sorted(doc):
            info = zipfile.ZipInfo(f"{stem}.json")
            info.compress_type = zipfile.ZIP_LZMA
            info.create_system = 0
            z.writestr(info, json.dumps(doc[stem], sort_keys=True,
                                        separators=(",", ":")))
    return buf.getvalue()


def _install(p: Path) -> bool:
    """``p`` is in a Steam install of the game (never read or written
    here)."""
    parts = [x.lower() for x in p.resolve().parts]
    return any(parts[i:i + 3] == ["steamapps", "common", "crimson desert"]
               for i in range(len(parts)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("games", nargs="+", type=Path,
                    help="unmodified game copies (read only)")
    ap.add_argument("--out", type=Path, help="the file to write")
    ap.add_argument("--check", type=Path,
                    help="check this file against the copies; exit 1 when "
                         "it is wrong or a map is missing")
    args = ap.parse_args(argv)
    for p in (*args.games, args.out, args.check):
        if p is not None and _install(p):
            raise SystemExit(f"{p} is in a game install")
    if bool(args.out) == bool(args.check):
        raise SystemExit("give --out or --check")
    policies = F.load_policies()
    want = wanted(policies)
    print(f"current: game {policies[0].game}; {len(want)} of "
          f"{len(policies[0].tables)} tables have older versions")
    doc: dict[str, dict] = {}
    have: dict[str, dict] = {}
    if args.check:
        with zipfile.ZipFile(args.check) as z:
            have = {n.removesuffix(".json"): json.loads(z.read(n))
                    for n in z.namelist()}
    bad = sorted(set(have) - set(want))
    for stem, (cur_sha, older) in want.items():
        got = tables_of(stem, args.games)
        missing = ({cur_sha} | older) - set(got)
        if missing:
            raise SystemExit(f"{stem}: no copy given holds {sorted(missing)}")
        cur = got[cur_sha]
        if args.out:
            doc[stem] = {"current": cur_sha, "size": len(cur),
                         "older": {s: make_map(cur, got[s])
                                   for s in sorted(older)}}
            print(f"  {stem}: {len(older)}", flush=True)
            continue
        h = have.get(stem) or {}
        if (h.get("current"), h.get("size"), set(h.get("older", ()))) != (
                cur_sha, len(cur), older):
            bad.append(stem)
            continue
        for s in sorted(older):
            m = parse_map(h["older"][s], len(cur))
            if m.size != len(got[s]) \
                    or mask(m, cur) != differing(cur, got[s]):
                bad.append(f"{stem} {s}")
    if args.out:
        data = dump(doc)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(data)
        print(f"wrote {args.out} ({len(data):,} bytes, "
              f"{sum(len(t['older']) for t in doc.values())} maps)")
        return 0
    for b in bad:
        print("  wrong:", b)
    print(f"check: {len(bad)} wrong")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
