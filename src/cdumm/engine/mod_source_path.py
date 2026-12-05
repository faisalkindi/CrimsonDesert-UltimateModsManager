"""Resolve a mod's on-disk source directory for the "Open source files" action.

Two candidates in order:
  1. The `source_path` column from the mods table (if it points at an existing
     path). If it's a file, use its parent so Explorer shows the file.
  2. `<game_dir>/CDMods/sources/<mod_id>/` as the fallback layout CDUMM writes
     when it imports archives.

Returns None when neither candidate exists -- callers show an InfoBar.

``resolve_reimport_source`` is the stricter rule for what a reimport
reads from; the batch reimport and the Game Update Recovery both use it.

Pure-logic module: no Qt imports, no database access.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from cdumm.engine.cdmods_paths import get_cdmods_root

if TYPE_CHECKING:
    from cdumm.storage.config import Config


def resolve_mod_source_path(
    mod: dict,
    game_dir: Path,
    config: "Config | None" = None,
) -> Path | None:
    """Return the best existing source directory for this mod, or None.

    `mod` is a row from the mods table (dict-like). `game_dir` is the
    configured Crimson Desert install root.
    """
    raw_source = mod.get("source_path")
    if raw_source:
        candidate = Path(raw_source)
        if candidate.exists():
            return candidate if candidate.is_dir() else candidate.parent

    mod_id = mod.get("id")
    if mod_id is not None:
        fallback = get_cdmods_root(config, Path(game_dir)) / "sources" / str(mod_id)
        if fallback.exists() and fallback.is_dir():
            return fallback

    return None


def resolve_reimport_source(
    mod: dict,
    game_dir: Path,
    config: Config | None = None,
) -> str | None:
    """Return the path a reimport should read this mod from, or None.

    One rule for both callers, so the mods the Game Update Recovery
    counts as reimportable (``reimport_candidates``) are exactly the
    mods the batch reimport queues (``ModsPage._ctx_batch_reimport``).
    Resolution order:

      1. ``json_source`` if it is an existing file. JSON-patch mods keep
         the preset the user chose there; reimporting the archived
         folder instead splits a multi-preset mod into one row per
         preset.
      2. ``source_path`` if it is a non-empty folder or an existing file.
      3. ``<CDMods>/sources/<mod_id>/`` if it is a non-empty folder: the
         copy CDUMM archives at import. Configurable mods keep the
         original drop in ``source_path``, so once the user deletes that
         zip or folder this copy is the only source left.

    Unlike :func:`resolve_mod_source_path`, a file is returned as is
    (the worker reimports the archive itself) and an empty folder does
    not count as a source.
    """
    sp = mod.get("source_path") or ""
    js = mod.get("json_source") or ""
    if js and os.path.isfile(js):
        return js
    if sp and os.path.isdir(sp) and os.listdir(sp):
        return sp
    if sp and os.path.isfile(sp):
        return sp

    mod_id = mod.get("id")
    if mod_id is not None and game_dir is not None:
        fallback = get_cdmods_root(config, Path(game_dir)) / "sources" / str(mod_id)
        if fallback.is_dir() and any(fallback.iterdir()):
            return str(fallback)

    return None
