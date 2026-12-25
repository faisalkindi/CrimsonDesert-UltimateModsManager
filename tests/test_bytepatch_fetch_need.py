"""From a refused old byte-patch mod to a translated one, through a
Steam fetch: ``R-NOSOURCE`` -> ``FetchNeed`` -> plan -> fetch (a fake
depot on 127.0.0.1) -> bank folder -> the translator again.

The installed table is the committed 2.07 ``regioninfo`` fixture; the
mod's build is the committed 2.04.08 ``regioninfo`` fixture, served as
Steam would serve it. The mod's six changes are byte patches on 2.04.08
records, each on a value 2.07 still holds."""
from __future__ import annotations

import zlib
from pathlib import Path

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_apply as fa
from cdumm.engine.source_bank import SourceBank
from cdumm.engine.table_lazy_206 import open_lazy
from cdumm.steam_fetch.builds import BuildRow, BuildTable
from cdumm.steam_fetch.fetcher import fetch_plan
from cdumm.steam_fetch.plan import FetchNeed, make_plan
from tests.steam_fake import CdnServer, FakeDepot, FakeSource
from tests.test_bytepatch_translate import _bump, _change, _leaves, _records

FIX = Path(__file__).parent / "fixtures"
GF = "gamedata/regioninfo.pabgb"
STATED = "Old Region Tweak for game 2.04.08"


def _pair(folder):
    d = FIX / folder
    return (zlib.decompress((d / "regioninfo.pabgb.zlib").read_bytes()),
            zlib.decompress((d / "regioninfo.pabgh.zlib").read_bytes()))


@pytest.fixture(scope="module")
def live():
    lz, why = open_lazy("regioninfo", *_pair("vanilla_b26949954"))
    assert lz is not None, why
    return lz


def _mod_changes(live, old: bytes, offs: dict[int, int]) -> list[dict]:
    """Six 4-byte patches on 2.04.08 records, each on a value of the same
    record that 2.07 holds once in that record."""
    starts = sorted(offs.values()) + [len(old)]
    end = {s: starts[i + 1] for i, s in enumerate(starts[:-1])}
    body = live.table.body
    out = []
    for key, _n, _p in _records(live):
        if key not in offs:
            continue
        base = live.table.record(key).span[0] + live.table.frame.key_size \
            + 4
        s = offs[key]
        rec = old[s:end[s]]
        for _path, off in _leaves(live, key):
            v = body[base + off:base + off + 4]
            if len(set(v)) >= 3 and rec.count(v) == 1:
                o = s + rec.index(v)
                out.append(_change(old, o, _bump(v)))
                break
        if len(out) == 6:
            return out
    raise AssertionError("fixture changed")


def _translate(live, changes, bank):
    return T.translate_group(7, "Old Region Tweak", GF, changes, live,
                             bank=bank, stated=STATED, game="game 2.07")


def test_a_refused_mod_translates_once_its_build_is_fetched(live, tmp_path):
    from cdumm.engine.source_bank import SourceTable
    old_b, old_h = _pair("vanilla20408")
    _ks, offs, _order = SourceTable("x", "regioninfo", old_b, old_h).frame()
    changes = _mod_changes(live, old_b, offs)
    bank_dir = tmp_path / "bank"

    # 1. Apply: no held build matches the mod's bytes.
    res = _translate(live, changes, SourceBank.from_env(extra=[bank_dir]))
    assert res.counts() == {"R-NOSOURCE": 6}
    need = fa._fetch_need(res, 7, "Old Region Tweak", GF, STATED,
                          "game 2.07")
    assert need == {"mod_id": 7, "mod_name": "Old Region Tweak",
                    "stem": "regioninfo", "game_file": GF,
                    "reason": "R-NOSOURCE", "versions": [],
                    "stated": STATED, "installed": "2.07"}

    # 2. The plan names the build the mod states, and nothing else.
    row = BuildRow("2.04.08", "2026-06-20", (25116796,), {"windows": 77})
    table = BuildTable([row], 3321460, {"windows": 3321461,
                                        "macos": 3321462})
    plan = make_plan([FetchNeed.from_dict(need)], table, ["windows"])
    assert [(b.row.version, b.stems) for b in plan.builds] == \
        [("2.04.08", {"regioninfo"})]

    # 3. Fetch it from the fake depot into the bank.
    cdn = CdnServer()
    try:
        src = FakeSource(cdn, [FakeDepot({"regioninfo": (old_b, old_h)},
                                         gid=77)])
        (got,) = fetch_plan(src, table, bank_dir, plan, ["windows"])
    finally:
        cdn.close()
    assert got.ok and got.fetched == ["regioninfo"], got.summary()

    # 4. Apply again: the same changes land on 2.07's fields.
    res = _translate(live, changes, SourceBank.from_env(extra=[bank_dir]))
    assert res.translated == 6 and not res.refusals, res.messages("g")
    assert res.source == "2.04.08"
    assert fa._fetch_need(res, 7, "x", GF, STATED) is None


