"""Several mods on one game file, and a mod with changes switched off.

The import of a JSON patch from a zip or folder also stores the patched
file. Apply used that copy before the patches, so a change that was switched
off came back and the other mods' changes to the file were lost.
"""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from cdumm.engine import import_handler as IH
from cdumm.engine import json_patch_handler as JPH
from cdumm.engine import runtime_apply as RA
from cdumm.engine.delta_engine import load_entry_delta, save_entry_delta
from cdumm.engine.mod_json import on_screen, switches
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.storage.database import Database
from tests import test_runtime_apply as RT
from tests.test_game_source import _snapshot
from tests.test_inplace_install import _apply, game  # noqa: F401

CHART = "act/chart/a.paac"          # the index shortens it to act/a.paac
PREFAB = "obj/z/q.prefab"
TEXT = "ui/deep/big.css"
TWIN = "cfg/deep/a.paac"            # another file of that name
TWIN_PREFAB = "fx/z/q.prefab"
BODY = {
    CHART: bytes(i * 7 % 251 for i in range(1500)),
    PREFAB: bytes(i * 11 % 241 for i in range(1500)),
    TWIN: bytes(i * 13 % 239 for i in range(1500)),
    TWIN_PREFAB: bytes(i * 17 % 233 for i in range(1500)),
    TEXT: b"".join(b".a%03d { left: 10px; }\n" % i for i in range(80)),
}
#: Each archive of the game has one top folder; an index names them by it.
GROUP = {CHART: "0010", PREFAB: "0011", TEXT: "0013", TWIN: "0016",
         TWIN_PREFAB: "0029"}
PLACES = {"A": 30, "B": 60, "C": 90, "W": 120, "Z": 150}


