"""Removing a mod that is still applied must undo what it changed in the game.

ModManager.remove_mod deleted the mods row, and ON DELETE CASCADE took the
mod's mod_deltas rows with it, although its docstring said the rows stay
until the next Apply has reverted them. Apply reverts only the paths that
disabled mods' rows name, and Revert only the paths that some row names, so
nothing undid an applied mod's changes once it was removed. That happens when
a mod is unticked and uninstalled with no Apply in between, and when the
drag-and-drop update flow removes the old version.

Measured before this fix (master 1a5f9b39 with the applied-folder check of
the PR before this one) with the real ApplyWorker, RevertWorker and
remove_mod on a synthetic legacy install, for a mod X with a full-copy change on
0009/1.paz, a bsdiff change on 0008/1.paz, an in-place entry edit in 0011 and
a standalone folder 0036, removed either way:
- the next Apply left all four in-place files modified, kept 0036 as
  externally managed and listed it in meta/0.papgt, so the game still read
  X's entries;
- Revert left both .paz files modified and 0036 on disk, and the Apply after
  it listed 0036 again;
- with X the only mod, Apply errored "No mod changes to apply or revert."
  and Revert "No mod data found. Nothing to revert."

remove_mod now copies the footprint into pending_reverts in the same
transaction as its DELETE. The next Apply or Revert undoes it like a disabled
mod's rows and then deletes the rows it consumed.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sqlite3
import stat
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.archive.papgt_manager import encode_papgt_entry_flags

_LISTED = encode_papgt_entry_flags()  # how Apply lists a data folder
_VOICE_SLOT = encode_papgt_entry_flags(is_optional=1, lang_type=0x0100)  # 0x00010001

X, Y = 1, 2  # X is the mod that gets removed, Y a bystander

_A, _B, _C = "gamedata/a.pabgb", "gamedata/b.pabgb", "gamedata/c.pabgb"
_Q, _D, _PAD = "gamedata/q.pabgb", "gamedata/d.pabgb", "gamedata/pad.pabgb"
_RACE, _SHARED = "ui/race_a.bin", "ui/shared.bin"


def _table(n: int, seed: int) -> bytes:
    """Structured, zero-heavy bytes, so nothing takes them for ciphertext."""
    buf = bytearray(n)
    for i in range(0, n, 16):
        struct.pack_into("<I", buf, i, (i // 16 + seed) & 0xFFFFFFFF)
    return bytes(buf)


def _patched(base: bytes, off: int, data: bytes) -> bytes:
    out = bytearray(base)
    out[off:off + len(data)] = data
    return bytes(out)


_ENTRIES = {
    _A: _table(256, 11), _B: _table(256, 22), _C: _table(256, 33),
    _Q: _table(512, 44), _D: _table(300, 66), _PAD: _table(96, 88),
}
_V8_1 = _table(1024, 12)  # vanilla 0008/1.paz
_V9_1 = _table(1024, 55)  # vanilla 0009/1.paz
_X8_1 = _patched(_V8_1, 300, b"X-BSDIFF-EDIT-0008/1.paz-32bytes")  # 32 of 1024 B
_X9_1 = _patched(_V9_1, 500, b"X-FULL!!") + b"\xEE" * 64  # grows
_X_D = _patched(_ENTRIES[_D], 64, b"X-INPLACE-EDIT-D") + b"\xD1" * 64  # grows
_Y_C = _patched(_ENTRIES[_C], 64, b"BYSTANDER-Y-C!!!")

# What X changes in place. Its standalone folder 0036 is checked apart.
_X_FILES = ("0008/1.paz", "0009/1.paz", "0011/0.paz", "0011/0.pamt")


def _paz_pamt(files: dict[str, bytes]) -> tuple[bytes, bytes]:
    """Uncompressed PAZ + PAMT built by CDUMM's own overlay writer,
    which parse_pamt reads back."""
    from cdumm.archive.overlay_builder import build_overlay
    paz, pamt, _entries = build_overlay(
        [(data, {"entry_path": ep, "pamt_dir": "", "compression_type": 0})
         for ep, data in files.items()],
        game_dir=None)
    return paz, pamt


def _write_dir(d: Path, files: dict[str, bytes]) -> tuple[bytes, bytes]:
    paz, pamt = _paz_pamt(files)
    d.mkdir(parents=True, exist_ok=True)
    (d / "0.paz").write_bytes(paz)
    (d / "0.pamt").write_bytes(pamt)
    return paz, pamt


def _build_papgt(entries: list[tuple[str, int, int]]) -> bytes:
    """Legacy (pre-2.04) PAPGT from (dir_name, flags, pamt_hash), with the
    header hash set, so Apply and the post-apply check accept it."""
    from cdumm.archive.hashlittle import compute_papgt_hash
    names = bytearray()
    offsets = []
    for name, _flags, _h in entries:
        offsets.append(len(names))
        names += name.encode("ascii") + b"\x00"
    body = bytearray()
    for (_name, flags, h), off in zip(entries, offsets):
        body += struct.pack("<III", flags, off, h)
    body += struct.pack("<I", len(names)) + names
    out = bytearray(b"\x01\x02\x03\x04" + b"\x00" * 4 + bytes([len(entries), 0, 0, 0]))
    out += body
    struct.pack_into("<I", out, 4, compute_papgt_hash(bytes(out)))
    return bytes(out)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """Keep get_cdmods_root off any real pointer file, the version stamp off
    the real exe and temp files inside tmp_path; start from empty caches."""
    from cdumm.engine import cdmods_paths
    from cdumm.engine import import_handler as ih
    from cdumm.engine import json_patch_handler as jph
    monkeypatch.setattr(cdmods_paths, "_APP_DATA_DIR", tmp_path / "_appdata_isolate")
    monkeypatch.setattr("cdumm.engine.version_detector.detect_game_version",
                        lambda _game_dir: "testver")
    (tmp_path / "_tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "_tmp"))
    ih.clear_assigned_dirs()
    jph._pamt_index_cache.clear()
    yield
    ih.clear_assigned_dirs()
    jph._pamt_index_cache.clear()


class _Game:
    """A legacy-layout (pre-2.04) install: the game folder under
    steamapps/common (so Steam lookups stay inside tmp_path), its vanilla
    snapshot, CDMods and the database. There are no vanilla backups up
    front: the first Apply makes them, as on a real install."""

    def __init__(self, root: Path, *, voice_slot: bool = False) -> None:
        from cdumm.archive.hashlittle import compute_pamt_hash
        from cdumm.engine.snapshot_manager import hash_file
        from cdumm.storage.database import Database

        self.dir = root / "steamapps" / "common" / "game"
        self.cdmods = self.dir / "CDMods"
        self.vanilla_dir = self.cdmods / "vanilla"
        self.deltas = self.cdmods / "deltas"
        self.db_path = self.cdmods / "cdumm.db"
        (self.dir / "meta").mkdir(parents=True)
        self.vanilla_dir.mkdir(parents=True)

        e = _ENTRIES
        _write_dir(self.dir / "0008", {_A: e[_A], _B: e[_B]})
        (self.dir / "0008" / "1.paz").write_bytes(_V8_1)
        _write_dir(self.dir / "0009", {_Q: e[_Q]})
        (self.dir / "0009" / "1.paz").write_bytes(_V9_1)
        _write_dir(self.dir / "0010", {_C: e[_C]})
        _write_dir(self.dir / "0011", {_PAD: e[_PAD], _D: e[_D]})
        listed = [(n, _LISTED) for n in ("0008", "0009", "0010", "0011")]
        if voice_slot:  # a Steam voice pack, there at snapshot time
            _write_dir(self.dir / "0037", {"sound/voice_de.bnk": b"STEAM-VOICE-DE!!" * 8})
            listed.append(("0037", _VOICE_SLOT))
        (self.dir / "meta" / "0.papgt").write_bytes(_build_papgt(
            [(n, f, compute_pamt_hash((self.dir / n / "0.pamt").read_bytes()))
             for n, f in listed]))

        self.db = Database(self.db_path)
        self.db.initialize()
        rels = ["meta/0.papgt"] + [f"{n}/{p.name}" for n, _f in listed
                                   for p in sorted((self.dir / n).iterdir())]
        for rel in rels:
            h, size = hash_file(self.dir / rel)
            self.db.connection.execute(
                "INSERT INTO snapshots (file_path, file_hash, file_size) "
                "VALUES (?, ?, ?)", (rel, h, size))
        self.db.connection.commit()
        self.vanilla = {rel: (self.dir / rel).read_bytes() for rel in rels}

    # -- mods, written the way the importer writes them --------------------

    def sql(self, query: str, args=()) -> list[tuple]:
        rows = self.db.connection.execute(query, args).fetchall()
        self.db.connection.commit()
        return rows

    def add_x(self, *, inplace: bool = True) -> None:
        """X: a standalone folder 0036 and, with inplace, a full-copy change
        on 0009/1.paz, a bsdiff change on 0008/1.paz and an in-place edit of
        entry d in 0011 (it grows, so it is appended to 0011/0.paz and its
        0011/0.pamt record moves). force_inplace keeps that edit out of the
        overlay."""
        from cdumm.engine.delta_engine import generate_delta
        self.sql("INSERT INTO mods (id, name, mod_type, enabled, priority, force_inplace) "
                 "VALUES (?, 'Mod X', 'paz', 1, 2, 1)", (X,))
        if inplace:
            self._byte_rows(X, "0009/1.paz", _V9_1, _X9_1, b"FULL" + _X9_1)
            bsdiff = generate_delta(_V8_1, _X8_1)
            assert bsdiff[:8] == b"BSDIFF40", bsdiff[:8]
            self._byte_rows(X, "0008/1.paz", _V8_1, _X8_1, bsdiff)
            self._entry_row(X, "0011", _D, _X_D)
        self._new_dir(X, "0036", {_RACE: b"RACE-A-FROM-X!!!" * 16,
                                  _SHARED: b"SHARED-FROM-X!!!" * 16})

    def add_y(self) -> None:
        """Bystander Y: an entry edit in 0010, routed to the overlay."""
        self.sql("INSERT INTO mods (id, name, mod_type, enabled, priority) "
                 "VALUES (?, 'Bystander Y', 'paz', 1, 1)", (Y,))
        self._entry_row(Y, "0010", _C, _Y_C)

    def _byte_rows(self, mod_id, rel, vanilla, modified, delta) -> None:
        """The small-file rows: one per changed range with its vanilla hash,
        plus the file's vanilla size."""
        from cdumm.engine.delta_engine import get_changed_byte_ranges, save_delta
        dp = self.deltas / str(mod_id) / (rel.replace("/", "_") + ".bsdiff")
        save_delta(delta, dp)
        for s, e in get_changed_byte_ranges(vanilla, modified):
            self.db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, byte_start, "
                "byte_end, is_new, vanilla_hash) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (mod_id, rel, str(dp), s, e, hashlib.sha256(vanilla[s:e]).hexdigest()[:16]))
        self.db.connection.execute(
            "INSERT OR REPLACE INTO mod_vanilla_sizes (mod_id, file_path, vanilla_size) "
            "VALUES (?, ?, ?)", (mod_id, rel, len(vanilla)))
        self.db.connection.commit()

    def _entry_row(self, mod_id, dir_name, entry_path, content) -> None:
        """An entry delta with the importer's metadata, so Apply can write it
        in place as well as route it to the overlay."""
        from cdumm.archive.paz_parse import parse_pamt
        from cdumm.engine.delta_engine import save_entry_delta
        (e,) = [x for x in parse_pamt(str(self.dir / dir_name / "0.pamt"))
                if x.path == entry_path]
        meta = {
            "pamt_dir": dir_name, "entry_path": e.path, "paz_index": e.paz_index,
            "compression_type": e.compression_type, "flags": e.flags,
            "vanilla_offset": e.offset, "vanilla_comp_size": e.comp_size,
            "vanilla_orig_size": e.orig_size, "encrypted": e.encrypted,
        }
        dp = self.deltas / str(mod_id) / (e.path.replace("/", "_") + ".entr")
        save_entry_delta(content, meta, dp)
        self.sql("INSERT INTO mod_deltas (mod_id, file_path, delta_path, entry_path, "
                 "byte_start, byte_end) VALUES (?, ?, ?, ?, ?, ?)",
                 (mod_id, f"{dir_name}/{e.paz_index}.paz", str(dp), e.path,
                  e.offset, e.offset + e.comp_size))

    def _new_dir(self, mod_id, dir_name, files) -> None:
        """A standalone folder: new-file rows and their .newfile copies."""
        dd = self.deltas / str(mod_id)
        dd.mkdir(parents=True, exist_ok=True)
        for name, data in zip(("0.paz", "0.pamt"), _paz_pamt(files)):
            copy = dd / f"{dir_name}_{name}.newfile"
            copy.write_bytes(data)
            self.sql("INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
                     "VALUES (?, ?, ?, 1)", (mod_id, f"{dir_name}/{name}", str(copy)))

    # -- actions ------------------------------------------------------------

    def run(self, worker: str = "ApplyWorker") -> SimpleNamespace:
        """Run a real worker. After a clean run do what the GUI does next:
        applied = enabled (_snapshot_applied_state), and after a Revert untick
        every mod first (_on_revert_finished)."""
        from cdumm.engine import apply_engine
        w = getattr(apply_engine, worker)(self.dir, self.vanilla_dir, self.db_path)
        out = SimpleNamespace(errors=[], warnings=[], finished=0, progress=[])
        w.error_occurred.connect(lambda msg: out.errors.append(msg))
        w.warning.connect(lambda msg: out.warnings.append(msg))
        w.progress_updated.connect(lambda _pct, msg: out.progress.append(msg))
        w.finished.connect(lambda: setattr(out, "finished", out.finished + 1))
        w.run()
        if out.finished and not out.errors:
            if worker == "RevertWorker":
                self.sql("UPDATE mods SET enabled = 0")
            self.sql("UPDATE mods SET applied = enabled")
        return out

    def remove(self, mod_id: int) -> None:
        from cdumm.engine.mod_manager import ModManager
        ModManager(self.db, self.deltas).remove_mod(mod_id)

    # -- observations -------------------------------------------------------

    def pending(self) -> list[tuple]:
        return self.sql(
            "SELECT file_path, is_new, entry_path FROM pending_reverts ORDER BY id")

    def changed(self, rel: str) -> bool:
        return (self.dir / rel).read_bytes() != self.vanilla[rel]

    def papgt(self) -> list[tuple[str, int, int]]:
        from cdumm.archive.papgt_manager import read_papgt_entries
        return read_papgt_entries(self.dir / "meta" / "0.papgt") or []

    def listed(self) -> list[str]:
        return [n for n, _f, _h in self.papgt()]

    def stale_entries(self) -> list[str]:
        """PAPGT entries whose folder has no 0.pamt or a different hash."""
        from cdumm.archive.hashlittle import compute_pamt_hash
        return [n for n, _f, h in self.papgt()
                if not (self.dir / n / "0.pamt").is_file()
                or compute_pamt_hash((self.dir / n / "0.pamt").read_bytes()) != h]

    def overlays(self) -> list[str]:
        return [d.name for d in sorted(self.dir.iterdir())
                if (d / "_cdumm_overlay.marker").is_file()]


