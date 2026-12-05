"""Switching a JSON multi-variant mod's variant, or its "Configure
options..." picks, in the cog must change the apply fingerprint.

The cog's Apply runs variant_handler.update_variant_selection, which
rewrites CDMods/mods/<id>/merged.json at the SAME path. The fingerprint
used to hash that path but not what the file holds, so it came out
byte-identical: the next Apply said "Already up to date!" and the
previously applied variant stayed in game until Revert + Apply.

The fingerprint now hashes an enabled mod's json_source contents too.
These tests drive the real import_multi_variant / update_variant_selection
and ApplyWorker on synthetic files under tmp_path.
"""
from __future__ import annotations

import json
from pathlib import Path

from cdumm.engine.apply_engine import ApplyWorker
from cdumm.engine.variant_handler import import_multi_variant, update_variant_selection
from cdumm.storage.database import Database


def _qt_app():
    from PySide6.QtCore import QCoreApplication
    return QCoreApplication.instance() or QCoreApplication([])


def _speed_preset(new: bytes) -> dict:
    return {"name": "Speed Mod", "version": "1.0", "patches": [{
        "game_file": "ui/config.xml", "changes": [{
            "offset": 16, "original": b"100".hex(),
            "patched": new.hex(), "label": "speed"}]}]}


def _two_label_preset() -> dict:
    return {"name": "Speed Mod", "version": "1.0", "patches": [{
        "game_file": "ui/config.xml", "changes": [
            {"offset": 16, "original": b"100".hex(),
             "patched": b"200".hex(), "label": "speed x2"},
            {"offset": 40, "original": b"vanilla".hex(),
             "patched": b"modded!".hex(), "label": "label text"}]}]}


def _variant_mod(tmp_path: Path, payloads: list[tuple[str, dict]],
                 first_enabled: str):
    """Import ``payloads`` as one enabled multi-variant mod with only
    ``first_enabled`` ticked, the way the multi-preset picker does."""
    game = tmp_path / "game"
    cdmods = game / "CDMods"
    mods_dir = cdmods / "mods"
    vanilla = cdmods / "vanilla"
    mods_dir.mkdir(parents=True)
    vanilla.mkdir(parents=True)
    drop = tmp_path / "drop"
    drop.mkdir()
    presets = []
    for name, payload in payloads:
        p = drop / f"{name}.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        presets.append((p, payload))
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    res = import_multi_variant(
        presets=presets, source=tmp_path / "Speed Mod.zip",
        game_dir=game, mods_dir=mods_dir, db=db,
        initial_selection={p for p, _ in presets if p.stem == first_enabled})
    mod_id = res["mod_id"]
    db.connection.execute("UPDATE mods SET enabled = 1 WHERE id = ?", (mod_id,))
    db.connection.commit()
    return game, cdmods, mods_dir, vanilla, db, mod_id


def _fingerprint(game: Path, vanilla: Path, db: Database) -> str:
    _qt_app()
    worker = ApplyWorker(game, vanilla, db.db_path)
    worker._db = db  # _compute_apply_fingerprint expects _db (set in run())
    return worker._compute_apply_fingerprint()


def _variants(db: Database, mod_id: int) -> list[dict]:
    return json.loads(db.connection.execute(
        "SELECT variants FROM mods WHERE id = ?", (mod_id,)).fetchone()[0])


def _json_source(db: Database, mod_id: int) -> str:
    return db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()[0]


def _pick(variants: list[dict], prefix: str) -> list[dict]:
    """The cog's selection list with only ``prefix``* ticked."""
    return [{"label": v["label"], "filename": v["filename"],
             "enabled": v["filename"].startswith(prefix),
             "group": v["group"]} for v in variants]


