"""The world map's tables: made-up ones, and the game's own (skipped without
``CDUMM_GAME_DIR``, a game 2.07.0x folder that is only read)."""
from __future__ import annotations

import struct
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import map_tables as M
from cdumm.engine import skill_tree as T
from tests import map_synthetic as P
from tests.test_save_editor_real import cat  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor

FILE = P.objects(
    (5, [P.an_object(5, 1, drop=7, gimmick=8, alias="Door"), P.an_object(5, 2, linked=2)]),
    (6, [P.an_object(6, 1, x=-9, part=4)]), (7, []))


def test_every_object_is_read():
    a, b, c = M.read_objects(FILE)
    assert a == M.MapObject(5, P.uuid(1), 1.5, 2, 3, 8, 7, 0,
                             "Caf\u00e9", "Door")
    assert (b.type, b.uuid) == (5, P.uuid(2))
    assert (c.type, c.uuid, c.x, c.part) == (6, P.uuid(1), -9, 4)
    assert M.read_objects(P.objects()) == []


@pytest.mark.parametrize("bad", [
    b"", FILE + b"\0", FILE[:-1], FILE[:40], FILE[:4] + FILE[5:],
    b"\xff\xff\xff\xff" + FILE[4:],
    P.objects((5, [P.an_object(5, 1, again=6)])),
    P.objects((5, [P.an_object(5, 1)] * 2)),
    FILE.replace(b"\x0f\0\0\0object", b"\xff\xff\0\0object", 1),
    FILE.replace("\u00e9".encode(), b"\xe9\xe9", 1),
])
def test_a_file_that_isnt_understood_is_refused(bad):
    with pytest.raises(ValueError, match=r"\w"):
        M.read_objects(bad)


@pytest.mark.parametrize("name, icon, found, kind", [
    ("TreasureBox", 5, 3, "chests"), ("TreasureBox_Sector", 5, 3, "chests"),
    ("Ocean_TreasureBox", 9, 3, ""), ("Quest_Bell_1", 5, 3, "bells"),
    ("Religion_Box_A", 5, 3, "boxes"), ("Cook_Oven", 5, 3, "camps"),
    ("Pinball", 5, 1, "games"), ("Iron", 5, 9, "ores"),
    ("Herb", 5, 2, "plants"), ("Sulphur", 5, 16, "plants"),
    ("AbyssRuins_Field", 2, 0, ""), ("Puzzle_StandStone", 3, 3, "ruins"),
    ("Puzzle_StandStone_Hidden", 4, 3, ""), ("Visione_Chip", 4, 3, ""),
    ("AbyssBridge_AbyssIsland", 2, 3, ""), ("Odd", 5, 77, "")])
def test_which_kind_a_type_is(name, icon, found, kind):
    assert M._kind(name, icon, found) == kind


def slow_mask(runs, colours, side):
    flat = [c in colours for c, n in runs for _ in range(n)]
    return bytes(sum(flat[i + b] << b for b in range(8))
                 for i in range(0, side * side, 8))


def test_the_regions_as_the_fog_keeps_them():
    runs = [(1, 3), (2, 2), (1, 1), (3, 30), (2, 1), (4, 200), (1, 19)]
    land = M.Land(runs, 16)
    for colours in ({1}, {2}, {3, 4}, {1, 3}, set(), {1, 2, 3, 4}):
        assert land.mask(colours) == slow_mask(runs, colours, 16)
    flat = [c for c, n in runs for _ in range(n)]
    side, small = land.small(4)
    assert side == 4 and list(small) == [
        flat[y * 16 + x] for y in range(0, 16, 4) for x in range(0, 16, 4)]
    with pytest.raises(ValueError, match="cover"):
        M.Land(runs[1:], 16)


def test_two_halves_make_a_colour():
    low = [5 | 3 << 8, 6 | 4 << 8]
    high = [0 | 2 << 8, 1 | 4 << 8, 2 | 0 << 8, 3 | 1 << 8]
    assert list(M._both(low, high)) == [
        (5, 2), (0x105, 1), (0x106, 3), (0x306, 1)]
    with pytest.raises(ValueError, match="same size"):
        list(M._both(low, high[:2]))


