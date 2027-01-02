"""Mod diagnostic analyzer — comprehensive analysis for any mod.

Inspects a mod archive/folder and produces a human-readable report
covering ALL possible failure modes. Designed for both proactive
inspection (Inspect Mod tool) and reactive diagnosis (import failure).

The report is suitable for sharing with mod authors.
"""

import json
import logging
import os
import struct
import zipfile
from pathlib import Path

from cdumm.archive.table_ext import (
    BODY_EXTS,
    header_path_for,
    is_table_path,
)
from cdumm.engine.mod_json import tidied, why_no_mod


def _parse_format3_pairs(member: str, mod_path: Path):
    """``[(target, intents), ...]`` for a Format 3 member of ``mod_path``,
    or None when the importer would not accept it either.

    The parser takes a path, so the member is spilled to a temp file.
    Worth it: shape-testing the dict here is what let this report and
    the importer disagree in the first place.
    """
    import tempfile

    from cdumm.engine.format3_handler import parse_format3_mod_targets
    try:
        with zipfile.ZipFile(mod_path) as zf:
            raw = zf.read(member)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / Path(member).name
            p.write_bytes(raw)
            return parse_format3_mod_targets(p) or None
    except Exception as e:  # noqa: BLE001 - a report must never crash
        logger.debug("format3 diagnose parse failed for %s: %s", member, e)
        return None

logger = logging.getLogger(__name__)


def diagnose_mod(mod_path: Path, game_dir: Path, db_path: Path,
                 original_error: str = "") -> str:
    """Analyze a mod and return a comprehensive diagnostic report."""
    sections = []
    _s = sections.append

    _s("=" * 60)
    _s(f"DIAGNOSTIC REPORT: {mod_path.name}")
    _s("=" * 60)
    if original_error:
        _s(f"Import error: {original_error}")
    _s("")

    # ── 1. File basics ────────────────────────────────────────────
    if not mod_path.exists():
        _s("ISSUE: File/folder does not exist.")
        return "\n".join(sections)

    if mod_path.is_file():
        size_mb = mod_path.stat().st_size / 1048576
        _s(f"Type: File ({mod_path.suffix or 'no extension'})")
        _s(f"Size: {size_mb:.1f} MB")

        # RAR check — supported via 7-Zip
        if mod_path.suffix.lower() == ".rar":
            from cdumm.engine.import_handler import _find_7z
            if _find_7z():
                _s("")
                _s("RAR format detected. 7-Zip found — import will extract automatically.")
            else:
                _s("")
                _s("WARNING: RAR format detected but 7-Zip is not installed.")
                _s("FIX: Install 7-Zip from https://7-zip.org,")
                _s("     or extract the .rar and drop the folder directly.")

        # Try to open as zip
        if mod_path.suffix.lower() in (".zip", ".7z", ""):
            _s("")
            _diagnose_archive(mod_path, game_dir, db_path, sections)
    elif mod_path.is_dir():
        files = list(mod_path.rglob("*"))
        file_count = sum(1 for f in files if f.is_file())
        _s(f"Type: Folder")
        _s(f"Files: {file_count}")
        _s("")
        _diagnose_folder_contents(mod_path, game_dir, db_path, sections)
    else:
        _s("ISSUE: Not a recognized file or folder.")

    return "\n".join(sections)


# ── Archive analysis ──────────────────────────────────────────────────

