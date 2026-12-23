"""An archive that holds more than one kind of mod file.

A ``.field.json`` next to an overlay, a pack, loose files or a byte patch
used to be dropped, or to push the other half out, depending on the
layout, and often without a word. Every part is imported, on the mod's
card or on one of its own, and what can't be is named in the import's
message. An update of the mod finds those cards again instead of adding
them once more.

The game is ``test_inplace_install``'s synthetic one with the pinned
formationinfo table and one prefab; the mods are made up.
"""
from __future__ import annotations

import json
import zipfile
import zlib
from pathlib import Path

import pytest

import tests.test_inplace_byte_patch_guard as guard
from cdumm.engine import import_handler as I
from cdumm.engine import mod_companions
from cdumm.engine.mod_manager import ModManager
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.engine.table_lazy_206 import open_lazy

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
BODY, HEADER = (zlib.decompress((FX / f"formationinfo.{e}.zlib").read_bytes())
                for e in ("pabgb", "pabgh"))
PREFAB = b"the game's own prefab, long enough to be patched"
NEW = "gamedata/zz_madeup.prefab"
CB = json.dumps({"format": "crimson_browser_mod_v1", "id": "Made Up",
                 "files_dir": "files"})


def _first_key() -> int:
    lz, why = open_lazy("formationinfo", BODY, HEADER)
    assert lz is not None, why
    return lz.table.records[0].key


def _f3(title: str, new: int = 1, key: int | None = None) -> str:
    return json.dumps({
        "modinfo": {"title": title}, "format": 3,
        "target": "formationinfo.pabgb",
        "intents": [{"key": _first_key() if key is None else key,
                     "field": "_absoluteOffset", "op": "set", "new": new}]})


def _byte_patch(name: str, new: bytes = b"T") -> str:
    return json.dumps({"name": name, "patches": [{
        "game_file": "gamedata/thing.prefab",
        "changes": [{"offset": 0, "original": PREFAB[:1].hex(),
                     "patched": new.hex()}]}]})


def _pack() -> dict[str, bytes]:
    from cdumm.archive.overlay_builder import build_overlay
    paz, pamt, _ = build_overlay([(b"packed prefab", {
        "entry_path": "gamedata/zz_packed.prefab", "pamt_dir": "0036",
        "compression_type": 0})], game_dir=None)
    return {"0036/0.paz": bytes(paz), "0036/0.pamt": bytes(pamt)}


class Bench:
    """The game, its list and a way to drop a mod on it."""

    def __init__(self, tmp_path: Path, monkeypatch, kind: str = "folder"):
        extra = dict(guard._extra())
        extra.update({
            "ft": ("formationinfo", ".staticinfobody", 1, 0x02, BODY),
            "fth": ("formationinfo", ".staticinfoheader", 0, 0x00, HEADER),
            "pf": ("thing", ".prefab", 0, 0x00, PREFAB)})
        monkeypatch.setattr(guard, "_extra", lambda: extra)
        self.game = guard.make_game(tmp_path, monkeypatch)
        self.db = self.game.db()
        self.tmp, self.kind, self.n = tmp_path, kind, 0
        self.mm = ModManager(self.db, self.game.cdmods / "deltas")

    def drop(self, files: dict, name: str = "Made Up",
             mod_id: int | None = None) -> I.ModImportResult:
        self.n += 1
        at = self.tmp / f"drop{self.n}"
        src = at / name
        for rel, data in files.items():
            p = src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data if isinstance(data, bytes) else data.encode())
        run = I.import_from_folder
        if self.kind == "zip":
            path = at / f"{name}.zip"
            with zipfile.ZipFile(path, "w") as z:
                for rel in files:
                    z.write(src / rel, rel)
            src, run = path, I.import_from_zip
        elif self.kind == "7z":
            py7zr = pytest.importorskip("py7zr")
            path = at / f"{name}.7z"
            with py7zr.SevenZipFile(path, "w") as z:
                for rel in files:
                    z.write(src / rel, rel)
            src, run = path, I.import_from_7z
        r = run(src, self.game.dir, self.db, SnapshotManager(self.db),
                self.game.cdmods / "deltas", existing_mod_id=mod_id)
        self.db.connection.commit()
        return r

    def cards(self) -> list[tuple]:
        """(id, name, holds a Format 3 or byte patch, holds game files)"""
        return [(i, n, bool(s), bool(c)) for i, n, s, c in
                self.db.connection.execute(
            "SELECT id, name, json_source, (SELECT COUNT(*) FROM mod_deltas d "
            "WHERE d.mod_id = mods.id AND (d.is_new = 1 OR "
            "d.entry_path NOT LIKE '%formationinfo%')) FROM mods "
            "ORDER BY id").fetchall()]

    def source(self, mod_id: int) -> dict:
        s = self.db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
        return json.loads(Path(s[0]).read_text(encoding="utf-8"))

    def enabled(self) -> dict[int, int]:
        return dict(self.db.connection.execute(
            "SELECT id, enabled FROM mods").fetchall())


