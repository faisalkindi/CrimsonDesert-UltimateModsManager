"""What the game's own tables say about an item in a save: what of it may be
changed, whether one can be added to the bag, and how the game writes a new
one.

Qt-free; ``save_editor`` does the rest. Everything is read from the user's
own game through the mod maker's ``Catalog``.

An item is offered when it can be got in normal play, also only once: a
shop sells it, a list of loot has it, or ``item_origins`` finds what gives
it. One that is finished but that nothing is seen to give is offered with a
warning, unless the game calls it broken: most of what others wear can't be
worn by the player. What comes with a purchase or a promotion never is. How a
new one is stored follows from its record alone, never from what kind of thing
it is (:func:`_fresh`): so the program of 2.07.03 does it, and so every item
in the saves this was checked against comes out, field by field. Only
creatures are stored with more than that, which no table gives.
"""
from __future__ import annotations

import logging
import re
import struct
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any
from weakref import WeakKeyDictionary

from cdumm.engine import item_origins as O
from cdumm.engine import save_file as F
from cdumm.engine.dlc_gate import DLC_1, DlcAccess
from cdumm.engine.dlc_gate import name as dlc_name
from cdumm.engine.mod_maker_data import ITEMS, Catalog, MakerError
from cdumm.i18n import current_language, tr

logger = logging.getLogger(__name__)

#: InventoryKey of the character's own bag
BAG = 2
_NONE = (1 << 64) - 1


def in_a_row(names: Iterable[str]) -> str:
    """Names one after the other, as in "Axe, Bow, Shield"."""
    out = ""
    for name in names:
        out = tr("save.save.list_next", names=out, next=name) if out \
            else name
    return out


# ── what may be changed ────────────────────────────────────────────────

#: Read-only whatever their record says. Abyss Artifacts pay for health,
#: spirit and stamina, so their count is progress, and so is that of the
#: chests that hold them and the fabricator; 1003852 is a bag.
LEFT_ALONE = {75001, 75002, 1002519, 1003852, 1004503, 1004504, 1004505}
#: What the base game's table has too, but only the DLC's shops or loot give.
#: Where the DLC isn't installed no table says so.
_DLC_GIVES = {1004205, 1005053, 1005054, 1005055, 1005057, 1005066}
#: _categoryInfo of what raises health, spirit or stamina for good
FOR_GOOD = 2701
#: _categoryInfo of papers, recipe books and keys
_PAPERS = 4001
#: The most CDUMM puts on one stack. ``_maxStackCount`` is no limit of the
#: game's where ``_applyMaxStackCap`` is 0, as it is for nearly every item:
#: played saves have 827 of something with a stack of 100, always on one
#: stack, and never a second stack of the same thing. This one is CDUMM's.
MOST_ON_A_STACK = 9_999

FIELDS = ("_maxStackCount", "_applyMaxStackCap", "_isPreorderItem",
          "_categoryInfo", "_moneyTypeDefine", "_enchantDataList",
          "_itemPushInventoryContentsType")


#: the DLC's tables that have to be readable for its items
DLC_TABLES = ("iteminfo", "itemgroupinfo")


def _fields(catalog: Catalog, key: int, names: Iterable[str], dlc: bool
            ) -> dict[str, Any] | None:
    return catalog.item_fields(key, names, dlc=True) if dlc \
        else catalog.item_fields(key, names)


@dataclass(frozen=True)
class Rule:
    #: the most on one stack, 0 when the count can't be changed
    stack: int = 0
    #: the highest refine level, 0 when it has none or is left alone
    refine: int = 0
    #: why neither can be changed
    note: str = ""


def _most(stack: int) -> int:
    """How many go on one stack of what the game's table gives ``stack``,
    where that isn't a limit."""
    return max(stack, MOST_ON_A_STACK) if stack > 1 else stack


def _levels(r: dict[str, Any]) -> int:
    """The highest refine level, 0 when it has none."""
    levels = [e["m0"]["m0"] for e in r["_enchantDataList"].get("value") or ()]
    return len(levels) - 1 \
        if len(levels) > 1 and levels == list(range(len(levels))) else 0


def _home(r: dict[str, Any]) -> int:
    """The bag the item goes to by itself: the first of 12 numbers."""
    return struct.unpack_from("<H", r["_itemPushInventoryContentsType"])[0]


