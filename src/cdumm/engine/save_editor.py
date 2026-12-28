"""The save editor's rules: which saves there are, what in them may be
changed and to what, the list of changes, and writing them safely.

Qt-free; ``save_file`` reads and writes the files themselves. Every
function but :func:`find_slots`, :func:`game_running` and the
:class:`OpenSave` methods can take a few seconds: call it from a worker.

What goes wrong is raised as :class:`SaveProblem`, whose text is for the
user and never holds a path: a save sits in folders named after the user
and the account, so nothing here logs or shows a path or an
``OSError``'s own text.

Of the character's things only the bag and the camp's Private Storage
(``save_storage``) are changed: the money, the count of ordinary items, the
refine level of gear, and new items put in one of them (``save_items`` says
which, and builds them). A thing can also move from the bag to the storage,
where it keeps all it has but the number of its slot. That happens by itself
when the bag is too full for the rewards of what is completed. The storage
gets its 1,000 slots with the full-size camp (``save_camp``), and the bag any
size up to that, past 240 only with a mod (``save_bag``). The camp's
resources are in a list of their own (``save_supplies``). The character can
be put in the camp (``save_place``), wherever that is by then. The skills
(``skill_tree``), the world map (``save_map``), the people (``save_people``)
and the Journal (``save_journal``) have rules of their own. An item is only
ever looked for inside these two, as shops keep old copies of what they bought
under the same number. The running game takes an edited save: changed money,
added items and opened Abyss Nexuses were seen in it. Free skills, names,
Trust and the Journal weren't tried there yet, nor was anything that moved to
the storage, nor the full-size camp, nor the camp's resources, nor a bag with
another size, nor a character that was put in the camp.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import map_tables as W
from cdumm.engine import people_tables as PT
from cdumm.engine import quest_edits as QE
from cdumm.engine import quest_finish as Q
from cdumm.engine import save_alerts as A
from cdumm.engine import save_bag as B
from cdumm.engine import save_camp as C
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_look as K
from cdumm.engine import save_map as M
from cdumm.engine import save_people as P
from cdumm.engine import save_place as L
from cdumm.engine import save_storage as R
from cdumm.engine import save_supplies as U
from cdumm.engine import skill_tree as T
from cdumm.engine.mod_maker_data import (
    BadValue,
    Card,
    Catalog,
    LoadCancelled,
    MakerError,
    Setting,
    check_value,
    parse_text,
)
from cdumm.engine.save_items import BAG, in_a_row
from cdumm.engine.save_storage import STORAGE
from cdumm.i18n import tr, trn
from cdumm.platform import IS_MACOS, IS_WINDOWS, app_data_dir

logger = logging.getLogger(__name__)

__all__ = ["AddPlan", "Backup", "BadValue", "Change", "GameRunning",
           "OpenSave", "SaveChanged", "SaveProblem", "SavedItem", "Slot",
           "Summary", "default_save_folder", "find_slots", "game_running",
           "list_backups", "money_text", "open_save", "restore", "save",
           "summary"]

SAVE, LOBBY = "save.save", "lobby.save"

#: ItemKey of the money; 100 Copper are 1 Silver
COPPER = 1
#: The most Copper a save is given: 100,000 Silver. The game's table says
#: 100,000 for a stack of it, but also that this isn't a hard limit
#: (``_applyMaxStackCap`` is 0), and played saves hold several times that.
#: No limit of the game's own is known. This is well above what those saves
#: hold, and small enough for every kind of number: a count takes 64 bits in
#: the save, and up to 2**24 even a small float is exact.
MOST_COPPER = 10_000_000

MONEY, COUNT, REFINE = "money", "count", "refine"
#: the changes that an item is new, and that it moves to the storage
ADDED, MOVED = "added", "moved"
#: the change that things move there for the rewards of what is completed
ROOM = "room"
#: the change that the storage gets all its slots, or no more
_CAMP = C.CARD, C.FULL
#: the change that the character is put in the camp
_GO = L.CARD, L.GO
#: the change of the bag's size
_SIZE = B.CARD, B.SLOTS
#: that the character is put in the camp, by which one it is
_MOVED_TO = {L.HILL.name: "save.save.change_place_hill",
             L.CITY.name: "save.save.change_place_city"}
_NOT_KEPT = "save.save.move_not_kept"


class SaveProblem(Exception):
    """Something that can't be done, said so a user understands it."""


class GameRunning(SaveProblem):
    """The game is open."""


class SaveChanged(SaveProblem):
    """The file isn't the one that was opened any more: open it again."""


# ── the saves on this computer ─────────────────────────────────────────


@dataclass(frozen=True)
class Slot:
    """One save slot. ``folder`` holds the account's number: don't show or
    log it."""

    #: "Slot 0", with the account's place in the list when there are more
    label: str
    folder: Path = field(repr=False)
    #: the save is gone, but CDUMM has backups of it
    gone: bool = False


@dataclass(frozen=True)
class Summary:
    """What the list shows of a slot."""

    slot: Slot
    #: the name the player gave it, or ""
    name: str = ""
    #: when the game saved it, in local time
    saved: datetime | None = None
    #: in Copper; None when it couldn't be read
    money: int | None = None
    #: why it can't be opened, or ""
    problem: str = ""


def default_save_folder() -> Path | None:
    """Where the game keeps its saves, None on a system it isn't known for.

    The macOS place comes from the game's own macOS program (it adds
    ``/Pearl Abyss`` and then ``CD/save`` to the user's Application Support
    folder). The part below that is how a player's saves from a Mac lie."""
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
    elif IS_MACOS:
        root = Path.home() / "Library" / "Application Support"
    else:
        return None
    return root / "Pearl Abyss" / "CD" / "save"


_SLOT = re.compile(r"slot(\d{1,6})", re.IGNORECASE)


def _folders(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir())
    except OSError:
        return []


def _slots_in(folder: Path) -> list[tuple[int, Path]]:
    return sorted((int(m[1]), p) for p in _folders(folder)
                  if (m := _SLOT.fullmatch(p.name)))


def find_slots(folder: Path | str | None = None) -> list[Slot]:
    """The slots in ``folder`` (by default the game's own place). It may
    be a slot, the folder of an account, the ``save`` folder or one of the
    two above that. Saves that are gone but were backed up are there too."""
    top = Path(folder) if folder is not None else default_save_folder()
    if top is None \
            or top.resolve().is_relative_to(backups_folder().resolve()):
        return []
    m = _SLOT.fullmatch(top.name)
    if m or (top / SAVE).is_file():
        return [Slot(tr("save.save.slot", n=int(m[1])) if m
                     else tr("save.save.slot_chosen"), top)]
    for root in (top, top / "save", top / "CD" / "save",
                 top / "Pearl Abyss" / "CD" / "save"):
        groups = {f.resolve(): g for f in (root, *_folders(root))
                  if (g := _slots_in(f))}
        if groups:
            break
    here = {_backups_of(Slot("", p)) for g in groups.values() for _n, p in g}
    out = []
    gone = set()
    for place in _backed_up(top.resolve(), here):
        gone.add(place)
        if m := _SLOT.fullmatch(place.name):
            groups.setdefault(place.parent, []).append((int(m[1]), place))
        else:
            out.append(Slot(tr("save.save.slot_chosen"), place, gone=True))
    for i, (_f, g) in enumerate(sorted(groups.items()), 1):
        out += [Slot(tr("save.save.slot_of_account", account=i, n=n)
                     if len(groups) > 1 else tr("save.save.slot", n=n),
                     p, gone=p in gone)
                for n, p in sorted(g)]
    return out


# ── reading ────────────────────────────────────────────────────────────


def _tries() -> Iterator[bool]:
    """A few goes at something a virus scanner or Steam may be holding up
    for a moment; True on the last."""
    for i in range(4):
        if i:
            time.sleep(0.1 * i)
        yield i == 3


def _why(e: OSError) -> str:
    """An error for the log: its own text would hold the path."""
    return f"{type(e).__name__} {e.errno}"


def _read(path: Path) -> bytes:
    for last in _tries():
        try:
            if path.stat().st_size > F.HEADER_SIZE + F.MAX_BODY:
                raise SaveProblem(tr("save.save.file_too_big",
                                     file=path.name))
            return path.read_bytes()
        except FileNotFoundError:
            raise SaveProblem(tr("save.save.file_missing")) from None
        except OSError as e:
            if last:
                logger.info("save editor: %s not read: %s", path.name,
                            _why(e))
    raise SaveProblem(tr("save.save.file_in_use"))


@contextlib.contextmanager
def _plainly(what: str) -> Iterator[None]:
    """Say what's wrong with a file in plain words."""
    try:
        yield
    except (F.UnknownSave, TypeError, AttributeError) as e:
        # the last two: a field held something else than it is read as
        logger.info("save editor: %s not understood: %s", what, e)
        raise SaveProblem(tr("save.save.save_unknown")) from None
    except (ValueError, LookupError, struct.error, RecursionError,
            MemoryError) as e:
        logger.info("save editor: %s not read: %s: %s", what,
                    type(e).__name__, e)
        raise SaveProblem(tr("save.save.save_damaged")) from None


def _only_block(body: bytes, name: str) -> F.Obj:
    got = F.read_blocks(body, {name})
    if len(got) != 1:
        raise F.UnknownSave(f"{len(got)} blocks named {name}")
    _check_type(got[0].type)
    return got[0]


def _bag(inventory: F.Obj) -> tuple[int, F.Obj]:
    """The character's bag and its place in the list, which varies."""
    bags = inventory.list("_inventorylist")
    for b in bags:
        _check_type(b.type)
    got = [(i, b) for i, b in enumerate(bags)
           if b.int("_inventoryKey") == BAG]
    if len(got) != 1:
        raise F.UnknownSave(f"{len(got)} character bags")
    for t in {id(x.type): x.type for x in got[0][1].list("_itemList")
              if x.type.name == "ItemSaveData"}.values():
        _check_type(t)
    return got[0]


def _coppers(bag: F.Obj) -> list[tuple[int, F.Obj]]:
    return [(i, x) for i, x in enumerate(bag.list("_itemList"))
            if x.type.name == "ItemSaveData"
            and x.int("_itemKey") == COPPER]


@dataclass(frozen=True)
class _About:
    """What lobby.save says of a save."""

    #: the player's name for it, or ""
    name: str = ""
    saved: datetime | None = None
    #: ``saved`` as the game stores it, 0 when it isn't there
    when: int = 0
    #: how far the game's count of item numbers has come, 0 when it isn't
    #: known
    counter: int = 0
    #: the DLCs the game wrote the save with
    dlcs: frozenset[int] = frozenset()


def _lobby_facts(body: bytes) -> _About:
    lobby = _only_block(body, "LobbySaveData")
    counter = lobby.int("_generateNo", 0) if any(
        (f.name, f.type, f.kind, f.size) == ("_generateNo", "int64", 0, 8)
        for f in lobby.type.fields) else 0
    dlcs = lobby.raw("_additionalResourceKeyList") if any(
        (f.name, f.kind, f.size) == ("_additionalResourceKeyList", 3, 4)
        for f in lobby.type.fields) else None
    dlcs = frozenset(struct.unpack(f"<{len(dlcs or b'') // 4}I", dlcs or b""))
    about = lobby.raw("_slotSaveData")
    if about is None:
        return _About(counter=counter, dlcs=dlcs)
    _check_type(about.type)
    name = about.raw("_customDisplayName") or b""
    text = " ".join(name.decode("utf-8", "replace").split())
    text = "".join(c for c in text if c.isprintable())[:80]
    when = about.int("_generatedTime")
    try:
        saved = datetime.fromtimestamp(when).astimezone() if when else None
    except (ValueError, OverflowError, OSError):
        saved = None
    return _About(text, saved, when or 0, counter, dlcs)


def summary(slot: Slot) -> Summary:
    """The slot's name, date and money. Never raises: ``problem`` says why
    a save can't be read."""
    out = Summary(slot)
    if slot.gone:
        return replace(out, problem=tr("save.save.save_gone"))
    try:
        lobby = _read(slot.folder / LOBBY)
        with _plainly(LOBBY):
            about = _lobby_facts(F.decode(lobby))
        out = replace(out, name=about.name, saved=about.saved)
        raw = _read(slot.folder / SAVE)
        with _plainly(SAVE):
            money = _coppers(_bag(_only_block(
                F.decode(raw), "InventorySaveData"))[1])
        if len(money) == 1:
            out = replace(out, money=money[0][1].int("_stackCount"))
    except SaveProblem as e:
        out = replace(out, problem=str(e))
    return out


