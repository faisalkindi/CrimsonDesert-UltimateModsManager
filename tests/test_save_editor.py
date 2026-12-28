"""The save editor's engine on made-up saves: the file format, what may be
changed, and that a save is never lost however the writing ends."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from tests import save_editor_synthetic as Y

pytestmark = pytest.mark.save_editor

ACCOUNT = "123456789"
CATALOG = Y.FakeCatalog()


@pytest.fixture(autouse=True)
def _apart(tmp_path, monkeypatch):
    """No test sees the real saves or CDUMM's own folder, or waits."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    monkeypatch.setattr(S.time, "sleep", lambda _s: None)


@pytest.fixture
def slot(tmp_path) -> S.Slot:
    return S.Slot("Slot 0", Y.write_slot(
        tmp_path / "saves" / ACCOUNT / "slot0"))


def state(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.iterdir()}


def card(doc: S.OpenSave, key: int, nth: int = 0) -> S.SavedItem:
    return [it for it in doc.bag if it.key == key][nth]


def with_edits(slot: S.Slot) -> S.OpenSave:
    doc = S.open_save(slot, CATALOG)
    doc.set(S.MONEY, S.MONEY, 100_000)
    doc.set(card(doc, Y.OATS).id, S.COUNT, 100)
    doc.set(card(doc, Y.SWORD).id, S.REFINE, 0)
    doc.set(card(doc, Y.SWORD, 1).id, S.REFINE, 10)
    return doc


# ── the file format ────────────────────────────────────────────────────


@pytest.mark.parametrize("data", [Y.save_body(), Y.lobby_body(),
                                  Y.save_body([])])
def test_a_body_put_together_from_the_description_comes_back(data):
    raw = F.encode(Y.HEADER, data)
    assert F.decode(raw) == data
    assert F.parse(data).to_bytes() == data
    assert raw[0x4A:0x80] == Y.HEADER[0x4A:]


def test_an_absent_list_still_takes_a_byte():
    data = Y.body([("StoreSaveData", {})])
    (store,) = F.parse(data).blocks
    assert store.values == [None, None, None]
    assert data.endswith(b"\1\0" + b"\0" + bytes(4) + b"\1\1\1")


def test_every_save_gets_its_own_nonce():
    a, b = (F.encode(Y.HEADER, b"x" * 200) for _i in range(2))
    assert a[0x1A:0x2A] != b[0x1A:0x2A] and a[0x80:] != b[0x80:]


def test_leftovers_in_the_header_are_carried_over():
    """Older saves have something other than 0 at 0x08 too."""
    raw = bytearray(F.encode(Y.HEADER, Y.save_body()))
    raw[8:12] = b"\0\0\x80\x3f"
    body = F.decode(bytes(raw))
    again = F.encode(bytes(raw), body)
    assert again[8:12] == raw[8:12] and F.decode(again) == body
    assert F.same_header(bytes(raw), again)


@pytest.mark.parametrize(("at", "value"), [
    (4, 1), (4, 3), (6, 0x81), (0x0C, 3), (0x0C, 0), (0x10, 1)])
def test_unknown_versions_and_headers_are_refused(at, value):
    raw = bytearray(F.encode(Y.HEADER, Y.lobby_body()))
    raw[at] = value
    with pytest.raises(F.UnknownSave):
        F.decode(bytes(raw))


def test_every_cut_and_every_changed_byte_is_refused():
    raw = F.encode(Y.HEADER, Y.lobby_body())
    for n in range(len(raw)):
        with pytest.raises(F.SaveFileError):
            F.decode(raw[:n])
        # the leftovers mean nothing
        if 0x08 <= n < 0x0C or 0x4A <= n < 0x80:
            continue
        bad = bytearray(raw)
        bad[n] ^= 0x10
        with pytest.raises(F.SaveFileError):
            F.decode(bytes(bad))
    with pytest.raises(F.SaveFileError):
        F.decode(raw + b"\0")


def test_a_body_that_unpacks_to_nonsense_is_refused_not_a_crash():
    data = Y.save_body()
    for n in range(0, len(data), 7):
        bad = bytearray(data)
        bad[n] ^= 0xFF
        for b in (data[:n], bytes(bad)):
            try:
                same = F.parse(b).to_bytes() == b
            except (F.SaveFileError, struct.error):
                continue
            assert same


def test_another_body_format_is_refused():
    data = bytearray(Y.save_body())
    data[14] = 0x10
    with pytest.raises(F.UnknownSave):
        F.parse(bytes(data))


def test_differences_names_every_changed_place():
    a = F.parse(Y.save_body())
    items = Y.bag_items()
    items[0][1]["_stackCount"] = 11
    del items[2][1]["_enchantLevel"]
    b = F.parse(Y.save_body(items))
    at = (1, "_inventorylist", 1, "_itemList")
    assert F.differences(a, F.parse(Y.save_body())) == {}
    assert F.differences(a, b) == {
        (*at, 0, "_stackCount"): (struct.pack("<Q", 10),
                                  struct.pack("<Q", 11)),
        (*at, 2, "_enchantLevel"): (b"\2\0", None)}
    more = F.parse(Y.save_body(Y.bag_items()[:-1]))
    assert (*at, "length or next id") in F.differences(a, more)
    other = [(n, [f for f in fs if f[0] != "_isNewMark"])
             if n == "ItemSaveData" else (n, fs) for n, fs in Y.TYPES]
    assert ("types",) in F.differences(
        a, F.parse(Y.save_body(Y.bag_items()[:2], types=other)))


