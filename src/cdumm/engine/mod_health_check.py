"""Mod health check engine — validates mods before applying.

Detects common issues that crash the game: broken integrity chains,
duplicate PAMT entries, size mismatches, version incompatibilities.
Generates bug reports for mod authors and offers auto-fixes.
"""
import logging
import os
import struct
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from cdumm.archive.hashlittle import hashlittle
from cdumm.engine.cdmods_paths import get_cdmods_root

if TYPE_CHECKING:
    from cdumm.storage.config import Config

logger = logging.getLogger(__name__)

INTEGRITY_SEED = 0xC5EDE

# Module-level handle to the Rust parser so tests can patch it to None to
# force the pure-Python fallback (otherwise they'd have to mock cdumm_native
# + open() + parse_pamt all at once).
_NATIVE_PARSE_PAMT = None
try:
    from cdumm_native import parse_pamt as _NATIVE_PARSE_PAMT
except ImportError:
    pass


class VanillaPamtEntry(NamedTuple):
    """Immutable PAMT entry used by health-check + ENTR-import caches.

    Mirrors the subset of `PazEntry` attributes both callers read.
    Being a NamedTuple means it is hashable, immutable, and safe to
    share across callers — no mutation can leak between cache hits.
    """
    path: str
    paz_index: int
    offset: int
    comp_size: int
    orig_size: int
    flags: int = 0  # default 0 for callers that only need size/offset fields

    @property
    def compressed(self) -> bool:
        return self.comp_size != self.orig_size

    @property
    def compression_type(self) -> int:
        """0=none, 2=LZ4, 3=custom, 4=zlib — derived from flags bits 16..19."""
        return (self.flags >> 16) & 0x0F

    @property
    def encrypted(self) -> bool:
        """ChaCha20 encryption heuristic. XML entries are always encrypted.

        Note: the full PazEntry dataclass has an `_encrypted_override` for
        run-time override during extraction. We don't need that here — the
        ENTR import uses this flag only for metadata tagging, and falls
        back to speculative LZ4 decompression to detect encryption when
        the heuristic is wrong.
        """
        return self.path.lower().endswith('.xml')


@lru_cache(maxsize=32)
def _cached_vanilla_pamt_tuples(
    pamt_path: str, paz_dir: str, mtime_ns: int, size: int,
) -> tuple[VanillaPamtEntry, ...]:
    """LRU-cached parse of a PAMT (any PAMT, not just vanilla — the name
    is historical). Keyed on (path, mtime, size).

    Uses cdumm_native (Rust) when available, falls back to pure Python.
    Rust parse is ~2x faster on 396K-entry PAMTs and the returned
    NamedTuple constructors run the actual allocation in Python, which
    is ~3x faster than PazEntry dataclass. Combined: ~1.5s vs ~2.4s
    on the biggest PAMTs.

    When the file changes on disk, the key changes, so the next call
    transparently re-parses (Parso / Jedi cache pattern). Scoped to
    the calling process only — the batch-import worker is short-lived,
    so nothing persists across sessions.
    """
    if _NATIVE_PARSE_PAMT is not None:
        with open(pamt_path, "rb") as _f:
            _data = _f.read()
        dicts = _NATIVE_PARSE_PAMT(_data)
        return tuple(
            VanillaPamtEntry(
                d["path"], d["paz_index"],
                d["offset"], d["comp_size"], d["orig_size"], d["flags"],
            )
            for d in dicts
        )

    from cdumm.archive.paz_parse import parse_pamt
    entries = parse_pamt(pamt_path, paz_dir=paz_dir)
    return tuple(
        VanillaPamtEntry(
            e.path, e.paz_index, e.offset, e.comp_size, e.orig_size, e.flags,
        )
        for e in entries
    )


def _load_vanilla_pamt(pamt_path: str, paz_dir: str) -> tuple[VanillaPamtEntry, ...]:
    """Load vanilla PAMT entries with batch-scoped caching.

    Vanilla PAMTs for large game dirs (e.g. 0008/0.pamt has 1.2M entries)
    take ~9s to parse. Without a cache, a 29-mod batch that hits the
    same dir re-parses 29 times. With this wrapper, every call after
    the first is a dict lookup.
    """
    st = os.stat(pamt_path)
    return _cached_vanilla_pamt_tuples(
        pamt_path, paz_dir, st.st_mtime_ns, st.st_size,
    )


@dataclass
class HealthIssue:
    severity: str          # "critical", "warning", "info"
    code: str              # "C1", "W1", etc.
    check_name: str        # "Duplicate PAMT path"
    file_path: str         # Which file has the problem
    description: str       # Human-readable explanation
    technical_detail: str  # For bug report (exact values, offsets)
    fix_available: bool = False
    fix_description: str | None = None