def money_text(copper: int) -> str:
    """``34567`` -> ``345 Silver 67 Copper``."""
    silver, copper = divmod(copper, 100)
    if not silver:
        return tr("save.save.money_copper", copper=copper)
    if not copper:
        return tr("save.save.money_silver", silver=f"{silver:,}")
    return tr("save.save.money_both", silver=f"{silver:,}", copper=copper)


# ── an open save ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class SavedItem:
    """Something in the bag, or worn, with the changes in it."""

    id: str
    key: int
    title: str
    count: int
    refine: int
    worn: bool = False
    #: what can be changed: COUNT, REFINE, both or nothing
    settings: tuple[Setting, ...] = ()
    #: why nothing can be, or ""
    note: str = ""
    #: it isn't in the save yet: the user added it
    added: bool = False
    #: what a new one has in it, or ""
    about: str = ""
    #: it is in the Private Storage, or goes there
    stored: bool = False
    #: it is in the bag of the save, and moves there
    moved: bool = False
    #: the game hasn't shown it to the player yet
    new: bool = False
    #: the abyss gear in each open socket, 0 for an empty one
    sockets: tuple[int, ...] = ()
    #: where it is worn, None for what isn't
    worn_at: int | None = None
    #: the InventoryKey of a thing that is only shown here: a special good or
    #: a key item. No change can be made to it, so it has no settings.
    only_shown: int = 0

    @property
    def card(self) -> Card:
        """It as a card the mod maker's widgets show."""
        return Card(self.id, self.title, self.note, self.key, self.settings)

    @property
    def changed(self) -> bool:
        return any(s.changed for s in self.settings)


@dataclass(frozen=True)
class Change:
    """One line of the list of changes."""

    id: str
    text: str
    #: the card it is on: MONEY, ROOM, ``save_camp.CARD``, a ``SavedItem.id``,
    #: or one of the camp's resources', the skills', the map's, the people's
    #: or the Journal's
    card: str
    #: it follows from other changes, so it can't be taken back by itself
    follows: bool = False


@dataclass(frozen=True)
class AddPlan:
    """What :meth:`OpenSave.add` would do with an item."""

    #: how many (COUNT) or the refine level (REFINE) there is to choose,
    #: None when there is nothing to choose
    setting: Setting | None
    #: what to know about it first, or ""
    note: str = ""
    #: the card of the stack it goes on, "" when it takes a slot of its own
    onto: str = ""
    #: why it may not work, or ""
    warning: str = ""


@dataclass(frozen=True)
class _Added:
    """An item that isn't in the save yet."""

    offer: I.Offer
    slot: int
    number: int
    count: int
    level: int
    place: int = BAG


#: (type, kind, size) of everything that is read or changed
_SCHEMA = {
    "InventorySaveData": {"_inventorylist": ("ReflectObject", 6, 0)},
    "InventoryElementSaveData": {
        "_inventoryKey": ("InventoryKey", 0, 2),
        "_itemList": ("ReflectObject", 6, 0)},
    "ItemSaveData": {
        "_itemNo": ("ItemNo", 0, 8), "_itemKey": ("ItemKey", 0, 4),
        "_slotNo": ("TItemSlotNo", 0, 2),
        "_stackCount": ("TStackCount", 0, 8),
        "_enchantLevel": ("TEnchantLevel", 0, 2)},
    "EquipmentSaveData": {"_list": ("ReflectObject", 6, 0)},
}
_LOBBY_SCHEMA = {
    "LobbySaveData": {"_slotSaveData": ("ReflectObject", 4, 8)},
    "SlotSaveData": {"_generatedTime": ("Ctc64", 0, 8),
                     "_customDisplayName": ("staticstringA", 1, 1)},
}
_NO_NUMBER = (1 << 64) - 1
#: ReserveSlotKey of the slot of the arrows
_AMMO = 1000000


def _check_type(t: F.TypeDef) -> None:
    """That what is read of this type is stored the way it is read."""
    wanted = _SCHEMA.get(t.name) or _LOBBY_SCHEMA.get(t.name)
    if wanted is None:
        raise F.UnknownSave(f"an unexpected {t.name}")
    has = {f.name: (f.type, f.kind, f.size) for f in t.fields}
    if any(has.get(n) != w for n, w in wanted.items()):
        raise F.UnknownSave(f"{t.name} is stored differently")


def _check_schema(body: F.Body) -> None:
    for name in _SCHEMA:
        got = [t for t in body.types if t.name == name]
        if len(got) != 1:
            raise F.UnknownSave(f"{len(got)} types named {name}")
        _check_type(got[0])


#: held while the game's tables are read
_READING = threading.Lock()


@contextmanager
def _one_reader(cancelled: Callable[[], bool]) -> Iterator[None]:
    """One at a time at the game's tables: the map, the people and the
    Journal are read by workers of their own."""
    while not _READING.acquire(timeout=.1):
        if cancelled():
            raise LoadCancelled
    try:
        yield
    finally:
        _READING.release()


def _extras(x: F.Obj) -> dict[str, Any]:
    """What is drawn of an item besides its picture and numbers."""
    opened = x.int("_validSocketCount", 0)
    return {"new": bool(x.int("_isNewMark", 0)), "sockets": tuple(
        s.int("_itemKey", 0)
        for s in x.list("_socketSaveDataList")[:opened])
        if opened and x.has("_socketSaveDataList") else ()}


def _items(objects: Iterable[Any]) -> Iterator[F.Obj]:
    return (o for o in objects if isinstance(o, F.Obj)
            and o.type.name == "ItemSaveData" and o.has("_itemKey"))


