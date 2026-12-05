"""Re-importing onto an existing mod must replace the installed version.

A cog folder-variant switch, Nexus Click To Update, Reimport from source
and Start Recovery all run the importer with ``existing_mod_id``.
_process_extracted_files used to only UPDATE that mod's metadata and INSERT
the new version's rows next to the old ones, and it never re-archived
``sources/<id>``. Measured on the parent commit with the real importer and
ApplyWorker on a synthetic legacy install:
- switching from a variant that edits 0008/1.paz and 0008/2.paz to one that
  edits only 0008/1.paz kept the 0008/2.paz row and its delta file, so Apply
  still wrote the old variant's bytes;
- an XML patch was registered twice and its operation applied twice;
- a failed re-import had already overwritten the installed version's delta
  files in place, under rows that still described the old version;
- after an update, ``sources/<id>`` still held the old version, and the
  next Reimport from source or Start Recovery rebuilt it over the update.

The new version is now staged (deltas/<id>/v-*/ plus rows held in memory)
and swapped in with one transaction once the pass has succeeded. What only
the old version changed in the game goes to pending_reverts, which the next
Apply or Revert undoes, and an update refreshes ``sources/<id>``.

Every test runs on a synthetic game under tmp_path through the real
importer, ApplyWorker, RevertWorker and import worker functions.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import struct
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.archive.papgt_manager import encode_papgt_entry_flags

_LISTED = encode_papgt_entry_flags()  # how Apply lists a data folder
_A, _B = "gamedata/a.pabgb", "gamedata/b.pabgb"
_RACE = "ui/race.bin"
_BIG = 10 * 1024 * 1024 + 4096  # over the importer's 10 MB streaming threshold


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


_ENTRIES = {_A: _table(256, 11), _B: _table(256, 22)}
_V8_1 = _table(1024, 12)  # vanilla 0008/1.paz (no PAMT entries: byte deltas)
_V9_1 = _table(1024, 55)  # vanilla 0009/1.paz
_V8_2 = _table(1024, 13)  # vanilla 0008/2.paz
_V8_3_BIG = _table(_BIG, 66)  # vanilla 0008/3.paz, with big=True (sparse deltas)


def _paz_pamt(files: dict[str, bytes]) -> tuple[bytes, bytes]:
    """Uncompressed PAZ + PAMT built by CDUMM's own overlay writer,
    which parse_pamt reads back."""
    from cdumm.archive.overlay_builder import build_overlay
    paz, pamt, _entries = build_overlay(
        [(data, {"entry_path": ep, "pamt_dir": "", "compression_type": 0})
         for ep, data in files.items()],
        game_dir=None)
    return paz, pamt


_DIRS = {"0008": _ENTRIES, "0009": {"gamedata/q.pabgb": _table(512, 44)}}


def _edits(files: dict[str, bytes]) -> dict[str, bytes]:
    """A mod's byte edits, with each folder's vanilla 0.paz and 0.pamt
    shipped too. A numbered folder without a 0.paz is taken for a loose-file
    mod (_find_loose_file_candidates, Pattern 4); with them the mod takes
    the PAZ route. They are the game's own bytes, so they make no rows."""
    out = {}
    for name in sorted({rel.split("/", 1)[0] for rel in files} & set(_DIRS)):
        out[f"{name}/0.paz"], out[f"{name}/0.pamt"] = _paz_pamt(_DIRS[name])
    return {**out, **files}


def _build_papgt(entries: list[tuple[str, int, int]]) -> bytes:
    """Legacy (pre-2.04) PAPGT with the header hash set, so Apply and the
    post-apply check accept it."""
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