def _diagnose_archive(mod_path: Path, game_dir: Path, db_path: Path,
                      sections: list[str]) -> None:
    _s = sections.append

    # Validate archive
    if mod_path.suffix.lower() == ".7z":
        _s("Archive format: 7-Zip")
        try:
            import py7zr
            with py7zr.SevenZipFile(mod_path) as z:
                names = z.getnames()
            _s(f"Contents: {len(names)} file(s)")
        except ImportError:
            _s("Cannot inspect .7z contents (py7zr not available).")
            _s("The mod will be extracted during import.")
            return
        except Exception as e:
            _s(f"ISSUE: Cannot read .7z archive: {e}")
            _s("FIX: Archive may be corrupted. Re-download it.")
            return
    else:
        try:
            with zipfile.ZipFile(mod_path) as zf:
                names = zf.namelist()
            _s(f"Archive format: ZIP (valid)")
            _s(f"Contents: {len(names)} file(s)")
        except zipfile.BadZipFile:
            _s("ISSUE: Not a valid ZIP file (corrupted or wrong format).")
            _s("FIX: Re-download the file, or if it's a .rar renamed")
            _s("     to .zip, extract it properly first.")
            return
        except Exception as e:
            _s(f"ISSUE: Cannot read archive: {e}")
            return

    if not names:
        _s("ISSUE: Archive is empty.")
        return

    _s("")

    # ── File structure analysis ───────────────────────────────────
    _s("--- File Structure ---")
    _categorize_contents(names, sections)
    _s("")

    # ── Nesting check ─────────────────────────────────────────────
    _check_nesting(names, sections)

    # ── Format detection ──────────────────────────────────────────
    _s("--- Format Detection ---")
    detected = []

    # Check for JSON patch
    json_files = [n for n in names if n.lower().endswith(".json")
                  and not n.startswith("__MACOSX")]
    for jf in json_files:
        try:
            with zipfile.ZipFile(mod_path) as zf:
                with zf.open(jf) as f:
                    data = json.load(f)
            if isinstance(data, dict) and "patches" in data:
                detected.append("json_patch")
                _s(f"Detected: JSON Patch mod ({jf})")
                _diagnose_json_patch(data, jf, game_dir, sections)
            elif isinstance(data, dict) and data.get("format") == 3:
                # Ask the real parser instead of shape-testing here.
                # This branch used to require a top-level ``target``
                # string plus ``intents`` list, which is only the
                # SINGULAR dialect. Every multi-target export (the
                # plural ``targets`` shape almost all current mods
                # ship) fell through to "No recognized mod format
                # detected", so Inspect Mod called a perfectly
                # importable mod unsupported: woowoots hit it on Dye
                # Hard CD2.00.02 while the same file imported fine.
                # Routing through parse_format3_mod_targets is what
                # keeps this report and the importer from drifting
                # apart again.
                pairs = _parse_format3_pairs(jf, mod_path)
                if pairs is not None:
                    detected.append("natt_format_3")
                    total = sum(len(i) for _t, i in pairs)
                    _s(f"Detected: Format 3 mod ({jf}), "
                       f"{len(pairs)} target(s), {total} intent(s)")
                    for tname, tintents in pairs:
                        _s(f"  {tname}: {len(tintents)} intent(s)")
                    # Conditional now, not absolute: many tables have a
                    # native writer and need no schema at all. Saying
                    # otherwise sent authors chasing a file they did not
                    # need (see #259, where that advice was unactionable).
                    _s("  Note: a target CDUMM has no writer for needs a "
                       "field_schema/<table>.json mapping. See "
                       "field_schema/README.md next to CDUMM3.exe.")
            elif isinstance(data, dict) and "files_dir" in data:
                detected.append("crimson_browser")
                _s(f"Detected: Crimson Browser mod ({jf})")
                _diagnose_cb_manifest(data, jf, names, sections)
            elif isinstance(data, dict) and jf.lower().endswith(("manifest.json", "modinfo.json")):
                _s(f"Found manifest: {jf}")
                _diagnose_manifest(data, jf, names, sections)
        except Exception:
            pass

    # Check for PAZ directory structure
    numbered_dirs = set()
    for n in names:
        parts = n.split("/")
        if len(parts) >= 2 and parts[0].isdigit() and len(parts[0]) == 4:
            numbered_dirs.add(parts[0])
    if numbered_dirs:
        detected.append("paz_dirs")
        _s(f"Detected: PAZ directory mod (dirs: {sorted(numbered_dirs)})")
        _diagnose_paz_dirs(numbered_dirs, names, game_dir, sections)

    # Check for ASI/DLL
    asi_files = [n for n in names if n.lower().endswith((".asi", ".dll", ".ini"))
                 and not n.startswith("__MACOSX")]
    if asi_files:
        detected.append("asi")
        _s(f"Detected: ASI plugin ({', '.join(asi_files[:5])})")
        _diagnose_asi(asi_files, game_dir, sections)

    # Check for scripts
    script_files = [n for n in names if n.lower().endswith((".bat", ".py"))
                    and not n.startswith("__MACOSX")]
    if script_files:
        detected.append("script")
        _s(f"Detected: Script mod ({', '.join(script_files[:5])})")

    # Check for bsdiff
    bsdiff_files = [n for n in names if n.lower().endswith((".bsdiff", ".xdelta"))]
    if bsdiff_files:
        detected.append("bsdiff")
        _s(f"Detected: Binary patch ({', '.join(bsdiff_files[:5])})")

    # Check for loose game files (xml, css, etc. without numbered dirs)
    loose_game = [n for n in names if n.lower().endswith(
        (".xml", ".css", ".paac", ".dds") + BODY_EXTS)
        and not n.startswith("__MACOSX")]
    if loose_game and "paz_dirs" not in detected:
        detected.append("loose_files")
        _s(f"Detected: Loose game files ({len(loose_game)} files)")
        _s("  These files may need a Crimson Browser manifest or")
        _s("  numbered PAZ directory structure to import correctly.")

    if not detected:
        _s("ISSUE: No recognized mod format detected.")
        _s("")
        _s("Expected one of:")
        _s("  - NNNN/ directories with .paz/.pamt files (PAZ mod)")
        _s("  - .json file with 'patches' array (JSON patch mod)")
        _s("  - manifest.json with 'files_dir' (Crimson Browser mod)")
        _s("  - .asi/.dll files (ASI plugin)")
        _s("  - .bat/.py files (Script mod)")
        _s("")
        _s("FIX: The mod may use a format CDUMM doesn't support,")
        _s("     or the archive structure may be wrong.")

    _s("")

    # ── Game version compatibility ────────────────────────────────
    _check_game_version(game_dir, db_path, sections)


