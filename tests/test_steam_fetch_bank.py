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


# ── review fixes ────────────────────────────────────────────────────────

def _bumped(pair: tuple[bytes, bytes]) -> tuple[bytes, bytes]:
    b, h = pair
    return b[:-1] + bytes([b[-1] ^ 0x5A]), h


def test_a_changed_manifest_id_fetches_the_table_again(cdn, tmp_path):
    """A banked table counts as held only while the build table names the
    manifest it came from (a corrected "inferred" id)."""
    old = _pair("vanilla113", "skill")
    new = _bumped(old)
    k = bytes(range(32))                  # one depot, one key
    src = FakeSource(cdn, [FakeDepot({"skill": old}, gid=111, key=k),
                           FakeDepot({"skill": new}, gid=222, key=k)])
    r1 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 111})
    assert _fetcher(src, _table(r1), tmp_path).fetch(
        r1, ["skill"], ["windows"]).fetched == ["skill"]
    r2 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 222})
    r = _fetcher(src, _table(r2), tmp_path).fetch(r2, ["skill"],
                                                  ["windows"])
    assert r.ok and r.fetched == ["skill"] and r.held == [], r.summary()
    (t,) = SourceBank([tmp_path]).tables("skill")
    assert t.body == new[0]
    prov = json.loads((tmp_path / "1.04.01" / "provenance.json")
                      .read_text("utf-8"))
    assert prov["tables"]["skill"]["manifest"] == "222"
    assert prov["builds"]["windows"]["manifest"] == "222"


def test_a_stale_table_not_asked_for_is_deleted(cdn, tmp_path):
    tabs = {s: _pair("vanilla113", s) for s in ("iteminfo", "skill")}
    k = bytes(range(32))
    src = FakeSource(cdn, [FakeDepot(tabs, gid=111, key=k),
                           FakeDepot({"skill": tabs["skill"]}, gid=222,
                                     key=k)])
    r1 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 111})
    _fetcher(src, _table(r1), tmp_path).fetch(r1, ["iteminfo", "skill"],
                                              ["windows"])
    assert SourceBank([tmp_path]).tables("iteminfo")
    r2 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 222})
    r = _fetcher(src, _table(r2), tmp_path).fetch(r2, ["skill"],
                                                  ["windows"])
    assert r.dropped == ["iteminfo"] and r.fetched == ["skill"]
    assert "removed iteminfo" in r.summary()
    assert not SourceBank([tmp_path]).tables("iteminfo")
    assert not list((tmp_path / "1.04.01").glob("iteminfo.*"))


def test_a_stale_table_goes_even_when_the_new_fetch_fails(cdn, tmp_path):
    old = _pair("vanilla113", "skill")
    src = FakeSource(cdn, [FakeDepot({"skill": old}, gid=111)])
    r1 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 111})
    _fetcher(src, _table(r1), tmp_path).fetch(r1, ["skill"], ["windows"])
    r2 = BuildRow("1.04.01", "2026-04-01", (1,), {"windows": 333})
    r = _fetcher(src, _table(r2), tmp_path).fetch(r2, ["skill"],
                                                  ["windows"])
    assert not r.ok and r.error.kind == "nocode"
    assert not SourceBank([tmp_path]).tables("skill")


def test_a_mac_depot_with_its_dlc_inside_finds_the_game_root():
    """The 2.07.03 macOS copy holds packages/dlc/dlc_01/ with its own
    meta/0.paver and 0008/0.pamt inside packages/."""
    from cdumm.steam_fetch.depot import Manifest, ManifestFile, Recipe
    root = "Crimson Desert.app/Contents/Resources/packages/"
    names = ["meta/0.paver", "meta/0.papgt", "0008/0.pamt", "0008/0.paz",
             "dlc/dlc_01/meta/0.paver", "dlc/dlc_01/0008/0.pamt",
             "dlc/dlc_01/0008/0.paz"]
    files = [ManifestFile(root + n, 1, 0, []) for n in names]
    r = Recipe.from_manifest(Manifest(3321462, 1, 0, False, files))
    assert r.root == root.lower()        # paths are kept lower-case
    assert set(r.files) == {"meta/0.paver", "meta/0.papgt",
                            "0008/0.pamt", "0008/0.paz"}
    # two unrelated game folders side by side are still refused
    two = [ManifestFile(a + n, 1, 0, []) for a in ("a/", "b/")
           for n in ("meta/0.paver", "0008/0.pamt")]
    with pytest.raises(Exception) as e:
        Recipe.from_manifest(Manifest(3321462, 1, 0, False, two))
    assert getattr(e.value, "kind", None) == "layout"


