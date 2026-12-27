"""How far a save is in all there is to complete, and completing all of it.

Qt-free. The parts of the save editor do the work and say why something is
left out; this only counts, and asks them in the right order. All of it is
tried on a twin of the save (``OpenSave.twin``), so that what is shown before
the player says yes is what he gets.

THE ORDER
---------
The map comes first, because what it opens isn't added by another part then.
The main and the faction quests come before the challenges: both pay into the
same bag, and the story needs its room more. When it is too full, things in
it move to the camp's Private Storage, as many as it takes. What the player chose before
stays, and keeps its room. The Trust comes before the knowledge, because only
who isn't met yet can be marked as met for it. The skills come last, with what
is known by then.

WHAT IS NEVER PART OF IT
------------------------
What only the DLC has when it can't be used, papers that may stay with the
quest items for good, and rematches: these can be added one by one. Abyss
Cressets are only part of it when the player asks for them, because nobody has
tried that in the game and their puzzles stay unsolved there. The full-size
camp, for more room in the storage, is only offered beside it. The marks for
ore, plants and the like are no progress and crowd the map, so the player
chooses those himself.
"""
from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import reduce

from cdumm.engine import journal_tables as J
from cdumm.engine import knowledge_rule as R
from cdumm.engine import map_tables as W
from cdumm.engine import quest_edits as QE
from cdumm.engine import save_bag as B
from cdumm.engine import save_camp as C
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from cdumm.engine import save_people as P
from cdumm.engine import save_place as L
from cdumm.engine import save_supplies as U
from cdumm.engine import skill_tree as T
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.quest_edits import Preview
from cdumm.engine.quest_finish import Space
from cdumm.engine.save_editor import MONEY, OpenSave
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["AREAS", "Area", "Everything", "Ways", "commas", "listed", "look"]

STORY, FACTION, CHALLENGES, KNOWLEDGE, MET, TRUST, SKILLS, NEXUSES, MAP = \
    AREAS = ("story", "faction", "challenges", "knowledge", "people",
             "trust", "skills", "nexuses", "map")
_TITLES = {
    STORY: "save.all.area_story", FACTION: "save.all.area_faction",
    CHALLENGES: "save.all.area_challenges",
    KNOWLEDGE: "save.all.area_knowledge", MET: "save.all.area_met",
    TRUST: "save.all.area_trust", SKILLS: "save.all.area_skills",
    NEXUSES: "save.all.area_nexuses", MAP: "save.all.area_map"}
#: the choices of the map that are progress, or only show what is there
_NEXUSES = tuple(f"{M.TRAVEL}{k.id}" for k in W.TRAVEL)
_PLACES = (M.FOG, M.SHOPS, M.LORE, M.AREAS)
_MARKS = tuple(f"{M.POINTS}{k.id}" for k in W.KINDS if k.good)

# -- why something is left, for one as for many -----------------------------

_NO_ROOM = "save.all.left_no_room"
_NO_NUMBERS = "save.all.left_no_numbers"
_PLAYED = "save.all.left_played"
_STARTS = "save.all.left_starts"
_NOT_LOADED = "save.all.left_not_loaded"
_BEHIND = "save.all.left_behind"
_SKIPPED = "save.all.left_skipped"
_AGAIN = "save.all.left_again"
_STEP = "save.all.left_step"
_UNLIT = "save.all.left_unlit"
_UNTRIED = "save.all.left_untried"
_READY = "save.all.left_ready"
_TO_PLAY = {
    J.PLACE: "save.all.left_place",
    J.ANIMAL: "save.all.left_animal",
    J.OWN: "save.all.left_own",
    J.UNSURE: "save.all.left_unsure"}
#: why knowledge is left out, by what the rule about it says
_KNOWING = {
    R.UNREAD: "save.all.know_unread",
    R.HIDDEN: "save.all.know_hidden",
    R.ASKED: "save.all.know_asked",
    R.QUEST: "save.all.know_quest",
    R.WAITED: "save.all.know_waited",
    R.AHEAD: "save.all.know_ahead",
    R.COUNTED: "save.all.know_counted",
    R.PAPER: "save.all.know_paper",
    R.REMATCH: "save.all.know_rematch",
    R.OF_DLC: "save.all.know_dlc"}
