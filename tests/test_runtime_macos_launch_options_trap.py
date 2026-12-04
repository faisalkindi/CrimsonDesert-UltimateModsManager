"""macOS loads CDUMM's runtime plugin through Steam's Launch Options
(DYLD_INSERT_LIBRARIES=<packages>/cdumm/libCdummRuntime.dylib %command%),
and dyld won't start a process whose inserted library is missing. So
"Remove runtime plugin" must not delete the dylib while Steam still loads
it, and Settings and Launch Game say so when the line points at a dylib
that isn't there (#458, PR #519; a Mac tester hit both).

Every Steam file here is a fake under tmp_path; nothing reads the real one.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import (
    _make_fake_macos_steam_game,
    _vdf_escape,
    _write_localconfig,
)

APP_ID = "3321460"


@pytest.fixture(autouse=True)
def _home_in_tmp(tmp_path, monkeypatch):
    """macos_steam_launch_options_configured also reads
    ~/Library/Application Support/Steam/userdata; keep that under tmp_path
    so only this test's localconfig.vdf is ever read."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))


def _steam_mac_game(tmp_path: Path) -> tuple[Path, Path, Path]:
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    assert dylib.is_file()
    return packages, userdata, dylib


def _launch_options(userdata: Path, value: str | None) -> None:
    """Write Crimson Desert's Launch Options (``None``: none set)."""
    body = (f'"LaunchOptions" "{_vdf_escape(value)}"' if value is not None
            else '"LastPlayed" "1"')
    _write_localconfig(userdata, "100", f'                    "{APP_ID}" {{ {body} }}')


def _configure(packages: Path, userdata: Path) -> None:
    _launch_options(userdata, ra.macos_steam_launch_options(packages))


# ── remove_runtime_plugin ────────────────────────────────────────────


def test_remove_refuses_while_steam_still_loads_the_dylib(tmp_path):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    assert ra.macos_steam_launch_options_configured(packages) is True
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(packages)
    msg = str(ei.value)
    assert msg == ra.REMOVE_PLUGIN_STEAM_LAUNCH_OPTIONS_MESSAGE
    assert "Properties > General > Launch Options" in msg
    assert "Remove again" in msg
    assert "only save the change when it closes" in msg
    assert dylib.is_file()


def test_active_runtime_state_is_still_refused_first(tmp_path):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    ra.manifest_path(packages).write_text(
        "cdumm-runtime-manifest\tv=1\n", encoding="utf-8")
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(packages)
    assert str(ei.value) == ra.REMOVE_PLUGIN_ACTIVE_MESSAGE
    assert dylib.is_file()


def test_remove_when_steam_cant_be_read_removes_and_says_to_delete_the_line(
        tmp_path):
    packages, _userdata, dylib = _steam_mac_game(tmp_path)  # no localconfig.vdf
    assert ra.macos_steam_launch_options_configured(packages) is None
    rep = ra.remove_runtime_plugin(packages)
    assert rep["removed"] == [str(dylib)]
    assert rep["kept"] == []
    assert rep["note"] == ra.REMOVE_PLUGIN_STEAM_UNVERIFIED_NOTE
    assert "or the game won't start" in rep["note"]
    assert not dylib.exists()


def test_remove_on_a_non_steam_mac_install_adds_no_note(tmp_path):
    root = tmp_path / "Games" / "Crimson Desert"
    exe = root / "Crimson Desert.app" / "Contents" / "MacOS" / "CrimsonDesert"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    dylib = packages / "cdumm" / ra.MACOS_PLUGIN_FILENAME
    dylib.parent.mkdir(parents=True)
    dylib.write_bytes(b"dylib")
    assert ra.is_macos_game_dir(packages)
    assert ra.macos_steam_launch_options_configured(packages) is None
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [str(dylib)], "kept": []}
    assert not dylib.exists()


def test_remove_when_launch_options_dont_load_it_removes_normally(tmp_path):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    assert ra.macos_steam_launch_options_configured(packages) is False
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [str(dylib)], "kept": []}
    assert not dylib.exists()


def test_remove_on_windows_never_reads_steam_launch_options(tmp_path, monkeypatch):
    game = tmp_path / "steamapps" / "common" / "Crimson Desert"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "CrimsonDesert.exe").write_bytes(b"MZ")
    asi = bin64 / ra.PLUGIN_FILENAME
    asi.write_bytes(b"asi")

    def _boom(*a, **kw):
        raise AssertionError("Windows remove read Steam's Launch Options")

    monkeypatch.setattr(ra, "macos_steam_launch_options_configured", _boom)
    assert ra.remove_runtime_plugin(game) == {"removed": [str(asi)], "kept": []}
    assert not asi.exists()


# ── macos_launch_options_plugin_missing ──────────────────────────────


@pytest.mark.parametrize(("launch", "dylib_present", "want"), [
    ("ours", False, True),     # the trap: Steam loads a dylib that isn't there
    ("ours", True, False),     # configured and installed
    ("none", False, False),    # Steam doesn't load it
    ("no_vdf", False, False),  # can't verify: not reported as missing
])
def test_plugin_missing_helper(tmp_path, launch, dylib_present, want):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    if launch == "ours":
        _configure(packages, userdata)
    elif launch == "none":
        _launch_options(userdata, None)
    if not dylib_present:
        dylib.unlink()
    assert ra.macos_launch_options_plugin_missing(packages) is want


