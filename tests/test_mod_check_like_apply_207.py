"""The mod check's report says of a JSON patch what Import and Apply do
with it: the same changes fit, the same don't, and it is the same file
however the mod writes its name.
"""
from __future__ import annotations

import json
import os
import re
import struct
import zipfile
from pathlib import Path

import pytest

from cdumm.engine.mod_diagnostics import diagnose_mod
from tests.test_inplace_byte_patch_guard import TWEAK, make_game
from tests.test_inplace_install import _apply

OUTDATED = ("Mod needs new offsets", "different game version",
            "update the byte offsets")


@pytest.fixture
def game(tmp_path, monkeypatch):
    return make_game(tmp_path, monkeypatch)


def report(tmp_path: Path, game_dir: Path, *patches: dict,
           title: str = TWEAK) -> str:
    mod = tmp_path / "Some Mod.zip"
    with zipfile.ZipFile(mod, "w") as zf:
        zf.writestr("mod.json", json.dumps(
            {"modinfo": {"title": title}, "patches": list(patches)}))
    said = diagnose_mod(mod, game_dir, tmp_path / "none.db", "")
    assert "verification error" not in said.lower(), said
    return said


def of(game, kind: str, *changes: dict, name: str | None = None,
       **more) -> dict:
    return {"game_file": name or game.path(kind), "changes": list(changes),
            **more}


def counts(said: str) -> tuple[int, ...]:
    got = re.search(
        r"Summary: (\d+) verified, (\d+) mismatched, (\d+) skipped", said)
    assert got, said
    return tuple(map(int, got.groups()))


def lost_at(change: dict) -> dict:
    """``change``, made for a file that holds something else there."""
    return {**change, "original": "0badf00d0badf00d"}


# ── the game's data tables ──────────────────────────────────────────────


def test_a_table_patch_that_installs_is_not_called_outdated(game, tmp_path):
    fits = game.change("t206", 40, b"\x05")
    said = report(tmp_path, game.dir, of(game, "t206", fits))
    assert counts(said) == (1, 0, 0)
    assert "All 1 change(s) to the game's data tables (regioninfo)" in said
    assert not any(w in said for w in OUTDATED), said


def test_a_table_patch_that_apply_leaves_out_is_not_called_fine(
        game, tmp_path):
    """Its bytes are there, but the mod doesn't say which game version it
    is for and one byte proves nothing: Apply leaves it out."""
    fits = game.change("t206", 40, b"\x05")
    said = report(tmp_path, game.dir, of(game, "t206", fits),
                  title="Old Region Tweak")
    assert counts(said) == (0, 1, 0)
    assert "1 of 1 change(s) to the game's data tables" in said
    db = game.db()
    game.add_mod(db, "Old Region Tweak", {"t206": [fits]})
    db.close()
    _errors, warnings, _done = _apply(game)
    told = " ".join(warnings)
    why = re.search(r"\[(R-[A-Z]+)\]", said)
    assert why and why.group(1) in told, (said, told)


def test_a_table_patch_without_original_bytes_is_judged_too(game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "t206", {"offset": 40, "patched": "05"}))
    assert counts(said) == (0, 1, 0)
    assert "R-NOORIG" in said


def test_a_tables_count_and_another_files_go_together(game, tmp_path):
    raw = game.change("raw", 10, b"ZZ")
    said = report(tmp_path, game.dir,
                  of(game, "t206", game.change("t206", 40, b"\x05")),
                  of(game, "raw", raw, lost_at(game.change("raw", 30, b"Z"))))
    assert counts(said) == (2, 1, 0)
    assert "CONCLUSION: 1 byte offset(s)" in said


# ── every other file ────────────────────────────────────────────────────