def comes_with_dlc(catalog: Catalog | None, key: int) -> bool:
    """Whether only the DLC's table has this item."""
    e = catalog.entry(ITEMS, key) if catalog is not None else None
    return e is not None and e.dlc


def needs_dlc(catalog: Catalog | None, key: int) -> bool:
    """Whether nobody has this item without the DLC."""
    return key in _DLC_GIVES or comes_with_dlc(catalog, key)


def rule(catalog: Catalog | None, key: int, dlc: DlcAccess | None = None
         ) -> Rule:
    """What may be changed on an item that is in the bag. ``dlc`` says
    whether that goes for the DLC's items too."""
    if catalog is None:
        return Rule(note=tr("save.save.item_no_game_folder"))
    if needs_dlc(catalog, key) and (dlc is None or not dlc.open):
        return Rule(note=dlc.why if dlc is not None
                    else tr("save.save.item_of_dlc", dlc=dlc_name(DLC_1)))
    try:
        r = _fields(catalog, key, FIELDS, comes_with_dlc(catalog, key))
    except MakerError as e:
        logger.info("save editor: item %d not read: %s", key, e)
        r = None
    entry = catalog.entry(ITEMS, key)
    if r is None or entry is None:
        return Rule(note=tr("save.save.item_not_in_game"))
    if _home(r) != BAG or r["_isPreorderItem"] \
            or r["_moneyTypeDefine"].get("flag"):
        return Rule(note=tr("save.save.item_special"))
    if key in LEFT_ALONE or r["_categoryInfo"] == FOR_GOOD \
            or "Expansion" in entry.internal:
        return Rule(note=tr("save.save.item_adds_to_you"))
    refine = _levels(r)
    stack = r["_maxStackCount"]
    single = stack <= 1
    if single or r["_applyMaxStackCap"] or r["_categoryInfo"] == _PAPERS:
        stack = 0
    if not stack and not refine:
        return Rule(note=tr("save.save.item_one_in_a_slot") if single
                    else tr("save.save.item_cant_change"))
    return Rule(_most(stack), refine)


# ── what may be added ──────────────────────────────────────────────────

#: what can be put inside an item. No such item is offered.
_HOLDS = ("_sealableItemInfoList", "_sealableCharacterInfoList",
          "_sealableGimmickInfoList", "_sealableGimmickTagList",
          "_sealableTribeInfoList")
#: what says how a new one is stored
_FRESH = (*_HOLDS, "_maxStackCount", "_applyMaxStackCap", "_enchantDataList",
          "_itemChargeType", "_maxChargedUseableCount", "_maxEndurance",
          "_cooltime", "_sharedCoolTimeGroupNameHash", "_dropDefaultData")
#: what says whether it is offered
_ADD_FIELDS = ("_isPreorderItem", "_categoryInfo", "_moneyTypeDefine",
               "_itemPushInventoryContentsType", "_itemType",
               "_isHousingOnly", "_useImmediately", "_itemGroupInfoList")

# The numbers below are the game's own, for 2.07.
#: _itemType of creatures: animals, birds, fish and insects. Each has a
#: number of its character in the save, which no table gives.
_CREATURES = {1, 2, 16, 26}
#: _categoryInfo and _itemType of papers, recipes, maps, keys and permits
PAPER_CATEGORIES = {_PAPERS, 12001, 12501}
PAPER_TYPES = {8, 27, 36, 42, 45, 48, 54, 63}
#: _itemType and _categoryInfo of the pills that bring you back to life: the
#: first is that of permits too, the second that of event goods
_PILLS = (54, 5001)
#: _categoryInfo of arrows, bullets and cannonballs, and the _itemType of a
#: bundle of them. Both are marked as used at once, but only a bundle is.
AMMO, _BUNDLE = 2402, 35
#: _categoryInfo of money pouches and gold bars
_MONEY_LIKE = {2001, 60007}
#: groups of money, which also have the broken coins of the DLC
_MONEY_GROUPS = {"ItemGroup_money", "ItemGroup_SubCategory_money"}
#: _categoryInfo of what makes the bag bigger
SPACE = 2803
#: _itemType of dragon armor and A.T.A.G. parts
SPECIAL_TYPES = {14, 50}
#: _categoryInfo of furniture to set up, event goods, loose branches and more
_EVENT = 5001
#: what a dragon, an A.T.A.G. and the like use up
SPECIAL_MOUNT = "ItemGroup_Vehicle_Special_ETC"
#: _categoryInfo of the banner pikes given for contribution
_PIKES = 225
_NO_WEAR = 0xFFFF
#: the tag in _dropDefaultData of a new one with nothing special in it
_NOTHING = 18
#: Drop lists that hand out what comes with a purchase or a promotion
_STORE_LISTS = re.compile(
    r"^(?:Purchase_Reward|PlayStation_Reward|Drops_Reward|Bilibili_)"
    r"|DLC\d|Coupon", re.IGNORECASE)


