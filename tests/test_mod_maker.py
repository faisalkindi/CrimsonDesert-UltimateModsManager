"""The mod maker's data side (``mod_maker_data`` and ``mod_maker``) without
a game: names, typed numbers, the draft and its file, and the Format 3 it
writes. ``test_mod_maker_game`` runs the same things on the real tables."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.engine.format3_handler import parse_format3_mod_targets
from cdumm.i18n import tr

ITEM_NAMES = {1: ("Money_Copper", "Copper"), 10: ("Arrow_Normal", "Arrow"),
              11: ("Food_Bread", "Bread"), 12: ("Food_Wine", "Wine"),
              13: ("Test_Thing", "")}
#: only the DLC has these
DLC_ITEMS = {20: ("DLC_Lamp", "Lamp"), 21: ("DLC_Bench", "Bench")}
SHOP, BOTH_SHOP, EMPTY_SHOP = 100, 101, 102
WIDER_SHOP, DLC_SHOP = 103, 104
LOOT, ONE_DROP, TWINS, SWAPPED = 200, 201, 202, 203
DLC_LOOT = 204


def stock(item: int, n: int, side: str = D.BUY, tag: int = 0) -> D.Row:
    return D.Row(tag, item, side, {"stock": n})


def drop(item: int, rate: int, lo: int = 1, hi: int = 1, tag: int = 0
         ) -> D.Row:
    return D.Row(tag, item, "", {"rate": rate, "fewest": lo, "most": hi})


ROWS = {
    (D.SHOPS, SHOP): [stock(10, 50), stock(11, 5),
                      stock(12, D.NO_NUMBER), stock(13, 9, tag=9),
                      stock(11, D.NO_NUMBER, D.SELL)],
    (D.SHOPS, BOTH_SHOP): [stock(10, 5, D.BOTH)],
    (D.SHOPS, EMPTY_SHOP): [],
    (D.SHOPS, WIDER_SHOP): [stock(10, 5), stock(12, 6), stock(11, 7),
                            stock(12, 8)],
    (D.LOOT, LOOT): [drop(1, 700_000, 1, 5), drop(10, 125_000),
                     drop(77, 50_000, -4, -2, tag=7),
                     drop(88, 50_000, tag=1)],
    (D.LOOT, ONE_DROP): [drop(10, 1_000_000)],
    (D.LOOT, TWINS): [drop(10, 100_000), drop(11, 200_000),
                      drop(10, 300_000, 2, 3)],
}
#: the DLC copies' records
DLC_ROWS = {
    (D.SHOPS, WIDER_SHOP): [stock(20, 1), stock(10, 5), stock(12, 6),
                            stock(20, 2), stock(11, 7), stock(12, 8),
                            stock(12, 9)],
    (D.SHOPS, DLC_SHOP): [stock(10, 3), stock(20, 4)],
    (D.LOOT, ONE_DROP): [drop(10, 1_000_000)],
    (D.LOOT, DLC_LOOT): [drop(10, 1_000), drop(20, 2_000)],
}
THINGS = {"gimmickinfo": {13: "gimmick_Oak_Table_01"},
          "characterinfo": {77: "Animal_Bear_Wild_1", 88: "Nhm_Adult_2"}}
TEXTS = {"gimmick.paloc": {13 << 32 | 0x200: "Oak  Table"},
         "character.paloc": {77 << 32 | 0x30: "[EMPTY]"}}
ITEM = {"stack": 100, "durability": D.NO_DURABILITY, "charges": 1,
        "cooldown": 1500, "price:1": 5, "_isDyeable": 0,
        "_respawnTimeSeconds": (1 << 64) - 1}


class FakeLazy:
    """A table (or its DLC copy) that only knows which records it holds."""

    def __init__(self, stem: str, keys, dlc: str | None = None) -> None:
        self.stem, self.dlc, self.keys = stem, dlc, set(keys)
        self.table = self

    def has(self, key: int) -> bool:
        return key in self.keys


class FakeCatalog(D.Catalog):
    def __init__(self, dlc: bool = True) -> None:
        self.game_dir = Path("nowhere")
        self._lock = threading.RLock()
        self._models = {}
        self._thing_names, self._texts = THINGS, TEXTS
        self._thing_pictures = {}
        self._entries = {
            D.ITEMS: tuple(
                D.Entry(D.ITEMS, k, title or D.tidy(internal), internal, k,
                        f"{title}\n{internal}".casefold(), k in DLC_ITEMS)
                for k, (internal, title) in (
                    ITEM_NAMES | (DLC_ITEMS if dlc else {})).items()),
            D.SHOPS: tuple(
                D.Entry(D.SHOPS, k, D.shop_title(n), n, None,
                        n.casefold() + "\ndlc" * (k == DLC_SHOP),
                        k == DLC_SHOP)
                for k, n in ((SHOP, "Store_Her_General"),
                             (BOTH_SHOP, "Store_Camp"),
                             (EMPTY_SHOP, "Store_Empty"),
                             (WIDER_SHOP, "Store_Wider"),
                             (DLC_SHOP, "Store_New"))
                if dlc or k != DLC_SHOP),
            D.LOOT: tuple(
                D.Entry(D.LOOT, k, D.loot_title(n, lambda _t: None), n, None,
                        n.casefold(), k == DLC_LOOT)
                for k, n in ((LOOT, "DropSet_Character_Priest"),
                             (ONE_DROP, "DropSet_One"),
                             (TWINS, "DropSet_Twins"),
                             (DLC_LOOT, "DropSet_New"))
                if dlc or k != DLC_LOOT),
        }
        self._by_key = {k: {e.key: e for e in v}
                        for k, v in self._entries.items()}
        self._simple = (
            D._SimpleField("_isDyeable", "Is dyeable", "switch", 0, 1, None),
            D._SimpleField("_respawnTimeSeconds", "Respawn time seconds",
                           "number", 0, 600, (1 << 64) - 1))
        self.tables = {s: FakeLazy(s, [k for kk, k in ROWS if kk == kind]
                                   if kind != D.ITEMS else ITEM_NAMES)
                       for kind, s in D.STEMS.items()}
        self._dlc = {s: [(FakeLazy(
            s, [k for kk, k in DLC_ROWS if kk == kind]
            if kind != D.ITEMS else DLC_ITEMS, "dlc_01"), b"")]
            for kind, s in D.STEMS.items()} if dlc else {}

    def item_values(self, table, key):
        return dict(ITEM)


def fake_rows(kind, lz, _table, key):
    return (DLC_ROWS if lz.dlc else ROWS)[(kind, key)]


@pytest.fixture
def cat(monkeypatch) -> FakeCatalog:
    monkeypatch.setattr(D, "table_rows", fake_rows)
    return FakeCatalog()


@pytest.fixture
def draft(cat) -> M.Draft:
    return M.Draft(cat)


def texts(draft: M.Draft) -> list[str]:
    return [c.text for c in draft.changes()]


def intents(draft: M.Draft) -> list[dict]:
    mod = M.to_format3(draft, "Test")
    return [{k: v for k, v in i.items() if k not in ("entry", "key")}
            for t in mod["targets"] for i in t["intents"]]


# ── names ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "said"), [
    ("Store_Her_Equipment", "Hernand Equipment"),
    ("Store_Tash_Weapon", "Tash Weapon"),
    ("Store_Her", "Her"),
])
def test_shop_names(name, said):
    assert D.shop_title(name) == said


@pytest.mark.parametrize(("name", "said"), [
    ("DropSet_Character_Priest", "Priest"),
    ("DropSet_Faction_Gorthak", "Faction Gorthak"),
    ("Item(10,5,1,1);", "Arrow"),
    ("Item(Food_Bread, 3)", "Bread"),
    ("Item(10,1);Item(11,1);", "Arrow + Bread"),
    ("Item(99,1);", "Item: 99"),
    ("Knowledge(Knowledge_Grey_Fur)", "Knowledge: Grey Fur"),
    ("Something_Else2", "Something Else 2"),
])
def test_drop_list_names(name, said):
    known = {"10": "Arrow", "Food_Bread": "Bread", "11": "Bread"}
    assert D.loot_title(name, known.get) == said


def test_field_names_are_only_spaced_out():
    assert D.tidy_field("_isBlockedStoreSell") == "Is blocked store sell"
    assert D.tidy_field("_enableAlertSystemToUI") == "Enable alert system to UI"


def test_search_takes_both_names_and_every_word(cat):
    def found(text):
        return [e.key for e in cat.search(D.ITEMS, text)]
    assert found("BREAD") == [11]
    assert found("food") == [11, 12]
    assert found("food wine") == [12]
    assert found("zzz") == []
    assert len(found("  ")) == len(ITEM_NAMES) + len(DLC_ITEMS)


# ── typed numbers ───────────────────────────────────────────────────


@pytest.fixture
def rate(cat) -> D.Setting:
    m = cat.record(D.LOOT, LOOT)
    return m.setting("0:1", "rate")


@pytest.mark.parametrize(("typed", "stored"), [
    ("70", 700_000), ("12.5", 125_000), ("12,5", 125_000), ("0.0001", 1),
    ("100 %", 1_000_000), (" 0 ", 0), (".5", 5_000), ("7.", 70_000),
])
def test_a_rate_is_typed_in_percent(rate, typed, stored):
    assert D.parse_text(rate, typed) == stored


@pytest.mark.parametrize("typed", [
    "", "abc", "101", "-1", "1e2", "nan", "0.00001", "1 2", "0x10",
    "\u0661", "9" * 50])
def test_a_bad_rate_is_refused_in_words(rate, typed):
    with pytest.raises(D.BadValue) as e:
        D.parse_text(rate, typed)
    assert str(e.value).startswith("Drop rate ")


def test_whole_numbers(cat):
    s = cat.record(D.ITEMS, 10).setting("item", "stack")
    assert D.parse_text(s, "1,234") == 1234
    assert D.parse_text(s, "12 345") == 12345
    assert D.parse_text(s, "5.0") == 5
    with pytest.raises(D.BadValue, match="whole number from 1 to 999,999"):
        D.parse_text(s, "5.5")
    with pytest.raises(D.BadValue):
        D.parse_text(s, "1000000")


def test_a_value_the_game_has_is_always_within_the_limits():
    s = D._setting("stack", "Biggest stack", 9 * 10**18, 1, D.STACK_MAX)
    assert D.parse_text(s, str(9 * 10**18)) == 9 * 10**18


def test_not_set_and_switches(cat):
    m = cat.record(D.ITEMS, 10)
    respawn = m.setting("item", "_respawnTimeSeconds")
    assert respawn.text == "Not set"
    assert D.parse_text(respawn, "not set") == (1 << 64) - 1
    assert D.parse_text(respawn, "30") == 30
    dye = m.setting("item", "_isDyeable")
    assert (dye.kind, dye.text) == ("switch", "Off")
    assert D.parse_text(dye, "on") == 1
    with pytest.raises(D.BadValue):
        D.parse_text(dye, "2")


# ── records ─────────────────────────────────────────────────────────


def test_an_items_cards(cat):
    m = cat.record(D.ITEMS, 10)
    assert [(s.label, s.text) for s in m.cards[0].settings] == [
        ("Biggest stack", "100"), ("Cooldown", "1.5"),
        ("Price in Copper", "5")]
    assert not m.can_add


def test_a_shops_cards_are_honest(cat):
    m = cat.record(D.SHOPS, SHOP)
    assert [s.title for s in m.sections] == [
        "What this shop sells", "What this shop buys from you"]
    arrow, bread, wine, thing = m.sections[0].cards
    assert (arrow.title, arrow.settings[0].text) == ("Arrow", "50")
    assert wine.settings[0].text == "Not set"
    # 13 is an item's key too, but this row isn't one
    assert (thing.title, thing.subtitle, thing.internal, thing.item_key) \
        == ("Oak Table", "Placed object", "gimmick_Oak_Table_01", None)
    sold = m.sections[1].cards[0]
    assert (sold.title, sold.settings) == ("Bread", ())
    assert bread.id != sold.id


def test_drops_cards(cat):
    m = cat.record(D.LOOT, LOOT)
    assert [len(c.settings) for c in m.cards] == [3, 3, 3, 1]
    assert m.cards[2].setting("fewest").value == -4
    assert m.notes
    assert "isn't known" in m.notes[0]


def test_an_empty_shop_can_be_added_to(cat, draft):
    m = cat.record(D.SHOPS, EMPTY_SHOP)
    assert m.can_add
    assert [s.cards for s in m.sections] == [()]
    draft.add(D.SHOPS, EMPTY_SHOP, 10)
    assert [c.title for c in draft.view(D.SHOPS, EMPTY_SHOP).cards] == [
        "Arrow"]


@pytest.mark.parametrize(("tag", "key", "said"), [
    # the game's own name, a placeholder, no name at all
    (9, 13, ("Oak Table", "Placed object", "gimmick_Oak_Table_01")),
    (3, 77, ("Animal Bear Wild 1", "Character, animal or mount",
             "Animal_Bear_Wild_1")),
    (7, 88, ("Nhm Adult 2", "Friendship", "Nhm_Adult_2")),
    (15, 0, ("Affinity", "The game names no character here", "")),
    (9, 14, ("Not an item", "Something else (type 9, number 14)", "")),
    (16, 0, ("Not an item", "Something else (type 16, number 0)", ""))])
def test_what_isnt_an_item_has_a_name_too(cat, tag, key, said):
    assert cat.thing(tag, key) == said


def test_a_knowledges_name_is_found_by_its_internal_name(cat):
    # measured on 2.07.03: every named knowledge's string is numbered so
    number = D._name_hash("Knowledge_Rhett")
    cat._thing_names = {"knowledgeinfo": {5: "Knowledge_Rhett"}}
    cat._texts = {"knowledge.paloc": {number << 32 | 0x490: "Rhett"}}
    assert cat.thing(4, 5) == ("Rhett", "Knowledge", "Knowledge_Rhett")
    cat._texts = {}
    assert cat.thing(4, 5)[0] == "Rhett"        # tidied


# ── what only comes with the DLC ────────────────────────────────────


def test_a_record_the_dlc_has_too_is_shown_as_the_dlc_has_it(cat):
    m = cat.record(D.SHOPS, WIDER_SHOP)
    assert [(c.id, c.dlc, c.index, c.base_index) for c in m.cards] == [
        ("0:20:buy", True, 0, None), ("0:10:buy", False, 1, 0),
        ("0:12:buy", False, 2, 1), ("0:20:buy#2", True, 3, None),
        ("0:11:buy", False, 4, 2), ("0:12:buy#2", False, 5, 3),
        ("0:12:buy#3", True, 6, None)]
    assert (m.in_base, m.in_dlc, m.dlc) == (True, True, False)
    assert "marked DLC" in m.notes[0]
    new = cat.record(D.SHOPS, DLC_SHOP)
    assert new.dlc and "comes with the DLC" in new.notes[0]
    # in a shop of the DLC only its own items are marked
    assert [c.dlc for c in new.cards] == [False, True]
    assert cat.record(D.ITEMS, 20).dlc
    assert cat.record(D.LOOT, ONE_DROP).notes == (D.rate_note(),)
    assert not cat.record(D.SHOPS, SHOP).in_dlc
    assert [e.key for e in cat.search(D.SHOPS, "dlc")] == [DLC_SHOP]


def test_without_the_dlc_nothing_of_it_is_shown(monkeypatch):
    monkeypatch.setattr(D, "table_rows", fake_rows)
    cat = FakeCatalog(dlc=False)
    assert not cat.has_dlc
    assert not any(cat.dlc_count(k) for k in D.KINDS)
    m = cat.record(D.SHOPS, WIDER_SHOP)
    assert [c.raw_key for c in m.cards] == [10, 12, 11, 12]
    assert not m.notes and not any(c.dlc for c in m.cards)
    d = M.Draft(cat)
    d.set(D.SHOPS, WIDER_SHOP, "0:12:buy#2", "stock", 9)
    assert intents(d)[0]["where"]["index"] == 3


def test_a_change_goes_to_the_rows_of_the_copy_that_has_it(draft):
    at = (D.SHOPS, WIDER_SHOP)
    for card, n in (("0:20:buy#2", 30), ("0:12:buy#2", 31),
                    ("0:12:buy#3", 32), ("0:11:buy", 33)):
        draft.set(*at, card, "stock", n)
    side = {"flag_b": 0, "flag_c": 1}
    # an index counts the rows of the base table, or of the DLC's copy
    assert [i["where"] for i in intents(draft)] == [
        {"item_key": 20, **side, "index": 3, "dlc": True},
        {"item_key": 12, **side, "index": 3},
        {"item_key": 12, **side, "index": 6, "dlc": True},
        {"item_key": 11, **side}]


def test_a_removal_moves_the_rows_behind_it_up_in_each_copy(draft):
    for card in ("0:20:buy", "0:12:buy", "0:20:buy#2", "0:12:buy#3"):
        draft.remove(D.SHOPS, WIDER_SHOP, card)
    assert [(i["where"]["index"], i["where"].get("dlc", False))
            for i in intents(draft)] == [(6, True), (3, True), (1, False),
                                         (0, True)]


def test_changes_to_what_only_the_dlc_has_need_no_mark(draft):
    draft.set(D.SHOPS, DLC_SHOP, "0:20:buy", "stock", 9)
    draft.remove(D.LOOT, DLC_LOOT, "0:20")
    draft.set(D.ITEMS, 20, "item", "stack", 9)
    assert not any("dlc" in i.get("where", {}) for i in intents(draft))
    assert len(intents(draft)) == 3


def test_adding_a_dlc_item(draft):
    assert draft.add(D.SHOPS, WIDER_SHOP, 21) == "+21"
    assert draft.view(D.SHOPS, WIDER_SHOP).card("+21").dlc
    draft.add(D.LOOT, DLC_LOOT, 21)
    draft.add(D.SHOPS, DLC_SHOP, 21)
    with pytest.raises(D.BadValue, match="isn't in the DLC's data"):
        draft.add(D.SHOPS, SHOP, 21)
    with pytest.raises(D.BadValue, match="already sells Lamp"):
        draft.add(D.SHOPS, WIDER_SHOP, 20)
    assert len(draft) == 3


def test_the_first_dlc_thing_brings_the_note_about_it(draft):
    """Where the shop or list had nothing marked DLC, too."""
    draft.add(D.LOOT, ONE_DROP, 11)
    assert draft.view(D.LOOT, ONE_DROP).notes == (D.rate_note(),)
    draft.add(D.LOOT, ONE_DROP, 20)
    rate, note = draft.view(D.LOOT, ONE_DROP).notes
    assert rate == D.rate_note()
    assert note == ("1 of the 3 things here comes with the DLC and is marked "
                    "DLC. Changes to it do nothing for players without the "
                    "DLC.")
    # where some are marked already it counts the new one in
    [note] = draft.view(D.SHOPS, WIDER_SHOP).notes
    assert note.startswith("3 of the 7 things here come with the DLC")
    draft.add(D.SHOPS, WIDER_SHOP, 21)
    [note] = draft.view(D.SHOPS, WIDER_SHOP).notes
    assert note.startswith("4 of the 8 things here come with the DLC")
    # all of it comes with the DLC
    draft.add(D.SHOPS, DLC_SHOP, 21)
    assert draft.view(D.SHOPS, DLC_SHOP).notes == draft.catalog.record(
        D.SHOPS, DLC_SHOP).notes


def test_things_with_the_same_name_are_told_apart(cat, draft):
    cat.item_title = lambda key: "Map" if key in (10, 11) else "Other"
    draft.set(D.SHOPS, SHOP, "0:10:buy", "stock", 9)
    draft.set(D.SHOPS, SHOP, "0:11:buy", "stock", 9)
    draft.set(D.SHOPS, SHOP, "0:12:buy", "stock", 9)
    names = {k: cat.entry(D.ITEMS, k).internal for k in (10, 11)}
    said = texts(draft)
    assert f", Map ({names[10]}): " in said[0]
    assert f", Map ({names[11]}): " in said[1]
    assert ", Other: " in said[2]


def test_a_dlc_item_in_place_of_the_only_drop_changes_the_dlc_alone(draft):
    draft.remove(D.LOOT, ONE_DROP, "0:10")
    draft.add(D.LOOT, ONE_DROP, 20)
    [i] = intents(draft)
    assert (i["op"], i["where"]) == ("list_set", {"item_key": 10,
                                                  "dlc": True})
    [_swap, warning] = M._swap_warnings(draft, M._build(draft)[0])
    assert "for players without the DLC nothing changes" in warning


def test_an_old_draft_that_added_what_the_dlc_has(cat):
    """Before the DLC's rows were shown, one could be added a second
    time: now it is the DLC's row with that number."""
    old = {"version": 1, "name": "", "edits": [
        {"what": "add", "kind": "shops", "key": WIDER_SHOP, "card": "+20",
         "item": 20, "side": "buy", "values": {"stock": 44}, "text": ""},
        {"what": "set", "kind": "shops", "key": WIDER_SHOP,
         "card": "0:12:buy#2", "name": "stock", "value": 45}]}
    d = M.Draft.from_json(cat, old)
    assert not d.problem
    assert [c.id for c in d.changes()] == [
        f"shops/{WIDER_SHOP}/0:20:buy/stock",
        f"shops/{WIDER_SHOP}/0:12:buy#2/stock"]
    assert M.Draft.from_json(cat, d.to_json()).to_json() == d.to_json()


