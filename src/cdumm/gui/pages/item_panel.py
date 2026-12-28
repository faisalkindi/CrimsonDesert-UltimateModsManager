"""The details of a thing in the bag as the game has them: its name on a
strip in the colour of its kind, the kind of item under it, and the picture
on the backing of its kind. The settings follow as in the mod maker."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_look as K
from cdumm.gui.look import parts
from cdumm.gui.page_texts import directed
from cdumm.gui.pages import slot_art as A
from cdumm.gui.pages.mod_maker_widgets import (
    HEAD_PIC,
    Pictures,
    RecordEditor,
    breakable,
    label,
)
from cdumm.i18n import tr


class _Picture(QWidget):
    """The picture on its backing, with the refine strokes."""

    SIDE, SMALL = 124, 84

    def __init__(self, art: A.SlotArt, pictures: Pictures, item: int | None):
        super().__init__()
        self._art, self._pictures, self._item = art, pictures, item
        self.shown = K.Shown()
        self.setFixedSize(self.SIDE, self.SIDE)
        art.arrived.connect(self.update)
        pictures.arrived.connect(self._arrived)

    def _arrived(self, item: int, size: int) -> None:
        if (item, size) == (self._item, HEAD_PIC):
            self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        if not self._art.sprite(p, A.BACKINGS[self.shown.colour], r):
            self._art.ground(p, r.adjusted(8, 8, -8, -8), self.shown.colour)
        inside = r.adjusted(18, 18, -18, -18)
        pic: QPixmap | None = self._pictures.get(self._item, HEAD_PIC)
        if pic is not None:
            self._art.picture(p, pic, inside)
        else:
            self._art.stand_in(p, self.shown.stand_in, inside)
        self._art.refine(p, self.shown, 6, 6, 1.35)
        p.end()


class _Name(QWidget):
    """The strip with the name."""

    def __init__(self, art: A.SlotArt, text: str, colour: str):
        super().__init__()
        self._art, self._colour = art, colour
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 5, 8, 5)
        name = label(directed(text), "", 19, bold=True, wrap=True)
        parts.title(name)
        row.addWidget(name)
        self.words, self._font = name, name.font()
        self.setMinimumHeight(38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Minimum)

    def fit(self, small: bool) -> None:
        """The same letters in another size."""
        f = QFont(self._font)
        if small:
            f.setPixelSize(round(f.pixelSize() * .75))
        QLabel.setFont(self.words, f)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        r = QRectF(self.rect())
        rtl = self.isRightToLeft()
        start, end = (r.topRight(), r.topLeft()) if rtl else \
            (r.topLeft(), r.topRight())
        for at, strong in ((r, 105),
                           (QRectF(r.x(), r.y(), r.width(), 1), 190),
                           (QRectF(r.x(), r.bottom() - 1, r.width(), 1),
                            190)):
            fade = QLinearGradient(start, end)
            for x, alpha in ((0, strong), (.35, strong * .55), (1, 0)):
                c = QColor(A.BANNERS[self._colour])
                c.setAlpha(round(alpha))
                fade.setColorAt(x, c)
            p.fillRect(at, fade)
        p.end()


class ItemPanel(RecordEditor):
    """The mod maker's cards of a record under the game's head. What is
    drawn of the thing is given with :meth:`dress` before the record."""

    def __init__(self, art: A.SlotArt, pictures: Pictures,
                 parent: QWidget | None = None):
        self._art = art
        self._shown: K.Shown | None = None
        self._picture: _Picture | None = None
        self._name: _Name | None = None
        self._title: QWidget | None = None
        self._gaps: list = []       # above and below it
        self._low: bool | None = None
        super().__init__(pictures, parent)

    def dress(self, shown: K.Shown | None) -> None:
        """How the game shows the thing that is next, None for something
        that has no slot, like the money."""
        self._shown = shown
        if shown is not None and self._picture is not None and \
                self._picture.shown != shown:
            self._picture.shown = shown
            self._picture.update()

    def show_hint(self, text: str) -> None:
        self._picture = self._name = self._title = None
        super().show_hint(text)

    def show_record(self, m: D.RecordModel,
                    why: dict[tuple[str, str], str]) -> None:
        super().show_record(m, why)
        if self._shown is not None:
            # what can be changed comes first: in a low window it would be
            # out of sight under a long description
            col = self._page.layout()
            col.removeItem(self._notes)
            self._notes.setContentsMargins(0, 8, 0, 0)
            col.insertLayout(col.count() - 1, self._notes)

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        self._fit_head()

    def refresh(self, m: D.RecordModel,
                why: dict[tuple[str, str], str]) -> None:
        super().refresh(m, why)
        # a longer hint moves the field down that is being typed in
        QTimer.singleShot(0, self._keep_field)

    def _keep_field(self) -> None:
        at = QApplication.focusWidget()
        for card in self._settings.values():
            if at is not None and card.isAncestorOf(at):
                self._page.layout().activate()
                self._holder.layout().activate()
                self.ensureWidgetVisible(card.field, 0, 6)

    def _heading(self, col: QVBoxLayout, text: str) -> None:
        super()._heading(col, text)
        if text == tr("save.page.can_change"):
            self._title = col.itemAt(col.count() - 2).widget()
            self._low = None
            self._gaps = [(col.itemAt(col.count() - n).spacerItem(), px)
                          for n, px in ((3, 18), (1, 10))]
            self._fit_head()

    def _fit_head(self) -> None:
        """A smaller name and picture where there is little room."""
        if self._picture is None or self._name is None:
            return
        small = self.height() < 450 or self.width() < 330
        side = _Picture.SMALL if small else _Picture.SIDE
        if self._picture.width() != side:
            self._picture.setFixedSize(side, side)
            self._name.fit(small)
        low = self.height() < 330
        # not isHidden(): that is also true of one that is new
        if self._title is not None and self._low != low:
            self._low = low
            self._title.setVisible(not low)     # the cards speak for
            for gap, px in self._gaps:          # themselves
                gap.changeSize(0, px // 6 if low else px)
            self._page.layout().setContentsMargins(22, 4 if low else 16,
                                                   22, 22)
            self._page.layout().invalidate()

    def _head(self, col: QVBoxLayout, m: D.RecordModel) -> None:
        self._picture = self._name = self._title = None
        if self._shown is None:
            super()._head(col, m)
            return
        head = QHBoxLayout()
        head.setSpacing(8)
        words = QVBoxLayout()
        words.setSpacing(3)
        self._name = _Name(self._art, m.title, self._shown.colour)
        words.addWidget(self._name)
        for text, kind, px in ((self._shown.kind, "label", 14),
                               (breakable(m.internal), "dim", 12)):
            if text:
                line = label(text, kind, px, wrap=True)
                line.setContentsMargins(14, 0, 0, 0)
                words.addWidget(line)
        words.addStretch(1)
        head.addLayout(words, 1)
        self._picture = _Picture(self._art, self._pictures, m.item_key)
        self._picture.shown = self._shown
        head.addWidget(self._picture, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        self._fit_head()

    def minimumSizeHint(self) -> QSize:
        return QSize(260, 120)
