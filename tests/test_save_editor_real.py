"""The save editor on real saves and the game's own item table. Neither is
in the repository, so each part is skipped without its folder:

* ``CDUMM_TEST_SAVES``: a folder of slots (``slot0`` and so on). They are
  copied first and never written to.
* ``CDUMM_GAME_DIR``: a game 2.07.0x folder (read only).
"""
from __future__ import annotations

import hashlib
import os
import shutil
from collections import Counter
from pathlib import Path

import pytest

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine.dlc_gate import DlcAccess

pytestmark = pytest.mark.save_editor

SAVES = os.environ.get("CDUMM_TEST_SAVES", "")
REAL = S.find_slots(SAVES) if SAVES else []


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    for root in (Path(raw), Path(raw) / "packages") if raw else ():
        paver = root / "meta" / "0.paver"
        if paver.is_file() and paver.read_bytes()[:4] == b"\x02\0\x07\0":
            return root
    return None


GAME = _game_root()
needs_game = pytest.mark.skipif(
    GAME is None, reason="set CDUMM_GAME_DIR to a game 2.07.0x install")


@pytest.fixture(scope="module")
def cat(tmp_path_factory) -> D.Catalog:
    if GAME is None:
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.0x install")
    return D.load_catalog(GAME, cdmods=tmp_path_factory.mktemp("cdmods"),
                          language="0020")


@pytest.fixture(params=REAL or [pytest.param(None, marks=pytest.mark.skip(
    reason="set CDUMM_TEST_SAVES to a folder of save slots"))],
    ids=lambda s: s.folder.name if s else "none")
def slot(request, tmp_path, monkeypatch) -> S.Slot:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    real = request.param.folder
    folder = tmp_path / "saves" / "1" / real.name
    shutil.copytree(real, folder, copy_function=shutil.copyfile)
    before = _sums(real)
    yield S.Slot(request.param.label, folder)
    assert _sums(real) == before


def _sums(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.iterdir()}


def _body(slot: S.Slot) -> bytes:
    return F.decode((slot.folder / S.SAVE).read_bytes())


def _changed_bytes(a: bytes, b: bytes) -> int:
    """How many bytes lie between the first and the last changed one."""
    if len(a) != len(b):
        return -1
    x = int.from_bytes(a, "big") ^ int.from_bytes(b, "big")
    if not x:
        return 0
    low = (x & -x).bit_length() - 1
    return (x.bit_length() - 1) // 8 - low // 8 + 1


# ── the rules on the game's own table ──────────────────────────────────


@needs_game
def test_the_rules_on_the_whole_item_table(cat):
    rules = {e.key: I.rule(cat, e.key) for e in cat.entries(D.ITEMS)}
    names = {e.key: e.internal for e in cat.entries(D.ITEMS)}
    assert len(rules) > 7000
    counted = {k for k, r in rules.items() if r.stack}
    refined = {k for k, r in rules.items() if r.refine}
    assert 1500 < len(counted) < 2300 and 900 < len(refined) < 1110
    assert not counted & refined
    assert {rules[k].refine for k in refined} <= {4, 5, 10, 11}
    for k in counted | refined:
        r = cat.item_fields(k, (*I.FIELDS, "_isPreorderItem"))
        assert not r["_isPreorderItem"] and not r["_moneyTypeDefine"]["flag"]
        assert r["_itemPushInventoryContentsType"][0] == S.BAG
        assert "Expansion" not in names[k] and "Money" not in names[k][:5]
        if k in counted:
            assert rules[k].stack == max(
                r["_maxStackCount"], I.MOST_ON_A_STACK)
            assert r["_maxStackCount"] > 1
            assert not r["_applyMaxStackCap"]
    assert not {1, 2, 75001, 75002, 1003852, 6001, 1004777, 1002519,
                *range(19994, 19997), *range(1000000, 1000005),
                *range(1004503, 1004506)} \
        & (counted | refined)
    assert rules[720001] == I.Rule(I.MOST_ON_A_STACK, 0)     # Iron Ore
    assert rules[200024] == I.Rule(0, 10)              # Sydmon Sword
    assert "A mod may" in I.rule(cat, 4_000_000_000).note
    # what only the DLC's table has is named, and left alone
    dlc = [e for e in cat.entries(D.ITEMS) if e.dlc]
    for e in dlc:
        assert "comes with" in rules[e.key].note and e.key not in counted | refined
    assert not dlc or cat.item_title(dlc[0].key) == dlc[0].title
    if dlc:
        there = DlcAccess(1, "it", "", True)
        after = [I.rule(cat, e.key, there) for e in dlc]
        assert sum(r.refine > 0 for r in after) > 20
        assert sum(r.stack > 0 for r in after) > 40


