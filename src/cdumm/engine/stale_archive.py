"""Spot a whole-archive or index-only mod made for another game build.

A mod that ships a modified vanilla archive (``NNNN/I.paz`` with its
``NNNN/0.pamt``) or only a modified index (``NNNN/0.pamt``) carries the
game's files as they were when the author built it. CDUMM installs such
a mod by comparing every entry with the player's copy. When the author's
copy came from an older game build, every file the game has changed
since looks like a change the mod makes, and installing it would put the
old copies back over the game update.

The mod alone can't say which differences are the author's: game
updates change entries in place, with no trace in the index (measured on
the 2.06-2.07.03 indexes: 2.07 -> 2.07.01 rewrote one 0010 entry at the
same offset). What the index does record is which build it was made
from, in three places this module reads:

- the per-archive ``(checksum, size)`` table at the top of ``0.pamt``.
  An archive the mod doesn't ship is the player's own file, so its slot
  must match the player's index. A PAMT-only mod ships no archive at all,
  so every slot must match.
- the file list. A game update adds files; an index without files the
  player's game has was made before they existed.
- ``meta/0.papgt`` and ``meta/0.paver`` when the mod ships them: the
  PAPGT lists each folder's index checksum, so folders the mod doesn't
  touch must match the player's, and the PAVER names the game version.

Each check returns plain-language reasons; an empty list means no
evidence of another build. No evidence is not proof: an index made one
hotfix back can match on all three counts.
"""
from __future__ import annotations

import logging
import struct
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

# PAPGT folders that may differ without meaning another game build: the
# author's own install can carry one other modded folder.
PAPGT_TOLERATED_MISMATCHES = 1

_SHOWN = 5


class StaleArchiveError(ValueError):
    """A mod's archive or index was made for another game build, so the
    entries that differ from the player's copy can't be told apart from
    files the game has since updated."""


def _show(names: Iterable[str]) -> str:
    names = sorted(names)
    shown = ", ".join(names[:_SHOWN])
    if len(names) > _SHOWN:
        shown += f" and {len(names) - _SHOWN} more"
    return shown


def pamt_paz_table(pamt_bytes: bytes) -> list[tuple[int, int]]:
    """The index's per-archive ``(checksum, size)`` slots, in archive order."""
    if len(pamt_bytes) < 16:
        raise ValueError(f"PAMT too short ({len(pamt_bytes)} bytes)")
    count = struct.unpack_from("<I", pamt_bytes, 4)[0]
    if count > 4096:
        raise ValueError(f"implausible archive count {count}")
    needed = 16 + (count * 12 - 4 if count else 0)
    if len(pamt_bytes) < needed:
        raise ValueError(
            f"PAMT truncated: need {needed} bytes for {count} archive slots, "
            f"have {len(pamt_bytes)}")
    out = []
    off = 16
    for i in range(count):
        out.append(struct.unpack_from("<II", pamt_bytes, off))
        off += 8
        if i < count - 1:
            off += 4
    return out


# A mod's own pack put in a folder with a game folder's number lists few of
# that folder's files; a copy of the folder lists nearly all of them, also
# one made some game updates ago (98% from 2.06 to 2.07.02).
_PACK_MAX_SHARE = 0.5


def is_own_pack(
    mod_pamt: bytes,
    shipped_paz: Iterable[int],
    mod_paths: Iterable[str],
    vanilla_paths: Iterable[str],
) -> bool:
    """Whether an index lists a pack of the mod's own files rather than a
    copy of the game folder whose number it has.

    Such a pack ships every archive its index names and lists only a small
    part of the game folder's files. It isn't made from the game's index,
    so that index can't tell which build it is for, and a file it doesn't
    list stays the game's.
    """
    try:
        slots = len(pamt_paz_table(mod_pamt))
    except ValueError:
        return False
    if not slots or not set(shipped_paz).issuperset(range(slots)):
        return False
    game = set(vanilla_paths)
    return len(game & set(mod_paths)) < _PACK_MAX_SHARE * len(game)


