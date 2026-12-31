"""Crimson Browser mod format handler.

Detects mods in the Crimson Browser format (manifest.json + loose files)
and converts them to standard PAZ modifications that CDUMM can import.

Crimson Browser format:
    manifest.json  -> {"format": "crimson_browser_mod_v1", "id": "...", "files_dir": "files"}
    files/NNNN/path/to/file.css  -> loose file to repack into PAZ

The handler:
1. Reads manifest.json to find the files directory
2. Maps each loose file to its PAMT entry (determines PAZ location, compression, encryption)
3. Copies the vanilla PAZ, repacks each file into the copy
4. Returns the modified PAZ directory for standard CDUMM delta import
"""

import logging
import re
import shutil
import sys
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import struct

from cdumm.archive.paz_parse import parse_pamt, PazEntry
from cdumm.archive.same_name import (
    left_out_at_import, places_text, same_name_entries, settle_path,
)
from cdumm.archive.paz_repack import repack_entry_bytes, _save_timestamps
from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.engine.game_source import backup_file

if TYPE_CHECKING:
    from cdumm.storage.config import Config

logger = logging.getLogger(__name__)


def _rglob_follow(root: Path, pattern: str = "*"):
    """``root.rglob(pattern)`` that recurses into symlinked directories
    on every supported Python version.

    Python 3.13 changed ``Path.rglob`` to default ``recurse_symlinks=
    False`` — it no longer descends into symlinked subdirectories. The
    frozen Windows build (and the pre-3.13 behaviour this module was
    written against) DID follow them. On a native Linux run under
    Python 3.13+, any mod file that lives behind a symlinked directory
    is silently skipped: ``has_files`` reads False, no PAZ is built,
    and the mod imports as a stray PATHC instead. Reported by RoGreat
    on a Nix-packaged build (PR #123), where symlinked paths are
    pervasive.

    Restoring the follow-symlinks behaviour is safe here because every
    caller that reads file contents re-checks ``f.resolve()`` stays
    within the mod's files_dir before reading (the symlink-escape
    guard), so a malicious symlink pointing outside the tree is still
    refused — it just no longer takes legitimate files down with it.
    """
    if sys.version_info >= (3, 13):
        return root.rglob(pattern, recurse_symlinks=True)
    return root.rglob(pattern)


def fix_xml_format(
    data: bytes,
    vanilla_reference: bytes | None = None,
) -> bytes:
    """Conform modded XML bytes to the vanilla file's shape.

    Without a vanilla reference, returns data unchanged. Earlier
    revisions of this function unconditionally added a UTF-8 BOM,
    stripped the ``<?xml ...?>`` declaration, and forced CRLF line
    endings, on the premise that "the game requires UTF-8 BOM, no
    XML declaration, CRLF line endings." That premise was wrong:
    vanilla XMLs in Crimson Desert 1.05.x are inconsistent — some
    have a UTF-8 BOM (e.g. renderpassraytracing.xml), some do not
    (e.g. largescaleplacementinfo.xml has no BOM and uses mixed
    line endings). Forcing every modded XML into a single shape
    corrupted files that vanilla didn't actually want shaped that
    way. Bug confirmed 2026-05-08 with Enhanced Internal Graphics
    V2.8 (Nexus 651): launching the game with the mod applied
    crashed before the title screen because CDUMM had added a BOM
    to ``largescaleplacementinfo.xml`` which the engine's parser
    rejected. Other mod managers (DMM, JMM) ship the mod author's
    bytes verbatim and the same mod loads.

    With a vanilla reference, the function makes only minimal,
    targeted adjustments to match vanilla:

      * BOM presence: add or strip so modded matches vanilla.
      * XML declaration presence: strip ``<?xml ...?>`` if vanilla
        has none. Do NOT add one if vanilla has one but mod doesn't,
        because no Crimson Desert vanilla XML observed so far ships
        a declaration; the strip-only direction is the documented
        engine expectation.

    Line endings are NEVER normalized — the mod author's bytes are
    preserved. Vanilla itself uses mixed line endings in some
    files, so a uniform CRLF (or LF) rewrite would diverge from
    vanilla on those files.
    """
    # A UTF-16 file says so in its first bytes; a UTF-8 BOM before them
    # breaks it.
    if vanilla_reference is None or data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data

    vanilla_has_bom = vanilla_reference.startswith(b'\xef\xbb\xbf')
    vanilla_body = (
        vanilla_reference[3:] if vanilla_has_bom else vanilla_reference)
    vanilla_has_decl = vanilla_body.lstrip().startswith(b'<?xml')

    fixed = data

    # Match BOM presence to vanilla.
    has_bom = fixed.startswith(b'\xef\xbb\xbf')
    if vanilla_has_bom and not has_bom:
        fixed = b'\xef\xbb\xbf' + fixed
    elif not vanilla_has_bom and has_bom:
        fixed = fixed[3:]

    # Strip XML declaration only if vanilla has none.
    if not vanilla_has_decl:
        if fixed.startswith(b'\xef\xbb\xbf'):
            bom_prefix = b'\xef\xbb\xbf'
            tail = fixed[3:]
        else:
            bom_prefix = b''
            tail = fixed
        if tail.lstrip().startswith(b'<?xml'):
            nl = tail.find(b'\n')
            if nl >= 0:
                tail = tail[nl + 1:]
            fixed = bom_prefix + tail

    return fixed


def _is_format3_patch(path: Path) -> bool:
    """True for a NattKh Format 3 (field names + intents) JSON."""
    try:
        from cdumm.engine.json_patch_handler import is_natt_format_3
        return bool(is_natt_format_3(path))
    except Exception:                                  # noqa: BLE001
        return False


def _uncompressed_entry_is_encrypted_text(paz_src: Path, entry) -> bool:
    """Whether an uncompressed PAZ entry holds ChaCha20-encrypted text.

    GitHub #199: CD 1.10 stores the technique/*.material files
    uncompressed but encrypted, and ``.material`` is not in the
    encrypted-extension heuristic, so the repack stored mod plaintext
    where the game expects cipher bytes and the materials silently
    failed to load. An uncompressed slot is treated as encrypted text
    when its raw bytes do NOT start like text (UTF-8 BOM or '<') but
    their ChaCha20 decryption DOES. Errors return False so the caller
    keeps the old behaviour.
    """
    text_sig = (b"\xef\xbb\xbf", b"<")
    try:
        with open(paz_src, "rb") as probe_f:
            probe_f.seek(entry.offset)
            probe_raw = probe_f.read(entry.comp_size)
        if not probe_raw or probe_raw.startswith(text_sig):
            return False
        from cdumm.archive.paz_crypto import decrypt
        bname = entry.path.rsplit("/", 1)[-1]
        return decrypt(probe_raw, bname).startswith(text_sig)
    except Exception as e:
        logger.debug(
            "Uncompressed-encryption probe failed for %s: %s",
            entry.path, e)
        return False