@pytest.fixture(scope="module")
def known(cat) -> I.Offers:
    if not any(cat.is_named(e.key) for e in cat.entries(D.ITEMS)):
        pytest.skip("this game folder has no item names")
    return I.offers(cat)


@needs_game
def test_what_can_be_added_on_the_whole_item_table(cat, known):
    assert (known.slots, known.most_slots) == (50, 240)
    said = {bool(o.origin or o.warning) for o in known.items.values()}
    assert said == {False, True}
    plain = [o for o in known.items.values() if not o.origin and not o.warning]
    assert 1700 < sum(not o.dlc for o in plain) < 2000
    if any(e.dlc for e in cat.entries(D.ITEMS)):
        assert 100 < sum(o.dlc for o in plain) < 200
    assert sum("for certain" in w for w in known.whys.values()) < 5
    assert len(known.items) + len(known.whys) == len(cat.entries(D.ITEMS))
    groups = cat.record_names("itemgroupinfo") \
        | cat.record_names("itemgroupinfo", dlc=True)
    sources = cat.item_sources()
    for k, names in cat.item_sources(dlc=True).items():
        sources.setdefault(k, set()).update(names)
    there = DlcAccess(1, "it", "", True)
    for k, o in known.items.items():
        e = cat.entry(D.ITEMS, k)
        r = cat.item_fields(k, I._ADD_FIELDS, dlc=e.dlc)
        rule = I.rule(cat, k, there)
        assert o.dlc == I.needs_dlc(cat, k) and cat.is_named(k)
        assert sources.get(k) or o.origin or o.warning
        assert r["_itemType"] not in I._CREATURES
        assert not r["_isPreorderItem"] and not r["_moneyTypeDefine"]["flag"]
        assert I._home(r) == S.BAG and k not in I.LEFT_ALONE
        assert not any("Quest" in groups[g] or groups[g] in I._MONEY_GROUPS
                       for g in r["_itemGroupInfoList"])
        # the editor could change it the same way once it is in the bag
        assert o.stack == max(1, rule.stack) and o.refine == rule.refine
        assert o.level <= o.refine
    # what the checks of the first list took off or held back
    title = cat.item_title
    offered = {title(k) for k in known.items}
    assert not offered & {
        "Bespoke Visione", "Guard Visione", "Military Visione",
        "Prototype Visione", "A.T.A.G. Emergency Power Device", "Gold Bar",
        "Abyss Artifact", "Copper", "Rat", "Bass", "Blue Lobster",
        "Ancient Relic", "Shattered Ancient Relic"}
    assert {"Iron Ore", "Braised Meat", "Sydmon Sword", "Pickaxe",
            "Bekker Shield", "Small Bone", "Tech Gloves",
            "Eastern Witch's Fan", "Soul Spear", "Arrow", "Poison Arrow",
            "Bullet", "Small Cannonball", "Palmar Pill",
            "Refined Palmar Pill", "Lightning Spear", "Flame Spear",
            "Mask", "Sigil of Valor"} <= offered
    assert not offered & {
        "Bundle of Arrows", "Rough Tree Branch", "Lattice Timber Fence",
        "Golden Tench Sighting", "Lightning Bolt Plate Armor"}
    helm = known.items[1000380]
    assert title(1000380) == "Plate Helm of the Shadows"
    assert helm == I.Offer(1000380, 1, 10, 3, 1, (1002794,), False,
                           wait=10_000, held_wear=(65535,))
    # what only quests and the world give, and what is just worn by others
    whole = Counter(o.origin for o in known.items.values() if not o.dlc)
    assert whole["Crafted."] > 200 and whole["A quest gives this."] > 40
    assert whole["Found in the world."] > 15
    assert sum(bool(o.warning) for o in known.items.values()) < 500
    # what the game says can't be worn: only what is looted, and it says so
    broken = [e.key for e in cat.entries(D.ITEMS) if cat.item_text(
        cat.item_fields(e.key, ("_itemDesc",), dlc=e.dlc)["_itemDesc"][
            "index"]).startswith("Armor that is completely broken")]
    assert len(broken) > 1500
    assert {known.items[k].careful for k in broken if k in known.items} \
        == {"can't be worn"}
    assert sum(k in known.items for k in broken) < 20
    assert "broken" in known.whys[2112018] and "broken" in known.whys[410008]
    # its only recipe makes anew the one you had
    assert "wears" in known.items[1002844].warning
    assert "quest item" in known.whys[1000123]
    assert "for show" in known.whys[1000975]
    assert "meant to have" in known.whys[1003247]       # for a mini-game only
    if not cat.has_dlc:
        return
    assert (title(1004316), title(1004317)) == ("Lumen Sword",
                                                "Lumen Longsword")
    assert known.items[1004316].origin == "Found in the world."
    assert "to pick up" in known.items[1004317].warning
    # in the base game, but only the DLC gives it
    assert {k for k, o in known.items.items()
            if o.origin == "Charting the Unknown gives this."
            and not cat.entry(D.ITEMS, k).dlc} == I._DLC_GIVES
    # what comes with a purchase or a promotion never is
    for e in cat.entries(D.ITEMS):
        if cat.item_fields(e.key, ("_isPreorderItem",), dlc=e.dlc)[
                "_isPreorderItem"]:
            assert e.key not in known.items
    ore = known.items[720001]
    assert ore == I.Offer(720001, I.MOST_ON_A_STACK, 0, 0, 0, (), False)


