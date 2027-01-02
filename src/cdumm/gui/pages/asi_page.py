"""ASI Plugins page for CDUMM v3 — card-based layout matching PAZ Mods page.

Rebuilt to use the same visual treatment as ModsPage: summary bar at top,
section header with search, select-all checkbox, card list with multi-select,
right-click context menu, and Ctrl+Click/Shift+Click selection.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QMimeData, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    FluentIcon,
    IconWidget,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    getFont,
    isDarkTheme,
    setCustomStyleSheet,
)

from cdumm.asi.asi_manager import AsiManager, AsiPlugin
from cdumm.gui.components.add_mod import AddMod, ButtonRow
from cdumm.i18n import tr
from cdumm.platform import IS_LINUX, IS_MACOS, IS_WINDOWS

logger = logging.getLogger(__name__)


# ======================================================================
# Color tables (shared with mod_card.py conventions)
# ======================================================================

_STATUS_COLORS = {
    "enabled": {
        "light": {"bg": "#E3F7E6", "text": "#1B8A34", "border": "#8BD79A"},
        "dark":  {"bg": "#16371C", "text": "#57DB84", "border": "#2F9E4C"},
    },
    "disabled": {
        "light": {"bg": "#F5F5F5", "text": "#757575", "border": "#E0E0E0"},
        "dark":  {"bg": "#252830", "text": "#6B7280", "border": "#3A3E48"},
    },
}

_SIZE_COLORS = {
    "light": {"bg": "#E8EAF6", "text": "#283593", "border": "#9FA8DA"},
    "dark":  {"bg": "#1A2040", "text": "#9FA8DA", "border": "#2D3A6E"},
}

_CARD_COLORS = {
    "light": {"bg": "#FFFFFF", "border": "#E5E7EB", "hover": "#F9FAFB"},
    "dark":  {"bg": "#1C2028", "border": "#3A4250", "hover": "#2D3340"},
}


def _theme_key() -> str:
    return "dark" if isDarkTheme() else "light"


_PILL_PADDING = 14


def _pill_qss(colors: dict) -> str:
    return (
        f"background: {colors['bg']};"
        f"color: {colors['text']};"
        f"border: 1px solid {colors['border']};"
        "border-radius: 11px;"
        f"padding: 4px {_PILL_PADDING}px;"
        "font-size: 12px;"
        "font-weight: 600;"
    )


def _version_qss(colors: dict) -> str:
    """The version pill has one width on every card, so that they line up.
    With a pill's usual padding "0.5.190" lost its first and last digit."""
    from cdumm.gui.components.mod_card import _pill_qss as pill_qss
    return pill_qss(colors) + "padding: 4px 2px;"


