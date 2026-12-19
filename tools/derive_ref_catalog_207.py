"""Generate the reference catalog of game 2.07 tables
(``schemas/refs/<policy>.json.gz``, read by
``cdumm.engine.format3_207_catalog``).

A dev tool, not shipped behaviour. For every member leaf of every table
the write policy pins (the base table and every DLC copy of it), at
every depth, keyed by its context path (``format3_207_catalog.walk``),
with V the values the game holds there (0 and all ones left out):

1. ``cover(S)``: the tables whose keys (base table and every DLC copy;
   tables only a DLC has count) hold every value of S.
2. When ``cover(V)`` isn't empty, the entry is ``cover(V)``.
3. Else the values that are the key of the record they sit in (O) are
   split from the rest (N): with O and a non-empty ``cover(N)`` the
   entry is ``cover(N)`` and the table itself; with N empty, the table
   itself (a self pointer). A string id (``LocalizableString.index``)
   holding its own record's key names nothing: with N empty the entry
   is empty, and the split gives ``cover(N)`` alone.
4. Still empty: the entry is loose (``~T``, one or more tables) for
   every table T that either

   a. holds every value of one copy (the base table or one DLC copy, its
      own-key values left out), at least 3 of them, where chance can't
      explain that: d ** n < 0.001, n the copy's values and d the share
      of the range they span that T's keys fill. Another copy's values
      that are no key of T don't disprove it (a DLC copy may lay the
      member out otherwise); or
   b. holds at least 3 of the distinct values of N (with O, own keys
      being keys of the table itself, except at a string id), and either
      90% of them, or half of them when chance can't explain the
      matches: the values inside the range the matching values span,
      times the share of that range T's keys fill, is below 0.001 (keys
      that are hashes spread over 32 bits; never small numbers in a
      dense band).

   Else it stays empty (not a reference).
5. No value: not listed (the engine checks it as a member that may name
   any table), unless the member's own name names a table T: ``[T]``.
6. An entry of two tables or more is narrowed to one: to the target of
   the ``format3_207_refs.REFS`` member that holds here (an error when
   the entry doesn't list it), else to the table the member's own name
   names, when the entry lists it.

With several game folders the values are those of every folder and a
table counts as a target only when it holds them in every folder.

Reads only the game folders given (never an install under
``steamapps/common/Crimson Desert``); writes only ``--out`` and
``--stats``.

    python -B -I tools/derive_ref_catalog_207.py <game dir> [<game dir>...]
        --out <file.json.gz> [--stats <file.tsv>] [--check <file.json.gz>]

``--check`` derives the catalog in memory and compares its tables with
the file's; exit 1 on any difference.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import io
import json
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import table_codec_206 as C

GENERATOR = "tools/derive_ref_catalog_207.py"
#: a loose entry: this share of a member's distinct values are keys of
#: one table, and at least LOOSE_MIN of its keys occur
LOOSE_SHARE = 0.9
LOOSE_MIN = 3
#: or this share, when the matches chance would give stay below
#: LOOSE_CHANCE (keys spread thin over the values' range)
LOOSE_SHARE_RARE = 0.5
LOOSE_CHANCE = 0.001
#: a member name ending so (or starting with "is", or ending in hash,
#: color or flag) is a number of something, never a record
NOT_NAME = re.compile(r"(type|count|rate|ratio|level|order|grade|index|"
                      r"percent|time|value|size|slot|step|amount|max|min)$")
_MARKS = re.compile(r"\{[^{}]*\}|<\d+>")
BODY, HEAD = ".staticinfobody", ".staticinfoheader"


class Walk:
    """What the game's tables hold, per (stem, context path + view)."""

    def __init__(self, refs: dict | None = None) -> None:
        if refs is None:
            from cdumm.engine.format3_207_refs import REFS
            refs = REFS
        self.refs = refs
        #: folder index -> stem -> keys (base table and DLC copies)
        self._keys: dict[int, dict[str, set[int]]] = defaultdict(dict)
        #: (stem, context) -> copy ("base" or the DLC's name) -> values
        #: (own-key values left out)
        self.cvals: dict[tuple[str, str], dict[str, set[int]]] = \
            defaultdict(dict)
        self._vals: dict[tuple[str, str], set[int]] | None = None
        self.own: dict[tuple[str, str], set[int]] = defaultdict(set)
        self.leaves: Counter = Counter()
        self.copies: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.loc: set[tuple[str, str]] = set()
        #: (stem, context) -> the Refs whose condition holds there
        self.ref_at: dict[tuple[str, str], set] = defaultdict(set)
        #: (stem, path, Ref) -> how many leaves its condition held on
        self.ref_seen: Counter = Counter()
        self.errors: list[str] = []
        self.policies: Counter = Counter()
        self.games: list[str] = []

    # -- input ----------------------------------------------------------

    def add_keys(self, stem: str, keys: Iterable[int], folder: int = 0
                 ) -> None:
        self._keys[folder].setdefault(stem, set()).update(keys)

    @property
    def vals(self) -> dict[tuple[str, str], set[int]]:
        """(stem, context) -> the values of every copy (own-key values
        left out)."""
        if self._vals is None:
            self._vals = {m: (next(iter(by.values())) if len(by) == 1
                              else set().union(*by.values()))
                          for m, by in self.cvals.items()}
        return self._vals

    def keys(self) -> dict[str, set[int]]:
        """stem -> the keys it has in every folder."""
        if not self._keys:
            return {}
        folders = list(self._keys.values())
        stems = set().union(*folders)
        out = {}
        for s in stems:
            ks = [f.get(s, set()) for f in folders]
            out[s] = set.intersection(*ks) if ks else set()
        return out

    def add_record(self, stem: str, key: int, tree: C.Node,
                   copy: str = "") -> None:
        from cdumm.engine.format3_207 import _ref_value
        out: list = []
        CAT.walk(tree, "", out)
        refs = self.refs.get(stem)
        for ctx, leaf in out:
            if refs:
                path = _MARKS.sub("", ctx).lstrip(".")
                rs = refs.get(path)
                for ref in (rs if isinstance(rs, tuple) else (rs,)) \
                        if rs is not None else ():
                    if _ref_value(leaf, ref) is not None:
                        suf = f"@{ref.view}" if ref.view is not None else ""
                        self.ref_at[(stem, ctx + suf)].add(ref)
                        self.ref_seen[(stem, path, ref)] += 1
            blob = leaf.plan[0] in (C.BYTES, C.OPAQUE)
            loc = leaf.parent is not None \
                and leaf.parent.desc == "LocalizableString"
            for suf, v, ones in CAT.views(leaf):
                if blob and int(suf[1:]) >= CAT.MAX_BLOB:
                    break
                m = (stem, ctx + suf)
                self.leaves[m] += 1
                self.copies[m].add(copy or "base")
                if loc:
                    self.loc.add(m)
                if v == 0 or v == ones:
                    continue
                if v == key:
                    self.own[m].add(v)
                else:
                    self.cvals[m].setdefault(copy or "base", set()).add(v)
                    self._vals = None


