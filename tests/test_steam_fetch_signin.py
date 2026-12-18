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
from cdumm.steam_fetch.auth import Guard, Tokens, WebAuth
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
    assert set(f) == {1, 6, 7, 8, 11, 50, 108}         # no password field
    assert pb.decode(f.bytes(11)).int(1) == CM.LOGON_ID
    assert c.steamid == STEAMID and c.session == 4242
    assert c.heartbeat == 9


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
    assert t.sent[-1][0] == CM.EMsg.ClientLogOff and t.closed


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
    """Answers POSTs to ``IAuthenticationService`` from ``answers``."""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers
        self.calls: list[tuple[str, str, dict]] = []

    def _open(self, req, what):
        url = req.full_url
        assert url.startswith("https://api.steampowered.com/")
        assert "?" not in url                 # nothing secret in a URL
        fields = dict(urllib.parse.parse_qsl(req.data.decode())) \
            if req.data else {}
        method = url.rstrip("/").split("/")[-2]
        self.calls.append((req.get_method(), method, fields))
        got = self.answers[method]
        got = got(fields) if callable(got) else got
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
        "RevokeToken": {},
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
    assert a.revoke(t)
    assert http.calls[-1][1] == "RevokeToken"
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
    assert all(c[0] == "POST" for c in http.calls)
    a.submit_code(s, " ABCDE ", Guard.DEVICE_CODE)
    assert http.calls[-1][2]["code"] == "ABCDE"
    assert redact.redact("pw hunter2-pw code ABCDE") == \
        f"pw {redact.MASK} code {redact.MASK}"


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
