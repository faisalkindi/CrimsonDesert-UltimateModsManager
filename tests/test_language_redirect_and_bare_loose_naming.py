"""Regression tests for:
1. ``ApplyWorker._apply_language_redirect`` handling multi-language mods,
   ENTR deltas, single-language standalone PAZ mods, multi-mod priority
   merges, and ``revert_files`` safety without clobbering native language
   deltas (e.g. Quick Store Strings shipping both ``0020`` English and
   ``0022`` Russian).
2. Pattern 3 (``files/NNNN/``) and Pattern 4 (bare ``NNNN/``) loose-file
   mods preserving ``modinfo.json`` metadata (title, version, author,
   description) and falling back to the archive/folder name instead of
   naming the mod after a random temp staging directory UUID.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import py7zr
import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine.apply_engine import ApplyWorker
from cdumm.engine.delta_engine import load_entry_delta
from cdumm.engine.import_handler import (
    find_loose_file_variants,
    import_from_7z,
    import_from_folder,
    import_from_zip,
)
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.storage.database import Database

_VANILLA_XML = b'<?xml version="1.0" encoding="utf-8"?>\n<Root><V>1</V></Root>\n'
_MOD_XML = b'<?xml version="1.0" encoding="utf-8"?>\n<Root><V>2</V></Root>\n'
_VANILLA_ENG_PALOC = b"PALOC_ENG_VANILLA_0001"
_MOD_ENG_PALOC = b"PALOC_ENG_MODDED__0002"
_VANILLA_RUS_PALOC = b"PALOC_RUS_VANILLA_0001"
_MOD_RUS_PALOC = b"PALOC_RUS_MODDED__0002"

_HEX_UUID_RE = re.compile(r"^[0-9a-f]{16,}$", re.IGNORECASE)


def _make_steam_game_with_lang(
    tmp_path: Path, language: str,
) -> tuple[Path, Path, Database, SnapshotManager]:
    """Create a synthetic Steam library layout ``steamapps/common/Crimson Desert``
    with ``appmanifest_3321460.acf`` configured for ``language``, plus real
    ``0009``, ``0020`` (English), and ``0022`` (Russian) PAZ/PAMT archives."""
    steamapps = tmp_path / "steamapps"
    game_dir = steamapps / "common" / "Crimson Desert"
    for d in ("0009", "0020", "0022"):
        (game_dir / d).mkdir(parents=True, exist_ok=True)
    (steamapps / "appmanifest_3321460.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"3321460"\n\t"UserConfig"\n\t{\n'
        f'\t\t"language"\t\t"{language}"\n\t}}\n}}\n',
        encoding="utf-8",
    )

    paz9, pamt9, _ = build_overlay(
        [
            (_VANILLA_XML, {
                "entry_path": "character/cutscene_weapon.xml",
                "pamt_dir": "0009",
                "compression_type": 2,
            }),
        ],
        game_dir=game_dir,
    )
    (game_dir / "0009" / "0.paz").write_bytes(paz9)
    (game_dir / "0009" / "0.pamt").write_bytes(pamt9)

    paz20, pamt20, _ = build_overlay(
        [
            (_VANILLA_ENG_PALOC, {
                "entry_path": "gamedata/stringtable/binary__/eng/inventory.paloc",
                "pamt_dir": "0020",
                "compression_type": 2,
            }),
        ],
        game_dir=game_dir,
    )
    (game_dir / "0020" / "0.paz").write_bytes(paz20)
    (game_dir / "0020" / "0.pamt").write_bytes(pamt20)

    paz22, pamt22, _ = build_overlay(
        [
            (_VANILLA_RUS_PALOC, {
                "entry_path": "gamedata/stringtable/binary__/rus/inventory.paloc",
                "pamt_dir": "0022",
                "compression_type": 2,
            }),
        ],
        game_dir=game_dir,
    )
    (game_dir / "0022" / "0.paz").write_bytes(paz22)
    (game_dir / "0022" / "0.pamt").write_bytes(pamt22)

    cdmods = tmp_path / "cdmods"
    deltas_dir = cdmods / "deltas"
    deltas_dir.mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    snap = SnapshotManager(db)
    for rel in (
        "0009/0.paz", "0009/0.pamt",
        "0020/0.paz", "0020/0.pamt",
        "0022/0.paz", "0022/0.pamt",
    ):
        p = game_dir / rel
        h, sz = hash_file(p)
        db.connection.execute(
            "INSERT OR REPLACE INTO snapshots (file_path, file_hash, file_size) "
            "VALUES (?, ?, ?)",
            (rel, h, sz),
        )
    db.connection.commit()
    return game_dir, deltas_dir, db, snap


def _make_worker(game_dir: Path, db: Database, tmp_path: Path) -> ApplyWorker:
    worker = ApplyWorker(
        game_dir=game_dir,
        vanilla_dir=tmp_path / "vanilla",
        db_path=tmp_path / "cdmods" / "cdumm.db",
    )
    worker._db = db
    return worker


# ── 1. Multi-language & ENTR language-redirect tests ─────────────────


def test_multilang_entr_mod_preserves_native_english_on_english_install(tmp_path):
    """A multi-language ENTR mod shipping both ``0020`` (English) and ``0022``
    (Russian) must keep its English delta intact on an English Steam install
    instead of overwriting ``0020/0.paz`` with ``0022/0.paz``."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "english")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "eng.delta"),
                "mod_name": "Quick Store Strings",
                "is_new": False,
                "entry_path": "gamedata/stringtable/binary__/eng/inventory.paloc",
                "priority": 1,
            }],
            "0022/0.paz": [{
                "delta_path": str(tmp_path / "rus.delta"),
                "mod_name": "Quick Store Strings",
                "is_new": False,
                "entry_path": "gamedata/stringtable/binary__/rus/inventory.paloc",
                "priority": 1,
            }],
        }
        new_deltas, new_reverts = worker._apply_language_redirect(file_deltas, set())
        assert "0020/0.paz" in new_deltas
        assert "0022/0.paz" in new_deltas
        assert [d["entry_path"] for d in new_deltas["0020/0.paz"]] == [
            "gamedata/stringtable/binary__/eng/inventory.paloc"
        ]
        assert [d["entry_path"] for d in new_deltas["0022/0.paz"]] == [
            "gamedata/stringtable/binary__/rus/inventory.paloc"
        ]
        assert new_reverts == set()
    finally:
        db.close()


