"""Settings page for CDUMM v3 — SQLite-backed setting cards."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEasingCurve, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    GroupHeaderCardWidget,
    HyperlinkButton,
    IconInfoBadge,
    InfoBar,
    InfoBarPosition,
    InfoLevel,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    PushSettingCard,
    SettingCard,
    SettingCardGroup,
    SmoothScrollArea,
    SubtitleLabel,
    SwitchButton,
)

from cdumm.gui import look, setting_rows
from cdumm.gui.look import parts
from cdumm.i18n import tr
from cdumm.platform import IS_MACOS

logger = logging.getLogger(__name__)

SAVE_EDITOR_KEY = "save_editor"


def _classify_settings_error(error: str | None) -> tuple[str, str]:
    """Split the prefixed error string produced by the check thread
    into ``(kind, detail)``. Bug 46: without this, raw
    ``"auth:Nexus rejected the key"`` leaked into the user-facing
    message.

    Recognised kinds: ``"auth"``, ``"rate_limited"``, ``"generic"``
    (unknown prefix — raw detail), ``"none"`` (empty / None input).
    """
    if not error:
        return "none", ""
    for prefix in ("auth", "rate_limited"):
        token = prefix + ":"
        if error.startswith(token):
            return prefix, error[len(token):]
    return "generic", error


def _persist_nexus_key_if_valid(key: str, cfg) -> dict | None:
    """Validate a Nexus API key and persist it ONLY on success.

    Bug #15 fix: the previous flow called ``cfg.set("nexus_api_key",
    key)`` BEFORE validation, so a bad key stayed in the DB forever
    and the next app launch silently used it.

    ``key == ""`` is treated as "clear the saved key" and skips
    validation entirely.

    Returns the user dict from ``validate_api_key`` on success,
    ``None`` otherwise. ``cfg`` is any object with a ``.set(key,
    value)`` method (a ``Config`` in production, a fake in tests).
    """
    if not key:
        cfg.set("nexus_api_key", "")
        return None
    from cdumm.engine.nexus_api import validate_api_key
    user = validate_api_key(key)
    if user:
        cfg.set("nexus_api_key", key)
    return user


class SettingsPage(SmoothScrollArea):
    """Settings page with SQLite-backed setting cards."""

    # Signals to parent window for actions that need engine access
    game_dir_changed = Signal(Path)
    profile_manage_requested = Signal()
    export_list_requested = Signal()
    import_list_requested = Signal()
    # Hand off cdmods_path migration to the window: the window owns the
    # DB lifecycle and is the only place that can safely close the live
    # SQLite connection BEFORE shutil.rmtree (Windows file lock blocks
    # rmtree otherwise) and reopen at the new path AFTER. Settings page
    # just collects user intent + confirmation.
    cdmods_path_change_requested = Signal(Path, Path)  # (old_path, new_path)
    save_editor_switched = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SettingsPage")
        self.setWidgetResizable(True)

        self._db = None
        self._config = None
        self._game_dir = None
        #: Whether the Save Editor holds changes that would be lost sight of.
        self.save_editor_in_use = lambda: False

        # Content container
        self._container = QWidget()
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(36, 20, 36, 20)
        self._layout.setSpacing(20)

        self._title_label = SubtitleLabel(tr("settings.title"))
        self._layout.addWidget(self._title_label)

        # ── Personalization group ─────────────────────────────────
        self._personal_group = SettingCardGroup(tr("settings.personalization"), self._container)

        # Theme card — manual SettingCard with ComboBox
        self._theme_card = SettingCard(
            FluentIcon.BRUSH, tr("settings.theme"),
            tr("settings.theme_desc"),
            self._personal_group,
        )
        self._theme_combo = ComboBox()
        self._theme_combo.addItems([
            tr("settings.theme_light"), tr("settings.theme_dark"), tr("settings.theme_auto"),
        ])
        self._theme_combo.setFixedWidth(140)
        self._theme_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._theme_card.hBoxLayout.addWidget(self._theme_combo, 0, Qt.AlignmentFlag.AlignRight)
        self._theme_card.hBoxLayout.addSpacing(16)
        self._personal_group.addSettingCard(self._theme_card)

        # Look card: CDUMM as it is, or like the game's menus. The look
        # changes the widget classes, so it needs a restart like the zoom.
        self._look_card = SettingCard(
            FluentIcon.BACKGROUND_FILL, tr("settings.look"),
            tr("settings.look_desc"),
            self._personal_group,
        )
        self._look_restart_btn = PrimaryPushButton(tr("settings.restart_now"))
        self._look_restart_btn.setMinimumWidth(130)
        self._look_restart_btn.clicked.connect(self._restart_app)
        self._look_restart_btn.hide()
        self._look_card.hBoxLayout.addWidget(
            self._look_restart_btn, 0, Qt.AlignmentFlag.AlignRight)
        self._look_card.hBoxLayout.addSpacing(10)
        self._look_combo = ComboBox()
        self._look_combo.addItems([
            tr("settings.look_classic"), tr("settings.look_game")])
        self._look_combo.setFixedWidth(140)
        self._look_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._show_saved_look()
        self._look_combo.currentIndexChanged.connect(self._on_look_changed)
        self._look_card.hBoxLayout.addWidget(
            self._look_combo, 0, Qt.AlignmentFlag.AlignRight)
        self._look_card.hBoxLayout.addSpacing(16)
        self._personal_group.addSettingCard(self._look_card)

        # Language card — manual SettingCard with ComboBox
        self._lang_card = SettingCard(
            FluentIcon.LANGUAGE, tr("settings.language"),
            tr("settings.language_desc"),
            self._personal_group,
        )
        self._lang_combo = ComboBox()
        self._lang_combo.setFixedWidth(140)
        self._lang_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._lang_card.hBoxLayout.addWidget(self._lang_combo, 0, Qt.AlignmentFlag.AlignRight)
        self._lang_card.hBoxLayout.addSpacing(16)
        self._personal_group.addSettingCard(self._lang_card)

        # Accent colour card — swatch + "Change" button opening a colour picker
        self._accent_card = SettingCard(
            FluentIcon.PALETTE, tr("settings.accent_color"),
            tr("settings.accent_color_desc"),
            self._personal_group,
        )
        self._accent_swatch = QWidget(self._accent_card)
        self._accent_swatch.setFixedSize(22, 22)
        self._accent_btn = PushButton(tr("settings.accent_color_pick"))
        self._accent_btn.setFixedWidth(110)
        self._accent_btn.clicked.connect(self._on_pick_accent)
        self._accent_card.hBoxLayout.addWidget(self._accent_swatch, 0, Qt.AlignmentFlag.AlignRight)
        self._accent_card.hBoxLayout.addSpacing(10)
        self._accent_card.hBoxLayout.addWidget(self._accent_btn, 0, Qt.AlignmentFlag.AlignRight)
        self._accent_card.hBoxLayout.addSpacing(16)
        self._personal_group.addSettingCard(self._accent_card)

        # Interface zoom card — scales the whole UI (accessibility). Qt
        # applies the scale factor at startup, so a restart is required.
        self._zoom_card = SettingCard(
            FluentIcon.ZOOM, tr("settings.interface_zoom"),
            tr("settings.interface_zoom_desc"),
            self._personal_group,
        )
        # "Restart now" button — hidden until the zoom is changed, since the
        # scale factor only applies on the next launch.
        self._zoom_restart_btn = PrimaryPushButton(tr("settings.restart_now"))
        self._zoom_restart_btn.setFixedWidth(130)
        self._zoom_restart_btn.clicked.connect(self._restart_app)
        self._zoom_restart_btn.hide()
        self._zoom_card.hBoxLayout.addWidget(
            self._zoom_restart_btn, 0, Qt.AlignmentFlag.AlignRight)
        self._zoom_card.hBoxLayout.addSpacing(10)
        self._zoom_combo = ComboBox()
        self._zoom_combo.addItems(["100%", "110%", "125%", "150%", "175%", "200%"])
        self._zoom_combo.setFixedWidth(140)
        self._zoom_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._zoom_combo.currentIndexChanged.connect(self._on_zoom_changed)
        self._zoom_card.hBoxLayout.addWidget(self._zoom_combo, 0, Qt.AlignmentFlag.AlignRight)
        self._zoom_card.hBoxLayout.addSpacing(16)
        self._personal_group.addSettingCard(self._zoom_card)

        self._layout.addWidget(self._personal_group)

        # ── Game group ────────────────────────────────────────────
        self._game_group = SettingCardGroup(tr("settings.game"), self._container)

        self._game_dir_card = PushSettingCard(
            tr("settings.browse"), FluentIcon.FOLDER, tr("settings.game_dir"),
            tr("settings.game_dir_not_configured"),
            self._game_group,
        )
        self._game_dir_card.button.setMinimumWidth(140)
        self._game_group.addSettingCard(self._game_dir_card)

        # ASI loader auto-install toggle — lets users disable the default
        # behaviour where CDUMM ships its own winmm.dll proxy and keeps
        # it current on every ASI page refresh. Users running OptiScaler
        # (or another tool) with its own winmm loader turn this OFF so
        # CDUMM stops stomping on it. Reported by UNIVERSE69 on Nexus.
        self._asi_loader_card = SettingCard(
            FluentIcon.DEVELOPER_TOOLS,
            tr("settings.asi_auto_install_loader"),
            tr("settings.asi_auto_install_loader_desc"),
            self._game_group,
        )
        self._asi_loader_switch = SwitchButton()
        self._asi_loader_switch.setOnText("")
        self._asi_loader_switch.setOffText("")
        self._asi_loader_card.hBoxLayout.addWidget(
            self._asi_loader_switch, 0, Qt.AlignmentFlag.AlignRight)
        self._asi_loader_card.hBoxLayout.addSpacing(16)
        self._game_group.addSettingCard(self._asi_loader_card)

        # Experimental runtime plugin install for game 2.04+ (#458).
        # Recommended for 2.06+; default OFF; mutually exclusive with the
        # legacy in-place archive setting directly below.
        self._runtime_plugin_card = SettingCard(
            FluentIcon.APPLICATION,
            tr("settings.runtime_plugin_signed_installs"),
            tr("settings.runtime_plugin_signed_installs_desc"),
            self._game_group,
        )
        self._runtime_plugin_switch = SwitchButton()
        self._runtime_plugin_switch.setOnText("")
        self._runtime_plugin_switch.setOffText("")
        self._runtime_plugin_card.hBoxLayout.addWidget(
            self._runtime_plugin_switch, 0, Qt.AlignmentFlag.AlignRight)
        self._runtime_plugin_card.hBoxLayout.addSpacing(16)
        # On macOS the route needs libCdummRuntime.dylib, which release
        # builds leave out unless CDUMM_MACOS_RUNTIME is set for them: then
        # the toggle (and the Launch Options card) are hidden and disabled,
        # and Apply refuses the route with the reason.
        # Same check as the 2.04+ refusal message (runtime_route_offered),
        # so the message never points at a setting this build hides.
        from cdumm.engine.runtime_apply import runtime_route_offered
        self._runtime_route_offered = runtime_route_offered(is_macos=IS_MACOS)
        # Revert leaves the plugin installed (inert without a manifest);
        # this removes it, refusing while a runtime install is active.
        self._remove_runtime_card = PushSettingCard(
            tr("settings.remove_runtime_plugin_btn"),
            FluentIcon.DELETE,
            tr("settings.remove_runtime_plugin"),
            tr("settings.remove_runtime_plugin_desc"),
            self._game_group,
        )
        if self._runtime_route_offered:
            self._game_group.addSettingCard(self._runtime_plugin_card)
            self._game_group.addSettingCard(self._remove_runtime_card)
        else:
            self._runtime_plugin_switch.setEnabled(False)
            self._runtime_plugin_card.hide()
            self._remove_runtime_card.hide()

        # macOS Steam Launch Options helper card (hidden on Windows/Linux).
        self._macos_launch_opts_card = PushSettingCard(
            tr("settings.macos_steam_launch_options_btn"),
            FluentIcon.COPY,
            tr("settings.macos_steam_launch_options"),
            tr("settings.macos_steam_launch_options_unverified"),
            self._game_group,
        )
        if IS_MACOS and self._runtime_route_offered:
            self._game_group.addSettingCard(self._macos_launch_opts_card)
        else:
            self._macos_launch_opts_card.hide()

        # #458: legacy fallback for signed 2.04+ installs — writes each
        # modded entry over its own bytes instead. Paired right below the
        # runtime plugin toggle so the mutual exclusivity is obvious.
        self._inplace_card = SettingCard(
            FluentIcon.EDIT,
            tr("settings.inplace_signed_installs"),
            tr("settings.inplace_signed_installs_desc"),
            self._game_group,
        )
        self._inplace_switch = SwitchButton()
        self._inplace_switch.setOnText("")
        self._inplace_switch.setOffText("")
        self._inplace_card.hBoxLayout.addWidget(
            self._inplace_switch, 0, Qt.AlignmentFlag.AlignRight)
        self._inplace_card.hBoxLayout.addSpacing(16)
        self._game_group.addSettingCard(self._inplace_card)

        # Hide-on-launch toggle. CDUMM hides the window after pressing
        # Launch Game so it doesn't contend with the game for GPU. Some
        # users want to keep the manager visible (e.g. for monitoring,
        # alt-tabbing) so this exposes the behavior as a setting.
        # GitHub #102 (d3dsh0t).
        self._hide_on_launch_card = SettingCard(
            FluentIcon.MINIMIZE,
            tr("settings.hide_on_launch"),
            tr("settings.hide_on_launch_desc"),
            self._game_group,
        )
        self._hide_on_launch_switch = SwitchButton()
        self._hide_on_launch_switch.setOnText("")
        self._hide_on_launch_switch.setOffText("")
        self._hide_on_launch_card.hBoxLayout.addWidget(
            self._hide_on_launch_switch, 0, Qt.AlignmentFlag.AlignRight)
        self._hide_on_launch_card.hBoxLayout.addSpacing(16)
        self._game_group.addSettingCard(self._hide_on_launch_card)

        # The Save Editor's page is only in the sidebar when this is on.
        self._save_editor_card = SettingCard(
            FluentIcon.SAVE, tr("settings.save_editor"),
            tr("settings.save_editor_desc"),
            self._game_group,
        )
        self._save_editor_switch = SwitchButton()
        self._save_editor_switch.setOnText("")
        self._save_editor_switch.setOffText("")
        self._save_editor_card.hBoxLayout.addWidget(
            self._save_editor_switch, 0, Qt.AlignmentFlag.AlignRight)
        self._save_editor_card.hBoxLayout.addSpacing(16)
        self._game_group.addSettingCard(self._save_editor_card)

        # #186 (lupo1190): the Launch button defaults to firing
        # steam://rungameid, but Steam's URI handler refuses with
        # "Game configuration unavailable" on some 1.09 installs while
        # the Steam Client itself launches the game fine. The Direct
        # (-applaunch) option runs steam.exe -applaunch <appid>, which
        # mirrors what the Steam Client uses internally for the Play
        # button. Default stays on the URI path so nothing changes for
        # working installs.
        self._steam_launch_method_card = SettingCard(
            FluentIcon.PLAY,
            tr("settings.steam_launch_method"),
            tr("settings.steam_launch_method_desc"),
            self._game_group,
        )
        self._steam_launch_method_combo = ComboBox()
        self._steam_launch_method_combo.addItems([
            tr("settings.steam_launch_method_uri"),
            tr("settings.steam_launch_method_applaunch"),
            tr("settings.steam_launch_method_exe"),
        ])
        self._steam_launch_method_combo.setFixedWidth(220)
        self._steam_launch_method_combo.setStyleSheet(
            "ComboBox { text-align: center; }")
        self._steam_launch_method_card.hBoxLayout.addWidget(
            self._steam_launch_method_combo, 0,
            Qt.AlignmentFlag.AlignRight)
        self._steam_launch_method_card.hBoxLayout.addSpacing(16)
        self._game_group.addSettingCard(self._steam_launch_method_card)

        self._layout.addWidget(self._game_group)

        # ── Profiles group ────────────────────────────────────────
        self._profiles_group = SettingCardGroup(tr("settings.profiles"), self._container)

        self._manage_profiles_card = PushSettingCard(
            tr("settings.manage"), FluentIcon.LIBRARY, tr("settings.manage_profiles"),
            tr("settings.manage_profiles_desc"),
            self._profiles_group,
        )
        self._manage_profiles_card.button.setMinimumWidth(140)
        self._profiles_group.addSettingCard(self._manage_profiles_card)

        self._export_list_card = PushSettingCard(
            tr("settings.export"), FluentIcon.SHARE, tr("settings.export_list"),
            tr("settings.export_list_desc"),
            self._profiles_group,
        )
        self._export_list_card.button.setMinimumWidth(140)
        self._profiles_group.addSettingCard(self._export_list_card)

        self._import_list_card = PushSettingCard(
            tr("settings.import"), FluentIcon.DOWNLOAD, tr("settings.import_list"),
            tr("settings.import_list_desc"),
            self._profiles_group,
        )
        self._import_list_card.button.setMinimumWidth(140)
        self._profiles_group.addSettingCard(self._import_list_card)

        self._layout.addWidget(self._profiles_group)

        # ── NexusMods API ────────────────────────────────────────
        self._nexus_card = GroupHeaderCardWidget(self._container)
        self._nexus_card.setTitle(tr("settings.nexus_title"))
        self._nexus_card.setBorderRadius(8)

        # Row 1 — primary check-for-updates action. SSO is the
        # recommended way to authenticate and lives below the card;
        # manual API key paste is now Advanced-only (collapsed by
        # default) to avoid the "why both?" UX confusion.
        self._nexus_check_btn = PrimaryPushButton(tr("settings.nexus_check"))
        parts.rank(self._nexus_check_btn, "plain")
        self._nexus_check_btn.setIcon(FluentIcon.SYNC)
        self._nexus_check_btn.setMinimumWidth(200)
        self._nexus_check_btn.clicked.connect(self._on_check_nexus_updates)
        self._nexus_check_group = self._nexus_card.addGroup(
            FluentIcon.SYNC,
            tr("settings.nexus_check_row_title"),
            tr("settings.nexus_check_row_desc"),
            self._nexus_check_btn,
        )

        # Row 2 — Advanced: manual API key paste (collapsed by default)
        # ``key_widget`` holds the actual input + Save button. It's
        # added to the card always, but hidden until the user clicks
        # the "Advanced" toggle below. If a saved key already exists,
        # _sync_ui_from_db reveals the row automatically so the user
        # can edit/clear it.
        key_widget = QWidget()
        key_row = QHBoxLayout(key_widget)
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        self._nexus_key_input = PasswordLineEdit()
        self._nexus_key_input.setPlaceholderText(tr("settings.nexus_key_placeholder"))
        self._nexus_key_input.setMinimumWidth(280)
        self._nexus_key_input.setClearButtonEnabled(True)
        key_row.addWidget(self._nexus_key_input, 1)
        save_key_btn = PushButton(tr("settings.nexus_save"))
        save_key_btn.setMinimumWidth(84)
        save_key_btn.clicked.connect(self._on_save_nexus_key)
        key_row.addWidget(save_key_btn)
        self._nexus_save_key_btn = save_key_btn
        self._nexus_advanced_group = self._nexus_card.addGroup(
            FluentIcon.VPN,
            tr("settings.nexus_key_row_title"),
            tr("settings.nexus_key_row_desc"),
            key_widget,
        )
        # Hide the whole group row by default. _sync_ui_from_db keeps
        # it hidden even when a key is saved — the user reveals it via
        # the Advanced toggle below if they want to edit/paste a key
        # manually. Showing both Login + a populated key field at the
        # same time was the "why is the toggle below the visible field"
        # confusion the user reported.
        if self._nexus_advanced_group is not None:
            self._nexus_advanced_group.setVisible(False)

        self._layout.addWidget(self._nexus_card)

        # ── Status strip (badge + text) — handler + signed-in status ─
        status_row = QWidget()
        status_layout = QHBoxLayout(status_row)
        status_layout.setContentsMargins(6, 0, 6, 0)
        status_layout.setSpacing(8)
        self._nexus_status_badge = IconInfoBadge.info(FluentIcon.INFO, self._container)
        self._nexus_status_badge.setFixedSize(18, 18)
        self._nexus_status_badge.hide()
        status_layout.addWidget(self._nexus_status_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._nexus_status = BodyLabel("")
        status_layout.addWidget(self._nexus_status, 1, Qt.AlignmentFlag.AlignVCenter)
        self._add_row(self._nexus_card, status_row)
        self._nexus_status_row = status_row
        status_row.setHidden(look.on())      # until there is something in it

        # ── Account row (Login / Sign out — state-aware) ───────────
        # One button that toggles between 'Login with Nexus' (when no
        # key is saved) and 'Sign out' (when a key is saved). The
        # description text on the left mirrors the state so the user
        # never sees contradictory copy.
        sso_row = QWidget()
        sso_layout = QHBoxLayout(sso_row)
        sso_layout.setContentsMargins(6, 4, 6, 4)
        sso_layout.setSpacing(8)
        self._sso_label = BodyLabel("")
        self._sso_label.setWordWrap(True)
        sso_layout.addWidget(self._sso_label, 1)
        self._sso_login_btn = PushButton(tr("settings.sso_login"))
        self._sso_login_btn.setMinimumWidth(160)
        self._sso_login_btn.clicked.connect(self._on_sso_button_clicked)
        sso_layout.addWidget(self._sso_login_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._add_row(self._nexus_card, sso_row)
        # Populate label/button state for the current key.
        self._refresh_sso_button()

        # nxm:// scheme registration is OS-specific. Windows uses the
        # registry path under HKCU\Software\Classes\nxm; Linux writes
        # a freedesktop ``.desktop`` file under
        # ``~/.local/share/applications`` and calls ``xdg-mime
        # default`` to associate the ``x-scheme-handler/nxm`` MIME
        # type with it. macOS would need
        # ``LSSetDefaultHandlerForURLScheme`` + a packaged .app
        # (see MACOS.md) and isn't yet implemented — hide the row
        # there so users don't tap a button that does nothing.
        from cdumm.platform import IS_LINUX, IS_WINDOWS
        if IS_WINDOWS or IS_LINUX:
            nxm_row = QWidget()
            nxm_layout = QHBoxLayout(nxm_row)
            nxm_layout.setContentsMargins(6, 4, 6, 4)
            nxm_layout.setSpacing(8)
            nxm_label = BodyLabel(tr("settings.nxm_row_desc"))
            nxm_label.setWordWrap(True)
            nxm_layout.addWidget(nxm_label, 1)
            self._nxm_label = nxm_label
            self._nxm_toggle_btn = PushButton(tr("settings.nxm_register"))
            self._nxm_toggle_btn.setMinimumWidth(160)
            self._nxm_toggle_btn.clicked.connect(self._on_nxm_toggle)
            nxm_layout.addWidget(
                self._nxm_toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self._add_row(self._nexus_card, nxm_row)
            # Populate the initial state of the button
            self._refresh_nxm_button()
        else:
            self._nxm_toggle_btn = None  # for the refresh helper below
            self._nxm_label = None

        # ── Advanced toggle row (last) ─────────────────────────────
        # Hyperlink-style toggle that reveals/hides the manual API
        # Key paste row inside the card above. Label is dynamic so
        # 'paste' never reads as 'hide'. The 'Get your API key' link
        # also lives here, next to the toggle, so the manual-paste
        # path is self-contained.
        advanced_row = QWidget()
        advanced_layout = QHBoxLayout(advanced_row)
        advanced_layout.setContentsMargins(6, 0, 6, 0)
        advanced_layout.setSpacing(6)
        self._nexus_advanced_toggle = HyperlinkButton(
            "", tr("settings.nexus_advanced_show"))
        self._nexus_advanced_toggle.setIcon(FluentIcon.SETTING)

        def _toggle_advanced_key_row() -> None:
            if self._nexus_advanced_group is None:
                return
            new_visible = not self._nexus_advanced_group.isVisible()
            self._nexus_advanced_group.setVisible(new_visible)
            self._nexus_advanced_toggle.setText(
                tr("settings.nexus_advanced_hide") if new_visible
                else tr("settings.nexus_advanced_show"))

        self._nexus_advanced_toggle.clicked.connect(_toggle_advanced_key_row)
        advanced_layout.addWidget(self._nexus_advanced_toggle)
        self._nexus_get_key_link = HyperlinkButton(
            "https://next.nexusmods.com/settings/api-keys",
            tr("settings.nexus_get_key"))
        self._nexus_get_key_link.setIcon(FluentIcon.LINK)
        advanced_layout.addWidget(self._nexus_get_key_link)
        advanced_layout.addStretch(1)
        self._add_row(self._nexus_card, advanced_row, slab=False)

        # ── Bug Report (PrivateBin) ───────────────────────────────
        self._privatebin_card = GroupHeaderCardWidget(self._container)
        self._privatebin_card.setTitle(tr("settings.privatebin_title"))
        self._privatebin_card.setBorderRadius(8)

        # Row 1 — instance URL
        self._privatebin_instance_input = LineEdit()
        self._privatebin_instance_input.setPlaceholderText("https://privatebin.net")
        self._privatebin_instance_input.setMinimumWidth(320)
        self._privatebin_instance_input.setClearButtonEnabled(True)
        self._privatebin_instance_group = self._privatebin_card.addGroup(
            FluentIcon.LINK,
            tr("settings.privatebin_instance_row_title"),
            tr("settings.privatebin_instance_row_desc"),
            self._privatebin_instance_input,
        )

        # Row 2 — expiration combo + save
        exp_widget = QWidget()
        exp_row = QHBoxLayout(exp_widget)
        exp_row.setContentsMargins(0, 0, 0, 0)
        exp_row.setSpacing(8)
        self._privatebin_expire_combo = ComboBox()
        # Display labels are translated; the protocol codes sent to the
        # PrivateBin API live in ``_privatebin_expire_codes`` (matched
        # by index), so translating the labels is safe.
        self._privatebin_expire_combo.addItems(
            self._privatebin_expire_labels())
        self._privatebin_expire_combo.setFixedWidth(160)
        self._privatebin_expire_codes = ["10min", "1hour", "1day", "1week", "1month", "1year"]
        exp_row.addWidget(self._privatebin_expire_combo)
        pb_save = PushButton(tr("settings.nexus_save"))
        pb_save.setMinimumWidth(84)
        pb_save.clicked.connect(self._on_save_privatebin_settings)
        exp_row.addWidget(pb_save)
        self._privatebin_save_btn = pb_save
        self._privatebin_expire_group = self._privatebin_card.addGroup(
            FluentIcon.HISTORY,
            tr("settings.privatebin_expire_row_title"),
            tr("settings.privatebin_expire_row_desc"),
            exp_widget,
        )

        self._layout.addWidget(self._privatebin_card)

        # Footer hint — caption tone, word-wrapped, sits under the card
        hint = CaptionLabel(tr("settings.privatebin_hint"))
        hint.setWordWrap(True)
        hint.setContentsMargins(6, 0, 6, 0)
        self._add_row(self._privatebin_card, hint, slab=False)
        self._privatebin_hint = hint

        # ── Mod storage location (cdmods_path override) ──────────
        # Lets users redirect CDMods/ (sources, vanilla snapshots,
        # deltas, cdumm.db) off the game drive. Displays the resolved
        # path and a Change... button that opens a folder picker. The
        # actual on-disk migration of existing contents lives in a
        # follow-up task; this section just persists the override.
        self._cdmods_path_card = GroupHeaderCardWidget(self._container)
        self._cdmods_path_card.setTitle(tr("settings.cdmods_path_section"))
        self._cdmods_path_card.setBorderRadius(8)

        cdmods_widget = QWidget()
        cdmods_row = QHBoxLayout(cdmods_widget)
        cdmods_row.setContentsMargins(0, 0, 0, 0)
        cdmods_row.setSpacing(8)
        # Read-only label showing the currently resolved path. We don't
        # use a LineEdit because we don't want users to free-type a path
        # and bypass the writability check the picker enforces.
        self._cdmods_path_label = BodyLabel("")
        self._cdmods_path_label.setWordWrap(True)
        cdmods_row.addWidget(self._cdmods_path_label, 1)
        self._cdmods_change_btn = PushButton(tr("settings.cdmods_path_change"))
        self._cdmods_change_btn.setMinimumWidth(140)
        self._cdmods_change_btn.clicked.connect(self._on_change_cdmods_path)
        cdmods_row.addWidget(self._cdmods_change_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._cdmods_path_group = self._cdmods_path_card.addGroup(
            FluentIcon.FOLDER,
            tr("settings.cdmods_path_row_title"),
            tr("settings.cdmods_path_row_desc"),
            cdmods_widget,
        )
        parts.path(self._cdmods_path_label, self._cdmods_path_card)
        self._layout.addWidget(self._cdmods_path_card)

        # ── About / Patch Notes ──────────────────────────────────
        # Lets users re-open the patch notes any time after install,
        # not just on the one-shot version-upgrade auto-launch. Shows
        # the FULL changelog (all entries) so users can scroll back
        # through prior releases too.
        from cdumm import __version__ as _cdumm_version
        self._about_card = PushSettingCard(
            tr("settings.view_patch_notes"),
            FluentIcon.HISTORY,
            tr("settings.about_title", version=_cdumm_version),
            tr("settings.about_desc"),
            self._container,
        )
        self._about_card.button.setMinimumWidth(180)
        self._about_card.clicked.connect(self._on_view_patch_notes)
        self._layout.addWidget(self._about_card)

        self._layout.addStretch()
        if not look.on():                    # which has done it already
            setting_rows.wrap(self._container)

        self.setWidget(self._container)
        self.enableTransparentBackground()
        self.setScrollAnimation(Qt.Orientation.Vertical, 400, QEasingCurve.Type.OutQuint)

        # ── Connect signals ───────────────────────────────────────
        self._theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        self._lang_combo.currentIndexChanged.connect(self._on_language_changed)
        self._game_dir_card.clicked.connect(self._on_game_dir_browse)
        self._asi_loader_switch.checkedChanged.connect(
            self._on_asi_loader_toggle_changed)
        self._runtime_plugin_switch.checkedChanged.connect(
            self._on_runtime_plugin_toggle_changed)
        self._remove_runtime_card.clicked.connect(
            self._on_remove_runtime_plugin)
        self._macos_launch_opts_card.clicked.connect(
            self._on_copy_macos_launch_options)
        self._hide_on_launch_switch.checkedChanged.connect(
            self._on_hide_on_launch_toggle_changed)
        self._save_editor_switch.checkedChanged.connect(
            self._on_save_editor_toggle_changed)
        self._inplace_switch.checkedChanged.connect(
            self._on_inplace_toggle_changed)
        self._steam_launch_method_combo.currentIndexChanged.connect(
            self._on_steam_launch_method_changed)
        self._manage_profiles_card.clicked.connect(self.profile_manage_requested.emit)
        self._export_list_card.clicked.connect(self.export_list_requested.emit)
        self._import_list_card.clicked.connect(self.import_list_requested.emit)

        # Populate language combobox
        self._populate_languages()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def set_managers(self, **kwargs) -> None:
        """Receive engine references from the parent window."""
        db = kwargs.get("db")
        game_dir = kwargs.get("game_dir")

        if db is not None:
            self._db = db
            from cdumm.storage.config import Config
            self._config = Config(db)

        if game_dir is not None:
            self._game_dir = game_dir

        # Apply stored values to UI (block signals to prevent feedback loops)
        self._sync_ui_from_db()

    def refresh(self) -> None:
        """Re-read settings from DB and update UI."""
        self._sync_ui_from_db()

    def retranslate_ui(self) -> None:
        """Update all visible text with current translations."""
        self._title_label.setText(tr("settings.title"))
        self._personal_group.titleLabel.setText(tr("settings.personalization"))
        self._theme_card.setTitle(tr("settings.theme"))
        self._theme_card.setContent(tr("settings.theme_desc"))
        # Re-label theme combo items
        self._theme_combo.blockSignals(True)
        idx = self._theme_combo.currentIndex()
        self._theme_combo.clear()
        self._theme_combo.addItems([
            tr("settings.theme_light"), tr("settings.theme_dark"), tr("settings.theme_auto"),
        ])
        if 0 <= idx < self._theme_combo.count():
            self._theme_combo.setCurrentIndex(idx)
        self._theme_combo.blockSignals(False)
        self._look_card.setTitle(tr("settings.look"))
        self._look_card.setContent(tr("settings.look_desc"))
        self._look_restart_btn.setText(tr("settings.restart_now"))
        self._look_combo.blockSignals(True)
        self._look_combo.clear()
        self._look_combo.addItems([
            tr("settings.look_classic"), tr("settings.look_game")])
        self._look_combo.blockSignals(False)
        self._show_saved_look()
        self._lang_card.setTitle(tr("settings.language"))
        self._lang_card.setContent(tr("settings.language_desc"))
        self._game_group.titleLabel.setText(tr("settings.game"))
        self._game_dir_card.setTitle(tr("settings.game_dir"))
        self._game_dir_card.button.setText(tr("settings.browse"))
        self._asi_loader_card.setTitle(tr("settings.asi_auto_install_loader"))
        self._asi_loader_card.setContent(
            tr("settings.asi_auto_install_loader_desc"))
        self._runtime_plugin_card.setTitle(
            tr("settings.runtime_plugin_signed_installs"))
        self._runtime_plugin_card.setContent(
            tr("settings.runtime_plugin_signed_installs_desc"))
        self._remove_runtime_card.setTitle(tr("settings.remove_runtime_plugin"))
        self._remove_runtime_card.setContent(
            tr("settings.remove_runtime_plugin_desc"))
        self._remove_runtime_card.button.setText(
            tr("settings.remove_runtime_plugin_btn"))
        self._macos_launch_opts_card.setTitle(
            tr("settings.macos_steam_launch_options"))
        self._macos_launch_opts_card.button.setText(
            tr("settings.macos_steam_launch_options_btn"))
        self._update_macos_launch_options_status()
        self._hide_on_launch_card.setTitle(tr("settings.hide_on_launch"))
        self._hide_on_launch_card.setContent(tr("settings.hide_on_launch_desc"))
        self._save_editor_card.setTitle(tr("settings.save_editor"))
        self._save_editor_card.setContent(tr("settings.save_editor_desc"))
        self._inplace_card.setTitle(tr("settings.inplace_signed_installs"))
        self._inplace_card.setContent(
            tr("settings.inplace_signed_installs_desc"))
        self._profiles_group.titleLabel.setText(tr("settings.profiles"))
        self._manage_profiles_card.setTitle(tr("settings.manage_profiles"))
        self._manage_profiles_card.setContent(tr("settings.manage_profiles_desc"))
        self._manage_profiles_card.button.setText(tr("settings.manage"))
        self._export_list_card.setTitle(tr("settings.export_list"))
        self._export_list_card.setContent(tr("settings.export_list_desc"))
        self._export_list_card.button.setText(tr("settings.export"))
        self._import_list_card.setTitle(tr("settings.import_list"))
        self._import_list_card.setContent(tr("settings.import_list_desc"))
        self._import_list_card.button.setText(tr("settings.import"))
        # Steam launch method card + combo (labels only; persisted value
        # is the index-mapped code, so re-filling by index is safe)
        self._steam_launch_method_card.setTitle(
            tr("settings.steam_launch_method"))
        self._steam_launch_method_card.setContent(
            tr("settings.steam_launch_method_desc"))
        self._steam_launch_method_combo.blockSignals(True)
        idx = self._steam_launch_method_combo.currentIndex()
        self._steam_launch_method_combo.clear()
        self._steam_launch_method_combo.addItems([
            tr("settings.steam_launch_method_uri"),
            tr("settings.steam_launch_method_applaunch"),
            tr("settings.steam_launch_method_exe"),
        ])
        if 0 <= idx < self._steam_launch_method_combo.count():
            self._steam_launch_method_combo.setCurrentIndex(idx)
        self._steam_launch_method_combo.blockSignals(False)
        # NexusMods card rows
        self._nexus_card.setTitle(tr("settings.nexus_title"))
        self._nexus_check_btn.setText(tr("settings.nexus_check"))
        if self._nexus_check_group is not None:
            self._nexus_check_group.setTitle(
                tr("settings.nexus_check_row_title"))
            self._nexus_check_group.setContent(
                tr("settings.nexus_check_row_desc"))
        if self._nexus_advanced_group is not None:
            self._nexus_advanced_group.setTitle(
                tr("settings.nexus_key_row_title"))
            self._nexus_advanced_group.setContent(
                tr("settings.nexus_key_row_desc"))
            self._nexus_advanced_toggle.setText(
                tr("settings.nexus_advanced_hide")
                if self._nexus_advanced_group.isVisible()
                else tr("settings.nexus_advanced_show"))
        self._nexus_key_input.setPlaceholderText(
            tr("settings.nexus_key_placeholder"))
        self._nexus_save_key_btn.setText(tr("settings.nexus_save"))
        self._nexus_get_key_link.setText(tr("settings.nexus_get_key"))
        # SSO + nxm:// rows are state-aware; the refresh helpers
        # already pull every label/tooltip through tr().
        self._refresh_sso_button()
        self._refresh_nxm_button()
        if getattr(self, "_nxm_label", None) is not None:
            self._nxm_label.setText(tr("settings.nxm_row_desc"))
        # PrivateBin card
        self._privatebin_card.setTitle(tr("settings.privatebin_title"))
        if self._privatebin_instance_group is not None:
            self._privatebin_instance_group.setTitle(
                tr("settings.privatebin_instance_row_title"))
            self._privatebin_instance_group.setContent(
                tr("settings.privatebin_instance_row_desc"))
        if self._privatebin_expire_group is not None:
            self._privatebin_expire_group.setTitle(
                tr("settings.privatebin_expire_row_title"))
            self._privatebin_expire_group.setContent(
                tr("settings.privatebin_expire_row_desc"))
        self._privatebin_save_btn.setText(tr("settings.nexus_save"))
        self._privatebin_hint.setText(tr("settings.privatebin_hint"))
        self._privatebin_expire_combo.blockSignals(True)
        idx = self._privatebin_expire_combo.currentIndex()
        self._privatebin_expire_combo.clear()
        self._privatebin_expire_combo.addItems(
            self._privatebin_expire_labels())
        if 0 <= idx < self._privatebin_expire_combo.count():
            self._privatebin_expire_combo.setCurrentIndex(idx)
        self._privatebin_expire_combo.blockSignals(False)
        # CDMods storage location card
        self._cdmods_path_card.setTitle(tr("settings.cdmods_path_section"))
        if self._cdmods_path_group is not None:
            self._cdmods_path_group.setTitle(
                tr("settings.cdmods_path_row_title"))
            self._cdmods_path_group.setContent(
                tr("settings.cdmods_path_row_desc"))
        self._cdmods_change_btn.setText(tr("settings.cdmods_path_change"))
        self._refresh_cdmods_path_label()
        # About / patch notes card
        from cdumm import __version__ as _cdumm_version
        self._about_card.setTitle(
            tr("settings.about_title", version=_cdumm_version))
        self._about_card.setContent(tr("settings.about_desc"))
        self._about_card.button.setText(tr("settings.view_patch_notes"))

    @staticmethod
    def _privatebin_expire_labels() -> list[str]:
        """Translated display labels for the PrivateBin expiry combo.
        Index-aligned with ``_privatebin_expire_codes``."""
        return [
            tr("settings.privatebin_expire_10min"),
            tr("settings.privatebin_expire_1hour"),
            tr("settings.privatebin_expire_1day"),
            tr("settings.privatebin_expire_1week"),
            tr("settings.privatebin_expire_1month"),
            tr("settings.privatebin_expire_1year"),
        ]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _sync_ui_from_db(self) -> None:
        """Read all settings from SQLite and update UI controls."""
        if not self._config:
            return

        # Theme
        saved_theme = self._config.get("theme") or "light"
        self._theme_combo.blockSignals(True)
        theme_index = {"light": 0, "dark": 1, "auto": 2}.get(saved_theme, 0)
        self._theme_combo.setCurrentIndex(theme_index)
        self._theme_combo.blockSignals(False)

        # Accent colour swatch
        self._set_accent_swatch(self._config.get("accent_color") or "#2878D0")

        # Interface zoom
        zoom = self._config.get("interface_zoom") or "1.0"
        zoom_factors = ("1.0", "1.1", "1.25", "1.5", "1.75", "2.0")
        self._zoom_combo.blockSignals(True)
        self._zoom_combo.setCurrentIndex(
            zoom_factors.index(zoom) if zoom in zoom_factors else 0)
        self._zoom_combo.blockSignals(False)

        # Language — match by code list
        saved_lang = self._config.get("language") or "en"
        self._lang_combo.blockSignals(True)
        codes = getattr(self, '_lang_codes', [])
        if saved_lang in codes:
            self._lang_combo.setCurrentIndex(codes.index(saved_lang))
        self._lang_combo.blockSignals(False)

        # Game directory
        game_dir = self._config.get("game_directory") or ""
        if game_dir:
            self._game_dir_card.setContent(game_dir)
            self._game_dir_card.setToolTip(game_dir)
        elif self._game_dir:
            self._game_dir_card.setContent(str(self._game_dir))
            self._game_dir_card.setToolTip(str(self._game_dir))

        # ASI loader auto-install — unset defaults to "true" to preserve
        # existing behaviour for users who never touch the toggle.
        auto_install = self._config.get("asi_auto_install_loader")
        checked = auto_install != "false"
        self._asi_loader_switch.blockSignals(True)
        self._asi_loader_switch.setChecked(checked)
        self._asi_loader_switch.blockSignals(False)

        # Runtime plugin route on signed game 2.04+ — unset defaults to OFF.
        from cdumm.engine.runtime_apply import SETTING_KEY as _RT_KEY
        rt_val = (self._config.get(_RT_KEY) or "").strip().lower()
        self._runtime_plugin_switch.blockSignals(True)
        self._runtime_plugin_switch.setChecked(rt_val == "true")
        self._runtime_plugin_switch.blockSignals(False)
        self._update_macos_launch_options_status()

        # Hide-on-launch — unset defaults to "true" (existing behavior).
        hide_pref = self._config.get("hide_on_game_launch")
        hide_checked = hide_pref != "false"
        self._hide_on_launch_switch.blockSignals(True)
        self._hide_on_launch_switch.setChecked(hide_checked)
        self._hide_on_launch_switch.blockSignals(False)

        # Save Editor — unset means OFF.
        self._show_save_editor_switch(
            self._config.get(SAVE_EDITOR_KEY) == "true")

        # In-place installs on signed games (#458): unset means OFF.
        from cdumm.engine.inplace_install import SETTING_KEY
        inplace_on = (self._config.get(SETTING_KEY) or "").lower() == "true"
        self._inplace_switch.blockSignals(True)
        self._inplace_switch.setChecked(inplace_on)
        self._inplace_switch.blockSignals(False)

        # Steam launch method (#186). Default index 0 = URI (current
        # behavior), index 1 = applaunch fallback, index 2 = run the
        # game exe directly (what DMM does; bypasses the Steam handoff
        # entirely for installs where the URI errors).
        launch_method = (self._config.get("steam_launch_method") or "").strip().lower()
        method_idx = {"applaunch": 1, "exe": 2}.get(launch_method, 0)
        self._steam_launch_method_combo.blockSignals(True)
        self._steam_launch_method_combo.setCurrentIndex(method_idx)
        self._steam_launch_method_combo.blockSignals(False)

        # NexusMods API key. Pre-fill the Advanced field so it's there
        # if/when the user clicks the toggle, but keep the row hidden
        # by default — the primary path is "Login with Nexus", and
        # showing both at once is the UX clutter the user reported.
        saved_key = self._config.get("nexus_api_key") or ""
        if saved_key and hasattr(self, '_nexus_key_input'):
            self._nexus_key_input.setText(saved_key)
        # Sync the Login/Sign-out button label to the saved-key state.
        if hasattr(self, "_refresh_sso_button"):
            self._refresh_sso_button()

        # CDMods/ storage location label — must reflect any saved
        # cdmods_path override AND fall back to the default game_dir
        # path when no override is set.
        self._refresh_cdmods_path_label()

        # PrivateBin
        if hasattr(self, '_privatebin_instance_input'):
            inst = self._config.get("privatebin_instance") or "https://privatebin.net"
            self._privatebin_instance_input.setText(inst)
            code = self._config.get("privatebin_expire") or "1week"
            if code in self._privatebin_expire_codes:
                self._privatebin_expire_combo.blockSignals(True)
                self._privatebin_expire_combo.setCurrentIndex(
                    self._privatebin_expire_codes.index(code))
                self._privatebin_expire_combo.blockSignals(False)

    def _populate_languages(self) -> None:
        """Fill the language combo from available translation files."""
        from cdumm.i18n import available_languages
        self._lang_combo.blockSignals(True)
        self._lang_combo.clear()
        self._lang_codes = []  # qfluentwidgets ComboBox doesn't support itemData
        for code, name in available_languages():
            self._lang_combo.addItem(name)
            self._lang_codes.append(code)
        self._lang_combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_theme_changed(self, index: int) -> None:
        """Apply theme change immediately and persist to SQLite."""
        theme = {0: "light", 1: "dark", 2: "auto"}.get(index, "light")

        # Persist
        if self._config:
            self._config.set("theme", theme)

        # Apply via qfluentwidgets
        from qfluentwidgets import setTheme, Theme
        if theme == "auto":
            setTheme(Theme.AUTO)
        elif theme == "dark":
            setTheme(Theme.DARK)
        else:
            setTheme(Theme.LIGHT)

        # Re-apply custom styles wiped by qfluentwidgets updateStyleSheet()
        self._reapply_custom_styles()
        logger.info("Theme changed to %s", theme)

    def _show_saved_look(self) -> None:
        saved = look.read()
        self._look_combo.blockSignals(True)
        self._look_combo.setCurrentIndex(look.LOOKS.index(saved))
        self._look_combo.blockSignals(False)
        self._look_restart_btn.setVisible(saved != look.name())

    def _on_look_changed(self, index: int) -> None:
        """Keep the look for the next start, and offer that start."""
        saved = look.write(look.LOOKS[index])
        self._show_saved_look()
        if not saved:
            InfoBar.error(
                title=tr("settings.look"), content=tr("settings.look_not_saved"),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            return
        from cdumm.gui.notifications import restart_app, store
        # only the last choice counts, and the running look needs no restart
        store().drop(getattr(self, "_look_note", None))
        self._look_note = None
        if look.read() == look.name():
            return
        self._look_note = store().add(
            "info", tr("settings.restart_required_title"),
            tr("settings.look_restart"),
            action_label=tr("settings.restart_now"), action_cb=restart_app)

    def _set_accent_swatch(self, hexstr: str) -> None:
        """Paint the little colour preview square next to the button."""
        if look.on():                        # shown as it is, or as the gold
            own = hexstr.lower() != "#2878d0"
            self._accent_swatch.setProperty("lookKeep", own)
            if not own:
                hexstr = look.c()["gold"]
        self._accent_swatch.setStyleSheet(
            f"background-color: {hexstr}; border-radius: 4px; "
            "border: 1px solid rgba(127,127,127,0.5);")

    def _on_pick_accent(self) -> None:
        """Open a colour picker; apply + persist the chosen accent colour."""
        from qfluentwidgets import ColorDialog, setThemeColor
        from PySide6.QtGui import QColor
        current = (self._config.get("accent_color") if self._config else None) or "#2878D0"
        if look.on() and current.lower() == "#2878d0":
            current = look.c()["gold"]       # what it shows as
        dlg = ColorDialog(QColor(current), tr("settings.accent_color"),
                          self.window(), enableAlpha=False)

        def _apply(color: QColor) -> None:
            hexstr = color.name()
            if self._config:
                self._config.set("accent_color", hexstr)
            setThemeColor(hexstr)
            self._set_accent_swatch(hexstr)
            self._reapply_custom_styles()
            # Restyle the hardcoded-blue main buttons across the app so the
            # accent propagates to them too, live.
            from cdumm.gui.accent import notify_changed
            notify_changed()
            logger.info("Accent colour changed to %s", hexstr)

        dlg.colorChanged.connect(_apply)
        dlg.exec()

    def _on_zoom_changed(self, index: int) -> None:
        """Persist the interface zoom. Qt applies the DPI scale at
        startup, so the change takes effect on the next launch."""
        factors = ("1.0", "1.1", "1.25", "1.5", "1.75", "2.0")
        factor = factors[index] if 0 <= index < len(factors) else "1.0"
        if self._config:
            self._config.set("interface_zoom", factor)
        from cdumm.gui.ui_scale import write_ui_scale
        write_ui_scale(factor)
        # Reveal the inline "Restart now" button, and drop a notification
        # into the bell with a Restart-now action so the prompt persists
        # until the user acts on it.
        self._zoom_restart_btn.show()
        try:
            from cdumm.gui.notifications import store, restart_app
            store().add(
                "info", tr("settings.restart_required_title"),
                tr("settings.restart_required"),
                action_label=tr("settings.restart_now"),
                action_cb=restart_app)
        except Exception as e:
            logger.debug("zoom restart notification failed: %s", e)
        logger.info("Interface zoom set to %s (restart pending)", factor)

    def _restart_app(self) -> None:
        """Relaunch CDUMM so a new interface-zoom scale takes effect."""
        from cdumm.gui.notifications import restart_app
        restart_app()

    def _reapply_custom_styles(self) -> None:
        """Re-apply custom widget styles after qfluentwidgets theme update wipes them."""
        self._theme_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._lang_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._zoom_combo.setStyleSheet("ComboBox { text-align: center; }")
        self._look_combo.setStyleSheet("ComboBox { text-align: center; }")

    def _on_language_changed(self, index: int) -> None:
        """Persist language choice and apply at runtime."""
        if index < 0 or index >= len(getattr(self, '_lang_codes', [])):
            return
        code = self._lang_codes[index]

        if self._config:
            self._config.set("language", code)

        # Reload translations immediately
        from cdumm.i18n import load as load_i18n, is_rtl
        load_i18n(code)
        look.language_changed()

        # Update layout direction for RTL/LTR languages
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import Qt as _Qt
        if is_rtl():
            QApplication.instance().setLayoutDirection(_Qt.LayoutDirection.RightToLeft)
        else:
            QApplication.instance().setLayoutDirection(_Qt.LayoutDirection.LeftToRight)

        # Update all visible text in the window
        window = self.window()
        if hasattr(window, '_retranslate_ui'):
            window._retranslate_ui()

        InfoBar.success(
            title=tr("settings.language_applied_title"),
            content=tr("settings.language_applied_body"),
            duration=3000, position=InfoBarPosition.TOP, parent=self.window(),
        )
        logger.info("Language changed to %s", code)

    def _on_asi_loader_toggle_changed(self, checked: bool) -> None:
        """Persist the ASI-loader auto-install preference."""
        if self._config is None:
            return
        self._config.set(
            "asi_auto_install_loader", "true" if checked else "false")
        logger.info(
            "ASI loader auto-install %s", "enabled" if checked else "disabled")

    def _on_runtime_plugin_toggle_changed(self, checked: bool) -> None:
        """Persist the experimental 2.04+ runtime plugin install preference."""
        if self._config is None:
            return
        from cdumm.engine.runtime_apply import (
            INPLACE_SETTING_KEY, SETTING_KEY,
        )
        if checked:
            inplace_val = (
                self._config.get(INPLACE_SETTING_KEY) or ""
            ).strip().lower()
            body = None
            if not getattr(self, "_runtime_route_offered", True):
                body = "settings.runtime_plugin_macos_unavailable"
                why = "this build carries no libCdummRuntime.dylib"
            elif inplace_val == "true":
                body = "settings.runtime_plugin_conflict_body"
                why = f"{INPLACE_SETTING_KEY} is enabled"
            elif self._route_state()[1]:
                body = "settings.runtime_plugin_inplace_state_body"
                why = "an in-place install journal is on record"
            if body is not None:
                self._refuse_route_switch(
                    self._runtime_plugin_switch, SETTING_KEY, body, why)
                return
        self._config.set(SETTING_KEY, "true" if checked else "false")
        logger.info(
            "Runtime plugin signed installs %s",
            "enabled" if checked else "disabled")
        self._update_macos_launch_options_status()

    def _on_remove_runtime_plugin(self) -> None:
        """Uninstall the runtime plugin that Revert leaves in place
        (``runtime_apply.remove_runtime_plugin``), saying what was kept."""
        gd = self._effective_game_dir()
        if gd is None:
            return
        from cdumm.engine import runtime_apply as _ra
        try:
            rep = _ra.remove_runtime_plugin(gd)
        except _ra.RuntimeApplyRefused as e:
            logger.warning("Remove runtime plugin refused: %s", e)
            # The reason asks for a step first (a Revert, or closing the
            # game), so it stays until it is closed rather than vanishing
            # mid-read.
            InfoBar.warning(
                title=tr("settings.remove_runtime_plugin"),
                content=str(e),
                duration=-1,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
            return
        if rep["removed"]:
            body = tr("settings.remove_runtime_plugin_done",
                      count=len(rep["removed"]))
        else:
            body = tr("settings.remove_runtime_plugin_nothing")
        if rep["kept"]:
            body += "\n" + "\n".join(rep["kept"])
        note = rep.get("note")
        if note:
            # macOS Steam: Steam still holds CDUMM's old line, which stops
            # the game, so this one stays until it is closed.
            InfoBar.warning(
                title=tr("settings.remove_runtime_plugin"),
                content=body + "\n\n" + note,
                duration=-1,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
        else:
            InfoBar.success(
                title=tr("settings.remove_runtime_plugin"),
                content=body,
                duration=8000,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
        self._update_macos_launch_options_status()

    def _route_state(self) -> tuple[bool, bool]:
        """``(runtime plugin state on disk, in-place journal on record)``
        for the current game folder; ``(False, False)`` without one."""
        gd = self._effective_game_dir()
        if gd is None:
            return False, False
        from cdumm.engine import runtime_apply as _ra
        from cdumm.engine.cdmods_paths import get_cdmods_root
        try:
            rt = _ra.has_runtime_state(gd)
            ip = _ra.has_inplace_journal(get_cdmods_root(self._config, gd))
        except OSError as e:
            logger.debug("route state check failed: %s", e)
            return False, False
        return rt, ip

    def _refuse_route_switch(self, switch, key: str, body_key: str,
                             why: str) -> None:
        """Put ``switch`` back off, keep ``key`` off, and say why."""
        switch.blockSignals(True)
        switch.setChecked(False)
        switch.blockSignals(False)
        self._config.set(key, "false")
        logger.warning("Refused enabling %s: %s", key, why)
        InfoBar.warning(
            title=tr("settings.runtime_plugin_conflict_title"),
            content=tr(body_key),
            duration=8000,
            position=InfoBarPosition.TOP,
            parent=self.window(),
        )

    def _effective_game_dir(self) -> Path | None:
        if self._game_dir:
            return Path(self._game_dir)
        if self._config is not None:
            saved = (self._config.get("game_directory") or "").strip()
            if saved:
                return Path(saved)
        return None

    def _update_macos_launch_options_status(self) -> None:
        """Refresh the macOS Steam Launch Options card subtitle & tooltip."""
        if not IS_MACOS:
            return
        gd = self._effective_game_dir()
        if gd is None:
            self._macos_launch_opts_card.button.setEnabled(False)
            self._macos_launch_opts_card.setContent(
                tr("settings.macos_steam_launch_options_no_dir"))
            self._macos_launch_opts_card.setToolTip("")
            return
        from cdumm.engine import runtime_apply as _ra
        try:
            opts = _ra.macos_steam_launch_options(gd)
        except _ra.RuntimeApplyRefused as e:
            # A path Steam's Launch Options can't name (Apply refuses too).
            logger.warning("macOS Launch Options: %s", e)
            opts = ""
        # One read of Steam's localconfig.vdf files for every check below.
        state = _ra.macos_launch_options_state(gd)
        installed = self._macos_launcher_installed(gd)
        # Steam can't start the game while the line names a launch.sh that
        # isn't there, so Copy (and the tooltip showing the line, which
        # could be typed in by hand) waits until Apply has written it.
        self._macos_launch_opts_card.setToolTip(opts if installed else "")
        self._macos_launch_opts_card.button.setEnabled(installed and bool(opts))
        if _ra.macos_launch_options_missing_launcher(gd, state=state) is not None:
            # Steam runs a launch.sh that isn't there: "OS Error 260".
            key = "settings.macos_steam_launch_options_launcher_missing"
        elif state.old:
            # CDUMM's old DYLD_INSERT_LIBRARIES line: Mac Steam can't run it.
            key = "settings.macos_steam_launch_options_old_line"
        elif state.configured is True:
            key = "settings.macos_steam_launch_options_configured"
        elif not installed:
            key = "settings.macos_steam_launch_options_install_first"
        elif state.configured is False:
            key = "settings.macos_steam_launch_options_missing"
        else:
            key = "settings.macos_steam_launch_options_unverified"
        self._macos_launch_opts_card.setContent(tr(key))

    @staticmethod
    def _macos_launcher_installed(gd: Path) -> bool:
        """True when this install's ``launch.sh`` (which Steam's Launch
        Options run, written by a macOS runtime Apply) is there."""
        from cdumm.engine import runtime_apply as _ra
        return _ra.macos_launcher_path(gd).is_file()

    def showEvent(self, event) -> None:
        """Re-read the Launch Options card whenever the page shows: an Apply,
        a Revert or a paste in Steam changes it while another page is up."""
        super().showEvent(event)
        self._update_macos_launch_options_status()

    def _on_copy_macos_launch_options(self) -> None:
        """Copy the macOS Steam Launch Options string to the clipboard."""
        gd = self._effective_game_dir()
        if gd is None:
            return
        from cdumm.engine import runtime_apply as _ra
        if not self._macos_launcher_installed(gd):
            # Pasting the line before Apply writes launch.sh stops Steam
            # from starting the game (the button is disabled then too).
            InfoBar.warning(
                title=tr("settings.macos_steam_launch_options"),
                content=tr("settings.macos_steam_launch_options_install_first"),
                duration=-1,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
            self._update_macos_launch_options_status()
            return
        try:
            opts = _ra.macos_steam_launch_options(gd)
        except _ra.RuntimeApplyRefused as e:
            InfoBar.warning(
                title=tr("settings.macos_steam_launch_options"),
                content=str(e),
                duration=-1,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
            return
        QApplication.clipboard().setText(opts)
        InfoBar.success(
            title=tr("macos_runtime.copied_title"),
            content=tr("macos_runtime.copied_body"),
            duration=6000,
            position=InfoBarPosition.TOP,
            parent=self.window(),
        )
        self._update_macos_launch_options_status()

    def _on_hide_on_launch_toggle_changed(self, checked: bool) -> None:
        """Persist the hide-on-game-launch preference."""
        if self._config is None:
            return
        self._config.set(
            "hide_on_game_launch", "true" if checked else "false")
        logger.info(
            "Hide on game launch %s", "enabled" if checked else "disabled")

    def _show_save_editor_switch(self, on: bool) -> None:
        self._save_editor_switch.blockSignals(True)
        self._save_editor_switch.setChecked(on)
        self._save_editor_switch.blockSignals(False)

    def _on_save_editor_toggle_changed(self, checked: bool) -> None:
        """Show or hide the Save Editor, but never with unsaved changes."""
        if self._config is None:
            return
        if not checked and self.save_editor_in_use():
            self._show_save_editor_switch(True)
            InfoBar.warning(
                title=tr("nav.save_editor"),
                content=tr("settings.save_editor_unsaved"),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            return
        self._config.set(SAVE_EDITOR_KEY, "true" if checked else "false")
        self.save_editor_switched.emit(checked)
        logger.info("Save Editor %s", "shown" if checked else "hidden")

    def _on_inplace_toggle_changed(self, checked: bool) -> None:
        """Persist the experimental in-place install opt-in (#458)."""
        if self._config is None:
            return
        from cdumm.engine.inplace_install import SETTING_KEY
        from cdumm.engine.runtime_apply import SETTING_KEY as _RT_KEY
        if checked:
            rt_val = (self._config.get(_RT_KEY) or "").strip().lower()
            body = None
            if rt_val == "true":
                body = "settings.runtime_plugin_conflict_body"
                why = f"{_RT_KEY} is enabled"
            elif self._route_state()[0]:
                body = "settings.inplace_runtime_state_body"
                why = "the runtime plugin's manifest or files are on disk"
            if body is not None:
                self._refuse_route_switch(
                    self._inplace_switch, SETTING_KEY, body, why)
                return
        self._config.set(SETTING_KEY, "true" if checked else "false")
        logger.info("In-place installs on signed games %s",
                    "enabled" if checked else "disabled")

    def _on_steam_launch_method_changed(self, idx: int) -> None:
        """Persist the Steam launch method preference (GitHub #186)."""
        if self._config is None:
            return
        value = {1: "applaunch", 2: "exe"}.get(idx, "uri")
        self._config.set("steam_launch_method", value)
        logger.info("Steam launch method set to %s", value)

    def _on_game_dir_browse(self) -> None:
        """Open a folder browser to change the game directory."""
        current = str(self._game_dir) if self._game_dir else ""
        from cdumm.gui.file_dialogs import pick_directory
        new_dir = pick_directory(
            self.window(), tr("settings.game_dir_picker_title"), current)
        if not new_dir:
            return

        new_path = Path(new_dir)

        # Validate — check for expected game files
        from cdumm.storage.game_finder import validate_game_directory
        if not validate_game_directory(new_path):
            InfoBar.warning(
                title=tr("settings.invalid_dir_title"),
                content=tr("settings.invalid_dir_body"),
                duration=5000, position=InfoBarPosition.TOP, parent=self.window(),
            )
            return

        # Update the pointer file FIRST so a write failure can prevent
        # us from committing the DB-side change too. Earlier the
        # pointer write happened after the cfg.set call and silently
        # swallowed all exceptions, so a read-only AppData / redirected
        # folder caused DB and pointer to disagree — next launch could
        # revert to the old path. Round 11 audit catch.
        from cdumm.platform import app_data_dir
        pointer_file = app_data_dir() / "game_dir.txt"
        try:
            pointer_file.parent.mkdir(parents=True, exist_ok=True)
            pointer_file.write_text(str(new_path), encoding="utf-8")
        except Exception as e:
            logger.error(
                "settings: failed to write game_dir pointer at %s: %s",
                pointer_file, e)
            InfoBar.error(
                title=tr("infobar.error"),
                content=str(e),
                duration=8000, position=InfoBarPosition.TOP, parent=self)
            return

        # Persist (only after pointer write succeeded)
        if self._config:
            self._config.set("game_directory", str(new_path))

        self._game_dir = new_path
        self._game_dir_card.setContent(str(new_path))
        self._game_dir_card.setToolTip(str(new_path))

        # Notify parent
        self.game_dir_changed.emit(new_path)

        InfoBar.success(
            title=tr("settings.game_dir_changed_title"),
            content=tr("settings.game_dir_changed_body", path=str(new_path)),
            duration=5000, position=InfoBarPosition.TOP, parent=self.window(),
        )
        logger.info("Game directory changed to %s", new_path)

    def _refresh_nxm_button(self) -> None:
        """Sync nxm:// register/unregister button label with current state."""
        if self._nxm_toggle_btn is None:
            return  # row hidden on macOS / Linux
        from cdumm.engine.nxm_handler import is_handler_registered
        if is_handler_registered():
            self._nxm_toggle_btn.setText(tr("settings.nxm_unregister"))
        else:
            self._nxm_toggle_btn.setText(tr("settings.nxm_register"))

    def _on_nxm_toggle(self) -> None:
        """Register/unregister CDUMM as the nxm:// protocol handler.

        Safety: when another mod manager (Vortex/MO2) already owns the
        scheme, we refuse to overwrite silently. The user gets a
        confirmation dialog that shows the existing command string so
        they can decide whether to take over. Codex P1 — previous code
        auto-retried with ``force=True`` in the same click, defeating
        the explicit-opt-in contract documented in ``nxm_handler.py``.

        macOS: nxm:// scheme registration isn't yet implemented
        (see MACOS.md). The button is hidden by ``set_managers`` on
        that platform; the early-return below is belt-and-braces
        for any direct caller.
        """
        from cdumm.platform import IS_LINUX, IS_WINDOWS
        if not (IS_WINDOWS or IS_LINUX):
            self._set_nexus_status(
                tr("settings.nxm_unsupported_platform"),
                InfoLevel.INFOAMTION)
            return
        from cdumm.engine.nxm_handler import (
            existing_handler_description, is_handler_registered,
            register_handler, unregister_handler,
        )
        if is_handler_registered():
            ok = unregister_handler()
            msg = (tr("settings.nxm_unregistered") if ok
                   else tr("settings.nxm_unregister_failed"))
            self._set_nexus_status(msg, InfoLevel.SUCCESS if ok else InfoLevel.ERROR)
            self._refresh_nxm_button()
            return

        # Try non-destructive register first.
        ok = register_handler(force=False)
        if ok:
            self._set_nexus_status(
                tr("settings.nxm_registered"),
                InfoLevel.SUCCESS)
            self._refresh_nxm_button()
            return

        # Another mod manager owns the scheme — ask before stomping.
        existing_cmd = existing_handler_description() or "(unknown)"
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("settings.nxm_other_handler_title"))
        box.setText(tr("settings.nxm_other_handler_text"))
        box.setInformativeText(
            tr("settings.nxm_other_handler_info", handler=existing_cmd))
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        choice = box.exec_() if hasattr(box, "exec_") else box.exec()
        if choice != QMessageBox.StandardButton.Yes:
            self._set_nexus_status(
                tr("settings.nxm_register_cancelled"),
                InfoLevel.INFOAMTION)
            self._refresh_nxm_button()
            return

        ok = register_handler(force=True)
        msg = (tr("settings.nxm_registered") if ok
               else tr("settings.nxm_register_failed"))
        self._set_nexus_status(msg, InfoLevel.SUCCESS if ok else InfoLevel.ERROR)
        self._refresh_nxm_button()

    def _refresh_sso_button(self) -> None:
        """Sync the SSO button + label to the current saved-key state.

        - No key  → label = recommended-flow copy, button = "Login with Nexus".
        - Has key → label = "Signed in. Click Sign out to revoke.",
                    button = "Sign out".
        - Slug not yet approved (rare) → button disabled, tooltip explains.
        """
        if not self._db:
            return
        from cdumm.engine.nexus_sso import slug_placeholder
        from cdumm.storage.config import Config
        sso_ready = not slug_placeholder()
        saved_key = (Config(self._db).get("nexus_api_key") or "").strip()
        if saved_key:
            self._sso_label.setText(tr("settings.sso_signed_in_label"))
            self._sso_login_btn.setText(tr("settings.sso_signout"))
            self._sso_login_btn.setEnabled(True)
            self._sso_login_btn.setToolTip(
                tr("settings.sso_signout_tooltip"))
        else:
            self._sso_label.setText(tr("settings.sso_login_label"))
            self._sso_login_btn.setText(tr("settings.sso_login"))
            self._sso_login_btn.setEnabled(sso_ready)
            if sso_ready:
                self._sso_login_btn.setToolTip(
                    tr("settings.sso_login_tooltip"))
            else:
                self._sso_login_btn.setToolTip(
                    tr("settings.sso_pending_tooltip"))

    def _on_sso_button_clicked(self) -> None:
        """Dispatch the dual-purpose SSO/Sign-out button."""
        if not self._db:
            return
        from cdumm.storage.config import Config
        saved_key = (Config(self._db).get("nexus_api_key") or "").strip()
        if saved_key:
            self._on_sso_logout()
        else:
            self._on_sso_login()

    def _on_sso_logout(self) -> None:
        """Clear the saved API key, refresh the UI, and drop cached
        update results so pills go neutral immediately.

        The nxm:// handler registration is a system-level setting and
        is NOT touched here — signing out doesn't unregister the
        protocol handler.
        """
        if not self._db:
            return
        from cdumm.storage.config import Config
        cfg = Config(self._db)
        cfg.set("nexus_api_key", "")
        if hasattr(self, "_nexus_key_input"):
            self._nexus_key_input.setText("")
        # Drop the rejected-auth banner if it was up — the user
        # explicitly chose to sign out, not a transient auth error.
        try:
            from cdumm.gui.fluent_window import _clear_auth_banner_state
            _clear_auth_banner_state(self.window())
        except Exception as _e:
            logger.debug("auth banner clear (logout) failed: %s", _e)
        # Drop cached Nexus update results so pills don't lie about
        # state we can no longer verify.
        try:
            win = self.window()
            if hasattr(win, "_nexus_updates"):
                win._nexus_updates = {}
            if hasattr(win, "paz_mods_page"):
                win.paz_mods_page.set_nexus_updates({})
            if hasattr(win, "asi_plugins_page"):
                try:
                    win.asi_plugins_page.set_nexus_updates({})
                except AttributeError:
                    pass
        except Exception as _e:
            logger.debug("post-logout pill clear failed: %s", _e)
        self._set_nexus_status(
            tr("settings.sso_signed_out_status"),
            InfoLevel.INFOAMTION)
        self._refresh_sso_button()

    def _on_sso_login(self) -> None:
        """Run the SSO WebSocket flow. Disabled while awaiting slug approval."""
        from PySide6.QtCore import QMetaObject, Qt as _Qt
        from cdumm.engine.nexus_sso import start_sso_flow
        self._sso_login_btn.setEnabled(False)
        self._set_nexus_status(
            tr("settings.sso_opening_browser"), InfoLevel.INFOAMTION)

        def _on_key(api_key: str) -> None:
            # Called from the websocket thread — marshal to GUI thread
            # by stashing the result and invoking a slot.
            self._pending_sso_key = api_key
            QMetaObject.invokeMethod(
                self, "_sso_finished_ok",
                _Qt.ConnectionType.QueuedConnection)

        def _on_error(msg: str) -> None:
            self._pending_sso_err = msg
            QMetaObject.invokeMethod(
                self, "_sso_finished_err",
                _Qt.ConnectionType.QueuedConnection)

        start_sso_flow(_on_key, _on_error)

    @Slot()
    def _sso_finished_ok(self) -> None:
        from cdumm.storage.config import Config
        key = getattr(self, "_pending_sso_key", "") or ""
        if not key:
            self._sso_finished_err()
            return
        Config(self._db).set("nexus_api_key", key)
        self._nexus_key_input.setText(key)
        # Bug 52: SSO-returned key is by definition valid; drop any
        # stale rejected-auth banner so the user doesn't see a red
        # warning hovering over a successful login.
        try:
            from cdumm.gui.fluent_window import _clear_auth_banner_state
            _clear_auth_banner_state(self.window())
        except Exception as _e:
            logger.debug("auth banner clear (SSO) failed: %s", _e)
        self._set_nexus_status(
            tr("settings.sso_signed_in_status"), InfoLevel.SUCCESS)
        # Flip the dual-purpose button to "Sign out" mode now that
        # a key is saved.
        self._refresh_sso_button()
        # User-requested: kick off a Check for Mod Updates automatically
        # 2 seconds after sign-in so users don't have to find and click
        # the button. Goes through the same handler the button uses.
        from PySide6.QtCore import QTimer
        QTimer.singleShot(2000, self._on_check_nexus_updates)

    @Slot()
    def _sso_finished_err(self) -> None:
        msg = (getattr(self, "_pending_sso_err", "")
               or tr("settings.sso_unknown_error"))
        self._set_nexus_status(
            tr("settings.sso_failed", error=msg), InfoLevel.ERROR)
        # Re-enable so the user can retry. Only disabled when the slug
        # itself is not yet approved.
        from cdumm.engine.nexus_sso import slug_placeholder
        self._sso_login_btn.setEnabled(not slug_placeholder())

    def _on_save_nexus_key(self) -> None:
        key = self._nexus_key_input.text().strip()
        if not self._db:
            return
        from cdumm.storage.config import Config
        cfg = Config(self._db)
        user = _persist_nexus_key_if_valid(key, cfg)
        # Saving a (cleared OR new) key always changes the saved-key
        # state, so resync the dual-purpose Login / Sign-out button.
        self._refresh_sso_button()
        if not key:
            # Bug 51: clearing the key should also dismiss the
            # rejected-auth banner — the user is starting over.
            try:
                from cdumm.gui.fluent_window import _clear_auth_banner_state
                _clear_auth_banner_state(self.window())
            except Exception as _e:
                logger.debug("auth banner clear failed: %s", _e)
            self._set_nexus_status(
                tr("settings.nexus_key_cleared"), InfoLevel.INFOAMTION)
            return
        if user:
            # Bug #32: proactively dismiss the auth-rejected banner so
            # the user doesn't see it hovering after they just fixed
            # the key. The flag reset also lets a LATER failure re-
            # show the banner instead of being squelched by the
            # already-shown gate.
            try:
                from cdumm.gui.fluent_window import _clear_auth_banner_state
                _clear_auth_banner_state(self.window())
            except Exception as _e:
                logger.debug("auth banner clear failed: %s", _e)
            name = user.get("name", "Unknown")
            self._set_nexus_status(
                tr("settings.nexus_logged_in", name=name), InfoLevel.SUCCESS)
            # Same auto-check as SSO: spare the user the extra click.
            from PySide6.QtCore import QTimer
            QTimer.singleShot(2000, self._on_check_nexus_updates)
        else:
            self._set_nexus_status(
                tr("settings.nexus_invalid_key"), InfoLevel.ERROR)

    def _on_save_privatebin_settings(self) -> None:
        if not self._config:
            return
        inst = self._privatebin_instance_input.text().strip() or "https://privatebin.net"
        # Normalise: drop trailing slash is fine either way for httpx, but keep one.
        if not inst.endswith("/"):
            inst = inst + "/"
        idx = self._privatebin_expire_combo.currentIndex()
        code = self._privatebin_expire_codes[idx] if 0 <= idx < len(self._privatebin_expire_codes) else "1week"
        self._config.set("privatebin_instance", inst)
        self._config.set("privatebin_expire", code)
        InfoBar.success(
            title=tr("main.saved"),
            content=tr("settings.privatebin_saved"),
            duration=2500, position=InfoBarPosition.TOP, parent=self.window(),
        )

    def _on_view_patch_notes(self) -> None:
        """Open the patch notes dialog with the FULL changelog (every
        version, not just the latest). Lets users re-open the dialog
        any time after install — the on-launch auto-show is a one-shot
        per upgrade and easy to dismiss accidentally.
        """
        try:
            from cdumm.gui.changelog import PatchNotesDialog
            PatchNotesDialog(self.window(), latest_only=False).exec()
        except Exception as e:
            logger.warning("View Patch Notes failed to open: %s", e)
            InfoBar.error(
                title=tr("settings.view_patch_notes_failed_title"),
                content=str(e),
                duration=4000, position=InfoBarPosition.TOP,
                parent=self.window(),
            )

    def _on_check_nexus_updates(self) -> None:
        if not self._db:
            return
        from cdumm.storage.config import Config
        api_key = Config(self._db).get("nexus_api_key")
        if not api_key:
            self._set_nexus_status(
                tr("settings.nexus_need_key"), InfoLevel.ERROR)
            return
        self._set_nexus_status(
            tr("settings.nexus_checking"), InfoLevel.INFOAMTION)
        self._nexus_check_btn.setEnabled(False)
        # Read mods on main thread (SQLite connections can't cross threads).
        # Union PAZ mods and ASI plugins — the automatic background check
        # already does this, so the manual button must match it. Without
        # this union, users with linked ASI plugins got false 'all up to
        # date' results (Codex P2 regression).
        try:
            cursor = self._db.connection.execute(
                "SELECT id, name, version, nexus_mod_id, nexus_last_checked_at, "
                "nexus_real_file_id, drop_name "
                "FROM mods WHERE mod_type = 'paz'")
            # drop_name: original Nexus filename for the renamed-mod
            # match fallback, same as the auto-check path.
            mods = [{"id": r[0], "name": r[1], "version": r[2],
                     "nexus_mod_id": r[3],
                     "nexus_last_checked_at": r[4],
                     "nexus_real_file_id": r[5],
                     "drop_name": r[6]}
                    for r in cursor.fetchall()]
            # Bug 43: match the auto-check — read nexus_real_file_id
            # + nexus_last_checked_at so ASI plugins get chain-walk
            # + feed-skip just like PAZ mods.
            cursor = self._db.connection.execute(
                "SELECT name, version, nexus_mod_id, "
                "nexus_real_file_id, nexus_last_checked_at "
                "FROM asi_plugin_state")
            asi_mods = [{"id": None, "name": r[0], "version": r[1],
                         "nexus_mod_id": r[2],
                         "nexus_real_file_id": r[3] or 0,
                         "nexus_last_checked_at": r[4] or 0}
                        for r in cursor.fetchall()]
        except Exception as e:
            self._set_nexus_status(
                tr("settings.nexus_db_error", error=str(e)), InfoLevel.ERROR)
            self._nexus_check_btn.setEnabled(True)
            return

        combined = mods + asi_mods
        # GitHub #379 (vizionblind on Nexus): mods without a Nexus id are
        # invisible to check_mod_updates, and a result of "no outdated
        # mods" was rendered as "All mods are up to date!" even when NOT
        # ONE mod was actually checkable. Count them here (main thread)
        # so the result slot can say what was really checked.
        def _linked(m):
            try:
                return int(m.get("nexus_mod_id") or 0) > 0
            except (TypeError, ValueError):
                return False
        self._pending_linked = sum(1 for m in combined if _linked(m))
        self._pending_unlinked = len(combined) - self._pending_linked
        _db = self._db

        import threading
        def _check():
            try:
                from cdumm.engine.nexus_api import (
                    check_mod_updates, NexusAuthError, NexusRateLimited,
                )
                # Unpack 4-tuple: the 4th element (backfill map) is
                # owned by the main window's _apply_nexus_update_colors
                # slot. Discarding here is intentional — a manual
                # "Check for Mod Updates" click in Settings runs this
                # same pipeline, and the backfill is handled on the
                # separate auto-check path that the main window drives.
                updates, checked_ids, now_ts, _backfill = check_mod_updates(
                    combined, api_key)
                self._pending_updates = updates
                self._pending_checked_ids = checked_ids
                self._pending_checked_ts = now_ts
                self._pending_error = None
            except NexusAuthError as e:
                # Bug 37: surface the same "API key rejected" message
                # the auto-check banner uses, not a generic toast.
                self._pending_updates = []
                self._pending_checked_ids = []
                self._pending_checked_ts = 0
                self._pending_error = f"auth:{e}"
            except NexusRateLimited as e:
                # Bug 37: distinct message for rate-limit so the user
                # knows to wait for the hourly reset instead of
                # re-entering their key.
                self._pending_updates = []
                self._pending_checked_ids = []
                self._pending_checked_ts = 0
                self._pending_error = (
                    f"rate_limited:{getattr(e, 'reset_at', 0)}")
            except Exception as e:
                self._pending_updates = []
                self._pending_checked_ids = []
                self._pending_checked_ts = 0
                self._pending_error = str(e)
            from PySide6.QtCore import QMetaObject, Qt as _Qt
            QMetaObject.invokeMethod(
                self, "_show_nexus_results", _Qt.ConnectionType.QueuedConnection)
        threading.Thread(target=_check, daemon=True).start()

    @Slot()
    def _show_nexus_results(self) -> None:
        self._nexus_check_btn.setEnabled(True)
        # Persist last-checked timestamps on the GUI thread — worker can't
        # because SQLite connections are thread-bound. Only rows that had
        # a successful file-list fetch are in checked_ids.
        checked_ids = getattr(self, "_pending_checked_ids", [])
        now_ts = getattr(self, "_pending_checked_ts", 0)
        if self._db and checked_ids and now_ts:
            try:
                placeholders = ",".join("?" * len(checked_ids))
                self._db.connection.execute(
                    f"UPDATE mods SET nexus_last_checked_at = ? "
                    f"WHERE id IN ({placeholders})",
                    [now_ts, *checked_ids])
                self._db.connection.commit()
            except Exception as e:
                logger.debug("nexus_last_checked_at persist failed: %s", e)
        error = getattr(self, "_pending_error", None)
        kind, detail = _classify_settings_error(error)
        if kind == "auth":
            # Same wording as the auto-check banner so users hear
            # one consistent message for the same failure.
            self._set_nexus_status(
                tr("settings.nexus_auth_rejected_title"),
                InfoLevel.ERROR)
            return
        if kind == "rate_limited":
            self._set_nexus_status(
                tr("settings.nexus_rate_limited"), InfoLevel.WARNING)
            return
        if kind == "generic":
            self._set_nexus_status(
                tr("settings.nexus_error", error=detail[:80]),
                InfoLevel.ERROR)
            return
        from cdumm.engine.nexus_api import filter_outdated
        # ``_pending_updates`` includes confirmed-current entries too
        # (three-state pill support). The dialog only wants truly
        # outdated mods — filter them out or we claim every matched
        # mod has a newer version on Nexus, with local == latest.
        outdated = filter_outdated(getattr(self, "_pending_updates", []))
        linked = getattr(self, "_pending_linked", 0)
        unlinked = getattr(self, "_pending_unlinked", 0)
        if not outdated:
            # "Up to date" is only an honest summary for mods that were
            # actually checkable. A mod imported from a manually
            # downloaded archive has no Nexus id, is skipped entirely by
            # check_mod_updates, and used to be silently counted into
            # "All mods are up to date!" -- a user whose whole library
            # was imported that way got a green success with zero mods
            # checked (GitHub #379).
            if linked == 0 and unlinked > 0:
                self._set_nexus_status(
                    tr("settings.nexus_none_linked", count=unlinked),
                    InfoLevel.WARNING)
                return
            if unlinked > 0:
                self._set_nexus_status(
                    tr("settings.nexus_up_to_date_partial",
                       checked=linked, unlinked=unlinked),
                    InfoLevel.SUCCESS)
                return
            self._set_nexus_status(
                tr("settings.nexus_all_up_to_date"), InfoLevel.SUCCESS)
            return
        lines = [f"{u.local_name}: {u.local_version} -> {u.latest_version}" for u in outdated]
        self._set_nexus_status(
            tr("settings.nexus_updates_available", count=len(outdated)),
            InfoLevel.ATTENTION)
        from PySide6.QtWidgets import QMessageBox
        msg = QMessageBox(self.window())
        msg.setWindowTitle(tr("settings.nexus_updates_title", count=len(outdated)))
        msg.setText(tr("settings.nexus_newer_versions") + "\n\n" + "\n".join(lines))
        # Qt 6 deprecated exec_ in favour of exec; both still work on the
        # PySide6 versions we ship. Must stay MODAL — msg.show() (the old
        # fallback) was modeless, which Codex flagged as P2.
        msg.exec_() if hasattr(msg, "exec_") else msg.exec()

    def _add_row(self, card, row: QWidget, slab: bool = True) -> None:
        """What belongs to ``card``: below it, and with the look as one more
        row of it."""
        if not look.on():
            self._layout.addWidget(row)
            return
        if slab:
            parts.slab(row)
            row.setMinimumHeight(56)
            row.layout().setContentsMargins(16, 10, 16, 10)
            row.layout().setSpacing(16)
            for label in row.findChildren(BodyLabel):
                label.setContentsMargins(6, 0, 6, 0)
        card.groupLayout.addWidget(row)

    # ------------------------------------------------------------------
    # Status helper — theme-aware badge swap
    # ------------------------------------------------------------------

    def _set_nexus_status(self, text: str, level: "InfoLevel") -> None:
        """Update the inline status row with a theme-aware badge + message.

        Replaces the previous hex-coded ``setStyleSheet`` approach — those
        colours survived in light mode but crushed to unreadable in dark.
        ``IconInfoBadge`` picks its palette from the current Fluent theme.
        """
        if look.on():
            self._nexus_status_row.setHidden(not text)
        if not text:
            self._nexus_status.setText("")
            self._nexus_status_badge.hide()
            return

        icon_for_level = {
            InfoLevel.SUCCESS: FluentIcon.ACCEPT,
            InfoLevel.ERROR: FluentIcon.CLOSE,
            InfoLevel.WARNING: FluentIcon.INFO,
            InfoLevel.ATTENTION: FluentIcon.SYNC,
            InfoLevel.INFOAMTION: FluentIcon.INFO,
        }.get(level, FluentIcon.INFO)

        old = self._nexus_status_badge
        parent = old.parentWidget()
        layout = parent.layout() if parent else None
        index = layout.indexOf(old) if layout else -1
        old.hide()
        old.deleteLater()
        new_badge = IconInfoBadge.make(icon_for_level, parent, level=level)
        new_badge.setFixedSize(18, 18)
        if layout is not None and index >= 0:
            layout.insertWidget(index, new_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._nexus_status_badge = new_badge
        self._nexus_status.setText(text)

    # ------------------------------------------------------------------
    # CDMods/ storage location override (Task 3.3)
    # ------------------------------------------------------------------

    def _refresh_cdmods_path_label(self) -> None:
        """Display the currently resolved CDMods/ root path. Falls back
        to a friendly placeholder when no game_dir is wired up yet."""
        if not hasattr(self, "_cdmods_path_label"):
            return
        from cdumm.engine.cdmods_paths import get_cdmods_root
        if self._game_dir is None:
            self._cdmods_path_label.setText(
                tr("settings.cdmods_path_unconfigured"))
            self._cdmods_path_label.setToolTip("")
            return
        try:
            resolved = get_cdmods_root(self._config, Path(self._game_dir))
        except Exception as e:
            logger.debug("cdmods_path resolve failed: %s", e)
            self._cdmods_path_label.setText(
                tr("settings.cdmods_path_unconfigured"))
            return
        self._cdmods_path_label.setText(str(resolved))
        self._cdmods_path_label.setToolTip(str(resolved))

    def _on_change_cdmods_path(self) -> None:
        """Open the folder picker, validate writability, then persist
        the chosen path via ``_on_cdmods_path_changed``."""
        import os
        from cdumm.engine.cdmods_paths import get_cdmods_root

        # Seed the dialog at the current resolved path so the user lands
        # somewhere familiar instead of the home directory.
        start_dir = ""
        try:
            if self._game_dir is not None:
                start_dir = str(get_cdmods_root(self._config, Path(self._game_dir)))
        except Exception:
            start_dir = ""

        from cdumm.gui.file_dialogs import pick_directory
        picked = pick_directory(
            self, tr("settings.cdmods_path_picker_title"), start_dir)
        if not picked:
            return  # user cancelled
        picked_path = Path(picked)
        if not os.access(str(picked_path), os.W_OK):
            InfoBar.error(
                title=tr("settings.cdmods_path_not_writable_title"),
                content=tr("settings.cdmods_path_not_writable_body"),
                duration=4000,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
            return
        self._on_cdmods_path_changed(picked_path)

    def _on_cdmods_path_changed(self, new_path: Path) -> None:
        """Persist the chosen ``new_path`` to the ``cdmods_path`` config
        key, MOVE the existing CDMods/ contents to the new location
        (with checksum verification), and refresh the displayed label.

        The migration is the load-bearing piece. Without it, switching
        the path orphans every existing source/vanilla snapshot/cdumm.db
        at the old location and the user thinks their library vanished.
        We show a confirmation dialog first because the move can take
        minutes on a slow drive and is non-recoverable mid-flight.
        """
        if self._config is None:
            logger.warning("cdmods_path change requested with no config")
            return

        # Resolve the OLD path BEFORE we change the setting. That's
        # the source we're moving away from. If no game_dir is wired
        # up there's nothing to migrate (fresh install path), so just
        # persist the override.
        from cdumm.engine.cdmods_paths import get_cdmods_root
        old_path: Path | None = None
        try:
            if self._game_dir is not None:
                old_path = get_cdmods_root(self._config, Path(self._game_dir))
        except Exception as e:
            logger.debug("cdmods_path: resolving old root failed: %s", e)
            old_path = None

        # No-op when the user re-picks the same folder. Avoids the
        # "destination not empty" guard inside migrate_cdmods firing
        # against itself.
        if old_path is not None and old_path.resolve() == new_path.resolve():
            self._config.set("cdmods_path", str(new_path))
            self._refresh_cdmods_path_label()
            return

        # Nothing to migrate when old_path doesn't exist or is empty.
        needs_migration = (
            old_path is not None
            and old_path.exists()
            and old_path.is_dir()
            and any(old_path.iterdir())
        )

        if needs_migration:
            # Confirm the move with the user (potentially several
            # minutes on a slow drive, non-recoverable mid-flight).
            from PySide6.QtWidgets import QMessageBox
            box = QMessageBox(self.window())
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(
                tr("settings.cdmods_path_migrate_confirm_title"))
            box.setText(
                tr("settings.cdmods_path_migrate_confirm_text",
                   old=str(old_path), new=str(new_path)))
            box.setStandardButtons(
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            run_dialog = getattr(box, "exec_", None) or box.exec
            choice = run_dialog()
            if choice != QMessageBox.StandardButton.Yes:
                logger.info("cdmods_path: user cancelled migration")
                return

            # Hand off to the window. The window owns the DB lifecycle
            # and is the only place that can safely:
            #   1. Close the live SQLite connection (Windows file lock
            #      otherwise blocks shutil.rmtree of cdumm.db inside
            #      the old CDMods/ tree , WinError 32).
            #   2. Run migrate_cdmods(old, new).
            #   3. Reopen the DB at new_path / "cdumm.db".
            #   4. Persist cdmods_path to the NEW DB and write the
            #      bootstrap pointer file (otherwise C3: override
            #      lands in the deleted-old DB and is lost).
            # Updating the label happens via refresh() once the window
            # re-wires this page through set_managers.
            logger.info(
                "cdmods_path: requesting window-level migration "
                "%s -> %s", old_path, new_path)
            self.cdmods_path_change_requested.emit(old_path, new_path)
            return

        # No migration needed: persist directly to the open DB.
        self._config.set("cdmods_path", str(new_path))
        # Also write a bootstrap-time pointer file in %LOCALAPPDATA%
        # so the NEXT CDUMM launch can find the override BEFORE
        # opening the DB (chicken-and-egg: cdmods_path config lives
        # inside cdumm.db which lives inside the override location).
        # Without this, the next launch creates an empty CDMods/ at
        # the default and the user's library appears wiped.
        from cdumm.engine.cdmods_paths import write_cdmods_path_pointer
        write_cdmods_path_pointer(new_path)
        logger.info("cdmods_path override set to %s", new_path)
        self._refresh_cdmods_path_label()
        InfoBar.success(
            title=tr("settings.cdmods_path_migrate_done_title"),
            content=str(new_path),
            duration=5000,
            position=InfoBarPosition.TOP,
            parent=self.window(),
        )
