"""The mod maker's edits: keep them, say them, check them, and turn them
into one Format 3 mod.

Qt-free. A :class:`Draft` holds what the user changed on the records of a
``mod_maker_data.Catalog`` (settings, rows removed, things added), gives
each record with those changes in it, lists them as sentences, and saves
itself to a small file so closing CDUMM loses nothing.

:func:`check` runs every edit through the engine Apply uses
(``format3_207.dry_run``) on the vanilla tables, reads the built records
back and compares them with what was asked, and does the same with the DLC
copies of the tables, replaying the change on them the way Apply does. A
change to a row both hold is made in both; one to what only the DLC has is
marked for its copy (``"dlc": true`` in ``where``) or, for a whole record,
routed there by the engine. A mod is only made
(:func:`make_mod`) or saved (:func:`save_file`) when nothing was refused,
so it never does part of what the list of changes says.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import logging
import os
import shutil
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cdumm.engine import table_codec_206 as C
from cdumm.engine.mod_maker_data import (
    BOTH,
    BUY,
    ITEM_CARD,
    ITEMS,
    KINDS,
    LOOT,
    NEW_RATE,
    SELL,
    SHOP_SECTIONS,
    SHOPS,
    STEMS,
    BadValue,
    Card,
    Catalog,
    LoadCancelled,
    MakerError,
    RecordModel,
    Row,
    Section,
    Setting,
    check_value,
    dlc_note,
    parse_text,
    table_rows,
)
from cdumm.engine.table_lazy_206 import LazyTable

logger = logging.getLogger(__name__)

__all__ = ["Change", "CheckResult", "Draft", "Made", "Refusal", "Refused",
           "check", "default_draft_path", "file_path", "install_blocker",
           "load_draft", "make_mod", "make_mod_in_worker", "save_draft",
           "save_file", "suggested_filename", "to_format3"]

DRAFT_VERSION = 1
SET, REMOVE, ADD = "set", "remove", "add"

#: Format 3 field of an item's settings that have a card; the ones under
#: More settings are named by their field.
_ITEM_FIELDS = {"stack": "_maxStackCount", "durability": "_maxEndurance",
                "cooldown": "cooltime",
                "charges": "max_charged_useable_count"}
_ROW_FIELDS = {"stock": "raw_c", "rate": "rates", "fewest": "min_value",
               "most": "max_value"}
_NEW_VALUES: dict[str, dict[str, int]] = {
    SHOPS: {"stock": 1}, LOOT: {"rate": NEW_RATE, "fewest": 1, "most": 1}}


@dataclass
class _Edit:
    what: str
    kind: str
    key: int
    card: str
    name: str = ""                     # SET: the setting
    value: int = 0                     # SET: the stored value
    item: int = 0                      # ADD: the item's key
    side: str = ""                     # ADD to a shop
    values: dict[str, int] = field(default_factory=dict)   # ADD
    text: str = ""                     # the sentence, for an edit gone stale

    @property
    def id(self) -> str:
        tail = {SET: self.name, REMOVE: "-", ADD: "+"}[self.what]
        return f"{self.kind}/{self.key}/{self.card}/{tail}"


@dataclass(frozen=True)
class Change:
    """One line of the list of changes."""

    id: str
    text: str
    kind: str
    key: int
    card: str
    what: str
    #: the item, shop, list or row isn't in this game version
    stale: bool = False


def _unit(s: Setting) -> str:
    return s.unit if s.unit == "%" else f" {s.unit}" if s.unit else ""


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


class Draft:
    """The user's edits. Not thread-safe: give :meth:`copy` to a worker."""

    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.name = ""
        #: what went wrong when it was read back from its file, or ""
        self.problem = ""
        #: the mod these edits were made into, which making them again
        #: updates: (its id, the file CDUMM keeps of it)
        self.made: tuple[int, str] | None = None
        #: its file while that couldn't be opened: it is set aside before
        #: anything is written there. Copies share the list.
        self.unread: list[Path] = []
        #: (kind, key) -> the record's edits by their id
        self._edits: dict[tuple[str, int], dict[str, _Edit]] = {}
        #: the sentences of each record's edits, until it is edited
        self._told: dict[tuple[str, int], list[Change]] = {}

    def _get(self, e: _Edit) -> _Edit | None:
        return self._edits.get((e.kind, e.key), {}).get(e.id)

    def _put(self, e: _Edit) -> None:
        self._edits.setdefault((e.kind, e.key), {})[e.id] = e
        self._told.pop((e.kind, e.key), None)

    def _drop(self, kind: str, key: int, edit_id: str) -> None:
        self._told.pop((kind, key), None)
        mine = self._edits.get((kind, key), {})
        mine.pop(edit_id, None)
        if not mine:
            self._edits.pop((kind, key), None)

    def copy(self) -> Draft:
        out = Draft(self.catalog)
        out.name = self.name
        out.made, out.unread = self.made, self.unread
        out._edits = copy.deepcopy(self._edits)
        out._told = dict(self._told)
        return out

    # -- reading --------------------------------------------------------

    def view(self, kind: str, key: int) -> RecordModel | None:
        """The record with the edits in it: removed rows stay, marked
        ``removed``, and added ones come last on their side. The note on
        what is marked DLC counts them too."""
        base = self.catalog.record(kind, key)
        mine = list(self._edits.get((kind, key), {}).values())
        if base is None or not mine:
            return base
        sets = {(e.card, e.name): e.value for e in mine if e.what == SET}
        gone = {e.card for e in mine if e.what == REMOVE}

        def edited(card: str, settings: Iterable[Setting]
                   ) -> tuple[Setting, ...]:
            return tuple(replace(s, value=sets.get((card, s.name), s.value))
                         for s in settings)

        added: dict[str, list[Card]] = {}
        for e in mine:
            if e.what == ADD:
                card = self.catalog.row_card(
                    kind, e.card, Row(0, e.item, e.side, e.values), added=True)
                added.setdefault(e.side, []).append(card)
        sections = []
        for sec in base.sections:
            cards = tuple(replace(c, settings=edited(c.id, c.settings),
                                  removed=c.id in gone) for c in sec.cards)
            sections.append(replace(
                sec, cards=cards + tuple(added.pop(sec.side, ()))))
        for side, cards in added.items():
            sections.insert(0, Section(dict(SHOP_SECTIONS)[side],
                                       tuple(cards), side))
        out = replace(base, sections=tuple(sections),
                      more=edited(ITEM_CARD, base.more))
        if kind != ITEMS and base.in_base:
            before = dlc_note(base.cards)
            out = replace(out, notes=(
                *(n for n in base.notes if n not in before),
                *dlc_note(out.cards)))
        return out

    def changed_keys(self, kind: str) -> set[int]:
        """The records of ``kind`` with a change (to mark in the list)."""
        return {key for k, key in self._edits if k == kind}

    def _live_of(self, kind: str, key: int) -> list[_Edit]:
        """The record's edits that count: a setting of a removed row
        doesn't (it comes back when the removal is undone)."""
        mine = self._edits.get((kind, key), {}).values()
        gone = {e.card for e in mine if e.what == REMOVE}
        return [e for e in mine if e.what != SET or e.card not in gone]

    def _live(self) -> list[_Edit]:
        return [e for at in self._edits for e in self._live_of(*at)]

    def __len__(self) -> int:
        return len(self._live())

    def changes(self) -> list[Change]:
        """Every change as a sentence, the changes of one item, shop or
        list together."""
        out = []
        for at in self._edits:
            if at not in self._told:
                self._told[at] = self._tell(*at)
            out += self._told[at]
        return out

    def _tell(self, kind: str, key: int) -> list[Change]:
        m = self.view(kind, key)
        out = []
        for e in self._live_of(kind, key):
            text = self._sentence(e, m)
            stale = text is None
            if text is None:
                text = e.text or "A change to something this game version " \
                                 "doesn't have"
            out.append(Change(e.id, text, e.kind, e.key, e.card, e.what,
                              stale))
        return out

    def _sentence(self, e: _Edit, m: RecordModel | None) -> str | None:
        card = m.card(e.card) if m is not None else None
        if m is None or card is None:
            return None
        where = m.title
        if e.kind != ITEMS:
            where += f", {card.title}"
            if internal := m.told_apart(card):
                where += f" ({internal})"
            if "#" in e.card:
                where += f" ({e.card.rpartition('#')[2]})"
        if e.what == REMOVE:
            return f"{where}: removed"
        if e.what == ADD:
            if self.catalog.entry(ITEMS, e.item) is None:
                return None
            v = {s.name: f"{s.text}{_unit(s)}" for s in card.settings}
            return f"{where}: added, " + (
                f"{v['stock']} in stock" if e.kind == SHOPS else
                f"drop rate {v['rate']}, {v['fewest']} to {v['most']}")
        s = m.setting(e.card, e.name)
        if s is None:
            return None
        return (f"{where}: {_lower_first(s.label)} {s.original_text} \u2192 "
                f"{s.text}{_unit(s)}")

    # -- editing --------------------------------------------------------

    def _need(self, kind: str, key: int, card: str, name: str = ""
              ) -> tuple[Card, Setting | None]:
        m = self.view(kind, key)
        got = m.card(card) if m is not None else None
        s = m.setting(card, name) if m is not None and name else None
        if got is None or (name and s is None):
            raise MakerError("That isn't in this game version's data.")
        return got, s

    def set(self, kind: str, key: int, card: str, name: str, stored: int
            ) -> None:
        """Set a setting to ``stored`` (as the game stores it). The most a
        list drops is kept at or over the fewest, by moving the other one.
        Raises :class:`BadValue` when the value isn't taken."""
        got, s = self._need(kind, key, card, name)
        assert s is not None
        stored = check_value(s, stored)
        self._store(kind, key, got, name, stored)
        other = {"fewest": "most", "most": "fewest"}.get(name)
        pair = got.setting(other) if other else None
        if pair is not None and (
                pair.value < stored if name == "fewest"
                else pair.value > stored):
            self._store(kind, key, got, pair.name,
                        max(pair.lo, min(pair.hi, stored)))

    def _store(self, kind: str, key: int, card: Card, name: str,
               stored: int) -> None:
        if card.added:
            add = self._get(_Edit(ADD, kind, key, card.id))
            assert add is not None
            add.values[name] = stored
            self._told.pop((kind, key), None)
            return
        e = _Edit(SET, kind, key, card.id, name, stored)
        base = self.catalog.record(kind, key)
        s = base.setting(card.id, name) if base is not None else None
        if s is not None and s.original == stored:
            self._drop(kind, key, e.id)
        else:
            self._put(e)

    def set_text(self, kind: str, key: int, card: str, name: str, text: str
                 ) -> None:
        """:meth:`set` from what the user typed."""
        _card, s = self._need(kind, key, card, name)
        assert s is not None
        self.set(kind, key, card, name, parse_text(s, text))

    def step(self, kind: str, key: int, card: str, name: str, n: int
             ) -> None:
        """The - and + buttons: ``n`` steps down or up, within limits."""
        _card, s = self._need(kind, key, card, name)
        assert s is not None
        v = s.lo if s.value == s.unset else s.value + n * s.step
        self.set(kind, key, card, name, max(s.lo, min(s.hi, v)))

    def remove(self, kind: str, key: int, card: str) -> None:
        """Take a row out of its shop or list (one just added is simply
        dropped)."""
        got, _s = self._need(kind, key, card)
        if not got.removable:
            raise MakerError("This can't be removed.")
        if got.added:
            self._drop(kind, key, _Edit(ADD, kind, key, card).id)
        elif not got.removed:
            self._put(_Edit(REMOVE, kind, key, card))

    def restore(self, kind: str, key: int, card: str) -> None:
        """Put a removed row back."""
        self._drop(kind, key, _Edit(REMOVE, kind, key, card).id)

    def add(self, kind: str, key: int, item: int) -> str:
        """Add an item to a shop or drop list; returns its card's id. One
        that was removed is put back instead."""
        m = self.view(kind, key)
        if m is None or not m.can_add:
            raise MakerError("Nothing can be added here.")
        if self.catalog.entry(ITEMS, item) is None:
            raise MakerError("That item isn't in this game version.")
        same = [c for c in m.cards if c.raw_key == item
                and c.side in ("", m.add_side)]
        name = self.catalog.item_title(item)
        there = next((c for c in same if c.is_item and not c.removed), None)
        if there is not None:
            verb = "sells" if kind == SHOPS else "drops"
            raise BadValue(f"{m.title} already {verb} {name}. Change its "
                           f"numbers instead.")
        back = next((c for c in same if c.is_item), None)
        if back is not None:
            self.restore(kind, key, back.id)
            return back.id
        if kind == SHOPS and any(not c.removed for c in same):
            raise BadValue(f"{name} can't be added here: {m.title} already "
                           f"has something else under the same number.")
        if not m.in_dlc and self._from_dlc(item):
            raise BadValue(f"{name} can't be added here. It comes with the "
                           f"DLC, and {m.title} isn't in the DLC's data.")
        e = _Edit(ADD, kind, key, f"+{item}", item=item, side=m.add_side,
                  values=dict(_NEW_VALUES[kind]))
        self._put(e)
        return e.card

    def _from_dlc(self, item: int) -> bool:
        e = self.catalog.entry(ITEMS, item)
        return e is not None and e.dlc

    def undo(self, change_id: str) -> None:
        """Undo one line of :meth:`changes`."""
        kind, key, _rest = change_id.split("/", 2)
        self._drop(kind, int(key), change_id)

    def discard(self) -> None:
        """Forget every change, and the mod they were made into."""
        self._edits.clear()
        self._told.clear()
        self.made = None

    # -- its file -------------------------------------------------------

    def to_json(self) -> dict:
        for e, c in zip(self._live(), self.changes(), strict=True):
            if not c.stale:
                e.text = c.text
        rows = []
        for e in (e for mine in self._edits.values() for e in mine.values()):
            d = dataclasses.asdict(e)
            keep = {SET: ("name", "value"), REMOVE: (),
                    ADD: ("item", "side", "values")}[e.what]
            rows.append({k: d[k] for k in ("what", "kind", "key", "card",
                                           *keep, "text")})
        out = {"version": DRAFT_VERSION, "name": self.name, "edits": rows}
        if self.made is not None:
            out["made"] = list(self.made)
        return out

    @classmethod
    def from_json(cls, catalog: Catalog, data: Any) -> Draft:
        """The draft ``data`` holds. An entry that can't be read is left
        out (``problem`` says so); one on something this game version
        doesn't have is kept, as a stale change. Raises ``ValueError``
        when ``data`` isn't a draft at all."""
        if not isinstance(data, dict) or data.get("version") != DRAFT_VERSION \
                or not isinstance(data.get("edits"), list):
            raise ValueError("not a mod maker draft")
        out = cls(catalog)
        if isinstance(data.get("name"), str):
            out.name = data["name"][:200]
        match data.get("made"):
            case [int(mod_id), str(file)]:
                out.made = (mod_id, file)
        bad = []
        for d in data["edits"]:
            try:
                for e in out._now(_read_edit(d)):
                    if out._fits(e):
                        out._put(e)
            except (ValueError, TypeError, MakerError):
                bad.append(d.get("text") if isinstance(d, dict) else None)
        if bad:
            n = len(bad)
            what = "1 saved change" if n == 1 else f"{n:,} saved changes"
            said = [t[:500] for t in bad if t and isinstance(t, str)]
            if len(said) > 5:
                said[5:] = [f"and {len(said) - 5:,} more"]
            out.problem = "\n".join((
                f"{what} can't be used any more and had to be left out"
                + (":" if said else "."), *said))
        return out

    def _now(self, e: _Edit) -> list[_Edit]:
        """``e``, or for a thing added where the DLC already has it (which
        wasn't shown once): its numbers set on the DLC's own row."""
        base = self.catalog.record(e.kind, e.key) if e.what == ADD else None
        there = next((c for c in base.cards if c.dlc and c.is_item
                      and (c.raw_key, c.side) == (e.item, e.side)),
                     None) if base is not None else None
        if there is None:
            return [e]
        return [_Edit(SET, e.kind, e.key, there.id, s.name, e.values[s.name],
                      text=e.text)
                for s in there.settings if s.name in e.values]

    def _fits(self, e: _Edit) -> bool:
        """False for an edit that changes nothing any more; raises for a
        value that isn't taken."""
        base = self.catalog.record(e.kind, e.key)
        if e.what == SET and base is not None:
            s = base.setting(e.card, e.name)
            if s is not None:
                return check_value(s, e.value) != s.original
        if e.what == ADD:
            card = self.catalog.row_card(
                e.kind, e.card, Row(0, e.item, e.side, dict(
                    _NEW_VALUES[e.kind])), added=True)
            for s in card.settings:
                check_value(s, e.values[s.name])
        return True