def test_multilang_entr_mod_preserves_native_russian_on_russian_install(tmp_path):
    """On a Russian Steam install (``0022``), ``0020/0.paz`` must not clobber
    ``0022/0.paz`` either."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "russian")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "eng.delta"),
                "mod_name": "Quick Store Strings",
                "is_new": False,
                "entry_path": "gamedata/stringtable/binary__/eng/inventory.paloc",
                "priority": 1,
            }],
            "0022/0.paz": [{
                "delta_path": str(tmp_path / "rus.delta"),
                "mod_name": "Quick Store Strings",
                "is_new": False,
                "entry_path": "gamedata/stringtable/binary__/rus/inventory.paloc",
                "priority": 1,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert [d["entry_path"] for d in new_deltas["0022/0.paz"]] == [
            "gamedata/stringtable/binary__/rus/inventory.paloc"
        ]
        assert [d["entry_path"] for d in new_deltas["0020/0.paz"]] == [
            "gamedata/stringtable/binary__/eng/inventory.paloc"
        ]
    finally:
        db.close()


def test_single_lang_entr_mod_stays_under_own_key_on_third_language(tmp_path):
    """ENTR deltas embed their own ``entry_path`` and ``pamt_dir`` inside the
    delta metadata; renaming their outer key would mismatch ``force_inplace``
    or clobber another mod without rewriting ``entry_path``."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "korean")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "eng.delta"),
                "mod_name": "EngOnly",
                "is_new": False,
                "entry_path": "gamedata/stringtable/binary__/eng/inventory.paloc",
                "priority": 1,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert set(new_deltas.keys()) == {"0020/0.paz"}
    finally:
        db.close()


