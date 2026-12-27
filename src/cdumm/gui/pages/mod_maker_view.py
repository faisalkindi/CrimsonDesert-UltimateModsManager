"""Make a mod: the Game Data tab's screen for changing items, shops and loot
drops without knowing about tables or fields.

The left side lists what can be changed, the right side is the chosen one
as cards, and the bar at the bottom holds every change until it becomes a
mod. The data, the edits, the check and the mod itself come from
``cdumm.engine.mod_maker_data`` and ``cdumm.engine.mod_maker``; everything
slow runs on :class:`~cdumm.gui.pages.mod_maker_widgets.Task` threads.

A language change (:meth:`ModMakerView.retranslate_ui`) sets the page's own
texts again and reads the data anew, which has the names and the texts of
the cards in it; the changes are kept through their file.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    IndeterminateProgressBar,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    qconfig,
)

from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.gui import accent
from cdumm.gui.page_texts import PageTexts, directed
from cdumm.gui.pages.mod_maker_widgets import (
    EntryList,
    ItemPicker,
    Pictures,
    RecordEditor,
    Task,
    button,
    label,
    mark,
    stylesheet,
)
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

# Keys of the texts for each kind: its button, what to do first, and the
# line under the list (none found, some found, all of them).
KIND_NAMES = {D.ITEMS: "maker.kind_items", D.SHOPS: "maker.kind_shops",
              D.LOOT: "maker.kind_loot"}
_HINTS = {D.ITEMS: "maker.pick_item", D.SHOPS: "maker.pick_shop",
          D.LOOT: "maker.pick_loot"}
_NONE = {D.ITEMS: "maker.none_items", D.SHOPS: "maker.none_shops",
         D.LOOT: "maker.none_loot"}
_FOUND = {D.ITEMS: "maker.found_items", D.SHOPS: "maker.found_shops",
          D.LOOT: "maker.found_loot"}
_ALL = {D.ITEMS: "maker.all_items", D.SHOPS: "maker.all_shops",
        D.LOOT: "maker.all_loot"}
_ALL_DLC = {D.ITEMS: "maker.all_items_dlc", D.SHOPS: "maker.all_shops_dlc",
            D.LOOT: "maker.all_loot_dlc"}


def _named() -> dict[str, str]:
    """The names of CDUMM's own buttons and tabs, for texts about them."""
    return {"make": tr("maker.make"), "update": tr("maker.update"),
            "mods": tr("maker.mods_tab"), "apply": tr("health_check.apply"),
            "settings": tr("nav.settings"),
            "browse": tr("gamedata.tab_browse")}


