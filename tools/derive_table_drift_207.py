"""Generate ``schemas/drift/<policy>.json.gz`` (read by
``cdumm.engine.table_drift_207``): which records of each data table the
game changed between the older builds CDUMM pins and the current one.

A dev tool, not shipped behaviour. Reads only the game folders given
(never an install under ``steamapps/common/Crimson Desert``), checks each
table against the write policy that pins it, and writes only ``--out``.

    python -B -I tools/derive_table_drift_207.py --out <file.json.gz>
        <current game dir> <older game dir>...
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import format3_206 as F
from cdumm.engine import table_codec_206 as C
from cdumm.engine.json_patch_handler import _extract_from_paz
from cdumm.engine.shipped_table_207 import _payload
from cdumm.engine.table_drift_207 import digest
from cdumm.engine.table_lazy_206 import open_lazy

BODY, HEADER = ".staticinfobody", ".staticinfoheader"


def _tables(game: Path) -> dict:
    if "steamapps" in str(game).lower():
        sys.exit("give a copy of the game, not the install")
    d = game / "0008"
    return {e.path.rsplit("/", 1)[-1].lower(): e
            for e in parse_pamt(str(d / "0.pamt"), paz_dir=str(d))}


def _records(t: C.Table) -> dict[int, str]:
    return {r.key: digest(r.name, _payload(t, r)) for r in t.records}


def _sha(policy: F.WritePolicy, stem: str) -> tuple[str, str]:
    pin = policy.tables[stem]
    return pin.pabgb_sha256, pin.pabgh_sha256


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("games", nargs="+", type=Path)
    a = ap.parse_args()
    now, *olds = [_tables(g) for g in a.games]
    out: dict[str, list[dict]] = {}
    policies: set[str] = set()
    for name in sorted(now):
        stem = name.removesuffix(BODY)
        if stem == name or not F.listed(stem):
            continue
        vb = _extract_from_paz(now[name])
        vh = _extract_from_paz(now[stem + HEADER])
        lz, why = open_lazy(stem, vb, vh)
        if lz is None:
            sys.exit(f"{stem}: {why}")
        policies.add(lz.policy.game)
        vt = lz.table
        cur = _records(vt)
        seen: list[tuple[bytes, bytes]] = []
        for ix in olds:
            if name not in ix:
                continue
            ob = _extract_from_paz(ix[name])
            oh = _extract_from_paz(ix[stem + HEADER])
            if (ob, oh) == (vb, vh) or (ob, oh) in seen:
                continue
            seen.append((ob, oh))
            pin = F.policy_for(stem, ob, oh)
            if pin is None:
                sys.exit(f"{stem}: an older copy no write policy pins")
            # every build with these bytes, not the newest one alone
            sha = _sha(pin, stem)
            builds = [p.game for p in F.load_policies()
                      if stem in p.tables and _sha(p, stem) == sha]
            try:
                ot = C.frame_table(ob, oh, vt.fields, vt.frame.key_size,
                                   table=stem)
                for r in ot.records:
                    ot.tree(r.key)
            except C.TableRefused:
                out.setdefault(stem, []).append({"builds": builds})
                continue
            was = _records(ot)
            got = {
                "builds": builds,
                "changed": {str(k): was[k] for k in sorted(was)
                            if k in cur and cur[k] != was[k]},
                "new": sorted(cur.keys() - was.keys()),
                "gone": {str(k): was[k]
                         for k in sorted(was.keys() - cur.keys())}}
            out.setdefault(stem, []).append(got)
            print(stem, *builds, *(f"{k} {len(got[k])}"
                                   for k in ("changed", "new", "gone")))
    policy = max(policies, key=F._policy_sort_key)
    doc = json.dumps({"policy": policy, "tables": out}, sort_keys=True,
                     separators=(",", ":")).encode()
    with open(a.out, "wb") as f, gzip.GzipFile(
            filename="", mode="wb", fileobj=f, mtime=0) as z:
        z.write(doc)
    print(f"{policy}: {len(out)} table(s), {a.out.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