def test_a_change_that_does_not_fit_is_counted_once(game, tmp_path):
    lost = [lost_at(game.change("raw", at, b"Z")) for at in (20, 40, 60)]
    said = report(tmp_path, game.dir,
                  of(game, "raw", game.change("raw", 10, b"ZZ"), *lost))
    assert counts(said) == (1, 3, 0)
    assert said.count("Expected: 0badf00d0badf00d") == 3
    assert "CONCLUSION: 3 byte offset(s)" in said


def test_a_signature_is_read_like_the_patcher_reads_it(game, tmp_path):
    body = game.bodies["raw"][4]
    base = body.find(body[:8]) + 8
    ch = game.change("raw", 40, b"Z")
    said = report(tmp_path, game.dir, of(
        game, "raw", {**ch, "offset": 40 - base}, signature=body[:8].hex()))
    assert counts(said) == (1, 0, 0), said


def test_two_patches_of_one_file_are_tried_together(game, tmp_path):
    """The first makes the file longer, and the second still fits."""
    longer = {**game.change("raw", 10, b"ZZ"), "patched": "5a5a5a5a5a"}
    said = report(tmp_path, game.dir, of(game, "raw", longer),
                  of(game, "raw", game.change("raw", 50, b"YY")))
    assert counts(said) == (2, 0, 0)


def test_a_change_without_original_bytes_is_not_called_verified(
        game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "raw", game.change("raw", 10, b"ZZ"),
        {"offset": 20, "patched": "5a"}))
    assert counts(said) == (1, 0, 1)


def test_a_long_list_is_cut_and_says_so(game, tmp_path):
    n = 50
    said = report(tmp_path, game.dir, of(game, "raw", *(
        lost_at(game.change("raw", at, b"Z")) for at in range(n))))
    assert counts(said) == (0, n, 0)
    assert said.count("MISMATCH in") == 20
    assert "... and 30 more in" in said


@pytest.mark.parametrize("wrong", [
    {"original": None}, {"original": [90, 90]}, {"original": "xyz"},
    {"patched": None}, {"patched": ""},
    {"type": "insert", "patched": "5a", "bytes": None}])
def test_a_mistake_in_the_mods_file_is_not_the_games_version(
        game, tmp_path, wrong):
    said = report(tmp_path, game.dir, of(
        game, "raw", {**game.change("raw", 20, b"Z"), **wrong},
        game.change("raw", 10, b"ZZ")))
    assert counts(said) == (1, 1, 0), said
    assert "change 1:" in said and "mistake in the mod's own file" in said
    assert not any(w in said for w in OUTDATED), said


def test_added_bytes_past_the_end_do_not_fit(game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "raw", {"type": "insert", "offset": 999_999, "bytes": "00",
                      "original": "00"}))
    assert counts(said) == (0, 1, 0)


def test_added_bytes_are_never_called_verified(game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "raw", {"type": "insert", "offset": 10, "bytes": "00",
                      "original": "00"}))
    assert "verified" not in said and "Could not check 1 change(s)" in said
    assert "add bytes, so CDUMM can't check" in said


def test_a_missing_signature_is_named(game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "raw", {**game.change("raw", 10, b"ZZ"), "entry": "Damage"},
        signature="deadbeefdeadbeef"))
    assert counts(said) == (0, 1, 0)
    assert "doesn't have the mod's signature" in said


# ── Import ──────────────────────────────────────────────────────────────


def bring_in(game, tmp_path, route: str, *patches: dict, title: str):
    """The mod as a player adds it: ``(result, its rows)``."""
    from cdumm.engine import import_handler as ih
    from cdumm.engine.snapshot_manager import SnapshotManager
    doc = json.dumps({"modinfo": {"title": title}, "patches": list(patches)})
    db = game.db()
    deltas = game.cdmods / "deltas"
    args = (game.dir, db, SnapshotManager(db), deltas)
    try:
        if route == "zip":
            mod = tmp_path / "Brought.zip"
            with zipfile.ZipFile(mod, "w") as zf:
                zf.writestr("mod.json", doc)
            res = ih.import_from_zip(mod, *args)
        else:
            mod = tmp_path / "Brought"
            mod.mkdir()
            (mod / "mod.json").write_text(doc, encoding="utf-8")
            res = ih.import_from_folder(mod, *args)
        rows = db.connection.execute(
            "SELECT entry_path, delta_path FROM mod_deltas "
            "ORDER BY entry_path").fetchall()
        mods = db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()
        db.connection.execute("UPDATE mods SET enabled = 1")
        db.connection.commit()
        return res, rows, mods[0]
    finally:
        db.close()