@dataclass(frozen=True)
class Offer:
    """An item that can be added, and the state a new one is in."""

    key: int
    #: the most on one stack, 1 when each takes a slot of its own
    stack: int
    #: the highest refine level, and the one a new one has
    refine: int
    level: int
    #: how many sockets are open, and the abyss gear already in them
    opened: int
    held: tuple[int, ...]
    #: it counts down together with all of its kind, as food does
    timed: bool
    #: how often it can be used before it has to be recharged
    uses: int = 1
    #: its own time to recharge once, in ms, 0 when it has none
    wait: int = 0
    #: how much wear it takes, :data:`_NO_WEAR` when it doesn't wear out
    wear: int = _NO_WEAR
    #: how much wear the abyss gear in its sockets takes, in that order
    held_wear: tuple[int, ...] = ()
    #: only the DLC has it or gives it
    dlc: bool = False
    #: what gives it, when that is neither a shop nor a list of loot
    origin: str = ""
    #: what to know before adding it, and that in a few words
    warning: str = ""
    careful: str = ""


@dataclass(frozen=True)
class Offers:
    items: dict[int, Offer]
    #: why each other item can't be added
    whys: dict[int, str]
    #: the slots the bag starts with, and the most it can ever have
    slots: int
    most_slots: int


#: what was found, with the keys of its texts in place of them
_found: WeakKeyDictionary[Catalog, Offers] = WeakKeyDictionary()
#: the same with the texts, and the language they are in
_known: WeakKeyDictionary[Catalog, tuple[str, Offers]] = WeakKeyDictionary()
_lock = threading.Lock()


#: what :func:`room_of` found
_rooms: WeakKeyDictionary[Catalog, dict[int, tuple[int, int]]] = \
    WeakKeyDictionary()


def room_of(catalog: Catalog, inventory: int) -> tuple[int, int] | None:
    """The slots a place for items starts with, and the most it can ever
    have. Read once: the page asks for every item it shows."""
    known = _rooms.setdefault(catalog, {})
    if inventory not in known:
        r = catalog.other_fields("inventory", inventory,
                                 ("_defaultSlotCount", "_maxSlotCount"))
        if r is None:
            return None         # the next time may go better
        known[inventory] = r["_defaultSlotCount"], r["_maxSlotCount"]
    return known[inventory]


def bag_room(catalog: Catalog) -> tuple[int, int] | None:
    """:func:`room_of` the bag."""
    return room_of(catalog, BAG)


def known_offers(catalog: Catalog) -> Offers | None:
    """:func:`offers` when they were read already."""
    found = _found.get(catalog)
    if found is None:
        return None
    lang, got = _known.get(catalog, ("", None))
    if got is None or lang != current_language():
        lang = current_language()
        _known[catalog] = lang, (got := _in_words(found))
    return got


def _in_words(found: Offers) -> Offers:
    """These with their texts in the language CDUMM has now."""
    return replace(found, items={
        k: replace(o, origin=tr(o.origin, dlc=dlc_name(DLC_1))
                   if o.origin == _FROM_DLC else o.origin and tr(o.origin),
                   warning=o.warning and tr(o.warning),
                   careful=o.careful and tr(o.careful))
        if o.origin or o.warning else o for k, o in found.items.items()},
        whys={k: tr(why) for k, why in found.whys.items()})


