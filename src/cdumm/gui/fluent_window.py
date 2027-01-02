"""CDUMM v3 main window, FluentWindow with sidebar navigation."""
import contextlib
import functools
import logging
import sys
import weakref
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from cdumm.platform import (
    IS_MACOS,
    IS_WINDOWS,
    app_data_dir as _resolve_app_data_dir,
    open_path,
    worker_command,
)

from PySide6.QtCore import Property, QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QVBoxLayout, QWidget

from qfluentwidgets import (
    FluentWindow,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    NavigationItemPosition,
    ScrollBarHandleDisplayMode,
    SmoothScrollArea,
    StateToolTip,
    SubtitleLabel,
)
from qfluentwidgets.components.navigation.navigation_widget import NavigationWidget

from cdumm import __version__
from cdumm.engine import mod_companions
from cdumm.engine.conflict_detector import ConflictDetector
from cdumm.engine.mod_manager import ModManager
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.gui import look
from cdumm.gui.components.drop_overlay import DropOverlay
from cdumm.gui.issue_link import scrub_windows_paths
from cdumm.i18n import localize, tr
from cdumm.storage.database import Database

logger = logging.getLogger(__name__)


from cdumm.engine.nexus_filename import parse_nexus_filename as _parse_nexus_filename
# Promoted to module-level: the lazy import inside _launch_import_worker
# was crashing the frozen exe with `zlib.error: Error -3 while decompressing
# data: incorrect header check` on PyInstaller 6.x, the bootloader's
# lazy-archive-extract path occasionally fails on submodules. Importing
# at module load time bypasses that path entirely.
from cdumm.gui.import_context import snapshot_and_clear_import_context


class _UpdateDLDispatcher(QObject):
    """Thread-affinity adapter for UpdateDownloadWorker signals.

    Verified empirically against PySide6 6.x: connecting a worker signal
    to a free Python callable with Qt.QueuedConnection runs the slot on
    the SENDER thread, not the receiver's. There is no QObject receiver
    to anchor the queue to, so Qt uses the sender's thread.

    GitHub #170 was caused by exactly that: _on_done ran on the download
    worker thread, then InfoBar.success tried to parent a new widget to
    the main-thread main window and Qt refused with "QObject::setParent:
    Cannot set parent, new parent is in a different thread".

    This dispatcher is a small QObject parented to the main window, so
    it lives on the main thread. Connecting the worker signals to its
    bound methods means Qt has a QObject receiver with main-thread
    affinity, and QueuedConnection routes the call onto the main thread
    event loop where InfoBar and QTimer work.
    """

    def __init__(self, parent, on_progress, on_done, on_failed):
        super().__init__(parent)
        self._on_progress = on_progress
        self._on_done = on_done
        self._on_failed = on_failed

    @Slot(int, int)
    def progress(self, received: int, total: int) -> None:
        try:
            self._on_progress(received, total)
        except Exception as e:
            logger.warning("update-dl dispatcher progress raised: %s", e)

    @Slot(str)
    def done(self, path: str) -> None:
        try:
            self._on_done(path)
        except Exception as e:
            logger.warning("update-dl dispatcher done raised: %s", e)

    @Slot(str)
    def failed(self, reason: str) -> None:
        try:
            self._on_failed(reason)
        except Exception as e:
            logger.warning("update-dl dispatcher failed raised: %s", e)


def _papgt_dir_owners(conn):
    """Map each modded top-level directory (e.g. ``"0123"``) to the set of
    mod names that write into it.

    Used by the post-apply verification so a "Missing directory NNNN" issue
    can name the mod that left the dangling PAPGT entry instead of the bare
    ``PAPGT`` category tag (GitHub #225). Disabled mods are included on
    purpose: a missing directory is almost always the directory of a mod the
    user just disabled, whose overlay was removed while its PAPGT index entry
    lingered, so an enabled-only query would never name it.
    """
    owners = {}
    for fp, mod_name in conn.execute(
        "SELECT DISTINCT md.file_path, m.name "
        "FROM mod_deltas md JOIN mods m ON md.mod_id = m.id "
        "WHERE md.file_path NOT LIKE 'meta/%'"
    ).fetchall():
        parts = fp.split("/")
        if len(parts) >= 2 and parts[0].isdigit():
            owners.setdefault(parts[0], set()).add(mod_name)
    return owners


def _load_pamt_hash_cache(cache_path) -> dict:
    """``{abs_path: [mtime_ns, size, hash]}``, or ``{}`` on any read
    problem (missing file, corrupt JSON) -- a cache miss just means
    the affected entries get rehashed, never a hard failure."""
    import json
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_pamt_hash_cache(cache_path, cache: dict) -> None:
    import json
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
    except OSError as e:
        logger.debug("post-apply PAMT hash cache write failed: %s", e)


def _cached_pamt_hash(pamt_path, cache: dict, compute_pamt_hash) -> int:
    """PAMT hash for ``pamt_path``, reusing ``cache`` when the file's
    (mtime, size) fingerprint still matches what was last hashed.

    Almost every mounted directory is untouched between one Apply and
    the next -- only the CDUMM overlay dir(s) actually change -- so
    this turns a full rehash of every directory into a full rehash of
    the one or two that changed, plus a stat() for everything else.
    """
    st = pamt_path.stat()
    key = str(pamt_path)
    cached = cache.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    h = compute_pamt_hash(pamt_path.read_bytes())
    cache[key] = [st.st_mtime_ns, st.st_size, h]
    return h


def _compute_post_apply_issues(game_dir, conn) -> list[tuple[str, str]]:
    """PAPGT/PAMT integrity check used after Apply. Runs on the GUI
    thread (deliberately -- see ``_post_apply_verify``), so it has to
    stay fast: PAMT hashes for directories whose (mtime, size) haven't
    changed since the last run are served from a small on-disk cache
    instead of rehashing every mounted directory every single Apply.
    """
    import struct

    from cdumm.archive.hashlittle import compute_pamt_hash, compute_papgt_hash
    from cdumm.archive.papgt_manager import (
        decode_papgt_entry_flags,
        game_uses_signed_index,
    )
    from cdumm.engine.cdmods_paths import get_cdmods_root

    # A signed (2.04+) install keeps the game's own PAPGT, whose layout
    # this legacy check can't read. Check the runtime plugin install if
    # active; otherwise check the in-place journal (#458).
    if game_uses_signed_index(game_dir):
        from cdumm.engine import runtime_apply as _ra
        if _ra.has_active_manifest(game_dir):
            return _ra.post_apply_issues(game_dir)
        from cdumm.engine.inplace_install import post_apply_issues
        return post_apply_issues(game_dir, get_cdmods_root(None, game_dir))

    issues: list[tuple[str, str]] = []
    dir_owners = _papgt_dir_owners(conn)

    cache_path = get_cdmods_root(None, game_dir) / ".post_apply_hash_cache.json"
    hash_cache = _load_pamt_hash_cache(cache_path)

    papgt_path = game_dir / "meta" / "0.papgt"
    if papgt_path.exists():
        data = papgt_path.read_bytes()
        if len(data) >= 12:
            stored = struct.unpack_from('<I', data, 4)[0]
            computed = compute_papgt_hash(data)
            if stored != computed:
                issues.append(("PAPGT", "PAPGT hash is invalid"))

            entry_count = data[8]
            entry_start = 12
            str_table_off = entry_start + entry_count * 12 + 4
            for i in range(entry_count):
                pos = entry_start + i * 12
                flags = struct.unpack_from('<I', data, pos)[0]
                name_off = struct.unpack_from('<I', data, pos + 4)[0]
                papgt_hash = struct.unpack_from('<I', data, pos + 8)[0]
                abs_off = str_table_off + name_off
                if abs_off < len(data):
                    end = data.index(0, abs_off) if 0 in data[abs_off:] else len(data)
                    dir_name = data[abs_off:end].decode('ascii', errors='replace')
                    pamt_path = game_dir / dir_name / "0.pamt"
                    if pamt_path.exists():
                        actual = _cached_pamt_hash(pamt_path, hash_cache, compute_pamt_hash)
                        if actual != papgt_hash:
                            issues.append(("PAPGT", f"{dir_name} PAMT hash mismatch"))
                    elif not (game_dir / dir_name).exists():
                        # GitHub #390: CD 2.0 ships reserved/optional
                        # placeholder entries (0036-0040 -- language-pack
                        # slots) that have no folder on disk by design.
                        # The entry's own is_optional flag is the real,
                        # version-independent signal for that -- not a
                        # hardcoded dir-number range, which is exactly
                        # what false-positived here after #384 taught
                        # the rest of CDUMM to leave these entries alone.
                        is_optional, _lang_type, _zero = decode_papgt_entry_flags(flags)
                        if is_optional:
                            continue
                        _owners = dir_owners.get(dir_name)
                        _src = ", ".join(sorted(_owners)) if _owners else "PAPGT"
                        try:
                            if int(dir_name) >= 36:
                                issues.append((_src, f"Missing directory {dir_name}"))
                        except (ValueError, TypeError):
                            issues.append((_src, f"Missing directory {dir_name}"))

    # PAMT bounds checking skipped, too slow for large installations. The
    # apply engine already ensures correct offsets/sizes during PAZ
    # composition.
    _save_pamt_hash_cache(cache_path, hash_cache)
    return issues


def _quiet_qprocess(proc) -> None:
    """Suppress the brief console window flash when ``QProcess`` spawns
    a Windows subprocess.

    Background: CDUMM's exe is built ``console=False`` (no console),
    but on Windows ``CreateProcess`` still allocates a transient
    console handle for any GUI-targeting child unless we explicitly
    pass ``CREATE_NO_WINDOW`` (0x08000000). The result is a "phantom
    window" that flashes for 50-300 ms (or stays visible for the
    whole worker run on slower machines) every time CDUMM spawns
    itself with ``--worker``.

    This helper sets ``QProcess.setCreateProcessArgumentsModifier`` to
    OR the flag in. No-op on non-Windows platforms, that codepath is
    never reached on Linux/macOS QProcess.
    """
    if not IS_WINDOWS:
        return
    try:
        import subprocess as _sp
        flag = getattr(_sp, "CREATE_NO_WINDOW", 0x08000000)

        def _modify(args):
            try:
                args.flags |= flag
            except Exception as _e:
                logger.debug("CREATE_NO_WINDOW modifier write failed: %s", _e)

        proc.setCreateProcessArgumentsModifier(_modify)
    except Exception as e:
        logger.debug("CREATE_NO_WINDOW modifier setup failed: %s", e)


def _probe_console_state(tag: str) -> None:
    """Log whether the current process has a console attached. On
    Windows a windowed (console=False) exe has None; if Qt/subprocess
    ever flips that during a spawn, the returned handle is non-zero.
    Used to diagnose the flash-window complaint: if this logs a non-
    zero handle around the moment of the flash, the OS is allocating
    a console and we need CREATE_NO_WINDOW on the child.
    """
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        pid = ctypes.windll.kernel32.GetCurrentProcessId()
        logger.info("[flash-probe] %s pid=%s console_hwnd=%s",
                    tag, pid, hwnd)
    except Exception as e:
        logger.debug("[flash-probe] %s probe failed: %s", tag, e)


def _find_app_bundle_above(game_dir: Path) -> Path | None:
    """Walk up from ``game_dir`` looking for an enclosing ``.app`` bundle.

    On macOS the user's game-directory pointer is usually the
    ``packages/`` folder inside ``Crimson Desert.app/Contents/Resources``;
    walking two parents up gets the .app itself. We climb up to four
    levels because Steam wraps the .app in a couple of extra
    ``steamapps/common/...`` parents in some configurations and the
    user might have pointed CDUMM at the .app directly. Returns the
    first ancestor whose name ends ``.app`` and exists, or ``None`` if
    none is found.

    No-op cost on Windows because the loop bails immediately when it
    hits the drive root.
    """
    cur = game_dir
    for _ in range(5):
        if cur.suffix == ".app" and cur.exists():
            return cur
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent
    return None


def _is_standalone_paz_mod(path: Path) -> bool:
    """Check if path is a standalone PAZ mod (0.paz + 0.pamt, not in a numbered dir).
    These mods add a new PAZ directory and don't need a vanilla snapshot.
    """
    import zipfile
    if path.is_dir():
        if (path / "0.paz").exists() and (path / "0.pamt").exists():
            return True
        for sub in path.iterdir():
            if sub.is_dir() and (sub / "0.paz").exists() and (sub / "0.pamt").exists():
                if not (sub.name.isdigit() and len(sub.name) == 4):
                    return True
        return False
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
                has_paz = any(n.endswith("/0.paz") or n == "0.paz" for n in names)
                has_pamt = any(n.endswith("/0.pamt") or n == "0.pamt" for n in names)
                return has_paz and has_pamt
        except Exception:
            return False
    return False


_NON_PRESET_JSON = {"mod.json", "manifest.json", "modinfo.json"}


def _archive_names(path: Path) -> list[str]:
    """The file names in a zip, 7z or rar, without extracting it; [] when
    it can't be read."""
    suffix = path.suffix.lower()
    names: list[str] = []
    try:
        if suffix == ".zip":
            import zipfile
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
        elif suffix == ".7z":
            import py7zr
            with py7zr.SevenZipFile(path, 'r') as zf:
                names = zf.getnames()
        elif suffix == ".rar":
            # 7-Zip CLI listing, zero extraction cost. First "Path = " line is
            # the archive itself; skip entries that don't look like relative paths.
            import subprocess
            _no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            for tool in ("7z", "7z.exe", r"C:\Program Files\7-Zip\7z.exe"):
                try:
                    out = subprocess.run([tool, "l", "-slt", str(path)],
                                         capture_output=True, text=True, timeout=8,
                                         creationflags=_no_window)
                    if out.returncode == 0:
                        archive_abs = str(path)
                        for ln in out.stdout.splitlines():
                            ln = ln.strip()
                            if ln.startswith("Path = "):
                                val = ln[len("Path = "):]
                                if val and val != archive_abs:
                                    names.append(val)
                        break
                except (FileNotFoundError, subprocess.TimeoutExpired):
                    continue
    except Exception:
        return []
    # Normalize Windows-style backslashes (RAR) to forward slashes.
    return [n.replace("\\", "/") for n in names]


def _extract_drop(path: Path, dest: Path) -> None:
    """Extract a dropped zip, 7z or rar into ``dest``."""
    if path.suffix.lower() == ".zip":
        import zipfile
        from cdumm.engine.safe_extract import safe_extract_zip
        with zipfile.ZipFile(path) as zf:
            safe_extract_zip(zf, dest)
    elif path.suffix.lower() == ".7z":
        import py7zr
        from cdumm.engine.safe_extract import safe_extract_7z
        with py7zr.SevenZipFile(path, "r") as zf:
            safe_extract_7z(zf, dest)
    elif path.suffix.lower() == ".rar":
        import subprocess
        _seven = None
        for t in ("7z", "7z.exe",
                  r"C:\Program Files\7-Zip\7z.exe"):
            try:
                subprocess.run(
                    [t, "--help"], capture_output=True,
                    timeout=5,
                    creationflags=getattr(
                        subprocess, "CREATE_NO_WINDOW", 0))
                _seven = t
                break
            except (FileNotFoundError,
                    subprocess.TimeoutExpired):
                continue
        if _seven:
            subprocess.run(
                [_seven, "x", str(path),
                 f"-o{dest}", "-y"],
                capture_output=True, timeout=120,
                creationflags=getattr(
                    subprocess, "CREATE_NO_WINDOW", 0))


def _choice_before(db, mod_id) -> tuple[list[dict], list[str], list[dict]]:
    """What the player had chosen in the installed version of the mod
    being updated: its parts, the folders of a folder pick, its presets."""
    import json
    if db is None or mod_id is None:
        return [], [], []
    from cdumm.engine.mod_parts import installed_parts
    row = db.connection.execute(
        "SELECT drop_name, variants FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    drop, variants = row or (None, None)
    leaf = (drop or "").split("||", 1)[1:]
    try:
        variants = json.loads(variants or "[]")
    except ValueError:
        variants = []
    return (installed_parts(db, mod_id),
            leaf[0].split("/") if leaf else [],
            [v for v in variants if isinstance(v, dict)])


def _pick_parts(win, path: Path, old_parts: list[dict],
                old_leaf: list[str]) -> Path | None:
    """Ask which parts of a pack to install. Returns the file to give the
    import worker, an empty path when the player cancels, or None when
    ``path`` is no mod in parts."""
    from cdumm.engine import mod_parts
    from cdumm.engine.import_handler import prettify_mod_name
    from cdumm.engine.temp_workspace import make_temp_dir, release_temp_dir
    from cdumm.gui.preset_picker import FolderVariantDialog
    archive = path.is_file()
    if archive and (path.suffix.lower() not in (".zip", ".7z", ".rar")
                    or not mod_parts.names_suggest_parts(
                        _archive_names(path))):
        return None
    tmp = make_temp_dir(mod_parts.CHOICE_TEMP)
    keep = False
    try:
        root = path
        if archive:
            root = tmp / "pack"
            root.mkdir()
            _extract_drop(path, root)
        pack = mod_parts.read_pack(root, title=prettify_mod_name(
            path.stem if archive else path.name))
        if pack is None or mod_parts.part_clashes(pack) is None:
            return None
        before = {p["filename"] for p in old_parts if p.get("enabled")}
        dialog = FolderVariantDialog(
            [], win, pack=pack, ticked=before or set(old_leaf),
            known=[p["filename"] for p in old_parts if p["filename"]])
        if not (dialog.exec() and dialog.selected_parts):
            return Path()
        split = mod_parts.split_ticks(pack, dialog.selected_parts,
                                      getattr(win, "_game_dir", None))
        if split is None:
            return None
        names, alone = split
        choice = mod_parts.write_choice(
            tmp / mod_parts.PARTS_FILE, names, root=pack.root,
            title=pack.title)
        if alone:
            _queue_parts(win, pack.title, alone)
        # Deleted once the worker is done.
        win._pending_variant_cleanup = tmp
        keep = True
        return choice
    except Exception as e:
        # The pickers below still ask what they always did.
        logger.warning("could not read %s as a mod in parts: %s",
                       path.name, e, exc_info=True)
        return None
    finally:
        if not keep:
            release_temp_dir(tmp)


def _queue_parts(win, title: str, parts: list) -> None:
    """Queue ticked parts that can't go into the mod's one card, to be
    imported as mods of their own once the mod itself is."""
    import shutil
    from cdumm.engine.temp_workspace import make_temp_dir
    if not hasattr(win, "_import_queue"):
        win._import_queue = []
    for part in parts:
        # The pack's own copy is deleted after the first import.
        to = make_temp_dir("cdumm_part_") / part.path.name
        if part.path.is_dir():
            shutil.copytree(part.path, to)
        else:
            shutil.copy2(part.path, to)
        win._import_queue.append(to)
    names = [p.label for p in parts]
    logger.info("%s: as mods of their own: %s", title, ", ".join(names))
    InfoBar.info(
        title=title, content=tr("main.parts_alone", names=", ".join(names)),
        duration=10000, position=InfoBarPosition.TOP, parent=win)


def _without_wrapper(names: list[str]) -> list[str]:
    """The names below the folders that only wrap the whole archive."""
    import re
    for _ in range(4):
        tops = {n.split("/", 1)[0] for n in names if n.strip("/")}
        if len(tops) != 1 or re.match(r"^\d{4}$", next(iter(tops))):
            break
        inner = [n.split("/", 1)[1] for n in names if "/" in n.strip("/")]
        if not inner:
            break
        names = inner
    return names


def _archive_likely_needs_dialog(path: Path) -> bool:
    """Lightweight namelist peek: does this archive have multiple JSON presets or variant folders?

    Avoids full extraction during batch pre-scan. Returns True if the archive
    appears to contain either:
      - Multiple real preset .json files at the root (NexusMods variants like
        ``friendly_gain_x2.json`` / ``_x5.json``), not manifest/modinfo metadata
      - Multiple top-level folders each containing game content (variant picker case)
    """
    import re
    from cdumm.engine.mod_parts import names_suggest_parts
    names = _archive_names(path)
    if not names:
        return False
    if names_suggest_parts(names):
        return True

    # Count real preset .json files at root or one level deep. Manifest /
    # modinfo / mod.json are CDUMM metadata, not preset variants.
    root_level_presets = [
        n for n in names
        if n.lower().endswith(".json")
        and n.count("/") <= 1
        and n.rsplit("/", 1)[-1].lower() not in _NON_PRESET_JSON
    ]
    if len(root_level_presets) > 1:
        return True

    # Variant folders: 2+ top-level dirs each containing game files. NNNN/
    # top-level entries are game data dirs (e.g., 0002/, 0012/), NOT variants,
    # so exclude them from the variant candidate set.
    names = _without_wrapper(names)
    tops = {
        n.split("/", 1)[0] for n in names
        if n and not n.startswith("/") and not re.match(r"^\d{4}$", n.split("/", 1)[0])
    }
    if len(tops) >= 2:
        variants_with_content = 0
        for t in tops:
            prefix = t + "/"
            has_content = any(
                (m != t and m.startswith(prefix) and (
                    m.lower().endswith((".paz", ".pamt", ".bsdiff"))
                    or re.search(r"/\d{4}/", "/" + m)
                ))
                for m in names
            )
            if has_content:
                variants_with_content += 1
        if variants_with_content >= 2:
            return True

    return False


# Game files wherever they sit in a drop: packed archives, binary
# patches, and data tables shipped loose at the engine's own path
# (gamedata/binary__/.../iteminfo.pabgb).
_GAME_FILE_SUFFIXES = (
    ".paz", ".pamt", ".bsdiff", ".xdelta", ".pabgb", ".pabgh")

# A .json bigger than this is not read at drop time. It counts as game
# content, and the import worker reads it properly.
_GATE_JSON_READ_LIMIT = 64 * 1024 * 1024


def _is_game_dir_name(part: str) -> bool:
    """Whether a path part names a game package folder: four digits below
    1000. Vanilla folders run 0000-0035, and _next_paz_directory numbers a
    mod's standalone folder from 0036 up. Four-digit names from 1000 on are
    screen resolutions (1920/, 2560/, 3440/), where plugins keep
    per-resolution files, not game folders."""
    return len(part) == 4 and part.isdigit() and part[0] == "0"


def _listing_has_game_content(names, any_game_json) -> bool:
    """True when a drop's file listing shows game files next to its plugins.

    ``names`` are paths relative to the drop root, as a zip namelist, a
    7z file list or a folder walk gives them. Entries ending in "/" are
    directories, and the __MACOSX/ and "._" copies macOS Finder adds to a
    zip are skipped. A file is game content when it is:
      - under a game package folder (0012/, files/0012/, Race/0009/...,
        see _is_game_dir_name), unless it is a loader or an .ini named
        after one. Resolution folders such as 2560/ are not game folders,
        so this rule passes over what a plugin keeps in them;
      - a packed archive, binary patch or data table (_GAME_FILE_SUFFIXES);
      - in a files/ tree next to a mod.json, manifest.json or modinfo.json
        (Crimson Browser and loose-file mods);
      - a .json other than those three that ``any_game_json`` accepts.
        It gets the list of such names, only when nothing above matched,
        and runs the import worker's Format 3 and JSON byte-patch tests.

    Everything else (readmes, configs, shaders, tools, scripts) is the
    plugin's, so a pure ASI drop keeps going to the ASI installer, with its
    disabled-plugin, uninstall-sidecar and version handling. The old check
    looked for game files only where each container happened to look, and
    never at a .json once an .asi was present, so an ASI shipped with loose
    NNNN/ trees, a Crimson Browser tree or a Format 3 .field.json lost its
    game half and still reported "ASI installed".
    """
    files = []
    for raw in names:
        name = raw.replace("\\", "/")
        parts = [p.lower() for p in name.split("/") if p]
        if not parts or name.endswith("/"):
            continue
        if parts[0] == "__macosx" or parts[-1].startswith("._"):
            continue
        files.append((raw, parts))
    loader_stems = {
        Path(parts[-1]).stem for _, parts in files
        if parts[-1].endswith((".asi", ".addon64"))
    }
    present = {"/".join(parts) for _, parts in files}
    jsons = []
    for raw, parts in files:
        leaf, dirs = parts[-1], parts[:-1]
        ext = Path(leaf).suffix
        if ext in (".asi", ".addon64") or (
                ext == ".ini" and Path(leaf).stem in loader_stems):
            continue
        if any(_is_game_dir_name(d) for d in dirs):
            return True
        if leaf.endswith(_GAME_FILE_SUFFIXES):
            return True
        if "files" in dirs:
            base = dirs[:dirs.index("files")]
            if any("/".join([*base, m]) in present for m in _NON_PRESET_JSON):
                return True
        if ext == ".json" and leaf not in _NON_PRESET_JSON:
            jsons.append(raw)
    return bool(jsons) and any_game_json(jsons)


def _is_reshade_preset_pack(path: Path) -> bool:
    """A drop that is a ReShade preset .ini or a preset pack (presets plus
    Shaders/ and Textures/) with nothing in it that could be a game mod, so
    it installs into ReShade's folders instead of going to the import
    worker. A game mod with an optional preset stays with the worker."""
    from cdumm.engine.reshade_pack import looks_like_preset_pack
    try:
        return looks_like_preset_pack(path) and not _has_game_content(path)
    except Exception as e:  # noqa: BLE001 -- never break a drop over this
        logger.debug("ReShade preset pack check failed for %s: %s", path, e)
        return False


def _json_file_is_game_patch(path: Path) -> bool:
    """The import worker's own JSON tests: a Format 3 mod or a JSON byte
    patch. A file over _GATE_JSON_READ_LIMIT counts without being read."""
    from cdumm.engine.json_patch_handler import (
        detect_json_patch, is_natt_format_3)
    try:
        if path.stat().st_size > _GATE_JSON_READ_LIMIT:
            return True
    except OSError:
        return True
    return is_natt_format_3(path) or detect_json_patch(path) is not None


def _json_bytes_are_game_patch(data: bytes) -> bool:
    """_json_file_is_game_patch for a .json read out of an archive."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="cdumm_gate_") as td:
        probe = Path(td) / "probe.json"
        probe.write_bytes(data)
        return _json_file_is_game_patch(probe)


def _has_game_content(path: Path) -> bool:
    """Check if a drop holds game mod content next to its ASI plugins.

    Used to tell pure ASI mods, which install straight into bin64, from
    mixed mods (ASI + game files in one drop), which go to the import
    worker so both halves land. Folders, zips and 7z archives share one
    test, _listing_has_game_content. It reads the archive directory, and
    a loose .json only when nothing else in the listing decides. A .rar,
    or an archive that can't be read, counts as game content.
    """
    import zipfile
    if path.is_dir():
        return _listing_has_game_content(
            (f.relative_to(path).as_posix()
             for f in path.rglob("*") if f.is_file()),
            lambda jsons: any(
                _json_file_is_game_patch(path / n) for n in jsons))
    if not path.is_file() or path.suffix.lower() not in (".zip", ".7z", ".rar"):
        return False
    if path.suffix.lower() == ".7z":
        try:
            import py7zr
            from py7zr.io import BytesIOFactory
            with py7zr.SevenZipFile(path, 'r') as zf:
                infos = {
                    info.filename: info for info in zf.list()
                    if not getattr(info, "is_directory", False)
                }

                def _any_game_json(jsons):
                    if any((infos[n].uncompressed or 0)
                           > _GATE_JSON_READ_LIMIT for n in jsons):
                        return True
                    factory = BytesIOFactory(_GATE_JSON_READ_LIMIT)
                    zf.extract(targets=jsons, factory=factory)
                    for buf in factory.products.values():
                        buf.seek(0)
                        if _json_bytes_are_game_patch(buf.read()):
                            return True
                    return False

                return _listing_has_game_content(infos, _any_game_json)
        except Exception:
            return True  # can't read, assume mixed
    if path.suffix.lower() == ".rar":
        return True  # rar can't be cheaply scanned
    try:
        with zipfile.ZipFile(path) as zf:

            def _any_game_json(jsons):
                for n in jsons:
                    if zf.getinfo(n).file_size > _GATE_JSON_READ_LIMIT:
                        return True
                    if _json_bytes_are_game_patch(zf.read(n)):
                        return True
                return False

            return _listing_has_game_content(zf.namelist(), _any_game_json)
    except Exception:
        return True  # can't read ZIP, let worker handle it


# ---------------------------------------------------------------------------
# Nexus / NXM / SSO helpers (ported from CDUMM_API_Test)
# ---------------------------------------------------------------------------

def _format_nxm_download_activity(mod_id: int, file_id: int) -> str:
    """Activity log message for nxm:// download start.

    Bug #3 fix: the pure InfoBar notification was sometimes invisible
    on multi-monitor setups. Logging to Activity gives the user a
    persistent record they can always find.
    """
    return f"Downloading mod {mod_id}, file {file_id} from Nexus"


def _format_nxm_import_activity(
    mod_name: str | None, is_update: bool,
) -> str:
    """Activity log message for nxm:// import completion."""
    name = mod_name or "mod"
    verb = "Updated" if is_update else "Imported"
    return f"{verb} {name} from Nexus"


_NXM_MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB hard cap


def _redact_url_for_log(url: str) -> str:
    """Strip signed query parameters (md5, key, expires, user_id, etc.) and
    fragments before logging a download or ``nxm://`` URL."""
    import urllib.parse
    try:
        sp = urllib.parse.urlsplit(url)
    except Exception:
        return "<invalid-url>"
    redacted_q = "<redacted>" if sp.query else ""
    return urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path, redacted_q, ""))


def _assert_https_download_url(url: str) -> None:
    """Bug #27: refuse to download from any non-HTTPS URL. Nexus CDN
    answers only over HTTPS, an ``http://`` URL is either a
    misconfig or a MITM, and we're about to install the bytes into
    the user's game folder. Bail before the request.
    """
    try:
        import urllib.parse
        scheme = urllib.parse.urlsplit(url).scheme.lower()
    except Exception as e:
        raise ValueError(f"cannot parse download URL: {e}") from e
    if scheme != "https":
        raise ValueError(
            f"refusing to download over non-HTTPS scheme {scheme!r}")


def _validate_download_size(
    content_length: int | None, max_bytes: int
) -> None:
    """Bug #29: reject downloads whose advertised Content-Length
    exceeds the hard cap before we open the destination file.
    ``None`` = CDN didn't send the header; the streaming loop's
    running-total check catches those cases instead.
    """
    if content_length is None:
        return
    if int(content_length) > int(max_bytes):
        raise ValueError(
            f"download too large: Content-Length {content_length} > "
            f"cap {max_bytes}")


def _check_download_progress(total_bytes: int, max_bytes: int) -> None:
    """Bug #28/#29: running-total check called per chunk in the
    streaming loop. Catches Content-Length-absent cases where the
    CDN would otherwise trickle unbounded bytes.
    """
    if total_bytes > max_bytes:
        raise ValueError(
            f"download aborted: {total_bytes} bytes exceeds cap "
            f"{max_bytes}")


def _is_nexus_rate_limited(win, now: int) -> bool:
    """True when the auto-check should skip this cycle because Nexus
    previously returned 429 and the reset epoch hasn't passed yet.

    Bug 45: wires ``_pending_nexus_rate_limited_at`` into the
    actual timer decision so the captured reset_at isn't just a
    write-only breadcrumb.
    """
    until = int(getattr(win, "_nexus_rate_limited_until", 0) or 0)
    return until > int(now)


def _clear_auth_banner_state(win) -> None:
    """Bug #32: dismiss the "Nexus API key rejected" InfoBar and
    reset the flag when the user has saved a fresh valid key. Used
    by the Settings save path so the banner doesn't linger for up
    to 30 minutes until the next auto-check confirms.
    """
    banner = getattr(win, "_nexus_auth_banner", None)
    if banner is not None:
        try:
            banner.close()
        except Exception:
            pass
    win._nexus_auth_banner = None
    win._nexus_auth_banner_shown = False


def _snapshot_selected_labels(db, mod_id: int) -> dict | None:
    """Bug #24: capture the configurable-mod's ``selected_labels``
    before ``remove_mod`` cascade-deletes the mod_config row. Returns
    the parsed dict, or None when the mod was never configurable.
    """
    try:
        row = db.connection.execute(
            "SELECT selected_labels FROM mod_config WHERE mod_id = ?",
            (mod_id,),
        ).fetchone()
    except Exception:
        return None
    if not row or not row[0]:
        return None
    try:
        import json as _json
        data = _json.loads(row[0])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _restore_selected_labels(
    db, mod_id: int, snapshot: dict | None,
    available_preset_names,
) -> None:
    """Bug #24: write the preserved ``selected_labels`` to the new
    mod's ``mod_config`` row, filtering out preset names the author
    removed/renamed in the update. A no-op when ``snapshot`` is None.
    """
    if not snapshot:
        return
    allowed = set(available_preset_names or [])
    filtered = {k: v for k, v in snapshot.items() if k in allowed}
    if not filtered:
        return
    try:
        import json as _json
        db.connection.execute(
            "INSERT OR REPLACE INTO mod_config "
            "(mod_id, selected_labels) VALUES (?, ?)",
            (mod_id, _json.dumps(filtered)))
        db.connection.commit()
    except Exception as e:
        logger.debug("restore selected_labels failed: %s", e)


def _clear_pending_post_import_state(win, path) -> None:
    """Zero the post-import scratch attributes the pre-check stages
    accumulate. Safe to call regardless of whether the worker ran to
    completion or failed, prevents stale values from bleeding into
    the next import (Bug #14).
    """
    for attr in (
        "_update_priority",
        "_update_enabled",
        "_update_group_id",
        "_configurable_source",
        "_configurable_labels",
        "_original_drop_path",
        "_pending_selected_labels",
        "_last_existing_mod_id",
        "_pending_update_remove_mid",
        "_pending_update_old_name",
    ):
        setattr(win, attr, None)
    nrf = getattr(win, "_nexus_real_file_id_map", None)
    if isinstance(nrf, dict) and path is not None:
        nrf.pop(str(path), None)
    _pop_nxm_mod_id(win, path)


# The window slots that carry one drop's import context: what its
# pre-checks set up for its worker launch, and what its imports'
# finished handlers (or its own exit) settle and clear.
_DROP_CONTEXT_SLOTS = (
    "_update_priority", "_update_enabled", "_update_group_id",
    "_configurable_source", "_configurable_labels", "_variant_leaf_rel",
    "_original_drop_path", "_pending_selected_labels",
    "_pending_update_remove_mid", "_pending_update_old_name",
    "_pending_asi_from_variant", "_pending_variant_cleanup",
    "_pending_tmp_cleanup",
)


# The slots an import's pre-checks set for that import's own launch
# only. An extra pick runs inside the pre-checks of the drop's first
# pick, which may have set them already (see _holds_import_context).
_PER_IMPORT_SLOTS = (
    "_configurable_source", "_configurable_labels", "_variant_leaf_rel",
)


class _ImportDrop:
    """One drop: an ``_import_with_prechecks`` call and every import it
    starts, the extra picks of its multi-pick folder picker and a
    script-consent relaunch included. Any other import whose pre-checks
    start inside this drop's is a drop of its own.

    The window carries one drop's import context at a time, the drop
    in ``_import_context_drop``. ``context`` keeps this drop's while
    another drop's is on the window. ``extra_picks`` holds ``str()`` of
    the extra picks its folder picker handed to the queue."""
    __slots__ = ("__weakref__", "context", "extra_picks", "relaunches")

    def __init__(self) -> None:
        self.context: dict = {}
        self.relaunches = 0
        self.extra_picks: set[str] = set()


def _new_drop(win) -> _ImportDrop:
    """A new drop, which the window keeps a weak reference to for as
    long as something of the drop still runs (``_parked_by_other_drops``)."""
    drop = _ImportDrop()
    drops = getattr(win, "_import_drops", None)
    if drops is None:
        drops = win._import_drops = weakref.WeakSet()
    drops.add(drop)
    return drop


# _launch_import_worker's default ``drop``: the drop whose pre-checks
# launch the worker, None from outside any drop.
_LAUNCHING_DROP = object()


class _DropHold:
    """One ``_import_with_prechecks`` call's hold on its drop's import
    context."""
    __slots__ = ("drop", "held")

    def __init__(self, drop: _ImportDrop) -> None:
        self.drop = drop
        self.held = True


def _take_context_off_window(win) -> dict:
    context = {s: getattr(win, s, None) for s in _DROP_CONTEXT_SLOTS}
    for s in _DROP_CONTEXT_SLOTS:
        setattr(win, s, None)
    return context


def _put_context_on_window(win, context: dict) -> None:
    for s in _DROP_CONTEXT_SLOTS:
        setattr(win, s, context.get(s))


def _drop_in_use(win, drop) -> bool:
    """Whether an import of ``drop`` still needs its context: one of its
    pre-checks that has not handed it on, a worker still running, or a
    script-consent relaunch still to come. ``drop`` None stands for the
    launches from outside any drop (a cog variant swap, a config
    apply)."""
    holds = getattr(win, "_drop_holds", None) or ()
    workers = getattr(win, "_import_workers", None) or ()
    return (any(h.held and h.drop is drop for h in holds)
            or any(getattr(w, "_cdumm_drop", None) is drop
                   for w in workers)
            or bool(drop is not None and drop.relaunches))


def _holds_import_context(prechecks):
    """Wrap ``_import_with_prechecks``: the call holds its drop's import
    context from the start of its pre-checks until it hands it on
    (``_hand_on_import_context``) or returns.

    Other imports of the drop can end while it is still in its
    pre-checks. A multi-pick folder picker hands its extra picks to
    ``_queue_import``, which imports one at once when no worker is
    running, inside the drop that opened the picker: a call nested in
    this one, and part of the same drop (``_take_extra_picks``). It
    gets the drop's ``_PER_IMPORT_SLOTS`` back as they were when it
    returns, so it neither leaves its own for the first pick nor
    clears what the first pick set before its picker. And a picker's
    ``exec()`` runs a nested event loop, in which a running worker's
    finished signal arrives.

    Every other call is a new drop. Its context goes on the window, and
    when the drop whose context is there still has an import in
    flight, that context moves onto that drop (``_ImportDrop.context``).
    Its handlers put it back on the window while they run
    (``_drop_context_on_window``). That happens without any dialog:
    a cog swap or config apply launches a worker without checking
    ``_active_worker``, and a multi-pick drop runs one per pick, so
    when one finishes the queue starts the next drop while the other
    runs. A new drop can also start inside another drop's pre-checks,
    in a picker's nested event loop: an nxm:// download finishing
    there, or another worker's ``QTimer.singleShot(100,
    _process_next_import)`` firing there. Its pre-checks then run with
    the open drop's context off the window, and that context goes back
    when they return. When the drop on the window has nothing in
    flight, the new drop takes the window as it is, as before; one
    case of that is a drop's own exit starting the next queued import.
    """
    @functools.wraps(prechecks)
    def wrapper(self, *args, **kwargs):
        holds = getattr(self, "_drop_holds", None)
        if holds is None:
            holds = self._drop_holds = []
        owner = getattr(self, "_import_context_drop", None)
        inner = holds[-1].drop if holds else None
        if inner is not None and inner is owner:
            path = args[0] if args else kwargs.get("path")
            if str(path) in owner.extra_picks:
                kept = {s: getattr(self, s, None) for s in _PER_IMPORT_SLOTS}
                try:
                    return _run_holding(self, owner, prechecks, args, kwargs)
                finally:
                    for s, v in kept.items():
                        setattr(self, s, v)
        drop = _new_drop(self)
        if holds and (owner is None or owner is not inner
                      or _drop_in_use(self, owner)):
            # Pre-checks underneath this call still need their context.
            with _drop_context_on_window(self, drop):
                return _run_holding(self, drop, prechecks, args, kwargs)
        if owner is not None and _drop_in_use(self, owner):
            owner.context = _take_context_off_window(self)
        self._import_context_drop = drop
        return _run_holding(self, drop, prechecks, args, kwargs)
    return wrapper


def _run_holding(win, drop, prechecks, args, kwargs):
    hold = _DropHold(drop)
    win._drop_holds.append(hold)
    try:
        return prechecks(win, *args, **kwargs)
    finally:
        win._drop_holds.remove(hold)


def _take_extra_picks(win, picks) -> None:
    """Make ``picks``, the extra picks a multi-pick folder picker hands
    to the queue, imports of the drop whose pre-checks call this."""
    holds = getattr(win, "_drop_holds", None)
    if holds:
        holds[-1].drop.extra_picks.update(str(p) for p in picks)


def _parked_by_other_drops(win) -> set:
    """The mod ids parked by an accepted 'Update Mod?' of a drop other
    than the one on the window, while that drop's import is still in
    flight: its success removes the row, and its failure gives the row
    its name back."""
    own = getattr(win, "_import_context_drop", None)
    parked = set()
    for drop in list(getattr(win, "_import_drops", None) or ()):
        if drop is own or not _drop_in_use(win, drop):
            continue
        mid = drop.context.get("_pending_update_remove_mid")
        if mid is not None:
            parked.add(mid)
    return parked


def _hand_on_import_context(win) -> None:
    """Release the hold of the drop whose code calls this: its worker
    takes the context at launch, or the drop is ending the context
    itself. Pre-checks started inside that drop's have returned by the
    time its own code runs again, so its hold is the innermost."""
    holds = getattr(win, "_drop_holds", None)
    if holds:
        holds[-1].held = False


def _import_context_in_use(win) -> bool:
    """Whether another import of the drop whose context is on the window
    still needs it (``_drop_in_use``): one of its pre-checks that has
    not handed it on, a worker still running, or a script-consent
    relaunch. A worker reads the parked update, the snapshotted
    selected_labels and the variant .asi list when it finishes. A drop
    ending the context hands on its own hold before it asks.

    Imports of other drops do not count: they finish with their own
    drop's context on the window (``_drop_context_on_window``).
    """
    return _drop_in_use(win, getattr(win, "_import_context_drop", None))


@contextlib.contextmanager
def _drop_context_on_window(win, drop):
    """Run an import's code outside its drop's pre-checks (its worker's
    finished handler, a script-consent relaunch), or the pre-checks of
    a drop that starts inside another drop's, with ``drop``'s import
    context on the window, and put the window's own back after.

    A drop's context stays on the window after its pre-checks until
    another drop starts, so this swaps only when two drops' imports
    overlap. ``drop`` None (a launch from outside any drop: a cog
    variant swap or config apply) runs with an empty context; such a
    launch takes its own values from its launch snapshot and has no
    part in any drop's.
    """
    owner = getattr(win, "_import_context_drop", None)
    if drop is owner:
        yield
        return
    if owner is not None:
        owner.context = _take_context_off_window(win)
        kept = None
    else:
        kept = _take_context_off_window(win)
    _put_context_on_window(win, drop.context if drop is not None else {})
    win._import_context_drop = drop
    try:
        yield
    finally:
        # A drop that started inside a dialog this code opened, with no
        # pre-checks running underneath, has taken the window over; it
        # is that drop's now.
        if getattr(win, "_import_context_drop", None) is drop:
            left = _take_context_off_window(win)
            _put_context_on_window(
                win, owner.context if owner is not None else kept)
            win._import_context_drop = owner
            if drop is not None:
                drop.context = left
                # A failed variant import keeps its pre-extract folder
                # for the diagnostic, and the next successful import
                # removes it. With nothing of this drop left to import,
                # that is the window's drop's next success.
                vtmp = left.get("_pending_variant_cleanup")
                if (vtmp is not None and not _drop_in_use(win, drop)
                        and getattr(win, "_pending_variant_cleanup",
                                    None) is None):
                    win._pending_variant_cleanup = vtmp
                    left["_pending_variant_cleanup"] = None


def _relaunch_after_consent(win, path, existing_mod_id, drop,
                            ctx: dict) -> None:
    """Launch an import again after the user agreed to run its script.

    Replays the per-import context its first launch snapshotted and
    cleared, so the relaunch keeps the priority/enabled restore and
    the variant context, with the import's own drop context on the
    window, and launches it as that drop's import."""
    if drop is not None:
        drop.relaunches -= 1
    with _drop_context_on_window(win, drop):
        for k, v in ctx.items():
            setattr(win, f"_{k}", v)
        win._launch_import_worker(path, existing_mod_id, drop=drop)


def _settle_parked_update(win, new_mod_id: int | None) -> None:
    """Finish an accepted 'Update Mod?' that did not go through the
    import worker.

    The pre-checks park the installed row as '<name> (updating)' and
    leave it to the worker's ``_on_finished`` to remove on success or
    rename back on failure (audit C8). A drop that ends in the
    pre-checks never reaches that handler, so the park is settled here
    the same way: with ``new_mod_id`` (the row an in-process variant
    import just created) the old row is removed and the new row takes
    its priority, enabled state, folder group and selected_labels;
    with None (a cancelled picker, a failed variant import) the old
    row gets its name back. While another import of the same drop still
    needs the park (``_import_context_in_use``), it is left for that
    import to settle.
    """
    _hand_on_import_context(win)
    old_mid = getattr(win, "_pending_update_remove_mid", None)
    if old_mid is None or _import_context_in_use(win):
        return
    old_name = getattr(win, "_pending_update_old_name", None)
    win._pending_update_remove_mid = None
    win._pending_update_old_name = None
    if new_mod_id is None:
        try:
            win._mod_manager.rename_mod(old_mid, old_name or "Restored Mod")
            logger.info(
                "update-flow: import ended without a new version, "
                "restored old mod %d", old_mid)
        except Exception as e:  # noqa: BLE001 - as the worker's error path
            logger.warning(
                "update-flow: could not restore old mod %d: %s", old_mid, e)
        return
    done = _hand_over_companions(win, old_mid, new_mod_id, old_name)
    if done.keep_old:
        _keep_parked_row(win, old_mid, old_name)
    else:
        try:
            win._mod_manager.remove_mod(old_mid)
            logger.info(
                "update-flow: removed old mod %d after successful in-process "
                "update import", old_mid)
        except Exception as e:  # noqa: BLE001 - still carry its state over
            logger.warning(
                "update-flow: removing old mod %d failed: %s", old_mid, e)
            _old_row_not_removed(win, old_mid, old_name)
    if not done.state_goes_on:
        return
    upri = getattr(win, "_update_priority", None)
    if upri is not None:
        _write_update_state(
            win, "UPDATE mods SET priority = ?, enabled = ?, "
            "group_id = ? WHERE id = ?",
            (upri, 1 if done.switch_on
             else getattr(win, "_update_enabled", None) or 0,
             getattr(win, "_update_group_id", None), new_mod_id))
    # import_multi_variant writes no mod_config row for the new mod, so
    # every snapshotted name is available, as in _on_finished when the
    # new row has no labels of its own.
    snap = getattr(win, "_pending_selected_labels", None)
    if snap:
        _restore_selected_labels(win._db, new_mod_id, snap, snap.keys())


def _hand_over_companions(win, old_mid: int, new_mid: int | None,
                          old_name: str | None) -> mod_companions.HandOver:
    """Before the parked row ``old_mid`` goes: the other cards its archive
    was imported as (a .field.json next to an overlay) hand their place to
    the ones the new version brought. Left alone, each update of the mod
    added one more of them to the list, the old one still switched on.
    The caller removes the old row, unless ``keep_old``, and gives its
    state to the new one where ``state_goes_on``."""
    done = mod_companions.HandOver()
    if new_mid is None or new_mid == old_mid:
        return done
    from cdumm.engine.import_handler import card_game_files, files_taken_off
    try:
        deltas_dir = win._mod_manager._deltas_dir
        files = card_game_files(win._db, deltas_dir, old_mid)
        done = mod_companions.hand_over(
            win._db, old_mid, new_mid, win._mod_manager.remove_mod,
            names=(old_name or "",), held_files=bool(files))
        notes = _hand_over_notes(done)
        gone = ([] if done.keep_old else
                files_taken_off(win._db, deltas_dir, new_mid, files))
        if gone:
            notes.append(tr("main.update_files_off", names=_few(gone)))
        for note in notes:
            logger.info("update-flow: %s", note)
            if isinstance(win, QWidget):
                InfoBar.warning(
                    title=tr("main.import_complete"), content=note,
                    duration=10000, position=InfoBarPosition.TOP, parent=win)
    except Exception as e:  # noqa: BLE001 - the update itself is done
        logger.warning(
            "update-flow: the cards that came with mod %d were not handed "
            "over to mod %d: %s", old_mid, new_mid, e)
    if done.state_goes_on:
        try:
            from cdumm.steam_fetch.offers import carry_offered
            carry_offered(win._db.connection, old_mid, new_mid)
            win._db.connection.commit()
        except Exception as e:  # noqa: BLE001 - the update itself is done
            logger.warning(
                "update-flow: the Steam fetch answers of mod %d were not "
                "carried to mod %d: %s", old_mid, new_mid, e)
    return done


def _hand_over_notes(done: mod_companions.HandOver) -> list[str]:
    """What the player is told of the cards an update left in the list."""
    notes = []
    if done.kept:
        notes.append(tr("main.update_cards_kept",
                        names=", ".join(done.kept)))
    if done.off:
        notes.append(tr("main.update_cards_off", names=", ".join(done.off)))
    if done.unsure:
        notes.append(tr("main.update_cards_unsure",
                        names=", ".join(done.unsure)))
    if done.replaced:
        notes.append(tr("main.update_cards_replaced", names=", ".join(
            f'"{was}" \u2192 "{now}"' for was, now in done.replaced)))
    return notes + [localize(text) for text in done.notes]


def _few(names: list[str], limit: int = 6) -> str:
    """The first ``limit`` names for a message; the log gets them all."""
    if len(names) > limit:
        logger.info("all %d: %s", len(names), ", ".join(names))
        names = [*names[:limit],
                 tr("main.more_notes", n=len(names) - limit)]
    return ", ".join(names)


def _keep_parked_row(win, old_mid: int, old_name: str | None) -> None:
    """The new version has no file that can go in place of the parked row:
    the row stays, under its own name."""
    try:
        win._mod_manager.rename_mod(old_mid, old_name or "Restored Mod")
        logger.info("update-flow: kept old mod %d; no new file took its "
                    "place", old_mid)
    except Exception as e:  # noqa: BLE001 - the update itself is done
        logger.warning(
            "update-flow: could not restore old mod %d: %s", old_mid, e)


def _write_update_state(win, sql: str, args: tuple, db=None,
                        was=None) -> None:
    """Run one UPDATE that ends an accepted update: the old row off, or
    its place and on/off state to the new one. Lost to a locked database,
    it would leave both versions on, or neither. So it is tried again
    every few seconds (``db`` is set then), without waiting for the lock,
    which would freeze the window, and not while a task runs: an Apply
    reads which mods are on at its start and at its end. A mod the player
    has switched since (it ``was`` otherwise) is left alone."""
    again = db is not None
    db = db or win._db
    if again and win._db is not db:
        return
    if not (again and getattr(win, "_active_worker", None) is not None):
        try:
            conn = db.connection
            wait = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            now = conn.execute("SELECT enabled FROM mods WHERE id = ?",
                               args[-1:]).fetchone()
            if again:
                if now != was:
                    return
                conn.execute("PRAGMA busy_timeout=0")
            was = now
            try:
                conn.execute(sql, args)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.execute(f"PRAGMA busy_timeout={wait}")
            if again:
                logger.info("update-flow: wrote the state of mod %s", args[-1])
                win._refresh_all()
            return
        except Exception as e:  # noqa: BLE001 - the update itself is done
            if not again:
                logger.warning("update-flow: could not write the state of "
                               "mod %s: %s", args[-1], e)
            if "locked" not in str(e):
                return
    QTimer.singleShot(3000, functools.partial(
        _write_update_state, win, sql, args, db, was))


def _old_row_not_removed(win, old_mid: int, old_name: str | None) -> None:
    """The update is installed, but removing the parked row failed. Left
    as it was, it stayed in the list as '<name> (updating)', switched on
    beside the new version, and nothing said so. It is switched off, named
    so that the next update finds the new version and not this row, and
    the player is told to remove it."""
    name = old_name or f"Mod {old_mid}"
    _write_update_state(
        win, "UPDATE mods SET name = ?, enabled = 0 WHERE id = ?",
        (tr("main.update_old_name", name=name), old_mid))
    InfoBar.warning(
        title=tr("main.import_complete"),
        content=tr("main.update_old_not_removed", name=name),
        duration=-1, position=InfoBarPosition.TOP, parent=win)


def _end_import_without_worker(win) -> None:
    """Close a drop that ends in the pre-checks without launching the
    import worker: it was skipped or declined, a picker was cancelled,
    or a variant pack was imported in-process.

    Otherwise only the worker launch (snapshot_and_clear_import_context)
    and its ``_on_finished`` clear the per-import slots, so the next drop
    that does reach the worker inherits them: it deletes a row still
    parked by an accepted 'Update Mod?', takes that row's priority,
    enabled state, group and labels, and is marked configurable with
    another mod's archive as its source.

    The ``_PER_IMPORT_SLOTS`` are always cleared: they are this import's
    own, since an extra pick of a multi-pick folder picker gets the
    first pick's back when it returns (``_holds_import_context``), and a
    worker in flight took its own copy at launch. The rest is left
    alone while another import of the same drop still needs it
    (``_import_context_in_use``); that import ends it. A worker of
    another drop does not keep it.
    """
    for s in _PER_IMPORT_SLOTS:
        setattr(win, s, None)
    _hand_on_import_context(win)
    if _import_context_in_use(win):
        return
    _settle_parked_update(win, None)
    win._pending_asi_from_variant = None
    _clear_pending_post_import_state(win, None)


def _end_failed_import(win, path) -> None:
    """Close a drop whose import worker failed: it reported an error,
    crashed or exited non-zero without a result, was killed as stalled,
    or never started.

    The failure handler gives a parked row its name back; this ends
    the rest of the drop's context the way the success handler does.
    Otherwise the next import that succeeds through the worker writes
    the snapshotted selected_labels onto its own row and installs the
    failed variant pack's bundled .asi into bin64.

    The variant pre-extract folder stays, as before: when the queue is
    empty, the Inspect page's diagnostic reads the failed path, which
    for a folder-variant pick is inside it. The next successful import
    removes it.

    It runs inside the failing worker's finished handler, so the
    context on the window is that worker's drop's
    (``_drop_context_on_window``). While another import of that drop
    still needs it (``_import_context_in_use``), it is left alone, and
    that import ends it. A multi-pick drop can run an extra pick's
    worker and its first pick's at once, and either can fail first.
    And the drop can still be in its pre-checks: an extra pick's worker
    can fail while the first pick's picker is open, and on Windows Qt
    reports a worker that fails to start from inside ``start()``,
    inside the picker loop that started it.
    """
    if _import_context_in_use(win):
        return
    win._pending_asi_from_variant = None
    _clear_pending_post_import_state(win, path)


_TOGGLE_TMP_PREFIX = "cdumm_toggle_"


def _write_toggle_pick(data: dict, source: Path) -> Path:
    """Write the toggle picker's filtered JSON into a new folder of its
    own, under the original file name, and return the file.

    The detector's ``_json_path`` is a ``Path``, which ``json.dump``
    can't write, so ``_``-prefixed keys are dropped first, as
    ``import_json_as_entr`` does before archiving (#485).
    """
    import json
    import shutil
    import tempfile
    name = Path(data.get("_json_path") or source).name
    if not name.lower().endswith(".json"):
        name = f"{Path(name).stem or 'mod'}.json"
    folder = Path(tempfile.mkdtemp(prefix=_TOGGLE_TMP_PREFIX))
    out = folder / name
    try:
        out.write_text(json.dumps(
            {k: v for k, v in data.items() if not k.startswith("_")},
            indent=2), encoding="utf-8")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return out


def _drop_with_pick(root: Path, presets: list[tuple], picked: Path,
                    data: dict, name: str, *, move: bool) -> Path | None:
    """A folder ``name`` with what the drop in ``root`` holds, where the
    JSON file ``picked`` is the only one left of ``presets`` and has the
    picked ``data``. None when the drop holds nothing but JSON patches:
    then the picked file is all there is to import.

    The rest of the drop used to be lost with the pick: a pack, a
    .field.json or game files next to the JSON files. ``move``: ``root``
    is a temp folder of ours, taken as it is.
    """
    import json
    import os
    import shutil
    import tempfile

    from cdumm.engine.import_handler import json_patches_beside, parts_beside
    if not parts_beside(root, presets):
        return None

    def link(src: str, dst: str) -> None:
        try:
            os.link(os.path.realpath(src), dst)
        except OSError:
            shutil.copy2(src, dst)

    folder = Path(tempfile.mkdtemp(prefix=_TOGGLE_TMP_PREFIX))
    whole = folder / name
    try:
        # Read before the files move.
        others = json_patches_beside(root, presets)
        others += [p.relative_to(root).as_posix() for p, _d in presets]
        pick = picked.relative_to(root)
        if move:
            shutil.move(str(root), str(whole))
        else:
            shutil.copytree(root, whole, copy_function=link,
                            ignore=shutil.ignore_patterns("_f3_variants"))
        # Unlinked, not written over: it may be the user's own file.
        for rel in others:
            (whole / rel).unlink()
        (whole / pick).write_text(json.dumps(
            {k: v for k, v in data.items() if not k.startswith("_")},
            indent=2), encoding="utf-8")
    except Exception:
        if move and whole.is_dir() and not root.exists():
            shutil.move(str(whole), str(root))
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return whole


def _is_drop_with_pick(path: Path) -> bool:
    """Whether ``path`` is a folder :func:`_drop_with_pick` made."""
    return (path.parent.name.startswith(_TOGGLE_TMP_PREFIX)
            and path.suffix.lower() != ".json")


def _parts_lost(root: Path, presets: list[tuple], *,
                rest_goes_on: bool = False) -> str | None:
    """What to tell the user of the parts of the drop in ``root`` that the
    pick among ``presets`` leaves out. ``rest_goes_on``: all but the JSON
    patches the picker didn't offer are imported with it."""
    from cdumm.engine.import_handler import json_patches_beside, parts_beside
    try:
        left = json_patches_beside(root, presets)
        if not rest_goes_on:
            left = parts_beside(root, presets) + left
    except Exception as e:  # noqa: BLE001 - never costs the import
        logger.warning("other parts of %s not listed: %s", root, e)
        return None
    return tr("main.parts_left_out", names=_few(left)) if left else None


def _tell_parts_lost(win, note: str | None) -> None:
    if note:
        logger.warning("import: %s", note)
        InfoBar.warning(
            title=tr("main.import_complete"), content=note, duration=12000,
            position=InfoBarPosition.TOP, parent=win)


def _tell_table_note(win, result: dict) -> None:
    """Say what Apply will do with the data table changes of the presets
    ``import_multi_variant`` imported. Working that out takes seconds, so
    it is done beside the window, and said when it is known."""
    if result.get("info"):
        _tell_parts_lost(win, localize(result["info"]))
        return
    merged = result.get("merged_json")
    if not merged:
        return
    import threading
    db_path, game_dir = win._db.db_path, win._game_dir

    def work() -> None:
        import sqlite3
        from contextlib import closing
        from types import SimpleNamespace

        from cdumm.engine.variant_handler import table_note
        try:
            # a connection belongs to the thread that opened it
            with closing(sqlite3.connect(str(db_path), timeout=5)) as con:
                note = table_note(SimpleNamespace(connection=con),
                                  int(result["mod_id"]), merged, game_dir)
            if note:
                win._dispatcher.call(
                    lambda: _tell_parts_lost(win, localize(note)))
        except Exception:   # the import is done; Apply says it again
            logger.warning("table changes of %r not checked",
                           result.get("mod_name"), exc_info=True)

    threading.Thread(target=work, daemon=True, name="cdumm-note").start()


def _remove_pending_tmp(win) -> None:
    """Delete the folder :func:`_write_toggle_pick` or
    :func:`_drop_with_pick` made for the last import, and nothing else.
    The slot once held the system temp folder itself (#485), so anything
    that isn't a picker folder is left alone."""
    import shutil
    import tempfile
    tmp = getattr(win, "_pending_tmp_cleanup", None)
    win._pending_tmp_cleanup = None
    if not tmp:
        return
    tmp = Path(tmp)
    try:
        is_root = tmp.resolve() == Path(tempfile.gettempdir()).resolve()
    except OSError:
        is_root = True
    if is_root or not tmp.name.startswith(_TOGGLE_TMP_PREFIX):
        logger.warning("Not removing %s: not a toggle picker folder", tmp)
        return
    shutil.rmtree(tmp, ignore_errors=True)


def _pop_nxm_mod_id(win, path) -> int:
    """Return, and forget, the Nexus mod id an nxm:// download of
    ``path`` arrived with, or 0 when it didn't come through nxm://.

    The nxm:// URL names the mod outright, but only its file id used to
    be handed on to the import, so the post-import steps re-derived the
    mod id from the filename and stored none when the name didn't parse
    (GitHub #379). Keyed on ``str(path)`` like
    ``_nexus_real_file_id_map``.
    """
    nmm = getattr(win, "_nexus_nxm_mod_id_map", None)
    if not isinstance(nmm, dict) or path is None:
        return 0
    try:
        return max(int(nmm.pop(str(path), 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


def _decide_auth_banner(
    had_error: bool, previously_shown: bool
) -> tuple[bool, bool]:
    """Decide whether to show the "Nexus API key rejected" banner
    for the current update cycle.

    Returns ``(show_now, new_flag)``. ``show_now`` is True only on
    the *first* failure after a success (or at startup); ``new_flag``
    replaces the previous ``_nexus_auth_banner_shown`` value and
    resets on any successful cycle so a later failure re-surfaces
    the banner (Bug #18).
    """
    if had_error:
        return (not previously_shown, True)
    return (False, False)


def _merge_nexus_updates(prev: dict, new: dict) -> dict:
    """Merge one update-check cycle's results over the previous state.

    check_mod_updates only returns entries for mods whose file list it
    actually fetched this cycle; mods skipped by the 1-week feed
    optimisation are absent from ``new``. Replacing the state dict
    wholesale therefore WIPED known-outdated entries whenever a later
    cycle skipped them, so the user's red pills flipped back to
    "up-to-date" ~30s after a check that had just found updates,
    because the first check stamped nexus_last_checked_at and the
    second cycle feed-skipped everything (#194, GabrielNunesIT).

    Skipped mods keep their last known state (that is the feed-skip's
    own premise), freshly checked mods get overwritten, and failure
    cycles (auth error / rate limit / transport, ``new`` is empty)
    leave the previous state untouched. Returns a new dict; neither
    input is mutated.

    Cached entries (``from_cache=True``, emitted by the feed-skip
    optimization since 2026-06-11 so skipped-but-known-current mods
    render green instead of unknown-grey) never overwrite a known
    has_update=True state: an update older than the 1-week feed
    window would otherwise flip a red pill green. Only a LIVE fetch
    (from_cache absent/False) may clear an outdated flag.
    """
    merged = dict(prev or {})
    for key, status in (new or {}).items():
        existing = merged.get(key)
        if (existing is not None
                and getattr(existing, "has_update", False)
                and getattr(status, "from_cache", False)):
            continue
        merged[key] = status
    return merged


def _batch_result_for_index(batch_results: list, idx: int,
                            path_stem: str = ""):
    """Find the batch_item result for source-list index ``idx``.

    The batch worker emits each result with the key ``index`` (the
    position of the source path in the submitted list). Failed items
    never reach the success list, so positional matching (zip) shifts
    every result after the first failure onto the wrong path; keying
    by ``index`` keeps the pairing correct. Falls back to name
    similarity when no index matches (older workers / renamed drops).
    Returns the matching result dict or None.
    """
    for r in batch_results:
        if r.get("index") == idx:
            return r
    if path_stem:
        for r in batch_results:
            rname = r.get("name", "")
            if rname and (path_stem in rname or rname in path_stem):
                return r
    return None


def _resolve_post_import_target_id(
    result_mod_id: int | None,
    existing_mod_id: int | None,
    max_row_id: int | None,
) -> int | None:
    """Pick the correct row to stamp post-import metadata onto.

    Priority: worker-emitted ``result_mod_id`` > prebound
    ``existing_mod_id`` > ``MAX(id)`` fallback.

    Before this helper existed, the post-import UPDATE statements used
    ``WHERE id = (SELECT MAX(id) FROM mods)`` unconditionally. That
    works for fresh inserts but breaks for the nxm:// update-in-place
    flow: the update lands on row 1333, while MAX(id) might be 1361.

    Returning None means "we don't know which row, write nothing"
    rather than silently targeting the wrong row.
    """
    if result_mod_id:
        return int(result_mod_id)
    if existing_mod_id:
        return int(existing_mod_id)
    if max_row_id:
        return int(max_row_id)
    return None


def _import_worker_exit_error(
    exit_code: int,
    is_crash: bool,
    had_result: bool,
) -> str | None:
    """Return a user-facing error when the import worker finished without
    a usable result, or None when the completion can be trusted.

    GitHub #193 (RoGreat, Linux native / NixOS): an nxm download produced
    a file in /tmp/cdumm_nxm_*, the progress UI showed, but nothing
    imported and there was "no obvious error". The completion handler
    only caught QProcess.CrashExit, so a worker that exited NormalExit
    with a non-zero code WITHOUT printing a JSON done/error line flowed
    into the success branch and showed a fake "import succeeded".

    ``had_result`` is True when the worker emitted a JSON ``done`` or
    ``error`` line (so its own message already covers the outcome). When
    it did, trust the worker and return None. Otherwise a crash OR a
    non-zero exit is a silent failure that must be surfaced with the
    exit code so the user (and a NixOS bug report) can see it.
    """
    if had_result:
        return None
    if is_crash:
        return (
            f"Import worker crashed (exit code {exit_code}). This usually "
            f"means a native extension hit a segfault or the worker was "
            f"killed externally. Try the import again; if it persists, "
            f"attach the bug report and the cdumm_worker.log file to a new "
            f"GitHub issue."
        )
    if exit_code != 0:
        return (
            f"Import worker exited with code {exit_code} without reporting "
            f"a result, so nothing was imported. On Linux this often means "
            f"the worker subprocess could not import the cdumm package or "
            f"could not read the downloaded file. Attach the bug report and "
            f"cdumm_worker.log to a new GitHub issue."
        )
    return None


def _resolve_steam_exe(game_dir, find_steam_root):
    """Locate ``steam.exe`` for the ``-applaunch`` launch path.

    GitHub #186 (lupo1190): the applaunch option logged 'steam.exe not
    found (steam_root=None)' because ``_find_steam_root`` only probes
    ``<drive>:/Steam`` and ``<drive>:/SteamLibrary``, and their Steam
    lived at ``C:\\Games\\Steam`` (game at
    ``C:\\Games\\Steam\\steamapps\\common\\Crimson Desert``).

    A Steam-installed game is always at
    ``<steam_root>/steamapps/common/<game>``, so the steam root is
    ``game_dir.parents[2]`` and ``steam.exe`` sits there. Derive it from
    the game we already know about FIRST (authoritative, it can't pick
    the wrong Steam client on a multi-Steam machine), then fall back to
    ``find_steam_root`` only if the derived path has no ``steam.exe``.

    Returns the ``Path`` to ``steam.exe`` when it exists, else ``None``.
    ``find_steam_root`` is injected so the resolution is unit-testable.
    """
    from pathlib import Path as _Path
    try:
        derived_root = _Path(game_dir).parents[2]
    except IndexError:
        derived_root = None
    if derived_root is not None:
        candidate = derived_root / "steam.exe"
        if candidate.exists():
            return candidate
    try:
        fallback_root = find_steam_root()
    except Exception:
        fallback_root = None
    if fallback_root is not None:
        candidate = _Path(fallback_root) / "steam.exe"
        if candidate.exists():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Thread-safe callback dispatcher
# ---------------------------------------------------------------------------

class _MainThreadDispatcher(QObject):
    """Routes callbacks from worker threads to the main thread."""
    _dispatch = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dispatch.connect(self._execute)

    @Slot(object, object)
    def _execute(self, func, args):
        func(*args)

    def call(self, func, *args):
        self._dispatch.emit(func, args)


# ---------------------------------------------------------------------------
# Custom logo widget, scales with sidebar compact/expanded state
# ---------------------------------------------------------------------------

def fit_navigation(panel, widgets) -> None:
    """Give the sidebar ``panel`` the width its longest label needs, the
    usual 220 at least, and widen it at once when it is open."""
    # around the text: 44 before, 13 after, 10 for the panel's own edges
    # itemWidget is what draws, in a larger font than the row's own
    need = max((getattr(w, "itemWidget", w).fontMetrics()
                .horizontalAdvance(w.text()) + 44 + 13 + 10 + 4
                for w in widgets if callable(getattr(w, "text", None))),
               default=0)
    width = min(max(220, need), 340)
    if width == panel.expandWidth:
        return
    panel.setExpandWidth(width)
    if not panel.isCollapsed():
        for w in widgets:
            if not getattr(w, "isCompacted", True):
                w.setFixedWidth(width - 10)
                if hasattr(w, "itemWidget"):
                    w.itemWidget.setFixedWidth(width - 10)
        panel.resize(width, panel.height())


class CdummLogoWidget(NavigationWidget):
    """Logo widget that fills the sidebar: large when expanded, icon when compact.
    Pre-caches scaled pixmaps and matches the sidebar's 150ms OutQuad animation.
    Supports theme-aware logo switching (light/dark variants).
    """

    _COMPACT_SIZE = 36
    _EXPANDED_HEIGHT = 100

    def __init__(self, logo_light: str, logo_dark: str = "", parent=None):
        super().__init__(isSelectable=False, parent=parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._on_click = None
        self._logo_light = logo_light
        self._logo_dark = logo_dark or logo_light
        self._load_pixmap(logo_light)
        self.setFixedSize(40, self._COMPACT_SIZE)

        # Match sidebar's animation timing
        self._height_anim = QPropertyAnimation(self, b"fixedHeight")
        self._height_anim.setDuration(350)
        self._height_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _load_pixmap(self, path: str) -> None:
        self._pixmap = QPixmap(path) if path else QPixmap()
        self._compact_pm = self._pixmap.scaled(
            32, 32, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation) if not self._pixmap.isNull() else QPixmap()
        self._expanded_pm = QPixmap()  # rebuilt in setCompacted

    def set_theme_variant(self, is_dark: bool) -> None:
        """Switch between light/dark logo and rebuild caches."""
        path = self._logo_dark if is_dark else self._logo_light
        self._load_pixmap(path)
        # Rebuild expanded cache if sidebar is currently expanded
        if not self.isCompacted and not self._pixmap.isNull():
            self._expanded_pm = self._pixmap.scaled(
                self.EXPAND_WIDTH - 16, self._EXPANDED_HEIGHT - 12,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        self.update()

    def _get_fixed_height(self):
        return self.maximumHeight()

    def _set_fixed_height(self, h):
        self.setFixedHeight(int(h))
        self.update()

    fixedHeight = Property(int, _get_fixed_height, _set_fixed_height)

    def setCompacted(self, isCompacted: bool):
        if isCompacted == self.isCompacted:
            return
        self.isCompacted = isCompacted

        # Cache expanded pixmap on first expand (EXPAND_WIDTH is set by then)
        if not isCompacted and self._expanded_pm.isNull() and not self._pixmap.isNull():
            self._expanded_pm = self._pixmap.scaled(
                self.EXPAND_WIDTH - 16, self._EXPANDED_HEIGHT - 12,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)

        target_h = self._COMPACT_SIZE if isCompacted else self._EXPANDED_HEIGHT
        if isCompacted:
            self.setFixedWidth(40)
        else:
            self.setFixedWidth(self.EXPAND_WIDTH)

        self._height_anim.stop()
        self._height_anim.setStartValue(self.height())
        self._height_anim.setEndValue(target_h)
        self._height_anim.start()

    def paintEvent(self, e):
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)

        # Use pre-cached pixmap, just center it
        pm = self._compact_pm if self.isCompacted else self._expanded_pm
        if pm.isNull():
            pm = self._compact_pm
        x = (self.width() - pm.width()) // 2
        y = (self.height() - pm.height()) // 2
        painter.drawPixmap(x, y, pm)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._on_click:
            self._on_click()
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Stub pages, minimal placeholders until real pages are built
# ---------------------------------------------------------------------------

class _StubPage(SmoothScrollArea):
    def __init__(self, name, parent=None):
        super().__init__(parent)
        self.setObjectName(name)
        self.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.addWidget(SubtitleLabel(name))
        self.setWidget(container)
        self.enableTransparentBackground()

    def set_managers(self, **kwargs):
        pass

    def refresh(self):
        pass


from cdumm.gui.pages.mods_page import ModsPage as PazModsPage  # noqa: E402
from cdumm.gui.pages.asi_page import AsiPluginsPage  # noqa: E402
from cdumm.gui.pages.activity_page import ActivityPage  # noqa: E402
from cdumm.gui.pages.about_page import AboutPage  # noqa: E402
from cdumm.gui.pages.bug_report_page import BugReportPage  # noqa: E402
from cdumm.gui.pages.settings_page import SettingsPage  # noqa: E402
from cdumm.gui.pages.tool_page import (  # noqa: E402
    VerifyStatePage, CheckModsPage, FindCulpritPage,
    InspectModPage, FixEverythingPage, RescanPage,
)
from cdumm.gui.pages.reshade_page import ReshadePage  # noqa: E402
from cdumm.gui.pages.game_data_page import GameDataPage  # noqa: E402

_TOOL_PAGES = (
    "verify_state_page", "check_mods_page", "find_culprit_page",
    "inspect_mod_page", "fix_everything_page", "rescan_page",
)

#: The pages that are built when they are first opened, and their names in
#: the sidebar (what each page sets as its object name).
_LATE_PAGES = {
    "activity_page": "ActivityPage",
    "verify_state_page": "VerifyStatePage",
    "check_mods_page": "CheckModsPage",
    "find_culprit_page": "FindCulpritPage",
    "inspect_mod_page": "InspectModPage",
    "fix_everything_page": "FixEverythingPage",
    "rescan_page": "RescanPage",
    "game_data_page": "GameDataPage",
    "reshade_page": "reshade_page",
    "bug_report_page": "BugReportPage",
    "settings_page": "SettingsPage",
    "about_page": "AboutPage",
}


def _drop_name(path: Path) -> str:
    """The name of a dropped file without its extension. A folder has none,
    also when it is gone by now: WorldChat-0.3.0 is not WorldChat-0.3."""
    from cdumm.gui.components.add_mod import MOD_FILES
    if path.suffix.lower() in MOD_FILES and not path.is_dir():
        return path.stem
    return path.name


def _record_asi_version(win, source: Path, installed_files: list[str]) -> str:
    """Store the version that ``source``'s name or content tells for the
    plugins it put in bin64, and return it ("" when it tells none)."""
    from cdumm.asi import plugin_version
    version = win._get_drop_version(source)
    if not version:
        # WorldChat-0.3.0.zip: no "v", and not a name Nexus gives
        from cdumm.engine.nexus_filename import extract_version_from_filename
        version = extract_version_from_filename(_drop_name(source))
    plugin_version.record(win._db.connection, win._game_dir / "bin64",
                          installed_files, version)
    return version


def _show_pages_at_once(win) -> None:
    """Without the slide between two pages. A button moved away under the
    mouse while the page slid in, so a click on it just after changing the
    page did nothing. The slide also draws the whole new page again for every
    step, up to 19 times, and lagged on a Mac, whose screen has four times
    the dots."""
    win.stackedWidget.setAnimationEnabled(False)


def _built_page(win, name: str) -> QWidget | None:
    """``win``'s page ``name``, or None while it isn't built. Asking the
    window itself would build it."""
    if name in (vars(win).get("_unbuilt_pages") or ()):
        return None
    return getattr(win, name, None)


# ---------------------------------------------------------------------------
# CdummWindow, the v3 main window
# ---------------------------------------------------------------------------

def _use_own_window_buttons(win) -> None:
    """On a Mac, show the title bar's own buttons in place of the system's.

    qfluentwidgets moves the system's buttons to the right end of the title
    bar, but only when the window paints. macOS lays them out on the left
    again when the window is resized, goes to the background or leaves full
    screen, so they jumped between the two corners, there on top of the menu
    button. macOS leaves hidden ones hidden. Qt can show them again, see
    ``_KeepsOwnTitleBar``.

    The middle one goes in and out of full screen, as the system's does.
    """
    win.setSystemTitleBarButtonVisible(False)
    for button in (win.titleBar.minBtn, win.titleBar.maxBtn,
                   win.titleBar.closeBtn):
        button.show()
    middle = win.titleBar.maxBtn
    middle.clicked.disconnect()
    win.winId()  # makes the window's handle if there is none yet
    keeper = _KeepsOwnTitleBar(win)
    win.windowHandle().installEventFilter(keeper)

    def in_or_out_of_full_screen() -> None:
        if not win.isFullScreen():
            win.showFullScreen()
        elif keeper.was_maximized:
            win.showMaximized()
        else:
            win.showNormal()

    middle.clicked.connect(in_or_out_of_full_screen)


class _KeepsOwnTitleBar(QObject):
    """Puts the title bar back after Qt has set up the Mac window afresh.

    Qt does that when full screen begins or ends, and shows the system's
    buttons again when a dialog opens or closes. The system's title bar then
    lies on top of ours, and the window can't be dragged. Qt doesn't tell the
    widget when ``showNormal`` ended the full screen, so this listens to the
    window's handle, which gets the event each time, after the change.
    """

    _AFTER = (QEvent.Type.WindowStateChange, QEvent.Type.WindowBlocked,
              QEvent.Type.WindowUnblocked)

    def __init__(self, win) -> None:
        super().__init__(win)
        self._win = win
        # Before the full screen, whether our button or macOS started it.
        self.was_maximized = False

    def eventFilter(self, handle, event) -> bool:  # noqa: N802
        if event.type() in self._AFTER:
            if (event.type() == QEvent.Type.WindowStateChange
                    and handle.windowState() == Qt.WindowState.WindowFullScreen):
                self.was_maximized = bool(
                    event.oldState() & Qt.WindowState.WindowMaximized)
            self._win._updateSystemTitleBar()
            self._win.update()
        return False


def _picture_of_the_middle_button(win) -> None:
    """The title bar itself only asks whether the window is maximised."""
    win.titleBar.maxBtn.setMaxState(win.isMaximized() or win.isFullScreen())


class CdummWindow(FluentWindow):
    def __init__(
        self,
        db: Database | None = None,
        game_dir: Path | None = None,
        app_data_dir: Path | None = None,
        startup_context: dict | None = None,
    ) -> None:
        super().__init__()

        # Disable the Windows 11 Mica backdrop. Mica tints the window from the
        # desktop wallpaper and — because Windows dims inactive windows — makes
        # the whole background visibly change every time the app gains or loses
        # focus. Turning it off gives one steady, focus-independent background.
        try:
            self.setMicaEffectEnabled(False)
        except Exception:  # noqa: BLE001 — older qfluentwidgets / non-Windows
            pass

        if IS_MACOS:
            _use_own_window_buttons(self)

        # ── Window chrome ─────────────────────────────────────────────
        self.setWindowTitle(tr("app.name_short") + " v" + __version__)
        self.setMinimumSize(1000, 700)
        self.resize(1100, 750)

        # Restore saved window geometry (size/position) from the previous session.
        # Stored as base64(QByteArray) in the config table so it survives DB copies.
        if db is not None:
            try:
                from cdumm.storage.config import Config
                from PySide6.QtCore import QByteArray
                saved = Config(db).get("window_geometry")
                if saved:
                    geom = QByteArray.fromBase64(saved.encode("ascii"))
                    if not geom.isEmpty():
                        self.restoreGeometry(geom)
            except Exception as _e:
                logger.debug("Could not restore window geometry: %s", _e)

        # Hide the small icon in title bar, center title across full window width
        self.titleBar.iconLabel.hide()
        # Remove titleLabel from layout, we'll position it manually in resizeEvent
        self.titleBar.hBoxLayout.removeWidget(self.titleBar.titleLabel)
        self.titleBar.titleLabel.setParent(self)  # parent to main window, not title bar
        self.titleBar.titleLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.titleBar.titleLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        # Keep the macOS Dock icon under CFBundleIconFile control. The status
        # item gets its own explicit PNG later in _setup_tray_icon.
        from cdumm.gui.app_icon import apply_application_icon
        apply_application_icon(self)

        # ── Window-scoped drag-drop ──────────────────────────────────
        self.setAcceptDrops(True)
        self._drop_overlay = DropOverlay(self)

        # ── Shared state (mirrors old MainWindow exactly) ─────────────
        self._db = db
        self._game_dir = game_dir
        self._app_data_dir = app_data_dir or _resolve_app_data_dir()
        from cdumm.engine.cdmods_paths import get_cdmods_root
        from cdumm.storage.config import Config as _Config
        self._cdmods_dir = (
            get_cdmods_root(
                _Config(db) if db is not None else None, game_dir)
            if game_dir else self._app_data_dir
        )
        self._cdmods_dir.mkdir(parents=True, exist_ok=True)
        self._deltas_dir = self._cdmods_dir / "deltas"
        self._vanilla_dir = self._cdmods_dir / "vanilla"
        self._migrate_from_appdata()
        # Sweep any stale per-import staging dirs from a prior crash.
        # Each mixed-ZIP import creates `deltas/_asi_staging/<uuid>/`.
        # The GUI handler removes the subdir on success, but a worker
        # crash or app kill mid-import leaves it behind forever.
        try:
            asi_staging_root = self._deltas_dir / "_asi_staging"
            if asi_staging_root.is_dir():
                import shutil as _sh
                for sub in asi_staging_root.iterdir():
                    if sub.is_dir():
                        _sh.rmtree(sub, ignore_errors=True)
        except OSError:
            pass
        self._needs_apply = False
        self._applied_state: dict[int, bool] = {}
        self._snapshot_in_progress = False

        # ── Clean stale staging dir from previous crash ───────────────
        if game_dir:
            staging = game_dir / ".cdumm_staging"
            if staging.exists():
                lock_file = _resolve_app_data_dir() / ".running"
                lock_is_stale = True
                if lock_file.exists():
                    try:
                        lock_time = datetime.fromisoformat(
                            lock_file.read_text(encoding="utf-8").strip()
                        )
                        if datetime.now() - lock_time < timedelta(seconds=30):
                            lock_is_stale = False
                    except Exception:
                        pass
                if lock_is_stale:
                    try:
                        import shutil
                        shutil.rmtree(staging, ignore_errors=True)
                        logger.info("Cleaned up stale staging directory")
                    except Exception:
                        pass

        # Clear stale import state from previous session
        from cdumm.engine.import_handler import clear_assigned_dirs
        clear_assigned_dirs()

        # ── Managers ──────────────────────────────────────────────────
        if db:
            self._snapshot = SnapshotManager(db)
            self._mod_manager = ModManager(db, self._deltas_dir)
            self._conflict_detector = ConflictDetector(db)
            self._mod_manager.cleanup_orphaned_deltas()
            from cdumm.engine.activity_log import ActivityLog
            self._activity_log = ActivityLog(db)
        else:
            self._snapshot = None
            self._mod_manager = None
            self._conflict_detector = None
            self._activity_log = None

        # ── Thread dispatcher ─────────────────────────────────────────
        self._dispatcher = _MainThreadDispatcher(self)
        self._active_worker = None
        self._active_progress = None

        # ── Navigation ────────────────────────────────────────────────
        self._init_navigation()

        # ── Theme change signal ──────────────────────────────────────
        from qfluentwidgets.common.config import qconfig
        qconfig.themeChanged.connect(self._on_theme_changed_global)

        # ── System theme listener (Windows) ──────────────────────────
        # qconfig.themeChanged fires when setTheme() is called in-app,
        # but the signal never fires when Windows flips system theme
        # (e.g. user enables dark mode, or wallpaper slideshow triggers
        # a palette change). SystemThemeListener is a thread that
        # watches the system and calls setTheme(AUTO) on change, which
        # cascades into qconfig.themeChanged. Without it, CDUMM's
        # content stays white-on-white after Windows flips, the
        # ZAIAC001 bug.
        try:
            from qfluentwidgets import SystemThemeListener
            self._theme_listener = SystemThemeListener(self)
            self._theme_listener.start()
        except Exception as e:
            logger.warning("SystemThemeListener unavailable: %s", e)
            self._theme_listener = None

        # ── Startup context ───────────────────────────────────────────
        self._startup_context = startup_context or {}

        # ── Crash detection lock file ─────────────────────────────────
        # install_lock writes a .running sentinel containing a timestamp.
        # The returned state dict also carries `was_stale` (True if the
        # sentinel survived from a previous run → crash) and a
        # clean_shutdown flag that closeEvent flips before exit. The
        # atexit hook only unlinks the lock when that flag is set, so
        # crashes (uncaught exceptions, SIGTERM, Windows shutdown) leave
        # the lock in place for the next launch to observe.
        from cdumm.gui.running_lock import (
            install_lock, _cleanup_running_lock, mark_clean_shutdown)
        self._lock_state = install_lock(self._app_data_dir / ".running")
        self._lock_file = self._lock_state["lock_file"]
        crashed_last_time = self._lock_state["was_stale"]
        import atexit as _atexit
        _atexit.register(_cleanup_running_lock, self._lock_state)
        # Belt-and-suspenders: QApplication.aboutToQuit fires on clean
        # exits that bypass main-window closeEvent (tray-icon quit,
        # menu-triggered QApplication.quit()). Without this, those
        # paths would leave the lock in place and the next launch
        # would report a false crash. BMAD A4.
        # NB: deliberately NO local `from PySide6.QtWidgets import
        # QApplication` inside this try. A local import binds QApplication
        # as a function-local name for the WHOLE of __init__, shadowing the
        # module-level import. The later QApplication.instance() call that
        # wires applicationStateChanged would then silently depend on this
        # try block having succeeded -- and had it ever raised, that line
        # would be an UnboundLocalError during window construction: a
        # startup crash, on every platform. Use the module-level import.
        try:
            _app = QApplication.instance()
            if _app is not None:
                _app.aboutToQuit.connect(
                    lambda: mark_clean_shutdown(self._lock_state))
        except Exception as _e_aq:
            logger.debug("aboutToQuit wiring skipped: %s", _e_aq)

        # ── System tray (game-launch hide-to-tray; GitHub #117) ───────
        # DankKnight250 reported launching the game through CDUMM dropped
        # FPS from 60+ to 10-30, but launching through Steam directly
        # kept 60+. Killing CDUMM3.exe from Task Manager restored FPS.
        # Root cause: a minimized PySide6/qfluentwidgets window still
        # paints for DWM's Alt-Tab thumbnail + acrylic compositing, which
        # contends with the game for GPU. showMinimized() does not stop
        # this. Truly hide()-ing the window does. To keep that UX safe,
        # set up a tray icon now so the user can restore CDUMM after the
        # game session without relaunching the exe.
        self._tray_icon: QSystemTrayIcon | None = None
        self._setup_tray_icon()
        # macOS does not automatically re-show a QWidget hidden with hide()
        # when the user clicks the Dock icon. Restore it whenever the app is
        # activated with no visible main window (or a minimized one).
        app = QApplication.instance()
        if IS_MACOS and app is not None:
            app.applicationStateChanged.connect(
                self._on_application_state_changed)

        # ── Deferred startup (after window is visible) ────────────────
        QTimer.singleShot(500, self._deferred_startup)

        _show_pages_at_once(self)

        # ── Page switch: toggle update banner visibility ──────────────
        self.stackedWidget.currentChanged.connect(
            lambda: self._position_update_banner())

        # ── Update check ──────────────────────────────────────────────
        QTimer.singleShot(5000, self._check_for_updates)
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._check_for_updates)
        self._update_timer.start(15 * 60 * 1000)  # 15 minutes

        # ── DB file watcher (external changes from CLI / CDCrashMonitor) ──
        self._db_watcher_paused = True
        self._db_last_mtime = 0.0
        if self._db and self._db.db_path.exists():
            from PySide6.QtCore import QFileSystemWatcher

            watch_paths = [str(self._db.db_path)]
            wal_path = str(self._db.db_path) + "-wal"
            self._db_wal_path = wal_path
            self._db_watcher = QFileSystemWatcher(watch_paths, self)
            self._db_watcher.fileChanged.connect(self._on_db_changed_externally)
            self._db_change_timer = QTimer(self)
            self._db_change_timer.setSingleShot(True)
            self._db_change_timer.timeout.connect(self._on_db_debounced_refresh)

            # Poll timer: check DB + WAL mtime every 2 seconds
            self._db_poll_timer = QTimer(self)
            self._db_poll_timer.timeout.connect(self._poll_db_for_changes)
            self._db_poll_timer.start(2000)

        # ── Crash report offer ────────────────────────────────────────
        if crashed_last_time:
            QTimer.singleShot(1000, self._offer_crash_report)

    # ------------------------------------------------------------------
    # Navigation setup
    # ------------------------------------------------------------------

    def _init_navigation(self) -> None:
        """Build the sidebar: logo, top nav items, bottom nav items."""
        # Logo in sidebar (theme-aware: light + dark variants)
        if getattr(sys, "frozen", False):
            _assets = Path(sys._MEIPASS) / "assets"
        else:
            _assets = Path(__file__).resolve().parents[3] / "assets"
        _logo_light = _assets / "cdumm-logo-light.png"
        _logo_dark = _assets / "cdumm-logo-dark.png"
        _light_str = str(_logo_light) if _logo_light.exists() else ""
        _dark_str = str(_logo_dark) if _logo_dark.exists() else ""

        from qfluentwidgets import isDarkTheme
        logo_widget = CdummLogoWidget(_light_str, _dark_str)
        if isDarkTheme():
            logo_widget.set_theme_variant(True)
        self._logo_widget = logo_widget
        self.navigationInterface.addWidget(
            "logo", logo_widget, lambda: None, NavigationItemPosition.TOP
        )

        # Create pages
        self.paz_mods_page = PazModsPage(self)
        # Without a game folder too: it says so then, as after a drop.
        self.paz_mods_page.file_dropped.connect(self._on_import_dropped)
        from cdumm.elevation import drops_blocked
        if drops_blocked():
            logger.info("Raised by UAC: Windows blocks drops from Explorer")
            self.paz_mods_page.tell_drops_blocked()
        if self._mod_manager and self._conflict_detector and self._db:
            # Load applied state BEFORE set_managers (which triggers refresh/card build)
            self._load_applied_state()
            self.paz_mods_page.set_managers(
                self._mod_manager, self._conflict_detector,
                self._db, self._game_dir)
            self.paz_mods_page._summary_bar.apply_clicked.connect(self._on_apply)
            self.paz_mods_page._summary_bar.revert_clicked.connect(self._on_revert)
            self.paz_mods_page._summary_bar.launch_clicked.connect(self._on_launch_game)
            self.paz_mods_page.uninstall_requested.connect(self._on_uninstall_mod)
            self.paz_mods_page.fetch_requested.connect(
                lambda mod_id: self._on_fetch_old_data([mod_id]))
        self.asi_plugins_page = AsiPluginsPage(self)
        self.asi_plugins_page.file_dropped.connect(self._on_import_dropped)
        self.asi_plugins_page.set_managers(game_dir=self._game_dir, db=self._db)

        self._logo_widget._on_click = lambda: self._open_late_page("about_page")
        # The other pages wait: see __getattr__. The ASI page can't, its
        # refresh installs CDUMM's ASI loader and lists the plugins in the DB.
        self._unbuilt_pages = set(_LATE_PAGES)
        from cdumm.gui.pages_ahead import PagesAhead
        self._pages_ahead = PagesAhead(self)

        # Sidebar: compact by default, hamburger opens MENU overlay (like Fluent Gallery)
        self.navigationInterface.setExpandWidth(220)
        self.navigationInterface.setMinimumExpandWidth(1400)
        # Acrylic disabled, saves ~40 MB (scipy/numpy dependency)
        self.navigationInterface.setAcrylicEnabled(False)
        self.navigationInterface.setReturnButtonVisible(False)

        # Slow down sidebar animation (default 150ms is too fast, HTML mockups used ~350ms)
        panel = self.navigationInterface.panel
        # Every entry fits an open bar at the default window size; in a
        # lower window the handle shows that there are more.
        for col in (panel.topLayout, panel.scrollLayout, panel.bottomLayout):
            col.setSpacing(0)
        panel.scrollArea.scrollDelagate.vScrollBar.setHandleDisplayMode(
            ScrollBarHandleDisplayMode.ALWAYS)
        panel.expandAni.setDuration(350)
        panel.expandAni.setEasingCurve(QEasingCurve.Type.OutCubic)

        # Make acrylic effect more visible in light mode
        # Default light tint is QColor(255,255,255,180), nearly opaque white, barely shows blur
        # Override _updateAcrylicColor since it's called on every paint
        from PySide6.QtGui import QColor as _QColor
        from qfluentwidgets import isDarkTheme as _isDark
        panel = self.navigationInterface.panel
        _orig_update = panel._updateAcrylicColor
        def _custom_acrylic_color():
            if _isDark():
                panel.acrylicBrush.tintColor = _QColor(32, 32, 32, 150)
                panel.acrylicBrush.luminosityColor = _QColor(0, 0, 0, 0)
            else:
                panel.acrylicBrush.tintColor = _QColor(240, 243, 248, 110)
                panel.acrylicBrush.luminosityColor = _QColor(255, 255, 255, 0)
        panel._updateAcrylicColor = _custom_acrylic_color

        # Top navigation, pages
        self.addSubInterface(self.paz_mods_page, FluentIcon.FOLDER, tr("nav.paz_mods"))
        # ASI plugins are a Windows-only mod format (winmm.dll proxy
        # injecting into CrimsonDesert.exe). The tab stays visible on
        # macOS / Linux but the page renders a placeholder explaining
        # why ASI doesn't work on that platform, vanishing UI is more
        # confusing than a clear "not supported" message (PR #64
        # review item #3).
        self.addSubInterface(
            self.asi_plugins_page, FluentIcon.EMBED, tr("nav.asi_mods"))
        self._add_late_page("activity_page", FluentIcon.DATE_TIME, tr("nav.activity"))

        # Separator before tools
        self.navigationInterface.addSeparator()

        # Diagnostic tools, each is a full sub-interface page
        self._add_late_page(
            "verify_state_page", FluentIcon.CHECKBOX, tr("nav.verify_state"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "check_mods_page", FluentIcon.HEART, tr("nav.mods_health"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "find_culprit_page", FluentIcon.FINGERPRINT, tr("nav.find_culprit"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "inspect_mod_page", FluentIcon.ZOOM_IN, tr("nav.inspect_mod"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "fix_everything_page", FluentIcon.BROOM, tr("nav.fix_everything"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "rescan_page", FluentIcon.SYNC, tr("nav.rescan"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "game_data_page", FluentIcon.ZOOM_IN, tr("nav.game_data"),
            position=NavigationItemPosition.SCROLL,
        )
        self._add_late_page(
            "reshade_page", FluentIcon.PALETTE, tr("nav.reshade"),
            position=NavigationItemPosition.SCROLL,
        )

        # Notification bell — a single global widget in the nav rail,
        # sitting just above the bug-report item (no per-page widget).
        from cdumm.gui.notifications import install_bell
        install_bell(self)

        # Bottom navigation
        self._add_late_page(
            "bug_report_page", FluentIcon.FEEDBACK, tr("nav.bug_report"),
            position=NavigationItemPosition.BOTTOM,
        )
        self._add_late_page(
            "settings_page", FluentIcon.SETTING, tr("nav.settings"),
            position=NavigationItemPosition.BOTTOM,
        )
        self._add_late_page(
            "about_page", FluentIcon.INFO, tr("nav.about"),
            position=NavigationItemPosition.BOTTOM,
        )
        look.dress(self)
        self._fit_navigation()

        # ── NexusMods update check (30 min timer + startup) ────────
        # ModUpdateStatus.local_key (mod_update_key(mods.id) or
        # asi_update_key(plugin)) -> ModUpdateStatus. Not keyed by the
        # Nexus page id: one page can host several local mods.
        self._nexus_updates: dict[tuple, object] = {}
        self._nexus_update_timer = QTimer(self)
        self._nexus_update_timer.setInterval(30 * 60 * 1000)  # 30 minutes
        self._nexus_update_timer.timeout.connect(self._run_nexus_update_check)
        self._nexus_update_timer.start()
        # Run first check immediately on startup. Posted to the event
        # loop (0 ms) so it fires after the window's first paint
        # without blocking the constructor.
        QTimer.singleShot(0, self._run_nexus_update_check)

        # Module-level helpers read these attrs via getattr; initialise
        # them up-front so the first cycle doesn't have to special-case
        # "never ran before".
        self._nexus_rate_limited_until = 0
        self._nexus_auth_banner = None
        self._nexus_auth_banner_shown = False

        # ── nxm:// pending URL watcher ────────────────────────────────
        # Another CDUMM process launched with `--nxm <url>` drops the URL
        # into pending_nxm.txt and exits. This timer polls for queued
        # URLs and processes them as if the user had dragged the file.
        self._nxm_poll_timer = QTimer(self)
        self._nxm_poll_timer.timeout.connect(self._process_pending_nxm)
        self._nxm_poll_timer.start(2000)
        # Also drain any URL already queued before this instance started.
        QTimer.singleShot(1500, self._process_pending_nxm)

    # ------------------------------------------------------------------
    # Pages built when they are first opened
    # ------------------------------------------------------------------

    def __getattr__(self, name: str):
        """A page that isn't built yet is built when something reaches for
        it. What only passes over the pages asks _built_page instead."""
        if name in self.__dict__.get("_unbuilt_pages", ()):
            return self._build_page(name)
        raise AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r}")

    def _add_late_page(self, name: str, icon, text: str,
                       position=NavigationItemPosition.TOP) -> None:
        """addSubInterface for a page that isn't built yet."""
        self.navigationInterface.addItem(
            routeKey=_LATE_PAGES[name], icon=icon, text=text,
            onClick=lambda: self._open_late_page(name),
            position=position, tooltip=text)

    def _open_late_page(self, name: str) -> None:
        try:
            page = getattr(self, name)
        except RuntimeError as e:
            # The sidebar has moved on already, the page shown has not.
            self.navigationInterface.setCurrentItem(
                self.stackedWidget.currentWidget().objectName())
            InfoBar.error(
                title=tr("main.error"), content=str(e.__cause__ or e),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            return
        self.switchTo(page)

    def _build_page(self, name: str) -> QWidget:
        self._unbuilt_pages.discard(name)
        parent = self._page_parent()
        there = set(parent.children())
        try:
            getattr(self, f"_make_{name}")()
        except Exception as e:
            # The next click tries again. Not an AttributeError, which
            # getattr(self, name, None) would swallow.
            self.__dict__.pop(name, None)
            for half in set(parent.children()) - there:
                if isinstance(half, QWidget):
                    half.setParent(None)  # findChild must not meet it
                    half.deleteLater()
            self._unbuilt_pages.add(name)
            logger.error("%s could not be built", name, exc_info=True)
            raise RuntimeError(f"{name} could not be built: {e}") from e
        page = self.__dict__[name]
        page.setProperty("isStackedTransparent", False)
        self.stackedWidget.addWidget(page)
        if getattr(self, "_theme_changed", False):
            self._restyle_page(name, page)
        # Labels with a colour of their own set it again on a theme change.
        # Ours has to run after those of this page, or it is overwritten.
        from qfluentwidgets.common.config import qconfig
        qconfig.themeChanged.disconnect(self._on_theme_changed_global)
        qconfig.themeChanged.connect(self._on_theme_changed_global)
        return page

    def _page_parent(self) -> QWidget:
        """A page starts as a child of what it will be put into. Moved there
        once filled, every widget in it would be styled a second time."""
        return self.stackedWidget.view

    def _tool_kwargs(self) -> dict:
        """The managers every tool page gets."""
        return dict(
            db=self._db,
            game_dir=self._game_dir,
            snapshot=self._snapshot,
            mod_manager=self._mod_manager,
            conflict_detector=self._conflict_detector if hasattr(self, '_conflict_detector') else None,
            vanilla_dir=self._vanilla_dir,
            deltas_dir=self._deltas_dir,
            activity_log=self._activity_log if hasattr(self, '_activity_log') else None,
        )

    def _make_activity_page(self) -> None:
        self.activity_page = ActivityPage(self._page_parent())
        if hasattr(self, "_activity_log"):
            self.activity_page.set_managers(
                activity_log=self._activity_log, in_steps=True)

    def _make_settings_page(self) -> None:
        self.settings_page = SettingsPage(self._page_parent())
        if self._db:
            self.settings_page.set_managers(db=self._db, game_dir=self._game_dir)
        self.settings_page.game_dir_changed.connect(self._on_game_dir_changed)
        self.settings_page.cdmods_path_change_requested.connect(
            self._on_cdmods_path_change_requested)
        self.settings_page.profile_manage_requested.connect(self._on_profiles)
        self.settings_page.export_list_requested.connect(self._on_export_list)
        self.settings_page.import_list_requested.connect(self._on_import_list)

    def _make_about_page(self) -> None:
        self.about_page = AboutPage(self._page_parent())
        info = getattr(self, "_pending_update_info", None)
        if info:  # an update found before the page was opened
            self.about_page.set_update_status(
                info.get("tag", "new version"), info.get("url", ""),
                info.get("body", ""), self._way_to_update(info))

    def _make_verify_state_page(self) -> None:
        self.verify_state_page = VerifyStatePage(self._page_parent())
        self.verify_state_page.set_managers(**self._tool_kwargs())

    def _make_check_mods_page(self) -> None:
        self.check_mods_page = CheckModsPage(self._page_parent())
        self.check_mods_page.set_managers(**self._tool_kwargs())

    def _make_find_culprit_page(self) -> None:
        self.find_culprit_page = FindCulpritPage(self._page_parent())
        self.find_culprit_page.set_managers(**self._tool_kwargs())

    def _make_inspect_mod_page(self) -> None:
        self.inspect_mod_page = InspectModPage(self._page_parent())
        self.inspect_mod_page.set_managers(**self._tool_kwargs())

    def _make_fix_everything_page(self) -> None:
        self.fix_everything_page = FixEverythingPage(self._page_parent())
        self.fix_everything_page.set_managers(**self._tool_kwargs())
        self.fix_everything_page.rescan_requested.connect(self._on_refresh_snapshot)

    def _make_rescan_page(self) -> None:
        self.rescan_page = RescanPage(self._page_parent())
        self.rescan_page.set_managers(**self._tool_kwargs())
        self.rescan_page.rescan_requested.connect(self._on_refresh_snapshot)

    def _make_game_data_page(self) -> None:
        self.game_data_page = GameDataPage(self._page_parent())
        self.game_data_page.set_managers(
            **self._tool_kwargs(), app_data_dir=getattr(self, "_app_data_dir", None))
        maker = self.game_data_page.maker
        maker.busy = lambda: (
            tr("main.busy_msg") if self._active_worker else "")
        maker.making.connect(self._on_maker_making)
        maker.mod_made.connect(self._on_maker_mod_made)
        maker.open_mods.connect(
            lambda: self.switchTo(self.paz_mods_page))

    def _make_reshade_page(self) -> None:
        self.reshade_page = ReshadePage(self._page_parent())
        self.reshade_page.set_managers(
            db=self._db, game_dir=self._game_dir, look_now=True)

    def _make_bug_report_page(self) -> None:
        self.bug_report_page = BugReportPage(self._page_parent())
        self.bug_report_page.set_managers(
            db=self._db, game_dir=self._game_dir,
            app_data_dir=self._app_data_dir)

    # ------------------------------------------------------------------
    # NexusMods automatic update check
    # ------------------------------------------------------------------

    def _run_nexus_update_check(self) -> None:
        """Check NexusMods for mod updates in background. Runs automatically."""
        if not self._db:
            return
        # Bug 45: honour the rate-limit back-off. If Nexus returned
        # 429 on a prior cycle and we haven't reached the reset
        # epoch, skip, another check against 429 burns more quota
        # and can't succeed.
        import time as _time
        if _is_nexus_rate_limited(self, now=int(_time.time())):
            logger.debug(
                "NexusMods update check skipped, rate limit active "
                "until %d", int(getattr(self, "_nexus_rate_limited_until", 0)))
            return
        from cdumm.storage.config import Config
        api_key = Config(self._db).get("nexus_api_key")
        if not api_key:
            return  # No API key configured, skip silently

        # Read both PAZ mods and ASI plugins on main thread (SQLite thread safety).
        # Both tables share a single NexusMods update-check pass so the API quota
        # is spent once per cycle. nexus_last_checked_at lets the 1-week feed
        # act as an optimization rather than a blanket gate, see plan 4.2.
        try:
            cursor = self._db.connection.execute(
                "SELECT id, name, version, nexus_mod_id, nexus_last_checked_at, "
                "nexus_real_file_id, drop_name "
                "FROM mods WHERE mod_type = 'paz'")
            # drop_name carries the ORIGINAL Nexus filename; the name
            # matcher falls back to it when the user renamed the mod
            # (Faisal, 2026-06-11).
            mods = [{"id": r[0], "name": r[1], "version": r[2],
                     "nexus_mod_id": r[3],
                     "nexus_last_checked_at": r[4],
                     "nexus_real_file_id": r[5],
                     "drop_name": r[6]}
                    for r in cursor.fetchall()]
            # Bug 43: read the new columns (nexus_real_file_id lets
            # the chain walk find the author-declared successor;
            # nexus_last_checked_at lets the feed-skip optimization
            # apply to ASI plugins too).
            cursor = self._db.connection.execute(
                "SELECT name, version, nexus_mod_id, "
                "nexus_real_file_id, nexus_last_checked_at "
                "FROM asi_plugin_state")
            asi_mods = [{"id": None, "name": r[0], "version": r[1],
                         "nexus_mod_id": r[2],
                         "nexus_real_file_id": r[3] or 0,
                         "nexus_last_checked_at": r[4] or 0}
                        for r in cursor.fetchall()]
        except Exception:
            return

        combined = mods + asi_mods
        if not any(m.get("nexus_mod_id") for m in combined):
            return  # No mods with NexusMods IDs in either table

        import threading
        def _check():
            try:
                from cdumm.engine.nexus_api import (
                    check_mod_updates, NexusAuthError, NexusRateLimited,
                )
                try:
                    updates, checked_ids, now_ts, backfill = check_mod_updates(
                        combined, api_key)
                    # One entry per local row. Keying by u.mod_id (the
                    # Nexus page id) let one mod's status overwrite a
                    # sibling's from the same page: a hidden update, or
                    # a current mod marked outdated with the sibling's
                    # file, which Update then imported over it.
                    self._pending_nexus_updates = {
                        u.local_key: u for u in updates}
                    self._pending_nexus_checked_ids = checked_ids
                    self._pending_nexus_checked_ts = now_ts
                    self._pending_nexus_backfill = backfill
                    self._pending_nexus_auth_error = False
                    self._pending_nexus_rate_limited_at = 0
                except NexusAuthError as e:
                    # Bug #12 fix: distinguish invalid API key from
                    # generic transport failure so the UI can prompt
                    # the user to re-enter instead of silently staying
                    # grey forever.
                    logger.warning("Nexus API key rejected: %s", e)
                    self._pending_nexus_updates = {}
                    self._pending_nexus_checked_ids = []
                    self._pending_nexus_checked_ts = 0
                    self._pending_nexus_backfill = {}
                    self._pending_nexus_auth_error = True
                    self._pending_nexus_rate_limited_at = 0
                except NexusRateLimited as e:
                    # Bug 36: route rate-limit through a dedicated
                    # flag so the GUI can back off until reset_at
                    # instead of spamming 429s on the 30-min timer.
                    logger.warning(
                        "Nexus rate-limited in auto-check, reset_at=%d",
                        getattr(e, "reset_at", 0))
                    self._pending_nexus_updates = {}
                    self._pending_nexus_checked_ids = []
                    self._pending_nexus_checked_ts = 0
                    self._pending_nexus_backfill = {}
                    self._pending_nexus_auth_error = False
                    self._pending_nexus_rate_limited_at = int(
                        getattr(e, "reset_at", 0) or 0)
            except Exception as e:
                logger.warning("NexusMods update check failed: %s", e)
                self._pending_nexus_updates = {}
                self._pending_nexus_checked_ids = []
                self._pending_nexus_checked_ts = 0
                self._pending_nexus_backfill = {}
                self._pending_nexus_auth_error = False
                self._pending_nexus_rate_limited_at = 0
            from PySide6.QtCore import QMetaObject, Qt as _Qt
            QMetaObject.invokeMethod(
                self, "_apply_nexus_update_colors", _Qt.ConnectionType.QueuedConnection)
        threading.Thread(target=_check, daemon=True).start()

    @Slot()
    def _apply_nexus_update_colors(self) -> None:
        """Propagate update results to both PAZ mods page and ASI plugins page."""
        # Bug 45: copy the rate-limit reset epoch from the per-cycle
        # _pending_* slot into persistent _nexus_rate_limited_until.
        # _is_nexus_rate_limited reads the persistent attr before
        # each auto-check fires, so setting it here is what actually
        # makes the back-off effective.
        rl_at = int(
            getattr(self, "_pending_nexus_rate_limited_at", 0) or 0)
        if rl_at:
            self._nexus_rate_limited_until = rl_at
            # InfoBar-level warning at transition into rate-limit
            # state. One-shot guarded by the same rl_at comparison.
            if getattr(self, "_rate_limit_banner_until", 0) != rl_at:
                self._rate_limit_banner_until = rl_at
                try:
                    InfoBar.warning(
                        title="Nexus rate limit reached",
                        content=(
                            "You've used your hourly Nexus API "
                            "quota. CDUMM will pause update checks "
                            "until the limit resets."),
                        duration=-1, position=InfoBarPosition.TOP,
                        parent=self)
                except Exception as _e:
                    logger.debug("rate-limit InfoBar failed: %s", _e)
        else:
            # Successful / non-rate-limited cycle, clear the
            # throttle so the next timer tick isn't suppressed.
            self._nexus_rate_limited_until = 0
        # Bug #12 / #18 fix: surface auth failures to the user, and
        # reset the "already shown" flag on successful cycles so a
        # LATER failure re-shows the banner. The old one-shot gate
        # was sticky forever, a user who fixed their key and then
        # had it fail again never saw a second warning.
        had_auth_error = bool(
            getattr(self, "_pending_nexus_auth_error", False))
        self._pending_nexus_auth_error = False
        shown_previously = bool(
            getattr(self, "_nexus_auth_banner_shown", False))
        show_banner, new_flag = _decide_auth_banner(
            had_auth_error, shown_previously)
        self._nexus_auth_banner_shown = new_flag
        if show_banner:
            try:
                # Bug #32: stash the InfoBar so a later "valid key
                # saved" event can close it instead of waiting 30
                # minutes for the next auto-check confirmation.
                self._nexus_auth_banner = InfoBar.error(
                    title=tr("settings.nexus_auth_rejected_title"),
                    content=tr("settings.nexus_auth_rejected_body"),
                    duration=-1, position=InfoBarPosition.TOP,
                    parent=self)
            except Exception as e:
                logger.debug("auth-rejected InfoBar failed: %s", e)
                self._nexus_auth_banner = None
        # Persist the last-checked timestamps on the GUI thread, the
        # worker hit SQLite's "connection bound to originating thread"
        # constraint. Only row ids that returned a valid file list are
        # in checked_ids; transient failures are NOT persisted so they
        # get retried on the next cycle.
        checked_ids = getattr(self, "_pending_nexus_checked_ids", [])
        now_ts = getattr(self, "_pending_nexus_checked_ts", 0)
        if self._db and checked_ids and now_ts:
            try:
                placeholders = ",".join("?" * len(checked_ids))
                self._db.connection.execute(
                    f"UPDATE mods SET nexus_last_checked_at = ? "
                    f"WHERE id IN ({placeholders})",
                    [now_ts, *checked_ids])
                self._db.connection.commit()
            except Exception as e:
                logger.debug("nexus_last_checked_at persist failed: %s", e)

        # Backfill nexus_real_file_id for rows that got resolved via
        # the name-match path this cycle. Once populated, the next
        # check walks the file_updates chain for these rows instead
        # of guessing by name. Self-correction also routes through
        # this path, when an earlier backfill latched onto the
        # wrong file_id, the engine emits a corrected value here and
        # the helper overwrites the wrong value freely. Engine-level
        # dedup ensures we never queue a same-value rewrite, so the
        # overwrite is safe. Bug from systematic-debugging review
        # 2026-04-26.
        backfill = getattr(self, "_pending_nexus_backfill", {}) or {}
        if self._db and backfill:
            from cdumm.engine.nexus_api import persist_backfill_file_ids
            persisted = persist_backfill_file_ids(
                self._db.connection, backfill)
            if persisted:
                logger.info(
                    "nexus_real_file_id: backfilled %d row(s)",
                    persisted)
        # #194: merge over the previous state instead of replacing it.
        # A cycle only returns entries for mods it actually fetched;
        # feed-skipped mods must keep their known state or red pills
        # vanish 30s after a successful check.
        self._nexus_updates = _merge_nexus_updates(
            getattr(self, "_nexus_updates", {}),
            getattr(self, "_pending_nexus_updates", {}))
        if hasattr(self, 'paz_mods_page'):
            self.paz_mods_page.set_nexus_updates(self._nexus_updates)
        if hasattr(self, 'asi_plugins_page'):
            try:
                self.asi_plugins_page.set_nexus_updates(self._nexus_updates)
            except AttributeError:
                pass  # ASI page may not implement it in older builds
        # ``_nexus_updates`` now carries both outdated and confirmed-
        # current entries (three-state pill support). Split the counts
        # in the log so it's clear how many are actually actionable.
        from cdumm.engine.nexus_api import filter_outdated
        outdated_ct = len(filter_outdated(self._nexus_updates.values()))
        logger.info(
            "NexusMods update check: %d outdated, %d confirmed current",
            outdated_ct, len(self._nexus_updates) - outdated_ct)

    # ------------------------------------------------------------------
    # Runtime retranslation
    # ------------------------------------------------------------------

    def _fit_navigation(self) -> None:
        """Make the open sidebar as wide as its longest label needs."""
        panel = self.navigationInterface.panel
        widgets = [item.widget for item in panel.items.values()]
        fit_navigation(panel, widgets)

    def _retranslate_ui(self) -> None:
        """Update all visible text after a language change."""
        # Window title
        self.setWindowTitle(tr("app.name_short") + " v" + __version__)

        # Navigation items, update text via the navigation interface panel
        _nav_texts = {
            "ModsPage": tr("nav.paz_mods"),
            "AsiPluginsPage": tr("nav.asi_mods"),
            "ActivityPage": tr("nav.activity"),
            "VerifyStatePage": tr("nav.verify_state"),
            "CheckModsPage": tr("nav.mods_health"),
            "FindCulpritPage": tr("nav.find_culprit"),
            "InspectModPage": tr("nav.inspect_mod"),
            "FixEverythingPage": tr("nav.fix_everything"),
            "RescanPage": tr("nav.rescan"),
            "GameDataPage": tr("nav.game_data"),
            "reshade_page": tr("nav.reshade"),
            "BugReportPage": tr("nav.bug_report"),
            "SettingsPage": tr("nav.settings"),
            "AboutPage": tr("nav.about"),
        }
        panel = self.navigationInterface.panel
        for route_key, text in _nav_texts.items():
            try:
                item = panel.widget(route_key)
                if item and hasattr(item, 'setText'):
                    item.setText(text)
                    logger.info("Retranslated nav '%s' -> '%s'", route_key, text)
            except Exception as e:
                logger.warning("Failed to retranslate nav '%s': %s", route_key, e)
        self._fit_navigation()

        # Retranslate each page that supports it
        for name in ('paz_mods_page', 'asi_plugins_page', *_LATE_PAGES):
            page = _built_page(self, name)
            if hasattr(page, 'retranslate_ui'):
                page.retranslate_ui()

    # ------------------------------------------------------------------
    # Migration helper (one-time move of vanilla/deltas to CDMods)
    # ------------------------------------------------------------------

    def _migrate_from_appdata(self) -> None:
        """One-time migration: move vanilla/deltas from old AppData to CDMods on game drive.

        Only runs on Windows, the old per-user-AppData layout never
        existed on macOS or Linux so there's nothing to migrate.
        """
        if not IS_WINDOWS:
            return
        import shutil

        old_appdata = Path.home() / "AppData" / "Local" / "cdmm"
        migrated_deltas_from: list[str] = []

        for appdata in [old_appdata, self._app_data_dir]:
            for sub in ("vanilla", "deltas"):
                old_dir = appdata / sub
                new_dir = self._vanilla_dir if sub == "vanilla" else self._deltas_dir
                if old_dir.exists() and not new_dir.exists() and old_dir != new_dir:
                    try:
                        shutil.move(str(old_dir), str(new_dir))
                        logger.info("Migrated %s -> %s", old_dir, new_dir)
                        if sub == "deltas":
                            migrated_deltas_from.append(str(old_dir))
                    except Exception as e:
                        logger.warning(
                            "Migration failed for %s: %s (will copy instead)",
                            old_dir, e,
                        )
                        try:
                            shutil.copytree(str(old_dir), str(new_dir))
                            shutil.rmtree(old_dir, ignore_errors=True)
                            if sub == "deltas":
                                migrated_deltas_from.append(str(old_dir))
                        except Exception as e2:
                            logger.error("Copy fallback also failed: %s", e2)

        # Update delta_path references in the database
        if migrated_deltas_from and self._db:
            for old_path in migrated_deltas_from:
                new_path = str(self._deltas_dir)
                try:
                    count = self._db.connection.execute(
                        "UPDATE mod_deltas SET delta_path = REPLACE(delta_path, ?, ?)",
                        (old_path, new_path),
                    ).rowcount
                    self._db.connection.commit()
                    logger.info(
                        "Updated %d delta paths: %s -> %s", count, old_path, new_path
                    )
                except Exception as e:
                    logger.error("Failed to update delta paths in DB: %s", e)

    # ------------------------------------------------------------------
    # Deferred startup
    # ------------------------------------------------------------------

    def _deferred_startup(self) -> None:
        """Run after window is visible. Heavy checks happen here."""
        # Sweep leftover import-extraction folders (GitHub #371: crashed
        # or force-killed imports leave the extracted archive under
        # CDMods/_import_staging/ and users accumulated 25+ GB). Safe
        # here: the single-instance .gui_lock is held, so no import is
        # in flight.
        if self._game_dir:
            try:
                from cdumm.engine.import_handler import cleanup_import_staging
                cleanup_import_staging(self._game_dir)
            except Exception as e:
                logger.warning("Import-staging cleanup failed (non-fatal): %s", e)
        # Retroactive configurable-mod scan: covers imports that predate the
        # configurable-detection logic. Cheap for mods whose source_path is
        # already a directory; rescues old ZIP-backed entries by extracting
        # to CDMods/sources/<mod_id>/ the first time they are encountered.
        if self._db and self._cdmods_dir:
            try:
                from cdumm.engine.configurable_scanner import scan_configurable_mods
                stats = scan_configurable_mods(
                    self._db, self._cdmods_dir / "sources")
                if stats["flagged_a"] or stats["flagged_b"] or stats["rescued"]:
                    self._refresh_all()
            except Exception as e:
                logger.warning("Configurable scan failed (non-fatal): %s", e)

        if self._game_dir and self._db:
            if self._check_one_time_reset():
                return
            if self._check_game_updated():
                return
            self._check_duplicate_mods()

        if self._game_dir and self._snapshot and not self._snapshot.has_snapshot():
            from qfluentwidgets import (
                MessageBoxBase, SubtitleLabel, BodyLabel, CaptionLabel,
                CardWidget, StrongBodyLabel,
            )
            from PySide6.QtGui import QFont
            from PySide6.QtWidgets import QVBoxLayout

            class _ScanDialog(MessageBoxBase):
                def __init__(self, parent):
                    super().__init__(parent)
                    self.widget.setMinimumWidth(520)

                    title = SubtitleLabel(tr("main.scan_needed"))
                    tf = title.font()
                    tf.setPixelSize(22)
                    tf.setWeight(QFont.Weight.Bold)
                    title.setFont(tf)
                    self.viewLayout.addWidget(title)
                    self.viewLayout.addSpacing(8)

                    desc = BodyLabel(
                        "Before using the mod manager, your game files need to be scanned "
                        "to create a clean baseline.")
                    df = desc.font()
                    df.setPixelSize(14)
                    desc.setFont(df)
                    desc.setWordWrap(True)
                    self.viewLayout.addWidget(desc)
                    self.viewLayout.addSpacing(12)

                    # Steps card
                    card = CardWidget(self)
                    card_layout = QVBoxLayout(card)
                    card_layout.setContentsMargins(24, 20, 24, 20)
                    card_layout.setSpacing(14)

                    steps_title = StrongBodyLabel(tr("main.verify_recommended"))
                    stf = steps_title.font()
                    stf.setPixelSize(14)
                    stf.setWeight(QFont.Weight.Bold)
                    steps_title.setFont(stf)
                    card_layout.addWidget(steps_title)

                    steps = [
                        ("1", "Open Steam"),
                        ("2", "Right-click Crimson Desert"),
                        ("3", "Properties  >  Installed Files"),
                        ("4", "Verify integrity of game files"),
                    ]
                    for num, text in steps:
                        step = BodyLabel(f"  {num}.  {text}")
                        sf = step.font()
                        sf.setPixelSize(14)
                        step.setFont(sf)
                        card_layout.addWidget(step)

                    self.viewLayout.addWidget(card)
                    self.viewLayout.addSpacing(12)

                    hint = CaptionLabel(tr("main.verify_hint"))
                    hf = hint.font()
                    hf.setPixelSize(13)
                    hint.setFont(hf)
                    self.viewLayout.addWidget(hint)

                    self.yesButton.setText(tr("main.scan_now"))
                    self.cancelButton.setText(tr("main.later"))

            box = _ScanDialog(self)
            if box.exec():
                self._on_refresh_snapshot(skip_verify_prompt=True)
            return

        self._check_stale_appdata()
        self._check_program_files_warning()
        self._check_missing_sources()
        self._check_bad_standalone_imports()
        self._check_show_update_notes()

        # Check if main.py detected a game update during splash
        if self._startup_context.get("game_updated"):
            self._check_game_updated()
        elif self._game_dir and self._snapshot and self._snapshot.has_snapshot():
            try:
                from cdumm.engine.version_detector import detect_game_version
                from cdumm.storage.config import Config

                config = Config(self._db)
                current_fp = detect_game_version(self._game_dir)
                stored_fp = config.get("game_version_fingerprint")
                if current_fp and stored_fp and current_fp != stored_fp:
                    # v3.2: unified Recovery Flow trigger (Codex
                    # review finding 10). Both startup paths surface
                    # the same Recovery button instead of two
                    # different MessageBoxes.
                    self._offer_recovery_flow(
                        title="Game files changed, recovery available",
                        body=(
                            "Your game files have changed since the "
                            "last snapshot (likely a Steam patch or "
                            "Verify Integrity). Click Start Recovery "
                            "to run the full recovery flow."))
            except Exception:
                pass

        # Silent startup health check
        self._startup_health_check()

        # Unpause DB watcher now that startup writes are done
        QTimer.singleShot(2000, self._unpause_db_watcher)

    # ------------------------------------------------------------------
    # Startup health check
    # ------------------------------------------------------------------

    def _startup_health_check(self) -> None:
        """Fast silent check for dirty game state on startup."""
        try:
            if not self._db or not self._game_dir or not self._snapshot:
                return
            if not self._snapshot.has_snapshot():
                return

            enabled = self._db.connection.execute(
                "SELECT COUNT(*) FROM mods WHERE enabled = 1"
            ).fetchone()[0]
            if enabled > 0:
                return

            papgt_path = self._game_dir / "meta" / "0.papgt"
            if not papgt_path.exists():
                return
            # On 2.04 CDUMM never writes the game's archives, and this
            # auto-fix would put a pre-2.04 PAPGT backup back (#458).
            from cdumm.archive.papgt_manager import game_uses_signed_index
            if game_uses_signed_index(self._game_dir):
                return
            snap = self._db.connection.execute(
                "SELECT file_size FROM snapshots WHERE file_path = 'meta/0.papgt'"
            ).fetchone()
            if not snap:
                return
            actual_size = papgt_path.stat().st_size
            # Steam language packs live in the optional 0036-0040
            # slots and are not in an older snapshot; they are not
            # orphans and must never be deleted here (Nexus, Dante1963).
            from cdumm.archive.papgt_manager import language_pack_dirs
            _lang_dirs = language_pack_dirs(self._game_dir, self._vanilla_dir)
            if actual_size == snap[0]:
                has_orphans = False
                for d in self._game_dir.iterdir():
                    if (
                        d.is_dir()
                        and d.name.isdigit()
                        and len(d.name) == 4
                        and int(d.name) >= 36
                        and d.name not in _lang_dirs
                    ):
                        orphan_check = self._db.connection.execute(
                            "SELECT COUNT(*) FROM snapshots WHERE file_path LIKE ?",
                            (d.name + "/%",),
                        ).fetchone()[0]
                        if orphan_check == 0:
                            has_orphans = True
                            break
                if not has_orphans:
                    return

            logger.info("Startup health check: game files dirty, auto-fixing")
            import shutil

            for d in sorted(self._game_dir.iterdir()):
                if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
                    continue
                if int(d.name) < 36 or d.name in _lang_dirs:
                    continue
                orphan_check = self._db.connection.execute(
                    "SELECT COUNT(*) FROM snapshots WHERE file_path LIKE ?",
                    (d.name + "/%",),
                ).fetchone()[0]
                if orphan_check == 0:
                    shutil.rmtree(d, ignore_errors=True)
                    logger.info("Health check: removed orphan directory %s", d.name)

            vanilla_papgt = self._vanilla_dir / "meta" / "0.papgt"
            if vanilla_papgt.exists() and snap:
                if vanilla_papgt.stat().st_size == snap[0]:
                    shutil.copy2(vanilla_papgt, papgt_path)
                    logger.info("Health check: restored vanilla PAPGT")

            self._log_activity("health", tr("activity.msg_auto_fixed_dirty"))
        except Exception as e:
            logger.debug("Startup health check failed: %s", e)

        try:
            self._clean_contaminated_deltas()
        except Exception as e:
            logger.debug("Contaminated delta cleanup failed: %s", e)

    def _clean_contaminated_deltas(self) -> None:
        """Remove ENTR deltas incorrectly attributed to a mod (pre-v2.1.6 bug)."""
        if not self._db:
            return
        rows = self._db.connection.execute(
            "SELECT entry_path, COUNT(DISTINCT mod_id) AS cnt "
            "FROM mod_deltas WHERE delta_type = 'ENTR' "
            "GROUP BY entry_path HAVING cnt > 1"
        ).fetchall()
        if not rows:
            return
        for entry_path, _ in rows:
            mods = self._db.connection.execute(
                "SELECT mod_id, COUNT(*) AS total FROM mod_deltas "
                "WHERE delta_type = 'ENTR' AND mod_id IN "
                "(SELECT mod_id FROM mod_deltas WHERE entry_path = ?) "
                "GROUP BY mod_id ORDER BY total ASC",
                (entry_path,),
            ).fetchall()
            if len(mods) < 2:
                continue
            legit_mod = mods[0][0]
            for mod_id, _ in mods[1:]:
                self._db.connection.execute(
                    "DELETE FROM mod_deltas WHERE mod_id = ? AND entry_path = ?",
                    (mod_id, entry_path),
                )
        self._db.connection.commit()

    # ------------------------------------------------------------------
    # Update check
    # ------------------------------------------------------------------

    def _check_for_updates(self) -> None:
        # Defensive: the QThread C++ object can be destroyed by Qt
        # (e.g. parent widget teardown) before our cleanup lambda
        # resets self._update_thread to None. The Python wrapper
        # then holds a stale reference and isRunning() raises
        # RuntimeError 'Internal C++ object already deleted'.
        # Bug from priston201 issue #47 (2026-04-25). Treat the
        # exception as 'thread is dead, ok to start a new one'.
        existing = getattr(self, "_update_thread", None)
        if existing is not None:
            try:
                still_running = existing.isRunning()
            except RuntimeError:
                still_running = False
                self._update_thread = None
            if still_running:
                return
        from cdumm import __version__
        from cdumm.engine.update_checker import UpdateCheckWorker

        logger.info("Checking for updates (current: v%s)", __version__)
        worker = UpdateCheckWorker(__version__)
        thread = QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self._update_found = False
        worker.update_available.connect(self._on_update_available)
        worker.finished.connect(self._on_update_check_done)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: setattr(self, "_update_thread", None))
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_check_done(self) -> None:
        if not self._update_found:
            logger.info("No updates available")

    def _on_update_available(self, info: dict) -> None:
        self._update_found = True
        self._pending_update_info = info
        tag = info.get("tag", "new version")
        url = info.get("url", "")
        logger.info("Update available: %s", tag)

        # Honour the user's per-version dismissal, if they previously
        # closed the banner for this exact tag we skip the banner this
        # launch. A NEWER tag clears the skip and shows fresh. Without
        # this, users who dismissed the banner kept getting it back on
        # every relaunch (DeathZxZ on Nexus reported it blocked the
        # button text at the top of the window with no way to close).
        try:
            from cdumm.storage.config import Config
            dismissed = (Config(self._db).get("update_banner_dismissed_for")
                         if self._db else None)
        except Exception as e:
            logger.debug("dismissal check failed: %s", e)
            dismissed = None
        if dismissed != tag:
            # 1. Show persistent update banner on all pages (except about)
            self._show_update_banner(tag, url)

        # 2. Add badge to About nav item in sidebar (always, it's small)
        try:
            self.navigationInterface.widget("AboutPage").setShowBadge(True)
        except Exception:
            pass

        # 3. Update the About page with update info (always)
        about = _built_page(self, 'about_page')
        if about is not None:
            about.set_update_status(tag, url, info.get("body", ""),
                                    self._way_to_update(info))

    def _way_to_update(self, info: dict):
        """What a click on the update does here, and what its button says.
        None where only the release page can help (Linux)."""
        from cdumm.engine import self_update
        from cdumm.engine.update_checker import asset_for_current_platform
        tag, url = info.get("tag", ""), info.get("url", "")
        asset = asset_for_current_platform(tag)
        if not asset:
            return None
        return (tr("update.now") if self_update.possible()
                else tr("main.download"),
                lambda: self._start_direct_update_download(tag, asset, url))

    def _on_update_ready(self) -> None:
        """The new version is next to this program. Close, and ``main``
        puts it in place and starts it. Closing ends a running job, so that
        waits until there is none."""
        busy = self._busy_for_update()
        logger.info("Update is ready%s", ", waiting to install it"
                    if busy else "")
        InfoBar.success(
            tr("update.ready_title"),
            tr("update.ready_busy" if busy else "update.ready_body"),
            duration=-1, position=InfoBarPosition.TOP, parent=self)
        self._update_ready_timer = QTimer(self)
        self._update_ready_timer.setInterval(1500)
        self._update_ready_timer.timeout.connect(self._install_when_idle)
        self._update_ready_timer.start()

    def _busy_for_update(self) -> bool:
        import threading

        from PySide6.QtCore import QProcess

        from cdumm.gui.pages.mod_maker_widgets import Pictures
        listener = getattr(self, "_theme_listener", None)
        came = getattr(self, "_nxm_completion_queue", None)
        culprit = _built_page(self, "find_culprit_page")
        return (self._update_all_busy()
                or getattr(self, "_update_all_active", False)
                # several at once share one banner
                or (came is not None and not came.empty())
                or any(t.name == "cdumm-nxm" for t in threading.enumerate())
                or getattr(getattr(self, "_recovery_flow", None),
                           "running", False)
                # also between two rounds, while the game is tried
                or getattr(culprit, "_bisect_worker", None) is not None
                # Fix Everything, the checks, a game index, an upload. Not
                # the two threads that run as long as CDUMM does.
                or any(p.state() != QProcess.ProcessState.NotRunning
                       for p in self.findChildren(QProcess))
                or any(t.isRunning() for t in self.findChildren(QThread)
                       if t is not listener and not isinstance(t, Pictures))
                # a question that is open, or hidden while the game runs
                or QApplication.activeModalWidget() is not None
                or not self.isVisible())

    def _install_when_idle(self) -> None:
        # Twice in a row: between two steps of one job nothing runs for a
        # moment, as when a script of a mod is started after its question.
        self._idle_checks = 0 if self._busy_for_update() else \
            getattr(self, "_idle_checks", 0) + 1
        if self._idle_checks < 2:
            return
        self._update_ready_timer.stop()
        #: read by main() once the event loop has ended
        self.install_update = True
        self.close()
        # On macOS closing the window alone doesn't end the loop while
        # another window is open, see closeEvent.
        QTimer.singleShot(0, QApplication.quit)

    def _on_dismiss_update_banner(self) -> None:
        """Hide the update banner this session AND remember which tag
        the user dismissed so it doesn't reappear next launch, but a
        newer tag will show fresh. The About-page badge stays so the
        user can still find the update if they want it later."""
        tag = getattr(self, "_update_banner_tag", None)
        try:
            from cdumm.storage.config import Config
            if self._db and tag:
                Config(self._db).set("update_banner_dismissed_for", tag)
        except Exception as e:
            logger.debug("dismissal save failed: %s", e)
        if hasattr(self, "_update_banner") and self._update_banner:
            self._update_banner.deleteLater()
            self._update_banner = None

    def _start_direct_update_download(self, tag: str, asset: str,
                                      release_url: str) -> None:
        """Download the update with a progress toast and install it: the
        new version takes this program's place and CDUMM restarts.

        Where that isn't possible (from source, no write access to the
        program's folder) the release asset goes to the user's Downloads
        folder, which is then opened so the user can replace the old exe /
        mount the dmg.

        Falls back to opening ``release_url`` (the GitHub release page)
        if the request fails for any reason, same as the legacy
        behaviour, just with a Toast explaining what happened.
        """
        import threading
        from pathlib import Path
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from cdumm.engine import self_update
        from cdumm.engine.update_checker import (
            UpdateDownloadWorker, _release_asset_url)

        if getattr(self, "_update_ready_timer", None) is not None:
            return  # it is here and waits for a running job

        # Refuse to start a second download if one's already running , 
        # avoids spawning duplicate workers when the user hammers the
        # banner button (each click would write to the same file).
        existing = getattr(self, "_update_dl_thread", None)
        if existing is not None and existing.is_alive():
            return

        in_place = self_update.possible()
        downloads = Path.home() / "Downloads"
        try:
            downloads.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning("Couldn't create Downloads folder: %s", e)
            if not in_place:
                QDesktopServices.openUrl(QUrl(release_url))
                return
        dest = downloads / asset
        url = _release_asset_url(tag, asset)

        # StateToolTip is the qfluentwidgets equivalent of a
        # progress-bar-as-toast. We update the title with the percentage
        # as bytes stream in, then close it on done/failed.
        try:
            tip = StateToolTip(
                tr("update.downloading_title"),
                tr("update.getting_body" if in_place
                   else "update.downloading_body", asset=asset),
                self)
            # in the look not over the buttons
            tip.move(self.width() - tip.width() - 24,
                     124 if look.on() else 60)
            tip.show()
        except Exception as e:
            logger.debug("StateToolTip setup failed: %s", e)
            tip = None

        worker = UpdateDownloadWorker(
            url, str(dest), (tag, asset) if in_place else None)
        # Not a QThread: Qt ends the whole process with an error when one is
        # destroyed while it still runs, and a stalled download can't react
        # when CDUMM is closed.
        thread = threading.Thread(
            target=worker.run, daemon=True, name="cdumm-update")

        def _on_progress(received: int, total: int) -> None:
            if tip is None:
                return
            try:
                if total > 0:
                    pct = int(received * 100 / total)
                    tip.setContent(
                        tr("update.downloading_progress",
                           pct=pct, asset=asset))
                else:
                    mb = received / (1024 * 1024)
                    tip.setContent(
                        tr("update.downloading_unknown",
                           mb=f"{mb:.1f}", asset=asset))
            except Exception:
                pass

        def _on_done(path: str) -> None:
            # Faisal 2026-05-12 GitHub #108 (jscouron) and #109
            # (Dragoon853): three users reported CDUMM crashing or
            # freezing the moment the in-app update download reached
            # 100%. The v3.3.4 try/except wrapping fixed the crash
            # path, but jscouron and ZapZockt reported a fresh hang
            # on v3.3.6 ("not responding forever" after download
            # completes). The likely culprit is the file-manager
            # reveal subprocess somehow blocking the GUI thread.
            # Defer it to a QTimer.singleShot(50, ...) so the
            # InfoBar.success paints first and any subprocess
            # weirdness can't wedge the post-download return.
            logger.info("Update download complete: %s", path)
            if tip is not None:
                try:
                    tip.setState(True)
                except Exception as e:
                    logger.debug("StateToolTip setState failed: %s", e)
                try:
                    tip.close()
                except Exception as e:
                    logger.debug("StateToolTip close failed: %s", e)
            if not path:  # next to this program, not in Downloads
                self._on_update_ready()
                return
            try:
                InfoBar.success(
                    tr("update.downloaded_title"),
                    tr("update.downloaded_body", path=path),
                    duration=8000, position=InfoBarPosition.TOP, parent=self)
            except Exception as e:
                logger.debug("downloaded InfoBar failed: %s", e)

            def _deferred_reveal() -> None:
                logger.info(
                    "Deferred reveal-in-file-manager firing for: %s",
                    path)
                try:
                    self._reveal_in_file_manager(path)
                except Exception as e:
                    logger.warning(
                        "Reveal-in-file-manager raised after update "
                        "download finished (file %r is still saved): %s",
                        path, e)
                logger.info("Deferred reveal-in-file-manager returned")
            try:
                QTimer.singleShot(50, _deferred_reveal)
            except Exception as e:
                logger.warning(
                    "QTimer.singleShot for reveal failed, calling "
                    "synchronously: %s", e)
                _deferred_reveal()

        def _on_failed(reason: str) -> None:
            if tip is not None:
                try:
                    tip.setState(True)
                    tip.close()
                except Exception:
                    pass
            try:
                InfoBar.warning(
                    tr("update.download_failed_title"),
                    tr("update.download_failed_body"),
                    duration=8000, position=InfoBarPosition.TOP, parent=self)
            except Exception as e:
                logger.debug("download-failed InfoBar failed: %s", e)
            QDesktopServices.openUrl(QUrl(release_url))

        # #170 (Elec0 / jikulopo / devCKVargas / AwfulLon): the v3.3.15
        # attempt at this added Qt.QueuedConnection on the same three
        # connect calls. That was the right diagnosis (slot must run on
        # main thread for InfoBar.success to parent without crashing)
        # but the wrong mechanism, jikulopo's instrumented run on
        # 2026-05-31 proved the slot STILL ran on the worker thread
        # after the v3.3.15 build. Verified empirically: PySide6 6.x
        # QueuedConnection to a free Python callable routes the call to
        # the SENDER's thread, not main, because there is no QObject
        # receiver to anchor the queue. _UpdateDLDispatcher is a small
        # QObject parented to ``self`` so it lives on main, and Qt sees
        # its bound methods as receivers with main-thread affinity.
        dispatch = _UpdateDLDispatcher(self, _on_progress, _on_done, _on_failed)
        worker.progress.connect(dispatch.progress, Qt.ConnectionType.QueuedConnection)
        worker.done.connect(dispatch.done, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(dispatch.failed, Qt.ConnectionType.QueuedConnection)
        self._update_dl_dispatch = dispatch
        self._update_dl_thread = thread
        self._update_dl_worker = worker
        thread.start()

    def _reveal_in_file_manager(self, path: str) -> None:
        """Open the OS file manager at ``path``'s parent folder.

        Previously CDUMM ran ``explorer.exe /select,<path>`` on Windows
        and ``open -R <path>`` on macOS to also highlight the downloaded
        file. The reveal-the-file UX was nice but the subprocess spawn
        was the only direct interaction the post-download flow had with
        OS-level shell extensions and antivirus tooling, and several
        users reported the GUI freezing right around this stage
        (GitHub #108, #142, #151, #158, #160). DETACHED_PROCESS plus
        stdio=DEVNULL plus close_fds was already in place; the spawn
        was as decoupled as Windows lets it be, and it still wedged on
        some machines.

        Switching to QDesktopServices.openUrl removes the subprocess
        entirely. Qt asks the OS shell to open the folder using whatever
        native call the shell exposes, with no inherited handles from
        CDUMM and no shared event-loop context. The user loses the
        "file highlighted in Explorer" nicety, but the file is the only
        ``CDUMM3.exe`` (or the only ``CDUMM-*-macos-arm64.dmg``) in
        Downloads, so it stands out fine. This is the defensive cleanup
        the freeze cluster was waiting for; it is not a confirmed fix
        because the cluster cannot be reproduced locally, but it removes
        the one component of the post-download flow that involved
        external processes.
        """
        from pathlib import Path
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        p = Path(path)
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))
        except Exception as e:
            logger.debug(
                "reveal-in-file-manager (QDesktopServices) failed: %s",
                e)
            # Last-resort fallback for environments where Qt's URL
            # opener fails (unusual). open_path is a thin wrapper that
            # does the same shell call without Qt involvement.
            try:
                open_path(str(p.parent))
            except Exception as e2:
                logger.debug(
                    "fallback open_path(parent) failed: %s", e2)

    def _show_update_banner(self, tag: str, url: str) -> None:
        """Show a persistent update banner at the top of the window."""
        from PySide6.QtWidgets import QHBoxLayout, QWidget
        from PySide6.QtGui import QFont, QDesktopServices
        from PySide6.QtCore import QUrl
        from qfluentwidgets import (BodyLabel, PushButton, TransparentToolButton,
                                    HyperlinkButton, FluentIcon)

        if hasattr(self, '_update_banner') and self._update_banner:
            self._update_banner.deleteLater()

        banner = QWidget(self)
        banner.setObjectName("updateBanner")
        banner.setFixedHeight(36)

        layout = QHBoxLayout(banner)
        layout.setContentsMargins(16, 0, 8, 0)
        layout.setSpacing(12)

        label = BodyLabel(f"CDUMM {tag} is available", banner)
        lf = label.font()
        lf.setPixelSize(13)
        lf.setWeight(QFont.Weight.DemiBold)
        label.setFont(lf)
        layout.addWidget(label)
        layout.addStretch()

        # Primary button. On Windows / macOS we resolve the release asset
        # (CDUMM3.exe / CDUMM-<v>-macos-arm64.dmg) and install it in this
        # program's place, or save it to the user's Downloads folder when
        # that isn't possible. scottykyzer on Nexus reported
        # being dropped on the GitHub releases page and getting confused
        # by .dmg + source-zip clutter, non-developer users can't
        # always find the right file. On unsupported platforms (Linux),
        # fall back to opening the GitHub release page (legacy behaviour).
        way = self._way_to_update({"tag": tag, "url": url})

        btn = PushButton(way[0] if way else tr("main.download"), banner)
        bf = btn.font()
        bf.setPixelSize(12)
        btn.setFont(bf)
        btn.setFixedHeight(26)
        if way:
            btn.clicked.connect(lambda: way[1]())
        else:
            btn.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(url)))
        layout.addWidget(btn)

        # Secondary "Release notes" link, keeps the GitHub page one
        # click away for users who do want the changelog / source
        # tarball / older builds. HyperlinkButton renders as plain
        # underlined text, so it doesn't compete visually with the
        # primary Download button.
        if url:
            notes_btn = HyperlinkButton(url, tr("main.release_notes"), banner)
            nf = notes_btn.font()
            nf.setPixelSize(12)
            notes_btn.setFont(nf)
            notes_btn.setFixedHeight(26)
            layout.addWidget(notes_btn)

        # Close (X) button, dismisses the banner this session AND
        # remembers the tag so it won't reappear next launch (until
        # a newer tag arrives). Fixes DeathZxZ's "non-closable" report.
        close_btn = TransparentToolButton(FluentIcon.CLOSE, banner)
        close_btn.setFixedSize(26, 26)
        close_btn.setToolTip(tr("main.dismiss_update_banner"))
        close_btn.clicked.connect(self._on_dismiss_update_banner)
        layout.addWidget(close_btn)

        # Store for theme updates and page switching
        self._update_banner = banner
        self._update_banner_tag = tag
        self._update_banner_url = url
        self._apply_update_banner_style()

        # Position it below the title bar
        banner.setParent(self)
        self._position_update_banner()
        banner.show()
        banner.raise_()

    def _apply_update_banner_style(self) -> None:
        """Apply theme-aware style to the update banner."""
        if not hasattr(self, '_update_banner') or not self._update_banner:
            return
        from qfluentwidgets import isDarkTheme
        if isDarkTheme():
            self._update_banner.setStyleSheet(
                "#updateBanner { background: #1A3A5C; border-bottom: 1px solid #2878D0; }")
        else:
            self._update_banner.setStyleSheet(
                "#updateBanner { background: #E8F0FE; border-bottom: 1px solid #2878D0; }")

    def _position_update_banner(self) -> None:
        """Position the update banner below the title bar."""
        if not hasattr(self, '_update_banner') or not self._update_banner:
            return
        # Hide on About page
        current = self.stackedWidget.currentWidget() if hasattr(self, 'stackedWidget') else None
        if current is not None and current is _built_page(self, 'about_page'):
            self._update_banner.hide()
        else:
            self._update_banner.show()
        self._update_banner.setGeometry(0, self.titleBar.height(),
                                         self.width(), 36)

    # ------------------------------------------------------------------
    # DB watcher helpers
    # ------------------------------------------------------------------

    def _get_db_mtime(self) -> float:
        """Get the latest mtime of the DB file and its WAL."""
        import os

        mtime = 0.0
        db_path = str(self._db.db_path)
        if os.path.exists(db_path):
            mtime = max(mtime, os.path.getmtime(db_path))
        wal_path = getattr(self, "_db_wal_path", "")
        if wal_path and os.path.exists(wal_path):
            mtime = max(mtime, os.path.getmtime(wal_path))
        return mtime

    def _stamp_db_mtime(self) -> None:
        """Record current DB mtime so poll ignores our own writes."""
        try:
            self._db_last_mtime = self._get_db_mtime()
        except Exception:
            pass

    def _poll_db_for_changes(self) -> None:
        """Poll DB + WAL file mtimes to detect external writes."""
        if self._db_watcher_paused or not self._db:
            return
        try:
            mtime = self._get_db_mtime()
            if mtime > self._db_last_mtime and self._db_last_mtime > 0:
                self._db_last_mtime = mtime
                self._db_change_timer.start(500)
            elif self._db_last_mtime == 0:
                self._db_last_mtime = mtime
        except Exception:
            pass

    @Slot(str)
    def _on_db_changed_externally(self, path: str) -> None:
        """Called when the database file is modified by an external process."""
        if self._db_watcher_paused:
            return
        self._db_change_timer.start(500)
        if hasattr(self, "_db_watcher") and path not in self._db_watcher.files():
            self._db_watcher.addPath(path)

    def _on_db_debounced_refresh(self) -> None:
        """Refresh UI after external DB change (debounced).
        Skip if a worker is active, it's our own writes, not external.
        """
        if self._active_worker:
            return
        if self._db_watcher_paused:
            return
        logger.info("Database changed externally -- refreshing UI")
        self._sync_db()
        self._db_watcher_paused = True
        self._refresh_all()
        QTimer.singleShot(3000, self._unpause_db_watcher)

    def _unpause_db_watcher(self) -> None:
        self._stamp_db_mtime()
        self._db_watcher_paused = False

    def _sync_db(self) -> None:
        """Sync main DB after a worker writes via WAL checkpoint."""
        if not self._db:
            return
        try:
            # A WAL checkpoint raises "database is locked" if THIS
            # connection has its own transaction open (verified against
            # SQLite: PASSIVE only raises on the caller's own open txn,
            # not on another connection's lock). A leaked uncommitted
            # transaction on the main connection was logging that as an
            # ERROR on every snapshot/import completion. Commit any
            # pending work first so the checkpoint actually compacts the
            # WAL instead of failing.
            conn = self._db.connection
            if conn.in_transaction:
                conn.commit()
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except Exception as e:
            # Benign under reader contention (PASSIVE returns busy and
            # SQLite auto-checkpoints later). Demoted from ERROR so it
            # stops alarming users in bug-report bundles.
            logger.debug(
                "WAL checkpoint skipped (auto-checkpoint will retry): %s", e)

    # ------------------------------------------------------------------
    # Activity log helper
    # ------------------------------------------------------------------

    def _log_activity(self, category: str, message: str, detail: str = None) -> None:
        """Log an activity to the persistent activity log."""
        if hasattr(self, "_activity_log") and self._activity_log:
            try:
                self._activity_log.log(category, message, detail)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # NXM (nxm:// URL) download + pending-queue handling
    # ------------------------------------------------------------------

    def _process_pending_nxm(self) -> None:
        """Drain queued ``nxm://`` URLs left by ``--nxm`` launches.

        Each line in ``pending_nxm.txt`` is one URL. For each: parse,
        look up the API key, call ``download_link.json`` (with the
        ``key`` + ``expires`` query params that came from the URL when
        present, that's what lets free-tier downloads succeed), fetch
        the file to a temp path, and dispatch through the existing drop
        handler so import follows the same path as a dragged file.
        """
        pending = self._app_data_dir / "pending_nxm.txt"
        if not pending.exists():
            return
        # Atomic handoff: rename the queue file aside before reading it,
        # so a concurrent ``--nxm`` launcher that appends in the window
        # between our read and unlink doesn't have its URL dropped on
        # the floor. ``os.replace`` is atomic on both Windows and POSIX.
        import os
        import time as _time
        processing = self._app_data_dir / f".pending_nxm.processing.{os.getpid()}.{int(_time.time() * 1000)}"
        try:
            os.replace(pending, processing)
        except FileNotFoundError:
            return  # another cycle picked it up first
        except Exception as e:
            logger.warning("Failed to rename pending_nxm.txt: %s", e)
            return
        try:
            lines = [
                ln.strip() for ln in
                processing.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
        except Exception as e:
            logger.warning("Failed to read %s: %s", processing, e)
            lines = []
        finally:
            try:
                processing.unlink()
            except Exception:
                pass
        if not lines:
            return
        # De-dupe nxm:// URLs across a 10-second window. Many Chromium
        # builds fire registered protocol handlers TWICE for a single
        # click (one from the page, one from the navigation hand-off),
        # which produces two duplicate downloads and two duplicate mod
        # rows. The atomic queue handoff above keeps appends from being
        # dropped, but it doesn't filter same-URL re-fires. Real-world
        # hit: a single 'Mod Manager Download' click on Better
        # Inventory And Trade UI created mod_id=1490 AND 1491 in one
        # drain batch.
        recent: dict = getattr(self, "_recent_nxm_urls", {})
        now_ts = _time.time()
        # Forget anything older than 30s so the dict can't grow
        # unbounded across a long session.
        recent = {u: ts for u, ts in recent.items() if now_ts - ts < 30}
        for url in lines:
            prior = recent.get(url)
            if prior is not None and (now_ts - prior) < 10:
                logger.warning(
                    "nxm: ignoring duplicate URL fired within 10s: %s",
                    _redact_url_for_log(url))
                continue
            recent[url] = now_ts
            try:
                self._handle_nxm_url(url)
            except Exception as e:
                logger.error("nxm URL %s failed: %s",
                             _redact_url_for_log(url), e, exc_info=True)
                InfoBar.error(
                    title="Download Failed",
                    content=f"Could not handle {url}\n\n{e}",
                    duration=-1, position=InfoBarPosition.TOP, parent=self)
        self._recent_nxm_urls = recent

    def _handle_direct_update(self, local_mod_id: int, nexus_mod_id: int,
                               file_id: int, fallback_url: str) -> None:
        """Premium direct download for the click-to-update pill.

        Synthesises an ``nxm://`` URL without ``key``/``expires`` query
        params (those are only required for free tier). The standard
        :meth:`_handle_nxm_url` worker handles the rest, it'll get
        a ``download_link.json`` response for premium users and fall
        back to the browser via :class:`NexusPremiumRequired` for free
        users, which opens ``fallback_url`` (the mod's Files tab).

        ``local_mod_id`` is passed through to :meth:`_handle_nxm_url`
        as ``intended_mod_id`` so the binding decision in the
        completion handler can short-circuit heuristics that fail
        for renamed mods (e.g. "Horse X" → "Legendary Horse Body
        Size Increase") or genuine version updates with a different
        file_id than the stored one. Bug from Faisal 2026-04-27.
        """
        if not nexus_mod_id or not file_id:
            # We don't have enough info to synthesise the URL (probably
            # an outdated update payload that pre-dates latest_file_id).
            # Open the browser so the user can still update.
            if fallback_url:
                import webbrowser
                webbrowser.open(fallback_url)
            return
        # Use the same scheme/path Nexus's website would emit so the
        # downstream code path is byte-identical to a real nxm:// click.
        synth_url = f"nxm://crimsondesert/mods/{nexus_mod_id}/files/{file_id}"
        logger.info(
            "direct update: local_mod_id=%d nexus_mod_id=%d file_id=%d "
            "(skipping browser handover)",
            local_mod_id, nexus_mod_id, file_id)
        self._handle_nxm_url(synth_url, intended_mod_id=local_mod_id)

    # ------------------------------------------------------------------
    # Update All — batch every outdated mod through the per-mod path
    # ------------------------------------------------------------------

    def update_all_mods(self, items, on_done=None) -> None:
        """Sequentially update a batch of outdated mods.

        ``items`` is a list of ``(local_mod_id, nexus_mod_id, file_id,
        url)`` tuples (one per red pill). Each runs through
        :meth:`_handle_direct_update` (download + reimport) ONE AT A
        TIME: a poll timer fires the next only once the previous mod's
        download AND import have both finished (the app is idle), so it
        is robust to both the premium direct-download path and the
        free-tier browser handover. ``on_done`` is invoked on the main
        thread when the whole batch is finished.
        """
        from PySide6.QtCore import QTimer
        self._update_all_queue = list(items)
        self._update_all_total = len(self._update_all_queue)
        self._update_all_index = 0
        self._update_all_on_done = on_done
        self._update_all_active = True
        if getattr(self, "_update_all_timer", None) is None:
            self._update_all_timer = QTimer(self)
            self._update_all_timer.setInterval(1200)
            self._update_all_timer.timeout.connect(self._update_all_tick)
        self._update_all_timer.start()
        # Kick the first one immediately; the timer paces the rest.
        self._update_all_tick()

    def _update_all_busy(self) -> bool:
        """True while a download or import is still in flight."""
        if getattr(self, "_active_worker", None) is not None:
            return True
        if getattr(self, "_import_queue", None):
            return True
        if getattr(self, "_nxm_download_banner", None) is not None:
            return True
        return False

    def _update_all_tick(self) -> None:
        if not getattr(self, "_update_all_active", False):
            return
        if self._update_all_busy():
            return  # current mod still downloading or importing — wait
        q = getattr(self, "_update_all_queue", None)
        if not q:
            self._update_all_active = False
            t = getattr(self, "_update_all_timer", None)
            if t is not None:
                t.stop()
            total = getattr(self, "_update_all_total", 0)
            InfoBar.success(
                title="Update All complete",
                content=(f"Finished updating {total} mod(s). Press Apply "
                         f"to write the changes to the game."),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            cb = getattr(self, "_update_all_on_done", None)
            self._update_all_on_done = None
            if callable(cb):
                try:
                    cb()
                except Exception:
                    logger.exception("Update All on_done callback failed")
            return
        mod_id, nexus_mod_id, file_id, url = q.pop(0)
        self._update_all_index += 1
        logger.info("Update All: starting %d/%d (mod_id=%s, nexus=%s)",
                    self._update_all_index, self._update_all_total,
                    mod_id, nexus_mod_id)
        self._handle_direct_update(mod_id, nexus_mod_id, file_id, url)

    def _handle_nxm_url(self, url: str,
                         intended_mod_id: int | None = None) -> None:
        """Resolve an ``nxm://`` URL into a downloaded file + import queue.

        Runs the :func:`get_download_link` API call AND the CDN download
        on a background thread so the GUI stays responsive. Results are
        marshalled back to the main thread via
        :meth:`PySide6.QtCore.QMetaObject.invokeMethod` and fed into the
        standard drop flow.

        ``intended_mod_id`` (Path-explicit-intent fix, 2026-04-27): when
        the caller knows which existing local mod row this download is
        meant to update (e.g. the click-to-update pill), pass it here.
        It threads through the completion queue and short-circuits the
        binding heuristic in :meth:`_finish_nxm_download`. Without it
        (a fresh nxm:// click from Nexus website with no local intent),
        the existing heuristic disambiguates sibling-mod-on-same-page
        vs update-of-existing-mod from the URL alone.
        """
        from cdumm.engine.nxm_handler import parse_nxm_url, NxmUrlError
        from cdumm.storage.config import Config

        try:
            parsed = parse_nxm_url(url)
        except NxmUrlError as e:
            # Bug 38: give the user a specific message rather than
            # letting the generic handler say "Could not handle".
            logger.warning("Malformed nxm:// URL: %s, %s",
                           _redact_url_for_log(url), e)
            InfoBar.error(
                title="Malformed NXM URL",
                content=f"Could not parse {url!r}: {e}",
                duration=-1, position=InfoBarPosition.TOP, parent=self)
            return
        api_key = Config(self._db).get("nexus_api_key") if self._db else None
        if not api_key:
            InfoBar.warning(
                title="Nexus API key missing",
                content="Add your API key in Settings → NexusMods Integration first.",
                duration=-1, position=InfoBarPosition.TOP, parent=self)
            return

        # Show progress toast so the reviewer doesn't think the click
        # was a no-op while the CDN warms up. Bug #17: sticky until
        # the download actually finishes (closed in
        # _finish_nxm_download). Fixed 15s was too short for slow
        # networks / large mods, the toast disappeared before
        # completion and users thought nothing was happening.
        #
        # Bug 39: close any prior banner before overwriting the
        # attribute, rapid NXM clicks otherwise pile up orphaned
        # InfoBars that linger until window destruction.
        prior = getattr(self, "_nxm_download_banner", None)
        if prior is not None:
            try:
                prior.close()
            except Exception:
                pass
        try:
            self._nxm_download_banner = InfoBar.info(
                title="Downloading from Nexus…",
                content=f"Mod {parsed.mod_id}, file {parsed.file_id}",
                duration=-1, position=InfoBarPosition.TOP, parent=self)
        except Exception as e:
            logger.debug("NXM download banner create failed: %s", e)
            self._nxm_download_banner = None
        try:
            self._log_activity(
                "import",
                _format_nxm_download_activity(parsed.mod_id, parsed.file_id))
        except Exception:
            pass

        # Thread-safe producer-consumer queue so overlapping nxm clicks
        # don't race over shared instance attributes. Each worker pushes
        # exactly one (result, error) record; _finish_nxm_download
        # drains whatever's available on the main thread.
        if not hasattr(self, "_nxm_completion_queue"):
            import queue as _queue
            self._nxm_completion_queue = _queue.Queue()

        import threading

        def _worker():
            import tempfile
            import urllib.request
            import urllib.parse
            from cdumm.engine.nexus_api import (
                get_download_link, NexusPremiumRequired,
                NexusAuthError, NexusRateLimited,
                mod_page_files_url,
            )
            result = None
            error = None
            try:
                try:
                    download_url = get_download_link(
                        parsed.mod_id, parsed.file_id, api_key,
                        nxm_key=parsed.key, nxm_expires=parsed.expires)
                except NexusPremiumRequired:
                    error = ("premium_required", mod_page_files_url(parsed.mod_id))
                    return
                except NexusAuthError as e:
                    # Bug #21: route auth failure through the auth-
                    # banner path (same one the auto-check uses) so
                    # the user gets a persistent "re-enter your key"
                    # message, not a bland toast that vanishes.
                    error = ("auth", str(e))
                    return
                except NexusRateLimited as e:
                    error = ("rate_limited", getattr(e, "reset_at", 0))
                    return
                if not download_url:
                    error = ("no_url", "Nexus didn't hand back a CDN link. "
                             "Try again in a moment.")
                    return
                split = urllib.parse.urlsplit(download_url)
                # Bug #27: reject non-HTTPS scheme before request.
                try:
                    _assert_https_download_url(download_url)
                except ValueError as _scheme_err:
                    error = ("other", str(_scheme_err))
                    return
                safe_path = urllib.parse.quote(split.path, safe="/%")
                download_url = urllib.parse.urlunsplit((
                    split.scheme, split.netloc, safe_path,
                    split.query, split.fragment))

                tmp_dir = Path(tempfile.mkdtemp(prefix="cdumm_nxm_"))
                dest = tmp_dir / f"nxm_{parsed.mod_id}_{parsed.file_id}.bin"
                logger.info("nxm: downloading %s -> %s",
                            _redact_url_for_log(download_url), dest)
                from cdumm import __version__
                req = urllib.request.Request(
                    download_url,
                    headers={
                        "User-Agent": f"CDUMM/{__version__}",
                        "Application-Name": "CDUMM",
                        "Application-Version": __version__,
                    })
                from cdumm.engine.ssl_ctx import make_ssl_context as _make_ssl_ctx
                with urllib.request.urlopen(req, timeout=60, context=_make_ssl_ctx()) as resp, \
                        open(dest, "wb") as f:
                    # Bug #29: content-length sanity check up front.
                    cl_raw = resp.headers.get("Content-Length")
                    try:
                        cl = int(cl_raw) if cl_raw else None
                    except (TypeError, ValueError):
                        cl = None
                    try:
                        _validate_download_size(
                            cl, _NXM_MAX_DOWNLOAD_BYTES)
                    except ValueError as _size_err:
                        error = ("other", str(_size_err))
                        return
                    # Bug #28: streaming accumulator catches the
                    # Content-Length-absent case where the CDN
                    # trickles bytes indefinitely.
                    total = 0
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        try:
                            _check_download_progress(
                                total, _NXM_MAX_DOWNLOAD_BYTES)
                        except ValueError as _prog_err:
                            error = ("other", str(_prog_err))
                            return
                        f.write(chunk)
                logger.info("nxm: downloaded %d bytes to %s",
                            dest.stat().st_size, dest)

                # Rename to the ACTUAL filename Nexus served (not just
                # the extension). Without this the imported mod ends up
                # named "Nxm 774 3148" because the prettifier sees the
                # synthetic temp name. Using the real filename also
                # lets parse_nexus_filename extract the version + mod
                # id properly via the standard timestamped format
                # (ModName-id-version-uploaded.zip).
                final = dest
                tail = download_url.rsplit("/", 1)[-1].split("?")[0]
                if tail:
                    # Decode percent-encoded spaces back to real spaces
                    # so the final filename matches what a browser
                    # download would have produced.
                    real_name = urllib.parse.unquote(tail)
                    # Sanitise: strip path separators, keep only
                    # filename portion. Path() already drops directory
                    # components but we belt-and-suspenders here.
                    real_name = Path(real_name).name
                    if real_name and real_name != dest.name:
                        final = tmp_dir / real_name
                        dest.rename(final)
                result = final
            except urllib.error.HTTPError as e:
                try:
                    body = e.read().decode("utf-8", errors="replace")[:200]
                except Exception:
                    body = ""
                logger.error(
                    "nxm: CDN download failed, HTTP %d: %s | URL: %s",
                    e.code, body,
                    _redact_url_for_log(getattr(e, "url", None) or "?"))
                error = ("http", f"HTTP {e.code}: {body or str(e)}")
            except Exception as e:
                logger.error("nxm: CDN download failed: %s", e, exc_info=True)
                error = ("other", str(e))
            finally:
                # Push (result, error, nexus_mod_id, nexus_file_id) , 
                # queue is thread-safe. mod_id binds to an existing
                # local row; file_id gets stored on that row so the
                # next update check can walk the file_updates chain
                # to find which file supersedes this one.
                self._nxm_completion_queue.put(
                    (result, error, parsed.mod_id, parsed.file_id,
                     intended_mod_id))
                from PySide6.QtCore import QMetaObject, Qt as _Qt
                QMetaObject.invokeMethod(
                    self, "_finish_nxm_download",
                    _Qt.ConnectionType.QueuedConnection)

        threading.Thread(
            target=_worker, daemon=True, name="cdumm-nxm").start()

    @Slot()
    def _finish_nxm_download(self) -> None:
        """Main-thread completion slot for :meth:`_handle_nxm_url`.

        Drains every ``(result, error)`` record queued by a worker. The
        queue is the synchronization point, if two downloads finished
        back-to-back, both are processed even if QueuedConnection
        coalesced the slot invocations.
        """
        import queue as _queue
        # Bug #17: close the sticky "Downloading from Nexus…" banner
        # now that the worker has reported in.
        banner = getattr(self, "_nxm_download_banner", None)
        if banner is not None:
            try:
                banner.close()
            except Exception:
                pass
            self._nxm_download_banner = None
        q = getattr(self, "_nxm_completion_queue", None)
        if q is None:
            return
        while True:
            try:
                (result, err, nexus_mod_id, nexus_file_id,
                 intended_mod_id) = q.get_nowait()
            except _queue.Empty:
                return
            if err is not None:
                kind, detail = err
                # Bug #5 fix: every nxm:// error path now also logs an
                # Activity entry so a free-tier user clicking "Click To
                # Update" without a premium account gets a persistent
                # record of what happened, not just a toast that might
                # vanish or land offscreen.
                try:
                    if kind == "premium_required":
                        self._log_activity(
                            "import",
                            "Free-tier download: opening Nexus page "
                            "for manual 'Mod Manager Download' click")
                    else:
                        self._log_activity(
                            "import",
                            f"Nexus download failed ({kind}): {detail}")
                except Exception:
                    pass
                if kind == "premium_required":
                    import webbrowser
                    webbrowser.open(detail)
                    InfoBar.info(
                        title="Free-tier download, click 'Mod Manager Download' on Nexus",
                        content=(
                            "Opened the mod's Files tab in your browser. "
                            "Click 'Mod Manager Download' there and the "
                            "file will come back to CDUMM automatically."),
                        duration=15000,
                        position=InfoBarPosition.TOP, parent=self)
                elif kind == "auth":
                    # Bug #21: route through the same flag the auto-
                    # check uses so the user sees a single coherent
                    # "API key rejected, re-enter in Settings"
                    # banner. _apply_nexus_update_colors reads this
                    # flag + _decide_auth_banner to avoid spamming.
                    self._pending_nexus_auth_error = True
                    from PySide6.QtCore import QMetaObject, Qt as _Qt
                    QMetaObject.invokeMethod(
                        self, "_apply_nexus_update_colors",
                        _Qt.ConnectionType.QueuedConnection)
                elif kind == "rate_limited":
                    InfoBar.warning(
                        title="Nexus rate limit reached",
                        content=(
                            "You've used your hourly Nexus API quota. "
                            "Try again shortly; the limit resets on "
                            "the hour."),
                        duration=-1, position=InfoBarPosition.TOP,
                        parent=self)
                elif kind == "no_url":
                    InfoBar.error(
                        title="No download URL returned",
                        content=detail, duration=-1,
                        position=InfoBarPosition.TOP, parent=self)
                elif kind == "http":
                    InfoBar.error(
                        title="Download failed", content=detail,
                        duration=-1, position=InfoBarPosition.TOP, parent=self)
                else:
                    InfoBar.error(
                        title="Download failed", content=detail,
                        duration=-1, position=InfoBarPosition.TOP, parent=self)
                continue
            if result is not None:
                # Look up which existing local mod row points at this
                # Nexus mod_id and pass it to _queue_import so the
                # import REPLACES instead of duplicating.
                #
                # Multi-row case: backfill bugs can put the same
                # nexus_mod_id on multiple rows (e.g. mod 664 is shared
                # by Easier QTE + Easier Rodeo via filename inference).
                # If we silently pick one, the other row stays outdated
                # forever and re-clicking just downloads the same file
                # again. Surface the ambiguity to the user via an
                # InfoBar so they can de-dup before retrying.
                existing_id = None
                # Explicit-intent fast path: when the user clicked
                # "Click To Update" on a specific local mod card, the
                # binding target is unambiguous, skip both the multi-
                # row ambiguity warning AND the heuristic. Bug from
                # Faisal 2026-04-27: clicking Update on Horse X (row
                # 1424) was creating a duplicate "Legendary Horse Body
                # Size Increase" card because the heuristic name
                # comparison failed for renamed mods.
                if intended_mod_id and self._db:
                    from cdumm.engine.nxm_handler import (
                        should_bind_to_existing_row,
                    )
                    existing_id = should_bind_to_existing_row(
                        self._db.connection,
                        nexus_mod_id=int(nexus_mod_id or 0),
                        nexus_file_id=int(nexus_file_id or 0),
                        downloaded_zip=result,
                        intended_mod_id=intended_mod_id)
                    if existing_id is not None:
                        logger.info(
                            "nxm: explicit-intent bind to mod_id=%d "
                            "(skipping heuristic, user clicked Update "
                            "on this specific row)", existing_id)
                # Heuristic path: only runs when explicit intent
                # WASN'T provided. If intended_mod_id was set but
                # rejected by should_bind_to_existing_row (deleted
                # row or nexus_mod_id mismatch, see iterations 5/6),
                # we deliberately do NOT fall back to the heuristic
                #, that could bind to a sibling row sharing
                # nexus_mod_id and replace the wrong mod. User intent
                # was specific; missing/inconsistent → import as new.
                if (existing_id is None and not intended_mod_id
                        and self._db and nexus_mod_id):
                    # Multi-row warning still applies: if multiple rows
                    # share the same nexus_mod_id we surface it for the
                    # user to dedup. The single-row binding decision now
                    # routes through should_bind_to_existing_row which
                    # checks file_id match (or name peek for legacy
                    # rows). Bug from Faisal 2026-04-26: page 208 hosts
                    # both Better Subtitles and No Letterbox; clicking
                    # Mod Manager Download for one was replacing the
                    # other because nexus_mod_id alone isn't unique.
                    try:
                        rows = self._db.connection.execute(
                            "SELECT id, name FROM mods "
                            "WHERE nexus_mod_id = ? ORDER BY id ASC",
                            (int(nexus_mod_id),)).fetchall()
                    except Exception as e:
                        logger.debug("nxm: existing-mod lookup failed: %s", e)
                        rows = []
                    if len(rows) > 1:
                        names = ", ".join(r[1] for r in rows)
                        logger.warning(
                            "nxm: %d mod rows share nexus_mod_id=%d (%s), "
                            "importing as new to avoid wrong-target replace",
                            len(rows), nexus_mod_id, names)
                        InfoBar.warning(
                            title="Multiple mods share this Nexus ID",
                            content=(
                                f"You have {len(rows)} installed mods linked to "
                                f"Nexus mod #{nexus_mod_id} ({names}). "
                                "CDUMM imported the new download as a separate "
                                "mod to avoid replacing the wrong one. "
                                "Right-click → Delete the duplicates if you "
                                "want a single entry."),
                            duration=-1, position=InfoBarPosition.TOP, parent=self)
                    elif len(rows) == 1:
                        from cdumm.engine.nxm_handler import (
                            should_bind_to_existing_row,
                        )
                        # No intent here (the if-guard above ensures
                        # intended_mod_id is falsy on this branch).
                        existing_id = should_bind_to_existing_row(
                            self._db.connection,
                            nexus_mod_id=int(nexus_mod_id),
                            nexus_file_id=int(nexus_file_id or 0),
                            downloaded_zip=result)
                        if existing_id is not None:
                            logger.info(
                                "nxm: binding download to existing mod_id=%d "
                                "(nexus_mod_id=%d)", existing_id, nexus_mod_id)
                        else:
                            logger.info(
                                "nxm: row %d has same nexus_mod_id=%d but "
                                "different file/name, importing as new mod "
                                "to avoid wrong-target replace",
                                rows[0][0], nexus_mod_id)
                # Fallback: when no row matches by nexus_mod_id (because
                # the existing row was imported as a local zip and never
                # got Nexus metadata stored), match by name instead so a
                # nxm:// download UPDATES the existing row instead of
                # creating a parallel one. Real-world hit: 'CD Inventory
                # Expander' was a local-zip import with NULL nexus_mod_id;
                # clicking 'Mod Manager Download' on Nexus created a
                # second row 1487 alongside the original 1406.
                #
                # Iteration 11 systematic-debugging: if intended_mod_id
                # was set but rejected, also skip this name-match
                # fallback, it could bind to a similarly-named sibling
                # and cause the same wrong-target replace this whole
                # branch was added to prevent.
                if existing_id is None and not intended_mod_id and self._db:
                    try:
                        existing_id = self._match_existing_by_name(result)
                        if existing_id is not None:
                            logger.info(
                                "nxm: name-match binding to existing "
                                "mod_id=%d (nexus_mod_id was NULL on that "
                                "row)", existing_id)
                    except Exception as e:
                        logger.debug("nxm: name-match fallback failed: %s", e)
                self._queue_import(
                    result,
                    existing_mod_id=existing_id,
                    nexus_real_file_id=nexus_file_id,
                    nexus_mod_id=nexus_mod_id)

    # ------------------------------------------------------------------
    # Theme change, reapply custom styles on all components
    # ------------------------------------------------------------------

    def _on_theme_changed_global(self, theme) -> None:
        """Called by qconfig.themeChanged, reapply ALL custom styles everywhere.

        Triggered by either in-app setTheme() or by SystemThemeListener
        picking up a Windows theme flip (wallpaper slideshow, system
        dark-mode toggle). The ZAIAC001 bug was caused by the listener
        never running, without it, Windows-flip events never reached
        this handler and the content stayed white-on-white.
        """
        # Switch sidebar logo between light/dark variant
        from qfluentwidgets import isDarkTheme
        logo_w = self.navigationInterface.widget("logo")
        if isinstance(logo_w, CdummLogoWidget):
            logo_w.set_theme_variant(isDarkTheme())

        # Force Qt to re-polish the main window and its chrome so the
        # FluentStyleSheet surface colors pick up the new theme. Without
        # this the background can lag one paint behind on some Windows
        # DPI configurations.
        try:
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()
            if hasattr(self, "titleBar"):
                self.style().unpolish(self.titleBar)
                self.style().polish(self.titleBar)
                self.titleBar.update()
        except Exception as _e:
            logger.debug("Theme repolish failed: %s", _e)

        # Update banner theme
        self._apply_update_banner_style()

        # Rebuild card-based pages (creates new widgets with correct theme)
        self._refresh_all()

        # Reapply styles on components that aren't rebuilt by refresh()
        for attr_name in dir(self):
            obj = getattr(self, attr_name, None)
            if obj is None:
                continue
            # Pages with summary bars
            if hasattr(obj, '_summary_bar') and hasattr(obj._summary_bar, '_apply_bar_style'):
                obj._summary_bar._apply_bar_style()
            # Config panels
            if hasattr(obj, '_config_panel') and hasattr(obj._config_panel, '_apply_theme'):
                obj._config_panel._apply_theme()

        # Drop overlay
        if hasattr(self, '_drop_overlay'):
            self._drop_overlay._apply_theme()
            self._drop_overlay.update()

        # About page logo, tool pages, settings page
        self._theme_changed = True
        for name in ('about_page', *_TOOL_PAGES, 'settings_page'):
            page = _built_page(self, name)
            if page is not None:
                self._restyle_page(name, page)

        logger.debug("Theme changed to %s, refreshed all pages", theme)

    def _restyle_page(self, name: str, page: QWidget) -> None:
        """What a theme change leaves to do on the page ``name``."""
        if name == 'about_page':
            page._update_logo()
        elif name == 'settings_page':
            page._reapply_custom_styles()  # combo centering
        elif name in _TOOL_PAGES:
            # Tool pages, reapply stat card/result card/button themes
            # Stat cards
            if hasattr(page, '_stats_row'):
                for i in range(page._stats_row.count()):
                    item = page._stats_row.itemAt(i)
                    w = item.widget() if item else None
                    if w and hasattr(w, '_apply_theme'):
                        w._apply_theme()
            # Result cards
            if hasattr(page, '_results_layout'):
                for i in range(page._results_layout.count()):
                    item = page._results_layout.itemAt(i)
                    w = item.widget() if item else None
                    if w and hasattr(w, '_apply_theme'):
                        w._apply_theme()
            # Desc label, run button, dividers
            if hasattr(page, '_apply_desc_style'):
                page._apply_desc_style()
            if hasattr(page, '_apply_run_btn_style'):
                page._apply_run_btn_style()
            if hasattr(page, '_header_divider'):
                page._update_divider(page._header_divider)
            if hasattr(page, '_results_divider'):
                page._update_divider(page._results_divider)

    # ------------------------------------------------------------------
    # Mod maker (Game Data page)
    # ------------------------------------------------------------------

    def _on_maker_making(self, on: bool) -> None:
        """Hold the worker slot while the mod maker's thread adds a mod, so
        no apply, import or folder change runs over it."""
        maker = self.game_data_page.maker
        if on:
            if self._active_worker is None:
                self._active_worker = maker
        elif self._active_worker is maker:
            self._active_worker = None
            # what was dropped on the window meanwhile
            if getattr(self, "_import_queue", None):
                QTimer.singleShot(0, self._process_next_import)

    def _on_maker_mod_made(self) -> None:
        """Show the new mod in the Mods tab."""
        self._sync_db()
        self._refresh_all()

    # ------------------------------------------------------------------
    # Refresh all pages
    # ------------------------------------------------------------------

    def _refresh_all(self) -> None:
        """Reload all page data."""
        import time as _t
        _t0 = _t.perf_counter()
        for page_name in ('paz_mods_page', 'asi_plugins_page', 'activity_page'):
            page = _built_page(self, page_name)
            if page and hasattr(page, 'refresh'):
                try:
                    _pt0 = _t.perf_counter()
                    page.refresh()
                    _dt = (_t.perf_counter() - _pt0) * 1000
                    if _dt > 50:
                        logger.info("_refresh_all: %s took %.0fms", page_name, _dt)
                except Exception as e:
                    logger.debug("%s refresh error: %s", page_name, e)
        _total = (_t.perf_counter() - _t0) * 1000
        if _total > 100:
            logger.info("_refresh_all TOTAL: %.0fms", _total)
        # Stamp DB mtime so the poll timer doesn't re-trigger from our own writes
        self._stamp_db_mtime()

    def _show_import_errors(self, errors: list[str]) -> None:
        """Show import errors with a Copy Report button for bug reporting."""
        from qfluentwidgets import MessageBoxBase, SubtitleLabel, BodyLabel, PushButton
        from PySide6.QtWidgets import QTextEdit, QApplication
        from PySide6.QtGui import QFont

        class _ErrorDialog(MessageBoxBase):
            def __init__(self, errors, parent):
                super().__init__(parent)
                self.widget.setMinimumWidth(560)

                title = SubtitleLabel(
                    tr("main.imports_failed_title", n=len(errors)))
                tf = title.font()
                tf.setPixelSize(20)
                tf.setWeight(QFont.Weight.Bold)
                title.setFont(tf)
                self.viewLayout.addWidget(title)
                self.viewLayout.addSpacing(8)

                # Build diagnostic report: in English for whoever helps with
                # it, shown with the errors in the user's language
                import platform
                from cdumm import __version__
                lines = [
                    f"CDUMM v{__version__}, Import Error Report",
                    f"OS: {platform.platform()}",
                    f"Date: {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}",
                    "",
                    f"{len(errors)} mod(s) failed:",
                ]
                for e in errors:
                    lines.append(f"  - {e}")
                self._report = "\n".join(lines)

                # Error list
                from qfluentwidgets import isDarkTheme
                preview = QTextEdit()
                preview.setReadOnly(True)
                preview.setPlainText("\n".join(
                    lines[:5] + [f"  - {localize(e)}" for e in errors]))
                preview.setMinimumHeight(180)
                pf = preview.font()
                pf.setFamily("Consolas")
                pf.setPixelSize(12)
                preview.setFont(pf)
                if isDarkTheme():
                    preview.setStyleSheet(
                        "QTextEdit { background: #1C2028; color: #E2E8F0; "
                        "border: 1px solid #2D3340; border-radius: 6px; padding: 8px; }")
                else:
                    preview.setStyleSheet(
                        "QTextEdit { background: #FAFBFC; color: #1A202C; "
                        "border: 1px solid #E2E8F0; border-radius: 6px; padding: 8px; }")
                self.viewLayout.addWidget(preview)
                self.viewLayout.addSpacing(4)

                hint = BodyLabel(tr("main.copy_report"))
                hf = hint.font()
                hf.setPixelSize(12)
                hint.setFont(hf)
                self.viewLayout.addWidget(hint)

                # Copy button
                from PySide6.QtWidgets import QHBoxLayout
                btn_row = QHBoxLayout()
                copy_btn = PushButton(tr("main.copy_report_btn"))
                copy_btn.clicked.connect(lambda: (
                    QApplication.clipboard().setText(
                        scrub_windows_paths(self._report)),
                    InfoBar.success(title=tr("main.copied"), content=tr("main.report_copied"),
                                    duration=2000, position=InfoBarPosition.TOP, parent=self),
                ))
                btn_row.addWidget(copy_btn)
                btn_row.addStretch()
                self.viewLayout.addLayout(btn_row)

                self.yesButton.setText(tr("main.close"))
                self.cancelButton.hide()

        _ErrorDialog(errors, self).exec()

    def _run_diagnostic_then_show(self, errors: list[str], mod_path: Path, error: str) -> None:
        """Run diagnostic on a failed mod, then show results on Inspect page."""
        from PySide6.QtCore import QProcess
        import json as _json

        # Navigate to Inspect page and show analyzing state
        page = getattr(self, 'inspect_mod_page', None)
        if page:
            self.switchTo(page)
            page._clear_results()
            page._set_running(True)
            page._progress_detail.setText(
                tr("main.import_analyzing", name=mod_path.name))

        proc = QProcess(self)
        _quiet_qprocess(proc)
        exe, args = worker_command(
            ["--worker", "diagnose", str(mod_path), str(self._game_dir),
             str(self._db.db_path), error])
        _buf = [""]

        def _on_stdout():
            data = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
            _buf[0] += data

        def _on_finished(exit_code, exit_status):
            proc.deleteLater()
            report = ""
            for line in _buf[0].split("\n"):
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                    if msg.get("type") == "done":
                        report = msg.get("report", "")
                except _json.JSONDecodeError:
                    pass
            self._show_import_errors_with_diagnostic(errors, report)

        proc.readyReadStandardOutput.connect(_on_stdout)
        proc.finished.connect(_on_finished)
        proc.start(exe, args)

    def _show_import_errors_with_diagnostic(self, errors: list[str], diagnostic: str) -> None:
        """Navigate to Inspect page and show diagnostic results as cards."""
        # Navigate to inspect page
        if hasattr(self, 'inspect_mod_page'):
            self.switchTo(self.inspect_mod_page)
            # Show the error + diagnostic as cards on the inspect page
            self.inspect_mod_page._clear_results()
            self.inspect_mod_page._set_running(False)

            # Error card
            for e in errors:
                parts = e.split(": ", 1)
                name = parts[0] if len(parts) > 1 else "Mod"
                err = parts[1] if len(parts) > 1 else e
                self.inspect_mod_page._add_result_card(
                    tr("main.import_failed_card"),
                    f"{name}\n{localize(err)}", color="#BF616A")

            # Diagnostic cards
            if diagnostic:
                self.inspect_mod_page._add_diagnostic_card(diagnostic, errors[0].split(":")[0] if errors else "")

            self.inspect_mod_page._set_status(
                tr("main.import_failed_report"), "#BF616A")
        else:
            # Fallback: just show InfoBar
            error_text = "; ".join(
                localize(e.split(": ", 1)[-1])[:60] for e in errors[:3])
            InfoBar.error(
                title=tr("main.imports_failed_title", n=len(errors)),
                content=error_text,
                duration=8000, position=InfoBarPosition.TOP, parent=self)

    def _diagnose_failed_mod(self, mod_path: Path, error: str) -> None:
        """Run diagnostic analysis on a failed mod import via QProcess.

        Shows a detailed report dialog with findings the user can share
        with the mod author.
        """
        from PySide6.QtCore import QProcess
        import json as _json

        proc = QProcess(self)
        _quiet_qprocess(proc)
        exe, args = worker_command(
            ["--worker", "diagnose", str(mod_path), str(self._game_dir),
             str(self._db.db_path), error])
        _buf = [""]

        def _on_stdout():
            data = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
            _buf[0] += data
            while "\n" in _buf[0]:
                line, _buf[0] = _buf[0].split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                if msg.get("type") == "done":
                    report = msg.get("report", "No diagnostic data available.")
                    self._show_diagnostic_report(mod_path.name, report)

        def _on_finished(exit_code, exit_status):
            proc.deleteLater()

        proc.readyReadStandardOutput.connect(_on_stdout)
        proc.finished.connect(_on_finished)
        proc.start(exe, args)

    def _show_diagnostic_report(self, mod_name: str, report: str) -> None:
        """Show a diagnostic report dialog for a failed mod."""
        from qfluentwidgets import MessageBoxBase, SubtitleLabel, PushButton
        from PySide6.QtWidgets import QTextEdit, QApplication, QHBoxLayout
        from PySide6.QtGui import QFont

        class _DiagDialog(MessageBoxBase):
            def __init__(self, name, report, parent):
                super().__init__(parent)
                self.widget.setMinimumWidth(620)

                title = SubtitleLabel(f"Diagnostic Report: {name}")
                tf = title.font()
                tf.setPixelSize(18)
                tf.setWeight(QFont.Weight.Bold)
                title.setFont(tf)
                self.viewLayout.addWidget(title)
                self.viewLayout.addSpacing(8)

                from qfluentwidgets import isDarkTheme
                preview = QTextEdit()
                preview.setReadOnly(True)
                preview.setPlainText(report)
                preview.setMinimumHeight(300)
                pf = preview.font()
                pf.setFamily("Consolas")
                pf.setPixelSize(12)
                preview.setFont(pf)
                if isDarkTheme():
                    preview.setStyleSheet(
                        "QTextEdit { background: #1C2028; color: #E2E8F0; "
                        "border: 1px solid #2D3340; border-radius: 6px; padding: 8px; }")
                else:
                    preview.setStyleSheet(
                        "QTextEdit { background: #FAFBFC; color: #1A202C; "
                        "border: 1px solid #E2E8F0; border-radius: 6px; padding: 8px; }")
                self.viewLayout.addWidget(preview)
                self.viewLayout.addSpacing(4)

                btn_row = QHBoxLayout()
                copy_btn = PushButton(tr("main.copy_report_btn"))
                copy_btn.clicked.connect(lambda: (
                    QApplication.clipboard().setText(
                        scrub_windows_paths(report)),
                    InfoBar.success(title=tr("main.copied"), content=tr("main.report_copied"),
                                    duration=2000, position=InfoBarPosition.TOP, parent=self),
                ))
                btn_row.addWidget(copy_btn)
                btn_row.addStretch()
                self.viewLayout.addLayout(btn_row)

                self.yesButton.setText(tr("main.close"))
                self.cancelButton.hide()

        _DiagDialog(mod_name, report, self).exec()

    def _on_import_dropped(self, path) -> None:
        """A file or folder dropped on the window or chosen with "Add mod":
        queued for sequential import."""
        if not self._db or not self._game_dir:
            InfoBar.error(
                title=tr("main.not_ready"), content=tr("main.not_ready_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return
        self._queue_import(Path(path) if not isinstance(path, Path) else path)

    def _queue_import(self, path: Path, existing_mod_id: int | None = None,
                       nexus_real_file_id: int | None = None,
                       nexus_mod_id: int | None = None) -> None:
        """Add a path to the import queue. Processes sequentially.

        ``existing_mod_id`` lets callers (notably the nxm:// download
        handler) bind the queued file to an already-imported mod row so
        the import REPLACES it instead of creating a duplicate.

        ``nexus_real_file_id`` is the actual numeric Nexus file_id when
        known (always present for nxm:// downloads). Stored on the mod
        row by the post-import handler so the next update check can
        walk the file_updates chain.

        ``nexus_mod_id`` is the Nexus mod id from the nxm:// URL. The
        post-import steps prefer it to whatever the filename parses to
        (see ``_pop_nxm_mod_id``).
        """
        if not hasattr(self, '_import_queue'):
            self._import_queue: list[Path] = []
        if not hasattr(self, '_import_errors'):
            self._import_errors: list[str] = []
        if not hasattr(self, '_existing_mod_id_map'):
            self._existing_mod_id_map: dict[str, int] = {}
        if not hasattr(self, '_nexus_real_file_id_map'):
            self._nexus_real_file_id_map: dict[str, int] = {}
        if not hasattr(self, '_nexus_nxm_mod_id_map'):
            self._nexus_nxm_mod_id_map: dict[str, int] = {}
        self._import_queue.append(path)
        if existing_mod_id is not None:
            self._existing_mod_id_map[str(path)] = existing_mod_id
            logger.info(
                "Queued for import: %s (queue size: %d, worker active: %s, "
                "replacing mod_id=%d)",
                path.name, len(self._import_queue),
                self._active_worker is not None, existing_mod_id)
        else:
            logger.info("Queued for import: %s (queue size: %d, worker active: %s)",
                         path.name, len(self._import_queue), self._active_worker is not None)
        if nexus_real_file_id:
            self._nexus_real_file_id_map[str(path)] = int(nexus_real_file_id)
        if nexus_mod_id:
            self._nexus_nxm_mod_id_map[str(path)] = int(nexus_mod_id)
        # If no import is running, start the first one
        if not self._active_worker:
            self._process_next_import()

    def _process_next_import(self) -> None:
        """Process the next item(s) in the import queue.

        If multiple items are queued, launches a single batch worker process
        for all of them (one Python startup instead of N).
        """
        # A folder that can't be read leaves the queue here: an error further
        # down would come before anything is taken off it, and each new try
        # would stop at the same folder.
        for p in list(getattr(self, '_import_queue', None) or ()):
            from cdumm.engine.import_handler import unreadable_folder_message
            unread = unreadable_folder_message(p)
            if unread:
                self._import_queue.remove(p)
                self._note_import_error(p, unread)

        if not hasattr(self, '_import_queue') or not self._import_queue:
            # Queue empty -- run diagnostics on failed mods, then show errors
            if hasattr(self, '_import_errors') and self._import_errors:
                errors = self._import_errors
                self._import_errors = []
                failed = getattr(self, '_failed_mod_paths', {})
                self._failed_mod_paths = {}
                if failed:
                    first_path, first_err = next(iter(failed.values()))
                    self._run_diagnostic_then_show(errors, first_path, first_err)
                else:
                    self._show_import_errors(errors)
            return

        # If multiple items queued, use batch import (single process)
        # But first, separate out multi-preset / multi-variant mods that need
        # user interaction. Archives are peeked via a lightweight namelist
        # check to avoid extracting every zip up-front.
        # Files with a prebound existing_mod_id (nxm:// downloads that
        # need to REPLACE an existing mod, not import as new) also get
        # forced through the single-import path so the binding survives
        #, the batch worker doesn't accept per-file mod_ids.
        if len(self._import_queue) > 1:
            from cdumm.gui.preset_picker import (
                descend_to_folder_variants,
                find_json_presets, find_folder_variants,
                _detect_preset_groups, _detect_mutex_offset_groups,
            )
            from cdumm.engine.mod_parts import read_pack
            prebound = getattr(self, "_existing_mod_id_map", {})
            batch = []
            deferred = []  # multi-preset mods that need dialog
            for p in self._import_queue:
                needs_dialog = False
                if str(p) in prebound:
                    # Skip batch, force single import to preserve mod_id binding
                    needs_dialog = True
                elif p.is_dir():
                    presets = find_json_presets(p)
                    if len(presets) > 1:
                        needs_dialog = True
                    elif (len(find_folder_variants(
                            descend_to_folder_variants(p))) >= 2
                            or read_pack(p) is not None):
                        needs_dialog = True
                elif p.is_file() and p.suffix.lower() == ".json":
                    # Zowbaid GitHub #92: a loose JSON mod that ships
                    # mutex preset radios at the same byte offset (e.g.
                    # Unlimited Dragon Flying's five Ride Duration
                    # variants at one offset) used to go straight into
                    # the batch worker with no picker, because the
                    # batch-time dialog gate only checked directories
                    # and archives. Result: every variant got applied
                    # silently and the cog later showed the "all
                    # enabled" state. Peek the JSON content here and
                    # defer to single-import if the file has a real
                    # mutex / preset-group choice the user needs to
                    # make. Plain offset patches (the common case)
                    # still batch normally so dropping 50 unrelated
                    # JSON mods at once does not prompt 50 times.
                    try:
                        import json as _json_peek
                        with open(p, "r", encoding="utf-8") as _jf:
                            _jdata = _json_peek.load(_jf)
                    except Exception:
                        _jdata = None
                    if _jdata is not None and (
                        _detect_mutex_offset_groups(_jdata) is not None
                        or _detect_preset_groups(_jdata) is not None
                    ):
                        needs_dialog = True
                elif p.is_file() and p.suffix.lower() in (".zip", ".7z", ".rar"):
                    if _archive_likely_needs_dialog(p):
                        needs_dialog = True
                if needs_dialog:
                    deferred.append(p)
                else:
                    batch.append(p)
            self._import_queue.clear()
            # Re-queue deferred mods, they'll be processed one-by-one after batch
            self._import_queue.extend(deferred)
            if batch:
                self._launch_batch_import(batch)
                return
            # If ALL items were deferred, fall through to single import

        path = self._import_queue.pop(0)
        remaining = len(self._import_queue)

        if remaining:
            logger.info("Importing %s (%d more queued)", path.name, remaining)

        self._import_with_prechecks(path)

    def _resume_import_queue(self) -> None:
        """Start what was dropped on the window while another task ran. A task
        that is running again by now does this itself when it ends, and so does
        a recovery: an import between two of its steps would take their turn."""
        flow = getattr(self, "_recovery_flow", None)
        if flow is not None and flow.running:
            return
        if getattr(self, "_active_worker", None) is None and getattr(
                self, "_import_queue", None):
            self._process_next_import()

    def _note_import_error(self, path: Path, error: Exception | str) -> None:
        """Keep an error for the report shown once the queue is empty."""
        if not hasattr(self, "_import_errors"):
            self._import_errors = []
        self._import_errors.append(f"{path.name}: {error}")

    def _launch_batch_import(self, paths: list) -> None:
        """Launch a single worker process to import multiple mods at once."""
        import tempfile
        import json as _json

        if self._active_worker:
            # Re-queue and retry
            self._import_queue.extend(paths)
            QTimer.singleShot(500, self._process_next_import)
            return

        # Skip exact-name+version duplicates silently. The single-import
        # path at _import_with_prechecks does this per file via
        # _find_existing_mod + _get_drop_version; without the same gate
        # here, dragging a folder of all-already-installed mods doubles
        # every row in the DB. Mirror the single-path predicate so
        # behaviour is consistent across drop modes.
        if self._mod_manager and paths:
            deduped: list = []
            skipped: list[tuple[str, str]] = []
            # By id: the cards of one mod often share its name.
            installed_versions: dict[int, str] = {
                m["id"]: (m.get("version") or "")
                for m in self._mod_manager.list_mods()
            }
            for p in paths:
                existing = self._find_existing_mod(p)
                if existing:
                    mid, mname, _ = existing
                    installed_ver = installed_versions.get(mid, "")
                    drop_ver = self._get_drop_version(p)
                    if (installed_ver and drop_ver
                            and installed_ver == drop_ver):
                        logger.info(
                            "Batch dedup: skipping %s v%s (already installed)",
                            mname, drop_ver)
                        skipped.append((mname, drop_ver))
                        continue
                deduped.append(p)
            if skipped:
                head = "; ".join(f"{n} v{v}" for n, v in skipped[:5])
                tail = (f" (+{len(skipped) - 5} more)"
                        if len(skipped) > 5 else "")
                InfoBar.info(
                    title=tr("infobar.skipped"),
                    content=f"Skipped {len(skipped)} duplicate(s): {head}{tail}",
                    duration=5000, position=InfoBarPosition.TOP, parent=self)
            paths = deduped
            if not paths:
                # the ones waiting for a picker are still in the queue
                QTimer.singleShot(0, self._process_next_import)
                return

        # Separate ASI mods from PAZ mods, ASI installs are instant (file copy)
        from cdumm.asi.asi_manager import AsiManager, asi_supported
        import tempfile as _tmpmod
        import shutil as _shmod
        asi_mgr = AsiManager(self._game_dir / "bin64")
        paz_paths = []
        asi_count = 0
        asi_refused: list[str] = []
        asi_skipped: list[tuple[str, str]] = []
        for p in paths:
            if _is_reshade_preset_pack(p):
                self._install_reshade_pack(p)
                continue
            if asi_mgr.contains_asi(p) and not _has_game_content(p):
                if not asi_supported(self._game_dir):
                    asi_refused.extend(
                        AsiManager.loose_loader_names(p) or [p.name])
                    continue
                # Extract ZIP/7z archives to a temp dir so asi_mgr.install() (which
                # only handles single .asi files or directories) can find them.
                extracted_tmp = None
                install_src = p
                try:
                    if p.is_file() and p.suffix.lower() == ".zip":
                        import zipfile as _zf
                        from cdumm.engine.safe_extract import safe_extract_zip
                        extracted_tmp = _tmpmod.mkdtemp(prefix="cdumm_batch_asi_")
                        with _zf.ZipFile(p) as zf:
                            safe_extract_zip(zf, extracted_tmp)
                        install_src = Path(extracted_tmp)
                    elif p.is_file() and p.suffix.lower() == ".7z":
                        import py7zr as _p7
                        from cdumm.engine.safe_extract import safe_extract_7z
                        extracted_tmp = _tmpmod.mkdtemp(prefix="cdumm_batch_asi_")
                        with _p7.SevenZipFile(p, 'r') as zf:
                            safe_extract_7z(zf, extracted_tmp)
                        install_src = Path(extracted_tmp)

                    installed = asi_mgr.install(install_src)
                    asi_skipped.extend(
                        (f"{p.name}: {name}", why)
                        for name, why in asi_mgr.last_notes)
                    if installed:
                        from cdumm.asi.asi_manager import _stem_from_installed
                        asi_count += sum(
                            1 for f in installed
                            if _stem_from_installed(f) is not None)
                        # Version lookup still uses the original drop path so
                        # the NexusMods filename parser has the real name.
                        self._store_asi_version(p, installed)
                        logger.info("Batch: ASI installed directly: %s (%s)", p.name, installed)
                    else:
                        logger.warning("Batch: no ASI files extracted from %s", p.name)
                except Exception as e:
                    logger.warning("Batch: ASI install failed for %s: %s", p.name, e)
                    self._note_import_error(p, e)
                finally:
                    if extracted_tmp:
                        _shmod.rmtree(extracted_tmp, ignore_errors=True)
            else:
                paz_paths.append(p)

        if asi_refused:
            self._warn_asi_unsupported(asi_refused)
        if asi_skipped:
            self._warn_asi_skipped(asi_skipped)
        if asi_count:
            InfoBar.success(
                title=tr("main.import_complete"),
                content=f"{asi_count} ASI plugin(s) installed.",
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            self._warn_asi_build_specific()
            self._refresh_all()

        if not paz_paths:
            logger.info("Batch: all %d items were ASI mods or ReShade preset "
                        "packs, no PAZ import needed", len(paths))
            # Goes on with the mods waiting for a picker, or shows the errors
            QTimer.singleShot(0, self._process_next_import)
            return

        total = len(paz_paths)
        logger.info("Batch import: %d PAZ mods in one process (%d ASI installed directly)",
                     total, asi_count)

        # Write paths to a temp file for the worker
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False,
                                          encoding="utf-8")
        for p in paz_paths:
            tmp.write(str(p) + "\n")
        tmp.close()
        self._batch_paths_file = tmp.name
        self._batch_paths = paz_paths

        tip = self._make_state_tooltip(f"Importing {total} mods...")
        self._active_progress = tip

        from PySide6.QtCore import QProcess
        proc = QProcess(self)
        _quiet_qprocess(proc)
        self._active_worker = proc

        exe, args = worker_command(
            ["--worker", "import_batch",
             tmp.name, str(self._game_dir),
             str(self._db.db_path), str(self._deltas_dir)])

        _buf = [""]
        _batch_results = []
        _batch_errors = []
        # Guard so the finished cleanup can only run once, the
        # FailedToStart path below invokes it manually because Qt
        # never emits finished() after FailedToStart.
        _finished_ran = [False]

        def _on_stdout():
            raw = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
            _buf[0] += raw
            while "\n" in _buf[0]:
                line, _buf[0] = _buf[0].split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                mtype = msg.get("type")
                if mtype == "batch_progress":
                    idx = msg.get("index", 0)
                    name = msg.get("name", "")
                    try:
                        tip.setContent(f"({idx + 1}/{total}) {name}")
                    except RuntimeError:
                        pass
                elif mtype == "progress":
                    try:
                        tip.setContent(f"({msg.get('batch_index', 0) + 1}/{total}) {msg.get('msg', '')}")
                    except RuntimeError:
                        pass
                elif mtype == "batch_item":
                    if msg.get("error"):
                        _batch_errors.append(f"{msg.get('name', '?')}: {msg['error']}")
                    else:
                        _batch_results.append(msg)
                        # Stream the finished mod's card into the list.
                        # Lightweight single-row DB read (WAL-safe vs
                        # the worker's writes) + one card construct.
                        # An earlier full-refresh approach stalled the
                        # worker stdout pipe for ~400ms per mod (cost
                        # 50-77s per 40-mod batch). This costs <10ms.
                        mid = msg.get("mod_id")
                        if mid and hasattr(self, "paz_mods_page"):
                            try:
                                self.paz_mods_page.stream_add_mod(int(mid))
                            except Exception as _e:
                                logger.debug("stream_add_mod failed: %s", _e)
                elif mtype == "done":
                    pass  # handled in _on_finished

        def _on_finished(exit_code, exit_status):
            if _finished_ran[0]:
                return
            _finished_ran[0] = True
            from PySide6.QtCore import QProcess as _QProcess
            crashed = exit_status == _QProcess.CrashExit
            if crashed:
                tip.setContent(
                    f"Batch import worker crashed (exit code {exit_code})"
                )
            else:
                tip.setContent(
                    f"Completed! {len(_batch_results)}/{total} imported"
                )
            tip.setState(True)
            proc.deleteLater()
            self._active_worker = None
            self._active_progress = None

            # Cleanup temp file
            try:
                import os
                os.unlink(self._batch_paths_file)
            except Exception:
                pass

            self._sync_db()

            # Install any staged ASI files from batch results. The worker
            # stages .asi + .ini + loader .dlls into a staging dir; hand the
            # whole dir to asi_mgr.install() so companion files come along,
            # then record the version via _store_asi_version.
            asi_total = 0
            try:
                from cdumm.asi.asi_manager import AsiManager, AsiUnsupportedError
                _asi_mgr = AsiManager(self._game_dir / "bin64")
                from pathlib import Path as _P
                _asi_refused: list[str] = []
                _asi_skipped: list[tuple[str, str]] = []
                # Pair results to source paths by the worker-emitted
                # "index" key; zip() misaligns as soon as one item
                # fails (failures are excluded from _batch_results).
                for _idx, bp in enumerate(self._batch_paths):
                    item = _batch_result_for_index(_batch_results, _idx)
                    if item is None:
                        continue
                    asi_staged = item.get("asi_staged", [])
                    if not asi_staged:
                        continue
                    # All staged paths share a parent (the staging dir).
                    staging_dirs = {_P(asp).parent for asp in asi_staged if _P(asp).exists()}
                    for sd in staging_dirs:
                        try:
                            installed = _asi_mgr.install(sd)
                            _asi_skipped.extend(
                                (f"{bp.name}: {name}", why)
                                for name, why in _asi_mgr.last_notes)
                        except AsiUnsupportedError:
                            _asi_refused.extend(
                                _P(asp).name for asp in asi_staged
                                if _P(asp).suffix.lower() in (".asi", ".addon64"))
                            installed = []
                        except Exception as _e:
                            logger.warning("Batch result: ASI install from %s failed: %s", sd, _e)
                            installed = []
                        if installed:
                            from cdumm.asi.asi_manager import _stem_from_installed
                            asi_total += sum(
                                1 for f in installed
                                if _stem_from_installed(f) is not None)
                            try:
                                self._store_asi_version(bp, installed)
                            except Exception:
                                pass
                if _asi_refused:
                    self._warn_asi_unsupported(_asi_refused)
                if _asi_skipped:
                    self._warn_asi_skipped(_asi_skipped)
            except Exception as _e:
                logger.warning("Batch result: ASI post-install block failed: %s", _e)

            # Post-batch: detect configurable mods and set source_path
            # Build a map of mod name -> (mod_id, source_path) from results + paths
            try:
                from cdumm.engine.json_patch_handler import detect_json_patch
                from cdumm.gui.preset_picker import has_labeled_changes
                # Match results to paths by the worker-emitted "index"
                # key (the old code looked up "_batch_idx", which the
                # worker never emits, so it always fell through to the
                # name-similarity fallback).
                for idx, bp in enumerate(self._batch_paths):
                    item = _batch_result_for_index(
                        _batch_results, idx, bp.stem)
                    if not item or not item.get("mod_id"):
                        continue
                    mod_id = item["mod_id"]
                    # Check if configurable
                    json_data = None
                    if bp.suffix.lower() == '.json':
                        json_data = detect_json_patch(bp)
                    elif bp.is_dir():
                        for f in bp.rglob("*.json"):
                            json_data = detect_json_patch(f)
                            if json_data:
                                break
                    elif bp.suffix.lower() == '.zip':
                        import zipfile
                        try:
                            with zipfile.ZipFile(bp) as zf:
                                for n in zf.namelist():
                                    if n.lower().endswith('.json'):
                                        import tempfile
                                        tmp_j: Path | None = None
                                        try:
                                            with tempfile.NamedTemporaryFile(
                                                    suffix='.json', delete=False) as tf:
                                                tf.write(zf.read(n))
                                                tmp_j = Path(tf.name)
                                            json_data = detect_json_patch(tmp_j)
                                        finally:
                                            if tmp_j is not None:
                                                tmp_j.unlink(missing_ok=True)
                                        if json_data:
                                            break
                        except Exception:
                            pass
                    if json_data and has_labeled_changes(json_data):
                        self._db.connection.execute(
                            "UPDATE mods SET configurable = 1, source_path = ? WHERE id = ?",
                            (str(bp), mod_id))
                        self._db.connection.commit()
                        logger.info("Batch: marked mod %d as configurable (source=%s)", mod_id, bp.name)
            except Exception as e:
                logger.warning("Batch configurable detection failed: %s", e)

            # Store errors for diagnostic display
            if _batch_errors:
                if not hasattr(self, '_import_errors'):
                    self._import_errors = []
                self._import_errors.extend(_batch_errors)

            self._refresh_all()

            # Show result
            ok = len(_batch_results)
            fail = len(_batch_errors)
            if fail == 0:
                InfoBar.success(
                    title=tr("main.import_complete"),
                    content=tr("main.batch_imported", ok=ok),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)
            else:
                InfoBar.warning(
                    title=tr("main.import_complete"),
                    content=tr("main.batch_imported_failed", ok=ok, fail=fail),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)

            # Surface non-fatal partial-skip warnings collected from
            # the batch (multi-file mods that imported but skipped
            # some files due to byte mismatch). Round-10 systematic-
            # debugging fix.
            _info_msgs = [r.get("info") for r in _batch_results
                          if r.get("info")]
            if _info_msgs:
                InfoBar.warning(
                    title=tr("main.import_complete"),
                    content=" • ".join(map(localize, _info_msgs[:3])) + (
                        " • " + tr("main.more_notes", n=len(_info_msgs) - 3)
                        if len(_info_msgs) > 3 else ""),
                    duration=12000, position=InfoBarPosition.TOP,
                    parent=self)

            self._log_activity("import", tr("activity.msg_batch_imported", ok=ok, fail=fail))
            # Process any remaining items (shouldn't be any, but safety)
            QTimer.singleShot(100, self._process_next_import)

        def _on_stderr():
            raw = proc.readAllStandardError().data().decode("utf-8", errors="replace")
            if raw.strip():
                logger.info("Batch import worker stderr: %s", raw.strip()[:500])

        def _on_proc_error(err):
            # Qt never emits finished() after FailedToStart, so route
            # the failure through the normal finished cleanup manually
            # (otherwise _active_worker never clears and the app
            # stays Busy until restart. Every other ProcessError is
            # followed by finished() and needs no handling here.
            if err != QProcess.ProcessError.FailedToStart:
                return
            if _finished_ran[0]:
                return
            logger.error("Batch import worker failed to start: %s", exe)
            _batch_errors.append(
                f"Batch import worker process failed to start ({exe}). "
                "Antivirus may be blocking it, or the file is missing.")
            _on_finished(-1, QProcess.ExitStatus.NormalExit)

        proc.readyReadStandardOutput.connect(_on_stdout)
        proc.readyReadStandardError.connect(_on_stderr)
        proc.finished.connect(_on_finished)
        proc.errorOccurred.connect(_on_proc_error)
        proc.start(exe, args)
        logger.info("Batch import QProcess started: PID %s", proc.processId())

    @_holds_import_context
    def _import_with_prechecks(self, path: Path) -> None:
        """Run pre-import checks (main thread, blocking), then launch ImportWorker."""
        # Safety: never start a new import while one is running
        if self._active_worker:
            logger.warning("Import blocked, worker still active, re-queuing %s", path.name)
            if not hasattr(self, '_import_queue'):
                self._import_queue = []
            self._import_queue.insert(0, path)  # put it back at front
            QTimer.singleShot(500, self._process_next_import)
            return
        logger.info("Import pre-checks for: %s", path)
        self._original_drop_path = path  # saved for version extraction after import
        # Pre-bound mod_id from _queue_import (e.g. nxm:// downloads
        # already know which existing mod they're updating). Falling
        # back to the dup-detection flow below if not bound.
        prebound_id = None
        if hasattr(self, "_existing_mod_id_map"):
            prebound_id = self._existing_mod_id_map.pop(str(path), None)
        existing_mod_id = prebound_id
        # The row THIS drop's "Update Mod?" prompt parks, if any. The
        # in-process variant imports below hand it to
        # _store_nexus_metadata_on_row, and the worker launch carries it
        # in its import context, so only that row's update status moves
        # to the new row. Not the window's parked-row slot: that can
        # still name a row an earlier drop parked.
        replaces_mid: int | None = None

        # ── 0. ReShade preset / preset pack ───────────────────────────
        # A preset .ini, or a pack of presets + Shaders/ + Textures/
        # (Visual Redux and the like), goes into ReShade's own folders,
        # not the mod list. Without this a dropped preset was refused as
        # an unknown format.
        if _is_reshade_preset_pack(path):
            self._install_reshade_pack(path)
            _end_import_without_worker(self)
            self._process_next_import()
            return

        # ── 1. ASI detection ──────────────────────────────────────────
        from cdumm.asi.asi_manager import AsiManager
        asi_mgr = AsiManager(self._game_dir / "bin64")
        if asi_mgr.contains_asi(path) and not _has_game_content(path):
            # Pure ASI mod, install directly (no PAZ content)
            self._install_asi_mod(path, asi_mgr)
            _end_import_without_worker(self)
            self._process_next_import()
            return
        # Mixed ZIPs (ASI + PAZ) go through worker, ASI files are staged
        # and installed from the result handler after worker completes

        # ── 2. Snapshot check ─────────────────────────────────────────
        if not self._snapshot or not self._snapshot.has_snapshot():
            if not _is_standalone_paz_mod(path):
                InfoBar.error(
                    title=tr("main.no_snapshot"),
                    content=tr("main.no_snapshot_msg"),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)
                _end_import_without_worker(self)
                self._process_next_import()
                return

        # ── 3. Existing mod detection ─────────────────────────────────
        # Skip when caller pre-bound a mod_id (nxm:// downloads already
        # know which mod they're updating via nexus_mod_id lookup).
        if self._mod_manager and prebound_id is None:
            existing = self._find_existing_mod(path)
            if existing:
                mid, mname, match_level = existing
                # Near matches (token overlap ≥ 0.6 but not exact) route
                # through a pre-prompt so users never silently overwrite
                # a mod that shares words with the new one. See plan 2.2.
                treat_as_dup = True
                if match_level == "near":
                    near_box = MessageBox(
                        tr("import.similar_mod_title"),
                        tr("import.similar_mod_body", name=mname),
                        self)
                    near_box.yesButton.setText(tr("import.update_existing"))
                    near_box.cancelButton.setText(tr("import.import_as_new"))
                    if not near_box.exec():
                        # 'Import as new', bypass the dup flow entirely
                        treat_as_dup = False
                if treat_as_dup:
                    # Get installed mod's version
                    installed_version = None
                    for m in self._mod_manager.list_mods():
                        if m["id"] == mid:
                            installed_version = m.get("version") or ""
                            break

                    # Get dropped mod's version
                    drop_version = self._get_drop_version(path)

                    # Compare versions
                    if installed_version and drop_version and installed_version == drop_version:
                        # Same version, skip silently with toast
                        InfoBar.info(
                            title=tr("infobar.skipped"),
                            content=tr("infobar.skipped_msg", name=mname, version=drop_version),
                            duration=3000, position=InfoBarPosition.TOP, parent=self)
                        logger.info("Skipped duplicate: %s v%s", mname, drop_version)
                        # If the user clicked the red 'Click To Update'
                        # pill and the download turned out to be the same
                        # version they already have, the pill should
                        # still flip GREEN, they ARE on the latest. The
                        # update-check verdict was based on a stale
                        # local_file_id (filename-vs-API version drift
                        # is the usual cause). Clear in-memory so the
                        # pill renderer paints green on next paint.
                        try:
                            existing_nid = None
                            for m in self._mod_manager.list_mods():
                                if m["id"] == mid:
                                    existing_nid = m.get("nexus_mod_id")
                                    break
                            if (existing_nid
                                    and getattr(self, "_nexus_updates", None)):
                                from cdumm.engine.nexus_api import (
                                    clear_outdated_after_update,
                                    mod_update_key,
                                )
                                self._nexus_updates = clear_outdated_after_update(
                                    self._nexus_updates,
                                    mod_update_key(mid),
                                    drop_version,
                                )
                                if hasattr(self, 'paz_mods_page'):
                                    self.paz_mods_page.set_nexus_updates(
                                        self._nexus_updates)
                                if hasattr(self, 'asi_plugins_page'):
                                    try:
                                        self.asi_plugins_page.set_nexus_updates(
                                            self._nexus_updates)
                                    except AttributeError:
                                        pass
                        except Exception as _e:
                            logger.debug(
                                "dedup-skip pill clear failed: %s", _e)
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return

                    if mid in _parked_by_other_drops(self):
                        # Another drop is updating this mod right now.
                        # Parking it again would leave it named
                        # '(updating)' if both imports fail, or two
                        # versions in its place if both succeed.
                        logger.info(
                            "update-flow: not updating mod %d with %s: "
                            "another import is still updating it",
                            mid, path.name)
                        InfoBar.warning(
                            title=tr("main.busy"),
                            content=tr("main.busy_msg"),
                            duration=5000, position=InfoBarPosition.TOP,
                            parent=self)
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return

                    # Different version, determine if update or downgrade
                    if installed_version and drop_version and drop_version < installed_version:
                        # Downgrade
                        box = look.warn(MessageBox(
                            "Downgrade Mod?",
                            f"'{mname}' v{installed_version} is installed.\n\n"
                            f"You're importing an older version (v{drop_version}).\n"
                            f"Replace with the older version?",
                            self))
                    else:
                        # Update (or unknown versions)
                        old_ver = f" v{installed_version}" if installed_version else ""
                        new_ver = f" v{drop_version}" if drop_version else ""
                        box = MessageBox(
                            "Update Mod?",
                            f"'{mname}'{old_ver} is already installed.\n\n"
                            f"Update to{new_ver}? (Old version will be removed)",
                            self)

                    if box.exec():
                        for m in self._mod_manager.list_mods():
                            if m["id"] == mid:
                                self._update_priority = m.get("priority")
                                self._update_enabled = m.get("enabled")
                                self._update_group_id = m.get("group_id")
                                break
                        # Bug 34: snapshot the configurable mod's
                        # selected_labels BEFORE the old row goes away.
                        # _restore_selected_labels replays them onto the
                        # new row in the post-import hook so users don't
                        # lose preset picks on click-to-update.
                        self._pending_selected_labels = (
                            _snapshot_selected_labels(self._db, mid))
                        # Audit C8 (2026-06-10): do NOT remove the old
                        # mod before the import runs. A failed import
                        # (corrupt archive, watchdog kill, crash) used
                        # to leave the user with NOTHING: old mod
                        # deltas + sources already deleted, new mod
                        # absent. Park the old row under a temp name so
                        # the importer's same-name duplicate check
                        # can't match it, then remove it only in the
                        # post-import SUCCESS path; the error path
                        # restores the name.
                        self._pending_update_remove_mid = mid
                        self._pending_update_old_name = mname
                        replaces_mid = mid
                        try:
                            self._mod_manager.rename_mod(
                                mid, f"{mname} (updating)")
                        except Exception as _e:
                            logger.warning(
                                "update-flow: temp rename of old mod "
                                "%d failed: %s", mid, _e)
                    else:
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return

        # ── 4. A mod in parts ─────────────────────────────────────────
        # A pack with a required part, or whose author lists its parts:
        # one window, one mod. Folders nothing says how to combine go on
        # to the pickers below.
        old_parts, old_leaf, old_variants = _choice_before(
            getattr(self, "_db", None), replaces_mid or existing_mod_id)
        choice = _pick_parts(self, path, old_parts, old_leaf)
        if choice is not None:
            if choice.name:
                self._update_replaces_mid = replaces_mid
                _hand_on_import_context(self)
                self._launch_import_worker(choice, existing_mod_id)
            else:
                _end_import_without_worker(self)
                self._process_next_import()
            return

        # ── 5. Preset picker ──────────────────────────────────────────
        try:
            from cdumm.gui.preset_picker import find_json_presets, PresetPickerDialog
            import tempfile
            import zipfile
            check_path = path
            tmp_extract = None
            if path.is_file() and path.suffix.lower() in ('.zip', '.7z'):
                from cdumm.engine.safe_extract import safe_extract_7z, safe_extract_zip
                tmp_extract = Path(tempfile.mkdtemp(prefix="cdumm_preset_"))
                if path.suffix.lower() == '.zip':
                    with zipfile.ZipFile(path) as zf:
                        safe_extract_zip(zf, tmp_extract)
                else:
                    import py7zr
                    with py7zr.SevenZipFile(path, 'r') as zf:
                        safe_extract_7z(zf, tmp_extract)
                check_path = tmp_extract

            presets = find_json_presets(check_path) if check_path.is_dir() else []
            # Character-creator style mods (mod 837) ship both loose
            # Format-3 JSON modules AND per-race PAZ variant folders. The
            # JSON-preset picker below would grab the modules and import
            # them before the race picker (section 5b) ever runs, so the
            # user could never pick their gender/race. When the same drop
            # also carries structural variant folders, that choice comes
            # first: skip the JSON-preset shortcut and let 5b surface the
            # race picker. (#190, lurkser/woowoots)
            from cdumm.gui.preset_picker import has_structural_folder_variants
            _has_structural_variants = (
                check_path.is_dir()
                and has_structural_folder_variants(check_path))
            if len(presets) > 1 and not _has_structural_variants:
                # Mark as configurable so user can re-pick preset later
                self._configurable_source = str(path)
                dialog = PresetPickerDialog(
                    presets, self,
                    ticked={v["filename"] for v in old_variants
                            if v.get("enabled")},
                    allow_all=any(v.get("free") for v in old_variants))
                if dialog.exec() and dialog.selected_presets:
                    selected = dialog.selected_presets
                    # Auto-fire the patch-level Toggle picker for any
                    # selected preset that has labeled changes (mod 356
                    # Unlimited Dragon Flying ships 5 mutex Ride
                    # Duration radios + 3 always-on toggles inside one
                    # JSON). Without this, the user only sees the
                    # mutex/checkbox UI later via Configure options on
                    # the side panel, Faisal's UX feedback 2026-05-10.
                    try:
                        from cdumm.gui.preset_picker import (
                            TogglePickerDialog,
                            _detect_preset_groups,
                            _detect_mutex_offset_groups)
                    except ImportError:
                        TogglePickerDialog = None
                        _detect_preset_groups = lambda _d: None  # noqa: E731
                        _detect_mutex_offset_groups = lambda _d: None  # noqa: E731

                    def _has_meaningful_choice(d: dict) -> bool:
                        # Only auto-fire when the JSON actually offers a
                        # choice the user has to make: bracket-prefix
                        # presets ([0%]/[25%]/...) or same-offset mutex
                        # variants (Ride Duration 30/60/120 min). Skip
                        # mods that just happen to have many labeled
                        # changes (mod 356 Region Dismount Removal has
                        # 456 plain region toggles, flooding the user
                        # with 456 checkboxes at import is the opposite
                        # of helpful; let those surface via the cog).
                        return (_detect_preset_groups(d) is not None
                                or _detect_mutex_offset_groups(d)
                                is not None)
                    refined: list[tuple] = []
                    aborted = False
                    for fp, data in selected:
                        if (TogglePickerDialog is not None
                                and _has_meaningful_choice(data)):
                            tp = TogglePickerDialog(data, self)
                            if tp.exec() and tp.selected_data:
                                refined.append((fp, tp.selected_data))
                            else:
                                aborted = True
                                break
                        else:
                            refined.append((fp, data))
                    if aborted:
                        if tmp_extract:
                            import shutil
                            shutil.rmtree(tmp_extract, ignore_errors=True)
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return
                    selected = refined
                    # Propagate refined data into the parent `presets`
                    # list so import_multi_variant, which receives the
                    # FULL preset list, not just `selected`, sees the
                    # user's per-patch picks for the ticked variants.
                    refined_by_path = {fp: d for fp, d in refined}
                    presets = [
                        (fp, refined_by_path.get(fp, d))
                        for fp, d in presets]
                    if len(selected) > 1:
                        # Multi-select → ONE mod row with ALL presets from
                        # the archive stored under variants/. Ticked presets
                        # start enabled; the rest are off but accessible via
                        # the cog. Skip the normal import-worker path.
                        from cdumm.engine.variant_handler import import_multi_variant
                        from cdumm.engine.import_handler import install_companion_asis
                        try:
                            game_dir = self._game_dir
                            mods_dir = self._cdmods_dir / "mods"
                            ticked_paths = {p for p, _d in selected}
                            # Pass EVERY detected preset so the cog can
                            # toggle the full set later.
                            result = import_multi_variant(
                                presets, path, game_dir, mods_dir, self._db,
                                existing_mod_id=existing_mod_id,
                                initial_selection=ticked_paths,
                                free=dialog.allow_all, note=False)
                            if result:
                                _tell_parts_lost(self, _parts_lost(
                                    check_path, presets))
                                _tell_table_note(self, result)
                                _settle_parked_update(
                                    self, int(result["mod_id"]))
                                self._store_nexus_metadata_on_row(
                                    int(result["mod_id"]), path,
                                    replaced_mid=replaces_mid)
                            if result and hasattr(self, "_activity_log") and self._activity_log:
                                enabled_ct = sum(1 for v in result["variants"] if v["enabled"])
                                self._activity_log.log(
                                    "import",
                                    f"Imported variant mod: {result['mod_name']}",
                                    f"{len(result['variants'])} variants "
                                    f"({enabled_ct} enabled)")
                            # Mixed-zip companion ASIs: variant path
                            # bypasses the import worker, so any .asi
                            # files that came along in the archive
                            # never get installed. ZapZockt #49.
                            if tmp_extract or result:
                                from cdumm.asi.asi_manager import AsiManager
                                _amgr = AsiManager(self._game_dir / "bin64")
                                _asi_done = install_companion_asis(
                                    check_path, _amgr,
                                    on_refused=self._warn_asi_unsupported,
                                    on_skipped=self._warn_asi_skipped)
                                if _asi_done:
                                    logger.info(
                                        "Mixed-zip companion ASIs installed: %s",
                                        _asi_done)
                            if result:
                                self._refresh_all()
                        except Exception as e:
                            logger.error(
                                "multi-variant import failed: %s", e, exc_info=True)
                        if tmp_extract:
                            import shutil
                            shutil.rmtree(tmp_extract, ignore_errors=True)
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return
                    # Single-select → fall through the normal import worker.
                    # What else the drop holds goes along with the picked
                    # JSON: the worker gets a folder with all of it.
                    whole = None
                    note = _parts_lost(check_path, presets, rest_goes_on=True)
                    try:
                        whole = _drop_with_pick(
                            check_path, presets, *selected[0],
                            path.stem if tmp_extract else path.name,
                            move=tmp_extract is not None)
                    except Exception as _e_all:  # noqa: BLE001 - goes on
                        logger.warning(
                            "could not keep the rest of %s with the picked "
                            "preset: %s", path.name, _e_all)
                        note = _parts_lost(check_path, presets)
                    _tell_parts_lost(self, note)
                    # Install any companion ASIs from the extracted
                    # archive, or from a folder where the worker only
                    # gets the JSON; from a whole folder it stages them.
                    # ZapZockt #49.
                    if tmp_extract or whole is None:
                        try:
                            from cdumm.asi.asi_manager import AsiManager
                            from cdumm.engine.import_handler import (
                                install_companion_asis,
                            )
                            _amgr_sg = AsiManager(self._game_dir / "bin64")
                            _asi_done_sg = install_companion_asis(
                                whole or check_path, _amgr_sg,
                                on_refused=self._warn_asi_unsupported,
                                on_skipped=self._warn_asi_skipped)
                            if _asi_done_sg:
                                logger.info(
                                    "Mixed-zip companion ASIs installed (single): %s",
                                    _asi_done_sg)
                        except Exception as _e_asi:
                            logger.warning(
                                "Single-select companion ASI install failed: %s",
                                _e_asi)
                    # Use the FILTERED data, not the original JSON file.
                    # When the user picked a preset in TogglePickerDialog,
                    # selected[0][1] holds the filtered subset; the
                    # original path on disk still has every preset's
                    # patches, so feeding the worker the path would
                    # silently undo the user's pick. Reported by Zowbaid
                    # on GitHub #92 ("after the mod pops up in the UI and
                    # I press the Cog icon, it still shows all other
                    # presets as enabled"). Write the filtered data to a
                    # temp .json and feed THAT path to the worker so the
                    # imported mod's source matches what the user picked.
                    if whole is not None:
                        path = whole
                        self._pending_tmp_cleanup = whole.parent
                    else:
                        _orig_path = selected[0][0]
                        _filtered_data = selected[0][1]
                        try:
                            import json as _json
                            import tempfile as _tempfile
                            # Put the temp file in a dedicated dir so the
                            # filename CDUMM stores as drop_name is the
                            # original (e.g. "More Inventory.json"), not a
                            # mangled tmp name.
                            _filt_dir = Path(_tempfile.mkdtemp(
                                prefix="cdumm_filtered_"))
                            _filt_path = _filt_dir / _orig_path.name
                            with _filt_path.open("w", encoding="utf-8") as _fh:
                                _json.dump(_filtered_data, _fh, indent=2)
                            path = _filt_path
                            logger.info(
                                "Preset pick: wrote filtered JSON for '%s' "
                                "(%d patches kept)",
                                _orig_path.name,
                                len(_filtered_data.get("patches", [])))
                        except Exception as _e_w:
                            logger.warning(
                                "Could not write filtered preset JSON, "
                                "falling back to original path: %s", _e_w)
                            path = _orig_path
                else:
                    if tmp_extract:
                        import shutil
                        shutil.rmtree(tmp_extract, ignore_errors=True)
                    _end_import_without_worker(self)
                    self._process_next_import()
                    return

            if tmp_extract and not (len(presets) > 1
                                    and not _has_structural_variants):
                import shutil
                shutil.rmtree(tmp_extract, ignore_errors=True)
        except ImportError:
            pass  # preset_picker not available
        except Exception as e:
            logger.debug("Preset check failed: %s", e)

        # ── 5b. Folder variant picker ─────────────────────────────────
        # For archives (zip/7z/rar) with multiple NNNN-variant folders
        # inside, extract first, show the picker, then feed the chosen
        # subfolder to the worker. Otherwise the worker silently auto-
        # picks the alphabetically-last variant and the user never sees
        # the dialog (Vaxis LoD extra-shadows vs no-extra-shadows case).
        try:
            from cdumm.gui.preset_picker import (
                find_folder_variants, FolderVariantDialog,
                descend_to_folder_variants)
            from cdumm.engine.import_handler import find_loose_file_variants

            scan_dir: Path | None = None
            _tmp_extract_for_picker: Path | None = None
            if path.is_dir():
                scan_dir = path
            elif path.suffix.lower() in (".zip", ".7z", ".rar"):
                import tempfile as _tmp
                _extract_dir = Path(_tmp.mkdtemp(prefix="cdumm_variant_"))
                try:
                    _extract_drop(path, _extract_dir)
                    scan_dir = _extract_dir
                    _tmp_extract_for_picker = _extract_dir
                except Exception as _ee:
                    logger.debug(
                        "Pre-extract for variant picker failed: %s", _ee)
                    scan_dir = None

            if scan_dir is not None:
                # Archive-wide mutex check: if EVERY folder's JSONs
                # target overlapping shop slots (GildsGear pattern , 
                # 10 category folders × N alt JSONs, all fighting for
                # the same 93 slots), skip the folder picker entirely
                # and bundle all JSONs into one variant mod. The cog
                # shows every option across every category, labelled
                # with the folder name, so the user can switch between
                # ANY variant without re-dropping the archive.
                try:
                    from cdumm.engine.mutex_json_folder import (
                        collect_archive_mutex_jsons)
                    from cdumm.engine.variant_handler import (
                        import_multi_variant)
                    archive_mutex = collect_archive_mutex_jsons(scan_dir)
                except Exception as _e:
                    logger.debug("archive-wide mutex check failed: %s", _e)
                    archive_mutex = None
                if archive_mutex:
                    logger.info(
                        "Archive-wide mutex detected: %d JSONs across "
                        "all folders, bundling into one variant mod",
                        len(archive_mutex))
                    try:
                        # Rewrite each JSON's name field to the folder-
                        # prefixed label so the cog distinguishes
                        # "AbyssGears / AbyssGear_1" from "Armors /
                        # AllArmor_1". Copy into a staging dir with
                        # disambiguated basenames so variants/ never
                        # gets two files named the same.
                        import tempfile as _tmp
                        import shutil as _sh
                        import re as _re
                        from cdumm.engine.temp_workspace import make_temp_dir
                        staging = make_temp_dir("cdumm_archive_mutex_")
                        prefixed_presets: list[tuple[Path, dict]] = []
                        for src_path, data, label in archive_mutex:
                            # Sanitize Windows-reserved chars too
                            # (< > : " | ? * / \). Prettified folder
                            # or file names can contain ':' (from
                            # "Level 1: Starter") which crashes the
                            # copy mid-loop on Windows. E3.
                            safe = label.replace(" / ", "__")
                            safe = _re.sub(r'[<>:"|?*\\/]', '_', safe)
                            safe = safe.replace(" ", "_")
                            dest = staging / f"{safe}.json"
                            _sh.copy2(src_path, dest)
                            # Tag the data so the cog label reads
                            # "Abyss Gears / AbyssGear_1", name takes
                            # precedence over filename in the variant
                            # label builder.
                            d2 = dict(data)
                            d2["name"] = label
                            prefixed_presets.append((dest, d2))
                        mods_dir = self._cdmods_dir / "mods"
                        initial = {prefixed_presets[0][0]}
                        _original = getattr(
                            self, "_original_drop_path", None) or path
                        source_for_name = (
                            _original
                            if isinstance(_original, Path)
                            and _original.exists()
                            else path)
                        mv_result = import_multi_variant(
                            prefixed_presets, source_for_name,
                            self._game_dir, mods_dir, self._db,
                            existing_mod_id=existing_mod_id,
                            initial_selection=initial, note=False)
                        if mv_result:
                            _tell_parts_lost(self, _parts_lost(
                                scan_dir, archive_mutex))
                            _tell_table_note(self, mv_result)
                            _settle_parked_update(
                                self, int(mv_result["mod_id"]))
                            self._store_nexus_metadata_on_row(
                                int(mv_result["mod_id"]),
                                source_for_name if isinstance(
                                    source_for_name, Path) else path,
                                replaced_mid=replaces_mid)
                        if (mv_result and hasattr(self, "_activity_log")
                                and self._activity_log):
                            self._activity_log.log(
                                "import",
                                f"Imported variant mod: "
                                f"{mv_result['mod_name']}",
                                f"{len(mv_result['variants'])} "
                                f"alternatives (1 enabled)")
                        if mv_result:
                            self._refresh_all()
                        # Mixed-zip companion ASI install (archive-wide
                        # mutex branch). ZapZockt #49 case where the
                        # archive may carry both JSON variants and a
                        # companion .asi.
                        if _tmp_extract_for_picker is not None or mv_result:
                            try:
                                from cdumm.engine.import_handler import (
                                    install_companion_asis)
                                from cdumm.asi.asi_manager import AsiManager
                                _amgr_aw = AsiManager(self._game_dir / "bin64")
                                _asi_aw = install_companion_asis(
                                    scan_dir, _amgr_aw,
                                    on_refused=self._warn_asi_unsupported,
                                    on_skipped=self._warn_asi_skipped)
                                if _asi_aw:
                                    logger.info(
                                        "Mixed-zip companion ASIs (archive-mutex): %s",
                                        _asi_aw)
                            except Exception as _e_asi_aw:
                                logger.warning(
                                    "Archive-mutex companion ASI install failed: %s",
                                    _e_asi_aw)
                    except Exception as _amv_e:
                        logger.error(
                            "archive-wide import_multi_variant "
                            "failed: %s", _amv_e, exc_info=True)
                    # Clean up the pre-extract AND the archive-mutex
                    # staging temp. Both are needed only until
                    # import_multi_variant has copied the JSONs into
                    # CDMods/sources/<id>/variants/; leaking them
                    # until atexit/sweep was the C-M1 issue.
                    from cdumm.engine.temp_workspace import release_temp_dir
                    try:
                        release_temp_dir(staging)
                    except Exception:
                        pass
                    if _tmp_extract_for_picker is not None:
                        import shutil
                        shutil.rmtree(
                            _tmp_extract_for_picker,
                            ignore_errors=True)
                    _end_import_without_worker(self)
                    self._process_next_import()
                    return

                # Walk the variant tree. Some mods nest variants (Character
                # Creator for example ships Female/Male at the top and each
                # has Goblin/Human/Orc inside). After the user picks a level,
                # descend and check if the chosen folder has its own
                # sub-variants. Cap at MAX_VARIANT_DEPTH to avoid infinite
                # loops on pathological inputs.
                MAX_VARIANT_DEPTH = 4
                _current = scan_dir
                # A ZIP that nests its variant folders inside a single
                # wrapper directory (Character Creator 837 ships 8
                # race/gender folders under one "Character Creator/")
                # otherwise hides them: find_folder_variants sees only the
                # wrapper and the picker never fires (#302). Descend to the
                # level that actually holds the variants first. No-op for
                # non-wrapped mods (returns the path unchanged).
                try:
                    _current = descend_to_folder_variants(_current)
                except Exception:
                    pass
                _fired_any_picker = False
                _aborted = False
                for _depth in range(MAX_VARIANT_DEPTH):
                    folder_vars = find_folder_variants(_current)
                    if len(folder_vars) < 2:
                        _loose = find_loose_file_variants(_current)
                        if len(_loose) >= 2:
                            folder_vars = [c["_base_dir"] for c in _loose]
                    if len(folder_vars) < 2:
                        # Format 3 variant pack (e.g. CrimsonWings
                        # ships 5 .field.json levels in one ZIP). Same
                        # picker shape, surface the materialised
                        # variant dirs so the user picks one level.
                        from cdumm.engine.import_handler import (
                            find_format3_variants,
                        )
                        _f3 = find_format3_variants(_current)
                        if len(_f3) >= 2:
                            folder_vars = [c["_base_dir"] for c in _f3]
                    if len(folder_vars) < 2:
                        break  # leaf, no more variant choices to offer

                    fv_dialog = FolderVariantDialog(
                        folder_vars, self, ticked=set(old_leaf))
                    result = fv_dialog.exec()
                    picks = list(getattr(fv_dialog, "selected_paths", []) or [])
                    if not (result and picks):
                        _aborted = True
                        break
                    # Multi-pick mega-pack (GildsGear / AIO pack with
                    # independent categories): queue the extra picks as
                    # additional imports so each category folder becomes
                    # its own set of mods. The first pick is imported
                    # now via the normal flow.
                    if len(picks) > 1:
                        # The extra picks are imports of this drop. With
                        # no worker running, _queue_import imports one
                        # right here, inside this drop's hold on the
                        # import context (see _holds_import_context).
                        _take_extra_picks(self, picks[1:])
                        for extra in picks[1:]:
                            try:
                                self._queue_import(extra)
                            except Exception as _qe:
                                logger.debug(
                                    "queue extra category folder failed "
                                    "(%s): %s", extra, _qe)
                        logger.info(
                            "Multi-pick category folders (depth %d): "
                            "first=%s, queued %d more",
                            _depth, picks[0].name, len(picks) - 1)
                    _current = picks[0]
                    _fired_any_picker = True
                    logger.info(
                        "User selected folder variant (depth %d): %s",
                        _depth, _current.name)

                if _aborted:
                    if _tmp_extract_for_picker:
                        import shutil
                        shutil.rmtree(
                            _tmp_extract_for_picker, ignore_errors=True)
                    _end_import_without_worker(self)
                    self._process_next_import()
                    return

                if _fired_any_picker:
                    # Stash the variant's relative path from the scan
                    # root so post-import can record "<archive>||<rel>"
                    # into drop_name for cog active-state matching.
                    try:
                        self._variant_leaf_rel = _current.relative_to(
                            scan_dir).as_posix()
                    except (ValueError, AttributeError):
                        self._variant_leaf_rel = _current.name
                    # Collect any .asi plugins that ship alongside the
                    # variants (Character Creator bundles
                    # CharacterCreatorAsi/CharacterCreatorHead.asi at
                    # the top level). Install them separately after
                    # the variant import completes.
                    _asi_files = [
                        f for f in scan_dir.rglob("*")
                        if f.is_file()
                        and f.suffix.lower() in (".asi", ".addon64")
                    ]
                    if _asi_files:
                        self._pending_asi_from_variant = _asi_files
                        logger.info(
                            "Variant archive bundles %d ASI file(s), "
                            "will install after main import: %s",
                            len(_asi_files),
                            [a.name for a in _asi_files])
                    # Pattern 5 wrapper companions (Character Creator
                    # mod 837 ships FemaleAnimations.json alongside the
                    # 6 body-type subfolders). Without queuing these as
                    # separate imports, picking a body type drops the
                    # JSON sibling on the floor, Democles85 #81 follow-
                    # up. Only scan the wrapper level (parent of the
                    # picked variant) so we don't pick up unrelated
                    # JSONs from inside the body-type subfolders.
                    try:
                        from cdumm.engine.json_patch_handler import (
                            detect_json_patch)
                        _wrapper = _current.parent
                        if (_wrapper != scan_dir
                                and _wrapper.parent == scan_dir):
                            for _sib in _wrapper.iterdir():
                                if (not _sib.is_file()
                                        or _sib.suffix.lower() != ".json"
                                        or _sib.name == "mod.json"):
                                    continue
                                # Only queue real JSON patches, not
                                # arbitrary config blobs.
                                try:
                                    if detect_json_patch(_sib) is None:
                                        continue
                                except Exception:
                                    continue
                                # Stage to a stable temp so the picker
                                # tmp cleanup doesn't yank it before
                                # the queued import runs.
                                try:
                                    import shutil as _sh
                                    import tempfile as _tf
                                    _stage = Path(_tf.mkdtemp(
                                        prefix="cdumm_var_json_"))
                                    _staged = _stage / _sib.name
                                    _sh.copy2(_sib, _staged)
                                    # Append to the queue WITHOUT
                                    # triggering _process_next_import.
                                    # If we let it auto-process, it
                                    # would launch BEFORE the body-type
                                    # import (no worker is running yet)
                                    # and steal the variant_leaf_rel
                                    # context, leaving the body-type
                                    # mod unnamed. The body-type's own
                                    # _launch path runs further down
                                    # this same flow; the queued
                                    # companion will pick up after it.
                                    if not hasattr(
                                            self, "_import_queue"):
                                        self._import_queue = []
                                    self._import_queue.append(_staged)
                                    logger.info(
                                        "Variant pack: queued companion "
                                        "JSON %s for separate import "
                                        "(queue size: %d)",
                                        _sib.name,
                                        len(self._import_queue))
                                except Exception as _je:
                                    logger.debug(
                                        "Companion JSON queue failed "
                                        "(%s): %s", _sib.name, _je)
                    except Exception as _e:
                        logger.debug(
                            "Variant companion-JSON scan failed: %s",
                            _e)
                    path = _current
                    # Variant picker fired and `_current` lives inside the
                    # pre-extract temp dir. Schedule the temp for cleanup
                    # AFTER the worker finishes (see _on_finished). Doing
                    # it now would rug-pull the path the worker is about
                    # to read.
                    if _tmp_extract_for_picker is not None:
                        self._pending_variant_cleanup = _tmp_extract_for_picker
                    # Remember the original archive/folder path so the
                    # cog-side panel can re-show FolderVariantDialog
                    # and swap variants without re-dropping the file.
                    # For archives we stash the archive path itself;
                    # for pre-extracted folders we stash the parent
                    # that contains the variant subfolders.
                    _original = getattr(
                        self, "_original_drop_path", None) or path
                    if (isinstance(_original, Path) and _original.exists()
                            and (_original.is_file() or _original.is_dir())):
                        self._configurable_source = str(_original)

                    # Mutex-JSON folder detection. GildsGear-style packs
                    # put N alternative JSONs (all patching the same
                    # shop slots, different items) inside each category
                    # folder. Treating each as its own mod creates N
                    # confusing rows where only one can be enabled at a
                    # time anyway. Route to import_multi_variant so the
                    # user gets ONE card with a cog radio picker,
                    # matching the author's 'install one, switch later'
                    # workflow. The original archive is passed as
                    # `source` so the mod name reflects the archive
                    # (e.g. 'Gild's Gear') not the picked folder.
                    try:
                        from cdumm.engine.mutex_json_folder import (
                            detect_mutex_folder_jsons)
                        from cdumm.engine.variant_handler import (
                            import_multi_variant)
                        mutex_presets = detect_mutex_folder_jsons(_current)
                    except Exception as _e:
                        logger.debug("mutex detection failed: %s", _e)
                        mutex_presets = None
                    if mutex_presets:
                        logger.info(
                            "Mutex-JSON folder detected at %s, routing "
                            "to import_multi_variant (%d alternatives)",
                            _current.name, len(mutex_presets))
                        try:
                            mods_dir = self._cdmods_dir / "mods"
                            # Default: first JSON enabled, rest disabled
                            # (they're mutex, enabling more makes no
                            # sense). User can swap via cog later.
                            initial = {mutex_presets[0][0]}
                            source_for_name = (
                                _original
                                if isinstance(_original, Path)
                                and _original.exists()
                                else _current)
                            mv_result = import_multi_variant(
                                mutex_presets, source_for_name,
                                self._game_dir, mods_dir, self._db,
                                existing_mod_id=existing_mod_id,
                                initial_selection=initial, note=False)
                            if mv_result:
                                _tell_parts_lost(self, _parts_lost(
                                    _current, mutex_presets))
                                _tell_table_note(self, mv_result)
                                _settle_parked_update(
                                    self, int(mv_result["mod_id"]))
                                self._store_nexus_metadata_on_row(
                                    int(mv_result["mod_id"]),
                                    source_for_name if isinstance(
                                        source_for_name, Path) else path,
                                    replaced_mid=replaces_mid)
                            if (mv_result and hasattr(self, "_activity_log")
                                    and self._activity_log):
                                self._activity_log.log(
                                    "import",
                                    f"Imported variant mod: "
                                    f"{mv_result['mod_name']}",
                                    f"{len(mv_result['variants'])} "
                                    f"alternatives (1 enabled)")
                            if mv_result:
                                self._refresh_all()
                            # Mixed-zip companion ASI install (mutex-folder
                            # branch). ZapZockt #49.
                            if (_tmp_extract_for_picker is not None
                                    or mv_result):
                                try:
                                    from cdumm.engine.import_handler import (
                                        install_companion_asis)
                                    from cdumm.asi.asi_manager import AsiManager
                                    _amgr_mx = AsiManager(self._game_dir / "bin64")
                                    _asi_mx = install_companion_asis(
                                        scan_dir, _amgr_mx,
                                        on_refused=self._warn_asi_unsupported,
                                        on_skipped=self._warn_asi_skipped)
                                    if _asi_mx:
                                        logger.info(
                                            "Mixed-zip companion ASIs (mutex): %s",
                                            _asi_mx)
                                except Exception as _e_asi_mx:
                                    logger.warning(
                                        "Mutex companion ASI install failed: %s",
                                        _e_asi_mx)
                        except Exception as _mv_e:
                            logger.error(
                                "Mutex import_multi_variant failed: %s",
                                _mv_e, exc_info=True)
                        # Clean up the variant-picker pre-extract temp
                        # immediately, we're not going through the
                        # worker path that normally handles it.
                        if _tmp_extract_for_picker is not None:
                            import shutil
                            shutil.rmtree(
                                _tmp_extract_for_picker,
                                ignore_errors=True)
                        _end_import_without_worker(self)
                        self._process_next_import()
                        return
                elif _tmp_extract_for_picker is not None:
                    # No variant picker fired. The pre-extract was a scan-
                    # only operation, throw it away and let the worker
                    # re-extract from the original archive. Reusing the
                    # temp path would leak the folder AND cause the mod to
                    # be named after the temp dir (cdumm_variant_XXXX)
                    # instead of the archive's filename.
                    import shutil
                    shutil.rmtree(
                        _tmp_extract_for_picker, ignore_errors=True)
        except Exception as e:
            logger.debug("Folder variant check failed: %s", e)

        # ── 6. Toggle picker ──────────────────────────────────────────
        try:
            from cdumm.engine.json_patch_handler import (
                detect_json_patch, detect_json_patches_all)
            from cdumm.gui.preset_picker import has_labeled_changes
            json_data = None
            if path.suffix.lower() == '.json':
                json_data = detect_json_patch(path)
            elif path.is_dir():
                # Archives with multiple JSON patches (Unlimited Dragon
                # Flying ships main + RegionDismountRemoval; user
                # naturally expects to configure each via its own cog
                # AFTER import, not via a single drop-time dialog that
                # arbitrarily picked one of them). Only show the toggle
                # picker at drop time when the archive has exactly ONE
                # configurable JSON, otherwise skip it and let each
                # imported mod's cog surface the toggles per-mod.
                all_json = detect_json_patches_all(path)
                if len(all_json) == 1:
                    json_data = all_json[0]
                else:
                    json_data = None

            if json_data and has_labeled_changes(json_data):
                if not _is_drop_with_pick(path):
                    self._configurable_source = str(path)
                from cdumm.gui.preset_picker import TogglePickerDialog
                dialog = TogglePickerDialog(json_data, self)
                if dialog.exec() and dialog.selected_data:
                    try:
                        filtered = None
                        if path.is_dir():
                            # The rest of the folder goes along.
                            _jp = Path(json_data["_json_path"])
                            filtered = _drop_with_pick(
                                path, [(_jp, json_data)], _jp,
                                dialog.selected_data, path.name,
                                move=_is_drop_with_pick(path))
                        if filtered is None:
                            filtered = _write_toggle_pick(
                                dialog.selected_data, path)
                            if path.is_dir() and not getattr(
                                    self, "_pending_asi_from_variant", None):
                                # The worker gets the JSON alone; plugins
                                # beside it are installed after it.
                                self._pending_asi_from_variant = [
                                    f for f in sorted(path.rglob("*"))
                                    if f.is_file() and f.suffix.lower()
                                    in (".asi", ".addon64")] or None
                    except Exception as e:
                        logger.warning(
                            "Toggle picker: could not write the picked "
                            "options, importing every option: %s", e)
                    else:
                        self._configurable_labels = getattr(
                            dialog, 'selected_labels', None)
                        path = filtered
                        _remove_pending_tmp(self)   # what it was made from
                        self._pending_tmp_cleanup = filtered.parent
                else:
                    _remove_pending_tmp(self)
                    _end_import_without_worker(self)
                    self._process_next_import()
                    return
        except ImportError:
            pass
        except Exception as e:
            logger.warning("Toggle check failed: %s", e)

        # ── Launch ImportWorker ────────────────────────────────────────
        # Rides with this launch's context (snapshotted and cleared at
        # launch), so its _on_finished knows which parked row, if any,
        # this drop replaces.
        self._update_replaces_mid = replaces_mid
        # The worker takes the import context at launch.
        _hand_on_import_context(self)
        self._launch_import_worker(path, existing_mod_id)

    def _launch_import_worker(self, path: Path, existing_mod_id: int | None = None,
                              *, drop=_LAUNCHING_DROP) -> None:
        """Launch import in a SEPARATE PROCESS via QProcess.

        Using QProcess instead of QThread completely eliminates GIL contention , 
        the subprocess has its own GIL so the GUI thread is never starved.
        Progress is streamed as JSON lines on stdout.

        ``drop`` is the drop the import belongs to (``_ImportDrop``). By
        default it is the drop whose pre-checks launch it, or None for a
        launch from outside any drop (a cog variant swap, a config
        apply).
        """
        logger.info("Launching import subprocess: %s", path)
        from PySide6.QtCore import QProcess
        import json as _json

        remaining = len(getattr(self, '_import_queue', []))
        suffix = f" ({remaining} more queued)" if remaining else ""
        from cdumm.engine.mod_parts import choice_title
        tip = self._make_state_tooltip(
            f"Importing {choice_title(path)}...{suffix}")
        self._active_progress = tip

        _probe_console_state("before import QProcess(self)")
        proc = QProcess(self)
        _quiet_qprocess(proc)
        _probe_console_state("after import QProcess(self)")
        self._active_worker = proc  # reuse guard flag
        # The worker's handler finishes with its own drop's context on
        # the window, and only its own drop's imports keep that context
        # in use (_drop_context_on_window, _import_context_in_use).
        if drop is _LAUNCHING_DROP:
            holds = getattr(self, "_drop_holds", None)
            drop = holds[-1].drop if holds else None
        proc._cdumm_drop = drop
        # _active_worker holds only the latest worker; a multi-pick drop
        # can run two, and a cog swap's can overlap a drop's.
        if getattr(self, "_import_workers", None) is None:
            self._import_workers = set()
        self._import_workers.add(proc)

        # Snapshot the per-import context attributes set by the caller
        # (usually mods_page swap branches) BEFORE any other code path
        # can clobber them. Concurrent swaps would otherwise race the
        # shared self._update_priority / self._configurable_source /
        # self._original_drop_path fields between launch and finished.
        # These snapshots are attached to `proc` and read from the
        # closure-captured proc in _on_finished, so each proc's handler
        # sees the context that belonged to ITS import.
        # NOTE: snapshot_and_clear_import_context is imported at module
        # top, see comment near the top-level import for why.
        proc._cdumm_ctx = snapshot_and_clear_import_context(self)

        # Build command: the exe calls itself with --worker (frozen
        # build) or `python3 -m cdumm.main --worker ...` (run-from-source).
        _import_args = [
            "--worker", "import",
            str(path), str(self._game_dir),
            str(self._db.db_path), str(self._deltas_dir),
        ]
        if existing_mod_id is not None:
            _import_args.append(str(existing_mod_id))
        # Script-consent re-dispatch (audit C1/import): only set after
        # the user explicitly confirmed the "run this script?" prompt
        # for THIS path. One-shot: consumed at launch.
        if str(path) in getattr(self, "_consented_script_paths", set()):
            self._consented_script_paths.discard(str(path))
            _import_args.append("--allow-scripts")
            logger.info("Import re-dispatched with script consent: %s",
                        path.name)
        exe, args = worker_command(_import_args)

        # Buffer for partial JSON lines
        _buf = [""]
        # #193: track whether the worker emitted a terminal JSON line
        # (done/error). If it did, _on_finished trusts the worker's own
        # outcome; if it didn't and the process still exited non-zero or
        # crashed, that's a silent failure to surface.
        _got_result = [False]
        # Guard so the finished cleanup can only run once, the
        # FailedToStart path below invokes it manually because Qt
        # never emits finished() after FailedToStart.
        _finished_ran = [False]

        def _on_stdout():
            data = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
            _buf[0] += data
            while "\n" in _buf[0]:
                line, _buf[0] = _buf[0].split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                if msg.get("type") == "progress":
                    try:
                        tip.setContent(f"{msg.get('msg', '')} ({msg.get('pct', 0)}%)")
                    except RuntimeError:
                        pass
                elif msg.get("type") == "done":
                    _got_result[0] = True
                    self._import_result_name = msg.get("name", path.stem)
                    self._import_result_error = None
                    self._import_result_asi_staged = msg.get("asi_staged", [])
                    # Non-fatal info banner, set by importers when a
                    # mod imported successfully but with notable
                    # caveats (e.g., multi-file partial-skip with N
                    # files dropped due to byte mismatch). Surfaced
                    # post-import as a yellow InfoBar so users see
                    # the warning without it being treated as an
                    # error. Round-9 systematic-debugging fix.
                    self._import_result_info = msg.get("info")
                    # Capture the PRIMARY mod id so post-import updates
                    # (drop_name, nexus_id, game_version_hash, priority,
                    # enabled) land on the right row. Compound imports
                    # create sibling rows AFTER the primary; SELECT MAX(id)
                    # lands on the wrong one.
                    self._import_result_mod_id = msg.get("mod_id")
                    self._import_result_update_of = msg.get("update_of")
                elif msg.get("type") == "error":
                    _got_result[0] = True
                    self._import_result_name = path.stem
                    self._import_result_error = msg.get("msg", "Unknown error")
                    self._import_result_mod_id = None
                    self._import_result_update_of = None
                    # Script-consent refusal (audit C1/import): the
                    # worker refused to execute a dropped script.
                    # Capture the marker so _on_finished can show the
                    # confirm prompt and re-dispatch with consent.
                    self._import_script_consent = msg.get(
                        "needs_script_consent")

        def _on_finished(exit_code, exit_status):
            # Whichever drop's context is on the window, this import
            # ends with its own drop's (_drop_context_on_window).
            with _drop_context_on_window(self, drop):
                _handle_finished(exit_code, exit_status)

        def _handle_finished(exit_code, exit_status):
            if _finished_ran[0]:
                return
            _finished_ran[0] = True
            tip.setContent(tr("progress.completed"))
            tip.setState(True)
            proc.deleteLater()
            _workers = getattr(self, "_import_workers", None)
            if _workers is not None:
                _workers.discard(proc)
            self._active_worker = None
            self._active_progress = None

            # If the worker subprocess finished WITHOUT emitting a JSON
            # done/error line, the previous code only caught
            # QProcess.CrashExit and flowed a non-zero NormalExit into the
            # success branch, showing a fake "Import succeeded". GitHub
            # #193 (NixOS nxm import: file downloaded, progress shown,
            # nothing imported, no error) is exactly that silent failure.
            # _import_worker_exit_error surfaces both a crash and a
            # non-zero exit when no result was reported.
            from PySide6.QtCore import QProcess as _QProcess
            _exit_err = _import_worker_exit_error(
                exit_code,
                is_crash=(exit_status == _QProcess.CrashExit),
                had_result=_got_result[0],
            )
            if _exit_err and not getattr(self, '_import_result_error', None):
                self._import_result_error = _exit_err

            err = getattr(self, '_import_result_error', None)
            name = getattr(self, '_import_result_name', path.stem)

            if err:
                # Script-consent refusal (audit C1/import): the worker
                # refused to execute a script inside this drop. Ask the
                # user explicitly; on confirm, re-dispatch the SAME
                # import with the one-shot --allow-scripts flag.
                _script = getattr(self, '_import_script_consent', None)
                self._import_script_consent = None
                if _script:
                    box = look.warn(MessageBox(
                        tr("import.script_consent_title"),
                        tr("import.script_consent_body").format(
                            script=_script, mod=path.name),
                        self))
                    if box.exec():
                        if not hasattr(self, '_consented_script_paths'):
                            self._consented_script_paths = set()
                        self._consented_script_paths.add(str(path))
                        # Replay the per-import context that the first
                        # launch snapshot-and-CLEARED, so the consented
                        # relaunch keeps priority/enabled restore and
                        # variant context; also re-pass existing_mod_id
                        # so a script-mod update swaps deltas instead
                        # of creating a duplicate row (release-review
                        # finding 2, 2026-06-11). The relaunch replays
                        # it right before it launches, as an import of
                        # the same drop, which stays in use until then.
                        if drop is not None:
                            drop.relaunches += 1
                        QTimer.singleShot(100, functools.partial(
                            _relaunch_after_consent, self, path,
                            existing_mod_id, drop,
                            dict(getattr(proc, "_cdumm_ctx", None) or {})))
                        return
                    # Declined: fall through to the normal error path
                    # (the refusal message explains what happened).
                # A failed import must not leave the slot armed for
                # the next one's success cleanup (#485).
                _remove_pending_tmp(self)
                if not hasattr(self, '_import_errors'):
                    self._import_errors = []
                self._import_errors.append(f"{choice_title(path)}: {err}")
                # Store path for diagnostic analysis when errors are shown
                if not hasattr(self, '_failed_mod_paths'):
                    self._failed_mod_paths = {}
                self._failed_mod_paths[path.name] = (path, err)
                # Audit C8: the update flow parked the old mod under a
                # temp name instead of deleting it. The import failed,
                # so give the old mod its name back; the user keeps
                # their working install.
                _upd_mid = getattr(self, '_pending_update_remove_mid', None)
                if _upd_mid is not None:
                    try:
                        self._mod_manager.rename_mod(
                            _upd_mid,
                            getattr(self, '_pending_update_old_name', None)
                            or "Restored Mod")
                        logger.info(
                            "update-flow: import failed, restored old "
                            "mod %d", _upd_mid)
                    except Exception as _e:
                        logger.warning(
                            "update-flow: could not restore old mod "
                            "%d after failed import: %s", _upd_mid, _e)
                    self._pending_update_remove_mid = None
                    self._pending_update_old_name = None
                # The rest of the drop's context (snapshotted labels,
                # variant .asi list) ends here too, or the next
                # successful import takes it.
                _end_failed_import(self, path)
                QTimer.singleShot(100, self._process_next_import)
                return

            # ── Post-import actions (main thread, main DB connection) ──
            self._sync_db()

            # Audit C8: the new version imported successfully, NOW the
            # old parked row (deltas + sources) can go.
            _upd_mid = getattr(self, '_pending_update_remove_mid', None)
            # The old row's update status moves to the new row (pill
            # clear below) only if THIS drop's prompt parked it and it is
            # really gone. If removing it fails, it stays in the list and
            # keeps its own status. A row an earlier drop left parked is
            # still removed here, but its status isn't this import's.
            _replaced_mid = None
            if _upd_mid is not None:
                _done = _hand_over_companions(
                    self, _upd_mid,
                    getattr(self, '_import_result_mod_id', None),
                    getattr(self, '_pending_update_old_name', None))
                if _done.switch_on:
                    (getattr(proc, "_cdumm_ctx", None)
                     or {})["update_enabled"] = 1
                if not _done.state_goes_on:
                    # The old card's state went to the card its file is
                    # on now, which isn't the one restored below.
                    (getattr(proc, "_cdumm_ctx", None)
                     or {})["update_priority"] = None
                    self._pending_selected_labels = None
                try:
                    if _done.keep_old:
                        _keep_parked_row(self, _upd_mid, getattr(
                            self, '_pending_update_old_name', None))
                    else:
                        self._mod_manager.remove_mod(_upd_mid)
                    if not _done.keep_old and _upd_mid == (
                            getattr(proc, "_cdumm_ctx", None)
                            or {}).get("update_replaces_mid"):
                        _replaced_mid = _upd_mid
                    if not _done.keep_old:
                        logger.info(
                            "update-flow: removed old mod %d after "
                            "successful update import", _upd_mid)
                except Exception as _e:
                    logger.warning(
                        "update-flow: removing old mod %d failed: %s",
                        _upd_mid, _e)
                    _old_row_not_removed(self, _upd_mid, getattr(
                        self, '_pending_update_old_name', None))
                self._pending_update_remove_mid = None
                self._pending_update_old_name = None

            # Clean temp dirs from pre-checks
            _remove_pending_tmp(self)
            # Variant-picker pre-extract dir cleanup is DEFERRED until
            # AFTER the ASI install loop further down. The
            # `_pending_asi_from_variant` list holds paths INSIDE this
            # temp tree (Character Creator's CharacterCreatorHead.asi
            # being the canonical case) and deleting the tree here
            # would make every `p.exists()` check in the install loop
            # fall through, silently dropping the .asi. Capture the
            # path, clear the slot so concurrent imports cannot race
            # on it, and delete after the loop runs. Democles85 PR #86
            # (GitHub 2026-05-10).
            vtmp = getattr(self, '_pending_variant_cleanup', None)
            self._pending_variant_cleanup = None

            # Primary mod id captured from the worker's "done" message.
            # Compound imports (Lightsaber: CB + shop JSON siblings) write
            # MULTIPLE mod rows, so SELECT MAX(id) would land on the last
            # sibling, not the primary. Use the captured id when we have it;
            # only fall back to MAX(id) for legacy paths that don't plumb it.
            primary_mod_id = getattr(self, '_import_result_mod_id', None)

            def _primary_id():
                """Resolve the post-import target row via the shared
                _resolve_post_import_target_id helper, same prefer-
                list-over-MAX(id) logic the nxm:// flow needs."""
                max_row_id = None
                try:
                    row = self._db.connection.execute(
                        "SELECT MAX(id) FROM mods").fetchone()
                    max_row_id = row[0] if row else None
                except Exception:
                    pass
                return _resolve_post_import_target_id(
                    result_mod_id=primary_mod_id,
                    existing_mod_id=getattr(
                        self, '_last_existing_mod_id', None),
                    max_row_id=max_row_id,
                )

            # Resolve the target row ONCE, up front. Previously _pid
            # was only assigned inside conditional try blocks below,
            # so the pill-clear fallback (rename-and-drop update with
            # no nexus id in the filename) could hit an unbound _pid
            # NameError that a bare except swallowed.
            _pid = _primary_id()

            # The card with the mod's Nexus details. An update without the
            # file of the mod's own card reports the card its file went on;
            # the details stay on the mod's, or two cards would share one
            # Nexus id and the next download fit both.
            _home = getattr(self, '_import_result_update_of', None)
            if _home is None or self._db.connection.execute(
                    "SELECT 1 FROM mods WHERE id = ?",
                    (_home,)).fetchone() is None:
                _home = _pid
            # The card the picked options belong to: where the JSON file is
            # a part of the drop, the one that part is on.
            _pick_id = (mod_companions.card_with(
                self._db, _pid, mod_companions.JSON)
                if _is_drop_with_pick(path) else _pid)

            # Post-import: game version stamp
            try:
                from cdumm.engine.version_detector import detect_game_version
                ver = detect_game_version(self._game_dir)
                if ver and _pid is not None:
                    self._db.connection.execute(
                        "UPDATE mods SET game_version_hash = ? WHERE id = ?",
                        (ver, _pid))
                    self._db.connection.commit()
            except Exception:
                pass

            # Per-launch context snapshot (see _launch_import_worker):
            # reads pull from this dict, not self.<attr>, so concurrent
            # swap/update launches can't clobber our values.
            _ctx = getattr(proc, "_cdumm_ctx", {}) or {}

            # Post-import: NexusMods mod ID from filename. Nested-variant
            # mods land at a leaf like 'Human' which never carries the
            # Nexus id, parse from the ORIGINAL dropped archive
            # (Character Creator-837-4-2-1776536785.zip) when available.
            _orig_for_nexus = _ctx.get("original_drop_path")
            if _orig_for_nexus is not None:
                _nexus_stem = (_orig_for_nexus.stem
                               if _orig_for_nexus.is_file()
                               else _orig_for_nexus.name)
            else:
                _nexus_stem = path.stem
            nexus_id, nexus_file_ver = _parse_nexus_filename(_nexus_stem)
            # nxm:// downloads know the mod id from the URL (#379).
            nexus_id = _pop_nxm_mod_id(self, path) or nexus_id
            if nexus_id:
                try:
                    if _pid is not None:
                        # Also refresh mods.version to the file we just
                        # installed. Without this, an in-app update moved
                        # nexus_real_file_id to the new file but left
                        # version at the OLD value, so the update check's
                        # self-correction saw version disagree with the
                        # latest file and re-flagged the mod as outdated on
                        # every launch even though it was current. The
                        # multi-variant re-import path already does this;
                        # the direct-update path did not. (Faisal 2026-06-08)
                        if nexus_file_ver:
                            self._db.connection.execute(
                                "UPDATE mods SET nexus_mod_id = ?, "
                                "nexus_file_id = ?, version = ? WHERE id = ?",
                                (nexus_id, nexus_file_ver, nexus_file_ver,
                                 _home))
                        else:
                            self._db.connection.execute(
                                "UPDATE mods SET nexus_mod_id = ?, "
                                "nexus_file_id = ? WHERE id = ?",
                                (nexus_id, nexus_file_ver, _home))
                        self._db.connection.commit()
                        logger.info("Stored NexusMods ID: mod=%d file=%s",
                                    nexus_id, nexus_file_ver)
                except Exception:
                    pass

            # Persist the real numeric file_id when an nxm:// download
            # provided it. This is what enables the file_updates chain
            # walk on subsequent update checks (no more "downloaded
            # the wrong variant" bugs).
            real_file_id = None
            if hasattr(self, '_nexus_real_file_id_map'):
                real_file_id = self._nexus_real_file_id_map.pop(
                    str(path), None)
            if real_file_id:
                try:
                    if _pid is not None:
                        self._db.connection.execute(
                            "UPDATE mods SET nexus_real_file_id = ? "
                            "WHERE id = ?",
                            (int(real_file_id), _home))
                        self._db.connection.commit()
                        logger.info(
                            "Stored Nexus real file_id=%d on row %d",
                            int(real_file_id), _home)
                except Exception as e:
                    logger.debug(
                        "Failed to store nexus_real_file_id: %s", e)

            # Invalidate the cached "outdated" entry for this mod's
            # nexus_mod_id so the red "Click To Update" pill turns
            # green immediately, instead of waiting up to 30 minutes
            # for the next background update check.
            #
            # Faisal 2026-05-11 robustness: when the dropped filename
            # does not parse a nexus_id (user dragged a renamed file,
            # or a non-Nexus build) but the existing row already had
            # nexus_mod_id stored from a prior import, fall back to
            # the row's stored value. Without this the pill stays RED
            # on every update-by-rename-and-drop until the next 30-min
            # poll, even though the row IS now on the latest. Mirrors
            # the fix in _store_nexus_metadata_on_row for variant mods.
            if hasattr(self, "_nexus_updates") and self._nexus_updates:
                effective_nid = nexus_id
                try:
                    if not effective_nid and _pid is not None:
                        row = self._db.connection.execute(
                            "SELECT nexus_mod_id FROM mods WHERE id = ?",
                            (_home,)).fetchone()
                        if row and row[0]:
                            effective_nid = int(row[0])
                except Exception as e:
                    logger.warning(
                        "pill-clear: nexus_mod_id lookup for row %s "
                        "failed: %s", _home, e)
                if effective_nid and _pid is not None:
                    try:
                        from cdumm.engine.nexus_api import (
                            clear_outdated_after_update,
                            mod_update_key,
                            move_update_status,
                        )
                        # clear_outdated_after_update(updates, key, new_version)
                        # clears this row's entry only; a sibling mod from
                        # the same Nexus page keeps its own. Pass the
                        # just-imported version (parsed from the
                        # Nexus filename, falls back to whatever local row
                        # has) so the GREEN pill carries an accurate
                        # version label.
                        new_ver = (nexus_file_ver or "").strip()
                        if not new_ver:
                            try:
                                row = self._db.connection.execute(
                                    "SELECT version FROM mods WHERE id = ?",
                                    (_home,)).fetchone()
                                new_ver = (row[0] if row and row[0] else "").strip()
                            except Exception:
                                new_ver = ""
                        if _replaced_mid is not None:
                            # The "Update Mod?" prompt imported this
                            # version as a new row and the old one
                            # (_replaced_mid) was removed above, so the
                            # old row's entry is this row's now.
                            self._nexus_updates = move_update_status(
                                self._nexus_updates,
                                mod_update_key(_replaced_mid),
                                mod_update_key(_home), int(effective_nid))
                        self._nexus_updates = clear_outdated_after_update(
                            self._nexus_updates, mod_update_key(_home), new_ver)
                        if hasattr(self, 'paz_mods_page'):
                            self.paz_mods_page.set_nexus_updates(
                                self._nexus_updates)
                        if hasattr(self, 'asi_plugins_page'):
                            try:
                                self.asi_plugins_page.set_nexus_updates(
                                    self._nexus_updates)
                            except AttributeError:
                                pass
                    except Exception as e:
                        logger.debug("pill-clear failed: %s", e)

            # Post-import: store original drop name + extract version
            try:
                mod_id = _primary_id()
                orig = _ctx.get("original_drop_path")
                drop_name = orig.name if orig else path.name
                # Nested-variant mods: append "||<rel>" so the cog can
                # identify which leaf is active and rewrite the mod's
                # name to the pretty archive name (otherwise the card
                # would read just the leaf folder name like "Human").
                variant_rel = _ctx.get("variant_leaf_rel")
                if variant_rel:
                    drop_name = f"{drop_name}||{variant_rel}"
                    try:
                        from cdumm.engine.import_handler import (
                            prettify_mod_name)
                        pretty = prettify_mod_name(
                            orig.stem if orig and orig.is_file()
                            else (orig.name if orig else path.name))
                        if pretty:
                            self._db.connection.execute(
                                "UPDATE mods SET name = ? WHERE id = ?",
                                (pretty, mod_id))
                    except Exception as _e:
                        logger.debug("variant rename failed: %s", _e)
                self._db.connection.execute(
                    "UPDATE mods SET drop_name = ? WHERE id = ?",
                    (drop_name, mod_id))
                # #187 (Balzhur): the import worker already wrote the
                # version from the mod's manifest into mods.version.
                # Resolve precedence via cdumm.engine.version_picker so
                # the rule lives in one place and is unit-tested.
                from cdumm.engine.version_picker import pick_post_import_version
                row = self._db.connection.execute(
                    "SELECT version FROM mods WHERE id = ?", (mod_id,)).fetchone()
                manifest_ver = (row[0] or "").strip() if row else ""
                nm_id = nexus_id
                if not nm_id:
                    try:
                        row = self._db.connection.execute(
                            "SELECT nexus_mod_id FROM mods WHERE id = ?",
                            (mod_id,)).fetchone()
                        if row and row[0]:
                            nm_id = int(row[0])
                    except Exception:
                        nm_id = None
                cached_ver: str | None = None
                if nm_id and mod_id is not None:
                    from cdumm.engine.nexus_api import mod_update_key
                    latest = getattr(self, "_nexus_updates", None) or {}
                    cached = latest.get(mod_update_key(mod_id))
                    raw = getattr(cached, "latest_version", "") if cached else ""
                    cached_ver = raw.strip() if raw else None
                new_ver = pick_post_import_version(
                    manifest_ver=manifest_ver,
                    orig_path=orig,
                    fallback_path=path,
                    nexus_cached_version=cached_ver,
                    get_drop_version=self._get_drop_version,
                )
                if new_ver is not None:
                    self._db.connection.execute(
                        "UPDATE mods SET version = ? WHERE id = ?",
                        (new_ver, mod_id))
                if _home != mod_id and not nexus_file_ver:
                    # The update check compares the version of that card.
                    self._db.connection.execute(
                        "UPDATE mods SET version = COALESCE((SELECT version "
                        "FROM mods WHERE id = ?), version) WHERE id = ?",
                        (mod_id, _home))
                self._db.connection.commit()
            except Exception:
                pass

            # Adjacent to Faisal NPC Trust Gain bug 2026-05-03: the
            # apply fingerprint hashes mod_deltas paths (not contents),
            # so a re-import that overwrites delta files in place
            # produces the same hash and Apply fast-paths 'Already up
            # to date'. Bust it after every successful import so the
            # new mod content actually lands.
            try:
                from cdumm.engine.apply_engine import (
                    invalidate_apply_fingerprint)
                if self._game_dir is not None:
                    invalidate_apply_fingerprint(self._game_dir)
            except Exception as _e:
                logger.debug(
                    "post-import: invalidate_apply_fingerprint failed: %s",
                    _e)

            # Post-import: configurable flag + source path
            cfg_src = _ctx.get("configurable_source")
            if cfg_src:
                try:
                    mod_id = _pick_id
                    if mod_id is not None:
                        self._db.connection.execute(
                            "UPDATE mods SET configurable = 1, source_path = ? WHERE id = ?",
                            (cfg_src, mod_id))
                        self._db.connection.commit()
                        labels = _ctx.get("configurable_labels")
                        if labels:
                            # Use the upsert helper so any previously-
                            # saved custom_values on this mod_config row
                            # survive. INSERT OR REPLACE here would
                            # delete and recreate the row with only
                            # selected_labels, wiping custom_values.
                            from cdumm.engine.variant_handler import (
                                _persist_selected_labels)
                            _persist_selected_labels(
                                self._db, mod_id, labels)
                            self._db.connection.commit()
                except Exception:
                    pass

            # Post-import: restore update state (priority/enabled/group).
            # #161: the user's folder group_id must be re-applied too --
            # the old row is dup-removed on update, so without this the
            # mod silently falls out of its group after every update.
            upri = _ctx.get("update_priority")
            if upri is not None:
                try:
                    mod_id = _primary_id()
                    if mod_id is not None:
                        _write_update_state(
                            self, "UPDATE mods SET priority = ?, enabled = ?, "
                            "group_id = ? WHERE id = ?",
                            (upri, _ctx.get("update_enabled") or 0,
                             _ctx.get("update_group_id"), mod_id))
                except Exception:
                    pass

            # Post-import: restore selected_labels (variant/preset picks)
            # that were snapshotted BEFORE the dup-remove ran. See Bug 34:
            # click-to-update would wipe users' picks because the old row
            # was cascade-deleted before the new one could inherit them.
            snap = getattr(self, '_pending_selected_labels', None)
            if snap:
                try:
                    _pid = _pick_id
                    if _pid is not None:
                        import json as _json
                        cur = self._db.connection.execute(
                            "SELECT selected_labels FROM mod_config "
                            "WHERE mod_id = ?", (_pid,)).fetchone()
                        available = set()
                        if cur and cur[0]:
                            try:
                                available = set(
                                    _json.loads(cur[0]).keys())
                            except Exception:
                                available = set()
                        if not available:
                            available = set(snap.keys())
                        _restore_selected_labels(
                            self._db, _pid, snap, available)
                except Exception as _e:
                    logger.debug("restore preset labels failed: %s", _e)
                self._pending_selected_labels = None

            # Bug #14: clear any scratch state that didn't come through
            # import_context (nexus_real_file_id_map entry, etc.) so the
            # next import doesn't inherit stale values.
            _clear_pending_post_import_state(self, path)

            # Install staged ASI files from mixed ZIP import
            asi_staged = getattr(self, '_import_result_asi_staged', [])
            # Character Creator style: top-level .asi alongside variant
            # folders. The variant picker detects them and stashes them
            # here so they install alongside whichever gender/race was
            # picked.
            variant_asi = getattr(self, '_pending_asi_from_variant', None)
            if variant_asi:
                asi_staged = list(asi_staged) + [str(p) for p in variant_asi]
                self._pending_asi_from_variant = None
            asi_count = 0
            if asi_staged:
                try:
                    from cdumm.asi.asi_manager import AsiManager, asi_supported
                    _asi_mgr = AsiManager(self._game_dir / "bin64")
                    from cdumm.asi.asi_manager import _stem_from_installed
                    from cdumm.engine.import_handler import (
                        gather_loose_loaders)
                    from pathlib import Path as _P
                    _staging_parents = {_P(a).parent for a in asi_staged}
                    try:
                        if not asi_supported(self._game_dir):
                            # The native macOS game can't load these: copy
                            # nothing, and say so.
                            _asi_refused = [
                                _P(a).name for a in asi_staged
                                if _stem_from_installed(_P(a).name)]
                            if _asi_refused:
                                self._warn_asi_unsupported(_asi_refused)
                        else:
                            # One install for the whole import, as the batch
                            # route does, so the mod gets one record and its
                            # next version finds all its plugins there.
                            # GitHub #120 OneBluePumpkin: .addon64 ReShade
                            # add-ons land in bin64 the same way.
                            _stage, _asi_skipped = gather_loose_loaders(
                                asi_staged, self._deltas_dir)
                            if _stage is not None:
                                _staging_parents.add(_stage)
                                _put = _asi_mgr.install(_stage)
                                asi_count = sum(
                                    _stem_from_installed(n) is not None
                                    for n in _put)
                                _record_asi_version(
                                    self, _ctx.get("original_drop_path")
                                    or path, _put)
                                _asi_skipped += _asi_mgr.last_notes
                            if _asi_skipped:
                                self._warn_asi_skipped(_asi_skipped)
                        logger.info(
                            "Installed %d loose-loader plugin(s) from "
                            "mixed ZIP", asi_count)
                    finally:
                        # Clean up the per-import staging subdir(s) so they
                        # don't pile up under deltas_dir/_asi_staging/.
                        import shutil as _sh
                        for parent in _staging_parents:
                            if parent.exists() and parent.parent.name == "_asi_staging":
                                _sh.rmtree(parent, ignore_errors=True)
                except Exception as e:
                    logger.warning("Failed to install staged ASI files: %s", e)

            # Variant-picker pre-extract tree is now safe to remove
            # (the ASI install loop above no longer needs the staged
            # paths). Deferred from the early-cleanup section near the
            # top of _on_finished so `_pending_asi_from_variant` can
            # still see real files when it runs.
            if vtmp is not None:
                import shutil
                shutil.rmtree(str(vtmp), ignore_errors=True)

            self._refresh_all()
            if asi_count > 0:
                InfoBar.success(
                    title=tr("main.import_complete"),
                    content=tr("main.import_success_asi", name=name,
                               n=asi_count),
                    duration=4000, position=InfoBarPosition.TOP, parent=self)
            else:
                InfoBar.success(
                    title=tr("main.import_complete"),
                    content=tr("main.import_success", name=name),
                    duration=4000, position=InfoBarPosition.TOP, parent=self)
            # Surface non-fatal info banner from the importer so the
            # user sees partial-skip warnings (multi-file mods that
            # imported with some files dropped) without it being
            # treated as an error. Round-9 systematic-debugging fix.
            _info = getattr(self, '_import_result_info', None)
            if _info:
                InfoBar.warning(
                    title=tr("main.import_complete"),
                    content=localize(_info), duration=10000,
                    position=InfoBarPosition.TOP, parent=self)
                self._import_result_info = None
            self._log_activity("import", tr("activity.msg_imported_mod", name=name))
            QTimer.singleShot(100, self._process_next_import)

        def _on_stderr():
            data = proc.readAllStandardError().data().decode("utf-8", errors="replace")
            if data.strip():
                logger.info("Import worker stderr: %s", data.strip()[:500])

        proc.readyReadStandardOutput.connect(_on_stdout)
        proc.readyReadStandardError.connect(_on_stderr)
        proc.finished.connect(_on_finished)

        # Stall watchdog mirrored from _run_qprocess. Without this the
        # import can hang forever (silent 7z deadlock, infinite-loop in
        # an inner archive scan, etc.) and the user sees a frozen
        # progress tip with no way out. Round 4 GUI/worker audit catch.
        # Threshold is much more lenient than apply (30 min vs 3 min)
        # because real-world huge mods, like Ny4tsuru's 50k-file audio
        # pack and srimk's Traduction-Francais voice mod, can spend
        # well over five minutes inside a single zip-extract or PAMT-
        # scan stage that does not emit per-file progress events.
        # 30 min is enough headroom for the 50k-file case verified on
        # Nexus 2026-05-09 and still kills genuinely hung subprocesses
        # in a reasonable window. If a future mod legitimately needs
        # more than this, the right answer is a worker-side heartbeat,
        # not raising the threshold further.
        import time as _time
        from PySide6.QtCore import QTimer as _QTimer
        IMPORT_STALL_THRESHOLD_S = 1800
        _wd_state = {"last_activity": _time.time(), "killed": False}
        _wd_orig_on_stdout = _on_stdout

        def _on_stdout_with_wd():
            _wd_state["last_activity"] = _time.time()
            _wd_orig_on_stdout()
        try:
            proc.readyReadStandardOutput.disconnect(_on_stdout)
        except (RuntimeError, TypeError):
            pass
        proc.readyReadStandardOutput.connect(_on_stdout_with_wd)

        watchdog = _QTimer(self)
        watchdog.setInterval(5000)

        def _on_wd_tick():
            if _wd_state["killed"]:
                return
            elapsed = _time.time() - _wd_state["last_activity"]
            if elapsed > IMPORT_STALL_THRESHOLD_S and proc.state() != 0:
                _wd_state["killed"] = True
                watchdog.stop()
                logger.error(
                    "Import watchdog: no progress for %ss, killing PID %s",
                    int(elapsed), proc.processId())
                proc.kill()
                self._import_result_error = (
                    f"Import stalled for over {IMPORT_STALL_THRESHOLD_S}s "
                    f"with no progress and was stopped. Drop the mod "
                    f"again, or open it in 7-Zip first to verify the "
                    f"archive isn't corrupt."
                )
        watchdog.timeout.connect(_on_wd_tick)
        # Stop watchdog when proc finishes
        proc.finished.connect(lambda *_: watchdog.stop())

        def _on_proc_error(err):
            # Qt never emits finished() after FailedToStart, so route
            # the failure through the normal finished cleanup manually
            # (otherwise _active_worker never clears and the app
            # stays Busy until restart. Every other ProcessError is
            # followed by finished() and needs no handling here.
            from PySide6.QtCore import QProcess as _QProcess
            if err != _QProcess.ProcessError.FailedToStart:
                return
            if _finished_ran[0]:
                return
            logger.error("Import worker failed to start: %s", exe)
            watchdog.stop()
            _got_result[0] = True
            self._import_result_name = path.stem
            self._import_result_error = (
                f"Import worker process failed to start ({exe}). "
                "Antivirus may be blocking it, or the file is "
                "missing.")
            self._import_result_mod_id = None
            _on_finished(-1, _QProcess.ExitStatus.NormalExit)

        proc.errorOccurred.connect(_on_proc_error)

        _probe_console_state("before proc.start(exe, args)")
        proc.start(exe, args)
        _probe_console_state("after proc.start(exe, args)")
        watchdog.start()
        logger.info("Import QProcess started: PID %s exe=%s args=%s",
                     proc.processId(), exe, args)

    def _install_reshade_pack(self, path: Path) -> None:
        """Install a dropped ReShade preset / preset pack through the
        ReShade page, which reports the outcome and lists the pack."""
        page = getattr(self, "reshade_page", None)
        if page is None:
            logger.warning("ReShade preset pack %s dropped before the "
                           "ReShade page exists", path.name)
            return
        page.install_pack(path)

    def _install_asi_mod(self, path: Path, asi_mgr=None) -> None:
        """Install an ASI mod by copying .asi/.ini files to bin64/."""
        import shutil
        import tempfile

        from cdumm.asi.asi_manager import asi_supported
        if not asi_supported(self._game_dir):
            from cdumm.asi.asi_manager import AsiManager as _Am
            self._warn_asi_unsupported(
                _Am.loose_loader_names(path) or [path.name])
            return
        if asi_mgr is None:
            from cdumm.asi.asi_manager import AsiManager
            asi_mgr = AsiManager(self._game_dir / "bin64")

        if not asi_mgr.has_loader():
            InfoBar.warning(
                title=tr("infobar.asi_loader_missing"),
                content=tr("main.no_asi_loader"),
                duration=8000, position=InfoBarPosition.TOP, parent=self)

        # Extract archive if needed
        if path.is_file() and path.suffix.lower() == ".zip":
            import zipfile
            from cdumm.engine.safe_extract import safe_extract_zip
            tmp = tempfile.mkdtemp(prefix="cdumm_asi_")
            try:
                with zipfile.ZipFile(path) as zf:
                    safe_extract_zip(zf, tmp)
                path = Path(tmp)
            except Exception as e:
                logger.error("Failed to extract ASI zip: %s", e)
                shutil.rmtree(tmp, ignore_errors=True)
                self._note_import_error(path, e)
                return
        elif path.is_file() and path.suffix.lower() == ".7z":
            tmp = tempfile.mkdtemp(prefix="cdumm_asi_")
            try:
                import py7zr
                from cdumm.engine.safe_extract import safe_extract_7z
                with py7zr.SevenZipFile(path, 'r') as zf:
                    safe_extract_7z(zf, tmp)
                path = Path(tmp)
            except Exception as e:
                logger.error("Failed to extract ASI 7z: %s", e)
                shutil.rmtree(tmp, ignore_errors=True)
                self._note_import_error(path, e)
                return

        installed = asi_mgr.install(path)
        if asi_mgr.last_notes:
            self._warn_asi_skipped(asi_mgr.last_notes)
        if installed:
            # Save version sidecar from original drop path
            orig = getattr(self, '_original_drop_path', path)
            drop_ver = self._get_drop_version(orig)
            if drop_ver:
                from cdumm.asi.asi_manager import _resolve_version_filename
                bin64 = self._game_dir / "bin64"
                for asi_name in installed:
                    ver_filename = _resolve_version_filename(asi_name)
                    if ver_filename is None:
                        continue
                    ver_file = bin64 / ver_filename
                    try:
                        ver_file.write_text(drop_ver, encoding='utf-8')
                    except Exception:
                        pass

            # Store version in asi_plugin_state DB
            self._store_asi_version(orig, installed)

            from cdumm.asi.asi_manager import summarize_installed
            InfoBar.success(
                title=tr("infobar.asi_installed"),
                content=tr("infobar.asi_installed_msg",
                           files=summarize_installed(installed)),
                duration=5000, position=InfoBarPosition.TOP, parent=self)
            logger.info("ASI install success: %s", installed)
            self._warn_asi_build_specific()
            # Refresh ASI page
            if hasattr(self, 'asi_plugins_page'):
                self.asi_plugins_page.refresh()
        elif not asi_mgr.last_skipped:
            InfoBar.warning(
                title=tr("main.no_asi_files"), content=tr("main.no_asi_files_msg"),
                duration=5000, position=InfoBarPosition.TOP, parent=self)

    def _warn_asi_unsupported(self, names) -> None:
        """Say which ASI plugins / ReShade addons a drop skipped because the
        native macOS game can't load them (AsiManager.install refuses
        there, and nothing was copied). The rest of the mod, if any,
        imports as usual."""
        shown = sorted({Path(n).name for n in names})
        if not shown:
            return
        logger.info("ASI not installed on the native macOS game: %s", shown)
        InfoBar.warning(
            title=tr("asi.macos_unavailable_title"),
            content=tr("asi.macos_skipped", names=", ".join(shown)),
            duration=10000, position=InfoBarPosition.TOP, parent=self)

    def _warn_asi_skipped(self, skipped) -> None:
        """Say what AsiManager.install has to tell (``last_notes``): the
        files it didn't copy into bin64, grouped by why (readme, an existing
        game file, one the user changed, a loader already present, ...), and
        those that replaced another version other plugins came with."""
        by_reason: dict[str, list[str]] = {}
        for name, why in skipped:
            names = by_reason.setdefault(why, [])
            if name not in names:
                names.append(name)
        if not by_reason:
            return
        logger.info("ASI install notes: %s", by_reason)

        def _short(names: list[str]) -> str:
            more = f" (+{len(names) - 5})" if len(names) > 5 else ""
            return ", ".join(names[:5]) + more

        from cdumm.asi.asi_manager import NOTE_REPLACED
        replaced = by_reason.pop(NOTE_REPLACED, [])
        parts = [f"{_short(names)} ({tr(f'asi.skip_reason_{why}')})"
                 for why, names in by_reason.items()]
        content = []
        if parts:
            content.append(tr("asi.skipped_msg", details="; ".join(parts)))
        if replaced:
            content.append(tr("asi.replaced_msg", files=_short(replaced)))
        InfoBar.warning(
            title=tr("asi.skipped_title" if parts else "asi.replaced_title"),
            content=" ".join(content),
            duration=12000, position=InfoBarPosition.TOP, parent=self)

    def _warn_asi_build_specific(self) -> None:
        """Say that an ASI plugin is tied to one game build, and which is installed.

        GitHub #435 (woowoots), correcting #429. The first version of this
        note said most ASI plugins target the Steam exe and to look for a
        Game Pass build. That was wrong, and the reporter was right to
        push back on it. QuickSlotLockFilter refused with:

            exe size differs from build 1.0.0.2850

        and it refuses that way on ANY exe that is not the one it was
        built for. A Steam install here reports FileVersion 1.0.0.2976,
        so the same plugin would refuse here too. The store the game came
        from was never the cause; the game having moved on from the build
        the plugin was made for is.

        So the note is shown for every ASI install, not just Store ones,
        and it names the installed build so it can be compared against
        whatever the mod page asks for. It also points at the plugin's own
        log in bin64, which is where QuickSlotLockFilter had written the
        reason all along and where nothing in CDUMM had pointed.

        Advice, not a refusal: the copy into bin64 has already succeeded,
        and plugins that do not pin a build (Character Creator) are
        unaffected.
        """
        try:
            from cdumm.engine.version_detector import read_exe_file_version
            build = read_exe_file_version(
                self._game_dir / "bin64" / "CrimsonDesert.exe"
                if self._game_dir else None)
        except Exception:                                  # noqa: BLE001
            build = None
        content = (tr("infobar.asi_build_specific_msg", build=build)
                   if build else tr("infobar.asi_build_specific_msg_nobuild"))
        InfoBar.warning(
            title=tr("infobar.asi_build_specific"),
            content=content,
            duration=12000, position=InfoBarPosition.TOP, parent=self)
        logger.info("ASI installed; build-specific note shown (game build %s)",
                    build or "unknown")

    def _store_asi_version(self, source_path: Path, installed_files: list[str]) -> None:
        """Extract version + NexusMods mod_id from the drop path and store them
        on each installed ASI plugin row in asi_plugin_state."""
        if not self._db:
            return
        version = _record_asi_version(self, source_path, installed_files)
        # Parse NexusMods mod_id from the drop filename (used for update checks)
        try:
            stem = source_path.name if source_path.is_dir() else source_path.stem
            nexus_id, _ = _parse_nexus_filename(stem)
        except Exception:
            nexus_id = None
        # An nxm:// install already knows its mod id from the URL, and
        # that beats anything the filename does or doesn't say (#379).
        nexus_id = _pop_nxm_mod_id(self, source_path) or nexus_id
        # Bug 35: pick up the real numeric Nexus file_id if this install
        # came through the nxm:// flow. _nexus_real_file_id_map is
        # keyed on the original drop path; look it up and pop so a
        # later import doesn't inherit the value.
        real_file_id = 0
        try:
            nrf = getattr(self, "_nexus_real_file_id_map", None)
            if isinstance(nrf, dict):
                real_file_id = int(nrf.pop(str(source_path), 0) or 0)
        except Exception:
            real_file_id = 0
        if not version and not nexus_id and not real_file_id:
            return
        from cdumm.asi.asi_manager import _stem_from_installed
        from cdumm.asi.plugin_version import name_on_disk
        # Every plugin this install put in bin64. The rename cleanup
        # below must never treat one of them as the stale predecessor
        # of another: an archive shipping two .asi files used to lose
        # the first one when the second was recorded.
        this_install = {
            name_on_disk(self._game_dir / "bin64", n)
            for n in (_stem_from_installed(f) for f in installed_files)
            if n is not None}
        for plugin_name in sorted(this_install):
            try:
                # Always INSERT OR IGNORE first so a row exists, then UPDATE
                # the individual columns only when we have real values. The
                # version is stored already.
                self._db.connection.execute(
                    "INSERT OR IGNORE INTO asi_plugin_state (name) VALUES (?)",
                    (plugin_name,))
                if nexus_id:
                    self._db.connection.execute(
                        "UPDATE asi_plugin_state SET nexus_mod_id = ? WHERE name = ?",
                        (nexus_id, plugin_name))
                if real_file_id:
                    # Bug 35: persist the actual Nexus file_id so the
                    # next update check walks the file_updates chain
                    # for this ASI plugin instead of the fragile name
                    # match.
                    self._db.connection.execute(
                        "UPDATE asi_plugin_state SET nexus_real_file_id = ? "
                        "WHERE name = ?",
                        (real_file_id, plugin_name))
                self._db.connection.commit()
                logger.info(
                    "Stored ASI metadata: %s version=%s nexus_mod_id=%s "
                    "real_file_id=%s",
                    plugin_name, version, nexus_id, real_file_id or None)

                # Author-renamed-asi cleanup: when the new file is named
                # differently from the prior version (e.g. the author
                # baked the version into the filename, EnhancedFlight.asi
                # -> EnhancedFlightv31.asi), the old .asi is still in
                # bin64/ AND its asi_plugin_state row still says
                # outdated. Game would load BOTH at startup. Delete the
                # stale prior file + DB row.
                if nexus_id:
                    try:
                        stale_rows = [
                            r for r in self._db.connection.execute(
                                "SELECT name FROM asi_plugin_state "
                                "WHERE nexus_mod_id = ? AND name != ?",
                                (nexus_id, plugin_name)).fetchall()
                            if name_on_disk(self._game_dir / "bin64", r[0])
                            not in this_install]
                        for (old_name,) in stale_rows:
                            bin64_dir = self._game_dir / "bin64"
                            # Sweep every variant the old plugin could
                            # have on disk: enabled (.asi), disabled
                            # (.asi.disabled, from the right-click
                            # Disable action), companion .ini, and
                            # companion .ini.disabled. Without this
                            # the page's scan() picks up the .disabled
                            # variant and renders a ghost card.
                            stale_paths = [
                                bin64_dir / f"{old_name}.asi",
                                bin64_dir / f"{old_name}.asi.disabled",
                                bin64_dir / f"{old_name}.ini",
                                bin64_dir / f"{old_name}.ini.disabled",
                                bin64_dir / f"{old_name}.version",
                            ]
                            for stale in stale_paths:
                                try:
                                    if stale.exists():
                                        stale.unlink()
                                        logger.info(
                                            "ASI rename cleanup: removed "
                                            "stale %s", stale.name)
                                except OSError as oe:
                                    logger.warning(
                                        "ASI rename cleanup: could not "
                                        "remove %s: %s", stale, oe)
                            self._db.connection.execute(
                                "DELETE FROM asi_plugin_state "
                                "WHERE name = ?",
                                (old_name,))
                            logger.info(
                                "ASI rename cleanup: removed stale "
                                "asi_plugin_state row %r", old_name)
                        if stale_rows:
                            self._db.connection.commit()
                    except Exception as cleanup_err:
                        logger.warning(
                            "ASI rename cleanup failed: %s", cleanup_err)
            except Exception as e:
                logger.warning("Failed to store ASI metadata: %s", e)

        # Mirror the PAZ post-import pill clear: when an ASI plugin
        # update completes the in-memory _nexus_updates dict still
        # marks the mod as outdated, so the pill stays red until the
        # next 30-min background check. Flip it to GREEN now using
        # the version we just stored.
        if nexus_id and getattr(self, "_nexus_updates", None):
            try:
                from cdumm.engine.nexus_api import (
                    asi_update_key,
                    clear_outdated_after_update,
                )
                new_ver = (version or "").strip()
                # Only the plugins this install wrote: a PAZ mod or
                # another plugin from the same Nexus page keeps its
                # own entry.
                for plugin_name in this_install:
                    self._nexus_updates = clear_outdated_after_update(
                        self._nexus_updates, asi_update_key(plugin_name),
                        new_ver)
                if hasattr(self, 'asi_plugins_page'):
                    try:
                        self.asi_plugins_page.set_nexus_updates(
                            self._nexus_updates)
                    except AttributeError:
                        pass
                if hasattr(self, 'paz_mods_page'):
                    try:
                        self.paz_mods_page.set_nexus_updates(
                            self._nexus_updates)
                    except AttributeError:
                        pass
            except Exception as e:
                logger.debug("ASI pill-clear failed: %s", e)

    @staticmethod
    def _get_drop_version(path: Path) -> str:
        """Extract version string from a dropped mod (modinfo.json, JSON patch, or folder name)."""
        import re
        # Try modinfo.json
        try:
            from cdumm.engine.import_handler import _read_modinfo
            if path.is_dir():
                info = _read_modinfo(path)
                if info and info.get("version"):
                    return info["version"]
        except Exception:
            pass
        # Try JSON patch version field
        try:
            from cdumm.engine.json_patch_handler import detect_json_patch
            target = path
            if path.is_dir():
                jsons = list(path.glob("*.json"))
                if jsons:
                    target = jsons[0]
            if target.suffix.lower() == ".json":
                jp = detect_json_patch(target)
                if jp and jp.get("version"):
                    return jp["version"]
        except Exception:
            pass
        # Try NexusMods filename format: "ModName-1181-1-1776169023"
        # The file version part is between mod_id and timestamp
        nexus_id, nexus_ver = _parse_nexus_filename(_drop_name(path))
        if nexus_id and nexus_ver:
            return nexus_ver

        # Try "vN.N.N" or "vN" pattern in folder/file name
        name = _drop_name(path)
        match = re.search(r'[vV](\d+(?:\.\d+)*)', name)
        if match:
            return match.group(1)
        return ""

    def _store_nexus_metadata_on_row(self, mod_id: int,
                                       drop_path: Path,
                                       replaced_mid: int | None = None,
                                       ) -> None:
        """Persist `nexus_mod_id`, `nexus_file_id`, `nexus_real_file_id`
        on a mod row by parsing the drop filename and consuming the
        nxm:// real-file-id map.

        The QProcess-worker path does this inline in `_on_finished`.
        Variant imports run in-process (no worker) so they need an
        explicit metadata-storage step, otherwise the resulting row
        keeps `nexus_mod_id=NULL` and the pill shows grey/no entry on
        the next update check.

        ``replaced_mid`` is the row the caller's own "Update Mod?"
        prompt parked for this import to replace; that row's update
        status moves to ``mod_id``. None (no prompt) moves nothing.
        """
        if not self._db or not mod_id:
            return
        try:
            nexus_id, nexus_file_ver = _parse_nexus_filename(drop_path.stem)
        except Exception:
            nexus_id, nexus_file_ver = None, ""
        # nxm:// downloads know the mod id from the URL (#379).
        nexus_id = _pop_nxm_mod_id(self, drop_path) or nexus_id
        real_file_id = None
        if hasattr(self, "_nexus_real_file_id_map"):
            real_file_id = self._nexus_real_file_id_map.pop(
                str(drop_path), None)
        try:
            if nexus_id:
                self._db.connection.execute(
                    "UPDATE mods SET nexus_mod_id = ?, nexus_file_id = ? "
                    "WHERE id = ?",
                    (int(nexus_id), nexus_file_ver, int(mod_id)))
            if real_file_id:
                self._db.connection.execute(
                    "UPDATE mods SET nexus_real_file_id = ? WHERE id = ?",
                    (int(real_file_id), int(mod_id)))
            if nexus_id or real_file_id:
                self._db.connection.commit()
                logger.info(
                    "Stored Nexus metadata on variant mod_id=%d: "
                    "nexus_mod_id=%s file_ver=%s real_file_id=%s",
                    mod_id, nexus_id, nexus_file_ver, real_file_id)
        except Exception as e:
            logger.debug(
                "Failed to store Nexus metadata for variant mod %d: %s",
                mod_id, e)

        # Faisal 2026-05-11: a configurable mod re-imported via the
        # picker (variant + multi-variant paths above all flow through
        # here) used to leave the "Click To Update" pill RED until the
        # next 30-min Nexus poll. We just persisted the new version on
        # the row, so the cached _nexus_updates entry for this mod is
        # now stale. Clear it in-memory and re-render so the pill goes
        # GREEN immediately, matching the dedup-skip path at line ~3647
        # that already does this for same-version skips.
        try:
            # Use the row's own nexus_mod_id (the existing row may have
            # had one even when this drop's filename did not parse).
            row = self._db.connection.execute(
                "SELECT nexus_mod_id, version FROM mods WHERE id = ?",
                (int(mod_id),)).fetchone()
            row_nid = row[0] if row else None
            row_ver = (row[1] if row and row[1] else "")
            if (row_nid
                    and getattr(self, "_nexus_updates", None)):
                from cdumm.engine.nexus_api import (
                    clear_outdated_after_update,
                    mod_update_key,
                    move_update_status,
                )
                # After the "Update Mod?" prompt this is a new row, and
                # the row it replaces still holds the entry. Only the
                # caller knows that row: the window's parked-row slot
                # can still name a row an earlier drop parked.
                if replaced_mid is not None:
                    self._nexus_updates = move_update_status(
                        self._nexus_updates, mod_update_key(replaced_mid),
                        mod_update_key(mod_id), int(row_nid))
                self._nexus_updates = clear_outdated_after_update(
                    self._nexus_updates,
                    mod_update_key(mod_id),
                    row_ver,
                )
                if hasattr(self, "paz_mods_page"):
                    self.paz_mods_page.set_nexus_updates(
                        self._nexus_updates)
                if hasattr(self, "asi_plugins_page"):
                    try:
                        self.asi_plugins_page.set_nexus_updates(
                            self._nexus_updates)
                    except AttributeError:
                        pass
        except Exception as _e:
            logger.debug(
                "post-update pill clear failed for mod %d: %s",
                mod_id, _e)

    def _match_existing_by_name(self, downloaded_path: str | Path) -> int | None:
        """Return ``mods.id`` of an existing row whose name matches the
        download stem (exact, prettified), used by the nxm:// flow when
        the nexus_mod_id lookup misses because the existing row was
        imported as a local zip with no Nexus metadata.

        Only returns when there's exactly ONE exact-match row. Multiple
        matches mean the user already has duplicates; we don't try to
        guess which one to update. ``None`` means "no safe binding"
        and the caller imports as new.
        """
        if not self._mod_manager:
            return None
        from cdumm.engine.mod_matching import is_same_mod
        path = Path(downloaded_path) if not isinstance(
            downloaded_path, Path) else downloaded_path
        drop_name = path.stem
        # The drop is a Nexus filename like
        # 'CDInventoryExpander-56-2-7-1776xxx'. _find_existing_mod's
        # logic for stripping that prefix would be ideal, but the
        # parser handles it: prefer the parsed mod name, fall back
        # to the filename stem.
        try:
            from cdumm.engine.import_handler import _read_modinfo
            if path.is_dir():
                modinfo = _read_modinfo(path)
                if modinfo and modinfo.get("name"):
                    drop_name = modinfo["name"]
        except Exception:
            pass
        # A card that came with another one's archive (a .field.json next
        # to an overlay carries the same name) stands for that mod.
        # One file of the archive, by itself, stands for the card it is on.
        named = [m["id"] for m in self._mod_manager.list_mods()
                 if is_same_mod(drop_name, m["name"])]
        candidates = {mod_companions.primary_of(self._db, i) for i in named}
        if len(candidates) != 1:
            return None
        return mod_companions.update_target(self._db, named[0], path, named)

    def _find_existing_mod(self, path: Path) -> tuple[int, str, str] | None:
        """Check if a dropped mod matches an already-installed mod.

        Returns ``(mod_id, mod_name, match_level)`` where ``match_level``
        is ``"exact"`` (prettified names equal → default to Update) or
        ``"near"`` (Jaccard token overlap ≥ 0.6 → show Update / Add as
        new / Cancel). Returns ``None`` when no mod meets either bar.

        Replaces the earlier substring match which false-matched short
        names (e.g. ``"Infinite Stamina"``) against longer scoped names
        (``"Infinite Stamina (All Skills Horse Spirit)"``).
        """
        if not self._mod_manager:
            return None

        from cdumm.engine.mod_matching import is_same_mod, token_overlap_ratio

        drop_name = path.stem
        # Try to read mod name from modinfo.json or JSON patch
        try:
            from cdumm.engine.import_handler import _read_modinfo
            if path.is_dir():
                modinfo = _read_modinfo(path)
                if modinfo and modinfo.get("name"):
                    drop_name = modinfo["name"]
        except Exception:
            pass
        try:
            from cdumm.engine.json_patch_handler import detect_json_patch
            if path.suffix.lower() == ".json":
                jp = detect_json_patch(path)
                if jp and jp.get("name"):
                    drop_name = jp["name"]
        except Exception:
            pass

        mods = list(self._mod_manager.list_mods())
        # Prefer exact matches over near matches
        for level, fits in (
                ("exact", lambda n: is_same_mod(drop_name, n)),
                ("near", lambda n: token_overlap_ratio(drop_name, n) >= 0.6)):
            named = [m["id"] for m in mods if fits(m["name"])]
            if named:
                # The whole archive replaces the mod and every card that
                # came with it, one file of it only the card it is on.
                mid = mod_companions.update_target(
                    self._db, named[0], path, named)
                name = next((m["name"] for m in mods if m["id"] == mid), None)
                return (mid, name, level) if name is not None else None
        return None

    def _check_game_running(self) -> bool:
        """Check if Crimson Desert is running. Returns True if safe to proceed.

        Cross-platform: scans the live process list via psutil (already
        a CDUMM dependency). On Windows the binary is
        ``CrimsonDesert.exe``; on the native macOS Steam build the
        executable inside the .app bundle is ``CrimsonDesert_Steam``
        (lives at ``Crimson Desert/CrimsonDesert_Steam.app/Contents/
        MacOS/CrimsonDesert_Steam``). Match any known name regardless of
        host platform — psutil reports the leaf basename, so no extension
        matching is needed. Linux cuts that name to 15 characters, which
        is_game_process_name allows for. Sharing the names with game_monitor
        keeps the Apply-guard and Find Culprit in agreement (lwjiyuan, #299).

        Falls open: any error during the scan returns True so the user
        can still apply mods. The downside (mod apply during game run)
        is recoverable; a false-positive block isn't.
        """
        try:
            import psutil
        except Exception:
            return True
        try:
            from cdumm.engine.game_monitor import is_game_process_name
            for proc in psutil.process_iter(attrs=("name",)):
                try:
                    name = proc.info.get("name")
                except Exception:
                    continue
                if is_game_process_name(name):
                    look.warn(MessageBox(
                        "Game Is Running",
                        "Crimson Desert is currently running.\n\n"
                        "Please close the game before applying mods.",
                        self,
                    )).exec()
                    return False
        except Exception:
            pass  # If check fails, let the user proceed
        return True

    def _on_apply(self) -> None:
        """Apply all enabled mods via ApplyWorker on a background thread."""
        # What a batch uninstall wants removed belongs to this Apply alone.
        # Left behind by one that failed or never started, the next Apply
        # would remove mods the user has kept or turned back on since.
        pending = getattr(self, '_pending_removals', [])
        self._pending_removals = []
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return
        if not self._db or not self._game_dir:
            InfoBar.error(
                title=tr("main.not_ready"), content=tr("main.not_ready_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        # D1: refuse to apply while a detected game update is
        # outstanding. Applying on a stale snapshot is the root
        # cause of most "stuck at 2%" reports, patches land on
        # the wrong bytes because our vanilla baseline no longer
        # matches the live game.
        from cdumm.gui.apply_watchdog import (
            is_apply_blocked_by_live_game_change,
            is_apply_blocked_by_stale_snapshot,
        )
        stale = is_apply_blocked_by_stale_snapshot(self._startup_context)
        if not stale and self._game_dir:
            # The startup game_updated flag is a one-shot computed at
            # launch, so a Steam auto-update that lands mid-session
            # slips past it and the user patches onto a stale vanilla
            # baseline (crash on next launch, GitHub #307). Re-check the
            # live game fingerprint against the snapshot's here, using
            # the same detector the bug report and startup path use.
            try:
                from cdumm.engine.version_detector import detect_game_version
                from cdumm.storage.config import Config
                live_fp = detect_game_version(self._game_dir)
                snap_fp = (Config(self._db).get("game_version_fingerprint")
                           if self._db else None)
                if is_apply_blocked_by_live_game_change(
                        current_fingerprint=live_fp,
                        snapshot_fingerprint=snap_fp):
                    stale = True
                    logger.info(
                        "Apply blocked: live game fingerprint %s != "
                        "snapshot %s (mid-session game update, #307)",
                        live_fp, snap_fp)
            except Exception as e:
                logger.debug("live game-change apply check failed: %s", e)
        if stale:
            # GitHub #326: two different situations reach this point and
            # they need different advice. Either the game really did
            # change under us, or the last rescan couldn't read the game
            # version at all (antivirus or Steam holding the exe), which
            # leaves the OLD fingerprint stored and looks identical here.
            # Saying "the game was updated" in the second case is simply
            # false, and since #315 correctly stopped clearing the flag,
            # it is now the message that reliably appears.
            unread = not self._snapshot_stamped_version()
            InfoBar.error(
                title=tr("apply.version_unreadable_title" if unread
                         else "apply.rescan_required_title"),
                content=tr("apply.version_unreadable_body" if unread
                           else "apply.rescan_required_body"),
                duration=-1, position=InfoBarPosition.TOP, parent=self)
            return

        if not self._check_game_running():
            return

        logger.info("Apply requested")
        tip = self._make_state_tooltip(tr("apply.tip_in_progress"))

        def on_apply_done(msgs):
            # Check for errors
            errors = [m["msg"] for m in msgs if m.get("type") == "error"]
            if errors:
                self._sync_db()     # the cards may say why
                self._refresh_all()
                InfoBar.error(title=tr("main.apply_failed"),
                              content=localize(errors[-1]),
                              duration=-1, position=InfoBarPosition.TOP, parent=self)
                return
            # Soft warnings (mount-time fallback, empty overlay) surface
            # as InfoBar.warning so the user notices even when apply
            # technically succeeds. Task 1.2 + 1.3.
            warnings = [m["msg"] for m in msgs if m.get("type") == "warning"]
            # Byte-patch mods made for an older game version that CDUMM
            # holds no copy of: that version's tables may be on Steam
            # (steam_fetch).
            needs = [n for m in msgs if m.get("type") == "fetch_needs"
                     for n in m.get("needs") or []]
            if warnings:
                bar = InfoBar.warning(
                    title=tr("main.apply_warnings"),
                    content="\n".join(map(localize, warnings)),
                    orient=(Qt.Orientation.Vertical if needs
                            else Qt.Orientation.Horizontal),
                    duration=-1, position=InfoBarPosition.TOP, parent=self)
                if needs:
                    self._add_fetch_button(bar, {n["mod_id"] for n in needs})
            # F3: successful apply → stamp every enabled mod with
            # the current game fingerprint. These mods just produced
            # patches that landed cleanly, so they're "known-good"
            # on this version. Clears the orange "outdated" badge
            # and stops the Post-Apply Verification dialog from
            # flagging them as "imported on a different version".
            try:
                from cdumm.engine.version_detector import (
                    stamp_enabled_mods_as_current,
                )
                stamp_enabled_mods_as_current(self._db, self._game_dir)
            except Exception as e:
                logger.debug("stamp after apply failed: %s", e)
            self._sync_db()
            self._snapshot_applied_state()
            logger.info("on_apply_done: applied_state has %d entries, %d enabled",
                        len(self._applied_state),
                        sum(1 for v in self._applied_state.values() if v))
            from cdumm.engine.import_handler import clear_assigned_dirs
            clear_assigned_dirs()
            self._log_activity("apply", tr("activity.msg_applied"))
            # Handle pending removals from batch uninstall
            if pending:
                removed = self._remove_mods(pending)
                if removed:
                    self._log_activity("remove", tr("activity.msg_removed_after_revert", count=removed))
            self._refresh_all()
            self._post_apply_verify()
            self._prompt_macos_steam_launch_options(before_launch=False)
            if needs:
                from cdumm.gui.steam_fetch_dialog import offer_fetch
                offer_fetch(self, needs, self._on_apply, db=self._db,
                            on_closed=self._after_fetch_window)

        self._run_qprocess(
            ["apply", str(self._game_dir), str(self._vanilla_dir),
             str(self._db.db_path), "1"],
            tip, on_apply_done)

    def _add_fetch_button(self, bar, mod_ids) -> None:
        """A "Fetch old game data" button under Apply's refusals, shown
        while something could still be fetched for these mods."""
        from qfluentwidgets import PushButton
        btn = PushButton(tr("mod_card.fetch_old_data"), bar)
        btn.setObjectName("fetchOldDataBarButton")
        btn.setProperty("mod_ids", sorted(mod_ids))
        btn.clicked.connect(lambda: self._on_fetch_old_data(mod_ids))
        # above the text, which can be taller than the window
        bar.textLayout.insertWidget(1, btn, 0, Qt.AlignmentFlag.AlignLeft)
        bar.adjustSize()

    def _fetch_needs_of(self, mod_ids) -> list[dict]:
        """What the last Apply left refused of these mods, where old game
        data could still be fetched for it (``steam_fetch.offers``)."""
        from cdumm.steam_fetch import offers
        got = offers.open_needs(self._db.connection)
        got = offers.fetchable({i: got[i] for i in mod_ids if i in got})
        return [n for needs in got.values() for n in needs]

    def _on_fetch_old_data(self, mod_ids) -> None:
        """A "Fetch old game data" button was clicked: open the Steam fetch
        window for these mods, whether or not it was shown before."""
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return
        from cdumm.gui.steam_fetch_dialog import open_fetch
        needs = self._fetch_needs_of(mod_ids)
        again = bool(needs) and open_fetch(self, needs, self._db)
        self._after_fetch_window()
        if again:
            self._on_apply()

    def _after_fetch_window(self) -> None:
        """The Steam fetch window closed: the buttons that open it go where
        nothing is left to fetch."""
        for btn in self.findChildren(QWidget, "fetchOldDataBarButton"):
            btn.setVisible(bool(self._fetch_needs_of(
                btn.property("mod_ids"))))
        self._refresh_all()

    def _remove_mods(self, mod_ids: list[int]) -> int:
        """Remove mods for a batch uninstall and return how many went. One
        that can't be removed is named with the reason and doesn't keep the
        others from being removed."""
        names = {m["id"]: m["name"] for m in self._mod_manager.list_mods()}
        stayed = []
        for mid in mod_ids:
            try:
                self._mod_manager.remove_mod(mid)
            except Exception as e:
                logger.exception("Batch uninstall: could not remove mod %s", mid)
                stayed.append(f"{names.get(mid, mid)}: {e}")
        if stayed:
            lines = stayed[:10]
            if len(stayed) > 10:
                lines.append(tr("conflicts.and_n_more", count=len(stayed) - 10))
            InfoBar.error(
                title=tr("main.uninstall_failed"), content="\n".join(lines),
                duration=-1, position=InfoBarPosition.TOP, parent=self)
        return len(mod_ids) - len(stayed)

    def _on_revert(self) -> None:
        """Revert all game files to vanilla state."""
        if not self._db or not self._game_dir:
            return
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        if not self._check_game_running():
            return

        box = look.warn(MessageBox(
            tr("revert.dialog_title"),
            tr("revert.dialog_body"),
            self,
        ))
        if not box.exec():
            return

        tip = self._make_state_tooltip(tr("revert.tip_in_progress"))

        def on_revert_msg(msg):
            if msg.get("type") == "warning":
                self._show_revert_warning(msg["msg"])

        def on_revert_done(msgs):
            errors = [m["msg"] for m in msgs if m.get("type") == "error"]
            if errors:
                InfoBar.error(title=tr("main.revert_failed"),
                              content=localize(errors[-1]),
                              duration=-1, position=InfoBarPosition.TOP, parent=self)
                return
            self._on_revert_finished()

        self._run_qprocess(
            ["revert", str(self._game_dir), str(self._vanilla_dir),
             str(self._db.db_path)],
            tip, on_revert_done, on_msg=on_revert_msg)

    def _show_revert_warning(self, msg: str) -> None:
        look.warn(MessageBox(tr("dialog.revert_incomplete"), localize(msg), self), error=True).exec()

    def _on_revert_finished(self) -> None:
        """Handle revert completion -- disable all mods to match vanilla state."""
        if self._mod_manager:
            for mod in self._mod_manager.list_mods():
                if mod["enabled"]:
                    self._mod_manager.set_enabled(mod["id"], False)
        self._refresh_all()
        self._snapshot_applied_state()
        self._log_activity("revert", tr("activity.msg_reverted_vanilla"))
        InfoBar.success(
            title=tr("infobar.reverted_to_vanilla"),
            content=tr("main.reverted"),
            duration=5000, position=InfoBarPosition.TOP, parent=self)
        self._check_leftover_backups()

    def _check_leftover_backups(self) -> None:
        """Warn about .bak files left behind by mod scripts in game directories."""
        if not self._game_dir:
            return
        bak_files = []
        for d in self._game_dir.iterdir():
            if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
                continue
            for f in d.iterdir():
                if f.is_file() and f.suffix.lower() == ".bak":
                    bak_files.append(f)
        if not bak_files:
            return

        total_mb = sum(f.stat().st_size for f in bak_files) / (1024 * 1024)
        names = "\n".join(f"  {f.parent.name}/{f.name}" for f in bak_files[:10])
        if len(bak_files) > 10:
            names += f"\n  ... and {len(bak_files) - 10} more"

        box = look.warn(MessageBox(
            "Leftover Backup Files Found",
            f"Found {len(bak_files)} backup file(s) ({total_mb:.0f} MB) in your\n"
            f"game directory:\n\n{names}\n\n"
            "These were created by individual mod scripts (not by CDUMM).\n"
            "They are just taking up disk space.\n\n"
            "Delete them?",
            self,
        ))
        if box.exec():
            deleted = 0
            for f in bak_files:
                try:
                    f.unlink()
                    deleted += 1
                except Exception:
                    pass
            InfoBar.success(
                title=tr("infobar.cleanup_complete"),
                content=tr("infobar.cleanup_complete_msg", count=deleted, size_mb=f"{total_mb:.0f}"),
                duration=5000, position=InfoBarPosition.TOP, parent=self)

    def _on_uninstall_mod(self, mod_id: int) -> None:
        """Handle uninstall: apply to revert game files, then remove mod from DB."""
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        tip = self._make_state_tooltip("Reverting mod files...")

        def on_uninstall_apply_done(msgs):
            errors = [m["msg"] for m in msgs if m.get("type") == "error"]
            if errors:
                self._sync_db()
                self._refresh_all()
                InfoBar.error(title=tr("main.uninstall_failed"), content=errors[-1],
                              duration=-1, position=InfoBarPosition.TOP, parent=self)
                return
            self._sync_db()
            # The Apply above reverted this mod while its rows still existed.
            # Record that first, so remove_mod sees applied=0 and leaves
            # nothing in pending_reverts for the next Apply to redo.
            self._snapshot_applied_state()
            if self._mod_manager:
                try:
                    details = self._mod_manager.get_mod_details(mod_id)
                    name = details["name"] if details else str(mod_id)
                except Exception:
                    name = str(mod_id)
                self._mod_manager.remove_mod(mod_id)
                self._log_activity("uninstall", tr("activity.msg_uninstalled_mod", name=name))
            self._snapshot_applied_state()
            self._refresh_all()
            InfoBar.success(
                title=tr("infobar.mod_uninstalled"),
                content=tr("main.mod_removed"),
                duration=4000, position=InfoBarPosition.TOP, parent=self)

        self._run_qprocess(
            ["apply", str(self._game_dir), str(self._vanilla_dir),
             str(self._db.db_path), "1"],
            tip, on_uninstall_apply_done)

    # ------------------------------------------------------------------
    # Post-apply verification
    # ------------------------------------------------------------------

    def _post_apply_verify(self) -> None:
        """Deep verification after Apply -- checks PAPGT/PAMT integrity.

        Deliberately synchronous and blocking: this is the gate between
        "Apply reported success" and "it's safe to Launch". Running it in
        the background would let the user launch the game before it's
        cleared the install, which defeats the point of checking at all.
        Runs on the GUI thread, so the check itself (`_compute_post_apply_
        issues`) has to stay fast -- see that function's docstring for the
        cache that keeps repeated PAMT hashing cheap.
        """
        if not self._game_dir or not self._db:
            return
        import time as _t
        _t0 = _t.perf_counter()
        issues = _compute_post_apply_issues(self._game_dir, self._db.connection)
        _dt = _t.perf_counter() - _t0
        logger.info("Post-apply verify took %.1fs, found %d issue(s)", _dt, len(issues))

        # F3: the version-hash comparison used to live here and
        # append "may be outdated" to every mod that was imported on
        # a prior game version. That's speculation, not verification
        #, after every Steam patch it drowned out real PAPGT/PAMT
        # failures with 20+ false-positive lines. The real signal for
        # "this mod might crash" is patch byte mismatches during
        # apply (already loudly logged by json_patch_handler and
        # surfaced as apply errors). Successful apply now auto-stamps
        # mods with the current fingerprint so the orange "outdated"
        # badge self-heals (see stamp_enabled_mods_as_current).

        if issues:
            issue_lines = []
            for source, detail in issues[:15]:
                issue_lines.append(f"[{source}] {detail}")
            if len(issues) > 15:
                issue_lines.append(f"... and {len(issues) - 15} more")
            issue_text = "\n".join(issue_lines)

            look.warn(MessageBox(
                "Post-Apply Verification",
                f"Found {len(issues)} issue(s) that may crash the game:\n\n"
                f"{issue_text}\n\n"
                "The mod name in brackets indicates the likely cause.",
                self,
            ), error=True).exec()
            logger.warning("Post-apply issues: %s", issues)
            self._log_activity("warning",
                               tr("activity.msg_post_apply_issues", count=len(issues)),
                               "; ".join(f"[{s}] {d}" for s, d in issues[:5]))
        else:
            InfoBar.success(
                title=tr("infobar.apply_complete"),
                content=tr("main.apply_success"),
                duration=5000, position=InfoBarPosition.TOP, parent=self)
            logger.info("Post-apply verification passed")
            # Recheck NexusMods for updates after apply
            QTimer.singleShot(2000, self._run_nexus_update_check)

        # Proton ignores the ASI loader without a DLL override (#540).
        try:
            from cdumm.engine.runtime_apply import wine_loader_hint
            hint = wine_loader_hint(self._game_dir)
        except Exception as e:  # noqa: BLE001 - a hint must never break apply
            logger.debug("wine_loader_hint failed: %s", e)
            hint = None
        if hint:
            logger.info("Proton launch options hint shown")
            MessageBox("Steam Launch Options needed", hint, self).exec()

    # ── System tray for hide-on-launch (GitHub #117) ──────────────────
    def _setup_tray_icon(self) -> None:
        """Create a tray icon used by the game-launch hide-to-tray flow.

        If the platform does not provide a system tray (some Linux
        sessions, headless), this is a no-op and the launch path falls
        back to showMinimized().
        """
        if not QSystemTrayIcon.isSystemTrayAvailable():
            logger.info("System tray not available, hide-on-launch will "
                        "fall back to minimize")
            return
        if IS_MACOS:
            # Do not reuse/setWindowIcon on macOS: that replaces the native
            # Dock .icns with this raw PNG and changes its apparent size.
            from cdumm.gui.app_icon import application_icon
            icon = application_icon()
        else:
            icon = self.windowIcon()
            if icon.isNull():
                app = QApplication.instance()
                if app is not None:
                    icon = app.windowIcon()
        if icon.isNull():
            logger.warning("System tray icon is null, hide-on-launch will "
                           "fall back to minimize")
            return
        tray = QSystemTrayIcon(self)
        tray.setIcon(icon)
        tray.setToolTip(tr("app.name_short") + " v" + __version__)
        menu = QMenu(self)
        show_action = QAction(tr("tray.show"), self)
        show_action.triggered.connect(self._restore_from_tray)
        quit_action = QAction(tr("tray.quit"), self)
        quit_action.triggered.connect(self._quit_from_tray)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        self._tray_icon = tray

    def _on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def _on_application_state_changed(self, state) -> None:
        """Restore a hidden/minimized window when macOS activates CDUMM."""
        if not IS_MACOS or state != Qt.ApplicationState.ApplicationActive:
            return
        if getattr(self, "install_update", False):
            return  # closed for good, only a message may still be there
        if not self.isVisible() or self.isMinimized():
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.show()
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive)
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        if self._tray_icon is not None:
            self._tray_icon.hide()
        # On macOS, make the primary window visible before closing it so
        # quitOnLastWindowClosed can end the event loop naturally. Calling
        # QApplication.quit() from closeEvent while NSApplication is already
        # handling a native Quit event recursively terminates Qt/Python and
        # can crash in Shiboken::Object::recursive_invalidate.
        if IS_MACOS and not self.isVisible():
            self.show()
        self.close()

    def _hide_for_game_launch(self) -> None:
        """Truly hide the main window so it stops painting while the
        game runs. Falls back to showMinimized() when no tray icon is
        available so the user can still get the window back.

        Honors the ``hide_on_game_launch`` config flag (default true).
        When set to ``"false"`` the window stays where it is after a
        successful launch (GitHub #102).
        """
        try:
            if self._db is not None:
                from cdumm.storage.config import Config as _Config
                if _Config(self._db).get("hide_on_game_launch") == "false":
                    return
        except Exception as _e:
            logger.debug("hide_on_game_launch config lookup failed: %s", _e)
        # Under Wine/Proton a steam:// link may never reach the host's
        # Steam, and the tray icon may not show, so hiding left an
        # invisible process with no way back (#540). Stay visible.
        from cdumm.platform import is_wine
        if is_wine():
            logger.info("Wine/Proton: keeping the window visible after launch")
            return
        if self._tray_icon is None:
            self.showMinimized()
            return
        self._tray_icon.show()
        if not self._tray_icon.isVisible():
            logger.warning("System tray icon failed to become visible; "
                           "minimizing instead of hiding")
            self.showMinimized()
            return
        try:
            self._tray_icon.showMessage(
                tr("app.name_short"),
                tr("tray.hidden_msg"),
                self.windowIcon(),
                4000)
        except (RuntimeError, Exception) as _e:
            logger.debug("Tray balloon failed: %s", _e)
        self.hide()

    def _prompt_macos_steam_launch_options(self, *, before_launch: bool = False) -> bool:
        """On macOS Steam installs with an active runtime plugin manifest and
        ``launch.sh`` written, check (read-only) whether Steam's
        ``localconfig.vdf`` already starts the game through this install's
        ``launch.sh``, and offer the line to paste when it doesn't.

        Returns ``True`` when Launch Game should proceed (not applicable,
        already configured, or user chose "Launch Anyway"), and ``False`` when
        the user copied the Launch Options before launching so they can paste
        them into Steam first. Before a launch it stays quiet when Steam's
        line can't start the game at all (old line, missing ``launch.sh``):
        :meth:`_confirm_macos_steam_can_start` has said so already.
        """
        if not IS_MACOS or not self._game_dir:
            return True
        from cdumm.engine import runtime_apply as _ra
        from cdumm.storage.game_finder import is_steam_install
        if not (is_steam_install(self._game_dir)
                or _ra.is_macos_steam_game(self._game_dir)):
            return True
        if not _ra.has_active_manifest(self._game_dir):
            return True
        if not _ra.macos_launcher_path(self._game_dir).is_file():
            # The line would name a file that isn't there, so it isn't
            # offered; Apply writes launch.sh. Before a launch, say so: a
            # manifest from a CDUMM that didn't write launch.sh means the
            # game starts without mods.
            return not before_launch or self._confirm_macos_launch_without_launcher()
        try:
            launch_opts = _ra.macos_steam_launch_options(self._game_dir)
        except _ra.RuntimeApplyRefused as e:
            logger.warning("macOS Launch Options: %s", e)
            return True
        state = _ra.macos_launch_options_state(self._game_dir)
        if state.configured is True:
            return True
        if before_launch and (state.old or state.missing):
            return True

        logger.info(
            "macOS runtime plugin active; Steam Launch Options not verified: %s",
            launch_opts,
        )
        body_key = (
            "macos_runtime.launch_options_launch_body"
            if before_launch
            else "macos_runtime.launch_options_apply_body"
        )
        box = MessageBox(
            tr("macos_runtime.launch_options_title"),
            tr(body_key, launch_options=launch_opts),
            self,
        )
        box.yesButton.setText(tr("macos_runtime.copy_launch_options"))
        box.cancelButton.setText(
            tr("macos_runtime.launch_anyway")
            if before_launch
            else tr("macos_runtime.close")
        )
        if box.exec():
            QApplication.clipboard().setText(launch_opts)
            InfoBar.success(
                title=tr("macos_runtime.copied_title"),
                content=tr("macos_runtime.copied_body"),
                duration=6000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return not before_launch
        return True

    def _confirm_macos_launch_without_launcher(self) -> bool:
        """macOS, before a launch through Steam: a runtime manifest is
        active but this install's ``launch.sh`` isn't there (a CDUMM version
        before the one that writes it applied the mods, or it was deleted),
        so the game starts without mods. Say so, and that Apply writes it.
        Stays quiet when Steam's line can't start the game at all:
        :meth:`_confirm_macos_steam_can_start` has said so already.

        Returns ``True`` when the launch should go ahead (nothing to say, the
        check couldn't read Steam's settings, or "Launch Anyway"), ``False``
        for "Don't Launch", Enter, Esc or closing the dialog.
        """
        from cdumm.engine import runtime_apply as _ra
        try:
            state = _ra.macos_launch_options_state(self._game_dir)
        except OSError as e:
            logger.debug("macOS launch: Launch Options check failed: %s", e)
            return True
        if state.missing or state.old:
            return True
        logger.warning("macOS launch: runtime manifest active but %s is "
                       "missing; the game starts without mods",
                       _ra.macos_launcher_path(self._game_dir))
        box = MessageBox(
            tr("macos_runtime.launch_options_title"),
            tr("macos_runtime.launcher_not_written_launch_body",
               path=str(_ra.runtime_dir(self._game_dir))),
            self,
        )
        box.yesButton.setText(tr("macos_runtime.dont_launch"))
        box.cancelButton.setText(tr("macos_runtime.launch_anyway"))
        launch_anyway: list[bool] = []
        box.cancelButton.clicked.connect(lambda: launch_anyway.append(True))
        box.exec()
        return bool(launch_anyway)

    def _confirm_macos_steam_can_start(self) -> bool:
        """macOS: before a launch through Steam, check (read-only) whether
        Steam's Launch Options can start the game at all. Steam shows "OS
        Error 260" and starts nothing when they run a CDUMM ``launch.sh``
        that isn't there, or hold CDUMM's old ``DYLD_INSERT_LIBRARIES=...``
        line (Mac Steam runs the first word as a program), so say why and
        let the user cancel. Steam keeps Launch Options per account: when
        only other accounts' lines can't start it and one starts it through
        this install's ``launch.sh``, a warning names those accounts and the
        launch goes ahead (the account signed in may be the one that works).

        Returns ``True`` when Launch Game should proceed (not applicable, the
        check couldn't read Steam's settings, only other accounts are
        affected, or the user clicked "Launch Anyway") and ``False``
        otherwise: "Don't Launch", Enter, Esc or closing the dialog all keep
        the game from launching.
        """
        if not IS_MACOS or not self._game_dir:
            return True
        from cdumm.engine import runtime_apply as _ra
        try:
            state = _ra.macos_launch_options_state(self._game_dir)
            problem = _ra.macos_launch_options_problem(self._game_dir, state=state)
        except OSError as e:
            logger.debug("macOS launch: Launch Options check failed: %s", e)
            return True
        if problem is None:
            return True
        # A build without the dylib hides the runtime plugin setting, so
        # the body mustn't point at it there.
        offered = _ra.runtime_route_offered(is_macos=True)
        if problem.kind == "missing":
            logger.warning(
                "macOS launch: Steam Launch Options run %s, which is missing; "
                "Steam can't start the game (accounts: %s)", problem.path,
                _ra.steam_accounts_where(problem.accounts))
            body = tr("macos_runtime.launcher_missing_launch_body" if offered
                      else "macos_runtime.launcher_missing_launch_body_no_route",
                      path=problem.path)
        else:
            logger.warning(
                "macOS launch: Steam Launch Options hold CDUMM's old "
                "DYLD_INSERT_LIBRARIES line; Steam can't start the game "
                "(accounts: %s)", _ra.steam_accounts_where(problem.accounts))
            body = tr("macos_runtime.old_line_launch_body" if offered
                      else "macos_runtime.old_line_launch_body_no_route")
        if len(state.configs) > 1:
            body += "\n\n" + tr("macos_runtime.accounts_note",
                                where=_ra.steam_accounts_where(problem.accounts))
        if not problem.blocking:
            InfoBar.warning(
                title=tr("macos_runtime.other_account_title"),
                content=body,
                duration=-1,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return True
        box = look.warn(MessageBox(tr("macos_runtime.cant_start_title"), body, self), error=True)
        box.yesButton.setText(tr("macos_runtime.dont_launch"))
        box.cancelButton.setText(tr("macos_runtime.launch_anyway"))
        # exec() returns "rejected" for Esc and for closing the dialog as
        # well as for the Launch Anyway button, so only that button's click
        # launches.
        launch_anyway: list[bool] = []
        box.cancelButton.clicked.connect(lambda: launch_anyway.append(True))
        box.exec()
        if not launch_anyway:
            logger.info("macOS launch cancelled: Steam's Launch Options "
                        "can't start the game")
            return False
        logger.info("macOS launch: Launch Anyway with Steam's Launch Options "
                    "unable to start the game")
        return True

    def _on_launch_game(self) -> None:
        """Launch the game (cross-platform).

        Windows: prefer the Steam URI (so the overlay attaches), then
        the Xbox app deep-link, then a direct ``CrimsonDesert.exe``
        spawn. macOS: a Steam install always launches through
        ``steam://rungameid/<appid>`` (Steam runs its Launch Options,
        which start ``launch.sh`` and the runtime plugin); a non-Steam
        ``.app`` bundle above ``packages/`` is opened with ``open``; with
        neither, the Steam URI is tried.
        """
        import subprocess
        if not self._game_dir:
            return

        # ── macOS native branch ─────────────────────────────────────
        if IS_MACOS:
            from cdumm.engine import runtime_apply as _ra
            from cdumm.storage.game_finder import is_steam_install
            app_bundle = _find_app_bundle_above(self._game_dir)
            runtime_active = _ra.has_active_manifest(self._game_dir)
            try:
                if (is_steam_install(self._game_dir)
                        or _ra.is_macos_steam_game(self._game_dir)):
                    # Steam install (its path names steamapps, or its game
                    # is Steam's CrimsonDesert_Steam binary, reached
                    # through a symlink say): always hand the launch off THROUGH
                    # Steam. `open <app>` starts the bundle outside Steam's
                    # launch flow and Crimson Desert aborts with "Steam needs
                    # to be running", and starting the game binary outside
                    # Steam (Terminal, `open --env DYLD_INSERT_LIBRARIES=...`)
                    # while Steam runs crashes it at startup, plugin or not
                    # (Mac tester, 2026-12-04). Steam runs its Launch
                    # Options, which start launch.sh and the plugin.
                    if not self._confirm_macos_steam_can_start():
                        return
                    if (
                        runtime_active
                        and not self._prompt_macos_steam_launch_options(before_launch=True)
                    ):
                        return
                    from cdumm.engine.game_monitor import get_steam_app_id
                    app_id = get_steam_app_id(self._game_dir)
                    logger.info("Launching via Steam URI: steam://rungameid/%s",
                                app_id)
                    subprocess.Popen(["open", f"steam://rungameid/{app_id}"])
                elif app_bundle is not None:
                    # Non-Steam (e.g. a standalone .app): open the bundle.
                    # The runtime plugin loads only through Steam's Launch
                    # Options (launch.sh); CDUMM never starts the game with
                    # DYLD_INSERT_LIBRARIES itself.
                    if runtime_active:
                        logger.warning(
                            "macOS launch: %s isn't a Steam install; the "
                            "runtime plugin loads only when Steam's Launch "
                            "Options start the game through %s, so it starts "
                            "without it", self._game_dir,
                            _ra.macos_launcher_path(self._game_dir))
                    subprocess.Popen(["open", str(app_bundle)])
                else:
                    # Last resort: try the Steam URI via App ID lookup.
                    if not self._confirm_macos_steam_can_start():
                        return
                    from cdumm.engine.game_monitor import get_steam_app_id
                    app_id = get_steam_app_id(self._game_dir)
                    subprocess.Popen(["open", f"steam://rungameid/{app_id}"])
                InfoBar.success(
                    title=tr("main.game_launched"),
                    content=tr("main.game_launched_msg"),
                    duration=3000, position=InfoBarPosition.TOP, parent=self)
                self._hide_for_game_launch()
            except Exception as e:
                InfoBar.error(
                    title=tr("infobar.launch_failed"), content=str(e),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)
            return

        # ── Windows branch (original behaviour) ─────────────────────
        exe = None
        for candidate in ["CrimsonDesert.exe", "crimsondesert.exe"]:
            test = self._game_dir / "bin64" / candidate
            if test.exists():
                exe = test
                break
        if not exe:
            InfoBar.error(
                title=tr("main.game_not_found"), content=tr("main.game_not_found_msg"),
                duration=5000, position=InfoBarPosition.TOP, parent=self)
            return
        # Detect install type up front so the except clause can
        # branch on it. Steam / Xbox installs MUST go through their
        # respective DRM bootstraps -- the bare-exe fallback that
        # used to live in `except Exception` silently bypassed
        # Themida + Denuvo on Steam installs and the game exited
        # within a fraction of a second while CDUMM still showed
        # a green "Game launched" toast. zvitko-hue GitHub #88.
        from cdumm.storage.game_finder import is_steam_install, is_xbox_install
        steam = is_steam_install(self._game_dir)
        xbox = is_xbox_install(self._game_dir)
        # #186 (lupo1190) was reported with a CDUMM log that contained
        # zero entries from the launch click because every branch below
        # was silent. Log which channel we're handing the launch off to,
        # and the AppID for Steam, so the next person who hits a launch
        # regression can attach a useful diff without us having to ask.
        logger.info(
            "_on_launch_game: game_dir=%s steam=%s xbox=%s exe=%s",
            self._game_dir, steam, xbox, exe)
        try:
            if steam:
                # Launch through Steam for proper overlay/DRM.
                # get_steam_app_id reads steam_appid.txt / appmanifest_*.acf
                # and falls back to the verified Crimson Desert AppID (3321460).
                from cdumm.engine.game_monitor import get_steam_app_id
                app_id = get_steam_app_id(self._game_dir)
                # #186 (lupo1190): Steam's "Game configuration unavailable"
                # error fires on some 1.09 installs when CDUMM uses the
                # steam://rungameid URI, but a normal Steam Client click
                # launches fine. The two paths go through different
                # internal Steam wrappers and one of them broke for that
                # user. ``steam_launch_method`` config (default ``uri``)
                # lets the affected user opt into the steam.exe
                # -applaunch alternative, which mirrors what the Steam
                # Client itself does when you press Play. No automatic
                # fallback because the URI path returns immediately
                # whether Steam ever launched the game or not, so we
                # cannot detect URI failure without polling for the game
                # process; the user-driven setting avoids that fragility.
                method = ""
                try:
                    from cdumm.storage.config import Config
                    if self._db:
                        method = (Config(self._db).get(
                            "steam_launch_method") or "").strip().lower()
                except Exception as _cfg_e:
                    logger.debug("steam_launch_method lookup failed: %s", _cfg_e)
                if method == "exe":
                    # #186 (lupo1190): his Steam errors with "Game
                    # configuration unavailable" on BOTH the rungameid
                    # URI and -applaunch, yet DMM's start button works
                    # on the same machine. DMM launches the game exe
                    # directly ("Launched directly (direct launch ...
                    # Steam integrity check bypassed)" in its binary),
                    # which proves Themida/Denuvo tolerate a direct
                    # spawn while the Steam client is running. Opt-in
                    # only; the Steam handoff stays the default so
                    # overlay/cloud behaviour is unchanged for everyone
                    # else.
                    logger.info(
                        "Launching game exe directly (steam_launch_"
                        "method=exe): %s", exe)
                    subprocess.Popen(
                        [str(exe)], cwd=str(self._game_dir / "bin64"))
                elif method == "applaunch":
                    from cdumm.storage.game_finder import _find_steam_root
                    # #186: derive steam.exe from the game's own location
                    # (game_dir.parents[2]) first; _find_steam_root alone
                    # missed custom installs like C:\Games\Steam.
                    steam_exe = _resolve_steam_exe(
                        self._game_dir, _find_steam_root)
                    if steam_exe is not None:
                        logger.info(
                            "Launching via Steam -applaunch fallback: "
                            "%s -applaunch %s", steam_exe, app_id)
                        subprocess.Popen(
                            [str(steam_exe), "-applaunch", str(app_id)])
                    else:
                        logger.warning(
                            "steam_launch_method=applaunch but steam.exe "
                            "could not be located (game_dir=%s); falling "
                            "back to URI", self._game_dir)
                        uri = f"steam://rungameid/{app_id}"
                        logger.info("Launching via Steam URI: %s", uri)
                        open_path(uri)
                else:
                    uri = f"steam://rungameid/{app_id}"
                    logger.info("Launching via Steam URI: %s", uri)
                    open_path(uri)
            elif xbox:
                # Xbox Game Pass -- launch through the Xbox app
                logger.info("Launching via Xbox shell URI")
                open_path("shell:AppsFolder\\PearlAbyss.CrimsonDesert_8wekyb3d8bbwe!Game")
            else:
                logger.info("Launching direct exe (non-storefront): %s", exe)
                subprocess.Popen([str(exe)], cwd=str(self._game_dir / "bin64"))
            InfoBar.success(
                title=tr("main.game_launched"), content=tr("main.game_launched_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            self._hide_for_game_launch()
        except Exception as launch_exc:
            # WinError 740 is "the requested operation requires
            # elevation", raised by Popen when the exe carries the
            # RUNASADMIN compatibility flag. It has nothing to do with
            # Steam, so the Steam message below sends the user to check
            # a client that is running fine (ombre03, GitHub #415, who
            # tried every launch method in turn). The bug report already
            # detects this flag; the launch path now names it too.
            if getattr(launch_exc, "winerror", None) == 740:
                logger.info(
                    "Launch failed with WinError 740 (needs elevation); "
                    "exe likely has the RUNASADMIN compatibility flag: %s",
                    exe)
                InfoBar.error(
                    title=tr("infobar.launch_failed"),
                    content=tr("main.launch_failed_needs_elevation"),
                    duration=10000, position=InfoBarPosition.TOP, parent=self)
                return
            if steam:
                # Could not reach Steam. Spawning the bare exe here
                # would silently fail under Themida + Denuvo and the
                # user would see a fake "launched" toast. Surface a
                # clear, actionable error instead.
                InfoBar.error(
                    title=tr("infobar.launch_failed"),
                    content=tr("main.launch_failed_steam_not_running"),
                    duration=6000, position=InfoBarPosition.TOP, parent=self)
                return
            if xbox:
                InfoBar.error(
                    title=tr("infobar.launch_failed"),
                    content=tr("main.launch_failed_xbox_not_running"),
                    duration=6000, position=InfoBarPosition.TOP, parent=self)
                return
            # Non-storefront install: bare-exe fallback is still
            # the right call (no DRM bootstrap to bypass).
            try:
                subprocess.Popen([str(exe)], cwd=str(self._game_dir / "bin64"))
                InfoBar.success(
                    title=tr("main.game_launched"), content=tr("main.game_launched_msg"),
                    duration=3000, position=InfoBarPosition.TOP, parent=self)
                self._hide_for_game_launch()
            except Exception as e2:
                InfoBar.error(
                    title=tr("infobar.launch_failed"), content=str(e2),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)

    # ------------------------------------------------------------------
    # Tool dispatcher (removed -- tools are now sub-interface pages)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Manager re-wiring (for game dir change)
    # ------------------------------------------------------------------

    def _wire_managers(self) -> None:
        """Re-wire all pages with current managers. Called after game dir change."""
        if self._mod_manager and self._conflict_detector and self._db:
            self.paz_mods_page.set_managers(
                self._mod_manager, self._conflict_detector,
                self._db, self._game_dir)
        self.asi_plugins_page.set_managers(game_dir=self._game_dir, db=self._db)
        activity = _built_page(self, 'activity_page')
        if activity and hasattr(self, "_activity_log") and self._activity_log:
            activity.set_managers(activity_log=self._activity_log)
        settings = _built_page(self, 'settings_page')
        if settings and self._db:
            settings.set_managers(db=self._db, game_dir=self._game_dir)

        tool_kwargs = self._tool_kwargs()
        for page_name in ('verify_state_page', 'check_mods_page', 'find_culprit_page',
                          'inspect_mod_page', 'fix_everything_page', 'rescan_page',
                          'game_data_page'):
            page = _built_page(self, page_name)
            if page:
                page.set_managers(**tool_kwargs)
        reshade = _built_page(self, 'reshade_page')
        if reshade:
            reshade.set_managers(db=self._db, game_dir=self._game_dir)

    # ------------------------------------------------------------------
    # Settings page handlers
    # ------------------------------------------------------------------

    def _on_game_dir_changed(self, new_path: Path) -> None:
        """Handle game directory change, reinitialize DB, managers, and pages."""
        # Block if a worker is active
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        # Pause DB watcher + timer before touching DB
        self._db_watcher_paused = True
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.stop()

        # Close old DB
        if self._db:
            try:
                self._db.close()
            except Exception:
                pass

        # Update paths
        self._game_dir = new_path
        # Bootstrap: override config lives inside the new dir's DB.
        from cdumm.engine.cdmods_paths import get_cdmods_root
        self._cdmods_dir = get_cdmods_root(None, new_path)
        self._cdmods_dir.mkdir(parents=True, exist_ok=True)
        self._deltas_dir = self._cdmods_dir / "deltas"
        self._vanilla_dir = self._cdmods_dir / "vanilla"

        # Open new DB
        new_db_path = self._cdmods_dir / "cdumm.db"
        self._db = Database(new_db_path)
        self._db.initialize()

        # Reinitialize managers with new DB
        self._snapshot = SnapshotManager(self._db)
        self._mod_manager = ModManager(self._db, self._deltas_dir)
        self._conflict_detector = ConflictDetector(self._db)
        from cdumm.engine.activity_log import ActivityLog
        self._activity_log = ActivityLog(self._db)

        # Update DB watcher to watch new path
        if hasattr(self, '_db_watcher'):
            # Remove old paths, add new
            old_files = self._db_watcher.files()
            if old_files:
                self._db_watcher.removePaths(old_files)
            self._db_watcher.addPath(str(new_db_path))
            self._db_wal_path = str(new_db_path) + "-wal"

        # Re-wire all pages with new managers
        self._wire_managers()
        self._refresh_all()

        # Resume DB watcher + timer
        self._stamp_db_mtime()
        self._db_watcher_paused = False
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.start(2000)

        logger.info("Game directory changed to %s, managers reinitialized", new_path)

    def _on_cdmods_path_change_requested(
            self, old_path: Path, new_path: Path) -> None:
        """Migrate CDMods/ to ``new_path`` with the DB closed.

        Why this lives on the window, not on settings_page: the live
        SQLite handle keeps cdumm.db locked. ``shutil.rmtree`` inside
        ``migrate_cdmods`` then fails with WinError 32 on Windows. The
        window owns the DB lifecycle and is the only place that can
        safely close the connection, run the migration, reopen at the
        new location, and re-wire every page.

        Sequence (each step matters):
          1. Block if a worker is active (apply / scan can crash mid-
             migration if the DB rug-pulls underneath them).
          2. Close the live DB connection.
          3. ``migrate_cdmods(old, new)`` , verifies SHA-256 per file,
             then deletes old tree.
          4. Reopen the DB at ``new_path / "cdumm.db"``.
          5. Persist ``cdmods_path = new_path`` in the NEW DB and
             write the bootstrap pointer file (so next launch finds
             the override before the DB is open).
          6. Re-wire managers + every page (this is the same shape
             as ``_on_game_dir_changed``).
        """
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        # Pause DB watcher + timer.
        self._db_watcher_paused = True
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.stop()

        # Close the live DB before migrate touches the on-disk files.
        if self._db:
            try:
                self._db.close()
            except Exception:
                pass
            self._db = None

        # Run the verified migration.
        from cdumm.storage.cdmods_migration import (
            migrate_cdmods, MigrationError, SourceCleanupError,
        )
        leftover_warning: str | None = None
        try:
            migrate_cdmods(old_path, new_path)
        except SourceCleanupError as e:
            # Every file was copied to new_path and verified; only
            # deleting the old tree failed, and it may now be
            # partially destroyed. Unlike a copy/verify failure,
            # new_path -- not old_path -- is the live data from here
            # on: reopening the OLD db would mean either a stale
            # database, or (if rmtree reached cdumm.db before the
            # locked file) a fresh EMPTY one at old_path, with the
            # real data silently stranded at new_path (#478).
            logger.warning(
                "cdmods migration: copy verified but source cleanup "
                "failed, continuing with the new location: %s", e)
            leftover_warning = str(e)
        except (MigrationError, Exception) as e:
            logger.exception("cdmods migration failed")
            # Reopen the OLD DB so the app stays usable. The override
            # was never persisted, so the user can retry later.
            try:
                self._db = Database(old_path / "cdumm.db")
                self._db.initialize()
            except Exception:
                logger.exception(
                    "cdmods migration: failed to reopen old DB after "
                    "migration error; user will need to relaunch")
            InfoBar.error(
                title=tr("settings.cdmods_path_migrate_failed_title"),
                content=str(e),
                duration=10000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            # Re-wire pages so they have a working DB handle again.
            if self._db is not None:
                self._snapshot = SnapshotManager(self._db)
                self._mod_manager = ModManager(
                    self._db, self._cdmods_dir / "deltas")
                self._conflict_detector = ConflictDetector(self._db)
                from cdumm.engine.activity_log import ActivityLog
                self._activity_log = ActivityLog(self._db)
                self._wire_managers()
            self._db_watcher_paused = False
            if hasattr(self, '_db_poll_timer'):
                self._db_poll_timer.start(2000)
            return

        # Migration succeeded (or SourceCleanupError, which is close
        # enough to switch over for -- see above). Update path state
        # and reopen at the new location. The new DB needs the
        # override persisted, otherwise bootstrap on next launch
        # won't see it (C3).
        self._cdmods_dir = new_path
        self._deltas_dir = self._cdmods_dir / "deltas"
        self._vanilla_dir = self._cdmods_dir / "vanilla"

        new_db_path = self._cdmods_dir / "cdumm.db"
        self._db = Database(new_db_path)
        self._db.initialize()

        # The rows below still name the OLD root: mod_deltas.delta_path
        # and mods.json_source/source_path are stored as absolute
        # paths under the CDMods tree we just moved. Left alone,
        # cleanup_orphaned_deltas deletes them as missing on the very
        # next launch (#477).
        try:
            from cdumm.storage.cdmods_migration import rewrite_migrated_paths
            total = rewrite_migrated_paths(
                self._db.connection, old_path, new_path)
            logger.info(
                "cdmods migration: rewrote %d stored path(s) %s -> %s",
                total, old_path, new_path)
        except Exception:
            logger.exception(
                "cdmods migration: failed to rewrite stored paths to "
                "the new location")

        # Persist the override to the NEW DB (the OLD one is gone).
        try:
            from cdumm.storage.config import Config
            Config(self._db).set("cdmods_path", str(new_path))
        except Exception:
            logger.exception(
                "cdmods migration: failed to persist override to new DB")

        # Pointer file in %LOCALAPPDATA% so the NEXT launch can find
        # the override BEFORE opening the DB.
        try:
            from cdumm.engine.cdmods_paths import write_cdmods_path_pointer
            write_cdmods_path_pointer(new_path)
        except Exception:
            logger.exception(
                "cdmods migration: failed to write pointer file")

        # Reinitialize managers with new DB.
        self._snapshot = SnapshotManager(self._db)
        self._mod_manager = ModManager(self._db, self._deltas_dir)
        self._conflict_detector = ConflictDetector(self._db)
        from cdumm.engine.activity_log import ActivityLog
        self._activity_log = ActivityLog(self._db)

        # Update DB watcher to watch new path.
        if hasattr(self, '_db_watcher'):
            old_files = self._db_watcher.files()
            if old_files:
                self._db_watcher.removePaths(old_files)
            self._db_watcher.addPath(str(new_db_path))
            self._db_wal_path = str(new_db_path) + "-wal"

        # Re-wire pages, refresh, resume.
        self._wire_managers()
        self._refresh_all()
        self._stamp_db_mtime()
        self._db_watcher_paused = False
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.start(2000)

        if leftover_warning is not None:
            InfoBar.warning(
                title=tr("settings.cdmods_path_migrate_done_title"),
                content=(
                    f"{new_path} is now in use, but the old folder at "
                    f"{old_path} could not be fully removed: "
                    f"{leftover_warning}. You can delete it by hand."),
                duration=15000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        else:
            InfoBar.success(
                title=tr("settings.cdmods_path_migrate_done_title"),
                content=str(new_path),
                duration=5000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        logger.info(
            "cdmods_path migration complete: %s -> %s%s",
            old_path, new_path,
            " (old folder not fully removed)" if leftover_warning else "")

    def _on_profiles(self) -> None:
        """Open the mod profiles dialog."""
        if not self._db:
            return
        from cdumm.gui.profile_dialog import ProfileDialog
        dialog = ProfileDialog(self._db, self)
        dialog.exec()
        if dialog.was_profile_loaded:
            self._refresh_all()
            self._on_apply()

    def _on_export_list(self) -> None:
        """Export the current mod list to a JSON file."""
        if not self._db:
            return
        from PySide6.QtWidgets import QFileDialog
        from cdumm.storage.config import default_export_dir

        default_path = default_export_dir(self._db) / "cdumm_modlist.json"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Mod List", str(default_path), "JSON Files (*.json)")
        if not path:
            return
        from cdumm.engine.mod_list_io import export_mod_list
        count = export_mod_list(self._db, Path(path))
        InfoBar.success(
            title=tr("infobar.export_complete"),
            content=tr("infobar.export_complete_msg", count=count, file=Path(path).name),
            duration=5000, position=InfoBarPosition.TOP, parent=self)

    def _on_import_list(self) -> None:
        """Import a mod list from a JSON file."""
        if not self._db:
            return
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            self, "Import Mod List", "", "JSON Files (*.json)")
        if not path:
            return
        from cdumm.engine.mod_list_io import import_mod_list
        mods = import_mod_list(Path(path))
        if not mods:
            InfoBar.warning(
                title=tr("infobar.import_empty"),
                content=tr("main.no_mods_in_file"),
                duration=5000, position=InfoBarPosition.TOP, parent=self)
            return
        installed = {m["name"].lower() for m in (
            self._mod_manager.list_mods() if self._mod_manager else [])}
        missing = sum(1 for m in mods if m["name"].lower() not in installed)
        lines = []
        for m in mods:
            status = "installed" if m["name"].lower() in installed else "MISSING"
            entry = f"[{status}] {m['name']}"
            if m.get("author"):
                entry += f" by {m['author']}"
            lines.append(entry)
        box = MessageBox(
            "Mod List",
            f"{len(mods)} mods in list, {missing} not installed:\n\n"
            + "\n".join(lines),
            self)
        box.exec()

    # ------------------------------------------------------------------
    # Worker infrastructure
    # ------------------------------------------------------------------

    def _make_state_tooltip(self, title: str) -> StateToolTip:
        """Create a StateToolTip centered horizontally in the window.

        The default StateToolTip spins a SYNC icon at 20 fps via a 50ms timer
        and composites through QGraphicsOpacityEffect, both extremely expensive.
        We disable the spinner and remove the opacity effect to keep the GUI
        smooth while workers are running.
        """
        tip = StateToolTip(title, "Starting...", self)
        # Kill the 50ms spinner animation, 20 repaints/sec with compositing
        tip.rotateTimer.stop()
        # Remove QGraphicsOpacityEffect, forces offscreen render every repaint
        tip.setGraphicsEffect(None)
        # Widen and center horizontally
        tip.setFixedWidth(420)
        tip.closeButton.move(tip.width() - 24, 19)
        x = (self.width() - 420) // 2
        tip.move(x, 120)
        tip.show()

        # Override setContent to re-center on text updates
        _orig_setContent = tip.setContent
        _self_ref = self
        def _centered_setContent(text):
            _orig_setContent(text)
            tip.setFixedWidth(420)
            tip.closeButton.move(tip.width() - 24, 19)
            x = (_self_ref.width() - 420) // 2
            tip.move(x, 120)
        tip.setContent = _centered_setContent

        return tip

    def _run_qprocess(self, worker_args: list[str], tip: StateToolTip,
                       on_done: Callable, on_msg: Callable | None = None) -> None:
        """Launch a worker subprocess via QProcess.

        Args:
            worker_args: args after --worker (e.g. ["apply", game_dir, ...])
            tip: StateToolTip to update with progress
            on_done: called when process finishes (receives parsed JSON msgs list)
            on_msg: optional callback for each JSON message as it arrives
        """
        from PySide6.QtCore import QProcess, QTimer
        import json as _json
        import time as _time
        from cdumm.gui.apply_watchdog import (
            APPLY_STALL_THRESHOLD_S, is_apply_stalled, build_stall_message,
        )

        self._active_progress = tip
        proc = QProcess(self)
        _quiet_qprocess(proc)
        self._active_worker = proc

        # Pause non-essential timers
        if hasattr(self, "_db_watcher_paused"):
            self._db_watcher_paused = True
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.stop()
        if hasattr(self, '_update_timer'):
            self._update_timer.stop()

        # ``worker_command`` does the right thing on both frozen and
        # run-from-source: on the PyInstaller exe ``exe`` is CDUMM
        # itself; on run-from-source it's the Python interpreter and
        # ``-m cdumm.main`` is prepended so Python reaches CDUMM's
        # entry point before seeing ``--worker``.
        exe, args = worker_command(["--worker", *worker_args])
        _buf = [""]
        _msgs = []

        # A1 watchdog state, reset on every progress message; checked
        # by a QTimer every 10s. If the gap exceeds the threshold,
        # kill the QProcess and surface a clear error.
        _wd = {
            "last_progress_ts": _time.monotonic(),
            "last_progress_msg": None,
            "killed_by_watchdog": False,
        }

        def _on_stdout():
            data = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
            _buf[0] += data
            while "\n" in _buf[0]:
                line, _buf[0] = _buf[0].split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                _msgs.append(msg)
                if msg.get("type") == "progress":
                    _wd["last_progress_ts"] = _time.monotonic()
                    _wd["last_progress_msg"] = msg.get("msg", "")
                    try:
                        tip.setContent(f"{msg.get('msg', '')} ({msg.get('pct', 0)}%)")
                    except RuntimeError:
                        pass
                if on_msg:
                    on_msg(msg)

        watchdog = QTimer(self)
        watchdog.setInterval(10_000)  # check every 10s

        def _on_watchdog_tick():
            if proc.state() != QProcess.Running:
                watchdog.stop()
                return
            if is_apply_stalled(
                    now=_time.monotonic(),
                    last_progress_ts=_wd["last_progress_ts"],
                    threshold_s=APPLY_STALL_THRESHOLD_S):
                _wd["killed_by_watchdog"] = True
                watchdog.stop()
                logger.error(
                    "Watchdog: no progress for %ss, killing %s PID %s",
                    APPLY_STALL_THRESHOLD_S, worker_args[0],
                    proc.processId())
                proc.kill()
                stall_msg = build_stall_message(
                    phase=worker_args[0],
                    last_progress_msg=_wd["last_progress_msg"],
                    threshold_s=APPLY_STALL_THRESHOLD_S)
                try:
                    tip.setContent(tr("progress.failed") if False else
                                   f"{worker_args[0]} stopped (stalled)")
                    tip.setState(True)
                except RuntimeError:
                    pass
                InfoBar.error(
                    title=f"{worker_args[0].capitalize()} stopped",
                    content=stall_msg, duration=-1,
                    position=InfoBarPosition.TOP, parent=self)

        watchdog.timeout.connect(_on_watchdog_tick)

        def _on_finished(exit_code, exit_status):
            if _wd.get("failed_to_start"):
                # _on_proc_error already ran the full cleanup. Qt does
                # not emit finished after FailedToStart, but guard
                # anyway so cleanup can never run twice.
                return
            watchdog.stop()
            if _wd["killed_by_watchdog"]:
                # Error was already shown by the watchdog. Still
                # clean up the process + callback state.
                proc.deleteLater()
                self._active_worker = None
                self._active_progress = None
                self._resume_timers()
                # Feed a synthetic error message so on_done branches
                # that expect an error list see it.
                _msgs.append({
                    "type": "error",
                    "msg": build_stall_message(
                        phase=worker_args[0],
                        last_progress_msg=_wd["last_progress_msg"],
                        threshold_s=APPLY_STALL_THRESHOLD_S)})
                on_done(_msgs)
                return
            # Detect native worker crash (segfault / unhandled C
            # exception). When the worker dies without emitting any
            # `done`/`error` JSON, _msgs may be empty and downstream
            # handlers would silently report success. Synthesize an
            # error entry so on_done sees the failure. Round 4
            # GUI/worker audit catch.
            from PySide6.QtCore import QProcess as _QProcess
            if exit_status == _QProcess.CrashExit:
                _msgs.append({
                    "type": "error",
                    "msg": (
                        f"{worker_args[0].capitalize()} worker crashed "
                        f"(exit code {exit_code}). Likely a native "
                        f"extension hit a segfault. Try again; if it "
                        f"persists, attach the bug report and "
                        f"cdumm_worker.log to a new GitHub issue."
                    )
                })
            # Guard against the case where the user closed the main
            # window while apply was still running. By the time this
            # finished-handler fires, Qt may have already deleted the
            # tooltip's underlying C++ object, calling setContent
            # then crashes with "Internal C++ object already deleted."
            try:
                tip.setContent(tr("progress.completed"))
                tip.setState(True)
            except RuntimeError:
                pass
            try:
                proc.deleteLater()
            except RuntimeError:
                pass
            self._active_worker = None
            self._active_progress = None
            self._resume_timers()
            try:
                on_done(_msgs)
            except RuntimeError:
                pass

        def _on_stderr():
            data = proc.readAllStandardError().data().decode("utf-8", errors="replace")
            if data.strip():
                # GitHub #218: a worker actively logging to stderr is
                # alive and working, not stalled. Large mods (e.g. "No
                # Camera Auto Zoom Out In" routes thousands of actionchart
                # files into one archive) spend minutes in a phase that
                # emits stderr log lines but no structured progress
                # message, so the progress-only watchdog false-killed
                # them. Treat any stderr output as a liveness heartbeat.
                _wd["last_progress_ts"] = _time.monotonic()
                logger.debug("Worker stderr: %s", data.strip()[:500])

        def _on_proc_error(err):
            # Only FailedToStart needs handling here: for every other
            # ProcessError Qt still emits finished(), which runs the
            # normal cleanup. After FailedToStart, finished never
            # fires, so without this the app stayed Busy forever
            # (_active_worker never cleared).
            if err != QProcess.ProcessError.FailedToStart:
                return
            if _wd.get("failed_to_start"):
                return
            _wd["failed_to_start"] = True
            watchdog.stop()
            logger.error("Worker [%s] failed to start: %s",
                         worker_args[0], exe)
            try:
                tip.setContent(f"{worker_args[0]} failed to start")
                tip.setState(True)
            except RuntimeError:
                pass
            try:
                proc.deleteLater()
            except RuntimeError:
                pass
            self._active_worker = None
            self._active_progress = None
            self._resume_timers()
            InfoBar.error(
                title=f"{worker_args[0].capitalize()} failed to start",
                content=(
                    f"Could not launch the worker process ({exe}). "
                    "Antivirus may be blocking it, or the file is "
                    "missing. Check cdumm.log for details."),
                duration=-1, position=InfoBarPosition.TOP, parent=self)
            # Feed a synthetic error so on_done branches that expect
            # an error list see the failure too.
            _msgs.append({
                "type": "error",
                "msg": f"Worker process failed to start: {exe}"})
            try:
                on_done(_msgs)
            except RuntimeError:
                pass

        proc.readyReadStandardOutput.connect(_on_stdout)
        proc.readyReadStandardError.connect(_on_stderr)
        proc.finished.connect(_on_finished)
        proc.errorOccurred.connect(_on_proc_error)
        proc.start(exe, args)
        watchdog.start()
        logger.info("QProcess started [%s]: PID %s", worker_args[0], proc.processId())

    def _resume_timers(self) -> None:
        """Restart non-essential timers after worker completes."""
        if hasattr(self, '_db_poll_timer'):
            self._db_poll_timer.start(2000)
        if hasattr(self, '_update_timer'):
            self._update_timer.start(15 * 60 * 1000)
        if hasattr(self, "_db_watcher_paused"):
            self._db_watcher_paused = False
            self._stamp_db_mtime()
        QTimer.singleShot(0, self._resume_import_queue)

    # (Tool methods removed -- logic moved to individual tool pages)

    # ------------------------------------------------------------------
    # Snapshot applied state tracking
    # ------------------------------------------------------------------

    def _load_applied_state(self) -> None:
        """Load persisted applied state from DB on startup."""
        if not self._db:
            return
        try:
            rows = self._db.connection.execute(
                "SELECT id, applied FROM mods WHERE applied = 1"
            ).fetchall()
            self._applied_state = {row[0]: True for row in rows}
            if hasattr(self, 'paz_mods_page'):
                self.paz_mods_page._applied_state = dict(self._applied_state)
            logger.info("Loaded applied state: %d mods applied", len(self._applied_state))
        except Exception as e:
            logger.warning("Failed to load applied state: %s", e)

    def _snapshot_applied_state(self) -> None:
        """Save current mod enabled states as the 'applied' baseline.

        Persists to DB (applied column) so status survives across sessions.
        """
        if self._mod_manager and self._db:
            from cdumm.engine.inplace_install import was_left_out
            self._applied_state = {
                m["id"]: bool(m["enabled"]) and not was_left_out(
                    m.get("last_apply_skip_summary"))
                for m in self._mod_manager.list_mods()
            }
            # Persist to DB
            try:
                for mod_id, enabled in self._applied_state.items():
                    self._db.connection.execute(
                        "UPDATE mods SET applied = ? WHERE id = ?",
                        (1 if enabled else 0, mod_id),
                    )
                self._db.connection.commit()
            except Exception as e:
                logger.warning("Failed to persist applied state: %s", e)
            # Push to mods page so cards show "installed" vs "loaded"
            if hasattr(self, 'paz_mods_page'):
                self.paz_mods_page._applied_state = dict(self._applied_state)
                logger.info("Applied state pushed: %d mods, %d enabled",
                            len(self._applied_state),
                            sum(1 for v in self._applied_state.values() if v))

    # ------------------------------------------------------------------
    # Crash report offer
    # ------------------------------------------------------------------

    def _offer_crash_report(self) -> None:
        # "Yes" opens the report dialog with Crash preselected; its
        # Report on GitHub button copies the report and opens the crash form.
        box = look.warn(MessageBox(
            tr("dialog.previous_crash_title"),
            tr("dialog.previous_crash_body"),
            self,
        ), error=True)
        if box.exec():
            from cdumm.gui.bug_report import generate_bug_report, BugReportDialog

            report = generate_bug_report(
                self._db, self._game_dir, self._app_data_dir
            )
            dialog = BugReportDialog(report, self, is_crash=True)
            dialog.exec()

    # ------------------------------------------------------------------
    # Stubs for deferred startup check methods
    # These delegate to the same logic as the old MainWindow.
    # Implemented as no-ops until the corresponding pages/dialogs exist.
    # ------------------------------------------------------------------

    def _check_one_time_reset(self) -> bool:
        """Check if a one-time DB reset was requested. Returns True if handled."""
        from cdumm.storage.config import Config

        config = Config(self._db)
        if config.get("one_time_reset"):
            config.delete("one_time_reset")
            logger.info("One-time reset flag found -- triggering rescan")
            self._on_refresh_snapshot(skip_verify_prompt=True)
            return True
        return False

    def _check_duplicate_mods(self) -> None:
        """Surface a one-click cleanup InfoBar when the mods table holds
        multiple rows for the same name.

        The pre-v3.2 batch-import path skipped the dedup gate, so users
        who dragged a folder of all their mods back into CDUMM ended up
        with two rows for every re-imported mod, old enabled+applied
        rows still active in the engine, plus new disabled rows the
        user thought were the only ones. This method runs at startup,
        finds the dupes, and pops a banner with a "Clean up" button.

        Idempotent: silent when there are no duplicates.
        """
        if not self._mod_manager or not self._db:
            return
        try:
            from cdumm.engine.mod_dedup import find_duplicate_groups
            groups = find_duplicate_groups(self._db.connection)
        except Exception as e:
            logger.debug("duplicate-mod check failed: %s", e)
            return
        if not groups:
            return
        stale_count = sum(len(rows) - 1 for rows in groups.values())
        names = list(groups.keys())
        head = ", ".join(names[:3])
        tail = (f" +{len(names) - 3}"
                if len(names) > 3 else "")
        bar = InfoBar.warning(
            title=f"{stale_count} duplicate mod row(s) detected",
            content=(
                f"Click Clean up to merge and remove them. ({head}{tail})"),
            duration=-1,
            position=InfoBarPosition.TOP,
            parent=self,
        )
        from qfluentwidgets import PushButton
        btn = PushButton("Clean up")
        btn.setMinimumWidth(120)
        btn.clicked.connect(self._on_cleanup_duplicates_clicked)
        bar.addWidget(btn)
        self._dup_cleanup_bar = bar

    def _on_cleanup_duplicates_clicked(self) -> None:
        """Invoke the dedup cleanup and dismiss the banner."""
        if not self._mod_manager:
            return
        try:
            from cdumm.engine.mod_dedup import apply_cleanup
            results = apply_cleanup(self._mod_manager)
        except Exception as e:
            logger.warning("dedup cleanup failed: %s", e)
            InfoBar.error(
                title="Cleanup failed",
                content=str(e),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            return
        removed = sum(len(d) for _, d in results)
        bar = getattr(self, "_dup_cleanup_bar", None)
        if bar is not None:
            try:
                bar.close()
            except Exception:
                pass
            self._dup_cleanup_bar = None
        InfoBar.success(
            title="Duplicates cleaned",
            content=f"Removed {removed} stale mod row(s).",
            duration=5000, position=InfoBarPosition.TOP, parent=self)
        self._sync_db()
        self._refresh_all()

    def _check_game_updated(self) -> bool:
        """Check if the game was updated and offer the Recovery Flow.

        v3.2: replaces the plain "Rescan now?" MessageBox with a
        sticky Recovery InfoBar. Button fires RecoveryFlow which runs
        the full Fix Everything → rescan → reimport → apply chain.
        The old "Apply locked" banner from v3.1.7 stays as a second
        InfoBar so users who dismiss Recovery still see why Apply is
        disabled.

        Two trigger paths feed this same banner:

        1. ``startup_context["game_updated"]``, set in main.py when
           Steam buildid + exe-hash fingerprint changed since last
           launch. Catches Steam patches.
        2. Snapshot drift, `detect_snapshot_drift` reads the
           snapshots table and compares live PAZ file sizes against
           what CDUMM expects. Catches manual file edits, antivirus
           rewrites, and partial Steam Verify runs that didn't bump
           the buildid.
        """
        triggered = False
        body = ""
        if self._startup_context.get("game_updated"):
            triggered = True
            body = ("Click Start Recovery to verify, rescan, and "
                    "reapply your mods.")
            try:
                from cdumm.engine.cdmods_paths import get_cdmods_root
                from cdumm.engine.inplace_install import STALE_MESSAGE, Journal
                from cdumm.storage.config import Config as _Config
                if self._db and self._game_dir and Journal(get_cdmods_root(
                        _Config(self._db), self._game_dir)).exists():
                    # #458: the old in-place record must not be written
                    # from; Steam Verify is the way back.
                    body = STALE_MESSAGE
            except Exception as e:  # noqa: BLE001 - banner text only
                logger.debug("in-place journal probe failed: %s", e)
        elif self._db and self._game_dir:
            try:
                from cdumm.engine.snapshot_manager import detect_snapshot_drift
                drift, mismatches = detect_snapshot_drift(
                    self._db, self._game_dir)
                if drift:
                    triggered = True
                    sample = ", ".join(mismatches[:3])
                    extra = (f" (+{len(mismatches) - 3} more)"
                             if len(mismatches) > 3 else "")
                    body = (
                        f"{len(mismatches)} game file(s) drifted from "
                        f"the snapshot ({sample}{extra}). Click Start "
                        "Recovery to re-sync.")
                    logger.info(
                        "Snapshot drift detected, %d file(s): %s",
                        len(mismatches),
                        ", ".join(mismatches[:10]))
            except Exception as e:
                logger.debug("snapshot drift check failed: %s", e)

        if not triggered:
            return False

        self._offer_recovery_flow(
            title="Game files don't match the snapshot",
            body=body)
        # Also show the D1 "Apply locked" banner so the reason is
        # visible even if the user dismisses the Recovery InfoBar.
        InfoBar.error(
            title="Apply locked",
            content=(
                "Game files no longer match CDUMM's snapshot. Apply "
                "stays locked until a fresh rescan completes."),
            duration=-1, position=InfoBarPosition.TOP, parent=self)
        return True

    def _offer_recovery_flow(self, title: str, body: str) -> None:
        """Show the Recovery InfoBar with a Start Recovery button.

        Called from both :meth:`_check_game_updated` (startup
        ``game_updated`` flag) and from the deferred-startup
        fingerprint-mismatch branch. Single UX for both paths
        (Codex review finding 10, unified recovery trigger).
        """
        # Guard against duplicate InfoBars when called twice.
        prior = getattr(self, "_recovery_infobar", None)
        if prior is not None:
            try:
                prior.close()
            except Exception:
                pass

        bar = InfoBar.warning(
            title=title,
            content=body,
            duration=-1, position=InfoBarPosition.TOP, parent=self)

        # Add a Start Recovery button.
        from qfluentwidgets import PrimaryPushButton
        btn = PrimaryPushButton("Start Recovery")
        btn.setMinimumWidth(160)

        def _on_start_recovery() -> None:
            # Close the banner so we don't stack another one while
            # the flow runs.
            try:
                bar.close()
            except Exception:
                pass
            self._recovery_infobar = None
            try:
                from cdumm.gui.recovery_flow import RecoveryFlow
                flow = RecoveryFlow(self)
                self._recovery_flow = flow  # keep ref alive
                flow.chain_complete.connect(self._resume_import_queue)
                flow.chain_error.connect(
                    lambda _reason: self._resume_import_queue())
                flow.start()
            except Exception as e:
                logger.exception("RecoveryFlow failed to start: %s", e)
                InfoBar.error(
                    title="Recovery failed to start",
                    content=str(e),
                    duration=-1, position=InfoBarPosition.TOP,
                    parent=self)

        btn.clicked.connect(_on_start_recovery)
        bar.addWidget(btn)
        self._recovery_infobar = bar

    def _check_stale_appdata(self) -> None:
        """Detect stale data in the legacy %LocalAppData%/cdumm layout.

        Windows-only. The legacy per-user-AppData layout never existed
        on macOS or Linux, so there's no stale data to surface.

        Path is resolved through ``cdumm.platform.app_data_dir()``
        rather than a hardcoded ``Path.home() / "AppData" / "Local" /
        "cdumm"`` so the scan stays correct under redirected
        ``LOCALAPPDATA`` (Windows enterprise / one-drive setups). Two
        refuse-when-equal guards protect against ever offering to
        delete the live state directory:
          1. The resolved path equals ``self._app_data_dir``, the
             active state dir for this run.
          2. The resolved path contains the currently-open SQLite DB
             (``self._db.db_path``).
        Either short-circuit sets ``stale_appdata_checked`` so the
        scan is permanently a no-op on this install. PR #64 review
        item HIGH 1.
        """
        if not IS_WINDOWS:
            return
        try:
            from cdumm.storage.config import Config
            from cdumm.platform import app_data_dir
            config = Config(self._db)
            if config.get("stale_appdata_checked"):
                return

            appdata_dir = app_data_dir()
            # Guard 1: the resolved appdata dir IS the live state dir.
            if appdata_dir == self._app_data_dir:
                config.set("stale_appdata_checked", "1")
                return
            # Guard 2: the resolved dir contains the currently-open
            # database. Defensive in case _app_data_dir was customized
            # but the DB still happens to live in the legacy path.
            try:
                if self._db and Path(self._db.db_path).parent == appdata_dir:
                    config.set("stale_appdata_checked", "1")
                    return
            except Exception:
                pass

            if not appdata_dir.exists():
                config.set("stale_appdata_checked", "1")
                return

            has_stale = False
            for name in ["deltas", "vanilla", "cdumm.db"]:
                if (appdata_dir / name).exists():
                    has_stale = True
                    break

            if not has_stale:
                config.set("stale_appdata_checked", "1")
                return

            total_size = 0
            try:
                for f in appdata_dir.rglob("*"):
                    if f.is_file():
                        total_size += f.stat().st_size
            except Exception:
                pass
            size_mb = total_size / (1024 * 1024)

            box = look.warn(MessageBox(
                "Old Data Found",
                f"Found leftover data from an older CDUMM version in:\n"
                f"{appdata_dir}\n"
                f"({size_mb:.0f} MB)\n\n"
                f"Since v1.7.0, all mod data is stored in the CDMods folder\n"
                f"inside your game directory. This old data is no longer needed.\n\n"
                f"Delete it to free up space?",
                self,
            ))
            if box.exec():
                import shutil
                for name in ["deltas", "vanilla", "cdumm.db"]:
                    target = appdata_dir / name
                    if target.is_dir():
                        shutil.rmtree(target, ignore_errors=True)
                    elif target.is_file():
                        target.unlink(missing_ok=True)
                InfoBar.success(
                    title=tr("infobar.cleanup_complete"),
                    content=tr("infobar.cleaned_old_data", size_mb=f"{size_mb:.0f}"),
                    duration=5000, position=InfoBarPosition.TOP, parent=self)
                self._log_activity("cleanup",
                                   tr("activity.msg_removed_stale_appdata", size_mb=f"{size_mb:.0f}"))

            config.set("stale_appdata_checked", "1")
        except Exception as e:
            logger.debug("Stale appdata check failed: %s", e)

    def _check_program_files_warning(self) -> None:
        """Warn if game is installed under Program Files (admin restrictions).

        Two-tier UX:
        * First-ever launch with the game here → one-time modal with
          the full explanation of what's wrong and how to fix it.
        * Every launch after that → sticky InfoBar.warning at the top
          of the window (dismissable per session) so the user keeps
          seeing it until they move the library. Quiet one-time
          modals were getting forgotten by the time stuck-apply
          reports came in (issue #30, kai481).
        """
        try:
            if not self._game_dir:
                return
            from cdumm.gui.apply_watchdog import is_game_in_program_files
            if not is_game_in_program_files(self._game_dir):
                return

            from cdumm.storage.config import Config
            config = Config(self._db)

            # Sticky per-session banner, fires EVERY launch while
            # the game is still in Program Files.
            InfoBar.warning(
                title="Game location warning",
                content=(
                    "Crimson Desert is installed under Program Files. "
                    "Windows restricts writes here, so mods can "
                    "silently fail or get stuck during apply. Move "
                    "your Steam library to a different drive (e.g. "
                    "D:\\SteamLibrary) to fix this for good."),
                duration=-1, position=InfoBarPosition.TOP, parent=self)

            # One-time modal with the full explanation (only first
            # time we ever detect this).
            if config.get("program_files_warned"):
                return
            look.warn(MessageBox(
                "Game Location Warning",
                "Your game is installed under Program Files, which has\n"
                "restricted write permissions on Windows.\n\n"
                "This can cause issues with mod backups and configuration.\n"
                "If you experience problems, move your Steam library to\n"
                "a different drive (e.g. D:\\SteamLibrary). Steam only\n"
                "allows one library per drive, so a second folder on C:\n"
                "will be rejected with \"This drive already has a library\n"
                "folder.\" You need a separate drive.\n\n"
                "Steam -> Settings -> Storage -> Add a new library folder",
                self,
            )).exec()
            config.set("program_files_warned", "1")
        except Exception as e:
            logger.debug("Program Files warning check failed: %s", e)

    def _check_missing_sources(self) -> None:
        """Notify user about mods that have no stored source files."""
        try:
            if not self._db or not self._mod_manager:
                return
            from cdumm.storage.config import Config
            config = Config(self._db)
            if config.get("missing_sources_checked"):
                return

            sources_dir = self._cdmods_dir / "sources"
            mods = self._db.connection.execute(
                "SELECT id, name, source_path FROM mods").fetchall()
            missing = []
            for mod_id, name, source_path in mods:
                has_source = False
                src_dir = sources_dir / str(mod_id)
                if src_dir.exists():
                    try:
                        if any(src_dir.iterdir()):
                            has_source = True
                    except Exception:
                        pass
                if not has_source and source_path and Path(source_path).exists():
                    has_source = True
                if not has_source:
                    missing.append(name)

            if missing:
                names = "\n".join(f"  - {n}" for n in missing[:10])
                extra = f"\n  ...and {len(missing) - 10} more" if len(missing) > 10 else ""
                look.warn(MessageBox(
                    "Mods Need Re-import",
                    f"These mods were imported on an older version and don't have\n"
                    f"stored source files. They can't be auto-updated or reconfigured.\n\n"
                    f"{names}{extra}\n\n"
                    f"To fix this, remove each mod and drag the original download\n"
                    f"file back in. You only need to do this once per mod.",
                    self,
                )).exec()

            config.set("missing_sources_checked", "1")
        except Exception as e:
            logger.debug("Missing sources check failed: %s", e)

    def _check_bad_standalone_imports(self) -> None:
        """No longer auto-disables mods. Outdated detection in get_mod_game_status
        and Apply skip logic handle this -- the user sees 'outdated' status and
        Apply skips them unless force-applied."""
        pass

    def _check_show_update_notes(self) -> None:
        """Show patch notes when the newest notes changed since last run.

        Keyed on a SIGNATURE of the top changelog entry, not the version
        string alone. A community rebuild ships under the SAME version but
        with updated notes; gating on the version left those updated notes
        unseen in the shipped exe (AgentKush / falobos76, #191). The
        signature changes whenever the newest entry's version OR its notes
        change, so an updated build re-shows them and an unchanged relaunch
        does not. A true fresh install is stamped silently -- a brand-new
        user has no reason to see "what's new" for a version they just
        installed. ``last_seen_version`` is still stamped for anything else
        that reads it, and doubles as the "has run before" signal when
        upgrading from a pre-signature build.
        """
        import hashlib
        import json as _json

        from cdumm import __version__
        from cdumm.gui.changelog import CHANGELOG
        from cdumm.storage.config import Config

        config = Config(self._db)
        top = CHANGELOG[0] if CHANGELOG else {}
        notes_sig = hashlib.sha256(
            _json.dumps([top.get("version", ""), top.get("notes", [])],
                        ensure_ascii=False).encode("utf-8")).hexdigest()

        last_sig = config.get("last_seen_notes_sig")
        last_ver = config.get("last_seen_version")
        if last_sig == notes_sig:
            return
        config.set("last_seen_notes_sig", notes_sig)
        config.set("last_seen_version", __version__)
        if not last_sig and not last_ver:
            # Fresh install: stamp both signals, don't pop "what's new".
            return
        try:
            from cdumm.gui.changelog import PatchNotesDialog
            PatchNotesDialog(self, latest_only=True).exec()
        except Exception as e:
            logger.debug("Patch notes dialog failed to show: %s", e)

    def _on_refresh_snapshot(self, skip_verify_prompt: bool = False) -> None:
        """Trigger a full game file rescan via SnapshotWorker on a background thread."""
        if not self._db or not self._game_dir:
            return
        if self._snapshot_in_progress:
            return
        if self._active_worker:
            InfoBar.warning(
                title=tr("main.busy"), content=tr("main.busy_msg"),
                duration=3000, position=InfoBarPosition.TOP, parent=self)
            return

        # I1: snapshot-contamination guard. Before rescan touches
        # anything, sample-check live game files against stored
        # vanilla backups. If live disk differs, rescanning would
        # bake modded bytes into the snapshot and every future
        # revert would restore the wrong state. Refuse, tell the
        # user exactly what to do next.
        if self._vanilla_dir and self._vanilla_dir.exists():
            try:
                from cdumm.engine.snapshot_manager import (
                    verify_live_disk_matches_backups,
                )
                is_clean, problem_files = verify_live_disk_matches_backups(
                    self._game_dir, self._vanilla_dir)
            except Exception as e:
                logger.warning(
                    "Rescan guard check failed (%s), proceeding", e)
                is_clean, problem_files = True, []
            if not is_clean:
                shown = problem_files[:5]
                more = len(problem_files) - len(shown)
                block = "\n".join(f"  - {p}" for p in shown)
                if more > 0:
                    block += f"\n  - ...and {more} more"
                look.warn(MessageBox(
                    "Rescan Blocked, Disk Looks Modded",
                    "CDUMM detected live game files that don't match "
                    "the vanilla backups it has on disk. Rescanning "
                    "now would capture modded bytes as vanilla and "
                    "break every future Revert.\n\n"
                    f"Files that differ from their backups:\n\n"
                    f"{block}\n\n"
                    "Fix before rescan:\n"
                    "  1. Revert to Vanilla (if your backups are "
                    "valid), OR\n"
                    "  2. Run Steam's Verify Integrity, then click "
                    "Fix Everything with the Steam-verified option.",
                    self,
                ), error=True).exec()
                return

        if not skip_verify_prompt:
            box = look.warn(MessageBox(
                "Rescan Game Files",
                "This will create a new vanilla snapshot from your current game files.\n\n"
                "Have you verified your game files through Steam?\n\n"
                "  Steam -> Right-click Crimson Desert -> Properties\n"
                "  -> Installed Files -> Verify integrity of game files\n\n"
                "Only rescan after Steam verify -- otherwise the snapshot\n"
                "may capture modded files as 'vanilla'.",
                self,
            ))
            if not box.exec():
                return

        self._snapshot_in_progress = True

        tip = self._make_state_tooltip("Creating vanilla snapshot...")

        def on_snapshot_msg(msg):
            if msg.get("type") == "activity":
                self._log_activity(msg["cat"], msg["msg"], msg.get("detail", ""))

        def on_snapshot_done(msgs):
            errors = [m["msg"] for m in msgs if m.get("type") == "error"]
            if errors:
                self._snapshot_in_progress = False
                InfoBar.error(title=tr("main.snapshot_failed"), content=errors[-1],
                              duration=-1, position=InfoBarPosition.TOP, parent=self)
                return
            done_msgs = [m for m in msgs if m.get("type") == "done"]
            count = done_msgs[-1].get("count", 0) if done_msgs else 0
            # Only clear stale vanilla backups and the sibling vanilla PAMT
            # index cache (#439) AFTER SnapshotWorker passed every pre-check
            # (including the in-place journal refusal) and committed a fresh
            # snapshot. Clearing before spawning the worker destroyed the
            # user's backups whenever SnapshotWorker refused to run.
            if done_msgs and count > 0 and self._vanilla_dir:
                try:
                    from cdumm.engine.snapshot_manager import (
                        clear_vanilla_backups,
                    )
                    clear_vanilla_backups(self._vanilla_dir)
                    logger.info(
                        "Cleared stale vanilla backups and vanilla PAMT cache "
                        "after fresh snapshot")
                except Exception as e:
                    logger.warning("Failed to clear vanilla backups: %s", e)
            self._on_snapshot_finished(count)

        self._run_qprocess(
            ["snapshot", str(self._game_dir), str(self._db.db_path)],
            tip, on_snapshot_done, on_msg=on_snapshot_msg)

    def _on_snapshot_finished(self, count: int) -> None:
        """Handle snapshot completion."""
        self._snapshot_in_progress = False
        logger.info("Snapshot callback: %d files", count)
        self._sync_db()

        # The snapshot worker stamps game_version_fingerprint inside its
        # own DB transaction now (#163 fix in snapshot_manager.py), so the
        # value is already persisted by the time we get here. The old
        # main-thread write that lived here lost a cross-process lock race
        # and swallowed the error, leaving a stale fingerprint that
        # re-triggered recovery on every launch. Do not reintroduce it.

        # #315: the worker records whether it managed to stamp the game
        # version alongside the snapshot. If it couldn't — the exe was
        # briefly locked by antivirus or Steam — the OLD fingerprint is
        # still stored, so the next Apply compares live against stale and
        # blocks again, immediately after the user did the thing the
        # banner told them to do. Clearing the flag here regardless made
        # that loop silent: the rescan looked like it worked.
        stamped = self._snapshot_stamped_version()

        # D1: rescan succeeded, clear the stale-snapshot flag so
        # Apply unlocks without requiring a restart.
        if stamped and self._startup_context.get("game_updated"):
            self._startup_context["game_updated"] = False
            logger.info(
                "Cleared game_updated flag after rescan; Apply unlocked")
        elif not stamped:
            logger.warning(
                "Snapshot finished but the game version could not be read; "
                "leaving game_updated set so the state stays honest")

        # Refresh vanilla backups, ensure they match clean game state
        self._refresh_vanilla_backups()

        self._refresh_all()
        if stamped:
            InfoBar.success(
                title=tr("infobar.snapshot_complete"),
                content=tr("infobar.snapshot_complete_msg", count=count),
                duration=6000, position=InfoBarPosition.TOP, parent=self)
        else:
            InfoBar.warning(
                title=tr("infobar.snapshot_no_version"),
                content=tr("infobar.snapshot_no_version_msg", count=count),
                duration=12000, position=InfoBarPosition.TOP, parent=self)
        # GitHub #326: the Activity log outlives the toast and is where
        # someone retracing their steps looks, so it has to record what
        # actually happened rather than always claiming success.
        self._log_activity(
            "snapshot",
            tr("activity.msg_snapshot_created", count=count) if stamped
            else tr("activity.msg_snapshot_no_version", count=count))

    def _snapshot_stamped_version(self) -> bool:
        """Did the last snapshot manage to stamp the game version?

        Recorded by the snapshot worker inside the snapshot's own
        transaction (#315). Missing means an older database that predates
        the flag, which is treated as success so an upgrade doesn't start
        warning about snapshots that were in fact fine.
        """
        if not self._db:
            return True
        try:
            row = self._db.connection.execute(
                "SELECT value FROM config WHERE key = ?",
                ("last_snapshot_version_stamped",)).fetchone()
        except Exception as e:  # noqa: BLE001 -- never break the callback
            logger.debug("Could not read snapshot stamp flag: %s", e)
            return True
        if row is None or row[0] is None:
            return True
        return str(row[0]) != "0"

    def _refresh_vanilla_backups(self) -> None:
        """Ensure critical vanilla backup files exist (PAMT, PAPGT, PATHC).

        Small files (<10MB) always copy synchronously. Large PAZ files are
        normally backed up lazily during Apply via _ensure_backups, EXCEPT
        for archives that enabled JSON mods patch, those must have a
        clean vanilla copy on disk so mount-time extraction can produce a
        correct overlay. Without this, JSON mods targeting 0008/0.paz
        (inventory/stamina/skill) silently no-op.
        """
        if not self._db or not self._game_dir or not self._vanilla_dir:
            return
        import shutil
        import os
        from cdumm.engine.json_target_scanner import enabled_json_target_archives
        MAX_SYNC_SIZE = 10 * 1024 * 1024  # 10MB, PAMT/PAPGT/PATHC are all <14MB
        try:
            critical = enabled_json_target_archives(self._db)
            rows = self._db.connection.execute(
                "SELECT file_path, file_size FROM snapshots"
            ).fetchall()
            copied = 0
            critical_copied = 0
            for rel_path, file_size in rows:
                normalized = rel_path.replace("\\", "/")
                is_critical = normalized in critical
                if not is_critical and file_size and file_size > MAX_SYNC_SIZE:
                    continue  # Large PAZ files backed up lazily during Apply
                game_file = self._game_dir / rel_path.replace("/", os.sep)
                backup_file = self._vanilla_dir / rel_path.replace("/", os.sep)
                if game_file.exists() and not backup_file.exists():
                    backup_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(game_file, backup_file)
                    copied += 1
                    if is_critical:
                        critical_copied += 1
            if copied:
                logger.info(
                    "Refreshed %d vanilla backups (%d critical for JSON mods)",
                    copied, critical_copied)
        except Exception as e:
            logger.warning("Vanilla backup refresh failed: %s", e)

    # ------------------------------------------------------------------
    # Window-scoped drag and drop
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasUrls():
            event.acceptProposedAction()
            self._drop_overlay.resize(self.size())
            self._drop_overlay.show_overlay()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drop_overlay.hide_overlay()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._drop_overlay.hide_overlay()
        mime = event.mimeData()
        if mime.hasUrls():
            urls = mime.urls()
            logger.info("Drop event: %d URLs received", len(urls))
            for url in urls:
                local = url.toLocalFile()
                if local:
                    logger.info("Drop queuing: %s", Path(local).name)
                    self._on_import_dropped(Path(local))
                else:
                    logger.warning("Drop skipped non-local URL: %s",
                                   _redact_url_for_log(url.toString()))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if IS_MACOS and event.type() == event.Type.WindowStateChange:
            _picture_of_the_middle_button(self)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Reposition the update banner on resize. This lived in an earlier
        # resizeEvent that this method silently overrode, so it had stopped
        # running; fold it back in here.
        self._position_update_banner()
        if hasattr(self, '_drop_overlay'):
            self._drop_overlay.resize(self.size())
        # Center title label across the full window width
        if hasattr(self.titleBar, 'titleLabel'):
            lbl = self.titleBar.titleLabel
            lbl.adjustSize()
            lbl.move((self.width() - lbl.width()) // 2, (self.titleBar.height() - lbl.height()) // 2)

    # ------------------------------------------------------------------
    # closeEvent
    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:
        """Clean shutdown -- stop timers, quit threads, close DB, remove lock."""
        # Kill any active worker QProcess so it doesn't outlive the GUI
        # and continue writing to the DB. Earlier closeEvent only
        # stopped QThreads, leaving QProcess children running until
        # they finished naturally, orphan processes could collide
        # with the next instance's worker. Round 4 GUI/worker audit.
        active_worker = getattr(self, "_active_worker", None)
        if active_worker is not None:
            try:
                from PySide6.QtCore import QProcess as _QProcess
                if isinstance(active_worker, _QProcess):
                    if active_worker.state() != _QProcess.NotRunning:
                        active_worker.kill()
                        active_worker.waitForFinished(3000)
            except (RuntimeError, Exception) as _e:
                logger.debug("Active worker kill failed: %s", _e)
        # Stop the SystemThemeListener FIRST, it's a background thread
        # that can hold references during Qt teardown if left running.
        listener = getattr(self, "_theme_listener", None)
        if listener is not None:
            try:
                listener.terminate()
                listener.deleteLater()
            except (RuntimeError, Exception) as _e:
                logger.debug("Theme listener teardown failed: %s", _e)
        # Tear down the tray icon so it does not linger after the
        # process exits. Qt parent-teardown handles deleteLater, but
        # the visible icon can hang around in the notification area
        # for a few seconds without an explicit hide() first.
        tray = getattr(self, "_tray_icon", None)
        if tray is not None:
            try:
                tray.hide()
            except RuntimeError:
                pass
        # Stop any in-flight Update All run so its poll timer can't fire
        # _update_all_tick against a half-destroyed window during teardown.
        self._update_all_active = False
        ahead = getattr(self, "_pages_ahead", None)
        if ahead is not None:
            ahead.stop()
        # Stop timers (guard against already-deleted C++ objects, Qt may
        # have reaped children by the time closeEvent fires)
        for timer_name in (
            "_update_timer",
            "_db_poll_timer",
            "_db_change_timer",
            "_nxm_poll_timer",
            "_nexus_update_timer",
            "_update_all_timer",
            "_update_ready_timer",
        ):
            timer = getattr(self, timer_name, None)
            if timer is None:
                continue
            try:
                timer.stop()
            except RuntimeError:
                pass
        if getattr(self, "_update_dl_worker", None) is not None:
            self._update_dl_worker.stop()
            self._update_dl_thread.join(2)
        # Stop worker threads. Wrap every access in try/except because
        # shiboken raises RuntimeError('Internal C++ object already
        # deleted') if Qt's normal parent-teardown has already reaped
        # the QThread before our closeEvent runs. Seen in the debug
        # build's log at line 4192 after a clean app exit.
        for thread_name in ("_update_thread",):
            thread = getattr(self, thread_name, None)
            if thread is None:
                continue
            try:
                if thread.isRunning():
                    thread.quit()
                    thread.wait(2000)
            except RuntimeError:
                pass
        # A Game Data index build still running would be destroyed with the
        # window, and Qt aborts the process when a running QThread is
        # destroyed. Cancel it and wait; it stops after the current archive.
        game_data_page = _built_page(self, "game_data_page")
        if game_data_page is not None:
            try:
                game_data_page.stop_build()
            except RuntimeError:
                pass
            # Its unfinished changes are kept for the next launch.
            try:
                game_data_page.stop_maker()
            except RuntimeError:
                pass
        # Persist window geometry so the next launch opens at the same size/position.
        # Must happen BEFORE db.close(). Ignore errors, this is best-effort.
        if self._db:
            try:
                from cdumm.storage.config import Config
                geom = self.saveGeometry()
                Config(self._db).set("window_geometry", bytes(geom.toBase64()).decode("ascii"))
            except Exception as _e:
                logger.debug("Could not save window geometry: %s", _e)
        # Close DB
        if self._db:
            try:
                self._db.close()
            except Exception:
                pass
        # Mark clean shutdown so the atexit hook is allowed to remove
        # the running lock. Without this flag, a crash path would drop
        # through to atexit with clean_shutdown=False and the lock
        # stays, which is exactly what we want for crash detection.
        if hasattr(self, "_lock_state"):
            from cdumm.gui.running_lock import mark_clean_shutdown
            mark_clean_shutdown(self._lock_state)
        # Remove lock file now (atexit would also do this post-flag).
        if hasattr(self, "_lock_file") and self._lock_file.exists():
            try:
                self._lock_file.unlink()
            except Exception:
                pass
        super().closeEvent(event)
        # #162: when the main window was hidden (game-launch
        # hide-to-tray) at the moment close() was called, Qt does
        # not fire quitOnLastWindowClosed because there were no
        # visible primary windows to begin with. The process then
        # lingers in the background holding .gui_lock and the next
        # launch refuses with "another_running". Force the event
        # loop to exit so atexit releases the lock file handle.
        #
        # Do not do this on macOS. A native AppKit Quit event reaches
        # closeEvent while NSApplication terminate: is already on the stack;
        # synchronously calling QApplication.quit() here re-enters terminate:
        # and can segfault while Shiboken tears down QObject parent links.
        if IS_MACOS:
            return
        try:
            _qapp = QApplication.instance()
            if _qapp is not None:
                _qapp.quit()
        except Exception:
            pass
