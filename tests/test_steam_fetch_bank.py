"""``steam_fetch.fetcher`` against a fake Steam depot served from
127.0.0.1 (``tests/steam_fake``): ranged downloads, every check, the
bank folder it writes and what ``SourceBank`` then reads. No network,
no Steam account; synthetic data plus CDUMM's committed fixtures."""
from __future__ import annotations

import json
import threading
import zlib
from pathlib import Path

import pytest

from cdumm.engine.source_bank import SourceBank
from cdumm.steam_fetch import bank as B
from cdumm.steam_fetch.builds import BuildRow, BuildTable
from cdumm.steam_fetch.fetcher import Fetcher, fetch_plan
from cdumm.steam_fetch.plan import FetchNeed, make_plan
from tests.steam_fake import CdnServer, FakeDepot, FakeSource

FIX = Path(__file__).parent / "fixtures"
DEPOTS = {"windows": 3321461, "macos": 3321462}


def _pair(folder: str, stem: str) -> tuple[bytes, bytes]:
    d = FIX / folder
    return (zlib.decompress((d / f"{stem}.pabgb.zlib").read_bytes()),
            zlib.decompress((d / f"{stem}.pabgh.zlib").read_bytes()))


@pytest.fixture
def cdn():
    s = CdnServer()
    yield s
    s.close()


def _table(*rows: BuildRow) -> BuildTable:
    return BuildTable(list(rows), 3321460, dict(DEPOTS))


def _fetcher(src, table, bank, **kw):
    kw.setdefault("policies", [])
    return Fetcher(src, table, bank, **kw)


def test_one_table_is_fetched_by_range_and_banked(cdn, tmp_path):
    tabs = {s: _pair("vanilla113", s) for s in ("iteminfo", "skill")}
    d = FakeDepot(tabs, gid=111, filler=1_500_000)
    src = FakeSource(cdn, [d])
    row = BuildRow("1.13.00", "2026-07-04", (24048102,), {"windows": 111})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["iteminfo"],
                                                   ["windows", "macos"])
    assert r.ok and r.fetched == ["iteminfo"], r.summary()
    chunk_gets = [p for p in cdn.requests if "/chunk/" in p]
    # only the index files and iteminfo's chunks: never the whole depot
    assert 0 < len(chunk_gets) < d.chunks_total / 2
    assert len(set(chunk_gets)) == len(chunk_gets)          # no repeats
    assert set(r.chunk_kinds) >= {"VZa", "zip"}
    folder = tmp_path / "1.13.00"
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["0.windows.pamt", "build.txt", "iteminfo.pabgb.zlib",
                     "iteminfo.pabgh.zlib", "provenance.json",
                     "recipe.windows.json"]
    prov = json.loads((folder / "provenance.json").read_text("utf-8"))
    assert prov["builds"]["windows"]["pamt_check"] == "passed"
    assert prov["builds"]["windows"]["manifest"] == "111"
    assert prov["tables"]["iteminfo"]["frames"] is True
    (t,) = SourceBank([tmp_path]).tables("iteminfo")
    assert t.label == "1.13.00"
    assert (t.body, t.header) == tabs["iteminfo"]
    assert not (tmp_path / ".staging").exists()


def test_a_second_table_reuses_the_file_list_and_index(cdn, tmp_path):
    tabs = {s: _pair("vanilla113", s) for s in ("iteminfo", "skill")}
    d = FakeDepot(tabs, gid=111)
    src = FakeSource(cdn, [d])
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 111})
    _fetcher(src, _table(row), tmp_path).fetch(row, ["iteminfo"],
                                               ["windows"])
    n = len(cdn.requests)
    r = _fetcher(src, _table(row), tmp_path).fetch(
        row, ["iteminfo", "skill"], ["windows"])
    assert r.fetched == ["skill"] and r.held == ["iteminfo"]
    later = cdn.requests[n:]
    assert src.code_calls == 1                    # no second manifest
    assert not any("/manifest/" in p for p in later)
    assert SourceBank([tmp_path]).tables("skill")[0].body == tabs["skill"][0]


@pytest.mark.parametrize("root,sep", [
    ("", "\\"), ("Crimson Desert.app/Contents/Resources/packages/", "/")])
def test_windows_and_mac_depot_layouts(cdn, tmp_path, root, sep):
    tabs = {"skill": _pair("vanilla113", "skill")}
    d = FakeDepot(tabs, depot=DEPOTS["macos"], gid=222, root=root, sep=sep)
    src = FakeSource(cdn, [d])
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"macos": 222})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["windows", "macos"])
    assert r.ok and r.os_name == "macos", r.summary()


def test_no_access_to_one_os_falls_back_to_the_other(cdn, tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    win = FakeDepot(tabs, depot=DEPOTS["windows"], gid=1)
    mac = FakeDepot(tabs, depot=DEPOTS["macos"], gid=2)
    src = FakeSource(cdn, [win, mac], deny={DEPOTS["windows"]})
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1, "macos": 2})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["windows", "macos"])
    assert r.ok and r.tried == ["windows", "macos"] and r.os_name == "macos"


def test_a_damaged_chunk_is_fetched_again(cdn, tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    d = FakeDepot(tabs, gid=5)
    src = FakeSource(cdn, [d])
    some = sorted(p for p in d.objects if "/chunk/" in p)
    cdn.srv.fail_next.update({p: 1 for p in some})
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["windows"])
    assert r.ok, r.summary()