def offers(catalog: Catalog) -> Offers:
    """Every item that can be added. The first time takes a few seconds:
    call it from a worker. Raises :class:`MakerError` when the game's data
    can't be read."""
    with _lock:
        return known_offers(catalog) or _read_offers(catalog)


def _read_offers(catalog: Catalog) -> Offers:
    _found[catalog] = _find_offers(catalog)
    _known.pop(catalog, None)
    return known_offers(catalog)


def _find_offers(catalog: Catalog) -> Offers:
    """The items, with the keys of their texts."""
    entries = catalog.entries(ITEMS)
    if not any(catalog.is_named(e.key) for e in entries):
        raise MakerError(tr("save.save.items_no_names"))
    room = bag_room(catalog)
    groups = catalog.record_names("itemgroupinfo")
    if room is None or not groups:
        raise MakerError(tr("save.save.items_no_bags"))
    sources = catalog.item_sources()
    dlc_groups: dict[int, str] = {}
    #: base item -> what gives it only in the DLC's copies
    more: dict[int, set[str]] = {}
    if any(e.dlc for e in entries):
        # without them the DLC's items are held back and the others not
        dlc_groups = groups | catalog.record_names("itemgroupinfo", dlc=True)
        for k, names in catalog.item_sources(dlc=True).items():
            if comes_with_dlc(catalog, k):
                sources.setdefault(k, set()).update(names)
            else:
                more[k] = names
    items, whys, rest = {}, {}, []
    for e in entries:
        got = _offer(catalog, e.key, e.internal, dlc_groups if e.dlc
                     else groups, sources.get(e.key, set()), e.dlc)
        if got is None:
            rest.append(e)
        elif isinstance(got, Offer):
            items[e.key] = got
        else:
            whys[e.key] = got
    origins = O.read(catalog, {e.key for e in rest}, sources) if rest \
        else None
    looks = {e.key: _look(catalog, e.key, e.dlc) for e in rest}
    broken = _broken_texts(catalog, looks)
    for k, o in items.items() if broken else ():
        r = _fields(catalog, k, ("_itemDesc",), o.dlc)
        if r is not None and _text(catalog, r) in broken:
            items[k] = replace(o, warning=_BROKEN, careful=_NO_WEARING)
    for e in rest:
        got = _rare(catalog, e.key, looks[e.key], sources.get(e.key, set()),
                    e.dlc, origins, broken, _common(more.get(e.key, ())))
        if isinstance(got, Offer):
            items[e.key] = got
        else:
            whys[e.key] = got
    return Offers(items, whys, *room)


def _offer(catalog: Catalog, key: int, internal: str,
           groups: dict[int, str], sources: set[str], dlc: bool = False
           ) -> Offer | str | None:
    """How ``key`` is added, or (as the key of a text) why it isn't. None
    when no shop and no list of loot has it: then :func:`_rare` says."""
    try:
        r = _fields(catalog, key, _ADD_FIELDS, dlc)
    except MakerError as e:
        logger.info("save editor: item %d not read: %s", key, e)
        r = None
    if r is None:
        return "save.save.add_not_read"
    kind, category = r["_itemType"], r["_categoryInfo"]
    mine = [groups.get(g) for g in r["_itemGroupInfoList"]]
    if r["_isPreorderItem"]:
        return "save.save.add_edition"
    if r["_moneyTypeDefine"].get("flag") or category in _MONEY_LIKE \
            or not _MONEY_GROUPS.isdisjoint(mine):
        return "save.save.add_money"
    if _home(r) != BAG or any(g is None or "Quest" in g for g in mine):
        return "save.save.add_quest_item"
    if key in LEFT_ALONE or category in (FOR_GOOD, SPACE) \
            or "Expansion" in internal:
        return "save.save.add_for_good"
    pill = (kind, category) == _PILLS
    if category in PAPER_CATEGORIES or kind in PAPER_TYPES and not pill:
        return "save.save.add_papers"
    if not catalog.is_named(key):
        return "save.save.add_no_name"
    if kind in _CREATURES:
        return "save.save.add_creature"
    if kind in SPECIAL_TYPES or "ATAG" in internal \
            or SPECIAL_MOUNT in mine:
        return "save.save.add_special_mount"
    if category == _PIKES or any("contributionitem" in g.lower()
                                 for g in mine):
        return "save.save.add_contribution"
    if r["_isHousingOnly"]:
        return _FOR_HOUSE
    if category == _EVENT and not pill:
        return "save.save.add_event"
    if r["_useImmediately"] and (category != AMMO or kind == _BUNDLE):
        return "save.save.add_opens_at_once"
    if not _common(sources):
        return None
    return _fresh(catalog, key, dlc) or _UNSURE


