"""The full-size camp, which gives the Private Storage its 1,000 slots: when
it is offered, what it writes, and taking it back before and after saving. On
made-up saves, and on real ones with the game's own tables (skipped without
``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see ``test_save_editor_real``).
"""
from __future__ import annotations

import shutil
from dataclasses import replace

import pytest

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_camp as C
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_storage as R
from cdumm.engine.save_everything import Ways, look
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_finish import finish, written
from tests.test_save_journal import body, make  # noqa: F401 - a fixture
from tests.test_save_storage import (  # noqa: F401 - a fixture
    FULL,
    MASK,
    held,
    no_conditions,
    with_chest,
)

pytestmark = pytest.mark.save_editor

#: the missions before the last building jobs
AFTER = (1000116, 1001111, 1000802, 1000583, 1001057)
LV3, LV4, LV5 = (j.level for j in C.JOBS)
#: other variables of the game, which stand around the camp's in a save
ELSE, LATER = 1000056, 1000040
FARM = 1000002


def ready(*items, levels=("lv0", "lv1", "lv2"), without=(), **how) -> dict:
    """A save whose camp can be made the full-size one."""
    done = {f"_{m}": Q.ENDED for m in AFTER if m not in without}
    return with_chest(*(items or (MASK,)), more=(Y.camp(**{
        f"v{ELSE}": 1, **dict.fromkeys(levels, 1), f"v{LATER}": 1}),),
        missions=Q.rows(**done), **how)


def camp(b: F.Body) -> list[tuple[int, int]]:
    """The game's variables in a save, in its order."""
    return [(x.int("_gamePlayVariableKey"), x.int("_currentVariable"))
            for x in b.block("GamePlayVariableSaveData").list(
                "_gamePlayVariableElementSaveData")]


def bigger(doc: S.OpenSave) -> S.OpenSave:
    doc.set_camp(True)
    return S.save(doc)[0]


def in_the_game(doc: S.OpenSave, change=lambda _b: None, when: int = 1700009999
                ) -> S.OpenSave:
    """The save after the game loaded it and saved again."""
    b = body(doc)
    change(b)
    Y.write_slot(doc.slot.folder, save=b.to_bytes(),
                 lobby=Y.lobby_body(when=when))
    return S.open_save(doc.slot, Q.Catalog())


def turn_on(*keys: int):
    """The game sets more of its variables."""
    def change(b: F.Body) -> None:
        rows = b.block("GamePlayVariableSaveData").raw(
            "_gamePlayVariableElementSaveData").items
        for k in keys:
            x = F.Obj(rows[0].type, list(rows[0].values))
            x.values[0] = x.bytes_for("_gamePlayVariableKey", k)
            rows.append(x)
    return change


# ── making it ──────────────────────────────────────────────────────────


def test_it_puts_in_only_the_levels_that_are_missing(make):  # noqa: F811
    doc = make(**ready())
    was = body(doc)
    assert doc.storage_size == 440 and not doc.why_not_full()
    assert not doc.camp_is_mine and "didn't make" in doc.why_not_small()
    assert [j.level for j in doc.camp_jobs()] == [LV3, LV4, LV5]
    doc.set_camp(True)
    (line,) = doc.changes()
    assert line.text == \
        "Private Storage: 440 \u2192 1,000 slots, with the full-size camp"
    assert line.card == C.CARD
    # that room isn't there before the game says so
    assert (doc.storage_size, doc.storage_fills, doc.storage_next) == (
        440, 440, 1000)
    done, backup = S.save(doc)
    assert backup and camp(done._body) == [
        *camp(was), (LV3, 1), (LV4, 1), (LV5, 1)]
    assert (done.storage_size, done.storage_fills) == (1000, 440)
    # nothing else is another
    assert {p[1] for p in F.differences(was, done._body, {
        (p, "_gamePlayVariableElementSaveData", i) for p, b in enumerate(
            was.blocks) if b.type.name == "GamePlayVariableSaveData"
        for i in range(5, 8)})} == {"_gamePlayVariableElementSaveData"}


def test_a_level_that_the_player_has_stays_his(make):  # noqa: F811
    doc = make(**ready(levels=("lv0", "lv1", "lv2", "lv3"),
                       without=(1001111,)))
    assert [j.level for j in doc.camp_jobs()] == [LV4, LV5]
    done = bigger(doc)
    assert not done.why_not_small()
    done.set_camp(False)
    assert done.changes()[0].text == (
        "Private Storage: 1,000 \u2192 540 slots, with the camp from before")
    assert written(done).to_bytes() == body(make(**ready(
        levels=("lv0", "lv1", "lv2", "lv3"), without=(1001111,)))).to_bytes()


