"""What a page can ask for by name. In the classic look every one of these
leaves the widget as it is."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QWidget

from cdumm.gui import look
from cdumm.gui.look import paint
from cdumm.gui.look import tokens as T

_AA = QPainter.RenderHint.Antialiasing


def title_font(f: QFont, size: str) -> QFont:
    """The font of a title; ``size`` is one of the names in ``tokens.TYPE``."""
    from cdumm.gui.look import faces
    f = QFont(f)
    f.setFamilies(faces.families(title=True))
    f.setStyleStrategy(faces.TITLE)
    f.setWeight(QFont.Weight.Normal)
    f.setPixelSize(look.px(size))
    return f


def title(label: QLabel, size: str = "group") -> None:
    """What a page shows one of, by its name."""
    if look.on():
        from cdumm.gui.look import faces
        QLabel.setFont(label, title_font(label.font(), size))
        faces.written(label, label.text())   # a name in another script


def _start(p: QPainter, w: QWidget) -> None:
    p.setRenderHint(_AA)
    if w.isRightToLeft():
        p.translate(w.width(), 0)
        p.scale(-1, 1)


class Rule(QFrame):
    """A line between two parts of a page; in the look it fades."""

    def paintEvent(self, e) -> None:
        if not look.on():
            super().paintEvent(e)
            return
        p = QPainter(self)
        _start(p, self)
        paint.rule(p, 0, self.width(), 0, look.c()["edge"], .8, start=True)


def headline(label: QLabel, size: str = "group", line: bool = True) -> None:
    """The title of a group of things: gold, and a line after it."""
    if not look.on():
        return
    title(label, size)
    gold = QColor(look.c()["gold"])
    if hasattr(label, "setTextColor"):
        label.setTextColor(gold, gold)
    else:
        label.setStyleSheet(f"QLabel {{ color: {look.c()['gold']}; }}")
    if not line:
        return
    label.setSizePolicy(QSizePolicy.Policy.Expanding,
                        label.sizePolicy().verticalPolicy())
    was = type(label).paintEvent

    def draw(e) -> None:
        was(label, e)
        p, t = QPainter(label), look.c()
        _start(p, label)
        x = label.fontMetrics().horizontalAdvance(label.text()) + 14
        y = label.contentsRect().center().y() + 2
        if x < label.width() - 30:
            paint.diamond(p, x, y, 3, t["gold"])
            paint.rule(p, x + 9, label.width(), y, t["gold"], .55,
                       start=True)
    label.paintEvent = draw


def start(*labels: QLabel | None) -> None:
    """Texts on the side the page starts at, a Latin name in an Arabic list
    too."""
    if look.on():
        from cdumm.gui.page_texts import start_aligned
        for label in filter(None, labels):
            start_aligned(label)


def near() -> str:
    """The side a style sheet draws the line of a notice on."""
    from PySide6.QtWidgets import QApplication
    rtl = QApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft
    return "right" if rtl else "left"


def as_wide(box, least: int) -> None:
    """A combo box that shows the longest of its lines."""
    if look.on():
        words = box.fontMetrics().horizontalAdvance
        least = max(least, 50 + max(
            (words(box.itemText(i)) for i in range(box.count())), default=0))
    box.setFixedWidth(least)


def row_texts(name: QLabel, about: QLabel | None = None) -> None:
    """The two texts of a row in a narrow place."""
    if not look.on():
        return
    ink = QColor(look.c()["text"])
    start(name, about)
    f = name.font()
    f.setPixelSize(15)
    f.setWeight(QFont.Weight.Normal)
    name.setFont(f)
    if hasattr(name, "setTextColor"):
        name.setTextColor(ink, ink)
    if about is not None:
        f = about.font()
        f.setPixelSize(T.SMALLEST)
        about.setFont(f)


def cut(label: QLabel, where=Qt.TextElideMode.ElideRight) -> None:
    """A label that ends in dots, or has them ``where``, when there is no
    room for all of it; its tip says the rest."""
    was, tip = type(label).paintEvent, label.toolTip()

    def draw(e) -> None:
        text, room = label.text(), label.contentsRect()
        whole = label.fontMetrics().horizontalAdvance(text) <= room.width()
        label.setToolTip(tip if whole else
                         "\n".join(filter(None, (text, tip))))
        if whole:
            was(label, e)
            return
        p = QPainter(label)
        p.setPen(label.palette().color(label.foregroundRole()))
        p.drawText(room, Qt.AlignmentFlag.AlignVCenter
                   | Qt.AlignmentFlag.AlignLeading,
                   label.fontMetrics().elidedText(text, where, room.width()))
    label.paintEvent = draw


class _Share(QObject):
    """Keeps a label at a share of the width of what it is in."""

    def __init__(self, label: QLabel, card: QWidget, share: float) -> None:
        super().__init__(card)
        self._label, self._share = label, share
        card.installEventFilter(self)

    def eventFilter(self, card: QObject, e: QEvent) -> bool:
        if e.type() == QEvent.Type.Resize:
            self._label.setMaximumWidth(
                max(120, int(card.width() * self._share)))
        return False


def path(label: QLabel, card: QWidget) -> None:
    """A folder on a setting's row in ``card``: one line, with dots in the
    middle, that leaves the row's own words their room."""
    if look.on():
        label.setWordWrap(False)
        label.setMinimumWidth(1)
        cut(label, Qt.TextElideMode.ElideMiddle)
        _Share(label, card, .32)