@pytest.fixture
def install(tmp_path):
    """install(...) -> a game where a real Apply applied X (and bystander Y)
    and applied = enabled, as the GUI records it."""
    games: list[_Game] = []

    def _make(*, bystander: bool = True, inplace: bool = True,
              voice_slot: bool = False) -> _Game:
        g = _Game(tmp_path, voice_slot=voice_slot)
        games.append(g)
        g.add_x(inplace=inplace)
        if bystander:
            g.add_y()
        out = g.run()
        # X really landed, or nothing below means anything.
        assert out.errors == [] and out.finished == 1, out.errors
        assert (g.dir / "0036" / "0.pamt").is_file() and "0036" in g.listed()
        for rel in _X_FILES if inplace else ():
            assert g.changed(rel) and (g.vanilla_dir / rel).is_file(), rel
        if bystander:
            assert set(g.overlays()) & set(g.listed()), (g.overlays(), g.listed())
        return g

    yield _make
    for g in games:
        g.db.close()


def _x_leftovers(g: _Game) -> list[str]:
    left = [rel for rel in _X_FILES if g.changed(rel)]
    if (g.dir / "0036").exists():
        left.append("0036 on disk")
    if "0036" in g.listed():
        left.append("0036 listed in meta/0.papgt")
    return left


_WAYS = pytest.mark.parametrize(
    "unticked", [True, False], ids=["unticked_then_removed", "removed_while_ticked"])