class OpenSave:
    """A save as it was read, and the changes to it. Nothing is written
    before :func:`save`. Not thread-safe: leave it alone while a worker
    saves it."""

    def __init__(self, slot: Slot, raw: bytes, lobby: bytes, body: F.Body,
                 about: _About, catalog: Catalog | None):
        self.slot = slot
        self.name, self.saved = about.name, about.saved
        self._about = about
        self._raw, self._lobby, self._body = raw, lobby, body
        self._catalog = catalog
        #: card id -> the item's place in the body
        self._at: dict[str, tuple] = {}
        #: (card id, setting) -> the new stored value
        self._edits: dict[tuple[str, str], int] = {}
        #: card id -> an item to add
        self._added: dict[str, _Added] = {}
        self._made = 0                          # cards of added items so far
        #: what went with a change that was taken back, for :meth:`went`
        self._went: Counter[str] = Counter()
        #: the same for the character, who isn't moved any more
        self._stays = ""
        #: items whose number can't be changed
        self._stuck: set[int] = set()
        #: card id -> its slot in the bag or the storage of the save
        self._slots: dict[str, int] = {}
        #: card id of something in the bag -> the slot of the storage that it
        #: moves to
        self._stored: dict[str, int] = {}
        #: card id -> when it came into the bag
        self._since: dict[str, int] = {}
        #: item -> what ``save_storage.stores`` says of it
        self._goes: dict[int, tuple[bool, int, bool]] = {}
        _check_schema(body)
        inventory = body.block("InventorySaveData")
        nth, bag = _bag(inventory)
        block = next(i for i, b in enumerate(body.blocks) if b is inventory)
        self._path = (block, "_inventorylist", nth, "_itemList")
        #: where the list of the storage is, None when the save has none
        self._chest_path: tuple | None = None
        #: how many slots the storage has, None when that can't be told, and
        #: why nothing can be put in it, or ""
        self.storage_size = R.size(body, catalog)
        self.storage_note = R.why_not(body, self.storage_size)
        #: that CDUMM made the camp the full-size one, or None, why that
        #: can't be told, or "", and how big the storage was before
        self._made_full: C.Made | None = None
        self._whose, self._note_unread = "", False
        try:
            self._made_full, self._whose = C.find(
                body, _camps_made(slot), about.when)
        except (OSError, ValueError):
            if C.LEVELS & (R.levels_on(body) or set()):
                self._whose, self._note_unread = C.UNREAD, True
        # without the note, what may have been added doesn't count
        self._small_size = R.size(
            body, catalog, self._made_full.added if self._made_full else
            C.LEVELS if self._note_unread else ())
        #: where the camp is in the save, once it was asked
        self._camp_at: L.Camp | None = None
        #: why the camp can't be made bigger and smaller, once it is known
        self._camp_whys: dict[bool, str] = {}
        chest: list[F.Obj] = []
        for i, b in enumerate(inventory.list("_inventorylist")):
            if b.int("_inventoryKey") == STORAGE:
                self._chest_path = (block, "_inventorylist", i, "_itemList")
                chest = b.list("_itemList")
        self._money, self.money_note = self._read_money(bag)
        self._stock = U.read(body, catalog)
        self._at |= {f"{U.CARD}{k}": at
                     for k, at in self._stock.places.items()}
        numbers = Counter(x.int("_itemNo") for x in _items(
            [*bag.list("_itemList"), *chest]))
        self._bag = self._read_things("bag", self._path,
                                      bag.list("_itemList"), numbers)
        self._chest = self._read_things("store", self._chest_path, chest,
                                        numbers) if chest else ()
        self._taken = {n for x in bag.list("_itemList")
                       if (n := x.int("_slotNo")) is not None}
        self._chest_taken = {n for x in chest
                             if (n := x.int("_slotNo")) is not None}
        self._more_slots = bag.int("_varyExpandSlotCount", 0) \
            if I.knows(body.types) else 0
        #: the special goods and the key items, only to be shown: they are
        #: in none of the lists above, which all changes go by
        self._shown_only = {
            kind: self._read_shown(kind, name, inventory)
            for kind, name in ((K.SPECIAL_GOODS, "special"),
                               (K.KEY_ITEMS, "key"))}
        #: the knowledge the player has, for the '?'
        self._read = {x.int("_key") for b in body.blocks
                      if b.type.name == "KnowledgeSaveData"
                      for x in b.list("_list")}
        self._coins = [x.int("_stackCount", 1) for _i, x in _coppers(bag)]
        # what a quick slot holds isn't in the bag
        self._quick = {x.int("_itemKey") for q in
                       body.block("EquipmentSaveData").walk()
                       if q.type.name == "UseItemReserveSlotElementSaveData"
                       for x in _items(q.values)}
        self._numbers = I.used_numbers(body)
        #: item -> how many, and how many slots they take, with the quest
        #: items, and how many of those slots are free
        self._quest_items = Counter(), Counter(), 0
        for b in inventory.list("_inventorylist"):
            if b.int("_inventoryKey") == I.QUEST_BAG:
                things = b.list("_itemList")
                for x in things:
                    self._quest_items[0][x.int("_itemKey")] += x.int(
                        "_stackCount", 1)
                    self._quest_items[1][x.int("_itemKey")] += 1
                self._quest_items = (*self._quest_items[:2],
                                     N.QUEST_SLOTS - len(things))
        #: what the player has for the quests, and what that was read from
        self._had: tuple[tuple, Q.Bag] | None = None
        book = T.load_book(catalog)
        #: The skills, None when the game's tables couldn't be read. Their
        #: changes are in ``_edits`` too.
        self.skills = T.Skills(body, book, self._edits) \
            if book is not None else None
        #: The world map, None before :meth:`open_map` and when the game's
        #: files couldn't be read. Its changes are in ``_edits`` too.
        self.map: M.MapEdits | None = None
        #: The people, None before :meth:`open_people` and when the game's
        #: files couldn't be read. Their changes are in ``_edits`` too.
        self.people: P.PeopleEdits | None = None
        #: The Journal, the same way, by :meth:`open_journal`.
        self.journal: N.JournalEdits | None = None
        #: What the character wears. It can't be changed: the game may keep
        #: a second copy of it.
        self.worn: tuple[SavedItem, ...] = tuple(
            SavedItem(f"worn/{i}", x.int("_itemKey"), self._title(x),
                      x.int("_stackCount", 1), x.int("_enchantLevel", 0),
                      worn=True, note=tr("save.save.item_worn"),
                      worn_at=x.int("_slotNo", 0), **_extras(x))
            for i, x in enumerate(_items(
                e.raw("_item") for e in
                body.block("EquipmentSaveData").list("_list"))))
        #: The arrows that are ready to shoot: a stack in the bag of the
        #: save, or None.
        self._ammo = self._read_ammo()
        # read here, by a worker, and not when it is drawn
        K.prepare(catalog, {COPPER, *(it.key for it in (
            *self._bag, *self._chest, *self.worn, *self.special,
            *self.key_items))})

    def dlc_access(self, *tables: str) -> dlc_gate.DlcAccess:
        """Whether what comes with the DLC may be changed in this save;
        ``tables`` are ones of the DLC's that have to be readable for it.
        Takes a moment the first time."""
        return dlc_gate.access(self._catalog, self._about.dlcs,
                               tables=tables)

    def open_map(self, cancelled: Callable[[], bool] = lambda: False
                 ) -> M.MapEdits | None:
        """Read the world map, which takes some seconds the first time: call
        it from a worker. ``cancelled`` is as for ``map_tables.load_map``."""
        with _one_reader(cancelled):
            book = W.load_map(self._catalog, cancelled)
            if self.map is None and book is not None:
                self.map = M.MapEdits(self._body, book, self._edits,
                                      self.dlc_access(*W.DLC_TABLES))
        return self.map

    def open_people(self, cancelled: Callable[[], bool] = lambda: False
                    ) -> P.PeopleEdits | None:
        """Read the people, as :meth:`open_map` does the map. The first time
        takes about ten seconds."""
        with _one_reader(cancelled):
            book = PT.load_people(self._catalog, cancelled)
            if self.people is None and book is not None:
                self.people = P.PeopleEdits(
                    self._body, book, self._edits,
                    self.dlc_access(*PT.DLC_TABLES), self._new_level,
                    lambda step, state: self.journal.planned(step, state)
                    if self.journal is not None else state)
        return self.people

    def open_names(self, cancelled: Callable[[], bool] = lambda: False
                   ) -> None:
        """Read what gives the names in the notifications of the Journal,
        which are the people and the map."""
        self.open_people(cancelled)
        self.open_map(cancelled)

    def names(self, everything: bool = False) -> A.Later:
        """The names that were read. Who or what the player doesn't know yet
        is only named with ``everything``."""
        p, m = self.people, self.map
        return A.Later(
            p and (lambda key: p.called(key, everything)),
            m and (lambda key: m.place(key, everything)), m and m.thing)

    def twin(self, changes: tuple | None = None) -> OpenSave:
        """This save once more, to try things out on: nothing that is changed
        there changes anything here. It has the same changes, or those that
        :meth:`changes_now` gave before, and reads the same parts. Call it
        from the worker that read them."""
        out = OpenSave(self.slot, self._raw, self._lobby, self._body,
                       self._about, self._catalog)
        out.bring_back(self.changes_now() if changes is None else changes)
        for mine, read in ((self.map, out.open_map),
                           (self.people, out.open_people),
                           (self.journal, out.open_journal)):
            if mine is not None:
                read()
        if self.journal is not None and self.journal.work is not None \
                and out.journal is not None:
            out.journal.work.everything = self.journal.work.everything
        return out

    def changes_now(self) -> tuple:
        """The changes there are, for :meth:`bring_back` and
        :meth:`twin`."""
        return dict(self._edits), dict(self._added), dict(self._stored)

    def take_over(self, changes: tuple) -> None:
        """Have the changes that a :meth:`twin` came to, in place of those
        there are now."""
        mine = dict(self._edits)
        self.bring_back(changes)
        if self.map is not None:
            self.map.remember(mine)

    def _new_level(self, know: int) -> int:
        """The level at which the changes put in a piece of knowledge."""
        return self.map is not None and self.map.adds(know) \
            or self.journal is not None and self.journal.new_level(know)

    def open_journal(self, cancelled: Callable[[], bool] = lambda: False
                     ) -> N.JournalEdits | None:
        """Read the Journal, which takes about ten seconds the first
        time: call it from a worker, like :meth:`open_map`."""
        with _one_reader(cancelled):
            book = J.load_journal(self._catalog, cancelled)
            if self.journal is None and book is not None:
                self.journal = N.JournalEdits(
                    self._body, book, self._edits,
                    self.dlc_access(*J.DLC_TABLES), self._no_number,
                    lambda edits: self.map.learned(edits) if self.map
                    else set(), self._catalog.item_title,
                    lambda know, edits: self.map and self.map.adds(
                        know, edits) or self.people and self.people.adds(
                        know, edits) or 0, self._bag_for_quests)
        return self.journal

    def _bag_for_quests(self, was: bool = False) -> Q.Bag | None:
        """What the player has with the changes, as the quests want to know
        it, or None when the game's tables don't say how big the bag is. The
        same one until something in it changes. ``was`` asks for what the
        save has without them."""
        if was:
            got = self._bag_for_quests()
            if got is None or not any(self._had[0][:3]):
                return got
            count = Counter(self._quest_items[0])
            slots = Counter(self._quest_items[1])
            for it in self._bag:
                count[it.key] += it.count
                slots[it.key] += 1
            if self._money is not None:
                count[COPPER] = self._money.original
            return replace(
                got, count=count, slots=slots, room=sum(
                    n not in self._taken for n in range(
                        self._bag_size(True))),
                movable=len(self._movable(True)), chest=self._chest_free(True))
        work = self.journal.work if self.journal is not None else None
        now = (tuple((k, v) for k, v in self._edits.items()
                     if k[0] in (MONEY, B.CARD) or k[0].startswith("bag/")),
               tuple(self._added.values()), tuple(self._stored.items()),
               work is not None and tuple(work.restarting),
               self._edits.get(_CAMP))
        if self._had is not None and self._had[0] == now:
            return self._had[1]
        room = self._bag_size()
        if room is None:
            return None
        count, slots = Counter(self._quest_items[0]), Counter(
            self._quest_items[1])
        for it in self.bag:
            count[it.key] += it.count
            slots[it.key] += 1
        fixed = self._quick | self._stuck
        if self.money is None:
            fixed = fixed | {COPPER}
        else:
            count[COPPER] = self.money.value
        taken = self._taken_in(BAG)
        numbers = I.free_numbers(self._numbers | {
            a.number for a in self._added.values()}, self._about.counter)
        why = self.cant_add()
        # that many are far more than all quests together need
        left = 0 if why else sum(1 for _n in islice(numbers, 999))
        got = Q.Bag(count, slots, sum(n not in taken for n in range(room)),
                    self._quest_items[2], frozenset(fixed), left,
                    why or tr("save.save.quest_no_numbers"), why,
                    room if self.bag_needs_mod
                    or any(n >= room for n in taken) else 0,
                    movable=len(self._movable()), chest=self._chest_free(),
                    stores=self._gifts_stored())
        self._had = now, got
        return got

    # -- the Private Storage --------------------------------------------

    def _bag_size(self, was: bool = False) -> int | None:
        """The slots of the bag that count, None when the game's tables
        don't say. Those the game only gives with a mod don't: nothing here
        knows whether that will be on. ``was`` leaves out the changes."""
        size = I.bag_room(self._catalog)
        return None if size is None \
            else min(self.bag_size if was else self.bag_next, size[1])

    @property
    def bag_size(self) -> int:
        """The slots of the bag as the save has it. The game may give fewer:
        :attr:`bag_most`."""
        return I.bag_room(self._catalog)[0] + self._more_slots

    @property
    def bag_next(self) -> int:
        """The same with the changes."""
        return self._edits.get(_SIZE, self.bag_size)

    @property
    def bag_most(self) -> int:
        """The most slots the game gives the bag without a mod."""
        return I.bag_room(self._catalog)[1]

    @property
    def bag_used(self) -> int:
        """How many slots of the bag are taken with the changes."""
        return len(self._taken_in(BAG))

    @property
    def bag_past(self) -> int:
        """How many of those are past what the game gives without a mod."""
        return sum(n >= self.bag_most for n in self._taken_in(BAG))

    @property
    def bag_change(self) -> bool:
        """Whether the changes give the bag another size."""
        return _SIZE in self._edits

    @property
    def bag_needs_mod(self) -> bool:
        """Whether the save has, with the changes, a bag that the game cuts
        without a mod."""
        return not self.bag_note and self.bag_next > self.bag_most

    @property
    def bag_note(self) -> str:
        """Why nothing is known of the bag's size, or ""."""
        if self._catalog is None:
            return tr("save.save.bag_no_items")
        if not I.knows(self._body.types) \
                or I.bag_room(self._catalog) is None:
            return tr("save.save.bag_size_unknown")
        return ""

    def bag_setting(self) -> Setting:
        """The size of the bag to choose: never less than the save has, nor
        so few that something stands past the end. Raises
        :class:`SaveProblem` when there is nothing to choose."""
        if self.bag_note:
            raise SaveProblem(self.bag_note)
        size = self.bag_size
        # what moves to the storage may still come back
        lo = max(size, 1 + max(self._taken | self._taken_in(BAG), default=0))
        hi = max(B.MOST, self.bag_most)
        if lo > hi or size == hi:
            raise SaveProblem(tr("save.save.bag_at_most", slots=f"{hi:,}"))
        return Setting(B.SLOTS, tr("save.save.bag_slots"),
                       max(self.bag_next, lo), size, lo, hi)

    def set_bag_size(self, slots: int) -> None:
        """Give the bag this many slots; what the save has takes the change
        back. Raises :class:`SaveProblem` or :class:`BadValue`."""
        if self.bag_note:
            raise SaveProblem(self.bag_note)
        if slots != self.bag_size:
            slots = check_value(self.bag_setting(), slots)
        then = min(slots, self.bag_most)
        for card, a in self._added.items():
            if a.place == BAG and a.slot >= then:
                raise SaveProblem(tr("save.save.bag_new_past_end",
                                     item=self.item(card).title))
        old = self.journal.problem() if self.journal is not None else ""
        was = self._edits.pop(_SIZE, None)
        if slots != self.bag_size:
            self._edits[_SIZE] = slots
        if self.journal is not None and was is not None and not old \
                and (why := self.journal.problem()):
            self._edits[_SIZE] = was
            raise SaveProblem(tr("save.save.bag_bigger_needed", why=why))

    def _place(self, card: str) -> int:
        """Where something is with the changes."""
        if card in self._added:
            return self._added[card].place
        return STORAGE if card in self._stored or card.startswith("store/") \
            else BAG

    def _taken_in(self, place: int) -> set[int]:
        """The slots that are taken with the changes."""
        mine = {a.slot for a in self._added.values() if a.place == place}
        if place == STORAGE:
            return self._chest_taken | mine | set(self._stored.values())
        return self._taken - {self._slots[c] for c in self._stored} | mine

    def _chest_slots(self) -> Iterator[int]:
        """The free slots of the storage, as the game fills it."""
        taken = self._taken_in(STORAGE)
        return (n for n in range(self.storage_fills or 0) if n not in taken)

    def _chest_free(self, was: bool = False) -> int:
        """How many slots of the storage may be used to make room in the
        bag. A few stay for the game itself."""
        if self.storage_note:
            return 0
        taken = self._chest_taken if was else self._taken_in(STORAGE)
        return max(0, sum(n not in taken
                          for n in range(self.storage_fills)) - R.KEPT)

    def _stores(self, key: int) -> tuple[bool, int, bool]:
        """Whether the storage takes an item, its biggest stack, and whether
        it can move there by itself."""
        if key not in self._goes:
            self._goes[key] = R.stores(self._catalog, key)
        return self._goes[key]

    def _in_chest(self, was: bool = False) -> set[int]:
        """The items that are in the storage."""
        return {it.key for it in (self._chest if was else self.storage)}

    def _gifts_stored(self) -> frozenset[int]:
        """Which of the things that CDUMM hands out for quests may go to the
        storage: no second stack of what is there."""
        work = self.journal.work if self.journal is not None else None
        if self.storage_note or work is None or work.book.works is None:
            return frozenset()
        there = self._in_chest()
        return frozenset(k for k, t in work.book.works.things.items()
                         if t.gift and self._stores(k)[0]
                         and (t.stack == 1 or k not in there))

    def _movable(self, was: bool = False) -> list[str]:
        """The things in the bag that can move to the storage when rewards
        need their slots, the one that is there the longest first and those
        the player changed last. Nothing that something else still needs in
        the bag, and nothing that frees no slot."""
        kinds = self.journal.still_moves() \
            if self.journal is not None and not self.storage_note else None
        size = self._bag_size(was)
        if kinds is None or size is None:
            return []
        takes, gives = kinds
        mine = set() if was else {card for card, _name in self._edits}
        away = set() if was else self._stored.keys()
        no = takes | self._stuck | self._quick
        there = self._in_chest(was)
        out = []
        for it in self._bag:
            if it.id in away or it.key in no or self._slots[it.id] >= size:
                continue
            _goes, stack, moves = self._stores(it.key)
            if not moves or stack > 1 and (it.key in gives
                                          or it.key in there):
                continue
            there.add(it.key)
            out.append(it.id)
        return sorted(out, key=lambda c: (c in mine, self._since[c],
                                          self._slots[c]))

    def first_to_move(self, n: int) -> list[SavedItem]:
        """What moves to the storage when ``n`` things have to make room."""
        return [self.item(c) for c in self._movable()[:n]] if n else []

    def making_room(self) -> list[SavedItem]:
        """What moves there for the rewards of all that is completed with
        the changes."""
        return self.first_to_move(self.journal.space().moves) \
            if self.journal is not None else []

    def _moves(self) -> dict[str, int]:
        """All that moves there, and to which slot."""
        return self._stored | dict(zip(
            (it.id for it in self.making_room()), self._chest_slots(),
            strict=False))

    def why_not_move(self, card: str) -> str:
        """Why something in the bag can't be moved to the storage, or ""."""
        if card in self._added:
            return tr("save.save.move_is_new")
        it = next((it for it in self._bag if it.id == card), None)
        if it is None or card in self._stored:
            return tr("save.save.move_not_in_bag")
        if self.storage_note:
            return self.storage_note
        if it.key in self._stuck | self._quick:
            return tr("save.save.move_quick_or_worn")
        goes, stack, _moves = self._stores(it.key)
        if not goes:
            return tr(_NOT_KEPT)
        if stack > 1 and it.key in self._in_chest():
            return tr("save.save.move_second_stack", item=it.title)
        return self._why_chest_full()

    def _why_chest_full(self) -> str:
        """Why the storage has no room for one more, or ""."""
        free = sum(1 for _n in self._chest_slots())
        if not free:
            slots = f"{self.storage_fills:,}"
            return tr("save.save.storage_full", slots=slots) \
                if self.storage_fills == self.storage_size \
                else tr("save.save.storage_part_full", slots=slots)
        s = self.journal.space() if self.journal is not None else Q.Space()
        kept = R.KEPT + s.moves + s.gifts if s.moves or s.gifts else 0
        return "" if free > kept else tr("save.save.storage_kept")

    # -- the full-size camp ---------------------------------------------

    @property
    def storage_fills(self) -> int | None:
        """How many slots of the storage CDUMM puts things in. Those of a camp
        it made bigger only count once the game has loaded that save and saved
        again."""
        return self._small_size if self._note_unread or self.camp_is_mine \
            and (self.camp_is_certain or _CAMP in self._edits) \
            else self.storage_size

    @property
    def storage_next(self) -> int | None:
        """How many slots it has once the changes are saved."""
        full = self._edits.get(_CAMP)
        return self.storage_size if full is None else \
            C.FULL_SIZE if full else self._small_size

    @property
    def storage_before(self) -> int | None:
        """How many it had before CDUMM made the camp bigger."""
        return self._small_size

    @property
    def camp_change(self) -> bool | None:
        """Whether the changes make the camp the full-size one, or (False)
        take that back. None when they do neither."""
        got = self._edits.get(_CAMP)
        return None if got is None else bool(got)

    @property
    def camp_is_mine(self) -> bool:
        """Whether CDUMM made the camp the full-size one, so it may be able
        to take that back. The player has to say so too when that isn't
        :attr:`camp_is_certain`."""
        return self._made_full is not None

    @property
    def camp_is_certain(self) -> bool:
        """Whether nobody but CDUMM can have made it that."""
        return self._made_full is not None \
            and C.is_certain(self._made_full, self._about.when)

    @property
    def camp_doubt(self) -> str:
        """Why CDUMM can't tell who made the camp bigger, or ""."""
        return self._whose

    def camp_jobs(self) -> tuple[C.Job, ...]:
        """The building jobs that the full-size camp skips."""
        return C.missing(self._body)

    def why_not_full(self) -> str:
        """Why the storage can't get all its slots, or ""."""
        if self.storage_note:
            return self.storage_note
        if self.storage_size >= C.FULL_SIZE:
            return tr("save.save.storage_has_all")
        if True not in self._camp_whys:
            self._camp_whys[True] = C.why_not_full(self._body, self._catalog)
        return self._camp_whys[True]

    def why_not_small(self) -> str:
        """Why a camp that CDUMM made bigger can't go back, or ""."""
        if self._made_full is None:
            return self._whose or tr("save.save.camp_not_mine")
        if False not in self._camp_whys:
            self._camp_whys[False] = C.why_not_back(self._body,
                                                    self._made_full)
        if why := self._camp_whys[False]:
            return why
        far = [it.title for it in self.storage
               if self.slot_of(it.id) >= self._small_size]
        if not far:
            return ""
        some = in_a_row(far) if len(far) < 6 else tr(
            "save.save.list_more", names=in_a_row(far[:4]),
            n=f"{len(far) - 4:,}")
        return trn("save.save.storage_past_small", len(far),
                   slots=f"{self._small_size:,}", items=some)

    def set_camp(self, full: bool) -> None:
        """Make the camp the full-size one, or take back that CDUMM did, now
        or before. Raises :class:`SaveProblem`."""
        if self._edits.get(_CAMP, full) != full:
            del self._edits[_CAMP]          # it wasn't saved yet
            return
        if why := self.why_not_full() if full else self.why_not_small():
            raise SaveProblem(why)
        was = self.journal.problem() if self.journal is not None else ""
        self._edits[_CAMP] = int(full)
        if self.journal is not None and not was \
                and (why := self.journal.problem()):
            del self._edits[_CAMP]
            raise SaveProblem(tr("save.save.storage_bigger_needed", why=why))

    # -- where the camp is ------------------------------------------------

    @property
    def camp_place(self) -> L.Camp:
        """Where the camp is once the changes are saved and the game has
        loaded them."""
        if (f"{QE.RESTART}{L.QUEST}", QE.ON) in self._edits:
            return L.Camp(why=L.UNKNOWN)
        if (f"{QE.FINISH}{L.QUEST}", QE.ON) in self._edits:
            return L.Camp(L.CITY, moves=True)
        return self._camp_was

    @property
    def _camp_was(self) -> L.Camp:
        """Where the save has the camp, without the changes."""
        if self._camp_at is None:
            self._camp_at = L.read(self._body, self._catalog)
        return self._camp_at

    @property
    def moves_camp(self) -> bool:
        """Whether the changes move the camp. Not when the save already waits
        for the game to do that."""
        return self.camp_place.moves and not self._camp_was.moves

    @property
    def goes_to_camp(self) -> bool:
        """Whether the changes put the character in the camp."""
        return _GO in self._edits

    def why_not_go(self) -> str:
        """Why the character can't be put in the camp, or ""."""
        camp = self.camp_place
        return camp.why if camp.spot is None else \
            L.why_not_go(self._body, camp.spot)

    def go_to_camp(self, on: bool) -> None:
        """Put the character in the camp, or leave its place alone. Raises
        :class:`SaveProblem`."""
        if not on:
            self._edits.pop(_GO, None)
            return
        if why := self.why_not_go():
            raise SaveProblem(why)
        self._edits[_GO] = 1

    def move(self, card: str) -> None:
        """Move something from the bag to the storage, with all it has.
        Raises :class:`SaveProblem`."""
        if why := self.why_not_move(card):
            raise SaveProblem(why)
        self._stored[card] = next(self._chest_slots())

    def _move_back(self, card: str) -> None:
        """Take a move back. Something new may be in its old slot: that gets
        another one."""
        if card not in self._stored:
            return
        slot = self._slots[card]
        other = next((c for c, a in self._added.items()
                      if a.place == BAG and a.slot == slot), None)
        if other is not None:
            taken = self._taken_in(BAG)
            free = next((n for n in range(self._bag_size() or 0)
                         if n not in taken), None)
            if free is None:
                raise SaveProblem(tr("save.save.move_back_no_slot",
                                     item=self.item(other).title))
            self._added[other] = replace(self._added[other], slot=free)
            self._slots[other] = free
        del self._stored[card]

    def _quests_wait(self) -> bool:
        """Whether the save may have quests or challenges that were completed
        or reset here and that the game hasn't loaded yet, without reading
        its tables: :meth:`_quests_changed`, or some step began at the last
        moment there is, which may be a challenge."""
        if self._catalog is None:
            return False
        try:
            block = self._body.block("QuestSaveData")
            last = QE.newest(block)
            return self._quests_changed() or any(
                x.int("_state") == Q.RUNS
                and 0 < last == x.int("_branchedTime", 0)
                for x in block.list("_missionStateList"))
        except (F.UnknownSave, LookupError, AttributeError, TypeError):
            return False

    def _quests_changed(self) -> bool:
        """The same for quests alone: some step is finished and hasn't the
        mark the game gives such a one, or a quest waits for nothing but
        itself."""
        try:
            block = self._body.block("QuestSaveData")
            return any(
                x.int("_state") == Q.FINISHED and Q.OVER.to_bytes(4, "little")
                not in (x.raw("_usedTagList") or b"")
                for x in block.list("_missionStateList")) or any(
                x.int("_state") == Q.WAITS
                and x.int("_delayedFromQuestKey") == x.int("_questKey")
                for x in block.list("_questStateList"))
        except (F.UnknownSave, LookupError, AttributeError, TypeError):
            return False

    def danger(self, cancelled: Callable[[], bool] = lambda: False) -> str:
        """Why the save may not be loaded in the game as it is, or "": quests
        completed here may ask for another character, or nobody can tell. It
        takes as long as :meth:`open_journal` when there are such quests, and
        no time when there are none."""
        changed = self._quests_changed()
        if self.journal is None and changed and self._catalog is not None:
            try:
                self.open_journal(cancelled)
            except LoadCancelled:
                raise
            except Exception as e:  # noqa: BLE001 - then nobody can tell
                logger.warning("save: its quests not looked at: %s: %s",
                               type(e).__name__, e)
        work = self.journal.work if self.journal is not None else None
        if changed and (work is None or work.shut or not work.book.quests):
            return QE.UNSURE
        return work.danger if work is not None else ""

    def _with_handed(self, edits: dict[tuple[str, str], int],
                     added: list[_Added], plan: Q.Finish,
                     moves: dict[str, int]
                     ) -> tuple[dict[tuple[str, str], int], list[_Added]]:
        """These changes to the bag, and what the quests that are completed
        need in it. It isn't kept anywhere, so it goes when they do. When the
        bag is full, what no quest takes goes to the storage. ``moves`` are
        the things that go there from the bag."""
        edits, added = dict(edits), list(added)
        there = Counter(islice(plan.stray, self.journal.space().gifts))
        left = {self._slots[c] for c in moves}
        numbers = I.free_numbers(
            self._numbers | {a.number for a in added}, self._about.counter)
        for key, n in plan.added.items():
            thing = self.journal.work.book.works.things[key]
            if key == COPPER:
                edits[MONEY, MONEY] = self.money.value + n
                continue
            if thing.bag != I.BAG:
                continue                    # the Journal puts those in
            for it in self.bag:
                more = min(n, thing.stack - it.count) \
                    if it.key == key and thing.stack > 1 else 0
                if more > 0:
                    n -= more
                    if it.added:
                        at = added.index(self._added[it.id])
                        added[at] = replace(added[at], count=it.count + more)
                    else:
                        edits[it.id, COUNT] = it.count + more
            for i in range(0, n, thing.stack):
                place = STORAGE if there[key] > 0 else BAG
                there[key] -= 1
                taken, size = (
                    self._taken - left, I.bag_room(self._catalog)[1]) \
                    if place == BAG else (
                    self._chest_taken | set(moves.values()),
                    self.storage_fills)
                taken = taken | {a.slot for a in added if a.place == place}
                added.append(_Added(
                    thing.offer, next(i for i in range(size)
                                      if i not in taken), next(numbers),
                    min(thing.stack, n - i), thing.offer.level, place))
        return edits, added

    def _title(self, x: F.Obj) -> str:
        key = x.int("_itemKey")
        return self._catalog.item_title(key) if self._catalog is not None \
            else tr("save.save.item_number", number=key)

    def _read_money(self, bag: F.Obj) -> tuple[Setting | None, str]:
        got = _coppers(bag)
        if len(got) != 1 or not got[0][1].has("_stackCount"):
            return None, tr("save.save.money_no_stack")
        i, x = got[0]
        self._at[MONEY] = (*self._path, i)
        now = x.int("_stackCount")
        return Setting(MONEY, tr("save.save.money"), now, now, 0,
                       max(MOST_COPPER, now), step=100,
                       unit=tr("save.save.money_unit"),
                       hint=tr("save.save.money_hint")), ""

    def _read_things(self, name: str, path: tuple, held: list[F.Obj],
                     numbers: Counter) -> tuple[SavedItem, ...]:
        """The things in the bag or in the storage. ``numbers`` are those of
        both."""
        things = [(i, x) for i, x in enumerate(held)
                  if x.type.name == "ItemSaveData" and x.has("_itemKey")]
        # quick slots can hold a whole copy of an item
        copies = {x.int("_itemNo") for b in self._body.blocks
                  if b.type.name in ("EquipmentSaveData",
                                     "MercenaryClanSaveData")
                  for x in _items(b.walk())}
        dlc = self.dlc_access(*I.DLC_TABLES) if any(
            I.needs_dlc(self._catalog, x.int("_itemKey"))
            for _i, x in things) else None
        out = []
        for i, x in things:
            key, no = x.int("_itemKey"), x.int("_itemNo")
            if key == COPPER:
                continue
            rule = I.rule(self._catalog, key, dlc)
            if not rule.note:
                if no in (None, _NO_NUMBER) or numbers[no] != 1:
                    rule = I.Rule(note=tr("save.save.item_twin"))
                elif no in copies:
                    rule = I.Rule(note=tr("save.save.item_in_quick_slot"))
            count, level = x.int("_stackCount", 1), x.int("_enchantLevel", 0)
            settings = []
            if rule.stack and x.has("_stackCount"):
                settings.append(Setting(
                    COUNT, tr("save.save.count"), count, count, 1,
                    max(rule.stack, count)))
            if rule.refine:
                settings.append(Setting(
                    REFINE, tr("save.save.refine_level"), level, level, 0,
                    max(rule.refine, level)))
            if name == "bag" and (no in (None, _NO_NUMBER)
                                  or numbers[no] != 1 or no in copies):
                self._stuck.add(key)
            card = f"{name}/{i}"
            self._at[card] = (*path, i)
            self._slots[card] = x.int("_slotNo", 0)
            self._since[card] = x.int("_timeWhenPushItem", 0)
            out.append(SavedItem(
                card, key, self._title(x), count, level,
                settings=tuple(settings), note=rule.note,
                stored=name == "store", **_extras(x)))
        return tuple(out)

    def _read_shown(self, kind: int, name: str, inventory: F.Obj
                    ) -> tuple[SavedItem, ...]:
        """The things of a place that CDUMM only shows, by their slots.
        They get no place in ``_at`` or ``_slots``, so nothing that changes,
        moves, counts or writes things can find them."""
        held = [x for b in inventory.list("_inventorylist")
                if b.int("_inventoryKey") == kind
                for x in _items(b.list("_itemList"))]
        return tuple(SavedItem(
            f"{name}/{i}", x.int("_itemKey"), self._title(x),
            x.int("_stackCount", 1), x.int("_enchantLevel", 0),
            note=tr("save.save.item_only_shown"), only_shown=kind,
            **_extras(x))
            for i, x in enumerate(sorted(
                held, key=lambda x: x.int("_slotNo", 0))))

    def _read_ammo(self) -> str | None:
        """The card of the stack in the bag that the slot of the arrows
        shows, or None. The save mostly names only a slot of the bag, and
        anything can lie there once the arrows are gone."""
        gear = self._body.block("EquipmentSaveData")
        at = next((x for x in (gear.list("_useItemSaveList")
                               if gear.has("_useItemSaveList") else ())
                   if x.int("_useItemReserveSlotKey") == _AMMO), None)
        if at is None or at.int("_inventoryType") != BAG:
            return None
        slot, key = at.int("_inventorySlotNo", 0), at.int("_itemKey")
        return next((it.id for it in self._bag if self._slots[it.id] == slot
                     and key in (None, it.key)
                     and K.look(self._catalog, it.key).ammo), None)

    # -- reading --------------------------------------------------------

    @property
    def money(self) -> Setting | None:
        """The money in Copper with the change in it, None when it can't be
        changed (``money_note`` says why)."""
        s = self._money
        return s and replace(s, value=self._edits.get((MONEY, MONEY),
                                                      s.value))

    @property
    def stock(self) -> dict[str, Setting]:
        """The camp's resources with the changes in them, by their cards."""
        return {card: replace(s, value=self._edits.get((card, COUNT),
                                                       s.value))
                for k, s in self._stock.settings.items()
                for card in (f"{U.CARD}{k}",)}

    @property
    def stock_note(self) -> str:
        """Why none of them can be changed, or ""."""
        return self._stock.note

    @property
    def stock_missing(self) -> tuple[tuple[str, str], ...]:
        """The ones that can't be changed, by name, and why."""
        return tuple((self._catalog.item_title(k), why)
                     for k, why in self._stock.whys.items())

    @property
    def stock_full(self) -> bool:
        """Whether :meth:`fill_stock` has nothing to do."""
        return all(s.value >= s.hi for s in self.stock.values())

    def fill_stock(self) -> None:
        """Set each of them to the most it may be."""
        for card, s in self.stock.items():
            self.set(card, COUNT, s.hi)

    @property
    def bag(self) -> tuple[SavedItem, ...]:
        """The things in the bag in its own order, without the money and
        with what was added. What moves out for rewards is still there."""
        got = [self._edited(it) for it in self._bag
               if it.id not in self._stored]
        got += [self._new(card) for card, a in self._added.items()
                if a.place == BAG]
        return tuple(sorted(got, key=lambda it: self._slots[it.id]))

    @property
    def storage(self) -> tuple[SavedItem, ...]:
        """The same of the Private Storage, with what the player moves
        there."""
        got = [self._edited(it) for it in self._chest]
        got += [self._edited(it) for it in self._bag if it.id in self._stored]
        got += [self._new(card) for card, a in self._added.items()
                if a.place == STORAGE]
        return tuple(sorted(got, key=lambda it: self.slot_of(it.id)))

    @property
    def storage_used(self) -> int:
        """How many slots of the storage are taken with the changes."""
        return len(self._taken_in(STORAGE))

    # -- as the game shows it -------------------------------------------

    @property
    def special(self) -> tuple[SavedItem, ...]:
        """The special goods. They can only be looked at."""
        return self._shown_only[K.SPECIAL_GOODS]

    @property
    def key_items(self) -> tuple[SavedItem, ...]:
        """The key items, the same way."""
        return self._shown_only[K.KEY_ITEMS]

    def listed(self, place: int = BAG) -> tuple[SavedItem, ...]:
        """What the list of the bag or the storage shows, in the game's
        order: by price, and in the bag the special goods and the key items
        come first. Another count or refine level moves nothing."""
        def by_price(things: tuple[SavedItem, ...]) -> list[SavedItem]:
            return sorted(things, key=lambda it: K.look(
                self._catalog, it.key).rank)
        if place == STORAGE:
            return tuple(by_price(self.storage))
        return tuple(it for part in (self.special, self.key_items, self.bag)
                     for it in by_price(part))

    @property
    def ammo(self) -> SavedItem | None:
        """The stack that the slot of the arrows shows, None when there is
        none or it leaves the bag."""
        return None if self._ammo is None or self._ammo in self._stored \
            else self.item(self._ammo)

    def shown(self, it: SavedItem) -> K.Shown:
        """All that is drawn of one of this save's things."""
        of = K.look(self._catalog, it.key)
        look = K.Shown(
            K.colour(of, None if it.worn else it.only_shown or
                     (STORAGE if it.stored else BAG)),
            of.tabs, of.kind, refine=it.refine)
        if it.worn:
            return replace(look, sockets=it.sockets, uses=of.uses)
        return replace(
            look, count=it.count if of.stack > 1 or it.count > 1 else None,
            sign=of.sign, cage=of.cage, new=it.new,
            unread=bool(of.reads) and self._read.isdisjoint(of.reads),
            slots=K.slots_for(of.stack, it.count))

    def fill(self) -> K.Fill:
        """The numbers under the bag with the changes."""
        coins = [self.money.value] if self.money else self._coins
        stack = K.look(self._catalog, COPPER).stack
        bag = self.bag
        return K.Fill(
            len(bag) + len(coins), len(self.key_items),
            None if self.bag_note else self._bag_size(),
            sum(self.shown(it).slots for it in bag)
            + sum(K.slots_for(stack, n) for n in coins))

    def money_slots(self) -> tuple[int, int]:
        """How many slots the game counts the money as, and how much of it
        goes in one, in Copper."""
        stack = K.look(self._catalog, COPPER).stack
        return (K.slots_for(stack, self.money.value) if self.money else 1,
                stack)

    def takes_most(self) -> list[tuple[str, int]]:
        """The three things in the bag that take the most slots, and how
        many. What takes only one isn't among them."""
        got = [(it.title, self.shown(it).slots) for it in self.bag]
        got.append((tr("save.save.money"), self.money_slots()[0]))
        return sorted((g for g in got if g[1] > 1),
                      key=lambda g: -g[1])[:3]

    def _new(self, card: str) -> SavedItem:
        """An added item as one of the bag's."""
        a = self._added[card]
        s = self._choice(a.offer, a.count, a.level)
        return SavedItem(card, a.offer.key,
                         self._catalog.item_title(a.offer.key), a.count,
                         a.level, settings=(self._hinted(a.offer.key, s),)
                         if s else (), added=True,
                         about=self._held(a.offer), stored=a.place == STORAGE,
                         new=True, sockets=(
                             *a.offer.held, *(0,) * I.SOCKETS)[:a.offer.opened])

    def _held(self, offer: I.Offer) -> str:
        """The abyss gear a new one has, which the game puts in it."""
        held = [self._catalog.item_title(k) for k in offer.held]
        if not held:
            return ""
        return tr("save.save.new_has_gear", items=in_a_row(held)) \
            if len(held) > 1 else \
            tr("save.save.new_has_one_gear", item=held[0])

    @staticmethod
    def _choice(offer: I.Offer, count: int, level: int) -> Setting | None:
        """What can be chosen of a new item."""
        if offer.stack > 1:
            return Setting(COUNT, tr("save.save.count"), count, None, 1,
                           offer.stack)
        if offer.refine:
            return Setting(REFINE, tr("save.save.refine_level"), level, None,
                           0, offer.refine)
        return None

    def _edited(self, it: SavedItem) -> SavedItem:
        mine = {s.name: v for s in it.settings
                if (v := self._edits.get((it.id, s.name))) is not None}
        if it.id in self._stored:
            it = replace(it, stored=True, moved=True)
        if not mine:
            return it
        it = replace(it, settings=tuple(
            self._hinted(it.key, replace(s, value=mine.get(s.name, s.value)))
            for s in it.settings))
        return replace(
            it, count=mine.get(COUNT, it.count),
            refine=mine.get(REFINE, it.refine))

    def _hinted(self, key: int, s: Setting) -> Setting:
        """This setting of the item ``key``. A count above what goes on one
        stack in the game says what that may mean."""
        stack = K.look(self._catalog, key).stack
        slots = K.slots_for(stack, s.value) if s.name == COUNT else 1
        return s if slots == 1 else replace(s, hint=tr(
            "save.save.count_takes_slots", stack=f"{stack:,}",
            slots=f"{slots:,}"))

    def item(self, card: str) -> SavedItem | None:
        if card in self._added:
            return self._new(card)
        return next((self._edited(it)
                     for it in (*self._bag, *self._chest, *self.worn,
                                *self.special, *self.key_items)
                     if it.id == card), None)

    def slot_of(self, card: str) -> int | None:
        """The slot in the bag or the storage with what the player chose."""
        return self._stored.get(card, self._slots.get(card))

    def place_of(self, card: str) -> tuple[int, int] | None:
        """Where something is once the save is written: its slot, and BAG or
        STORAGE. None when there is no such thing any more."""
        if card not in self._slots:
            return None
        if (slot := self._moves().get(card)) is not None:
            return slot, STORAGE
        return self._slots[card], self._place(card)

    def in_slot(self, slot: int, place: int = BAG) -> str | None:
        """The card of what is in this slot of the bag or the storage."""
        return next((c for c in self._slots if self.slot_of(c) == slot
                     and self._place(c) == place), None)

    def search(self, text: str, only_shown: bool = False
               ) -> list[SavedItem]:
        """The bag's, the storage's and then the worn items whose name holds
        every word. With ``only_shown`` the special goods and the key items
        come before them, and the lists are in the game's order."""
        words = text.casefold().split()
        things = (*self.listed(), *self.listed(STORAGE)) if only_shown \
            else (*self.bag, *self.storage)
        return [it for it in (*things, *self.worn)
                if all(w in it.title.casefold() for w in words)]

    def _setting(self, card: str, name: str) -> Setting:
        if card == MONEY:
            s = self.money
        elif card.startswith(U.CARD):
            s = self.stock.get(card)
        else:
            it = self.item(card)
            s = next((s for s in it.settings if s.name == name), None) \
                if it is not None else None
        if s is None or s.name != name:
            raise SaveProblem(tr("save.save.cant_change"))
        return s

    def changes(self) -> list[Change]:
        """Every change as a sentence, in the order they were made, the
        items that were added last."""
        self.settle()
        out: list[Change] = []
        lines: set[str] = set()             # the skills' so far
        for (card, name), value in self._edits.items():
            if card.startswith(N.CARD):
                continue
            if card.startswith(T.CARD):
                line = self.skills.line_of(card, name)
                if line and line not in lines:
                    lines.add(line)
                    out.append(Change(f"{line}|{T.LEVEL}",
                                      self.skills.change_text(line), line))
                continue
            if card.startswith(M.CARD):
                if text := self.map.change_text(card):
                    out.append(Change(f"{card}|{name}", text, card))
                continue
            if card.startswith(P.CARD):
                if got := self.people.change(card, name):
                    out.append(Change(f"{got[0]}|{name}", got[1], got[0]))
                continue
            if card == C.CARD:
                out.append(Change(f"{card}|{name}", tr(
                    "save.save.change_camp_full" if value
                    else "save.save.change_camp_back",
                    before=f"{self.storage_size:,}",
                    after=f"{self.storage_next:,}"), card))
                continue
            if card == L.CARD:
                out.append(Change(f"{card}|{name}", tr(
                    _MOVED_TO[self.camp_place.spot.name]), card))
                continue
            if card == B.CARD:
                before, after = f"{self.bag_size:,}", f"{value:,}"
                out.append(Change(f"{card}|{name}", tr(
                    "save.save.change_bag_mod", before=before, after=after,
                    most=f"{self.bag_most:,}", mod=B.MOD_NAME)
                    if value > self.bag_most else tr(
                    "save.save.change_bag", before=before, after=after),
                    card))
                continue
            s = self._setting(card, name)
            if card == MONEY:
                text = tr("save.save.change_money",
                          before=money_text(s.original),
                          after=money_text(s.value))
            elif card.startswith(U.CARD):
                text = tr("save.save.change_stock", item=s.label,
                          before=f"{s.original:,}", after=f"{s.value:,}")
            else:
                stored = self._place(card) == STORAGE
                text = tr({
                    (COUNT, False): "save.save.change_count",
                    (COUNT, True): "save.save.change_count_stored",
                    (REFINE, False): "save.save.change_refine",
                    (REFINE, True): "save.save.change_refine_stored",
                }[name, stored], item=self.item(card).title,
                    before=s.original_text, after=s.text)
            out.append(Change(f"{card}|{name}", text, card))
        if self.journal is not None:
            out += [Change(f"{card}|{N.ON}", text, card)
                    for card, text in self.journal.changes()]
        for card, a in self._added.items():
            title = self._catalog.item_title(a.offer.key)
            stored = a.place == STORAGE
            if a.offer.stack > 1:
                text = tr("save.save.change_added_count_stored" if stored
                          else "save.save.change_added_count", item=title,
                          count=f"{a.count:,}")
            elif a.offer.refine:
                text = tr("save.save.change_added_refine_stored" if stored
                          else "save.save.change_added_refine", item=title,
                          level=a.level)
            else:
                text = tr("save.save.change_added_stored" if stored
                          else "save.save.change_added", item=title)
            out.append(Change(f"{card}|{ADDED}", text, card))
        out += [Change(f"{card}|{MOVED}", tr(
            "save.save.change_moved", item=self.item(card).title), card)
            for card in self._stored]
        if n := len(self.making_room()):
            out.append(Change(f"{ROOM}|{MOVED}", trn(
                "save.save.change_room", n), ROOM, True))
        return out

    def settle(self) -> int:
        """Take out what can't be there without a change that was taken
        back: a quest still needs it to be found in the game then. Gives how
        many things went; :meth:`went` says which."""
        met = self.people.settle() if self.people is not None else 0
        found = self.journal.settle() if self.journal is not None else 0
        why = self.why_not_go() if self.goes_to_camp else ""
        if why:
            self.go_to_camp(False)
            self._stays = tr("save.save.went_place_unknown") \
                if self.camp_place.spot is None \
                else tr("save.save.went_place", why=why)
        self._went += Counter(met=met, found=found)
        return met + found + bool(why)

    def went(self) -> str:
        """What :meth:`settle` took out since this was asked before, as a
        sentence, or ""."""
        met, found = self._went["met"], self._went["found"]
        stays, self._stays = self._stays, ""
        self._went.clear()
        if found and met:
            text = trn("save.save.went_one_known_and_met" if found == 1
                       else "save.save.went_known_and_met", met,
                       known=f"{found:,}")
        elif found:
            text = trn("save.save.went_known", found)
        else:
            text = trn("save.save.went_met", met) if met else ""
        return " ".join(filter(None, (text, stays)))

    # -- adding ---------------------------------------------------------

    def cant_add(self) -> str:
        """Why nothing at all can be added to this save, or ""."""
        if self._catalog is None:
            return tr("save.save.add_no_game_folder")
        if not I.knows(self._body.types) or not self._about.when \
                or not self._about.counter:
            return tr("save.save.add_save_unknown")
        return ""

    def read_offers(self, place: int = BAG) -> dict[int, str]:
        """Every item: "" when it can be added to this save as it is now,
        else why it can't, as :meth:`plan` says. The first time takes a few
        seconds: call it from a worker. Raises :class:`MakerError`."""
        known = I.offers(self._catalog)
        lock = self.dlc_access(*I.DLC_TABLES).why if any(
            o.dlc for o in known.items.values()) else ""
        full = self.no_room(place)
        got = known.whys | {
            k: (o.dlc and lock) or self._why_kind(k, place) or full
            for k, o in known.items.items()}
        # more of what is there needs no slot, but room on its stack
        bag: dict[int, list[SavedItem]] = {}
        for it in self._things(place):
            bag.setdefault(it.key, []).append(it)
        for key in bag.keys() | (self._quick if place == BAG else set()):
            offer = known.items.get(key)
            if offer is None or (offer.dlc and lock):
                continue
            try:
                if self._plan_stack(offer, bag.get(key, []), place) \
                        is not None:
                    got[key] = ""
            except SaveProblem as e:
                got[key] = str(e)
        return got

    def _things(self, place: int) -> tuple[SavedItem, ...]:
        return self.storage if place == STORAGE else self.bag

    def _why_kind(self, key: int, place: int) -> str:
        """Why an item never goes in a place, or ""."""
        return tr(_NOT_KEPT) if place == STORAGE \
            and not self._stores(key)[0] else ""

    def no_room(self, place: int = BAG) -> str:
        """Why the bag or the storage takes nothing new, only more on a
        stack it has, or "". Raises :class:`MakerError`."""
        try:
            self._free_slot(I.offers(self._catalog), place)
            self._free_number()
        except SaveProblem as e:
            return str(e)
        return ""

    def _bag_uses_dlc(self) -> bool:
        """Whether a change is to an item that only the DLC has or gives."""
        cards = {card for card, _name in self._edits}
        return any(a.offer.dlc for a in self._added.values()) or any(
            it.id in cards and I.needs_dlc(self._catalog, it.key)
            for it in (*self._bag, *self._chest))

    def plan(self, key: int, place: int = BAG) -> AddPlan:
        """What adding the item ``key`` to the bag or the storage means.
        Raises :class:`SaveProblem` when it can't be added. Needs
        ``save_items.offers`` to have been read, or it takes a few
        seconds."""
        why = self.cant_add()
        if why:
            raise SaveProblem(why)
        try:
            known = I.offers(self._catalog)
        except MakerError as e:
            raise SaveProblem(str(e)) from None
        offer = known.items.get(key)
        if offer is None:
            raise SaveProblem(known.whys.get(key)
                              or tr("save.save.add_no_such_item"))
        if offer.dlc and not (dlc := self.dlc_access(*I.DLC_TABLES)).open:
            raise SaveProblem(dlc.why)
        if why := self._why_kind(key, place):
            raise SaveProblem(why)
        if (more := self._plan_stack(
                offer, [it for it in self._things(place) if it.key == key],
                place)) is not None:
            return more
        self._free_slot(known, place)
        self._free_number()
        note = " ".join(filter(None, (offer.origin, self._held(offer))))
        if offer.dlc:
            note = " ".join(filter(None, (
                tr("save.save.add_of_dlc", dlc=dlc.name), note)))
        return AddPlan(self._choice(offer, 1, offer.level), note,
                       warning=offer.warning)

    def _plan_stack(self, offer: I.Offer, same: list[SavedItem],
                    place: int) -> AddPlan | None:
        """:meth:`plan` for what goes on a stack; ``same`` are those that are
        there. None when it takes a slot of its own."""
        if offer.stack == 1:
            return None
        title = self._catalog.item_title(offer.key)
        if same:
            return self._plan_onto(title, offer, same, place)
        if place == BAG and offer.key in self._quick:
            raise SaveProblem(tr("save.save.add_quick_slot", item=title))
        return None

    def _plan_onto(self, title: str, offer: I.Offer, same: list[SavedItem],
                   place: int) -> AddPlan:
        """More of what a place has goes on the stack it has: no save shows
        two stacks of one thing in it."""
        stored = place == STORAGE
        for it in same:
            s = next((s for s in it.settings if s.name == COUNT), None)
            room = s.hi - s.value if s is not None else 0
            if room > 0:
                return AddPlan(
                    Setting(COUNT, tr("save.save.count"), 1, None, 1, room),
                    tr("save.save.add_onto_stored" if stored
                       else "save.save.add_onto", count=f"{it.count:,}"),
                    it.id)
        why = next((it.note for it in same if it.note), "")
        if why:
            raise SaveProblem(tr("save.save.add_stack_stuck_stored" if stored
                                 else "save.save.add_stack_stuck", item=title,
                                 why=why))
        most = max(it.count for it in same)
        raise SaveProblem(tr("save.save.add_stack_full_stored" if stored
                             else "save.save.add_stack_full", item=title,
                             count=f"{most:,}", most=f"{offer.stack:,}"))

    def _free_slot(self, known: I.Offers, place: int = BAG) -> int:
        """The first empty slot of the bag or the storage, as the game fills
        it."""
        if place == STORAGE:
            if why := self.storage_note or self._why_chest_full():
                raise SaveProblem(why)
            return next(self._chest_slots())
        room = self._bag_size()
        taken = self._taken_in(BAG)
        free = [n for n in range(room) if n not in taken]
        kept = self.journal.plan().slots + self.journal.pay_slots() \
            if self.journal is not None else 0
        if free and len(free) <= kept:
            raise SaveProblem(tr("save.save.bag_kept"))
        got = next(iter(free), None)
        if got is None:
            # A bag mod can give more slots than the game's table knows. What
            # is put there may be gone without the mod, so only these count.
            raise SaveProblem(" ".join((
                tr("save.save.bag_full", slots=room),
                *([tr("save.save.bag_things_past")]
                  if any(n >= room for n in taken) else ()))))
        return got

    def _free_number(self) -> int:
        """A number for a new item. Only one the game has gone past will
        do: it would give any other to something else later. What the Journal
        adds gets its numbers when the save is written, so this leaves as
        many as it needs."""
        mine = {a.number for a in self._added.values()}
        got = next(islice(
            I.free_numbers(self._numbers | mine, self._about.counter),
            self.journal.new_items() if self.journal else 0, None), None)
        if got is None:
            raise SaveProblem(tr("save.save.add_no_numbers"))
        return got

    def _no_number(self) -> str:
        """Why the save can't take one more item, or ""."""
        why = self.cant_add()
        if not why:
            try:
                self._free_number()
            except SaveProblem as e:
                why = str(e)
        return why

    def add(self, key: int, value: int | None = None, place: int = BAG
            ) -> str:
        """Add the item ``key`` to the bag or the storage; ``value`` is the
        count or the refine level that :meth:`plan` offers, None for the one
        it shows. Returns the card it is on: a stack that is there already,
        or a new one. Raises :class:`SaveProblem` or :class:`BadValue`."""
        p = self.plan(key, place)
        if p.setting is not None:
            value = check_value(p.setting, p.setting.value
                                if value is None else value)
        if p.onto:
            self.set(p.onto, COUNT, self.item(p.onto).count + value)
            return p.onto
        known = I.offers(self._catalog)
        offer = known.items[key]
        self._made += 1
        card = f"new/{self._made}"
        self._added[card] = _Added(
            offer, self._free_slot(known, place), self._free_number(),
            value if offer.stack > 1 else 1,
            value if offer.stack == 1 and offer.refine else offer.level,
            place)
        self._slots[card] = self._added[card].slot
        return card

    # -- changing -------------------------------------------------------

    def set(self, card: str, name: str, stored: int) -> None:
        """Set the money (``set(MONEY, MONEY, copper)``), an item's COUNT or
        REFINE, or the COUNT of one of the camp's resources. Raises :class:`BadValue` when the value isn't taken."""
        s = self._setting(card, name)
        stored = check_value(s, stored)
        if card in self._added:
            self._added[card] = replace(
                self._added[card],
                **{"count" if name == COUNT else "level": stored})
        elif stored == s.original:
            self._edits.pop((card, name), None)
        else:
            self._edits[card, name] = stored

    def set_text(self, card: str, name: str, text: str) -> None:
        """:meth:`set` from what the user typed."""
        self.set(card, name, parse_text(self._setting(card, name), text))

    def step(self, card: str, name: str, n: int) -> None:
        """The - and + buttons: ``n`` steps down or up, within limits."""
        s = self._setting(card, name)
        self.set(card, name, max(s.lo, min(s.hi, s.value + n * s.step)))

    def undo(self, change_id: str) -> None:
        """Take back one change (``Change.id``), and with a skill those
        that can't be without it. Raises :class:`SaveProblem` for something
        that has no slot to move back to."""
        card, _, name = change_id.partition("|")
        if card == ROOM:
            return                          # it goes with the others
        if card.startswith(T.CARD):
            self.skills.undo(card)
        elif card == B.CARD:
            self.set_bag_size(self.bag_size)
        elif name == MOVED:
            self._move_back(card)
        elif name == ADDED:
            self._added.pop(card, None)
            self._slots.pop(card, None)
        elif card.startswith(M.CARD):
            self.map.set(card, False)
        elif card.startswith(P.CARD):
            self.people.undo(card)
        elif card.startswith(N.CARD):
            self.journal.set(card, False)
        else:
            self._edits.pop((card, name), None)

    def discard(self) -> tuple:
        """Take back every change. What comes back is for
        :meth:`bring_back`."""
        was = self.changes_now()
        for card in self._added:
            del self._slots[card]
        self._edits.clear()
        self._added.clear()
        self._stored.clear()
        return was

    def bring_back(self, was: tuple) -> None:
        """Have the changes that were there at :meth:`discard` again, in
        place of those there are now."""
        self.discard()
        edits, added, stored = was
        self._edits.update(edits)
        self._added.update(added)
        self._stored.update(stored)
        self._slots.update({card: a.slot for card, a in added.items()})


