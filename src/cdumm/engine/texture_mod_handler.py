"""Texture mod handler for Crimson Desert.

Detects mods containing loose .dds texture files (no PAZ/PAMT) and
converts them to a full PAZ + PAMT + PATHC overlay so the game's
texture loader can actually find the pixel data.

Detection: folder contains .dds files but no .paz/.pamt files.

Pipeline:
1. Allocate a fresh PAMT directory number (0036+).
2. Call ``overlay_builder.build_overlay`` which produces PAZ (with
   JMM-parity partial DDS payloads) and PAMT (folder hierarchy, file
   records pointing at PAZ offsets).
3. Register the same paths in ``meta/0.pathc`` with m-values and last4
   from the overlay PAZ, so the texture loader's cross-checks pass.
4. CDUMM imports PAZ/PAMT via the standard unnumbered-PAZ fallback and
   the modified PATHC via the meta-file delta path.

Why: earlier versions only patched PATHC (148-byte template records
with zero pixel-data room). That worked for textures whose pixel data
was already in a vanilla PAZ, but mods that add *new* DDS paths (e.g.
Aerophus's Barber Unlocked preview icons) had no PAZ data to load and
rendered as black circles. This handler now ships the pixel data.
"""

import logging
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from cdumm.engine.cdmods_paths import get_cdmods_root

if TYPE_CHECKING:
    from cdumm.storage.config import Config

from cdumm.archive.pathc_handler import (
    read_pathc, serialize_pathc, add_dds_file, add_folder_recursive,
    create_dds_record, dds_truncation_reason,
)

logger = logging.getLogger(__name__)


class TruncatedTextureError(ValueError):
    """A mod ships DDS textures shorter than their own headers describe.

    Raised by :func:`build_new_files_overlay` (and so by
    :func:`build_texture_overlay` / :func:`convert_texture_mod`) instead of
    packing the mod without them: dropping a texture quietly would import
    the mod "successfully" with that texture missing. ``reasons`` holds one
    ``"<path>: <why>"`` line per short file; the message is the user-facing
    refusal.
    """

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = list(reasons)
        super().__init__(
            f"{len(self.reasons)} texture(s) in this mod are shorter than "
            f"their DDS header describes, so the game would read past "
            f"their end. Nothing was imported. Re-download the mod, or ask "
            f"its author to re-export these:\n"
            + "\n".join(self.reasons))


def _truncated_dds_reason(content: bytes) -> str | None:
    """:func:`dds_truncation_reason` with the Pearl Abyss sizes the file
    itself carries (none for a plain DDS or an encoder tag)."""
    from cdumm.engine.runtime_apply import _extract_dds_reserved_m
    if len(content) < 128 or content[:4] != b"DDS ":
        return None
    return dds_truncation_reason(content, _extract_dds_reserved_m(content))


def refuse_truncated_dds(files: Iterable[tuple[str, Path]]) -> None:
    """Raise :class:`TruncatedTextureError` naming every ``.dds`` in
    ``files`` (``(path shown to the user, source file)``) that is shorter
    than its header describes. Other files are not read.
    """
    reasons: list[str] = []
    for path, source_file in files:
        if not path.lower().endswith(".dds"):
            continue
        short = _truncated_dds_reason(source_file.read_bytes())
        if short:
            reasons.append(f"{path}: {short}")
    if reasons:
        raise TruncatedTextureError(sorted(reasons))


# Extensions allowed alongside .dds in a pure texture mod (documentation,
# preview images, and loose-loader companions that are staged separately).
# Game content next to the .dds (see _TEXTURE_MOD_GAME_CONTENT_EXTS, plus
# partial-patch files) means this is a mixed mod, NOT a pure DDS texture
# pack, so detect_texture_mod declines it rather than silently dropping
# non-DDS game files. Other unknown extras are ignored.
_TEXTURE_MOD_ALLOWED_SIDECAR_EXTS = frozenset({
    ".dds",
    ".txt", ".md", ".rtf", ".pdf", ".doc", ".docx", ".url", ".log",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico",
    ".asi", ".addon64", ".ini",
})