# ── the draft ───────────────────────────────────────────────────────


def test_set_undo_and_back_to_the_original(draft):
    draft.set_text(D.SHOPS, SHOP, "0:10:buy", "stock", "200")
    assert texts(draft) == ["Hernand General, Arrow: in stock 50 \u2192 200"]
    card = draft.view(D.SHOPS, SHOP).card("0:10:buy")
    assert card.changed
    assert card.setting("stock").original == 50
    assert draft.changed_keys(D.SHOPS) == {SHOP}
    draft.set(D.SHOPS, SHOP, "0:10:buy", "stock", 50)
    assert len(draft) == 0
    draft.set(D.SHOPS, SHOP, "0:10:buy", "stock", 51)
    draft.undo(draft.changes()[0].id)
    assert not draft.view(D.SHOPS, SHOP).card("0:10:buy").changed


def test_a_refused_value_changes_nothing(draft):
    with pytest.raises(D.BadValue):
        draft.set_text(D.SHOPS, SHOP, "0:10:buy", "stock", "0")
    with pytest.raises(D.MakerError):
        draft.set(D.SHOPS, SHOP, "nothing", "stock", 5)
    assert len(draft) == 0


def test_steps_stop_at_the_limits(draft):
    at = (D.SHOPS, SHOP, "0:11:buy", "stock")
    draft.step(*at, -10)
    assert draft.view(*at[:2]).setting(*at[2:]).value == 1
    none = (D.SHOPS, SHOP, "0:12:buy", "stock")
    draft.step(*none, 1)
    assert draft.view(*none[:2]).setting(*none[2:]).value == 1
    draft.step(D.LOOT, LOOT, "0:1", "rate", 1)
    assert draft.view(D.LOOT, LOOT).setting("0:1", "rate").text == "75"