@pytest.fixture(params=["folder", "zip", "7z"])
def bench(request, tmp_path, monkeypatch):
    b = Bench(tmp_path, monkeypatch, request.param)
    yield b
    b.db.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    b = Bench(tmp_path, monkeypatch)
    yield b
    b.db.close()


# ── nothing is lost ─────────────────────────────────────────────────────


@pytest.mark.parametrize("files", [
    {"manifest.json": CB, "files/0008/gamedata/thing.prefab": b"modded"},
    {"manifest.json": CB, "files/gamedata/thing.prefab": b"modded"},
    {"Sub/manifest.json": CB, "Sub/files/0008/gamedata/thing.prefab": b"m"},
    {"mod.json": json.dumps({"modinfo": {"title": "Made Up"}}),
     "gamedata/thing.prefab": b"modded"},
    {"bytes.json": _byte_patch("Made Up")},
    _pack(),
], ids=["cb-numbered", "cb-bare", "cb-subfolder", "loose", "byte-patch",
        "pack"])
def test_a_field_json_next_to_the_other_half_is_a_second_card(bench, files):
    r = bench.drop({**files, "extra.field.json": _f3("Made Up")})
    assert r.error is None, r.error
    cards = bench.cards()
    assert len(cards) == 2, cards
    assert cards[0][3], "the other half has to be installed"
    assert cards[1][2] and bench.source(cards[1][0])["format"] == 3
    assert "extra.field.json" in r.info


def test_a_pack_with_two_field_json_files_keeps_all_three(bench):
    r = bench.drop({**_pack(), "a.field.json": _f3("Part A"),
                    "b.field.json": _f3("Part B", 2)})
    assert r.error is None, r.error
    cards = bench.cards()
    assert [c[2:] for c in cards] == [
        (False, True), (True, False), (True, False)], cards
    assert {c[1].lower() for c in cards[1:]} == {"part a", "part b"}
    assert "a.field.json" in r.info and "b.field.json" in r.info


def test_loose_files_with_two_field_json_files_keep_all_three(bench):
    r = bench.drop({"gamedata/thing.prefab": b"modded",
                    "a.field.json": _f3("Part A"),
                    "b.field.json": _f3("Part B", 2)})
    assert r.error is None, r.error
    cards = bench.cards()
    assert sorted(c[2:] for c in cards) == [
        (False, True), (True, False), (True, False)], cards
    assert "gamedata/thing.prefab" in r.info


# ── nothing goes without a word ─────────────────────────────────────────


@pytest.mark.parametrize("files", [
    {"manifest.json": CB, "files/0008/gamedata/thing.prefab": b"modded"},
    _pack()], ids=["cb", "pack"])
def test_a_refused_field_json_is_named_with_the_reason(bench, files):
    r = bench.drop({**files, "bad.field.json": _f3("Bad", key=4_000_000_000)})
    assert r.error is None, r.error
    assert len(bench.cards()) == 1
    assert "bad.field.json" in r.info
    assert "could not be imported" in r.info


def test_a_pack_next_to_a_manifest_is_named(bench):
    r = bench.drop({"manifest.json": CB, **_pack(),
                    "files/0008/gamedata/thing.prefab": b"modded"})
    assert r.error is None, r.error
    assert "0036/0.paz" in r.info and "not installed" in r.info


def test_a_file_the_game_does_not_have_is_named(bench):
    r = bench.drop({"manifest.json": CB,
                    "files/gamedata/thing.prefab": b"modded",
                    "files/gamedata/no_such_folder/x.prefab": b"new"})
    assert r.error is None, r.error
    assert "files/gamedata/no_such_folder/x.prefab" in r.info


def test_a_long_list_is_whole_in_the_log(folder, caplog):
    caplog.set_level("INFO")
    r = folder.drop({"manifest.json": CB,
                     "files/gamedata/thing.prefab": b"modded",
                     **{f"files/gamedata/none/x{i}.prefab": b"new"
                        for i in range(9)}})
    assert "9 game file(s)" in r.info and "and 3 more" in r.info
    assert any(all(f"none/x{i}.prefab" in m for i in range(9))
               for m in caplog.messages)


def test_documents_and_pictures_are_not_named(bench):
    r = bench.drop({"manifest.json": CB, "readme.txt": "hi",
                    "preview.png": b"\x89PNG", "docs/notes.md": "x",
                    "files/0008/gamedata/thing.prefab": b"modded"})
    assert r.error is None and not r.info, r.info


# ── an update ───────────────────────────────────────────────────────────

LAYOUTS = {
    "cb": {"manifest.json": CB, "files/0008/gamedata/thing.prefab": b"modded"},
    "bytes": {"bytes.json": _byte_patch("Made Up")},
    "pack": _pack(),
}


@pytest.mark.parametrize("files", LAYOUTS.values(), ids=LAYOUTS)
def test_an_update_uses_the_cards_that_are_there(bench, files):
    first = bench.drop({**files, "x_v1.field.json": _f3("Made Up", 1)})
    before = bench.cards()
    r = bench.drop({**files, "x_v2.field.json": _f3("Made Up", 7)},
                   mod_id=first.mod_id)
    assert r.error is None, r.error
    assert [c[0] for c in bench.cards()] == [c[0] for c in before]
    assert bench.source(before[1][0])["intents"][0]["new"] == 7


