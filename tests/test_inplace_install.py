"""Experimental in-place install on signed (2.04+) games (#458).

Every test builds a small synthetic game in ``tmp_path``: a 2.04-layout
``meta/0.papgt`` (so ``game_uses_signed_index`` is True), a ``0.paver``,
and a ``0008`` folder whose compact ``0.pamt`` indexes two ``.paz``
files holding raw, LZ4, ChaCha20 and DDS entries. No game install is
read. Apply and Revert run through ``ApplyWorker`` / ``RevertWorker``
with a JSON (v2 byte patch) mod in a real ``cdumm.db``.
"""
from __future__ import annotations

import hashlib
import json
import random
import struct
import zlib
from pathlib import Path

import lz4.block as lzb
import pytest

from cdumm.archive.hashlittle import hashlittle
from cdumm.archive.papgt_manager import SIGNED_INDEX_MESSAGE
from cdumm.archive.paz_crypto import encrypt
from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import inplace_install as ip
from cdumm.engine.snapshot_manager import hash_file
from cdumm.storage.config import Config
from cdumm.storage.database import Database

FIXTURES = Path(__file__).parent / "fixtures" / "vanilla_b26949954"


# ── synthetic game ───────────────────────────────────────────────────

def _compact_papgt(names=("0000", "0008")) -> bytes:
    table = b"".join(n.encode() + b"\0" for n in names)
    entries = b"".join(struct.pack("<3I", 0x7FFF00, i * 5, 0x1234 + i)
                       for i, n in enumerate(names))
    return (struct.pack("<I", 0x02271681) + entries
            + struct.pack("<I", len(table)) + table + bytes(64))


def _compact_pamt(paz_files: list[bytes], files: list[tuple]) -> bytes:
    """files: (stem, ext, paz_index, offset, comp, orig, byte2)."""
    folder = b"\0\x08gamedata"
    nodes = b""
    refs = []
    for stem, *_ in files:
        refs.append(len(nodes))
        nodes += b"\0" + bytes([len(stem)]) + stem.encode()
    exts = [""]
    for _stem, ext, *_ in files:
        if ext not in exts:
            exts.append(ext)
    ext_data = b"".join(e.encode() + b"\0" for e in exts)
    out = struct.pack("<4I", 0, len(paz_files), 0x610E0232, 0)
    for i, paz in enumerate(paz_files):
        out += struct.pack("<2I", hashlittle(paz, 0xC5EDE), len(paz))
        if i < len(paz_files) - 1:
            out += struct.pack("<I", 0)
    out += struct.pack("<I", len(folder)) + folder
    out += struct.pack("<I", len(nodes)) + nodes
    out += struct.pack("<I", 0)                       # folder records
    out += struct.pack("<I", len(files))
    for ref, (_s, ext, paz_index, off, comp, orig, byte2) in zip(refs, files):
        flags = paz_index | (byte2 << 16) | (exts.index(ext) << 24)
        out += struct.pack("<5I", ref, off, comp, orig, flags)
    out += struct.pack("<I", len(ext_data)) + ext_data
    return out


def _text(seed: int, n: int) -> bytes:
    rng = random.Random(seed)
    words = ["<Item", " key=\"", "Sword", "Shield", "\"/>\n", "Potion",
             " count=\"", "12", "300", " name=\"", "Region_"]
    s = ""
    while len(s) < n:
        s += rng.choice(words)
    return s[:n].encode()


# name -> (stem, ext, paz_index, byte2, body)
def _bodies() -> dict:
    region = zlib.decompress((FIXTURES / "regioninfo.pabgb.zlib").read_bytes())
    return {
        "raw": ("notes", ".bin", 0, 0x00, _text(1, 3000)),
        # Real LZ4-able bytes under a name that isn't a data table: the
        # in-place route refuses byte patches into a game 2.06 table
        # (tests/test_inplace_byte_patch_guard.py).
        "lz4": ("regionblob", ".bin", 1, 0x02, region),
        "xml": ("menu", ".xml", 1, 0x32, _text(2, 9000)),
        "paloc": ("strings", ".paloc", 0, 0x30, _text(3, 4000)),
        "dds": ("icon", ".dds", 0, 0x01, bytes(256)),
    }


def _stored(kind: str, stem: str, ext: str, byte2: int, body: bytes) -> bytes:
    data = body
    if byte2 & 0x0F == 2:
        data = lzb.compress(body, store_size=False)
    if byte2 >> 4 == 3:
        data = encrypt(data, stem + ext)
    return data