def test_it_is_taken_back_like_any_change(make):  # noqa: F811
    doc = make(**ready())
    was = written(doc).to_bytes()
    for back in (lambda: doc.undo(doc.changes()[0].id),
                 lambda: doc.set_camp(False), doc.discard):
        doc.set_camp(True)
        kept = doc.changes_now()
        assert doc.twin().changes_now() == kept
        back()
        assert not doc.changes() and written(doc).to_bytes() == was
    doc.bring_back(kept)
    assert doc.storage_next == 1000
    assert not list(S.backups_folder().glob("*"))   # nothing is noted yet


@pytest.mark.parametrize("gone", AFTER)
def test_a_mission_that_isnt_finished(make, gone):  # noqa: F811
    doc = make(**ready(without=(gone,)))
    assert "doesn't offer the last building jobs" in doc.why_not_full()
    with pytest.raises(S.SaveProblem, match="building jobs"):
        doc.set_camp(True)
    assert not doc.changes()


@pytest.mark.parametrize(("how", "why"), [
    ({"levels": ("lv0", "lv1")}, "expanded the camp in the game first"),
    ({"levels": ("lv0", "lv2")}, "expanded the camp in the game first"),
    ({"levels": ("lv0", "lv1", "lv2", "lv3", "lv4", "lv5")}, "all its slots"),
    ({"levels": ("lv0", "lv1", "lv2", "lv5")}, "all its slots"),
    ({"places": {Q.FORT: {"_operationKey": 0xE490E732}}}, "building job of"),
    ({"places": {Q.FORT: {"_operationKey": 0x5AE730CB}}}, "building job of"),
    ({"waiting": [Y.item(Y.AXE, 1)]}, "its reward waits")])
def test_when_it_isnt_offered(make, how, why):  # noqa: F811
    doc = make(**ready(**how))
    assert why in doc.why_not_full()
    with pytest.raises(S.SaveProblem, match=why):
        doc.set_camp(True)


def test_other_jobs_are_no_matter(make):  # noqa: F811
    assert not make(**ready(places={
        Q.FORT: {"_operationKey": 3713413498}})).why_not_full()


def test_without_a_storage(make):  # noqa: F811
    assert make().why_not_full() == R.NONE_YET
    how = ready()
    assert make(**{**how, "chest": (Y.chest(),)}).why_not_full() == R.NONE_YET


def test_what_isnt_known_is_left_alone(make, monkeypatch):  # noqa: F811
    # a level that is there and off
    doc = make(**{**ready(), "more": (Y.camp(lv0=1, lv1=1, lv2=1, lv4=0),)})
    assert "can't tell" in doc.why_not_full()
    # two lists of variables
    doc = make(**{**ready(), "more": (Y.camp(lv0=1, lv1=1), Y.camp(lv2=1))})
    assert "can't tell" in doc.why_not_full()
    # a game with another size, which adds up to something else
    monkeypatch.setattr(Y.FakeCatalog, "chest_slots", 300)
    assert "can't tell" in make(**ready()).why_not_full()


def test_a_save_that_keeps_the_jobs_elsewhere(make):  # noqa: F811
    types = [(n, [f for f in fields if f[0] != "_operationKey"])
             for n, fields in Q.TYPES]
    assert "can't tell" in make(**ready(types=types)).why_not_full()


# ── taking it back after saving ────────────────────────────────────────


def test_back_to_what_it_was(make):  # noqa: F811
    doc = make(**ready())
    was = body(doc).to_bytes()
    done = bigger(doc)
    assert done.camp_is_mine and not done.why_not_small()
    done.set_camp(False)
    assert (done.storage_size, done.storage_fills, done.storage_next) == (
        1000, 440, 440)
    # and that is taken back like any change, too
    done.set_camp(True)
    assert not done.changes()
    done.set_camp(False)
    small, _backup = S.save(done)
    assert body(small).to_bytes() == was
    assert small.storage_size == 440 and not small.camp_is_mine
    assert not small.why_not_full()
    # once more, and what is noted stays one thing
    assert bigger(small).camp_is_mine
    assert len(S._camps_made(doc.slot)) == 1


