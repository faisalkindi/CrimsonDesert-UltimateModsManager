"""Experimental runtime-plugin install for games with a signed archive index.

Game 2.04 and newer sign ``meta/0.papgt`` with a 64-byte trailer nobody can
recompute, so CDUMM's overlay route can't be used there (#458). This module
is the opt-in runtime-plugin route: instead of modifying any ``.paz``,
``.pamt``, ``meta/0.papgt``, ``meta/0.paver`` or ``meta/0.pathc`` in the
game folder, Apply writes each modded entry's final decompressed bytes under
``bin64/cdumm/files/`` and writes ``bin64/cdumm/manifest.tsv`` (plus
``bin64/cdumm/0.pathc`` when textures are modded) for ``CdummRuntime.asi``
to serve at runtime.

Safety invariants:
* Never touches any archive or index file in the game folder (``.paz``,
  ``.pamt``, ``meta/0.papgt``, ``meta/0.paver``, ``meta/0.pathc``).
* Mutually exclusive with the in-place archive route (``inplace_signed_installs``):
  if both settings are enabled, or if an in-place journal is on record, Apply
  refuses before writing anything.
* Sizes may change (whole decoded files are served), while keeping PR #516's
  byte-patch guards: refuse JSON byte patches without checkable ``original``
  bytes, refuse any change on a game 2.06 data table not produced by CDUMM's
  2.06 value writer, and refuse any mod that targets a DLC file (``dlc/``).
* DLC table copies: CDUMM's own verified 2.06 value writes are mirrored onto
  the DLC copy of the same table (``<table>.dlc_01.staticinfobody``) when
  that copy holds an edited record, because the game reads the DLC copy too
  and it would shadow the base edit. Only copies pinned in the write
  policies' ``dlc_tables`` take the mirror, through the same final gates as
  base tables; a copy that holds an edited record but can't take the mirror
  refuses the Apply (``mirror_dlc_table_entries``). The game merges a DLC
  copy into its table record by record when the DLC loads (a DLC record
  replaces the base record of the same key; ``mergeKeyWithDLC`` in the
  2.07.03 executable), so Format 3 intents on a record only a DLC copy
  holds, and store rows naming an item only the DLC has, are written into
  the DLC copy only (``format3_207`` routes them; ``mirror_dlc_replays``
  serves them even when the base table doesn't change).
* Tables only a DLC has (``format3_206.dlc_only``: factionmanagement and
  four more in dlc_01) have no base table to mirror from. The Format 3
  engine builds one from the DLC's own files like a base table, and
  ``plan_dlc_only_tables`` serves the changed pair at the DLC's own game
  path, through the same final gate. On a game without the DLC a mod's
  changes to them are left out before this (``dlc_only_missing``).
* Textures (``.dds``) are served only when a staged ``bin64/cdumm/0.pathc``
  can be built cleanly from vanilla ``meta/0.pathc`` via the fixed
  ``pathc_handler``; otherwise ``.dds`` entries are refused. A served
  texture's ``dwReserved1[0..3]`` always equals its staged record's ``m``.
  Every texture CDUMM prepared (a mod's own plain file, a loose-file entry
  delta, a texture-mod PAZ payload) is served as the plain uncompressed DDS
  with ``m=(0, 0, 0, 0)``; only a Pearl Abyss payload CDUMM cannot lay out
  is served as is, under its own sizes (``runtime_plain_dds``).
* Ordered commit, not an atomic one: each served file and the optional
  staged ``0.pathc`` is written via temp file + fsync + ``os.replace`` onto
  its own path under ``cdumm/``, and ``manifest.tsv`` is renamed into place
  **last**. Served files are replaced in place, so a failure between those
  writes and the manifest rename leaves the previous manifest naming files
  whose bytes may have changed. ``CdummRuntime`` then drops each such line
  on its size/sha256 check (the game reads its own copy of that file; a
  changed staged ``0.pathc`` makes it patch nothing, and any dropped ``.dds``
  turns all textures off),
  ``post_apply_issues`` reports the mismatch, and the next Apply or Revert
  puts it right.
* Revert deletes ``manifest.tsv`` **first** (making ``CdummRuntime.asi`` an
  inert no-op), then removes staged ``0.pathc`` and ``files/``, leaving
  ``CdummRuntime.asi`` and the ASI loader in ``bin64/``.
* macOS: Steam's Launch Options run ``<packages>/cdumm/launch.sh``
  (``"<path>" %command%``), which starts the game with
  ``libCdummRuntime.dylib`` inserted when it is there and without it when it
  isn't. Mac Steam runs the line's first word as a program (it does no
  ``NAME=value`` assignment, so a ``DYLD_INSERT_LIBRARIES=...`` line fails with
  "OS Error 260"), and the game crashes at startup when started outside Steam
  while Steam runs. Apply writes ``launch.sh``; Revert never deletes it, and
  "Remove runtime plugin" keeps it while Steam's Launch Options name it.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shlex
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from cdumm.engine.apply_progress import tick

logger = logging.getLogger(__name__)

SETTING_KEY = "runtime_plugin_signed_installs"
INPLACE_SETTING_KEY = "inplace_signed_installs"
INPLACE_JOURNAL_REL = Path("inplace") / "journal.json"
F3_206_TAG = "_f3_206"
#: A mod's byte patch on a game 2.06+ table that the Apply took out and
#: translated into field edits (bytepatch_translate): it is never written
#: as bytes, so it is not refused here. Only CDUMM sets it.
BYTEPATCH_TAKEN_TAG = "_bp206_taken"
#: A change from CDUMM's Format 3 engine (format3_207) that resizes a
#: game 2.06+ table; only CDUMM sets it (the Apply strips it from mods).
F3_206_REBUILD_TAG = "_f3_206_rebuild"
#: The op log the engine attaches to its changes (format3_207.OPS_KEY).
F3_206_OPS_KEY = "_f3_206_ops"

MANIFEST_MAGIC = "cdumm-runtime-manifest"
MANIFEST_VERSION = 1
MAX_GAME_PATH_LEN = 1024
MAX_FILE_SIZE = 0xFFFF_FFFF  # 4 GiB - 1 (game offsets/sizes are u32)

PLUGIN_FILENAME = "CdummRuntime.asi"
PLUGIN_DISABLED_FILENAME = "CdummRuntime.asi.disabled"
MACOS_PLUGIN_FILENAME = "libCdummRuntime.dylib"
MACOS_LAUNCHER_FILENAME = "launch.sh"
MACOS_LAUNCHER_LOG_NAME = "launch.log"
#: Where the Steam build's game binary sits from ``<packages>/cdumm/``.
MACOS_STEAM_GAME_REL = "../../CrimsonDesert_Steam.app/Contents/MacOS/CrimsonDesert_Steam"
LOADER_FILENAME = "winmm.dll"
RUNTIME_SUBDIR = "cdumm"
FILES_SUBDIR = "files"
MANIFEST_NAME = "manifest.tsv"
STAGED_PATHC_NAME = "0.pathc"
_MACOS_EXEC_NAMES = ("CrimsonDesert_Steam", "CrimsonDesert")
_MH_MAGIC_64 = 0xFEED_FACF
_CPU_TYPE_ARM64 = 0x0100_000C
_LC_UUID = 0x1B

CONFLICT_MESSAGE = (
    "Both experimental install settings are turned on:\n"
    "  - \"Install mods through the CDUMM runtime plugin (experimental)\"\n"
    "  - \"Install mods by editing archives in place (experimental)\"\n\n"
    "Turn off one of them in Settings > Game. The runtime plugin route "
    "serves loose files without touching any game archive, while the "
    "in-place route edits archives directly; they cannot be enabled at the "
    "same time."
)

INPLACE_JOURNAL_CONFLICT_MESSAGE = (
    "CDUMM still has mods installed in place on this game (CDMods/inplace/"
    "journal.json exists). Revert those in-place edits first (or verify the "
    "game files in Steam and run Fix Everything), then apply through the "
    "runtime plugin route."
)

MACOS_RUNTIME_UNAVAILABLE_MESSAGE = (
    "This CDUMM build doesn't include the macOS runtime plugin "
    "(libCdummRuntime.dylib), so it can't install mods on this game version "
    "on macOS, and nothing was changed. Release builds leave the plugin out "
    "for now; builds made with CDUMM_MACOS_RUNTIME=1 ./scripts/build-macos.sh "
    "include it."
)

SIGNED_INDEX_MACOS_NO_PLUGIN_MESSAGE = (
    "This CDUMM build can't install mods on this game version on macOS. "
    "It doesn't include the macOS runtime plugin (libCdummRuntime.dylib), "
    "so the setting \"Install mods through the CDUMM runtime plugin "
    "(experimental)\" isn't shown in Settings > Game. Use a CDUMM "
    "build that includes the plugin, or build CDUMM yourself with "
    "CDUMM_MACOS_RUNTIME=1 ./scripts/build-macos.sh.\n\n"
    "Why this appeared: this game version rejects a modified archive list, "
    "so CDUMM can't install or remove mods on it the usual way. Your game "
    "files were left untouched. If another mod tool already changed them, "
    "verify the game files in Steam to restore them.\n\n"
    "There's also Settings > Game > \"Install mods by editing archives in "
    "place (experimental)\", an untested fallback.")

RUNTIME_STATE_CONFLICT_MESSAGE = (
    "CDUMM still serves mods through the runtime plugin on this game "
    "(bin64/cdumm/ holds manifest.tsv, a staged 0.pathc or served files). "
    "The in-place route edits the game's archives, and the runtime plugin "
    "would keep serving its old files over them. Use Revert first (it "
    "removes the runtime plugin's manifest and files), then apply with the "
    "in-place setting."
)

SETTING_OFF_MESSAGE = (
    "CDUMM has an active runtime plugin manifest in cdumm/manifest.tsv, but "
    "Settings > \"Install mods through the CDUMM runtime plugin "
    "(experimental)\" is now off. Use Revert to remove the manifest and "
    "served files, or turn the setting back on."
)

TABLE_206_WHY = (
    "on this game version every data table has a new binary layout (each "
    "record opens with its key and a u32); CDUMM refuses any change to such "
    "a table that its own Format 3 table writer didn't make (byte patches "
    "on a table's records reach that writer as field edits when CDUMM can "
    "translate them; a change to a table's header never does)"
)

#: Where the game keeps its data tables, the DLC's among them.
DLC_TABLE_DIR = "gamedata/binarystaticinfo__/bin"

DLC_WHY = (
    "mods that target DLC files are refused on the runtime plugin route "
    "(CDUMM only mirrors its own checked table value writes onto pinned "
    "DLC table copies)"
)


class RuntimeApplyRefused(RuntimeError):
    """The runtime plugin route refused; nothing in bin64/cdumm was committed."""

    def __init__(self, message: str, reasons: Iterable[str] = ()) -> None:
        self.reasons = list(reasons)
        if self.reasons:
            shown = self.reasons[:8]
            more = len(self.reasons) - len(shown)
            message = message + "\n\n" + "\n".join(f"- {r}" for r in shown)
            if more > 0:
                message += f"\n- ...and {more} more"
        super().__init__(message)


# ── settings & paths ─────────────────────────────────────────────────


def _read_bool_setting(db_path: Path, key: str) -> bool:
    try:
        if not Path(db_path).is_file():
            return False
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            row = con.execute(
                "SELECT value FROM config WHERE key = ?",
                (key,),
            ).fetchone()
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError) as e:
        logger.debug("runtime setting read failed for %s: %s", key, e)
        return False
    return bool(row) and str(row[0]).strip().lower() == "true"


def setting_enabled_in_db(db_path: Path) -> bool:
    """True when the runtime plugin opt-in is enabled in ``cdumm.db``."""
    return _read_bool_setting(db_path, SETTING_KEY)


def inplace_setting_enabled_in_db(db_path: Path) -> bool:
    """True when PR #516's in-place opt-in is enabled in ``cdumm.db``."""
    return _read_bool_setting(db_path, INPLACE_SETTING_KEY)


def check_setting_conflict(
    db_path: Path,
    cdmods_root: Path | None = None,
) -> None:
    """Raise :class:`RuntimeApplyRefused` if both signed-game routes are on
    or if an in-place install journal is still active."""
    if (setting_enabled_in_db(db_path)
            and inplace_setting_enabled_in_db(db_path)):
        raise RuntimeApplyRefused(CONFLICT_MESSAGE)
    if cdmods_root is not None:
        journal = Path(cdmods_root) / INPLACE_JOURNAL_REL
        if journal.exists():
            raise RuntimeApplyRefused(INPLACE_JOURNAL_CONFLICT_MESSAGE)


def find_macos_game_binary(game_dir: Path) -> Path | None:
    """Locate the native macOS Mach-O executable for ``game_dir`` (which is
    normally the ``packages/`` folder), or ``None`` if not a native macOS
    install.

    Checks both the Steam layout (``<root>/packages`` alongside
    ``<root>/CrimsonDesert_Steam.app/Contents/MacOS/CrimsonDesert_Steam``),
    a flattened test layout (``<root>/Contents/MacOS/CrimsonDesert_Steam``),
    and a bundled ``.app/Contents/Resources/packages`` layout.
    """
    gd = Path(game_dir).resolve()
    if (gd / "bin64" / "CrimsonDesert.exe").is_file():
        return None
    candidates: list[Path] = []
    parent = gd.parent
    for name in _MACOS_EXEC_NAMES:
        candidates.append(parent / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / name)
        candidates.append(parent / "Crimson Desert.app" / "Contents" / "MacOS" / name)
        candidates.append(parent / "Contents" / "MacOS" / name)
        # Nested: <Name>.app/Contents/Resources/packages -> ../../MacOS/<name>
        candidates.append(parent.parent / "MacOS" / name)
    for c in candidates:
        if c.is_file():
            return c
    # Fallback: any sibling *.app bundle next to packages/.
    try:
        for app in sorted(parent.glob("*.app")):
            for name in _MACOS_EXEC_NAMES:
                c = app / "Contents" / "MacOS" / name
                if c.is_file():
                    return c
    except OSError:
        pass
    return None


def is_macos_game_dir(game_dir: Path) -> bool:
    """True when ``game_dir`` is a native macOS install (no Windows
    ``bin64/CrimsonDesert.exe``, and either a native Mach-O game binary sits
    next to/above it or ``<game_dir>/cdumm/`` is already active)."""
    gd = Path(game_dir)
    if (gd / "bin64" / "CrimsonDesert.exe").is_file():
        return False
    if find_macos_game_binary(gd) is not None:
        return True
    return not (gd / "bin64").is_dir() and (gd / RUNTIME_SUBDIR).is_dir()


MACOS_LAUNCHER_PATH_REFUSED_MESSAGE = (
    "The game folder's path ({path}) has a double quote, a backslash, a $ "
    "or a backquote in it. Steam's Launch Options can't name CDUMM's "
    "launch.sh there reliably, so the runtime plugin couldn't load, and "
    "nothing was changed. Rename the folder that has it (or move the game "
    "to another Steam library), then Apply again."
)

MACOS_PLUGIN_PATH_COLON_MESSAGE = (
    "The game folder's path ({path}) has a \":\" in it (a \"/\" in a folder "
    "or drive name in Finder). macOS can't load CDUMM's runtime plugin from "
    "there: DYLD_INSERT_LIBRARIES is a \":\"-separated list. Nothing was "
    "changed. Rename the folder or drive that has it (or move the game to "
    "another Steam library), then Apply again."
)

# Characters the Launch Options line won't carry inside its double quotes:
# how Mac Steam reads them there is unproven (only spaces are, through
# "Application Support").
_LAUNCH_LINE_UNSAFE_CHARS = frozenset('"\\$`')


def macos_launcher_path(game_dir: Path) -> Path:
    """``<runtime_dir>/launch.sh``: the script Steam's Launch Options run
    on macOS (:func:`macos_steam_launch_options`)."""
    return runtime_dir(game_dir) / MACOS_LAUNCHER_FILENAME


def macos_steam_launch_options(game_dir: Path) -> str:
    """The Steam Launch Options line that starts native macOS Crimson Desert
    through this install's ``launch.sh``: its absolute path in double
    quotes, then `` %command%``.

    Mac Steam runs the line's first word as a program and honours double
    quotes (the default library path has a space in "Application
    Support"). How it treats a double quote, a backslash, ``$`` or a
    backquote inside them is unproven, so a path holding one (or a control
    character) is refused (:class:`RuntimeApplyRefused`,
    :data:`MACOS_LAUNCHER_PATH_REFUSED_MESSAGE`).
    """
    return _launch_options_line(_launcher_abs(macos_launcher_path(game_dir)).as_posix())


def _launcher_abs(launcher: Path) -> Path:
    """``launcher`` with its folder resolved but not the file itself, so a
    symlinked ``launch.sh`` is still named as ``launch.sh``."""
    return launcher.parent.resolve() / launcher.name


def _launch_options_line(path_text: str) -> str:
    """``"<path_text>" %command%``, refusing what
    :func:`macos_steam_launch_options` refuses."""
    if (any(c in _LAUNCH_LINE_UNSAFE_CHARS for c in path_text)
            or any(ord(c) < 0x20 for c in path_text)):
        raise RuntimeApplyRefused(
            MACOS_LAUNCHER_PATH_REFUSED_MESSAGE.format(path=path_text))
    return f'"{path_text}" %command%'


# Characters a game path embedded in launch.sh may not hold: it sits inside
# a double-quoted shell word.
_LAUNCHER_UNSAFE_CHARS = frozenset('"$`\\\n\r\0')


def macos_launcher_script(game_rel: str = MACOS_STEAM_GAME_REL) -> str:
    """The text of ``launch.sh`` (LF line endings), for a game binary at
    ``game_rel`` from the script's own folder: one or more leading ``..``
    then the path down to the binary, ``/``-separated.

    The script finds its own folder and the game from its own path (Steam
    passes ``$`` instead of the game's path), puts ``DYLD_INSERT_LIBRARIES``
    on the plugin only when ``libCdummRuntime.dylib`` is there, isn't empty
    and its path has no ``:`` (``DYLD_INSERT_LIBRARIES`` is a ``:``-separated
    list, so dyld would stop the game), appends one line per launch to
    ``launch.log`` (date, argument count, ``SteamAppId`` and whether the
    plugin goes in; the log starts over past 64 KiB), and execs the game
    with no arguments.

    Nothing but a game that isn't executable stops it: the log is reset
    with ``rm`` and written with ``printf``, regular utilities whose failure
    a POSIX shell (macOS ``/bin/sh`` is bash in POSIX mode) carries on past,
    where a failed redirection on ``:`` would end the script before the
    game starts. Raises ``ValueError`` for a ``game_rel`` of another shape
    or holding a character the shell would read (``"``, ``$``, backquote,
    backslash, a line break).
    """
    parts = game_rel.split("/")
    ups = 0
    while ups < len(parts) and parts[ups] == "..":
        ups += 1
    rest = parts[ups:]
    if (ups == 0 or not rest
            or any(p in ("", ".", "..") for p in rest)
            or any(c in _LAUNCHER_UNSAFE_CHARS for c in game_rel)):
        raise ValueError(f"unsupported game path for launch.sh: {game_rel!r}")
    updirs = "/".join([".."] * ups)
    sub = "/".join(rest)
    return (
        "#!/bin/sh\n"
        "# Written by CDUMM (Crimson Desert Ultimate Mods Manager) for its\n"
        "# runtime plugin on macOS. CDUMM rewrites this file when you Apply.\n"
        "#\n"
        "# Steam's Launch Options for Crimson Desert run this script\n"
        "# (\"<path of this file>\" %command%). It starts the game with CDUMM's\n"
        f"# runtime plugin ({MACOS_PLUGIN_FILENAME} in this folder) when the\n"
        "# plugin is there, and without it when it isn't. It only starts the\n"
        "# game, so it is safe to keep. Delete that Launch Options line in Steam\n"
        "# before deleting this file: Steam can't start the game while the line\n"
        "# names a file that isn't there (\"OS Error 260\").\n"
        'HERE="$(cd "$(dirname "$0")" && pwd)"\n'
        f'GAME="$(cd "$HERE/{updirs}" && pwd)/{sub}"\n'
        f'PLUGIN="$HERE/{MACOS_PLUGIN_FILENAME}"\n'
        f'LOG="$HERE/{MACOS_LAUNCHER_LOG_NAME}"\n'
        "# One line per launch; the log starts over once it passes 64 KiB.\n"
        "# Only regular utilities touch the log (rm, printf), so a log that\n"
        "# can't be written never stops the game.\n"
        'if [ -L "$LOG" ] || [ -n "$(find "$LOG" -size +64k 2>/dev/null)" ]; then\n'
        '    rm -f "$LOG" 2>/dev/null\n'
        "fi\n"
        'NOTE="$(date) launch: $# arg(s), SteamAppId=${SteamAppId:-unset}"\n'
        'if [ ! -x "$GAME" ]; then\n'
        "    printf '%s\\n' \"$NOTE, not started: no executable game at $GAME\""
        ' 2>/dev/null >> "$LOG"\n'
        "    exit 1\n"
        "fi\n"
        'if [ ! -f "$PLUGIN" ] || [ ! -s "$PLUGIN" ]; then\n'
        "    printf '%s\\n' \"$NOTE, starting without the plugin (not installed,"
        " or empty)\""
        ' 2>/dev/null >> "$LOG"\n'
        "else\n"
        '    case "$PLUGIN" in\n'
        "    *:*)\n"
        "        # DYLD_INSERT_LIBRARIES is a ':'-separated list: dyld would\n"
        "        # stop the game on the halves of this path.\n"
        "        printf '%s\\n' \"$NOTE, starting without the plugin (its path"
        " has a ':')\" 2>/dev/null >> \"$LOG\"\n"
        "        ;;\n"
        "    *)\n"
        "        printf '%s\\n' \"$NOTE, starting with the plugin\""
        ' 2>/dev/null >> "$LOG"\n'
        '        export DYLD_INSERT_LIBRARIES="$PLUGIN"\n'
        "        ;;\n"
        "    esac\n"
        "fi\n"
        "# Steam passes \"$\" here, not the game's path, so the game starts from\n"
        "# its own path, with no arguments.\n"
        'exec "$GAME"\n'
    )


def macos_launcher_game_rel(game_dir: Path) -> str:
    """Where this install's game binary sits from ``<runtime_dir>``, as
    :func:`macos_launcher_script` takes it (``../../CrimsonDesert_Steam.app/
    Contents/MacOS/CrimsonDesert_Steam`` on Steam's layout). Raises
    :class:`RuntimeApplyRefused` when there is no binary or the path doesn't
    fit the script."""
    binary = find_macos_game_binary(game_dir)
    if binary is None:
        raise RuntimeApplyRefused(
            f"Cannot write {MACOS_LAUNCHER_FILENAME}: no macOS game binary "
            f"was found for {game_dir}")
    rel = Path(os.path.relpath(binary, runtime_dir(game_dir).resolve())).as_posix()
    try:
        macos_launcher_script(rel)
    except ValueError as e:
        raise RuntimeApplyRefused(
            f"Cannot write {MACOS_LAUNCHER_FILENAME}: the game binary's path "
            f"{binary} has a character the script can't hold ({e})") from e
    return rel


def install_macos_launcher(game_dir: Path) -> str:
    """Write ``<runtime_dir>/launch.sh`` (:func:`macos_launcher_script`)
    atomically (temp file, fsync, rename) with mode 0755, unless it already
    holds that text with that mode.

    Returns ``"present"``, ``"installed"`` or ``"updated"`` (an older or
    changed copy, so a later CDUMM fixes the script it wrote before). A copy
    with the right text whose mode has every 0755 bit counts as present (an
    exFAT or FAT library gives every file 0777 and ignores chmod).
    Refuses (:class:`RuntimeApplyRefused`) when ``launch.sh`` or the runtime
    folder is a symlink, so nothing is written through one, and when
    ``launch.sh`` is a folder (:func:`macos_launcher_write_refusal`).
    """
    why = macos_launcher_write_refusal(game_dir)
    if why is not None:
        raise RuntimeApplyRefused(why)
    dst = macos_launcher_path(game_dir)
    data = macos_launcher_script(macos_launcher_game_rel(game_dir)).encode("utf-8")
    existed = dst.exists()
    if _launcher_current(dst, data):
        return "present"
    try:
        _write_durable(dst, data, mode=0o755)
    except OSError as e:
        raise RuntimeApplyRefused(
            f"Failed to write {MACOS_LAUNCHER_FILENAME} into {dst}: {e}") from e
    return "updated" if existed else "installed"


def _launcher_current(dst: Path, data: bytes) -> bool:
    """True when ``dst`` is a file holding ``data`` that macOS can run (its
    mode has every 0755 bit; Windows has no mode to check)."""
    try:
        return (dst.is_file() and dst.read_bytes() == data
                and (os.name == "nt"
                     or (dst.stat().st_mode & 0o755) == 0o755))
    except OSError:
        return False


