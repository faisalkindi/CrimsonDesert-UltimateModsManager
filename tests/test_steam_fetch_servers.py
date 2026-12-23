"""Steam's servers unwell: every way a content server or the connection can
fail, against servers on 127.0.0.1. Pauses run on a fake clock."""
from __future__ import annotations

import email.utils
import json
import logging
import socket
import threading
import time
import zlib
from pathlib import Path

import pytest

from cdumm.steam_fetch import net as N
from cdumm.steam_fetch import session as S
from cdumm.steam_fetch.auth import Tokens
from cdumm.steam_fetch.builds import BuildRow, BuildTable
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.fetcher import Fetcher, PlanRun
from cdumm.steam_fetch.plan import FetchNeed, make_plan
from cdumm.steam_fetch.waits import Clock, run_waiting
from tests.steam_fake import CdnServer, FakeClock, FakeDepot, FakeSource

FIX = Path(__file__).parent / "fixtures" / "vanilla113"
DEPOTS = {"windows": 3321461, "macos": 3321462}


def _pair(stem):
    return tuple(zlib.decompress((FIX / f"{stem}.{x}.zlib").read_bytes())
                 for x in ("pabgb", "pabgh"))


@pytest.fixture
def servers():
    made = []

    def make(n):
        made.extend(CdnServer() for _ in range(n))
        return made
    yield make
    for s in made:
        s.close()


def _cdn(servers, *, clock=None, timeout=5.0, total=10.0, **kw):
    for s in servers:
        s.srv.objects.setdefault("f", b"data")
    return N.Cdn([s.url for s in servers],
                 N.Http(timeout=timeout, allow_http=True, total=total),
                 clock=clock or FakeClock(), **kw)


def _table(*rows):
    return BuildTable(list(rows), 3321460, DEPOTS)


ROW = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5})


# ── one server unwell, another well ─────────────────────────────────────

@pytest.mark.parametrize("how", [500, 502, 503, 504, 429, 403, 401, 404,
                                 "silent", "trickle", "cut", "refused"])
def test_another_server_is_asked(servers, how):
    a, b = servers(2)
    cdn = _cdn([a, b], timeout=0.5, total=1.0)
    if how == "cut":
        a.srv.cut["f"] = 2
    elif how == "refused":
        a.close()
    else:
        a.srv.sick = how
    seen = []
    assert cdn.get("f", "x", limit=99, notice=seen.append) == b"data"
    assert len(b.requests) == 1
    assert seen[0].next_try == 2 and seen[0].pause == 0 and seen[-1] is None
    assert seen[0].why == (f"HTTP {how}" if isinstance(how, int)
                           else "a broken answer" if how == "cut"
                           else "no answer")
    # it is set aside: the next part doesn't ask it (one that only lacks a
    # file, or refuses one, isn't unwell)
    n = len(a.requests)
    assert cdn.get("f", "x", limit=99) == b"data"
    assert (len(a.requests) == n) == (how not in (401, 403, 404))


def test_damaged_data_counts_against_its_server(servers):
    a, b = servers(2)
    cdn = _cdn([a, b])
    a.srv.objects["f"] = b"dama"

    def check(raw):
        if raw != b"data":
            raise SteamFetchError("verify", "bad")
        return raw, "ok"
    assert cdn.get("f", "x", limit=99, check=check) == (b"data", "ok")
    b.srv.objects["f"] = b"dama"
    with pytest.raises(SteamFetchError) as e:
        cdn.get("f", "x", limit=99, check=check)
    assert e.value.kind == "verify"


@pytest.mark.parametrize("bad", [1, 3, 4])
def test_a_build_arrives_with_only_one_server_well(servers, tmp_path, bad):
    """With the old rule (3 tries, one shared counter, the first 4 servers)
    parallel downloads could ask one unwell server 3 times, and a well
    fifth server was never asked."""
    sv = servers(bad + 1)
    src = FakeSource(sv[0], [FakeDepot({"skill": _pair("skill")}, gid=5)],
                     also=sv[1:])
    for s in sv[:bad]:
        s.srv.sick = 503
    r = Fetcher(src, _table(ROW), tmp_path, policies=[]).fetch(
        ROW, ["skill"], ["windows"])
    assert r.ok, r.summary()
    for s in sv[:bad]:              # no part asked one of them twice
        assert len(s.requests) == len(set(s.requests))