def _read_edit(d: Any) -> _Edit:
    if not isinstance(d, dict):
        raise TypeError("not an edit")

    def whole(v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int):
            raise TypeError("not a whole number")
        return v

    def text(v: Any) -> str:
        if not isinstance(v, str):
            raise TypeError("not text")
        return v
    e = _Edit(text(d.get("what")), text(d.get("kind")), whole(d.get("key")),
              text(d.get("card")), text=text(d.get("text", ""))[:500])
    if e.what not in (SET, REMOVE, ADD) or e.kind not in KINDS \
            or (e.what != SET and e.kind == ITEMS):
        raise ValueError("not an edit")
    if e.what == SET:
        e.name, e.value = text(d.get("name")), whole(d.get("value"))
    if e.what == ADD:
        e.item, e.side = whole(d.get("item")), text(d.get("side"))
        if e.card != f"+{e.item}" \
                or e.side not in ((BUY, BOTH) if e.kind == SHOPS else ("",)):
            raise ValueError("not an edit")
        values = d.get("values")
        if not isinstance(values, dict) \
                or set(values) != set(_NEW_VALUES[e.kind]):
            raise ValueError("not an edit")
        e.values = {k: whole(v) for k, v in values.items()}
    return e


def default_draft_path() -> Path:
    from cdumm.platform import app_data_dir
    return app_data_dir() / "mod_maker_draft.json"