def detect_crimson_browser(path: Path) -> dict | None:
    """Check if path contains a Crimson Browser format mod.

    Args:
        path: directory to check (extracted zip or dropped folder)

    Returns:
        Parsed manifest dict if CB format, None otherwise.
    """
    # Search up to 3 levels deep for manifest.json or modinfo.json
    # (handles double-nested folders from zip extraction artifacts)
    candidates = []
    for name in ("manifest.json", "modinfo.json"):
        candidates.append(path / name)
        candidates.extend(path.glob(f"*/{name}"))
        candidates.extend(path.glob(f"*/*/{name}"))

    from cdumm.engine.json_repair import load_json_tolerant
    from cdumm.engine.mod_json import plain_details

    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            manifest = load_json_tolerant(candidate)
            if isinstance(manifest, dict):
                manifest = plain_details(manifest)
                if not isinstance(manifest.get("files_dir", ""), str):
                    del manifest["files_dir"]       # the usual one
                if not isinstance(manifest.get("patches_dir", ""), str):
                    del manifest["patches_dir"]
                fmt = str(manifest.get("format") or "")
                # Accept crimson_browser_mod_v1 and crimson_sharp_mod_v1
                if fmt.startswith("crimson_browser_mod") or fmt.startswith("crimson_sharp_mod"):
                    manifest["_manifest_path"] = candidate
                    manifest["_base_dir"] = candidate.parent
                    return manifest
                # Accept manifest.json or modinfo.json with a files_dir
                # pointing to an existing directory (community CB mods
                # often omit the format field)
                files_dir_name = manifest.get("files_dir", "files")
                files_dir = candidate.parent / files_dir_name
                if files_dir.exists() and files_dir.is_dir() and any(_rglob_follow(files_dir)):
                    manifest.setdefault("files_dir", files_dir_name)
                    manifest["_manifest_path"] = candidate
                    manifest["_base_dir"] = candidate.parent
                    return manifest
        except Exception:
            continue
    return None


def _is_partial_patch_file(path: Path) -> bool:
    """Return True if ``path`` is an XML / CSS / HTML partial-patch or merge file.

    Partial patches (``*.xml.patch``, ``*.xml.merge``, ``*.json.patch``,
    ``*.json.merge``, ``*.css.patch``, ``*.css.merge``, ``*.html.patch``,
    ``*.html.merge``, plus content-sniffed ``<xml-patch>`` / ``<xml-merge>``
    and JSON ``{"operations": [...]}`` files) are NOT full replacement assets
    and have no PAMT slot of their own. Packing them into an overlay PAZ
    writes a dead ``*.patch`` file the game never reads; skipping them here
    leaves them to ``_register_partial_patches_into_result`` in the importer
    so ``ApplyWorker`` applies them cleanly to the vanilla target.
    """
    from cdumm.engine.xml_patch_handler import detect_patch_file as detect_xml
    from cdumm.engine.css_patch_handler import detect_patch_file as detect_css
    from cdumm.engine.html_patch_handler import detect_patch_file as detect_html

    return bool(detect_xml(path) or detect_css(path) or detect_html(path))