# ── all of them unwell ──────────────────────────────────────────────────

def test_pauses_grow_and_the_tries_end(servers):
    a, = servers(1)
    a.srv.sick = 503
    clock = FakeClock()
    cdn = _cdn([a], clock=clock, rand=lambda: 1.0)
    with pytest.raises(SteamFetchError) as e:
        cdn.get("f", "part x", limit=99)
    assert e.value.kind == "busy"
    assert "HTTP 503 from 1 server(s) in 10 tries" in e.value.detail
    assert "Check your connection" not in e.value.message()
    assert clock.slept == [1, 2, 4, 8, 16, 16, 16, 16, 16]
    assert len(a.requests) == 10
    # jitter: between half and all of each pause
    clock2 = FakeClock()
    with pytest.raises(SteamFetchError):
        _cdn([a], clock=clock2, rand=lambda: 0.0).get("f", "x", limit=99)
    assert clock2.slept[:3] == [0.5, 1, 2]
    assert sum(clock.slept) < N.PART_S


def test_a_long_outage_costs_few_tries(servers):
    a, = servers(1)
    a.srv.sick = 502
    clock = FakeClock()
    cdn = _cdn([a], clock=clock)
    for _ in range(4):
        with pytest.raises(SteamFetchError):
            cdn.get("f", "x", limit=99)
        clock.t += N.OUTAGE_S / 3
    n = len(a.requests)
    with pytest.raises(SteamFetchError):
        cdn.get("f", "x", limit=99)
    assert len(a.requests) - n == N.FEW_TRIES
    a.srv.sick = None
    assert cdn.get("f", "x", limit=99) == b"data"


def test_waiting_for_the_player_is_no_outage(servers, tmp_path):
    """Try again, clicked after nearly RETRY_WAIT_S: 14 of the 20 servers
    are still unwell, so 4 tries would not reach a well one."""
    sv = servers(20)
    src = FakeSource(sv[0], [FakeDepot({"skill": _pair("skill")}, gid=5)],
                     also=sv[1:])
    for s in sv:
        s.srv.sick = 503
    run = _run(src, _table(ROW), tmp_path, ["skill"])
    r, = run.run()
    assert not r.ok and run.can_retry
    src.clock.t += 280
    for s in sv[14:]:
        s.srv.sick = None
    r, = run.run()
    assert r.ok, r.summary()


def test_a_slow_answer_leaves_time_for_another_server(servers, monkeypatch):
    """The file list may take longer than PART_S by itself."""
    a, b = servers(2)
    a.srv.sick = "trickle"
    monkeypatch.setattr(N, "PART_S", 0.6)
    monkeypatch.setattr(N, "ANOTHER_S", 1.0)
    assert _cdn([a, b], clock=Clock()).get(
        "f", "file list", limit=10**6, total=0.8) == b"data"


@pytest.mark.parametrize(("ers", "kind"), [
    ((403, 403, 404, 404), "chunk"), ((403, 403, 404), "access"),
    ((403, "refused"), "busy"), (("big",), "busy"), (("cut",), "busy")])
def test_connection_advice_only_when_no_server_answered(servers, ers, kind):
    """With "access" or "chunk" the other system's files are tried."""
    sv = servers(len(ers))
    cdn = _cdn(sv, timeout=0.5)
    for s, how in zip(sv, ers):
        if how == "refused":
            s.close()
        elif how == "big":
            s.srv.objects["f"] = b"<html>an error page</html>" * 9
        elif how == "cut":
            s.srv.cut["f"] = 2
        else:
            s.srv.sick = how
    with pytest.raises(SteamFetchError) as e:
        cdn.get("f", "x", limit=99)
    assert e.value.kind == kind
    assert "Check your connection" not in e.value.message()
    if ers[0] in ("big", "cut"):
        assert "a broken answer from 1 server" in e.value.detail


@pytest.fixture
def endless_headers():
    """A server that sends a header byte by byte, for ever."""
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(20)
    end = threading.Event()

    def one(c):
        try:
            c.recv(4000)
            c.sendall(b"HTTP/1.1 200 OK\r\nX: ")
            while not end.wait(0.05):
                c.sendall(b"a")
        except OSError:
            pass
        c.close()

    def serve():
        while True:
            try:
                c, _ = ls.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{ls.getsockname()[1]}"
    end.set()
    ls.close()