def _open(slot: Slot, raw: bytes, lobby: bytes, catalog: Catalog | None
          ) -> OpenSave:
    with _plainly(LOBBY):
        about = _lobby_facts(F.decode(lobby))
    with _plainly(SAVE):
        data = F.decode(raw)
        body = F.parse(data)
        if body.to_bytes() != data:
            raise F.UnknownSave("the body doesn't come back the same")
        return OpenSave(slot, raw, lobby, body, about, catalog)


def open_save(slot: Slot, catalog: Catalog | None = None) -> OpenSave:
    """Read a slot (about a second). ``catalog`` is the mod maker's
    (``load_catalog``); without one items go by their number and only the
    money can be changed. Raises :class:`SaveProblem`."""
    return _open(slot, _read(slot.folder / SAVE), _read(slot.folder / LOBBY),
                 catalog)


# ── writing ────────────────────────────────────────────────────────────


def game_running() -> bool:
    """Whether the game is open, by both of CDUMM's own checks: the second
    also sees a game started as administrator."""
    from cdumm.engine.game_monitor import (
        NON_WINDOWS_GAME_EXE_NAMES,
        find_game_process,
    )
    from cdumm.engine.reshade_preset import is_game_running
    return find_game_process() is not None or any(
        map(is_game_running, NON_WINDOWS_GAME_EXE_NAMES))


