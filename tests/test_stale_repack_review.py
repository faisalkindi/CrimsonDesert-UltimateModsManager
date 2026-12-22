"""Shapes of stale or index-only mods the first stale-archive guard missed.

Each test is one a review measured going wrong: a repack made before a
game update that changed files in place, a whole copy of a game folder
shipped as a new folder, a lone index beside other files, an index-only
mod next to a repack of the same folder, and bsdiff patches whose source
can't be the file they name. Every test builds its own tiny game; no
game install is read.
"""
from __future__ import annotations

from pathlib import Path

import bsdiff4
import pytest

from cdumm.engine import runtime_apply as ra
from cdumm.engine.delta_engine import DeltaSourceMismatch, apply_delta
from cdumm.engine.stale_archive import archive_slot_evidence, index_build_reasons
from cdumm.storage.database import Database

from .test_bsdiff_source_check import _bsdiff_env, _import_patch, _rand
from .test_runtime_apply import _build_nested_pamt, _run_apply
from .test_stale_repack_guard import (
    _MESH_A,
    _MESH_B,
    _add_mod,
    _game_with_meshes,
    _import_folder,
    _redirect,
    _with_paz_table,
)

_OLD_A = b"OLD_COPY_OF_A" * 10
_NEW_CFG = b"<config><speed>200</speed><x>much longer than before</x></config>"


def _served(env) -> dict[str, bytes]:
    files = ra.files_dir(env["game"])
    if not files.exists():
        return {}
    return {p.relative_to(files).as_posix(): p.read_bytes()
            for p in files.rglob("*") if p.is_file()}


def _enable_all(env) -> None:
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()


def _rows(env) -> list[tuple[str, int]]:
    db = Database(env["db_path"])
    db.initialize()
    try:
        return [(r[0], r[1]) for r in db.connection.execute(
            "SELECT file_path, is_new FROM mod_deltas")]
    finally:
        db.close()


# ── 1. a repack made before an in-place game update ──────────────────


def test_repack_with_nothing_moved_tells_which_files_it_replaces(tmp_path):
    """The game updated a.pac in place (same size and offset, as 2.07 ->
    2.07.01 did in 0010). A repack made before ships the old a.pac. Nothing
    in it shows its build, so it can't be refused; the import must say
    which files it takes as the mod's changes instead of nothing."""
    env = _game_with_meshes(tmp_path)
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", env["xml_plain"]),
        ("character/a.pac", b"MESH_O_" * 40),     # old copy, same size
        ("character/b.pac", b"MESH_Z_" * 40),     # the mod's own change
    ])
    folder = tmp_path / "Old Camera" / "0008"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(mod_paz)
    (folder / "0.pamt").write_bytes(mod_pamt)

    res, rows, _ = _import_folder(env, tmp_path / "Old Camera")

    assert not res.error, res.error
    assert "0008/0.paz" in rows
    assert "nothing in it shows which game version" in (res.info or "")
    assert "a.pac" in res.info and "b.pac" in res.info


def test_archive_slot_evidence_reads_the_slot_the_tool_left():
    game = (0x1234, 1000)
    assert archive_slot_evidence((0x1234, 1000), game, 1010) == "same"
    # The tool left the author's slot: its size isn't the mod's archive.
    assert archive_slot_evidence((0x9999, 990), game, 1010) == "other"
    # The tool rewrote the slot for its archive: no evidence either way.
    assert archive_slot_evidence((0x7777, 1010), game, 1010) == "unknown"
    # No checksum recorded: a placeholder, not the author's game.
    assert archive_slot_evidence((0, 990), game, 1010) == "unknown"


def test_index_build_reasons_refuses_a_shipped_archive_slot_from_another_build():
    pamt, paz = _build_nested_pamt([("ui/a.xml", b"<a/>" * 200)],
                                   compress=False)
    vanilla = _with_paz_table(pamt, [(0x1111, len(paz))])
    old = _with_paz_table(pamt, [(0x2222, len(paz) - 16)])
    rewritten = _with_paz_table(pamt, [(0x3333, len(paz) + 5)])

    reasons = index_build_reasons("0008", old, vanilla, shipped_paz={0},
                                  shipped_sizes={0: len(paz) + 5})
    assert any("its author started from" in r for r in reasons)
    assert index_build_reasons("0008", rewritten, vanilla, shipped_paz={0},
                               shipped_sizes={0: len(paz) + 5}) == []


