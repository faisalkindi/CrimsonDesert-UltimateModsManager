"""The game's people: how its tables are read, on made-up pieces, and on the
game's own files (skipped without ``CDUMM_GAME_DIR``, a game 2.07.03 folder
that is only read)."""
from __future__ import annotations

import re
import struct
from collections import Counter

import pytest

from cdumm.engine import journal_tables as J
from cdumm.engine import people_links as L
from cdumm.engine import people_tables as T
from tests import people_synthetic as P
from tests.test_save_editor_real import cat  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor

LEGENDS = 1000322                           # what Gareth and Varke wait for


def row(a: int, b: int, n: int, blocked: int = 0, kind: int = 0) -> bytes:
    return struct.pack("<IIIBIIB", a, b, n, blocked, a, b, kind)


def test_the_list_of_friends_and_rivals():
    assert T.read_friends(b"") == []
    assert T.read_friends(row(5, 6, 0) + row(7, 8, 1, kind=1)
                          + row(9, 9, 2, blocked=1)) == [
        (5, 6, True), (7, 8, False)]


@pytest.mark.parametrize("bad", [
    row(5, 6, 0)[:-1], row(5, 6, 1), row(5, 6, 0, kind=2),
    row(5, 6, 0, blocked=2), struct.pack("<IIIBIIB", 5, 6, 0, 0, 6, 5, 0)])
def test_a_list_that_is_different_is_refused(bad):
    with pytest.raises(ValueError, match=r"\w"):
        T.read_friends(bad)


@pytest.mark.parametrize("step, how, low, high", [
    # ==, <=, >=, > and <
    (2, 0, 100, 100), (1, 0, 50, 99), (1, 2, -100, 99), (1, 3, 50, 100),
    (1, 4, 100, 100), (1, 5, -100, 49), (2**32 - 1, 0, -99, -50)])
def test_steps_of_trust(step, how, low, high):
    assert T._trust({"m0": 7, "m1": step, "m2": how}) == T.Need(
        T.TRUST, key=7, low=low, high=high)


@pytest.mark.parametrize("step, how", [(2, 4), (9, 0), (1, 1), (1, 77)])
def test_steps_that_arent_known(step, how):
    assert T._trust({"m0": 7, "m1": step, "m2": how}).kind == T.OTHER


def leaf(tag: int, **value) -> dict:
    return {"v": {"tag": 3, "value": {"v": {"tag": tag, "value": {
        "v": value}}}}}


def test_a_condition_is_read_whole():
    trust = leaf(160, m0=7, m1=2, m2=0)
    knows = leaf(36, m0=8, m1=0)

    def pair(tag, a, b):
        return {"tag": tag, "value": {"m0": a, "m1": b}}
    got = T._need(pair(1, trust, pair(1, {"tag": 2, "value": knows}, pair(
        0, leaf(70, m0=9), pair(0, leaf(72, m0=10), leaf(999)))))
    )
    a_trust = T.Need(T.TRUST, key=7, low=100, high=100)
    assert got == T.Need(T.ALL, (
        a_trust, T.Need(T.NOT, (T.Need(T.KNOWS, key=8, low=1),)),
        T.Need(T.ANY, (T.Need(T.QUEST, key=9), T.Need(T.MISSION, key=10),
                       T.Need(T.OTHER)))))
    assert sum(n.kind == T.TRUST for n in got.walk()) == 1


def test_people_with_the_same_name():
    people = {1: T.Person(1, "Ada", group="Smiths"),
              2: T.Person(2, "Ada", shop="Bakery"),
              3: T.Person(3, "Bo"), 4: T.Person(4, "Cy", group="Guards"),
              5: T.Person(5, "Cy", group="Guards")}
    assert [p.title for p in T._told_apart(people).values()] == [
        "Ada (Smiths)", "Ada (Bakery)", "Bo", "Cy (Guards 4)",
        "Cy (Guards 5)"]


def test_what_the_codex_says_at_a_level():
    p = T.Person(1, "Ada", ("First.", "Then."))
    assert [p.about(n) for n in range(5)] == [
        "First.", "First.", "Then.", "Then.", "Then."]
    assert T.Person(1, "Ada").about(1) == ""


def test_a_gift_nothing_else_gives():
    load = T._Loader.__new__(T._Loader)
    load.lists = {1: "Item(Claw,1)", 2: "Pies", 3: "Item(Pie,1)", 4: "Odds"}
    load.items = {"claw": 10, "pie": 11}
    load.drops = {"Pies": {11, 12}, "Odds": {13, 14}}
    load.sources = {10: {"Item(Claw,1)", "Item(10,1,1,1);"},
                    11: {"Item(Pie,1)", "A chest"}, 12: {"Pies", "Shop"},
                    13: {"Odds", "A chest"}, 14: {"Odds"}}
    load.sold = {12}
    assert load._in_list(1) == {10} and load._in_list(9) == set()
    # by chance too, but not what is sold or in a chest
    assert [load._only([k]) for k in (1, 2, 3, 4, 9)] == [
        True, False, False, True, False]
    assert load._only([3, 1]) and not load._only([])


def test_loading_without_a_game_or_with_an_odd_one():
    assert T.load_people(None) is None

    class Odd:
        game_dir = None
    odd = Odd()
    assert T.load_people(odd) is None
    assert T.load_people(odd) is None       # and it isn't tried again
    c = P.Catalog()
    assert T.load_people(c) is c._people_book


