"""Game version detection via Steam build ID + exe hash fingerprinting."""
import hashlib
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def _cached_version(game_dir_str: str, exe_mtime_ns: int, exe_size: int) -> str | None:
    """LRU-cached inner computation. Cache invalidates when the game
    exe changes (Steam update = new mtime + size)."""
    return _compute_game_version(Path(game_dir_str))


def detect_game_version(game_dir: Path) -> str | None:
    """Return a version fingerprint for the current game installation.

    Uses Steam's buildid (most reliable — changes with every update),
    plus game exe hash for definitive change detection.

    Cached per-process based on exe mtime+size; a batch import of 40
    mods pays the cost once instead of 40 times.
    """
    try:
        exe = game_dir / "bin64" / "CrimsonDesert.exe"
        if exe.exists():
            st = exe.stat()
            return _cached_version(str(game_dir), st.st_mtime_ns, st.st_size)
        # Xbox/custom install — no stable cache key, fall through to
        # direct call (still returns None cleanly if nothing detects).
        return _compute_game_version(game_dir)
    except Exception as e:
        logger.warning("Could not detect game version: %s", e)
        return None


def _compute_game_version(game_dir: Path) -> str | None:
    """Do the actual fingerprint work. Called once per (game_dir, exe) pair.

    The fingerprint must be STABLE across apply/revert cycles. Only
    inputs that change when the GAME itself is updated (Steam patch,
    file verify, manual replacement) may contribute. That means no
    PAZ/PAMT/PAPGT file measurements — those change every time
    CDUMM stages mods.

    Old versions included PAMT sizes for dirs 0000-0002, which
    flipped the fingerprint every apply/revert and made mod version
    tracking falsely report "imported on a different game version"
    for every mod. Removed in v3.1.7.
    """
    try:
        parts = []

        # Primary: Steam build ID from appmanifest — authoritative
        # "what version of the game is this" signal.
        build_id = _get_steam_build_id(game_dir)
        if build_id:
            parts.append(f"buildid:{build_id}")

        # Secondary: game exe SHA256 (first 64KB + last 64KB + size).
        # Catches patches where Steam shipped a new exe but didn't
        # bump build ID (rare but possible).
        exe = game_dir / "bin64" / "CrimsonDesert.exe"
        if exe.exists():
            parts.append(f"exe:{_hash_exe_fast(exe)}")

        if not parts:
            return None
        combined = "|".join(parts)
        return hashlib.sha256(combined.encode()).hexdigest()[:16]
    except Exception as e:
        logger.warning("Could not detect game version: %s", e)
        return None


def stamp_enabled_mods_as_current(db, game_dir: Path) -> bool:
    """Stamp every ENABLED mod's ``game_version_hash`` with the
    current fingerprint.

    Called from the GUI after a successful apply (no errors). The
    logic is: if apply succeeded, the enabled mods by definition
    produced patches that landed on the current game bytes — so
    they're "last known-good" on this version. Stamp them.

    Leaves DISABLED mods alone: their hash should keep pointing at
    the last version they were confirmed-working on, not be
    overwritten by a random apply the user ran while they were off.

    No-ops silently if the detector can't produce a fingerprint
    (missing exe, etc.) so callers don't have to guard.

    Returns True if any row was updated.
    """
    try:
        current = detect_game_version(game_dir)
        if not current:
            return False
        # Exclude mods with active skips (last_apply_skipped_count > 0).
        # Their most recent Apply produced byte-mismatch failures, so
        # they're NOT known-good on the current game version. Stamping
        # them would clear the only persistent signal users have for
        # the partial-skip state. Skipped-mod badge work, chunk 2B.
        cursor = db.connection.execute(
            "UPDATE mods SET game_version_hash = ? WHERE enabled = 1 "
            "AND game_version_hash IS NOT NULL "
            "AND game_version_hash != ? "
            "AND COALESCE(last_apply_skipped_count, 0) = 0",
            (current, current))
        db.connection.commit()
        changed = cursor.rowcount
        if changed:
            logger.info(
                "stamp_enabled_mods_as_current: %d mod(s) stamped "
                "with %s", changed, current)
        return changed > 0
    except Exception as e:
        logger.warning("stamp_enabled_mods_as_current failed: %s", e)
        return False


def backfill_stored_fingerprints(db, game_dir: Path) -> bool:
    """One-time migration: overwrite the stored game_version_fingerprint
    and every mod's game_version_hash with the new-algorithm output.

    Without this, every install upgraded from a pre-v3.1.7 CDUMM
    would see its Post-Apply Verification dialog flag every single
    mod as "imported on a different game version" forever — the
    stored hashes reflect the OLD algorithm (which mixed in PAMT
    sizes), and there's no way to reproduce those values once the
    game state moves.

    Guarded by config key ``version_detector_v2``. Runs once per
    install and silently no-ops after that.

    Returns ``True`` if migration actually ran this call, ``False``
    if it was already done.
    """
    try:
        from cdumm.storage.config import Config
        cfg = Config(db)
        if cfg.get("version_detector_v2") == "1":
            return False

        new_fp = detect_game_version(game_dir)
        if not new_fp:
            # Can't compute a fingerprint (e.g. game_dir missing);
            # leave the flag unset so next launch can retry.
            logger.info(
                "backfill_stored_fingerprints: detector returned "
                "None, deferring migration")
            return False

        db.connection.execute(
            "UPDATE mods SET game_version_hash = ? "
            "WHERE game_version_hash IS NOT NULL", (new_fp,))
        cfg.set("game_version_fingerprint", new_fp)
        cfg.set("version_detector_v2", "1")
        db.connection.commit()
        logger.info(
            "backfill_stored_fingerprints: migrated to new-algorithm "
            "fingerprint %s", new_fp)
        return True
    except Exception as e:
        logger.warning(
            "backfill_stored_fingerprints failed: %s", e)
        return False


