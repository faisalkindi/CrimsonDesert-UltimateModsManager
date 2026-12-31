"""In place, a mod that can't be installed is left out whole and named, and
the others install.

Full Applies on ``test_inplace_install``'s made-up signed game.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from cdumm.engine import inplace_install as ip
from cdumm.engine import runtime_apply as RA
from cdumm.engine.apply_engine import ApplyWorker
from cdumm.engine.delta_engine import _make_sparse_patch, save_entry_delta
from cdumm.storage.database import Database
from tests.test_inplace_install import Game, _apply, _revert

MENU = (b'<Root><Items><Item Key="a" v="1"/><Item Key="b" v="5"/>'
        b'<Item Key="c" v="3"/></Items></Root>')


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    monkeypatch.setattr(RA, "runtime_route_offered", lambda *_a: True)
    from cdumm.engine import json_patch_handler as jph
    jph._pamt_index_cache.clear()
    return Game(tmp_path, {
        "menu2": ("mainmenu", ".xml", 1, 0x00, MENU),
        "menu3": ("othermenu", ".xml", 1, 0x00, MENU),
        "two": ("two", ".bin", 1, 0x00, bytes(range(200)))})


def _mods(game, *mods) -> dict[str, int]:
    """Cards of ``(name, {file: changes})``, first = highest priority."""
    db = game.db()
    ids = {name: game.add_mod(db, name, patches, priority=i)
           for i, (name, patches) in enumerate(mods, 1)}
    db.close()
    return ids


def _card(game, name: str, prio: int, rows: list[tuple]) -> int:
    """A card of stored files: (file_path, delta_path, kind, entry_path,
    is_new)."""
    db = game.db()
    mid = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) "
        "VALUES (?, 'paz', 1, ?)", (name, prio)).lastrowid
    db.connection.executemany(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, "
        "byte_end, kind, entry_path, is_new) VALUES (?, ?, ?, 0, 1, ?, ?, ?)",
        [(mid, fp, dp, kind or "byte_delta", ep, new)
         for fp, dp, kind, ep, new in rows])
    db.connection.commit()
    db.close()
    return mid


def _entry(game, name: str, prio: int, kind: str, body: bytes) -> int:
    """A mod that ships one of the game's files whole."""
    idx, off, comp = game.where[kind]
    _stem, _ext, _i, byte2, old = game.bodies[kind]
    p = game.cdmods / f"{name}.entr"
    save_entry_delta(body, {
        "pamt_dir": "0008", "entry_path": game.path(kind), "paz_index": idx,
        "compression_type": byte2 & 15, "flags": idx | byte2 << 16,
        "vanilla_offset": off, "vanilla_comp_size": comp,
        "vanilla_orig_size": len(old), "encrypted": byte2 >> 4 == 3}, p)
    return _card(game, name, prio, [
        (f"0008/{idx}.paz", str(p), None, game.path(kind), 0)])


def _left_out(warnings: list[str]) -> str:
    (msg,) = [w for w in warnings if "can't be installed in place" in w]
    return msg



def _good(game):
    return ("Good", {"raw": [game.change("raw", 10, b"AAAA")]})


def _good_is_in(game) -> bool:
    return game.read_entry("raw")[10:14] == b"AAAA"


def test_a_texture_mod_is_left_out_and_the_other_installs(game):
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert game.read_entry("dds") == game.bodies["dds"][4]
    msg = _left_out(warnings)
    assert msg.startswith("1 mod(s) can't be installed in place and were "
                          "left out. The other mods were installed.")
    assert "- 'Icons': gamedata/icon.dds: textures (.dds)" in msg
    assert "'Good'" not in msg
    assert "runtime plugin (experimental)" in msg
    errors, _w, done = _revert(game)
    assert (errors, done) == ([], True)
    assert game.hashes() == game.pristine