def check_mod_health(
    mod_files: dict[str, Path],
    game_dir: Path,
    config: "Config | None" = None,
) -> list[HealthIssue]:
    """Run all health checks on mod files before importing.

    Args:
        mod_files: {relative_posix_path: absolute_path} of mod files
        game_dir: path to game install directory

    Returns:
        list of HealthIssue (empty = mod is healthy)
    """
    issues: list[HealthIssue] = []

    import time as _time

    pamt_files = {k: v for k, v in mod_files.items() if k.endswith(".pamt")}
    paz_files = {k: v for k, v in mod_files.items() if k.endswith(".paz")}
    papgt_files = {k: v for k, v in mod_files.items() if k.endswith(".papgt")}

    timings: dict[str, float] = {}
    _check_start = _time.perf_counter()

    # C2: PAMT hash verification
    _t = _time.perf_counter()
    for rel_path, abs_path in pamt_files.items():
        issues.extend(_check_pamt_hash(rel_path, abs_path))
    timings["C2_pamt_hash"] = _time.perf_counter() - _t

    # C3: PAPGT hash verification
    _t = _time.perf_counter()
    for rel_path, abs_path in papgt_files.items():
        issues.extend(_check_papgt_hash(rel_path, abs_path))
    timings["C3_papgt_hash"] = _time.perf_counter() - _t

    # C5: PAZ size in PAMT vs actual file size
    _t = _time.perf_counter()
    for rel_path, abs_path in pamt_files.items():
        issues.extend(_check_paz_sizes(rel_path, abs_path, mod_files, game_dir, config=config))
    timings["C5_paz_sizes"] = _time.perf_counter() - _t

    # Pre-parse each mod PAMT once — C1 and C6 both need it. Uses
    # cdumm_native (Rust) when available for the ~2x speedup on 396K-
    # entry PAMTs. We don't route through _load_vanilla_pamt here
    # because the cache wrapper's extra indirection cost outweighs the
    # savings (mod PAMTs are in temp dirs with unique paths — each mod's
    # PAMT is a fresh cache miss, so the wrapper is pure overhead).
    _mod_entries_by_pamt: dict[str, list] = {}
    if pamt_files:
        _t = _time.perf_counter()
        _parse_pamt = None
        try:
            from cdumm.archive.paz_parse import parse_pamt as _parse_pamt
        except ImportError:
            pass

        for _rel, _abs in pamt_files.items():
            try:
                if _NATIVE_PARSE_PAMT is not None:
                    _data = _abs.read_bytes()
                    _dicts = _NATIVE_PARSE_PAMT(_data)
                    _mod_entries_by_pamt[str(_abs)] = [
                        VanillaPamtEntry(
                            d["path"], d["paz_index"],
                            d["offset"], d["comp_size"], d["orig_size"],
                            d["flags"],
                        ) for d in _dicts
                    ]
                elif _parse_pamt is not None:
                    _mod_entries_by_pamt[str(_abs)] = _parse_pamt(
                        str(_abs), paz_dir=str(_abs.parent))
            except Exception as e:
                logger.warning("Mod PAMT pre-parse failed for %s: %s", _rel, e)
        timings["mod_pamt_preparse"] = _time.perf_counter() - _t

    # Vanilla PAMT prefetch — warm the LRU cache for every game dir this
    # mod touches (via .pamt OR .paz). Mods that ship a .pamt already
    # trigger a warm via _check_duplicate_paths below, but PAZ-only mods
    # skipped that path and hit a cold cache in _try_paz_entry_import
    # during file_processing_loop. Doing it here turns that cold parse
    # (~2-3s per unique dir) into a hot hit later.
    _dirs_touched = {
        k.split("/")[0] for k in list(pamt_files.keys()) + list(paz_files.keys())
        if "/" in k
    }
    if _dirs_touched:
        _t = _time.perf_counter()
        _vanilla_root = get_cdmods_root(config, game_dir) / "vanilla"
        for _dir in _dirs_touched:
            _van_pamt = _vanilla_root / _dir / "0.pamt"
            _van_paz_dir = _vanilla_root / _dir
            if not _van_pamt.exists():
                _van_pamt = game_dir / _dir / "0.pamt"
                _van_paz_dir = game_dir / _dir
            if _van_pamt.exists():
                try:
                    _load_vanilla_pamt(str(_van_pamt), str(_van_paz_dir))
                except Exception as e:
                    logger.debug("Vanilla prefetch failed for %s: %s", _dir, e)
        timings["vanilla_prefetch"] = _time.perf_counter() - _t

    # C1: Duplicate PAMT paths
    _t = _time.perf_counter()
    for rel_path, abs_path in pamt_files.items():
        issues.extend(_check_duplicate_paths(
            rel_path, abs_path, game_dir,
            mod_entries=_mod_entries_by_pamt.get(str(abs_path)),
            config=config,
        ))
    timings["C1_duplicate_paths"] = _time.perf_counter() - _t

    # C6: Record out of bounds
    _t = _time.perf_counter()
    for rel_path, abs_path in pamt_files.items():
        issues.extend(_check_record_bounds(
            rel_path, abs_path, mod_files, game_dir,
            mod_entries=_mod_entries_by_pamt.get(str(abs_path)),
        ))
    timings["C6_record_bounds"] = _time.perf_counter() - _t

    # C7: PAPGT overwrites other mods
    _t = _time.perf_counter()
    for rel_path, abs_path in papgt_files.items():
        issues.extend(_check_papgt_overwrites(rel_path, abs_path, game_dir))
    timings["C7_papgt_overwrites"] = _time.perf_counter() - _t

    # W1: Version mismatch
    _t = _time.perf_counter()
    for rel_path, abs_path in pamt_files.items():
        issues.extend(_check_version_mismatch(rel_path, abs_path, game_dir, config=config))
    timings["W1_version_mismatch"] = _time.perf_counter() - _t

    # Emit per-check timings ONLY when total health_check exceeds 1s,
    # so fast mods don't bloat the log. Sorted by cost descending so
    # the hot checks jump out first.
    total = _time.perf_counter() - _check_start
    if total >= 1.0:
        hot = sorted(timings.items(), key=lambda kv: kv[1], reverse=True)
        parts = " ".join(f"{name}={int(dt * 1000)}ms" for name, dt in hot if dt >= 0.05)
        logger.debug("[HEALTH-TIMING] total=%dms %s", int(total * 1000), parts)

    # W3: PAZ-only mod (no PAMT)
    if paz_files and not pamt_files:
        dirs_with_paz = {k.split("/")[0] for k in paz_files}
        issues.append(HealthIssue(
            severity="warning", code="W3",
            check_name="Incomplete mod (PAZ without PAMT)",
            file_path=", ".join(sorted(dirs_with_paz)),
            description=(
                "This mod includes PAZ archive files but no PAMT index files. "
                "Without updated PAMT files, the game won't know about changes "
                "to file sizes or locations inside the PAZ archives."
            ),
            technical_detail=(
                f"PAZ files: {sorted(paz_files.keys())}. "
                f"No .pamt files found in mod."
            ),
        ))

    # I1: PAPGT included (info only — CDUMM rebuilds it)
    if papgt_files:
        issues.append(HealthIssue(
            severity="info", code="I1",
            check_name="PAPGT included (auto-rebuilt)",
            file_path="meta/0.papgt",
            description=(
                "This mod includes a PAPGT file. The mod manager rebuilds "
                "PAPGT automatically after every apply, so this file will "
                "be regenerated with correct hashes."
            ),
            technical_detail="PAPGT is always rebuilt by CDUMM — mod's copy is ignored.",
        ))

    return issues