# ── Content categorization ────────────────────────────────────────────

def _categorize_contents(names: list[str], sections: list[str]) -> None:
    _s = sections.append
    extensions = {}
    for n in names:
        if n.endswith("/"):
            continue
        ext = os.path.splitext(n)[1].lower() or "(no extension)"
        extensions[ext] = extensions.get(ext, 0) + 1

    for ext, count in sorted(extensions.items(), key=lambda x: -x[1])[:10]:
        _s(f"  {ext}: {count} file(s)")
    if len(extensions) > 10:
        _s(f"  ... and {len(extensions) - 10} more file types")

    # Show top-level structure
    top_level = set()
    for n in names:
        parts = n.split("/")
        if parts[0]:
            top_level.add(parts[0] + ("/" if len(parts) > 1 else ""))
    if len(top_level) <= 10:
        _s("Top-level entries:")
        for t in sorted(top_level):
            _s(f"  {t}")


def _check_nesting(names: list[str], sections: list[str]) -> None:
    """Check for excessive nesting or duplicate folder names."""
    _s = sections.append
    # Check for nested zips
    inner_zips = [n for n in names if n.lower().endswith((".zip", ".rar", ".7z"))
                  and not n.startswith("__MACOSX")]
    if inner_zips:
        _s("WARNING: Archive contains nested archives:")
        for iz in inner_zips[:5]:
            _s(f"  {iz}")
        _s("  These won't be extracted automatically.")
        _s("")

    # Check for __MACOSX junk
    macosx = [n for n in names if n.startswith("__MACOSX")]
    if macosx:
        _s(f"NOTE: Contains {len(macosx)} macOS metadata files (__MACOSX/).")
        _s("  These are harmless and will be ignored.")
        _s("")

    # Check for double-nesting (common zip extraction artifact)
    dirs = set()
    for n in names:
        parts = n.split("/")
        if len(parts) >= 3 and parts[0] == parts[1]:
            dirs.add(parts[0])
    if dirs:
        _s("WARNING: Double-nested folders detected:")
        for d in sorted(dirs)[:3]:
            _s(f"  {d}/{d}/...")
        _s("  This is common when a zip extracts into a folder of the same name.")
        _s("")


# ── JSON patch diagnosis ──────────────────────────────────────────────


def _validate_change_structure(change, change_index: int) -> list[str]:
    """Return a list of issues for a single v2 patch change.

    A well-formed v2 change has at least ONE of:
      * ``offset`` (classic byte-offset patch)
      * ``entry`` (entry-anchored patch)
      * ``record_key`` (record-anchored patch)

    These three locator types are alternatives — a change with just
    ``offset`` is fully valid, even though it has no ``entry``.
    Bug from lycusz/jscrump1278 on GitHub #56 (2026-04-29): the
    pre-fix code flagged every change without ``entry`` as
    ``ISSUE``, producing 299 false-positive warnings on a mod
    whose 299 changes were all classic-byte-offset (and all
    verified cleanly against vanilla).
    """
    if not isinstance(change, dict):
        return ["not a dict"]
    has_offset = "offset" in change
    has_entry = "entry" in change
    has_record_key = "record_key" in change
    if not (has_offset or has_entry or has_record_key):
        return ["no target — missing both 'offset' and 'entry' "
                "(change has nowhere to write to)"]
    return []


