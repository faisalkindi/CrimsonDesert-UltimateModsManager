"""macOS loads CDUMM's runtime plugin through Steam's Launch Options
(DYLD_INSERT_LIBRARIES=<packages>/cdumm/libCdummRuntime.dylib %command%),
and dyld won't start a process whose inserted library is missing. So
"Remove runtime plugin" must not delete the dylib while Steam still loads
it, Settings mustn't hand out the line before the dylib is installed, and
Settings, Launch Game and the CLI say so when the line points at a dylib
that isn't there (#458, PR #519; a Mac tester hit both directions).

Every Steam file here is a fake under tmp_path; nothing reads the real one.
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import (
    _make_fake_macos_steam_game,
    _vdf_escape,
    _write_localconfig,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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


def _launch_options(userdata: Path, value: str | None, acct: str = "100") -> None:
    """Write Crimson Desert's Launch Options (``None``: none set)."""
    body = (f'"LaunchOptions" "{_vdf_escape(value)}"' if value is not None
            else '"LastPlayed" "1"')
    _write_localconfig(userdata, acct, f'                    "{APP_ID}" {{ {body} }}')


def _configure(packages: Path, userdata: Path, acct: str = "100") -> None:
    _launch_options(userdata, ra.macos_steam_launch_options(packages), acct)


def _moved_install_line(tmp_path: Path) -> tuple[str, str]:
    """Launch Options naming the dylib of an install folder that is gone
    (Steam's "Move install folder", or another game folder)."""
    old = tmp_path / "OldLibrary" / "steamapps" / "common" / "Crimson Desert"
    old_dylib = str(old / "packages" / "cdumm" / ra.MACOS_PLUGIN_FILENAME)
    return f"DYLD_INSERT_LIBRARIES={shlex.quote(old_dylib)} %command%", old_dylib


def _bundle_dylib(tmp_path: Path, monkeypatch, bundled: bool = True) -> None:
    """Make this CDUMM build carry (or leave out) the macOS dylib, which
    decides whether the runtime plugin setting is offered."""
    src = tmp_path / "bundled" / ra.MACOS_PLUGIN_FILENAME
    if bundled:
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"dylib")
    monkeypatch.setattr(
        ra, "_find_bundled_runtime_plugin",
        lambda *, macos=False: src if (macos and bundled) else None)


# ── remove_runtime_plugin ────────────────────────────────────────────


def test_remove_refuses_while_steam_still_loads_the_dylib(tmp_path):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    assert ra.macos_steam_launch_options_configured(packages) is True
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(packages)
    msg = str(ei.value)
    # One Steam account: nothing to tell apart, so no account folder named.
    assert msg == ra.REMOVE_PLUGIN_STEAM_LAUNCH_OPTIONS_MESSAGE
    assert "Properties > General > Launch Options" in msg
    assert "Remove again" in msg
    assert "only save the change when it closes" in msg
    assert dylib.is_file()


def test_remove_refusal_names_the_steam_account_holding_the_line(tmp_path):
    """Steam keeps Launch Options per account: with two accounts, the
    refusal says which one still loads the plugin."""
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, None, acct="11111111")
    _configure(packages, userdata, acct="22222222")
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(packages)
    msg = str(ei.value)
    assert msg.startswith(ra.REMOVE_PLUGIN_STEAM_LAUNCH_OPTIONS_MESSAGE)
    assert "22222222" in msg
    assert str(userdata / "22222222" / "config" / "localconfig.vdf") in msg
    assert "11111111" not in msg
    assert "signed in to that Steam account" in msg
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


def test_remove_when_saved_launch_options_dont_load_it_notes_unsaved_lines(
        tmp_path):
    """Steam may only write localconfig.vdf when it closes, so "not loaded"
    can be a line added this session: removed, with a note to check."""
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    assert ra.macos_steam_launch_options_configured(packages) is False
    rep = ra.remove_runtime_plugin(packages)
    assert rep["removed"] == [str(dylib)]
    assert rep["kept"] == []
    assert rep["note"] == ra.REMOVE_PLUGIN_STEAM_UNSAVED_NOTE
    assert "since Steam last started" in rep["note"]
    assert "won't start" in rep["note"]
    assert not dylib.exists()


def test_remove_with_no_dylib_and_launch_options_not_loading_it_has_no_note(
        tmp_path):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    dylib.unlink()
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [], "kept": []}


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
    monkeypatch.setattr(ra, "macos_launch_options_state", _boom)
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
    assert (ra.macos_launch_options_missing_dylib(packages)
            == (str(dylib) if want else None))


def test_plugin_missing_helper_is_false_on_windows(tmp_path):
    game = tmp_path / "steamapps" / "common" / "Crimson Desert"
    (game / "bin64").mkdir(parents=True)
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")
    assert ra.macos_launch_options_plugin_missing(game) is False