def test_the_ties_that_were_written_down():
    ties = L.TIES
    assert ties and all(t.a != t.b and t.words and t.a not in L.NOT_PEOPLE
                        and t.b not in L.NOT_PEOPLE for t in ties)
    assert {t.kind for t in ties} <= {
        L.FAMILY, L.SERVES, L.FRIEND, L.RIVAL, L.KNOWN, L.LOVE}
    assert max(Counter((t.a, t.b, t.kind) for t in ties).values()) == 1
    assert not any(t.dlc and t.kind == L.FAMILY for t in ties)
    assert all(t.level == 1 or t.told_by in (t.a, t.b) for t in ties)


# ── the game's own ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def real(cat):  # noqa: F811
    from cdumm.engine import dlc_gate
    book = T.load_people(cat)
    assert book is not None
    return book, dlc_gate.folder(cat.game_dir) is not None


def test_the_games_people(real):
    book, dlc = real
    people = book.people.values()
    assert len(people) > 700
    assert len({p.title for p in people}) == len(people)
    assert all(p.name and "_" not in p.name for p in people)
    assert sum(bool(p.picture) for p in people) > 550
    assert dlc or not any(p.dlc for p in people)
    assert {f for p in people for f in p.factions} <= book.factions.keys()
    # a character is one person
    assert max(Counter(c for p in people for c in p.who).values()) == 1
    assert {f.leader for f in book.factions.values()} - {0} \
        <= book.people.keys()


def test_the_games_ties(real):
    book, dlc = real
    kinds = Counter(t.kind for t in book.ties)
    assert kinds[L.FAMILY] and kinds[L.SERVES] and kinds[L.FRIEND]
    assert dlc == any(t.dlc for t in book.ties)
    # everybody that was written down is still there
    assert all(t.a in book.people and t.b in book.people for t in L.TIES)


def test_no_tie_tells_what_comes_later(real):
    """A tie that only a later text about them says asks for that level."""
    book, _dlc = real

    def first(me: int, other: int) -> int:
        words = [w for w in re.findall(r"\w+", book.people[other].name)
                 if len(w) > 3]
        return next((i for i, text in enumerate(book.people[me].tells, 1)
                     if any(w in text for w in words)), 0)
    later = {}
    for t in L.TIES:
        at = {k: n for k, n in ((t.a, first(t.a, t.b)),
                                (t.b, first(t.b, t.a))) if n}
        if at and min(at.values()) > 1:
            later[t.a, t.b] = min(at.items(), key=lambda x: x[1])
    assert len(later) >= 4
    assert not {(t.a, t.b, t.told_by, t.level) for t in L.TIES
                if (t.a, t.b) in later
                and (t.told_by, t.level) != later[t.a, t.b]}
    # and whoever says it at all, says it at that level
    assert all(first(t.told_by, t.b if t.told_by == t.a else t.a)
               <= t.level <= len(book.people[t.told_by].tells)
               for t in L.TIES if t.level > 1)


def test_the_gifts_of_the_game(real):
    """What nothing else gives is found, and what many people give isn't
    among it."""
    book, _dlc = real
    gifts = [c for c in book.characters.values() if c.gift and c.trust]
    only = [c for c in gifts if c.only]
    assert 5 < len(only) < len(gifts) / 10
    assert all(c.only for c in gifts if c.waits)
    assert all(c.gives for c in gifts if c.waits)
    many = Counter(c.gives for c in gifts if c.gives)
    assert max(many.values()) > 10
    assert not any(c.only for c in gifts if many[c.gives] > 2)
    assert sum(bool(c.gives) for c in gifts) > 100


def test_who_a_quest_waits_for(real):
    """Found from what they give and what a mission asks for, not by
    number."""
    book, _dlc = real
    waits = {c.name: c.waits for c in book.characters.values() if c.waits}
    assert waits == {"Gareth": (LEGENDS,), "Varke": (LEGENDS,)}
    assert book.quests[LEGENDS]


def test_what_the_entries_of_people_are_for(real):
    """What the rule says of most of them, and that no entry of a person
    teaches others: marking somebody adds nothing else."""
    book, dlc = real
    of = {k: book.knowledge.entries[k] for k in book.people if k > 0}
    assert book.knowledge.sorted
    assert not any(e.partners for e in of.values())
    assert {e.level for e in of.values()} == {1}
    assert all(e.dlc == book.people[k].dlc for k, e in of.items())
    if dlc:
        assert Counter(e.kind for e in of.values()) == {
            J.READ: 415, J.QUEST: 62, J.SHOP: 40, J.HIDDEN: 19,
            J.DEFAULT: 10, J.HOUSE: 10, J.ASKED: 1, J.PAPER: 1}
        assert len(of.keys() & book.knowledge.counts.keys()) == 85
        assert len(book.sellers) == 40


def test_what_the_games_shops_ask(real):
    book, dlc = real
    wares = [(c, w) for c, ws in book.wares.items() for w in ws]
    assert len({w for _c, w in wares if not w.dlc}) > 300
    assert dlc == any(w.dlc for _c, w in wares)
    for c, w in wares:
        assert any(n.kind == T.TRUST and n.key == c for n in w.need.walk())
    # some wagon parts ask for something nobody has worked out
    odd = {w for _c, w in wares if not w.dlc and any(
        n.kind == T.OTHER for n in w.need.walk())}
    assert len(odd) <= 10