def _refuse_while_running() -> None:
    if game_running():
        raise GameRunning(tr("save.save.game_running"))


def _not_written(e: OSError) -> SaveProblem:
    logger.warning("save editor: not written: %s", _why(e))
    return SaveProblem(tr("save.save.write_failed"))


def _write_new(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _replace(new: Path, path: Path) -> None:
    for last in _tries():
        try:
            os.replace(new, path)
            return
        except OSError:
            if last:
                raise


def _clear_new(path: Path) -> None:
    """Remove what a stopped :func:`_write_beside` left next to ``path``."""
    with contextlib.suppress(OSError):
        for p in path.parent.glob(f"{path.name}.*.cdumm-new"):
            p.unlink(missing_ok=True)


def _refuse_read_only(*paths: Path) -> None:
    if any(p.exists() and not os.access(p, os.W_OK) for p in paths):
        raise SaveProblem(tr("save.save.write_read_only"))


def _write_beside(path: Path, data: bytes) -> Path:
    """``data`` in a file next to ``path``, read back from the disk. Its
    name is its own: a second CDUMM must not write into it."""
    _refuse_read_only(path)
    new = path.with_name(f"{path.name}.{secrets.token_hex(6)}.cdumm-new")
    _write_new(new, data)
    with contextlib.suppress(OSError):
        shutil.copymode(path, new)
    if new.read_bytes() != data:
        logger.warning("save editor: %s did not read back", path.name)
        raise SaveProblem(tr("save.save.write_not_the_same"))
    return new


def _refuse_if_changed(slot: Slot, then: dict[str, bytes | None]) -> None:
    for name, data in then.items():
        path = slot.folder / name
        if (_read(path) if path.exists() else None) != data:
            raise SaveChanged(tr("save.save.write_changed_since"))


def _edited_body(doc: OpenSave, edits: dict[tuple[str, str], int],
                 added: list[_Added]) -> tuple[bytes, dict[tuple, tuple]]:
    """The body with the edits and the new items in it, and the differences
    there must be. The save is read again, so ``doc`` keeps the one it
    has."""
    body = F.parse(F.decode(doc._raw))
    plan = doc.journal.plan() if doc.journal is not None else Q.Finish()
    moves = doc._moves()
    if plan.added:
        edits, added = doc._with_handed(edits, added, plan, moves)
    wanted = {}
    block, bags, nth, items = doc._path
    held = body.blocks[block].list(bags)[nth].list(items)
    # as they were, before anything in them is changed
    leaving = [(x := held[i := doc._at[card][-1]], i,
                F.Obj(x.type, list(x.values), x.id), slot)
               for card, slot in moves.items()]
    for (card, name), value in edits.items():
        if card.startswith((T.CARD, M.CARD, P.CARD, N.CARD)) \
                or card in (C.CARD, L.CARD, B.CARD):
            continue
        block, bags, nth, items, i = doc._at[card]
        x = body.blocks[block].list(bags)[nth].list(items)[i]
        stored = "_enchantLevel" if name == REFINE else "_stackCount"
        at = x.type.index[stored]
        old = x.values[at]
        # the game leaves the level out when it is 0
        new = None if name == REFINE and not value \
            else x.bytes_for(stored, value)
        x.values[at] = new
        if card not in moves:               # that goes with the whole thing
            wanted[(*doc._at[card], stored)] = (old, new)
    if added or leaving:
        wanted |= _put_things(doc, body, added, leaving)
    if (slots := edits.get(_SIZE)) is not None:
        block, bags, nth, _ = doc._path
        x, at = body.blocks[block].list(bags)[nth], "_varyExpandSlotCount"
        old, new = x.raw(at), x.bytes_for(
            at, slots - I.bag_room(doc._catalog)[0])
        x.values[x.type.index[at]] = new
        wanted[block, bags, nth, at] = old, new
    if (full := edits.get(_CAMP)) is not None:
        wanted |= C.put_in(body, doc.camp_jobs()) if full \
            else C.take_out(body, doc._made_full)
    if _GO in edits:
        wanted |= L.put(body, doc.camp_place.spot)
    skills = any(card.startswith(T.CARD) for card, _name in edits)
    if skills:
        wanted |= doc.skills.write(body, edits)
    if any(card.startswith(M.CARD) for card, _name in edits):
        wanted |= doc.map.write(body, edits)
    if any(card.startswith(P.CARD) for card, _name in edits):
        wanted |= doc.people.write(body, edits)
    if any(card.startswith(N.CARD) for card, _name in edits):
        # last: it goes by the item numbers and the knowledge that are new
        wanted |= doc.journal.write(
            body, edits, counter=doc._about.counter, when=doc._about.when,
            plan=plan)
    if skills:
        nth = next(i for i, b in enumerate(body.blocks)
                   if b.type.name == T.BLOCK)
        wanted |= {at: v for at, v in F.differences(
            doc._body, body, *_moved(wanted)).items() if at[0] == nth}
    return body.to_bytes(), wanted


def _put_things(doc: OpenSave, body: F.Body, added: list[_Added],
                leaving: list[tuple[F.Obj, int, F.Obj, int]]
                ) -> dict[tuple, tuple]:
    """Take the things that are ``leaving`` out of the bag and put them in the
    storage, each with all it has, then put in what is ``added``. Of one that
    leaves this wants itself, its place in the bag, how it was there, and its
    new slot. What comes back are the differences there must be."""
    out: dict[tuple, tuple] = {}
    lists: dict[int, list[F.Obj]] = {}
    paths = {BAG: doc._path, STORAGE: doc._chest_path}
    for place in {BAG, *(a.place for a in added), *(STORAGE for _x in leaving)}:
        if paths[place] is None:
            raise F.UnknownSave("there is no Private Storage")
        block, bags, nth, items = paths[place]
        holder = body.blocks[block].list(bags)[nth]
        if holder.raw(items) is None:       # it was never used
            new = holder.values[holder.type.index[items]] = F.ObjList([])
            out[paths[place]] = None, new
        lists[place] = holder.raw(items).items
    numbers = I.used_numbers(body)
    gone = {id(x) for x, *_rest in leaving}
    lists[BAG][:] = [x for x in lists[BAG] if id(x) not in gone]
    put: list[tuple[int, int, F.Obj]] = []
    for x, i, was, slot in leaving:
        out[(*doc._path, i, F.GONE)] = was, None
        x.values[x.type.index["_slotNo"]] = x.bytes_for("_slotNo", slot)
        put.append((STORAGE, slot, x))
    for a in added:
        if a.number in numbers:
            raise F.UnknownSave("a new item's number is taken")
        numbers.add(a.number)
        put.append((a.place, a.slot, I.new_item(
            body.types, a.offer, number=a.number, slot=a.slot, count=a.count,
            level=a.level, when=doc._about.when)))
    for place, slot, x in put:
        things = lists[place]
        if slot in {y.int("_slotNo") for y in things} \
                or place == STORAGE and slot >= doc.storage_fills:
            raise F.UnknownSave("the slot of an item is taken or not there")
        # the game keeps the list in the order of the slots
        at = next((i for i, y in enumerate(things)
                   if y.int("_slotNo", 0) > slot), len(things))
        things.insert(at, x)
    mine = {id(x) for _place, _slot, x in put}
    for place, things in lists.items():
        if paths[place] not in out:         # else the whole list is new
            out |= {(*paths[place], i, F.NEW): (None, x)
                    for i, x in enumerate(things) if id(x) in mine}
    return out


def _moved(wanted: Iterable[tuple]) -> tuple[set[tuple], set[tuple]]:
    """Where these differences put new objects in a list, and where they
    take one out."""
    return tuple({p[:-1] for p in wanted if p[-1] == what}
                 for what in (F.NEW, F.GONE))


def _as_asked(doc: OpenSave, done: OpenSave, wanted: dict[tuple, tuple],
              edits: dict[tuple[str, str], int]) -> bool:
    """Whether the written save, read again, has the changes and no
    others."""
    if F.differences(doc._body, done._body, *_moved(wanted)) != wanted \
            or not F.same_header(doc._raw, done._raw):
        return False
    learned: set[int] = set()
    for part in filter(None, (doc.map, doc.people, doc.journal)):
        learned |= part.learned(edits)
    for part in filter(None, (doc.map, doc.people, doc.journal)):
        if not part.came_out(done._body, edits):
            return False
    return doc.skills is None or bool(doc.skills.note) \
        or doc.skills.came_out(done._body, edits, learned)


def save(doc: OpenSave) -> tuple[OpenSave, Backup]:
    """Write the changes, after backing the slot up. The save as it is now
    comes back, open and without changes, with the backup made. Raises
    :class:`SaveProblem` with the old save still in place (and the changes
    still in ``doc``)."""
    if doc.settle():
        # nobody has seen the changes without it
        raise SaveProblem(tr("save.save.save_look_again", what=doc.went()))
    edits, added = dict(doc._edits), list(doc._added.values())
    if not edits and not added and not doc._stored:
        raise SaveProblem(tr("save.save.save_no_changes"))
    if doc.journal is None and doc._quests_wait():
        # it knows what these quests still take, and which of them the game
        # may not load
        doc.open_journal()
    if doc._quests_changed() and (why := doc.danger()):
        raise SaveProblem(why)
    if doc.journal is not None and (why := doc.journal.problem()):
        raise SaveProblem(why)
    slot, path = doc.slot, doc.slot.folder / SAVE
    then: dict[str, bytes | None] = {SAVE: doc._raw, LOBBY: doc._lobby}
    _refuse_while_running()
    _refuse_if_changed(slot, then)
    _refuse_read_only(path)             # before a backup is made for nothing
    if doc._bag_uses_dlc() \
            and not (dlc := doc.dlc_access(*I.DLC_TABLES)).open:
        raise SaveProblem(tr("save.save.save_bag_uses_dlc", why=dlc.why))
    if doc.map is not None and doc.map.uses_dlc() \
            and not (dlc := doc.dlc_access(*W.DLC_TABLES)).open:
        raise SaveProblem(tr("save.save.save_map_uses_dlc", why=dlc.why))
    if doc.people is not None and doc.people.uses_dlc() \
            and not (dlc := doc.dlc_access(*PT.DLC_TABLES)).open:
        raise SaveProblem(tr("save.save.save_people_uses_dlc", why=dlc.why))
    if doc.journal is not None and doc.journal.uses_dlc() \
            and not (dlc := doc.dlc_access(*J.DLC_TABLES)).open:
        raise SaveProblem(tr("save.save.save_journal_uses_dlc", why=dlc.why))
    with _plainly(SAVE):
        body, wanted = _edited_body(doc, edits, added)
        raw = F.encode(doc._raw, body)
    backup = _back_up(slot, then, _BEFORE_SAVE)
    if edits.get(_CAMP):
        _keep_camp(slot, C.made_now(doc._body, doc._about.when))
    try:
        new = _write_beside(path, raw)
        done = _open(slot, _read(new), doc._lobby, doc._catalog)
        if doc.map is not None:
            done.open_map()
        if doc.people is not None:
            done.open_people()
        if doc.journal is not None:
            done.open_journal()
        if not _as_asked(doc, done, wanted, edits):
            logger.error("save editor: the new save has other differences")
            raise SaveProblem(tr("save.save.write_not_as_asked"))
        _refuse_while_running()
        _refuse_if_changed(slot, then)
        _replace(new, path)
    except OSError as e:
        raise _not_written(e) from None
    finally:
        _clear_new(path)
    with contextlib.suppress(OSError):
        if path.read_bytes() != raw:
            logger.warning("save editor: the save was written over")
            raise SaveChanged(tr("save.save.write_overwritten"))
    logger.info("save editor: %d changes saved, %d of them new items",
                len(edits) + len(added), len(added))
    return done, backup


# ── backups ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Backup:
    """The files of a slot as they were at one moment."""

    made: datetime
    #: why it was made, for the user
    why: str
    #: the save's own name, date and money, and what's wrong with it
    about: Summary
    folder: Path = field(repr=False)


def backups_folder() -> Path:
    return app_data_dir() / "save_backups"


def _tag(folder: Path) -> str:
    """A name for a folder that doesn't have the account's number in it."""
    place = os.path.normcase(folder.resolve())
    return hashlib.sha256(place.encode("utf-8", "surrogatepass")
                          ).hexdigest()[:16]


def _backups_of(slot: Slot) -> Path:
    """The slot's own folder of backups. Two accounts have the same slots,
    so its name tells them apart, without the account's number in it."""
    m = _SLOT.fullmatch(slot.folder.name)
    return backups_folder() / f"{'slot' + m[1] if m else 'save'}-" \
                              f"{_tag(slot.folder)}"


def _camp_file(slot: Slot) -> Path:
    """What CDUMM did to the camps of an account. The game takes a camp along
    when it saves in another slot, so all of its slots share this."""
    return backups_folder() / f"camp-{_tag(slot.folder.parent)}.json"


def _camps_made(slot: Slot) -> list[C.Made]:
    """Raises ``OSError`` when the file is there and can't be read, and
    ``ValueError`` when it isn't what CDUMM wrote."""
    for last in _tries():
        try:
            return C.parse(_camp_file(slot).read_bytes())
        except FileNotFoundError:
            return []
        except OSError as e:
            if last:
                logger.warning("save editor: what was done to the camp isn't "
                               "read: %s", _why(e))
                raise
        except (ValueError, LookupError, TypeError, RecursionError):
            logger.warning("save editor: what was done to the camp isn't "
                           "understood")
            raise ValueError("not what was kept") from None
    raise AssertionError("not reached")


def _keep_camp(slot: Slot, made: C.Made) -> None:
    """Write down what is put in the camp, before it is. Without that it
    couldn't be taken back. What is there and can't be read now stays as it
    is, and a damaged one is put aside."""
    path = _camp_file(slot)
    new = path.with_name(f"{path.name}.{secrets.token_hex(6)}.part")
    try:
        try:
            before = _camps_made(slot)
        except ValueError:
            before = []
            _replace(path, new.with_suffix(".damaged"))
        _write_new(new, C.text_of([
            *(m for m in before if m != made), made]))
        _replace(new, path)
    except OSError as e:
        logger.warning("save editor: the camp wasn't noted: %s", _why(e))
        raise SaveProblem(tr("save.save.camp_note_failed")) from None
    finally:
        with contextlib.suppress(OSError):
            new.unlink(missing_ok=True)


_INFO = "about.json"
#: why a backup was made, as it is written in that file in every language, and
#: the texts for it
_BEFORE_SAVE = "Before saving your changes"
_BEFORE_RESTORE = "Before restoring a backup"
_WHYS = {_BEFORE_SAVE: "save.save.backup_before_saving",
         _BEFORE_RESTORE: "save.save.backup_before_restoring"}
#: a backup being made is given so many seconds before it counts as left over:
#: it can be another CDUMM's
_LEFT_OVER = 3600


def _back_up(slot: Slot, files: dict[str, bytes | None], why: str) -> Backup:
    """Keep these files. They are listed as a backup only once all of them
    are on the disk; CDUMM never deletes one."""
    now, mine = time.time(), None
    held = {n: d for n, d in files.items() if d is not None}
    # The place is for finding a save that is gone (_backed_up). It holds
    # the account's number, so it is never shown or logged.
    info = {"made": now, "why": why, "place": str(slot.folder.resolve()),
            "files": {n: hashlib.sha256(d).hexdigest()
                      for n, d in held.items()}}
    try:
        home = _backups_of(slot)
        home.mkdir(parents=True, exist_ok=True)
        stem = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(now))
        name, n = stem, 1
        while (home / name).exists() or (home / f"{name}.part").exists():
            n += 1
            name = f"{stem} ({n})"
        part = home / f"{name}.part"
        part.mkdir()
        mine = part
        for file, data in held.items():
            _write_new(part / file, data)
            if (part / file).read_bytes() != data:
                raise OSError("did not read back")
        _write_new(part / _INFO, json.dumps(info).encode("utf-8"))
        _replace(part, home / name)
    except OSError as e:
        logger.warning("save editor: no backup made: %s", _why(e))
        raise SaveProblem(tr("save.save.backup_not_made")) from None
    finally:
        if mine is not None:            # gone by now if all went well
            shutil.rmtree(mine, ignore_errors=True)
    got = _read_backup(slot, home / name)
    if got is None:
        raise SaveProblem(tr("save.save.backup_not_read_back"))
    _clear_parts(home, now)
    return got