def _mod(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _read_only(folder: Path) -> Path:
    """Give every file the read-only attribute, which shutil.copy2 keeps
    when the importer copies a mod's files into deltas/<id> and sources/<id>.
    Windows won't delete such a file; other systems will."""
    for p in folder.rglob("*"):
        if p.is_file():
            os.chmod(p, stat.S_IREAD)
    return folder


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
    """A legacy-layout (pre-2.04) install: 0008 (entries a and b, plus a
    1.paz with no entries, so it takes byte deltas) and 0009, its vanilla
    snapshot, CDMods and the database."""

    def __init__(self, root: Path, *, big: bool = False) -> None:
        from cdumm.archive.hashlittle import compute_pamt_hash
        from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
        from cdumm.storage.database import Database

        self.root = root
        self.dir = root / "steamapps" / "common" / "game"
        self.cdmods = self.dir / "CDMods"
        self.vanilla_dir = self.cdmods / "vanilla"
        self.deltas = self.cdmods / "deltas"
        self.sources = self.cdmods / "sources"
        self.db_path = self.cdmods / "cdumm.db"
        (self.dir / "meta").mkdir(parents=True)
        self.vanilla_dir.mkdir(parents=True)
        self.deltas.mkdir(parents=True)

        for name, files in _DIRS.items():
            paz, pamt = _paz_pamt(files)
            (self.dir / name).mkdir()
            (self.dir / name / "0.paz").write_bytes(paz)
            (self.dir / name / "0.pamt").write_bytes(pamt)
        (self.dir / "0008" / "1.paz").write_bytes(_V8_1)
        (self.dir / "0008" / "2.paz").write_bytes(_V8_2)
        if big:
            (self.dir / "0008" / "3.paz").write_bytes(_V8_3_BIG)
        (self.dir / "0009" / "1.paz").write_bytes(_V9_1)
        listed = ("0008", "0009")
        (self.dir / "meta" / "0.papgt").write_bytes(_build_papgt(
            [(n, _LISTED, compute_pamt_hash((self.dir / n / "0.pamt").read_bytes()))
             for n in listed]))

        self.db = Database(self.db_path)
        self.db.initialize()
        rels = ["meta/0.papgt"] + [f"{n}/{p.name}" for n in listed
                                   for p in sorted((self.dir / n).iterdir())]
        for rel in rels:
            h, size = hash_file(self.dir / rel)
            self.db.connection.execute(
                "INSERT INTO snapshots (file_path, file_hash, file_size) "
                "VALUES (?, ?, ?)", (rel, h, size))
        self.db.connection.commit()
        self.snapshot = SnapshotManager(self.db)
        self.vanilla = {rel: (self.dir / rel).read_bytes() for rel in rels}

    def sql(self, query: str, args=()) -> list[tuple]:
        rows = self.db.connection.execute(query, args).fetchall()
        self.db.connection.commit()
        return rows

    def folder(self, mod_folder: Path, existing: int | None = None):
        from cdumm.engine.import_handler import import_from_folder
        return import_from_folder(mod_folder, self.dir, self.db, self.snapshot,
                                  self.deltas, existing_mod_id=existing)

    def zipped(self, zip_path: Path, existing: int | None = None):
        from cdumm.engine.import_handler import import_from_zip
        return import_from_zip(zip_path, self.dir, self.db, self.snapshot,
                               self.deltas, existing_mod_id=existing)

    def installed(self, mod_folder: Path) -> int:
        """Import, enable and Apply a mod, as a user would."""
        res = self.folder(mod_folder)
        assert res.error is None, res.error
        self.sql("UPDATE mods SET enabled = 1 WHERE id = ?", (res.mod_id,))
        out = self.run()
        assert out.errors == [] and out.finished == 1, out.errors
        return res.mod_id

    def run(self, worker: str = "ApplyWorker") -> SimpleNamespace:
        """Run a real worker; after a clean run record applied = enabled,
        as the GUI does (after a Revert, every mod is unticked first)."""
        from cdumm.engine import apply_engine
        w = getattr(apply_engine, worker)(self.dir, self.vanilla_dir, self.db_path)
        out = SimpleNamespace(errors=[], finished=0, progress=[])
        w.error_occurred.connect(lambda msg: out.errors.append(msg))
        w.progress_updated.connect(lambda _pct, msg: out.progress.append(msg))
        w.finished.connect(lambda: setattr(out, "finished", out.finished + 1))
        w.run()
        if out.finished and not out.errors:
            if worker == "RevertWorker":
                self.sql("UPDATE mods SET enabled = 0")
            self.sql("UPDATE mods SET applied = enabled")
        return out

    def rows(self, mod_id: int) -> list[tuple]:
        return self.sql(
            "SELECT file_path, is_new, byte_start, byte_end, entry_path, kind "
            "FROM mod_deltas WHERE mod_id = ? ORDER BY file_path, byte_start, "
            "entry_path", (mod_id,))

    def delta_files(self, mod_id: int) -> dict[str, bytes]:
        return {dp: Path(dp).read_bytes() for (dp,) in self.sql(
            "SELECT DISTINCT delta_path FROM mod_deltas WHERE mod_id = ?", (mod_id,))}

    def pending(self) -> list[tuple]:
        return self.sql(
            "SELECT file_path, is_new, entry_path FROM pending_reverts ORDER BY id")

    def live(self, rel: str) -> bytes:
        return (self.dir / rel).read_bytes()

    def listed(self) -> list[str]:
        from cdumm.archive.papgt_manager import read_papgt_entries
        return [n for n, _f, _h in read_papgt_entries(self.dir / "meta" / "0.papgt") or []]

    def overlay_entries(self) -> set[str]:
        from cdumm.archive.paz_parse import parse_pamt
        return {e.path for d in sorted(self.dir.iterdir())
                if (d / "_cdumm_overlay.marker").is_file()
                for e in parse_pamt(str(d / "0.pamt"))}

    def staging_left(self, mod_id: int) -> list[Path]:
        """Staged-version folders no row points into."""
        live = {Path(dp).parent.name for (dp,) in self.sql(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (mod_id,))}
        return [p for p in (self.deltas / str(mod_id)).glob("v-*")
                if p.name not in live]


@pytest.fixture
def game(tmp_path):
    games: list[_Game] = []

    def _make(**kw) -> _Game:
        g = _Game(tmp_path, **kw)
        games.append(g)
        return g

    yield _make
    for g in games:
        g.db.close()


_X8_A = _patched(_V8_1, 300, b"VARIANT-A-0008/1")
_X8_B = _patched(_V8_1, 300, b"VARIANT-B-0008/1")
_X82_A = _patched(_V8_2, 500, b"VARIANT-A-0008/2")
_X9_A = _patched(_V9_1, 500, b"CONVERTED-0009/1")
_XML_PATCH = json.dumps({"operations": [
    {"op": "add", "xpath": "/root", "value": '<item id="added-by-mod"/>'}]}).encode()


def _variants(root: Path) -> tuple[Path, Path]:
    """Variant A edits 0008/1.paz and 0008/2.paz, variant B only 0008/1.paz."""
    a = _mod(root / "pack" / "VariantA", _edits({"0008/1.paz": _X8_A, "0008/2.paz": _X82_A}))
    b = _mod(root / "pack" / "VariantB", _edits({"0008/1.paz": _X8_B}))
    return a, b


# -- the replace ----------------------------------------------------------------

def test_a_variant_switch_drops_what_only_the_old_variant_changed(game, tmp_path):
    """The cog's folder-variant switch: import_from_folder(leaf,
    existing_mod_id=X) on an applied mod."""
    g = game()
    var_a, var_b = _variants(tmp_path)
    x = g.installed(var_a)
    assert g.live("0008/2.paz") == _X82_A and g.live("0008/1.paz") == _X8_A

    res = g.folder(var_b, existing=x)
    assert res.error is None and res.mod_id == x, res.error
    assert [r[0] for r in g.rows(x)] == ["0008/1.paz"], (
        f"the old variant's rows survived the switch: {g.rows(x)}")
    assert g.pending() == [("0008/2.paz", 0, None)]
    assert g.staging_left(x) == []
    assert len(list((g.deltas / str(x)).rglob("*.bsdiff"))) == 1, (
        "the old version's delta files were kept")

    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert g.live("0008/1.paz") == _X8_B
    assert g.live("0008/2.paz") == g.vanilla["0008/2.paz"], (
        "Apply still wrote the old variant's 0008/2.paz")
    assert g.pending() == []


@pytest.mark.parametrize("how", ["disable_then_apply", "revert"])
def test_a_replaced_mod_is_fully_undone(game, tmp_path, how):
    """Disabling the mod, or Revert, after a switch undoes the old variant's
    files as well as the new one's (the record stands in for the old rows).
    Passes before and after the fix: before it, the old rows were still
    there to undo."""
    g = game()
    var_a, var_b = _variants(tmp_path)
    x = g.installed(var_a)
    assert g.folder(var_b, existing=x).error is None
    if how == "revert":
        out = g.run("RevertWorker")
    else:
        g.sql("UPDATE mods SET enabled = 0 WHERE id = ?", (x,))
        out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    for rel in ("0008/1.paz", "0008/2.paz"):
        assert g.live(rel) == g.vanilla[rel], rel
    assert g.pending() == []


def test_an_xml_patch_is_registered_once(game, tmp_path):
    g = game()
    v1 = _mod(tmp_path / "V1", _edits({"0008/1.paz": _X8_A, "ui/menu.xml.patch": _XML_PATCH}))
    v2 = _mod(tmp_path / "V2", _edits({"0008/1.paz": _X8_B, "ui/menu.xml.patch": _XML_PATCH}))
    x = g.folder(v1).mod_id
    res = g.folder(v2, existing=x)
    assert res.error is None, res.error
    xml = g.sql("SELECT delta_path FROM mod_deltas WHERE mod_id = ? AND kind = 'xml_patch'",
                (x,))
    assert len(xml) == 1, f"the XML patch is registered {len(xml)} times"
    assert Path(xml[0][0]).read_bytes() == _XML_PATCH


def test_entry_edits_only_the_old_version_made_are_dropped(game, tmp_path):
    """The entry-level (ENTR) branch stages too. v1 edits entry a of
    0008/0.paz, v2 entry b; the overlay ends up with b only. Nothing is
    recorded: the mod still has entry rows on 0008/0.paz, and Apply
    rebuilds what that file's entries deliver from the enabled rows."""
    g = game()
    v1_paz, v1_pamt = _paz_pamt({_A: _patched(_ENTRIES[_A], 32, b"V1-EDITS-ENTRY-A"),
                                 _B: _ENTRIES[_B]})
    v2_paz, v2_pamt = _paz_pamt({_A: _ENTRIES[_A],
                                 _B: _patched(_ENTRIES[_B], 32, b"V2-EDITS-ENTRY-B")})
    x = g.installed(_mod(tmp_path / "V1", {"0008/0.paz": v1_paz, "0008/0.pamt": v1_pamt}))
    assert g.overlay_entries() == {_A}

    res = g.folder(_mod(tmp_path / "V2", {"0008/0.paz": v2_paz, "0008/0.pamt": v2_pamt}),
                   existing=x)
    assert res.error is None, res.error
    assert [(r[0], r[4]) for r in g.rows(x)] == [("0008/0.paz", _B)], g.rows(x)
    assert g.pending() == []
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert g.overlay_entries() == {_B}, "the old version's entry is still in the overlay"
    assert g.pending() == []


def test_a_standalone_folder_moves_and_the_old_one_goes(game, tmp_path):
    """v1's folder 0036 is applied; v2 ships the same entry list with other
    bytes. Classified like a fresh import, v2 gets a folder of its own
    instead of becoming patches of v1's, and the next Apply removes v1's."""
    g = game()
    v1_paz, v1_pamt = _paz_pamt({_RACE: b"RACE-VERSION-1!!" * 8})
    v2_paz, v2_pamt = _paz_pamt({_RACE: b"RACE-VERSION-2!!" * 8})
    x = g.installed(_mod(tmp_path / "V1", {"0036/0.paz": v1_paz, "0036/0.pamt": v1_pamt}))
    assert [r[0] for r in g.rows(x)] == ["0036/0.pamt", "0036/0.paz"]
    assert "0036" in g.listed()

    res = g.folder(_mod(tmp_path / "V2", {"0036/0.paz": v2_paz, "0036/0.pamt": v2_pamt}),
                   existing=x)
    assert res.error is None, res.error
    rows = g.rows(x)
    heads = {r[0].split("/", 1)[0] for r in rows}
    assert len(heads) == 1 and heads != {"0036"}, (
        f"v2 was imported onto v1's applied folder: {rows}")
    (new,) = heads
    assert all(r[1] == 1 for r in rows), rows
    assert sorted(g.pending()) == [("0036/0.pamt", 1, None), ("0036/0.paz", 1, None)]

    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert not (g.dir / "0036").exists() and "0036" not in g.listed()
    assert new in g.listed()
    assert g.live(f"{new}/0.paz") == v2_paz


def test_files_the_mod_adds_stay_new_files(game, tmp_path):
    """Once applied, the files a mod adds are on disk. Re-importing must
    still store them as new files, not diff them against the mod's own
    copies (which drops them, and the next Apply deletes them)."""
    g = game()
    files = {
        "0008/1.paz": _X8_A,
        "0040/0.paz": b"PAZ-ONLY-0040!!!" * 16,  # no 0.pamt: not standalone
        "0041/0.pamt": _paz_pamt({"gamedata/n.pabgb": b"N" * 64})[1],
        "0041/1.paz": b"ONE-PAZ-0041!!!!" * 16,  # no 0.paz
    }
    mod = _mod(tmp_path / "V1", files)
    x = g.installed(mod)
    assert all((g.dir / rel).is_file() for rel in files)
    before = g.rows(x)

    res = g.folder(mod, existing=x)
    assert res.error is None, res.error
    assert g.rows(x) == before, "the same input re-imported to different rows"
    assert g.pending() == []
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    for rel, data in files.items():
        assert g.live(rel) == data, rel


@pytest.mark.parametrize("which", ["same_input", "v2_adds_a_range"])
def test_a_range_backed_file_is_diffed_against_vanilla(game, tmp_path, which):
    """Apply keeps only a range backup (.vranges) of a large file a sparse
    delta changes, so the game file holds the mod's bytes and no full
    vanilla copy exists. Diffed against that file, the new version lost
    every range it shares with the old one once the replace dropped the
    old rows: with the same input the file was reverted to vanilla."""
    g = game(big=True)
    v1_big = _patched(_V8_3_BIG, 1000, b"V1-RANGE!!")
    x = g.installed(_mod(tmp_path / "V1", _edits({"0008/1.paz": _X8_A, "0008/3.paz": v1_big})))
    assert (g.vanilla_dir / "0008_3.paz.vranges").is_file()
    assert not (g.vanilla_dir / "0008" / "3.paz").exists()

    v2_big = v1_big if which == "same_input" else _patched(v1_big, 5000, b"V2-RANGE!!")
    res = g.folder(_mod(tmp_path / "V2", _edits({"0008/1.paz": _X8_A, "0008/3.paz": v2_big})),
                   existing=x)
    assert res.error is None, res.error
    expected = [(1000, 1010)] + ([] if which == "same_input" else [(5000, 5010)])
    assert [(r[2], r[3]) for r in g.rows(x) if r[0] == "0008/3.paz"] == expected
    assert [r[0] for r in g.rows(x)] == ["0008/1.paz"] + ["0008/3.paz"] * len(expected)
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert g.live("0008/3.paz") == v2_big


def test_a_fresh_import_onto_a_range_backed_file_is_diffed_against_vanilla(game, tmp_path):
    """The same base serves a fresh import: mod Y, imported while X's range
    is applied, stores only its own range, not one that puts vanilla bytes
    back over X's."""
    g = game(big=True)
    g.installed(_mod(tmp_path / "X", _edits({"0008/3.paz": _patched(_V8_3_BIG, 1000,
                                                                    b"X-RANGE!!!")})))
    y = g.folder(_mod(tmp_path / "Y", _edits({"0008/3.paz": _patched(_V8_3_BIG, 5000,
                                                                    b"Y-RANGE!!!")})))
    assert y.error is None, y.error
    assert [(r[0], r[2], r[3]) for r in g.rows(y.mod_id)] == [("0008/3.paz", 5000, 5010)]


# -- failures leave the installed version as it was ------------------------------

def _installed_state(g: _Game, x: int) -> tuple:
    return (g.rows(x), g.delta_files(x),
            g.sql("SELECT name, version, priority, enabled, source_path FROM mods "
                  "WHERE id = ?", (x,)),
            _tree(g.sources / str(x)), g.pending())


@pytest.mark.parametrize("where", ["second_delta", "swap"])
def test_a_failed_reimport_leaves_the_installed_version(game, tmp_path, monkeypatch, where):
    g = game()
    var_a, _var_b = _variants(tmp_path)
    x = g.installed(var_a)
    before = _installed_state(g, x)
    v2 = _mod(tmp_path / "V2", _edits({
        "0008/1.paz": _X8_B, "0008/2.paz": _patched(_V8_2, 500, b"V2-EDITS-0008/2!")}))
    if where == "second_delta":
        from cdumm.engine import import_handler as ih
        real, calls = ih.save_delta, []

        def _second_fails(data, path):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk full")
            real(data, path)
        monkeypatch.setattr(ih, "save_delta", _second_fails)
    else:
        def _swap_fails(*_a, **_k):
            raise OSError("database disk image is malformed")
        monkeypatch.setattr("cdumm.engine.pending_reverts.record_replaced_paths", _swap_fails)

    res = g.folder(v2, existing=x)
    assert res.error, "the re-import did not fail"
    assert _installed_state(g, x) == before, "the failed re-import changed the installed mod"
    assert res.error.endswith("The previously installed version is still installed."), res.error
    assert g.staging_left(x) == []
    assert not g.db.connection.in_transaction


def test_a_version_with_no_changes_keeps_the_installed_one(game, tmp_path):
    """Swapping in an empty set would uninstall the mod."""
    g = game()
    var_a, _var_b = _variants(tmp_path)
    x = g.installed(var_a)
    before = _installed_state(g, x)
    res = g.folder(_mod(tmp_path / "V2", _edits({"0008/1.paz": _V8_1})), existing=x)
    assert res.error and "still installed" in res.error, res.error
    assert res.mod_id == x
    assert _installed_state(g, x) == before


def test_a_version_whose_only_change_is_a_patch_replaces_the_installed_one(game, tmp_path):
    """v2 ships its PAZ folder unchanged (the game's own bytes, so no rows)
    and an XML patch. A fresh import of it registers the patch; the update
    must too, instead of refusing it as a version with no changes."""
    g = game()
    x = g.installed(_mod(tmp_path / "V1", _edits({"0008/1.paz": _X8_A})))
    res = g.folder(_mod(tmp_path / "V2", _edits({"0008/1.paz": _V8_1,
                                                  "ui/menu.xml.patch": _XML_PATCH})),
                   existing=x)
    assert res.error is None, res.error
    assert [(r[0], r[5]) for r in g.rows(x)] == [("ui/menu.xml", "xml_patch")], g.rows(x)
    (dp,) = g.delta_files(x)
    assert Path(dp).read_bytes() == _XML_PATCH
    assert g.pending() == [("0008/1.paz", 0, None)]
    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    assert g.live("0008/1.paz") == _V8_1


@pytest.mark.parametrize("v1_shape", ["in_place", "standalone"])
def test_a_version_of_only_patches_undoes_what_the_old_one_changed(game, tmp_path, v1_shape):
    """v2 ships an XML patch and no game files at all, so the pass finds
    nothing to match and _register_partial_patches_into_result replaces the
    mod's rows itself. What the applied v1 changed in the game must be
    recorded like any other replace. Without the record, no row names it:
    the next Apply left v1's standalone folder mounted, and put the in-place
    edit back only through its orphan safety net, which needs the full
    vanilla backup this install has."""
    g = game()
    if v1_shape == "in_place":
        v1 = _edits({"0008/1.paz": _X8_A})
    else:
        paz, pamt = _paz_pamt({_RACE: b"RACE-VERSION-1!!" * 8})
        v1 = {"0036/0.paz": paz, "0036/0.pamt": pamt}
    x = g.installed(_mod(tmp_path / "V1", v1))
    old_footprint = sorted((r[0], r[1]) for r in g.rows(x))
    old_files = list(g.delta_files(x))

    res = g.folder(_mod(tmp_path / "V2", {"ui/menu.xml.patch": _XML_PATCH}), existing=x)
    assert res.error is None and res.mod_id == x, res.error
    assert [(r[0], r[5]) for r in g.rows(x)] == [("ui/menu.xml", "xml_patch")], g.rows(x)
    assert not any(Path(p).exists() for p in old_files)
    assert sorted((fp, is_new) for fp, is_new, _ep in g.pending()) == old_footprint, (
        "the old version's changes were dropped without a record")
    assert g.sql("SELECT file_path FROM mod_vanilla_sizes WHERE mod_id = ?", (x,)) == []

    out = g.run()
    assert out.errors == [] and out.finished == 1, out.errors
    if v1_shape == "in_place":
        assert g.live("0008/1.paz") == _V8_1, "Apply left v1's in-place edit"
    else:
        assert not (g.dir / "0036").exists() and "0036" not in g.listed(), (
            "Apply left v1's standalone folder mounted")
    assert g.pending() == []


def test_a_failed_replace_by_only_patches_leaves_the_installed_version(game, tmp_path):
    """That replace records, deletes and updates in one transaction, so an
    error in its last statement rolls all of it back, and the copy it made
    for sources/<id> goes. A trigger makes the mods UPDATE fail."""
    g = game()
    x = g.installed(_mod(tmp_path / "V1", _edits({"0008/1.paz": _X8_A})))
    before = _installed_state(g, x)
    g.sql("CREATE TRIGGER fail_the_update BEFORE UPDATE ON mods WHEN NEW.name = 'V2' "
          "BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END")

    with pytest.raises(sqlite3.DatabaseError, match="disk I/O error"):
        g.folder(_mod(tmp_path / "V2", {"ui/menu.xml.patch": _XML_PATCH}), existing=x)
    assert not g.db.connection.in_transaction
    g.sql("DROP TRIGGER fail_the_update")
    assert _installed_state(g, x) == before, "the failed replace changed the installed mod"
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]


