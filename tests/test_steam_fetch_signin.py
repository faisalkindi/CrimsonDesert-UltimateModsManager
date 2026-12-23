"""Steam sign-in, the CM session and secret scrubbing, against canned
answers: no network, no account. The wire values pinned here (EMsg
numbers, field numbers, method names) are SteamKit's and the MIT
``solsticegamestudios/steam`` fork's; a real sign-in is
``test_steam_fetch_real.py`` (off by default)."""
from __future__ import annotations

import gzip
import json
import logging
import struct
import urllib.parse

import pytest

from cdumm.steam_fetch import cm as CM
from cdumm.steam_fetch import pb, redact
from cdumm.steam_fetch import session as S
from cdumm.steam_fetch.auth import Guard, SignOut, Tokens, WebAuth
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import Http

FAKE_JWT = "eyJhbGciOiJFZERTQSJ9.eyJzdWIiOiI3NjU2MSJ9.c2lnbmF0dXJlc2ln"


@pytest.fixture(autouse=True)
def _clean_secrets():
    redact.forget_all()
    yield
    redact.forget_all()


# ── the CM session ──────────────────────────────────────────────────────

class FakeTransport:
    """Answers each sent message from ``script(emsg, header, body)``."""

    def __init__(self, script):
        self.script = script
        self.sent: list[tuple[int, pb.Fields, bytes]] = []
        self.out: list[bytes] = []
        self.closed = False

    def send(self, data: bytes) -> None:
        m = CM.unframe(data)
        self.sent.append(m)
        self.out.extend(self.script(*m))

    def recv(self, timeout: float) -> bytes:
        if not self.out:
            raise TimeoutError
        return self.out.pop(0)

    def close(self) -> None:
        self.closed = True


STEAMID = 76561190000000001


def _reply(emsg, body, **hdr):
    h = [(1, pb.fixed64(STEAMID)), (2, 4242)]
    if "job" in hdr:
        h.append((11, pb.fixed64(hdr["job"])))
    if "eresult" in hdr:
        h.append((13, hdr["eresult"]))
    return CM.frame(emsg, h, body)


def _multi(*frames: bytes) -> bytes:
    inner = b"".join(struct.pack("<I", len(f)) + f for f in frames)
    return CM.frame(CM.EMsg.Multi, [],
                    pb.encode([(1, len(inner)), (2, gzip.compress(inner))]))


def _steam(depot_key=b"k" * 32, code=555, logon_result=1, deny=()):
    def script(emsg, hdr, body):
        f = pb.decode(body) if body else pb.Fields()
        if emsg == CM.EMsg.ClientLogon:
            # wrapped like Steam often does
            return [_multi(_reply(CM.EMsg.ClientLogOnResponse, pb.encode(
                [(1, logon_result), (3, 9)])))]
        if emsg == CM.EMsg.ClientGetDepotDecryptionKey:
            d = f.int(1)
            if d in deny:
                return [_reply(CM.EMsg.ClientGetDepotDecryptionKeyResponse,
                               pb.encode([(1, 15), (2, d)]),
                               job=hdr.int(10))]
            return [_reply(CM.EMsg.ClientGetDepotDecryptionKeyResponse,
                           pb.encode([(1, 1), (2, d), (3, depot_key)]),
                           job=hdr.int(10))]
        if emsg == CM.EMsg.ServiceMethodCallFromClient:
            assert hdr.str(12) == \
                "ContentServerDirectory.GetManifestRequestCode#1"
            return [_reply(CM.EMsg.ServiceMethodResponse,
                           pb.encode([(1, code)]), job=hdr.int(10),
                           eresult=1)]
        return []
    return script


def test_the_cm_wire_values_are_steamkits():
    assert (CM.EMsg.Multi, CM.EMsg.ClientLogon, CM.EMsg.ClientLogOnResponse,
            CM.EMsg.ClientGetDepotDecryptionKey,
            CM.EMsg.ClientGetDepotDecryptionKeyResponse,
            CM.EMsg.ServiceMethodCallFromClient,
            CM.EMsg.ServiceMethodResponse, CM.EMsg.ClientLoggedOff) == \
        (1, 5514, 751, 5438, 5439, 151, 147, 757)
    data = CM.frame(5514, [(1, pb.fixed64(5))], b"xy")
    assert data[:4] == struct.pack("<I", 5514 | 0x80000000)
    emsg, hdr, body = CM.unframe(data)
    assert (emsg, hdr.int(1), body) == (5514, 5, b"xy")