@pytest.mark.parametrize("call", ["cdn", "get", "post"])
def test_endless_headers_end_the_call_and_its_thread(endless_headers, call):
    http = N.Http(timeout=5, allow_http=True, total=0.4)

    def threads():
        return {t for t in threading.enumerate() if t.name == "steam-call"}
    before = threads()
    t0 = time.monotonic()
    with pytest.raises(SteamFetchError) as e:
        if call == "cdn":
            N.Cdn([endless_headers], http, clock=FakeClock()).get(
                "f", "x", limit=99)
        elif call == "get":
            http.get(endless_headers, "x")
        else:
            http.post(endless_headers, {"a": 1}, "x")
    assert e.value.kind == "network" and time.monotonic() - t0 < 10
    until = time.monotonic() + 3
    while threads() - before:
        assert time.monotonic() < until, "a thread is still reading"
        time.sleep(0.05)


def test_no_answer_at_all_is_a_connection_problem(servers):
    a, = servers(1)
    a.close()
    with pytest.raises(SteamFetchError) as e:
        _cdn([a], timeout=0.2).get("f", "x", limit=99)
    assert e.value.kind == "network" and "no answer" in e.value.detail


@pytest.mark.parametrize("as_date", [False, True])
def test_retry_after_is_honoured(servers, as_date):
    a, b = servers(2)
    for s in (a, b):
        s.srv.sick = 429
        s.srv.sick_headers["Retry-After"] = (
            email.utils.formatdate(time.time() + 50, usegmt=True)
            if as_date else "50")
    clock = FakeClock()
    cdn = _cdn([a, b], clock=clock)
    with pytest.raises(SteamFetchError) as e:
        cdn.get("f", "x", limit=99)
    assert e.value.kind == "busy"
    # both at once, then only after what they asked for
    assert clock.slept[0] == pytest.approx(50, abs=2)
    # longer than a part may take: not asked again
    a.srv.sick_headers["Retry-After"] = b.srv.sick_headers["Retry-After"] = \
        "3600"
    clock.t += 1000
    n = len(a.requests) + len(b.requests)
    with pytest.raises(SteamFetchError):
        cdn.get("f", "x", limit=99)
    assert len(a.requests) + len(b.requests) == n + 2
    with pytest.raises(SteamFetchError, match="asks to wait"):
        cdn.get("f", "x", limit=99)
    assert len(a.requests) + len(b.requests) == n + 2


@pytest.mark.parametrize("er,kind", [(404, "chunk"), (403, "access")])
def test_three_servers_must_agree_that_a_file_is_missing(servers, er, kind):
    sv = servers(5)
    for s in sv:
        s.srv.sick = er
    with pytest.raises(SteamFetchError) as e:
        _cdn(sv).get("f", "x", limit=99)
    assert e.value.kind == kind
    assert sum(len(s.requests) for s in sv) == 3


def test_the_server_list_is_read_again(servers):
    a, b = servers(2)
    a.srv.sick = 503
    clock = FakeClock()
    lists = []

    def refresh():
        lists.append(1)
        if len(lists) == 1:
            raise SteamFetchError("network", "down")
        return [b.url, a.url]
    b.srv.objects["f"] = b"data"
    cdn = _cdn([a], clock=clock, refresh=refresh, rand=lambda: 1.0)
    with pytest.raises(SteamFetchError):
        cdn.get("f", "x", limit=99)          # the list didn't come either
    assert len(lists) == 1 and clock.now() - 1000 > N.REFRESH_S
    clock.t += N.REFRESH_S
    a.srv.sick = 503
    assert cdn.get("f", "x", limit=99) == b"data"
    assert len(lists) == 2


