"""Whole-archive repacks and index-only mods made for another game build,
and index-only mods in general.

A modified vanilla archive carries the game's files as they were when its
author built it. Against a newer game every file the game has updated
since differs, and used to be imported or served as the mod's own change
(the game update reverted). An index-only mod (a lone ``0.pamt``) used to
install nothing on the runtime route and say nothing.

Every test builds its own tiny game with CDUMM's archive layout; no game
install is read.
"""
from __future__ import annotations

import struct
from pathlib import Path

from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import runtime_apply as ra
from cdumm.engine.import_handler import import_from_folder
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.engine.stale_archive import (
    index_build_reasons,
    pamt_paz_table,
    papgt_build_reasons,
)
from cdumm.storage.database import Database

from .test_runtime_apply import (
    _build_nested_pamt,
    _make_signed_game,
    _run_apply,
    _snapshot_tree,
)

# ── builders ─────────────────────────────────────────────────────────


def _with_paz_table(pamt: bytes, table: list[tuple[int, int]]) -> bytes:
    """``pamt`` with its per-archive ``(checksum, size)`` table replaced."""
    old = pamt_paz_table(pamt)
    old_end = 16 + (len(old) * 12 - 4 if old else 0)
    slots = bytearray()
    for i, (crc, size) in enumerate(table):
        if i:
            slots += struct.pack("<I", i)
        slots += struct.pack("<II", crc, size)
    return pamt[:4] + struct.pack("<I", len(table)) + pamt[8:16] + bytes(slots) + pamt[old_end:]


def _entries(pamt: bytes) -> list:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "0.pamt"
        p.write_bytes(pamt)
        return parse_pamt(str(p), full_paths=True)


def _patch_record(pamt: bytes, path: str, **fields: int) -> bytes:
    """``pamt`` with ``path``'s record fields replaced. Records are the
    last 20 bytes each in this layout."""
    entries = _entries(pamt)
    i = [e.path for e in entries].index(path)
    e = entries[i]
    vals = {"offset": e.offset, "comp_size": e.comp_size,
            "orig_size": e.orig_size, "flags": e.flags, **fields}
    out = bytearray(pamt)
    struct.pack_into("<IIII", out, len(pamt) - (len(entries) - i) * 20 + 4,
                     vals["offset"], vals["comp_size"], vals["orig_size"],
                     vals["flags"])
    return bytes(out)


def _redirect(pamt: bytes, src: str, dst: str) -> bytes:
    """``pamt`` with ``src``'s record pointing at ``dst``'s bytes (an
    index-only mod)."""
    d = next(e for e in _entries(pamt) if e.path == dst)
    return _patch_record(pamt, src, offset=d.offset, comp_size=d.comp_size,
                         orig_size=d.orig_size, flags=d.flags)


def _papgt(hashes: dict[str, int]) -> bytes:
    """A signed PAPGT, as the game has it, listing ``hashes`` (folder -> index checksum)."""
    names = list(hashes)
    table = b"".join(n.encode() + b"\0" for n in names)
    entries = b"".join(
        struct.pack("<3I", 0x7FFF00, i * 5, hashes[n]) for i, n in enumerate(names))
    return (struct.pack("<I", 0x02271681) + entries
            + struct.pack("<I", len(table)) + table + bytes(64))


def _add_mod(env: dict, name: str, rows: list[tuple[str, bytes, int]]) -> int:
    """Add an enabled mod with ``(file_path, stored delta bytes, is_new)``."""
    db = Database(env["db_path"])
    db.initialize()
    mid = int(db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) VALUES (?, 'paz', 1, 1)",
        (name,)).lastrowid)
    for fp, data, is_new in rows:
        dp = env["deltas"] / f"{name}_{fp.replace('/', '_')}.delta"
        dp.write_bytes(data)
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
            "VALUES (?, ?, ?, ?)", (mid, fp, str(dp), is_new))
    db.connection.commit()
    db.close()
    return mid


def _import_folder(env: dict, folder: Path):
    db = Database(env["db_path"])
    db.initialize()
    try:
        res = import_from_folder(folder, env["game"], db, SnapshotManager(db),
                                 env["deltas"])
        rows = db.connection.execute(
            "SELECT file_path FROM mod_deltas").fetchall()
        mods = db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0]
    finally:
        db.close()
    return res, [r[0] for r in rows], mods


_MESH_A = b"MESH_A_" * 40
_MESH_B = b"MESH_B_" * 40
_UPDATED = b"<added>by a game update</added>"