def test_plugin_missing_helper_is_false_on_windows(tmp_path):
    game = tmp_path / "steamapps" / "common" / "Crimson Desert"
    (game / "bin64").mkdir(parents=True)
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")
    assert ra.macos_launch_options_plugin_missing(game) is False


# ── Settings > Game ──────────────────────────────────────────────────


def _settings_page(tmp_path, monkeypatch, packages):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None
    from cdumm.gui.pages import settings_page as sp_mod
    from cdumm.i18n import load as load_translations
    from cdumm.storage.database import Database

    load_translations("en")
    monkeypatch.setattr(sp_mod, "IS_MACOS", True)
    bundled = tmp_path / "bundled" / ra.MACOS_PLUGIN_FILENAME
    bundled.parent.mkdir()
    bundled.write_bytes(b"dylib")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: bundled if macos else None)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    page = sp_mod.SettingsPage()
    page.set_managers(db=db, game_dir=packages)
    return sp_mod, page, db


def test_settings_card_warns_when_steam_loads_a_missing_plugin(tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        card = page._macos_launch_opts_card
        assert not card.isHidden()
        want = tr("settings.macos_steam_launch_options_plugin_missing")
        assert want != "settings.macos_steam_launch_options_plugin_missing"
        assert card.contentLabel.text() == want
        assert "won't start" in want
        # Installed again (Apply with the setting on): back to "configured".
        dylib.write_bytes(b"dylib")
        page.refresh()
        assert card.contentLabel.text() == tr(
            "settings.macos_steam_launch_options_configured")
        page.close()
    finally:
        db.close()


def test_settings_remove_refuses_or_warns_about_the_launch_options(
        tmp_path, monkeypatch):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    shown: list[tuple[str, str, int]] = []
    for kind in ("success", "warning"):
        monkeypatch.setattr(
            sp_mod.InfoBar, kind,
            lambda *a, _k=kind, **kw: shown.append(
                (_k, kw["content"], kw["duration"])))
    try:
        # Steam still loads it: refused, dylib kept, reason shown.
        page._on_remove_runtime_plugin()
        assert dylib.is_file()
        assert shown == [("warning", ra.REMOVE_PLUGIN_STEAM_LAUNCH_OPTIONS_MESSAGE, 8000)]

        # Steam's settings unreadable: removed, and the note stays up.
        cfg = userdata / "100" / "config" / "localconfig.vdf"
        cfg.unlink()
        shown.clear()
        page._on_remove_runtime_plugin()
        assert not dylib.exists()
        assert len(shown) == 1
        kind, content, duration = shown[0]
        assert kind == "warning" and duration == -1
        assert ra.REMOVE_PLUGIN_STEAM_UNVERIFIED_NOTE in content
        page.close()
    finally:
        db.close()


# ── Launch Game ──────────────────────────────────────────────────────


def _launch_window(monkeypatch, packages):
    pytest.importorskip("PySide6.QtWidgets")
    from cdumm.gui import fluent_window as fw_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    monkeypatch.setattr(fw_mod.InfoBar, "success", lambda *a, **kw: None)
    dialogs: list[tuple[str, str, str, str]] = []
    answer = [1]

    class _Btn:
        def __init__(self) -> None:
            self.text = ""

        def setText(self, t: str) -> None:
            self.text = t

    class _FakeBox:
        def __init__(self, title, body, parent=None) -> None:
            self.title, self.body = title, body
            self.yesButton, self.cancelButton = _Btn(), _Btn()

        def exec(self) -> int:
            dialogs.append((self.title, self.body, self.yesButton.text,
                            self.cancelButton.text))
            return answer[0]

    monkeypatch.setattr(fw_mod, "MessageBox", _FakeBox)
    launched: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen",
                        lambda args, *a, **kw: launched.append(list(args)))

    cls = fw_mod.CdummWindow

    class _Window:
        _game_dir = packages
        _prompt_macos_steam_launch_options = cls._prompt_macos_steam_launch_options
        _confirm_macos_launch_without_plugin = cls._confirm_macos_launch_without_plugin
        _on_launch_game = cls._on_launch_game

        def _hide_for_game_launch(self) -> None:
            pass

    return _Window(), dialogs, answer, launched


def test_launch_game_warns_and_can_cancel_when_the_plugin_is_missing(
        tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    win, dialogs, answer, launched = _launch_window(monkeypatch, packages)

    answer[0] = 1  # "Don't Launch"
    win._on_launch_game()
    assert launched == []
    assert len(dialogs) == 1
    title, body, yes, no = dialogs[0]
    assert title == tr("macos_runtime.plugin_missing_title")
    assert str(dylib) in body
    assert "won't start" in body
    assert (yes, no) == (tr("macos_runtime.dont_launch"),
                         tr("macos_runtime.launch_anyway"))

    answer[0] = 0  # "Launch Anyway" (e.g. the line was just deleted in Steam)
    win._on_launch_game()
    assert launched == [["open", f"steam://rungameid/{APP_ID}"]]


def test_launch_game_does_not_warn_when_the_plugin_is_there(tmp_path, monkeypatch):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    win, dialogs, _answer, launched = _launch_window(monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [["open", f"steam://rungameid/{APP_ID}"]]