# ── Individual checks ─────────────────────────────────────────────


def _check_pamt_hash(rel_path: str, abs_path: Path) -> list[HealthIssue]:
    """C2: Verify PAMT stored hash matches computed hash."""
    data = abs_path.read_bytes()
    if len(data) < 16:
        return [HealthIssue(
            severity="critical", code="C2",
            check_name="PAMT file too small",
            file_path=rel_path,
            description="PAMT file is smaller than minimum header size (16 bytes).",
            technical_detail=f"File size: {len(data)} bytes",
        )]

    stored = struct.unpack_from("<I", data, 0)[0]
    computed = hashlittle(data[12:], INTEGRITY_SEED)

    if stored != computed:
        return [HealthIssue(
            severity="critical", code="C2",
            check_name="PAMT hash mismatch",
            file_path=rel_path,
            description=(
                "The PAMT file's integrity hash doesn't match its contents. "
                "This will cause the game to reject the archive and crash on launch."
            ),
            technical_detail=(
                f"Stored hash: 0x{stored:08X}\n"
                f"Computed hash: 0x{computed:08X}\n"
                f"Formula: hashlittle(pamt[12:], 0xC5EDE)"
            ),
            fix_available=True,
            fix_description="Recompute PAMT hash from file contents.",
        )]
    return []