class ModMakerView(QWidget):
    """The mod maker. :meth:`set_context` says which game, and it loads the
    first time it is shown."""

    #: a mod is about to be added to CDUMM's list / that ended
    making = Signal(bool)
    mod_made = Signal()
    open_mods = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("modMaker")
        self._game_dir: Path | None = None
        self._cdmods: Path | None = None
        self._db_path: Path | None = None
        self._deltas_dir: Path | None = None
        self._draft_path: Path | None = None
        #: why the app can't add a mod right now ("" when it can)
        self.busy: Callable[[], str] = lambda: ""

        self._catalog: D.Catalog | None = None
        self._draft: M.Draft | None = None
        self._kind = D.ITEMS
        self._at: dict[str, int | None] = dict.fromkeys(D.KINDS)
        self._search_text = dict.fromkeys(D.KINDS, "")
        self._refused: dict[str, tuple[str, str]] = {}  # id -> change, why
        self._checked: M.CheckResult | None = None
        self._put_back: M.Draft | None = None
        self._blocked = ""
        self._tasks: list[Task] = []
        self._then: dict[Task, Callable[[Task], None]] = {}
        self._load: Task | None = None
        self._job: Task | None = None
        self._making = self._closed = False
        self._lines: dict[str, ChangeLine] = {}
        self._text = PageTexts()
        #: the language changed while a mod was being made
        self._old_language = False

        self._pictures = Pictures(self)
        self._saver = QTimer(self)
        self._saver.setSingleShot(True)
        self._saver.setInterval(700)
        self._saver.timeout.connect(self._save_draft)

        self._build()
        self._restyle()
        qconfig.themeChangedFinished.connect(self._restyle)
        accent.bus().changed.connect(self._restyle)
        # Closed without stop(): Qt aborts when a running QThread goes, and
        # destroyed comes before the children do.
        self.destroyed.connect(
            lambda *_a, t=self._tasks, p=self._pictures: end_threads(t, p))
        self._show_state()

    # ── building ───────────────────────────────────────────────────────

    def _build(self) -> None:
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self._build_state())
        self._stack.addWidget(self._build_main())

    def _build_state(self) -> QWidget:
        """What stands there before the lists do."""
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 24, 24, 24)
        col.setSpacing(12)
        col.addStretch(2)
        self._state_title = label("", "", 18, bold=True, wrap=True)
        self._state_text = label("", "dim", 14, wrap=True)
        for lb in (self._state_title, self._state_text):
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(lb)
        self._state_bar = IndeterminateProgressBar(start=False)
        self._state_bar.setFixedWidth(280)
        self._text(self._state_bar.setAccessibleName, "maker.loading")
        col.addWidget(self._state_bar, 0, Qt.AlignmentFlag.AlignCenter)
        self._state_button = PushButton()
        self._text(self._state_button.setText, "maker.try_again")
        self._state_button.clicked.connect(self.reload)
        col.addWidget(self._state_button, 0, Qt.AlignmentFlag.AlignCenter)
        col.addStretch(3)
        return page

    def _build_main(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self._notice = QWidget()
        above = QHBoxLayout(self._notice)
        self._text.margins(above, 0, 10, 22, 0)
        framed = QFrame()
        framed.setProperty("mm", "notice")
        above.addWidget(framed)
        row = QHBoxLayout(framed)
        row.setContentsMargins(12, 8, 8, 8)
        self._notice_text = label("", "label", 13, wrap=True)
        row.addWidget(self._notice_text, 1)
        shut = button("", "flat", 28, 12)
        self._text(shut.setText, "maker.ok")
        self._text(shut.setAccessibleName, "maker.hide_message")
        shut.clicked.connect(self._notice.hide)
        row.addWidget(shut, 0, Qt.AlignmentFlag.AlignTop)
        self._notice.hide()
        col.addWidget(self._notice)

        kinds = QHBoxLayout()
        kinds.setContentsMargins(0, 10, 0, 10)
        kinds.setSpacing(8)
        self._kind_group = QButtonGroup(self)
        self._kind_buttons: dict[str, QPushButton] = {}
        for kind, name in KIND_NAMES.items():
            b = button("", "pill", 32)
            self._text(b.setText, name)
            b.setCheckable(True)
            b.setChecked(kind == self._kind)
            b.clicked.connect(lambda _c=False, k=kind: self.show_kind(k))
            self._kind_group.addButton(b)
            self._kind_buttons[kind] = b
            kinds.addWidget(b)
        kinds.addStretch(1)
        col.addLayout(kinds)
        col.addWidget(rule())

        middle = QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        self._side = QFrame()
        self._side.setProperty("mm", "side")
        side = QVBoxLayout(self._side)
        self._text.margins(side, 0, 12, 10, 8)
        side.setSpacing(8)
        self._search = SearchLineEdit()
        self._text(self._search.setPlaceholderText, "maker.search")
        self._text(self._search.setAccessibleName, "maker.search")
        self._search.textChanged.connect(self._find)
        self._search.returnPressed.connect(self._take_first)
        side.addWidget(self._search)
        self._list = EntryList(self._pictures, tr(KIND_NAMES[self._kind]))
        self._list.chosen.connect(self._choose)
        side.addWidget(self._list, 1)
        self._found = label("", "dim", 12, wrap=True)
        side.addWidget(self._found)
        middle.addWidget(self._side)
        self._editor = ed = RecordEditor(self._pictures)
        ed.set_text.connect(self._on_text)
        ed.set_value.connect(self._on_value)
        ed.stepped.connect(self._on_step)
        ed.removed.connect(self._on_remove)
        ed.restored.connect(self._on_restore)
        ed.add_asked.connect(self._on_add)
        middle.addWidget(ed, 1)
        col.addLayout(middle, 1)
        col.addWidget(self._build_bar())
        return page

    def _build_bar(self) -> QWidget:
        self._bar = QFrame()
        self._bar.setProperty("mm", "bar")
        col = QVBoxLayout(self._bar)
        col.setContentsMargins(16, 10, 16, 10)
        col.setSpacing(8)
        self._blocked_text = label("", "label", 13, wrap=True)
        self._blocked_text.hide()
        col.addWidget(self._blocked_text)
        self._updates = QWidget()
        upd = QHBoxLayout(self._updates)
        upd.setContentsMargins(0, 0, 0, 0)
        upd.setSpacing(10)
        words = label("", "label", 13, wrap=True)
        self._text.do(lambda: words.setText(
            tr("maker.update_replaces", **_named())))
        upd.addWidget(words, 1)
        self._apart = button("", "plain", 28, 12)
        self._text(self._apart.setText, "maker.make_new_instead")
        self._apart.clicked.connect(self._make_apart)
        upd.addWidget(self._apart, 0, Qt.AlignmentFlag.AlignTop)
        self._updates.hide()
        col.addWidget(self._updates)
        row = QHBoxLayout()
        row.setSpacing(8)
        self._count = label("", "count", 14, bold=True)
        row.addWidget(self._count)
        self._see = PushButton()
        self._see.clicked.connect(
            lambda: self._show_changes(self._changes.isHidden()))
        row.addWidget(self._see)
        row.addStretch(1)
        self._name = LineEdit()
        self._text(self._name.setPlaceholderText, "maker.name_mod")
        self._text(self._name.setAccessibleName, "maker.name_mod")
        self._name.setMaxLength(100)
        self._name.setMinimumWidth(130)
        self._name.setMaximumWidth(260)
        self._name.textEdited.connect(self._on_name)
        row.addWidget(self._name, 3)
        self._discard = PushButton()
        self._text(self._discard.setText, "maker.discard")
        self._discard.clicked.connect(self.discard)
        self._save = PushButton()
        self._text(self._save.setText, "maker.save_as_file")
        self._save.clicked.connect(lambda: self._start(self._then_save))
        self._make = PrimaryPushButton()
        self._text(self._make.setText, "maker.make")
        self._make.clicked.connect(lambda: self._start(self._then_make))
        for b in (self._see, self._discard, self._save, self._make):
            # a click leaves the focus, so what is typed is taken by
            # finish_typing(), which can say no
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        for b in (self._discard, self._save, self._make):
            row.addWidget(b)
        col.addLayout(row)

        self._said_row = QWidget()
        said = QHBoxLayout(self._said_row)
        said.setContentsMargins(0, 0, 0, 0)
        said.setSpacing(10)
        self._said = label("", "good", 13, wrap=True)
        said.addWidget(self._said, 1)
        self._said_buttons: list[tuple[QPushButton, Callable[[], None]]] = []
        for _i in range(2):
            b = button("", "plain", 28, 12)
            b.clicked.connect(lambda _c=False, n=_i:
                              self._said_buttons[n][1]())
            b.hide()
            self._said_buttons.append((b, lambda: None))
            said.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        self._said_row.hide()
        col.addWidget(self._said_row)
        self._working = IndeterminateProgressBar(start=False)
        self._text(self._working.setAccessibleName, "maker.working")
        self._working.hide()
        col.addWidget(self._working)

        self._changes = QScrollArea()
        self._changes.setWidgetResizable(True)
        self._changes.setFrameShape(QFrame.Shape.NoFrame)
        self._changes.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._changes.setObjectName("makerChanges")
        self._changes.setStyleSheet(
            "#makerChanges, #makerChangeRows { background: transparent; }")
        self._text(self._changes.setAccessibleName, "maker.changes")
        inner = QWidget()
        inner.setObjectName("makerChangeRows")
        self._rows = QVBoxLayout(inner)
        self._text.margins(self._rows, 0, 0, 8, 0)
        self._rows.setSpacing(4)
        self._rows.addStretch(1)
        self._changes.setWidget(inner)
        self._changes.hide()
        self._text.do(self._name_see)
        col.addWidget(self._changes)
        return self._bar

    def _name_see(self) -> None:
        self._see.setText(tr("maker.show_changes") if self._changes.isHidden()
                          else tr("maker.hide_changes"))

    def _restyle(self) -> None:
        self.setStyleSheet(stylesheet())
        self.update()

    def retranslate_ui(self) -> None:
        """The language changed."""
        self._text.again()
        self._restyle()                 # its sides, for right to left
        if self._making:
            self._old_language = True   # once the mod is made
        else:
            self.reload()

    def hasHeightForWidth(self) -> bool:
        """It fills the page whatever its labels wrap to; its own parts
        scroll, not the page around it."""
        return False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._side.setFixedWidth(max(220, min(300, self.width() * 28 // 100)))
        self._fit_changes()

    # ── wiring and loading ─────────────────────────────────────────────

    def set_context(self, *, game_dir, db_path, deltas_dir, cdmods,
                    app_data_dir) -> None:
        """The game and CDUMM's folders. Another game starts it over."""
        self._db_path = Path(db_path) if db_path else None
        self._deltas_dir = Path(deltas_dir) if deltas_dir else None
        self._cdmods = Path(cdmods) if cdmods else None
        if app_data_dir:
            self._draft_path = Path(app_data_dir) / "mod_maker_draft.json"
        game = Path(game_dir) if game_dir else None
        if game != self._game_dir:
            self._game_dir = game
            self.reload()

    def context(self) -> tuple[Path | None, Path | None, D.Catalog | None]:
        """The game's folder, CDUMM's folder for it, and what was read of
        the game when it was: the Save Editor uses the same."""
        return self._game_dir, self._cdmods, self._catalog

    def mods_at(self) -> tuple[Path | None, Path | None]:
        """CDUMM's database and its folder for mods."""
        return self._db_path, self._deltas_dir

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._catalog is None and self._load is None \
                and self._state_button.isHidden():
            self.reload()

    def reload(self) -> None:
        """Read the game's data (again)."""
        if self._closed or self._making:
            return
        if self._job is not None:            # a check, of the old data
            self._job.cancel()
            self._job = None
            self._set_working("")
        if self._load is not None:
            self._load.cancel()
            self._load = None
        self._save_draft()
        self._catalog = self._draft = self._checked = self._put_back = None
        self._refused.clear()
        self._pictures.use(None)
        self._at = dict.fromkeys(D.KINDS)
        self._editor.show_hint("")
        if self._game_dir is None or not self.isVisible():
            self._show_state()
            return
        game, cdmods = self._game_dir, self._cdmods

        def work(task: Task) -> D.Catalog:
            return D.load_catalog(game, cdmods=cdmods,
                                  cancelled=task.cancelled,
                                  progress=task.progress.emit)
        self._show_state()
        self._load = self._run(work, self._loaded)
        self._load.progress.connect(self._on_progress)
        self._show_state(tr("maker.opening"), tr("maker.reading_items"),
                         busy=True)

    def _on_progress(self, _pct: int, text: str) -> None:
        if self.sender() is self._load and text:
            self._state_text.setText(text)

    def _loaded(self, task: Task) -> None:
        if task is not self._load:
            return                      # another game was opened meanwhile
        self._load = None
        if task.error is not None:
            if isinstance(task.error, D.LoadCancelled):
                return
            logger.warning("mod maker: not loaded: %s", task.error,
                           exc_info=task.error)
            self._show_state(
                tr("maker.cant_open"),
                str(task.error) if isinstance(task.error, D.MakerError) else
                tr("maker.load_failed", **_named()), retry=True)
            return
        self._catalog = cat = task.result
        self._draft = M.load_draft(cat, self._draft_path)
        self._name.setText(self._draft.name)
        self._blocked = M.install_blocker(cat.game_dir) or ""
        self._blocked_text.setText(self._blocked)
        self._blocked_text.setVisible(bool(self._blocked))
        self._make.setEnabled(not self._blocked)
        self._pictures.use(cat)
        notes = [n for n in (self._draft.problem, *cat.notes) if n]
        self._notice_text.setText("\n".join(notes))
        self._notice.setVisible(bool(notes))
        self._say("")
        self._stack.setCurrentIndex(1)
        self._state_bar.stop()
        self.show_kind(self._kind)
        self._after_edit()
        self._saver.stop()              # nothing was edited yet
        if self._draft.unread:
            self._say(tr("maker.last_time_unread"), "bad",
                      (tr("maker.try_again"), self.reload))
        elif len(self._draft):
            self._say(tr("maker.last_time_here"), "label")

    def _show_state(self, title: str = "", text: str = "", *,
                    busy: bool = False, retry: bool = False) -> None:
        if not title and self._game_dir is None:
            title = tr("maker.no_folder")
            text = tr("maker.no_folder_text", **_named())
        self._state_title.setText(title)
        self._state_text.setText(text)
        self._state_bar.setVisible(busy)
        self._state_bar.start() if busy else self._state_bar.stop()
        self._state_button.setVisible(retry)
        self._stack.setCurrentIndex(0)

    def _run(self, work: Callable[[Task], object],
             then: Callable[[Task], None]) -> Task:
        task = Task(work, self)
        self._tasks.append(task)
        self._then[task] = then
        # a slot of this object, so it runs on the UI thread
        task.finished.connect(self._ended)
        task.start()
        return task

    def _ended(self) -> None:
        task = self.sender()
        then = self._then.pop(task, None)
        if then is None:
            return
        self._tasks.remove(task)
        if not self._closed:
            then(task)
        task.deleteLater()

    def stop(self, timeout_ms: int = 60000) -> bool:
        """Keep the changes for next time and end the threads; the page is
        going away. False when one didn't end in time."""
        if self._closed:
            return True
        self._editor.settle()
        self._save_draft()
        making = self._job if self._making else None
        self._closed = True
        ok = end_threads(self._tasks, self._pictures, timeout_ms)
        if making is not None and making.result is not None:
            # it became a mod while the page went away
            M.save_draft(M.Draft(self._catalog), self._draft_path)
        return ok

    # ── the left side ──────────────────────────────────────────────────

    def show_kind(self, kind: str) -> None:
        if self._draft is None or self._catalog is None:
            return
        self._editor.settle()
        self._kind = kind
        self._kind_buttons[kind].setChecked(True)
        self._list.setAccessibleName(tr(KIND_NAMES[kind]))
        was = self._search.blockSignals(True)
        self._search.setText(self._search_text[kind])
        self._search.blockSignals(was)
        self._fill_list()
        self._show_record()

    def _find(self, text: str) -> None:
        self._search_text[self._kind] = text
        self._fill_list()

    def _fill_list(self) -> None:
        if self._catalog is None or self._draft is None:
            return
        kind = self._kind
        rows = self._catalog.search(kind, self._search_text[kind])
        self._list.entries.show(rows, self._draft.changed_keys(kind))
        self._list.select(self._at[kind])
        if self._list.current_key() is None:
            self._list.scrollToTop()
        if not rows:
            self._found.setText(tr(_NONE[kind]))
        elif self._search_text[kind].strip():
            self._found.setText(trn(_FOUND[kind], len(rows)))
        else:
            dlc = self._catalog.dlc_count(kind)
            self._found.setText(tr(_ALL_DLC[kind] if dlc else _ALL[kind],
                                   n=f"{len(rows):,}", dlc=f"{dlc:,}"))

    def _take_first(self) -> None:
        if self._list.entries.rowCount():
            self._list.setCurrentIndex(self._list.entries.index(0))
            self._list.setFocus()

    def _choose(self, key: int) -> None:
        if self._at[self._kind] != key:
            self._editor.settle()
            self._at[self._kind] = key
            self._show_record()

    # ── the right side ─────────────────────────────────────────────────

    def _model(self) -> D.RecordModel | None:
        key = self._at[self._kind]
        if key is None or self._draft is None:
            return None
        try:
            return self._draft.view(self._kind, key)
        except Exception as e:
            logger.warning("mod maker: %s %s not read: %s", self._kind, key,
                           e, exc_info=True)
            return None

    def _show_record(self) -> None:
        m = self._model()
        if m is None:
            self._editor.show_hint(
                tr(_HINTS[self._kind]) if self._at[self._kind] is None else
                tr("maker.cant_read_one"))
        else:
            self._editor.show_record(m, self._whys())

    def _whys(self) -> dict[tuple[str, str], str]:
        """The refusals on the record shown: (card, setting) -> why."""
        out = {}
        start = f"{self._kind}/{self._at[self._kind]}/"
        for cid, (_text, why) in self._refused.items():
            if cid.startswith(start):
                card, _s, name = cid[len(start):].partition("/")
                out[(card, name if card == D.ITEM_CARD else "")] = why
        return out

    def _edit(self, do: Callable[..., object], *args: object) -> bool:
        """One edit of the record shown."""
        key = self._at[self._kind]
        if key is None:
            return False
        try:
            do(self._kind, key, *args)
        except D.MakerError as e:
            self._say(str(e), "bad")
            return False
        finally:
            self._after_edit()
        return True

    def _after_edit(self) -> None:
        """Bring everything on screen in step with the draft."""
        d = self._draft
        if d is None:
            return
        now = d.changes()
        said = {c.id: c.text for c in now}
        self._refused = {i: r for i, r in self._refused.items()
                         if said.get(i) == r[0]}
        n = len(now)
        self._count.setText(trn("maker.changes_count", n))
        mark(self._count, "mm", "count" if n else "dim")
        self._see.setEnabled(n > 0 or not self._changes.isHidden())
        self._make.setText(tr("maker.make") if d.made is None
                           else tr("maker.update"))
        self._updates.setVisible(d.made is not None)
        self._list.entries.set_changed(d.changed_keys(self._kind))
        m = self._model()
        if m is not None:
            self._editor.refresh(m, self._whys())
        if not self._changes.isHidden():
            self._list_changes(now)
        self._saver.start()

    def _on_text(self, card: str, name: str, text: str) -> None:
        if self._draft is not None:
            self._quiet()
            self._edit(self._draft.set_text, card, name, text)

    def _on_value(self, card: str, name: str, value: int) -> None:
        if self._draft is not None:
            self._quiet()
            self._editor.settle()
            self._edit(self._draft.set, card, name, value)

    def _on_step(self, card: str, name: str, n: int) -> None:
        if self._draft is not None:
            self._quiet()
            self._editor.settle()
            self._edit(self._draft.step, card, name, n)

    def _on_remove(self, card: str) -> None:
        if self._draft is not None:
            self._quiet()
            self._editor.settle()
            self._edit(self._draft.remove, card)

    def _on_restore(self, card: str) -> None:
        if self._draft is not None:
            self._quiet()
            self._edit(self._draft.restore, card)

    def _on_add(self) -> None:
        m = self._model()
        if m is None or self._catalog is None:
            return
        self._editor.settle()
        where = tr("maker.to_list" if m.kind == D.LOOT else "maker.to_shop",
                   place=m.title)
        if self._catalog.has_dlc and not m.in_dlc:
            where += " " + tr("maker.no_dlc_items_here")
        picker = ItemPicker(self._catalog, self._pictures, where,
                            self.add_item, self.window())
        try:
            picker.exec()
        finally:
            picker.deleteLater()        # the window would keep it

    def add_item(self, item: int) -> str:
        """Add an item to the shop or list shown; "" or why it can't be."""
        key = self._at[self._kind]
        if self._draft is None or key is None:
            return tr("maker.pick_place_first")
        try:
            card = self._draft.add(self._kind, key, item)
        except D.MakerError as e:
            return str(e)
        self._quiet()
        self._after_edit()
        self._editor.go_to(card, focus=True)
        return ""

    # ── the changes ────────────────────────────────────────────────────

    def _show_changes(self, on: bool) -> None:
        self._editor.settle()
        self._changes.setVisible(on)
        self._name_see()
        if on and self._draft is not None:
            self._list_changes(self._draft.changes())

    def _list_changes(self, now: list[M.Change]) -> None:
        ids = {c.id for c in now}
        for cid in [i for i in self._lines if i not in ids]:
            line = self._lines.pop(cid)
            self._rows.removeWidget(line)
            line.hide()
            line.deleteLater()
        for i, c in enumerate(now):
            line = self._lines.get(c.id)
            if line is None:
                line = self._lines[c.id] = ChangeLine()
                line.undo.clicked.connect(
                    lambda _x=False, i=c.id: self._undo(i))
                line.go.clicked.connect(
                    lambda _x=False, i=c.id: self._go_to(i))
                self._rows.insertWidget(i, line)
                line.show()             # or it has no height yet, below
            elif self._rows.indexOf(line) != i:
                self._rows.removeWidget(line)
                self._rows.insertWidget(i, line)
            why = self._refused.get(c.id, ("", ""))[1]
            if c.stale and not why:
                why = tr("maker.stale_undo")
            line.show_change(c.text, why)
        self._fit_changes()

    def _fit_changes(self) -> None:
        if self._changes.isHidden():
            return
        # the lines' own heights: the layout around them only hears of a
        # new text later
        w = max(200, self.width() - 40)
        h = sum(line.height_at(w) + self._rows.spacing()
                for line in self._lines.values())
        room = max(64, min(170, self.height() // 4))
        self._changes.setFixedHeight(max(24, min(room, h + 2)))

    def _undo(self, change: str) -> None:
        if self._draft is not None and self._job is None:
            self._quiet()
            self._draft.undo(change)
            self._after_edit()

    def _go_to(self, change: str) -> None:
        """Show what a change is on."""
        c = next((c for c in self._draft.changes() if c.id == change), None) \
            if self._draft is not None else None
        if c is None or c.stale:
            return
        if (c.kind, c.key) != (self._kind, self._at[self._kind]):
            self._editor.settle()
            self._at[c.kind] = c.key
            if self._list.entries.index_of(c.key).row() < 0:
                self._search_text[c.kind] = ""
            self.show_kind(c.kind)
        card = c.card
        if card == D.ITEM_CARD:
            card += "/" + c.id.split("/", 3)[3]
        self._editor.go_to(card)

    def discard(self) -> None:
        d = self._draft
        if d is None or self._job is not None:
            return
        self._editor.settle()
        if not len(d):
            if d.made is None:
                self._say(tr("maker.nothing_to_discard"), "label")
            else:                       # else the next mod would replace it
                self._make_apart()
            self._show_record()         # a number that wasn't taken goes too
            return
        self._keep_back()
        d.discard()
        self._show_record()
        self._after_edit()
        self._say(tr("maker.discarded"), "label",
                  (tr("maker.bring_back"), self._bring_back))

    def _make_apart(self) -> None:
        """Let go of the mod made before: what is here becomes its own."""
        if self._draft is None or self._job is not None:
            return
        self._draft.made = None
        self._after_edit()
        self._say(tr("maker.made_apart", **_named()), "label")

    def _keep_back(self) -> None:
        assert self._draft is not None
        self._put_back = self._draft.copy()

    def _bring_back(self) -> None:
        if self._put_back is None or self._job is not None:
            return
        self._draft, self._put_back = self._put_back, None
        self._name.setText(self._draft.name)
        self._say(tr("maker.back") if self._draft.made is None else
                  tr("maker.back_updates", **_named()), "good")
        self._show_record()
        self._after_edit()

    def _on_name(self, text: str) -> None:
        if self._draft is not None:
            self._quiet()
            self._draft.name = text
            self._saver.start()

    def _save_draft(self) -> None:
        self._saver.stop()
        d = self._draft
        if d is None or self._closed:
            return
        unread = bool(d.unread)
        kept = M.save_draft(d, self._draft_path)
        if unread and not d.unread:
            path = self._draft_path or M.default_draft_path()
            said = tr("maker.unread_kept", path=M.unopened_path(path))
            self._notice_text.setText("\n".join(filter(None, (
                self._notice_text.text(), said))))
            self._notice.show()
        if not kept:
            self._say(tr("maker.not_kept"), "bad")

    # ── messages ───────────────────────────────────────────────────────

    def _say(self, text: str, kind: str = "good",
             *buttons: tuple[str, Callable[[], None]]) -> None:
        self._said.setText(text)
        self._said.setAccessibleName(text)
        mark(self._said, "mm", kind)
        for i, (b, _do) in enumerate(self._said_buttons):
            on = i < len(buttons)
            if on:
                b.setText(buttons[i][0])
                self._said_buttons[i] = (b, buttons[i][1])
            b.setVisible(on)
        self._said_row.setVisible(bool(text))

    def _quiet(self) -> None:
        """The last message is over once the user goes on editing."""
        if not self._said_row.isHidden():
            self._say("")

    # ── making it ──────────────────────────────────────────────────────

    def _start(self, then: Callable[[M.Draft, M.CheckResult], None]) -> None:
        """Check every change, then ``then`` when none was refused."""
        d = self._draft
        if d is None or self._job is not None:
            return
        bad = self._editor.finish_typing()
        if bad:
            self._say(tr("maker.fix_first", setting=bad), "bad")
            return
        making = then == self._then_make
        if not len(d):
            self._say(tr("maker.nothing_changed"), "bad")
            return
        if not d.name.strip():
            self._say(tr("maker.name_missing"), "bad")
            self._name.setFocus()
            return
        if making:
            why = self._cant_make()
            if why:
                self._say(why, "bad")
                return
        d = d.copy()
        if self._checked is not None and self._checked.ok \
                and self._checked.covers(d):
            then(d, self._checked)
            return
        self._work(tr("maker.checking"),
                   lambda task: M.check(d, cancelled=task.cancelled),
                   lambda task: self._was_checked(task, d, then))

    def _cant_make(self) -> str:
        return self.busy() or (
            "" if self._db_path and self._deltas_dir else
            tr("maker.not_ready", **_named()))

    def _work(self, text: str, work: Callable[[Task], object],
              then: Callable[[Task], None]) -> None:
        self._set_working(text)

        def ended(task: Task) -> None:
            if task is not self._job:
                return
            self._job = None
            self._set_working("")
            then(task)
        self._job = self._run(work, ended)

    def _set_working(self, text: str) -> None:
        on = bool(text)
        self._say(text, "label")
        self._working.setVisible(on)
        self._working.start() if on else self._working.stop()
        for w in (self._editor, self._discard, self._save, self._name,
                  self._changes):
            w.setEnabled(not on)
        self._make.setEnabled(not on and not self._blocked)

    def _was_checked(self, task: Task, d: M.Draft, then) -> None:
        if task.error is not None:
            self._failed(task.error, tr("maker.check_failed"))
            return
        self._checked = task.result
        if self._checked.ok:
            then(d, self._checked)
        else:
            self._show_refused(self._checked)

    def _failed(self, e: Exception, text: str) -> None:
        if isinstance(e, M.Refused):
            self._show_refused(e.result)
            return
        logger.warning("mod maker: %s", e, exc_info=e)
        if isinstance(e, D.MakerError):
            self._say(str(e), "bad", (tr("maker.open_again"),
                                      self.reload))
        else:
            self._say(text, "bad")

    def _show_refused(self, r: M.CheckResult) -> None:
        self._refused = {x.id: (x.change, x.why) for x in r.refused}
        self._show_changes(True)
        self._after_edit()
        self._say(str(M.Refused(r)), "bad")
        first = self._lines.get(r.refused[0].id)
        if first is not None:
            QTimer.singleShot(
                0, first, lambda: self._changes.ensureWidgetVisible(first))

    def _then_save(self, d: M.Draft, checked: M.CheckResult) -> None:
        path, _kind = QFileDialog.getSaveFileName(
            self, tr("maker.save_your_mod"), M.suggested_filename(d.name),
            f"{tr('maker.mod_file')} (*.field.json *.json)")
        if not path:
            self._say(tr("maker.not_saved"), "label")
            return
        full = M.file_path(path)
        if full != Path(path) and full.exists():
            # the dialog only asked about the name without its ending
            self._say(tr("maker.not_saved_exists", file=full.name), "bad")
            return
        try:
            path = M.save_file(d, d.name, path, checked=checked)
        except D.MakerError as e:
            self._say(str(e), "bad")
            return
        self._say(" ".join((
            tr("maker.saved_as", file=path.name),
            tr("maker.can_share") if self._blocked else
            tr("maker.drop_to_use"),
            *checked.warnings)))

    def _then_make(self, d: M.Draft, checked: M.CheckResult) -> None:
        why = self._cant_make()         # again: the check took a while
        if why:
            self._say(why, "bad")
            return
        db, deltas = self._db_path, self._deltas_dir
        self._making = True
        self.making.emit(True)
        self._work(tr("maker.making"),
                   lambda task: M.make_mod_in_worker(
                       d, d.name, db_path=db, deltas_dir=deltas,
                       checked=checked),
                   lambda task: self._was_made(task, checked))

    def _was_made(self, task: Task, checked: M.CheckResult) -> None:
        self._making = False
        self.making.emit(False)
        if task.error is not None:
            self._failed(task.error, tr("maker.make_failed"))
            self._new_language()
            return
        made: M.Made = task.result
        # it is a mod now: the next one starts empty
        again = self._draft.made is not None
        self._keep_back()
        self._put_back.made = (made.mod_id, made.file)
        self._draft.discard()
        self._draft.name = ""
        self._name.clear()
        self._show_changes(False)
        self._show_record()
        self._after_edit()
        self._save_draft()
        self.mod_made.emit()
        ui = _named()
        said = [tr("maker.made_updated" if made.updated else "maker.made",
                   name=made.name, **ui)]
        if again and not made.updated:
            said.append(tr("maker.made_old_gone"))
        said.append(tr("maker.made_apply" if made.enabled else
                       "maker.made_turn_on", **ui))
        self._say(" ".join((*said, *checked.warnings)), "good",
                  (tr("maker.go_to_mods"), self.open_mods.emit),
                  (tr("maker.keep_changing"), self._bring_back))
        self._new_language()

    def _new_language(self) -> None:
        """Read the data again for a language that was picked while the mod
        was being made."""
        if self._old_language:
            self._old_language = False
            self.reload()


class ChangeLine(QWidget):
    """Undo, and what the change is; under it why it can't be made."""

    def __init__(self) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.undo = button(tr("maker.undo"), "plain", 24, 12)
        row.addWidget(self.undo, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setContentsMargins(0, 2, 0, 0)
        words.setSpacing(1)
        self.text = label("", "", 13, wrap=True)
        self.why = label("", "bad", 12, wrap=True)
        self.why.hide()
        words.addWidget(self.text)
        words.addWidget(self.why)
        row.addLayout(words, 1)
        self.go = button(tr("maker.show"), "flat", 24, 12)
        row.addWidget(self.go, 0, Qt.AlignmentFlag.AlignTop)

    def height_at(self, width: int) -> int:
        buttons = (self.undo.sizeHint(), self.go.sizeHint())
        width -= sum(b.width() + self.layout().spacing() for b in buttons)
        words = sum(w.heightForWidth(width) + 1
                    for w in (self.text, self.why) if not w.isHidden())
        return max(words + 2, self.undo.maximumHeight())

    def show_change(self, text: str, why: str) -> None:
        self.text.setText(directed(text))
        self.why.setText(directed(why))
        self.why.setVisible(bool(why))
        for b in (self.undo, self.go):
            b.setAccessibleName(tr("maker.action_on", action=b.text(),
                                   what=text))


def rule() -> QFrame:
    out = QFrame()
    out.setProperty("mm", "rule")
    out.setFixedHeight(1)
    return out


def end_threads(tasks: list[Task], pictures: Pictures,
                timeout_ms: int = 60000) -> bool:
    """Ask every thread to stop, and wait for them."""
    left = QElapsedTimer()
    left.start()
    ok = True
    try:
        for t in tasks:
            t.cancel()
        pictures.end()
        for t in (*tasks, pictures):
            ok &= t.wait(max(1, timeout_ms - left.elapsed()))
    except RuntimeError:
        pass                    # already deleted by Qt: nothing left to stop
    return ok