# ── the rules ───────────────────────────────────────────────────────────


def named(ctx: str, stems: Iterable[str]) -> str | None:
    """The table the member's own (last) name names, or None: the
    longest table name (less a trailing ``info``, 4 letters or more)
    inside it."""
    last = _MARKS.sub("", ctx).split("@")[0]
    segs = last.replace("[]", "").split(".")
    while len(segs) > 1 and segs[-1] in ("v", "value"):
        segs.pop()            # a wrapper's inner value keeps its name
    last = segs[-1]
    if not last.startswith("_"):
        return None
    n = last.lstrip("_").lower()
    if NOT_NAME.search(n) or n.startswith("is") \
            or n.endswith(("hash", "color", "flag")):
        return None
    best, size = None, 0
    for s in sorted(stems):
        c = s.removesuffix("info")
        if len(c) >= 4 and c in n and len(c) > size:
            best, size = s, len(c)
    return best


class CatalogError(Exception):
    """The rules can't give a catalog (a REFS member it contradicts)."""


def derive(w: Walk) -> tuple[dict[str, dict[str, list[str]]], list[tuple]]:
    """``(tables, stats)``: stem -> context -> entry, and one stats row
    per context: (stem, context, distinct values, own-key values, leaves,
    rule, entry, copies)."""
    keys = {s: k for s, k in w.keys().items() if k}
    stems = sorted(keys)
    rng = {s: (min(keys[s]), max(keys[s])) for s in stems}
    order = {s: sorted(keys[s]) for s in stems}

    def cover(vals: set[int]) -> list[str]:
        if not vals:
            return []
        lo, hi = min(vals), max(vals)
        return [t for t in stems if rng[t][0] <= lo and rng[t][1] >= hi
                and vals <= keys[t]]

    def density(hit: set[int], t: str) -> tuple[float, int, int]:
        """The share of the range the values ``hit`` (keys of ``t``)
        span that ``t``'s keys fill, and that range."""
        lo, hi = min(hit), max(hit)
        ks = order[t]
        kin = bisect.bisect_right(ks, hi) - bisect.bisect_left(ks, lo)
        return kin / (hi - lo + 1), lo, hi

    def chance(vals: set[int], t: str) -> float:
        """How many values of ``vals`` chance would make keys of ``t``:
        the values inside the range the matching ones span, times the
        share of that range ``t``'s keys fill."""
        d, lo, hi = density(vals & keys[t], t)
        return d * sum(1 for v in vals if lo <= v <= hi)

    def loose(m: tuple[str, str], vals: set[int]) -> list[str]:
        got = set()
        # (a) one copy whose every value is a key of T
        for cv in w.cvals.get(m, {}).values():
            if len(cv) >= LOOSE_MIN:
                got.update(t for t in cover(cv)
                           if density(cv, t)[0] ** len(cv) < LOOSE_CHANCE)
        # (b) most values are keys of T, beyond what chance gives
        best = None
        for t in stems:
            n = len(vals & keys[t])
            if n < LOOSE_MIN or n < LOOSE_SHARE_RARE * len(vals):
                continue
            if n < LOOSE_SHARE * len(vals) \
                    and chance(vals, t) >= LOOSE_CHANCE:
                continue
            k = (n / len(vals), n, t)
            if best is None or k[:2] > best[:2]:
                best = k
        if best:
            got.add(best[2])
        return sorted(got)

    tables: dict[str, dict[str, list[str]]] = {}
    stats: list[tuple] = []
    for m in sorted(w.leaves):
        stem, ctx = m
        nv, ov = w.vals.get(m, set()), w.own.get(m, set())
        refs = {r.target for r in w.ref_at.get(m, ())}
        if len(refs) > 1:
            raise CatalogError(f"{stem} {ctx}: REFS names {sorted(refs)}")
        entry: list[str] | None
        if not nv and not ov:
            nm = named(ctx, stems)
            entry, rule = ([nm], "name") if nm else (None, "unknown")
        elif m in w.loc:
            # a string id holding only its own record's key names
            # nothing; else every value first, as anywhere else, and only
            # when no table holds them all are the own-key ids left out
            # (never adding the table itself)
            if not nv:
                entry, rule = [], "string id"
            else:
                entry, rule = cover(nv | ov), "cover"
                if not entry and ov:
                    entry, rule = cover(nv), "string id"
        else:
            entry, rule = cover(nv | ov), "cover"
            if not entry and ov:
                if not nv:
                    entry, rule = [stem], "self"
                else:
                    got = cover(nv)
                    if got:
                        entry, rule = sorted(set(got) | {stem}), "identity"
        if entry is not None and not entry and nv:
            got = loose(m, nv if m in w.loc else nv | ov)
            if got:
                entry, rule = [CAT.LOOSE + t for t in got], "loose"
        if refs:
            (t,) = refs
            if entry is None:
                entry, rule = [t], "ref"
            elif CAT.LOOSE + t in entry:
                entry, rule = [t], rule + "+ref"
            elif t not in entry:
                raise CatalogError(
                    f"{stem} {ctx}: REFS names {t}, the game's values "
                    f"there give {entry}")
            elif len(entry) > 1:
                entry, rule = [t], rule + "+ref"
        elif entry and len(entry) > 1:
            nm = named(ctx, stems)
            if nm in entry:
                entry, rule = [nm], rule + "+name"
        if entry is not None:
            tables.setdefault(stem, {})[ctx] = entry
        stats.append((stem, ctx, len(nv), len(ov), w.leaves[m], rule,
                      "UNKNOWN" if entry is None else ",".join(entry),
                      ",".join(sorted(w.copies[m]))))
    return tables, stats