def test_single_lang_standalone_paz_redirects_and_rewrites_pamt(tmp_path):
    """JMM-parity standalone PAZ language redirect must still rewrite ``0020/``
    to ``0019/`` and rewrite ``localizationstring_eng.paloc`` to
    ``localizationstring_kor.paloc`` in memory for Korean installs."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "korean")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        paz_bytes, pamt_bytes, _ = build_overlay(
            [
                (b"LOC_PAYLOAD_BYTES", {
                    "entry_path": (
                        "gamedata/stringtable/binary__/localizationstring_eng.paloc"
                    ),
                    "pamt_dir": "0020",
                    "compression_type": 2,
                }),
            ],
            game_dir=game_dir,
        )
        paz_delta = tmp_path / "0020_0.paz.delta"
        pamt_delta = tmp_path / "0020_0.pamt.delta"
        paz_delta.write_bytes(paz_bytes)
        pamt_delta.write_bytes(pamt_bytes)

        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(paz_delta),
                "mod_name": "StandaloneLoc",
                "is_new": True,
                "priority": 1,
            }],
            "0020/0.pamt": [{
                "delta_path": str(pamt_delta),
                "mod_name": "StandaloneLoc",
                "is_new": True,
                "priority": 1,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert "0019/0.paz" in new_deltas
        assert "0019/0.pamt" in new_deltas
        assert "0020/0.paz" not in new_deltas
        assert "0020/0.pamt" not in new_deltas
        rewritten = new_deltas["0019/0.pamt"][0].get("_rewritten_bytes")
        assert rewritten is not None
        assert b"localizationstring_kor.paloc" in rewritten
        assert b"localizationstring_eng.paloc" not in rewritten
    finally:
        db.close()


def test_multilang_standalone_paz_keeps_native_group_without_clobber(tmp_path):
    """A multi-language standalone PAZ mod shipping both ``0020`` and ``0022``
    on an English (``0020``) install must keep ``0020`` untouched."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "english")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "eng.paz"),
                "mod_name": "MultiStandalone",
                "is_new": True,
                "priority": 1,
            }],
            "0022/0.paz": [{
                "delta_path": str(tmp_path / "rus.paz"),
                "mod_name": "MultiStandalone",
                "is_new": True,
                "priority": 1,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert new_deltas["0020/0.paz"][0]["delta_path"].endswith("eng.paz")
        assert new_deltas["0022/0.paz"][0]["delta_path"].endswith("rus.paz")
    finally:
        db.close()


def test_multilang_standalone_paz_on_third_language_prefers_english(tmp_path):
    """If a single standalone PAZ mod ships both ``0020`` (English) and ``0022``
    (Russian) on a Korean (``0019``) install, redirect English (``0020``) once
    into ``0019`` instead of letting ``0022`` overwrite it."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "korean")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "eng.paz"),
                "mod_name": "MultiStandalone",
                "is_new": True,
                "priority": 1,
            }],
            "0022/0.paz": [{
                "delta_path": str(tmp_path / "rus.paz"),
                "mod_name": "MultiStandalone",
                "is_new": True,
                "priority": 1,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert "0019/0.paz" in new_deltas
        assert len(new_deltas["0019/0.paz"]) == 1
        assert new_deltas["0019/0.paz"][0]["delta_path"].endswith("eng.paz")
        # Non-preferred group stays under its original key instead of overwriting 0019.
        assert "0022/0.paz" in new_deltas
    finally:
        db.close()


def test_two_distinct_standalone_mods_merge_by_priority_on_redirect(tmp_path):
    """Two different standalone PAZ mods redirecting into ``0019/0.paz`` must
    merge instead of clobbering, with lower priority number winning (last)."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "korean")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "winner.paz"),
                "mod_name": "ModWinner",
                "is_new": True,
                "priority": 1,
            }],
            "0022/0.paz": [{
                "delta_path": str(tmp_path / "loser.paz"),
                "mod_name": "ModLoser",
                "is_new": True,
                "priority": 5,
            }],
        }
        new_deltas, _ = worker._apply_language_redirect(file_deltas, set())
        assert [d["mod_name"] for d in new_deltas["0019/0.paz"]] == [
            "ModLoser",
            "ModWinner",
        ]
    finally:
        db.close()


def test_revert_files_never_reverts_active_user_group(tmp_path):
    """Redirecting ``revert_files`` must never put an actively-modded
    ``user_group`` file or PAMT into the revert set."""
    game_dir, _, db, _ = _make_steam_game_with_lang(tmp_path, "korean")
    try:
        worker = _make_worker(game_dir, db, tmp_path)
        file_deltas = {
            "0020/0.paz": [{
                "delta_path": str(tmp_path / "active.paz"),
                "mod_name": "ActiveMod",
                "is_new": True,
                "priority": 1,
            }],
        }
        reverts = ["0022/0.paz", "0022/0.pamt", "0026/0.paz"]
        new_deltas, new_reverts = worker._apply_language_redirect(
            file_deltas, reverts)
        assert "0019/0.paz" in new_deltas
        assert "0019/0.paz" not in new_reverts
        assert "0019/0.pamt" not in new_reverts
        assert isinstance(new_reverts, list)
    finally:
        db.close()