# Game content types that make a folder a mixed mod. Only these (plus
# partial-patch files and arbitrary .json) decline a texture pack: authors
# often ship sources and extras next to their .dds (.psd, .tga, .xcf, .nfo,
# an .html readme, an .mp4 preview), and those must not push a real texture
# pack off the texture route.
_TEXTURE_MOD_GAME_CONTENT_EXTS = frozenset({
    ".pabgb", ".pabgh", ".staticinfobody", ".staticinfoheader",
    ".wem", ".bnk", ".pasound",
    ".padxil", ".material", ".technique", ".mi", ".pami", ".pam", ".pamlod",
    ".pampg", ".meshinfo", ".prefab", ".prefabdata_xml", ".spline",
    ".spline2d", ".ies", ".impostor",
    ".paa", ".paa_metabin", ".paac", ".paatt", ".hkx", ".motionblending",
    ".pae", ".paseq", ".paseqc", ".pastage", ".paproj", ".palevel",
    ".levelinfo", ".road", ".roadsector", ".roadidx", ".paschedule",
    ".paschedulepath", ".binarygimmick", ".pat", ".pbd", ".uianiminit",
    ".xml", ".pac", ".pac_xml", ".app_xml", ".css", ".thtml", ".dat",
    ".binarystring", ".paloc", ".pappt", ".pathc", ".papgt", ".paver",
    ".patch", ".merge", ".json", ".entr",
    # Script mods go through the script importer, never the texture route.
    ".bat", ".cmd", ".ps1", ".py", ".exe",
})
# Non-content metadata / OS housekeeping filenames permitted in pure texture
# mods (case-insensitive). Arbitrary .json files are deliberately excluded so
# Format 3 / byte-patch / XML-patch JSONs are never silently dropped.
_TEXTURE_MOD_ALLOWED_METADATA_NAMES = frozenset({
    "mod.json", "manifest.json", "modinfo.json",
    "readme", "license", "changelog", "credits",
    ".ds_store", "thumbs.db", "desktop.ini",
})


def detect_texture_mod(path: Path) -> dict | None:
    """Check if path contains a pure DDS texture mod.

    A texture mod is a folder containing .dds files, no .paz/.pamt archives,
    no non-texture game files (meshes, prefabs, physics, XML/CSS/HTML/patch
    files, data tables, audio, or JSON patches), and not a multi-variant
    loose-file bundle. Returns metadata dict if pure texture mod, None
    otherwise.

    Args:
        path: directory to check (extracted zip or dropped folder)
    """
    if not path.is_dir():
        return None

    all_files = [
        f for f in path.rglob("*")
        if f.is_file() and "_asi_staging" not in f.parts
    ]
    dds_files = [f for f in all_files if f.suffix.lower() == ".dds"]
    if not dds_files:
        return None

    # Exclude if this contains PAZ/PAMT files (that's a PAZ mod, not texture)
    # OR any non-texture game content (mixed mesh/prefab/physics/XML/patch/
    # table mod — packing only the .dds files would silently drop the rest).
    for f in all_files:
        ext = f.suffix.lower()
        name = f.name.lower()
        if ext in (".paz", ".pamt"):
            return None
        if ext in _TEXTURE_MOD_ALLOWED_SIDECAR_EXTS:
            continue
        if name in _TEXTURE_MOD_ALLOWED_METADATA_NAMES:
            continue
        if ext not in _TEXTURE_MOD_GAME_CONTENT_EXTS:
            from cdumm.engine.crimson_browser_handler import (
                _is_partial_patch_file,
            )
            if not _is_partial_patch_file(f):
                continue
        logger.info(
            "Texture mod detector declined %s: contains non-texture game "
            "file %s (mixed mod)",
            path.name,
            f.name,
        )
        return None

    # Exclude multi-variant loose-file bundles (e.g. [01] Light/files/0009/ +
    # [02] Dark/files/0009/) so the texture path never squashes multiple
    # variants into a single mod.
    from cdumm.engine.import_handler import (
        _find_loose_file_candidates,
        _is_game_vfs_folder,
    )
    loose_candidates = _find_loose_file_candidates(path, max_depth=5)
    if len(loose_candidates) > 1:
        logger.info(
            "Texture mod detector declined %s: contains %d loose-file "
            "variants (picker needed)",
            path.name,
            len(loose_candidates),
        )
        return None

    # Find the DDS root: the common parent of all DDS files
    # For mods like "textures/armor/plate.dds", the root is the folder
    # For mods with a subfolder like "MyMod/textures/armor/plate.dds",
    # find the deepest common prefix
    dds_root = path
    # Check if all DDS files are under a single subfolder
    parents = set()
    for f in dds_files:
        rel = f.relative_to(path)
        if len(rel.parts) > 1:
            parents.add(rel.parts[0])

    if len(parents) == 1:
        candidate = path / parents.pop()
        # Check if this subfolder contains all the DDS files
        if all(f.is_relative_to(candidate) for f in dds_files):
            # Check if this looks like a mod wrapper (single subfolder with all content)
            # But only use it as root if the subfolder isn't part of the game path:
            # in ui/texture/a.dds the ui/ folder is, and stripping it would
            # register texture/a.dds, which the game never loads. A folder that
            # only shares a game folder's name (UI/ui/...) is still a wrapper.
            sub_dds = [
                f for f in dds_files if f.is_relative_to(candidate)
            ]
            if (len(sub_dds) == len(dds_files)
                    and not _is_game_vfs_folder(
                        candidate.name,
                        [f.relative_to(candidate).as_posix() for f in sub_dds])):
                dds_root = candidate

    return {
        "dds_root": dds_root,
        "dds_files": dds_files,
        "dds_count": len(dds_files),
        "name": path.name,
    }