# ── real saves ─────────────────────────────────────────────────────────


def test_a_real_save_opens_and_is_not_touched(slot):
    before = _sums(slot.folder)
    got = S.summary(slot)
    doc = S.open_save(slot)
    assert not got.problem and got.saved is not None
    assert got.money == doc.money.value
    assert doc.bag and doc.worn
    assert F.parse(_body(slot)).to_bytes() == _body(slot)
    assert _sums(slot.folder) == before


def test_each_kind_of_edit_on_a_real_save(slot, cat):
    doc = S.open_save(slot, cat)
    stack = next(it for it in doc.bag for s in it.settings
                 if s.name == S.COUNT and it.count < s.hi)
    # one that holds more than the game's table says
    over = next(it for it in doc.bag for s in it.settings
                if s.name == S.COUNT and it.count > cat.item_fields(
                    it.key, ("_maxStackCount",))["_maxStackCount"])
    plain = next(it for it in doc.bag for s in it.settings
                 if s.name == S.REFINE and not it.refine)
    gear = next(it for it in doc.bag for s in it.settings
                if s.name == S.REFINE and it.refine)
    lobby = (slot.folder / S.LOBBY).read_bytes()
    edits = [((S.MONEY, S.MONEY), 100_000, 8), ((S.MONEY, S.MONEY), 0, 8),
             ((stack.id, S.COUNT), stack.settings[0].hi, 8),
             ((stack.id, S.COUNT), 1, 8),
             ((over.id, S.COUNT), over.count - 1, 8),
             ((gear.id, S.REFINE), 10, 2),
             ((gear.id, S.REFINE), 0, None), ((plain.id, S.REFINE), 5, None)]
    old = _body(slot)
    for (at, name), value, width in edits:
        doc.set(at, name, value)
        assert len(doc.changes()) == 1
        done, backup = S.save(doc)
        new = _body(slot)
        if width is None:                       # the field comes or goes
            assert abs(len(new) - len(old)) == 2
        else:
            assert 0 < _changed_bytes(old, new) <= width
        diff = F.differences(F.parse(old), F.parse(new))
        assert len(diff) == 1
        s = done.money if at == S.MONEY else next(
            s for s in done.item(at).settings if s.name == name)
        assert s.value == s.original == value
        S.restore(slot, backup)
        assert _body(slot) == old
        doc.discard()
    # all of it at once, in both directions
    for (at, name), value, _w in (edits[0], edits[2], edits[4], edits[6],
                                  edits[7]):
        doc.set(at, name, value)
    done, _b = S.save(doc)
    diff = F.differences(F.parse(old), F.parse(_body(slot)))
    assert len(diff) == 5 == len(doc.changes())
    assert {p[:4] for p in diff} == {doc._path}
    assert (slot.folder / S.LOBBY).read_bytes() == lobby
    for it in doc.bag:
        for s in it.settings:
            if it.id != over.id:                # that one only goes down
                done.set(it.id, s.name, s.original)
    # money over CDUMM's limit only goes down too
    back = doc.money.original <= done.money.hi
    if back:
        done.set(S.MONEY, S.MONEY, doc.money.original)
    S.save(done)
    diff = F.differences(F.parse(old), F.parse(_body(slot)))
    assert (*doc._at[over.id], "_stackCount") in diff
    assert len(diff) == 1 + (not back)