def test_a_mod_is_left_out_whole(game):
    """Its other change would fit, but half a mod is not what its author
    tested."""
    _mods(game, ("Half", {"dds": [game.change("dds", 200, b"\1\2")],
                          "two": [game.change("two", 5, b"ZZ")]}),
          _good(game))
    errors, _w, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert game.read_entry("two") == game.bodies["two"][4]


def test_the_file_two_mods_share_keeps_the_good_mods_change(game):
    _mods(game,
          ("Half", {"dds": [game.change("dds", 200, b"\1\2")],
                    "raw": [game.change("raw", 10, b"BBBB"),
                            game.change("raw", 50, b"BB")]}),
          _good(game))
    errors, _w, done = _apply(game)
    assert (errors, done) == ([], True)
    now, old = game.read_entry("raw"), game.bodies["raw"][4]
    assert now == old[:10] + b"AAAA" + old[14:]


@pytest.mark.parametrize("change, why", [
    ({"type": "insert", "offset": 5, "bytes": "4142"}, "insert bytes"),
    ({"offset": 5, "patched": "4142"}, 'no "original" bytes')],
    ids=["insert", "unchecked"])
def test_a_byte_patch_that_cannot_be_checked(game, change, why):
    _mods(game, ("Blind", {"two": [change]}), _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert game.read_entry("two") == game.bodies["two"][4]
    msg = _left_out(warnings)
    assert "'Blind'" in msg and why in msg


def test_a_file_of_another_size(game):
    _entry(game, "Longer", 1, "two", b"x" * 300)
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert "'Longer': gamedata/two.bin: the mod changes the file's size " \
           "(200 -> 300 bytes)" in _left_out(warnings)


def test_the_next_mods_copy_is_used_when_the_best_does_not_fit(game):
    _entry(game, "Longer", 1, "menu2", MENU + b"      ")
    fits = MENU.replace(b'"5"', b'"7"')
    _entry(game, "Fits", 2, "menu2", fits)
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.read_entry("menu2") == fits
    msg = _left_out(warnings)
    assert "'Longer'" in msg and "'Fits'" not in msg


def test_a_mod_that_replaces_an_archive(game):
    old = (game.dir / "0008" / "1.paz").read_bytes()
    p = game.cdmods / "Whole.bsdiff"
    p.write_bytes(_make_sparse_patch([(len(old) - 4, b"####")]))
    _card(game, "Whole", 1, [("0008/1.paz", str(p), None, None, 0)])
    _entry(game, "Small", 3, "two", b"y" * 200)
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    # a file of the same archive isn't the archive
    assert game.read_entry("two") == b"y" * 200
    msg = _left_out(warnings)
    assert "'Whole': 0008/1.paz: this mod replaces" in msg
    assert "'Small'" not in msg


def test_a_mod_that_adds_a_folder(game):
    src = {}
    for name in ("0.paz", "0.pamt"):
        src[name] = game.cdmods / f"new-{name}"
        src[name].write_bytes((game.dir / "0008" / name).read_bytes())
    _card(game, "Folder", 1, [
        (f"0036/{n}", str(p), None, None, 1) for n, p in src.items()])
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    # Good's patch was made on the folder's copy of the file, but it isn't
    # at fault
    msg = _left_out(warnings)
    assert "'Folder'" in msg and "'Good'" not in msg
    assert not (game.dir / "0036").exists()


def test_a_mod_that_only_changes_an_index_is_named(game):
    """It was passed over without a word."""
    p = game.cdmods / "Index.bsdiff"
    p.write_bytes(_make_sparse_patch([(0, b"#")]))
    _card(game, "Index", 1, [("0008/0.pamt", str(p), None, None, 0)])
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert "'Index': 0008/0.pamt: this mod changes the archive index" \
        in _left_out(warnings)


def _xml(game, name: str, prio: int, key: str, value: str,
         files=("menu2",), folder: str = "") -> int:
    p = game.cdmods / f"{name}.patch"
    p.write_text(f'<xml-patch><set find="Item" key="{key}" attr="v" '
                 f'value="{value}"/></xml-patch>', encoding="utf-8")
    rows = []
    for kind in files:
        own = p.with_name(f"{name}-{kind}.patch")
        own.write_bytes(p.read_bytes())
        rows.append((folder + game.path(kind), str(own), "xml_patch",
                     None, 0))
    return _card(game, name, prio, rows)


def test_an_xml_change_has_its_mods_name(game):
    _xml(game, "Xml", 1, "a", "12345")
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert "'Xml': gamedata/mainmenu.xml: " in _left_out(warnings)


def test_of_two_mods_in_one_file_only_the_one_at_fault_goes(game):
    """Together they are too long; only the one of higher priority is too
    long by itself, so the other gets its place back."""
    _xml(game, "Longer", 1, "a", "12345")
    _entry(game, "Other", 4, "two", b"z" * 200)
    _xml(game, "Fits", 2, "b", "9")
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    now = game.read_entry("menu2")
    assert b'Key="b" v="9"' in now and b'Key="a" v="1"' in now
    assert game.read_entry("two") == b"z" * 200
    msg = _left_out(warnings)
    assert "'Longer'" in msg
    assert "'Fits'" not in msg and "'Other'" not in msg


def _whole_menu(game, name: str, prio: int, old: bytes, new: bytes) -> int:
    return _entry(game, name, prio, "menu2", MENU.replace(old, new))


@pytest.mark.parametrize("at_fault", [1, 2, 3])
@pytest.mark.parametrize("kind", ["xml", "whole"])
def test_of_three_mods_in_one_file_only_the_one_at_fault_goes(
        game, at_fault, kind):
    """Wherever the longer one stands, the other two install together."""
    fits = iter([("a", "2"), ("b", "9")])
    for prio in (1, 2, 3):
        name = "Longer" if prio == at_fault else f"Fits{prio}"
        if kind == "xml":
            key, value = ("c", "12345") if prio == at_fault else next(fits)
            _xml(game, name, prio, key, value)
        elif prio == at_fault:
            _entry(game, name, prio, "menu2", MENU + b"    ")
        else:
            key, value = next(fits)
            was = {"a": b'v="1"', "b": b'v="5"'}[key]
            _whole_menu(game, name, prio, was, f'v="{value}"'.encode())
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    now = game.read_entry("menu2")
    assert b'v="2"' in now and b'v="9"' in now and len(now) == len(MENU)
    msg = _left_out(warnings)
    assert msg.startswith("1 mod(s)")
    assert "- 'Longer': " in msg and "- 'Fits" not in msg
    assert not [w for w in warnings if "move it higher" in w]


@pytest.fixture
def two_long_at_most(monkeypatch):
    """Stands in for a file that two mods' changes together don't fit in,
    though each alone does: a body with two ``#`` can't be encoded."""
    real = ip.encode_write

    def encode(pw, stored, paz):
        if pw.body.count(b"#") > 1:
            raise ip.InplaceRefused(f"{pw.label}: no room")
        return real(pw, stored, paz)
    monkeypatch.setattr(ip, "encode_write", encode)


def test_a_clash_with_a_mod_that_went_is_no_reason(game, two_long_at_most):
    _xml(game, "Z", 1, "a", "#")
    _xml(game, "A", 2, "b", "#", ("menu2", "menu3"))
    _xml(game, "B", 3, "a", "#", ("menu3",))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.read_entry("menu2").count(b"#") == 1
    assert game.read_entry("menu3") == MENU.replace(b'"1"', b'"#"')
    msg = _left_out(warnings)
    assert msg.startswith("1 mod(s)")
    assert "- 'A': gamedata/mainmenu.xml, which is also changed by 'Z': " \
           "no room" in msg
    assert "'B'" not in msg


def test_nothing_is_written_before_every_mod_was_tried(
        game, two_long_at_most, monkeypatch):
    _xml(game, "Z", 1, "a", "#")
    _xml(game, "A", 2, "b", "#")
    runs = []
    real = ip.apply_writes

    def spy(*a, **k):
        before = game.hashes()
        try:
            return real(*a, **k)
        finally:
            runs.append((k["dry_run"], game.hashes() != before))
    monkeypatch.setattr(ip, "apply_writes", spy)
    assert _apply(game)[2]
    # both, without A, with A again, and the one that counts
    assert runs == [(False, False), (True, False), (False, False),
                    (False, True)]


def test_a_file_named_in_two_ways_has_both_mods(game):
    _xml(game, "Fits", 1, "b", "9", folder="0008/")
    _xml(game, "Longer", 2, "a", "12345")
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.read_entry("menu2") == MENU.replace(b'"5"', b'"9"')
    msg = _left_out(warnings)
    assert "- 'Longer': " in msg and "- 'Fits'" not in msg


def test_every_mod_left_out_is_named(game):
    """One with many files doesn't push the next off the list."""
    rows = []
    for i in range(12):
        p = game.cdmods / f"many{i}.bin"
        p.write_bytes(b"x")
        rows.append((f"00{40 + i}/0.paz", str(p), None, None, 1))
    _card(game, "Many", 1, rows)
    _entry(game, "Longer", 2, "two", b"x" * 300)
    _mods(game, _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    msg = _left_out(warnings)
    assert "- 'Many': 0040/0.paz: " in msg and "(and 11 more)" in msg
    assert "- 'Longer': gamedata/two.bin: " in msg


def test_a_folder_is_named_when_the_patch_on_it_does_nothing(game):
    src = {}
    for name in ("0.paz", "0.pamt"):
        src[name] = game.cdmods / f"new-{name}"
        src[name].write_bytes((game.dir / "0008" / name).read_bytes())
    _card(game, "Folder", 1, [
        (f"0036/{n}", str(p), None, None, 1) for n, p in src.items()])
    _mods(game, ("Stale", {"two": [{"offset": 9, "original": "ffff",
                                    "patched": "4141"}]}), _good(game))
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert _good_is_in(game)
    assert "'Folder'" in _left_out(warnings)


def test_the_next_apply_names_the_mods_again(game):
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    first = _left_out(_apply(game)[1])
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert warnings == [first]


def _notes(game) -> dict[str, tuple]:
    db = _opened(game)
    rows = db.connection.execute(
        "SELECT name, last_apply_skipped_count, last_apply_skip_summary "
        "FROM mods").fetchall()
    db.close()
    return {n: (c, ip.was_left_out(s), s) for n, c, s in rows}


def test_the_card_says_that_its_mod_is_not_in_the_game(game):
    ids = _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
                _good(game))
    _apply(game)
    notes = _notes(game)
    assert notes["Icons"][:2] == (1, True) and "(.dds)" in notes["Icons"][2]
    assert notes["Good"][:2] == (0, False)
    # another route, or another set of mods: found out anew
    db = game.db()
    db.connection.execute(
        "UPDATE mods SET enabled = 0 WHERE id = ?", (ids["Icons"],))
    db.connection.commit()
    db.close()
    assert _apply(game)[2]
    assert _notes(game)["Icons"][:2] == (0, False)


@pytest.mark.parametrize("best", ["xml", "json", "whole"])
def test_a_file_that_does_not_fit_counts_where_another_mod_wins_it(
        game, best):
    """Otherwise the mod would be in the game without that file."""
    if best == "xml":
        _xml(game, "Best", 1, "a", "2")
    elif best == "json":
        at = MENU.index(b'v="1"') + 3
        _mods(game, ("Best", {"menu2": [
            {"offset": at, "original": "31", "patched": "32"}]}))
    else:
        _whole_menu(game, "Best", 1, b'v="1"', b'v="2"')
    if best == "whole":
        _xml(game, "Longer", 2, "c", "12345", ("menu2", "menu3"))
    else:
        _entry(game, "Longer", 2, "menu2", MENU + b"  ")
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.read_entry("menu2") == MENU.replace(b'"1"', b'"2"')
    assert game.read_entry("menu3") == MENU
    assert "- 'Longer': " in _left_out(warnings)


def _opened(game) -> Database:
    """The database as it is: ``Game.db`` would take the files as they are
    now for the game's own."""
    db = Database(game.db_path)
    db.initialize()
    return db


def _off(game, name: str) -> None:
    db = _opened(game)
    db.connection.execute(
        "UPDATE mods SET enabled = 0 WHERE name = ?", (name,))
    db.connection.commit()
    db.close()


def test_the_last_mod_that_fits_can_be_turned_off(game):
    """That Apply does its work, though no mod that is on can go in."""
    before = game.hashes()
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    assert _apply(game)[2] and _good_is_in(game)
    _off(game, "Good")
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.hashes() == before
    (msg,) = [w for w in warnings if "left out" in w]
    assert "game files are now unmodded" in msg and "- 'Icons': " in msg
    assert "were installed" not in msg
    assert _notes(game)["Icons"][1]
    # now there is nothing to take out any more
    errors, _w, done = _apply(game)
    assert not done and "refused" in errors[0]


def test_a_note_that_cannot_be_written_is_made_up_for(game, monkeypatch):
    """The Apply itself went well, so it says so, once."""
    import sqlite3
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    other = sqlite3.connect(game.db_path, timeout=0, isolation_level=None)
    real = ApplyWorker._inplace_mark_left

    def locked(self):
        self._db.connection.execute("PRAGMA busy_timeout = 50")
        other.execute("BEGIN IMMEDIATE")
        try:
            real(self)
        finally:
            other.execute("ROLLBACK")
    monkeypatch.setattr(ApplyWorker, "_inplace_mark_left", locked)
    errors, warnings, done = _apply(game)
    assert (errors, done) == ([], True) and _good_is_in(game)
    first = _left_out(warnings)
    assert not _notes(game)["Icons"][1]
    monkeypatch.setattr(ApplyWorker, "_inplace_mark_left", real)
    other.close()
    assert _left_out(_apply(game)[1]) == first
    assert _notes(game)["Icons"][1]


def test_a_refusal_names_every_mod(game):
    for i, name in enumerate(("One", "Two")):
        p = game.cdmods / f"{name}.bin"
        p.write_bytes(b"x")
        _card(game, name, i + 1, [(f"005{i}/0.paz", str(p), None, None, 1)])
    errors, _w, done = _apply(game)
    assert not done
    assert "- 'One': 0050/0.paz" in errors[0]
    assert "- 'Two': 0051/0.paz" in errors[0]


def test_a_renamed_mod_is_named_as_it_is_now(game):
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    _apply(game)
    db = _opened(game)
    db.connection.execute(
        "UPDATE mods SET name = 'Pretty' WHERE name = 'Icons'")
    db.connection.commit()
    db.close()
    msg = _left_out(_apply(game)[1])
    assert "- 'Pretty': " in msg and "Icons" not in msg


def test_a_mod_imported_again_is_tried_again(game):
    import json

    from cdumm.engine.json_patch_handler import import_json_fast
    ids = _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
                _good(game))
    first = _left_out(_apply(game)[1])
    db = _opened(game)
    src = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?",
        (ids["Icons"],)).fetchone()[0]
    data = json.loads(Path(src).read_text(encoding="utf-8"))
    data["_json_path"] = src
    assert import_json_fast(
        data, game.dir, db, game.cdmods / "mods", "Icons",
        existing_mod_id=ids["Icons"])
    db.close()
    assert _left_out(_apply(game)[1]) == first
    assert _notes(game)["Icons"][1]


