"""Outfit mods that still call the character's parts by their old names.

Mods made for earlier versions of the game call a character's parts
``CD_Hand``, ``CD_Upperbody`` and so on. In game 2.07.03 they are ``Hand``
and ``Upperbody``: of the 25,777 parts its list names
(``character/bin__/partprefabtable.pappt``), none starts with ``CD_``.
Nothing refuses such a mod. Its files are served, its items are in the shop
with their pictures, and by a tester's reports the pieces are invisible when
worn, while pieces of the same mods that use today's names show.

A part is named in two places, and both are put right on the way into the
game; the mod's own files stay as they are:

* the children of a row of ``partprefabtable.pappt``;
* the ``.prefab`` the row stands for, in the name of each component.

A name is changed only when the game has no part of that name and does have
one of that name without ``CD_``. Some mods hide a part by giving it a name
nothing has (``CD_LowerbodX``); that keeps working.

THE .PREFAB (game 2.07.03, and the older layouts mods still ship)
-----------------------------------------------------------------
``FF FF 04 00``, 14 more bytes, a u16 count and the types the file uses.
A type is its name, a u16 count and its fields; a field is its name, its
type's name, a u16 kind, a u16 size and a u32. A string is a u32 length and
the bytes, with no closing NUL. The file describes itself this way, so one
reader takes the old layouts and today's.

Then come a u32 0, a u32 count of objects (1 in every file read here) and
the length of the whole file, and for the object a u32 0, eight ``FF``, its
position and its length up to the end of the file. An object is a u16 length
and that many bytes of mask (bit *n*: field *n* is there), a u16 type and
the fields that are there. One inside another also holds an id, the position
right after that number, and, behind its fields, its length from there. The
last byte of the file is 1.

A shorter name therefore moves positions and lengths all over the file.
:func:`read_prefab` follows every one of them and refuses a file it can't
account for to the last byte; the changed file has to read the same way.
"""
from __future__ import annotations

import logging
import re
import struct
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from cdumm.engine.part_prefab_rows_207 import (
    FILE,
    PartTable,
    PartTableError,
    Row,
    _is_this_file,
    _names,
    _priority,
    _roots,
    parse_part_table,
    read_game_table,
    serialize_part_table,
)

logger = logging.getLogger(__name__)

#: what the old names start with
OLD = "CD_"
#: a name with its length before it, as a ``.prefab`` keeps it
_HINT = re.compile(rb"([\x04-\xff])\0\0\0(CD_[A-Za-z0-9_]+)")
_MAX_DEPTH = 32
#: objects inside a list of components start with this, then their name
_NAMED = bytes.fromhex("000001000000")


class PrefabError(ValueError):
    """The bytes aren't a ``.prefab`` CDUMM knows how to read."""


