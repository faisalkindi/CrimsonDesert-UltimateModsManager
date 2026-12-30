"""Format 3 mods that add rows to the game's list of character parts.

A mod that adds an outfit names its new meshes in
``character/bin__/partprefabtable.pappt``, an archive file and not a data
table::

    {"op": "list_append", "field": "primary", "new": {
        "key_a": "cd_phw_00_foot_00_8711", "key_b": "1_pc/02_phw/armor/12_foot",
        "key_c": "", "bool_flag": 1, "asset_id": "", "flag": 0,
        "children": [{"sub_key": "Foot", "sub_flag": 1}]}}

THE FILE (game 2.07.03; reads to its last byte and rebuilds identically)
------------------------------------------------------------------------
Eight zero bytes; a u32 count and the rows (15,730); a u32 count and pairs
of two strings (2,633); nothing after. A row is ``key_a`` (the prefab),
``key_b`` (its folder), ``key_c`` (a socket file, or empty), a u8
``bool_flag``, ``asset_id``, a u8 ``flag``, a u8 count and its children,
each ``sub_key`` and a u8 ``sub_flag``. A string is a u8 length that counts
its closing NUL, then the bytes; all of them are ASCII. No two rows share a
``key_a``, whatever the case of the letters, and no row names a part twice.
``bool_flag`` is 1 in every row, ``flag`` and ``sub_flag`` are 0 or 1.

WHERE A NEW ROW GOES
--------------------
The rows are two walks through the folders one after the other (15,471 and
259 rows), each sorted by folder and then by prefab name, with letters
compared in upper case; that explains every one of the 238 places where
``key_a`` goes down. So the list as a whole isn't sorted, and the data
doesn't say which of the two walks a new row belongs to, or whether
anything counts on a row's position. New rows therefore go at the end, as
the mods' ``list_append`` says: no row the game has moves. The one real mod
seen that ships the whole file (rebuilt from the game's own) does the same.

The second list repeats the folder of 2,628 of the rows (heads, bodies,
animals). No mod adds to it and what it is for isn't known, so it is kept
as it is.
"""
from __future__ import annotations

import logging
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FILE = "partprefabtable.pappt"
#: the one list rows are added to
LIST = "primary"
_FULL = f"character/bin__/{FILE}"
_TARGETS = frozenset({FILE, _FULL, f"character/{FILE}"})

MEMBERS = ("key_a", "key_b", "key_c", "bool_flag", "asset_id", "flag",
           "children")
CHILD_MEMBERS = ("sub_key", "sub_flag")
#: the values the game's own rows hold
FLAGS = {"bool_flag": (1,), "flag": (0, 1), "sub_flag": (0, 1)}
#: a u8 length counts the closing NUL
MAX_TEXT = 254
MAX_CHILDREN = 255

_ONE = frozenset({"list_append", "array_append", "append"})
_MANY = frozenset({"list_extend", "list_union"})


class PartTableError(ValueError):
    """The bytes aren't a part list CDUMM knows how to read."""


#: key_a, key_b, key_c, bool_flag, asset_id, flag, ((sub_key, sub_flag), ...)
Row = tuple[str, str, str, int, str, int, tuple[tuple[str, int], ...]]


@dataclass
class PartTable:
    rows: list[Row]
    pairs: list[tuple[str, str]]


def is_part_target(target: str) -> bool:
    return str(target).lower().endswith(".pappt")


# ── the file ───────────────────────────────────────────────────────────