def macos_launcher_write_refusal(game_dir: Path) -> str | None:
    """Why CDUMM won't write ``launch.sh`` for ``game_dir``, or ``None``:
    the runtime folder or ``launch.sh`` is a symlink (nothing is written
    through one), or ``launch.sh`` is a folder (not the script CDUMM
    writes, so it is left alone)."""
    rdir = runtime_dir(game_dir)
    dst = rdir / MACOS_LAUNCHER_FILENAME
    for p in (rdir, dst):
        if p.is_symlink():
            return f"Refusing to write {MACOS_LAUNCHER_FILENAME}: {p} is a symlink"
    if dst.is_dir():
        return (f"Refusing to write {MACOS_LAUNCHER_FILENAME}: {dst} is a "
                f"folder, not the script CDUMM writes. Move or delete it, "
                f"then Apply again.")
    return None


def macos_launcher_plugin_path_refusal(game_dir: Path) -> str | None:
    """:data:`MACOS_PLUGIN_PATH_COLON_MESSAGE` when the folder ``launch.sh``
    runs from has a ``:`` in its path (a ``/`` in a Finder name), else
    ``None``. ``DYLD_INSERT_LIBRARIES`` is a ``:``-separated list, so the
    plugin can't load from there (``launch.sh`` then starts the game
    without it). A Windows drive prefix (in tests) doesn't count."""
    folder = _launcher_abs(macos_launcher_path(game_dir)).parent
    text = folder.as_posix()[len(folder.drive):]
    if ":" not in text:
        return None
    return MACOS_PLUGIN_PATH_COLON_MESSAGE.format(path=folder.as_posix())


def is_macos_steam_game(game_dir: Path) -> bool:
    """True for a native macOS game that Steam starts: its path says
    ``steamapps``, or its game binary is Steam's ``CrimsonDesert_Steam``
    (say, a game folder reached through a symlink whose path doesn't name
    ``steamapps``). Started outside Steam while Steam runs, that game
    crashes at startup, so CDUMM launches it through Steam only."""
    gd = Path(game_dir)
    if not is_macos_game_dir(gd):
        return False
    from cdumm.storage.game_finder import is_steam_install
    if is_steam_install(gd):
        return True
    binary = find_macos_game_binary(gd)
    return binary is not None and binary.name == "CrimsonDesert_Steam"


def macos_steam_running() -> bool | None:
    """Whether the Steam client (``steam_osx``) is running on this Mac:
    ``True``, ``False``, or ``None`` when that can't be told (another OS, or
    ``pgrep`` missing or failing). Read-only."""
    if sys.platform != "darwin":
        return None
    try:
        res = subprocess.run(["pgrep", "-x", "steam_osx"], capture_output=True,
                             timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("pgrep steam_osx failed: %s", e)
        return None
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


_VDF_TOKEN_RE = re.compile(
    r'//[^\r\n]*'
    r'|([{}])'
    r'|"((?:[^"\\]|\\.)*)"'
    r'|([^\s{}"]+)',
    re.DOTALL,
)
_VDF_UNESCAPE_RE = re.compile(r"\\(.)")
_VDF_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}


def _unescape_vdf_str(raw: str) -> str:
    if "\\" not in raw:
        return raw
    return _VDF_UNESCAPE_RE.sub(lambda m: _VDF_ESCAPES.get(m.group(1), m.group(1)), raw)


def _extract_steam_app_launch_options(vdf_text: str, app_id: str) -> str | None:
    """Return the raw ``LaunchOptions`` value for ``app_id`` inside a Steam
    ``localconfig.vdf`` text, or ``None`` if no ``LaunchOptions`` entry exists
    for ``app_id``. Read-only parser; tolerates comments, escaped quotes, and
    arbitrary sibling/nested blocks without confusing other apps."""
    target_app = str(app_id).strip().lower()
    if not target_app:
        return None

    tokens: list[tuple[str, str]] = []
    for m in _VDF_TOKEN_RE.finditer(vdf_text):
        brace = m.group(1)
        if brace is not None:
            tokens.append(("brace", brace))
            continue
        quoted = m.group(2)
        if quoted is not None:
            tokens.append(("str", _unescape_vdf_str(quoted)))
            continue
        unquoted = m.group(3)
        if unquoted is not None:
            tokens.append(("str", unquoted))

    stack: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        kind, val = tokens[i]
        if kind == "brace":
            if val == "}":
                if stack:
                    stack.pop()
            else:
                stack.append("")
            i += 1
            continue

        # Key token: look ahead at whether it opens a block or has a scalar value.
        if i + 1 >= n:
            break
        nkind, nval = tokens[i + 1]
        if nkind == "brace":
            if nval == "{":
                stack.append(val.lower())
                i += 2
            else:
                if stack:
                    stack.pop()
                i += 2
            continue

        # Key/value pair inside current section stack.
        if (
            val.lower() == "launchoptions"
            and len(stack) >= 2
            and stack[-2] == "apps"
            and stack[-1] == target_app
        ):
            return nval
        i += 2

    return None


_DYLD_INSERT_PREFIX = "DYLD_INSERT_LIBRARIES="
_ENV_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _split_dyld_list(raw_val: str) -> list[str]:
    """Split a colon-separated ``DYLD_INSERT_LIBRARIES`` value into its
    paths, keeping Windows drive prefixes ("C:\\...") intact in cross-OS
    tests."""
    out: list[str] = []
    parts = raw_val.split(":")
    idx = 0
    while idx < len(parts):
        p = parts[idx]
        if (
            len(p) == 1
            and p.isalpha()
            and idx + 1 < len(parts)
            and parts[idx + 1].startswith("\\")
        ):
            out.append(f"{p}:{parts[idx + 1]}")
            idx += 2
        else:
            if p:
                out.append(p)
            idx += 1
    return out


def _launch_options_old_cdumm_line(launch_options: str) -> bool:
    """True when ``launch_options`` is CDUMM's old macOS line: it starts with
    ``NAME=value`` assignments, one of them ``DYLD_INSERT_LIBRARIES`` naming
    a ``libCdummRuntime.dylib`` (any install's), and ``%command%`` follows.
    Mac Steam runs the first word as a program, so it can't start the game
    with that line ("OS Error 260"). A line whose first word is a program
    (``launch.sh``, ``/usr/bin/env``) isn't the old line, whatever its later
    words say."""
    if not launch_options or "%command%" not in launch_options:
        return False
    try:
        words = shlex.split(launch_options, posix=True)
    except ValueError:
        return False
    if "%command%" not in words:
        return False
    for word in words:
        if not _ENV_ASSIGNMENT_RE.match(word):
            break
        if not word.startswith(_DYLD_INSERT_PREFIX):
            continue
        raw_val = word[len(_DYLD_INSERT_PREFIX):]
        for entry in (_split_dyld_list(raw_val) if ":" in raw_val else [raw_val]):
            if entry and Path(entry).name.lower() == MACOS_PLUGIN_FILENAME.lower():
                return True
    return False


def _launch_options_program(launch_options: str) -> tuple[str | None, list[str]]:
    """``(program, words)`` for Steam ``launch_options``: the first word,
    which Mac Steam runs, when ``%command%`` comes after it (else ``None``),
    and every word of the line (empty when it doesn't parse)."""
    if not launch_options:
        return None, []
    try:
        words = shlex.split(launch_options, posix=True)
    except ValueError:
        return None, []
    if not words or "%command%" not in words[1:]:
        return None, words
    return words[0], words


# The first word of a Launch Options line spelled the way Mac Steam is
# known to run it: in double quotes with no backslash, $ or backquote inside
# (the line Copy gives; tested on a Mac), or bare (no quotes, no backslash).
_PLAIN_PROGRAM_RE = re.compile(r'\s*(?:"([^"\\$`]+)"|([^\s"\'\\$`]+))(?=\s|$)')


def _plain_program(launch_options: str, words: list[str]) -> str | None:
    """The absolute path that ``launch_options`` runs first when it is
    spelled as :data:`_PLAIN_PROGRAM_RE` takes it and ``%command%`` follows,
    else ``None``. Single quotes, backslash escapes and ``~`` (no shell
    expands it inside double quotes) don't count: how Mac Steam reads them
    is unproven."""
    m = _PLAIN_PROGRAM_RE.match(launch_options)
    if m is None or "%command%" not in words[1:]:
        return None
    path = m.group(1) or m.group(2)
    if not (path.startswith("/") or os.path.isabs(path)):
        return None
    return path


def _expand_home(word: str) -> str:
    return os.path.expanduser(word) if word.startswith("~") else word


def _names_launcher(word: str, launcher: Path, resolved: Path | None,
                    *, fold: bool = False) -> bool:
    """True when ``word`` names ``launcher`` (this install's launch.sh);
    ``resolved`` is ``launcher`` through :func:`_launcher_abs`. With
    ``fold``, letter case doesn't count (APFS ignores it by default)."""
    def same(a: str, b: str) -> bool:
        return a.casefold() == b.casefold() if fold else a == b

    p = _expand_home(word)
    if not same(Path(p).name, MACOS_LAUNCHER_FILENAME):
        return False
    names = [str(launcher), launcher.as_posix()]
    if resolved is not None:
        names += [str(resolved), resolved.as_posix()]
    if any(same(p, n) for n in names):
        return True
    if resolved is None:
        return False
    try:
        return same(str(_launcher_abs(Path(p))), str(resolved))
    except OSError:
        return False


def _references_launcher(launch_options: str, words: list[str], launcher: Path,
                         resolved: Path | None) -> bool:
    """True when ``launch_options`` may name ``launcher``, which "Remove
    runtime plugin" then keeps (Steam can't start the game while its line
    names a ``launch.sh`` that isn't there). Errs towards True: a word
    names it, letter case aside; its path is anywhere in the line (say,
    inside a ``bash -c`` word); or the line doesn't split into words and
    holds any ``cdumm/launch.sh`` (what Mac Steam makes of it is unknown)."""
    if any(_names_launcher(w, launcher, resolved, fold=True) for w in words):
        return True
    line = launch_options.casefold()
    texts = {launcher.as_posix()}
    if resolved is not None:
        texts.add(resolved.as_posix())
    if any(t.casefold() in line for t in texts):
        return True
    if words:
        return False
    tail = f"{RUNTIME_SUBDIR}/{MACOS_LAUNCHER_FILENAME}".casefold()
    return tail in line.replace("\\", "/")


def _missing_cdumm_launcher(program: str | None) -> str | None:
    """``program`` when it is a CDUMM ``launch.sh`` (an absolute path ending
    in ``cdumm/launch.sh``) that isn't a file: Steam can't start the game
    then ("OS Error 260"), whichever install the path names (say, the old
    folder after Steam moved the game). Relative paths are skipped: what
    they name depends on the folder Steam starts the game in."""
    if program is None:
        return None
    p = Path(_expand_home(program))
    if (p.name != MACOS_LAUNCHER_FILENAME
            or p.parent.name.lower() != RUNTIME_SUBDIR
            or not (p.is_absolute() or p.as_posix().startswith("/"))):
        return None
    return None if os.path.isfile(p) else str(p)


@dataclass(frozen=True)
class MacosLaunchOptions:
    """What Steam's ``localconfig.vdf`` files say about Crimson Desert's
    Launch Options, read once by :func:`macos_launch_options_state`."""

    #: :func:`macos_steam_launch_options_configured`'s answer.
    configured: bool | None
    #: Every ``localconfig.vdf`` read (Steam keeps one per account).
    configs: tuple[Path, ...] = ()
    #: The ones whose Launch Options start the game through this install's
    #: ``launch.sh``: its absolute path is the program, before
    #: ``%command%``, spelled as :func:`_plain_program` takes it.
    launching: tuple[Path, ...] = ()
    #: The ones whose Launch Options may name this install's ``launch.sh``
    #: (:func:`_references_launcher`): "Remove runtime plugin" keeps it
    #: while there are any.
    referencing: tuple[Path, ...] = ()
    #: CDUMM ``launch.sh`` paths their Launch Options run that aren't files
    #: (:func:`_missing_cdumm_launcher`), for any install.
    missing: tuple[str, ...] = ()
    #: The ones whose Launch Options run one of :attr:`missing`.
    missing_in: tuple[Path, ...] = ()
    #: The ones holding CDUMM's old ``DYLD_INSERT_LIBRARIES=...`` line,
    #: which Mac Steam can't run (:func:`_launch_options_old_cdumm_line`).
    old: tuple[Path, ...] = ()
    #: ``localconfig.vdf`` files that are there but couldn't be read: their
    #: account's Launch Options are unknown, so "Remove runtime plugin"
    #: keeps ``launch.sh`` while there are any.
    unreadable: tuple[Path, ...] = ()


def macos_launch_options_state(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
) -> MacosLaunchOptions:
    """Read every Steam ``localconfig.vdf`` once (read-only) and say whether
    Crimson Desert's Launch Options start the game through this install's
    ``launch.sh``, which accounts' files do or name it, which CDUMM
    ``launch.sh`` paths they run that aren't there, which still hold
    CDUMM's old ``DYLD_INSERT_LIBRARIES`` line, and which couldn't be
    read."""
    gd = Path(game_dir)
    if app_id is None:
        from cdumm.engine.game_monitor import get_steam_app_id
        app_id = get_steam_app_id(gd)

    roots: list[Path] = []
    if steam_userdata_root is not None:
        roots.append(Path(steam_userdata_root))
    else:
        from cdumm.storage.game_finder import steamapps_dir_for
        roots.append(steamapps_dir_for(gd).parent / "userdata")
        roots.append(
            Path.home() / "Library" / "Application Support" / "Steam" / "userdata"
        )

    seen_roots: set[Path] = set()
    launcher = macos_launcher_path(gd)
    try:
        launcher_resolved: Path | None = _launcher_abs(launcher)
    except OSError:
        launcher_resolved = None
    configs: list[Path] = []
    launching: list[Path] = []
    referencing: list[Path] = []
    missing: list[str] = []
    missing_in: list[Path] = []
    old: list[Path] = []
    unreadable: list[Path] = []

    for root in roots:
        try:
            key = root.resolve()
        except OSError:
            key = root
        if key in seen_roots or not root.is_dir():
            continue
        seen_roots.add(key)

        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for acct_dir in entries:
            if not acct_dir.is_dir():
                continue
            vdf_path = acct_dir / "config" / "localconfig.vdf"
            if not vdf_path.is_file():
                continue
            try:
                text = vdf_path.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                logger.debug("Cannot read Steam localconfig.vdf %s: %s", vdf_path, e)
                unreadable.append(vdf_path)
                continue
            configs.append(vdf_path)
            opts = _extract_steam_app_launch_options(text, app_id)
            if opts is None:
                continue
            program, words = _launch_options_program(opts)
            plain = _plain_program(opts, words)
            if plain is not None and _names_launcher(
                    plain, launcher, launcher_resolved):
                launching.append(vdf_path)
            if _references_launcher(opts, words, launcher, launcher_resolved):
                referencing.append(vdf_path)
            gone = _missing_cdumm_launcher(program)
            if gone is not None:
                missing_in.append(vdf_path)
                if gone not in missing:
                    missing.append(gone)
            if _launch_options_old_cdumm_line(opts):
                old.append(vdf_path)

    configured = True if launching else (False if configs else None)
    return MacosLaunchOptions(
        configured=configured, configs=tuple(configs),
        launching=tuple(launching), referencing=tuple(referencing),
        missing=tuple(missing), missing_in=tuple(missing_in), old=tuple(old),
        unreadable=tuple(unreadable))


def macos_steam_launch_options_configured(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
) -> bool | None:
    """Read-only check of whether Steam's ``localconfig.vdf`` already starts
    the game through this install's ``launch.sh`` (the line from
    :func:`macos_steam_launch_options`, VDF-escaped there: the launch.sh path
    first, double-quoted or bare, then ``%command%``). CDUMM's old
    ``DYLD_INSERT_LIBRARIES=...`` line doesn't count: Mac Steam can't run
    it.

    Returns:
      * ``True``  — at least one Steam user profile has matching Launch Options.
      * ``False`` — Steam ``localconfig.vdf`` file(s) were inspected, and none
        have matching Launch Options for this install.
      * ``None``  — no readable Steam ``localconfig.vdf`` could be found
        (cannot verify; callers should still surface the Launch Options hint).
    """
    return macos_launch_options_state(
        game_dir, steam_userdata_root=steam_userdata_root,
        app_id=app_id).configured


def _state_for(
    game_dir: Path,
    steam_userdata_root: Path | None,
    app_id: str | None,
    state: MacosLaunchOptions | None,
) -> MacosLaunchOptions | None:
    """``state``, or a fresh read for a macOS game; ``None`` on a Windows
    game folder (which never reads Steam's settings)."""
    gd = Path(game_dir)
    if not is_macos_game_dir(gd):
        return None
    if state is None:
        state = macos_launch_options_state(
            gd, steam_userdata_root=steam_userdata_root, app_id=app_id)
    return state


def macos_launch_options_missing_launcher(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
    state: MacosLaunchOptions | None = None,
) -> str | None:
    """The CDUMM ``launch.sh`` that Steam's Launch Options for Crimson
    Desert run but that isn't there, or ``None``.

    Steam can't start the game then ("OS Error 260"). This install's
    ``launch.sh`` comes first when the line runs it; otherwise any missing
    CDUMM ``launch.sh`` the line runs counts, such as an old install's after
    Steam moved the game. Read-only: ``None`` on a Windows game folder, when
    the line runs no missing ``launch.sh``, or when Steam's
    ``localconfig.vdf`` can't be read. Pass ``state`` to reuse a
    :func:`macos_launch_options_state` already read.
    """
    state = _state_for(game_dir, steam_userdata_root, app_id, state)
    if state is None:
        return None
    launcher = macos_launcher_path(game_dir)
    if state.configured is True and not launcher.is_file():
        return str(launcher)
    return state.missing[0] if state.missing else None


def macos_launch_options_old_line(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
    state: MacosLaunchOptions | None = None,
) -> bool:
    """True when Steam's Launch Options for Crimson Desert still hold
    CDUMM's old ``DYLD_INSERT_LIBRARIES=...libCdummRuntime.dylib %command%``
    line, which Mac Steam can't run ("OS Error 260"). Read-only; ``False``
    on a Windows game folder."""
    state = _state_for(game_dir, steam_userdata_root, app_id, state)
    return bool(state is not None and state.old)


def steam_accounts_where(which: tuple[Path, ...]) -> str:
    """The Steam account folders holding the ``localconfig.vdf`` files in
    ``which``, as ``<account id> (<file>)``, ``;``-separated."""
    return "; ".join(f"{p.parent.parent.name} ({p})" for p in which)


def _accounts_note(state: MacosLaunchOptions, which: tuple[Path, ...]) -> str:
    """Name the Steam account folders in ``which`` when this Mac has more
    than one (Steam keeps Launch Options per account); else ``""``."""
    if len(state.configs) <= 1 or not which:
        return ""
    return (f" Steam keeps Launch Options per account, and the line is in "
            f"Steam's userdata folder {steam_accounts_where(which)}; change it "
            f"while signed in to that Steam account.")


def launch_options_launcher_missing_message(
        path: str, state: MacosLaunchOptions | None = None) -> str:
    """Why launching through Steam fails, said plainly, for ``path`` from
    :func:`macos_launch_options_missing_launcher`, naming the Steam account
    folders whose line runs it when ``state`` has more than one account.
    Points at the runtime plugin setting only when this build shows it
    (:func:`runtime_route_offered`)."""
    msg = (f"Steam's Launch Options for Crimson Desert run CDUMM's "
           f"{MACOS_LAUNCHER_FILENAME} from {path}, but it isn't there, so "
           f"Steam can't start the game (\"OS Error 260\"). Delete that line "
           f"in Steam (right-click Crimson Desert > Properties > General > "
           f"Launch Options)")
    if runtime_route_offered(is_macos=True):
        msg += (", or write it: Apply with at least one mod enabled and "
                "\"Install mods through the CDUMM runtime plugin "
                "(experimental)\" turned on (Settings > Game), then copy "
                "this install's Launch Options from Settings > Game into "
                "Steam")
    msg += "."
    if state is not None:
        msg += _accounts_note(state, state.missing_in)
    return msg


def launch_options_old_line_message(state: MacosLaunchOptions | None = None) -> str:
    """Why Steam can't start the game with CDUMM's old macOS line, said
    plainly, naming the Steam account folders that hold it when ``state``
    has more than one account. Points at the runtime plugin setting only
    when this build shows it (:func:`runtime_route_offered`)."""
    msg = ("Steam's Launch Options for Crimson Desert hold CDUMM's old line "
           f"(DYLD_INSERT_LIBRARIES=...{MACOS_PLUGIN_FILENAME} %command%). "
           "Steam on macOS can't run it, so the game won't start (\"OS Error "
           "260\"). ")
    if runtime_route_offered(is_macos=True):
        msg += ("Replace it with the line from Settings > Game > Copy Launch "
                "Options (if Copy is off, Apply with at least one mod enabled "
                "and \"Install mods through the CDUMM runtime plugin "
                "(experimental)\" turned on first), or delete it")
    else:
        msg += "Delete it"
    msg += " (right-click Crimson Desert > Properties > General > Launch Options)."
    if state is not None:
        msg += _accounts_note(state, state.old)
    return msg


LAUNCH_OPTIONS_OTHER_ACCOUNT_PREFIX = (
    "Steam starts the game through CDUMM's launch.sh for at least one Steam "
    "account on this Mac, but not for every one: "
)


@dataclass(frozen=True)
class LaunchOptionsProblem:
    """Why Steam's Launch Options for Crimson Desert can't start the game
    for one or more Steam accounts (:func:`macos_launch_options_problem`)."""

    #: ``"missing"``: the line runs a CDUMM ``launch.sh`` that isn't there;
    #: ``"old"``: it is CDUMM's old ``DYLD_INSERT_LIBRARIES`` line.
    kind: str
    #: The ``localconfig.vdf`` files whose line has the problem.
    accounts: tuple[Path, ...]
    #: ``False`` when another account's line starts the game through this
    #: install's ``launch.sh``, which is there: only the accounts named
    #: can't start it, and the one signed in to Steam may well work.
    blocking: bool
    #: Said plainly, naming the accounts when this Mac has more than one.
    message: str
    #: The missing ``launch.sh`` (kind ``"missing"``).
    path: str | None = None


def macos_launch_options_problem(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
    state: MacosLaunchOptions | None = None,
) -> LaunchOptionsProblem | None:
    """Why Steam's Launch Options can't start the game for this macOS
    install, or ``None``: the line runs a CDUMM ``launch.sh`` that isn't
    there, or it is CDUMM's old ``DYLD_INSERT_LIBRARIES`` line. Not
    blocking when another account's line starts the game through this
    install's ``launch.sh``. Read-only; ``None`` on a Windows game folder."""
    state = _state_for(game_dir, steam_userdata_root, app_id, state)
    if state is None:
        return None
    works = bool(state.launching) and macos_launcher_path(game_dir).is_file()
    missing = macos_launch_options_missing_launcher(game_dir, state=state)
    if missing is not None:
        kind, accounts = "missing", state.missing_in
        message = launch_options_launcher_missing_message(missing, state)
    elif state.old:
        kind, accounts = "old", state.old
        message = launch_options_old_line_message(state)
    else:
        return None
    if works:
        message = LAUNCH_OPTIONS_OTHER_ACCOUNT_PREFIX + message
    return LaunchOptionsProblem(kind=kind, accounts=accounts, blocking=not works,
                                message=message,
                                path=missing if kind == "missing" else None)


def macos_launch_options_blocker(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
    state: MacosLaunchOptions | None = None,
) -> str | None:
    """Why Steam can't start the game with its Launch Options for this
    macOS install, said plainly, or ``None``: the line runs a CDUMM
    ``launch.sh`` that isn't there, or it is CDUMM's old
    ``DYLD_INSERT_LIBRARIES`` line, and no Steam account's line starts the
    game through this install's ``launch.sh`` (else see
    :func:`macos_launch_options_warning`). Read-only; ``None`` on a Windows
    game folder."""
    problem = macos_launch_options_problem(
        game_dir, steam_userdata_root=steam_userdata_root, app_id=app_id,
        state=state)
    return problem.message if problem is not None and problem.blocking else None


def macos_launch_options_warning(
    game_dir: Path,
    *,
    steam_userdata_root: Path | None = None,
    app_id: str | None = None,
    state: MacosLaunchOptions | None = None,
) -> str | None:
    """What :func:`macos_launch_options_blocker` leaves out: a Steam
    account's line can't start the game while another account's starts it
    through this install's ``launch.sh``. Said plainly, naming the accounts;
    a launch goes ahead (the account signed in may be the one that works).
    Read-only; ``None`` on a Windows game folder."""
    problem = macos_launch_options_problem(
        game_dir, steam_userdata_root=steam_userdata_root, app_id=app_id,
        state=state)
    return problem.message if problem is not None and not problem.blocking else None


