"""What a slot of the game's own inventory shows of an item: the colour of its
kind, the signs in its corners, the group it is in, and where worn gear sits.

Qt-free, and nothing here changes a save. ``save_editor.OpenSave`` puts it
together with what the save says of a thing.

WHERE IT COMES FROM (2.07.03)
-----------------------------
The groups are records of ``itemgroupinfo``. Five of them are the icons above
the bag, others the kinds things can be folded by ("Shield"); an item lists
all it is in. Its record in ``iteminfo`` names the sign at the bottom left,
says how many go on a stack, what it costs, and which knowledge reading it
gives. All of this was compared with pictures of the game and the save they
were taken from.

What isn't known stays out: a paper of a group that no picture shows gets no
'?', and a worn thing with more than one charge no number.
"""
from __future__ import annotations

import logging
import re
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from cdumm.engine.mod_maker_data import Catalog, ItemGroup, MakerError
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["ALL", "AMMO", "FIELD", "KEY", "KEY_ITEMS", "PLACES", "PLAIN",
           "SPECIAL", "SPECIAL_GOODS", "TRADE", "Fill", "Group", "Look",
           "Place", "Shown", "colour", "describe", "groups", "look",
           "prepare", "slot_name", "slots_for", "sprites"]

#: InventoryKey of the special goods and of the key items
SPECIAL_GOODS, KEY_ITEMS = 4, 5

# ── the groups above the bag ───────────────────────────────────────────

#: the group that has everything, which isn't one of the game's records
ALL = 0
#: the groups in the game's order, and the end of the picture's name
_TABS = ((ALL, "bag"), (18167, "Equip"), (18171, "Food"),
         (18172, "Material"), (18163, "Document"), (18177, "ETC"))
_TAB_KEYS = tuple(k for k, _s in _TABS if k)


@dataclass(frozen=True)
class Group:
    """One of the icons above the bag."""

    key: int
    #: the game's name for it, in the language of the items' names
    name: str
    #: the picture, for ``GamePictures``
    sprite: str


def _sprite_of(tab: int) -> str:
    return f"cd_uitexture_tab_icon_inventory_{dict(_TABS)[tab]}"


def groups(catalog: Catalog | None) -> tuple[Group, ...]:
    """The six groups in the game's order, the one with everything first."""
    known = _known(catalog).groups if catalog is not None else {}
    names = {ALL: tr("save.save.group_all"),
             18167: tr("save.save.group_equipment"),
             18171: tr("save.save.group_consumable"),
             18172: tr("save.save.group_materials"),
             18163: tr("save.save.group_document"),
             18177: tr("save.save.group_others")}
    return tuple(Group(k, k in known and known[k].name or names[k],
                       _sprite_of(k)) for k, _sprite in _TABS)


# ── an item ────────────────────────────────────────────────────────────

#: The four colours of a slot. There is none for how good an item is.
PLAIN, TRADE, KEY, SPECIAL = "plain", "trade", "key", "special"
#: _itemType of trade goods, loose and packed
_TRADE_TYPES = {61, 62}
#: _emojiTextureID -> the picture of the sign
_SIGNS = {
    117025019: "cd_icon_common_auction_balance_scale",
    1796878205: "cd_icon_common_auction_balance_scale_package",
    1560479618: "cd_icon_common_housing_00",
    3946561790: "cd_icon_common_AbyssGear_00",
    1423305323: "cd_icon_common_camp_donation_00",
    4271949333: "cd_icon_common_faction_coin_Greymane",
    221554075: "cd_icon_common_faction_coin_Hernand",
    2942285392: "cd_icon_common_faction_coin_Pailune",
    333657268: "cd_icon_common_faction_coin_Demeniss",
    2339474314: "cd_icon_common_faction_coin_Delesyia",
    3882856049: "cd_icon_common_faction_coin_Varnian"}
#: _itemCageType -> the frame around a living thing
_CAGES = {0: "cd_icon_common_frame_inventory_animal_00",
          1: "cd_icon_common_frame_inventory_fish_00"}
#: The groups whose papers get the '?': books, documents and posters. Maps
#: among them don't.
_READ_GROUPS = {18305, 18299, 18300}
#: the group of arrows, bullets and the like
_PROJECTILES = 18320
_MAP_TYPES = {46, 63}
#: after every group there is
_LAST = 1 << 16
#: What the game's texts have between the words, and around a word that is
#: a link: {StaticInfo:Knowledge:...#Health}
_MARKS = re.compile(r"<[^<>]*>")
_LINK = re.compile(r"\{[^{}#]*#([^{}]*)\}")
#: ItemKey of the money that prices are in
_COPPER = 1

_FIELDS = ("_itemGroupInfoList", "_itemType", "_maxStackCount",
           "_itemPushInventoryContentsType", "_emojiTextureID", "_priceList",
           "_itemChargeType", "_maxChargedUseableCount", "_inspectDataList",
           "_itemDesc")