def convert_to_paz_mod(
    manifest: dict,
    game_dir: Path,
    work_dir: Path,
    config: "Config | None" = None,
    trust_symlinks: bool = False,
) -> Path | None:
    """Convert a Crimson Browser mod to a standard PAZ mod directory.

    Sets ``manifest["_left_out"]`` to the files it found no place for in
    the game (their paths on disk), for the importer to name, and
    ``manifest["_same_name"]`` to what else the importer has to say.

    Copies vanilla PAZ files, repacks each loose file into the copy,
    and returns the work_dir containing the modified PAZ/PAMT files
    ready for standard CDUMM delta import.

    Args:
        manifest: parsed manifest dict (from detect_crimson_browser)
        game_dir: path to game installation root
        work_dir: temporary directory for output
        config: optional Config (currently unused by this function)
        trust_symlinks: if True, files whose ``.resolve()`` lands
            outside ``files_dir`` are READ (following the symlink to
            its target) instead of skipped. Set this only when the
            caller knows the mod came from a user-selected local
            folder (the user chose the directory and could equally
            point CDUMM at the symlink targets themselves) — never
            for archive extractions, where a malicious zip could ship
            symlinks pointing at arbitrary files on disk.

            Default False keeps the Round 10 symlink-escape guard
            active, so zip/7z extractions stay protected. Folder
            imports (``import_from_folder``) opt in by passing True.
            Reported by RoGreat on a Nix-packaged build (PR #123):
            his mod's individual .dds/.css files are symlinks into
            the Nix store, which made the previous unconditional
            guard skip them and force the import down the standalone
            texture-overlay fallback path.

    Returns:
        Path to directory containing modified PAZ files, or None on failure.

    Raises:
        TruncatedTextureError: a texture the mod ships (new, or replacing a
            game texture) is shorter than its DDS header describes. Not a
            ``None``: the importers answer ``None`` by trying the next mod
            format, which imported whatever else the mod held.
    """
    # The importer stores everything in work_dir as this mod's output,
    # and the code below reuses a 0.pamt it finds there, so a folder
    # holding an earlier conversion would hand that mod's changes to
    # this one. Refuse rather than delete: work_dir comes from the
    # caller.
    if work_dir.is_dir() and any(work_dir.iterdir()):
        logger.error("CB mod: work dir %s is not empty; refusing to "
                     "convert into it", work_dir)
        return None

    base_dir = manifest["_base_dir"]
    files_dir_name = manifest.get("files_dir", "files")
    files_dir = base_dir / files_dir_name

    # crimson_sharp_mod_v1 may have patches_dir with JSON byte patches
    patches_dir_name = manifest.get("patches_dir")
    patches_dir = base_dir / patches_dir_name if patches_dir_name else None

    has_files = files_dir.exists() and any(_rglob_follow(files_dir))
    has_patches = patches_dir and patches_dir.exists() and any(_rglob_follow(patches_dir, "*.json"))

    if not has_files and not has_patches:
        logger.error("CB mod: no files_dir or patches_dir found in %s", base_dir)
        return None

    from cdumm.engine.json_patch_handler import (
        ModJsons,
        convert_json_patch_to_paz,
        place_of,
    )
    from cdumm.engine.mod_json import NotAMod
    _SKIP_FILES = {"mod.json", "manifest.json", "modinfo.json"}
    # Handle patches_dir: read JSON patches and process via json_patch_handler
    patches_succeeded = 0
    # What they changed so far: two can change the same game file
    made = ModJsons()
    if has_patches:
        from cdumm.engine.json_repair import load_json_tolerant
        # In the order of their names, the same on every computer
        for patch_file in sorted(
                _rglob_follow(patches_dir, "*.json"),
                key=lambda p: p.relative_to(patches_dir).as_posix().lower()):
            why = None
            try:
                patch_data = load_json_tolerant(patch_file)
                # Ensure it has the expected structure
                if "patches" not in patch_data and "game_file" in patch_data:
                    # Single-file patch — wrap it
                    patch_data = {"patches": [patch_data]}
                if "patches" in patch_data:
                    # For the messages, which name the mod
                    patch_data["name"] = (
                        patch_data.get("name") or manifest.get("name")
                        or manifest.get("id") or base_dir.name)
                    writes = made.writes
                    made.lost = []
                    result = convert_json_patch_to_paz(
                        patch_data, game_dir, work_dir, config, made=made)
                    if result is None:
                        why = ("a game file it changes wasn't found or "
                               "couldn't be packed")
                    else:
                        why = "; ".join(dict.fromkeys(made.lost))
                        if made.writes > writes:
                            patches_succeeded += 1
                            logger.info("Sharp mod: applied patches from %s", patch_file.name)
                elif not (patch_file.name.lower() in _SKIP_FILES
                          # One of the loose files, which come below
                          or files_dir in patch_file.parents
                          or _is_format3_patch(patch_file)
                          or _is_partial_patch_file(patch_file)):
                    why = "it holds no byte patches CDUMM can read"
            except Exception as e:                      # noqa: BLE001
                # Others are Python's words for a file of a wrong shape
                why = (str(e) if type(e) in (ValueError, RuntimeError, NotAMod)
                       or isinstance(e, OSError)
                       else "it is damaged or no patch CDUMM can read")
                logger.debug("%s: %r", patch_file.name, e)
            if why:
                logger.warning("Sharp mod: failed to apply patch %s: %s",
                               patch_file.name, why)
                manifest.setdefault("_same_name", []).append(
                    f"{patch_file.relative_to(base_dir).as_posix()} was not "
                    f"installed, or only in part: {why}")

    if not has_files:
        # Patches-only mod. Earlier this checked `any(work_dir.iterdir())`
        # which would treat partial leftovers from a failed
        # convert_json_patch_to_paz call as success. Track explicit
        # success counts instead — only return work_dir when at least
        # one patch actually produced output. Round 10 audit catch.
        if patches_succeeded > 0:
            return work_dir
        return None

    # Collect all loose files, grouped by PAZ directory number
    # Structure: files/NNNN/path/to/file.ext -> maps to directory NNNN
    files_by_dir: dict[str, list[tuple[str, Path]]] = {}

    # Files without numbered directory prefix need PAMT lookup
    unresolved: list[tuple[str, Path]] = []

    files_dir_resolved = files_dir.resolve()
    deferred_patch_count = 0
    # The mod's own archives and indexes: folder -> (number, file names)
    archives: dict[Path, tuple[str, set[str]]] = {}
    for f in _rglob_follow(files_dir):
        if not f.is_file() or f.name.lower() in _SKIP_FILES:
            continue
        # A Format 3 data patch is not a loose game file and has no PAZ
        # slot to resolve to. The importer picks these up itself after
        # the overlay is converted (_import_bundled_format3); resolving
        # them here only produced a "could not resolve" warning and lost
        # the file. GitHub #414.
        if f.suffix.lower() == ".json" and _is_format3_patch(f):
            deferred_patch_count += 1
            logger.debug("CB import: %s is a Format 3 patch; left to the "
                         "importer", f.name)
            continue
        if _is_partial_patch_file(f):
            deferred_patch_count += 1
            logger.debug(
                "CB import: %s is a partial patch/merge file; left to the "
                "importer",
                f.name,
            )
            continue
        # Symlink / junction safety: _rglob_follow descends into
        # symlinked directories (see its docstring re: the Python 3.13
        # rglob default change), so a malicious mod ZIP with a symlink
        # under files/ pointing outside the extracted dir could expose
        # arbitrary filesystem content via subsequent read_bytes().
        # Resolve and confirm the file stays within files_dir before
        # trusting it. Round 10 audit catch.
        #
        # ``trust_symlinks=True`` (folder imports only) skips this
        # check: the user picked a local directory, so a symlinked
        # file inside it pointing elsewhere on their filesystem is
        # a legitimate reference (RoGreat's Nix-packaged mods do
        # exactly this — individual .dds files are symlinks into the
        # Nix store). PR #123.
        if not trust_symlinks:
            try:
                f_resolved = f.resolve()
                f_resolved.relative_to(files_dir_resolved)
            except (ValueError, OSError):
                logger.warning(
                    "CB import: skipping %s (resolves outside files_dir, "
                    "possible symlink escape)", f)
                continue
        rel = f.relative_to(files_dir)
        parts = rel.parts
        # The numbered dir may sit below a wrapper folder the author
        # added (Character Creator ships
        # "Character Creator Enhanced/0009/character/..."). Strip
        # everything before the first 4-digit part; without this the
        # whole wrapper path went to basename lookup, new files were
        # dropped and new DDSes were packed under the wrapper path.
        num_idx = _numbered_dir_index(parts)
        if num_idx is not None:
            dir_num = parts[num_idx]
            inner_path = "/".join(parts[num_idx + 1:])
            # A packed archive or its index is no file of the game's: put
            # in as one, the game got a file called 0.pamt.
            if _ARCHIVE_FILE_RE.fullmatch(inner_path):
                logger.warning("CB import: %s/%s is an archive file, not a "
                               "loose game file; left out",
                               dir_num, inner_path)
                archives.setdefault(f.parent, (dir_num, set()))[1].add(
                    inner_path.lower())
                continue
            files_by_dir.setdefault(dir_num, []).append((inner_path, f))
        else:
            # No numbered dir — use full relative path for PAMT lookup
            inner_path = "/".join(parts)
            unresolved.append((inner_path, f))

    # A pack in a folder of its own is the mod: the importer installs it and
    # names the loose files beside it. Converting only those would lose it.
    for dir_num, names in archives.values():
        if ("0.pamt" in names and any(n.endswith(".paz") for n in names)
                and not _is_game_folder(dir_num, game_dir)):
            logger.info("CB mod: ships its own pack in %s; left to the "
                        "importer", dir_num)
            return None

    # GH #28 — CrimsonForge-generated mods (mesh_loose_mod format) put
    # textures under a sibling directory (e.g. ``Tex/Character/texture/
    # *.dds``) rather than inside files_dir. Pre-v3.1.4 those silently
    # dropped because this handler only walked files_dir. Collect any
    # content in well-known texture-sidecar directories and feed it
    # through the same basename-resolution + leftover-DDS-overlay
    # pipeline that files_dir's unresolved bucket already uses.
    _SIBLING_CONTENT_DIRS = {"tex", "textures", "texture"}
    for sibling in base_dir.iterdir():
        if not sibling.is_dir():
            continue
        if sibling == files_dir:
            continue
        if patches_dir and sibling == patches_dir:
            continue
        if sibling.name.lower() not in _SIBLING_CONTENT_DIRS:
            continue
        for f in _rglob_follow(sibling):
            if not f.is_file() or f.name.lower() in _SKIP_FILES:
                continue
            if _is_partial_patch_file(f):
                logger.debug(
                    "CB import: sibling %s is a partial patch/merge file; "
                    "left to the importer",
                    f.name,
                )
                continue
            rel = f.relative_to(sibling)
            inner_path = "/".join(rel.parts)
            unresolved.append((inner_path, f))

    unresolved += _into_game_folders(files_by_dir, game_dir)

    # Resolve unresolved files by searching PAMTs for matching filenames.
    # Anything still unresolved after basename-lookup that's a .dds file is
    # a NEW texture the mod is introducing — we'll build a texture overlay
    # for those below (PAZ + PAMT + PATHC registration).
    leftover_dds: list[tuple[str, Path]] = []
    manifest["_left_out"] = []
    # Files inside a numbered dir with no PAMT entry there are NEW files
    # (new prefabs / meshes / model properties / preview DDSes). They are
    # packed, together with leftover_dds, into ONE overlay group below:
    # (virtual_path, source_file, options for build_new_files_overlay).
    new_files: list[tuple[str, Path, dict]] = []
    # A numbered folder the game doesn't have (files/0036/...) says nothing
    # about where its files go: their paths do. One such folder used to stop
    # the whole conversion, the mod's other folders included.
    unnumbered: list[tuple[str, Path]] = []
    for dir_num in list(files_by_dir):
        name = f"{int(dir_num):04d}/0.pamt"
        if not ((game_dir / name).exists() or (
                get_cdmods_root(config, game_dir) / "vanilla" / name).exists()):
            logger.info("CB mod: the game has no folder %s; its files are "
                        "placed by their paths", dir_num)
            unnumbered.extend(files_by_dir.pop(dir_num))
    unresolved.extend(unnumbered)
    if unresolved:
        dir_map, still_unresolved = _resolve_files_to_directories(unresolved, game_dir)
        for dir_num, file_list in dir_map.items():
            files_by_dir.setdefault(dir_num, []).extend(file_list)
        # <list>__<suffix>.xml adds entries to one of the game's texture
        # lists. The game has no file of that name to match it to, so it is
        # kept as a new file next to its list; Apply merges it in.
        from cdumm.engine.texture_lists import LIST_DIR, TextureLists
        lists = TextureLists(
            game_dir, get_cdmods_root(config, game_dir) / "vanilla")
        for p, src in list(still_unresolved):
            base = lists.base_of(p)
            if base is not None:
                still_unresolved.remove((p, src))
                files_by_dir.setdefault(
                    Path(base.paz_file).parent.name, []).append(
                    (LIST_DIR + p.rsplit("/", 1)[-1], src))
        if unnumbered:
            from cdumm.engine.new_game_files import Homes
            homes = Homes(game_dir, {p.rsplit("/", 1)[-1]
                                     for p, _src in unnumbered})
            ours = {src for _p, src in unnumbered}
            for p, src in list(still_unresolved):
                if src not in ours or p.lower().endswith(".dds"):
                    continue
                home = homes.find(p)
                if not home.why:
                    still_unresolved.remove((p, src))
                    new_files.append(
                        (home.path, src, home.options(src.stat().st_size)))
        leftover_dds = [
            (p, src) for p, src in still_unresolved
            if p.lower().endswith(".dds")
        ]
        manifest["_left_out"] = [
            src for p, src in still_unresolved
            if not p.lower().endswith(".dds")
        ]

    if archives and files_by_dir and not leftover_dds and all(
            _only_for_readers(game_dir, dir_num, [p for p, _src in file_list])
            for dir_num, file_list in files_by_dir.items()):
        logger.info("CB mod: only documents or pictures beside the mod's "
                    "archives; left to the importer")
        return None

    if not files_by_dir and not leftover_dds and not new_files:
        if deferred_patch_count:
            logger.info(
                "CB mod: %s contains %d deferred patch file(s) and no loose "
                "PAZ assets; handing off to importer",
                files_dir,
                deferred_patch_count,
            )
        else:
            logger.error("CB mod: no files found in %s", files_dir)
        # files/ held only deferred patches, but patches_dir's byte patches
        # were already written to work_dir; keep them.
        if patches_succeeded > 0:
            return work_dir
        return None

    logger.info("CB mod '%s': %d files across directories %s",
                manifest.get("id", "unknown"),
                sum(len(v) for v in files_by_dir.values()),
                list(files_by_dir.keys()))

    # Before any PAZ is copied, and for replacements as well as new files:
    # repacking a short replacement pads the slot with zeros, which hides
    # that the end of the texture is missing.
    from cdumm.engine import texture_mod_handler
    texture_mod_handler.refuse_truncated_dds(
        [f for file_list in files_by_dir.values() for f in file_list]
        + leftover_dds)

    # For each directory, parse PAMT, find entries, repack into PAZ copy
    for dir_num, file_list in files_by_dir.items():
        dir_name = f"{int(dir_num):04d}"
        game_paz_dir = game_dir / dir_name

        # Use vanilla PAMT for entry lookup — the current game PAMT may have
        # modified comp_sizes from other mods, which would produce wrong offsets.
        vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla" / dir_name
        vanilla_pamt = vanilla_dir / "0.pamt"
        pamt_path = vanilla_pamt if vanilla_pamt.exists() else game_paz_dir / "0.pamt"
        # Always use game directory for PAZ file paths — vanilla backup may
        # not have all PAZ files (only those that were modified and backed up).
        paz_dir_for_parse = str(game_paz_dir)

        # GitHub #414 (woowoots, Female Kliff Glide Override): the PAMT and
        # the PAZ it describes MUST come from the same build. The snapshot
        # keeps every PAMT but only the PAZ files a mod has touched, so for
        # an untouched dir this pairs the SNAPSHOT's PAMT with the LIVE
        # game PAZ. After a game update without a rescan those are
        # different builds: the PAMT's offsets point into a PAZ that no
        # longer has that layout, the rebuilt archive is internally
        # consistent but describes the wrong bytes, and the entry-level
        # import then reads past the end of the file ("mod read: failed
        # to fill whole buffer") or, worse, diffs 114,476 of 122,563
        # entries as changed for a seven-file mod. The PAMT declares the
        # size of each PAZ it indexes, so the mismatch is detectable
        # before any of that: when the declared size disagrees with the
        # PAZ that will actually be copied, the snapshot PAMT is stale
        # for this dir and the game's own PAMT, which is guaranteed to
        # match the game's own PAZ, is used instead.
        if pamt_path == vanilla_pamt:
            stale = _pamt_disagrees_with_paz_sizes(
                vanilla_pamt, vanilla_dir, game_paz_dir)
            if stale:
                logger.warning(
                    "Vanilla snapshot PAMT for %s is from a different "
                    "build than the PAZ it would be paired with (%s); "
                    "using the game's own PAMT for this dir. Rescan "
                    "Game Files to refresh the snapshot.",
                    dir_name, stale)
                pamt_path = game_paz_dir / "0.pamt"

        if not pamt_path.exists():
            logger.error("CB mod: PAMT not found: %s", pamt_path)
            return None

        # Parse PAMT to find all entries
        entries = parse_pamt(str(pamt_path), paz_dir=paz_dir_for_parse)
        # parse_pamt flattens every path to "<root folder>/<filename>";
        # the game (and a mod's files/NNNN/ tree) use the FULL folder
        # path. Index the full paths too so a mod file matches the exact
        # vanilla entry instead of whichever entry shares its basename.
        full_paths = _pamt_full_paths(pamt_path)
        full_map: dict[str, PazEntry] = {}
        vanilla_folders: set[str] = set()
        if full_paths is not None and len(full_paths) == len(entries):
            for fp, e in zip(full_paths, entries):
                full_map.setdefault(fp.lower(), e)
                if "/" in fp:
                    vanilla_folders.add(fp.rsplit("/", 1)[0].lower())
        elif full_paths is not None:
            logger.warning("CB mod: full-path index for %s has %d paths for "
                           "%d entries; using flattened paths only",
                           dir_name, len(full_paths), len(entries))
        entry_map: dict[str, PazEntry] = {}
        for e in entries:
            # Normalize: strip leading folder prefix for matching
            # PAMT paths look like "ui/xml/gamemain/play/minimaphudview2.css"
            # or "ui/cdcommon_font_eng.css" etc.
            entry_map[e.path.lower()] = e

        # Track which PAZ files need copying
        paz_copies: dict[str, Path] = {}  # paz_file_path -> work_dir copy

        # Also build a basename lookup for fallback matching
        # PAMT flattens paths (e.g., "ui/minimaphudview2.css") while mods
        # may use full filesystem paths ("ui/xml/gamemain/play/minimaphudview2.css")
        basename_map: dict[str, PazEntry] = {}
        # Same basename -> every entry with it, in PAMT order. Used for
        # the "/<inner_path>" suffix match below, which used to scan the
        # whole entry_map per file (654k entries in 0009 x hundreds of
        # new files).
        entries_by_basename: dict[str, list[PazEntry]] = {}
        for e in entries:
            bname = e.path.rsplit("/", 1)[-1].lower()
            entries_by_basename.setdefault(bname, []).append(e)
            # Only use basename if it's unique — ambiguous names skip this fallback
            if bname in basename_map:
                basename_map[bname] = None  # mark as ambiguous
            else:
                basename_map[bname] = e
        new_file_convention: dict[str, tuple[int, bool]] | None = None

        pamt_updates: list[tuple[PazEntry, int]] = []  # (entry, new_comp_size)

        for inner_path, source_file in file_list:
            # Find matching PAMT entry. The whole path comes first: a short
            # one can stand for several files of the same name.
            entry = whole = full_map.get(inner_path.lower())
            if entry is None:
                entry = entry_map.get(inner_path.lower())
            folder_known = (
                "/" in inner_path
                and inner_path.rsplit("/", 1)[0].lower() in vanilla_folders)
            if entry is None and folder_known:
                # The mod's folder exists in vanilla but this file is not
                # in it: a NEW file. Do not fall back to a basename match,
                # which would overwrite an unrelated vanilla file that
                # happens to share the name.
                pass
            elif entry is None:
                # Try with directory prefix (some PAMTs include a root prefix)
                suffix = "/" + inner_path.lower()
                for e in entries_by_basename.get(
                        inner_path.rsplit("/", 1)[-1].lower(), ()):
                    if e.path.lower().endswith(suffix):
                        entry = e
                        break
            if entry is None and not folder_known:
                # Fallback: match by filename only (PAMT flattens directory structure)
                bname = inner_path.rsplit("/", 1)[-1].lower()
                entry = basename_map.get(bname)

            if (whole is None and (entry is not None or not folder_known)
                    and len(entries_by_basename.get(
                        inner_path.rsplit("/", 1)[-1].lower(), ())) > 1):
                # Found by less than its whole path, or by nothing: when
                # several files have the name, only the folders the mod
                # gives can tell which one it means.
                same = same_name_entries(pamt_path, inner_path)
                named = same and settle_path(
                    inner_path, [e.path for e in same])
                if named:
                    entry = full_map.get(named.lower())
                elif same and (entry is not None or "/" not in inner_path):
                    note = left_out_at_import(
                        f"{dir_name}/{inner_path}",
                        places_text(dir_name, same))
                    logger.warning("CB mod: %s", note)
                    manifest.setdefault("_same_name", []).append(note)
                    continue

            if entry is None:
                # A .dds with no PAMT entry is a NEW texture, not a
                # replacement of an existing one — route it through the
                # same texture-overlay pipeline the unresolved bucket uses
                # (fresh PAZ + PAMT + PATHC registration). Mods that ship
                # new preview DDSes under a NUMBERED dir (e.g.
                # files/0012/ui/texture/image/customizeimage/*.dds — barber
                # / character-creator mods) bypass the unresolved bucket
                # that normally feeds leftover_dds, so they used to land
                # here and get silently dropped: the import "succeeded" but
                # the images never loaded. GitHub #193 (RoGreat).
                if inner_path.lower().endswith(".dds"):
                    new_files.append((inner_path, source_file, {}))
                    logger.info(
                        "CB mod: new texture '%s' (no PAMT entry in dir "
                        "%s) routed to texture overlay", inner_path, dir_name)
                    continue
                # Any other file with no PAMT entry is a NEW game file
                # (Character Creator: 594 prefabs, 69 .pac meshes, 69
                # .pac_xml model properties). Dropping it made the mod
                # "import" while every new head/hair option pointed at
                # nothing. Pack it into the new-file overlay with the
                # compression/encryption vanilla uses for that extension
                # in this dir.
                if new_file_convention is None:
                    new_file_convention = _vanilla_ext_convention(entries)
                ext = _file_ext(inner_path)
                comp_rule, enc = new_file_convention.get(ext, (2, False))
                size = source_file.stat().st_size
                new_files.append((inner_path, source_file, {
                    "pamt_dir": dir_name,
                    "compression_type": (
                        2 if comp_rule == 2 and size >= _RAW_BELOW else 0),
                    "encrypted": enc,
                }))
                logger.info(
                    "CB mod: new file '%s' (no PAMT entry in dir %s) routed "
                    "to new-file overlay (comp=%s, enc=%s)", inner_path,
                    dir_name, new_files[-1][2]["compression_type"], enc)
                continue

            # Ensure we have a copy of the PAZ file in work_dir.
            # Use vanilla backup as the base — copying from the current game PAZ
            # would include other mods' changes, which _try_paz_entry_import would
            # then attribute to THIS mod. On disable, those foreign entries would
            # be incorrectly reverted, breaking other active mods.
            paz_src = Path(entry.paz_file)
            if str(paz_src) not in paz_copies:
                # Prefer vanilla backup over current game PAZ
                vanilla_paz = backup_file(
                    get_cdmods_root(config, game_dir) / "vanilla",
                    f"{dir_name}/{paz_src.name}")
                copy_src = vanilla_paz or paz_src
                paz_dst = work_dir / dir_name / paz_src.name
                # The mod's byte patches may have made the copy already
                if not paz_dst.exists():
                    paz_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(copy_src, paz_dst)
                paz_copies[str(paz_src)] = paz_dst
                logger.info("Copied PAZ: %s -> %s (from %s)",
                            paz_src.name, paz_dst,
                            "vanilla" if copy_src == vanilla_paz else "game")

            paz_dst = paz_copies[str(paz_src)]

            # Read the modified file
            plaintext = source_file.read_bytes()

            # Match the modded XML's shape to vanilla so the engine's
            # parser accepts it (BOM presence + declaration presence).
            # Reading vanilla bytes per-entry is the only way to know
            # what shape the engine actually wants for this file —
            # different vanilla XMLs use different shapes. See
            # ``fix_xml_format`` docstring for the full rationale.
            if entry.path.lower().endswith('.xml'):
                # Prefer the vanilla backup PAZ over the live game PAZ:
                # the live PAZ may already have been modified by other
                # mods so its bytes for this entry would not be vanilla.
                vanilla_xml_bytes: bytes | None = None
                vanilla_source = backup_file(
                    get_cdmods_root(config, game_dir) / "vanilla",
                    f"{dir_name}/{paz_src.name}") or paz_src
                try:
                    from cdumm.engine.json_patch_handler import (
                        _extract_from_paz,
                    )
                    vanilla_xml_bytes = _extract_from_paz(
                        entry, paz_path=str(vanilla_source))
                except Exception as e:
                    logger.debug(
                        "Could not read vanilla bytes for %s "
                        "(skipping shape match): %s",
                        inner_path, e)
                fixed = fix_xml_format(plaintext, vanilla_xml_bytes)
                if fixed != plaintext:
                    plaintext = fixed
                    logger.info(
                        "Adjusted XML shape for %s to match vanilla "
                        "(BOM/declaration)", inner_path)

            # Detect if the original PAZ entry is actually encrypted
            # even when entry.encrypted says False (heuristic misses non-XML files)
            if not entry.encrypted and entry.compressed and entry.compression_type == 2:
                try:
                    with open(paz_src, 'rb') as probe_f:
                        probe_f.seek(entry.offset)
                        probe_raw = probe_f.read(entry.comp_size)
                    from cdumm.archive.paz_crypto import lz4_decompress
                    lz4_decompress(probe_raw, entry.orig_size)
                except Exception:
                    # Decompress failed → file is encrypted
                    entry._encrypted_override = True
                    logger.info("Detected encryption for %s (flag was False)", entry.path)
            elif (not entry.encrypted and not entry.compressed
                    and plaintext.startswith((b"\xef\xbb\xbf", b"<"))):
                # GitHub #199 (lupo1190, VAXIS Water Physics): CD 1.10
                # encrypts some UNCOMPRESSED text entries (the
                # technique/*.material files). comp_size == orig_size
                # means the LZ4 probe above never runs, so the mod's
                # plaintext was stored where the game expects ChaCha20
                # bytes and the material failed to load in game.
                if _uncompressed_entry_is_encrypted_text(paz_src, entry):
                    entry._encrypted_override = True
                    logger.info(
                        "Detected encryption for %s (uncompressed "
                        "text entry, flag was False)", entry.path)

            # BNK soundbanks must be stored raw (no compression, no encryption)
            # Clear compression type bits (16-19) in flags so repack treats as raw
            if entry.path.lower().endswith(".bnk"):
                entry._encrypted_override = False
                entry.flags = entry.flags & ~(0x0F << 16)

            # Repack into the PAZ copy (allow size change for larger/smaller files)
            try:
                payload, actual_comp, actual_orig = repack_entry_bytes(
                    plaintext, entry, allow_size_change=True)

                new_offset = entry.offset
                if actual_comp > entry.comp_size:
                    # Doesn't fit — append to end of PAZ
                    restore_ts = _save_timestamps(str(paz_dst))
                    with open(paz_dst, 'r+b') as fh:
                        fh.seek(0, 2)
                        new_offset = fh.tell()
                        fh.write(payload)
                    restore_ts()
                    logger.info("Appended %s to end of PAZ (offset %d->%d)",
                                inner_path, entry.offset, new_offset)
                else:
                    # Write at original offset
                    restore_ts = _save_timestamps(str(paz_dst))
                    with open(paz_dst, 'r+b') as fh:
                        fh.seek(entry.offset)
                        fh.write(payload)
                    restore_ts()

                # Track PAMT updates needed
                new_paz_size = None
                if new_offset != entry.offset:
                    new_paz_size = new_offset + actual_comp
                patched = made.files.get(place_of(entry))
                now = patched.now if patched else entry
                if patched:
                    note = (f"This mod brings {inner_path} whole and also has "
                            f"byte patches for it: the whole file was "
                            f"installed, without the patches.")
                    logger.warning("CB mod: %s", note)
                    manifest.setdefault("_same_name", []).append(note)
                if (actual_comp != now.comp_size or new_offset != now.offset
                        or actual_orig != now.orig_size):
                    pamt_updates.append((now, actual_comp, new_offset,
                                         new_paz_size, actual_orig))

                logger.info("Repacked: %s (comp=%d->%d, orig=%d->%d, enc=%s)",
                            inner_path, entry.comp_size, actual_comp,
                            entry.orig_size, actual_orig, entry.encrypted)
            except Exception as e:
                logger.error("Failed to repack '%s': %s", inner_path, e, exc_info=True)
                return None

        # Copy PAMT and apply any comp_size updates
        pamt_dst = work_dir / dir_name / "0.pamt"
        if not pamt_dst.exists():
            pamt_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pamt_path, pamt_dst)

        if pamt_updates:
            _update_pamt_entries(pamt_dst, pamt_updates)

    # Route every NEW file (no vanilla PAMT entry) through ONE overlay
    # group: the unresolved DDSes plus the new files found inside
    # numbered dirs. This is what lets CB mods that ship BOTH known
    # files AND new ones (Barber Unlocked, Character Creator) work: the
    # known files land in their vanilla PAZ dirs above, the new ones get
    # a fresh numbered PAZ + PAMT (+ PATHC registration for DDS) here.
    # One call only: _next_paz_directory(game_dir) hands out the same
    # number every time, so a second group would overwrite the first.
    #
    # An overlay failure is fatal: partial imports (known files landed
    # but new ones dropped) produce the "imported successfully but icons
    # are blank / heads missing" state. Better to reject the import
    # outright than ship half a mod.
    new_files.extend((p, src, {}) for p, src in leftover_dds)
    if new_files:
        n_dds = sum(1 for p, _s, _o in new_files if p.lower().endswith(".dds"))
        if n_dds == len(new_files):
            # DDS only: the long-standing texture-overlay entry point.
            tex = texture_mod_handler.build_texture_overlay(
                [(p, src) for p, src, _o in new_files], game_dir, work_dir)
            overlay_result = (
                None if tex is None else (tex[0], len(new_files), tex[1]))
        else:
            overlay_result = texture_mod_handler.build_new_files_overlay(
                new_files, game_dir, work_dir, config=config)
        if overlay_result is None:
            logger.error(
                "CB mod: %d new file(s) (%d DDS) failed the overlay build "
                "— aborting import to avoid a partial apply",
                len(new_files), n_dds)
            return None
        target_dir, packed, registered = overlay_result
        if packed != len(new_files):
            logger.error(
                "CB mod: new-file overlay packed %d of %d file(s) — "
                "aborting import to avoid a partial apply",
                packed, len(new_files))
            return None
        if n_dds and registered != n_dds:
            logger.error(
                "CB mod: new-file overlay registered %d of %d DDS entries "
                "in PATHC — aborting import", registered, n_dds)
            return None
        logger.info(
            "CB mod: routed %d new file(s) (%d DDS) through one overlay "
            "-> %s/ (PATHC registered %d)",
            len(new_files), n_dds, target_dir, registered)

    return work_dir