# ── finding and listing slots ──────────────────────────────────────────


def test_slots_are_found_from_any_of_the_folders(tmp_path):
    local = tmp_path / "local"
    save = local / "Pearl Abyss" / "CD" / "save"
    for n in (100, 2, 0):
        Y.write_slot(save / ACCOUNT / f"slot{n}")
    (save / ACCOUNT / "steam_autocloud.vdf").write_text("x")
    for top in (local, local / "Pearl Abyss", save.parent, save,
                save / ACCOUNT):
        assert [s.label for s in S.find_slots(top)] == [
            "Slot 0", "Slot 2", "Slot 100"]
    assert [s.label for s in S.find_slots(save / ACCOUNT / "slot2")] \
        == ["Slot 2"]
    if sys.platform == "win32":
        assert len(S.find_slots()) == 3
    copy = Y.write_slot(tmp_path / "my copy")
    assert [s.label for s in S.find_slots(copy)] == ["Chosen save"]
    Y.write_slot(save / "987654321" / "slot0")
    got = S.find_slots(save)
    assert [s.label for s in got] == [
        "Account 1, slot 0", "Account 1, slot 2", "Account 1, slot 100",
        "Account 2, slot 0"]
    assert ACCOUNT not in repr(got)


def test_no_slots_where_there_are_none(tmp_path):
    assert S.find_slots(tmp_path / "nowhere") == []
    assert S.find_slots(tmp_path) == []
    assert S.find_slots() == []


