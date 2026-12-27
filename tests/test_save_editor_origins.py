"""Where the save editor says an item comes from, and what it does with one
that no shop sells and no list of loot has. With made-up tables."""
from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from cdumm.engine import item_origins as O
from cdumm.engine import save_items as I
from cdumm.engine import table_codec_206 as C
from cdumm.engine.mod_maker_data import LoadCancelled, changed_records
from cdumm.semantic import pabgb_types
from tests import save_editor_synthetic as Y
from tests.test_table_lazy_206 import FIELDS, _table

pytestmark = pytest.mark.save_editor

# ── reading the tables ─────────────────────────────────────────────────

SWORD, HAT, MASK, THEIRS, CAKE = 1001, 1002, 1003, 1004, 1005


def entry(item, tag=0):
    return {"flag": 1, "value": {"v": {"m0": item, "m1": {"tag": tag}}}}


def result(drops=0, item=0):
    return {"m0": {"m2": drops, "m3": item}}


def step(kind, condition=0, item=0):
    return {"m0": {"v": {"m0": struct.pack("<BQI", kind, 5, condition),
                         "m2": item}}}


class Game:
    """The tables a reader asks for: the base game's rows and the DLC's."""

    def __init__(self, monkeypatch):
        self.rows, self.more, self.broken = {}, {}, set()
        self.placed, self.asked = {None: [(1, 9)]}, []
        monkeypatch.setattr(O._Reader, "rows", lambda reader, *a, **how:
                            self.read(reader, *a, **how))
        monkeypatch.setattr(O, "_objects", lambda _c, where: [
            SimpleNamespace(gimmick=g, drop=d)
            for g, d in self.placed[where and where.name]])
        self.dlc = False

    def read(self, reader, stem, fields, **_how):
        game = self

        def rows(table):
            for k, r in table.get(stem, {}).items():
                yield k, dict.fromkeys(fields) | r
        if stem in self.broken:
            raise LookupError(stem)
        reader.counts = reader.wanted
        yield from rows(game.rows)
        if self.dlc:
            reader.counts = reader.theirs
            yield from rows(game.more)

    def __call__(self, tmp_path, sources=None, wanted=None):
        if self.dlc:
            (tmp_path / "dlc" / "one").mkdir(parents=True, exist_ok=True)
        items = {SWORD: "Beam_Sword", HAT: "Hat", MASK: "Mask",
                 THEIRS: "Bell", CAKE: "Cake"}
        lists = {50: "Item(1001,1,1,1);", 51: "Mixed", 52: "Mixed"}
        cat = SimpleNamespace(
            game_dir=tmp_path, has_dlc=self.dlc, entries=lambda kind: [
                SimpleNamespace(key=k, internal=n, dlc=k == THEIRS)
                for k, n in (items if kind == "items" else lists).items()])
        return O.read(cat, set(items) if wanted is None else wanted,
                      sources or {})


@pytest.fixture
def game(monkeypatch):
    return Game(monkeypatch)


def test_each_way_to_get_something(game, tmp_path):
    game.rows = {
        "missioninfo": {1: {"_resultDataList": [result(item=SWORD),
                                                result(drops=52)]}},
        "gimmickinfo": {
            1: {"_dropInfoDataList": {"flag": 1, "value": [
                {"m0": entry(MASK), "m1": 9}, {"m0": entry(CAKE), "m1": 8},
                {"m0": entry(THEIRS, tag=3), "m1": 9},
                {"m0": {"flag": 0}, "m1": 9}]}},
            2: {"_buyableDropItem": entry(HAT)},
            3: {"_convertItemInfo": THEIRS}, 4: {"_convertItemInfo": HAT}},
        "characterinfo": {7: {
            "_equipItemInfoList": {"v": [struct.pack("<IQ", CAKE, 1)]}}}}
    got = game(tmp_path, {HAT: {"Mixed"}})
    assert got.ways == {SWORD: {O.QUEST}, HAT: {O.QUEST, O.STAND, O.THING},
                        MASK: {O.WORLD}, CAKE: {O.CHEST, O.WORN},
                        THEIRS: {O.THING}}
    assert [got.way(k) for k in (SWORD, HAT, MASK, CAKE, THEIRS)] == [
        O.QUEST, O.QUEST, O.WORLD, O.CHEST, O.THING]
    assert got.way(4) == ""