def test_an_update_keeps_several_field_json_apart(bench):
    v = {"gamedata/thing.prefab": b"modded"}
    first = bench.drop({**v, "a.field.json": _f3("Part A", 1),
                        "b.field.json": _f3("Part B", 2)})
    bench.db.connection.execute("UPDATE mods SET enabled = 1")
    bench.db.connection.commit()
    before = bench.cards()
    bench.drop({**v, "a.field.json": _f3("Part A", 11),
                "b.field.json": _f3("Part B", 12)}, mod_id=first.mod_id)
    after = bench.cards()
    assert [c[1:] for c in after] == [c[1:] for c in before]
    assert set(bench.enabled().values()) == {1}
    news = {c[1].lower(): bench.source(c[0])["intents"][0]["new"]
            for c in after if c[2]}
    assert news == {"part a": 11, "part b": 12}


def test_a_card_imported_before_the_record_existed_is_found(folder):
    files = LAYOUTS["pack"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up", 1)})
    folder.db.connection.execute("DELETE FROM mod_companions")
    folder.db.connection.commit()
    folder.drop({**files, "x.field.json": _f3("Made Up", 7)},
                mod_id=first.mod_id)
    assert len(folder.cards()) == 2


def test_a_part_the_user_removed_stays_out_and_is_named(folder):
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up")})
    folder.mm.remove_mod(folder.cards()[1][0])
    r = folder.drop({**files, "x.field.json": _f3("Made Up", 7)},
                    mod_id=first.mod_id)
    assert len(folder.cards()) == 1
    assert "x.field.json" in r.info


def test_a_part_the_new_version_lacks_is_switched_off(folder):
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up")})
    second = folder.cards()[1][0]
    folder.db.connection.execute("UPDATE mods SET enabled = 1")
    folder.db.connection.commit()
    r = folder.drop(files, mod_id=first.mod_id)
    assert folder.enabled()[second] == 0
    assert folder.enabled()[first.mod_id] == 1
    assert "switched them off" in r.info


def test_a_refused_new_version_keeps_the_installed_part(folder):
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up", 5)})
    second = folder.cards()[1][0]
    r = folder.drop({**files, "x.field.json": _f3(
        "Made Up", 7, key=4_000_000_000)}, mod_id=first.mod_id)
    assert folder.source(second)["intents"][0]["new"] == 5
    assert "x.field.json" in r.info


def test_removing_one_card_leaves_the_other(folder):
    first = folder.drop({**LAYOUTS["cb"], "x.field.json": _f3("Made Up")})
    folder.mm.remove_mod(first.mod_id)
    assert [c[2] for c in folder.cards()] == [True]
    # ... which is all of the mod now
    second = folder.cards()[0][0]
    assert folder.db.connection.execute(
        "SELECT primary_id, mod_id FROM mod_companions").fetchall() == [
            (second, second)]


# ── the window's update: a new row, then the old one goes ───────────────


def test_the_windows_update_replaces_both_cards(folder):
    from types import SimpleNamespace

    from cdumm.gui import fluent_window as fw
    files = LAYOUTS["cb"]
    first = folder.drop({**files, "x.field.json": _f3("Made Up", 1)})
    con = folder.db.connection
    old = [c[0] for c in folder.cards()]
    con.execute("UPDATE mods SET enabled = 1, priority = 7 WHERE id = ?",
                (old[1],))
    con.execute("UPDATE mods SET name = 'Made Up (updating)' WHERE id = ?",
                (first.mod_id,))
    con.commit()
    new = folder.drop({**files, "x.field.json": _f3("Made Up", 7)})
    win = SimpleNamespace(_db=folder.db, _mod_manager=folder.mm)
    fw._hand_over_companions(win, first.mod_id, new.mod_id, "Made Up")
    folder.mm.remove_mod(first.mod_id)
    cards = folder.cards()
    assert len(cards) == 2 and not {c[0] for c in cards} & set(old)
    assert con.execute("SELECT enabled, priority FROM mods WHERE id = ?",
                       (cards[1][0],)).fetchone() == (1, 7)
    assert folder.source(cards[1][0])["intents"][0]["new"] == 7


def test_the_window_updates_the_mod_not_its_second_card(folder):
    from types import SimpleNamespace

    from cdumm.gui.fluent_window import CdummWindow
    first = folder.drop({**LAYOUTS["cb"], "x.field.json": _f3("Made Up")})
    second = folder.cards()[1][0]
    folder.db.connection.execute(
        "UPDATE mods SET priority = 0 WHERE id = ?", (second,))
    folder.db.connection.commit()
    win = SimpleNamespace(_db=folder.db, _mod_manager=folder.mm)
    assert mod_companions.primary_of(folder.db, second) == first.mod_id
    assert CdummWindow._match_existing_by_name(
        win, Path("Made Up.zip")) == first.mod_id