@dataclass
class Prefab:
    """Where a ``.prefab`` keeps its names and everything that moves."""

    #: (position of its length, the name) of every component
    names: list[tuple[int, str]] = field(default_factory=list)
    #: positions of numbers that hold the position right after themselves
    here: list[int] = field(default_factory=list)
    #: (position of a length, where what it measures starts and ends)
    lengths: list[tuple[int, int, int]] = field(default_factory=list)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.out = Prefab()
        self.types: list[tuple[str, list[tuple[str, int, int]]]] = []

    def take(self, n: int) -> bytes:
        got = self.data[self.pos:self.pos + n]
        if len(got) != n:
            raise PrefabError("it ends in the middle")
        self.pos += n
        return got

    def num(self, n: int = 4) -> int:
        return int.from_bytes(self.take(n), "little")

    def want(self, expected: bytes, what: str) -> None:
        if self.take(len(expected)) != expected:
            raise PrefabError(f"{what} isn't like the game's own")

    def text(self) -> str:
        return self.take(self.num()).decode("latin-1")

    def file(self) -> Prefab:
        self.want(b"\xff\xff\x04\x00", "its start")
        self.take(14)
        for _ in range(self.num(2)):
            name = self.text()
            fields = []
            for _ in range(self.num(2)):
                called = self.text()
                self.text()
                kind, size = self.num(2), self.num(2)
                self.take(4)
                fields.append((called, kind, size))
            self.types.append((name, fields))
        self.want(bytes(4) + b"\x01\0\0\0", "its list of objects")
        self.length_from(0)
        self.want(bytes(4) + b"\xff" * 8, "its object")
        if self.num() != self.pos + 4:
            raise PrefabError("its object isn't where it says")
        self.length_from(self.pos + 4)
        self.object(0, inside=False)
        self.want(b"\x01", "its end")
        if self.pos != len(self.data):
            raise PrefabError("something is left after its end")
        return self.out

    def length_from(self, start: int) -> None:
        """A length that runs from ``start`` to the end of the file."""
        at = self.pos
        if self.num() != len(self.data) - start:
            raise PrefabError("a length in it is wrong")
        self.out.lengths.append((at, start, len(self.data)))

    def object(self, depth: int, *, inside: bool = True,
               named: bool = False) -> None:
        if depth > _MAX_DEPTH:
            raise PrefabError("its objects go too deep")
        mask = self.num(self.num(2))
        kind = self.num(2)
        if kind >= len(self.types):
            raise PrefabError("an object of a type it doesn't list")
        fields = self.types[kind][1]
        if mask >> len(fields):
            raise PrefabError("an object has fields its type doesn't")
        start = 0
        if inside:
            self.want(b"\0", "an object")
            self.take(8)
            self.out.here.append(self.pos)
            start = self.num()
            if start != self.pos:
                raise PrefabError("an object isn't where it says")
            if named:
                self.want(_NAMED, "a component")
                at = self.pos
                self.out.names.append((at, self.text()))
            else:
                self.want(bytes(4), "an object")
        else:
            self.want(bytes(2), "its object")
        for n, (called, how, size) in enumerate(fields):
            if mask >> n & 1:
                self.value(depth, called, how, size)
        if inside:
            at = self.pos
            if self.num() != at - start:
                raise PrefabError("the length of an object is wrong")
            self.out.lengths.append((at, start, at))

    def value(self, depth: int, called: str, how: int, size: int) -> None:
        if how in (0, 2):       # a plain value
            self.take(size)
        elif how == 1:
            self.text()
        elif how == 5:          # one object
            self.want(b"\x01", "a field")
            self.object(depth + 1)
        elif how == 7:          # a list of them
            self.want(b"\0", "a list")
            count = self.num()
            self.take(13)
            for _ in range(count):
                self.object(depth + 1, named=called == "_components")
        else:
            raise PrefabError(f"a field of kind {how}, which CDUMM can't read")


def read_prefab(data: bytes) -> Prefab:
    """Follow a ``.prefab`` to its last byte. Raises :class:`PrefabError`
    when something in it isn't understood."""
    return _Reader(bytes(data)).file()


# ── the names ───────────────────────────────────────────────────────────

def new_name(name: str, parts: Collection[str],
             beside: Collection[str] = ()) -> str | None:
    """Today's name of the part ``name``, or None when it keeps its own.

    ``parts`` are the names the game uses, ``beside`` the other names in the
    same row or file: a name can't be there twice."""
    if not name.startswith(OLD) or name in parts:
        return None
    new = name[len(OLD):]
    return new if new and new in parts and new not in beside else None


def _renames(names: list[str], parts: Collection[str]) -> dict[str, str]:
    """old -> new for ``names``. A name that is there twice is left."""
    out = {}
    for n in names:
        new = new_name(n, parts, names)
        if new is not None and names.count(n) == 1:
            out[n] = new
    return out


def rename_prefab(data: bytes, parts: Collection[str]
                  ) -> tuple[bytes, dict[str, str]]:
    """``data`` with its components' old names put right, and those names.
    Raises :class:`PrefabError` when the file can't be read."""
    data = bytes(data)
    was = read_prefab(data)
    todo = _renames([n for _at, n in was.names], parts)
    if not todo:
        return data, {}
    cuts = [at + 4 for at, n in was.names if n in todo]

    def moved(pos: int) -> int:
        return pos - len(OLD) * sum(c < pos for c in cuts)

    out = bytearray(data)

    def put(at: int, value: int) -> None:
        struct.pack_into("<I", out, at, value)

    for at, n in was.names:
        if n in todo:
            put(at, len(todo[n]))
    for at in was.here:
        put(at, moved(at + 4))
    for at, start, end in was.lengths:
        put(at, moved(end) - moved(start))
    for c in reversed(cuts):
        del out[c:c + len(OLD)]
    done = bytes(out)
    now = read_prefab(done)
    if [n for _at, n in now.names] != [todo.get(n, n) for _at, n in was.names]:
        raise PrefabError("the changed file doesn't read back")
    return done, todo