def test_the_region_at_a_pixel():
    land = P.land()
    side, half = M.SIZE, M.SIZE // 2
    assert land.at(0, 0) == 7 and land.at(side - 1, half - 1) == 9
    assert land.at(4.9, half) == 9 and land.at(5, half) == 8
    assert land.at(side - 1, side - 1) == 8
    assert land.at(-1, 0) == land.at(0, side) == 0
    book = P.book()
    assert book.region_at(3, 3) == "Town" and book.region_at(-1, 3) == ""


def test_the_loading_can_be_stopped():
    from cdumm.engine.mod_maker_data import LoadCancelled

    class Cat:
        game_dir = Path("none")
    with pytest.raises(LoadCancelled):
        M.load_map(Cat(), lambda: True)


def test_the_loading_stops_within_a_table():
    """A large one takes seconds, and CDUMM waits for it when it closes."""
    from cdumm.engine.mod_maker_data import LoadCancelled, go_on, stoppable
    rows = [SimpleNamespace(key=k, name=b"r", span=None) for k in range(500)]
    table = SimpleNamespace(fields=[("_f", "u8")], records=rows, body=b"",
                            frame=SimpleNamespace(key_size=4))
    got: list[int] = []
    with pytest.raises(LoadCancelled), stoppable(lambda: len(got) >= 100):
        got += [0] * 99
        for key, _r in M._records(table, ("_f",)):
            got.append(key)
    assert 1 < len(got) - 99 < 100
    go_on()                             # nobody is asked any more
    assert len(list(M._records(table, ("_f",)))) == 500