def test_when_no_mod_fits_the_apply_is_refused_with_every_reason(game):
    ids = _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
                ("Blind", {"two": [{"offset": 5, "patched": "4142"}]}))
    errors, warnings, done = _apply(game)
    assert not done and len(errors) == 1
    assert "- 'Icons': " in errors[0] and "'Blind': " in errors[0]
    assert not [w for w in warnings if "were installed" in w]
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()
    assert len(ids) == 2


def test_the_cards_stay_as_they_are(game):
    ids = _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
                _good(game))
    _apply(game)
    db = game.db()
    rows = db.connection.execute(
        "SELECT id, enabled FROM mods ORDER BY id").fetchall()
    assert not db.connection.execute(
        "SELECT 1 FROM sqlite_temp_master").fetchall()
    db.close()
    assert [tuple(r) for r in rows] == [(i, 1) for i in sorted(ids.values())]
    before = game.hashes()
    errors, _w, done = _apply(game)         # nothing changed since
    assert (errors, done) == ([], True) and game.hashes() == before


def test_a_reason_that_is_no_mods_still_refuses_everything(game, monkeypatch):
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          _good(game))
    monkeypatch.setattr(ip, "_game_running", lambda: True)
    errors, _w, done = _apply(game)
    assert not done
    (msg,) = errors
    assert "Crimson Desert is running" in msg
    assert game.hashes() == game.pristine


