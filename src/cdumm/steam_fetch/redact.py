"""Keep Steam secrets out of logs.

Every secret (sign-in tokens, the account name, depot keys, manifest
request codes, sign-in session ids) is registered here the moment
CDUMM receives it and dropped when the work it belongs to ends: each
sign-in, fetch and sign-out keeps its own in a :class:`Scope`, so one that
ends late never unmasks what a newer one still uses. :class:`RedactFilter`
sits on the ``cdumm.steam_fetch`` loggers and rewrites any record that
holds a registered value, a JWT-shaped string, or a ``key=value`` pair
whose key names a secret. Manifest ids and chunk hashes are not secret
and stay readable: they are what makes a failed fetch diagnosable.

:func:`install_handlers` also puts a lighter filter on the root logger's
handlers (``cdumm.log``, the console; the bug report and the one-click
GitHub report read ``cdumm.log``), so a secret logged by any other
module, the crash handler included, is masked too. That one masks only
registered secrets and the JWT / QR-link / manifest-code shapes, not
``key=value`` pairs: the rest of CDUMM logs record keys and offsets that
way.
"""
from __future__ import annotations

import logging
import re
import threading

__all__ = ["RedactFilter", "Scope", "forget", "install", "install_handlers",
           "redact", "register"]

_LOCK = threading.Lock()
#: Each secret and who holds it (:class:`Scope` objects, or None for a
#: secret registered outside any); it is masked while anyone does.
_SECRETS: dict[str, set] = {}
#: Secrets too short to mask as substrings (Steam account names can have
#: 3 characters): masked only as whole words.
_WORDS: dict[str, set] = {}
_TL = threading.local()

#: ``eyJ...`` JSON Web Tokens (Steam's access and refresh tokens).
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}"
                    r"\.[A-Za-z0-9_\-]{6,}")
#: A Steam mobile-app sign-in link (it carries the sign-in session).
QR_RE = re.compile(r"https?://s\.team/q/\S+", re.IGNORECASE)
_KV_RE = re.compile(
    r"(?i)\b(password|passwd|token|refresh_token|access_token|code|"
    r"auth_code|guard_code|key|depot_key|client_id|request_id|steamid|"
    r"account_name|account)\b(\s*[=:]\s*)(['\"]?)[^\s,'\";&}]+")
#: A manifest URL ends with its request code.
_MANIFEST_RE = re.compile(r"(/manifest/\d+/5/)\d+")

MASK = "<redacted>"


class Scope:
    """The secrets of one piece of work. While ``with scope:`` runs, what
    this thread registers belongs to ``scope``; :meth:`close` drops all of
    it, except what another scope holds too. A scope can be entered again,
    also on another thread (a sign-in's scope passes to its fetch)."""

    def __enter__(self) -> None:
        self._outer = getattr(_TL, "scope", None)
        _TL.scope = self

    def __exit__(self, *_exc) -> None:
        _TL.scope = self._outer

    def close(self) -> None:
        with _LOCK:
            for held in (_SECRETS, _WORDS):
                for s in list(held):
                    _drop(held, s, self)


def _drop(held: dict[str, set], s: str, who) -> None:
    owners = held.get(s)
    if owners is not None:
        owners.discard(who)
        if not owners:
            del held[s]


def register(*values: object) -> None:
    """Treat each value as a secret: 4+ characters anywhere in a line, 3
    characters as a whole word."""
    who = getattr(_TL, "scope", None)
    with _LOCK:
        for v in values:
            if v is None:
                continue
            s = (bytes(v).hex() if isinstance(v, (bytes, bytearray))
                 else str(v))
            if len(s) >= 4:
                _SECRETS.setdefault(s, set()).add(who)
            elif len(s) == 3:
                _WORDS.setdefault(s, set()).add(who)


def forget(*values: object) -> None:
    """Drop values this thread's scope registered."""
    who = getattr(_TL, "scope", None)
    with _LOCK:
        for v in values:
            if v is None:
                continue
            s = (bytes(v).hex() if isinstance(v, (bytes, bytearray))
                 else str(v))
            _drop(_SECRETS, s, who)
            _drop(_WORDS, s, who)


def forget_all() -> None:
    with _LOCK:
        _SECRETS.clear()
        _WORDS.clear()


def _known(text: str) -> str:
    """Registered secrets and the secret shapes, not ``key=value``."""
    with _LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
        words = sorted(_WORDS)
    for s in secrets:
        if s in text:
            text = text.replace(s, MASK)
    for w in words:
        if w in text:
            text = re.sub(r"(?<!\w)" + re.escape(w) + r"(?!\w)", MASK, text)
    text = JWT_RE.sub(MASK, text)
    text = QR_RE.sub("https://s.team/q/" + MASK, text)
    return _MANIFEST_RE.sub(r"\1" + MASK, text)


def redact(text: str) -> str:
    """``text`` with every secret replaced by ``<redacted>``."""
    if not text:
        return text
    text = _known(text)
    return _KV_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + MASK,
                      text)


def _has_secrets() -> bool:
    with _LOCK:
        return bool(_SECRETS or _WORDS)


class RedactFilter(logging.Filter):
    """Rewrites a record's message (args included) through :func:`redact`
    and drops its traceback text's secrets too."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad log format must still be scrubbed
            msg = str(record.msg)
        record.msg = redact(msg)
        record.args = None
        if record.exc_info:
            import traceback
            record.exc_text = redact("".join(
                traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return True


class _HandlerFilter(logging.Filter):
    """The root handlers' filter: :func:`_known` only, and a record is
    rewritten only when that changes it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad log format must still be scrubbed
            msg = str(record.msg)
        red = _known(msg)
        if red != msg:
            record.msg = red
            record.args = None
        if record.exc_info and _has_secrets():
            import traceback
            text = "".join(traceback.format_exception(*record.exc_info))
            red = _known(text)
            if red != text:
                record.exc_text = red.rstrip("\n")
        return True


def install_handlers() -> None:
    """Put the light filter on every handler of the root logger (once
    each). Called when a fetch starts, after ``main`` set up logging."""
    for h in logging.getLogger().handlers:
        if not any(isinstance(f, _HandlerFilter) for f in h.filters):
            h.addFilter(_HandlerFilter())


_INSTALLED: set[str] = set()


def install(*names: str) -> None:
    """Put a :class:`RedactFilter` on ``cdumm.steam_fetch`` and the named
    loggers, and keep the HTTP/websocket libraries' own debug logs off."""
    for name in ("cdumm.steam_fetch", *names):
        if name in _INSTALLED:
            continue
        lg = logging.getLogger(name)
        lg.addFilter(RedactFilter())
        _INSTALLED.add(name)
    for lib in ("websocket", "urllib3", "http.client"):
        logging.getLogger(lib).setLevel(logging.WARNING)
