"""Updates, reimports and leftovers of a mod that came as several cards.

One file of an archive dropped by itself updates the card it is on, not
the whole mod; a new version finds the card of each of its files, also
when the file of the mod's own card is gone; Reimport from source keeps
the game files that came with a JSON; and what an import can't use is
named, with the reason.

Same synthetic game and made-up mods as ``test_import_keeps_every_part``.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import import_handler as I
from cdumm.engine.apply_engine import (
    aggregate_json_mods_into_synthetic_patches as aggregate,
)
from cdumm.engine.mod_source_path import resolve_reimport_source
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.gui import fluent_window as fw
from cdumm.gui.fluent_window import CdummWindow
from tests.test_import_keeps_every_part import (
    LAYOUTS,
    Bench,
    _byte_patch,
    _f3,
    _pack,
)
from tests.test_new_files_beside_field_json import (
    DATA,
    NEW,
    _bench,
    added,
)

THING = "gamedata/thing.prefab"
TWO = {"a.field.json": _f3("Helmet Colours", 1),
       "b.field.json": _f3("Sword Damage", 2)}


@pytest.fixture(params=["folder", "zip", "7z"])
def bench(request, tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch, request.param)
    yield b
    b.db.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch)
    yield b
    b.db.close()


def _run(b: Bench, sql: str, *args) -> None:
    b.db.connection.execute(sql, args)
    b.db.connection.commit()


def _on(b: Bench) -> None:
    _run(b, "UPDATE mods SET enabled = 1")


def _value(b: Bench, mod_id: int) -> int:
    return b.source(mod_id)["intents"][0]["new"]


def _window(b: Bench) -> SimpleNamespace:
    return SimpleNamespace(_db=b.db, _mod_manager=b.mm)


def _drop_alone(b: Bench, path: Path) -> I.ModImportResult:
    """What the window does for a drop whose 'Update Mod?' got a yes."""
    win = _window(b)
    mid, name, _level = CdummWindow._find_existing_mod(win, path)
    b.mm.rename_mod(mid, f"{name} (updating)")
    r = I.import_from_natt_format_3(
        path, b.game.dir, b.db, SnapshotManager(b.db),
        b.game.cdmods / "deltas")
    assert not r.error, r.error
    done = fw._hand_over_companions(win, mid, r.mod_id, name)
    assert done.state_goes_on and not done.keep_old
    b.mm.remove_mod(mid)
    return r


def _reimport(b: Bench, mod_id: int) -> I.ModImportResult:
    """Reimport from source, as the worker does it."""
    mod = next(m for m in b.mm.list_mods() if m["id"] == mod_id)
    src = Path(resolve_reimport_source(mod, b.game.dir))
    kind = I.detect_format(src)
    if kind == "folder":
        run = I.import_from_folder
    elif json.loads(src.read_text(encoding="utf-8")).get("format") == 3:
        run = I.import_from_natt_format_3
    else:
        run = I.import_from_json_patch
    r = run(src, b.game.dir, b.db, SnapshotManager(b.db),
            b.game.cdmods / "deltas", existing_mod_id=mod_id)
    b.db.connection.commit()
    return r


# ── one file of the mod, dropped by itself ──────────────────────────────


def test_one_file_of_a_bundle_updates_only_its_card(folder, tmp_path):
    folder.drop(TWO, name="Bundle")
    _on(folder)
    a, b = (c[0] for c in folder.cards())
    p = tmp_path / "Sword Damage.json"
    p.write_text(_f3("Sword Damage", 9), encoding="utf-8")
    assert CdummWindow._find_existing_mod(_window(folder), p)[:2] == (
        b, "Sword Damage")
    assert CdummWindow._match_existing_by_name(_window(folder), p) == b
    r = _drop_alone(folder, p)
    assert {c[0] for c in folder.cards()} == {a, r.mod_id}
    assert _value(folder, a) == 1 and _value(folder, r.mod_id) == 9
    # ... and that card still belongs to the mod
    folder.drop({**TWO, "b.field.json": _f3("Sword Damage", 12)},
                name="Bundle", mod_id=a)
    assert {c[0] for c in folder.cards()} == {a, r.mod_id}
    assert _value(folder, r.mod_id) == 12


@pytest.mark.parametrize("files", LAYOUTS.values(), ids=LAYOUTS)
def test_the_json_of_an_overlay_updates_only_its_card(folder, tmp_path, files):
    first = folder.drop({**files, "x.field.json": _f3("Made Up")})
    main, (second, *_rest) = folder.cards()
    p = tmp_path / "Made Up.json"
    p.write_text(_f3("Made Up", 9), encoding="utf-8")
    assert CdummWindow._find_existing_mod(_window(folder), p)[0] == second
    r = _drop_alone(folder, p)
    assert [c[0] for c in folder.cards()] == [first.mod_id, r.mod_id]
    assert folder.cards()[0] == main and _value(folder, r.mod_id) == 9


def test_the_whole_archive_still_updates_the_mod(folder, tmp_path):
    first = folder.drop({**LAYOUTS["cb"], "x.field.json": _f3("Made Up")})
    drop = tmp_path / "again" / "Made Up"
    for rel, data in {**LAYOUTS["cb"], "x.field.json": _f3("Made Up")}.items():
        (drop / rel).parent.mkdir(parents=True, exist_ok=True)
        (drop / rel).write_bytes(
            data if isinstance(data, bytes) else data.encode())
    _run(folder, "UPDATE mods SET priority = 0 WHERE id != ?", first.mod_id)
    assert CdummWindow._find_existing_mod(
        _window(folder), drop)[0] == first.mod_id


def test_a_part_the_user_removed_comes_back_as_a_new_mod(folder, tmp_path):
    folder.drop({**LAYOUTS["cb"], "x.field.json": _f3("Made Up")})
    folder.mm.remove_mod(folder.cards()[1][0])
    p = tmp_path / "Made Up.json"
    p.write_text(_f3("Made Up", 9), encoding="utf-8")
    assert CdummWindow._find_existing_mod(_window(folder), p) is None


# ── Reimport from source ────────────────────────────────────────────────


@pytest.mark.parametrize("patch", [
    {"x.field.json": _f3("Made Up")}, {"x.json": _byte_patch("Made Up")}],
    ids=["field-json", "byte-patch"])
def test_a_reimport_keeps_the_files_that_came_with_a_json(
        bench, tmp_path, patch):
    loose = {} if "x.json" in patch else {THING: b"modded"}
    r = bench.drop({**patch, NEW: DATA, **loose,
                    **({"y.field.json": _f3("Made Up")} if not loose else {})})
    assert r.error is None, r.error

    def held():
        return (added(bench, tmp_path), len(bench.cards()),
                [c[0] for c in bench.db.connection.execute(
                    "SELECT entry_path FROM mod_deltas WHERE mod_id = ? "
                    "ORDER BY entry_path", (r.mod_id,))])
    before = held()
    assert before[0] == {r.mod_id: [NEW]}
    for _ in range(2):
        bench.n += 1
        again = _reimport(bench, r.mod_id)
        assert again.error is None, again.error
        assert held() == before


def test_a_version_without_the_files_takes_them_off(folder, tmp_path):
    r = folder.drop({"x.field.json": _f3("Made Up"), NEW: DATA})
    folder.drop({"x.field.json": _f3("Made Up", 2)}, mod_id=r.mod_id)
    assert added(folder, tmp_path) == {}
    folder.n += 1
    _reimport(folder, r.mod_id)
    assert added(folder, tmp_path) == {}
    assert _value(folder, r.mod_id) == 2


def test_the_game_files_card_can_be_reimported(bench, tmp_path):
    r = bench.drop({**TWO, NEW: DATA, THING: b"modded"}, name="Bundle")
    assert r.error is None, r.error
    card = next(c for c in bench.cards() if c[3])
    assert card[1] == "Bundle Game Files"
    bench.n += 1
    again = _reimport(bench, card[0])
    assert again.error is None, again.error
    assert again.mod_id == card[0]
    assert len(bench.cards()) == 3
    assert added(bench, tmp_path) == {card[0]: [NEW]}
    # a new version replaces its files, on the same card
    _on(bench)
    bench.drop({**TWO, THING: b"modded"}, name="Bundle", mod_id=r.mod_id)
    assert next(c[0] for c in bench.cards() if c[3]) == card[0]
    assert added(bench, tmp_path) == {}
    assert bench.enabled()[card[0]] == 1


@pytest.mark.parametrize("files", [
    {**LAYOUTS["cb"], f"files/{NEW}": DATA}, {**LAYOUTS["pack"], NEW: DATA}],
    ids=["cb", "pack"])
def test_a_reimport_of_an_overlay_leaves_the_other_cards_alone(
        bench, tmp_path, files):
    r = bench.drop({**files, "x.field.json": _f3("Made Up")})
    second = bench.cards()[1][0]
    p = tmp_path / "newer.field.json"
    p.write_text(_f3("Made Up", 9), encoding="utf-8")
    I.import_from_natt_format_3(
        p, bench.game.dir, bench.db, SnapshotManager(bench.db),
        bench.game.cdmods / "deltas", existing_mod_id=second)
    _on(bench)
    held = added(bench, tmp_path)
    assert NEW in held[r.mod_id]
    bench.n += 1
    again = _reimport(bench, r.mod_id)
    assert again.error is None and again.mod_id == r.mod_id, again.error
    assert added(bench, tmp_path) == held
    assert _value(bench, second) == 9
    assert bench.enabled() == {r.mod_id: 1, second: 1}


# ── files that can't be read ────────────────────────────────────────────


@pytest.mark.parametrize("files", [*LAYOUTS.values(),
                                   {"good.field.json": _f3("Made Up")}],
                         ids=[*LAYOUTS, "field-json"])
def test_a_broken_json_is_named_with_what_is_wrong(bench, files):
    r = bench.drop({**files, "cut.field.json": _f3("Made Up")[:-9],
                    "list.field.json": "[]", "notes.json": '{"a": 1}'})
    assert r.error is None, r.error
    assert len(bench.cards()) == 1
    for name in ("cut.field.json (", "list.field.json (", "notes.json ("):
        assert name in r.info
    assert "could not be read as a mod" in r.info


# ── an update that holds fewer or more files ────────────────────────────


def test_an_update_without_the_main_file_goes_on_the_right_card(bench):
    r = bench.drop(TWO, name="Bundle")
    _on(bench)
    a, b = (c[0] for c in bench.cards())
    r = bench.drop({"b.field.json": _f3("Sword Damage", 7)}, name="Bundle",
                   mod_id=r.mod_id)
    assert r.error is None and r.mod_id == b
    assert _value(bench, a) == 1 and _value(bench, b) == 7
    assert bench.enabled() == {a: 0, b: 1}
    assert "Helmet Colours" in r.info and "switched them off" in r.info


def test_two_byte_patches_from_a_folder_update_from_any_archive(bench):
    kind, bench.kind = bench.kind, "folder"
    first = bench.drop({"a.json": _byte_patch("Aye"),
                        "b.json": _byte_patch("Bee", b"U")})
    assert len(bench.cards()) == 2
    _on(bench)
    bench.kind = kind
    r = bench.drop({"a.json": _byte_patch("Aye", b"V"),
                    "b.json": _byte_patch("Bee", b"W")}, mod_id=first.mod_id)
    assert r.error is None, r.error
    assert set(bench.enabled().values()) == {1} and len(bench.cards()) == 2
    assert [bench.source(c[0])["patches"][0]["changes"][0]["patched"]
            for c in bench.cards()] == [b"V".hex(), b"W".hex()]
    assert "not installed" not in (r.info or "")


@pytest.mark.parametrize("patch", [
    _byte_patch("Made Up"), _f3("Made Up")], ids=["byte-patch", "field-json"])
def test_the_old_json_is_gone_once_the_mod_is_a_pack(bench, patch):
    first = bench.drop({"p.json": patch})
    _run(bench, "UPDATE mods SET enabled = 1, disabled_patches = '[0]'")
    r = bench.drop(_pack(), mod_id=first.mod_id)
    assert r.error is None and r.mod_id == first.mod_id, r.error
    assert bench.db.connection.execute(
        "SELECT json_source, disabled_patches FROM mods").fetchall() == [
            (None, None)]
    assert aggregate(bench.db)[0]["patches"] == []


# ── options ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [THING, NEW], ids=["replaced", "new"])
@pytest.mark.parametrize("files", [
    {"x.field.json": _f3("Made Up")}, TWO, _pack() | TWO],
    ids=["one", "two", "pack"])
def test_files_for_one_game_path_are_options(bench, tmp_path, files, path):
    r = bench.drop({**files, f"Option Blue/{path}": b"blue" * 9,
                    f"Option Red/{path}": b"red" * 9})
    assert r.error is None, r.error
    assert not any(NEW in v for v in added(bench, tmp_path).values())
    assert not bench.db.connection.execute(
        "SELECT 1 FROM mod_deltas WHERE entry_path = ?", (THING,)).fetchall()
    assert f"Option Blue/{path}" in r.info and f"Option Red/{path}" in r.info
    assert "only the one you want" in r.info


def test_the_same_file_twice_is_no_option(folder, tmp_path):
    r = folder.drop({"x.field.json": _f3("Made Up"), f"One/{NEW}": DATA,
                     f"Two/{NEW}": DATA})
    assert added(folder, tmp_path) == {r.mod_id: [NEW]}
    assert "not installed" not in r.info


# ── the window's update ─────────────────────────────────────────────────


def _hand_over(b: Bench, old: int, new: int, name: str):
    done = fw._hand_over_companions(_window(b), old, new, name)
    if not done.keep_old:
        b.mm.remove_mod(old)
    return done


def test_a_refused_part_stays_on_and_with_the_mod(folder):
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up", 5)})
    second = folder.cards()[1][0]
    _on(folder)
    new = folder.drop({**files, "x.field.json": _f3(
        "Made Up", 7, key=4_000_000_000)})
    done = _hand_over(folder, first.mod_id, new.mod_id, "Made Up")
    assert done.kept == ["Made Up"] and not done.off
    assert "Made Up" in fw._hand_over_notes(done)[0]
    assert folder.enabled()[second] == 1 and _value(folder, second) == 5
    # the next version finds it
    folder.drop({**files, "x.field.json": _f3("Made Up", 8)},
                mod_id=new.mod_id)
    assert {c[0] for c in folder.cards()} == {new.mod_id, second}
    assert _value(folder, second) == 8


def test_a_refused_main_file_keeps_its_card(folder):
    first = folder.drop(TWO, name="Bundle")
    _on(folder)
    new = folder.drop({"a.field.json": _f3("Helmet Colours", 5,
                                           key=4_000_000_000),
                       "b.field.json": _f3("Sword Damage", 6)}, name="Bundle")
    done = _hand_over(folder, first.mod_id, new.mod_id, "Helmet Colours")
    assert done.keep_old and not done.state_goes_on
    assert _value(folder, first.mod_id) == 1
    assert folder.enabled() == {first.mod_id: 1, new.mod_id: 1}


def test_a_part_that_is_gone_is_switched_off_and_named(folder):
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up")})
    second = folder.cards()[1][0]
    _on(folder)
    new = folder.drop(files)
    done = _hand_over(folder, first.mod_id, new.mod_id, "Made Up")
    assert folder.enabled()[second] == 0
    assert done.off and done.off[0] in fw._hand_over_notes(done)[0]


def test_the_state_follows_the_file_when_a_new_one_sorts_first(folder):
    parts = {"b.field.json": _f3("Part B", 2), "c.field.json": _f3("Part C", 3)}
    first = folder.drop(parts, name="Bundle")
    _run(folder, "UPDATE mods SET enabled = 1, priority = 7 WHERE id = ?",
         first.mod_id)
    new = folder.drop({"a.field.json": _f3("Part A"), **parts}, name="Bundle")
    done = _hand_over(folder, first.mod_id, new.mod_id, "Part B")
    assert not done.state_goes_on
    rows = {n.lower(): (e, p) for n, e, p in folder.db.connection.execute(
        "SELECT name, enabled, priority FROM mods")}
    assert rows["part a"][0] == 0 and rows["part c"][0] == 0
    assert rows["part b"] == (1, 7)


def test_the_steam_fetch_answers_follow_the_file(folder):
    from cdumm.steam_fetch import offers
    parts = {"b.field.json": _f3("Part B", 2), "c.field.json": _f3("Part C", 3)}
    first = folder.drop(parts, name="Bundle")
    con = folder.db.connection

    def ids():
        return {n.lower(): i for i, n in con.execute(
            "SELECT id, name FROM mods ORDER BY id")}
    offers.mark_offered(con, [{"mod_id": ids()["part b"], "stem": "b"},
                              {"mod_id": ids()["part c"], "stem": "c"}])
    new = folder.drop({"a.field.json": _f3("Part A"), **parts}, name="Bundle")
    _hand_over(folder, first.mod_id, new.mod_id, "Part B")
    now = ids()
    assert set(con.execute("SELECT mod_id, stem FROM steam_fetch_offers "
                           "WHERE offered = 1")) == {
        (now["part b"], "b"), (now["part c"], "c")}


def test_a_mod_of_one_file_keeps_its_state_in_a_bundle(folder):
    first = folder.drop({"b.field.json": _f3("Part B", 2)}, name="Bundle")
    _on(folder)
    new = folder.drop({"a.field.json": _f3("Part A"),
                       "b.field.json": _f3("Part B", 7)}, name="Bundle")
    assert not _hand_over(folder, first.mod_id, new.mod_id,
                          "Part B").state_goes_on
    assert {_value(folder, i): on for i, on in folder.enabled().items()} == {
        1: 0, 7: 1}


# ── files that aren't the game's ────────────────────────────────────────


def test_other_files_are_not_called_game_files(bench):
    junk = ("LICENSE.docx", "src/build.lua", "preview.psd", "credits.csv")
    r = bench.drop({**LAYOUTS["cb"], "x.field.json": _f3("Made Up"),
                    **dict.fromkeys(junk, b"a"), "lost.pac": b"a",
                    "ui/odd.xyz": b"a"})
    assert r.error is None, r.error
    note = next(x for x in r.info.splitlines() if "aren't game files" in x)
    assert "4 other file(s)" in note and all(j in note for j in junk)
    assert "2 game file(s)" in r.info and "lost.pac" in r.info


def test_other_files_beside_a_lone_field_json(folder):
    r = folder.drop({"x.field.json": _f3("Made Up"), "credits.csv": b"a"})
    assert len(folder.cards()) == 1
    assert "1 other file(s)" in r.info and "game file(s) of" not in r.info
