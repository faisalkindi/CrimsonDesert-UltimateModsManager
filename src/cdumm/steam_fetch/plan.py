"""From Apply's refusals to a list of builds to fetch.

Apply's byte-patch translator refuses a mod with ``R-NOSOURCE`` (no held
build matches its ``original`` bytes), ``R-PARTIALMATCH`` (the closest
held build matches only some of them: the mod's own build is still
missing) or ``R-UNHELD`` (it matches a 2.06+ build, and a neighbouring
2.06+ build CDUMM holds no copy of could read it differently). Each such
refusal carries a :class:`FetchNeed`; ``R-PARTIALMATCH`` is planned like
``R-NOSOURCE``. The planner turns the needs into one :class:`BuildPlan`
per build:

* ``R-UNHELD``: exactly the unheld 2.06+ builds the translator named.
* ``R-NOSOURCE`` with a version in the mod's own words (title,
  description, file name, ``game_version``): every build of that version
  family (``1.04`` -> 1.04.00, 1.04.01, 1.04.02), plus, for builds before
  2.06, the previous and next build with a manifest id, so the
  translator's ``R-AMBIGUOUS`` check sees a neighbour's bytes too (the
  translator's ``R-UNHELD`` guard covers only 2.06+ builds).
* ``R-NOSOURCE`` with nothing stated: no guess. The player picks a
  version, or asks to check every version CDUMM knows.

The installed version is never planned: CDUMM already compared the mod
with the installed tables, so fetching them again can't change anything.
Nor is, in :func:`offer_plan`, a table the bank already holds or an earlier
fetch found the build doesn't have: Apply has looked there too. Apply's
hint, the offer after Apply and the dialog all plan with that one function,
so the hint never promises a dialog that has nothing to fetch.

The planner never decides what a mod is for: after the fetch the
translator matches bytes again, with its own rules.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from cdumm.steam_fetch import bank as B
from cdumm.steam_fetch.builds import BuildRow, BuildTable, version_key

__all__ = ["BuildPlan", "FetchNeed", "Plan", "estimate", "make_plan",
           "offer_plan", "offerable", "open_rows", "os_order",
           "stated_versions"]

#: Rough download sizes (2.06+ Windows; older builds assumed alike): a
#: whole manifest, a 0008 pamt, one table's body and header chunks. A
#: table's chunks on the real 2.07.03 Windows manifest, over its 135
#: tables: median 0.77 MB, mean 0.88 MB, largest 3.14 MB (stageinfo).
MANIFEST_BYTES = 6_000_000
PAMT_BYTES = 1_000_000
TABLE_BYTES = 1_000_000

NOT_IN_TABLE = "not in CDUMM's build table"
NO_MANIFEST = "CDUMM doesn't know which Steam files hold it"


@dataclass
class FetchNeed:
    mod_id: int
    mod_name: str
    stem: str
    game_file: str
    reason: str                    # R-NOSOURCE, R-PARTIALMATCH, R-UNHELD
    versions: list[str] = field(default_factory=list)
    stated: str = ""
    #: The installed game's version, "" when unknown.
    installed: str = ""

    def is_installed(self, row: BuildRow) -> bool:
        return bool(self.installed) and row.key == version_key(self.installed)

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> FetchNeed:
        return cls(int(d.get("mod_id") or 0), str(d.get("mod_name", "")),
                   str(d["stem"]), str(d.get("game_file", "")),
                   str(d.get("reason", "")), list(d.get("versions") or []),
                   str(d.get("stated", "")), str(d.get("installed") or ""))


@dataclass
class BuildPlan:
    row: BuildRow
    stems: set[str] = field(default_factory=set)
    mods: set[str] = field(default_factory=set)
    why: set[str] = field(default_factory=set)


@dataclass
class Plan:
    builds: list[BuildPlan] = field(default_factory=list)
    #: Needs with no version stated: the player must pick.
    unknown: list[FetchNeed] = field(default_factory=list)
    #: ``(need, version, why)`` the plan can't reach (no manifest id).
    unreachable: list[tuple[FetchNeed, str, str]] = field(
        default_factory=list)
    settled: object = None

    def add(self, row: BuildRow, need: FetchNeed, why: str) -> None:
        if self.settled is not None and self.settled(row, need.stem):
            return
        for b in self.builds:
            if b.row is row:
                break
        else:
            b = BuildPlan(row)
            self.builds.append(b)
        b.stems.add(need.stem)
        b.mods.add(need.mod_name)
        b.why.add(why)

    def sort(self) -> None:
        self.builds.sort(key=lambda b: (b.row.date, b.row.key))


_VER_RE = re.compile(r"(?<![\d.])(\d)\.(\d{2})(?:\.(\d{1,2}))?(?![\d])")


def stated_versions(text: str, table: BuildTable) -> list[str]:
    """Game versions the mod's own words name: a ``n.nn[.nn]`` number
    that is a version in the build table (``1.04`` names the family,
    ``1.04.02`` one build), or one ``bytepatch_translate._stated`` reads
    as the game's. A mod's own version (``v5.0``, ``3.0``) doesn't match
    a ``n.nn`` row."""
    out: list[str] = []
    known = {r.key[:2] for r in table.rows}
    for m in _VER_RE.finditer(text or ""):
        ma, mi, pa = m.groups()
        if (int(ma), int(mi)) not in known:
            continue
        v = f"{ma}.{mi}" + (f".{int(pa):02d}" if pa is not None else "")
        if v not in out:
            out.append(v)
    try:
        from cdumm.engine.bytepatch_translate import _stated
        for r in table.rows:
            if r.version not in out and _stated(text, r.version) \
                    and not any(version_key(o) == r.key or
                                (len(o.split(".")) == 2
                                 and r.key[:2] == version_key(o)[:2])
                                for o in out):
                out.append(r.version)
    except ImportError:
        pass
    return out


def make_plan(needs: list[FetchNeed], table: BuildTable,
              os_order: list[str], *, picked: dict[int, str] | None = None,
              every_version: bool = False, settled=None) -> Plan:
    """The builds to fetch for ``needs``. ``picked``: mod id -> a version
    the player chose for a mod that states none; ``every_version``: fetch
    the stem from every build with a manifest id for those mods;
    ``settled(row, stem)``: leave that table out (``bank.Settled``)."""
    plan = Plan(settled=settled)
    picked = picked or {}
    for need in needs:
        if need.reason == "R-UNHELD":
            for v in need.versions:
                rows = table.by_version(v)
                if not rows:
                    plan.unreachable.append((need, v, NOT_IN_TABLE))
                for r in rows[-1:]:
                    _add(plan, table, r, need, "unheld neighbour", os_order,
                         neighbours=False)
            continue
        versions = ([picked[need.mod_id]] if need.mod_id in picked
                    else stated_versions(need.stated, table))
        if not versions:
            rows = _open_rows(need, table, settled)
            if every_version:
                for r in rows:
                    plan.add(r, need, "every version")
            elif rows:
                plan.unknown.append(need)
            continue
        for v in versions:
            rows = table.family(v)
            if not rows:
                plan.unreachable.append((need, v, NOT_IN_TABLE))
            for r in rows:
                _add(plan, table, r, need, "named", os_order,
                     neighbours=not r.is_206)
    plan.sort()
    return plan


def _open_rows(need: FetchNeed, table: BuildTable, settled
               ) -> list[BuildRow]:
    return [r for r in table.rows if r.fetchable()
            and not need.is_installed(r)
            and not (settled is not None and settled(r, need.stem))]


def open_rows(needs: list[FetchNeed], table: BuildTable, bank: Path
              ) -> list[BuildRow]:
    """The builds a fetch could get for any of ``needs``, oldest first."""
    settled = B.Settled(bank)
    got = [_open_rows(n, table, settled) for n in needs]
    return [r for r in table.rows if any(r in rows for rows in got)]


def os_order() -> list[str]:
    """The installed game's OS depot first (its files are the ones the
    player surely has access to)."""
    return ["macos", "windows"] if sys.platform == "darwin" \
        else ["windows", "macos"]


def offer_plan(needs: list[FetchNeed], table: BuildTable, bank: Path, *,
               picked: dict[int, str] | None = None,
               every_version: bool = False) -> Plan:
    """:func:`make_plan` without what ``bank`` has already settled."""
    return make_plan(needs, table, os_order(), picked=picked,
                     every_version=every_version, settled=B.Settled(bank))


def _add(plan: Plan, table: BuildTable, row: BuildRow, need: FetchNeed,
         why: str, os_order: list[str], *, neighbours: bool) -> None:
    if need.is_installed(row):
        return
    if not row.fetchable():
        plan.unreachable.append((need, row.version, NO_MANIFEST))
        return
    plan.add(row, need, why)
    if neighbours:
        for n in table.neighbours(row, os_order):
            if not need.is_installed(n):
                plan.add(n, need, "neighbour")


def estimate(plan: Plan, held: dict[str, set[str]] | None = None) -> int:
    """Bytes to download, roughly. ``held``: bank folder -> stems held
    (and ``"#recipe"``/``"#pamt"`` when those are)."""
    held = held or {}
    n = 0
    for b in plan.builds:
        h = held.get(b.row.folder, set())
        n += 0 if "#recipe" in h else MANIFEST_BYTES
        n += 0 if "#pamt" in h else PAMT_BYTES
        n += TABLE_BYTES * len(b.stems - h)
    return n


def held_index(bank_dir) -> dict[str, set[str]]:
    """``estimate``'s ``held`` from a bank folder."""
    out: dict[str, set[str]] = {}
    root = Path(bank_dir)
    if not root.is_dir():
        return out
    for d in root.iterdir():
        if not d.is_dir():
            continue
        s = set()
        for p in d.iterdir():
            n = p.name
            if n.startswith("recipe."):
                s.add("#recipe")
            elif n.endswith(".pamt"):
                s.add("#pamt")
            elif n.endswith((".pabgb", ".pabgb.zlib")):
                s.add(n.split(".", 1)[0])
        out[d.name] = s
    return out


def offerable(plan: Plan) -> bool:
    """Whether the fetch dialog has anything to offer for ``plan``: a
    build to fetch, or a mod that names no version (the player can pick
    one). False when every named version has no manifest id, is the
    installed one or is already in the bank."""
    return bool(plan.builds or plan.unknown)


def rows_for(plan: Plan) -> list[BuildRow]:
    return [b.row for b in plan.builds]