def test_fewest_and_most_move_each_other(draft):
    draft.set(D.LOOT, LOOT, "0:10", "fewest", 4)
    v = draft.view(D.LOOT, LOOT).card("0:10")
    assert (v.setting("fewest").value, v.setting("most").value) == (4, 4)
    draft.set(D.LOOT, LOOT, "0:10", "most", 1)
    assert len(draft) == 0
    draft.set(D.LOOT, LOOT, "0:1", "fewest", 3)
    assert texts(draft) == ["Priest, Copper: fewest 1 \u2192 3"]


def test_removing_hides_the_other_edits_and_undo_brings_them_back(draft):
    draft.set(D.SHOPS, SHOP, "0:10:buy", "stock", 7)
    draft.remove(D.SHOPS, SHOP, "0:10:buy")
    assert texts(draft) == ["Hernand General, Arrow: removed"]
    assert draft.view(D.SHOPS, SHOP).card("0:10:buy").removed
    draft.undo(draft.changes()[0].id)
    assert texts(draft) == ["Hernand General, Arrow: in stock 50 \u2192 7"]


def test_adding(draft):
    new = draft.add(D.SHOPS, SHOP, 1)
    card = draft.view(D.SHOPS, SHOP).card(new)
    assert card.added
    assert card.side == D.BUY
    draft.set(D.SHOPS, SHOP, new, "stock", 30)
    assert texts(draft) == ["Hernand General, Copper: added, 30 in stock"]
    draft.remove(D.SHOPS, SHOP, new)
    assert len(draft) == 0


