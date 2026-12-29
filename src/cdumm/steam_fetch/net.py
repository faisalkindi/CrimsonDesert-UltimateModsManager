"""HTTPS to Steam: the Web API and the content servers (CDN).

Three kinds of host are contacted, all over TLS and none of them through a
redirect (every redirect is refused):

* ``api.steampowered.com``, the only one that ever sees a sign-in form;
* the connection managers it names (:func:`cm_hosts`), which get the
  sign-in token: only hosts under Steam's own domains are accepted;
* the content servers it names (:func:`cdn_hosts`). Some are other
  companies' CDNs working for Steam (``steampipe.akamaized.net``, seen
  2026-12-18), so any well-formed host name is accepted. They get no
  account data, only a manifest's request code, and every byte they send
  is checked against the manifest.

TLS uses certifi's roots (``engine.ssl_ctx``), which a frozen macOS build
needs. Every answer is read up to a limit. Errors become
:class:`SteamFetchError` with a message CDUMM writes: an ``HTTPError``
names its URL, and a manifest URL holds a request code.
"""
from __future__ import annotations

import email.utils
import http.client
import json
import logging
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.waits import Clock, Gone, never, run_waiting

logger = logging.getLogger(__name__)

__all__ = ["API", "Cdn", "Http", "Trouble"]