def test_the_macos_place(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "IS_WINDOWS", False)
    monkeypatch.setattr(S, "IS_MACOS", True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert S.default_save_folder() == tmp_path / "Library" / \
        "Application Support" / "Pearl Abyss" / "CD" / "save"
    monkeypatch.setattr(S, "IS_MACOS", False)
    assert S.default_save_folder() is None and S.find_slots() == []


def test_a_slots_summary(slot):
    got = S.summary(slot)
    assert (got.name, got.money, got.problem) == (
        "Before the bridge", 34567, "")
    assert got.saved.timestamp() == 1700000000
    assert S.money_text(got.money) == "345 Silver 67 Copper"
    assert [S.money_text(n) for n in (0, 59, 100, 100_000)] == [
        "0 Copper", "59 Copper", "1 Silver", "1,000 Silver"]


@pytest.mark.parametrize("file", ["save.save", "lobby.save"])
@pytest.mark.parametrize("damage", ["empty", "cut", "bytes", "gone", "other",
                                    "folder", "version"])
def test_damaged_slots_say_so_and_stay_as_they_are(slot, file, damage):
    path = slot.folder / file
    raw = path.read_bytes()
    path.unlink()
    if damage == "folder":
        path.mkdir()
    elif damage != "gone":
        path.write_bytes({"empty": b"", "cut": raw[:-9], "bytes": b"\7" * 999,
                          "other": F.encode(Y.HEADER, b"no body at all"),
                          "version": raw[:4] + b"\3" + raw[5:]}[damage])
    got = S.summary(slot)
    assert got.problem and got.money is None
    with pytest.raises(S.SaveProblem) as e:
        S.open_save(slot, CATALOG)
    assert str(e.value) == got.problem
    assert ACCOUNT not in str(e.value)


def test_a_huge_file_is_not_read(slot, monkeypatch):
    monkeypatch.setattr(F, "MAX_BODY", 64)
    monkeypatch.setattr(Path, "read_bytes", None)
    assert "too big" in S.summary(slot).problem


def test_an_odd_date_and_name_do_no_harm(slot):
    Y.write_slot(slot.folder, lobby=Y.lobby_body(
        "a\n\tb\0\u202e" + "c" * 500, (1 << 63)))
    got = S.summary(slot)
    assert got.saved is None and got.problem == ""
    assert got.name == "a b" + "c" * 77


# ── what may be changed ────────────────────────────────────────────────


def test_what_is_offered(slot):
    doc = S.open_save(slot, CATALOG)
    assert (doc.money.value, doc.money.lo, doc.money.hi) == (
        34567, 0, S.MOST_COPPER)
    offered = [(it.title, it.count, it.refine,
                {s.name: (s.lo, s.hi) for s in it.settings})
               for it in doc.bag]
    assert offered == [
        ("Oats", 10, 0, {S.COUNT: (1, 9999)}),
        ("Sydmon Sword", 1, 2, {S.REFINE: (0, 10)}),
        ("Long Hair Hide", 130, 0, {S.COUNT: (1, 9999)}),
        ("Abyss Artifact", 55, 0, {}),
        ("Kairos Helm", 1, 0, {}),
        ("Replenishing Arrows", 3, 0, {}),
        (f"Item {Y.DLC}", 4, 0, {}),
        ("Prison Key", 1, 0, {}),
        ("Barley", 5, 0, {}), ("Barley", 6, 0, {}),
        ("Old Ring", 1, 0, {}),
        ("Oats", 100, 0, {S.COUNT: (1, 9999)}),       # by its slot number
        ("Sydmon Sword", 1, 0, {S.REFINE: (0, 10)})]
    for it in doc.bag:
        assert bool(it.note) != bool(it.settings), it
    (worn,) = doc.worn
    assert worn.title == "Sydmon Sword" and worn.refine == 1
    assert worn.note and not worn.settings and worn.worn
    assert "quick slot" in card(doc, Y.RING).note
    assert "isn't installed" in card(doc, Y.DLC).note


@pytest.mark.parametrize("key", [9, 10, 11, 12, 1003852])
def test_items_that_are_left_alone(slot, key, monkeypatch):
    monkeypatch.setitem(CATALOG.records, 1003852, Y._record("Medium Bag"))
    Y.write_slot(slot.folder, save=Y.save_body([Y.item(key, 5, 3)]))
    doc = S.open_save(slot, CATALOG)
    (it,) = doc.bag
    assert it.note and not it.settings
    assert doc.money is None and doc.money_note
    for name in (S.COUNT, S.REFINE):
        with pytest.raises(S.SaveProblem):
            doc.set(it.id, name, 1)
    with pytest.raises(S.SaveProblem):
        doc.set(S.MONEY, S.MONEY, 1)


def test_without_the_game_only_the_money_can_be_changed(slot):
    doc = S.open_save(slot)
    assert doc.money is not None
    assert card(doc, Y.OATS).title == f"Item {Y.OATS}"
    assert not any(it.settings for it in doc.bag)
    assert all("game folder" in it.note for it in doc.bag)
    doc.set(S.MONEY, S.MONEY, 5)
    assert S.save(doc)[0].money.value == 5


def test_values_that_are_not_taken(slot):
    doc = S.open_save(slot, CATALOG)
    oats, sword, hide = (card(doc, k).id for k in (Y.OATS, Y.SWORD, Y.HIDE))
    for at, name, bad in ((S.MONEY, S.MONEY, (-1, S.MOST_COPPER + 1)),
                          (oats, S.COUNT, (0, -1, 10_000, 1 << 64)),
                          (sword, S.REFINE, (-1, 11)),
                          (hide, S.COUNT, (0, 10_000))):
        for value in bad:
            with pytest.raises(S.BadValue):
                doc.set(at, name, value)
        for text in ("", "x", "1.5"):
            with pytest.raises(S.BadValue):
                doc.set_text(at, name, text)
    for at, name in ((sword, S.COUNT), (oats, S.REFINE), (oats, S.MONEY),
                     (S.MONEY, S.COUNT), ("bag/1", S.COUNT),
                     ("worn/0", S.REFINE), ("nothing", S.COUNT)):
        with pytest.raises(S.SaveProblem):
            doc.set(at, name, 1)
    assert doc.changes() == []


def test_more_than_the_limit_may_stay_or_go_down(slot):
    much = S.MOST_COPPER + 500
    items = [Y.item(1, 58, much), Y.item(Y.HIDE, 86, 12_000, 1)]
    Y.write_slot(slot.folder, save=Y.save_body(items))
    doc = S.open_save(slot, CATALOG)
    with pytest.raises(S.BadValue):
        doc.set(S.MONEY, S.MONEY, much + 1)
    doc.set(S.MONEY, S.MONEY, much - 1)
    doc.set(card(doc, Y.HIDE).id, S.COUNT, 11_999)
    done, _b = S.save(doc)
    assert done.money.value == much - 1 and card(done, Y.HIDE).count == 11_999
    with pytest.raises(S.BadValue):
        done.set(card(done, Y.HIDE).id, S.COUNT, 12_000)


def test_why_the_dlcs_items_cant_be_changed(slot):
    Y.write_slot(slot.folder, save=Y.save_body([
        Y.item(1, 58, 5), Y.item(Y.DLC, 86, slot=1),
        Y.item(987654, 87, slot=2)]))
    doc = S.open_save(slot, CATALOG)
    assert card(doc, Y.DLC).note == (
        "This is part of Charting the Unknown, which isn't installed.")
    assert I.rule(CATALOG, Y.DLC).note == (
        "This comes with Charting the Unknown.")
    assert "item list" in card(doc, 987654).note


def test_the_list_of_changes(slot):
    doc = with_edits(slot)
    assert [c.text for c in doc.changes()] == [
        "Money: 345 Silver 67 Copper \u2192 1,000 Silver",
        "Oats: count 10 \u2192 100",
        "Sydmon Sword: refine level 2 \u2192 0",
        "Sydmon Sword: refine level 0 \u2192 10"]
    assert card(doc, Y.OATS).changed and card(doc, Y.OATS).count == 100
    assert card(doc, Y.OATS).card.setting(S.COUNT).value == 100
    doc.undo(doc.changes()[1].id)
    doc.set(S.MONEY, S.MONEY, 34567)            # back to what it was
    assert [c.card for c in doc.changes()] == [
        card(doc, Y.SWORD, n).id for n in (0, 1)]
    assert card(doc, Y.OATS).count == 10
    doc.discard()
    assert doc.changes() == []
    doc.set_text(card(doc, Y.OATS).id, S.COUNT, " 20 ")
    doc.step(card(doc, Y.OATS).id, S.COUNT, -100)
    assert card(doc, Y.OATS).count == 1
    doc.step(S.MONEY, S.MONEY, 1)
    assert doc.money.value == 34667


def test_search(slot):
    doc = S.open_save(slot, CATALOG)
    assert [(it.title, it.worn) for it in doc.search("SWORD syd")] == [
        ("Sydmon Sword", False), ("Sydmon Sword", False),
        ("Sydmon Sword", True)]
    assert len(doc.search("")) == len(doc.bag) + 1
    assert doc.search("no such thing") == []


@pytest.mark.parametrize("change", ["size", "kind", "type", "gone", "name"])
def test_a_changed_schema_is_refused(slot, change):
    def other(f):
        n, t, k, s = f
        if n != "_enchantLevel":
            return f
        return {"size": (n, t, k, 4), "kind": (n, t, 2, s),
                "type": (n, "float", k, s), "name": ("_level", t, k, s),
                "gone": None}[change]
    types = [(n, [g for f in fs if (g := other(f))])
             if n == "ItemSaveData" else (n, fs) for n, fs in Y.TYPES]
    Y.write_slot(slot.folder, save=Y.save_body([Y.item(1, 58, 5)], 0, types))
    with pytest.raises(S.SaveProblem, match="newer CDUMM"):
        S.open_save(slot, CATALOG)


@pytest.mark.parametrize("file", ["save", "lobby"])
def test_a_field_stored_as_something_else_is_said_not_a_crash(slot, file):
    good = {n: (slot.folder / n).read_bytes() for n in (S.SAVE, S.LOBBY)}
    first = S._back_up(slot, good, "good")
    Y.write_slot(slot.folder, **{file: Y.odd_saves()[file]})
    assert "newer CDUMM" in S.summary(slot).problem
    with pytest.raises(S.SaveProblem, match="newer CDUMM"):
        S.open_save(slot, CATALOG)
    kept = S.restore(slot, first)               # it is backed up all the same
    assert "newer CDUMM" in kept.about.problem
    assert {b.folder for b in S.list_backups(slot)} \
        == {first.folder, kept.folder}
    assert S.open_save(slot, CATALOG).money.value == 34567


def test_a_body_that_does_not_come_back_is_refused(slot, monkeypatch):
    real = F.Body.to_bytes
    monkeypatch.setattr(F.Body, "to_bytes", lambda self: real(self) + b"\0")
    with pytest.raises(S.SaveProblem, match="newer CDUMM"):
        S.open_save(slot, CATALOG)


def test_two_character_bags_or_none_are_refused(slot):
    data = Y.save_body([Y.item(1, 58, 5)])
    one = struct.pack("<H", 2) + struct.pack("<H", 190)
    assert data.count(one) == 1
    Y.write_slot(slot.folder, save=data.replace(
        one, struct.pack("<HH", 8, 190)))
    with pytest.raises(S.SaveProblem):
        S.open_save(slot, CATALOG)
    assert S.summary(slot).problem


# ── saving ─────────────────────────────────────────────────────────────


def test_saving_changes_what_was_asked_and_nothing_else(slot):
    before = state(slot.folder)
    was = F.parse(F.decode((slot.folder / S.SAVE).read_bytes()))
    doc = with_edits(slot)
    done, backup = S.save(doc)
    after = state(slot.folder)
    assert after.keys() == before.keys()
    assert after[S.LOBBY] == before[S.LOBBY]
    data = F.decode((slot.folder / S.SAVE).read_bytes())
    items = Y.bag_items()
    items[0][1]["_stackCount"] = 100
    items[1][1]["_stackCount"] = 100_000
    del items[2][1]["_enchantLevel"]
    items[12][1]["_enchantLevel"] = 10
    assert data == Y.save_body(items)           # to the last byte
    assert len(F.differences(was, F.parse(data))) == 4
    # what comes back is the save as it is now
    assert done.changes() == [] and done.money.value == 100_000
    assert (card(done, Y.SWORD).refine, card(done, Y.SWORD, 1).refine) \
        == (0, 10)
    done.set(S.MONEY, S.MONEY, 1)
    S.save(done)
    assert S.summary(slot).money == 1
    assert state(backup.folder) | before == state(backup.folder)


def test_nothing_to_save(slot):
    before = state(slot.folder)
    with pytest.raises(S.SaveProblem, match="no changes"):
        S.save(S.open_save(slot, CATALOG))
    assert state(slot.folder) == before and not S.list_backups(slot)


def refused(slot, doc, what=S.SaveProblem) -> str:
    before = state(slot.folder)
    edits = doc.changes()
    with pytest.raises(what) as e:
        S.save(doc)
    assert state(slot.folder) == before
    assert doc.changes() == edits
    assert str(slot.folder) not in str(e.value)
    return str(e.value)


def test_not_while_the_game_runs(slot, monkeypatch):
    doc = with_edits(slot)
    monkeypatch.setattr(S, "game_running", lambda: True)
    refused(slot, doc, S.GameRunning)
    assert not S.list_backups(slot)
    calls = iter([False, True])                 # started while saving
    monkeypatch.setattr(S, "game_running", lambda: next(calls))
    refused(slot, doc, S.GameRunning)


@pytest.mark.parametrize("file", [S.SAVE, S.LOBBY])
def test_not_when_the_file_changed(slot, file, monkeypatch):
    doc = with_edits(slot)
    path = slot.folder / file
    raw = path.read_bytes()
    path.write_bytes(F.encode(raw, F.decode(raw)))
    refused(slot, doc, S.SaveChanged)
    assert not S.list_backups(slot)
    path.unlink()
    refused(slot, doc, S.SaveChanged)
    path.write_bytes(raw)
    real = S._open                              # and while saving

    def slow(*a):
        path.write_bytes(raw + b"\0")
        return real(*a)
    monkeypatch.setattr(S, "_open", slow)
    with pytest.raises(S.SaveChanged):
        S.save(doc)
    assert path.read_bytes() == raw + b"\0"
    assert sorted(state(slot.folder)) == [S.LOBBY, S.SAVE]


def test_a_read_only_save(slot):
    doc = with_edits(slot)
    path = slot.folder / S.SAVE
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this user writes read-only files")
        assert "read-only" in refused(slot, doc)
        assert not S.list_backups(slot)
        path.chmod(0o644)
        _done, backup = S.save(doc)
        path.chmod(0o444)
        with pytest.raises(S.SaveProblem, match="read-only"):
            S.restore(slot, backup)
        assert len(S.list_backups(slot)) == 1
    finally:
        path.chmod(0o644)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows locks files")
def test_a_save_another_program_holds(slot):
    doc = with_edits(slot)
    with open(slot.folder / S.SAVE, "rb"):      # readable, not replaceable
        assert "Another program" in refused(slot, doc)
    S.save(doc)


@pytest.mark.parametrize("what", ["extra", "wrong", "none"])
def test_a_new_save_that_came_out_wrong_is_thrown_away(
        slot, what, monkeypatch):
    doc = with_edits(slot)
    real = S._edited_body

    def bad(*args):
        body, wanted = real(*args)
        items = Y.bag_items()
        if what == "extra":
            items[3][1]["_stackCount"] = 9
        return (Y.save_body(items) if what != "wrong" else body[:-1]), wanted
    monkeypatch.setattr(S, "_edited_body", bad)
    refused(slot, doc)


def test_a_disk_that_gives_back_other_bytes(slot, monkeypatch):
    doc = with_edits(slot)
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: real(p)[
        :-1 if p.name.endswith("-new") else None])
    before = {n: real(slot.folder / n) for n in (S.SAVE, S.LOBBY)}
    with pytest.raises(S.SaveProblem, match="old one was kept"):
        S.save(doc)
    assert {p.name: real(p) for p in slot.folder.iterdir()} == before