_COMPANY = pytest.mark.parametrize("bystander", [True, False], ids=["with_bystander", "alone"])


# -- the bug ------------------------------------------------------------------

@_WAYS
@_COMPANY
def test_apply_undoes_what_a_removed_applied_mod_left(install, unticked, bystander):
    """unticked_then_removed is the mods page's Uninstall of an unticked mod
    (and Batch Uninstall's unticked ones) with no Apply since the untick;
    removed_while_ticked is the update flow removing the old version."""
    g = install(bystander=bystander)
    if unticked:
        g.sql("UPDATE mods SET enabled = 0 WHERE id = ?", (X,))
    g.remove(X)
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert _x_leftovers(g) == [], "Apply left what the removed mod X changed"
    assert {"0008", "0009", "0010", "0011"} <= set(g.listed()), g.listed()
    assert g.stale_entries() == []
    if bystander:
        assert set(g.overlays()) & set(g.listed()), "Y's overlay is no longer listed"
    assert g.pending() == []


@_WAYS
@_COMPANY
def test_revert_undoes_what_a_removed_applied_mod_left(install, unticked, bystander):
    g = install(bystander=bystander)
    if unticked:
        g.sql("UPDATE mods SET enabled = 0 WHERE id = ?", (X,))
    g.remove(X)
    out = g.run("RevertWorker")
    assert out.errors == [] and out.finished == 1, out.errors
    assert _x_leftovers(g) == [], "Revert left what the removed mod X changed"
    assert g.pending() == []


def test_revert_with_only_a_stale_record_finishes(install):
    """X's folder is already gone (deleted by hand, say), so the record is
    all Revert has. It must finish and empty the record, not stop at "No
    mod data found"."""
    g = install(bystander=False, inplace=False)
    g.remove(X)
    shutil.rmtree(g.dir / "0036")
    out = g.run("RevertWorker")
    assert out.errors == [] and out.finished == 1, out.errors
    assert "0036" not in g.listed() and g.pending() == []


def test_the_next_apply_reads_the_record(install):
    """The builders Phase 3 uses, called the way other tests call them."""
    from cdumm.engine.apply_engine import ApplyWorker
    g = install()
    g.remove(X)
    w = ApplyWorker.__new__(ApplyWorker)
    w._db = g.db
    y_files = {"0010/0.paz"}
    assert w._get_files_to_revert(y_files) == [
        "0008/1.paz", "0009/1.paz", "0011/0.pamt", "0011/0.paz",
        "0036/0.pamt", "0036/0.paz"]
    assert w._get_new_files_to_delete(y_files) == {"0036/0.pamt", "0036/0.paz"}
    # The PAMT rule disabled rows get: while an enabled mod has files in
    # 0011, 0011/0.pamt is not restored. Phase 2 rewrites it only for an
    # in-place entry or a .pamt delta, so Phase 3 then leaves the edited
    # PAZ as well (test_a_recorded_entry_edit_waits_for_its_folder).
    assert "0011/0.pamt" not in w._get_files_to_revert({"0011/1.paz"})
    # A folder an enabled mod still has files in keeps its files.
    assert w._get_new_files_to_delete({"0036/9.paz"}) == set()
    assert [p for p in w._get_files_to_revert({"0036/9.paz"})
            if p.startswith("0036/")] == []


def test_the_used_folder_exception_is_only_for_new_files_in_0036_and_up(db):
    """A recorded new file in a vanilla folder an enabled mod uses is still
    deleted, and a recorded change to an existing file in a 0036+ folder an
    enabled mod uses is still reverted. Only a recorded new file in a 0036+
    folder that an enabled mod has files in is left to that mod."""
    from cdumm.engine.apply_engine import ApplyWorker
    db.connection.executemany(
        "INSERT INTO pending_reverts (mod_id, mod_name, file_path, is_new) "
        "VALUES (9, 'Removed', ?, ?)", [("0008/5.paz", 1), ("0036/0.paz", 0)])
    db.connection.commit()
    w = ApplyWorker.__new__(ApplyWorker)
    w._db = db
    assert "0008/5.paz" in w._get_new_files_to_delete({"0008/0.paz"})
    assert "0036/0.paz" in w._get_files_to_revert({"0036/1.paz"})
    assert "0036/0.paz" not in w._get_new_files_to_delete({"0036/1.paz"})