# ── 2. a whole copy of a game folder shipped as a new folder ─────────

# Enough files for a folder to be told apart from a small one that a mod
# replaces whole (import_handler._COPY_MIN_FILES).
_FILLER = [(f"character/filler/f{i:03}.bin", b"%03d" % i) for i in range(520)]


def _stale_copy(root: Path) -> None:
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed></config>"),
        ("character/a.pac", _OLD_A),
        ("character/b.pac", _MESH_B),
        *_FILLER,
    ])
    root.mkdir(parents=True)
    (root / "0.paz").write_bytes(mod_paz)
    (root / "0.pamt").write_bytes(mod_pamt)


@pytest.mark.parametrize("where", ["", "0036"])
def test_stale_copy_of_a_game_folder_under_another_name_is_refused(tmp_path, where):
    """An old copy of 0008 (without the file a game update added),
    shipped unnumbered or as 0036, used to install as a folder of its own
    and serve all its files, the old a.pac included."""
    env = _game_with_meshes(tmp_path, extra=[
        *_FILLER, ("ui/hud/added.xml", b"<added/>")])
    root = tmp_path / "Camera"
    _stale_copy(root / where if where else root)

    res, rows, mods = _import_folder(env, root)

    assert res.error and "0008/0.paz" in res.error, (res.error, rows)
    assert "added.xml" in res.error
    assert rows == [] and mods == 0


def test_current_copy_of_a_game_folder_imports_only_what_differs(tmp_path):
    """The same copy made for the current build installs as changes to
    0008: only a.pac, not frozen copies of config.xml and b.pac."""
    env = _game_with_meshes(tmp_path, extra=_FILLER)
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", env["xml_plain"]),
        ("character/a.pac", b"MESH_N_" * 40),
        ("character/b.pac", _MESH_B),
        *_FILLER,
    ])
    folder = tmp_path / "Camera36" / "0036"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(mod_paz)
    (folder / "0.pamt").write_bytes(mod_pamt)

    res, _imported, _ = _import_folder(env, tmp_path / "Camera36")

    assert not res.error, res.error
    assert "copy of the game's 0008 folder" in (res.info or "")
    rows = _rows(env)
    assert rows and {fp for fp, _ in rows} <= {"0008/0.paz", "0008/0.pamt"}
    assert all(not is_new for _fp, is_new in rows)

    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert _served(env) == {"character/a.pac": b"MESH_N_" * 40}


def _write_archive(folder: Path, entries: list[tuple[str, bytes]]) -> None:
    pamt, paz = _build_nested_pamt(entries)
    folder.mkdir(parents=True)
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "0.paz").write_bytes(paz)


def test_copy_of_a_folder_with_colliding_short_paths_is_checked_but_kept_whole(
        tmp_path):
    """Two files of the folder share their first folder and name (as 6,000
    of 0010's do). An import by entry keeps one of the two, so the copy
    stays a folder of its own with both; an old one is still refused."""
    twins = [("character/x/same.bin", b"X" * 30), ("character/y/same.bin", b"Y" * 30)]
    env = _game_with_meshes(tmp_path, extra=[*_FILLER, *twins])
    mod = [("ui/hud/config.xml", env["xml_plain"]),
           ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B), *_FILLER,
           ("character/x/same.bin", b"1" * 30), ("character/y/same.bin", b"2" * 30)]
    _write_archive(tmp_path / "Twins" / "0036", mod)

    res, _imported, _ = _import_folder(env, tmp_path / "Twins")

    assert not res.error, res.error
    assert "copy of the game's 0008 folder" in (res.info or "")
    assert all(is_new for _fp, is_new in _rows(env))
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = _served(env)
    assert served["character/x/same.bin"] == b"1" * 30
    assert served["character/y/same.bin"] == b"2" * 30

    _write_archive(tmp_path / "OldTwins" / "0036", mod[1:])
    res, _imported, _ = _import_folder(env, tmp_path / "OldTwins")
    assert res.error and "0008/0.paz" in res.error and "config.xml" in res.error


def test_copy_of_a_game_folder_that_adds_files_keeps_them(tmp_path):
    env = _game_with_meshes(tmp_path, extra=_FILLER)
    _write_archive(tmp_path / "Adds" / "0036", [
        ("ui/hud/config.xml", env["xml_plain"]), ("character/a.pac", _MESH_A),
        ("character/b.pac", _MESH_B), *_FILLER, ("character/mine.pac", b"M" * 50)])

    res, _imported, _ = _import_folder(env, tmp_path / "Adds")

    assert not res.error, res.error
    assert all(is_new for _fp, is_new in _rows(env))
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert _served(env)["character/mine.pac"] == b"M" * 50


