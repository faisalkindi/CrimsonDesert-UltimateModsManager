"""Whole data tables that installed mods ship as files.

Since game 2.06 CDUMM serves a data table only when its Format 3 engine
built it. A mod may still ship one whole (a loose ``.staticinfobody``, a
table inside its own archive, a Crimson Browser file), and the installed
mod keeps it as shipped. It never goes to the game like that: Apply takes
it out of the files it serves (:class:`WholeTables`) and hands it to the
Format 3 build as intents against the installed game's table
(``shipped_table_207``), at the mod's own place in the load order, so it
merges with every other mod on the table. One CDUMM can't translate is
left out, with the mod's name and the reason, and the rest of that mod and
every other mod still apply.

That happens on every Apply, not once at import, so it holds for a mod
imported by an older CDUMM and is right again after a game update. The
import runs the same translation as a check (:func:`check_import`): it
says what the table changes, and takes a table that can't be used off the
card at once.
"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from cdumm.archive.table_ext import (
    is_body_path,
    is_header_path,
    is_table_path,
)
from cdumm.engine.apply_progress import short
from cdumm.engine.format3_206 import table_stem

logger = logging.getLogger(__name__)

__all__ = ["Shipped", "Translated", "WholeTables", "check_import",
           "translate_all"]

#: stem -> the game's own (body, header), or None when it has no such table
#: or it can't be read
GameTable = Callable[[str], "tuple[bytes, bytes] | None"]


@dataclass
class Shipped:
    """One data table a mod ships whole."""

    mod_id: int
    mod_name: str
    priority: int
    stem: str
    body: bytes | None = None
    header: bytes | None = None


@dataclass
class Translated:
    """A shipped table as the intents of its mod."""

    mod_id: int
    mod_name: str
    priority: int
    target: str
    intents: list = field(default_factory=list)


def game_tables(game_dir: Path) -> GameTable:
    """The tables of the game in ``game_dir``, each read once."""
    from cdumm.engine.v2_to_format3 import _load_vanilla_table

    @cache
    def table(stem: str) -> tuple[bytes, bytes] | None:
        try:
            return (_load_vanilla_table(Path(game_dir), f"{stem}.pabgb"),
                    _load_vanilla_table(Path(game_dir), f"{stem}.pabgh"))
        except Exception as e:  # noqa: BLE001 - None says so
            logger.debug("game table %s not read: %s", stem, e)
            return None
    return table


def _no_dlc(table: GameTable, stem: str) -> bool:
    """Whether only a DLC has ``stem`` and it can't be read: the player
    hasn't that DLC, or its files are damaged. No fault of the mod."""
    from cdumm.engine import format3_206 as F
    return F.dlc_only(stem) is not None and table(stem) is None


def is_other_game(table: GameTable, stem: str) -> bool:
    """Whether the game's own ``stem`` is a table from before game 2.06,
    which is served as shipped."""
    from cdumm.engine import format3_206 as F
    got = table(stem)
    return got is not None and not F.is_206_header(got[1])


def _first(whys: list[str]) -> str:
    more = len(whys) - 3
    return "; ".join(whys[:3]) + (f"; and {more:,} more" if more > 0 else "")