_WITH_QUESTS = "save.all.know_with_quests"
_GIFT = "save.all.trust_gift"
_NOT_MET = "save.all.trust_not_met"
_NEXT = "save.all.trust_next"
#: why a Trust can't be set yet, by what the People part says of it
_TRUST = {
    P.IN_QUEST: "save.all.trust_in_quest",
    P.IN_GAME: "save.all.trust_talk",
    P.OWNED: "save.all.trust_pets"}
_LEARN = {
    "story": "save.all.learn_story",
    "research": "save.all.learn_research",
    "needs": "save.all.learn_needs",
    "dlc": "save.all.learn_dlc",
    "other": "save.all.learn_other"}


def commas(names: Iterable[str]) -> str:
    """"a, b, c"."""
    names = list(names)
    return reduce(lambda a, b: tr("save.all.list_comma", first=a, next=b),
                  names) if names else ""


def listed(names: Iterable[str]) -> str:
    """"a, b and c"."""
    *some, last = names
    return tr("save.all.list_and", first=commas(some), last=last) \
        if some else last


@dataclass(frozen=True)
class Ways:
    """What the player chose."""

    #: complete the main quests too, which skips the story
    story: bool = True
    #: complete challenges that have no sealed artifact
    plain: bool = False
    #: complete those about an Abyss Cresset
    cressets: bool = False
    #: the last point of Trust also with those who owe a gift for it
    gifts: bool = False


@dataclass(frozen=True)
class Area:
    """How far a save is in one thing."""

    id: str
    #: how many are done in the save as it is, how many more with the
    #: changes there are, how many more CDUMM can do now, and how many there
    #: are
    have: int
    chosen: int
    adds: int
    total: int
    #: how many are left after that, and why
    left: tuple[tuple[int, str], ...] = ()
    #: why nothing is known about it, or ""
    why: str = ""

    @property
    def title(self) -> str:
        return tr(_TITLES[self.id])


@dataclass(frozen=True)
class Everything:
    """What completing all that can be completed means."""

    areas: tuple[Area, ...]
    #: the changes for ``OpenSave.bring_back``
    changes: tuple
    #: why nothing can be completed in this save now, or ""
    why: str = ""
    #: how many quests and challenges are completed, and how many of them
    #: wait for room in the bag
    quests: Preview = field(default_factory=Preview)
    sealed: N.Sealed = field(default_factory=N.Sealed)
    #: how the bag gets room for all their rewards, and what moves to the
    #: Private Storage for it
    space: Space = field(default_factory=Space)
    moved: tuple[str, ...] = ()
    trust: P.AllTrust = field(default_factory=P.AllTrust)
    skills: T.Maxed = field(default_factory=lambda: T.Maxed(0))
    #: rewards that nobody gives, and how many the player hasn't come to
    lost: tuple[str, ...] = ()
    hidden: int = 0
    #: how many quests and challenges the game has yet to finish, because
    #: this save wasn't loaded since they were completed here
    waiting: int = 0
    #: whether there were changes before this that aren't saved (not the
    #: money, the camp's resources or its size alone), and how many quests
    #: and challenges are completed with those
    unsaved: bool = False
    chosen: int = 0
    #: whether it changes anything
    new: bool = False
    #: with how many people the last point of Trust could cost a gift, when
    #: that is chosen too
    owed: int = 0
    #: research that goes on and will be over
    research: tuple[str, ...] = ()
    #: the marks it puts on the map, by their kind: ("Bells", 9)
    marks: tuple[tuple[str, int], ...] = ()
    #: how many steps of The Abyss are ticked
    ticked: int = 0
    #: what else changes in the game, a sentence each
    notes: tuple[str, ...] = ()
    #: what isn't counted because the DLC is locked, a sentence or ""
    locked: str = ""
    #: what couldn't be done, a sentence each
    failed: tuple[str, ...] = ()

    @property
    def lacks(self) -> int:
        """How many more free slots the rest needs, as far as that can be
        told now."""
        return self.quests.later + self.sealed.lacks

    @property
    def more(self) -> bool:
        """Whether there is something that is only done when the player asks
        for it."""
        return not self.why and bool(
            self.owed or self.sealed.more or self.sealed.unlit)

    @property
    def rounds(self) -> bool:
        """Whether there is more to do here once the game has loaded and
        saved the save."""
        return bool(self.waiting or self.chosen or self.quests.quests
                    or self.sealed.ended or self.quests.no_room
                    or self.quests.play or self.sealed.full)