def test_startup_drift_ignores_a_removed_mods_footprint(install):
    """Startup expects the files of applied mods to differ from the
    snapshot. A removed mod's footprint differs the same way until the next
    Apply or Revert, so it is not drift either; anything else still is."""
    from cdumm.engine.snapshot_manager import detect_snapshot_drift
    g = install(bystander=False)
    g.remove(X)
    assert detect_snapshot_drift(g.db, g.dir) == (False, [])
    pamt = g.dir / "0008" / "0.pamt"
    pamt.write_bytes(pamt.read_bytes() + b"\x00")
    assert detect_snapshot_drift(g.db, g.dir) == (True, ["0008/0.pamt"])
    g.sql("DELETE FROM pending_reverts")
    drift, found = detect_snapshot_drift(g.db, g.dir)
    assert drift and {"0009/1.paz", "0011/0.paz", "meta/0.papgt"} <= set(found), found


def test_on_a_signed_game_the_record_leaves_startup_drift_alone(tmp_path):
    """On a signed (2.04+) game nothing consumes the record: the in-place
    route puts back what it wrote from its own journal. A row can then stay
    with no mod applied, and it must not take meta/0.papgt, meta/0.pathc or
    its own path out of the startup drift check there."""
    from cdumm.archive.papgt_manager import game_uses_signed_index
    from cdumm.engine.snapshot_manager import detect_snapshot_drift
    from tests.test_inplace_install import Game
    game = Game(tmp_path)
    db = game.db()
    try:
        db.connection.execute(
            "INSERT INTO pending_reverts (mod_id, mod_name, file_path, entry_path) "
            "VALUES (9, 'Removed', '0008/1.paz', 'gamedata/notes.bin')")
        db.connection.commit()
        assert detect_snapshot_drift(db, game.dir) == (False, [])
        for rel in ("meta/0.papgt", "0008/1.paz"):
            p = game.dir / rel
            p.write_bytes(p.read_bytes() + b"\x00")
        assert game_uses_signed_index(game.dir)
        drift, found = detect_snapshot_drift(db, game.dir)
        assert drift and set(found) == {"meta/0.papgt", "0008/1.paz"}, found
    finally:
        db.close()


def test_on_uninstall_mod_refreshes_applied_state_before_removing():
    """The GUI's single Uninstall applies first, which reverts the mod while
    its rows exist, then removes it. Recording applied = enabled before
    remove_mod leaves nothing for the next Apply to redo. A source pin: the
    handler needs the whole window to run."""
    src = (Path(__file__).resolve().parents[1] / "src" / "cdumm" / "gui"
           / "fluent_window.py").read_text(encoding="utf-8")
    start = src.index("    def _on_uninstall_mod(")
    body = src[start:src.index("\n    def ", start + 1)]
    assert "self._snapshot_applied_state()" in body and "remove_mod(mod_id)" in body
    assert body.index("self._snapshot_applied_state()") < body.index("remove_mod(mod_id)")


# -- the record -----------------------------------------------------------------

def test_what_remove_mod_records(db, tmp_path):
    """One row per game path and kind of change (the consumers only read
    whether an entry is set), with the mod's id and name, while the mod is
    applied. Not recorded: meta/0.papgt (every Apply rebuilds it), XML
    patch rows (their path is inside an archive), absolute paths, and
    delta_path '' stubs (JSON and Format 3 rows that write no game file)."""
    from cdumm.engine.mod_manager import ModManager
    c = db.connection
    c.execute("INSERT INTO mods (id, name, mod_type, enabled, priority, applied) "
              "VALUES (1, 'Applied mod', 'paz', 1, 1, 1)")
    c.execute("INSERT INTO mods (id, name, mod_type, enabled, priority, applied) "
              "VALUES (2, 'Never applied', 'paz', 1, 2, 0)")
    rows = [
        ("0036/0.paz", "d/36paz", 1, None, ""),
        ("0036/0.pamt", "d/36pamt", 1, None, ""),
        ("0009/1.paz", "d/9", 0, None, ""),  # two changed ranges
        ("0009/1.paz", "d/9", 0, None, ""),
        ("0011/0.paz", "d/e1", 0, "gamedata/b.pabgb", ""),
        ("0011/0.paz", "d/e2", 0, "gamedata/a.pabgb", ""),
        ("0011/0.paz", "d/11", 0, None, ""),
        ("meta/0.pathc", "d/pathc", 0, None, ""),
        ("meta/0.papgt", "d/papgt", 0, None, ""),
        ("gamedata/x.xml", "d/x.xmlpatch", 0, None, "xml_patch"),
        ("C:/Games/Crimson Desert/0012/0.paz", "d/og", 0, "ui/og.xml", ""),
        ("0013/0.paz", "", 0, "gamedata/stub.pabgb", ""),
    ]
    for mod_id in (1, 2):
        for fp, dp, new, ep, kind in rows:
            c.execute("INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new, "
                      "entry_path, kind) VALUES (?, ?, ?, ?, ?, ?)",
                      (mod_id, fp, dp, new, ep, kind))
    c.commit()
    deltas = tmp_path / "CDMods" / "deltas"
    folders = (deltas / "1", deltas.parent / "sources" / "1")
    for folder in folders:
        folder.mkdir(parents=True)
        (folder / "f.bin").write_bytes(b"x")

    mm = ModManager(db, deltas)
    mm.remove_mod(1)
    mm.remove_mod(2)

    assert c.execute(
        "SELECT mod_id, mod_name, file_path, is_new, entry_path FROM pending_reverts "
        "ORDER BY file_path, entry_path").fetchall() == [
        (1, "Applied mod", "0009/1.paz", 0, None),
        (1, "Applied mod", "0011/0.paz", 0, None),
        (1, "Applied mod", "0011/0.paz", 0, "gamedata/a.pabgb"),
        (1, "Applied mod", "0036/0.pamt", 1, None),
        (1, "Applied mod", "0036/0.paz", 1, None),
        (1, "Applied mod", "meta/0.pathc", 0, None),
    ]
    assert c.execute("SELECT COUNT(*) FROM mods").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM mod_deltas").fetchone()[0] == 0
    assert not any(f.exists() for f in folders)