def test_logon_sends_the_token_not_a_password_and_reads_the_session():
    t = FakeTransport(_steam())
    c = CM.CMClient(t, timeout=2)
    c.logon("player", FAKE_JWT)
    (emsg, _h, body), = t.sent
    f = pb.decode(body)
    assert emsg == CM.EMsg.ClientLogon
    assert f.int(1) == 65580 and f.str(50) == "player"
    assert f.str(108) == FAKE_JWT
    assert set(f) == {1, 2, 6, 7, 8, 11, 50, 108}      # no password field
    # "remember": without it Steam is said to cancel the token at log-off,
    # also one the player chose to keep
    assert f.int(8) == 1 and f.int(2) == CM.LOGON_ID
    assert pb.decode(f.bytes(11)).int(1) == CM.LOGON_ID
    assert c.steamid == STEAMID and c.session == 4242
    assert c.heartbeat == 9


class _Out:
    """Steam's side of signing out. ``logons``: the answer to each logon in
    turn (an EResult; None: the server can't be reached); ``revokes``: the
    answer to each ``RevokeToken`` over a connection (an EResult, "ended":
    the session goes with EResult 26, "kicked": with 6, "lost": the
    connection goes); ``web``: the web address's ``X-eresult``. ``wire``
    lists what CDUMM did, in order."""

    def __init__(self, monkeypatch, logons=(), revokes=(), web=2):
        self.wire: list[str] = []
        self.made: list[FakeTransport] = []
        self.logons, self.revokes = list(logons), list(revokes)
        out = self

        class T(FakeTransport):
            lost = False

            def recv(self, timeout):
                if self.lost and not self.out:
                    raise SteamFetchError("network", "the connection closed")
                return super().recv(timeout)

            def close(self):
                if not self.closed:
                    out.wire.append("hang up")
                super().close()

        def make(_host):
            er = self.logons.pop(0)
            if er is None:
                out.wire.append("unreachable")
                raise SteamFetchError("network", "no connection")
            t = T(lambda *m: self._answer(t, er, *m))
            self.made.append(t)
            return t
        self.http = FakeHttp({"RevokeToken": self._web})
        self.web = web
        monkeypatch.setattr(S, "cm_hosts", lambda _http: ["cm.test:443"])
        monkeypatch.setattr(S, "WebSocketTransport", make)

    def _web(self, fields):
        assert fields == {"token": FAKE_JWT, "revoke_action": "1"}
        self.wire.append("web")
        return self.web if isinstance(self.web, Exception) else ({}, self.web)

    def _answer(self, t, er, emsg, hdr, body):
        if emsg == CM.EMsg.ClientLogon:
            self.wire.append(f"logon {er}")
            return _steam(logon_result=er)(emsg, hdr, body)
        assert emsg == CM.EMsg.ServiceMethodCallFromClient, emsg
        f = pb.decode(body)
        assert hdr.str(12) == "Authentication.RevokeToken#1"
        assert hdr.int(1) == STEAMID
        assert (f.str(1), f.int(2)) == (FAKE_JWT, 1)
        how = self.revokes.pop(0)
        self.wire.append(f"revoke {how}")
        if how == "lost":
            t.lost = True
            return []
        if how in ("ended", "kicked"):
            return [_reply(CM.EMsg.ClientLoggedOff,
                           pb.encode([(1, 26 if how == "ended" else 6)]))]
        return [_reply(CM.EMsg.ServiceMethodResponse, b"", job=hdr.int(10),
                       eresult=how)]

    TOKENS = Tokens("player", FAKE_JWT, "acc")

    def session(self, **kw):
        return S.SteamSession(self.TOKENS, 1, http=self.http, **kw)

    def revoke(self, session=None):
        got = WebAuth(self.http).revoke(self.TOKENS, session)
        if session is not None:
            session.close()
        assert all(t.closed for t in self.made)
        assert not self.logons and not self.revokes
        return got


@pytest.mark.parametrize("how", [1, "ended"])
def test_sign_out_goes_over_the_fetchs_connection_before_it_ends(
        monkeypatch, how):
    o = _Out(monkeypatch, [1], [how])
    assert o.revoke(o.session()) == SignOut.DONE
    assert o.wire == ["logon 1", f"revoke {how}", "hang up"]


