"""A minimal Steam connection-manager (CM) client over a websocket.

It signs in with the account name and the refresh token from
``auth`` (never a password), then asks for depot keys and manifest
request codes, which Steam gives only to an account that owns the game.

Each websocket frame is one message: ``u32 EMsg | 0x80000000`` (the
protobuf flag), ``u32`` header length, a ``CMsgProtoBufHeader``, the
body. ``Multi`` (EMsg 1) wraps several, optionally gzip'd. EMsg values
and field numbers are from SteamKit and the MIT
``solsticegamestudios/steam`` fork; the tests pin each one.

The transport is injected (``send(bytes)``, ``recv(timeout) -> bytes``,
``close()``), so tests drive this with canned messages.
"""
from __future__ import annotations

import logging
import struct
import time
import zlib

from cdumm.steam_fetch import pb
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.waits import TICK, never

logger = logging.getLogger(__name__)

__all__ = ["CMClient", "EMsg", "WebSocketTransport"]

PROTO_MASK = 0x80000000
PROTOCOL_VERSION = 65580
#: CMsgClientLogon.obfuscated_private_ip: a fixed, CDUMM-only logon id so
#: CDUMM's session doesn't replace the player's own Steam client's
#: (SteamKit: two sessions with one logon id kick each other).
LOGON_ID = 0x43444D4D            # "CDMM"
#: An individual account in the public universe, account id unset.
ANON_INDIVIDUAL = 0x0110000100000000
OS_WINDOWS_10 = 16
OS_MACOS = -102                  # EOSType.MacOS (any version)
JOB_NONE = 0xFFFFFFFFFFFFFFFF

#: The most one unpacked ``Multi`` bundle may hold, and how deep bundles
#: may nest (Steam's hold plain messages).
MAX_BUNDLE = 16_000_000
MAX_NESTING = 3

EResult_OK = 1
ER_REVOKED = 26
#: ``EAuthTokenRevokeAction``: log out and forget the device
REVOKE_PERMANENT = 1
#: EResult values CDUMM names in words.
ERESULT = {2: "Fail", 3: "NoConnection", 5: "InvalidPassword",
           6: "LoggedInElsewhere", 10: "Busy", 15: "AccessDenied",
           16: "Timeout", 20: "ServiceUnavailable", 26: "Revoked",
           27: "Expired", 34: "LogonSessionReplaced", 48: "TryAnotherCM", 63: "AccountLogonDenied",
           84: "RateLimitExceeded", 87: "AccountLoginDeniedThrottle",
           121: "InvalidSignature"}
#: What a refused sign-in means. ``network``: this server can't take it now,
#: another may. ``token``: the sign-in token itself is no good any more (the
#: only answers a saved sign-in is forgotten for). Anything else is
#: ``signin``: refused, but it says nothing about the token.
_LOGON_KIND = {**dict.fromkeys((3, 10, 16, 20, 48), "network"),
               **dict.fromkeys((5, 15, 26, 27, 121), "token"),
               **dict.fromkeys((84, 87), "ratelimit")}
#: What a refused key or request code means, when it isn't an answer about
#: the files.
_CALL_KIND = {**dict.fromkeys((3, 10, 16, 20, 48), "busy"),
              **dict.fromkeys((84, 87), "ratelimit")}


class EMsg:
    Multi = 1
    ServiceMethodResponse = 147
    ServiceMethodCallFromClient = 151
    ClientHeartBeat = 703
    ClientLogOnResponse = 751
    ClientLoggedOff = 757
    ClientGetDepotDecryptionKey = 5438
    ClientGetDepotDecryptionKeyResponse = 5439
    ClientLogon = 5514


def frame(emsg: int, header: list[tuple[int, object]], body: bytes) -> bytes:
    h = pb.encode(header)
    return struct.pack("<II", emsg | PROTO_MASK, len(h)) + h + body


def unframe(data: bytes) -> tuple[int, pb.Fields, bytes]:
    """``(emsg, header, body)`` of one protobuf message."""
    if len(data) < 8:
        raise SteamFetchError("network", "Steam sent a short message")
    raw, hl = struct.unpack_from("<II", data, 0)
    if not raw & PROTO_MASK:
        # A non-protobuf message; CDUMM uses none of them.
        return raw, pb.Fields(), b""
    try:
        hdr = pb.decode(data[8:8 + hl])
    except pb.DecodeError:
        raise SteamFetchError("network", "Steam sent a bad message") from None
    return raw & ~PROTO_MASK, hdr, data[8 + hl:]


def _decode(body: bytes) -> pb.Fields:
    try:
        return pb.decode(body)
    except pb.DecodeError:
        raise SteamFetchError("network", "Steam sent a bad message") from None