def part_names(table: PartTable) -> set[str]:
    """Every name the rows of ``table`` have for a part."""
    return {k for row in table.rows for k, _flag in row[6]}


def todays_row(row: Row, parts: Collection[str]
               ) -> tuple[Row, dict[str, str]]:
    """``row`` with its parts' old names put right, and those names."""
    if not any(k.startswith(OLD) for k, _flag in row[6]):
        return row, {}
    todo = _renames([k for k, _flag in row[6]], parts)
    if not todo:
        return row, {}
    return (*row[:6], tuple((todo.get(k, k), f) for k, f in row[6])), todo


def same_row(a: Row, b: Row) -> bool:
    """Whether two rows differ at most in one saying ``CD_Hand`` where the
    other says ``Hand``."""
    return a == b or (todays_row(a, {k for k, _flag in b[6]})[0]
                      == todays_row(b, {k for k, _flag in a[6]})[0])


def rename_rows(table: PartTable, parts: Collection[str],
                leave: Collection[str] = ()
                ) -> tuple[PartTable, dict[str, dict[str, str]]]:
    """``table`` with old names in its rows put right, and those names for
    each row that had one, by the prefab it stands for (in lower case). The
    rows of the prefabs in ``leave`` stay as they are."""
    done: dict[str, dict[str, str]] = {}
    rows = []
    for row in table.rows:
        key = row[0].lower()
        if key not in leave:
            row, todo = todays_row(row, parts)
            if todo:
                done[key] = todo
        rows.append(row)
    return PartTable(rows, table.pairs), done


# ── at Apply ────────────────────────────────────────────────────────────

#: how many names a message lists
_SHOWN = 4


def _owner(meta: dict) -> str:
    names = _names({"mods": meta.get("mods")}) or _names(meta)
    return ", ".join(names) or "a mod"


def _row_owner(meta: dict, key: str) -> str:
    """The mod that brought the row ``key``: one that added it, or else the
    one that installs the whole file."""
    return ((meta.get("row_mods") or {}).get(key)
            or ", ".join(meta.get("whole_mods") or ()) or _owner(meta))


def _said(mod: str, names: dict[str, str]) -> str:
    listed = ", ".join(f"{a} -> {b}" for a, b in sorted(names.items())[:_SHOWN])
    if len(names) > _SHOWN:
        listed += ", ..."
    return (f"'{mod}' uses {len(names)} old name(s) for parts of the "
            f"character. This game no longer has them and would not show those "
            f"pieces, so CDUMM gives it today's names: "
            f"{listed}")


def _unread(mod: str, file: str) -> str:
    return (f"'{mod}': {file} uses old names for parts of the character, "
            f"and CDUMM can't put them right, so that piece may be invisible")


def _has_old(data: bytes, parts: Collection[str]) -> bool:
    """Whether a ``.prefab`` that can't be read seems to hold an old name."""
    return any(len(m[2]) == m[1][0] and new_name(m[2].decode(), parts)
               for m in _HINT.finditer(data))


def put_part_names_right(
    db, game_dir: Path, entries: list[tuple[bytes, dict]],
) -> tuple[list[tuple[bytes, dict]], list[str]]:
    """Give every part in ``entries`` (what the Apply is about to hand the
    game) the name today's game has for it.

    Returns ``(entries, messages)``. A prefab whose names can't be put right
    is left as its mod made it, with its row, and named. Never raises."""
    try:
        return _put_right(db, game_dir, entries)
    except Exception:   # the mods still install, as they are
        logger.exception("old part names: nothing was changed")
        return entries, []


def _piece(meta: dict) -> str:
    """The row a ``.prefab`` belongs to: its name, in lower case."""
    path = str(meta.get("entry_path") or meta.get("full_path") or "")
    return path.lower().rsplit("/", 1)[-1].removesuffix(".prefab")