def _write_text(path: Path, text: str) -> None:
    """Write ``path`` whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _aside(path: Path, why: str) -> Path:
    return path.with_name(f"{path.name}.{why}")


def unopened_path(path: Path) -> Path:
    """Where a draft that didn't open is put before a new one is kept."""
    return _aside(path, "unopened")


def save_draft(draft: Draft, path: Path | None = None) -> bool:
    """Keep the draft for next time (an empty one removes the file).
    Never raises; False when it couldn't be written."""
    path = path or default_draft_path()
    empty = not draft._edits and not draft.name
    try:
        if path in draft.unread:
            if empty:
                return True
            if path.exists():
                os.replace(path, unopened_path(path))
                logger.info("mod maker: the draft that didn't open is kept "
                            "as %s", unopened_path(path))
            draft.unread.remove(path)
        if empty:
            path.unlink(missing_ok=True)
        else:
            _write_text(path, json.dumps(draft.to_json(), indent=1,
                                         ensure_ascii=False))
    except OSError as e:
        logger.warning("mod maker: draft not saved to %s: %s", path, e)
        return False
    return True


def _read_draft(path: Path) -> bytes:
    """The file's bytes. A virus scanner or a backup may hold it for a
    moment, so it is tried a few times."""
    for _i in range(4):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError:
            time.sleep(0.1)
    return path.read_bytes()


