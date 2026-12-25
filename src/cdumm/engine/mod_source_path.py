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

      0. ``<CDMods>/sources/<mod_id>/cdumm_parts.json`` for a mod in parts
         (cdumm.engine.mod_parts): it names the ticked parts, and the pack
         lies beside it. The mod's json_source holds only some of it.
      1. ``json_source`` if it is an existing file. JSON-patch mods keep
         the preset the user chose there; reimporting the archived
         folder instead splits a multi-preset mod into one row per
         preset.
      2. ``source_path`` if it is a non-empty folder or an existing file.
      3. ``<CDMods>/sources/<mod_id>/`` if it is a non-empty folder.
         Configurable mods keep the original drop in ``source_path``, so
         once the user deletes that zip or folder this is the only
         source left. The import copies the imported files there, and
         the startup configurable scan replaces them with the whole
         archive while ``source_path`` names one that still exists.
         So for a folder-variant mod (``drop_name`` ends in
         ``||<variant path>``) only that variant's folder inside it
         counts. When it isn't there, the folder holds the files copied
         at import, and nothing records which variant those are (a cog
         swap reimports without recopying them), so the mod gets None.
         A configurable mod with no recorded variant gets None too.

    Unlike :func:`resolve_mod_source_path`, a file is returned as is
    (the worker reimports the archive itself) and an empty folder does
    not count as a source.
    """
    from cdumm.engine.mod_parts import PARTS_FILE
    if mod.get("id") is not None and game_dir is not None:
        choice = (get_cdmods_root(config, Path(game_dir)) / "sources"
                  / str(mod["id"]) / PARTS_FILE)
        if choice.is_file():
            return str(choice)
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
            drop_name = mod.get("drop_name") or ""
            if "||" in drop_name:
                leaf = _variant_folder(fallback, drop_name.split("||", 1)[1])
                return str(leaf) if leaf is not None else None
            if mod.get("configurable"):
                return None
            return str(fallback)

    return None


def _variant_folder(root: Path, rel: str) -> Path | None:
    """Return the one non-empty folder under ``root`` whose path ends
    with ``rel`` (the variant path recorded in ``drop_name``), or None
    when there is no such folder or more than one.

    Matching the end of the path covers the cog's variant paths, which
    can start below the archive's wrapper folder.

    The import's variant picker and the cog extract a zip with
    zipfile's default name decoding, which reads names without the
    UTF-8 flag as cp437, while the startup scan fills ``root`` through
    _open_zip_utf8, which reads them as UTF-8. For a zip that stores
    UTF-8 names without the flag (CJK variant folders from many Windows
    archivers), ``rel`` is then the cp437 reading of the real name, so
    when it matches no folder that reading is undone and the match
    tried once more. ASCII names, and names that have no cp437 reading,
    are matched only as recorded.
    """
    hits = _folders_ending_with(root, rel)
    if not hits:
        try:
            alt = rel.encode("cp437").decode("utf-8")
        except UnicodeError:
            alt = rel
        if alt != rel:
            hits = _folders_ending_with(root, alt)
    if len(hits) != 1 or not any(hits[0].iterdir()):
        return None
    return hits[0]


def _folders_ending_with(root: Path, rel: str) -> list[Path]:
    """Every folder under ``root`` whose path ends with ``rel``."""
    want = tuple(part for part in rel.replace("\\", "/").split("/") if part)
    if not want:
        return []
    hits: list[Path] = []
    for dirpath, dirnames, _files in os.walk(root):
        for name in dirnames:
            if name != want[-1]:
                continue
            candidate = Path(dirpath, name)
            if candidate.relative_to(root).parts[-len(want):] == want:
                hits.append(candidate)
    return hits