def test_a_chunk_that_never_checks_out_writes_nothing(cdn, tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    d = FakeDepot(tabs, gid=5)
    src = FakeSource(cdn, [d])
    cdn.srv.corrupt.update(p for p in d.objects if "/chunk/" in p)
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["windows"])
    assert not r.ok and r.error.kind == "verify"
    assert not (tmp_path / "1.13.00").exists()


def _206(paver_hex: str, **kw) -> FakeDepot:
    tabs = {"regioninfo": _pair("vanilla_b26949954", "regioninfo")}
    return FakeDepot(tabs, paver=bytes.fromhex(paver_hex) + bytes(22), **kw)


def test_206_builds_check_the_pin_the_stamp_and_the_index(cdn, tmp_path):
    from cdumm.engine import format3_206 as F
    row = BuildRow("2.07.02", "2026-12-17", (27464221,), {"windows": 9},
                   paver="020007000200")
    pols = F.load_policies()
    assert any(p.game == "2.07.02" and "regioninfo" in p.tables
               for p in pols)
    # right bytes, right stamp
    src = FakeSource(cdn, [_206("020007000200", gid=9)])
    r = Fetcher(src, _table(row), tmp_path / "a", policies=pols).fetch(
        row, ["regioninfo"], ["windows"])
    assert r.ok, r.summary()
    prov = json.loads((tmp_path / "a" / "2.07.02" / "provenance.json")
                      .read_text("utf-8"))
    assert prov["tables"]["regioninfo"]["verified"] == "known sha256"
    assert prov["builds"]["windows"]["paver_check"] == "passed"


@pytest.mark.parametrize("case", ["stamp", "index", "pin"])
def test_206_builds_that_fail_a_check_are_not_banked(cdn, tmp_path, case):
    from cdumm.engine import format3_206 as F
    row = BuildRow("2.07.02", "2026-12-17", (27464221,), {"windows": 9},
                   paver="020007000200")
    pols = F.load_policies()
    if case == "stamp":
        d = _206("020007000100", gid=9)
    elif case == "index":
        d = _206("020007000200", gid=9, bad_pamt=True)
    else:
        b, h = _pair("vanilla_b26949954", "regioninfo")
        d = FakeDepot({"regioninfo": (b[:-1] + bytes([b[-1] ^ 1]), h)},
                      gid=9, paver=bytes.fromhex("020007000200") + bytes(22))
    src = FakeSource(cdn, [d])
    r = Fetcher(src, _table(row), tmp_path, policies=pols).fetch(
        row, ["regioninfo"], ["windows"])
    assert not r.ok and r.error.kind == "verify", r.summary()
    assert not (tmp_path / "2.07.02").exists()


def test_a_table_the_build_lacks_is_named(cdn, tmp_path):
    d = FakeDepot({"skill": _pair("vanilla113", "skill")}, gid=3)
    src = FakeSource(cdn, [d])
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 3})
    r = _fetcher(src, _table(row), tmp_path).fetch(
        row, ["skill", "nosuchtable"], ["windows"])
    assert r.fetched == ["skill"] and r.missing == ["nosuchtable"]
    assert "it has no nosuchtable table" in r.summary()


def test_cancel_leaves_no_partial_folder(cdn, tmp_path):
    d = FakeDepot({"skill": _pair("vanilla113", "skill")}, gid=3)
    src = FakeSource(cdn, [d])
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 3})
    stop = threading.Event()

    def progress(text, done, total):
        if "Downloading" in text:
            stop.set()
    r = _fetcher(src, _table(row), tmp_path, cancel=stop,
                 progress=progress).fetch(row, ["skill"], ["windows"])
    assert r.error is not None and r.error.kind == "cancelled"
    assert not (tmp_path / "1.13.00" / "skill.pabgb.zlib").exists()
    B.clean_staging(tmp_path)
    assert not (tmp_path / ".staging").exists()


def test_a_plan_fetches_every_build_and_goes_on_past_a_failure(cdn,
                                                               tmp_path):
    ok = FakeDepot({"skill": _pair("vanilla113", "skill")}, gid=1)
    src = FakeSource(cdn, [ok])
    a = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1})
    b = BuildRow("1.14.00", "2026-07-10", (2,), {"windows": 999})
    t = _table(a, b)
    needs = [FetchNeed(1, "M", "skill", "gamedata/skill.pabgb",
                       "R-NOSOURCE", [], "for game 1.14 and 1.13")]
    plan = make_plan(needs, t, ["windows"])
    assert [x.row.version for x in plan.builds] == ["1.13.00", "1.14.00"]
    got = fetch_plan(src, t, tmp_path, plan, ["windows"],
                     progress=lambda *a: None)
    assert [r.ok for r in got] == [True, False]
    assert got[1].error.kind == "nocode"
    assert [h.label for h in B.held_builds(tmp_path)] == ["1.13.00"]


def test_delete_build_stays_inside_the_bank(tmp_path):
    (tmp_path / "bank" / "1.0").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    with pytest.raises(ValueError):
        B.delete_build(tmp_path / "bank", tmp_path / "other")
    B.delete_build(tmp_path / "bank", tmp_path / "bank" / "1.0")
    assert not (tmp_path / "bank" / "1.0").exists()
