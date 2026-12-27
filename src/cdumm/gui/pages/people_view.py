"""The save editor's people: a list of them, somebody with the people around
them, and beside it their Trust and what it opens.

``cdumm.engine.save_people`` holds the rules, ``people_canvas`` draws the
people around somebody; :class:`PeopleView` shows a save's
:class:`~cdumm.engine.save_people.PeopleEdits` and says ``changed`` after an
edit. Whoever the player doesn't know is only a number until they ask to see
everybody; then they can be marked as met one by one. All of them can be
marked at once without that, after a question that says what it shows. It
looks like the skill trees next to it (``skill_tree_view``).
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QFontMetricsF,
    QIntValidator,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar, MessageBox

from cdumm.engine import people_links as L
from cdumm.engine import people_tables as T
from cdumm.engine import save_people as M
from cdumm.engine.mod_maker_data import BadValue, Catalog, stoppable
from cdumm.engine.save_editor import OpenSave
from cdumm.gui import look
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.mod_maker_widgets import Task
from cdumm.gui.pages.people_canvas import (
    ABOVE,
    BELOW,
    BOX,
    FACTION,
    LEFT,
    PLACE,
    RIGHT,
    STYLES,
    Face,
    Frame,
    PeopleArt,
    Portraits,
    Scene,
    TiesView,
    load_art,
    paint_bar,
    paint_face,
    paint_line,
    paint_sign,
)
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    BLOCKED,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    _end,
    game_font,
    put_in_tab_order,
    scrolling,
)
from cdumm.gui.pages.world_map_view import GREEN, _Check, _Swatch
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["PeopleView"]

_QSS = f"""
PeopleView, #peoplePanel, #peopleInner, #peopleSide, #peopleHead,
#peopleLegend {{ background: {DARK}; }}
#peopleSide {{ border-right: 1px solid #2c2d31; }}
#peoplePanel {{ border-left: 1px solid #2c2d31; }}
#peopleLegend {{ border-top: 1px solid #2c2d31; }}
#peopleBox {{ background: #1b1c20; border: 1px solid #4a4b50;
    border-radius: 3px; }}
#peopleNote {{ background: #232428; border: 1px solid #4a4b50;
    border-radius: 3px; }}
