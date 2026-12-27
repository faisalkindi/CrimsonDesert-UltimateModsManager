"""Qt's own widgets in the look: ticks, bars, menus and questions.

qfluentwidgets draws its own; what CDUMM takes from Qt itself would come in
the colours of the system.
"""
from __future__ import annotations

import logging
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QRadioButton,
    QStyle,
    QStyleOptionButton,
    QToolTip,
    QWidget,
)

from cdumm.gui import look
from cdumm.gui.look import paint, parts, views
from cdumm.gui.look import tokens as T

logger = logging.getLogger(__name__)
_AA = QPainter.RenderHint.Antialiasing


def put_on() -> None:
    for part in (_palette_on, _ticks, _progress, _menus, _questions):
        part()


# ── colours that nobody asked for ──────────────────────────────────────


def palette() -> QPalette:
    """What Qt takes where no style sheet says anything."""
    t, r, pal = look.c(), QPalette.ColorRole, QPalette()
    for role, name in (
            (r.Window, "ground"), (r.WindowText, "text"), (r.Base, "well"),
            (r.AlternateBase, "panel"), (r.Text, "text"),
            (r.Button, "raised"), (r.ButtonText, "text"),
            (r.BrightText, "bad"), (r.Light, "raised"), (r.Midlight, "line"),
            (r.Mid, "line"), (r.Dark, "edge"), (r.Shadow, "shade"),
            (r.Link, "gold"), (r.LinkVisited, "gold"),
            (r.ToolTipBase, "panel"), (r.ToolTipText, "text"),
            (r.PlaceholderText, "dim"), (r.Highlight, "gold_deep"),
            (r.Accent, "gold")):
        pal.setColor(role, QColor(t[name]))
    pal.setColor(r.HighlightedText, QColor(T.DARK["text"]))
    for role in (r.WindowText, r.Text, r.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(t["dim"]))
    return pal


def _palette_on() -> None:
    set_palette()


def set_palette() -> None:
    app = QApplication.instance()
    if app is None:
        return
    pal = palette()
    if app.palette() != pal:
        app.setPalette(pal)
        QToolTip.setPalette(pal)


# ── ticks ──────────────────────────────────────────────────────────────


def ring(p: QPainter, r: QRectF, w: QWidget, full: bool,
         t: dict[str, str] | None = None) -> None:
    """The circle of a tick or a choice."""
    t = t or look.c()
    p.setRenderHint(_AA)
    if not w.isEnabled():
        p.setOpacity(.5)
    p.setPen(QPen(QColor(t["gold"] if full or w.underMouse() else t["edge"]),
                  1.5))
    p.setBrush(QColor(t["well"]))
    p.drawEllipse(r)