class World:
    """A game like the real one, installed to by the runtime plugin."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.e = RT._make_signed_game(root, install_binaries=True)
        self.game = self.e["game"]
        shutil.rmtree(self.game / "0009")
        for file, group in GROUP.items():
            pamt, paz = RT._build_nested_pamt(
                [(file, BODY[file])], compress=False, names_as_in_game=True)
            (self.game / group).mkdir()
            (self.game / group / "0.pamt").write_bytes(pamt)
            (self.game / group / "0.paz").write_bytes(paz)
        self.db = Database(self.e["db_path"])
        self.db.initialize()
        self.sql = self.db.connection.execute
        self.sql("DELETE FROM snapshots WHERE file_path LIKE '0009%'")
        _snapshot(self.db, self.game)
        self.n = 0

    def _take(self, got, priority: int) -> int:
        assert not got.error, got.error
        self.sql("UPDATE mods SET enabled = 1, priority = ? WHERE id = ?",
                 (priority, got.mod_id))
        self.db.connection.commit()
        return got.mod_id

    def _args(self) -> tuple:
        return (self.game, self.db, SnapshotManager(self.db),
                self.e["deltas"])

    def patch(self, route: str, letters: str, priority: int,
              file: str = CHART, name: str = "", to: bytes = b"") -> int:
        """A JSON mod with one change per letter, by any import route."""
        self.n += 1
        at = self.root / "in" / f"Patch{'x' * self.n}"
        at.mkdir(parents=True)
        src = at / "mod.json"
        src.write_text(json.dumps({"name": at.name, "patches": [{
            "game_file": name or file, "changes": [
                {"offset": PLACES[c], "patched": (to or (c * 4).encode()).hex(),
                 "original": BODY[file][PLACES[c]:PLACES[c] + 4].hex()}
                for c in letters]}]}), encoding="utf-8")
        if route == "folder":
            got = IH.import_from_folder(at, *self._args())
        elif route == "zip":
            with zipfile.ZipFile(f"{at}.zip", "w") as z:
                z.write(src, "mod.json")
            got = IH.import_from_zip(Path(f"{at}.zip"), *self._args())
        else:
            got = IH.import_from_json_patch(src, *self._args())
        return self._take(got, priority)

    def whole(self, priority: int, at: int = PLACES["W"], file: str = CHART,
              more: bytes = b"", to: bytes = b"WWWW") -> int:
        """A mod that ships the file itself."""
        self.n += 1
        top = self.root / "in" / f"Whole{'x' * self.n}"
        f = top / "files" / GROUP[file] / file
        f.parent.mkdir(parents=True)
        body = bytearray(BODY[file])
        body[at:at + 4] = to
        f.write_bytes(bytes(body) + more)
        (top / "mod.json").write_text(
            json.dumps({"modinfo": {"title": top.name}}), encoding="utf-8")
        return self._take(IH.import_from_folder(top, *self._args()), priority)

    def archive(self, priority: int, file: str = CHART) -> int:
        """A mod that adds an archive of its own with the file in it."""
        self.n += 1
        top = self.root / "in" / f"Archive{'x' * self.n}"
        (top / "0036").mkdir(parents=True)
        body = bytearray(BODY[file])
        body[PLACES["Z"]:PLACES["Z"] + 4] = b"ZZZZ"
        pamt, paz = RT._build_nested_pamt(
            [(file, bytes(body))], compress=False, names_as_in_game=True)
        (top / "0036" / "0.pamt").write_bytes(pamt)
        (top / "0036" / "0.paz").write_bytes(paz)
        return self._take(IH.import_from_folder(top, *self._args()), priority)

    def off(self, mod_id: int, places: str) -> None:
        self.sql("UPDATE mods SET disabled_patches = ? WHERE id = ?",
                 (places, mod_id))
        self.db.connection.commit()

    def apply(self, file: str = CHART) -> tuple[str, list[str]]:
        """The changes that are in the file the game gets, and what was
        said."""
        errors, said = RT._run_apply(self.e)[1:]
        assert not errors, errors
        out = RA.files_dir(self.game) / file
        got = out.read_bytes() if out.exists() else BODY[file]
        letters = "".join(c for c in PLACES if (c * 4).encode() in got)
        rest = bytearray(got)
        for c in letters:
            i = got.index((c * 4).encode())
            rest[i:i + 4] = BODY[file][i:i + 4]
        assert rest[:len(BODY[file])] == BODY[file]     # and nothing else
        return letters, said


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(RA, "unsupported_build_message", lambda _b: None)
    JPH._pamt_index_cache.clear()
    w = World(tmp_path)
    yield w
    w.db.close()


@pytest.mark.parametrize("route", ["json", "zip", "folder"])
@pytest.mark.parametrize("file", [CHART, PREFAB, TEXT])
def test_a_switched_off_change_isnt_installed(world, route, file):
    mod = world.patch(route, "ABC", 1, file)
    assert world.apply(file) == ("ABC", [])
    world.off(mod, "[1]")
    assert world.apply(file) == ("AC", [])
    world.off(mod, "[0, 1, 2]")
    assert world.apply(file)[0] == ""
    world.off(mod, "[]")
    assert world.apply(file) == ("ABC", [])


@pytest.mark.parametrize("file", [CHART, PREFAB, TEXT])
@pytest.mark.parametrize("routes", [
    ("zip", "json"), ("json", "zip"), ("folder", "json"), ("zip", "folder")])
@pytest.mark.parametrize("first", [1, 9])
def test_every_mods_changes_to_a_file_are_made(world, file, routes, first):
    world.patch(routes[0], "A", first, file)
    world.patch(routes[1], "B", 5, file)
    assert world.apply(file) == ("AB", [])


@pytest.mark.parametrize("routes", [
    ("json",), ("zip",), ("zip", "json"), ("json", "zip"), ("zip", "zip")])
@pytest.mark.parametrize("priority", [1, 4, 9])
def test_patches_go_with_a_file_another_mod_ships(world, routes, priority):
    world.whole(priority)
    for i, route in enumerate(routes):
        world.patch(route, "AB"[i], 3 + 3 * i)
    assert world.apply() == ("AB"[:len(routes)] + "W", [])


@pytest.mark.parametrize("route", ["json", "zip"])
@pytest.mark.parametrize("priority, wins", [(1, "W"), (9, "A")])
def test_the_higher_mod_wins_a_byte_both_change(world, route, priority, wins):
    world.whole(priority, at=PLACES["A"])
    world.patch(route, "A", 5)
    assert world.apply() == (wins, [])


@pytest.mark.parametrize("route", ["json", "zip"])
@pytest.mark.parametrize("priority, wins, lost", [
    (1, "W", "Patch"), (9, "A", "Whole")])
def test_the_one_that_doesnt_fit_is_named(world, route, priority, wins, lost):
    world.whole(priority, more=b"longer")
    world.patch(route, "A", 5)
    got, said = world.apply()
    assert got == wins
    (msg,) = said
    assert msg.startswith(f"'{lost}") and "don't go together" in msg
    assert "aggregated" not in msg


def test_a_switched_off_change_stays_off_next_to_other_mods(world):
    world.whole(1)
    mod = world.patch("zip", "AB", 2, name="act/a.paac")
    world.patch("json", "C", 3)
    world.off(mod, "[0]")
    assert world.apply() == ("BCW", [])


@pytest.mark.parametrize("marked", [True, False])
def test_a_copy_an_older_cdumm_stored(world, marked):
    mod = world.patch("zip", "AB", 1)
    world.patch("json", "C", 2)
    (stored,), = world.sql("SELECT delta_path FROM mod_deltas WHERE "
                           "mod_id = ?", (mod,)).fetchall()
    data, meta = load_entry_delta(Path(stored))
    assert meta["byte_patch"] is True
    if not marked:
        del meta["byte_patch"]
        save_entry_delta(data, meta, Path(stored))
    assert world.apply() == ("ABC", [])


@pytest.mark.parametrize("off, got", [(None, "AB"), ("[1]", "")])
def test_the_mods_json_file_is_gone(world, off, got):
    """The copy is used, unless it holds changes that are switched off."""
    mod = world.patch("zip", "AB", 1)
    world.patch("zip", "B", 1, PREFAB)
    if off:
        world.off(mod, off)
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    Path(source).unlink()
    there, said = world.apply()
    assert there == got
    assert any("Import the mod again" in m and "a.paac" in m
               for m in said) == bool(off)


def test_in_place(game, tmp_path):  # noqa: F811
    """The same where CDUMM writes into the archives."""
    db = game.db()
    at = tmp_path / "in" / "Zipped"
    at.mkdir(parents=True)
    (at / "mod.json").write_text(json.dumps({"name": "Zipped", "patches": [
        {"game_file": game.path("raw"), "changes": [
            game.change("raw", 10, b"AAAA"),
            game.change("raw", 30, b"BBBB")]}]}), encoding="utf-8")
    got = IH.import_from_folder(at, game.dir, db, SnapshotManager(db),
                                game.cdmods / "deltas")
    assert not got.error
    game.add_mod(db, "Plain", {"raw": [game.change("raw", 50, b"CCCC")]},
                 priority=9)
    db.connection.execute(
        "UPDATE mods SET enabled = 1, disabled_patches = CASE id "
        "WHEN ? THEN '[1]' END", (got.mod_id,))
    db.connection.commit()
    db.close()
    errors, _said, done = _apply(game)
    assert done and not errors, errors
    new, old = game.read_entry("raw"), game.bodies["raw"][4]
    assert (new[10:14], new[30:34], new[50:54]) == (
        b"AAAA", old[30:34], b"CCCC")


def test_the_card_counts_the_changes_as_apply_does(world):
    """A part that changes nothing or names no file has no place."""
    mod = world.patch("json", "ABC", 1)
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    a, b, c = doc["patches"][0]["changes"]
    doc["patches"] = [
        {"game_file": PREFAB, "changes": []}, {"changes": [a]},
        {"game_file": CHART, "changes": [a, b]},
        {"game_file": PREFAB}, {"game_file": CHART, "changes": [c]}]
    Path(source).write_text(json.dumps(doc), encoding="utf-8")
    listed = [change["patched"] for *_, change in switches(on_screen(doc))]
    assert listed == [x["patched"] for x in (a, b, c)]
    for n, left in enumerate(("BC", "AC", "AB")):
        world.off(mod, f"[{n}]")
        assert world.apply()[0] == left


@pytest.mark.parametrize("file", [CHART, PREFAB])
@pytest.mark.parametrize("route", ["json", "zip"])
@pytest.mark.parametrize("priority", [1, 9])
def test_patches_go_on_the_file_of_an_added_archive(
        world, file, route, priority):
    world.archive(priority, file)
    world.patch(route, "A", 5, file)
    assert world.apply(file)[0] == "AZ"
    world.patch("json", "B", 6, file)
    assert world.apply(file)[0] == "ABZ"


def _with_a_whole_file(world, whole: str, changes: str) -> int:
    """A mod with patches to CHART that also ships the file ``whole``."""
    at = world.root / "in" / "Both"
    (at / whole).parent.mkdir(parents=True)
    body = bytearray(BODY[whole])
    body[PLACES["W"]:PLACES["W"] + 4] = b"WWWW"
    (at / whole).write_bytes(bytes(body))
    (at / "patch.json").write_text(json.dumps({"name": "Both", "patches": [{
        "game_file": CHART, "changes": [
            {"offset": PLACES[c], "patched": (c * 4).encode().hex(),
             "original": BODY[CHART][PLACES[c]:PLACES[c] + 4].hex()}
            for c in changes]}]}), encoding="utf-8")
    mod = world._take(IH.import_from_folder(at, *world._args()), 1)
    assert world.sql("SELECT COUNT(*) FROM mods").fetchone() == (1,)
    return mod


@pytest.mark.parametrize("off, left", [
    (None, "AB"), ("[1]", "A"), ("[0, 1]", "")])
def test_a_file_the_mod_ships_besides_stays(world, off, left):
    mod = _with_a_whole_file(world, CHART, "AB")
    world.off(mod, off)
    assert world.apply()[0] == left + "W"


def test_a_file_shipped_besides_stays_without_the_json_file(world):
    mod = _with_a_whole_file(world, PREFAB, "AB")
    world.off(mod, "[1]")
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    Path(source).unlink()
    got, said = world.apply(PREFAB)
    assert got == "W"
    assert world.apply()[0] == ""
    assert any("Import the mod again" in m for m in said)


@pytest.mark.parametrize("route", ["json", "zip"])
@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("other", [True, False])
def test_a_mod_that_allows_a_part(world, route, allowed, other):
    """Change B was made for another game version and C is switched off."""
    mod = world.patch(route, "ABC", 1)
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    doc["allow_partial_apply"] = allowed
    doc["patches"][0]["changes"][1]["original"] = "fefefefe"
    Path(source).write_text(json.dumps(doc), encoding="utf-8")
    world.off(mod, "[2]")
    if other:
        world.patch("json", "W", 5)
    got, said = world.apply()
    assert got == ("A" if allowed else "") + ("W" if other else "")
    assert said


@pytest.mark.parametrize("css, lost, kept", [
    (5, "Styles", "Patchx"), (1, "Patchx", "Styles")])
def test_a_stylesheet_patch_is_named(world, css, lost, kept):
    world.patch("json", "A", 3, TEXT)
    at = world.root / "in" / "Styles"
    (at / TEXT).parent.mkdir(parents=True)
    (at / f"{TEXT}.patch").write_text(
        ".a050 { left: 99px; }\n", encoding="utf-8")
    (at / "mod.json").write_text(
        json.dumps({"modinfo": {"title": "Styles"}}), encoding="utf-8")
    world._take(IH.import_from_folder(at, *world._args()), css)
    said = RT._run_apply(world.e)[2]
    assert not any("'?'" in m for m in said)
    for m in said:
        if "don't go together" in m:
            assert m.startswith(f"'{lost}'") and f"'{kept}' changes" in m


def test_only_mods_above_are_said_to_be_higher(world):
    """The patches of two mods are made as one; the lower isn't to blame."""
    world.patch("json", "A", 1)
    world.whole(5, more=b"longer")
    world.patch("json", "B", 9)
    (msg,) = world.apply()[1]
    assert msg.startswith("'Whole")
    assert "'Patchx' changes that file too" in msg