def test_people_factions_and_purchases(game, tmp_path):
    n = struct.pack("<IB", 50, 1)
    game.rows = {
        "characterinfo": {7: {"_characterRewardDataList": {"v": {"v": [n]}}}},
        "factionnode": {3: {"_factionScheduleInfoList": [
            {"m10": {"m0": struct.pack("<I", 51)}}]}},
        "entitlementinfo": {4: {"_resultDropInfoList": [52]}}}
    got = game(tmp_path, {SWORD: {"Item(1001,1,1,1);"}, HAT: {"Mixed"}})
    assert got.ways == {SWORD: {O.PEOPLE}, HAT: {O.FACTION}}
    assert got.bought == {HAT}


def test_making_it_better_is_not_crafting_it(game, tmp_path):
    def recipe(*used, blocked=0):
        return {"_isBlocked": blocked, "_resultDropInfoList": [50],
                "_fixedMaterialDataList": [
                    struct.pack("<IQ", u, 1) for u in used]}
    sources = {SWORD: {"Item(1001,1,1,1);"}}
    for rows, ways in (((recipe(SWORD, HAT),), {}), ((recipe(),), {}),
                       ((recipe(HAT, blocked=1),), {}),
                       ((recipe(SWORD), recipe(HAT)), {SWORD: {O.CRAFT}})):
        game.rows = {"multichangeinfo": dict(enumerate(rows))}
        assert game(tmp_path, sources).ways == ways


def test_making_a_one_off_anew_is_not_where_it_comes_from(game, tmp_path):
    """One material and a knowledge that no item teaches."""
    def ways(knowledge, *used):
        game.rows = {
            "multichangeinfo": {1: {
                "_resultDropInfoList": [50], "_needKnowledgeInfo": knowledge,
                "_fixedMaterialDataList": [
                    struct.pack("<IQ", u, 1) for u in used]}},
            "iteminfo": {8: {"_inspectDataList": {"flag": 1, "value": [
                {"m8": 0}, {"m8": 70}]}}, 9: {"_inspectDataList": {
                    "flag": 0}}}}
        return game(tmp_path, {SWORD: {"Item(1001,1,1,1);"}}).ways
    crafted = {SWORD: {O.CRAFT}}
    assert ways(71, HAT) == {}
    assert ways(70, HAT) == ways(0, HAT) == ways(71, HAT, MASK) == crafted


def test_what_a_quest_waits_for(game, tmp_path):
    game.rows = {
        "conditioninfo": {
            5: {"_originalString": b"ItemKey(Beam_Sword)"},
            6: {"_originalString": b"CheckRain() && !CheckHaveItem(mask)"},
            8: {"_originalString": b"!CheckhaveItem(Bell, 2)"},
            7: {"_originalString": b"CheckHaveItem(Cake)"}},
        "missioninfo": {1: {"_challengeEventList": [
            step(0, 5), step(6, item=HAT), step(122, 7, CAKE)]}}}
    # handing a cake over goes just as well with one that is already there
    assert game(tmp_path).awaited == {SWORD, HAT, MASK, THEIRS}
    assert game(tmp_path, wanted={CAKE}).awaited == set()


def test_the_dlc_speaks_for_its_own_items(game, tmp_path):
    game.more = {"missioninfo": {1: {
        "_resultDataList": [result(item=SWORD), result(item=THEIRS)],
        "_challengeEventList": [step(0, item=HAT)]}},
        "gimmickinfo": {2: {"_dropInfoDataList": {"flag": 1, "value": [
            {"m0": entry(THEIRS), "m1": 3}, {"m0": entry(MASK), "m1": 3}]}}}}
    game.placed["one"] = [(2, 3)]
    assert game(tmp_path).ways == {}
    game.dlc = True
    got = game(tmp_path)
    assert got.ways == {THEIRS: {O.QUEST, O.WORLD}}
    assert got.awaited == {HAT}         # its quests can wait for any


def test_tables_that_cannot_be_read_say_nothing(game, tmp_path, monkeypatch):
    game.broken = {"factionnode"}
    assert game(tmp_path) is None
    game.broken = set()
    game.placed[None] = []
    assert game(tmp_path) is None

    def stop(*_a):
        raise LoadCancelled
    monkeypatch.setattr(O, "_objects", stop)
    with pytest.raises(LoadCancelled):
        game(tmp_path)