def test_what_a_run_that_starts_again_said_is_said_once(game):
    """The good mod's own warning, and one end of the Apply."""
    _mods(game, ("Icons", {"dds": [game.change("dds", 200, b"\1\2")]}),
          ("Good", {"raw": [game.change("raw", 10, b"AAAA")],
                    "two": [{"offset": 40, "original": "0000",
                             "patched": "4141"}]}))
    w = ApplyWorker(game.dir, game.cdmods / "vanilla", game.db_path)
    said: list[tuple] = []
    w.warning.connect(lambda m: said.append(("w", m)))
    w.error_occurred.connect(lambda m: said.append(("e", m)))
    w.finished.connect(lambda: said.append(("done",)))
    w.run()
    assert said[-1] == ("done",) and said.count(("done",)) == 1
    assert not [s for s in said if s[0] == "e"]
    texts = [s[1] for s in said if s[0] == "w"]
    assert len(texts) == len(set(texts)) > 1
    assert sorted(w._soft_warnings) == sorted(texts)


def test_names_that_hold_commas_and_each_other():
    on = {1: ("Swords", 1), 2: ("Swords, big", 2), 3: ("Bows", 3),
          4: ("Bows", 4)}
    w = ApplyWorker(Path("g"), Path("v"), Path("d"))

    def of(*mods):
        return w._inplace_mods_of(ip.Fault("t", mods=list(mods)), on)
    assert of("Swords, big") == {2}
    assert of("Swords") == {1}
    assert of("Swords, Swords, big") == {1, 2}
    assert of("Bows, Swords") == {1, 3, 4}
    assert of("someone else") == of() == set()
    assert of("Swords + Bows") == {1, 3, 4}
    assert of("Swords, big + Bows") == {2, 3, 4}