def _common(sources: Iterable[str]) -> bool:
    """Whether one of these is a shop or an ordinary list of loot."""
    return any(not s.startswith("Item(") and not _STORE_LISTS.search(s)
               for s in sources)


_FOR_HOUSE = "save.save.add_for_house"
_UNSURE = "save.save.add_unsure"

# ── what no shop sells and no loot list has ────────────────────────────

_ORIGINS = {
    O.QUEST: "save.save.origin_quest",
    O.WORLD: "save.save.origin_world",
    O.PEOPLE: "save.save.origin_people",
    O.FACTION: "save.save.origin_faction",
    O.STAND: "save.save.origin_stand",
    O.CRAFT: "save.save.origin_crafted"}
_FROM_DLC = "save.save.origin_dlc"
_WARNINGS = {
    O.CHEST: "save.save.careful_chest",
    O.WORN: "save.save.careful_worn",
    O.THING: "save.save.careful_thing",
    "": "save.save.careful_unknown"}
#: what says whether such an item is finished, and the makers' note on it
_LOOKS = ("_itemIconList", "_itemDesc", "_prefabDataList", "_gimmickInfo",
          "_priceList", "_itemMemo")
#: the number of an empty text
_NO_TEXT = 3938836851
# The makers' notes are the only place that says these things. Most notes
# say nothing of the kind, and an item without one is judged by the rest.
#: "may not be given out", "can't be obtained"
_NOT_GIVEN = re.compile(r"지급하면\s*안|획득\s*불가")
#: "not used outside the house"
_HOUSE_ONLY = re.compile(r"하우징\s*외\s*사용")
#: Twitch, preorder, promotion
_PROMOTED = re.compile(r"트위치|사전\s*예약|프로모션")
#: "quest item", "for the quest"
_FOR_QUEST = re.compile(r"퀘스트\s*(?:아이템|용)")
#: "for testing", "temporary", "must be corrected / made", "for show", "for
#: a scene", "transparent weapon", and "for monsters / one boss / a summoned
#: one". They also stand on a few things that shops sell, so they only count
#: for what nothing gives. "For NPCs" says less: players have such things.
#: So does "name needed" or "icon needed": those have one by now.
_NOT_YET = re.compile(r"테스트|임시|(?:수정|제작)\s*필요|(?:노출|연출)용"
                      r"|투명\s*무기")
_NOT_YOURS = re.compile(
    r"(?:몬스터|보스|소환수)\s*(?:\S+\s*)?(?:전용|용)(?!\w)")
_BROKEN = "save.save.careful_broken"
#: the same and :data:`_WARNINGS` in a few words
_NO_WEARING = "save.save.careful_broken_short"
_NOBODY_KNOWS = "save.save.careful_origin_short"
#: how many pieces have to share the text that says so, and how many of them
#: are looked at
_MANY, _SOME = 25, 20


def _look(catalog: Catalog, key: int, dlc: bool) -> dict[str, Any] | None:
    try:
        return _fields(catalog, key, _LOOKS, dlc)
    except MakerError as e:
        logger.info("save editor: item %d not read: %s", key, e)
        return None


def _text(catalog: Catalog, r: dict[str, Any]) -> str:
    """What the game writes about an item."""
    return catalog.item_text(r["_itemDesc"]["index"]).strip()