def _check_papgt_hash(rel_path: str, abs_path: Path) -> list[HealthIssue]:
    """C3: Verify PAPGT stored hash matches computed hash."""
    data = abs_path.read_bytes()
    if len(data) < 16:
        return [HealthIssue(
            severity="critical", code="C3",
            check_name="PAPGT file too small",
            file_path=rel_path,
            description="PAPGT file is smaller than minimum header size.",
            technical_detail=f"File size: {len(data)} bytes",
        )]

    stored = struct.unpack_from("<I", data, 4)[0]
    computed = hashlittle(data[12:], INTEGRITY_SEED)

    if stored != computed:
        return [HealthIssue(
            severity="critical", code="C3",
            check_name="PAPGT hash mismatch",
            file_path=rel_path,
            description=(
                "The PAPGT file's integrity hash doesn't match its contents. "
                "This will crash the game on launch."
            ),
            technical_detail=(
                f"Stored hash at [4:8]: 0x{stored:08X}\n"
                f"Computed hash: 0x{computed:08X}\n"
                f"Formula: hashlittle(papgt[12:], 0xC5EDE)"
            ),
            fix_available=True,
            fix_description="Recompute PAPGT hash from file contents.",
        )]
    return []


def _check_paz_sizes(
    pamt_rel: str, pamt_path: Path,
    mod_files: dict[str, Path], game_dir: Path,
    config: "Config | None" = None,
) -> list[HealthIssue]:
    """C5: Verify PAMT PAZ size fields match actual file sizes."""
    data = pamt_path.read_bytes()
    if len(data) < 16:
        return []

    paz_count = struct.unpack_from("<I", data, 4)[0]
    if paz_count > 100:
        return []  # sanity check

    dir_name = pamt_rel.split("/")[0]
    issues = []
    off = 16

    for i in range(paz_count):
        if i > 0:
            off += 4  # separator
        if off + 8 > len(data):
            break
        _hash = struct.unpack_from("<I", data, off)[0]
        pamt_size = struct.unpack_from("<I", data, off + 4)[0]
        off += 8

        # Find the actual PAZ file (in mod, vanilla backup, or game dir)
        paz_rel = f"{dir_name}/{i}.paz"
        if paz_rel in mod_files:
            actual_size = mod_files[paz_rel].stat().st_size
        else:
            # Use vanilla backup if available (game dir may be modded/updated)
            vanilla_paz = get_cdmods_root(config, game_dir) / "vanilla" / dir_name / f"{i}.paz"
            game_paz = game_dir / dir_name / f"{i}.paz"
            if vanilla_paz.exists():
                actual_size = vanilla_paz.stat().st_size
            elif game_paz.exists():
                actual_size = game_paz.stat().st_size
            else:
                continue

        if pamt_size != actual_size:
            issues.append(HealthIssue(
                severity="critical", code="C5",
                check_name="PAZ size mismatch",
                file_path=pamt_rel,
                description=(
                    f"PAMT says {dir_name}/{i}.paz is {pamt_size:,} bytes, "
                    f"but the actual file is {actual_size:,} bytes "
                    f"(difference: {actual_size - pamt_size:+,}). "
                    f"The game will read past the end of the file and crash."
                ),
                technical_detail=(
                    f"PAMT PAZ[{i}] size field: {pamt_size:,}\n"
                    f"Actual file size: {actual_size:,}\n"
                    f"Delta: {actual_size - pamt_size:+,} bytes"
                ),
                fix_available=True,
                fix_description="Update PAMT PAZ size field to match actual file size.",
            ))

    return issues