class Game:
    def __init__(self, root: Path, extra: dict | None = None) -> None:
        self.dir = root / "game"
        self.cdmods = self.dir / "CDMods"
        self.db_path = self.cdmods / "cdumm.db"
        self.bodies = _bodies()
        self.bodies.update(extra or {})
        paz = [bytearray(b"PAZ0" * 4), bytearray(b"PAZ1" * 4)]
        files = []
        self.where = {}
        for kind, (stem, ext, idx, byte2, body) in self.bodies.items():
            stored = _stored(kind, stem, ext, byte2, body)
            off = len(paz[idx])
            paz[idx] += stored
            paz[idx] += bytes((-len(paz[idx])) % 16)
            files.append((stem, ext, idx, off, len(stored), len(body), byte2))
            self.where[kind] = (idx, off, len(stored))
        (self.dir / "meta").mkdir(parents=True)
        (self.dir / "meta" / "0.papgt").write_bytes(_compact_papgt())
        (self.dir / "meta" / "0.paver").write_bytes(b"PAVR" + bytes(24))
        (self.dir / "0000").mkdir()
        (self.dir / "0000" / "0.pamt").write_bytes(_compact_pamt([b""], []))
        d8 = self.dir / "0008"
        d8.mkdir()
        for i, p in enumerate(paz):
            (d8 / f"{i}.paz").write_bytes(bytes(p))
        (d8 / "0.pamt").write_bytes(_compact_pamt([bytes(p) for p in paz],
                                                  files))
        (self.cdmods / "vanilla").mkdir(parents=True)
        self.pristine = self.hashes()

    def path(self, kind: str) -> str:
        stem, ext, *_ = self.bodies[kind]
        return f"gamedata/{stem}{ext}"

    def hashes(self) -> dict[str, str]:
        out = {}
        for p in sorted(self.dir.rglob("*")):
            if p.is_file() and "CDMods" not in p.parts:
                out[p.relative_to(self.dir).as_posix()] = hashlib.sha256(
                    p.read_bytes()).hexdigest()
        return out

    def db(self, *, setting: str | None = "true") -> Database:
        db = Database(self.db_path)
        db.initialize()
        if setting is not None:
            Config(db).set(ip.SETTING_KEY, setting)
        rows = []
        for rel in ["meta/0.papgt", "0008/0.pamt", "0008/0.paz", "0008/1.paz"]:
            h, size = hash_file(self.dir / rel)
            rows.append((rel, h, size))
        db.connection.executemany(
            "INSERT OR REPLACE INTO snapshots (file_path, file_hash, "
            "file_size) VALUES (?, ?, ?)", rows)
        db.connection.commit()
        return db

    def add_mod(self, db: Database, name: str, patches: dict[str, list],
                enabled: bool = True, priority: int = 1) -> int:
        src = self.cdmods / f"{name}.json"
        src.write_text(json.dumps({"name": name, "patches": [
            {"game_file": self.path(kind), "changes": changes}
            for kind, changes in patches.items()]}), encoding="utf-8")
        cur = db.connection.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority, "
            "json_source) VALUES (?, 'paz', ?, ?, ?)",
            (name, int(enabled), priority, str(src)))
        db.connection.commit()
        return cur.lastrowid

    def change(self, kind: str, offset: int, new: bytes) -> dict:
        body = self.bodies[kind][4]
        return {"offset": offset,
                "original": body[offset:offset + len(new)].hex(),
                "patched": new.hex()}

    def read_entry(self, kind: str) -> bytes:
        from cdumm.engine.json_patch_handler import _extract_from_paz
        entries = parse_pamt(str(self.dir / "0008" / "0.pamt"),
                             paz_dir=str(self.dir / "0008"))
        e = next(x for x in entries if x.path == self.path(kind))
        return _extract_from_paz(e)


def _run(worker_cls, game: Game):
    w = worker_cls(game.dir, game.cdmods / "vanilla", game.db_path)
    errors: list[str] = []
    warnings: list[str] = []
    done: list[bool] = []
    w.error_occurred.connect(errors.append)
    w.warning.connect(warnings.append)
    w.finished.connect(lambda: done.append(True))
    w.run()
    return errors, warnings, bool(done)


def _apply(game):
    from cdumm.engine.apply_engine import ApplyWorker
    return _run(ApplyWorker, game)


def _revert(game):
    from cdumm.engine.apply_engine import RevertWorker
    return _run(RevertWorker, game)


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    from cdumm.engine import json_patch_handler as jph
    jph._pamt_index_cache.clear()
    return Game(tmp_path)


def _ranges_changed(game: Game) -> dict[str, list[tuple[int, int]]]:
    """Byte spans that differ from the pristine .paz files."""
    out = {}
    for i in (0, 1):
        rel = f"0008/{i}.paz"
        now = (game.dir / rel).read_bytes()
        if hashlib.sha256(now).hexdigest() == game.pristine[rel]:
            continue
        out[rel] = now
    return out


# ── setting ──────────────────────────────────────────────────────────

def test_setting_reads_off_without_creating_a_database(tmp_path):
    db_path = tmp_path / "cdumm.db"
    assert ip.setting_enabled_in_db(db_path) is False
    assert not db_path.exists()
    db = Database(db_path)
    db.initialize()
    assert ip.setting_enabled_in_db(db_path) is False
    Config(db).set(ip.SETTING_KEY, "false")
    assert ip.setting_enabled_in_db(db_path) is False
    Config(db).set(ip.SETTING_KEY, "true")
    assert ip.setting_enabled_in_db(db_path) is True
    db.close()


@pytest.mark.parametrize("setting", [None, "false"])
def test_setting_off_keeps_todays_refusal(game, setting):
    db = game.db(setting=setting)
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"ZZZZ")]})
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [SIGNED_INDEX_MESSAGE]
    assert not done
    errors, _w, _d = _revert(game)
    assert errors == [SIGNED_INDEX_MESSAGE]
    assert game.hashes() == game.pristine
    assert not (game.cdmods / "inplace").exists()


def test_the_refusal_names_the_setting():
    assert "in place (experimental)" in SIGNED_INDEX_MESSAGE
    assert "untested" in SIGNED_INDEX_MESSAGE


# ── apply / revert ──────────────────────────────────────────────────

def test_apply_then_revert_is_byte_exact(game):
    db = game.db()
    game.add_mod(db, "m", {
        "raw": [game.change("raw", 100, b"ABCD")],
        "lz4": [game.change("lz4", 4000, b"\x07\x00\x00\x00")],
        "xml": [game.change("xml", 500, b"Axe!!!")],
        "paloc": [game.change("paloc", 2000, b"Hello")],
    })
    db.close()
    tree = _tree(game)
    errors, _w, done = _apply(game)
    assert errors == [] and done
    # Nothing new in the game folder, not even an empty staging folder.
    assert _tree(game) == tree

    now = game.hashes()
    # Index files untouched; only the two .paz files differ.
    changed = {k for k in now if now[k] != game.pristine[k]}
    assert changed == {"0008/0.paz", "0008/1.paz"}
    # Every byte that changed lies inside a modded entry's range.
    for rel, data in _ranges_changed(game).items():
        idx = int(rel[5])
        spans = [(off, off + size) for kind, (i, off, size)
                 in game.where.items() if i == idx and kind != "dds"]
        pristine_paz = _pristine_paz(game, idx)
        assert len(data) == len(pristine_paz)
        for pos in (j for j in range(len(data)) if data[j] != pristine_paz[j]):
            assert any(a <= pos < b for a, b in spans), (rel, pos)
    # CDUMM's own reader reads the intended bytes back.
    for kind, off, new in (("raw", 100, b"ABCD"),
                           ("lz4", 4000, b"\x07\x00\x00\x00"),
                           ("xml", 500, b"Axe!!!"), ("paloc", 2000, b"Hello")):
        body = bytearray(game.bodies[kind][4])
        body[off:off + len(new)] = new
        assert game.read_entry(kind) == bytes(body), kind
    assert ip.post_apply_issues(game.dir, game.cdmods) == []
    assert ip.journal_status(game.dir, game.cdmods)["patched"] == 4

    errors, _w, done = _revert(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def _tree(game: Game) -> set[str]:
    """Every file and folder in the game folder, CDMods aside."""
    return {p.relative_to(game.dir).as_posix() for p in game.dir.rglob("*")
            if "CDMods" not in p.relative_to(game.dir).parts}


def test_the_in_place_apply_stages_under_cdmods(game, monkeypatch):
    """The staging folder is removed when the Apply ends, so checking the
    tree afterwards can't see where it was: record it while it exists."""
    from cdumm.engine import apply_engine as ae
    seen = []
    real = ae.TransactionalIO

    def spy(game_dir, staging_dir, *a, **kw):
        seen.append((Path(staging_dir), Path(staging_dir).exists()))
        return real(game_dir, staging_dir, *a, **kw)
    monkeypatch.setattr(ae, "TransactionalIO", spy)
    db = game.db()
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"AAAA")]})
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert len(seen) == 1
    staging, existed = seen[0]
    assert existed
    assert game.cdmods in staging.parents
    assert not (game.dir / ".cdumm_staging").exists()


