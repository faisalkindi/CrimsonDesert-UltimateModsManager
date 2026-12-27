"""The full-size camp in a save, which is what gives the Private Storage its
1,000 slots.

Qt-free; ``save_editor`` does the rest. The size of the storage isn't kept
anywhere: the game works it out from the level of the camp (``save_storage``).
So the only way to all of it is the camp's highest level.

WHAT IT TAKES (game 2.07.03)
----------------------------
Each level is a variable of its own. In the game the last three come from
building jobs at the camp (:data:`JOBS`), one after the other. A job is only
offered while the level it gives isn't there. So with the levels put in by
CDUMM they are never offered, and what they pay is missed; with the levels
taken out again they are. The camp's look follows the same variables, so it is
the full-size one then. Saves of players who came that far have all six on.

TAKING IT BACK
--------------
Nothing in the save says who put a level there. CDUMM keeps that in a file
beside the backups, one for all saves of an account, as the game takes them
along when it saves in another slot. The game adds each new variable at the
end of the list, so a camp can only be CDUMM's when the variables that were
there before are still in front of the ones it put in. A player who built his
camp himself has others in between, as a rule. When he hasn't, on an older save
that went on without CDUMM's camp, nothing tells the two apart: a finished job
leaves no other trace. So it is only certain while the save is as CDUMM wrote it
(:func:`is_certain`). Later on the player is asked who did the jobs.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from typing import Any

from cdumm.engine import save_file as F
from cdumm.engine import save_storage as R
from cdumm.engine.mod_maker_data import Catalog
from cdumm.engine.save_items import in_a_row
from cdumm.i18n import tr

__all__ = ["CARD", "FULL", "FULL_SIZE", "JOBS", "LEVELS", "Job", "Made",
           "find", "is_certain", "made_now", "missing", "parse", "put_in",
           "take_out", "text_of", "why_not_back", "why_not_full"]

#: the change that the camp is the full-size one, or no more
CARD, FULL = "camp", "full"
#: the slots of the Private Storage then
FULL_SIZE = 1000


@dataclass(frozen=True)
class Job:
    """A building job that makes the camp bigger."""

    #: the variable it sets
    level: int
    #: the missions that have to be finished before the game offers it
    after: tuple[int, ...]
    #: what it pays: Greymane Contribution, and room for more livestock
    contribution: int
    livestock: bool = False


JOBS = (Job(1000007, (1001111,), 1000),
        Job(1000008, (1000802, 1000583), 1500, True),
        Job(1000009, (1001057,), 2000, True))
#: the levels those give
LEVELS = frozenset(j.level for j in JOBS)
#: the levels that quests give, and the mission before the last of those
_FIRST, _BEGUN = (1000004, 1000005, 1000006), 1000116
#: FactionOperationKey of those jobs, and of those that need the bigger camp:
#: the farm, the ranch, the pond, the place for insects, and one elsewhere
#: that waits for the camp's last level
_AT_WORK = frozenset((0xE490E732, 0x2F5285BC, 0x0F45329F, 0x9F009A66,
                      0x82285CEF, 0x5AE730CB, 0xA272C3DD,
                      0x59CFF019))
#: what the player can build there: the variable that says so, or the
#: HouseKey, and the level of the camp that it needs
_BUILT = {1000002: ("save.save.camp_has_farm", 1000007),
          1000003: ("save.save.camp_has_farm", 1000009),
          1000001: ("save.save.camp_has_ranch", 1000007),
          1000000: ("save.save.camp_has_ranch", 1000009),
          1000045: ("save.save.camp_has_pond", 1000007),
          1000058: ("save.save.camp_has_insects", 1000007)}
_HOUSES = {16968: ("save.save.camp_has_house", 1000007),
           16969: ("save.save.camp_has_house", 1000008)}
#: that the job elsewhere is done
_ELSEWHERE = 1000010

_BLOCK, _LIST, _ROW = ("GamePlayVariableSaveData",
                       "_gamePlayVariableElementSaveData",
                       "GamePlayVariableElementSaveData")
_KEY, _ON = "_gamePlayVariableKey", "_currentVariable"
_FINISHED = 5

_UNKNOWN = "save.save.camp_unknown"
_WHOSE = "save.save.camp_whose"
#: why nothing is known when the file beside the backups can't be read
_UNREAD = "save.save.camp_note_unread"


def __getattr__(name: str) -> str:
    """``UNREAD`` is the text of that."""
    if name != "UNREAD":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return tr(_UNREAD)


@dataclass(frozen=True)
class Made:
    """That CDUMM made a camp the full-size one."""

    #: the variables that were in the save, and the ones that were put in
    before: tuple[int, ...]
    added: tuple[int, ...]
    #: when the game had saved it. It is another moment once the game has
    #: loaded the save and saved again.
    when: int


# -- what is kept beside the backups ---------------------------------------


def parse(data: bytes) -> list[Made]:
    """What :func:`text_of` wrote. Raises ``ValueError``, ``LookupError`` or
    ``TypeError`` for anything else."""
    out = []
    for x in json.loads(data)["made"]:
        got = Made(tuple(x["before"]), tuple(x["added"]), x["when"])
        if not all(isinstance(n, int)
                   for n in (*got.before, *got.added, got.when)) \
                or not set(got.added) <= LEVELS:
            raise ValueError("not what was kept")
        out.append(got)
    return out


def text_of(made: Iterable[Made]) -> bytes:
    return json.dumps({"made": [asdict(m) for m in made]}).encode("ascii")


# -- reading ---------------------------------------------------------------


def _rows(body: F.Body) -> list[F.Obj]:
    return [x for b in body.blocks if b.type.name == _BLOCK
            for x in b.list(_LIST)]


def _keys(body: F.Body) -> tuple[int, ...]:
    return tuple(x.int(_KEY, 0) for x in _rows(body))


def _list_of(body: F.Body, block: str, field: str) -> list[F.Obj]:
    """A list that has to be there, at least by name."""
    held = body.block(block)
    if field not in held.type.index:
        raise F.UnknownSave(f"{block} has no {field}")
    return held.list(field)


def _numbers(rows: Iterable[F.Obj], field: str) -> Iterator[int]:
    for x in rows:
        if field not in x.type.index:
            raise F.UnknownSave(f"{x.type.name} has no {field}")
        yield x.int(field, 0)


def missing(body: F.Body) -> tuple[Job, ...]:
    """The jobs whose level isn't on in the save."""
    on = R.levels_on(body) or ()
    return tuple(j for j in JOBS if j.level not in on)