# Vanilla packer rule for new files: entries under 4096 bytes are stored
# raw, larger ones compressed.
_RAW_BELOW = 4096


def _pamt_full_paths(pamt_path: Path) -> list[str] | None:
    """Full VFS path (folder path + filename) of every PAMT file record.

    Same record order as ``parse_pamt``, so ``zip(paths, entries)``
    pairs them. Folder records give each file's folder through the
    folder trie; the node trie gives the filename. Returns None when the
    PAMT cannot be read.
    """
    try:
        return [entry.path for entry in parse_pamt(str(pamt_path), full_paths=True)]
    except Exception as e:
        logger.debug("CB mod: full-path index failed for %s: %s", pamt_path, e)
        return None


_ARCHIVE_FILE_RE = re.compile(r"\d+\.(?:paz|pamt)", re.IGNORECASE)

# Documents and pictures a mod carries for its reader. The game has a few
# .txt and .png files of its own (_only_for_readers checks its index).
READER_EXTENSIONS = frozenset({
    ".txt", ".md", ".url", ".pdf", ".rtf", ".nfo", ".log",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})


def _is_game_folder(dir_num: str, game_dir: Path) -> bool:
    """Whether ``dir_num`` is one of the game's own folders (0000-0035).
    One numbered higher is a mod's, even when it exists on disk."""
    return int(dir_num) < 36 and (game_dir / dir_num / "0.pamt").is_file()


