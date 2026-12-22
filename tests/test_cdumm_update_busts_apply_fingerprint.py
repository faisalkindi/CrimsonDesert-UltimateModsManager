"""A CDUMM update must change the Apply fingerprint.

An update can change what the same mods write: 3.17.31 taught Format 3
new 2.07 field names, so a mod whose changes were refused before now
writes them. The fingerprint hashed only the mods, so after the update
Apply said "Already up to date!" and wrote nothing (yannickcare, #564).
CDUMM's version is now part of the hash.
"""
from __future__ import annotations

from cdumm.engine.apply_engine import ApplyWorker
from cdumm.storage.database import Database


def _worker(tmp_path):
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority) "
        "VALUES (1, 'A', 'paz', 1, 1)")
    db.connection.commit()
    w = ApplyWorker.__new__(ApplyWorker)
    w._db = db
    return w, db


def test_a_new_cdumm_version_changes_the_fingerprint(tmp_path, monkeypatch):
    import cdumm
    w, db = _worker(tmp_path)
    try:
        monkeypatch.setattr(cdumm, "__version__", "3.17.31")
        old = w._compute_apply_fingerprint()
        monkeypatch.setattr(cdumm, "__version__", "3.17.32")
        assert w._compute_apply_fingerprint() != old
    finally:
        db.close()


def test_the_same_version_keeps_the_fingerprint(tmp_path):
    w, db = _worker(tmp_path)
    try:
        assert w._compute_apply_fingerprint() == w._compute_apply_fingerprint()
    finally:
        db.close()