def build_texture_overlay(
    dds_entries: list[tuple[str, Path]],
    game_dir: Path,
    work_dir: Path,
    config: "Config | None" = None,
) -> tuple[str, int] | None:
    """Build a full PAZ + PAMT + PATHC overlay for new DDS textures.

    Thin DDS-only wrapper over :func:`build_new_files_overlay`, kept for
    the pure-texture import path and existing callers.

    Args:
        dds_entries: list of ``(virtual_path, source_file)`` tuples.
            ``virtual_path`` is the full VFS path without leading slash
            (e.g. ``ui/texture/image/customizeimage/foo.dds``).
        game_dir: game installation root.
        work_dir: output directory — PAZ/PAMT + meta/0.pathc are written
            here. If ``meta/0.pathc`` already exists in ``work_dir``
            (e.g. another stage wrote it), its content is read first so
            additions stack.

    Returns:
        ``(target_paz_dir, registered_count)`` or ``None`` on failure.
        Raises :class:`TruncatedTextureError` like
        :func:`build_new_files_overlay`.
    """
    if not dds_entries:
        return None
    result = build_new_files_overlay(
        [(vp, src, {}) for vp, src in dds_entries], game_dir, work_dir,
        config=config)
    if result is None:
        return None
    target_dir, _packed, registered = result
    return target_dir, registered