def test_repack_that_adds_an_archive_to_the_folder_is_not_refused(tmp_path):
    env = _game_with_meshes(tmp_path)
    pamt, paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>250</speed></config>"),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B)])
    folder = tmp_path / "TwoArchives" / "0008"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(paz)
    (folder / "1.paz").write_bytes(b"added")
    (folder / "0.pamt").write_bytes(
        _with_paz_table(pamt, [(0x55, len(paz)), (0x66, 5)]))

    res, rows, _ = _import_folder(env, tmp_path / "TwoArchives")

    assert not res.error, res.error
    assert "0008/0.paz" in rows


def _paloc(lang: str, name: str, tag: str) -> tuple[str, bytes]:
    return (f"gamedata/stringtable/binary__/{lang}/{name}.paloc",
            f"{lang}-{name}-{tag} ".encode() * 8)


_TABLES = ("ui", "item", "quest", "npc", "board", "house")


@pytest.mark.parametrize("mod", [
    [_paloc("eng", n, "mod") for n in _TABLES],        # a whole translation
    [_paloc("eng", n, "mod") for n in _TABLES[:4]],    # part of one
    [_paloc(lang, n, "mod") for lang in ("eng", "jpn") for n in _TABLES],
    [("aiscript/aichart.pai", b"chart-mod " * 5)],     # one of 0013's two files
], ids=["translation", "partial", "two-languages", "one-of-two"])
def test_override_of_a_small_game_folder_installs_as_its_own_folder(
        tmp_path, mod, monkeypatch):
    """The language folders list the same file names, and a translation
    replaces some or all of one's 45 tables. That is no copy of the game's
    folder: it was taken for the Korean one, and refused for the tables it
    doesn't change or served in the wrong language."""
    from cdumm.engine import language
    monkeypatch.setattr(language, "detect_steam_language", lambda _g: "english")
    env = _game_with_meshes(tmp_path)
    for folder, entries in {
            "0013": [("aiscript/aichart.pai", b"chart-game" * 5),
                     ("aiscript/pathfindtable.pai", b"path-game " * 5)],
            "0019": [_paloc("kor", n, "game") for n in _TABLES],
            "0020": [_paloc("eng", n, "game") for n in _TABLES],
            "0021": [_paloc("jpn", n, "game") for n in _TABLES]}.items():
        _write_archive(env["game"] / folder, entries)
    _write_archive(tmp_path / "Override" / "0036", mod)

    res, _imported, _ = _import_folder(env, tmp_path / "Override")

    assert not res.error, res.error
    assert res.info is None
    assert all(is_new for _fp, is_new in _rows(env))
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert _served(env) == dict(mod)


def test_index_paths_tell_the_language_folders_apart(tmp_path):
    from cdumm.engine.import_handler import _index_paths
    for lang in ("kor", "eng"):
        _write_archive(tmp_path / lang, [_paloc(lang, n, "x") for n in _TABLES])
    assert not (_index_paths(tmp_path / "kor" / "0.pamt")
                & _index_paths(tmp_path / "eng" / "0.pamt"))


def test_new_folder_of_the_mods_own_files_is_not_taken_for_a_copy(tmp_path):
    env = _game_with_meshes(tmp_path)
    mod_pamt, mod_paz = _build_nested_pamt([
        ("character/mymod/x.pac", b"X" * 64),
        ("character/mymod/y.pac", b"Y" * 64),
        ("character/a.pac", b"MESH_N_" * 40),
    ])
    folder = tmp_path / "Own" / "0036"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(mod_paz)
    (folder / "0.pamt").write_bytes(mod_pamt)

    res, _imported, _ = _import_folder(env, tmp_path / "Own")

    assert not res.error, res.error
    assert "copy of the game's" not in (res.info or "")
    assert all(is_new for _fp, is_new in _rows(env))


# ── 3. a lone index next to other files ──────────────────────────────


