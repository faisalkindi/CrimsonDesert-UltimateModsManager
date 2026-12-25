"""The shipped table of Crimson Desert's Steam builds.

``schemas/steam_builds.json`` lists every known game version with its
date, Steam buildids and the public manifest id of the base depot for
Windows (3321461) and macOS (3321462). It holds ids and hashes only, no
game data; the maintainer updates it in a PR when a game update ships.
A player can add rows in ``<bank>/steam_builds.local.json`` (same
format; a local row replaces a shipped one with the same version and
last buildid). CDUMM never looks ids up anywhere else.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["BUILDS_FILE", "FORMAT", "LOCAL_FILE", "OSES", "BuildRow",
           "BuildTable", "load_builds", "version_key"]

FORMAT = "cdumm-steam-builds/1"
BUILDS_FILE = "steam_builds.json"
LOCAL_FILE = "steam_builds.local.json"
OSES = ("windows", "macos")


def version_key(v: str) -> tuple[int, ...]:
    """``"2.06.1"`` and ``"2.06.01"`` -> ``(2, 6, 1)``; ``"2.07"`` ->
    ``(2, 7, 0)``. Only the leading ``n.n[.n]`` counts."""
    m = re.match(r"\s*(\d+)\.(\d+)(?:\.(\d+))?", v or "")
    if not m:
        return ()
    return tuple(int(x or 0) for x in m.groups())


@dataclass(frozen=True)
class BuildRow:
    version: str
    date: str
    buildids: tuple[int, ...]
    manifests: dict[str, int] = field(default_factory=dict)
    confidence: dict[str, str] = field(default_factory=dict)
    paver: str | None = None
    tables_sha256: dict[str, dict[str, str]] = field(default_factory=dict)
    note: str = ""
    local: bool = False
    #: Set by the table when another row has the same version.
    twin: bool = False

    @property
    def last_buildid(self) -> int | None:
        return self.buildids[-1] if self.buildids else None

    @property
    def folder(self) -> str:
        """The bank folder name: the version, plus the last buildid when
        another row has the same version (two folders never share a
        label)."""
        if self.twin and self.last_buildid:
            return f"{self.version}+{self.last_buildid}"
        return self.version

    @property
    def label(self) -> str:
        """What ``build.txt`` says (``SourceBank``'s label)."""
        if self.twin and self.last_buildid:
            return f"{self.version} (Steam build {self.last_buildid})"
        return self.version

    @property
    def key(self) -> tuple[int, ...]:
        return version_key(self.version)

    @property
    def is_206(self) -> bool:
        """A 2.06+ build: its tables use the 2.06 framing and CDUMM ships
        write-policy pins for some of them."""
        return self.key >= (2, 6, 0)

    def fetchable(self) -> list[str]:
        """The OSes with a manifest id, ``windows`` first."""
        return [o for o in OSES if o in self.manifests]


#: A row's version: it names the row's bank folder, so nothing but
#: ``n.n[.n]`` (no separators, no ``..``) is accepted.
_VERSION_RE = re.compile(r"\d{1,3}\.\d{1,3}(?:\.\d{1,3})?")


def _row(d: dict, local: bool) -> BuildRow:
    if not _VERSION_RE.fullmatch(str(d.get("version", ""))):
        raise ValueError(f"bad version {d.get('version')!r}")
    man = {}
    for os_name, gid in (d.get("manifests") or {}).items():
        if os_name not in OSES:
            raise ValueError(f"unknown OS {os_name!r}")
        man[os_name] = int(str(gid))
    return BuildRow(
        version=str(d["version"]), date=str(d.get("date", "")),
        buildids=tuple(int(b) for b in d.get("buildids") or ()),
        manifests=man, confidence=dict(d.get("confidence") or {}),
        paver=str(d["paver"]) if d.get("paver") else None,
        tables_sha256={k: dict(v) for k, v in
                       (d.get("tables_sha256") or {}).items()},
        note=str(d.get("note", "")), local=local)


class BuildTable:
    def __init__(self, rows: list[BuildRow], app: int,
                 depots: dict[str, int]):
        n: dict[str, int] = {}
        for r in rows:
            n[r.version] = n.get(r.version, 0) + 1
        self.rows = sorted(
            (BuildRow(**{**r.__dict__, "twin": n[r.version] > 1})
             for r in rows),
            key=lambda r: (r.date, r.key, r.last_buildid or 0))
        self.app = app
        self.depots = dict(depots)

    @classmethod
    def from_dict(cls, data: dict, local: dict | None = None) -> BuildTable:
        if data.get("format") != FORMAT:
            raise ValueError(f"steam builds format {data.get('format')!r}, "
                             f"expected {FORMAT!r}")
        rows = [_row(d, False) for d in data.get("builds") or []]
        if local:
            if local.get("format") != FORMAT:
                raise ValueError("steam_builds.local.json: wrong format")
            for d in local.get("builds") or []:
                lr = _row(d, True)
                rows = [r for r in rows
                        if (r.version, r.last_buildid)
                        != (lr.version, lr.last_buildid)]
                rows.append(lr)
        depots = {k: int(v) for k, v in (data.get("depots") or {}).items()}
        return cls(rows, int(data["app"]), depots)

    def by_version(self, version: str) -> list[BuildRow]:
        """Every row whose version reads as ``version`` (``2.06.1`` =
        ``2.06.01``; ``2.07`` = ``2.07.00``)."""
        k = version_key(version)
        return [r for r in self.rows if r.key == k]

    def by_label(self, label: str) -> BuildRow | None:
        for r in self.rows:
            if r.label == label or r.folder == label:
                return r
        got = self.by_version(label)
        return got[-1] if len(got) == 1 else None

    def family(self, stated: str) -> list[BuildRow]:
        """The rows a stated version names: ``1.04`` -> every 1.04.x;
        ``1.04.02`` -> that build (and its same-number twin)."""
        m = re.match(r"\s*(\d+)\.(\d+)(?:\.(\d+))?", stated or "")
        if not m:
            return []
        ma, mi, pa = m.groups()
        out = []
        for r in self.rows:
            k = r.key
            if (k[0], k[1]) != (int(ma), int(mi)):
                continue
            if pa is not None and int(pa) != 0 and k[2] != int(pa):
                continue
            out.append(r)
        return out

    def neighbours(self, row: BuildRow, os_names: list[str]
                   ) -> list[BuildRow]:
        """The previous and next row (by date) with a manifest id for one
        of ``os_names``."""
        have = [r for r in self.rows
                if any(o in r.manifests for o in os_names)]
        out = []
        if row in have:
            i = have.index(row)
            if i > 0:
                out.append(have[i - 1])
            if i + 1 < len(have):
                out.append(have[i + 1])
        return out


def _builds_dirs() -> list[Path]:
    here = Path(__file__).resolve()
    dirs = [here.parents[2] / "schemas", here.parents[3] / "schemas"]
    if getattr(sys, "frozen", False):
        dirs.insert(0, Path(sys._MEIPASS) / "schemas")
    return dirs


def load_builds(bank_dir: Path | None = None) -> BuildTable:
    """The shipped table, with ``<bank_dir>/steam_builds.local.json``'s
    rows when that file exists and reads. Raises when the shipped table
    is missing."""
    for d in _builds_dirs():
        p = d / BUILDS_FILE
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            break
    else:
        raise FileNotFoundError(BUILDS_FILE)
    local = None
    if bank_dir is not None:
        lp = Path(bank_dir) / LOCAL_FILE
        if lp.is_file():
            try:
                local = json.loads(lp.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                logger.warning("%s doesn't read; ignored", lp)
    try:
        return BuildTable.from_dict(data, local)
    except (ValueError, TypeError, AttributeError, KeyError):
        if local is None:
            raise
        logger.warning("%s/%s has a bad row; ignored", bank_dir, LOCAL_FILE)
        return BuildTable.from_dict(data)