def test_the_swap_refuses_a_transaction_it_did_not_open(game, tmp_path):
    from cdumm.engine.import_handler import _StagedReplace, _swap_in_replacement
    g = game()
    x = g.folder(_variants(tmp_path)[0]).mod_id
    staged = _StagedReplace(g.deltas, x)
    staged.add_row("0008/1.paz", staged.dir / "d.bsdiff", 0, 1)
    g.db.connection.execute("UPDATE mods SET notes = 'half-done' WHERE id = ?", (x,))
    with pytest.raises(RuntimeError, match="uncommitted"):
        _swap_in_replacement(g.db, staged, None)
    g.db.connection.rollback()
    staged.discard()
    assert not staged.dir.exists()


# -- what the mods row keeps ----------------------------------------------------

def test_the_mod_keeps_its_row_and_the_next_apply_runs(game, tmp_path):
    """Same id, priority, enabled state and config; the skip badge and the
    stored apply fingerprint are reset, and modinfo metadata is updated."""
    g = game()
    var_a, var_b = _variants(tmp_path)
    x = g.installed(var_a)
    g.sql("UPDATE mods SET priority = 7, last_apply_skipped_count = 3, "
          "last_apply_skip_summary = 'x' WHERE id = ?", (x,))
    g.sql("INSERT INTO mod_config (mod_id, selected_labels) VALUES (?, '[\"B\"]')", (x,))
    assert (g.cdmods / ".apply_fingerprint").is_file()
    (var_b / "modinfo.json").write_text(json.dumps({"name": "Var", "version": "2.0"}),
                                        encoding="utf-8")

    assert g.folder(var_b, existing=x).error is None
    assert g.sql("SELECT id, priority, enabled, version, last_apply_skipped_count, "
                 "last_apply_skip_summary FROM mods") == [(x, 7, 1, "2.0", 0, None)]
    assert g.sql("SELECT selected_labels FROM mod_config WHERE mod_id = ?", (x,)) == [('["B"]',)]
    assert not (g.cdmods / ".apply_fingerprint").exists(), (
        "the next Apply could skip as 'Already up to date'")