# ── stopping at every step ─────────────────────────────────────────────


class Killed(BaseException):
    """CDUMM ended here: nothing after it runs either."""


#: every step that touches the disk
STEPS = [(os, "replace"), (os, "fsync"), (shutil, "copymode"),
         (Path, "read_bytes"), (Path, "mkdir"), (Path, "unlink"),
         (S, "_write_new")]


def stop_at(monkeypatch, n: int, how: type[BaseException]) -> list[int]:
    """Make the ``n``th step fail; one that is ``Killed`` and every later
    one do nothing at all, and half of a file being written is there."""
    count = [0]

    def wrap(owner, name):
        real = getattr(owner, name)

        def step(*a, **k):
            count[0] += 1
            if count[0] == n or (how is Killed and count[0] > n):
                if name == "_write_new" and count[0] == n:
                    with open(a[0], "wb") as f:
                        f.write(a[1][:len(a[1]) // 2])
                raise how(13, "no") if how is not Killed else how()
            return real(*a, **k)
        monkeypatch.setattr(owner, name, step)
    for owner, name in STEPS:
        wrap(owner, name)
    return count


@pytest.mark.parametrize("how", [Killed, PermissionError, OSError,
                                 KeyboardInterrupt])
def test_a_save_stopped_anywhere_loses_nothing(slot, how):
    before = state(slot.folder)
    n, kept_old = 0, 0
    while True:
        n += 1
        doc = with_edits(slot)
        with pytest.MonkeyPatch.context() as mp:
            count = stop_at(mp, n, how)
            try:
                S.save(doc)
                stopped = False
            except (S.SaveProblem, Killed, KeyboardInterrupt):
                stopped = True
        now = state(slot.folder)
        assert now[S.LOBBY] == before[S.LOBBY]
        if now[S.SAVE] == before[S.SAVE]:
            assert stopped
            kept_old += 1
        else:                                   # whole, and as asked
            assert S.open_save(slot, CATALOG).money.value == 100_000
            for name in now:
                (slot.folder / name).unlink()
            old = S.list_backups(slot)[0]
            assert S.restore(slot, old) is None
            assert state(slot.folder) == before
        if how is not Killed:
            assert now.keys() == before.keys()  # nothing left lying about
        if count[0] < n:
            break
    assert n > 12 and kept_old > 10
    # what is listed as a backup is whole
    for b in S.list_backups(slot):
        assert not b.about.problem
        assert {n: h for n, h in state(b.folder).items() if n in before} \
            == before


@pytest.mark.parametrize("how", [Killed, PermissionError, KeyboardInterrupt])
def test_a_restore_stopped_anywhere_can_be_repeated(slot, how):
    old = state(slot.folder)
    doc = with_edits(slot)
    done, backup = S.save(doc)
    # the game saved since: both files are other ones now
    Y.write_slot(slot.folder, lobby=Y.lobby_body("later", counter=5009),
                 save=F.decode(done._raw))
    new = {n: (slot.folder / n).read_bytes() for n in (S.SAVE, S.LOBBY)}
    n = 0
    while True:
        n += 1
        with pytest.MonkeyPatch.context() as mp:
            count = stop_at(mp, n, how)
            try:
                S.restore(slot, backup)
                stopped = False
            except (S.SaveProblem, Killed, KeyboardInterrupt):
                stopped = True
        now = state(slot.folder)
        whole = {k: now[k] for k in (S.SAVE, S.LOBBY)}
        was = {k: hashlib.sha256(d).hexdigest() for k, d in new.items()}
        if not stopped:
            assert now == old
        elif how is PermissionError:
            assert now == was                   # all of it, or none
        else:
            # one file at a time, the save first: the later counter stays
            assert whole in (was, old, {**was, S.SAVE: old[S.SAVE]})
        if count[0] < n:
            break
        for k, d in new.items():
            (slot.folder / k).write_bytes(d)
    assert n > 14


def test_a_half_written_file_from_before_is_no_trouble(slot):
    left = slot.folder / "save.save.0123.cdumm-new"
    left.write_bytes(b"half")
    S.save(with_edits(slot))
    assert sorted(state(slot.folder)) == [S.LOBBY, S.SAVE]


def test_two_saves_at_one_moment_do_not_mix(slot, monkeypatch):
    """The second one starts when all of the first one's checks are over."""
    one, two = S.open_save(slot, CATALOG), S.open_save(slot, CATALOG)
    one.set(S.MONEY, S.MONEY, 111)
    two.set(S.MONEY, S.MONEY, 222)
    real, seen = S._replace, []

    def replace_(new, path):
        if path.name == S.SAVE and not seen:
            seen.append(new)
            whole = new.read_bytes()
            other = S._write_beside(path, b"half of the other one")
            assert other != new and new.read_bytes() == whole
        real(new, path)
    monkeypatch.setattr(S, "_replace", replace_)
    S.save(one)
    assert seen and S.summary(slot).money == 111
    with pytest.raises(S.SaveChanged):
        S.save(two)

    def written_over(new, path):                # right after it was in place
        real(new, path)
        if path.name == S.SAVE:
            path.write_bytes(b"the other one's")
    doc = with_edits(slot)
    monkeypatch.setattr(S, "_replace", written_over)
    with pytest.raises(S.SaveChanged, match="aren't in it"):
        S.save(doc)
    assert doc.changes()


def test_a_real_kill_while_replacing(slot, tmp_path):
    """The same with a process that really ends."""
    before = state(slot.folder)
    script = tmp_path / "child.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "from cdumm.engine import save_editor as S\n"
        "S.app_data_dir = lambda: Path(sys.argv[2])\n"
        "S.game_running = lambda: False\n"
        "doc = S.open_save(S.Slot('Slot 0', Path(sys.argv[1])))\n"
        "doc.set(S.MONEY, S.MONEY, 1)\n"
        "real = os.replace\n"
        "def stop(a, b):\n"
        "    if str(b).endswith('save.save'):\n"
        "        os._exit(9)\n"
        "    real(a, b)\n"
        "os.replace = stop\n"
        "S.save(doc)\n", encoding="utf-8")
    src = Path(S.__file__).resolve().parents[2]
    got = subprocess.run(
        [sys.executable, "-B", str(script), str(slot.folder),
         str(tmp_path / "cdumm")], env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True, timeout=120, check=False)
    assert got.returncode == 9, got.stderr
    now = state(slot.folder)
    (left,) = now.keys() - before.keys()
    assert re.fullmatch(r"save\.save\.\w+\.cdumm-new", left)
    assert now.pop(left) and now == before
    assert len(S.list_backups(slot)) == 1


# ── backups ────────────────────────────────────────────────────────────


def test_backups_are_listed_and_restored(slot, tmp_path):
    before = state(slot.folder)
    _done, first = S.save(with_edits(slot))
    edited = state(slot.folder)
    (listed,) = S.list_backups(slot)
    assert listed == first
    assert (listed.about.money, listed.about.name) == (
        34567, "Before the bridge")
    assert not listed.folder.is_relative_to(slot.folder.parents[1])
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d-\d\d-\d\d",
                        listed.folder.name)
    second = S.restore(slot, listed)
    assert state(slot.folder) == before
    assert second.about.money == 100_000
    got = S.list_backups(slot)
    assert {b.folder for b in got} == {first.folder, second.folder}
    S.restore(slot, second)                     # and back again
    assert state(slot.folder) == edited
    assert len(S.list_backups(slot)) == 3
    # the edited save opened before all this is as it is on the disk again
    assert not S.find_slots(first.folder)


