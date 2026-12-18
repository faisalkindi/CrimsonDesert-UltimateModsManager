"""After Apply: offer to fetch old game versions' tables from Steam.

Apply refuses a JSON byte-patch mod made for an older game when CDUMM
holds no copy of that game's table (``R-NOSOURCE``), or when a game
version CDUMM doesn't hold could read the mod differently
(``R-UNHELD``). This dialog lists what fetching would get (game
versions, tables, the mods they are for, a size estimate), signs the
player in to Steam with their own account, downloads just those
tables into CDUMM's source bank (``steam_fetch``), and offers to Apply
again. Nothing is written to the game folder.

Sign-in: the Steam mobile app's QR code when ``segno`` is installed,
else (or by choice) name and password plus Steam Guard. CDUMM never
stores the password; the sign-in token is kept only for this fetch
unless the player ticks "Stay signed in" (offered only when the OS
credential store is available), and is revoked otherwise.
"""
from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.errors import SteamFetchError

logger = logging.getLogger(__name__)

__all__ = ["SteamFetchDialog", "offer_fetch"]


def _t(key: str, default: str, **kw) -> str:
    """``tr(key)`` when a translation exists, else the English text."""
    try:
        from cdumm.i18n import tr
        got = tr(key, **kw)
        if got != key:
            return got
    except Exception:
        logger.debug("ignored", exc_info=True)
    return default.format(**kw) if kw else default


def _mb(n: int) -> str:
    return f"{max(n, 0) / 1_000_000:.0f} MB" if n >= 1_000_000 \
        else f"{max(n, 0) / 1000:.0f} kB"


def os_order() -> list[str]:
    """The installed game's OS depot first (its files are the ones the
    player surely has access to)."""
    return ["macos", "windows"] if sys.platform == "darwin" \
        else ["windows", "macos"]


# ── workers ─────────────────────────────────────────────────────────────

class _SignInWorker(QThread):
    """Starts a sign-in (QR or password) and polls until Steam approves.
    Emits ``challenge(url)`` for a QR code, ``need_code(type)`` when
    Steam Guard asks for a code, then ``done(tokens)`` or
    ``failed(text)``."""

    challenge = Signal(str)
    need_code = Signal(int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, auth, *, account: str = "", password: str = "",
                 remember: bool = False):
        super().__init__()
        self.auth = auth
        self.account = account
        self._password = password
        self.remember = remember
        self.stop = threading.Event()
        self._code: tuple[str, int] | None = None
        self._code_ready = threading.Event()

    def give_code(self, code: str, code_type: int) -> None:
        self._code = (code, code_type)
        self._code_ready.set()

    def run(self) -> None:
        try:
            if self.account:
                s = self.auth.begin_credentials(self.account, self._password,
                                                remember=self.remember)
                self._password = ""
                ct = s.needs_code()
                if ct is not None:
                    self.need_code.emit(ct)
                    while not self._code_ready.wait(0.2):
                        if self.stop.is_set():
                            return
                    if self.stop.is_set():
                        return
                    code, ct = self._code
                    self.auth.submit_code(s, code, ct)
            else:
                s = self.auth.begin_qr()
                self.challenge.emit(s.challenge_url)
            last = s.challenge_url
            while not self.stop.wait(max(s.interval, 1.0)):
                t = self.auth.poll(s)
                if s.challenge_url != last:
                    last = s.challenge_url
                    self.challenge.emit(last)
                if t is not None:
                    self.done.emit(t)
                    return
        except SteamFetchError as exc:
            self.failed.emit(exc.message())
        except Exception:
            logger.warning("Steam sign-in failed", exc_info=True)
            self.failed.emit(_t("steam_fetch.signin_failed",
                                "Steam sign-in didn't work."))
        finally:
            self._password = ""


class _FetchWorker(QThread):
    progress = Signal(str, int, int)
    finished_with = Signal(list, str)

    def __init__(self, open_source, plan, table, bank: Path,
                 oses: list[str]):
        super().__init__()
        self.open_source = open_source
        self.plan = plan
        self.table = table
        self.bank = bank
        self.oses = oses
        self.cancel = threading.Event()

    def run(self) -> None:
        from cdumm.steam_fetch.fetcher import fetch_plan
        src = None
        try:
            self.progress.emit(_t("steam_fetch.connecting",
                                  "Connecting to Steam…"), 0, 0)
            src = self.open_source()
            got = fetch_plan(src, self.table, self.bank, self.plan,
                             self.oses, cancel=self.cancel,
                             progress=lambda t, d, n: self.progress.emit(
                                 t, d, n))
            self.finished_with.emit(got, "")
        except SteamFetchError as exc:
            self.finished_with.emit([], exc.message())
        except Exception:
            logger.warning("Steam fetch failed", exc_info=True)
            self.finished_with.emit([], _t("steam_fetch.failed",
                                           "The fetch didn't work."))
        finally:
            if src is not None:
                try:
                    src.close()
                except Exception:
                    logger.debug("ignored", exc_info=True)