PeopleView QLabel {{ background: transparent; color: {TEXT}; }}
PeopleView QLabel[part="dim"] {{ color: {DIM}; }}
PeopleView QLabel[part="gold"] {{ color: {GOLD}; }}
PeopleView QLabel[part="good"] {{ color: {GREEN}; }}
PeopleView QLabel[part="bad"] {{ color: {BLOCKED}; }}
PeopleView QPushButton {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 10px; }}
PeopleView QPushButton:hover {{ border-color: {GOLD}; color: {GOLD}; }}
PeopleView QPushButton:focus {{ border: 1px solid {PICKED}; }}
PeopleView QPushButton:disabled {{ color: #77726f;
    border-color: #3a3a3c; background: #18191c; }}
PeopleView QPushButton[part="step"] {{ padding: 0; }}
PeopleView QPushButton[part="wide"] {{ padding: 0 5px; }}
PeopleView QPushButton[part="tab"] {{ background: transparent;
    color: #a19c98; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 0 6px; }}
PeopleView QPushButton[part="tab"]:hover {{ color: {TEXT}; }}
PeopleView QPushButton[part="tab"]:checked {{ color: {TEXT};
    border-bottom-color: {GOLD}; }}
PeopleView QPushButton[part="tab"]:focus {{ border: 1px solid {PICKED}; }}
PeopleView QPushButton[part="link"] {{ background: transparent;
    border: 1px solid transparent; text-align: left; padding: 3px 4px; }}
PeopleView QPushButton[part="link"]:hover {{ color: {GOLD}; }}
PeopleView QPushButton[part="link"]:focus {{ border: 1px solid {PICKED}; }}
PeopleView QLineEdit {{ background: #1b1c20; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 8px;
    selection-background-color: #6b4c16; }}
PeopleView QLineEdit:focus {{ border: 1px solid {PICKED}; }}
PeopleView QLineEdit:disabled {{ color: #77726f; border-color: #3a3a3c; }}
PeopleView QListView {{ background: {DARK}; border: none; outline: none; }}
PeopleView QListView QScrollBar:vertical {{ background: transparent;
    width: 10px; margin: 0; }}
PeopleView QListView QScrollBar::handle:vertical {{ background: #4a4b50;
    border-radius: 4px; min-height: 30px; margin: 1px; }}
PeopleView QListView QScrollBar::add-line:vertical,
PeopleView QListView QScrollBar::sub-line:vertical {{ height: 0; }}
"""
_NOBODY = "save.people.unknown_region"


# ── the list ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Row:
    """A line of the list."""

    #: a person's number, or the card of one of the others
    id: object
    face: Face
    about: str = ""
    #: what is looked through, in lower case
    words: str = ""


class _Model(QAbstractListModel):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.rows: list[_Row] = []

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() \
            else len(self.rows)

    def data(self, index: QModelIndex, role: int = 0) -> object:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        r = self.rows[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return r
        f = r.face
        if role == Qt.ItemDataRole.ToolTipRole:
            return f.name
        if role in (Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.AccessibleTextRole):
            return ", ".join(filter(None, (
                f.name, r.about, "" if f.trust is None
                else tr("save.people.row_trust", n=f.trust),
                tr("save.people.row_changed") if f.changed else "")))
        return None

    def fill(self, rows: list[_Row]) -> None:
        same = [r.id for r in rows] == [r.id for r in self.rows]
        if same:
            self.rows = rows
            if rows:
                self.dataChanged.emit(self.index(0), self.index(
                    len(rows) - 1))
            return
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def index_of(self, who: object) -> QModelIndex:
        return next((self.index(i) for i, r in enumerate(self.rows)
                     if r.id == who), QModelIndex())


class _Paint(QStyledItemDelegate):
    HIGH = 54

    def __init__(self, view: PeopleView):
        super().__init__(view)
        self.view = view

    def sizeHint(self, _option, _index) -> QSize:
        return QSize(120, self.HIGH)

    def paint(self, p: QPainter, option, index: QModelIndex) -> None:
        r: _Row = index.data(Qt.ItemDataRole.UserRole)
        v, f, at = self.view, r.face, QRectF(option.rect)
        p.save()
        p.setRenderHints(_SMOOTH)
        on = option.state & QStyle.StateFlag.State_Selected
        if look.on() and (on or option.state
                          & QStyle.StateFlag.State_MouseOver):
            from cdumm.gui.look import views
            views.row(p, at, bool(on))
        elif on:
            p.fillRect(at, QColor("#2c2920"))
            p.fillRect(QRectF(at.left(), at.top(), 3, at.height()),
                       QColor(PICKED))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.fillRect(at, QColor("#1f2024"))
        face = QRectF(at.left() + 9, at.top() + 6, 42, 42)
        paint_face(p, v.art, face, f, v.portraits.get(f.picture), v.family)
        p.setPen(QPen(QColor("#6d6f75"), 1, Qt.PenStyle.DashLine if f.unmet
                      else Qt.PenStyle.SolidLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(face)
        number = "" if f.trust is None else str(f.trust)
        right = at.right() - 10
        if number:
            font = game_font(v.family, 15)
            p.setFont(font)
            p.setPen(QColor(PICKED if f.changed else GOLD))
            w = QFontMetricsF(font).horizontalAdvance("100") + 4
            p.drawText(QRectF(right - w, at.top(), w, at.height()),
                       Qt.AlignmentFlag.AlignRight
                       | Qt.AlignmentFlag.AlignVCenter, number)
            right -= w + 6
        x = face.right() + 10
        for text, px, colour, y in (
                (f.name, 15, DIM if f.unmet else TEXT, 7),
                (r.about, 12, DIM, 28)):
            font = game_font(v.family, px)
            p.setFont(font)
            p.setPen(QColor(colour))
            p.drawText(QRectF(x, at.top() + y, right - x, 20),
                       Qt.AlignmentFlag.AlignVCenter,
                       # what tells people with one name apart is at its end
                       QFontMetricsF(font).elidedText(
                           text, Qt.TextElideMode.ElideMiddle
                           if text.endswith(")")
                           else Qt.TextElideMode.ElideRight, right - x))
        p.restore()


class _List(QListView):
    """The list; the arrow keys go through it."""

    chosen = Signal(object)

    def __init__(self, view: PeopleView):
        super().__init__()
        self.rows = _Model(self)
        self.setModel(self.rows)
        self.setItemDelegate(_Paint(view))
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName(tr("save.people.list_people"))
        self.setMinimumHeight(3 * _Paint.HIGH // 2)
        self._quiet = False

    def currentChanged(self, new: QModelIndex, old: QModelIndex) -> None:
        super().currentChanged(new, old)
        if new.isValid() and not self._quiet:
            self.chosen.emit(new.data(Qt.ItemDataRole.UserRole).id)

    def show_rows(self, rows: list[_Row], who: object) -> None:
        self._quiet = True
        try:
            other = [r.id for r in rows] != [r.id for r in self.rows.rows]
            self.rows.fill(rows)
            at = self.rows.index_of(who)
            if at != self.currentIndex():
                self.setCurrentIndex(at)
                if at.isValid():
                    self.scrollTo(at)
            if other and not at.isValid():
                self.scrollToTop()
        finally:
            self._quiet = False


# ── the panel's pieces ─────────────────────────────────────────────────


class _Bar(QWidget):
    """A Trust as a bar with the game's steps written under it."""

    def __init__(self):
        super().__init__()
        self.value, self.changed, self.family = 0, False, ""
        self.setFixedHeight(28)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        paint_bar(p, QRectF(1, 2, self.width() - 2, 9), self.value,
                  self.changed)
        p.setPen(QColor(DIM))
        p.setFont(game_font(self.family, 11))
        for n, how in ((0, Qt.AlignmentFlag.AlignLeft),
                       (50, Qt.AlignmentFlag.AlignHCenter),
                       (100, Qt.AlignmentFlag.AlignRight)):
            p.drawText(QRectF(0, 12, self.width(), 16),
                       how | Qt.AlignmentFlag.AlignVCenter, str(n))
        p.end()


class _Number(QLineEdit):
    """A box for a number that says when the keyboard goes elsewhere, also
    with nothing in it: Qt's own signal doesn't come then."""

    left = Signal()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.left.emit()


class _MetBox(QFrame):
    """Somebody the save doesn't know: a button to mark them as met or to
    take that back, or why there is none."""

    def __init__(self, view: PeopleView, key: int):
        super().__init__()
        self.setObjectName("peopleBox")
        self.view, self.key = view, key
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 9, 12, 11)
        col.setSpacing(6)
        self.title = view._label("", 16, "gold")
        self.button = view._button("", "", 14, 32)
        self.button.clicked.connect(self._click)
        self.about = view._label("", 13, "dim")
        for w in (self.title, self.button, self.about):
            col.addWidget(w)

    def show_met(self) -> None:
        e, key = self.view.edits, self.key
        marked, known = e.is_marked(key), e.is_known(key)
        r = e.rule(key)
        why = "" if known else r.why
        self.title.setText(tr(
            "save.people.met_marked" if marked
            else "save.people.met_known" if known
            else "save.people.met_not_yet"))
        self.button.setText(tr("save.people.unmark" if marked
                               else "save.people.mark"))
        self.button.setAccessibleName(tr(
            "save.people.unmark_person" if marked
            else "save.people.mark_person",
            name=e.book.people[key].title))
        if (why or known and not marked) and self.button.hasFocus():
            self.view.list.setFocus()
        self.button.setVisible(marked or not known and not why)
        self.about.setText(why or (
            tr("save.people.met_unsaved") if marked else
            tr("save.people.met_in_journal") if known else
            " ".join(filter(None, (
                r.warn, tr("save.people.met_adds"),
                *e.side_effects([key]))))))
        self.setAccessibleName(self.title.text())

    def _click(self) -> None:
        e = self.view.edits
        self.view._do(lambda: (e.unmark if e.is_marked(self.key)
                               else e.mark)(self.key))


class _TrustBox(QFrame):
    """The Trust with one character, and the ways to change it."""

    def __init__(self, view: PeopleView, card: str):
        super().__init__()
        self.setObjectName("peopleBox")
        self.view, self.card = view, card
        #: the Trust before something was typed, None when nothing is
        self._before: int | None = None
        self._label, self._button = view._label, view._button
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 9, 12, 11)
        col.setSpacing(6)
        top = QHBoxLayout()
        self.title = self._label(tr("save.people.trust"), 16, "gold")
        top.addWidget(self.title, 1)
        self.was = self._label("", 13, "dim")
        self.was.setWordWrap(False)
        top.addWidget(self.was)
        col.addLayout(top)
        line = QHBoxLayout()
        line.setSpacing(6)
        self.less = self._button("\u2212", "step", 18, 32)
        self.more = self._button("+", "step", 18, 32)
        for b, by, name in ((self.less, -5, "save.people.five_less"),
                            (self.more, 5, "save.people.five_more")):
            b.setFixedWidth(34)
            b.setAccessibleName(tr(name))
            b.setToolTip(tr(name))
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _c=False, by=by: self._step(by))
        self.number = _Number()
        self.number.setFixedSize(58, 32)
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.number.setValidator(QIntValidator(0, 9999, self))
        self.number.setAccessibleName(
            tr("save.people.trust_box", low=M.LOW, high=M.HIGH))
        self.number.setFont(game_font(view.family, 17))
        self.number.textEdited.connect(self._typing)
        self.number.editingFinished.connect(self._typed)
        self.number.left.connect(self._typed)
        for w in (self.less, self.number, self.more):
            line.addWidget(w)
        line.addStretch(1)
        col.addLayout(line)
        line = QHBoxLayout()
        line.setSpacing(6)
        self.quick: dict[int, QPushButton] = {}
        for n in (M.LOW, T.SOME, M.SAFE, M.HIGH):
            b = self.quick[n] = self._button(str(n), "step", 14, 32)
            b.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Fixed)
            b.setAccessibleName(tr("save.people.set_to", n=n))
            b.setToolTip(tr({
                M.LOW: "save.people.tip_low",
                T.SOME: "save.people.tip_some",
                M.SAFE: "save.people.tip_safe",
                M.HIGH: "save.people.tip_high"}[n]))
            b.clicked.connect(lambda _c=False, n=n: self._set(n))
            line.addWidget(b)
        col.addLayout(line)
        self.bar = _Bar()
        self.bar.family = view.family
        col.addWidget(self.bar)
        self.why = self._label("", 13, "bad")
        col.addWidget(self.why)
        self.new = self._label(
            tr("save.people.trust_new"), 13, "dim")
        col.addWidget(self.new)
        self.gift = self._label("", 13, "dim")
        col.addWidget(self.gift)

    def show_trust(self, t: M.Trust, title: str) -> None:
        shut = bool(t.why)
        for b in (self.less, self.more, self.number, *self.quick.values()):
            if shut and b.hasFocus():
                self.view.list.setFocus()
            b.setVisible(t.character.trust)
            b.setEnabled(not shut)
        self.bar.setVisible(t.character.trust)
        self.title.setText(title)
        self.was.setText(tr("save.people.was", n=t.original)
                         if t.changed else "")
        if self._before is not None and self._meant(
                self.number.text(), t) != t.value:
            self._before = None             # it was undone meanwhile
        if self._before is None:            # else it is being typed
            self.number.setText(str(t.value))
        self.bar.value, self.bar.changed = t.value, t.changed
        self.bar.update()
        if not shut:
            self.less.setEnabled(t.value > M.LOW)
            self.more.setEnabled(t.value < t.top)
            for n, b in self.quick.items():
                b.setEnabled(n <= t.top)
        self.why.setText(t.why)
        self.why.setVisible(shut)
        self.why.setProperty("part", "bad" if t.character.trust else "dim")
        self.new.setVisible(not shut and not t.recorded)
        self.gift.setText("" if shut else _gift_text(t))
        self.gift.setVisible(bool(self.gift.text()))
        self.setAccessibleName(title)

    def _step(self, by: int) -> None:
        t = self.view.edits.trust(self.card)
        self._set(max(M.LOW, min(t.top, t.value + by)))
        # a button that is off gives the focus to whoever comes next
        if not (self.less.isEnabled() and self.more.isEnabled()):
            self.number.setFocus()

    def _set(self, value: int) -> None:
        self._before = None
        self.view._do(lambda: self.view.edits.set(self.card, value))

    def _typing(self, text: str) -> None:
        """Take a number while it is typed. With one that doesn't fit, or
        none, it is as it was before, and :meth:`_typed` says why."""
        t = self.view.edits.trust(self.card)
        if self._before is None:
            self._before = t.value
        value = self._meant(text, t)
        if value != t.value:
            self.view._do(lambda: self.view.edits.set(self.card, value))

    def _meant(self, text: str, t: M.Trust) -> int:
        fits = text.isdecimal() and M.LOW <= int(text) <= t.top
        return int(text) if fits else self._before

    def _typed(self) -> None:
        """The typing is over."""
        self._before = None
        if self.view.edits is None or self not in self.view._boxes:
            return                          # somebody else is shown by now
        text = self.number.text().strip()
        value = self.view.edits.trust(self.card).value
        if text.isdecimal() and int(text) != value:
            self._set(int(text))
        else:
            self.number.setText(str(value))


def _gift_text(t: M.Trust) -> str:
    """What there is to know about the thank-you gift, "" without one."""
    if t.given is None:
        return ""
    if t.given:
        return tr("save.people.gift_given")
    c = t.character
    what = tr("save.people.gift_named", n=M.HIGH, gift=c.gives) \
        if c.gives else tr("save.people.gift_some", n=M.HIGH)
    if t.original >= M.HIGH:
        more = tr("save.people.gift_unseen")
    elif t.top < M.HIGH:
        more = tr("save.people.gift_only" if c.gives
                  else "save.people.gift_only_some", top=t.top)
    else:
        more = tr("save.people.gift_untried", n=M.SAFE)
    return f"{what} {more}"


# ── the view ───────────────────────────────────────────────────────────


class PeopleView(QWidget):
    """The people of a save, and their Trust."""

    #: a change was made: whoever hears it calls :meth:`refresh`
    changed = Signal()
    #: why something can't be done, or "" once something could
    said = Signal(str)
    #: what was done, when there is more to say than the list shows
    told = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_QSS)
        self._doc: OpenSave | None = None
        self.edits: M.PeopleEdits | None = None
        self._catalog: Catalog | None = None
        self.art: PeopleArt | None = None
        self._art_of: Catalog | None = None
        self.portraits = Portraits(self)
        self.family = ""
        self._tasks: list[Task] = []
        self._closed = False
        #: another part of the save editor reads the game's files first
        self.waits = False
        self._goal = ""                     # to be shown once it is loaded
        #: who is shown: a person's number or the card of one of the others
        self._who: object = None
        self._back: list[object] = []
        self._boxes: list[_TrustBox] = []
        self._met: _MetBox | None = None
        self._built: tuple = ()             # what the panel was made for
        self._labels: list[tuple[QLabel, int]] = []
        self._build()
        self.portraits.arrived.connect(self._arrived)
        self.destroyed.connect(
            lambda *_a, t=self._tasks, p=self.portraits: _end_both(t, p))

    # -- building -------------------------------------------------------

    def _label(self, text: str, px: int, part: str = "") -> QLabel:
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setWordWrap(True)
        out.setProperty("part", part)
        out.setFont(game_font(self.family, px))
        self._labels.append((out, px))
        return out

    def _button(self, text: str, part: str, px: int, height: int
                ) -> QPushButton:
        out = QPushButton(text)
        out.setProperty("part", part)
        out.setProperty("px", px)
        out.setFont(game_font(self.family, px))
        out.setFixedHeight(height)
        out.setCursor(Qt.CursorShape.PointingHandCursor)
        return out

    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self._pages = QStackedWidget()
        col.addWidget(self._pages)
        wait = QWidget()
        inside = QVBoxLayout(wait)
        inside.addStretch(1)
        self._wait_text = Wrapped()
        self._wait_text.setWordWrap(True)
        self._wait_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inside.addWidget(self._wait_text)
        self._wait_bar = IndeterminateProgressBar(start=False)
        self._wait_bar.setFixedWidth(240)
        self._wait_bar.setAccessibleName(tr("save.people.loading"))
        inside.addWidget(self._wait_bar, 0, Qt.AlignmentFlag.AlignCenter)
        inside.addStretch(1)
        self._pages.addWidget(wait)
        main = QWidget()
        self._pages.addWidget(main)
        row = QHBoxLayout(main)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._build_side())
        row.addWidget(self._build_middle(), 1)
        row.addWidget(self._build_panel())

    def _build_side(self) -> QWidget:
        self._side = side = QFrame()
        side.setObjectName("peopleSide")
        col = QVBoxLayout(side)
        col.setContentsMargins(0, 8, 1, 8)
        col.setSpacing(6)
        top = QVBoxLayout()
        top.setContentsMargins(10, 0, 10, 0)
        top.setSpacing(6)
        col.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText(
            tr("save.people.search_hint"))
        self.search.setToolTip(tr("save.people.search_hint"))
        self.search.setAccessibleName(tr("save.people.search"))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(32)
        self.search.textChanged.connect(lambda: self._fill_list())
        self.search.returnPressed.connect(self._take_first)
        top.addWidget(self.search)
        tabs = QHBoxLayout()
        tabs.setSpacing(4)
        self._tab_group = QButtonGroup(self)
        self._people_tab = self._button(
            tr("save.people.tab_people"), "tab", 14, 30)
        self._others_tab = self._button(
            tr("save.people.tab_others"), "tab", 14, 30)
        self._others_tab.setToolTip(tr("save.people.tab_others_tip"))
        for b in (self._people_tab, self._others_tab):
            b.setCheckable(True)
            b.clicked.connect(lambda: self._fill_list())
            self._tab_group.addButton(b)
            tabs.addWidget(b, 1)
        self._people_tab.setChecked(True)
        top.addLayout(tabs)
        self.list = _List(self)
        self.list.chosen.connect(self.show_person)
        col.addWidget(self.list, 1)
        low = QVBoxLayout()
        low.setContentsMargins(10, 2, 10, 0)
        low.setSpacing(4)
        self._found = self._label("", 12, "dim")
        low.addWidget(self._found)
        self.everybody = _Check(13)
        self.everybody.setText(tr("save.people.show_unknown"))
        self.everybody.clicked.connect(self._on_everybody)
        low.addWidget(self.everybody)
        self.meet_all = self._button(
            tr("save.people.mark_all"), "wide", 13, 30)
        self.meet_all.clicked.connect(self._meet_everybody)
        low.addSpacing(2)
        low.addWidget(self.meet_all)
        self._trust_line = line = QHBoxLayout()
        line.setSpacing(6)
        self.trust_all = {
            n: self._button(tr(key), "wide", 13, 30)
            for n, key in ((M.HIGH, "save.people.max_all"),
                           (M.LOW, "save.people.none_all"))}
        for n, b in self.trust_all.items():
            b.setSizePolicy(QSizePolicy.Policy.MinimumExpanding,
                            QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _c=False, n=n: self._trust_everybody(n))
            line.addWidget(b)
        low.addLayout(line)
        col.addLayout(low)
        return side

    def _build_middle(self) -> QWidget:
        w = QWidget()
        col = QVBoxLayout(w)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QFrame()
        head.setObjectName("peopleHead")
        line = QHBoxLayout(head)
        line.setContentsMargins(12, 7, 12, 5)
        line.setSpacing(10)
        self._back_button = self._button(
            tr("save.people.back"), "", 13, 28)
        self._back_button.setAccessibleName(
            tr("save.people.back_long"))
        self._back_button.clicked.connect(self._go_back)
        line.addWidget(self._back_button)
        self._head = self._label("", 17)
        line.addWidget(self._head, 1)
        col.addWidget(head)
        self.canvas = TiesView()
        self.canvas.picked.connect(self.show_person)
        self._ties_scroll = scrolling(
            tr("save.people.around_area"), self.canvas)
        self.canvas.card_focused.connect(
            lambda c: self._ties_scroll.ensureWidgetVisible(c, 20, 30))
        col.addWidget(self._ties_scroll, 1)
        self._legend = _Legend(self)
        col.addWidget(self._legend)
        return w

    def _build_panel(self) -> QWidget:
        self._panel = panel = QFrame()
        panel.setObjectName("peoplePanel")
        col = QVBoxLayout(panel)
        col.setContentsMargins(14, 10, 6, 0)
        inner = QWidget()
        inner.setObjectName("peopleInner")
        self._panel_col = QVBoxLayout(inner)
        self._panel_col.setContentsMargins(0, 0, 12, 14)
        self._panel_col.setSpacing(4)
        self._scroll = scrolling(tr("save.people.panel_area"), inner)
        col.addWidget(self._scroll, 1)
        return panel

    # -- sizes ----------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        w = self.width()
        self._side.setFixedWidth(max(206, min(300, w * 21 // 100)))
        self._panel.setFixedWidth(max(286, min(410, w * 27 // 100)))
        self._side.parentWidget().layout().activate()
        self._panel.layout().activate()
        self._fit()

    def _fit(self) -> None:
        """Labels that wrap say how high they are only for a width."""
        room = self._side.width() - 21      # what _build_side leaves inside
        tabs = self._people_tab, self._others_tab
        for px in range(tabs[0].property("px"), 10, -1):
            for b in tabs:                  # long words with big counts
                b.setFont(game_font(self.family, px))
            if sum(b.sizeHint().width() for b in tabs) + 4 <= room:
                break
        both = sum(b.sizeHint().width() for b in self.trust_all.values())
        beside = both + self._trust_line.spacing() <= room
        self._trust_line.setDirection(
            QBoxLayout.Direction.LeftToRight if beside
            else QBoxLayout.Direction.TopToBottom)
        self.list.setMinimumHeight(         # the second row needs the room
            3 * _Paint.HIGH // 2 if beside else _Paint.HIGH)
        self._side.setMinimumHeight(
            self._side.layout().minimumHeightForWidth(self._side.width()))
        self._scroll.widget().setMinimumHeight(
            self._panel_col.totalHeightForWidth(
                self._scroll.viewport().width()))

    # -- loading --------------------------------------------------------

    @property
    def loading(self) -> Task | None:
        """The worker, while it reads."""
        return self._tasks[0] if self._tasks else None

    def show_people(self, doc: OpenSave | None, catalog: Catalog | None
                    ) -> None:
        """A save's people, or that there are none to show."""
        if doc is not self._doc:
            self.edits = None
        self._doc, self._catalog = doc, catalog
        if catalog is None or doc is None:
            self._wait(tr("save.people.no_game"), False)
            return
        if self.edits is not None and self._art_of is catalog:
            self._show_all()
            return
        art = self.art if self._art_of is catalog else None
        text = tr("save.people.reading_save" if art is not None
                  else "save.people.reading_game")
        if art is None and self.waits:
            text += "\n\n" + tr("save.people.reading_after")
        self._wait(text, True)
        if self._tasks or self._closed:
            return

        def work(task: Task) -> tuple:
            edits = doc.open_people(task.cancelled)
            with stoppable(task.cancelled):
                return doc, catalog, edits, art or (
                    load_art(catalog) if edits is not None else None)
        task = Task(work, self)
        self._tasks.append(task)
        task.finished.connect(self._loaded)
        task.start()

    def forget(self) -> None:
        """Another save is opened: nobody is picked, and who the player
        hasn't met is hidden again. Not for the same save after it was
        written."""
        self._doc = self.edits = self._who = None
        self._goal, self._back = "", []
        self.everybody.setChecked(False)
        self._people_tab.setChecked(True)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)

    def _wait(self, text: str, busy: bool) -> None:
        self._wait_text.setText(text)
        self._wait_text.setFont(game_font(self.family, 17))
        self._wait_bar.setVisible(busy)
        if busy:
            self._wait_bar.start()
        else:
            self._wait_bar.stop()
        self._pages.setCurrentIndex(0)

    def _loaded(self) -> None:
        if not self._tasks or not self._tasks[0].isFinished():
            return
        task = self._tasks.pop()
        if self._closed:
            return
        if task.cancelled():            # CDUMM stays open after all
            self.show_people(self._doc, self._catalog)
            return
        self._wait_bar.stop()
        doc, catalog, edits = self._doc, self._catalog, None
        if task.error is not None:
            # not its text, which can hold a path
            logger.warning("save people: not shown: %s",
                           type(task.error).__name__)
        else:
            doc, catalog, edits, art = task.result
            if edits is not None and catalog is self._catalog:
                self._use_art(art, catalog)
        task.deleteLater()
        if doc is not self._doc or catalog is not self._catalog:
            self.show_people(self._doc, self._catalog)  # another one by now
            return
        if edits is None:
            self._wait(tr("save.people.not_read"), False)
            return
        self.edits = edits
        self._show_all()

    def _use_art(self, art: PeopleArt, catalog: Catalog) -> None:
        """Dress everything in the game's art and font."""
        if art is self.art:
            return
        self.art, self._art_of = art, catalog
        if art.font:
            number = QFontDatabase.addApplicationFontFromData(art.font)
            families = QFontDatabase.applicationFontFamilies(number) \
                if number >= 0 else []
            self.family = families[0] if families else ""
        art.font = None
        self.portraits.use(art.source)
        self.canvas.use(art, self.family, self.portraits)
        self._built = ()
        for b in self.findChildren(QPushButton):
            if b.property("px"):
                b.setFont(game_font(self.family, b.property("px")))
        for lb, px in self._labels:
            lb.setFont(game_font(self.family, px))
        for e in self.findChildren(QLineEdit):
            e.setFont(game_font(self.family, 14))
        self.everybody.family = self.family
        self.everybody.updateGeometry()
        self._legend.update()

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the threads; the view is going away."""
        self._closed = True
        return _end_both(self._tasks, self.portraits, timeout_ms)

    def _arrived(self, _name: str) -> None:
        self.list.viewport().update()
        self.canvas.update()

    # -- showing --------------------------------------------------------

    def _show_all(self) -> None:
        self._pages.setCurrentIndex(1)
        if isinstance(self._who, str) and self._who not in {
                t.card for t in self.edits.others()} \
                or isinstance(self._who, int) and not self._may_show(
                    self._who):
            self._who = None
        self._back = [w for w in self._back if isinstance(w, int)
                      and self._may_show(w)]
        self.refresh()
        goal, self._goal = self._goal, ""
        if goal:
            self.go_to(goal)

    def _may_show(self, key: int) -> bool:
        return key in self.edits.book.people and (
            self.everybody.isChecked() or self.edits.is_known(key))

    def _face(self, key: int, words: str = "") -> Face:
        e, p = self.edits, self.edits.book.people[key]
        trust = [e.trust(c) for c in e.cards(key)]
        trust = [t for t in trust if t.character.trust]
        return Face(
            key, p.title, p.picture,
            max(t.value for t in trust) if trust else None,
            any(t.changed for t in trust) or e.is_marked(p.key), bool(trust) and all(
                t.why for t in trust), not e.is_known(key), words)

    def _other(self, t: M.Trust) -> Face:
        return Face(t.card, t.name, "",
                    t.value if t.character.trust else None, t.changed,
                    bool(t.why))

    def _where(self, p: T.Person) -> str:
        return p.place or p.region or tr(_NOBODY)

    def _rows(self) -> list[_Row]:
        """Every line of the open list."""
        e = self.edits
        if self._others_tab.isChecked():
            return [_Row(t.card, self._other(t), ", ".join(filter(None, (
                t.why and tr("save.people.row_locked"),
                t.character.place))) or tr(
                    "save.people.row_crowd" if not t.character.unique
                    else "save.people.row_not_listed"),
                f"{t.name} {t.character.place}".casefold())
                for t in e.others()]
        out, everybody = [], self.everybody.isChecked()
        for p in e.people(everybody):
            factions = [e.book.factions[f].name
                        for f in e.factions(p.key, everybody)]
            faction = factions[0] if factions else ""
            what = p.shop or p.group or faction
            out.append(_Row(
                p.key, self._face(p.key),
                tr("save.people.row_unmet") if not e.is_known(p.key)
                else tr("save.people.row_unsaved")
                if e.is_marked(p.key) else ", ".join(
                    dict.fromkeys(filter(None, (what, self._where(p))))),
                " ".join((p.title, p.place, p.region, p.shop, p.group,
                          *factions)).casefold()))
        return out

    def _fill_list(self) -> None:
        if self.edits is None:
            return
        e, others = self.edits, self._others_tab.isChecked()
        rows = self._rows()
        words = self.search.text().casefold().split()
        fit = [r for r in rows if all(w in r.words for w in words)]
        # those whose name begins with it come first
        if words:
            fit.sort(key=lambda r: not r.face.name.casefold().startswith(
                words[0]))
        self.list.setAccessibleName(tr(
            "save.people.list_others" if others
            else "save.people.list_people"))
        self.list.show_rows(fit, self._who)
        shown = len(e.people(self.everybody.isChecked()))
        self._people_tab.setText(
            tr("save.people.tab_people_count", n=f"{shown:,}"))
        self._others_tab.setText(
            tr("save.people.tab_others_count", n=f"{len(e.others()):,}"))
        unknown = 0 if others else e.unknown()
        keys, left = e.to_mark() if unknown else ((), ())
        can = bool(keys)
        one = can or any(alone for _n, _why, alone in left)
        self._found.setText(" ".join(filter(None, (
            tr("save.people.no_match") if words and not fit else
            tr("save.people.others_none")
            if others and not rows
            else tr("save.people.others_met") if others else "",
            trn("save.people.unknown", unknown) if unknown else "",
            "" if not unknown else tr(
                "save.people.pick_to_mark"
                if self.everybody.isChecked() and one else
                "save.people.pick_to_see"
                if self.everybody.isChecked() else
                "save.people.tick_to_mark" if one
                else "save.people.tick_to_see")))))
        self._found.setVisible(bool(self._found.text()))
        if not can and self.meet_all.hasFocus():
            self.list.setFocus()
        self.meet_all.setVisible(not others)
        self.meet_all.setText(tr("save.people.mark_all_none" if not can
                                 else "save.people.mark_all"))
        self.meet_all.setEnabled(can)
        why = "" if can else tr("save.people.all_known") \
            if not unknown else " ".join((
                tr("save.people.nobody_left"), self._not_marked(left),
                tr("save.people.nobody_left_see")))
        self.meet_all.setToolTip(why or tr("save.people.mark_all_tip"))
        self.meet_all.setAccessibleDescription(why)
        self._fit()                         # its texts may be longer now

    @staticmethod
    def _not_marked(left: Sequence[tuple[int, str, bool]]) -> str:
        """Why the others can't be, the most common reasons first."""
        rest = sum(n for n, _why, _alone in left[3:])
        said = [tr("save.people.not_marked_why", n=f"{n:,}", why=why)
                for n, why, _alone in left[:3]]
        if rest:
            said.append(trn("save.people.not_marked_rest", rest))
        return tr("save.people.not_marked", reasons="; ".join(said))

    def _leave_panel(self) -> None:
        """The panel is made anew for somebody else: the keyboard goes to
        the list, not to whatever button comes next."""
        if self._panel.isAncestorOf(QApplication.focusWidget()):
            self.list.setFocus()

    def refresh(self) -> None:
        """Bring everything in step with the changes."""
        if self.edits is None:
            return
        if isinstance(self._who, int) and not self._may_show(self._who):
            self._who = None                # they aren't marked any more
            self._back = [w for w in self._back if isinstance(w, str)
                          or self._may_show(w)]
            self._leave_panel()
        self._fill_list()
        if self._who is None:
            first = self.edits.people()
            # who has something to do with others shows best what this is
            best = next((p.key for p in first if any(
                self.edits.can_tell(t) for t in self.edits.ties(p.key))
                and self.edits.cards(p.key)), None)
            self._who = best if best is not None else (
                first[0].key if first else None)
            self._fill_list()
        self._show_all_trust()
        self._show_who()

    def _show_all_trust(self) -> None:
        """Whether everybody's Trust can go up or down."""
        e = self.edits
        for n, b in self.trust_all.items():
            why = e.why or (
                "" if e.can_set_all(n) else
                tr("save.people.max_all_none" if n == M.HIGH
                   else "save.people.none_all_none"))
            if why and b.hasFocus():
                self.list.setFocus()
            b.setEnabled(not why)
            b.setToolTip(why or (
                tr("save.people.max_all_tip", safe=M.SAFE, n=n)
                if n == M.HIGH else tr("save.people.none_all_tip", n=n)))
            b.setAccessibleDescription(why)

    def show_person(self, who: object) -> None:
        """Put somebody in the middle."""
        if who is None or who == self._who or self.edits is None:
            return
        if self._who is not None:
            self._back = [*self._back[-29:], self._who]
        self._who = who
        tab = self._others_tab if isinstance(who, str) else self._people_tab
        if not tab.isChecked():
            tab.setChecked(True)
        if isinstance(who, int) and not self.list.rows.index_of(
                who).isValid():
            self.search.clear()
        self._fill_list()
        self._leave_panel()
        self._show_who()
        self._ties_scroll.verticalScrollBar().setValue(0)
        self._scroll.verticalScrollBar().setValue(0)

    def _go_back(self) -> None:
        if self._back:
            who, self._who = self._back.pop(), None
            back = self._back
            self.show_person(who)
            self._back = back
            self._back_button.setEnabled(bool(back))

    def _take_first(self) -> None:
        if self.list.rows.rows:
            self.list.setCurrentIndex(self.list.rows.index(0))
            self.list.setFocus()

    def _on_everybody(self) -> None:
        if not self.everybody.isChecked() and isinstance(self._who, int) \
                and not self.edits.is_known(self._who):
            self._who = None
        self._back = [w for w in self._back if isinstance(w, str)
                      or self._may_show(w)]
        self._built = ()
        self.refresh()

    def _show_who(self) -> None:
        self._back_button.setEnabled(bool(self._back))
        if self._who is None:
            self._head.setText(tr("save.people.nobody"))
            self.canvas.show_scene(None)
            self._clear_panel()
            self._panel_col.addWidget(self._label(
                tr("save.people.nobody_known"), 14, "dim"))
            self._panel_col.addStretch(1)
            self._built = ()
            return
        scene = self._scene()
        self._head.setText(
            tr("save.people.head_around", name=scene.middle.name)
            if scene.frames else scene.middle.name)
        self.canvas.show_scene(scene)
        self._show_panel()

    # -- the people around somebody --------------------------------------

    def _scene(self) -> Scene:
        e, who = self.edits, self._who
        if isinstance(who, str):
            return Scene(self._other(e.trust(who)), notes=(
                tr("save.people.others_note"),))
        everybody = self.everybody.isChecked()
        me, name = e.book.people[who], e.book.people
        groups: dict[tuple[str, str], dict[int, Face]] = {}
        unknown: set[int] = set()
        locked = 0

        def put(where: str, kind: str, key: int, words: str) -> None:
            if not self._may_show(key):
                unknown.add(key)
                return
            groups.setdefault((where, kind), {}).setdefault(
                key, self._face(key, words))

        for t in e.ties(who):
            other = t.b if t.a == who else t.a
            if t.dlc and not e.dlc.open:
                locked += everybody or e.can_tell(t)
                continue
            if t.told_by and not (everybody or e.can_tell(t)):
                continue
            put(ABOVE if t.above and other == t.a else BELOW if t.above
                else RIGHT if t.kind == L.RIVAL else LEFT, t.kind, other,
                self._words(t))
        near = {k for faces in groups.values() for k in faces}
        frames, titles = [], {
            (ABOVE, L.SERVES): "save.people.frame_above",
            (BELOW, L.SERVES): "save.people.frame_below",
            (ABOVE, L.FAMILY): "save.people.frame_parents",
            (BELOW, L.FAMILY): "save.people.frame_children",
            (LEFT, L.FAMILY): "save.people.frame_family",
            (LEFT, L.LOVE): "save.people.frame_love",
            (LEFT, L.FRIEND): "save.people.frame_friends",
            (LEFT, L.KNOWN): "save.people.frame_known",
            (RIGHT, L.RIVAL): "save.people.frame_rivals",
            (ABOVE, FACTION): "save.people.frame_leads"}
        boxes = []
        for f in e.factions(who, everybody):
            faction, leader = e.book.factions[f], e.leader(f, everybody)
            mates = [k for k in e.mates(f) if k != who]
            if leader == who:
                for k in mates:
                    if k not in near:
                        put(BELOW, FACTION, k,
                            tr("save.people.leads_faction",
                               name=name[who].name, faction=faction.name))
                continue
            if leader and leader not in near:
                put(ABOVE, FACTION, leader,
                    tr("save.people.leads_faction",
                       name=name[leader].name, faction=faction.name))
            rest = [k for k in mates if k != leader
                    and k not in near]
            if rest:
                boxes.append((
                    FACTION, tr("save.people.also_faction",
                                faction=faction.name),
                    tr("save.people.also_faction_said", faction=faction.name),
                    rest, tr("save.people.also_faction_note",
                             name=me.name)))
        if me.place:
            rest = [p.key for p in name.values() if p.place == me.place
                    and p.key != who and p.key not in near
                    and not set(p.factions) & set(me.factions)]
            if rest:
                boxes.append((
                    PLACE, tr("save.people.also_place", place=me.place),
                    tr("save.people.also_place_said", place=me.place),
                    rest, tr("save.people.also_place_note")))
        order = {k: i for i, k in enumerate((
            L.FAMILY, L.LOVE, L.SERVES, FACTION, L.FRIEND, L.KNOWN,
            L.RIVAL))}
        for (where, kind), faces in sorted(
                groups.items(), key=lambda g: order[g[0][1]]):
            title = tr(titles.get((where, kind), "save.people.frame_led"))
            if kind == L.RIVAL and len(faces) > 1:
                title = tr("save.people.frame_rivals_count", n=len(faces))
            frames.append(Frame(where, kind, title, _by_name(
                faces.values())))
        for kind, title, said, keys, note in boxes:
            faces = [self._face(k, said) for k in keys
                     if self._may_show(k)]
            unknown.update(k for k in keys if not self._may_show(k))
            if faces:
                frames.append(Frame(BOX, kind, title, _by_name(faces), note))
        notes = []
        if unknown:
            notes.append(trn("save.people.unknown_around", len(unknown)))
        if locked:
            only = trn("save.people.locked_ties", locked,
                       dlc=e.dlc.name)
            notes.append(f"{only} {e.dlc.why}")
        if not frames and not notes:
            notes.append(tr("save.people.no_ties"))
        return Scene(self._face(who), tuple(frames), tuple(notes))

    def _words(self, t: L.Tie) -> str:
        names = self.edits.book.people
        said = tr(t.words, a=names[t.a].name, b=names[t.b].name)
        return said if t.sure else " ".join((
            said, tr("save.people.tie_unsure")))

    # -- the panel ------------------------------------------------------

    def _empty(self, inside: QWidget, col: QVBoxLayout) -> None:
        """Take everything out of a part of the panel."""
        self._labels = [(lb, px) for lb, px in self._labels
                        if not inside.isAncestorOf(lb)]
        while (item := col.takeAt(0)) is not None:
            if (w := item.widget()) is not None:
                w.hide()
                w.deleteLater()

    def _clear_panel(self) -> None:
        self._boxes, self._met = [], None
        self._empty(self._scroll.widget(), self._panel_col)

    def _show_panel(self) -> None:
        """The panel about who is in the middle. It is made anew for
        somebody else; else only its numbers change."""
        e, who = self.edits, self._who
        cards = [who] if isinstance(who, str) else e.cards(who)
        opens = [o for c in cards for o in e.opens(
            c, self.everybody.isChecked())]
        state = (id(e), who, tuple(cards), tuple(
            (o.ware, o.words, o.holds) for o in opens))
        if state != self._built:
            same = self._built[:3] == state[:3]
            at = self._scroll.verticalScrollBar().value() if same else 0
            if not same:
                self._make_panel(cards)
            self._fill_opens(opens)
            self._built = state
            self._fit()
            self._scroll.verticalScrollBar().setValue(at)
            put_in_tab_order(self)
        if self._met is not None:
            self._met.show_met()
        for box in self._boxes:
            t = e.trust(box.card)
            title = tr("save.people.trust")
            if len(self._boxes) > 1:
                title = tr("save.people.trust_which",
                           name=t.character.name, n=self._boxes.index(box) + 1)
            box.show_trust(t, title)
            for lb in (box.why,):
                lb.style().unpolish(lb)
                lb.style().polish(lb)
        self._fit()

    def _add(self, text: str, px: int, part: str = "", gap: int = 0
             ) -> QLabel:
        if gap:
            self._panel_col.addSpacing(gap)
        out = self._label(text, px, part)
        self._panel_col.addWidget(out)
        return out

    def _make_panel(self, cards: list[str]) -> None:
        self._clear_panel()
        e, who, col = self.edits, self._who, self._panel_col
        p = e.book.people[who] if isinstance(who, int) else None
        t = e.trust(cards[0]) if cards else None
        everybody = self.everybody.isChecked()
        self._add(p.title if p is not None else t.name, 21)
        if p is None and t.character.place:
            self._add(t.character.place, 13, "dim")
        if p is not None:
            line = ", ".join(dict.fromkeys(filter(None, (
                p.shop or p.group, self._where(p)))))
            self._add(line, 13, "dim")
            for f in e.factions(who, everybody):
                self._add(e.book.factions[f].name, 14, "gold")
        col.addSpacing(6)
        if p is not None and not e.was_known(who):
            self._met = _MetBox(self, who)
            col.addWidget(self._met)
            col.addSpacing(4)
        for card in cards:
            box = _TrustBox(self, card)
            self._boxes.append(box)
            col.addWidget(box)
            col.addSpacing(4)
        if not cards:
            self._add(tr("save.people.no_trust_kept"), 14, "dim")
        elif any(not e.trust(c).why for c in cards):
            self._add(tr("save.people.only_this_one"), 12, "dim")
        self._opens = QWidget()
        self._opens_col = QVBoxLayout(self._opens)
        self._opens_col.setContentsMargins(0, 0, 0, 0)
        self._opens_col.setSpacing(3)
        col.addWidget(self._opens)
        if t is not None and any(
                e.book.characters[c].love for c in (p.who if p else ())):
            self._add(tr("save.people.bond"), 17, "gold", 12)
            self._add(tr("save.people.bond_text"), 13, "dim")
        ties = [] if p is None else [
            x for x in e.ties(who) if (everybody or e.can_tell(x))
            and not (x.dlc and not e.dlc.open)]
        if ties:
            self._add(tr("save.people.ties"), 17, "gold", 12)
            for x in sorted(ties, key=lambda x: list(STYLES).index(x.kind)):
                col.addWidget(_TieLine(self, x, x.b if x.a == who else x.a,
                                       self._words(x)))
        if p is not None and (about := e.about(who, everybody)):
            self._add(tr("save.people.about"), 17, "gold", 12)
            self._add(about, 14)
        col.addStretch(1)

    def _fill_opens(self, opens: list[M.Opens]) -> None:
        """What the Trust has to do with in shops."""
        col = self._opens_col
        self._empty(self._opens, col)

        def add(text: str, px: int, part: str) -> None:
            col.addWidget(self._label(text, px, part))
        if not self._boxes or not any(
                self.edits.trust(b.card).character.trust
                for b in self._boxes):
            return
        col.addSpacing(8)
        add(tr("save.people.opens"), 17, "gold")
        if not opens:
            add(tr("save.people.opens_nothing"), 13, "dim")
        shop = None
        for o in opens:
            if (o.why, o.at, o.ware.shop_name) != shop:
                shop = o.why, o.at, o.ware.shop_name
                col.addSpacing(5)
                add(tr("save.people.opens_shop",
                       shop=o.ware.shop_name, n=o.at) if o.at > 0
                    else o.ware.shop_name, 14, "dim")
                if o.why:
                    only = tr("save.people.opens_locked",
                              dlc=self.edits.dlc.name)
                    add(f"{only} {o.why}", 12, "bad")
            # said in words too, not by the mark alone
            state = "open" if o.holds and not o.why else "" \
                if o.holds is None else "shut"
            more = "" if o.plain else o.words
            if not state:
                unsure = tr("save.people.opens_unsure")
                more = f"{more} {unsure}".strip()
            line = QHBoxLayout()
            line.setSpacing(6)
            mark = _Swatch(lambda p, s=state: _mark(p, s))
            mark.setFixedSize(16, 20)
            mark.setAccessibleName(tr({
                "open": "save.people.mark_open",
                "shut": "save.people.mark_shut"
            }.get(state, "save.people.mark_unsure")))
            mark.setToolTip(mark.accessibleName())
            line.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(0)
            text.addWidget(self._label(o.ware.name, 14,
                                       "good" if state == "open" else ""))
            if more:
                text.addWidget(self._label(more, 12, "dim"))
            line.addLayout(text, 1)
            row = QWidget()
            line.setContentsMargins(0, 0, 0, 0)
            row.setLayout(line)
            col.addWidget(row)
        if opens:
            add(tr("save.people.opens_legend"), 12, "dim")

    def go_to(self, card: str) -> None:
        """Show what a change is on."""
        if self.edits is None or self.art is None:
            self._goal = card
            return
        if card in (M.EVERYBODY, M.ALL_TRUST):
            self._people_tab.setChecked(True)
            self.search.clear()
            self.refresh()
            self.list.setFocus()
            return
        who = self.edits.person_of(card)
        self.show_person(who if who is not None else card)
        if card.startswith(M.MET) and self._met is not None:
            self._met.button.setFocus()
        for box in self._boxes:
            if box.card == card and box.number.isEnabled():
                box.number.setFocus()

    # -- changing -------------------------------------------------------

    def _meet_everybody(self) -> None:
        """Mark everybody as met who can be, once the user said yes."""
        if self.edits is None:
            return
        keys, left = self.edits.to_mark()
        if not keys or not self._ask_everybody():
            return
        n = len(keys)
        self._do(self.edits.mark_everybody)
        self.list.setFocus()                # the button is off now
        more = sum(m for m, *_why in left)
        alone = any(a for *_why, a in left)
        self.told.emit(" ".join(filter(None, (
            trn("save.people.told_marked", n),
            "" if not more else trn(
                "save.people.told_unknown_alone" if alone
                else "save.people.told_unknown", more)))))

    def _trust_everybody(self, value: int) -> None:
        """Set everybody's Trust at once, once the user said how."""
        if self.edits is None:
            return
        from cdumm.gui.pages.bulk_dialogs import TrustDialog
        box = TrustDialog(self.edits, value, self.family, self.window())
        try:
            if not box.exec():
                return
            how = {"gifts": box.gifts, "unmet": box.unmet}
        finally:
            box.deleteLater()
        out: list[M.AllTrust] = []
        self._do(lambda: out.append(self.edits.set_all(value, **how)))
        if out:
            self.told.emit(trn("save.people.told_trust", out[0].changed))

    def _question(self) -> MessageBox:
        """What to know before everybody is marked as met."""
        keys, left = self.edits.to_mark()
        more, single = (sum(m for m, _why, alone in left if alone == which)
                        for which in (False, True))
        box = MessageBox(
            trn("save.people.ask_title", len(keys)),
            " ".join((
                tr("save.people.ask_text"),
                *self.edits.side_effects(keys),
                trn("save.people.ask_more", more) if more else "",
                trn("save.people.ask_single", single) if single else "",
                tr("save.people.ask_others"))), self.window())
        box.yesButton.setText(tr("save.people.ask_yes"))
        box.cancelButton.setText(tr("save.people.ask_no"))
        return look.warn(box)

    def _ask_everybody(self) -> bool:
        box = self._question()
        try:
            return bool(box.exec())
        finally:
            box.deleteLater()

    def _do(self, what: Callable[[], object]) -> None:
        try:
            what()
        except BadValue as e:
            self.said.emit(str(e))
            self.refresh()
            return
        self.said.emit("")
        self.changed.emit()


class _TieLine(QPushButton):
    """A tie as a sentence; a click goes to the other one."""

    def __init__(self, view: PeopleView, tie: L.Tie, other: int, text: str):
        super().__init__()
        self.view, self.tie, self.words = view, tie, text
        self.setProperty("part", "link")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("save.people.tie_line",
                                  kind=STYLES[tie.kind].name, text=text))
        self.setToolTip(tr("save.people.go_to",
                           name=view.edits.book.people[other].name))
        self.clicked.connect(lambda: view.show_person(other))
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        self.setSizePolicy(policy)

    def heightForWidth(self, w: int) -> int:
        m = QFontMetricsF(game_font(self.view.family, 13))
        return max(28, round(m.boundingRect(
            QRectF(0, 0, max(40, w - 36), 1000),
            Qt.TextFlag.TextWordWrap, self.words).height()) + 10)

    def sizeHint(self) -> QSize:
        return QSize(180, self.heightForWidth(self.width() or 260))

    def minimumSizeHint(self) -> QSize:
        return QSize(100, 28)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        paint_sign(p, self.tie.kind, 14, 14, 18)
        p.setPen(QColor(GOLD if self.underMouse() or self.hasFocus()
                        else TEXT))
        p.setFont(game_font(self.view.family, 13))
        p.drawText(QRect(30, 5, self.width() - 34, self.height() - 6),
                   Qt.TextFlag.TextWordWrap, self.words)
        p.end()


class _Legend(QFrame):
    """What the lines and signs mean, on as many lines as it takes."""

    def __init__(self, view: PeopleView):
        super().__init__()
        self.setObjectName("peopleLegend")
        self.items: list[QWidget] = []
        for kind, style in STYLES.items():
            w = QWidget(self)
            line = QHBoxLayout(w)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(4)
            s = _Swatch(lambda p, k=kind: _sample(p, k))
            s.setFixedSize(46, 24)
            line.addWidget(s)
            text = view._label(style.name, 12, "dim")
            text.setWordWrap(False)
            line.addWidget(text)
            self.items.append(w)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def update(self, *a) -> None:
        super().update(*a)
        self._place()

    def _place(self) -> None:
        x, y = 12, 5
        for w in self.items:
            size = w.sizeHint()
            if x > 12 and x + size.width() > self.width() - 8:
                x, y = 12, y + 25
            w.setGeometry(x, y, size.width(), 24)
            x += size.width() + 14
        if self.height() != y + 30:
            self.setFixedHeight(y + 30)


def _mark(p: QPainter, state: str) -> None:
    """A tick, a dash or a question mark, around where a swatch begins."""
    p.translate(-5, -2)
    p.setPen(QPen(QColor(GREEN if state == "open" else DIM), 2,
                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    if state == "open":
        p.drawPolyline([QPoint(-5, 0), QPoint(-1, 4), QPoint(5, -5)])
    elif state:
        p.drawLine(-4, 0, 4, 0)
    else:
        p.drawText(QRectF(-8, -10, 16, 20), Qt.AlignmentFlag.AlignCenter,
                   "?")


def _sample(p: QPainter, kind: str) -> None:
    path = QPainterPath(QPoint(-12, 0))
    path.lineTo(32, 0)
    paint_line(p, kind, path)
    paint_sign(p, kind, 10, 0, 18)


def _by_name(faces: Iterable[Face]) -> tuple[Face, ...]:
    return tuple(sorted(faces, key=lambda f: (f.unmet, f.name.casefold())))


def _end_both(tasks: list[Task], portraits: Portraits,
              timeout_ms: int = 60000) -> bool:
    try:
        ok = portraits.end(timeout_ms)
    except RuntimeError:
        ok = True                   # already deleted by Qt
    return _end(tasks, timeout_ms) and ok
