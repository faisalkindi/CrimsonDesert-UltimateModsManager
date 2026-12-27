"""May a piece of knowledge be put in a save before the player finds it, and
if not, why?

Qt-free, and one function: :func:`early`. The Journal asks it for every
entry and the People part for everybody, so both say the same of the same
one. The Map part has checks of its own (``map_tables``), and all it adds was
held against this on ten saves: nothing of it is QUEST, ASKED, WAITED, AHEAD
or COUNTED here, but for areas that are ASKED only because walking in teaches
more: it adds those once all of that is known. It adds what the Journal keeps
HIDDEN, because the map shows those names and draws a question mark for a shop
whose keeper isn't known, and the nexuses, which are its own.
The skills are their own too: what is known about them early is in
``skill_tree``.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from cdumm.engine import journal_tables as J
from cdumm.i18n import tr

__all__ = ["AHEAD", "ALWAYS", "ASKED", "COUNTED", "DLC", "HIDDEN", "NONE",
           "OF_DLC", "PAPER", "QUEST", "REMATCH", "STORY", "UNREAD", "WAITED",
           "Early", "early"]

#: what an answer is about, for a part with words of its own
(NONE, UNREAD, ALWAYS, HIDDEN, ASKED, QUEST, WAITED, AHEAD, COUNTED, PAPER,
 REMATCH, STORY, OF_DLC) = (
    "none", "unread", "always", "hidden", "asked", "quest", "waited", "ahead",
    "counted", "paper", "rematch", "story", "dlc")

#: the states of a step in a save
_RUNS, _FINISHED = 2, 5


@dataclass(frozen=True, slots=True)
class Early:
    """The answer for one piece of knowledge."""

    #: why it can't be added, "" when it can
    why: str = ""
    #: why it isn't added with all the others: "12 that a quest needs"
    many: str = ""
    #: what to know before it is added
    warn: str = ""
    #: only when it is asked for by itself, never with all of them
    alone: bool = False
    #: one of the names above, or ""
    about: str = ""


#: the answers, with the keys of their texts
_NONE = Early("save.people.rule_none_why", "save.people.rule_none_short",
              about=NONE)
_UNREAD = Early("save.people.rule_unread_why", "save.people.rule_unread_short",
                about=UNREAD)
_BY_KIND = {
    J.SKILL: Early("save.people.rule_skill_why",
                   "save.people.rule_skill_short"),
    J.NEXUS: Early("save.people.rule_nexus_why",
                   "save.people.rule_nexus_short"),
    J.DEFAULT: Early("save.people.rule_always_why",
                     "save.people.rule_always_short", about=ALWAYS),
    J.HIDDEN: Early("save.people.rule_hidden_why",
                    "save.people.rule_hidden_short", about=HIDDEN),
    J.ASKED: Early("save.people.rule_asked_why",
                   "save.people.rule_asked_short", about=ASKED),
}
_QUEST = Early("save.people.rule_quest_why", "save.people.rule_quest_short",
               about=QUEST)
_WAITED = Early("save.people.rule_waited_why", "save.people.rule_waited_short",
                about=WAITED)
_AHEAD = Early("save.people.rule_ahead_why", "save.people.rule_ahead_short",
               about=AHEAD)
_COUNTED = Early("save.people.rule_counted_why",
                 "save.people.rule_counted_short", about=COUNTED)
_PAPER = Early(many="save.people.rule_paper_short",
               warn="save.people.rule_paper_warn", alone=True, about=PAPER)
_REMATCH = Early(many="save.people.rule_rematch_short",
                 warn="save.people.rule_rematch_warn", alone=True,
                 about=REMATCH)
_STORY = Early(warn="save.people.rule_story_warn", about=STORY)
_FINE = Early()


def DLC(why: str) -> Early:
    """The answer for what only the DLC has while it can't be used."""
    return Early(why, tr("save.people.rule_dlc_short"), about=OF_DLC)


def _said(e: Early) -> Early:
    """An answer with its texts."""
    return replace(e, **{k: tr(key) for k in ("why", "many", "warn")
                         if (key := getattr(e, k))})