def test_backups_belong_to_one_save(slot, tmp_path):
    _done, backup = S.save(with_edits(slot))
    other = S.Slot("Slot 0", Y.write_slot(
        tmp_path / "saves" / "987654321" / "slot0"))
    assert S.list_backups(other) == []
    with pytest.raises(S.SaveProblem, match="another save"):
        S.restore(other, backup)


def test_a_restore_that_is_refused(slot, monkeypatch):
    _done, backup = S.save(with_edits(slot))
    before = state(slot.folder)
    monkeypatch.setattr(S, "game_running", lambda: True)
    with pytest.raises(S.GameRunning):
        S.restore(slot, backup)
    monkeypatch.setattr(S, "game_running", lambda: False)
    path = backup.folder / S.LOBBY
    raw = path.read_bytes()
    path.write_bytes(F.encode(raw, Y.lobby_body("swapped")))
    with pytest.raises(S.SaveProblem, match="damaged"):
        S.restore(slot, backup)
    path.unlink()
    with pytest.raises(S.SaveProblem, match="damaged"):
        S.restore(slot, backup)
    assert state(slot.folder) == before
    assert len(S.list_backups(slot)) == 1       # still there, with its problem
    assert S.list_backups(slot)[0].about.problem


@pytest.mark.parametrize("name", [S.SAVE, S.LOBBY])
def test_a_restored_file_another_program_writes_over_is_told(
        slot, monkeypatch, name):
    doc = S.open_save(slot, CATALOG)
    doc.set(S.MONEY, doc.money.name, 5)
    _doc, backup = S.save(doc)
    real = S._replace

    def raced(new, path):
        real(new, path)
        if path.name == name:
            path.write_bytes(b"someone else's")
    monkeypatch.setattr(S, "_replace", raced)
    with pytest.raises(S.SaveChanged, match="Restore the backup again"):
        S.restore(slot, backup)