def build_new_files_overlay(
    new_entries: list[tuple[str, Path, dict]],
    game_dir: Path,
    work_dir: Path,
    config: "Config | None" = None,
) -> tuple[str, int, int] | None:
    """Pack files that have NO vanilla PAMT entry into ONE overlay group.

    Shared helper for the pure-texture import path (folder of loose DDS
    files) and the Crimson Browser path (mixed mod whose known files
    were repacked into their vanilla PAZ dirs but which also ships new
    files: preview DDSes, new prefabs, meshes, model properties).

    Everything goes into a single ``build_overlay`` call because
    ``_next_paz_directory(game_dir)`` returns the same number on every
    call (it reads the game dir, not ``work_dir``): two calls would
    write two groups to the same directory and the second would
    overwrite the first.

    1. Allocate a fresh numbered PAMT directory (0036+).
    2. DDS: ``compression_type=1`` (JMM partial payload) and registered
       in ``work_dir/meta/0.pathc`` with the m-values + last4 the overlay
       PAZ actually carries, so the texture loader's cross-checks pass.
    3. Non-DDS: compression/encryption from the per-entry ``options``
       dict (the caller derives them from the vanilla convention of the
       file's own numbered dir); without options, raw below 4096 bytes
       and LZ4 above, unencrypted.

    Args:
        new_entries: list of ``(virtual_path, source_file, options)``.
            ``options`` may carry ``compression_type`` (0 or 2 for
            non-DDS), ``encrypted`` (bool) and ``pamt_dir`` (the vanilla
            dir the file belongs to, used for folder-path lookups).
        game_dir: game installation root.
        work_dir: output directory.

    Returns:
        ``(target_paz_dir, files_packed, dds_registered)`` or ``None``
        on failure.

    Raises:
        TruncatedTextureError: a DDS is shorter than its header describes
            (nothing is written).
    """
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.archive.pathc_handler import update_entry
    from cdumm.engine.import_handler import _next_paz_directory

    if not new_entries:
        return None

    target_dir = _next_paz_directory(game_dir)
    entries: list[tuple[bytes, dict]] = []
    # Two indexes keep PATHC registration path-accurate even when two
    # DDS files in the overlay share the same basename (a real thing in
    # texture packs — e.g. two /foo/normal.dds and /bar/normal.dds).
    entry_paths_by_filename: dict[str, list[str]] = {}
    dds_content_by_entry_path: dict[str, bytes] = {}
    seen_paths: set[str] = set()
    truncated: list[str] = []

    for virtual_path, source_file, options in sorted(
            new_entries, key=lambda t: (t[0], str(t[1]))):
        entry_path = virtual_path.lstrip("/")
        if entry_path.lower() in seen_paths:
            logger.warning("New-file overlay: duplicate path %s — keeping "
                           "the first copy", entry_path)
            continue
        try:
            content = source_file.read_bytes()
        except Exception as e:
            logger.warning("New-file overlay: cannot read %s: %s",
                           source_file, e)
            continue
        if entry_path.lower().endswith(".dds"):
            # Validate DDS magic — a file named *.dds without the magic
            # is garbage and would waste a PAZ slot while PATHC skips it.
            if not content.startswith(b"DDS "):
                logger.warning(
                    "Texture overlay: %s is not a valid DDS file "
                    "(missing 'DDS ' magic) — skipping", source_file)
                continue
            # A DDS shorter than its header describes would be packed with
            # a first mip (and PATHC sizes) the bytes do not hold. Refuse
            # the whole import below rather than drop it quietly.
            short = _truncated_dds_reason(content)
            if short:
                logger.error("Texture overlay: %s is a %s", source_file,
                             short)
                truncated.append(f"{entry_path}: {short}")
                continue
            meta = {
                "entry_path": entry_path,
                "pamt_dir": target_dir,
                "compression_type": 1,
            }
            filename = entry_path.rsplit("/", 1)[-1].lower()
            entry_paths_by_filename.setdefault(filename, []).append(entry_path)
            dds_content_by_entry_path[entry_path] = content
        else:
            comp = options.get("compression_type")
            if comp not in (0, 2):
                # Type 1 is the DDS partial-payload layout in
                # build_overlay; never hand it a non-DDS file.
                comp = 0 if len(content) < 4096 else 2
            meta = {
                "entry_path": entry_path,
                "pamt_dir": options.get("pamt_dir") or target_dir,
                "compression_type": comp,
            }
            if options.get("encrypted"):
                meta["encrypted"] = True
        seen_paths.add(entry_path.lower())
        entries.append((content, meta))

    if truncated:
        raise TruncatedTextureError(truncated)
    if not entries:
        logger.error("New-file overlay: no valid inputs")
        return None

    pathc = None
    pathc_src = None
    staged_pathc = work_dir / "meta" / "0.pathc"
    vanilla_backup = get_cdmods_root(config, game_dir) / "vanilla" / "meta" / "0.pathc"
    game_pathc = game_dir / "meta" / "0.pathc"
    # Always pass the vanilla/game PATHC to build_overlay for last4 lookup,
    # never the staged one (which may already contain this mod's entries).
    lookup_pathc = vanilla_backup if vanilla_backup.exists() else game_pathc
    if dds_content_by_entry_path:
        # Prefer an already-staged copy in work_dir so additions stack.
        if staged_pathc.exists():
            pathc_src = staged_pathc
        elif vanilla_backup.exists():
            pathc_src = vanilla_backup
        elif game_pathc.exists():
            pathc_src = game_pathc
        else:
            logger.error("Texture overlay: meta/0.pathc not found")
            return None
        try:
            pathc = read_pathc(pathc_src)
        except Exception as e:
            logger.error("Failed to parse PATHC: %s", e)
            return None

    # ── Build PAZ + PAMT via overlay_builder (ONE call, ONE group) ──
    try:
        paz_bytes, pamt_bytes, overlay_entries = build_overlay(
            entries, game_dir=game_dir, vanilla_pathc_path=lookup_pathc,
        )
    except Exception as e:
        logger.error("build_overlay failed for new-file overlay: %s", e,
                     exc_info=True)
        return None

    out_paz_dir = work_dir / target_dir
    out_paz_dir.mkdir(parents=True, exist_ok=True)
    (out_paz_dir / "0.paz").write_bytes(paz_bytes)
    (out_paz_dir / "0.pamt").write_bytes(pamt_bytes)
    logger.info(
        "New-file overlay: %d entries (%d DDS), PAZ=%d bytes, PAMT=%d "
        "bytes written to %s/", len(entries), len(dds_content_by_entry_path),
        len(paz_bytes), len(pamt_bytes), target_dir)

    if pathc is None:
        return target_dir, len(entries), 0

    # ── Register each DDS in PATHC with m-values + last4 from the
    # overlay PAZ we just built, matched back by FULL virtual path. ──
    added_count = 0
    for oe in overlay_entries:
        oe_full = (
            f"{oe.dir_path}/{oe.filename}" if oe.dir_path else oe.filename
        ).lstrip("/")
        if oe_full in dds_content_by_entry_path:
            entry_path = oe_full
        else:
            candidates = entry_paths_by_filename.get(oe.filename.lower(), [])
            if len(candidates) == 0:
                continue  # non-DDS entry or auto-included .pabgh sibling
            if len(candidates) > 1:
                logger.warning(
                    "PATHC register: ambiguous basename %s — overlay entry "
                    "matched to %s; %d other candidates skipped",
                    oe.filename, candidates[0], len(candidates) - 1)
            entry_path = candidates[0]
        content = dds_content_by_entry_path.get(entry_path, b"")
        if not content.startswith(b"DDS "):
            continue

        from cdumm.archive.pathc_handler import create_dds_record_from_bytes
        record_size = pathc.header.dds_record_size
        try:
            dds_rec = create_dds_record_from_bytes(content, record_size, entry_path)
        except ValueError as e:
            logger.warning("PATHC register: skipping invalid DDS %s: %s", entry_path, e)
            continue

        try:
            dds_idx = pathc.dds_records.index(dds_rec)
        except ValueError:
            pathc.dds_records.append(dds_rec)
            dds_idx = len(pathc.dds_records) - 1

        m_values = oe.dds_m_values or (0, 0, 0, 0)
        vpath = "/" + entry_path
        update_entry(pathc, vpath, dds_idx, m_values)
        added_count += 1
        logger.debug(
            "PATHC register: %s -> dds_idx=%d, m=%s, last4=%#x",
            vpath, dds_idx, m_values, oe.dds_last4)

    if added_count == 0:
        logger.error(
            "Texture overlay: PAZ/PAMT written but zero DDS entries "
            "registered in PATHC — rejecting as broken")
        return None

    try:
        modified_bytes = serialize_pathc(pathc)
    except Exception as e:
        logger.error("Failed to serialize PATHC: %s", e)
        return None

    staged_pathc.parent.mkdir(parents=True, exist_ok=True)
    staged_pathc.write_bytes(modified_bytes)

    logger.info(
        "Texture overlay: registered %d DDS entries in PATHC (%d -> %d bytes)",
        added_count, pathc_src.stat().st_size, len(modified_bytes))

    return target_dir, len(entries), added_count