def runtime_dir(game_dir: Path) -> Path:
    gd = Path(game_dir)
    if is_macos_game_dir(gd):
        return gd / RUNTIME_SUBDIR
    return gd / "bin64" / RUNTIME_SUBDIR


def files_dir(game_dir: Path) -> Path:
    return runtime_dir(game_dir) / FILES_SUBDIR


def manifest_path(game_dir: Path) -> Path:
    return runtime_dir(game_dir) / MANIFEST_NAME


def staged_pathc_path(game_dir: Path) -> Path:
    return runtime_dir(game_dir) / STAGED_PATHC_NAME


def has_active_manifest(game_dir: Path) -> bool:
    return manifest_path(game_dir).is_file()


def has_runtime_state(game_dir: Path) -> bool:
    """True while anything the runtime route serves is on disk:
    ``manifest.tsv``, a staged ``0.pathc`` or ``files/``."""
    return (has_active_manifest(game_dir)
            or staged_pathc_path(game_dir).exists()
            or files_dir(game_dir).exists())


WINE_LAUNCH_OPTIONS = 'WINEDLLOVERRIDES="winmm=n,b" %command%'


def wine_loader_hint(game_dir: Path) -> str | None:
    """Under Wine/Proton, the advice to set Steam's Launch Options, or None.

    Proton loads its own built-in ``winmm.dll`` unless told otherwise, so
    the ASI loader in ``bin64/`` and ``CdummRuntime.asi`` never load and
    the game runs without mods (GitHub #540). The plugin rewrites
    ``bin64/cdumm/runtime.log`` every time it loads, so once that file
    exists the override is in place and no hint is needed.
    """
    from cdumm.platform import is_wine
    gd = Path(game_dir)
    if not is_wine() or is_macos_game_dir(gd) or not has_active_manifest(gd):
        return None
    if (runtime_dir(gd) / "runtime.log").is_file():
        return None
    return (
        "On Linux (Proton), the game ignores the ASI loader unless Steam "
        "is told to use it. In Steam, open Crimson Desert > Properties > "
        f"General > Launch Options and enter:\n\n{WINE_LAUNCH_OPTIONS}\n\n"
        "Without it the game starts without your mods. After the first "
        "launch with it, bin64\\cdumm\\runtime.log appears and this note "
        "goes away.")


def has_inplace_journal(cdmods_root: Path) -> bool:
    """True while an in-place install is on record under ``cdmods_root``."""
    return (Path(cdmods_root) / INPLACE_JOURNAL_REL).exists()