class _Head(QObject):
    """The two lines over a list, in what room there is: the search field
    gets shorter first, then the buttons keep only their signs, and at last
    the title ends in dots."""

    def __init__(self, home: QWidget, title: QLabel, search: QWidget,
                 tick: QWidget, buttons: tuple[QWidget, ...]) -> None:
        super().__init__(home)
        self._home, self._title, self._search = home, title, search
        self._tick, self._buttons = tick, buttons
        self._wide = search.width()
        for w in (title, tick, *buttons):
            w.setMinimumWidth(1)             # none of them holds the page
        home.installEventFilter(self)
        cut(title)

    def eventFilter(self, _o: QObject, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest,
                        QEvent.Type.Show):
            self.fit()
        return False

    def fit(self) -> None:
        m = self._home.layout().contentsMargins()
        room = self._home.width() - m.left() - m.right()
        name = self._title.fontMetrics().horizontalAdvance(
            self._title.text())
        field = max(130, min(self._wide, room - name - 24))
        if self._search.width() != field:
            self._search.setFixedWidth(field)
        need = 24 + self._tick.sizeHint().width() + sum(
            b.sizeHint().width() + 8 for b in self._buttons
            if not b.isHidden())
        for b in self._buttons:
            if bool(b.property("lookShort")) == (need > room):
                continue
            b.setProperty("lookShort", need > room)
            b.setAccessibleName(b.text() if need > room else "")
            b.setToolTip(b.text() if need > room else "")
            if need > room:
                b.setFixedWidth(40)
            else:
                b.setMinimumWidth(1)
                b.setMaximumWidth(16777215)


def head(home: QWidget, title: QLabel, search: QWidget, tick: QWidget,
         *buttons: QWidget) -> None:
    """The title, the search field, "Select all" and the buttons over the
    list in ``home`` share the room there is."""
    if look.on():
        _Head(home, title, search, tick, buttons)


def panel(w: QWidget) -> None:
    """The ground of what opens over the page, from its ``paintEvent``:
    nothing shows through."""
    p, t, r = QPainter(w), look.c(), QRectF(w.rect())
    p.fillRect(r, QColor(t["panel"]))
    p.setOpacity(.35)
    p.fillRect(r, paint.grain(t["text"]))
    p.setOpacity(1)
    p.setPen(QPen(QColor(t["edge"]), 1))
    p.drawRect(r.adjusted(.5, .5, -.5, -.5))


def side(w: QWidget) -> None:
    """The ground of a panel beside the page, from its ``paintEvent``."""
    p, t = QPainter(w), look.c()
    _start(p, w)
    p.fillRect(w.rect(), paint.shade(t["rail"], .94))
    p.setOpacity(.35)
    p.fillRect(w.rect(), paint.grain(t["text"]))
    p.setOpacity(1)
    paint.rule_down(p, 0, 0, w.height(), t["gold"], .6)


def veil(w: QWidget) -> None:
    """Over the whole page while a file hangs above it."""
    p, t = QPainter(w), look.c()
    p.setRenderHint(_AA)
    wide, high = w.width(), w.height()
    p.fillRect(w.rect(), paint.shade(t["rail"], .9))
    p.setOpacity(.35)
    p.fillRect(w.rect(), paint.grain(t["text"]))
    p.setOpacity(1)
    paint.compass(p, wide / 2, high / 2, min(wide, high) * .42, t["gold"],
                  .28)
    frame(p, QRectF(w.rect()).adjusted(14, 14, -14, -14), t["gold"])