def load_draft(catalog: Catalog, path: Path | None = None) -> Draft:
    """The kept draft, or an empty one. Never raises: a damaged file is
    set aside (``.damaged``), one that doesn't open is left alone
    (``Draft.unread``), and ``Draft.problem`` says so."""
    path = path or default_draft_path()
    try:
        raw = _read_draft(path)
    except FileNotFoundError:
        return Draft(catalog)
    except OSError as e:
        logger.warning("mod maker: draft %s not read: %s", path, e)
        out = Draft(catalog)
        out.unread.append(path)
        out.problem = ("Your unfinished changes from last time couldn't be "
                       "opened. Another program may be using the file.")
        return out
    try:
        out = Draft.from_json(catalog, json.loads(raw.decode("utf-8")))
        if out.problem:                 # the next save leaves some out
            try:
                shutil.copyfile(path, _aside(path, "damaged"))
            except OSError as e:
                logger.warning("mod maker: draft not copied: %s", e)
        return out
    except (ValueError, RecursionError, MakerError) as e:
        logger.warning("mod maker: draft %s is damaged: %s", path, e)
        try:
            os.replace(path, _aside(path, "damaged"))
        except OSError:
            logger.debug("mod maker: draft not set aside", exc_info=True)
        out = Draft(catalog)
        out.problem = ("Your unfinished changes from last time were damaged "
                       "and couldn't be opened.")
        return out


# ── to Format 3 ────────────────────────────────────────────────────────


@dataclass
class _Built:
    """The intents of one table, and the edits each one carries out."""

    kind: str
    intents: list[dict] = field(default_factory=list)
    owners: list[tuple[str, ...]] = field(default_factory=list)

    @property
    def target(self) -> str:
        return f"{STEMS[self.kind]}.pabgb"


def _new_row(e: _Edit) -> dict:
    if e.kind == SHOPS:
        return {"raw_c": e.values["stock"], "flag_b": int(e.side == BOTH),
                "flag_c": 1, "value": {"raw_q": e.item,
                                       "payload": {"type": "Disc0",
                                                   "body": e.item}}}
    return {"item_key": e.item,
            **{_ROW_FIELDS[k]: v for k, v in e.values.items()}}


class _Places:
    """Where the rows of a record are while its intents are carried out in
    order: a removal moves the rows behind it up, in the base table's list
    and in the DLC copy's list each on its own."""

    def __init__(self, kind: str, m: RecordModel):
        self.kind, self.m = kind, m
        self._gone: list[Card] = []

    def where(self, card: Card) -> dict:
        """How to find a row: by its item (and side), and by its place in
        the list as well when another row has the same. A row only the
        DLC's copy has is looked for there."""
        out: dict[str, Any] = {"item_key": card.raw_key}
        if self.kind == SHOPS:
            out["flag_b"] = int(card.side in (SELL, BOTH))
            out["flag_c"] = int(card.side in (BUY, BOTH))
        in_dlc = self.m.dlc_row(card)
        at = "index" if in_dlc or not self.m.in_base else "base_index"
        twins = sum((c.raw_key, c.side) == (card.raw_key, card.side)
                    for c in self.m.cards)
        place = getattr(card, at)
        if twins > 1 and place is not None:
            before = [getattr(c, at) for c in self._gone]
            out["index"] = place - sum(p is not None and p < place
                                       for p in before)
        if in_dlc:
            out["dlc"] = True
        return out

    def remove(self, card: Card) -> dict:
        """:meth:`where` for a row that is taken out."""
        out = self.where(card)
        self._gone.append(card)
        return out