def test_remove_mod_commits_the_record_before_it_deletes_folders(install, monkeypatch):
    """A crash between the two must leave orphan folders (the startup sweep
    removes them), never rows without a record: that sweep also deletes the
    rows whose delta file is gone."""
    g = install(bystander=False)
    (g.cdmods / "sources" / str(X)).mkdir(parents=True)
    (g.cdmods / "sources" / str(X) / "mod.zip").write_bytes(b"zip")
    real_rmtree = shutil.rmtree
    seen = []

    def spy(path, *args, **kwargs):
        con = sqlite3.connect(g.db_path)
        try:
            seen.append((
                con.execute("SELECT COUNT(*) FROM mods WHERE id = ?", (X,)).fetchone()[0],
                con.execute("SELECT COUNT(*) FROM pending_reverts WHERE mod_id = ?",
                            (X,)).fetchone()[0]))
        finally:
            con.close()
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", spy)
    g.remove(X)
    assert len(seen) == 2 and all(n_mods == 0 and n_rec > 0 for n_mods, n_rec in seen), seen


def _read_only(path: Path, data: bytes = b"x" * 64) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, stat.S_IREAD)
    return path


def test_a_read_only_delta_file_does_not_survive_removal(db, tmp_path):
    """The importer copies a new file into deltas/<id> with shutil.copy2,
    which keeps a read-only attribute the mod's own file had, and Windows
    won't delete a read-only file. Before this fix's record, remove_mod
    raised there and kept the mod. Now the DELETE is committed first, so
    the folder delete must clear the attribute rather than leave an orphan
    folder, and the startup sweep must manage one left by a crash, in
    deltas/ and in sources/ alike."""
    from cdumm.engine.mod_manager import ModManager
    deltas = tmp_path / "CDMods" / "deltas"
    newfile = _read_only(deltas / "1" / "0036_0.paz.newfile")
    _read_only(deltas.parent / "sources" / "1" / "mod.zip")
    orphan = _read_only(deltas / "7" / "0037_0.pamt.newfile")  # a crash's leftover
    orphan_source = _read_only(deltas.parent / "sources" / "7" / "mod.zip")
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, applied) "
        "VALUES (1, 'Applied mod', 'paz', 0, 1, 1)")
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
        "VALUES (1, '0036/0.paz', ?, 1)", (str(newfile),))
    db.connection.commit()
    assert not newfile.stat().st_mode & stat.S_IWRITE, "fixture: the file is read-only"

    mm = ModManager(db, deltas)
    mm.remove_mod(1)
    assert db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0] == 0
    assert db.connection.execute(
        "SELECT file_path FROM pending_reverts").fetchall() == [("0036/0.paz",)]
    assert not (deltas / "1").exists() and not (deltas.parent / "sources" / "1").exists()

    mm.cleanup_orphaned_deltas()
    assert not orphan.parent.exists()
    assert not orphan_source.parent.exists()


def test_the_startup_sweep_skips_a_folder_it_cannot_delete(db, tmp_path, monkeypatch,
                                                           caplog):
    """A file that stays undeletable (held open, or denied by its ACL) must
    not stop CDUMM from starting: the window runs this sweep in its
    constructor. The folder is logged and left for the next launch, and
    the sweep goes on with the other folders and the rest of its work."""
    from cdumm.engine.mod_manager import ModManager
    deltas = tmp_path / "CDMods" / "deltas"
    sources = deltas.parent / "sources"
    held = deltas / "7" / "held.newfile"
    held_source = sources / "7" / "held.zip"
    for f in (held, held_source, deltas / "8" / "other.newfile",
              sources / "8" / "other.zip"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority) "
        "VALUES (1, 'Kept', 'paz', 1, 1)")
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path) "
        "VALUES (1, '0008/0.paz', ?)", (str(tmp_path / "gone.bsdiff"),))
    db.connection.commit()
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if Path(path).name in ("held.newfile", "held.zip"):
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as m, caplog.at_level(logging.INFO):
        m.setattr(os, "unlink", unlink)
        ModManager(db, deltas).cleanup_orphaned_deltas()
    assert held.is_file() and not (deltas / "8").exists()
    assert held_source.is_file() and not (sources / "8").exists()
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    for folder in (held.parent, held_source.parent):
        assert any(str(folder) in msg for msg in warned), caplog.text
    assert not any("Cleaned up orphaned source folder: 7" in r.getMessage()
                   for r in caplog.records), caplog.text
    # ...and the rest of the sweep ran: the row whose delta file is gone.
    assert db.connection.execute("SELECT COUNT(*) FROM mod_deltas").fetchone()[0] == 0


@pytest.mark.parametrize("failed_call", ["open", "close"])
def test_a_folder_the_walk_cannot_open_is_logged_not_raised(db, tmp_path, monkeypatch,
                                                            caplog, failed_call):
    """On macOS and Linux, shutil.rmtree walks the folder through file
    descriptors and reports a subfolder it can't open to the error handler
    as os.open, and a failed close as os.close (CPython's
    shutil._rmtree_safe_fd_step). Called again with only a path, those
    raise TypeError, which no OSError handler catches: remove_mod raised
    after its DELETE had committed, and the startup sweep stopped the window
    from opening. Windows walks without file descriptors, so that walk is
    simulated here: the subfolder sub/ of each folder can't be opened."""
    from cdumm.engine.mod_manager import ModManager
    deltas = tmp_path / "CDMods" / "deltas"
    for folder in ("1", "7"):
        (deltas / folder / "sub").mkdir(parents=True)
    (deltas / "8").mkdir()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, applied) "
        "VALUES (1, 'Applied mod', 'paz', 0, 1, 1)")
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
        "VALUES (1, '0036/0.paz', ?, 1)", (str(deltas / "1" / "0036_0.paz.newfile"),))
    db.connection.commit()
    real_rmtree = shutil.rmtree

    def fd_walk(path, ignore_errors=False, onerror=None, *, onexc=None, **kwargs):
        sub = Path(path) / "sub"
        if not sub.is_dir():
            if onexc is not None:  # Python 3.12+ only
                kwargs["onexc"] = onexc
            return real_rmtree(path, ignore_errors, onerror, **kwargs)
        err = PermissionError(13, "Permission denied", str(sub))
        func = getattr(os, failed_call)
        if ignore_errors:
            return None
        if onexc is not None:
            onexc(func, str(sub), err)
        elif onerror is not None:  # Python 3.10 and 3.11: sys.exc_info()
            onerror(func, str(sub), (type(err), err, None))
        else:
            raise err
        return None  # the real walk goes on after a handler returns

    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(shutil, "rmtree", fd_walk)
        mm = ModManager(db, deltas)
        mm.remove_mod(1)
        mm.cleanup_orphaned_deltas()
    assert db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0] == 0
    assert db.connection.execute(
        "SELECT file_path FROM pending_reverts").fetchall() == [("0036/0.paz",)]
    assert not (deltas / "8").exists()
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    for folder in ("1", "7"):
        assert (deltas / folder / "sub").is_dir()
        assert any(str(deltas / folder) in msg for msg in warned), caplog.text


def test_gui_uninstall_records_nothing_once_applied_state_is_refreshed(install):
    """fluent_window._on_uninstall_mod: untick, Apply (which reverts X while
    its rows exist), record applied = enabled, then remove_mod."""
    g = install()
    g.sql("UPDATE mods SET enabled = 0 WHERE id = ?", (X,))
    out = g.run()
    assert out.errors == [], out.errors
    g.remove(X)
    assert g.pending() == []
    assert _x_leftovers(g) == []