def frame(p: QPainter, r: QRectF, colour: str, alpha: float = .9) -> None:
    """A thin frame with a diamond in each corner: something fits in here."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(paint.shade(colour, alpha), 1.2, Qt.PenStyle.DashLine))
    p.drawRect(r)
    for x in (r.left(), r.right()):
        for y in (r.top(), r.bottom()):
            paint.diamond(p, x, y, 5, colour)


def pressable(card: QWidget, press) -> None:
    """A card that is a button gets the keyboard, like every button."""
    if not look.on():
        return
    was = card.keyPressEvent

    def key(e) -> None:
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            press()
        else:
            was(e)
    card.setProperty("lookPress", True)
    card.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    card.keyPressEvent = key


def rank(button, of: str) -> None:
    """Another rank than the button's class has: ``first`` for the only
    answer of a dialog, ``plain`` where another button is the one to press."""
    if look.on():
        from qfluentwidgets import setCustomStyleSheet
        button.setProperty("lookFill", of)
        note = f"/* {of} */"                 # its sheet is made anew
        setCustomStyleSheet(button, note, note)


def badge(label: QLabel) -> None:
    """A word beside a title gets the sign that badges have."""
    if not look.on():
        return
    was, m = type(label).paintEvent, label.contentsMargins()
    rtl = label.isRightToLeft()
    label.setContentsMargins(m.left() + 16 * (not rtl), m.top(),
                             m.right() + 16 * rtl, m.bottom())

    def draw(e) -> None:
        was(label, e)
        p = QPainter(label)
        p.setRenderHint(_AA)
        paint.diamond(p, label.width() - 6 if rtl else 6,
                      label.height() / 2 + .5, 4,
                      label.palette().color(label.foregroundRole()).name())
    label.paintEvent = draw


def drop_zone(card: QWidget) -> None:
    """A card that files can be dropped on."""
    if not look.on():
        return

    def draw(_e) -> None:
        p, t = QPainter(card), look.c()
        p.setRenderHint(_AA)
        r = QRectF(card.rect()).adjusted(7, 7, -7, -7)
        p.fillRect(r, paint.shade(t["well"], .7))
        frame(p, r, t["gold"] if card.underMouse() else t["edge"])
    card.paintEvent = draw


def slab(w: QWidget, chosen=None, tone: str = "") -> None:
    """A row or a card of a page's own on the same strip as all the others.
    ``chosen`` says whether it is the one picked; ``tone`` is the colour of
    a line before it."""
    if not look.on():
        return
    from cdumm.gui.look import skin

    def draw(_e) -> None:
        skin.row(w, 1 if chosen and w.underMouse() else 0,
                 bool(chosen and chosen()), w.width() + w.height())
        if tone:
            x = w.width() - 4 if w.isRightToLeft() else 0
            QPainter(w).fillRect(QRectF(x, 5, 4, w.height() - 10),
                                 QColor(look.c()[tone]))
    w.setAttribute(Qt.WidgetAttribute.WA_Hover, chosen is not None)
    w.paintEvent = draw


def sign(p: QPainter, r, colour: str, filled: bool = True) -> None:
    """The diamond before a word, in the middle of ``r``."""
    at = QRectF(r).center()
    p.save()
    paint.diamond(p, at.x(), at.y(), 4, colour, filled=filled)
    p.restore()


def state_item(name: str, on: bool):
    """A line of a list with a mod that is on or off."""
    from PySide6.QtGui import QIcon, QPixmap
    from PySide6.QtWidgets import QListWidgetItem

    from cdumm.i18n import tr
    pm, t = QPixmap(32, 32), look.c()
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(_AA)
    sign(p, QRectF(0, 0, 16, 16), t["good" if on else "dim"], on)
    p.end()
    word = tr("status.enabled" if on else "status.disabled")
    item = QListWidgetItem(QIcon(pm), f"{name}  \u00b7  {word}")
    item.setForeground(QColor(t["text" if on else "dim"]))
    return item


def nothing_found(label: QLabel) -> None:
    """The line where a search leaves nothing."""
    title(label)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    label.setContentsMargins(20, 60, 20, 60)


def sentence(words: str) -> str:
    """A title written in capitals, as the other titles are written."""
    if not look.on() or not words.isupper():
        return words
    from PySide6.QtCore import QLocale

    from cdumm.i18n import current_language
    return words[:1] + QLocale(current_language()).toLower(words[1:])


def number_box(spin, least: int = 70) -> QWidget:
    """A number with a button on each side, as on the page of an own mod."""
    from PySide6.QtWidgets import QAbstractSpinBox, QHBoxLayout
    from qfluentwidgets import PushButton

    from cdumm.i18n import tr
    box, t = QWidget(), look.c()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
    longest = max((spin.textFromValue(n) for n in (
        spin.minimum(), spin.maximum())), key=len)
    spin.setFixedSize(max(least, min(150, 24 + spin.fontMetrics(
        ).horizontalAdvance(longest))), 32)
    spin.setStyleSheet(
        f"QAbstractSpinBox {{ background: {t['well']}; color: {t['text']}; "
        f"border: 1px solid {t['edge']}; border-radius: {T.RADIUS}px; }}"
        f"QAbstractSpinBox:focus {{ border-color: {t['gold']}; }}")
    for sign, step, said in (("\u2212", spin.stepDown, tr("maker.less")),
                             ("+", spin.stepUp, tr("maker.more"))):
        b = PushButton(sign)
        rank(b, "plain")
        b.setFixedSize(34, 32)
        b.setAutoRepeat(True)
        b.setAccessibleName(said)
        b.clicked.connect(lambda _c=False, step=step: step())
        row.addWidget(b)
    row.insertWidget(1, spin)
    return box


def picked(row: QWidget) -> None:
    """The one row of a list that is in use."""
    if not look.on():
        return

    def draw(_e) -> None:
        p = QPainter(row)
        p.setRenderHint(_AA)
        p.setLayoutDirection(row.layoutDirection())
        look.picked_row(p, row.rect())
    row.paintEvent = draw


def nothing(label: QLabel) -> None:
    """The one line on a page that has nothing to show yet: under a
    picture."""
    if not look.on():
        return
    from qfluentwidgets import isDarkTheme

    from cdumm.gui.look import art
    title(label)
    label.setMinimumHeight(330)
    label.setAlignment(Qt.AlignmentFlag.AlignHCenter
                       | Qt.AlignmentFlag.AlignBottom)
    was = type(label).paintEvent

    def draw(e) -> None:
        dpr = label.devicePixelRatioF()
        wide = min(620, label.width())
        high = round(wide * 270 / 620)
        pm = art.picture(f"empty-{'dark' if isDarkTheme() else 'light'}.png",
                         round(wide * dpr), round(high * dpr))
        p = QPainter(label)
        p.drawPixmap(QRectF((label.width() - wide) / 2, 8, wide, high), pm,
                     QRectF(pm.rect()))
        p.end()
        was(label, e)
    label.paintEvent = draw


def form(parent: QWidget, title: str, yes: str):
    """A dialog of CDUMM's over the page, and the layout for what is in it."""
    from qfluentwidgets import MessageBoxBase, SubtitleLabel

    from cdumm.i18n import tr
    win = parent.window()
    box = MessageBoxBase(win)
    box.viewLayout.addWidget(SubtitleLabel(title))
    box.yesButton.setText(yes)
    box.cancelButton.setText(tr("main.cancel"))
    box.widget.setMinimumWidth(min(620, win.width() - 40))
    return box, box.viewLayout