class WebSocketTransport:
    """``wss://<host:port>/cmsocket/`` through websocket-client, with
    certifi's roots."""

    def __init__(self, endpoint: str, timeout: float = 20.0):
        try:
            import websocket
        except ImportError:
            raise SteamFetchError("network", "the websocket-client package "
                                  "is missing") from None
        import ssl

        import certifi
        self._ws = websocket.WebSocket(sslopt={
            "cert_reqs": ssl.CERT_REQUIRED, "ca_certs": certifi.where()})
        try:
            # no redirects: websocket-client would follow one to any host,
            # and from wss to ws, and the sign-in token goes down this socket
            self._ws.connect(f"wss://{endpoint}/cmsocket/", timeout=timeout,
                             redirect_limit=0)
            status = self._ws.getstatus()
        except Exception as exc:  # noqa: BLE001 - websocket-client raises many types; named by type only
            # 1.9.2 refuses a redirect past the limit itself; 1.9.0 returns
            # and leaves it to the status check below. Name the status for both
            status = self._ws.getstatus()
            why = f"HTTP {status}" if status else type(exc).__name__
            raise SteamFetchError("network", f"connecting to Steam "
                                  f"({why})") from None
        if status != 101:
            self._ws.shutdown()
            raise SteamFetchError("network", f"connecting to Steam "
                                  f"(HTTP {status})")

    def send(self, data: bytes) -> None:
        import websocket
        try:
            self._ws.send(data, opcode=websocket.ABNF.OPCODE_BINARY)
        except Exception as exc:  # noqa: BLE001 - websocket-client raises many types; named by type only
            raise SteamFetchError("network", f"sending to Steam "
                                  f"({type(exc).__name__})") from None

    def recv(self, timeout: float) -> bytes:
        self._ws.settimeout(timeout)
        try:
            got = self._ws.recv()
        except Exception as exc:  # noqa: BLE001 - websocket-client raises many types; named by type only
            if type(exc).__name__ in ("WebSocketTimeoutException",
                                      "TimeoutError", "timeout"):
                raise TimeoutError from None
            raise SteamFetchError("network", f"reading from Steam "
                                  f"({type(exc).__name__})") from None
        return got if isinstance(got, bytes) else got.encode("utf-8")

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            logger.debug("ignored", exc_info=True)


