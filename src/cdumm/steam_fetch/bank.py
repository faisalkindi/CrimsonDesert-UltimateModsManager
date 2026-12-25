"""The bank folder the fetcher fills (``SourceBank`` reads it).

Default: ``app_data_dir()/source_bank`` (``%LOCALAPPDATA%\\cdumm\\
source_bank`` on Windows, ``~/Library/Application Support/cdumm/
source_bank`` on macOS), never the game folder or CDMods. One folder per
build::

    source_bank/
      steam_builds.local.json     (optional, the player's own rows)
      2.01.00/
        build.txt                 "2.01.00"
        provenance.json           what was fetched from where, and checked
        recipe.windows.json       the build's file and chunk lists
        0.windows.pamt            its 0008 index
        dropsetinfo.pabgb.zlib
        dropsetinfo.pabgh.zlib

Writes go through ``.staging/`` and land with ``os.replace``.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from cdumm.steam_fetch.builds import BuildRow

logger = logging.getLogger(__name__)

__all__ = ["HeldBuild", "Settled", "default_bank_dir", "delete_build",
           "held_builds", "holds", "provenance", "staging_dir", "tidy"]

STAGING = ".staging"


def default_bank_dir() -> Path:
    """The player's bank folder: ``app_data_dir()/source_bank``.
    (``CDUMM_SOURCE_BANK`` adds more folders to read from.)"""
    from cdumm.platform import app_data_dir
    return app_data_dir() / "source_bank"


def staging_dir(bank: Path) -> Path:
    return bank / STAGING


def clean_staging(bank: Path) -> None:
    """Remove what an interrupted fetch left."""
    st = staging_dir(bank)
    if st.is_dir():
        shutil.rmtree(st, ignore_errors=True)


def tidy(bank: Path) -> None:
    """Remove the staging folder, then the bank folder, when empty."""
    for d in (staging_dir(bank), bank):
        try:
            os.rmdir(d)
        except OSError:
            return


def provenance(folder: Path) -> dict:
    """A build folder's ``provenance.json``, or ``{}``."""
    try:
        got = json.loads((folder / "provenance.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def current(row: BuildRow, info) -> bool:
    """Whether a provenance entry came from a manifest id ``row`` still
    names for that OS."""
    if not isinstance(info, dict):
        return False
    gid = row.manifests.get(str(info.get("os")))
    return gid is not None and info.get("manifest") == str(gid)


def holds(row: BuildRow, folder: Path, stem: str, tables) -> bool:
    """Whether ``folder`` has ``stem``'s body and header, from a manifest
    ``row`` still names (``tables``: the provenance's)."""
    return all((folder / f"{stem}.{x}").is_file()
               or (folder / f"{stem}.{x}.zlib").is_file()
               for x in ("pabgb", "pabgh")) \
        and isinstance(tables, dict) and current(row, tables.get(stem))


class Settled:
    """``settled(row, stem)``: fetching ``stem`` of ``row`` would change
    nothing, because the bank holds it or an earlier fetch found the build
    has no such table. Reads each build's provenance once."""

    def __init__(self, bank: Path):
        self.bank = Path(bank)
        self._prov: dict[str, dict] = {}

    def __call__(self, row: BuildRow, stem: str) -> bool:
        folder = self.bank / row.folder
        prov = self._prov.get(row.folder)
        if prov is None:
            prov = self._prov[row.folder] = provenance(folder)
        absent = prov.get("absent")
        return holds(row, folder, stem, prov.get("tables")) or (
            isinstance(absent, dict) and current(row, absent.get(stem)))


@dataclass
class HeldBuild:
    label: str
    folder: Path
    stems: list[str]
    size: int
    fetched: bool       # by the fetcher (has provenance.json)


def held_builds(bank: Path) -> list[HeldBuild]:
    out = []
    if not bank.is_dir():
        return out
    for d in sorted(bank.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        bt = d / "build.txt"
        label = (bt.read_text(encoding="utf-8").strip() if bt.is_file()
                 else d.name)
        stems = sorted({p.name.split(".", 1)[0] for p in d.iterdir()
                        if p.name.endswith((".pabgb", ".pabgb.zlib"))})
        size = sum(p.stat().st_size for p in d.iterdir() if p.is_file())
        out.append(HeldBuild(label, d, stems, size,
                             (d / "provenance.json").is_file()))
    return out


def delete_build(bank: Path, folder: Path) -> None:
    """Delete one fetched build's folder (only inside ``bank``)."""
    folder = Path(folder).resolve()
    if folder.parent != Path(bank).resolve():
        raise ValueError("not a bank folder")
    shutil.rmtree(folder)


def move_into(staged: Path, dest: Path) -> None:
    """Every file of ``staged`` into ``dest`` (created if new), each with
    ``os.replace``; then ``staged`` is removed."""
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, dest)
        return
    for p in staged.iterdir():
        os.replace(p, dest / p.name)
    shutil.rmtree(staged, ignore_errors=True)