def _rare(catalog: Catalog, key: int, r: dict[str, Any] | None,
          sources: set[str], dlc: bool, origins: O.Origins | None,
          broken: set[str], in_dlc: bool) -> Offer | str:
    """:func:`_offer` for what no shop sells and no list of loot has. ``r``
    is how it looks, ``broken`` the texts of broken pieces, and ``in_dlc``
    says whether the DLC's shops or loot have this item of the base game."""
    if r is None or origins is None or dlc and not origins.dlc:
        return "save.save.add_origin_not_read"
    note = r["_itemMemo"].decode("utf-8", "replace")
    if key in origins.bought or _PROMOTED.search(note) \
            or any(_STORE_LISTS.search(s) for s in sources):
        return "save.save.add_purchase"
    if key in origins.awaited:
        return "save.save.add_quest_waits"
    if _NOT_GIVEN.search(note):
        return "save.save.add_not_for_players"
    if _FOR_QUEST.search(note):
        return "save.save.add_noted_quest_item"
    way = origins.way(key)
    said, locked = _ORIGINS.get(way, ""), dlc
    if not said and (in_dlc or key in _DLC_GIVES):
        said, locked = _FROM_DLC, True
    text = _text(catalog, r)
    if not said:
        if text in broken:
            return "save.save.add_broken"
        if _NOT_YET.search(note):
            return "save.save.add_noted_unfinished"
        if _HOUSE_ONLY.search(note):
            return _FOR_HOUSE
        if _NOT_YOURS.search(note):
            return "save.save.add_for_creatures"
        if not text or not _finished(r):
            return "save.save.add_looks_unfinished"
        # refine steps of its own show that somebody is meant to have it
        if not way and not any(s.startswith(f"Item({key},") for s in sources):
            return "save.save.add_nothing_gives"
    got = _fresh(catalog, key, dlc)
    if got is None:
        return _UNSURE
    if said:
        got = replace(got, origin=said, dlc=locked)
        return replace(got, warning=_BROKEN, careful=_NO_WEARING) \
            if text in broken else got
    return replace(got, warning=_WARNINGS[way], careful=_NOBODY_KNOWS)


def _finished(r: dict[str, Any]) -> bool:
    """Whether it has a picture, a model and a price."""
    return any(i["m0"]["m0"] not in (0, _NO_TEXT)
               for i in r["_itemIconList"]) and bool(
        r["_priceList"] and (r["_prefabDataList"] or r["_gimmickInfo"]))


def _broken_texts(catalog: Catalog, looks: dict[int, dict[str, Any] | None]
                  ) -> set[str]:
    """What the game writes about the armor that others wear and that breaks
    when it comes to the player. No field says that it can't be worn, only
    this text, which in English over a thousand pieces share word for word;
    another language may have put it in a few ways. It is found by that and
    by their numbers: they can't be refined and nearly all have only zeros,
    as packs and lanterns do too, but hardly two of those share a text."""
    same: dict[str, list[int]] = {}
    for k, r in looks.items():
        if r is not None and (text := _text(catalog, r)):
            same.setdefault(text, []).append(k)
    return {text for text, keys in same.items() if len(keys) >= _MANY
            and sum(_is_empty(catalog, k) for k in keys[:_SOME]) > _SOME / 2}


def _is_empty(catalog: Catalog, key: int) -> bool:
    """Whether it has one refine level, on which every number is 0."""
    r = _fields(catalog, key, ("_enchantDataList",),
                comes_with_dlc(catalog, key))
    levels = r["_enchantDataList"].get("value") or () if r else ()
    return len(levels) == 1 and not any(
        any(b[4:]) for b in levels[0]["m0"]["m1"]["m2"])