def test_a_mod_set_to_override_goes_in_place_like_any_other(game):
    """Override writes past the overlay folder, which this route has none
    of: the mod was refused as one that changes the archive index."""
    mid = _entry(game, "Override", 1, "two", b"w" * 200)
    db = game.db()
    db.connection.execute(
        "UPDATE mods SET force_inplace = 1 WHERE id = ?", (mid,))
    db.connection.commit()
    db.close()
    errors, _w, done = _apply(game)
    assert (errors, done) == ([], True)
    assert game.read_entry("two") == b"w" * 200


# ── changes of several mods in one table ────────────────────────────────

GF = "gamedata/x.pabgb"
NAMES = {1: "Setter", 2: "Grower"}


def _faults(*changes) -> list[ip.Fault]:
    out: list[ip.Fault] = []
    reasons = ip.byte_patch_refusals(
        [{"game_file": GF, "changes": list(changes)}], NAMES,
        lambda _gf: True, out)
    assert [f.text for f in out] == reasons
    return out


def test_a_table_built_for_two_mods_is_the_fault_of_neither_alone(
        monkeypatch):
    monkeypatch.setattr(ip, "_table_stem", lambda _gf: "x")
    (f,) = _faults({ip.F3_206_REBUILD_TAG: True, "original": "00",
                    "patched": "0000", "_source_mod_id": 1,
                    "_source_mod_ids": [1, 2]})
    assert (f.mod_ids, f.every) == ((1, 2), False)


