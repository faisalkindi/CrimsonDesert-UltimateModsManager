"""What the mod maker shows: items, shops and loot drops with their real
names, pictures and original values, read from the vanilla tables.

Qt-free. ``load_catalog`` opens iteminfo, storeinfo and dropsetinfo (read
only, through ``table_lazy_206``, which takes nothing but the game's own
pinned bytes, so a table another tool changed is never shown as the
original) and the item names; everything else is decoded when it is asked
for. The game's files are read directly, without CDUMM's archive index
caches, so nothing is written anywhere.

A DLC brings its own copy of a table. The game uses a copy's record in
place of the base one of the same key and adds the ones only the copy has,
so that is what is listed here: a record a copy holds is shown as the copy
has it. ``Entry.dlc``, ``Card.dlc`` and ``RecordModel.dlc`` mark what only
comes with the DLC; ``Card.base_index`` says where the base table has a row.

A record is a :class:`RecordModel`: sections of cards, each card a few
:class:`Setting` numbers. A setting's value is the whole number the game
stores; ``Setting.text`` and :func:`parse_text` turn it into what a person
reads and types (a rate of 700000 is ``70`` %, a cooldown of 1500 is
``1.5`` seconds).

The texts here are in CDUMM's language, looked up when a record is built;
names come from the game's own text in that language when it is installed
(:func:`name_groups`). After a language change the catalog is loaded again.
"""
from __future__ import annotations

import io
import logging
import re
import struct
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import LazyTable, open_lazy, open_lazy_dlc
from cdumm.engine.table_values import reader
from cdumm.i18n import current_language, tr

logger = logging.getLogger(__name__)

ITEMS, SHOPS, LOOT = "items", "shops", "loot"
KINDS = (ITEMS, SHOPS, LOOT)
#: The data table behind each kind.
STEMS = {ITEMS: "iteminfo", SHOPS: "storeinfo", LOOT: "dropsetinfo"}

ENGLISH = "0020"
ICON_GROUP = "0012"
TABLE_GROUP = "0008"

#: The one card of an item's settings.
ITEM_CARD = "item"

BUY, SELL, BOTH = "buy", "sell", "both"


class MakerError(Exception):
    """Something the mod maker can't do, said so a user understands it."""


class BadValue(MakerError):
    """A typed value that isn't taken; the message says what is."""


class LoadCancelled(Exception):
    """``load_catalog`` was told to stop."""


#: who is asked on this thread whether to go on reading
_asked = threading.local()


@contextmanager
def stoppable(cancelled: Callable[[], bool]) -> Iterator[None]:
    """Until the end of the block :func:`go_on` stops this thread once
    ``cancelled`` says so."""
    before = getattr(_asked, "cancelled", None)
    _asked.cancelled = cancelled
    try:
        yield
    finally:
        _asked.cancelled = before


def go_on() -> None:
    """Raise :class:`LoadCancelled` when the reading on this thread is to
    stop. Long loops over the game's files ask it now and then."""
    cancelled = getattr(_asked, "cancelled", None)
    if cancelled is not None and cancelled():
        raise LoadCancelled


# ── the model ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Setting:
    """One number (or on/off switch) of a card.

    ``value``, ``original``, ``lo``, ``hi`` and ``step`` are whole numbers
    as the game stores them; ``scale`` of them make one of what the user
    sees. ``unset`` is the stored value that means no number is set.
    ``unit`` is ``%``, ``seconds`` or nothing, whatever the language
    (:attr:`unit_text` is what is shown)."""

    name: str
    label: str
    value: int
    original: int | None
    lo: int
    hi: int
    step: int = 1
    scale: int = 1
    unit: str = ""
    kind: str = "number"               # "number" | "switch"
    unset: int | None = None
    hint: str = ""

    @property
    def changed(self) -> bool:
        return self.original is not None and self.value != self.original

    def show(self, stored: int | None) -> str:
        """``stored`` as the user reads it (no unit)."""
        if stored is None:
            return ""
        if self.kind == "switch":
            return tr("maker.on") if stored else tr("maker.off")
        if self.unset is not None and stored == self.unset:
            return tr("maker.not_set")
        if self.scale == 1:
            return str(stored)
        text = f"{Decimal(stored) / self.scale:f}"
        return text.rstrip("0").rstrip(".") if "." in text else text

    @property
    def text(self) -> str:
        return self.show(self.value)

    @property
    def original_text(self) -> str:
        return self.show(self.original)

    @property
    def unit_text(self) -> str:
        return tr("maker.unit_seconds") if self.unit == "seconds" \
            else self.unit

    @property
    def text_with_unit(self) -> str:
        """The value the way a sentence says it: ``70%``, ``2 seconds``."""
        if self.unit == "%":
            return tr("maker.value_percent", value=self.text)
        if self.unit == "seconds":
            return tr("maker.value_seconds", value=self.text)
        return self.text


@dataclass(frozen=True)
class Card:
    """One item's settings, one thing a shop has, or one drop."""

    id: str
    title: str
    subtitle: str = ""
    #: the item's key (for ``Catalog.picture``), None when it isn't one
    item_key: int | None = None
    settings: tuple[Setting, ...] = ()
    #: a shop row's side: BUY (the player buys it), SELL or BOTH
    side: str = ""
    tag: int = 0
    added: bool = False
    removed: bool = False
    removable: bool = False
    #: what the game holds in the slot an item key goes in
    raw_key: int = 0
    #: the row's place in the list shown (a DLC copy's when it holds the
    #: record), None for an added one
    index: int | None = None
    #: the row's place in the base table's list, None when it isn't there
    base_index: int | None = None
    #: it only comes with the DLC
    dlc: bool = False
    #: what :meth:`Catalog.picture` shows for it, None for no picture
    picture: int | None = None
    #: the game's own name of what isn't an item
    internal: str = ""

    @property
    def is_item(self) -> bool:
        return self.item_key is not None

    @property
    def changed(self) -> bool:
        return self.added or self.removed or any(
            s.changed for s in self.settings)

    def setting(self, name: str) -> Setting | None:
        return next((s for s in self.settings if s.name == name), None)


@dataclass(frozen=True)
class Section:
    title: str
    cards: tuple[Card, ...]
    #: the side of a shop its cards are on
    side: str = ""
    #: Lines under the title, and a button beside it and whether it is on: for
    #: what the save editor shows under an item's own section.
    notes: tuple[str, ...] = ()
    button: str = ""
    button_on: bool = True


@dataclass(frozen=True)
class RecordModel:
    """Everything the editor shows for one item, shop or drop list."""

    kind: str
    key: int
    title: str
    internal: str
    sections: tuple[Section, ...]
    #: an item's remaining simple fields ("More settings")
    more: tuple[Setting, ...] = ()
    item_key: int | None = None
    can_add: bool = False
    #: the side a thing added to a shop goes on
    add_side: str = ""
    notes: tuple[str, ...] = ()
    #: the base table holds it, a DLC copy holds it
    in_base: bool = True
    in_dlc: bool = False

    @property
    def dlc(self) -> bool:
        """It only comes with the DLC."""
        return self.in_dlc and not self.in_base

    def dlc_row(self, card: Card) -> bool:
        """``card`` is a game row that only the DLC's copy of a record both
        tables hold has."""
        return self.in_base and self.in_dlc and not card.added \
            and card.base_index is None

    @property
    def cards(self) -> tuple[Card, ...]:
        return tuple(c for s in self.sections for c in s.cards)

    def card(self, card_id: str) -> Card | None:
        return next((c for c in self.cards if c.id == card_id), None)

    def told_apart(self, card: Card) -> str:
        """The game's own name of ``card``'s thing when something else here
        has the same title, else ""."""
        if any(c.title == card.title and (c.tag, c.raw_key) != (
                card.tag, card.raw_key) for c in self.cards):
            return card.subtitle if card.is_item else card.internal
        return ""

    def setting(self, card_id: str, name: str) -> Setting | None:
        card = self.card(card_id)
        got = card.setting(name) if card is not None else None
        if got is None and card_id == ITEM_CARD:
            got = next((s for s in self.more if s.name == name), None)
        return got


