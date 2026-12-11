"""Reimport from source keeps the folder variant the user picked.

A PAZ folder-variant pack (HumanFemale/, OrcMale/ ... each with its own
NNNN/0.paz) is imported through FolderVariantDialog. The pick is kept
only in drop_name as '<drop>||<rel>'; source_path is the whole pack (the
dropped archive or folder, or CDMods/sources/<id> after the startup scan
rescues an archive). "Reimport from source" and Start Recovery used to
hand that whole tree to the worker, whose _find_best_variant takes the
last variant by name, so the mod was silently rebuilt from OrcMale.

These tests run the real ModsPage._ctx_batch_reimport (QProcess replaced
by a recorder so the paths file it writes can be read) and feed that
file to the real worker_process._run_reimport_batch.
"""
from __future__ import annotations

import json
import sqlite3
import struct
import zipfile
from pathlib import Path

import pytest


def _pamt(names_sizes: list[tuple[str, int]]) -> bytes:
    from cdumm.archive.hashlittle import compute_pamt_hash
    total = sum(size for _, size in names_sizes)
    out = bytearray(b"\x00\x00\x00\x00")
    out += struct.pack("<I", 1) + b"\x00" * 8
    out += struct.pack("<II", 0, total)
    folder = struct.pack("<I", 0xFFFFFFFF) + bytes([4]) + b"root"
    out += struct.pack("<I", len(folder)) + folder
    nodes = bytearray()
    refs = []
    for name, _ in names_sizes:
        refs.append(len(nodes))
        nb = name.encode("utf-8")
        nodes += struct.pack("<I", 0xFFFFFFFF) + bytes([len(nb)]) + nb
    out += struct.pack("<I", len(nodes)) + nodes
    out += struct.pack("<I", 0) + struct.pack("<I", len(names_sizes))
    offset = 0
    for ref, (_, size) in zip(refs, names_sizes):
        out += struct.pack("<IIIII", ref, offset, size, size, 0)
        offset += size
    data = bytes(out)
    return struct.pack("<I", compute_pamt_hash(data)) + data[4:]


def _paz_dir(d: Path, content: bytes) -> None:
    """A one-entry 0.paz/0.pamt pair holding root/x.bin = content."""
    d.mkdir(parents=True, exist_ok=True)
    (d / "0.paz").write_bytes(content)
    (d / "0.pamt").write_bytes(_pamt([("x.bin", len(content))]))


def _zip_dir(src: Path, zp: Path) -> Path:
    zp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp, "w") as zf:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(src).as_posix())
    return zp


def _clear_utf8_flags(zp: Path) -> None:
    """Clear the UTF-8 name flag (bit 11) in every local and central
    header, as plenty of Windows archivers leave it off UTF-8 names."""
    data = bytearray(zp.read_bytes())
    with zipfile.ZipFile(zp) as zf:
        infos = zf.infolist()
        pos = zf.start_dir
    for info in infos:
        off = info.header_offset + 6
        struct.pack_into("<H", data, off,
                         struct.unpack_from("<H", data, off)[0] & ~0x800)
    for _ in infos:
        assert data[pos:pos + 4] == b"PK\x01\x02"
        struct.pack_into("<H", data, pos + 8,
                         struct.unpack_from("<H", data, pos + 8)[0] & ~0x800)
        n, m, k = struct.unpack_from("<HHH", data, pos + 28)
        pos += 46 + n + m + k
    zp.write_bytes(bytes(data))


def _cp437_reading(name: str) -> str:
    """What zipfile's default decoding makes of a UTF-8 name stored
    without the UTF-8 flag."""
    return name.encode("utf-8").decode("cp437")


@pytest.fixture(autouse=True)
def _fresh_import_state(monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.version_detector.detect_game_version",
        lambda gd: "testver")
    from cdumm.engine import import_handler
    import_handler.clear_assigned_dirs()
    yield
    import_handler.clear_assigned_dirs()
    # _run_reimport_batch leaves its progress callback installed.
    import_handler.set_import_progress_cb(None)


@pytest.fixture
def env(tmp_path):
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    for n in range(4):
        (game / f"{n:04d}").mkdir()
    _paz_dir(game / "0010", b"x" * 32)
    deltas = game / "CDMods" / "deltas"
    deltas.mkdir(parents=True)
    db = Database(game / "CDMods" / "cdumm.db")
    db.initialize()
    yield {"game": game, "db": db, "snap": SnapshotManager(db),
           "deltas": deltas, "tmp": tmp_path}
    db.close()


