"""What a mod removed while still applied left in the game files.

ModManager.remove_mod deletes the mods row, and ON DELETE CASCADE takes the
mod's mod_deltas rows with it. Apply reverts only paths that disabled mods'
rows name, and Revert only paths that some row names, so an applied mod's
changes used to stay: its standalone 0036+ folder stayed mounted and its
in-place bytes stayed modified.

remove_mod now copies the mod's game-file footprint here (no foreign key) in
the same transaction as its DELETE. A re-import that replaces an applied
mod's rows does the same for the paths its new version drops. ApplyWorker
and RevertWorker undo these rows like a disabled mod's rows and, after a
committed run, delete the ones they are done with: Apply keeps a new file it
couldn't delete and an entry edit it held (ApplyWorker._pending_rows_held),
Revert keeps whatever it didn't delete, restore or find vanilla. A completed
rescan empties the table. On a signed (2.04+) game nothing else reads it:
the in-place route undoes its own writes from its journal.

No Qt imports: remove_mod and the importer also run in the import worker
and the CLI.
"""
from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

# One row per (file_path, is_new, has-entry): the consumers only read
# whether entry_path is set. Not recorded:
# - meta/0.papgt: every Apply rebuilds it and Revert restores it;
# - kind != '' rows (XML/CSS/HTML patches): their file_path is a path
#   inside an archive, applied to a fresh extract at every Apply;
# - paths that aren't NNNN/... or meta/...: OG XML rows store the PAZ's
#   OS path, and staging refuses a path outside the game folder;
# - delta_path '' stubs: JSON and Format 3 rows that never write a game
#   file themselves (their changes go through the overlay).
_FOOTPRINT = (
    "SELECT file_path, is_new, MIN(entry_path) FROM mod_deltas "
    "WHERE mod_id = ? AND kind = '' AND delta_path != '' "
    "AND file_path != 'meta/0.papgt' "
    "AND (file_path GLOB '[0-9][0-9][0-9][0-9]/*' OR file_path GLOB 'meta/*') "
    "GROUP BY file_path, is_new, entry_path IS NULL")
_RECORD = (
    "INSERT INTO pending_reverts (mod_id, mod_name, file_path, is_new, entry_path) "
    "SELECT ?, ?, " + _FOOTPRINT.removeprefix("SELECT "))


def _applied_paz_mod_name(conn, mod_id: int) -> str | None:
    """The mod's name while mods.applied is 1 for a 'paz' mod, else None:
    applied is what the last successful Apply left enabled, so a mod that
    was never applied, or was reverted since, has nothing in the game to
    undo."""
    row = conn.execute(
        "SELECT name, COALESCE(applied, 0), mod_type FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    if row is None or row[1] != 1 or row[2] != "paz":
        return None
    return row[0]


def record_pending_reverts(conn: sqlite3.Connection, mod_id: int) -> int:
    """Copy mod_id's game-file footprint into pending_reverts.

    Only while the mod is applied (_applied_paz_mod_name). Does not
    commit: the caller commits it together with its DELETE FROM mods.
    Returns the number of rows written."""
    name = _applied_paz_mod_name(conn, mod_id)
    if name is None:
        return 0
    return max(conn.execute(_RECORD, (mod_id, name, mod_id)).rowcount, 0)


def record_replaced_paths(conn: sqlite3.Connection, mod_id: int,
                          kept: set[tuple[str, bool]]) -> int:
    """Copy the part of mod_id's footprint its new version drops into
    pending_reverts.

    A re-import replaces the installed version's rows with the new one's
    (import_handler._swap_in_replacement). Whatever only the old version
    changed then has no row left, so Apply and Revert would leave it
    changed. ``kept`` holds the new version's (file_path, has entry_path)
    pairs; every other path of the footprint is recorded. Only while the
    mod is applied, and without committing, like record_pending_reverts.
    Returns the number of rows written."""
    name = _applied_paz_mod_name(conn, mod_id)
    if name is None:
        return 0
    dropped = [(mod_id, name, fp, is_new, entry)
               for fp, is_new, entry in conn.execute(_FOOTPRINT, (mod_id,))
               if (fp, entry is not None) not in kept]
    conn.executemany(
        "INSERT INTO pending_reverts (mod_id, mod_name, file_path, is_new, "
        "entry_path) VALUES (?, ?, ?, ?, ?)", dropped)
    return len(dropped)


def pending_revert_rows(conn) -> list[tuple[int, str, int, str | None]]:
    """[(id, file_path, is_new, entry_path)], oldest first.

    is_new reads 0 for a path the vanilla snapshot lists, so the record
    never deletes a vanilla file (say a Steam voice pack in a slot a
    removed mod once used); such a path is restored instead. [] when the
    table can't be read: nothing is pending."""
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT p.id, p.file_path, "
            "CASE WHEN p.is_new = 1 AND s.file_path IS NULL THEN 1 ELSE 0 END, "
            "p.entry_path FROM pending_reverts p "
            "LEFT JOIN snapshots s ON s.file_path = p.file_path ORDER BY p.id")]
    except sqlite3.OperationalError as e:
        logger.debug("pending_reverts unreadable (%s); nothing pending", e)
        return []


def pending_new_pamt_dirs(conn) -> set[str]:
    """Folders whose 0.pamt a removed, still-recorded CDUMM mod added."""
    try:
        return {fp.split("/", 1)[0] for (fp,) in conn.execute(
            "SELECT DISTINCT file_path FROM pending_reverts "
            "WHERE is_new = 1 AND file_path LIKE '____/0.pamt'")}
    except sqlite3.OperationalError as e:
        logger.debug("pending_reverts unreadable (%s)", e)
        return set()


def clear_pending_reverts(conn, ids) -> int:
    """Delete these rows and commit. Rows recorded after the caller read
    its list have other ids, so they stay for the next run."""
    params = [(int(i),) for i in ids]
    if params:
        conn.executemany("DELETE FROM pending_reverts WHERE id = ?", params)
        conn.commit()
    return len(params)


def clear_all_pending_reverts(conn) -> int:
    """Delete every row WITHOUT committing: the rescan commits it together
    with the new snapshot, or rolls both back."""
    return max(conn.execute("DELETE FROM pending_reverts").rowcount, 0)