def test_the_whole_storage_counts_once_the_game_saved(make):  # noqa: F811
    at = 700
    doc = make(**ready(MASK, *[Y.item(Y.GEM, 1000 + i, 1, i)
                               for i in range(4, 440)]))
    done = bigger(doc)
    for _i in range(3):
        done.add(Y.AXE, place=R.STORAGE)
    with pytest.raises(S.SaveProblem, match="only uses the first 440 slots"):
        done.add(Y.AXE, place=R.STORAGE)
    done.discard()
    assert done._chest_free() == 0
    later = in_the_game(done, turn_on(at))
    assert (later.storage_size, later.storage_fills) == (1000, 1000)
    assert later._chest_free() == 1000 - 437 - R.KEPT
    assert later.camp_is_mine and not later.why_not_small()
    later.set_camp(False)
    assert later._chest_free() == 0         # it gets small again
    small, _backup = S.save(later)
    assert [k for k, _on in camp(small._body)] == [
        ELSE, 1000004, 1000005, 1000006, LATER, at]


def test_the_game_takes_it_along_to_another_slot(make, tmp_path):  # noqa: F811
    later = in_the_game(bigger(make(**ready())))
    there = tmp_path / "save" / "1" / "slot104"
    shutil.copytree(later.slot.folder, there)
    doc = S.open_save(S.Slot("Slot 104", there), Q.Catalog())
    assert doc.camp_is_mine and not doc.why_not_small()
    # another account knows nothing of it
    other = tmp_path / "save" / "2" / "slot0"
    shutil.copytree(later.slot.folder, other)
    doc = S.open_save(S.Slot("Slot 0", other), Q.Catalog())
    assert not doc.camp_is_mine and doc.storage_size == 1000
    with pytest.raises(S.SaveProblem, match="didn't make this camp"):
        doc.set_camp(False)


def test_a_camp_that_the_player_built_stays(make):  # noqa: F811
    """He plays on an old save in the same account, and does the jobs."""
    bigger(make(**ready()))
    doc = make(**ready(levels=("lv0", "lv1", "lv2", "lv3", f"v{FARM}",
                               "lv4", "lv5")))
    assert doc.storage_size == doc.storage_fills == 1000
    assert not doc.camp_is_mine and "restore a backup" in doc.why_not_small()
    with pytest.raises(S.SaveProblem):
        doc.set_camp(False)


def test_two_slots_that_were_made_bigger(make, tmp_path):  # noqa: F811
    first = bigger(make(**ready()))
    other = tmp_path / "save" / "1" / "slot1"
    Y.write_slot(other, save=Q.save_body(**ready()),
                 lobby=Y.lobby_body(when=1700005555))
    bigger(S.open_save(S.Slot("Slot 1", other), Q.Catalog()))
    assert len(S._camps_made(first.slot)) == 2
    # the game hasn't loaded this one, whatever was done after it
    assert S.open_save(first.slot, Q.Catalog()).storage_fills == 440


def test_what_is_past_the_old_end_is_in_the_way(make):  # noqa: F811
    def put(at: int):
        def change(b: F.Body) -> None:
            (x,) = held(b, R.STORAGE)
            x.values[x.type.index["_slotNo"]] = x.bytes_for("_slotNo", at)
        return change
    done = bigger(make(**ready()))
    assert not in_the_game(done, put(439)).why_not_small()
    later = in_the_game(done, put(440))
    assert later.why_not_small() == (
        "1 thing is past the first 440 slots of your Private Storage: "
        "Ringing Shield. Take it out in the game first.")
    with pytest.raises(S.SaveProblem, match="past the first 440"):
        later.set_camp(False)
    # so is what he puts there now
    later = in_the_game(done, put(439))
    later._added["new/1"] = S._Added(I.Offer(Y.AXE, 1, 0, 0, 0, (), False),
                                     440, 5, 1, 0, R.STORAGE)
    later._slots["new/1"] = 440
    assert "Old Axe" in later.why_not_small()


@pytest.mark.parametrize(("key", "name"), [
    (FARM, "the farm"), (1000001, "the ranch"), (1000045, "the pond"),
    (1000058, "the insect storage")])
def test_what_needs_the_bigger_camp_is_in_the_way(make, key, name):  # noqa: F811
    later = in_the_game(bigger(make(**ready())), turn_on(key))
    assert later.camp_is_mine
    assert later.why_not_small().startswith(f"You have {name} at your camp")


def test_a_job_elsewhere_that_needs_it(make):  # noqa: F811
    later = in_the_game(bigger(make(**ready())), turn_on(1000010))
    assert "needs the full-size camp" in later.why_not_small()


def test_a_bigger_house_is_in_the_way(make):  # noqa: F811
    for key, free in ((16967, True), (16968, False), (16969, False)):
        doc = bigger(make(**ready(houses=(key,))))
        assert bool(doc.why_not_small()) != free
    # with the third level of his own, the farm and that house can stay
    his = ("lv0", "lv1", "lv2", "lv3", f"v{FARM}")
    assert not bigger(make(**ready(
        levels=his, houses=(16968,)))).why_not_small()
    assert "the bigger house" in bigger(make(**ready(
        levels=his, houses=(16969,)))).why_not_small()