def test_multilang_cb_zip_import_and_apply_preserves_eng_paloc(tmp_path):
    """End-to-end: importing a multi-language CB archive (``0020`` eng +
    ``0022`` rus) and running ``_get_file_deltas`` + ``_apply_language_redirect``
    on an English install must keep BOTH ``eng/inventory.paloc`` and
    ``rus/inventory.paloc`` ready for staging."""
    game_dir, deltas_dir, db, snap = _make_steam_game_with_lang(tmp_path, "english")
    try:
        zpath = tmp_path / "QuickStoreStrings.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr(
                "manifest.json",
                json.dumps({"id": "Quick Store Strings", "version": "1"}),
            )
            zf.writestr(
                "files/0020/gamedata/stringtable/binary__/eng/inventory.paloc",
                _MOD_ENG_PALOC,
            )
            zf.writestr(
                "files/0022/gamedata/stringtable/binary__/rus/inventory.paloc",
                _MOD_RUS_PALOC,
            )

        res = import_from_zip(zpath, game_dir, db, snap, deltas_dir)
        assert not res.error, f"unexpected error: {res.error}"
        assert res.mod_id is not None
        db.connection.execute(
            "UPDATE mods SET enabled = 1 WHERE id = ?", (res.mod_id,)
        )
        db.connection.commit()

        worker = _make_worker(game_dir, db, tmp_path)
        raw_deltas = worker._get_file_deltas()
        raw_reverts = worker._get_files_to_revert(set(raw_deltas.keys()))
        final_deltas, _ = worker._apply_language_redirect(raw_deltas, raw_reverts)

        assert "0020/0.paz" in final_deltas
        assert "0022/0.paz" in final_deltas
        eng_delta = final_deltas["0020/0.paz"][0]
        rus_delta = final_deltas["0022/0.paz"][0]
        assert eng_delta["delta_path"] != rus_delta["delta_path"]

        eng_bytes, eng_meta = load_entry_delta(Path(eng_delta["delta_path"]))
        rus_bytes, rus_meta = load_entry_delta(Path(rus_delta["delta_path"]))
        assert eng_meta["pamt_dir"] == "0020"
        assert rus_meta["pamt_dir"] == "0022"
        assert eng_bytes == _MOD_ENG_PALOC
        assert rus_bytes == _MOD_RUS_PALOC
    finally:
        db.close()


# ── 2. Pattern 3 & Pattern 4 bare loose-file naming tests ────────────


def test_pattern4_zip_with_modinfo_preserves_title_and_version(tmp_path):
    """A ZIP shipping bare ``0009/...`` + ``modinfo.json`` at root (like Nexus
    #4516 Keep Two-Handed Weapons in Cutscenes 1.3) must use ``modinfo.json``'s
    title and version, never a random temp extraction directory UUID."""
    game_dir, deltas_dir, db, snap = _make_steam_game_with_lang(tmp_path, "english")
    try:
        zpath = tmp_path / "4516_Keep_Two_Handed_Weapons_In_Cutscenes_1.3.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr(
                "modinfo.json",
                json.dumps({
                    "name": "Keep Two-Handed Weapons in Cutscenes",
                    "version": "1.3",
                    "author": "TestAuthor",
                    "description": "Keeps weapon visible",
                }),
            )
            zf.writestr("0009/character/cutscene_weapon.xml", _MOD_XML)

        res = import_from_zip(zpath, game_dir, db, snap, deltas_dir)
        assert not res.error, f"unexpected error: {res.error}"
        assert res.mod_id is not None
        assert not _HEX_UUID_RE.match(res.name), f"got temp UUID name: {res.name!r}"
        assert res.name == "Keep Two Handed Weapons In Cutscenes"

        row = db.connection.execute(
            "SELECT name, version, author, description FROM mods WHERE id = ?",
            (res.mod_id,),
        ).fetchone()
        assert row == (
            "Keep Two Handed Weapons In Cutscenes",
            "1.3",
            "TestAuthor",
            "Keeps weapon visible",
        )
    finally:
        db.close()