def _fresh(catalog: Catalog, key: int, dlc: bool = False) -> Offer | None:
    """The state the game makes a new one in, from its record, or None when
    the record says something no item in a save has shown.

    What makes a new item in the program reads, of the whole record, the
    wear, the refine level and sockets of ``_dropDefaultData`` with the wear
    of what is in them, and the lists of what can be put inside. How often
    it can be used and how long it recharges come from the record too,
    unless it shares that time with others: then a new one has none of its
    own."""
    try:
        r = _fields(catalog, key, _FRESH, dlc)
    except MakerError as e:
        logger.info("save editor: item %d not read: %s", key, e)
        r = None
    if r is None:
        return None
    uses = set(struct.unpack_from("<3I", r["_maxChargedUseableCount"]))
    cool = r["_cooltime"]
    waits = set(struct.unpack_from("<3Q", cool["value"])) \
        if cool.get("flag") else {0}
    shared = bool(r["_sharedCoolTimeGroupNameHash"])
    recharges = r["_itemChargeType"] == 0
    if len(uses) > 1 or len(waits) > 1 or 0 in uses \
            or recharges == (0 in waits) or shared and not recharges \
            or r["_itemChargeType"] not in (0, 1, 2):
        return None
    if any(r[f].get("flag") and r[f]["value"] for f in _HOLDS):
        return None
    stack, refine = r["_maxStackCount"], _levels(r)
    if stack < 1 or r["_applyMaxStackCap"]:
        return None
    new = r["_dropDefaultData"]
    new = new["value"] if new.get("flag") else {
        "m0": 0, "m1": (), "m3": {"tag": _NOTHING}, "m4": 0}
    level, held, opened = new["m0"], tuple(new["m1"]), new["m4"]
    if new["m3"]["tag"] != _NOTHING or level > refine \
            or len(held) > SOCKETS or opened > SOCKETS \
            or stack > 1 and (refine or held or opened):
        return None
    wear = []
    for k in held:
        its = _fields(catalog, k, ("_maxEndurance",),
                      comes_with_dlc(catalog, k))
        if its is None:
            return None
        wear.append(its["_maxEndurance"])
    return Offer(key, _most(stack), refine, level, opened, held, shared,
                 uses.pop(), 0 if shared else waits.pop(),
                 r["_maxEndurance"], tuple(wear), dlc)


#: InventoryKey of what the character carries for quests
QUEST_BAG = 5
#: _itemType of a sealed artifact
_SEALED = 4


def sealed_offer(catalog: Catalog, key: int, dlc: bool = False
                 ) -> Offer | None:
    """How the sealed artifact ``key`` of a challenge is put with the quest
    items, or None when its record isn't like that of the ones the game
    itself put there. ``dlc`` is for one that only the DLC has. The list of
    items to add never offers one."""
    try:
        r = _fields(catalog, key, _ADD_FIELDS, dlc)
    except MakerError as e:
        logger.info("save editor: item %d not read: %s", key, e)
        return None
    got = _fresh(catalog, key, dlc) if r is not None else None
    if got is None or r["_itemType"] != _SEALED or _home(r) != QUEST_BAG \
            or r["_isPreorderItem"] or r["_moneyTypeDefine"].get("flag") \
            or got != Offer(key, 1, 0, 0, 0, (), False, dlc=dlc):
        return None
    return got


def handed(catalog: Catalog, key: int, dlc: bool = False
           ) -> tuple[int, int, Offer | None, bool]:
    """An item that a quest takes or gives: the bag it goes to, how many go
    on one stack, how a new one is stored, and whether it may stand in for a
    reward. The third is None when CDUMM can't make one: living things, what
    is used up at once, money and most of what goes with the quest items.
    It is looser than :func:`offers`, as the quest takes the item away
    again."""
    r = _fields(catalog, key, (*_ADD_FIELDS, "_maxStackCount",
                               "_applyMaxStackCap"), dlc)
    if r is None:
        raise MakerError(f"item {key} isn't there")
    home, stack = _home(r), max(1, r["_maxStackCount"])
    # no save has shown more than the table's number with the quest items
    if home == BAG and not r["_applyMaxStackCap"]:
        stack = _most(stack)
    got = None
    if home in (BAG, QUEST_BAG) and not r["_isPreorderItem"] \
            and not r["_moneyTypeDefine"].get("flag") \
            and r["_itemType"] not in _CREATURES \
            and not r["_useImmediately"]:
        got = _fresh(catalog, key, dlc)
        if got is not None:
            got = replace(got, stack=stack)
    return home, stack, got, got is not None and home == BAG \
        and r["_categoryInfo"] not in PAPER_CATEGORIES \
        and r["_itemType"] not in PAPER_TYPES \
        and r["_categoryInfo"] != _EVENT


# ── a new item ─────────────────────────────────────────────────────────

SOCKETS = 5