def parse_part_table(data: bytes) -> PartTable:
    """Read a ``.pappt``. Raises :class:`PartTableError` unless every byte
    is accounted for and the file rebuilds identically."""
    data = bytes(data)
    pos = 8
    where = "its header"

    def text() -> str:
        nonlocal pos
        n = data[pos]
        s = data[pos + 1:pos + 1 + n]
        if n == 0 or len(s) != n or s.find(b"\0") != n - 1:
            raise PartTableError(f"no text where one belongs, in {where}")
        pos += 1 + n
        return s[:-1].decode("latin-1")     # any byte, kept as it is

    def byte() -> int:
        nonlocal pos
        pos += 1
        return data[pos - 1]

    def count() -> int:
        nonlocal pos
        (n,) = struct.unpack_from("<I", data, pos)
        pos += 4
        return n

    rows: list[Row] = []
    pairs: list[tuple[str, str]] = []
    try:
        if data[:8] != bytes(8):
            raise PartTableError("it doesn't start like the game's own file")
        for i in range(count()):
            where = f"row {i}"
            a, b, c, on, asset, flag = (
                text(), text(), text(), byte(), text(), byte())
            rows.append((a, b, c, on, asset, flag, tuple(
                (text(), byte()) for _ in range(byte()))))
        where = "its second list"
        for _ in range(count()):
            pairs.append((text(), text()))
    except (IndexError, struct.error):
        raise PartTableError(f"it ends in the middle of {where}") from None
    if pos != len(data):
        raise PartTableError(f"{len(data) - pos} byte(s) are left after its "
                             f"last list")
    table = PartTable(rows, pairs)
    if serialize_part_table(table) != data:
        raise PartTableError("it doesn't rebuild to the same bytes")
    return table


def _text(s: str) -> bytes:
    raw = s.encode("latin-1") + b"\0"
    if len(raw) > 255:
        raise PartTableError(f"text of {len(raw) - 1} bytes")
    return bytes((len(raw),)) + raw


def serialize_part_table(table: PartTable) -> bytes:
    out = [bytes(8), struct.pack("<I", len(table.rows))]
    for a, b, c, on, asset, flag, children in table.rows:
        out += (_text(a), _text(b), _text(c), bytes((on,)), _text(asset),
                bytes((flag, len(children))))
        for name, sub in children:
            out += (_text(name), bytes((sub,)))
    out.append(struct.pack("<I", len(table.pairs)))
    for x, y in table.pairs:
        out += (_text(x), _text(y))
    return b"".join(out)


# ── one intent ─────────────────────────────────────────────────────────

class _Refuse(Exception):
    pass


def _check_text(row: str, name: str, v: Any, *, empty: bool) -> str:
    if not isinstance(v, str) or not v.isascii() or "\0" in v \
            or len(v) > MAX_TEXT:
        raise _Refuse(f"row {row}: {name} must be plain text (English "
                      f"letters, digits and signs) of at most {MAX_TEXT} "
                      f"characters")
    if not v and not empty:
        raise _Refuse(f"row {row}: {name} can't be empty; no row of the "
                      f"game leaves it empty")
    return v


def _check_flag(row: str, name: str, v: Any) -> int:
    if not isinstance(v, int) or v not in FLAGS[name]:
        raise _Refuse(f"row {row}: {name} is {v!r}, and the game only uses "
                      f"{', '.join(map(str, FLAGS[name]))}")
    return int(v)


def _row(js: Any, n: int) -> Row:
    """One JSON row as the file holds it, or :class:`_Refuse`."""
    label = f"#{n + 1}"
    if isinstance(js, dict) and isinstance(js.get("key_a"), str) \
            and js["key_a"]:
        label = js["key_a"].encode("utf-8", "backslashreplace").decode()
    if not isinstance(js, dict) or set(js) != set(MEMBERS):
        raise _Refuse(f"row {label}: it must have exactly these members: "
                      f"{', '.join(MEMBERS)}")
    children = js["children"]
    if not isinstance(children, list) or not all(
            isinstance(c, dict) and set(c) == set(CHILD_MEMBERS)
            for c in children):
        raise _Refuse(f"row {label}: each of its children must have exactly "
                      f"these members: {', '.join(CHILD_MEMBERS)}")
    # an empty sub_key is one the game uses too (62 of them)
    parts = tuple((_check_text(label, "sub_key", c["sub_key"], empty=True),
                   _check_flag(label, "sub_flag", c["sub_flag"]))
                  for c in children)
    if len(parts) > MAX_CHILDREN or len({p for p, _f in parts}) != len(parts):
        raise _Refuse(f"row {label}: its children must be at most "
                      f"{MAX_CHILDREN} different parts")
    return (_check_text(label, "key_a", js["key_a"], empty=False),
            _check_text(label, "key_b", js["key_b"], empty=False),
            _check_text(label, "key_c", js["key_c"], empty=True),
            _check_flag(label, "bool_flag", js["bool_flag"]),
            _check_text(label, "asset_id", js["asset_id"], empty=True),
            _check_flag(label, "flag", js["flag"]), parts)