# ── the dialog ──────────────────────────────────────────────────────────

class SteamFetchDialog(QDialog):
    """``exec()`` returns Accepted when the player asked to Apply again
    after a fetch that got at least one table."""

    PAGE_PLAN, PAGE_SIGNIN, PAGE_FETCH, PAGE_DONE = range(4)

    def __init__(self, needs: list, parent=None, *, bank: Path | None = None,
                 table=None, source_factory=None, auth=None,
                 token_store=None):
        """``needs``: ``FetchNeed`` dicts from Apply. ``source_factory
        (tokens) -> DepotSource`` and ``auth`` are injectable for tests;
        by default the real Steam session and web sign-in are used."""
        super().__init__(parent)
        from cdumm.steam_fetch.bank import default_bank_dir
        from cdumm.steam_fetch.builds import load_builds
        from cdumm.steam_fetch.plan import FetchNeed
        from cdumm.steam_fetch.session import TokenStore
        self.setWindowTitle(_t("steam_fetch.title",
                               "Fetch old game data from Steam"))
        self.setMinimumWidth(560)
        self.bank = Path(bank) if bank is not None else default_bank_dir()
        self.table = table or load_builds(self.bank)
        self.needs = [n if isinstance(n, FetchNeed) else FetchNeed.from_dict(n)
                      for n in needs]
        self.oses = os_order()
        self._source_factory = source_factory
        self._auth = auth
        self._store = token_store or TokenStore
        self._tokens = None
        self._remember = False
        self._signin: _SignInWorker | None = None
        self._fetch: _FetchWorker | None = None
        self.results: list = []
        self.picked: dict[int, str] = {}

        self.pages = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self.pages)
        self.pages.addWidget(self._plan_page())
        self.pages.addWidget(self._signin_page())
        self.pages.addWidget(self._fetch_page())
        self.pages.addWidget(self._done_page())
        self._replan()

    # -- page 1: what would be fetched --------------------------------------

    def _plan_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        intro = QLabel(_t(
            "steam_fetch.intro",
            "Some byte-patch mods were made for an older game version. "
            "CDUMM can read them on this version once it has that "
            "version's data tables. It can download just those tables from "
            "Steam with your own Steam account (you own the game). They are "
            "kept in CDUMM's data folder; nothing in the game folder "
            "changes."))
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.plan_text = QTextBrowser()
        self.plan_text.setOpenLinks(False)
        v.addWidget(self.plan_text, 1)
        self.unknown_box = QWidget()
        self.unknown_form = QFormLayout(self.unknown_box)
        v.addWidget(self.unknown_box)
        self.every = QCheckBox(_t(
            "steam_fetch.every",
            "For mods that don't say their game version, check every "
            "version CDUMM knows (larger download)"))
        self.every.toggled.connect(self._replan)
        v.addWidget(self.every)
        self.signed_as = QLabel()
        v.addWidget(self.signed_as)
        row = QHBoxLayout()
        self.sign_out = QPushButton(_t("steam_fetch.sign_out", "Sign out"))
        self.sign_out.clicked.connect(self._on_sign_out)
        row.addWidget(self.sign_out)
        row.addStretch(1)
        self.not_now = QPushButton(_t("steam_fetch.not_now", "Not now"))
        self.not_now.clicked.connect(self.reject)
        self.go = QPushButton(_t("steam_fetch.go", "Fetch from Steam"))
        self.go.setDefault(True)
        self.go.clicked.connect(self._on_go)
        row.addWidget(self.not_now)
        row.addWidget(self.go)
        v.addLayout(row)
        for n in self.needs:
            if n.reason == "R-NOSOURCE":
                from cdumm.steam_fetch.plan import stated_versions
                if not stated_versions(n.stated, self.table):
                    self._add_picker(n)
        self.unknown_box.setVisible(self.unknown_form.rowCount() > 0)
        self.every.setVisible(self.unknown_form.rowCount() > 0)
        self._show_signed_in()
        return w

    def _add_picker(self, need) -> None:
        if any(r == need.mod_id for r in getattr(self, "_pickers", {})):
            return
        self._pickers = getattr(self, "_pickers", {})
        cb = QComboBox()
        cb.addItem(_t("steam_fetch.pick_none", "(not sure: skip)"), "")
        for r in reversed(self.table.rows):
            if r.fetchable():
                cb.addItem(r.label, r.version)
        cb.currentIndexChanged.connect(self._replan)
        self._pickers[need.mod_id] = cb
        self.unknown_form.addRow(
            _t("steam_fetch.pick_for", "Game version for “{mod}”:",
               mod=need.mod_name), cb)

    def _replan(self, *_a) -> None:
        from cdumm.steam_fetch.plan import estimate, held_index, make_plan
        self.picked = {mid: cb.currentData() for mid, cb in
                       getattr(self, "_pickers", {}).items()
                       if cb.currentData()}
        self.plan = make_plan(self.needs, self.table, self.oses,
                              picked=self.picked,
                              every_version=self.every.isChecked())
        size = estimate(self.plan, held_index(self.bank))
        lines = []
        for b in self.plan.builds:
            mods = ", ".join(sorted(b.mods))
            lines.append(f"<li><b>{_html(b.row.label)}</b>: "
                         f"{_html(', '.join(sorted(b.stems)))} "
                         f"<span style='color:gray'>(for {_html(mods)})"
                         f"</span></li>")
        html = ""
        if lines:
            html += (f"<p>{_t('steam_fetch.will_get', 'CDUMM would fetch:')}"
                     f"</p><ul>{''.join(lines)}</ul><p>"
                     + _t("steam_fetch.size", "About {size} to download.",
                          size=_mb(size)) + "</p>")
        seen = set()
        for need, v, why in self.plan.unreachable:
            if (v, why) in seen:
                continue
            seen.add((v, why))
            html += ("<p style='color:gray'>"
                     + _html(_t("steam_fetch.unreachable",
                                "Game {v}: {why}.", v=v, why=why)) + "</p>")
        if not lines:
            html += "<p>" + _t("steam_fetch.nothing",
                               "Nothing to fetch yet: pick a game version "
                               "above, or close this.") + "</p>"
        self.plan_text.setHtml(html)
        self.go.setEnabled(bool(self.plan.builds))

    def _show_signed_in(self) -> None:
        who = None
        try:
            who = self._store.signed_in_as()
        except Exception:
            logger.debug("ignored", exc_info=True)
        self.signed_as.setVisible(bool(who))
        self.sign_out.setVisible(bool(who))
        if who:
            self.signed_as.setText(_t("steam_fetch.signed_in_as",
                                      "Signed in to Steam as {who}.",
                                      who=who))

    def _on_sign_out(self) -> None:
        t = None
        try:
            t = self._store.load()
            self._store.clear()
        except Exception:
            logger.debug("ignored", exc_info=True)
        if t is not None:
            try:
                self._web_auth().revoke(t)
            except Exception:
                logger.debug("ignored", exc_info=True)
        self._show_signed_in()

    def _on_go(self) -> None:
        if self._source_factory is not None and self._auth is None:
            self._start_fetch(None)
            return
        t = None
        try:
            t = self._store.load()
        except Exception:  # noqa: BLE001 - a UI nicety must never crash the dialog
            t = None
        if t is not None:
            self._remember = True
            self._start_fetch(t)
            return
        self.pages.setCurrentIndex(self.PAGE_SIGNIN)
        if self._qr_ok:
            self._begin_qr()

    # -- page 2: sign in ----------------------------------------------------

    def _signin_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        note = QLabel(_t(
            "steam_fetch.signin_note",
            "Sign in with your Steam account. CDUMM sends your sign-in only "
            "to Steam and never saves your password. It shows up in your "
            "Steam account as “{device}”.", device=_device()))
        note.setWordWrap(True)
        v.addWidget(note)
        self.tabs = QTabWidget()
        # QR
        qr = QWidget()
        qv = QVBoxLayout(qr)
        self.qr_img = QLabel()
        self.qr_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_img.setMinimumSize(240, 240)
        self.qr_help = QLabel(_t(
            "steam_fetch.qr_help",
            "In the Steam mobile app: Steam Guard → Scan a QR code. Then "
            "approve the sign-in."))
        self.qr_help.setWordWrap(True)
        qv.addWidget(self.qr_img)
        qv.addWidget(self.qr_help)
        self._qr_ok = _qr_image("test") is not None
        if not self._qr_ok:
            self.qr_help.setText(_t(
                "steam_fetch.no_qr",
                "This copy of CDUMM can't draw QR codes (the segno package "
                "is missing). Use your name and password instead."))
        self.tabs.addTab(qr, _t("steam_fetch.tab_qr", "Steam app (QR code)"))
        # name and password
        pw = QWidget()
        f = QFormLayout(pw)
        self.account = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.code = QLineEdit()
        self.code_label = QLabel(_t("steam_fetch.code",
                                    "Steam Guard code:"))
        self.code.setVisible(False)
        self.code_label.setVisible(False)
        f.addRow(_t("steam_fetch.account", "Steam account name:"),
                 self.account)
        f.addRow(_t("steam_fetch.password", "Password:"), self.password)
        f.addRow(self.code_label, self.code)
        self.pw_go = QPushButton(_t("steam_fetch.sign_in", "Sign in"))
        self.pw_go.clicked.connect(self._on_password)
        f.addRow(self.pw_go)
        self.tabs.addTab(pw, _t("steam_fetch.tab_password",
                                "Name and password"))
        if not self._qr_ok:
            self.tabs.setCurrentIndex(1)
        self.tabs.currentChanged.connect(self._on_tab)
        v.addWidget(self.tabs, 1)
        self.remember = QCheckBox(_t(
            "steam_fetch.remember",
            "Stay signed in (kept in your system's credential store)"))
        self.remember.setVisible(self._store.available())
        v.addWidget(self.remember)
        self.signin_status = QLabel()
        self.signin_status.setWordWrap(True)
        v.addWidget(self.signin_status)
        row = QHBoxLayout()
        row.addStretch(1)
        back = QPushButton(_t("steam_fetch.cancel", "Cancel"))
        back.clicked.connect(self._cancel_signin)
        row.addWidget(back)
        v.addLayout(row)
        return w

    def _web_auth(self):
        if self._auth is None:
            from cdumm.steam_fetch.auth import WebAuth
            self._auth = WebAuth()
        return self._auth

    def _on_tab(self, i: int) -> None:
        self._stop_signin()
        if i == 0 and self._qr_ok:
            self._begin_qr()

    def _begin_qr(self) -> None:
        self._stop_signin()
        self.signin_status.setText(_t("steam_fetch.waiting",
                                      "Waiting for Steam…"))
        self._signin = _SignInWorker(self._web_auth())
        self._wire_signin()
        self._signin.start()

    def _on_password(self) -> None:
        if self._signin is not None and self.code.isVisible() \
                and self.code.text().strip():
            self._signin.give_code(self.code.text(), self._code_type)
            self.code.clear()
            self.signin_status.setText(_t("steam_fetch.waiting",
                                          "Waiting for Steam…"))
            return
        acct = self.account.text().strip()
        pw = self.password.text()
        self.password.clear()
        if not acct or not pw:
            return
        self._stop_signin()
        self._remember = self.remember.isChecked()
        self.signin_status.setText(_t("steam_fetch.waiting",
                                      "Waiting for Steam…"))
        self._signin = _SignInWorker(self._web_auth(), account=acct,
                                     password=pw, remember=self._remember)
        del pw
        self._wire_signin()
        self._signin.start()

    def _wire_signin(self) -> None:
        s = self._signin
        s.challenge.connect(self._on_challenge)
        s.need_code.connect(self._on_need_code)
        s.done.connect(self._on_signed_in)
        s.failed.connect(lambda text: self.signin_status.setText(
            redact.redact(text)))

    def _on_challenge(self, url: str) -> None:
        img = _qr_image(url)
        if img is not None:
            self.qr_img.setPixmap(QPixmap.fromImage(img))

    def _on_need_code(self, code_type: int) -> None:
        from cdumm.steam_fetch.auth import Guard
        self._code_type = code_type
        self.code.setVisible(True)
        self.code_label.setVisible(True)
        self.code.setFocus()
        self.signin_status.setText(
            _t("steam_fetch.code_email", "Enter the code Steam e-mailed you.")
            if code_type == Guard.EMAIL_CODE else
            _t("steam_fetch.code_app",
               "Enter the code from your Steam mobile app."))

    def _on_signed_in(self, tokens) -> None:
        self._remember = self._remember or self.remember.isChecked()
        self._stop_signin()
        self._start_fetch(tokens)

    def _stop_signin(self) -> None:
        if self._signin is not None:
            self._signin.stop.set()
            self._signin.give_code("", 0)
            self._signin.wait(3000)
            self._signin = None

    def _cancel_signin(self) -> None:
        self._stop_signin()
        self.pages.setCurrentIndex(self.PAGE_PLAN)

    # -- page 3: fetching ---------------------------------------------------

    def _fetch_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.fetch_text = QLabel()
        self.fetch_text.setWordWrap(True)
        self.bar = QProgressBar()
        v.addWidget(self.fetch_text)
        v.addWidget(self.bar)
        v.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.stop_btn = QPushButton(_t("steam_fetch.stop", "Stop"))
        self.stop_btn.clicked.connect(self._on_stop)
        row.addWidget(self.stop_btn)
        v.addLayout(row)
        return w

    def _open_source(self, tokens):
        if self._source_factory is not None:
            return self._source_factory(tokens)
        from cdumm.steam_fetch.session import SteamSession
        return SteamSession(tokens, self.table.app,
                            macos=self.oses[0] == "macos")

    def _start_fetch(self, tokens) -> None:
        self._tokens = tokens
        if tokens is not None and self._remember:
            try:
                self._store.save(tokens)
            except Exception:
                logger.debug("ignored", exc_info=True)
        self.pages.setCurrentIndex(self.PAGE_FETCH)
        self.bar.setRange(0, 0)
        self._fetch = _FetchWorker(lambda: self._open_source(tokens),
                                   self.plan, self.table, self.bank,
                                   self.oses)
        self._fetch.progress.connect(self._on_progress)
        self._fetch.finished_with.connect(self._on_fetched)
        self._fetch.start()

    def _on_progress(self, text: str, done: int, total: int) -> None:
        self.fetch_text.setText(text)
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        else:
            self.bar.setRange(0, 0)

    def _on_stop(self) -> None:
        if self._fetch is not None:
            self._fetch.cancel.set()
            self.stop_btn.setEnabled(False)

    def _on_fetched(self, results: list, error: str) -> None:
        self.results = results
        if self._fetch is not None:
            self._fetch.wait(5000)
            self._fetch = None
        self._end_session()
        lines = [r.summary() for r in results]
        if error:
            lines.append(error)
        self.done_text.setPlainText(redact.redact("\n".join(lines)))
        self.apply_again.setVisible(any(r.ok and r.fetched for r in results))
        self.pages.setCurrentIndex(self.PAGE_DONE)
        for r in results:
            logger.info("Steam fetch: %s", r.summary())

    def _end_session(self) -> None:
        """Revoke a token the player didn't ask CDUMM to keep, and drop
        every secret from memory and the scrubber."""
        t, self._tokens = self._tokens, None
        if t is not None and not self._remember:
            try:
                self._web_auth().revoke(t)
            except Exception:
                logger.debug("ignored", exc_info=True)
        if not self._remember:
            redact.forget_all()

    # -- page 4: done -------------------------------------------------------

    def _done_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.done_text = QTextBrowser()
        v.addWidget(self.done_text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton(_t("steam_fetch.close", "Close"))
        close.clicked.connect(self.reject)
        self.apply_again = QPushButton(_t("steam_fetch.apply_again",
                                          "Apply again"))
        self.apply_again.setDefault(True)
        self.apply_again.clicked.connect(self.accept)
        row.addWidget(close)
        row.addWidget(self.apply_again)
        v.addLayout(row)
        return w

    def done(self, r: int) -> None:
        self._stop_signin()
        if self._fetch is not None:
            self._fetch.cancel.set()
            self._fetch.wait(10000)
            self._fetch = None
            self._end_session()
        super().done(r)


def _device() -> str:
    from cdumm.steam_fetch.auth import DEVICE_NAME
    return DEVICE_NAME


def _html(s: str) -> str:
    import html
    return html.escape(str(s))


def _qr_image(text: str) -> QImage | None:
    """A QR code of ``text``, or None without ``segno``."""
    try:
        import segno
    except ImportError:
        return None
    import io
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="png", scale=6, border=2)
    img = QImage()
    img.loadFromData(buf.getvalue(), "PNG")
    return img


def offer_fetch(parent, needs: list, on_apply_again) -> None:
    """Open the dialog for Apply's ``fetch_needs`` (deferred, so it opens
    after Apply's own notices); ``on_apply_again()`` when the player
    asks."""
    if not needs:
        return

    def show():
        try:
            dlg = SteamFetchDialog(needs, parent)
        except Exception:
            logger.warning("Steam fetch dialog didn't open", exc_info=True)
            return
        if dlg.exec() == QDialog.DialogCode.Accepted:
            on_apply_again()
    QTimer.singleShot(0, show)