@pytest.mark.parametrize("staged,pamt_updates", [
    (["0008/0.paz"], {}),
    ([], {"0008": [{"entry": "x"}]}),
])
def test_whole_file_and_index_outputs_refuse_the_in_place_apply(
        game, staged, pamt_updates):
    """The overlay route's other outputs (a whole file staged in the
    transaction, a PAMT entry update) have no in-place form: they must
    refuse, not be dropped while the Apply reports success."""
    from cdumm.engine.apply_engine import ApplyWorker
    w = ApplyWorker(game.dir, game.cdmods / "vanilla", game.db_path)
    w._db = game.db()
    w._inplace_root = game.cdmods
    w._pamt_entry_updates = pamt_updates
    body = bytearray(game.bodies["raw"][4])
    body[10:14] = b"AAAA"
    w._overlay_entries = [(bytes(body), {"pamt_dir": "0008",
                                         "entry_path": game.path("raw")})]

    class Txn:
        def staged_files(self):
            return staged
    errors, done = [], []
    w.error_occurred.connect(errors.append)
    w.finished.connect(lambda: done.append(True))
    w._inplace_commit(Txn(), "fp")
    w._db.close()
    assert not done and len(errors) == 1
    assert "no game file was changed" in errors[0]
    assert ("whole file" if staged else "changes the archive index") in errors[0]
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def _pristine_paz(game: Game, idx: int) -> bytes:
    # Rebuild the pristine .paz the same way the fixture did.
    paz = bytearray(f"PAZ{idx}".encode() * 4)
    for kind, (stem, ext, i, byte2, body) in game.bodies.items():
        if i != idx:
            continue
        paz += _stored(kind, stem, ext, byte2, body)
        paz += bytes((-len(paz)) % 16)
    assert hashlib.sha256(paz).hexdigest() == game.pristine[f"0008/{idx}.paz"]
    return bytes(paz)


def test_reapply_with_a_changed_mod_set_restores_first(game):
    db = game.db()
    a = game.add_mod(db, "a", {"raw": [game.change("raw", 10, b"AAAA")]})
    game.add_mod(db, "b", {"lz4": [game.change("lz4", 64, b"\x09\x00")]},
                 enabled=False)
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("raw")[10:14] == b"AAAA"

    db = Database(game.db_path)
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 0 WHERE id = ?", (a,))
    db.connection.execute("UPDATE mods SET enabled = 1 WHERE id != ?", (a,))
    db.connection.commit()
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("raw") == game.bodies["raw"][4]
    assert game.read_entry("lz4")[64:66] == b"\x09\x00"
    st = ip.journal_status(game.dir, game.cdmods)
    assert (st["entries"], st["patched"]) == (1, 1)

    # Disabling everything is an Apply that puts the game back.
    db = Database(game.db_path)
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 0")
    db.connection.commit()
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def _swap_mods(game) -> None:
    db = Database(game.db_path)
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 1 - enabled")
    db.connection.commit()
    db.close()


def _two_mods(game) -> None:
    db = game.db()
    game.add_mod(db, "a", {"raw": [game.change("raw", 10, b"AAAA")]})
    game.add_mod(db, "b", {"lz4": [game.change("lz4", 64, b"\x09\x00")]},
                 enabled=False)
    db.close()
    assert _apply(game)[0] == []
    _swap_mods(game)                 # the next Apply reverts a, then writes b


def test_a_failed_check_after_writing_does_not_claim_an_unmodded_game(
        game, monkeypatch):
    _two_mods(game)
    monkeypatch.setattr(ip, "post_apply_issues",
                        lambda g, c: [("in-place", "x reads as foreign")])
    errors, _w, done = _apply(game)
    assert not done
    assert "now unmodded" not in errors[0]
    assert "still on record" in errors[0]
    st = ip.journal_status(game.dir, game.cdmods)
    assert st["state"] == ip.APPLIED and st["patched"] == 1


def test_a_refusal_before_writing_after_a_revert_says_unmodded(
        game, monkeypatch):
    _two_mods(game)
    # revert_all and apply_writes both probe; let the revert through.
    calls = {"n": 0}

    def running():
        calls["n"] += 1
        return calls["n"] > 1
    monkeypatch.setattr(ip, "_game_running", running)
    errors, _w, done = _apply(game)
    assert not done
    assert "is running" in errors[0] and "now unmodded" in errors[0]
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_apply_twice_unchanged_is_a_no_op(game):
    db = game.db()
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"AAAA")]})
    db.close()
    assert _apply(game)[0] == []
    after_first = game.hashes()
    journal = (game.cdmods / "inplace" / "journal.json").read_bytes()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert game.hashes() == after_first
    assert (game.cdmods / "inplace" / "journal.json").read_bytes() == journal