API = "https://api.steampowered.com"
USER_AGENT = "CDUMM (Crimson Desert mod manager)"
#: The most CDUMM reads of a Web API answer (Steam's server lists, the
#: largest ones it asks for, are about 12 kB).
MAX_ANSWER = 4_000_000
#: Domains a connection manager may be in. All 60 of the saved
#: ``GetCMListForConnect`` answer (2026-12-18) are in the first; the
#: second is Steam's older name for them.
CM_DOMAINS = (".steamserver.net", ".steampowered.com")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_RE = re.compile(rf"({_LABEL}(?:\.{_LABEL})+)(?::(\d{{1,5}}))?",
                      re.IGNORECASE)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect becomes an ``HTTPError``: urllib would follow one to any
    host, and from https to http."""

    def redirect_request(self, *_a, **_kw):
        return None


def _noting(cls, seen):
    """The connection class ``cls`` that calls ``seen(socket)`` once it is
    connected."""
    class Noting(cls):
        def connect(self):
            super().connect()
            seen(self.sock)
    return Noting


class _HttpHandler(urllib.request.HTTPHandler):
    def __init__(self, seen):
        super().__init__()
        self._seen = seen

    def http_open(self, req):
        return self.do_open(_noting(http.client.HTTPConnection, self._seen),
                            req)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def __init__(self, seen, context):
        super().__init__(context=context)
        self._seen = seen
        self._ctx = context

    def https_open(self, req):
        return self.do_open(_noting(http.client.HTTPSConnection, self._seen),
                            req, context=self._ctx)


def _hang_up(sock: socket.socket) -> None:
    """End the connection under a call that is still reading. The plain
    socket's ``shutdown``: the TLS one would change the object the reading
    thread uses."""
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass                            # it has ended already


def plain_host(text: object) -> str | None:
    """The lower-case host name of ``text`` when that is nothing but
    ``host`` or ``host:port``, else None."""
    m = _HOST_RE.fullmatch(text) if isinstance(text, str) else None
    if m is None or len(m.group(1)) > 253 \
            or not 0 < int(m.group(2) or 443) < 65536:
        return None
    return m.group(1).lower()


def _read(r, limit: int, what: str, until: float, gone=None) -> bytes:
    """The whole body of ``r``, at most ``limit`` bytes, by ``until``
    (``time.monotonic()``), and only while ``gone`` isn't set. ``read1``
    returns after one socket read, so a server that sends a byte now and
    then is noticed; a body cut short isn't reported by it, so the length
    is checked here."""
    out = bytearray()
    size = r.length
    while len(out) <= limit and (size is None or len(out) < size):
        got = r.read1(min(limit + 1 - len(out), 1 << 16))
        if not got:
            break
        out += got
        if time.monotonic() > until or (gone is not None and gone.is_set()):
            raise SteamFetchError("network", f"{what}: the answer took too "
                                  f"long")
    if len(out) > limit:
        raise SteamFetchError("network", f"{what}: the answer is larger than "
                              f"it should be", broken=True)
    if size is not None and len(out) < size:
        raise http.client.IncompleteRead(b"", size - len(out))
    return bytes(out)


def _retry_after(headers) -> float | None:
    """The seconds a ``Retry-After`` header (a number or a date) asks for."""
    got = (headers.get("Retry-After") or "").strip() if headers else ""
    if not got:
        return None
    if got.isascii() and got.isdigit():
        return float(got[:9])
    try:
        at = email.utils.parsedate_to_datetime(got).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return max(at - time.time(), 0.0)


def _via(headers) -> str:
    """Which cache answered, for the log."""
    out = []
    for name in ("Server", "Via", "X-Cache"):
        got = (headers.get(name) or "") if headers else ""
        if got:
            out.append(f"{name}: {re.sub(r'[^ -~]', '?', got)[:60]}")
    return "; ".join(out)


class Http:
    """Blocking HTTPS GET/POST. ``timeout`` is for each socket step,
    ``total`` for a whole answer, headers included (seconds).
    ``allow_http`` is for tests only (a local server on 127.0.0.1)."""

    def __init__(self, timeout: float = 20.0, allow_http: bool = False,
                 total: float = 60.0):
        self.timeout = timeout
        self.total = total
        self.allow_http = allow_http
        self._opener = None
        self._tl = threading.local()

    def eresult(self) -> int | None:
        """The ``X-eresult`` header of this thread's last answer (Steam's
        Web API reports a failed call with HTTP 200, an empty response and
        this header), or None when it had none."""
        return getattr(self._tl, "eresult", None)

    def _note_eresult(self, headers) -> None:
        got = headers.get("X-eresult") if headers is not None else None
        try:
            self._tl.eresult = int(got) if got is not None else None
        except ValueError:
            self._tl.eresult = None

    def _open_url(self, req: urllib.request.Request):
        if self._opener is None:
            from cdumm.engine.ssl_ctx import make_ssl_context
            self._opener = urllib.request.build_opener(
                _HttpHandler(self._connected),
                _HttpsHandler(self._connected, make_ssl_context()),
                _NoRedirect)
        return self._opener.open(req, timeout=self.timeout)

    def _connected(self, sock: socket.socket) -> None:
        gone = getattr(self._tl, "gone", None)
        if gone is not None:
            gone.then(lambda: _hang_up(sock))

    def _timed(self, req: urllib.request.Request, what: str, limit: int,
               total: float) -> bytes:
        """:meth:`_open` on a thread of its own, for at most ``total``
        seconds; :meth:`eresult` answers in this thread."""
        er: list = []

        def call(gone: Gone) -> bytes:
            try:
                return self._open(req, what, limit, total=total, gone=gone)
            finally:
                er.append(self.eresult())
        self._tl.eresult = None
        try:
            return run_waiting(call, what, total)
        finally:
            self._tl.eresult = er[0] if er else None

    def _open(self, req: urllib.request.Request, what: str,
              limit: int = MAX_ANSWER, *, total: float | None = None,
              gone: Gone | None = None) -> bytes:
        total = total or self.total
        if gone is None:
            return self._timed(req, what, limit, total)
        until = time.monotonic() + total
        at = urllib.parse.urlsplit(req.full_url)
        if at.scheme != "https" and not (
                self.allow_http and at.scheme == "http"
                and at.hostname == "127.0.0.1"):
            raise SteamFetchError("network", f"{what}: refused a non-HTTPS "
                                  f"address")
        req.add_header("User-Agent", USER_AGENT)
        self._tl.eresult = None
        self._tl.gone = gone
        try:
            with self._open_url(req) as r:
                self._note_eresult(r.headers)
                return _read(r, limit, what, until, gone)
        except urllib.error.HTTPError as exc:
            code = exc.code
            self._note_eresult(exc.headers)
            wait, via = _retry_after(exc.headers), _via(exc.headers)
            exc.close()
            kind = {401: "access", 403: "access", 429: "ratelimit",
                    404: "chunk"}.get(code, "network")
            raise SteamFetchError(kind, f"{what}: HTTP {code}", status=code,
                                  retry_after=wait, via=via) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError,
                ValueError) as exc:
            raise SteamFetchError(
                "network", f"{what}: {type(exc).__name__}",
                broken=isinstance(exc, http.client.IncompleteRead)
            ) from None

    def get(self, url: str, what: str, params: dict | None = None, *,
            limit: int = MAX_ANSWER, total: float | None = None,
            gone=None) -> bytes:
        """``total``: seconds for the whole answer; ``gone`` (a ``Gone``):
        hang up once it is set."""
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None})
        req = urllib.request.Request(url, method="GET")
        if total is None and gone is None:
            return self._open(req, what, limit)
        return self._open(req, what, limit, total=total, gone=gone)

    def post(self, url: str, fields: dict, what: str) -> bytes:
        body = urllib.parse.urlencode(
            {k: v for k, v in fields.items() if v is not None}).encode()
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        return self._open(req, what)

    def get_json(self, url: str, what: str,
                 params: dict | None = None) -> dict:
        return self._json(self.get(url, what, params), what)

    def post_json(self, url: str, fields: dict, what: str) -> dict:
        return self._json(self.post(url, fields, what), what)

    @staticmethod
    def _json(raw: bytes, what: str) -> dict:
        try:
            got = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SteamFetchError("network", f"{what}: Steam's answer "
                                  f"wasn't JSON") from None
        if not isinstance(got, dict):
            raise SteamFetchError("network", f"{what}: unexpected answer")
        return got


def cm_hosts(http: Http) -> list[str]:
    """Websocket connection managers (``host:port``) from Steam's
    directory, those in :data:`CM_DOMAINS` only: they get the token.
    Steam's order, spread over sites, so that the first few aren't all
    at one site a player's network can't reach."""
    got = http.get_json(f"{API}/ISteamDirectory/GetCMListForConnect/v1/"
                        f"?cellid=0", "Steam's server list")
    rows = (got.get("response") or {}).get("serverlist") or []
    out = [r["endpoint"] for r in rows
           if isinstance(r, dict) and r.get("type") == "websockets"
           and (plain_host(r.get("endpoint")) or "").endswith(CM_DOMAINS)]
    if not out:
        raise SteamFetchError("network", "Steam named no websocket server")
    return _spread(out)


def _spread(hosts: list[str]) -> list[str]:
    """``hosts`` in the same order, but one of each site in turn. Names
    that differ only in digits (and the port) are one site."""
    sites: dict[str, list[str]] = {}
    for h in hosts:
        sites.setdefault(re.sub(r"\d+", "", h), []).append(h)
    out: list[str] = []
    while sites:
        for name in list(sites):
            out.append(sites[name].pop(0))
            if not sites[name]:
                del sites[name]
    return out


def _number(v: object) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def cdn_hosts(http: Http, app: int) -> list[str]:
    """``https://<host>`` content servers that may serve ``app``, the least
    loaded first by Steam's own figure. Servers of one site (names that
    differ only in digits) are spread out, so one unwell site isn't all of
    the first few."""
    got = http.get_json(f"{API}/IContentServerDirectoryService/"
                        f"GetServersForSteamPipe/v1/?cell_id=0",
                        "Steam's content servers")
    rows: dict[str, float] = {}
    for s in (got.get("response") or {}).get("servers") or []:
        if not isinstance(s, dict) or s.get("type") not in ("CDN",
                                                            "SteamCache"):
            continue
        allowed = s.get("allowed_app_ids")
        if allowed and app not in [int(a) for a in allowed]:
            continue
        if s.get("https_support") not in ("mandatory", "optional"):
            continue
        if s.get("steam_china_only") or s.get("use_as_proxy"):
            continue
        host = s.get("vhost") or s.get("host")
        if plain_host(host):
            rows.setdefault(f"https://{host}", _number(
                s.get("weighted_load", s.get("load"))))
    if not rows:
        raise SteamFetchError("network", "Steam named no content server")
    return _spread(sorted(rows, key=rows.__getitem__))[:MAX_HOSTS]


#: How many content servers CDUMM keeps in mind.
MAX_HOSTS = 20
#: Tries for one file part, and the seconds after which no further one
#: starts; always ``ANOTHER_S`` more than one answer may take, so that a slow
#: server isn't the only one asked. With no good answer from any server for
#: ``OUTAGE_S``, a part gets ``FEW_TRIES``.
MAX_TRIES = 10
FEW_TRIES = 4
PART_S = 180.0
ANOTHER_S = 60.0
OUTAGE_S = 240.0
#: The first failures go to another server at once; then a pause, doubling
#: up to ``MAX_PAUSE_S``, between half and all of it (so that parallel
#: downloads don't come back together).
FREE_TRIES = 3
MAX_PAUSE_S = 16.0
#: How long a server is set aside after its 1st, 2nd, ... failure in a row.
REST_S = (30.0, 60.0, 120.0)
#: How many servers must refuse access, or not have a file, to believe it.
AGREE = 3
#: Seconds between two looks at Steam's server list.
REFRESH_S = 60.0


@dataclass
class _Host:
    url: str
    order: int
    fails: int = 0              # in a row
    rest: float = 0.0           # until then, used only when no other is left
    closed: float = 0.0         # its Retry-After: until then, not used at all
    busy: int = 0               # downloads it is serving now
    served: int = 0
    failed: int = 0

    @property
    def name(self) -> str:
        return self.url.split("://", 1)[-1]


@dataclass(frozen=True)
class Trouble:
    """What a download is waiting for: ``why`` the last try failed ("HTTP
    503"), the try coming next, and the pause before it."""
    why: str
    next_try: int
    tries: int
    pause: float


class Cdn:
    """GETs from content servers. A server that fails is set aside for a
    while and another one is asked. Safe to use from several threads."""

    def __init__(self, hosts: list[str], http: Http, *, refresh=None,
                 clock: Clock | None = None, rand=random.random):
        """``refresh()``: Steam's current server list."""
        if not hosts:
            raise SteamFetchError("network", "no content server")
        self.http = http
        self.clock = clock or Clock()
        self.bytes = 0
        self._refresh = refresh
        self._rand = rand
        self._lock = threading.Lock()
        self._hosts = {h: _Host(h, i)
                       for i, h in enumerate(hosts[:MAX_HOSTS])}
        self._listed = self.clock.now()
        self._sick_since: float | None = None

    @property
    def hosts(self) -> list[str]:
        with self._lock:
            return list(self._hosts)

    def _pick(self, skip: set[str]) -> tuple[_Host | None, bool, float]:
        """``(server, whether it isn't set aside, seconds until it may be
        asked)``, among those not in ``skip``; one that is set aside only
        when there is no other."""
        now = self.clock.now()
        with self._lock:
            some = [h for h in self._hosts.values() if h.url not in skip]
            if not some:
                return None, False, 0.0
            h = min(some, key=lambda h: (
                max(h.closed - now, 0.0), max(h.rest - now, 0.0), h.fails,
                h.busy, h.order))
            return h, max(h.rest, h.closed) <= now, max(h.closed - now, 0.0)

    def _note(self, h: _Host, exc: SteamFetchError | None) -> None:
        """Keep how a try on ``h`` ended."""
        now = self.clock.now()
        with self._lock:
            if exc is None:
                h.served += 1
                h.fails = 0
                h.rest = 0.0
                self._sick_since = None
                return
            h.failed += 1
            if exc.kind in ("access", "chunk"):
                return                 # about this one file, not the server
            if self._sick_since is None:
                self._sick_since = now
            h.rest = now + REST_S[min(h.fails, len(REST_S) - 1)]
            h.fails += 1
            if exc.retry_after:
                h.closed = max(h.closed, now + exc.retry_after)

    def forget_outage(self) -> None:
        """Give the next parts all their tries: nobody was asked for a
        while, so how long the servers have been unwell isn't known."""
        with self._lock:
            self._sick_since = None

    def renew(self, stopped=never) -> None:
        """Ask Steam for its servers again when half of them are set aside,
        at most once a minute. New ones join; known ones keep their
        record."""
        now = self.clock.now()
        with self._lock:
            sick = sum(h.rest > now for h in self._hosts.values())
            if self._refresh is None or now - self._listed < REFRESH_S \
                    or 2 * sick < len(self._hosts):
                return
            self._listed = now
        try:
            hosts = self._refresh()
        except SteamFetchError as exc:
            if stopped():
                raise SteamFetchError("cancelled") from None
            logger.info("Steam's server list didn't come again (%s)",
                        exc.detail)
            return
        with self._lock:
            old = self._hosts
            self._hosts = {u: old.get(u) or _Host(u, i)
                           for i, u in enumerate(hosts[:MAX_HOSTS])}
            new = len(set(self._hosts) - set(old))
        logger.info("Steam's server list was read again: %d new server(s)",
                    new)

    def health(self) -> str:
        """Each server used and how it did, for the log."""
        with self._lock:
            return ", ".join(f"{h.name} {h.served} ok/{h.failed} failed"
                             for h in self._hosts.values()
                             if h.served or h.failed) or "none used"

    def get(self, path: str, what: str, *, limit: int, stopped=never,
            check=None, notice=None, total: float | None = None):
        """The bytes at ``path``, or ``check(bytes)``; ``check`` raises
        ``verify`` for bytes that aren't right, which counts against the
        server too. ``stopped()``: give up at once. ``notice(Trouble)`` is
        called before every further try, ``notice(None)`` when it is over.
        ``total``: seconds one answer may take."""
        try:
            return self._get(path, what, limit, stopped, check, notice, total)
        finally:
            if notice is not None:
                notice(None)

    def _get(self, path, what, limit, stopped, check, notice, total):
        start = self.clock.now()
        skip: set[str] = set()         # tried in this round
        refused: dict[str, set[str]] = {"access": set(), "chunk": set()}
        asked: set[str] = set()
        whys: list[str] = []
        one = total or self.http.total
        part_s = max(PART_S, one + ANOTHER_S)
        answered = False
        last: SteamFetchError | None = None

        def tried() -> str:
            seen = ", ".join(sorted(set(whys))) or "every server asks to wait"
            return (f"{what}: {seen} from {len(asked)} server(s) in {n} "
                    f"tries")
        bad = pauses = n = 0
        while True:
            if stopped():
                raise SteamFetchError("cancelled")
            now = self.clock.now()
            with self._lock:
                outage = (self._sick_since is not None
                          and now - self._sick_since > OUTAGE_S)
                hosts = set(self._hosts)
            tries = FEW_TRIES if outage else MAX_TRIES
            if last is not None:
                for kind, by in refused.items():
                    if len(by) >= min(AGREE, len(hosts)):
                        raise last if last.kind == kind else SteamFetchError(
                            kind, f"{what}: {len(by)} servers said so")
                if bad >= 3:
                    raise last
                if hosts <= refused["access"] | refused["chunk"]:
                    # all of them, but not for the same reason
                    raise SteamFetchError(
                        "access" if len(refused["access"])
                        > len(refused["chunk"]) else "chunk", tried())
                if n >= tries or now - start >= part_s:
                    break
                self.renew(stopped)
            never_again = refused["access"] | refused["chunk"]
            h, fresh, closed = self._pick(skip | never_again)
            if h is None:
                skip.clear()           # another round
                h, _fresh, closed = self._pick(never_again)
                fresh = False
            if h is None:
                break
            pause = closed
            if last is not None and (n >= FREE_TRIES or not fresh):
                pause = max(pause, min(2.0 ** pauses, MAX_PAUSE_S)
                            * (0.5 + 0.5 * self._rand()))
                pauses += 1
            if now + pause - start > part_s:
                break
            if last is not None and notice is not None:
                notice(Trouble(whys[-1], n + 1, tries, pause))
            if pause:
                self.clock.sleep(pause, stopped)
            n += 1
            skip.add(h.url)
            asked.add(h.url)
            t0 = time.monotonic()
            with self._lock:
                h.busy += 1
            try:
                got = run_waiting(
                    lambda gone, u=h.url: self.http.get(
                        f"{u}/{path}", what, limit=limit, total=total,
                        gone=gone),
                    what, one, stopped)
                with self._lock:
                    self.bytes += len(got)
                if check is not None:
                    got = check(got)
            except SteamFetchError as exc:
                if exc.kind in ("cancelled", "decoder"):
                    raise
                last = exc
                self._note(h, exc)
                if exc.kind in refused:
                    refused[exc.kind].add(h.url)
                bad += exc.kind == "verify"
                answered |= (exc.status is not None or exc.broken
                             or exc.kind == "verify")
                whys.append(f"HTTP {exc.status}" if exc.status else
                            "damaged data" if exc.kind == "verify" else
                            "a broken answer" if exc.broken else
                            "no answer")
                logger.info(
                    "%s: try %d, %s: %s after %.1f s%s%s", what, n, h.name,
                    exc.detail.removeprefix(f"{what}: "),
                    time.monotonic() - t0,
                    "" if exc.retry_after is None
                    else f"; Retry-After {exc.retry_after:.0f} s",
                    f" [{exc.via}]" if exc.via else "")
                continue
            finally:
                with self._lock:
                    h.busy -= 1
            self._note(h, None)
            return got
        # every try, or all the time, is used up
        raise SteamFetchError("busy" if answered or not whys else "network",
                              tried())