def test_plugin_missing_when_the_line_names_a_moved_install(tmp_path):
    """The line names another folder's dylib (Steam moved the game, or the
    game folder changed): this install's dylib is there, but dyld still
    can't load the one named, so the game won't start. Remove isn't
    refused: the dylib it deletes isn't the one Steam loads."""
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    line, old_dylib = _moved_install_line(tmp_path)
    _launch_options(userdata, line)
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False
    assert state.missing == (old_dylib,)
    assert ra.macos_launch_options_missing_dylib(packages) == old_dylib
    assert ra.macos_launch_options_plugin_missing(packages) is True
    # The old folder's dylib is back: nothing missing.
    Path(old_dylib).parent.mkdir(parents=True)
    Path(old_dylib).write_bytes(b"dylib")
    assert ra.macos_launch_options_plugin_missing(packages) is False
    assert ra.remove_runtime_plugin(packages)["removed"] == [str(dylib)]


def test_plugin_missing_ignores_other_libraries_in_the_line(tmp_path):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    other = tmp_path / "elsewhere" / "libSomethingElse.dylib"
    _launch_options(userdata, f"DYLD_INSERT_LIBRARIES={shlex.quote(str(other))} %command%")
    assert ra.macos_launch_options_state(packages).missing == ()
    assert ra.macos_launch_options_plugin_missing(packages) is False


def test_plugin_missing_helper_reuses_a_state_already_read(tmp_path, monkeypatch):
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    state = ra.macos_launch_options_state(packages)

    def _boom(*a, **kw):
        raise AssertionError("re-read Steam's localconfig.vdf")

    monkeypatch.setattr(ra, "macos_launch_options_state", _boom)
    assert ra.macos_launch_options_plugin_missing(packages, state=state) is True


@pytest.mark.parametrize("bundled", [True, False])
def test_plugin_missing_message_points_at_the_setting_only_when_offered(
        tmp_path, monkeypatch, bundled):
    _bundle_dylib(tmp_path, monkeypatch, bundled)
    msg = ra.launch_options_plugin_missing_message("/x/libCdummRuntime.dylib")
    assert "/x/libCdummRuntime.dylib" in msg
    assert "won't start" in msg
    assert "Launch Options" in msg
    assert ("through the CDUMM runtime plugin" in msg) is bundled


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
    _bundle_dylib(tmp_path, monkeypatch)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    page = sp_mod.SettingsPage()
    page.set_managers(db=db, game_dir=packages)
    return sp_mod, page, db


def _card_text(page) -> str:
    return page._macos_launch_opts_card.contentLabel.text()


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
        assert _card_text(page) == want
        assert "won't start" in want
        assert "at least one mod enabled" in want
        # Installed again (Apply with the setting on): back to "configured".
        dylib.write_bytes(b"dylib")
        page.refresh()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_configured")
        page.close()
    finally:
        db.close()


def test_settings_card_warns_about_a_line_naming_a_moved_install(
        tmp_path, monkeypatch):
    """This install's dylib is there, so Copy stays on: the user needs this
    install's line to replace the stale one."""
    from cdumm.i18n import tr

    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, _moved_install_line(tmp_path)[0])
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_plugin_missing")
        assert page._macos_launch_opts_card.button.isEnabled()
        page.close()
    finally:
        db.close()


@pytest.mark.parametrize("launch", ["none", "no_vdf"])
def test_settings_card_says_apply_first_before_the_dylib_is_installed(
        tmp_path, monkeypatch, launch):
    """The tester's path in: the card said "Required ... Paste" with no
    dylib installed, and pasting that line stopped the game from starting.
    Now it says to Apply first, and Copy waits for the dylib."""
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    if launch == "none":
        _launch_options(userdata, None)
    dylib.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        want = tr("settings.macos_steam_launch_options_install_first")
        assert want != "settings.macos_steam_launch_options_install_first"
        assert _card_text(page) == want
        assert "stop the game from starting" in want
        assert not page._macos_launch_opts_card.button.isEnabled()
        # Apply installs the dylib: Copy is offered with the usual subtitle.
        dylib.write_bytes(b"dylib")
        page.refresh()
        assert page._macos_launch_opts_card.button.isEnabled()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_missing" if launch == "none"
            else "settings.macos_steam_launch_options_unverified")
        page.close()
    finally:
        db.close()