def convert_texture_mod(
    mod_info: dict, game_dir: Path, work_dir: Path
) -> Path | None:
    """Convert a texture mod (pure DDS folder) to a PAZ + PAMT + PATHC overlay.

    Thin adapter over :func:`build_texture_overlay` that walks the
    mod_info dict produced by :func:`detect_texture_mod` and hands each
    DDS's ``(virtual_path, source_file)`` to the shared helper. Raises
    :class:`TruncatedTextureError` when a texture is shorter than its
    header describes; the importers turn that into the mod's error.
    """
    # The overlay stacks on a meta/0.pathc already in work_dir, and the
    # importer stores everything in work_dir as this mod's output, so a
    # folder holding an earlier conversion would register that mod's
    # textures as this one's. Refuse rather than delete: work_dir comes
    # from the caller.
    if work_dir.is_dir() and any(work_dir.iterdir()):
        logger.error("Texture mod: work dir %s is not empty; refusing to "
                     "convert into it", work_dir)
        return None

    dds_root = mod_info["dds_root"]
    dds_files = mod_info["dds_files"]

    dds_entries: list[tuple[str, Path]] = []
    for dds_file in sorted(dds_files):
        rel = dds_file.relative_to(dds_root)
        parts = rel.parts
        # Strip any leading wrapper + 4-digit PAZ dir prefix (e.g.
        # "0012/ui/texture/icon/foo.dds" or "files/0009/character/...")
        # so PATHC and the runtime manifest get the real VFS path.
        for idx, part in enumerate(parts[:-1]):
            if len(part) == 4 and part.isdigit():
                parts = parts[idx + 1:]
                break
        dds_entries.append(("/".join(parts), dds_file))

    result = build_texture_overlay(dds_entries, game_dir, work_dir)
    if result is None:
        return None
    return work_dir