def _only_for_readers(
    game_dir: Path, dir_num: str, inner_paths: list[str],
) -> bool:
    """Whether a mod's files in ``dir_num`` are all documents or pictures
    for its reader: none is a file of the game, or lies in a folder the
    game has there."""
    if any(Path(p).suffix.lower() not in READER_EXTENSIONS
           for p in inner_paths):
        return False
    game_paths = {
        p.lower()
        for p in _pamt_full_paths(game_dir / dir_num / "0.pamt") or ()}
    game_folders = {p.rpartition("/")[0] for p in game_paths} - {""}
    return not any(
        p.lower() in game_paths or p.lower().rpartition("/")[0] in game_folders
        for p in inner_paths)


def _numbered_dir_index(parts: tuple[str, ...]) -> int | None:
    """Index of the PAZ dir part in a mod-relative path, or None.

    ``0009/x.prefab`` -> 0 (any all-digit first part, as before);
    ``Wrapper/0009/x.prefab`` -> 1 (first 4-digit part below a wrapper).
    The part must have something after it (a file inside the dir).
    """
    if len(parts) >= 2 and parts[0].isdigit():
        return 0
    for i in range(1, len(parts) - 1):
        if parts[i].isdigit() and len(parts[i]) == 4:
            return i
    return None


def _file_ext(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    dot = name.rfind(".")
    return name[dot:] if dot > 0 else ""


def _vanilla_ext_convention(
    entries: list[PazEntry],
) -> dict[str, tuple[int, bool]]:
    """Per-extension (compression rule, encrypted) from a vanilla PAMT.

    Encryption: the 0x30 nibble of ``flags >> 16`` (ChaCha20) on the
    majority of that extension's entries (pac_xml / xml / app_xml in
    0009). Compression rule: 2 when the extension's compressed entries
    use LZ4 (type 2) — the caller then compresses files of 4096 bytes or
    more; otherwise 0 (raw). Type 1 is the partial layout (DDS mips,
    .pac 'PAR'); build_overlay only knows how to write it for DDS, so a
    new non-DDS file of a type-1 extension is stored raw, which vanilla
    also does for some entries of those extensions.
    """
    stats: dict[str, list[int]] = {}  # ext -> [total, encrypted, lz4]
    for e in entries:
        ext = _file_ext(e.path)
        if not ext:
            continue
        st = stats.setdefault(ext, [0, 0, 0])
        hi = (e.flags >> 16) & 0xFF
        st[0] += 1
        if hi & 0xF0 == 0x30:
            st[1] += 1
        if hi & 0x0F == 2:
            st[2] += 1
    return {
        ext: (2 if lz4 else 0, enc * 2 > total)
        for ext, (total, enc, lz4) in stats.items()
    }


def _into_game_folders(
    files_by_dir: dict[str, list[tuple[str, Path]]], game_dir: Path
) -> list[tuple[str, Path]]:
    """Move files a mod ships in a numbered folder the game doesn't have
    (``files/0036/...``, a folder of its own for new files) to the game
    folder that has the file, else the one that has its folder, else the
    nearest folder above it: the game finds a file by its path, and the
    numbered folder only says how files of its kind are stored. Changes
    ``files_by_dir`` and returns the files no game folder fits."""
    own = {d: files_by_dir.pop(d) for d in list(files_by_dir)
           if not (game_dir / f"{int(d):04d}" / "0.pamt").is_file()}
    if not own:
        return []
    waiting = {(p, src): [p.lower(), *(
        a.as_posix() for a in PurePosixPath(p.lower()).parents if a.name)]
        for files in own.values() for p, src in files}
    best: dict[tuple[str, Path], tuple[int, str]] = {}
    for d in sorted(game_dir.iterdir()):
        if not (re.fullmatch(r"\d{4}", d.name)
                and _is_game_folder(d.name, game_dir)):
            continue
        known: set[str] = set()
        for path in _pamt_full_paths(d / "0.pamt") or ():
            path = path.lower()
            while path and path not in known:
                known.add(path)
                path = path.rpartition("/")[0]
        for key, names in waiting.items():
            at = next((i for i, n in enumerate(names) if n in known), None)
            if at is not None and (key not in best or at < best[key][0]):
                best[key] = (at, d.name)
    left = []
    for key in waiting:
        if key in best:
            files_by_dir.setdefault(best[key][1], []).append(key)
        else:
            left.append(key)
    logger.info("CB mod: %d file(s) of the mod's own folder(s) %s go with "
                "the game's %s", len(best), sorted(own),
                sorted({d for _at, d in best.values()}))
    return left


def _resolve_files_to_directories(
    files: list[tuple[str, Path]], game_dir: Path
) -> tuple[dict[str, list[tuple[str, Path]]], list[tuple[str, Path]]]:
    """Find which PAZ directory each file belongs to by searching all PAMTs.

    For CB mods that use virtual paths (character/hair.xml) without numbered
    directory prefixes, we search all PAMTs by basename to find the match.

    When the same file exists in multiple PAZ directories (e.g., 0009 and 0039),
    we prefer the highest-numbered directory — game updates add new directories
    with correct slot sizes for the latest version.

    Returns:
        Tuple of (resolved, unresolved):
          - resolved: {dir_num: [(inner_path, source_file), ...]}
          - unresolved: [(inner_path, source_file), ...] for files whose
            basename didn't match any PAMT entry. Callers can route these
            through an alternative pipeline (e.g. texture overlay).
    """
    from cdumm.archive.table_ext import is_table_path
    from cdumm.engine.format3_206 import dlc_only_target
    from cdumm.engine.json_patch_handler import _find_pamt_entry
    result: dict[str, list[tuple[str, Path]]] = {}
    if not files:
        return result, []

    # Build a lookup: basename -> [(inner_path, source_file)]
    by_basename: dict[str, list[tuple[str, Path]]] = {}
    for inner_path, source in files:
        bname = inner_path.rsplit("/", 1)[-1].lower()
        by_basename.setdefault(bname, []).append((inner_path, source))

    # Collect ALL matches across all directories, keyed by basename
    # {basename: [(dir_name, whole path in the game), ...]}
    all_matches: dict[str, list[tuple[str, str]]] = {}

    for d in sorted(game_dir.iterdir()):
        if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
            continue
        pamt = d / "0.pamt"
        if not pamt.exists():
            continue
        # Never anchor CB resolution against CDUMM's own apply overlay.
        # Overlay dirs are transient (rebuilt or deleted on every apply)
        # and their PAMT slot sizes describe MOD content, not vanilla,
        # so resolving against them bakes stale offsets into the import.
        if (d / "_cdumm_overlay.marker").exists():
            logger.info(
                "CB resolve: skipping %s (CDUMM overlay dir)", d.name)
            continue
        try:
            entries = parse_pamt(str(pamt), paz_dir=str(d), full_paths=True)
            for e in entries:
                bname = e.path.rsplit("/", 1)[-1].lower()
                if bname in by_basename:
                    all_matches.setdefault(bname, []).append((d.name, e.path))
        except Exception:
            continue
        time.sleep(0)  # yield GIL between PAMT parses

    # For each file, pick the best directory: one that has the file at the
    # very path the mod gives, else any that has its name. Vanilla game data
    # lives in 0000-0035; anything above that is a mod-installed dir
    # (standalone mods, texture overlays). When the same file resolves
    # in both a vanilla dir and a mod dir, prefer the vanilla one:
    # the vanilla slot sizes are what the CB conversion must target.
    # Within the vanilla range, prefer the highest-numbered dir (game
    # updates add new dirs with correct slot sizes for the latest
    # version). A 0036+ dir is only chosen when NO vanilla dir has the
    # file, and that choice gets logged for diagnosability.
    _MAX_VANILLA_DIR = 35
    for bname, candidates in all_matches.items():
        vanilla_candidates = [
            c for c in candidates if int(c[0]) <= _MAX_VANILLA_DIR]
        pool = vanilla_candidates or candidates
        for inner_path, source in by_basename[bname]:
            named = settle_path(inner_path, [c[1] for c in pool])
            best_dir = max(
                (c[0] for c in pool if named is None or c[1] == named),
                key=int)
            if int(best_dir) > _MAX_VANILLA_DIR:
                logger.warning(
                    "CB resolve: %s only matched mod-installed dir %s "
                    "(no vanilla 0000-0035 dir has it); resolving against "
                    "mod data", bname, best_dir)
            result.setdefault(best_dir, []).append((inner_path, source))
            logger.info("CB resolved %s -> dir %s (candidates: %s)",
                        inner_path, best_dir,
                        sorted(set(c[0] for c in candidates)))
        del by_basename[bname]

    unresolved: list[tuple[str, Path]] = []
    for bname, remaining in by_basename.items():
        if is_table_path(bname) and dlc_only_target(bname):
            # A table only a DLC has: with the game's other tables. Apply
            # knows it by its name (``whole_tables``).
            beside = _find_pamt_entry("iteminfo.pabgb", game_dir)
            if beside is not None:
                result.setdefault(Path(beside.paz_file).parent.name,
                                  []).extend(remaining)
                continue
        for inner_path, source in remaining:
            logger.warning("CB mod: could not resolve %s to any PAZ directory", inner_path)
            unresolved.append((inner_path, source))

    return result, unresolved


def _pamt_declared_paz_sizes(pamt_path: Path) -> list[int]:
    """The size the PAMT records for each PAZ it indexes, by paz_index.

    Header: magic(4) paz_count(4) hash(4) zero(4), then per PAZ a
    hash(4) and size(4), with a 4-byte separator after every PAZ but the
    last. Same layout ``_update_pamt_entries`` writes.
    """
    with open(pamt_path, "rb") as fh:
        head = fh.read(16)
        if len(head) < 16:
            return []
        paz_count = struct.unpack_from("<I", head, 4)[0]
        if paz_count > 4096:
            return []
        table = fh.read(paz_count * 12)
    sizes = []
    off = 0
    for i in range(paz_count):
        if off + 8 > len(table):
            break
        sizes.append(struct.unpack_from("<I", table, off + 4)[0])
        off += 8
        if i < paz_count - 1:
            off += 4
    return sizes


def _pamt_disagrees_with_paz_sizes(
    pamt_path: Path, vanilla_dir: Path, game_paz_dir: Path,
) -> str | None:
    """Why ``pamt_path`` cannot describe the PAZ files that will be used.

    For each PAZ the PAMT indexes, the file that ``convert_to_paz_mod``
    will copy is the snapshot's copy when it exists and the game's
    otherwise. Returns a short description of the first size mismatch,
    or None when every declared size matches its file. An unreadable
    PAMT counts as a mismatch, since nothing can be built on it.
    """
    try:
        declared = _pamt_declared_paz_sizes(pamt_path)
    except OSError as e:
        return f"PAMT unreadable: {e}"
    if not declared:
        return "PAMT has no PAZ table"
    for i, want in enumerate(declared):
        name = f"{i}.paz"
        src = vanilla_dir / name
        if not src.exists():
            src = game_paz_dir / name
        if not src.exists():
            continue                    # nothing to pair it with; not ours
        have = src.stat().st_size
        if have != want:
            return (f"{name}: PAMT says {want:,} bytes, file is "
                    f"{have:,} bytes")
    return None


def _update_pamt_entries(pamt_path: Path, updates: list[tuple[PazEntry, int, int, int | None, int]]) -> None:
    """Update comp_size, offset, orig_size, and PAZ size fields in a PAMT file.

    PAMT file records are 20 bytes: node_ref(4) + offset(4) + comp_size(4) + orig_size(4) + flags(4).
    """
    data = bytearray(pamt_path.read_bytes())

    # GitHub #148 mrkillerhomerxD (HD Upscale x2, Nexus 2618): the PAMT
    # record stores offset / comp_size / orig_size and the PAZ size
    # table as uint32. A large texture pack (HD Upscale doubles every
    # texture) can push a PAZ archive past 4 GB, at which point one of
    # those values exceeds 0xFFFFFFFF and struct.pack_into('<I', ...)
    # raises "'I' format requires 0 <= number <= 4294967295" — which
    # surfaced to the user as the opaque "Worker crashed" message.
    # Pre-check every value so we can raise a clear, user-facing error
    # instead. The 4 GB ceiling is a hard limit of the game's archive
    # format; the game itself cannot load a PAZ larger than that, so
    # this is not a CDUMM bug to "fix" by allowing bigger archives.
    UINT32_MAX = 0xFFFFFFFF
    for entry, new_comp_size, new_offset, new_paz_size, new_orig_size in updates:
        for label, value in (
            ("file offset", new_offset),
            ("compressed size", new_comp_size),
            ("uncompressed size", new_orig_size),
            ("archive size", new_paz_size),
        ):
            if value is not None and value > UINT32_MAX:
                raise ValueError(
                    f"This mod is too large for the game's archive "
                    f"format. The {label} for '{entry.path}' would be "
                    f"{value:,} bytes, but a single Crimson Desert PAZ "
                    f"archive cannot exceed 4 GB (the format stores "
                    f"offsets and sizes as 32-bit values). HD-texture "
                    f"packs that upscale every texture commonly hit "
                    f"this ceiling. Try a lower-resolution variant of "
                    f"the mod, or split it into smaller mods. This is "
                    f"a hard limit of the game, not a CDUMM bug."
                )

    for entry, new_comp_size, new_offset, new_paz_size, new_orig_size in updates:
        # Update PAZ size table if PAZ grew
        if new_paz_size is not None:
            paz_index = entry.paz_index
            paz_count = struct.unpack_from('<I', data, 4)[0]
            if paz_index < paz_count:
                table_off = 16
                for i in range(paz_index):
                    table_off += 8
                    if i < paz_count - 1:
                        table_off += 4
                size_off = table_off + 4
                struct.pack_into('<I', data, size_off, new_paz_size)
                logger.info("Updated PAMT PAZ[%d] size to %d", paz_index, new_paz_size)

        search = struct.pack('<IIII', entry.offset, entry.comp_size, entry.orig_size, entry.flags)
        idx = data.find(search)
        if idx < 0:
            logger.warning("Could not find PAMT record for %s", entry.path)
            continue
        struct.pack_into('<I', data, idx, new_offset)
        struct.pack_into('<I', data, idx + 4, new_comp_size)
        if new_orig_size != entry.orig_size:
            struct.pack_into('<I', data, idx + 8, new_orig_size)
        logger.info("Updated PAMT for %s: offset %d->%d, comp %d->%d, orig %d->%d",
                     entry.path, entry.offset, new_offset,
                     entry.comp_size, new_comp_size,
                     entry.orig_size, new_orig_size)

    # Recompute PAMT hash
    from cdumm.archive.hashlittle import compute_pamt_hash
    new_hash = compute_pamt_hash(bytes(data))
    struct.pack_into('<I', data, 0, new_hash)

    pamt_path.write_bytes(bytes(data))