def _game_with_meshes(tmp_path: Path, *, extra=()) -> dict:
    return _make_signed_game(
        tmp_path, install_binaries=True,
        extra_entries=[("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
                       *extra])


# ── stale_archive's checks ───────────────────────────────────────────


def test_index_build_reasons_reads_the_archive_table_and_file_list():
    pamt, _ = _build_nested_pamt([("ui/a.xml", b"<a/>")])
    van = _with_paz_table(pamt, [(0x11, 100), (0x22, 200)])
    same = _with_paz_table(pamt, [(0x99, 150), (0x22, 200)])
    other = _with_paz_table(pamt, [(0x99, 150), (0x23, 200)])
    short = _with_paz_table(pamt, [(0x99, 150)])

    # The shipped archive's slot is the mod's own; the other must match.
    assert index_build_reasons("0008", same, van, shipped_paz={0}) == []
    assert "0008/1.paz" in index_build_reasons("0008", other, van, shipped_paz={0})[0]
    # Shipping that archive too makes its slot the mod's.
    assert index_build_reasons("0008", other, van, shipped_paz={0, 1}) == []
    # An index from before the game added an archive.
    assert "lists 1 archive" in index_build_reasons("0008", short, van, shipped_paz={0})[0]
    # An index-only mod ships no archive: every slot must match.
    assert index_build_reasons("0008", van, van, shipped_paz=()) == []
    assert index_build_reasons("0008", same, van, shipped_paz=())
    # Files the game has that the index lacks: added by a later update.
    reasons = index_build_reasons(
        "0008", same, van, shipped_paz={0},
        mod_paths=["ui/a.xml"], vanilla_paths=["ui/a.xml", "ui/new.xml"])
    assert len(reasons) == 1 and "ui/new.xml" in reasons[0]
    # A mod adding files is fine.
    assert index_build_reasons(
        "0008", same, van, shipped_paz={0},
        mod_paths=["ui/a.xml", "ui/mine.xml"], vanilla_paths=["ui/a.xml"]) == []


def test_papgt_build_reasons_tolerates_one_other_folder(tmp_path):
    game = {"0000": 1, "0001": 2, "0002": 3, "0010": 4, "0036": 5}
    g = tmp_path / "game.papgt"
    g.write_bytes(_papgt(game))
    m = tmp_path / "mod.papgt"

    m.write_bytes(_papgt({**game, "0010": 99}))           # the folder it ships
    assert papgt_build_reasons(m, g, {"0010"}) == []
    m.write_bytes(_papgt({**game, "0001": 98}))           # one other modded folder
    assert papgt_build_reasons(m, g, {"0010"}) == []
    m.write_bytes(_papgt({**game, "0036": 97, "0001": 98}))  # 0036+ don't count
    assert papgt_build_reasons(m, g, {"0010"}) == []
    m.write_bytes(_papgt({**game, "0001": 98, "0002": 97}))  # another build
    reasons = papgt_build_reasons(m, g, {"0010"})
    assert reasons and "0001, 0002" in reasons[0]


# ── runtime route: modified vanilla archive ─────────────────────────


def test_runtime_leaves_out_a_repack_whose_index_lacks_files_the_game_added(tmp_path):
    """The mod's copy of 0008 predates a file the game has now: its other
    differences may be old copies of updated files. Left out by name, and
    nothing of it is served (it used to serve every differing entry)."""
    env = _game_with_meshes(tmp_path, extra=[("ui/hud/added.xml", _UPDATED)])
    before = _snapshot_tree(env["game"])
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed></config>"),
        ("character/a.pac", b"OLD_COPY_OF_A" * 10),
        ("character/b.pac", _MESH_B),
    ])
    _add_mod(env, "OldRepack", [("0008/0.paz", b"FULL" + mod_paz, 0),
                                ("0008/0.pamt", b"FULL" + mod_pamt, 0)])

    ok, errors, warnings = _run_apply(env)

    assert ok, errors
    (msg,) = warnings
    assert "0008/0.paz" in msg
    assert "another game version" in msg
    assert "ui/hud/added.xml" in msg
    assert "OldRepack" in msg
    assert not ra.files_dir(env["game"]).exists() or not any(
        ra.files_dir(env["game"]).rglob("*.*"))
    after = _snapshot_tree(env["game"])
    assert {k: after.get(k) for k in before} == before