def _ended(why: str) -> str:
    """A reason with its full stop. Those of other parts can lack it."""
    return why if why.endswith((".", "\u3002", "\u0964", "\u06d4")) \
        else tr("save.all.sentence", text=why)


def _capital(why: str) -> str:
    return f"{why[:1].upper()}{why[1:]}"


def _why_left(whys: Iterable[str]) -> tuple[tuple[int, str], ...]:
    return tuple((n, why) for why, n in Counter(
        map(_ended, whys)).most_common())


# -- counting: how many are done, how many there are, and why not ----------

_Count = tuple[int, int, Callable[[], tuple[tuple[int, str], ...]]]


def _quests(doc: OpenSave, story: bool, got: Preview, ways: Ways) -> _Count:
    work = doc.journal.work
    keys = [k for k, q in work.book.quests.items() if q.story == story]
    # the game must not load a save that may log the player out, so what
    # waits for that there isn't done
    lost = set(filter(work.will_finish, keys)) if work.danger else ()
    open_ = [k for k in keys if k in lost or not work.is_done(k)]
    again = work.restarting

    def why(k: int) -> str:
        if k in lost:
            return _NOT_LOADED
        if story and not ways.story:
            return _SKIPPED
        if of := work.another(k):
            return _PLAYED if of == k else _STARTS
        if k in got.waits:
            return _NO_NUMBERS if got.no_numbers else _NO_ROOM
        if k in again:
            return _AGAIN
        return _BEHIND if k in got.past else _STEP
    return len(keys) - len(open_), len(keys), lambda: _why_left(
        tr(why(k)) for k in open_)


def _challenges(doc: OpenSave, ways: Ways) -> _Count:
    j = doc.journal
    tiles = [j.tile(k) for k in j.card_of]
    danger = j.work is not None and bool(j.work.danger)
    open_ = [t for t in tiles if (now := j.tile_state(t)) != N.DONE
             and (danger or now != N.COMING)]

    def why(t: J.Tile) -> str:
        if j.tile_state(t) == N.COMING:
            return tr(_NOT_LOADED)
        if not t.sealed and t.play:
            return tr(_TO_PLAY[t.play])
        if j.tile_state(t) == N.WAITING:
            return tr(_READY)
        # what isn't asked for waits for that first, and not for room
        if t.plain and not (ways.cressets if t.cresset else ways.plain) \
                and j.lacks_only_room(t):
            return tr(_UNLIT if t.cresset else _UNTRIED)
        said = j.why_not(f"{N.END}{t.key}")
        return tr(_NO_ROOM) if not said or j.short_why(t) == N.NO_ROOM \
            else said
    return len(tiles) - len(open_), len(tiles), lambda: _why_left(
        map(why, open_))


def _not_known(rule: R.Early, words: Mapping[str, str]) -> str:
    return tr(words[rule.about]) if rule.about in words \
        else rule.why or tr("save.all.know_by_itself")


def _knowledge(doc: OpenSave) -> _Count:
    j = doc.journal
    keys = list(dict.fromkeys(
        k for g in j.book.tops for k in j.entries_in(g) if j.in_game(k)))
    open_ = [k for k in keys if not j.is_known(k)]
    return len(keys) - len(open_), len(keys), lambda: _why_left(
        tr(_WITH_QUESTS) if j.work is not None and j.work.brings(k)
        else _not_known(j.rule(k), _KNOWING) for k in open_)