def _clear_parts(home: Path, now: float) -> None:
    """Remove the backups in ``home`` that were never finished."""
    for p in _folders(home):
        with contextlib.suppress(OSError):
            if p.suffix == ".part" and now - p.stat().st_mtime > _LEFT_OVER:
                shutil.rmtree(p)


def _read_backup(slot: Slot, folder: Path) -> Backup | None:
    try:
        info = json.loads((folder / _INFO).read_bytes())
        made = datetime.fromtimestamp(info["made"]).astimezone()
        about = summary(Slot(slot.label, folder))
        why = str(info["why"])
        return Backup(made, tr(_WHYS[why]) if why in _WHYS else why, about,
                      folder)
    except (OSError, ValueError, LookupError, TypeError, OverflowError,
            RecursionError):
        logger.info("save editor: a backup isn't complete")
        return None


def _backed_up(top: Path, here: set[Path]) -> list[Path]:
    """Where the saves were that have backups but are gone from ``top``;
    ``here`` are the folders of backups of those still there."""
    out = []
    for home in _folders(backups_folder()):
        if home in here:
            continue
        for b in reversed(_folders(home)):
            if b.suffix == ".part":
                continue
            try:
                place = Path(json.loads((b / _INFO).read_bytes())["place"])
                if _backups_of(Slot("", place)) == home \
                        and place.is_relative_to(top) \
                        and not (place / SAVE).is_file():
                    out.append(place)
                break
            except (OSError, ValueError, LookupError, TypeError,
                    RecursionError):
                continue
    return out