def test_a_variant_switch_in_the_cog_is_not_skipped(game):
    """The cog's variant switch (update_variant_selection) rewrites the
    mod's merged.json at the same path. The next in-place Apply must
    write the new variant, not stop at "Already up to date!"."""
    from cdumm.engine.variant_handler import import_multi_variant, update_variant_selection
    drop = game.dir.parent / "drop"
    drop.mkdir()
    presets = []
    for name, new in (("A", b"AAAA"), ("B", b"BBBB")):
        payload = {"name": "m", "patches": [{
            "game_file": game.path("raw"),
            "changes": [game.change("raw", 10, new)]}]}
        p = drop / f"{name}.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        presets.append((p, payload))
    mods_dir = game.cdmods / "mods"
    mods_dir.mkdir(parents=True)
    db = game.db()
    mod_id = import_multi_variant(
        presets=presets, source=drop / "m.zip", game_dir=game.dir,
        mods_dir=mods_dir, db=db,
        initial_selection={presets[0][0]})["mod_id"]
    db.connection.execute("UPDATE mods SET enabled = 1 WHERE id = ?",
                          (mod_id,))
    db.connection.commit()
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("raw")[10:14] == b"AAAA"

    db = Database(game.db_path)
    db.initialize()
    variants = json.loads(db.connection.execute(
        "SELECT variants FROM mods WHERE id = ?", (mod_id,)).fetchone()[0])
    update_variant_selection(
        mod_id, [{**v, "enabled": v["filename"] == "B.json"}
                 for v in variants], mods_dir, db)
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert game.read_entry("raw")[10:14] == b"BBBB", (
        "the in-place Apply after the variant switch kept variant A")


# ── refusals: nothing written ───────────────────────────────────────

def test_a_size_change_is_refused(game):
    body = game.bodies["raw"][4]
    with pytest.raises(ip.InplaceRefused, match="changes the file's size"):
        ip.plan_writes(game.dir, [(body + b"x", {
            "pamt_dir": "0008", "entry_path": game.path("raw")})])


def test_one_refused_entry_refuses_the_whole_apply(game):
    db = game.db()
    game.add_mod(db, "m", {
        "raw": [game.change("raw", 10, b"AAAA")],
        "dds": [game.change("dds", 200, b"\x01\x02")],
    })
    db.close()
    errors, _w, done = _apply(game)
    assert not done
    assert len(errors) == 1 and ".dds" in errors[0]
    assert "no game file was changed" in errors[0]
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_new_files_and_other_folders_are_refused(game):
    with pytest.raises(ip.InplaceRefused) as ei:
        ip.plan_writes(game.dir, [
            (b"x", {"pamt_dir": "0036", "entry_path": "gamedata/a.bin"}),
            (b"x", {"pamt_dir": "0008", "entry_path": "gamedata/new.bin"}),
        ])
    assert len(ei.value.reasons) == 2


def _plan_game(root: Path) -> Path:
    """A game whose 0008 PAMT lists one entry per plan_writes guard, each
    of which passes every other guard (sizes kept, raw, unencrypted), and
    a 0036 folder that lists a valid entry, so only the folder rule can
    refuse it. Counts on 2.06 (0000-0035): 71,437 raw .dds entries,
    99,458 non-dds entries of compression type 1."""
    files = [  # stem, ext, paz_index, offset, comp, orig, byte2
        ("ok", ".bin", 0, 0, 64, 64, 0x00),
        ("glyph", ".dds", 0, 64, 64, 64, 0x00),     # raw .dds
        ("blob", ".bin", 0, 128, 64, 64, 0x01),     # compression type 1
        ("odd", ".bin", 0, 192, 64, 64, 0x10),      # encryption type 1
        ("pad", ".bin", 0, 256, 80, 64, 0x00),      # raw, stored != size
        ("twice", ".bin", 0, 336, 64, 64, 0x00),
        ("twice", ".bin", 0, 400, 64, 64, 0x00),    # listed twice
    ]
    paz = bytes(range(256)) * 2
    for d in ("0008", "0036"):
        (root / d).mkdir(parents=True)
        (root / d / "0.paz").write_bytes(paz)
        (root / d / "0.pamt").write_bytes(_compact_pamt([paz], files))
    return root


@pytest.mark.parametrize("pamt_dir,stem,why", [
    ("0036", "ok", "0000-0035"),
    ("0008", "glyph.dds", "textures"),
    ("0008", "blob", "compression type 1"),
    ("0008", "odd", "encryption type 1"),
    ("0008", "pad", "stored size"),
    ("0008", "twice", "lists this path 2 times"),
])
def test_each_plan_guard_refuses_on_its_own(tmp_path, pamt_dir, stem, why):
    root = _plan_game(tmp_path)
    path = f"gamedata/{stem}" + ("" if "." in stem else ".bin")
    with pytest.raises(ip.InplaceRefused) as ei:
        ip.plan_writes(root, [(bytes(64), {"pamt_dir": pamt_dir,
                                           "entry_path": path})])
    assert len(ei.value.reasons) == 1 and why in ei.value.reasons[0]
    # The control entry passes every guard.
    assert len(ip.plan_writes(root, [(bytes(64), {
        "pamt_dir": "0008", "entry_path": "gamedata/ok.bin"})])) == 1


def test_two_writes_to_one_entry_are_refused(tmp_path):
    root = _plan_game(tmp_path)
    meta = {"pamt_dir": "0008", "entry_path": "gamedata/ok.bin"}
    with pytest.raises(ip.InplaceRefused) as ei:
        ip.plan_writes(root, [(bytes(64), meta), (bytes(64), dict(meta))])
    assert ei.value.reasons == [
        "0008/gamedata/ok.bin (a mod): two writes target the same entry"]


# ── encode_write's own checks ────────────────────────────────────────

def _one(game, kind: str, off: int = 10, new: bytes = b"QQ"):
    body = bytearray(game.bodies[kind][4])
    body[off:off + len(new)] = new
    pw, = ip.plan_writes(game.dir, [(bytes(body), {
        "pamt_dir": "0008", "entry_path": game.path(kind)})])
    paz = game.dir / pw.paz_rel
    return pw, ip._read_range(paz, pw.offset, pw.comp_size), paz


def test_encode_refuses_a_short_read(game):
    pw, stored, paz = _one(game, "raw")
    with pytest.raises(ip.InplaceRefused, match="read 2,999 of 3,000"):
        ip.encode_write(pw, stored[:-1], paz)


def test_encode_refuses_when_the_reader_and_the_flags_disagree(
        game, monkeypatch):
    from cdumm.engine import json_patch_handler as jph
    pw, stored, paz = _one(game, "lz4")
    monkeypatch.setattr(jph, "decompress_entry", lambda data, e: b"other")
    with pytest.raises(ip.InplaceRefused, match="disagree"):
        ip.encode_write(pw, stored, paz)