def test_adding_what_is_there(draft):
    with pytest.raises(D.BadValue, match="already sells Arrow"):
        draft.add(D.SHOPS, SHOP, 10)
    with pytest.raises(D.BadValue, match="already drops Arrow"):
        draft.add(D.LOOT, LOOT, 10)
    with pytest.raises(D.MakerError):
        draft.add(D.SHOPS, SHOP, 999)
    with pytest.raises(D.MakerError):
        draft.add(D.ITEMS, 10, 11)
    # a removed one is put back, with its stock
    draft.remove(D.SHOPS, SHOP, "0:10:buy")
    assert draft.add(D.SHOPS, SHOP, 10) == "0:10:buy"
    assert len(draft) == 0


def test_adding_under_a_number_that_isnt_an_item(draft):
    with pytest.raises(D.BadValue, match="something else"):
        draft.add(D.SHOPS, SHOP, 13)
    draft.remove(D.SHOPS, SHOP, "9:13:buy")
    assert draft.add(D.SHOPS, SHOP, 13) == "+13"


def test_a_shop_that_buys_back_everything_gets_rows_like_its_own(draft):
    draft.add(D.SHOPS, BOTH_SHOP, 11)
    new = intents(draft)[0]["new"]
    assert (new["flag_b"], new["flag_c"]) == (1, 1)