def _check_duplicate_paths(
    pamt_rel: str, pamt_path: Path, game_dir: Path,
    mod_entries: list | None = None,
    config: "Config | None" = None,
) -> list[HealthIssue]:
    """C1: Check if mod adds files that already exist in a different PAZ.

    `mod_entries` is an optional pre-parsed list from the caller. When the
    caller parses the mod PAMT once and shares it across C1 and C6, we
    avoid parsing the same 13MB PAMT twice per mod.
    """
    try:
        from cdumm.archive.paz_parse import parse_pamt
    except ImportError:
        return []

    dir_name = pamt_rel.split("/")[0]
    mod_dir = str(pamt_path.parent)
    # Prefer vanilla backup over current game files
    vanilla_pamt = get_cdmods_root(config, game_dir) / "vanilla" / dir_name / "0.pamt"
    game_pamt = vanilla_pamt if vanilla_pamt.exists() else game_dir / dir_name / "0.pamt"
    vanilla_paz_dir = get_cdmods_root(config, game_dir) / "vanilla" / dir_name
    paz_dir = str(vanilla_paz_dir) if vanilla_paz_dir.exists() else str(game_dir / dir_name)

    if not game_pamt.exists():
        return []

    try:
        if mod_entries is None:
            mod_entries = parse_pamt(str(pamt_path), paz_dir=mod_dir)
        van_entries = _load_vanilla_pamt(str(game_pamt), paz_dir)
    except Exception as e:
        logger.warning("Failed to parse PAMT for duplicate check: %s", e)
        return []

    # Group by path
    van_by_path: dict[str, list] = {}
    for e in van_entries:
        van_by_path.setdefault(e.path, []).append(e)

    mod_by_path: dict[str, list] = {}
    for e in mod_entries:
        mod_by_path.setdefault(e.path, []).append(e)

    issues = []

    # Find paths that exist in vanilla in one PAZ but mod adds in a different PAZ
    for path, mod_list in mod_by_path.items():
        van_list = van_by_path.get(path, [])
        if not van_list:
            # New file — check if it exists in vanilla in a DIFFERENT PAZ
            # (mod adds to PAZ X, but vanilla has it in PAZ Y)
            # This is checked by seeing if vanilla has this path at all
            van_pazs = {e.paz_index for e in van_list}
            mod_pazs = {e.paz_index for e in mod_list}
            # No vanilla entries for this path — but it might exist in vanilla
            # under the same directory. We already have van_entries for this dir.
            continue

        van_pazs = {e.paz_index for e in van_list}
        mod_pazs = {e.paz_index for e in mod_list}

        # Check if mod adds entry in a PAZ that vanilla doesn't have it in
        new_pazs = mod_pazs - van_pazs
        if new_pazs:
            existing = van_list[0]
            new_entry = [e for e in mod_list if e.paz_index in new_pazs][0]
            issues.append(HealthIssue(
                severity="critical", code="C1",
                check_name="Duplicate file path",
                file_path=pamt_rel,
                description=(
                    f"`{path}` already exists in PAZ[{existing.paz_index}] "
                    f"(offset {existing.offset:,}, comp={existing.comp_size:,}). "
                    f"This mod adds a second copy in PAZ[{new_entry.paz_index}] "
                    f"(offset {new_entry.offset:,}, comp={new_entry.comp_size:,}). "
                    f"Duplicate entries in the PAMT index crash the game."
                ),
                technical_detail=(
                    f"Path: {path}\n"
                    f"Existing: PAZ[{existing.paz_index}] offset={existing.offset:,} "
                    f"comp={existing.comp_size:,} orig={existing.orig_size:,}\n"
                    f"Duplicate: PAZ[{new_entry.paz_index}] offset={new_entry.offset:,} "
                    f"comp={new_entry.comp_size:,} orig={new_entry.orig_size:,}\n"
                    f"Fix: Replace the entry in PAZ[{existing.paz_index}] instead of "
                    f"adding a new one in PAZ[{new_entry.paz_index}]."
                ),
            ))

        # Also check: mod has MORE entries for same path than vanilla
        if len(mod_list) > len(van_list):
            if not new_pazs:  # not already reported above
                issues.append(HealthIssue(
                    severity="critical", code="C1",
                    check_name="Duplicate file path (same PAZ)",
                    file_path=pamt_rel,
                    description=(
                        f"`{path}` has {len(mod_list)} entries in the mod's PAMT "
                        f"but only {len(van_list)} in vanilla. "
                        f"Duplicate entries crash the game."
                    ),
                    technical_detail=f"Path: {path}, mod entries: {len(mod_list)}, vanilla: {len(van_list)}",
                ))

    # (Previously a second loop here iterated mod_by_path to detect paths
    # absent from vanilla, but the body was empty — it's dead code that
    # walks 100K+ entries for nothing. Removed in v3.1.19a.)

    return issues


def _check_record_bounds(
    pamt_rel: str, pamt_path: Path,
    mod_files: dict[str, Path], game_dir: Path,
    mod_entries: list | None = None,
) -> list[HealthIssue]:
    """C6: Check if any PAMT records point outside PAZ file boundaries.

    `mod_entries` is an optional pre-parsed list shared with C1 so we
    parse each mod's 13MB PAMT once instead of twice.
    """
    try:
        from cdumm.archive.paz_parse import parse_pamt
    except ImportError:
        return []

    dir_name = pamt_rel.split("/")[0]

    try:
        if mod_entries is None:
            mod_entries = parse_pamt(str(pamt_path), paz_dir=str(pamt_path.parent))
        entries = mod_entries
    except Exception:
        return []

    # Get PAZ sizes
    paz_sizes: dict[int, int] = {}
    data = pamt_path.read_bytes()
    paz_count = struct.unpack_from("<I", data, 4)[0]
    off = 16
    for i in range(min(paz_count, 100)):
        if i > 0:
            off += 4
        if off + 8 > len(data):
            break
        paz_sizes[i] = struct.unpack_from("<I", data, off + 4)[0]
        off += 8

    issues = []
    for e in entries:
        paz_size = paz_sizes.get(e.paz_index)
        if paz_size is None:
            continue
        end = e.offset + e.comp_size
        if end > paz_size:
            issues.append(HealthIssue(
                severity="critical", code="C6",
                check_name="Record out of bounds",
                file_path=pamt_rel,
                description=(
                    f"`{e.path}` in PAZ[{e.paz_index}] extends past the end of the file. "
                    f"Record ends at byte {end:,} but PAZ is only {paz_size:,} bytes. "
                    f"The game will read garbage data and crash."
                ),
                technical_detail=(
                    f"Path: {e.path}\n"
                    f"Offset: {e.offset:,}, CompSize: {e.comp_size:,}, End: {end:,}\n"
                    f"PAZ[{e.paz_index}] size: {paz_size:,}\n"
                    f"Overrun: {end - paz_size:,} bytes"
                ),
            ))

    return issues