@pytest.fixture
def moved(game, monkeypatch):
    """A patch whose bytes are elsewhere in this game's table, and what
    Apply's translator makes of it: the change at offset 40."""
    from cdumm.engine import bytepatch_translate as T
    real = T.translate_group
    old = {"offset": 8, "original": "0badf00d", "patched": "0badf00e"}

    def translate(mod_id, name, gf, changes, *a, **k):
        if [c["offset"] for c in changes] == [8]:
            changes = [game.change("t206", 40, b"\x05")]
        return real(mod_id, name, gf, changes, *a, **k)
    monkeypatch.setattr(T, "translate_group", translate)
    return old


@pytest.mark.parametrize("route", ["zip", "folder"])
@pytest.mark.parametrize("beside", [False, True])
def test_import_takes_a_table_patch_apply_can_move_over(
        game, tmp_path, moved, route, beside):
    more = [of(game, "raw", game.change("raw", 10, b"ZZ"))] if beside else []
    patches = (of(game, "t206", moved), *more)
    said = report(tmp_path, game.dir, *patches)
    assert counts(said) == (1 + beside, 0, 0)
    res, rows, _n = bring_in(game, tmp_path, route, *patches, title=TWEAK)
    assert not res.error, res.error
    assert "can be applied" in res.info and "skipped" not in res.info
    # nothing is stored of the table: Apply makes it from the mod's JSON
    assert [r[1] for r in rows if "regioninfo" in r[0]] == [""]
    assert len(rows) == 1 + beside
    errors, warnings, done = _apply(game)
    assert done and not errors, (errors, warnings)
    assert game.read_entry("t206")[40] == 0x05
    assert (game.read_entry("raw")[10:12] == b"ZZ") is beside


@pytest.mark.parametrize("fits", [False, True])
@pytest.mark.parametrize("ending", [None, ".pabgb"])
def test_a_table_named_with_backslashes_is_applied_too(
        game, tmp_path, moved, fits, ending):
    """It was not taken for translation, and then stopped every mod."""
    name = game.path("t206").replace("/", "\\")
    if ending:
        name = name.rsplit(".", 1)[0] + ending
    ch = game.change("t206", 40, b"\x05") if fits else moved
    res, _rows, _n = bring_in(
        game, tmp_path, "zip", of(game, "t206", ch, name=name),
        of(game, "raw", game.change("raw", 10, b"ZZ")), title=TWEAK)
    assert not res.error, res.error
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("t206")[40] == 0x05
    assert game.read_entry("raw")[10:12] == b"ZZ"


def test_import_passes_over_a_patch_without_changes(game, tmp_path, moved):
    """Its spelling of the name was taken for the table's."""
    res, rows, _n = bring_in(
        game, tmp_path, "zip", of(game, "t206", name="RegionInfo.pabgb"),
        of(game, "t206", moved), title=TWEAK)
    assert not res.error, res.error
    assert "can be applied" in res.info and "skipped" not in res.info
    assert len(rows) == 1
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("t206")[40] == 0x05


