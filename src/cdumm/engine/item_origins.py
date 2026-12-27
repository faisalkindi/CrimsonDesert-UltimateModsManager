"""Where an item comes from when no shop sells it and no ordinary list of
loot holds it: what quests give, what lies in the world, what is crafted,
and who in the game wears it.

Qt-free. ``save_items`` asks it about the items it would otherwise hold back.
All of it is read from the player's own tables (2.07) each time: no item is
named here.

What it can't see: rewards that a scene hands out, and chests that stand only
in the level files. An item found in a chest's list but on no map is told
apart for that reason (:data:`CHEST`).
"""
from __future__ import annotations

import logging
import re
import struct
from bisect import bisect_right
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cdumm.engine import table_codec_206 as C
from cdumm.engine.map_tables import _objects, _records
from cdumm.engine.mod_maker_data import (
    ITEMS,
    LOOT,
    Catalog,
    LoadCancelled,
    _peek_table,
    changed_records,
)

logger = logging.getLogger(__name__)

# The order is that in which one is said when several are true.
QUEST, WORLD, PEOPLE, FACTION, STAND, CRAFT, CHEST, WORN, THING = (
    "quest", "world", "people", "faction", "stand", "craft", "chest", "worn",
    "thing")
#: what normal play gives for certain
PLAIN = (QUEST, WORLD, PEOPLE, FACTION, STAND, CRAFT)
# THING: an object of the game becomes the item when it is picked up. The
# plates, cups and pictures of the towns are such, but so is a sword that was
# laid down, so it doesn't show that there is one to be found.

#: the first number of a mission's step that waits for the player to get a
#: thing, or to craft it. One that is already there may not count.
_WAITS = {0, 6}
_NAMED = re.compile(r"\w*Item(?:Key)?\(\s*(\w+)")
#: a condition that wants a thing not to be there. The game writes it in
#: more than one way, also as CheckhaveItem.
_NOT_OWNED = re.compile(r"!\s*Check(?:Have|Equip)Item\(\s*(\w+)",
                        re.IGNORECASE)


#: a condition that asks what the player has, by the item or its group
_HAS = re.compile(r"Check\w*Item\w*\(\s*(\w+)", re.IGNORECASE)


@dataclass
class Origins:
    """What was found out about the items asked for."""

    #: item -> the ways above
    ways: dict[int, set[str]] = field(default_factory=dict)
    #: what a step of a quest waits for, or may not find there
    awaited: set[int] = field(default_factory=set)
    #: what a purchase, an edition or a promotion gives
    bought: set[int] = field(default_factory=set)
    #: whether all of that is known for what only the DLC has too
    dlc: bool = True

    def way(self, key: int) -> str:
        """The one to say, or ""."""
        mine = self.ways.get(key, ())
        return next((w for w in (*PLAIN, CHEST, WORN, THING) if w in mine), "")


def _first(rows: Iterable[bytes]) -> Iterator[int]:
    return (struct.unpack_from("<I", b)[0] for b in rows)


def _holding(table: C.Table, numbers: Iterable[int]) -> set[int]:
    """The records in whose bytes one of these numbers stands, to read only
    those. It may be there by chance, but none is missed."""
    lows: dict[bytes, set[bytes]] = {}
    for n in numbers:
        b = struct.pack("<I", n)
        lows.setdefault(b[2:], set()).add(b[:2])
    starts = [r.span[0] for r in table.records]
    out = set()
    for high, low in lows.items():
        at = table.body.find(high, 2)
        while at >= 0:
            if table.body[at - 2:at] in low:
                i = bisect_right(starts, at - 2) - 1
                if i >= 0:
                    out.add(table.records[i].key)
            at = table.body.find(high, at + 1)
    return out


def _naming(table: C.Table, fields: Iterable[str], numbers: Iterable[int]
            ) -> Callable[[int], bool]:
    """Whether a record has one of these numbers in these fields, or bytes
    that look like it. Quicker than reading them."""
    order, body = [n for n, _d in table.fields], table.body
    wanted = [order.index(f) for f in fields]
    packed = {struct.pack("<I", n) for n in numbers}

    def names(key: int) -> bool:
        spans = table.vanilla_spans(table.record(key), wanted).values()
        return any(body[i:i + 4] in packed
                   for p, n in spans for i in range(p, p + n - 3))
    return names


