"""UNIVERSE69 (Nexus) — OptiScaler ships its own winmm.dll proxy.
CDUMM's ASI page used to auto-reinstall its bundled winmm on every
refresh, overwriting OptiScaler's. Adding an opt-out avoids the fight.

This test covers the gating logic itself — no need to boot the full
ASI page or construct a bin64 with an actual loader. The invariant:
when ``asi_auto_install_loader=false`` is set in the Config KV table,
``AsiPage._install_bundled_loader`` returns without touching the
filesystem.
"""
from __future__ import annotations

import sys

import pytest
from pathlib import Path

from cdumm.storage.config import Config
from cdumm.storage.database import Database

pytest_qt = pytest.importorskip("pytestqt")

# The ASI loader installs a Win32 ``winmm.dll`` proxy that hooks
# ``CrimsonDesert.exe``. There's no equivalent outside Windows —
# the native macOS build has no Windows exe to inject into, and
# the native Linux build deliberately stays out of the Proton/Wine
# prefix that would otherwise host such a proxy. Accordingly,
# ``_install_bundled_loader`` short-circuits on ``not IS_WINDOWS``.
# The toggle-gating tests below assume the install path actually
# fires; skip them on every non-Windows host.
pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="ASI loader auto-install short-circuits on non-Windows; "
           "the toggle gating logic is Windows-only.")


def _build_page_with_db(qtbot, db: Database, bin64: Path):
    from cdumm.asi.asi_manager import AsiManager
    from cdumm.gui.pages.asi_page import AsiPluginsPage
    page = AsiPluginsPage()
    qtbot.addWidget(page)
    page._db = db
    page._asi_manager = AsiManager(bin64)
    bin64.mkdir(parents=True, exist_ok=True)
    return page


def test_toggle_off_skips_winmm_install(qtbot, tmp_path):
    db = Database(tmp_path / "test.db")
    db.initialize()
    Config(db).set("asi_auto_install_loader", "false")

    bin64 = tmp_path / "bin64"
    page = _build_page_with_db(qtbot, db, bin64)
    page._install_bundled_loader()

    assert not (bin64 / "winmm.dll").exists(), (
        "asi_auto_install_loader=false must leave bin64/winmm.dll alone "
        "so OptiScaler's own loader isn't overwritten")
    db.close()


def test_toggle_unset_still_installs(qtbot, tmp_path):
    """Absence of the key must mean default-ON so pre-v3.1.4 users
    don't silently lose their ASI loader on upgrade."""
    db = Database(tmp_path / "test.db")
    db.initialize()

    bin64 = tmp_path / "bin64"
    page = _build_page_with_db(qtbot, db, bin64)
    page._install_bundled_loader()

    # bundled winmm.dll exists in the source tree; asi_page resolves
    # it relative to the cdumm package root. If the source file is
    # present the install ran; otherwise the method early-returned
    # for a non-bug reason and we can't tell either way.
    from pathlib import Path as _P
    import cdumm as _cdumm_pkg
    bundled = _P(_cdumm_pkg.__file__).resolve().parents[2] / "asi_loader" / "winmm.dll"
    if bundled.exists():
        assert (bin64 / "winmm.dll").exists(), (
            "default-ON (unset key) must install bundled winmm.dll")
    db.close()


def test_toggle_on_installs_loader(qtbot, tmp_path):
    """Explicit 'true' behaves the same as unset — install runs."""
    db = Database(tmp_path / "test.db")
    db.initialize()
    Config(db).set("asi_auto_install_loader", "true")

    bin64 = tmp_path / "bin64"
    page = _build_page_with_db(qtbot, db, bin64)
    page._install_bundled_loader()

    from pathlib import Path as _P
    import cdumm as _cdumm_pkg
    bundled = _P(_cdumm_pkg.__file__).resolve().parents[2] / "asi_loader" / "winmm.dll"
    if bundled.exists():
        assert (bin64 / "winmm.dll").exists()
    db.close()


# winmm.dll is dinput8.dll of Ultimate-ASI-Loader-NoPDB_x64.zip, release
# v9.7.4 (github.com/ThirteenAG/Ultimate-ASI-Loader). The co-op mod CDMP
# ships the same file, and its launcher refuses any other winmm.dll.
LOADER_SHA256 = (
    "031a3e5576d91dce1e438d36b9a3d462c7334ab4791990a8ff1e3ddc0e132daf")


def _bundled_loader() -> Path:
    return Path(__file__).resolve().parents[1] / "asi_loader" / "winmm.dll"


def test_bundled_loader_is_the_released_file():
    import hashlib
    data = _bundled_loader().read_bytes()
    assert hashlib.sha256(data).hexdigest() == LOADER_SHA256


def test_older_loader_is_updated_once(qtbot, tmp_path, monkeypatch):
    """Another loader is replaced by the bundled one, and the next refresh
    leaves it alone."""
    import shutil
    db = Database(tmp_path / "test.db")
    db.initialize()
    bin64 = tmp_path / "bin64"
    page = _build_page_with_db(qtbot, db, bin64)
    (bin64 / "winmm.dll").write_bytes(b"an older loader")

    copies = []
    real = shutil.copy2
    monkeypatch.setattr(shutil, "copy2", lambda *a, **k: (
        copies.append(a), real(*a, **k))[1])
    page._install_bundled_loader()
    assert ((bin64 / "winmm.dll").read_bytes()
            == _bundled_loader().read_bytes())
    page._install_bundled_loader()
    assert len(copies) == 1
    db.close()