def _diagnose_json_patch(data: dict, source: str, game_dir: Path,
                         sections: list[str]) -> None:
    _s = sections.append

    # Show modinfo
    modinfo = data.get("modinfo", {})
    if isinstance(modinfo, dict):
        for k in ("title", "version", "author", "description"):
            if k in modinfo:
                _s(f"  {k}: {modinfo[k]}")

    why = why_no_mod(data)
    if why is not None:
        _s(f"  ISSUE: CDUMM can't use this file as a mod: {why}.")
        return

    data = tidied(data)
    patches = data["patches"]
    presets = data.get("presets")
    fmt = data.get("format", "unknown")
    _s(f"  Format version: {fmt}")
    _s(f"  Patches: {len(patches)} game file(s)")
    if presets and isinstance(presets, list):
        _s(f"  Presets: {len(presets)}")
    _s("")

    if not patches:
        _s("  ISSUE: patches array is empty — nothing to apply.")
        return

    data = _with_files_told(data, game_dir)
    # Validate each patch
    for i, (patch, told) in enumerate(
            zip(patches, data["patches"], strict=True)):
        game_file = patch.get("game_file", "")
        changes = patch.get("changes", [])
        desc = patch.get("description", "")

        _s(f"  Patch {i+1}: {game_file}")
        if desc:
            _s(f"    Description: {desc}")
        _s(f"    Changes: {len(changes)}")

        if not game_file:
            _s("    ISSUE: Missing 'game_file' field.")
            continue

        if not changes:
            _s("    ISSUE: No changes defined for this patch.")
            continue

        # Validate change structure
        bad_changes = []
        for j, c in enumerate(changes):
            for issue in _validate_change_structure(c, j):
                bad_changes.append(f"Change {j+1}: {issue}")
        if bad_changes:
            for bc in bad_changes[:3]:
                _s(f"    ISSUE: {bc}")
            if len(bad_changes) > 3:
                _s(f"    ... and {len(bad_changes) - 3} more invalid changes")

        # Check target exists in PAMTs
        _check_game_file_exists(
            told["game_file"], game_dir, sections, indent="    ")
        _s("")

    # If any patches have original_bytes, verify against current game files
    has_any_originals = any(
        "original" in c for p in patches for c in p.get("changes", [])
        if isinstance(c, dict))
    has_tables = any(is_table_path(str(p.get("game_file") or ""))
                     and p.get("changes") for p in patches)
    if has_any_originals or has_tables:
        try:
            _verify_json_patch_bytes(data, game_dir, sections, source)
        except Exception as e:
            _s(f"  Byte verification error: {e}")
            _s("")


def _with_files_told(data: dict, game_dir: Path) -> dict:
    """``data`` with the files Import and Apply take for its names."""
    from cdumm.engine.cdmods_paths import get_cdmods_root
    from cdumm.engine.json_patch_handler import files_told
    try:
        return files_told(
            game_dir, get_cdmods_root(None, game_dir) / "vanilla")(data)
    except Exception:       # a report must never crash
        logger.debug("files not told apart", exc_info=True)
        return data


def _check_game_file_exists(game_file: str, game_dir: Path,
                            sections: list[str], indent: str = "  ") -> None:
    """Check if a game file path exists in any PAMT index."""
    _s = sections.append
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _find_pamt_entry

    try:
        found = _find_pamt_entry(game_file, game_dir)
    except Exception:  # noqa: BLE001 - a report must never crash
        found = None
    if found is None and is_table_path(game_file):
        from cdumm.engine.format3_206 import dlc_only_target
        only = dlc_only_target(game_file)
        if only is not None:
            _s(f"{indent}Status: {only} is a table only a DLC has. "
               f"Below is whether it can be changed.")
            return
    if found is not None:
        # The file Import and Apply change, however the mod writes its name.
        gf_lower = game_file.lower().replace("\\", "/")
        same = found.path.lower() == gf_lower
        _s(f"{indent}Status: FOUND in {Path(found.paz_file).parent.name}/ "
           f"({'exact match' if same else f'path match: {found.path}'})")
        if same:
            _s(f"{indent}  PAZ: {os.path.basename(found.paz_file)}, "
               f"offset: {found.offset}, comp: {found.comp_size}, "
               f"orig: {found.orig_size}, "
               f"type: 0x{(found.flags >> 16) & 0xF:02X}")
        return

    gf_lower = game_file.lower().replace("\\", "/")
    gf_basename = gf_lower.rsplit("/", 1)[-1]
    search_stem = gf_basename.split(".")[0]

    basename_matches = []
    fuzzy_matches = []

    for d in sorted(game_dir.iterdir()):
        if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
            continue
        pamt = d / "0.pamt"
        if not pamt.exists():
            continue
        try:
            entries = parse_pamt(str(pamt), paz_dir=str(d))
            for e in entries:
                ep = e.path.lower()
                if ep == gf_lower:
                    _s(f"{indent}Status: FOUND in {d.name}/ (exact match)")
                    _s(f"{indent}  PAZ: {os.path.basename(e.paz_file)}, "
                       f"offset: {e.offset}, comp: {e.comp_size}, "
                       f"orig: {e.orig_size}, type: 0x{(e.flags >> 16) & 0xF:02X}")
                    return
                if gf_lower.endswith("/" + ep) or ep.endswith("/" + gf_lower):
                    _s(f"{indent}Status: FOUND in {d.name}/ (path match: {e.path})")
                    return
                bn = ep.rsplit("/", 1)[-1]
                if bn == gf_basename:
                    basename_matches.append(f"{d.name}/{e.path}")
                elif search_stem in ep:
                    fuzzy_matches.append(f"{d.name}/{e.path}")
        except Exception:
            pass

    if basename_matches:
        _s(f"{indent}Status: NOT FOUND (but basename matches exist):")
        for m in basename_matches[:5]:
            _s(f"{indent}  -> {m}")
        _s(f"{indent}SUGGESTION: The mod may need to use one of these paths instead.")
    elif fuzzy_matches:
        _s(f"{indent}Status: NOT FOUND. Similar entries:")
        for m in fuzzy_matches[:5]:
            _s(f"{indent}  -> {m}")
        if len(fuzzy_matches) > 5:
            _s(f"{indent}  ... and {len(fuzzy_matches) - 5} more")
    else:
        _s(f"{indent}Status: NOT FOUND in any PAZ archive")
        _s(f"{indent}This file does not exist in the current game version.")
        _s(f"{indent}The mod may be built for a different game version")
        _s(f"{indent}or the file path is incorrect.")


