"""bsdiff patches are checked against the file they patch.

bsdiff4 never checks its source: given a too-short or wrong file it
"patches" it without an error. Importing a bare .bsdiff also read the
output size from the wrong header field and never matched the target its
file name encodes, so it applied the patch to whichever small game file
came first (measured on 8502394f: a patch made from 0010/0.paz, named
0010_0.paz.bsdiff or not, was imported as a change to 0008/0.paz).
"""
from __future__ import annotations

import random
import struct
from pathlib import Path

import bsdiff4
import pytest

from cdumm.engine.delta_engine import apply_delta, bsdiff_min_source_size
from cdumm.engine.import_handler import import_from_bsdiff
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.storage.database import Database

from .test_runtime_apply import _make_signed_game


def _rand(n: int, seed: int) -> bytes:
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def test_bsdiff_min_source_size_and_apply_refuses_a_short_source():
    old = _rand(5000, 1)
    new = old[:1000] + b"MODDED" * 10 + old[1000:4000]
    delta = bsdiff4.diff(old, new)
    need = bsdiff_min_source_size(delta)
    assert 0 < need <= len(old)
    assert apply_delta(old, delta) == new
    # bsdiff4 itself "patches" a truncated source without an error.
    assert bsdiff4.patch(old[:2000], delta) != new
    with pytest.raises(ValueError, match="another version of the file"):
        apply_delta(old[:2000], delta)
    with pytest.raises(ValueError, match="malformed"):
        bsdiff_min_source_size(
            b"BSDIFF40" + struct.pack("<3q", 4, 0, 10) + b"junk")


def _bsdiff_env(tmp_path: Path, files: dict[str, bytes]) -> dict:
    env = _make_signed_game(tmp_path)
    db = Database(env["db_path"])
    db.initialize()
    for rel, data in files.items():
        p = env["game"] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        h, sz = hash_file(p)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size, created_at) "
            "VALUES (?, ?, ?, datetime('now'))", (rel, h, sz))
    db.connection.commit()
    db.close()
    return env


def _import_patch(env: dict, patch: Path):
    db = Database(env["db_path"])
    db.initialize()
    try:
        res = import_from_bsdiff(patch, env["game"], db, SnapshotManager(db),
                                 env["deltas"])
        rows = db.connection.execute(
            "SELECT file_path FROM mod_deltas").fetchall()
    finally:
        db.close()
    return res, [r[0] for r in rows]


def test_bsdiff_import_refuses_when_several_files_could_be_the_source(tmp_path):
    a, b = _rand(5000, 2), _rand(5000, 3)
    env = _bsdiff_env(tmp_path, {"0010/0.paz": a, "0011/0.paz": b})
    patch = tmp_path / "camera.bsdiff"
    patch.write_bytes(bsdiff4.diff(a, a[:3000] + b"CAM" * 20 + a[3000:]))

    res, rows = _import_patch(env, patch)

    assert res.error and "can't tell which game file" in res.error
    assert "0010/0.paz, 0011/0.paz" in res.error
    assert rows == []


def test_bsdiff_import_by_name_checks_the_source_is_long_enough(tmp_path):
    current = _rand(5000, 4)
    older = _rand(6000, 5)
    env = _bsdiff_env(tmp_path, {"0010/0.paz": current, "0011/0.paz": _rand(5000, 6)})

    stale = tmp_path / "0010_0.paz.bsdiff"
    stale.write_bytes(bsdiff4.diff(older, older[:5900] + b"X" * 50))
    res, rows = _import_patch(env, stale)
    assert res.error and "another version of that file" in res.error
    assert rows == []

    good = tmp_path / "0010_0.paz.bsdiff"
    modded = current[:2000] + b"GOOD" * 10 + current[2000:]
    good.write_bytes(bsdiff4.diff(current, modded))
    res, rows = _import_patch(env, good)
    assert not res.error, res.error
    assert rows and set(rows) == {"0010/0.paz"}


def test_bsdiff_import_finds_the_one_file_that_can_be_the_source(tmp_path):
    """No name, one game file long enough and near the output size: that
    file (it used to be a small file the size window let through)."""
    a = _rand(5000, 7)
    env = _bsdiff_env(tmp_path, {"0010/0.paz": a})
    patch = tmp_path / "camera.bsdiff"
    patch.write_bytes(bsdiff4.diff(a, a[:3000] + b"CAM" * 20 + a[3000:]))

    res, rows = _import_patch(env, patch)

    assert not res.error, res.error
    assert set(rows) == {"0010/0.paz"}
