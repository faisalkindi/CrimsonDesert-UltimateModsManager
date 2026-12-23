"""Which cards of the mod list came out of one mod's archive.

An archive can hold more than one thing CDUMM keeps on a card of its own:
an overlay (or an archive pack) and a ``.field.json``, several
``.field.json`` files, a byte-patch JSON next to an archive. The first one
is the mod's card (the primary), the others are its companions.

Without a record of that, an update of the mod reused the primary's card
and added every companion again. ``mod_companions`` keeps, for each
primary, the files whose cards came with it, so an update finds them:

* ``kind``: ``f3`` (a ``.field.json``), ``json`` (a byte-patch JSON) or
  ``files`` (loose game files);
* ``file``: the file's path in the archive;
* ``mod_id``: its card. The primary's own id where the primary itself came
  from that file. NULL once the user has removed the card: an update then
  leaves it out instead of bringing it back;
* ``refused``: 1 for a file that couldn't be imported and has no card.

Nothing here commits.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

F3, JSON, FILES = "f3", "json", "files"


@dataclass
class _Row:
    kind: str
    file: str
    title: str
    mod_id: int | None
    refused: bool = False


@dataclass
class Claim:
    """What an update does with one file of the new version."""

    mod_id: int | None = None   #: the card to update; None: a new card
    removed: bool = False       #: the user removed its card
    old_file: str | None = None  #: the name it was recorded under


def _norm(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _base(file: str) -> str:
    return file.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _rows(db, primary_id: int | None) -> list[_Row]:
    if primary_id is None:
        return []
    try:
        return [_Row(k, f, t or "", m, bool(r))
                for k, f, t, m, r in db.connection.execute(
                    "SELECT kind, file, title, mod_id, refused "
                    "FROM mod_companions WHERE primary_id = ? "
                    "ORDER BY kind, file", (primary_id,)).fetchall()]
    except Exception as e:  # noqa: BLE001 - never costs an import
        logger.debug("companions of mod %s not read: %s", primary_id, e)
        return []


def _pair(old: list[_Row], new: list[tuple[str, str]]) -> dict[str, _Row]:
    """The old row for each new ``(file, title)``: the same path, else the
    same file name, else the same title, else the only one left of each
    (a file renamed with its version number). A name or title that several
    share pairs nothing."""
    out: dict[str, _Row] = {}
    left_old, left_new = list(old), list(new)

    def match(key_old: Callable[[_Row], str],
              key_new: Callable[[tuple[str, str]], str]) -> None:
        olds: dict[str, list[_Row]] = {}
        news: dict[str, list[tuple[str, str]]] = {}
        for r in left_old:
            olds.setdefault(key_old(r), []).append(r)
        for n in left_new:
            news.setdefault(key_new(n), []).append(n)
        for key, ns in news.items():
            rs = olds.get(key, [])
            if key and len(ns) == 1 and len(rs) == 1:
                out[ns[0][0]] = rs[0]
                left_old.remove(rs[0])
                left_new.remove(ns[0])

    match(lambda r: r.file.lower(), lambda n: n[0].lower())
    match(lambda r: _base(r.file), lambda n: _base(n[0]))
    match(lambda r: _norm(r.title), lambda n: _norm(n[1]))
    if len(old) == len(new) == len(left_old) == len(left_new) == 1:
        out[left_new[0][0]] = left_old[0]
    return out


def _adopt_unrecorded(db, primary_id: int, kind: str,
                      files: list[tuple[str, str]],
                      names: Iterable[str]) -> dict[str, int]:
    """Cards an import made before CDUMM recorded companions. They were
    added right after the primary, from a Format 3 file with the same
    title, under the primary's name or their own title. Only such a card
    is taken for a companion; anything less certain stays alone."""
    if kind != F3 or not files:
        return {}
    try:
        taken = {m for (m,) in db.connection.execute(
            "SELECT mod_id FROM mod_companions WHERE mod_id IS NOT NULL"
        ).fetchall()}
        rows = db.connection.execute(
            "SELECT id, name, json_source FROM mods WHERE id > ? AND id <= ? "
            "AND json_source IS NOT NULL AND json_source != '' ORDER BY id",
            (primary_id, primary_id + len(files))).fetchall()
    except Exception as e:  # noqa: BLE001
        logger.debug("unrecorded companions of %s not read: %s", primary_id, e)
        return {}
    known = {_norm(n) for n in names}
    out: dict[str, int] = {}
    for mid, name, source in rows:
        title = _norm(f3_title(Path(source)))
        if mid in taken or not title:
            continue
        same = [f for f, t in files if _norm(t) == title and f not in out]
        if len(same) == 1 and _norm(name) in known | {title}:
            out[same[0]] = mid
    return out


def f3_title(path: Path) -> str:
    """The title a Format 3 file gives itself ('' when it has none)."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            return _doc_title(json.load(f))
    except (OSError, ValueError, AttributeError):
        return ""