def document(tables: dict, policy: str, games: list[str]) -> dict:
    return {"policy": policy, "derived_from": sorted(set(games)),
            "generator": GENERATOR, "tables": tables}


def dump(doc: dict) -> bytes:
    """The catalog file's bytes: compact sorted JSON, gzip with no name
    and mtime 0 (the same catalog gives the same bytes)."""
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as f:
        f.write(raw)
    return buf.getvalue()


def read(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


# ── the game ────────────────────────────────────────────────────────────


def _install(p: Path) -> bool:
    """``p`` is in a Steam install of the game (never read or written
    here)."""
    parts = [x.lower() for x in p.resolve().parts]
    return any(parts[i:i + 3] == ["steamapps", "common", "crimson desert"]
               for i in range(len(parts)))


def _base_entries(game: Path) -> dict[str, dict[str, object]]:
    from cdumm.archive.paz_parse import parse_pamt
    out: dict[str, dict[str, object]] = {}
    for d in sorted(game.iterdir()):
        p = d / "0.pamt"
        if not (d.name.isdigit() and p.is_file()):
            continue
        for e in parse_pamt(str(p), paz_dir=str(d), full_paths=True):
            n = e.path.replace("\\", "/").lower()
            if "/binarystaticinfo__/bin/" not in n:
                continue
            fn = n.rsplit("/", 1)[-1]
            for suf, k in ((BODY, "b"), (HEAD, "h")):
                if fn.endswith(suf):
                    stem = fn[:-len(suf)]
                    if "." not in stem:
                        out.setdefault(stem, {})[k] = e
    return out


def _dlc_entries(game: Path) -> dict[str, dict[str, object]]:
    from cdumm.archive.paz_parse import parse_pamt
    out: dict[str, dict[str, object]] = {}
    root = game / "dlc"
    if not root.is_dir():
        return out
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        pamt = d / "0008" / "0.pamt"
        if pamt.is_file():
            ents = parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                              full_paths=True)
            out[d.name.lower()] = {e.path.rsplit("/", 1)[-1].lower(): e
                                   for e in ents}
    return out