def test_changes_that_need_the_room(make):  # noqa: F811
    """What makes room for rewards goes in the first slots then. When that
    isn't enough, the camp stays."""
    chest = [Y.item(Y.GEM, 1000 + i, 1, i) for i in range(430)]
    done = bigger(make(**ready(*chest), counter_items=FULL))
    later = in_the_game(done)
    later.open_journal()
    later.journal.set(finish(Q.CAMP), True)
    assert len(later.making_room()) == 1
    with pytest.raises(S.SaveProblem, match="need the bigger storage"):
        later.set_camp(False)
    assert len(later.changes()) == 2
    later.undo(later.changes()[0].id)
    later.set_camp(False)


def test_without_a_note_of_it(make):  # noqa: F811
    done = bigger(make(**ready()))
    at = S._camp_file(done.slot)
    row = b'{"made": [{"before": [1000056], "added": [%s], "when": 1}]}'
    for data in (b"", b"{}", b"[]", row % b'"x"', row % b"1000004"):
        at.write_bytes(data)
        assert not S.open_save(done.slot, Q.Catalog()).camp_is_mine
    at.unlink()
    assert not S.open_save(done.slot, Q.Catalog()).camp_is_mine
    assert len(at.stem) == len("camp-") + 16    # not the account's number


def busy(monkeypatch, times: int) -> None:
    """Another program holds the note that many times."""
    real, left = S.Path.read_bytes, [times]

    def read(path):
        if path.name.startswith("camp-") and left[0]:
            left[0] -= 1
            raise PermissionError(13, "busy")
        return real(path)
    monkeypatch.setattr(S.Path, "read_bytes", read)
    monkeypatch.setattr(S.time, "sleep", lambda _s: None)


def second(tmp_path) -> S.OpenSave:
    """Another slot of the same account."""
    other = tmp_path / "save" / "1" / "slot1"
    Y.write_slot(other, save=Q.save_body(**ready()),
                 lobby=Y.lobby_body(when=1700005555))
    return S.open_save(S.Slot("Slot 1", other), Q.Catalog())


def test_a_busy_note_forgets_no_camp(make, monkeypatch, tmp_path):  # noqa: F811
    first = bigger(make(**ready()))
    doc = second(tmp_path)
    doc.set_camp(True)
    with monkeypatch.context() as m:
        busy(m, 1)
        S.save(doc)
    assert len(S._camps_made(first.slot)) == 2
    assert S.open_save(first.slot, Q.Catalog()).camp_is_mine


def test_a_note_that_stays_busy_stops_the_save(make, monkeypatch, tmp_path):  # noqa: F811
    first = bigger(make(**ready()))
    doc = second(tmp_path)
    was = body(doc).to_bytes()
    doc.set_camp(True)
    with monkeypatch.context() as m:
        busy(m, 99)
        with pytest.raises(S.SaveProblem, match="take the bigger camp back"):
            S.save(doc)
        # and a camp that may be CDUMM's is said to be just that
        held_ = S.open_save(first.slot, Q.Catalog())
        assert not held_.camp_is_mine
        assert held_.why_not_small() == held_.camp_doubt == C.UNREAD
        assert (held_.storage_size, held_.storage_fills) == (1000, 440)
        assert not S.open_save(doc.slot, Q.Catalog()).camp_doubt
    assert body(doc).to_bytes() == was and doc.changes()
    assert len(S._camps_made(first.slot)) == 1


def test_a_damaged_note_is_put_aside(make, tmp_path):  # noqa: F811
    first = bigger(make(**ready()))
    at = S._camp_file(first.slot)
    at.write_bytes(b"{")
    assert S.open_save(first.slot, Q.Catalog()).why_not_small() == C.UNREAD
    done = bigger(second(tmp_path))
    assert done.camp_is_mine and len(S._camps_made(first.slot)) == 1
    (aside,) = at.parent.glob("camp-*.damaged")
    assert aside.read_bytes() == b"{"
    # of the one that is no more in it, nothing is claimed
    assert "didn't make" not in S.open_save(
        first.slot, Q.Catalog()).why_not_small()