class CMClient:
    """A signed-in CM session. One request at a time."""

    def __init__(self, transport, *, timeout: float = 20.0,
                 macos: bool = False, stopped=never):
        """``stopped()``: give up waiting for an answer at once."""
        self.t = transport
        self.stopped = stopped
        self.timeout = timeout
        self.macos = macos
        self.steamid = 0
        self.session = 0
        self.heartbeat = 0
        self._last = time.monotonic()
        self._job = int(time.time()) & 0xFFFFFF
        self._pending: list[tuple[int, pb.Fields, bytes]] = []

    # -- wire --------------------------------------------------------------

    def _header(self, **extra) -> list[tuple[int, object]]:
        h: list[tuple[int, object]] = [
            (1, pb.fixed64(self.steamid or ANON_INDIVIDUAL)),
            (2, self.session or None)]
        if "job" in extra:
            h.append((10, pb.fixed64(extra["job"])))
        if "target_job_name" in extra:
            h.append((12, extra["target_job_name"]))
        return h

    def _send(self, emsg: int, body: bytes, **hdr) -> None:
        self.t.send(frame(emsg, self._header(**hdr), body))
        self._last = time.monotonic()

    def _messages(self, data: bytes, depth: int = 0
                  ) -> list[tuple[int, pb.Fields, bytes]]:
        emsg, hdr, body = unframe(data)
        if emsg != EMsg.Multi:
            return [(emsg, hdr, body)]
        if depth >= MAX_NESTING:
            raise SteamFetchError("network", "Steam sent a bad bundle")
        try:
            m = pb.decode(body)
            payload = m.bytes(2)
            if m.int(1):
                d = zlib.decompressobj(31)          # gzip
                payload = d.decompress(payload, MAX_BUNDLE)
                if not d.eof:
                    raise ValueError("truncated, or over the limit")
        except (pb.DecodeError, zlib.error, ValueError):
            raise SteamFetchError("network", "Steam sent a bad "
                                  "bundle") from None
        out = []
        pos = 0
        while pos + 4 <= len(payload):
            (n,) = struct.unpack_from("<I", payload, pos)
            out.extend(self._messages(payload[pos + 4:pos + 4 + n],
                                      depth + 1))
            pos += 4 + n
        return out

    def _wait(self, want, what: str) -> tuple[int, pb.Fields, bytes]:
        """The first message ``want(emsg, header)`` accepts."""
        deadline = time.monotonic() + self.timeout
        while True:
            for i, m in enumerate(self._pending):
                if want(m[0], m[1]):
                    return self._pending.pop(i)
            if self.stopped():
                raise SteamFetchError("cancelled")
            left = deadline - time.monotonic()
            if left <= 0:
                raise SteamFetchError("network", f"Steam didn't answer "
                                      f"({what})")
            try:
                data = self.t.recv(min(left, 2 * TICK))
            except TimeoutError:
                self.keep_alive()
                continue
            for m in self._messages(data):
                if m[0] == EMsg.ClientLoggedOff:
                    r = _decode(m[2]).signed(1, 2)
                    # whatever the reason, it doesn't prove that the token
                    # is bad: the next sign-in shows that
                    raise SteamFetchError(
                        "ratelimit" if r in (84, 87) else "ended",
                        f"Steam ended the session ({_er(r)})")
                self._pending.append(m)
            del self._pending[:-64]

    def keep_alive(self) -> None:
        """Send the heartbeat Steam asked for, when it is due."""
        if self.heartbeat and time.monotonic() - self._last > self.heartbeat:
            self._send(EMsg.ClientHeartBeat, b"")

    def _next_job(self) -> int:
        self._job += 1
        return self._job

    # -- calls ---------------------------------------------------------------

    def logon(self, account: str, refresh_token: str) -> None:
        """Sign in with a token from ``auth`` (no password). Field 8
        (``should_remember_password``) is always true: other open-source
        clients report that Steam otherwise cancels the token at log-off,
        and CDUMM ends it itself (:meth:`revoke`). Field 2 is the logon id's
        old place, which SteamKit still fills because Steam's own client
        does."""
        body = pb.encode([
            (1, PROTOCOL_VERSION),
            (2, LOGON_ID),
            (7, (OS_MACOS & 0xFFFFFFFF) if self.macos else OS_WINDOWS_10),
            (6, "english"),
            (8, True),
            (11, pb.encode([(1, pb.fixed32(LOGON_ID))])),
            (50, account),
            (108, refresh_token),
        ])
        self._send(EMsg.ClientLogon, body)
        _emsg, hdr, body = self._wait(
            lambda e, _h: e == EMsg.ClientLogOnResponse, "sign-in")
        r = _decode(body)
        res = r.signed(1, 2)
        if res != EResult_OK:
            raise SteamFetchError(_LOGON_KIND.get(res, "signin"),
                                  f"Steam said {_er(res)}")
        self.steamid = hdr.int(1)
        self.session = hdr.signed(2)
        self.heartbeat = max(r.signed(3) or r.signed(2) or 9, 5)

    def depot_key(self, app: int, depot: int) -> bytes:
        job = self._next_job()
        self._send(EMsg.ClientGetDepotDecryptionKey,
                   pb.encode([(1, depot), (2, app)]), job=job)
        _e, _h, body = self._wait(
            lambda e, h: e == EMsg.ClientGetDepotDecryptionKeyResponse
            and (h.int(11, JOB_NONE) in (job, JOB_NONE)), "depot key")
        r = _decode(body)
        res = r.signed(1, 2)
        if res != EResult_OK:
            raise SteamFetchError(_CALL_KIND.get(res, "access"),
                                  f"depot {depot}: Steam said {_er(res)}")
        key = r.bytes(3)
        if len(key) != 32:
            raise SteamFetchError("access", f"depot {depot}: no key")
        return key

    def manifest_code(self, app: int, depot: int, gid: int,
                      branch: str = "public") -> int:
        job = self._next_job()
        self._send(EMsg.ServiceMethodCallFromClient,
                   pb.encode([(1, app), (2, depot), (3, gid), (4, branch)]),
                   job=job,
                   target_job_name="ContentServerDirectory."
                                   "GetManifestRequestCode#1")
        _e, hdr, body = self._wait(
            lambda e, h: e == EMsg.ServiceMethodResponse
            and h.int(11) == job, "manifest request code")
        res = hdr.signed(13, 2)
        code = _decode(body).int(1)
        if res != EResult_OK or not code:
            raise SteamFetchError(_CALL_KIND.get(res, "nocode"),
                                  f"manifest {gid}: Steam said "
                                  f"{_er(res) if res != 1 else 'no code'}")
        return code

    def revoke(self, refresh_token: str) -> None:
        """End the sign-in the token belongs to and forget the device
        (``REVOKE_PERMANENT``). Returns only when Steam said so."""
        job = self._next_job()
        self._send(EMsg.ServiceMethodCallFromClient,
                   pb.encode([(1, refresh_token), (2, REVOKE_PERMANENT)]),
                   job=job, target_job_name="Authentication.RevokeToken#1")
        try:
            _e, hdr, _b = self._wait(
                lambda e, h: e == EMsg.ServiceMethodResponse
                and h.int(11) == job, "sign-out")
        except SteamFetchError as exc:
            if ERESULT[ER_REVOKED] in exc.detail:
                return                  # ended before the answer came
            raise
        res = hdr.signed(13, 2)
        if res != EResult_OK:
            raise SteamFetchError("signin", f"Steam said {_er(res)}")

    def close(self) -> None:
        """Just hang up. A ``ClientLogOff`` may cancel the sign-in token,
        which the player may want to keep, or :meth:`revoke` still needs."""
        self.t.close()


def _er(code: int) -> str:
    return ERESULT.get(code, f"EResult {code}")