def _run_on_a_full_disk(g: _Game, monkeypatch, worker: str) -> SimpleNamespace:
    """Run a worker whose commit fails: moving a staged file into the game
    raises, so TransactionalIO.commit rolls the renames back and raises."""
    from cdumm.archive import transactional_io
    real_commit = transactional_io.TransactionalIO.commit
    real_replace = transactional_io.os.replace

    def commit_on_a_full_disk(self):
        staging = str(self._staging_dir)

        def full_disk(src, dst, *args, **kwargs):
            if str(src).startswith(staging):
                raise OSError(28, "No space left on device")
            return real_replace(src, dst, *args, **kwargs)

        with monkeypatch.context() as inner:
            inner.setattr(transactional_io.os, "replace", full_disk)
            real_commit(self)

    with monkeypatch.context() as m:
        m.setattr(transactional_io.TransactionalIO, "commit", commit_on_a_full_disk)
        return g.run(worker)


def test_a_failed_apply_keeps_the_record(install, monkeypatch):
    """The commit fails and rolls back: nothing was undone, so the record
    stays for the next Apply."""
    g = install()
    g.remove(X)
    recorded = g.pending()
    out = _run_on_a_full_disk(g, monkeypatch, "ApplyWorker")
    assert out.errors, "the failed commit was not reported"
    assert (g.dir / "0036" / "0.pamt").is_file() and g.pending() == recorded

    out = g.run()
    assert out.errors == [], out.errors
    assert _x_leftovers(g) == [] and g.pending() == []


def test_a_failed_revert_keeps_the_record(install, monkeypatch):
    """The same for Revert: its commit fails, so the two .paz files keep
    X's bytes and the record must still name them. (Revert deletes new
    files before its commit, a stated limit, so 0036's files are gone
    already; the second Revert counts them as done.)"""
    g = install()
    g.remove(X)
    recorded = g.pending()
    out = _run_on_a_full_disk(g, monkeypatch, "RevertWorker")
    assert out.errors, "the failed commit was not reported"
    assert g.changed("0008/1.paz") and g.changed("0009/1.paz")
    assert g.pending() == recorded

    out = g.run("RevertWorker")
    assert out.errors == [] and out.finished == 1, out.errors
    assert _x_leftovers(g) == [] and g.pending() == []


def test_revert_keeps_the_rows_it_did_not_undo(install):
    """Revert takes a path that only entry rows name for overlay-only and
    leaves it alone, and its own 0.paz/0.pamt check doesn't cover a PAZ
    other than 0.paz. A removed force_inplace mod's entry edit there is
    still in the game after Revert, so its row must stay for the next
    Apply. The fixture's folders index a single PAZ, so X's in-place write
    to 0008/1.paz, and the backup an in-place Apply makes, are written by
    hand."""
    g = install(inplace=False)
    rel = "0008/1.paz"
    (g.vanilla_dir / "0008").mkdir(parents=True, exist_ok=True)
    (g.vanilla_dir / rel).write_bytes(_V8_1)
    (g.dir / rel).write_bytes(_X8_1)
    g.sql("INSERT INTO mod_deltas (mod_id, file_path, delta_path, entry_path) "
          "VALUES (?, ?, ?, ?)",
          (X, rel, str(g.deltas / str(X) / "zz.entr"), "gamedata/zz.pabgb"))
    g.remove(X)
    out = g.run("RevertWorker")
    assert out.errors == [] and out.finished == 1, out.errors
    assert not (g.dir / "0036").exists() and "0036" not in g.listed()
    assert g.changed(rel), "fixture: Revert leaves an entry-only path alone"
    assert g.pending() == [(rel, 0, "gamedata/zz.pabgb")]
    # Revert unticked every mod, as the GUI does; the user ticks Y again.
    g.sql("UPDATE mods SET enabled = 1 WHERE id = ?", (Y,))
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert not g.changed(rel) and g.pending() == []


