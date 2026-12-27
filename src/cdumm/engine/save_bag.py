"""How many slots the bag has: what the save says of it, and the mod that lets
the game give more than 240.

Qt-free; ``save_editor`` changes the save.

HOW THE GAME WORKS IT OUT (2.07.03)
-----------------------------------
The save only holds what was added to the slots a bag starts with
(``_varyExpandSlotCount``). When the game loads it, the bag gets

    the smaller of (start + added) and the table's most

with both from the game's ``inventory`` table: 50 and 240 for the bag, the same
on Windows and on the Mac. The DLC has a copy of that record, which counts when
the DLC is there. This was read in the program, and saves agree with it: a full
bag has 190 there. So up to 240 the save alone is enough. A save that asks for
more should get 240. That the game then writes 190 back is only inferred, from
the saves below.

Past 240 the table has to say more too, which takes a mod (:func:`mod`). The
program has no other limit for the bag alone: it is the code that gives the
Private Storage up to 1,000 slots, and the list of the bag is the one the
storage has. All places for items end at 1,460 (``save_storage.HARD_END``).
CDUMM stops at 1,000, the most the game itself has anywhere.

MORE THINGS THAN SLOTS
----------------------
A player's saves have 201 added slots and about 320 things, up to slot 332. A
later one of the same game has 190 added, and all things past slot 240 are
still there, with 5 new ones among them. What made that bag bigger isn't in
the saves: more than 190 added points to a mod, and how many slots it really
had depends on that mod's table. So that things past the end stay is inferred
from one player.

New things mostly don't fit then, but some can. What puts things in a bag
(0x277c030 in the program) stops at the bag's size, unless who calls it asks
for up to so many slots more. Then only the end of all places counts. At
least one caller always asks for that and another sometimes does; which things
in the game those are wasn't found out. That may be where the 5 came from, or
a mod was on at that time.

Nobody has tried CDUMM's mod in the running game yet.

BACKPACKS
---------
What makes the bag bigger in the game (``save_items.SPACE``) adds to the same
number, and stops at the table's most. At 240 they add nothing any more, and
one that is used then is probably used up (inferred). With the mod they go on
adding up to 1,000.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cdumm.engine.mod_maker_data import MakerError
from cdumm.engine.save_items import BAG
from cdumm.i18n import tr

__all__ = ["CARD", "MOD_NAME", "MOST", "SLOTS", "BagMod", "find_mod",
           "make_mod", "make_mod_in_worker", "mod"]

logger = logging.getLogger(__name__)

#: the change of the bag's size, and what is set
CARD, SLOTS = "bagsize", "slots"
#: the most slots CDUMM gives the bag
MOST = 1000
MOD_NAME, _AUTHOR = "Bigger bag", "CDUMM Save Editor"


@dataclass(frozen=True)
class BagMod:
    """The mod in CDUMM's list."""

    name: str
    enabled: bool
    #: it was put there just now
    new: bool = False


def mod() -> dict:
    """The mod, as Format 3. It is the same for every save: it only says how
    big a bag may get, and the save how big it is. So a second save, or a
    bigger number, needs no other."""
    from cdumm.engine.format3_builder import build_format3_targets
    return build_format3_targets(
        [("inventory.pabgb", [{
            "entry": "Character", "key": BAG, "op": "set",
            "field": "_maxSlotCount", "new": MOST}])],
        title=MOD_NAME, author=_AUTHOR,
        description=f"Lets the bag have up to {MOST:,} slots instead of 240. "
                    f"It goes with a bag that CDUMM's Save Editor made bigger "
                    f"than 240. By itself it adds no slots, but backpacks can "
                    f"then take the bag past 240. Take "
                    f"what is past slot 240 out of the bag before you turn "
                    f"this off. Nobody has tried it in the running game yet.")


def _same(file: str | None) -> bool:
    """Whether the mod CDUMM keeps in this file is :func:`mod`."""
    try:
        got = json.loads(Path(file or "").read_text(encoding="utf-8"))
        return got["targets"] == mod()["targets"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _found(db: Any) -> Iterator[tuple[int, BagMod]]:
    for key, name, enabled, file in db.connection.execute(
            "SELECT id, name, enabled, json_source FROM mods "
            "WHERE json_source IS NOT NULL AND (name = ? OR author = ?) "
            "ORDER BY enabled DESC, id", (MOD_NAME, _AUTHOR)).fetchall():
        if _same(file):
            yield key, BagMod(name, bool(enabled))


def find_mod(db: Any) -> BagMod | None:
    """The mod when it is in the list already, whatever its name is now."""
    return next((m for _key, m in _found(db)), None)


def make_mod(game_dir: Path, *, db: Any, snapshot: Any, deltas_dir: Path
             ) -> BagMod:
    """The mod in CDUMM's list: the one that is there, or a new one, which is
    off as every new mod is. Raises :class:`MakerError`."""
    from cdumm.engine.format3_builder import import_format3_mod
    from cdumm.engine.mod_maker import install_blocker
    if install_blocker(game_dir):
        raise MakerError(tr("save.save.bag_mod_not_on_mac"))
    if (there := find_mod(db)) is not None:
        return there
    new = mod()
    info = new["modinfo"]
    res = import_format3_mod(new, title=info["title"], game_dir=game_dir,
                             db=db, snapshot=snapshot, deltas_dir=deltas_dir)
    if res.error or res.mod_id is None:
        logger.warning("bag mod: import refused: %s", res.error)
        raise MakerError(tr("save.save.bag_mod_not_added"))
    db.connection.execute(
        "UPDATE mods SET name = ?, author = ?, version = ?, description = ? "
        "WHERE id = ?", (info["title"], info["author"], info["version"],
                         info["description"], res.mod_id))
    db.connection.commit()
    return BagMod(info["title"], False, True)


def make_mod_in_worker(game_dir: Path, *, db_path: Path | str,
                       deltas_dir: Path) -> BagMod:
    """:func:`make_mod` for a worker thread, which needs a connection of its
    own."""
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    db = Database(Path(db_path))
    try:
        db.initialize()
        return make_mod(game_dir, db=db, snapshot=SnapshotManager(db),
                        deltas_dir=deltas_dir)
    finally:
        db.close()