def test_the_same_drop_twice_has_two_cards(draft):
    m = draft.view(D.LOOT, TWINS)
    assert [c.id for c in m.cards] == ["0:10", "0:11", "0:10#2"]
    draft.set(D.LOOT, TWINS, "0:10#2", "rate", 1)
    assert texts(draft) == ["Twins, Arrow (2): drop rate 30 \u2192 0.0001%"]
    assert intents(draft) == [
        {"op": "list_set", "field": "_list",
         "where": {"item_key": 10, "index": 2}, "new": {"rates": 1}}]


def test_a_copy_stands_alone(draft):
    new = draft.add(D.SHOPS, SHOP, 1)
    other = draft.copy()
    other.set(D.SHOPS, SHOP, new, "stock", 9)
    assert draft.view(D.SHOPS, SHOP).setting(new, "stock").value == 1
    draft.discard()
    assert len(other) == 1


# ── Format 3 ────────────────────────────────────────────────────────


def test_one_mod_holds_all_three(draft, tmp_path):
    draft.set(D.ITEMS, 10, "item", "stack", 999)
    draft.set(D.ITEMS, 10, "item", "price:1", 6)
    draft.set(D.ITEMS, 10, "item", "cooldown", 0)
    draft.set(D.ITEMS, 10, "item", "_isDyeable", 1)
    draft.add(D.LOOT, LOOT, 11)
    draft.set(D.SHOPS, SHOP, "0:10:buy", "stock", 60)
    mod = M.to_format3(draft, "  My   mod ")
    assert mod["modinfo"]["title"] == "My mod"
    assert [t["file"] for t in mod["targets"]] == [
        "iteminfo.pabgb", "storeinfo.pabgb", "dropsetinfo.pabgb"]
    f = tmp_path / "m.json"
    f.write_text(json.dumps(mod), encoding="utf-8")
    parsed = parse_format3_mod_targets(f)
    assert [(t, len(i)) for t, i in parsed] == [
        ("iteminfo.pabgb", 4), ("storeinfo.pabgb", 1), ("dropsetinfo.pabgb", 1)]
    assert intents(draft)[:4] == [
        {"op": "set", "field": "_maxStackCount", "new": 999},
        {"op": "list_set", "field": "_priceList", "where": {"key": 1},
         "new": {"price.price": 6}},
        {"op": "set", "field": "cooltime", "new": 0},
        {"op": "set", "field": "_isDyeable", "new": 1}]