def test_settings_copy_refuses_before_the_dylib_is_installed(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    dylib.unlink()
    sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    shown: list[tuple[str, str, int]] = []
    for kind in ("success", "warning"):
        monkeypatch.setattr(
            sp_mod.InfoBar, kind,
            lambda *a, _k=kind, **kw: shown.append(
                (_k, kw["content"], kw["duration"])))
    try:
        QtWidgets.QApplication.clipboard().setText("untouched")
        page._on_copy_macos_launch_options()
        assert QtWidgets.QApplication.clipboard().text() == "untouched"
        assert shown == [("warning",
                          tr("settings.macos_steam_launch_options_install_first"), -1)]
        page.close()
    finally:
        db.close()


def test_settings_card_reads_steam_settings_once(tmp_path, monkeypatch):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    calls: list[str] = []
    real = ra._extract_steam_app_launch_options
    monkeypatch.setattr(ra, "_extract_steam_app_launch_options",
                        lambda text, app_id: calls.append(app_id) or real(text, app_id))
    try:
        page._update_macos_launch_options_status()
        assert calls == [APP_ID]  # one localconfig.vdf, read once
        page.close()
    finally:
        db.close()


def test_settings_card_refreshes_when_the_page_is_shown(tmp_path, monkeypatch):
    """An Apply installs the dylib while another page is up; the card must
    not keep saying it isn't installed."""
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        page.show()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_plugin_missing")
        page.hide()
        dylib.write_bytes(b"dylib")  # Apply, elsewhere
        page.show()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_configured")
        page.close()
    finally:
        db.close()


def test_settings_remove_refuses_or_warns_about_the_launch_options(
        tmp_path, monkeypatch):
    from cdumm.i18n import tr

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
        # Steam still loads it: refused, dylib kept, and the reason (steps
        # to take in Steam first) stays until it is closed.
        page._on_remove_runtime_plugin()
        assert dylib.is_file()
        assert shown == [("warning", ra.REMOVE_PLUGIN_STEAM_LAUNCH_OPTIONS_MESSAGE, -1)]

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
        # The card no longer offers a line for the dylib just removed.
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_install_first")
        assert not page._macos_launch_opts_card.button.isEnabled()
        page.close()
    finally:
        db.close()


# ── Launch Game ──────────────────────────────────────────────────────


def _launch_window(tmp_path, monkeypatch, packages, *, bundled: bool = True):
    pytest.importorskip("PySide6.QtWidgets")
    from cdumm.gui import fluent_window as fw_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    monkeypatch.setattr(fw_mod.InfoBar, "success", lambda *a, **kw: None)
    _bundle_dylib(tmp_path, monkeypatch, bundled)
    dialogs: list[tuple[str, str, str, str]] = []
    answer = ["dont_launch"]

    class _Signal:
        def __init__(self) -> None:
            self.slots: list = []

        def connect(self, slot) -> None:
            self.slots.append(slot)

        def emit(self) -> None:
            for slot in self.slots:
                slot()

    class _Btn:
        def __init__(self) -> None:
            self.text = ""
            self.clicked = _Signal()

        def setText(self, t: str) -> None:
            self.text = t

    class _FakeBox:
        """Stands in for qfluentwidgets' MessageBox: "dont_launch" clicks
        yesButton (accepted), "launch_anyway" clicks cancelButton and
        "escape" rejects without a click (both return 0, like exec())."""

        def __init__(self, title, body, parent=None) -> None:
            self.title, self.body = title, body
            self.yesButton, self.cancelButton = _Btn(), _Btn()

        def exec(self) -> int:
            dialogs.append((self.title, self.body, self.yesButton.text,
                            self.cancelButton.text))
            if answer[0] == "dont_launch":
                self.yesButton.clicked.emit()
                return 1
            if answer[0] == "launch_anyway":
                self.cancelButton.clicked.emit()
            return 0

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


def test_launch_game_warns_and_only_launch_anyway_launches(tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)

    answer[0] = "dont_launch"
    win._on_launch_game()
    assert launched == []
    assert len(dialogs) == 1
    title, body, yes, no = dialogs[0]
    assert title == tr("macos_runtime.plugin_missing_title")
    assert body == tr("macos_runtime.plugin_missing_launch_body", path=str(dylib))
    assert str(dylib) in body
    assert "won't start" in body
    assert "at least one mod enabled" in body
    assert (yes, no) == (tr("macos_runtime.dont_launch"),
                         tr("macos_runtime.launch_anyway"))

    # Esc or closing the dialog: rejected without a click, so no launch.
    answer[0] = "escape"
    win._on_launch_game()
    assert launched == []

    answer[0] = "launch_anyway"  # e.g. the line was just deleted in Steam
    win._on_launch_game()
    assert launched == [["open", f"steam://rungameid/{APP_ID}"]]


def test_launch_game_body_doesnt_point_at_a_hidden_setting(tmp_path, monkeypatch):
    """A build without the dylib hides the runtime plugin setting: the
    dialog only says to delete the line."""
    from cdumm.i18n import tr

    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    win, dialogs, _answer, launched = _launch_window(
        tmp_path, monkeypatch, packages, bundled=False)
    assert not ra.runtime_route_offered(is_macos=True)
    win._on_launch_game()
    assert launched == []
    body = dialogs[0][1]
    assert body == tr("macos_runtime.plugin_missing_launch_body_no_route",
                      path=str(dylib))
    assert "through the CDUMM runtime plugin" not in body
    assert "delete the line" in body


def test_launch_game_warns_about_a_line_naming_a_moved_install(tmp_path, monkeypatch):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    line, old_dylib = _moved_install_line(tmp_path)
    _launch_options(userdata, line)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert launched == []
    assert old_dylib in dialogs[0][1]


def test_launch_game_does_not_warn_when_the_plugin_is_there(tmp_path, monkeypatch):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [["open", f"steam://rungameid/{APP_ID}"]]


def test_launch_game_launches_when_the_check_cant_read(tmp_path, monkeypatch):
    """A read error in the check mustn't turn Launch Game into an error."""
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)

    def _denied(*a, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(ra, "macos_launch_options_missing_dylib", _denied)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [["open", f"steam://rungameid/{APP_ID}"]]


def _real_dialog_proceeds(tmp_path, monkeypatch, action: str) -> bool:
    """Run _confirm_macos_launch_without_plugin with qfluentwidgets' real
    MessageBox and answer it with ``action``: a key name, or "click" for
    the Launch Anyway button."""
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None
    from cdumm.gui import fluent_window as fw_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    _bundle_dylib(tmp_path, monkeypatch)
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()

    win = QtWidgets.QWidget()
    win._game_dir = packages
    win.resize(900, 700)
    win.show()
    seen: list[str] = []
    tries = [0]

    def _dialog():
        boxes = [w for w in win.findChildren(QtWidgets.QDialog)
                 if type(w).__name__ == "MessageBox" and w.isVisible()]
        return boxes[0] if boxes else None

    def _answer():
        dlg = _dialog()
        if dlg is None:
            tries[0] += 1
            if tries[0] < 100:
                QTimer.singleShot(50, _answer)
            return
        seen.append(action)
        if action == "click":
            dlg.cancelButton.click()
        else:
            QTest.keyClick(dlg.focusWidget() or dlg, getattr(Qt.Key, action))

    def _watchdog():
        dlg = _dialog()
        if dlg is not None:
            seen.append("watchdog")
            dlg.done(77)

    QTimer.singleShot(100, _answer)
    QTimer.singleShot(8000, _watchdog)
    try:
        proceed = fw_mod.CdummWindow._confirm_macos_launch_without_plugin(win)
    finally:
        win.close()
    assert seen == [action], seen
    return proceed


@pytest.mark.parametrize(("action", "want"), [
    ("Key_Escape", False),  # was True: Esc launched into the failure
    ("Key_Return", False),
    ("click", True),
])
def test_real_dialog_launches_only_on_launch_anyway(tmp_path, monkeypatch,
                                                    action, want):
    assert _real_dialog_proceeds(tmp_path, monkeypatch, action) is want


# ── cdumm launch-game (CLI) ──────────────────────────────────────────


def _cli_launch(tmp_path, monkeypatch, packages, *, force: bool = False):
    from cdumm import cli
    from cdumm.engine import launcher

    cdmods = tmp_path / "CDMods"
    cdmods.mkdir(exist_ok=True)
    if not (cdmods / "cdumm.db").exists():
        (cdmods / "cdumm.db").write_bytes(b"")
    monkeypatch.setattr(cli, "_enforce_mutation_guards", lambda **kw: None)
    monkeypatch.setattr(cli, "_resolve_game_dir", lambda override: packages)
    monkeypatch.setattr(cli, "get_cdmods_root", lambda cfg, gd: cdmods)
    monkeypatch.setattr(cli, "_run_apply_worker", lambda *a, **kw: [])
    launched: list[Path] = []
    monkeypatch.setattr(launcher, "launch_game", launched.append)
    args = type("A", (), {"game_dir": str(packages), "force": force})()
    with pytest.raises(SystemExit) as exc:
        cli.cmd_launch_game(args)
    return exc.value.code, launched


def test_cli_launch_game_refuses_when_steam_loads_a_missing_plugin(
        tmp_path, monkeypatch, capsys):
    _bundle_dylib(tmp_path, monkeypatch)
    packages, userdata, dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 1
    assert launched == []
    err = capsys.readouterr().err
    assert ra.launch_options_plugin_missing_message(str(dylib)) in err
    assert "--force" in err

    code, launched = _cli_launch(tmp_path, monkeypatch, packages, force=True)
    assert code == 0
    assert launched == [packages]


def test_cli_launch_game_launches_when_the_plugin_is_there(tmp_path, monkeypatch):
    packages, userdata, _dylib = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 0
    assert launched == [packages]