@dataclass(frozen=True)
class Entry:
    """A row of the left list."""

    kind: str
    key: int
    title: str
    internal: str
    #: the item whose picture goes with it, when there is one
    item_key: int | None
    search: str = field(repr=False, default="")
    #: it only comes with the DLC
    dlc: bool = False
    #: a word its row is marked with
    tag: str = ""


# ── typed text ─────────────────────────────────────────────────────────

_SPACES = ", \u00a0\u202f"
_THOUSANDS = re.compile(rf"[-+]?\d{{1,3}}(?:[{_SPACES}]\d{{3}})+(?:\.\d+)?")


def range_text(s: Setting) -> str:
    """What ``s`` takes, as a sentence."""
    if s.kind == "switch":
        return tr("maker.range_switch", setting=s.label)

    def grouped(v: int) -> str:
        whole, dot, rest = s.show(v).partition(".")
        return f"{int(whole):,}{dot}{rest}"
    return tr("maker.range_number" if s.scale != 1 else "maker.range_whole",
              setting=s.label, lowest=grouped(s.lo), highest=grouped(s.hi))


def check_value(s: Setting, stored: Any) -> int:
    """``stored`` when it is a value ``s`` takes, else :class:`BadValue`."""
    if isinstance(stored, bool):
        stored = int(stored)
    if isinstance(stored, int) and (
            stored == s.original or s.lo <= stored <= s.hi):
        return stored
    raise BadValue(range_text(s))


def parse_text(s: Setting, text: str) -> int:
    """The stored value for what the user typed into ``s``; raises
    :class:`BadValue` with a plain message when it isn't taken."""
    t = str(text or "").strip().removesuffix("%").strip()
    if s.original is not None and t.casefold() == s.original_text.casefold():
        return s.original
    if s.kind == "switch":
        got = {"on": 1, "1": 1, "off": 0, "0": 0,
               tr("maker.on").casefold(): 1,
               tr("maker.off").casefold(): 0}.get(t.casefold())
        if got is None:
            raise BadValue(range_text(s))
        return got
    if s.scale != 1 and re.fullmatch(r"[-+]?\d+,\d{1,2}", t, re.ASCII):
        t = t.replace(",", ".")            # 1,5 with a decimal comma
    elif s.scale == 1 and current_language() != "en" and re.fullmatch(
            r"[-+]?\d{1,3}(?:\.\d{3})+", t, re.ASCII):
        t = t.replace(".", "")             # 1.000 is a thousand in German
    elif _THOUSANDS.fullmatch(t):
        t = re.sub(f"[{_SPACES}]", "", t)
    if not re.fullmatch(r"[-+]?(?:\d{1,20}(?:\.\d{0,8})?|\.\d{1,8})", t,
                        re.ASCII):
        raise BadValue(range_text(s))
    try:
        v = Decimal(t) * s.scale
    except InvalidOperation:
        raise BadValue(range_text(s)) from None
    if v != v.to_integral_value():
        if s.scale == 1:
            raise BadValue(range_text(s))
        places = len(str(s.scale)) - 1
        raise BadValue(tr("maker.too_many_digits", setting=s.label,
                          digits=places))
    return check_value(s, int(v))


# ── readable names ─────────────────────────────────────────────────────

#: Region codes of shop names whose meaning the game's own data shows: the
#: shops with the code sell the "... Supply Contract - <region>" items of
#: that one region.
REGIONS = {"Her": "Hernand", "Cal": "Calphade", "Del": "Delesyia",
           "Pai": "Pailune", "Bei": "Beighen", "Dem": "Demeniss",
           "Var": "Varnia", "Skog": "Skoghorn", "Kha": "Kharonso",
           "Tar": "Tariv"}
#: Where the game's text (``knowledge.paloc``) has each region's name.
_REGION_NAMES = {"Her": 773094113426, "Cal": 4513698358203778192,
                 "Del": 781684048018, "Pai": 785979015314,
                 "Bei": 8913155581380920464, "Dem": 777389080722,
                 "Var": 7772303403027268752, "Skog": 14682015083383489680,
                 "Kha": 26237955211410, "Tar": 9056709558965109904}

_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]*|[a-z]+|\d+|[^\W_]+")


def tidy(name: str) -> str:
    """An internal name spaced out: ``Fire_BombBag2`` -> ``Fire Bomb Bag 2``."""
    return " ".join(_WORDS.findall(name)) or name


def tidy_field(name: str) -> str:
    """``_isBlockedStoreSell`` -> ``Is blocked store sell``."""
    words = [w if w.isupper() and len(w) > 1 else w.lower()
             for w in _WORDS.findall(name)]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def shop_title(internal: str, regions: dict[int, str] | None = None) -> str:
    """``Store_Her_Equipment`` -> ``Hernand Equipment``. ``regions`` is the
    game's text the region's name is taken from (``_REGION_NAMES``)."""
    name = internal.removeprefix("Store_")
    head, _, rest = name.partition("_")
    if rest and head in REGIONS:
        region = _said_name((regions or {}).get(_REGION_NAMES[head], "")) \
            or REGIONS[head]
        return tr("maker.shop_title", region=region, shop=tidy(rest))
    return tidy(name)


_CALL = re.compile(r"\s*(\w+)\s*\(([^()]*)\)\s*;?")


def loot_title(internal: str, item_title: Callable[[str], str | None]) -> str:
    """A drop list's name: ``DropSet_Character_Priest`` -> ``Priest``, and
    a list the game wrote as ``Item(<item>,...);`` by the item's name."""
    calls = _CALL.findall(internal)
    if calls and not _CALL.sub("", internal).strip():
        out: list[str] = []
        for what, args in calls:
            first = args.split(",", 1)[0].strip()
            name = item_title(first) if what.lower() == "item" else None
            if name is None:
                arg = tidy(first.removeprefix(f"{what}_"))
                name = f"{tidy(what)}: {arg}" if arg else tidy(what)
            if name not in out:
                out.append(name)
        names = " + ".join(out[:3])
        return tr("maker.loot_title_more", names=names) if len(out) > 3 \
            else names
    for pre in ("DropSet_Character_", "DropSet_"):
        if internal.startswith(pre) and len(internal) > len(pre):
            return tidy(internal[len(pre):])
    return tidy(internal)


@dataclass(frozen=True)
class _Thing:
    """What a row holds that isn't an item (its case tag says which): the
    table its number is a record of (``format3_207_refs`` proves 1, 3, 4, 6
    and 7; for the others every number is in the table named here, and the
    names there fit the lists they are in), and where the game keeps its
    name: the string table and the low half of the string's number."""

    table: str
    line_key: str
    strings: str = ""
    low: int = 0

    @property
    def line(self) -> str:
        """What it is, in the user's language."""
        return tr(self.line_key)


_CHARACTER = ("characterinfo", "maker.thing_character",
              "character.paloc", 0x30)
THINGS: dict[int, _Thing] = {
    1: _Thing(*_CHARACTER),
    3: _Thing(*_CHARACTER),
    4: _Thing("knowledgeinfo", "maker.thing_knowledge", "knowledge.paloc",
              0x490),
    5: _Thing("knowledgegroupinfo", "maker.thing_knowledge_group",
              "knowledge.paloc", 0x92),
    6: _Thing("sublevelinfo", "maker.thing_progress"),
    7: _Thing("characterinfo", "maker.thing_friendship", *_CHARACTER[2:]),
    9: _Thing("gimmickinfo", "maker.thing_object", "gimmick.paloc", 0x200),
    10: _Thing(*_CHARACTER),
    13: _Thing("gameplayvariableinfo", "maker.thing_game_progress"),
    14: _Thing("globalgameevent", "maker.thing_game_event"),
    15: _Thing("characterinfo", "maker.thing_affinity", *_CHARACTER[2:]),
}
#: The low halves of the string numbers kept of each string table.
_NAME_LOWS = {t.strings: {u.low for u in THINGS.values()
                          if u.strings == t.strings}
              for t in THINGS.values() if t.strings}
