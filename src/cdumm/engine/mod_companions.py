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
* ``refused``: 1 for a file that couldn't be imported and has no card;
* ``switched_off``: 1 while CDUMM keeps the card off because a version of
  the mod had no file for it. It goes on again with a version that has.

Removing the primary's card hands its rows to the next card of the mod
(:func:`hand_on`).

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
#: the row that says CDUMM switched the primary's card off where that came
#: from none of these (an overlay, a pack); _rows leaves it out
_MAIN = "main"


@dataclass
class _Row:
    kind: str
    file: str
    title: str
    mod_id: int | None
    refused: bool = False
    switched_off: bool = False

    @property
    def removed(self) -> bool:
        """The user removed the file's card."""
        return self.mod_id is None and not self.refused


@dataclass
class Claim:
    """What an update does with one file of the new version."""

    mod_id: int | None = None   #: the card to update; None: a new card
    removed: bool = False       #: the user removed its card
    old_file: str | None = None  #: the name it was recorded under
    #: a new card, while cards of the old version are left that no file of
    #: the new one is known for: this file may belong to one of them
    unsure: bool = False
    #: the card's part and this one, where nothing but being the only file
    #: of their kind says they are the same (:func:`replace_part`)
    replaces: tuple[str, str] | None = None


def _norm(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _base(file: str) -> str:
    return file.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _plain(text: str) -> str:
    """``text`` without its version number, as the card names are made."""
    from cdumm.engine.import_handler import prettify_mod_name
    if text.lower().endswith(".field.json"):
        text = text[:-len(".field.json")]
    return _norm(prettify_mod_name(text)) if text else ""


def _rows(db, primary_id: int | None) -> list[_Row]:
    if primary_id is None:
        return []
    try:
        return [_Row(k, f, t or "", m, bool(r), bool(o))
                for k, f, t, m, r, o in db.connection.execute(
                    "SELECT kind, file, title, mod_id, refused, switched_off "
                    "FROM mod_companions WHERE primary_id = ? AND kind != ? "
                    "ORDER BY kind, file", (primary_id, _MAIN)).fetchall()]
    except Exception as e:  # noqa: BLE001 - never costs an import
        logger.debug("companions of mod %s not read: %s", primary_id, e)
        return []


def _pair(old: list[_Row], new: list[tuple[str, str]],
          guessed: set[str] | None = None) -> dict[str, _Row]:
    """The old row for each new ``(file, title)``: the same path, else the
    same file name, else the same title, else either of them without its
    version number. The only file of the old version also goes with the only
    one of the new, whatever they are called; ``guessed`` gets that one. A
    name or title that several share pairs nothing, and neither does the
    order."""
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
    match(lambda r: _plain(_base(r.file)), lambda n: _plain(_base(n[0])))
    match(lambda r: _plain(r.title), lambda n: _plain(n[1]))
    # Where there were more, the one left over may be another part: putting
    # it on the old one's card would switch it on under the wrong name.
    if left_old and left_new and len(old) == len(new) == 1:
        out[left_new[0][0]] = left_old[0]
        if guessed is not None:
            guessed.add(left_new[0][0])
    return out


def _unmatched(old: list[_Row], found: dict[str, _Row]) -> list[_Row]:
    """The rows of ``old`` with a card that ``found`` has no file for."""
    return [r for r in old if r.mod_id is not None
            and not any(r is x for x in found.values())]


def _adopt_unrecorded(db, primary_id: int, kind: str,
                      files: list[tuple[str, str]],
                      names: Iterable[str]) -> dict[str, int]:
    """Cards an import made before CDUMM recorded companions. They were
    added right after the primary, from a Format 3 file with the same
    title, under the primary's name or their own title; a version number in
    any of these doesn't count. Only such a card is taken for a companion;
    anything less certain stays alone."""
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
    left = [(mid, name, f3_title(Path(source))) for mid, name, source in rows
            if mid not in taken]
    out: dict[str, int] = {}
    for key in (_norm, _plain):
        known = {key(n) for n in names if n}
        for mid, name, title in left:
            same = [f for f, t in files
                    if key(t) == key(title) and f not in out]
            if (mid not in out.values() and key(title) and len(same) == 1
                    and key(name) in known | {key(title)}):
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
    return Claim(row.mod_id, row.removed, row.file)


def _part_name(file: str, title: str) -> str:
    """What to call a part in a message: its title, else its file's name;
    '' for a card of several files."""
    return "" if file.startswith("*") else title or file.rsplit("/", 1)[-1]


def _swap(old: _Row, file: str, title: str) -> tuple[str, str] | None:
    names = _part_name(old.file, old.title), _part_name(file, title)
    return names if all(names) else None


def _claims(old: list[_Row], files: list[tuple[str, str]],
            found: dict[str, _Row], guessed: Iterable[str] = (),
            ) -> dict[str, Claim]:
    unsure = bool(_unmatched(old, found))
    out = {f: _claim_of(found[f]) if f in found else Claim(unsure=unsure)
           for f, _t in files}
    for f, t in files:
        if f in guessed and out[f].mod_id is not None:
            out[f].replaces = _swap(found[f], f, t)
    return out


def replace_part(db, have: Claim) -> str:
    """Once a different part went on the card of ``have``: the card gives
    up the old one's name, where it had that. Returns what to tell the
    user, or ''."""
    if have.mod_id is None or not have.replaces:
        return ""
    was, now = have.replaces
    row = db.connection.execute("SELECT name FROM mods WHERE id = ?",
                                (have.mod_id,)).fetchone()
    if row and _plain(row[0]) == _plain(was):
        db.connection.execute("UPDATE mods SET name = ? WHERE id = ?",
                              (now, have.mod_id))
        db.connection.commit()
    return f'"{was}" was replaced by "{now}" on the same card.'


def claim(db, primary_id: int | None, kind: str,
          files: list[tuple[str, str]],
          names: Iterable[str] = ()) -> dict[str, Claim]:
    """A :class:`Claim` for each ``(file, title)`` of the new version.
    ``names``: what the primary is or was called, for cards imported
    before companions were recorded."""
    out = {f: Claim() for f, _t in files}
    if primary_id is None or not files:
        return out
    # The game files can be on the primary's own card too, once the user has
    # removed the others.
    old = [r for r in _rows(db, primary_id) if r.kind == kind
           and (r.mod_id != primary_id or kind == FILES)]
    if old:
        guessed: set[str] = set()
        found = _pair(old, files, guessed)
        return _claims(old, files, found, guessed)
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
    #: one of the new files may be the one of the mod's own card, but which
    #: can't be told: that card stays as it is
    unsure: bool = False


def _own_row(db, primary_id: int, rows: list[_Row], kind: str) -> _Row | None:
    """The row of the file the primary's own card came from. Where it isn't
    recorded (a mod of one file), the title in the card's file tells."""
    for r in rows:
        if r.kind == kind and r.mod_id == primary_id:
            return r
    if kind == FILES:
        return None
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
    version updates. ``main`` is None when no file is known for the mod's
    own card and the mod has others: none of them may be written over it.
    The first file replaces the card of a mod that has only that one."""
    if primary_id is None or not files:
        return Place(files[0][0] if files else None,
                     {f: Claim() for f, _t in files[1:]})
    rows = [r for r in _rows(db, primary_id) if r.kind == kind]
    own = _own_row(db, primary_id, rows, kind)
    others = [r for r in rows if r.mod_id != primary_id]
    guessed: set[str] = set()
    found = _pair(others + ([own] if own else []), files, guessed)
    main = next((f for f, r in found.items() if r is own), None)
    unsure = False
    if main is None:
        new = next((f for f, _t in files if f not in found), None)
        if others:
            unsure = own is not None and new is not None
        else:
            main = new
    rest = [(f, t) for f, t in files if f != main]
    if others:
        claims = _claims(others, rest, found, guessed)
        for c in claims.values():
            c.unsure |= unsure and c.old_file is None
    else:
        claims = claim(db, primary_id, kind, rest, names)
    if main is None and claims and all(c.removed for c in claims.values()):
        # Nothing but what the user once removed: they want it back.
        for c in claims.values():
            c.removed = False
    return Place(main, claims, unsure)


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
        # A card comes from one file; the one it came from before is gone.
        db.connection.execute(
            "DELETE FROM mod_companions WHERE primary_id = ? AND kind = ? "
            "AND mod_id = ?", (primary_id, kind, mod_id))
        db.connection.execute(
            "INSERT OR REPLACE INTO mod_companions "
            "(primary_id, kind, file, title, mod_id, refused) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (primary_id, kind, file, title, mod_id, int(mod_id is None)))
    except Exception as e:  # noqa: BLE001 - the card itself is imported
        logger.warning("companion %s of mod %s not recorded: %s",
                       file, primary_id, e)


def _switch_off(db, mod_id: int) -> str | None:
    """Disable card ``mod_id`` until a version has its file again. Returns
    its name if it was on."""
    con = db.connection
    row = con.execute("SELECT name, enabled FROM mods WHERE id = ?",
                      (mod_id,)).fetchone()
    if not (row and row[1]):
        return None
    con.execute("UPDATE mods SET enabled = 0 WHERE id = ?", (mod_id,))
    if not con.execute("UPDATE mod_companions SET switched_off = 1 "
                       "WHERE mod_id = ?", (mod_id,)).rowcount:
        con.execute("INSERT OR REPLACE INTO mod_companions (primary_id, kind, "
                    "file, mod_id, switched_off) VALUES (?, ?, '*main', ?, 1)",
                    (mod_id, _MAIN, mod_id))
    return row[0]


def _main_switched_off(db, primary_id: int) -> bool:
    return db.connection.execute(
        "SELECT 1 FROM mod_companions WHERE mod_id = ? AND kind = ? "
        "AND switched_off = 1", (primary_id, _MAIN)).fetchone() is not None


def settle_unshipped(db, primary_id: int, shipped: set[tuple[str, str]],
                     unsure: set[str], *, primary_gone: bool = False,
                     primary_unsure: bool = False
                     ) -> tuple[list[str], list[str]]:
    """Disable the cards of the mod whose file the new version no longer has
    (``shipped``: the ``(kind, file)`` pairs it has), the primary's own with
    ``primary_gone``. The cards stay, for the user to remove. Those of a
    kind in ``unsure``, where the new version has files no card is known
    for, stay on as well. Returns the names of the cards that were switched
    off, and of the ones that stay on though no file is known for them."""
    off: list[str] = []
    stay: list[str] = []
    rows = _rows(db, primary_id)
    if primary_gone and not any(
            r.mod_id == primary_id and (r.kind, r.file) in shipped
            for r in rows):
        name = None
        if primary_unsure:
            row = db.connection.execute("SELECT name FROM mods WHERE id = ?",
                                        (primary_id,)).fetchone()
            stay += [row[0]] if row else []
        else:
            name = _switch_off(db, primary_id)
        off += [name] if name else []
    for r in rows:
        if r.mod_id is None or r.mod_id == primary_id \
                or (r.kind, r.file) in shipped:
            continue
        if r.kind in unsure:
            row = db.connection.execute("SELECT name FROM mods WHERE id = ?",
                                        (r.mod_id,)).fetchone()
            stay += [row[0]] if row else []
        elif name := _switch_off(db, r.mod_id):
            off.append(name)
    return off, stay


@dataclass
class Before:
    """A mod's cards as they were before an update of it."""

    cards: set[int]              #: every card in the list
    enabled: bool                #: the state of the mod's own card
    priority: int
    group_id: int | None
    own: list[_Row]              #: the JSON file on it
    held_files: bool             #: it holds game files next to a JSON
    switched_off: set[int]       #: cards CDUMM keeps off


def before_update(db, primary_id: int, held_files: bool) -> Before | None:
    """Note the state of mod ``primary_id`` for :func:`settle_state`."""
    con = db.connection
    row = con.execute("SELECT enabled, priority, group_id FROM mods "
                      "WHERE id = ?", (primary_id,)).fetchone()
    if row is None:
        return None
    rows = _rows(db, primary_id)
    own = [r for r in (_own_row(db, primary_id, rows, k) for k in (F3, JSON))
           if r is not None]
    off = {r.mod_id for r in rows if r.switched_off and r.mod_id is not None}
    if _main_switched_off(db, primary_id):
        off.add(primary_id)
    return Before({i for (i,) in con.execute("SELECT id FROM mods")},
                  bool(row[0]), row[1], row[2], own, held_files, off)


def settle_state(db, primary_id: int, before: Before,
                 shipped: set[tuple[str, str]], main_updated: bool = False
                 ) -> tuple[list[str], list[str]]:
    """After an update of mod ``primary_id``: a new card that took over a
    file the mod's own card held gets that card's on/off state, priority
    and folder, and a card CDUMM had switched off goes on again where the
    new version has its file (``main_updated``: the mod's own has one that
    isn't a JSON or loose files). Returns the names of the cards switched on
    again, and, for a mod that is on, the files on new cards that are off."""
    con = db.connection
    rows = [r for r in _rows(db, primary_id) if r.mod_id is not None]
    new = [r for r in rows
           if r.mod_id not in before.cards and r.mod_id != primary_id]
    heirs: set[int] = set()
    for own in before.own:
        same = [r for r in rows if r.kind == own.kind]
        heir = _pair([own], [(r.file, r.title) for r in same])
        take = [r for r in same if r.file in heir]
        if not same:
            # The author changed the kind of JSON file.
            take = [r for r in new if r.kind in (F3, JSON)]
            take = take if len(take) == 1 else []
        heirs |= {r.mod_id for r in take if r in new}
    if before.held_files:
        heirs |= {r.mod_id for r in new if r.kind == FILES}
    for mod_id in heirs:
        con.execute("UPDATE mods SET enabled = ?, priority = ?, group_id = ? "
                    "WHERE id = ?", (int(before.enabled), before.priority,
                                     before.group_id, mod_id))
    back = [r.mod_id for r in rows if not r.switched_off
            and (r.kind, r.file) in shipped]
    if main_updated and _main_switched_off(db, primary_id):
        con.execute("DELETE FROM mod_companions WHERE mod_id = ? "
                    "AND kind = ?", (primary_id, _MAIN))
        back.insert(0, primary_id)
    again = []
    for mod_id in back:
        row = con.execute("SELECT name, enabled FROM mods WHERE id = ?",
                          (mod_id,)).fetchone()
        if mod_id in before.switched_off and row and not row[1]:
            con.execute("UPDATE mods SET enabled = 1 WHERE id = ?", (mod_id,))
            again.append(row[0])
    off = []
    if before.enabled:
        for r in new:
            row = con.execute("SELECT name, enabled FROM mods WHERE id = ?",
                              (r.mod_id,)).fetchone()
            if row and not row[1]:
                off.append(row[0] if r.file.startswith("*")
                           else r.file.rsplit("/", 1)[-1])
    return again, off


def hand_on(con, mod_id: int) -> None:
    """Before card ``mod_id`` is deleted: where it is the primary of a mod
    with other cards, the next of them becomes the primary, so an update
    still finds them all. The caller commits."""
    row = con.execute(
        "SELECT mod_id FROM mod_companions WHERE primary_id = ? "
        "AND mod_id IS NOT NULL AND mod_id != ? "
        "ORDER BY kind = ?, mod_id LIMIT 1",
        (mod_id, mod_id, FILES)).fetchone()
    if row:
        # Its own row goes along; deleting the card marks it removed.
        con.execute("UPDATE OR REPLACE mod_companions SET primary_id = ? "
                    "WHERE primary_id = ?", (row[0], mod_id))


def card_with(db, primary_id: int | None, kind: str) -> int | None:
    """The one card of mod ``primary_id`` with a file of ``kind``, or the
    mod's own where there is none or more than one."""
    cards = {r.mod_id for r in _rows(db, primary_id)
             if r.kind == kind and r.mod_id is not None}
    return cards.pop() if len(cards) == 1 else primary_id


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
    from cdumm import fork_policy

    parts = (drop_parts(path)
             if not fork_policy.enabled() or fork_policy.names_ok(path)
             else None)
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
    #: the old primary's card was off only because CDUMM switched it off
    switch_on: bool = False
    kept: list[str] = field(default_factory=list)  #: cards that stay
    off: list[str] = field(default_factory=list)   #: cards switched off
    #: cards that stay as they are: the new version has files no card is
    #: known for, and any of them may be theirs
    unsure: list[str] = field(default_factory=list)
    #: (old part, new part) where one took the other's place in the list
    replaced: list[tuple[str, str]] = field(default_factory=list)


def hand_over(db, old_primary: int, new_primary: int,
              remove: Callable[[int], object],
              names: Iterable[str] = (), *,
              held_files: bool = False) -> HandOver:
    """Before ``old_primary`` is removed for ``new_primary``, the same mod
    imported anew: give each new card the place in the list, the on/off
    state and the folder of the old card with the same file, and ``remove``
    that one. A companion the user had removed comes back switched off.
    One the new version has no file for is switched off, one whose new
    file was refused stays as it is, and so do those of which it can't be
    told which file is theirs. ``held_files``: the old primary held game
    files next to its JSON; a new card for these gets its state."""
    out = HandOver(switch_on=_main_switched_off(db, old_primary))
    con = db.connection
    # A card that came with another mod's archive and is updated by itself
    # still belongs to that mod.
    con.execute("UPDATE mod_companions SET mod_id = ?, refused = 0 "
                "WHERE mod_id = ? AND primary_id != ?",
                (new_primary, old_primary, old_primary))
    new_rows, old_rows = _rows(db, new_primary), _rows(db, old_primary)
    # A mod of one card is replaced whatever its files are called now.
    alone = all(r.mod_id in (None, old_primary) for r in old_rows)
    stay: list[_Row] = []
    pairs: list[tuple[_Row | None, _Row]] = []
    for kind in (F3, JSON, FILES):
        by_file = {r.file: r for r in new_rows if r.kind == kind}
        new = [(r.file, r.title) for r in by_file.values()]
        old = [r for r in old_rows
               if r.kind == kind and r.mod_id != old_primary]
        own = _own_row(db, old_primary, old_rows, kind)
        every = old + ([own] if own else [])
        guessed: set[str] = set()
        found = _pair(every, new, guessed)
        out.replaced += [
            names for f in guessed if not alone and found[f] is not own
            and found[f].mod_id and by_file[f].mod_id
            and (names := _swap(found[f], f, by_file[f].title))]
        pairs += [(by_file[f], r) for f, r in found.items()]
        if not alone and len(found) < len(new):
            stay += _unmatched(every, found)
        elif old:
            pairs += [(None, r) for r in _unmatched(old, found)]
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
            record(db, new_primary, old_row.kind, old_row.file, old_row.title,
                   old_row.mod_id)
            if _switch_off(db, old_row.mod_id):
                out.off.append(state[0])
            elif old_row.switched_off:
                con.execute("UPDATE mod_companions SET switched_off = 1 "
                            "WHERE mod_id = ?", (old_row.mod_id,))
        elif new_row.mod_id is None:
            record(db, new_primary, old_row.kind, new_row.file,
                   old_row.title or new_row.title, old_row.mod_id)
            own_went |= is_own
            out.keep_old |= is_own
            out.kept.append(next(iter(names), state[0]) if is_own
                            else state[0])
        else:
            given.add(new_row.mod_id)
            if old_row.switched_off:
                state = (state[0], 1, *state[2:])
            if is_own and new_row.mod_id == new_primary:
                out.switch_on |= old_row.switched_off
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
    for r in stay:
        row = con.execute("SELECT name FROM mods WHERE id = ?",
                          (r.mod_id,)).fetchone()
        if row is None:
            continue
        is_own = r.mod_id == old_primary
        out.unsure.append(next(iter(names), row[0]) if is_own else row[0])
        if is_own:
            out.keep_old, out.state_goes_on = True, False
        # The next version may tell.
        record(db, new_primary, r.kind, r.file or f"{r.title}.json", r.title,
               r.mod_id)
    if held_files and not any(r.kind == FILES for r in old_rows):
        for r in new_rows:
            if r.kind == FILES and r.mod_id not in (None, new_primary):
                con.execute(
                    "UPDATE mods SET (enabled, priority, group_id) = "
                    "(SELECT enabled, priority, group_id FROM mods "
                    "WHERE id = ?) WHERE id = ?", (old_primary, r.mod_id))
    # All of them are the new primary's now.
    con.execute("DELETE FROM mod_companions WHERE primary_id = ?",
                (old_primary,))
    con.commit()
    return out