def _reader(monkeypatch, tables, **more):
    monkeypatch.setattr(O, "_peek_table",
                        lambda _g, _s, _r, dlc=False: tables[dlc])
    cat = SimpleNamespace(game_dir=None, _roots=[], has_dlc=True,
                          entries=lambda _k: [SimpleNamespace(
                              key=5, internal="x", dlc=True)])
    return O._Reader(cat, more.get("wanted", {5, 9}), more.get("lists", {}))


def test_which_records_are_read(monkeypatch):
    """Those left out to save time are those that say nothing."""
    body, header = _table()             # 101 has a 5 in _l, 103 a 9 in _d
    base = C.frame_table(body, header, FIELDS, 4)
    changed = bytearray(body)
    for k in (100, 101):
        at = base.field_span(base.record(k), 0)[0]
        changed[at] += 1
    more = C.frame_table(bytes(changed), header, FIELDS, 4)
    assert changed_records(more, base) == {100, 101}
    assert changed_records(base, base) == set()
    r = _reader(monkeypatch, {False: base, True: more})

    def read(**how):
        got = [[], []]
        for k, _r in r.rows("t", ("_l",), **how):
            got[r.counts is r.theirs].append(k)
        return got
    assert read(every=True) == [[100, 101, 102, 103], [100, 101]]
    assert read() == [[100, 101, 102, 103], [101]]
    assert read(items=True) == [[101], [101]]
    assert 103 in O._holding(base, {9}) and 103 not in O._holding(base, {5})
    r = _reader(monkeypatch, {False: base, True: more}, lists={5: {5}})
    assert read(lists=True) == [[101], [101]]
    assert read(naming={5}) == [[101], [101]]
    assert read(naming={9}) == [[103], [103]]       # changed or not
    # a copy that can't be read says nothing, and that is known
    r = _reader(monkeypatch, {False: base, True: None})
    assert read() == [[100, 101, 102, 103], []] and not r.found.dlc


def test_a_field_is_passed_as_far_as_it_is_read(monkeypatch):
    """The quick way over a value gives what reading it does, also when it
    is cut off or says something unknown."""
    monkeypatch.setitem(pabgb_types.SUBSTRUCT_DEFS, "t/flat",
                        [("a", "u8"), ("b", "[u16;3]")])
    monkeypatch.setitem(pabgb_types.SUBSTRUCT_DEFS, "t/deep",
                        [("a", "t/flat"), ("b", "CArray<t/kind>"),
                         ("c", "u32")])
    monkeypatch.setitem(pabgb_types.TAGGED_VARIANT_DEFS, "t/kind", {
        "discriminator": "u8", "fixed_prefix": [("p", "u16")],
        "variants": {0: "", 1: "CString", 2: "t/flat", 3: "t/deep"}})
    monkeypatch.setattr(C, "_WALKS", {})
    text = struct.pack("<I", 2) + b"hi"
    flat, deep = bytes(7), bytes(7) + struct.pack("<I", 3) + b"\0\1\1" \
        + b"\1\0\0" + text + b"\2\0\0" + bytes(7) + bytes(4)
    for desc, data in {
            "u32": bytes(4), "[u8;9]": bytes(9), "[t/flat;2]": bytes(14),
            "CString": text, "LocalizableString": bytes(9) + text,
            "COptional<u16>": b"\1\0\0", "COptional<CString>": b"\1" + text,
            "CArray<t/flat>": struct.pack("<I", 2) + bytes(14),
            "CArray<CString>": struct.pack("<I", 2) + text * 2,
            "t/flat": flat, "t/deep": deep, "t/kind": b"\3\0\0" + deep,
            "nobody/knows": b"\0"}.items():
        size, walk = C._walk(desc)
        for raw in (data, data + b"\0", b"\0" * 20, b"\xff" * 20,
                    *(data[:n] for n in range(len(data)))):
            want = pabgb_types.consume_bytes(desc, raw, 0, len(raw))
            got = size if size is not None else walk(raw, 0, len(raw))
            if got is not None and got > len(raw):
                got = None
            assert got == want, (desc, raw)
    assert C._walk("t/flat")[0] == 7 and C._walk("t/deep")[0] is None


# ── what is offered ────────────────────────────────────────────────────