#: The string tables kept whole, and the low halves of the numbers of an item
#: group's name and an equip type's in theirs. The high half is the key.
_WHOLE = {"item.paloc", "itemgroup.paloc", "equiptype.paloc"}
_GROUP_LOW, _EQUIP_LOW = 128, 736
#: Fields of the thing tables that lead to a picture: an item, or the
#: number of a picture's name.
_THING_PICTURES = {"gimmickinfo": "_convertItemInfo",
                   "characterinfo": "_uiIconPath",
                   "knowledgeinfo": "_uiTextureName"}


def _said_name(text: str) -> str:
    """A name from the game's text, "" for one that is a placeholder
    (``[EMPTY]``) or an internal name."""
    text = " ".join(re.sub(r"<[^>]*>", " ", text).split())
    return "" if text.startswith("[") or re.fullmatch(r"\w+_\w+", text) \
        else text


def _name_hash(internal: str) -> int:
    """The number the game makes of a knowledge's internal name."""
    from cdumm.archive.hashlittle import hashlittle
    return hashlittle(internal.encode("utf-8"), 0xC5EDE)


# ── settings of each kind ──────────────────────────────────────────────

NO_NUMBER = 0xFFFFFFFF
STACK_MAX = 999_999
STOCK_MAX = 9_999
AMOUNT_MAX = 999_999
PRICE_MAX = 999_999_999
CHARGES_MAX = 999
COOLDOWN_MAX_MS = 24 * 60 * 60 * 1000
NO_DURABILITY = 0xFFFF
RATE_SCALE = 10_000
RATE_MAX = 100 * RATE_SCALE
NEW_RATE = 10 * RATE_SCALE
#: Case tags of drops whose two amounts the game's lists vary; on the
#: others they are always 1 (or 0), so only the rate is offered.
AMOUNT_TAGS = frozenset({0, 4, 6, 7, 15})

_WIDTHS = {"u8": 1, "u16": 2, "u32": 4, "u64": 8}

#: Words of a field name that say it points at other data.
_REFERENCE_WORDS = frozenset({"info", "hash", "string", "path", "key", "id",
                              "wrapper"})


def _setting(name: str, label: str, value: int, lo: int, hi: int,
             **kw: Any) -> Setting:
    """A setting at its original ``value``, which the limits always take."""
    if value != kw.get("unset"):
        lo, hi = min(lo, value), max(hi, value)
    return Setting(name, label, value, value, lo, hi, **kw)


def _stock_setting(value: int) -> Setting:
    return _setting("stock", tr("maker.set_stock"), value, 1, STOCK_MAX,
                    unset=NO_NUMBER)


def _drop_settings(tag: int, rate: int, fewest: int, most: int
                   ) -> tuple[Setting, ...]:
    out = [_setting("rate", tr("maker.set_rate"), rate, 0, RATE_MAX,
                    step=5 * RATE_SCALE, scale=RATE_SCALE, unit="%")]
    if tag in AMOUNT_TAGS:
        # losses (of trust, for one) are stored as negative amounts
        low = 1 if tag == 0 else -AMOUNT_MAX if fewest < 0 else 0
        out += [_setting("fewest", tr("maker.set_fewest"), fewest, low,
                         AMOUNT_MAX),
                _setting("most", tr("maker.set_most"), most, low,
                         AMOUNT_MAX)]
    return tuple(out)