def test_a_refusal_for_another_reason_asks_for_no_fetch(live):
    res = T.GroupResult(1, "m", GF, "regioninfo", 1)
    res.refusals.append(T.Refusal("R-NODECODER", [0], "no layout"))
    assert fa._fetch_need(res, 1, "m", GF, "") is None


def test_an_unheld_refusal_names_its_versions(live, monkeypatch):
    body = live.table.body
    changes = []
    for key, _n, _p in _records(live):
        base = live.table.record(key).span[0] + live.table.frame.key_size \
            + 4
        for _path, off in _leaves(live, key):
            at = base + off
            if body.count(body[at:at + 4]) <= 4 and len(changes) < 12:
                changes.append(_change(body, at, _bump(body[at:at + 4])))
    monkeypatch.setattr(T, "_unheld_neighbours", lambda *_a: ["2.06"])
    res = T.translate_group(7, "Old Mod", GF, changes, live,
                            bank=SourceBank([]), stated="", game="game 2.07")
    need = fa._fetch_need(res, 7, "Old Mod", GF, "")
    assert need["reason"] == "R-UNHELD" and need["versions"] == ["2.06"]


def _refused(code: str) -> T.GroupResult:
    res = T.GroupResult(1, "m", GF, "regioninfo", 3)
    res.refusals.append(T.Refusal(code, [0, 1, 2], "refused"))
    return res


def test_a_partial_match_asks_for_the_mods_own_build():
    """The closest held build matching only some changes (R-PARTIALMATCH)
    still means the mod's own build is missing: whether a fetch is offered
    must not depend on what the bank already holds."""
    res = _refused("R-PARTIALMATCH")
    assert res.fetch_reason() == "R-PARTIALMATCH"
    need = fa._fetch_need(res, 1, "stamina_v1.02.00", GF,
                          "stamina for game 1.02.00")
    assert need is not None and need["reason"] == "R-PARTIALMATCH"
    table = BuildTable([BuildRow("1.02.00", "2026-03-27", (1,),
                                 {"windows": 5})], 3321460,
                       {"windows": 3321461, "macos": 3321462})
    plan = make_plan([FetchNeed.from_dict(need)], table, ["windows"])
    assert [b.row.version for b in plan.builds] == ["1.02.00"]


def test_no_fetch_hint_for_versions_with_no_known_steam_files():
    """1.13.x has no manifest id in the shipped build table: the refusal
    must not promise a fetch, and no dialog opens. A mod naming no
    version still gets one (the player can pick a version)."""
    from cdumm.steam_fetch.builds import load_builds
    shipped = load_builds(None)
    assert shipped.by_version("1.13.00")
    assert not any(r.fetchable() for r in shipped.family("1.13"))
    assert fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "made for game 1.13") is None
    assert fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "made for game 1.04") is not None
    assert fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "no version here") is not None


def test_the_installed_version_is_never_offered():
    """A mod that names the installed version and still matches nothing:
    CDUMM already compared it with those tables, so there is nothing to
    fetch. With an older version named too, only that one is planned."""
    from cdumm.steam_fetch.builds import load_builds
    here = "game 2.07.03"
    assert fa._installed_version(here) == "2.07.03"
    assert fa._installed_version("game 2.07.02 (or a later build with the "
                                 "same table bytes)") == "2.07.02"
    assert fa._installed_version("game 2.06 or later") == ""
    only = fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "made for game 2.07.03", here)
    assert only is None
    assert fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "made for game 2.07.03", "game 2.08") is not None
    need = fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF,
                          "game 2.05.01, updated to game 2.07.03", here)
    shipped = load_builds(None)
    for every in (False, True):
        plan = make_plan([FetchNeed.from_dict(need)], shipped, ["windows"],
                         every_version=every)
        got = [b.row.version for b in plan.builds]
        assert "2.05.01" in got and "2.07.03" not in got
    # nothing stated: every version but the installed one
    need = fa._fetch_need(_refused("R-NOSOURCE"), 1, "m", GF, "", here)
    plan = make_plan([FetchNeed.from_dict(need)], shipped, ["windows"],
                     every_version=True)
    got = [b.row.version for b in plan.builds]
    assert "2.07.02" in got and "2.07.03" not in got