def looks(**more):
    return {"_itemIconList": [{"m0": {"m0": 5}}], "_itemDesc": {"index": 7},
            "_prefabDataList": [1], "_gimmickInfo": 0, "_priceList": [1],
            "_itemMemo": b""} | more


ONE = 801


def offers(monkeypatch, ways=(), *, memo="", sources=(), awaited=(),
           bought=(), dlc=True, theirs=False, unread=False, dlc_sources=(),
           text=None, **look):
    """What becomes of one item that no shop sells."""
    name, internal, record = Y._record("Odd Blade", stack=1, levels=11)
    record |= looks(**look) | ({"_itemMemo": memo.encode()} if memo else {})
    row = {ONE: (name, internal, record)}

    class Catalog(Y.FakeCatalog):
        records = Y.FakeCatalog.records | ({} if theirs else row)
        more = Y.FakeCatalog.more | (row if theirs else {})

        def entries(self, kind):
            got = super().entries(kind)
            return got if not theirs else (*got, SimpleNamespace(
                key=ONE, internal=internal, dlc=True))

        def item_sources(self, dlc=False):
            got = super().item_sources(dlc)
            if dlc:
                return got | ({ONE: set(dlc_sources)} if dlc_sources else {})
            return got | {Y.SPOON: {"Store_Her"}, Y.GIFT: {"Store_Her"},
                          ONE: set(sources)}

        def item_text(self, number):
            return super().item_text(number) if text is None else text
    found = O.Origins({ONE: set(ways)}, set(awaited), set(bought), dlc)
    asked = []

    def read(_catalog, wanted, _sources):
        asked.append(wanted)
        return None if unread else found
    monkeypatch.setattr(O, "read", read)
    known = I._read_offers(Catalog())
    assert asked == [{ONE}]
    return known.items.get(ONE) or known.whys[ONE]


@pytest.mark.parametrize(("way", "said"), [
    (O.QUEST, "A quest gives this."), (O.WORLD, "Found in the world."),
    (O.CRAFT, "Crafted."), (O.STAND, "stand"), (O.FACTION, "faction"),
    (O.PEOPLE, "People")])
def test_what_normal_play_gives_is_offered(monkeypatch, way, said):
    got = offers(monkeypatch, [way, O.WORN])
    assert said in got.origin and not got.warning
    assert got.refine == 10


@pytest.mark.parametrize(("ways", "sources", "said"), [
    ([O.WORN], [], "someone in the game wears"),
    ([O.CHEST, O.WORN], [], "a chest"), ([O.THING], [], "to pick up"),
    ([], [f"Item({ONE},1,1,1);"], "looks finished")])
def test_a_finished_one_nothing_gives_has_a_warning(monkeypatch, ways,
                                                    sources, said):
    got = offers(monkeypatch, ways, sources=sources)
    assert got.warning.startswith("Careful: ") and said in got.warning
    assert not got.origin and got.careful == "unknown origin"


@pytest.mark.parametrize(("how", "said"), [
    ({}, "gives or uses this"),
    ({"unread": True}, "no shop"),
    ({"ways": [O.WORN], "theirs": True, "dlc": False}, "no shop"),
    ({"ways": [O.QUEST], "bought": [ONE]}, "promotion"),
    ({"ways": [O.QUEST], "sources": ["Drops_Reward_DLC01_1"]}, "promotion"),
    ({"ways": [O.WORN], "memo": "트위치 보상"}, "promotion"),
    ({"ways": [O.QUEST], "awaited": [ONE]}, "get stuck"),
    ({"ways": [O.CRAFT], "memo": "미니 게임용 - 제작 가능하거나 지급하면 안됨"},
     "aren't meant to have"),
    ({"ways": [O.QUEST], "memo": "사막 표지석 퀘스트용"}, "a quest item"),
    ({"ways": [O.THING], "memo": "DLC 보상 - 퀘스트 아이템"}, "a quest item"),
    ({"ways": [O.WORN], "memo": "테스트 장비"}, "a test"),
    ({"ways": [O.CHEST], "memo": "(프리팹 데이터 수정 필요)"}, "unfinished or"),
    ({"ways": [O.WORN], "memo": "투구 노출용 특수 아이템"}, "for show"),
    ({"ways": [O.THING], "memo": "연출용 폭탄"}, "for show"),
    ({"ways": [O.WORN], "memo": "투명무기- 양손검"}, "for show"),
    ({"ways": [O.WORN], "memo": "소환수용 방패 / 드랍X"}, "creatures"),
    ({"ways": [O.THING], "memo": "기믹 연결 가구 / 하우징 외 사용 X"}, "house"),
    ({"ways": [O.WORN], "memo": "몬스터 전용 장비"}, "creatures"),
    ({"ways": [O.WORN], "memo": "보스 머스칸 전용"}, "creatures"),
    ({"ways": [O.WORN], "_itemIconList": []}, "unfinished"),
    ({"ways": [O.WORN], "_itemIconList": [{"m0": {"m0": I._NO_TEXT}}]},
     "unfinished"),
    ({"ways": [O.WORN], "_itemDesc": {"index": 0}}, "unfinished"),
    ({"ways": [O.WORN], "text": " "}, "unfinished"),
    ({"ways": [O.CHEST], "_prefabDataList": []}, "unfinished"),
    ({"ways": [O.CHEST], "_priceList": []}, "unfinished")])