def _swapped(kind: str, m: RecordModel) -> tuple[Card, Card] | None:
    """The game's drop and the added one that takes its row, when one new
    drop is all a list is left with. One that comes with the DLC can't be
    in the base table's list, so there it takes the row of a drop only the
    DLC's copy has, or of a list's only drop, which the base table then
    keeps; else it is added, and the base table's list is left empty."""
    left = [c for c in m.cards if not c.removed]
    if kind != LOOT or len(left) != 1 or not left[0].added:
        return None
    olds = [c for c in m.cards if c.removed and c.is_item]
    if _dlc_alone(m, left[0]) and sum(not c.added for c in m.cards) > 1:
        olds = [c for c in olds if m.dlc_row(c)]
    return (olds[0], left[0]) if olds else None


def _dlc_alone(m: RecordModel, card: Card) -> bool:
    """``card``, added to ``m``, only goes into the DLC's copy of it."""
    return m.in_base and card.added and card.dlc


def _base_cards(m: RecordModel) -> list[Card]:
    """The cards the base table's list is left with (a swapped one not
    counted: ``_swapped``)."""
    return [c for c in m.cards if not c.removed and (
        not _dlc_alone(m, c) if c.added else c.base_index is not None)]


def _item_intent(e: _Edit) -> dict:
    if e.name.startswith("price:"):
        return {"op": "list_set", "field": "_priceList",
                "where": {"key": int(e.name[6:])},
                "new": {"price.price": e.value}}
    return {"op": "set", "field": _ITEM_FIELDS.get(e.name, e.name),
            "new": e.value}


def _row_intents(kind: str, m: RecordModel, edits: list[_Edit]
                 ) -> Iterator[tuple[dict, tuple[str, ...]]]:
    """One shop's or list's intents, in an order that keeps every row where
    ``_Places`` looks for it, with the ids of the edits they carry out."""
    fld = "_stockDataList" if kind == SHOPS else "_list"
    cards = m.cards
    places = _Places(kind, m)
    gone = [e for e in edits if e.what == REMOVE]
    adds = [e for e in edits if e.what == ADD]
    for e in edits:
        if e.what == SET:
            yield ({"op": "list_set", "field": fld,
                    "where": places.where(m.card(e.card)),
                    "new": {_ROW_FIELDS[e.name]: e.value}}, (e.id,))
    game_cards = [c for c in cards if not c.added]
    swapped = _swapped(kind, m)
    if swapped is not None and gone and adds:
        # One new drop in place of everything: a row stays and takes the new
        # item, so what else the game keeps in it doesn't have to be guessed.
        new = adds.pop()
        old = next(e for e in gone if e.card == swapped[0].id)
        gone.remove(old)
        where = places.where(swapped[0])
        if _dlc_alone(m, swapped[1]):
            # the base table can't name that item: only the copy changes
            where["dlc"] = True
            if "index" in where:
                where["index"] = swapped[0].index
        yield ({"op": "list_set", "field": fld, "where": where,
                "new": _new_row(new)}, (old.id, new.id))
    removes = [({"op": "list_remove", "field": fld,
                 "where": places.remove(m.card(e.card))}, (e.id,))
               for e in sorted(gone, key=lambda e: -m.card(e.card).index)]
    appends = [({"op": "array_append", "field": fld, "new": _new_row(e)},
                (e.id,)) for e in adds]
    if kind == LOOT and (
            len(game_cards) - len(gone) + len(adds) > 1
            or len(game_cards) > 1 and any(
                _dlc_alone(m, m.card(e.card)) for e in adds)):
        # a new drop goes into a list of several; make it one first
        yield from appends + removes
    else:
        yield from removes + appends


def _build(draft: Draft) -> list[_Built]:
    out = []
    for kind in KINDS:
        b = _Built(kind)
        for k, key in draft._edits:
            edits = draft._live_of(k, key)
            m = draft.view(k, key) if k == kind else None
            if m is None:
                continue
            pairs = [(_item_intent(e), (e.id,)) for e in edits] \
                if kind == ITEMS else _row_intents(kind, m, edits)
            for intent, ids in pairs:
                b.intents.append({"entry": m.internal, "key": key, **intent})
                b.owners.append(ids)
        if b.intents:
            out.append(b)
    return out


def _clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise MakerError("Give your mod a name first.")
    if len(name) > 100:
        raise MakerError("That name is too long. Use at most 100 letters.")
    return name


def to_format3(draft: Draft, name: str, *, author: str = "CDUMM Mod Maker",
               version: str = "1.0") -> dict:
    """The draft as one Format 3 mod (``targets``, one per table)."""
    from cdumm.engine.format3_builder import build_format3_targets
    n = len(draft)
    if not n:
        raise MakerError("Change something first.")
    return build_format3_targets(
        [(b.target, b.intents) for b in _build(draft)],
        title=_clean_name(name), author=author, version=version,
        description=f"{n:,} change{'' if n == 1 else 's'} made with CDUMM's "
                    f"mod maker")


# ── checking ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Refusal:
    """An edit that can't be made."""

    id: str
    change: str
    why: str
    #: the engine's own words, for a report ("" when there are none)
    detail: str = ""


