"""Who has to do with whom among the people of the game, where no table says
so.

Read by hand from the game's own texts about people (the English ones of
2.07.03) and written here as numbers with CDUMM's own words, never the game's:
a person is the number of their entry in the codex (``knowledgeinfo``), a
faction its own (``faction``). ``people_tables`` puts them together with the
friends and rivals the DLC's table lists, and leaves out every line whose
people aren't in the game any more.
"""
from __future__ import annotations

from typing import NamedTuple

__all__ = ["FAMILY", "FRIEND", "KNOWN", "LEADERS", "LEADS_LATER", "LOVE",
           "NOT_PEOPLE", "RIVAL", "SERVES", "TIES", "Tie"]

FAMILY, SERVES, FRIEND, RIVAL, KNOWN, LOVE = (
    "family", "serves", "friend", "rival", "known", "love")


class Tie(NamedTuple):
    """Two people and what they are to each other."""

    a: int
    b: int
    kind: str
    #: the key of the sentence about ``{a}`` and ``{b}``
    words: str
    #: a stands above b: a parent, an employer, a teacher
    above: bool = False
    #: the texts say so outright; else it is read between the lines
    sure: bool = True
    #: whose text says it, when it is neither's or not in the first one of
    #: theirs: only for who knows them too
    told_by: int = 0
    #: and as far as this level: the game tells more of somebody later
    level: int = 1
    #: only the DLC tells
    dlc: bool = False


def _all(kind: str, words: str, *pairs: tuple[int, int], above: bool = False,
         sure: bool = True, dlc: bool = False) -> tuple[Tie, ...]:
    return tuple(Tie(a, b, kind, words, above, sure, dlc=dlc)
                 for a, b in pairs)


_JIAN, _KLIFF, _BASTIER = 2147483646, 1, 39
_GARRED, _CLEMENS, _RODRICK = 2147483593, 2147483594, 2147483592

