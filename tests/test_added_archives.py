"""Mods that put an archive, or a leftover index, into a game folder.

A mod can add an archive to a game folder (``0008/1.paz`` beside a
``0008/0.pamt`` that lists it, as some localization mods do), ship a small
pack under a game folder's number, or leave an index beside loose files or
in a backup folder. None of these may stop the other mods or be taken for
an old copy of the game's files. Every test builds its own tiny game; no
game install is read.
"""
from __future__ import annotations

import shutil
import struct
import zipfile
from pathlib import Path

import pytest

from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine.added_archive import added_archive_index
from cdumm.engine.import_handler import _import_from_extracted, import_from_zip
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.engine.stale_archive import index_build_reasons, pamt_paz_table
from cdumm.storage.database import Database

from .test_runtime_apply import _build_nested_pamt, _run_apply
from .test_stale_repack_guard import (
    _MESH_A,
    _MESH_B,
    _add_mod,
    _entries,
    _game_with_meshes,
    _import_folder,
    _patch_record,
    _with_paz_table,
)
from .test_stale_repack_review import _enable_all, _rows, _served, _write_archive

_CFG = "ui/hud/config.xml"
_NEW = b"<config><speed>999</speed></config>" * 3
_OTHER = ("character/mymod/x.pac", b"X" * 64)


def _game_index(env, folder: str = "0008") -> bytes:
    return (env["game"] / folder / "0.pamt").read_bytes()


def _point_at_added(pamt: bytes, path: str, content: bytes) -> tuple[bytes, bytes]:
    """``pamt`` with one more archive, holding ``path`` with ``content``."""
    one, paz = _build_nested_pamt([(path, content)])
    e = _entries(one)[0]
    table = pamt_paz_table(pamt)
    out = _patch_record(pamt, path, offset=e.offset, comp_size=e.comp_size,
                        orig_size=e.orig_size, flags=e.flags | len(table))
    return _with_paz_table(out, [*table, (0x55, len(paz))]), paz


def _import_with_other_mod(env, tmp_path: Path, mod: Path):
    """Import ``mod``, then an unrelated pack, and apply both."""
    res, *_ = _import_folder(env, mod)
    _write_archive(tmp_path / "Other" / "0036", [_OTHER])
    other, *_ = _import_folder(env, tmp_path / "Other")
    assert not other.error, other.error
    _enable_all(env)
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    served = _served(env)
    assert served[_OTHER[0]] == _OTHER[1]
    return res, served, warnings


# ── an archive added to a game folder ────────────────────────────────


def test_archive_added_to_a_game_folder_is_served_beside_other_mods(tmp_path):
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Added" / "0008"
    folder.mkdir(parents=True)
    pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(paz)

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Added")

    assert not res.error, res.error
    assert served == {_CFG: _NEW, _OTHER[0]: _OTHER[1]}
    assert not any(fp.startswith("0008/") for fp, _new in _rows(env))


def test_archive_added_beside_the_mods_own_pack_installs_both(tmp_path):
    """The added archive's index lists a game file in another archive (health
    issue C1). Fixing that must not drop the healthy index of the mod's own
    pack: Apply refused every mod for the archive left without one."""
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Added" / "0008"
    folder.mkdir(parents=True)
    pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(paz)
    own = ("character/mine/y.pac", b"Y" * 64)
    _write_archive(tmp_path / "Added" / "0036", [own])

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Added")

    assert not res.error, res.error
    assert served == dict([(_CFG, _NEW), own, _OTHER])


@pytest.mark.parametrize("shape", ["alone", "beside-added", "unnumbered"])
def test_new_archive_without_its_index_is_refused_by_name(tmp_path, shape):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Half"
    archive = "Files/0.paz" if shape == "unnumbered" else "0036/0.paz"
    folder = (mod / archive).parent
    _write_archive(folder, [("character/mine/y.pac", b"Y" * 64)])
    (folder / "0.pamt").unlink()
    if shape == "beside-added":
        (mod / "0008").mkdir()
        pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
        (mod / "0008" / "0.pamt").write_bytes(pamt)
        (mod / "0008" / "1.paz").write_bytes(paz)

    res, served, _ = _import_with_other_mod(env, tmp_path, mod)

    assert archive in (res.error or "") and "0.pamt" in res.error
    assert served == dict([_OTHER])