def test_it_is_only_certain_until_the_game_saved(make):  # noqa: F811
    """He goes back in CDUMM and then does the jobs himself: the save looks
    just like CDUMM's, so it isn't called that for certain."""
    doc = make(**ready())
    assert not doc.camp_is_certain
    done = bigger(doc)
    assert done.camp_is_certain
    done.set_camp(False)
    small, _backup = S.save(done)
    his = in_the_game(small, turn_on(LV3, LV4, LV5))
    assert his.camp_is_mine and not his.camp_is_certain


def test_it_cant_be_written_down(make, monkeypatch):  # noqa: F811
    doc = make(**ready())
    was = body(doc).to_bytes()
    doc.set_camp(True)
    real = S._write_new

    def full(path, data):
        if path.name.startswith("camp-"):
            raise OSError(28, "no room")
        real(path, data)
    monkeypatch.setattr(S, "_write_new", full)
    with pytest.raises(S.SaveProblem, match="take the bigger camp back"):
        S.save(doc)
    assert body(doc).to_bytes() == was and doc.changes()
    assert not list(S.backups_folder().glob("camp-*"))
    # it is no save, so the list of them goes on without it
    monkeypatch.undo()


def test_complete_everything_never_does_it(make):  # noqa: F811
    doc = make(**ready(), counter_items=FULL)
    got = look(doc.twin(), Ways(plain=True))
    assert got.new and (C.CARD, C.FULL) not in got.changes[0]
    # with it chosen, it stays, and the room is what the save has
    doc.set_camp(True)
    more = look(doc.twin(), Ways(plain=True))
    assert more.changes[0][C.CARD, C.FULL] == 1
    assert more.space == got.space
    doc.take_over(more.changes)
    done, _backup = S.save(doc)
    assert done.storage_size == 1000
    assert max(x.int("_slotNo") for x in held(done._body, R.STORAGE)) < 440


# ── the real thing ─────────────────────────────────────────────────────


def test_the_games_own_jobs(cat):  # noqa: F811
    """What is written down here of the building jobs is what the installed
    game says."""
    from cdumm.engine.map_tables import _records
    names = cat.record_names("gameplayvariableinfo")
    assert [names[j.level] for j in C.JOBS] == [
        f"BaseCamp_Lv{i}" for i in (3, 4, 5)]
    assert all(names[k].startswith("BaseCamp_") for k in C._BUILT)
    assert names[C._ELSEWHERE] == "Reconstruction_Ready"
    assert {cat.record_names("houseinfo")[k] for k in C._HOUSES} == {
        "DefaultHouse_Lv2", "DefaultHouse_Lv3"}
    table = D._peek_table(cat.game_dir, "factionnode", cat._roots, False)
    jobs = {}
    for _k, r in _records(table, ["_factionScheduleInfoList"]):
        for x in r["_factionScheduleInfoList"]:
            jobs[int.from_bytes(x["m7"][14:18], "little")] = str(x["m12"])
    needs = {k: v for k, v in jobs.items() if any(
        f"'m0': {j.level}," in v for j in C.JOBS)}
    assert needs.keys() == C._AT_WORK
    for key, job in zip((0xE490E732, 0x2F5285BC, 0x0F45329F), C.JOBS,
                        strict=True):
        assert all(f"'m0': {n}" in needs[key]
                   for n in (job.level, job.level - 1, *job.after))
    drops = cat.record_names("dropsetinfo")
    for j, name in zip(C.JOBS, (drops[1015064 + i] for i in range(3)),
                       strict=True):
        assert f"Contribution_Graymane,{j.contribution})" in name
        assert ("FarmSlot_Expansion" in name) == j.livestock


def test_a_real_camp(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    if why := doc.why_not_full():
        assert not doc.camp_is_mine
        with pytest.raises(S.SaveProblem):
            doc.set_camp(True)
        pytest.skip(why)
    was = F.decode(doc._raw)
    done = bigger(doc)
    assert (done.storage_size, done.storage_fills) == (
        1000, doc.storage_size)
    assert len(done.storage) == len(doc.storage)
    done.set_camp(False)
    small, _backup = S.save(done)
    assert F.decode(small._raw) == was


def test_a_real_one_with_all_the_rest(cat, slot):  # noqa: F811
    """The bigger camp and everything else in one save."""
    doc = S.open_save(slot, cat)
    if why := doc.why_not_full():
        pytest.skip(why)
    doc.open_map(), doc.open_people(), doc.open_journal()
    doc.set_camp(True)
    got = look(doc.twin(), replace(Ways(), plain=True, cressets=True))
    doc.take_over(got.changes)
    done, _backup = S.save(doc)
    assert done.storage_size == 1000 and done.camp_is_mine
    assert done.storage_used == len(doc._moves()) + len(
        doc._chest) + got.space.gifts