@dataclass(frozen=True)
class Look:
    """What the game's tables say of how an item is shown."""

    #: the groups above the bag it is in, mostly one, without :data:`ALL`
    tabs: tuple[int, ...] = ()
    #: the kind of item in the game's words ("Shield"), or ""
    kind: str = ""
    #: how many go on one stack in the game's table, 0 when that isn't known
    stack: int = 0
    trade: bool = False
    #: the InventoryKey it goes to by itself
    home: int = 0
    #: the picture of the sign at the bottom left, or ""
    sign: str = ""
    #: the picture of the net or cage around it, or ""
    cage: str = ""
    #: what it costs, and where its kind comes among those that cost the same
    price: int = 0
    order: int = _LAST
    #: the number on it when it is worn, 0 for none
    uses: int = 0
    #: the knowledge that reading it gives, where the game marks it unread
    reads: frozenset[int] = frozenset()
    #: the number of the game's text about it
    about: int = 0
    #: whether it is something to shoot, which the slot of the arrows takes
    ammo: bool = False

    @property
    def rank(self) -> tuple[bool, int, int]:
        """Its place in the list, which goes by price. Where the game puts
        what costs next to nothing isn't known, only that it isn't at the
        front."""
        return self.price <= 1, self.price, self.order


class _Known:
    """What was read of a catalog's game."""

    def __init__(self, catalog: Catalog):
        self.groups: dict[int, ItemGroup] = catalog.item_groups()
        self.looks: dict[int, Look] = {}


_books: WeakKeyDictionary[Catalog, _Known] = WeakKeyDictionary()


def _known(catalog: Catalog) -> _Known:
    got = _books.get(catalog)
    if got is None:
        got = _books[catalog] = _Known(catalog)
    return got


def prepare(catalog: Catalog | None, keys: Iterable[int] = ()) -> None:
    """Read the groups and these items, so that nothing is left to read when
    they are drawn. Call it from a worker."""
    if catalog is not None:
        _known(catalog)
        for key in keys:
            look(catalog, key)


def look(catalog: Catalog | None, key: int) -> Look:
    """How the item ``key`` is shown. One that can't be read is plain."""
    if catalog is None:
        return Look()
    known = _known(catalog)
    got = known.looks.get(key)
    if got is None:
        try:
            r = catalog.item_fields(key, _FIELDS, dlc=True)
            got = Look() if r is None else _look(r, known.groups)
        except (MakerError, struct.error, KeyError, TypeError) as e:
            logger.info("save editor: look of item %d not read: %s", key, e)
            got = Look()
        known.looks[key] = got
    return got


def _look(r: dict, known: dict[int, ItemGroup]) -> Look:
    listed = r["_itemGroupInfoList"]
    mine = [known[g] for g in listed if g in known]
    fold = next((g for g in mine if g.folds), None)
    price = next((struct.unpack_from("<Q", p, 4)[0] for p in r["_priceList"]
                  if struct.unpack_from("<I", p)[0] == _COPPER), 0)
    uses = struct.unpack_from("<I", r["_maxChargedUseableCount"])[0]
    reads = frozenset(
        x["m8"] for x in r["_inspectDataList"].get("value") or ()
        if x["m8"]) if r["_itemType"] not in _MAP_TYPES \
        and not _READ_GROUPS.isdisjoint(listed) else frozenset()
    return Look(
        tabs=tuple(k for k in _TAB_KEYS if k in listed),
        kind=fold.name if fold else "",
        stack=max(1, r["_maxStackCount"]),
        trade=r["_itemType"] in _TRADE_TYPES,
        home=struct.unpack_from("<H", r["_itemPushInventoryContentsType"])[0],
        sign=_SIGNS.get(r["_emojiTextureID"], ""),
        cage=next((_CAGES[g.cage] for g in mine if g.cage in _CAGES), ""),
        price=price, order=fold.order if fold else _LAST,
        # pictures only show what a 1 looks like
        uses=1 if r["_itemChargeType"] == 0 and uses == 1 else 0,
        reads=reads, about=r["_itemDesc"]["index"],
        ammo=_PROJECTILES in listed)


def describe(catalog: Catalog | None, key: int) -> str:
    """What the game writes about the item ``key``, or ""."""
    if catalog is None or not (n := look(catalog, key).about):
        return ""
    text = _LINK.sub(r"\1", _MARKS.sub(" ", catalog.item_text(n)))
    # one with something else that the game fills in says too little
    return "" if "{" in text else " ".join(text.split())


def colour(of: Look, inventory: int | None) -> str:
    """The colour of its slot in this place, or worn when that is None: worn
    gear goes by the place that it belongs in."""
    where = of.home if inventory is None else inventory
    if where == SPECIAL_GOODS:
        return SPECIAL
    if where == KEY_ITEMS:
        return KEY
    return TRADE if of.trade else PLAIN


