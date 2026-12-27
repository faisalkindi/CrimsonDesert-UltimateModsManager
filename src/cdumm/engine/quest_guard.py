"""Which quests can't be completed or started anew here, because the game
would want to change to another character while it loads the save.

Qt-free. ``quest_work`` reads the :class:`Flow` with the rest of what quests
consist of, and ``quest_edits`` asks :func:`sent_away` before it lets
anything be written.

WHY
---
One player completed all main and faction quests of an early save at once and
loaded it in game 2.07.03. Steam gave him achievements, and then the game
logged him out with error 1589643356 (``eErrNoForbiddenMercenary``).

Read in the program: that error comes when a character is called that may not
come. While a save is loaded only one thing calls one like that: the game
changes to another character than the one last played. It does so when a scene
that runs wants somebody else, or forbids the one who is played, and with
Kliff it can't fail. Two simulations of that save, written apart from each
other, both end with such a scene, in one of the four main quests below. It
is LIKELY that this was it. With these quests left out, he completed
all others at once and the save loaded, which fits. It isn't proven.

WHAT IS DONE ABOUT IT
---------------------
Whether such a scene is closed again in time hangs on conditions that can't
all be worked out here. So that isn't tried: a change is refused when such a
scene could *start* at all. Every condition on the way is taken as met. In
the tables of 2.07.03 20 of 54,830 scenes are like that, all in four main
quests. Without one of them running nobody but Kliff is wanted, whatever else
the game does.
"""
from __future__ import annotations

import struct
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field

__all__ = ["KLIFF", "Flow", "Leads", "Rule", "Starts", "blocked",
           "read_flow", "sent_away"]

#: the character the game can always change to: he is the player's own
KLIFF = 1
_ENDED, _DONE = 4, 5
#: kinds of result: it finishes another step or goal, it starts a quest
_FINISHES, _BEGINS = 2, 7


@dataclass(frozen=True, slots=True)
class Rule:
    """A scene that not everybody can be played in."""

    #: the quest it belongs to
    quest: int
    #: who can be played in it, the one the game changes to first; empty
    #: when it doesn't say
    players: tuple[int, ...] = ()
    bans: tuple[int, ...] = ()
    #: the game goes by its ``players`` as long as it runs
    leads: bool = False

    def sends_away(self, played: int) -> bool:
        """Whether the game could want another one than Kliff for it."""
        return KLIFF in self.bans \
            or bool(self.players) and (
                KLIFF not in self.players
                or self.leads and played not in self.players
                and self.players[0] != KLIFF)


@dataclass(frozen=True, slots=True)
class Starts:
    """What starts together: scenes, and steps or goals."""

    scenes: tuple[int, ...] = ()
    steps: tuple[int, ...] = ()


_NOTHING = Starts()


@dataclass(frozen=True, slots=True)
class Leads:
    """What a step or a goal leads to."""

    quest: int = 0
    #: the step it is a goal of, or 0
    step: int = 0
    #: the goals that must be done for it
    goals: tuple[int, ...] = ()
    begins: Starts = _NOTHING
    ends: Starts = _NOTHING
    #: other steps it finishes, and quests it starts
    finishes: tuple[int, ...] = ()
    quests: tuple[int, ...] = ()


@dataclass
class Flow:
    """What starts what in the whole game, also what no player sees."""

    rules: dict[int, Rule] = field(default_factory=dict)
    #: a quest -> its scenes with a rule
    of: dict[int, tuple[int, ...]] = field(default_factory=dict)
    #: a scene -> those with a rule that start with it
    scenes: dict[int, tuple[int, ...]] = field(default_factory=dict)
    steps: dict[int, Leads] = field(default_factory=dict)
    #: a step -> all of its goals, and a quest -> all of its steps
    goals_of: dict[int, tuple[int, ...]] = field(default_factory=dict)
    all_of: dict[int, tuple[int, ...]] = field(default_factory=dict)
    #: a quest -> the steps that must be done
    needs: dict[int, tuple[int, ...]] = field(default_factory=dict)
    #: a quest -> what it starts with, and the quests after it
    first: dict[int, Starts] = field(default_factory=dict)
    after: dict[int, tuple[int, ...]] = field(default_factory=dict)