def list_backups(slot: Slot) -> list[Backup]:
    """The slot's backups, the newest first."""
    got = [_read_backup(slot, p) for p in _folders(_backups_of(slot))
           if p.suffix != ".part"]
    return sorted((b for b in got if b is not None),
                  key=lambda b: (b.made, b.folder.name), reverse=True)


def _counter(raw: bytes | None) -> int:
    """How far the lobby's count of item numbers has come."""
    try:
        return _only_block(F.decode(raw or b""), "LobbySaveData").int(
            "_generateNo", 0) or 0
    except (ValueError, LookupError, struct.error, RecursionError,
            TypeError, AttributeError):
        return 0


def _files_of(backup: Backup) -> dict[str, bytes | None]:
    """A backup's files, when they are still the ones that were kept; None
    for one the slot didn't have then."""
    try:
        sums = json.loads((backup.folder / _INFO).read_bytes())["files"]
        out = {n: (backup.folder / n).read_bytes() if n in sums else None
               for n in (SAVE, LOBBY)}
        if sums and all(hashlib.sha256(d).hexdigest() == sums[n]
                        for n, d in out.items() if d is not None):
            return out
    except (OSError, ValueError, LookupError, TypeError):
        pass
    raise SaveProblem(tr("save.save.backup_damaged"))