def test_sign_out_works_after_a_cancel(monkeypatch):
    o = _Out(monkeypatch, [1], [1])
    stop = []
    s = o.session(stopped=lambda: bool(stop))
    stop.append(1)
    assert o.revoke(s) == SignOut.DONE


@pytest.mark.parametrize("first", [2, 15, "kicked", "lost"])
def test_sign_out_tries_a_new_connection_next(monkeypatch, first):
    o = _Out(monkeypatch, [1, 1], [first, 1])
    assert o.revoke(o.session()) == SignOut.DONE
    assert o.wire[:4] == ["logon 1", f"revoke {first}", "logon 1",
                          "revoke 1"]


@pytest.mark.parametrize("er", [5, 15, 26, 27, 121])
def test_a_sign_in_steam_turns_down_has_ended(monkeypatch, er):
    """A tester's CDUMM was gone from his devices, and still said that it
    couldn't sign out: this answer was taken for a failure. Whether the
    device list still has it, Steam doesn't say."""
    o = _Out(monkeypatch, [er])
    assert o.revoke() == SignOut.ENDED
    assert o.wire == [f"logon {er}", "hang up"]


@pytest.mark.parametrize(("logon", "web", "want"), [
    (None, 1, SignOut.DONE), (None, 2, SignOut.UNKNOWN),
    (None, None, SignOut.UNKNOWN), (84, 1, SignOut.DONE),
    (84, 2, SignOut.UNKNOWN),
    (None, SteamFetchError("network", "down"), SignOut.UNKNOWN)])
def test_steams_web_address_is_the_last_way(monkeypatch, logon, web, want):
    """With no connection to check on, no answer means "unknown"."""
    o = _Out(monkeypatch, [logon], web=web)
    assert o.revoke() == want
    assert o.wire[-1] == "web"


@pytest.mark.parametrize(("check", "want"), [
    (26, SignOut.ENDED), (121, SignOut.ENDED), (1, SignOut.FAILED),
    (84, SignOut.UNKNOWN), (None, SignOut.UNKNOWN)])
def test_without_a_yes_one_more_sign_in_shows_whether_it_ended(
        monkeypatch, check, want):
    o = _Out(monkeypatch, [1, check], [2])
    assert o.revoke() == want
    assert o.wire[:4] == ["logon 1", "revoke 2", "hang up", "web"]


@pytest.mark.parametrize("web", ["silent", "yes"])
def test_a_silent_steam_does_not_hold_up_the_sign_out(monkeypatch, web):
    """Every server takes the connection and then says nothing. Limits are
    50 times shorter; the web address still gets its turn."""
    import time

    from cdumm.steam_fetch import auth as A
    for name in ("SIGN_OUT_S", "SIGN_OUT_CM_S", "SIGN_OUT_WEB_S"):
        monkeypatch.setattr(A, name, getattr(A, name) / 50)

    class Mute(FakeTransport):
        def recv(self, timeout):
            if not self.out:
                time.sleep(timeout)
            return super().recv(timeout)

    def only_logon(emsg, hdr, body):
        return _steam()(emsg, hdr, body) if emsg == CM.EMsg.ClientLogon \
            else []

    def web_answer(_fields):
        if web == "silent":
            time.sleep(5)
        return {}, 1
    http = FakeHttp({"RevokeToken": web_answer})
    monkeypatch.setattr(S, "cm_hosts", lambda _h: ["a", "b", "c"])
    monkeypatch.setattr(S, "WebSocketTransport",
                        lambda _h: Mute(lambda *_m: []))
    tokens = Tokens("player", FAKE_JWT)
    s = S.SteamSession(tokens, 1, http=http,
                       transport_factory=lambda _h: Mute(only_logon))
    t0 = time.monotonic()
    got = WebAuth(http).revoke(tokens, s)
    s.close()
    assert got == (SignOut.UNKNOWN if web == "silent" else SignOut.DONE)
    assert time.monotonic() - t0 < 3           # 1.2 s and some ticks


def test_the_log_names_each_step_of_a_sign_out_and_no_secret(monkeypatch,
                                                             caplog):
    caplog.set_level(logging.INFO)
    redact.register(FAKE_JWT, "player")
    o = _Out(monkeypatch, [1, 1, 1], ["lost", 15])
    assert o.revoke(o.session()) == SignOut.FAILED
    for part in ("the fetch's connection: the connection closed (network)",
                 "a new connection's sign-in: OK",
                 "a new connection: Steam said AccessDenied",
                 "Steam's web address: Steam answered 2", "the check: OK"):
        assert f"Steam sign-out, {part}" in caplog.text
    assert FAKE_JWT not in caplog.text and "player" not in caplog.text


