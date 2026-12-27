"""Which records of a data table the game itself changed between builds
(``schemas/drift/<policy>.json.gz``).

A mod that ships a whole table was made on some build's copy of it. Where
it differs from the installed game's table, the difference is either the
mod's own or an update the game got since that build. This file tells the
two apart: for every table and older build CDUMM pins, the keys of the
records the game changed, added or took out up to the current build, and
a 4-byte digest of how the older build held them. It holds no table data.

``tools/derive_table_drift_207.py`` writes it from the game's own tables.
An older build whose table doesn't read with the current layout is listed
without its records: a table made on it doesn't read either, and is refused whole.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["Drift", "between", "digest"]


def digest(name: bytes, payload: bytes) -> str:
    """A record's bytes as the drift file knows them."""
    return hashlib.sha256(
        len(name).to_bytes(4, "little") + bytes(name) + bytes(payload)
    ).hexdigest()[:8]


@dataclass(frozen=True)
class Drift:
    """From one older build of a table to the current one."""

    #: records in both with other bytes: key -> digest of the old ones
    changed: dict[int, str] = field(default_factory=dict)
    #: records only the current build has
    new: frozenset[int] = frozenset()
    #: records only the older build has: key -> digest
    gone: dict[int, str] = field(default_factory=dict)


def _dirs() -> list[Path]:
    here = Path(__file__).resolve()
    dirs = [here.parents[2] / "schemas" / "drift",
            here.parents[3] / "schemas" / "drift"]
    if getattr(sys, "frozen", False):
        dirs.insert(0, Path(sys._MEIPASS) / "schemas" / "drift")
    return dirs


@lru_cache(maxsize=4)
def _load(policy: str) -> dict:
    for d in _dirs():
        p = d / f"{policy}.json.gz"
        if not p.is_file():
            continue
        try:
            with gzip.open(p, "rt", encoding="utf-8") as f:
                return json.load(f)["tables"]
        except Exception:
            logger.warning("table drift %s couldn't be read", p,
                           exc_info=True)
            break
    return {}


def between(stem: str, policy: str, builds: list[str]
            ) -> list[Drift] | None:
    """How ``stem`` changed from each of the older ``builds`` to the
    tables of write policy ``policy``, or ``None`` when that isn't known
    for one of them. Builds whose table has another layout are left out."""
    if not builds:
        return []
    known = _load(policy).get(stem, [])
    if not set(builds) <= {b for d in known for b in d["builds"]}:
        return None
    return [Drift({int(k): v for k, v in d["changed"].items()},
                  frozenset(d["new"]),
                  {int(k): v for k, v in d["gone"].items()})
            for d in known
            if "changed" in d and not set(builds).isdisjoint(d["builds"])]