def _check_papgt_overwrites(
    rel_path: str, abs_path: Path, game_dir: Path,
) -> list[HealthIssue]:
    """C7: Check if mod's PAPGT would overwrite entries for other directories."""
    # This is info-only since CDUMM rebuilds PAPGT anyway
    return [HealthIssue(
        severity="info", code="C7",
        check_name="PAPGT will be rebuilt",
        file_path=rel_path,
        description=(
            "This mod ships a custom PAPGT file. CDUMM always rebuilds "
            "PAPGT from scratch after applying mods, so this file's "
            "hash entries will be regenerated correctly."
        ),
        technical_detail="CDUMM rebuilds PAPGT with correct hashes for all directories.",
    )]


def _check_version_mismatch(
    pamt_rel: str, pamt_path: Path, game_dir: Path,
    config: "Config | None" = None,
) -> list[HealthIssue]:
    """W1: Check if mod was built for a different game version."""
    data = pamt_path.read_bytes()
    if len(data) < 16:
        return []

    dir_name = pamt_rel.split("/")[0]
    vanilla_pamt = get_cdmods_root(config, game_dir) / "vanilla" / dir_name / "0.pamt"
    game_pamt = vanilla_pamt if vanilla_pamt.exists() else game_dir / dir_name / "0.pamt"
    if not game_pamt.exists():
        return []

    game_data = game_pamt.read_bytes()
    if len(game_data) < 16:
        return []

    # Compare PAZ count
    mod_count = struct.unpack_from("<I", data, 4)[0]
    game_count = struct.unpack_from("<I", game_data, 4)[0]

    if mod_count != game_count:
        return [HealthIssue(
            severity="warning", code="W1",
            check_name="Game version mismatch",
            file_path=pamt_rel,
            description=(
                f"This mod's PAMT has {mod_count} PAZ entries but the current "
                f"game has {game_count}. The mod may have been built for a "
                f"different version of the game."
            ),
            technical_detail=(
                f"Mod PAZ count: {mod_count}\n"
                f"Game PAZ count: {game_count}"
            ),
        )]

    # Compare sizes of PAZ files NOT included in the mod
    issues = []
    mismatches = []
    off_mod = 16
    off_game = 16

    for i in range(min(mod_count, 100)):
        if i > 0:
            off_mod += 4
            off_game += 4
        if off_mod + 8 > len(data) or off_game + 8 > len(game_data):
            break

        mod_sz = struct.unpack_from("<I", data, off_mod + 4)[0]
        game_sz = struct.unpack_from("<I", game_data, off_game + 4)[0]
        off_mod += 8
        off_game += 8

        # Only flag if the PAZ is NOT part of the mod (unmodified PAZ should match)
        paz_rel = f"{dir_name}/{i}.paz"
        if mod_sz != game_sz:
            mismatches.append((i, mod_sz, game_sz))

    if mismatches:
        detail_lines = [f"PAZ[{i}]: mod={msz:,} game={gsz:,}" for i, msz, gsz in mismatches]
        issues.append(HealthIssue(
            severity="warning", code="W1",
            check_name="Game version mismatch (PAZ sizes differ)",
            file_path=pamt_rel,
            description=(
                f"{len(mismatches)} unmodified PAZ file sizes in the mod's PAMT "
                f"don't match the current game. This mod may have been built "
                f"for a different game version and could cause issues."
            ),
            technical_detail="\n".join(detail_lines),
        ))

    return issues


# ── Bug report generation ─────────────────────────────────────────