# -- sources/<id> -----------------------------------------------------------------

def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)
    return path


def test_an_update_refreshes_the_source_and_recovery_keeps_it(game, tmp_path):
    """Click To Update (import_from_zip with the prebound id), then Start
    Recovery / Reimport from source (worker_process._run_reimport_batch
    over sources/<id>), which must rebuild the update, not v1."""
    from cdumm import worker_process
    from cdumm.engine.delta_engine import apply_delta_from_file
    g = game()
    x = g.zipped(_zip(tmp_path / "Cool-v1.zip", _edits({"0008/1.paz": _X8_A}))).mod_id
    src = g.sources / str(x)
    assert (src / "0008" / "1.paz").read_bytes() == _X8_A

    assert g.zipped(_zip(tmp_path / "Cool-v2.zip", _edits({"0008/1.paz": _X8_B})),
                    existing=x).error is None
    assert (src / "0008" / "1.paz").read_bytes() == _X8_B, (
        "sources/<id> still holds the old version")
    assert Path(g.sql("SELECT source_path FROM mods WHERE id = ?", (x,))[0][0]) == src
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]

    before = _tree(src)
    paths = tmp_path / "reimport.txt"
    paths.write_text(f"{x}\t{src}\n", encoding="utf-8")
    worker_process._run_reimport_batch(str(paths), str(g.dir), str(g.db_path),
                                       str(g.deltas))
    assert _tree(src) == before, "Reimport from source changed its own input"
    (dp,) = {r[0] for r in g.sql("SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (x,))}
    assert apply_delta_from_file(_V8_1, Path(dp)) == _X8_B, "recovery rolled the update back"


def _v2(shape: str) -> dict[str, bytes]:
    """An update of a mod whose v1 edits 0008/1.paz (_X8_A): another edit,
    which goes through the swap, or only an XML patch, which
    _register_partial_patches_into_result replaces the mod with."""
    if shape == "only_patches":
        return {"ui/menu.xml.patch": _XML_PATCH}
    return _edits({"0008/1.paz": _X8_B})


def _has_v2(g: _Game, x: int, shape: str) -> bool:
    if shape == "only_patches":
        return [(r[0], r[5]) for r in g.rows(x)] == [("ui/menu.xml", "xml_patch")]
    from cdumm.engine.delta_engine import apply_delta_from_file
    (dp,) = g.delta_files(x)
    return apply_delta_from_file(_V8_1, Path(dp)) == _X8_B


@pytest.mark.parametrize("via", ["folder", "zip"])
def test_an_update_of_only_patches_refreshes_the_source(game, tmp_path, via):
    """v1 is a PAZ-layout mod, so sources/<id> holds it. v2 is only an XML
    patch, so _register_partial_patches_into_result replaces the mod, not
    the swap. That replace left v1 in sources/<id>, and the next Reimport
    from source or Start Recovery rebuilt v1's 0008/1.paz row and dropped
    the patch."""
    from cdumm import worker_process
    g = game()
    v1 = _edits({"0008/1.paz": _X8_A})
    if via == "folder":
        x = g.folder(_mod(tmp_path / "Cool-v1", v1)).mod_id
        res = g.folder(_mod(tmp_path / "Cool-v2", _v2("only_patches")), existing=x)
    else:
        x = g.zipped(_zip(tmp_path / "Cool-v1.zip", v1)).mod_id
        res = g.zipped(_zip(tmp_path / "Cool-v2.zip", _v2("only_patches")), existing=x)
    src = g.sources / str(x)
    patch_only = {str(Path("ui/menu.xml.patch")): _XML_PATCH}
    assert res.error is None and res.info is None, (res.error, res.info)
    assert _has_v2(g, x, "only_patches"), g.rows(x)
    assert _tree(src) == patch_only, "sources/<id> still holds the old version"
    assert Path(g.sql("SELECT source_path FROM mods WHERE id = ?", (x,))[0][0]) == src
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]

    paths = tmp_path / "reimport.txt"
    paths.write_text(f"{x}\t{src}\n", encoding="utf-8")
    worker_process._run_reimport_batch(str(paths), str(g.dir), str(g.db_path),
                                       str(g.deltas))
    assert _tree(src) == patch_only, "Reimport from source changed its own input"
    assert _has_v2(g, x, "only_patches"), (
        f"Reimport from source rolled the update back: {g.rows(x)}")


@pytest.mark.parametrize("v2", ["edit", "only_patches"])
def test_a_failed_source_copy_does_not_stop_the_update(game, tmp_path, monkeypatch, v2):
    """The copy for sources/<id> is best effort, as a fresh import's
    archive step is: when it fails (a full disk, a path too long), the
    update is installed, sources/<id> keeps the old version and the result
    says so."""
    g = game()
    x = g.zipped(_zip(tmp_path / "Cool-v1.zip", _edits({"0008/1.paz": _X8_A}))).mod_id
    before = _tree(g.sources / str(x))
    real = shutil.copytree

    def _copy_fails(src, dst, *a, **k):
        if Path(dst).parent == g.sources and Path(dst).name.startswith("."):
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(shutil, "copytree", _copy_fails)

    res = g.zipped(_zip(tmp_path / "Cool-v2.zip", _v2(v2)), existing=x)
    assert res.error is None, res.error
    assert "Reimport from source" in (res.info or ""), res.info
    assert _has_v2(g, x, v2), g.rows(x)
    assert _tree(g.sources / str(x)) == before
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]
    assert g.staging_left(x) == []


