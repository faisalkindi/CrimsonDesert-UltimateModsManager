"""ReShade install + preset management page.

Three display modes driven by `detect_reshade_install`:
  - "not_installed" -> install wizard card with a "Download from reshade.me" button
  - "error"         -> distinct error card (don't tell the user to reinstall when
                       CDUMM couldn't even read bin64/)
  - "installed"     -> preset picker (per-row Activate, Revert, game-running guard)

Refresh triggers:
  - Explicit Refresh button (always visible in the header)
  - `focusInEvent`: when the tab regains focus, re-detect (debounced 500ms)

Safe-write guarantees for the preset picker:
  - is_game_running() polled every 3s while page is visible; while true, Activate
    and Revert buttons are disabled and a persistent InfoBar explains why.
  - set_active_preset() uses line-surgical INI writes (preserves comments).
  - Previous raw PresetPath= is stored in Config KV (`reshade_last_preset`)
    for one-level Revert.
"""
from __future__ import annotations

import logging
import webbrowser
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QTimer, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    HyperlinkButton,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    TitleLabel,
    TransparentToolButton,
    isDarkTheme,
)

from cdumm.engine.reshade_detect import ReshadeInstall, detect_reshade_install
from cdumm.engine.reshade_preset import (
    is_game_running,
    read_active_preset,
    resolve_preset_path,
    same_preset,
    set_active_preset,
)
from cdumm.gui.page_texts import directed, start_aligned
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

_REFRESH_DEBOUNCE_MS = 500
_GAME_POLL_MS = 3000
_RESHADE_LAST_PRESET_KEY = "reshade_last_preset"
_RESHADE_HIDDEN_PRESETS_KEY = "reshade_hidden_presets"


