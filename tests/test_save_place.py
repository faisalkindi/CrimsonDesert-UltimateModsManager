"""Where the camp is, and putting the character there: what a save says of it,
when it isn't offered, what is written, and that it all comes back. On made-up
saves, on their page (offscreen), and on real ones with the game's own tables
(skipped without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see
``test_save_editor_real``).
"""
from __future__ import annotations

import math
import os
import struct

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdumm.engine import save_editor as S
from cdumm.engine import save_everything as E
from cdumm.engine import save_file as F
from cdumm.engine import save_place as L
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_save_camp import in_the_game, ready
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_finish import finish, restart, written
from tests.test_save_journal import body, make  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor

#: the place the made-up save has for the character, and how he looks
HERE, LOOKS = (-10349.4, 535.5, -3919.7), (0.0, 0.6, 0.0, 0.8)
#: the last step of the made-up camp quest
LAST = 523

_FIELDS = {"QuestSaveData": [("_loadingTargetStageKey", "StageKey", 0, 4)]}


def with_places(types: list) -> list:
    """The types with those that say where the character is."""
    return [(n, [*f, *_FIELDS.get(n, ())]) for n, f in types] + [
        ("TransformSaveData", [
            ("_lastfieldInfoKey", "FieldInfoKey", 0, 4),
            ("_fieldSaveDataList", Y.OBJ, 6, 0)]),
        ("FieldSaveInfoData", [
            ("_fieldInfoKey", "FieldInfoKey", 0, 4),
            ("_fieldTimeRaw", "uint64", 0, 8),
            ("_position", "float3", 0, 12),
            ("_rotation", "quaternion", 0, 16)]),
        ("MercenaryClanSaveData", [
            ("_lastFocusCharacterKey", "CharacterKey", 0, 4)])]


def floats(*v: float) -> int:
    return int.from_bytes(struct.pack(f"<{len(v)}f", *v), "little")


def place(at=HERE, field=1, last=1, rows=1, **more) -> tuple[str, dict]:
    row = {"_fieldInfoKey": field, "_fieldTimeRaw": 777,
           "_position": floats(*at), "_rotation": floats(*LOOKS), **more}
    return "TransformSaveData", {
        "_lastfieldInfoKey": last, "_fieldSaveDataList": [
            ("FieldSaveInfoData", {k: v for k, v in row.items()
                                   if v is not None})] * rows}


def stands(at=None, who=1, **how) -> dict:
    """A save with a camp, and a character somewhere."""
    got = ready(**how)
    got["more"] = (*got["more"], at or place(), (
        "MercenaryClanSaveData", {"_lastFocusCharacterKey": who}))
    got.setdefault("types", with_places(Q.TYPES))
    return got


@pytest.fixture(autouse=True)
def the_quest(request, monkeypatch):
    """The made-up quest "A New Camp" is the one that moves the camp."""
    if "cat" in request.fixturenames:
        return
    names = Y.FakeCatalog.record_names
    monkeypatch.setattr(L, "QUEST", Q.CAMP)
    monkeypatch.setattr(L, "_STEP", LAST)
    monkeypatch.setattr(
        Y.FakeCatalog, "record_names", lambda c, stem, dlc=False:
        {Q.CAMP: L._NAME} if stem == "questinfo" else names(c, stem, dlc))


def quests(state) -> dict:
    return {Q.AMBUSH: 5, **({Q.CAMP: state} if state else {})}


def spot_of(b: F.Body) -> tuple[tuple, tuple, int]:
    (x,) = b.block("TransformSaveData").list("_fieldSaveDataList")
    return (struct.unpack("<3f", x.raw("_position")),
            struct.unpack("<4f", x.raw("_rotation")), x.int("_fieldTimeRaw"))


# ── where it is ────────────────────────────────────────────────────────


@pytest.mark.parametrize(("state", "spot"), [
    (None, L.HILL), (2, L.HILL), (5, L.CITY)])
def test_where_the_camp_is(make, state, spot):  # noqa: F811
    doc = make(**stands(quests=quests(state)))
    assert doc.camp_place == L.Camp(spot)


def test_the_game_has_yet_to_move_it(make):  # noqa: F811
    doc = make(**stands())
    doc.journal.set(finish(Q.CAMP), True)
    assert doc.camp_place == L.Camp(L.CITY, moves=True) and doc.moves_camp
    done, _backup = S.save(doc)
    # it still waits for the game, but no change does that any more
    assert done.camp_place == L.Camp(L.CITY, moves=True)
    assert not done.moves_camp

    def ends(b: F.Body) -> None:
        for x in b.block("QuestSaveData").list("_questStateList"):
            if x.int("_questKey") == Q.CAMP:
                x.values[x.type.index["_state"]] = b"\5"
    assert in_the_game(done, ends).camp_place == L.Camp(L.CITY)