def _used(game_dir: Path, entries: list[tuple[bytes, dict]]) -> set[int]:
    """Which ``.prefab`` entries the game gets: where two give one file, the
    lowest priority number and then the later one, as the runtime plan
    picks (``plan_runtime_entries``)."""
    from cdumm.engine.runtime_apply import resolve_full_game_path
    cache: dict = {}
    best: dict[str, tuple[tuple[int, int], int]] = {}
    for i, (_data, meta) in enumerate(entries):
        raw = str(meta.get("full_path") or meta.get("entry_path") or "")
        if not raw.lower().endswith(".prefab"):
            continue
        path, _why = resolve_full_game_path(
            game_dir, str(meta.get("pamt_dir") or "").strip().strip("/\\"),
            raw, cache)
        rank = (_priority(meta), -i)
        path = (path or raw).lower()
        if path not in best or rank < best[path][0]:
            best[path] = (rank, i)
    return {i for _rank, i in best.values()}


def _put_right(db, game_dir: Path, entries: list[tuple[bytes, dict]]
               ) -> tuple[list[tuple[bytes, dict]], list[str]]:
    lists, prefabs = [], []
    for i, (data, meta) in enumerate(entries):
        path = str(meta.get("full_path") or meta.get("entry_path") or "")
        if _is_this_file(meta):
            lists.append(i)
        elif path.lower().endswith(".prefab") and OLD.encode() in data:
            prefabs.append(i)
    if not prefabs and not any(OLD.encode() in entries[i][0] for i in lists):
        return entries, []
    try:
        _entry, game = read_game_table(_roots(game_dir, db))
    except Exception:       # without the game's names there is nothing to do
        logger.warning("old part names: the game's %s wasn't read", FILE,
                       exc_info=True)
        return entries, []
    parts = part_names(game)
    pieces = {row[0].lower() for row in game.rows}

    out = list(entries)
    msgs: list[str] = []
    tables: dict[int, PartTable] = {}
    for i in lists:
        data, meta = entries[i]
        try:
            tables[i] = parse_part_table(data)
        except PartTableError:
            logger.warning("old part names: the %s of %s wasn't read", FILE,
                           _owner(meta))
            if any(new_name(m[0].decode(), parts)
                   for m in re.finditer(rb"CD_[A-Za-z0-9_]+(?=\0)", data)):
                # its rows keep the old names, so the prefabs do too
                return entries, [_unread(_owner(meta), FILE)]
            continue
        pieces.update(row[0].lower() for row in tables[i].rows)

    by_mod: dict[str, dict[str, str]] = {}
    told: set[str] = set()      # prefabs that have today's names now
    stuck: set[str] = set()     # prefabs that still have an old one
    used = _used(game_dir, entries)
    fine = {_piece(entries[i][1]) for i in used - set(prefabs)}
    for i in prefabs:
        data, meta = entries[i]
        file = str(meta.get("entry_path") or "").rsplit("/", 1)[-1]
        key = _piece(meta)
        try:
            new, names = rename_prefab(data, parts)
            left = any(new_name(n, parts) for _at, n in read_prefab(new).names)
        except PrefabError as why:
            # a few files that are no piece of a character do have such names
            new, names = data, {}
            left = key in pieces and _has_old(data, parts)
            logger.info("old part names: %s wasn't read: %s", file, why)
        if i in used:
            (stuck if left else fine).add(key)
        if left:
            if i in used:
                msgs.append(_unread(_owner(meta), file))
        elif names:
            # without the mark of the mod's own bytes, which the overlay
            # keeps packed copies by
            out[i] = (new, {k: v for k, v in meta.items()
                            if k not in ("delta_hash", "delta_path")})
            if i in used:
                by_mod.setdefault(_owner(meta), {}).update(names)
                told.add(key)
            logger.info("old part names: %s: %s", file, names)
    for i, was in tables.items():
        data, meta = entries[i]
        table, rows = rename_rows(was, parts, stuck - fine)
        if not rows:
            continue
        out[i] = (serialize_part_table(table), meta)
        logger.info("old part names: %s: %s", FILE, rows)
        for prefab, names in rows.items():
            if prefab not in told:
                by_mod.setdefault(_row_owner(meta, prefab), {}).update(names)
    return out, [_said(m, n) for m, n in by_mod.items()] + msgs