def read(s: Shipped, table: GameTable, game: str = "", game_dir=None):
    """``s`` translated (``shipped_table_207.ShippedTable``); its ``why``
    says why it can't be."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine.shipped_table_207 import ShippedTable, translate
    out = ShippedTable(s.stem, f"{s.stem}.pabgb")
    if ".dlc_" in s.stem:
        out.why = ("it is a DLC's own copy of a table; CDUMM changes those "
                   "only together with the base table")
        return out
    van = table(s.stem)
    if van is None and F.dlc_only(s.stem):
        from cdumm.engine.runtime_apply import dlc_only_missing
        out.why = dlc_only_missing(game_dir, s.stem)
        return out
    if van is None:
        out.why = f"the game has no {s.stem} table CDUMM can read"
        return out
    if s.body is None:
        if s.header == van[1]:
            out.identical = True
        else:
            out.why = ("the mod ships its header (.staticinfoheader) without "
                       "the table itself (.staticinfobody)")
        return out
    if not F.listed(s.stem):
        out.why = f"CDUMM can't write the {s.stem} table yet"
        return out
    try:
        out = translate(s.stem, *van, s.body, s.header, game=game)
        if out.refused and not out.intents and not out.why:
            out.why = (f"none of its {len(out.refused):,} change(s) can be "
                       f"made: {_first(out.refused)}")
        return out
    except Exception as e:
        logger.exception("whole table %s of %r not translated", s.stem,
                         s.mod_name)
        out.why = f"CDUMM couldn't read it ({e})"
        return out


def translate_all(shipped: Iterable[Shipped], table: GameTable, game_dir,
                  warnings: list[str] | None = None, *, db=None,
                  in_place: bool = False,
                  progress: Callable[[str], None] | None = None
                  ) -> list[Translated]:
    """Every table of ``shipped`` as Format 3 intents; what can't be
    translated is named in ``warnings``. Never raises. ``in_place``: the
    game's archives are edited in place, where a table keeps its size.
    ``progress`` is told of each table before it is read: a large one takes
    long, and the window stops an Apply that says nothing for minutes."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine.format3_handler import (
        _apply_field_aliases,
        _parse_intents_block,
    )
    from cdumm.engine.runtime_apply import runtime_route_offered
    out: list[Translated] = []
    game = F.game_label(game_dir)
    done = []
    for s in shipped:
        if progress is not None:
            progress(f"Reading the {s.stem} table of "
                     f"{short(s.mod_name)}...")
        done.append((s, read(s, table, game, game_dir)))
    left: dict[int, set[str]] = {}
    for s, got in done:
        if got.why or (in_place and got.resizes):
            left.setdefault(s.mod_id, set()).add(s.stem)
    for s, got in done:
        # Each message is written whole: that is how it finds its translation.
        more = bool(got.why) and (
            db is None or holds_more(db, s.mod_id, left[s.mod_id]))
        if got.why and _no_dlc(table, s.stem):
            msg = (f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: {got.why}. The rest of the mod was applied.") \
                if more else (
                   f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: {got.why}. Its card holds nothing else, so nothing "
                   f"was applied for this mod.")
        elif more:
            msg = (f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: {got.why}. The rest of the mod was applied. Ask "
                   f"the mod's author for a version made for {game}.")
        elif got.why:
            msg = (f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: {got.why}. Its card holds nothing else, so nothing "
                   f"was applied for this mod. Ask the mod's author for a "
                   f"version made for {game}.")
        elif s.stem in left.get(s.mod_id, ()) and not runtime_route_offered():
            # This build's Settings don't show the plugin (macOS).
            msg = (f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: it adds, removes or resizes records, and installing "
                   f"mods in place can't change a file's size.")
        elif s.stem in left.get(s.mod_id, ()):
            setting = ('"Install mods through the CDUMM runtime plugin '
                       '(experimental)"')
            msg = (f"Mod '{s.mod_name}': its whole {s.stem} table was left "
                   f"out: it adds, removes or resizes records, and installing "
                   f"mods in place can't change a file's size. To use it, "
                   f"choose {setting} in Settings > Game, then Apply again.")
        elif got.refused:
            msg = (f"Mod '{s.mod_name}': {len(got.refused):,} change(s) in "
                   f"its whole {s.stem} table were left out: {_first(got.refused)}")
        else:
            msg = ""
        if msg:
            logger.warning("%s", msg)
            if warnings is not None:
                warnings.append(msg)
        if s.stem in left.get(s.mod_id, ()) or not got.intents:
            continue
        logger.info("Mod '%s': %s", s.mod_name, got.summary(game))
        intents = _parse_intents_block(
            json.loads(json.dumps(got.intents)), target=got.target)
        _apply_field_aliases(got.target, intents)
        out.append(Translated(s.mod_id, s.mod_name, s.priority, got.target,
                              intents))
    return out


def _half(path: str) -> str:
    return table_stem(path) + (" header" if is_header_path(path) else "")


def _patches_of(json_source: str | None) -> dict[str, list]:
    """The changes a mod's own JSON byte patch makes to data tables, by
    table and half (``formationinfo``, ``formationinfo header``)."""
    out: dict[str, list] = {}
    if not json_source:
        return out
    try:
        doc = json.loads(Path(json_source).read_text(encoding="utf-8-sig"))
        for p in doc["patches"]:
            path = str(p.get("game_file") or "")
            if is_table_path(path):
                out.setdefault(_half(path), []).extend(p.get("changes") or [])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.debug("%s holds no byte patches: %s", json_source, e)
    return out