@pytest.mark.parametrize("v2", ["edit", "only_patches"])
@pytest.mark.parametrize("step", ["move_aside", "move_in"])
def test_a_failed_source_move_is_reported_too(game, tmp_path, monkeypatch, step, v2):
    """After the replace's commit the new copy is moved into sources/<id>.
    On Windows that rename fails while a file there is held open (an
    antivirus scan, an Explorer preview). The update stays installed,
    sources/<id> keeps the old version, and the result says so, as for a
    failed copy."""
    g = game()
    x = g.zipped(_zip(tmp_path / "Cool-v1.zip", _edits({"0008/1.paz": _X8_A}))).mod_id
    src = g.sources / str(x)
    before = _tree(src)
    real = os.replace

    def _held_open(a, b, *args, **kw):
        a, b = Path(a), Path(b)
        if ((step == "move_aside" and a == src)
                or (step == "move_in" and b == src and not a.name.endswith("-old"))):
            raise PermissionError(13, "The process cannot access the file because "
                                      "it is being used by another process", str(a))
        return real(a, b, *args, **kw)
    monkeypatch.setattr(os, "replace", _held_open)

    res = g.zipped(_zip(tmp_path / "Cool-v2.zip", _v2(v2)), existing=x)
    assert res.error is None, res.error
    assert "Reimport from source" in (res.info or ""), (
        f"the result doesn't say sources/<id> still holds the old version: {res.info!r}")
    assert _has_v2(g, x, v2), g.rows(x)
    assert _tree(src) == before
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]