def test_shop_edits_go_in_an_order_that_keeps_rows_findable(draft):
    draft.add(D.SHOPS, SHOP, 1)
    draft.remove(D.SHOPS, SHOP, "0:10:buy")
    draft.remove(D.SHOPS, SHOP, "0:11:sell")
    draft.set(D.SHOPS, SHOP, "0:11:buy", "stock", 6)
    got = intents(draft)
    assert [i["op"] for i in got] == [
        "list_set", "list_remove", "list_remove", "array_append"]
    assert got[0]["where"] == {"item_key": 11, "flag_b": 0, "flag_c": 1}
    assert got[1]["where"] == {"item_key": 11, "flag_b": 1, "flag_c": 0}


def test_replacing_the_only_drop_changes_it_in_place(draft):
    draft.remove(D.LOOT, ONE_DROP, "0:10")
    draft.add(D.LOOT, ONE_DROP, 11)
    assert intents(draft) == [
        {"op": "list_set", "field": "_list", "where": {"item_key": 10},
         "new": {"item_key": 11, "rates": D.NEW_RATE, "min_value": 1,
                 "max_value": 1}}]


def test_a_name_and_a_change_are_needed(draft):
    with pytest.raises(D.MakerError, match="Change something"):
        M.to_format3(draft, "x")
    draft.add(D.LOOT, LOOT, 11)
    with pytest.raises(D.MakerError, match="name"):
        M.to_format3(draft, "  ")
    with pytest.raises(D.MakerError, match="too long"):
        M.to_format3(draft, "x" * 101)
    assert M.suggested_filename('A/B: "c"').endswith(".field.json")
    assert not set(M.suggested_filename('A/B: "c"')) & set('/:"\\')


# ── the draft's file ────────────────────────────────────────────────


def edited(cat) -> M.Draft:
    d = M.Draft(cat)
    d.name = "Caf\u00e9"
    d.set(D.ITEMS, 10, "item", "stack", 5)
    d.set(D.SHOPS, SHOP, "0:10:buy", "stock", 6)
    d.remove(D.SHOPS, SHOP, "0:10:buy")
    d.set(D.LOOT, LOOT, d.add(D.LOOT, LOOT, 11), "rate", 1)
    return d