def _signed64(v: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v


@dataclass(frozen=True)
class Row:
    """A shop's or drop list's row as stored."""

    tag: int
    raw_key: int
    side: str
    values: dict[str, int]


LIST_FIELD = {SHOPS: "_stockDataList", LOOT: "_list"}


def read_rows(kind: str, rows: list[dict]) -> list[Row]:
    """The rows of a decoded ``_stockDataList`` or drop ``_list``."""
    out = []
    for r in rows:
        inner = r["m12" if kind == SHOPS else "m0"]["v"]["value"]["v"]
        tag = inner["m1"]["tag"]
        if kind == SHOPS:
            sells, buys = bool(r["m9"]), bool(r["m10"])
            side = BOTH if sells and buys else BUY if buys else SELL
            out.append(Row(tag, inner["m0"], side, {"stock": r["m3"]}))
        else:
            pre = inner["m1"]["pre"]
            out.append(Row(tag, inner["m0"], "", {
                "rate": pre["m4"], "fewest": _signed64(pre["m6"]),
                "most": _signed64(pre["m7"])}))
    return out


def table_rows(kind: str, lz: LazyTable, table: C.Table, key: int
               ) -> list[Row]:
    """The rows of record ``key`` of ``table``, a table with ``lz``'s
    fields (``lz.table`` itself, or one built from it)."""
    idx = lz.field_names().index(LIST_FIELD[kind])
    (rows,) = reader(table, [idx])(table.record(key))
    if rows is None:
        raise MakerError(tr("maker.list_unreadable"))
    return read_rows(kind, rows)


def changed_records(table: C.Table, base: C.Table) -> set[int]:
    """The keys of the records of ``table`` that ``base`` doesn't hold just
    like that, wherever they stand in it."""
    def data(t: C.Table) -> dict[int, bytes]:
        skip = t.frame.key_size + C.ORDINAL_SIZE
        return {r.key: t.body[r.span[0] + skip:sum(r.span)]
                for r in t.records}
    was = data(base)
    return {k for k, b in data(table).items() if was.get(k) != b}


#: A shop's sides in the order they are shown, with the key of the title.
SHOP_SECTIONS = ((BUY, "maker.section_sells"),
                 (BOTH, "maker.section_sells_and_buys"),
                 (SELL, "maker.section_buys"))


def shop_section_title(side: str) -> str:
    return tr(dict(SHOP_SECTIONS)[side])


def rate_note() -> str:
    """What is said about drop rates over every list."""
    return tr("maker.rate_note")


def dlc_note(cards: Iterable[Card]) -> tuple[str, ...]:
    """What the mark on some of a shop's or list's things means, and how
    many have it: they can be far down among the others."""
    cards = tuple(cards)
    n = sum(c.dlc for c in cards)
    if not n:
        return ()
    if len(cards) == 1:
        return (tr("maker.dlc_note_only"),)
    return (tr("maker.dlc_note_one" if n == 1 else "maker.dlc_note_many",
               n=n, total=len(cards)),)


# ── the catalog ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _SimpleField:
    """A top-level iteminfo number offered under More settings."""

    name: str
    label: str
    kind: str
    lo: int
    hi: int
    unset: int | None


def _match_rows(rows: list[Row], base: list[Row]) -> list[int | None]:
    """The place in ``base`` of each of ``rows`` (a DLC copy's list), None
    for one only the copy has. The engine finds a row the same way: by what
    it holds, and the first of two alike is the first there too."""
    left: dict[tuple[int, int, str], list[int]] = {}
    for i, r in enumerate(base):
        left.setdefault((r.tag, r.raw_key, r.side), []).append(i)
    out: list[int | None] = []
    for r in rows:
        at = left.get((r.tag, r.raw_key, r.side))
        out.append(at.pop(0) if at else None)
    return out


def _whole_numbers(held: Counter) -> bool:
    """Whether a 4- or 8-byte field that holds these bytes takes a whole
    number, by the engine's own rule (``Table.number_kind``)."""
    from cdumm.engine.format3_206 import _kind, _value_looks_float
    seen = {b: n for b, n in held.items()
            if any(b) and b != b"\xff" * len(b)}
    return _kind(sum(seen.values()), sum(
        n for b, n in seen.items() if _value_looks_float(b))) == "int"


@dataclass(frozen=True)
class ItemGroup:
    """A group of items, as the game's bag uses it."""

    #: the game's name for it, or ""
    name: str
    #: its place among the others
    order: int
    #: that the bag can fold its things into one slot
    folds: bool
    #: 0 when they are shown in a cage, 1 in a net, 2 in neither
    cage: int


class Catalog:
    """The loaded data. Every method may be called from any thread."""

    def __init__(self, game_dir: Path, tables: dict[str, LazyTable],
                 headers: dict[str, bytes], names: dict[int, str],
                 roots: list[Path], notes: Iterable[str] = (), *,
                 dlc: dict[str, list[tuple[LazyTable, bytes]]] | None = None,
                 things: dict[str, dict[int, str]] | None = None,
                 texts: dict[str, dict[int, str]] | None = None,
                 languages: Iterable[str] = (), asked: Iterable[str] = ()):
        self.game_dir = Path(game_dir)
        #: the language groups for more of the game's text, the one the names
        #: are in first, and what :func:`name_groups` said when it was loaded
        self.languages, self.asked = tuple(languages), tuple(asked)
        #: CDUMM's language, which its own words among the names are in
        self.spoken = current_language()
        self.tables = tables
        self.headers = headers
        #: table -> its DLC copies, for what is listed; a table whose copy
        #: couldn't be read isn't here, and ``check`` refuses its changes
        self._dlc = dict(dlc or {})
        self._thing_names = things or {}
        self._texts = texts or {}
        #: pictures of what isn't an item: (table, key) -> a number below 0
        self._thing_pictures: dict[tuple[str, int], int] = {}
        self._thing_tables: dict[str, C.Table | None] = {}
        self.notes = tuple(notes)
        self._names = names
        self._roots = roots
        # one each, so a picture or a check in a worker never holds up the
        # record the user just clicked
        self._lock = threading.RLock()
        self._dlc_lock = threading.Lock()
        self._picture_lock = threading.Lock()
        self._icons: list[dict[str, Any]] | None = None
        self._strings: dict[int, str] | None = None
        self._simple: tuple[_SimpleField, ...] | None = None
        self._models: dict[tuple[str, int], RecordModel] = {}
        self._pictures: dict[tuple[int, int], bytes | None] = {}
        self._entries: dict[str, tuple[Entry, ...]] = {}
        self._by_key: dict[str, dict[int, Entry]] = {}
        for kind in KINDS:
            rows = tuple(self._build_entries(kind))
            self._entries[kind] = rows
            self._by_key[kind] = {e.key: e for e in rows}

    # -- the base table and its DLC copies --------------------------------

    def copies(self, kind: str) -> list[tuple[LazyTable, bytes]]:
        """The DLC copies whose records are shown."""
        return self._dlc.get(STEMS[kind], [])

    @property
    def has_dlc(self) -> bool:
        return any(self._dlc.values())

    def in_base(self, kind: str, key: int) -> bool:
        return self.tables[STEMS[kind]].table.has(key)

    def in_dlc(self, kind: str, key: int) -> bool:
        return any(lz.table.has(key) for lz, _h in self.copies(kind))

    def _shown(self, kind: str, key: int) -> LazyTable:
        """The table whose record ``key`` the game uses."""
        return next((lz for lz, _h in reversed(self.copies(kind))
                     if lz.table.has(key)), self.tables[STEMS[kind]])

    def _rows(self, kind: str, key: int
              ) -> tuple[list[Row], list[int | None]]:
        """The rows of a shop or drop list as the game uses them, and the
        place of each in the base table's list."""
        lz, base = self._shown(kind, key), self.tables[STEMS[kind]]
        rows = table_rows(kind, lz, lz.table, key)
        if lz is base:
            return rows, list(range(len(rows)))
        if not self.in_base(kind, key):
            return rows, [None] * len(rows)
        return rows, _match_rows(rows, table_rows(kind, base, base.table,
                                                  key))

    # -- lists ----------------------------------------------------------

    def _build_entries(self, kind: str) -> list[Entry]:
        by_internal = {e.internal: e.key for e in self._entries[ITEMS]} \
            if kind == LOOT else {}

        def item_key_of(text: str) -> int | None:
            key = int(text) if text.isdecimal() else by_internal.get(text)
            return key if key in self._by_key[ITEMS] else None

        def item_title(text: str) -> str | None:
            key = item_key_of(text)
            return self.item_title(key) if key is not None else None

        out = []
        base = self.tables[STEMS[kind]]
        held: set[int] = set()
        every = []
        for lz in (base, *(lz for lz, _h in self.copies(kind))):
            every += [(r.key, lz) for r in lz.table.records
                      if r.key not in held]
            held.update(r.key for r in lz.table.records)
        for key, lz in every:
            internal = lz.entry_name(key)
            item = None
            if kind == ITEMS:
                item = key
                title = self._names.get(key) or tidy(internal)
            elif kind == SHOPS:
                title = shop_title(internal,
                                   self._texts.get("knowledge.paloc"))
            else:
                title = loot_title(internal, item_title)
                m = _CALL.match(internal)
                if m and m[1].lower() == "item":
                    item = item_key_of(m[2].split(",", 1)[0].strip())
            title = title or str(key)
            words = f"{title}\n{internal}"
            if kind == SHOPS:           # by the English region as well
                words += f"\n{shop_title(internal)}"
            out.append(Entry(kind, key, title, internal, item,
                             words.casefold()
                             + ("\ndlc" if lz is not base else ""),
                             lz is not base))
        if kind == ITEMS:
            # the few without a name, and "[QA] ..." ones, go last
            out.sort(key=lambda e: (e.key not in self._names
                                    or not e.title[:1].isalnum(),
                                    e.title.casefold(), e.internal))
        else:
            # drop lists: the named ones before the thousands of one-off ones
            out.sort(key=lambda e: (
                kind == LOOT and not e.internal.startswith("DropSet_"),
                e.title.casefold(), e.internal))
        return out

    def entries(self, kind: str) -> tuple[Entry, ...]:
        return self._entries[kind]

    def entry(self, kind: str, key: int) -> Entry | None:
        return self._by_key[kind].get(key)

    def dlc_count(self, kind: str) -> int:
        """How many of the kind only come with the DLC."""
        return sum(e.dlc for e in self.entries(kind))

    def search(self, kind: str, text: str) -> list[Entry]:
        """The entries whose name or internal name holds every word."""
        words = text.casefold().split()
        return [e for e in self._entries[kind]
                if all(w in e.search for w in words)]

    def item_title(self, key: int) -> str:
        e = self._by_key[ITEMS].get(key)
        return e.title if e is not None \
            else tr("maker.item_number", number=key)

    def table_bytes(self, kind: str) -> tuple[bytes, bytes]:
        """The vanilla body and header of the kind's table."""
        stem = STEMS[kind]
        return self.tables[stem].table.body, self.headers[stem]

    # -- one record -----------------------------------------------------

    def record(self, kind: str, key: int) -> RecordModel | None:
        """The record at its original values, None when there is none."""
        e = self.entry(kind, key)
        if e is None:
            return None
        with self._lock:
            got = self._models.pop((kind, key), None)
            if got is None:
                got = self._item(e) if kind == ITEMS else self._list(e)
                if len(self._models) > 256:     # the longest unused one
                    del self._models[next(iter(self._models))]
            self._models[(kind, key)] = got
            return got

    def _list(self, e: Entry) -> RecordModel:
        rows, places = self._rows(e.kind, e.key)
        in_base = self.in_base(e.kind, e.key)
        in_dlc = self.in_dlc(e.kind, e.key)
        seen: Counter = Counter()
        cards = []
        for i, r in enumerate(rows):
            base = f"{r.tag}:{r.raw_key}" + (f":{r.side}" if r.side else "")
            seen[base] += 1
            twin = f"#{seen[base]}" if seen[base] > 1 else ""
            card = self.row_card(e.kind, base + twin, r, index=i)
            cards.append(replace(
                card, base_index=places[i],
                dlc=card.dlc or (in_base and places[i] is None)))
        notes = []
        if e.kind == SHOPS:
            sections = [Section(tr(title), tuple(c for c in cards
                                                 if c.side == side), side)
                        for side, title in SHOP_SECTIONS]
            sections = [s for s in sections if s.cards] or \
                [Section(shop_section_title(BUY), (), BUY)]
            add_side = BOTH if any(r.side == BOTH for r in rows) else BUY
        else:
            sections = [Section(tr("maker.section_drops"), tuple(cards))]
            add_side = ""
            notes.append(rate_note())
        if not rows:
            notes = [tr("maker.empty_list_note")]
        if in_dlc and not in_base:
            notes.append(tr("maker.dlc_shop_note" if e.kind == SHOPS
                            else "maker.dlc_list_note"))
        else:
            notes += dlc_note(cards)
        return RecordModel(e.kind, e.key, e.title, e.internal,
                           tuple(sections), item_key=e.item_key,
                           can_add=True, add_side=add_side,
                           notes=tuple(notes), in_base=in_base,
                           in_dlc=in_dlc)

    def row_card(self, kind: str, card_id: str, r: Row, *,
                 index: int | None = None, added: bool = False) -> Card:
        """The card of a shop's or drop list's row."""
        settings: tuple[Setting, ...]
        if kind == LOOT:
            settings = _drop_settings(r.tag, **r.values)
        elif r.side == SELL and r.values["stock"] == NO_NUMBER:
            # what a shop only takes from the player has no stock number
            settings = ()
        else:
            settings = (_stock_setting(r.values["stock"]),)
        if added:
            settings = tuple(replace(s, original=None) for s in settings)
        if r.tag != 0:
            title, line, internal = self.thing(r.tag, r.raw_key)
            return Card(card_id, title, line, None, settings, r.side, r.tag,
                        added, removable=True, raw_key=r.raw_key,
                        index=index, internal=internal,
                        picture=self._thing_picture(r.tag, r.raw_key))
        e = self.entry(ITEMS, r.raw_key)
        return Card(card_id, self.item_title(r.raw_key),
                    e.internal if e is not None else "", r.raw_key, settings,
                    r.side, r.tag, added, removable=True, raw_key=r.raw_key,
                    index=index, dlc=e is not None and e.dlc,
                    picture=r.raw_key)

    # -- what isn't an item ----------------------------------------------

    def thing(self, tag: int, key: int) -> tuple[str, str, str]:
        """The name, a line saying what it is, and the game's own name of
        what a row with case ``tag`` holds."""
        t = THINGS.get(tag)
        internal = self._thing_names.get(t.table, {}).get(key, "") \
            if t is not None else ""
        if t is None or (key and not internal):
            return (tr("maker.thing_unknown"),
                    tr("maker.thing_unknown_line", type=tag, number=key), "")
        if not internal:
            # friendship and affinity lists that name nobody
            return t.line, tr("maker.thing_nobody"), ""
        high = _name_hash(internal) if t.table == "knowledgeinfo" else key
        said = _said_name(self._texts.get(t.strings, {}).get(
            high << 32 | t.low, ""))
        plain = re.sub(r"^(Knowledge(Group)?|gimmick|DropSet)_", "",
                       internal, flags=re.IGNORECASE)
        return said or tidy(plain), t.line, internal

    def _thing_picture(self, tag: int, key: int) -> int | None:
        t = THINGS.get(tag)
        if t is None or t.table not in _THING_PICTURES \
                or key not in self._thing_names.get(t.table, {}):
            return None
        with self._lock:
            return self._thing_pictures.setdefault(
                (t.table, key), -1 - len(self._thing_pictures))

    # -- items ----------------------------------------------------------

    def _item(self, e: Entry) -> RecordModel:
        vals = self.item_values(self._shown(ITEMS, e.key).table, e.key)
        s = [_setting("stack", tr("maker.set_stack"), vals["stack"], 1,
                      STACK_MAX, hint=tr("maker.hint_stack"))]
        if vals["durability"] != NO_DURABILITY:
            s.append(_setting("durability", tr("maker.set_durability"),
                              vals["durability"], 1, NO_DURABILITY - 1))
        if vals.get("cooldown"):
            s.append(_setting("cooldown", tr("maker.set_cooldown"),
                              vals["cooldown"], 0, COOLDOWN_MAX_MS, step=1000,
                              scale=1000,
                              unit="seconds"))
        if vals["charges"] > 1:
            s.append(_setting("charges", tr("maker.set_charges"),
                              vals["charges"], 1, CHARGES_MAX))
        for name, v in vals.items():
            if name.startswith("price:"):
                money = self.item_title(int(name[6:]))
                s.append(_setting(name, tr("maker.set_price", money=money), v,
                                  0, PRICE_MAX, hint=tr("maker.hint_price")))
        more = tuple(_setting(f.name, f.label, vals[f.name], f.lo, f.hi,
                              kind=f.kind, unset=f.unset)
                     for f in self._simple_fields())
        card = Card(ITEM_CARD, e.title, e.internal, e.key, tuple(s),
                    raw_key=e.key, dlc=e.dlc, picture=e.key)
        notes = (tr("maker.dlc_item_note"),) if e.dlc else ()
        return RecordModel(ITEMS, e.key, e.title, e.internal,
                           (Section(tr("maker.section_settings"), (card,)),),
                           more=more,
                           item_key=e.key, notes=notes,
                           in_base=self.in_base(ITEMS, e.key),
                           in_dlc=self.in_dlc(ITEMS, e.key))

    def item_fields(self, key: int, names: Iterable[str], *,
                    dlc: bool = False) -> dict[str, Any] | None:
        """The original value of these iteminfo fields of item ``key``,
        None when the base game has no such item; with ``dlc``, as they are
        when the DLC is there."""
        lz = self._shown(ITEMS, key) if dlc else self.tables["iteminfo"]
        if not lz.table.has(key):
            return None
        order = lz.field_names()
        names = list(names)
        with self._lock:
            got = lz.table.vanilla_fields(
                lz.table.record(key), [order.index(n) for n in names])
        if None in got:
            raise MakerError(tr("maker.item_unreadable"))
        return dict(zip(names, map(C.to_py, got), strict=True))

    def item_values(self, table: C.Table, key: int) -> dict[str, int]:
        """The stored value of every setting of item ``key`` in ``table``
        (iteminfo, or one built from it), by setting name."""
        names = self.tables["iteminfo"].field_names()
        rec = table.record(key)

        def get(name: str) -> Any:
            node = table.vanilla_field(rec, names.index(name))
            if node is None:
                raise MakerError(tr("maker.item_unreadable"))
            return C.to_py(node)

        out = {"stack": get("_maxStackCount"),
               "durability": get("_maxEndurance"),
               "charges": struct.unpack_from(
                   "<I", get("_maxChargedUseableCount"))[0]}
        cool = get("_cooltime")
        if cool.get("flag"):
            out["cooldown"] = struct.unpack_from("<Q", cool["value"])[0]
        for raw in get("_priceList"):
            money, price = struct.unpack_from("<IQ", raw)
            if money in self._by_key[ITEMS]:
                out.setdefault(f"price:{money}", price)
        for f in self._simple_fields():
            out[f.name] = get(f.name)
        return out

    def _simple_fields(self) -> tuple[_SimpleField, ...]:
        """iteminfo's plain numbers and on/off fields: not the ones with a
        card, not references to other data (hashes, keys), not the ones
        whose number type the game's values don't show, and not the ones
        with one value in the whole game. The limits are the values the
        game itself uses."""
        with self._lock:
            if self._simple is None:
                self._simple = tuple(self._find_simple_fields())
            return self._simple

    def _find_simple_fields(self) -> Iterable[_SimpleField]:
        table = self.tables["iteminfo"].table
        wanted = {}
        for i, (name, desc) in enumerate(table.fields):
            if name in ("_maxStackCount", "_maxEndurance") \
                    or desc not in _WIDTHS:
                continue
            words = [w.lower() for w in _WORDS.findall(name)]
            if not _REFERENCE_WORDS & set(words):
                wanted[i] = (name, desc, words)
        for i, held in self._values_held(set(wanted)).items():
            name, desc, words = wanted[i]
            if len(held) < 2:
                continue
            bits = 8 * _WIDTHS[desc]
            if bits >= 32 and not _whole_numbers(held):
                continue
            vals = {int.from_bytes(b, "little") for b in held}
            ones = (1 << bits) - 1
            unset = ones if bits > 8 and ones in vals else None
            vals.discard(unset)
            if len(vals) < 2:
                continue
            switch = bits == 8 and vals == {0, 1} \
                and words[-1] not in ("type", "count", "tier", "level")
            yield _SimpleField(name, tidy_field(name),
                               "switch" if switch else "number",
                               min(vals), max(vals), unset)

    def _values_held(self, wanted: set[int]) -> dict[int, Counter]:
        """The bytes each of these fields of iteminfo holds, on how many
        items. Each item is walked once, field by field."""
        from cdumm.semantic.pabgb_types import consume_bytes
        table = self.tables["iteminfo"].table
        out: dict[int, Counter] = {i: Counter() for i in sorted(wanted)}
        last = max(wanted, default=-1)
        # (width, or None when it varies; its type; the counter it goes in)
        plan = [(_WIDTHS.get(d), d, out.get(i))
                for i, (_n, d) in enumerate(table.fields[:last + 1])]
        body = table.body
        for rec in table.records:
            first = table.field_span(rec, 0)
            if first is None or rec.span is None:
                continue
            at, end = first[0], sum(rec.span)
            for width, desc, held in plan:
                n = width or consume_bytes(desc, body, at, end)
                if n is None:
                    break
                if held is not None:
                    held[body[at:at + n]] += 1
                at += n
        return out

    # -- for the save editor ----------------------------------------------

    def is_named(self, key: int) -> bool:
        """Whether the game's text has a name for item ``key``."""
        return key in self._names

    def item_text(self, number: int) -> str:
        """The game's text about items with this number, or ""."""
        return self._texts.get("item.paloc", {}).get(number, "")

    def _said(self, table: str, key: int, low: int) -> str:
        return " ".join(self._texts.get(table, {}).get(
            key << 32 | low, "").split())

    def item_groups(self) -> dict[int, ItemGroup]:
        """The groups of items, with those only the DLC has; empty when they
        can't be read. It reads them each time (a fifth of a second): call
        it from a worker."""
        fields = ("_orderIndex", "_isAlwaysFoldItemGroup", "_itemCageType")
        out: dict[int, ItemGroup] = {}
        for from_dlc in (False, True):
            try:
                table = _peek_table(self.game_dir, "itemgroupinfo",
                                    self._roots, from_dlc)
                if table is None:
                    continue
                order = [n for n, _d in table.fields]
                at = [order.index(f) for f in fields]
                for rec in table.records:
                    if rec.key in out:
                        continue
                    got = table.vanilla_fields(rec, at)
                    if None not in got:
                        place, folds, cage = map(C.to_py, got)
                        out[rec.key] = ItemGroup(
                            self._said("itemgroup.paloc", rec.key,
                                       _GROUP_LOW), place, bool(folds), cage)
            except Exception as e:  # noqa: BLE001 - the caller goes without
                logger.info("mod maker: item groups not read: %s: %s",
                            type(e).__name__, e)
        return out

    def equip_type_name(self, key: int) -> str:
        """The game's word for a kind of gear, or ""."""
        return self._said("equiptype.paloc", key, _EQUIP_LOW)

    def item_sources(self, *, dlc: bool = False) -> dict[int, set[str]]:
        """item -> the base game's shops that sell it and the drop lists
        that hold it, by their internal names (about a second); with
        ``dlc``, those of the DLC's copies that aren't the same there."""
        out: dict[int, set[str]] = {}
        for kind in (SHOPS, LOOT):
            base = self.tables[STEMS[kind]]
            changed = {k for lz, _h in self.copies(kind) if dlc
                       for k in changed_records(lz.table, base.table)}
            for e in self.entries(kind):
                if not (e.key in changed if dlc else not e.dlc):
                    continue
                go_on()
                lz = self._shown(kind, e.key) if dlc else base
                with self._lock:
                    rows = table_rows(kind, lz, lz.table, e.key)
                for r in rows:
                    if r.tag == 0 and r.side != SELL:
                        out.setdefault(r.raw_key, set()).add(e.internal)
        return out

    def record_names(self, stem: str, *, dlc: bool = False
                     ) -> dict[int, str]:
        """The internal name of every record of another base table (or, with
        ``dlc``, of the DLC's copies of it), empty when it can't be read."""
        from cdumm.semantic.table_frame import parse_header_206
        if dlc:
            from cdumm.engine.runtime_apply import dlc_copy_tables
            try:
                return {e.key: (e.name or b"").decode("utf-8", "replace")
                        for _d, body, header in dlc_copy_tables(
                            self.game_dir, stem)
                        for e in parse_header_206(header, body).entries}
            except Exception as e:  # noqa: BLE001 - the caller goes without
                logger.info("mod maker: names of the DLC's %s not read: %s",
                            stem, e)
                return {}
        listed: dict[Path, dict[str, Any]] = {}
        for root in self._roots:
            try:
                got = _table_bytes(stem, root, self._roots[-1], listed)
                frame = parse_header_206(got[1], got[0]) if got else None
            except Exception as e:  # noqa: BLE001 - try the next root
                logger.info("mod maker: names of %s not read: %s", stem, e)
                continue
            if frame is not None:
                return {e.key: (e.name or b"").decode("utf-8", "replace")
                        for e in frame.entries}
        return {}

    def other_fields(self, stem: str, key: int, names: Iterable[str]
                     ) -> dict[str, Any] | None:
        """These fields of a record of another base table, None when they
        can't be read."""
        try:
            table = _peek_table(self.game_dir, stem, self._roots)
        except Exception as e:  # noqa: BLE001 - the caller says so
            logger.info("mod maker: %s not read: %s", stem, e)
            return None
        if table is None or not table.has(key):
            return None
        order = [n for n, _d in table.fields]
        rec, out = table.record(key), {}
        for name in names:
            node = table.vanilla_field(rec, order.index(name)) \
                if name in order else None
            if node is None:
                return None
            out[name] = C.to_py(node)
        return out

    # -- DLC copies -----------------------------------------------------

    def dlc_tables(self, stem: str) -> list[tuple[LazyTable, bytes]]:
        """The DLC copies of table ``stem`` with their headers. With the
        DLC the game uses a copy's record in place of the base one."""
        with self._dlc_lock:
            got = self._dlc.get(stem)
            if got is None:
                got = self._dlc[stem] = _open_dlc(
                    self.game_dir, stem, self.tables[stem],
                    self.headers[stem])
            return got

    # -- pictures -------------------------------------------------------

    def picture(self, item_key: int, size: int = 96) -> bytes | None:
        """The item's picture (or another ``Card.picture``) as PNG bytes,
        at most ``size`` pixels a side, or None when it has none that can be
        read. The first call reads the picture index (about half a second):
        call it from a worker."""
        with self._picture_lock:
            if (item_key, size) in self._pictures:
                return self._pictures[(item_key, size)]
            entries = self._icon_entries(item_key)
        png = next(filter(None, (_to_png(e, size) for e in entries)), None)
        with self._picture_lock:
            if len(self._pictures) > 8192:
                self._pictures.clear()
            self._pictures[(item_key, size)] = png
        return png

    def _icon_entries(self, picture: int) -> list[Any]:
        if self._icons is None:
            dlc = sorted(p for p in (self.game_dir / "dlc").glob("*")
                         if p.is_dir())
            self._icons = [i for i in map(_icon_index, (*self._roots, *dlc))
                           if i]
        if self._strings is None:
            self._strings = self._read_strings()
        if picture < 0:
            with self._lock:
                table, key = next(at for at, n in self._thing_pictures.items()
                                  if n == picture)
            number = self._thing_number(table, key)
            if table != "gimmickinfo":
                return self._icon_files(self._strings.get(number or 0, ""))
            picture = number or 0
        if self.entry(ITEMS, picture) is None:
            return []
        lz = self._shown(ITEMS, picture)
        node = lz.table.vanilla_field(
            lz.table.record(picture), lz.field_names().index("_itemIconList"))
        return [e for icon in (C.to_py(node) if node is not None else ())
                for e in self._icon_files(
                    self._strings.get(icon["m0"]["m0"], ""))]

    def _icon_files(self, name: str) -> list[Any]:
        name = name.lower()
        got = [index.get(f"cd_{name}") or index.get(name)
               for index in (self._icons if name else None) or ()]
        return [e for e in got
                if e is not None and Path(e.paz_file).is_file()]

    def _thing_number(self, stem: str, key: int) -> int | None:
        """The number the record's ``_THING_PICTURES`` field holds. Only
        the base table is read: opening a DLC copy of these large ones
        takes many seconds, and what only it holds gets a plain icon."""
        if stem not in self._thing_tables:
            self._thing_tables[stem] = None
            try:
                self._thing_tables[stem] = _peek_table(
                    self.game_dir, stem, self._roots)
            except Exception as e:  # noqa: BLE001 - only pictures
                logger.info("mod maker: %s not read: %s", stem, e)
        table = self._thing_tables[stem]
        if table is None or not table.has(key):
            return None
        names = [n for n, _d in table.fields]
        node = table.vanilla_field(
            table.record(key), names.index(_THING_PICTURES[stem]))
        v = C.to_py(node) if node is not None else None
        v = v.get("v") if isinstance(v, dict) else v
        return v if isinstance(v, int) else None

    def _read_strings(self) -> dict[int, str]:
        """Every internal string by its number, the DLC's too."""
        out = {}
        for from_dlc in (False, True):
            try:
                table = _peek_table(self.game_dir, "stringinfo", self._roots,
                                    from_dlc)
            except Exception as e:  # noqa: BLE001 - only pictures
                logger.info("mod maker: pictures missing: %s", e)
                continue
            if table is None:
                continue
            idx = [n for n, _d in table.fields].index("_buffer")
            for rec in table.records:
                go_on()
                node = table.vanilla_field(rec, idx)
                if node is not None:
                    out[rec.key] = node.value.decode("utf-8", "replace")
        return out


# ── reading the game's files ───────────────────────────────────────────


def _pamt_entries(root: Path, group: str) -> list[Any]:
    from cdumm.archive.paz_parse import parse_pamt
    pamt = Path(root) / group / "0.pamt"
    if not pamt.is_file():
        return []
    if group == TABLE_GROUP:            # asked for with every table
        st = pamt.stat()
        return list(_tables_listed(pamt, st.st_mtime_ns, st.st_size))
    return parse_pamt(str(pamt), paz_dir=str(pamt.parent), full_paths=True,
                      go_on=go_on)


@lru_cache(maxsize=4)
def _tables_listed(pamt: Path, _mtime: int, _size: int) -> tuple[Any, ...]:
    from cdumm.archive.paz_parse import parse_pamt
    return tuple(parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True))