def test_what_raises_health_for_good_is_left_alone():
    assert "adds to your character" in I.rule(CATALOG, Y.VITALITY).note


def test_a_damaged_or_emptied_slot_can_be_restored(slot):
    before = state(slot.folder)
    _done, backup = S.save(with_edits(slot))
    (slot.folder / S.SAVE).write_bytes(b"ruined")
    (slot.folder / S.LOBBY).unlink()
    kept = S.restore(slot, backup)
    assert state(slot.folder) == before
    assert (kept.folder / S.SAVE).read_bytes() == b"ruined"
    shutil.rmtree(slot.folder)
    assert S.restore(slot, backup) is None
    assert state(slot.folder) == before


@pytest.mark.parametrize("lost", [S.SAVE, S.LOBBY])
def test_a_slot_with_one_file_comes_back_as_it_was(slot, lost, monkeypatch):
    """Restoring can always be taken back, also over half a save."""
    _done, backup = S.save(with_edits(slot))
    (slot.folder / lost).unlink()
    half = state(slot.folder)
    kept = S.restore(slot, backup)
    whole = state(slot.folder)
    assert len(whole) == 2
    # one that fails half way leaves both files
    real = os.replace

    def stuck(a, b):
        if Path(b).parent == slot.folder and "cdumm-new" in str(a) \
                and Path(b).name != lost and not stuck.done:
            stuck.done = True
            raise OSError(28, "no")
        real(a, b)
    stuck.done = False
    monkeypatch.setattr(os, "replace", stuck)
    monkeypatch.setattr(S, "_tries", lambda: iter([True]))
    with pytest.raises(S.SaveProblem):
        S.restore(slot, kept)
    assert state(slot.folder) == whole
    monkeypatch.undo()
    monkeypatch.setattr(S, "app_data_dir", lambda: backup.folder.parents[2])
    monkeypatch.setattr(S, "game_running", lambda: False)
    again = S.restore(slot, kept)
    assert state(slot.folder) == half
    S.restore(slot, again)
    assert state(slot.folder) == whole