def test_none_yet_or_not_known(make, monkeypatch):  # noqa: F811
    doc = make(**stands(levels=()))
    assert doc.camp_place == L.Camp(why=L.NONE_YET)
    with pytest.raises(S.SaveProblem, match="no camp yet"):
        doc.go_to_camp(True)
    # without the variables nobody knows
    assert make().camp_place.spot is None
    # another quest has that number in this game
    monkeypatch.setattr(L, "_NAME", "Quest_Else")
    c = Q.Catalog()
    monkeypatch.setattr(c, "record_names", lambda *_a: {Q.CAMP: "Quest_X"})
    assert L.read(body(doc), c).why == L.UNKNOWN
    # without the game's files the number is taken as it is
    assert L.read(body(make(**stands())), None).spot is L.HILL


# ── going there ────────────────────────────────────────────────────────


@pytest.mark.parametrize(("state", "spot", "text"), [
    (2, L.HILL, "Your character: moved to your camp at Howling Hill"),
    (5, L.CITY,
     "Your character: moved to your camp in the City of Pailune")])
def test_only_the_place_is_written(make, state, spot, text):  # noqa: F811
    doc = make(**stands(quests=quests(state)))
    was = body(doc)
    assert not doc.goes_to_camp and not doc.why_not_go()
    assert not doc.changes()
    doc.go_to_camp(True)
    assert [(c.text, c.card) for c in doc.changes()] == [(text, L.CARD)]
    done, backup = S.save(doc)
    assert spot_of(done._body) == (spot.position, spot.rotation, 777)
    assert {p[1:] for p in F.differences(was, done._body)} == {
        ("_fieldSaveDataList", 0, "_position"),
        ("_fieldSaveDataList", 0, "_rotation")}
    assert done.why_not_go() == L.THERE
    S.restore(done.slot, backup)
    assert body(done).to_bytes() == was.to_bytes()


def test_it_is_taken_back_like_any_change(make):  # noqa: F811
    doc = make(**stands())
    was = written(doc).to_bytes()
    for back in (lambda: doc.undo(doc.changes()[0].id),
                 lambda: doc.go_to_camp(False), doc.discard):
        doc.go_to_camp(True)
        kept = doc.changes_now()
        assert doc.twin().changes_now() == kept
        assert written(doc).to_bytes() != was
        back()
        assert not doc.changes() and written(doc).to_bytes() == was
    doc.bring_back(kept)
    assert doc.goes_to_camp


def test_it_goes_where_the_camp_will_be(make):  # noqa: F811
    """The quest and the place in one save, and the quest taken back."""
    doc = make(**stands())
    doc.go_to_camp(True)
    doc.journal.set(finish(Q.CAMP), True)
    assert "City of Pailune" in doc.changes()[0].text
    assert spot_of(written(doc))[0] == L.CITY.position
    doc.journal.set(finish(Q.CAMP), False)
    assert "Howling Hill" in doc.changes()[0].text
    doc.journal.set(finish(Q.CAMP), True)
    done, _backup = S.save(doc)
    assert spot_of(done._body)[0] == L.CITY.position


def test_not_while_it_is_unclear(make):  # noqa: F811
    """The quest that moves the camp is to start anew."""
    doc = make(**stands(quests=quests(5)))
    doc.go_to_camp(True)
    doc._edits[restart(Q.CAMP), "on"] = 1
    assert doc.camp_place.why == L.UNKNOWN
    assert not any(c.card == L.CARD for c in doc.changes())
    assert not doc.goes_to_camp
    assert "isn't moved any more" in doc.went() and not doc.went()


def test_it_says_why_he_isnt_moved_any_more(make):  # noqa: F811
    """He is at Howling Hill already, and the camp stays there after all."""
    doc = make(**stands(at=place(L.HILL.position)))
    doc.journal.set(finish(Q.CAMP), True)
    doc.go_to_camp(True)
    doc.journal.set(finish(Q.CAMP), False)
    assert doc.settle() == 1 and not doc.goes_to_camp
    said = doc.went()
    assert L.THERE in said and "can't tell" not in said and not doc.went()


@pytest.mark.parametrize(("how", "why"), [
    ({"at": place(field=100)}, L.ELSEWHERE),
    ({"at": place(last=200)}, L.ELSEWHERE),
    ({"at": place((100.0, 1726.0, 5.0))}, L.ABYSS),
    ({"at": place((100.0, math.nan, 5.0))}, L.ODD),
    ({"at": place(rows=2)}, L.ODD), ({"at": place(rows=0)}, L.ODD),
    ({"at": place(_rotation=None)}, L.ODD),
    ({"at": place(L.HILL.position)}, L.THERE),
    ({"who": 4}, L.NOT_KLIFF),
    ({"levels": (), "quests": quests(5)}, L.NOT_OPEN)])
def test_when_it_isnt_offered(make, how, why):  # noqa: F811
    doc = make(**stands(**how))
    assert doc.why_not_go() == why
    with pytest.raises(S.SaveProblem):
        doc.go_to_camp(True)
    assert not doc.changes()