def _why_busy(body: F.Body) -> str:
    """Why the camp is to be left alone for now, or ""."""
    if _AT_WORK & set(_numbers(_list_of(
            body, "FactionSaveData", "_factionNodeElementSaveDataList"),
            "_operationKey")):
        return tr("save.save.camp_job_running")
    if _list_of(body, "FactionSaveData", "_factionStoredOperationRewardList"):
        return tr("save.save.camp_reward_waits")
    return ""


def why_not_full(body: F.Body, catalog: Catalog | None) -> str:
    """Why the camp can't be made the full-size one, or "". The save has a
    Private Storage that isn't at its biggest."""
    on = R.levels_on(body)
    if on is None or len([b for b in body.blocks
                          if b.type.name == _BLOCK]) > 1:
        return tr(_UNKNOWN)
    if not set(_FIRST) <= on:
        return tr("save.save.camp_expand_first")
    if R.table_size(catalog, JOBS[-1].level) != FULL_SIZE \
            or set(_keys(body)) & {j.level for j in missing(body)}:
        return tr(_UNKNOWN)                 # another size, or a level is off
    try:
        done = {x.int("_key") for x in _list_of(
            body, "QuestSaveData", "_missionStateList")
            if x.int("_state") == _FINISHED}
        if not {_BEGUN, *(m for j in missing(body) for m in j.after)} <= done:
            return tr("save.save.camp_jobs_not_offered")
        return _why_busy(body)
    except (F.UnknownSave, LookupError):
        return tr(_UNKNOWN)