def test_a_file_that_could_not_be_deleted_keeps_its_row(install, monkeypatch):
    """Deleting 0036/0.pamt after the commit fails (a locked file). The
    committed PAPGT already dropped 0036, so clearing that row would let the
    next Apply keep the folder as external and list it again."""
    g = install()
    g.remove(X)
    locked = g.dir / "0036" / "0.pamt"
    real_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == locked:
            raise PermissionError(13, "The file is in use", str(self))
        return real_unlink(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", unlink)
        out = g.run()
    assert out.errors == [], out.errors
    assert locked.is_file() and not (g.dir / "0036" / "0.paz").exists()
    assert "0036" not in g.listed()
    assert g.pending() == [("0036/0.pamt", 1, None)]

    out = g.run()
    assert out.errors == [] and out.progress[-1] != "Already up to date!", out.progress[-1:]
    assert not (g.dir / "0036").exists() and g.pending() == []
    assert g.run().progress[-1] == "Already up to date!"


Z = 3  # a mod with files in X's folder 0011
_V11_1 = _table(2048, 77)  # vanilla 0011/1.paz, a raw file like 0008/1.paz
_Z11_1 = _patched(_V11_1, 100, b"Z-BYTE-EDIT-0011/1.paz!!")
_Z_PAD = _patched(_ENTRIES[_PAD], 8, b"Z-PAD-ED")  # same size: fits its slot


def _entry_d_end(g: _Game) -> tuple[int, int]:
    """(where entry d ends by 0011/0.pamt, the size of 0011/0.paz)."""
    from cdumm.archive.paz_parse import parse_pamt
    (e,) = [x for x in parse_pamt(str(g.dir / "0011" / "0.pamt")) if x.path == _D]
    return e.offset + e.comp_size, (g.dir / "0011" / "0.paz").stat().st_size


def _x_and_z_in_0011(tmp_path: Path, z_change: str) -> _Game:
    """X and bystander Y, plus mod Z with files in X's folder 0011, all
    applied by a real Apply (the caller closes g.db)."""
    from cdumm.engine.snapshot_manager import hash_file
    g = _Game(tmp_path)
    p = g.dir / "0011" / "1.paz"
    p.write_bytes(_V11_1)
    h, size = hash_file(p)
    g.sql("INSERT INTO snapshots (file_path, file_hash, file_size) VALUES (?, ?, ?)",
          ("0011/1.paz", h, size))
    g.vanilla["0011/1.paz"] = _V11_1
    g.add_x()
    g.add_y()
    if z_change == "bytes_on_1_paz":
        g.sql("INSERT INTO mods (id, name, mod_type, enabled, priority) "
              "VALUES (?, 'Mod Z', 'paz', 1, 0)", (Z,))
        g._byte_rows(Z, "0011/1.paz", _V11_1, _Z11_1, b"FULL" + _Z11_1)
    else:
        g.sql("INSERT INTO mods (id, name, mod_type, enabled, priority, force_inplace) "
              "VALUES (?, 'Mod Z', 'paz', 1, 0, 1)", (Z,))
        g._entry_row(Z, "0011", _PAD, _Z_PAD)
    try:
        out = g.run()
        assert out.errors == [] and out.finished == 1, out.errors
        assert g.changed("0011/0.paz") and g.changed("0011/0.pamt"), "fixture: X not applied"
        assert set(g.overlays()) & set(g.listed()), "fixture: Y's entry not mounted"
    except BaseException:
        g.db.close()
        raise
    return g


@pytest.mark.parametrize("z_change", ["bytes_on_1_paz", "entry_in_place"])
def test_a_recorded_entry_edit_waits_for_its_folder(tmp_path, z_change):
    """X's in-place edit grew entry d, so X appended it to 0011/0.paz and
    moved its record in 0011/0.pamt. Mod Z, still enabled, has files in
    0011 too.

    bytes_on_1_paz: Z changes bytes of 0011/1.paz. While an enabled mod has
    files in 0011, Apply doesn't restore 0011/0.pamt (the disabled-row
    rule), and nothing rewrites it, so restoring 0011/0.paz alone would
    leave that PAMT pointing past the end of the PAZ. Both stay as X left
    them, and the row stays until 0011 is free.

    entry_in_place: Z edits entry pad in place, so Phase 2 composes
    0011/0.pamt from vanilla and 0011/0.paz is rebuilt with it: the row is
    done in the first Apply."""
    g = _x_and_z_in_0011(tmp_path, z_change)
    try:
        g.remove(X)
        out = g.run()
        assert out.errors == [] and out.finished == 1, out.errors
        end, paz_size = _entry_d_end(g)
        assert end <= paz_size, (
            f"0011/0.pamt points entry d past the end of 0011/0.paz ({end} > {paz_size})")
        assert g.stale_entries() == []
        assert [rel for rel in ("0008/1.paz", "0009/1.paz") if g.changed(rel)] == []
        assert not (g.dir / "0036").exists() and "0036" not in g.listed()
        if z_change == "bytes_on_1_paz":
            assert g.changed("0011/0.paz") and g.changed("0011/1.paz")
            assert g.pending() == [("0011/0.paz", 0, _D)]
            assert g.run().progress[-1] == "Already up to date!"
            g.sql("UPDATE mods SET enabled = 0 WHERE id = ?", (Z,))
            out = g.run()
            assert out.errors == [] and out.finished == 1, out.errors
            assert [rel for rel in ("0011/0.paz", "0011/0.pamt", "0011/1.paz")
                    if g.changed(rel)] == []
        assert g.pending() == []
    finally:
        g.db.close()


def test_a_mod_unticked_while_an_apply_holds_an_edit_is_applied_next(tmp_path, monkeypatch):
    """The mods page doesn't block ticking while an Apply runs. An Apply
    that holds X's entry edit (above) stores a fingerprint with a line for
    the held row, and it must describe the mods as that Apply read them at
    its start, as every other run's does. Built from the mods after the
    commit, it already has Y unticked, so the next Apply skipped as
    "Already up to date!" with Y's overlay entry still mounted."""
    from cdumm.engine.apply_engine import ApplyWorker
    g = _x_and_z_in_0011(tmp_path, "bytes_on_1_paz")
    try:
        g.remove(X)
        real = ApplyWorker._get_new_files_to_delete  # called once, in Phase 3
        unticked = []

        def untick_y_meanwhile(self, enabled_files):
            if not unticked:
                con = sqlite3.connect(g.db_path)
                try:
                    con.execute("UPDATE mods SET enabled = 0 WHERE id = ?", (Y,))
                    con.commit()
                finally:
                    con.close()
                unticked.append(Y)
            return real(self, enabled_files)

        with monkeypatch.context() as m:
            m.setattr(ApplyWorker, "_get_new_files_to_delete", untick_y_meanwhile)
            out = g.run()
        assert out.errors == [] and unticked == [Y], out.errors
        assert g.pending() == [("0011/0.paz", 0, _D)], "fixture: X's edit was not held"
        assert set(g.overlays()) & set(g.listed()), "fixture: that Apply mounted Y"

        out = g.run()
        assert out.errors == [] and out.progress[-1] != "Already up to date!", (
            out.progress[-1:])
        assert not set(g.overlays()) & set(g.listed()), "Y's entry is still mounted"
    finally:
        g.db.close()


def test_rows_recorded_during_an_apply_survive_it(install, monkeypatch):
    """A removal that commits while an Apply runs is not part of what that
    Apply undid, so its rows stay for the next one."""
    from cdumm.engine.apply_engine import ApplyWorker
    g = install()
    g.remove(X)
    real = ApplyWorker._get_vanilla_bytes
    calls = []

    def first_call_records(self, file_path):
        if not calls:
            con = sqlite3.connect(g.db_path)
            try:
                con.execute(
                    "INSERT INTO pending_reverts (mod_id, mod_name, file_path, is_new) "
                    "VALUES (9, 'Removed meanwhile', '0040/0.pamt', 1)")
                con.commit()
            finally:
                con.close()
        calls.append(file_path)
        return real(self, file_path)

    with monkeypatch.context() as m:
        m.setattr(ApplyWorker, "_get_vanilla_bytes", first_call_records)
        out = g.run()
    assert out.errors == [] and calls, out.errors
    assert g.pending() == [("0040/0.pamt", 1, None)]

    out = g.run()
    assert out.errors == [] and out.progress[-1] != "Already up to date!", out.progress[-1:]
    assert g.pending() == []


def _rescan(g: _Game) -> SimpleNamespace:
    from cdumm.engine.snapshot_manager import SnapshotWorker
    w = SnapshotWorker(g.dir, g.db_path)
    out = SimpleNamespace(errors=[], finished=0)
    w.error_occurred.connect(lambda msg: out.errors.append(msg))
    w.finished.connect(lambda _total: setattr(out, "finished", out.finished + 1))
    w.run()
    return out


def test_a_completed_rescan_clears_the_record(install):
    """A rescan defines vanilla afresh (it deletes non-language 0036+
    folders first), so a removed mod's record means nothing after it."""
    g = install(bystander=False)
    g.remove(X)
    assert g.pending()
    out = _rescan(g)
    assert out.errors == [] and out.finished == 1, out.errors
    assert g.pending() == []


def test_a_failed_rescan_keeps_the_record(install, monkeypatch):
    from cdumm.engine import snapshot_manager
    g = install(bystander=False)
    g.remove(X)
    recorded = g.pending()

    def unreadable(*_args, **_kwargs):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(snapshot_manager, "hash_file", unreadable)
    out = _rescan(g)
    assert out.errors and g.pending() == recorded


def test_the_in_place_route_leaves_the_record_alone(tmp_path, monkeypatch):
    """On a signed (2.04+) game with the experimental in-place install on
    (#458), Apply puts back everything it wrote in place from its own
    journal before each run, and stops before Phase 3, so it neither undoes
    nor clears the record. A recorded row must not change that route: no
    backup pass for the recorded file, and an unchanged second Apply is
    still "Already up to date!". The row stays for a rescan."""
    from cdumm.engine import inplace_install as ip
    from cdumm.engine.apply_engine import ApplyWorker
    from tests.test_inplace_install import Game
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    game = Game(tmp_path)
    db = game.db()
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"AAAA")]})
    # What remove_mod records for a removed mod with a byte change there.
    db.connection.execute(
        "INSERT INTO pending_reverts (mod_id, mod_name, file_path) "
        "VALUES (9, 'Removed', '0008/1.paz')")
    db.connection.commit()
    db.close()

    def apply() -> SimpleNamespace:
        w = ApplyWorker(game.dir, game.cdmods / "vanilla", game.db_path)
        out = SimpleNamespace(errors=[], progress=[])
        w.error_occurred.connect(out.errors.append)
        w.progress_updated.connect(lambda _pct, msg: out.progress.append(msg))
        w.run()
        return out

    first = apply()
    assert first.errors == [] and first.progress[-1] == "Apply complete!", first
    assert not [m for m in first.progress if m.startswith("Backing up")], (
        first.progress)
    second = apply()
    assert second.errors == [], second.errors
    assert second.progress[-1] == "Already up to date!", second.progress
    conn = sqlite3.connect(game.db_path)
    try:
        assert conn.execute("SELECT file_path FROM pending_reverts").fetchall() == [
            ("0008/1.paz",)]
    finally:
        conn.close()