def test_a_record_that_keeps_its_size_is_not_why_a_table_grows(monkeypatch):
    monkeypatch.setattr(ip, "_table_stem", lambda _gf: "x")
    (f,) = _faults(
        {ip.F3_206_REBUILD_TAG: True, "original": "00", "patched": "01",
         "_source_mod_id": 1, "_source_mod_ids": [1]},
        {ip.F3_206_REBUILD_TAG: True, "original": "00", "patched": "0000",
         "_source_mod_id": 2, "_source_mod_ids": [2]})
    assert f.mod_ids == (2,) and "'Grower'" in f.text


def test_a_change_for_the_dlc_copy_is_its_own_mods(monkeypatch):
    """The log of such a change rides on the table's first change, which
    may be another mod's."""
    monkeypatch.setattr(ip, "_table_stem", lambda _gf: "x")
    (f,) = _faults(
        {ip.F3_206_TAG: True, "original": "00", "patched": "01",
         "_source_mod_id": 1, "_source_mod_ids": [1],
         "_f3_206_ops": [{"mod_id": 1}, {"mod_id": 2, "dlc": True}]})
    assert f.mod_ids == (2,) and "'Grower'" in f.text


@pytest.mark.parametrize("grower_first", [True, False])
def test_of_two_mods_in_one_table_only_the_one_that_grows_it_goes(
        tmp_path, monkeypatch, grower_first):
    import json

    from cdumm.storage.config import Config
    from tests import test_whole_tables as WT
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    desk = WT.Desk(tmp_path, monkeypatch)
    Config(desk.db).set(ip.SETTING_KEY, "true")
    Config(desk.db).set(RA.SETTING_KEY, "false")
    for name, prio, intent in (
            ("Setter", 5, {"entry": "", "key": WT.KEYS[5], "op": "set",
                           "field": "_absoluteOffset", "new": 7}),
            ("Grower", 1 if grower_first else 9,
             {"entry": "", "key": WT.KEYS[-1], "op": "delete_record"})):
        p = desk.game.cdmods / f"{name}.field.json"
        p.write_text(json.dumps({
            "modinfo": {"title": name}, "format": 3,
            "target": "formationinfo.pabgb", "intents": [intent]}),
            encoding="utf-8")
        desk.db.connection.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority, "
            "json_source) VALUES (?, 'paz', 1, ?, ?)", (name, prio, str(p)))
    desk.db.connection.commit()
    errors, warnings, done = _apply(desk.game)
    assert (errors, done) == ([], True)
    now, old = desk.game.read_entry("ft"), desk.game.bodies["ft"][4]
    assert now != old and len(now) == len(old)
    msg = _left_out(warnings)
    assert msg.startswith("1 mod(s)")
    assert "- 'Grower': " in msg and "- 'Setter'" not in msg
    desk.db.close()