#: the same about people, where the words don't fit them
_MEETING = _KNOWING | {
    R.HIDDEN: "save.all.met_hidden",
    R.ASKED: "save.all.met_asked",
    R.QUEST: "save.all.met_quest",
    R.WAITED: "save.all.met_waited",
    R.AHEAD: "save.all.met_ahead",
    R.PAPER: "save.all.met_paper",
    R.REMATCH: "save.all.met_rematch"}


def _met(doc: OpenSave) -> _Count:
    p = doc.people
    keys = [k for k, x in p.book.people.items() if p.is_known(k)
            or p.has_entry(k) and (p.dlc.open or not x.dlc)]
    open_ = [k for k in keys if not p.is_known(k)]
    return len(keys) - len(open_), len(keys), lambda: _why_left(
        _not_known(p.rule(k), _MEETING) for k in open_)


def _why_trust(p: P.PeopleEdits, t: P.Trust) -> str:
    """Why a Trust can't be set yet."""
    kind = p.why_kind(t)
    return tr(_TRUST[kind]) if kind in _TRUST else _capital(p.short_why(t))


def _trust(doc: OpenSave) -> _Count:
    p = doc.people
    of = [t for k in p.book.people for t in map(p.trust, p.cards(k))
          if t.character.trust]
    of += [t for t in p.others() if t.character.trust]
    of = [t for t in of if p.dlc.open or not t.character.dlc
          or t.value >= P.HIGH]
    open_ = [t for t in of if t.value < P.HIGH]

    def why(t: P.Trust) -> str:
        if t.value == P.SAFE and t.given is False:
            return tr(_GIFT, safe=P.SAFE)
        key = p.person_of(t.card)
        if t.why and not t.recorded and (key is None or not p.is_known(key)):
            return tr(_NOT_MET)
        if t.why and not t.recorded and not p.is_marked(key) \
                and not p.was_known(key):
            return tr(_NEXT)                # another part adds them
        return _why_trust(p, t) if t.why else tr("save.all.trust_by_itself")
    return len(of) - len(open_), len(of), lambda: _why_left(map(why, open_))


def _dlc_why(doc: OpenSave) -> str:
    """Why what only the DLC has can't be used, or ""."""
    return next((x.dlc.why for x in (doc.journal, doc.people, doc.map)
                 if x is not None), "")


def _locked(doc: OpenSave) -> str:
    """What isn't counted because the DLC is locked, or ""."""
    j = doc.journal
    if j is None or j.dlc.open:
        return ""
    quests = len(j.work.locked) if j.work is not None else 0
    n = sum(t.dlc for g in j.book.with_dlc or () for c in g.cards
            for t in c.tiles)
    what = {"dlc": j.dlc.name, "why": j.dlc.why}
    if quests and n:
        return trn("save.all.locked_both_one" if quests == 1 else
                   "save.all.locked_both_many", n, quests=f"{quests:,}",
                   **what)
    return trn("save.all.locked_quests", quests, **what) if quests else \
        trn("save.all.locked_challenges", n, **what) if n else ""


def _skills(doc: OpenSave) -> _Count:
    s = doc.skills
    keys = list(dict.fromkeys(
        n.know for t in s.book.trees for n in t.nodes if n.kind != T.UNSEEN
        and not (n.dlc and _dlc_why(doc)
                 and s.level(n.know) < len(s.book.knows[n.know].levels))))
    open_ = [k for k in keys if s.level(k) < len(s.book.knows[k].levels)]
    return len(keys) - len(open_), len(keys), lambda: _why_left(
        tr(_LEARN[s.why_left(k).kind]) for k in open_)