@pytest.mark.plugin_build_check
def test_the_runtime_route_leaves_the_record_alone(tmp_path, monkeypatch):
    """On a signed game with the runtime plugin route on, Apply stages loose
    files for the plugin and returns before Phase 3, so it never writes a
    game file and has nothing of a removed mod's to undo. A recorded row must
    not change that route: the fingerprint it stores is the one its own fast
    path compares, so an unchanged second Apply is "Already up to date!".
    The row stays for a rescan."""
    from cdumm.engine import runtime_apply as ra
    from cdumm.engine.apply_engine import ApplyWorker

    from .test_runtime_apply import _add_entr_mod, _make_signed_game
    env = _make_signed_game(tmp_path, install_binaries=True)
    _add_entr_mod(env["db_path"], env["deltas"], "ui_override",
                  file_path="0008/0.paz", pamt_dir="0008",
                  entry_path="ui/config.xml",
                  content=b"<config><speed>7</speed></config>")
    b = ra.read_game_build_id(env["game"])
    monkeypatch.setattr(ra, "PLUGIN_BUILDS", ra.PLUGIN_BUILDS + (ra.PluginBuild(
        name="synthetic", exe_size=b.exe_size, paver_hex=b.paver_hex.lower(),
        pe_timestamp=b.pe_timestamp, size_of_image=b.size_of_image),))
    # What remove_mod records for a removed mod with a byte change there.
    conn = sqlite3.connect(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO pending_reverts (mod_id, mod_name, file_path) "
            "VALUES (9, 'Removed', '0008/1.paz')")
        conn.commit()
    finally:
        conn.close()

    def apply() -> SimpleNamespace:
        w = ApplyWorker(env["game"], env["vanilla"], env["db_path"])
        out = SimpleNamespace(errors=[], progress=[])
        w.error_occurred.connect(out.errors.append)
        w.progress_updated.connect(lambda _pct, msg: out.progress.append(msg))
        w.run()
        return out

    first = apply()
    assert first.errors == [] and first.progress[-1] == "Apply complete!", first
    second = apply()
    assert second.errors == [], second.errors
    assert second.progress == ["Already up to date!"], second.progress
    conn = sqlite3.connect(env["db_path"])
    try:
        assert conn.execute("SELECT file_path FROM pending_reverts").fetchall() == [
            ("0008/1.paz",)]
    finally:
        conn.close()


def test_an_empty_record_keeps_stored_fingerprints_valid(db):
    """The Apply fingerprint gains a line only while rows are pending, so
    every .apply_fingerprint written before this change still matches."""
    from cdumm.engine.apply_engine import ApplyWorker
    c = db.connection
    c.execute("INSERT INTO mods (id, name, mod_type, enabled, priority) "
              "VALUES (1, 'A', 'paz', 1, 1)")
    c.execute("INSERT INTO mod_deltas (mod_id, file_path, delta_path) "
              "VALUES (1, '0008/0.paz', 'd/a')")
    c.execute("INSERT INTO mod_config (mod_id, custom_values) VALUES (1, '{\"k\": 1}')")
    c.commit()
    # The fingerprint as it was computed before pending_reverts existed
    # (CDUMM's version line came later and is part of every hash).
    from cdumm import __version__
    h = hashlib.sha256()
    h.update(f"cdumm:{__version__}\n".encode())
    for row in c.execute(
            "SELECT m.id, m.enabled, m.json_source, m.disabled_patches, "
            "       m.priority, m.conflict_mode, m.force_inplace, "
            "       mc.custom_values, "
            "       GROUP_CONCAT(md.delta_path || ':' || md.file_path, '|') "
            "FROM mods m "
            "LEFT JOIN mod_deltas md ON m.id = md.mod_id "
            "LEFT JOIN mod_config mc ON mc.mod_id = m.id "
            "GROUP BY m.id ORDER BY m.id"):
        h.update((":".join(str(v) for v in row) + "\n").encode())
    before = h.hexdigest()[:16]
    w = ApplyWorker.__new__(ApplyWorker)
    w._db = db
    assert w._compute_apply_fingerprint() == before
    assert w._compute_apply_fingerprint([]) == before
    assert w._compute_apply_fingerprint([(7, "0036/0.pamt", 1, None)]) != before


# -- controls: these pass before and after the fix ------------------------------

@pytest.mark.parametrize("worker", ["ApplyWorker", "RevertWorker"])
def test_a_vanilla_file_the_record_names_is_never_deleted(install, worker):
    """X's rows call slot 0037's files new, but the snapshot lists them:
    they are Steam's voice pack now (a CDUMM folder in a voice slot that a
    rescan hashed, #474). The record treats a snapshotted path as vanilla,
    so it is restored or left alone, never deleted."""
    from cdumm.engine.apply_engine import ApplyWorker
    g = install(voice_slot=True)
    for name in ("0.paz", "0.pamt"):
        g.sql("INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
              "VALUES (?, ?, ?, 1)",
              (X, f"0037/{name}", str(g.deltas / str(X) / f"0037_{name}.newfile")))
    g.remove(X)
    w = ApplyWorker.__new__(ApplyWorker)
    w._db = g.db
    assert not {"0037/0.paz", "0037/0.pamt"} & w._get_new_files_to_delete(set())
    out = g.run(worker)
    assert out.errors == [], out.errors
    for rel in ("0037/0.paz", "0037/0.pamt"):
        assert (g.dir / rel).read_bytes() == g.vanilla[rel], rel