def test_an_update_through_the_raw_file_lookup_refreshes_the_source(game, tmp_path):
    """v1 is a PAZ-layout mod, so sources/<id> holds it. v2 ships its edit
    as a raw file at the entry's inner path, which only the raw-file PAMT
    lookup matches. The update must refresh sources/<id> like any other,
    or the next Reimport from source or Start Recovery rebuilds v1."""
    from cdumm import worker_process
    g = game()
    x = g.folder(_mod(tmp_path / "Cool-v1", _edits({"0008/1.paz": _X8_A}))).mod_id
    src = g.sources / str(x)
    assert (src / "0008" / "1.paz").read_bytes() == _X8_A
    raw = _patched(_ENTRIES[_A], 32, b"V2-RAW-ENTRY-A!!")

    res = g.folder(_mod(tmp_path / "Cool-v2", {_A: raw}), existing=x)
    assert res.error is None, res.error
    assert [(r[0], r[4]) for r in g.rows(x)] == [("0008/0.paz", _A)], g.rows(x)
    assert _tree(src) == {str(Path(_A)): raw}, "sources/<id> still holds the old version"
    assert Path(g.sql("SELECT source_path FROM mods WHERE id = ?", (x,))[0][0]) == src

    paths = tmp_path / "reimport.txt"
    paths.write_text(f"{x}\t{src}\n", encoding="utf-8")
    worker_process._run_reimport_batch(str(paths), str(g.dir), str(g.db_path),
                                       str(g.deltas))
    assert [(r[0], r[4]) for r in g.rows(x)] == [("0008/0.paz", _A)], (
        f"Reimport from source rolled the update back: {g.rows(x)}")