def test_lone_index_beside_a_papgt_is_still_an_index_only_mod(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    root = tmp_path / "CC"
    (root / "meta").mkdir(parents=True)
    (root / "0.pamt").write_bytes(
        _redirect(van_pamt, "character/a.pac", "character/b.pac"))
    (root / "meta" / "0.papgt").write_bytes(
        (env["game"] / "meta" / "0.papgt").read_bytes())

    res, rows, _ = _import_folder(env, root)

    assert not res.error, res.error
    assert "0008/0.pamt" in rows
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert _served(env).get("character/a.pac") == _MESH_B


def test_lone_index_beside_a_game_folder_is_not_packed_as_new(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    root = tmp_path / "CC2"
    (root / "0012").mkdir(parents=True)
    (root / "0.pamt").write_bytes(
        _redirect(van_pamt, "character/a.pac", "character/b.pac"))
    (root / "0012" / "0.pamt").write_bytes(
        (env["game"] / "0012" / "0.pamt").read_bytes())

    res, rows, _ = _import_folder(env, root)

    assert not res.error, res.error
    assert "0008/0.pamt" in rows
    assert not any(r.startswith(("0036", "0037", "0038")) for r in rows), rows
    # The 0012 index is the game's own: said, not stored.
    assert "0012/0.pamt" not in rows
    assert "changes nothing" in (res.info or "")


def test_lone_index_for_another_build_beside_other_files_is_refused(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    root = tmp_path / "CC3"
    (root / "meta").mkdir(parents=True)
    (root / "0.pamt").write_bytes(_with_paz_table(van_pamt, [(0xBEEF, 1)]))
    (root / "meta" / "0.papgt").write_bytes(
        (env["game"] / "meta" / "0.papgt").read_bytes())

    res, rows, mods = _import_folder(env, root)

    assert res.error and "0.pamt" in res.error
    assert "doesn't match any game folder" in res.error
    assert rows == [] and mods == 0


@pytest.mark.parametrize("spare", ["old build", "the game's own"])
def test_spare_index_beside_a_repack_does_not_stop_it(tmp_path, spare):
    """A leftover index in a subfolder of a current repack: the repack
    installs, and the note names what was left out."""
    env = _game_with_meshes(tmp_path)
    root = tmp_path / "Repack"
    new = b"<config><speed>250</speed></config>"
    _write_archive(root / "0008", [
        ("ui/hud/config.xml", new),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B)])
    (root / "old version").mkdir()
    van = (env["game"] / "0008" / "0.pamt").read_bytes()
    (root / "old version" / "0.pamt").write_bytes(
        van if spare == "the game's own" else _with_paz_table(van, [(0xBEEF, 1)]))

    res, rows, _ = _import_folder(env, root)

    assert not res.error, res.error
    assert "left out old version/0.pamt" in (res.info or "")
    assert set(rows) == {"0008/0.paz"}
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert _served(env) == {"ui/hud/config.xml": new}


def test_loose_file_mod_gets_no_note_about_its_game_version(tmp_path):
    """CDUMM builds the archive of a loose-file mod itself, from the
    player's own game."""
    import json
    env = _game_with_meshes(tmp_path)
    root = tmp_path / "Loose"
    (root / "files" / "0008" / "ui" / "hud").mkdir(parents=True)
    (root / "mod.json").write_text(json.dumps(
        {"modinfo": {"title": "Loose", "version": "1", "author": "x"}}))
    (root / "files" / "0008" / "ui" / "hud" / "config.xml").write_bytes(_NEW_CFG)

    res, rows, _ = _import_folder(env, root)

    assert not res.error, res.error
    assert rows == ["0008/0.paz"]
    assert res.info is None


def test_index_of_an_archive_left_out_for_its_size_is_not_stored(tmp_path):
    """An archive over 100 MB that only adds files is not imported. Its
    index was stored alone, and Apply then took it for an index-only mod
    of another build and refused every mod."""
    env = _game_with_meshes(tmp_path)
    pamt, paz = _build_nested_pamt([
        ("ui/hud/config.xml", env["xml_plain"]),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
        ("ui/hud/mine.xml", b"X" * 64)])
    root = tmp_path / "Big"
    (root / "0008").mkdir(parents=True)
    size = 101 * 1024 * 1024
    with open(root / "0008" / "0.paz", "wb") as f:
        f.write(paz)
        f.truncate(size)
    (root / "0008" / "0.pamt").write_bytes(_with_paz_table(pamt, [(0x77, size)]))

    res, rows, mods = _import_folder(env, root)

    assert res.error and "left out 0008/0.paz" in res.error
    assert rows == [] and mods == 0
    assert not list(tmp_path.rglob("sources/*"))


def test_index_only_mod_equal_to_the_games_index_says_it_changes_nothing(tmp_path):
    env = _game_with_meshes(tmp_path)
    root = tmp_path / "Noop"
    root.mkdir()
    (root / "0.pamt").write_bytes((env["game"] / "0008" / "0.pamt").read_bytes())

    res, rows, mods = _import_folder(env, root)

    assert res.error and "changes nothing" in res.error
    assert rows == [] and mods == 0


# ── 5. an index-only mod and a repack of the same folder ─────────────


@pytest.mark.parametrize("repack_first", [True, False])
def test_index_only_mod_and_repack_of_the_same_folder_both_install(
        tmp_path, repack_first):
    """The repack's archive is read with its own index, whichever order
    the two are applied in. It used to be read with the index-only mod's
    index when that came last, and the Apply was refused."""
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    a_pamt, a_paz = _build_nested_pamt([
        ("ui/hud/config.xml", _NEW_CFG),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
    ])
    repack = ("RepackA", [("0008/0.paz", b"FULL" + a_paz, 0),
                          ("0008/0.pamt", b"FULL" + a_pamt, 0)])
    index = ("IndexB", [("0008/0.pamt", b"FULL" + _redirect(
        van_pamt, "character/a.pac", "character/b.pac"), 0)])
    for name, rows in ([repack, index] if repack_first else [index, repack]):
        _add_mod(env, name, rows)

    ok, errors, _ = _run_apply(env)

    assert ok, errors
    served = _served(env)
    assert "ui/hud/config.xml" in served
    assert served.get("character/a.pac") == _MESH_B


# ── 4, 6. bsdiff patches whose source can't be the file ──────────────


def test_bsdiff_named_for_a_file_missing_on_disk_is_not_put_elsewhere(tmp_path):
    src35 = _rand(5000, 11)
    env = _bsdiff_env(tmp_path, {"0035/0.paz": src35, "0010/0.paz": _rand(5000, 12)})
    (env["game"] / "0035" / "0.paz").unlink()  # in the snapshot, not on disk
    patch = tmp_path / "0035_0.paz.bsdiff"
    patch.write_bytes(bsdiff4.diff(src35, src35[:2000] + b"MOD" * 10 + src35[2000:]))

    res, rows = _import_patch(env, patch)

    assert res.error and "0035/0.paz" in res.error and "missing" in res.error
    assert rows == []


def test_bsdiff_of_an_index_that_gives_an_unreadable_index_is_refused(tmp_path):
    """bsdiff4 can't tell a wrong source. For an index CDUMM can: a patch
    made from other bytes of the same length gives an index that doesn't
    parse, and is refused instead of stored."""
    current, _ = _build_nested_pamt([
        ("ui/a.xml", b"<a/>"), ("ui/b.xml", b"<b/>"), ("ui/c.xml", b"<c/>")])
    other = _rand(len(current), 21)
    env = _bsdiff_env(tmp_path, {"0010/0.pamt": current})
    patch = tmp_path / "0010_0.pamt.bsdiff"
    patch.write_bytes(bsdiff4.diff(other, _rand(len(current), 22)))

    res, rows = _import_patch(env, patch)

    assert res.error and "can't be read" in res.error, res.error
    assert rows == []


def test_apply_delta_short_source_is_a_source_mismatch_not_corruption():
    old = _rand(5000, 20)
    delta = bsdiff4.diff(old, old[:4000] + b"Z" * 30 + old[4000:])
    with pytest.raises(DeltaSourceMismatch):
        apply_delta(old[:3000], delta)


# ── 9. the configured CDMods folder ──────────────────────────────────


def test_game_index_path_reads_the_configured_cdmods_backup(tmp_path):
    from cdumm.engine.import_handler import _game_index_path
    from cdumm.storage.config import Config

    env = _game_with_meshes(tmp_path)
    elsewhere = tmp_path / "MyCDMods"
    (elsewhere / "vanilla" / "0008").mkdir(parents=True)
    backup = elsewhere / "vanilla" / "0008" / "0.pamt"
    backup.write_bytes(b"backup")
    db = Database(env["db_path"])
    db.initialize()
    try:
        Config(db).set("cdmods_path", str(elsewhere))
        assert _game_index_path(env["game"], "0008", db) == backup
    finally:
        db.close()