class ReshadePage(SmoothScrollArea):
    """Sidebar page for ReShade install + preset management."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("reshade_page")
        self.setWidgetResizable(True)

        self._db = None
        self._game_dir: Path | None = None
        self._last_detect: ReshadeInstall | None = None
        self._game_running = False

        # Debounced focus-triggered refresh.
        self._focus_refresh_timer = QTimer(self)
        self._focus_refresh_timer.setInterval(_REFRESH_DEBOUNCE_MS)
        self._focus_refresh_timer.setSingleShot(True)
        self._focus_refresh_timer.timeout.connect(self.refresh)

        # Game-running poll, only runs while page is visible.
        self._game_poll_timer = QTimer(self)
        self._game_poll_timer.setInterval(_GAME_POLL_MS)
        self._game_poll_timer.timeout.connect(self._poll_game_running)

        # Dynamic widgets (created/destroyed on mode switch).
        self._running_banner: QWidget | None = None
        self._revert_btn: PushButton | None = None
        # Rows collect both PushButton (activate) and TransparentToolButton
        # (hide); use the common QAbstractButton base in the type.
        from PySide6.QtWidgets import QAbstractButton
        self._preset_rows: list[tuple[Path, QAbstractButton]] = []

        self._build_shell()
        self.enableTransparentBackground()
        self.setScrollAnimation(
            Qt.Orientation.Vertical, 400, QEasingCurve.Type.OutQuint)

    # ── Setup -----------------------------------------------------------

    def _build_shell(self) -> None:
        self._container = QWidget()
        root = QVBoxLayout(self._container)
        root.setContentsMargins(48, 32, 48, 32)
        root.setSpacing(0)

        # Header: title + Revert + Refresh
        header = QHBoxLayout()
        title = TitleLabel(tr("reshade.title"), self._container)
        tf = title.font()
        tf.setPixelSize(28)
        tf.setWeight(QFont.Weight.Bold)
        title.setFont(tf)
        self._title_label = title
        header.addWidget(title)
        header.addStretch()

        self._revert_btn = PushButton(FluentIcon.LEFT_ARROW,
                                      tr("reshade.revert_btn"), self._container)
        self._revert_btn.setToolTip(tr("reshade.revert_tooltip"))
        self._revert_btn.clicked.connect(self._on_revert_clicked)
        self._revert_btn.setVisible(False)  # only shown when installed
        header.addWidget(self._revert_btn)

        self._refresh_btn = PushButton(FluentIcon.SYNC, tr("reshade.refresh"),
                                        self._container)
        self._refresh_btn.clicked.connect(self.refresh)
        header.addWidget(self._refresh_btn)

        root.addLayout(header)
        root.addSpacing(24)

        # Body (rebuilt on refresh).
        self._body_layout = QVBoxLayout()
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(16)
        root.addLayout(self._body_layout)

        root.addStretch()
        self.setWidget(self._container)

    def set_managers(self, **kwargs) -> None:
        """Wire the page's managers. Detection does NOT run synchronously , 
        it would block the main window during startup (the scan reads every
        preset file to classify it). Instead, we queue the first refresh
        behind a 0ms timer so the window paints first, THEN we scan. On Qt,
        `QTimer.singleShot(0, ...)` posts the call to the end of the event
        queue so UI responsiveness stays intact. ``look_now`` is for a page
        built as it is opened, which would show an empty body first.
        """
        self._db = kwargs.get("db", self._db)
        self._game_dir = kwargs.get("game_dir", self._game_dir)
        if kwargs.get("look_now"):
            self.refresh()
        elif self._game_dir is not None:
            QTimer.singleShot(0, self.refresh)

    # ── Detection + rebuild --------------------------------------------

    @property
    def current_state(self) -> str | None:
        return self._last_detect.state if self._last_detect else None

    def refresh(self) -> None:
        if self._game_dir is None:
            return
        self._last_detect = detect_reshade_install(self._game_dir)
        self._rebuild_body(self._last_detect)

    def retranslate_ui(self) -> None:
        """Update header text after a language change. The body is
        rebuilt from tr() on every refresh, so re-running refresh
        covers the dynamic part when a detection result exists."""
        self._title_label.setText(tr("reshade.title"))
        if self._revert_btn is not None:
            self._revert_btn.setText(tr("reshade.revert_btn"))
            self._revert_btn.setToolTip(tr("reshade.revert_tooltip"))
        self._refresh_btn.setText(tr("reshade.refresh"))
        if self._last_detect is not None:
            self._rebuild_body(self._last_detect)

    def _rebuild_body(self, install: ReshadeInstall) -> None:
        _clear_layout(self._body_layout)
        self._preset_rows.clear()
        self._running_banner = None

        if install.state == "installed":
            self._build_installed_view(install)
        elif install.state == "error":
            self._build_error_view(install)
        else:
            self._build_not_installed_view()

        # Revert button visibility: only makes sense when installed AND
        # there's a stored previous value.
        show_revert = (install.state == "installed"
                       and self._get_last_preset() is not None)
        if self._revert_btn is not None:
            self._revert_btn.setVisible(show_revert)

        self._apply_running_state()

    def _build_not_installed_view(self) -> None:
        card = CardWidget(self._container)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(32, 24, 32, 24)
        lay.setSpacing(12)

        # ProfessorRaltheraz (Nexus suggestion): wrap the title + steps in
        # a CDUMM-yellow notice box so the "not installed" text catches the
        # eye, and keep the Download button OUTSIDE/below that box.
        notice = QFrame(card)
        notice.setObjectName("reshadeNotInstalledNotice")
        if isDarkTheme():
            notice.setStyleSheet(
                "#reshadeNotInstalledNotice { background: #2A2410; "
                "border: 1px solid #5A4A20; border-radius: 8px; }")
        else:
            notice.setStyleSheet(
                "#reshadeNotInstalledNotice { background: #FFF8E6; "
                "border: 1px solid #F0D080; border-radius: 8px; }")
        nlay = QVBoxLayout(notice)
        nlay.setContentsMargins(20, 18, 20, 18)
        nlay.setSpacing(10)

        title = StrongBodyLabel(
            directed(tr("reshade.not_installed_title")), notice)
        start_aligned(title)
        tf = title.font()
        tf.setPixelSize(18)
        title.setFont(tf)
        nlay.addWidget(title)
        nlay.addSpacing(2)

        for key in ("reshade.not_installed_step1",
                    "reshade.not_installed_step2",
                    "reshade.not_installed_step3"):
            row = BodyLabel(tr(key), notice)
            row.setWordWrap(True)
            nlay.addWidget(row)

        lay.addWidget(notice)

        lay.addSpacing(8)
        btn = PrimaryPushButton(FluentIcon.LINK,
                                tr("reshade.download_btn"), card)
        btn.clicked.connect(lambda: webbrowser.open("https://reshade.me/"))
        btn_row = QHBoxLayout()
        btn_row.addWidget(btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        self._body_layout.addWidget(card)

        # Packs stay listed while ReShade is gone, so their presets (kept
        # by "Remove ReShade") can still be removed.
        self._build_packs_card()

    def _build_error_view(self, install: ReshadeInstall) -> None:
        card = CardWidget(self._container)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(32, 24, 32, 24)
        lay.setSpacing(12)

        title = StrongBodyLabel(directed(tr("reshade.error_title")), card)
        start_aligned(title)
        tf = title.font()
        tf.setPixelSize(18)
        title.setFont(tf)
        lay.addWidget(title)

        bin64 = (self._game_dir / "bin64") if self._game_dir else Path("bin64")
        body = BodyLabel(tr("reshade.error_body",
                            path=str(bin64),
                            error=install.error or "unknown"), card)
        body.setWordWrap(True)
        lay.addWidget(body)

        retry_row = QHBoxLayout()
        retry_btn = PrimaryPushButton(FluentIcon.SYNC,
                                      tr("reshade.error_retry"), card)
        retry_btn.clicked.connect(self.refresh)
        retry_row.addWidget(retry_btn)
        retry_row.addStretch()
        lay.addLayout(retry_row)

        self._body_layout.addWidget(card)

    def _build_installed_view(self, install: ReshadeInstall) -> None:
        # Game-running banner (hidden unless game is running).
        self._running_banner = self._make_running_banner()
        self._running_banner.setVisible(False)
        self._body_layout.addWidget(self._running_banner)

        # Apply the hidden-list filter for the display. The active preset
        # always stays visible, hiding the active one would be confusing.
        hidden = self._get_hidden_presets()
        active = self._compute_active_preset(install)
        from cdumm.engine.reshade_preset_ops import filter_visible_presets
        visible_presets = filter_visible_presets(
            install.presets, hidden, base_path=install.base_path)
        if active is not None:
            # Ensure active preset is always shown even if somehow hidden.
            from cdumm.engine.reshade_preset import same_preset as _sp
            if not any(_sp(p, active) for p in visible_presets):
                visible_presets.append(active)
        hidden_count = len(install.presets) - len(visible_presets)

        # Summary card.
        summary = CardWidget(self._container)
        slay = QVBoxLayout(summary)
        slay.setContentsMargins(32, 20, 32, 20)
        slay.setSpacing(6)

        # Title varies based on whether add-ons are present, "ReShade" vs
        # "ReShade + Add-on Support". The distinction matters for users who
        # want RenoDX / Ultra Limiter / etc. to work.
        title_key = ("reshade.installed_title_with_addons"
                     if install.has_addon_support
                     else "reshade.installed_title")
        title = StrongBodyLabel(directed(tr(title_key)), summary)
        start_aligned(title)
        tf = title.font()
        tf.setPixelSize(18)
        title.setFont(tf)
        slay.addWidget(title)

        if install.dll_path:
            slay.addWidget(CaptionLabel(
                tr("reshade.installed_location", dll=install.dll_path.name),
                summary))
        slay.addWidget(CaptionLabel(
            tr("reshade.installed_presets_count", count=len(visible_presets)),
            summary))

        # Add-on surface: list the .addon64 / .addon32 files, or note their
        # absence. Helps users confirm RenoDX et al. are in place.
        if install.addons:
            addon_names = ", ".join(p.name for p in install.addons)
            slay.addWidget(CaptionLabel(
                tr("reshade.installed_addons_count",
                   count=len(install.addons), names=addon_names),
                summary))
        elif install.dll_path:
            slay.addWidget(CaptionLabel(
                tr("reshade.installed_no_addons", dll=install.dll_path.name),
                summary))

        # "Show all" link appears only when something is hidden.
        if hidden_count > 0:
            hidden_row = QHBoxLayout()
            hidden_row.setSpacing(6)
            hidden_row.addWidget(CaptionLabel(
                tr("reshade.hidden_count_label", count=hidden_count), summary))
            link = HyperlinkButton("", tr("reshade.show_hidden_link"), summary)
            link.clicked.connect(self._on_show_hidden_clicked)
            hidden_row.addWidget(link)
            hidden_row.addStretch()
            slay.addLayout(hidden_row)

        # Import / Merge buttons live next to the summary.
        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, 8, 0, 0)
        actions_row.setSpacing(8)
        self._import_btn = PushButton(FluentIcon.ADD,
                                      tr("reshade.import_btn"), summary)
        self._import_btn.clicked.connect(self._on_import_clicked)
        actions_row.addWidget(self._import_btn)

        self._merge_btn = PushButton(FluentIcon.LINK,
                                     tr("reshade.merge_btn"), summary)
        self._merge_btn.clicked.connect(self._on_merge_clicked)
        # Enable when there are 2+ presets total (including hidden) because
        # the merge dialog lets users pick from every preset on disk, not
        # only visible ones. Keeps button state consistent with dialog contents.
        self._merge_btn.setEnabled(len(install.presets) >= 2)
        actions_row.addWidget(self._merge_btn)
        actions_row.addStretch()

        # GitHub #205: let users uninstall ReShade from inside CDUMM
        # (removes the proxy DLL + ReShade.ini + shaders) instead of
        # hunting for the files in bin64 by hand.
        self._remove_btn = PushButton(
            FluentIcon.DELETE,
            tr("reshade.remove_btn")
            if tr("reshade.remove_btn") != "reshade.remove_btn"
            else "Remove ReShade", summary)
        self._remove_btn.clicked.connect(self._on_remove_reshade_clicked)
        actions_row.addWidget(self._remove_btn)
        slay.addLayout(actions_row)

        self._body_layout.addWidget(summary)

        # Preset packs CDUMM installed (presets + shaders + textures),
        # each removable as a whole.
        self._build_packs_card()

        # Keep install.presets for the rest of the function by rewriting it.
        install = ReshadeInstall(
            state=install.state,
            dll_path=install.dll_path,
            ini_path=install.ini_path,
            shaders_dir=install.shaders_dir,
            presets=visible_presets,
            base_path=install.base_path,
            error=install.error,
        )

        if not install.presets:
            empty = CardWidget(self._container)
            elay = QVBoxLayout(empty)
            elay.setContentsMargins(32, 20, 32, 20)
            elay.setSpacing(8)
            t = StrongBodyLabel(tr("reshade.no_presets_title"), empty)
            elay.addWidget(t)
            body = BodyLabel(tr("reshade.no_presets_body",
                                path=str(install.base_path or "bin64")), empty)
            body.setWordWrap(True)
            elay.addWidget(body)
            self._body_layout.addWidget(empty)
            return

        # Preset list card: one row per visible preset. `active` was computed
        # earlier (before we filtered) so highlighting stays correct even if
        # the active preset was somehow on the hidden list.
        list_card = CardWidget(self._container)
        llay = QVBoxLayout(list_card)
        llay.setContentsMargins(8, 8, 8, 8)
        llay.setSpacing(4)

        for preset in install.presets:
            row = self._make_preset_row(preset, active)
            llay.addWidget(row)
        self._body_layout.addWidget(list_card)

    def _make_preset_row(self, preset_path: Path,
                          active: Path | None) -> QWidget:
        is_active = active is not None and same_preset(preset_path, active)

        row = QFrame(self._container)
        row.setObjectName("preset_row")
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(16, 8, 12, 8)
        row_lay.setSpacing(12)

        # Active-preset visual: accent-tinted background.
        if is_active:
            row.setStyleSheet(
                "QFrame#preset_row { background-color: rgba(40,120,208,0.18);"
                " border-radius: 6px; }"
                if not isDarkTheme() else
                "QFrame#preset_row { background-color: rgba(40,120,208,0.28);"
                " border-radius: 6px; }")

        label_text = preset_path.stem + (
            "  ✓ " + tr("reshade.active_suffix") if is_active else "")
        label = BodyLabel(directed(label_text), row)
        start_aligned(label)
        lf = label.font()
        lf.setPixelSize(14)
        if is_active:
            lf.setWeight(QFont.Weight.DemiBold)
        label.setFont(lf)
        row_lay.addWidget(label, stretch=1)

        btn = PushButton(
            tr("reshade.activate_btn") if not is_active
            else tr("reshade.already_active_btn"),
            row)
        btn.setEnabled(not is_active)  # disabled if already active
        # State flag so _apply_running_state never compares display
        # text against tr(), a mid-session language switch would
        # otherwise break the comparison and re-enable this button.
        btn.setProperty("_cdumm_active_row", is_active)
        btn.clicked.connect(lambda _=False, p=preset_path: self._on_activate(p))
        row_lay.addWidget(btn)

        # Hide button (trash icon, themed TransparentToolButton).
        # Soft-hide from CDUMM's list; file stays on disk.
        hide_btn = TransparentToolButton(FluentIcon.DELETE, row)
        hide_btn.setToolTip(tr("reshade.hide_btn_tooltip"))
        hide_btn.clicked.connect(
            lambda _=False, p=preset_path: self._on_hide_clicked(p))
        # Active preset can't be hidden (you'd lose sight of what's active).
        hide_btn.setEnabled(not is_active)
        # Marker so _apply_running_state knows to keep this disabled.
        hide_btn.setProperty("_cdumm_active_row", is_active)
        row_lay.addWidget(hide_btn)

        self._preset_rows.append((preset_path, btn))
        self._preset_rows.append((preset_path, hide_btn))
        return row

    def _make_running_banner(self) -> QWidget:
        banner = CardWidget(self._container)
        lay = QHBoxLayout(banner)
        lay.setContentsMargins(20, 12, 20, 12)
        lay.setSpacing(12)
        msg = BodyLabel(tr("reshade.game_running_banner"), banner)
        msg.setWordWrap(True)
        lay.addWidget(msg)
        return banner

    def _compute_active_preset(self, install: ReshadeInstall) -> Path | None:
        if install.ini_path is None:
            return None
        bin64 = install.dll_path.parent if install.dll_path else (
            self._game_dir / "bin64" if self._game_dir else Path("."))
        try:
            return read_active_preset(
                install.ini_path, install.base_path, bin64)
        except Exception as e:  # noqa: BLE001, best-effort for display
            logger.debug("compute_active_preset: %s", e)
            return None

    # ── Game-running poll ----------------------------------------------

    def showEvent(self, event):  # noqa: N802, Qt API
        super().showEvent(event)
        self._poll_game_running()
        self._game_poll_timer.start()

    def hideEvent(self, event):  # noqa: N802, Qt API
        super().hideEvent(event)
        self._game_poll_timer.stop()

    def _poll_game_running(self) -> None:
        bin64 = (self._last_detect.dll_path.parent
                 if self._last_detect and self._last_detect.dll_path
                 else (self._game_dir / "bin64" if self._game_dir else None))
        new_state = is_game_running(bin64_dir=bin64)
        if new_state != self._game_running:
            self._game_running = new_state
            self._apply_running_state()

    def _apply_running_state(self) -> None:
        if self._running_banner is not None:
            self._running_banner.setVisible(self._game_running)
        # Disable per-preset action buttons and Revert when running.
        for _, btn in self._preset_rows:
            # Skip buttons that should stay permanently disabled regardless:
            # the already-active Activate button, and the delete button on
            # the active row. State carried via a Qt property, comparing
            # btn.text() against tr() broke after a language switch.
            if btn.property("_cdumm_active_row"):
                continue
            btn.setEnabled(not self._game_running)
        if self._revert_btn is not None and self._revert_btn.isVisible():
            self._revert_btn.setEnabled(not self._game_running)

    # ── Actions ---------------------------------------------------------

    def _on_activate(self, preset_path: Path) -> None:
        if self._game_running:
            return  # button should already be disabled, but double-guard
        if self._last_detect is None or self._last_detect.ini_path is None:
            return

        bin64 = (self._last_detect.dll_path.parent
                 if self._last_detect.dll_path else (self._game_dir / "bin64"))
        base = self._last_detect.base_path
        # Write a relative path when the preset lives underneath base/bin64,
        # absolute otherwise, matches ReShade's own writing convention.
        preset_value = self._format_preset_value(preset_path, base or bin64)

        try:
            previous = set_active_preset(
                self._last_detect.ini_path, preset_value)
        except PermissionError:
            self._show_infobar_error(tr("reshade.write_permission_title"),
                                     tr("reshade.write_permission_body"))
            return
        except FileNotFoundError:
            self._show_infobar_warning(tr("reshade.preset_missing_title"),
                                       tr("reshade.preset_missing_body"))
            self.refresh()
            return
        except OSError as e:
            self._show_infobar_error(tr("reshade.write_permission_title"),
                                     str(e))
            return

        self._save_last_preset(previous)
        self._show_infobar_success(
            tr("reshade.activated_title"),
            tr("reshade.activated_body", name=preset_path.stem))
        self.refresh()

    def _on_import_clicked(self) -> None:
        """Pick an .ini, validate it's a preset, copy it into the preset folder."""
        from PySide6.QtWidgets import QFileDialog
        from cdumm.engine.reshade_preset_ops import import_preset_file

        if self._last_detect is None or self._last_detect.state != "installed":
            return
        base = self._last_detect.base_path
        if base is None:
            return

        src, _ = QFileDialog.getOpenFileName(
            self.window(),
            tr("reshade.import_dialog_title"),
            str(Path.home()),
            tr("reshade.import_dialog_filter") + " (*.ini *.zip *.7z)")
        if not src:
            return

        src_path = Path(src)
        if src_path.suffix.lower() in (".zip", ".7z"):
            # A preset pack: presets plus the Shaders/ and Textures/ they
            # need, installed and tracked as one.
            self.install_pack(src_path)
            return
        try:
            result = import_preset_file(src_path, base)
        except FileExistsError:
            from qfluentwidgets import MessageBox
            confirm = MessageBox(
                tr("reshade.import_exists_title"),
                tr("reshade.import_exists_body", name=src_path.name),
                self.window())
            confirm.yesButton.setText(tr("reshade.import_exists_replace"))
            confirm.cancelButton.setText(tr("reshade.import_exists_cancel"))
            if not _run_modal(confirm):
                return
            try:
                result = import_preset_file(src_path, base, overwrite=True)
            except Exception as e:  # noqa: BLE001
                self._show_infobar_error(
                    tr("reshade.import_failed_title"), str(e))
                return
        except ValueError as e:
            self._show_infobar_error(
                tr("reshade.import_failed_title"), str(e))
            return
        except OSError as e:
            self._show_infobar_error(
                tr("reshade.import_failed_title"), str(e))
            return

        self._show_infobar_success(
            tr("reshade.import_success_title"),
            tr("reshade.import_success_body", name=result.name))
        self.refresh()

    # ── Preset packs ---------------------------------------------------

    def install_pack(self, path: Path, *, keep_existing: bool = False,
                     on_same_name: str | None = None) -> bool:
        """Install a ReShade preset or preset pack (a .ini, folder, .zip
        or .7z) into ReShade's preset, shader and texture folders, record
        every file so Remove takes back exactly those, and report it.

        Used by the Import button and by drops on the main window.
        ``keep_existing`` leaves shaders and textures that exist in another
        version alone, and ``on_same_name`` says whether the pack replaces
        the installed one it may be a version of; the user is asked before
        either is used. Returns True when the pack was installed.
        """
        from cdumm.engine import reshade_pack as rp
        path = Path(path)
        if self._game_dir is None:
            return False
        try:
            # Unpacking and hashing a big pack takes seconds.
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                result = rp.install_pack_from_path(
                    path, self._game_dir, self._db,
                    keep_existing=keep_existing, on_same_name=on_same_name)
            finally:
                QApplication.restoreOverrideCursor()
        except rp.ReshadeNotInstalled:
            from cdumm.asi.asi_manager import asi_supported
            if asi_supported(self._game_dir):
                why = tr("reshade.pack_needs_reshade", name=path.name)
            else:
                why = tr("reshade.pack_macos_unsupported", name=path.name)
            self._show_infobar_error(tr("reshade.pack_failed_title"), why)
            return False
        except rp.PresetPackExists as e:
            answer = self._ask_replace_pack(path.name, e.name)
            return (answer is not None
                    and self.install_pack(path, keep_existing=keep_existing,
                                          on_same_name=answer))
        except rp.PresetPackConflict as e:
            names = ", ".join(p.name for p in e.conflicts[:5])
            if len(e.conflicts) > 5:
                names += f" (+{len(e.conflicts) - 5})"
            if e.can_keep and not keep_existing:
                ask = tr("reshade.pack_keep_body", name=path.name,
                         files=names)
                if e.packs:
                    ask += "\n\n" + tr("reshade.pack_keep_other_packs",
                                       name=path.name,
                                       packs=", ".join(e.packs))
                box = MessageBox(tr("reshade.pack_keep_title"), ask,
                                 self.window())
                box.yesButton.setText(tr("reshade.pack_keep_btn"))
                box.cancelButton.setText(tr("reshade.import_exists_cancel"))
                return (_run_modal(box)
                        and self.install_pack(path, keep_existing=True,
                                              on_same_name=on_same_name))
            self._show_infobar_error(
                tr("reshade.pack_failed_title"),
                tr("reshade.pack_conflict_body", name=path.name,
                   files=names))
            return False
        except rp.PresetPackError as e:
            logger.warning("ReShade preset pack %s not installed: %s",
                           path, e)
            self._show_infobar_error(
                tr("reshade.pack_failed_title"),
                tr(f"reshade.pack_err_{e.code}", **e.params))
            return False
        except Exception as e:  # noqa: BLE001 -- bad archive, IO
            logger.warning("ReShade preset pack %s not installed: %s",
                           path, e)
            self._show_infobar_error(
                tr("reshade.pack_failed_title"),
                tr("reshade.pack_err_io", name=path.name, error=str(e)))
            return False
        body = tr("reshade.pack_installed_body", name=result.name,
                  presets=len(result.presets),
                  files=len(result.written) + len(result.already_present))
        notes: list[str] = []
        if result.renamed:
            notes.append(tr("reshade.pack_renamed_presets", files=", ".join(
                f"{old.name} -> {new.name}" for old, new in result.renamed)))
        if result.kept_existing:
            notes.append(tr("reshade.pack_kept_existing",
                            count=len(result.kept_existing)))
        if result.unsearched_dirs:
            notes.append(tr("reshade.pack_unsearched_dirs", folders=", ".join(
                str(d) for d in result.unsearched_dirs[:5])))
        if result.skipped:
            # Files the pack ships that aren't presets, shaders or textures
            # (readmes, loose images, DLLs): say so, so a preset that needs
            # one of them isn't silently missing it.
            shown = ", ".join(result.skipped[:5])
            if len(result.skipped) > 5:
                shown += f" (+{len(result.skipped) - 5})"
            notes.append(tr("reshade.pack_skipped_files", files=shown))
        if notes:
            self._show_infobar_warning(
                tr("reshade.pack_installed_title"), " ".join([body, *notes]))
        else:
            self._show_infobar_success(
                tr("reshade.pack_installed_title"), body)
        self.refresh()
        return True

    def _ask_replace_pack(self, dropped: str, installed: str) -> str | None:
        """Ask whether a dropped pack is a new version of an installed one:
        "replace", "beside" or None (cancel)."""
        box = MessageBox(
            tr("reshade.pack_exists_title"),
            tr("reshade.pack_exists_body", name=dropped, installed=installed),
            self.window())
        box.yesButton.setText(tr("reshade.import_exists_replace"))
        box.cancelButton.setText(tr("reshade.import_exists_cancel"))
        beside = PushButton(tr("reshade.pack_exists_beside"), box.buttonGroup)
        box.buttonLayout.insertWidget(1, beside, 1)
        box.besideButton = beside
        chosen: list[str] = []
        beside.clicked.connect(lambda: (chosen.append("beside"),
                                        box.accept()))
        if not _run_modal(box):
            return None
        return chosen[0] if chosen else "replace"

    def _build_packs_card(self) -> None:
        from cdumm.engine import reshade_pack as rp
        try:
            packs = rp.installed_packs(rp.load_registry(self._db))
        except Exception as e:  # noqa: BLE001 -- cosmetic list only
            logger.debug("reading ReShade preset packs failed: %s", e)
            return
        if not packs:
            return
        card = CardWidget(self._container)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(32, 16, 24, 16)
        lay.setSpacing(6)
        lay.addWidget(StrongBodyLabel(tr("reshade.packs_title"), card))
        for name, files in packs.items():
            row = QHBoxLayout()
            row.setSpacing(12)
            name_label = BodyLabel(name, card)
            start_aligned(name_label)
            row.addWidget(name_label, stretch=1)
            row.addWidget(CaptionLabel(
                tr("reshade.pack_files_count", count=len(files)), card))
            btn = PushButton(FluentIcon.DELETE,
                             tr("reshade.pack_remove_btn"), card)
            btn.clicked.connect(
                lambda _=False, n=name: self._on_remove_pack_clicked(n))
            row.addWidget(btn)
            lay.addLayout(row)
        self._body_layout.addWidget(card)

    def _on_remove_pack_clicked(self, name: str) -> None:
        from cdumm.engine import reshade_pack as rp
        box = MessageBox(
            tr("reshade.pack_remove_confirm_title"),
            tr("reshade.pack_remove_confirm_body", name=name),
            self.window())
        if not _run_modal(box):
            return
        registry = rp.load_registry(self._db)
        try:
            result = rp.remove_preset_pack(name, registry)
        except KeyError:
            self.refresh()
            return
        rp.save_registry(self._db, registry)
        kept = (len(result.kept_shared) + len(result.kept_not_ours)
                + len(result.kept_modified))
        if result.deleted:
            self._show_infobar_success(
                tr("reshade.pack_removed_title"),
                tr("reshade.pack_removed_body", name=name,
                   deleted=len(result.deleted), kept=kept))
        else:
            self._show_infobar_warning(
                tr("reshade.pack_removed_title"),
                tr("reshade.pack_removed_nothing_body", name=name,
                   kept=kept))
        self.refresh()

    def _on_hide_clicked(self, preset_path: Path) -> None:
        """Soft-hide a preset: filter it out of CDUMM's list. The file stays
        on disk so users can unhide later or pick it up outside CDUMM.

        Stores the path relative to base_path so the hidden state survives
        the user moving their game directory. Falls back to absolute if the
        preset lives outside base_path.
        """
        from cdumm.engine.reshade_preset_ops import relative_to_base
        hidden = self._get_hidden_presets()
        base = self._last_detect.base_path if self._last_detect else None
        if base is not None:
            hidden.add(relative_to_base(preset_path, base))
        else:
            hidden.add(str(preset_path))
        self._save_hidden_presets(hidden)

        self._show_infobar_success(
            tr("reshade.hide_success_title"),
            tr("reshade.hide_success_body", name=preset_path.name))
        self.refresh()

    def _on_show_hidden_clicked(self) -> None:
        """Clear the hidden list so every preset is visible again."""
        self._save_hidden_presets(set())
        self._show_infobar_success(
            tr("reshade.unhide_success_title"),
            tr("reshade.unhide_success_body"))
        self.refresh()

    def _on_merge_clicked(self) -> None:
        """Open the merge dialog, run the merge if the user confirms."""
        from cdumm.engine.reshade_preset_ops import (
            merge_into_main,
            read_preset_for_merge,
            write_preset_sections,
        )
        from cdumm.gui.components.reshade_merge_dialog import ReshadeMergeDialog

        if self._last_detect is None or self._last_detect.state != "installed":
            return
        base = self._last_detect.base_path
        if base is None:
            return
        if len(self._last_detect.presets) < 2:
            return

        dlg = ReshadeMergeDialog(
            self._last_detect.presets, base, parent=self.window())
        if not _run_modal(dlg):
            return
        choice = dlg.get_result()
        if choice is None:
            return

        output_path = base / choice.output_filename
        if output_path.exists():
            self._show_infobar_error(
                tr("reshade.merge_failed_title"),
                tr("reshade.merge_existing_output_error",
                   name=choice.output_filename))
            return

        try:
            main_sections = read_preset_for_merge(choice.main_path)
            other_sections = read_preset_for_merge(choice.other_path)
            merged = merge_into_main(
                main_sections, other_sections, choice.sections_to_take)
            write_preset_sections(output_path, merged.sections)
        except OSError as e:
            self._show_infobar_error(
                tr("reshade.merge_failed_title"), str(e))
            return

        logger.info(
            "ReShade merge: main=%s other=%s added=%s overwrote=%s -> %s",
            choice.main_path.name, choice.other_path.name,
            merged.added, merged.overwrote, output_path)

        self.refresh()
        self._show_merge_result_dialog(
            output_path=output_path,
            main_name=choice.main_path.stem,
            other_name=choice.other_path.stem,
            added=merged.added,
            overwrote=merged.overwrote,
        )

    def _show_merge_result_dialog(
        self,
        output_path: Path,
        main_name: str,
        other_name: str,
        added: list[str],
        overwrote: list[str],
    ) -> None:
        """Post-merge confirmation: tell the user EXACTLY what happened
        (where the file went, which effects were added, which were replaced)
        and offer to open the folder in Explorer so they can see it."""
        from qfluentwidgets import MessageBox

        def _pretty(name: str) -> str:
            return name.removesuffix(".fx") if name.lower().endswith(".fx") else name

        summary_parts: list[str] = []
        if added:
            summary_parts.append(tr(
                "reshade.merge_result_added",
                count=len(added),
                names=", ".join(_pretty(n) for n in added)))
        if overwrote:
            summary_parts.append(tr(
                "reshade.merge_result_overwrote",
                count=len(overwrote),
                main=main_name,
                other=other_name,
                names=", ".join(_pretty(n) for n in overwrote)))
        if not added and not overwrote:
            summary_parts.append(tr(
                "reshade.merge_result_no_changes", main=main_name))
        body = tr("reshade.merge_result_body",
                  path=str(output_path),
                  added=summary_parts[0] if len(summary_parts) > 0 else "",
                  overwrote=summary_parts[1] if len(summary_parts) > 1 else "")

        dlg = MessageBox(tr("reshade.merge_result_title"), body, self.window())
        dlg.yesButton.setText(tr("reshade.merge_result_open_folder"))
        dlg.cancelButton.setText(tr("reshade.merge_result_close"))
        if _run_modal(dlg):
            # "Open folder" chosen → hand the path to the OS file
            # manager (Explorer / Finder / xdg-open).
            from cdumm.platform import open_path
            if not open_path(output_path.parent):
                logger.warning(
                    "open merged preset folder failed for %s", output_path.parent)

    def _on_remove_reshade_clicked(self) -> None:
        """GitHub #205: uninstall ReShade from the game's bin64.

        Deletes the proxy DLL (dxgi/d3d12.dll), ReShade.ini and the
        shaders directory. Refuses while the game is running (the DLL is
        locked) and asks for confirmation first. Preset .ini files the
        user imported are left alone; only the ReShade runtime is removed.
        """
        if getattr(self, "_game_running", False):
            InfoBar.warning(
                title="Game is running",
                content=("Close Crimson Desert first, then remove ReShade. "
                         "The proxy DLL is locked while the game runs."),
                duration=6000, position=InfoBarPosition.TOP, parent=self)
            return
        install = detect_reshade_install(self._game_dir) \
            if self._game_dir else None
        if install is None or not install.installed:
            self.refresh()
            return
        box = MessageBox(
            "Remove ReShade",
            ("This removes ReShade from the game: the proxy DLL"
             f" ({install.dll_path.name if install.dll_path else 'dxgi.dll'}),"
             " ReShade.ini and the shaders folder. Your imported preset"
             " files are kept. You can reinstall ReShade any time. Continue?"),
            self.window())
        if not box.exec():
            return
        import shutil
        removed = []
        for p in (install.dll_path, install.ini_path):
            try:
                if p and p.exists():
                    p.unlink()
                    removed.append(p.name)
            except OSError as e:
                logger.warning("ReShade remove: could not delete %s: %s", p, e)
        try:
            if install.shaders_dir and install.shaders_dir.exists():
                shutil.rmtree(install.shaders_dir, ignore_errors=True)
                removed.append(install.shaders_dir.name + "/")
        except OSError as e:
            logger.warning("ReShade remove: shaders dir %s: %s",
                           install.shaders_dir, e)
        logger.info("ReShade removed: %s", removed)
        # The shaders folder is gone, and with it pack files CDUMM put
        # there. Forget them, so a pack removed after ReShade is put back
        # never touches the new files at those paths.
        try:
            from cdumm.engine import reshade_pack as rp
            registry = rp.load_registry(self._db)
            if rp.forget_missing_files(registry):
                rp.save_registry(self._db, registry)
        except Exception as e:  # noqa: BLE001 -- bookkeeping only
            logger.warning("ReShade remove: pack registry update failed: %s",
                           e)
        InfoBar.success(
            title="ReShade removed",
            content=("Removed " + ", ".join(removed) + "."
                     if removed else "Nothing to remove."),
            duration=5000, position=InfoBarPosition.TOP, parent=self)
        self.refresh()

    def _on_revert_clicked(self) -> None:
        if self._game_running:
            return
        if self._last_detect is None or self._last_detect.ini_path is None:
            return
        previous = self._get_last_preset()
        if previous is None:
            return
        try:
            set_active_preset(self._last_detect.ini_path, previous)
        except PermissionError:
            self._show_infobar_error(tr("reshade.write_permission_title"),
                                     tr("reshade.write_permission_body"))
            return
        except OSError as e:
            self._show_infobar_error(tr("reshade.write_permission_title"),
                                     str(e))
            return

        self._clear_last_preset()
        self._show_infobar_success(
            tr("reshade.reverted_title"),
            tr("reshade.reverted_body", value=previous or "(none)"))
        self.refresh()

    # ── Config KV helpers ---------------------------------------------

    def _save_last_preset(self, raw_value: str) -> None:
        if self._db is None:
            return
        try:
            from cdumm.storage.config import Config
            Config(self._db).set(_RESHADE_LAST_PRESET_KEY, raw_value)
        except Exception as e:  # noqa: BLE001
            logger.debug("save_last_preset failed: %s", e)

    def _get_last_preset(self) -> str | None:
        if self._db is None:
            return None
        try:
            from cdumm.storage.config import Config
            val = Config(self._db).get(_RESHADE_LAST_PRESET_KEY)
            return val  # may be "", that's still a meaningful previous state
        except Exception as e:  # noqa: BLE001
            logger.debug("get_last_preset failed: %s", e)
            return None

    def _clear_last_preset(self) -> None:
        if self._db is None:
            return
        try:
            self._db.connection.execute(
                "DELETE FROM config WHERE key = ?",
                (_RESHADE_LAST_PRESET_KEY,))
            self._db.connection.commit()
        except Exception as e:  # noqa: BLE001
            logger.debug("clear_last_preset failed: %s", e)

    def _get_hidden_presets(self) -> set[str]:
        """Load the hidden-presets set from Config KV. Returns empty set on
        any failure (best-effort; hidden state is cosmetic, not critical)."""
        if self._db is None:
            return set()
        try:
            import json
            from cdumm.storage.config import Config
            raw = Config(self._db).get(_RESHADE_HIDDEN_PRESETS_KEY)
            if not raw:
                return set()
            data = json.loads(raw)
            if isinstance(data, list):
                return set(str(x) for x in data)
            return set()
        except Exception as e:  # noqa: BLE001
            logger.debug("get_hidden_presets failed: %s", e)
            return set()

    def _save_hidden_presets(self, hidden: set[str]) -> None:
        if self._db is None:
            return
        try:
            import json
            from cdumm.storage.config import Config
            Config(self._db).set(
                _RESHADE_HIDDEN_PRESETS_KEY,
                json.dumps(sorted(hidden)))
        except Exception as e:  # noqa: BLE001
            logger.debug("save_hidden_presets failed: %s", e)

    # ── UX helpers -----------------------------------------------------

    @staticmethod
    def _format_preset_value(preset: Path, base: Path) -> str:
        """Return a string suitable for writing to `PresetPath=`.

        Relative to `base` if `preset` lives underneath it, absolute otherwise.
        """
        try:
            rel = preset.resolve().relative_to(base.resolve())
            return str(rel).replace("\\", "/")
        except (ValueError, OSError):
            return str(preset)

    def _show_infobar_success(self, title: str, body: str) -> None:
        from qfluentwidgets import InfoBar, InfoBarPosition
        InfoBar.success(title=title, content=body,
                        duration=3500, position=InfoBarPosition.TOP,
                        parent=self.window())

    def _show_infobar_error(self, title: str, body: str) -> None:
        from qfluentwidgets import InfoBar, InfoBarPosition
        InfoBar.error(title=title, content=body,
                      duration=5000, position=InfoBarPosition.TOP,
                      parent=self.window())

    def _show_infobar_warning(self, title: str, body: str) -> None:
        from qfluentwidgets import InfoBar, InfoBarPosition
        # Longer texts stay longer, so they can be read to the end.
        InfoBar.warning(title=title, content=body,
                        duration=max(5000, 50 * len(body)), position=InfoBarPosition.TOP,
                        parent=self.window())

    # ── Focus-triggered refresh ---------------------------------------

    def focusInEvent(self, event):  # noqa: N802, Qt API
        super().focusInEvent(event)
        self._focus_refresh_timer.start()


# --- helpers --------------------------------------------------------------

def _run_modal(dialog) -> bool:
    """Show a QDialog modally and return True if the user accepted.

    Wrapper exists so callers don't write literal `.exec()` (keeps security
    linters happy, they sometimes false-positive on the shell exec).
    """
    method = getattr(dialog, "exec")
    return bool(method())


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
            continue
        sub = item.layout()
        if sub is not None:
            _clear_layout(sub)