@pytest.mark.parametrize("v2", ["edit", "only_patches"])
def test_a_configurable_mods_source_is_left_to_the_gui(game, tmp_path, v2):
    """The cog keeps a configurable mod's variant pack through source_path,
    so an update leaves sources/<id> alone (passes before and after)."""
    g = game()
    x = g.zipped(_zip(tmp_path / "Pack-v1.zip", _edits({"0008/1.paz": _X8_A}))).mod_id
    g.sql("UPDATE mods SET configurable = 1 WHERE id = ?", (x,))
    before = _tree(g.sources / str(x))
    assert g.zipped(_zip(tmp_path / "Pack-v2.zip", _v2(v2)), existing=x).error is None
    assert _has_v2(g, x, v2), g.rows(x)
    assert _tree(g.sources / str(x)) == before


# -- after the swap -----------------------------------------------------------------

def test_the_cleanup_reads_mod_deltas_once(game, tmp_path, monkeypatch):
    """mod_deltas has no index on delta_path, and the cleanup used to look
    each old delta file up in it: a scan of the whole table per file, which
    for a texture pack in a large library took minutes. It reads the table
    once, keeps the files a row still names, and invalidates the apply
    fingerprint before the deletes."""
    from cdumm.engine import import_handler as ih
    g = game()
    x = g.folder(_variants(tmp_path)[0]).mod_id
    named = {dp for (dp,) in g.sql(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (x,))}
    old = set()
    for i in range(50):
        p = g.deltas / str(x) / f"old{i}.bsdiff"
        p.write_bytes(b"old")
        old.add(str(p))
    left_at_invalidate = []
    monkeypatch.setattr(
        "cdumm.engine.apply_engine.invalidate_apply_fingerprint",
        lambda *_a, **_k: left_at_invalidate.append(sum(Path(p).exists() for p in old)))
    staged = ih._StagedReplace(g.deltas, x)
    statements: list[str] = []
    g.db.connection.set_trace_callback(statements.append)
    try:
        ih._after_replacement(g.db, staged, g.dir, None, old | named)
    finally:
        g.db.connection.set_trace_callback(None)
        staged.discard()
    assert not any(Path(p).exists() for p in old)
    assert all(Path(p).exists() for p in named), "a delta file a row names was deleted"
    reads = [s for s in statements if "mod_deltas" in s]
    assert len(reads) == 1, f"{len(reads)} queries on mod_deltas for 52 old files"
    assert left_at_invalidate == [50], "the fingerprint was invalidated after the deletes"


