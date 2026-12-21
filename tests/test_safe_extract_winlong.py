"""Extended-length path prefixing for Windows extraction (#570, KoboltHai).

A deeply nested VFS mod tree (``character/motion/2_mon/.../<long>.paa``)
combines with CDUMM's own ``CDMods/_import_staging/<32-hex-uuid>/`` root to
push the extracted path past Windows' 260-char MAX_PATH, so plain
``os.mkdir``/``open`` fail with ``[Errno 2] No such file or directory`` on
any machine that hasn't had the "Enable Win32 long paths" policy turned on.
``win_long_path`` opts a single call in to the ``\\\\?\\`` extended-length
convention, which needs no such policy. Machine-independent: it only checks
the string transformation (gated by ``os.name``), not an actual MAX_PATH
failure, since Linux has no such limit to reproduce.
"""
from __future__ import annotations

from cdumm.engine import safe_extract


def test_winlong_prefixes_drive_path_on_windows(monkeypatch):
    monkeypatch.setattr(safe_extract.os, "name", "nt")
    assert (
        safe_extract.win_long_path(r"C:\CDMods\_import_staging\abc\0009\x.paa")
        == "\\\\?\\C:\\CDMods\\_import_staging\\abc\\0009\\x.paa"
    )


def test_winlong_prefixes_unc_path_on_windows(monkeypatch):
    monkeypatch.setattr(safe_extract.os, "name", "nt")
    assert (
        safe_extract.win_long_path(r"\\server\share\mods\x.paa")
        == "\\\\?\\UNC\\server\\share\\mods\\x.paa"
    )


def test_winlong_is_idempotent_if_already_prefixed(monkeypatch):
    monkeypatch.setattr(safe_extract.os, "name", "nt")
    already = "\\\\?\\C:\\CDMods\\x.paa"
    assert safe_extract.win_long_path(already) == already


def test_winlong_is_a_noop_outside_windows(monkeypatch):
    monkeypatch.setattr(safe_extract.os, "name", "posix")
    long_posix_path = "/home/user/game/CDMods/_import_staging/abc/0009/x.paa"
    assert safe_extract.win_long_path(long_posix_path) == long_posix_path


def test_winlong_accepts_path_objects(monkeypatch):
    from pathlib import PureWindowsPath

    monkeypatch.setattr(safe_extract.os, "name", "nt")
    p = PureWindowsPath(r"C:\CDMods\x.paa")
    assert safe_extract.win_long_path(p) == "\\\\?\\C:\\CDMods\\x.paa"


def test_the_staging_folder_name_is_short(tmp_path):
    """Everything after extraction opens the staged files by plain path, so
    the staging folder's own name counts against MAX_PATH too: #570's file
    was 266 characters with a 32-character uuid folder, 242 with 8."""
    from pathlib import Path

    from cdumm.engine.import_handler import import_staging_dir

    with import_staging_dir(tmp_path) as staging:
        name = Path(staging).name
        assert Path(staging).parent.name == "_import_staging"
    assert len(name) == 8
    assert all(c in "0123456789abcdef" for c in name)