def test_encode_refuses_a_block_of_the_wrong_size(game, monkeypatch):
    from cdumm.archive import lz4_exact
    pw, stored, paz = _one(game, "lz4")
    monkeypatch.setattr(lz4_exact, "encode_exact",
                        lambda body, target, stored_blob=None: stored + b"\0")
    with pytest.raises(ip.InplaceRefused, match="the slot holds"):
        ip.encode_write(pw, stored, paz)


def test_encode_refuses_bytes_that_decode_to_something_else(
        game, monkeypatch):
    from cdumm.archive import lz4_exact
    pw, stored, paz = _one(game, "lz4")
    # Right size, but it is the vanilla block: it decodes to vanilla.
    monkeypatch.setattr(lz4_exact, "encode_exact",
                        lambda body, target, stored_blob=None: stored)
    with pytest.raises(ip.InplaceRefused, match="don't decode back"):
        ip.encode_write(pw, stored, paz)


def test_encode_refuses_bytes_cdumms_reader_reads_differently(
        game, monkeypatch):
    from cdumm.engine import json_patch_handler as jph
    pw, stored, paz = _one(game, "lz4")
    real = jph.decompress_entry
    calls = {"n": 0}

    def reader(data, e):
        calls["n"] += 1
        return real(data, e) if calls["n"] == 1 else b"other"
    monkeypatch.setattr(jph, "decompress_entry", reader)
    with pytest.raises(ip.InplaceRefused, match="doesn't read the new bytes"):
        ip.encode_write(pw, stored, paz)


def test_an_encoding_that_cannot_fit_is_refused(game, monkeypatch):
    """Zeros compress to a few dozen bytes; random bytes in the middle
    can't fit back into that slot."""
    zeros_game = game
    pw = ip.PlannedWrite(
        pamt_dir="0008", entry_path="gamedata/zeros.bin", paz_rel="0008/0.paz",
        offset=0, comp_size=0, orig_size=8192, flags=0x020000, body=b"")
    stored = lzb.compress(bytes(8192), store_size=False)
    pw.comp_size = len(stored)
    rng = random.Random(4)
    body = bytearray(8192)
    body[3000:3400] = bytes(rng.randrange(256) for _ in range(400))
    pw.body = bytes(body)
    with pytest.raises(ip.InplaceRefused, match="no LZ4 encoding"):
        ip.encode_write(pw, stored, zeros_game.dir / "0008" / "0.paz")


def test_an_archive_that_differs_from_the_snapshot_is_refused(game):
    db = game.db()
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"AAAA")]})
    db.close()
    # Another tool changed a byte outside any mod's range.
    p = game.dir / "0008" / "0.paz"
    data = bytearray(p.read_bytes())
    data[3] ^= 1
    p.write_bytes(bytes(data))
    before = game.hashes()
    # Through Apply, the vanilla-source resolver already declines the
    # modded archive, so no entry is built and nothing is written.
    _errors, warnings, _done = _apply(game)
    assert any("produced no game changes" in w for w in warnings)
    assert game.hashes() == before
    assert not ip.Journal(game.cdmods).exists()
    # The in-place writer checks the archives itself before any write.
    db = Database(game.db_path)
    db.initialize()
    with pytest.raises(ip.InplaceRefused, match="doesn't match CDUMM's snapshot"):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    db.close()
    assert game.hashes() == before
    assert not ip.Journal(game.cdmods).exists()


def _applied(game) -> None:
    db = game.db()
    game.add_mod(db, "m", {
        "raw": [game.change("raw", 10, b"AAAA")],
        "lz4": [game.change("lz4", 64, b"\x09\x00")],
    })
    db.close()
    assert _apply(game)[0] == []


@pytest.mark.parametrize("changed", ["meta/0.paver", "meta/0.papgt",
                                     "0008/0.pamt"])
def test_a_steam_update_makes_the_journal_stale(game, changed):
    _applied(game)
    p = game.dir / changed
    p.write_bytes(p.read_bytes() + b"\0")  # "Steam updated" this file
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "Verify" in errors[0]
    assert game.hashes() == before, "nothing may be written from a stale journal"
    data = json.loads((game.cdmods / "inplace" / "journal.json").read_text())
    assert data["state"] == ip.STALE
    errors, _w, done = _apply(game)
    assert not done and "Verify" in errors[0]
    assert game.hashes() == before


def test_a_paz_that_changed_size_alone_makes_the_journal_stale(game):
    """Every index file the same, one touched .paz longer."""
    _applied(game)
    p = game.dir / "0008" / "0.paz"
    p.write_bytes(p.read_bytes() + bytes(16))
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "updated or verified" in errors[0]
    assert game.hashes() == before
    assert _journal_state(game) == ip.STALE


def test_a_pamt_slot_that_differs_from_the_journal_makes_it_stale(game):
    """The 0.pamt sha256 matches (it is what the journal saw) but the
    journal's slot for 0.paz doesn't: a journal written against another
    PAMT state must not be written from."""
    _applied(game)
    jp = game.cdmods / "inplace" / "journal.json"
    data = json.loads(jp.read_text())
    data["paz"]["0008/0.paz"]["slot"][0] ^= 1
    jp.write_text(json.dumps(data))
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "updated or verified" in errors[0]
    assert game.hashes() == before


def test_a_stale_journal_stays_stale_when_the_file_changes_back(game):
    _applied(game)
    p = game.dir / "meta" / "0.paver"
    orig = p.read_bytes()
    p.write_bytes(orig + b"\0")
    assert not _revert(game)[2]
    p.write_bytes(orig)                  # index matches the journal again
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "updated or verified" in errors[0]
    assert game.hashes() == before


def test_recover_writes_nothing_after_an_index_change(game):
    db = game.db()
    with pytest.raises(ip.SimulatedCrash):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db),
                        _crash_after=1)
    db.close()
    p = game.dir / "meta" / "0.paver"
    p.write_bytes(p.read_bytes() + b"\0")
    before = game.hashes()
    with pytest.raises(ip.InplaceStale):
        ip.recover(game.dir, game.cdmods)
    assert game.hashes() == before
    assert _journal_state(game) == ip.STALE


def test_revert_refuses_while_the_game_runs(game, monkeypatch):
    _applied(game)
    monkeypatch.setattr(ip, "_game_running", lambda: True)
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "is running" in errors[0]
    assert game.hashes() == before
    assert _journal_state(game) == ip.APPLIED