# ── durable atomic writes & hashing ──────────────────────────────────


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _write_durable(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Write ``data`` to ``path`` atomically: temp file, fsync, os.replace.
    With ``mode``, the temp file gets that mode before the rename; a file
    system that refuses the chmod is fine when the file has those bits
    already."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.is_symlink():
        raise RuntimeApplyRefused(f"Refusing to write temp file: {tmp} is a symlink")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                if os.name == "nt" or (os.stat(tmp).st_mode & mode) != mode:
                    raise
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _copy_durable(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` atomically: temp file, fsync, os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    if tmp.is_symlink():
        raise RuntimeApplyRefused(f"Refusing to write temp file: {tmp} is a symlink")
    try:
        with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
            shutil.copyfileobj(fsrc, fdst, length=1 << 20)
            fdst.flush()
            os.fsync(fdst.fileno())
        os.replace(tmp, dst)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ── PE build ID & manifest header ────────────────────────────────────


@dataclass(frozen=True)
class BuildId:
    exe_size: int
    pe_timestamp: int
    size_of_image: int
    paver_hex: str
    macho_uuid_hex: str | None = None


_MAX_MACHO_SIZEOFCMDS = 256 * 1024


def _read_macho_uuid(bin_path: Path) -> str:
    """Parse a 64-bit plain ARM64 Mach-O header and return its 32-char lowercase
    hex ``LC_UUID``."""
    try:
        with open(bin_path, "rb") as f:
            head = f.read(0x10000)
    except OSError as e:
        raise RuntimeApplyRefused(
            f"Cannot read {bin_path} to build runtime manifest: {e}") from e
    if len(head) < 32:
        raise RuntimeApplyRefused(f"{bin_path} is too short to be a Mach-O executable")
    magic, cputype, cpusubtype, _ft, ncmds, sizeofcmds = struct.unpack_from("<6I", head, 0)
    if magic != _MH_MAGIC_64:
        raise RuntimeApplyRefused(
            f"{bin_path} is not a 64-bit Mach-O executable (magic={magic:#x})")
    if cputype != _CPU_TYPE_ARM64:
        raise RuntimeApplyRefused(
            f"{bin_path} is not an Apple Silicon ARM64 Mach-O (cputype={cputype:#x})")
    if (cpusubtype & 0x00FF_FFFF) != 0:
        raise RuntimeApplyRefused(
            f"{bin_path} uses unsupported ARM64 subtype {cpusubtype:#x} (PAC/ARM64e refused)")
    if sizeofcmds > _MAX_MACHO_SIZEOFCMDS:
        raise RuntimeApplyRefused(
            f"{bin_path} has oversized Mach-O load commands ({sizeofcmds} bytes)")
    if 32 + sizeofcmds > len(head):
        try:
            with open(bin_path, "rb") as f:
                head = f.read(32 + sizeofcmds)
        except OSError as e:
            raise RuntimeApplyRefused(f"Cannot read Mach-O load commands of {bin_path}: {e}") from e
    limit = min(32 + sizeofcmds, len(head))
    off = 32
    for _ in range(ncmds):
        if off + 8 > limit:
            break
        try:
            cmd, cmdsize = struct.unpack_from("<2I", head, off)
        except struct.error:
            break
        if cmdsize < 8 or off + cmdsize > limit:
            break
        if cmd == _LC_UUID and cmdsize >= 24 and off + 24 <= limit:
            uuid_bytes = head[off + 8:off + 24]
            if len(uuid_bytes) == 16:
                return uuid_bytes.hex()
        off += cmdsize
    raise RuntimeApplyRefused(f"{bin_path} has no LC_UUID load command")


def read_game_build_id(game_dir: Path) -> BuildId:
    """Read the build identity fields that ``CdummRuntime`` checks:
    * Windows: ``exe_size``, PE32+ ``TimeDateStamp``, ``SizeOfImage``, ``meta/0.paver``.
    * macOS ARM64: ``exe_size``, Mach-O ``LC_UUID``, ``meta/0.paver``.
    """
    exe = Path(game_dir) / "bin64" / "CrimsonDesert.exe"
    mac_bin = None if exe.is_file() else find_macos_game_binary(game_dir)
    if not exe.is_file() and mac_bin is None:
        raise RuntimeApplyRefused(
            f"Cannot build runtime manifest: game executable not found at {exe}")

    paver = Path(game_dir) / "meta" / "0.paver"
    if not paver.is_file():
        raise RuntimeApplyRefused(
            f"Cannot build runtime manifest: version file not found at {paver}")

    if mac_bin is not None:
        try:
            bin_size = mac_bin.stat().st_size
        except OSError as e:
            raise RuntimeApplyRefused(
                f"Cannot stat {mac_bin} to build runtime manifest: {e}") from e
        uuid_hex = _read_macho_uuid(mac_bin)
        try:
            paver_bytes = paver.read_bytes()
        except OSError as e:
            raise RuntimeApplyRefused(f"Cannot read {paver}: {e}") from e
        if not paver_bytes:
            raise RuntimeApplyRefused(f"{paver} is empty")
        return BuildId(
            exe_size=bin_size,
            pe_timestamp=0,
            size_of_image=0,
            paver_hex=paver_bytes.hex(),
            macho_uuid_hex=uuid_hex,
        )

    try:
        exe_size = exe.stat().st_size
        with open(exe, "rb") as f:
            head = f.read(0x2000)
    except OSError as e:
        raise RuntimeApplyRefused(
            f"Cannot read {exe} to build runtime manifest: {e}") from e

    if len(head) < 0x40 or head[:2] != b"MZ":
        raise RuntimeApplyRefused(f"{exe} is not a valid PE executable (missing MZ)")
    nt = struct.unpack_from("<I", head, 0x3C)[0]
    if nt + 24 + 60 > len(head):
        try:
            with open(exe, "rb") as f:
                f.seek(nt)
                nt_buf = f.read(24 + 64)
        except OSError as e:
            raise RuntimeApplyRefused(f"Cannot read PE header of {exe}: {e}") from e
    else:
        nt_buf = head[nt:nt + 24 + 64]

    if len(nt_buf) < 24 + 60 or nt_buf[:4] != b"PE\x00\x00":
        raise RuntimeApplyRefused(f"{exe} is not a valid PE executable (missing PE)")
    pe_timestamp = struct.unpack_from("<I", nt_buf, 8)[0]
    opt_magic = struct.unpack_from("<H", nt_buf, 24)[0]
    if opt_magic != 0x20B:
        raise RuntimeApplyRefused(
            f"{exe} is not a PE32+ (64-bit) executable (magic={opt_magic:#x})")
    size_of_image = struct.unpack_from("<I", nt_buf, 24 + 56)[0]

    try:
        paver_bytes = paver.read_bytes()
    except OSError as e:
        raise RuntimeApplyRefused(f"Cannot read {paver}: {e}") from e
    if not paver_bytes:
        raise RuntimeApplyRefused(f"{paver} is empty")

    return BuildId(
        exe_size=exe_size,
        pe_timestamp=pe_timestamp,
        size_of_image=size_of_image,
        paver_hex=paver_bytes.hex(),
    )


@dataclass(frozen=True)
class PluginBuild:
    """One game build the bundled plugin's build gate accepts."""
    name: str
    exe_size: int
    paver_hex: str
    pe_timestamp: int = 0
    size_of_image: int = 0
    macho_uuid_hex: str | None = None

    def matches(self, build: BuildId) -> bool:
        if (build.macho_uuid_hex is None) != (self.macho_uuid_hex is None):
            return False
        if (build.exe_size != self.exe_size
                or build.paver_hex.lower() != self.paver_hex):
            return False
        if self.macho_uuid_hex is not None:
            return build.macho_uuid_hex.lower() == self.macho_uuid_hex
        return (build.pe_timestamp == self.pe_timestamp
                and build.size_of_image == self.size_of_image)


# The builds compiled into the plugin: runtime/cdumm_runtime/src/gate.rs
# KNOWN_BUILDS (Windows) and macho.rs KNOWN_MACOS_BUILDS (macOS). The plugin
# refuses every other build at launch, so Apply refuses them too.
# tests/test_runtime_plugin_builds.py fails when this copy and the Rust
# tables differ.
PLUGIN_BUILDS: tuple[PluginBuild, ...] = (
    PluginBuild(
        name="2.06",
        exe_size=327_148_952,
        pe_timestamp=0x6B07_E5E9,
        size_of_image=0x13D0_5000,
        paver_hex="0200060000000100000006000000646c635f30310b0000004098bde1",
    ),
    PluginBuild(
        name="2.06.1",
        exe_size=333_369_752,
        pe_timestamp=0x6B0D_18E9,
        size_of_image=0x142F_3000,
        paver_hex="0200060001000100000006000000646c635f30310c000000753fe979",
    ),
    PluginBuild(
        name="2.07",
        exe_size=325_690_264,
        pe_timestamp=0x6B19_6C20,
        size_of_image=0x13BA_7000,
        paver_hex="0200070000000100000006000000646c635f30310d00000092a975a0",
    ),
    PluginBuild(
        name="2.07.01",
        exe_size=318_307_736,
        pe_timestamp=0x6B1B_65C1,
        size_of_image=0x1349_D000,
        paver_hex="0200070001000100000006000000646c635f30310e0000007bf95ca3",
    ),
    PluginBuild(
        name="2.07.02",
        exe_size=324_255_640,
        pe_timestamp=0x6B22_B315,
        size_of_image=0x13A4_9000,
        paver_hex="0200070002000100000006000000646c635f30310f00000067f19c01",
    ),
    PluginBuild(
        name="2.07.03",
        exe_size=326_183_832,
        pe_timestamp=0x6B23_86B5,
        size_of_image=0x13C1_F000,
        paver_hex="0200070003000100000006000000646c635f30311000000048a5b8b0",
    ),
    PluginBuild(
        name="2.06.1-macos",
        exe_size=164_892_656,
        macho_uuid_hex="3c7e95b5f3763810a9037641da5502c0",
        paver_hex="0200060001000100000006000000646c635f30310c000000753fe979",
    ),
    PluginBuild(
        name="2.07-macos",
        exe_size=165_851_184,
        macho_uuid_hex="c30c1fc97534384d90ebc0b08cd91f9a",
        paver_hex="0200070000000100000006000000646c635f30310d00000092a975a0",
    ),
    PluginBuild(
        name="2.07.01-macos",
        exe_size=165_851_184,
        macho_uuid_hex="e0ea7b688e93368da36e2e9fba16b367",
        paver_hex="0200070001000100000006000000646c635f30310e0000007bf95ca3",
    ),
    PluginBuild(
        name="2.07.03-macos",
        exe_size=165_869_984,
        macho_uuid_hex="b63de74a9a073f2ab1e1bb94ba401a43",
        paver_hex="0200070003000100000006000000646c635f30311000000048a5b8b0",
    ),
)


def plugin_build_name(build: BuildId) -> str | None:
    """The name of the pinned build ``build`` is, or None when the
    plugin's build gate would refuse it."""
    for known in PLUGIN_BUILDS:
        if known.matches(build):
            return known.name
    return None


def paver_version(paver_hex: str) -> tuple[int, int, int] | None:
    """The game version in ``meta/0.paver``: its first 6 bytes are three
    little-endian u16s, major.minor.patch (``02 00 06 00 01 00`` is 2.6.1).
    None when it is too short or not hex."""
    try:
        raw = bytes.fromhex(paver_hex)
    except ValueError:
        return None
    if len(raw) < 6:
        return None
    return struct.unpack_from("<3H", raw, 0)


def unsupported_build_message(build: BuildId) -> str | None:
    """What to tell the user when the plugin would refuse this game build
    at launch, or None when the build is one it knows. The advice depends on
    which side of the pinned builds the game is: an older game needs a game
    update, a newer one (or a hotfix of a pinned version) a CDUMM update."""
    if plugin_build_name(build) is not None:
        return None
    macos = build.macho_uuid_hex is not None
    pins = [k for k in PLUGIN_BUILDS if (k.macho_uuid_hex is not None) == macos]
    names = ", ".join(k.name for k in pins)
    if macos:
        ident = (f"exe_size={build.exe_size} macho_uuid={build.macho_uuid_hex} "
                 f"paver={build.paver_hex}")
    else:
        ident = (f"exe_size={build.exe_size} pe_timestamp=0x{build.pe_timestamp:08X} "
                 f"size_of_image=0x{build.size_of_image:X} paver={build.paver_hex}")
    game_v = paver_version(build.paver_hex)
    pinned_v = [v for v in (paver_version(k.paver_hex) for k in pins) if v is not None]
    update_game = "Update the game in Steam, then Apply again."
    update_cdumm = "Update CDUMM once a release supports this game version."
    if game_v is None or not pinned_v:
        advice = (f"{update_game} If it is already up to date, update CDUMM once "
                  "a release supports this game version.")
    elif game_v < max(pinned_v):
        advice = update_game
    else:
        advice = update_cdumm
    return (
        "This version of Crimson Desert isn't one this CDUMM's runtime "
        f"plugin supports (it supports {names}). The plugin would refuse to "
        "load at launch, so mods can't be applied through it. "
        f"{advice} (game build: {ident})")


def format_manifest_header(
    build: BuildId,
    *,
    pathc_rel: str | None = None,
    pathc_sha256: str | None = None,
    pathc_vanilla_sha256: str | None = None,
) -> str:
    """Format line 1 of ``manifest.tsv`` matching ``manifest.rs``."""
    parts = [
        MANIFEST_MAGIC,
        f"v={MANIFEST_VERSION}",
        f"exe_size={build.exe_size}",
    ]
    if build.macho_uuid_hex is not None:
        parts.append(f"macho_uuid={build.macho_uuid_hex.lower()}")
    else:
        parts.append(f"pe_timestamp=0x{build.pe_timestamp:08X}")
        parts.append(f"size_of_image=0x{build.size_of_image:X}")
    parts.append(f"paver={build.paver_hex}")
    if pathc_rel is not None:
        parts.append(f"pathc={pathc_rel}")
        if pathc_sha256 is not None:
            parts.append(f"pathc_sha256={pathc_sha256}")
        if pathc_vanilla_sha256 is not None:
            parts.append(f"pathc_vanilla_sha256={pathc_vanilla_sha256}")
    return "\t".join(parts)


# ── path normalization & validation (mirrors runtime/cdumm_runtime/src/path.rs) ──


def normalize_game_path(raw: str) -> str:
    """Mirror ``game_normalize`` (RVA 0x15d2470) + strip leading ``/``."""
    out: list[str] = []
    prev_slash = False
    for ch in raw:
        if ch == "\x00":
            break
        if ch == "\\":
            c = "/"
        elif "A" <= ch <= "Z":
            c = ch.lower()
        else:
            c = ch
        if c == "/":
            if prev_slash:
                continue
            prev_slash = True
        else:
            prev_slash = False
        out.append(c)
    s = "".join(out)
    return s.lstrip("/")


def is_dlc_path(path: str) -> bool:
    norm = normalize_game_path(path)
    return norm == "dlc" or norm.startswith("dlc/") or "/dlc/" in norm


def validate_game_path(key: str, *, allow_dds: bool) -> str | None:
    """Return an error reason if ``key`` cannot be served by ``CdummRuntime.asi``,
    or ``None`` when valid. Mirrors ``runtime/cdumm_runtime/src/path.rs``."""
    b = key.encode("utf-8")
    if not b:
        return "empty game path"
    if len(b) > MAX_GAME_PATH_LEN:
        return f"game path exceeds {MAX_GAME_PATH_LEN} bytes"
    if any(x < 0x20 or x == 0x7F for x in b):
        return "control character in game path"
    if normalize_game_path(key) != key:
        return "game path is not normalised"
    if key.startswith("/") or key.endswith("/"):
        return "game path has leading or trailing '/'"
    segs = key.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        return "game path has an empty, '.' or '..' segment"
    if any(seg.endswith((" ", ".")) for seg in segs):
        return "game path segment ends with a space or dot"
    if any(ch in ':*?"<>|' for ch in key):
        return "game path contains a character Windows file paths can't hold"
    if key.startswith("meta/"):
        return "meta/ files are read directly by the file loader, not by the package worker"
    if is_dlc_path(key):
        return DLC_WHY
    if not allow_dds and key.endswith(".dds"):
        return "textures (.dds) require a staged 0.pathc built from vanilla meta/0.pathc"
    return None


def _load_pamt_path_maps(
    game_dir: Path, pamt_dir: str, cache: dict,
) -> tuple[dict[str, set[str]], set[str]]:
    """Return ``(flat_lower -> set of full_lower, set of full_lower)`` for ``pamt_dir``."""
    if pamt_dir in cache:
        return cache[pamt_dir]
    from cdumm.archive.paz_parse import parse_pamt
    flat_to_full: dict[str, set[str]] = {}
    all_full: set[str] = set()
    pamt = Path(game_dir) / pamt_dir / "0.pamt"
    if pamt.is_file():
        try:
            flat_entries = parse_pamt(str(pamt), paz_dir=str(pamt.parent))
            full_entries = parse_pamt(
                str(pamt), paz_dir=str(pamt.parent), full_paths=True)
            for fe, fu in zip(flat_entries, full_entries, strict=True):
                tick()
                fn = normalize_game_path(fe.path)
                un = normalize_game_path(fu.path)
                all_full.add(un)
                flat_to_full.setdefault(fn, set()).add(un)
        except (OSError, ValueError) as e:
            logger.debug("runtime_apply: PAMT parse failed for %s: %s", pamt, e)
    cache[pamt_dir] = (flat_to_full, all_full)
    return flat_to_full, all_full


def resolve_full_game_path(
    game_dir: Path,
    pamt_dir: str,
    entry_path: str,
    cache: dict,
) -> tuple[str | None, str | None]:
    """Resolve ``(pamt_dir, entry_path)`` to the full hierarchical VFS path the
    game passes to ``ResourceLoadWorker_Package``.

    Returns ``(full_path, None)`` or ``(None, refusal_reason)``.
    """
    norm = normalize_game_path(entry_path)
    if not norm:
        return None, "empty entry path"
    if pamt_dir:
        flat_to_full, all_full = _load_pamt_path_maps(game_dir, pamt_dir, cache)
        if norm in all_full:
            return norm, None
        candidates = flat_to_full.get(norm)
        if candidates:
            if len(candidates) == 1:
                return next(iter(candidates)), None
            return None, (
                f"{pamt_dir}/{entry_path}: flattened path matches "
                f"{len(candidates)} different files in {pamt_dir}/0.pamt "
                f"({', '.join(sorted(candidates)[:3])}); cannot resolve "
                f"unambiguously for runtime manifest"
            )
    return norm, None


# ── byte-patch & 2.06-table safety guards (PR #516 parity, sizes may change) ──


def _table_stem(path: str) -> str | None:
    from cdumm.archive.table_ext import split_table_ext
    stem, ext = split_table_ext(str(path).replace("\\", "/").rsplit("/", 1)[-1])
    return stem.lower() if ext is not None else None


def _replace_shape_runtime(c: dict) -> str | None:
    """Validate a replace change for the runtime route.

    Unlike in-place installs, the runtime plugin serves whole decoded files so
    a replace whose ``patched`` length differs from ``original`` is allowed —
    provided ``original`` is non-empty valid hex (so the byte patcher checks
    the vanilla bytes before replacing them).
    """
    try:
        orig = bytes.fromhex(c["original"])
        new = bytes.fromhex(c.get("patched") or "")
    except (TypeError, ValueError):
        return "malformed"
    if not new:
        return "malformed"
    if not orig:
        return "empty"
    return None


# Why a file or change of one mod is left out while the rest installs.
WHY_DLC = "mods can't change the DLC's files"
WHY_PATH = "the game can't load a file with this name or path"
WHY_WHICH = ("the game has several files of this name, and the mod doesn't say "
             "which one it changes")
WHY_NOT_DDS = "it isn't a DDS texture"
WHY_ARCHIVE = ("the archive or its index is damaged, or the mod was made "
               "for another game version. Download the mod again and import it")
WHY_NO_ARCHIVE = ("your game doesn't have this archive, so the mod was made "
                  "for another game version")
WHY_BOTH = "the mod also has a file or folder of the same name"
WHY_TEXTURE = ("the texture is damaged or cut short. Download the mod again, "
               "or ask its author to export it again")
WHY_WHOLE_FILE = "no mod can change this file on this game version"
WHY_UNCHECKED = ("its patch doesn't give the original bytes, so CDUMM "
                 "can't check that it fits")
WHY_BAD_BYTES = "its patch has bytes that can't be read"


def left_out(who: str, file: str, why: str) -> str:
    return (f"'{who or '?'}' was installed without {file}: "
            f"{why.rstrip('.')}.")


def _bare_path(path: str | None) -> str:
    """A file's path as the game names it, without the archive folder
    (``0008/``) some mods put first."""
    return re.sub(r"^\d{4}/", "", normalize_game_path(path or ""))


def same_file(path: str | None, target: str) -> bool:
    """Whether a stored file's ``path`` is the file a patch names, which
    may be without its folders."""
    a, b = _bare_path(path), _bare_path(target)
    return bool(a) and (a == b or a.endswith("/" + b)
                        or b.endswith("/" + a))


def _unsafe_change(c: dict) -> str | None:
    """What makes a byte change unsafe in any file, or ``None``."""
    if str(c.get("type", "replace")) == "insert":
        return "insert"
    if "original" not in c:
        return "unchecked"
    return _replace_shape_runtime(c)


def take_unsafe_byte_patches(
    synth_data: dict,
    is_206_table: Callable[[str], bool],
) -> list[tuple[object, str, str]]:
    """Take a mod's changes to a file out of ``synth_data`` when one of
    them can't be checked against the game's bytes, or the file is a DLC's.
    Returns ``(mod id, file, why)`` of each.

    Data tables stay, those only a DLC has too: their changes are
    translated, or left out by name, in a later step. :func:`byte_patch_refusals` still checks the result.
    """
    from cdumm.engine.format3_206 import dlc_only_target
    # {(mod id, file): why}; a mod may name one file in two ways
    bad: dict[tuple[object, str], str] = {}
    out: list[tuple[object, str, str]] = []
    patches = synth_data.get("patches") or []

    def key(c: dict, gf: str) -> tuple[object, str]:
        return c.get("_source_mod_id"), _bare_path(gf)

    for p in patches:
        gf = str(p.get("game_file") or "")
        dlc = is_dlc_path(gf)
        if dlc_only_target(gf) is not None if dlc else (
                _table_stem(gf) is not None and is_206_table(gf)):
            continue
        for c in p.get("changes") or ():
            kind = "dlc" if dlc else _unsafe_change(c)
            if kind is not None:
                bad.setdefault(
                    key(c, gf),
                    WHY_DLC if kind == "dlc" else
                    WHY_BAD_BYTES if kind == "malformed" else WHY_UNCHECKED)
    if not bad:
        return out
    kept: list[dict] = []
    for p in patches:
        gf = str(p.get("game_file") or "")
        changes = p.get("changes") or []
        left = [c for c in changes if key(c, gf) not in bad]
        out += [(mid, gf, bad[mid, path]) for mid, path in dict.fromkeys(
            key(c, gf) for c in changes) if (mid, path) in bad]
        if left or not changes:
            kept.append({**p, "changes": left})
    synth_data["patches"] = kept
    return out


def byte_patch_refusals(
    patches: Iterable[dict],
    mod_names: dict,
    is_206_table: Callable[[str], bool],
) -> list[str]:
    """Return refusal reasons for JSON byte patches on the runtime route, or ``[]``.

    Guards (matching PR #516's safety rules, while allowing size-changing
    replaces that carry valid ``original`` bytes):
    * Any change a mod makes to a DLC path is refused (CDUMM's own mirror
      of 2.06 value writes onto pinned DLC table copies happens later, in
      ``mirror_dlc_table_entries``), except to a table only a DLC has: the
      Apply took those out and translated them (``BYTEPATCH_TAKEN_TAG``).
    * Any change to a game 2.06 data table (``is_206_table``) not produced by
      CDUMM's 2.06 value writer (``_f3_206_verified``) is refused.
    * On any entry, an ``insert`` (no checkable ``original``), a replace
      missing ``original``, empty ``original``, or invalid hex ``original`` /
      ``patched`` is refused.
    """
    from cdumm.engine.format3_206 import dlc_only_target
    counts: dict[tuple[str, str, str], int] = {}
    t206: dict[str, bool] = {}
    for p in patches:
        gf = str(p.get("game_file") or "")
        changes = p.get("changes") or []
        if not gf or not changes:
            continue
        dlc = is_dlc_path(gf)
        only = dlc_only_target(gf) is not None
        if not dlc and gf not in t206:
            t206[gf] = _table_stem(gf) is not None and bool(is_206_table(gf))
        for c in changes:
            if not isinstance(c, dict):
                continue
            # translated or left out by name already, whatever its shape
            if only and c.get(BYTEPATCH_TAKEN_TAG):
                continue
            if dlc:
                kind = "dlc"
            elif t206.get(gf):
                if c.get(F3_206_TAG) or c.get(F3_206_REBUILD_TAG) \
                        or c.get(BYTEPATCH_TAKEN_TAG):
                    continue
                kind = "206"
            else:
                kind = _unsafe_change(c)
                if kind is None:
                    continue
            mid = c.get("_source_mod_id")
            who = mod_names.get(mid) or (
                f"mod {mid}" if mid is not None else "a mod")
            key = (str(who), gf, kind)
            counts[key] = counts.get(key, 0) + 1

    reasons: list[str] = []
    for (who, gf, kind), n in counts.items():
        s = "" if n == 1 else "s"
        if kind == "dlc":
            reasons.append(f"'{who}' targets {gf}: {DLC_WHY}")
        elif kind == "206":
            reasons.append(
                f"'{who}' patches {n} byte offset{s} in {gf}, a game data "
                f"table: {TABLE_206_WHY}")
        elif kind == "insert":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} use raw \"insert\" with no "
                f"checkable \"original\" bytes, so CDUMM won't apply them")
        elif kind == "unchecked":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} carry no \"original\" bytes, "
                f"so CDUMM can't check that they land on the bytes the mod "
                f"was made for")
        elif kind == "empty":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} carry empty \"original\" "
                f"bytes, which match anywhere without verification")
        else:
            reasons.append(
                f"'{who}': {n} change{s} in {gf} have \"original\" or "
                f"\"patched\" bytes that aren't valid hex")
    return reasons


def f3_206_spans(
    patches: Iterable[dict],
) -> dict[str, list[tuple[int, bytes, bytes]]]:
    """Collect the ``(offset, original, patched)`` spans tagged with
    :data:`F3_206_TAG` (produced by CDUMM's 2.06 value writer), keyed by
    lowercase table stem."""
    out: dict[str, list[tuple[int, bytes, bytes]]] = {}
    for p in patches:
        stem = _table_stem(str(p.get("game_file") or ""))
        if stem is None:
            continue
        for c in p.get("changes") or ():
            if not (isinstance(c, dict) and c.get(F3_206_TAG)):
                continue
            try:
                span = (
                    int(c["offset"]),
                    bytes.fromhex(c["original"]),
                    bytes.fromhex(c["patched"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
            out.setdefault(stem, []).append(span)
    return out


def f3_206_ops(patches: Iterable[dict]) -> dict[str, list[dict]]:
    """The op logs of CDUMM's Format 3 engine (``format3_207``), keyed by
    lowercase base table stem: every intent it applied to the table, in
    the order it applied them. ``table_write_refusals`` builds the table
    again from these on the live bytes, and the DLC mirror replays them
    onto DLC copies. A table the engine resized is in the map even when
    only its header change is seen.

    The ops of a table ride on several of its changes, so each is taken
    once. One intent can have two on the same record: a ``match`` that
    picks the record in the base table and in the DLC copy, written to
    each on its own, logs one op for the base table and one for the copy
    (``dlc``, ``copies``)."""
    out: dict[str, list[dict]] = {}
    seen: set[tuple] = set()
    for p in patches:
        stem = _table_stem(str(p.get("game_file") or ""))
        if stem is None:
            continue
        for c in p.get("changes") or ():
            if not isinstance(c, dict):
                continue
            ops = c.get(F3_206_OPS_KEY)
            if ops is None and not c.get(F3_206_REBUILD_TAG):
                continue
            lst = out.setdefault(stem, [])
            for op in ops or ():
                if not isinstance(op, dict):
                    continue
                k = (stem, op.get("mod_id"), op.get("seq"), op.get("key"),
                     repr(op.get("intent")), bool(op.get("dlc")),
                     repr(op.get("copies")))
                if k in seen:
                    continue
                seen.add(k)
                lst.append(op)
    return out


def _body_path_for(path: str) -> str:
    """The body path that goes with a table header path (a body path is
    returned as it is)."""
    for a, b in ((".staticinfoheader", ".staticinfobody"),
                 (".pabgh", ".pabgb")):
        if path.lower().endswith(a):
            return path[:-len(a)] + b
    return path


def _rederive_206(game_dir: Path, stem: str, ops_map: dict[str, list[dict]],
                  cache: dict, live_cache: dict, pamt_dir: str,
                  game_path: str) -> tuple[bytes, bytes] | str:
    """The table ``stem`` (``storeinfo`` or ``storeinfo.dlc_01``) built
    again from the engine's op log on the live vanilla bytes: ``(body,
    header)``, or why it can't be. A base table is built by
    ``build_table_207`` from the logged intents in their order; a DLC copy
    takes ``replay_on`` of its base table's log."""
    if stem in cache:
        return cache[stem]
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine import apply_progress
    from cdumm.engine import format3_206 as F
    from cdumm.engine import format3_207 as E
    from cdumm.engine.table_lazy_206 import open_lazy_dlc
    apply_progress.stage(f"Checking game table {stem}")
    base_stem, _, dlc = stem.partition(".")
    if dlc and F.dlc_only(base_stem) == dlc:
        dlc = ""        # no base table: built like one
    ops = ops_map.get(base_stem) or []
    body_path = _body_path_for(game_path)
    body = _live_entry_bytes(game_dir, pamt_dir, body_path, live_cache)
    header = _live_entry_bytes(game_dir, pamt_dir,
                               header_path_for(body_path), live_cache)
    if body is None or header is None:
        cache[stem] = (f"CDUMM can't read the live '{stem}' to build it "
                       f"again from the mods' Format 3 intents")
        return cache[stem]
    if not dlc:
        batch = []
        for op in sorted(ops, key=lambda o: int(o.get("seq", 0))):
            if op.get("dlc"):
                continue        # routed to the DLC copies only
            batch.append(E.BatchIntent(
                int(op.get("mod_id", -1)), str(op.get("mod_name", "")),
                int(op.get("seq", 0)), E.intent_from_json(op["intent"])))
        # (the words of new strings were judged when the table was built)
        res = E.build_table_207(f"{base_stem}.pabgb", body, header, batch,
                                words=lambda *_a: None)
        if res.refused:
            cache[stem] = (
                f"building '{stem}' again from the mods' Format 3 intents "
                f"refused {len(res.refused)} of them on the live bytes "
                f"({res.refused[0][1]})")
        else:
            cache[stem] = ((res.new_body, res.new_header)
                           if res.touched else (body, header))
        return cache[stem]
    base_path = body_path.replace(f".{dlc}.", ".")
    base_body = _live_entry_bytes(game_dir, "0008", base_path, live_cache)
    base_hdr = _live_entry_bytes(game_dir, "0008",
                                 header_path_for(base_path), live_cache)
    if base_body is None or base_hdr is None:
        cache[stem] = (f"CDUMM can't read the live base table of '{stem}' "
                       f"to match it to a write policy")
        return cache[stem]
    lz, why = open_lazy_dlc(base_stem, dlc, body, header, base_body,
                            base_hdr)
    if lz is None:
        cache[stem] = str(why)
        return cache[stem]
    by_key: dict[int, list[dict]] = {}
    for op in ops:
        by_key.setdefault(int(op.get("key", -1)), []).append(op)
    nb, nh, _t, _notes, refusals = E.replay_on(lz, by_key, "")
    cache[stem] = "; ".join(refusals) if refusals else (nb, nh)
    return cache[stem]


def _decode_pamt_entry(game_dir: Path, paz_entry) -> bytes | None:
    """Decode one live vanilla PAMT entry to its plain bytes, or None."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    paz_file = Path(paz_entry.paz_file)
    if not paz_file.is_absolute():
        paz_file = Path(game_dir) / paz_file
    if not paz_file.is_file():
        return None
    try:
        return _extract_from_paz(paz_entry, str(paz_file))
    except Exception:  # noqa: BLE001 - unreadable means refuse
        return None


def _live_entry_bytes(
    game_dir: Path, pamt_dir: str, entry_path: str, cache: dict,
) -> bytes | None:
    """Read and decode ``entry_path`` from ``pamt_dir/0.pamt``."""
    from cdumm.archive.paz_parse import parse_pamt
    if pamt_dir not in cache:
        idx: dict[str, list] = {}
        pamt = Path(game_dir) / pamt_dir / "0.pamt"
        if pamt.is_file():
            try:
                flat = parse_pamt(str(pamt), paz_dir=str(pamt.parent))
                full = parse_pamt(
                    str(pamt), paz_dir=str(pamt.parent), full_paths=True)
                for fe, fu in zip(flat, full, strict=True):
                    tick()
                    idx.setdefault(normalize_game_path(fe.path), []).append(fe)
                    un = normalize_game_path(fu.path)
                    if un != normalize_game_path(fe.path):
                        idx.setdefault(un, []).append(fe)
            except (OSError, ValueError):
                pass
        cache[pamt_dir] = idx
    hits = cache[pamt_dir].get(normalize_game_path(entry_path), [])
    if len(hits) != 1:
        return None
    return _decode_pamt_entry(game_dir, hits[0])


@dataclass
class PlannedRuntimeEntry:
    """One decoded file to stage under ``bin64/cdumm/files/<game_path>``."""

    game_path: str
    pamt_dir: str
    entry_path: str
    body: bytes
    mods: list[str] = field(default_factory=list)
    # (which mod, its name, its priority) of each mod that is in it
    made_by: list[tuple[object, str, int]] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.body)

    @property
    def is_dds(self) -> bool:
        return self.game_path.endswith(".dds")


def _mods_of(meta: dict) -> list[str]:
    names: list[str] = []
    mn = meta.get("mod_name")
    if isinstance(mn, str) and mn.strip():
        names.extend(p.strip() for p in mn.split(",") if p.strip())
    for m in meta.get("mods") or []:
        if isinstance(m, str) and m.strip() and m.strip() not in names:
            names.append(m.strip())
    return names


def mods_in(meta: dict) -> list[tuple[object, str, int]]:
    """Which mods an overlay entry's bytes are from: the mod, its name and
    its priority. Two mods may have one name."""
    its = meta.get("_in")
    if its:
        return list(its)
    return [(name, name, meta.get("priority", 10_000))
            for name in _mods_of(meta)]


def table_write_refusals(
    game_dir: Path,
    entries: list[PlannedRuntimeEntry],
    spans_206: dict[str, list[tuple[int, bytes, bytes]]] | None = None,
    ops_206: dict[str, list[dict]] | None = None,
    rebuilt: dict | None = None,
) -> list[str]:
    """Final 2.06-table safety gate over every planned runtime entry.

    ``rebuilt``: tables the caller had ``_rederive_206`` build from this
    same ``ops_206``. The DLC mirror's copies are nothing but that, so
    building each a second time would only take as long again.

    On a game 2.06 table (live header satisfies ``looks_key_ordinal``):
    * A table (or DLC copy of one) CDUMM's Format 3 engine wrote
      (``ops_206``, from :func:`f3_206_ops`) is built again here from the
      engine's op log on the live vanilla bytes, and its body and header
      must be exactly those bytes; every check the engine makes on a
      rebuild runs again on the way.
      The two halves are checked as a pair: a half that isn't served
      stays the live one, so a served body (or header) whose partner the
      rebuild changes too is refused unless that partner is served as
      exactly the rebuilt bytes.
    * Anywhere else a header never changes, and every byte of the new body
      that differs from the live vanilla body must lie in a span from
      ``spans_206`` holding the exact written bytes over the exact
      expected original bytes.
    * A table whose live header or body cannot be read is refused as well.
    """
    from cdumm.archive.table_ext import header_path_for, is_header_path
    from cdumm.semantic.record_header import looks_key_ordinal
    spans_map = spans_206 or {}
    ops_map = ops_206 or {}
    rederived: dict = {} if rebuilt is None else rebuilt
    reasons: list[str] = []
    cache: dict = {}
    #: (pamt dir, body path) -> the served halves of an engine-written
    #: table ("b"/"h"), its stem and who serves it
    pairs: dict[tuple[str, str], dict] = {}
    refused_pairs: set[tuple[str, str]] = set()
    for ent in entries:
        stem = _table_stem(ent.game_path)
        if stem is None:
            continue
        who = ", ".join(ent.mods) or "a mod"
        label = f"{ent.game_path} ({who})"
        n_reasons = len(reasons)
        pk = (ent.pamt_dir, normalize_game_path(_body_path_for(ent.game_path)))
        if ent.pamt_dir and stem.partition(".")[0] in ops_map:
            g = pairs.setdefault(pk, {"stem": stem, "who": who})
            g["h" if is_header_path(ent.game_path) else "b"] = ent.body
        try:
            _table_entry_refusals(
                game_dir, ent, stem, label, ops_map, spans_map, rederived,
                cache, reasons, looks_key_ordinal, header_path_for,
                is_header_path)
        finally:
            if len(reasons) != n_reasons:
                refused_pairs.add(pk)
    for pk, g in pairs.items():
        if pk in refused_pairs:
            continue
        pamt_dir, body_path = pk
        stem = g["stem"]
        want = _rederive_206(game_dir, stem, ops_map, rederived, cache,
                             pamt_dir, body_path)
        if isinstance(want, str):
            reasons.append(f"{body_path} ({g['who']}): {want}")
            continue
        live_b = _live_entry_bytes(game_dir, pamt_dir, body_path, cache)
        live_h = _live_entry_bytes(game_dir, pamt_dir,
                                   header_path_for(body_path), cache)
        got_b, got_h = g.get("b", live_b), g.get("h", live_h)
        if got_b == want[0] and got_h == want[1]:
            continue
        bad = [w for w, ok in (("body", got_b == want[0]),
                               ("header", got_h == want[1])) if not ok]
        reasons.append(
            f"{body_path} ({g['who']}): the '{stem}' CDUMM builds again from "
            f"the mods' Format 3 intents has another {' and '.join(bad)} "
            f"than the one that would be in play (a half that isn't served "
            f"stays the game's own), and a table's body and header only go "
            f"together, so it isn't served: {TABLE_206_WHY}")
    return reasons


def _table_entry_refusals(game_dir, ent, stem, label, ops_map, spans_map,
                          rederived, cache, reasons, looks_key_ordinal,
                          header_path_for, is_header_path) -> None:
    """``table_write_refusals`` for one entry (reasons appended)."""
    if not ent.pamt_dir:
        reasons.append(
            f"{label}: missing PAMT directory, so CDUMM can't verify "
            f"whether '{stem}' has the current game's table layout")
        return
    live = _live_entry_bytes(game_dir, ent.pamt_dir, ent.game_path, cache)
    if is_header_path(ent.game_path):
        header = live
    else:
        header = _live_entry_bytes(
            game_dir, ent.pamt_dir, header_path_for(ent.game_path), cache)
    if header is None:
        reasons.append(
            f"{label}: CDUMM can't read this table's live header, so it "
            f"can't tell whether '{stem}' has the current game's table "
            f"layout and won't serve it")
        return
    if not looks_key_ordinal(header):
        return
    if live is not None and ent.body == live:
        return
    if stem.partition(".")[0] in ops_map:
        want = _rederive_206(game_dir, stem, ops_map, rederived, cache,
                             ent.pamt_dir, ent.game_path)
        if isinstance(want, str):
            reasons.append(f"{label}: {want}")
            return
        exp = want[1] if is_header_path(ent.game_path) else want[0]
        if ent.body == exp:
            return
        reasons.append(
            f"{label}: isn't the '{stem}' CDUMM builds again from the "
            f"mods' Format 3 intents on the live table, so it isn't "
            f"served: {TABLE_206_WHY}")
        return
    if is_header_path(ent.game_path):
        reasons.append(
            f"{label}: this would change the header of table '{stem}'; on "
            f"this game version CDUMM serves a changed table header only "
            f"when its Format 3 engine rebuilt the table")
        return
    if live is None:
        reasons.append(
            f"{label}: CDUMM can't read this table's live body to verify "
            f"the change")
        return
    work = bytearray(ent.body)
    for off, orig, new in spans_map.get(stem, ()):
        end = off + len(new)
        if (len(orig) == len(new) and off >= 0 and end <= len(work)
                and live[off:end] == orig
                and bytes(work[off:end]) == new):
            work[off:end] = orig
    if len(work) == len(live) and bytes(work) == live:
        return
    first = next(
        (i for i, (a, b) in enumerate(zip(work, live, strict=False)) if a != b),
        min(len(work), len(live)),
    )
    reasons.append(
        f"{label}: changes bytes of table '{stem}' (first at offset "
        f"{first:,}) that CDUMM's Format 3 table writer didn't make: "
        f"{TABLE_206_WHY}")


@dataclass
class DlcMirror:
    """What :func:`mirror_dlc_table_entries` found.

    ``entries`` are the DLC table copies to serve (already gated), and
    ``mirrored`` says in words what each one carries. ``refusals`` name
    every DLC copy that holds an edited record but can't take the mirror;
    the caller refuses the whole Apply on any of them, because serving the
    base edit alone would leave the DLC copy shadowing it.
    """

    entries: list[PlannedRuntimeEntry] = field(default_factory=list)
    mirrored: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)


def mirror_dlc_table_entries(
    game_dir: Path,
    planned: list[PlannedRuntimeEntry],
    f3_206_changes: Iterable[tuple[str, list[dict]]],
) -> DlcMirror:
    """Mirror CDUMM's verified 2.06 table value writes onto the DLC copies
    of the same tables, such as
    ``gamedata/binarystaticinfo__/bin/vehicleinfo.dlc_01.staticinfobody``.

    Game 2.06 loads both ``<table>.staticinfobody`` and
    ``<table>.dlc_01.staticinfobody``, and a DLC copy that holds an edited
    record's key (Horse, key 16960, is in ``vehicleinfo.dlc_01``) is the one
    the game used in a live 2.06.1 run, so a base-only edit wouldn't show.

    Gates, each of which refuses (reason in ``refusals``) rather than
    skipping when the DLC copy holds an edited key:

    * the DLC copy must be pinned in the ``dlc_tables`` of the same write
      policy that pins the live base table, and match those pins
      (``format3_206.open_dlc_copy``: sizes, sha256, class, layout spec,
      every record tiling);
    * each mirrored write goes to the field of the same name in the record
      with the same key, at the same width, and the record must still tile
      after it. Every 2.06 value write is a ``set``, so the DLC field takes
      the base write's new bytes even when it held a different value than
      the base (the note shown to the user says so); a field that already
      holds them is left alone;
    * the DLC path must pass :func:`validate_game_path`, and the patched
      copy must pass :func:`table_write_refusals` with exactly these spans,
      the same final gate base tables pass.

    A DLC copy that doesn't hold any edited key needs no mirror and is left
    alone. Nothing under ``dlc/`` is modified; mirrored copies are served
    like any other runtime entry.
    """
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.archive.table_ext import header_path_for, is_header_path
    from cdumm.engine import format3_206 as F
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.semantic.record_header import parse_key_ordinal_index

    out = DlcMirror()
    dlc_root = Path(game_dir) / "dlc"
    if not dlc_root.is_dir():
        return out

    changes_by_stem: dict[str, list[dict]] = {}
    for gf, ch_list in f3_206_changes or ():
        stem = _table_stem(str(gf or ""))
        if stem is None:
            continue
        for c in ch_list or ():
            # The engine's changes carry an op log and are mirrored by
            # replaying it (mirror_dlc_replays).
            if isinstance(c, dict) and c.get(F3_206_TAG) \
                    and c.get(F3_206_OPS_KEY) is None:
                changes_by_stem.setdefault(stem, []).append(c)
    if not changes_by_stem:
        return out

    planned_by_stem: dict[str, PlannedRuntimeEntry] = {}
    existing_paths: set[str] = set()
    for ent in planned:
        existing_paths.add(normalize_game_path(ent.game_path))
        st = _table_stem(ent.game_path)
        if st is not None and not is_header_path(ent.game_path):
            planned_by_stem.setdefault(st, ent)

    live_cache: dict = {}
    spans: dict[str, list[tuple[int, bytes, bytes]]] = {}
    candidates: list[PlannedRuntimeEntry] = []
    for dlc_dir in sorted(p for p in dlc_root.iterdir() if p.is_dir()):
        dlc_name = dlc_dir.name.lower()
        pamt_dir = f"dlc/{dlc_name}/0008"
        pamt_path = dlc_dir / "0008" / "0.pamt"
        if not pamt_path.is_file():
            continue
        try:
            dlc_entries = parse_pamt(
                str(pamt_path), paz_dir=str(pamt_path.parent), full_paths=True)
        except Exception as e:  # noqa: BLE001 - unreadable DLC PAMT
            for stem in sorted(changes_by_stem):
                if stem in planned_by_stem:
                    out.refusals.append(
                        f"{pamt_dir}/0.pamt: CDUMM can't read it ({e}), so it "
                        f"can't tell whether a DLC copy of '{stem}' shadows "
                        f"the edit")
            continue
        by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in dlc_entries}

        for stem, ch_list in sorted(changes_by_stem.items()):
            base_ent = planned_by_stem.get(stem)
            if base_ent is None:
                continue
            be = by_fn.get(f"{stem}.{dlc_name}.staticinfobody")
            he = by_fn.get(f"{stem}.{dlc_name}.staticinfoheader")
            if be is None:
                continue
            dlc_vfs = normalize_game_path(be.path)
            who = ", ".join(base_ent.mods) or "a mod"
            if dlc_vfs in existing_paths:
                continue
            try:
                dlc_body = _extract_from_paz(be)
                dlc_hdr = _extract_from_paz(he) if he is not None else b""
            except Exception as e:  # noqa: BLE001 - unreadable means refuse
                out.refusals.append(
                    f"{dlc_vfs} ({who}): CDUMM can't read this DLC copy of "
                    f"'{stem}' ({e}), so it can't tell whether it shadows the "
                    f"edit")
                continue
            idx = parse_key_ordinal_index(dlc_hdr, dlc_body) if dlc_hdr else None
            if idx is None:
                out.refusals.append(
                    f"{dlc_vfs} ({who}): CDUMM can't read this DLC copy's "
                    f"record index, so it can't tell whether it shadows the "
                    f"edit to '{stem}'")
                continue
            dlc_keys = {e.key for e in idx.entries}
            hit = [c for c in ch_list if c.get("record_key") in dlc_keys]
            if not hit:
                continue
            keys_s = ", ".join(str(k) for k in sorted(
                {int(c["record_key"]) for c in hit}))
            shadow = (f"{dlc_vfs} ({who}): this DLC copy also holds record "
                      f"key {keys_s} of '{stem}', so it would shadow the base "
                      f"edit")
            base_body = _live_entry_bytes(
                game_dir, base_ent.pamt_dir, base_ent.game_path, live_cache)
            base_hdr = _live_entry_bytes(
                game_dir, base_ent.pamt_dir,
                header_path_for(base_ent.game_path), live_cache)
            if base_body is None or base_hdr is None:
                out.refusals.append(
                    f"{shadow}, and CDUMM can't read the live base table to "
                    f"match it to a write policy")
                continue
            t, why = F.open_dlc_copy(
                stem, dlc_name, dlc_body, dlc_hdr, base_body, base_hdr)
            if t is None:
                out.refusals.append(f"{shadow}, and {why}")
                continue
            buf = bytearray(dlc_body)
            dlc_spans: list[tuple[int, bytes, bytes]] = []
            bad: list[str] = []
            differs: list[str] = []
            already: list[str] = []
            for c in hit:
                key = int(c["record_key"])
                label = str(c.get("label") or "")
                fname = label.rsplit(".", 1)[-1] if "." in label else ""
                try:
                    orig_b = bytes.fromhex(str(c["original"]))
                    new_b = bytes.fromhex(str(c["patched"]))
                except (KeyError, ValueError):
                    bad.append(f"key {key}: the change has no checkable bytes")
                    continue
                loc = F.locate_field(t, key, fname) if fname else None
                if loc is None:
                    bad.append(f"key {key}: no field {fname!r} walks in the "
                               f"DLC record")
                    continue
                foff, flen = loc
                if not orig_b or not (flen == len(orig_b) == len(new_b)):
                    bad.append(f"key {key} {fname}: the field is {flen} bytes "
                               f"and the change {len(orig_b)} -> {len(new_b)}")
                    continue
                # Every 2.06 value write is a 'set' (intents_to_changes_206
                # refuses other ops), so the DLC field takes the same new
                # value whatever it held; a DLC value that differs from the
                # base's is noted, not refused.
                cur = bytes(dlc_body[foff:foff + flen])
                if cur == new_b:
                    already.append(f"key {key} {fname}")
                    continue
                if cur != orig_b:
                    differs.append(
                        f"key {key} {fname}: the DLC copy held {cur.hex()} "
                        f"where the base held {orig_b.hex()}; set to "
                        f"{new_b.hex()} like the base")
                buf[foff:foff + flen] = new_b
                dlc_spans.append((foff, cur, new_b))
            if bad:
                out.refusals.append(
                    f"{shadow}, and the mirrored write can't be checked: "
                    + "; ".join(bad))
                continue
            for note in already:
                logger.info("Runtime plugin DLC mirror: %s: %s already holds "
                            "the new value", dlc_vfs, note)
            if not dlc_spans:
                continue
            patched = bytes(buf)
            if len(patched) != len(dlc_body) or not all(
                    F.record_tiles(t, patched, int(c["record_key"]))
                    for c in hit):
                out.refusals.append(
                    f"{shadow}, and the mirrored record no longer tiles with "
                    f"the layout")
                continue
            key_err = validate_game_path(dlc_vfs, allow_dds=False)
            if key_err:
                out.refusals.append(f"{shadow}, and {key_err}")
                continue
            dlc_stem = _table_stem(dlc_vfs)
            if dlc_stem is None:
                out.refusals.append(f"{shadow}, and its name isn't a table's")
                continue
            spans.setdefault(dlc_stem, []).extend(dlc_spans)
            existing_paths.add(dlc_vfs)
            candidates.append(PlannedRuntimeEntry(
                game_path=dlc_vfs,
                pamt_dir=pamt_dir,
                entry_path=dlc_vfs,
                body=patched,
                mods=list(base_ent.mods),
            ))
            out.mirrored.append(
                f"{dlc_vfs}: {len(dlc_spans)} value write(s) from {who} on "
                f"'{stem}' mirrored onto this DLC copy (record key {keys_s}), "
                f"which would otherwise shadow them"
                + (f" ({'; '.join(differs)})" if differs else ""))

    if candidates:
        gate = table_write_refusals(game_dir, candidates, spans)
        if gate:
            out.refusals.extend(gate)
        else:
            out.entries = candidates
    for note in out.mirrored if out.entries else ():
        logger.info("Runtime plugin DLC mirror: %s", note)
    if not out.entries:
        out.mirrored = []
    return out


def dlc_copy_tables(game_dir: Path | str, stem: str
                    ) -> list[tuple[str, bytes, bytes]]:
    """Every DLC copy of table ``stem`` under ``game_dir/dlc`` as
    ``(dlc name, body, header)``, decoded from its live archive (CDUMM
    never changes anything under ``dlc/``). A copy that is listed but
    can't be read raises, so nothing is routed to it unchecked. Of a
    table only a DLC has (``format3_206.dlc_only``) this is the table
    itself: whoever wants copies of a base table checks that first."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    out: list[tuple[str, bytes, bytes]] = []
    dlc_root = Path(game_dir) / "dlc"
    if not dlc_root.is_dir():
        return out
    for dlc_dir in sorted(p for p in dlc_root.iterdir() if p.is_dir()):
        pamt = dlc_dir / "0008" / "0.pamt"
        if not pamt.is_file():
            continue
        name = dlc_dir.name.lower()
        ents = parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                          full_paths=True)
        by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in ents}
        be = by_fn.get(f"{stem}.{name}.staticinfobody")
        he = by_fn.get(f"{stem}.{name}.staticinfoheader")
        if be is None or he is None:
            continue
        out.append((name, _extract_from_paz(be), _extract_from_paz(he)))
    return out


def dlc_archive(dlc: str) -> str:
    """The game folder that holds DLC ``dlc``'s data tables."""
    return f"dlc/{dlc}/0008"


def installed_dlcs(game_dir: Path | str) -> list[str]:
    """The DLC folders (``dlc_01``) under ``game_dir`` that have data
    tables."""
    root = Path(game_dir) / "dlc"
    try:
        return sorted(d.name.lower() for d in root.iterdir()
                      if (d / "0008" / "0.pamt").is_file())
    except OSError:
        return []


def dlc_only_pair(game_dir: Path | str, table: str
                  ) -> tuple[bytes, bytes] | None:
    """``(body, header)`` of a table only a DLC has
    (``format3_206.dlc_only``), decoded from the DLC's live archive (CDUMM
    never changes anything under ``dlc/``), or None when it isn't one or
    the player doesn't have that DLC. A pair that is there but can't be
    read raises."""
    from cdumm.archive.table_ext import strip_table_ext
    from cdumm.engine.format3_206 import dlc_only
    stem = strip_table_ext(table).partition(".")[0]
    dlc = dlc_only(stem)
    if dlc is None or dlc not in installed_dlcs(game_dir):
        return None
    cache: dict = {}
    got = [_live_entry_bytes(Path(game_dir), dlc_archive(dlc),
                             f"{DLC_TABLE_DIR}/{stem}.{dlc}{ext}", cache)
           for ext in (".staticinfobody", ".staticinfoheader")]
    if got[0] is None or got[1] is None:
        raise OSError(f"{dlc_archive(dlc)} has no readable '{stem}'")
    return got[0], got[1]


def dlc_only_missing(game_dir: Path | str | None, table: str) -> str:
    """Why a table only a DLC has can't be changed on this game."""
    from cdumm.archive.table_ext import strip_table_ext
    from cdumm.engine.format3_206 import dlc_only
    stem = strip_table_ext(table).partition(".")[0]
    dlc = dlc_only(stem)
    if game_dir and dlc in installed_dlcs(game_dir):
        return (f"'{stem}' belongs to the DLC {dlc}, and CDUMM couldn't "
                f"read it from the DLC's files, so these changes are left "
                f"out. Let Steam verify the game's files, then Apply again")
    return (f"'{stem}' belongs to the DLC {dlc}, which this game doesn't "
            f"have, so these changes are left out")


def plan_dlc_only_tables(game_dir: Path, tables: Iterable[dict]
                         ) -> list[PlannedRuntimeEntry]:
    """The entries to serve for the tables only a DLC has that this Apply
    changed: ``{"stem", "body", "header", "mods", "ops"}`` each, as the
    Format 3 engine built them. Served at the DLC's own game path (the
    name the game asks for), header only when it changed. Each pair must
    pass :func:`table_write_refusals`, which builds it again from the op
    log on the live DLC bytes; raises :class:`RuntimeApplyRefused` when
    one doesn't."""
    from cdumm.engine.format3_206 import dlc_only
    out: list[PlannedRuntimeEntry] = []
    ops: dict[str, list[dict]] = {}
    cache: dict = {}
    refusals: list[str] = []
    for t in tables:
        stem = t["stem"]
        dlc = dlc_only(stem)
        if dlc is None:
            refusals.append(f"{stem}: isn't a table only a DLC has")
            continue
        ops[stem] = list(t["ops"])
        for ext, new in ((".staticinfobody", t["body"]),
                         (".staticinfoheader", t["header"])):
            path = f"{DLC_TABLE_DIR}/{stem}.{dlc}{ext}"
            if new == _live_entry_bytes(game_dir, dlc_archive(dlc), path,
                                        cache):
                continue
            why = validate_game_path(path, allow_dds=False)
            if why:
                refusals.append(f"{path}: {why}")
                continue
            out.append(PlannedRuntimeEntry(
                game_path=path, pamt_dir=dlc_archive(dlc), entry_path=path,
                body=new, mods=list(t["mods"])))
    if out:
        refusals.extend(table_write_refusals(game_dir, out, None, ops))
    if refusals:
        raise RuntimeApplyRefused(
            "Runtime plugin install refused, and no game file was changed:",
            refusals)
    return out


def dlc_copy_keys(game_dir: Path | str, stem: str) -> set[int]:
    """The record keys every DLC copy of table ``stem`` (``storeinfo``)
    under ``game_dir/dlc`` holds (read from its live header; CDUMM never
    changes anything under ``dlc/``). Empty when there is none or it
    can't be read."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.semantic.record_header import parse_key_ordinal_index
    out: set[int] = set()
    dlc_root = Path(game_dir) / "dlc"
    if not dlc_root.is_dir():
        return out
    for dlc_dir in sorted(p for p in dlc_root.iterdir() if p.is_dir()):
        pamt = dlc_dir / "0008" / "0.pamt"
        if not pamt.is_file():
            continue
        name = dlc_dir.name.lower()
        try:
            ents = parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                              full_paths=True)
            by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in ents}
            be = by_fn.get(f"{stem}.{name}.staticinfobody")
            he = by_fn.get(f"{stem}.{name}.staticinfoheader")
            if be is None or he is None:
                continue
            idx = parse_key_ordinal_index(_extract_from_paz(he),
                                          _extract_from_paz(be))
        except Exception:  # unreadable: the install says so
            logger.debug("DLC copy of %s not read", stem, exc_info=True)
            continue
        if idx is not None:
            out |= {e.key for e in idx.entries}
    return out


def mirror_dlc_replays(
    game_dir: Path,
    planned: list[PlannedRuntimeEntry],
    ops_206: dict[str, list[dict]],
) -> DlcMirror:
    """The DLC copies of the tables CDUMM's Format 3 engine wrote, with the
    engine's op log replayed onto the records they share with the base
    table (``format3_207.replay_on``): the same intents, list elements
    found by what they are (a stock row by its item and side), not by
    position. A DLC copy that holds none of the edited records is left
    alone; one that holds some but doesn't open under its pins, or where
    an op can't be replayed, is refused (``refusals``), because the base
    edit alone would be shadowed. Ops the engine routed to the DLC copies
    only (``"dlc"``: a record only the copy holds, a row naming an item
    only the DLC has) are replayed too, also when the base table didn't
    change and isn't planned. Rows and records the copy gains change its
    .pabgh, which is served with it; both pass
    :func:`table_write_refusals`, which replays the log again on the live
    bytes (and builds the base again without the routed ops)."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.archive.table_ext import header_path_for, is_header_path
    from cdumm.engine.format3_207 import adds_to
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.semantic.record_header import parse_key_ordinal_index

    out = DlcMirror()
    dlc_root = Path(game_dir) / "dlc"
    if not ops_206 or not dlc_root.is_dir():
        return out
    planned_by_stem: dict[str, PlannedRuntimeEntry] = {}
    existing: set[str] = set()
    for ent in planned:
        existing.add(normalize_game_path(ent.game_path))
        st = _table_stem(ent.game_path)
        if st is not None and not is_header_path(ent.game_path):
            planned_by_stem.setdefault(st, ent)
    candidates: list[PlannedRuntimeEntry] = []
    cache: dict = {}
    live_cache: dict = {}
    for dlc_dir in sorted(p for p in dlc_root.iterdir() if p.is_dir()):
        dlc_name = dlc_dir.name.lower()
        pamt_dir = f"dlc/{dlc_name}/0008"
        pamt_path = dlc_dir / "0008" / "0.pamt"
        if not pamt_path.is_file():
            continue
        try:
            dlc_entries = parse_pamt(
                str(pamt_path), paz_dir=str(pamt_path.parent), full_paths=True)
        except Exception as e:  # noqa: BLE001 - unreadable DLC PAMT
            for stem in sorted(ops_206):
                if stem in planned_by_stem:
                    out.refusals.append(
                        f"{pamt_dir}/0.pamt: CDUMM can't read it ({e}), so it "
                        f"can't tell whether a DLC copy of '{stem}' shadows "
                        f"the edit")
            continue
        by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in dlc_entries}
        for stem, ops in sorted(ops_206.items()):
            base_ent = planned_by_stem.get(stem)
            if not ops:
                continue
            if base_ent is not None:
                mods = list(base_ent.mods)
            else:
                # Changes routed to the DLC copies only leave the base
                # table as it is, so it may not be served.
                mods = list(dict.fromkeys(
                    str(o.get("mod_name", "")) for o in ops if o.get("dlc")))
                if not mods:
                    continue
            be = by_fn.get(f"{stem}.{dlc_name}.staticinfobody")
            he = by_fn.get(f"{stem}.{dlc_name}.staticinfoheader")
            if be is None:
                continue
            dlc_vfs = normalize_game_path(be.path)
            if dlc_vfs in existing:
                continue
            who = ", ".join(mods) or "a mod"
            try:
                dlc_body = _extract_from_paz(be)
                dlc_hdr = _extract_from_paz(he) if he is not None else b""
            except Exception as e:  # noqa: BLE001 - unreadable means refuse
                out.refusals.append(
                    f"{dlc_vfs} ({who}): CDUMM can't read this DLC copy of "
                    f"'{stem}' ({e}), so it can't tell whether it shadows the "
                    f"edit")
                continue
            idx = parse_key_ordinal_index(dlc_hdr, dlc_body) \
                if dlc_hdr else None
            if idx is None:
                out.refusals.append(
                    f"{dlc_vfs} ({who}): CDUMM can't read this DLC copy's "
                    f"record index, so it can't tell whether it shadows the "
                    f"edit to '{stem}'")
                continue
            keys = {e.key for e in idx.entries}
            # (a record the engine adds to the copy counts as one it holds)
            keys |= {int(o.get("key", -1)) for o in ops if adds_to([o], dlc_name)}
            hit = sorted({int(o.get("key", -1)) for o in ops} & keys)
            if not hit:
                continue
            keys_s = ", ".join(str(k) for k in hit[:12]) + (
                f" and {len(hit) - 12} more" if len(hit) > 12 else "")
            shadow = (f"{dlc_vfs} ({who}): this DLC copy also holds record "
                      f"key {keys_s} of '{stem}', so it would shadow the base "
                      f"edit")
            got = _rederive_206(game_dir, f"{stem}.{dlc_name}", ops_206, cache,
                                live_cache, pamt_dir, dlc_vfs)
            if isinstance(got, str):
                out.refusals.append(f"{shadow}, and {got}")
                continue
            nb, nh = got
            if nb == dlc_body and nh == dlc_hdr:
                continue
            key_err = validate_game_path(dlc_vfs, allow_dds=False)
            if key_err:
                out.refusals.append(f"{shadow}, and {key_err}")
                continue
            existing.add(dlc_vfs)
            candidates.append(PlannedRuntimeEntry(
                game_path=dlc_vfs, pamt_dir=pamt_dir, entry_path=dlc_vfs,
                body=nb, mods=list(mods)))
            if nh != dlc_hdr:
                hvfs = normalize_game_path(header_path_for(dlc_vfs))
                candidates.append(PlannedRuntimeEntry(
                    game_path=hvfs, pamt_dir=pamt_dir, entry_path=hvfs,
                    body=nh, mods=list(mods)))
                existing.add(hvfs)
            out.mirrored.append(
                f"{dlc_vfs}: the Format 3 changes from {who} on '{stem}' "
                f"replayed onto this DLC copy (record key {keys_s}), which "
                f"would otherwise shadow them"
                + (f"; {len(nb) - len(dlc_body):+d} bytes"
                   if len(nb) != len(dlc_body) else ""))
    if candidates and not out.refusals:
        gate = table_write_refusals(game_dir, candidates, None, ops_206,
                                    rebuilt=cache)
        if gate:
            out.refusals.extend(gate)
        else:
            out.entries = candidates
    if not out.entries:
        out.mirrored = []
    return out


def add_dlc_mirrors(
    game_dir: Path,
    planned: list[PlannedRuntimeEntry],
    f3_206_changes: Iterable[tuple[str, list[dict]]],
    ops_206: dict[str, list[dict]] | None = None,
) -> tuple[list[PlannedRuntimeEntry], list[str]]:
    """``planned`` plus its gated DLC mirrors (sorted by game path), and the
    mirror notes to show the user. Raises :class:`RuntimeApplyRefused` when
    any DLC copy that holds an edited record can't take the mirror."""
    mirror = mirror_dlc_table_entries(game_dir, planned, f3_206_changes)
    replay = mirror_dlc_replays(game_dir, planned, ops_206 or {})
    mirror.refusals.extend(replay.refusals)
    # One file can be served once: two mirrors of the same DLC copy would
    # each carry only part of the edits (and give the manifest two lines).
    seen = {normalize_game_path(e.game_path) for e in mirror.entries}
    for e in replay.entries:
        if normalize_game_path(e.game_path) in seen:
            mirror.refusals.append(
                f"{e.game_path}: both of CDUMM's DLC mirrors would write "
                f"this DLC copy, each with only part of the edits")
    mirror.entries.extend(replay.entries)
    mirror.mirrored.extend(replay.mirrored)
    if mirror.refusals:
        raise RuntimeApplyRefused(
            "Runtime plugin install refused, and no game file was changed. "
            "A DLC copy of an edited table would shadow the edit, and CDUMM "
            "can't mirror it safely:",
            mirror.refusals,
        )
    out = sorted(list(planned) + mirror.entries, key=lambda e: e.game_path)
    return out, list(mirror.mirrored)


# ── PAZ archive unpacking for standalone & whole-archive mods ─────────


def parse_paz_file_path(file_path: str) -> tuple[str, int] | None:
    """Return ``(dir_name, paz_index)`` for a base numbered PAZ path such as
    ``'0041/0.paz'`` or ``'0009/2.paz'``, or ``None`` for anything else
    (including ``dlc/`` paths, ``meta/``, or non-PAZ files)."""
    norm = str(file_path).replace("\\", "/").strip("/")
    if not norm or is_dlc_path(norm):
        return None
    parts = norm.split("/")
    if len(parts) != 2:
        return None
    dir_name, fname = parts
    if len(dir_name) != 4 or not dir_name.isdigit():
        return None
    low = fname.lower()
    if not low.endswith(".paz"):
        return None
    stem = low[:-4]
    if not stem.isdigit():
        return None
    return dir_name, int(stem)


def _extract_paz_entry_bytes(entry, raw: bytes) -> bytes:
    """Decode one PAZ entry slice into the exact bytes the runtime plugin
    serves loose on disk.

    For ``compression_type == 1`` (DDS in PAZ layout), preserves raw bytes
    when the header already carries valid Pearl Abyss ``m1..m4`` metadata in
    ``dwReserved1[0..3]`` or when the entry is stored uncompressed
    (``comp_size == orig_size``); ``plan_runtime_entries`` later turns such a
    partial payload into the plain DDS it serves (:func:`runtime_plain_dds`).
    Otherwise delegates to
    :func:`cdumm.engine.json_patch_handler.decompress_entry`.
    """
    from cdumm.engine.json_patch_handler import decompress_entry

    if (
        entry.compression_type == 1
        and len(raw) >= 128
        and raw[:4] == b"DDS "
        and (
            _extract_dds_reserved_m(raw) != (0, 0, 0, 0)
            or entry.comp_size == entry.orig_size
        )
    ):
        return raw
    content = decompress_entry(raw, entry)
    if str(getattr(entry, "path", "")).lower().endswith(".paloc"):
        content = _paloc_plaintext(entry, content)
    return content


def _paloc_plaintext(entry, content: bytes) -> bytes:
    """A string table as the game reads it: the decrypted ``paloc``
    container.

    ``decompress_entry`` guesses encryption from entropy and never judges
    an entry under 1,024 bytes, so it handed back ciphertext for 154 of the
    675 base-game tables of 2.07.03 (all the small ones, such as the
    587-byte English ``bank.paloc``). The container has a magic, so decide
    by that instead.
    """
    from cdumm.engine.paloc_handler import (
        PalocError,
        decode_paloc_entry,
        is_paloc_container,
    )
    if is_paloc_container(content):
        return content
    try:
        plain, was_encrypted = decode_paloc_entry(content, entry.path)
    except PalocError:
        logger.warning(
            "Runtime plugin: %s is not a string table container, even "
            "decrypted; serving its bytes as stored", entry.path)
        return content
    if was_encrypted:
        entry._encrypted_override = True
    return plain


def _parse_pamt_bytes(
    pamt_bytes: bytes,
    *,
    full_paths: bool,
) -> list:
    """Parse raw PAMT bytes via a temporary ``0.pamt`` file."""
    from cdumm.archive.paz_parse import parse_pamt

    with tempfile.TemporaryDirectory(prefix="cdumm_rt_pamt_") as tmp:
        pamt_file = Path(tmp) / "0.pamt"
        pamt_file.write_bytes(pamt_bytes)
        return parse_pamt(str(pamt_file), paz_dir=tmp, full_paths=full_paths)


def unpack_standalone_paz_entries(
    pamt_bytes: bytes,
    paz_bytes: bytes,
    *,
    paz_index: int = 0,
    pamt_dir: str = "",
    mod_name: str = "",
    priority: int = 0,
    skip_paths: set[str] | None = None,
    held: list[tuple[bytes, dict]] | None = None,
) -> tuple[list[tuple[bytes, dict]], int]:
    """Unpack every entry belonging to ``paz_index`` from a standalone PAZ +
    PAMT mod (e.g. outfit/body refits, mesh packs, loose texture overlays)
    into ``(body, meta)`` tuples compatible with :func:`plan_runtime_entries`.

    The entries of ``skip_paths`` go to ``held`` instead (or nowhere).

    Returns ``(entries, skipped_count)``. Raises ``ValueError`` if the PAMT is
    corrupt, an entry slice is out of bounds, or decompression fails.
    """
    full_entries = _parse_pamt_bytes(pamt_bytes, full_paths=True)
    flat_entries = (
        _parse_pamt_bytes(pamt_bytes, full_paths=False)
        if skip_paths
        else full_entries
    )
    norm_skip = {normalize_game_path(p) for p in (skip_paths or ())}

    out: list[tuple[bytes, dict]] = []
    skipped = 0
    paz_len = len(paz_bytes)
    for fe, fu in zip(flat_entries, full_entries, strict=True):
        tick()
        if fu.paz_index != paz_index:
            continue
        full_path = normalize_game_path(fu.path)
        flat_path = normalize_game_path(fe.path)
        to = out
        if norm_skip and (full_path in norm_skip or flat_path in norm_skip):
            skipped += 1
            if held is None:
                continue
            to = held
        end = fu.offset + fu.comp_size
        if fu.offset < 0 or fu.comp_size < 0 or end > paz_len:
            raise ValueError(
                f"PAZ entry {full_path!r} slice [{fu.offset}:{end}] exceeds "
                f"PAZ size ({paz_len} bytes)"
            )
        raw = paz_bytes[fu.offset:end]
        content = _extract_paz_entry_bytes(fu, raw)
        to.append((
            content,
            {
                "pamt_dir": pamt_dir,
                "entry_path": full_path,
                "full_path": full_path,
                "mod_name": mod_name,
                "priority": priority,
                "flat_path": flat_path,
            },
        ))
    return out, skipped


_TEXT_ENDS = ("xml", ".css", "html", ".js", ".json", ".txt", ".lua", ".csv",
              ".paloc")


_ONLY_LINE_ENDS = bytes(c if c == 10 else 0 for c in range(256))


def _changed_blocks(new: bytes, old: bytes) -> Iterable[int]:
    return (at for at in range(0, len(old), 4096)
            if new[at:at + 4096] != old[at:at + 4096])


@lru_cache(maxsize=32)      # asked again and again for the same few texts
def _changed_parts(new: bytes, old: bytes) -> dict[int, tuple[int, int]]:
    """The first and last changed place of each changed line, by where the
    line starts."""
    parts: dict[int, tuple[int, int]] = {}
    for at in _changed_blocks(new, old):
        line = old.rfind(b"\n", 0, at) + 1
        for i in range(at, min(at + 4096, len(old))):
            if new[i] != old[i]:
                parts[line] = (parts.get(line, (i, i))[0], i)
            if old[i] == 10:
                line = i + 1
    return parts


@lru_cache(maxsize=32)
def _word_parts(new: bytes, old: bytes) -> dict[int, tuple[int, int]]:
    """``_changed_parts`` out to the ends of the words: a shorter word put
    over a longer one would leave a part of that."""
    def word(i: int) -> bool:
        return new[i] in IN_WORD or old[i] in IN_WORD

    parts = {}
    for line, (a, b) in _changed_parts(new, old).items():
        if word(a):
            while a and word(a - 1):
                a -= 1
        if word(b):
            while b < len(old) - 1 and word(b + 1):
                b += 1
            if b < len(old) - 1 and old[b] not in IN_WORD:
                b += 1          # it grew: what comes next is its end
        parts[line] = a, b
    return parts


def nothing_left(own: bytes, body: bytes, game: bytes, path: str) -> bool:
    """Whether ``body`` has none of the changes of a mod's whole file
    ``own``, though that has some which ``body`` lacks. For a ``body`` that
    didn't change when ``own`` was put in."""
    return with_changed_bytes(
        body, own, game, path, (), lines=_changed_parts(own, game)
        if is_text_path(path) and len(own) == len(game) else ()) != body


def is_text_path(path: str) -> bool:
    """Whether the game's file ``path`` is a text, with lines and words."""
    return path.lower().endswith(_TEXT_ENDS)


#: What a word, a number or a colour in a text is written with
IN_WORD = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                    b"0123456789._-#%") | frozenset(range(128, 256))


_WITHOUT_WORDS = bytes(65 if c in IN_WORD else c for c in range(256))
_ONE_WORD = re.compile(rb"A+[^A]*")


def _words(over: bytes, game: bytes, under: bytes
           ) -> Iterable[tuple[int, int]]:
    """The words of a text ``over`` changes, from start to end."""
    done = 0
    for at in _changed_blocks(over, game):
        for i in range(max(at, done), min(at + 4096, len(game))):
            if i < done or over[i] == game[i] or not any(
                    v[i] in IN_WORD for v in (over, game, under)):
                continue        # a space or a comma is by itself
            start, done = i, i + 1
            while start and any(
                    v[start - 1] in IN_WORD for v in (over, game, under)):
                start -= 1
            while done < len(game) and any(
                    v[done] in IN_WORD for v in (over, game, under)):
                done += 1
            yield start, done


def _numbers(places: Iterable[tuple[int, int]], over: bytes, game: bytes,
             under: bytes, edges: Collection[int] = ()
             ) -> Iterable[tuple[int, int]]:
    """The numbers ``over`` changes in ``places``, from start to end. A
    change starts where a number does, and most have four bytes. One with
    fewer can be a part of a number: then it goes on as far as the bytes
    next to it are changed too, no other change wrote them, and it isn't at
    one of ``edges``. Two bytes or more that ``over`` leaves as the game has
    them are taken to be a value of their own."""
    places = sorted({(a, min(b, len(game))) for a, b in places})
    wrote = bytearray(len(game)) if any(
        (b - a) % 4 for a, b in places) else b""
    if wrote:
        for a, b in places:
            wrote[a:b] = b"\1" * (b - a)

    def goes_on(i: int) -> bool:
        return 0 <= i < len(game) and not wrote[i] and (
            over[i] != game[i] or under[i] != game[i])

    for start, end in places:
        for block in range(start, end, 4096):
            if end - block >= 4096 and \
                    over[block:block + 4096] == game[block:block + 4096]:
                continue
            for a in range(block, min(block + 4096, end), 4):
                b = min(a + 4, end)
                if b - a > 1 and over[a:b] == game[a:b]:
                    continue            # taken to be a value of its own
                while b - a < 4 and b not in edges and goes_on(b):
                    b += 1
                while b - a < 4 and a == start and a not in edges \
                        and goes_on(a - 1):
                    a -= 1
                    start -= 1
                if over[a:b] != game[a:b]:
                    yield a, b


def _word_clashes(one: bytes, two: bytes, old: bytes
                  ) -> Iterable[tuple[int, int, int, int, int]]:
    """Each line of which both change a word, and not to the same: 20 and
    200 begin alike. Where it starts, and the part each of them changes."""
    its = _word_parts(two, old)
    for line, (a, b) in _word_parts(one, old).items():
        c, d = its.get(line, (b + 1, b + 1))
        if a <= d and c <= b and \
                one[min(a, c):max(b, d) + 1] != two[min(a, c):max(b, d) + 1]:
            yield line, a, b, c, d


def _same_places(line: int, *texts: bytes) -> bool:
    """Whether the words of the line that starts at ``line`` are in the same
    places in all the texts, and what is between them is the same."""
    end = texts[0].find(b"\n", line)
    end = len(texts[0]) if end < 0 else end
    return len({t[line:end].translate(_WITHOUT_WORDS) for t in texts}) == 1


def with_changed_bytes(under: bytes, over: bytes, game: bytes,
                       path: str = "",
                       places: Iterable[tuple[int, int]] | None = None,
                       edges: Collection[int] = (),
                       lines: Collection[int] = ()
                       ) -> bytes | None:
    """``under`` with the bytes ``over`` changes in the game's file ``path``.
    ``None`` when the two don't go together.

    All three must have one size. A byte both change is ``over``'s. In a text
    a longer word moves what follows it, so there the two may only change
    different lines, or parts of a line that don't reach into each other.

    ``places`` are where patches wrote, each from its start to its end. A
    number there that both change is ``over``'s with all its bytes, also
    those the game has too: 200 and 1000 would make 968. In a text that
    goes for every word. ``edges`` are where patches that aren't in either
    of them start or end: no number goes on past those. ``lines`` of a
    text, by where they start, are put together word by word.
    """
    if not len(under) == len(over) == len(game):
        return None
    text = is_text_path(path)
    words: list[tuple[int, int]] = []
    same: list[tuple[int, int]] = []
    if text:
        ends = game.translate(_ONLY_LINE_ENDS)
        if ends != over.translate(_ONLY_LINE_ENDS) \
                or ends != under.translate(_ONLY_LINE_ENDS):
            return None                 # its lines moved
        ours, theirs = (_changed_parts(f, game) for f in (over, under))
        lines = set(lines)
        for line, a, b, c, d in _word_clashes(over, under, game):
            if line in lines:
                continue
            if places is None:
                return None
            (e, f), (g, h) = ours[line], theirs[line]
            if e <= h and g <= f and over[e:f + 1] != under[e:f + 1]:
                return None
            if _same_places(line, game, under, over):
                continue
            if a <= c and d <= b and all(
                    _ONE_WORD.fullmatch(t[a:b + 1].translate(_WITHOUT_WORDS))
                    for t in (over, under, game)):
                words.append((a, b + 1))    # all it changes in that line
                continue
            if over[a:b + 1] == under[a:b + 1] and not any(
                    0 <= i < len(game) - 1 and under[i] in IN_WORD
                    and under[i + 1] in IN_WORD for i in (a - 1, b)):
                # under has all of it, and no longer word there
                end = game.find(b"\n", line)
                same.append((line, len(game) if end < 0 else end))
                continue
            return None
    out = bytearray(under)
    for at in _changed_blocks(over, game):
        new, old, low = (f[at:at + 4096] for f in (over, game, under))
        out[at:at + 4096] = new if low == old else bytes(
            n if n != o else u for n, o, u in zip(new, old, low, strict=True))
    if places is not None:
        for start, end in _words(over, game, under) if text \
                else _numbers(places, over, game, under, edges):
            out[start:end] = over[start:end]
    for start, end in words:
        out[start:end] = over[start:end]
    for start, end in same:
        out[start:end] = under[start:end]
    return bytes(out)


def beside_file(under: bytes, better: bytes, body: bytes, game: bytes,
                path: str) -> tuple[bytes, list[int]]:
    """What of a mod's whole file ``under`` can go together with another
    mod's ``better`` one, which is in ``body`` already, for
    ``with_changed_bytes``: the file and the ``lines``.

    A whole file doesn't say where its numbers are. Changed bytes in a row
    are ``body``'s when both files change a byte of them: one by one 200 and
    1000 would make 968, and then the rest of the four bytes they are in goes
    with them. A row ends at a fourth byte where one file's changes stop and
    the other's start: those are two numbers. In a text a line both change goes word by word, or
    is the one of ``body`` when its words aren't in the same places.
    """
    if not len(under) == len(better) == len(body) == len(game):
        return under, []
    if is_text_path(path):
        ends = game.translate(_ONLY_LINE_ENDS)
        if any(f.translate(_ONLY_LINE_ENDS) != ends
               for f in (under, better, body)):
            return under, []            # its lines moved
        out, lines = bytearray(under), []
        for line, *_ in _word_clashes(better, under, game):
            if _same_places(line, game, under, better, body):
                lines.append(line)
            else:
                end = game.find(b"\n", line)
                end = len(game) if end < 0 else end
                out[line:end] = body[line:end]
        return bytes(out), lines

    def changed(i: int) -> bool:
        return 0 <= i < len(game) and (
            under[i] != game[i] or better[i] != game[i])

    def ends(i: int) -> bool:
        """Whether a number ends before ``i``, and no change goes across."""
        return i % 4 == 0 and not any(
            f[i - 1] != game[i - 1] and f[i] != game[i]
            for f in (under, better))

    out, done = bytearray(under), 0
    near = {at + n for at in _changed_blocks(better, game)
            for n in (-4096, 0, 4096)}
    for at in _changed_blocks(under, game):
        if at not in near:
            continue
        for i in range(at, min(at + 4096, len(game))):
            if i < done or under[i] == game[i]:
                continue
            start, done = i, i + 1
            while changed(start - 1) and not ends(start):
                start -= 1
            while changed(done) and not ends(done):
                done += 1
            if better[start:done] != game[start:done]:
                start, done = start & -4, min(-(-done & -4), len(game))
                out[start:done] = body[start:done]
    return bytes(out), []


NOT_DDS = "not a DDS file"


def texture_reason(body: bytes) -> str | None:
    """Why the game can't be given ``body`` as a texture, or ``None``."""
    from cdumm.archive.pathc_handler import dds_truncation_reason
    if len(body) < 128 or not body.startswith(b"DDS ") or (
            body[84:88] in (b"DX10", b"GLI1") and len(body) < 148):
        return NOT_DDS
    try:
        plain = runtime_plain_dds(body)
    except ValueError as e:
        return str(e)
    return dds_truncation_reason(plain, _extract_dds_reserved_m(plain))


def unpack_modified_paz_entries(
    game_dir: Path,
    vanilla_dir: Path,
    dir_name: str,
    paz_index: int,
    mod_paz_bytes: bytes,
    mod_pamt_bytes: bytes | None = None,
    *,
    mod_name: str = "",
    priority: int = 0,
    shipped_paz: Iterable[int] | None = None,
    game_copies: dict[str, bytes] | None = None,
) -> list[tuple[bytes, dict]]:
    """Diff a whole-archive modified vanilla PAZ (e.g. bsdiff / FULL_COPY /
    SPRS) against the vanilla archive and return ``(body, meta)`` tuples for
    every changed or newly added entry.

    Unchanged entries whose raw compressed bytes, flags, and original size
    match vanilla are skipped without decompressing. Raises ``ValueError`` /
    ``OSError`` if vanilla or modified indexes cannot be read or decoded.

    Raises :class:`~cdumm.engine.stale_archive.StaleArchiveError` when the
    mod's own index shows it was made for another game build: every file
    the game changed since would differ and be served as the mod's.
    ``shipped_paz`` are the archive numbers in ``dir_name`` the mod ships
    (default: just ``paz_index``). The game's copies of the changed files
    go to ``game_copies``.
    """
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.game_source import backup_file
    from cdumm.engine.stale_archive import (
        StaleArchiveError,
        index_build_reasons,
        stale_message,
    )

    vanilla_pamt = Path(vanilla_dir) / dir_name / "0.pamt"
    if not vanilla_pamt.is_file():
        vanilla_pamt = Path(game_dir) / dir_name / "0.pamt"
    paz_rel = f"{dir_name}/{paz_index}.paz"
    vanilla_paz = (backup_file(vanilla_dir, paz_rel)
                   or Path(game_dir) / paz_rel)
    if not vanilla_pamt.is_file() or not vanilla_paz.is_file():
        raise ValueError(
            f"vanilla archive {dir_name}/{paz_index}.paz or 0.pamt not found"
        )

    van_entries = parse_pamt(
        str(vanilla_pamt), paz_dir=str(vanilla_pamt.parent), full_paths=True)
    van_by_path = {
        normalize_game_path(e.path): e
        for e in van_entries
        if e.paz_index == paz_index
    }

    if mod_pamt_bytes is not None:
        mod_entries = _parse_pamt_bytes(mod_pamt_bytes, full_paths=True)
        reasons = index_build_reasons(
            dir_name, mod_pamt_bytes, vanilla_pamt.read_bytes(),
            shipped_paz=(shipped_paz if shipped_paz is not None
                         else (paz_index,)),
            mod_paths=(normalize_game_path(e.path) for e in mod_entries),
            vanilla_paths=(normalize_game_path(e.path) for e in van_entries),
            shipped_sizes={paz_index: len(mod_paz_bytes)},
        )
        if reasons:
            raise StaleArchiveError(
                stale_message(f"{dir_name}/{paz_index}.paz", reasons))
    else:
        mod_entries = van_entries

    mod_paz_len = len(mod_paz_bytes)
    van_paz_len = vanilla_paz.stat().st_size
    out: list[tuple[bytes, dict]] = []

    with open(vanilla_paz, "rb") as vf:
        for mod_entry in mod_entries:
            tick()
            if mod_entry.paz_index != paz_index:
                continue
            full_path = normalize_game_path(mod_entry.path)
            mod_end = mod_entry.offset + mod_entry.comp_size
            if mod_entry.offset < 0 or mod_entry.comp_size < 0 or mod_end > mod_paz_len:
                raise ValueError(
                    f"modified PAZ entry {full_path!r} slice "
                    f"[{mod_entry.offset}:{mod_end}] exceeds PAZ size ({mod_paz_len})"
                )
            mod_raw = mod_paz_bytes[mod_entry.offset:mod_end]
            van_entry = van_by_path.get(full_path)
            if van_entry is not None:
                van_end = van_entry.offset + van_entry.comp_size
                if (
                    van_entry.offset >= 0
                    and van_entry.comp_size >= 0
                    and van_end <= van_paz_len
                ):
                    vf.seek(van_entry.offset)
                    van_raw = vf.read(van_entry.comp_size)
                    if (
                        mod_raw == van_raw
                        and mod_entry.flags == van_entry.flags
                        and mod_entry.orig_size == van_entry.orig_size
                    ):
                        continue
                    mod_content = _extract_paz_entry_bytes(mod_entry, mod_raw)
                    van_content = _extract_paz_entry_bytes(van_entry, van_raw)
                    if mod_content == van_content:
                        continue
                    if game_copies is not None:
                        game_copies[full_path] = van_content
                else:
                    mod_content = _extract_paz_entry_bytes(mod_entry, mod_raw)
            else:
                mod_content = _extract_paz_entry_bytes(mod_entry, mod_raw)

            out.append((
                mod_content,
                {
                    "pamt_dir": dir_name,
                    "entry_path": full_path,
                    "full_path": full_path,
                    "mod_name": mod_name,
                    "priority": priority,
                },
            ))
    return out


def unpack_pamt_only_entries(
    game_dir: Path,
    vanilla_dir: Path,
    dir_name: str,
    mod_pamt_bytes: bytes,
    *,
    mod_name: str = "",
    priority: int = 0,
) -> list[tuple[bytes, dict]]:
    """Serve an index-only mod: a modified ``NNNN/0.pamt`` with no archive.

    Such an index can only point its files at data already in the game's
    own archives (one file's record made to point at another file's
    bytes, say). Every record that differs from the game's is read from
    the game's archive at the place the mod's index names, and served
    under its path when the content differs from the game's own.

    The mod's index carries the game's archive table, so it must have
    been made from the player's exact archives: any other build has
    moved the data, and its records would point at the wrong bytes.
    Raises :class:`~cdumm.engine.stale_archive.StaleArchiveError` then,
    and ``ValueError`` when the game's index is missing or a record points
    outside its archive or at bytes that don't decode.
    """
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.game_source import backup_file
    from cdumm.engine.stale_archive import (
        StaleArchiveError,
        index_build_reasons,
        stale_message,
    )

    def _game_file(name: str) -> Path:
        rel = f"{dir_name}/{name}"
        return backup_file(vanilla_dir, rel) or Path(game_dir) / rel

    vanilla_pamt = _game_file("0.pamt")
    if not vanilla_pamt.is_file():
        raise ValueError(
            f"{dir_name}/0.pamt: the game has no {dir_name} folder for this "
            f"index to point into")
    van_entries = parse_pamt(
        str(vanilla_pamt), paz_dir=str(vanilla_pamt.parent), full_paths=True)
    mod_entries = _parse_pamt_bytes(mod_pamt_bytes, full_paths=True)
    reasons = index_build_reasons(
        dir_name, mod_pamt_bytes, vanilla_pamt.read_bytes(),
        shipped_paz=(),
        mod_paths=(normalize_game_path(e.path) for e in mod_entries),
        vanilla_paths=(normalize_game_path(e.path) for e in van_entries),
    )
    if reasons:
        raise StaleArchiveError(stale_message(f"{dir_name}/0.pamt", reasons))

    van_by_path = {normalize_game_path(e.path): e for e in van_entries}
    handles: dict[int, object] = {}
    stack = contextlib.ExitStack()

    def _read(entry) -> bytes:
        f = handles.get(entry.paz_index)
        if f is None:
            paz = _game_file(f"{entry.paz_index}.paz")
            if not paz.is_file():
                raise ValueError(
                    f"{dir_name}/0.pamt points {entry.path!r} into "
                    f"{dir_name}/{entry.paz_index}.paz, which your game "
                    f"doesn't have")
            f = handles[entry.paz_index] = stack.enter_context(
                open(paz, "rb"))  # noqa: SIM115 - the stack closes it
        size = os.fstat(f.fileno()).st_size
        end = entry.offset + entry.comp_size
        if entry.offset < 0 or entry.comp_size < 0 or end > size:
            raise ValueError(
                f"{dir_name}/0.pamt points {entry.path!r} at "
                f"[{entry.offset}:{end}], past the end of "
                f"{dir_name}/{entry.paz_index}.paz ({size} bytes)")
        f.seek(entry.offset)
        return f.read(entry.comp_size)

    out: list[tuple[bytes, dict]] = []
    with stack:
        for mod_entry in mod_entries:
            tick()
            full_path = normalize_game_path(mod_entry.path)
            van_entry = van_by_path.get(full_path)
            if van_entry is not None and (
                    mod_entry.paz_index, mod_entry.offset, mod_entry.comp_size,
                    mod_entry.orig_size, mod_entry.flags) == (
                    van_entry.paz_index, van_entry.offset, van_entry.comp_size,
                    van_entry.orig_size, van_entry.flags):
                continue
            raw = _read(mod_entry)
            try:
                content = _extract_paz_entry_bytes(mod_entry, raw)
            except Exception as e:
                raise ValueError(
                    f"{dir_name}/0.pamt points {full_path!r} at bytes that "
                    f"don't decode as that file ({e})") from e
            if van_entry is not None:
                try:
                    if content == _extract_paz_entry_bytes(
                            van_entry, _read(van_entry)):
                        continue
                except Exception as e:  # noqa: BLE001 - serve the mod's
                    # copy then: it differs from what we can read.
                    logger.debug("Game copy of %s unreadable: %s", full_path, e)
            out.append((
                content,
                {
                    "pamt_dir": dir_name,
                    "entry_path": full_path,
                    "full_path": full_path,
                    "mod_name": mod_name,
                    "priority": priority,
                },
            ))
    return out


# ── planning & staged 0.pathc builder ────────────────────────────────


def plan_runtime_entries(
    game_dir: Path,
    overlay_entries: list[tuple[bytes, dict]],
    *,
    staged_whole_files: Iterable[str] = (),
    pamt_updates: Iterable[str] = (),
    spans_206: dict[str, list[tuple[int, bytes, bytes]]] | None = None,
    ops_206: dict[str, list[dict]] | None = None,
    left_out_msgs: list[str] | None = None,
    path_cache: dict | None = None,
) -> list[PlannedRuntimeEntry]:
    """Validate and convert ``ApplyWorker._overlay_entries`` into a sorted,
    deduplicated list of :class:`PlannedRuntimeEntry`.

    With ``left_out_msgs``, a file the game can't be given (a DLC's, one
    with a bad path, a texture that isn't one or is cut short) is left out
    with a message there, and the next mod's copy of it is used. Without,
    it refuses the install.

    ``path_cache``: as for :func:`resolve_full_game_path`, to read the big
    indexes once.

    When multiple mods target the same normalized game path (for example,
    overlapping standalone PAZ / refit / texture mods), the higher-precedence
    entry (lowest CDUMM ``priority`` number; later feed position on a tie)
    wins.

    Raises :class:`RuntimeApplyRefused` if any entry or staged whole file
    violates the runtime plugin rules (DLC, un-decomposed whole-archive edits,
    meta/, ambiguous PAMT path, 0 B or >= 4 GiB, unverified 2.06 table write,
    or ``.dds`` without readable vanilla ``meta/0.pathc``).
    """
    refusals: list[str] = []

    def bad(who: str, path: str, why: str, refusal: str) -> None:
        if left_out_msgs is None:
            refusals.append(refusal)
            return
        msg = left_out(who, path, why)
        if msg not in left_out_msgs:
            logger.warning("Runtime plugin: %s", msg)
            left_out_msgs.append(msg)

    for rel in sorted(set(staged_whole_files)):
        if is_dlc_path(rel):
            refusals.append(f"{rel}: {DLC_WHY}")
        else:
            refusals.append(
                f"{rel}: this mod replaces or patches a whole archive/file "
                f"directly, which the runtime plugin route cannot serve "
                f"without modifying game files")
    for pamt_dir in sorted(set(pamt_updates)):
        if is_dlc_path(pamt_dir):
            refusals.append(f"{pamt_dir}/0.pamt: {DLC_WHY}")
        else:
            refusals.append(
                f"{pamt_dir}/0.pamt: this mod edits the archive index, which "
                f"the runtime plugin route never modifies")

    vanilla_pathc = Path(game_dir) / "meta" / "0.pathc"
    has_vanilla_pathc = vanilla_pathc.is_file()

    path_cache = {} if path_cache is None else path_cache
    copies: dict[str, list[tuple[tuple[int, int], PlannedRuntimeEntry]]] = {}

    for feed_idx, (content, meta) in enumerate(overlay_entries):
        tick()
        pamt_dir = str(meta.get("pamt_dir") or "").strip().strip("/\\")
        raw_ep = str(meta.get("full_path") or meta.get("entry_path") or "")
        mods = _mods_of(meta)
        who = ", ".join(mods) or "a mod"
        try:
            prio_val = int(meta.get("priority", 10_000))
        except (TypeError, ValueError):
            prio_val = 10_000
        rank = (prio_val, -feed_idx)

        if is_dlc_path(pamt_dir) or is_dlc_path(raw_ep):
            bad(who, f"{pamt_dir}/{raw_ep}", WHY_DLC,
                f"{pamt_dir}/{raw_ep} ({who}): {DLC_WHY}")
            continue

        full_path, err = resolve_full_game_path(
            game_dir, pamt_dir, raw_ep, path_cache)
        if err or full_path is None:
            bad(who, f"{pamt_dir}/{raw_ep}",
                WHY_WHICH if normalize_game_path(raw_ep) else WHY_PATH,
                f"{err or raw_ep} ({who})")
            continue

        is_dds = full_path.endswith(".dds")
        if is_dds and not has_vanilla_pathc:
            refusals.append(
                f"{full_path} ({who}): texture (.dds) refused because vanilla "
                f"meta/0.pathc is missing and CDUMM cannot build a staged "
                f"0.pathc")
            continue

        key_err = validate_game_path(full_path, allow_dds=has_vanilla_pathc)
        if key_err:
            bad(who, full_path, WHY_PATH, f"{full_path} ({who}): {key_err}")
            continue

        if len(content) == 0:
            refusals.append(f"{full_path} ({who}): empty (0-byte) file refused")
            continue
        if len(content) > MAX_FILE_SIZE:
            refusals.append(
                f"{full_path} ({who}): file is {len(content)} bytes (>= 4 GiB; "
                f"the game's offsets and sizes are 32-bit)")
            continue

        if is_dds:
            if len(content) < 128 or not content.startswith(b"DDS "):
                bad(who, full_path, WHY_NOT_DDS,
                    f"{full_path} ({who}): not a valid DDS file (need >= 128 "
                    f"bytes starting with 'DDS ')")
                continue
            fourcc = content[84:88]
            if fourcc in (b"DX10", b"GLI1") and len(content) < 148:
                bad(who, full_path, WHY_NOT_DDS,
                    f"{full_path} ({who}): truncated DX10/GLI1 DDS header "
                    f"({len(content)} bytes, need >= 148)")
                continue

        candidate = PlannedRuntimeEntry(
            game_path=full_path,
            pamt_dir=pamt_dir,
            entry_path=raw_ep,
            body=content,
            mods=mods,
            made_by=mods_in(meta),
        )
        copies.setdefault(full_path, []).append((rank, candidate))

    # Only the texture each path will actually serve is converted, so a
    # losing mod's texture never blocks the Apply.
    from cdumm.archive.pathc_handler import dds_truncation_reason

    def fault(ent: PlannedRuntimeEntry) -> tuple[str, str] | None:
        """Make a texture what the game loads. ``(why, why and what to
        do)`` when it can't be."""
        if not ent.game_path.endswith(".dds"):
            return None
        try:
            ent.body = runtime_plain_dds(ent.body)
        except ValueError as e:
            return str(e), (f"{e}. Re-import that mod with this version of "
                            f"CDUMM, or disable it")
        # A texture served plain (m = 0, the engine's uncompressed reader)
        # must hold every byte its header describes. A Pearl Abyss payload
        # kept as is (sizes no CDUMM layout writes) is read with its own
        # m, so it must hold every chunk those sizes and its header say.
        short = dds_truncation_reason(
            ent.body, _extract_dds_reserved_m(ent.body))
        return short and (short, (
            f"{short}. Re-import that mod with this version of CDUMM. If it "
            f"is still refused, the mod needs a new download or a re-export "
            f"of that texture; until then, disable it"))

    winners: list[tuple[tuple[int, int], PlannedRuntimeEntry]] = []
    for path, found in copies.items():
        tick()
        found.sort(key=lambda c: c[0])
        for i, (rank, ent) in enumerate(found):
            who = ", ".join(ent.mods) or "a mod"
            why = fault(ent)
            if why:
                logger.warning("Runtime plugin: %s (%s): %s", path, who, why[0])
                bad(who, path, WHY_TEXTURE,
                    f"{path} ({who}): {why[1]}")
                if left_out_msgs is None:
                    break
                continue
            winners.append((rank, ent))
            for other_rank, other in found[i + 1:]:
                logger.info(
                    "Runtime plugin: %s from '%s' (priority=%d) used over "
                    "'%s' (priority=%d)", path, who, rank[0],
                    ", ".join(other.mods) or "a mod", other_rank[0])
            break

    if left_out_msgs is not None:
        # One mod's file where another has a folder can't both be stored.
        winners.sort(key=lambda c: c[0])
        files: dict[str, str] = {}
        folders: dict[str, str] = {}
        kept = []
        for rank, ent in winners:
            who = ", ".join(ent.mods) or "a mod"
            segs = ent.game_path.split("/")
            above = ["/".join(segs[:n]) for n in range(1, len(segs))]
            other = folders.get(ent.game_path) or next(
                (files[f] for f in above if f in files), None)
            if other:
                bad(who, ent.game_path, WHY_BOTH if other == who else
                    f"'{other}' has a file or folder of the same name and a "
                    f"higher priority", "")
                continue
            files[ent.game_path] = who
            for f in above:
                folders.setdefault(f, who)
            kept.append((rank, ent))
        winners = kept
    planned = [ent for _, ent in winners]

    if planned:
        refusals.extend(table_write_refusals(game_dir, planned, spans_206,
                                             ops_206))

    if refusals:
        raise RuntimeApplyRefused(
            "Runtime plugin install refused, and no game file was changed:",
            refusals,
        )

    planned.sort(key=lambda e: e.game_path)
    return planned


def _extract_dds_reserved_m(body: bytes) -> tuple[int, int, int, int]:
    """Return ``(m1, m2, m3, m4)`` from ``dwReserved1[0..3]`` (``[0x20:0x30]``)
    only when it looks like genuine Pearl Abyss PA-compressed DDS metadata.

    Standard uncompressed DDS exporters (GIMP-DDS, NVTT, Paint.NET, etc.) often
    write printable ASCII encoder tags such as ``"GIMP-DDS"`` or ``"NVTT"``
    into ``dwReserved1``. Copying those raw bytes into ``0.pathc`` makes the
    engine interpret the uncompressed file as PA-compressed with ~1.35 GB sizes.
    When ``dwReserved1`` holds an encoder tag or implausible sizes, return
    ``(0, 0, 0, 0)`` so the engine uses its standard uncompressed DDS reader.
    """
    m = struct.unpack_from("<4I", body, 0x20)
    if m == (0, 0, 0, 0):
        return m
    # Reject 4-byte printable ASCII encoder signatures ("GIMP", "NVTT", "AMD ", ...).
    tag0 = body[0x20:0x24]
    if all(0x20 <= b <= 0x7E for b in tag0):
        return (0, 0, 0, 0)
    # Real PA-compressed DDS always has 0 < m1 <= file_size, and every mip/orig
    # size is bounded relative to the file size.
    fsize = len(body)
    max_uncomp = max(fsize * 16, 64 << 20)
    if m[0] == 0 or m[0] > fsize or any(v > max_uncomp for v in m):
        return (0, 0, 0, 0)
    return m


def runtime_plain_dds(body: bytes) -> bytes:
    """Return ``body`` as the texture the runtime plugin serves.

    ``build_staged_pathc`` reads the staged record's ``m`` from the served
    bytes' ``dwReserved1[0..3]`` (``[0x20:0x30]``), and this function makes
    that field hold exactly what the record will say, so served header and
    record always agree. In practice every texture CDUMM itself prepared is
    served as the plain uncompressed DDS with ``m=(0, 0, 0, 0)``, the form
    the Step D live run proved in game 2.06.1.

    * No plausible Pearl Abyss sizes (zero, an encoder tag such as
      ``GIMP-DDS``, or implausible values): the field is zeroed, nothing
      else changes.
    * A block-compressed texture whose ``m`` is one CDUMM's
      ``_build_dds_partial_payload`` writes is put back to the plain DDS:

      - the first mip really is LZ4 (``body[hs:hs + m1]`` decodes to exactly
        ``m2`` bytes, ``m2`` being the first mip's size): header + decoded
        first mip + the rest (a texture-mod folder's PAZ payload);
      - otherwise the bytes after the header already are the plain mips: a
        loose-file mod's entry delta, which the import stored decompressed
        under the stale LZ4 sizes, a raw first mip (``m1 == m2``), or the
        multi-chunk raw layout (``m`` = the first four mip sizes).

      The result must hold every mip of every slice the header describes
      (``dds_plain_layout``); CDUMM's zero padding after that is dropped,
      and a texture shorter than its header is refused. The edits the
      repack made to the header are undone: ``dwReserved1[0..3]``, the
      depth it forced from 0 to 1, and the format tag it wrote at offset
      124 (``dwReserved2``). Step D served those as 0.
    * Anything else carrying plausible sizes (a format CDUMM cannot lay
      out, or sizes no CDUMM layout writes) is not CDUMM's payload and is
      served unchanged, with the record taking the same ``m`` as its
      header: the vanilla form, and what this route did before.

    Raises ``ValueError`` when the bytes are provably inconsistent with
    their own header.
    """
    m = _extract_dds_reserved_m(body)
    if m == (0, 0, 0, 0):
        if body[0x20:0x30] == bytes(16):
            return body
        out = bytearray(body)
        out[0x20:0x30] = bytes(16)
        return bytes(out)

    from cdumm.archive.overlay_builder import dds_plain_layout
    from cdumm.archive.paz_crypto import lz4_decompress

    layout = dds_plain_layout(body)
    if layout is None:
        return body
    hs, mip_sizes, plain_size = layout
    m1, m2, m3, m4 = m
    sizes4 = (mip_sizes + [0, 0, 0, 0])[:4]
    single_chunk = (0 < m1 <= m2 and m2 == sizes4[0]
                    and m3 == sizes4[1] and m4 == sizes4[2])
    multi_chunk = m == tuple(sizes4) and m1 > m2

    first = None
    if 0 < m1 < m2 and hs + m1 <= len(body):
        try:
            out = lz4_decompress(body[hs:hs + m1], m2)
        except Exception:  # noqa: BLE001 - native and python-lz4 raise
            # different types; any refusal means "not an LZ4 first mip"
            out = None
        if out is not None and len(out) == m2:
            first = out

    if first is not None:
        if m2 != mip_sizes[0]:
            raise ValueError(
                f"texture header sizes m1={m1}, m2={m2} do not match its "
                f"first mip ({mip_sizes[0]} bytes), so it cannot be served "
                f"uncompressed")
        data = body[:hs] + first + body[hs + m1:]
    elif single_chunk or multi_chunk:
        data = body
    else:
        return body

    if len(data) < plain_size:
        raise ValueError(
            f"texture holds {len(data)} bytes but its header describes "
            f"{plain_size} (every mip of every slice), so it cannot be "
            f"served without the game reading past its end")
    extra = data[plain_size:]
    if extra and not any(extra):
        data = data[:plain_size]

    plain = bytearray(data)
    plain[0x20:0x30] = bytes(16)
    flags = struct.unpack_from("<I", plain, 8)[0]
    depth = struct.unpack_from("<I", plain, 24)[0]
    caps2 = struct.unpack_from("<I", plain, 112)[0]
    if depth == 1 and not flags & 0x800000 and not caps2 & 0x200000:
        struct.pack_into("<I", plain, 24, 0)
    plain[124:128] = bytes(4)
    return bytes(plain)


def build_staged_pathc(
    game_dir: Path,
    dds_entries: list[PlannedRuntimeEntry],
) -> tuple[bytes, str, str]:
    """Build a staged ``0.pathc`` from vanilla ``meta/0.pathc`` using the fixed
    ``pathc_handler`` (collision-bucket safe, zeroed non-DX10 tail, cleared
    ``dwReserved1``).

    Each record takes ``m`` from the served bytes' ``dwReserved1[0..3]``, so
    record and served header always agree. ``plan_runtime_entries`` passes
    every served texture through :func:`runtime_plain_dds`, so for every
    texture CDUMM prepared the served bytes are a plain uncompressed DDS and
    ``m`` is ``(0, 0, 0, 0)``, which engages the engine's standard
    uncompressed DDS reader (``0x3d6c94e``). A Pearl Abyss payload CDUMM
    cannot lay out keeps its own validated ``m1..m4``.

    Returns ``(serialized_bytes, staged_sha256_hex, vanilla_sha256_hex)``.
    """
    from cdumm.archive.pathc_handler import (
        create_dds_record_from_bytes,
        read_pathc,
        serialize_pathc,
        update_entry,
    )

    vanilla_pathc = Path(game_dir) / "meta" / "0.pathc"
    if not vanilla_pathc.is_file():
        raise RuntimeApplyRefused(
            f"Cannot stage 0.pathc for texture mods: {vanilla_pathc} not found")
    vanilla_sha = _sha256_file(vanilla_pathc)
    if vanilla_sha is None:
        raise RuntimeApplyRefused(
            f"Cannot hash vanilla {vanilla_pathc} for texture mods")
    try:
        pathc = read_pathc(vanilla_pathc)
    except Exception as e:
        raise RuntimeApplyRefused(
            f"Cannot parse vanilla {vanilla_pathc} for texture mods: {e}") from e

    words = (pathc.header.unknown0, pathc.header.unknown1)
    if words != (0, 0):
        # CdummRuntime refuses a staged 0.pathc unless these are 0, as in
        # every vanilla meta/0.pathc measured (pathc.rs).
        raise RuntimeApplyRefused(
            f"Unexpected vanilla meta/0.pathc header words 0 and 1 "
            f"{words[0]:#x}, {words[1]:#x} (want 0, 0)")
    record_size = pathc.header.dds_record_size
    if record_size != 148:
        raise RuntimeApplyRefused(
            f"Unexpected vanilla meta/0.pathc dds_record_size={record_size} (want 148)")

    for ent in dds_entries:
        try:
            rec = create_dds_record_from_bytes(ent.body, record_size, ent.game_path)
        except ValueError as e:
            raise RuntimeApplyRefused(
                f"Texture {ent.game_path} refused: {e}") from e
        try:
            dds_idx = pathc.dds_records.index(rec)
        except ValueError:
            if len(pathc.dds_records) >= 0xFFFF:
                raise RuntimeApplyRefused(
                    "Cannot stage 0.pathc: DDS template table reached the "
                    "65,535-entry 16-bit index limit") from None
            pathc.dds_records.append(rec)
            dds_idx = len(pathc.dds_records) - 1

        # runtime_plain_dds left [0x20:0x30] holding exactly this: (0, 0, 0, 0)
        # for every plain texture, selecting the engine's standard
        # uncompressed DDS path (0x3d6c94e), or a PA payload's own sizes.
        # Reading it from the body keeps record and header equal.
        m = _extract_dds_reserved_m(ent.body)
        try:
            update_entry(pathc, "/" + ent.game_path, dds_idx, m)
        except ValueError as e:
            raise RuntimeApplyRefused(
                f"Cannot update staged 0.pathc for {ent.game_path}: {e}") from e

    out_bytes = serialize_pathc(pathc)
    return out_bytes, _sha256_bytes(out_bytes), vanilla_sha


# ── ASI loader + CdummRuntime.asi deployment ─────────────────────────


def _find_bundled_loader() -> Path | None:
    if getattr(sys, "frozen", False):
        p = Path(sys._MEIPASS) / "asi_loader" / LOADER_FILENAME
        return p if p.is_file() else None
    repo_root = Path(__file__).resolve().parents[3]
    p = repo_root / "asi_loader" / LOADER_FILENAME
    return p if p.is_file() else None


def _find_bundled_runtime_plugin(*, macos: bool = False) -> Path | None:
    fname = MACOS_PLUGIN_FILENAME if macos else PLUGIN_FILENAME
    if getattr(sys, "frozen", False):
        rels = (
            (Path("runtime") / fname, Path(fname))
            if macos
            else (Path("runtime") / fname, Path("asi_loader") / fname, Path(fname))
        )
        for rel in rels:
            p = Path(sys._MEIPASS) / rel
            if p.is_file():
                return p
        return None
    repo_root = Path(__file__).resolve().parents[3]
    cands = [
        repo_root / "runtime" / "cdumm_runtime" / "dist" / fname,
        repo_root / "runtime" / fname,
    ]
    if macos:
        cands.append(
            repo_root / "runtime" / "cdumm_runtime" / "target" / "release"
            / "libcdumm_runtime.dylib"
        )
    for cand in cands:
        if cand.is_file():
            return cand
    return None


LOADER_MARKER_NAME = "loader-installed-by-cdumm.txt"


def _record_loader_installed(game_dir: Path, loader: Path) -> None:
    """Note that CDUMM installed ``loader`` (with its sha256), so "Remove
    runtime plugin" can take it out again only if it is still CDUMM's."""
    sha = _sha256_file(loader)
    if sha is None or runtime_dir(game_dir).is_symlink():
        return
    try:
        _write_durable(runtime_dir(game_dir) / LOADER_MARKER_NAME,
                       f"{loader.name}\t{sha}\n".encode())
    except (OSError, RuntimeApplyRefused) as e:
        logger.debug("runtime_apply: loader marker not written: %s", e)


REMOVE_PLUGIN_ACTIVE_MESSAGE = (
    "CDUMM still serves mods through the runtime plugin on this game "
    "(bin64/cdumm/ holds its manifest, a staged 0.pathc or served files). "
    "Use Revert first, then remove the runtime plugin."
)

REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON = (
    "Steam's Launch Options for Crimson Desert name it. It only starts the "
    "game (without the plugin now), so it is safe to keep. To remove it "
    "too, delete that line in Steam first (right-click Crimson Desert > "
    "Properties > General > Launch Options), quit Steam (it may only save "
    "the change when it closes), then use Remove again: Steam can't start "
    "the game while the line names a file that isn't there (\"OS Error "
    "260\")."
)

REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON = (
    "CDUMM couldn't read Steam's settings (localconfig.vdf) to check whether "
    "Crimson Desert's Launch Options name it. It only starts the game "
    "(without the plugin now), so it is safe to keep. To remove it, make "
    "sure Crimson Desert's Launch Options in Steam don't name it "
    "(right-click Crimson Desert > Properties > General > Launch Options), "
    "then delete the file yourself."
)

REMOVE_PLUGIN_LAUNCHER_STEAM_RUNNING_REASON = (
    "Steam is running, and it may only save Launch Options pasted since it "
    "started when it closes, so its saved settings can't show whether they "
    "name it. It only starts the game (without the plugin now), so it is "
    "safe to keep. To remove it too, quit Steam, then use Remove again."
)

REMOVE_PLUGIN_LAUNCHER_FOLDER_REASON = (
    "it is a folder, not the script CDUMM writes, so CDUMM leaves it alone."
)

REMOVE_PLUGIN_OLD_LINE_NOTE = (
    "Steam's Launch Options for Crimson Desert still hold CDUMM's old line "
    f"(DYLD_INSERT_LIBRARIES=...{MACOS_PLUGIN_FILENAME} %command%), which "
    "Steam on macOS can't run, so the game won't start (\"OS Error 260\"). "
    "Delete it (right-click Crimson Desert > Properties > General > Launch "
    "Options)."
)


def plugin_left_installed_message(game_dir: Path) -> str:
    """What a runtime Revert leaves behind, said plainly."""
    if is_macos_game_dir(game_dir):
        where = (f"{MACOS_PLUGIN_FILENAME} stays in packages/cdumm/, with "
                 f"{MACOS_LAUNCHER_FILENAME}, which Steam's Launch Options run")
    else:
        where = f"{PLUGIN_FILENAME} (and the ASI loader) stay in bin64/"
    return (f"Revert complete! The runtime plugin is still installed but "
            f"does nothing without a manifest: {where}. To remove it too, "
            f"use Settings > Game > \"Remove runtime plugin\".")


def remove_runtime_plugin(game_dir: Path) -> dict:
    """Uninstall the runtime plugin binaries, which Revert leaves in place.

    Refuses (:class:`RuntimeApplyRefused`) while any runtime state is on disk
    (:func:`has_runtime_state`). Removes ``CdummRuntime.asi`` (and a disabled
    copy) and ``runtime.log``, and the ASI loader ``winmm.dll`` only when
    CDUMM installed it (its marker names the same sha256 the file still has)
    and no other ``.asi`` plugin is installed in ``bin64``, ``bin64/scripts``
    or ``bin64/plugins``. The marker goes with the loader; it stays while the
    loader is kept only for other plugins, so a later Remove can still take
    CDUMM's loader out. Returns ``{"removed": [...], "kept": [...]}`` with a
    reason for each file kept.

    On macOS it removes ``libCdummRuntime.dylib``: ``launch.sh`` starts the
    game without it. ``launch.sh`` is harmless, and Steam can't start the
    game while its Launch Options name one that isn't there ("OS Error
    260"), so on a Steam install it goes only when Steam's saved settings
    can be trusted to show that no account's line names it: every
    ``localconfig.vdf`` read, none naming it (:func:`_references_launcher`
    errs towards "names it"), and Steam not running (it may only save a
    line pasted since it started when it closes;
    :func:`macos_steam_running`, unknown counts as running). Otherwise it
    is kept, with the reason (naming the account folders whose line names
    it when there is more than one). A ``launch.sh`` that is a folder is
    left alone and listed as kept. The result carries a ``"note"`` when
    Steam's Launch Options still hold CDUMM's old ``DYLD_INSERT_LIBRARIES``
    line, which Mac Steam can't run.
    """
    if has_runtime_state(game_dir):
        raise RuntimeApplyRefused(REMOVE_PLUGIN_ACTIVE_MESSAGE)
    macos = is_macos_game_dir(game_dir)
    steam_mac = False
    lo_state: MacosLaunchOptions | None = None
    if macos:
        lo_state = macos_launch_options_state(game_dir)
        steam_mac = is_macos_steam_game(game_dir)
    rdir = runtime_dir(game_dir)
    removed: list[str] = []
    kept: list[str] = []
    notes: list[str] = []

    def drop(p: Path) -> None:
        if p.is_file() or p.is_symlink():
            try:
                p.unlink()
                removed.append(str(p))
            except OSError as e:
                raise RuntimeApplyRefused(
                    f"Couldn't remove {p}: {e} (is the game running?)") from e

    if macos and lo_state is not None:
        drop(rdir / MACOS_PLUGIN_FILENAME)
        launcher = rdir / MACOS_LAUNCHER_FILENAME
        if launcher.is_dir() and not launcher.is_symlink():
            kept.append(f"{launcher}: {REMOVE_PLUGIN_LAUNCHER_FOLDER_REASON}")
        elif not (launcher.is_file() or launcher.is_symlink()):
            drop(rdir / MACOS_LAUNCHER_LOG_NAME)
        elif lo_state.referencing:
            kept.append(f"{launcher}: {REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"
                        f"{_accounts_note(lo_state, lo_state.referencing)}")
        elif steam_mac and (lo_state.configured is None or lo_state.unreadable):
            kept.append(f"{launcher}: {REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON}")
        elif steam_mac and macos_steam_running() is not False:
            kept.append(f"{launcher}: {REMOVE_PLUGIN_LAUNCHER_STEAM_RUNNING_REASON}")
        else:
            drop(launcher)
            drop(rdir / MACOS_LAUNCHER_LOG_NAME)
        if lo_state.old:
            notes.append(REMOVE_PLUGIN_OLD_LINE_NOTE
                         + _accounts_note(lo_state, lo_state.old))
    else:
        bin64 = Path(game_dir) / "bin64"
        drop(bin64 / PLUGIN_FILENAME)
        drop(bin64 / PLUGIN_DISABLED_FILENAME)
        loader = bin64 / LOADER_FILENAME
        marker = rdir / LOADER_MARKER_NAME
        if loader.is_file():
            recorded = None
            try:
                name, sha = marker.read_text(encoding="utf-8").strip().split("\t")
                recorded = sha if name.lower() == LOADER_FILENAME else None
            except (OSError, ValueError):
                recorded = None
            others = sorted(
                p.name for d in (bin64, bin64 / "scripts", bin64 / "plugins")
                if d.is_dir() for p in d.iterdir()
                if p.is_file() and p.name.lower().endswith((".asi", ".asi.disabled"))
                and p.name.lower() not in (PLUGIN_FILENAME.lower(),
                                           PLUGIN_DISABLED_FILENAME.lower()))
            keep_marker = False
            if recorded is None:
                kept.append(f"{loader}: CDUMM has no record of installing it "
                            f"(you, another tool or an older CDUMM may "
                            f"have)")
            elif _sha256_file(loader) != recorded:
                kept.append(f"{loader}: it changed since CDUMM installed it")
            elif others:
                # Still CDUMM's: keep the record, so a later Remove (once
                # those plugins are gone) can take the loader out.
                keep_marker = True
                kept.append(f"{loader}: other ASI plugins need it "
                            f"({', '.join(others[:5])})")
            else:
                drop(loader)
            if not keep_marker:
                drop(marker)
        else:
            drop(marker)
    drop(rdir / "runtime.log")
    try:
        if rdir.is_dir() and not any(rdir.iterdir()):
            rdir.rmdir()
    except OSError:
        pass
    for line in removed:
        logger.info("Remove runtime plugin: removed %s", line)
    for line in kept:
        logger.info("Remove runtime plugin: kept %s", line)
    result: dict = {"removed": removed, "kept": kept}
    if notes:
        note = "\n\n".join(notes)
        logger.warning("Remove runtime plugin: %s", note)
        result["note"] = note
    return result


def macos_runtime_bundled() -> bool:
    """True when this CDUMM build carries ``libCdummRuntime.dylib``.

    Release builds leave it out unless the repository variable
    ``CDUMM_MACOS_RUNTIME`` is 1 (``scripts/build-macos.sh`` builds it only
    with ``CDUMM_MACOS_RUNTIME=1``; it has run on Apple Silicon from
    tester builds); without it the runtime route is hidden and refused on
    macOS."""
    return _find_bundled_runtime_plugin(macos=True) is not None


def runtime_route_offered(is_macos: bool | None = None) -> bool:
    """True when Settings shows the runtime plugin setting: always on
    Windows, and on macOS only when this build carries the dylib.
    ``is_macos`` defaults to ``cdumm.platform.IS_MACOS``."""
    if is_macos is None:
        from cdumm import platform as _platform
        is_macos = _platform.IS_MACOS
    return (not is_macos) or macos_runtime_bundled()


def signed_index_message() -> str:
    """What to tell the user when Apply or Revert meets a signed 2.04+
    game with neither 2.04+ install setting on. It leads with the setting
    to turn on, unless this build hides that setting (macOS without the
    dylib); then it says the build lacks the plugin instead of pointing
    at a setting the user can't see."""
    from cdumm.archive.papgt_manager import SIGNED_INDEX_MESSAGE
    if runtime_route_offered():
        return SIGNED_INDEX_MESSAGE
    return SIGNED_INDEX_MACOS_NO_PLUGIN_MESSAGE


def macos_runtime_refusal(game_dir: Path) -> str | None:
    """:data:`MACOS_RUNTIME_UNAVAILABLE_MESSAGE` for a native macOS game
    when this build carries no dylib, else None."""
    if is_macos_game_dir(game_dir) and not macos_runtime_bundled():
        return MACOS_RUNTIME_UNAVAILABLE_MESSAGE
    return None


def _note_plugin_identity(actions: dict[str, str], plugin: Path) -> dict[str, str]:
    """Log the sha256 of the plugin binary CDUMM leaves installed, and add
    it to ``actions`` as ``plugin_sha256``, so a run can be tied to a build
    (the plugin logs its own version and git commit in ``runtime.log``)."""
    sha = _sha256_file(plugin)
    actions["plugin_sha256"] = sha or "unreadable"
    try:
        size = plugin.stat().st_size
    except OSError:
        size = -1
    logger.info("Runtime plugin %s (%s): %s, %d bytes, sha256 %s",
                plugin.name, actions.get("plugin", "?"), plugin, size,
                actions["plugin_sha256"])
    return actions


def ensure_runtime_binaries(
    game_dir: Path,
    *,
    auto_install_loader: bool = True,
    loader_src: Path | None = None,
    plugin_src: Path | None = None,
) -> dict[str, str]:
    """Ensure the runtime plugin binaries are installed for ``game_dir``.

    * Windows: Ultimate ASI Loader (``winmm.dll`` or another proxy loader) and
      ``CdummRuntime.asi`` in ``bin64/``.
    * macOS ARM64: ``libCdummRuntime.dylib`` in ``<game_dir>/cdumm/`` (which
      ``launch.sh`` inserts with ``DYLD_INSERT_LIBRARIES``; never touches
      ``CrimsonDesert_Steam.app``). :func:`apply_runtime_entries` writes
      ``launch.sh`` (:func:`install_macos_launcher`).

    Never modifies any game archive or index file. Raises
    :class:`RuntimeApplyRefused` if required binaries are missing and cannot be
    installed.
    """
    if is_macos_game_dir(game_dir):
        rdir = runtime_dir(game_dir)
        rdir.mkdir(parents=True, exist_ok=True)
        dst_plugin = rdir / MACOS_PLUGIN_FILENAME
        src_plugin = plugin_src or _find_bundled_runtime_plugin(macos=True)
        actions: dict[str, str] = {"loader": "dyld"}
        if src_plugin is not None and src_plugin.is_file():
            want_sha = _sha256_file(src_plugin)
            if (want_sha is not None and dst_plugin.is_file()
                    and _sha256_file(dst_plugin) == want_sha):
                actions["plugin"] = "present"
            else:
                try:
                    _copy_durable(src_plugin, dst_plugin)
                    if os.name != "nt":
                        os.chmod(dst_plugin, 0o700)
                except OSError as e:
                    raise RuntimeApplyRefused(
                        f"Failed to install {MACOS_PLUGIN_FILENAME} into "
                        f"{dst_plugin}: {e}") from e
                actions["plugin"] = "installed"
        else:
            # No bundled dylib: this CDUMM build leaves the macOS runtime
            # plugin out (release builds, unless CDUMM_MACOS_RUNTIME is
            # switched on for them), so the
            # route is refused even when an older dylib is still installed.
            raise RuntimeApplyRefused(MACOS_RUNTIME_UNAVAILABLE_MESSAGE)
        return _note_plugin_identity(actions, dst_plugin)

    from cdumm.asi.asi_manager import AsiManager

    bin64 = Path(game_dir) / "bin64"
    bin64.mkdir(parents=True, exist_ok=True)
    mgr = AsiManager(bin64)
    actions: dict[str, str] = {}

    # 1. ASI loader (winmm.dll or user-supplied proxy DLL).
    if mgr.has_loader():
        actions["loader"] = "present"
    else:
        if not auto_install_loader:
            raise RuntimeApplyRefused(
                "No ASI loader (winmm.dll / dinput8.dll / version.dll / "
                "dsound.dll) was found in bin64/, and Settings > \"Manage ASI "
                "loader (winmm.dll)\" is turned off. Install an ASI loader or "
                "turn that setting back on before applying through the "
                "runtime plugin.")
        src_loader = loader_src or _find_bundled_loader()
        if src_loader is None or not src_loader.is_file():
            raise RuntimeApplyRefused(
                "Bundled Ultimate ASI Loader (asi_loader/winmm.dll) could not "
                "be found, and no ASI loader is installed in bin64/.")
        try:
            _copy_durable(src_loader, bin64 / LOADER_FILENAME)
        except OSError as e:
            raise RuntimeApplyRefused(
                f"Failed to install ASI loader into {bin64 / LOADER_FILENAME}: {e}") from e
        actions["loader"] = "installed"
        _record_loader_installed(game_dir, bin64 / LOADER_FILENAME)

    # 2. CdummRuntime.asi (re-enable if disabled, install/update if bundled).
    dst_plugin = bin64 / PLUGIN_FILENAME
    disabled_plugin = bin64 / PLUGIN_DISABLED_FILENAME
    src_plugin = plugin_src or _find_bundled_runtime_plugin()

    if src_plugin is not None and src_plugin.is_file():
        want_sha = _sha256_file(src_plugin)
        if disabled_plugin.exists():
            try:
                disabled_plugin.unlink()
            except OSError as e:
                raise RuntimeApplyRefused(
                    f"Cannot remove disabled plugin {disabled_plugin}: {e}") from e
        if (want_sha is not None and dst_plugin.is_file()
                and _sha256_file(dst_plugin) == want_sha):
            actions["plugin"] = "present"
        else:
            try:
                _copy_durable(src_plugin, dst_plugin)
            except OSError as e:
                raise RuntimeApplyRefused(
                    f"Failed to install {PLUGIN_FILENAME} into {dst_plugin}: {e}") from e
            actions["plugin"] = "installed"
    else:
        if disabled_plugin.is_file() and not dst_plugin.is_file():
            for p in mgr.scan():
                if p.name.lower() == Path(PLUGIN_FILENAME).stem.lower() and not p.enabled:
                    mgr.enable(p)
                    actions["plugin"] = "enabled"
                    break
        if dst_plugin.is_file():
            actions.setdefault("plugin", "present")
        else:
            raise RuntimeApplyRefused(
                f"{PLUGIN_FILENAME} is not installed in {bin64} and no "
                f"bundled copy was found. Build runtime/cdumm_runtime with "
                f"build-asi.ps1 or place {PLUGIN_FILENAME} in bin64/.")

    return _note_plugin_identity(actions, dst_plugin)


# ── atomic Apply & Revert ────────────────────────────────────────────


def _prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        if dp == root:
            continue
        try:
            if not any(dp.iterdir()):
                dp.rmdir()
        except OSError:
            pass


def apply_runtime_entries(
    game_dir: Path,
    entries: list[PlannedRuntimeEntry],
    *,
    auto_install_loader: bool = True,
    loader_src: Path | None = None,
    plugin_src: Path | None = None,
    progress: Callable[[int, str], None] | None = None,
) -> dict:
    """Stage ``entries`` (and optional ``0.pathc``) into
    ``bin64/cdumm/`` and rename ``manifest.tsv`` into place last.

    When ``entries`` is empty, reverts any existing runtime manifest cleanly.

    On macOS it also writes ``launch.sh`` (:func:`install_macos_launcher`),
    which Steam's Launch Options run, and returns that line as
    ``macos_launch_options``. With no entries it only rewrites a
    ``launch.sh`` already there (never creating one), so a later CDUMM
    fixes the copy an older one wrote.
    """
    if not entries:
        rev = revert_runtime_install(game_dir)
        if (is_macos_game_dir(game_dir)
                and macos_launcher_path(game_dir).is_file()):
            try:
                install_macos_launcher(game_dir)
            except RuntimeApplyRefused as e:
                logger.warning("runtime_apply: %s not refreshed: %s",
                               MACOS_LAUNCHER_FILENAME, e)
        return {
            "written": 0,
            "dds": 0,
            "pathc": False,
            "reverted_previous": not rev.get("nothing", True),
        }

    # Validate everything BEFORE touching bin64/.
    if progress:
        progress(65, "Reading game build ID for runtime manifest...")
    build = read_game_build_id(game_dir)
    why = unsupported_build_message(build)
    if why is not None:
        raise RuntimeApplyRefused(why)

    dds_entries = [e for e in entries if e.is_dds]
    pathc_bytes: bytes | None = None
    pathc_sha: str | None = None
    pathc_vanilla_sha: str | None = None
    if dds_entries:
        if progress:
            progress(72, f"Building staged 0.pathc for {len(dds_entries)} texture(s)...")
        pathc_bytes, pathc_sha, pathc_vanilla_sha = build_staged_pathc(game_dir, dds_entries)

    macos = is_macos_game_dir(game_dir)
    stage_label = "packages/cdumm" if macos else "bin64/cdumm"
    launch_line: str | None = None
    if macos:
        # Steam's Launch Options must be able to name launch.sh, the script
        # must be able to name the game, launch.sh must be writable, and
        # dyld must be able to take the plugin's path, before anything is
        # written.
        launch_line = macos_steam_launch_options(game_dir)
        macos_launcher_game_rel(game_dir)
        why = (macos_launcher_write_refusal(game_dir)
               or macos_launcher_plugin_path_refusal(game_dir))
        if why is not None:
            raise RuntimeApplyRefused(why)

    if progress:
        if macos:
            progress(78, f"Ensuring {MACOS_PLUGIN_FILENAME} in {stage_label}/...")
        else:
            progress(78, "Ensuring ASI loader and CdummRuntime.asi in bin64/...")
    binaries = ensure_runtime_binaries(
        game_dir,
        auto_install_loader=auto_install_loader,
        loader_src=loader_src,
        plugin_src=plugin_src,
    )

    rdir = runtime_dir(game_dir)
    if rdir.is_symlink():
        raise RuntimeApplyRefused(
            f"Refusing to stage runtime files: {rdir} is a symlink")
    launcher_action: str | None = None
    if macos:
        launcher_action = install_macos_launcher(game_dir)
        logger.info("macOS launcher %s: %s", launcher_action,
                    macos_launcher_path(game_dir))
    froot = files_dir(game_dir)
    if froot.is_symlink():
        raise RuntimeApplyRefused(
            f"Refusing to stage runtime files: {froot} is a symlink")
    froot.mkdir(parents=True, exist_ok=True)
    froot_resolved = froot.resolve()

    # Write every served file atomically (temp -> fsync -> replace).
    manifest_lines = [
        format_manifest_header(
            build,
            pathc_rel=STAGED_PATHC_NAME if pathc_bytes is not None else None,
            pathc_sha256=pathc_sha,
            pathc_vanilla_sha256=pathc_vanilla_sha,
        )
    ]
    keep_files: set[Path] = set()
    total = len(entries)
    for i, ent in enumerate(entries):
        if progress:
            pct = 80 + int((i / max(total, 1)) * 12)
            progress(pct, f"Staging {ent.game_path}...")
        rel_os = ent.game_path.replace("/", os.sep)
        dst = froot / rel_os
        if dst.is_symlink() or not dst.resolve().is_relative_to(froot_resolved):
            raise RuntimeApplyRefused(
                f"Refusing to stage {ent.game_path}: target path escapes {froot}")
        sha = _sha256_bytes(ent.body)
        if not (dst.is_file() and dst.stat().st_size == ent.size
                and _sha256_file(dst) == sha):
            _write_durable(dst, ent.body)
        keep_files.add(dst.resolve())
        manifest_lines.append(f"{ent.game_path}\t{ent.game_path}\t{ent.size}\t{sha}")

    # Write staged 0.pathc atomically BEFORE manifest.tsv when textures exist.
    p_pathc = staged_pathc_path(game_dir)
    if p_pathc.is_symlink():
        raise RuntimeApplyRefused(
            f"Refusing to write staged 0.pathc: {p_pathc} is a symlink")
    if pathc_bytes is not None:
        if progress:
            progress(94, f"Writing staged {stage_label}/0.pathc...")
        _write_durable(p_pathc, pathc_bytes)

    # LAST write/rename: commit manifest.tsv. The served files above were
    # replaced in place, so a failure before this line leaves the previous
    # manifest.tsv naming files whose bytes may have changed; the plugin
    # drops those lines on its sha256 check, and post_apply_issues reports
    # them (see the module docstring).
    mpath = manifest_path(game_dir)
    if mpath.is_symlink():
        raise RuntimeApplyRefused(
            f"Refusing to write manifest.tsv: {mpath} is a symlink")
    if progress:
        progress(97, f"Committing {stage_label}/manifest.tsv...")
    manifest_bytes = ("\n".join(manifest_lines) + "\n").encode("utf-8")
    _write_durable(mpath, manifest_bytes)

    # Post-commit cleanup: remove obsolete files/0.pathc from earlier applies.
    if pathc_bytes is None:
        for p in (p_pathc, p_pathc.with_name(p_pathc.name + ".tmp")):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    removed_stale = 0
    if froot.is_dir():
        for existing in list(froot.rglob("*")):
            if existing.is_symlink() or (
                existing.is_file() and existing.resolve() not in keep_files
            ):
                try:
                    existing.unlink()
                    removed_stale += 1
                except OSError as e:
                    logger.debug("runtime_apply: stale file cleanup %s: %s", existing, e)
        _prune_empty_dirs(froot)

    result = {
        "written": len(entries),
        "dds": len(dds_entries),
        "pathc": pathc_bytes is not None,
        "removed_stale": removed_stale,
        "binaries": binaries,
    }
    if macos:
        result["macos_launch_options"] = launch_line
        result["macos_launcher"] = launcher_action
    return result


def revert_runtime_install(
    game_dir: Path,
    *,
    progress: Callable[[int, str], None] | None = None,
) -> dict:
    """Revert a runtime plugin install cleanly.

    Order is strict:
    1. Delete ``bin64/cdumm/manifest.tsv`` first (so ``CdummRuntime.asi`` is
       immediately an inert no-op).
    2. Delete staged ``bin64/cdumm/0.pathc`` (and any ``.tmp``).
    3. Delete ``bin64/cdumm/files/``.
    4. Leave ``bin64/CdummRuntime.asi`` and ``bin64/winmm.dll`` installed (inert
       without a manifest), and say so; :func:`remove_runtime_plugin`
       uninstalls them. On macOS ``libCdummRuntime.dylib`` and ``launch.sh``
       stay too: Steam's Launch Options may run ``launch.sh``, and Steam
       can't start the game while they name a file that isn't there.
    """
    mpath = manifest_path(game_dir)
    ppath = staged_pathc_path(game_dir)
    froot = files_dir(game_dir)

    existed = mpath.exists() or ppath.exists() or froot.exists()
    if not existed:
        if progress:
            progress(100, "Nothing to revert; no runtime plugin manifest is installed.")
        return {"nothing": True, "removed_files": 0}

    stage_label = "packages/cdumm" if is_macos_game_dir(game_dir) else "bin64/cdumm"
    if progress:
        progress(20, f"Removing {stage_label}/manifest.tsv...")
    for p in (mpath, mpath.with_name(mpath.name + ".tmp")):
        if p.exists() or p.is_symlink():
            p.unlink()

    if progress:
        progress(50, f"Removing staged {stage_label}/0.pathc...")
    for p in (ppath, ppath.with_name(ppath.name + ".tmp")):
        if p.exists() or p.is_symlink():
            p.unlink()

    removed_files = 0
    if froot.is_symlink():
        froot.unlink()
    elif froot.exists():
        if progress:
            progress(75, "Removing served files under cdumm/files/...")
        removed_files = sum(1 for x in froot.rglob("*") if x.is_file())
        shutil.rmtree(froot)

    if progress:
        progress(100, plugin_left_installed_message(game_dir))
    return {"nothing": False, "removed_files": removed_files}


# ── verification (post-apply & startup checks) ───────────────────────


def _parse_manifest_header_kv(header_line: str) -> dict[str, str] | None:
    parts = header_line.rstrip("\r\n").split("\t")
    if not parts or parts[0] != MANIFEST_MAGIC:
        return None
    kv: dict[str, str] = {}
    for item in parts[1:]:
        if "=" not in item:
            return None
        k, v = item.split("=", 1)
        if k in kv:
            return None
        kv[k] = v
    return kv


def _stale_plugin_issue(installed: Path, bundled: Path | None) -> str | None:
    """Why ``installed`` isn't the plugin this CDUMM ships, or None.

    A CDUMM update can ship a new plugin (for a new game build, say).
    :func:`ensure_runtime_binaries` installs it on a full Apply, so this
    keeps Apply's "already up to date" path from skipping that. A CDUMM
    build that ships no plugin (one run from source without a built copy)
    has nothing to compare against."""
    if bundled is None or not bundled.is_file():
        return None
    want = _sha256_file(bundled)
    if want is None or _sha256_file(installed) == want:
        return None
    return (f"{installed} isn't the {installed.name} this CDUMM ships "
            f"(an older CDUMM's, or replaced); re-apply mods")


def post_apply_issues(game_dir: Path) -> list[tuple[str, str]]:
    """Verify a runtime-plugin install under ``bin64/cdumm/``.

    Returns ``[]`` when healthy or when no runtime manifest is present.
    Never flags served files under ``bin64/cdumm/`` as game corruption, and
    never tries to parse a signed 2.04+ ``meta/0.papgt``.
    """
    mpath = manifest_path(game_dir)
    if not mpath.is_file():
        return []

    issues: list[tuple[str, str]] = []
    if is_macos_game_dir(game_dir):
        dylib = runtime_dir(game_dir) / MACOS_PLUGIN_FILENAME
        if not dylib.is_file():
            issues.append((
                "Runtime plugin",
                f"{MACOS_PLUGIN_FILENAME} is missing from {runtime_dir(game_dir)}",
            ))
        else:
            stale = _stale_plugin_issue(dylib, _find_bundled_runtime_plugin(macos=True))
            if stale:
                issues.append(("Runtime plugin", stale))
        launcher = macos_launcher_path(game_dir)
        if not launcher.is_file():
            issues.append((
                "Runtime plugin",
                (f"{MACOS_LAUNCHER_FILENAME} is missing from "
                 f"{runtime_dir(game_dir)}: Steam's Launch Options can't "
                 f"start the game with the plugin; re-apply mods"),
            ))
        else:
            # An older CDUMM's (or an edited) launch.sh: Apply rewrites it,
            # and this keeps Apply's "already up to date" path from
            # skipping that.
            try:
                want = macos_launcher_script(
                    macos_launcher_game_rel(game_dir)).encode("utf-8")
            except RuntimeApplyRefused:
                want = None  # no game binary: read_game_build_id says so
            if want is not None and not _launcher_current(launcher, want):
                issues.append((
                    "Runtime plugin",
                    (f"{launcher} isn't the {MACOS_LAUNCHER_FILENAME} this "
                     f"CDUMM writes (an older CDUMM's, edited, or not "
                     f"executable); re-apply mods"),
                ))
    else:
        from cdumm.asi.asi_manager import AsiManager
        bin64 = Path(game_dir) / "bin64"
        mgr = AsiManager(bin64)
        if not mgr.has_loader():
            issues.append((
                "Runtime plugin",
                "No ASI loader (winmm.dll) in bin64/ — CdummRuntime.asi will not load",
            ))
        if not (bin64 / PLUGIN_FILENAME).is_file():
            issues.append((
                "Runtime plugin",
                f"{PLUGIN_FILENAME} is missing from bin64/",
            ))
        else:
            stale = _stale_plugin_issue(bin64 / PLUGIN_FILENAME,
                                        _find_bundled_runtime_plugin())
            if stale:
                issues.append(("Runtime plugin", stale))

    try:
        raw = mpath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        issues.append(("Runtime plugin", f"Cannot read manifest.tsv: {e}"))
        return issues

    lines = raw.splitlines()
    if not lines:
        issues.append(("Runtime plugin", "manifest.tsv is empty"))
        return issues

    kv = _parse_manifest_header_kv(lines[0].lstrip("\ufeff"))
    if kv is None:
        issues.append(("Runtime plugin", "manifest.tsv header is malformed"))
        return issues

    try:
        build = read_game_build_id(game_dir)
        unsupported = unsupported_build_message(build)
        if build.macho_uuid_hex is not None:
            build_ok = (
                kv.get("exe_size") == str(build.exe_size)
                and (kv.get("macho_uuid") or "").lower() == build.macho_uuid_hex.lower()
                and (kv.get("paver") or "").lower() == build.paver_hex.lower()
            )
        else:
            build_ok = (
                kv.get("exe_size") == str(build.exe_size)
                and (kv.get("pe_timestamp") or "").lower() == f"0x{build.pe_timestamp:08x}"
                and (kv.get("size_of_image") or "").lower() == f"0x{build.size_of_image:x}"
                and (kv.get("paver") or "").lower() == build.paver_hex.lower()
            )
        if unsupported is not None:
            # Re-applying can't help: the plugin refuses this build at
            # launch, and Apply refuses it too.
            issues.append(("Runtime plugin", unsupported))
        elif not build_ok:
            issues.append((
                "Runtime plugin",
                "manifest.tsv was written for a different game build; re-apply mods",
            ))
    except RuntimeApplyRefused as e:
        issues.append(("Runtime plugin", str(e)))

    if "pathc" in kv:
        rroot = runtime_dir(game_dir).resolve()
        pathc_rel_os = kv["pathc"].replace("\\", "/").replace("/", os.sep)
        pfile = runtime_dir(game_dir) / pathc_rel_os
        if pfile.is_symlink() or not pfile.resolve().is_relative_to(rroot):
            issues.append((
                "Runtime plugin",
                f"Staged pathc path escapes runtime dir: {kv['pathc']}",
            ))
        elif not pfile.is_file():
            issues.append(("Runtime plugin", f"Staged pathc missing: {kv['pathc']}"))
        elif "pathc_sha256" not in kv:
            issues.append(("Runtime plugin", "manifest.tsv has pathc without pathc_sha256"))
        else:
            got = _sha256_file(pfile)
            if got != kv["pathc_sha256"].lower():
                issues.append(("Runtime plugin", f"Staged pathc sha256 mismatch: {kv['pathc']}"))
        if "pathc_vanilla_sha256" not in kv:
            issues.append(("Runtime plugin", "manifest.tsv has pathc without pathc_vanilla_sha256"))
        else:
            vfile = Path(game_dir) / "meta" / "0.pathc"
            got_v = _sha256_file(vfile)
            if got_v != kv["pathc_vanilla_sha256"].lower():
                issues.append((
                    "Runtime plugin",
                    "Vanilla meta/0.pathc changed since staged 0.pathc was built; re-apply mods",
                ))

    froot = files_dir(game_dir)
    froot_resolved = froot.resolve()
    for lineno, line in enumerate(lines[1:], start=2):
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 4:
            issues.append(("Runtime plugin", f"manifest.tsv line {lineno}: malformed"))
            continue
        game_path, rel_path, size_str, sha_str = fields
        rel_path_os = rel_path.replace("\\", "/").replace("/", os.sep)
        fp = froot / rel_path_os
        if fp.is_symlink() or not fp.resolve().is_relative_to(froot_resolved):
            issues.append(("Runtime plugin", f"Served file path escapes files dir for {game_path}"))
            continue
        if not fp.is_file():
            issues.append(("Runtime plugin", f"Missing served file for {game_path}"))
            continue
        try:
            actual_sz = fp.stat().st_size
        except OSError:
            issues.append(("Runtime plugin", f"Cannot stat served file for {game_path}"))
            continue
        if str(actual_sz) != size_str:
            issues.append((
                "Runtime plugin",
                f"Size mismatch for {game_path}: disk={actual_sz}, manifest={size_str}",
            ))
            continue
        if sha_str != "-":
            got = _sha256_file(fp)
            if got != sha_str.lower():
                issues.append((
                    "Runtime plugin",
                    f"SHA-256 mismatch for {game_path}",
                ))

    return issues
