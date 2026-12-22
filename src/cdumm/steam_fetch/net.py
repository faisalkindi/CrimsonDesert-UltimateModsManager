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

import http.client
import json
import logging
import random
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

from cdumm.steam_fetch.errors import SteamFetchError

logger = logging.getLogger(__name__)

__all__ = ["API", "Cdn", "Http"]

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


def plain_host(text: object) -> str | None:
    """The lower-case host name of ``text`` when that is nothing but
    ``host`` or ``host:port``, else None."""
    m = _HOST_RE.fullmatch(text) if isinstance(text, str) else None
    if m is None or len(m.group(1)) > 253 \
            or not 0 < int(m.group(2) or 443) < 65536:
        return None
    return m.group(1).lower()


def _read(r, limit: int, what: str) -> bytes:
    """The whole body of ``r``, at most ``limit`` bytes. ``read(n)`` doesn't
    report a body cut short, so the length is checked here."""
    out = bytearray()
    while len(out) <= limit:
        got = r.read(min(limit + 1 - len(out), 1 << 20))
        if not got:
            break
        out += got
    if len(out) > limit:
        raise SteamFetchError("network", f"{what}: the answer is larger than "
                              f"it should be")
    left = getattr(r, "length", None)
    if left:
        raise http.client.IncompleteRead(b"", left)
    return bytes(out)


class Http:
    """Blocking HTTPS GET/POST. ``allow_http`` is for tests only (a local
    server on 127.0.0.1)."""

    def __init__(self, timeout: float = 30.0, allow_http: bool = False):
        self.timeout = timeout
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
                urllib.request.HTTPSHandler(context=make_ssl_context()),
                _NoRedirect)
        return self._opener.open(req, timeout=self.timeout)

    def _open(self, req: urllib.request.Request, what: str,
              limit: int = MAX_ANSWER) -> bytes:
        at = urllib.parse.urlsplit(req.full_url)
        if at.scheme != "https" and not (
                self.allow_http and at.scheme == "http"
                and at.hostname == "127.0.0.1"):
            raise SteamFetchError("network", f"{what}: refused a non-HTTPS "
                                  f"address")
        req.add_header("User-Agent", USER_AGENT)
        self._tl.eresult = None
        try:
            with self._open_url(req) as r:
                self._note_eresult(r.headers)
                return _read(r, limit, what)
        except urllib.error.HTTPError as exc:
            code = exc.code
            self._note_eresult(exc.headers)
            exc.close()
            if code in (401, 403):
                raise SteamFetchError("access", f"{what}: HTTP {code}") \
                    from None
            if code == 429:
                raise SteamFetchError("ratelimit", f"{what}: HTTP 429") \
                    from None
            if code == 404:
                raise SteamFetchError("chunk", f"{what}: HTTP 404") from None
            raise SteamFetchError("network", f"{what}: HTTP {code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError,
                ValueError) as exc:
            raise SteamFetchError("network", f"{what}: "
                                  f"{type(exc).__name__}") from None

    def get(self, url: str, what: str, params: dict | None = None, *,
            limit: int = MAX_ANSWER) -> bytes:
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None})
        return self._open(urllib.request.Request(url, method="GET"), what,
                          limit)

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
    directory, those in :data:`CM_DOMAINS` only: they get the token."""
    got = http.get_json(f"{API}/ISteamDirectory/GetCMListForConnect/v1/"
                        f"?cellid=0", "Steam's server list")
    rows = (got.get("response") or {}).get("serverlist") or []
    out = [r["endpoint"] for r in rows
           if isinstance(r, dict) and r.get("type") == "websockets"
           and (plain_host(r.get("endpoint")) or "").endswith(CM_DOMAINS)]
    if not out:
        raise SteamFetchError("network", "Steam named no websocket server")
    return out


def cdn_hosts(http: Http, app: int) -> list[str]:
    """``https://<host>`` content servers that may serve ``app``."""
    got = http.get_json(f"{API}/IContentServerDirectoryService/"
                        f"GetServersForSteamPipe/v1/?cell_id=0",
                        "Steam's content servers")
    out = []
    for s in (got.get("response") or {}).get("servers") or []:
        if not isinstance(s, dict) or s.get("type") not in ("CDN",
                                                            "SteamCache"):
            continue
        allowed = s.get("allowed_app_ids")
        if allowed and app not in [int(a) for a in allowed]:
            continue
        if s.get("https_support") not in ("mandatory", "optional"):
            continue
        host = s.get("vhost") or s.get("host")
        if plain_host(host):
            out.append(f"https://{host}")
    if not out:
        raise SteamFetchError("network", "Steam named no content server")
    return out


class Cdn:
    """GETs from content servers, trying another host on a failure."""

    def __init__(self, hosts: list[str], http: Http, *, retries: int = 3):
        if not hosts:
            raise SteamFetchError("network", "no content server")
        self.hosts = list(hosts[:4])
        random.shuffle(self.hosts)
        self.http = http
        self.retries = retries
        self._i = 0
        self._lock = threading.Lock()
        self.bytes = 0

    def get(self, path: str, what: str, *, limit: int) -> bytes:
        last: SteamFetchError | None = None
        for _ in range(self.retries):
            with self._lock:
                host = self.hosts[self._i % len(self.hosts)]
                self._i += 1
            try:
                got = self.http.get(f"{host}/{path}", what, limit=limit)
                with self._lock:
                    self.bytes += len(got)
                return got
            except SteamFetchError as exc:
                if exc.kind == "access":
                    raise
                last = exc
                logger.info("%s from a content server failed (%s); trying "
                            "another", what, exc.detail)
        raise last or SteamFetchError("chunk", what)
