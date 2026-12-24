"""Small, self-contained synthetic installations used by fork tests."""
from __future__ import annotations

import ctypes
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FakeGame:
    root: Path
    bin64: Path
    meta: Path
    dmm: Path
    save_root: Path
    library: Path
    vanilla: Path
    deltas: Path
    database: Path
    app_data: Path
    source: Path
    stage: Path
    mode: str


def _mark_sparse(path: Path) -> None:
    if os.name != "nt":
        raise OSError("the pinned sparse game executable requires NTFS")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_void_p)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.DeviceIoControl.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                         ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p)
    kernel32.DeviceIoControl.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateFileW(
        str(path), 0x40000000, 0x7, None, 3, 0x80, None
    )
    invalid = ctypes.c_void_p(-1).value
    if handle == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        returned = ctypes.c_ulong()
        if not kernel32.DeviceIoControl(
            handle, 0x900C4, None, 0, None, 0, ctypes.byref(returned), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def _write_sparse_pe(path: Path) -> None:
    from tests.test_runtime_apply import _make_pe64

    exe_size = 326_183_832
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        stream.write(_make_pe64(
            pe_timestamp=0x6B2386B5,
            size_of_image=0x13C1F000,
            total_size=0x1000,
        ))
    _mark_sparse(path)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_void_p)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.SetFilePointerEx.argtypes = (ctypes.c_void_p, ctypes.c_int64,
                                          ctypes.POINTER(ctypes.c_int64), ctypes.c_uint32)
    kernel32.SetFilePointerEx.restype = ctypes.c_int
    kernel32.SetEndOfFile.argtypes = (ctypes.c_void_p,)
    kernel32.SetEndOfFile.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateFileW(str(path), 0x40000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if (not kernel32.SetFilePointerEx(handle, exe_size, None, 0)
                or not kernel32.SetEndOfFile(handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)
    allocated = path.stat().st_blocks * 512 if hasattr(path.stat(), "st_blocks") else None
    if allocated is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCompressedFileSizeW.argtypes = (ctypes.c_wchar_p,
                                                     ctypes.POINTER(ctypes.c_uint32))
        kernel32.GetCompressedFileSizeW.restype = ctypes.c_uint32
        ctypes.set_last_error(0)
        high = ctypes.c_uint32()
        low = kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(high))
        if low == 0xFFFFFFFF and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        allocated = (high.value << 32) | low
    if allocated > 2_097_152:
        raise AssertionError(f"synthetic executable is not sparse: {allocated} bytes allocated")


def make_20703_game(
    root: Path,
    *,
    textures: bool = False,
    tables: bool = False,
    mode: str = "cdumm",
) -> FakeGame:
    """Create a pinned 2.07.03 game plus independent DMM, save and library trees."""
    if mode not in {"cdumm", "dmm"}:
        raise ValueError(f"unsupported fixture mode: {mode}")

    from cdumm.engine.runtime_apply import read_game_build_id
    from tests.test_game204_signed_index_safety import _compact_papgt
    from tests.test_runtime_apply import (
        _build_nested_pamt,
        _make_minimal_pathc,
        _make_uncompressed_dds,
    )
    from tests.test_runtime_plugin_builds import REAL_20703

    game = root / "game"
    bin64 = game / "bin64"
    meta = game / "meta"
    bin64.mkdir(parents=True)
    meta.mkdir()
    _write_sparse_pe(bin64 / "CrimsonDesert.exe")
    (meta / "0.paver").write_bytes(bytes.fromhex(
        "0200070003000100000006000000646c635f30311000000048a5b8b0"
    ))
    folders = ["0008"]

    pamt, paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>100</speed><label>vanilla</label></config>\n")
    ])
    (game / "0008").mkdir()
    (game / "0008" / "0.pamt").write_bytes(pamt)
    (game / "0008" / "0.paz").write_bytes(paz)

    if tables:
        table_pamt, table_paz = _build_nested_pamt([
            ("iteminfo.staticinfobody", b"synthetic table body"),
            ("iteminfo.staticinfoheader", b"synthetic table header"),
        ])
        (game / "0009").mkdir()
        folders.append("0009")
        (game / "0009" / "0.pamt").write_bytes(table_pamt)
        (game / "0009" / "0.paz").write_bytes(table_paz)

    if textures:
        dds_path = "/ui/hud/test.dds"
        texture = _make_uncompressed_dds(
            32, 32, dx10=True, dxgi_format=28, m_vals=(1, 2, 3, 4)
        )
        texture_pamt, texture_paz = _build_nested_pamt([("ui/hud/test.dds", texture)])
        (game / "0012").mkdir()
        folders.append("0012")
        (game / "0012" / "0.pamt").write_bytes(texture_pamt)
        (game / "0012" / "0.paz").write_bytes(texture_paz)
        (meta / "0.pathc").write_bytes(_make_minimal_pathc([dds_path]))
    (meta / "0.papgt").write_bytes(_compact_papgt(tuple(folders)))

    dmm = root / "DMM"
    dmm.mkdir()
    (dmm / "DMM.exe").write_bytes(b"inert synthetic DMM executable")
    (dmm / "settings.ini").write_text("[synthetic]\n", encoding="utf-8")
    (bin64 / "winmm.dll").write_bytes(b"inert synthetic loader")
    (bin64 / "CdummRuntime.asi").write_bytes(b"inert synthetic runtime plugin")
    if mode == "dmm":
        (bin64 / "CdummRuntime.asi").rename(bin64 / "CdummRuntime.asi.disabled")
        (bin64 / "DmmRuntime.asi").write_bytes(b"active synthetic DMM runtime")
    else:
        (bin64 / "DmmRuntime.asi.disabled").write_bytes(b"parked synthetic DMM runtime")
    save_root = root / "Local" / "Pearl Abyss" / "Crimson Desert" / "save"
    save_root.mkdir(parents=True)
    (save_root / "slot01.sav").write_bytes(b"synthetic save")
    (save_root.parent / "parent.sentinel").write_bytes(b"protected parent")
    library = root / "Library"
    vanilla = library / "vanilla"
    deltas = library / "deltas"
    vanilla.mkdir(parents=True)
    deltas.mkdir()
    database = library / "cdumm.db"
    from cdumm.storage.config import Config
    from cdumm.storage.database import Database
    db = Database(database)
    db.initialize()
    config = Config(db)
    for key, value in (("game_directory", str(game)), ("cdmods_path", str(library)),
                       ("runtime_plugin_signed_installs", "true"),
                       ("inplace_signed_installs", "false")):
        config.set(key, value)
    db.close()
    app_data = root / "Local" / "cdumm"
    app_data.mkdir(parents=True)
    (app_data / "game_dir.txt").write_text(str(game), encoding="utf-8")
    (app_data / "cdmods_path.txt").write_text(str(library), encoding="utf-8")
    (app_data / ".wizard_done").write_text("1", encoding="utf-8")
    source = root / "source"
    stage = root / "stage"
    source.mkdir()
    stage.mkdir()

    build = read_game_build_id(game)
    if build != REAL_20703:
        raise AssertionError(f"synthetic game pin mismatch: {build!r}")
    return FakeGame(game, bin64, meta, dmm, save_root, library, vanilla, deltas,
                    database, app_data, source, stage, mode)