def _is(body: F.Body, m: Made) -> bool:
    n = len(m.before)
    return _keys(body)[:n + len(m.added)] == m.before + m.added \
        and set(m.added) <= (R.levels_on(body) or set())


def made_now(body: F.Body, when: int) -> Made:
    """What :func:`put_in` is about to do to this save."""
    return Made(_keys(body), tuple(j.level for j in missing(body)), when)


def find(body: F.Body, made: Iterable[Made], when: int
         ) -> tuple[Made | None, str]:
    """Which of these the save has, and why that can't be told, or "". The
    same may have been done in other slots: one that was done when this save
    was as old as it is now (``when``) goes first."""
    made = [m for m in made
            if set(m.added) <= (R.levels_on(body) or set())]
    got = max((m for m in made if _is(body, m)),
              key=lambda m: m.when == when, default=None)
    return got, tr(_WHOSE) if made and got is None else ""


def is_certain(m: Made, when: int) -> bool:
    """Whether the save is still the one that CDUMM wrote, so nobody else can
    have built this camp."""
    return m.when == when


def why_not_back(body: F.Body, m: Made) -> str:
    """Why the camp has to stay as big as it is, or "". What is in the
    storage is asked by ``save_editor``."""
    on = R.levels_on(body, {*_BUILT, _ELSEWHERE}) or set()
    if _ELSEWHERE in on:
        return tr("save.save.camp_job_needs_full")
    try:
        houses = set(_numbers(_list_of(
            body, "ContentsMiscSaveData", "_playerHouseList"), "_houseKey"))
        built = list(dict.fromkeys(
            name for of, there in ((_BUILT, on), (_HOUSES, houses))
            for k, (name, level) in of.items()
            if k in there and level in m.added))
        if not built:
            return _why_busy(body)
    except (F.UnknownSave, LookupError):
        return tr(_UNKNOWN)
    *some, last = map(tr, built)
    return tr("save.save.camp_built_needs_bigger", names=tr(
        "save.save.list_last", names=in_a_row(some), last=last)
        if some else last)


# -- writing ---------------------------------------------------------------


def _held(body: F.Body) -> tuple[tuple[int, str], F.Obj]:
    got = [((i, _LIST), b) for i, b in enumerate(body.blocks)
           if b.type.name == _BLOCK]
    if len(got) != 1 or got[0][1].raw(_LIST) is None:
        raise F.UnknownSave("the camp isn't stored as it is known")
    return got[0]


def put_in(body: F.Body, jobs: Iterable[Job]) -> dict[tuple, Any]:
    """Put the levels of these in, last in the list as the game does. Gives
    the differences there must be."""
    path, block = _held(body)
    t = next((t for t in body.types if t.name == _ROW), None)
    if t is None:
        raise F.UnknownSave("the camp isn't stored as it is known")
    rows, out = block.raw(_LIST).items, {}
    for j in jobs:
        x = F.Obj(t, [None] * len(t.fields))
        for name, value in ((_KEY, j.level), (_ON, 1)):
            x.values[t.index[name]] = x.bytes_for(name, value)
        out[(*path, len(rows), F.NEW)] = None, x
        rows.append(x)
    return out


def take_out(body: F.Body, m: Made) -> dict[tuple, Any]:
    """Take out what CDUMM put in, and nothing else."""
    if not _is(body, m):
        raise F.UnknownSave("the camp isn't the one that was made")
    path, block = _held(body)
    rows, n = block.raw(_LIST).items, len(m.before)
    out = {(*path, i, F.GONE): (rows[i], None)
           for i in range(n, n + len(m.added))}
    del rows[n:n + len(m.added)]
    return out