def test_import_keeps_the_rest_of_a_mod_whose_table_changes_do_not_fit(
        game, tmp_path):
    fits = game.change("t206", 40, b"\x05")
    res, rows, _n = bring_in(
        game, tmp_path, "zip",
        of(game, "t206", fits, lost_at(game.change("t206", 90, b"\x01"))),
        of(game, "raw", game.change("raw", 10, b"ZZ")), title=TWEAK)
    assert not res.error, res.error
    assert "can't be applied" in res.info
    assert [r[0] for r in rows] == [game.path("raw")]
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("raw")[10:12] == b"ZZ"
    assert game.read_entry("t206") == game.bodies["t206"][4]


def test_import_still_refuses_a_mod_with_nothing_left(game, tmp_path):
    res, rows, mods = bring_in(
        game, tmp_path, "zip",
        of(game, "t206", lost_at(game.change("t206", 40, b"\x05"))),
        title=TWEAK)
    assert "incompatible with the current game version" in res.error
    assert not rows and not mods


# ── the file's name ─────────────────────────────────────────────────────


@pytest.mark.parametrize("write", [
    lambda p: p.replace("/", "\\"),
    lambda p: p.upper(),
    lambda p: p.rsplit("/", 1)[-1],
], ids=["backslashes", "capitals", "bare"])
@pytest.mark.parametrize("kind", ["raw", "t206"])
def test_a_file_is_found_however_its_name_is_written(
        game, tmp_path, kind, write):
    name = write(game.path(kind))
    said = report(tmp_path, game.dir, of(
        game, kind, game.change(kind, 40, b"\x05"), name=name))
    assert "NOT FOUND" not in said and "Status: FOUND in 0008/" in said
    assert counts(said) == (1, 0, 0), said


def test_a_file_the_game_lacks_is_still_said_to_be_missing(game, tmp_path):
    said = report(tmp_path, game.dir, of(
        game, "raw", game.change("raw", 10, b"ZZ"),
        name="gamedata\\no_such_thing.xyz"))
    assert "Status: NOT FOUND" in said
    assert "skipped (not found in PAMTs)" in said


# ── a real game ─────────────────────────────────────────────────────────

GAME = os.environ.get("CDUMM_GAME_DIR", "")


@pytest.mark.skipif(not GAME, reason="needs a game copy (CDUMM_GAME_DIR)")
def test_a_mod_of_an_older_game_that_apply_moves_over(tmp_path, monkeypatch):
    """Made for 1.13's item table: at the offsets it names, today's table
    holds other bytes, and Apply still finds the values by name."""
    from cdumm.engine import bytepatch_translate as T
    from cdumm.engine import json_patch_handler as jph
    from cdumm.engine.source_bank import SourceBank
    from tests.test_bytepatch_translate_game import _native_offset
    fix = Path(__file__).parent / "fixtures" / "vanilla113"
    monkeypatch.setenv("CDUMM_SOURCE_BANK", str(fix))
    monkeypatch.setattr(jph, "get_cdmods_root", lambda *_a: tmp_path / "cd")
    jph._pamt_index_cache.clear()
    src = next(t for t in SourceBank([fix]).tables("iteminfo")
               if t.label == "1.13")
    dec, _why = src.decoder()
    fmt, w = T._NATIVE_W[dict(dec.spec())["max_endurance"]]
    changes = []
    for rec in src.records().values():
        p = _native_offset(src, dec, rec, "max_endurance") \
            if dec.record(rec)["max_endurance"] else None
        if p is None:
            continue
        old = src.body[rec.start + p:rec.start + p + w]
        changes.append({
            "offset": rec.start + p, "original": old.hex(),
            "patched": struct.pack(fmt, struct.unpack(fmt, old)[0] - 1).hex()})
        if len(changes) == 12:
            break
    try:
        said = report(tmp_path, Path(GAME), {
            "game_file": "gamedata/iteminfo.pabgb", "changes": changes},
            title="Durability for game 1.13")
    finally:
        jph._pamt_index_cache.clear()
    ok, lost, skipped = counts(said)
    assert ok >= 11 and ok + lost == 12 and not skipped, said
    assert not any(x in said for x in OUTDATED), said