def _picker_import(env, leaf: Path, drop: Path, rel: str) -> int:
    """What the GUI does for a FolderVariantDialog pick: the worker
    imports the picked leaf, then fluent_window._on_finished records
    '<drop>||<rel>' and points source_path at the original drop."""
    from cdumm.engine.import_handler import import_from_folder
    res = import_from_folder(leaf, env["game"], env["db"], env["snap"],
                             env["deltas"])
    assert res.error is None, res.error
    con = env["db"].connection
    con.execute("UPDATE mods SET drop_name = ? WHERE id = ?",
                (f"{drop.name}||{rel}", res.mod_id))
    con.execute("UPDATE mods SET configurable = 1, source_path = ? "
                "WHERE id = ?", (str(drop), res.mod_id))
    con.commit()
    return res.mod_id


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, fn, *_a, **_k):
        self.slots.append(fn)


class _RecordingQProcess:
    last = None

    def __init__(self, *_a, **_k):
        self.readyReadStandardOutput = _Sig()
        self.finished = _Sig()
        self.args = None
        _RecordingQProcess.last = self

    def start(self, _exe, args):
        self.args = list(args)

    def processId(self):
        return 0

    def deleteLater(self):
        pass


class _Tip:
    def setContent(self, *_a):
        pass

    def setState(self, *_a):
        pass


def _reimport(env, monkeypatch, mod_id: int) -> tuple[str, str]:
    """Run the real _ctx_batch_reimport the way Start Recovery does and
    return (mod id, source) from the paths file it hands the worker."""
    import PySide6.QtCore as qtcore

    import cdumm.gui.fluent_window as fw
    from cdumm.engine.mod_manager import ModManager
    from cdumm.gui.pages.mods_page import ModsPage
    monkeypatch.setattr(qtcore, "QProcess", _RecordingQProcess)
    monkeypatch.setattr(fw, "_quiet_qprocess", lambda p: None)
    _RecordingQProcess.last = None

    class _Win:
        _game_dir = env["game"]
        _db = env["db"]
        _deltas_dir = env["deltas"]
        _active_progress = None
        _active_worker = None

        def _make_state_tooltip(self, _text):
            return _Tip()

    win = _Win()

    class _Page:
        _mod_manager = ModManager(env["db"], env["deltas"])

        def window(self):
            return win

    ModsPage._ctx_batch_reimport(_Page(), [mod_id], skip_confirm=True)
    proc = _RecordingQProcess.last
    assert proc is not None and proc.args, "worker was not launched"
    i = proc.args.index("reimport_batch")
    paths_file = Path(proc.args[i + 1])
    env["paths_file"] = paths_file
    env["proc"] = proc
    (line,) = paths_file.read_text(encoding="utf-8").splitlines()
    mid, _, source = line.partition("\t")
    return mid, source


def _run_worker(env, monkeypatch) -> list[dict]:
    from cdumm import worker_process as wp
    from cdumm.engine import import_handler
    events: list[dict] = []
    monkeypatch.setattr(wp, "_emit", lambda ev: events.append(ev))
    import_handler.clear_assigned_dirs()
    wp._run_reimport_batch(str(env["paths_file"]), str(env["game"]),
                           str(env["db"].db_path), str(env["deltas"]))
    return [e for e in events if e.get("type") == "batch_item"]


def _x_bin_heads(env, mod_id: int) -> list[bytes]:
    from cdumm.engine.delta_engine import load_entry_delta
    con = sqlite3.connect(str(env["db"].db_path))
    try:
        rows = con.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ? "
            "AND entry_path = 'root/x.bin' ORDER BY id", (mod_id,)).fetchall()
    finally:
        con.close()
    return [load_entry_delta(Path(r[0]))[0][:4] for r in rows]


def _two_variant_pack(root: Path) -> Path:
    _paz_dir(root / "HumanFemale" / "0010", b"H" * 32)
    _paz_dir(root / "OrcMale" / "0010", b"O" * 32)
    return root


def test_reimport_from_archive_rebuilds_the_picked_variant(env, monkeypatch):
    zp = _zip_dir(_two_variant_pack(env["tmp"] / "pack"),
                  env["tmp"] / "Downloads" / "Character Creator-837.zip")
    mod_id = _picker_import(env, env["tmp"] / "pack" / "HumanFemale", zp,
                            "HumanFemale")
    assert _x_bin_heads(env, mod_id) == [b"HHHH"]

    mid, source = _reimport(env, monkeypatch, mod_id)
    items = _run_worker(env, monkeypatch)
    assert len(items) == 1 and items[0]["error"] is None, items
    assert set(_x_bin_heads(env, mod_id)) == {b"HHHH"}
    # The worker got the picked variant's folder, extracted from the
    # archive, not the archive itself.
    assert mid == str(mod_id)
    assert Path(source).name == "HumanFemale" and Path(source).is_dir()