@pytest.mark.parametrize("call", [1, 2])
def test_the_crash_search_stops_when_a_mod_was_left_out(
        tmp_path, monkeypatch, call):
    """A round without one of its mods would be taken for one with it."""
    from tests import test_find_culprit_cant_test_is_not_a_crash as B
    game = B._setup(tmp_path, monkeypatch)
    calls: list = []

    class Apply(B._fake_apply(None, calls)):
        def run(self):
            super().run()
            self.inplace_left_out = "'Mod2' was left out" \
                if len(calls) == call else ""
    msgs, launches = B._run(game, monkeypatch, apply_cls=Apply,
                            launch=lambda *a, **k: True)
    assert "'Mod2' was left out" in B._assert_nothing_blamed(game, msgs)
    assert len(launches) == call - 1


def test_a_card_left_out_gives_no_advice_that_does_not_help(qtbot):
    import json

    from PySide6.QtWidgets import QLabel

    from cdumm.i18n import tr
    from tests.test_modcard_skipped_badge import _make_card
    for mark, advice in (({"in_place": True}, False), ({}, True)):
        card = _make_card(
            qtbot, last_apply_skipped_count=1,
            last_apply_skip_summary=json.dumps(
                [{"label": "", "file": "a.dds", "reason": "why", **mark}]))
        tip = card.findChild(QLabel, "skippedBadge").toolTip()
        assert (tr("tooltip.skipped_hint") in tip) == advice
        assert (tr("tooltip.left_out_header") in tip) == (not advice)
        assert ("a.dds , why" in tip) == advice and "why" in tip
        text = card.findChild(QLabel, "skippedBadge").text()
        assert ("1" in text) == advice
        # another Apply doesn't bring it in, but its cleaning up would work
        card.set_pending("Apply to Activate")
        assert bool(card._pending_badge.text()) == advice
        card.set_pending("Apply to Deactivate")
        assert card._pending_badge.text()