def table(w) -> None:
    """A table of Qt's own in a dialog."""
    if not look.on():
        return
    t = look.c()
    w.setShowGrid(False)
    w.horizontalHeader().setMinimumHeight(
        w.fontMetrics().height() + 18)
    w.setMinimumHeight(min(360, max(160, w.window().height() - 380)))
    w.setStyleSheet(
        look.qss("list") + "QTableView::item { padding: 4px 10px; }"
        f"QHeaderView, QHeaderView::section {{ background: {t['panel']}; "
        f"color: {t['label']}; border: none; }}"
        "QHeaderView::section { padding: 7px 10px; }")


def show_lines(parent: QWidget, title: str, text: str) -> None:
    """A dialog with a long text that can be read and copied."""
    from PySide6.QtWidgets import QPlainTextEdit
    from qfluentwidgets import MessageBoxBase, SubtitleLabel

    from cdumm.i18n import tr
    box, view = MessageBoxBase(parent), QPlainTextEdit()
    box.viewLayout.addWidget(SubtitleLabel(title))
    view.setReadOnly(True)
    view.setPlainText(text)
    view.setStyleSheet(look.qss("text"))
    view.setMinimumHeight(min(340, max(160, parent.height() - 330)))
    box.viewLayout.addWidget(view)
    box.yesButton.setText(tr("dialog.close"))
    box.cancelButton.hide()
    box.widget.setMinimumWidth(min(680, parent.width() - 40))
    box.exec()
    box.deleteLater()