def test_reimport_from_rescued_sources_rebuilds_the_picked_variant(
        env, monkeypatch):
    from cdumm.engine.configurable_scanner import scan_configurable_mods
    zp = _zip_dir(_two_variant_pack(env["tmp"] / "pack"),
                  env["tmp"] / "Downloads" / "Character Creator-837.zip")
    mod_id = _picker_import(env, env["tmp"] / "pack" / "HumanFemale", zp,
                            "HumanFemale")
    # Next launch: the startup scan rescues the archive into
    # CDMods/sources/<id> and points source_path there.
    sources = env["game"] / "CDMods" / "sources"
    scan_configurable_mods(env["db"], sources)
    assert env["db"].connection.execute(
        "SELECT source_path FROM mods WHERE id = ?",
        (mod_id,)).fetchone()[0] == str(sources / str(mod_id))

    _mid, source = _reimport(env, monkeypatch, mod_id)
    items = _run_worker(env, monkeypatch)
    assert len(items) == 1 and items[0]["error"] is None, items
    assert set(_x_bin_heads(env, mod_id)) == {b"HHHH"}
    assert Path(source) == sources / str(mod_id) / "HumanFemale"


def test_reimport_from_dropped_folder_keeps_a_middle_pick(env, monkeypatch):
    """Three plain PAZ variants (FatStacks style) dropped as a folder.
    _find_best_variant would take Stacks5x, the last name in sort order."""
    pack = env["tmp"] / "FatStacks"
    _paz_dir(pack / "Stacks10x" / "0010", b"T" * 32)
    _paz_dir(pack / "Stacks2x" / "0010", b"2" * 32)
    _paz_dir(pack / "Stacks5x" / "0010", b"5" * 32)
    mod_id = _picker_import(env, pack / "Stacks2x", pack, "Stacks2x")
    assert _x_bin_heads(env, mod_id) == [b"2222"]

    _mid, source = _reimport(env, monkeypatch, mod_id)
    items = _run_worker(env, monkeypatch)
    assert len(items) == 1 and items[0]["error"] is None, items
    assert set(_x_bin_heads(env, mod_id)) == {b"2222"}
    assert Path(source) == pack / "Stacks2x"


def test_archive_extraction_is_released_when_the_worker_finishes(
        env, monkeypatch):
    from qfluentwidgets import InfoBar
    monkeypatch.setattr(InfoBar, "success", lambda *a, **k: None)
    monkeypatch.setattr(InfoBar, "warning", lambda *a, **k: None)
    zp = _zip_dir(_two_variant_pack(env["tmp"] / "pack"),
                  env["tmp"] / "Downloads" / "Character Creator-837.zip")
    mod_id = _picker_import(env, env["tmp"] / "pack" / "HumanFemale", zp,
                            "HumanFemale")
    _mid, source = _reimport(env, monkeypatch, mod_id)
    assert Path(source).is_dir()
    for on_finished in env["proc"].finished.slots:
        on_finished(0, None)
    assert not Path(source).exists()


def test_reimport_keeps_whole_source_when_the_pick_is_gone(env, monkeypatch):
    """If the recorded pick isn't in the source any more, the reimport
    behaves as before rather than guessing another folder."""
    pack = _two_variant_pack(env["tmp"] / "pack")
    mod_id = _picker_import(env, pack / "HumanFemale", pack, "HumanFemale")
    env["db"].connection.execute(
        "UPDATE mods SET drop_name = ? WHERE id = ?",
        ("pack||ElfFemale", mod_id))
    env["db"].connection.commit()

    _mid, source = _reimport(env, monkeypatch, mod_id)
    assert Path(source) == pack


def test_a_failed_variant_lookup_still_reimports(env, monkeypatch):
    """A filesystem error while looking for the pick must not stop the
    reimport (Start Recovery runs it for every mod at once)."""
    import cdumm.gui.pages.mods_page as mp
    pack = _two_variant_pack(env["tmp"] / "pack")
    mod_id = _picker_import(env, pack / "HumanFemale", pack, "HumanFemale")
    env["db"].connection.execute(
        "UPDATE mods SET drop_name = ? WHERE id = ?", ("pack||Elf", mod_id))
    env["db"].connection.commit()

    def _boom(_root):
        raise PermissionError("denied")
    monkeypatch.setattr(mp, "_flatten_folder_variants", _boom)

    _mid, source = _reimport(env, monkeypatch, mod_id)
    assert Path(source) == pack