@pytest.mark.parametrize("matching, reason", [
    (0, "R-NOSOURCE"), (6, "R-PARTIALMATCH")])
def test_one_apply_hands_the_gui_what_to_fetch(tmp_path, monkeypatch,
                                               matching, reason):
    """Apply's own expansion step reports the need beside the refusal, and
    it survives the worker process's JSON pipe into a plan."""
    import json
    import sqlite3
    from types import SimpleNamespace

    from cdumm.steam_fetch.builds import load_builds
    van = _pair("vanilla_b26949954")
    lz, _why = open_lazy("regioninfo", *van)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.delenv("CDUMM_SOURCE_BANK", raising=False)
    monkeypatch.setattr(fa, "_fetched_bank_dirs", list)
    changes = []
    body = van[0]
    for key, _n, _p in _records(lz)[:matching]:
        at = lz.table.record(key).span[0] + 16
        changes.append(_change(body, at, _bump(body[at:at + 4])))
    changes += [{"offset": 100 + 64 * i, "original": f"fe{i:02x}dcba98765432",
                 "patched": f"fe{i:02x}dcba98765433"} for i in range(4)]
    src = tmp_path / "old.json"
    src.write_text(json.dumps({"title": "Region Tweak for game 1.04"}),
                   encoding="utf-8")
    db = SimpleNamespace(connection=sqlite3.connect(":memory:"))
    db.connection.execute(
        "CREATE TABLE mods (id INTEGER PRIMARY KEY, name TEXT, "
        "json_source TEXT, enabled INT, mod_type TEXT, priority INT, "
        "disabled_patches TEXT, custom_values TEXT)")
    db.connection.execute("INSERT INTO mods VALUES (3, 'Region Tweak', ?, 1, "
                          "'paz', 1, NULL, NULL)", (str(src),))
    refused, warnings = [], []
    fa.expand_format3_into_aggregated(
        {GF: [{**c, "_source_mod_id": 3} for c in changes]}, {}, db,
        lambda t: van if t.endswith("regioninfo.pabgb") else None,
        warnings_out=warnings, refused_206_out=refused)
    needs = [r["fetch"] for r in refused if r.get("fetch")]
    assert [n["reason"] for n in needs] == [reason], refused
    assert any(fa.FETCH_HINT in r for r in refused[0]["reasons"])
    needs = json.loads(json.dumps(needs))
    plan = make_plan([FetchNeed.from_dict(n) for n in needs],
                     load_builds(None), ["windows"])
    assert {"1.04.00", "1.04.02"} & {b.row.version for b in plan.builds}
    assert all(b.stems == {"regioninfo"} for b in plan.builds)


def test_the_worker_passes_the_needs_on_and_the_window_offers_them(
        monkeypatch, capsys):
    """ApplyWorker's signal -> the worker process's JSON lines -> the
    window's done handler -> the offer. After a failed Apply (an error
    line) nothing is offered."""
    import json
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    pytest.importorskip("pytestqt")
    from cdumm import worker_process as W
    from cdumm.engine import apply_engine as A
    from cdumm.gui import fluent_window as FW
    from cdumm.gui import steam_fetch_dialog as D
    need = {"mod_id": 3, "stem": "regioninfo", "reason": "R-NOSOURCE"}
    monkeypatch.setattr(A.ApplyWorker, "run",
                        lambda self: self.fetch_needs.emit([need]))
    W._run_apply("g", "v", "d")
    msgs = [json.loads(x) for x in capsys.readouterr().out.splitlines()
            if x.startswith("{")]           # not Qt widgets' own banner
    assert {"type": "fetch_needs", "needs": [need]} in msgs

    offered, handler = [], []
    monkeypatch.setattr(D, "offer_fetch",
                        lambda _w, needs, _again, **_kw: offered.append(
                            needs))
    monkeypatch.setattr(FW, "InfoBar", MagicMock())
    win = MagicMock()
    win._active_worker = None
    win._startup_context = {}
    win._pending_removals = []
    win._applied_state = {}
    win._game_dir = SimpleNamespace()       # any set value: never opened
    monkeypatch.setattr("cdumm.engine.version_detector.detect_game_version",
                        lambda _d: None)
    monkeypatch.setattr(
        "cdumm.engine.version_detector.stamp_enabled_mods_as_current",
        lambda *_a: None)
    win._run_qprocess = lambda _args, _tip, done: handler.append(done)
    FW.CdummWindow._on_apply(win)
    handler[0](msgs)
    assert offered == [[need]]
    handler[0]([{"type": "error", "msg": "x"}, *msgs])
    assert offered == [[need]]