def test_the_others_are_refused(monkeypatch, how, said):
    got = offers(monkeypatch, **how)
    assert isinstance(got, str) and said in got


def test_a_test_piece_that_is_crafted_is_offered(monkeypatch):
    """The same note stands on things that shops sell."""
    assert offers(monkeypatch, [O.CRAFT], memo="테스트 장비").origin
    assert offers(monkeypatch, [O.WORN], theirs=True).dlc
    # and what others use can come to you
    assert offers(monkeypatch, [O.WORN], memo="도구 / npc용").warning
    # a name or a picture that was still to come is there by now
    assert offers(monkeypatch, [O.CHEST], memo="아이템 아이콘 추가 필요").warning


def test_a_base_item_that_only_the_dlc_gives(monkeypatch):
    got = offers(monkeypatch, [O.THING], dlc_sources=["DropSet_Boss"])
    assert got.origin == "Charting the Unknown gives this."
    assert not got.warning and got.dlc      # so only its owners can add it
    got = offers(monkeypatch, [O.THING], dlc_sources=["Purchase_Reward_2"])
    assert got.warning and not got.origin and not got.dlc
    got = offers(monkeypatch, [O.QUEST], dlc_sources=["DropSet_Boss"])
    assert got.origin == "A quest gives this." and not got.dlc
    # without the DLC's files nothing says that but the list of them
    monkeypatch.setattr(I, "_DLC_GIVES", {ONE})
    got = offers(monkeypatch, [O.THING])
    assert got.origin == "Charting the Unknown gives this." and got.dlc


# ── broken pieces ──────────────────────────────────────────────────────


def test_a_broken_piece_says_so(monkeypatch):
    """The text that many pieces with nothing but zeros share."""
    def numbers(n):
        return {"flag": 1, "value": [{"m0": {"m0": 0, "m1": {
            "m2": [struct.pack("<Iq", 1000002, n)]}}}]}

    def piece(text, n=0):
        name, internal, r = Y._record(f"Piece {text}", stack=1, levels=1)
        return name, internal, r | looks(_itemDesc={"index": text},
                                         _enchantDataList=numbers(n))
    # 40 broken ones, of which one has a number; 40 with one text that do
    # something; and 40 packs, each with a text of its own
    worn = {2000 + i: piece(5, i == 3) for i in range(40)} \
        | {2100 + i: piece(6, 9) for i in range(40)} \
        | {2200 + i: piece(100 + i) for i in range(40)}
    looted, quest = 2001, 2002

    class Catalog(Y.FakeCatalog):
        records = Y.FakeCatalog.records | worn

        def item_sources(self, dlc=False):
            return super().item_sources(dlc) | {
                k: {"Drop"} if k == looted else set() for k in worn}
    monkeypatch.setattr(O, "read", lambda _c, wanted, _s: O.Origins(
        {k: {O.QUEST if k == quest else O.WORN} for k in wanted}))
    known = I._read_offers(Catalog())
    for k in range(2000, 2040):
        o = known.items.get(k)
        if k in (looted, quest):
            assert "can't be worn" in o.warning.replace("It ", "")
            assert o.careful == "can't be worn"
            assert bool(o.origin) == (k == quest)
        else:
            assert o is None and "broken" in known.whys[k]
    for k in (*range(2100, 2140), *range(2200, 2240)):
        assert known.items[k].careful == "unknown origin"