# ── cancel ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["silent", "trickle", 503])
def test_cancel_ends_any_wait_at_once(servers, how):
    """A silent server, one that trickles, and the pause between tries."""
    a, = servers(1)
    a.srv.sick = how
    a.srv.sick_headers["Retry-After"] = "60"
    cdn = _cdn([a], clock=Clock(), timeout=15, total=60)
    stop = threading.Event()
    threading.Timer(0.6, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(SteamFetchError) as e:
        cdn.get("f", "x", limit=10**6, stopped=stop.is_set)
    assert e.value.kind == "cancelled"
    assert 0.5 < time.monotonic() - t0 < 2.5


def test_a_result_nobody_waits_for_is_closed():
    late = threading.Event()
    with pytest.raises(SteamFetchError) as e:
        run_waiting(lambda gone: gone.wait(5), "x", 0.2,
                    late=lambda r: late.set())
    assert e.value.kind == "network" and late.wait(5)


# ── what arrived is kept ────────────────────────────────────────────────

def _run(src, table, bank, stems, notice=None):
    needs = [FetchNeed(i, "M", s, f"gamedata/{s}.pabgb", "R-NOSOURCE", [],
                       "for game 1.13") for i, s in enumerate(stems)]
    return PlanRun(src, table, bank, make_plan(needs, table, ["windows"]),
                   ["windows"], notice=notice)


def _paths(depot, src, tmp_path, stem):
    """The chunk requests a fetch of ``stem`` makes, index files aside."""
    srv = src.server
    n = len(srv.requests)
    assert Fetcher(src, _table(ROW), tmp_path, policies=[]).fetch(
        ROW, [stem], ["windows"]).ok
    got = srv.requests[n:]
    del srv.requests[:]
    return [p for p in got if "/chunk/" in p]


def test_a_second_try_asks_only_for_what_is_missing(servers, tmp_path):
    a, = servers(1)
    src = FakeSource(a, [FakeDepot({"skill": _pair("skill")}, gid=5)])
    missing = _paths(None, src, tmp_path / "probe", "skill")[-2]
    a.srv.sick, a.srv.sick_for = 503, missing
    seen = []
    run = _run(src, _table(ROW), tmp_path / "bank", ["skill"], seen.append)
    r, = run.run()
    assert not r.ok and run.can_retry and r.error.kind == "busy"
    assert not (tmp_path / "bank" / "1.13.00").exists()
    assert seen[0].why == "HTTP 503" and seen[-1] is None
    a.srv.sick = None
    got = set(a.requests)
    del a.requests[:]
    r, = run.run()
    assert r.ok and r.fetched == ["skill"] and not run.can_retry
    assert missing in a.requests
    assert not set(a.requests) & (got - {missing})
    assert src.code_calls == 2               # the probe's and one more


def test_tables_already_here_are_saved_when_the_next_fails(servers,
                                                           tmp_path):
    a, = servers(1)
    tabs = {s: _pair(s) for s in ("iteminfo", "skill")}
    src = FakeSource(a, [FakeDepot(tabs, gid=5)])
    first = set(_paths(None, src, tmp_path / "p1", "iteminfo"))
    a.srv.sick, a.srv.sick_for = 503, next(
        p for p in _paths(None, src, tmp_path / "p2", "skill")
        if p not in first)
    bank = tmp_path / "bank"
    run = _run(src, _table(ROW), bank, ["iteminfo", "skill"])
    r, = run.run()
    assert not r.ok and r.fetched == ["iteminfo"]
    assert "fetch all of game 1.13.00" in r.summary()
    assert (bank / "1.13.00" / "iteminfo.pabgb.zlib").is_file()
    a.srv.sick = None
    r, = run.run()
    assert r.ok and r.fetched == ["iteminfo", "skill"] and r.held == []


def _missing_second(servers, tmp_path):
    """A build whose second table's files the server doesn't have."""
    a, = servers(1)
    tabs = {s: _pair(s) for s in ("iteminfo", "skill")}
    k = bytes(range(32))
    src = FakeSource(a, [FakeDepot(tabs, gid=5, key=k)])
    first = set(_paths(None, src, tmp_path / "p1", "iteminfo"))
    a.srv.sick, a.srv.sick_for = 404, next(
        p for p in _paths(None, src, tmp_path / "p2", "skill")
        if p not in first)
    return a, src, tabs


def _banked(bank):
    """The tables on the disk that a later fetch would count as held."""
    from cdumm.steam_fetch import bank as B
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5, "macos": 6})
    d = bank / row.folder
    tables = B.provenance(d).get("tables")
    return [s for s in ("iteminfo", "skill") if B.holds(row, d, s, tables)]


@pytest.mark.parametrize("during", ["(1 of 2)", "(2 of 2)"])
def test_stop_keeps_the_tables_it_has_and_says_only_those(servers, tmp_path,
                                                          during):
    a, = servers(1)
    tabs = {s: _pair(s) for s in ("iteminfo", "skill")}
    src = FakeSource(a, [FakeDepot(tabs, gid=5)])
    stop = threading.Event()
    r = Fetcher(src, _table(ROW), tmp_path, policies=[], cancel=stop,
                progress=lambda t, d, n: stop.set() if during in t else None
                ).fetch(ROW, ["iteminfo", "skill"], ["windows"])
    assert r.error.kind == "cancelled"
    want = [] if during == "(1 of 2)" else ["iteminfo"]
    assert r.fetched == want == _banked(tmp_path)
    assert ("did fetch iteminfo" in r.summary()) == bool(want)