TIES: tuple[Tie, ...] = (
    # family
    *_all(FAMILY, "save.people.tie_mother", (2147483636, 2147483637),
          above=True),
    *_all(FAMILY, "save.people.tie_father", (2147483065, 2147483633),
          above=True),
    *_all(FAMILY, "save.people.tie_adoptive_father", (1001011, 30),
          above=True),
    *_all(FAMILY, "save.people.tie_adoptive_mother", (1000545, 1001076),
          above=True),
    *_all(FAMILY, "save.people.tie_maybe_father", (1006841, 1006842),
          above=True, sure=False),
    *_all(FAMILY, "save.people.tie_married", (2147483077, 2147483076)),
    *_all(FAMILY, "save.people.tie_maybe_married", (2147483172, 2147483170),
          sure=False),
    *_all(FAMILY, "save.people.tie_brother", (2147483108, 2147483107),
          (2147483065, 2147483632)),
    *_all(FAMILY, "save.people.tie_sister", (2147483644, 2147483054)),
    *_all(FAMILY, "save.people.tie_twin_sister", (2147483053, 2147483052)),
    *_all(FAMILY, "save.people.tie_half_brother", (1001114, 1001149),
          sure=False),
    # who teaches whom
    *_all(SERVES, "save.people.tie_raised", (2147483644, 13), above=True),
    Tie(2147483115, 4, SERVES, "save.people.tie_taught_bow", above=True,
        told_by=2147483115, level=2),
    *_all(SERVES, "save.people.tie_teaches", (2147483062, 2147483060),
          above=True),
    *_all(SERVES, "save.people.tie_taught", (2147483050, 2147483227),
          above=True),
    # who works for whom
    *_all(SERVES, "save.people.tie_assistant", (2147483404, 2147483400),
          (2147483404, 2147483399), (2147483404, 2147483398), above=True),
    *_all(SERVES, "save.people.tie_served_by", (2147483067, 2147483073),
          (2147483057, 2147483570), (1000573, 2147483616),
          (_BASTIER, 2147483206), (_BASTIER, 2147483223),
          (_BASTIER, 2147483219), (_BASTIER, 2147483213),
          (_BASTIER, 2147483212), (_BASTIER, 2147483210),
          (_BASTIER, 1000543), above=True),
    *_all(SERVES, "save.people.tie_won_over", (_BASTIER, 2147483211),
          (_BASTIER, 2147483204), above=True),
    *_all(SERVES, "save.people.tie_superior", (2147483073, 2147483639),
          above=True),
    *_all(SERVES, "save.people.tie_promoted", (1001011, 2147483046),
          above=True),
    *_all(SERVES, "save.people.tie_right_hand", (2147483046, 2147483056),
          above=True),
    *_all(SERVES, "save.people.tie_steward", (2147483643, 2147483617),
          above=True),
    *_all(SERVES, "save.people.tie_vice_captain", (2147483048, 1005067),
          (2147483230, 2147483205), above=True),
    *_all(SERVES, "save.people.tie_engineer", (2147483048, 2147483043),
          (2147483641, 2147483477), above=True),
    *_all(SERVES, "save.people.tie_captain", (2147483207, 2147483615),
          above=True),
    *_all(SERVES, "save.people.tie_officer", (10, 2147483229),
          (10, 2147483228), above=True),
    *_all(SERVES, "save.people.tie_general", (2147483645, _BASTIER),
          above=True),
    *_all(SERVES, "save.people.tie_guard", (_JIAN, 2147483055), above=True),
    *_all(SERVES, "save.people.tie_employs", (2147483635, 1001208),
          (1000018, 1001224), (1000018, 2147483438), (1000361, 2147483453),
          above=True),
    *_all(SERVES, "save.people.tie_hired", (2147483640, 1002515), above=True),
    *_all(SERVES, "save.people.tie_gave_work", (2147483640, 2147483522),
          above=True),
    *_all(SERVES, "save.people.tie_founded_office", (2147483640, 2147483563),
          above=True),
    *_all(SERVES, "save.people.tie_created", (2147483629, 2147483047),
          above=True),
    *_all(SERVES, "save.people.tie_spy", (1000018, 2147483435),
          above=True, sure=False),
    *_all(SERVES, "save.people.tie_favours", (2147483057, 1001122),
          above=True),
    *_all(SERVES, "save.people.tie_kings_service", (2147483631, 2147483567),
          above=True),
    # tied to a house, whose head this is
    *_all(SERVES, "save.people.tie_heads_house", (2147483057, 2147483526),
          (2147483635, 1001223), (2147483054, 2147483451),
          (2147483054, 2147483392), (2147483049, 1002597), above=True,
          sure=False),
    *_all(SERVES, "save.people.tie_successor", (_JIAN, _GARRED),
          (_JIAN, _CLEMENS), (_JIAN, _RODRICK), above=True, sure=False),
    # friends
    *_all(FRIEND, "save.people.tie_friend", (2147483067, 2147483057),
          (48, 1000520), (1001011, _JIAN), (2147483635, 2147483644)),
    *_all(FRIEND, "save.people.tie_comrade", (2, _KLIFF)),
    Tie(2147483098, 4, FRIEND, "save.people.tie_close", told_by=2147483098,
        level=2),
    *_all(FRIEND, "save.people.tie_partner", (2147483584, 2147483573)),
    *_all(LOVE, "save.people.tie_in_love", (1000699, 2147483498)),
    *_all(FRIEND, "save.people.tie_workshop", (2147483062, 2147483061)),
    *_all(FRIEND, "save.people.tie_works_with", (2147483059, 2147483062)),
    *_all(FRIEND, "save.people.tie_worked_with", (1000821, 1000797),
          (1000837, 1000821), (1000837, 1000797)),
    *_all(FRIEND, "save.people.tie_guards_with", (1002731, 1002732)),
    *_all(FRIEND, "save.people.tie_leads_delesyia", (2147483048, 2147483641),
          (2147483048, 2147483629), (2147483641, 2147483629)),
    *_all(FRIEND, "save.people.tie_alongside", (1000520, 1001093)),
    *_all(FRIEND, "save.people.tie_ledger", (1001996, 1001993)),
    # neither friend nor rival
    *_all(KNOWN, "save.people.tie_knows", (2147483075, 1000520),
          (2147483075, 1001093)),
    *_all(KNOWN, "save.people.tie_called_on", (1001093, 2147483053),
          (1001093, 2147483052)),
    *_all(KNOWN, "save.people.tie_looks_up", (6, _KLIFF),
          (2147483089, _KLIFF)),
    *_all(KNOWN, "save.people.tie_nursed", (1001475, _KLIFF)),
    *_all(KNOWN, "save.people.tie_debt", (2147483471, 1000520)),
    *_all(KNOWN, "save.people.tie_taken_for", (2147483398, 2147483098)),
    Tie(2147483402, _KLIFF, KNOWN, "save.people.tie_supported_by",
        told_by=2147483402, level=2),
    *_all(KNOWN, "save.people.tie_contract", (1002587, 2147483242)),
    # rivals
    *_all(RIVAL, "save.people.tie_rival", (1000573, 2147483643),
          (1001103, 1001114), (2147483210, 4)),
    *_all(RIVAL, "save.people.tie_maybe_rival", (_GARRED, _CLEMENS),
          (_CLEMENS, _RODRICK), (_GARRED, _RODRICK), sure=False),
    Tie(_BASTIER, 2147483644, RIVAL, "save.people.tie_killed",
        told_by=2147483644, level=2),
    Tie(2147483066, 2147483065, RIVAL, "save.people.tie_killed",
        told_by=2147483632),
    Tie(13, _BASTIER, RIVAL, "save.people.tie_executed", told_by=13, level=2),
    *_all(RIVAL, "save.people.tie_opposes", (2147483049, 2147483645),
          (2147483049, _BASTIER)),
    *_all(RIVAL, "save.people.tie_betrayed", (2147483211, 2147483049)),
    *_all(RIVAL, "save.people.tie_holds_in_check", (2147483223, 2147483049)),
    *_all(RIVAL, "save.people.tie_threatens", (2147483214, 2147483049)),
    *_all(RIVAL, "save.people.tie_suspects", (1001992, 1001993),
          (1001992, 1001995), (1001993, 1001995), (1001994, 1001992)),
    # the love stories, in the DLC's missions
    *_all(LOVE, "save.people.tie_can_love", (_KLIFF, 2147483441),
          (_KLIFF, 1001016), (_KLIFF, 1000779), (_KLIFF, 2147483442),
          dlc=True),
)