def _humanize_size(size_bytes: int) -> str:
    """Format bytes as human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


# ======================================================================
# AsiStatusBadge
# ======================================================================

class _AsiStatusBadge(QLabel):
    """Colored pill badge showing ASI plugin status (Enabled/Disabled)."""

    def __init__(self, status: str, parent=None):
        super().__init__(parent)
        self._status = status.lower()
        self.setFixedHeight(22)
        self.setText(tr(f"status.{self._status}"))
        self._apply_style()
        self._fit_width()

    def set_status(self, status: str) -> None:
        self._status = status.lower()
        self.setText(tr(f"status.{self._status}"))
        self._apply_style()
        self._fit_width()

    def _fit_width(self) -> None:
        """Wide enough for either status in the current language, so the
        badges of all cards are as wide as each other."""
        self.ensurePolished()           # the stylesheet's font
        words = max(self.fontMetrics().horizontalAdvance(tr(key))
                    for key in ("status.enabled", "status.disabled"))
        self.setFixedWidth(max(85, words + 2 * (_PILL_PADDING + 1) + 2))

    def _apply_style(self) -> None:
        key = _theme_key()
        colors = _STATUS_COLORS.get(self._status, _STATUS_COLORS["disabled"])
        self.setStyleSheet(_pill_qss(colors[key]))

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == event.Type.ApplicationPaletteChange:
            self._apply_style()


# ======================================================================
# AsiCard
# ======================================================================

class AsiCard(CardWidget):
    """Card representing a single ASI plugin.

    Same fixed-column layout as ModCard for visual consistency:
      Col 0: Checkbox  (24px)
      Col 1: Order     (30px)
      Col 2: Name+Author (stretch)
      Col 3: Status    (85px, more for longer words)
      Col 4: Size pill  (70px)
      Col 5: Config icon (18px, visible if INI exists)
    """

    toggled = Signal(str, bool)       # plugin name, checked
    config_clicked = Signal(str)      # plugin name
    context_menu_requested = Signal(str, object)  # plugin name, QPoint
    card_clicked = Signal(str, object)  # plugin name, QMouseEvent
    renamed = Signal(str, str)  # old plugin name, new name

    def __init__(
        self,
        plugin: AsiPlugin,
        order: int,
        is_new: bool = False,
        version: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._plugin = plugin
        # Raw on-disk plugin name (file stem). The label shows a
        # prettified version of it; rename plumbing must operate on
        # THIS string or the page-side lookup by plugin.name never
        # matches and the rename silently fails to persist.
        self._raw_name = plugin.name
        self._selected = False
        self._drag_started = False

        self._apply_flat_style()

        # -- Root layout --
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(0)

        # Col 0: Checkbox (fixed). A fluent CheckBox draws a real
        # checkmark and fills with the theme accent when checked (matching
        # the "Select all" box), so no custom indicator styling is needed.
        self._checkbox = CheckBox()
        self._checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._checkbox.setFixedWidth(24)
        self._checkbox.setChecked(plugin.enabled)
        self._checkbox.toggled.connect(self._on_toggled)
        root.addWidget(self._checkbox)
        root.addSpacing(8)

        # Col 1: Order (fixed)
        self._order_label = CaptionLabel(f"#{order}")
        self._order_label.setFixedWidth(30)
        self._apply_order_style()
        root.addWidget(self._order_label)
        root.addSpacing(8)

        # Col 2: Name + info (stretch)
        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(2)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        from cdumm.engine.import_handler import prettify_mod_name
        self._name_label = StrongBodyLabel(prettify_mod_name(plugin.name))
        name_row.addWidget(self._name_label)
        # Inline rename editor (hidden by default)
        self._name_edit = QLineEdit(plugin.name)
        self._name_edit.setVisible(False)
        self._name_edit.returnPressed.connect(self._finish_rename)
        self._name_edit.editingFinished.connect(self._finish_rename)
        name_row.addWidget(self._name_edit)

        # Config gear icon (visible only if INI exists)
        self._gear = IconWidget(FluentIcon.SETTING, self)
        self._gear.setFixedSize(18, 18)
        has_ini = plugin.ini_path and plugin.ini_path.exists()
        if has_ini:
            self._gear.setCursor(Qt.CursorShape.PointingHandCursor)
            self._gear.mousePressEvent = self._on_gear_clicked
        else:
            self._gear.setVisible(False)
        name_row.addWidget(self._gear)
        name_row.addStretch()
        info.addLayout(name_row)

        # Author line — show hook count if any, otherwise empty
        self._author_label = CaptionLabel(self._author_text())
        info.addWidget(self._author_label)
        root.addLayout(info, 1)
        root.addSpacing(12)

        # NEW badge (always reserves space, visible only when new)
        from cdumm.gui.components.mod_card import _NEW_COLORS, _pill_qss as _mc_pill_qss, _theme_key as _mc_theme_key
        self._new_badge = QLabel(tr("mod_card.new"))
        self._new_badge.setFixedHeight(26)
        self._new_badge.setFixedWidth(55)
        self._new_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._new_badge.setStyleSheet(_mc_pill_qss(_NEW_COLORS[_mc_theme_key()]))
        self._new_badge.setVisible(is_new)
        root.addWidget(self._new_badge)
        root.addSpacing(6)

        # Col 3: Status badge (the same width on every card)
        status_str = "enabled" if plugin.enabled else "disabled"
        self._status_badge = _AsiStatusBadge(status_str)
        self._status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self._status_badge)
        root.addSpacing(8)

        # Col 4: Version pill
        # Priority: .version sidecar → DB → NexusMods filename → vN.N.N in
        # filename → what the file says of itself → ?
        import re
        from cdumm.gui.fluent_window import _parse_nexus_filename
        # Use version from DB if provided
        if not version:
            version = "\u2014"
        # Check .version sidecar file (written during ASI install from drop path)
        if plugin.path:
            # not with_suffix(): a disabled plugin is Foo.asi.disabled
            ver_file = plugin.path.with_name(f"{plugin.name}.version")
            if ver_file.exists():
                try:
                    version = ver_file.read_text(encoding='utf-8').strip()
                except Exception:
                    pass
        # Fallback: parse from .asi filename
        if version == "\u2014" and plugin.path:
            fname = plugin.path.stem
            nid, nver = _parse_nexus_filename(fname)
            if nid and nver:
                version = nver
            else:
                m = re.search(r'[vV](\d+(?:\.\d+)*)', fname)
                if m:
                    version = m.group(1)
        # Authors forget to raise the number in the file, so what Nexus
        # says of an up-to-date plugin comes before it.
        self._version_from_file = False
        if version == "\u2014" and plugin.path:
            from cdumm.engine.version_detector import read_plugin_version
            own = read_plugin_version(plugin.path)
            if own:
                version = own
                self._version_from_file = True
        # Truncate long versions to fit the fixed pill
        if len(version) > 7:
            version = version[:6] + "\u2026"
        self._version_pill = QLabel(version)
        self._version_pill.setFixedHeight(26)
        self._version_pill.setFixedWidth(65)
        self._version_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._apply_version_style()
        root.addWidget(self._version_pill)

        # Dim disabled plugins on creation
        if not plugin.enabled:
            self._apply_disabled_dimming(True)

    # -- Public API --

    @property
    def mod_id(self) -> int:
        return hash(self._plugin.name) & 0x7FFFFFFF

    @property
    def plugin_name(self) -> str:
        return self._plugin.name

    @property
    def plugin(self) -> AsiPlugin:
        return self._plugin

    @property
    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        if selected:
            self._apply_selected_style()
        else:
            self._apply_flat_style()

    def set_checked(self, checked: bool) -> None:
        self._checkbox.blockSignals(True)
        self._checkbox.setChecked(checked)
        self._checkbox.blockSignals(False)

    def set_status(self, status: str) -> None:
        self._status_badge.set_status(status)
        self._apply_disabled_dimming(status == "disabled")

    def start_rename(self) -> None:
        """Switch to inline edit mode for the name."""
        # Seed with the RAW plugin name (the actual file stem), not
        # the prettified label, so the rename operates on real file
        # names.
        self._name_edit.setText(self._raw_name)
        self._name_label.setVisible(False)
        self._name_edit.setVisible(True)
        self._name_edit.setFocus()
        self._name_edit.selectAll()

    def _finish_rename(self) -> None:
        """Commit inline rename and switch back to label."""
        if not self._name_edit.isVisible():
            return
        new_name = self._name_edit.text().strip()
        # Emit the RAW plugin name as old_name. The page handler looks
        # the plugin up by its raw name; emitting the prettified label
        # text never matched, so renames silently failed to persist.
        old_name = self._raw_name
        self._name_edit.setVisible(False)
        self._name_label.setVisible(True)
        if new_name and new_name != old_name:
            self._raw_name = new_name
            self._name_label.setText(new_name)
            self.renamed.emit(old_name, new_name)

    # -- Hover --

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        if not self._selected:
            light_qss = f"CardWidget{{border: 1px solid {_CARD_COLORS['light']['border']}; background: {_CARD_COLORS['light']['hover']};}}"
            dark_qss = f"CardWidget{{border: 1px solid {_CARD_COLORS['dark']['border']}; background: {_CARD_COLORS['dark']['hover']};}}"
            setCustomStyleSheet(self, light_qss, dark_qss)

    def leaveEvent(self, event):  # noqa: N802
        super().leaveEvent(event)
        if self._selected:
            self._apply_selected_style()
        else:
            self._apply_flat_style()

    # -- Theme change --

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == event.Type.ApplicationPaletteChange:
            self._apply_flat_style()
            self._apply_order_style()
            self._status_badge._apply_style()
            if hasattr(self, '_version_pill'):
                self._apply_version_style()

    # -- Internal styles --

    def _apply_order_style(self) -> None:
        color = "#9CA3AF" if isDarkTheme() else "#6B7280"
        self._order_label.setStyleSheet(f"color: {color};")

    def _apply_flat_style(self) -> None:
        light_qss = f"CardWidget{{border: 1px solid {_CARD_COLORS['light']['border']};}}"
        dark_qss = f"CardWidget{{border: 1px solid {_CARD_COLORS['dark']['border']};}}"
        setCustomStyleSheet(self, light_qss, dark_qss)
        self._updateBackgroundColor()

    def _apply_selected_style(self) -> None:
        light_qss = "CardWidget{border: 2px solid #2878D0;}"
        dark_qss = "CardWidget{border: 2px solid #5CB8F0;}"
        setCustomStyleSheet(self, light_qss, dark_qss)
        self._updateBackgroundColor()

    def _normalBackgroundColor(self):
        if getattr(self, '_selected', False):
            return QColor("#1A2A3E") if isDarkTheme() else QColor("#D4E8FC")
        return super()._normalBackgroundColor()

    def _hoverBackgroundColor(self):
        if getattr(self, '_selected', False):
            return QColor("#1E3048") if isDarkTheme() else QColor("#C5DEFA")
        return super()._hoverBackgroundColor()

    def _apply_version_style(self) -> None:
        key = _theme_key()
        from cdumm.gui.components.mod_card import _VERSION_COLORS
        self._version_pill.setStyleSheet(_version_qss(_VERSION_COLORS[key]))

    def fill_missing_version(self, nexus_version: str) -> None:
        """Replace the em-dash placeholder with a Nexus-reported version.

        Same contract as :meth:`ModCard.fill_missing_version`. Only
        fires when the displayed text is the em-dash or what the file
        says of itself, so a version known from the install is never
        overwritten.
        """
        if not nexus_version:
            return
        truncated = nexus_version
        if len(truncated) > 7:
            truncated = truncated[:6] + "…"
        if hasattr(self, "_version_pill_orig_text"):
            if self._version_pill_orig_text == "—" or self._version_from_file:
                self._version_pill_orig_text = truncated
            return
        if self._version_pill.text() == "—" or self._version_from_file:
            self._version_pill.setText(truncated)

    def set_update_available(self, has_update: bool, nexus_url: str = "",
                              nexus_mod_id: int = 0,
                              latest_file_id: int = 0) -> None:
        """Color the version pill green (up to date) or red (update available).

        Mirrors the ModCard behaviour so PAZ + ASI cards look consistent
        when an update is available (red pill that says "Click To Update").
        """
        from cdumm.gui.components.mod_card import _theme_key as _tkey
        self._nexus_url = nexus_url
        self._nexus_mod_id = int(nexus_mod_id or 0)
        self._latest_file_id = int(latest_file_id or 0)
        self._has_update = bool(has_update)
        if has_update:
            c = (
                {"bg": "#FEE2E2", "text": "#DC2626", "border": "#FCA5A5"}
                if _tkey() == "light"
                else {"bg": "#3B1111", "text": "#FCA5A5", "border": "#7F1D1D"}
            )
            self._version_pill.setCursor(Qt.CursorShape.PointingHandCursor)
            if not hasattr(self, "_version_pill_orig_text"):
                self._version_pill_orig_text = self._version_pill.text()
            self._version_pill.setText(tr("mod_list.click_to_update"))
            self._version_pill.setToolTip(tr(
                "tooltip.update_available_with_version",
                version=self._version_pill_orig_text))
            self._version_pill.mousePressEvent = self._on_version_clicked
            # H1 fix: 65px pill clipped "Click To Update". Expand.
            self._version_pill.setFixedWidth(150)
        else:
            c = (
                {"bg": "#DCFCE7", "text": "#16A34A", "border": "#86EFAC"}
                if _tkey() == "light"
                else {"bg": "#0A2E14", "text": "#86EFAC", "border": "#166534"}
            )
            if hasattr(self, "_version_pill_orig_text"):
                self._version_pill.setText(self._version_pill_orig_text)
                del self._version_pill_orig_text
            self._version_pill.setToolTip(tr("tooltip.up_to_date"))
            # H2 fix: detach handler + restore arrow cursor when the
            # pill is no longer an update target.
            self._version_pill.setCursor(Qt.CursorShape.ArrowCursor)
            self._version_pill.mousePressEvent = lambda e: None
            self._version_pill.setFixedWidth(65)
        self._version_pill.setStyleSheet(_version_qss(c))

    def _author_text(self) -> str:
        hooks = self._plugin.hook_targets
        return tr("asi.hook_targets", count=len(hooks)) if hooks else ""

    def retranslate_ui(self) -> None:
        """Every text of the card in the current language."""
        self._status_badge.set_status(self._status_badge._status)
        self._author_label.setText(self._author_text())
        self._new_badge.setText(tr("mod_card.new"))
        self.retranslate_version()

    def retranslate_version(self) -> None:
        """Re-render the version pill in the current locale (H3 fix)."""
        has_update = getattr(self, "_has_update", None)
        if has_update is None:
            # No update check has run for this card. Repaint the
            # neutral grey pill instead of the green "up to date"
            # state for an unknown status.
            self._apply_version_style()
            return
        if has_update:
            self.set_update_available(
                True, getattr(self, "_nexus_url", "") or "",
                nexus_mod_id=getattr(self, "_nexus_mod_id", 0),
                latest_file_id=getattr(self, "_latest_file_id", 0))
        else:
            self.set_update_available(False)

    def _on_version_clicked(self, event):
        # Try the parent window's direct-update path first (premium
        # users skip the browser handover). Fall back to opening the
        # mod's Files tab when the window doesn't expose the helper
        # or when no nexus_mod_id/file_id were attached.
        url = getattr(self, "_nexus_url", "") or ""
        nexus_mod_id = getattr(self, "_nexus_mod_id", 0)
        file_id = getattr(self, "_latest_file_id", 0)
        win = self.window()
        if (nexus_mod_id and file_id
                and hasattr(win, "_handle_direct_update")):
            win._handle_direct_update(0, nexus_mod_id, file_id, url)
            return
        if url:
            import webbrowser
            webbrowser.open(url)

    def _apply_disabled_dimming(self, disabled: bool) -> None:
        """Dim the card when the plugin is disabled for visual distinction."""
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        if disabled:
            effect = QGraphicsOpacityEffect(self)
            effect.setOpacity(0.6)
            self.setGraphicsEffect(effect)
        else:
            self.setGraphicsEffect(None)

    # -- Signal handlers --

    def _on_toggled(self, checked: bool) -> None:
        self.toggled.emit(self._plugin.name, checked)

    def _on_gear_clicked(self, _event) -> None:
        self.config_clicked.emit(self._plugin.name)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.pos()
            self._drag_started = False
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not getattr(self, '_drag_started', False):
            self.card_clicked.emit(self._plugin.name, event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if not hasattr(self, '_drag_start_pos'):
            return
        distance = (event.pos() - self._drag_start_pos).manhattanLength()
        if distance < 20:
            return

        self._drag_started = True
        drag = QDrag(self)
        mime = QMimeData()

        # If this card is selected, drag ALL selected cards
        drag_ids = [self.mod_id]
        if self._selected:
            p = self.parent()
            while p:
                if hasattr(p, '_get_selected_asi_ids'):
                    sel = p._get_selected_asi_ids()
                    if sel and self.mod_id in sel:
                        drag_ids = sel
                    break
                p = p.parent()

        mime.setData("application/x-cdumm-mod-ids", ",".join(str(i) for i in drag_ids).encode())
        mime.setData("application/x-cdumm-mod-id", str(self.mod_id).encode())
        drag.setMimeData(mime)

        # Clear any entrance-animation opacity effect before rendering
        if self.graphicsEffect() is not None:
            self.setGraphicsEffect(None)

        # Render a pixmap of this card as drag preview
        from cdumm.gui.components.mod_card import _CARD_COLORS, _theme_key as _mc_theme_key
        pixmap = QPixmap(self.size())
        bg = QColor(_CARD_COLORS[_mc_theme_key()]["bg"])
        pixmap.fill(bg)
        self.render(pixmap)
        drag.setPixmap(pixmap)
        drag.setHotSpot(event.pos())

        drag.exec(Qt.DropAction.MoveAction)

    def contextMenuEvent(self, event):  # noqa: N802
        self.context_menu_requested.emit(self._plugin.name, event.globalPos())


# ======================================================================
# AsiSummaryBar
# ======================================================================

class _AsiSummaryBar(QWidget):
    """Horizontal bar showing ASI plugin statistics and loader status.

    Matches SummaryBar layout but with ASI-specific stats:
    Total | Enabled | Disabled | [Loader status] | [Refresh button]
    """

    refresh_clicked = Signal()

    # (tr_key, dot color)
    _STAT_DEFS = [
        ("stats.total", "#2878D0"),
        ("asi.status_enabled", "#22C55E"),
        ("asi.status_disabled", "#9CA3AF"),
        ("stats.outdated", "#DC2626"),
    ]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AsiSummaryBar")
        self.setFixedHeight(48)
        self._apply_bar_style()

        from PySide6.QtGui import QFont

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 0, 24, 0)
        root.setSpacing(20)

        # Stat items
        self._number_labels: list[StrongBodyLabel] = []
        self._caption_labels: list[CaptionLabel] = []
        for tr_key, dot_color in self._STAT_DEFS:
            item = QHBoxLayout()
            item.setSpacing(6)
            item.setContentsMargins(0, 0, 0, 0)

            dot = QLabel()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(
                f"background: {dot_color}; border-radius: 4px; border: none;"
            )
            item.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

            number = StrongBodyLabel("0")
            number.setFont(getFont(18, QFont.Weight.DemiBold))
            item.addWidget(number, 0, Qt.AlignmentFlag.AlignVCenter)
            self._number_labels.append(number)

            caption = CaptionLabel(tr(tr_key))
            item.addWidget(caption, 0, Qt.AlignmentFlag.AlignVCenter)
            self._caption_labels.append(caption)

            root.addLayout(item)

        # Loader status indicator
        self._loader_dot = QLabel()
        self._loader_dot.setFixedSize(8, 8)
        self._loader_dot.setStyleSheet(
            "background: #9CA3AF; border-radius: 4px; border: none;"
        )

        self._loader_label = CaptionLabel(tr("asi.loader_unknown"))

        loader_item = QHBoxLayout()
        loader_item.setSpacing(6)
        loader_item.setContentsMargins(0, 0, 0, 0)
        loader_item.addWidget(self._loader_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        loader_item.addWidget(self._loader_label, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(loader_item)

        root.addStretch(1)

        # Refresh button
        from PySide6.QtGui import QFont as _QFont
        self._refresh_btn = PushButton(FluentIcon.SYNC, tr("asi.refresh"))
        self._refresh_btn.setFixedHeight(34)
        _rbf = self._refresh_btn.font()
        _rbf.setPixelSize(13)
        _rbf.setWeight(_QFont.Weight.Bold)
        self._refresh_btn.setFont(_rbf)
        self._refresh_btn.clicked.connect(self.refresh_clicked)
        from cdumm.gui.accent import style_chip_button
        style_chip_button(self._refresh_btn, radius=17,
                          padding_css="padding: 0 16px; padding-bottom: 6px;")
        root.addWidget(self._refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def update_stats(self, total: int = 0, enabled: int = 0,
                     disabled: int = 0, outdated: int = 0) -> None:
        values = (total, enabled, disabled, outdated)
        for label, value in zip(self._number_labels, values):
            label.setText(str(value))

    def set_loader_status(self, installed: bool) -> None:
        self._loader_installed = installed
        if installed:
            self._loader_dot.setStyleSheet(
                "background: #22C55E; border-radius: 4px; border: none;"
            )
            self._loader_label.setText(tr("asi.loader_installed"))
        else:
            self._loader_dot.setStyleSheet(
                "background: #EF4444; border-radius: 4px; border: none;"
            )
            self._loader_label.setText(tr("asi.loader_missing"))

    def retranslate_ui(self) -> None:
        """Update text with current translations."""
        for caption, (tr_key, _) in zip(self._caption_labels, self._STAT_DEFS):
            caption.setText(tr(tr_key))
        self._refresh_btn.setText(tr("asi.refresh"))
        if hasattr(self, '_loader_installed'):
            self.set_loader_status(self._loader_installed)

    def _apply_bar_style(self) -> None:
        dark = isDarkTheme()
        self._bar_bg = "#14171E" if dark else "#FAFBFC"
        self._bar_border = "#2D3340" if dark else "#E5E7EB"
        self.setAutoFillBackground(False)
        self.update()

    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QColor, QPainter, QPen
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._bar_bg if hasattr(self, '_bar_bg') else "#FAFBFC"))
        border_color = self._bar_border if hasattr(self, '_bar_border') else "#E5E7EB"
        painter.setPen(QPen(QColor(border_color), 1))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == event.Type.ApplicationPaletteChange:
            self._apply_bar_style()


# ======================================================================
# AsiPluginsPage
# ======================================================================

class AsiPluginsPage(QWidget):
    """ASI Plugins page — card list with summary bar, search, multi-select.

    Matches ModsPage treatment: the page does NOT inherit ScrollArea; it
    contains one internally so that the summary bar stays pinned at top.
    """

    #: each file or folder chosen with "Add mod"; the window treats it as a
    #: drop
    file_dropped = Signal(Path)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AsiPluginsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        # Engine references
        self._asi_manager: AsiManager | None = None
        self._game_dir: Path | None = None
        self._db = None

        # Card tracking
        self._cards: list[AsiCard] = []
        self._initial_load_done = False
        self._plugins: list[AsiPlugin] = []
        self._last_clicked_index: int | None = None
        self._id_to_name: dict[int, str] = {}
        self._folder_groups: dict[int | None, 'FolderGroup'] = {}

        self._build_ui()

        # Ctrl+A shortcut
        QShortcut(QKeySequence.StandardKey.SelectAll, self, self._on_ctrl_a)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)

        # ASI plugins are a Windows-only mod format (winmm.dll proxy
        # against CrimsonDesert.exe). Render a placeholder card
        # explaining the gap rather than the normal scan + card
        # list on platforms where ASI doesn't apply. Hiding the tab
        # entirely confused users with downloaded ASI mods (PR #64
        # review #3) — keep it visible with a clear "not supported"
        # message instead.
        #
        # macOS: no Windows exe in the native .app build, so ASI
        # has nowhere to inject.
        #
        # Linux: the game runs under Proton/Wine where ASI *would*
        # work in principle, but the loader needs Wine DLL-override
        # plumbing on Steam's launch options to bind winmm.dll. The
        # Linux-native CDUMM build deliberately stays out of the
        # Wine prefix — point users at the upstream LINUX.md if they
        # really need ASI and tell them to use the Wine build of
        # CDUMM for that case.
        if IS_MACOS:
            self._build_unsupported_placeholder_view(
                main,
                title=tr("asi.macos_unavailable_title"),
                body=tr("asi.macos_unavailable_body"),
                reassure=tr("asi.macos_unavailable_reassure"),
                link_label=tr("asi.macos_unavailable_link"),
                link_url=(
                    "https://github.com/faisalkindi/CrimsonDesert-"
                    "UltimateModsManager/blob/master/MACOS.md"))
            return
        if IS_LINUX:
            self._build_unsupported_placeholder_view(
                main,
                title="ASI plugins are not supported on Linux",
                body=(
                    "ASI mods inject a Windows DLL (winmm.dll proxy) "
                    "into CrimsonDesert.exe to run code in the game "
                    "process. The Linux-native CDUMM build runs the "
                    "manager outside the Proton/Wine prefix, so it "
                    "can't safely wire up the WINEDLLOVERRIDES that "
                    "the loader needs on Steam's launch options."),
                reassure=(
                    "Texture, XML, JSON, PAZ overlay, and ReShade "
                    "mods all work normally — only ASI / .addon64 "
                    "plugins are skipped on Linux. If you need ASI "
                    "support, run the Windows build of CDUMM under "
                    "Wine instead (see LINUX.md)."),
                link_label="Read more (LINUX.md)",
                link_url=(
                    "https://github.com/faisalkindi/CrimsonDesert-"
                    "UltimateModsManager/blob/master/LINUX.md"))
            return

        # Summary bar (pinned top)
        self._summary_bar = _AsiSummaryBar(self)
        self._summary_bar.refresh_clicked.connect(self.refresh)
        main.addWidget(self._summary_bar)

        # Body
        body = QVBoxLayout()
        body.setContentsMargins(16, 12, 16, 12)
        body.setSpacing(10)

        # Section header row: title + search
        header_row = QHBoxLayout()
        header_row.setSpacing(12)
        self._section_title = SubtitleLabel(tr("asi.title"))
        header_row.addWidget(self._section_title)
        header_row.addStretch()

        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText(tr("asi.search_placeholder"))
        self._search_edit.setFixedWidth(220)
        self._search_edit.textChanged.connect(self._on_search)
        header_row.addWidget(self._search_edit)
        body.addLayout(header_row)

        # Select-all row + Add mod + New Folder button
        select_row = QHBoxLayout()
        select_row.addSpacing(14)       # a margin would not turn over in Arabic
        self._select_all_cb = CheckBox(tr("asi.select_all"))
        self._select_all_cb.setTristate(False)
        self._select_all_cb.clicked.connect(self._on_select_all)
        select_row.addWidget(self._select_all_cb)
        select_row.addStretch()

        from PySide6.QtGui import QFont as _QFont
        self._row_add_btn = PushButton(FluentIcon.ADD, tr("mod_list.add_mod"))
        self._new_folder_btn = PushButton(
            FluentIcon.FOLDER_ADD, tr("asi.new_folder"))
        self._new_folder_btn.setFixedHeight(32)
        _nbf = self._new_folder_btn.font()
        _nbf.setPixelSize(13)
        _nbf.setWeight(_QFont.Weight.Bold)
        self._new_folder_btn.setFont(_nbf)
        self._new_folder_btn.clicked.connect(self._on_new_folder)
        from cdumm.gui.accent import style_chip_button
        self._row_add_btn.setFixedHeight(32)
        self._row_add_btn.setFont(_nbf)
        # without a game folder there is nowhere to put a plugin
        self._row_add_btn.setVisible(False)
        AddMod(self._row_add_btn, self.file_dropped.emit)
        # On a line of its own where the page is narrow
        buttons = QHBoxLayout()
        buttons.addStretch()
        for btn in (self._row_add_btn, self._new_folder_btn):
            style_chip_button(
                btn, radius=16,
                padding_css="padding: 0 14px; padding-bottom: 6px;")
            buttons.addWidget(btn)
        body.addWidget(ButtonRow(select_row, buttons))

        # Scrollable card list
        self._scroll = SmoothScrollArea(self)
        self._scroll.setScrollAnimation(
            Qt.Orientation.Vertical, 400, QEasingCurve.Type.OutQuint
        )
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(SmoothScrollArea.Shape.NoFrame)

        self._scroll_content = QWidget()
        self._scroll_layout = QVBoxLayout(self._scroll_content)
        self._scroll_layout.setContentsMargins(0, 0, 0, 0)
        self._scroll_layout.setSpacing(4)

        # Empty state label
        self._empty_label = BodyLabel(
            tr("asi.no_plugins", button=tr("mod_list.add_mod"))
        )
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._add_mod_btn = PrimaryPushButton(
            FluentIcon.ADD, tr("mod_list.add_mod"))
        self._add_mod_btn.setFixedHeight(40)
        self._add_mod_btn.setFont(_nbf)
        from cdumm.gui.accent import style_primary_button
        style_primary_button(self._add_mod_btn)
        AddMod(self._add_mod_btn, self.file_dropped.emit)
        self._empty_box = QWidget(self._scroll_content)
        empty = QVBoxLayout(self._empty_box)
        empty.setContentsMargins(0, 24, 0, 0)
        empty.setSpacing(16)
        empty.addWidget(self._empty_label)
        empty.addWidget(self._add_mod_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self._empty_box.hide()
        self._scroll_layout.addWidget(self._empty_box)

        self._scroll_layout.addStretch()

        self._scroll.setWidget(self._scroll_content)
        self._scroll.enableTransparentBackground()  # MUST be after setWidget
        body.addWidget(self._scroll, 1)

        main.addLayout(body, 1)

    # ------------------------------------------------------------------
    # Unsupported-platform placeholder (macOS / Linux)
    # ------------------------------------------------------------------

    def _build_unsupported_placeholder_view(
            self,
            main: QVBoxLayout,
            title: str,
            body: str,
            reassure: str,
            link_label: str,
            link_url: str,
    ) -> None:
        """Render a Windows-only-feature explanation in place of the
        normal ASI card list.

        Mirrors the structure of ``ReshadePage._build_not_installed_view``
        for visual consistency: a single CardWidget with a strong-weight
        title, word-wrapped body paragraph, and a primary action button
        that opens platform-specific docs in the user's browser. Avoids
        instantiating any of the engine-side ASI machinery
        (``_summary_bar``, ``_asi_manager``, scan timers) so the page
        is cheap and never tries to scan a non-existent ``bin64/``.

        Strings are passed in by the caller because the macOS path
        uses translated keys (``asi.macos_unavailable_*``) and the
        Linux path uses literal English copy until the i18n catalogues
        get a ``linux_unavailable_*`` set — keeping the parameterised
        form means adding translations later is one edit to the
        caller, not a refactor here.
        """
        import webbrowser

        outer = QVBoxLayout()
        outer.setContentsMargins(32, 32, 32, 32)
        outer.setSpacing(12)
        outer.addStretch()

        card = CardWidget(self)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(32, 24, 32, 24)
        card_lay.setSpacing(12)

        title_lbl = StrongBodyLabel(title, card)
        tf = title_lbl.font()
        tf.setPixelSize(18)
        title_lbl.setFont(tf)
        card_lay.addWidget(title_lbl)
        card_lay.addSpacing(4)

        body_lbl = BodyLabel(body, card)
        body_lbl.setWordWrap(True)
        card_lay.addWidget(body_lbl)

        reassure_lbl = BodyLabel(reassure, card)
        reassure_lbl.setWordWrap(True)
        card_lay.addWidget(reassure_lbl)

        card_lay.addSpacing(8)
        link_btn = PrimaryPushButton(FluentIcon.LINK, link_label, card)
        link_btn.clicked.connect(lambda: webbrowser.open(link_url))
        btn_row = QHBoxLayout()
        btn_row.addWidget(link_btn)
        btn_row.addStretch()
        card_lay.addLayout(btn_row)

        outer.addWidget(card)
        outer.addStretch()
        main.addLayout(outer, 1)

    # ------------------------------------------------------------------
    # Engine wiring
    # ------------------------------------------------------------------

    def set_managers(self, game_dir: Path | None = None, db=None, **kwargs) -> None:
        """Receive engine references from CdummWindow.

        On macOS / Linux the page renders a "Windows-only" placeholder
        and never touches the engine (no ``_scroll_layout``, no
        ``_summary_bar``, no ``_asi_manager``), so we early-return
        without wiring AsiManager or kicking off a refresh. Without
        this guard fluent_window's unconditional ``set_managers``
        call during startup crashes the GUI before the main window
        appears.
        """
        if IS_MACOS or IS_LINUX:
            return
        self._game_dir = game_dir
        if db is not None:
            self._db = db
        if game_dir:
            self._asi_manager = AsiManager(game_dir / "bin64")
        self.refresh()

    # ------------------------------------------------------------------
    # ASI state sync (DB)
    # ------------------------------------------------------------------

    def _get_plugin_state(self, name: str) -> dict | None:
        if not self._db:
            return None
        try:
            row = self._db.connection.execute(
                "SELECT name, group_id, priority, install_date, version FROM asi_plugin_state WHERE name = ?",
                (name,)).fetchone()
            if row:
                return {"name": row[0], "group_id": row[1], "priority": row[2], "install_date": row[3], "version": row[4] or ""}
        except Exception:
            pass
        return None

    def _ensure_plugin_state(self, name: str) -> None:
        if not self._db:
            return
        try:
            self._db.connection.execute(
                "INSERT OR IGNORE INTO asi_plugin_state (name) VALUES (?)", (name,))
            self._db.connection.commit()
        except Exception:
            pass

    def _cleanup_stale_state(self, current_names: set[str]) -> None:
        if not self._db:
            return
        try:
            rows = self._db.connection.execute("SELECT name FROM asi_plugin_state").fetchall()
            for (name,) in rows:
                if name not in current_names:
                    self._db.connection.execute(
                        "DELETE FROM asi_plugin_state WHERE name = ?", (name,))
            self._db.connection.commit()
        except Exception:
            pass

    def _get_selected_asi_ids(self) -> list[int]:
        return [c.mod_id for c in self._cards if c.is_selected]

    # ------------------------------------------------------------------
    # Folder group management
    # ------------------------------------------------------------------

    def _load_folder_groups(self) -> list[dict]:
        """Load folder groups from the database."""
        if not self._db:
            return []
        try:
            cursor = self._db.connection.execute(
                "SELECT id, name, sort_order FROM asi_groups ORDER BY sort_order"
            )
            return [{"id": row[0], "name": row[1], "sort_order": row[2]} for row in cursor.fetchall()]
        except Exception:
            return []

    def _on_new_folder(self) -> None:
        """Create a new folder group via dialog."""
        if not self._db:
            return

        from qfluentwidgets import MessageBoxBase, SubtitleLabel, LineEdit

        class NewFolderBox(MessageBoxBase):
            def __init__(self_box, parent):
                super().__init__(parent)
                self_box.titleLabel = SubtitleLabel(tr("asi.new_folder"))
                self_box.input = LineEdit()
                self_box.input.setPlaceholderText(tr("asi.folder_name_placeholder"))
                self_box.viewLayout.addWidget(self_box.titleLabel)
                self_box.viewLayout.addWidget(self_box.input)

        box = NewFolderBox(self.window())
        if box.exec():
            name = box.input.text().strip()
            if not name:
                return
            cursor = self._db.connection.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM asi_groups"
            )
            next_order = cursor.fetchone()[0]
            self._db.connection.execute(
                "INSERT INTO asi_groups (name, sort_order) VALUES (?, ?)",
                (name, next_order),
            )
            self._db.connection.commit()
            self.refresh()

    def _on_group_header_menu(self, group_name: str, global_pos) -> None:
        """Show context menu for a folder group header."""
        if group_name == tr("asi.ungrouped"):
            return

        group_id = None
        for gid, fg in self._folder_groups.items():
            if fg.group_name == group_name and gid is not None:
                group_id = gid
                break
        if group_id is None:
            return

        menu = RoundMenu(parent=self)
        menu.addAction(Action(FluentIcon.EDIT, tr("asi.rename_folder"), triggered=lambda: self._rename_folder(group_id, group_name)))
        menu.addSeparator()
        menu.addAction(Action(FluentIcon.DELETE, tr("asi.delete_folder"), triggered=lambda: self._delete_folder(group_id)))
        menu.exec(global_pos)

    def _rename_folder(self, group_id: int, current_name: str) -> None:
        """Rename a folder group."""
        if not self._db:
            return

        from qfluentwidgets import MessageBoxBase, SubtitleLabel, LineEdit

        class RenameFolderBox(MessageBoxBase):
            def __init__(self_box, name, parent):
                super().__init__(parent)
                self_box.titleLabel = SubtitleLabel(tr("asi.rename_folder"))
                self_box.input = LineEdit()
                self_box.input.setText(name)
                self_box.input.selectAll()
                self_box.viewLayout.addWidget(self_box.titleLabel)
                self_box.viewLayout.addWidget(self_box.input)

        box = RenameFolderBox(current_name, self.window())
        if box.exec():
            new_name = box.input.text().strip()
            if new_name and new_name != current_name:
                self._db.connection.execute(
                    "UPDATE asi_groups SET name = ? WHERE id = ?",
                    (new_name, group_id),
                )
                self._db.connection.commit()
                self.refresh()

    def _delete_folder(self, group_id: int) -> None:
        """Delete a folder group and move its ASI plugins back to Ungrouped."""
        if not self._db:
            return

        from qfluentwidgets import MessageBox

        box = MessageBox(
            tr("asi.delete_folder"),
            tr("asi.delete_folder_confirm"),
            self.window(),
        )
        if box.exec():
            self._db.connection.execute(
                "UPDATE asi_plugin_state SET group_id = NULL WHERE group_id = ?",
                (group_id,),
            )
            self._db.connection.execute(
                "DELETE FROM asi_groups WHERE id = ?",
                (group_id,),
            )
            self._db.connection.commit()
            self.refresh()

    def _on_folder_reorder(self, dragged_id: int, target_id: int) -> None:
        """Reorder folders: place dragged folder before the target folder."""
        if not self._db:
            return
        groups = self._load_folder_groups()
        ids = [g["id"] for g in groups]
        if dragged_id not in ids or target_id not in ids:
            return
        ids.remove(dragged_id)
        target_pos = ids.index(target_id)
        ids.insert(target_pos, dragged_id)
        for order, gid in enumerate(ids):
            self._db.connection.execute(
                "UPDATE asi_groups SET sort_order = ? WHERE id = ?",
                (order, gid),
            )
        self._db.connection.commit()
        self.refresh()

    def _on_asi_moved_to_group(self, mod_id: int, group_id) -> None:
        """Persist group change when an ASI card is dragged to a different group."""
        name = self._id_to_name.get(mod_id)
        if not name or not self._db:
            return
        try:
            self._db.connection.execute(
                "UPDATE asi_plugin_state SET group_id = ? WHERE name = ?",
                (group_id, name),
            )
            self._db.connection.commit()
        except Exception:
            pass

    def _on_order_changed(self, mod_ids: list[int]) -> None:
        """Persist the new plugin order after a drag-reorder."""
        if not self._db:
            return
        from cdumm.gui.components.mod_card import FolderGroup, _is_draggable_card
        global_order: list[int] = []
        for i in range(self._scroll_layout.count()):
            item = self._scroll_layout.itemAt(i)
            widget = item.widget() if item else None
            if isinstance(widget, FolderGroup):
                for j in range(widget._content_layout.count()):
                    card_item = widget._content_layout.itemAt(j)
                    card = card_item.widget() if card_item else None
                    if _is_draggable_card(card):
                        global_order.append(card.mod_id)

        for priority, mid in enumerate(global_order):
            name = self._id_to_name.get(mid)
            if name:
                try:
                    self._db.connection.execute(
                        "UPDATE asi_plugin_state SET priority = ? WHERE name = ?",
                        (priority, name),
                    )
                except Exception:
                    pass
        try:
            self._db.connection.commit()
        except Exception:
            pass

        # Update order labels
        for i, mid in enumerate(global_order, start=1):
            for card in self._cards:
                if card.mod_id == mid:
                    card._order_label.setText(f"#{i}")
                    break

    def _move_asi_to_group(self, name: str, group_id: int | None) -> None:
        """Move an ASI plugin to a different folder group."""
        if not self._db:
            return
        self._db.connection.execute(
            "UPDATE asi_plugin_state SET group_id = ? WHERE name = ?",
            (group_id, name),
        )
        self._db.connection.commit()
        self.refresh()

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Rescan ASI plugins and rebuild the card list with folder groups.

        No-op on macOS / Linux where ``_build_ui`` rendered the
        platform-not-supported placeholder instead of the normal
        scroll/card UI — none of the widgets refresh() touches
        (``_scroll_layout``, ``_summary_bar`` etc.) exist on the
        placeholder page. ``fluent_window`` calls refresh()
        unconditionally during startup; without this guard the
        AttributeError crashes the whole window (seen on Linux: GUI
        booted, found Crimson Desert, then died on the asi_plugins_page
        refresh inside _init_navigation).
        """
        if IS_MACOS or IS_LINUX:
            return
        from cdumm.gui.components.mod_card import FolderGroup

        # Clear existing cards
        for card in self._cards:
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self._plugins.clear()
        self._id_to_name.clear()

        # Clear old folder groups
        for group in self._folder_groups.values():
            group.setParent(None)
            group.deleteLater()
        self._folder_groups.clear()

        # Remove all widgets from scroll layout except empty_label and stretch
        while self._scroll_layout.count() > 2:
            item = self._scroll_layout.takeAt(0)

        if not self._asi_manager:
            self._summary_bar.set_loader_status(False)
            self._summary_bar.update_stats(0, 0, 0)
            self._show_empty()
            return

        # Install/update bundled loader
        self._install_bundled_loader()

        # Loader status
        has_loader = self._asi_manager.has_loader()
        self._summary_bar.set_loader_status(has_loader)

        # Scan plugins
        self._plugins = self._asi_manager.scan()

        if not self._plugins:
            self._show_empty()
            self._summary_bar.update_stats(0, 0, 0)
            return

        self._empty_box.hide()
        self._row_add_btn.setVisible(True)

        # Ensure DB state for all plugins, cleanup stale entries
        current_names = {p.name for p in self._plugins}
        for p in self._plugins:
            self._ensure_plugin_state(p.name)
        self._cleanup_stale_state(current_names)

        # Load folder groups from DB
        groups_from_db = self._load_folder_groups()

        # Create FolderGroup widgets: user groups first, then Ungrouped
        for g in groups_from_db:
            fg = FolderGroup(g["name"], group_id=g["id"], parent=self._scroll_content)
            fg.order_changed.connect(self._on_order_changed)
            fg.mod_moved_to_group.connect(self._on_asi_moved_to_group)
            fg.header_context_menu.connect(self._on_group_header_menu)
            fg.folder_dropped.connect(self._on_folder_reorder)
            self._folder_groups[g["id"]] = fg
            self._scroll_layout.insertWidget(self._scroll_layout.count() - 1, fg)

        # Always create "Ungrouped" group (group_id=None)
        ungrouped = FolderGroup(tr("asi.ungrouped"), group_id=None, parent=self._scroll_content)
        ungrouped.order_changed.connect(self._on_order_changed)
        ungrouped.mod_moved_to_group.connect(self._on_asi_moved_to_group)
        self._folder_groups[None] = ungrouped
        self._scroll_layout.insertWidget(self._scroll_layout.count() - 1, ungrouped)

        # Sort plugins by priority from DB
        def _plugin_priority(p):
            state = self._get_plugin_state(p.name)
            return state["priority"] if state else 0
        sorted_plugins = sorted(self._plugins, key=_plugin_priority)

        # Track counts per group
        group_counts: dict[int | None, int] = {gid: 0 for gid in self._folder_groups}
        from datetime import datetime, timedelta
        _now = datetime.now()

        for order, plugin in enumerate(sorted_plugins, start=1):
            # Check if recently installed (< 2 hours)
            is_new = False
            state = self._get_plugin_state(plugin.name)
            if state and state.get("install_date"):
                try:
                    install_dt = datetime.strptime(state["install_date"], "%Y-%m-%d %H:%M:%S")
                    is_new = (_now - install_dt) < timedelta(hours=2)
                except ValueError:
                    pass

            db_version = state.get("version", "") if state else ""
            card = AsiCard(plugin, order, is_new=is_new, version=db_version, parent=self._scroll_content)
            card.toggled.connect(self._on_card_toggled)
            card.config_clicked.connect(self._on_config_clicked)
            card.context_menu_requested.connect(self._show_context_menu)
            card.renamed.connect(self._on_asi_renamed)
            card.card_clicked.connect(self._on_card_clicked)
            self._cards.append(card)

            # Build id-to-name mapping
            self._id_to_name[card.mod_id] = plugin.name

            # Place card in the correct folder group
            gid = state["group_id"] if state else None
            if gid not in self._folder_groups:
                gid = None  # fallback to Ungrouped
            self._folder_groups[gid].add_mod_card(card)
            group_counts[gid] = group_counts.get(gid, 0) + 1

        # Update counts
        for gid, fg in self._folder_groups.items():
            fg.set_count(group_counts.get(gid, 0))

        self._update_stats()
        # Sync select-all to match actual card state
        all_checked = bool(self._cards) and all(c._checkbox.isChecked() for c in self._cards)
        self._select_all_cb.blockSignals(True)
        self._select_all_cb.setChecked(bool(all_checked))
        self._select_all_cb.blockSignals(False)

        # Staggered entrance animation only on first load
        if not self._initial_load_done and self._cards:
            from cdumm.gui.components.card_animations import staggered_fade_in
            self._entrance_anim = staggered_fade_in(self._cards)
            self._initial_load_done = True

        # Re-apply any cached NexusMods update colors after the rebuild.
        # Without this, every refresh() wipes green/red pills back to grey.
        cached = getattr(self, "_nexus_updates", None)
        if cached:
            self.set_nexus_updates(cached)

    def set_nexus_updates(self, updates: dict) -> None:
        """Apply NexusMods update status to version pills on ASI cards.

        Args:
            updates: {local_key: ModUpdateStatus}, where a plugin's key
                is ``asi_update_key(plugin_name)``. Each card reads its
                own plugin's entry, not its Nexus page's, so a PAZ mod
                or another plugin from the same page can't paint it.

        No-op on macOS / Linux — the placeholder page has no version
        pills to update and ``_db`` is never wired up by
        ``set_managers``.
        """
        if IS_MACOS or IS_LINUX:
            return
        from cdumm.engine.nexus_api import asi_update_key
        self._nexus_updates = updates
        if not self._db:
            return
        # Build {plugin_name: nexus_mod_id} lookup from asi_plugin_state
        nexus_map: dict[str, int] = {}
        try:
            cursor = self._db.connection.execute(
                "SELECT name, nexus_mod_id FROM asi_plugin_state "
                "WHERE nexus_mod_id IS NOT NULL")
            nexus_map = {row[0]: row[1] for row in cursor.fetchall()}
        except Exception as e:
            logger.warning("set_nexus_updates: asi lookup failed: %s", e)
            return
        logger.info("ASI set_nexus_updates: %d updates, %d plugins with nexus_id, %d cards",
                     len(updates), len(nexus_map), len(self._cards))
        # Stash the plugin_name → nexus_id map so _update_stats can
        # count outdated plugins for the summary bar.
        self._nexus_id_map = nexus_map
        # Three-state logic mirrors the PAZ mods page (see
        # mods_page.set_nexus_updates for the full rationale): an
        # entry with has_update=False means 'confirmed current' and
        # must paint NO pill, not the red 'Click To Update' pill.
        for card in self._cards:
            plugin_name = card.plugin_name
            nexus_id = nexus_map.get(plugin_name)
            key = asi_update_key(plugin_name)
            if nexus_id and key in updates:
                u = updates[key]
                if getattr(u, "has_update", False):
                    card.set_update_available(
                        True, u.mod_url,
                        nexus_mod_id=nexus_id,
                        latest_file_id=getattr(u, "latest_file_id", 0))
                else:
                    # Confirmed current — fill in a missing version
                    # label from the Nexus-reported one before clearing
                    # the red pill. No-op when the local version is
                    # already populated.
                    card.fill_missing_version(getattr(u, "latest_version", ""))
                    card.set_update_available(False)
            # No entry in `updates` means the plugin was NOT checked
            # this cycle. Leave the pill grey (unknown) instead of
            # painting the green "up to date" state.
        # Refresh the summary bar's Outdated count.
        self._update_stats()

    def _translate_empty(self) -> None:
        add = tr("mod_list.add_mod")
        self._add_mod_btn.setText(add)
        self._add_mod_btn.setVisible(self._asi_manager is not None)
        self._row_add_btn.setText(add)
        self._row_add_btn.setVisible(self._asi_manager is not None)
        self._empty_label.setText(
            tr("asi.no_plugins", button=add) if self._asi_manager
            else tr("asi.game_dir_not_set"))

    def _show_empty(self) -> None:
        """What to do on a page without plugins."""
        self._translate_empty()
        # Clearing the list takes it out of the layout.
        if self._scroll_layout.indexOf(self._empty_box) < 0:
            self._scroll_layout.insertWidget(0, self._empty_box)
        self._empty_box.show()

    def retranslate_ui(self) -> None:
        """Update text with current translations."""
        if IS_MACOS or IS_LINUX:
            return                      # only the placeholder is there
        self._section_title.setText(tr("asi.title"))
        self._search_edit.setPlaceholderText(tr("asi.search_placeholder"))
        self._select_all_cb.setText(tr("asi.select_all"))
        self._new_folder_btn.setText(tr("asi.new_folder"))
        self._summary_bar.retranslate_ui()
        self._translate_empty()
        if None in self._folder_groups:
            self._folder_groups[None].set_group_name(tr("asi.ungrouped"))
        for card in self._cards:
            card.retranslate_ui()

    # ------------------------------------------------------------------
    # Stats
    # ------------------------------------------------------------------

    def _update_stats(self) -> None:
        total = len(self._cards)
        enabled = sum(1 for c in self._cards if c._checkbox.isChecked())
        disabled = total - enabled
        # Count plugins with a NexusMods update available. ASI cards key
        # by plugin_name (not mod_id), so we look up via _nexus_id_map
        # which is populated by set_nexus_updates as {plugin_name: nexus_id}.
        # Must respect has_update — confirmed-current entries
        # (has_update=False) are still in the dict so fill_missing_version
        # has a Nexus version to paint, but they aren't actionable updates.
        outdated = 0
        nexus_updates = getattr(self, "_nexus_updates", None) or {}
        if nexus_updates:
            from cdumm.engine.nexus_api import asi_update_key
            nexus_map = getattr(self, "_nexus_id_map", {}) or {}
            for c in self._cards:
                plugin_name = getattr(c, "plugin_name", "")
                nid = nexus_map.get(plugin_name)
                key = asi_update_key(plugin_name)
                if nid and key in nexus_updates and getattr(
                        nexus_updates[key], "has_update", False):
                    outdated += 1
        self._summary_bar.update_stats(total, enabled, disabled,
                                       outdated=outdated)

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def _on_search(self, text: str) -> None:
        needle = text.strip().lower()
        for card in self._cards:
            if not needle:
                card.setVisible(True)
            else:
                card.setVisible(needle in card._name_label.text().lower())

    # ------------------------------------------------------------------
    # Select all
    # ------------------------------------------------------------------

    def _on_select_all(self) -> None:
        checked = self._select_all_cb.isChecked()
        for card in self._cards:
            if card.isVisible():
                card.set_checked(checked)
                self._toggle_plugin(card.plugin, checked)
                card.set_status("enabled" if checked else "disabled")
        self._update_stats()

    def _sync_select_all(self) -> None:
        """Update select-all checkbox to match current card states. Two states only."""
        visible = [c for c in self._cards if c.isVisible()]
        all_checked = bool(visible) and all(c._checkbox.isChecked() for c in visible)
        self._select_all_cb.blockSignals(True)
        self._select_all_cb.setChecked(bool(all_checked))
        self._select_all_cb.blockSignals(False)

    # ------------------------------------------------------------------
    # Card toggle (enable/disable plugin)
    # ------------------------------------------------------------------

    def _on_card_toggled(self, plugin_name: str, enabled: bool) -> None:
        plugin = self._find_plugin(plugin_name)
        if plugin:
            self._toggle_plugin(plugin, enabled)
            for card in self._cards:
                if card.plugin_name == plugin_name:
                    card.set_status("enabled" if enabled else "disabled")
                    break
        self._update_stats()

    def _toggle_plugin(self, plugin: AsiPlugin, enable: bool) -> None:
        if not self._asi_manager:
            return
        try:
            if enable:
                self._asi_manager.enable(plugin)
            else:
                self._asi_manager.disable(plugin)
        except Exception as e:
            from qfluentwidgets import InfoBar, InfoBarPosition
            InfoBar.error(
                title=tr("main.error"),
                content=str(e),
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self,
            )

    # ------------------------------------------------------------------
    # Config (open INI)
    # ------------------------------------------------------------------

    def _on_config_clicked(self, plugin_name: str) -> None:
        plugin = self._find_plugin(plugin_name)
        if plugin and self._asi_manager:
            self._asi_manager.open_config(plugin)

    # ------------------------------------------------------------------
    # Ctrl+Click / Shift+Click selection
    # ------------------------------------------------------------------

    def _on_card_clicked(self, plugin_name: str, event) -> None:
        visible = [c for c in self._cards if c.isVisible()]
        if not visible:
            return

        clicked_idx = None
        for i, card in enumerate(visible):
            if card.plugin_name == plugin_name:
                clicked_idx = i
                break
        if clicked_idx is None:
            return

        mods = event.modifiers()

        if mods & Qt.KeyboardModifier.ShiftModifier and self._last_clicked_index is not None:
            start = min(self._last_clicked_index, clicked_idx)
            end = max(self._last_clicked_index, clicked_idx)
            for i, c in enumerate(visible):
                c.set_selected(start <= i <= end)
        elif mods & Qt.KeyboardModifier.ControlModifier:
            visible[clicked_idx].set_selected(not visible[clicked_idx].is_selected)
        else:
            for c in visible:
                c.set_selected(False)
            visible[clicked_idx].set_selected(True)

        self._last_clicked_index = clicked_idx

    def _on_ctrl_a(self) -> None:
        visible = [c for c in self._cards if c.isVisible()]
        all_selected = all(c.is_selected for c in visible)
        for c in visible:
            c.set_selected(not all_selected)

    def _deselect_all_cards(self) -> None:
        for card in self._cards:
            card.set_selected(False)

    def _get_selected_names(self) -> list[str]:
        return [c.plugin_name for c in self._cards if c.is_selected]

    # ------------------------------------------------------------------
    # Context menu (right-click)
    # ------------------------------------------------------------------

    def _show_context_menu(self, plugin_name: str, global_pos) -> None:
        if not self._asi_manager:
            return

        # Explorer behavior: if right-clicked card not selected, select only it
        selected_names = self._get_selected_names()
        if plugin_name not in selected_names:
            self._deselect_all_cards()
            for c in self._cards:
                if c.plugin_name == plugin_name:
                    c.set_selected(True)
                    break
            selected_names = [plugin_name]

        multi = len(selected_names) > 1
        plugin = self._find_plugin(plugin_name)
        if not plugin:
            return

        menu = RoundMenu(parent=self)

        if multi:
            menu.addAction(Action(
                FluentIcon.ACCEPT, tr("asi.enable_plugins", count=len(selected_names)),
                triggered=lambda: self._ctx_batch_toggle(selected_names, True),
            ))
            menu.addAction(Action(
                FluentIcon.REMOVE, tr("asi.disable_plugins", count=len(selected_names)),
                triggered=lambda: self._ctx_batch_toggle(selected_names, False),
            ))
            menu.addSeparator()
            menu.addAction(Action(
                FluentIcon.DELETE,
                tr("asi.uninstall_n_plugins", count=len(selected_names)),
                triggered=lambda: self._ctx_batch_uninstall(selected_names),
            ))
        else:
            # Single select
            if plugin.enabled:
                menu.addAction(Action(
                    FluentIcon.REMOVE, tr("asi.disable"),
                    triggered=lambda: self._ctx_toggle(plugin_name, False),
                ))
            else:
                menu.addAction(Action(
                    FluentIcon.ACCEPT, tr("asi.enable"),
                    triggered=lambda: self._ctx_toggle(plugin_name, True),
                ))

            menu.addSeparator()

            # Open config (if INI exists)
            if plugin.ini_path and plugin.ini_path.exists():
                menu.addAction(Action(
                    FluentIcon.EDIT, tr("asi.edit_config"),
                    triggered=lambda: self._on_config_clicked(plugin_name),
                ))

            # Rename
            menu.addAction(Action(
                FluentIcon.EDIT, tr("asi.rename"),
                triggered=lambda: self._ctx_rename(plugin_name),
            ))

            # Open folder
            menu.addAction(Action(
                FluentIcon.FOLDER, tr("asi.open_folder"),
                triggered=lambda: self._ctx_open_folder(plugin),
            ))

            # Link to NexusMods (mirrors PAZ context menu)
            nexus_id = self._get_plugin_nexus_id(plugin_name)
            if nexus_id:
                menu.addAction(Action(
                    FluentIcon.LINK, tr("mod_context.open_nexus"),
                    triggered=lambda: self._ctx_open_nexus(nexus_id),
                ))
                menu.addAction(Action(
                    FluentIcon.EDIT, tr("mod_context.change_nexus_link"),
                    triggered=lambda: self._ctx_link_nexus(plugin_name),
                ))
            else:
                menu.addAction(Action(
                    FluentIcon.LINK, tr("mod_context.link_nexus"),
                    triggered=lambda: self._ctx_link_nexus(plugin_name),
                ))

            menu.addSeparator()

            # Move to Folder submenu
            if self._db and self._folder_groups:
                move_menu = RoundMenu(tr("asi.move_to_folder"), parent=menu)
                for gid, fg in self._folder_groups.items():
                    if gid is None:
                        continue
                    _gid = gid
                    _name = plugin_name
                    move_menu.addAction(Action(
                        FluentIcon.FOLDER, fg.group_name,
                        triggered=lambda checked=False, g=_gid, n=_name: self._move_asi_to_group(n, g),
                    ))
                move_menu.addSeparator()
                _name2 = plugin_name
                move_menu.addAction(Action(
                    FluentIcon.REMOVE, tr("asi.ungrouped"),
                    triggered=lambda checked=False, n=_name2: self._move_asi_to_group(n, None),
                ))
                menu.addMenu(move_menu)

            menu.addSeparator()

            # Uninstall
            menu.addAction(Action(
                FluentIcon.DELETE, tr("mod_context.uninstall"),
                triggered=lambda: self._ctx_uninstall(plugin_name),
            ))

        menu.exec(global_pos)

    def _get_plugin_nexus_id(self, plugin_name: str) -> int | None:
        """Return the nexus_mod_id stored for an ASI plugin, or None."""
        if not self._db:
            return None
        try:
            row = self._db.connection.execute(
                "SELECT nexus_mod_id FROM asi_plugin_state WHERE name = ?",
                (plugin_name,)).fetchone()
            return row[0] if row and row[0] else None
        except Exception:
            return None

    def _ctx_open_nexus(self, nexus_id: int) -> None:
        import webbrowser
        webbrowser.open(f"https://www.nexusmods.com/crimsondesert/mods/{nexus_id}")

    def _ctx_link_nexus(self, plugin_name: str) -> None:
        from PySide6.QtWidgets import QInputDialog
        from qfluentwidgets import InfoBar, InfoBarPosition
        url, ok = QInputDialog.getText(
            self, tr("mod_context.link_nexus"),
            tr("nexus.link_prompt"))
        if not ok or not url:
            return
        import re
        match = re.search(r'/mods/(\d+)', url)
        if match:
            nexus_id = int(match.group(1))
        else:
            match = re.match(r'^\d+$', url.strip())
            if match:
                nexus_id = int(match.group(0))
            else:
                InfoBar.warning(
                    title=tr("nexus.invalid_url"),
                    content=tr("nexus.invalid_url_body"),
                    duration=3000, position=InfoBarPosition.TOP,
                    parent=self.window())
                return
        if not self._db:
            return
        try:
            self._db.connection.execute(
                "INSERT OR IGNORE INTO asi_plugin_state (name) VALUES (?)",
                (plugin_name,))
            self._db.connection.execute(
                "UPDATE asi_plugin_state SET nexus_mod_id = ? WHERE name = ?",
                (nexus_id, plugin_name))
            self._db.connection.commit()
            logger.info("Linked ASI '%s' to NexusMods ID %d", plugin_name, nexus_id)
            InfoBar.success(
                title=tr("nexus.linked"),
                content=tr("nexus.linked_asi", name=plugin_name, nexus_id=nexus_id),
                duration=3000, position=InfoBarPosition.TOP,
                parent=self.window())
            # Trigger a fresh update check so the pill colors immediately
            win = self.window()
            if hasattr(win, "_run_nexus_update_check"):
                win._run_nexus_update_check()
        except Exception as e:
            logger.warning("Failed to link ASI: %s", e)

    def _ctx_toggle(self, plugin_name: str, enabled: bool) -> None:
        plugin = self._find_plugin(plugin_name)
        if not plugin:
            return
        self._toggle_plugin(plugin, enabled)
        for card in self._cards:
            if card.plugin_name == plugin_name:
                card.set_checked(enabled)
                card.set_status("enabled" if enabled else "disabled")
                break
        self._update_stats()

    def _ctx_batch_toggle(self, names: list[str], enabled: bool) -> None:
        for name in names:
            plugin = self._find_plugin(name)
            if not plugin:
                continue
            self._toggle_plugin(plugin, enabled)
            for card in self._cards:
                if card.plugin_name == name:
                    card.set_checked(enabled)
                    card.set_status("enabled" if enabled else "disabled")
                    break
        self._update_stats()

    def _ctx_rename(self, plugin_name: str) -> None:
        """Start inline rename on the card."""
        for card in self._cards:
            if card.plugin_name == plugin_name:
                card.start_rename()
                break

    def _on_asi_renamed(self, old_name: str, new_name: str) -> None:
        """Persist the ASI plugin rename on disk and update DB state."""
        plugin = self._find_plugin(old_name)
        if not plugin:
            return
        # Capture the INI path BEFORE renaming the .asi. The new INI
        # name is derived from the ini's CURRENT stem so suffix-style
        # companions (Foo_settings.ini for Foo.asi) keep their suffix
        # instead of being flattened to user display text.
        old_ini = None
        if plugin.ini_path and plugin.ini_path.exists():
            old_ini = plugin.ini_path
        # Keep the plugin's own extension: a ReShade add-on must stay
        # `.addon64`, not become an ASI plugin (#481).
        base_ext = ".addon64" if plugin.kind == "addon64" else ".asi"
        ext = base_ext if plugin.enabled else base_ext + ".disabled"
        new_path = plugin.path.parent / (new_name + ext)
        try:
            plugin.path.rename(new_path)
        except OSError as e:
            logger.warning("Failed to rename plugin: %s", e)
            self.refresh()
            return
        if old_ini is not None:
            old_stem = old_ini.stem
            if old_stem.lower().startswith(old_name.lower()):
                new_stem = new_name + old_stem[len(old_name):]
            else:
                new_stem = new_name
            try:
                old_ini.rename(old_ini.with_name(new_stem + ".ini"))
            except OSError as e:
                logger.warning("Failed to rename plugin INI: %s", e)
        # Update DB state to track the new name
        if self._db:
            try:
                self._db.connection.execute(
                    "UPDATE asi_plugin_state SET name = ? WHERE name = ?",
                    (new_name, old_name))
                self._db.connection.commit()
            except Exception:
                pass
        self.refresh()

    def _ctx_open_folder(self, plugin: AsiPlugin) -> None:
        from cdumm.platform import open_path
        open_path(plugin.path.parent)

    def _ctx_uninstall(self, plugin_name: str) -> None:
        from qfluentwidgets import MessageBox

        plugin = self._find_plugin(plugin_name)
        if not plugin or not self._asi_manager:
            return

        box = MessageBox(
            tr("asi.uninstall_plugin"),
            tr("asi.uninstall_confirm_one", name=plugin.name),
            self.window(),
        )
        if box.exec():
            self._asi_manager.uninstall(plugin)
            self._note_kept(list(self._asi_manager.last_kept),
                            self._asi_manager.last_kept_by)
            self.refresh()

    def _ctx_batch_uninstall(self, names: list[str]) -> None:
        from qfluentwidgets import MessageBox

        if not self._asi_manager:
            return

        box = MessageBox(
            tr("asi.uninstall_plugins"),
            tr("asi.uninstall_confirm", count=len(names)),
            self.window(),
        )
        if box.exec():
            kept: list[str] = []
            kept_by: set[str] = set()
            for name in names:
                plugin = self._find_plugin(name)
                if plugin:
                    self._asi_manager.uninstall(plugin)
                    kept += [k for k in self._asi_manager.last_kept
                             if k not in kept]
                    kept_by.update(self._asi_manager.last_kept_by)
            # A file kept for a mod that was uninstalled later in the
            # same batch is gone by now.
            left = {p.name.lower() for p in
                    self._asi_manager._bin64.rglob("*")} if kept else set()
            self._note_kept(
                [k for k in kept if k.rsplit("/", 1)[-1].lower() in left],
                kept_by)
            self.refresh()

    def _note_kept(self, kept: list[str], kept_by) -> None:
        """Say which files an uninstall left because the plugins ``kept_by``
        use them too (they go when those plugins go)."""
        if not kept:
            return
        from qfluentwidgets import InfoBar, InfoBarPosition
        shown = ", ".join(kept[:5])
        if len(kept) > 5:
            shown += f" (+{len(kept) - 5})"
        InfoBar.info(
            title=tr("asi.uninstall_kept_title"),
            content=tr("asi.uninstall_kept_msg", files=shown,
                       mods=", ".join(sorted(kept_by))),
            duration=8000, position=InfoBarPosition.TOP,
            parent=self.window())

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _find_plugin(self, name: str) -> AsiPlugin | None:
        for p in self._plugins:
            if p.name == name:
                return p
        return None

    def _install_bundled_loader(self) -> None:
        """Install or update the bundled ASI loader (winmm.dll) to bin64.

        ASI plugins are a Windows-only mod format (a proxy DLL injects
        into ``CrimsonDesert.exe``); on the native macOS build there
        is no ``CrimsonDesert.exe`` to inject into, so the loader has
        no effect even if dropped into the bundle. Skip the auto-install
        on non-Windows so we don't write a stray winmm.dll into the
        macOS .app bundle. The page renders a "Windows-only" placeholder
        on macOS rather than the normal card list (see
        ``_build_macos_placeholder_view``); this method's defensive
        early-return is belt-and-braces in case the placeholder branch
        ever calls back through to the real install path.
        """
        import hashlib
        import shutil

        if not IS_WINDOWS:
            return
        if not self._asi_manager:
            return

        # UNIVERSE69 (Nexus): OptiScaler ships its own winmm.dll proxy.
        # CDUMM's auto-refresh kept overwriting it, breaking OptiScaler.
        # When the user sets asi_auto_install_loader=false we stay out
        # of winmm.dll entirely; ASI detection still works against
        # whatever proxy the user brought (dsound/dinput8/version/winmm).
        if self._db is not None:
            try:
                from cdumm.storage.config import Config
                if Config(self._db).get("asi_auto_install_loader") == "false":
                    logger.info(
                        "ASI loader auto-install disabled by user setting "
                        "— skipping bundled winmm.dll install")
                    return
            except Exception as e:
                logger.debug(
                    "asi_auto_install_loader lookup failed (%s), "
                    "falling through to install", e)

        if getattr(sys, "frozen", False):
            bundled = Path(sys._MEIPASS) / "asi_loader" / "winmm.dll"
        else:
            bundled = Path(__file__).resolve().parents[4] / "asi_loader" / "winmm.dll"
        if not bundled.exists():
            return

        dst = self._asi_manager._bin64 / "winmm.dll"
        if dst.exists():
            # Compared with the bundled file itself: a hash written down
            # here goes stale when the file is updated, and the loader is
            # then copied again on every refresh.
            if (hashlib.sha512(dst.read_bytes()).digest()
                    == hashlib.sha512(bundled.read_bytes()).digest()):
                return
            logger.info("Updating ASI loader: %s (hash mismatch)", dst)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bundled, dst)
            logger.info("Installed/updated bundled ASI loader: %s", dst)
        except Exception as e:
            logger.warning("Failed to install ASI loader: %s", e)
