import contextlib
import contextvars
import functools
import inspect
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from cdumm.engine import mod_companions
from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.engine.delta_engine import generate_delta, get_changed_byte_ranges, save_delta
from cdumm.engine.mod_json import (
    NotAMod, plain_details, plain_text, stored_name, usable_mod,
)
from cdumm.engine.new_game_files import NO_SUCH_FILE
from cdumm.platform import IS_LINUX, IS_MACOS, IS_WINDOWS, python3_launcher_command
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.storage.database import Database

if TYPE_CHECKING:
    from cdumm.storage.config import Config

logger = logging.getLogger(__name__)


def _cfg_for(db):
    """A Config for ``db`` so helpers honour a custom CDMods root.

    ``convert_to_paz_mod`` resolves the vanilla snapshot through
    ``get_cdmods_root(config, game_dir)``; called without a config it
    silently falls back to ``<game>/CDMods`` and ignores the location
    the user actually chose. GitHub #414.
    """
    if db is None:
        return None
    from cdumm.storage.config import Config as _Config
    try:
        return _Config(db)
    except Exception:            # noqa: BLE001 - never fail an import on this
        return None

SCRIPT_TIMEOUT = 60  # seconds

# The game ships numbered data directories 0000-0035 (inclusive).
# Used wherever CDUMM enumerates the vanilla game-data dirs (script
# sandbox copies, fallback backups). Anything above 0035 is a
# mod-installed dir, never vanilla.
_GAME_DATA_DIR_RANGE = range(36)

# Top-level folders of the game's virtual file system: the first path
# segment of every file in the vanilla PAMTs that sits in a folder,
# measured on game 2.06.1 (all numbered dirs, plus dlc/dlc_01, which adds
# no new ones; the only other first segment is the root file
# paconfig.txt). A mod folder with one of these names can be part of a
# game path (ui/texture/...) rather than a wrapper: see
# _is_game_vfs_folder.
_GAME_VFS_ROOT_FOLDERS = frozenset({
    "actionchart", "aiscript", "character", "effect", "gamedata",
    "leveldata", "material", "miscellaneous", "object", "renderpass",
    "sequencer", "shadercache__", "sound", "soundcommon", "technique",
    "texture", "tree", "ui",
})

# Right after a top-level folder, texture/ is the only one of those folders
# the vanilla VFS has, and only after these five (2.06.1). No vanilla path
# repeats its first folder (ui/ui/...). Deeper in a path other pairs do
# occur (object/tree/..., material/object/...), but _is_game_vfs_folder
# only looks at the folder right after the first.
_GAME_VFS_FOLDERS_HOLDING_TEXTURE = frozenset({
    "character", "effect", "object", "tree", "ui",
})


def _is_game_vfs_folder(name: str, dds_rel_paths) -> bool:
    """Whether a mod's single top-level folder ``name`` is part of the game
    path of the ``.dds`` files under it, rather than a wrapper to strip.

    ``dds_rel_paths`` are those files' paths relative to the folder,
    ``/``-separated. The folder is a game folder when it is named after
    one and some ``.dds`` under it goes on the way a vanilla path can: into
    a file or a folder that isn't a game folder (``ui/icons/a.dds``), or
    into ``texture/`` where the game has one (``ui/texture/a.dds``). When
    every ``.dds`` goes on into a game folder the game never nests there
    (``UI/ui/...``, ``Texture/character/...``), the folder is a wrapper that
    shares a game folder's name. With no ``.dds`` under it, it is treated as
    a wrapper too (``Sound.zip`` holding ``Sound/fix_audio.bat``).
    """
    folder = name.lower()
    if folder not in _GAME_VFS_ROOT_FOLDERS:
        return False
    for rel in dds_rel_paths:
        nxt = rel.split("/", 1)[0].lower()
        if nxt not in _GAME_VFS_ROOT_FOLDERS:
            return True
        if nxt == "texture" and folder in _GAME_VFS_FOLDERS_HOLDING_TEXTURE:
            return True
    return False


def _open_zip_utf8(zip_path) -> "zipfile.ZipFile":
    """Open a zip decoding non-UTF8-flagged member names as UTF-8.

    The zip spec says member names without the UTF-8 flag bit are
    cp437, and that is what zipfile defaults to. Plenty of Windows
    archiving tools write UTF-8 names WITHOUT setting the flag, so
    non-ASCII names (CJK mod folders especially) extract as cp437
    mojibake. metadata_encoding (Python 3.11+) applies ONLY to
    non-flagged names; correctly flagged archives always decode as
    UTF-8 and are unaffected. If the non-flagged names are NOT valid
    UTF-8 (a genuine cp437/ANSI-named archive), the strict decode
    raises at open, and we fall back to the cp437 default so those
    archives keep working exactly as before.
    """
    if sys.version_info < (3, 11):
        # metadata_encoding was added in Python 3.11; on 3.10 it raises
        # TypeError (not UnicodeDecodeError), which the handler below
        # would not catch. Fall back to zipfile's cp437 default (the
        # documented pre-3.11 behaviour) so imports keep working on 3.10.
        return zipfile.ZipFile(zip_path)
    try:
        return zipfile.ZipFile(zip_path, metadata_encoding="utf-8")
    except UnicodeDecodeError:
        return zipfile.ZipFile(zip_path)


def _extractall_collapsing_wrapper(
        zf: "zipfile.ZipFile", dest, archive_stem: "str | None" = None) -> None:
    """Extract a zip to ``dest``, collapsing a single redundant top-level
    wrapper directory so long member paths don't blow past Windows'
    260-char MAX_PATH.

    DMM's Mod Builder exports each mod as ``ModName/ModName.json`` inside
    ``ModName.zip`` — the json nested in a folder of the same (~100-char)
    name. Under the extraction-staging path that doubled name pushes the
    full path past 260 characters, so ``extractall`` fails with
    ``[Errno 2] No such file or directory`` while importing the *bare*
    json works fine (falobos76, GitHub #191). Collapsing the wrapper keeps
    every extracted path short enough for the rest of the import pipeline,
    which walks and reads these files with ordinary (non-extended) paths.

    The wrapper is stripped ONLY when it is the DMM self-named shape: a
    single top-level directory whose name equals the archive's own stem
    (``ModName.zip`` → ``ModName/``). That is deliberately narrow — a
    generic single top-level folder like ``ui/`` inside ``DarkUI.zip`` is
    meaningful (its members target ``ui/menu.css`` etc.) and must survive,
    so it is NOT collapsed. The same holds when the archive itself is
    named after a game folder and that folder is part of its textures'
    game path (``ui/texture/a.dds`` inside ``ui.zip``; see
    ``_is_game_vfs_folder``). A self-named wrapper that only shares a game
    folder's name (``Sound/fix_audio.bat`` inside ``Sound.zip``,
    ``UI/ui/...`` inside ``UI.zip``) is still collapsed. Without an
    ``archive_stem`` to match against, nothing is collapsed. Zips that
    don't match extract exactly as before.
    """
    tops: set[str] = set()
    has_subpaths = False
    dds_under_top: list[str] = []
    for name in zf.namelist():
        p = name.replace("\\", "/").lstrip("/")
        if not p:
            continue
        parts = p.split("/", 1)
        tops.add(parts[0])
        if len(parts) > 1 and parts[1]:
            has_subpaths = True
            if parts[1].lower().endswith(".dds"):
                dds_under_top.append(parts[1])

    strip = None
    if len(tops) == 1 and has_subpaths and archive_stem:
        top = next(iter(tops))
        is_paz_dir = top.isdigit() and len(top) == 4
        is_vfs_root = _is_game_vfs_folder(top, dds_under_top)
        if (not is_paz_dir and not is_vfs_root
                and top.lower() == archive_stem.strip().lower()):
            strip = top + "/"

    from cdumm.engine.safe_extract import (
        ArchiveTraversalError,
        UnsafeArchivePathError,
        _is_zip_symlink,
        normalize_zip_member_name,
        safe_extract_zip,
        validate_member_path,
        win_long_path,
    )

    if strip is None:
        safe_extract_zip(zf, dest)
        return

    logger.info(
        "Import: collapsing redundant top-level folder %r to keep "
        "extraction paths under the Windows 260-char limit (#191).", strip)
    dest_path = Path(dest)
    dest_path.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_path.resolve()
    for info in zf.infolist():
        if _is_zip_symlink(info):
            raise UnsafeArchivePathError(
                f"Refusing symlink member in zip archive: {info.filename!r}"
            )
        if info.is_dir():
            continue
        rel = normalize_zip_member_name(info.filename)
        # Validate original member path before stripping wrapper too.
        try:
            validate_member_path(dest_resolved, rel)
        except ArchiveTraversalError:
            logger.warning(
                "Skipping zip archive member with path traversal: %r",
                info.filename,
            )
            continue
        if rel.startswith(strip):
            rel = rel[len(strip):]
        if not rel:
            continue
        try:
            out = validate_member_path(dest_resolved, rel)
        except ArchiveTraversalError:
            logger.warning(
                "Skipping zip archive member with path traversal: %r",
                info.filename,
            )
            continue
        if out == dest_resolved:
            raise UnsafeArchivePathError(
                f"Archive file member resolves to destination root: {info.filename!r}"
            )
        os.makedirs(win_long_path(out.parent), exist_ok=True)
        with zf.open(info) as src, open(win_long_path(out), "wb") as dst:
            shutil.copyfileobj(src, dst)


import time

# Thread-local progress callback for import operations.
# Set by ImportWorker before calling import functions.
import threading
_progress_local = threading.local()

def set_import_progress_cb(cb):
    _progress_local.cb = cb

def _emit_progress(pct, msg):
    cb = getattr(_progress_local, 'cb', None)
    if cb:
        cb(pct, msg)


# Script-execution consent flag (audit C1/import, 2026-06-10). The
# worker process sets this per import command from the GUI's explicit
# --allow-scripts flag, which only exists after the user confirmed the
# "this mod wants to run a script" prompt. Every routing path that
# would execute a dropped script funnels through import_from_script,
# which checks this. Process-global is safe: each worker process
# handles one import command, and batch mode never grants consent.
_allow_scripts_flag = False


def set_allow_scripts(allowed: bool) -> None:
    global _allow_scripts_flag
    _allow_scripts_flag = bool(allowed)


@contextlib.contextmanager
def import_staging_dir(game_dir: Path, config: "Config | None" = None):
    """Yield a unique extraction-staging directory under
    game_dir/CDMods/_import_staging/<uuid>/.

    Bug E (Nexus 2026-05-03, unqltango): bare tempfile.TemporaryDirectory()
    lands the extraction in %TEMP% on C:/, which fails with WinError 112
    for large mods (Kliff Female Voice, P3rdpc 130MB, etc.) when C:/ is
    near full but the game drive has space. Anchoring staging under the
    game install means extraction lives on the same drive that will hold
    the imported mod's deltas/sources, so disk-space pressure tracks
    install location.

    Falls back to system temp if the game CDMods dir cannot be created
    (read-only mount, permission issue) so callers don't fail outright.
    """
    base = get_cdmods_root(config, game_dir) / "_import_staging"
    try:
        base.mkdir(parents=True, exist_ok=True)
        # 8 hex characters, not 32: everything after extraction opens
        # these files by plain path, so each character here counts against
        # Windows' 260-character limit on a machine without long paths
        # (GitHub #570: 266 with the full uuid, 242 with this).
        staging = base / uuid.uuid4().hex[:8]
        staging.mkdir(exist_ok=False)
    except OSError as e:
        logger.warning(
            "import_staging_dir: cannot create %s (%s); falling back "
            "to system temp. Large mods may hit WinError 112.",
            base, e)
        with tempfile.TemporaryDirectory() as fallback:
            yield fallback
        return

    try:
        yield str(staging)
    finally:
        try:
            shutil.rmtree(staging, ignore_errors=True)
        except Exception as e:
            logger.debug(
                "import_staging_dir: cleanup of %s failed: %s",
                staging, e)


def cleanup_import_staging(game_dir: Path,
                           config: "Config | None" = None) -> int:
    """Delete leftover extraction folders under CDMods/_import_staging/.

    Each import extracts into a fresh <uuid> subfolder there and removes
    it when done — but a crash or force-kill mid-import leaves the
    extracted archive behind, and repeated experimenting accumulates
    tens of GB (GitHub #371, SyDant: +25 GB). Nothing ever reads a
    staging folder after its import ends, and the GUI holds the
    single-instance .gui_lock when this runs at startup, so no import
    can be in flight.

    Returns the number of bytes freed (0 when there was nothing).
    """
    try:
        base = get_cdmods_root(config, game_dir) / "_import_staging"
    except Exception:
        return 0
    if not base.is_dir():
        return 0
    freed = 0
    for child in base.iterdir():
        try:
            if child.is_dir():
                size = sum(f.stat().st_size for f in child.rglob("*")
                           if f.is_file())
            else:
                size = child.stat().st_size
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            if not child.exists():
                freed += size
        except OSError as e:
            logger.debug("cleanup_import_staging: skipping %s: %s", child, e)
    if freed:
        logger.info("cleanup_import_staging: freed %.1f MB from %s",
                    freed / 1048576, base)
    return freed


def _validate_modified_pamt(modified_bytes: bytes, rel_path: str) -> None:
    """Parse ``modified_bytes`` as a PAMT to validate it before import.

    v3.1.7.1 hotfix for issues #37 and #38: the previous implementation
    wrote bytes to ``NamedTemporaryFile(suffix=".pamt")`` which
    produced paths like ``tmpXXXXXXXX.pamt``. ``parse_pamt`` then tried
    ``int(pamt_stem)`` on ``tmpXXXXXXXX`` — a ValueError that
    false-positived valid mods as corrupt.

    Fix: write to a TemporaryDirectory using the real basename from
    ``rel_path`` (e.g. ``0.pamt``) so the stem is numeric. Raises
    ``ValueError`` on genuinely corrupt PAMTs; returns None on success.
    """
    import os as _os
    from cdumm.archive.paz_parse import parse_pamt
    basename = _os.path.basename(rel_path.replace("\\", "/"))
    # Fall back to '0.pamt' if rel_path somehow lacks a basename — the
    # '0' stem keeps int() happy.
    if not basename or not basename.lower().endswith(".pamt"):
        basename = "0.pamt"
    with tempfile.TemporaryDirectory(prefix="cdumm_pamt_validate_") as tmpdir:
        tmp_path = _os.path.join(tmpdir, basename)
        with open(tmp_path, "wb") as f:
            f.write(modified_bytes)
        try:
            parse_pamt(tmp_path)
        except ValueError as err:
            raise ValueError(
                f"Mod ships a corrupt {rel_path}: {err}. "
                "The PAMT can't be parsed. Re-download the mod from "
                "its source — the archive is damaged.") from err


def _next_priority(db: Database) -> int:
    """Get the next available priority value for a new mod."""
    cursor = db.connection.execute("SELECT COALESCE(MAX(priority), 0) + 1 FROM mods")
    return cursor.fetchone()[0]


def _still_installed_note(existing_mod_id: int | None) -> str:
    """Tail for an update/reimport error: the old version was not touched."""
    if not existing_mod_id:
        return ""
    return " The previously installed version is still installed."


_NO_MOD_FOUND = "This doesn't look like a CDUMM-supported mod."


def _tells_no_mod(importer: Callable) -> Callable:
    """``importer``, with ``NotAMod`` as the error of its result."""
    @functools.wraps(importer)
    def run(*args, **kwargs):
        try:
            return importer(*args, **kwargs)
        except NotAMod as e:
            path = args[0] if args else next(iter(kwargs.values()))
            result = ModImportResult(Path(path).stem)
            result.error = f"{e}" + _still_installed_note(
                kwargs.get("existing_mod_id"))
            return result
    return run


def _json_mod_display_name(jp_data: dict, fallback: str) -> str:
    """Pick the best human display name for a JSON-patch mod.

    JMM spec nests title under 'modinfo.title'; older/simpler mods put
    'name' or 'title' at the top level. Read all four in priority order
    so Dark Mode Map doesn't get stuck with its zip filename.
    """
    mi = plain_details(jp_data.get("modinfo"))
    jp_data = plain_details(jp_data)
    return (mi.get("title")
            or mi.get("name")
            or jp_data.get("title")
            or jp_data.get("name")
            or fallback)


def _json_mod_modinfo(jp_data: dict) -> dict:
    """Build the canonical modinfo dict for a JSON-patch mod.

    Merges modinfo.* with top-level equivalents so the DB row carries
    title/version/author/description regardless of which style the mod
    author used.
    """
    mi = plain_details(jp_data.get("modinfo"))
    jp_data = plain_details(jp_data)
    return {
        "name": (mi.get("title") or mi.get("name")
                 or jp_data.get("title") or jp_data.get("name")),
        "version": mi.get("version") or jp_data.get("version"),
        "author": mi.get("author") or jp_data.get("author"),
        "description": (mi.get("description")
                        or jp_data.get("description")),
    }


def _pick_cb_display_name(manifest_id: str | None, archive_stem: str) -> str:
    """Choose a user-facing display name for a Crimson Browser mod.

    CB's manifest.id is a machine identifier (e.g. "my_cool_hud_v1").
    Authors sometimes set it to a lazy placeholder like "mm" or "test"
    and forget to change it, then the Nexus-parsed archive filename
    (e.g. "Witcher HUD-1432-1-...") carries the real display name.

    Heuristic: trust manifest.id only when it looks intentional:
      * contains a space, OR
      * is ≥ 5 chars, OR
      * has mixed case.
    Otherwise fall back to prettify_mod_name(archive_stem).

    Empty archive_stem defeats the fallback; keep id in that case
    (better something than nothing).
    """
    mid = (manifest_id or "").strip()
    stem = (archive_stem or "").strip()

    def _looks_intentional(s: str) -> bool:
        if not s:
            return False
        if " " in s:
            return True
        if len(s) >= 5:
            return True
        if s != s.lower() and s != s.upper():
            return True   # mixed case
        return False

    if _looks_intentional(mid):
        return mid
    if stem:
        pretty = prettify_mod_name(stem)
        return pretty or mid or stem
    return mid


def prettify_mod_name(raw: str) -> str:
    """Clean up a raw mod name for display.

    - Strip NexusMods IDs and timestamps (e.g. '-934-2-1775958271')
    - Strip version suffixes (e.g. 'v1.2', 'v0.3.1', '1.03.00')
    - Split CamelCase (e.g. 'CDLootMultiplier' -> 'CD Loot Multiplier')
    - Replace underscores, hyphens, dots with spaces
    - Title case
    - Collapse whitespace
    """
    import re
    name = (plain_text(raw) or "").strip()

    # #151 last-line defense: if the caller handed us a path stem
    # coming from one of CDUMM's own mkdtemp() calls, that's always
    # wrong for a user-facing mod name. Butanokaabii reported
    # 'Cdumm Variant 2yfxupya' landing on a mod card when the
    # variant-picker pre-extract at fluent_window.py:2428 leaked to
    # the worker. Return a generic placeholder so the user sees a
    # noticeable "please rename me" label instead of the internal
    # tmp-dir stem. Upstream fix still needed in fluent_window.py;
    # this guards against any future path that routes here.
    _CDUMM_TMP_PREFIXES = (
        "cdumm_variant_", "cdumm_swap_",
        "cdumm_cfg_", "cdumm_preset_",
    )
    _stem_lc = name.lower()
    if any(_stem_lc.startswith(p) for p in _CDUMM_TMP_PREFIXES):
        logger.warning(
            "prettify_mod_name: refusing to surface internal tmp-dir "
            "stem %r — caller should have passed a real archive name",
            raw)
        return "Imported Mod"

    # Strip file extensions
    for ext in ('.zip', '.7z', '.rar', '.json', '.bsdiff'):
        if name.lower().endswith(ext):
            name = name[:-len(ext)]

    # Strip NexusMods suffix: -{digits}-{version}-{10-digit timestamp}
    name = re.sub(r'-\d+-[\w.-]+-\d{10,}$', '', name)

    # Strip embedded version attached to word: 'Flightv2.5' -> 'Flight', 'Mod_v2' -> 'Mod_'
    name = re.sub(r'[_\s.-]*v\d+[\.\d]*(?=[\s_.\-]|$)', '', name, flags=re.IGNORECASE)
    # Strip '.v.N' patterns: 'Ragdoll.v.2' -> 'Ragdoll'
    name = re.sub(r'\.v\.\d+', '', name)

    # Strip trailing version patterns: v1.2, v1.2.3, (1.03.00), _v2
    name = re.sub(r'[\s_.\-]*[(\[]?v?\d+\.\d+[\.\d]*[)\]]?\s*$', '', name, flags=re.IGNORECASE)
    name = re.sub(r'[\s_.\-]*\(\d+[\.\d]*\)\s*$', '', name)
    # Strip trailing 'vN.N.N' or 'vN': 'Wing v4' -> 'Wing', 'Rush v0.2.2' -> 'Rush'
    name = re.sub(r'\s+v\d+[\.\d]*\s*$', '', name, flags=re.IGNORECASE)
    # Strip trailing pure numbers: 'MEGA STACKS 999999' -> 'MEGA STACKS'
    name = re.sub(r'\s+\d{3,}\s*$', '', name)
    # Strip trailing single/double digit glued to word: 'Wing4' -> 'Wing', 'ModV2' -> 'Mod'
    name = re.sub(r'(?<=[a-zA-Z])\d+\s*$', '', name)
    # Strip trailing multiplier suffixes: '20x', 'x10', '10x'
    name = re.sub(r'\s+\d+x\s*$', '', name, flags=re.IGNORECASE)
    name = re.sub(r'\s+x\d+\s*$', '', name, flags=re.IGNORECASE)

    # Strip middle version-like segments: '1.03.00' in 'glider-stamina-1.03.00-100pct'
    name = re.sub(r'[\s_-]+\d+\.\d+\.\d+[\s_-]*', ' ', name)
    # Strip trailing version segment: 'Trimmer 1.03.00' -> 'Trimmer'
    name = re.sub(r'\s+\d+\.\d+[\.\d]*\s*$', '', name)

    # Split CamelCase: 'CDLootMultiplier' -> 'CD Loot Multiplier'
    name = re.sub(r'([a-z])([A-Z])', r'\1 \2', name)
    name = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', name)

    # Replace separators with spaces
    name = name.replace('_', ' ').replace('-', ' ')
    # Replace dots with spaces only if not between digits
    name = re.sub(r'\.(?!\d)', ' ', name)
    name = re.sub(r'(?<!\d)\.', ' ', name)

    # Collapse whitespace
    name = re.sub(r'\s+', ' ', name).strip()

    # Title case everything. Only keep 2-3 letter acronyms uppercase (CD, UI, QTE, NPC, LOD)
    _ACRONYMS = {'cd', 'ui', 'qte', 'npc', 'lod', 'hud', 'dds', 'asi', 'dll', 'fps', 'fov', 'dps'}
    words = []
    for word in name.split():
        wl = word.lower()
        if wl in _ACRONYMS:
            words.append(word.upper())
        elif wl in ('x2', 'x3', 'x5', 'x10', 'x20', 'x50', 'x100'):
            words.append(wl)
        else:
            words.append(word.capitalize())

    return ' '.join(words)


class ModImportResult:
    """Result of importing a mod."""

    def __init__(self, name: str, mod_type: str = "paz") -> None:
        self.name = prettify_mod_name(name)
        self.mod_type = mod_type
        self.changed_files: list[dict] = []  # [{file_path, delta_path, byte_start, byte_end}]
        self.error: str | None = None
        # ``info`` is for non-fatal diagnostic text — surfaced to the
        # user as a yellow InfoBar instead of a red error toast.
        # Used by importers that successfully recognize a mod but want
        # to flag a partial-apply state (e.g., Format 3 with mixed
        # supported / skipped intents). UI worker treats only ``error``
        # as fatal; ``info`` is shown alongside the success path.
        self.info: str | None = None
        self.health_issues: list = []  # list[HealthIssue] from mod_health_check
        self.mod_id: int | None = None
        self.asi_staged: list[str] = []  # ASI file paths staged for GUI-side install
        # Set (to the script filename) when the import was refused
        # because it would execute a script and the caller did not
        # pass allow_scripts=True. The GUI turns this into an explicit
        # consent prompt and re-imports with consent on approval.
        self.needs_script_consent: str | None = None
        # True when the mod's own game content was recognised and refused,
        # so a bundled .asi must not turn the error into "this archive
        # only shipped loader files".
        self.content_refused: bool = False
        # Files of a byte patch the import left out and named in ``info``
        self.skipped_files: list[dict] = []
        # Format 3 changes the importer recognised but can't write yet
        # (named in ``info``).
        self.skipped_intents: int = 0
        # What the archive held besides this card (_shipped_with).
        self.companion_files: set[tuple[str, str]] = set()
        # The kinds of those where a file may belong to a card of the old
        # version, but which can't be told (mod_companions.Claim.unsure).
        self.unsure_kinds: set[str] = set()
        # The mod whose update this is, where the file that went on this
        # card isn't the one that mod's own card came from.
        self.companions_of: int | None = None
        # The new version has nothing for the mod's own card, or it can't
        # be told what.
        self.primary_gone: bool = False
        self.primary_unsure: bool = False
        # Why game files next to a JSON patch stay out (path: reason).
        self.left_why: dict[str, str] = {}
        # New textures the mod's texture list names (_textures_listed).
        self.listed_textures: list[str] = []


def unreadable_folder_message(path: Path) -> str | None:
    """What to tell the player when a dropped folder, or one inside it,
    can't be listed; None when all can, or ``path`` is no folder. Without
    the check some steps of an import raise on such a folder and others
    leave its files out without a word."""
    errors: list[OSError] = []
    if os.path.isdir(path):
        seen: set[str] = set()
        for folder, below, _files in os.walk(path, onerror=errors.append):
            if errors:
                break
            # os.walk goes into Windows junctions. One that leads back up
            # was walked until its path was too long to be read.
            real = os.path.realpath(folder)
            if real in seen:
                below.clear()
            seen.add(real)
    if not errors:
        return None
    logger.warning("Import: can't read %s: %s", path, errors[0])
    name = Path(errors[0].filename or path).name
    return (f"CDUMM can't read {name}. Check that you can open it, then "
            "drop the mod again.")


def _name_unstaged_files(root: Path, limit: int = 5) -> str:
    """The files of a loose-loader archive that staging left behind (data
    folders, .json / .toml configs), as a short list. Documentation, OS
    clutter and mod metadata are not named."""
    from cdumm.asi.asi_manager import (
        _DOC_DIRS, SKIP_DOCUMENTATION, _is_junk, _skip_reason_for)
    names = []
    for f in sorted(root.rglob("*")):
        parts = f.relative_to(root).parts
        if (not f.is_file() or _is_junk(parts) or "_asi_staging" in parts
                or f.name.lower() in ("modinfo.json", "mod.json")
                or any(p.lower() in _DOC_DIRS for p in parts[:-1])
                or _skip_reason_for((f.name,)) == SKIP_DOCUMENTATION):
            continue
        names.append("/".join(parts))
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        shown += f" (+{len(names) - limit})"
    return shown


def _bare_loose_loader_result(result, staged, game_dir: Path,
                              extracted: Path | None = None) -> None:
    """Settle the result of an archive that shipped only loose loader
    files (.asi / .addon64, plus their .ini): no PAZ patches, JSON
    intents or other game data (GitHub #120).

    Where the game can load them, that is a successful import: clear the
    "no recognized content" error and say what the GUI will install from
    ``result.asi_staged``; files still in ``extracted`` were not staged,
    so name them too. On the native macOS game it can't
    (:func:`cdumm.asi.asi_manager.asi_supported`), so the archive imported
    nothing: keep it an error that names the skipped files, drop the
    staged copies and their staging folder, and leave nothing for the GUI
    to install.
    """
    from cdumm.asi.asi_manager import asi_supported
    staged = [Path(p) for p in staged]
    if asi_supported(game_dir):
        result.error = None
        result.info = (
            f"Imported {len(staged)} loose loader file(s) "
            f"into bin64 ("
            f"{', '.join(sorted({p.suffix.lstrip('.') for p in staged}))}"
            f"). This archive did not ship any PAZ patches, "
            f"JSON intents, or other game data."
        )
        left = _name_unstaged_files(extracted) if extracted else ""
        if left:
            result.info += (
                f" Not installed: {left}. If the plugin needs these files, "
                f"extract the archive and drop the extracted folder.")
        return
    names = sorted(p.name for p in staged
                   if p.suffix.lower() in (".asi", ".addon64"))
    result.error = (
        f"Not installed: {', '.join(names)}. ASI plugins and ReShade "
        f"addons are Windows DLLs, and the native macOS game can't load "
        f"them, so nothing was copied into the game folder. This archive "
        f"had nothing else to import.")
    result.info = None
    result.asi_staged = []
    for parent in {p.parent for p in staged}:
        if parent.parent.name == "_asi_staging":
            shutil.rmtree(parent, ignore_errors=True)


def gather_loose_loaders(paths: list, deltas_dir: Path) -> tuple:
    """Put the loose-loader files of one import (``.asi`` / ``.addon64``
    plugins and ``.ini`` configs) in one staging folder, so they install as
    one mod with one install record.

    ``paths`` names files the worker staged, plus plugins the variant
    picker found elsewhere in the drop; bin64 holds one file per name, so
    the first of a name is used. A plugin from outside the worker's staging
    folder brings its matching .ini and any ASI loader DLL beside it.

    Returns ``(folder, left)``: the worker's own staging folder when that
    holds them all, else a new one under ``deltas_dir/_asi_staging/``; and
    what stayed behind next to a plugin, as ``AsiManager.last_skipped``
    lists it. ``(None, [])`` when no file is there."""
    import shutil
    import uuid as _uuid

    from cdumm.asi.asi_manager import (
        ASI_LOADER_NAMES, AsiManager, _is_loose_loader_file, _is_matching_ini)
    first: dict[str, Path] = {}
    for p in map(Path, paths):
        if p.is_file():
            first.setdefault(p.name.lower(), p)
    if not first:
        return None, []

    def _is_staged(folder: Path) -> bool:
        return folder.parent.name == "_asi_staging"

    parents = {p.parent for p in first.values()}
    if len(parents) == 1 and _is_staged(next(iter(parents))):
        return next(iter(parents)), []
    left: list = []
    stage = deltas_dir / "_asi_staging" / _uuid.uuid4().hex
    stage.mkdir(parents=True)
    for p in first.values():
        shutil.copy2(p, stage / p.name)
    for p in first.values():
        if _is_staged(p.parent) or not _is_loose_loader_file(p.name):
            continue
        left += AsiManager.left_by_single_file(p)
        for f in p.parent.iterdir():
            if (f.is_file() and not (stage / f.name).exists()
                    and (_is_matching_ini(f, p.stem)
                         or f.name.lower() in ASI_LOADER_NAMES)):
                shutil.copy2(f, stage / f.name)
    return stage, left


def install_companion_asis(extract_dir: Path, asi_mgr,
                           on_refused=None, on_skipped=None) -> list:
    """Install any .asi files found anywhere under `extract_dir`.

    Used by the variant-pack import path (which extracts the zip
    itself and never goes through `import_from_zip`). Without this,
    mixed zips that ship `.asi` alongside JSON variants would import
    the JSONs but leave the ASI uninstalled.

    Bug from ZapZockt 2026-04-26 (GitHub #49, Character Creator v4.9):
    the zip ships CharacterCreator.asi + multiple FemaleAnimations.json
    files. The picker handled the JSONs; the ASI was silently dropped.

    Stages only the `.asi` plus its same-stem companion `.ini`
    (e.g. `Foo.asi` + `Foo.ini`) into a curated subdir before calling
    `asi_mgr.install`. Passing the raw extract_dir would let
    AsiManager rglob and sweep every `.ini` in the tree, including
    JSON-variant config .ini files that don't belong in bin64.

    Returns whatever `asi_mgr.install` returns (list of installed
    plugin identifiers), or `[]` if no ASIs were present.

    On the native macOS game `asi_mgr.install` refuses (the plugins
    can't load there): nothing is copied, `on_refused` (if given) is
    called with the names of the .asi / .addon64 files that were
    skipped, and `[]` is returned. `on_skipped` (if given) is called with
    `asi_mgr.last_notes` when there is something to tell the user (files
    left out, another mod's plugin replaced).
    """
    from cdumm.asi.asi_manager import AsiUnsupportedError
    if not extract_dir or not Path(extract_dir).is_dir():
        return []
    extract_dir = Path(extract_dir)
    asi_files = [p for p in extract_dir.rglob("*.asi") if p.is_file()]
    # GitHub #120 OneBluePumpkin: ReShade addons (.addon64) live in
    # bin64 alongside ASI plugins and import through the same staging
    # path. Pick them up here so a mixed zip (Format 3 + .addon64, or
    # bare .addon64 only) does not silently drop the addon.
    addon64_files = [
        p for p in extract_dir.rglob("*.addon64") if p.is_file()]
    if not asi_files and not addon64_files:
        return []
    try:
        import tempfile as _tmp
        import shutil as _sh
        staging = Path(_tmp.mkdtemp(prefix="cdumm_companion_asi_"))
        try:
            for asi in asi_files:
                _sh.copy2(asi, staging / asi.name)
                # Companion .ini: same stem in same directory.
                companion = asi.with_suffix(".ini")
                if companion.is_file():
                    _sh.copy2(companion, staging / companion.name)
            for addon in addon64_files:
                _sh.copy2(addon, staging / addon.name)
            installed = asi_mgr.install(staging) or []
            if on_skipped is not None and asi_mgr.last_notes:
                on_skipped(asi_mgr.last_notes)
            return installed
        finally:
            _sh.rmtree(staging, ignore_errors=True)
    except AsiUnsupportedError as e:
        skipped = sorted(p.name for p in (*asi_files, *addon64_files))
        logger.info("Companion ASIs not installed (%s): %s", e, skipped)
        if on_refused is not None:
            on_refused(skipped)
        return []
    except Exception as e:
        logger.error("install_companion_asis failed for %s: %s",
                     extract_dir, e, exc_info=True)
        return []


def detect_format(path: Path) -> str:
    """Detect import format: 'zip', '7z', 'folder', 'script', 'json_patch',
    'bsdiff', 'parts' (a mod_parts choice file, or a folder with one), or
    'unknown'."""
    from cdumm.engine.mod_parts import PARTS_FILE
    if path.is_dir():
        return "parts" if (path / PARTS_FILE).is_file() else "folder"
    if path.name == PARTS_FILE:
        return "parts"
    suffix = path.suffix.lower()
    if suffix == ".cdmod":
        # `crimson-mod-package` (GitHub #288). It IS a zip, but must not be
        # reported as one: a plain-zip import would extract it, find
        # patches/semantic.json, fail to recognise it as Format 3 (it uses
        # operations/path/selector/value, not intents/field/key/new) and
        # import a mod that changes nothing. Give it its own branch so the
        # translation is explicit -- see cdmod_handler.
        return "cdmod"
    if suffix == ".zip":
        return "zip"
    if suffix == ".7z":
        return "7z"
    if suffix in (".bat", ".py"):
        return "script"
    if suffix == ".json":
        if detect_json_patch(path) is not None:
            return "json_patch"
        # Format 3 (field-names + intents) lives in a .json
        # but doesn't have a patches[] array, so the standard detector
        # rejects it. We return a dedicated format string so the
        # dispatch can emit a "coming in v3.3" message instead of the
        # generic 'unsupported file format'.
        from cdumm.engine.json_patch_handler import is_natt_format_3
        from cdumm.engine.format3_handler import names_no_table
        if is_natt_format_3(path) or names_no_table(_json_doc(path)):
            return "natt_format_3"
    if suffix in (".bsdiff", ".xdelta"):
        return "bsdiff"
    # Check if it's a zip without extension
    if path.is_file():
        try:
            with zipfile.ZipFile(path) as _:
                return "zip"
        except zipfile.BadZipFile:
            pass
    # RAR archives — extracted via 7-Zip
    if suffix == ".rar":
        return "rar"
    return "unknown"


import json
import re

from cdumm.engine.crimson_browser_handler import (
    READER_EXTENSIONS,
    convert_to_paz_mod,
    detect_crimson_browser,
)
from cdumm.engine.json_patch_handler import detect_json_patch, import_json_fast
from cdumm.engine.texture_mod_handler import (
    TruncatedTextureError, convert_texture_mod, detect_texture_mod,
    refuse_truncated_dds,
)

# Pattern for valid game file paths: NNNN/N.paz, NNNN/N.pamt, meta/0.papgt, meta/0.pathc
_GAME_FILE_RE = re.compile(r'^(\d{4}/\d+\.(?:paz|pamt)|meta/\d+\.(?:papgt|pathc))$')


def _nnnn_holds_game_content(nnnn: "Path") -> bool:
    """True when a 4-digit game directory carries content in either form.

    Mods ship a ``NNNN`` directory's payload two ways:

    * **packed** -- ``NNNN/0.paz`` or ``NNNN/0.pamt``, the archive form
      matched by :data:`_GAME_FILE_RE`.
    * **loose** -- ``NNNN/<root>/...`` an unpacked tree, e.g. Character
      Creator 7.7's ``0009/character/...`` and ``0012/ui/...``.

    The loose arm deliberately requires a **subdirectory** rather than
    just a non-empty directory. A loose game tree is always
    ``NNNN/<root>/<file>``, so insisting on one directory level keeps
    this from firing on a stray ``NNNN`` folder that happens to hold a
    couple of loose files, and it cannot overlap the packed arm because
    ``0.paz``/``0.pamt`` are files rather than directories.

    Callers already establish that ``nnnn.name`` is four digits.
    """
    try:
        if (nnnn / "0.paz").exists() or (nnnn / "0.pamt").exists():
            return True
        return any(child.is_dir() for child in nnnn.iterdir())
    except OSError:
        return False


def _verify_and_fix_pamt_crc(pamt_bytes: bytes, rel_path: str) -> bytes:
    """Verify PAMT CRC and fix it if wrong.

    PAMT header: first 4 bytes = hashlittle(data[12:], 0xC5EDE).
    If the stored hash doesn't match, recompute and return fixed bytes.
    """
    import struct
    from cdumm.archive.hashlittle import compute_pamt_hash
    stored_hash = struct.unpack_from("<I", pamt_bytes, 0)[0]
    actual_hash = compute_pamt_hash(pamt_bytes)
    if stored_hash != actual_hash:
        logger.info("Auto-fixed PAMT CRC for %s (stored=%08X, actual=%08X)",
                     rel_path, stored_hash, actual_hash)
        fixed = bytearray(pamt_bytes)
        struct.pack_into("<I", fixed, 0, actual_hash)
        return bytes(fixed)
    return pamt_bytes


def _read_modinfo(extracted_dir: Path) -> dict | None:
    """Read modinfo.json from extracted mod directory if present.

    Searches the root and one level deep (for nested zips).
    Returns dict with keys: name, version, author, description (all optional).
    """
    from cdumm.engine.json_repair import load_json_tolerant

    for candidate in [extracted_dir / "modinfo.json",
                      *extracted_dir.glob("*/modinfo.json")]:
        if candidate.exists():
            try:
                data = load_json_tolerant(candidate)
                if isinstance(data, dict):
                    logger.info("Found modinfo.json: %s", {k: data.get(k) for k in ("name", "version", "author")})
                    return plain_details(data)
            except Exception as e:
                logger.warning("Failed to parse modinfo.json: %s", e)
    return None


def _truncated_texture_result(
    mod_name: str, err: TruncatedTextureError,
    existing_mod_id: int | None = None,
) -> "ModImportResult":
    """The failed result for a mod refused because a DDS is shorter than
    its header describes: the error names every such file, instead of the
    mod importing without them."""
    logger.error("Refusing the import of %s: %s", mod_name, err)
    result = ModImportResult(mod_name)
    result.content_refused = True
    result.error = str(err)
    note = _still_installed_note(existing_mod_id).strip()
    if note:
        result.error += f"\n{note}"
    return result


def _try_convert_crimson_browser(
    extracted_dir: Path, game_dir: Path, work_dir: Path
) -> Path | None:
    """If extracted_dir is a Crimson Browser mod, convert to standard PAZ format.

    Returns the converted directory (inside work_dir), or None if not CB format.
    """
    manifest = detect_crimson_browser(extracted_dir)
    if manifest is None:
        return None

    mod_id = manifest.get("id", "unknown")
    logger.info("Detected Crimson Browser mod: %s", mod_id)
    converted = convert_to_paz_mod(manifest, game_dir, work_dir)
    if converted:
        logger.info("CB mod converted to standard PAZ format in %s", converted)
    else:
        logger.error("CB mod conversion failed for %s", mod_id)
    return converted


def _register_xml_patches(
    extracted_dir: Path, mod_id: int, mod_name: str,
    db: Database, deltas_dir: Path,
) -> list[Path]:
    """Scan extracted mod content for XML XPath patch / merge files.

    For each detected patch / merge file:
      1. Copy it into ``deltas_dir`` with a unique name.
      2. Derive the target game-file path from the file's position within
         ``extracted_dir`` (JMM convention: strip ``.patch`` / ``.merge``
         suffix, keep the rest of the relative path).
      3. Insert a ``mod_deltas`` row with ``kind=xml_patch|xml_merge``,
         ``delta_path`` pointing to the copy, ``file_path`` = target.

    Returns the list of source paths we claimed, so the caller can ignore
    them during regular import (prevents the CB / loose-file passes from
    re-processing patch bodies as full-file replacements).
    """
    # Detector chain: try XML first, then CSS, then HTML. Each pair
    # is (detect_fn, derive_target_fn). The first detector that
    # returns a non-None kind claims the file.
    from cdumm.engine.xml_patch_handler import (
        detect_patch_file as detect_xml,
        derive_target_from_patch_path as derive_xml,
    )
    from cdumm.engine.css_patch_handler import (
        detect_patch_file as detect_css,
        derive_target_from_patch_path as derive_css,
    )
    from cdumm.engine.html_patch_handler import (
        detect_patch_file as detect_html,
        derive_target_from_patch_path as derive_html,
    )
    claimed: list[Path] = []
    valid_kinds = {
        "xml_patch", "xml_merge", "css_patch", "css_merge",
        "html_patch", "html_merge",
    }
    for f in extracted_dir.rglob("*"):
        if not f.is_file():
            continue
        kind = None
        derive_fn = None
        for det, drv in ((detect_xml, derive_xml),
                         (detect_css, derive_css),
                         (detect_html, derive_html)):
            kind = det(f)
            if kind is not None:
                derive_fn = drv
                break
        if kind not in valid_kinds:
            continue
        target = derive_fn(f, extracted_dir)
        if not target:
            logger.warning("partial_patch: could not derive target for %s", f)
            continue

        # Copy the patch file into deltas_dir. Unique filename: mod_id + hash
        # of the target path so two mods targeting the same file don't clash.
        import hashlib
        tag = hashlib.md5(target.encode("utf-8")).hexdigest()[:8]
        dest_name = f"{mod_id}_{kind}_{tag}_{f.name}"
        dest = deltas_dir / dest_name
        try:
            deltas_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
        except Exception as e:
            logger.error("xml_patch: copy failed (%s → %s): %s", f, dest, e)
            continue

        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, is_new, kind) "
            "VALUES (?, ?, ?, 0, 0, 0, ?)",
            (mod_id, target, str(dest), kind),
        )
        claimed.append(f)
        logger.info("xml_patch: registered %s → target=%s (kind=%s)",
                    f.name, target, kind)
    if claimed:
        db.connection.commit()
    return claimed


def _detect_xml_replacements(extracted_dir: Path) -> list[dict]:
    """Detect OG_<name>__<suffix>.xml replacement files.

    Returns list of dicts with keys: source_path, target_name.
    The OG_ naming convention means: replace <name>.xml with this file's content.
    """
    results = []
    for f in extracted_dir.rglob("*.xml"):
        stem = f.stem  # e.g. "OG_inventory__mymod"
        # Case-insensitive prefix check — Linux-authored mods may
        # ship `og_foo__bar.xml`. Windows is case-insensitive, so
        # accept either.
        if len(stem) < 3 or stem[:3].upper() != "OG_":
            continue
        # Split on __ (double underscore) to separate target name from suffix
        rest = stem[3:]  # remove "OG_" prefix
        parts = rest.rsplit("__", 1)
        if len(parts) < 2:
            logger.warning("OG_ XML file missing __suffix: %s", f.name)
            continue
        target_name = parts[0] + ".xml"
        results.append({"source_path": f, "target_name": target_name})
        logger.info("Detected OG_ XML replacement: %s -> %s", f.name, target_name)
    return results


_XML_FAMILY_EXTS = (".xml", ".app_xml", ".pac_xml", ".prefabdata_xml")


def _detect_plain_xml_replacements(extracted_dir: Path) -> list[dict]:
    """Detect plain XML-family files (no `OG_` prefix, no Crimson
    Browser manifest) that may be full-file replacements at vanilla
    basenames.

    Some mod authors ship gamepad / UI XML mods as raw XML files in a
    folder with a `modinfo.json`, relying on the basename matching a
    vanilla PAMT entry. The caller is responsible for verifying each
    `target_name` actually exists in the game's PAMT before
    registering, so non-matching XML files (readmes, UI snippets that
    don't replace any vanilla file) get filtered out.

    Crimson Desert ships several XML-family extensions in vanilla
    PAMTs: ``.xml``, ``.app_xml``, ``.pac_xml``, ``.prefabdata_xml``.
    All four are basename-replaceable the same way. Threelite on
    Nexus 2026-05-09: ``.xml files work but .app_xml files don't
    replace`` was caused by this detector globbing ``*.xml`` only.

    Returns list of `{source_path, target_name}` dicts.
    """
    from cdumm.engine.xml_patch_handler import detect_patch_file as detect_xml_patch

    results = []
    for ext in _XML_FAMILY_EXTS:
        for f in extracted_dir.rglob(f"*{ext}"):
            stem = f.stem
            # OG_-prefixed files are handled by
            # `_detect_xml_replacements`, don't double-process them
            # here.
            if len(stem) >= 3 and stem[:3].upper() == "OG_":
                continue
            # Skip files inside numbered PAZ dirs (those are PAZ mod
            # content, not loose replacements at the top level).
            if any(p.isdigit() and len(p) == 4 for p in f.parts):
                continue
            # Skip content-sniffed <xml-patch> / <xml-merge> files that
            # happen to use a plain .xml extension.
            if detect_xml_patch(f) is not None:
                continue
            results.append({"source_path": f, "target_name": f.name})
    return results


# Extensions that are documentation / images / metadata, not game
# content. A drop made up of only these plus XML-family files is a
# genuine XML-only mod; anything else means the drop also ships
# non-XML game content.
_NON_CONTENT_EXTS = frozenset({
    ".txt", ".md", ".rtf", ".json", ".ini", ".png", ".jpg", ".jpeg",
    ".webp", ".gif", ".bmp", ".url", ".pdf", ".doc", ".docx", ".html",
})


def _has_non_xml_game_content(
    root: Path, xml_results: list[dict]
) -> bool:
    """True when ``root`` ships game-content files beyond the XML-family
    files in ``xml_results``.

    GitHub #146 / #153 (Axlred, xenoi60): a mixed mesh mod ships an XML
    sidecar (cd_phm_..._sword.pac_xml) next to a .pac mesh and several
    .dds textures. The zip / 7z import paths route any drop containing a
    plain XML-family file straight through the XML-only importer, which
    only imports the XML and silently drops the mesh and textures. The
    folder import path has no such branch, which is why the same mod
    imports correctly as a folder but not as a zip.

    This guard lets the caller fall through to the normal matcher when
    the drop is a mixed mod, so every file gets imported.
    """
    xml_srcs = {d["source_path"] for d in xml_results}
    for f in root.rglob("*"):
        if not f.is_file() or f in xml_srcs:
            continue
        # ASI / loader files are staged out separately before this runs.
        if "_asi_staging" in f.parts:
            continue
        ext = f.suffix.lower()
        if ext in _NON_CONTENT_EXTS or ext in _XML_FAMILY_EXTS:
            continue
        return True
    return False


def _detect_raw_file_replacements_via_pamt(
    extracted_dir: Path,
    game_dir: Path,
) -> list[tuple]:
    """Find every file in ``extracted_dir`` that maps to a real PAMT
    entry inside one of the game's PAZ archives.

    Returns a list of ``(pamt_relative_path, source_file_path, PazEntry)``
    tuples, one per matched file. Anything that doesn't resolve to a
    PAMT entry (readmes, screenshots, license text, non-game cruft)
    is silently dropped so the caller can use the result as the
    definitive "this is a manifest-less loose-file mod" check.

    Bug 2026-05-09 (Faisal verified, mods 1299 Aeserion mesh and
    2406 Healthbar): the existing ``_match_game_files`` only knows
    PAZ-archive file paths (``NNNN/N.paz`` shape) so mods that ship
    raw replacement files at the engine's INNER path layout (e.g.
    ``character/.../foo.pac``, ``gamedata/binary__/.../skill.pabgb``)
    fall through to the generic 'no recognized format' rejection
    even though every byte the user dropped corresponds to a real
    PAZ entry.

    For each file the helper tries every suffix of the relative
    path, so authors who nest the game tree under a wrapper folder
    (``MyMod/character/...``) still get a hit. The first suffix
    that resolves wins.
    """
    from cdumm.archive.same_name import same_name_entries
    from cdumm.archive.table_ext import (
        header_path_for,
        is_header_path,
        is_table_path,
    )
    from cdumm.engine.format3_206 import dlc_only_target
    from cdumm.engine.json_patch_handler import _find_pamt_entry

    lists = _texture_lists(game_dir)
    matches: list[tuple] = []
    for f in extracted_dir.rglob("*"):
        if not f.is_file():
            continue
        try:
            rel_parts = f.relative_to(extracted_dir).parts
        except ValueError:
            continue
        only = dlc_only_target(f.name) if is_table_path(f.name) else None
        if only is not None:
            # A table only a DLC has isn't in the base game's index. It goes
            # on the card under its plain name; Apply translates it
            # (``whole_tables``), or names it when it can't be used.
            beside = _find_pamt_entry(_row_anchor(only), game_dir)
            if beside is not None:
                if is_header_path(f.name):
                    only = header_path_for(only)
                matches.append(("/".join(rel_parts), f, replace(
                    beside, path=only, full_path=None)))
            continue
        # Try each suffix from longest (full relative path) to
        # shortest (just the filename). PAMT entries are full inner
        # paths so a longer match is more specific and gets first
        # crack.
        unsettled = None
        for i in range(len(rel_parts)):
            candidate = "/".join(rel_parts[i:])
            try:
                entry = _find_pamt_entry(candidate, game_dir)
                if entry is not None and not entry.full_path and (
                        same_name_entries(
                            Path(entry.paz_file).parent / "0.pamt",
                            entry.path)):
                    # Several files have this name and this much of the path
                    # doesn't say which; a shorter one may, without the
                    # mod's own folders. If none does, Apply leaves the file
                    # out by name.
                    unsettled = unsettled or (candidate, f, entry)
                    entry = None
                if entry is not None and candidate.lower().endswith(".paloc"):
                    entry = _string_table_entry(candidate, game_dir) or entry
            except Exception:  # noqa: BLE001 — defensive, lookup
                # bugs must not abort the whole import.
                entry = None
            if entry is not None:
                matches.append((candidate, f, entry))
                break
        else:
            entry = lists.base_of(f.name) if unsettled is None else None
            if unsettled is not None:
                matches.append(unsettled)
            elif entry is not None:
                matches.append((f.name, f, entry))
    return matches


def _texture_lists(game_dir: Path):
    """The game's texture lists, to find the one that a mod's
    ``<list>__<suffix>.xml`` adds entries to."""
    from cdumm.engine.cdmods_paths import get_cdmods_root
    from cdumm.engine.texture_lists import TextureLists
    return TextureLists(game_dir, get_cdmods_root(None, game_dir) / "vanilla")


def _string_table_language(candidate: str) -> str | None:
    """The language folder a loose ``.paloc``'s path names, if any.

    Looks for ``gamedata/stringtable/binary__/<lang>/`` anywhere in the
    path, so a pack wrapped in a top folder (``Thai v2/gamedata/...``)
    keeps its languages apart, then for a bare ``<lang>/<name>.paloc``.
    """
    from cdumm.engine.language import GROUP_TO_PALOC_SUFFIX, STRINGTABLE_PREFIX
    langs = set(GROUP_TO_PALOC_SUFFIX.values())
    norm = "/" + candidate.replace("\\", "/").lower().strip("/")
    at = norm.rfind("/" + STRINGTABLE_PREFIX)
    if at >= 0:
        lang = norm[at + 1 + len(STRINGTABLE_PREFIX):].split("/", 1)[0]
        if lang in langs:
            return lang
    parts = norm.split("/")
    if len(parts) >= 3 and parts[-2] in langs:
        return parts[-2]
    return None


def _string_table_entry(candidate: str, game_dir: Path):
    """The PAMT entry a loose ``.paloc`` replaces, in the right language.

    Every language group holds the same 45 table names, and the PAMT index
    is keyed by the flat ``gamedata/<name>.paloc``, so the plain lookup
    returns whichever group was indexed last (Arabic, 0033, on 2.07.03). A
    path that names its language (``.../stringtable/binary__/eng/item.paloc``,
    wrapped in other folders or not) maps to that language's group; a path
    that doesn't maps to the player's language. Returns ``None`` to keep the
    plain lookup's answer.
    """
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.language import (
        GROUP_TO_PALOC_SUFFIX,
        detect_steam_language,
        lang_to_group,
    )
    name = candidate.replace("\\", "/").lower().rsplit("/", 1)[-1]
    lang = _string_table_language(candidate)
    group = next((g for g, s in GROUP_TO_PALOC_SUFFIX.items() if s == lang),
                 None) if lang else None
    if group is None:
        group = lang_to_group(detect_steam_language(Path(game_dir)))
    if group is None:
        return None
    pamt = Path(game_dir) / group / "0.pamt"
    if not pamt.is_file():
        return None
    for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent)):
        if e.path.replace("\\", "/").lower().rsplit("/", 1)[-1] == name:
            return e
    return None


def _vet_loose_string_tables(
    matches: list[tuple],
) -> tuple[list[tuple], list[str]]:
    """Check the loose ``.paloc`` files among raw-file matches.

    A string table is served to the game as is, so one the game can't read
    (random bytes, a truncated export, a table from an older format) must
    not get in. Each must be a ``paloc`` container, stored plain or
    encrypted the way the game's archives keep it; an encrypted one is
    decrypted (into a temporary file the match then points at), because
    the runtime plugin serves decoded bytes. Two files that replace the
    same table of the same language are a problem too: one would silently
    overwrite the other.

    Returns ``(matches, problems)``: the matches to import (non-``.paloc``
    ones untouched) and one line per file left out.
    """
    import tempfile as _tempfile

    from cdumm.engine.json_patch_handler import _derive_pamt_dir
    from cdumm.engine.language import GROUP_TO_PALOC_SUFFIX
    from cdumm.engine.paloc_handler import (
        PalocError,
        decode_paloc_entry,
        parse_paloc_file,
    )

    out: list[tuple] = []
    problems: list[str] = []
    seen: dict[tuple[str, str], str] = {}
    stage: Path | None = None
    for rel, src, entry in matches:
        name = str(entry.path).replace("\\", "/").lower().rsplit("/", 1)[-1]
        if not name.endswith(".paloc") or name.startswith("localizationstring_"):
            # Only the game 2.06+ tables are containers; a game before
            # 2.06 has one bare localizationstring_<lang>.paloc per
            # language, and a loose one for it installs as it did.
            out.append((rel, src, entry))
            continue
        try:
            plain, was_encrypted = decode_paloc_entry(
                Path(src).read_bytes(), entry.path)
            parse_paloc_file(plain)
        except (PalocError, OSError) as e:
            problems.append(
                f"{rel}: not a string table this game can read ({e})")
            continue
        pamt_dir = _derive_pamt_dir(entry.paz_file)
        key = (pamt_dir, entry.path.lower())
        if key in seen:
            lang = GROUP_TO_PALOC_SUFFIX.get(pamt_dir, pamt_dir)
            problems.append(
                f"{seen[key]} and {rel} both replace the {lang} "
                f"{entry.path.rsplit('/', 1)[-1]}; CDUMM can't tell which "
                f"one you want")
            continue
        seen[key] = rel
        if was_encrypted:
            if stage is None:
                stage = Path(_tempfile.mkdtemp(prefix="cdumm_paloc_"))
            dst = stage / f"{len(out)}_{Path(src).name}"
            dst.write_bytes(plain)
            src = dst
        out.append((rel, src, entry))
    for p in problems:
        logger.warning("loose string table refused: %s", p)
    return out, problems


def _note_refused_string_tables(result, problems: list[str]) -> None:
    """Tell the player which loose string tables next to a JSON mod were
    left out (see _vet_loose_string_tables)."""
    if not problems:
        return
    note = ("Not installed, string table(s) the game couldn't read: "
            + "; ".join(problems))
    result.info = f"{result.info}\n{note}" if result.info else note


def _persist_raw_match_deltas(
    mod_id: int,
    matches: list[tuple],
    db: "Database",
    deltas_dir: Path,
    *, staged: "_StagedReplace | None" = None,
    extra_metadata: dict | None = None,
) -> list[str]:
    """Write one ENTR delta per ``(pamt_path, source_file, PazEntry)``
    match into ``mod_id``'s delta directory and ``mod_deltas`` rows.

    Pure delta-write helper. Does NOT create or modify the parent
    ``mods`` row, so callers can use this both to populate a new mod
    (after creating the row themselves) and to add additional deltas
    to an already-imported mod (e.g. raw-file siblings discovered
    after a JSON byte-patch import landed on the same drop folder).
    With ``staged`` (a re-import) the deltas and rows go to it instead.
    Returns the list of PAMT entry paths that got delta rows.
    """
    from cdumm.archive.table_ext import is_table_path
    from cdumm.engine.delta_engine import save_entry_delta
    from cdumm.engine.json_patch_handler import _derive_pamt_dir
    from cdumm.engine.texture_lists import delta_name

    changed_files: list[str] = []
    for pamt_path, source_file, entry in matches:
        modified_bytes = source_file.read_bytes()
        pamt_dir = _derive_pamt_dir(entry.paz_file)
        paz_file_path = f"{pamt_dir}/{entry.paz_index}.paz"
        metadata = {
            "pamt_dir": pamt_dir,
            "entry_path": entry.path,
            "full_path": entry.full_path,
            "paz_index": entry.paz_index,
            "compression_type": entry.compression_type,
            "flags": entry.flags,
            "vanilla_offset": entry.offset,
            "vanilla_comp_size": entry.comp_size,
            "vanilla_orig_size": entry.orig_size,
            "encrypted": entry.encrypted,
            "byte_patch": False,
        }
        if extra_metadata:
            metadata.update(extra_metadata)
        # Tag the entry as semantically parseable when it is, so the
        # apply-time conflict detector picks the right strategy.
        try:
            from cdumm.semantic.parser import identify_table_from_path
            sem_table = identify_table_from_path(entry.path)
            if sem_table:
                metadata["semantic_table"] = sem_table
        except Exception:  # noqa: BLE001 — semantic tagging is best-effort
            pass

        stored = delta_name(source_file.name, entry.path)
        safe_name = f"{pamt_dir}_{stored.replace('/', '_')}.entr"
        delta_path = (staged.dir if staged is not None
                      else deltas_dir / str(mod_id)) / safe_name
        if staged is None and is_table_path(entry.path) \
                and delta_path.exists():
            # That is the mod's own byte patch on this table, whose row
            # stays.
            delta_path = delta_path.with_name(f"whole_{safe_name}")
        save_entry_delta(modified_bytes, metadata, delta_path)

        start, end = _row_span(entry.path, entry)
        if staged is not None:
            staged.add_row(paz_file_path, delta_path, start, end,
                           entry_path=entry.path)
        else:
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                "byte_start, byte_end, entry_path) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mod_id, paz_file_path, str(delta_path),
                 start, end, entry.path))
        changed_files.append(entry.path)
    return changed_files


def _import_raw_file_replacements_as_entr(
    matches: list[tuple],
    game_dir: Path,
    db: "Database",
    deltas_dir: Path,
    mod_name: str,
    existing_mod_id: int | None = None,
    modinfo: dict | None = None,
    *, staged: "_StagedReplace | None" = None,
    extra_metadata: dict | None = None,
) -> "ModImportResult":
    """Persist raw-file PAMT-resolved matches as ENTR deltas.

    Each tuple from ``_detect_raw_file_replacements_via_pamt`` becomes
    one ENTR delta keyed on the entry's path inside the PAZ archive,
    with the user-dropped file's full content as the new bytes. The
    storage path mirrors what ``import_json_as_entr`` already does for
    JSON byte-patch mods so apply-time composition works identically.

    A re-import passes ``staged``, which takes the new rows and replaces
    the installed version's only once the import has succeeded
    (_process_extracted_files). Without it, ``existing_mod_id`` adds the
    rows to that mod, as the mixed-format loose pass needs.
    """
    from cdumm.engine.json_patch_handler import _prettify
    from cdumm.engine.version_detector import detect_game_version

    result = ModImportResult(_prettify(mod_name))

    priority = db.connection.execute(
        "SELECT COALESCE(MAX(priority), 0) + 1 FROM mods").fetchone()[0]
    modinfo = plain_details(modinfo)
    author = modinfo.get("author")
    version = modinfo.get("version")
    description = modinfo.get("description")
    try:
        game_ver_hash = detect_game_version(game_dir)
    except Exception:  # noqa: BLE001 — version stamp is best-effort
        game_ver_hash = None

    if existing_mod_id:
        mod_id = existing_mod_id
        if staged is not None:
            if game_ver_hash:
                staged.meta["game_version_hash"] = game_ver_hash
        elif game_ver_hash:
            db.connection.execute(
                "UPDATE mods SET game_version_hash = ? WHERE id = ?",
                (game_ver_hash, mod_id))
    else:
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, "
            "version, description, game_version_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_prettify(mod_name), "paz", priority, author, version,
             description, game_ver_hash))
        mod_id = cursor.lastrowid

    changed_files = _persist_raw_match_deltas(
        mod_id, matches, db, deltas_dir, staged=staged,
        extra_metadata=extra_metadata)

    if staged is None:
        db.connection.commit()
    logger.info(
        "Raw file replacement mod imported: id=%d files=%d (%s)",
        mod_id, len(matches), mod_name)

    result.changed_files = changed_files
    result.mod_id = mod_id
    return result


def _import_og_xml_as_mod(
    og_xml: list[dict],
    game_dir: Path,
    db,
    deltas_dir: Path,
    mod_name: str,
    existing_mod_id: int | None = None,
    modinfo: dict | None = None,
) -> ModImportResult | None:
    """Convert a list of OG_ XML replacements into a real PAZ-style
    mod with a row in `mods` and one row per resolved entry in
    `mod_deltas`. Returns the populated result on success, or None
    when none of the OG_ targets resolve against the game's PAMT
    (caller falls through to other detectors).
    """
    from cdumm.engine.json_patch_handler import _find_pamt_entry
    from cdumm.engine.crimson_browser_handler import fix_xml_format
    from cdumm.engine.texture_lists import delta_name

    lists = _texture_lists(game_dir)
    resolved: list[tuple[dict, "object"]] = []
    skipped: list[str] = []
    for og in og_xml:
        # Reject obviously-empty OG_ files. A 0-byte (or near-empty)
        # XML file would land as a 3-byte BOM-only "XML" after the
        # CRLF/BOM fixup and brick the target file with no diagnostic.
        try:
            size = og["source_path"].stat().st_size
        except OSError:
            size = 0
        if size < 16:
            logger.warning(
                "OG_ XML file too small (%d bytes), skipping: %s",
                size, og["source_path"].name)
            skipped.append(f"{og['source_path'].name} (empty)")
            continue
        entry = (_find_pamt_entry(og["target_name"], game_dir)
                 or lists.base_of(og["target_name"]))
        if entry is None:
            logger.warning(
                "OG_ XML target not found in game: %s", og["target_name"])
            skipped.append(f"{og['source_path'].name} (no target)")
            continue
        resolved.append((og, entry))

    if not resolved:
        return None

    modinfo = plain_details(modinfo)
    # Pull author metadata from modinfo if present, else fall back
    author = (modinfo or {}).get("author", "") if modinfo else ""
    version = (modinfo or {}).get("version", "1.0") if modinfo else "1.0"
    description = (modinfo or {}).get("description", "") if modinfo else ""
    if modinfo and modinfo.get("name"):
        mod_name = modinfo["name"]
    conflict_mode = "normal"
    if modinfo:
        cm = modinfo.get("conflict_mode", "normal")
        if isinstance(cm, str) and cm.strip().lower() in ("normal", "override"):
            conflict_mode = cm.strip().lower()
    target_language = (modinfo or {}).get("target_language") if modinfo else None

    # Stamp the mod with the current game version so the
    # outdated-mod sweep (`bug_report.py:158`, `version_detector.py`)
    # can flag this mod after the next game patch. Other importers
    # all do this; without it, OG_ mods get silently excluded.
    try:
        from cdumm.engine.version_detector import detect_game_version
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        game_ver_hash = None

    # Trust the modinfo display name verbatim; only auto-prettify the
    # zip stem fallback. Otherwise "OG Compass" becomes "O G Compass".
    display_name = (
        modinfo["name"]
        if modinfo and modinfo.get("name")
        else prettify_mod_name(mod_name)
    )

    # Insert the mod row (or reuse on update)
    if existing_mod_id is not None:
        mod_id = existing_mod_id
        db.connection.execute(
            "UPDATE mods SET name=?, author=?, version=?, description=?, "
            "conflict_mode=?, target_language=?, game_version_hash=? "
            "WHERE id=?",
            (display_name, author, version, description,
             conflict_mode, target_language, game_ver_hash, mod_id))
        _clear_json_patch(db.connection, mod_id)
        # Wipe stale deltas for this mod. Delete the rows now (commit
        # at the end), but defer the rmtree until after the new deltas
        # are written + committed — otherwise a mid-loop exception
        # rolls back the DB but leaves the on-disk files gone.
        db.connection.execute(
            "DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        _old_delta_dir_to_clean = deltas_dir / str(mod_id)
    else:
        priority = _next_priority(db)
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, version, "
            "description, conflict_mode, target_language, game_version_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (display_name, "paz", priority, author, version,
             description, conflict_mode, target_language, game_ver_hash))
        mod_id = cursor.lastrowid
        _old_delta_dir_to_clean = None

    mod_delta_dir = deltas_dir / str(mod_id)
    mod_delta_dir.mkdir(parents=True, exist_ok=True)

    result = ModImportResult(mod_name)
    result.mod_id = mod_id

    # When re-importing an existing mod, write each new delta to a
    # `.entr.new` sibling first, then atomically rename to `.entr`
    # only after commit succeeds. Without this, a mid-loop write
    # failure rolls back the DB but leaves overwritten `.entr` files —
    # the restored old DB rows then reference filenames whose contents
    # are from the failed new import (silent corruption).
    from cdumm.engine.delta_engine import save_entry_delta
    pending_renames: list[tuple[Path, Path]] = []  # (final, .new)
    try:
        for og, entry in resolved:
            xml_bytes = og["source_path"].read_bytes()
            # Match the modded XML's shape to vanilla so the engine's
            # parser accepts it. Read vanilla bytes from the backup
            # PAZ when available, else the live game PAZ. See
            # ``fix_xml_format`` docstring for why per-entry vanilla
            # is needed (different vanilla XMLs use different shapes).
            try:
                from cdumm.engine.cdmods_paths import get_cdmods_root
                from cdumm.engine.game_source import backup_file
                from cdumm.engine.json_patch_handler import (
                    _extract_from_paz,
                )
                live_paz = Path(getattr(entry, "paz_file", "") or "")
                vanilla_xml_bytes: bytes | None = None
                if live_paz.exists():
                    dir_name = live_paz.parent.name
                    vanilla_source = backup_file(
                        get_cdmods_root(None, game_dir) / "vanilla",
                        f"{dir_name}/{live_paz.name}") or live_paz
                    try:
                        vanilla_xml_bytes = _extract_from_paz(
                            entry, paz_path=str(vanilla_source))
                    except Exception:
                        vanilla_xml_bytes = None
                xml_bytes = fix_xml_format(xml_bytes, vanilla_xml_bytes)
            except Exception:
                pass
            pamt_dir = Path(entry.paz_file).parent.name
            # Per-mod subdir prevents cross-mod silent overwrite. Per-dir
            # + target filename keeps two OG_ files targeting the same
            # flattened path across different PAZ dirs from colliding.
            stored = delta_name(og["source_path"].name, og["target_name"])
            safe_name = f"{pamt_dir}_{stored.replace('/', '_')}.entr"
            final_delta_path = mod_delta_dir / safe_name
            # Build the metadata block ENTRY_MAGIC framing requires.
            # Without it, load_entry_delta fails with "Not an entry
            # delta" at apply-time and the mod silently no-ops.
            # Nexus bug Torie1985 / cremlins / Robhood19 (Barber
            # Unlocked: 'corrupt entry delta' on v3.2.8.x).
            # Encryption flag must reflect the original entry's
            # encryption state so apply re-encrypts on pack-back.
            # Hardcoding False would skip encryption and the game
            # would fail to decrypt the entry at runtime. Same
            # decompress-check fallback the regular PAZ import path
            # uses.
            encrypted = bool(getattr(entry, "encrypted", False))
            if (not encrypted
                    and getattr(entry, "compressed", False)
                    and getattr(entry, "compression_type", 0) == 2):
                try:
                    with open(entry.paz_file, "rb") as _f:
                        _f.seek(entry.offset)
                        _raw = _f.read(entry.comp_size)
                    from cdumm.archive.paz_parse import lz4_decompress
                    lz4_decompress(
                        _raw, getattr(entry, "orig_size", len(xml_bytes)))
                except Exception:
                    encrypted = True
            metadata = {
                "pamt_dir": pamt_dir,
                "entry_path": entry.path,
                "full_path": entry.full_path,
                "paz_index": getattr(entry, "paz_index", 0),
                "compression_type": getattr(entry, "compression_type", 0),
                "flags": getattr(entry, "flags", 0),
                "vanilla_offset": entry.offset,
                "vanilla_comp_size": entry.comp_size,
                "vanilla_orig_size": getattr(entry, "orig_size", len(xml_bytes)),
                "encrypted": encrypted,
            }
            if existing_mod_id is not None and final_delta_path.exists():
                staging_path = final_delta_path.with_suffix(".entr.new")
                save_entry_delta(xml_bytes, metadata, staging_path)
                pending_renames.append((final_delta_path, staging_path))
            else:
                save_entry_delta(xml_bytes, metadata, final_delta_path)

            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                "byte_start, byte_end, entry_path) VALUES (?, ?, ?, ?, ?, ?)",
                (mod_id, entry.paz_file, str(final_delta_path),
                 entry.offset, entry.offset + entry.comp_size, entry.path))
            result.changed_files.append({
                "file_path": entry.paz_file,
                "entry_path": entry.path,
                "delta_path": str(final_delta_path),
            })
            logger.info(
                "OG_ XML replacement registered: %s -> %s (mod_id=%d)",
                og["source_path"].name, og["target_name"], mod_id)
        db.connection.commit()
    except Exception:
        db.connection.rollback()
        # Clean up any `.entr.new` staging files we wrote — leave the
        # old `.entr` files intact for the restored DB rows.
        for _, staging_path in pending_renames:
            try:
                staging_path.unlink()
            except OSError:
                pass
        raise

    # Commit succeeded — atomically swap each `.entr.new` into place.
    # If any swap fails, surface the partial state on result.info so
    # the user knows to re-import. Without this, the apply pipeline
    # would silently use stale content for the unrenamed entries.
    import os as _os
    rename_failures: list[str] = []
    for final_path, staging_path in pending_renames:
        try:
            _os.replace(str(staging_path), str(final_path))
        except OSError as e:
            rename_failures.append(staging_path.name)
            logger.warning(
                "Failed to swap %s into place: %s",
                staging_path.name, e)
            try:
                staging_path.unlink()
            except OSError:
                pass
    if rename_failures:
        names = ", ".join(rename_failures[:3])
        if len(rename_failures) > 3:
            names += f", +{len(rename_failures) - 3} more"
        partial_warn = (
            f"WARNING: {len(rename_failures)} OG_ XML file(s) could "
            f"not be installed atomically: {names}. The mod is "
            f"imported but apply may use stale content for those "
            f"entries — re-import to fix."
        )
        result.info = (
            f"{result.info}\n{partial_warn}" if result.info else partial_warn)

    # Commit succeeded — now selectively remove stale `.entr` files
    # left over from a previous import of this same mod_id (existing
    # mod path). We only delete `.entr` files NOT in the new delta
    # set, preserving any sibling source archives (source.json etc).
    if _old_delta_dir_to_clean is not None and _old_delta_dir_to_clean.exists():
        kept = {Path(cf["delta_path"]).name for cf in result.changed_files}
        for f in _old_delta_dir_to_clean.glob("*.entr"):
            if f.is_file() and f.name not in kept:
                try:
                    f.unlink()
                except OSError as e:
                    logger.warning(
                        "Failed to remove stale OG_ delta %s: %s", f, e)

    if skipped:
        # Surface skip reasons so the user knows why the imported mod
        # has fewer changes than the OG_ files in the ZIP.
        names = ", ".join(skipped[:3])
        if len(skipped) > 3:
            names += f", +{len(skipped) - 3} more"
        result.info = (
            f"Imported {len(resolved)} OG_ XML replacement(s); "
            f"{len(skipped)} skipped: {names}"
        )

    return result


def _shown_files(paths: Iterable[str]) -> str:
    """Up to five file names for a note. The entry import knows files as
    ``<first folder>//<name>``, and that folder isn't always the file's
    own, so only the name is shown."""
    names = sorted({p.rpartition("/")[2] for p in paths})
    shown = ", ".join(names[:5])
    if len(names) > 5:
        shown += f" and {len(names) - 5} more"
    return shown


def _moved_same_warning(
    paz_file_path: str, moved_same: int, changed_paths: list[str],
) -> str:
    """Tell the user an archive was rebuilt, so its changes may be stale.

    A game update rebuilds its archives and moves the files that follow a
    changed one (measured: 2.07.02 -> 2.07.03 moved 24,694 of 0010's
    115,670 files). A mod's copy where files sit at other places than in
    the player's game, with the same content, was rebuilt: by the mod's
    tool, or by the game for another version. The index alone can't tell
    which, so CDUMM imports the files that differ and says this.
    """
    shown = _shown_files(changed_paths)
    return (
        f"{paz_file_path}: {moved_same} file(s) in this mod's copy sit at "
        f"other places than in your game although their content is the "
        f"same, so the archive was rebuilt, possibly for another game "
        f"version. CDUMM imported the {len(changed_paths)} file(s) that "
        f"differ as the mod's changes ({shown}). If the mod was made for "
        f"an older game version, some of them may be old copies of files "
        f"the game has updated since; check the mod is made for your "
        f"game version.")


def _archive_build_evidence(
    mod_pamt: Path, vanilla_pamt: Path, paz_index: int, mod_paz: Path,
) -> str:
    """What the mod's index says about the build its archive ``paz_index``
    was made from: ``"same"``, ``"other"`` or ``"unknown"``
    (:func:`stale_archive.archive_slot_evidence`)."""
    from cdumm.engine.stale_archive import archive_slot_evidence, pamt_paz_table
    try:
        mod_table = pamt_paz_table(mod_pamt.read_bytes())
        van_table = pamt_paz_table(vanilla_pamt.read_bytes())
        size = mod_paz.stat().st_size
    except (OSError, ValueError):
        return "unknown"
    if paz_index >= len(mod_table) or paz_index >= len(van_table):
        return "unknown"
    return archive_slot_evidence(
        mod_table[paz_index], van_table[paz_index], size)


def _unverified_build_note(paz_file_path: str, changed_paths: list[str]) -> str:
    """Tell the user which files a whole-archive copy replaces when nothing
    in it shows the game version it was made for.

    A game update can change a file in place, at the same offset and
    size, and leave no other trace (measured: 2.07 -> 2.07.01 in 0010,
    2.07.01 -> 2.07.02 in 0004/0.paz and 0004/7.paz). An old copy of such
    a file looks exactly like a change the mod makes, so CDUMM can't
    refuse it, but it can say what it imported.
    """
    shown = _shown_files(changed_paths)
    return (
        f"{paz_file_path}: this mod ships its own copy of a game archive, "
        f"and nothing in it shows which game version it was made for. "
        f"CDUMM imported the {len(changed_paths)} file(s) that differ from "
        f"your game as the mod's changes ({shown}). If the mod was made "
        f"for an older game version, some of them may be old copies of "
        f"files the game has updated since; check the mod is made for "
        f"your game version.")


def _try_paz_entry_import(
    mod_paz_path: Path, vanilla_paz_path: Path, rel_path: str,
    extracted_dir: Path, game_dir: Path, mod_id: int, db,
    deltas_dir: Path, result, *, staged: "_StagedReplace | None" = None,
    converted: bool = False,
) -> bool:
    """Decompose a modified PAZ file into ENTR deltas per PAMT entry.

    Instead of storing a FULL_COPY or SPRS delta of the entire PAZ,
    this compares each PAMT entry's decompressed content against vanilla
    and stores only the changed entries as ENTR deltas. This way two mods
    modifying different entries in the same PAZ compose correctly.

    With ``staged`` (a re-import) the deltas go to its folder and the rows
    to it instead of the database, and nothing is committed.

    ``converted`` says CDUMM itself just built the archive from the
    player's game (a loose-file or texture mod): it can't hold old copies,
    so the notes about the game version are left out.

    Returns True if successful, False to fall back to byte-level deltas.
    """
    from collections import Counter

    from cdumm.archive.paz_crypto import lz4_decompress
    from cdumm.archive.same_name import whole_path
    from cdumm.engine.delta_engine import save_entry_delta
    from cdumm.engine.json_patch_handler import _extract_from_paz
    import sys as _sys

    _entr_start = time.perf_counter()
    _entr_timings = {
        "parse_pamts": 0.0,
        "raw_bytes_skip": 0.0,    # seek+read+compare raw bytes (cheap path)
        "extract_compare": 0.0,   # _extract_from_paz (LZ4) + content compare
        "encryption_detect": 0.0, # speculative LZ4 decompress to detect encryption
        "save_delta": 0.0,        # save_entry_delta disk write
        "db_insert": 0.0,         # mod_deltas row inserts
        "other": 0.0,
    }
    _entr_counters = {
        "total_entries": 0,
        "skipped_identical": 0,
        "changed": 0,
        "raw_bytes_matched": 0,
    }

    dir_name = rel_path.split("/")[0]  # e.g. "0008"
    paz_index = int(rel_path.split("/")[1].split(".")[0])  # e.g. 0 from "0.paz"

    # Find PAMTs — mod's PAMT (if shipped) or vanilla PAMT
    from cdumm.storage.config import Config as _Config
    _cdmods = get_cdmods_root(_Config(db) if db is not None else None, game_dir)
    vanilla_pamt = _cdmods / "vanilla" / dir_name / "0.pamt"
    if not vanilla_pamt.exists():
        vanilla_pamt = game_dir / dir_name / "0.pamt"
    if not vanilla_pamt.exists():
        logger.debug("No PAMT found for %s, skipping entry-level import", rel_path)
        return False

    # The archive's own index: beside it, which is extracted_dir/NNNN for
    # a numbered folder and the mod's folder for a copy of a game folder
    # shipped under another name (_remap_game_folder_copies).
    mod_pamt = mod_paz_path.parent / "0.pamt"
    if not mod_pamt.exists():
        mod_pamt = extracted_dir / dir_name / "0.pamt"
    if not mod_pamt.exists():
        # Mod doesn't ship a PAMT — use vanilla PAMT for both
        mod_pamt = vanilla_pamt

    # Reuse the vanilla PAMT LRU cache (shared with health_check). For a
    # batch where 6+ mods touch dir 0009, this saves ~3s per mod after
    # the first cache miss. Mod PAMTs are cached too — within one mod's
    # lifecycle health_check parses it first, then we hit the cache here.
    from cdumm.engine.mod_health_check import _load_vanilla_pamt

    _t = time.perf_counter()
    try:
        _van_paz_dir = str(
            (_cdmods / "vanilla" / dir_name)
            if (_cdmods / "vanilla" / dir_name / "0.pamt").exists()
            else (game_dir / dir_name)
        )
        van_entries = _load_vanilla_pamt(str(vanilla_pamt), _van_paz_dir)

        _mod_paz_dir = (
            str(mod_pamt.parent)
            if mod_pamt != vanilla_pamt
            else str(game_dir / dir_name)
        )
        mod_entries = _load_vanilla_pamt(str(mod_pamt), _mod_paz_dir)
    except Exception as e:
        logger.debug("Failed to parse PAMTs for %s: %s", rel_path, e)
        return False
    _entr_timings["parse_pamts"] = time.perf_counter() - _t

    # Filter to entries in this specific PAZ file
    # Files that share a name have one short path, so they go by their whole
    # path: each index says itself which file a record is.
    shared = {p for p, n in Counter(e.path for e in van_entries).items()
              if n > 1}

    def _by_path(entries, pamt: Path) -> dict:
        out = {}
        for e in entries:
            if e.paz_index != paz_index:
                continue
            whole = whole_path(pamt, e) if e.path in shared else None
            if whole:
                e = e._replace(path=whole)
                whole_paths.add(whole)
            out[e.path] = e
        return out

    whole_paths: set[str] = set()
    van_by_path = _by_path(van_entries, vanilla_pamt)
    mod_by_path = _by_path(mod_entries, mod_pamt)

    if not van_by_path or not mod_by_path:
        logger.debug("No entries for PAZ index %d in %s", paz_index, rel_path)
        return False

    def _extract_entry(entry, paz_path):
        """Extract and decompress a single entry from a PAZ file.

        `_extract_from_paz` mutates `entry._encrypted_override` when it
        detects encryption. VanillaPamtEntry (the cache's NamedTuple) is
        immutable, so we convert to a mutable PazEntry dataclass first.
        Only pays the conversion cost for entries that actually need
        decompression (raw-bytes fast-path skips this entirely).
        """
        from cdumm.archive.paz_parse import PazEntry as _PazEntry
        if not isinstance(entry, _PazEntry):
            entry = _PazEntry(
                path=entry.path,
                paz_file=str(paz_path),
                offset=entry.offset,
                comp_size=entry.comp_size,
                orig_size=entry.orig_size,
                flags=entry.flags,
                paz_index=entry.paz_index,
            )
        return _extract_from_paz(entry, paz_path=str(paz_path))

    changed = 0
    paz_file_path = f"{dir_name}/{paz_index}.paz"
    # Entries the mod stores somewhere else than the game does although
    # their content is the same: the archive was rebuilt, maybe from
    # another game build (_moved_same_warning).
    moved_same = 0
    changed_paths: list[str] = []

    # ── Fast-path: bulk raw-bytes filter via Rust ─────────────────
    # For entries with identical offset+comp_size in mod and vanilla,
    # read the raw bytes from both PAZs and compare. Native code keeps
    # this near disk-I/O speed even for 100K+ entries. Entries whose
    # offset or size differ in mod vs vanilla are marked "changed"
    # unconditionally (the raw-bytes compare can't apply).
    _raw_candidates: list[tuple[str, object, object]] = []
    _raw_changed: list[tuple[str, object, object]] = []

    _new_entry_paths: list[str] = []
    for entry_path, mod_entry in mod_by_path.items():
        van_entry = van_by_path.get(entry_path)
        if van_entry is None:
            # Entry exists in the mod's PAMT but not in vanilla's. The
            # ENTR pipeline has no add-entry handler yet (the old
            # "handled separately" comment named a handler that does
            # not exist), so this content is dropped. Collect the paths
            # so the data loss is loud instead of silent.
            _new_entry_paths.append(entry_path)
            continue
        _entr_counters["total_entries"] += 1
        if (mod_entry.offset == van_entry.offset
                and mod_entry.comp_size == van_entry.comp_size):
            _raw_candidates.append((entry_path, mod_entry, van_entry))
        else:
            _raw_changed.append((entry_path, mod_entry, van_entry))

    if _raw_candidates:
        try:
            from cdumm_native import filter_changed_entries as _native_filter
        except ImportError:
            _native_filter = None

        _t = time.perf_counter()
        if _native_filter is not None:
            pairs = [
                (e[1].paz_index, e[1].offset, e[1].comp_size,
                 e[2].offset, e[2].comp_size)
                for e in _raw_candidates
            ]
            changed_idxs = _native_filter(
                str(mod_paz_path), str(vanilla_paz_path), pairs)
            changed_set = set(changed_idxs)
            for i, tup in enumerate(_raw_candidates):
                if i in changed_set:
                    _raw_changed.append(tup)
                else:
                    _entr_counters["raw_bytes_matched"] += 1
                    _entr_counters["skipped_identical"] += 1
        else:
            # Python fallback — original per-entry loop.
            for entry_path, mod_entry, van_entry in _raw_candidates:
                try:
                    with open(mod_paz_path, "rb") as f:
                        f.seek(mod_entry.offset)
                        mod_raw = f.read(mod_entry.comp_size)
                    with open(vanilla_paz_path, "rb") as f:
                        f.seek(van_entry.offset)
                        van_raw = f.read(van_entry.comp_size)
                    if mod_raw == van_raw:
                        _entr_counters["raw_bytes_matched"] += 1
                        _entr_counters["skipped_identical"] += 1
                    else:
                        _raw_changed.append((entry_path, mod_entry, van_entry))
                except Exception as e:
                    logger.warning("Raw-bytes compare failed for %s: %s",
                                   entry_path, e)
        _entr_timings["raw_bytes_skip"] += time.perf_counter() - _t

    # Now iterate only the entries that genuinely differ
    for entry_path, mod_entry, van_entry in _raw_changed:
        try:
            # Entry differs — decompress both and store mod's content
            _t = time.perf_counter()
            van_content = _extract_entry(van_entry, vanilla_paz_path)
            mod_content = _extract_entry(mod_entry, mod_paz_path)
            _same_decomp = van_content == mod_content
            _entr_timings["extract_compare"] += time.perf_counter() - _t

            if _same_decomp:
                _entr_counters["skipped_identical"] += 1
                if mod_entry.offset != van_entry.offset:
                    moved_same += 1
                continue  # Decompressed content is the same

            # Detect encryption: try decompressing the vanilla entry.
            # If decompress fails, the entry is encrypted.
            _t = time.perf_counter()
            encrypted = van_entry.encrypted
            if not encrypted and van_entry.compressed and van_entry.compression_type == 2:
                try:
                    with open(vanilla_paz_path, "rb") as f:
                        f.seek(van_entry.offset)
                        raw = f.read(van_entry.comp_size)
                    lz4_decompress(raw, van_entry.orig_size)
                except Exception:
                    encrypted = True
            elif not encrypted and not van_entry.compressed:
                # Encrypted-but-UNCOMPRESSED slots (the GitHub #199
                # class: .material files under technique/). The
                # extension heuristic does not know these extensions
                # and the lz4 probe above only runs for compressed
                # entries, so the entry's ciphertext used to be stored
                # as plaintext content with flags=0 and the game read
                # garbage. Same plaintext-signature probe the CB
                # repack path got in v3.3.19.
                try:
                    from cdumm.engine.crimson_browser_handler import (
                        _uncompressed_entry_is_encrypted_text,
                    )
                    if _uncompressed_entry_is_encrypted_text(
                            Path(vanilla_paz_path), van_entry):
                        encrypted = True
                except Exception as _enc_e:
                    logger.debug(
                        "uncompressed-encryption probe failed for %s: %s",
                        entry_path, _enc_e)
            if encrypted:
                # The extracted contents must be PLAINTEXT before the
                # compare and the delta save (the overlay re-encrypts
                # at build time). When the extraction above missed the
                # encryption (heuristic gap), decrypt here, keyed on
                # the basename like the game does.
                from cdumm.archive.paz_crypto import decrypt as _dec
                _basename = van_entry.path.rsplit("/", 1)[-1]
                def _ensure_plain(buf: bytes) -> bytes:
                    if buf[:3] == b"\xef\xbb\xbf" or buf[:1] == b"<":
                        return buf
                    try:
                        plain = _dec(buf, _basename)
                    except Exception:
                        return buf
                    if plain[:3] == b"\xef\xbb\xbf" or plain[:1] == b"<":
                        return plain
                    return buf
                van_content = _ensure_plain(van_content)
                mod_content = _ensure_plain(mod_content)
                if van_content == mod_content:
                    _entr_counters["skipped_identical"] += 1
                    continue
            _entr_timings["encryption_detect"] += time.perf_counter() - _t

            metadata = {
                "pamt_dir": dir_name,
                "entry_path": van_entry.path,
                "full_path": (van_entry.path if van_entry.path in whole_paths
                              else None),
                "paz_index": van_entry.paz_index,
                "compression_type": van_entry.compression_type,
                "flags": van_entry.flags,
                "vanilla_offset": van_entry.offset,
                "vanilla_comp_size": van_entry.comp_size,
                "vanilla_orig_size": van_entry.orig_size,
                "encrypted": encrypted,
            }

            _t = time.perf_counter()
            # Prefix with dir_name so multi-language mods whose flattened
            # PAMT paths match across PAZ dirs (e.g. 0020 and 0022 both
            # having "gamedata/inventory.paloc") never overwrite each
            # other's .entr file or collapse in _get_file_deltas().
            safe_name = f"{dir_name}_{van_entry.path.replace('/', '_')}.entr"
            delta_path = (staged.dir if staged is not None
                          else deltas_dir / str(mod_id)) / safe_name
            save_entry_delta(mod_content, metadata, delta_path)
            _entr_timings["save_delta"] += time.perf_counter() - _t

            _t = time.perf_counter()
            if staged is not None:
                staged.add_row(
                    paz_file_path, delta_path, van_entry.offset,
                    van_entry.offset + van_entry.comp_size,
                    entry_path=van_entry.path)
            else:
                db.connection.execute(
                    "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                    "byte_start, byte_end, entry_path) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (mod_id, paz_file_path, str(delta_path),
                     van_entry.offset, van_entry.offset + van_entry.comp_size,
                     van_entry.path))
            _entr_timings["db_insert"] += time.perf_counter() - _t

            result.changed_files.append({
                "file_path": paz_file_path,
                "entry_path": van_entry.path,
                "delta_path": str(delta_path),
            })
            changed += 1
            changed_paths.append(van_entry.path)
            _entr_counters["changed"] += 1

        except Exception as e:
            logger.warning("Entry comparison failed for %s: %s", entry_path, e)
            continue

    if changed == 0:
        logger.warning("No changed entries in %s (%d mod entries vs %d vanilla entries). "
                        "Mod content may match current game version or decomposition failed.",
                        rel_path, len(mod_by_path), len(van_by_path))
        return False

    _build_msg = None
    if converted:
        pass
    elif moved_same:
        _build_msg = _moved_same_warning(
            paz_file_path, moved_same, changed_paths)
    elif changed_paths and mod_pamt != vanilla_pamt and _archive_build_evidence(
            mod_pamt, vanilla_pamt, paz_index, mod_paz_path) != "same":
        # Nothing moved, but a game update can rewrite a file in place
        # (2.07 -> 2.07.01 did in 0010, 2.07.01 -> 2.07.02 in 0004), and
        # then an old copy differs from the game's like a mod's change.
        _build_msg = _unverified_build_note(paz_file_path, changed_paths)
    if _build_msg:
        logger.warning("ENTR import %s: %s", rel_path, _build_msg)
        result.info = (
            f"{result.info}\n{_build_msg}" if result.info else _build_msg)

    if _new_entry_paths:
        _shown = _shown_files(_new_entry_paths)
        logger.warning(
            "ENTR import %s: %d entr(ies) in the mod's PAMT have no "
            "vanilla counterpart and were NOT imported (no add-entry "
            "support yet): %s",
            rel_path, len(_new_entry_paths), _shown)
        _new_msg = (
            f"This mod adds {len(_new_entry_paths)} new file(s) to "
            f"{dir_name} which CDUMM cannot apply yet: {_shown}")
        result.info = (
            f"{result.info}\n{_new_msg}" if result.info else _new_msg)

    _t = time.perf_counter()
    if staged is None:
        db.connection.commit()
    _entr_timings["db_insert"] += time.perf_counter() - _t

    _entr_total = time.perf_counter() - _entr_start
    _accounted = sum(_entr_timings.values())
    _entr_timings["other"] = max(0.0, _entr_total - _accounted)

    if _entr_total >= 1.0:
        _hot = sorted(_entr_timings.items(), key=lambda kv: kv[1], reverse=True)
        _parts = " ".join(
            f"{n}={int(dt * 1000)}ms" for n, dt in _hot if dt >= 0.05
        )
        print(
            f"[ENTR-TIMING] {rel_path}: total={int(_entr_total * 1000)}ms "
            f"entries={_entr_counters['total_entries']} "
            f"changed={_entr_counters['changed']} "
            f"raw_same={_entr_counters['raw_bytes_matched']} "
            f"{_parts}",
            file=_sys.stderr,
        )

    logger.info("Entry-level PAZ import: %s — %d/%d entries changed",
                rel_path, changed, len(mod_by_path))
    return True


def _holds_loose_files(numbered: Path) -> bool:
    """Whether a mod's ``NNNN`` folder holds loose game files.

    Not when it holds an archive with its index, or only an index: that is
    a packed or an index-only mod. An index left beside loose files (a copy
    of the game's, say) doesn't make them one.
    """
    if (numbered / "0.paz").exists():
        return False
    if not (numbered / "0.pamt").exists():
        return any(f.is_file() for f in numbered.rglob("*"))
    if any(numbered.glob("*.paz")):
        return False
    return any(
        f.is_file() and not (
            f.parent == numbered
            and f.suffix.lower() in {".pamt", *READER_EXTENSIONS})
        for f in numbered.rglob("*"))


def _note_same_name(manifest: dict, result: ModImportResult) -> None:
    """Name what convert_to_paz_mod left out: loose files whose name several
    game files have, where the mod doesn't say which one it means, and byte
    patches it couldn't make."""
    for note in manifest.pop("_same_name", ()):
        logger.warning("%s", note)
        result.info = f"{result.info}\n{note}" if result.info else note


def _note_left_out_archives(lfm: dict, result: ModImportResult) -> None:
    """Say which archive files a loose-file import left out: the numbered
    folders of such a mod are read as loose files, and an archive or index
    in one isn't a game file (convert_to_paz_mod skips it)."""
    if result.error:
        return
    _note_same_name(lfm, result)
    root = Path(lfm["_base_dir"]) / lfm.get("files_dir", "files")
    left = sorted(
        f.relative_to(root).as_posix()
        for d in root.glob("[0-9][0-9][0-9][0-9]") if d.is_dir()
        for f in d.iterdir()
        if re.fullmatch(r"\d+\.(paz|pamt)", f.name.lower()))
    if left:
        note = (f"CDUMM installed this mod's loose files and left out "
                f"{', '.join(left)}: archive files can't be installed "
                f"together with loose files.")
        logger.warning("%s", note)
        result.info = f"{result.info}\n{note}" if result.info else note


def _find_loose_file_candidates(path: Path, max_depth: int = 5) -> list[dict]:
    """Recursively search for all loose-file mod roots (files/NNNN/ pattern).

    Returns a list of manifest dicts, one per found variant.
    """
    results: list[dict] = []
    seen_bases: set[str] = set()

    def _check_candidate(candidate: Path) -> dict | list[dict] | None:
        base_key = str(candidate)
        if base_key in seen_bases:
            return None
        # Pattern 5: mod.json at this folder + 2+ sibling subfolders
        # each carrying a NNNN/ game-file directory. Surface one
        # candidate per sibling so the GUI's variant picker fires.
        # Used by Character Creator (mod 837): CharacterCreator/mod.json
        # alongside HumanFemale/0036/..., GoblinMale/0036/..., etc.
        #
        # A NNNN dir counts when it holds game content in EITHER form,
        # per _nnnn_holds_game_content:
        #
        #   packed  NNNN/0.paz  or  NNNN/0.pamt
        #   loose   NNNN/<root>/...        (e.g. 0009/character/...)
        #
        # v6.3+ ships each body type as 0036/0.pamt (no 0.paz), so the
        # packed form accepts either archive — both are valid game files
        # per _GAME_FILE_RE (GitHub #189). Character Creator 7.7 then
        # stopped packing altogether and ships loose trees instead
        # (0009/character/..., 0012/ui/...) with ZERO .paz/.pamt in the
        # whole archive, so a packed-only marker matched none of the
        # race folders, variant_subdirs came back empty and the picker
        # silently never fired (GitHub #329).
        #
        # Must run BEFORE Pattern 2 because Pattern 2 would otherwise
        # match the top-level mod.json + sibling json/asi files at root
        # and stop the walk before the body-type subfolders get a chance.
        mod_json = candidate / "mod.json"
        if mod_json.exists():
            try:
                with open(mod_json, "r", encoding="utf-8") as f:
                    _mj = json.load(f)
                _modinfo = plain_details(
                    _mj.get("modinfo") if isinstance(_mj, dict) else None)
            except Exception:  # noqa: BLE001
                _modinfo = {}
            variant_subdirs: list[Path] = []
            try:
                for sub in candidate.iterdir():
                    if not sub.is_dir():
                        continue
                    # Skip directories that are part of a Pattern-1
                    # or Pattern-2 layout (handled below) so we don't
                    # mis-classify a single-mod with a plain "files/"
                    # tree as a variant pack.
                    if sub.name in ("files", "game_files", "meta",
                                    "_asi_staging"):
                        continue
                    try:
                        for d in sub.iterdir():
                            if not (d.is_dir()
                                    and d.name.isdigit()
                                    and len(d.name) == 4):
                                continue
                            if _nnnn_holds_game_content(d):
                                variant_subdirs.append(sub)
                                break
                    except OSError:
                        continue
            except OSError:
                variant_subdirs = []
            if len(variant_subdirs) >= 2:
                seen_bases.add(base_key)
                _title = _modinfo.get("title", candidate.name)
                results_list: list[dict] = []
                for sub in variant_subdirs:
                    seen_bases.add(str(sub))
                    results_list.append({
                        "format": "loose_file_mod",
                        "id": sub.name,
                        "files_dir": ".",
                        "_manifest_path": mod_json,
                        "_base_dir": sub,
                        "_modinfo": {
                            **_modinfo,
                            "title": f"{_title} - {sub.name}",
                            "variant_id": sub.name,
                        },
                    })
                return results_list
        # Pattern 1: mod.json + files/
        files_dir = candidate / "files"
        if mod_json.exists() and files_dir.exists():
            try:
                with open(mod_json, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and "modinfo" in data:
                    modinfo = plain_details(data["modinfo"])
                    seen_bases.add(base_key)
                    return {
                        "format": "loose_file_mod",
                        "id": modinfo.get("title", candidate.name),
                        "files_dir": "files",
                        "_manifest_path": mod_json,
                        "_base_dir": candidate,
                        "_modinfo": modinfo,
                    }
            except Exception:
                pass
        # Pattern 2: mod.json + game files at root (no files/ directory)
        # Game file paths like gamedata/, sequencer/, ui/ sit next to mod.json.
        # These get resolved to PAZ directories via PAMT lookup.
        # Skip if the directory contains numbered game dirs with PAZ/PAMT files
        # (that's a standalone PAZ mod, not a loose-file mod).
        if mod_json.exists() and not files_dir.exists():
            try:
                with open(mod_json, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and "modinfo" in data:
                    # Check if this is a standalone PAZ mod (has NNNN/0.paz).
                    # Authors may nest the numbered dirs under game_files/
                    # (JMM 9.9.2 layout). Treat both placements identically.
                    paz_search_roots = [candidate]
                    gf_dir = candidate / "game_files"
                    if gf_dir.is_dir():
                        paz_search_roots.append(gf_dir)
                    is_standalone_paz = any(
                        d.is_dir() and d.name.isdigit() and len(d.name) == 4
                        and (d / "0.paz").exists()
                        for root in paz_search_roots
                        for d in root.iterdir()
                    )
                    if is_standalone_paz:
                        pass  # Let _match_game_files handle it as a PAZ mod
                    else:
                        # If this folder wraps 2+ nested sub-mods (e.g.
                        # mod.json at root + "Venus Body/[01] Human Body/mod.json"
                        # + "Venus Body/[02] Elf Body/mod.json"), do NOT claim
                        # the wrapper as a single Pattern-2 mod — let _walk
                        # descend so every variant surfaces individually.
                        # Only real sub-mods count: a mod.json with modinfo,
                        # outside "_" / "." folders. The wrapper is skipped
                        # only when it has no game files of its own, so a
                        # main mod with files at its root plus Optional/A
                        # and Optional/B keeps its base files.
                        def _is_sub_mod(p: Path) -> bool:
                            rel_dirs = p.relative_to(candidate).parts[:-1]
                            if any(s.startswith(("_", ".")) for s in rel_dirs):
                                return False
                            try:
                                with open(p, "r", encoding="utf-8") as fh:
                                    sub = json.load(fh)
                            except Exception:
                                return False
                            return isinstance(sub, dict) and "modinfo" in sub

                        nested_mod_jsons = [
                            p for p in candidate.rglob("mod.json")
                            if p != mod_json and _is_sub_mod(p)
                        ]
                        _meta_names = {"mod.json", "modinfo.json", "manifest.json"}
                        root_has_own_files = any(
                            f.is_file() and f.name.lower() not in _meta_names
                            and f.suffix.lower() not in (".txt", ".md", ".url")
                            for f in candidate.iterdir()
                        ) or any(
                            d.is_dir() and d.name != "files"
                            and not any(
                                p.is_relative_to(d) for p in nested_mod_jsons)
                            for d in candidate.iterdir()
                        )
                        if len(nested_mod_jsons) >= 2 and not root_has_own_files:
                            has_game_files = False
                        else:
                            # Check if there are actual game files alongside mod.json
                            has_game_files = any(
                                f.is_file() and f.name != "mod.json"
                                for f in candidate.iterdir()
                            ) or any(
                                d.is_dir() and d.name != "files"
                                for d in candidate.iterdir()
                            )
                    if not is_standalone_paz and has_game_files:
                        modinfo = plain_details(data["modinfo"])
                        seen_bases.add(base_key)
                        # Use "." as files_dir so convert_to_paz_mod scans
                        # the candidate root for game files
                        return {
                            "format": "loose_file_mod",
                            "id": modinfo.get("title", candidate.name),
                            "files_dir": ".",
                            "_manifest_path": mod_json,
                            "_base_dir": candidate,
                            "_modinfo": modinfo,
                        }
            except Exception:
                pass
        def _bare_loose_meta(cand: Path) -> tuple[str, dict]:
            """Build ``(variant_id, _modinfo)`` for Pattern 3/4 bare loose dirs.

            Reads ``modinfo.json`` when present so mods shipping bare
            ``NNNN/`` + ``modinfo.json`` preserve their title, version,
            author, and description. When ``cand`` is the scan root itself
            (e.g. a random temp extraction directory), omit ``title`` if no
            ``modinfo.json`` name was found so callers fall back to the
            archive or folder ``mod_name`` instead of the temp dir UUID.
            """
            mi_disk = _read_modinfo(cand) or {}
            raw_title = mi_disk.get("name") or mi_disk.get("title")
            disk_title = raw_title.strip() if isinstance(raw_title, str) else ""
            if disk_title:
                title: str | None = disk_title
            elif cand != path:
                title = cand.name
            else:
                title = None
            meta: dict = {}
            if title:
                meta["title"] = title
            for key in ("version", "author", "description", "force_inplace",
                        "conflict_mode", "target_language"):
                if mi_disk.get(key) is not None:
                    meta[key] = mi_disk[key]
            return (title or cand.name), meta

        # Pattern 3: bare files/NNNN/
        if files_dir.exists() and files_dir.is_dir():
            try:
                has_numbered = any(
                    d.is_dir() and d.name.isdigit() and len(d.name) == 4
                    for d in files_dir.iterdir()
                )
            except OSError:
                has_numbered = False
            if has_numbered:
                seen_bases.add(base_key)
                vid, meta = _bare_loose_meta(candidate)
                return {
                    "format": "loose_file_mod",
                    "id": vid,
                    "files_dir": "files",
                    "_manifest_path": None,
                    "_base_dir": candidate,
                    "_modinfo": meta,
                }
        # Pattern 4: bare NNNN/ directly in the candidate (no files/ wrapper)
        # Mods that ship e.g. 0010/actionchart/xml/file.xml at the root.
        # Skip a numbered directory that is a packed mod or an index-only
        # one (_match_game_files handles those; packed as loose files, an
        # index became a file in a new archive of its own).
        try:
            has_direct_numbered = any(
                d.is_dir() and d.name.isdigit() and len(d.name) == 4
                and _holds_loose_files(d)
                for d in candidate.iterdir()
            )
        except OSError:
            has_direct_numbered = False
        if has_direct_numbered:
            seen_bases.add(base_key)
            vid, meta = _bare_loose_meta(candidate)
            return {
                "format": "loose_file_mod",
                "id": vid,
                "files_dir": ".",
                "_manifest_path": None,
                "_base_dir": candidate,
                "_modinfo": meta,
            }
        return None

    def _walk(directory: Path, depth: int) -> None:
        if depth > max_depth:
            return
        hit = _check_candidate(directory)
        if hit:
            # Pattern 5 returns a list of variant candidates; the
            # other patterns still return a single dict. Handle both.
            if isinstance(hit, list):
                results.extend(hit)
            else:
                results.append(hit)
            return  # don't recurse into a found mod root
        try:
            children = [d for d in directory.iterdir() if d.is_dir()
                        and not d.name.startswith((".", "_"))]
        except OSError:
            return
        for child in children:
            _walk(child, depth + 1)

    _walk(path, 0)
    return results


def find_loose_file_variants(path: Path) -> list[dict]:
    """Public API: find all loose-file mod variants in a directory tree.

    Used by the GUI to detect multi-variant mods and show a picker.
    """
    return _find_loose_file_candidates(path, max_depth=5)


# Maximum allowed ratio between max-intent-count and min-intent-count
# variants in a Format 3 pack. CrimsonWings ships every level with the
# same 365 intents (ratio 1.0). A pack where one variant has 10 intents
# and another has 1000 is almost certainly not the same mod's variants.
_F3_VARIANT_INTENT_RATIO_MAX = 2.0
# Minimum length of the shared stem prefix. Two unrelated F3 mods often
# share single-letter prefixes by accident; require at least 3 chars.
_F3_VARIANT_MIN_COMMON_PREFIX = 3


def _f3_variant_distinguishing_id(filename: str, common_prefix: str) -> str:
    """Strip the shared prefix and known F3 suffixes from a filename
    to surface the per-variant distinguishing piece.
    e.g. 'CrimsonWings_10pct.field.json' with prefix 'CrimsonWings_'
         returns '10pct'.
    """
    stem = filename
    for suffix in (".field.json", ".json"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    if stem.startswith(common_prefix):
        stem = stem[len(common_prefix):]
    # Strip any trailing/leading punctuation that the prefix split
    # left behind (e.g. underscore separator).
    return stem.strip("._- ") or filename


def _f3_targets_and_intent_count(data: dict) -> tuple[frozenset, int]:
    """Return (set of target file names, total intent count) for a
    Format 3 mod.

    Handles both the singular ``target`` / ``intents`` shape and the
    newer ``targets: [{file, intents}]`` multi-target shape. The
    variant-pack detector needs this because reading ``intents``
    directly returns nothing for multi-target exports, which used to
    make every newer-format variant pack (e.g. Stamina and Spirit
    Unlimited, Nexus 2684) fail detection and fall through to the
    generic "import one at a time" rejection. GitHub #154.
    """
    tgts = data.get("targets")
    if isinstance(tgts, list) and tgts:
        files = frozenset(
            str(t.get("file")) for t in tgts if isinstance(t, dict))
        count = sum(len(t.get("intents") or [])
                    for t in tgts if isinstance(t, dict))
        return files, count
    return frozenset({data.get("target")}), len(data.get("intents") or [])


def _scan_format3_variant_pack(path: Path) -> list[tuple[Path, str]] | None:
    """Pure-detection variant of `find_format3_variants` — no side
    effects.

    Returns a list of (json_path, variant_id) when the path matches
    the variant-pack pattern. Returns None otherwise. Callers that
    only need to ANSWER "is this a variant pack" can use this to
    avoid the materialisation side effect.
    """
    from cdumm.engine.json_patch_handler import is_natt_format_3
    f3_jsons: list[tuple[Path, dict]] = []
    try:
        for p in path.rglob("*.json"):
            if not p.is_file():
                continue
            if "_f3_variants" in p.parts:
                continue
            if not is_natt_format_3(p):
                continue
            try:
                with open(p, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            f3_jsons.append((p, data))
    except OSError:
        return None

    if len(f3_jsons) < 2:
        return None
    # Targets + intent counts, handling both the singular and the
    # newer targets:[...] shape (GitHub #154).
    per = [_f3_targets_and_intent_count(data) for _, data in f3_jsons]
    target_sets = {ts for ts, _ in per}
    if len(target_sets) != 1:
        return None
    names = [p.name for p, _ in f3_jsons]
    prefix = _common_prefix(names)
    if len(prefix) < _F3_VARIANT_MIN_COMMON_PREFIX:
        return None
    counts = [c for _, c in per]
    if min(counts) <= 0:
        return None
    if max(counts) / min(counts) > _F3_VARIANT_INTENT_RATIO_MAX:
        return None

    return [(src, _f3_variant_distinguishing_id(src.name, prefix))
            for src, _ in f3_jsons]


def find_format3_variants(path: Path) -> list[dict]:
    """Detect a Format 3 variant pack AND materialise each variant
    into its own subdirectory so the existing folder-variant picker
    can consume it.

    A variant pack is 2+ Format 3 JSONs that:
      * share a common stem prefix of at least 3 characters
      * all declare the same `target` table
      * have similar intent counts (max/min ratio <= 2.0)

    Returns:
        [{"id": "10pct", "_base_dir": Path(<path>/_f3_variants/10pct)}]

    Empty list when the conditions are not met.

    SIDE EFFECT: writes into `path/_f3_variants/`. Use only on a temp
    extraction directory, not the user's source folder. Use
    `_scan_format3_variant_pack` for read-only detection.
    """
    import shutil as _shutil
    detected = _scan_format3_variant_pack(path)
    if not detected:
        return []
    if parts_beside(path, detected) or json_patches_beside(path, detected):
        # A pick would import that variant's JSON alone. The importer takes
        # the archive whole: the variants as one card with a cog, and the
        # other parts next to them.
        return []

    materialise_root = path / "_f3_variants"
    try:
        materialise_root.mkdir(exist_ok=True)
    except OSError as e:
        logger.warning("Could not create F3 variant staging dir: %s", e)
        return []

    out: list[dict] = []
    for src_path, variant_id in detected:
        variant_dir = materialise_root / variant_id
        try:
            variant_dir.mkdir(exist_ok=True)
            dst = variant_dir / src_path.name
            if not dst.exists():
                _shutil.copy2(src_path, dst)
        except OSError as e:
            logger.warning("Could not materialise F3 variant %s: %s",
                           variant_id, e)
            continue
        out.append({"id": variant_id, "_base_dir": variant_dir})

    return out


def _common_prefix(strings: list[str]) -> str:
    """Longest common leading substring across all strings."""
    if not strings:
        return ""
    s1 = min(strings)
    s2 = max(strings)
    for i, ch in enumerate(s1):
        if i >= len(s2) or s2[i] != ch:
            return s1[:i]
    return s1


def detect_loose_file_mod(path: Path) -> dict | None:
    """Detect mods that ship loose game files with a mod.json metadata file.

    Format: mod.json (with "modinfo" key) + files/ directory containing
    replacement files at their PAMT paths (e.g., files/0004/sound/.../file.wem).

    Returns a CB-compatible manifest dict for convert_to_paz_mod, or None.
    """
    candidates = _find_loose_file_candidates(path, max_depth=5)
    if len(candidates) == 1:
        logger.info("Detected loose file mod: %s", candidates[0]["id"])
        return candidates[0]
    if len(candidates) > 1:
        # Multiple variants found — caller should use find_loose_file_variants()
        # and show a picker. Return None so the import doesn't silently pick one.
        logger.info("Found %d loose file variants, picker needed", len(candidates))
        return None
    return None


def _match_game_files(
    extracted_dir: Path, game_dir: Path, snapshot: SnapshotManager,
    *, keep_size_rule: bool = False,
) -> list[tuple[str, Path, bool]]:
    """Find files in extracted_dir that match known game file paths.

    Returns list of (relative_posix_path, absolute_extracted_path, is_new).
    is_new=True means the file doesn't exist in vanilla (mod adds it).

    Detects standalone PAZ mods that ship their own directory (e.g., 0036/)
    with completely different content from vanilla. These get assigned a new
    directory number instead of being treated as modifications to vanilla.

    ``keep_size_rule`` goes to _detect_standalone_mod.
    """
    matches: list[tuple[str, Path, bool]] = []

    # First: detect if this is a standalone directory mod
    # (ships 0.paz + 0.pamt in a numbered dir but content is unrelated to vanilla)
    standalone_remap = _detect_standalone_mod(
        extracted_dir, game_dir, snapshot, keep_size_rule=keep_size_rule)

    for f in extracted_dir.rglob("*"):
        if not f.is_file():
            continue

        parts = f.relative_to(extracted_dir).parts
        matched = False

        # Build candidate paths. parts[i:] for ascending i strips one
        # leading wrapper directory at a time, so a mod that ships
        # gamedata/character/model/foo.pac yields candidates
        # "gamedata/character/...", "character/...", "model/...", etc.
        candidates = ["/".join(parts[i:]) for i in range(len(parts))]

        # meta/0.papgt from standalone mods is dropped (CDUMM rebuilds).
        if standalone_remap and "meta/0.papgt" in candidates:
            continue

        # Standalone-mod directory remap takes priority.
        if standalone_remap:
            for candidate in candidates:
                remapped = None
                for old_dir, new_dir in standalone_remap.items():
                    if candidate.startswith(old_dir + "/"):
                        remapped = new_dir + candidate[len(old_dir):]
                        break
                if remapped is not None:
                    matches.append((remapped, f, True))
                    matched = True
                    break
            if matched:
                continue

        # Pass 1: snapshot exact-match across ALL candidate slices.
        # GitHub #146 Axlred: a mesh mod that wraps its files in a
        # gamedata/ folder (gamedata/character/model/.../foo.pac)
        # used to match the gamedata-prefixed candidate against
        # _GAME_FILE_RE first and get imported as a NEW file at the
        # wrong path, so the real character/model/.../foo.pac vanilla
        # file was never replaced. Trying the snapshot match for every
        # slice BEFORE any regex fallback means the correctly-stripped
        # candidate (the one that names a real vanilla file) always
        # wins, regardless of how many wrapper dirs the author nested.
        for candidate in candidates:
            if snapshot.get_file_hash(candidate) is not None:
                matches.append((candidate, f, False))
                matched = True
                break
        if matched:
            continue

        # Pass 2: regex fallback for files that look like game files
        # but are not in the vanilla snapshot (mod adds a new file).
        # Prefer the most-stripped slice that resolves to an existing
        # game file on disk; otherwise take the first regex hit.
        regex_hit = None
        for candidate in candidates:
            if _GAME_FILE_RE.match(candidate):
                game_file = game_dir / candidate.replace("/", os.sep)
                if game_file.exists():
                    matches.append((candidate, f, False))
                    matched = True
                    break
                if regex_hit is None:
                    regex_hit = candidate
        if matched:
            continue
        if regex_hit is not None:
            matches.append((regex_hit, f, True))
            continue

    # A lone 0.pamt outside a numbered folder next to other files (a
    # meta/0.papgt, another folder): an index-only mod all the same. Left
    # here, it was dropped without a word, or packed as a new archive.
    if matches:
        matched = {p for _r, p, _n in matches}
        for pf in _lone_unnumbered_indexes(extracted_dir):
            if pf in matched:
                continue
            dir_name = _identify_index_only_dir(
                pf, game_dir, getattr(snapshot, "_db", None))
            # Next to the mod's own index for that folder it is a spare
            # (a backup of the game's, say), not a second one to install.
            if dir_name is not None and not any(
                    rel == f"{dir_name}/0.pamt" for rel, _p, _n in matches):
                logger.info("Index-only mod %s is for folder %s", pf, dir_name)
                matches.append((f"{dir_name}/0.pamt", pf, False))

    # If no matches found, check for unnumbered PAZ/PAMT mods
    # (e.g., mod ships "modname/0.paz" + "modname/0.pamt" without a numbered dir)
    if not matches:
        paz_files = list(extracted_dir.rglob("*.paz"))
        pamt_files = list(extracted_dir.rglob("*.pamt"))
        papgt_files = list(extracted_dir.rglob("0.papgt"))

        if paz_files and pamt_files:
            # Group by parent directory — each paz+pamt pair gets its own dir
            dirs_with_mods: dict[Path, tuple[list, list]] = {}
            for pf in paz_files:
                dirs_with_mods.setdefault(pf.parent, ([], []))[0].append(pf)
            for pf in pamt_files:
                dirs_with_mods.setdefault(pf.parent, ([], []))[1].append(pf)

            for mod_dir, (pazs, pamts) in dirs_with_mods.items():
                if pazs and pamts:
                    next_dir = _next_paz_directory(
                        game_dir, db=getattr(snapshot, "_db", None))
                    logger.info("Unnumbered PAZ mod in %s -> assigning %s",
                                mod_dir.name, next_dir)
                    for f in pazs + pamts:
                        matches.append((f"{next_dir}/{f.name}", f, True))

        elif pamt_files and not paz_files:
            # An index-only mod (a 0.pamt with no archive) outside a
            # numbered folder. Such an index points into the game's own
            # archives, so its archive table names the folder it is for.
            for pf in pamt_files:
                dir_name = _identify_index_only_dir(
                    pf, game_dir, getattr(snapshot, "_db", None))
                if dir_name is not None:
                    logger.info("Index-only mod %s is for folder %s",
                                pf, dir_name)
                    matches.append((f"{dir_name}/0.pamt", pf, False))

        elif paz_files and not pamt_files:
            # Some mods only ship PAZ without PAMT — still try to import
            next_dir = _next_paz_directory(
                game_dir, db=getattr(snapshot, "_db", None))
            logger.info("PAZ-only mod detected (no PAMT), assigning directory %s", next_dir)
            for f in paz_files:
                matches.append((f"{next_dir}/{f.name}", f, True))

    return matches


def _is_mod_written_dir(
    dir_name: str, game_dir: Path, snapshot: "SnapshotManager | None",
    vanilla_dir: "Path | None",
) -> bool:
    """True when game_dir/<dir_name> is a mod's applied folder, not vanilla.

    _detect_standalone_mod's size rule compares a mod's NNNN/0.pamt with
    whatever is at game_dir/NNNN. When that is a 0036+ folder another mod
    applied, a PAMT of the same size made the new mod entry patches of
    that mod's output instead of a folder of its own.

    The vanilla snapshot decides. Before hashing, the snapshot deletes
    every 0036+ folder except Steam language packs
    (SnapshotWorker._create_snapshot), so a 0036+ folder it doesn't list
    arrived afterwards. Steam can add a voice pack afterwards too, so
    language-pack slots stay exempt unless a CDUMM mod added the slot's
    0.pamt itself: a new-file row, or the pending_reverts record of a
    removed mod that no Apply has undone yet (not on a signed 2.04+ game,
    where nothing consumes that record). That is the rule Fix Everything
    uses (worker_process._run_fix, #458, #474).

    Returns False, which keeps the size rule, when there is no populated
    snapshot or a lookup fails.
    """
    try:
        if int(dir_name) < 36:
            return False
        has_snapshot = getattr(snapshot, "has_snapshot", None)
        if has_snapshot is None or not has_snapshot():
            return False
        if snapshot.get_file_hash(f"{dir_name}/0.pamt") is not None:
            return False
        from cdumm.archive.papgt_manager import language_pack_dirs
        if dir_name in language_pack_dirs(game_dir, vanilla_dir):
            db = getattr(snapshot, "_db", None)
            if db is None:
                return False
            added_by_cdumm = db.connection.execute(
                "SELECT 1 FROM mod_deltas WHERE is_new = 1 AND file_path = ? "
                "LIMIT 1", (f"{dir_name}/0.pamt",)).fetchone()
            if added_by_cdumm is None:
                # ...or one of a mod removed before an Apply undid it.
                from cdumm.archive.papgt_manager import game_uses_signed_index
                from cdumm.engine.pending_reverts import pending_new_pamt_dirs
                if (game_uses_signed_index(game_dir)
                        or dir_name not in pending_new_pamt_dirs(db.connection)):
                    return False
        return True
    except Exception as e:  # noqa: BLE001 - classification never fails an import
        logger.debug("Applied-folder check for %s failed (%s); using the "
                     "size rule", dir_name, e)
        return False


def _detect_standalone_mod(
    extracted_dir: Path, game_dir: Path, snapshot: SnapshotManager,
    config: "Config | None" = None, *, keep_size_rule: bool = False,
) -> dict[str, str] | None:
    """Detect if a mod ships standalone PAZ/PAMT in a numbered directory.

    A standalone mod has its own 0.paz + 0.pamt that are completely different
    from vanilla (different PAMT or PAZ size). These should get their own
    directory number instead of being treated as modifications.

    Returns {old_dir_prefix: new_dir} remap dict, or None if not standalone.
    The old_dir_prefix is relative to extracted_dir (e.g., "FatStacks10x/0036").

    A 0036+ folder already on disk is a base to compare against only when
    it is vanilla. One the snapshot doesn't list is a mod's applied folder
    (_is_mod_written_dir) and is treated like a truly-new one, so the mod
    gets its own number instead of becoming patches of another mod's
    output.

    That holds for a re-import too, where the folder can be the mod's own
    applied one: the re-import replaces the installed version, and the
    next Apply removes the old folder (_process_extracted_files).

    ``keep_size_rule`` keeps the old size rule for such a folder. CDUMM's
    own converted output sets it (Crimson Browser, loose-file and texture
    mods: the callers that pass source_archive_dir, and the mixed-format
    loose pass). Its NNNN/ folder is a copy convert_to_paz_mod made of
    game_dir/NNNN, so a folder of its own would be a full copy of that
    mod's archive.
    """
    remap: dict[str, str] = {}

    # Search recursively for numbered directories containing 0.paz + 0.pamt
    for d in extracted_dir.rglob("*"):
        if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
            continue
        dir_name = d.name
        mod_pamt = d / "0.pamt"
        mod_paz = d / "0.paz"
        if not mod_pamt.exists() or not mod_paz.exists():
            continue

        # Compare mod's files against vanilla (check both game dir and vanilla backup)
        vanilla_backup_dir = get_cdmods_root(config, game_dir) / "vanilla"
        game_pamt = game_dir / dir_name / "0.pamt"
        game_paz = game_dir / dir_name / "0.paz"
        backup_pamt = vanilla_backup_dir / dir_name / "0.pamt"
        backup_paz = vanilla_backup_dir / dir_name / "0.paz"

        if not game_pamt.exists():
            # Truly-new dir: no vanilla counterpart. Two mods both
            # shipping a brand-new numbered dir would otherwise collide
            # at the same path on apply (last-wins on the whole
            # archive). GitHub #59 (DoRoon, 2026-05-01): SwapButcherWith-
            # Barber + CharacterCreatorFemale both ship 0036/0.paz —
            # vanilla 0036/ doesn't exist, both record file_path
            # `0036/0.paz`, second-applied wipes the first. Treat as
            # standalone so each mod gets a unique remapped dir number
            # and both apply independently.
            is_standalone = True
            logger.info(
                "Standalone: %s is truly new (no vanilla counterpart) — "
                "remapping to unique dir so multiple mods can coexist",
                dir_name)
        elif not keep_size_rule and _is_mod_written_dir(
                dir_name, game_dir, snapshot, vanilla_backup_dir):
            is_standalone = True
            logger.info(
                "Standalone: %s on disk is a mod's folder, not vanilla "
                "(not in the snapshot) — remapping", dir_name)
        else:
            mod_pamt_size = mod_pamt.stat().st_size
            mod_paz_size = mod_paz.stat().st_size

            # Check against vanilla backup first (accurate), then game dir (may be modded)
            vanilla_pamt_size = backup_pamt.stat().st_size if backup_pamt.exists() else game_pamt.stat().st_size
            vanilla_paz_size = backup_paz.stat().st_size if backup_paz.exists() else (game_paz.stat().st_size if game_paz.exists() else 0)

            # A standalone mod has completely different content — different PAMT size
            # indicates entirely different file entries (truly a new directory).
            # Same PAMT size means same file entries, just modified content —
            # this is a regular patch even if PAZ size changed (file appending).
            if mod_pamt_size == vanilla_pamt_size:
                is_standalone = False
                logger.info("Modified vanilla: %s (same PAMT size, treating as patch, "
                             "PAZ %d vs %d)", dir_name, mod_paz_size, vanilla_paz_size)
            elif int(dir_name) < 36:
                # Vanilla directories (0000-0035): always treat as patch, even if
                # PAMT sizes differ (game update may have added/removed entries).
                # ENTR decomposition handles different PAMTs by matching entries
                # by path, so it works regardless of PAMT size differences.
                is_standalone = False
                logger.info("Modified vanilla: %s (PAMT size differs %d vs %d, but "
                             "vanilla dir — treating as patch for ENTR decomposition)",
                             dir_name, mod_pamt_size, vanilla_pamt_size)
            else:
                is_standalone = True
                logger.info("Standalone: %s has different PAMT (mod=%d vs vanilla=%d, "
                             "PAZ %d vs %d)",
                             dir_name, mod_pamt_size, vanilla_pamt_size,
                             mod_paz_size, vanilla_paz_size)

        if is_standalone:
            # Each standalone mod gets its own directory number so multiple
            # mods targeting the same directory can coexist.
            rel_parts = d.relative_to(extracted_dir).parts
            old_prefix = "/".join(rel_parts)
            new_dir = _next_paz_directory(
                game_dir, db=getattr(snapshot, "_db", None))
            remap[old_prefix] = new_dir
            logger.info("Standalone mod: remapping %s -> %s", old_prefix, new_dir)

    return remap if remap else None


def _game_index_path(game_dir: Path, dir_name: str, db=None) -> Path:
    """The vanilla ``NNNN/0.pamt``: the backup when there is one, else the
    game's own (the runtime route never changes it). ``db`` supplies the
    configured CDMods folder, as _try_paz_entry_import reads it."""
    try:
        from cdumm.storage.config import Config as _Config
        root = get_cdmods_root(_Config(db) if db is not None else None, game_dir)
        backup = root / "vanilla" / dir_name / "0.pamt"
        if backup.is_file():
            return backup
    except Exception as e:  # noqa: BLE001 - fall back to the game's copy
        logger.debug("No vanilla backup path for %s: %s", dir_name, e)
    return game_dir / dir_name / "0.pamt"


def _identify_index_only_dir(
    pamt_file: Path, game_dir: Path, db=None,
) -> str | None:
    """The game folder (0000-0035) an index-only mod's ``0.pamt`` is for.

    An index with no archive of its own points into the game's archives,
    so its per-archive table equals that folder's (the tables differ
    between folders). None when no folder or more than one matches, or
    the index can't be read: a table that matches no folder comes from
    another game build.
    """
    from cdumm.engine.stale_archive import pamt_paz_table
    try:
        table = pamt_paz_table(pamt_file.read_bytes())
    except (OSError, ValueError):
        return None
    if not table:
        return None
    hits = []
    for n in range(36):
        name = f"{n:04d}"
        game_pamt = _game_index_path(game_dir, name, db)
        if not game_pamt.is_file():
            continue
        try:
            with open(game_pamt, "rb") as f:
                head = f.read(16 + len(table) * 12)
            if pamt_paz_table(head) == table:
                hits.append(name)
        except (OSError, ValueError):
            continue
    return hits[0] if len(hits) == 1 else None


def _lone_unnumbered_indexes(extracted_dir: Path) -> list[Path]:
    """Every ``*.pamt`` outside a numbered folder with no ``.paz`` beside
    it: an index-only mod's index."""
    out = []
    for pf in sorted(extracted_dir.rglob("*.pamt")):
        if not pf.is_file():
            continue
        if pf.parent != extracted_dir and re.fullmatch(r"\d{4}", pf.parent.name):
            continue
        if any(pf.parent.glob("*.paz")):
            continue
        out.append(pf)
    return out


def _unmatched_index_problem(
    extracted_dir: Path, matches: list[tuple[str, Path, bool]],
    game_dir: Path, db=None,
) -> tuple[str | None, str | None]:
    """``(refusal, note)`` for lone unnumbered indexes not in ``matches``.

    _match_game_files gives such an index its folder by its archive table;
    when none matches, the index is for another build, and importing the
    rest of the mod without it would install it half. A mod that ships an
    archive has its content there: the index is a spare (a backup in a
    subfolder), so the mod installs and the note names what was left out.
    """
    matched = {p for _r, p, _n in matches}
    lost = [pf for pf in _lone_unnumbered_indexes(extracted_dir)
            if pf not in matched]
    if not lost:
        return None, None
    names = ", ".join(pf.relative_to(extracted_dir).as_posix() for pf in lost)
    if (any(rel.endswith(".paz") for rel, _p, _n in matches)
            or all(_identify_index_only_dir(pf, game_dir, db) is not None
                   for pf in lost)):
        return None, (
            f"CDUMM left out {names}: an archive index with no archive "
            f"(.paz) beside it, next to the files this mod installs.")
    return (
        f"This mod ships an archive index ({names}) with no archive (.paz). "
        f"Such an index can only point into your game's own archives, and "
        f"this one doesn't match any game folder of your game version: it "
        f"was made for another game version or platform, or the download "
        f"is incomplete. Get a version of the mod made for your game "
        f"version."), None


# When a new folder counts as a copy of a game folder. Measured on the
# game's folders 0000-0017: an index from 2.06 to 2.07.02 shares at least
# 98% of its files with 2.07.03's, both ways. The string table folders
# (0019-0033, 45 files each) and 0002, 0011, 0013 and 0016 (1 to 295) are
# left out: a mod that replaces every file of one is a translation or an
# override, not a copy the author changed a little.
_COPY_MIN_FILES = 500
_COPY_MIN_SHARE = 0.95


@lru_cache(maxsize=4)
def _cached_index_paths(pamt: str, mtime_ns: int, size: int) -> frozenset[str]:
    from cdumm.archive.paz_parse import parse_pamt
    return frozenset(
        e.path.replace("\\", "/").strip("/").lower()
        for e in parse_pamt(pamt, full_paths=True))


def _index_paths(pamt: Path) -> frozenset[str]:
    """The files an index lists, by full path.

    ``_load_vanilla_pamt`` keeps only a path's first folder and its name,
    so the string tables of every language read alike there
    (``gamedata//item.paloc``).
    """
    st = pamt.stat()
    return _cached_index_paths(str(pamt), st.st_mtime_ns, st.st_size)


def _short_paths_collide(paths: Iterable[str]) -> bool:
    """Whether two of ``paths`` share their first folder and file name.
    _try_paz_entry_import knows files by those only and keeps one of them."""
    seen = set()
    for p in paths:
        key = (p.partition("/")[0], p.rpartition("/")[2])
        if key in seen:
            return True
        seen.add(key)
    return False


def _game_folder_copied(mod_pamt: Path, game_dir: Path, db=None) -> str | None:
    """The game folder (0000-0035) ``mod_pamt`` is a copy of, if any.

    A copy lists nearly all of that folder's files, and little else
    (_COPY_MIN_FILES, _COPY_MIN_SHARE). A folder of the mod's own files,
    or one that overrides some of a game folder's, is no copy: CDUMM
    installs it as its own folder.
    """
    try:
        mod_size = mod_pamt.stat().st_size
        mod_paths = _index_paths(mod_pamt)
    except Exception as e:  # noqa: BLE001 - not a readable index: no copy
        logger.debug("Copy check of %s failed: %s", mod_pamt, e)
        return None
    if len(mod_paths) < _COPY_MIN_FILES * _COPY_MIN_SHARE:
        return None
    for n in range(36):
        name = f"{n:04d}"
        game_pamt = _game_index_path(game_dir, name, db)
        try:
            game_size = game_pamt.stat().st_size
        except OSError:
            continue
        # The index's size follows its file count: skip folders that
        # can't hold about as many files.
        if game_size * 4 > 5 * mod_size or game_size * 5 < 4 * mod_size:
            continue
        try:
            game_paths = _index_paths(game_pamt)
        except Exception as e:  # noqa: BLE001 - an unreadable folder isn't it
            logger.debug("Copy check: %s unreadable: %s", game_pamt, e)
            continue
        common = len(mod_paths & game_paths)
        # Full paths: no two game folders share this much.
        if (len(game_paths) >= _COPY_MIN_FILES
                and common >= _COPY_MIN_SHARE * len(game_paths)
                and common >= _COPY_MIN_SHARE * len(mod_paths)):
            return name
    return None


def _remap_game_folder_copies(
    matches: list[tuple[str, Path, bool]], game_dir: Path, db=None,
) -> tuple[list[tuple[str, Path, bool]], list[str], list[tuple[str, Path, bool]]]:
    """Move a new folder that is a copy of a game folder onto that folder.

    A whole copy of a game folder shipped without its number, or as
    0036+, used to install as a folder of its own: every file in it,
    changed or not, replaced the game's, and an old copy put back every
    file a game update had changed. Onto its game folder it is imported
    like a numbered repack: only the files that differ, after the checks
    for another game build.

    An import by entry drops files the mod adds, and all but one of the
    files whose short paths collide (some game folders hold such, 0010
    among them). A copy with either stays a folder of its own, but is
    still checked.

    Returns the matches, one note per folder, and the rows of those
    folders under their game folder's name for _stale_archive_refusals.
    """
    copies: dict[str, str] = {}
    whole: dict[str, str] = {}
    for rel, path, is_new in matches:
        m = re.match(r"^(\d{4})/0\.pamt$", rel)
        if not m or not is_new or m.group(1) in copies or m.group(1) in whole:
            continue
        target = _game_folder_copied(path, game_dir, db)
        if target is not None:
            mod_paths = _index_paths(path)
            adds = mod_paths - _index_paths(_game_index_path(game_dir, target, db))
            into = whole if adds or _short_paths_collide(mod_paths) else copies
            into[m.group(1)] = target
    out = []
    check_only = []
    for rel, path, is_new in matches:
        d, _, rest = rel.partition("/")
        if d in copies and is_new:
            new_rel = f"{copies[d]}/{rest}"
            out.append((new_rel, path,
                        not (game_dir / copies[d] / rest).exists()))
        else:
            out.append((rel, path, is_new))
            if d in whole and is_new:
                game_rel = f"{whole[d]}/{rest}"
                check_only.append(
                    (game_rel, path, not (game_dir / game_rel).exists()))
    notes = [
        f"This mod ships a copy of the game's {target} folder under "
        f"another name. CDUMM treats it as changes to {target} and imports "
        f"only the files in it that differ from your game."
        for target in sorted(set(copies.values()))]
    notes += [
        f"This mod ships a copy of the game's {target} folder under "
        f"another name. CDUMM installs all of it, so every file in it "
        f"replaces your game's. If the mod was made for an older game "
        f"version, files the game has updated since go back to their old "
        f"versions; check the mod is made for your game version."
        for target in sorted(set(whole.values()))]
    for d, target in (copies | whole).items():
        logger.info("Folder %s of this mod is a copy of game folder %s", d, target)
    return out, notes, check_only


def _unchanged_index_only(
    matches: list[tuple[str, Path, bool]], game_dir: Path, db=None,
) -> list[str]:
    """``NNNN/0.pamt`` rows of index-only mods (no archive of the mod's in
    that folder) whose bytes are the game's own index."""
    paz_dirs = {rel.split("/", 1)[0] for rel, _p, _n in matches
                if re.match(r"^\d{4}/\d+\.paz$", rel)}
    out = []
    for rel, path, is_new in matches:
        m = re.match(r"^(\d{4})/0\.pamt$", rel)
        if not m or is_new or m.group(1) in paz_dirs:
            continue
        try:
            if path.read_bytes() == _game_index_path(
                    game_dir, m.group(1), db).read_bytes():
                out.append(rel)
        except OSError:
            continue
    return out


def _orphan_index_dirs(matches: list[tuple[str, Path, bool]]) -> list[str]:
    """Folders a mod ships a new ``NNNN/0.pamt`` for with no archive.

    A folder the game doesn't have has no archive for the index to point
    into, so the game can't read anything from it.
    """
    paz_dirs = {rel.split("/", 1)[0] for rel, _p, _n in matches
                if re.match(r"^\d{4}/\d+\.paz$", rel)}
    return sorted(
        rel.split("/", 1)[0] for rel, _p, is_new in matches
        if is_new and re.match(r"^\d{4}/0\.pamt$", rel)
        and rel.split("/", 1)[0] not in paz_dirs)


def _stale_archive_refusals(
    matches: list[tuple[str, Path, bool]], extracted_dir: Path,
    game_dir: Path, db=None,
) -> tuple[list[str], list[str]]:
    """``(refusals, spares)`` for the modified game archives and indexes in
    ``matches`` that were made for another game build (see
    :mod:`stale_archive`): a refusal line for each, and the ``NNNN/0.pamt``
    of the folders where it is only an index beside a mod whose archives
    are elsewhere. Such an index is a leftover, not what the mod installs.

    Importing one would store every file the game has updated since as a
    change the mod makes, and installing it would put the old copies back.
    A new folder that is a copy of a game folder was already moved onto
    that folder (_remap_game_folder_copies); other new folders carry only
    the mod's own files and aren't checked.
    """
    from cdumm.engine.stale_archive import (
        index_build_reasons,
        is_own_pack,
        papgt_build_reasons,
        paver_build_reasons,
        stale_message,
    )

    shipped: dict[str, set[int]] = {}
    sizes: dict[str, dict[int, int]] = {}
    mod_pamts: dict[str, Path] = {}
    for rel, path, is_new in matches:
        m = re.match(r"^(\d{4})/(\d+)\.(paz|pamt)$", rel)
        if not m:
            continue
        d, idx, ext = m.group(1), int(m.group(2)), m.group(3)
        # An archive the mod adds to a game folder is one it ships too.
        if is_new and (ext != "paz" or not _game_index_path(
                game_dir, d, db).is_file()):
            continue
        if ext == "paz":
            shipped.setdefault(d, set()).add(idx)
            try:
                sizes.setdefault(d, {})[idx] = path.stat().st_size
            except OSError:
                pass
            sibling = path.parent / "0.pamt"
            if sibling.is_file():
                mod_pamts.setdefault(d, sibling)
        elif idx == 0:
            mod_pamts[d] = path
            shipped.setdefault(d, set())
    if not shipped:
        return [], []

    meta_reasons: list[str] = []
    for name, check in (("0.papgt", papgt_build_reasons),
                        ("0.paver", paver_build_reasons)):
        found = [p for p in extracted_dir.rglob(name)
                 if p.is_file() and p.parent.name.lower() == "meta"]
        game_meta = game_dir / "meta" / name
        if len(found) != 1 or not game_meta.is_file():
            continue
        try:
            if name == "0.papgt":
                touched = {rel.split("/", 1)[0] for rel, _p, _n in matches}
                meta_reasons += check(found[0], game_meta, touched)
            else:
                meta_reasons += check(found[0], game_meta)
        except Exception as e:  # noqa: BLE001 - advisory metadata only
            logger.debug("%s build check failed: %s", name, e)

    ships_archive = any(rel.endswith(".paz") for rel, _p, _n in matches)
    out: list[str] = []
    spares: list[str] = []
    for d in sorted(shipped):
        reasons = list(meta_reasons)
        van_pamt = _game_index_path(game_dir, d, db)
        mod_pamt = mod_pamts.get(d)
        if mod_pamt is not None and van_pamt.is_file():
            try:
                mod_raw = mod_pamt.read_bytes()
                mod_paths = _index_paths(mod_pamt)
                van_paths = _index_paths(van_pamt)
                if is_own_pack(mod_raw, shipped[d], mod_paths, van_paths):
                    continue
                reasons += index_build_reasons(
                    d, mod_raw, van_pamt.read_bytes(),
                    shipped_paz=shipped[d],
                    mod_paths=mod_paths,
                    vanilla_paths=van_paths,
                    shipped_sizes=sizes.get(d))
            except (OSError, ValueError) as e:
                logger.debug("Build check of %s/0.pamt failed: %s", d, e)
        if not reasons:
            continue
        if not shipped[d] and ships_archive:
            spares.append(f"{d}/0.pamt")
            continue
        files = ([f"{d}/{i}.paz" for i in sorted(shipped[d])]
                 or [f"{d}/0.pamt"])
        out.extend(stale_message(f, reasons) for f in files)
    return out, spares


def _drop_spare_indexes(
    matches: list[tuple[str, Path, bool]],
) -> list[tuple[str, Path, bool]]:
    """``matches`` without the second copies of an index: when one lies
    beside the archive it lists, another for the same folder
    (``Backup/0008/0.pamt``) is a spare."""
    paz_parents: dict[str, set[Path]] = {}
    for rel, path, _new in matches:
        if rel.endswith(".paz"):
            paz_parents.setdefault(rel.split("/", 1)[0], set()).add(path.parent)
    beside = {rel for rel, path, _new in matches if rel.endswith("/0.pamt")
              and path.parent in paz_parents.get(rel.split("/", 1)[0], ())}
    out = []
    for rel, path, is_new in matches:
        if rel in beside and path.parent not in paz_parents[rel.split("/", 1)[0]]:
            logger.info("Left out %s: a spare of %s", path, rel)
            continue
        out.append((rel, path, is_new))
    return out


@dataclass
class _AddedArchives:
    """What _split_added_archives did with the archives a mod adds."""
    matches: list[tuple[str, Path, bool]]
    # The index to store for a match, where it isn't the file's own bytes.
    indexes: dict[str, bytes] = field(default_factory=dict)
    # Folders the archives were taken out of.
    folders: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)
    error: str | None = None


def _loose_files_beside(folder: Path) -> list[str]:
    """The loose game files in a mod's ``NNNN`` folder,
    as ``NNNN/<path>``. Documents, preview images and patch files
    (_register_partial_patches_into_result installs those) aren't any."""
    from cdumm.engine.crimson_browser_handler import _is_partial_patch_file

    not_game = {".paz", ".pamt", *READER_EXTENSIONS}
    return sorted(
        f"{folder.name}/{f.relative_to(folder).as_posix()}"
        for f in folder.rglob("*")
        if f.is_file() and f.suffix.lower() not in not_game
        and f.name.lower() not in _SKIP_LOOSE_FILES
        and not _is_partial_patch_file(f))


def _left_out_loose_note(
    matches: list[tuple[str, Path, bool]],
) -> str | None:
    """A note naming the loose files in numbered folders next to a pack
    (``0012/...`` beside ``0036/0.paz``): only the pack is installed."""
    packs = {path.parent for rel, path, _new in matches
             if rel.endswith(".paz") and re.fullmatch(r"\d{4}", path.parent.name)}
    loose = sorted({
        f for root in {p.parent for p in packs} for d in root.iterdir()
        if d.is_dir() and re.fullmatch(r"\d{4}", d.name)
        and not any(d.glob("*.paz"))
        for f in _loose_files_beside(d)})
    if not loose:
        return None
    shown = ", ".join(loose[:5])
    if len(loose) > 5:
        shown += f" and {len(loose) - 5} more"
    return (f"CDUMM installed this mod's archive (.paz) and left out {shown}: "
            f"loose files can't be installed together with it. Import them "
            f"as a mod of their own, without the archive.")


def _split_added_archives(
    matches: list[tuple[str, Path, bool]], extracted_dir: Path,
    game_dir: Path, db=None,
) -> _AddedArchives:
    """Give each archive a mod adds to a folder a folder of its own.

    ``0008/1.paz`` with a ``0008/0.pamt`` that lists it (the way some
    localization mods ship) can't be installed in 0008: that takes a change
    of the game's index. Stored as it was, it made every Apply refuse all
    mods. Its files are all the mod's, so it is stored as a pack in a new
    folder, with the part of the index that lists them.

    One whose files can't be read refuses the mod here, by name; one the
    index lists nothing in is left out, with a note. So are loose files
    beside an added archive. An archive for a new folder with no index is
    refused too: Apply would refuse every mod for it. A game without the
    signed index takes the files as they are and needs none of this.
    """
    from cdumm.archive.papgt_manager import game_uses_signed_index
    from cdumm.engine.added_archive import added_archive_index
    from cdumm.engine.runtime_apply import unpack_standalone_paz_entries
    from cdumm.engine.stale_archive import pamt_paz_table

    if not game_uses_signed_index(game_dir):
        return _AddedArchives(matches)
    rels = {rel for rel, _p, _n in matches}
    done = _AddedArchives([])
    left_out: list[str] = []
    no_index = sorted(
        path.relative_to(extracted_dir).as_posix()
        for rel, path, is_new in matches
        if is_new and re.fullmatch(r"\d{4}/\d+\.paz", rel)
        and f"{rel[:4]}/0.pamt" not in rels
        and not _game_index_path(game_dir, rel[:4], db).is_file())
    if no_index:
        done.error = (
            f"This mod ships {', '.join(no_index)} without the archive index "
            f"(0.pamt) that lists the files in it, so the game can't read "
            f"anything from it. The download may be incomplete: get the mod "
            f"again, or ask its author for the missing 0.pamt.")
        return done
    beside: set[Path] = set()
    for rel, path, is_new in matches:
        d, _, name = rel.partition("/")
        m = re.fullmatch(r"(\d+)\.paz", name)
        game_index = _game_index_path(game_dir, d, db)
        in_game_folder = game_index.is_file()
        if not (m and is_new and re.fullmatch(r"\d{4}", d) and (
                in_game_folder or (f"{d}/0.pamt" in rels
                                   and f"{d}/0.paz" not in rels))):
            done.matches.append((rel, path, is_new))
            continue
        paz_index = int(m.group(1))
        index_file = path.parent / "0.pamt"
        try:
            if in_game_folder and paz_index < len(
                    pamt_paz_table(game_index.read_bytes())):
                done.error = (
                    f"{rel} is one of your game's own archives, and it is "
                    f"missing from your game folder. Verify the game files "
                    f"in Steam, then import the mod again.")
                return done
            index = None
            if index_file.is_file():
                index = added_archive_index(
                    index_file.read_bytes(), paz_index, path.stat().st_size)
            if index is not None:
                # Apply reads every file; one it can't read there would
                # stop the other mods too.
                unpack_standalone_paz_entries(index, path.read_bytes())
        except Exception as e:  # noqa: BLE001 - any read or decode failure
            done.error = (
                f"This mod adds an archive to the game's files ({rel}), and "
                f"CDUMM can't read it with the mod's index ({d}/0.pamt): "
                f"{e}. The download may be damaged, or the mod is made for "
                f"another game version. Get a version of the mod made for "
                f"your game version.")
            return done
        done.folders.add(d)
        if re.fullmatch(r"\d{4}", path.parent.name):
            beside.add(path.parent)
        if index is None:
            left_out.append(rel)
            continue
        new_dir = _next_paz_directory(game_dir, db=db)
        logger.info("Archive %s is added by the mod: stored as %s/0.paz",
                    rel, new_dir)
        done.matches.append((f"{new_dir}/0.paz", path, True))
        done.matches.append((f"{new_dir}/0.pamt", index_file, True))
        done.indexes[f"{new_dir}/0.pamt"] = index
    # The folder's index lists the added archives too; what is left of the
    # mod there is read with it at import and doesn't need it stored.
    done.matches = [m for m in done.matches
                    if m[0] not in {f"{d}/0.pamt" for d in done.folders}]
    loose = sorted({f for folder in beside for f in _loose_files_beside(folder)})
    if loose:
        shown = ", ".join(loose[:5])
        if len(loose) > 5:
            shown += f" and {len(loose) - 5} more"
        done.notes.append(
            f"CDUMM left out {shown}: loose files can't be installed "
            f"together with an archive (.paz) in the same folder. Import "
            f"them as a mod of their own, without the archive.")
    if left_out:
        note = (f"CDUMM left out {', '.join(left_out)}: the mod's index "
                f"(0.pamt) lists no file in it, so the game can't read "
                f"anything from it.")
        if done.matches:
            done.notes.append(note)
        else:
            done.error = "\n".join(
                [note, *(done.notes or ["There is nothing to install."])])
    return done


_assigned_dirs: set[int] = set()  # track dirs assigned in current import batch


def clear_assigned_dirs() -> None:
    """Clear the assigned directory tracker. Call after Apply completes."""
    _assigned_dirs.clear()


def _next_paz_directory(game_dir: Path, db=None) -> str:
    """Find the next available PAZ directory number (0036+).

    Sources of "occupied" dir numbers, in order:
    1. Filesystem dirs in game_dir (NNNN/ already on disk)
    2. ``_assigned_dirs`` (current import batch reservations)
    3. ``db.mod_deltas.file_path`` prefixes when ``db`` is provided
       — covers mods imported in a previous worker process that
       haven't been Applied to disk yet. Without this, two
       cross-process imports both pick the same number and collide
       on Apply (R4 follow-up to the GitHub #59 fix).
    """
    existing = set()
    for d in game_dir.iterdir():
        if d.is_dir() and d.name.isdigit() and len(d.name) == 4:
            existing.add(int(d.name))
    existing |= _assigned_dirs

    # Dir numbers claimed by the live/vanilla PAPGT even with no dir on
    # disk: Crimson Desert 2.0 ships placeholder entries 0036-0040
    # (optional language-pack slots). A standalone mod remapped onto one
    # of those numbers inherits the placeholder's is_optional flags at
    # PAPGT rebuild and the game never mounts it (GitHub #383).
    from cdumm.archive.papgt_manager import reserved_papgt_dir_numbers
    try:
        vanilla_root = get_cdmods_root(None, game_dir) / "vanilla"
    except Exception:
        vanilla_root = None
    existing |= reserved_papgt_dir_numbers(game_dir, vanilla_root)

    if db is not None:
        try:
            rows = db.connection.execute(
                "SELECT DISTINCT file_path FROM mod_deltas").fetchall()
            for (fp,) in rows:
                if not fp:
                    continue
                head = fp.split("/", 1)[0]
                if head.isdigit() and len(head) == 4:
                    existing.add(int(head))
        except Exception as e:
            logger.debug("DB-aware dir scan failed (%s); "
                         "falling back to filesystem-only", e)

    # Start from 36 (base game uses 0000-0035)
    for n in range(36, 9999):
        if n not in existing:
            _assigned_dirs.add(n)
            return f"{n:04d}"
    raise RuntimeError("No available PAZ directory numbers (36-9999 all used)")


_CHECKING_TABLES = contextvars.ContextVar("checking_tables", default=False)


def _card_ids(db) -> set[int]:
    return {i for (i,) in db.connection.execute("SELECT id FROM mods")}


def _check_part_list(result, db, given: dict, before: set[int],
                     tables: list[tuple]) -> None:
    """A mod's own copy of the game's list of character parts that doesn't
    read is left out here (``part_prefab_rows_207``); a new card with
    nothing else isn't kept. ``before``: the cards there were; ``tables``:
    the whole data tables just left out, ``(name, why, more)``."""
    from cdumm.engine import part_prefab_rows_207 as P
    from cdumm.engine.whole_tables import holds_more
    new = _card_ids(db) - before
    for mid in sorted(new | {result.mod_id} - {None}):
        why = P.take_unreadable(db, mid, Path(given["game_dir"]))
        if why is None:
            continue
        logger.warning("%s of mod %s can't be read: %s", P.FILE, mid, why)
        more = holds_more(db, mid, set())
        if not more and new == {result.mod_id} \
                and result.companions_of is None:
            from cdumm.engine.mod_manager import ModManager
            ModManager(db, given["deltas_dir"]).remove_mod(mid)
            result.mod_id = None
            result.changed_files = []
            result.content_refused = True
            result.error = "\n".join([
                *([("This mod installs only whole data tables, and CDUMM "
                    "can't use them:")] if tables else []),
                *(f"- {t}: {w}" for t, w, _more in tables),
                (f"Left out: the mod's copy of {P.FILE} can't be read "
                 f"({why}). The mod's card holds nothing else, so it does "
                 f"nothing.") if tables else
                (f"This mod installs only {P.FILE}, and its copy can't be "
                 f"read ({why}).")])
            return
        _add_note(result, (
            f"Left out: the mod's copy of {P.FILE} can't be read ({why}). "
            f"The mod's other files are not affected.") if more else (
            f"Left out: the mod's copy of {P.FILE} can't be read ({why}). "
            f"The mod's card holds nothing else, so it does nothing."))
        result.changed_files = [
            f for f in result.changed_files if P.full_path(
                f.get("entry_path") if isinstance(f, dict) else f) is None]


def _checks_whole_tables(importer):
    """Wrap an importer: the data tables it installed whole are checked
    once the outermost one is done (``whole_tables.check_import``). What
    they change is said, and one CDUMM can't use is taken off the card."""
    sig = inspect.signature(importer)

    @functools.wraps(importer)
    def run(*args, **kwargs):
        given = sig.bind(*args, **kwargs).arguments
        if _CHECKING_TABLES.get() or given["db"] is None:
            return importer(*args, **kwargs)
        from cdumm.engine import whole_tables as W
        db, game_dir = given["db"], Path(given["game_dir"])
        before = W.table_rows(db)
        cards = _card_ids(db)
        token = _CHECKING_TABLES.set(True)
        try:
            result = importer(*args, **kwargs)
        finally:
            _CHECKING_TABLES.reset(token)
        if result is None or result.error:
            return result
        try:
            check = W.check_import(db, W.game_tables(game_dir), game_dir,
                                   result.mod_id, before)
        except Exception:  # Apply checks every table again
            db.connection.rollback()
            logger.exception("whole tables of %s not checked", result.name)
            return result
        for note in check.used:
            _add_note(result, note)
        _check_part_list(result, db, given, cards, check.left)
        if result.error:
            return result
        if (result.mod_id in check.empty
                and given.get("existing_mod_id") is None
                and result.companions_of is None
                and _card_ids(db) - cards <= {result.mod_id}):
            # Nothing CDUMM can use, so no card either.
            from cdumm.engine.mod_manager import ModManager
            ModManager(db, given["deltas_dir"]).remove_mod(result.mod_id)
            result.mod_id = None
            result.changed_files = []
            result.content_refused = True
            result.error = "\n".join(
                [("This mod installs only whole data tables, and CDUMM "
                  "can't use them:"),
                 *(f"- {t}: {why}" for t, why, _more in check.left)])
            return result
        for table, why, more in check.left:
            _add_note(result, (
                f"Left out: the whole data table {table}: {why}. The mod's "
                f"other files are not affected.") if more else (
                f"Left out: the whole data table {table}: {why}. The mod's "
                f"card holds nothing else, so it does nothing on this game "
                f"version."))
        result.changed_files = [
            f for f in result.changed_files
            if (f.get("entry_path") if isinstance(f, dict) else f)
            not in check.taken_off]
        return result
    return run


@_checks_whole_tables
@_tells_no_mod
def import_from_7z(
    archive_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Import a mod from a 7z archive by extracting and treating as folder."""
    mod_name = archive_path.stem
    result = ModImportResult(mod_name)

    with import_staging_dir(game_dir) as tmp:
        tmp_path = Path(tmp)
        try:
            import py7zr
            from cdumm.engine.safe_extract import safe_extract_7z
            with py7zr.SevenZipFile(archive_path, 'r') as z:
                safe_extract_7z(z, tmp_path)
        except Exception as e:
            result.error = f"Failed to extract 7z: {e}"
            return result

        # Unpack any nested archives so format detectors see folders.
        _extract_nested_archives(tmp_path)
        if files := _files_without_table(tmp_path):
            return _import_without_table(
                import_from_folder, tmp_path, files, mod_name, game_dir, db,
                snapshot, deltas_dir, existing_mod_id=existing_mod_id)

        # Stage ASI plugins (mirrors import_from_zip).
        asi_staged = _stage_asi_files(tmp_path, deltas_dir)

        # Delegate to the shared post-extraction logic
        result = _import_from_extracted(
            tmp_path, game_dir, db, snapshot, deltas_dir,
            mod_name, existing_mod_id)
        if asi_staged and not result.asi_staged:
            result.asi_staged = list(asi_staged)
        # GitHub #120: bare loose-loader 7z (only .asi or .addon64).
        if (asi_staged and result.error and result.mod_id is None
                and not result.content_refused):
            _bare_loose_loader_result(
                result, asi_staged, game_dir, tmp_path)
        return result


_NESTED_ARCHIVE_EXTS = (".zip", ".7z", ".rar")
_NESTED_EXTRACT_MAX_DEPTH = 5  # zip-bomb / runaway-recursion guard


def _extract_nested_archives(extracted_dir: Path,
                              _depth: int = 0) -> None:
    """Walk `extracted_dir` and unpack any inner .zip / .7z / .rar
    archives into same-stem sibling directories. Recurses up to
    _NESTED_EXTRACT_MAX_DEPTH levels.

    Behavior:
      * Inner archive `english.zip` becomes directory `english/`,
        and `english.zip` is removed.
      * If `english/` already exists, the unpacked dir is named
        `english_1/`, `english_2/`, etc. (no clobbering).
      * Corrupt archives are skipped with a warning, not raised —
        a single bad inner zip must not abort the whole import.
      * 7z and rar inner archives are unpacked via the same
        py7zr / 7-Zip executable paths the top-level importers
        use.
    """
    if _depth >= _NESTED_EXTRACT_MAX_DEPTH:
        logger.warning("Nested-archive extraction depth limit (%d) reached at %s",
                       _NESTED_EXTRACT_MAX_DEPTH, extracted_dir)
        return

    inner_archives: list[Path] = []
    for f in extracted_dir.rglob("*"):
        if not f.is_file():
            continue
        if f.suffix.lower() in _NESTED_ARCHIVE_EXTS:
            inner_archives.append(f)

    if not inner_archives:
        return

    logger.info("Nested archives found at depth %d: %d file(s)",
                _depth, len(inner_archives))

    any_extracted = False
    for archive in inner_archives:
        if not archive.exists():
            # A previous iteration may have removed it (shouldn't
            # happen given the gather-first-then-extract loop, but
            # cheap guard against future refactors).
            continue
        target = archive.parent / archive.stem
        if target.exists():
            i = 1
            while (archive.parent / f"{archive.stem}_{i}").exists():
                i += 1
            target = archive.parent / f"{archive.stem}_{i}"
        try:
            target.mkdir(parents=True)
        except OSError as e:
            logger.warning("Could not create nested-extract dir %s: %s", target, e)
            continue

        ext = archive.suffix.lower()
        try:
            if ext == ".zip":
                from cdumm.engine.safe_extract import safe_extract_zip
                with _open_zip_utf8(archive) as zf:
                    safe_extract_zip(zf, target)
            elif ext == ".7z":
                import py7zr
                from cdumm.engine.safe_extract import safe_extract_7z
                with py7zr.SevenZipFile(archive, 'r') as z:
                    safe_extract_7z(z, target)
            elif ext == ".rar":
                seven_z = _find_7z()
                if not seven_z:
                    logger.warning("Skipping nested .rar (no 7-Zip found): %s",
                                   archive.name)
                    target.rmdir()
                    continue
                _no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.run(
                    [seven_z, "x", str(archive), f"-o{target}", "-y"],
                    capture_output=True, timeout=120,
                    creationflags=_no_window,
                )
                if proc.returncode != 0:
                    logger.warning("Nested .rar extraction failed for %s",
                                   archive.name)
                    shutil.rmtree(target, ignore_errors=True)
                    continue
        except (zipfile.BadZipFile, Exception) as e:
            logger.warning("Skipping corrupt nested archive %s: %s",
                           archive.name, e)
            shutil.rmtree(target, ignore_errors=True)
            continue

        archive.unlink()
        any_extracted = True

    if any_extracted:
        # Recurse: an inner archive may itself have contained
        # archives (zip-of-zip-of-zip). Bounded by _depth guard.
        _extract_nested_archives(extracted_dir, _depth=_depth + 1)


_FIND_7Z_DEFAULT_PATHS: list[str] = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
]

# macOS / Linux 7-Zip install conventions. The modern Homebrew formula
# is ``sevenzip`` (binary name ``7zz``); the legacy ``p7zip`` formula
# (binary ``7z``) is deprecated but still around on older systems.
# Homebrew's ``/opt/homebrew/opt/<formula>/bin`` symlink is created
# whether or not the user has run ``brew link`` — checking it directly
# means CDUMM finds 7-Zip even when ``which 7zz`` returns nothing.
_FIND_7Z_UNIX_PATHS: list[str] = [
    # Apple Silicon Homebrew (modern sevenzip formula)
    "/opt/homebrew/opt/sevenzip/bin/7zz",
    "/opt/homebrew/bin/7zz",
    "/opt/homebrew/bin/7z",
    # Intel macOS Homebrew + most Linux distros
    "/usr/local/opt/sevenzip/bin/7zz",
    "/usr/local/bin/7zz",
    "/usr/local/bin/7z",
    # System-package-manager paths (apt / dnf / pacman / Linuxbrew)
    "/usr/bin/7zz",
    "/usr/bin/7z",
    "/home/linuxbrew/.linuxbrew/bin/7zz",
]

# Binary names to try via ``shutil.which`` in PATH order. ``7zz`` first
# so modern Homebrew wins when both are installed; ``7za`` covers the
# old Linux ``p7zip-full-rar`` packaging where the RAR-capable binary
# is renamed.
_FIND_7Z_CANDIDATE_NAMES: tuple[str, ...] = ("7zz", "7z", "7za")

# Documented registry locations the official 7-Zip installer writes:
#   HKLM\SOFTWARE\7-Zip\Path                 (admin / system install)
#   HKCU\Software\7-Zip\Path                 (user install)
#   HKLM\SOFTWARE\WOW6432Node\7-Zip\Path     (32-bit on 64-bit Windows)
# Value is the install directory. The exe is `<dir>\7z.exe`.
_FIND_7Z_REGISTRY_KEYS: list[tuple[str, str]] = [
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\7-Zip"),
    ("HKEY_CURRENT_USER", r"Software\7-Zip"),
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\7-Zip"),
]


def _find_7z_in_registry() -> str | None:
    """Read the 7-Zip install path from the Windows registry.

    Returns the absolute path to `7z.exe` if any documented key
    points at a directory containing the executable, else None.
    Silently returns None on non-Windows platforms — ``import winreg``
    raises ``ModuleNotFoundError`` there, which the bare ``except
    ImportError`` below catches.
    """
    if not IS_WINDOWS:
        return None
    try:
        import winreg
    except ImportError:
        return None
    hives = {
        "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
        "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
    }
    for hive_name, sub in _FIND_7Z_REGISTRY_KEYS:
        hive = hives.get(hive_name)
        if hive is None:
            continue
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
        except (FileNotFoundError, OSError):
            continue
        if not value:
            continue
        candidate = Path(value) / "7z.exe"
        if candidate.exists():
            return str(candidate)
    return None


def _find_7z() -> str | None:
    """Locate the 7-Zip executable. Cross-platform.

    Windows search order:
      1. Default install paths (Program Files / Program Files (x86))
      2. Windows registry — covers Scoop, custom installs, NanaZip,
         and any case where 7-Zip isn't on PATH (the installer does
         not add itself to PATH by default).
      3. PATH lookup via shutil.which.

    macOS / Linux search order:
      1. Hard-coded Homebrew + system-package paths (``/opt/homebrew/...``,
         ``/usr/local/bin/...``, ``/usr/bin/...``). The Homebrew
         ``sevenzip`` formula sometimes doesn't get linked into
         ``/opt/homebrew/bin``, so we check the ``opt`` cellar path
         too — that one is always created.
      2. PATH lookup via shutil.which, trying ``7zz`` (modern
         Homebrew), ``7z`` (legacy p7zip), then ``7za``.

    Returns the absolute path to the 7-Zip executable, or None when
    nothing usable was found. ``import_from_rar`` surfaces a clear
    install-instruction error message in the latter case.
    """
    if IS_WINDOWS:
        for candidate in _FIND_7Z_DEFAULT_PATHS:
            if Path(candidate).exists():
                return candidate
        from_registry = _find_7z_in_registry()
        if from_registry:
            return from_registry
        for name in _FIND_7Z_CANDIDATE_NAMES:
            found = shutil.which(name)
            if found:
                return found
        return None

    # POSIX (macOS / Linux): cellar / opt paths first, then PATH.
    for candidate in _FIND_7Z_UNIX_PATHS:
        if Path(candidate).exists():
            return candidate
    for name in _FIND_7Z_CANDIDATE_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def _extract_rar(archive_path: Path, dest: Path) -> str | None:
    """Extract a RAR archive into ``dest``. Returns None on success,
    error string on failure.

    Tries every RAR extractor that's plausibly installed, in order of
    preference, and falls through on failure. The order accounts for
    real-world RAR support gaps:

    - **7z / 7zz** (Windows 7-Zip, modern Homebrew sevenzip): works
      for classic RAR4 and basic RAR5 archives. Critical caveat:
      open-source 7zz on macOS / Linux does NOT include RARLAB's
      proprietary RAR5 codec, so newer RAR5 archives that use the v6
      compression methods (``Method = v6:128K:m5`` and similar)
      partially extract — directory structure created, file contents
      report ``Unsupported Method`` errors and exit code 2. The
      Windows 7-Zip ships ``Codecs/Rar.dll`` from RARLAB and handles
      everything; that's why this same RAR works in the Windows VM
      but not under Homebrew sevenzip on macOS.

    - **unar** (The Unarchiver, BSD-licensed, ``brew install unar``
      / ``apt install unar``): handles RAR5 v6 archives that 7zz
      can't, including the ``character_underwear`` mod that exposed
      this gap. The CLI uses different flags from 7-Zip.

    - **bsdtar** (libarchive, ships with macOS by default at
      ``/usr/bin/bsdtar``, optional on Linux): handles RAR5 via
      libarchive 3.7+. Extracts cleanly when neither 7z nor unar are
      installed — important because it means CDUMM works on a fresh
      macOS install with no extra Homebrew packages.

    Each attempt extracts into a fresh subdirectory so partial output
    from a failed attempt doesn't contaminate the next one.
    """
    from cdumm.platform import subprocess_no_window_kwargs
    sub_kwargs = subprocess_no_window_kwargs()

    attempts: list[tuple[str, list[str]]] = []
    seven_z = _find_7z()
    if seven_z:
        attempts.append(
            (seven_z,
             [seven_z, "x", str(archive_path), f"-o{dest}", "-y"]))
    unar = shutil.which("unar") or (
        "/opt/homebrew/bin/unar" if Path("/opt/homebrew/bin/unar").exists()
        else None)
    if unar:
        attempts.append(
            ("unar",
             [unar, "-quiet", "-force-overwrite",
              "-output-directory", str(dest), str(archive_path)]))
    bsdtar = shutil.which("bsdtar") or (
        "/usr/bin/bsdtar" if Path("/usr/bin/bsdtar").exists() else None)
    if bsdtar:
        attempts.append(
            ("bsdtar",
             [bsdtar, "-xf", str(archive_path), "-C", str(dest)]))

    if not attempts:
        return None  # caller surfaces the "no extractor installed" message

    last_err: str = ""
    for tool_name, cmd in attempts:
        # Reset the destination between tries so a partial extraction
        # from a previous tool doesn't get treated as a successful
        # extract by the format-detection downstream.
        try:
            for child in dest.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink()
                    except OSError:
                        pass
        except OSError:
            pass

        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=120, **sub_kwargs)
        except Exception as e:
            last_err = f"{tool_name}: {e}"
            continue

        if proc.returncode == 0 and any(dest.iterdir()):
            return None

        stderr_msg = proc.stderr.decode(errors="replace").strip()
        last_err = (
            f"{tool_name} exit={proc.returncode}"
            + (f": {stderr_msg.splitlines()[-1]}" if stderr_msg else ""))

    return last_err or "RAR extraction failed"


def _stage_asi_files(tmp_path: Path, deltas_dir: Path,
                     keep_source: bool = False) -> list[str]:
    """Move `.asi` plugins (and matching companion `.ini` configs)
    out of `tmp_path` into a per-import staging subdir under
    `deltas_dir/_asi_staging/<uuid>/`.

    Used by `import_from_rar` and `import_from_7z` so mixed mods
    (ASI + PAZ in one archive) get the same handling as ZIP imports.
    Returns a list of absolute paths to the staged files.

    Only `.ini` files whose stem matches a sibling `.asi` are picked
    up; game-data `.ini` files inside numbered PAZ dirs are left
    alone. The persistent location ensures the staged files survive
    after the caller's tempfile.TemporaryDirectory auto-deletes.
    ``keep_source`` copies instead of moving, for `import_from_folder`,
    whose folder is the user's own.
    """
    import uuid as _uuid
    asi_staging = deltas_dir / "_asi_staging" / _uuid.uuid4().hex
    _all_files = [f for f in tmp_path.rglob("*") if f.is_file()]
    _asi_stems = {
        f.stem.lower() for f in _all_files if f.suffix.lower() == ".asi"
    }
    staged: list[str] = []
    for f in _all_files:
        if "_asi_staging" in f.parts:
            continue
        ext = f.suffix.lower()
        if ext == ".asi":
            pass
        elif ext == ".addon64":
            # ReShade addon (GitHub #120 OneBluePumpkin). Stages
            # alongside ASI files because the bin64 install pipeline
            # already handles ReShade addons after the AsiManager
            # changes that added .addon64 to install / scan paths.
            pass
        elif ext == ".ini" and f.stem.lower() in _asi_stems:
            pass
        else:
            continue
        try:
            asi_staging.mkdir(parents=True, exist_ok=True)
            import shutil
            if keep_source:
                shutil.copy2(str(f), str(asi_staging / f.name))
            else:
                shutil.move(str(f), str(asi_staging / f.name))
            staged.append(str(asi_staging / f.name))
            logger.info("Staged loose-loader file for GUI install: %s", f.name)
        except OSError as e:
            logger.warning("Loose-loader staging failed for %s: %s", f.name, e)
    return staged


@_checks_whole_tables
@_tells_no_mod
def import_from_rar(
    archive_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Import a mod from a RAR archive by extracting via 7-Zip / unar / bsdtar."""
    mod_name = archive_path.stem
    result = ModImportResult(mod_name)

    have_extractor = (
        _find_7z() is not None
        or shutil.which("unar") is not None
        or Path("/opt/homebrew/bin/unar").exists()
        or shutil.which("bsdtar") is not None
        or Path("/usr/bin/bsdtar").exists()
    )
    if not have_extractor:
        if IS_MACOS:
            install_hint = (
                "Install via Homebrew (`brew install sevenzip` or "
                "`brew install unar`) — bsdtar is normally pre-installed "
                "but seems missing on this system. Or extract the .rar "
                "manually and drop the folder.")
        elif IS_LINUX:
            install_hint = (
                "Install your distro's 7-Zip package (apt install p7zip-full, "
                "dnf install p7zip-plugins, pacman -S p7zip) or `unar` / "
                "`bsdtar`. Or extract the .rar manually and drop the folder.")
        else:
            install_hint = (
                "Install from https://7-zip.org or extract manually and drop "
                "the folder.")
        result.error = "RAR import requires a RAR-capable extractor.\n" + install_hint
        return result

    with import_staging_dir(game_dir) as tmp:
        tmp_path = Path(tmp)
        err = _extract_rar(archive_path, tmp_path)
        if err is not None:
            result.error = f"Failed to extract RAR: {err}"
            return result

        # Unpack any nested archives so format detectors see folders.
        _extract_nested_archives(tmp_path)
        if files := _files_without_table(tmp_path):
            return _import_without_table(
                import_from_folder, tmp_path, files, mod_name, game_dir, db,
                snapshot, deltas_dir, existing_mod_id=existing_mod_id)

        # Stage ASI plugins to a persistent dir BEFORE format detection
        # so mixed RAR mods (ASI + PAZ in one archive) get their ASI
        # half installed by the GUI handler. Mirrors import_from_zip.
        asi_staged = _stage_asi_files(tmp_path, deltas_dir)

        result = _import_from_extracted(
            tmp_path, game_dir, db, snapshot, deltas_dir,
            mod_name, existing_mod_id)
        if asi_staged and not result.asi_staged:
            result.asi_staged = list(asi_staged)
        # GitHub #120: bare loose-loader rar (only .asi or .addon64).
        if (asi_staged and result.error and result.mod_id is None
                and not result.content_refused):
            _bare_loose_loader_result(
                result, asi_staged, game_dir, tmp_path)
        return result


def _warn_on_stale_ui_dialect(root: Path, game_dir: Path,
                              result: "ModImportResult") -> None:
    """Flag UI files written for the pre-1.16 markup dialect (#344).

    CD 1.16 renamed the attributes the UI engine reads, so a UI mod built
    before it installs perfectly and does nothing: the bytes land, the
    file is valid, and the engine never reads it. There is no error and
    no skipped-patch message, which makes it the one failure mode this
    project refuses to leave silent.

    Each UI file the mod ships is compared against the game's own copy of
    the same file, so this cannot fire on a pre-1.16 install where the
    old dialect is correct. Purely advisory -- the mod still installs,
    because it may also ship textures or sounds that work fine, and only
    the author can republish the markup.
    """
    try:
        from cdumm.engine.json_patch_handler import (
            _extract_from_paz,
            _find_pamt_entry,
        )
        from cdumm.engine.ui_dialect import compare, is_ui_file
    except Exception:                                       # noqa: BLE001
        return

    stale: list[str] = []
    try:
        candidates = [f for f in Path(root).rglob("*")
                      if f.is_file() and is_ui_file(f.name)]
    except OSError:
        return

    for f in candidates[:200]:          # a mod shipping more is not a UI mod
        verdict = None
        try:
            entry = _find_pamt_entry(f.name, game_dir)
            if entry is not None:
                verdict = compare(f.read_bytes(), _extract_from_paz(entry))
        except Exception as e:                              # noqa: BLE001
            # Advice must never break an install: a UI file we cannot
            # read, or that has no vanilla counterpart, simply goes
            # unchecked.
            logger.debug("UI dialect: skipped %s (%s)", f.name, e)
        if verdict is not None and verdict.stale:
            logger.warning("UI dialect: %s — %s", f.name, verdict.reason)
            stale.append(verdict.message(f.name, result.name))

    if not stale:
        return
    note = (f"{len(stale)} UI file(s) use pre-1.16 markup. " if len(stale) > 1
            else "")
    text = note + " ".join(stale[:3])
    if len(stale) > 3:
        text += f" (and {len(stale) - 3} more — see the log)"
    result.info = f"{result.info}\n\n{text}" if result.info else text


_LOOSE_GAME_EXTENSIONS = {".json", ".xml", ".css", ".html", ".thtml",
                          ".dds", ".ttf", ".otf", ".wem", ".bnk", ".mp4"}
#: what a mod says about itself, also for DMM and for a mod in parts
_SKIP_LOOSE_FILES = {"mod.json", "manifest.json", "modinfo.json",
                     "dmm_pack.json", "cdumm_parts.json"}


def _bundled_format3_jsons(extracted_root: Path) -> list[Path]:
    """Format 3 JSONs shipped alongside a loose-file / CB overlay.

    Anything ending in .json outside the numbered PAZ dirs and meta/,
    that ``is_natt_format_3`` accepts. Manifest-style files are skipped
    by name before the parse.
    """
    from cdumm.engine.json_patch_handler import is_natt_format_3
    found: list[Path] = []
    for f in sorted(extracted_root.rglob("*.json")):
        if not f.is_file():
            continue
        parts = f.relative_to(extracted_root).parts
        if parts and parts[0].isdigit() and len(parts[0]) == 4:
            continue
        if parts and parts[0].lower() == "meta":
            continue
        if f.name.lower() in _SKIP_LOOSE_FILES:
            continue
        try:
            if is_natt_format_3(f):
                found.append(f)
        except Exception as e:                     # noqa: BLE001
            logger.debug("Not a Format 3 file, skipping %s: %s", f.name, e)
    return found


def _add_note(result, note: str, *, first: bool = False) -> None:
    """Add a line to what the user is told about this import."""
    if not note:
        return
    if first and result.info:
        result.info = f"{note}\n\n{result.info}"
    else:
        result.info = f"{result.info}\n{note}" if result.info else note


def _short_list(items: Iterable[str], limit: int = 6) -> str:
    """The first ``limit`` items for a message; the log gets them all."""
    items = list(items)
    if len(items) > limit:
        logger.info("all %d: %s", len(items), "; ".join(items))
    shown = "; ".join(items[:limit])
    return shown + (f"; and {len(items) - limit} more"
                    if len(items) > limit else "")


def _shipped_with(result) -> set[tuple[str, str]]:
    """The ``(kind, file)`` pairs of mod_companions this import found in
    the archive, for _settles_companions."""
    if getattr(result, "companion_files", None) is None:
        result.companion_files = set()
    return result.companion_files


def _found(result, kind: str, file: str,
           have: "mod_companions.Claim | None" = None) -> None:
    """Note a file of the archive for _settles_companions, with the claim
    an update has on it."""
    shipped = _shipped_with(result)
    shipped.add((kind, file))
    if have is not None and have.old_file:
        shipped.add((kind, have.old_file))
    if have is not None and have.unsure:
        result.unsure_kinds.add(kind)


#: set while an importer runs that one of the wrappers below started: the
#: importers call each other, and only the outermost knows the whole mod
_INSIDE_IMPORT = contextvars.ContextVar("inside_import", default=False)


@contextlib.contextmanager
def _outermost_import():
    """Whether no other wrapped importer is running."""
    outermost = not _INSIDE_IMPORT.get()
    token = _INSIDE_IMPORT.set(True)
    try:
        yield outermost
    finally:
        _INSIDE_IMPORT.reset(token)


def _settles_companions(importer):
    """Wrap an importer of a folder or archive: once an update of a mod
    has succeeded, its cards are settled (_settle_update)."""
    sig = inspect.signature(importer)

    @functools.wraps(importer)
    def run(*args, **kwargs):
        bound = sig.bind(*args, **kwargs).arguments
        existing = bound.get("existing_mod_id")
        db, deltas_dir = bound["db"], bound["deltas_dir"]
        source = Path(next(iter(bound.values())))
        with _outermost_import() as outermost:
            if not (outermost and existing) or _is_own_source(
                    source, deltas_dir, existing):
                return importer(*args, **kwargs)
            files = card_game_files(db, deltas_dir, existing)
            before = mod_companions.before_update(db, existing, bool(files))
            result = importer(*args, **kwargs)
        if (before is not None and result is not None and not result.error
                and existing in (result.mod_id, result.companions_of)):
            _settle_update(db, deltas_dir, existing, result, before, files)
        return result
    return run


def _settle_update(db: Database, deltas_dir: Path, mod_id: int, result,
                   before: "mod_companions.Before", files: list[str]) -> None:
    """After an update of mod ``mod_id``: switch off the cards whose file
    the new version no longer has (left on, they would go on changing the
    game with a file the mod dropped), carry the on/off state over to the
    cards its parts moved to, and tell the user."""
    shipped = _shipped_with(result)
    off, stay = mod_companions.settle_unshipped(
        db, mod_id, shipped, result.unsure_kinds,
        primary_gone=result.primary_gone,
        primary_unsure=result.primary_unsure)
    again, new_off = mod_companions.settle_state(
        db, mod_id, before, shipped,
        main_updated=result.mod_id == mod_id and not result.primary_gone)
    db.connection.commit()
    if off:
        _add_note(result, (
            f"The new version no longer has the file of {len(off)} card(s) "
            f"that came with the old one, so CDUMM switched them off: "
            f"{_short_list(off)}. Remove them if you don't need them."))
    if stay:
        _add_note(result, (
            f"CDUMM could not tell which file of the new version belongs to "
            f"{len(stay)} card(s) that came with the old one, so they stay "
            f"as they were: {_short_list(stay)}. The new files are on cards "
            f"of their own. Keep the cards you want and remove the others."))
    if again:
        _add_note(result, (
            f"Switched on again, because the new version has a file for "
            f"them: {_short_list(again)}."))
    if new_off:
        _add_note(result, (
            f"On new card(s) that are switched off: {_short_list(new_off)}. "
            f"Turn them on if you want them."))
    _note_files_taken_off(db, deltas_dir, mod_id, result, files)


def card_game_files(db: Database, deltas_dir: Path,
                    mod_id: int | None) -> list[str]:
    """The game files on card ``mod_id`` that came next to its JSON file:
    their paths in the mod, or in the game for a card from before CDUMM
    kept them."""
    from cdumm.archive.table_ext import is_table_path
    if mod_id is None:
        return []
    kept = _card_files_dir(deltas_dir, mod_id)
    if kept.is_dir():
        return [p.relative_to(kept).as_posix()
                for p in sorted(kept.rglob("*")) if p.is_file()]
    row = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
    try:
        with open(row[0], encoding="utf-8-sig") as f:
            if json.load(f).get("format") != 3:
                return []
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    return sorted(e for (e,) in db.connection.execute(
        "SELECT DISTINCT entry_path FROM mod_deltas WHERE mod_id = ? "
        "AND entry_path IS NOT NULL", (mod_id,)) if not is_table_path(e))


def files_taken_off(db: Database, deltas_dir: Path, mod_id: int,
                    files: list[str]) -> list[str]:
    """The ones of ``files``, game files that came with the version the user
    had, that the version now on card ``mod_id`` doesn't have."""
    from cdumm.engine.mod_parts import installed_parts
    if not files or installed_parts(db, mod_id):
        return []       # a mod in parts names them itself (settle_pack)
    cards = {mod_id} | {m for (m,) in db.connection.execute(
        "SELECT mod_id FROM mod_companions WHERE primary_id = ? "
        "AND kind = ? AND mod_id IS NOT NULL",
        (mod_id, mod_companions.FILES))}
    now = [f for c in cards for f in card_game_files(db, deltas_dir, c)]
    row = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
    if not now and not (row and row[0]):
        return []   # an overlay or a pack now, which has files of its own
    names = {_name(f).lower() for f in now}
    return [f for f in files if _name(f).lower() not in names]


def _note_files_taken_off(db: Database, deltas_dir: Path, mod_id: int,
                          result, files: list[str]) -> None:
    gone = files_taken_off(db, deltas_dir, mod_id, files)
    if gone:
        _add_note(result, (
            f"{len(gone)} game file(s) came with the version you had and not "
            f"with this one, so they were taken off this card: "
            f"{_short_list(gone)}. If the mod still needs them, import its "
            f"full archive."))


def _mod_of(result) -> int | None:
    """The mod whose companions this import's cards are."""
    return getattr(result, "companions_of", None) or result.mod_id


def _is_own_source(path: Path, deltas_dir: Path, mod_id: int | None) -> bool:
    """Whether ``path`` is what CDUMM keeps of mod ``mod_id`` in
    ``sources/<id>``: a Reimport from source, not a new version. The cards
    that came with the mod have sources of their own and aren't touched
    by it: the copy of their file in there may be older than theirs."""
    return mod_id is not None and _is_inside(
        path, Path(deltas_dir).parent / "sources" / str(mod_id))


def _clear_json_patch(conn, mod_id: int) -> None:
    """The new version of the mod isn't a JSON patch any more: take the
    old one's file, and the choices made for it, off the card. Apply reads
    them whatever else the card holds, so the old version's edits would be
    made on top of the new one's. What the last Apply refused of them goes
    too."""
    from cdumm.steam_fetch.offers import forget_refusals
    forget_refusals(conn, mod_id)
    row = conn.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
    if not (row and row[0]):
        return
    conn.execute(
        "UPDATE mods SET json_source = NULL, disabled_patches = NULL, "
        "variants = NULL WHERE id = ?", (mod_id,))
    conn.execute(
        "UPDATE mod_config SET custom_values = NULL WHERE mod_id = ?",
        (mod_id,))
    conn.execute(
        "DELETE FROM mod_companions WHERE primary_id = ? AND mod_id = ?",
        (mod_id, mod_id))


def _import_bundled_format3(
    extracted_root: Path, game_dir: Path, db: Database,
    snapshot: SnapshotManager, deltas_dir: Path,
    primary: ModImportResult,
) -> ModImportResult:
    """Import Format 3 JSONs bundled with an overlay mod as companion cards.

    GitHub #414 (woowoots, Female Kliff Glide Override): the zip ships
    seven action-chart files under 0010/ AND a .field.json that reroutes
    Kliff's character records at those charts. The overlay path
    converted the seven files and handed the JSON to the CB resolver,
    which cannot place a Format 3 file in any PAZ dir, logged one
    warning, and dropped it. Nothing reached the user. Dragging the zip
    gave the animations without the reroute; dragging the JSON on its
    own, which is what the reporter ended up doing, gave the reroute
    without the animations. Half a mod either way, and no glide.

    Each JSON becomes its own mod row through the ordinary Format 3
    importer. A single one gets the overlay's display name, so the cards
    sit together, and the mod manager already keeps such same-name pairs
    apart as non-duplicates; several keep their own titles, so they can
    be told apart. Versions of one patch (a variant pack) become one card
    with a cog. A single row could carry both halves in principle, but
    ``_persist_format3_mod`` clears mod_deltas when it reuses a row,
    which would discard the overlay's ENTR deltas.

    On an update the cards that came with the installed version are found
    through ``mod_companions`` and updated, not added again; one the user
    removed stays removed.

    The primary result is returned with an info line naming what was
    added, or what could not be, so the outcome is visible in the UI.
    """
    jsons = _bundled_format3_jsons(extracted_root)
    if not jsons:
        return primary
    if primary.error:
        primary.error += (
            f"\nThe data patch file(s) next to it weren't imported either: "
            f"{_short_list(j.name for j in jsons)}.")
        return primary

    pid = _mod_of(primary)
    reimport = _is_own_source(extracted_root, deltas_dir, pid)
    rels = {j: j.relative_to(extracted_root).as_posix() for j in jsons}
    pack = (_scan_format3_variant_pack(extracted_root)
            if len(jsons) > 1 else None)
    if (pack and {p for p, _v in pack} == set(jsons)
            and _import_bundled_variants(
                pack, game_dir, db, deltas_dir, primary)):
        return primary

    titles = {j: mod_companions.f3_title(j) for j in jsons}
    claims = mod_companions.claim(
        db, pid, mod_companions.F3, [(rels[j], titles[j]) for j in jsons],
        names=(primary.name,))
    added: list[str] = []
    updated: list[str] = []
    removed: list[str] = []
    failed: list[str] = []
    details: list[str] = []
    for jp in jsons:
        have = claims[rels[jp]]
        _found(primary, mod_companions.F3, rels[jp], have)
        if have.removed:
            if not reimport:
                removed.append(jp.name)
            continue
        if reimport and have.mod_id:
            continue
        extra = {"existing_mod_id": have.mod_id} if have.mod_id else {}
        try:
            res = import_from_natt_format_3(
                jp, game_dir, db, snapshot, deltas_dir, **extra)
            error = res.error
        except Exception as e:                      # noqa: BLE001
            res, error = None, str(e)
        if error:
            logger.warning("Bundled Format 3 %s refused: %s", jp.name, error)
            if have.mod_id and "still installed" not in error:
                error += "; " + _still_installed_note(have.mod_id).strip()
            if not have.mod_id:
                mod_companions.record(
                    db, pid, mod_companions.F3, rels[jp], titles[jp], None,
                    have.old_file, refused=True)
            failed.append(f"{jp.name} ({error})")
            continue
        if res.mod_id is not None:
            # Same display name as the overlay so the two cards sit
            # together.
            name = (primary.name if len(jsons) == 1 and primary.name
                    else None)
            _refresh_companion_row(db, res.mod_id, jp, name,
                                   update=bool(have.mod_id))
            mod_companions.record(
                db, pid, mod_companions.F3, rels[jp], titles[jp],
                res.mod_id, have.old_file)
            with contextlib.suppress(Exception):
                db.connection.commit()
            _add_note(primary, mod_companions.replace_part(db, have))
        (updated if have.mod_id else added).append(jp.name)
        if getattr(res, "skipped_intents", 0) and res.info:
            details.append(f"{jp.name}: {res.info}")
        logger.info("Bundled Format 3 %s imported as companion mod %s "
                    "of '%s'", jp.name, res.mod_id, primary.name)
    if added and len(jsons) == 1:
        _add_note(primary, (
            f"This mod also ships {len(added)} data patch file(s) "
            f"({', '.join(added)}). Imported as a second card with the "
            f"same name; keep both enabled, the mod needs both halves."))
    elif added:
        _add_note(primary, (
            f"This mod also ships {len(added)} data patch file(s): "
            f"{_short_list(added)}. Each was imported as a card of its own; "
            f"enable the ones you want together with this one."))
    if updated:
        _add_note(primary, (
            f"Updated on the card(s) they already had: "
            f"{_short_list(updated)}."))
    if removed:
        _add_note(primary, (
            f"Not imported again, because you removed the card(s): "
            f"{_short_list(removed)}. To have one back, import that file on "
            f"its own."))
    if failed:
        _add_note(primary, (
            f"{len(failed)} bundled data patch file(s) could not be "
            f"imported: {'; '.join(failed)}"))
    for text in details:
        _add_note(primary, text)
    return primary


def _import_bundled_variants(
    pack: list[tuple[Path, str]], game_dir: Path, db: Database,
    deltas_dir: Path, primary: ModImportResult,
) -> bool:
    """Import versions of one data patch, bundled with an overlay or a
    pack, as one companion card with a cog. False when that couldn't be
    done, and nothing was imported."""
    key = "*versions"
    pid = _mod_of(primary)
    reimport = _is_own_source(pack[0][0], deltas_dir, pid)
    have = mod_companions.claim(
        db, pid, mod_companions.F3, [(key, "")])[key]
    names = _short_list(sorted(p.name for p, _v in pack))
    _found(primary, mod_companions.F3, key, have)
    if reimport and (have.removed or have.mod_id):
        return True
    if have.removed:
        _add_note(primary, (
            f"Not imported again, because you removed the card: {names}. To "
            f"have one back, import that file on its own."))
        return True
    mv = _import_format3_variant_pack_as_multi(
        pack, Path(primary.name), game_dir, db, deltas_dir,
        existing_mod_id=have.mod_id)
    if mv is None:
        return False
    _refresh_companion_row(db, mv.mod_id, None, primary.name, update=False)
    mod_companions.record(db, pid, mod_companions.F3, key, "",
                          mv.mod_id, have.old_file)
    db.connection.commit()
    _add_note(primary, (
        f"This mod also ships {len(pack)} versions of one data patch "
        f"({names}). They are on a second card with the same name, with one "
        f"version switched on; pick another with that card's cog, and keep "
        f"both cards enabled."))
    return True


def _refresh_companion_row(db: Database, mod_id: int, json_path: Path | None,
                           name: str | None, *, update: bool) -> None:
    """Give a companion card the ``name`` it should carry and, on an
    update, the new version's metadata, which the Format 3 importer
    leaves as it was."""
    try:
        if update and json_path is not None:
            with open(json_path, encoding="utf-8-sig") as f:
                info = json.load(f).get("modinfo")
            info = info if isinstance(info, dict) else {}
            db.connection.execute(
                "UPDATE mods SET author = ?, version = ?, description = ? "
                "WHERE id = ?",
                (info.get("author"), info.get("version"),
                 info.get("description"), mod_id))
        if name:
            db.connection.execute(
                "UPDATE mods SET name = ? WHERE id = ?", (name, mod_id))
        db.connection.commit()
    except Exception as e:                          # noqa: BLE001
        logger.debug("Could not update companion mod %s: %s", mod_id, e)


#: folders a file inside the importer's work folder can be in that aren't
#: the mod's own
_WORK_DIRS = frozenset({
    "_asi_staging", "_cb_converted", "_lfm_converted", "_tex_converted",
    "_f3_variants", "__macosx"})
_CLUTTER_FILES = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
#: a file that isn't put into the game's archives: handled elsewhere (a
#: loader, a script), or no game file
_NOT_GAME_SUFFIXES = frozenset({
    ".asi", ".addon64", ".dll", ".exe", ".bat", ".py", ".cmd", ".ps1", ".sh"})


#: the kinds of file the game's archives hold (game 2.07.03, Windows and
#: Mac), the partial patches' own aside, and the archives themselves
_GAME_FILE_SUFFIXES = frozenset((
    ".ani", ".app_xml", ".bak", ".binarygimmick", ".binarygimmickcacheddata",
    ".binarystring", ".bnk", ".contentgroupkeymap", ".css", ".dat", ".dds",
    ".hkx", ".html", ".ies", ".imp", ".impostor", ".levelinfo",
    ".linkedsceneobject", ".material", ".meshinfo", ".mi", ".motionblending",
    ".mp4", ".nav", ".otf", ".paa", ".paa_metabin", ".paac", ".paacdesc",
    ".paasmt", ".paatt", ".pab", ".pabc", ".pabgb", ".pabgh", ".pabv", ".pac",
    ".pac_xml", ".paccd", ".paccd_xml", ".pacpmt", ".padxil", ".pae", ".paem",
    ".pai", ".palevel", ".paloc", ".pam", ".pamhc", ".pami", ".pamlod",
    ".pampg", ".pamt", ".pamu", ".pappt", ".papr", ".paproj", ".paprojdesc",
    ".parg", ".pars", ".pas", ".paschedule", ".paschedulectx",
    ".paschedulepath", ".paseq", ".paseqc", ".paseqh", ".pasg", ".pashv",
    ".pasound", ".pastage", ".pat", ".paz", ".pbd", ".pcg", ".pma", ".png",
    ".prefab", ".prefabdata_xml", ".questgaugecount", ".road", ".roadidx",
    ".roadsector", ".save", ".seqmt", ".spline", ".spline2d",
    ".staticinfobody", ".staticinfoheader", ".staticinfomisc", ".technique",
    ".tga", ".thtml", ".ttf", ".uianiminit", ".uibinary", ".wem", ".xml",
))


def _looks_like_game_file(rel: str) -> bool:
    """Whether the file at ``rel`` in a mod is meant for the game: it lies
    in one of the game's folders, or is of a kind the game has."""
    parts = [x.lower() for x in rel.split("/")]
    return (os.path.splitext(parts[-1])[1] in _GAME_FILE_SUFFIXES
            or not _GAME_VFS_ROOT_FOLDERS.isdisjoint(parts[:-1])
            or any(re.fullmatch(r"\d{4}", x) for x in parts[:-1]))


def _files_shipped(root: Path) -> tuple[list[Path], list[Path]]:
    """The files under ``root`` that look meant for the game, and the
    others: neither has documents, previews, manifests, loaders, scripts or
    patches the other importers read (JSON patches, XML/CSS/HTML partial
    patches)."""
    from cdumm.engine.crimson_browser_handler import _is_partial_patch_file
    game: list[Path] = []
    other: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        parts = [x.lower() for x in rel.parts]
        name, suffix = parts[-1], p.suffix.lower()
        if (_WORK_DIRS.intersection(parts) or "meta" in parts[:-1]
                or name in _SKIP_LOOSE_FILES or name in _CLUTTER_FILES
                or not suffix or suffix in _NOT_GAME_SUFFIXES
                or name.endswith(".field.json")):
            continue
        # A picture, a page or a data file counts only inside one of the
        # game's own folders (ui/..., gamedata/...).
        if ((suffix in _F3_DOC_SUFFIXES or suffix == ".json")
                and not _GAME_VFS_ROOT_FOLDERS.intersection(parts[:-1])):
            continue
        if suffix == ".json" and _is_json_patch(p):
            continue
        if _is_partial_patch_file(p):
            continue
        (game if _looks_like_game_file(rel.as_posix()) else other).append(p)
    return game, other


def _game_files_shipped(root: Path) -> list[Path]:
    """The files under ``root`` that look meant for the game."""
    return _files_shipped(root)[0]


def _note_unused(result, root: Path, used: Iterable[Path] = ()) -> None:
    """Name the .json files of the archive that no importer can read, with
    what is wrong with a ``.field.json``, and the files that aren't the
    game's. ``used``: folders and files the import covered."""
    from cdumm.engine.format3_handler import parse_format3_mod_targets
    from cdumm.engine.json_repair import load_json_tolerant
    if result is None or result.error:
        return
    used = [Path(u) for u in used]
    bad: list[str] = []
    for p in sorted(root.rglob("*.json")):
        rel = p.relative_to(root)
        parts = [x.lower() for x in rel.parts]
        field_json = parts[-1].endswith(".field.json")
        if (not p.is_file() or parts[-1] in _SKIP_LOOSE_FILES
                or parts[-1].startswith("._")
                or _WORK_DIRS.intersection(parts) or "meta" in parts[:-1]
                or any(re.fullmatch(r"\d{4}", x) for x in parts[:-1])
                or _is_json_patch(p)):
            continue
        if not field_json and (
                _GAME_VFS_ROOT_FOLDERS.intersection(parts[:-1])
                or any(p == u or u in p.parents for u in used)):
            continue
        why = _why_no_table(p) or "not a mod file CDUMM knows"
        try:
            if field_json:
                parse_format3_mod_targets(p)
            else:
                load_json_tolerant(p)
        except Exception as e:                      # noqa: BLE001
            why = _why_no_table(p) or str(e)
        bad.append(f"{rel.as_posix()} ({why})")
    if bad:
        _add_note(result, (
            f"{len(bad)} .json file(s) of this archive could not be read as "
            f"a mod, so nothing of them was installed: {_short_list(bad)}."))
    other = [p.relative_to(root).as_posix() for p in _files_shipped(root)[1]
             if not any(p == u or u in p.parents for u in used)]
    if other:
        _add_note(result, (
            f"{len(other)} other file(s) of this archive aren't game files, "
            f"so CDUMM didn't use them: {_short_list(other)}."))


def parts_beside(root: Path, picked: Iterable[tuple]) -> list[str]:
    """What a mod's folder ``root`` holds besides its byte patches and the
    JSON files ``picked`` that are versions to choose from (tuples that
    start with the file): the parts a pick among those must not lose."""
    mine = {Path(p[0]) for p in picked}
    parts = [p for p in _bundled_format3_jsons(root) if p not in mine
             and not _WORK_DIRS.intersection(p.relative_to(root).parts)]
    parts += _game_files_shipped(root)
    parts += [p for p in sorted(root.rglob("*"))
              if p.is_file() and _is_partial_patch(p)]
    return [p.relative_to(root).as_posix() for p in parts]


def json_patches_beside(root: Path, picked: Iterable[tuple]) -> list[str]:
    """The byte patches under ``root`` that aren't among ``picked``."""
    from cdumm.engine.json_patch_handler import detect_json_patches_all
    mine = {Path(p[0]) for p in picked}
    return sorted(Path(jp["_json_path"]).relative_to(root).as_posix()
                  for jp in detect_json_patches_all(root)
                  if Path(jp["_json_path"]) not in mine)


def _is_json_patch(path: Path) -> bool:
    """A Format 3 file or a byte-patch JSON: the importers' own business."""
    from cdumm.engine.json_patch_handler import (
        detect_json_patches_all,
        is_natt_format_3,
    )
    try:
        return is_natt_format_3(path) or bool(detect_json_patches_all(path))
    except Exception as e:                          # noqa: BLE001
        logger.debug("%s not read as a patch: %s", path.name, e)
        return False


def _note_left_out(result, root: Path, left: Iterable[Path],
                   why: dict[str, str] | None = None) -> None:
    """Name the game files of the archive this import has no place for."""
    why = why or {}
    rels = sorted({p.relative_to(root).as_posix() for p in left})
    if not rels or result.error:
        return
    note = (f"This archive also carries {len(rels)} game file(s) that were "
            f"not installed: "
            + _short_list(r + (f" ({why[r]})" if r in why else "")
                          for r in rels) + ".")
    if any(r.lower().endswith((".paz", ".pamt")) for r in rels):
        note += (" An archive (.paz) can't be installed together with loose "
                 "files; import its folder as a mod of its own.")
    logger.warning("%s", note)
    _add_note(result, note)


def _finish_compound_import(
    root: Path, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, result: ModImportResult, *,
    used: Iterable[Path] = (), left: Iterable[Path] = (),
    byte_patches: bool = True,
) -> ModImportResult:
    """Import what an archive holds next to the part ``result`` came from,
    and name what stays out.

    ``used`` are the folders and files that part covered, ``left`` the
    ones among them it found no place for. The byte-patch JSONs outside
    ``used`` and every Format 3 file become cards of their own.
    """
    if result is None:
        return result
    used, left = [Path(u) for u in used], [Path(p) for p in left]

    def is_used(p: Path) -> bool:
        return any(p == u or u in p.parents for u in used)

    if byte_patches and not result.error:
        _import_sibling_json_patches(
            root, root / "__cdumm_nonexistent__", game_dir, db, deltas_dir,
            primary=result,
            skip=lambda p: is_used(p) and p not in left)
    result = _import_bundled_format3(
        root, game_dir, db, snapshot, deltas_dir, result)
    if result.error:
        return result
    shipped = _game_files_shipped(root)
    # Next to a byte-patch JSON every file was looked up in the game; next
    # to an overlay only the overlay's own were, and one elsewhere may be
    # an option of the author's, so it is named and never installed.
    if not byte_patches:
        left = [p for p in shipped if not is_used(p)]
    why = {p.relative_to(root).as_posix(): NO_SUCH_FILE
           for p in left if p in shipped}
    why.update(result.left_why)
    out = [p for p in shipped if p in left or not is_used(p)]
    if _bundled_format3_jsons(root):
        out = _add_new_files(root, out, why, game_dir, db, snapshot,
                             deltas_dir, result)
    if not byte_patches:
        _keep_card_files(
            db, deltas_dir, result, root,
            [p.relative_to(root).as_posix() for p in shipped
             if p not in out])
    _note_left_out(result, root, out, why)
    _note_unused(result, root, used)
    return result


def _add_new_files(
    root: Path, left: list[Path], why: dict[str, str], game_dir: Path,
    db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    result: ModImportResult,
) -> list[Path]:
    """Add those of ``left`` that no game archive holds to mod ``result``
    as new files, and list them in its message. Returns the others."""
    rels = {p.relative_to(root).as_posix(): p for p in left}
    _res, added, installed = _install_new_game_files(
        root, [r for r in rels if why.get(r) == NO_SUCH_FILE],
        result.mod_id, result.name, game_dir, db, snapshot, deltas_dir, why)
    if added:
        result.changed_files = list(result.changed_files) + added
        _add_note(result, _new_files_note(added))
    return [p for r, p in rels.items() if r not in installed]


def _place_json_patches(
    db: Database, root: Path, found: list[dict], existing_mod_id: int | None,
) -> tuple[list[dict], mod_companions.Place]:
    """The byte-patch JSONs of an archive, the one for the mod's own card
    first, and where each goes (by path). Without a ``main`` even the first
    belongs on another card."""
    names = {id(jp): Path(jp["_json_path"]).relative_to(root).as_posix()
             for jp in found}
    place = mod_companions.place(
        db, existing_mod_id, mod_companions.JSON,
        [(names[id(jp)], _json_mod_display_name(
            jp, Path(jp["_json_path"]).stem)) for jp in found])
    if place.main is not None:
        return (sorted(found, key=lambda jp: names[id(jp)] != place.main),
                place)
    # A card that is there goes first: the import answers for one.
    return (sorted(found, key=lambda jp:
                   place.claims[names[id(jp)]].mod_id is None), place)


def _usable(patch_data: dict) -> bool:
    try:
        return bool(usable_mod(patch_data))
    except NotAMod:
        return False


def _json_patch_of_archive(
    db: Database, root: Path, existing_mod_id: int | None,
) -> tuple[dict | None, int | None, mod_companions.Claim]:
    """The byte-patch JSON a zip/7z/rar is imported for, the card it goes
    on (None: a new one), and the claim it has there. That is ``unsure``
    where the mod's own card may be another file's."""
    from cdumm.engine.json_patch_handler import detect_json_patches_all
    if _bundled_paz_root(root) is not None:
        # A pack (NNNN/0.paz) next to it is the mod; the JSON is imported
        # as a card of its own once the pack is in (#34).
        return None, existing_mod_id, mod_companions.Claim()
    if existing_mod_id is None:
        # The first that can be used: _finish_json_patch_import names the
        # others, and imported on its own a bad one tells what is wrong.
        return (next(filter(_usable, detect_json_patches_all(root)), None)
                or detect_json_patch(root)), None, mod_companions.Claim()
    found = detect_json_patches_all(root)
    if not found:
        return None, existing_mod_id, mod_companions.Claim()
    ordered, place = _place_json_patches(db, root, found, existing_mod_id)
    if place.main is not None:
        return ordered[0], existing_mod_id, mod_companions.Claim()
    have = place.claims[
        Path(ordered[0]["_json_path"]).relative_to(root).as_posix()]
    return ordered[0], have.mod_id, replace(have, unsure=place.unsure)


def _finish_json_patch_import(
    root: Path, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, result: ModImportResult, jp_data: dict,
    raw_matches: list[tuple], existing_mod_id: int | None = None,
    have: mod_companions.Claim = mod_companions.Claim(),
) -> ModImportResult:
    """The rest of a zip/7z/rar whose byte-patch JSON ``jp_data`` was
    imported (with ``raw_matches``, the game files next to it), as an
    update of ``existing_mod_id`` where that is set.

    The other byte patches are often versions to choose from, so they are
    named and not installed, unless an earlier import, of the folder,
    gave them cards: those are updated."""
    from cdumm.engine.json_patch_handler import detect_json_patches_all

    def rel(path) -> str:
        return Path(path).relative_to(root).as_posix()

    if existing_mod_id and result.mod_id != existing_mod_id:
        result.companions_of = existing_mod_id
        result.primary_gone = True
        result.primary_unsure = have.unsure
    pid = _mod_of(result)
    main = rel(jp_data["_json_path"])
    mod_companions.record(
        db, pid, mod_companions.JSON, main,
        _json_mod_display_name(jp_data, Path(jp_data["_json_path"]).stem),
        result.mod_id, have.old_file)
    db.connection.commit()
    _add_note(result, mod_companions.replace_part(db, have))
    _found(result, mod_companions.JSON, main, have)
    found = {rel(jp["_json_path"]): _json_mod_display_name(
                 jp, Path(jp["_json_path"]).stem)
             for jp in detect_json_patches_all(root)}
    found.pop(main, None)
    claims = mod_companions.claim(
        db, pid, mod_companions.JSON, list(found.items()))
    known = {f for f, c in claims.items() if c.old_file and f != main}
    if known:
        _import_sibling_json_patches(
            root, root / "__cdumm_nonexistent__", game_dir, db, deltas_dir,
            primary=result, skip=lambda p: rel(p) not in known)
    others = sorted(_name(f) for f in found if f not in known)
    if others:
        result.unsure_kinds.add(mod_companions.JSON)
        _add_note(result, (
            f"This archive carries {len(others)} more JSON patch file(s) "
            f"that were not installed: {_short_list(others)}. Import the "
            f"one(s) you want on their own."))
    return _finish_compound_import(
        root, game_dir, db, snapshot, deltas_dir, result,
        used=[m[1] for m in raw_matches], byte_patches=False)


def _name(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def _finish_pack_import(
    root: Path, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, result: ModImportResult, loose_left: list[Path],
) -> ModImportResult:
    """Import what an archive or folder ``root`` holds next to the pack
    (``NNNN/0.paz``) that ``result`` came from: its JSON patches and
    Format 3 files, each on a card of its own, and beside a Format 3 file
    the loose game files the loose pass doesn't take. ``loose_left``:
    the loose files it had no place for, which are named."""
    if not result.error and result.mod_id is not None:
        _import_sibling_json_patches(
            root, root / "__cdumm_nonexistent__", game_dir, db, deltas_dir,
            primary=result)
    result = _import_bundled_format3(
        root, game_dir, db, snapshot, deltas_dir, result)
    if result.error or result.mod_id is None:
        return result
    shipped = _game_files_shipped(root)
    left = [p for p in shipped if p in loose_left]
    why = {p.relative_to(root).as_posix(): NO_SUCH_FILE for p in left}
    if _bundled_format3_jsons(root):
        rels = [
            p.relative_to(root).as_posix() for p in shipped
            if p.suffix.lower() not in _LOOSE_GAME_EXTENSIONS
            and not any(re.fullmatch(r"\d{4}", x)
                        for x in p.relative_to(root).parts[:-1])]
        files, installed = _install_loose_game_files(
            root, rels, result.mod_id, game_dir, db, deltas_dir, why)
        if files:
            result.changed_files = list(result.changed_files) + files
            _add_note(result, (
                f"Installed with the pack: {len(files)} loose game file(s) "
                f"({_short_list(files)})."))
        left += [root / r for r in rels if r not in installed]
        left = _add_new_files(root, left, why, game_dir, db, snapshot,
                              deltas_dir, result)
    _note_left_out(result, root, left, why)
    _note_unused(result, root)
    return result


def _overlay_parts(manifest: dict) -> list[Path]:
    """The folders of a Crimson Browser or loose-file mod its converter
    reads."""
    base = Path(manifest["_base_dir"])
    parts = [base / manifest.get("files_dir", "files")]
    if manifest.get("patches_dir"):
        parts.append(base / manifest["patches_dir"])
    with contextlib.suppress(OSError):
        parts += [d for d in base.iterdir() if d.is_dir()
                  and d.name.lower() in ("tex", "textures", "texture")]
    return [Path(os.path.normpath(p)) for p in parts]


def _remaining_loose_files(extracted_dir: Path) -> list[Path]:
    """The loose game files :func:`_import_remaining_loose_files` imports."""
    from cdumm.engine.crimson_browser_handler import _is_partial_patch_file

    # Collect loose files not inside numbered directories
    loose_files: list[Path] = []
    for f in extracted_dir.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(extracted_dir)
        parts = rel.parts
        # Skip files inside numbered directories (already handled as PAZ)
        if parts and parts[0].isdigit() and len(parts[0]) == 4:
            continue
        # Skip meta/ directory (PAPGT handled by CDUMM)
        if parts and parts[0].lower() == "meta":
            continue
        # Skip known non-game files
        if f.name.lower() in _SKIP_LOOSE_FILES:
            continue
        # Skip XML/CSS/HTML partial patches — handled by _register_partial_patches_into_result
        if _is_partial_patch_file(f):
            continue
        # Only include known game data extensions
        if f.suffix.lower() in _LOOSE_GAME_EXTENSIONS:
            loose_files.append(f)
    return loose_files


def _has_standalone_paz(root: Path) -> bool:
    return any(
        d.is_dir() and d.name.isdigit() and len(d.name) == 4
        and (d / "0.paz").exists()
        for d in root.iterdir())


def _refuse_short_loose_textures(
    root: Path, mod_name: str, existing_mod_id: int | None,
) -> "ModImportResult | None":
    """The refusal for a mixed mod (standalone PAZ dirs + loose files) with
    a truncated loose texture, or ``None``. Asked before the PAZ half is
    stored: :func:`_import_remaining_loose_files` only runs after it, too
    late to refuse the mod."""
    if not _has_standalone_paz(root):
        return None
    try:
        refuse_truncated_dds(
            (f.relative_to(root).as_posix(), f)
            for f in _remaining_loose_files(root))
    except TruncatedTextureError as e:
        return _truncated_texture_result(mod_name, e, existing_mod_id)
    return None


def _import_remaining_loose_files(
    extracted_dir: Path, game_dir: Path, db: Database,
    snapshot: SnapshotManager, deltas_dir: Path,
    result: ModImportResult,
) -> list[Path]:
    """Import loose game files that weren't matched by _match_game_files.
    Returns the ones the game's archives have no place for.

    For mixed-format mods (standalone PAZ + loose .json/.xml files), the
    main import handles the PAZ but drops the loose files. This function
    collects those files and routes them through the CB handler which can
    resolve filenames to PAZ directories via PAMT lookup, then imports the
    converted output into the same mod entry.
    """
    from cdumm.engine.crimson_browser_handler import convert_to_paz_mod

    loose_files = _remaining_loose_files(extracted_dir)
    if not loose_files:
        return []

    logger.info("Mixed-format mod: found %d loose files after PAZ import: %s",
                len(loose_files), [f.name for f in loose_files])

    with import_staging_dir(game_dir) as tmp:
        work_dir = Path(tmp)
        files_dir = work_dir / "_loose_files"
        files_dir.mkdir(parents=True, exist_ok=True)
        for f in loose_files:
            rel = f.relative_to(extracted_dir)
            dst = files_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)

        # Create synthetic CB manifest for the loose files
        manifest = {
            "id": result.name,
            "files_dir": ".",
            "_base_dir": files_dir,
        }

        cb_output = work_dir / "_cb_output"
        converted = convert_to_paz_mod(manifest, game_dir, cb_output, config=_cfg_for(db))
        _note_same_name(manifest, result)
        if converted is None:
            logger.warning("CB handler could not resolve loose files for %s", result.name)
            return loose_files

        # Import the converted files into the same mod entry, next to the
        # first pass's rows (append: on a re-import the first pass has
        # already replaced the installed version)
        loose_result = _process_extracted_files(
            converted, game_dir, db, snapshot, deltas_dir, result.name,
            existing_mod_id=result.mod_id, append=True)

        if loose_result.changed_files:
            result.changed_files.extend(loose_result.changed_files)
            logger.info("Mixed-format mod: imported %d additional files from loose pass",
                        len(loose_result.changed_files))
        else:
            logger.warning("Mixed-format mod: loose pass matched no files for %s", result.name)
        return [extracted_dir / p.relative_to(files_dir)
                for p in manifest.get("_left_out", ())]


def _format_multi_variant_loose_error(
    candidates: list[dict], source_kind: str,
) -> str:
    """Actionable error when a multi-variant loose-file bundle reaches an
    importer directly (bypassing the GUI variant picker). Prevents falling
    through to texture detection or silent half-imports that drop files.
    """
    names = ", ".join(
        str(c.get("id") or Path(c["_base_dir"]).name)
        for c in candidates[:6]
    )
    if len(candidates) > 6:
        names += f", +{len(candidates) - 6} more"
    return (
        f"This {source_kind} contains {len(candidates)} variants/sub-mods "
        f"({names}). Drop the {source_kind} on the main window to pick which "
        f"variant(s) to install, or extract and import the specific subfolder "
        f"you want."
    )


@_checks_whole_tables
@_settles_companions
def _import_from_extracted(
    tmp_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    mod_name: str, existing_mod_id: int | None = None,
) -> ModImportResult:
    """Common import logic for extracted archives (zip/7z)."""
    result = ModImportResult(mod_name)

    # Check for Crimson Browser format and convert if needed
    cb_manifest = detect_crimson_browser(tmp_path)
    if cb_manifest is not None:
        cb_base_raw = cb_manifest.get("_base_dir")
        cb_base = Path(cb_base_raw) if cb_base_raw is not None else tmp_path
        cb_name = _pick_cb_display_name(cb_manifest.get("id"), mod_name)
        modinfo = _read_modinfo(tmp_path)
        if modinfo and modinfo.get("name"):
            cb_name = modinfo["name"]
        # Convert in a staging dir of its own, as import_from_folder
        # does. tmp_path.parent is the _import_staging folder every
        # import shares, so a _cb_converted there kept the previous CB
        # import's PAZ copies and 0.pamt, and this import stored them as
        # its own deltas.
        with import_staging_dir(game_dir) as cb_tmp:
            cb_work = Path(cb_tmp) / "_cb_converted"
            try:
                converted = convert_to_paz_mod(
                    cb_manifest, game_dir, cb_work, config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _truncated_texture_result(cb_name, e, existing_mod_id)
            if converted is not None:
                cb_result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, cb_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=tmp_path)
                cb_result = _register_partial_patches_into_result(
                    cb_base, cb_result, cb_name, modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
                # mod plus a shop JSON at the root), .field.json files, and
                # the names of what stays out.
                _note_left_out_archives(cb_manifest, cb_result)
                return _finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, cb_result,
                    used=_overlay_parts(cb_manifest),
                    left=cb_manifest.get("_left_out", ()))
        if _scan_xml_patches(cb_base):
            cb_result = ModImportResult(cb_name)
            cb_result = _register_partial_patches_into_result(
                cb_base, cb_result, cb_name, modinfo, db, deltas_dir,
                existing_mod_id=existing_mod_id, source_root=tmp_path)
            # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
            # mod plus a shop JSON at the root), .field.json files, and
            # the names of what stays out.
            _note_left_out_archives(cb_manifest, cb_result)
            return _finish_compound_import(
                tmp_path, game_dir, db, snapshot, deltas_dir, cb_result,
                used=_overlay_parts(cb_manifest),
                left=cb_manifest.get("_left_out", ()))

    # Check for loose file mod (mod.json + files/ directory)
    loose_candidates = _find_loose_file_candidates(tmp_path, max_depth=5)
    if len(loose_candidates) > 1:
        logger.info(
            "Found %d loose file variants in archive, picker needed",
            len(loose_candidates),
        )
        result.error = _format_multi_variant_loose_error(
            loose_candidates, "archive")
        return result
    lfm = loose_candidates[0] if len(loose_candidates) == 1 else None
    if lfm is not None:
        lfm_base_raw = lfm.get("_base_dir")
        lfm_base = Path(lfm_base_raw) if lfm_base_raw is not None else tmp_path
        mi = lfm.get("_modinfo", {})
        mi_title = mi.get("title") or mi.get("name")
        lfm_name = mi_title or mod_name
        lfm_modinfo = {
            "name": mi_title, "version": mi.get("version"),
            "author": mi.get("author"), "description": mi.get("description"),
            "force_inplace": mi.get("force_inplace"),
            "conflict_mode": mi.get("conflict_mode"),
            "target_language": mi.get("target_language"),
        }
        # Own staging dir for the same reason as the CB branch above.
        with import_staging_dir(game_dir) as lfm_tmp:
            lfm_work = Path(lfm_tmp) / "_lfm_converted"
            try:
                converted = convert_to_paz_mod(
                    lfm, game_dir, lfm_work, config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _truncated_texture_result(lfm_name, e, existing_mod_id)
            if converted is not None:
                lfm_result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, lfm_name,
                    existing_mod_id=existing_mod_id, modinfo=lfm_modinfo,
                    source_archive_dir=tmp_path)
                _note_left_out_archives(lfm, lfm_result)
                lfm_result = _register_partial_patches_into_result(
                    lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                return _finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                    used=_overlay_parts(lfm), left=lfm.get("_left_out", ()))
        if _scan_xml_patches(lfm_base):
            lfm_result = ModImportResult(lfm_name)
            lfm_result = _register_partial_patches_into_result(
                lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                existing_mod_id=existing_mod_id, source_root=tmp_path)
            return _finish_compound_import(
                tmp_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                used=_overlay_parts(lfm), left=lfm.get("_left_out", ()))

    # Check for JSON byte-patch format — use ENTR deltas for proper composition
    jp_data, jp_card, jp_have = _json_patch_of_archive(
        db, tmp_path, existing_mod_id)
    if jp_data is not None:
        from cdumm.engine.json_patch_handler import import_json_as_entr
        jp_name = _json_mod_display_name(jp_data, mod_name)
        jp_modinfo = _json_mod_modinfo(jp_data)
        entr_result = import_json_as_entr(
            jp_data, game_dir, db, deltas_dir, jp_name,
            existing_mod_id=jp_card, modinfo=jp_modinfo)
        if entr_result is not None:
            if entr_result.get("version_mismatch"):
                result = ModImportResult(jp_name)
                game_ver = entr_result.get("game_version", "unknown")
                mismatched = entr_result.get("mismatched", 0)
                result.error = (
                    f"This mod is incompatible with the current game version. "
                    f"{mismatched} byte patches don't match. The game data has "
                    f"changed since this mod was created (mod targets version "
                    f"{game_ver}). The mod author needs to update it."
                    + _still_installed_note(existing_mod_id))
                return result
            if not entr_result["changed_files"]:
                result = ModImportResult(jp_name)
                result.error = (
                    "This mod's changes are already present in your game files. "
                    "Nothing to apply.")
                return result
            result = ModImportResult(jp_name)
            result.changed_files = entr_result["changed_files"]
            # Surface per-file skips as a non-fatal info banner so
            # multi-file mods (Faster NPC Animations etc.) tell the
            # user which specific files were skipped due to byte
            # drift. Bug from round-7 systematic-debugging: the
            # multi-file partial-skip fix added skipped_files to
            # the result but the GUI saw nothing.
            _skipped = entr_result.get("skipped_files") or []
            if _skipped:
                _names = ", ".join(s.get("game_file", "?")
                                   for s in _skipped[:3])
                if len(_skipped) > 3:
                    _names += f", +{len(_skipped) - 3} more"
                result.info = (
                    f"Imported, but {len(_skipped)} file(s) skipped "
                    f"due to byte mismatch — these likely need an "
                    f"update from the mod author: {_names}"
                )
            result.mod_id = entr_result.get("mod_id")
            if jp_data.get("patches"):
                result.skipped_files = _skipped
                _store_json_patches(db, result, jp_data, game_dir)
            sibling_matches = []
            # Sibling raw-file replacements (7z / rar path). Same
            # shape as the zip + folder branches; without this
            # follow-up users importing crewny23 mod 1543 from a
            # 7z or rar download lost the loose-file iteminfo.pabgb
            # and got weapons but no armor.
            _jp_mod_id = entr_result.get("mod_id")
            if _jp_mod_id is not None:
                sibling_matches = _files_beside_json(
                    tmp_path, game_dir, result)
                sibling_matches, _paloc_problems = (
                    _vet_loose_string_tables(sibling_matches))
                _note_refused_string_tables(result, _paloc_problems)
                if sibling_matches:
                    added = _persist_raw_match_deltas(
                        _jp_mod_id, sibling_matches, db, deltas_dir)
                    db.connection.commit()
                    logger.info(
                        "JSON byte-patch mod %d (extracted-archive "
                        "import) also imported %d sibling raw-file "
                        "replacement(s): %s",
                        _jp_mod_id, len(added), added)
                    result.changed_files = list(
                        result.changed_files) + added
            return _finish_json_patch_import(
                tmp_path, game_dir, db, snapshot, deltas_dir, result,
                jp_data, sibling_matches, existing_mod_id,
                jp_have)
        # Fall through if ENTR import failed

    # OG_ XML full-replacement detection. Mirrors `import_from_zip`'s
    # block so RAR/7z imports get the same format coverage as ZIP.
    og_xml = _detect_xml_replacements(tmp_path)
    if og_xml:
        og_modinfo = _read_modinfo(tmp_path)
        og_result = _import_og_xml_as_mod(
            og_xml, game_dir, db, deltas_dir, mod_name,
            existing_mod_id=existing_mod_id, modinfo=og_modinfo,
        )
        if og_result is not None:
            return _finish_compound_import(
                tmp_path, game_dir, db, snapshot, deltas_dir, og_result,
                used=[x["source_path"] for x in og_xml])

    # Plain XML drop format (raw .xml files at vanilla basenames).
    plain_xml = _detect_plain_xml_replacements(tmp_path)
    if plain_xml:
        has_paz_dirs = any(
            d.is_dir() and d.name.isdigit() and len(d.name) == 4
            for d in tmp_path.rglob("*") if d.is_dir()
        )
        has_json_patches = detect_json_patch(tmp_path) is not None
        # Mixed-mod guard (#146/#153): a drop that also ships .pac
        # meshes / .dds textures must fall through to the normal
        # matcher, otherwise the XML-only importer drops everything
        # but the XML sidecar.
        mixed = _has_non_xml_game_content(tmp_path, plain_xml)
        if not has_paz_dirs and not has_json_patches and not mixed:
            plain_modinfo = _read_modinfo(tmp_path)
            plain_result = _import_og_xml_as_mod(
                plain_xml, game_dir, db, deltas_dir, mod_name,
                existing_mod_id=existing_mod_id, modinfo=plain_modinfo,
            )
            if plain_result is not None:
                return _finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, plain_result,
                    used=[x["source_path"] for x in plain_xml])

    # Format 3 (field-name) detection. The same JSON dropped as
    # a ZIP would land in `import_from_zip`'s Format 3 branch; without
    # this block, RAR/7z imports of the same mod errored with "no
    # recognized format". Source: Lovexvirus007's Can It Stack JSON V3
    # 2026-05-01.
    from cdumm.engine.json_patch_handler import is_natt_format_3
    f3_jsons = [p for p in tmp_path.rglob("*.json")
                if is_natt_format_3(p)]
    # #241: a lone Format 3 JSON short-circuits here — but when the archive
    # ALSO bundles a standalone NNNN/0.paz mod (Female Armor Module 3029:
    # 0036/ armor-model swap + a Format 3 icons JSON), returning now
    # silently drops the model PAZ. Defer the JSON and fall through to the
    # PAZ-dir flow; it is re-imported as a sibling once the model mod lands.
    # Several of them are imported the same way (_finish_pack_import).
    _archive_root = tmp_path
    if _bundled_paz_root(tmp_path) is not None:
        f3_jsons = []
    if len(f3_jsons) == 1:
        return _import_lone_format3(
            tmp_path, f3_jsons[0], game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id)
    if len(f3_jsons) > 1:
        # Variant pack messaging mirrored from import_from_zip's flow
        # so RAR/7z drops of multi-Format-3 archives get the same
        # "drop on main window to pick" guidance instead of falling
        # through to the generic "no recognized format" error.
        f3_pack = _scan_format3_variant_pack(tmp_path)
        if f3_pack:
            # Import as ONE switchable mod (first enabled, rest on the cog)
            # instead of dead-ending — same outcome the GUI picker gives,
            # on every path incl. 7z/rar and re-import (#191). mod_name is
            # already the archive-derived display name; wrap it as a source
            # so the multi-variant mod is named for the archive.
            mv = _import_format3_variant_pack_as_multi(
                f3_pack, Path(mod_name), game_dir, db, deltas_dir,
                existing_mod_id=existing_mod_id)
            if mv is not None:
                _import_files_beside_format3(
                    tmp_path, game_dir, db, snapshot, deltas_dir, mv,
                    mod_name)
                return mv
            ids = ", ".join(vid for _, vid in f3_pack)
            result.error = (
                f"This archive contains {len(f3_pack)} variants of "
                f"one Format 3 mod ({ids}). Drop the archive on the "
                f"main window to pick one variant, or extract the "
                f"archive and import only the variant JSON you want."
            )
            return result
        # Not a variant pack: import each Format 3 mod as its own row
        # instead of rejecting the bundle (#154).
        return _import_format3_bundle(
            f3_jsons, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id, root=tmp_path,
            archive_name=mod_name)

    # Check for DDS texture mod
    tex_info = detect_texture_mod(tmp_path)
    if tex_info is not None:
        # Own staging dir: a shared _tex_converted kept the previous
        # texture import's meta/0.pathc, and this import stacked on it.
        with import_staging_dir(game_dir) as tex_tmp:
            tex_work = Path(tex_tmp) / "_tex_converted"
            try:
                converted = convert_texture_mod(tex_info, game_dir, tex_work)
            except TruncatedTextureError as e:
                return _truncated_texture_result(
                    tex_info.get("name", mod_name), e, existing_mod_id)
            if converted is not None:
                tex_name = tex_info.get("name", mod_name)
                modinfo = _read_modinfo(tmp_path)
                if modinfo and modinfo.get("name"):
                    tex_name = modinfo["name"]
                return _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, tex_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=tmp_path)

    # Check for scripts: when the archive contains ONLY a .bat or .py
    # and no PAZ/PAMT files, treat it as a script mod (e.g. Glider
    # Stamina, which ships as glider-stamina.bat inside a zip). Copy
    # the script out of tmp_path to a standalone file and run it
    # through import_from_script, so users don't have to extract zips
    # manually.
    scripts = list(tmp_path.glob("*.bat")) + list(tmp_path.glob("*.py"))
    if scripts and not _match_game_files(tmp_path, game_dir, snapshot):
        if len(scripts) == 1:
            # Single-script archive → route to the script-mod flow.
            logger.info(
                "Archive contains a single script mod (%s) — routing to "
                "import_from_script", scripts[0].name)
            return import_from_script(
                scripts[0], game_dir, db, snapshot, deltas_dir)
        # Multiple scripts are ambiguous; keep the explicit error so
        # the user can pick one and drop it directly.
        names = ", ".join(s.name for s in scripts)
        result.error = (
            f"Archive contains {len(scripts)} scripts ({names}). "
            "Extract and drop the one you want to run as a script mod."
        )
        return result

    # Detect multi-variant
    variant = _find_best_variant(tmp_path)
    if variant:
        logger.info("Multi-variant archive, using: %s", variant.name)
        tmp_path = variant
        mod_name = f"{mod_name} ({variant.name})"

    modinfo = _read_modinfo(tmp_path)
    if modinfo and modinfo.get("name"):
        mod_name = modinfo["name"]

    refused = _refuse_short_loose_textures(
        tmp_path, mod_name, existing_mod_id)
    if refused is not None:
        return refused

    result = _process_extracted_files(
        tmp_path, game_dir, db, snapshot, deltas_dir, mod_name,
        existing_mod_id=existing_mod_id, modinfo=modinfo)

    # Second pass: import loose game files not matched by _match_game_files.
    # Only runs for mixed-format mods (standalone PAZ dirs + loose files).
    loose_left: list[Path] = []
    if (result.changed_files and not result.error
            and result.mod_id is not None and _has_standalone_paz(tmp_path)):
        loose_left = _import_remaining_loose_files(
            tmp_path, game_dir, db, snapshot, deltas_dir, result)

    # Third pass: register XML XPath patch / merge files (JMM parity).
    # Runs regardless of whether the main pass found other content — some
    # mods are purely XML patches and have no other game files.
    result = _register_partial_patches_into_result(
        tmp_path, result, mod_name, modinfo, db, deltas_dir,
        existing_mod_id=existing_mod_id)

    # What the archive holds next to the pack: byte-patch JSONs (#34) and
    # Format 3 files (#241) become cards of their own, so the user can
    # toggle them independently.
    result = _finish_pack_import(
        _archive_root, game_dir, db, snapshot, deltas_dir, result,
        loose_left)

    _warn_on_stale_ui_dialect(tmp_path, game_dir, result)

    return result


def _register_partial_patches_into_result(
    root: Path, result: ModImportResult, mod_name: str,
    modinfo: dict | None, db: Database, deltas_dir: Path,
    existing_mod_id: int | None = None, *, source_root: Path | None = None,
) -> ModImportResult:
    """Register XML / CSS / HTML partial-patch files found under ``root``.

    Shared by the three extraction-shaped importers (7z/rar via
    _import_from_extracted, zip via import_from_zip, folder via
    import_from_folder) and their CB / loose-file branches so all archive
    shapes support *.xml.patch / *.css.patch / *.html.patch mods. Creates
    (or reuses, on re-import) the mod row when the archive is patches-only
    and clears any unsupported-format error in that case. Reusing it
    replaces the installed version's rows, and what that version changed
    in the game goes to pending_reverts, as in _swap_in_replacement.

    That replace refreshes ``sources/<id>`` from ``source_root`` (default
    ``root``) by the swap's rules (_stage_source_refresh). The CB and
    loose-file branches pass the whole archive, as they pass it to
    _process_extracted_files as ``source_archive_dir``.
    """
    if result.error and result.mod_id is not None:
        # The earlier pass created a mod row and then failed (and rolled
        # back). Registering patches now would copy files into deltas_dir and
        # insert mod_deltas rows for a mod row that is gone.
        return result
    if result.mod_id is None and _scan_xml_patches(root):
        # No prior pass created a mod row; create (or reuse) one now for
        # this patches-only mod so the deltas have somewhere to anchor.
        author = (modinfo or {}).get("author")
        version = (modinfo or {}).get("version")
        description = (modinfo or {}).get("description")
        if existing_mod_id is not None:
            from cdumm.engine.pending_reverts import record_replaced_paths
            conn = db.connection
            old_paths = {dp for (dp,) in conn.execute(
                "SELECT delta_path FROM mod_deltas WHERE mod_id = ?",
                (existing_mod_id,))}
            # sources/<id> held the old version, which the next Reimport
            # from source or Start Recovery rebuilt over this one. Copied
            # before the commit and moved in after it, as best effort.
            sources_dir = deltas_dir.parent / "sources" / str(existing_mod_id)
            source_copy = source_error = None
            try:
                source_copy = _stage_source_refresh(
                    db, deltas_dir, existing_mod_id,
                    source_root if source_root is not None else root)
            except Exception as e:  # noqa: BLE001 - best effort
                logger.warning("Could not copy the new version's files for "
                               "sources/%d: %s", existing_mod_id, e)
                source_error = e
            # A replace like _swap_in_replacement's: the new version keeps
            # no game file, so every path the installed version changed is
            # recorded (while it is applied) for the next Apply or Revert
            # to undo, in the same transaction as the DELETE. The old delta
            # files go only after the commit.
            try:
                record_replaced_paths(conn, existing_mod_id, set())
                _clear_json_patch(conn, existing_mod_id)
                conn.execute(
                    "DELETE FROM mod_deltas WHERE mod_id = ?",
                    (existing_mod_id,),
                )
                conn.execute(
                    "DELETE FROM mod_vanilla_sizes WHERE mod_id = ?",
                    (existing_mod_id,),
                )
                conn.execute(
                    "UPDATE mods SET name = ?, author = COALESCE(?, author), "
                    "version = COALESCE(?, version), "
                    "description = COALESCE(?, description), "
                    "source_path = COALESCE(?, source_path) WHERE id = ?",
                    (mod_name, author, version, description,
                     None if source_copy is None else str(sources_dir),
                     existing_mod_id),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                if source_copy is not None:
                    _remove_tree(source_copy)
                raise
            if source_copy is not None:
                source_error = (_move_source_copy_in(sources_dir, source_copy)
                                or source_error)
            try:
                _delete_replaced_delta_files(
                    db, existing_mod_id, deltas_dir, old_paths)
            except Exception as e:  # noqa: BLE001 - the replace is committed
                logger.warning("Cleanup after replacing mod %d failed: %s",
                               existing_mod_id, e)
            if source_error is not None:
                note = _source_not_saved_note(sources_dir, source_error)
                result.info = (f"{result.info}\n{note}" if result.info
                               else note)
            result.mod_id = existing_mod_id
            result.error = None
            logger.info("partial-patch-only mod re-imported: id=%d name=%s",
                        result.mod_id, mod_name)
        else:
            # Reuse 'paz' as the umbrella mod_type; the presence of deltas with
            # kind='xml_patch'/'xml_merge' is what tags this mod as XML-patch
            # style. Keeps the existing schema CHECK constraint happy.
            cur = db.connection.execute(
                "INSERT INTO mods (name, mod_type, priority, author, version, "
                "description) VALUES (?, 'paz', 0, ?, ?, ?)",
                (mod_name, author, version, description),
            )
            db.connection.commit()
            result.mod_id = cur.lastrowid
            result.error = None
            logger.info("xml_patch-only mod created: id=%d name=%s",
                        result.mod_id, mod_name)
    if result.mod_id is not None:
        claimed = _register_xml_patches(
            root, result.mod_id, mod_name, db, deltas_dir)
        if claimed:
            for p in claimed:
                rel = str(p.relative_to(root)).replace("\\", "/")
                if rel not in result.changed_files:
                    result.changed_files.append(rel)
    return result


def _scan_xml_patches(root: Path) -> list[Path]:
    """Lightweight detector — returns paths to XML / CSS / HTML
    partial-patch files under ``root`` without touching the DB. Used
    to decide whether an otherwise-empty archive actually contains
    patch content. Name kept for backward compatibility; covers all
    three handler families now."""
    from cdumm.engine.xml_patch_handler import (
        detect_patch_file as detect_xml,
    )
    from cdumm.engine.css_patch_handler import (
        detect_patch_file as detect_css,
    )
    from cdumm.engine.html_patch_handler import (
        detect_patch_file as detect_html,
    )
    hits: list[Path] = []
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        if detect_xml(f) or detect_css(f) or detect_html(f):
            hits.append(f)
    return hits


@_checks_whole_tables
@_settles_companions
@_tells_no_mod
def import_from_zip(
    zip_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Import a mod from a zip archive."""
    mod_name = zip_path.stem
    result = ModImportResult(mod_name)

    with import_staging_dir(game_dir) as tmp:
        tmp_path = Path(tmp)
        try:
            with _open_zip_utf8(zip_path) as zf:
                _extractall_collapsing_wrapper(zf, tmp_path, zip_path.stem)
        except zipfile.BadZipFile as e:
            result.error = f"Invalid zip file: {e}"
            return result
        except Exception as e:
            result.error = f"Failed to extract zip: {e}"
            logger.error("Zip extraction failed: %s", e, exc_info=True)
            return result

        # Unpack any nested archives (language packs, multi-variant
        # bundles) so the format detectors below see folders, not
        # archives. Bug from Faisal 2026-04-27 — Display take and
        # steal price ships 5 inner ZIPs (one per language).
        _extract_nested_archives(tmp_path)
        if files := _files_without_table(tmp_path):
            return _import_without_table(
                import_from_folder, tmp_path, files, mod_name, game_dir, db,
                snapshot, deltas_dir, existing_mod_id=existing_mod_id)

        # Stage ASI files separately for GUI-side install (mixed ZIP support).
        # Stage into a per-import subdir under deltas_dir (persistent), NOT
        # tmp_path — the tempfile context auto-deletes when this function
        # returns, which would wipe the staged files before the GUI handler
        # can copy them. The per-import UUID subdir prevents collisions when
        # two imports run back-to-back (or, in the worker model, in
        # parallel). Also: only stage `.ini` files whose stem matches a
        # sibling `.asi`, so game data .ini files (e.g. 0008/foo.ini) aren't
        # stolen.
        import uuid as _uuid
        asi_staging = deltas_dir / "_asi_staging" / _uuid.uuid4().hex
        # Pre-scan: collect basenames of all loose-loader files (.asi and
        # .addon64) so the .ini filter can match companions of either.
        # OneBluePumpkin GitHub #120: Crimson Weather 0.6.0 ships
        # CrimsonWeather.addon64 + CrimsonWeather.ini + an unrelated
        # second .ini. v3.3.5's commit 2a1fc37 extended _stage_asi_files
        # (used by 7z / rar imports) to include .addon64, but missed
        # this inline copy in import_from_zip, so .addon64 zips fell
        # through unstaged and the bare-loader soft-success branch in
        # _carryover_asi_staged never ran. Both extensions now stage
        # the same way and the .ini companion check matches either.
        _all_files = [f for f in tmp_path.rglob("*") if f.is_file()]
        _loader_stems = {
            f.stem.lower() for f in _all_files
            if f.suffix.lower() in (".asi", ".addon64")
        }
        try:
            for f in _all_files:
                if "_asi_staging" in f.parts:
                    continue
                ext = f.suffix.lower()
                if ext == ".asi":
                    pass  # always stage
                elif ext == ".addon64":
                    pass  # ReShade addon, treat like .asi for staging
                elif ext == ".ini" and f.stem.lower() in _loader_stems:
                    pass  # companion INI for a loose loader we're staging
                else:
                    continue
                asi_staging.mkdir(parents=True, exist_ok=True)
                import shutil
                shutil.move(str(f), str(asi_staging / f.name))
                result.asi_staged.append(str(asi_staging / f.name))
                logger.info("Staged loose-loader file for GUI install: %s", f.name)
        except OSError as _stage_err:
            # Permission denied, file locked, cross-device — fail the
            # import gracefully instead of letting the exception bubble
            # up uncaught and confuse the GUI. Surface to result.info
            # so the user sees a yellow banner explaining the partial
            # state, not a silent skip of expected ASI files.
            logger.warning(
                "ASI staging failed: %s — continuing with PAZ-only import",
                _stage_err)
            stage_msg = (
                f"Some ASI plugin files could not be staged ({_stage_err}). "
                f"PAZ-only import continued; copy ASI files to bin64/ "
                f"manually if needed."
            )
            result.info = (
                f"{result.info}\n{stage_msg}" if result.info else stage_msg)
        # Local copy preserved across any later `result = ...` reassignments.
        _carryover_asi_staged = list(result.asi_staged)

        def _with_asi(res: "ModImportResult") -> "ModImportResult":
            """Re-attach the loader files staged above to a result built
            by a sub-importer. Every detection branch below delegates to
            a helper that constructs a FRESH ModImportResult, losing the
            asi_staged list populated at the top of import_from_zip.
            Branches that returned without re-attaching (CB, loose-file,
            single Format 3, texture, script) silently dropped the
            staged .asi/.addon64: the GUI never installed them and the
            next-launch sweep deleted the staging dir.
            """
            if _carryover_asi_staged and res is not None and not res.asi_staged:
                res.asi_staged = list(_carryover_asi_staged)
            return res

        # Check for OG_ XML replacement files and register them as a
        # full mod (mods row + mod_deltas rows). Falls through if none
        # of the OG_ targets resolve against the game's PAMT.
        og_xml = _detect_xml_replacements(tmp_path)
        if og_xml:
            og_modinfo = _read_modinfo(tmp_path)
            og_result = _import_og_xml_as_mod(
                og_xml, game_dir, db, deltas_dir, mod_name,
                existing_mod_id=existing_mod_id, modinfo=og_modinfo,
            )
            if og_result is not None:
                return _with_asi(_finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, og_result,
                    used=[x["source_path"] for x in og_xml]))

        # Check for Crimson Browser format and convert if needed
        cb_manifest = detect_crimson_browser(tmp_path)
        if cb_manifest is not None:
            cb_work = Path(tmp) / "_cb_converted"
            cb_base_raw = cb_manifest.get("_base_dir")
            cb_base = Path(cb_base_raw) if cb_base_raw is not None else tmp_path
            cb_name = _pick_cb_display_name(cb_manifest.get("id"), mod_name)
            modinfo = _read_modinfo(tmp_path)
            if modinfo and modinfo.get("name"):
                cb_name = modinfo["name"]
            try:
                converted = convert_to_paz_mod(
                    cb_manifest, game_dir, cb_work, config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _with_asi(
                    _truncated_texture_result(cb_name, e, existing_mod_id))
            if converted is not None:
                result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, cb_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=tmp_path)
                result = _register_partial_patches_into_result(
                    cb_base, result, cb_name, modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
                # mod plus a shop JSON at the root), .field.json files, and
                # the names of what stays out.
                _note_left_out_archives(cb_manifest, result)
                return _with_asi(_finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, result,
                    used=_overlay_parts(cb_manifest),
                    left=cb_manifest.get("_left_out", ())))
            if _scan_xml_patches(cb_base):
                result = ModImportResult(cb_name)
                result = _register_partial_patches_into_result(
                    cb_base, result, cb_name, modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
                # mod plus a shop JSON at the root), .field.json files, and
                # the names of what stays out.
                _note_left_out_archives(cb_manifest, result)
                return _with_asi(_finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, result,
                    used=_overlay_parts(cb_manifest),
                    left=cb_manifest.get("_left_out", ())))

        # Plain XML drop: some mod authors ship gamepad / UI XML mods
        # as raw `.xml` files in a folder with a `modinfo.json`, no
        # OG_ prefix and no Crimson Browser manifest. Match by PAMT
        # basename. Only fires when there's no other format signal
        # (no PAZ NNNN/ dirs, no JSON patches at the root). Source:
        # RockNBeard report 2026-04-30, Standard Gamepad Layout
        # (Nexus mod 1489).
        plain_xml = _detect_plain_xml_replacements(tmp_path)
        if plain_xml:
            has_paz_dirs = any(
                d.is_dir() and d.name.isdigit() and len(d.name) == 4
                for d in tmp_path.rglob("*") if d.is_dir()
            )
            has_json_patches = detect_json_patch(tmp_path) is not None
            # Mixed-mod guard (#146/#153): a drop that also ships .pac
            # meshes / .dds textures must fall through to the normal
            # matcher, otherwise the XML-only importer drops everything
            # but the XML sidecar.
            mixed = _has_non_xml_game_content(tmp_path, plain_xml)
            if not has_paz_dirs and not has_json_patches and not mixed:
                plain_modinfo = _read_modinfo(tmp_path)
                plain_result = _import_og_xml_as_mod(
                    plain_xml, game_dir, db, deltas_dir, mod_name,
                    existing_mod_id=existing_mod_id, modinfo=plain_modinfo,
                )
                if plain_result is not None:
                    return _with_asi(_finish_compound_import(
                        tmp_path, game_dir, db, snapshot, deltas_dir, plain_result,
                        used=[x["source_path"] for x in plain_xml]))

        # Check for loose file mod (files/NNNN/ structure)
        loose_candidates = _find_loose_file_candidates(tmp_path, max_depth=5)
        if len(loose_candidates) > 1:
            logger.info(
                "Found %d loose file variants in zip, picker needed",
                len(loose_candidates),
            )
            result = ModImportResult(mod_name)
            result.error = _format_multi_variant_loose_error(
                loose_candidates, "zip")
            return result
        lfm = loose_candidates[0] if len(loose_candidates) == 1 else None
        if lfm is not None:
            lfm_work = Path(tmp) / "_lfm_converted"
            lfm_base_raw = lfm.get("_base_dir")
            lfm_base = Path(lfm_base_raw) if lfm_base_raw is not None else tmp_path
            mi = lfm.get("_modinfo", {})
            mi_title = mi.get("title") or mi.get("name")
            lfm_name = mi_title or mod_name
            lfm_modinfo = {
                "name": mi_title, "version": mi.get("version"),
                "author": mi.get("author"), "description": mi.get("description"),
                "force_inplace": mi.get("force_inplace"),
                "conflict_mode": mi.get("conflict_mode"),
                "target_language": mi.get("target_language"),
            }
            try:
                converted = convert_to_paz_mod(
                    lfm, game_dir, lfm_work, config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _with_asi(
                    _truncated_texture_result(lfm_name, e, existing_mod_id))
            if converted is not None:
                lfm_result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, lfm_name,
                    existing_mod_id=existing_mod_id, modinfo=lfm_modinfo,
                    source_archive_dir=tmp_path)
                _note_left_out_archives(lfm, lfm_result)
                lfm_result = _register_partial_patches_into_result(
                    lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                return _with_asi(_finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                    used=_overlay_parts(lfm), left=lfm.get("_left_out", ())))
            if _scan_xml_patches(lfm_base):
                lfm_result = ModImportResult(lfm_name)
                lfm_result = _register_partial_patches_into_result(
                    lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=tmp_path)
                return _with_asi(_finish_compound_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                    used=_overlay_parts(lfm), left=lfm.get("_left_out", ())))

        # Check for JSON byte-patch format — use ENTR deltas for proper composition
        jp_data, jp_card, jp_have = _json_patch_of_archive(
            db, tmp_path, existing_mod_id)
        if jp_data is not None:
            from cdumm.engine.json_patch_handler import import_json_as_entr
            jp_name = _json_mod_display_name(jp_data, mod_name)
            jp_modinfo = _json_mod_modinfo(jp_data)
            entr_result = import_json_as_entr(
                jp_data, game_dir, db, deltas_dir, jp_name,
                existing_mod_id=jp_card, modinfo=jp_modinfo)
            if entr_result is None:
                # JSON patch detected but failed — don't fall through to slow PAZ scan
                result = ModImportResult(jp_name)
                result.asi_staged = list(_carryover_asi_staged)
                target_files = [p.get("game_file", "?") for p in jp_data.get("patches", [])]
                result.error = (
                    f"JSON patch mod detected but failed to process. "
                    f"Target game file(s) not found: {', '.join(target_files)}. "
                    f"Use Inspect Mod for a detailed diagnostic report."
                    + _still_installed_note(existing_mod_id))
                return result
            if entr_result is not None:
                if entr_result.get("version_mismatch"):
                    result = ModImportResult(jp_name)
                    result.asi_staged = list(_carryover_asi_staged)
                    game_ver = entr_result.get("game_version", "unknown")
                    mismatched = entr_result.get("mismatched", 0)
                    result.error = (
                        f"This mod is incompatible with the current game version. "
                        f"{mismatched} byte patches don't match. The game data has "
                        f"changed since this mod was created (mod targets version "
                        f"{game_ver}). The mod author needs to update it."
                        + _still_installed_note(existing_mod_id))
                    return result
                if not entr_result["changed_files"]:
                    result.error = (
                        "This mod's changes are already present in your game files. "
                        "Nothing to apply.")
                    return result
                result = ModImportResult(jp_name)
                result.asi_staged = list(_carryover_asi_staged)
                result.changed_files = entr_result["changed_files"]
                _skipped = entr_result.get("skipped_files") or []
                if _skipped:
                    _names = ", ".join(s.get("game_file", "?")
                                       for s in _skipped[:3])
                    if len(_skipped) > 3:
                        _names += f", +{len(_skipped) - 3} more"
                    result.info = (
                        f"Imported, but {len(_skipped)} file(s) "
                        f"skipped due to byte mismatch — these "
                        f"likely need an update from the mod "
                        f"author: {_names}"
                    )
                result.mod_id = entr_result.get("mod_id")
                if jp_data.get("patches"):
                    result.skipped_files = _skipped
                    _store_json_patches(db, result, jp_data, game_dir)

                sibling_matches = []
                # Sibling raw-file replacements: some mods (e.g.
                # crewny23 mod 1543, "ALL Weapons and Armor Fully
                # Usable") ship a JSON byte-patch alongside loose-file
                # replacements at the engine's internal path layout
                # (gamedata/binary__/.../iteminfo.pabgb). The JSON
                # branch above handles the byte patches; without this
                # follow-up the loose files were silently dropped,
                # which is exactly the symptom goodygoosey reported on
                # Nexus 2026-05-09 ("weapons work but armor doesn't").
                # Reuse the v3.2.13 PAMT lookup pass to find any
                # remaining game-internal-path files in the same drop
                # and add them as deltas under the JSON mod's row.
                _jp_mod_id = entr_result.get("mod_id")
                if _jp_mod_id is not None:
                    sibling_matches = _files_beside_json(
                        tmp_path, game_dir, result)
                    sibling_matches, _paloc_problems = (
                        _vet_loose_string_tables(sibling_matches))
                    _note_refused_string_tables(result, _paloc_problems)
                    if sibling_matches:
                        added = _persist_raw_match_deltas(
                            _jp_mod_id, sibling_matches, db, deltas_dir)
                        db.connection.commit()
                        logger.info(
                            "JSON byte-patch mod %d also imported "
                            "%d sibling raw-file replacement(s): %s",
                            _jp_mod_id, len(added), added)
                        # Surface the additional files so the GUI's
                        # "X files changed" stat reflects the merged
                        # delta set, not just the JSON portion.
                        result.changed_files = list(
                            result.changed_files) + added
                return _finish_json_patch_import(
                    tmp_path, game_dir, db, snapshot, deltas_dir, result,
                    jp_data, sibling_matches, existing_mod_id,
                    jp_have)

        # Format 3 mods (field-names + intents) ship as a
        # single .json. detect_json_patch above checks for a
        # 'patches' array — Format 3 doesn't have one, so it falls
        # through here. Catch it before the rest of the detectors so
        # the user gets the Format 3 importer's specific error
        # ("no schema for X table") instead of the generic
        # "no recognized format" diagnostic.
        from cdumm.engine.json_patch_handler import is_natt_format_3
        f3_jsons = [p for p in tmp_path.rglob("*.json")
                    if "_asi_staging" not in p.parts
                    and is_natt_format_3(p)]
        # #241: a lone Format 3 JSON short-circuits here — but when the
        # archive ALSO bundles a standalone NNNN/0.paz mod (Female Armor
        # Module 3029: 0036/ armor-model swap + a Format 3 icons JSON),
        # returning now silently drops the model PAZ (icons change in-game
        # but the models don't). Defer the JSON and fall through to the
        # PAZ-dir flow; it is re-imported as a sibling once the model mod
        # lands. Format 3 analogue of the #34 compound guard.
        # Several of them are imported the same way (_finish_pack_import).
        _archive_root = tmp_path
        if _bundled_paz_root(tmp_path) is not None:
            f3_jsons = []
        if len(f3_jsons) == 1:
            return _with_asi(_import_lone_format3(
                tmp_path, f3_jsons[0], game_dir, db, snapshot, deltas_dir,
                existing_mod_id=existing_mod_id))
        if len(f3_jsons) > 1:
            # Variant pack (CrimsonWings: 10pct/25pct/50pct/75pct/
            # infinite of one mod) is detected via stem prefix +
            # same target + similar intent counts. The GUI's variant
            # picker handles those before the worker runs, so reaching
            # here with a variant-pack shape means the user dropped
            # the ZIP through a non-picker path. Give a specific
            # message naming the variants. True multi-mod packs
            # (different targets / unrelated mods) get the original
            # "import one at a time" guidance.
            f3_pack = _scan_format3_variant_pack(tmp_path)
            if f3_pack:
                # Import as ONE switchable mod (first variant enabled, the
                # rest on the cog) instead of dead-ending — same outcome the
                # GUI picker gives, but on every path (#191). Falls back to
                # the old guidance only if the multi-variant import can't run.
                mv = _import_format3_variant_pack_as_multi(
                    f3_pack, zip_path, game_dir, db, deltas_dir,
                    existing_mod_id=existing_mod_id)
                if mv is not None:
                    _import_files_beside_format3(
                        tmp_path, game_dir, db, snapshot, deltas_dir, mv,
                        mod_name)
                    return _with_asi(mv)
                ids = ", ".join(vid for _, vid in f3_pack)
                result.error = (
                    f"This zip contains {len(f3_pack)} variants of "
                    f"one Format 3 mod ({ids}). Drop the zip on the "
                    f"main window to pick one variant, or extract the "
                    f"zip and import only the variant JSON you want."
                )
                return result
            # Not a variant pack: a bundle of independent Format 3
            # mods (e.g. CD QOL Suite). Import each as its own mod
            # row instead of rejecting the whole archive (#154).
            bundle = _import_format3_bundle(
                f3_jsons, game_dir, db, snapshot, deltas_dir,
                existing_mod_id=existing_mod_id, root=tmp_path,
                archive_name=mod_name)
            bundle.asi_staged = list(_carryover_asi_staged)
            return bundle

        # Check for DDS texture mod (folder of .dds files, no PAZ/PAMT)
        tex_info = detect_texture_mod(tmp_path)
        if tex_info is not None:
            tex_work = Path(tmp) / "_tex_converted"
            try:
                converted = convert_texture_mod(tex_info, game_dir, tex_work)
            except TruncatedTextureError as e:
                return _with_asi(_truncated_texture_result(
                    tex_info.get("name", mod_name), e, existing_mod_id))
            if converted is not None:
                tex_name = tex_info.get("name", mod_name)
                modinfo = _read_modinfo(tmp_path)
                if modinfo and modinfo.get("name"):
                    tex_name = modinfo["name"]
                result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, tex_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=tmp_path)
                return _with_asi(result)

        # Check if zip contains a script. When it's a single-script
        # zip (like Glider Stamina's glider-stamina.bat), route it to
        # the script-mod flow so the user doesn't have to unzip first.
        scripts = list(tmp_path.glob("*.bat")) + list(tmp_path.glob("*.py"))
        if scripts and not _match_game_files(tmp_path, game_dir, snapshot):
            if len(scripts) == 1:
                logger.info(
                    "Zip '%s' is a single-script mod (%s), routing to "
                    "import_from_script", zip_path.name, scripts[0].name)
                return _with_asi(import_from_script(
                    scripts[0], game_dir, db, snapshot, deltas_dir))
            names = ", ".join(s.name for s in scripts)
            result.error = (
                f"'{zip_path.name}' contains {len(scripts)} scripts "
                f"({names}). Extract and drop the specific script you "
                "want to run."
            )
            return result

        # Detect multi-variant zips
        variant = _find_best_variant(tmp_path)
        if variant:
            logger.info("Multi-variant zip, using: %s", variant.name)
            tmp_path = variant
            mod_name = f"{mod_name} ({variant.name})"
        else:
            wrapped = _first_numbered_parent(tmp_path)
            if wrapped is not None and wrapped != tmp_path:
                logger.info("Descending wrapper: %s -> %s",
                            tmp_path.name, wrapped.relative_to(tmp_path))
                tmp_path = wrapped

        # Read mod metadata from modinfo.json if present
        modinfo = _read_modinfo(tmp_path)
        if modinfo and modinfo.get("name"):
            mod_name = modinfo["name"]

        refused = _refuse_short_loose_textures(
            tmp_path, mod_name, existing_mod_id)
        if refused is not None:
            return _with_asi(refused)

        result = _process_extracted_files(
            tmp_path, game_dir, db, snapshot, deltas_dir, mod_name,
            existing_mod_id=existing_mod_id, modinfo=modinfo)

        # Second pass: loose game files next to a pack, as the folder and
        # 7z/rar importers do.
        loose_left: list[Path] = []
        if (result.changed_files and not result.error
                and result.mod_id is not None
                and _has_standalone_paz(tmp_path)):
            loose_left = _import_remaining_loose_files(
                tmp_path, game_dir, db, snapshot, deltas_dir, result)

        # Register XML / CSS / HTML partial-patch files. Mirrors the
        # block at the end of _import_from_extracted (the 7z/rar path);
        # without it, *.xml.patch / *.css.patch / *.html.patch mods
        # shipped as ZIPs were rejected as "no recognized format" even
        # though the identical content imported fine from a .7z.
        result = _register_partial_patches_into_result(
            tmp_path, result, mod_name, modinfo, db, deltas_dir,
            existing_mod_id=existing_mod_id)

        # What the archive holds next to the pack: byte-patch JSONs (#34) and
        # Format 3 files (#241) become cards of their own, so the user can
        # toggle them independently.
        result = _finish_pack_import(
            _archive_root, game_dir, db, snapshot, deltas_dir, result,
            loose_left)

        # _process_extracted_files builds a fresh ModImportResult — re-attach
        # any ASI files we staged at the top of import_from_zip so the GUI
        # handler still gets the install list.
        if _carryover_asi_staged:
            result.asi_staged = list(_carryover_asi_staged)
            # GitHub #120 OneBluePumpkin: when the only thing the archive
            # shipped was loose loader files (.asi or .addon64) and the
            # _process_extracted_files pass found no PAZ / JSON / DDS /
            # XML content to mount, the error from that pass is not the
            # right outcome — the loader files ARE valid CDUMM content.
            # Suppress the rejection and surface an info banner so the
            # asi_staged install loop in fluent_window runs normally and
            # the user does not see a red toast for a successful
            # loose-loader install.
            if result.error and result.mod_id is None:
                _bare_loose_loader_result(
                    result, _carryover_asi_staged, game_dir, tmp_path)

        _warn_on_stale_ui_dialect(tmp_path, game_dir, result)

    return result


def _import_sibling_json_patches(
    root: Path, exclude_subdir: Path, game_dir: Path,
    db: Database, deltas_dir: Path,
    failures_out: list[str] | None = None, *,
    primary: "ModImportResult | None" = None,
    skip: "Callable[[Path], bool] | None" = None,
) -> None:
    """Import JSON byte-patch siblings that live alongside a CB/loose-file mod.

    Used when a compound archive contains multiple independent mod
    components: e.g. a CB mod in Lightsaber_v1_3/ plus a standalone
    Lightsaber_shop.json at the archive root. The JSONs outside
    ``exclude_subdir`` (and those ``skip`` says no to) are imported as
    their own separate mods so the user can toggle stat changes vs shop
    changes independently.

    ``primary`` is the mod they came with: its info then says what was
    added and what couldn't be, and an update of it finds the cards they
    already have (``mod_companions``) instead of adding them again.
    """
    from cdumm.engine.json_patch_handler import (
        detect_json_patches_all, import_json_as_entr,
    )
    import re as _re_sib
    _NNNN = _re_sib.compile(r"^\d{4}$")
    try:
        exclude_resolved = exclude_subdir.resolve()
    except OSError:
        exclude_resolved = exclude_subdir

    candidates: list[Path] = []
    for p in root.rglob("*.json"):
        try:
            presolved = p.resolve()
            if exclude_resolved in presolved.parents or presolved == exclude_resolved:
                continue
        except OSError:
            continue
        # Mirror the NNNN/meta guard from detect_json_patches_all so we
        # don't try to parse extracted-vanilla JSON-looking blobs as mod
        # patches when the archive happens to ship alongside those dirs.
        try:
            rel = p.relative_to(root)
        except ValueError:
            continue
        if any(_NNNN.match(part) or part.lower() == "meta"
               for part in rel.parts[:-1]):
            continue
        if skip is not None and skip(p):
            continue
        candidates.append(p)

    found = [(cand, jp_data, _json_mod_display_name(
                  jp_data, jp_data["_json_path"].stem))
             for cand in candidates
             for jp_data in detect_json_patches_all(cand)]
    pid = _mod_of(primary) if primary is not None else None
    reimport = _is_own_source(root, deltas_dir, pid)
    claims: dict[str, mod_companions.Claim] = {}
    if primary is not None:
        claims = mod_companions.claim(
            db, pid, mod_companions.JSON,
            [(c.relative_to(root).as_posix(), n) for c, _d, n in found])
    added: list[str] = []
    updated: list[str] = []
    removed: list[str] = []
    failed: list[str] = []

    def _fail(cand: Path, why: str) -> None:
        failed.append(f"{cand.name} ({why})")
        if primary is not None and have.mod_id is None:
            mod_companions.record(
                db, pid, mod_companions.JSON, rel, jp_name, None,
                have.old_file, refused=True)
            db.connection.commit()
        # Surface to caller so the GUI can show an InfoBar instead of
        # the user seeing the primary succeed with no visible indication
        # a sibling failed. GDS #7.
        if failures_out is not None:
            failures_out.append(f"sibling '{cand.name}' failed: {why}")

    def _roll_back(gid: int | None, have: "mod_companions.Claim") -> None:
        # The importer may have created a ghost mod row before failing.
        # Use ModManager so mod_deltas / conflicts / sources folder get
        # cleaned up too. Never a card that was there before: the
        # importer left that as it was.
        if gid is None or have.mod_id is not None:
            return
        try:
            from cdumm.engine.mod_manager import ModManager
            ModManager(db, deltas_dir).remove_mod(gid)
        except Exception as e_rb:
            logger.debug(
                "Sibling rollback via ModManager failed (%s), "
                "falling back to raw DELETE", e_rb)
            try:
                db.connection.execute(
                    "DELETE FROM mods WHERE id = ?", (gid,))
                db.connection.commit()
            except Exception:
                pass

    for cand, jp_data, jp_name in found:
        rel = cand.relative_to(root).as_posix()
        # An installed mod is never matched by name alone here: an
        # unrelated mod with the same display name ("Shop", "Dark Mode"
        # etc.) would get its deltas/source silently overwritten. Only a
        # card recorded as this primary's companion is updated.
        have = claims.get(rel) or mod_companions.Claim()
        if primary is not None:
            _found(primary, mod_companions.JSON, rel, have)
        if have.removed:
            if not reimport:
                removed.append(cand.name)
            continue
        if reimport and have.mod_id:
            continue
        jp_modinfo = _json_mod_modinfo(jp_data)
        # Snapshot the current max mod_id BEFORE calling the
        # importer. If it raises mid-insert, the only orphans to
        # clean up are rows with id > this watermark. Matching
        # strictly by name was too broad — any pre-existing mod
        # with the same display name and zero deltas (a legitimate
        # in-progress import, or an earlier failed one) got
        # silently wiped too. GDS + BMAD finding C-H5.
        try:
            pre_max_row = db.connection.execute(
                "SELECT COALESCE(MAX(id), 0) FROM mods").fetchone()
            pre_max_id = int(pre_max_row[0]) if pre_max_row else 0
        except Exception:
            pre_max_id = 0
        try:
            entr_result = import_json_as_entr(
                jp_data, game_dir, db, deltas_dir, jp_name,
                existing_mod_id=have.mod_id, modinfo=jp_modinfo)
        except Exception as e:
            logger.warning(
                "Sibling JSON '%s' import failed: %s",
                cand.name, e)
            _fail(cand, str(e))
            # Scope the orphan scan to mods inserted AFTER the
            # watermark, with name=jp_name and zero deltas.
            try:
                from cdumm.engine.mod_manager import ModManager
                rows = db.connection.execute(
                    "SELECT m.id FROM mods m "
                    "LEFT JOIN mod_deltas d ON d.mod_id = m.id "
                    "WHERE m.name = ? AND m.id > ? AND d.id IS NULL",
                    (jp_name, pre_max_id)).fetchall()
                mm = ModManager(db, deltas_dir)
                for (gid,) in rows:
                    try:
                        mm.remove_mod(gid)
                    except Exception as e_rm:
                        logger.debug(
                            "orphan sibling cleanup remove_mod(%d) "
                            "failed: %s", gid, e_rm)
            except Exception as e_scan:
                logger.debug(
                    "orphan sibling cleanup scan failed: %s", e_scan)
            continue
        # Surface silent failures explicitly. import_json_as_entr
        # may create a ghost DB row before deciding a mod is
        # incompatible (version_mismatch) or empty (no changed
        # files). Roll back so the user doesn't see an orphan
        # "Lightsaber_shop" row with zero deltas and no toggle.
        if entr_result is None:
            logger.warning(
                "Sibling JSON '%s' (%s): importer returned None",
                cand.name, jp_name)
            targets = sorted({str(p.get("game_file", "?"))
                              for p in jp_data.get("patches", [])
                              if isinstance(p, dict)})
            _fail(cand, "the game has no file it patches, or it couldn't be "
                        f"read: {_short_list(targets, 3)}")
            continue
        if entr_result.get("version_mismatch"):
            game_ver = entr_result.get("game_version", "unknown")
            mismatched = entr_result.get("mismatched", 0)
            logger.warning(
                "Sibling JSON '%s' (%s): version mismatch, "
                "%d patches don't match vanilla (mod targets %s). "
                "Not importing.",
                cand.name, jp_name, mismatched, game_ver)
            _fail(cand, f"{mismatched} byte patches don't match this game "
                        f"version")
            _roll_back(entr_result.get("mod_id"), have)
            continue
        if not entr_result.get("changed_files"):
            logger.info(
                "Sibling JSON '%s' (%s): no file changes, "
                "already applied or noop — rolling back",
                cand.name, jp_name)
            _fail(cand, "none of its patches changes the game's files")
            _roll_back(entr_result.get("mod_id"), have)
            continue
        logger.info(
            "Compound mod: sibling JSON '%s' imported as separate mod "
            "'%s' (%d files changed)",
            cand.name, jp_name, len(entr_result["changed_files"]))
        (updated if have.mod_id else added).append(cand.name)
        skipped = entr_result.get("skipped_files") or []
        if skipped:
            failed.append(f"{cand.name}, in part ({len(skipped)} file(s) "
                          f"don't match this game version: " + _short_list(
                              (str(s.get("game_file", "?")) for s in skipped),
                              3) + ")")
        if primary is not None:
            mod_companions.record(
                db, pid, mod_companions.JSON, rel, jp_name,
                entr_result.get("mod_id"), have.old_file)
            db.connection.commit()
            _add_note(primary, mod_companions.replace_part(db, have))
            note = _table_patch_note(
                db, entr_result.get("mod_id"), jp_data, game_dir, skipped)
            if note:
                _add_note(primary, f"{cand.name}: {note}")

    if primary is None:
        return
    if added:
        _add_note(primary, (
            f"Also in this archive, each imported as a card of its own: "
            f"{_short_list(added)}."))
    if updated:
        _add_note(primary, (
            f"Updated on the card(s) they already had: "
            f"{_short_list(updated)}."))
    if removed:
        _add_note(primary, (
            f"Not imported again, because you removed the card(s): "
            f"{_short_list(removed)}. To have one back, import that file on "
            f"its own."))
    if failed:
        _add_note(primary, (
            f"{len(failed)} JSON patch file(s) in this archive could not be "
            f"imported: {_short_list(failed)}"))


@_checks_whole_tables
@_settles_companions
@_tells_no_mod
def import_from_folder(
    folder_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Import a mod from a folder of modified files.

    A folder that ships loose loaders next to its game files gets them
    staged into ``asi_staged`` once the import succeeds (``.asi`` and
    ``.addon64`` files, and each ``.asi``'s ``.ini``), as the 7z and rar
    importers do, so the GUI installs both halves. They are copied, not
    moved: the folder is the user's own.
    """
    if (_is_own_source(folder_path, deltas_dir, existing_mod_id)
            and _card_files_dir(deltas_dir, existing_mod_id).is_dir()):
        return _reimport_card_files(
            game_dir, db, snapshot, deltas_dir, existing_mod_id)
    if files := _files_without_table(folder_path):
        return _import_without_table(
            import_from_folder, folder_path, files, folder_path.name,
            game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id)
    result = _import_folder_contents(
        folder_path, game_dir, db, snapshot, deltas_dir,
        existing_mod_id=existing_mod_id)
    if result is not None and not result.error and not result.asi_staged:
        result.asi_staged = _stage_asi_files(
            folder_path, deltas_dir, keep_source=True)
    return result


def _import_folder_contents(
    folder_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """The game-file half of import_from_folder."""
    mod_name = folder_path.name

    # Check for Crimson Browser format and convert if needed.
    # trust_symlinks=True: the user picked this local folder, so a
    # mod file that's a symlink to its real target elsewhere on the
    # filesystem (e.g. RoGreat's Nix-derivation outputs in PR #123)
    # is a legitimate reference and must be followed rather than
    # treated as a symlink-escape attack. Archive-extraction call
    # sites keep the default (False) — see convert_to_paz_mod's
    # docstring for the threat-model distinction.
    manifest = detect_crimson_browser(folder_path)
    if manifest is not None:
        cb_base_raw = manifest.get("_base_dir")
        cb_base = Path(cb_base_raw) if cb_base_raw is not None else folder_path
        cb_name = _pick_cb_display_name(manifest.get("id"), mod_name)
        modinfo = _read_modinfo(folder_path)
        if modinfo and modinfo.get("name"):
            cb_name = modinfo["name"]
        with import_staging_dir(game_dir) as cb_tmp:
            cb_work = Path(cb_tmp) / "_cb_converted"
            try:
                converted = convert_to_paz_mod(
                    manifest, game_dir, cb_work, trust_symlinks=True,
                    config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _truncated_texture_result(cb_name, e, existing_mod_id)
            if converted is not None:
                cb_result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, cb_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=folder_path)
                cb_result = _register_partial_patches_into_result(
                    cb_base, cb_result, cb_name, modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=folder_path)
                # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
                # mod plus a shop JSON at the root), .field.json files, and
                # the names of what stays out.
                _note_left_out_archives(manifest, cb_result)
                return _finish_compound_import(
                    folder_path, game_dir, db, snapshot, deltas_dir, cb_result,
                    used=_overlay_parts(manifest),
                    left=manifest.get("_left_out", ()))
            if _scan_xml_patches(cb_base):
                cb_result = ModImportResult(cb_name)
                cb_result = _register_partial_patches_into_result(
                    cb_base, cb_result, cb_name, modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=folder_path)
                # The rest of the archive: byte-patch JSONs (Lightsaber: a CB
                # mod plus a shop JSON at the root), .field.json files, and
                # the names of what stays out.
                _note_left_out_archives(manifest, cb_result)
                return _finish_compound_import(
                    folder_path, game_dir, db, snapshot, deltas_dir, cb_result,
                    used=_overlay_parts(manifest),
                    left=manifest.get("_left_out", ()))

    # Check for loose file mod (mod.json + files/ directory).
    # trust_symlinks=True: same reasoning as the CB branch above —
    # user-selected folder, symlinks inside it are trusted local
    # references.
    loose_candidates = _find_loose_file_candidates(folder_path, max_depth=5)
    if len(loose_candidates) > 1:
        logger.info(
            "Found %d loose file variants in folder, picker needed",
            len(loose_candidates),
        )
        mv_result = ModImportResult(mod_name)
        mv_result.error = _format_multi_variant_loose_error(
            loose_candidates, "folder")
        return mv_result
    lfm = loose_candidates[0] if len(loose_candidates) == 1 else None
    if lfm is not None:
        lfm_base_raw = lfm.get("_base_dir")
        lfm_base = Path(lfm_base_raw) if lfm_base_raw is not None else folder_path
        mi = lfm.get("_modinfo", {})
        mi_title = mi.get("title") or mi.get("name")
        lfm_name = mi_title or mod_name
        lfm_modinfo = {
            "name": mi_title, "version": mi.get("version"),
            "author": mi.get("author"), "description": mi.get("description"),
            "force_inplace": mi.get("force_inplace"),
            "conflict_mode": mi.get("conflict_mode"),
            "target_language": mi.get("target_language"),
        }
        with import_staging_dir(game_dir) as lfm_tmp:
            lfm_work = Path(lfm_tmp) / "_lfm_converted"
            try:
                converted = convert_to_paz_mod(
                    lfm, game_dir, lfm_work, trust_symlinks=True,
                    config=_cfg_for(db))
            except TruncatedTextureError as e:
                return _truncated_texture_result(lfm_name, e, existing_mod_id)
            if converted is not None:
                lfm_result = _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, lfm_name,
                    existing_mod_id=existing_mod_id, modinfo=lfm_modinfo,
                    source_archive_dir=folder_path)
                _note_left_out_archives(lfm, lfm_result)
                lfm_result = _register_partial_patches_into_result(
                    lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=folder_path)
                return _finish_compound_import(
                    folder_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                    used=_overlay_parts(lfm), left=lfm.get("_left_out", ()))
            if _scan_xml_patches(lfm_base):
                lfm_result = ModImportResult(lfm_name)
                lfm_result = _register_partial_patches_into_result(
                    lfm_base, lfm_result, lfm_name, lfm_modinfo, db, deltas_dir,
                    existing_mod_id=existing_mod_id, source_root=folder_path)
                return _finish_compound_import(
                    folder_path, game_dir, db, snapshot, deltas_dir, lfm_result,
                    used=_overlay_parts(lfm), left=lfm.get("_left_out", ()))

    # C1: compound layout detection. Issue #34 (kori228, Character
    # Creator - Female and Male) — a bodytype preset folder shipped
    # NNNN/0.paz mesh data AND a sibling FemaleAnimations.json. The
    # old flow short-circuited on JSON presence and silently dropped
    # the preset data. If we see NNNN/0.paz siblings alongside the
    # .json, import the PAZ-dir mod as primary and defer the JSONs
    # to _import_sibling_json_patches (same pattern CB-mode uses).
    _is_compound_layout = _bundled_paz_root(folder_path) is not None

    # Check for JSON byte-patch format in folder — use ENTR deltas.
    # When the folder has MULTIPLE valid JSONs (Trust Me main + Pet
    # Abyss Gear, bundled packs), import each as its own mod so the
    # user can toggle them independently. Only the first is returned
    # to the caller as the primary result; the rest are logged and
    # appear in the mod list after this function returns.
    from cdumm.engine.json_patch_handler import (
        detect_json_patches_all, import_json_as_entr,
    )
    jp_list = detect_json_patches_all(folder_path)
    jp_notes: list[tuple[dict, str]] = []
    if jp_list and _is_compound_layout:
        logger.info(
            "Compound layout: %d JSON patch(es) + NNNN/0.paz siblings "
            "in %s. Importing PAZ-dir mod as primary; JSON siblings "
            "will be deferred to sibling-import after.",
            len(jp_list), folder_path.name)
        # Fall through to the PAZ-dir flow below. After that
        # completes we invoke _import_sibling_json_patches so the
        # JSON patches land as their own separate mods.
        jp_list = []  # prevent JSON-only branch below from firing
    if jp_list:
        if len(jp_list) > 1:
            logger.info(
                "Folder '%s' contains %d JSON patches — importing each "
                "as a separate mod", folder_path.name, len(jp_list))
        # Import the first as the primary result we return
        primary_result = None

        def _jp_rel(jp: dict) -> str:
            return Path(jp["_json_path"]).relative_to(folder_path).as_posix()

        # The JSON an installed card came from goes first; the others
        # keep the cards an earlier import gave them.
        jp_list, place = _place_json_patches(
            db, folder_path, jp_list, existing_mod_id)
        claims, own_gone = place.claims, place.main is None
        jp_cards: list[tuple[str, str, int | None, str | None]] = []
        used_sources: list[Path] = []
        for idx, jp_data in enumerate(jp_list):
            have = claims.get(_jp_rel(jp_data)) or mod_companions.Claim()
            if have.removed:
                jp_notes.append((jp_data, "you removed its card"))
                continue
            jp_name = _json_mod_display_name(
                jp_data, jp_data["_json_path"].stem)
            jp_modinfo = _json_mod_modinfo(jp_data)
            # The first JSON reuses the existing_mod_id (when
            # re-importing), an extra one the card it already has.
            target_id = (existing_mod_id if idx == 0 and not own_gone
                         else have.mod_id)
            try:
                entr_result = import_json_as_entr(
                    jp_data, game_dir, db, deltas_dir, jp_name,
                    existing_mod_id=target_id, modinfo=jp_modinfo)
            except NotAMod as e:
                if len(jp_list) == 1:
                    raise
                jp_notes.append((jp_data, e.why))
                continue
            if entr_result is None:
                why = ("the game has no file it patches, or it couldn't "
                       "be read")
                jp_notes.append((jp_data, why))
                continue
            if entr_result.get("version_mismatch"):
                if idx == 0:
                    result = ModImportResult(jp_name)
                    game_ver = entr_result.get("game_version", "unknown")
                    mismatched = entr_result.get("mismatched", 0)
                    result.error = (
                        f"This mod is incompatible with the current game version. "
                        f"{mismatched} byte patches don't match. The game data has "
                        f"changed since this mod was created (mod targets version "
                        f"{game_ver}). The mod author needs to update it."
                        + _still_installed_note(existing_mod_id))
                    primary_result = result
                else:
                    logger.warning(
                        "Skipping bundled JSON '%s' — version mismatch",
                        jp_data["_json_path"].name)
                    why = "its byte patches don't match this game version"
                    jp_notes.append((jp_data, why))
                continue
            if not entr_result["changed_files"]:
                if idx == 0:
                    result = ModImportResult(jp_name)
                    result.error = (
                        "This mod's changes are already present in your game files. "
                        "Nothing to apply.")
                    primary_result = result
                else:
                    why = "none of its patches changes the game's files"
                    jp_notes.append((jp_data, why))
                continue
            result = ModImportResult(jp_name)
            result.mod_id = entr_result.get("mod_id")
            jp_cards.append((_jp_rel(jp_data), jp_name, result.mod_id,
                             have.old_file))
            result.changed_files = entr_result["changed_files"]
            if jp_data.get("patches"):
                _store_json_patches(db, result, jp_data, game_dir)
            if idx == 0 or primary_result is None:
                primary_result = result
            else:
                logger.info(
                    "Bundled JSON '%s' imported as separate mod '%s' "
                    "(%d files changed)",
                    jp_data["_json_path"].name, jp_name,
                    len(result.changed_files))
                if result.info:
                    _add_note(primary_result,
                              f"{jp_data['_json_path'].name}: {result.info}")
            # Sibling raw-file replacements: same shape as the
            # import_from_zip branch (lines 3001-3037). v3.2.15's
            # original fix only patched the zip path; folder-drops
            # of the same mod (crewny23 mod 1543 extracted)
            # silently dropped the loose-file iteminfo.pabgb so
            # users got weapons but no armor. Hot regression
            # reported by niyaruza + IIIF0RERUNNER 2026-05-10.
            _jp_mod_id = entr_result.get("mod_id")
            if _jp_mod_id is not None:
                sibling_matches = _files_beside_json(
                    folder_path, game_dir, result)
                sibling_matches, _paloc_problems = (
                    _vet_loose_string_tables(sibling_matches))
                _note_refused_string_tables(result, _paloc_problems)
                used_sources += [m[1] for m in sibling_matches]
                if sibling_matches:
                    added = _persist_raw_match_deltas(
                        _jp_mod_id, sibling_matches, db, deltas_dir)
                    db.connection.commit()
                    logger.info(
                        "JSON byte-patch mod %d (folder import) also "
                        "imported %d sibling raw-file "
                        "replacement(s): %s",
                        _jp_mod_id, len(added), added)
                    result.changed_files = list(
                        result.changed_files) + added
                    _keep_card_files(
                        db, deltas_dir, result, folder_path,
                        [m[1].relative_to(folder_path).as_posix()
                         for m in sibling_matches])
        if primary_result is not None:
            pid = existing_mod_id or primary_result.mod_id
            if existing_mod_id:
                primary_result.companions_of = existing_mod_id
                primary_result.primary_gone = own_gone
                primary_result.primary_unsure = place.unsure
            for rel, title, card, old_file in jp_cards:
                mod_companions.record(db, pid, mod_companions.JSON, rel,
                                      title, card, old_file)
                _add_note(primary_result, mod_companions.replace_part(
                    db, claims.get(rel) or mod_companions.Claim()))
            for jp, _why in jp_notes:
                have = claims.get(_jp_rel(jp)) or mod_companions.Claim()
                if have.mod_id is None and not have.removed:
                    mod_companions.record(
                        db, pid, mod_companions.JSON, _jp_rel(jp),
                        _json_mod_display_name(jp, jp["_json_path"].stem),
                        None, have.old_file, refused=True)
            db.connection.commit()
            for jp in jp_list:
                _found(primary_result, mod_companions.JSON, _jp_rel(jp),
                       claims.get(_jp_rel(jp)))
            if jp_notes and not primary_result.error:
                _add_note(primary_result, (
                    f"{len(jp_notes)} JSON patch file(s) in this folder were "
                    f"not imported: " + _short_list(
                        f"{jp['_json_path'].name} ({why})"
                        for jp, why in jp_notes) + "."))
            if not primary_result.error:
                return _finish_compound_import(
                    folder_path, game_dir, db, snapshot, deltas_dir,
                    primary_result, used=used_sources, byte_patches=False)
            return primary_result

    # Format 3 (field-names) detection — same fix as
    # import_from_zip. detect_json_patches_all only matches files
    # with a 'patches' array; Format 3 uses 'intents' and falls
    # through. Catch it here before texture/PAZ scans so the user
    # gets the Format 3 importer's specific error.
    from cdumm.engine.json_patch_handler import is_natt_format_3
    f3_jsons = [p for p in folder_path.rglob("*.json")
                if is_natt_format_3(p)]
    # #241: defer a lone Format 3 JSON (don't short-circuit) when the
    # folder ALSO bundles a standalone NNNN/0.paz mod, or the PAZ model
    # data is silently dropped. Re-imported as a sibling after the PAZ-dir
    # mod lands. Format 3 analogue of the #34 compound guard.
    # Several of them are imported the same way (_finish_pack_import).
    _archive_root = folder_path
    if _bundled_paz_root(folder_path) is not None:
        f3_jsons = []
    if len(f3_jsons) == 1:
        return _import_lone_format3(
            folder_path, f3_jsons[0], game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id)
    if len(f3_jsons) > 1:
        result = ModImportResult(mod_name)
        f3_pack = _scan_format3_variant_pack(folder_path)
        if f3_pack:
            # One card with a cog, as from a zip/7z/rar. The window lets the
            # user pick first where the versions are all the folder holds.
            mv = _import_format3_variant_pack_as_multi(
                f3_pack, Path(mod_name), game_dir, db, deltas_dir,
                existing_mod_id=existing_mod_id)
            if mv is not None:
                _import_files_beside_format3(
                    folder_path, game_dir, db, snapshot, deltas_dir, mv,
                    mod_name)
                return mv
            ids = ", ".join(vid for _, vid in f3_pack)
            result.error = (
                f"This folder contains {len(f3_pack)} variants of "
                f"one Format 3 mod ({ids}). Import only the specific "
                f"variant JSON you want."
            )
            return result
        # Not a variant pack: import each Format 3 mod as its own row
        # instead of rejecting the bundle (#154).
        return _import_format3_bundle(
            f3_jsons, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id, root=folder_path,
            archive_name=mod_name)

    # Check for DDS texture mod (folder of .dds files, no PAZ/PAMT)
    tex_info = detect_texture_mod(folder_path)
    if tex_info is not None:
        with import_staging_dir(game_dir) as tex_tmp:
            tex_work = Path(tex_tmp) / "_tex_converted"
            try:
                converted = convert_texture_mod(tex_info, game_dir, tex_work)
            except TruncatedTextureError as e:
                return _truncated_texture_result(
                    tex_info.get("name", mod_name), e, existing_mod_id)
            if converted is not None:
                tex_name = tex_info.get("name", mod_name)
                modinfo = _read_modinfo(folder_path)
                if modinfo and modinfo.get("name"):
                    tex_name = modinfo["name"]
                return _process_extracted_files(
                    converted, game_dir, db, snapshot, deltas_dir, tex_name,
                    existing_mod_id=existing_mod_id, modinfo=modinfo, source_archive_dir=folder_path)

    # Check if folder contains scripts instead of game files
    scripts = list(folder_path.glob("*.bat")) + list(folder_path.glob("*.py"))
    if scripts and not _match_game_files(folder_path, game_dir, snapshot):
        result = ModImportResult(folder_path.name)
        result.error = (
            f"'{folder_path.name}' is a standalone script/tool, not a CDUMM mod. "
            "Run it directly if you need the tool, or drop the .py/.bat file "
            "individually if it's a CDUMM script mod."
        )
        return result

    # Detect variant folders: parent folder has multiple subdirectories each
    # containing their own 0.paz + 0.pamt (e.g., FatStacks2x/, FatStacks10x/).
    # Find the best single variant to import.
    variant = _find_best_variant(folder_path)
    if variant:
        logger.info("Multi-variant mod detected, using variant: %s", variant.name)
        folder_path = variant
        mod_name = f"{folder_path.parent.name} ({variant.name})"
    else:
        # Single-variant mods may wrap content in '<ModName>/files/NNNN/' or
        # similar. Descend through unambiguous single-subdir wrappers until we
        # find the folder that directly contains the NNNN game directories.
        wrapped = _first_numbered_parent(folder_path)
        if wrapped is not None and wrapped != folder_path:
            logger.info("Descending wrapper folder: %s -> %s",
                        folder_path.name, wrapped.relative_to(folder_path))
            folder_path = wrapped

    # Read mod metadata from modinfo.json if present
    modinfo = _read_modinfo(folder_path)
    if modinfo and modinfo.get("name"):
        mod_name = modinfo["name"]

    refused = _refuse_short_loose_textures(
        folder_path, mod_name, existing_mod_id)
    if refused is not None:
        return refused

    result = _process_extracted_files(
        folder_path, game_dir, db, snapshot, deltas_dir, mod_name,
        existing_mod_id=existing_mod_id, modinfo=modinfo)
    if jp_notes and (result.error or "").startswith(_NO_MOD_FOUND):
        result.error = "Nothing in this folder can be installed: " + (
            _short_list(f"{jp['_json_path'].name} ({why})"
                        for jp, why in jp_notes)
            + "." + _still_installed_note(existing_mod_id))

    # Second pass: import loose game files not matched by _match_game_files.
    # Only runs for mixed-format mods (standalone PAZ dirs + loose files).
    loose_left: list[Path] = []
    if (result.changed_files and not result.error
            and result.mod_id is not None and _has_standalone_paz(folder_path)):
        loose_left = _import_remaining_loose_files(
            folder_path, game_dir, db, snapshot, deltas_dir, result)

    # Register XML / CSS / HTML partial-patch files. Mirrors the block
    # at the end of _import_from_extracted (7z/rar path) so folder
    # drops of *.xml.patch / *.css.patch / *.html.patch mods are not
    # rejected as unsupported.
    result = _register_partial_patches_into_result(
        folder_path, result, mod_name, modinfo, db, deltas_dir,
        existing_mod_id=existing_mod_id)

    # What the archive holds next to the pack: byte-patch JSONs (#34) and
    # Format 3 files (#241) become cards of their own, so the user can
    # toggle them independently.
    result = _finish_pack_import(
        _archive_root, game_dir, db, snapshot, deltas_dir, result,
        loose_left)

    _warn_on_stale_ui_dialect(folder_path, game_dir, result)

    return result


def _first_numbered_parent(root: Path, max_depth: int = 4) -> Path | None:
    """Return the directory that directly contains an NNNN 4-digit subfolder.

    Walks down from ``root`` through single-subdir wrappers (e.g. ``files/``)
    up to ``max_depth`` levels. Stops as soon as any NNNN child is found.
    Returns None if no numbered dir is reachable without branching.
    """
    import re as _re
    current = root
    for _ in range(max_depth):
        if not current.is_dir():
            return None
        subdirs = [c for c in current.iterdir() if c.is_dir()]
        for c in subdirs:
            if _re.match(r"^\d{4}$", c.name):
                return current
        # Only descend through unambiguous single-subdir wrappers
        if len(subdirs) == 1:
            current = subdirs[0]
            continue
        return None
    return None


def _bundled_paz_root(root: Path) -> Path | None:
    """Return the directory that directly holds a standalone ``NNNN/0.paz``
    mod (searching ``root`` and single-subdir wrappers), else ``None``.

    Detects *compound* archives that bundle a PAZ-dir model/mesh mod
    alongside a sibling JSON patch. Example: Female Armor Module (Nexus
    3029) ships ``0036/0.paz`` (the armor-model swap) + ``meta/0.papgt``
    next to a Format 3 icons JSON, all under a ``Female Armor Module/``
    wrapper. The Format 3 branch used to short-circuit on the JSON and
    silently drop the PAZ half — icons changed in-game but the models did
    not (GitHub #241). ``_first_numbered_parent`` already handles the
    wrapper descent, so reuse it and confirm the numbered dir actually
    carries a ``0.paz``.
    """
    base = _first_numbered_parent(root) or root
    try:
        for d in base.iterdir():
            if (d.is_dir() and d.name.isdigit() and len(d.name) == 4
                    and (d / "0.paz").exists()):
                return base
    except OSError:
        pass
    return None


#: files a mod archive carries for people, not the game
_F3_DOC_SUFFIXES = frozenset({
    ".txt", ".md", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".bmp", ".url", ".html", ".htm", ".rtf", ".log", ".ini", ".nfo"})


def _f3_left_behind(root: Path, f3_json: Path) -> list[str]:
    """Game files an archive ships next to its one Format 3 JSON, which
    the Format 3 import doesn't install (paths relative to ``root``)."""
    out = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p == f3_json or "_asi_staging" in p.parts:
            continue
        if p.name.lower() in _SKIP_LOOSE_FILES \
                or p.suffix.lower() in _F3_DOC_SUFFIXES \
                or p.suffix.lower() in (".asi", ".addon64", ".dll"):
            continue
        out.append(p.relative_to(root).as_posix())
    return out


def _f3_with_left_behind(root: Path, f3_json: Path, res, *,
                         left: list[str] | None = None,
                         done: list[str] | None = None,
                         why: dict[str, str] | None = None):
    """``res`` (a lone Format 3 JSON's import) with a note, first, naming the
    game files the archive or folder ``root`` carries that weren't
    installed, so none is dropped unseen. ``left`` (default: every game
    file ``_f3_left_behind`` finds) are the ones not installed, ``why``
    says why for some of them, and ``done`` are lines saying what was
    installed of the rest."""
    if left is None:
        left = _f3_left_behind(root, f3_json)
    if res is None or res.error or not (left or done):
        return res
    parts = list(done or [])
    if left:
        parts.append(_f3_left_behind_note(left, why or {}))
    note = "\n".join(parts)
    res.info = f"{note}\n\n{res.info}" if res.info else note
    logger.warning("%s", note)
    return res


def _f3_left_behind_note(left: list[str],
                         why: dict[str, str] | None = None) -> str:
    """What the user is told about the files ``_f3_left_behind`` found
    and the import didn't install (``why``: the reason, by file)."""
    why = why or {}
    shown = _short_list(f + (f" ({why[f]})" if f in why else "")
                        for f in left)
    return (f"This archive also carries {len(left)} game file(s) next to its "
            f"Format 3 file, and they were not installed: {shown}.")


def _import_lone_format3(root: Path, f3_json: Path, game_dir: Path,
                         db: Database, snapshot: SnapshotManager,
                         deltas_dir: Path,
                         existing_mod_id: int | None = None):
    """Import the one Format 3 JSON of the archive or folder ``root``
    with the game files it carries next to it.

    A whole game 2.06+ data table (body and header) is turned into
    Format 3 intents against the installed game's table
    (``shipped_table_207.translate``) and imported with the mod's own
    intents, as one more target of the same mod. Any other file that is
    a file of the game's archives is installed as a file of the mod
    (like a loose-file mod's). What isn't installed is named, with why.

    An update of a mod that had more parts finds the card the file came
    from (_import_format3_bundle).
    """
    if mod_companions.has_companions(db, existing_mod_id):
        return _import_format3_bundle(
            [f3_json], game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id, root=root, archive_name=root.name)
    left = [f for f in _f3_left_behind(root, f3_json)
            if _looks_like_game_file(f)]
    if not left:
        res = import_from_natt_format_3(
            json_path=f3_json, game_dir=game_dir, db=db, snapshot=snapshot,
            deltas_dir=deltas_dir, existing_mod_id=existing_mod_id)
        _note_unused(res, root)
        return res
    done: list[str] = []
    why: dict[str, str] = {}
    targets, used = _shipped_tables_as_targets(root, left, game_dir, done,
                                               why)
    stage = None
    json_path = f3_json
    if targets:
        try:
            with open(f3_json, encoding="utf-8-sig") as f:
                doc = json.load(f)
            if "targets" not in doc:
                doc["targets"] = [{"file": doc.pop("target"),
                                   "intents": doc.pop("intents", [])}]
            doc["targets"].extend(targets)
            stage = Path(tempfile.mkdtemp(prefix="cdumm_f3_tables_"))
            json_path = stage / f3_json.name
            json_path.write_text(json.dumps(doc, ensure_ascii=False),
                                 encoding="utf-8")
        except (OSError, ValueError, KeyError, TypeError,
                AttributeError) as e:
            # The Format 3 import itself names a file it can't read.
            logger.warning("shipped tables not added to %s: %s",
                           f3_json.name, e)
            for f in used:
                why[f] = f"CDUMM couldn't add it to the Format 3 file: {e}"
            used = set()
            json_path = f3_json
    try:
        res = import_from_natt_format_3(
            json_path=json_path, game_dir=game_dir, db=db, snapshot=snapshot,
            deltas_dir=deltas_dir, existing_mod_id=existing_mod_id)
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
    if json_path != f3_json and (res is None or res.error):
        # The tables' intents must never cost the mod its own import.
        err = getattr(res, "error", None) or "the import failed"
        logger.warning("%s with its shipped tables: %s", f3_json.name, err)
        for f in used:
            why[f] = f"the Format 3 file with this table's intents: {err}"
        used = set()
        done = [d for d in done if not d.startswith(tuple(why))]
        res = import_from_natt_format_3(
            json_path=f3_json, game_dir=game_dir, db=db, snapshot=snapshot,
            deltas_dir=deltas_dir, existing_mod_id=existing_mod_id)
    if res is None or res.error or res.mod_id is None:
        return res
    rest = [f for f in left if f not in used]
    files, installed = _install_loose_game_files(
        root, rest, res.mod_id, game_dir, db, deltas_dir, why)
    if files:
        res.changed_files = list(res.changed_files or []) + files
        done.append(f"Installed with it: {len(files)} game file(s) the "
                    f"archive carries ({'; '.join(files[:6])}"
                    + (f"; and {len(files) - 6} more" if len(files) > 6
                       else "") + ").")
        used |= installed
    _res, added, installed = _install_new_game_files(
        root, [f for f in rest if why.get(f) == NO_SUCH_FILE], res.mod_id,
        res.name, game_dir, db, snapshot, deltas_dir, why)
    if added:
        res.changed_files = list(res.changed_files or []) + added
        done.append(_new_files_note(added))
        used |= installed
    _keep_card_files(db, deltas_dir, res, root,
                     [f for f in rest if f in used])
    _note_unused(res, root)
    return _f3_with_left_behind(
        root, f3_json, res, left=[f for f in left if f not in used],
        done=done, why=why)


def _shipped_tables_as_targets(root: Path, left: list[str], game_dir: Path,
                               done: list[str], why: dict[str, str]
                               ) -> tuple[list[dict], set[str]]:
    """Format 3 targets for the whole game 2.06+ tables among ``left``
    (``shipped_table_207``), the files they came from, and a line per
    table in ``done`` (or the reason in ``why``)."""
    from cdumm.archive.table_ext import (
        header_path_for,
        is_body_path,
    )
    from cdumm.engine import format3_206
    from cdumm.engine.runtime_apply import dlc_only_missing
    from cdumm.engine.shipped_table_207 import as_target, translate
    targets: list[dict] = []
    used: set[str] = set()
    lefts = set(left)
    for rel in left:
        if not is_body_path(rel):
            continue
        stem = format3_206.table_stem(rel)
        hrel = header_path_for(rel)
        if not format3_206.listed(stem.split(".", 1)[0]):
            continue
        halves = [r for r in (rel, hrel) if r in lefts]
        try:
            from cdumm.engine.v2_to_format3 import _load_vanilla_table
            vb = _load_vanilla_table(Path(game_dir), f"{stem}.pabgb")
            vh = _load_vanilla_table(Path(game_dir), f"{stem}.pabgh")
        except Exception as e:  # noqa: BLE001 - named to the user
            vb = vh = None
            logger.debug("shipped table %s: game table not read: %s",
                         stem, e)
        if vb is None or vh is None:
            why.update(dict.fromkeys(halves, dlc_only_missing(
                game_dir, stem) if format3_206.dlc_only(stem) else (
                f"the game's own {stem} table couldn't be read")))
            continue
        policy = format3_206.policy_for(stem, vb, vh)
        if policy is None:
            # Not a 2.06+ table this build pins (an older game keeps the
            # shipped pair out as before).
            continue
        game = format3_206.game_label(game_dir, policy=policy)
        try:
            shipped = translate(stem, vb, vh, (root / rel).read_bytes(),
                                (root / hrel).read_bytes()
                                if hrel in halves else None, game=game)
        except Exception as e:
            logger.exception("shipped table %s not translated", rel)
            why.update(dict.fromkeys(halves, f"CDUMM couldn't read it: {e}"))
            continue
        if shipped.why:
            why.update(dict.fromkeys(halves, shipped.why))
            continue
        used |= set(halves)
        done.append(f"{rel}: {shipped.summary(game)}.")
        if shipped.intents:
            targets.append(as_target(shipped, rel))
    return targets, used


def _options(root: Path, by_path: dict[str, list[str]],
             why: dict[str, str]) -> dict[str, str]:
    """``by_path``: the files (under ``root``) for each game path. The one
    to install for each path; where several differ they are options to
    choose from, so none is, and ``why`` says so for each."""
    out = {}
    for path, rels in by_path.items():
        if len({(root / r).read_bytes() for r in rels}) == 1:
            out[path] = rels[0]
            continue
        for r in rels:
            others = _short_list((x for x in rels if x != r), 2)
            why[r] = (f"an option: {others} is for the same game file; "
                      f"import the archive again with only the one you want")
    return out


def _without_options(root: Path, matches: list[tuple],
                     why: dict[str, str]) -> list[tuple]:
    """``matches`` without the files that are options (``_options``)."""
    from cdumm.engine.texture_lists import delta_name
    by_path: dict[str, list[str]] = {}
    rel = {id(m): m[1].relative_to(root).as_posix() for m in matches}
    for m in matches:
        # Two <list>__<suffix>.xml for one texture list are both wanted.
        path = delta_name(m[1].name, m[2].path).lower()
        by_path.setdefault(f"{m[2].paz_file}|{path}",
                           []).append(rel[id(m)])
    keep = set(_options(root, by_path, why).values())
    return [m for m in matches if rel[id(m)] in keep]


def _files_beside_json(root: Path, game_dir: Path,
                       result: ModImportResult) -> list[tuple]:
    """The files of the game's archives that ``root`` carries next to its
    byte-patch JSONs, without options; ``result.left_why`` names those."""
    matches = [m for m in _detect_raw_file_replacements_via_pamt(
        root, game_dir) if m[1].suffix.lower() != ".json"]
    return _without_options(root, matches, result.left_why)


def _loose_game_matches(root: Path, rels: list[str], game_dir: Path,
                        why: dict[str, str]
                        ) -> tuple[list[tuple], set[str]]:
    """The files among ``rels`` (under ``root``) that are files of the
    game's archives, as ``_persist_raw_match_deltas`` takes them, and the
    ``rels`` they came from; why the others aren't installed goes in
    ``why``. A data table goes on the card like any other file, and Apply
    turns it into Format 3 changes (``whole_tables``)."""
    todo = {r for r in rels if r not in why}
    for r in sorted(todo):
        if r.lower().endswith((".paz", ".pamt")):
            why[r] = ("an archive can't be installed together with loose "
                      "files; import its folder as a mod of its own")
        elif _is_partial_patch(root / r):
            why[r] = ("a partial patch isn't read next to a Format 3 file; "
                      "import it on its own")
    todo -= set(why)
    if not todo:
        return [], set()
    matches = [m for m in _detect_raw_file_replacements_via_pamt(
        root, game_dir) if m[1].relative_to(root).as_posix() in todo]
    found = {m[1].relative_to(root).as_posix() for m in matches}
    for r in todo - found:
        why[r] = NO_SUCH_FILE
    matches = _without_options(root, matches, why)
    found -= set(why)
    # A string table is served as is: the same check as next to any
    # other JSON mod (_vet_loose_string_tables). It keeps the matches in
    # order, so the ones it leaves out are found by walking both lists.
    vetted, problems = _vet_loose_string_tables(matches)
    kept, j = [], 0
    for m in matches:
        rel = m[1].relative_to(root).as_posix()
        if j < len(vetted) and vetted[j][0] == m[0] and vetted[j][2] is m[2]:
            kept.append(vetted[j])
            j += 1
            continue
        found.discard(rel)
        why[rel] = next((p.split(": ", 1)[-1] if p.startswith(m[0] + ": ")
                         else p for p in problems if m[0] in p),
                        "not a string table this game can read")
    return kept, found


def _install_new_game_files(
    root: Path, rels: Iterable[str], mod_id: int | None, name: str,
    game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, why: dict[str, str],
) -> tuple[ModImportResult | None, list[str], set[str]]:
    """Add the files ``rels`` (under ``root``) to the game as new ones
    (``new_game_files``), in an archive of mod ``mod_id``'s own, or of a
    new card called ``name`` without one. Returns the import's result,
    the game paths added and the ``rels`` they came from; ``why`` says
    what keeps the others out."""
    from cdumm.engine.new_game_files import Homes
    from cdumm.engine.texture_mod_handler import build_new_files_overlay
    rels = sorted(rels)
    if not rels:
        return None, [], set()
    homes = Homes(game_dir, {_name(r) for r in rels})
    found = {r: homes.find(r) for r in rels}
    by_path: dict[str, list[str]] = {}
    for rel, home in found.items():
        if home.why:
            why[rel] = home.why
        else:
            by_path.setdefault(home.path.lower(), []).append(rel)
    options: dict[str, str] = {}
    entries: list[tuple[str, Path, dict]] = [
        (found[r].path, root / r, found[r].options((root / r).stat().st_size))
        for r in _options(root, by_path, options).values()]
    why.update(options)
    if not entries:
        return None, [], set()
    used = {r for rs in by_path.values() for r in rs if r not in options}
    try:
        with import_staging_dir(game_dir) as tmp:
            stage = Path(tmp) / "new"
            stage.mkdir()
            built = build_new_files_overlay(
                entries, game_dir, stage, config=_cfg_for(db))
            if built is None or built[1] != len(entries):
                raise ValueError("CDUMM couldn't pack it")
            res = _process_extracted_files(
                stage, game_dir, db, snapshot, deltas_dir, name,
                existing_mod_id=mod_id, append=mod_id is not None)
        if res.error or res.mod_id is None or not res.changed_files:
            raise ValueError(res.error or "nothing was installed")
    except Exception as e:  # noqa: BLE001 - the rest of the mod stays
        db.connection.rollback()
        logger.warning("new files %s not installed: %s", sorted(used), e)
        why.update(dict.fromkeys(used, str(e)))
        return None, [], set()
    return res, [e[0] for e in entries], used


def _new_files_note(paths: list[str]) -> str:
    return (f"Added to the game as {len(paths)} new file(s): "
            f"{_short_list(paths)}. The game has none of these yet; if "
            f"they don't show up in it, check these paths.")


def _install_loose_game_files(root: Path, rels: list[str], mod_id: int,
                              game_dir: Path, db: Database, deltas_dir: Path,
                              why: dict[str, str]
                              ) -> tuple[list[str], set[str]]:
    """Install the files ``rels`` (under ``root``) that are files of the
    game's archives as files of mod ``mod_id``; say why in ``why`` for
    the rest. Returns the game paths installed and the ``rels`` they
    came from."""
    matches, found = _loose_game_matches(root, rels, game_dir, why)
    if not matches:
        return [], set()
    files = _persist_raw_match_deltas(mod_id, matches, db, deltas_dir)
    db.connection.commit()
    return files, found


def _find_best_variant(folder_path: Path) -> Path | None:
    """Detect if a folder contains multiple mod variants.

    Returns the best variant root, or None if not a multi-variant mod.
    Variants are either:
      - subdirectories each containing 0.paz + 0.pamt
      - subdirectories each containing at least one NNNN/ game directory
        (may be nested under e.g. ``<variant>/files/0000/``)

    When the variant wraps its content under an extra directory, the returned
    path is the inner folder that directly contains the NNNN/ subdirs — so the
    caller can treat it as a mod root without additional descent.
    """
    # Tier 1: variants with 0.paz + 0.pamt (original JSON MM style bundles)
    variants: list[Path] = []
    for sub in folder_path.iterdir():
        if not sub.is_dir():
            continue
        has_paz = list(sub.rglob("0.paz"))
        has_pamt = list(sub.rglob("0.pamt"))
        if has_paz and has_pamt:
            variants.append(sub)

    if len(variants) >= 2:
        variants.sort(key=lambda p: p.name)
        chosen = variants[-1]
        logger.info("Found %d PAZ variants: %s. Picking: %s",
                    len(variants), [v.name for v in variants], chosen.name)
        return chosen

    # Tier 2: variants by NNNN directory presence (Crimson Browser-style nests)
    nnnn_variants: list[tuple[Path, Path]] = []  # (variant_subdir, content_root)
    for sub in folder_path.iterdir():
        if not sub.is_dir():
            continue
        content_root = _first_numbered_parent(sub)
        if content_root is not None:
            nnnn_variants.append((sub, content_root))

    if len(nnnn_variants) >= 2:
        nnnn_variants.sort(key=lambda t: t[0].name)
        chosen_sub, chosen_root = nnnn_variants[-1]
        logger.info("Found %d NNNN variants: %s. Picking: %s (content root: %s)",
                    len(nnnn_variants),
                    [v.name for v, _ in nnnn_variants],
                    chosen_sub.name,
                    chosen_root.relative_to(folder_path))
        return chosen_root

    return None


@_checks_whole_tables
def import_from_script(
    script_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    allow_scripts: bool = False,
) -> ModImportResult:
    """Import a mod by running a script in a sandbox and capturing the diff.

    SECURITY GATE (audit finding C1/import, 2026-06-10): a script in
    a dropped archive is arbitrary code running with the user's full
    privileges; the sandbox is only a working directory, not a
    privilege boundary. Until v3.3.20, dragging an untrusted zip that
    contained a single .bat/.py auto-EXECUTED it with no consent
    dialog anywhere. Execution now requires the caller to pass
    ``allow_scripts=True``, which the GUI only does after the user
    explicitly confirms a "this mod wants to run a script" prompt.
    Without consent, the import returns a recognizable result the GUI
    turns into that prompt (``needs_script_consent``).
    """
    mod_name = script_path.stem
    result = ModImportResult(mod_name)

    if not (allow_scripts or _allow_scripts_flag):
        result.needs_script_consent = script_path.name
        result.error = (
            f"This mod wants to run a script ({script_path.name}). "
            f"CDUMM does not run mod scripts without your explicit "
            f"confirmation, because a script can do anything your "
            f"user account can."
        )
        return result

    with import_staging_dir(game_dir) as sandbox:
        sandbox_path = Path(sandbox)

        # Copy game files the script might modify into sandbox
        # Copy all PAZ/PAMT files (script might target any of them)
        for dir_name in [f"{i:04d}" for i in _GAME_DATA_DIR_RANGE]:
            src_dir = game_dir / dir_name
            if src_dir.exists():
                dst_dir = sandbox_path / dir_name
                dst_dir.mkdir(exist_ok=True)
                for f in src_dir.iterdir():
                    if f.is_file() and f.suffix.lower() in (".paz", ".pamt"):
                        shutil.copy2(f, dst_dir / f.name)

        # Copy meta directory
        meta_src = game_dir / "meta"
        if meta_src.exists():
            meta_dst = sandbox_path / "meta"
            shutil.copytree(meta_src, meta_dst)

        # Copy the script into sandbox
        shutil.copy2(script_path, sandbox_path / script_path.name)

        # Execute the script
        suffix = script_path.suffix.lower()
        _bat_metachars = set("%&|^<>!\r\n")
        if suffix == ".bat":
            if sys.platform != "win32":
                result.error = "Batch (.bat) scripts are only supported on Windows."
                return result
            if any(ch in _bat_metachars for ch in script_path.name):
                result.error = (
                    f"Refusing batch script with unsafe shell characters in "
                    f"filename: {script_path.name!r}"
                )
                return result
            cmd = ["cmd.exe", "/d", "/c", script_path.name]
        elif suffix == ".py":
            if not getattr(sys, "frozen", False):
                cmd = [sys.executable, script_path.name]
            else:
                cmd = [*python3_launcher_command(), script_path.name]
        else:
            result.error = f"Unsupported script type: {suffix}"
            return result

        try:
            run_kwargs: dict = {
                "cwd": str(sandbox_path),
                "timeout": SCRIPT_TIMEOUT,
                "capture_output": True,
                "text": True,
            }
            if sys.platform == "win32":
                run_kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(cmd, **run_kwargs)
            if proc.returncode != 0:
                logger.warning("Script exited with code %d: %s", proc.returncode, proc.stderr[:500])
        except subprocess.TimeoutExpired:
            result.error = f"Script timed out after {SCRIPT_TIMEOUT} seconds"
            return result
        except Exception as e:
            result.error = f"Script execution failed: {e}"
            return result

        # Now diff the sandbox against vanilla
        result = _process_sandbox_diff(sandbox_path, game_dir, db, snapshot, deltas_dir, mod_name)

    return result


@_checks_whole_tables
def import_from_bsdiff(
    patch_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path
) -> ModImportResult:
    """Import a mod distributed as a bsdiff patch file.

    The target is the file the patch's name encodes (``0035_0.paz.bsdiff``
    for ``0035/0.paz``), else the one game file that could be its source:
    long enough for every span the patch reads, and close to the output
    size. Refused when that file is too short to be the source, or when
    several files could be.
    """
    import struct
    import bsdiff4

    mod_name = patch_path.stem
    result = ModImportResult(mod_name)

    delta_bytes = patch_path.read_bytes()

    # Validate it's actually a bsdiff
    if not delta_bytes[:8] == b"BSDIFF40":
        result.error = "Not a valid bsdiff4 patch file."
        return result

    # The output size is the header's third number (offset 24, after the
    # control and diff block lengths). Offset 16, read here before, is the
    # compressed diff block's length, so the size window below kept only
    # files about that small.
    if len(delta_bytes) < 32:
        result.error = "This bsdiff patch is damaged (truncated header)."
        return result
    new_size = struct.unpack("<q", delta_bytes[24:32])[0]
    logger.info("bsdiff patch '%s': expected output size = %d bytes", mod_name, new_size)

    # bsdiff4.patch never checks its source: given the wrong file it
    # still "succeeds", so the first file that patched used to be taken.
    # A BSDIFF40 patch carries no checksum of its source, but it does say
    # how much of it it reads: a file shorter than that isn't the source.
    from cdumm.engine.delta_engine import bsdiff_min_source_size
    try:
        min_source = bsdiff_min_source_size(delta_bytes)
    except ValueError as e:
        result.error = f"This bsdiff patch is damaged ({e})."
        return result

    cursor = db.connection.execute("SELECT file_path, file_size FROM snapshots")
    candidates = cursor.fetchall()

    def _size_of(file_path: str, file_size) -> int | None:
        if file_size is not None:
            return int(file_size)
        try:
            return (game_dir / file_path.replace("/", os.sep)).stat().st_size
        except OSError:
            return None

    target_path = None

    # Try filename-encoded path first (e.g., "0035_0.paz.bsdiff" → "0035/0.paz").
    # The stem already lacks ".bsdiff"; stripping one more extension, as
    # this did before, turned "0035_0.paz" into "0035/0", which names no
    # file, so this route never matched.
    encoded_path = patch_path.stem.replace("_", "/")
    for file_path, file_size in candidates:
        if file_path != encoded_path:
            continue
        size = _size_of(file_path, file_size)
        if size is not None and size < min_source:
            result.error = (
                f"This patch is for {file_path}, but it was made from "
                f"another version of that file: it reads {min_source:,} "
                f"bytes of it and your game's copy is {size:,} bytes. "
                f"Get a version of the mod made for your game version.")
            return result
        if not (game_dir / file_path.replace("/", os.sep)).exists():
            # The patch names its target; another file that happens to
            # fit is not it.
            result.error = (
                f"This patch is for {file_path}, which is missing from your "
                f"game folder. Verify the game files in Steam, then import "
                f"the patch again.")
            return result
        target_path = file_path
        logger.info("bsdiff target found by filename: %s", target_path)
        break

    # Otherwise every game file that could be the source. Only one may be:
    # with two or more there is no telling which the author used.
    if target_path is None:
        logger.info("Filename match failed, checking %d snapshot files...", len(candidates))
        fits: list[str] = []
        for file_path, file_size in candidates:
            size = _size_of(file_path, file_size)
            if size is None or size < min_source:
                continue
            # bsdiff patches typically produce output close to the
            # original size
            if abs(size - new_size) > size * 0.5:
                continue
            if not (game_dir / file_path.replace("/", os.sep)).exists():
                continue
            fits.append(file_path)
        if len(fits) > 1:
            shown = ", ".join(sorted(fits)[:5])
            if len(fits) > 5:
                shown += f" and {len(fits) - 5} more"
            result.error = (
                f"CDUMM can't tell which game file this patch is for: "
                f"{len(fits)} files could be its source ({shown}), and a "
                f"bsdiff patch doesn't record which one it was made from. "
                f"Rename the patch after its target with / written as _ "
                f"(for example 0035_0.paz.bsdiff for 0035/0.paz), then "
                f"import it again.")
            return result
        if fits:
            target_path = fits[0]
            logger.info("bsdiff target found by elimination: %s", target_path)

    if target_path is None:
        result.error = (
            "Could not find which game file this patch targets.\n\n"
            "The bsdiff patch didn't match any game file in the snapshot.\n"
            "Make sure your game files are verified through Steam."
        )
        return result

    # The patch applies to the vanilla file: the backup when there is one
    # (the game's copy may hold another mod's bytes), else the game's.
    from cdumm.engine.game_source import backup_file
    from cdumm.storage.config import Config as _Config
    vanilla_file = backup_file(
        get_cdmods_root(_Config(db) if db is not None else None, game_dir)
        / "vanilla", target_path)
    try:
        vanilla_bytes = (vanilla_file or game_dir / target_path).read_bytes()
        if len(vanilla_bytes) < min_source:
            raise ValueError(
                f"it reads {min_source:,} bytes of the file, which has "
                f"{len(vanilla_bytes):,}")
        patched_bytes = bsdiff4.patch(vanilla_bytes, delta_bytes)
    except Exception as e:  # noqa: BLE001 - bsdiff4 raises plain errors
        result.error = f"Applying this patch to {target_path} failed: {e}"
        return result

    # A patch made from another version of an index gives one that
    # doesn't parse (bsdiff4 can't tell). Archives have no such check.
    if target_path.endswith(".pamt"):
        from cdumm.engine.runtime_apply import _parse_pamt_bytes
        try:
            _parse_pamt_bytes(patched_bytes, full_paths=True)
        except Exception as e:  # noqa: BLE001 - any parse failure
            result.error = (
                f"This patch for {target_path} gives an archive index that "
                f"can't be read ({e}): it was made from another version "
                f"of that file. Get a version of the mod made for your "
                f"game version.")
            return result

    # Generate our own delta (vanilla → patched) so it goes through the
    # standard apply pipeline with proper byte-range tracking
    our_delta = generate_delta(vanilla_bytes, patched_bytes)
    byte_ranges = get_changed_byte_ranges(vanilla_bytes, patched_bytes)

    # Store mod in database
    priority = _next_priority(db)
    cursor = db.connection.execute(
        "INSERT INTO mods (name, mod_type, priority, source_path) VALUES (?, ?, ?, ?)",
        (prettify_mod_name(mod_name), "paz", priority, str(patch_path)),
    )
    mod_id = cursor.lastrowid

    safe_name = target_path.replace("/", "_") + ".delta"
    delta_dest = deltas_dir / str(mod_id) / safe_name
    save_delta(our_delta, delta_dest)

    for bs, be in byte_ranges:
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end) "
            "VALUES (?, ?, ?, ?, ?)",
            (mod_id, target_path, str(delta_dest), bs, be),
        )

    db.connection.execute(
        "INSERT OR REPLACE INTO mod_vanilla_sizes (mod_id, file_path, vanilla_size) "
        "VALUES (?, ?, ?)",
        (mod_id, target_path, len(vanilla_bytes)),
    )
    db.connection.commit()

    result.changed_files.append({
        "file_path": target_path,
        "delta_path": str(delta_dest),
        "byte_ranges": byte_ranges,
    })
    logger.info("bsdiff import: %s targets %s (%d byte ranges)",
                mod_name, target_path, len(byte_ranges))
    return result


def _import_format3_bundle(
    f3_jsons: list[Path], game_dir: Path, db: Database,
    snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
    root: Path | None = None, archive_name: str | None = None,
) -> ModImportResult:
    """Import an archive/folder holding several independent Format 3
    mods, one mod row per .json (GitHub #154).

    A bundle like CD QOL Suite (Nexus 1591) ships many unrelated
    Format 3 mods in one zip. CDUMM used to reject the whole thing and
    tell the user to import 19 files by hand. Importing each json as
    its own row lets the user enable what they want; any
    mutually-exclusive variant groups inside the bundle surface
    through CDUMM's normal same-target conflict detection.

    The first json is returned as the primary result (and reuses
    ``existing_mod_id`` on re-import, where that card came from it); the
    rest become additional mod rows, which a re-import updates too
    (``mod_companions``). A summary is attached to the primary result's
    ``info`` so the user sees the whole bundle landed.

    With ``root`` (the archive or folder) the game files it carries next
    to the JSONs are imported too, as a card named after ``archive_name``.
    """
    ordered = sorted(f3_jsons, key=lambda p: p.name.lower())

    def rel(p: Path) -> str:
        return p.relative_to(root).as_posix() if root is not None else p.name

    titles = {p: mod_companions.f3_title(p) for p in ordered}
    # The JSON the installed card came from goes first, on that card; where
    # it is gone, none of the others may take the card.
    place = mod_companions.place(
        db, existing_mod_id, mod_companions.F3,
        [(rel(p), titles[p]) for p in ordered])
    ordered.sort(key=lambda p: rel(p) != place.main)
    claims = place.claims
    primary: ModImportResult | None = None
    first_any: ModImportResult | None = None
    imported = 0
    failed: list[str] = []
    refused: list[tuple[Path, str | None]] = []
    removed: list[str] = []
    cards: list[tuple[Path, int, str | None]] = []
    for idx, jp in enumerate(ordered):
        have = claims.get(rel(jp)) or mod_companions.Claim()
        if have.removed:
            removed.append(jp.name)
            continue
        target_id = existing_mod_id if rel(jp) == place.main else have.mod_id
        try:
            res = import_from_natt_format_3(
                json_path=jp, game_dir=game_dir, db=db,
                snapshot=snapshot, deltas_dir=deltas_dir,
                existing_mod_id=target_id)
        except Exception as e:  # noqa: BLE001 — one bad json must not
            # abort the whole bundle.
            logger.error(
                "Format 3 bundle: '%s' failed to import: %s",
                jp.name, e, exc_info=True)
            failed.append(jp.name)
            continue
        if first_any is None:
            first_any = res
        if res.error:
            failed.append(jp.name + (
                " (its installed version stays)" if target_id else ""))
            if target_id is None:
                refused.append((jp, have.old_file))
        else:
            imported += 1
            if res.mod_id is not None:
                cards.append((jp, res.mod_id, have.old_file))
                if have.mod_id:
                    _refresh_companion_row(db, res.mod_id, jp, None,
                                           update=True)
            if primary is None:
                primary = res
            else:
                logger.info(
                    "Format 3 bundle: imported '%s' as a separate "
                    "mod row", jp.name)
    if primary is None:
        # Nothing imported cleanly — surface the first result so the
        # user sees a concrete error rather than a blank one.
        return first_any or ModImportResult("Format 3 bundle")

    pid = existing_mod_id or primary.mod_id
    if pid is not None:
        for jp, mod_id, old_file in cards:
            mod_companions.record(db, pid, mod_companions.F3, rel(jp),
                                  titles[jp], mod_id, old_file)
        for jp, old_file in refused:
            mod_companions.record(db, pid, mod_companions.F3, rel(jp),
                                  titles[jp], None, old_file, refused=True)
        with contextlib.suppress(Exception):
            db.connection.commit()
    for jp in ordered:
        _found(primary, mod_companions.F3, rel(jp), claims.get(rel(jp)))
    for jp, _mod_id, _old_file in cards:
        _add_note(primary, mod_companions.replace_part(
            db, claims.get(rel(jp)) or mod_companions.Claim()))
    if existing_mod_id:
        primary.companions_of = existing_mod_id
        primary.primary_gone = place.main is None
        primary.primary_unsure = place.unsure

    total = len(ordered)
    note = "" if total == 1 else (
        f"This archive bundled {total} Format 3 mods. {imported} were "
        f"imported as separate entries in the mod list. Enable the "
        f"ones you want; where a group offers multiple versions "
        f"(named \"Select One Version of ...\"), enable only one."
    )
    if failed:
        shown = ", ".join(failed[:5]) + (
            f", and {len(failed) - 5} more" if len(failed) > 5 else "")
        note += f" {len(failed)} could not be imported: {shown}."
    if removed:
        note += (f" Not imported again, because you removed the card(s): "
                 f"{_short_list(removed)}.")
    _add_note(primary, note)
    if root is not None:
        _import_files_beside_format3(
            root, game_dir, db, snapshot, deltas_dir, primary,
            archive_name or root.name, pid)
    return primary


def _import_files_beside_format3(
    root: Path, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, primary: ModImportResult, archive_name: str,
    pid: int | None = None,
) -> None:
    """Import the game files an archive carries next to several Format 3
    files, as one card of their own: they belong to no single one of the
    mods. What isn't installed is named, with why."""
    pid = pid or _mod_of(primary)
    _note_unused(primary, root)
    left = [p.relative_to(root).as_posix() for p in _game_files_shipped(root)]
    left += sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.is_file() and _is_partial_patch(p))
    if primary.error or pid is None or not left:
        return
    why: dict[str, str] = {}
    matches, found = _loose_game_matches(root, left, game_dir, why)
    new = {r for r in left if why.get(r) == NO_SUCH_FILE}
    if matches or new:
        key = "*files"
        have = mod_companions.claim(
            db, pid, mod_companions.FILES, [(key, "")])[key]
        if have.removed:
            _found(primary, mod_companions.FILES, key, have)
            _add_note(primary, (
                f"Not imported again, because you removed the card with "
                f"this archive's game files: "
                f"{_short_list(sorted(found | new))}."), first=True)
            left = [r for r in left if r not in found | new]
        else:
            card, files, added, installed = _put_files_on_card(
                root, matches, new, have.mod_id,
                f"{archive_name} - Game Files", game_dir, db, snapshot,
                deltas_dir, why)
            left = [r for r in left if r not in found | installed]
            if card is not None:
                _found(primary, mod_companions.FILES, key, have)
                mod_companions.record(db, pid, mod_companions.FILES, key, "",
                                      card.mod_id)
                db.connection.commit()
                _keep_card_files(db, deltas_dir, card, root,
                                 found | installed)
                if card.info:
                    _add_note(primary, card.info)
                if added:
                    _add_note(primary, _new_files_note(added), first=True)
                _add_note(primary, (
                    f"The archive also carries {len(files) + len(added)} "
                    f"game file(s) ({_short_list(files + added)}). They are "
                    f"on a card of their own, \"{card.name}\"; enable it "
                    f"together with the mods that need them."), first=True)
    if left:
        _add_note(primary, _f3_left_behind_note(left, why), first=True)


def _is_partial_patch(path: Path) -> bool:
    from cdumm.engine.crimson_browser_handler import _is_partial_patch_file
    return _is_partial_patch_file(path)


def _put_files_on_card(
    root: Path, matches: list[tuple], new: set[str], mod_id: int | None,
    name: str, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, why: dict[str, str],
) -> tuple[ModImportResult | None, list[str], list[str], set[str]]:
    """Make the game files ``matches`` and the ``new`` ones (under
    ``root``) all that card ``mod_id`` holds, or a card called ``name``.
    Returns its result (None: nothing could be installed, and nothing was
    changed), the game paths replaced and those added, and the ``new``
    ones that were installed."""
    card: ModImportResult | None = None
    files: list[str] = []
    if mod_id is None:
        if matches:
            card = _import_raw_file_replacements_as_entr(
                matches, game_dir, db, deltas_dir, name)
            files = list(card.changed_files)
        res, added, installed = _install_new_game_files(
            root, new, card.mod_id if card else None, name, game_dir, db,
            snapshot, deltas_dir, why)
        return card or res, files, added, installed
    if not matches:
        from cdumm.engine.new_game_files import Homes
        homes = Homes(game_dir, {_name(r) for r in new})
        if all(homes.find(r).why for r in new):
            why.update({r: homes.find(r).why for r in new})
            return None, [], [], set()
    db.connection.commit()
    staged = _StagedReplace(deltas_dir, mod_id)
    try:
        card = ModImportResult(name)
        card.mod_id = mod_id
        if matches:
            card = _import_raw_file_replacements_as_entr(
                matches, game_dir, db, deltas_dir, name,
                existing_mod_id=mod_id, staged=staged)
        files = list(card.changed_files)
        _recorded, old_paths = _swap_in_replacement(db, staged, None)
        _after_replacement(db, staged, game_dir, None, old_paths)
    finally:
        staged.discard()
    row = db.connection.execute(
        "SELECT name FROM mods WHERE id = ?", (mod_id,)).fetchone()
    card.name = row[0] if row else name
    _res, added, installed = _install_new_game_files(
        root, new, mod_id, card.name, game_dir, db, snapshot, deltas_dir, why)
    return card, files, added, installed


#: the folder in ``sources/<id>`` with the game files on a card whose own
#: source is a JSON file, or that has none but them
_CARD_FILES = "_game_files"


def _card_files_dir(deltas_dir: Path, mod_id: int) -> Path:
    return Path(deltas_dir).parent / "sources" / str(mod_id) / _CARD_FILES


def _keep_card_files(db: Database, deltas_dir: Path, result,
                     root: Path, rels: Iterable[str]) -> None:
    """Keep the game files ``rels`` (under ``root``) installed on the card
    of ``result`` for Reimport from source, which else has the card's
    JSON alone and would take them off the card. Says so when it can't."""
    dest = _card_files_dir(deltas_dir, result.mod_id)
    rels = sorted(set(rels))
    try:
        _remove_tree(dest)
        for rel in rels:
            to = dest / rel
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, to)
    except OSError as e:
        logger.warning("game files of mod %s not kept: %s", result.mod_id, e)
        _remove_tree(dest)
        _add_note(result, (
            f"CDUMM couldn't keep a copy of this mod's game files ({e}). "
            f"Before you use Reimport from source on it, have its archive "
            f"at hand."))


def _with_card_files(importer):
    """Wrap an importer of one JSON file: when that is the card's own file
    (Reimport from source), the game files that came with it are put back
    on the card. Any other file is a new version, which has none: what that
    takes off the card is named."""
    @functools.wraps(importer)
    def noting(json_path, game_dir, db, snapshot, deltas_dir,
               existing_mod_id=None):
        with _outermost_import() as outermost:
            files = (card_game_files(db, deltas_dir, existing_mod_id)
                     if outermost else [])
            res = run(json_path, game_dir, db, snapshot, deltas_dir,
                      existing_mod_id)
        if files and not res.error:
            _note_files_taken_off(db, deltas_dir, existing_mod_id, res, files)
        return res

    def run(json_path, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=None):
        kept = None
        if existing_mod_id:
            kept = _card_files_dir(deltas_dir, existing_mod_id)
            row = db.connection.execute(
                "SELECT json_source FROM mods WHERE id = ?",
                (existing_mod_id,)).fetchone()
            if not kept.is_dir():
                kept = None
            elif not (row and row[0]
                      and _is_inside(Path(json_path), Path(row[0]))):
                res = importer(json_path, game_dir, db, snapshot, deltas_dir,
                               existing_mod_id=existing_mod_id)
                if not res.error:
                    _remove_tree(kept)
                return res
        if kept is None:
            return importer(json_path, game_dir, db, snapshot, deltas_dir,
                            existing_mod_id=existing_mod_id)
        with import_staging_dir(game_dir) as tmp:
            root = Path(tmp) / _CARD_FILES
            shutil.copytree(kept, root)
            rels = [p.relative_to(root).as_posix()
                    for p in sorted(root.rglob("*")) if p.is_file()]
            res = importer(json_path, game_dir, db, snapshot, deltas_dir,
                           existing_mod_id=existing_mod_id)
            if res.error:
                if not kept.is_dir():
                    shutil.copytree(root, kept)
                return res
            why: dict[str, str] = {}
            res.mod_id = existing_mod_id
            files, installed = _install_loose_game_files(
                root, rels, existing_mod_id, game_dir, db, deltas_dir, why)
            _res, added, new = _install_new_game_files(
                root, [r for r in rels if why.get(r) == NO_SUCH_FILE],
                existing_mod_id, res.name, game_dir, db, snapshot,
                deltas_dir, why)
            res.changed_files = list(res.changed_files) + files + added
            _keep_card_files(db, deltas_dir, res, root, rels)
            _note_kept_out(res, rels, installed | new, why)
            return res
    return noting


def _note_kept_out(result, rels: list[str], installed: set[str],
                   why: dict[str, str]) -> None:
    left = [r for r in rels if r not in installed]
    if left:
        _add_note(result, (
            f"{len(left)} game file(s) of this mod can't be installed any "
            f"more: " + _short_list(
                f"{r} ({why[r]})" if r in why else r for r in left) + "."))


def _reimport_card_files(
    game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, mod_id: int,
) -> ModImportResult:
    """Reimport from source of a card that holds only the game files an
    archive carried next to its JSON files."""
    row = db.connection.execute(
        "SELECT name, json_source FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    result = ModImportResult(row[0])
    result.mod_id = mod_id
    if row[1]:
        result.error = (
            "The JSON file of this mod is gone from CDUMM's folder, so it "
            "can't be reimported. Import the mod's archive again."
            + _still_installed_note(mod_id))
        return result
    root = _card_files_dir(deltas_dir, mod_id)
    rels = [p.relative_to(root).as_posix()
            for p in sorted(root.rglob("*")) if p.is_file()]
    why: dict[str, str] = {}
    matches, found = _loose_game_matches(root, rels, game_dir, why)
    card, files, added, installed = _put_files_on_card(
        root, matches, {r for r in rels if why.get(r) == NO_SUCH_FILE},
        mod_id, row[0], game_dir, db, snapshot, deltas_dir, why)
    if card is None:
        result.error = "None of this mod's game files can be installed: " + (
            _short_list(f"{r} ({w})" for r, w in sorted(why.items()))
            + "." + _still_installed_note(mod_id))
        return result
    result.changed_files = files + added
    _note_kept_out(result, rels, found | installed, why)
    return result


def _import_format3_variant_pack_as_multi(
    pack: "list[tuple[Path, str]]", source: Path, game_dir: Path,
    db: Database, deltas_dir: Path, existing_mod_id: int | None = None,
) -> "ModImportResult | None":
    """Import a Format 3 variant pack (e.g. Fat Stacks: fat_stacks_2x …
    _999999) as ONE switchable mod — the first variant enabled, the rest
    reachable from the mod's cog — instead of dead-ending with a "drop it
    on the main window to pick a variant" error.

    The GUI's folder-variant picker already produces this outcome for
    drag-drop. But a variant pack reaching the engine another way — a
    re-import from source, a programmatic/CLI import, or a drop whose
    pre-extract for the picker failed — used to hit that hard error and
    the user got nothing. This backstops every path with the same result
    the picker gives. GitHub #191 (falobos76 / Fat Stacks).

    Returns a populated ModImportResult on success, or None so the caller
    can fall back to its previous behaviour.
    """
    import json as _json
    # Stable order so the enabled-by-default variant is deterministic.
    ordered = sorted(pack, key=lambda t: t[0].name.lower())
    presets: list[tuple[Path, dict]] = []
    for jp, _vid in ordered:
        try:
            with open(jp, "r", encoding="utf-8-sig") as f:
                presets.append((jp, _json.load(f)))
        except (OSError, ValueError, UnicodeDecodeError) as e:
            logger.warning(
                "variant pack: skipping unreadable %s (%s)", jp.name, e)
    if len(presets) < 2:
        return None
    try:
        from cdumm.engine.variant_handler import import_multi_variant
        mods_dir = deltas_dir.parent / "mods"
        mods_dir.mkdir(parents=True, exist_ok=True)
        mv = import_multi_variant(
            presets, source, game_dir, mods_dir, db,
            existing_mod_id=existing_mod_id,
            # Seed a selection only on a FIRST import. On a re-import,
            # import_multi_variant carries the previously-enabled variant
            # over -- but its carryover branch runs only when
            # initial_selection is None. Passing a set unconditionally made
            # that branch unreachable, so re-dropping an updated pack
            # silently reset the user's pick (e.g. Fat Stacks 999999x) to
            # the alphabetically-first variant.
            initial_selection=(
                None if existing_mod_id is not None else {presets[0][0]}))
    except Exception as e:  # noqa: BLE001 — fall back to the caller's error
        logger.error(
            "variant-pack multi-import failed (%s); caller falls back", e,
            exc_info=True)
        return None
    if not mv:
        return None
    result = ModImportResult(mv.get("mod_name") or source.stem or "variant pack")
    result.mod_id = int(mv["mod_id"])
    _remove_tree(_card_files_dir(deltas_dir, result.mod_id))
    n = len(mv.get("variants") or presets)
    result.info = (
        f"This archive holds {n} versions of one mod (for example, "
        f"different stack sizes). CDUMM imported it as a single mod with "
        f"one version enabled — use the mod's cog to switch to another.")
    return result


def _cdmod_string_patch_files(
    patches: list[dict], game_dir: Path, db, stage: Path,
) -> tuple[list[tuple], list[str], dict]:
    """Apply a .cdmod's ``localization-patch`` changes to the vanilla string
    tables of the language the player's game loads.

    Returns ``(matches, notes, extra_metadata)``: ``matches`` are
    ``(entry_path, patched_file, PazEntry)`` tuples ready for
    :func:`_persist_raw_match_deltas`, one per table a change landed in.
    Raises CdmodError when nothing can be applied faithfully.

    The game (by 2.06) split the one ``localizationstring_<lang>.paloc`` the
    patch format was written against into 45 tables per language, so a change's
    key is looked up in every table of the player's language group. The
    patch is built at import from that language's vanilla text; the
    language is recorded on the delta so Apply can say when the player has
    switched language since.
    """
    from cdumm.engine.cdmod_handler import CdmodError
    from cdumm.engine.game_source import GameFileError, GameSource
    from cdumm.engine.language import (
        GROUP_TO_PALOC_SUFFIX,
        STEAM_LANG_TO_GROUP,
        detect_steam_language,
    )
    from cdumm.engine.paloc_handler import (
        _apply_to_entries,
        serialize_paloc_file,
    )
    from cdumm.engine.paloc_strings_207 import load_group, unread_reason

    if game_dir is None:
        raise CdmodError("no game folder to read the vanilla text from")
    steam_lang = detect_steam_language(Path(game_dir))
    group = STEAM_LANG_TO_GROUP.get((steam_lang or "").lower())
    lang = GROUP_TO_PALOC_SUFFIX.get(group or "")
    if not lang:
        raise CdmodError(
            "its localization-patch edits the text of the language your "
            "game uses, and CDUMM couldn't read that language from Steam's "
            f"appmanifest_3321460.acf (got {steam_lang!r})")
    for patch in patches:
        want = patch["language"].strip().lower()
        if want not in ("", "*", lang, (steam_lang or "").lower()):
            raise CdmodError(
                f"{patch['path']} patches the {want!r} text, but your game "
                f"uses {steam_lang} ({lang})")

    try:
        loaded = GameSource(Path(game_dir), db=db).read(
            group, lambda root: load_group(root, group))
    except GameFileError as e:
        raise CdmodError(unread_reason(lang, e)) from e
    tables = [      # (entry, PalocFile, was_encrypted)
        (t.entry, t.pf, t.encrypted or bool(
            t.entry.compression_type and t.entry.encrypted))
        for t in loaded]

    owners: dict[str, list[int]] = {}
    for ti, (_e, pf, _enc) in enumerate(tables):
        for rec in pf.entries:
            owners.setdefault(rec.key, []).append(ti)

    def _target_tables(patch: dict) -> set[int] | None:
        # A target naming one table (``.../item.paloc``) limits the patch
        # to it; the older ``localizationstring_*.paloc`` (or a
        # wildcard) means "the language's text", which is every table now.
        base = patch["target"].replace("\\", "/").lower().rsplit("/", 1)[-1]
        if (not base.endswith(".paloc") or "*" in base
                or base.startswith("localizationstring")):
            return None
        found = {ti for ti, (e, _pf, _x) in enumerate(tables)
                 if e.path.replace("\\", "/").lower().rsplit("/", 1)[-1]
                 == base}
        if not found:
            raise CdmodError(
                f"{patch['path']} targets {patch['target']}, which isn't a "
                f"string table in this game build")
        return found

    touched: set[int] = set()
    missing: list[str] = []
    applied = 0
    for patch in patches:
        allowed = _target_tables(patch)
        for ch in patch["changes"]:
            hit = sorted(ti for ti in set(owners.get(ch["key"], ()))
                         if allowed is None or ti in allowed)
            if not hit:
                missing.append(ch["key"])
                continue
            for ti in hit:
                _apply_to_entries(tables[ti][1].entries, [ch])
                touched.add(ti)
            applied += 1
    if not applied:
        raise CdmodError(
            f"none of its {len(missing)} localization change(s) matches a "
            f"string in your game's {lang} text (e.g. key {missing[0]})")

    stage.mkdir(parents=True, exist_ok=True)
    matches: list[tuple] = []
    for ti in sorted(touched):
        entry, pf, was_enc = tables[ti]
        out = stage / f"{group}_{entry.path.replace('/', '_')}"
        out.write_bytes(serialize_paloc_file(pf))
        entry._encrypted_override = was_enc
        matches.append((entry.path, out, entry))

    notes = [(
        f"Localization patch: {applied} string change(s) applied to "
        f"{len(matches)} {lang} text table(s), the language your game "
        f"uses. If you switch the game's language, re-import this mod.")]
    if missing:
        notes.append(
            f"{len(missing)} change(s) match no string in this game build's "
            f"{lang} text and do nothing (e.g. key {missing[0]}).")
    return matches, notes, {
        "paloc_string_patch": True, "paloc_language": lang}


def _drop_string_table_rows(db, mod_id: int) -> None:
    """Forget a re-imported mod's previous string-table deltas, so a table
    the new version no longer changes isn't served from the old one."""
    db.connection.execute(
        "DELETE FROM mod_deltas WHERE mod_id = ? AND "
        "LOWER(COALESCE(entry_path, '')) LIKE '%.paloc'", (mod_id,))


@_checks_whole_tables
def import_from_cdmod(
    cdmod_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager,
    deltas_dir: Path, existing_mod_id: int | None = None,
) -> ModImportResult:
    """Importer for `.cdmod` (`crimson-mod-package`, GitHub #288, #290).

    The package's semantic-patch IS Format 3 under different key names, so
    translate it and hand the result to the Format 3 importer rather than
    growing a parallel apply path.

    A `localization-patch` component (per-string append / prefix / set,
    keyed by the string's id) is applied at import to the vanilla string
    tables of the language the player's game uses, and each table it
    changes is stored as an entry replacement (#290). The runtime plugin
    then serves it at that table's path.

    A `.cdmod` we cannot faithfully translate is REFUSED (CdmodError), not
    imported as an empty or partial mod: an empty mod would install clean
    and change nothing, which is the failure mode of #259 / #275 / #278 /
    #285.
    """
    import tempfile

    from cdumm.engine.cdmod_handler import (
        CdmodError,
        cdmod_to_format3,
        has_semantic_patch,
        localization_patches,
        manifest_info,
    )

    stage = Path(tempfile.mkdtemp(prefix="cdumm_cdmod_"))
    try:
        loc = localization_patches(cdmod_path)
        doc = None
        if has_semantic_patch(cdmod_path) or not loc:
            doc = cdmod_to_format3(cdmod_path)
        loc_matches: list[tuple] = []
        loc_notes: list[str] = []
        loc_meta: dict = {}
        if loc:
            loc_matches, loc_notes, loc_meta = _cdmod_string_patch_files(
                loc, game_dir, db, stage / "paloc")
    except CdmodError as e:
        logger.warning("cdmod import refused for %s: %s", cdmod_path.name, e)
        res = ModImportResult(cdmod_path.name, mod_type="format3")
        res.error = f"This .cdmod could not be imported: {e}"
        return res

    if doc is None:
        mi = manifest_info(cdmod_path)
        if not existing_mod_id:
            result = _import_raw_file_replacements_as_entr(
                loc_matches, game_dir, db, deltas_dir, mi["title"],
                modinfo=mi, extra_metadata=loc_meta)
            result.info = " ".join(loc_notes)
            return result
        # An update replaces the installed version as a whole, as every
        # other re-import does: rows the old version had (a semantic patch
        # this one dropped included) go, their delta files are deleted, and
        # the mod row takes the new version's details.
        staged = _StagedReplace(deltas_dir, existing_mod_id)
        try:
            for col in ("version", "author", "description"):
                if mi.get(col):
                    staged.meta[col] = mi[col]
            result = _import_raw_file_replacements_as_entr(
                loc_matches, game_dir, db, deltas_dir, mi["title"],
                existing_mod_id=existing_mod_id, modinfo=mi,
                staged=staged, extra_metadata=loc_meta)
            _recorded, old_paths = _swap_in_replacement(db, staged, None)
            _after_replacement(db, staged, game_dir, None, old_paths)
        except Exception as e:  # reported; the old version is kept
            logger.exception("Could not replace mod %d with the new version",
                             existing_mod_id)
            res = ModImportResult(cdmod_path.name, mod_type="format3")
            res.error = (f"Could not replace the installed version: {e}"
                         + _still_installed_note(existing_mod_id))
            return res
        finally:
            staged.discard()
        result.info = " ".join(loc_notes)
        return result

    # Keep the original stem so prettify_mod_name / Nexus filename parsing
    # still see the real name rather than a temp path.
    translated = stage / f"{cdmod_path.stem}.field.json"
    translated.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    logger.info(
        "cdmod: %s -> Format 3 (%d target(s), %d intent(s))",
        cdmod_path.name, len(doc["targets"]),
        sum(len(t["intents"]) for t in doc["targets"]))

    result = import_from_natt_format_3(
        translated, game_dir, db, snapshot, deltas_dir,
        existing_mod_id=existing_mod_id)
    if loc_matches and result.mod_id and not result.error:
        _drop_string_table_rows(db, result.mod_id)
        changed = _persist_raw_match_deltas(
            result.mod_id, loc_matches, db, deltas_dir,
            extra_metadata=loc_meta)
        db.connection.commit()
        result.changed_files = list(result.changed_files) + changed
        result.info = " ".join(
            ([result.info] if result.info else []) + loc_notes)
    return result


def validate_format3_target(target: str, intents: list, game_dir: Path,
                            words=None):
    """``validate_intents`` for the game this mod is imported into.

    On game 2.06 a table on the pinned write list takes its intents
    through ``format3_206`` at Apply, not through the pre-2.04 schema
    ``validate_intents`` reads, so a 2.06 field that schema doesn't know
    was refused at import although Apply could write it (#458). When the
    game's bytes for such a table are the pinned ones
    (``format3_206.open_table`` succeeds), the intents are checked by
    ``format3_206``'s own rules instead: supported are exactly the
    intents it would turn into changes on those bytes. Anywhere else
    (another game version, a table that isn't listed or doesn't match its
    pins, bytes that can't be read) nothing changes. Apply runs the same
    checks again on the bytes it writes, so this only decides what can be
    imported. ``words`` (``paloc_strings_207.WordCheck``) judges the words
    a record gives for the string tables.
    """
    from cdumm.archive.table_ext import to_legacy_name
    from cdumm.engine import format3_206
    from cdumm.engine.format3_handler import validate_intents
    legacy = to_legacy_name(target)
    if legacy.lower().endswith(".pappt") and game_dir is not None:
        # The list of character parts: its rows are checked against the
        # game's own, as the Apply does.
        from cdumm.engine.format3_handler import Format3Validation
        from cdumm.engine.part_prefab_rows_207 import classify
        return Format3Validation(*classify(target, intents, Path(game_dir)))
    only = format3_206.dlc_only_target(legacy)
    legacy = only or legacy
    stem = legacy.rsplit("/", 1)[-1]
    if stem.lower().endswith(".pabgb"):
        stem = stem[:-len(".pabgb")]
    stem = stem.lower()
    if only and game_dir is not None:
        from cdumm.engine.runtime_apply import dlc_only_missing, dlc_only_pair
        try:
            have = dlc_only_pair(Path(game_dir), stem) is not None
        except (OSError, ValueError):
            have = False
        if not have:
            # Only this table's changes: the mod's others still import.
            from cdumm.engine.format3_handler import Format3Validation
            why = dlc_only_missing(game_dir, stem)
            out = Format3Validation([], [(i, why) for i in intents])
            out.game_206 = True
            return out
    if game_dir is not None and format3_206.listed(stem):
        try:
            from cdumm.engine.v2_to_format3 import _load_vanilla_table
            body = _load_vanilla_table(Path(game_dir), f"{stem}.pabgb")
            header = _load_vanilla_table(Path(game_dir), f"{stem}.pabgh")
            table, _why = format3_206.open_table(stem, body, header)
        except Exception as e:  # noqa: BLE001 - fall back to the schema
            logger.debug("format3 import: %s not read as 2.06: %s", stem, e)
            table = None
        if table is not None:
            # The Apply's own engine, on this mod alone: what it applies
            # here is supported (another mod enabled with it can still
            # change the outcome, and the Apply says so then).
            from cdumm.engine.format3_207 import dry_run
            game = format3_206.game_label(game_dir, policy=format3_206
                                          .policy_for(stem, body, header))
            from cdumm.engine.runtime_apply import (
                dlc_copy_keys,
                dlc_copy_tables,
            )
            dlc_keys: list = []

            def _dlc_keys() -> set[int]:
                # records a DLC copy holds: what the Apply routes there
                if not dlc_keys:
                    dlc_keys.append(set() if only
                                    else dlc_copy_keys(game_dir, stem))
                return dlc_keys[0]
            out, _res = dry_run(
                legacy, body, header, list(intents), game=game,
                dlc_keys=_dlc_keys,
                dlc_copies=lambda: [] if only
                else dlc_copy_tables(game_dir, stem),
                # (as in the Apply: no words from a table only a DLC has)
                words=None if only else words)
            out.game_206 = True
            logger.info(
                "format3 import: %s checked by the %s rules: %d "
                "supported, %d refused", stem, game, len(out.supported),
                len(out.skipped))
            return out
    return validate_intents(target, intents)


def _check_format3_tables_together(
    json_path: Path, title: str, validations: list, game_dir: Path,
) -> tuple[list, str | None]:
    """``validations`` (target, intents, validation) as the Apply will find
    them, for a mod that adds records and changes other tables too, or
    names a key of another table, and what to tell the player when its new items can't be added. (Texts of a
    ``.paloc`` target aren't tied to an item, so they keep their count.)

    Each table was checked on its own, so a change naming a record whose
    add is refused in another table still counted as ready there; the
    Apply leaves it out. So did a new drop set or shop naming an item the
    game doesn't have, which only the whole check looks up. Anything that
    can't be checked keeps the per-table result: this only makes the
    import's counts true."""
    from cdumm.archive.table_ext import (
        header_path_for,
        strip_table_ext,
        to_legacy_name,
    )
    from cdumm.engine.format3_206 import dlc_only_target
    from cdumm.engine.format3_207 import add_key
    from cdumm.engine.format3_apply import check_whole_mod
    from cdumm.engine.format3_handler import Format3Validation

    def _stem(target: str) -> str:
        return strip_table_ext(dlc_only_target(target)
                               or to_legacy_name(target).rsplit("/", 1)[-1]
                               ).lower()

    tables = {_stem(t) for t, _i, v in validations
              if getattr(v, "game_206", False)}
    if not any(getattr(v, "names_keys", False) for _t, _i, v in validations):
        if len(tables) < 2 and not tables & {"dropsetinfo", "storeinfo"}:
            return validations, None
        if not any(add_key(i) is not None for t, intents, _v in validations
                   if _stem(t) in tables for i in intents):
            return validations, None

    read: dict[str, tuple[bytes, bytes] | None] = {}

    def _vanilla(target: str) -> tuple[bytes, bytes] | None:
        from cdumm.engine.v2_to_format3 import _load_vanilla_table
        if target not in read:
            try:
                read[target] = (
                    _load_vanilla_table(game_dir, target),
                    _load_vanilla_table(game_dir, header_path_for(target)))
            except Exception:  # a table the game doesn't have
                logger.debug("%s not read", target, exc_info=True)
                read[target] = None
        return read[target]

    try:
        found = check_whole_mod(json_path, title, _vanilla, game_dir)
    except Exception:  # the per-table result stands
        logger.warning("format3 import: %s not checked as a whole",
                       json_path.name, exc_info=True)
        return validations, None

    out = []
    items: dict[int, bool] = {}     # new item -> it can be added
    at: dict[str, int] = {}
    for target, intents, old in validations:
        stem = _stem(target)
        first = at.get(stem, 0)
        got = found.get(stem, [])[first:first + len(intents)]
        if stem not in tables or len(got) != len(intents):
            out.append((target, intents, old))
            continue
        at[stem] = first + len(intents)
        new = Format3Validation(
            [i for i, why in got if why is None],
            [(i, why) for i, why in got if why is not None])
        new.game_206 = True
        out.append((target, intents, new))
        if stem == "iteminfo":
            for i, why in got:
                key = add_key(i)
                if key is not None:
                    items[key] = items.get(key, False) or why is None
    lost = sum(1 for ok in items.values() if not ok)
    if not lost:
        return out, None
    from cdumm.engine.format3_apply import new_items_note
    return out, new_items_note(lost, len(items))


def _json_doc(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None


def _why_no_table(path: Path) -> str | None:
    """Why a Format 3 file that names no table isn't used beside another
    mod, and what to do about it; None for any other file."""
    from cdumm.engine.format3_handler import names_no_table, table_of_fields
    doc = _json_doc(path)
    if not names_no_table(doc):
        return None
    try:
        table = table_of_fields(doc["intents"])
    except ValueError as e:
        return str(e)
    return (f"this Format 3 file doesn't say which data table it changes. "
            f"Import it on its own, or its author has to add \"target\": "
            f"\"{table}\"")


def _files_without_table(root: Path) -> list[Path]:
    """The Format 3 files under ``root`` when it holds nothing else to
    install and none of them says which table it changes. Such a mod could
    not be installed at all, so filling the table in changes nothing for
    any other mod."""
    from cdumm.engine.format3_handler import names_no_table
    out = []
    for p in sorted(root.rglob("*")):
        name, suffix = p.name.lower(), p.suffix.lower()
        parts = [x.lower() for x in p.relative_to(root).parts[:-1]]
        if not p.is_file() or name in _CLUTTER_FILES \
                or name.startswith("._") or "__macosx" in parts:
            continue
        if not _GAME_VFS_ROOT_FOLDERS.isdisjoint(parts) \
                or any(re.fullmatch(r"\d{4}", x) for x in parts):
            return []
        if name in _SKIP_LOOSE_FILES:
            if _is_json_patch(p):       # the mod itself, under this name
                return []
        elif suffix == ".json":
            if not names_no_table(_json_doc(p)):
                return []
            out.append(p)
        elif suffix in (".html", ".htm") or not (
                suffix in _F3_DOC_SUFFIXES
                or name in ("readme", "license", "changelog")):
            return []
    return out


def _fill_in_tables(files: Iterable[Path]) -> tuple[str, str | None]:
    """Write into each file, a copy of CDUMM's own, the table its fields
    show, so that every reader after this finds an ordinary mod and a later
    CDUMM that knows more tables still changes this one. Returns what to
    tell the player, and the error when no file has such a table."""
    from cdumm.engine.format3_handler import table_of_fields
    found: list[str] = []
    why = None
    for p in files:
        doc = _json_doc(p)
        try:
            doc["target"] = table_of_fields(doc["intents"])
        except ValueError as e:
            why = f"Invalid Format 3 mod: {e}"
            continue
        p.write_text(json.dumps(doc), encoding="utf-8")
        found.append(doc["target"])
    said = "\n\n".join(
        f"This mod doesn't say which data table it changes. Only {t} has all "
        f"of its fields, so CDUMM uses that one."
        for t in dict.fromkeys(found))
    return said, None if found else why


def _import_without_table(
    importer: Callable, src: Path, files: Iterable[Path], name: str,
    game_dir: Path, *args, **kwargs,
) -> ModImportResult:
    """Import ``src``, a file or a folder whose Format 3 ``files`` name no
    table, from a copy with the tables filled in. The player's own files
    stay as they are."""
    with import_staging_dir(game_dir) as tmp:
        # (Windows has no folder whose name ends in a space or a dot)
        copy = Path(tmp) / (name.rstrip(" .") or "mod")
        if src.is_file():
            shutil.copyfile(src, copy)
            files = [copy]
        else:
            # copyfile: a read-only file must not give a read-only copy
            shutil.copytree(src, copy, copy_function=shutil.copyfile)
            files = [copy / f.relative_to(src) for f in files]
        said, error = _fill_in_tables(files)
        if error:
            result = ModImportResult(name)
            result.error = error
            return result
        result = importer(copy, game_dir, *args, **kwargs)
    if not result.error:
        _add_note(result, said)
    return result


@_checks_whole_tables
@_with_card_files
def import_from_natt_format_3(
    json_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Importer for Format 3 (field-names + intents).

    Parses the file, validates each intent against the PABGB schema
    + community-curated field_schema, and surfaces a precise summary
    of what we can and can't apply. Wires through to the existing
    semantic-merge pipeline only when there's at least one supported
    intent — otherwise surfaces the validator's grouped skip reasons
    so users know exactly why the mod wasn't applied.

    Variable-length array intents (e.g., dropsetinfo._list /
    "drops") and Pearl Abyss tagged-primitive fields without a
    field_schema entry can't be applied yet — same gap JMM v9.9.3
    has on dropsetinfo (JMM ships zero code for that table beyond a
    directory mapping). The validator surfaces the gap clearly so
    users can decide whether to wait or use an alternate format.
    """
    from cdumm.engine.format3_handler import names_no_table
    if names_no_table(_json_doc(json_path)):
        return _import_without_table(
            import_from_natt_format_3, json_path, [json_path],
            json_path.name, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing_mod_id)
    name = json_path.stem
    title = name
    data: dict = {}
    try:
        from cdumm.engine.format3_handler import (
            parse_format3_mod_targets,
        )
        # Multi-target dialect (newer .field.json export, Faisal
        # 2026-05-04 ZIP review): one mod can declare several
        # .pabgb targets in a single file. parse_format3_mod_targets
        # returns one (target, intents) pair per declared target;
        # singular-shape files yield a 1-pair list.
        target_pairs = parse_format3_mod_targets(json_path)
        try:
            import json as _json
            with open(json_path, "r", encoding="utf-8") as f:
                data = _json.load(f)
            title = plain_details(data.get("modinfo")).get("title") or name
        except Exception:
            pass
    except ValueError as e:
        # Malformed Format 3 file — give the user the loader's
        # message verbatim, it already names what's wrong.
        result = ModImportResult(name)
        result.error = f"Invalid Format 3 mod: {e}"
        return result
    except Exception as e:
        result = ModImportResult(name)
        result.error = f"Failed to parse Format 3 mod: {e}"
        return result

    # Validate every (target, intents) pair. The mod is importable
    # if AT LEAST ONE pair has supported intents , the others get
    # surfaced in the per-target skip summary, same shape the apply
    # pipeline emits.
    from cdumm.engine.paloc_strings_207 import WordCheck
    words = WordCheck(None, Path(game_dir), own=target_pairs) \
        if game_dir is not None else None
    validations = [
        (t, intents, validate_format3_target(t, intents, game_dir, words))
        for t, intents in target_pairs
    ]
    alone = sum(len(v.supported) for _, _, v in validations)
    # What is said of the mod is what the Apply will do with all of it,
    # which can also take a change one table alone doesn't show to be right
    # (a drop of an item, copied from one that gives a knowledge).
    new_items_note = None
    if game_dir is not None:
        validations, new_items_note = _check_format3_tables_together(
            json_path, title, validations, game_dir)
    total_supported = sum(len(v.supported) for _, _, v in validations)
    total_skipped = sum(len(v.skipped) for _, _, v in validations)
    total_intents = sum(len(intents) for _, intents, _ in validations)
    targets_summary = ", ".join(t for t, _, _ in validations)

    result = ModImportResult(title)

    # No supported intents across ANY target → surface the skip
    # reasons, no DB row. Creating a row would put the mod in
    # CDUMM's list as 'imported' but Apply would do nothing. (One that
    # only names a record the game lacks is kept: another mod may add it.)
    if total_supported == 0 and alone == 0:
        per_target_summaries = "\n\n".join(
            f"=== {t} ===\n{v.summary()}"
            for t, _, v in validations
        )
        if any(getattr(v, "game_206", False) for _, _, v in validations):
            # Offset-based JSON can't be installed into a 2.06 table
            # either (inplace_install.byte_patch_refusals), so don't
            # send the user to it (#458).
            hint = (
                "These changes can't be made on this game version: each "
                "reason above says what stopped one. Offset-based JSON "
                "variants can't be installed into this game version's "
                "tables either.")
        else:
            hint = (
                "Workaround: use the offset-based JSON variant of this "
                "mod if one exists. That format works in CDUMM today.")
        result.error = (
            f"Format 3 mod targeting {targets_summary}: none of the "
            f"{total_intents} intent(s) can be applied yet.\n\n"
            f"{per_target_summaries}\n\n{hint}"
        )
        return result

    # At least one target has supported intents → persist the mod row
    # using the FIRST target as the primary anchor. Additional targets
    # get their own mod_deltas rows below so conflict detection sees
    # every file the mod touches.
    # A string target names no file of game 2.06+ (its strings go into the
    # per-language tables at Apply), and nothing is written for a DLC's own
    # copy of a table: anchor on a data table, or for a strings-only mod on
    # the item names table.
    from cdumm.engine.format3_206 import dlc_copy_target
    primary_target = next(
        (t for t, _i in target_pairs if not t.lower().endswith(".paloc")
         and not dlc_copy_target(t)), "gamedata/item.paloc")
    persist_outcome = _persist_format3_mod(
        json_path=json_path, target=primary_target, mod_name=title,
        modinfo=(data.get("modinfo") or {}),
        game_dir=game_dir, db=db, existing_mod_id=existing_mod_id,
        deltas_dir=deltas_dir,
    )
    if persist_outcome is None:
        # Persistence failed — couldn't resolve target file in PAMTs
        result.error = (
            f"Format 3 mod targeting {primary_target}: "
            f"validated {total_supported} applicable intent(s), but "
            f"the target file '{primary_target}' couldn't be located "
            f"in your game's PAZ archives. Make sure the target name "
            f"matches a real game data file."
        )
        return result

    mod_id = persist_outcome["mod_id"]
    changed_files = list(persist_outcome["changed_files"])

    # Add mod_deltas rows for the remaining targets (multi-target
    # mods only). Mirrors _persist_format3_mod's PAMT lookup path.
    if len(target_pairs) > 1:
        from cdumm.engine.json_patch_handler import (
            _derive_pamt_dir, _find_pamt_entry,
        )
        from cdumm.storage.config import Config as _Config
        vanilla_dir = (
            get_cdmods_root(_Config(db) if db is not None else None, game_dir)
            / "vanilla"
        )
        if not vanilla_dir.exists():
            vanilla_dir = game_dir
        for extra_target, _ in target_pairs:
            if extra_target == primary_target \
                    or extra_target.lower().endswith(".paloc"):
                continue
            entry = _find_pamt_entry(_row_anchor(extra_target), vanilla_dir)
            if entry is None:
                entry = _find_pamt_entry(_row_anchor(extra_target), game_dir)
            if entry is None:
                # Target file genuinely missing from PAMT index.
                # Skip the mod_deltas row but keep going , the apply
                # pipeline re-parses json_source and will emit its
                # own warning per missing target.
                continue
            pamt_dir = _derive_pamt_dir(entry.paz_file)
            if not pamt_dir:
                continue
            paz_filename = Path(entry.paz_file).name
            paz_file_path = f"{pamt_dir}/{paz_filename}"
            start, end = _row_span(extra_target, entry)
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, "
                "delta_path, byte_start, byte_end, entry_path) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mod_id, paz_file_path, "", start, end, extra_target),
            )
            changed_files.append({
                "file_path": paz_file_path,
                "delta_path": "",
                "byte_start": start,
                "byte_end": end,
            })
        db.connection.commit()

    result.mod_id = mod_id
    result.changed_files = changed_files

    result.skipped_intents = total_skipped
    if total_skipped:
        per_target_summaries = "\n\n".join(
            f"=== {t} ===\n{v.summary()}"
            for t, _, v in validations
        )
        result.info = (
            f"Format 3 mod imported: {total_supported} intent(s) "
            f"ready to apply, {total_skipped} can't yet:\n\n"
            f"{per_target_summaries}"
        )
        if new_items_note:
            result.info = f"{new_items_note}\n\n{result.info}"
    else:
        result.info = (
            f"Format 3 mod imported: all {total_intents} intent(s) "
            f"on {targets_summary} ready to apply."
        )
    return result


def _row_anchor(target: str) -> str:
    """The game file a Format 3 target's mod_deltas row names. A table only
    a DLC has isn't in the base game's index, and its row must not name a
    DLC archive (CDUMM never changes one), so it goes beside the item table
    in the archive of data tables."""
    from cdumm.engine.format3_206 import dlc_only_target
    return "iteminfo.pabgb" if dlc_only_target(target) else target


def _row_span(target: str, entry) -> tuple[int | None, int | None]:
    """The bytes that row names: the table's, or none for a table only a
    DLC has (mods that share it are found by its name)."""
    from cdumm.engine.format3_206 import dlc_only_target
    if dlc_only_target(target):
        return None, None
    return entry.offset, entry.offset + entry.comp_size


def _persist_format3_mod(
    json_path: Path, target: str, mod_name: str,
    modinfo: dict, game_dir: Path, db: Database,
    existing_mod_id: int | None, deltas_dir: Path,
) -> dict | None:
    """Persist a Format 3 mod: store JSON + create mods row + lightweight
    mod_deltas rows. Returns ``{mod_id, changed_files}`` or None when the
    target file can't be resolved in the game's PAMT index.

    The JSON is stored in ``mods/`` next to ``deltas_dir``. A real import
    passes CDMods/deltas, so that is CDMods/mods; Inspect Mod passes a
    staging folder, so a trial never overwrites an installed mod's JSON
    (GitHub #480)."""
    from cdumm.engine.json_patch_handler import (
        _derive_pamt_dir, _find_pamt_entry,
    )

    # Resolve target into a PAMT entry so we know which PAZ it lives in.
    # Required for mod_deltas (file_path / byte_start / byte_end) and so
    # the apply pipeline's vanilla extractor can find it.
    from cdumm.storage.config import Config as _Config
    _cdmods = get_cdmods_root(
        _Config(db) if db is not None else None, game_dir)
    vanilla_dir = _cdmods / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir
    entry = _find_pamt_entry(_row_anchor(target), vanilla_dir)
    if entry is None:
        entry = _find_pamt_entry(_row_anchor(target), game_dir)
    if entry is None:
        return None
    pamt_dir = _derive_pamt_dir(entry.paz_file)
    if not pamt_dir:
        return None
    paz_filename = Path(entry.paz_file).name
    paz_file_path = f"{pamt_dir}/{paz_filename}"
    start, end = _row_span(target, entry)

    # Store the Format 3 JSON in CDMods/mods/. Reuse the same name-
    # sanitization import_json_fast uses (Windows reserved chars + a
    # short hash to disambiguate post-sanitize collisions).
    mods_dir = deltas_dir.parent / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    safe = stored_name(mod_name)
    json_dest = mods_dir / f"{safe}.json"
    # Two different mods can share a title (three "DropSets Mod"s): each
    # keeps its own file, and an update writes the mod's own one.
    own = None
    if existing_mod_id:
        row = db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?",
            (existing_mod_id,)).fetchone()
        own = row[0] if row and row[0] else None
        if own and Path(own).parent == mods_dir:
            json_dest = Path(own)
    taken = {r[0] for r in db.connection.execute(
        "SELECT json_source FROM mods WHERE id != ? "
        "AND json_source IS NOT NULL", (existing_mod_id or -1,))}
    n = 2
    while str(json_dest) in taken:
        json_dest = mods_dir / f"{safe}_{n}.json"
        n += 1
    import shutil as _shutil
    # Skip the copy when source already lives at the destination —
    # this happens during Reimport-from-source for Format 3 mods,
    # where the stored source_path IS the previously-archived copy
    # in CDMods/mods/. Without this guard, shutil.copy2 attempts a
    # copy-to-self and fails with WinError 32 on Windows whenever
    # any process (CDUMM's apply worker, Defender) holds the file.
    # Bug from Matrixz on Nexus 2026-04-28.
    try:
        is_same = (json_path.resolve() == json_dest.resolve())
    except OSError:
        is_same = False
    if not is_same:
        _shutil.copy2(json_path, json_dest)

    # Game version stamp — matches import_json_fast convention so the
    # outdated-mod guard works for Format 3 mods too.
    game_ver_hash = None
    try:
        from cdumm.engine.version_detector import detect_game_version
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        pass

    modinfo = plain_details(modinfo)
    author = modinfo.get("author")
    version = modinfo.get("version")
    description = modinfo.get("description")

    if existing_mod_id:
        mod_id = existing_mod_id
        # What only the installed version changed (a loose file it came
        # with) is undone by the next Apply.
        from cdumm.engine.pending_reverts import record_replaced_paths
        record_replaced_paths(db.connection, mod_id, {(paz_file_path, True)})
        db.connection.execute(
            "DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        db.connection.execute(
            "UPDATE mods SET json_source = ?, "
            "game_version_hash = ?, disabled_patches = NULL "
            "WHERE id = ?",
            (str(json_dest), game_ver_hash, mod_id),
        )
        from cdumm.steam_fetch.offers import forget_refusals
        forget_refusals(db.connection, mod_id)
    else:
        priority = db.connection.execute(
            "SELECT COALESCE(MAX(priority), 0) + 1 FROM mods"
        ).fetchone()[0]
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, "
            "version, description, game_version_hash, json_source) "
            "VALUES (?, 'paz', ?, ?, ?, ?, ?, ?)",
            (prettify_mod_name(mod_name), priority, author, version,
             description, game_ver_hash, str(json_dest)),
        )
        mod_id = cursor.lastrowid

    # One lightweight mod_deltas row per target file. delta_path is
    # empty (no actual delta on disk — apply phase derives bytes from
    # vanilla via the Format 3 expansion in apply_engine).
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
        "byte_start, byte_end, entry_path) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (mod_id, paz_file_path, "", start, end, target),
    )
    db.connection.commit()

    return {
        "mod_id": mod_id,
        "changed_files": [{
            "file_path": paz_file_path,
            "delta_path": "",
            "byte_start": start,
            "byte_end": end,
        }],
    }


@_checks_whole_tables
@_with_card_files
@_tells_no_mod
def import_from_json_patch(
    json_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    existing_mod_id: int | None = None,
) -> ModImportResult:
    """Import a mod from a JSON byte-patch file.

    Uses mount-time patching: stores the JSON file and applies patches
    from vanilla at Apply time. No PAZ extraction at import = instant import.

    Falls back to ENTR delta import if mount-time setup fails.
    """
    patch_data = detect_json_patch(json_path if json_path.is_file() else json_path)
    if patch_data is None:
        result = ModImportResult(json_path.stem)
        result.error = "Not a valid JSON patch mod."
        return result

    modinfo = _json_mod_modinfo(patch_data)
    mod_name = _json_mod_display_name(patch_data, json_path.stem)

    # Mount-time fast import: just store JSON, patches applied at Apply time
    from cdumm.storage.config import Config as _Config
    mods_dir = (
        get_cdmods_root(_Config(db) if db is not None else None, game_dir)
        / "mods"
    )
    fast_result = import_json_fast(
        patch_data, game_dir, db, mods_dir, mod_name,
        existing_mod_id=existing_mod_id, modinfo=modinfo)

    if fast_result is not None and fast_result.get("changed_files"):
        result = ModImportResult(mod_name)
        result.changed_files = fast_result["changed_files"]
        result.mod_id = fast_result.get("mod_id")
        if patch_data.get("patches"):
            _store_json_patches(db, result, patch_data, game_dir)
        return result

    # Fallback: ENTR delta import (if fast import failed, e.g. game file not found)
    if fast_result is None:
        logger.info("Fast import failed for '%s', falling back to ENTR import", mod_name)
        from cdumm.engine.json_patch_handler import import_json_as_entr
        entr_result = import_json_as_entr(
            patch_data, game_dir, db, deltas_dir, mod_name,
            existing_mod_id=existing_mod_id, modinfo=modinfo)

        if entr_result is None:
            result = ModImportResult(mod_name)
            result.error = (
                "Failed to apply JSON patches to game files."
                + _still_installed_note(existing_mod_id))
            return result

        if entr_result.get("version_mismatch"):
            result = ModImportResult(mod_name)
            game_ver = entr_result.get("game_version", "unknown")
            mismatched = entr_result.get("mismatched", 0)
            result.error = (
                f"This mod is incompatible with the current game version. "
                f"{mismatched} byte patches don't match. The game data has "
                f"changed since this mod was created (mod targets version "
                f"{game_ver}). The mod author needs to update it."
                + _still_installed_note(existing_mod_id))
            return result

        if not entr_result["changed_files"]:
            result = ModImportResult(mod_name)
            result.error = (
                "This mod's changes are already present in your game files. "
                "Nothing to apply.")
            return result

        result = ModImportResult(mod_name)
        result.changed_files = entr_result["changed_files"]
        if patch_data.get("patches"):
            _store_json_patches(db, result, patch_data, game_dir)
        return result

    # fast_result returned but empty changed_files
    result = ModImportResult(mod_name)
    result.error = (
        "This mod's changes are already present in your game files. "
        "Nothing to apply.")
    return result


def _table_patch_note(db: Database, mod_id: int | None, patch_data: dict,
                      game_dir: Path, skipped: Iterable[dict] = ()) -> str:
    """What Apply will make of a byte patch just imported, its data table
    changes and the others; never fails the import. ``skipped``: the files
    the importer itself says it skipped."""
    from cdumm.engine.format3_apply import byte_patch_note
    from cdumm.engine.json_patch_handler import unfit_note
    notes = []
    for check, args in ((byte_patch_note, (db, mod_id, patch_data, game_dir)),
                        (unfit_note, (patch_data, game_dir, db, mod_id, [
                            str(s.get("game_file")) for s in skipped]))):
        try:
            notes.append(check(*args))
        except Exception:
            logger.warning("changes of mod %s not checked at import",
                           mod_id, exc_info=True)
    return "\n".join(n for n in notes if n)


def _store_json_patches(db: Database, result, patch_data: dict,
                        game_dir: Path) -> None:
    """Store original JSON patch data in mod_deltas for three-way merge.

    Maps each game_file in the JSON to its mod_deltas row via PAMT lookup,
    then stores the changes array as json_patches. Also adds to ``result``
    what Apply will do with its data table changes.
    """
    import json
    from cdumm.engine.json_patch_handler import (
        _find_pamt_entry, backup_entry, files_told,
    )

    # Get the mod_id from the result's changed files
    if not result.changed_files:
        return

    # Find mod_id from the first delta
    # (a table only a DLC has gets no delta)
    first_delta = next((c["delta_path"] for c in result.changed_files
                        if c.get("delta_path")), None)
    row = db.connection.execute(
        "SELECT mod_id FROM mod_deltas WHERE delta_path = ? LIMIT 1",
        (first_delta,)).fetchone() if first_delta else None
    # a bare .json file's rows have no delta: the result names the mod
    mod_id = row[0] if row else result.mod_id
    if mod_id is None:
        return
    _add_note(result, _table_patch_note(
        db, mod_id, patch_data, game_dir, result.skipped_files))
    if not row:
        return

    from cdumm.storage.config import Config as _Config
    vanilla_dir = (
        get_cdmods_root(_Config(db) if db is not None else None, game_dir)
        / "vanilla"
    )
    base_dir = vanilla_dir if vanilla_dir.exists() else game_dir

    for patch in files_told(game_dir, base_dir)(patch_data).get(
            "patches", []):
        game_file = patch.get("game_file")
        changes = patch.get("changes")
        if not game_file or not changes:
            continue

        # Find which PAZ file contains this game file
        entry = (backup_entry(game_file, base_dir, game_dir)
                 or _find_pamt_entry(game_file, game_dir))
        if not entry:
            continue

        # The PAZ file path in mod_deltas
        pamt_dir = os.path.basename(os.path.dirname(entry.paz_file))
        paz_file_path = f"{pamt_dir}/{entry.paz_index}.paz"

        # Store the patches JSON on the matching mod_deltas row
        patches_json = json.dumps({
            "game_file": game_file,
            "entry_path": entry.path,
            "changes": changes,
        })

        # Update the specific mod_deltas row for this entry
        # (scoped to entry_path to avoid overwriting other entries in same PAZ)
        updated = db.connection.execute(
            "UPDATE mod_deltas SET json_patches = ? "
            "WHERE mod_id = ? AND entry_path = ?",
            (patches_json, mod_id, entry.path),
        ).rowcount
        if not updated:
            # Fallback for mods without entry_path (old SPRS deltas)
            db.connection.execute(
                "UPDATE mod_deltas SET json_patches = ? "
                "WHERE mod_id = ? AND file_path LIKE ? AND json_patches IS NULL",
                (patches_json, mod_id, f"{pamt_dir}/%"),
            )

    db.connection.commit()
    logger.info("Stored JSON patch data for mod %d (%d patches)",
                mod_id, len(patch_data.get("patches", [])))


class _StagedReplace:
    """The new version of a mod being re-imported, held back until the
    whole pass has succeeded.

    The new delta files go to ``deltas/<id>/v-<random>/`` and the rows,
    vanilla sizes and metadata stay here; _swap_in_replacement then puts
    them in place of the installed version's in one transaction. Until
    that commit the installed version is untouched, and after it no row
    names the old files, so the commit alone is the switch.
    """

    def __init__(self, deltas_dir: Path, mod_id: int) -> None:
        self.mod_id = mod_id
        self.deltas_dir = deltas_dir
        parent = deltas_dir / str(mod_id)
        parent.mkdir(parents=True, exist_ok=True)
        self.dir = Path(tempfile.mkdtemp(prefix="v-", dir=parent))
        # (file_path, delta_path, byte_start, byte_end, is_new,
        #  vanilla_hash, entry_path), as mod_deltas stores them
        self.rows: list[tuple] = []
        self.vanilla_sizes: dict[str, int] = {}
        self.meta: dict[str, object] = {}
        # The folder to archive as sources/<id>, when this version should
        self.source: Path | None = None
        self.live = False

    def add_row(self, file_path: str, delta_path: Path,
                byte_start: int | None, byte_end: int | None, *, is_new: int = 0,
                vanilla_hash: str | None = None,
                entry_path: str | None = None) -> None:
        self.rows.append((file_path, str(delta_path), byte_start, byte_end,
                          is_new, vanilla_hash, entry_path))

    def discard(self) -> None:
        """Delete the staged files, unless the swap committed rows that
        point at them."""
        if not self.live:
            _remove_tree(self.dir)


def _with_ranges(chunk: bytes, offset: int,
                 ranges: list[tuple[int, bytes]]) -> bytes:
    """``chunk``, read from a file at ``offset``, with a range backup's
    vanilla bytes (apply_engine._load_range_backup) put back."""
    end = offset + len(chunk)
    buf = None
    for start, data in ranges:
        lo, hi = max(start, offset), min(start + len(data), end)
        if lo < hi:
            if buf is None:
                buf = bytearray(chunk)
            buf[lo - offset:hi - offset] = data[lo - start:hi - start]
    return chunk if buf is None else bytes(buf)


def _is_inside(path: Path, folder: Path) -> bool:
    try:
        path, folder = path.resolve(), folder.resolve()
    except OSError:
        return False
    return path == folder or folder in path.parents


def _remove_tree(path: Path) -> None:
    """Delete a folder, read-only files included, as best effort.

    shutil.copy2 keeps a mod file's read-only attribute when the importer
    copies it into deltas/<id> or sources/<id>, and Windows won't delete
    such a file. What can't be deleted (a file held open) is left to the
    startup sweep."""
    from cdumm.engine.mod_manager import _rmtree_clearing_read_only
    try:
        _rmtree_clearing_read_only(path)
    except OSError as e:
        if path.exists():
            logger.debug("Could not delete %s: %s", path, e)


def _stage_source_refresh(db: Database, deltas_dir: Path, mod_id: int,
                          source: Path | None) -> Path | None:
    """Copy the new version's files (``source``) next to ``sources/<id>``
    when the update should refresh it, and return that copy (None: keep
    it as is). A copy that fails is deleted and the error raised; the
    caller then goes ahead with the old ``sources/<id>``.

    Both replaces use it: the swap, and the replace by a version that is
    only XML/CSS/HTML patches (_register_partial_patches_into_result).

    Reimport from source and Start Recovery rebuild a mod from
    ``sources/<id>``, so a refreshed delta set with the old source there
    would be rolled back to the old version by the next of them. It is
    refreshed only where the importer put it in the first place:

    - not when the import reads ``sources/<id>`` itself (Reimport from
      source), which needs no copy and must not lose its input;
    - not for a configurable mod, whose source the GUI manages (the cog's
      variant pack, kept through ``source_path``);
    - not when ``source_path`` points anywhere else.
    """
    sources_dir = deltas_dir.parent / "sources" / str(mod_id)
    if source is None or _is_inside(source, sources_dir):
        return None
    row = db.connection.execute(
        "SELECT source_path, configurable FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    if row is None or row[1]:
        return None
    if row[0] and not _is_inside(Path(row[0]), sources_dir):
        return None
    sources_dir.parent.mkdir(parents=True, exist_ok=True)
    # A leading dot is never a mod id, so a copy a crash leaves behind is
    # removed by cleanup_orphaned_deltas.
    copy = Path(tempfile.mkdtemp(prefix=f".{mod_id}-", dir=sources_dir.parent))
    try:
        shutil.copytree(source, copy, dirs_exist_ok=True)
    except BaseException:
        _remove_tree(copy)
        raise
    return copy


def _move_source_copy_in(sources_dir: Path, source_copy: Path) -> OSError | None:
    """Put a replace's source copy (_stage_source_refresh) in place of
    ``sources/<id>``, after the database commit. Best effort: returns the
    error that kept it out (on Windows, a file in ``sources/<id>`` held
    open), else None, and puts the old folder back if it was already
    moved aside.

    The old folder's name says which mod it belongs to: when CDUMM is cut
    off between the two renames, the next start puts the copy in place
    (mod_manager._finish_cut_off_swaps)."""
    old = source_copy.with_name(f"{source_copy.name}-{sources_dir.name}-old")
    move_error: OSError | None = None
    try:
        if sources_dir.exists():
            os.replace(sources_dir, old)
        os.replace(source_copy, sources_dir)
    except OSError as e:
        logger.warning("Could not refresh %s with the new version's "
                       "files: %s", sources_dir, e)
        move_error = e
        if old.exists() and not sources_dir.exists():
            with contextlib.suppress(OSError):
                os.replace(old, sources_dir)
        if not sources_dir.exists():
            # Neither would go in: the next start tries again. The old
            # folder of an earlier update that ended here goes with this
            # newer copy now, or the next start would put the earlier in.
            if not old.exists():
                for waits in sources_dir.parent.glob(
                        f".*-{sources_dir.name}-old"):
                    with contextlib.suppress(OSError):
                        os.replace(waits, old)
            if old.exists():
                return move_error
    _remove_tree(old)
    _remove_tree(source_copy)
    return move_error


def _delete_replaced_delta_files(db: Database, mod_id: int, deltas_dir: Path,
                                 old_paths: set[str]) -> None:
    """After a replace's commit, delete the old version's delta files that
    no row names any more: inside ``deltas_dir`` only, never the mod's
    json_source, and read-only copies too, which nothing else deletes (no
    row names them, and the startup sweep removes only folders). A file
    it can't delete is logged and left."""
    from cdumm.engine.mod_manager import _unlink_clearing_read_only
    conn = db.connection
    json_source = conn.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()[0]
    # One pass over the table: delta_path has no index, so a lookup
    # per old file scanned all of mod_deltas once per file.
    named = {dp for (dp,) in conn.execute(
        "SELECT delta_path FROM mod_deltas") if dp in old_paths}
    for dp in old_paths - named:
        if (not dp or dp == json_source
                or not _is_inside(Path(dp), deltas_dir)):
            continue
        p = Path(dp)
        try:
            _unlink_clearing_read_only(p)
            if (p.parent.name.startswith("v-")
                    and not any(p.parent.iterdir())):
                p.parent.rmdir()
        except OSError as e:
            logger.debug("Could not delete the replaced delta %s: %s", p, e)


def _swap_in_replacement(db: Database, staged: _StagedReplace,
                         source_copy: Path | None) -> tuple[int, set[str]]:
    """Replace the installed version of ``staged.mod_id`` with the staged
    one, in one transaction.

    Files and entries only the installed version changed are recorded in
    pending_reverts (when it is applied), so the next Apply or Revert
    undoes them like a disabled mod's. Its rows and vanilla sizes are
    deleted and the staged ones inserted. The mods row itself stays, so
    its id, priority, enabled state, config and profile membership do.

    Returns how many game paths were recorded, and the old rows' delta
    paths for _after_replacement.
    """
    from cdumm.engine.pending_reverts import record_replaced_paths
    conn = db.connection
    mod_id = staged.mod_id
    if conn.in_transaction:
        # Committing here would make someone else's half-done writes part
        # of the swap.
        raise RuntimeError(
            "the database had uncommitted changes before the swap")
    meta = dict(staged.meta)
    if source_copy is not None:
        meta["source_path"] = str(
            staged.deltas_dir.parent / "sources" / str(mod_id))
    conn.execute("BEGIN IMMEDIATE")
    try:
        old_paths = {dp for (dp,) in conn.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (mod_id,))}
        sets = "".join(f"{col} = ?, " for col in meta)
        updated = conn.execute(
            f"UPDATE mods SET {sets}last_apply_skipped_count = 0, "
            "last_apply_skip_summary = NULL WHERE id = ?",
            (*meta.values(), mod_id)).rowcount
        if updated != 1:
            raise RuntimeError(f"mod {mod_id} is no longer in the database")
        _clear_json_patch(conn, mod_id)
        recorded = record_replaced_paths(
            conn, mod_id, {(r[0], r[6] is not None) for r in staged.rows})
        conn.execute("DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        conn.execute(
            "DELETE FROM mod_vanilla_sizes WHERE mod_id = ?", (mod_id,))
        conn.executemany(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, is_new, vanilla_hash, entry_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(mod_id, *r) for r in staged.rows])
        conn.executemany(
            "INSERT INTO mod_vanilla_sizes (mod_id, file_path, vanilla_size) "
            "VALUES (?, ?, ?)",
            [(mod_id, fp, size) for fp, size in staged.vanilla_sizes.items()])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    staged.live = True
    return recorded, old_paths


def _source_not_saved_note(sources_dir: Path, error: BaseException) -> str:
    """The result's info line when an update is installed but its files
    didn't reach ``sources/<id>``."""
    note = ("The new version is installed, but its files could not be "
            f"saved for Reimport from source ({error})")
    if sources_dir.exists():
        return note + ", which still has the previous version's."
    return note + "."


def _after_replacement(db: Database, staged: _StagedReplace, game_dir: Path,
                       source_copy: Path | None,
                       old_paths: set[str]) -> OSError | None:
    """Tidy up after a committed swap. Best effort, never raises: the new
    version is installed either way.

    Makes the next Apply run in full, moves the new source copy into
    ``sources/<id>`` (_move_source_copy_in) and deletes the old delta
    files no row names any more (_delete_replaced_delta_files).

    Returns the error that kept the copy out of ``sources/<id>`` (on
    Windows, a file there held open), else None.
    """
    mod_id = staged.mod_id
    move_error: OSError | None = None
    try:
        # First: it is quick, and the deletes below can take a while.
        from cdumm.engine.apply_engine import invalidate_apply_fingerprint
        from cdumm.storage.config import Config as _Config
        invalidate_apply_fingerprint(game_dir, _Config(db))
        if source_copy is not None:
            move_error = _move_source_copy_in(
                staged.deltas_dir.parent / "sources" / str(mod_id), source_copy)
        _delete_replaced_delta_files(db, mod_id, staged.deltas_dir, old_paths)
    except Exception as e:  # noqa: BLE001 - never fail an installed update
        logger.warning("Cleanup after replacing mod %d failed: %s", mod_id, e)
    return move_error


def _process_extracted_files(
    extracted_dir: Path,
    game_dir: Path,
    db: Database,
    snapshot: SnapshotManager,
    deltas_dir: Path,
    mod_name: str,
    existing_mod_id: int | None = None,
    modinfo: dict | None = None,
    source_archive_dir: Path | None = None,
    *, append: bool = False,
) -> ModImportResult:
    """Common logic for zip and folder imports: match files, generate deltas, store.

    If existing_mod_id is provided, the import replaces that mod's
    installed version (an update, a cog variant switch, Reimport from
    source or Start Recovery). It used to only add the new rows next to
    the old ones, so files and entries only the old version changed
    stayed in the mod. Now the new version is staged (_StagedReplace)
    and swapped in once the pass has succeeded; any failure, returned or
    raised, leaves the installed version as it was. What only the old
    version changed in the game is recorded in pending_reverts, so the
    next Apply or Revert undoes it.

    ``append`` adds the rows to ``existing_mod_id`` instead: the
    mixed-format loose pass writes onto the row its first pass made.
    Like XML/CSS/HTML patch registration after this function returns, it
    runs after the first pass's swap, so a failure there leaves the mod
    where a fresh import of the same input would.

    ``source_archive_dir`` is the directory copied to
    ``CDMods/sources/<mod_id>/`` for reimport-from-source. It defaults to
    ``extracted_dir``, which is correct for plain PAZ mods. Converted
    formats (Crimson Browser, loose-file, texture) must pass the ORIGINAL
    extracted archive here: ``extracted_dir`` for those is the
    post-conversion .paz/.pamt output, which carries vanilla-relative
    offsets frozen at import time and no manifest, so archiving it makes
    reimport re-apply stale bytes instead of re-converting against the
    current vanilla (GitHub #165, jikulopo). A replace refreshes it when
    _stage_source_refresh says so.
    """
    if existing_mod_id is None or append:
        return _add_listed_textures(_process_extracted_files_impl(
            extracted_dir, game_dir, db, snapshot, deltas_dir, mod_name,
            existing_mod_id, modinfo, source_archive_dir,
            staged=None, append=append),
            extracted_dir, game_dir, db, snapshot, deltas_dir)

    staged = _StagedReplace(deltas_dir, existing_mod_id)
    try:
        result = _process_extracted_files_impl(
            extracted_dir, game_dir, db, snapshot, deltas_dir, mod_name,
            existing_mod_id, modinfo, source_archive_dir,
            staged=staged, append=False)
        if (result.error is None and not staged.rows
                and not (source_archive_dir is None
                         and _scan_xml_patches(extracted_dir))):
            # Swapping in an empty set would uninstall the mod. Unless the
            # caller then registers XML/CSS/HTML patches from this folder
            # (_register_partial_patches_into_result), as it does for a
            # fresh import of a version whose only change is a patch.
            result.error = "This version of the mod produced no changes to install."
            result.mod_id = existing_mod_id
        source_copy = source_error = None
        if result.error is None:
            try:
                source_copy = _stage_source_refresh(
                    db, deltas_dir, existing_mod_id, staged.source)
            except Exception as e:  # noqa: BLE001 - best effort
                # Like a fresh import's archive step, a failed copy (a full
                # disk, a path too long) doesn't stop the update;
                # sources/<id> keeps the old version's files.
                logger.warning("Could not copy the new version's files for "
                               "sources/%d: %s", existing_mod_id, e)
                source_error = e
            try:
                recorded, old_paths = _swap_in_replacement(
                    db, staged, source_copy)
            except Exception as e:
                logger.exception("Could not replace mod %d with the new "
                                 "version", existing_mod_id)
                result.error = f"Could not replace the installed version: {e}"
                if source_copy is not None:
                    _remove_tree(source_copy)
            else:
                logger.info(
                    "Replaced mod %d with the new version (%d rows); %d game "
                    "path(s) only the old version changed are recorded for "
                    "the next Apply to undo",
                    existing_mod_id, len(staged.rows), recorded)
                # A copy that failed above, or a move into sources/<id>
                # that failed after the commit, is reported the same way.
                source_error = _after_replacement(
                    db, staged, game_dir, source_copy, old_paths) or source_error
                if source_error is not None:
                    note = _source_not_saved_note(
                        deltas_dir.parent / "sources" / str(existing_mod_id),
                        source_error)
                    result.info = (f"{result.info}\n{note}" if result.info
                                   else note)
        if result.error is not None:
            result.error += _still_installed_note(existing_mod_id)
    finally:
        staged.discard()
    return _add_listed_textures(
        result, extracted_dir, game_dir, db, snapshot, deltas_dir)


def _textures_listed(root: Path, matches: list[tuple]) -> list[str]:
    """The new textures under ``root`` that a texture list among
    ``matches`` names: without them its icons are blank."""
    from cdumm.engine.texture_lists import textures_named
    named: set[str] = set()
    for _path, source, entry in matches:
        if entry.path.lower().endswith(".xml"):
            named |= textures_named(source.read_bytes())
    if not named:
        return []
    have = {m[1] for m in matches}
    return [p.relative_to(root).as_posix() for p in sorted(root.rglob("*"))
            if p.name.lower() in named and p not in have and p.is_file()]


def _add_listed_textures(
    result: ModImportResult, root: Path, game_dir: Path, db: Database,
    snapshot: SnapshotManager, deltas_dir: Path,
) -> ModImportResult:
    """Add the textures of ``_textures_listed`` to the mod just imported."""
    rels = result.listed_textures
    if not rels or result.error or result.mod_id is None:
        return result
    why: dict[str, str] = {}
    _res, added, used = _install_new_game_files(
        root, rels, result.mod_id, result.name, game_dir, db, snapshot,
        deltas_dir, why)
    if added:
        result.changed_files = list(result.changed_files) + added
        _add_note(result, _new_files_note(added))
    _note_left_out(result, root, [root / r for r in rels if r not in used],
                   why)
    return result


def _process_extracted_files_impl(
    extracted_dir: Path,
    game_dir: Path,
    db: Database,
    snapshot: SnapshotManager,
    deltas_dir: Path,
    mod_name: str,
    existing_mod_id: int | None,
    modinfo: dict | None,
    source_archive_dir: Path | None,
    *, staged: _StagedReplace | None, append: bool,
) -> ModImportResult:
    """_process_extracted_files' pass. With ``staged`` (replace mode) it
    writes nothing to the database: rows, sizes and metadata go to
    ``staged`` and delta files to its folder."""
    import time as _time
    _stage_t0 = _time.perf_counter()
    _stage_log: list[tuple[str, float]] = []  # (stage, ms)

    def _stage(name: str) -> None:
        nonlocal _stage_t0
        now = _time.perf_counter()
        _stage_log.append((name, (now - _stage_t0) * 1000))
        _stage_t0 = now

    result = ModImportResult(mod_name)

    _emit_progress(2, f"Matching files for {mod_name}...")
    # Converted output (the loose pass included) keeps the old standalone
    # rule; see _detect_standalone_mod.
    matches = _match_game_files(
        extracted_dir, game_dir, snapshot,
        keep_size_rule=append or source_archive_dir is not None)
    _stage("match_game_files")
    if not matches:
        # Last-chance fallback before rejecting: try resolving every
        # file in the drop against the game's PAMT entries directly.
        # Catches manifest-less loose-file mods that ship raw
        # replacement files at the engine's INNER path layout
        # (character/.../foo.pac, gamedata/binary__/.../skill.pabgb,
        # etc.) — the JMM-supported pattern that ``_match_game_files``
        # was missing because its snapshot index only knows
        # PAZ-archive paths. Verified 2026-05-09 against mod 1299
        # Aeserion mesh and mod 2406 Healthbar Always On.
        raw_matches = _detect_raw_file_replacements_via_pamt(
            extracted_dir, game_dir)
        _stage("raw_file_pamt_match")
        raw_matches, paloc_problems = _vet_loose_string_tables(raw_matches)
        if paloc_problems:
            refused = ModImportResult(mod_name)
            refused.error = (
                "This mod's string table(s) can't be installed: "
                + "; ".join(paloc_problems))
            return refused
        # Two different copies of one data table are options to choose
        # from; the last one would quietly win.
        from cdumm.archive.table_ext import is_table_path
        options: dict[str, str] = {}
        tables = [m for m in raw_matches if is_table_path(m[2].path)]
        keep = {id(m) for m in _without_options(
            extracted_dir, tables, options)}
        if options:
            raw_matches = [m for m in raw_matches
                           if id(m) in keep or not is_table_path(m[2].path)]
            note = ("Not installed, because the mod holds more than one "
                    f"version of the same data table: "
                    f"{_short_list(sorted(options))}. Import it again with "
                    f"only the one you want.")
            if not raw_matches:
                result.error = note
                return result
            _add_note(result, note)
        if raw_matches:
            if staged is not None:
                # The swap refreshes sources/<id> from this, as below;
                # otherwise an update that only matches here leaves the
                # old version there for Reimport from source to rebuild.
                staged.source = (source_archive_dir
                                 if source_archive_dir is not None
                                 else extracted_dir)
            loose = _import_raw_file_replacements_as_entr(
                raw_matches, game_dir, db, deltas_dir,
                mod_name=mod_name,
                existing_mod_id=existing_mod_id,
                modinfo=modinfo,
                staged=staged,
            )
            loose.listed_textures = _textures_listed(
                extracted_dir, raw_matches)
            _add_note(loose, result.info or "")
            return loose
        # Build a short inventory of what we DID see so the user (and
        # we, when they paste the error) can tell what's wrong. Most
        # "unrecognized folder" reports have the mod in a non-standard
        # layout CDUMM can't auto-detect — listing the extensions we
        # found makes it obvious whether the drop was a readme, a
        # loose DDS, a weird JSON schema, etc.
        counts: dict[str, int] = {}
        total = 0
        json_files: list[Path] = []
        for p in extracted_dir.rglob("*"):
            if p.is_file():
                total += 1
                ext = p.suffix.lower() or "(no-ext)"
                counts[ext] = counts.get(ext, 0) + 1
                if ext == ".json":
                    json_files.append(p)
                if total > 500:  # cap so huge folders don't stall
                    break
        summary = ", ".join(f"{n} {ext}" for ext, n in sorted(
            counts.items(), key=lambda kv: -kv[1])[:6])

        # 2026-05-16: Double Resource Buff Effect Field JSON v2 (Nexus
        # 2276) shipped with missing commas between intent objects in
        # the targets[].intents[] array. Every Format 3 detector and
        # JSON-patch detector failed at json.load() and returned None,
        # so the import fell through to this generic "unrecognised
        # format" error. The mod author needed to know their JSON was
        # malformed, not that CDUMM did not support their format.
        # When the drop is JSON-only (no other recognised content) and
        # every .json fails to parse, surface the parse error with the
        # exact line/column so the mod author can fix it.
        import json as _json
        if json_files and total == len(json_files):
            parse_errors: list[str] = []
            for jp in json_files[:5]:
                try:
                    with open(jp, "r", encoding="utf-8-sig") as _f:
                        _json.load(_f)
                except _json.JSONDecodeError as _e_json:
                    parse_errors.append(
                        f"  {jp.name}: line {_e_json.lineno}, "
                        f"col {_e_json.colno}: {_e_json.msg}")
                except (OSError, UnicodeDecodeError) as _e_io:
                    parse_errors.append(f"  {jp.name}: {_e_io}")
            if parse_errors and len(parse_errors) == len(json_files[:5]):
                detail = "\n".join(parse_errors)
                result.error = (
                    f"This archive ships {len(json_files)} JSON "
                    f"file(s) but none of them parsed as valid JSON. "
                    f"The mod author likely typed the JSON by hand and "
                    f"missed a comma, bracket, or quote. Run the file "
                    f"through a JSON validator (e.g. jsonlint.com) and "
                    f"share these line numbers with the author:\n"
                    f"{detail}"
                )
                return result

        if counts.get(".pamt") and not counts.get(".paz"):
            result.error = (
                "This mod ships only an archive index (0.pamt), with no "
                "archive (.paz). Such an index can only point into your "
                "game's own archives, and this one doesn't match any game "
                "folder of your game version: it was made for another "
                "game version, or the download is incomplete. Get a "
                "version of the mod made for your game version.")
            return result
        result.error = (
            "This doesn't look like a CDUMM-supported mod. No PAZ/PAMT "
            "files, no valid JSON patch, no recognised Crimson Browser "
            f"manifest, and no DDS texture pack.\nFound {total} file(s): "
            f"{summary}\nIf this is a new format, paste the mod's "
            "Nexus page in the Bug Report card so we can add support."
        )
        return result

    matches = _drop_spare_indexes(matches)

    # A lone index no game folder matches: for another build. Refuse the
    # mod rather than install the rest of it without its index, unless it
    # ships an archive and the index is a spare.
    result.error, lost_note = _unmatched_index_problem(
        extracted_dir, matches, game_dir, db)
    if result.error is not None:
        return result
    if lost_note is not None:
        result.info = f"{result.info}\n{lost_note}" if result.info else lost_note

    # Archives CDUMM just built from the player's game out of a loose-file
    # or texture mod, the mixed-format loose pass (append) included.
    converted = source_archive_dir is not None or append

    # A copy of a game folder shipped as a new folder: import it as
    # changes to that folder, so only what differs is installed and the
    # checks for another game build below see it.
    check_only: list[tuple[str, Path, bool]] = []
    if not converted:
        matches, copy_notes, check_only = _remap_game_folder_copies(matches, game_dir, db)
        for note in copy_notes:
            result.info = f"{result.info}\n{note}" if result.info else note

    # An index-only mod whose index is the game's own changes nothing.
    same_index = ([] if converted
                  else _unchanged_index_only(matches, game_dir, db))
    if same_index:
        matches = [m for m in matches if m[0] not in same_index]
        same_msg = (
            f"This mod's archive index ({', '.join(same_index)}) is the "
            f"same as your game's, so it changes nothing.")
        if not matches:
            result.error = (
                f"{same_msg} There is nothing to install: the mod may be "
                f"made for another game version, or need another mod.")
            return result
        result.info = f"{result.info}\n{same_msg}" if result.info else same_msg

    if staged is not None:
        # A file the installed version added (not in the snapshot) is on
        # disk once it is applied, so the matcher takes it for a game file
        # and the new version would be diffed against the mod's own copy:
        # the same file then makes no row, and the next Apply deletes it as
        # dropped. It is still a file this mod adds.
        own_new = {fp for (fp,) in db.connection.execute(
            "SELECT DISTINCT file_path FROM mod_deltas "
            "WHERE mod_id = ? AND is_new = 1", (staged.mod_id,))}
        matches = [
            (rel, p, is_new or (rel in own_new
                                and snapshot.get_file_hash(rel) is None))
            for rel, p, is_new in matches]

    new_count = sum(1 for _, _, is_new in matches if is_new)
    mod_count = sum(1 for _, _, is_new in matches if not is_new)
    _emit_progress(5, f"Matched {len(matches)} files ({mod_count} existing, {new_count} new)")
    logger.info("Matched %d files (%d existing, %d new)", len(matches), mod_count, new_count)

    # Run health check on mod files before importing
    try:
        from cdumm.engine.mod_health_check import check_mod_health, auto_fix_matches
        mod_file_map = {rel: abs_path for rel, abs_path, _ in matches}
        result.health_issues = check_mod_health(mod_file_map, game_dir)
        if result.health_issues:
            critical = [i for i in result.health_issues if i.severity == "critical"]
            logger.info("Health check: %d issues (%d critical)",
                        len(result.health_issues), len(critical))
            # Auto-fix: filter out broken files from import
            fixed = auto_fix_matches(
                [(rel, p) for rel, p, _ in matches],
                result.health_issues, game_dir)
            # Rebuild matches with is_new flags preserved
            fixed_set = {rel for rel, _ in fixed}
            matches = [(rel, p, is_new) for rel, p, is_new in matches if rel in fixed_set]
            logger.info("After auto-fix: %d files to import", len(matches))
    except Exception as e:
        logger.warning("Health check failed (non-fatal): %s", e)
    _stage("health_check")

    # An index for a new folder with no archive points at nothing: the
    # game can't read a file from it. Say so instead of storing it.
    orphan_dirs = _orphan_index_dirs(matches)
    if orphan_dirs:
        orphan_msg = (
            f"This mod ships an archive index (0.pamt) for "
            f"{', '.join(orphan_dirs)} without the archive (.paz) it "
            f"indexes, and your game has no such folder, so there is "
            f"nothing for it to point into. The download may be "
            f"incomplete, or the mod may need files from another mod or "
            f"another game version.")
        matches = [(rel, p, n) for rel, p, n in matches
                   if rel.split("/", 1)[0] not in orphan_dirs]
        if not matches:
            result.error = orphan_msg
            return result
        result.info = (f"{result.info}\n{orphan_msg}" if result.info
                       else orphan_msg)

    # A copy of game archives made for another game build would revert
    # every file the game has updated since. Refuse it, file by file.
    added = _AddedArchives(matches)
    if not converted:
        stale, spares = _stale_archive_refusals(
            matches + check_only, extracted_dir, game_dir, db)
        if stale:
            result.error = (
                "CDUMM didn't import this mod:\n"
                + "\n".join(f"- {line}" for line in stale))
            return result
        if spares:
            matches = [m for m in matches if m[0] not in spares]
            spare_note = (
                f"CDUMM left out {', '.join(spares)}: an archive index made "
                f"for another game version, with no archive (.paz) beside "
                f"it, next to the files this mod installs.")
            result.info = (f"{result.info}\n{spare_note}" if result.info
                           else spare_note)
        loose_note = _left_out_loose_note(matches)
        added = _split_added_archives(
            matches, extracted_dir, game_dir, db)
        if added.error is not None:
            result.error = added.error
            return result
        matches = added.matches
        for note in filter(None, [*added.notes, loose_note]):
            result.info = f"{result.info}\n{note}" if result.info else note

    force_inplace = 1 if (modinfo and modinfo.get("force_inplace")) else 0
    # Use prettified name for DB storage
    mod_name = result.name
    # Override with modinfo name if provided
    if modinfo and modinfo.get("name"):
        mod_name = prettify_mod_name(modinfo["name"])

    raw_cm = modinfo.get("conflict_mode", "normal") if modinfo else "normal"
    conflict_mode = (raw_cm or "").strip().lower() if isinstance(raw_cm, str) else "normal"
    if conflict_mode not in ("normal", "override"):
        if raw_cm and raw_cm != "normal":
            logger.warning(
                "Invalid conflict_mode %r in modinfo.json, defaulting to 'normal'",
                raw_cm)
        conflict_mode = "normal"
    # Quick win F6: normalise language code to a short lowercase string
    # so EN / en don't bucket separately and "english" doesn't overflow
    # the 55px badge.
    raw_lang = modinfo.get("target_language") if modinfo else None
    if isinstance(raw_lang, str):
        raw_lang = raw_lang.strip().lower()
        if not raw_lang:
            target_language = None
        elif len(raw_lang) > 12:
            # 12 chars covers extended BCP47 tags like `zh-Hant-TW`
            # (10) and `sr-Latn-RS` (10) without truncation.
            logger.warning(
                "target_language %r too long, truncating to 12 chars",
                raw_lang)
            target_language = raw_lang[:12]
        else:
            target_language = raw_lang
    else:
        target_language = None

    # Stamp with current game version so we can detect outdated mods later
    game_ver_hash = None
    try:
        from cdumm.engine.version_detector import detect_game_version
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        pass

    if staged is not None:
        # Replace mode: the same metadata, written by the swap.
        mod_id = staged.mod_id
        if modinfo:
            staged.meta.update(
                author=modinfo.get("author"), version=modinfo.get("version"),
                description=modinfo.get("description"),
                force_inplace=force_inplace, game_version_hash=game_ver_hash,
                conflict_mode=conflict_mode, target_language=target_language)
        elif game_ver_hash:
            staged.meta["game_version_hash"] = game_ver_hash
    elif existing_mod_id is not None:
        mod_id = existing_mod_id
        # Update metadata if modinfo provided
        if modinfo:
            db.connection.execute(
                "UPDATE mods SET author=?, version=?, description=?, force_inplace=?, "
                "game_version_hash=?, conflict_mode=?, target_language=? WHERE id=?",
                (modinfo.get("author"), modinfo.get("version"), modinfo.get("description"),
                 force_inplace, game_ver_hash, conflict_mode, target_language, mod_id),
            )
        elif game_ver_hash:
            db.connection.execute(
                "UPDATE mods SET game_version_hash=? WHERE id=?",
                (game_ver_hash, mod_id))
    else:
        # Store mod in database
        priority = _next_priority(db)
        author = modinfo.get("author") if modinfo else None
        version = modinfo.get("version") if modinfo else None
        description = modinfo.get("description") if modinfo else None
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, version, description, "
            "force_inplace, game_version_hash, conflict_mode, target_language) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mod_name, "paz", priority, author, version, description, force_inplace,
             game_ver_hash, conflict_mode, target_language),
        )
        mod_id = cursor.lastrowid

    result.mod_id = mod_id

    # Archive mod source files for auto-reimport after game updates.
    # Copy the extracted files to CDMods/sources/<mod_id>/ so the mod
    # can be re-imported without the user providing the original files.
    # Skip when reusing an existing mod (e.g., second pass of mixed-format
    # import) — sources were already archived from the first pass. A
    # replace hands the folder to the swap (_stage_source_refresh).
    if staged is not None:
        staged.source = (source_archive_dir
                         if source_archive_dir is not None else extracted_dir)
    elif existing_mod_id is None:
        sources_dir = deltas_dir.parent / "sources" / str(mod_id)
        # For converted formats the caller passes the ORIGINAL archive so
        # reimport can re-detect + re-convert; plain PAZ mods leave this
        # None and the extracted dir itself is the source (#165).
        archive_src = (source_archive_dir
                       if source_archive_dir is not None else extracted_dir)
        try:
            if sources_dir.exists():
                shutil.rmtree(sources_dir)
            shutil.copytree(archive_src, sources_dir, dirs_exist_ok=True)
            db.connection.execute(
                "UPDATE mods SET source_path = ? WHERE id = ?",
                (str(sources_dir), mod_id))
            logger.info("Archived mod source: %s -> %s", mod_name, sources_dir)
        except Exception as e:
            logger.warning("Failed to archive mod source: %s", e)

    _stage("db_setup")
    delta_root = staged.dir if staged is not None else deltas_dir / str(mod_id)
    total_matches = len(matches)
    _paz_entr_handled: set[str] = set()  # PAZ/PAMT files handled by entry-level import
    _skipped_paz: list[str] = []  # large archives left out (no FULL_COPY)
    _fp_sub_timings: dict[str, float] = {
        "is_new_file": 0.0,       # new-file copy path
        "paz_entr_import": 0.0,   # large PAZ via ENTR decomposition
        "fast_track_copy": 0.0,   # FULL_COPY for large different-size files
        "streaming_sparse": 0.0,  # streaming sparse delta (Rust sparse-diff)
        "small_bsdiff": 0.0,      # standard bsdiff for files <10MB
        "skipped_entr": 0.0,      # PAMT/PAZ already handled by ENTR
        "other": 0.0,
    }
    for match_idx, (rel_path, extracted_path, is_new) in enumerate(matches):
        pct = int((match_idx / max(total_matches, 1)) * 90) + 5
        size_mb = extracted_path.stat().st_size / 1048576
        _emit_progress(pct, f"Processing {rel_path} ({size_mb:.0f} MB)...")
        time.sleep(0)  # yield GIL so GUI stays responsive
        _iter_start = time.perf_counter()
        _iter_branch = "other"
        try:
            # Skip files already handled by entry-level PAZ decomposition
            if rel_path in _paz_entr_handled:
                _iter_branch = "skipped_entr"
                logger.info("Skipping %s — handled by entry-level PAZ import", rel_path)
                continue

            if is_new:
                _iter_branch = "is_new_file"
                # New file — store full copy, no delta needed
                safe_name = rel_path.replace("/", "_") + ".newfile"
                delta_path = delta_root / safe_name
                delta_path.parent.mkdir(parents=True, exist_ok=True)
                # Auto-fix PAMT CRC for new files too
                if rel_path.endswith(".pamt"):
                    raw = (added.indexes.get(rel_path)
                           or extracted_path.read_bytes())
                    if len(raw) >= 12:
                        raw = _verify_and_fix_pamt_crc(raw, rel_path)
                        delta_path.parent.mkdir(parents=True, exist_ok=True)
                        delta_path.write_bytes(raw)
                    else:
                        shutil.copy2(extracted_path, delta_path)
                else:
                    shutil.copy2(extracted_path, delta_path)

                file_size = delta_path.stat().st_size
                if staged is not None:
                    staged.add_row(rel_path, delta_path, 0, file_size, is_new=1)
                else:
                    db.connection.execute(
                        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end, is_new) "
                        "VALUES (?, ?, ?, ?, ?, 1)",
                        (mod_id, rel_path, str(delta_path), 0, file_size),
                    )

                result.changed_files.append({
                    "file_path": rel_path,
                    "delta_path": str(delta_path),
                    "is_new": True,
                })
                logger.info("Stored new file: %s (%d bytes)", rel_path, file_size)
                continue

            # Use vanilla backup if available (accurate base for delta),
            # fall back to current game file
            from cdumm.engine.game_source import backup_file
            from cdumm.storage.config import Config as _Config
            vanilla_root = get_cdmods_root(
                _Config(db) if db is not None else None, game_dir) / "vanilla"
            vanilla_path = game_dir / rel_path.replace("/", os.sep)
            vanilla_source = backup_file(vanilla_root, rel_path) or vanilla_path
            if not vanilla_source.exists():
                logger.warning("Vanilla file not found for %s, skipping", rel_path)
                continue
            # With no full backup, Apply may have kept only the bytes it
            # overwrote (a .vranges range backup), and the game file then
            # holds a mod's bytes there, the re-imported mod's own
            # included. The byte-delta branches below put the vanilla
            # bytes back before diffing, as Revert does.
            vanilla_ranges = None
            if vanilla_source == vanilla_path:
                from cdumm.engine.apply_engine import _load_range_backup
                vanilla_ranges = _load_range_backup(vanilla_root, rel_path)

            mod_size = extracted_path.stat().st_size
            van_size = vanilla_source.stat().st_size

            # ── Entry-level decomposition for PAZ files ──────────────
            # Instead of storing byte-level diffs of the entire PAZ, decompose
            # into ENTR deltas per PAMT entry. This way two mods modifying
            # different entries in the same PAZ compose correctly.
            #
            # ALL .paz files take this path, not just large ones. The
            # original v1.8.0 gate (mod_size > 10 MB) was a perf
            # heuristic from when the decomposer was new; it routed
            # every SMALL shared PAZ (0003's materials/renderpass
            # configs are 760 KB) to vanilla-anchored raw byte diffs,
            # which cannot compose, so two mods editing DIFFERENT
            # files in the same small PAZ were winner-takes-all.
            # GitHub #199 follow-up (RoGreat, 2026-06-11): VAXIS Water
            # Physics + Enhanced Internal Graphics both edit 0003 with
            # zero file overlap and Internal Graphics was dropped
            # wholesale. Decomposition of a small PAZ is cheap, and
            # the byte-level fallback below still exists for files
            # the decomposer cannot handle.
            if rel_path.endswith(".paz"):
                _iter_branch = "paz_entr_import"
                entr_ok = _try_paz_entry_import(
                    extracted_path, vanilla_source, rel_path,
                    extracted_dir, game_dir, mod_id, db, deltas_dir, result,
                    staged=staged, converted=converted)
                if entr_ok:
                    # Also mark the corresponding PAMT as handled — the apply
                    # engine rebuilds it from ENTR delta updates
                    _paz_entr_handled.add(rel_path)
                    pamt_rel = rel_path.rsplit("/", 1)[0] + "/0.pamt"
                    _paz_entr_handled.add(pamt_rel)
                    continue
                # For large PAZ files (>100MB), don't fall back to FULL_COPY.
                # A 900MB full copy is the old broken format. Skip the file —
                # the mod will show "outdated" and need reimporting from a
                # fresh download, or the mod author needs to update it.
                if mod_size > 100 * 1024 * 1024:
                    logger.warning(
                        "Skipping %s (%.0f MB) — ENTR decomposition failed, "
                        "refusing to store full PAZ copy. Mod may be outdated.",
                        rel_path, mod_size / 1048576)
                    _skipped_paz.append(rel_path)
                    continue

            # ── Fast-track for different-size large files ─────────────
            # When the mod file is a different size from vanilla, it's a true
            # full replacement — store as FULL_COPY with streaming I/O.
            # Same-size files use the standard sparse delta path so multiple
            # mods can compose their changes at different byte ranges.
            FAST_TRACK_THRESHOLD = 10 * 1024 * 1024  # 10MB

            if mod_size > FAST_TRACK_THRESHOLD and mod_size != van_size:
                _iter_branch = "fast_track_copy"
                from cdumm.engine.delta_engine import FULL_COPY_MAGIC
                safe_name = rel_path.replace("/", "_") + ".bsdiff"
                delta_path = delta_root / safe_name
                delta_path.parent.mkdir(parents=True, exist_ok=True)

                with open(delta_path, "wb") as out:
                    out.write(FULL_COPY_MAGIC)
                    with open(extracted_path, "rb") as inp:
                        shutil.copyfileobj(inp, out, length=1024 * 1024)

                if staged is not None:
                    staged.add_row(rel_path, delta_path, 0, mod_size)
                    staged.vanilla_sizes[rel_path] = van_size
                else:
                    db.connection.execute(
                        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                        "byte_start, byte_end, is_new) VALUES (?, ?, ?, 0, ?, 0)",
                        (mod_id, rel_path, str(delta_path), mod_size),
                    )
                    db.connection.execute(
                        "INSERT OR REPLACE INTO mod_vanilla_sizes "
                        "(mod_id, file_path, vanilla_size) VALUES (?, ?, ?)",
                        (mod_id, rel_path, van_size),
                    )
                result.changed_files.append({
                    "file_path": rel_path,
                    "delta_path": str(delta_path),
                    "byte_ranges": [(0, mod_size)],
                })
                logger.info("Fast-track import: %s (%.1f MB, different size)",
                            rel_path, mod_size / 1048576)
                continue

            # ── Streaming sparse delta for large same-size files ─────
            # For files >10MB with same size, generate SPRS delta by streaming
            # both files in 1MB chunks. Never loads the full files into memory.
            # This handles 912MB PAZ files in ~2 seconds with ~2MB RAM.
            if mod_size > FAST_TRACK_THRESHOLD and mod_size == van_size:
                _iter_branch = "streaming_sparse"
                import struct
                from cdumm.engine.delta_engine import SPARSE_MAGIC

                # Use Rust-native byte-diff scanner when available — replaces
                # a Python byte-by-byte loop that ran 1M iterations per 1MB
                # chunk. Measured 34x faster on 10MB with scattered diffs.
                try:
                    from cdumm_native import find_sparse_diffs as _native_diffs
                except ImportError:
                    _native_diffs = None

                CHUNK = 1024 * 1024
                patches: list[tuple[int, bytes]] = []
                identical = True

                with open(vanilla_source, "rb") as fv, open(extracted_path, "rb") as fm:
                    offset = 0
                    while True:
                        cv = fv.read(CHUNK)
                        cm = fm.read(CHUNK)
                        if not cv:
                            break
                        if vanilla_ranges:
                            cv = _with_ranges(cv, offset, vanilla_ranges)
                        if cv != cm:
                            identical = False
                            if _native_diffs is not None:
                                patches.extend(_native_diffs(cv, cm, offset))
                            else:
                                # Python fallback — byte-by-byte scan.
                                in_diff = False
                                diff_start = 0
                                for i in range(len(cv)):
                                    if cv[i] != cm[i]:
                                        if not in_diff:
                                            diff_start = offset + i
                                            in_diff = True
                                    else:
                                        if in_diff:
                                            patches.append((diff_start, cm[diff_start - offset:i]))
                                            in_diff = False
                                if in_diff:
                                    patches.append((diff_start, cm[diff_start - offset:]))
                        offset += len(cv)

                if identical:
                    logger.debug("File %s identical to vanilla, skipping", rel_path)
                    continue

                # Build SPRS delta
                buf = bytearray(SPARSE_MAGIC)
                buf += struct.pack("<I", len(patches))
                for off, data in patches:
                    buf += struct.pack("<QI", off, len(data))
                    buf += data
                delta_bytes = bytes(buf)

                safe_name = rel_path.replace("/", "_") + ".bsdiff"
                delta_path = delta_root / safe_name
                save_delta(delta_bytes, delta_path)

                import hashlib
                # Use streaming to get byte ranges without re-reading
                for off, data in patches:
                    bs, be = off, off + len(data)
                    if staged is not None:
                        staged.add_row(rel_path, delta_path, bs, be)
                        continue
                    db.connection.execute(
                        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                        "byte_start, byte_end, is_new) VALUES (?, ?, ?, ?, ?, 0)",
                        (mod_id, rel_path, str(delta_path), bs, be),
                    )

                if staged is not None:
                    staged.vanilla_sizes[rel_path] = van_size
                else:
                    db.connection.execute(
                        "INSERT OR REPLACE INTO mod_vanilla_sizes "
                        "(mod_id, file_path, vanilla_size) VALUES (?, ?, ?)",
                        (mod_id, rel_path, van_size),
                    )
                result.changed_files.append({
                    "file_path": rel_path,
                    "delta_path": str(delta_path),
                    "byte_ranges": [(off, off + len(d)) for off, d in patches],
                })
                logger.info("Streaming delta: %s (%.1f MB, %d patches, %d bytes changed)",
                            rel_path, mod_size / 1048576, len(patches),
                            sum(len(d) for _, d in patches))
                continue

            # ── Standard delta path for small files (<10MB) ───────────
            _iter_branch = "small_bsdiff"
            vanilla_bytes = vanilla_source.read_bytes()
            if vanilla_ranges:
                vanilla_bytes = _with_ranges(vanilla_bytes, 0, vanilla_ranges)
            modified_bytes = extracted_path.read_bytes()

            # Auto-fix PAMT CRC if it's wrong (common mod authoring mistake)
            if rel_path.endswith(".pamt") and len(modified_bytes) >= 12:
                modified_bytes = _verify_and_fix_pamt_crc(modified_bytes, rel_path)
                # B1: validate the PAMT can actually be parsed before
                # saving a delta. A corrupt pamt here will break apply
                # forever for this mod — surface it at import time so
                # the user sees the failure during import, not during
                # a 7-minute apply stall. See _validate_modified_pamt
                # docstring for the v3.1.7.1 hotfix history.
                _validate_modified_pamt(modified_bytes, rel_path)

            if vanilla_bytes == modified_bytes:
                logger.debug("File %s is identical to vanilla, skipping", rel_path)
                continue

            # Generate delta
            delta_bytes = generate_delta(vanilla_bytes, modified_bytes)

            # Get byte ranges
            byte_ranges = get_changed_byte_ranges(vanilla_bytes, modified_bytes)

            # Save delta to disk
            safe_name = rel_path.replace("/", "_") + ".bsdiff"
            delta_path = delta_root / safe_name
            save_delta(delta_bytes, delta_path)

            # Store each byte range with a hash of the vanilla bytes at that range.
            import hashlib
            for byte_start, byte_end in byte_ranges:
                vanilla_chunk = vanilla_bytes[byte_start:byte_end]
                vh = hashlib.sha256(vanilla_chunk).hexdigest()[:16]
                if staged is not None:
                    staged.add_row(rel_path, delta_path, byte_start, byte_end,
                                   vanilla_hash=vh)
                    continue
                db.connection.execute(
                    "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end, is_new, vanilla_hash) "
                    "VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (mod_id, rel_path, str(delta_path), byte_start, byte_end, vh),
                )

            if staged is not None:
                staged.vanilla_sizes[rel_path] = len(vanilla_bytes)
            else:
                db.connection.execute(
                    "INSERT OR REPLACE INTO mod_vanilla_sizes (mod_id, file_path, vanilla_size) "
                    "VALUES (?, ?, ?)",
                    (mod_id, rel_path, len(vanilla_bytes)),
                )

            result.changed_files.append({
                "file_path": rel_path,
                "delta_path": str(delta_path),
                "byte_ranges": byte_ranges,
            })
        except Exception as e:
            logger.error("Failed to process %s: %s", rel_path, e, exc_info=True)
            result.error = f"Failed to process {rel_path}: {e}"
            # Roll back the open transaction before returning. Pending
            # work at this point is only this failed import's rows (the
            # mods INSERT/UPDATE, source_path UPDATE, and mod_deltas
            # rows for files processed so far) since this function only
            # commits at the very end; nothing this error path intends
            # to keep is pending. Without the rollback, the next
            # commit() on the shared connection (e.g. the following mod
            # in a batch) silently flushed this half-imported mod.
            try:
                db.connection.rollback()
            except Exception as rb_err:
                logger.warning("Rollback after import failure failed: %s",
                               rb_err)
            return result
        finally:
            _fp_sub_timings[_iter_branch] = (
                _fp_sub_timings.get(_iter_branch, 0.0)
                + (time.perf_counter() - _iter_start)
            )

    _stage("file_processing_loop")
    if _skipped_paz:
        # The archive's index says nothing without it: stored alone, it
        # reads as an index-only mod made for another build at Apply. Keep
        # it only when another archive of the folder was stored whole.
        whole_dirs = {
            cf["file_path"].split("/", 1)[0] for cf in result.changed_files
            if cf["file_path"].endswith(".paz") and not cf.get("entry_path")}
        _paz_entr_handled.update(
            f"{d}/0.pamt" for d in {p.split("/", 1)[0] for p in _skipped_paz}
            - whole_dirs)
        _skip_msg = (
            f"CDUMM left out {', '.join(_skipped_paz)}: it found no file in "
            f"there that differs from your game and that it could read. "
            f"Files a mod only adds to an archive this large can't be "
            f"installed yet.")
        logger.warning("%s: %s", mod_name, _skip_msg)
        result.info = f"{result.info}\n{_skip_msg}" if result.info else _skip_msg
    # Per-branch breakdown of file_processing_loop — emits only when
    # the stage was >=1s and any single branch took >=200ms, so fast
    # mods don't bloat the log. Sorted by cost descending.
    _fp_total = sum(_fp_sub_timings.values())
    if _fp_total >= 1.0:
        import sys as _fp_sys
        _hot = sorted(_fp_sub_timings.items(), key=lambda kv: kv[1], reverse=True)
        _parts = " ".join(
            f"{n}={int(dt * 1000)}ms" for n, dt in _hot if dt >= 0.2
        )
        if _parts:
            print(
                f"[FILE-PROC-TIMING] {mod_name}: total={int(_fp_total * 1000)}ms "
                f"{_parts}",
                file=_fp_sys.stderr,
            )
    # Clean up PAMT byte-range deltas that were created before the corresponding
    # PAZ was decomposed into ENTR deltas. PAMT files sort before PAZ files
    # alphabetically (0.pamt before 4.paz), so the PAMT delta may already exist
    # by the time ENTR decomposition adds it to _paz_entr_handled.
    for handled_path in _paz_entr_handled:
        if handled_path.endswith(".pamt") and staged is not None:
            # Replace mode: the rows are this pass's, held in staged.
            kept = [r for r in staged.rows
                    if r[0] != handled_path or r[6] is not None]
            if len(kept) < len(staged.rows):
                logger.info("Cleaned up %d PAMT byte-range deltas for %s "
                            "(handled by ENTR import)",
                            len(staged.rows) - len(kept), handled_path)
                staged.rows = kept
                result.changed_files = [
                    cf for cf in result.changed_files
                    if cf.get("file_path") != handled_path or cf.get("entry_path")]
        elif handled_path.endswith(".pamt"):
            cursor = db.connection.execute(
                "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ? AND file_path = ? "
                "AND entry_path IS NULL",
                (mod_id, handled_path))
            count = cursor.fetchone()[0]
            if count > 0:
                db.connection.execute(
                    "DELETE FROM mod_deltas WHERE mod_id = ? AND file_path = ? "
                    "AND entry_path IS NULL",
                    (mod_id, handled_path))
                logger.info("Cleaned up %d PAMT byte-range deltas for %s "
                            "(handled by ENTR import)", count, handled_path)
                # Remove from changed_files too
                result.changed_files = [
                    cf for cf in result.changed_files
                    if cf.get("file_path") != handled_path or cf.get("entry_path")]

    # An archive stored whole needs its index at Apply, and that one lists
    # the added archives too, which no game folder can hold.
    _whole = sorted({
        cf["file_path"] for cf in result.changed_files
        if cf["file_path"].endswith(".paz") and not cf.get("entry_path")
        and cf["file_path"].split("/", 1)[0] in added.folders})
    if _whole:
        result.error = (
            f"This mod changes {', '.join(_whole)} in a way CDUMM can only "
            f"install as a whole archive, and adds another archive to the "
            f"same folder. CDUMM can't install both together. Ask the mod's "
            f"author for a version that puts its files in a folder of its "
            f"own (0036 or higher).")
        db.connection.rollback()
        if existing_mod_id is None:
            _remove_tree(deltas_dir.parent / "sources" / str(mod_id))
        return result

    if _skipped_paz and not result.changed_files and not append:
        # Nothing of the mod is left to install.
        result.error = _skip_msg
        result.info = None
        db.connection.rollback()
        if existing_mod_id is None:
            _remove_tree(deltas_dir.parent / "sources" / str(mod_id))
        return result

    db.connection.commit()
    _stage("delta_save_and_db")
    logger.info("Imported mod '%s': %d files changed", mod_name, len(result.changed_files))
    # Per-stage timing breakdown via stderr — surfaces in batch mode
    # so the GUI's _on_stderr handler logs it. Only emit when total
    # mod time was >= 1s (sub-second imports don't need diagnosis).
    _total_ms = sum(ms for _, ms in _stage_log)
    if _total_ms >= 1000:
        breakdown = " ".join(f"{n}={ms:.0f}ms" for n, ms in _stage_log)
        import sys as _s
        print(f"[STAGE-TIMING] {mod_name}: total={_total_ms:.0f}ms {breakdown}",
              file=_s.stderr, flush=True)
    return result


def _process_sandbox_diff(
    sandbox_dir: Path,
    game_dir: Path,
    db: Database,
    snapshot: SnapshotManager,
    deltas_dir: Path,
    mod_name: str,
) -> ModImportResult:
    """Diff sandbox output against vanilla game files and create deltas."""
    result = ModImportResult(mod_name)

    # Store mod in database
    priority = _next_priority(db)
    cursor = db.connection.execute(
        "INSERT INTO mods (name, mod_type, priority) VALUES (?, ?, ?)",
        (prettify_mod_name(mod_name), "paz", priority),
    )
    mod_id = cursor.lastrowid

    # Walk sandbox and compare each file against vanilla
    for f in sandbox_dir.rglob("*"):
        if not f.is_file():
            continue
        # Skip the script itself
        if f.suffix.lower() in (".bat", ".py") and f.parent == sandbox_dir:
            continue

        rel = f.relative_to(sandbox_dir)
        rel_posix = rel.as_posix()

        # Check if this is a known game file
        if snapshot.get_file_hash(rel_posix) is None:
            continue

        vanilla_path = game_dir / str(rel)
        if not vanilla_path.exists():
            continue

        vanilla_bytes = vanilla_path.read_bytes()
        modified_bytes = f.read_bytes()

        if vanilla_bytes == modified_bytes:
            continue

        delta_bytes = generate_delta(vanilla_bytes, modified_bytes)
        byte_ranges = get_changed_byte_ranges(vanilla_bytes, modified_bytes)

        safe_name = rel_posix.replace("/", "_") + ".bsdiff"
        delta_path = deltas_dir / str(mod_id) / safe_name
        save_delta(delta_bytes, delta_path)

        for byte_start, byte_end in byte_ranges:
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end) "
                "VALUES (?, ?, ?, ?, ?)",
                (mod_id, rel_posix, str(delta_path), byte_start, byte_end),
            )

        result.changed_files.append({
            "file_path": rel_posix,
            "delta_path": str(delta_path),
            "byte_ranges": byte_ranges,
        })

    db.connection.commit()
    logger.info("Script import '%s': %d files changed", mod_name, len(result.changed_files))
    return result


def import_script_live(
    script_path: Path, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path,
    allow_scripts: bool = False,
) -> ModImportResult:
    """Run a mod script against the real game files, then capture changes.

    Opens a visible cmd/python window so the user can interact with the script
    (e.g., pick options from a menu). After the script finishes, diffs game files
    against the vanilla snapshot and stores the changes as a managed mod.
    """
    mod_name = script_path.stem
    result = ModImportResult(mod_name)

    # Same consent gate as import_from_script (audit C1/import); this
    # variant runs against the REAL game files, so it is strictly more
    # dangerous than the sandboxed path.
    if not (allow_scripts or _allow_scripts_flag):
        result.needs_script_consent = script_path.name
        result.error = (
            f"This mod wants to run a script ({script_path.name}) "
            f"against your live game files. CDUMM does not run mod "
            f"scripts without your explicit confirmation."
        )
        return result

    suffix = script_path.suffix.lower()
    _bat_metachars = set("%&|^<>!\r\n")
    if suffix == ".bat":
        if sys.platform != "win32":
            result.error = "Batch (.bat) scripts are only supported on Windows."
            return result
        if any(ch in _bat_metachars for ch in str(script_path)):
            result.error = (
                f"Refusing batch script with unsafe shell characters in path: "
                f"{script_path.name!r}"
            )
            return result
        # The path is checked for cmd metacharacters above, so the only
        # separator cmd sees is our own ``&``. ``pause`` keeps the console
        # open so the user can read the script's output.
        cmd = ["cmd.exe", "/d", "/c", "call", str(script_path), "&", "pause"]
    elif suffix == ".py":
        # Prefer sys.executable when running from source/venv (works across
        # Windows/macOS/Linux without requiring the Windows `py` launcher);
        # fall back to python3_launcher_command() in frozen builds so we
        # never re-invoke CDUMM.exe.
        if not getattr(sys, "frozen", False):
            cmd = [sys.executable, str(script_path)]
        else:
            cmd = [*python3_launcher_command(), str(script_path)]
    else:
        result.error = f"Unsupported script type: {suffix}"
        return result

    vanilla_dir = deltas_dir.parent / "vanilla"
    vanilla_dir.mkdir(parents=True, exist_ok=True)
    from cdumm.engine.snapshot_manager import hash_file as _hash_file

    # Figure out which game files the script might touch by reading its source
    targeted_files = _detect_script_targets(script_path, game_dir)
    logger.info("Script likely targets: %s", targeted_files if targeted_files else "unknown")

    # Back up targeted files BEFORE the script modifies them
    if targeted_files:
        for rel_path in targeted_files:
            _ensure_vanilla_backup(game_dir, vanilla_dir, rel_path)
    else:
        # Can't determine targets — back up all PAMT and PAPGT (small files)
        for dir_name in [f"{i:04d}" for i in _GAME_DATA_DIR_RANGE]:
            pamt = f"{dir_name}/0.pamt"
            if (game_dir / dir_name / "0.pamt").exists():
                _ensure_vanilla_backup(game_dir, vanilla_dir, pamt)
        _ensure_vanilla_backup(game_dir, vanilla_dir, "meta/0.papgt")

    # Record pre-script hashes ONLY for files that have backups
    pre_hashes: dict[str, str] = {}
    for f in vanilla_dir.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(vanilla_dir).as_posix()
        game_file = game_dir / rel.replace("/", os.sep)
        if game_file.exists():
            h, _ = _hash_file(game_file)
            pre_hashes[rel] = h

    logger.info("Running script live: %s", script_path)

    try:
        # NO ``shell=True``: ``cmd`` is a direct argv list. Gate
        # CREATE_NEW_CONSOLE on Windows because the flag does not exist on
        # macOS/Linux.
        popen_kwargs: dict = {"cwd": str(script_path.parent)}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_CONSOLE", 0)
        # No timeout: the script is interactive and waits on the user.
        proc = subprocess.Popen(cmd, **popen_kwargs)
        proc.wait()
        logger.info("Script finished with exit code: %d", proc.returncode)
    except Exception as e:
        result.error = f"Failed to run script: {e}"
        return result

    # Scan for changes — compare current hashes against pre-script state.
    # Never create a fresh vanilla backup AFTER the script has already
    # mutated game_dir (only pre-existing backups represent true vanilla).
    logger.info("Scanning for changes after script...")
    changed_files: list[str] = []
    for rel_path, old_hash in pre_hashes.items():
        abs_path = game_dir / rel_path.replace("/", os.sep)
        if not abs_path.exists():
            continue
        backup_path = vanilla_dir / rel_path.replace("/", os.sep)
        if not backup_path.exists():
            continue
        new_hash, _ = _hash_file(abs_path)
        if new_hash != old_hash:
            changed_files.append(rel_path)

    if not changed_files:
        result.error = "Script ran but no game file changes were detected."
        return result

    logger.info("Script changed %d files: %s", len(changed_files), changed_files)

    # Generate deltas for changed files
    priority = _next_priority(db)
    cursor = db.connection.execute(
        "INSERT INTO mods (name, mod_type, priority) VALUES (?, ?, ?)",
        (prettify_mod_name(mod_name), "paz", priority))
    mod_id = cursor.lastrowid

    for rel_path in changed_files:
        vanilla_path = vanilla_dir / rel_path.replace("/", os.sep)
        current_path = game_dir / rel_path.replace("/", os.sep)

        if not vanilla_path.exists():
            logger.warning("No vanilla backup for %s, skipping", rel_path)
            continue

        vanilla_bytes = vanilla_path.read_bytes()
        modified_bytes = current_path.read_bytes()

        delta_bytes = generate_delta(vanilla_bytes, modified_bytes)
        byte_ranges = get_changed_byte_ranges(vanilla_bytes, modified_bytes)

        safe_name = rel_path.replace("/", "_") + ".bsdiff"
        delta_path = deltas_dir / str(mod_id) / safe_name
        save_delta(delta_bytes, delta_path)

        for byte_start, byte_end in byte_ranges:
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end) "
                "VALUES (?, ?, ?, ?, ?)",
                (mod_id, rel_path, str(delta_path), byte_start, byte_end),
            )

        result.changed_files.append({
            "file_path": rel_path,
            "delta_path": str(delta_path),
            "byte_ranges": byte_ranges,
        })

    db.connection.commit()
    logger.info("Live script import '%s': %d files changed", mod_name, len(result.changed_files))
    return result


def _detect_script_targets(script_path: Path, game_dir: Path) -> list[str]:
    """Read a script's source code to detect which game files it targets.

    Looks for PAZ directory patterns (0000-0099) and file references,
    including os.path.join style references like ("0009") and bare
    directory name strings.
    """
    import re
    targets: list[str] = []

    try:
        content = script_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return targets

    dirs_found: set[str] = set()

    # Look for PAZ directory references like "0008\0.paz" or "0008/0.paz"
    for match in re.finditer(r'(\d{4})[/\\]+(\d+\.(?:paz|pamt))', content, re.IGNORECASE):
        dir_name = match.group(1)
        file_name = match.group(2)
        rel = f"{dir_name}/{file_name}"
        if (game_dir / dir_name / file_name).exists() and rel not in targets:
            targets.append(rel)
            dirs_found.add(dir_name)

    # Look for bare PAZ directory references like "0009" in quotes
    # (catches os.path.join(game_dir, "0009") style)
    for match in re.finditer(r'["\'](\d{4})["\']', content):
        dir_name = match.group(1)
        dir_path = game_dir / dir_name
        if dir_path.exists() and dir_path.is_dir():
            dirs_found.add(dir_name)

    # Look for meta/0.papgt references
    if re.search(r'meta[/\\]+0\.papgt', content, re.IGNORECASE):
        if (game_dir / "meta" / "0.papgt").exists():
            targets.append("meta/0.papgt")

    # For every directory found, include all PAZ and PAMT files
    for d in sorted(dirs_found):
        dir_path = game_dir / d
        if not dir_path.exists():
            continue
        for f in sorted(dir_path.iterdir()):
            if f.is_file() and f.suffix.lower() in ('.paz', '.pamt'):
                rel = f"{d}/{f.name}"
                if rel not in targets:
                    targets.append(rel)

    if dirs_found and "meta/0.papgt" not in targets:
        if (game_dir / "meta" / "0.papgt").exists():
            targets.append("meta/0.papgt")

    return targets


def _ensure_vanilla_backup(game_dir: Path, vanilla_dir: Path, rel_path: str) -> None:
    """Back up a single game file if not already backed up.

    Always a real copy — hard links are unsafe because script mods can
    modify the game file directly, which would corrupt a hard-linked backup.
    """
    src = game_dir / rel_path.replace("/", os.sep)
    dst = vanilla_dir / rel_path.replace("/", os.sep)
    if not dst.exists() and src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        logger.debug("Backed up vanilla: %s", rel_path)


def import_from_game_scan(
    mod_name: str, game_dir: Path, db: Database, snapshot: SnapshotManager, deltas_dir: Path
) -> ModImportResult:
    """Import a mod by scanning current game files against the vanilla snapshot.

    Use this after the user has manually run a script/installer that modified
    game files directly. Detects all changes and captures them as deltas.
    """
    result = ModImportResult(mod_name)
    changes = snapshot.detect_changes(game_dir)

    if not changes:
        result.error = "No changes detected. Game files match the vanilla snapshot."
        return result

    # Only process modified files (not deleted)
    modified = [(path, change) for path, change in changes if change == "modified"]
    if not modified:
        result.error = "No modified files found (some files may have been deleted)."
        return result

    priority = _next_priority(db)
    cursor = db.connection.execute(
        "INSERT INTO mods (name, mod_type, priority) VALUES (?, ?, ?)",
        (prettify_mod_name(mod_name), "paz", priority),
    )
    mod_id = cursor.lastrowid

    for rel_path, _ in modified:
        vanilla_path = game_dir / rel_path.replace("/", os.sep)
        # We need the vanilla version — check the vanilla backup dir first
        vanilla_backup = deltas_dir.parent / "vanilla" / rel_path.replace("/", os.sep)

        if vanilla_backup.exists():
            vanilla_bytes = vanilla_backup.read_bytes()
        else:
            # No backup exists — we can't diff without the original
            # Store the snapshot hash so we know what changed
            logger.warning("No vanilla backup for %s, skipping delta generation", rel_path)
            continue

        modified_bytes = vanilla_path.read_bytes()
        if vanilla_bytes == modified_bytes:
            continue

        delta_bytes = generate_delta(vanilla_bytes, modified_bytes)
        byte_ranges = get_changed_byte_ranges(vanilla_bytes, modified_bytes)

        safe_name = rel_path.replace("/", "_") + ".bsdiff"
        delta_path = deltas_dir / str(mod_id) / safe_name
        save_delta(delta_bytes, delta_path)

        for byte_start, byte_end in byte_ranges:
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, byte_end) "
                "VALUES (?, ?, ?, ?, ?)",
                (mod_id, rel_path, str(delta_path), byte_start, byte_end),
            )

        result.changed_files.append({
            "file_path": rel_path,
            "delta_path": str(delta_path),
            "byte_ranges": byte_ranges,
        })

    db.connection.commit()
    logger.info("Game scan import '%s': %d files changed", mod_name, len(result.changed_files))
    return result