def sent_away(flow: Flow, quests: Mapping[int, int | None],
              steps: Mapping[int, int | None],
              scenes: Mapping[int, int | None], finish: Iterable[int],
              restart: Iterable[int] = (), played: int = KLIFF,
              undone: Collection[int] = (), tiles: Iterable[int] = ()
              ) -> dict[int, int]:
    """The scenes for which the game may want somebody else than Kliff when
    it loads a save in which the quests ``finish`` are completed and
    ``restart`` start anew -> the one of these it comes from. The states are
    those of the save without the rows of the quests that start anew;
    ``undone`` are steps that are finished there and that the game hasn't
    seen yet, and ``tiles`` are challenges, which are steps too, that the
    game finishes then."""
    found: dict[int, int] = {}
    seen: set[tuple[str, int]] = set()
    todo: list[tuple[str, int]] = []

    def go(what: str, keys: Iterable[int]) -> None:
        for k in keys:
            if (what, k) not in seen:
                seen.add((what, k))
                todo.append((what, k))

    def start(of: Starts) -> None:
        go("scene", of.scenes)
        go("step", of.steps)

    def is_done(step: int) -> bool:
        return ("done", step) in seen or steps.get(step) == _DONE

    def run(cause: int) -> None:
        while todo:
            what, key = todo.pop()
            if what == "scene":
                # one that is over isn't started again, but where it only
                # ended, the game still starts those that belong to it
                if scenes.get(key) != _DONE:
                    for k in flow.scenes.get(key, ()):
                        if scenes.get(k) not in (_ENDED, _DONE) \
                                and flow.rules[k].sends_away(played):
                            found.setdefault(k, cause)
            elif what == "quest":
                if quests.get(key) == _DONE:
                    go("quest over", (key,))
                else:
                    start(flow.first.get(key, _NOTHING))
            elif what == "quest over":
                go("quest", flow.after.get(key, ()))
            elif (x := flow.steps.get(key)) is None:
                continue
            elif what == "step":
                # one that is done is finished again, and starts all the same
                start(x.begins)
                if is_done(key):
                    go("end", (key,))
            elif what == "end":
                start(x.ends)
            else:
                go("end", (key,))
                go("done", (k for k in x.finishes if steps.get(k) != _DONE))
                go("quest", x.quests)
                if x.step in flow.steps:
                    if all(map(is_done, flow.steps[x.step].goals)):
                        go("done", (x.step,))
                elif x.quest and all(map(
                        is_done, flow.needs.get(x.quest, ()))):
                    go("quest over", (x.quest,))

    finish = list(finish)
    for q in finish:
        # what runs already, though the quest ends now
        found |= {k: q for k in flow.of.get(q, ())
                  if scenes.get(k) not in (None, 0, _ENDED, _DONE)
                  and flow.rules[k].sends_away(played)}
        for s in flow.all_of.get(q, ()):
            goals = flow.goals_of.get(s, ())
            if steps.get(s) != _DONE or s in undone or any(
                    steps.get(g) != _DONE for g in flow.steps[s].goals):
                go("done", (s, *(g for g in goals
                                 if steps.get(g) != _DONE or g in undone)))
        go("quest over", (q,))
        run(q)
    for t in tiles:
        go("done", (t, *(s for s in flow.goals_of.get(t, ())
                         if steps.get(s) != _DONE)))
        run(t)
    for q in restart:
        go("quest", (q,))
        run(q)
    return found


def blocked(keys: Iterable[int],
            look: Callable[[list[int]], dict[int, int]]
            ) -> dict[int, dict[int, int]]:
    """Those of the quests ``keys`` that can't be completed even alone ->
    what ``look`` says of them, which is :func:`sent_away` for some at once.
    More of them never start less, so where many start nothing none does."""
    out: dict[int, dict[int, int]] = {}
    todo = [list(keys)]
    while todo:
        some = todo.pop()
        if some and (got := look(some)):
            if len(some) == 1:
                out[some[0]] = got
            else:
                half = len(some) // 2
                todo += some[:half], some[half:]
    return out