def test_runtime_leaves_out_a_repack_whose_index_records_another_build_of_an_archive_it_lacks(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    van_paz = (env["game"] / "0008" / "0.paz").read_bytes()
    (env["game"] / "0008" / "0.pamt").write_bytes(
        _with_paz_table(van_pamt, [(0x1111, len(van_paz)), (0xAAAA, 4096)]))
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed></config>"),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
    ])

    # Made against the player's 0008/1.paz: served.
    current = _with_paz_table(mod_pamt, [(0x2222, len(mod_paz)), (0xAAAA, 4096)])
    _add_mod(env, "Current", [("0008/0.paz", b"FULL" + mod_paz, 0),
                              ("0008/0.pamt", b"FULL" + current, 0)])
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = ra.files_dir(env["game"]) / "ui" / "hud" / "config.xml"
    assert served.read_bytes() == b"<config><speed>200</speed></config>"

    # Made against another build's 0008/1.paz: left out, by name.
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 0")
    db.connection.commit()
    db.close()
    stale = _with_paz_table(mod_pamt, [(0x2222, len(mod_paz)), (0xBBBB, 4000)])
    _add_mod(env, "Stale", [("0008/0.paz", b"FULL" + mod_paz, 0),
                            ("0008/0.pamt", b"FULL" + stale, 0)])
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    (msg,) = warnings
    assert "'Stale'" in msg
    assert "other versions of 0008/1.paz" in msg
    assert not served.exists()


# ── runtime route: index-only mods ───────────────────────────────────


def test_runtime_serves_an_index_only_mod_that_points_a_file_at_other_game_data(tmp_path):
    """A lone modified 0008/0.pamt pointing a.pac at b.pac's bytes used to
    install nothing without a word. Now a.pac is served with b's content;
    nothing else is, and no game file changes."""
    env = _game_with_meshes(tmp_path)
    before = _snapshot_tree(env["game"])
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    mod_pamt = _redirect(van_pamt, "character/a.pac", "character/b.pac")
    _add_mod(env, "IndexOnly", [("0008/0.pamt", b"FULL" + mod_pamt, 0)])

    ok, errors, _ = _run_apply(env)

    assert ok, errors
    files = ra.files_dir(env["game"])
    assert (files / "character" / "a.pac").read_bytes() == _MESH_B
    assert sorted(p.relative_to(files).as_posix()
                  for p in files.rglob("*") if p.is_file()) == ["character/a.pac"]
    assert _snapshot_tree(env["game"]) == before


def test_runtime_skips_an_index_only_mod_made_for_another_build(tmp_path):
    """Its records point where another build kept the data: serving them
    would serve the wrong bytes. It is skipped by name, and the other mods
    still install."""
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    mod_pamt = _redirect(van_pamt, "character/a.pac", "character/b.pac")
    mod_pamt = _with_paz_table(mod_pamt, [(0xDEAD, 12345)])
    _add_mod(env, "OldIndex", [("0008/0.pamt", b"FULL" + mod_pamt, 0)])
    own_pamt, own_paz = _build_nested_pamt([("ui/font/b.ttf", b"G" * 40)])
    _add_mod(env, "Healthy", [("0036/0.pamt", own_pamt, 1),
                              ("0036/0.paz", own_paz, 1)])

    ok, errors, warnings = _run_apply(env)

    assert ok, errors
    text = "\n".join(warnings)
    assert "'OldIndex' was skipped for 0008/0.pamt" in text
    assert "another game version" in text
    files = ra.files_dir(env["game"])
    assert sorted(p.relative_to(files).as_posix()
                  for p in files.rglob("*") if p.is_file()) == ["ui/font/b.ttf"]


def test_runtime_skips_an_index_for_a_folder_the_game_lacks(tmp_path):
    env = _game_with_meshes(tmp_path)
    pamt, _ = _build_nested_pamt([("character/c.pac", b"C")])
    _add_mod(env, "LonePamt", [("0041/0.pamt", pamt, 1)])

    ok, errors, warnings = _run_apply(env)

    assert ok, errors
    text = "\n".join(warnings)
    assert "'LonePamt' was skipped for 0041/0.pamt" in text
    assert "folder your game doesn't have" in text


