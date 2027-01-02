"""Which version of a plugin is stored after an install."""
from __future__ import annotations

import logging
from pathlib import Path

from cdumm.asi.asi_manager import (
    ADDON64_DISABLED_SUFFIX,
    ADDON64_SUFFIX,
    ASI_SUFFIX,
    DISABLED_SUFFIX,
    _resolve_version_filename,
    _stem_from_installed,
)

logger = logging.getLogger(__name__)


def name_on_disk(bin64: Path, name: str) -> str:
    """The name of plugin ``name`` as bin64 has it. Windows keeps the upper
    and lower case of the file that was there first, and the page goes by
    that. Elsewhere Chat.asi and chat.asi are two plugins."""
    for suffix in (ASI_SUFFIX, DISABLED_SUFFIX,
                   ADDON64_SUFFIX, ADDON64_DISABLED_SUFFIX):
        file = bin64 / f"{name}{suffix}"
        if not file.exists():
            continue
        for other in bin64.iterdir():
            if (other.name.casefold() == file.name.casefold()
                    and other.samefile(file)):
                return other.name[:-len(suffix)]
    return name


def record(db, bin64: Path, installed_files: list[str], version: str) -> None:
    """Store ``version`` for the plugins an install put in bin64.

    Without one, the version of the files they replaced goes, or the page
    would show it for the new ones. Not of a plugin linked to Nexus: the
    update check takes one without a version for up to date, and would hide
    an update.
    """
    for fname in installed_files:
        name = _stem_from_installed(fname)
        if name is None:
            continue
        try:
            name = name_on_disk(bin64, name)
            linked = db.execute(
                "SELECT 1 FROM asi_plugin_state "
                "WHERE name = ? AND nexus_mod_id IS NOT NULL",
                (name,)).fetchone()
            if linked and not version:
                continue
            if version:
                db.execute("INSERT OR IGNORE INTO asi_plugin_state (name) "
                           "VALUES (?)", (name,))
            db.execute("UPDATE asi_plugin_state SET version = ? WHERE name = ?",
                       (version or None, name))
            db.commit()
            beside = bin64 / _resolve_version_filename(fname)
            if beside.is_file() and beside.read_text(
                    encoding="utf-8").strip() != version:
                beside.unlink()
        except Exception as e:                             # noqa: BLE001
            logger.warning("Version of %s not stored: %s", name, e)