@dataclass(frozen=True)
class CheckResult:
    refused: tuple[Refusal, ...]
    #: things to know that don't stop the mod
    warnings: tuple[str, ...]
    #: the edits that were checked (:meth:`covers`)
    fingerprint: str

    @property
    def ok(self) -> bool:
        return not self.refused

    def covers(self, draft: Draft) -> bool:
        """True while ``draft`` still holds exactly what was checked."""
        return self.fingerprint == _fingerprint(draft)


class Refused(MakerError):
    """The mod wasn't made because edits were refused (``result``)."""

    def __init__(self, result: CheckResult):
        self.result = result
        n = len(result.refused)
        super().__init__(
            ("1 change can't be made" if n == 1
             else f"{n:,} changes can't be made")
            + ", so nothing was made. Undo "
            + ("it" if n == 1 else "them") + " and try again.")


def _fingerprint(draft: Draft) -> str:
    return json.dumps([[e.id, e.value, e.item, e.side, sorted(
        e.values.items())] for e in draft._live()])


_GENERIC_WHY = "CDUMM can't make this change on this game version."
_MISMATCH_WHY = ("CDUMM tried this change and it didn't come out as asked, "
                 "so it isn't made.")
_STALE_WHY = "This isn't in this game version any more."
_DLC_UNREAD_WHY = "The DLC's copy of this data couldn't be read."
_DLC_WHY = ("The DLC has its own copy of this list, and it is different, so "
            "the change can't be made in both.")


def _plain(why: str) -> str:
    """The engine's reason in words for someone who doesn't mod."""
    for part, said in (
            ("set of one unrolled drop",
             ("This list holds a single thing, and CDUMM doesn't know how the "
              "game stores a new one in its place. Keep the one that is there "
              "and add to it.")),
            ("no DLC copy of",
             ("That item comes with the DLC, and this isn't in the DLC's "
              "data, so it can't be added here.")),
            ("only its DLC copy holds it",
             ("That item comes with the DLC, and this isn't in the DLC's "
              "data, so it can't be added here.")),
            ("isn't an item", "That item isn't in this game version."),
            ("no element of", _STALE_WHY),
            ("one of DropSetInfo", _GENERIC_WHY)):
        if part in why:
            return said
    return _GENERIC_WHY


def _known_problems(draft: Draft) -> Iterator[tuple[str, str]]:
    """Edits that can't be right whatever the engine says: (id, why)."""
    for c in draft.changes():
        if c.stale:
            yield c.id, _STALE_WHY
    for kind, key in draft._edits:
        m = draft.view(kind, key)
        if m is None:
            continue
        mine = draft._live_of(kind, key)
        cards = [c for c in m.cards if not c.removed]
        for c in cards:
            lo, hi = c.setting("fewest"), c.setting("most")
            if lo is not None and hi is not None and lo.value > hi.value:
                for e in mine:
                    if e.card == c.id and (e.what == ADD or e.name in (
                            "fewest", "most")):
                        yield e.id, "The fewest is more than the most."
        if kind == SHOPS:
            held = Counter((c.raw_key, c.side) for c in cards)
            for e in mine:
                if e.what == ADD and held[(e.item, e.side)] > 1:
                    yield e.id, f"{m.title} already sells this."


def _expected_rows(draft: Draft, lz: LazyTable, kind: str, key: int
                   ) -> Counter:
    """What the draft leaves in ``lz``'s own list of the record: in the
    base table nothing that only comes with the DLC."""
    rows = table_rows(kind, lz, lz.table, key)
    m = draft.view(kind, key)
    assert m is not None
    base = lz.dlc is None
    swapped = _swapped(kind, m)
    if base and swapped is not None and _dlc_alone(m, swapped[1]):
        # ``_row_intents`` leaves that drop alone in the base table
        m = replace(m, sections=tuple(replace(sec, cards=tuple(
            replace(c, removed=False) if c.id == swapped[0].id else c
            for c in sec.cards)) for sec in m.sections))
    out: Counter = Counter()
    for c in m.cards:
        if c.removed:
            continue
        if c.added:
            if base and _dlc_alone(m, c):
                continue
            values = {}
        else:
            at = c.base_index if base else c.index
            if at is None:
                continue
            values = dict(rows[at].values)
        values.update({s.name: s.value for s in c.settings})
        out[(c.tag, c.raw_key, c.side, *sorted(values.items()))] += 1
    return out


def _came_out(draft: Draft, lz: LazyTable, kind: str, key: int,
              built: C.Table) -> bool:
    """True when record ``key`` of the table built from ``lz`` (the base
    table or a DLC copy) holds exactly what the draft shows for it."""
    cat = draft.catalog
    if kind == ITEMS:
        want = cat.item_values(lz.table, key)
        want.update({e.name: e.value for e in draft._live_of(kind, key)})
        return cat.item_values(built, key) == want
    got = Counter((r.tag, r.raw_key, r.side, *sorted(r.values.items()))
                  for r in table_rows(kind, lz, built, key))
    return got == _expected_rows(draft, lz, kind, key)


def _rebuilt(lz: LazyTable, body: bytes, header: bytes) -> C.Table:
    return C.frame_table(body, header, lz.table.fields,
                         lz.table.frame.key_size, table=lz.stem)


def _parsed(b: _Built) -> list[Any]:
    """The intents the way an import reads them from the file."""
    from cdumm.engine.format3_handler import (
        _apply_field_aliases,
        _parse_intents_block,
    )
    out = _parse_intents_block(json.loads(json.dumps(b.intents)))
    _apply_field_aliases(b.target, out)
    return out