def test_revert_checks_every_range_after_restoring(game, monkeypatch):
    """A restore that silently didn't land must not clear the record."""
    _applied(game)
    monkeypatch.setattr(ip, "_restore_entries",
                        lambda g, j, entries, report: None)
    errors, _w, done = _revert(game)
    assert not done and "couldn't restore every range" in errors[0]
    assert ip.Journal(game.cdmods).exists()


def test_restore_never_writes_over_bytes_cdumm_did_not_write(game):
    """revert_all and recover both screen ranges before calling
    _restore_entries, so today no caller reaches this; it is the last
    guard for any future caller, and must hold on its own."""
    _applied(game)
    journal = ip.Journal(game.cdmods)
    data = journal.load()
    idx, off, _size = game.where["raw"]
    p = game.dir / "0008" / f"{idx}.paz"
    buf = bytearray(p.read_bytes())
    buf[off] ^= 0xFF                      # another tool's byte
    p.write_bytes(bytes(buf))
    before = game.hashes()
    report = {"restored": 0, "already_original": 0, "foreign": []}
    ip._restore_entries(game.dir, journal, data["entries"], report)
    assert report["foreign"] == ["0008/" + game.path("raw")]
    assert report["restored"] == 0
    assert game.hashes() == before        # the clean lz4 range wasn't touched


def test_apply_refuses_a_paz_whose_size_is_not_its_pamt_slot(game):
    p = game.dir / "0008" / "0.paz"
    p.write_bytes(p.read_bytes() + bytes(16))
    db = game.db()                       # snapshot taken of the longer file
    before = game.hashes()
    with pytest.raises(ip.InplaceRefused, match="its PAMT says"):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    db.close()
    assert game.hashes() == before
    assert not ip.Journal(game.cdmods).exists()


def test_apply_refuses_entries_that_share_bytes(game):
    db = game.db()
    pw, = [w for w in _plan(game) if w.entry_path == game.path("raw")]
    twin = ip.PlannedWrite(**{**pw.__dict__, "entry_path": "gamedata/twin.bin",
                              "payload": None})
    with pytest.raises(ip.InplaceRefused, match="share bytes"):
        ip.apply_writes(game.dir, game.cdmods, [pw, twin], _lookup(db))
    db.close()
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_apply_refuses_with_an_install_on_record(game):
    db = game.db()
    ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    after = game.hashes()
    with pytest.raises(ip.InplaceRefused, match="has to be reverted"):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    db.close()
    assert game.hashes() == after


def test_a_write_that_reads_back_differently_fails(monkeypatch):
    class Handle:
        def __init__(self):
            self.buf = bytearray(16)
            self.pos = 0

        def seek(self, pos):
            self.pos = pos

        def write(self, data):
            self.buf[self.pos:self.pos + len(data)] = data

        def flush(self):
            pass

        def fileno(self):
            return -1

        def read(self, n):
            return bytes(n)               # the disk gave back other bytes
    monkeypatch.setattr(ip.os, "fsync", lambda fd: None)
    with pytest.raises(OSError, match="read-back mismatch"):
        ip._write_range(Handle(), 4, b"ABCD")


def _flaky_once(monkeypatch, name, match=None):
    """Make ``ip.<name>`` raise a sharing violation once (for ``match``)."""
    real = getattr(ip, name)
    calls = {"n": 0}

    def flaky(*args):
        if calls["n"] == 0 and (match is None or match in str(args[0])):
            calls["n"] += 1
            raise PermissionError(13, "The process cannot access the file")
        return real(*args)
    monkeypatch.setattr(ip, name, flaky)
    return calls


def _journal_state(game) -> str:
    return json.loads((game.cdmods / "inplace" / "journal.json")
                      .read_text())["state"]


def test_a_paz_that_cannot_be_read_right_now_does_not_make_the_journal_stale(
        game, monkeypatch):
    """A sharing violation (antivirus, Steam, the launcher) is not
    evidence that the game changed: refuse this run, keep the record."""
    _applied(game)
    calls = _flaky_once(monkeypatch, "_paz_state")
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert calls["n"] == 1
    assert not done and "can't read" in errors[0]
    assert game.hashes() == before
    assert _journal_state(game) == ip.APPLIED
    errors, _w, done = _revert(game)              # the file is free again
    assert errors == [] and done
    assert game.hashes() == game.pristine


def test_an_index_file_that_cannot_be_read_right_now_keeps_the_record(
        game, monkeypatch):
    import cdumm.worker_process as wp
    _applied(game)
    calls = _flaky_once(monkeypatch, "_sha256_file", match="0.paver")
    emitted = []
    monkeypatch.setattr(wp, "_emit", emitted.append)
    wp._run_fix(str(game.dir), str(game.cdmods / "vanilla"),
                str(game.db_path), steam_verified="1")
    assert calls["n"] == 1
    assert emitted[-1]["steam_verified"] is False
    assert "can't read" in emitted[-1]["results"][-1]["desc"]
    assert _journal_state(game) == ip.APPLIED
    assert ip.journal_status(game.dir, game.cdmods)["patched"] == 2


def test_a_range_another_tool_changed_is_not_overwritten(game):
    _applied(game)
    idx, off, _size = game.where["raw"]
    p = game.dir / "0008" / f"{idx}.paz"
    data = bytearray(p.read_bytes())
    data[off + 1] ^= 0xFF
    p.write_bytes(bytes(data))
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "other bytes" in errors[0]
    assert game.hashes() == before
    assert ip.Journal(game.cdmods).exists()


def test_damaged_saved_originals_are_refused(game):
    _applied(game)
    blobs = list((game.cdmods / "inplace" / "blobs").iterdir())
    for b in blobs:
        b.write_bytes(b.read_bytes()[:-1] + b"?")
    before = game.hashes()
    errors, _w, done = _revert(game)
    assert not done and "damaged" in errors[0]
    assert game.hashes() == before


# ── crash safety ────────────────────────────────────────────────────

def _plan(game) -> list[ip.PlannedWrite]:
    def edited(kind, off, new):
        b = bytearray(game.bodies[kind][4])
        b[off:off + len(new)] = new
        return bytes(b), {"pamt_dir": "0008", "entry_path": game.path(kind)}
    return ip.plan_writes(game.dir, [
        edited("raw", 10, b"AAAA"), edited("lz4", 64, b"\x09\x00"),
        edited("xml", 30, b"BBBB")])