def test_a_save_that_is_gone_can_still_be_restored(tmp_path, monkeypatch):
    top = tmp_path / "place" / "save"
    monkeypatch.setattr(S, "default_save_folder", lambda: top)
    for name in ("111/slot0", "222/slot0", "222/slot3"):
        Y.write_slot(top / name)
    slots = S.find_slots()
    assert [s.label for s in slots] == [
        "Account 1, slot 0", "Account 2, slot 0", "Account 2, slot 3"]
    for s in slots[1:]:
        S.save(with_edits(s))
    assert S.find_slots() == slots              # nothing twice, none gone
    before = state(slots[2].folder)
    shutil.rmtree(slots[2].folder)
    shutil.rmtree(slots[1].folder.parent)       # the whole account
    got = S.find_slots()
    assert [s.label for s in got] == [s.label for s in slots]
    assert [s.gone for s in got] == [False, True, True]
    assert "restore a backup" in S.summary(got[2]).problem
    assert "222" not in repr(got) + S.summary(got[2]).problem
    # not where they never were
    Y.write_slot(tmp_path / "other" / "slot5")
    assert [s.label for s in S.find_slots(tmp_path / "other")] == ["Slot 5"]
    shutil.rmtree(top)                          # and when nothing is left
    assert [s.label for s in S.find_slots()] == [
        "Slot 0", "Slot 3"]
    (backup,) = S.list_backups(got[2])
    assert S.restore(got[2], backup) is None
    assert state(got[2].folder).keys() == before.keys()
    assert [s.gone for s in S.find_slots()] == [True, False]