def restore(slot: Slot, backup: Backup) -> Backup | None:
    """Put a backup's files back in its slot, after backing up the ones
    there now. Returns that new backup (None when the slot was empty).
    Raises :class:`SaveProblem` with the files there now still in place."""
    if backup.folder.parent != _backups_of(slot):
        raise SaveProblem(tr("save.save.backup_of_another"))
    _refuse_while_running()
    old = _files_of(backup)
    _refuse_read_only(*(slot.folder / n for n in (SAVE, LOBBY)))
    now = {n: _read(slot.folder / n) if (slot.folder / n).exists() else None
           for n in (SAVE, LOBBY)}
    kept = _back_up(slot, now, _BEFORE_RESTORE) \
        if any(d is not None for d in now.values()) else None
    # Two files can't be replaced at one moment. Should CDUMM be stopped in
    # between, the higher count of item numbers is the harmless one to have.
    order = [LOBBY, SAVE] if _counter(old[LOBBY]) >= _counter(now[LOBBY]) \
        else [SAVE, LOBBY]
    done: list[str] = []
    try:
        slot.folder.mkdir(parents=True, exist_ok=True)
        new = {n: _write_beside(slot.folder / n, d)
               for n in order if (d := old[n]) is not None}
        _refuse_while_running()
        _refuse_if_changed(slot, now)
        for n in order:
            if n in new:
                _replace(new[n], slot.folder / n)
            else:                           # it is in the backup just made
                (slot.folder / n).unlink(missing_ok=True)
            done.append(n)
    except OSError as e:
        problem = _not_written(e)
        if not _put_back(slot, now, done):
            problem = SaveProblem(tr("save.save.restore_half"))
        raise problem from None
    finally:
        for n in order:
            _clear_new(slot.folder / n)
    with contextlib.suppress(OSError):
        for n in order:
            path = slot.folder / n
            if (path.read_bytes() if path.exists() else None) != old[n]:
                logger.warning("save editor: a restored save was written over")
                raise SaveChanged(tr("save.save.restore_overwritten"))
    logger.info("save editor: a backup was restored")
    return kept


def _put_back(slot: Slot, files: dict[str, bytes | None], names: list[str]
              ) -> bool:
    """Undo a restore that stopped half way."""
    try:
        for n in names:
            path, data = slot.folder / n, files[n]
            if data is None:
                path.unlink(missing_ok=True)
            else:
                _replace(_write_beside(path, data), path)
    except (OSError, SaveProblem):
        logger.error("save editor: a restore stopped half way")
        return False
    return True