def _hash_exe_fast(exe_path: Path) -> str:
    """Hash the first 64KB + last 64KB + file size of the exe.

    Fast (~1ms) but catches any update. Full SHA256 of a 500MB+
    Denuvo exe would take seconds.
    """
    size = exe_path.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode())
    with open(exe_path, 'rb') as f:
        h.update(f.read(65536))
        if size > 65536:
            f.seek(-65536, 2)
            h.update(f.read(65536))
    return h.hexdigest()[:12]


def _buildid_from_acf(acf: Path) -> str | None:
    """Extract the buildid value from one appmanifest file."""
    text = acf.read_text(errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('"buildid"'):
            return line.split('"')[-2]
    return None


def get_steam_build_id(game_dir: Path) -> str | None:
    """Read Steam build ID from the Crimson Desert appmanifest.

    Targets ``appmanifest_3321460.acf`` directly (same precise lookup
    as ``language.detect_steam_language``). The old "grep every
    manifest for the string Crimson Desert" approach could match a
    DLC/soundtrack manifest first and report its buildid; the name
    grep is kept only as a fallback for the case where the canonical
    manifest file is absent.
    """
    try:
        from cdumm.engine.language import STEAM_APP_ID
        from cdumm.storage.game_finder import steamapps_dir_for
        # Two levels up on Windows/Linux (.../steamapps/common/Crimson
        # Desert); further up on native macOS, where game_dir is the
        # packages folder.
        steamapps = steamapps_dir_for(game_dir)
        canonical = steamapps / f"appmanifest_{STEAM_APP_ID}.acf"
        if canonical.exists():
            return _buildid_from_acf(canonical)
        for acf in steamapps.glob("appmanifest_*.acf"):
            text = acf.read_text(errors="replace")
            if "Crimson Desert" not in text:
                continue
            bid = _buildid_from_acf(acf)
            if bid:
                return bid
    except Exception:
        pass
    return None


# Keep old name for internal use
_get_steam_build_id = get_steam_build_id


def read_plugin_version(path: Path) -> str:
    """The version an .asi or .addon64 states in itself ("0.3.0"), or "".

    Written as people write it: "1, 2, 0, 0" and "v1.2.0.0 (x64)" are both
    1.2.0. Only zeros is what a build leaves that was never given a version.
    """
    text = read_exe_file_version(path) or ""
    found = re.match(r"\s*[vV]?(\d+(?:\s*[.,]\s*\d+)*)", text)
    parts = re.findall(r"\d+", found.group(1)) if found else []
    if not any(int(part) for part in parts):
        return ""
    if len(parts) == 4 and int(parts[3]) == 0:
        del parts[3]
    return ".".join(parts)


def read_exe_file_version(exe_path: Path) -> str | None:
    """The exe's FileVersion string (e.g. "1.0.0.2976"), or None.

    ASI plugins that validate the game build report it in this form, so
    this is what a user needs in order to compare their install against
    what a plugin demands. GitHub #435 (woowoots): QuickSlotLockFilter
    refused with "exe size differs from build 1.0.0.2850" and there was
    no way inside CDUMM to see which build was actually installed.

    Read through version.dll with ctypes rather than pefile, which is an
    analysis-only dependency and is not shipped in the frozen build.
    Returns None off Windows, or whenever the resource is absent or
    unreadable; no caller should depend on it being present.
    """
    if os.name != "nt" or not exe_path or not Path(exe_path).is_file():
        return None
    try:
        import ctypes
        from ctypes import wintypes
        ver = ctypes.WinDLL("version", use_last_error=True)
        path = str(exe_path)
        size = ver.GetFileVersionInfoSizeW(wintypes.LPCWSTR(path), None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(
                wintypes.LPCWSTR(path), 0, size, buf):
            return None
        block = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ver.VerQueryValueW(
                buf, wintypes.LPCWSTR(r"\VarFileInfo\Translation"),
                ctypes.byref(block), ctypes.byref(length)) or not length.value:
            return None
        # Translation is an array of (langID, codepage) WORD pairs; the
        # first one is what the string table is keyed on.
        lang, page = ctypes.cast(
            block, ctypes.POINTER(wintypes.WORD * 2)).contents
        sub = rf"\StringFileInfo\{lang:04x}{page:04x}\FileVersion"
        if not ver.VerQueryValueW(
                buf, wintypes.LPCWSTR(sub),
                ctypes.byref(block), ctypes.byref(length)) or not length.value:
            return None
        text = ctypes.wstring_at(block, length.value).strip("\x00").strip()
        return text or None
    except Exception as e:                                  # noqa: BLE001
        logger.debug("Could not read FileVersion from %s: %s", exe_path, e)
        return None