def full_path(path: Any) -> str | None:
    """The archive's own path of the file when ``path`` is one of the
    ways mods write it, else None."""
    path = str(path or "").replace("\\", "/").strip("/").lower()
    return _FULL if path in _TARGETS else None


def rows_by_key(target: str, intents: Iterable[Any]) -> dict[str, Row]:
    """The rows a mod's intents add that aren't refused by themselves, by
    their ``key_a`` in lower case (what the conflict check compares)."""
    out: dict[str, Row] = {}
    for it in intents:
        try:
            for r in _rows_of(target, it):
                out.setdefault(r[0].lower(), r)
        except _Refuse:
            continue
    return out


def _rows_of(target: str, it: Any) -> list[Row]:
    """The rows an intent adds, or :class:`_Refuse` (all or nothing)."""
    if full_path(target) is None:
        raise _Refuse(f"CDUMM can't change this file; the only .pappt file "
                      f"it can add rows to is {FILE}")
    op = getattr(it, "op", None)
    if op not in _ONE | _MANY or getattr(it, "field", None) != LIST \
            or getattr(it, "merge_key", None) not in (None, "key_a") \
            or any(getattr(it, a, None) is not None
                   for a in ("where", "index", "match")):
        raise _Refuse(f"CDUMM can only add new rows to the end of this "
                      f"file's '{LIST}' list")
    new = it.new
    if op in _MANY and isinstance(new, list):
        if not new:
            raise _Refuse("this change holds no rows to add")
        return [_row(js, n) for n, js in enumerate(new)]
    if op == "list_extend":
        raise _Refuse("list_extend takes a JSON list of rows")
    return [_row(new, 0)]


# ── adding rows ────────────────────────────────────────────────────────

@dataclass
class PartEdit:
    """One mod's intent on the file."""
    mod_id: int
    mod_name: str
    priority: int
    target: str
    intent: Any


