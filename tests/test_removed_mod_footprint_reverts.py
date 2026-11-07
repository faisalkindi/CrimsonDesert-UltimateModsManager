"""Removing a mod that is still applied must undo what it changed in the game.

ModManager.remove_mod deleted the mods row, and ON DELETE CASCADE took the
mod's mod_deltas rows with it, although its docstring said the rows stay
until the next Apply has reverted them. Apply reverts only the paths that
disabled mods' rows name, and Revert only the paths that some row names, so
nothing undid an applied mod's changes once it was removed. That happens when
a mod is unticked and uninstalled with no Apply in between, and when the
drag-and-drop update flow removes the old version.

Measured at 200c8cf with the real ApplyWorker, RevertWorker and remove_mod on
a synthetic legacy install, for a mod X with a full-copy change on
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
import shutil
import sqlite3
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
    # The PAMT rule disabled rows get: an enabled mod in 0011 rewrites
    # 0011/0.pamt itself.
    assert "0011/0.pamt" not in w._get_files_to_revert({"0011/1.paz"})
    # A folder an enabled mod still has files in keeps its files.
    assert w._get_new_files_to_delete({"0036/9.paz"}) == set()
    assert [p for p in w._get_files_to_revert({"0036/9.paz"})
            if p.startswith("0036/")] == []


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


def test_a_failed_apply_keeps_the_record(install, monkeypatch):
    """The commit fails and rolls back: nothing was undone, so the record
    stays for the next Apply."""
    from cdumm.archive import transactional_io
    g = install()
    g.remove(X)
    recorded = g.pending()
    real_commit = transactional_io.TransactionalIO.commit
    real_replace = transactional_io.os.replace

    def commit_on_a_full_disk(self):
        # Moving a staged file into the game fails, so commit() rolls the
        # renames back and raises.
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
        out = g.run()
    assert out.errors, "the failed commit was not reported"
    assert (g.dir / "0036" / "0.pamt").is_file() and g.pending() == recorded

    out = g.run()
    assert out.errors == [], out.errors
    assert _x_leftovers(g) == [] and g.pending() == []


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
    # The fingerprint as it was computed before pending_reverts existed.
    h = hashlib.sha256()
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