def test_depot_key_and_manifest_code_match_their_jobs():
    t = FakeTransport(_steam(depot_key=b"\x01" * 32, code=777))
    c = CM.CMClient(t, timeout=2)
    c.logon("p", "tok1")
    assert c.depot_key(3321460, 3321461) == b"\x01" * 32
    assert c.manifest_code(3321460, 3321461, 123) == 777
    sent = pb.decode(t.sent[2][2])
    assert (sent.int(1), sent.int(2), sent.int(3), sent.str(4)) == \
        (3321460, 3321461, 123, "public")
    c.close()
    assert t.closed and not any(m[0] == 706 for m in t.sent)  # no LogOff


def test_a_refused_logon_or_depot_names_the_reason():
    c = CM.CMClient(FakeTransport(_steam(logon_result=84)), timeout=2)
    with pytest.raises(SteamFetchError) as e:
        c.logon("p", "tok1")
    assert e.value.kind == "ratelimit"
    c = CM.CMClient(FakeTransport(_steam(deny={9})), timeout=2)
    c.logon("p", "tok1")
    with pytest.raises(SteamFetchError) as e:
        c.depot_key(1, 9)
    assert e.value.kind == "access" and "AccessDenied" in e.value.detail


def test_being_logged_off_ends_the_wait():
    def script(emsg, hdr, body):
        return [_reply(CM.EMsg.ClientLoggedOff, pb.encode([(1, 6)]))]
    c = CM.CMClient(FakeTransport(script), timeout=2)
    with pytest.raises(SteamFetchError, match="LoggedInElsewhere"):
        c.logon("p", "tok1")


def test_a_session_tries_another_server_and_keeps_keys_in_memory(
        monkeypatch):
    monkeypatch.setattr(S, "cm_hosts", lambda http: ["a:1", "b:2"])
    made = []

    def factory(host):
        made.append(host)
        if host == "a:1":
            class Dead(FakeTransport):
                def send(self, data):
                    raise SteamFetchError("network", "closed")
            return Dead(None)
        return FakeTransport(_steam(depot_key=b"\x02" * 32))
    s = S.SteamSession(Tokens("p", "tok-123456"), 3321460,
                       transport_factory=factory)
    assert made == ["a:1", "b:2"]
    assert s.depot_key(5) == b"\x02" * 32
    assert s.depot_key(5) == b"\x02" * 32
    assert redact.redact("02" * 32) == redact.MASK
    s.close()
    assert s._keys == {}


# ── web sign-in ─────────────────────────────────────────────────────────

class FakeHttp(Http):
    """Answers ``IAuthenticationService`` calls from ``answers``: a
    response dict, or ``(response, X-eresult)``, or a callable of the
    fields giving either."""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers
        self.calls: list[tuple[str, str, dict]] = []

    def _open(self, req, what, limit=0):
        url = req.full_url
        assert url.startswith("https://api.steampowered.com/")
        path, _, query = url.partition("?")
        method = path.rstrip("/").split("/")[-2]
        if query:
            # only the RSA key is a GET (Steam allows nothing else), and
            # it carries only the account name
            assert method == "GetPasswordRSAPublicKey"
            assert req.get_method() == "GET"
        fields = dict(urllib.parse.parse_qsl(
            req.data.decode() if req.data else query))
        self.calls.append((req.get_method(), method, fields))
        got = self.answers[method]
        got = got(fields) if callable(got) else got
        if isinstance(got, Exception):
            raise got
        er = 1
        if isinstance(got, tuple):
            got, er = got
        self._tl.eresult = er
        return json.dumps({"response": got}).encode()