#: (type, kind, size) of every field a new item has, or that is read to
#: make one
_NEW = {
    "ItemSaveData": {
        "_saveVersion": ("uint32", 0, 4), "_itemNo": ("ItemNo", 0, 8),
        "_itemKey": ("ItemKey", 0, 4), "_slotNo": ("TItemSlotNo", 0, 2),
        "_stackCount": ("TStackCount", 0, 8),
        "_enchantLevel": ("TEnchantLevel", 0, 2),
        "_endurance": ("TEndurance", 0, 2),
        "_maxSocketCount": ("TSocketSlotNo", 0, 1),
        "_validSocketCount": ("TSocketSlotNo", 0, 1),
        "_socketSaveDataList": ("ReflectObject", 6, 0),
        "_transferredItemKey": ("ItemKey", 0, 4),
        "_maxChargeUseableCount": ("uint32", 0, 4),
        "_chargedUseableCount": ("TickCount64", 0, 8),
        "_coolTimePerCharge": ("TickCount64", 0, 8),
        "_timeWhenPushItem": ("Ctc64", 0, 8), "_isNewMark": ("bool", 0, 1)},
    "ItemSocketSaveData": {"_currentEndurance": ("TEndurance", 0, 2),
                           "_itemKey": ("ItemKey", 0, 4)},
    "InventoryElementSaveData": {
        "_varyExpandSlotCount": ("TInventorySlotNo", 0, 2)},
}


def knows(types: Iterable[F.TypeDef]) -> bool:
    """Whether a save with these types stores a new item in the known way."""
    has = {t.name: {f.name: (f.type, f.kind, f.size) for f in t.fields}
           for t in types}
    return all(has.get(name, {}).get(f) == want
               for name, fields in _NEW.items() for f, want in fields.items())


def new_item(types: Iterable[F.TypeDef], offer: Offer, *, number: int,
             slot: int, count: int, level: int, when: int) -> F.Obj:
    """A new item as the game writes one. ``types`` are the save's own,
    ``when`` is the moment it came into the bag."""
    of = {t.name: t for t in types}

    def make(name: str, fields: dict[str, Any]) -> F.Obj:
        x = F.Obj(of[name], [None] * len(of[name].fields))
        for f, v in fields.items():
            x.values[x.type.index[f]] = v if isinstance(v, F.ObjList) \
                else x.bytes_for(f, v)
        return x
    sockets = [make("ItemSocketSaveData",
                    {"_itemKey": k, "_currentEndurance": w})
               for k, w in zip(offer.held, offer.held_wear or
                               (_NO_WEAR,) * len(offer.held), strict=True)]
    sockets += [make("ItemSocketSaveData", {})
                for _i in range(SOCKETS - len(sockets))]
    fields = {
        "_saveVersion": 1, "_itemNo": number, "_itemKey": offer.key,
        "_slotNo": slot, "_stackCount": count, "_endurance": offer.wear,
        "_maxSocketCount": SOCKETS,
        "_socketSaveDataList": F.ObjList(sockets),
        "_transferredItemKey": offer.key,
        "_maxChargeUseableCount": offer.uses,
        # with a time to recharge it is that time, for each use that is
        # ready and the next one
        "_chargedUseableCount": 0 if offer.timed else
        (offer.uses + 1) * offer.wait if offer.wait else offer.uses,
        "_timeWhenPushItem": when, "_isNewMark": 1}
    # the game leaves these out when there is nothing to say
    if offer.timed or offer.wait:
        fields["_coolTimePerCharge"] = offer.wait or _NONE
    if level:
        fields["_enchantLevel"] = level
    if offer.opened:
        fields["_validSocketCount"] = offer.opened
    return make("ItemSaveData", fields)


# ── item numbers ───────────────────────────────────────────────────────


def used_numbers(body: F.Body) -> set[int]:
    """Every number of an item or a companion anywhere in the save."""
    at = {id(t): [i for i, f in enumerate(t.fields)
                  if f.type in ("ItemNo", "MercenaryNo") and f.size == 8]
          for t in body.types}
    out = set()
    for b in body.blocks:
        for x in b.walk():
            for i in at[id(x.type)]:
                v = x.values[i]
                if isinstance(v, bytes):
                    out.update(n for n, in struct.iter_unpack("<Q", v))
    return out


def free_numbers(used: set[int], counter: int) -> Iterator[int]:
    """The numbers the game has gone past and nothing has now, the highest
    first. The game counts up from ``counter``, which is in lobby.save, so
    it never gives one of these to something else."""
    if counter < 1 << 63:
        yield from (n for n in range(counter, 0, -1) if n not in used)
