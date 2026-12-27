"""Where the player's camp is, and putting his character there.

Qt-free; ``save_editor`` does the rest. Where the camp is only is read. Of the
character nothing is written but the place the save has for him and which way he
looks there.

WHAT IS KNOWN (game 2.07.03)
----------------------------
The camp starts at Howling Hill and moves to the City of Pailune with the
quest :data:`QUEST`. The ground of both camps, and what is offered in them, ask
in the game's tables whether that quest is complete; no variable says it. When
CDUMM completes the quest, it leaves the end of it to the game. In a save that
was loaded that way the game had done all of it by itself: the quest was over,
its rewards were given, the variable of the new camp was on, and the 21 scenes
of the people there had the same state as in the save of a player who had
moved long ago. So there is nothing here to repair.

The companions' ``_spawnPosition`` still says Howling Hill after that, but it
does so too for one of that other player's, whose camp works.

A save has one place, on the main map, and that isn't where the character stood
when it was made. In each of 16 saves of two players it was one of the points
where the game's tables let one get up again (``fieldreviveinfo``), to the last
bit and with the direction of that point; saves made at different times had the
same one. So it is most likely the point the game puts one at when the save is
loaded. Nothing in a save was found to say where the character stood.
:data:`HILL` and :data:`CITY` are two of these points, in the two camps, and
the game itself had written both for Kliff. The second is also where one
arrives by the Abyss Nexus. The islands of the Abyss are on the same map, far
above everything else (:data:`_SKY`).

NOT KNOWN: whether the game does start one there (that is inferred), whether
it takes a changed place (nobody has tried it), and what a quest does that
wants its player elsewhere. The horse, the companions and the time stay as
they are.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from cdumm.engine import save_file as F
from cdumm.engine import save_storage as R
from cdumm.engine.mod_maker_data import Catalog
from cdumm.i18n import tr

__all__ = ["CARD", "CITY", "GO", "HILL", "QUEST", "Camp", "Spot", "put",
           "read", "why_not_go"]

#: the change that puts the character in the camp
CARD, GO = "place", "camp"
#: QuestKey of the quest that moves the camp, and MissionKey of its one step
QUEST, _STEP = 1000864, 1000493
_NAME = "Quest_Graymane_BaseCamp_Pailune"
#: the variable that is on once the camp is open
_OPEN = 1000004
_OVER = 5
#: FieldInfoKey of the main map, and CharacterKey of Kliff
_MAIN, _KLIFF = 1, 1
#: Between the highest place on the ground that one can travel to (1,045) and
#: the lowest in the Abyss (1,726).
_SKY = 1400.0
_BLOCK, _ROWS = "TransformSaveData", "_fieldSaveDataList"
_WHERE, _TURN = "_position", "_rotation"


@dataclass(frozen=True)
class Spot:
    """A camp, and the point in it where the game lets one get up."""

    #: which one, the same in every language
    name: str
    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float]


HILL = Spot("hill",
            (-10502.728515625, 610.621826171875, -4373.96630859375),
            (0.0, -0.9961947202682495, 0.0, 0.08715593814849854))
CITY = Spot("city",
            (-9862.8369140625, 657.8705444335938, 208.96420288085938),
            (0.0, 0.7504270076751709, 0.0, 0.6609532833099365))

#: why the character can't be put there, or the camp isn't known. The names are
#: ones of this module too, which are the texts themselves
#: (:func:`__getattr__`).
_WHYS = {"NONE_YET": "save.save.place_no_camp",
         "UNKNOWN": "save.save.place_camp_unknown",
         "ODD": "save.save.place_unknown",
         "NOT_OPEN": "save.save.place_camp_not_open",
         "ELSEWHERE": "save.save.place_other_map",
         "ABYSS": "save.save.place_in_abyss",
         "SCENE": "save.save.place_in_scene",
         "NOT_KLIFF": "save.save.place_not_kliff",
         "THERE": "save.save.place_there_already"}


def _say(why: str) -> str:
    return tr(_WHYS[why])


def __getattr__(name: str) -> str:
    if name not in _WHYS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return _say(name)


@dataclass(frozen=True)
class Camp:
    """What a save says of the camp."""

    spot: Spot | None = None
    #: whether the game has yet to move it there
    moves: bool = False
    #: why it isn't known, or ""
    why: str = ""


def read(body: F.Body, catalog: Catalog | None) -> Camp:
    """Where the camp is."""
    names = catalog.record_names("questinfo") if catalog is not None else {}
    if names and names.get(QUEST) != _NAME:
        return Camp(why=_say("UNKNOWN"))
    try:
        rows = body.block("QuestSaveData")
        quest = [x.int("_state") for x in rows.list("_questStateList")
                 if x.int("_questKey") == QUEST]
        step = [x.int("_state") for x in rows.list("_missionStateList")
                if x.int("_key") == _STEP]
    except (F.UnknownSave, LookupError):
        return Camp(why=_say("UNKNOWN"))
    if len(quest) > 1 or len(step) > 1:
        return Camp(why=_say("UNKNOWN"))
    if quest == [_OVER]:
        return Camp(CITY)
    if quest and step == [_OVER]:
        return Camp(CITY, moves=True)       # the game has yet to end it
    on = R.levels_on(body)
    if on is None:
        return Camp(why=_say("UNKNOWN"))
    return Camp(HILL) if _OPEN in on else Camp(why=_say("NONE_YET"))


def _row(body: F.Body) -> tuple[int, F.Obj] | None:
    """The one place of a save and the number of its block, None when that is
    kept in another way."""
    found = [(i, b) for i, b in enumerate(body.blocks)
             if b.type.name == _BLOCK]
    if len(found) != 1 or not found[0][1].has(_ROWS):
        return None
    rows = found[0][1].list(_ROWS)
    if len(rows) != 1 or not all(rows[0].has(n) for n in (_WHERE, _TURN)) \
            or len(rows[0].raw(_WHERE)) != 12 or len(rows[0].raw(_TURN)) != 16:
        return None
    return found[0][0], rows[0]


def _played(body: F.Body) -> int | None:
    return next((b.int("_lastFocusCharacterKey") for b in body.blocks
                 if b.type.name == "MercenaryClanSaveData"), None)


def why_not_go(body: F.Body, spot: Spot) -> str:
    """Why the character can't be put in the camp, or ""."""
    on = R.levels_on(body)
    if on is None:
        return _say("ODD")
    if _OPEN not in on:
        return _say("NOT_OPEN")
    if (got := _row(body)) is None:
        return _say("ODD")
    block, row = got
    if row.int("_fieldInfoKey") != _MAIN \
            or body.blocks[block].int("_lastfieldInfoKey") != _MAIN:
        return _say("ELSEWHERE")
    at = struct.unpack("<3f", row.raw(_WHERE))
    if not all(map(math.isfinite, at)):
        return _say("ODD")
    if at[1] > _SKY:
        return _say("ABYSS")
    if body.block("QuestSaveData").int("_loadingTargetStageKey"):
        return _say("SCENE")
    if (who := _played(body)) != _KLIFF:
        return _say("ODD" if who is None else "NOT_KLIFF")
    return _say("THERE") if math.dist(at, spot.position) < 5 else ""


def put(body: F.Body, spot: Spot) -> dict[tuple, tuple]:
    """Put the character there. Gives the differences that makes."""
    block, row = _row(body)
    out = {}
    for name, new in ((_WHERE, struct.pack("<3f", *spot.position)),
                      (_TURN, struct.pack("<4f", *spot.rotation))):
        at = row.type.index[name]
        if row.values[at] != new:
            out[block, _ROWS, 0, name] = row.values[at], new
            row.values[at] = new
    return out