def _change_json(world, mod: int, **change) -> None:
    """Change the first patch of a mod's stored JSON file."""
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    doc["patches"][0].update(change)
    Path(source).write_text(json.dumps(doc), encoding="utf-8")


def _change(letter: str, **more) -> dict:
    at = PLACES[letter]
    return {"offset": at, "patched": (letter * 4).encode().hex(),
            "original": BODY[CHART][at:at + 4].hex(), **more}


@pytest.mark.parametrize("whole", [None, 1, 9])
def test_the_copy_of_a_refused_patch_isnt_used(world, whole):
    """It can be the file of the game version it was imported on."""
    mod = world.patch("zip", "AB", 5)
    _change_json(world, mod, changes=[
        _change("A", original="fefefefe"), _change("B")])
    if whole:
        world.whole(whole)
    got, said = world.apply()
    assert got == ("W" if whole else "")
    assert any("skipped because the bytes they expect" in m for m in said)


def test_the_copy_of_a_refused_patch_isnt_used_in_place(
        game, tmp_path):  # noqa: F811
    db = game.db()
    at = tmp_path / "in" / "Old"
    at.mkdir(parents=True)
    (at / "mod.json").write_text(json.dumps({"name": "Old", "patches": [
        {"game_file": game.path("raw"), "changes": [
            game.change("raw", 10, b"AAAA")]}]}), encoding="utf-8")
    got = IH.import_from_folder(at, game.dir, db, SnapshotManager(db),
                                game.cdmods / "deltas")
    assert not got.error
    (source,), = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (got.mod_id,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    doc["patches"][0]["changes"][0]["original"] = "fefefefe"
    Path(source).write_text(json.dumps(doc), encoding="utf-8")
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    _apply(game)
    assert game.read_entry("raw") == game.bodies["raw"][4]


def test_an_older_import_with_a_signature(world):
    """Its offsets count from the signature, and nothing marks the copy."""
    mod = world.patch("zip", "AB", 1)
    (stored,), = world.sql("SELECT delta_path FROM mod_deltas WHERE "
                           "mod_id = ?", (mod,)).fetchall()
    data, meta = load_entry_delta(Path(stored))
    del meta["byte_patch"]
    save_entry_delta(data, meta, Path(stored))
    _change_json(world, mod, signature=BODY[CHART][4:14].hex(), changes=[
        _change(c, offset=PLACES[c] - 14) for c in "AB"])
    world.off(mod, "[1]")
    assert world.apply() == ("A", [])


@pytest.mark.parametrize("priority", [1, 9])
def test_a_part_that_doesnt_fit_isnt_looked_for_in_others(world, priority):
    """The bytes it expects are only there because another mod wrote them."""
    mod = world.patch("json", "AB", priority)
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    doc["allow_partial_apply"] = True
    doc["patches"][0]["changes"][1].update(
        offset=400, original=b"CCCC".hex())
    Path(source).write_text(json.dumps(doc), encoding="utf-8")
    world.patch("json", "C", 5)
    got, said = world.apply()
    assert got == "AC"
    assert len(said) == 1 and "aggregated" not in said[0]


def test_a_mods_own_patch_that_doesnt_fit_its_file(world):
    mod = _with_a_whole_file(world, CHART, "A")
    for (stored,) in world.sql("SELECT delta_path FROM mod_deltas WHERE "
                               "mod_id = ?", (mod,)).fetchall():
        data, meta = load_entry_delta(Path(stored))
        if meta["byte_patch"] is False:
            save_entry_delta(data + b"longer", meta, Path(stored))
    got, said = world.apply()
    assert got == "A"
    (msg,) = said
    assert msg == ("'Both' was installed without act/a.paac: the changes it "
                   "makes to that file don't fit the one it ships.")


def test_a_skipped_mod_lends_no_rank(world):
    mod = world.patch("json", "A", 1)
    _change_json(world, mod, changes=[_change("A", original="fefefefe")])
    world.whole(5, at=PLACES["B"])
    world.patch("json", "B", 9)
    assert world.apply()[0] == "W"


def _unmark(world, mod: int) -> None:
    """Make a mod's stored copies like those of an older CDUMM."""
    for (stored,) in world.sql("SELECT delta_path FROM mod_deltas WHERE "
                               "mod_id = ?", (mod,)).fetchall():
        data, meta = load_entry_delta(Path(stored))
        del meta["byte_patch"]
        save_entry_delta(data, meta, Path(stored))


@pytest.mark.parametrize("off, left", [
    ("[]", "AB"), ("[1]", "A"), ("[0, 1]", "")])
@pytest.mark.parametrize("marked", [True, False])
def test_a_file_named_without_folders(world, off, left, marked):
    """The import found which of two files is meant; its copy tells."""
    mod = world.patch("zip", "AB", 1, TWIN, name="a.paac")
    if not marked:
        _unmark(world, mod)
    world.off(mod, off)
    assert world.apply(TWIN)[0] == left
    assert world.apply(CHART)[0] == ""
    world.patch("json", "C", 5, TWIN)
    assert world.apply(TWIN)[0] == left + "C"


@pytest.mark.parametrize("off", ["[1]", "[0, 1]"])
def test_an_older_import_that_moved_the_changes(world, off):
    """They aren't at the places the mod gives, and nothing marks the copy."""
    def moved(c: str, at: int) -> dict:
        old = BODY[CHART][PLACES[c]:PLACES[c] + 24]
        return {"offset": at, "original": old.hex(),
                "patched": ((c * 4).encode() + old[4:]).hex()}
    doc = {"name": "Moved", "patches": [{"game_file": CHART, "changes": [
        moved("A", PLACES["A"] + 16), moved("W", PLACES["W"] + 16)]}]}
    at = world.root / "in" / "Moved"
    at.mkdir(parents=True)
    (at / "mod.json").write_text(json.dumps(doc), encoding="utf-8")
    mod = world._take(IH.import_from_folder(at, *world._args()), 1)
    assert world.apply() == ("AW", [])
    _unmark(world, mod)
    world.off(mod, off)
    got, said = world.apply()
    assert got == ("A" if off == "[1]" else "")
    assert not any("the one it ships" in m for m in said)


def test_two_files_of_one_name_in_one_mod(world, monkeypatch):
    """The copy of one is right, whatever the mod does to the other."""
    monkeypatch.setitem(BODY, TWIN, BODY[CHART][:1400] + bytes(100))
    for group in ("0010", "0016"):
        shutil.rmtree(world.game / group)
    for file in (CHART, TWIN):
        pamt, paz = RT._build_nested_pamt(
            [(file, BODY[file])], compress=False, names_as_in_game=True)
        (world.game / GROUP[file]).mkdir()
        (world.game / GROUP[file] / "0.pamt").write_bytes(pamt)
        (world.game / GROUP[file] / "0.paz").write_bytes(paz)
    world.sql("DELETE FROM snapshots")
    _snapshot(world.db, world.game)
    JPH._pamt_index_cache.clear()
    mod = world.patch("zip", "A", 1, TWIN, name=TWIN)
    (source,), = world.sql("SELECT json_source FROM mods WHERE id = ?",
                           (mod,)).fetchall()
    doc = json.loads(Path(source).read_text(encoding="utf-8"))
    doc["patches"][0]["game_file"] = "a.paac"
    doc["patches"].append({"game_file": CHART, "changes": [_change("B")]})
    Path(source).write_text(json.dumps(doc), encoding="utf-8")
    assert "A" in world.apply(TWIN)[0]


def test_the_game_has_the_change_already(world):
    mod = world.patch("zip", "A", 1)
    _change_json(world, mod, changes=[_change(
        "A", patched=BODY[CHART][PLACES["A"]:PLACES["A"] + 4].hex())])
    got, said = world.apply()
    assert got == ""
    assert not any("don't fit" in m for m in said)


@pytest.mark.parametrize("route", ["json", "zip"])
@pytest.mark.parametrize("patch, whole", [(1, 5), (5, 1)])
@pytest.mark.parametrize("longer", ["patch", "whole"])
def test_a_number_two_mods_change_is_one_of_theirs(
        world, route, patch, whole, longer):
    """With 100 in the game, 200 and 1000 share bytes: 968 is neither."""
    at = PLACES["A"]
    old = BODY[CHART][at:at + 4]
    one, two = b"\1" + old[1:], b"\2\2" + old[2:]
    if longer == "patch":
        one, two = two, one
    world.patch(route, "A", patch, to=one)
    world.whole(whole, at=at, to=two)
    assert not RT._run_apply(world.e)[1]
    got = (RA.files_dir(world.game) / CHART).read_bytes()
    assert got[at:at + 4] == (one if patch < whole else two)
    assert got[:at] + got[at + 4:] == BODY[CHART][:at] + BODY[CHART][at + 4:]


def _bytes(**at: int) -> bytes:
    out = bytearray(5000)
    for place, value in at.items():
        out[int(place[1:])] = value
    return bytes(out)


@pytest.mark.parametrize("places, under, over, want", [
    # no patch wrote there: each byte by itself
    ([], {"_8": 1}, {"_9": 2}, {"_8": 1, "_9": 2}),
    # one number
    ([(8, 12)], {"_8": 1}, {"_9": 2}, {"_9": 2}),
    ([(8, 12)], {"_8": 1, "_9": 3}, {"_8": 2}, {"_8": 2}),
    # the next number is another one, also in one long change
    ([(8, 40)], {"_8": 1, "_16": 1}, {"_12": 2}, {"_8": 1, "_12": 2, "_16": 1}),
    ([(8, 12), (12, 16)], {"_11": 1}, {"_12": 2}, {"_11": 1, "_12": 2}),
    # only the lower mod changes it
    ([(8, 12)], {"_8": 1}, {"_40": 2}, {"_8": 1, "_40": 2}),
    # a change of one byte of a number, its first or its last
    ([(8, 9)], {"_8": 1, "_9": 3}, {"_8": 2}, {"_8": 2}),
    ([(8, 9)], {"_8": 1}, {"_9": 2}, {"_9": 2}),
    ([(9, 10)], {"_9": 1}, {"_8": 2}, {"_8": 2}),
    # two such changes side by side are two values
    ([(8, 9), (9, 10)], {"_8": 1}, {"_9": 2}, {"_8": 1, "_9": 2}),
    # where a long change is looked through in parts
    ([(2, 4900)], {"_4098": 1, "_4102": 1}, {"_4099": 2},
     {"_4099": 2, "_4102": 1}),
])
def test_a_number_stays_whole_where_a_patch_wrote(places, under, over, want):
    assert RA.with_changed_bytes(
        _bytes(**under), _bytes(**over), bytes(5000), "a.bin",
        places) == _bytes(**want)


@pytest.mark.parametrize("under, over, want", [
    # two words of a line
    (b"a { top: 20; gap: 35; }", b"a { top: 25; gap: 30; }",
     b"a { top: 25; gap: 35; }"),
    # one number: 25 and 40 don't make 45
    (b"a { top: 25; gap: 30; }", b"a { top: 40; gap: 30; }",
     b"a { top: 40; gap: 30; }"),
    # a mark next to a word isn't the word
    (b"a { top: 25; gap: 30; }", b"a { top: 20  gap: 30; }",
     b"a { top: 25  gap: 30; }"),
])
def test_a_word_stays_whole_in_a_text(under, over, want):
    was = b"a { top: 20; gap: 30; }"
    assert RA.with_changed_bytes(under, over, was, "a.css", []) == want


@pytest.mark.parametrize("patch, whole, lost", [
    (1, 5, "Whole"), (5, 1, "Patch")])
@pytest.mark.parametrize("route", ["json", "zip"])
def test_a_patch_that_moves_what_is_between(world, route, patch, whole, lost):
    """One change makes the file longer and another shorter again."""
    at = world.root / "in" / "PatchMoves"
    at.mkdir(parents=True)
    old = BODY[CHART]
    (at / "mod.json").write_text(json.dumps({"name": "Patch", "patches": [{
        "game_file": CHART, "changes": [
            {"offset": 30, "original": old[30:34].hex(),
             "patched": b"AAAAAAAA".hex()},
            {"offset": 300, "original": old[300:308].hex(),
             "patched": b"BBBB".hex()}]}]}), encoding="utf-8")
    world._take(IH.import_from_json_patch(at / "mod.json", *world._args())
                if route == "json" else
                IH.import_from_folder(at, *world._args()), patch)
    world.whole(whole, at=200)
    (msg,) = RT._run_apply(world.e)[2]
    assert msg.startswith(f"'{lost}") and "don't go together" in msg
    got = (RA.files_dir(world.game) / CHART).read_bytes()
    assert got == (old[:30] + b"AAAAAAAA" + old[34:300] + b"BBBB" + old[308:]
                   if patch == 1 else old[:200] + b"WWWW" + old[204:])


@pytest.mark.parametrize("file", [TWIN, TWIN_PREFAB])
@pytest.mark.parametrize("off, left", [(None, "ABC"), ("[1]", "AC")])
@pytest.mark.parametrize("first", [1, 9])
def test_two_mods_that_name_the_file_without_folders(
        world, file, off, left, first):
    name = file.rpartition("/")[2]
    mod = world.patch("zip", "AB", first, file, name=name)
    world.patch("zip", "C", 5, file, name=name)
    world.off(mod, off)
    assert world.apply(file)[0] == left
    # a file another mod ships, between the two
    world.whole(3, at=PLACES["A"], file=file)
    assert world.apply(file)[0] == (left if first == 1 else
                                    left.replace("A", "") + "W")