def test_a_missing_file_keeps_the_tables_before_it(servers, tmp_path):
    _a, src, _tabs = _missing_second(servers, tmp_path)
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5, "macos": 6})
    bank = tmp_path / "b"
    src.deny.add(DEPOTS["macos"])
    r = Fetcher(src, _table(row), bank, policies=[]).fetch(
        row, ["iteminfo", "skill"], ["windows", "macos"])
    assert r.error.kind == "access" and r.tried == ["windows", "macos"]
    assert r.fetched == ["iteminfo"] == _banked(bank)
    assert "did fetch iteminfo" in r.summary()


def test_the_other_systems_files_give_the_rest(servers, tmp_path):
    a, src, tabs = _missing_second(servers, tmp_path)
    mac = FakeDepot(tabs, depot=DEPOTS["macos"], gid=6)
    src.keys[mac.depot], src.codes[mac.depot, 6] = mac.key, mac.code
    a.add(mac)
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5, "macos": 6})
    bank = tmp_path / "b"
    r = Fetcher(src, _table(row), bank, policies=[]).fetch(
        row, ["iteminfo", "skill"], ["windows", "macos"])
    assert r.ok and r.held == [], r.summary()
    assert r.fetched == ["iteminfo", "skill"] == _banked(bank)
    assert "from the windows and macos files" in r.summary()


def test_a_disk_that_is_full_leaves_nothing_said_to_be_fetched(
        servers, tmp_path, monkeypatch):
    from cdumm.steam_fetch import bank as B
    a, = servers(1)
    src = FakeSource(a, [FakeDepot({"skill": _pair("skill")}, gid=5)])

    def full(*_a):
        raise OSError(28, "no space")
    monkeypatch.setattr(B, "move_into", full)
    r, = _run(src, _table(ROW), tmp_path, ["skill"]).run()
    assert r.error.kind == "disk" and r.fetched == []


def test_a_failed_build_gets_a_second_go_after_the_others(servers, tmp_path):
    a, = servers(1)
    k = bytes(range(32))
    tabs = {"skill": _pair("skill")}
    src = FakeSource(a, [FakeDepot(tabs, gid=1, key=k),
                         FakeDepot(tabs, gid=2, key=k)])
    t = _table(BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1}),
               BuildRow("1.14.00", "2026-07-10", (2,), {"windows": 2}))
    path, = (p for p in a.srv.objects if "/manifest/1/" in p)
    a.srv.fail_next[path] = N.MAX_TRIES
    needs = [FetchNeed(1, "M", "skill", "gamedata/skill.pabgb", "R-NOSOURCE",
                       [], "for game 1.14 and 1.13")]
    run = PlanRun(src, t, tmp_path, make_plan(needs, t, ["windows"]),
                  ["windows"])
    assert [r.ok for r in run.run()] == [True, True]
    assert a.requests.count(path) == N.MAX_TRIES + 1


# ── the session ─────────────────────────────────────────────────────────

def test_servers_are_ordered_by_load_and_spread_over_sites():
    def row(host, load, **kw):
        return {"type": "CDN", "https_support": "mandatory", "vhost": host,
                "weighted_load": load, **kw}
    rows = [row("cache1-lhr1.x.com", 5), row("cache2-lhr1.x.com", 6),
            row("cache3-lhr1.x.com", 7), row("cache1-ams1.x.com", 50),
            row("cn1.x.com", 1, steam_china_only=True),
            row("proxy.x.com", 1, use_as_proxy=True),
            row("cache1-lhr1.x.com", 5),
            row("other.x.com", 1, allowed_app_ids=[7]),
            *(row(f"far{i}.y.com", 100 + i) for i in range(30))]

    class H(N.Http):
        def _open(self, req, what, limit=0):
            return json.dumps({"response": {"servers": rows}}).encode()
    got = N.cdn_hosts(H(), 1)
    assert got[:4] == ["https://cache1-lhr1.x.com",
                       "https://cache1-ams1.x.com", "https://far0.y.com",
                       "https://cache2-lhr1.x.com"]
    assert len(got) == N.MAX_HOSTS