def _verify_json_patch_bytes(data: dict, game_dir: Path,
                             sections: list[str],
                             source: str = "") -> None:
    """Say which changes of a JSON patch fit the current game files.

    Asks what Import and Apply use: the table translation for the game's
    data tables (``judge_table_patches``), a trial run of the byte patcher
    for every other file. So the numbers here are theirs.
    """
    _s = sections.append
    from cdumm.engine.format3_apply import judge_table_patches
    from cdumm.engine.json_patch_handler import own_signature

    _s("--- Byte Verification ---")
    verified = 0
    mismatched = 0
    skipped = 0

    tables = None
    try:
        # As Import stores the mod: its name, and its JSON as source.json.
        tables = judge_table_patches(
            0, _json_mod_name(data, source), ("source.json", data), data,
            game_dir)
    except Exception as e:  # noqa: BLE001 - a report must never crash
        logger.debug("table changes of %s not judged", source, exc_info=True)
        _s(f"  The changes to the game's data tables couldn't be checked: "
           f"{e}")
    if tables is not None:
        verified += tables.n - tables.lost
        names = ", ".join(tables.tables)
        if tables.lost:
            _s(f"  {tables.lost} of {tables.n} change(s) to the game's data "
               f"tables ({names}) can't be applied on {tables.game}, so "
               f"CDUMM leaves them out:")
            for line in tables.why[:_MOST_LISTED]:
                _s(f"    - {line}")
            if len(tables.why) > _MOST_LISTED:
                _s(f"    ... and {len(tables.why) - _MOST_LISTED} more "
                   f"reason(s)")
        else:
            _s(f"  All {tables.n} change(s) to the game's data tables "
               f"({names}) can be applied on {tables.game}.")

    # Put together by file, like Import does.
    by_file: dict[str, list[dict]] = {}
    for patch in data.get("patches", []):
        game_file = patch.get("game_file", "")
        if not game_file or (tables is not None
                             and game_file in tables.files):
            continue
        changes = [c for c in own_signature(patch) if isinstance(c, dict)]
        if changes:
            by_file.setdefault(game_file, []).extend(changes)

    broken = 0
    for game_file, changes in by_file.items():
        bad, unchecked = _sort_changes(game_file, changes, _s)
        broken += len(bad)
        changes = [c for i, c in enumerate(changes) if i not in bad]
        if not changes:
            continue
        try:
            tried = _try_byte_patches(game_file, changes, game_dir)
        except Exception as e:  # noqa: BLE001 - a report must never crash
            _s(f"  {game_file}: verification error — {e}")
            skipped += len(changes)
            continue
        if tried is None:
            _s(f"  {game_file}: skipped (not found in PAMTs)")
            skipped += len(changes)
            continue
        lost, relocated, names_known = tried
        mismatched += len(lost)
        for i, c in enumerate(changes):
            if i not in lost:
                if id(c) in unchecked:
                    skipped += 1
                else:
                    verified += 1
        _list_lost(game_file, changes, lost, names_known, _s)
        if relocated:
            _s(f"  {relocated} change(s) to {game_file} belong at another "
               f"place in this game version: CDUMM finds them by their "
               f"original bytes.")

    other = broken + (tables.lost if tables is not None else 0)
    if verified or mismatched or other:
        _s(f"  Summary: {verified} verified, {mismatched + other} "
           f"mismatched, {skipped} skipped")
        if mismatched > 0:
            _s(f"  CONCLUSION: {mismatched} byte offset(s) don't match the current game.")
            _s("  This mod was likely built for a different game version.")
            _s("  The mod author needs to update the byte offsets.")
    elif skipped > 0:
        _s(f"  Could not check {skipped} change(s).")
    _s("")


#: How many lost changes, or reasons, of one kind the report lists.
_MOST_LISTED = 20


def _json_mod_name(data: dict, source: str) -> str:
    """The name Import gives a JSON mod."""
    from cdumm.engine.import_handler import (
        _json_mod_display_name,
        prettify_mod_name,
    )
    return prettify_mod_name(str(_json_mod_display_name(
        data, Path(source.replace("\\", "/")).stem or "this mod")))