def _holds(data: bytes, changes: list) -> bool:
    """Whether ``data`` has the bytes one of ``changes`` writes where it
    writes them; also when none of them can be looked up."""
    looked = False
    for c in changes:
        try:
            at, new = c["offset"], bytes.fromhex(c["patched"])
            at = int(at, 0) if isinstance(at, str) else int(at)
        except (KeyError, TypeError, ValueError):
            continue
        if new and data[at:at + len(new)] == new:
            return True
        looked = True
    return not looked


def own_patch_rows(db, mod_id: int) -> set[tuple[str, str]]:
    """The stored tables (path, file) that are only the game's own with
    the mod's JSON byte patch on it. The import of a patch keeps those too,
    and they aren't tables the mod ships: the patch itself is translated
    (``bytepatch_translate``)."""
    from cdumm.engine.delta_engine import load_entry_delta
    con = db.connection
    got = con.execute("SELECT json_source FROM mods WHERE id = ?",
                      (mod_id,)).fetchone()
    patched = _patches_of(got and got[0])
    if not patched:
        return set()
    rows = [(p, f) for p, f in con.execute(
        "SELECT entry_path, delta_path FROM mod_deltas WHERE mod_id = ? "
        "AND delta_path != ''", (mod_id,)) if p and is_table_path(p)]
    halves = [_half(p) for p, _f in rows]
    out = set()
    for (path, stored), half in zip(rows, halves):
        if half not in patched:
            continue
        try:
            data, meta = load_entry_delta(Path(stored))
        except Exception:  # whoever needs it says so
            logger.debug("%s not read", stored, exc_info=True)
            continue
        own = meta.get("byte_patch")
        if own is None:
            # Stored by an older CDUMM, which wrote a table the mod ships
            # over the patch's own copy: two rows, one file.
            head = f"{table_stem(path)} header"
            own = (halves.count(half) == 1
                   and (head not in halves or head in patched)
                   and _holds(data, patched[half]))
        if own:
            out.add((path, stored))
    return out


class WholeTables:
    """The whole tables of one Apply, taken out of what it would serve."""

    def __init__(self, db, table: GameTable) -> None:
        self._table = table
        self._found: dict[tuple[int, str], Shipped] = {}
        self._db = db
        self._patched: dict[int, set[tuple[str, str]]] = {}
        self._mods = {i: (n, p) for i, n, p in db.connection.execute(
            "SELECT id, name, COALESCE(priority, 0) FROM mods "
            "WHERE enabled = 1 ORDER BY priority DESC, id ASC").fetchall()}

    def __bool__(self) -> bool:
        return bool(self._found)

    @property
    def shipped(self) -> list[Shipped]:
        return list(self._found.values())

    def _keep(self, mod_id: int, name: str, priority: int, path: str,
              data: bytes) -> None:
        stem = table_stem(path)
        s = self._found.setdefault(
            (mod_id, stem), Shipped(mod_id, name, priority, stem))
        if is_header_path(path):
            s.header = data
        else:
            s.body = data

    def takes(self, path: str) -> bool:
        """Whether ``path`` is a table that may not be served as shipped."""
        return is_table_path(path) and not is_other_game(
            self._table, table_stem(path))

    def take_rows(self, file_deltas: dict[str, list[dict]],
                  unreadable: Callable[[dict, Exception], None]) -> None:
        """Take the tables installed as files out of ``file_deltas``."""
        from cdumm.engine.delta_engine import load_entry_delta
        for file_path in list(file_deltas):
            keep = []
            for d in file_deltas[file_path]:
                path = d.get("entry_path") or ""
                if not d.get("delta_path") or not self.takes(path):
                    keep.append(d)
                    continue
                mod_id = d["mod_id"]
                name, priority = self._mods.get(
                    mod_id, (d.get("mod_name") or "", 0))
                if mod_id not in self._patched:
                    self._patched[mod_id] = own_patch_rows(self._db, mod_id)
                if (path, d["delta_path"]) in self._patched[mod_id]:
                    continue
                try:
                    data, _meta = load_entry_delta(Path(d["delta_path"]))
                except Exception as e:  # noqa: BLE001 - told to the user
                    unreadable(d, e)
                    continue
                self._keep(mod_id, name, priority, path, data)
            if keep:
                file_deltas[file_path] = keep
            else:
                del file_deltas[file_path]

    def take_entries(self, entries: list[tuple[bytes, dict]]
                     ) -> list[tuple[bytes, dict]]:
        """``entries`` without the tables unpacked from mods' archives."""
        keep = []
        for body, meta in entries:
            path = str(meta.get("full_path") or meta.get("entry_path") or "")
            if not self.takes(path):
                keep.append((body, meta))
                continue
            name = str(meta.get("mod_name") or "")
            mod_id, priority = self._owner(name, meta.get("priority"))
            self._keep(mod_id, name, priority, path, body)
        return keep

    def _owner(self, name: str, priority) -> tuple[int, int]:
        """The mod an unpacked file came from. ``name`` lists every mod
        when several changed one archive of the game."""
        names = {name, *(n.strip() for n in name.split(","))}
        hits = [(i, p) for i, (n, p) in self._mods.items()
                if n.strip() in names]
        same = [h for h in hits if h[1] == priority]
        if same or hits:
            return (same or hits)[-1]
        return -1, priority if isinstance(priority, int) else 0