def test_qr_sign_in_polls_until_approved():
    polls = iter([{}, {"new_challenge_url": "https://s.team/q/1/2"},
                  {"refresh_token": FAKE_JWT, "access_token": "acc-tok",
                   "account_name": "player"}])
    http = FakeHttp({
        "BeginAuthSessionViaQR": {
            "client_id": "111", "request_id": "cmVx",
            "challenge_url": "https://s.team/q/1/1", "interval": 0.1,
            "allowed_confirmations": [{"confirmation_type": 4}]},
        "PollAuthSessionStatus": lambda f: next(polls),
    })
    a = WebAuth(http)
    s = a.begin_qr()
    assert s.challenge_url == "https://s.team/q/1/1"
    assert s.needs_code() is None
    assert a.poll(s) is None and a.poll(s) is None
    assert s.challenge_url == "https://s.team/q/1/2"
    t = a.poll(s)
    assert (t.account_name, t.refresh_token) == ("player", FAKE_JWT)
    assert FAKE_JWT not in repr(t)
    begin = http.calls[0]
    assert begin[0] == "POST" and begin[2]["platform_type"] == "1"
    assert begin[2]["device_friendly_name"].startswith("CDUMM")
    # every secret that arrived is now scrubbed
    text = f"t={FAKE_JWT} a=acc-tok cid 111 rid cmVx player"
    for s_ in (FAKE_JWT, "acc-tok", "cmVx", "player"):
        assert s_ not in redact.redact(text)


def test_password_sign_in_encrypts_and_asks_for_the_guard_code():
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    priv = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    nums = priv.public_key().public_numbers()
    seen = {}

    def begin(f):
        seen.update(f)
        return {"client_id": "9", "request_id": "cnE=", "steamid": "7656",
                "allowed_confirmations": [{"confirmation_type": 3}]}
    http = FakeHttp({
        "GetPasswordRSAPublicKey": {"publickey_mod": f"{nums.n:x}",
                                    "publickey_exp": f"{nums.e:x}",
                                    "timestamp": "12345"},
        "BeginAuthSessionViaCredentials": begin,
        "UpdateAuthSessionWithSteamGuardCode": {},
    })
    a = WebAuth(http)
    s = a.begin_credentials("player", "hunter2-pw")
    assert s.needs_code() == Guard.DEVICE_CODE
    import base64
    plain = priv.decrypt(base64.b64decode(seen["encrypted_password"]),
                         padding.PKCS1v15())
    assert plain == b"hunter2-pw"
    assert "password" not in seen and seen["persistence"] == "0"
    # Steam serves the RSA key only as a GET (a POST answers 405, Allow:
    # GET; measured 2026-12-18); everything else is a POST
    assert [c[0] for c in http.calls] == ["GET", "POST"]
    assert http.calls[0][1:] == ("GetPasswordRSAPublicKey",
                                 {"account_name": "player"})
    a.submit_code(s, " ABCDE ", Guard.DEVICE_CODE)
    assert http.calls[-1][2]["code"] == "ABCDE"
    assert redact.redact("code ABCDE") == f"code {redact.MASK}"
    # the password itself isn't kept, not even by the scrubber
    assert "hunter2-pw" not in redact._SECRETS


def test_an_unsupported_guard_step_is_named():
    from cdumm.steam_fetch.auth import AuthSession
    with pytest.raises(SteamFetchError):
        AuthSession("1", "2", confirmations=[Guard.MACHINE_TOKEN]).needs_code()


def test_http_refuses_plain_http_except_a_local_test_server():
    with pytest.raises(SteamFetchError):
        Http().get("http://example.com/x", "x")
    with pytest.raises(SteamFetchError):
        Http(allow_http=True).get("http://example.com/x", "x")


# ── scrubbing ───────────────────────────────────────────────────────────

def test_redact_shapes_without_registration():
    text = (f"token {FAKE_JWT} link https://s.team/q/123/abc "
            f"GET /depot/1/manifest/22/5/98765 password=hunter2 "
            f"chunk 0123456789abcdef0123456789abcdef01234567 manifest 22")
    out = redact.redact(text)
    for s in (FAKE_JWT, "q/123/abc", "98765", "hunter2"):
        assert s not in out
    # manifest ids and chunk hashes stay: they make failures diagnosable
    assert "0123456789abcdef0123456789abcdef01234567" in out
    assert "manifest 22" in out


def test_every_steam_fetch_logger_scrubs(caplog):
    import cdumm.steam_fetch  # noqa: F401  (installs the filters)
    redact.register("s3cret-tok")
    caplog.set_level(logging.DEBUG)
    for name in ("cdumm.steam_fetch.cm", "cdumm.steam_fetch.fetcher",
                 "cdumm.steam_fetch.auth", "cdumm.steam_fetch.session"):
        logging.getLogger(name).warning("sent %s", "s3cret-tok")
    try:
        raise ValueError("s3cret-tok")
    except ValueError:
        logging.getLogger("cdumm.steam_fetch.net").exception("boom")
    text = caplog.text
    assert "s3cret-tok" not in text
    assert text.count(redact.MASK) >= 5