def _doc_title(doc: dict) -> str:
    info = doc.get("modinfo")
    info = info if isinstance(info, dict) else {}
    return str(info.get("title") or info.get("name")
               or doc.get("title") or doc.get("name") or "")


def _claim_of(row: _Row) -> Claim:
    return Claim(row.mod_id, row.mod_id is None and not row.refused, row.file)


def claim(db, primary_id: int | None, kind: str,
          files: list[tuple[str, str]],
          names: Iterable[str] = ()) -> dict[str, Claim]:
    """A :class:`Claim` for each ``(file, title)`` of the new version.
    ``names``: what the primary is or was called, for cards imported
    before companions were recorded."""
    out = {f: Claim() for f, _t in files}
    if primary_id is None or not files:
        return out
    old = [r for r in _rows(db, primary_id)
           if r.kind == kind and r.mod_id != primary_id]
    if old:
        for file, row in _pair(old, files).items():
            out[file] = _claim_of(row)
        return out
    for file, mid in _adopt_unrecorded(
            db, primary_id, kind, files, names).items():
        out[file] = Claim(mid)
    return out


@dataclass
class Place:
    """Where the files of a new version go that is made of ``.field.json``
    files, or of byte patches, alone."""

    main: str | None                 #: the one for the mod's own card
    claims: dict[str, Claim] = field(default_factory=dict)  #: the others


def _own_row(db, primary_id: int, rows: list[_Row], kind: str) -> _Row | None:
    """The row of the file the primary's own card came from. Where it isn't
    recorded (a mod of one file), the title in the card's file tells."""
    for r in rows:
        if r.kind == kind and r.mod_id == primary_id:
            return r
    try:
        row = db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?",
            (primary_id,)).fetchone()
        if not (row and row[0]):
            return None
        with open(row[0], encoding="utf-8-sig") as f:
            doc = json.load(f)
        if (doc.get("format") == 3) != (kind == F3):
            return None
        return _Row(kind, "", f3_title(Path(row[0])), primary_id)
    except Exception as e:  # noqa: BLE001 - then the file isn't known
        logger.debug("own file of mod %s not known: %s", primary_id, e)
        return None


def place(db, primary_id: int | None, kind: str,
          files: list[tuple[str, str]], names: Iterable[str] = ()) -> Place:
    """Which card of mod ``primary_id`` each ``(file, title)`` of its new
    version updates. ``main`` is None when the file of the mod's own card
    is gone and every other has a card of its own: none of them may be
    written over the mod's."""
    if primary_id is None or not files:
        return Place(files[0][0] if files else None,
                     {f: Claim() for f, _t in files[1:]})
    rows = [r for r in _rows(db, primary_id) if r.kind == kind]
    own = _own_row(db, primary_id, rows, kind)
    others = [r for r in rows if r.mod_id != primary_id]
    found = _pair(others + ([own] if own else []), files)
    main = next((f for f, r in found.items() if r is own), None)
    if main is None:
        # A file no card is known for replaces the mod's own, as when the
        # author renamed it; not where the mod's card holds something else.
        main = next((f for f, _t in files if f not in found), None)
        if others and own is None:
            main = None
    rest = [(f, t) for f, t in files if f != main]
    if others:
        claims = {f: _claim_of(found[f]) if f in found else Claim()
                  for f, _t in rest}
    else:
        claims = claim(db, primary_id, kind, rest, names)
    if main is None and claims and all(c.removed for c in claims.values()):
        # Nothing but what the user once removed: they want it back.
        for c in claims.values():
            c.removed = False
    return Place(main, claims)


def has_companions(db, primary_id: int | None) -> bool:
    """Whether other cards came with the mod's."""
    return any(r.mod_id != primary_id for r in _rows(db, primary_id))