class _Reader:
    """One reading. What only the DLC's tables say counts for the DLC's own
    items, as with shops and loot: a base item has to be in the base game."""

    def __init__(self, catalog: Catalog, wanted: Collection[int],
                 lists: dict[int, set[int]]):
        self.catalog = catalog
        self.wanted = frozenset(wanted)
        self.theirs = {e.key for e in catalog.entries(ITEMS)
                       if e.dlc} & self.wanted
        #: those the record being read counts for
        self.counts = self.wanted
        #: drop list -> the items asked for that are in it
        self.lists = lists
        self.found = Origins()
        self.items = {e.internal.lower(): e.key
                      for e in reversed(catalog.entries(ITEMS))}

    def rows(self, stem: str, fields: tuple[str, ...], *,
             every: bool = False, items: bool = False,
             lists: bool = False, naming: Collection[int] | None = None
             ) -> Iterator[tuple[int, dict]]:
        """These fields of every base record, then of every one the DLC adds
        or changes. To save time some that say nothing about the items asked
        for are left out: with ``items`` those whose fields name none, with
        ``lists`` those that name no drop list with one, with ``naming``
        those that have none of these numbers, and without ``every`` the
        DLC's that name none of its own."""
        game, roots = self.catalog.game_dir, self.catalog._roots
        base = _peek_table(game, stem, roots)
        if base is None:
            raise LookupError(f"no {stem}")
        self.counts = self.wanted
        only: Callable[[int], bool] = lambda _key: True
        if items:
            only = _naming(base, fields, self.wanted)
        elif lists:
            only = _holding(base, self.lists).__contains__
        elif naming is not None:
            only = _holding(base, naming).__contains__
        yield from _records(base, fields, only)
        if not self.catalog.has_dlc or not self.found.dlc:
            return
        try:
            more = _peek_table(game, stem, roots, True)
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the base game's do without
            logger.info("save editor: the DLC's %s not read: %s", stem, e)
            more = None
        if more is None:
            self.found.dlc = False
            return
        self.counts = self.theirs
        if naming is not None:
            yield from _records(more, fields,
                                _holding(more, naming).__contains__)
            return
        changed = changed_records(more, base)
        if not every:
            changed &= _holding(more, self.theirs | {
                k for k, held in self.lists.items() if held & self.theirs})
        yield from _records(more, fields, changed.__contains__)

    def item(self, key: int, way: str) -> None:
        if key in self.counts:
            self.found.ways.setdefault(key, set()).add(way)

    def list_(self, key: int, way: str) -> None:
        for i in self.lists.get(key, ()):
            self.item(i, way)

    def named(self, pattern: re.Pattern, text: str) -> set[int]:
        got = {self.items.get(w.lower(), 0) for w in pattern.findall(text)}
        return got & self.wanted

    def read(self) -> Origins:
        for part in (self.quests, self.world, self.people, self.factions,
                     self.crafts, self.purchases):
            part()
        return self.found

    def quests(self) -> None:
        asks: dict[int, set[int]] = {}
        for k, r in self.rows("conditioninfo", ("_originalString",),
                              every=True):
            text = (r["_originalString"] or b"").decode("utf-8", "replace")
            if "Item" in text:
                self.found.awaited |= self.named(_NOT_OWNED, text)
                asks[k] = self.named(_NAMED, text)
        for _k, r in self.rows("missioninfo", ("_resultDataList",
                                               "_challengeEventList"),
                              every=True):
            for x in r["_resultDataList"] or ():
                self.list_(x["m0"]["m2"], QUEST)
                self.item(x["m0"]["m3"], QUEST)
            for x in r["_challengeEventList"] or ():
                m = x["m0"]
                while "v" in m:
                    m = m["v"]
                kind, _what, condition = struct.unpack_from("<BQI", m["m0"])
                if kind in _WAITS:
                    self.found.awaited |= asks.get(condition, set()) \
                        | {m["m2"]} & self.wanted

    def world(self) -> None:
        """What the things on the map hold. The same chest stands in many
        places, and each place says by a number which of its items it
        has."""
        def placed_in(where: Path | None) -> set[tuple[int, int]]:
            return {(o.gimmick, o.drop)
                    for o in _objects(self.catalog, where) or ()}
        base = placed_in(None)
        if not base:
            raise LookupError("no map objects")
        more = set(base)
        if self.catalog.has_dlc:
            for p in sorted((self.catalog.game_dir / "dlc").glob("*")):
                try:
                    more |= placed_in(p) if p.is_dir() else set()
                except LoadCancelled:
                    raise
                except Exception as e:  # noqa: BLE001 - as in ``rows``
                    logger.info("save editor: the DLC's objects not read: "
                                "%s", e)
        for k, r in self.rows("gimmickinfo", ("_dropInfoDataList",
                                              "_buyableDropItem",
                                              "_convertItemInfo"),
                              items=True):
            placed = base if self.counts is self.wanted else more
            for x in _value(r["_dropInfoDataList"]) or ():
                self.item(_item_of(x["m0"]),
                          WORLD if (k, x["m1"]) in placed else CHEST)
            self.item(_item_of(r["_buyableDropItem"]), STAND)
            self.item(r["_convertItemInfo"] or 0, THING)

    def people(self) -> None:
        for _k, r in self.rows("characterinfo", ("_characterRewardDataList",
                                                 "_equipItemInfoList")):
            reward, worn = (r["_characterRewardDataList"],
                            r["_equipItemInfoList"])
            for n in _first(reward["v"]["v"] if reward else ()):
                self.list_(n, PEOPLE)
            for n in _first(worn["v"] if worn else ()):
                self.item(n, WORN)

    def factions(self) -> None:
        for _k, r in self.rows("factionnode", ("_factionScheduleInfoList",),
                              lists=True):
            for x in r["_factionScheduleInfoList"] or ():
                for n in _first((x["m10"]["m0"],)):
                    self.list_(n, FACTION)

    def crafts(self) -> None:
        """A recipe that takes one material and a knowledge that no item
        teaches is how a one-off is made anew once it was had, so it doesn't
        say where that comes from."""
        anew: dict[int, set[int]] = {}
        for _k, r in self.rows("multichangeinfo", (
                "_isBlocked", "_needKnowledgeInfo", "_fixedMaterialDataList",
                "_resultDropInfoList"), lists=True):
            made = {i for n in r["_resultDropInfoList"] or ()
                    for i in self.lists.get(n, ())}
            if made and not r["_isBlocked"]:
                # with itself as a material it is only made better
                used = set(_first(r["_fixedMaterialDataList"] or ()))
                knowledge = r["_needKnowledgeInfo"]
                if len(used) == 1 and knowledge:
                    anew.setdefault(knowledge, set()).update(
                        (made - used) & self.counts)
                    continue
                for i in made - used if used else ():
                    self.item(i, CRAFT)
        if not any(anew.values()):
            return
        for _k, r in self.rows("iteminfo", ("_inspectDataList",),
                              naming=anew):
            for x in _value(r["_inspectDataList"]) or ():
                for i in anew.get(x["m8"], ()):
                    self.found.ways.setdefault(i, set()).add(CRAFT)

    def purchases(self) -> None:
        for _k, r in self.rows("entitlementinfo", ("_resultDropInfoList",),
                              every=True):
            for n in r["_resultDropInfoList"] or ():
                self.found.bought |= self.lists.get(n, set())