def _rsa_answers(extra):
    from cryptography.hazmat.primitives.asymmetric import rsa
    nums = rsa.generate_private_key(public_exponent=65537, key_size=1024
                                    ).public_key().public_numbers()
    return {"GetPasswordRSAPublicKey": {"publickey_mod": f"{nums.n:x}",
                                        "publickey_exp": f"{nums.e:x}",
                                        "timestamp": "1"}, **extra}


def test_a_poll_steam_no_longer_knows_ends_the_sign_in():
    # measured: PollAuthSessionStatus for an unknown session answers HTTP
    # 200, {"response":{}} and X-eresult: 9
    from cdumm.steam_fetch.auth import AuthSession
    a = WebAuth(FakeHttp({"PollAuthSessionStatus": ({}, 9)}))
    with pytest.raises(SteamFetchError) as e:
        a.poll(AuthSession("1", "2"))
    assert e.value.kind == "expired"
    # an empty answer with eresult 1 still means "not yet"
    a = WebAuth(FakeHttp({"PollAuthSessionStatus": ({}, 1)}))
    assert a.poll(AuthSession("1", "2")) is None


@pytest.mark.parametrize("er,kind", [(88, "badcode"), (65, "badcode"),
                                     (84, "ratelimit"), (2, "signin")])
def test_a_turned_down_code_says_why(er, kind):
    from cdumm.steam_fetch.auth import AuthSession
    a = WebAuth(FakeHttp({"UpdateAuthSessionWithSteamGuardCode": ({}, er)}))
    with pytest.raises(SteamFetchError) as e:
        a.submit_code(AuthSession("1", "2", steamid="7"), "ABCDE",
                      Guard.DEVICE_CODE)
    assert e.value.kind == kind


def test_a_code_steam_already_took_counts_as_accepted():
    from cdumm.steam_fetch.auth import AuthSession
    a = WebAuth(FakeHttp({"UpdateAuthSessionWithSteamGuardCode": ({}, 29)}))
    a.submit_code(AuthSession("1", "2", steamid="7"), "ABCDE",
                  Guard.DEVICE_CODE)


@pytest.mark.parametrize("er,kind", [(5, "signin"), (84, "ratelimit"),
                                     (87, "ratelimit")])
def test_a_refused_password_sign_in_names_the_reason(er, kind):
    a = WebAuth(FakeHttp(_rsa_answers(
        {"BeginAuthSessionViaCredentials": ({}, er)})))
    with pytest.raises(SteamFetchError) as e:
        a.begin_credentials("player", "pw-1234")
    assert e.value.kind == kind


def test_offline_password_sign_in_says_steam_is_unreachable():
    a = WebAuth(FakeHttp({"GetPasswordRSAPublicKey": SteamFetchError(
        "network", "Steam sign-in: URLError")}))
    with pytest.raises(SteamFetchError) as e:
        a.begin_credentials("player", "pw-1234")
    assert e.value.kind == "network"
    assert "pw-1234" not in redact._SECRETS and "player" in redact._SECRETS


def test_a_code_and_an_app_approval_both_allowed_shows_the_code():
    from cdumm.steam_fetch.auth import AuthSession
    s = AuthSession("1", "2", confirmations=[Guard.DEVICE_CONFIRMATION,
                                             Guard.DEVICE_CODE])
    assert s.needs_code() == Guard.DEVICE_CODE
    assert s.approval() == Guard.DEVICE_CONFIRMATION
    s = AuthSession("1", "2", confirmations=[Guard.EMAIL_CONFIRMATION])
    assert s.needs_code() is None
    assert s.approval() == Guard.EMAIL_CONFIRMATION


