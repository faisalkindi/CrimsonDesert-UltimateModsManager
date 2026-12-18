"""Three real DropSets mods share the title "DropSets Mod": each Format 3
import stored its JSON as CDMods/mods/DropSets Mod.json, so every
import overwrote the one before and all three mod rows applied the last
mod's intents. Each mod keeps its own file, and an update writes the
mod's own one.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock


def _mod(path, title, new):
    path.write_text(json.dumps({
        "format": 3, "modinfo": {"title": title, "version": "1.0"},
        "target": "dropsetinfo.pabgb",
        "intents": [{"entry": "X", "key": 1, "field": "_dropTagNameHash",
                     "op": "set", "new": new}]}), encoding="utf-8")
    return path


def test_two_mods_with_one_title_keep_their_own_json(tmp_path, monkeypatch):
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.storage.database import Database

    entry = MagicMock()
    entry.paz_file = "/fake/0008/0.paz"
    entry.offset = 100
    entry.comp_size = 50
    monkeypatch.setattr(
        "cdumm.engine.json_patch_handler._find_pamt_entry",
        lambda game_file, _game_dir: entry)
    db = Database(tmp_path / "test.db")
    db.initialize()
    try:
        ids = []
        for i in (1, 2, 3):
            src = _mod(tmp_path / f"in{i}.field.json", "DropSets Mod", i)
            res = import_from_natt_format_3(
                json_path=src, game_dir=tmp_path, db=db,
                snapshot=MagicMock(), deltas_dir=tmp_path / "deltas")
            assert not res.error, res.error
            ids.append(res.mod_id)
        rows = dict(db.connection.execute(
            "SELECT id, json_source FROM mods").fetchall())
        paths = [rows[i] for i in ids]
        assert len(set(paths)) == 3, paths
        got = [json.loads(open(p, encoding="utf-8").read())
               ["intents"][0]["new"] for p in paths]
        assert got == [1, 2, 3]

        # an update of the second mod writes its own file only
        src = _mod(tmp_path / "upd.field.json", "DropSets Mod", 22)
        res = import_from_natt_format_3(
            json_path=src, game_dir=tmp_path, db=db, snapshot=MagicMock(),
            deltas_dir=tmp_path / "deltas", existing_mod_id=ids[1])
        assert not res.error, res.error
        rows = dict(db.connection.execute(
            "SELECT id, json_source FROM mods").fetchall())
        assert [rows[i] for i in ids] == paths
        got = [json.loads(open(p, encoding="utf-8").read())
               ["intents"][0]["new"] for p in paths]
        assert got == [1, 22, 3]
    finally:
        db.close()


def test_a_json_patch_mod_with_a_format3_mods_title_keeps_its_own_json(
        tmp_path, monkeypatch):
    """A Format 3 mod and then a JSON patch mod (import_json_fast), both
    titled "DropSets Mod": the second gets its own file, and an update of
    it writes that file, not the Format 3 mod's."""
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.json_patch_handler import import_json_fast
    from cdumm.storage.database import Database

    entry = MagicMock()
    entry.paz_file = "/fake/0008/0.paz"
    entry.paz_index = 0
    entry.path = "gamedata/dropsetinfo.pabgb"
    entry.offset = 100
    entry.comp_size = 50
    monkeypatch.setattr(
        "cdumm.engine.json_patch_handler._find_pamt_entry",
        lambda game_file, _game_dir: entry)
    db = Database(tmp_path / "test.db")
    db.initialize()
    try:
        src = _mod(tmp_path / "in.field.json", "DropSets Mod", 7)
        res = import_from_natt_format_3(
            json_path=src, game_dir=tmp_path, db=db,
            snapshot=MagicMock(), deltas_dir=tmp_path / "deltas")
        assert not res.error, res.error
        f3 = db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?",
            (res.mod_id,)).fetchone()[0]

        def patch(b):
            return {"name": "DropSets Mod", "patches": [
                {"game_file": "gamedata/dropsetinfo.pabgb",
                 "changes": [{"offset": 0, "original": "00",
                              "patched": b}]}]}
        out = import_json_fast(patch("01"), tmp_path, db, tmp_path / "mods",
                               "DropSets Mod")
        assert out is not None
        rows = dict(db.connection.execute(
            "SELECT id, json_source FROM mods").fetchall())
        assert len(set(rows.values())) == 2, rows
        assert json.loads(open(f3, encoding="utf-8").read())["format"] == 3
        jp = rows[out["mod_id"]]

        out2 = import_json_fast(patch("02"), tmp_path, db, tmp_path / "mods",
                                "DropSets Mod", existing_mod_id=out["mod_id"])
        assert out2 is not None
        rows = dict(db.connection.execute(
            "SELECT id, json_source FROM mods").fetchall())
        assert rows[out["mod_id"]] == jp and rows[res.mod_id] == f3
        assert json.loads(open(jp, encoding="utf-8").read())[
            "patches"][0]["changes"][0]["patched"] == "02"
        assert json.loads(open(f3, encoding="utf-8").read())["format"] == 3
    finally:
        db.close()