def test_a_manifest_the_servers_no_longer_have_tries_the_other_os(cdn,
                                                                  tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    win = FakeDepot(tabs, depot=DEPOTS["windows"], gid=1)
    mac = FakeDepot(tabs, depot=DEPOTS["macos"], gid=2)
    src = FakeSource(cdn, [win, mac])
    for p in [p for p in cdn.srv.objects if p.startswith(
            f"depot/{DEPOTS['windows']}/manifest/")]:
        del cdn.srv.objects[p]                       # HTTP 404
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1, "macos": 2})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["windows", "macos"])
    assert r.ok and r.os_name == "macos", r.summary()
    assert [o for o, _e in r.errors] == ["windows"]


def test_every_failed_os_is_named(cdn, tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    mac = FakeDepot(tabs, depot=DEPOTS["macos"], gid=2, root="x/")
    mac2 = FakeDepot(tabs, depot=DEPOTS["macos"], gid=2, root="y/")
    mac.files.update(mac2.files)
    # a Mac manifest with two game folders (layout), Windows denied
    from cdumm.steam_fetch.depot import build_manifest, parse_manifest
    both = parse_manifest(mac.manifest, mac.key).files + \
        parse_manifest(mac2.manifest, mac2.key).files
    mac.objects[f"depot/{mac.depot}/manifest/2/5/{mac.code}"] = \
        build_manifest(mac.depot, 2, both, mac.key)
    src = FakeSource(cdn, [mac], deny={DEPOTS["windows"]})
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1, "macos": 2})
    r = _fetcher(src, _table(row), tmp_path).fetch(row, ["skill"],
                                                   ["macos", "windows"])
    assert not r.ok
    assert [o for o, _e in r.errors] == ["macos", "windows"]
    text = r.summary()
    assert "macOS files" in text and "layout" in text.lower()


def test_one_table_failing_its_check_keeps_the_others(cdn, tmp_path):
    tabs = {s: _pair("vanilla113", s) for s in ("iteminfo", "skill")}
    src = FakeSource(cdn, [FakeDepot(tabs, gid=5)])
    row = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 5},
                   tables_sha256={"skill": {"pabgb": "0" * 64}})
    r = _fetcher(src, _table(row), tmp_path).fetch(
        row, ["iteminfo", "skill"], ["windows"])
    assert r.ok and r.fetched == ["iteminfo"], r.summary()
    assert list(r.failed) == ["skill"]
    assert "skill didn't check out" in r.summary()
    assert SourceBank([tmp_path]).tables("iteminfo")
    assert not SourceBank([tmp_path]).tables("skill")


def test_a_full_disk_keeps_the_builds_already_banked(cdn, tmp_path,
                                                     monkeypatch):
    import errno
    k = bytes(range(32))
    a_d = FakeDepot({"skill": _pair("vanilla113", "skill")}, gid=1, key=k)
    b_d = FakeDepot({"skill": _pair("vanilla113", "skill")}, gid=2, key=k)
    src = FakeSource(cdn, [a_d, b_d])
    a = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1})
    b = BuildRow("1.14.00", "2026-07-10", (2,), {"windows": 2})
    t = _table(a, b)
    real = Fetcher._write

    def write(self, folder, files):
        if folder.name == "1.14.00":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, folder, files)
    monkeypatch.setattr(Fetcher, "_write", write)
    needs = [FetchNeed(1, "M", "skill", "gamedata/skill.pabgb",
                       "R-NOSOURCE", [], "for game 1.14 and 1.13")]
    got = fetch_plan(src, t, tmp_path, make_plan(needs, t, ["windows"]),
                     ["windows"], progress=lambda *x: None)
    assert [r.ok for r in got] == [True, False]
    assert got[0].fetched == ["skill"]
    assert got[1].error.kind == "disk"
    assert "free space" in got[1].summary()
    assert [h.label for h in B.held_builds(tmp_path)] == ["1.13.00"]