def _map(doc: OpenSave, cards: Iterable[str]) -> _Count:
    of = [doc.map.choice(c) for c in cards]
    held: Counter[str] = Counter()
    # the fog is one thing, and there when nothing more can be uncovered
    total = sum(c.have + c.adds + (c.id == M.FOG and not c.adds) for c in of)
    for c in of:
        if c.adds and not c.on:
            held[tr("save.all.map_by_itself")] += c.adds
            total -= c.adds                 # it is among those held
        for n, why in c.held:
            if n and why != doc.map.dlc.why:
                held[tr("save.all.map_quest") if doc.map.for_quest(why)
                     else _capital(why)] += n
    have = sum(c.have + c.on * c.adds + (c.id == M.FOG and not c.adds)
               for c in of)
    return have, total + sum(held.values()), lambda: _why_left(held.elements())


def _count(doc: OpenSave, got: Preview, ways: Ways
           ) -> Iterator[tuple[str, _Count | str]]:
    """Every area with its count, or why there is none."""
    j, p, s, m = doc.journal, doc.people, doc.skills, doc.map
    no = tr("save.all.not_read")
    work = j and j.work
    for story, area in (True, STORY), (False, FACTION):
        yield area, no if not work else \
            work.shut or _quests(doc, story, got, ways)
    yield CHALLENGES, no if not j or j.categories is None else \
        j.quests_note or _challenges(doc, ways)
    yield KNOWLEDGE, no if not j or not j.book.entries else \
        j.knowledge_note or _knowledge(doc)
    yield MET, _met(doc) if p else no
    yield TRUST, no if not p else p.why or _trust(doc)
    yield SKILLS, _skills(doc) if s else no
    yield NEXUSES, _map(doc, _NEXUSES) if m else no
    yield MAP, _map(doc, _PLACES) if m else no


def _waiting(doc: OpenSave) -> int:
    """How much the game has yet to finish in the save as it is."""
    j = doc.journal
    if j is None:
        return 0
    return sum(j.was(j.tile(k)) == N.COMING for k in j.card_of) + (
        sum(map(j.work.will_finish, j.work.book.quests)) if j.work else 0)


def _progress(edits: tuple) -> bool:
    """Whether changes are more than the money, the camp's resources and size,
    the bag's size and the character's place. Those leave what the game has
    yet to finish as it is."""
    return any(edits[1:]) or any(
        card not in (MONEY, C.CARD, L.CARD, B.CARD)
        and not card.startswith(U.CARD)
        for card, _name in edits[0])


def _chosen(doc: OpenSave) -> int:
    """How many quests and challenges the changes complete."""
    j = doc.journal
    if j is None:
        return 0
    return sum(j.chosen(j.tile(k)).startswith(N.END) for k in j.card_of) + (
        len(j.work.finishing) if j.work else 0)


# -- doing it --------------------------------------------------------------


class _Run:
    """All of it, in a save that is there to try it."""

    def __init__(self, doc: OpenSave, ways: Ways):
        self.doc, self.ways = doc, ways
        self.failed: list[str] = []
        self.quests, self.sealed = Preview(), N.Sealed()
        self.trust, self.skills = P.AllTrust(), T.Maxed(0)
        self.lost: tuple[list[str], int] = [], 0
        self.research: list[str] = []
        self.owed = 0
        self.marks: list[tuple[str, int]] = []

    def steps(self) -> tuple[tuple[str, Callable[[], None]], ...]:
        d = self.doc
        return tuple((name, do) for name, do, there in (
            ("save.all.part_map", self._map, d.map),
            ("save.all.part_quests", self._quests,
             d.journal and d.journal.work),
            ("save.all.part_challenges", self._challenges,
             d.journal and d.journal.categories),
            ("save.all.part_trust", self._trust, d.people),
            ("save.all.part_people", self._met, d.people),
            ("save.all.part_knowledge", self._know,
             d.journal and d.journal.book.entries),
            ("save.all.part_skills", self._skills, d.skills)) if there)

    def _map(self) -> None:
        for c in (*_PLACES, *_MARKS, *_NEXUSES):
            got = self.doc.map.choice(c)
            if not got.why:
                self.doc.map.set(c, True)
                if c in _MARKS and got.adds and not got.on:
                    self.marks.append((got.title, got.adds))

    def _quests(self) -> None:
        work = self.doc.journal.work
        got = self.quests = work.preview_all(self.ways.story, True)
        self.lost = work.lost_texts(got.plan, got.quests)
        if got.quests:
            work.finish_all(got)

    def _challenges(self) -> None:
        j = self.doc.journal
        self.sealed = j.finish_sealed(more=self.ways.plain, keep=True,
                                      cressets=self.ways.cressets)
        if not j.why_not(N.CATCH_UP):
            j.set(N.CATCH_UP, True)

    def _trust(self) -> None:
        p = self.doc.people
        self.owed = p.look_ahead(P.HIGH, gifts=False, unmet=True,
                                 keep=True).full
        self.trust = p.set_all(P.HIGH, gifts=not self.ways.gifts, unmet=True,
                               keep=True)

    def _met(self) -> None:
        self.doc.people.mark_everybody()

    def _know(self) -> None:
        self.doc.journal.add_all()

    def _skills(self) -> None:
        s = self.doc.skills
        if s.why_not_max():
            return
        self.research = s.goes_on(s.research_for_max())
        self.skills = s.max_all()


