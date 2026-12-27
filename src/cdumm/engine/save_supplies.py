"""The camp's resources in a save: Camp Funds, Food, Timber, Stone and Weapons,
and the Greymane Contribution that can be spent.

Qt-free; ``save_editor`` does the rest. Each of them is one stack in a list of
items of its own, next to the bag, and only its count is ever changed.

WHAT IS KNOWN (game 2.07.03)
----------------------------
The game puts all of them in the list with key :data:`PURSE`. A save has the
five from the moment the camp opens, and none of them before; the first of the
camp's variables comes with them. The same item numbers also stand in other
parts of a save, for what was given to churches: so they are only looked for in
that list. The game's own limit is far higher than :data:`MOST`.

The contribution that can be spent was never above the level that was reached
in any save, so CDUMM gives back no more than that. The level itself, and what
was donated, is a record of what the player did and stays as it is.

Nothing is put in that isn't there: whether the game takes a resource out when
all of it is spent isn't known, nor what it does with one that is there early.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

from cdumm.engine import save_file as F
from cdumm.engine import save_storage as R
from cdumm.engine.mod_maker_data import Catalog, MakerError, Setting
from cdumm.i18n import tr

__all__ = ["CARD", "CONTRIBUTION", "MOST", "PURSE", "RESOURCES", "Stock",
           "read"]

#: the changes to them: this and the item
CARD = "stock/"
#: InventoryKey of the list they are in
PURSE = 1
#: ItemKey of Camp Funds, Food, Timber, Stone and Weapons
RESOURCES = (11, 12, 13, 14, 15)
CONTRIBUTION = 1000658
#: The most of a resource a save is given. It pays for anything that the camp
#: has to offer at once, and even a small float is exact up to there, as with
#: ``save_editor.MOST_COPPER``.
MOST = 10_000_000
#: SubLevelKey of the contribution's level
_LEVEL = 600
#: _categoryInfo of the resources, and of the contribution
_CATEGORY = dict.fromkeys(RESOURCES, 60008) | {CONTRIBUTION: 60001}
#: the variable that is on once the camp is open
_OPEN = 1000004
_FIELDS = ("_itemPushInventoryContentsType", "_moneyTypeDefine",
           "_maxStackCount", "_applyMaxStackCap", "_categoryInfo")

#: why something can't be changed. The names are ones of this module too,
#: which are the texts themselves (:func:`__getattr__`).
_WHYS = {"NO_GAME": "save.save.stock_no_game_folder",
         "CLOSED": "save.save.stock_camp_not_open",
         "EMPTY": "save.save.stock_empty",
         "UNKNOWN": "save.save.stock_unknown",
         "NONE_NOW": "save.save.stock_none_of_this"}
_CHANGED = "save.save.stock_game_differs"
_TWICE = "save.save.stock_item_unknown"


def __getattr__(name: str) -> str:
    if name not in _WHYS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return tr(_WHYS[name])


@dataclass(frozen=True)
class Stock:
    """What :func:`read` found."""

    #: item -> its number, with what it may be. They are all called "count".
    settings: dict[int, Setting] = field(default_factory=dict)
    #: item -> its place in the body
    places: dict[int, tuple] = field(default_factory=dict)
    #: item -> why this one can't be changed
    whys: dict[int, str] = field(default_factory=dict)
    #: why none of them can be, or ""
    note: str = ""


def _stack(catalog: Catalog, key: int) -> int | None:
    """The biggest stack the game's table gives this, None when the item isn't
    what it is known to be."""
    try:
        r = catalog.item_fields(key, _FIELDS)
    except MakerError:
        return None
    if r is None or struct.unpack_from(
            "<H", r["_itemPushInventoryContentsType"])[0] != PURSE \
            or not r["_moneyTypeDefine"].get("flag") \
            or r["_applyMaxStackCap"] or r["_categoryInfo"] != _CATEGORY[key]:
        return None
    return r["_maxStackCount"]


def _level(body: F.Body) -> int:
    """The level of the contribution that was reached, 0 when that can't be
    told. The game can store one below 0."""
    got: list[Any] = []
    for b in body.blocks:
        if b.type.name != "SubLevelSaveData" or "_list" not in b.type.index:
            continue
        got += [x.raw("_level") if "_level" in x.type.index else None
                for x in b.list("_list") if x.int("_key") == _LEVEL]
    if len(got) != 1 or not isinstance(got[0], bytes) or len(got[0]) != 4:
        return 0
    return max(0, struct.unpack("<i", got[0])[0])


def _setting(key: int, title: str, now: int, stack: int, level: int
             ) -> Setting:
    if key != CONTRIBUTION:
        most = max(now, min(stack, MOST))
        return Setting("count", title, now, now, 1, most, step=1000,
                       hint=tr("save.save.stock_most", most=f"{MOST:,}"))
    return Setting(
        "count", title, now, now, 1, max(now, min(stack, level)),
        hint=tr("save.save.contribution_up_to_level") if level else
        tr("save.save.contribution_no_level"))


def read(body: F.Body, catalog: Catalog | None) -> Stock:
    """What the save has of them, and why something can't be changed."""
    if catalog is None:
        return Stock(note=tr(_WHYS["NO_GAME"]))
    nth, inventory = next((i, b) for i, b in enumerate(body.blocks)
                          if b.type.name == "InventorySaveData")
    purses = [(i, b) for i, b in enumerate(inventory.list("_inventorylist"))
              if b.int("_inventoryKey") == PURSE]
    if len(purses) != 1:
        return Stock(note=tr(_WHYS["UNKNOWN"]))
    at, purse = purses[0]
    rows: dict[int, list[tuple[int, F.Obj]]] = {k: [] for k in _CATEGORY}
    for i, x in enumerate(purse.list("_itemList")):
        if x.type.name == "ItemSaveData" and x.int("_itemKey") in rows:
            rows[x.int("_itemKey")].append((i, x))
    is_open = _OPEN in (R.levels_on(body) or ())
    if not any(rows[k] for k in RESOURCES):
        return Stock(note=tr(_WHYS["EMPTY" if is_open else "CLOSED"]))
    if any(len(rows[k]) > 1 for k in RESOURCES) or not is_open:
        return Stock(note=tr(_WHYS["UNKNOWN"]))
    out, level = Stock(), _level(body)
    for key, found in rows.items():
        stack = _stack(catalog, key)
        # a count is a signed number, so one from there on is below 0
        now = found[0][1].int("_stackCount", 0) if len(found) == 1 else 0
        if why := _TWICE if len(found) > 1 or now >= 1 << 63 else \
                _CHANGED if stack is None else "" if now else \
                _WHYS["NONE_NOW"]:
            out.whys[key] = tr(why)
            continue
        out.settings[key] = _setting(key, catalog.item_title(key), now, stack,
                                     level)
        out.places[key] = (nth, "_inventorylist", at, "_itemList",
                           found[0][0])
    return out