def test_a_crash_mid_write_is_rolled_back(game):
    db = game.db()
    lookup = _lookup(db)
    with pytest.raises(ip.SimulatedCrash):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), lookup,
                        _crash_after=1)
    db.close()
    data = json.loads((game.cdmods / "inplace" / "journal.json").read_text())
    assert data["state"] == ip.PENDING
    assert game.hashes() != game.pristine      # one range written
    # Tear another range half-way, as a power cut during a write would.
    ent = next(e for e in data["entries"] if e["state"] == "planned")
    p = game.dir / ent["paz"]
    new = (game.cdmods / "inplace" / "blobs"
           / f"{ent['new_sha256']}.bin").read_bytes()
    buf = bytearray(p.read_bytes())
    half = len(new) // 2
    buf[ent["offset"]:ent["offset"] + half] = new[:half]
    p.write_bytes(bytes(buf))

    notes = ip.recover(game.dir, game.cdmods)
    assert notes and "restored" in notes[0]
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_apply_after_a_crash_recovers_first(game):
    db = game.db()
    with pytest.raises(ip.SimulatedCrash):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db),
                        _crash_after=2)
    game.add_mod(db, "m", {"raw": [game.change("raw", 10, b"CCCC")]})
    db.close()
    errors, warnings, done = _apply(game)
    assert errors == [] and done
    assert any("interrupted" in w for w in warnings)
    assert game.read_entry("raw")[10:14] == b"CCCC"
    assert game.read_entry("xml") == game.bodies["xml"][4]


def test_a_failed_write_rolls_back_at_once(game, monkeypatch):
    db = game.db()
    calls = {"n": 0}
    real = ip._write_range

    def flaky(handle, offset, data):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        real(handle, offset, data)
    monkeypatch.setattr(ip, "_write_range", flaky)
    with pytest.raises(OSError):
        ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    db.close()
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_journal_is_on_disk_before_the_first_game_byte(game, monkeypatch):
    db = game.db()
    seen = []
    real = ip._write_range

    def spy(handle, offset, data):
        seen.append(json.loads(
            (game.cdmods / "inplace" / "journal.json").read_text()))
        real(handle, offset, data)
    monkeypatch.setattr(ip, "_write_range", spy)
    ip.apply_writes(game.dir, game.cdmods, _plan(game), _lookup(db))
    db.close()
    first = seen[0]
    assert first["state"] == ip.PENDING and len(first["entries"]) == 3
    for ent in first["entries"]:
        blob = (game.cdmods / "inplace" / "blobs"
                / f"{ent['orig_sha256']}.bin").read_bytes()
        assert hashlib.sha256(blob).hexdigest() == ent["orig_sha256"]
    assert not list((game.cdmods / "inplace").glob("*.tmp"))


def _lookup(db):
    from cdumm.engine.apply_engine import _snapshot_hash_lookup
    return _snapshot_hash_lookup(db)


# ── Fix Everything, rescan, post-apply ──────────────────────────────

def test_fix_everything_steam_verified_keeps_the_journal_if_not_verified(
        game, monkeypatch):
    import cdumm.worker_process as wp
    _applied(game)
    emitted = []
    monkeypatch.setattr(wp, "_emit", emitted.append)
    wp._run_fix(str(game.dir), str(game.cdmods / "vanilla"),
                str(game.db_path), steam_verified="1")
    done = emitted[-1]
    assert done["type"] == "done" and done["steam_verified"] is False
    assert "Steam verify not detected" in done["results"][-1]["title"]
    assert ip.Journal(game.cdmods).exists()
    assert ip.journal_status(game.dir, game.cdmods)["patched"] == 2


def test_fix_everything_steam_verified_clears_after_a_real_verify(
        game, monkeypatch):
    import cdumm.worker_process as wp
    _applied(game)
    # Steam Verify puts the original .paz files back.
    for i in (0, 1):
        (game.dir / "0008" / f"{i}.paz").write_bytes(_pristine_paz(game, i))
    emitted = []
    monkeypatch.setattr(wp, "_emit", emitted.append)
    wp._run_fix(str(game.dir), str(game.cdmods / "vanilla"),
                str(game.db_path), steam_verified="1")
    assert emitted[-1]["steam_verified"] is True
    assert not ip.Journal(game.cdmods).exists()


def _fix_steam_verified(game, monkeypatch) -> dict:
    import cdumm.worker_process as wp
    emitted = []
    monkeypatch.setattr(wp, "_emit", emitted.append)
    wp._run_fix(str(game.dir), str(game.cdmods / "vanilla"),
                str(game.db_path), steam_verified="1")
    return emitted[-1]


def _snapshot_row(game, rel):
    db = Database(game.db_path)
    db.initialize()
    row = db.connection.execute(
        "SELECT file_hash FROM snapshots WHERE file_path = ?",
        (rel,)).fetchone()
    db.close()
    return row[0] if row else None


@pytest.mark.parametrize("changed", ["meta/0.paver", "meta/0.papgt"])
def test_a_stale_journal_is_kept_while_cdumm_bytes_are_still_there(
        game, monkeypatch, changed):
    """An update that changes only an index file leaves the touched .paz
    (and CDUMM's bytes in it) alone. Fix Everything (Steam-verified) must
    not forget the install then, or the rescan that follows records the
    modded .paz as vanilla."""
    from cdumm.engine.snapshot_manager import SnapshotWorker
    _applied(game)
    vanilla_hash = _snapshot_row(game, "0008/0.paz")
    p = game.dir / changed
    p.write_bytes(p.read_bytes() + b"\x01")        # the "update"
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is False
    assert done["results"][-1]["title"] == ip.VERIFY_NOT_DETECTED
    assert ip.Journal(game.cdmods).exists()
    assert _journal_state(game) == ip.STALE
    w = SnapshotWorker(game.dir, game.db_path)
    errors = []
    w.error_occurred.connect(errors.append)
    w.run()
    assert errors and "installed in place" in errors[0]
    assert _snapshot_row(game, "0008/0.paz") == vanilla_hash
    # Steam's verify then puts the unchanged archives back: now it clears.
    for i in (0, 1):
        (game.dir / "0008" / f"{i}.paz").write_bytes(_pristine_paz(game, i))
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is True
    assert not ip.Journal(game.cdmods).exists()