#: Why the trial run says nothing of a change, by ``_unsafe_change``'s kind.
_UNCHECKED = {
    "insert": "add bytes",
    "unchecked": 'have no "original" bytes',
    "empty": 'have empty "original" bytes',
}


def _sort_changes(game_file: str, changes: list[dict], _s
                  ) -> tuple[set[int], set[int]]:
    """Say which of ``changes`` have a mistake in them, and how many can't be
    held against the game's file. Returns the places of the former in
    ``changes``, and the ids of the latter."""
    from cdumm.engine.runtime_apply import _unsafe_change
    bad: set[int] = set()
    unchecked: dict[int, str] = {}
    for i, c in enumerate(changes):
        fields = ("bytes",) if c.get("type", "replace") == "insert" \
            else ("patched", "original")
        wrong = [f for f in fields if (f in c or f != "original")
                 and not _is_hex(c.get(f), empty=f == "original")]
        if wrong:
            bad.add(i)
            if len(bad) <= _MOST_LISTED:
                _s(f"  ISSUE in {game_file}, change {i + 1}: "
                   f"\"{wrong[0]}\" is missing or isn't hex bytes. That is a "
                   f"mistake in the mod's own file.")
            continue
        kind = _unsafe_change(c)
        if kind in _UNCHECKED:
            unchecked[id(c)] = kind
    if len(bad) > _MOST_LISTED:
        _s(f"  ... and {len(bad) - _MOST_LISTED} more in {game_file}")
    for kind, text in _UNCHECKED.items():
        n = sum(k == kind for k in unchecked.values())
        if n:
            _s(f"  {n} change(s) to {game_file} {text}, so CDUMM can't check "
               f"that they belong there, and may leave this file out.")
    return bad, set(unchecked)


def _is_hex(value, empty: bool) -> bool:
    """Whether ``value`` is bytes as a JSON patch writes them."""
    if not isinstance(value, str) or not (value or empty):
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def _try_byte_patches(game_file: str, changes: list[dict], game_dir: Path
                      ) -> tuple[dict[int, dict], int, bool] | None:
    """Make ``changes`` on a copy of ``game_file``: ``({index of a change
    that isn't made: the patcher's note on it}, how many are made at
    another place, whether record names could be looked up)``. None when
    the game has no such file."""
    from cdumm.engine.json_patch_handler import (
        _apply_byte_patches,
        _build_name_offsets_for_v2,
        _extract_from_paz,
        _find_pamt_entries,
        _find_pamt_entry,
    )
    first = _find_pamt_entry(game_file, game_dir)
    if first is None:
        return None
    marked = [{**c, "_dry_run_token": i} for i, c in enumerate(changes)]
    names = None
    best = None
    # Apply sorts a table's patches by table. Another table of that name is
    # tried only when nothing fits this one.
    for entry in (first, *(_find_pamt_entries(game_file, game_dir)
                           if is_table_path(game_file) else ())):
        if best is not None and entry is first:
            continue
        try:
            content = _extract_from_paz(entry)
            if best is None and any(c.get("entry") for c in changes):
                header = _find_pamt_entry(header_path_for(game_file), game_dir)
                if header is not None:
                    names = _build_name_offsets_for_v2(
                        game_file, bytes(content), _extract_from_paz(header))
        except Exception:
            if best is None:
                raise
            continue
        notes: list[dict] = []
        applied, _missed, relocated = _apply_byte_patches(
            bytearray(content), marked, vanilla_data=bytes(content),
            name_offsets=names, skipped_out=notes)
        got = applied, ({n["_dry_run_token"]: n for n in notes}, relocated,
                        names is not None)
        first_fits = best is None and applied
        if best is None or got[0] > best[0]:
            best = got
        if first_fits or not notes:
            break
    return best[1]


def _list_lost(game_file: str, changes: list[dict], lost: dict[int, dict],
               names_known: bool, _s) -> None:
    """Say which of ``changes`` aren't made (``_try_byte_patches``)."""
    unnamed: list[str] = []
    listed = 0
    for i, note in sorted(lost.items()):
        c = changes[i]
        if note["reason"] == "unresolvable offset" and c.get("entry"):
            unnamed.append(str(c["entry"]))
            continue
        listed += 1
        if listed > _MOST_LISTED:
            continue
        at = f"offset {note['offset']}" if note["offset"] >= 0 \
            else f"change {i + 1}"
        if note["reason"] != "byte mismatch":
            _s(f"  MISMATCH in {game_file} at {at}: {note['reason']}")
            continue
        _s(f"  MISMATCH in {game_file} at {at}:")
        for what, got in (("Expected:", str(note["expected"])),
                          ("Actual:  ", note["actual"])):
            _s(f"    {what} {got[:16]}{'...' if len(got) > 16 else ''}")
        _s(f"    Entry: {c.get('entry', '')}")
        _s("    -> Game file has been updated. Mod needs new offsets.")
    if listed > _MOST_LISTED:
        _s(f"  ... and {listed - _MOST_LISTED} more in {game_file}")
    if unnamed and not names_known:
        _s(f"  {len(unnamed)} change(s) to {game_file} name a record, and "
           f"CDUMM can't look up the records of this file by name.")
    elif unnamed:
        _s(f"  {len(unnamed)} entry name(s) not found in the current")
        _s(f"  game's {game_file} — these records don't exist in your install:")
        for nm in unnamed[:10]:
            _s(f"    - {nm!r}")
        if len(unnamed) > 10:
            _s(f"    ... and {len(unnamed) - 10} more")
        _s("  The mod targets a different game version OR uses fabricated")
        _s("  entry names. Ask the author to regenerate it against your build.")