def test_runtime_skips_an_index_only_mod_pointing_past_the_archive(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    out = _patch_record(van_pamt, "character/a.pac", offset=10_000_000)
    _add_mod(env, "BadIndex", [("0008/0.pamt", b"FULL" + out, 0)])

    ok, errors, warnings = _run_apply(env)

    assert ok, errors
    assert "past the end of 0008/0.paz" in "\n".join(warnings)
    files = ra.files_dir(env["game"])
    assert not files.exists() or not any(
        p.is_file() for p in files.rglob("*"))


# ── import ───────────────────────────────────────────────────────────


def test_import_refuses_a_repack_made_before_a_game_update(tmp_path):
    env = _game_with_meshes(tmp_path, extra=[("ui/hud/added.xml", _UPDATED)])
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed></config>"),
        ("character/a.pac", b"OLD_COPY_OF_A" * 10),
        ("character/b.pac", _MESH_B),
    ])
    folder = tmp_path / "Proper Camera" / "0008"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(mod_paz)
    (folder / "0.pamt").write_bytes(mod_pamt)

    res, rows, mods = _import_folder(env, tmp_path / "Proper Camera")

    assert res.error and "0008/0.paz" in res.error
    assert "another game version" in res.error and "added.xml" in res.error
    assert rows == [] and mods == 0


def test_import_refuses_a_repack_whose_papgt_is_from_another_build(tmp_path):
    env = _game_with_meshes(tmp_path)
    (env["game"] / "meta" / "0.papgt").write_bytes(
        _papgt({"0000": 1, "0008": 2, "0009": 3, "0012": 4}))
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed></config>"),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
    ])
    root = tmp_path / "Repack"
    (root / "0008").mkdir(parents=True)
    (root / "meta").mkdir()
    (root / "0008" / "0.paz").write_bytes(mod_paz)
    (root / "0008" / "0.pamt").write_bytes(mod_pamt)
    (root / "meta" / "0.papgt").write_bytes(
        _papgt({"0000": 7, "0008": 8, "0009": 9, "0012": 4}))

    res, rows, mods = _import_folder(env, root)

    assert res.error and "meta/0.papgt" in res.error and "0000, 0009" in res.error
    assert rows == [] and mods == 0


def test_import_of_a_rebuilt_archive_says_its_changes_may_be_stale(tmp_path):
    """Same build, but the archive was rebuilt (a later file moved): the
    changed file is imported and the user is told it may be an old copy."""
    env = _game_with_meshes(tmp_path)
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>200</speed><x>longer</x></config>"),
        ("character/a.pac", _MESH_A), ("character/b.pac", _MESH_B),
    ])
    folder = tmp_path / "Rebuilt" / "0008"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(mod_paz)
    (folder / "0.pamt").write_bytes(mod_pamt)

    res, rows, _ = _import_folder(env, tmp_path / "Rebuilt")

    assert not res.error, res.error
    assert "0008/0.paz" in rows
    assert "sit at other places" in (res.info or "")
    assert "config.xml" in res.info


def test_import_finds_the_folder_of_an_unnumbered_index_only_mod(tmp_path):
    """Character Creator 6.3+ style: a lone 0.pamt in a named folder. Its
    archive table names the game folder it is for."""
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    root = tmp_path / "Character Creator"
    root.mkdir()
    (root / "0.pamt").write_bytes(
        _redirect(van_pamt, "character/a.pac", "character/b.pac"))

    res, rows, _ = _import_folder(env, root)

    assert not res.error, res.error
    assert set(rows) == {"0008/0.pamt"}

    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    ok, errors, _ = _run_apply(env)
    assert ok, errors
    assert (ra.files_dir(env["game"]) / "character" / "a.pac").read_bytes() == _MESH_B


def test_import_refuses_an_index_only_mod_that_matches_no_game_folder(tmp_path):
    env = _game_with_meshes(tmp_path)
    van_pamt = (env["game"] / "0008" / "0.pamt").read_bytes()
    root = tmp_path / "Old Creator"
    root.mkdir()
    (root / "0.pamt").write_bytes(_with_paz_table(van_pamt, [(0xBEEF, 1)]))

    res, rows, mods = _import_folder(env, root)

    assert res.error and "only an archive index" in res.error
    assert "doesn't match any game folder" in res.error
    assert rows == [] and mods == 0


def test_import_refuses_an_index_for_a_new_folder_without_its_archive(tmp_path):
    env = _game_with_meshes(tmp_path)
    pamt, _ = _build_nested_pamt([("character/c.pac", b"C")])
    folder = tmp_path / "Lone" / "0041"
    folder.mkdir(parents=True)
    (folder / "0.pamt").write_bytes(pamt)

    res, rows, mods = _import_folder(env, tmp_path / "Lone")

    assert res.error and "0041" in res.error and "without the archive" in res.error
    assert rows == [] and mods == 0