def check(draft: Draft, *, cancelled: Callable[[], bool] | None = None
          ) -> CheckResult:
    """Try every edit on the vanilla tables, without writing anything (a
    second or two; call it from a worker, on a :meth:`Draft.copy`). Raises
    ``LoadCancelled`` when ``cancelled`` says so."""
    from cdumm.engine.format3_207 import dry_run

    def stop() -> None:
        if cancelled is not None and cancelled():
            raise LoadCancelled

    cat = draft.catalog
    said = {c.id: c.text for c in draft.changes()}
    refused: dict[str, tuple[str, str]] = {}
    # The rest is tried without what can't be right, and compared with the
    # draft without it: one bad change says nothing about its neighbours.
    trial = draft.copy()
    while known := list(_known_problems(trial)):
        for eid, why in known:
            if eid in said:      # not a number under a removal that is stale
                refused.setdefault(eid, (why, ""))
            trial.undo(eid)
    warnings: list[str] = []
    for b in _build(trial):
        stop()
        body, header = cat.table_bytes(b.kind)
        lz = cat.tables[STEMS[b.kind]]
        try:
            copies = cat.dlc_tables(STEMS[b.kind])
            args = _dlc_args(cat, copies)
        except Exception as e:  # noqa: BLE001 - Apply would refuse all of it
            for eid in (i for ids in b.owners for i in ids):
                refused.setdefault(eid, (_DLC_UNREAD_WHY, str(e)))
            continue
        _val, res = dry_run(b.target, body, header, _parsed(b), **args)
        for bi, why in res.refused:
            for eid in b.owners[bi.seq]:
                refused.setdefault(eid, (_plain(why), why))
        if res.refused:
            continue
        tables = [(lz, _rebuilt(lz, res.new_body, res.new_header)
                   if res.new_body and res.touched else lz.table)]
        stop()
        for dlc, header in copies:
            built = _replayed(dlc, header, b, res.ops, refused)
            if built is not None:
                tables.append((dlc, built))
        for key in dict.fromkeys(i["key"] for i in b.intents):
            stop()
            if not all(_came_out(trial, t, b.kind, key, built)
                       for t, built in tables if t.table.has(key)):
                for eid in _ids_of(b, key):
                    refused.setdefault(eid, (_MISMATCH_WHY, ""))
        warnings += _swap_warnings(trial, b)
    for eid, (why, detail) in refused.items():
        logger.info("mod maker: refused %s (%s): %s %s", eid,
                    said.get(eid, ""), why, detail)
    return CheckResult(
        tuple(Refusal(i, said.get(i, ""), why, detail)
              for i, (why, detail) in refused.items()),
        tuple(warnings), _fingerprint(draft))


def _ids_of(b: _Built, key: int) -> list[str]:
    return [eid for it, ids in zip(b.intents, b.owners, strict=True)
            if it["key"] == key for eid in ids]


def _dlc_args(cat: Catalog, copies: list[tuple[LazyTable, bytes]]
              ) -> dict[str, Any]:
    """What Apply tells the engine about the DLC, for ``dry_run``."""
    items = cat.dlc_tables(STEMS[ITEMS])
    base = {r.key for r in cat.tables[STEMS[ITEMS]].table.records}
    more = {r.key for lz, _h in items for r in lz.table.records} - base

    def item_keys() -> set[int]:
        return base
    item_keys.dlc_only = lambda: more       # type: ignore[attr-defined]
    out: dict[str, Any] = {"item_keys": item_keys}
    if copies:
        keys = {r.key for lz, _h in copies for r in lz.table.records}
        out["dlc_keys"] = lambda: keys
        out["dlc_copies"] = lambda: [
            (lz.dlc or "", lz.table.body, header) for lz, header in copies]
    return out


def _replayed(lz: LazyTable, header: bytes, b: _Built,
              ops: dict[int, list[dict]],
              refused: dict[str, tuple[str, str]]) -> C.Table | None:
    """The DLC's copy ``lz`` with the same changes in it, as Apply makes
    them there. Apply makes none at all when that can't be done: then the
    edits go in ``refused``, and None is returned."""
    from cdumm.engine.format3_207 import replay_on
    if not any(lz.table.has(key) for key in ops):
        return lz.table
    fresh = replace(lz, table=_rebuilt(lz, lz.table.body, header), names={})
    hits: list[tuple] = []
    body, head, *_rest = replay_on(fresh, ops, "", refused_out=hits)
    for _mod, seq, key, why in hits:
        ids = b.owners[seq] if seq is not None else \
            _ids_of(b, key) if key is not None else \
            [i for ids in b.owners for i in ids]
        for eid in ids:
            refused.setdefault(eid, (_DLC_WHY, why))
    return None if hits else _rebuilt(lz, body, head)


def _swap_warnings(draft: Draft, b: _Built) -> list[str]:
    out = []
    for key in dict.fromkeys(i["key"] for i in b.intents):
        m = draft.view(b.kind, key)
        pair = _swapped(b.kind, m) if m is not None else None
        if m is not None and pair is not None:
            out.append(f"{m.title}: {pair[1].title} takes the place of "
                       f"{pair[0].title} and keeps what else the game stores "
                       f"there, which may not suit it.")
        if m is None or not m.in_base or _base_cards(m) or not any(
                _dlc_alone(m, c) for c in m.cards):
            continue
        if pair is not None and pair[0].base_index is not None:
            out.append(f"{m.title}: for players without the DLC nothing "
                       f"changes here, because {pair[1].title} comes "
                       f"with it.")
        elif any(c.base_index is not None for c in m.cards):
            out.append(f"{m.title}: for players without the DLC this is left "
                       f"empty, because everything you left in it comes with "
                       f"the DLC.")
    return out


# ── making the mod ─────────────────────────────────────────────────────