def test_nothing_of_special_mounts_is_offered(cat, known):
    """The dragon's horn is the same thing as the A.T.A.G.'s device."""
    groups = cat.record_names("itemgroupinfo")
    special = {e.key for e in cat.entries(D.ITEMS)
               if (r := cat.item_fields(e.key, ("_itemGroupInfoList",)))
               and any(groups.get(g) == I.SPECIAL_MOUNT
                       for g in r["_itemGroupInfoList"])}
    assert {1002631, 1002632} <= special
    assert not special & known.items.keys()
    assert "special mount" in known.whys[1002631]


def test_every_offered_edit_on_a_real_save(slot, cat):
    """All of them at the same time, each to a new value."""
    doc = S.open_save(slot, cat)
    n = 0
    for it in doc.bag:
        assert bool(it.note) != bool(it.settings)
        assert it.key not in I.LEFT_ALONE or it.note
        for s in it.settings:
            value = s.hi if s.value != s.hi else s.hi - 1
            doc.set(it.id, s.name, value)
            n += 1
    assert n > 60 and len(doc.changes()) == n
    old = _body(slot)
    S.save(doc)
    diff = F.differences(F.parse(old), F.parse(_body(slot)))
    assert len(diff) == n


# ── adding items ───────────────────────────────────────────────────────


def _fields(x: F.Obj) -> dict:
    return {f.name: v for f, v in zip(x.type.fields, x.values)
            if v is not None}


#: What the player and time do to an item, and what an older version of the
#: game left out for the loader to fill in. Nothing else may differ.
_LATER = {
    "_isNewMark": "it was looked at", "_sharpness": "it was sharpened",
    "_itemDyeDataList": "it was dyed", "_averagePrice": "what was paid",
    "_currentGimmickState": "it was worn or put down",
    "_maxChargeUseableCount": "left out", "_maxSocketCount": "left out"}
SMALL_BONE = 795009


def test_every_item_in_a_save_is_built_as_the_game_wrote_it(slot, cat):
    """Each item anywhere, also worn, in shops, chests and on the ground,
    built again from the tables alone. That is what adding any kind of item
    rests on."""
    raw = _body(slot)
    body = F.parse(raw)
    seen = same = 0
    known: dict[int, I.Offer | None] = {}
    kinds = set()
    for block in body.blocks:
        for x in block.walk():
            if x.type.name != "ItemSaveData" or not x.has("_itemKey"):
                continue
            key = x.int("_itemKey")
            if key not in known:
                known[key] = I._fresh(cat, key, I.comes_with_dlc(cat, key))
            o = known[key]
            if o is None:                   # a cap, or things inside: no
                continue                    # such item is ever offered
            seen += 1
            kinds.add(cat.item_fields(key, ("_itemType",), dlc=True)[
                "_itemType"])
            level = x.int("_enchantLevel", 0)
            y = I.new_item(
                body.types, o, number=x.int("_itemNo", 0),
                slot=x.int("_slotNo", 0), count=x.int("_stackCount", 0),
                when=x.int("_timeWhenPushItem", 0), level=level)
            a, b = _fields(x), _fields(y)
            off = {n for n in a.keys() | b.keys() if a.get(n) != b.get(n)}
            # those three are only written in a bag
            off -= {"_itemNo", "_slotNo", "_timeWhenPushItem"} - a.keys()
            same += not off
            assert level >= o.level or not x.has("_isNewMark")
            for f in off:
                if f == "_chargedUseableCount":
                    ran = x.int(f)
                    if o.wait:              # and the time since it loaded
                        assert ran > (o.uses + 1) * o.wait
                    else:                   # a shared timer that ran
                        assert o.timed or ran == 0
                elif f == "_endurance":
                    assert x.int(f) < o.wear
                elif f == "_coolTimePerCharge":
                    assert key == SMALL_BONE    # an older version's
                elif f in ("_validSocketCount", "_socketSaveDataList"):
                    assert o.refine         # opened or filled later
                elif f == "_characterConversionData":
                    r = cat.item_fields(key, ("_itemType",), dlc=True)
                    assert r["_itemType"] in I._CREATURES
                else:
                    assert f in _LATER, (key, f)
                    assert not f.startswith("_max") or f not in a
    assert seen > 200 and len(kinds) > 20 and same > seen // 10
    assert body.to_bytes() == raw