def asked_for(catalog: Catalog) -> frozenset[int | str] | None:
    """The items that some condition of the game names: that the player has
    one, wears one or got one. The groups of items that it asks him to have
    are in it by their names, in small letters. None when that can't be read.
    Takes a moment."""
    keys = {e.key for e in catalog.entries(ITEMS)}
    try:
        reader = _Reader(catalog, keys, {})
        out: set[int | str] = set()
        for _k, r in reader.rows("conditioninfo", ("_originalString",),
                                 every=True):
            text = (r["_originalString"] or b"").decode("utf-8", "replace")
            out |= reader.named(_NAMED, text)
            out.update(w.lower() for w in _HAS.findall(text))
        return frozenset(out)
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - then nothing moves by itself
        logger.info("save editor: conditions not read: %s: %s",
                    type(e).__name__, e)
        return None


def _value(m: dict | None) -> Any:
    return m["value"] if m and m.get("flag") else None


def _item_of(m: dict | None) -> int:
    """The item a drop entry gives, 0 when it gives something else."""
    v = _value(m)
    return v["v"]["m0"] if v and v["v"]["m1"]["tag"] == 0 else 0


def read(catalog: Catalog, wanted: Collection[int],
         sources: dict[int, set[str]]) -> Origins | None:
    """Where the items ``wanted`` come from; ``sources`` are the names of the
    shops and drop lists they are in. None when the game's tables can't be
    read as they are known: then nothing may be said about any of them."""
    keys: dict[str, set[int]] = {}
    for e in catalog.entries(LOOT):
        keys.setdefault(e.internal, set()).add(e.key)
    lists: dict[int, set[int]] = {}
    for i in wanted:
        for name in sources.get(i, ()):
            for k in keys.get(name, ()):
                lists.setdefault(k, set()).add(i)
    try:
        return _Reader(catalog, wanted, lists).read()
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - these items are held back then
        logger.info("save editor: origins not read: %s: %s",
                    type(e).__name__, e)
        return None