def slots_for(stack: int, count: int) -> int:
    """How many slots the game counts a stack as, 1 when what goes on one
    isn't known. In a played save this came to 430 for the whole bag, money
    included, where the game had shown 431 about then."""
    return max(1, -(-count // stack)) if stack > 0 else 1


@dataclass(frozen=True)
class Shown:
    """All that is drawn of one thing."""

    #: PLAIN, TRADE, KEY or SPECIAL
    colour: str = PLAIN
    #: the groups above the bag that show it, besides the one with everything
    tabs: tuple[int, ...] = ()
    #: the kind of item in the game's words, or ""
    kind: str = ""
    #: the number at the bottom right, None for something that never stacks
    count: int | None = None
    refine: int = 0
    #: the pictures of the sign at the bottom left and of the net or cage
    sign: str = ""
    cage: str = ""
    #: the '!' and the '?'
    new: bool = False
    unread: bool = False
    #: what is in each open socket of worn gear, 0 for nothing
    sockets: tuple[int, ...] = ()
    #: the number in the middle of worn gear, 0 for none
    uses: int = 0
    #: about how many slots the game counts it as
    slots: int = 1

    @property
    def stand_in(self) -> str:
        """The picture of its group, for a thing that has none itself."""
        return _sprite_of(next((k for k in _TAB_KEYS if k in self.tabs),
                               ALL))

    @property
    def tier(self) -> str:
        """The picture of the refine level: a stroke for each of the first
        nine, and one sign for the tenth."""
        return f"cd_icon_item_tier_{min(self.refine, 10):02d}" \
            if self.refine > 0 else ""


@dataclass(frozen=True)
class Fill:
    """The numbers under the bag."""

    #: how many things are in it, and how many key items there are
    things: int
    keys: int
    #: how many slots it has, None when that isn't known
    size: int | None
    #: how many slots the things take, with a stack that is too big, and the
    #: money, counted as several like the game does
    split: int

    @property
    def tight(self) -> bool:
        """Whether the bag is so full that the game picks nothing up."""
        return self.size is not None and self.split > self.size


# ── worn gear ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Place:
    """Where the game draws a slot of worn gear: the top left corner in a
    field of :data:`FIELD`."""

    slot: int
    x: int
    y: int
    #: a big round one, or a small square one
    round: bool
    #: the picture of an empty one
    sprite: str

    @property
    def side(self) -> int:
        return ROUND if self.round else SQUARE


#: the size of the field, and of the slots in it
FIELD, ROUND, SQUARE = (404, 388), 86, 60
#: the slot of the arrows, which isn't worn: it shows a stack in the bag
AMMO = -1
#: The slots with their places: first the round ones, then the square ones,
#: each line by line
PLACES = tuple(Place(slot, x, y, round_, f"icon_common_emptyslot_{sprite}")
               for slot, x, y, round_, sprite in (
    (3, 159, 0, True, "armor_helmet"),
    (2, 69, 91, True, "weapon_bow"),
    (4, 159, 91, True, "armor_breastplate"),
    (16, 249, 91, True, "armor_cloak"),
    (0, 69, 182, True, "weapon_sword"),
    (5, 159, 182, True, "armor_gauntlet"),
    (1, 249, 182, True, "weapon_shield"),
    (6, 159, 273, True, "armor_boots"),
    (17, 0, 3, False, "accessary_glass"),
    (7, 67, 3, False, "accessary_earring"),
    (8, 277, 3, False, "accessary_earring"),
    (18, 344, 3, False, "accessary_mask"),
    (9, 0, 70, False, "accessary_necklace"),
    (15, 344, 70, False, "accessary_lantern"),
    (AMMO, 0, 149, False, "ammo"),
    (19, 344, 149, False, "accessary_backpack"),
    (13, 0, 229, False, "weapone_handaxe"),
    (14, 344, 229, False, "tool"),
    (12, 0, 296, False, "weapon_dagger"),
    (10, 67, 296, False, "accessary_ring"),
    (11, 277, 296, False, "accessary_ring"),
    (20, 344, 296, False, "accessary_RinkBand")))

#: slot -> the group its name is taken from
_NAMED_BY_GROUP = {
    0: 18279, 1: 18280, 2: 18282, 3: 18285, 4: 18286, 5: 18288, 6: 18289,
    7: 18291, 8: 18291, 9: 18290, 10: 18292, 11: 18292, 12: 18283,
    13: 18281, 14: 18284, 16: 18287, 17: 18293, 18: 18294, 19: 18295,
    AMMO: _PROJECTILES,
    # the second ones of 0, 1 and 2, which the game's screen has no place for
    22: 18279, 23: 18280, 24: 18282}
#: and the EquipTypeKey, for the two kinds that no group is only for
_NAMED_BY_TYPE = {15: 2546137832, 20: 2553574904}


def slot_name(catalog: Catalog | None, slot: int) -> str:
    """The game's word for what goes in a slot of worn gear, "" for one that
    isn't known."""
    if catalog is None:
        return ""
    if slot in _NAMED_BY_TYPE:
        return catalog.equip_type_name(_NAMED_BY_TYPE[slot])
    got = _known(catalog).groups.get(_NAMED_BY_GROUP.get(slot, ALL))
    return got.name if got is not None else ""


def sprites() -> tuple[str, ...]:
    """The names of all the small pictures above, for reading them ahead."""
    return (*(_sprite_of(k) for k, _s in _TABS),
            *_SIGNS.values(), *_CAGES.values(),
            *(Shown(refine=n).tier for n in range(1, 11)),
            *dict.fromkeys(p.sprite for p in PLACES))