def record(db, primary_id: int | None, kind: str, file: str, title: str,
           mod_id: int | None, old_file: str | None = None, *,
           refused: bool = False) -> None:
    """Note that ``file`` of the primary's archive is on card ``mod_id``,
    or, with ``refused``, that it couldn't be imported and has none."""
    if primary_id is None or (mod_id is None and not refused):
        return
    try:
        if old_file is not None and old_file != file:
            db.connection.execute(
                "DELETE FROM mod_companions WHERE primary_id = ? AND "
                "kind = ? AND file = ?", (primary_id, kind, old_file))
        db.connection.execute(
            "INSERT OR REPLACE INTO mod_companions "
            "(primary_id, kind, file, title, mod_id, refused) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (primary_id, kind, file, title, mod_id, int(mod_id is None)))
    except Exception as e:  # noqa: BLE001 - the card itself is imported
        logger.warning("companion %s of mod %s not recorded: %s",
                       file, primary_id, e)


def switch_off_unshipped(db, primary_id: int | None,
                         shipped: set[tuple[str, str]]) -> list[str]:
    """Disable the companions whose file the new version no longer has
    (``shipped``: the ``(kind, file)`` pairs it has). The cards stay, for
    the user to remove. Returns the names of those that were on."""
    off = []
    for r in _rows(db, primary_id):
        if r.mod_id is None or r.mod_id == primary_id \
                or (r.kind, r.file) in shipped:
            continue
        row = db.connection.execute(
            "SELECT name, enabled FROM mods WHERE id = ?",
            (r.mod_id,)).fetchone()
        if row and row[1]:
            db.connection.execute(
                "UPDATE mods SET enabled = 0 WHERE id = ?", (r.mod_id,))
            off.append(row[0])
    return off


def primary_of(db, mod_id: int) -> int:
    """The mod card ``mod_id`` came with, or ``mod_id`` itself."""
    try:
        row = db.connection.execute(
            "SELECT primary_id FROM mod_companions WHERE mod_id = ? "
            "ORDER BY primary_id = mod_id DESC LIMIT 1",
            (mod_id,)).fetchone()
        return int(row[0]) if row else mod_id
    except Exception as e:  # noqa: BLE001
        logger.debug("primary of mod %s not read: %s", mod_id, e)
        return mod_id


def drop_parts(path: Path) -> tuple[list[tuple[str, str, str]], bool] | None:
    """What a drop holds: ``(kind, file, title)`` of its JSON patches, and
    whether there are game files too. None when it can't be listed."""
    names: list[str] = []
    jsons: dict[str, bytes] = {}

    def wanted(name: str) -> bool:
        return (name.lower().endswith(".json") and _base(name) not in
                ("mod.json", "manifest.json", "modinfo.json"))

    try:
        suffix = path.suffix.lower()
        if path.is_dir():
            for p in sorted(path.rglob("*")):
                if p.is_file():
                    names.append(p.relative_to(path).as_posix())
                    if wanted(names[-1]):
                        jsons[names[-1]] = p.read_bytes()
        elif suffix == ".json":
            names, jsons = [path.name], {path.name: path.read_bytes()}
        elif suffix == ".zip":
            import zipfile
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if not n.endswith("/")]
                jsons = {n: z.read(n) for n in names if wanted(n)}
        elif suffix == ".7z":
            import py7zr
            from py7zr.io import BytesIOFactory
            with py7zr.SevenZipFile(path) as z:
                names = [i.filename for i in z.list() if not i.is_directory]
                want = [n for n in names if wanted(n)]
                if want:
                    made = BytesIOFactory(256 * 1024 * 1024)
                    z.extract(targets=want, factory=made)
                    for name, buf in made.products.items():
                        buf.seek(0)
                        jsons[name.replace("\\", "/")] = buf.read()
        else:
            return None
    except Exception as e:  # noqa: BLE001 - the importer reports it
        logger.debug("%s not listed: %s", path, e)
        return None
    parts = []
    for name, data in jsons.items():
        try:
            doc = json.loads(data.decode("utf-8-sig"))
        except ValueError:
            doc = None
        if isinstance(doc, dict) and (doc.get("format") == 3
                                      or doc.get("patches")):
            parts.append((F3 if doc.get("format") == 3 else JSON, name,
                          _doc_title(doc)))
        elif name.lower().endswith(".field.json"):
            parts.append((F3, name, ""))
    people = (".json", ".txt", ".md", ".pdf", ".png", ".jpg", ".jpeg",
              ".gif", ".webp", ".url", ".rtf", ".log", ".ini", ".nfo",
              ".asi", ".addon64", ".dll")
    return parts, any(
        not n.lower().endswith(people) and "__macosx/" not in n.lower()
        for n in names)