def tree_state(root: Path) -> dict[str, dict[str, object]]:
    """Capture node kind, case, attributes, mtime and streamed file digest."""
    root_stat = root.lstat()
    if root.is_symlink() or getattr(root_stat, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"refusing to scan linked root: {root}")
    nodes: dict[str, dict[str, object]] = {}
    pending = [root]
    while pending:
        parent = pending.pop()
        with os.scandir(parent) as entries:
            children = sorted(entries, key=lambda item: item.name.casefold())
        for entry in children:
            path = Path(entry.path)
            rel = path.relative_to(root).as_posix()
            stat = entry.stat(follow_symlinks=False)
            attributes = getattr(stat, "st_file_attributes", 0)
            is_link = entry.is_symlink() or bool(attributes & 0x400)
            if is_link:
                nodes[rel] = {
                    "kind": "link",
                    "name": path.name,
                    "attributes": attributes,
                    "identity": (stat.st_dev, stat.st_ino),
                    "target": os.readlink(path),
                }
                continue
            record: dict[str, object] = {
                "kind": "directory" if entry.is_dir(follow_symlinks=False) else "file",
                "name": entry.name,
                "attributes": attributes,
                "identity": (stat.st_dev, stat.st_ino),
            }
            if entry.is_file(follow_symlinks=False):
                record["mtime_ns"] = stat.st_mtime_ns
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                record["sha256"] = digest.hexdigest()
                record["size"] = stat.st_size
            nodes[rel] = record
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
    return nodes


def assert_only_changed(
    before: dict[str, dict[str, object]],
    after: dict[str, dict[str, object]],
    *,
    files: tuple[str, ...] = (),
    subtrees: tuple[str, ...] = (),
) -> set[str]:
    """Return changed paths and assert each lies within an explicitly allowed path."""
    changed = {
        path for path in before.keys() | after.keys()
        if before.get(path) != after.get(path)
    }
    allowed_files = set(files)
    allowed_subtrees = tuple(item.rstrip("/") for item in subtrees)
    unexpected = {
        path for path in changed
        if path not in allowed_files
        and not any(path == prefix or path.startswith(prefix + "/") for prefix in allowed_subtrees)
    }
    assert not unexpected, f"unexpected changed paths: {sorted(unexpected)}"
    return changed


def write_speed_patch(bed: FakeGame) -> Path:
    """Write a recognized PAZ-folder mod outside CDUMM's library."""
    from tests.test_runtime_apply import _build_nested_pamt
    patch = bed.source / "Speed Patch"
    (patch / "0008").mkdir(parents=True)
    (pamt, paz) = _build_nested_pamt([
        ("ui/hud/config.xml", b"<config><speed>7</speed><label>vanilla</label></config>\n")
    ])
    (patch / "0008" / "0.pamt").write_bytes(pamt)
    (patch / "0008" / "0.paz").write_bytes(paz)
    return patch
