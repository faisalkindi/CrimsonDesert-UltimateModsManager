"""The world map of a save: on made-up ones, and on real saves with the
game's own tables (skipped without ``CDUMM_TEST_SAVES`` and
``CDUMM_GAME_DIR``; see ``test_save_editor_real``)."""
from __future__ import annotations

import struct
from collections import Counter
from dataclasses import replace

import pytest

from cdumm.engine import dlc_gate
from cdumm.engine import map_tables as M
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as W
from cdumm.engine import skill_tree as T
from cdumm.engine.mod_maker_data import BadValue
from cdumm.i18n import tr
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor

CHESTS, CAMPS, ORES, RUINS = (f"{W.POINTS}{k}" for k in (
    "chests", "camps", "ores", "ruins"))
GROUND, SKY, SEA = (f"{W.TRAVEL}{k}" for k in ("ground", "sky", "sea"))
RECORDS = "_discoveredLevelGimmickSceneObjectSaveDataList"


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    """The DLC gate says what the test wants."""
    state = {"dlc": P.OPEN_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def make(**how) -> S.OpenSave:
        at = Y.write_slot(tmp_path / "save" / "1" / "slot0",
                          save=P.save_body(**how))
        doc = S.open_save(S.Slot("Slot 0", at), P.Catalog())
        assert doc.map is None and doc.open_map() is doc.map is not None
        return doc
    return make


def body(at: S.Slot) -> F.Body:
    return F.parse(F.decode((at.folder / S.SAVE).read_bytes()))


def records(b: F.Body) -> list[tuple]:
    return [(x.int("_levelGimmickSceneObjectInfoKey"),
             x.raw("_sceneObjectUuid"), x.int("_isCompleted"))
            for x in b.block(W._FOUND).list(RECORDS)]


def known(b: F.Body) -> dict[int, tuple]:
    return {x.int("_key"): (x.int("_level"), x.int("_learnedFieldTime"),
                            x.int("_isNewMark"))
            for x in b.block(W._KNOWLEDGE).list("_list")}


def differ(a: F.Body, b: F.Body) -> set[str]:
    return {a.blocks[at[0]].type.name for at in F.differences(a, b)}


# ── the fog's lists ────────────────────────────────────────────────────


def test_a_map_is_packed_as_the_game_does():
    bits = b"\xff" * 700 + b"".join(bytes((i % 2,)) * 3 for i in range(125)
                                    ) + b"\7" * 10
    jumps, codes, lengths = W.pack(bits)
    assert W.unpack(codes, lengths) == bits
    assert list(lengths[:4]) == [255, 255, 190, 3] and len(lengths) == 129
    # the last entry is where the map ends, not where its runs do
    assert struct.unpack("<2I", jumps) == (700 + 61 * 3, len(bits))
    with pytest.raises(F.UnknownSave, match="64"):
        W.pack(b"\0" * 255 * 63)
    with pytest.raises(F.UnknownSave, match="fit together"):
        W.unpack(b"\0\1", b"\1")


# ── uncovering the map ─────────────────────────────────────────────────


@pytest.mark.parametrize("old", [False, True])
def test_the_whole_map(make, old):
    doc = make(old=old)
    was = body(doc.slot)
    assert doc.map.fog_size == (2048 if old else 3488)
    c = doc.map.choice(W.FOG)
    assert c.good and not c.why and ("older save" in c.about) == old
    doc.map.set(W.FOG, True)
    done, _backup = S.save(doc)
    assert set(done.map.fog) == {255} and len(done.map.fog) == (
        doc.map.fog_size ** 2 // 8)
    assert differ(was, body(doc.slot)) == {W._FOG}
    assert "already" in done.map.choice(W.FOG).why
    with pytest.raises(BadValue, match="already"):
        done.map.set(W.FOG, True)


def test_without_the_dlc_its_part_stays_covered(make, gate):
    gate["dlc"] = P.SHUT_DLC
    doc = make()
    c = doc.map.choice(W.FOG)
    assert c.held == ((0, "Not here."),) and not c.why
    doc.map.set(W.FOG, True)
    assert "without the DLC" in doc.changes()[0].text
    done, _backup = S.save(doc)
    bits = int.from_bytes(done.map.fog, "little")
    strip = M.SIZE ** 2 // 2 - 5
    assert ~bits & ((1 << M.SIZE ** 2) - 1) == 0x3FF << strip
    assert "All that can be" in done.map.choice(W.FOG).why


def test_what_was_uncovered_stays_so(make, gate):
    gate["dlc"] = P.SHUT_DLC
    seen = bytearray(M.SIZE ** 2 // 8)
    seen[(M.SIZE ** 2 // 2 - 5) // 8] = 0xFF        # some of the strip
    doc = make(bits=bytes(seen))
    after = int.from_bytes(doc.map.fog_after(), "little")
    mine = int.from_bytes(seen, "little")
    assert after & mine == mine


def test_a_save_without_fog_is_left_alone(make):
    for how in ({"bits": b""}, {"leave_out": "FogSaveData"},
                {"bits": P.seen(1024)}):
        c = make(**how).map.choice(W.FOG)
        assert "doesn't know the way" in c.why


def test_no_regions_no_fog_without_the_dlc(make, gate):
    doc = make()
    doc.map.book.land = None
    assert not doc.map.choice(W.FOG).why        # with the DLC it's all of it
    gate["dlc"] = P.SHUT_DLC
    doc = make()
    doc.map.book.land = None
    assert "leaves the fog alone" in doc.map.choice(W.FOG).why


# ── things on the map ──────────────────────────────────────────────────


def test_points_of_interest(make):
    doc = make()
    was = body(doc.slot)
    c = doc.map.choice(CHESTS)
    assert (c.adds, c.have, c.held, c.good) == (2, 1, (), True)
    doc.map.set(CHESTS, True)
    doc.map.set(CAMPS, True)
    done, _backup = S.save(doc)
    now = body(doc.slot)
    # at the end, without _isCompleted, and the old ones as they were
    assert records(now) == [*records(was), (P.CHEST, P.uuid(2), None),
                            (P.CHEST, P.uuid(3), None),
                            (P.WELL, P.uuid(1), None)]
    assert differ(was, now) == {W._FOUND}
    assert "nothing left" in done.map.choice(CHESTS).why


def test_what_the_game_may_not_show_is_left_out(make):
    doc = make()
    book = doc.map.book
    book.points += (P.point(P.ORE, 60, "ores", 300, apart=30, sometimes=True),
                    P.point(P.ORE, 61, "ores", 310, apart=30),
                    P.point(P.ORE, 20, "ores", 0, apart=30, sometimes=True))
    doc.map = W.MapEdits(doc._body, book, doc._edits, P.OPEN_DLC)
    c = doc.map.choice(ORES)
    # it doesn't stand in the way of the one next to it, and one that is in
    # the save is as it is
    assert (c.adds, c.have) == (3, 2)
    assert [n for n, why in c.held if "may not show" in why] == [1]


def test_the_dlcs_things_are_locked_without_it(make, gate):
    gate["dlc"] = P.SHUT_DLC
    doc = make()
    c = doc.map.choice(CHESTS)
    assert (c.adds, c.held) == (1, ((1, "Not here."),))
    assert [(p.state, p.why) for p in doc.map.places(CHESTS)] == [
        (W.HAVE, ""), (W.ADD, ""), (W.HELD, "Not here.")]
    assert doc.map.choice(SEA).why == "Not here."
    with pytest.raises(BadValue, match="Not here"):
        doc.map.set(SEA, True)
    doc.map.set(CHESTS, True)
    assert not doc.map.uses_dlc()
    S.save(doc)
    assert (P.CHEST, P.uuid(3), None) not in records(body(doc.slot))


def test_only_one_of_many_close_together(make):
    doc = make()
    states = [p.state for p in doc.map.places(ORES)]
    # at 0 (there already), 20, 40, 60 and 100, with 30 between them
    assert states == [W.HAVE, W.NEAR, W.ADD, W.NEAR, W.ADD]
    assert doc.map.choice(ORES).adds == 2


def test_locked_ones_are_counted_as_they_would_be_marked(make, gate):
    more = tuple(P.point(P.ORE, 40 + i, "ores", x, True, 30)
                 for i, x in enumerate((110, 200, 210, 300)))
    got = {}
    for dlc in (P.OPEN_DLC, P.SHUT_DLC):
        gate["dlc"] = dlc
        doc = make()
        book = doc.map.book
        # the DLC's first: that changes nothing for the base game's
        book.points = more + book.points
        doc.map = W.MapEdits(doc._body, book, doc._edits, dlc)
        c = doc.map.choice(ORES)
        got[dlc.open] = c.adds, sum(n for n, _w in c.held)
    assert got == {True: (4, 0), False: (2, 2)}


def test_the_dlcs_own_kind_without_its_files(make, gate):
    def without(doc):
        book = doc.map.book
        book.points = tuple(p for p in book.points if not p.dlc)
        return W.MapEdits(doc._body, book, doc._edits, gate["dlc"])
    gate["dlc"] = P.SHUT_DLC
    c = without(make()).choice(SEA)
    assert (c.why, c.adds, c.held) == ("Not here.", 0, ())
    gate["dlc"] = P.OPEN_DLC
    assert "couldn't read these" in without(make()).choice(SEA).why


def test_a_missing_or_unknown_list(make):
    assert "doesn't know" in make(leave_out=W._FOUND).map.choice(CHESTS).why
    types = [(n, [(f, t, 2 if f == "_sceneObjectUuid" else k, s)
                  for f, t, k, s in fields]) for n, fields in P.TYPES]
    doc = make(types=types)
    assert "doesn't know" in doc.map.choice(CHESTS).why
    assert not doc.map.choice(GROUND).why       # the rest still works
    doc = make(known={})
    for c in (GROUND, SKY, W.AREAS):
        assert "doesn't know" in doc.map.choice(c).why


# ── fast travel ────────────────────────────────────────────────────────


def test_fast_travel_points(make):
    doc = make()
    was = body(doc.slot)
    c = doc.map.choice(GROUND)
    assert (c.adds, c.have, c.good) == (1, 1, True)
    assert c.held == ((1, "needed by the quest A Long Way"),)
    assert not doc.map.choice(SKY).good and not doc.map.choice(SEA).good
    doc.map.set(GROUND, True)
    S.save(doc)
    now = body(doc.slot)
    old = known(was)
    assert known(now) == old | {P.OPEN: (1, max(t for _l, t, _n in
                                                old.values()), None)}
    # and as come across, as in a save it was opened in by playing
    assert records(now) == [*records(was), (P.NEXUS, P.uuid(5), None)]
    assert differ(was, now) == {W._KNOWLEDGE, W._FOUND}


def test_a_point_that_was_come_across_before_it_is_opened(make):
    doc = make(places=((P.NEXUS, 5),))
    was = body(doc.slot)
    doc.map.set(f"{W.ONE}{P.OPEN}", True)
    S.save(doc)
    assert P.OPEN in known(now := body(doc.slot))
    assert records(now) == records(was)


def test_a_point_opens_without_a_list_of_what_was_found(make):
    doc = make(leave_out=W._FOUND)
    doc.map.set(GROUND, True)
    S.save(doc)
    assert P.OPEN in known(body(doc.slot))


@pytest.mark.parametrize("state, free", [
    (0, False), (4, False), (5, True), (6, False)])
def test_what_a_quest_waits_for(make, state, free):
    doc = make(quests={P.QUEST: state, 7: 5})
    assert (P.HELD in doc.map._plan(GROUND).learn) == free


def test_a_quest_that_is_reset_waits_again(make):
    doc = make(quests={P.QUEST: 5, 7: 5})
    m = doc.map
    m.set(GROUND, True)
    assert m.adds(P.HELD) and P.HELD in m.learned(doc._edits)
    was = m.adds
    doc._edits["journal/restart/7", "on"] = 1
    assert was(P.HELD)                      # another one
    doc._edits[f"journal/restart/{P.QUEST}", "on"] = 1
    assert not m.adds(P.HELD) and P.HELD not in m.learned(doc._edits)
    del doc._edits[f"journal/restart/{P.QUEST}", "on"]
    assert m.adds(P.HELD)


def test_a_quest_the_player_has_not_met_is_not_named(make):
    unmet = "a quest you haven't finished needs them"
    m = make(quests={7: 5}).map
    assert m.choice(GROUND).held == ((1, unmet),) and m.for_quest(unmet)
    m = make(quests={P.QUEST: 2}).map
    m.book.holds[P.HELD] = (M.Hold("needed by the quest Again", again=8),)
    assert m.choice(GROUND).held == ((1, unmet),)
    m = make(quests={8: 5}).map
    m.book.holds[P.HELD] = (M.Hold("needed by the quest Again", again=8),)
    assert m.choice(GROUND).held == ((1, "needed by the quest Again"),)


def test_a_quest_that_comes_again_always_holds(make):
    doc = make(quests={P.QUEST: 5})
    doc.map.book.holds[P.HELD] = (M.Hold("needed"),)
    assert doc.map.choice(GROUND).held == ((1, "needed"),)
    assert make(leave_out=W._QUESTS).map.choice(GROUND).adds == 1


def test_hints_are_for_cressets_only_and_never_suggested(make):
    doc = make()
    doc.map.recommended()
    assert RUINS not in doc.map.chosen()
    doc = make()
    c = doc.map.choice(RUINS)
    assert (c.adds, c.good) == (3, False) and c.title.startswith("Hints")
    was = records(body(doc.slot))
    doc.map.set(RUINS, True)
    S.save(doc)
    assert records(body(doc.slot)) == was + [
        (P.CRESSET, P.uuid(n), None) for n in (10, 11, 12)]


SAW = {"_fogPivotPosition": 77}
#: marks of CDUMM's, of the game's, and what is open or finished
MARKS = ((P.CRESSET, 10, {}), (P.NEXUS, 5, {}), (P.CRESSET, 11, SAW),
         (P.CRESSET, 12, {}), (P.NEXUS, 6, {"_isCompleted": 1}),
         (P.NEXUS, 7, {}), (P.SEA, 9, {}), (P.WELL, 1, {}))


def test_taking_out_the_marks_cdumm_made(make):
    doc = make(marks=MARKS, steps={112: 5, 12: 2, 10: 2})
    was = body(doc.slot)
    c = doc.map.choice(W.UNMARK)
    assert (c.adds, c.good, c.why) == (3, False, "")
    doc.map.set(W.UNMARK, True)
    assert doc.changes()[0].text == "Map: 3 grey question marks removed"
    done, backup = S.save(doc)
    now = body(doc.slot)
    gone = [(P.CRESSET, P.uuid(10)), (P.NEXUS, P.uuid(5)),
            (P.SEA, P.uuid(9))]
    assert records(now) == [x for x in records(was) if x[:2] not in gone]
    assert len(records(now)) == len(records(was)) - 3
    assert differ(was, now) == {W._FOUND}
    assert "none in this save" in done.map.choice(W.UNMARK).why
    S.restore(doc.slot, backup)
    assert body(doc.slot).to_bytes() == was.to_bytes()


def test_the_marks_and_what_else_is_chosen(make, gate):
    doc = make(marks=[m for m in MARKS if m[1] != 12])
    doc.map.set(W.UNMARK, True)
    assert doc.map.choice(W.UNMARK).adds == 3
    assert "together with" in doc.map.choice(RUINS).why
    with pytest.raises(BadValue, match="together with"):
        doc.map.set(RUINS, True)
    doc.map.set(W.UNMARK, False)
    doc.map.set(RUINS, True)
    with pytest.raises(BadValue, match="Hints"):
        doc.map.set(W.UNMARK, True)
    doc.map.set(RUINS, False)
    # a nexus that opens keeps its record, and new ones can come in
    for card in (W.UNMARK, GROUND, CHESTS):
        doc.map.set(card, True)
    assert doc.map.choice(W.UNMARK).adds == 2
    doc.skills.set_level(X.THROW, 1)
    S.save(doc)
    got = {r[:2] for r in records(body(doc.slot))}
    assert {(P.NEXUS, P.uuid(5)), (P.CHEST, P.uuid(2))} <= got
    assert (P.CRESSET, P.uuid(10)) not in got
    gate["dlc"] = P.SHUT_DLC
    doc = make(marks=MARKS[-2:])
    assert doc.map.choice(W.UNMARK).why == "Not here."


def test_marks_of_points_that_are_opened_all_stay(make):
    doc = make(marks=((P.NEXUS, 5, {}),))
    one = f"{W.ONE}{P.OPEN}"
    mark = (P.NEXUS, P.uuid(5))
    doc.map.set(W.UNMARK, True)
    assert doc.map.removed() == {mark}
    doc.map.set(one, True)
    c = doc.map.choice(W.UNMARK)
    assert (c.on, c.adds) == (True, 0) and "you're opening" in c.why
    assert not doc.map.removed()
    assert [x.card for x in doc.changes()] == [one]     # not one of nothing
    doc.undo(doc.changes()[0].id)       # then there is something to do again
    assert [x.text for x in doc.changes()] == [
        "Map: 1 grey question mark removed"]
    doc.map.set(one, True)
    doc.map.set(W.UNMARK, False)        # it can be taken back
    with pytest.raises(BadValue, match="you're opening"):
        doc.map.set(W.UNMARK, True)
    doc.map.set(one, False)
    doc.map.set(W.UNMARK, True)
    doc.map.set(GROUND, True)
    S.save(doc)
    assert mark in {r[:2] for r in records(body(doc.slot))}


def test_marks_that_cant_be_told_apart_stay(make):
    # the same place twice, once with where it was seen from
    doc = make(marks=((P.CRESSET, 10, {}), (P.CRESSET, 10, SAW)))
    assert "none in this save" in doc.map.choice(W.UNMARK).why
    doc = make(marks=MARKS)
    book = doc.map.book                 # a cresset without a challenge
    book.points = tuple(replace(p, steps=()) for p in book.points)
    doc.map = W.MapEdits(doc._body, book, doc._edits, P.OPEN_DLC)
    assert doc.map.choice(W.UNMARK).adds == 2
    types = [(n, [f for f in fields if f[0] != "_fogPivotPosition"])
             for n, fields in P.TYPES]
    doc = make(types=types)
    assert "doesn't know" in doc.map.choice(W.UNMARK).why
    assert not doc.map.choice(CHESTS).why
    assert "doesn't know" in make(known={}).map.choice(W.UNMARK).why


def test_the_mark_of_a_cresset_that_is_completed_stays(make):
    """The game makes a real icon of it."""
    doc = make(marks=((P.CRESSET, 10, {}), (P.CRESSET, 11, {})))
    mark = {(P.CRESSET, P.uuid(n)) for n in (10, 11)}
    doc.map.set(W.UNMARK, True)
    assert doc.map.removed() == mark
    doc._edits[f"{N.END}210", N.ON] = 1     # as the Journal has it
    assert doc.map.removed() == {(P.CRESSET, P.uuid(11))}
    assert doc.map.choice(W.UNMARK).adds == 1
    doc._edits[f"{N.END}211", N.ON] = 1
    c = doc.map.choice(W.UNMARK)
    assert c.adds == 0 and "opening or completing" in c.why
    # and one that was completed in the save, before the game did its part
    doc = make(marks=((P.CRESSET, 10, {}), (P.CRESSET, 11, {})),
               steps={210: 5})
    assert doc.map.choice(W.UNMARK).adds == 1


# ── areas ──────────────────────────────────────────────────────────────


def test_areas(make, gate):
    doc = make()
    c = doc.map.choice(W.AREAS)
    assert (c.adds, c.good) == (3, False)
    assert c.held == ((1, "part of a challenge"),)
    doc.map.set(W.AREAS, True)
    assert doc.map.uses_dlc()
    S.save(doc)
    now = known(body(doc.slot))
    assert {k: v[0] for k, v in now.items() if k >= P.TOWN and k < 999} == {
        P.TOWN: 2, P.SHORE: 2, P.HOME: 2}
    gate["dlc"] = P.SHUT_DLC
    doc = make(known={**X.KNOWN, P.TOWN: (1, 9)})
    c = doc.map.choice(W.AREAS)             # a lower level stays as it is
    assert (c.adds, c.have) == (1, 0) and (1, "Not here.") in c.held
    assert (1, tr(W._HEARD)) in c.held          # and isn't said to be there
    doc.map.set(W.AREAS, True)
    assert not doc.map.uses_dlc()


def test_the_names_of_places_and_factions(make, gate):
    doc = make()
    was = body(doc.slot)
    c = doc.map.choice(W.LORE)
    assert (c.adds, c.have, c.good) == (3, 0, False)
    assert sum(n for n, _why in c.held) == 1 and not doc.map.places(W.LORE)
    doc.map.set(W.LORE, True)
    assert doc.changes()[0].text == "Map: 3 names of places and factions"
    assert doc.map.uses_dlc()
    done, _backup = S.save(doc)
    now = body(doc.slot)
    assert differ(was, now) == {W._KNOWLEDGE}
    assert {k: v[0] for k, v in known(now).items()
            if k not in known(was)} == {P.CLAN: 1, P.CAMP: 2, P.REEF: 2}
    c = done.map.choice(W.LORE)
    assert (c.adds, c.have) == (0, 3) and "nothing left" in c.why
    gate["dlc"] = P.SHUT_DLC
    doc = make(known={**X.KNOWN, P.CAMP: (1, 9)})
    c = doc.map.choice(W.LORE)              # a lower level stays as it is
    assert (c.adds, c.have) == (1, 0) and (1, "Not here.") in c.held
    assert (1, tr(W._HEARD)) in c.held
    doc.map.set(W.LORE, True)
    assert not doc.map.uses_dlc()
    doc.undo(doc.changes()[0].id)
    assert not doc.map.chosen()


def test_the_places_that_stay_without_a_name(make, gate):
    """Those that are held back, known too little, or that walking in
    doesn't teach enough of. A lower level is never written over."""
    def notes(doc) -> set[str]:
        assert not doc.map.choice(W.SHOPS).note
        return {doc.map.choice(c).note for c in (W.LORE, W.AREAS)}
    note, = notes(make())
    assert "2 places may still show ???" in note            # DEN, SHORE
    doc = make(known={**X.KNOWN, P.TOWN: (1, 9), P.CAMP: (1, 9)})
    note, = notes(doc)
    assert "4 places" in note
    was = body(doc.slot)
    for c in (W.LORE, W.AREAS):
        doc.map.set(c, True)
    assert notes(doc) == {note}             # it says so before and after
    done, _backup = S.save(doc)
    assert notes(done) == {note} and known(was).items() <= known(
        body(doc.slot)).items()
    c = done.map.choice(W.LORE)
    assert not c.adds and (1, tr(W._HEARD)) in c.held
    gate["dlc"] = P.SHUT_DLC
    note, = notes(make())
    assert "1 place may" in note
    doc = make(known={**X.KNOWN, P.DEN: (2, 9)})
    assert notes(doc) == {""}


def test_names_that_cant_be_read(make):
    doc = make()
    book = replace(doc.map.book, lore=())
    doc.map = W.MapEdits(doc._body, book, doc._edits, P.OPEN_DLC)
    assert "couldn't read the names" in doc.map.choice(W.LORE).why
    doc.map.recommended()
    assert W.LORE not in doc.map.chosen() and W.FOG in doc.map.chosen()


def test_a_name_the_story_checks_is_never_told(make):
    doc = make(quests={P.QUEST: 5})         # not even after the quest
    assert P.SECRET not in doc.map._plan(W.LORE).learn


# ── shops ──────────────────────────────────────────────────────────────


def test_the_question_marks_of_shops(make, gate):
    doc = make()
    was = body(doc.slot)
    c = doc.map.choice(W.SHOPS)
    assert (c.adds, c.have, c.good) == (3, 0, True)
    assert c.held == ((1, "the story checks if you know them"),)
    assert "People part" in c.about and not doc.map.places(W.SHOPS)
    doc.map.recommended()
    assert W.SHOPS in doc.map.chosen()
    doc.discard()
    doc.map.set(W.SHOPS, True)
    assert doc.changes()[0].text == \
        "Map: 3 question marks turned into shop icons"
    assert doc.map.uses_dlc()
    done, _backup = S.save(doc)
    now = body(doc.slot)
    assert differ(was, now) == {W._KNOWLEDGE}
    assert {k: (v[0], v[2]) for k, v in known(now).items()
            if k not in known(was)} == {
        k: (1, None) for k in (P.TRADER, P.STALL, P.FERRY)}
    c = done.map.choice(W.SHOPS)
    assert (c.adds, c.have) == (0, 3) and "nothing left" in c.why
    gate["dlc"] = P.SHUT_DLC
    doc = make(known={**X.KNOWN, P.STALL: (1, 9)})
    c = doc.map.choice(W.SHOPS)
    assert (c.adds, c.have) == (1, 1) and (1, "Not here.") in c.held
    doc.map.set(W.SHOPS, True)
    assert not doc.map.uses_dlc()
    doc.undo(doc.changes()[0].id)
    assert not doc.map.chosen()


def test_shops_that_cant_be_read(make):
    doc = make()
    doc.map = W.MapEdits(doc._body, replace(doc.map.book, shops=()),
                         doc._edits, P.OPEN_DLC)
    assert "couldn't read the shops" in doc.map.choice(W.SHOPS).why
    doc.map.recommended()
    assert W.SHOPS not in doc.map.chosen() and W.FOG in doc.map.chosen()


# ── with everything else ───────────────────────────────────────────────


def change_all(doc: S.OpenSave, turned: bool = False) -> None:
    def rest() -> None:
        doc.set(S.MONEY, S.MONEY, 5)
        doc.add(Y.BREAD, 7)
        doc.skills.set_level(X.SLASH, 3)
        doc.skills.set_level(X.THROW, 1)
    if turned:
        rest()
    for c in (W.AREAS, W.LORE, W.SHOPS, RUINS, SKY) if turned else (
            SKY, RUINS, W.SHOPS, W.LORE, W.AREAS):
        doc.map.set(c, True)
    doc.map.recommended()
    if not turned:
        rest()


def test_all_kinds_of_changes_in_one_save(make):
    other = make()
    change_all(other, turned=True)
    doc = make()
    was = body(doc.slot)
    before = {p.name: p.read_bytes() for p in doc.slot.folder.iterdir()}
    change_all(doc)
    built = [S._edited_body(d, d._edits, list(d._added.values()))[0]
             for d in (doc, other)]
    assert built[0] == built[1]
    assert doc.map.chosen() == [W.FOG, CHESTS, CAMPS, RUINS, GROUND, SKY,
                                W.SHOPS, W.LORE, W.AREAS]

    done, backup = S.save(doc)
    now = body(doc.slot)
    assert now.to_bytes() == built[0] and not done.changes()
    assert differ(was, now) == {"InventorySaveData", W._FOG, W._FOUND,
                                W._KNOWLEDGE}
    assert done.skills.level(X.THROW) == 1 and not done.skills.note
    assert Y.BREAD in {it.key for it in done.bag}
    got = known(now)
    assert {P.OPEN, P.SKY, P.TOWN, P.CAMP} <= got.keys() and P.HELD not in got
    assert list(got)[:len(X.KNOWN)] == list(X.KNOWN)

    # and what was saved can be changed again
    done.skills.set_level(X.THROW, 0)
    done.map.set(SEA, True)
    again, _backup = S.save(done)
    assert again.skills.level(X.THROW) == 0
    assert P.DEEP in known(body(doc.slot))
    S.restore(doc.slot, backup)
    assert {p.name: p.read_bytes() for p in doc.slot.folder.iterdir()
            } == before


def test_undo_discard_and_bring_back(make):
    doc = make()
    change_all(doc)
    texts = [c.text for c in doc.changes()]
    assert "Map: uncovered" in texts
    assert "Map: 1 added, Abyss Nexuses on the sky islands" in texts
    assert "Map: 3 areas marked as found" in texts
    was = doc.discard()
    assert not doc.changes() and not doc.map.chosen()
    doc.bring_back(was)
    assert [c.text for c in doc.changes()] == texts
    for c in doc.changes():
        if c.card.startswith(W.CARD):
            doc.undo(c.id)
    assert not doc.map.chosen() and len(doc.changes()) == 4
    doc.map.set(SKY, True)
    doc.map.set(SKY, False)
    assert len(doc.changes()) == 4


def test_the_dlc_is_looked_for_again_when_saving(make, gate):
    doc = make()
    before = body(doc.slot).to_bytes()
    doc.map.set(CHESTS, True)
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(S.SaveProblem, match="use the DLC. Not here"):
        S.save(doc)
    assert body(doc.slot).to_bytes() == before and len(doc.changes()) == 1
    doc.map.set(CHESTS, False)
    doc.map.set(CAMPS, True)
    S.save(doc)


def _put(x: F.Obj, name: str, value: bytes) -> None:
    x.values[x.type.index[name]] = value


def _last(b: F.Body, block: str, name: str) -> F.Obj:
    return b.block(block).raw(name).items[-1]


def _runs(b: F.Body, bits: bytes) -> None:
    runs = b.block(W._FOG).raw("_fogRLESaveData")
    for name, v in zip(W._RUNS, W.pack(bits)):
        _put(runs, name, v)


WRONG = {
    "a finished chest": lambda b: _put(
        _last(b, W._FOUND, RECORDS), "_isCompleted", b"\1"),
    "another place": lambda b: _put(
        _last(b, W._FOUND, RECORDS), "_sceneObjectUuid", b"\5" * 16),
    "an old place gone": lambda b: b.block(W._FOUND).raw(RECORDS
                                                         ).items.pop(0),
    "another level": lambda b: _put(
        _last(b, W._KNOWLEDGE, "_list"), "_level", b"\3\0\0\0"),
    "one area less": lambda b: b.block(W._KNOWLEDGE).raw("_list"
                                                         ).items.pop(),
    "a covered map": lambda b: _runs(b, P.seen()),
    "a quest": lambda b: _put(
        _last(b, W._QUESTS, "_questStateList"), "_state", b"\5"),
}


@pytest.mark.parametrize("wrong", WRONG)
@pytest.mark.parametrize("skills", [False, True])
def test_anything_else_in_the_new_save_throws_it_away(
        make, monkeypatch, wrong, skills):
    doc = make()
    for c in (W.FOG, CHESTS, W.AREAS):
        doc.map.set(c, True)
    if skills:
        doc.skills.set_level(X.THROW, 1)
    before, encode = body(doc.slot).to_bytes(), F.encode

    def off(like: bytes, data: bytes) -> bytes:
        b = F.parse(data)
        WRONG[wrong](b)
        assert b.to_bytes() != data
        return encode(like, b.to_bytes())
    monkeypatch.setattr(F, "encode", off)
    with pytest.raises(S.SaveProblem, match="didn't come out as asked"):
        S.save(doc)
    assert body(doc.slot).to_bytes() == before
    monkeypatch.setattr(F, "encode", encode)
    S.save(doc)


def test_every_choice_can_be_shown(make):
    doc = make()
    got = doc.map.choices()
    assert [c.id for c in got] == list(W.CHOICES)
    assert all(c.title and c.about for c in got)
    assert [c.id for c in got if c.good] == [
        W.FOG, CHESTS, CAMPS, GROUND, W.SHOPS]
    with pytest.raises(BadValue, match="no such"):
        doc.map.choice("map/points/pearls")


def test_what_is_recommended_has_no_spoilers(make):
    doc = make()
    c = doc.map.choice(W.LORE)
    assert not c.good and c.about.startswith("Spoilers:")
    assert not any("poiler" in c.about or "later in the story" in c.about
                   for c in doc.map.choices() if c.good)
    doc.map.recommended()
    got = doc.map.chosen()
    assert W.LORE not in got and W.FOG in got


def test_a_game_that_cant_be_read_has_no_map(make):
    doc = make()
    doc = S.open_save(doc.slot, None)
    assert doc.open_map() is None
    doc.set(S.MONEY, S.MONEY, 5)
    S.save(doc)


# ── real saves ─────────────────────────────────────────────────────────


def test_the_marks_on_a_real_save(slot, cat):  # noqa: F811
    """None is CDUMM's in a save it hasn't changed; those it makes can be
    taken out, and then the save has what it had."""
    old = body(slot)
    doc = S.open_save(slot, cat)
    m = doc.open_map()
    assert "none in this save" in m.choice(W.UNMARK).why
    adds = m.choice(RUINS).adds
    m.set(RUINS, True)
    marked, _backup = S.save(doc)
    c = marked.map.choice(W.UNMARK)
    assert c.adds == adds > 50
    marked.map.set(W.UNMARK, True)
    S.save(marked)
    assert body(slot).to_bytes() == old.to_bytes()


@pytest.mark.parametrize("dlc", [P.OPEN_DLC, P.SHUT_DLC],
                         ids=["with the DLC", "without it"])
def test_everything_on_a_real_save(slot, cat, gate, dlc):  # noqa: F811
    gate["dlc"] = dlc
    old = body(slot)
    doc = S.open_save(slot, cat)
    m = doc.open_map()
    assert m is not None and not m._shut
    # the game's own lists come out the same, byte for byte
    runs = old.block(W._FOG).raw("_fogRLESaveData")
    assert W.pack(m.fog) == tuple(runs.raw(n) for n in W._RUNS)
    points, learn = {}, {}
    for c in m.choices():
        if c.why:
            continue
        m.set(c.id, True)
        if c.id.startswith(W.POINTS):
            points[c.id] = c.adds
        elif c.id != W.FOG:
            learn[c.id] = c.adds
    assert learn and points
    doc.set(S.MONEY, S.MONEY, 123)
    s = doc.skills
    if not s.note and s.can_learn():    # a finished save has none left
        s.set_level(know := min(s.can_learn()), s.level(know) + 1)
    want, keys = m._wanted(doc._edits)
    if not dlc.open:
        shut = {a.know for a in m.book.areas if a.dlc} | {
            p.know for p in m.book.points if p.dlc and p.know}
        assert not any(p.dlc for p in want) and not shut & keys.keys()
    levels = s.levels()
    done, backup = S.save(doc)
    now = body(slot)
    assert differ(old, now) <= {"InventorySaveData", W._FOG, W._FOUND,
                                W._KNOWLEDGE}
    assert len(records(now)) == len(records(old)) + len(want)
    assert Counter(records(now))[(want[0].type, want[0].uuid, None)] == 1
    assert keys.items() <= {k: v[0] for k, v in known(now).items()}.items()
    assert done.skills.levels() == levels
    was_fog = int.from_bytes(m.fog, "little")
    assert int.from_bytes(done.map.fog, "little") & was_fog == was_fog
    for c in done.map.choices():        # nothing is left but what is held
        # the hints it just made are the ones that can be taken out again
        # and an area that teaches more can follow once that is known
        late = [k for k in done.map._plan(c.id).learn if any(
            h.along and not h.along <= m._known.keys()
            for h in m.book.holds.get(k, ()))] if c.id == W.AREAS else []
        assert c.adds == (points[RUINS] if c.id == W.UNMARK
                          else len(late)), c
    assert {T.BLOCK} == {W._KNOWLEDGE}
    S.restore(slot, backup)
    assert body(slot).to_bytes() == old.to_bytes()


# ── a single fast travel point ─────────────────────────────────────────


def test_a_single_travel_point(make):
    doc = make()
    one, held, had = (f"{W.ONE}{k}" for k in (P.OPEN, P.HELD, P.KNOWN))
    with pytest.raises(BadValue, match="A Long Way"):
        doc.map.set(held, True)
    with pytest.raises(BadValue, match="already"):
        doc.map.set(had, True)
    for wrong in (f"{W.ONE}123", f"{W.ONE}x", W.ONE):
        with pytest.raises(BadValue, match="no such"):
            doc.map.set(wrong, True)
    doc.map.set(one, True)
    assert doc.map.chosen() == [one] and doc.map.choice(one).adds == 1
    text = doc.changes()[0].text
    assert text.startswith("Map: Abyss Nexus") and text.endswith("opened")
    doc.undo(doc.changes()[0].id)
    assert not doc.changes() and not doc.map.chosen()
    doc.map.set(one, True)
    was = known(body(doc.slot))
    done, _backup = S.save(doc)
    assert set(known(body(doc.slot))) - set(was) == {P.OPEN}
    assert "already" in done.map.choice(one).why


def test_a_single_point_goes_with_its_kind(make):
    doc = make()
    one = f"{W.ONE}{P.OPEN}"
    doc.map.set(one, True)
    doc.map.set(GROUND, True)
    assert doc.map.chosen() == [GROUND]
    doc.map.set(one, True)          # it is in there
    assert doc.map.chosen() == [GROUND]
    doc.map.set(SKY, True)
    doc.map.set(GROUND, True)       # nor does it change anything twice
    doc.map.set(GROUND, False)      # then the single one is back
    assert doc.map.chosen() == [SKY, one]
    doc.map.set(GROUND, True)
    doc.undo(f"{GROUND}|{W.ON}")
    assert doc.map.chosen() == [SKY, one]
    doc.map.set(one, False)
    doc.map.set(GROUND, True)
    doc.map.set(GROUND, False)
    assert doc.map.chosen() == [SKY]


def test_a_single_point_of_the_dlc(make, gate):
    one = f"{W.ONE}{P.DEEP}"
    doc = make()
    assert not doc.map.uses_dlc()
    doc.map.set(one, True)
    assert doc.map.uses_dlc()
    gate["dlc"] = P.SHUT_DLC
    with pytest.raises(BadValue, match="Not here"):
        make().map.set(one, True)