def tick(p: QPainter, r: QRectF, ink: str, part: bool) -> None:
    """The game's tick: it leaves the ring. A line stands for "some"."""
    p.setPen(QPen(QColor(ink), 2.2, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    pts = ((.28, .5), (.72, .5)) if part else (
        (.24, .52), (.43, .72), (.86, .12))
    p.drawPolyline([QPointF(r.x() + r.width() * x, r.y() + r.height() * y)
                    for x, y in pts])


def _ticks() -> None:
    from qfluentwidgets import CheckBox, RadioButton
    S = QStyle.SubElement

    def draw(self, where: QStyle.SubElement, words: QStyle.SubElement,
             label: QStyle.ControlElement) -> None:
        p, opt, style = QPainter(self), QStyleOptionButton(), self.style()
        self.initStyleOption(opt)
        at = QRectF(style.subElementRect(where, opt, self))
        side = min(at.width(), at.height(), 20) - 2
        r = QRectF(at.center().x() - side / 2, at.center().y() - side / 2,
                   side, side)
        full = opt.state & (QStyle.StateFlag.State_On
                            | QStyle.StateFlag.State_NoChange)
        ring(p, r, self, bool(full))
        if full and where == S.SE_CheckBoxIndicator:
            tick(p, r, look.c()["gold"], bool(
                opt.state & QStyle.StateFlag.State_NoChange))
        elif full:
            c = r.center()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(look.c()["gold"]))
            p.drawEllipse(c, side * .24, side * .24)
        p.setOpacity(1)                      # what is off can still be read
        if self.text() or not self.icon().isNull():
            opt.rect = style.subElementRect(words, opt, self)
            if isinstance(self, RadioButton):    # it kept its own colour
                for role in (QPalette.ColorRole.WindowText,
                             QPalette.ColorRole.ButtonText):
                    opt.palette.setColor(role, QColor(look.c()["text"]))
            style.drawControl(label, opt, p, self)

    def check(self, _e) -> None:
        draw(self, S.SE_CheckBoxIndicator, S.SE_CheckBoxContents,
             QStyle.ControlElement.CE_CheckBoxLabel)

    def radio(self, _e) -> None:
        draw(self, S.SE_RadioButtonIndicator, S.SE_RadioButtonContents,
             QStyle.ControlElement.CE_RadioButtonLabel)
    QCheckBox.paintEvent = CheckBox.paintEvent = check
    QRadioButton.paintEvent = RadioButton.paintEvent = radio


# ── bars ───────────────────────────────────────────────────────────────


@lru_cache(maxsize=16)
def bars_qss(edge: str, gold: str) -> str:
    """Qt's own scroll bars, as thin as the others."""
    out = "QScrollBar { background: transparent; border: none; margin: 0; }"
    for way, size, least in (("vertical", "width", "height"),
                             ("horizontal", "height", "width")):
        m = "0 3px" if way == "vertical" else "3px 0"
        out += (
            f"QScrollBar:{way} {{ {size}: 10px; }}"
            f"QScrollBar::handle:{way} {{ background: {edge}; margin: {m}; "
            f"min-{least}: 30px; border: none; border-radius: 0; }}"
            f"QScrollBar::handle:{way}:hover {{ background: {gold}; }}"
            f"QScrollBar::add-line:{way}, QScrollBar::sub-line:{way} "
            f"{{ {size}: 0; {least}: 0; border: none; background: none; }}"
            f"QScrollBar::add-page:{way}, QScrollBar::sub-page:{way} "
            "{ background: none; }")
    return out


def sheet(kind: str) -> str:
    """For what the pages set themselves, asked for by ``look.qss``."""
    t = look.c()
    box = (f"background: {t['well']}; color: {t['text']}; border: none; "
           f"border-bottom: 1px solid {t['edge']}; "
           f"border-radius: {T.RADIUS}px; "
           f"selection-background-color: {t['gold_deep']}; "
           f"selection-color: {T.DARK['text']}; ")
    if kind == "text":
        four = ("QTextEdit", "QPlainTextEdit", "QLineEdit", "QAbstractSpinBox")
        return (f"{', '.join(four)} {{ {box} padding: 6px 10px; }}"
                f"{', '.join(f'{w}:focus' for w in four)} "
                f"{{ border-bottom: 1px solid {t['gold']}; }}"
                f"QLineEdit:disabled {{ color: {t['dim']}; }}")
    if kind == "list":
        return (f"QAbstractItemView {{ {box} outline: none; padding: 4px; }}"
                "QAbstractItemView::item { padding: 8px 10px; border: none; "
                f"color: {t['text']}; }}"
                "QAbstractItemView::item:hover "
                f"{{ background: {t['raised']}; }}"
                "QAbstractItemView::item:selected "
                f"{{ background: {t['picked']}; color: {t['text']}; "
                f"border-{parts.near()}: 3px solid {t['gold']}; }}")
    if kind == "choices":                    # a list of ticks to pick from
        return ("QWidget { background: transparent; }"
                f"QCheckBox, QRadioButton {{ color: {t['text']}; "
                "padding: 9px 10px; spacing: 10px; font-size: 15px; }"
                "QCheckBox:hover, QRadioButton:hover "
                f"{{ color: {t['gold']}; }}"
                "QCheckBox:disabled, QRadioButton:disabled "
                f"{{ color: {t['dim']}; }}"
                "QCheckBox::indicator, QRadioButton::indicator "
                "{ width: 20px; height: 20px; }"
                f"QLabel {{ color: {t['dim']}; }}")
    raise KeyError(kind)


def _progress() -> None:
    """How far something is: a line, gold as far as it got."""
    from qfluentwidgets import IndeterminateProgressBar, ProgressBar

    def track(self) -> tuple[QPainter, float]:
        p, y = QPainter(self), self.height() / 2
        p.setRenderHint(_AA)
        if self.isRightToLeft():
            p.translate(self.width(), 0)
            p.scale(-1, 1)
        p.fillRect(QRectF(0, y - .5, self.width(), 1),
                   QColor(views.colours_for(self)["edge"]))
        return p, y

    def tone(self) -> str:
        t = views.colours_for(self)
        return t["bad"] if self.isError() else t["warn"] if \
            self.isPaused() else t["gold"]

    def done(self, _e) -> None:
        p, y = track(self)
        span = self.maximum() - self.minimum()
        if span <= 0 or self.val <= self.minimum():
            return
        ink, r = tone(self), min(4.0, y)
        x = r + (self.width() - 2 * r) * min(
            1, (self.val - self.minimum()) / span)
        p.fillRect(QRectF(0, y - 1, x, 2), QColor(ink))
        if r > 2:
            paint.diamond(p, x, y, r, ink)

    def busy(self, _e) -> None:
        p, y = track(self)
        ink, w = tone(self), self.width()
        for pos, wide in ((self.shortPos, .4), (self.longPos, .6)):
            x0, x1 = (pos - wide) * w, pos * w
            if x1 > 0 and x0 < w and pos:
                p.fillRect(QRectF(max(0, x0), y - 1,
                                  min(w, x1) - max(0, x0), 2), QColor(ink))
    ProgressBar.paintEvent, IndeterminateProgressBar.paintEvent = done, busy
    if not hasattr(IndeterminateProgressBar, "isPaused"):
        IndeterminateProgressBar.isPaused = lambda _s: False


# ── menus ──────────────────────────────────────────────────────────────


def _menus() -> None:
    was = QMenu.__init__

    def menu(self, *a, **k) -> None:
        was(self, *a, **k)
        if type(self) is QMenu:              # qfluentwidgets draws its own
            t = look.c()
            self.setStyleSheet(
                f"QMenu {{ background: {t['panel']}; color: {t['text']}; "
                f"border: 1px solid {t['edge']}; padding: 6px; }}"
                "QMenu::item { padding: 7px 22px; }"
                f"QMenu::item:selected {{ background: {t['raised']}; "
                f"color: {t['gold']}; }}"
                f"QMenu::item:disabled {{ color: {t['dim']}; }}"
                f"QMenu::separator {{ background: {t['line']}; "
                "height: 1px; margin: 5px 8px; }")
    QMenu.__init__ = menu


# ── questions ──────────────────────────────────────────────────────────


def _questions() -> None:
    """A question that Qt would show in a window of the system is asked in
    CDUMM's own dialog, where there is a window for it."""
    B = QMessageBox.StandardButton
    was, was_text = QMessageBox.exec, QInputDialog.getText

    def ask(self) -> int:
        from qfluentwidgets import MessageBox
        win = self.parentWidget() and self.parentWidget().window()
        which = self.standardButtons()
        yes = next((b for b in (B.Yes, B.Ok) if which & b), None)
        no = next((b for b in (B.Cancel, B.No, B.Close) if which & b), None)
        extra = [b for b in (B.Yes, B.Ok, B.Cancel, B.No, B.Close)
                 if which & b]
        if win is None or len(extra) > 2 or (yes or no) is None \
                and which != B.NoButton:
            return was(self)
        words = "\n\n".join(filter(None, (self.text(),
                                          self.informativeText())))
        box = MessageBox(self.windowTitle() or self.text(), words, win)
        icon = QMessageBox.Icon
        if self.icon() in (icon.Warning, icon.Critical):
            look.warn(box, error=self.icon() == icon.Critical)
        for b, on in ((box.yesButton, yes), (box.cancelButton, no)):
            if on is None:
                continue
            b.setText(_word(on, self.button(on).text()))
        if yes is None:
            box.yesButton.setText(_word(no or B.Ok, "OK"))
        if yes is None or no is None:
            box.cancelButton.hide()
        if no is not None and self.defaultButton() is self.button(no):
            box.cancelButton.setFocus()
        said = box.exec()
        return int(((yes or no or B.Ok) if said else (no or yes or B.Ok)
                    ).value)
    QMessageBox.exec = QMessageBox.exec_ = lambda self: B(ask(self))

    def get_text(parent, title: str, label: str,
                 echo=QLineEdit.EchoMode.Normal, text: str = "",
                 *a, **k) -> tuple[str, bool]:
        win = parent and parent.window()
        if win is None:
            return was_text(parent, title, label, echo, text, *a, **k)
        from qfluentwidgets import BodyLabel, LineEdit, MessageBoxBase, SubtitleLabel
        box, edit = MessageBoxBase(win), LineEdit()
        box.viewLayout.addWidget(SubtitleLabel(title))
        words = BodyLabel(label)
        words.setWordWrap(True)
        words.setVisible(bool(label))
        box.viewLayout.addWidget(words)
        edit.setText(text)
        edit.setEchoMode(echo)
        edit.setClearButtonEnabled(True)
        edit.returnPressed.connect(box.yesButton.click)
        words.setBuddy(edit)
        box.viewLayout.addWidget(edit)
        box.widget.setMinimumWidth(min(520, max(300, win.width() - 60)))
        box.yesButton.setText(_word(B.Ok, "OK"))
        box.cancelButton.setText(_word(B.Cancel, "Cancel"))
        edit.setFocus()
        edit.selectAll()
        good = bool(box.exec())
        said = edit.text()
        box.deleteLater()
        return (said if good else ""), good
    QInputDialog.getText = staticmethod(get_text)


def _word(which: QMessageBox.StandardButton, qt: str) -> str:
    """What a button says: CDUMM's word in the user's language, or Qt's."""
    from cdumm.i18n import tr
    B = QMessageBox.StandardButton
    key = {B.Cancel: "main.cancel", B.Close: "main.close", B.Ok: "setup.ok"
           }.get(which, "")
    word = tr(key) if key else ""
    return word if word and word != key else qt.replace("&", "")
