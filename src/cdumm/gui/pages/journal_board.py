"""The cards of the save editor's Journal, painted like the game's own.

Sizes, places and colours are those of the game's style sheets for a 1920 x
1080 screen; a narrow window gets fewer columns, never smaller text. Without
the game's pictures the cards are plain ones with the same words.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QAbstractButton, QLabel, QPushButton, QWidget

from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    Art,
    _draw,
    _sheet,
    game_font,
)
from cdumm.gui.pages.world_map_view import GREEN
from cdumm.i18n import tr

__all__ = ["CARD", "CATEGORY", "ENTRY", "FIXED", "GROUP", "SUB", "TILE",
           "Board", "CardButton", "Look", "Photo", "Section", "paint_card"]

#: the kinds of card, and how big each is
CATEGORY, CARD, TILE, GROUP, SUB, ENTRY = (
    "category", "card", "tile", "group", "sub", "entry")
SIZES = {CATEGORY: (210, 300), CARD: (145, 180), TILE: (176, 224),
         GROUP: (200, 248), SUB: (145, 180), ENTRY: (145, 180)}
_GAP = 8
#: how high what is below a challenge is: its button, or why it has none
_FOOT = {CARD: 32, TILE: 32}

_CARD_BG, _LOCK_BG = (
    "cd_ink_influence_questlist_bg_00", "cd_ink_influence_questlist_bg_01")
_TILE_BG, _TILE_LOCK = (
    "cd_ink_challenge_questlist_bg_00", "cd_ink_challenge_questlist_bg_01")
_GROUP_BG, _SUB_BG = (
    "cd_ink_knowledge_questlist_bg_00", "cd_ink_knowledge_questlist_bg_01")
_BRUSH = "cd_ink_challenge_questimage_mask_00"
_TICK = "cd_icon_challenge_questlist_complete_00"
_SCROLL = "cd_icon_ability_avaiable_quest"
_UNKNOWN = "cd_icon_map_quest_faction_icon_unknown"
#: the pictures that every page needs
FIXED = (_CARD_BG, _LOCK_BG, _TILE_BG, _TILE_LOCK, _GROUP_BG, _SUB_BG,
         _BRUSH, _TICK, _SCROLL, _UNKNOWN)
_INK, _BAR, _BAR_BACK = "#222325", "#ffd292", "#666666"
_LEFT, _CENTRE = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignHCenter
_MIDDLE = _CENTRE | Qt.AlignmentFlag.AlignVCenter


@dataclass(frozen=True)
class Look:
    """What a card shows."""

    kind: str
    key: int
    title: str
    #: the small line above the title
    line: str = ""
    picture: str = ""
    #: with the padlock, or the sign for what isn't known
    shut: bool = False
    done: bool = False
    #: it can be read but isn't known
    dim: bool = False
    #: what a change does to it
    tag: str = ""
    #: how much of it is done: a part, and the whole
    part: tuple[int, int] | None = None
    #: how many are open
    open: int = 0
    #: for a screen reader, after the title
    state: str = ""
    #: the button below it, or a few words on why there is none, and the
    #: whole reason
    act: str = ""
    note: str = ""
    why: str = ""


@dataclass
class Section:
    """Some cards, with one beside them or a title above them."""

    looks: list[Look]
    side: Look | None = None
    title: str = ""

    def shape(self) -> tuple:
        return (self.title, self.side and (self.side.kind, self.side.key),
                [(k.kind, k.key) for k in self.looks])


# ── painting ───────────────────────────────────────────────────────────


def _write(p: QPainter, box: QRectF, text: str, px: int, family: str,
           colour: str, align: Qt.AlignmentFlag, lines: int = 3
           ) -> tuple[bool, float]:
    """Write in a box, a little smaller and then cut off if it is too long.
    Says whether all of it fits, and how high it is."""
    wrap = Qt.TextFlag.TextWordWrap
    p.setPen(QColor(colour))
    room = QRectF(box.x(), 0, box.width(), 4000)

    def size(m: QFontMetricsF, words: str) -> QRectF:
        return m.boundingRect(room, wrap, words)
    for less in range(4):
        # what the font leaves open, like its weight, comes from the widget:
        # measure what is painted
        p.setFont(game_font(family, px - less))
        m = QFontMetricsF(p.font())
        most = min(box.height(), m.lineSpacing() * lines) + 1
        need = size(m, text)
        if need.height() <= most and need.width() <= box.width() + 1:
            p.drawText(box, align | wrap, text)
            return True, need.height()
    short = text
    while len(short) > 1 and (
            (need := size(m, short + "\u2026")).height() > most
            or need.width() > box.width() + 1):
        short = short[:-1].rstrip()
    p.drawText(box, align | wrap, short + "\u2026")
    return False, most


def _cover(p: QPainter, im: QImage | None, box: QRectF) -> None:
    """``im`` over the whole box, and past it where it is longer."""
    if im is None or im.isNull():
        return
    s = max(box.width() / im.width(), box.height() / im.height())
    _draw(p, im, box.center().x(), box.center().y(), im.width() * s,
          im.height() * s)


def _masked(w: float, h: float, ratio: float, mask: QImage | None,
            paint: Callable[[QPainter], None]) -> QImage:
    """What ``paint`` draws, where the mask is."""
    im = _sheet(w, h, ratio)
    p = QPainter(im)
    p.setRenderHints(_SMOOTH)
    paint(p)
    if mask is not None:
        p.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_DestinationIn)
        p.drawImage(QRectF(0, 0, w, h), mask.scaled(
            im.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
    p.end()
    return im


def _bar(p: QPainter, box: QRectF, part: tuple[int, int]) -> None:
    p.fillRect(box, QColor(_BAR_BACK))
    p.fillRect(QRectF(box.x(), box.y(),
                      box.width() * part[0] / max(1, part[1]), box.height()),
               QColor(_BAR))


def _tick(p: QPainter, art: Art, x: float, y: float) -> None:
    im = art.get(_TICK)
    if im is not None:
        _draw(p, im, x, y, 26, 26 * im.height() / im.width())
        return
    p.setPen(QPen(QColor("#00c410"), 3, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolyline([QPointF(x - 8, y), QPointF(x - 2, y + 6),
                    QPointF(x + 9, y - 8)])


def paint_card(p: QPainter, art: Art, k: Look, family: str) -> bool:
    """A whole card at 0, 0. Says whether its title fits."""
    w, h = SIZES[k.kind]
    if not any(art.get(n) for n in (_CARD_BG, _TILE_BG)):
        p.setPen(QPen(QColor("#4a4b50"), 1))
        p.setBrush(QColor(_INK))
        p.drawRoundedRect(QRectF(2, 2, w - 4, h - 4), 3, 3)
    paint = _photo_card if k.kind in (CATEGORY, CARD) else \
        _tile if k.kind == TILE else _entry if k.kind == ENTRY else _group
    picture = art.get(k.picture.strip()) if k.picture else None
    fits = paint(p, art, k, family, picture)
    if k.tag:
        band = QRectF(6, 4, w - 12, 19)
        p.fillRect(band, QColor(58, 50, 38, 240))
        _write(p, band, k.tag, 12, family, GOLD, _MIDDLE, 1)
    return fits


def _photo_card(p: QPainter, art: Art, k: Look, family: str,
                picture: QImage | None) -> bool:
    """A category or one of its cards: a picture behind the words."""
    w, h = SIZES[k.kind]
    whole = QRectF(0, 0, w, h)
    if k.shut:
        _draw(p, art.get(_LOCK_BG), w / 2, h / 2, w, h)
        return _write(p, QRectF(12, h - 48, w - 24, 34), k.title, 14, family,
                      DIM, _MIDDLE)[0]

    def photo(q: QPainter) -> None:
        q.fillRect(whole, QColor(_INK))
        _cover(q, picture, QRectF(0, 0, w, h if k.kind == CATEGORY
                                  else 180))
        fade = QLinearGradient(0, h * .3, 0, h * .72)
        dark = QColor(_INK)
        dark.setAlpha(0)
        fade.setColorAt(0, dark)
        dark.setAlpha(238)
        fade.setColorAt(1, dark)
        q.fillRect(whole, fade)
    p.drawImage(whole, _masked(w, h, p.device().devicePixelRatioF(),
                               art.get(_CARD_BG), photo))
    x, wide = 14.0, w - 28.0
    if k.kind == CATEGORY:
        low = h - 62.0
        if k.part:
            _bar(p, QRectF(x, h - 28, wide, 5), k.part)
            _write(p, QRectF(x, h - 56, wide, 24),
                   f"{100 * k.part[0] // max(1, k.part[1])}%", 17, family,
                   GOLD, _LEFT | Qt.AlignmentFlag.AlignVCenter)
    else:
        low = h - 40.0
        _foot(p, art, k, QRectF(x - 2, h - 37, wide + 4, 24), family)
    fits, high = _write(
        p, QRectF(x, low - 64, wide, 64), k.title,
        19 if k.kind == CATEGORY else 15, family, TEXT,
        _LEFT | Qt.AlignmentFlag.AlignBottom)
    if k.line:
        _write(p, QRectF(x, low - high - 18, wide, 17), k.line, 12, family,
               DIM, _LEFT | Qt.AlignmentFlag.AlignVCenter, 1)
    return fits


def _foot(p: QPainter, art: Art, k: Look, box: QRectF, family: str) -> None:
    """The lowest line of a card: how many are open, and finished."""
    y, across = box.center().y(), Qt.AlignmentFlag.AlignVCenter
    if k.done:
        _tick(p, art, box.x() + 13, y)
    elif k.open:
        _draw(p, art.get(_SCROLL), box.x() + 8, y, 18)
        _write(p, box.adjusted(21, 0, 0, 0), str(k.open), 14, family, TEXT,
               across | _LEFT)
    if k.part:
        _write(p, box, f"{k.part[0]:,} / {k.part[1]:,}", 14, family,
               GREEN if k.done else DIM,
               across | Qt.AlignmentFlag.AlignRight)


def _tile(p: QPainter, art: Art, k: Look, family: str,
          picture: QImage | None) -> bool:
    """A challenge: its picture in a ring, or the padlock."""
    w, h = SIZES[TILE]
    if k.shut:
        _draw(p, art.get(_TILE_LOCK), w / 2, h / 2, w, h)
        return _write(p, QRectF(16, h - 60, w - 32, 44), k.title, 14, family,
                      DIM, _MIDDLE)[0]
    _draw(p, art.get(_TILE_BG, "#cca085" if k.done else "#8b8b8b"),
          w / 2, h / 2, w, h)
    if picture is not None:
        p.drawImage(QRectF(w / 2 - 53, 26, 106, 106), _masked(
            106, 106, p.device().devicePixelRatioF(), art.get(_BRUSH),
            lambda q: _cover(q, picture, QRectF(-12, -12, 130, 130))))
    fits, _high = _write(p, QRectF(16, h - 88, w - 32, 62), k.title, 15,
                         family, TEXT, _MIDDLE)
    if k.done:
        _tick(p, art, w - 27, 27)
    elif k.part:
        _bar(p, QRectF(w * .125, h - 24, w * .75, 5), k.part)
    return fits


def _group(p: QPainter, art: Art, k: Look, family: str,
           picture: QImage | None) -> bool:
    """A group of knowledge: its sign, and how much of it is known."""
    w, h = SIZES[k.kind]
    big = k.kind == GROUP
    _draw(p, art.get(_GROUP_BG if big else _SUB_BG) or art.get(_CARD_BG),
          w / 2, h / 2, w, h)
    if k.shut:
        picture = art.get(_UNKNOWN)
    _draw(p, picture, w / 2, 84 if big else 50,
          (112 if big else 53) * (.5 if k.shut and big else 1),
          opacity=.5 if k.shut else .95)
    fits, _high = _write(
        p, QRectF(12, 146 if big else 80, w - 24, 52), k.title,
        18 if big else 15, family, DIM if k.shut else TEXT, _MIDDLE)
    if k.part:
        y = h - (24 if big else 20)
        _bar(p, QRectF(w * .14, y, w * .72, 5), k.part)
        _write(p, QRectF(0, y - 23, w, 20),
               f"{k.part[0]:,} / {k.part[1]:,}", 14, family,
               GREEN if k.done else DIM, _MIDDLE)
    return fits


def _entry(p: QPainter, art: Art, k: Look, family: str,
           picture: QImage | None) -> bool:
    """A piece of knowledge: its picture and its name."""
    w, h = SIZES[ENTRY]
    _draw(p, art.get(_CARD_BG), w / 2, h / 2, w, h)
    if picture is not None:
        s = min(108 / picture.width(), 96 / picture.height())
        _draw(p, picture, w / 2, 64, picture.width() * s,
              picture.height() * s, opacity=.35 if k.dim else 1)
    return _write(p, QRectF(11, 115, w - 22, 54), k.title, 14, family,
                  DIM if k.dim else TEXT, _MIDDLE)[0]


# ── the cards as buttons ───────────────────────────────────────────────


class CardButton(QAbstractButton):
    """A card of the board."""

    #: an arrow key was pressed on it
    moved = Signal(int)

    def __init__(self, look: Look, board: Board):
        super().__init__(board)
        self.look = look
        self._board = board
        self._made: QPixmap | None = None
        self.setFixedSize(*SIZES[look.kind])
        if look.kind == CATEGORY:           # it only heads its row
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setEnabled(False)
        else:
            self.setCheckable(look.kind in (TILE, ENTRY))
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._name()

    def _name(self) -> None:
        k = self.look
        self.setAccessibleName(", ".join(filter(None, (
            k.title, k.tag or k.state))))
        self.setAccessibleDescription(k.why)

    def show_look(self, look: Look) -> None:
        if look != self.look:
            self.look = look
            self._name()
            self.renew()

    def renew(self) -> None:
        self._made = None
        self.update()

    def paintEvent(self, _event) -> None:
        ratio = self.devicePixelRatioF()
        if self._made is None or self._made.devicePixelRatio() != ratio:
            im = _sheet(self.width(), self.height(), ratio)
            q = QPainter(im)
            q.setRenderHints(_SMOOTH)
            fits = paint_card(q, self._board.art, self.look,
                              self._board.family)
            q.end()
            self._made = QPixmap.fromImage(im)
            self.setToolTip("\n".join(filter(None, (
                "" if fits else self.look.title, self.look.why))))
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        p.drawPixmap(0, 0, self._made)
        if self.look.kind == CATEGORY:
            return
        lit = self.isChecked() or self.hasFocus()
        if lit or self.underMouse():
            p.fillRect(self.rect().adjusted(4, 4, -4, -4),
                       QColor(255, 210, 146, 22))
            p.setPen(QPen(QColor(PICKED if self.hasFocus() else GOLD),
                          2 if lit else 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2),
                              3, 3)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up,
                   Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            self.moved.emit(int(key))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._board.be_at(self)

    def nextCheckState(self) -> None:
        self.setChecked(True)


class _Foot:
    """What is below a challenge: the button that completes it or takes that
    back, or why there is none."""

    def __init__(self, card: CardButton, board: Board):
        self.card = card
        self.do, self.note = QPushButton(board), QLabel(board)
        self.do.setProperty("part", "main")
        self.do.setFont(game_font(board.family, 13))
        self.do.setCursor(Qt.CursorShape.PointingHandCursor)
        self.do.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.do.clicked.connect(lambda: board.act.emit(
            card.look.kind, card.look.key))
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setAlignment(_CENTRE)
        self.note.setProperty("part", "dim")
        self.note.setFont(game_font(board.family, 12))
        self.show()

    def show(self) -> None:
        k = self.card.look
        if not k.act and self.do.hasFocus():
            self.card.setFocus()
        self.do.setText(k.act)
        self.do.setAccessibleName(tr("save.journalui.button_for", button=k.act,
                                     name=k.title))
        self.do.setVisible(bool(k.act))
        self.note.setText(k.note)
        self.note.setToolTip(k.why)
        self.note.setVisible(bool(k.note) and not k.act)

    def place(self) -> None:
        c = self.card.geometry()
        self.do.setGeometry(c.x() + 4, c.bottom() + 2, c.width() - 8, 28)
        self.note.setGeometry(c.x() + 2, c.bottom() + 1, c.width() - 4, 30)

    def widgets(self) -> tuple[QWidget, QWidget]:
        return self.do, self.note


class Board(QWidget):
    """Cards in rows, as many beside each other as there is room for. The
    Tab key comes to one of them and to its button, the arrow keys go from
    card to card."""

    chosen = Signal(str, int)
    #: the button below a card was clicked
    act = Signal(str, int)
    #: a card has the keyboard and should be seen
    at = Signal(QWidget)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("journalBoard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.art, self.family = Art(), ""
        self.sections: list[Section] = []
        self.cards: list[CardButton] = []
        self.feet: dict[CardButton, _Foot] = {}
        self._sides: list[CardButton | None] = []
        self._titles: list[QLabel | None] = []

    def _all(self) -> Iterator[QWidget]:
        return (w for w in (*self._sides, *self._titles, *self.cards, *(
            x for f in self.feet.values() for x in f.widgets()))
            if w is not None)

    def is_at(self, w: QWidget | None) -> bool:
        return w is not None and (w in self.cards or any(
            w is f.do for f in self.feet.values()))

    def has(self, sections: list[Section]) -> bool:
        """Whether these are the cards it shows."""
        return [s.shape() for s in sections] == [
            s.shape() for s in self.sections]

    def pictures(self) -> set[str]:
        """The names of the pictures on the cards."""
        return {k.picture for s in self.sections for k in (*s.looks, s.side)
                if k is not None}

    def show_sections(self, sections: list[Section]) -> None:
        if self.has(sections):
            looks = [k for s in sections for k in s.looks]
            for b, k in zip(self.cards, looks, strict=True):
                b.show_look(k)
                if b in self.feet:
                    self.feet[b].show()
            for side, s in zip(self._sides, sections, strict=True):
                if side is not None:
                    side.show_look(s.side)
            self.sections = sections
            return
        for w in self._all():
            w.hide()
            w.deleteLater()
        self.cards, self._sides, self._titles, self.feet = [], [], [], {}
        self.sections = sections
        for s in sections:
            self._sides.append(CardButton(s.side, self) if s.side else None)
            title = None
            if s.title:
                title = QLabel(s.title, self)
                title.setTextFormat(Qt.TextFormat.PlainText)
                title.setProperty("part", "gold")
                title.setFont(game_font(self.family, 16))
            self._titles.append(title)
            for k in s.looks:
                b = CardButton(k, self)
                b.clicked.connect(lambda _on=False, b=b: self.chosen.emit(
                    b.look.kind, b.look.key))
                b.moved.connect(lambda key, b=b: self._move(b, key))
                self.cards.append(b)
                if k.kind in _FOOT:
                    self.feet[b] = _Foot(b, self)
        for w in (*self._sides, *self._titles, *self.cards):
            if w is not None:
                w.show()
        if self.cards:
            self._tab_to(self.cards[0])
        self._arrange()

    def _tab_to(self, card: CardButton) -> None:
        """Let the Tab key come to this card and to its button."""
        for b in self.cards:
            how = Qt.FocusPolicy.StrongFocus if b is card \
                else Qt.FocusPolicy.ClickFocus
            b.setFocusPolicy(how)
            if b in self.feet:
                self.feet[b].do.setFocusPolicy(how)

    def be_at(self, card: CardButton) -> None:
        self._tab_to(card)
        self.at.emit(card)

    def find(self, kind: str, key: int) -> CardButton | None:
        return next((b for b in self.cards
                     if (b.look.kind, b.look.key) == (kind, key)), None)

    def pick(self, kind: str, key: int) -> None:
        """Mark one card, the others not."""
        for b in self.cards:
            if b.isCheckable():
                b.setChecked((b.look.kind, b.look.key) == (kind, key))

    def _move(self, card: CardButton, key: int) -> None:
        i, n = self.cards.index(card), len(self.cards)
        to = {Qt.Key.Key_Left: i - 1, Qt.Key.Key_Right: i + 1,
              Qt.Key.Key_Home: 0, Qt.Key.Key_End: n - 1}.get(key, -1)
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            c, down = card.geometry(), key == Qt.Key.Key_Down
            rows = [(abs(g.top() - c.top()), abs(g.left() - c.left()), j)
                    for j, g in enumerate(b.geometry() for b in self.cards)
                    if g.top() != c.top() and (g.top() > c.top()) == down]
            to = min(rows)[2] if rows else -1
        if 0 <= to < n:
            self.cards[to].setFocus(Qt.FocusReason.OtherFocusReason)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        y, at, wide = 4, 0, max(150, self.width())
        for s, side, title in zip(self.sections, self._sides, self._titles,
                                  strict=True):
            x0 = 2
            if title is not None:
                title.setGeometry(QRect(4, y, wide - 8, 24))
                y += 30
            low = y
            if side is not None:
                side.move(x0, y)
                low = y + side.height()
                x0 += side.width() + 16
            x = x0
            tall = 0
            for b in self.cards[at:at + len(s.looks)]:
                if x > x0 and x + b.width() > wide - 2:
                    x, y = x0, y + tall + _GAP
                    tall = 0
                b.move(x, y)
                x += b.width() + _GAP
                high = b.height() + _FOOT.get(b.look.kind, 0)
                if b in self.feet:
                    self.feet[b].place()
                tall = max(tall, high)
                low = max(low, y + high)
            at += len(s.looks)
            y = low + 20
        self.setMinimumHeight(y)

    def renew(self) -> None:
        """New pictures came."""
        for b in (*self.cards, *self._sides):
            if b is not None:
                b.renew()


class Photo(QWidget):
    """The big picture of what is picked, with a brushed edge."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(180)
        self.art = Art()
        self.name = ""

    def paintEvent(self, _event) -> None:
        im = self.art.get(self.name.strip()) if self.name else None
        if im is None:
            return
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        d = min(self.width(), self.height())
        p.drawImage(QRectF((self.width() - d) / 2, 0, d, d), _masked(
            d, d, self.devicePixelRatioF(), self.art.get(_BRUSH),
            lambda q: _cover(q, im, QRectF(0, 0, d, d))))