def test_variant_leaf_matches_a_cog_label_under_a_wrapper(tmp_path):
    """A Pattern 5 pack inside a wrapper folder: the import-time picker
    records 'Character Creator/HumanFemale', a later cog pick records the
    label rooted at the mod.json wrapper, 'OrcMale'. Both find their
    folder."""
    from cdumm.gui.pages.mods_page import _variant_leaf_for_reimport
    wrapper = tmp_path / "Character Creator"
    _two_variant_pack(wrapper)
    (wrapper / "mod.json").write_text(
        json.dumps({"modinfo": {"title": "Character Creator"}}),
        encoding="utf-8")

    assert (_variant_leaf_for_reimport(tmp_path, "Character Creator/HumanFemale")
            == wrapper / "HumanFemale")
    assert _variant_leaf_for_reimport(tmp_path, "OrcMale") == wrapper / "OrcMale"
    assert _variant_leaf_for_reimport(tmp_path, "ElfFemale") is None


def _picker_import_from_zip(env, zp: Path, offered: str) -> int:
    """The import-time picker's own steps for a dropped zip: extract it
    with plain zipfile.ZipFile (fluent_window step 5b), offer
    find_folder_variants, and record the pick relative to the
    extraction."""
    from cdumm.engine.safe_extract import safe_extract_zip
    from cdumm.gui.preset_picker import descend_to_folder_variants, find_folder_variants
    scan_dir = env["tmp"] / "picker"
    with zipfile.ZipFile(zp) as zf:
        safe_extract_zip(zf, scan_dir)
    variants = find_folder_variants(descend_to_folder_variants(scan_dir))
    (leaf,) = [v for v in variants if v.name == offered]
    return _picker_import(env, leaf, zp,
                          leaf.relative_to(scan_dir).as_posix())


@pytest.mark.parametrize("rescued", [False, True],
                         ids=["archive", "rescued_sources"])
def test_reimport_finds_a_pick_from_a_zip_without_the_utf8_flag(
        env, monkeypatch, rescued):
    """UTF-8 variant names in a zip without the UTF-8 flag. The picker
    reads them as cp437, so drop_name records the cp437 reading, while
    the reimport and the startup scan extract with _open_zip_utf8 and
    see the real names. _find_best_variant would take 男性, the last
    name in sort order."""
    pack = env["tmp"] / "pack"
    _paz_dir(pack / "女性" / "0010", b"F" * 32)
    _paz_dir(pack / "男性" / "0010", b"M" * 32)
    zp = _zip_dir(pack, env["tmp"] / "Downloads" / "Cjk.zip")
    _clear_utf8_flags(zp)
    mod_id = _picker_import_from_zip(env, zp, _cp437_reading("女性"))
    assert env["db"].connection.execute(
        "SELECT drop_name FROM mods WHERE id = ?", (mod_id,)
    ).fetchone()[0] == "Cjk.zip||" + _cp437_reading("女性")
    assert _x_bin_heads(env, mod_id) == [b"FFFF"]
    if rescued:
        from cdumm.engine.configurable_scanner import scan_configurable_mods
        sources = env["game"] / "CDMods" / "sources"
        scan_configurable_mods(env["db"], sources)
        assert env["db"].connection.execute(
            "SELECT source_path FROM mods WHERE id = ?",
            (mod_id,)).fetchone()[0] == str(sources / str(mod_id))

    _mid, source = _reimport(env, monkeypatch, mod_id)
    items = _run_worker(env, monkeypatch)
    assert len(items) == 1 and items[0]["error"] is None, items
    assert set(_x_bin_heads(env, mod_id)) == {b"FFFF"}
    assert Path(source).name == "女性"


def test_variant_leaf_undoes_a_cp437_reading_of_the_pick(tmp_path):
    """The cog extracts an archive with plain zipfile too, so its label
    can be the cp437 reading of the name. Real names, and names that
    have no cp437 reading, still match as before."""
    from cdumm.gui.pages.mods_page import _variant_leaf_for_reimport
    wrapper = tmp_path / "Character Creator"
    _paz_dir(wrapper / "女性" / "0010", b"F" * 32)
    _paz_dir(wrapper / "男性" / "0010", b"M" * 32)
    (wrapper / "mod.json").write_text(
        json.dumps({"modinfo": {"title": "Character Creator"}}),
        encoding="utf-8")

    assert (_variant_leaf_for_reimport(
        tmp_path, "Character Creator/" + _cp437_reading("女性"))
        == wrapper / "女性")
    assert (_variant_leaf_for_reimport(tmp_path, _cp437_reading("男性"))
            == wrapper / "男性")
    assert _variant_leaf_for_reimport(tmp_path, "男性") == wrapper / "男性"
    assert _variant_leaf_for_reimport(tmp_path, "Café") is None