def _session(monkeypatch, transports, hosts=("a:1", "b:2", "c:3"), **kw):
    from tests.test_steam_fetch_signin import FakeTransport, _steam
    monkeypatch.setattr(S, "cm_hosts", lambda _h: list(hosts))
    left = list(transports)

    def make(_host):
        t = left.pop(0) if left else FakeTransport(_steam())
        if isinstance(t, Exception):
            raise t
        return t
    return S.SteamSession(Tokens("p", "tok-123456"), 3321460,
                          transport_factory=make, clock=FakeClock(), **kw)


def test_a_sign_in_goes_past_servers_that_reset_the_connection(monkeypatch,
                                                               caplog):
    """A tester's network reset the first three, and CDUMM stopped there."""
    caplog.set_level("INFO")
    reset = SteamFetchError("network", "ConnectionResetError")
    s = _session(monkeypatch, [reset] * 7,
                 hosts=[f"cm{i}.steamserver.net:443" for i in range(12)])
    assert s.depot_key(5) == b"k" * 32
    s.close()
    assert "Steam server cm6.steamserver.net:443 didn't" in caplog.text
    with pytest.raises(SteamFetchError) as e:
        _session(monkeypatch, [reset] * S.CM_TRIES, hosts=["a:1"] * 12)
    assert e.value.kind == "network"


def test_a_sign_in_ends_in_time_when_no_server_answers(monkeypatch):
    clock, asked = FakeClock(), []

    def make(host):
        asked.append(host)
        clock.sleep(S.CONNECT_S)
        raise SteamFetchError("network", "no answer")
    monkeypatch.setattr(S, "cm_hosts", lambda _h: [f"h{i}:1"
                                                   for i in range(12)])
    with pytest.raises(SteamFetchError):
        S.SteamSession(Tokens("p", "tok-123456"), 1, transport_factory=make,
                       clock=clock)
    assert len(asked) == S.CM_TOTAL_S / S.CONNECT_S < S.CM_TRIES


def test_sign_in_servers_are_spread_over_sites():
    import json

    class H(N.Http):
        def _open(self, req, what, limit=0):
            return json.dumps({"response": {"serverlist": [
                {"type": "websockets", "endpoint": f"{e}.steamserver.net:{p}"}
                for e, p in (("cmp1-lhr1", 27018), ("cmp2-lhr1", 443),
                             ("cmp3-lhr1", 443), ("cmp1-ams1", 443),
                             ("cmp1-fra1", 443))]}}).encode()
    assert [h.split(".")[0] for h in N.cm_hosts(H())] == [
        "cmp1-lhr1", "cmp1-ams1", "cmp1-fra1", "cmp2-lhr1", "cmp3-lhr1"]


def test_a_connection_that_went_is_made_again(monkeypatch):
    from tests.test_steam_fetch_signin import FakeTransport, _steam

    class Drops(FakeTransport):
        def send(self, data):
            if self.sent:
                raise SteamFetchError("network", "gone")
            super().send(data)
    first = Drops(_steam())
    s = _session(monkeypatch, [first])
    assert s.depot_key(5) == b"k" * 32 and first.closed
    s.close()


@pytest.mark.parametrize("er", [34, 6, 2, 26, 20])
@pytest.mark.parametrize("again", [True, False])
def test_a_session_steam_ends_is_made_again_once(monkeypatch, er, again):
    from cdumm.steam_fetch import cm as CM
    from cdumm.steam_fetch import pb
    from cdumm.steam_fetch.fetcher import RETRYABLE
    from tests.test_steam_fetch_signin import FakeTransport, _reply, _steam

    def ends(emsg, hdr, body):
        if emsg == CM.EMsg.ClientLogon:
            return _steam()(emsg, hdr, body)
        return [_reply(CM.EMsg.ClientLoggedOff, pb.encode([(1, er)]))]
    s = _session(monkeypatch, [FakeTransport(ends)] * (1 if again else 2))
    if again:
        assert s.depot_key(5) == b"k" * 32
    else:
        with pytest.raises(SteamFetchError) as e:
            s.depot_key(5)
        assert e.value.kind == "ended" and e.value.kind in RETRYABLE
        assert "accept the sign-in" not in e.value.message()
    s.close()