_PICTURE_FOLDERS = re.compile(r"/icon/|/(?:knowledge|quest)image/")


def _icon_index(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        for e in _pamt_entries(root, ICON_GROUP):
            p = e.path.lower()
            if p.endswith(".dds") and _PICTURE_FOLDERS.search(p):
                out.setdefault(p.rsplit("/", 1)[-1][:-4], e)
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - no pictures from there
        logger.info("mod maker: %s/%s not read: %s", root, ICON_GROUP, e)
    return out


def _to_png(entry: Any, size: int) -> bytes | None:
    from cdumm.engine.json_patch_handler import _extract_from_paz
    try:
        from PIL import Image
        with Image.open(io.BytesIO(bytes(_extract_from_paz(entry)))) as im:
            pic = im.convert("RGBA")
        pic.thumbnail((size, size))
        out = io.BytesIO()
        pic.save(out, "PNG")
        return out.getvalue()
    except Exception as e:  # noqa: BLE001 - a picture is only decoration
        logger.debug("mod maker: %s not read: %s", entry.path, e)
        return None


def _table_bytes(stem: str, root: Path, last: Path,
                 listed: dict[Path, dict[str, Any]]
                 ) -> tuple[bytes, bytes] | None:
    """The body and header of table ``stem`` in ``root``, or None."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    if root not in listed:
        listed[root] = {e.path.rsplit("/", 1)[-1].lower(): e
                        for e in _pamt_entries(root, TABLE_GROUP)}
    got = []
    for ext in (".staticinfobody", ".staticinfoheader"):
        e = listed[root].get(stem + ext)
        if e is None:
            return None
        paz = Path(e.paz_file)
        if not paz.is_file():
            # CDUMM's backup may hold only the index
            paz = last / TABLE_GROUP / paz.name
        got.append(bytes(_extract_from_paz(e, str(paz))))
    return got[0], got[1]


def _open_table(stem: str, roots: list[Path],
                listed: dict[Path, dict[str, Any]] | None = None
                ) -> tuple[LazyTable, bytes]:
    """Table ``stem`` from the first root whose bytes are the game's own
    (``open_lazy`` takes no others), and its header."""
    listed = {} if listed is None else listed
    whys = []
    for root in roots:
        try:
            got = _table_bytes(stem, root, roots[-1], listed)
        except Exception as e:  # noqa: BLE001 - try the next root
            whys.append(f"{root}: {e}")
            continue
        if got is None:
            whys.append(f"{root}: no {stem}")
            continue
        lz, why = open_lazy(stem, got[0], got[1])
        if lz is not None:
            return lz, got[1]
        whys.append(f"{root}: {why}")
    logger.warning("mod maker: %s not opened: %s", stem, "; ".join(whys))
    raise MakerError(tr("maker.data_unreadable"))


def _open_dlc(game: Path, stem: str, base: LazyTable, header: bytes
              ) -> list[tuple[LazyTable, bytes]]:
    from cdumm.engine.runtime_apply import dlc_copy_tables
    out = []
    for dlc, db, dh in dlc_copy_tables(game, stem):
        lz, why = open_lazy_dlc(stem, dlc, db, dh, base.table.body, header,
                                tile=False)
        if lz is None:
            raise MakerError(why or f"{stem}.{dlc} wasn't read")
        out.append((lz, dh))
    return out


def _peek_table(game: Path, stem: str, roots: list[Path],
                from_dlc: bool = False,
                listed: dict[Path, dict[str, Any]] | None = None
                ) -> C.Table | None:
    """A table (or its DLC copy) to look a few names and numbers up in:
    exactly the bytes a write policy pins, with that policy's layout, but
    without walking every record first as opening it to write does.
    ``listed`` keeps what is in the archives for the next one."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine.runtime_apply import dlc_copy_tables
    from cdumm.semantic.build_layouts import builds
    pol, body, header = None, b"", b""
    listed = {} if listed is None else listed
    for root in roots:
        got = _table_bytes(stem, root, roots[-1], listed)
        pol = F.policy_for(stem, *got) if got is not None else None
        if got is not None and pol is not None:
            body, header = got
            break
    if pol is None:
        return None
    if from_dlc:
        for dlc, db, dh in dlc_copy_tables(game, stem):
            lz, why = open_lazy_dlc(stem, dlc, db, dh, body, header,
                                    tile=False)
            if lz is not None:
                return lz.table
            logger.info("mod maker: %s", why)
        return None
    pin = pol.tables[stem]
    schema = next(b for b in builds() if b.build == pol.layouts_for(pin)
                  ).schema(stem, pinned=False)
    return C.frame_table(body, header, [(f.name, f.type_descriptor)
                                        for f in schema.fields],
                         pin.key_size, table=stem)


def _read_thing_names(game: Path, roots: list[Path],
                      listed: dict[Path, dict[str, Any]]
                      ) -> dict[str, dict[int, str]]:
    """table -> key -> the game's own name, for what isn't an item in a
    shop or drop list. Only names are read, so any bytes will do."""
    from cdumm.engine.runtime_apply import dlc_copy_tables
    from cdumm.semantic.table_frame import parse_header_206
    out: dict[str, dict[int, str]] = {}
    for stem in sorted({t.table for t in THINGS.values()}):
        names = out[stem] = {}
        try:
            got = [next(filter(None, (_table_bytes(stem, root, roots[-1],
                                                   listed)
                                      for root in roots)), None)]
            got += [(b, h) for _d, b, h in dlc_copy_tables(game, stem)]
        except Exception as e:  # noqa: BLE001 - shown without a name
            logger.info("mod maker: names of %s not read: %s", stem, e)
            continue
        for body, header in filter(None, got):
            frame = parse_header_206(header, body)
            for e in frame.entries if frame is not None else ():
                names[e.key] = (e.name or b"").decode("utf-8", "replace")
    return out


#: The game's text (``language.GROUP_TO_PALOC_SUFFIX``) for each language of
#: CDUMM that the game has too.
_GAME_LANGUAGES = {"ko": "0019", "en": "0020", "ja": "0021", "ru": "0022",
                   "tr": "0023", "es": "0024", "fr": "0026", "de": "0027",
                   "it": "0028", "pl": "0029", "pt-BR": "0030",
                   "zh-TW": "0031", "zh-CN": "0032", "ar": "0033"}


def name_groups(game: Path) -> list[str]:
    """The language groups names are looked for in, the first one that is
    installed: CDUMM's own language, the one Steam runs the game in,
    English."""
    from cdumm.engine.language import detect_steam_language, lang_to_group
    return list(dict.fromkeys(filter(None, (
        _GAME_LANGUAGES.get(current_language()),
        lang_to_group(detect_steam_language(game)), ENGLISH))))


def text_groups(catalog: Catalog) -> list[str]:
    """The installed language groups for more of the game's text, the one the
    catalog's names are in first: what is shown together is in one
    language, also after CDUMM's language was changed."""
    groups = getattr(catalog, "languages", ()) \
        or name_groups(catalog.game_dir)
    return [g for g in groups
            if any((r / g / "0.pamt").is_file() for r in catalog._roots)]


def speaks_another(catalog: Catalog) -> bool:
    """Whether the names would be looked for in other languages now."""
    asked = getattr(catalog, "asked", ())
    if asked and list(asked) != name_groups(catalog.game_dir):
        return True
    return getattr(catalog, "spoken", "") not in ("", current_language())


def _read_names(roots: list[Path], group: str
                ) -> dict[str, dict[int, str]]:
    """The names of items and of what else shops and lists hold in language
    ``group``: string table -> string number -> text."""
    from cdumm.engine.paloc_strings_207 import load_group
    for root in roots:
        if not (root / group / "0.pamt").is_file():
            continue
        try:
            out: dict[str, dict[int, str]] = {}
            for t in load_group(root, group):
                name = t.name.lower()
                lows = _NAME_LOWS.get(name)
                if t.numeric and (lows or name in _WHOLE):
                    got = ((int(e.key), e.value) for e in t.pf.entries)
                    out[name] = {k: v for k, v in got
                                 if not lows or k & 0xFFFFFFFF in lows}
            if "item.paloc" in out:
                return out
        except Exception as e:  # noqa: BLE001 - the next root, or no names
            logger.info("mod maker: names not read from %s/%s: %s", root,
                        group, e)
    return {}


def load_catalog(game_dir: Path | str, *, cdmods: Path | None = None,
                 cancelled: Callable[[], bool] | None = None,
                 progress: Callable[[int, str], None] | None = None,
                 language: str | None = None) -> Catalog:
    """Read everything the mod maker lists (a few seconds; call it from a
    worker thread). ``cdmods`` is CDUMM's folder for this game
    (``get_cdmods_root``); its vanilla backup is read before the game's own
    files. ``cancelled`` is asked between steps (:class:`LoadCancelled`);
    ``language`` is a language group (``0020``) for the names, by default
    the first installed one of :func:`name_groups`. Raises
    :class:`MakerError` when the tables can't be
    read as this game version's own."""
    from cdumm.engine.cdmods_paths import get_cdmods_root
    game = Path(game_dir)
    if cdmods is None:
        cdmods = get_cdmods_root(None, game)
    vanilla = Path(cdmods) / "vanilla"
    roots = [vanilla, game] if vanilla.is_dir() else [game]

    def step(pct: int, text: str) -> None:
        if cancelled is not None and cancelled():
            raise LoadCancelled
        if progress is not None:
            progress(pct, text)

    tables: dict[str, LazyTable] = {}
    headers: dict[str, bytes] = {}
    listed: dict[Path, dict[str, Any]] = {}
    for pct, kind, text in ((0, ITEMS, tr("maker.reading_items")),
                            (30, SHOPS, tr("maker.reading_shops")),
                            (35, LOOT, tr("maker.reading_loot"))):
        step(pct, text)
        stem = STEMS[kind]
        tables[stem], headers[stem] = _open_table(stem, roots, listed)
    step(45, tr("maker.reading_dlc"))
    notes = []
    dlc: dict[str, list[tuple[LazyTable, bytes]]] = {}
    for stem in STEMS.values():
        try:
            dlc[stem] = _open_dlc(game, stem, tables[stem], headers[stem])
        except Exception as e:  # noqa: BLE001 - check() refuses with it
            logger.warning("mod maker: DLC copy of %s not read: %s", stem, e)
            notes = [tr("maker.dlc_unread_note")]
    step(55, tr("maker.reading_names"))
    groups = [language, ENGLISH] if language else name_groups(game)
    asked, texts = groups, {}
    for i, group in enumerate(asked):
        if texts := _read_names(roots, group):
            groups = asked[i:]
            break
    items = texts.get("item.paloc", {})
    names: dict[int, str] = {}
    if items:
        for lz in (tables["iteminfo"],
                   *(lz for lz, _h in dlc.get("iteminfo", ()))):
            idx = lz.field_names().index("_itemName")
            for rec in lz.table.records:
                if rec.key in names:
                    continue
                node = lz.table.vanilla_field(rec, idx)
                if node is not None:
                    text = items.get(int(node.child("index").value), "")
                    name = " ".join(text.split())
                    if name:
                        names[rec.key] = name
    else:
        notes.append(tr("maker.names_unread_note"))
    step(70, tr("maker.reading_names"))
    things = _read_thing_names(game, roots, listed)
    step(80, tr("maker.sorting"))
    cat = Catalog(game, tables, headers, names, roots, notes, dlc=dlc,
                  things=things, texts=texts, languages=groups,
                  asked=() if language else asked)
    cat._simple_fields()
    step(100, "")
    return cat