@pytest.mark.parametrize("v2", ["new_folder", "only_patches"])
def test_an_update_deletes_the_old_versions_read_only_copies(game, tmp_path, v2):
    """v1 is a standalone folder whose files are read-only, so are its
    copies in deltas/<id> and sources/<id>. The replace's deletes skipped
    them: the old 0036/0.paz copy stayed in deltas/<id> for good (no row
    names it, and the startup sweep removes only folders), and the old
    source folder stayed next to sources/<id> until the next launch."""
    g = game()
    paz, pamt = _paz_pamt({_RACE: b"RACE-VERSION-1!!" * 8})
    x = g.folder(_read_only(_mod(tmp_path / "V1", {"0036/0.paz": paz,
                                                    "0036/0.pamt": pamt}))).mod_id
    old = list(g.delta_files(x))
    if os.name == "nt":
        assert any(not os.access(p, os.W_OK) for p in old), "copy2 dropped the attribute"
    if v2 == "new_folder":
        paz, pamt = _paz_pamt({_RACE: b"RACE-VERSION-2!!" * 8})
        files = {"0036/0.paz": paz, "0036/0.pamt": pamt}
    else:
        files = _v2("only_patches")

    res = g.folder(_mod(tmp_path / "V2", files), existing=x)
    assert res.error is None and res.info is None, (res.error, res.info)
    new = set(g.delta_files(x))
    assert [p for p in old if p not in new and Path(p).exists()] == [], (
        "the old version's copies are still in deltas/<id>")
    assert sorted(p.name for p in g.sources.iterdir()) == [str(x)]


def test_a_discarded_staged_version_goes_with_its_read_only_files(game, tmp_path):
    """A failed re-import discards its staged folder, read-only copies
    included; they used to keep it, and the folder with them."""
    from cdumm.engine.import_handler import _StagedReplace
    g = game()
    staged = _StagedReplace(g.deltas, 1)
    copy = staged.dir / "0036_0.paz.newfile"
    copy.write_bytes(b"NEW-FILE")
    os.chmod(copy, stat.S_IREAD)
    staged.discard()
    assert not staged.dir.exists()


# -- crash leftovers ----------------------------------------------------------------

@pytest.mark.parametrize("read_only", [False, True])
def test_startup_removes_a_staged_version_no_row_points_into(game, tmp_path, read_only):
    """A crash before the swap's commit leaves deltas/<id>/v-*/ behind,
    with read-only copies in it if the mod's files were read-only."""
    from cdumm.engine.mod_manager import ModManager
    g = game()
    x = g.folder(_variants(tmp_path)[0]).mod_id
    crashed = g.deltas / str(x) / "v-crashed"
    crashed.mkdir()
    (crashed / "0008_1.paz.bsdiff").write_bytes(b"half")
    if read_only:
        os.chmod(crashed / "0008_1.paz.bsdiff", stat.S_IREAD)
    live = g.deltas / str(x) / "v-live"
    live.mkdir()
    (live / "0008_2.paz.bsdiff").write_bytes(b"live")
    g.sql("UPDATE mod_deltas SET delta_path = ? WHERE mod_id = ? AND file_path = '0008/2.paz'",
          (str(live / "0008_2.paz.bsdiff"), x))
    ModManager(g.db, g.deltas).cleanup_orphaned_deltas()
    assert not crashed.exists()
    assert live.is_dir()


# -- what is not a replace ---------------------------------------------------------

def test_the_loose_pass_adds_to_the_replaced_version(game, tmp_path, monkeypatch):
    """A mixed mod (a standalone folder plus loose files) imports its loose
    files in a second pass onto the same row. That pass appends after the
    first pass's swap instead of replacing it. convert_to_paz_mod is stood
    in for, so the pass gets a known converted folder."""
    from cdumm.engine import crimson_browser_handler as cbh
    g = game()

    def _converted(_manifest, _game_dir, out_dir, **_kw):
        return _mod(Path(out_dir), {"0009/1.paz": _X9_A})
    monkeypatch.setattr(cbh, "convert_to_paz_mod", _converted)

    def _mixed(name: str, race: bytes) -> Path:
        paz, pamt = _paz_pamt({_RACE: race})
        return _mod(tmp_path / name, {"0036/0.paz": paz, "0036/0.pamt": pamt,
                                      "ui/look.xml": b"<look/>"})

    x = g.installed(_mixed("V1", b"RACE-VERSION-1!!" * 8))
    assert {r[0] for r in g.rows(x)} == {"0036/0.paz", "0036/0.pamt", "0009/1.paz"}
    res = g.folder(_mixed("V2", b"RACE-VERSION-2!!" * 8), existing=x)
    assert res.error is None, res.error
    rows = g.rows(x)
    assert [r[0] for r in rows if r[0] == "0009/1.paz"] == ["0009/1.paz"], (
        f"the loose pass's rows were lost or doubled: {rows}")
    folders = {r[0].split("/", 1)[0] for r in rows if r[1]}
    assert len(folders) == 1 and folders != {"0036"}, rows