# ── Crimson Browser manifest diagnosis ────────────────────────────────

def _diagnose_cb_manifest(data: dict, source: str, names: list[str],
                          sections: list[str]) -> None:
    _s = sections.append
    for k in ("id", "title", "author", "version", "format"):
        if k in data:
            _s(f"  {k}: {data[k]}")

    files_dir = data.get("files_dir", "files")
    base = source.rsplit("/", 1)[0] + "/" if "/" in source else ""
    prefix = base + files_dir + "/"
    matching = [n for n in names if n.startswith(prefix)]
    _s(f"  files_dir: '{files_dir}' -> {len(matching)} file(s) found")

    if not matching:
        _s(f"  ISSUE: No files found under '{files_dir}/' directory.")
        _s(f"  FIX: The files_dir in manifest.json may be wrong,")
        _s(f"       or the files are at a different path in the archive.")


def _diagnose_manifest(data: dict, source: str, names: list[str],
                       sections: list[str]) -> None:
    _s = sections.append
    for k in ("title", "author", "version", "description", "format", "id"):
        if k in data:
            _s(f"  {k}: {data[k]}")
    _s(f"  Keys: {', '.join(data.keys())}")


# ── PAZ directory structure diagnosis ─────────────────────────────────

def _diagnose_paz_dirs(numbered_dirs: set, names: list[str],
                       game_dir: Path, sections: list[str]) -> None:
    _s = sections.append

    # Known vanilla directories: 0000-0035 (with gaps like 0018)
    vanilla_max = 35
    has_meta = any(n.startswith("meta/") for n in names)

    for d in sorted(numbered_dirs):
        dir_num = int(d)
        paz_in_dir = [n for n in names if n.startswith(d + "/") and n.lower().endswith(".paz")]
        pamt_in_dir = [n for n in names if n.startswith(d + "/") and n.lower().endswith(".pamt")]
        other = [n for n in names if n.startswith(d + "/") and not n.endswith("/")
                 and not n.lower().endswith((".paz", ".pamt"))]

        game_paz_dir = game_dir / d
        exists = game_paz_dir.exists()

        _s(f"  {d}/: {len(paz_in_dir)} .paz, {len(pamt_in_dir)} .pamt, {len(other)} other")

        if dir_num > vanilla_max:
            _s(f"    NOTE: {d}/ is an OVERLAY directory (vanilla goes up to 0035).")
            _s(f"    This is a pre-compiled mod that uses the overlay system.")
            if not has_meta:
                _s(f"    WARNING: No meta/ directory found in the archive.")
                _s(f"    Pre-compiled mods need meta/0.papgt to register the overlay.")
        elif not exists:
            _s(f"    WARNING: Game directory {d}/ does not exist.")
            _s(f"    The mod may target a different game version.")

        if not paz_in_dir and not pamt_in_dir:
            _s(f"    NOTE: No .paz/.pamt files — may be a loose file mod.")

    if has_meta:
        _s(f"  meta/: Pre-compiled PAPGT included")
        papgt_files = [n for n in names if n.lower() == "meta/0.papgt"]
        if not papgt_files:
            _s(f"    WARNING: meta/ directory exists but 0.papgt not found.")
            _s(f"    The PAPGT file is required for the game to load the overlay.")
        # (A copy-pasted "No .paz/.pamt" NOTE used to live here. It
        # read paz_in_dir/pamt_in_dir left over from the LAST loop
        # iteration above, producing a wrong-directory NOTE, and
        # raised NameError when numbered_dirs was empty. The per-
        # directory loop already emits that NOTE where it belongs.)


# ── ASI plugin diagnosis ──────────────────────────────────────────────