def update_target(db, mod_id: int, path: Path,
                  named: Iterable[int] = ()) -> int | None:
    """The card a drop that carries the name of card ``mod_id`` updates.

    The whole archive updates the mod its cards came with. One file of it,
    dropped by itself, updates only the card that file is on, since
    replacing the mod would take its other parts away. None when that card
    is gone (the user removed it) or none is known: the file is then a mod
    of its own. ``named``: every card the drop's name fits."""
    primary = primary_of(db, mod_id)
    rows = _rows(db, primary)
    if all(r.mod_id == primary for r in rows):
        return primary
    parts = drop_parts(path)
    if parts is None:
        return primary if primary in set(named) else mod_id
    jsons, game_files = parts
    own = next((r for r in rows if r.mod_id == primary), None)
    if not jsons:
        files_card = any(r.kind == FILES and r.mod_id == mod_id for r in rows)
        return mod_id if files_card else primary
    if len(jsons) > 1 or (game_files and own is None):
        return primary
    kind, name, title = jsons[0]
    row = _pair([r for r in rows if r.kind == kind],
                [(name, title)]).get(name)
    if row is not None:
        return row.mod_id
    if mod_id != primary:
        return mod_id
    return primary if own is not None else None


@dataclass
class HandOver:
    """What :func:`hand_over` did."""

    #: the old primary's on/off state, place and folder belong on the new
    #: primary (else they went elsewhere, or it has some already)
    state_goes_on: bool = True
    #: the old primary's file was refused in the new version, so its card
    #: has to stay
    keep_old: bool = False
    kept: list[str] = field(default_factory=list)  #: cards that stay
    off: list[str] = field(default_factory=list)   #: cards switched off


def hand_over(db, old_primary: int, new_primary: int,
              remove: Callable[[int], object],
              names: Iterable[str] = ()) -> HandOver:
    """Before ``old_primary`` is removed for ``new_primary``, the same mod
    imported anew: give each new card the place in the list, the on/off
    state and the folder of the old card with the same file, and ``remove``
    that one. A companion the user had removed comes back switched off.
    One the new version has no file for is switched off, one whose new
    file was refused stays as it is."""
    out = HandOver()
    con = db.connection
    # A card that came with another mod's archive and is updated by itself
    # still belongs to that mod.
    con.execute("UPDATE mod_companions SET mod_id = ?, refused = 0 "
                "WHERE mod_id = ? AND primary_id != ?",
                (new_primary, old_primary, old_primary))
    new_rows, old_rows = _rows(db, new_primary), _rows(db, old_primary)
    pairs: list[tuple[_Row | None, _Row]] = []
    for kind in (F3, JSON, FILES):
        by_file = {r.file: r for r in new_rows if r.kind == kind}
        new = [(r.file, r.title) for r in by_file.values()]
        old = [r for r in old_rows
               if r.kind == kind and r.mod_id != old_primary]
        own = _own_row(db, old_primary, old_rows, kind)
        found = _pair(old + ([own] if own else []), new)
        pairs += [(by_file[f], r) for f, r in found.items()]
        if old:
            pairs += [(None, r) for r in old
                      if not any(r is x for x in found.values())]
        else:
            pairs += [(by_file[f], _Row(kind, f, "", mid)) for f, mid in
                      _adopt_unrecorded(
                          db, old_primary, kind,
                          [n for n in new if n[0] not in found],
                          names).items()]
    given: set[int] = set()
    own_went = False
    for new_row, old_row in pairs:
        if old_row.mod_id is None:
            continue
        state = con.execute(
            "SELECT name, enabled, priority, group_id FROM mods "
            "WHERE id = ?", (old_row.mod_id,)).fetchone()
        if state is None:
            continue
        is_own = old_row.mod_id == old_primary
        if new_row is None:
            con.execute(
                "UPDATE mods SET enabled = 0 WHERE id = ?", (old_row.mod_id,))
            if state[1]:
                out.off.append(state[0])
        elif new_row.mod_id is None:
            record(db, new_primary, old_row.kind, new_row.file,
                   old_row.title or new_row.title, old_row.mod_id)
            own_went |= is_own
            out.keep_old |= is_own
            out.kept.append(next(iter(names), state[0]) if is_own
                            else state[0])
        else:
            given.add(new_row.mod_id)
            if is_own and new_row.mod_id == new_primary:
                continue
            con.execute(
                "UPDATE mods SET enabled = ?, priority = ?, group_id = ? "
                "WHERE id = ?", (*state[1:], new_row.mod_id))
            if is_own:
                own_went = True
                continue
            if new_row.mod_id == new_primary:
                out.state_goes_on = False
            con.commit()
            remove(old_row.mod_id)
    if own_went and new_primary not in given and any(
            r.mod_id == new_primary for r in new_rows):
        # The new primary is a file the old version didn't have.
        out.state_goes_on = False
    if out.keep_old:
        con.execute("DELETE FROM mod_companions WHERE primary_id = ?",
                    (old_primary,))
    con.commit()
    return out