# ── reading ────────────────────────────────────────────────────────────


def _u32(v: bytes | str, at: int = 0) -> int:
    return struct.unpack_from(
        "<I", v if isinstance(v, bytes) else bytes.fromhex(v), at)[0]


def _byte(v: bytes | str, at: int) -> int:
    return (v if isinstance(v, bytes) else bytes.fromhex(v))[at]


def _of(v: dict) -> dict | None:
    """The value of a field that can be left out."""
    return v["value"] if v["flag"] else None


def read_flow(quests: Mapping[int, dict], missions: Mapping[int, dict],
              scenes: Mapping[int, dict]) -> Flow:
    """What the records say. Raises what a record that is stored in another
    way raises."""
    who: dict[int, tuple[tuple[int, ...], tuple[int, ...]]] = {}
    family: dict[int, set[int]] = defaultdict(set)
    for k, r in scenes.items():
        if c := _of(r["_characterDesc"]):
            who[k] = tuple(c["m1"]), tuple(c["m2"])
        if h := _of(r["_hierarchyDesc"]):
            for x in (h["v"].get("m0") or 0, *(h["v"].get("m2") or ())):
                if x in scenes:
                    family[k].add(x)
                    family[x].add(k)
    rules: dict[int, Rule] = {}
    for k, r in scenes.items():
        players, bans = who.get(k, ((), ()))
        shown = _of(r["_sequencerStage"])
        # the ones the game calls the story now: they have a section
        leads = r["_stageDataType"] == 0 and bool(shown and shown["m0"])
        quest = r["_parentQuest"]
        if leads and not players:
            h = _of(r["_hierarchyDesc"])
            players = who.get(h["v"].get("m0") if h else 0, ((), ()))[0] \
                or tuple(quests[quest]["_startPlayerList"]
                         if quest in quests else ())
        rule = Rule(quest, players, bans, leads)
        if bans or players and players != (KLIFF,):
            rules[k] = rule
    flow = Flow(rules)
    # scenes that belong together start together
    for k in list(rules):
        near, todo = {k}, [k]
        while todo:
            more = family[todo.pop()] - near
            near |= more
            todo += more
        for x in near:
            flow.scenes[x] = (*flow.scenes.get(x, ()), k)
        flow.of[rules[k].quest] = (*flow.of.get(rules[k].quest, ()), k)

    def starts(r: dict, begins: bool) -> Starts:
        return Starts(
            tuple(s for b in r["_executeStageList"]
                  if bool(_byte(b, 23)) == begins
                  and (s := _u32(b)) in flow.scenes),
            tuple(_u32(b) for b in r["_branchMissionList"]
                  if bool(_byte(b, 18)) == begins))
    for k, r in missions.items():
        goals = tuple(g for g in r["_subMissionList"] if g in missions)
        results = [x["m0"] for x in r["_resultDataList"]]
        flow.goals_of[k] = goals
        flow.steps[k] = Leads(
            r["_parentQuest"], r["_parentMissionInfo"],
            tuple(g for g in goals if not missions[g]["_optional"]),
            starts(r, True), starts(r, False),
            tuple(x["m8"] for x in results if x["m0"] == _FINISHES),
            tuple(x["m10"] for x in results if x["m0"] == _BEGINS))
    for k, r in quests.items():
        tops = tuple(m for m in r["_missionList"] if m in missions)
        flow.all_of[k] = tops
        flow.needs[k] = tuple(
            m for m in tops if not missions[m]["_optional"])
        flow.first[k] = Starts((r["_startStage"],)) if r["_startStage"] \
            else Starts(steps=(r["_startMission"],)) if r["_startMission"] \
            else Starts(tuple(r["_stageList"]))
        flow.after[k] = tuple(_u32(b) for b in r["_branchDataList"]
                              if not _byte(b, 18))
    return flow