def _diagnose_asi(asi_files: list[str], game_dir: Path,
                  sections: list[str]) -> None:
    _s = sections.append
    from cdumm.asi.asi_manager import ASI_LOADER_NAMES, AsiManager
    bin64 = game_dir / "bin64"

    if not AsiManager(bin64).has_loader():
        _s("  WARNING: No ASI Loader found in bin64/ (looked for "
           f"{', '.join(sorted(ASI_LOADER_NAMES))}).")
        _s("  ASI mods won't work without one. On Windows, CDUMM's ASI page")
        _s("  installs it while \"Manage ASI loader\" is on in Settings. If")
        _s("  yours goes by another name, ignore this.")

    for af in asi_files[:10]:
        name = af.rsplit("/", 1)[-1]
        existing = bin64 / name
        if existing.exists():
            _s(f"  {name}: already installed in bin64/")
        else:
            _s(f"  {name}: not yet installed")


# ── Game version check ────────────────────────────────────────────────

def _check_game_version(game_dir: Path, db_path: Path,
                        sections: list[str]) -> None:
    _s = sections.append
    _s("--- Game Version ---")
    try:
        # Plain read-only sqlite3 access. This diagnostic only reads
        # two values; constructing a full Database + initialize()
        # here ran the whole schema/migration pipeline (and could
        # create a brand-new DB file) just for two SELECTs.
        import sqlite3
        db_file = Path(db_path)
        if not db_file.exists():
            _s("  Could not check game version: database not found "
               f"at {db_file}")
            return
        conn = sqlite3.connect(str(db_file))
        try:
            # Check if snapshot exists
            snap_count = conn.execute(
                "SELECT COUNT(*) FROM snapshots").fetchone()[0]
            fp_row = conn.execute(
                "SELECT value FROM config WHERE key = "
                "'game_version_fingerprint'").fetchone()
            fp = fp_row[0] if fp_row else None
        finally:
            conn.close()

        if snap_count == 0:
            _s("  No vanilla snapshot found.")
            _s("  Run 'Rescan' after verifying game files through Steam.")
        else:
            _s(f"  Vanilla snapshot: {snap_count} files indexed")

        # Check game version fingerprint
        if fp:
            from cdumm.engine.version_detector import detect_game_version
            current = detect_game_version(game_dir)
            if current and current != fp:
                _s("  WARNING: Game has been updated since last snapshot.")
                _s("  Some mods may be incompatible. Consider rescanning.")
            elif current:
                _s("  Game version matches snapshot.")
    except Exception as e:
        _s(f"  Could not check game version: {e}")


# ── Folder analysis ──────────────────────────────────────────────────

def _diagnose_folder_contents(folder: Path, game_dir: Path, db_path: Path,
                              sections: list[str]) -> None:
    """Analyze a folder-based mod."""
    _s = sections.append
    all_files = [f for f in folder.rglob("*") if f.is_file()]

    # Categorize
    extensions = {}
    for f in all_files:
        ext = f.suffix.lower() or "(no extension)"
        extensions[ext] = extensions.get(ext, 0) + 1

    _s("--- File Structure ---")
    for ext, count in sorted(extensions.items(), key=lambda x: -x[1])[:10]:
        _s(f"  {ext}: {count} file(s)")
    _s("")

    # Check for JSON patches
    json_files = [f for f in all_files if f.suffix.lower() == ".json"]
    for jf in json_files:
        try:
            with open(jf, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and "patches" in data:
                _s("--- Format Detection ---")
                _s(f"Detected: JSON Patch mod ({jf.name})")
                _diagnose_json_patch(data, jf.name, game_dir, sections)
        except Exception:
            pass

    # Check for manifest/modinfo
    for name in ("manifest.json", "modinfo.json"):
        mf = folder / name
        if not mf.exists():
            # Search one level deep
            for sub in folder.iterdir():
                if sub.is_dir():
                    candidate = sub / name
                    if candidate.exists():
                        mf = candidate
                        break
        if mf.exists():
            try:
                with open(mf, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    _s(f"--- Format Detection ---")
                    _s(f"Found: {name}")
                    rel_names = [str(f.relative_to(folder)) for f in all_files]
                    if "files_dir" in data:
                        _s(f"Detected: Crimson Browser mod")
                        _diagnose_cb_manifest(data, str(mf.relative_to(folder)),
                                              rel_names, sections)
                    else:
                        _diagnose_manifest(data, str(mf.relative_to(folder)),
                                           rel_names, sections)
            except Exception:
                pass

    # Check for numbered directories
    numbered = [d for d in folder.iterdir()
                if d.is_dir() and d.name.isdigit() and len(d.name) == 4]
    if numbered:
        rel_names = [str(f.relative_to(folder)).replace("\\", "/") for f in all_files]
        _s("--- Format Detection ---")
        _s(f"Detected: PAZ directory mod ({[d.name for d in numbered]})")
        _diagnose_paz_dirs({d.name for d in numbered}, rel_names, game_dir, sections)

    _s("")
    _check_game_version(game_dir, db_path, sections)