def generate_bug_report(
    issues: list[HealthIssue],
    mod_name: str,
    mod_files: dict[str, Path],
) -> str:
    """Generate a markdown bug report for the mod author."""
    lines = [
        f"# Mod Health Report: {mod_name}",
        f"Generated by Crimson Desert Ultimate Mods Manager",
        f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
    ]

    critical = [i for i in issues if i.severity == "critical"]
    warnings = [i for i in issues if i.severity == "warning"]
    info = [i for i in issues if i.severity == "info"]

    if critical:
        lines.append(f"## CRITICAL Issues ({len(critical)})")
        lines.append("")
        lines.append("These issues will crash the game:")
        lines.append("")
        for issue in critical:
            lines.append(f"### {issue.code}: {issue.check_name}")
            lines.append(f"**File:** `{issue.file_path}`")
            lines.append("")
            lines.append(issue.description)
            lines.append("")
            lines.append("**Technical details:**")
            lines.append(f"```")
            lines.append(issue.technical_detail)
            lines.append(f"```")
            if issue.fix_description:
                lines.append(f"**Suggested fix:** {issue.fix_description}")
            lines.append("")

    if warnings:
        lines.append(f"## Warnings ({len(warnings)})")
        lines.append("")
        for issue in warnings:
            lines.append(f"### {issue.code}: {issue.check_name}")
            lines.append(f"**File:** `{issue.file_path}`")
            lines.append("")
            lines.append(issue.description)
            lines.append("")

    lines.append("## Mod Files")
    lines.append("")
    for rel_path, abs_path in sorted(mod_files.items()):
        size = abs_path.stat().st_size
        lines.append(f"- `{rel_path}` ({size:,} bytes)")
    lines.append("")

    return "\n".join(lines)


# ── Auto-fix ──────────────────────────────────────────────────────


def auto_fix_matches(
    matches: list[tuple[str, Path]],
    issues: list[HealthIssue],
    game_dir: Path,
    config: "Config | None" = None,
) -> list[tuple[str, Path]]:
    """Fix mod files based on health check issues.

    For C1 (duplicate paths): replace the mod's PAMT with a corrected
    version that updates the existing entry instead of adding a duplicate.
    Only the PAMTs a C1 issue names: another one in the mod is healthy, and
    for a folder of the mod's own there is no vanilla PAMT to start from.
    For C2/C3 (hash mismatches): recompute hashes.
    Skips files that can't be fixed.

    Returns filtered/fixed matches list.
    """
    c1_issues = [i for i in issues if i.code == "C1"]
    c2_issues = [i for i in issues if i.code == "C2"]

    if not c1_issues and not c2_issues:
        return matches

    c1_files = {i.file_path for i in c1_issues}
    fixed_matches = []
    for rel_path, abs_path in matches:
        if rel_path.endswith(".pamt") and rel_path in c1_files:
            fixed_path = _fix_duplicate_pamt(rel_path, abs_path, game_dir, config=config)
            if fixed_path:
                fixed_matches.append((rel_path, fixed_path))
                logger.info("Auto-fixed PAMT: %s", rel_path)
            else:
                # Can't fix — skip this PAMT to avoid crash
                logger.warning("Skipping broken PAMT: %s", rel_path)
        elif rel_path.endswith(".papgt"):
            # CDUMM rebuilds PAPGT — safe to skip mod's copy
            logger.info("Skipping mod PAPGT (CDUMM rebuilds it): %s", rel_path)
        else:
            fixed_matches.append((rel_path, abs_path))

    return fixed_matches