@pytest.mark.parametrize("listed", [True, False])
def test_loose_file_beside_an_added_archive_is_named_as_left_out(tmp_path, listed):
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Added" / "0008"
    (folder / "character").mkdir(parents=True)
    pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
    if not listed:  # nothing of the mod's archive can be installed either
        pamt = _with_paz_table(_game_index(env), pamt_paz_table(pamt))
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(paz)
    (folder / "character" / "a.pac").write_bytes(b"LOOSE" * 40)
    (folder / "readme.txt").write_text("hi")

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Added")

    said = res.info if listed else res.error
    assert "0008/character/a.pac" in (said or "") and "readme" not in said
    assert served == dict([(_CFG, _NEW), _OTHER] if listed else [_OTHER])


def test_two_mods_adding_the_same_archive_number_are_both_served(tmp_path):
    env = _game_with_meshes(tmp_path)
    for name, path, content in (("One", _CFG, _NEW),
                                ("Two", "character/a.pac", b"TWO" * 50)):
        folder = tmp_path / name / "0008"
        folder.mkdir(parents=True)
        pamt, paz = _point_at_added(_game_index(env), path, content)
        (folder / "0.pamt").write_bytes(pamt)
        (folder / "1.paz").write_bytes(paz)
        res, _, _ = _import_folder(env, tmp_path / name)
        assert not res.error, res.error
    _enable_all(env)

    ok, errors, _ = _run_apply(env)

    assert ok, errors
    assert _served(env) == {_CFG: _NEW, "character/a.pac": b"TWO" * 50}


def test_repack_that_also_adds_an_archive_installs_both(tmp_path):
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Both" / "0008"
    _write_archive(folder, [(_CFG, b"<config/>"), ("character/a.pac", b"NEW_A" * 60),
                            ("character/b.pac", _MESH_B)])
    pamt, added = _point_at_added(
        (folder / "0.pamt").read_bytes(), _CFG, _NEW)
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(added)

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Both")

    assert not res.error, res.error
    assert served[_CFG] == _NEW
    assert served["character/a.pac"] == b"NEW_A" * 60


@pytest.mark.parametrize("broken", ["cut", "index", "unlisted"])
def test_added_archive_that_cant_be_read_is_refused_at_import(tmp_path, broken):
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Added" / "0008"
    folder.mkdir(parents=True)
    pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
    if broken == "cut":
        paz = paz[:-5]
    elif broken == "index":
        pamt = pamt[:-30]
    else:
        pamt = _with_paz_table(_game_index(env), pamt_paz_table(pamt))
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(paz)

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Added")

    assert "0008/1.paz" in (res.error or "")
    assert list(served) == [_OTHER[0]]


def test_whole_archive_change_with_an_added_archive_is_refused_at_import(tmp_path):
    """The repack's own change (a new file) needs the archive stored whole,
    with an index that also lists the added archive: Apply would refuse
    every mod for it."""
    env = _game_with_meshes(tmp_path)
    folder = tmp_path / "Both" / "0008"
    _write_archive(folder, [
        (_CFG, env["xml_plain"]), ("character/a.pac", _MESH_A),
        ("character/b.pac", _MESH_B), ("character/new.pac", b"N" * 80)])
    pamt, added = _point_at_added(
        (folder / "0.pamt").read_bytes(), "character/a.pac", b"A2" * 70)
    (folder / "0.pamt").write_bytes(pamt)
    (folder / "1.paz").write_bytes(added)

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Both")

    assert "0008/0.paz" in (res.error or "")
    assert list(served) == [_OTHER[0]]


def test_added_archive_stored_by_an_older_version_is_skipped_by_name(tmp_path):
    env = _game_with_meshes(tmp_path)
    _add_mod(env, "Old Import", [("0008/1.paz", b"added", 1)])
    pamt, paz = _build_nested_pamt([_OTHER])
    _add_mod(env, "Other", [("0036/0.paz", paz, 1), ("0036/0.pamt", pamt, 1)])

    ok, errors, warnings = _run_apply(env)

    assert ok, errors
    assert _served(env) == dict([_OTHER])
    assert any("'Old Import' was skipped for 0008/1.paz" in w for w in warnings)


def _compact_index() -> bytes:
    """An index in the game's own layout (2.04+): name trees with varint
    parents and an extension table. ``a`` and ``c`` are in archive 1."""
    folders = b"".join(b"\0" + bytes([len(n)]) + n for n in (b"one/", b"two/"))
    names = b"".join(b"\0\1" + n for n in (b"a", b"b", b"c"))
    two = 6  # offset of "two/" in the folder section
    out = struct.pack("<IIII", 0, 2, 0, 0)
    out += struct.pack("<IIIII", 0x11, 100, 1, 0x22, 200)
    out += struct.pack("<I", len(folders)) + folders
    out += struct.pack("<I", len(names)) + names
    out += struct.pack("<I", 2)
    out += struct.pack("<4I", 7, 0, 0, 2) + struct.pack("<4I", 8, two, 2, 1)
    out += struct.pack("<I", 3)
    ext = 1 << 24
    out += struct.pack("<5I", 0, 16, 5, 9, ext | (2 << 16) | 1)
    out += struct.pack("<5I", 3, 32, 6, 6, 0)
    out += struct.pack("<5I", 6, 48, 7, 7, ext | 1)
    table = b".xml\0.pac\0"
    return out + struct.pack("<I", len(table)) + table