def _problem(doc: OpenSave) -> str:
    """Why the save couldn't be saved with its changes, or ""."""
    return doc.journal.problem() if doc.journal is not None else ""


def _notes(doc: OpenSave, before: tuple) -> Iterator[str]:
    """What the knowledge and the people that are new since then change in
    the game."""
    was, now = before[0], doc.changes_now()[0]
    for part, say in ((doc.journal, lambda new: [
            note and tr("save.all.new_knowledge", note=note)
            for note in (doc.journal.group_note(new),)]),
                      (doc.people, lambda new: doc.people.side_effects(new))):
        if part is not None and (new := part.learned(now)
                                 - part.learned(was)):
            yield from filter(None, say(new))
    if any(card == f"{QE.FINISH}{L.QUEST}" for card, _on in now.keys() - was):
        yield tr("save.all.camp_moves")


def look(twin: OpenSave, ways: Ways,
         cancelled: Callable[[], bool] = lambda: False) -> Everything | None:
    """What completing everything means for a save. ``twin`` is one that
    nobody else uses (``OpenSave.twin``), with the changes the player has
    made so far; it has all that was added when this is done. None when it
    was ``cancelled``. It takes a few seconds: call it from a worker."""
    mine = twin.discard()
    was = dict(_count(twin, Preview(), ways))
    twin.bring_back(mine)
    now = dict(_count(twin, Preview(), ways))
    edits, chosen = twin.changes_now(), _chosen(twin)
    why = _problem(twin)
    run = _Run(twin, ways)
    for name, do in () if why else run.steps():
        if cancelled():
            return None
        before = twin.changes_now()
        try:
            do()
            not_now = _problem(twin)
        except BadValue as e:
            not_now = str(e)
        if not_now:
            # nothing that can't be saved is left behind
            logger.info("complete everything: %s left out", name)
            twin.bring_back(before)
            run.failed.append(tr("save.all.part_failed", part=tr(name),
                                 why=not_now))
    areas = []
    for area, end in _count(twin, run.quests, ways):
        if cancelled():
            return None
        a, b = was[area], now[area]
        areas.append(Area(area, 0, 0, 0, 0, why=end)
                     if isinstance(end, str) else Area(
                         area, a[0], b[0] - a[0], end[0] - b[0], end[1],
                         end[2]()))
    return Everything(
        tuple(areas), twin.changes_now(), why, run.quests, run.sealed,
        twin.journal.space() if twin.journal is not None else Space(),
        tuple(it.title for it in twin.making_room()), run.trust,
        run.skills, tuple(run.lost[0]), run.lost[1], _waiting(twin),
        _progress(edits), chosen, twin.changes_now() != edits, run.owed,
        tuple(run.research), tuple(run.marks),
        len(twin.journal.catch_up_steps()) if twin.journal is not None
        and twin.journal.is_on(N.CATCH_UP)
        and (N.CATCH_UP, N.ON) not in edits[0] else 0,
        tuple(_notes(twin, edits)), _locked(twin), tuple(run.failed))