def install_blocker(game_dir: Path | str) -> str | None:
    """Why this CDUMM can't install mods into this game at all (a Mac build
    without the runtime plugin), or None. Saving a file still works."""
    from cdumm import platform
    from cdumm.engine.runtime_apply import (
        is_macos_game_dir,
        macos_runtime_bundled,
    )
    if not (platform.IS_MACOS or is_macos_game_dir(Path(game_dir))) \
            or macos_runtime_bundled():
        return None
    return ("This CDUMM version can't install mods on a Mac yet. You can "
            "still make changes here and save them as a file to share.")


def _checked(draft: Draft, checked: CheckResult | None) -> CheckResult:
    if not len(draft):
        raise MakerError("Change something first.")
    if checked is None or not checked.covers(draft):
        checked = check(draft)
    if not checked.ok:
        raise Refused(checked)
    return checked


def suggested_filename(name: str) -> str:
    from cdumm.engine.format3_builder import safe_filename
    return f"{safe_filename(_clean_name(name))}.field.json"


def file_path(path: Path | str) -> Path:
    """Where :func:`save_file` writes when it is given ``path``."""
    path = Path(path)
    if path.suffix.lower() != ".json":
        path = path.with_name(path.name + ".field.json")
    return path


def save_file(draft: Draft, name: str, path: Path | str, *,
              checked: CheckResult | None = None) -> Path:
    """Write the mod to ``path``. ``checked`` is a :func:`check` of this
    draft; without one (or after more edits) it is checked here. Raises
    :class:`MakerError` (:class:`Refused`) and writes nothing when an edit
    can't be made."""
    mod = to_format3(draft, name)
    _checked(draft, checked)
    path = file_path(path)
    try:
        _write_text(path, json.dumps(mod, indent=2, ensure_ascii=False))
    except OSError as e:
        raise MakerError(f"CDUMM couldn't write the file: {e}") from e
    return path


@dataclass(frozen=True)
class Made:
    """The mod :func:`make_mod` made."""

    #: as the Mods tab lists it
    name: str
    mod_id: int
    #: the file CDUMM keeps of it (with ``mod_id``, for ``Draft.made``)
    file: str
    #: it was there already, and now holds these changes
    updated: bool = False
    enabled: bool = False
    #: the import's own words
    info: str = ""


def _mod_row(db: Any, mod_id: int) -> tuple[str, bool] | None:
    row = db.connection.execute(
        "SELECT json_source, enabled FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    return (row[0] or "", bool(row[1])) if row else None


def make_mod(draft: Draft, name: str, *, db: Any, snapshot: Any,
             deltas_dir: Path, checked: CheckResult | None = None) -> Made:
    """Add the mod to CDUMM's list through the normal Format 3 import, or
    update the one the draft was made into before (``Draft.made``) while
    that is still in the list. Raises :class:`MakerError`
    (:class:`Refused`) and changes nothing when it can't be made whole."""
    from cdumm.engine.format3_builder import import_format3_mod
    from cdumm.engine.v2_to_format3 import _load_vanilla_table
    mod = to_format3(draft, name)
    cat = draft.catalog
    blocked = install_blocker(cat.game_dir)
    if blocked:
        raise MakerError(blocked)
    _checked(draft, checked)
    for t in mod["targets"]:
        # The import checks the edits again on the bytes it reads itself:
        # the same ones, or its answer could be another.
        stem = t["file"].rsplit(".", 1)[0]
        body = cat.tables[stem].table.body
        try:
            same = _load_vanilla_table(cat.game_dir, f"{stem}.pabgb") == body \
                and _load_vanilla_table(cat.game_dir, f"{stem}.pabgh") \
                == cat.headers[stem]
        except Exception as e:  # noqa: BLE001 - said to the user below
            logger.warning("mod maker: %s not read for the import: %s", stem,
                           e)
            same = False
        if not same:
            raise MakerError(
                "The game's files changed since the mod maker opened, or "
                "another tool changed them. Nothing was made. Run Fix "
                "Everything from the side menu, then open the mod maker "
                "again.")
    old = None
    if draft.made is not None:
        row = _mod_row(db, draft.made[0])
        if row is not None and row[0] == draft.made[1]:
            old = draft.made[0]
    info = mod["modinfo"]
    res = import_format3_mod(mod, title=info["title"],
                             game_dir=cat.game_dir, db=db, snapshot=snapshot,
                             deltas_dir=deltas_dir, existing_mod_id=old)
    if res.error or res.mod_id is None:
        logger.warning("mod maker: import refused: %s", res.error)
        raise MakerError(f"CDUMM couldn't add the mod: {res.error}")
    # The import tidies a title like a download's file name ("Loot 10x"
    # becomes "Loot"), and leaves these alone in a mod it updates.
    db.connection.execute(
        "UPDATE mods SET name = ?, author = ?, version = ?, description = ? "
        "WHERE id = ?", (info["title"], info["author"], info["version"],
                         info["description"], res.mod_id))
    db.connection.commit()
    row = _mod_row(db, res.mod_id)
    assert row is not None
    return Made(info["title"], res.mod_id, row[0], old is not None, row[1],
                res.info or "")


def make_mod_in_worker(draft: Draft, name: str, *, db_path: Path | str,
                       deltas_dir: Path, checked: CheckResult | None = None
                       ) -> Made:
    """:func:`make_mod` for a worker thread: SQLite takes a connection only
    on the thread that opened it, so the worker opens its own."""
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    db = Database(Path(db_path))
    try:
        db.initialize()
        return make_mod(draft, name, db=db, snapshot=SnapshotManager(db),
                        deltas_dir=deltas_dir, checked=checked)
    finally:
        db.close()