def test_what_is_offered_for_a_real_save(slot, cat, known):
    """The list says what adding each would, and a full bag offers only what
    goes on a stack it has."""
    doc = S.open_save(slot, cat)
    got = doc.read_offers()
    have = {it.key for it in doc.bag} | doc._quick
    for key in {*sorted(got)[::40], *(have & set(got))}:
        try:
            doc.plan(key)
        except S.SaveProblem as e:
            assert got[key] == str(e)
        else:
            assert got[key] == ""
    can = {k for k, w in got.items() if not w}
    if "Your bag is full" in doc.no_room():
        assert can <= have and can
        assert all(known.items[k].stack > 1 for k in can)
    else:
        assert len(can) > 1700


def test_adding_to_a_real_save(slot, cat, known):
    """One of every kind that is offered, as many as there are numbers for,
    with other changes at the same time."""
    old = _body(slot)
    lobby = (slot.folder / S.LOBBY).read_bytes()
    doc = S.open_save(slot, cat)
    try:
        doc._free_slot(known)
    except S.SaveProblem as e:
        assert "Your bag is full" in str(e)
        pytest.skip("this save's bag is full")
    have = {it.key for it in doc.bag}
    free = sum(1 for _n in zip(range(60), I.free_numbers(
        doc._numbers, doc._about.counter)))
    size = min(known.slots + doc._more_slots, known.most_slots)
    room = size - sum(n < size for n in doc._taken_in(S.BAG))
    socketed = next(k for k, o in known.items.items() if o.held)
    dlc = doc.dlc_access(*I.DLC_TABLES).open
    keys = [k for k, o in sorted(known.items.items())
            if k not in have and (dlc or not o.dlc)][::60]
    keys = [socketed, *(k for k in keys if k != socketed)][:min(
        free, room, 60)]
    cards = [doc.add(k, min(3, known.items[k].stack)
                     if known.items[k].stack > 1 else None) for k in keys]
    assert len(keys) >= min(20, room) and all(doc.item(c).added for c in cards)
    if free == len(keys) < room:                     # a save from a new game
        with pytest.raises(S.SaveProblem, match="none left over"):
            doc.add(socketed)
    doc.set(S.MONEY, S.MONEY, 99)
    done, backup = S.save(doc)
    new = F.parse(_body(slot))
    assert new.to_bytes() == _body(slot)
    assert (slot.folder / S.LOBBY).read_bytes() == lobby
    things = S._bag(new.block("InventorySaveData"))[1].raw("_itemList").items
    slots = [x.int("_slotNo") for x in things]
    assert slots == sorted(set(slots)) and slots[-1] < 240
    numbers = {a.number for a in doc._added.values()}
    assert len(numbers) == len(keys) and not numbers & doc._numbers
    assert max(numbers) <= doc._about.counter
    # taken out again it is the old save, but for the money
    mine = [x for x in things if x.int("_itemNo") in numbers]
    assert [x.int("_itemKey") for x in sorted(
        mine, key=lambda x: -x.int("_itemNo"))] == keys
    things[:] = [x for x in things if x.int("_itemNo") not in numbers]
    assert len(F.differences(F.parse(old), new)) == 1
    # what the game and the user see is the same thing
    for c in cards:
        a, b = doc.item(c), done.item(done.in_slot(doc.slot_of(c)))
        assert (a.key, a.count, a.refine) == (b.key, b.count, b.refine)
        assert not b.note or b.note.startswith("The game keeps only one")
    S.restore(slot, backup)
    assert _body(slot) == old


def test_more_on_a_stack_of_a_real_save(slot, cat, known):
    doc = S.open_save(slot, cat)
    it = next(it for it in doc.bag if it.key in known.items
              and 1 < known.items[it.key].stack and it.count < 90)
    # as many as only fit because the table's number is no limit
    assert doc.add(it.key, 500) == it.id
    old = _body(slot)
    S.save(doc)
    assert list(F.differences(F.parse(old), F.parse(_body(slot)))) == [
        (*doc._at[it.id], "_stackCount")]