@dataclass
class PartBuild:
    #: the file with the rows added, or None when nothing changes
    data: bytes | None = None
    #: ``(edit, why)``; an edit can be here for more than one row
    refused: list[tuple[PartEdit, str]] = field(default_factory=list)
    #: rows a mod adds that are there already, per mod id
    same: dict[int, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: mods whose rows are in ``data``
    mods: list[int] = field(default_factory=list)
    added: int = 0
    #: edits with a row that isn't there yet, used or not
    took: list[PartEdit] = field(default_factory=list)
    #: the mod whose row is used, by the row's key in lower case
    row_mods: dict[str, str] = field(default_factory=dict)


def add_rows(game: PartTable, edits: list[PartEdit], *,
             whole: PartTable | None = None, whole_mods: Iterable[str] = (),
             whole_priority: int = 0) -> PartBuild:
    """Add every mod's rows to the game's list.

    ``edits`` in apply order, lowest precedence first: of two mods that add
    one key with other values, the later one's row is used. ``whole``: the
    file another mod (``whole_mods``) installs in place of the game's; the
    rows are added to that one."""
    from cdumm.engine.old_part_names_207 import part_names, todays_row
    out = PartBuild()
    base = whole if whole is not None else game
    theirs = list(whole_mods)
    other = ", ".join(theirs)
    at = {r[0].lower(): i for i, r in enumerate(base.rows)}
    games = {r[0].lower(): r for r in game.rows}
    parts = part_names(game)

    def now(row: Row | None) -> Row | None:
        """``row`` with today's names of its parts, to compare by: an older
        mod's ``CD_Hand`` is the same part as ``Hand``."""
        return row and todays_row(row, parts)[0]

    #: key -> (edit, row) that is used
    wins: dict[str, tuple[PartEdit, Row]] = {}
    #: rows of another mod, or of ``whole``, are used instead of these
    lost: list[tuple[PartEdit, Row]] = []
    for ed in edits:
        beaten: list[tuple[PartEdit, Row]] = []
        try:
            rows = _rows_of(ed.target, ed.intent)
            mine: dict[str, Row] = {}
            same = 0
            for r in rows:
                k = r[0].lower()
                before = mine.get(k)
                if before is None and k in wins \
                        and wins[k][0].mod_id == ed.mod_id:
                    before = wins[k][1]
                if before is None and k in at:
                    old = base.rows[at[k]]
                    # the game's own row is nothing to do either, when it is
                    # the other mod's copy that changes it
                    if now(r) in (now(old), now(games.get(k))):
                        same += 1
                        continue
                    if k in games:
                        raise _Refuse(
                            f"the game already has row {r[0]} with other "
                            f"values, and CDUMM only adds new rows")
                    if ed.mod_name in theirs:
                        before = old
                    elif ed.priority >= whole_priority:
                        beaten.append((ed, r))
                        continue
                if before is not None and now(before) != now(r):
                    raise _Refuse(f"this mod adds row {r[0]} twice with "
                                  f"different values")
                mine[k] = r
        except _Refuse as e:
            out.refused.append((ed, str(e)))
            continue
        if same:
            out.same[ed.mod_id] = out.same.get(ed.mod_id, 0) + same
        lost += beaten
        if mine or beaten:
            out.took.append(ed)
        for k, r in mine.items():
            if k in wins and now(wins[k][1]) != now(r):
                lost.append(wins[k])
            wins[k] = (ed, r)
    for ed, r in lost:
        k = r[0].lower()
        name, used = ((wins[k][0].mod_name, wins[k][1]) if k in wins
                      else (other, base.rows[at[k]]))
        if now(used) != now(r):     # a third mod may give the same row again
            out.refused.append((ed, _lost(name, r[0])))
    if not wins:
        return out

    rows = list(base.rows)
    for k, (ed, r) in wins.items():
        if k in at:
            rows[at[k]] = r
            out.notes.append(
                f"'{FILE}': '{ed.mod_name}' and '{other}' both add row "
                f"{r[0]}; the row of '{ed.mod_name}' is used, because it has "
                f"the higher priority")
        else:
            rows.append(r)
    built = PartTable(rows, base.pairs)
    data = serialize_part_table(built)
    check = parse_part_table(data)
    if check.rows != rows or check.pairs != base.pairs:
        raise PartTableError("the new file doesn't read back as built")
    out.data, out.added = data, len(wins)
    out.mods = list(dict.fromkeys(ed.mod_id for ed, _r in wins.values()))
    out.row_mods = {k: ed.mod_name for k, (ed, _r) in wins.items()}
    return out


def _lost(other: str, key: str) -> str:
    return (f"'{other}' adds row {key} too, with other values, and has the "
            f"higher priority, so its row is used")


# ── the game's file ────────────────────────────────────────────────────

def read_game_table(roots: Iterable[Path]) -> tuple[Any, PartTable]:
    """``(its PazEntry, its rows)`` from the first of ``roots`` whose copy
    reads. Raises ``LookupError`` when no index lists the file,
    :class:`PartTableError` when no copy of it reads, and ``OSError`` when
    its archive can't be opened."""
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    bad: PartTableError | None = None
    shut: OSError | None = None
    for root in roots:
        e = _find_pamt_entry(FILE, Path(root))
        if e is None:
            continue
        try:
            return e, parse_part_table(_extract_from_paz(e))
        except PartTableError as why:
            bad = bad or why
        except FileNotFoundError:
            shut = shut or FileNotFoundError(
                f"{Path(e.paz_file).name} is missing")
            continue
        except OSError as why:
            shut = shut or why
        except Exception as why:  # LZ4 has an error of its own
            bad = bad or PartTableError("it can't be unpacked")
            logger.debug("%s in %s", FILE, e.paz_file, exc_info=why)
        logger.warning("%s in %s doesn't read", FILE, e.paz_file)
    if bad is not None:
        raise bad
    raise shut or LookupError(FILE)


def _roots(game_dir: Path, db=None) -> list[Path]:
    """CDUMM's backup of the game's archives first (an in-place install may
    have written the game's own), then the game."""
    from cdumm.engine.import_handler import get_cdmods_root
    from cdumm.storage.config import Config
    try:
        van = get_cdmods_root(Config(db) if db is not None else None,
                              Path(game_dir)) / "vanilla"
    except Exception:  # noqa: BLE001 - no config: the game folder
        return [Path(game_dir)]
    return [van, Path(game_dir)] if van.is_dir() else [Path(game_dir)]


def _no_file() -> str:
    return f"this game has no {_FULL}"


def _unread(e: Exception) -> str:
    return (f"the game's own {FILE} can't be read ({e}), so no rows can be "
            f"added to it")


def classify(target: str, intents: Iterable[Any],
             game_dir: Path | None = None
             ) -> tuple[list[Any], list[tuple[Any, str]]]:
    """``(supported, [(intent, why), ...])`` of one mod. With ``game_dir``
    the rows are also checked against the game's own file, as the Apply
    does; without it, or when its archive can't be opened, by themselves."""
    intents = list(intents)
    game = PartTable([], [])
    if game_dir is not None:
        try:
            _e, game = read_game_table(_roots(game_dir))
        except LookupError:
            return [], [(i, _no_file()) for i in intents]
        except PartTableError as e:
            return [], [(i, _unread(e)) for i in intents]
        except OSError:
            logger.debug("%s not read at import", FILE, exc_info=True)
    res = add_rows(game, [PartEdit(0, "", 0, target, i) for i in intents])
    why: dict[int, str] = {}
    for ed, w in res.refused:
        why.setdefault(id(ed.intent), w)
    return ([i for i in intents if id(i) not in why],
            [(i, why[id(i)]) for i in intents if id(i) in why])


# ── Apply ──────────────────────────────────────────────────────────────

def _names(meta: dict) -> list[str]:
    return list(dict.fromkeys(
        m for m in [*(meta.get("mods") or []), meta.get("mod_name")]
        if isinstance(m, str) and m))


def _is_this_file(meta: dict) -> bool:
    return full_path(meta.get("full_path")
                     or meta.get("entry_path")) is not None


def _game_reads(roots: list[Path]) -> bool:
    """False when the game's own file doesn't read either: a game update
    changed it, and a mod's copy can't be judged by the old layout. Only
    the game's (the last of ``roots``) counts: a backup may be older."""
    try:
        read_game_table(roots[-1:])
    except PartTableError:
        return False
    except Exception:
        logger.debug("%s: the game's not read", FILE, exc_info=True)
    return True


def _readable_copies(entries: list[tuple[bytes, dict]], msgs: list[str],
                     roots: list[Path]) -> list[tuple[bytes, dict]]:
    """``entries`` without the copies of the file that don't read, which
    ``msgs`` names. The game loads this file at start-up, so one of those
    would do harm, and no other mod's rows could be added to it."""
    out = []
    for content, meta in entries:
        if _is_this_file(meta):
            try:
                parse_part_table(content)
            except PartTableError as e:
                if not _game_reads(roots):
                    return entries
                msgs.append(
                    f"'{', '.join(_names(meta)) or '?'}' was installed "
                    f"without {FILE}: the mod's copy of this file can't be "
                    f"read ({e}).")
                continue
        out.append((content, meta))
    return out


def take_unreadable(db, mod_id: int, game_dir: Path) -> str | None:
    """Take a copy of the file that doesn't read off the card ``mod_id``
    an import just made or updated. Returns why it doesn't, or None when
    nothing was taken off."""
    from cdumm.engine.delta_engine import load_entry_delta
    con = db.connection
    why = None
    gone: list[str] = []
    for rid, path, stored in con.execute(
            "SELECT id, entry_path, delta_path FROM mod_deltas "
            "WHERE mod_id = ? AND entry_path LIKE '%.pappt'",
            (mod_id,)).fetchall():
        if not stored or full_path(path) is None:
            continue
        try:
            parse_part_table(load_entry_delta(Path(stored))[0])
        except PartTableError as e:
            if not _game_reads(_roots(game_dir, db)):
                return None
            why = str(e)
            con.execute("DELETE FROM mod_deltas WHERE id = ?", (rid,))
            gone.append(stored)
        except Exception:  # an import of another kind: Apply looks again
            logger.warning("%s not read", stored, exc_info=True)
    con.commit()
    for stored in gone:
        if con.execute("SELECT 1 FROM mod_deltas WHERE delta_path = ?",
                       (stored,)).fetchone():
            continue
        try:
            Path(stored).unlink(missing_ok=True)
        except OSError:     # open elsewhere: no card names it any more
            logger.warning("%s not removed", stored, exc_info=True)
    return why


def apply_format3_part_rows(
    db, game_dir: Path, entries: list[tuple[bytes, dict]], *,
    in_place: bool = False,
) -> tuple[list[tuple[bytes, dict]], list[str]]:
    """Add the rows of every enabled Format 3 mod to the game's part list,
    as one overlay entry.

    Returns ``(entries, messages)``. When a mod replaces the whole file
    (``entries`` has it), the rows are added to the copy that wins, and
    the new entry takes its place; a copy that doesn't read is taken out
    and named, whether or not a mod adds rows. ``in_place``: the install
    writes over the game's own archives, where the file can't grow, so new
    rows are left out and named and the rest still installs. Never
    raises."""
    from cdumm.engine.format3_handler import parse_format3_mod_targets
    msgs: list[str] = []
    try:
        mods = db.connection.execute(
            "SELECT id, name, json_source, priority FROM mods "
            "WHERE enabled = 1 AND json_source IS NOT NULL "
            "AND json_source != '' ORDER BY priority DESC, id ASC"
        ).fetchall()
    except Exception:
        logger.debug("part rows: mods not read", exc_info=True)
        return entries, msgs
    edits: list[PartEdit] = []
    names: dict[int, str] = {}
    prios: dict[int, int] = {}
    totals: dict[int, int] = {}
    for mid, name, js, prio in mods:
        try:
            # most mods don't touch the file: skip them unparsed
            if ".pappt" not in Path(js).read_text(
                    encoding="utf-8", errors="replace").lower():
                continue
            pairs = parse_format3_mod_targets(Path(js))
        except (ValueError, OSError):
            continue        # not Format 3, or reported by the table pass
        mine = [PartEdit(mid, name, prio or 0, t, i)
                for t, its in pairs if is_part_target(t) for i in its]
        if mine:
            names[mid], prios[mid], totals[mid] = name, prio or 0, len(mine)
            edits += mine
    entries = _readable_copies(entries, msgs, _roots(game_dir, db))
    if not edits:
        return entries, msgs

    def refuse_all(why: str) -> tuple[list[tuple[bytes, dict]], list[str]]:
        return entries, msgs + [_refusal(names[m], totals[m], totals[m], [why])
                                for m in names]

    try:
        entry, game = read_game_table(_roots(game_dir, db))
    except LookupError:
        return refuse_all(_no_file())
    except Exception as e:  # the other mods still install
        logger.debug("part rows: game file not read", exc_info=True)
        return refuse_all(_unread(e))

    copies = [i for i, (_b, m) in enumerate(entries) if _is_this_file(m)]
    whole = None
    whole_meta: dict = {}
    if copies:
        # the copy the install would use: lowest number, then the last one
        win = min(copies, key=lambda i: (_priority(entries[i][1]), -i))
        content, whole_meta = entries[win]
        whole = parse_part_table(content)
        for i in copies:
            if i != win:
                logger.info("part rows: the copy of %s from %s has the lower "
                            "priority and isn't used", FILE,
                            ", ".join(_names(entries[i][1])) or "a mod")
    whole_mods = (_names(whole_meta) or ["another mod"]) if copies else []
    try:
        res = add_rows(game, edits, whole=whole, whole_mods=whole_mods,
                       whole_priority=_priority(whole_meta))
    except Exception as e:
        logger.exception("part rows: build failed")
        return refuse_all(_unread(e))
    if in_place and res.data is not None:
        took = {id(ed) for ed in res.took}
        res.refused = [(ed, w) for ed, w in res.refused
                       if id(ed) not in took] \
            + [(ed, _IN_PLACE) for ed in res.took]
        res.data, res.notes = None, []

    for mid, name in names.items():
        whys = [(id(ed), w) for ed, w in res.refused if ed.mod_id == mid]
        if whys:
            msgs.append(_refusal(name, len({i for i, _w in whys}),
                                 totals[mid], [w for _i, w in whys]))
        if res.same.get(mid):
            msgs.append(f"Format 3 mod '{name}': {res.same[mid]} "
                        f"row(s) it adds to '{FILE}' are there already, so "
                        f"there was nothing to do for them")
    msgs += res.notes
    if res.data is None:
        return entries, msgs
    others = [m for m in whole_mods
              if m not in {names[i] for i in res.mods}]
    if others:
        msgs.append(f"'{FILE}': the new rows are added to the copy "
                    f"'{', '.join(others)}' installs")
    owners = list(dict.fromkeys([names[m] for m in res.mods] + whole_mods))
    ranks = [prios[m] for m in res.mods]
    if copies:
        ranks.append(_priority(whole_meta))
    meta = {
        "pamt_dir": Path(entry.paz_file).parent.name,
        "entry_path": entry.path,
        "paz_index": entry.paz_index,
        "compression_type": entry.compression_type,
        "flags": entry.flags,
        "vanilla_offset": entry.offset,
        "vanilla_comp_size": entry.comp_size,
        "vanilla_orig_size": entry.orig_size,
        "encrypted": entry.encrypted,
        "mod_name": ", ".join(owners),
        "mods": owners,
        "row_mods": res.row_mods,
        "whole_mods": whole_mods,
        "priority": min(ranks),
    }
    logger.info("Format 3 part rows: %d row(s) added to %s for %s",
                res.added, entry.path, ", ".join(owners))
    gone = set(copies)
    return ([e for i, e in enumerate(entries) if i not in gone]
            + [(res.data, meta)], msgs)


_IN_PLACE = ("new rows make the file larger, which only an install through "
             "the CDUMM runtime plugin can do, so they are left out")


def _priority(meta: dict) -> int:
    try:
        return int(meta.get("priority", 10_000))
    except (TypeError, ValueError):
        return 10_000


def _refusal(name: str, n: int, total: int, whys: list[str]) -> str:
    uniq = list(dict.fromkeys(whys))
    # a line each: some reasons hold a "; " of their own, and the window
    # translates line by line
    shown = "\n".join(uniq[:6])
    if len(uniq) > 6:
        shown += f"\nand {len(uniq) - 6} more"
    return (f"Format 3 mod '{name}': {n} of {total} change(s) to '{FILE}' "
            f"refused. {shown}")