def test_added_archive_index_keeps_only_its_files_in_the_games_layout(tmp_path):
    src = _compact_index()
    (tmp_path / "0.pamt").write_bytes(src)
    assert [e.path for e in parse_pamt(str(tmp_path / "0.pamt"), full_paths=True)] == [
        "one/a.pac", "one/b.xml", "two/c.pac"]

    out = added_archive_index(src, 1, 200)

    assert pamt_paz_table(out) == [(0x22, 200)]
    (tmp_path / "0.pamt").write_bytes(out)
    got = parse_pamt(str(tmp_path / "0.pamt"), full_paths=True)
    assert [(e.path, e.paz_index, e.offset, e.comp_size, e.orig_size,
             e.compression_type) for e in got] == [
        ("one/a.pac", 0, 16, 5, 9, 2), ("two/c.pac", 0, 48, 7, 7, 0)]
    assert added_archive_index(src, 2, 0) is None


# ── a pack beside loose files or documents ───────────────────────────


def _import_as(env, tmp_path: Path, mod: Path, route: str):
    """Import the folder ``mod`` as it is, zipped, or as an unpacked 7z/rar."""
    if route == "folder":
        return _import_folder(env, mod)[0]
    db = Database(env["db_path"])
    db.initialize()
    try:
        args = (env["game"], db, SnapshotManager(db), env["deltas"])
        if route == "extracted":
            return _import_from_extracted(mod, *args, mod.name)
        archive = tmp_path / f"{mod.name}.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for f in sorted(mod.rglob("*")):
                if f.is_file():
                    z.write(f, f"{mod.name}/{f.relative_to(mod).as_posix()}")
        return import_from_zip(archive, *args)
    finally:
        db.close()


def _served_after_apply(env) -> dict[str, bytes]:
    _enable_all(env)
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    return _served(env)


@pytest.mark.parametrize("route", ["folder", "zip", "extracted"])
@pytest.mark.parametrize(("beside", "named"), [
    ({"0012/readme.txt": b"hi"}, None),
    ({"0012/preview.png": b"png"}, None),
    ({"0012/character/texture/hero_albedo.dds": b"DDS "},
     "0012/character/texture/hero_albedo.dds"),
    ({"0008/ui/hud/config.xml": _NEW, "0012/readme.txt": b"hi"},
     "0008/ui/hud/config.xml"),
], ids=["readme", "picture", "texture", "loose-and-readme"])
@pytest.mark.parametrize("root", ["", "files/"])
def test_own_pack_installs_whatever_lies_in_other_numbered_folders(
        tmp_path, root, beside, named, route):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Pack"
    own = ("character/mine/y.pac", b"Y" * 64)
    _write_archive(mod / f"{root}0036", [own])
    for rel, content in beside.items():
        (mod / root / rel).parent.mkdir(parents=True, exist_ok=True)
        (mod / root / rel).write_bytes(content)

    res = _import_as(env, tmp_path, mod, route)

    assert not res.error, res.error
    assert _served_after_apply(env) == dict([own])
    if named is None:
        assert not res.info
    else:
        assert f"left out {named}:" in res.info


@pytest.mark.parametrize("route", ["folder", "zip", "extracted"])
@pytest.mark.parametrize("shape", ["repack", "added"])
def test_documents_do_not_make_an_archive_mod_a_loose_file_mod(
        tmp_path, shape, route):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Mod"
    if shape == "repack":
        _write_archive(mod / "0008", [
            (_CFG, _NEW), ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B)])
    else:
        (mod / "0008").mkdir(parents=True)
        pamt, paz = _point_at_added(_game_index(env), _CFG, _NEW)
        (mod / "0008" / "0.pamt").write_bytes(pamt)
        (mod / "0008" / "1.paz").write_bytes(paz)
    (mod / "0012" / "docs").mkdir(parents=True)
    (mod / "0012" / "readme.txt").write_text("hi")
    (mod / "0012" / "docs" / "preview.png").write_bytes(b"png")

    res = _import_as(env, tmp_path, mod, route)

    assert not res.error, res.error
    assert _served_after_apply(env) == {_CFG: _NEW}