def early(book: J.JournalBook, key: int,
          step: Callable[[int], int | None] | None, dlc_why: str = "") -> Early:
    """Whether knowledge ``key`` may be added before the player finds it.

    ``step`` gives the state of a step of a quest or challenge in the save
    (None for one that isn't there); leave it out when the save's quests
    can't be read. ``dlc_why`` says why the DLC's part can't be used, or "".
    Whether it is known already is for the caller to look up.

    THE EVIDENCE (game 2.07.03, all its tables, and ten saves of two games)

    Learning gives nothing else. No record of knowledge or of a group of it
    has a reward, an item or a skill; a level has text, icons for the map and
    other knowledge it teaches (``Entry.partners``). So nothing is lost with
    the learning itself, only with what waits for it:

    * A step of a quest that waits to learn something is finished the moment
      it starts when that is known already; the saves have such steps. So
      knowing it early skips a part of the quest. QUEST stays out until every
      step that asks for it is finished. A step that runs hears of learning
      only when it happens, so nothing it waits for is added.
    * A step of a challenge can wait for several to be learned, one by one:
      ten of eighteen islands. The saves have it with a number that grew
      while the challenge was still locked, and none where it is finished, so
      nobody knows whether it looks at what was known before. With all of
      them added none would be left to learn. So what a challenge waits to
      see learned stays out until that step is finished, started or not.
    * A step that counts what is known ("know 25 of these") is of another
      kind (``_existHaveCount``), and only for that kind the saves show that
      it counts anew when it starts. While it runs its number in the save was
      always the number of those known. Nobody has seen whether it counts
      again for what was added, so nothing is added that a running one
      counts. One that starts later counts it, and may be finished sooner.
    * A mission can go by something known for when it shows its goal and what
      it calls it. Nobody has seen what it does when that is known before it
      starts, so this is ASKED too, also where knowing it only seems to show
      the goal sooner.
    * Research of the factions is offered while it isn't known and pays while
      it is done; a record in a temple is used while it isn't known; some
      notices, events and repeated missions are only there until something is
      known. Those are ASKED. So is an area where walking in teaches more
      than the area.
    * A paper lies with the quest items until its text is learned, and moves
      to the normal bag then. For PAPER the game only listens for the moment.
      Known before, the paper could stay, and there are 300 places for quest
      items. So these are added one at a time and never all together.
    * REMATCH opens the place where a boss is fought again, as knowing a
      nexus opens it. Nothing says that this could cost something, but it can
      be a boss of the story that wasn't met yet. So one at a time too.
    * Goods and drops that ask for something NOT being known are, every one,
      the book, recipe or paper that teaches it. It stops coming, and nothing
      else goes with it. Whatever asks for something being known (goods,
      recipes, dyes, furniture, a bank, a visitor) only opens.
    * STORY is asked for by hints on the screen and nothing else. It can be
      added, but it tells what hasn't happened yet.
    * Skills cost points and a nexus also has a record on the map, so those
      belong to the parts that write both.

    What the game's scripts outside its tables ask for can't be seen, and
    nobody has tried any of this in the running game."""
    e = (book.entries or {}).get(key)
    if e is None:
        return _said(_NONE)
    if not book.sorted:
        return _said(_UNREAD)
    if e.kind in _BY_KIND:
        return _said(_BY_KIND[e.kind])
    if e.dlc and dlc_why:
        return DLC(dlc_why)
    wanted, counts = book.wanted.get(key, ()), book.counts.get(key, ())
    states = [step(s) for s in wanted] if step else []
    if _RUNS in states or wanted and step is None and e.kind != J.QUEST:
        return _said(_WAITED)
    if e.kind == J.QUEST and not states:
        return _said(_QUEST)
    if any(s != _FINISHED for s in states):
        return _said(_QUEST if e.kind == J.QUEST else _AHEAD)
    if counts and (step is None or any(step(s) == _RUNS for s in counts)):
        return _said(_COUNTED)
    return _said({J.PAPER: _PAPER, J.REMATCH: _REMATCH,
                  J.STORY: _STORY}.get(e.kind, _FINE))