def _game_name(game: Path) -> str:
    from cdumm.engine import format3_206 as F
    return F.game_label(game).removeprefix("game ")


def collect(games: list[Path], w: Walk | None = None,
            log: Callable[[str], None] = print,
            only: set[str] | None = None) -> Walk:
    """Walk every table of every folder in ``games`` (read only)."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.engine.runtime_apply import dlc_copy_keys
    from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc
    from cdumm.semantic.record_header import parse_key_ordinal_index
    w = w or Walk()
    t0 = time.time()
    for gi, game in enumerate(games):
        if _install(game):
            raise SystemExit(f"{game} is a game install; give a copy")
        w.games.append(_game_name(game))
        base = _base_entries(game)
        dlc = _dlc_entries(game)
        dlc_stems = {fn[:-len(BODY)].split(".", 1)[0]
                     for by in dlc.values() for fn in by
                     if fn.endswith(BODY)}
        for stem in sorted(set(base) | dlc_stems):
            if only is not None and stem not in only:
                continue
            ent = base.get(stem, {})
            w.add_keys(stem, dlc_copy_keys(game, stem), gi)
            if "b" not in ent or "h" not in ent:
                continue        # a DLC-only table: a target only
            vb, vh = _extract_from_paz(ent["b"]), _extract_from_paz(ent["h"])
            idx = parse_key_ordinal_index(vh, vb)
            if idx is not None:
                w.add_keys(stem, (e.key for e in idx.entries), gi)
            lz, why = open_lazy(stem, vb, vh)
            if lz is None:
                w.errors.append(f"{game.name} {stem}: not opened: "
                                f"{str(why)[:160]}")
                continue
            if lz.policy is not None:
                w.policies[lz.policy.game] += 1
            w.add_keys(stem, (r.key for r in lz.table.records), gi)
            copies = [("", lz)]
            for name, by in dlc.items():
                b, h = by.get(f"{stem}.{name}{BODY}"), \
                    by.get(f"{stem}.{name}{HEAD}")
                if b is None or h is None:
                    continue
                dz, why = open_lazy_dlc(stem, name, _extract_from_paz(b),
                                        _extract_from_paz(h), vb, vh)
                if dz is None:
                    w.errors.append(f"{game.name} {stem}.{name}: not "
                                    f"opened: {str(why)[:160]}")
                    continue
                copies.append((name, dz))
            for name, z in copies:
                bad = 0
                for r in z.table.records:
                    try:
                        tr = z.table.tree(r.key)
                    except Exception:  # noqa: BLE001
                        bad += 1
                        continue
                    w.add_record(stem, r.key, tr, name)
                    r.tree = None
                if bad:
                    w.errors.append(f"{game.name} {stem}.{name or 'base'}: "
                                    f"{bad} records didn't decode")
            log(f"{time.time() - t0:7.1f}s {game.name} {stem} "
                f"copies={[n or 'base' for n, _z in copies]}")
    return w


def policy_of(w: Walk) -> str:
    if not w.policies:
        raise SystemExit("no table matched a write policy")
    return w.policies.most_common(1)[0][0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("games", nargs="+", type=Path,
                    help="game 2.07.0x folders (copies, read only)")
    ap.add_argument("--out", type=Path, help="the catalog file to write")
    ap.add_argument("--stats", type=Path, help="per-context stats (tsv)")
    ap.add_argument("--check", type=Path,
                    help="compare with this catalog file; exit 1 on a "
                         "difference")
    args = ap.parse_args(argv)
    for p in [*args.games, args.out, args.stats]:
        if p is not None and _install(p):
            raise SystemExit(f"{p} is in a game install")
    if not args.out and not args.check:
        raise SystemExit("give --out or --check")
    w = collect(args.games)
    for e in w.errors:
        print("  ", e)
    try:
        tables, stats = derive(w)
    except CatalogError as exc:
        print(f"catalog error: {exc}")
        return 1
    doc = document(tables, policy_of(w), w.games)
    n = sum(len(v) for v in tables.values())
    print(f"policy {doc['policy']} from {doc['derived_from']}: "
          f"{len(w.leaves)} contexts, {n} listed, "
          f"rules {dict(Counter(r[5] for r in stats))}")
    if args.stats:
        with open(args.stats, "w", encoding="utf-8", newline="\n") as f:
            f.write("stem\tctx\tdistinct\town\tleaves\trule\tentry\tcopies\n")
            f.writelines("\t".join(map(str, r)) + "\n" for r in stats)
    if args.out:
        data = dump(doc)
        args.out.write_bytes(data)
        print(f"wrote {args.out} ({len(data):,} bytes)")
    if args.check:
        old = read(args.check)
        diff = [(s, c) for s in sorted(set(old["tables"]) | set(tables))
                for c in sorted(set(old["tables"].get(s, {}))
                                | set(tables.get(s, {})))
                if old["tables"].get(s, {}).get(c)
                != tables.get(s, {}).get(c)]
        if old.get("policy") != doc["policy"]:
            diff.append(("policy", f"{old.get('policy')} != {doc['policy']}"))
        for d in diff[:50]:
            print("  differs:", *d)
        print(f"check: {len(diff)} differences")
        return 1 if diff else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