def test_a_draft_comes_back_whole(cat, tmp_path):
    p = tmp_path / "sub" / "draft.json"
    d = edited(cat)
    assert M.save_draft(d, p)
    back = M.load_draft(cat, p)
    assert (back.name, back.problem) == (d.name, "")
    assert back.changes() == d.changes()
    assert back.to_json() == d.to_json()
    assert [f.name for f in p.parent.iterdir()] == ["draft.json"]
    back.discard()
    back.name = ""
    assert M.save_draft(back, p)
    assert not p.exists()
    assert len(M.load_draft(cat, p)) == 0


@pytest.mark.parametrize("raw", [
    b"", b"{", b"\xff\xfe\x00", b"[]", b"null", b'{"version": 99}',
    b'{"version": 1, "edits": 5}', pytest.param(b"[" * 100_000, id="deep")])
def test_a_damaged_draft_is_set_aside(cat, tmp_path, raw):
    p = tmp_path / "draft.json"
    p.write_bytes(raw)
    d = M.load_draft(cat, p)
    assert len(d) == 0
    assert d.problem
    assert not p.exists()
    assert (tmp_path / "draft.json.damaged").read_bytes() == raw


@pytest.mark.parametrize("bad", [
    None, 5, {}, {"what": "set"},
    {"what": "eat", "kind": "shops", "key": 100, "card": "0:10:buy"},
    {"what": "set", "kind": "shops", "key": 100, "card": "0:10:buy",
     "name": "stock", "value": "6"},
    {"what": "set", "kind": "shops", "key": 100, "card": "0:10:buy",
     "name": "stock", "value": -6},
    {"what": "add", "kind": "loot", "key": 200, "card": "+11", "item": 11,
     "side": "", "values": {"rate": 1}},
    {"what": "add", "kind": "loot", "key": 200, "card": "+11", "item": 11,
     "side": "", "values": {"rate": -1, "fewest": 1, "most": 1}},
    {"what": "remove", "kind": "items", "key": 10, "card": "item"}])
def test_one_bad_entry_doesnt_lose_the_rest(cat, bad):
    data = edited(cat).to_json()
    n = len(M.Draft.from_json(cat, data))
    data["edits"].insert(1, bad)
    d = M.Draft.from_json(cat, data)
    assert len(d) == n
    assert "1 saved change can't be used any more" in d.problem


def test_a_change_that_is_left_out_is_named_and_its_file_kept(cat, tmp_path):
    p = tmp_path / "draft.json"
    data = edited(cat).to_json()
    data["edits"][0]["value"] = 5_000_000       # over the limit by now
    p.write_text(json.dumps(data), encoding="utf-8")
    before = p.read_bytes()
    d = M.load_draft(cat, p)
    assert d.problem.endswith(
        "had to be left out:\nArrow: biggest stack 100 \u2192 5")
    assert M.save_draft(d, p)
    assert (tmp_path / "draft.json.damaged").read_bytes() == before


def locked(monkeypatch, path: Path, times: int) -> list[int]:
    """Makes ``path`` refuse to be read, ``times`` times."""
    left, real = [times], Path.read_bytes

    def read(self):
        if self == path and left[0]:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(M.time, "sleep", lambda _s: None)
    return left


def test_a_draft_that_is_locked_for_a_moment_opens(cat, tmp_path,
                                                   monkeypatch):
    p = tmp_path / "draft.json"
    M.save_draft(edited(cat), p)
    locked(monkeypatch, p, 3)
    d = M.load_draft(cat, p)
    assert (len(d), d.problem) == (len(edited(cat)), "")


def test_a_draft_that_doesnt_open_is_never_lost(cat, tmp_path, monkeypatch):
    p = tmp_path / "draft.json"
    M.save_draft(edited(cat), p)
    before = p.read_bytes()
    left = locked(monkeypatch, p, 99)
    d = M.load_draft(cat, p)
    left[0] = 0
    assert "couldn't be opened" in d.problem
    assert M.save_draft(d, p)
    assert p.read_bytes() == before             # nothing to keep: left alone
    back = d.copy()
    d.set(D.ITEMS, 10, "item", "stack", 7)
    assert M.save_draft(d, p)
    aside = tmp_path / "draft.json.unopened"
    assert aside.read_bytes() == before
    assert len(M.load_draft(cat, p)) == 1
    back.set(D.ITEMS, 10, "item", "stack", 8)   # a copy knows it, too
    assert M.save_draft(back, p)
    assert aside.read_bytes() == before


def test_a_draft_remembers_the_mod_it_was_made_into(cat, tmp_path):
    d = edited(cat)
    d.made = (7, "x.json")
    assert M.save_draft(d, tmp_path / "d.json")
    back = M.load_draft(cat, tmp_path / "d.json")
    assert back.made == (7, "x.json") == back.copy().made
    back.discard()
    assert back.made is None
    data = d.to_json()
    for bad in (None, 7, [7], ["7", "x"], {}):
        data["made"] = bad
        assert M.Draft.from_json(cat, data).made is None


