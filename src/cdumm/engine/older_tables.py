"""Where the older versions of a table differ from the installed one.

A byte patch whose every ``original`` sits in the installed table may
still have been made for an earlier game version: most bytes sit at the
same offsets in both. ``bytepatch_translate`` settles that by comparing
with the older table when CDUMM holds a copy. This module settles it
without one: ``schemas/older/<policy>.zip`` says, for each older 2.06+
version of a table, at which offsets its bytes differ from the installed
table's. It holds positions and lengths, never a byte of the game.

The zip has one ``<table>.json`` each, read when first asked for::

    {"current": "<sha256 of the table the map is against>", "size": n,
     "older": {"<sha256 of the older table>": {
         "size": m,
         "moved":   [[gap, ...], [shift step, ...], [length, ...]],
         "differs": [[gap, ...], [length, ...]]}}}

``moved``: the older table's bytes at ``at .. at + length`` are the
current table's at ``at + shift``. Most of what differs only moved (a
record before it grew), so this says it in little room, and the installed
table itself tells which of those bytes come out different. ``differs``:
other runs whose every byte isn't the current table's at that offset. A
``gap`` counts from the end of the run before, a ``shift step`` from the
shift before. What neither lists holds the same bytes in both.

A map counts only for a table with exactly the SHA-256 it was made
against, and only to say "different". An unknown version, another build,
a table a mod changed, a missing or damaged file: no map, and nothing is
ruled out. ``tools/derive_older_table_maps.py`` makes the file from game
copies and checks every map against the real tables, byte for byte.
"""
from __future__ import annotations

import bisect
import json
import logging
import sys
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["OlderMap", "older_map", "parse_map"]


@dataclass(frozen=True)
class OlderMap:
    """One older version of a table against the installed one. Runs are in
    order and never overlap within one list."""

    size: int                       # the older table's length
    moved_at: list[int]
    moved_shift: list[int]
    moved_end: list[int]
    differs_at: list[int]
    differs_end: list[int]

    def differs(self, body: bytes, lo: int, hi: int) -> bool:
        """True when a byte at ``lo..hi`` of ``body`` (the installed
        table) isn't the older table's byte at the same offset, or the
        older table ends before ``hi``. Never True by guess."""
        if hi > self.size:
            return True
        i = bisect.bisect_right(self.differs_end, lo)
        if i < len(self.differs_at) and self.differs_at[i] < hi:
            return True
        i = bisect.bisect_right(self.moved_end, lo)
        while i < len(self.moved_at) and self.moved_at[i] < hi:
            a = max(lo, self.moved_at[i])
            b = min(hi, self.moved_end[i])
            s = self.moved_shift[i]
            if body[a:b] != body[a + s:b + s]:
                return True
            i += 1
        return False

    def rules_out(self, body: bytes, spans: Iterable[tuple[int, int]]
                  ) -> bool:
        """True when the older table can't hold ``body``'s bytes at every
        one of ``spans`` (``(start, end)`` offsets)."""
        return any(self.differs(body, lo, hi) for lo, hi in spans)


def _runs(gaps: list[int], lengths: list[int], limit: int
          ) -> tuple[list[int], list[int]]:
    """``(starts, ends)``. Raises on runs that overlap, are empty or end
    past ``limit``."""
    if len(gaps) != len(lengths) or any(g < 0 for g in gaps) \
            or any(n < 1 for n in lengths):
        raise ValueError("bad runs")
    ends = list(accumulate(g + n for g, n in zip(gaps, lengths)))
    if ends and ends[-1] > limit:
        raise ValueError("a run ends past the table")
    return [e - n for e, n in zip(ends, lengths)], ends


def parse_map(raw: dict, current_size: int) -> OlderMap:
    """An ``OlderMap`` from its JSON form. Raises on a bad one."""
    size = raw["size"]
    gaps, steps, lengths = raw["moved"]
    at, end = _runs(gaps, lengths, size)
    shift = list(accumulate(steps))
    if len(shift) != len(at) or any(
            a + s < 0 or e + s > current_size
            for a, e, s in zip(at, end, shift)):
        raise ValueError("a moved run comes from outside the table")
    d_at, d_end = _runs(*raw["differs"], min(size, current_size))
    return OlderMap(size, at, shift, end, d_at, d_end)


def _dirs() -> list[Path]:
    here = Path(__file__).resolve()
    dirs = [here.parents[2] / "schemas" / "older",
            here.parents[3] / "schemas" / "older"]
    if getattr(sys, "frozen", False):
        dirs.insert(0, Path(sys._MEIPASS) / "schemas" / "older")
    return dirs


@lru_cache(maxsize=4)
def _load(stem: str, current_sha: str, size: int) -> dict[str, OlderMap]:
    """The maps against the ``stem`` table with this SHA-256 and length:
    ``{older table's sha256: map}``, ``{}`` when none ship for it."""
    out: dict[str, OlderMap] = {}
    for p in (p for d in _dirs() if d.is_dir() for p in sorted(d.glob("*.zip"))):
        try:
            with zipfile.ZipFile(p) as z:
                if f"{stem}.json" not in z.namelist():
                    continue
                doc = json.loads(z.read(f"{stem}.json"))
            if doc["current"] != current_sha or doc["size"] != size:
                continue
            maps = {sha: parse_map(m, size)
                    for sha, m in doc["older"].items()}
        except Exception:  # no map: nothing is ruled out
            logger.warning("%s: the older versions of %s couldn't be read",
                           p, stem, exc_info=True)
            continue
        for sha, m in maps.items():
            out.setdefault(sha, m)
    return out


def older_map(stem: str, current_sha: str, size: int, older_sha: str
              ) -> OlderMap | None:
    """How the ``stem`` table with SHA-256 ``older_sha`` differs from the
    one with ``current_sha`` (``size`` bytes), or None when CDUMM has no
    map for that pair."""
    return _load(stem, current_sha, size).get(older_sha)