def test_an_older_save_has_the_middle():
    line, out = M.SIZE // 8, bytearray(M.SIZE ** 2 // 8)
    out[720 * line + 90] = 1                                # (720, 720)
    out[(720 + 2047) * line + (720 + 2047) // 8] = 128      # (2767, 2767)
    out[719 * line + 90] = out[720 * line + 89] = 255
    old = M.old_part(bytes(out))
    assert len(old) == M.OLD_SIZE ** 2 // 8
    assert (old[0], old[-1], sum(old)) == (1, 128, 129)


def test_what_isnt_there():
    assert M.load_map(None) is None

    class Broken:
        game_dir = "nowhere"
    broken = Broken()
    assert M.load_map(broken) is None and broken._map_book is None


# ── made-up tables ─────────────────────────────────────────────────────


class Table(dict):
    """key -> the fields of a record, its name under ``""``."""

    has = dict.__contains__


class Rows:
    def __init__(self, catalog, stem):
        self.base, self.dlc = catalog.tables.get(stem, (Table(), None))

    def get(self, key, fields):
        return self._of(self.base, key, fields) \
            or self._of(self.dlc, key, fields)

    @staticmethod
    def _of(table, key, _fields):
        return None if table is None else table.get(key)


def region(name, colour, know=0, kind=7, away=0):
    return {"": name, "_bitmapColor": colour, "_knowledgeInfo": know,
            "_displayRegionName": {"index": 0}, "_regionType": kind,
            "_isNonePlayZone": away,
            "_regionEnterknowledgeInfoList": [know | 1 << 32] * (know > 0)}


def named(*names, **more):
    return Table({i: {"": n, **more} for i, n in enumerate(names, 1)})


@pytest.fixture
def made_up(monkeypatch):
    game = SimpleNamespace(game_dir=Path("none"), tables={
        "knowledgeinfo": (named(
            "Knowledge_Node_Her_Village", "Knowledge_Node_Her_Mill",
            "Knowledge_Varnian_Domain", "Knowledge_Node_Her_Ford",
            _isDefault=0), None),
        "conditioninfo": (named(
            "Knowledge(Knowledge_Node_her_village, 1), parserType:4",
            "Knowledge(Knowledge_Node_HER_Ford), parserType:4"), None),
        "questinfo": (named(
            "Quest_Far", **{"_name#2": {"index": 0},
                            "_isRepeatable": 0}), None),
        "missioninfo": (Table({9: {
            "": "Mission", "_parentQuest": 1, "_challengeEventList": [
                {"m0": {"m0": struct.pack("<9xI", 2)}}]}}), None),
        "regioninfo": (Table(enumerate((
            region("Region_Village", 11, 1), region("Region_Mill", 12, 2),
            region("Region_Domain", 13, 3), region("Region_Ford", 14, 4),
            region("Region_River", 5, kind=8),
            region("Region_Hill", 11, kind=8),
            region("Region_NoneplayZone_1", 15, away=1),
            region("Region_NoneplayZone_2", 0, away=1)))), None),
    })
    knows = game.tables["knowledgeinfo"][0]
    for k in range(11, 21):
        knows[k] = {"": f"Knowledge_{k}", "_isDefault": k in (12, 15)}
    for k, r in knows.items():
        r["_knowledgeLevelDataList"] = [{"m10": {"index": k}}] * (
            1 if k == 19 else 3)
    monkeypatch.setattr(M, "_Rows", Rows)
    monkeypatch.setattr(M, "_names", lambda t: (
        (k, r[""]) for k, r in t.items()))
    monkeypatch.setattr(M, "_records", lambda t, _fields: t.items())
    monkeypatch.setattr(M, "_objects", lambda *_a: [])
    monkeypatch.setattr(M, "game_texts", lambda _c, *files: {
        f: {} for f in files})
    return game


def test_a_name_with_other_capitals_is_held_too(made_up):
    """As the game writes ``her_Seniavillage`` for ``Her_SeniaVillage``."""
    book = M.load_map(made_up)
    assert [a.name for a in book.areas] == ["Village", "Mill", "Domain",
                                            "Ford"]
    assert book.holds[1][0].why == "the story checks if you found them"
    assert book.holds[4] == (M.Hold("needed by the quest Far", 1),)
    assert 2 not in book.holds


def test_an_area_that_teaches_more_is_held_until_that_is_known(made_up):
    """Also when only another region of the same area teaches it."""
    rows = made_up.tables["regioninfo"][0]
    more = region("Region_Mill_Yard", 16, 2)
    more["_regionEnterknowledgeInfoList"] += [3 | 1 << 32]
    rows[20] = more
    book = M.load_map(made_up)
    hold, = book.holds[2]
    assert "teaches more" in hold.why and hold.along == {3}
    assert not any(h.along for k in (1, 3, 4) for h in book.holds[k])


def test_what_only_the_dlcs_tables_say_holds_without_them(made_up):
    book = M.load_map(made_up)
    assert "for your house" in book.holds[3][0].why


def test_the_names_of_factions_and_places(made_up, monkeypatch):
    def place(know, x=5.0):
        return {"": "Node", "_knowledgeInfo": know,
                "_worldPosition": struct.pack("<3f", x, 1, 0)}
    t = made_up.tables
    t["knowledgeinfo"] = t["knowledgeinfo"][0], Table({30: {
        "": "Knowledge_30", "_isDefault": 0,
        "_knowledgeLevelDataList": [{"m10": {"index": 30}}] * 2}})
    t["faction"] = (Table(enumerate(
        {"": "A", "_knowledgeInfo": k} for k in (11, 12, 0, 11, 13))),
        Table({1: {"": "B", "_knowledgeInfo": 30}}))
    t["factionnode"] = (Table(enumerate((
        place(14), place(15), place(16, 0), place(1), place(17), place(18),
        place(19), place(14), place(20)))), Table({1: place(16)}))
    t["housingobjectinfo"] = (Table({1: {
        "": "Bed", "_unlockKnowledgeInfo": 18}}), None)
    t["conditioninfo"][0].update({
        8: {"": "Knowledge(Knowledge_13), parserType:4"},
        9: {"": "Knowledge(Knowledge_17), parserType:4"}})
    quests, missions = t["questinfo"][0], t["missioninfo"][0]
    quests[2] = quests[1] | {"": "Challenge_One"}
    missions |= {
        10: missions[9] | {"_challengeEventList": [
            {"m0": {"m0": struct.pack("<9xI", 8)}}]},
        11: missions[9] | {"_parentQuest": 2, "_challengeEventList": [
            {"m0": {"m0": struct.pack("<9xI", 9)}}]}}
    # 13 is asked for somewhere else too
    t["conditioninfo"][0][7] = {"": "Knowledge(Knowledge_13), x"}
    names = {k: f"Name {k}" for k in range(1, 31) if k != 20}
    monkeypatch.setattr(M, "game_texts", lambda _c, *files: {
        f: names if f == "knowledge.paloc" else {} for f in files})
    book = M.load_map(made_up)
    # each once; not 16, which only has a position in the DLC's, before 30
    assert [(x.know, x.level, x.dlc) for x in book.lore] == [
        (11, 1, False), (12, 1, False), (13, 1, False), (30, 1, True),
        (14, 2, False), (17, 2, False), (18, 2, False), (19, 1, False),
        (16, 2, True)]
    assert book.lore[0].name == "Name 11"
    # areas are places too; 20 has no name, and everybody knows 15
    assert book.named == {1: 2, 14: 2, 16: 2, 17: 2, 18: 2, 19: 1}
    # what a notification is about, by the place's own number
    assert book.nodes[0] == (14, "Name 14") and book.nodes[4][0] == 17
    why = {k: [(h.why, h.quest) for h in book.holds.get(k, ())]
           for k in (11, 13, 17, 18)}
    assert why == {
        11: [], 13: [("needed by the quest Far", 1),
                     ("the story checks if you know them", None)],
        17: [("part of a challenge", None)],
        18: [("they unlock things for your house", None)]}


def test_who_keeps_a_shop_and_isnt_in_the_codex(made_up):
    def stage(who, flag=1):
        return {"": "Shop", "_sequencerStage": {
            "flag": flag, **({"value": {"m9": who}} if flag else {})}}

    def group(shown, parent, *knows):
        return {"": "Group", "_isShowUI": shown,
                "_parentKnowledgeGroupInfo": parent,
                "_knowledgeInfoList": list(knows),
                "_childKnowledgeGroupInfoList": []}
    t = made_up.tables
    knows = t["knowledgeinfo"][0]
    for r in knows.values():
        r["_isShowUI"] = 1
    knows[14]["_isShowUI"] = 0
    t["knowledgeinfo"] = knows, Table({30: {
        "": "Knowledge_30", "_isDefault": 0, "_isShowUI": 1,
        "_knowledgeLevelDataList": []}})
    # 11 is in the codex; 13 isn't, as the group above its own is hidden
    t["knowledgegroupinfo"] = (Table({
        1: group(1, 0, 11, 14), 2: group(0, 0), 3: group(1, 2, 12, 13, 17)}),
        None)
    t["characterinfo"] = (Table({
        100 + k: {"": "Who", "_knowledgeInfo": k}
        for k in (0, 11, 12, 13, 14, 16, 17, 18)}), Table({
            130: {"": "Who", "_knowledgeInfo": 30}}))
    t["stageinfo"] = (Table(enumerate((
        stage(0), stage(0, 0), *map(stage, (
            100, 111, 112, 113, 113, 114, 116, 117, 999))))),
        Table({1: stage(118), 2: stage(130), 3: stage(113)}))
    t["housingobjectinfo"] = (Table({1: {
        "": "Bed", "_unlockKnowledgeInfo": 17}}), None)
    t["conditioninfo"][0][7] = {"": "Knowledge(Knowledge_16), x"}
    book = M.load_map(made_up)
    # not 11, whom the People part has, nor 12, whom everybody knows
    assert [(s.know, s.level, s.dlc) for s in book.shops] == [
        (13, 1, False), (14, 1, False), (16, 1, False), (17, 1, False),
        (18, 1, True), (30, 1, True)]
    assert {k: book.holds[k][0].why for k in (13, 14, 16, 17, 18)
            if k in book.holds} == {
        16: "the story checks if you know them",
        17: "they unlock things for your house"}
    del made_up._map_book, t["stageinfo"]
    t["stageinfo"] = (Table({1: {"": "Shop"}}), None)
    less = M.load_map(made_up)
    assert less.shops == () and less.areas == book.areas


def test_what_a_challenge_counts(made_up):
    """Its step names a group of knowledge, which can have others below."""
    t = made_up.tables
    t["knowledgegroupinfo"] = (Table({
        50: {"_knowledgeInfoList": [2], "_childKnowledgeGroupInfoList": [51]},
        51: {"_knowledgeInfoList": [3, 4],
             "_childKnowledgeGroupInfoList": [50]},
        52: {"_knowledgeInfoList": [1], "_childKnowledgeGroupInfoList": []},
    }), None)
    step = t["missioninfo"][0][9]
    event = step["_challengeEventList"][0]["m0"]
    t["missioninfo"][0][12] = step | {"_challengeEventList": [
        {"m0": event | {"m6": 50}}]}
    assert M.load_map(made_up).counts == {2: (12,), 3: (12,), 4: (12,)}
    # or each piece by itself; one that is to be learned isn't counted
    del made_up._map_book
    learn = b"\x32" + event["m0"][1:]
    t["missioninfo"][0][13] = step | {"_challengeEventList": [
        {"m0": event | {"m4": 1}}, {"m0": event | {"m4": 0}},
        {"m0": event | {"m4": 4, "m0": learn}}]}
    assert M.load_map(made_up).counts == {
        1: (13,), 2: (12,), 3: (12,), 4: (12,)}


def test_whats_shared_is_let_go_when_every_part_was_read():
    c = SimpleNamespace()
    T._shared(c)["questinfo"] = "rows"
    for name in T._BOOKS:
        T.all_read(c)
        assert T._shared(c) == {"questinfo": "rows"}
        setattr(c, name, object())
    T.all_read(c)
    assert not T._shared(c)


@pytest.fixture
def with_names(made_up, monkeypatch):
    """One faction, and texts that say which files were asked for at once."""
    made_up.tables["faction"] = Table({1: {"": "A", "_knowledgeInfo": 11}}), \
        None
    lost: set[str] = set()

    def rows(catalog, stem):
        if stem in lost:
            raise LookupError(f"no {stem}")
        return Rows(catalog, stem)

    def texts(_catalog, *files):        # all of them or none, as it does
        there = not lost & set(files)
        return {f: {k: f"{f} {k}" for k in range(31)} if there else {}
                for f in files}
    monkeypatch.setattr(M, "_Rows", rows)
    monkeypatch.setattr(M, "game_texts", texts)
    return made_up, lost


@pytest.mark.parametrize("gone", ["faction", "factionnode",
                                  "knowledge.paloc"])
def test_without_the_names_the_rest_still_works(with_names, gone):
    game, lost = with_names
    whole = M._Loader(game).run()
    assert [x.name for x in whole.lore] == ["knowledge.paloc 11"]
    lost.add(gone)
    book = M.load_map(game)
    assert book is not None and book.lore == ()
    assert (book.areas, book.holds, book.regions) == (
        whole.areas, whole.holds, whole.regions)
    assert book.areas[0].name == "region.paloc 0"
    assert book.holds[4][0].why.endswith("quest.paloc 0")


def test_the_loading_can_be_stopped_at_the_names(with_names, monkeypatch):
    game, _lost = with_names
    asked = []

    def stop(catalog, stem):
        asked.append(stem)
        return Rows(catalog, stem)
    monkeypatch.setattr(M, "_Rows", stop)
    with pytest.raises(M.LoadCancelled):
        M.load_map(game, lambda: "faction" in asked)
    assert asked[-1] == "faction"


def test_a_cresset_and_the_steps_of_its_challenge(made_up, monkeypatch):
    t = made_up.tables
    t[M.OBJECTS] = (Table({1: {
        "": "Puzzle_StandStone", "_showIconConditionType": 3,
        "_discoverType": 3, "_ignoreSameGimmickDiscoverDistance": 0.0}}),
        None)
    t["conditioninfo"][0][5] = {"": "LevelName(Her_Stone_1), parserType:4"}
    t["missioninfo"][0][33] = {
        "": "Step", "_parentQuest": 1, "_parentMissionInfo": 32,
        "_challengeEventList": [{"m0": {"m0": struct.pack("<9xI", 5)}}]}
    t["gimmickinfo"] = Table({5: {"": "G", "_gimmickGroupInfo": 6}}), None
    t["gimmickgroupinfo"] = Table({6: {
        "": "G", "_gimmickAliasDataList": [], "_levelAliasNameList": [
            {"m0": b"", "m1": b"her_stone_1"}]}}), None
    monkeypatch.setattr(M, "_objects", lambda _c, dlc: [] if dlc else [
        M.MapObject(1, P.uuid(i), 0, 0, 0, 5, 0, 0, *n) for i, n in enumerate(
            (("her_stone_1", ""), ("Hill", "her_stone_1"), ("Hill", "")))])
    assert [(p.steps, p.challenge) for p in M.load_map(made_up).points] == [
        ((33,), 32), ((33,), 32), ((), 0)]


def test_colours_of_another_bitmap_arent_the_maps(made_up):
    """One of them is the DLC's on the map itself, which can't be told when
    the DLC isn't there."""
    book = M.load_map(made_up)
    assert book.base_colours == {11, 12, 13, 14, 15}
    assert book.regions[11] == "Village" and not {0, 5} & set(book.regions)
    assert book.away == {15}


def test_a_dlc_that_wasnt_read_to_the_end_isnt_remembered(monkeypatch):
    """The catalog is used again after the loading was stopped: the DLC must
    not count as one that isn't there."""
    from cdumm.engine.mod_maker_data import LoadCancelled, stoppable
    read = []

    def peek(_game, _stem, _roots, from_dlc, _listed):
        read.append(from_dlc)
        return "the DLC's" if from_dlc else "the game's"
    monkeypatch.setattr(T, "_peek_table", peek)
    game = SimpleNamespace(game_dir=Path("none"), _roots=[])
    with pytest.raises(LoadCancelled), stoppable(lambda: bool(read)):
        T._Rows(game, "missioninfo")
    assert read == [False]
    rows = T._Rows(game, "missioninfo")
    assert (rows.base, rows.dlc) == ("the game's", "the DLC's")


def test_a_dlc_that_cant_be_read_is_like_none(monkeypatch):
    from cdumm.engine import skill_tree as T

    def peek(_game, _stem, _roots, from_dlc, _listed):
        if from_dlc:
            raise ValueError("Corrupt PAMT")
        return "base"
    monkeypatch.setattr(T, "_peek_table", peek)

    class Cat:
        game_dir, _roots = "", ()
    rows = T._Rows(Cat(), "knowledgeinfo")
    assert (rows.base, rows.dlc) == ("base", None)


def test_a_name_the_group_doesnt_list_is_never_drawn(made_up, monkeypatch):
    made_up.tables |= {
        M.OBJECTS: (Table({1: {
            "": "TreasureBox", "_showIconConditionType": 5,
            "_discoverType": 3, "_ignoreSameGimmickDiscoverDistance": 0.0}}),
            None),
        "gimmickinfo": (Table({5: {"": "Box", "_gimmickGroupInfo": 6}}),
                        None),
        "gimmickgroupinfo": (Table({6: {
            "": "Boxes", "_gimmickAliasDataList": [], "_levelAliasNameList": [
                {"m0": b"Cave", "m1": b"Box_1"},
                {"m0": None, "m1": b"Box_2"}]}}), None)}
    names = (("Cave", ""), ("Cave", "Box_1"), ("Hill", "Box_1"),
             ("Hill", "Box_2"), ("Hill", "Box_3"))
    monkeypatch.setattr(M, "_objects", lambda _c, dlc: [] if dlc else [
        M.MapObject(1, P.uuid(i), 0, 0, 0, 5, 0, 0, *n)
        for i, n in enumerate(names)])
    assert [p.uuid for p in M.load_map(made_up).points] == [
        P.uuid(i) for i in (0, 1, 3)]


# ── the game's own ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def real(cat):  # noqa: F811
    book = M.load_map(cat)
    assert book is not None and M.load_map(cat) is book
    return book


@pytest.mark.parametrize("stem", ["missioninfo", "storeinfo", "regioninfo"])
def test_a_dlc_table_is_laid_out_the_same_without_the_walk(cat, stem):  # noqa: F811
    """To show the DLC's own tables their pins are enough: walking every
    record of the largest took ten seconds."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine import mod_maker_data as D
    from cdumm.engine.runtime_apply import dlc_copy_tables
    game = cat.game_dir
    base = D._table_bytes(stem, game, game, {})
    copies = list(dlc_copy_tables(game, stem))
    if not copies:
        pytest.skip("this game has no DLC")
    for dlc, body, header in copies:
        quick, slow = (F.open_dlc_copy(stem, dlc, body, header, *base,
                                       tile=tile)[0]
                       for tile in (False, True))
        assert quick.schema == slow.schema and quick.frame == slow.frame


def test_the_games_points(real):
    kinds = Counter((p.kind, p.dlc) for p in real.points)
    base = {k: n for (k, dlc), n in kinds.items() if not dlc}
    assert base == {
        "ores": 8223, "plants": 5179, "camps": 2355, "ruins": 101,
        "": 257, "chests": 243, "boxes": 12, "games": 10, "bells": 8}
    more = {k: n for (k, dlc), n in kinds.items() if dlc}
    assert more in ({}, {"ores": 19024, "plants": 382, "camps": 175,
                         "chests": 58, "ruins": 29, "": 27})
    assert len({(p.type, p.uuid) for p in real.points}) == len(real.points)
    side = M.SIZE
    assert all(0 <= n < side for p in real.points if not p.dlc
               for n in p.pixel)


def test_the_games_cressets_and_their_challenges(real):
    got = [p for p in real.points if p.kind == "ruins"]
    assert all(p.steps and p.challenge for p in got)
    assert len({p.challenge for p in got}) == len(got)
    assert Counter(len(p.steps) for p in got)[1] == len(got) - 1


def test_the_games_travel_points(real):
    got = Counter(p.travel for p in real.points if p.travel)
    assert (got["ground"], got["sky"]) == (213, 44)
    assert got["sea"] in (0, 27)
    knows = [p.know for p in real.points if p.travel]
    assert len(set(knows)) == len(knows)
    held = [real.holds[k] for k in knows if k in real.holds]
    assert sorted(h.quest for hs in held for h in hs) == [1000111, 1000876]
    assert {n for n, _why in real.left_out} >= {41, 7, 2}


def test_the_areas_a_story_asks_for(real, cat):  # noqa: F811
    # its condition is written with other capitals: her_Seniavillage
    senia = next(a for a in real.areas if a.know == 1000352)
    assert not senia.dlc
    assert "the story checks" in real.holds[senia.know][0].why
    # what is held for a house without the DLC's tables is what they say
    names = {r[""]: k for k, r in M._records(
        M._Rows(cat, "knowledgeinfo").base, ())}
    rows = M._Rows(cat, "housingobjectinfo")
    base = {r["_unlockKnowledgeInfo"] for _k, r in M._records(
        rows.base, ("_unlockKnowledgeInfo",))}
    mine = {names[n] for n in M._FOR_A_HOUSE}
    assert not mine & base
    if rows.dlc is not None:
        more = {r["_unlockKnowledgeInfo"] for _k, r in M._records(
            rows.dlc, ("_unlockKnowledgeInfo",))} - base
        assert mine == more & {a.know for a in real.areas if not a.dlc}


def test_the_games_areas(real):
    free = [a for a in real.areas if a.know not in real.holds]
    assert len([a for a in free if not a.dlc]) == 884
    assert len([a for a in free if a.dlc]) in (0, 124)
    assert all(a.level in (1, 2) and a.name for a in real.areas)
    quests = {h.quest for a in real.areas
              for h in real.holds.get(a.know, ()) if h.quest}
    assert len(quests) == 4


def test_the_games_factions_and_places(real, cat):  # noqa: F811
    if not M.game_texts(cat, "knowledge.paloc")["knowledge.paloc"]:
        pytest.skip("this game folder has no names")
    of = {x.know: x for x in real.lore}
    assert len(of) == len(real.lore)
    rows = M._Rows(cat, "faction")
    mine = {r["_knowledgeInfo"] for t in filter(None, (rows.base, rows.dlc))
            for _k, r in M._records(t, ("_knowledgeInfo",))} - {0}
    assert len(mine) == (145 if rows.dlc else 134) and mine <= of.keys()
    assert all(of[k].level == 1 for k in mine)
    # Forgotten Watchtower: who holds it and who blocks it
    assert not {1001730, 1000780} & real.holds.keys()
    assert any(h.quest is None for h in real.holds[1002134])
    assert not of.keys() & ({a.know for a in real.areas}
                            | {p.know for p in real.points if p.travel})
    assert len([k for k in of if k not in mine]) > 350
    # what the map names, and the few that walking in isn't enough for
    areas = {a.know: a for a in real.areas}
    assert real.named.keys() <= of.keys() | areas.keys()
    assert set(real.named.values()) == {2}
    assert len(real.named.keys() & areas.keys()) > 700
    less = [a for k, a in areas.items() if a.level < real.named.get(k, 0)]
    assert len(less) in (0, 25) and all(a.dlc for a in less)


def test_the_games_shops(real, cat):  # noqa: F811
    """Nothing but the map asks for who has no entry in the codex, so
    nothing is lost by knowing them."""
    from cdumm.engine import journal_tables as J
    keys = {s.know for s in real.shops}
    assert len(keys) == len(real.shops) == 226
    assert not any(s.dlc for s in real.shops)
    assert not keys & (real.holds.keys() | real.counts.keys())
    asks = J._Knowledge(J._Loader(cat, lambda: False))
    asks._read_uses()
    for name in ("goals", "asked", "papers", "wanted", "counts", "counted",
                 "sold", "stops", "skills", "gates", "areas", "recipes",
                 "houses", "dyes", "icons"):
        assert not keys & set(getattr(asks, name)), name
    assert all(asks._sort(k, asks.knows[k], ()) == J.HIDDEN for k in keys)
    assert not any(lv["m8"] for k in keys
                   for lv in asks.knows[k]["_knowledgeLevelDataList"])


def test_the_games_regions(real):
    assert real.land is not None
    mask = real.without_dlc()
    share = sum(x.bit_count() for x in mask) / M.SIZE ** 2
    assert 0.7 < share < 0.85
    # a corner of the DLC's Crimson Desert, in a colour that the base game
    # has for a river on another bitmap
    at = sum(n for _c, n in real.land.runs[:[
        c for c, _n in real.land.runs].index(5)])
    assert real.land.at(at % M.SIZE, at // M.SIZE) == 5
    assert not mask[at >> 3] >> (at & 7) & 1
    assert real.away == {128, 158, 178, 199, 200}
    seen = Counter()
    for p in real.points:
        x, y = map(int, p.pixel)
        bit = y * M.SIZE + x
        seen[p.dlc, mask[bit >> 3] >> (bit & 7) & 1] += 1
    # a few of the game's own things are in regions the DLC made
    assert seen[False, 1] > 0.95 * seen[False, 0] + seen[False, 0]
    if real.dlc_colours:
        assert seen[True, 1] < 0.01 * seen[True, 0]


def test_the_games_names(real):
    names = {name for name, _picture in real.looks.values()}
    if names == {""}:
        pytest.skip("this game folder has no names")
    assert {"Abyss Nexus", "Treasure Chest", "Well"} <= names
    p = next(p for p in real.points if p.travel == "ground")
    assert real.region_at(*p.pixel)