def test_http_reads_steams_eresult_header():
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("X-eresult", "9")
            self.end_headers()
            self.wfile.write(b'{"response":{}}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        h = Http(timeout=5, allow_http=True)
        got = h.get_json(f"http://127.0.0.1:{srv.server_address[1]}/x",
                         "x", {"account_name": "a b"})
        assert got == {"response": {}} and h.eresult() == 9
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_root_log_handlers_mask_secrets_from_any_logger():
    import io
    redact.register("s3cret-tok", "bob")
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    root = logging.getLogger()
    root.addHandler(h)
    try:
        redact.install_handlers()
        redact.install_handlers()                    # once per handler
        assert sum(isinstance(f, redact._HandlerFilter)
                   for f in h.filters) == 1
        lg = logging.getLogger("CRASH")
        lg.warning("token s3cret-tok for bob; record key=0x1f; bobby")
        try:
            raise ValueError("s3cret-tok")
        except ValueError:
            logging.getLogger("cdumm.gui.fluent_window").exception("boom")
    finally:
        root.removeHandler(h)
    text = buf.getvalue()
    assert "s3cret-tok" not in text
    assert " bob;" not in text and "bobby" in text     # whole words only
    assert "key=0x1f" in text          # other modules' key= lines stay


# ── hosts, redirects and sizes ──────────────────────────────────────────

def _tls_server(tmp_path, answer):
    """An HTTPS server on 127.0.0.1 answering each GET with ``answer(path)
    -> (status, headers, body)``, and the PEM file that makes it trusted."""
    import datetime
    import http.server
    import ipaddress
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(
                ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(True, None), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(
                key.public_key()), False)
            .sign(key, hashes.SHA256()))
    pem, kf = tmp_path / "cert.pem", tmp_path / "key.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kf.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            status, headers, body = answer(self.path)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem, kf)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, pem


@pytest.fixture
def plain_listener():
    """A plain TCP listener on 127.0.0.1 and how often it was reached."""
    import socket
    import threading
    ls = socket.create_server(("127.0.0.1", 0))
    hits = []

    def serve():
        while True:
            try:
                c, _addr = ls.accept()
            except OSError:
                return
            hits.append(1)
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    yield ls.getsockname()[1], hits
    ls.close()


def test_no_redirect_is_followed(tmp_path, monkeypatch, plain_listener):
    """urllib and websocket-client follow redirects by default, to any host
    and from TLS to plain text."""
    import certifi
    port, hits = plain_listener
    where = {}
    srv, pem = _tls_server(tmp_path, lambda path: (
        (200, {}, b"ok") if path == "/plain" else
        (302, {"Location": where["to"] + path}, b"")))
    monkeypatch.setattr(certifi, "where", lambda: str(pem))
    host = f"127.0.0.1:{srv.server_address[1]}"
    try:
        assert Http().get(f"https://{host}/plain", "x") == b"ok"
        for to in (f"http://127.0.0.1:{port}", f"https://localhost:{port}"):
            where["to"] = to
            with pytest.raises(SteamFetchError) as e:
                Http().get(f"https://{host}/depot/1/manifest/2/5/99", "x")
            assert e.value.kind == "network" and "302" in e.value.detail
        for to in (f"ws://127.0.0.1:{port}", f"wss://localhost:{port}"):
            where["to"] = to
            with pytest.raises(SteamFetchError) as e:
                CM.WebSocketTransport(host, timeout=5)
            assert e.value.kind == "network" and "302" in e.value.detail
    finally:
        srv.shutdown()
        srv.server_close()
    assert hits == []


@pytest.mark.parametrize("answered, detail", [
    (True, "HTTP 302"), (False, "WebSocketException")])
def test_a_connect_that_raises_names_the_status(monkeypatch, answered, detail):
    """websocket-client 1.9.2 raises on a refused redirect (after the
    answer); without an answer the error's type is named."""
    import types

    import websocket

    def connect(self, url, **options):
        assert options["redirect_limit"] == 0
        if answered:
            self.handshake_response = types.SimpleNamespace(status=302)
        raise websocket.WebSocketException("Redirect limit exhausted")
    monkeypatch.setattr(websocket.WebSocket, "connect", connect)
    with pytest.raises(SteamFetchError) as e:
        CM.WebSocketTransport("127.0.0.1:1", timeout=5)
    assert e.value.kind == "network" and detail in e.value.detail


def test_only_steams_own_hosts_get_the_token():
    """The first two are from a saved ``GetCMListForConnect`` answer."""
    from cdumm.steam_fetch.net import cm_hosts
    good = ["cmp2-lhr1.steamserver.net:27018", "cmp1-lhr1.steamserver.net:443"]
    bad = ["evil.example:443", "steamserver.net.evil.example:443",
           "evilsteamserver.net:443", "x@evil.example/.steamserver.net",
           "evil.example/.steamserver.net", "a.steamserver.net:0",
           "a.steamserver.net:99999", "a.steamserver.net\r\nX: y",
           "a b.steamserver.net", "", None, 5]

    class H(Http):
        def _open(self, req, what, limit=0):
            return json.dumps({"response": {"serverlist": [
                {"type": "websockets", "endpoint": e}
                for e in [*bad, *good]]}}).encode()
    assert cm_hosts(H()) == good