def index_build_reasons(
    dir_name: str,
    mod_pamt: bytes,
    vanilla_pamt: bytes,
    *,
    shipped_paz: Iterable[int],
    mod_paths: Iterable[str] | None = None,
    vanilla_paths: Iterable[str] | None = None,
    shipped_sizes: dict[int, int] | None = None,
) -> list[str]:
    """Reasons ``mod_pamt`` was made for another build than ``vanilla_pamt``.

    ``shipped_paz`` are the archive numbers in ``dir_name`` the mod ships
    its own copy of; every other slot in its index points at the player's
    archive and must match it. ``mod_paths`` and ``vanilla_paths`` are the
    files each index lists (any one path form, the same for both); pass
    them to check for files the game has that the mod's index lacks.

    ``shipped_sizes`` maps a shipped archive number to the size of the
    mod's copy. A slot whose size isn't that size was left as it was in
    the author's index, so it records the archive the author started
    from: when that isn't the player's archive, the copy was made from
    another build (archive_slot_evidence).

    A pack of the mod's own files (is_own_pack) has none.
    """
    reasons: list[str] = []
    shipped = set(shipped_paz)
    if mod_paths is not None and vanilla_paths is not None:
        mod_paths, vanilla_paths = set(mod_paths), set(vanilla_paths)
        if is_own_pack(mod_pamt, shipped, mod_paths, vanilla_paths):
            return []
    try:
        mod_table = pamt_paz_table(mod_pamt)
        van_table = pamt_paz_table(vanilla_pamt)
    except (ValueError, struct.error) as e:
        return [f"its archive index can't be read ({e})"]

    # Fewer slots than the game: made before the game added archives. More:
    # fine only when the mod ships every archive it adds.
    if len(mod_table) < len(van_table) or not shipped.issuperset(
            range(len(van_table), len(mod_table))):
        reasons.append(
            f"its index lists {len(mod_table)} archive file(s) in {dir_name}, "
            f"where your game has {len(van_table)}")
    differing = [
        f"{dir_name}/{i}.paz" for i, slot in enumerate(mod_table)
        if i not in shipped and i < len(van_table) and slot != van_table[i]
    ]
    if differing:
        reasons.append(
            f"its index records other versions of {_show(differing)} than "
            f"your game has, and the mod doesn't include "
            f"{'that file' if len(differing) == 1 else 'those files'}")
    if shipped_sizes:
        started_from = [
            f"{dir_name}/{i}.paz" for i, size in sorted(shipped_sizes.items())
            if i < len(mod_table) and i < len(van_table)
            and archive_slot_evidence(mod_table[i], van_table[i], size)
            == "other"
        ]
        if started_from:
            reasons.append(
                f"its index still records the version of "
                f"{_show(started_from)} its author started from, and that "
                f"isn't the one your game has")

    if mod_paths is not None and vanilla_paths is not None:
        missing = vanilla_paths - mod_paths
        if missing:
            reasons.append(
                f"its index lacks {len(missing)} file(s) your game has in "
                f"{dir_name} ({_show(missing)}): a game update added "
                f"{'it' if len(missing) == 1 else 'them'} after the mod "
                f"was made, or the mod removes "
                f"{'it' if len(missing) == 1 else 'them'}, which CDUMM "
                f"can't install")
    return reasons


def archive_slot_evidence(
    mod_slot: tuple[int, int], game_slot: tuple[int, int], mod_size: int,
) -> str:
    """What a shipped archive's slot in the mod's index says about the
    build its author started from.

    The slot is ``(checksum, size)`` of the archive (measured on 2.07.03:
    the size is the archive's file size). Returns:

    - ``"same"``: the slot is the player's own. The author's index came
      from the player's build and the archive was this build's, so no
      file in it can be an old copy.
    - ``"other"``: the slot's size isn't the size of the mod's archive, so
      the tool left the slot as the author's game had it, and that is
      another archive than the player's: made from another build.
    - ``"unknown"``: the tool rewrote the slot for its own archive (or
      left it zero); it says nothing about the author's build.
    """
    if not mod_slot[0]:
        return "unknown"  # no checksum recorded: a tool's placeholder
    if tuple(mod_slot) == tuple(game_slot):
        return "same"
    if mod_slot[1] and mod_slot[1] != mod_size:
        return "other"
    return "unknown"


def papgt_build_reasons(
    mod_papgt: Path, game_papgt: Path, touched_dirs: Iterable[str],
) -> list[str]:
    """Reasons the mod's ``meta/0.papgt`` comes from another game build.

    The PAPGT records each folder's index checksum. A folder the mod
    doesn't ship holds the player's own index, so its checksum should
    match the player's PAPGT. ``PAPGT_TOLERATED_MISMATCHES`` folders may
    differ (one more modded folder in the author's install); more than
    that means another build. Game folders 0000-0035 only: 0036+ are
    language packs and other mods' folders, which vary per install.
    """
    from cdumm.archive.papgt_manager import read_papgt_entries

    mod_entries = read_papgt_entries(mod_papgt)
    game_entries = read_papgt_entries(game_papgt)
    if not mod_entries or not game_entries:
        return []
    game_hash = {name: h for name, _f, h in game_entries}
    touched = set(touched_dirs)
    differing = [
        name for name, _f, h in mod_entries
        if name.isdigit() and int(name) < 36 and name not in touched
        and name in game_hash and game_hash[name] != h
    ]
    if len(differing) <= PAPGT_TOLERATED_MISMATCHES:
        return []
    return [(
        f"its meta/0.papgt records other versions of {len(differing)} "
        f"archive folders it doesn't change ({_show(differing)}) than your "
        f"game has")]


def paver_build_reasons(mod_paver: Path, game_paver: Path) -> list[str]:
    """Reasons the mod's ``meta/0.paver`` names another game version."""
    from cdumm.engine.runtime_apply import paver_version
    try:
        mod_raw = mod_paver.read_bytes()
        game_raw = game_paver.read_bytes()
    except OSError:
        return []
    mod_v = paver_version(mod_raw.hex())
    game_v = paver_version(game_raw.hex())
    if mod_v is None or game_v is None or mod_v == game_v:
        return []
    return [(
        f"its meta/0.paver is from game {'.'.join(map(str, mod_v))}; yours "
        f"is {'.'.join(map(str, game_v))}")]


def stale_message(file_path: str, reasons: list[str]) -> str:
    """One refusal line for ``file_path`` (an archive or index)."""
    return (
        f"{file_path}: this mod's copy was made for another game version, "
        f"or for the game on the other platform (Windows or Mac) "
        f"({'; '.join(reasons)}). Files the game has updated since would "
        f"be put back to their old versions, and CDUMM can't tell them "
        f"apart from the mod's own changes. Get a version of the mod made "
        f"for your game version, or ask its author to update it")