def _replace_paz(game, idx: int) -> None:
    """Stand-in for an update that ships a new ``0008/<idx>.paz``: the
    file grows and the PAMT's slot for it changes. CDUMM's old bytes are
    left inside it on purpose; its old offsets mean nothing now."""
    paz = game.dir / "0008" / f"{idx}.paz"
    new = paz.read_bytes() + b"NEWDATA!" * 2
    paz.write_bytes(new)
    pamt = game.dir / "0008" / "0.pamt"
    buf = bytearray(pamt.read_bytes())
    struct.pack_into("<2I", buf, 16 + 12 * idx, hashlittle(new, 0xC5EDE),
                     len(new))
    pamt.write_bytes(bytes(buf))


def test_a_stale_journal_clears_when_steam_replaced_every_touched_archive(
        game, monkeypatch):
    _applied(game)
    _replace_paz(game, 0)
    _replace_paz(game, 1)
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is True
    assert not ip.Journal(game.cdmods).exists()


def test_a_stale_journal_is_kept_when_one_touched_archive_was_not_replaced(
        game, monkeypatch):
    _applied(game)
    _replace_paz(game, 1)           # 0.paz still holds CDUMM's bytes
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is False
    assert "1 of 2 range(s)" in done["results"][-1]["desc"]
    assert ip.Journal(game.cdmods).exists()


def _break_journal(game, how: str) -> None:
    jp = game.cdmods / "inplace" / "journal.json"
    if how == "schema":                     # e.g. written by a newer CDUMM
        data = json.loads(jp.read_text())
        data["schema"] = 2
        jp.write_text(json.dumps(data))
    else:                                   # truncated
        jp.write_bytes(jp.read_bytes()[:40])


@pytest.mark.parametrize("how", ["schema", "truncated"])
def test_an_unreadable_journal_is_set_aside_after_a_real_steam_verify(
        game, monkeypatch, how):
    from cdumm.engine.snapshot_manager import SnapshotWorker
    _applied(game)
    _break_journal(game, how)
    errors, _w, done = _revert(game)
    assert not done and "Fix Everything" in errors[0]
    for i in (0, 1):                        # a real Steam Verify
        (game.dir / "0008" / f"{i}.paz").write_bytes(_pristine_paz(game, i))
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is True
    assert any(r["title"] == "In-place install record set aside"
               for r in done["results"])
    assert not ip.Journal(game.cdmods).exists()
    aside = list((game.cdmods / "inplace").glob("unreadable-*"))
    assert len(aside) == 1
    assert (aside[0] / "journal.json").is_file()
    assert len(list((aside[0] / "blobs").iterdir())) == 4
    # Every way back in works again.
    w = SnapshotWorker(game.dir, game.db_path)
    errs = []
    w.error_occurred.connect(errs.append)
    w.run()
    assert errs == []
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert ip.journal_status(game.dir, game.cdmods)["patched"] == 2
    errors, _w, done = _revert(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine


def test_an_unreadable_journal_is_kept_while_its_archives_are_still_modded(
        game, monkeypatch):
    _applied(game)
    _break_journal(game, "schema")
    done = _fix_steam_verified(game, monkeypatch)
    assert done["steam_verified"] is False
    assert done["results"][-1]["title"] == ip.VERIFY_NOT_DETECTED
    assert "0008/0.paz" in done["results"][-1]["desc"]
    assert ip.Journal(game.cdmods).exists()
    assert not list((game.cdmods / "inplace").glob("unreadable-*"))


def test_fix_everything_quick_path_reverts_in_place(game, monkeypatch):
    import cdumm.worker_process as wp
    _applied(game)
    monkeypatch.setattr(wp, "_emit", lambda obj: None)
    wp._run_fix(str(game.dir), str(game.cdmods / "vanilla"),
                str(game.db_path), steam_verified="0")
    assert game.hashes() == game.pristine
    assert not ip.Journal(game.cdmods).exists()


def test_rescan_is_refused_while_installed_in_place(game):
    from cdumm.engine.snapshot_manager import SnapshotWorker
    _applied(game)
    w = SnapshotWorker(game.dir, game.db_path)
    errors = []
    w.error_occurred.connect(errors.append)
    w.run()
    assert errors and "installed in place" in errors[0]
    db = Database(game.db_path)
    db.initialize()
    n = db.connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    db.close()
    assert n == 4, "the snapshot must not be rebuilt from modded archives"


def test_snapshot_drift_does_not_fire_after_an_in_place_apply(game):
    from cdumm.engine.snapshot_manager import detect_snapshot_drift
    _applied(game)
    db = Database(game.db_path)
    db.initialize()
    drift, mismatches = detect_snapshot_drift(db, game.dir)
    db.close()
    assert not drift, mismatches


def test_post_apply_check_sees_a_changed_range(game):
    _applied(game)
    assert ip.post_apply_issues(game.dir, game.cdmods) == []
    idx, off, _size = game.where["raw"]
    p = game.dir / "0008" / f"{idx}.paz"
    data = bytearray(p.read_bytes())
    data[off] ^= 1
    p.write_bytes(bytes(data))
    issues = ip.post_apply_issues(game.dir, game.cdmods)
    assert any("reads as foreign" in d for _s, d in issues)


def test_gui_post_apply_check_uses_the_journal_on_a_signed_game(game):
    """The legacy PAPGT check can't read a 2.04+ PAPGT; it would report
    'PAPGT hash is invalid' after every in-place Apply."""
    pytest.importorskip("qfluentwidgets")
    from cdumm.gui.fluent_window import _compute_post_apply_issues
    _applied(game)
    db = Database(game.db_path)
    db.initialize()
    assert _compute_post_apply_issues(game.dir, db.connection) == []
    db.close()


def test_revert_with_the_setting_off_still_restores(game):
    _applied(game)
    db = Database(game.db_path)
    db.initialize()
    Config(db).set(ip.SETTING_KEY, "false")
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [ip.SETTING_OFF_MESSAGE] and not done
    errors, _w, done = _revert(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine


def test_revert_with_nothing_installed_succeeds(game):
    game.db().close()
    errors, _w, done = _revert(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine


def test_pamt_paz_slots_match_the_fixture(game):
    slots = ip.pamt_paz_slots((game.dir / "0008" / "0.pamt").read_bytes())
    for i, (h, size) in enumerate(slots):
        data = (game.dir / "0008" / f"{i}.paz").read_bytes()
        assert (h, size) == (hashlittle(data, 0xC5EDE), len(data))