# ── at import ───────────────────────────────────────────────────────────


def table_rows(db) -> set[tuple]:
    """Every installed table file: (row id, mod id, path, stored file)."""
    return {(i, m, e, p) for i, m, e, p in db.connection.execute(
        "SELECT id, mod_id, entry_path, delta_path FROM mod_deltas "
        "WHERE entry_path IS NOT NULL AND delta_path != ''").fetchall()
        if is_table_path(e)}


def _archives(db, mod_id: int):
    """The archives a mod adds to the game, each as [(entry, its stored
    .paz or None)]; ``None`` for one that can't be read."""
    from cdumm.archive.paz_parse import parse_pamt
    rows = dict(db.connection.execute(
        "SELECT file_path, delta_path FROM mod_deltas WHERE mod_id = ? "
        "AND is_new = 1", (mod_id,)).fetchall())
    for file_path, stored in rows.items():
        if not file_path.endswith("/0.pamt"):
            continue
        folder = file_path.rsplit("/", 1)[0]
        tmp = Path(tempfile.mkdtemp(prefix="cdumm_tables_"))
        try:
            shutil.copyfile(stored, tmp / "0.pamt")
            got = [(e, rows.get(f"{folder}/{Path(e.paz_file).name}"))
                   for e in parse_pamt(str(tmp / "0.pamt"),
                                       paz_dir=str(tmp))]
        except Exception as e:  # noqa: BLE001 - Apply reads them again
            logger.warning("%s of mod %s not read: %s", file_path, mod_id, e)
            got = None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        yield got


def _archive_tables(db, mod_id: int) -> list[Shipped]:
    """The tables inside the archives a mod adds to the game."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    out: dict[str, Shipped] = {}
    for entries in _archives(db, mod_id):
        try:
            for e, paz in entries or ():
                if not is_table_path(e.path) or paz is None:
                    continue
                data = _extract_from_paz(e, str(paz))
                stem = table_stem(e.path)
                s = out.setdefault(stem, Shipped(mod_id, "", 0, stem))
                if is_body_path(e.path):
                    s.body = data
                else:
                    s.header = data
        except Exception as e:  # noqa: BLE001 - Apply reads them again
            logger.warning("tables of mod %s not read: %s", mod_id, e)
    return list(out.values())


def holds_more(db, mod_id: int, left: set[str]) -> bool:
    """Whether a mod's card holds anything but the tables ``left``."""
    con = db.connection
    got = con.execute("SELECT json_source FROM mods WHERE id = ?",
                      (mod_id,)).fetchone()
    if got is None or got[0]:
        return True
    archives = False
    for path, entry, new in con.execute(
            "SELECT file_path, entry_path, is_new FROM mod_deltas "
            "WHERE mod_id = ?", (mod_id,)).fetchall():
        if entry and is_table_path(entry):
            if table_stem(entry) not in left:
                return True
        elif new and path.endswith((".paz", ".pamt")):
            archives = True
        elif not path.startswith("meta/"):      # the archives' own index
            return True
    if not archives:
        return False
    found = list(_archives(db, mod_id))
    return not found or any(
        entries is None or any(not is_table_path(e.path)
                               or table_stem(e.path) not in left
                               for e, _paz in entries)
        for entries in found)