@pytest.mark.parametrize("batch", [True, False])
def test_a_mod_that_is_not_in_the_game_is_removed_without_an_apply(
        monkeypatch, batch):
    from types import SimpleNamespace

    import qfluentwidgets

    from cdumm.gui.pages.mods_page import ModsPage
    monkeypatch.setattr(qfluentwidgets, "MessageBox",
                        lambda *a: SimpleNamespace(exec=lambda: True))
    note = '[{"file": "a.dds", "reason": "why", "in_place": true}]'
    mods = [{"id": 1, "name": "Icons", "enabled": True,
             "last_apply_skip_summary": note},
            {"id": 2, "name": "Good", "enabled": True,
             "last_apply_skip_summary": None}]
    removed, applied = [], []
    window = SimpleNamespace(
        _remove_mods=removed.extend,
        _on_apply=lambda: applied.extend(window._pending_removals))
    page = SimpleNamespace(
        _applied_state={2: True}, window=lambda: window,
        refresh=lambda: None,
        uninstall_requested=SimpleNamespace(emit=applied.append),
        _mod_manager=SimpleNamespace(
            list_mods=lambda **_k: mods, remove_mod=removed.append,
            set_enabled=lambda *_a: None))
    page._not_in_game = lambda m: ModsPage._not_in_game(page, m)
    if batch:
        ModsPage._ctx_batch_uninstall(page, [1, 2])
    else:
        ModsPage._ctx_uninstall(page, 1)
        ModsPage._ctx_uninstall(page, 2)
    assert (removed, applied) == ([1], [2])


@pytest.mark.parametrize("all_mods", [True, False])
def test_the_crash_search_of_the_command_line_stops_too(
        tmp_path, monkeypatch, all_mods):
    from cdumm import cli
    from cdumm.engine import apply_engine as ae
    from tests import test_find_culprit_cant_test_is_not_a_crash as B

    class Apply(B._fake_apply(None, [])):
        inplace_left_out = "'Mod2' was left out"

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.progress_updated = self.warning = B._Signal()
    monkeypatch.setattr(ae, "ApplyWorker", Apply)
    got = cli._run_apply_worker(tmp_path, tmp_path, tmp_path / "db", all_mods)
    assert got == (["'Mod2' was left out"] if all_mods else [])