def test_content_server_names_must_be_plain_hosts():
    from cdumm.steam_fetch.net import cdn_hosts
    names = ["cache1-lhr1.steamcontent.com", "steampipe.akamaized.net",
             "u:p@evil.example", "evil.example/x?", "a.example#", 7]

    class H(Http):
        def _open(self, req, what, limit=0):
            return json.dumps({"response": {"servers": [
                {"type": "CDN", "https_support": "mandatory", "vhost": n}
                for n in names]}}).encode()
    assert cdn_hosts(H(), 1) == [f"https://{n}" for n in names[:2]]


def test_a_cut_or_oversized_answer_is_a_network_error():
    from tests.steam_fake import CdnServer
    cdn = CdnServer()
    cdn.srv.objects.update({"a": b"x" * 1000, "cut": b"x" * 1000})
    cdn.srv.cut["cut"] = 100
    h = Http(timeout=5, allow_http=True)
    try:
        assert h.get(f"{cdn.url}/a", "x", limit=1000) == b"x" * 1000
        for path, limit in (("a", 999), ("cut", 5000)):
            with pytest.raises(SteamFetchError) as e:
                h.get(f"{cdn.url}/{path}", "x", limit=limit)
            assert e.value.kind == "network"
    finally:
        cdn.close()


def test_a_bundle_cannot_unpack_without_end():
    bomb = CM.frame(CM.EMsg.Multi, [], pb.encode(
        [(1, 1), (2, gzip.compress(bytes(CM.MAX_BUNDLE + 1)))]))
    nested = _reply(CM.EMsg.ClientLogOnResponse, b"")
    for _ in range(CM.MAX_NESTING + 1):
        nested = _multi(nested)
    c = CM.CMClient(FakeTransport(None))
    for data in (bomb, nested):
        with pytest.raises(SteamFetchError, match="bad bundle"):
            c._messages(data)


# ── what a refused sign-in means ────────────────────────────────────────

@pytest.mark.parametrize("er,kind", [
    (48, "network"), (20, "network"), (3, "network"), (10, "network"),
    (16, "network"), (5, "token"), (15, "token"), (27, "token"),
    (84, "ratelimit"), (2, "signin"), (63, "signin")])
def test_only_a_bad_token_is_called_one(monkeypatch, er, kind):
    """A server that can't take the sign-in now is no reason to forget it:
    the next server is tried."""
    monkeypatch.setattr(S, "cm_hosts", lambda http: ["a:1", "b:2"])
    made = []

    def factory(host):
        made.append(FakeTransport(_steam(logon_result=er)))
        return made[-1]
    with pytest.raises(SteamFetchError) as e:
        S.SteamSession(Tokens("p", "tok-123456"), 1,
                       transport_factory=factory)
    assert e.value.kind == kind
    assert len(made) == (2 if kind == "network" else 1)
    assert all(t.closed for t in made)


# ── the scrubber's scopes ───────────────────────────────────────────────

def test_a_scope_drops_only_its_own_secrets():
    old, new = redact.Scope(), redact.Scope()
    with old:
        redact.register("player", "old-token", "abc")
    with new:
        redact.register("player", "new-token")
    old.close()                    # a fetch let go of earlier ends late
    out = redact.redact("player old-token new-token abc")
    assert out == f"{redact.MASK} old-token {redact.MASK} abc"
    new.close()
    assert redact.redact("player new-token") == "player new-token"


def test_clearing_a_half_saved_sign_in_leaves_nothing(monkeypatch):
    kept = {(S.TokenStore.SERVICE, "account"): "player"}

    class KR:
        @staticmethod
        def get_password(svc, name):
            return kept.get((svc, name))

        @staticmethod
        def delete_password(svc, name):
            del kept[(svc, name)]          # KeyError when it isn't there
    monkeypatch.setattr(S.TokenStore, "_kr", staticmethod(lambda: KR))
    S.TokenStore.clear()
    assert kept == {}