def test_chunks_are_kept_for_one_build_only(cdn, tmp_path):
    tabs = {"skill": _pair("vanilla113", "skill")}
    k = bytes(range(32))
    src = FakeSource(cdn, [FakeDepot(tabs, gid=1, key=k),
                           FakeDepot(tabs, gid=2, key=k)])
    a = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1})
    b = BuildRow("1.14.00", "2026-07-10", (2,), {"windows": 2})
    f = _fetcher(src, _table(a, b), tmp_path)
    f.fetch(a, ["skill"], ["windows"])
    n = len(f._plain)
    assert n > 0
    f.fetch(b, ["skill"], ["windows"])
    assert len(f._plain) <= n


def _two_builds(cdn, tabs=None):
    k = bytes(range(32))
    tabs = tabs or {"skill": _pair("vanilla113", "skill")}
    src = FakeSource(cdn, [FakeDepot(tabs, gid=1, key=k),
                           FakeDepot(tabs, gid=2, key=k)])
    a = BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 1})
    b = BuildRow("1.14.00", "2026-07-10", (2,), {"windows": 2})
    needs = [FetchNeed(1, "M", "skill", "gamedata/skill.pabgb",
                       "R-NOSOURCE", [], "for game 1.14 and 1.13")]
    return src, _table(a, b), needs


def test_a_download_cut_short_costs_one_build_at_most(cdn, tmp_path):
    src, t, needs = _two_builds(cdn)
    (path,) = [p for p in cdn.srv.objects if "/manifest/1/" in p]
    cdn.srv.cut[path] = 100
    got = fetch_plan(src, t, tmp_path, make_plan(needs, t, ["windows"]),
                     ["windows"])
    assert [r.ok for r in got] == [False, True], [r.summary() for r in got]
    assert got[0].error.kind == "network"
    assert cdn.requests.count(path) == 3             # it was retried


def test_an_unforeseen_error_costs_one_build(cdn, tmp_path, monkeypatch):
    src, t, needs = _two_builds(cdn)
    real = Fetcher._entries

    def entries(self, pamt):
        if not (tmp_path / "1.13.00").exists():
            (tmp_path / "1.13.00").mkdir(parents=True)
            raise KeyError("x")
        return real(self, pamt)
    monkeypatch.setattr(Fetcher, "_entries", entries)
    got = fetch_plan(src, t, tmp_path, make_plan(needs, t, ["windows"]),
                     ["windows"])
    assert [r.ok for r in got] == [False, True]
    assert got[0].error.kind == "failed" and "KeyError" in got[0].summary()


def test_a_cancelled_fetch_leaves_no_folders(cdn, tmp_path):
    src, t, needs = _two_builds(cdn)
    bank = tmp_path / "bank"
    stop = threading.Event()

    def progress(text, done, total):
        if "Downloading" in text:
            stop.set()
    got = fetch_plan(src, t, bank, make_plan(needs, t, ["windows"]),
                     ["windows"], cancel=stop, progress=progress)
    assert [r.error.kind for r in got] == ["cancelled", "cancelled"]
    assert not bank.exists()


def test_what_the_bank_has_settled_is_not_planned_again(cdn, tmp_path):
    from cdumm.steam_fetch.plan import offer_plan, offerable, open_rows
    src, t, needs = _two_builds(cdn)
    needs.append(FetchNeed(2, "N", "nosuchtable", "gamedata/n.pabgb",
                           "R-NOSOURCE", [], ""))
    plan = offer_plan(needs, t, tmp_path)
    assert [b.row.version for b in plan.builds] == ["1.13.00", "1.14.00"]
    assert plan.unknown == needs[1:]
    # one build held: only the other is planned
    assert Fetcher(src, t, tmp_path, policies=[]).fetch(
        t.rows[0], ["skill"], ["windows"]).ok
    plan = offer_plan(needs, t, tmp_path)
    assert [b.row.version for b in plan.builds] == ["1.14.00"]
    # a table the builds were found not to have is settled too
    for r in t.rows:
        got = Fetcher(src, t, tmp_path, policies=[]).fetch(
            r, ["skill", "nosuchtable"], ["windows"])
        assert got.missing == ["nosuchtable"]
    plan = offer_plan(needs, t, tmp_path)
    assert not offerable(plan) and open_rows(needs, t, tmp_path) == []
    assert not offer_plan(needs, t, tmp_path, every_version=True).builds
    # a row naming other Steam files settles nothing
    t2 = _table(BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 9}),
                t.rows[1])
    plan = offer_plan(needs, t2, tmp_path)
    assert [b.row.version for b in plan.builds] == ["1.13.00"]
    assert plan.unknown == needs[1:]