def _says(got) -> str:
    """What a table that can be used does, for the player."""
    if got.records_done:
        out = (f"Data table {got.stem}, which this mod ships whole: "
               f"{got.changed:,} record(s) changed, {got.added:,} added, "
               f"{got.removed:,} removed. Apply makes these changes in your "
               f"game's own table.")
    else:
        out = (f"Data table {got.stem}, which this mod ships whole, changes "
               f"nothing in your game's own table.")
    if got.refused:
        out += (f"\n{len(got.refused):,} change(s) to {got.stem} can't be "
                f"made: {_first(got.refused)}")
    return out


@dataclass
class ImportCheck:
    #: what the tables that stay change, one line each
    used: list[str] = field(default_factory=list)
    #: (table, why, whether its card holds anything else) of each one that
    #: can't be
    left: list[tuple[str, str, bool]] = field(default_factory=list)
    #: the game paths taken off a card
    taken_off: set[str] = field(default_factory=set)
    #: mods that have nothing CDUMM can use
    empty: list[int] = field(default_factory=list)


def check_import(db, table: GameTable, game_dir, mod_id: int | None,
                 before: set[tuple]) -> ImportCheck:
    """Check the tables an import just installed (``before``: the
    :func:`table_rows` from before it). A table that can't be used is taken
    off its card, unless it is all the card has. One that can't be checked
    now stays: Apply looks again, in place on the game's original bytes."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine.delta_engine import load_entry_delta
    out = ImportCheck()
    rows = [r for r in sorted(table_rows(db))
            if r not in before or r[1] == mod_id]
    game = F.game_label(game_dir)
    con = db.connection
    tables: dict[tuple[int, str], tuple[Shipped, list[tuple]]] = {}
    patched: dict[int, set[tuple[str, str]]] = {}
    for row in rows:
        _id, mid, path, stored = row
        stem = table_stem(path)
        if mid not in patched:
            patched[mid] = own_patch_rows(db, mid)
        if (path, stored) in patched[mid] or is_other_game(table, stem):
            continue
        s, own = tables.setdefault((mid, stem),
                                   (Shipped(mid, "", 0, stem), []))
        own.append(row)
        try:
            data, _meta = load_entry_delta(Path(stored))
        except Exception:
            logger.warning("%s not read", stored, exc_info=True)
            continue
        if is_header_path(path):
            s.header = data
        else:
            s.body = data
    checked = list(tables.values())
    if mod_id is not None:
        checked += [(s, []) for s in _archive_tables(db, mod_id)
                    if not is_other_game(table, s.stem)]
    bad: dict[int, list[tuple[Shipped, str, list[tuple]]]] = {}
    for s, own in checked:
        got = read(s, table, game, game_dir)
        if got.unchecked:
            out.used.append(
                f"Data table {s.stem}, which this mod ships whole, isn't "
                f"checked yet: your game's own table isn't one CDUMM knows "
                f"(installed mods changed it, or the game was updated). It "
                f"stays in this mod, and Apply checks it.")
        elif got.why:
            bad.setdefault(s.mod_id, []).append((s, got.why, own))
        else:
            out.used.append(_says(got))
    for mid, found in bad.items():
        more = holds_more(db, mid, {s.stem for s, _why, _own in found})
        out.left += [(s.stem, why, more) for s, why, _own in found]
        # With no table of the game to check against, the mod's stays:
        # Apply looks again, and leaves it out while there is none.
        known = [(s, own) for s, _why, own in found
                 if table(s.stem) is not None]
        if not more:
            if len(known) == len(found):
                out.empty.append(mid)
            continue
        for _s, own in known:
            for rid, _m, path, stored in own:
                con.execute("DELETE FROM mod_deltas WHERE id = ?", (rid,))
                out.taken_off.add(path)
                if not con.execute("SELECT 1 FROM mod_deltas WHERE "
                                   "delta_path = ?", (stored,)).fetchone():
                    Path(stored).unlink(missing_ok=True)
    con.commit()
    return out