#: faction -> who leads it
LEADERS: dict[int, int] = {
    1000131: 2147483057, 1000002: 2147483067, 1000001: 2147483643,
    1000004: 2147483630, 1000005: 1000573, 1000026: 1001011,
    1000013: 2147483632, 1000006: 1001135, 1000007: 48,
    1000011: 2147483638, 1000009: 2147483222, 1000010: 2147483051,
    1000132: 2147483626, 1000015: 2147483045, 1000016: 30,
    1000014: 2147483224, 1000018: 2147483230, 1000028: 2147483054,
    1000029: 1000361, 1000035: 2147483635, 1000039: 1000018,
    1000143: 2147483049, 1000031: _BASTIER, 1000139: 2147483645,
    1000043: 2147483211, 1000040: 2147483223, 1000045: 2147483214,
    1000037: 2147483623, 1000042: 2147483619, 1000008: 2147483621,
    1000019: 2147483219, 1000126: 2147483050, 1000138: 2147483631,
    1000157: 2147483048, 1000158: 2147483221, 1000159: 2147483641,
    1000160: 2147483607, 1000062: 2147483047, 1000061: 2147483629,
    1000064: 2147483612, 1000055: 2147483613, 1000049: 2147483625,
    1000147: 2147483622, 1000145: 1001505, 1000050: 2147483628,
    1000052: 2147483605, 1000022: 2147483055, 1000054: 2147483055,
    1000148: 10, 1000027: 9, 1000024: 2147483238, 1000046: 2147483244,
    1000162: 2147483640, 1000081: 2147483624, 1000080: 1000700,
    1000165: 2147483618, 1000086: 2147483200, 1000059: 1001233,
    1000168: 1000959, 1000169: 2147483606, 1000060: 2147483207,
    1000065: 2147483209, 1000066: 2147483608, 1000173: 2147483220,
    1000174: 2147483610, 1000175: 2147483614, 1000012: 2147483603,
    1000099: 1006035, 1000115: 1006841, 1000036: 1000545, 1000178: 1001076,
    1000069: 2147483204,
}

#: faction -> the level of its leader's text that first says so, when it isn't
#: the first
LEADS_LATER: dict[int, int] = {1000022: 2}

#: entries among the people and bosses that aren't one person: creatures,
#: machines, the changed form of somebody listed already, and mere jobs
NOT_PEOPLE = frozenset({
    5086, 1000153, 1000154, 1000155, 1000561, 1000562, 1001079, 1001083,
    1001977, 1002605, 1004868, 1004869, 1006029, 1006034, 1006036,
    2147483064, 2147483140, 2147483201, 2147483202, 2147483208, 2147483231,
    2147483232, 2147483233, 2147483234, 2147483235, 2147483236, 2147483237,
    2147483239, 2147483240, 2147483243, 2147483247, 2147483248, 2147483249,
    2147483250, 2147483251, 2147483255, 2147483271, 2147483275, 2147483539,
    2147483596, 2147483599, 2147483600, 2147483601, 2147483602,
})