def test_a_backup_folder_that_names_another_place_is_left_out(slot):
    _done, backup = S.save(with_edits(slot))
    top = slot.folder.parents[1]
    shutil.rmtree(slot.folder)
    assert [s.gone for s in S.find_slots(top)] == [True]
    about = backup.folder / "about.json"
    for place in (str(top / "9" / "slot9"), 5, None):
        info = json.loads(about.read_bytes())
        about.write_text(json.dumps({**info, "place": place}))
        assert S.find_slots(top) == []


def test_a_restore_that_cannot_be_undone_says_so(slot, monkeypatch):
    _done, backup = S.save(with_edits(slot))
    Y.write_slot(slot.folder, lobby=Y.lobby_body(counter=5009))
    real, seen = os.replace, []

    def stuck(a, b):
        if Path(b).parent == slot.folder:
            seen.append(b)
            if len(seen) > 1:
                raise PermissionError(13, "no")
        real(a, b)
    monkeypatch.setattr(os, "replace", stuck)
    with pytest.raises(S.SaveProblem, match="Only one of"):
        S.restore(slot, backup)
    monkeypatch.undo()
    assert sorted(state(slot.folder)) == [S.LOBBY, S.SAVE]


def test_no_backup_no_save(slot, tmp_path):
    (tmp_path / "cdumm").write_text("a file where the folder should be")
    assert "backup" in refused(slot, with_edits(slot))


def test_a_backup_that_fails_leaves_nothing_behind(slot, monkeypatch):
    doc, backup = S.save(with_edits(slot))
    doc.set(S.MONEY, doc.money.name, doc.money.value + 1)
    home, was = backup.folder.parent, state(backup.folder)

    def full(path, *_a):
        if path.is_dir():
            assert path.suffix == ".part"
        else:
            path.write_bytes(b"half")
        raise OSError(28, "no room")
    for name in ("_write_new", "_replace"):
        with monkeypatch.context() as mp:
            mp.setattr(S, name, full)
            assert "backup" in refused(slot, doc)
        assert list(home.iterdir()) == [backup.folder]
    assert state(backup.folder) == was


def test_a_good_backup_clears_those_left_over(slot):
    doc, backup = S.save(with_edits(slot))
    doc.set(S.MONEY, doc.money.name, doc.money.value + 1)
    home, was = backup.folder.parent, state(backup.folder)
    other = home.with_name("slot9-0123456789abcdef")
    old = home / "2026-01-02 03-04-05.part"
    new = home / "2026-01-02 03-04-06.part"        # may be another CDUMM's
    for p in (old, new, other / old.name):
        p.mkdir(parents=True)
        (p / S.SAVE).write_bytes(b"half")
    for p in (old, other / old.name, backup.folder):
        os.utime(p, (1, 1))
    _done, second = S.save(doc)
    assert set(home.iterdir()) == {backup.folder, second.folder, new}
    assert (other / old.name / S.SAVE).is_file()
    assert state(backup.folder) == was


def test_nothing_private_is_logged_or_shown(slot, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    doc = with_edits(slot)
    said = [repr(slot), repr(S.summary(slot))]
    _done, backup = S.save(doc)
    # about.json does hold the place, to put a lost save back
    said += [repr(backup), backup.folder.parent.name,
             repr(S.find_slots(slot.folder.parents[1]))]
    for n in range(1, 40):
        doc = with_edits(slot)
        with pytest.MonkeyPatch.context() as mp:
            stop_at(mp, n, (PermissionError, FileNotFoundError)[n % 2])
            for f in (lambda d=doc: S.save(d),
                      lambda: S.restore(slot, backup)):
                try:
                    f()
                except S.SaveProblem as e:
                    said.append("".join(traceback.format_exception(e)[1:]))
    text = caplog.text + "\n".join(said)
    assert "not written" in text
    assert ACCOUNT not in text and str(slot.folder) not in text


def test_the_running_game_is_seen(monkeypatch):
    monkeypatch.undo()
    from cdumm.engine import game_monitor, reshade_preset
    monkeypatch.setattr(game_monitor, "find_game_process", lambda: None)
    names = ["explorer.exe"]
    monkeypatch.setattr(
        reshade_preset.psutil, "process_iter",
        lambda _a: [type("P", (), {"info": {"name": n}}) for n in names])
    assert not S.game_running()
    for name in ("CrimsonDesert.exe", "CrimsonDesert_Steam"):
        names[:] = ["explorer.exe", name]
        assert S.game_running()
    names.clear()
    monkeypatch.setattr(game_monitor, "find_game_process", lambda: 42)
    assert S.game_running()