def test_an_edit_only_reads_its_own_record_again(draft, monkeypatch):
    draft.set(D.ITEMS, 10, "item", "stack", 5)
    draft.set(D.ITEMS, 11, "item", "stack", 5)
    new = draft.add(D.LOOT, LOOT, 11)
    draft.changes()
    seen, view = [], draft.view
    monkeypatch.setattr(draft, "view",
                        lambda *at: (seen.append(at), view(*at))[1])
    draft.set(D.LOOT, LOOT, new, "most", 4)
    seen.clear()
    assert draft.changes()[2].text.endswith("1 to 4")
    assert seen == [(D.LOOT, LOOT)]
    draft.undo(draft.changes()[0].id)
    assert len(texts(draft)) == 2
    assert seen == [(D.LOOT, LOOT)]


def test_the_catalog_forgets_the_longest_unused_record():
    cat = D.Catalog.__new__(D.Catalog)
    cat._lock, cat._models = threading.RLock(), {}
    cat.entry = lambda _kind, key: key
    cat._item = lambda key: (made_for.append(key), key)[1]
    made_for: list[int] = []
    for key in range(257):
        cat.record(D.ITEMS, key)
        cat.record(D.ITEMS, 0)
    cat.record(D.ITEMS, 300)
    cat.record(D.ITEMS, 0)
    assert made_for == [*range(257), 300]


def test_an_edit_on_something_that_is_gone_is_said_and_can_be_undone(cat):
    data = edited(cat).to_json()
    for e in data["edits"]:
        if e["kind"] == "shops":
            e["key"] = 555
    d = M.Draft.from_json(cat, data)
    stale = [c for c in d.changes() if c.stale]
    assert [c.text for c in stale] == ["Hernand General, Arrow: removed"]
    assert [why for _id, why in M._known_problems(d)] == [tr(M._STALE_WHY)]
    d.undo(stale[0].id)
    # the stock set under the removal shows again, still stale
    d.undo(next(c.id for c in d.changes() if c.stale))
    assert not any(c.stale for c in d.changes())
    assert len(d) == 2


def test_saving_the_draft_never_raises(cat, tmp_path):
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert not M.save_draft(edited(cat), tmp_path / "file" / "draft.json")


# ── checking and making ─────────────────────────────────────────────


def refused_for(d: M.Draft) -> M.CheckResult:
    c = d.changes()[0]
    return M.CheckResult((M.Refusal(c.id, c.text, "No."),), (),
                         M._fingerprint(d))


def test_nothing_is_written_when_something_was_refused(cat, tmp_path):
    d = edited(cat)
    out = tmp_path / "m.json"
    with pytest.raises(M.Refused, match="1 change can't be made"):
        M.save_file(d, "x", out, checked=refused_for(d))
    assert not out.exists()


def test_a_check_only_covers_what_it_saw(cat, tmp_path):
    d = edited(cat)
    good = M.CheckResult((), (), M._fingerprint(d))
    assert good.covers(d)
    out = M.save_file(d, "x", tmp_path / "my.mod", checked=good)
    assert out.name == "my.mod.field.json"
    assert len(parse_format3_mod_targets(out)) == 2 + 1
    d.set(D.ITEMS, 10, "item", "stack", 6)
    assert not good.covers(d)


def test_where_a_file_goes(tmp_path):
    assert M.file_path(tmp_path / "a").name == "a.field.json"
    assert M.file_path(tmp_path / "a.JSON").name == "a.JSON"


def test_a_mac_without_the_plugin_only_saves(cat, monkeypatch, tmp_path):
    from cdumm import platform
    from cdumm.engine import runtime_apply
    monkeypatch.setattr(platform, "IS_MACOS", True)
    monkeypatch.setattr(runtime_apply, "macos_runtime_bundled", lambda: False)
    assert "Mac" in M.install_blocker(tmp_path)
    d = edited(cat)
    good = M.CheckResult((), (), M._fingerprint(d))
    with pytest.raises(D.MakerError, match="Mac"):
        M.make_mod(d, "x", db=None, snapshot=None, deltas_dir=tmp_path,
                   checked=good)
    assert M.save_file(d, "x", tmp_path / "a.json", checked=good).exists()
    monkeypatch.setattr(runtime_apply, "macos_runtime_bundled", lambda: True)
    assert M.install_blocker(tmp_path) is None


def test_loading_stops_when_told_and_says_when_it_cant(tmp_path):
    with pytest.raises(D.LoadCancelled):
        D.load_catalog(tmp_path, cdmods=tmp_path / "c",
                       cancelled=lambda: True)
    with pytest.raises(D.MakerError, match="original data"):
        D.load_catalog(tmp_path, cdmods=tmp_path / "c")
    assert list(tmp_path.iterdir()) == []


def test_items_without_a_proper_name_are_listed_last():
    names = {1: "Wine", 2: "[QA] Sword", 3: "arrow"}
    cat = D.Catalog.__new__(D.Catalog)
    cat._names, cat._entries, cat._by_key = names, {}, {}
    records = [type("Rec", (), {"key": k}) for k in (4, 2, 1, 3)]
    table = type("Table", (), {"records": records})
    cat.tables = {D.STEMS[D.ITEMS]: type("Lazy", (), {
        "table": table, "entry_name": staticmethod(lambda k: f"Aa_{k}")})}
    cat._dlc = {}
    assert [e.key for e in cat._build_entries(D.ITEMS)] == [3, 1, 2, 4]