def test_pattern4_zip_without_modinfo_uses_zip_stem_not_temp_uuid(tmp_path):
    """A Pattern 4 ZIP with bare ``0009/...`` and NO ``modinfo.json`` must fall
    back to the ZIP filename stem instead of naming the mod after the random
    hex staging directory."""
    game_dir, deltas_dir, db, snap = _make_steam_game_with_lang(tmp_path, "english")
    try:
        zpath = tmp_path / "Custom_Cutscene_Fix.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("0009/character/cutscene_weapon.xml", _MOD_XML)

        res = import_from_zip(zpath, game_dir, db, snap, deltas_dir)
        assert not res.error, f"unexpected error: {res.error}"
        assert not _HEX_UUID_RE.match(res.name), f"got temp UUID name: {res.name!r}"
        assert res.name == "Custom Cutscene Fix"
    finally:
        db.close()


@pytest.mark.parametrize("with_modinfo", [True, False])
def test_pattern3_zip_and_7z_naming(tmp_path, with_modinfo):
    """Pattern 3 (``files/NNNN/``) archives in ZIP and 7z must read
    ``modinfo.json`` when present and otherwise fall back to the archive stem
    rather than the temp extraction directory UUID."""
    game_dir, deltas_dir, db, snap = _make_steam_game_with_lang(tmp_path, "english")
    try:
        src = tmp_path / ("src_mi" if with_modinfo else "src_nomi")
        (src / "files" / "0009" / "character").mkdir(parents=True)
        (src / "files" / "0009" / "character" / "cutscene_weapon.xml").write_bytes(
            _MOD_XML
        )
        if with_modinfo:
            (src / "modinfo.json").write_text(
                json.dumps({
                    "name": "Pattern Three Mod",
                    "version": "2.4",
                    "author": "Author3",
                }),
                encoding="utf-8",
            )

        archive_7z = tmp_path / "Archive_Pattern_Three.7z"
        with py7zr.SevenZipFile(archive_7z, "w") as zf:
            for f in src.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(src).as_posix())

        res = import_from_7z(archive_7z, game_dir, db, snap, deltas_dir)
        assert not res.error, f"unexpected error: {res.error}"
        assert not _HEX_UUID_RE.match(res.name), f"got temp UUID name: {res.name!r}"

        row = db.connection.execute(
            "SELECT name, version, author FROM mods WHERE id = ?",
            (res.mod_id,),
        ).fetchone()
        if with_modinfo:
            assert res.name == "Pattern Three Mod"
            assert row == ("Pattern Three Mod", "2.4", "Author3")
        else:
            assert res.name == "Archive Pattern Three"
            assert row == ("Archive Pattern Three", None, None)
    finally:
        db.close()


@pytest.mark.parametrize("with_modinfo", [True, False])
def test_pattern4_folder_naming(tmp_path, with_modinfo):
    """Folder imports of bare ``NNNN/`` mods must read ``modinfo.json`` when
    present and otherwise keep the folder name."""
    game_dir, deltas_dir, db, snap = _make_steam_game_with_lang(tmp_path, "english")
    try:
        folder = tmp_path / "Folder_Cutscene_Mod"
        (folder / "0009" / "character").mkdir(parents=True)
        (folder / "0009" / "character" / "cutscene_weapon.xml").write_bytes(_MOD_XML)
        if with_modinfo:
            (folder / "modinfo.json").write_text(
                json.dumps({"name": "Folder Modinfo Name", "version": "3.0"}),
                encoding="utf-8",
            )

        res = import_from_folder(folder, game_dir, db, snap, deltas_dir)
        assert not res.error, f"unexpected error: {res.error}"
        row = db.connection.execute(
            "SELECT name, version FROM mods WHERE id = ?",
            (res.mod_id,),
        ).fetchone()
        if with_modinfo:
            assert row == ("Folder Modinfo Name", "3.0")
        else:
            assert row == ("Folder Cutscene Mod", None)
    finally:
        db.close()


def test_pattern3_multi_variant_subfolders_keep_variant_names(tmp_path):
    """Multi-variant Pattern 3/4 packs in subfolders must still surface each
    subfolder's name cleanly for the variant picker."""
    for variant in ("[01] Original", "[02] Full Bang"):
        d = tmp_path / variant / "files" / "0009" / "character"
        d.mkdir(parents=True)
        (d / "cutscene_weapon.xml").write_bytes(_MOD_XML)

    variants = find_loose_file_variants(tmp_path)
    assert sorted(v["id"] for v in variants) == ["[01] Original", "[02] Full Bang"]
    assert sorted(v["_modinfo"]["title"] for v in variants) == [
        "[01] Original",
        "[02] Full Bang",
    ]