def _fix_duplicate_pamt(
    pamt_rel: str, pamt_path: Path, game_dir: Path,
    config: "Config | None" = None,
) -> Path | None:
    """Fix a PAMT with duplicate entries by starting from vanilla and
    applying only the legitimate changes (PAZ size update + record updates
    for files that were REPLACED, not duplicated).

    Returns path to fixed PAMT file, or None if unfixable.
    """
    import tempfile

    try:
        from cdumm.archive.paz_parse import parse_pamt
    except ImportError:
        return None

    dir_name = pamt_rel.split("/")[0]
    vanilla_pamt = get_cdmods_root(config, game_dir) / "vanilla" / dir_name / "0.pamt"
    game_pamt = vanilla_pamt if vanilla_pamt.exists() else game_dir / dir_name / "0.pamt"
    if not game_pamt.exists():
        return None

    try:
        mod_entries = parse_pamt(str(pamt_path), paz_dir=str(pamt_path.parent))
        van_entries = _load_vanilla_pamt(str(game_pamt), str(game_dir / dir_name))
    except Exception as e:
        logger.warning("Failed to parse PAMT for fix: %s", e)
        return None

    van_by_path = {e.path: e for e in van_entries}
    mod_by_path: dict[str, list] = {}
    for e in mod_entries:
        mod_by_path.setdefault(e.path, []).append(e)

    # Start from vanilla PAMT
    fixed_data = bytearray(game_pamt.read_bytes())
    mod_data = pamt_path.read_bytes()

    # Copy PAZ size table from mod (handles PAZ size changes)
    mod_paz_count = struct.unpack_from("<I", mod_data, 4)[0]
    van_paz_count = struct.unpack_from("<I", fixed_data, 4)[0]
    if mod_paz_count == van_paz_count:
        off = 16
        for i in range(mod_paz_count):
            if i > 0:
                off += 4
            fixed_data[off:off + 8] = mod_data[off:off + 8]
            off += 8

    # For each duplicate path: redirect the existing vanilla record
    # to point to the mod's new data location
    for path, mod_list in mod_by_path.items():
        van_entry = van_by_path.get(path)
        if not van_entry:
            continue

        # Find new entries (in PAZ that vanilla doesn't have)
        van_pazs = {e.paz_index for e in (van_by_path.get(path, [van_entry])
                     if isinstance(van_by_path.get(path), list)
                     else [van_entry])}
        new_entries = [e for e in mod_list if e.paz_index not in van_pazs]
        if not new_entries:
            # Not a duplicate — check if existing entry was modified
            for me in mod_list:
                if me.paz_index == van_entry.paz_index:
                    if (me.offset != van_entry.offset or
                            me.comp_size != van_entry.comp_size or
                            me.orig_size != van_entry.orig_size):
                        # Modified entry — patch it in fixed PAMT
                        _patch_file_record(
                            fixed_data, van_entry, me.offset,
                            me.comp_size, me.orig_size, me.paz_index)
            continue

        # Duplicate found — redirect existing entry to new data
        new_entry = new_entries[0]
        patched = _patch_file_record(
            fixed_data, van_entry, new_entry.offset,
            new_entry.comp_size, new_entry.orig_size, new_entry.paz_index)
        if patched:
            logger.info("Redirected %s: PAZ[%d]@%d -> PAZ[%d]@%d",
                        path, van_entry.paz_index, van_entry.offset,
                        new_entry.paz_index, new_entry.offset)

    # Recompute PAMT hash
    new_hash = hashlittle(bytes(fixed_data[12:]), INTEGRITY_SEED)
    struct.pack_into("<I", fixed_data, 0, new_hash)

    # Write to temp file
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pamt")
    tmp.write(bytes(fixed_data))
    tmp.close()

    logger.info("Created fixed PAMT: %s (redirected duplicates, updated PAZ sizes)",
                pamt_rel)
    return Path(tmp.name)


def _patch_file_record(
    pamt_data: bytearray, van_entry, new_offset: int,
    new_comp_size: int, new_orig_size: int, new_paz_index: int,
) -> bool:
    """Find and patch a file record in PAMT data.

    Searches for the vanilla entry's (offset, comp_size, orig_size) pattern
    and replaces with new values. Also updates paz_index in flags.

    Returns True if patched.
    """
    # File records are 20 bytes: node_ref(4) + offset(4) + comp(4) + orig(4) + flags(4)
    # Search for the unique (offset, comp_size, orig_size) triple
    target = struct.pack("<III", van_entry.offset, van_entry.comp_size, van_entry.orig_size)
    pos = pamt_data.find(target)
    if pos < 0:
        return False
    # Uniqueness guard: if the same 12-byte pattern appears again,
    # we cannot tell which record is the right one and patching the
    # first hit could corrupt an unrelated record. Refuse instead.
    second = pamt_data.find(target, pos + 1)
    if second >= 0:
        logger.warning(
            "PAMT auto-fix: pattern (offset=%d, comp=%d, orig=%d) is "
            "ambiguous (matches at %d and %d); leaving record "
            "unpatched", van_entry.offset, van_entry.comp_size,
            van_entry.orig_size, pos, second)
        return False

    # Write new values
    struct.pack_into("<III", pamt_data, pos, new_offset, new_comp_size, new_orig_size)

    # Update paz_index in flags. The chunk id is a u16 (vendored RE:
    # chunk_id u16 + u8 flags byte); the old 8-bit mask silently
    # wrapped indexes above 255 and pointed the record at the wrong
    # PAZ in >255-archive directories (audit finding, paired with the
    # same fix in archive/paz_parse.py).
    flags_pos = pos + 12
    old_flags = struct.unpack_from("<I", pamt_data, flags_pos)[0]
    new_flags = (old_flags & 0xFFFF0000) | (new_paz_index & 0xFFFF)
    struct.pack_into("<I", pamt_data, flags_pos, new_flags)

    return True