def test_a_picture_in_a_folder_the_game_has_is_a_game_file(tmp_path):
    """The game has .png and .txt files, so the extension alone doesn't
    tell: this mod is one loose file, with the game's index left beside it."""
    from cdumm.engine.crimson_browser_handler import _only_for_readers

    game = _game_with_meshes(tmp_path)["game"]
    assert _only_for_readers(game, "0008", ["readme.txt", "docs/a.png"])
    assert not _only_for_readers(game, "0008", ["readme.txt", "ui/hud/a.png"])
    assert not _only_for_readers(game, "0008", ["readme.txt", "ui/hud/config.xml"])


# ── a leftover index ─────────────────────────────────────────────────


@pytest.mark.parametrize("own", [True, False], ids=["games-own", "other-build"])
def test_loose_files_beside_a_leftover_index_import_as_loose_files(tmp_path, own):
    env = _game_with_meshes(tmp_path)
    loose = tmp_path / "Loose" / "0008" / "ui" / "hud"
    loose.mkdir(parents=True)
    (loose / "config.xml").write_bytes(_NEW)
    index = _game_index(env)
    (tmp_path / "Loose" / "0008" / "0.pamt").write_bytes(
        index if own else _with_paz_table(index, [(5, 6)]))

    res, served, _ = _import_with_other_mod(env, tmp_path, tmp_path / "Loose")

    assert not res.error, res.error
    assert "0008/0.pamt" in (res.info or "")  # said to be left out
    # Only the mod's file: the index isn't packed as a file of its own.
    assert served == {_CFG: _NEW, _OTHER[0]: _OTHER[1]}


def test_leftover_index_of_another_folder_does_not_refuse_a_pack(tmp_path):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Pack"
    _write_archive(mod / "0036", [(_CFG, _NEW)])
    (mod / "0009").mkdir()
    (mod / "0009" / "0.pamt").write_bytes(
        _with_paz_table(_game_index(env, "0009"), [(7, 8)]))

    res, served, _ = _import_with_other_mod(env, tmp_path, mod)

    assert not res.error, res.error
    assert "0009/0.pamt" in (res.info or "")
    assert served[_CFG] == _NEW


@pytest.mark.parametrize("backup", ["Backup", "zz_original"])
def test_index_beside_the_archive_wins_over_a_backup(tmp_path, backup):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Repack"
    _write_archive(mod / "0008", [(_CFG, _NEW), ("character/a.pac", _MESH_A),
                                  ("character/b.pac", _MESH_B)])
    (mod / backup / "0008").mkdir(parents=True)
    (mod / backup / "0008" / "0.pamt").write_bytes(
        _with_paz_table(_game_index(env), [(7, 8)]))

    res, served, _ = _import_with_other_mod(env, tmp_path, mod)

    assert not res.error, res.error
    assert served[_CFG] == _NEW
    assert "config.xml" in res.info and "//" not in res.info


# ── a small pack under a game folder's number ────────────────────────


def test_small_pack_under_a_game_folder_number_installs(tmp_path):
    env = _game_with_meshes(tmp_path)
    mod = tmp_path / "Small"
    _write_archive(mod / "0008", [(_CFG, _NEW)])
    # Its meta/0.papgt is no reason either: a pack isn't a copy.
    (mod / "meta").mkdir()
    shutil.copy(env["game"] / "meta" / "0.papgt", mod / "meta" / "0.papgt")

    res, served, _ = _import_with_other_mod(env, tmp_path, mod)

    assert not res.error, res.error
    assert served[_CFG] == _NEW


def test_a_pack_needs_every_archive_its_index_names():
    """An index that lists few files but points into an archive the mod
    doesn't ship is checked like any other."""
    pamt, paz = _build_nested_pamt([("ui/a.xml", b"<a/>")])
    game = _with_paz_table(pamt, [(1, len(paz)), (2, 20)])
    files = [f"ui/{n}.xml" for n in "abcdef"]

    assert index_build_reasons("0008", pamt, game, shipped_paz={0},
                               mod_paths=files[:1], vanilla_paths=files) == []
    assert index_build_reasons("0008", _with_paz_table(pamt, [(1, 9), (3, 30)]),
                               game, shipped_paz={0},
                               mod_paths=files[:1], vanilla_paths=files)
    assert index_build_reasons("0008", pamt, game, shipped_paz={0},
                               mod_paths=files[:5], vanilla_paths=files)