@pytest.mark.parametrize(("er", "kind"), [
    (3, "busy"), (10, "busy"), (16, "busy"), (20, "busy"), (48, "busy"),
    (84, "ratelimit"), (87, "ratelimit"), (15, None)])
@pytest.mark.parametrize("call", ["key", "code"])
def test_a_busy_steam_is_no_answer_about_the_files(monkeypatch, er, kind,
                                                   call):
    from cdumm.steam_fetch import cm as CM
    from cdumm.steam_fetch import pb
    from tests.test_steam_fetch_signin import FakeTransport, _reply, _steam

    def refuses(emsg, hdr, body):
        if emsg == CM.EMsg.ServiceMethodCallFromClient:
            return [_reply(CM.EMsg.ServiceMethodResponse, b"",
                           job=hdr.int(10), eresult=er)]
        if emsg == CM.EMsg.ClientGetDepotDecryptionKey:
            return [_reply(CM.EMsg.ClientGetDepotDecryptionKeyResponse,
                           pb.encode([(1, er)]), job=hdr.int(10))]
        return _steam()(emsg, hdr, body)

    def ask(s):
        return s.depot_key(5) if call == "key" else s.manifest_code(5, 6)
    s = _session(monkeypatch, [FakeTransport(refuses) for _ in range(2)])
    with pytest.raises(SteamFetchError) as e:
        ask(s)
    assert e.value.kind == (kind or {"key": "access", "code": "nocode"}[call])
    s.close()
    if kind == "busy":                  # busy for a moment only
        s = _session(monkeypatch, [FakeTransport(refuses)])
        assert ask(s) and s.clock.slept == [S.BUSY_PAUSE_S]
        s.close()


def test_connecting_says_that_another_server_is_tried(monkeypatch):
    seen = []
    s = _session(monkeypatch, [SteamFetchError("network", "down")],
                 notice=seen.append)
    s.close()
    assert (seen[0].next_try, seen[0].tries, seen[-1]) == (2, 3, None)


def test_heartbeats_go_out_while_files_download(monkeypatch):
    from cdumm.steam_fetch import cm as CM
    from tests.test_steam_fetch_signin import FakeTransport, _steam
    t = FakeTransport(_steam())
    s = _session(monkeypatch, [t])
    s.cm.heartbeat = 0.5                # nobody asks Steam anything
    until = time.monotonic() + 10
    while t.sent[-1][0] != CM.EMsg.ClientHeartBeat:
        assert time.monotonic() < until
        time.sleep(0.05)
    s.close()


def test_cancel_ends_a_wait_for_steams_answer(monkeypatch):
    from tests.test_steam_fetch_signin import FakeTransport, _steam

    class Mute(FakeTransport):
        def recv(self, timeout):
            if not self.out:
                time.sleep(timeout)
            return super().recv(timeout)

    def script(emsg, hdr, body):
        return _steam()(emsg, hdr, body) if emsg == 5514 else []
    stop = threading.Event()
    s = _session(monkeypatch, [Mute(script)], stopped=stop.is_set)
    threading.Timer(0.4, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(SteamFetchError) as e:
        s.depot_key(5)
    assert e.value.kind == "cancelled" and time.monotonic() - t0 < 2
    s.close()


def test_the_list_of_content_servers_is_asked_for_again(monkeypatch):
    answers = [SteamFetchError("network", "x", status=503),
               SteamFetchError("ratelimit", "x", status=429, retry_after=9),
               ["https://a.test"]]

    def hosts(_http, _app):
        got = answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(S, "cdn_hosts", hosts)
    s = _session(monkeypatch, [])
    assert s.cdn().hosts == ["https://a.test"]
    assert s.clock.slept[1] >= 9
    s.close()


def test_the_log_names_the_server_never_the_request_code(servers, caplog):
    a, b = servers(2)
    a.srv.sick = 503
    a.srv.sick_headers["X-Cache"] = "MISS"
    path = "depot/1/manifest/2/5/987654321"
    b.srv.objects[path] = b"data"
    caplog.set_level(logging.INFO)
    cdn = _cdn([a, b])
    cdn.get(path, "game 1's file list", limit=99)
    assert a.url.split("//")[1] in caplog.text
    assert "HTTP 503" in caplog.text and "X-Cache: MISS" in caplog.text
    assert "987654321" not in caplog.text
    assert "1 ok/0 failed" in cdn.health()