def test_not_in_a_scene_nor_without_the_blocks(make):  # noqa: F811
    doc = make(**stands())
    x = doc._body.block("QuestSaveData")
    x.values[x.type.index["_loadingTargetStageKey"]] = b"\1\0\0\0"
    assert doc.why_not_go() == L.SCENE
    assert make(**ready()).why_not_go() == L.ODD


def test_it_is_no_progress(make):  # noqa: F811
    doc = make(**stands())
    doc.go_to_camp(True)
    assert not E._progress(doc.changes_now())


def test_everything_says_that_the_camp_moves(make):  # noqa: F811
    doc = make(**stands())
    before = doc.changes_now()
    assert not list(E._notes(doc, before))
    doc.journal.set(finish(Q.CAMP), True)
    assert [n for n in E._notes(doc, before) if "camp" in n] == [(
        "Your camp moves to another place. The game does that when you load "
        "the save. After this, the Money page says where it is.")]


# ── the real thing ─────────────────────────────────────────────────────


def test_the_games_own_files(cat):  # noqa: F811
    """The quest and its step are what they are taken for, and both places
    are where the game's map has these camps."""
    from cdumm.engine import map_tables as M
    assert cat.record_names("questinfo")[L.QUEST] == L._NAME
    assert "BaseCamp" in cat.record_names("missioninfo")[L._STEP]
    assert cat.record_names("gameplayvariableinfo")[L._OPEN] == "BaseCamp_Lv0"
    points = M.load_map(cat).points
    for know, spot, far in ((1002750, L.HILL, 60), (1002807, L.CITY, 1)):
        (p,) = [p for p in points if p.know == know]
        assert math.dist((p.x, p.y, p.z), spot.position) < far
    assert max(p.y for p in points if p.travel == "ground") < L._SKY < min(
        p.y for p in points if p.travel == "sky")


def _get_up_points(cat) -> bytes:  # noqa: F811
    """The game's list of where one gets up again: a position and a direction
    each, among other things."""
    from cdumm.engine import map_tables as M
    from cdumm.engine.json_patch_handler import _extract_from_paz
    name = "fieldreviveinfo_misc.base.staticinfomisc"
    return next(bytes(_extract_from_paz(e, str(e.paz_file)))
                for root in cat._roots
                for e in M._pamt_entries(root, M.TABLE_GROUP)
                if e.path.rsplit("/", 1)[-1].lower() == name)


def _as_point(position, rotation, points: bytes) -> bool:
    at = points.find(struct.pack("<3f", *position))
    if at < 0:
        return False
    turn = 2 * math.atan2(rotation[1], rotation[3])
    off = turn - struct.unpack_from("<f", points, at + 12)[0]
    return abs(math.remainder(off, math.tau)) < 1e-3


def test_both_places_are_where_one_gets_up(cat):  # noqa: F811
    points = _get_up_points(cat)
    for spot in (L.HILL, L.CITY):
        assert _as_point(spot.position, spot.rotation, points)


def test_a_save_has_such_a_point(cat, slot):  # noqa: F811
    """What a save has isn't where the character stood when it was made."""
    at, looks, _time = spot_of(S.open_save(slot, cat)._body)
    assert _as_point(at, looks, _get_up_points(cat))


def test_a_real_character(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    raw = F.decode(doc._raw)
    if why := doc.why_not_go():
        with pytest.raises(S.SaveProblem):
            doc.go_to_camp(True)
        pytest.skip(why)
    was = spot_of(doc._body)
    doc.go_to_camp(True)
    (line,) = doc.changes()
    doc.undo(line.id)
    assert S._edited_body(doc, doc._edits, [])[0] == raw
    doc.go_to_camp(True)
    done, backup = S.save(doc)
    spot = doc.camp_place.spot
    assert spot_of(done._body) == (spot.position, spot.rotation, was[2])
    assert {p[-1] for p in F.differences(doc._body, done._body)} <= {
        "_position", "_rotation"}
    S.restore(done.slot, backup)
    assert F.decode((done.slot.folder / S.SAVE).read_bytes()) == raw


def test_a_real_camp_quest(cat, slot):  # noqa: F811
    """Completing it where it can be moves the camp once the game loads it."""
    doc = S.open_save(slot, cat)
    if doc.camp_place.spot is not L.HILL:
        pytest.skip("the camp isn't at Howling Hill")
    doc.open_journal()
    w = doc.journal.work
    # alone when something before it has to be played
    more = not w.preview_finish(L.QUEST, True).why
    got = w.preview_finish(L.QUEST, more)
    if got.why or L.QUEST not in got.quests:
        pytest.skip(got.why or "it can't be completed")
    w.finish(L.QUEST, more)
    if not doc.why_not_go():
        doc.go_to_camp(True)
    done, _backup = S.save(doc)
    assert done.camp_place == L.Camp(L.CITY, moves=True)