def test_variant_switch_changes_apply_fingerprint(tmp_path: Path) -> None:
    game, _cdmods, mods_dir, vanilla, db, mod_id = _variant_mod(
        tmp_path, [("A_speed200", _speed_preset(b"200")),
                   ("B_speed300", _speed_preset(b"300"))], "A_speed200")
    path_before = _json_source(db, mod_id)
    fp_before = _fingerprint(game, vanilla, db)

    update_variant_selection(mod_id, _pick(_variants(db, mod_id), "B_"),
                             mods_dir, db)

    merged = json.loads(Path(_json_source(db, mod_id)).read_text(
        encoding="utf-8"))
    # Same path, new content: exactly the case the path-only hash missed.
    assert _json_source(db, mod_id) == path_before
    assert merged["patches"][0]["changes"][0]["patched"] == b"300".hex()
    assert _fingerprint(game, vanilla, db) != fp_before, (
        "switching the variant in the cog rewrote merged.json but left "
        "the apply fingerprint unchanged, so Apply would fast-path "
        "'Already up to date!' and keep the old variant in game")
    db.close()


def test_label_pick_change_changes_apply_fingerprint(tmp_path: Path) -> None:
    game, _cdmods, mods_dir, vanilla, db, mod_id = _variant_mod(
        tmp_path, [("A_two_labels", _two_label_preset())], "A_two_labels")
    variants = _variants(db, mod_id)
    fp_before = _fingerprint(game, vanilla, db)

    # "Configure options..." on the variant: keep change (0, 0) only.
    update_variant_selection(
        mod_id, _pick(variants, "A_"), mods_dir, db,
        label_selections={variants[0]["filename"]: [[0, 0]]})

    merged = json.loads(Path(_json_source(db, mod_id)).read_text(
        encoding="utf-8"))
    assert [c["label"] for c in merged["patches"][0]["changes"]] == [
        "speed x2"]
    assert _fingerprint(game, vanilla, db) != fp_before
    db.close()


def test_cog_apply_without_a_change_keeps_the_fingerprint(
        tmp_path: Path) -> None:
    """Re-confirming the same variant must not force a full Apply: the
    rewritten merged.json is byte-identical, so the hash is too."""
    game, _cdmods, mods_dir, vanilla, db, mod_id = _variant_mod(
        tmp_path, [("A_speed200", _speed_preset(b"200")),
                   ("B_speed300", _speed_preset(b"300"))], "A_speed200")
    fp_before = _fingerprint(game, vanilla, db)

    update_variant_selection(mod_id, _pick(_variants(db, mod_id), "A_"),
                             mods_dir, db)

    assert _fingerprint(game, vanilla, db) == fp_before
    db.close()


def test_missing_json_source_does_not_break_the_fingerprint(
        tmp_path: Path) -> None:
    game, _cdmods, _mods_dir, vanilla, db, mod_id = _variant_mod(
        tmp_path, [("A_speed200", _speed_preset(b"200"))], "A_speed200")
    Path(_json_source(db, mod_id)).unlink()

    fp = _fingerprint(game, vanilla, db)

    assert len(fp) == 16 and fp == _fingerprint(game, vanilla, db)
    db.close()


def test_apply_after_variant_switch_does_not_say_already_up_to_date(
        tmp_path: Path) -> None:
    """The whole path: a previous overlay Apply left its fingerprint and
    overlay behind, the user switches the variant in the cog, then
    presses Apply. The worker must not take the fast path."""
    game, cdmods, mods_dir, vanilla, db, mod_id = _variant_mod(
        tmp_path, [("A_speed200", _speed_preset(b"200")),
                   ("B_speed300", _speed_preset(b"300"))], "A_speed200")
    # What a successful overlay Apply leaves: the fingerprint it computed,
    # the overlay cache naming the overlay dir, and that dir's 0.paz.
    (cdmods / ".apply_fingerprint").write_text(
        _fingerprint(game, vanilla, db), encoding="utf-8")
    (cdmods / ".overlay_cache.json").write_text(
        json.dumps({"_overlay_dir": "0036"}), encoding="utf-8")
    (game / "0036").mkdir()
    (game / "0036" / "0.paz").write_bytes(b"overlay built from variant A")

    update_variant_selection(mod_id, _pick(_variants(db, mod_id), "B_"),
                             mods_dir, db)
    db_path = db.db_path
    db.close()

    _qt_app()
    worker = ApplyWorker(game, vanilla, db_path)
    progress: list[tuple[int, str]] = []
    worker.progress_updated.connect(lambda p, m: progress.append((p, m)))
    worker.run()

    assert progress, "the worker emitted no progress at all"
    assert (100, "Already up to date!") not in progress, progress
