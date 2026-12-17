"""Game 2.07.01 write policy (Steam build 27311695, ``meta/0.paver``
2.7.1.1).

2.07.01 changed no layout: ``schemas/layouts/writable/2.07.01.json`` walks
the 2.07 layout (``"layouts": "2.07"``). All 135 base tables are
byte-identical to 2.07, and so are 69 of the 71 dlc_01 copies; the DLC
copies of conditioninfo and gameeventhandler changed (same sizes, same
record counts), as they did between 2.06 and 2.06.1. ``open_dlc_copy`` needs
a DLC pin in a policy whose base pin also matches, so 2.07.01 gets a policy
of its own: the 2.07 base pins re-checked against the 2.07.01 exe, and the
2.07.01 DLC bytes.

The JSON is checked against itself and the 2.07 policy here, always.
Against the game it needs a 2.07.01 install: set CDUMM_GAME_DIR to one
(read only) and the gated tests check every base and dlc_01 pin and the
exe's field order.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.semantic import build_layouts as BL
from cdumm.semantic.parser import parse_pabgh_index
from cdumm.semantic.record_header import KeyOrdinalIndex

from .test_build_layouts_206 import _field_ends
from .test_format3_207_policies import _fixture_206, _fixtures_by_207_pin

_REPO = Path(__file__).resolve().parents[1]
_SCHEMAS = _REPO / "schemas" / "layouts"
_WRITABLE = _SCHEMAS / "writable"
PAVER_20701 = "0200070001000100000006000000646c635f30310e0000007bf95ca3"
CHANGED_DLC = {"conditioninfo", "gameeventhandler"}
GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")


def _is_20701_install(game: Path) -> bool:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex() == PAVER_20701
    except OSError:
        return False


needs_20701 = pytest.mark.skipif(
    not _is_20701_install(GAME),
    reason="set CDUMM_GAME_DIR to a game 2.07.01 install (read only)")


def _raw(name: str) -> dict:
    return json.loads((_WRITABLE / name).read_text(encoding="utf-8"))


def _policy(game: str) -> F.WritePolicy:
    return next(p for p in F.load_policies() if p.game == game)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ── the JSON ─────────────────────────────────────────────────────────────


def test_load_policies_puts_2_07_01_first_on_the_2_07_layout():
    # 2.07.02 (the same 2.07 layout) comes before it:
    # test_format3_20702_policy.py.
    policies = [p for p in F.load_policies() if p.game != "2.07.02"]
    assert [p.game for p in policies][:4] == ["2.07.01", "2.07", "2.06.1",
                                              "2.06"]
    assert [p.layouts for p in policies][:2] == ["2.07", "2.07"]
    assert [p.steam_build for p in policies][:2] == [27311695, 27279318]


def test_2_07_01_policy_header():
    raw = _raw("2.07.01.json")
    assert raw["format"] == F.POLICY_FORMAT
    assert (raw["game"], raw["steam_build"], raw["layouts"]) == (
        "2.07.01", 27311695, "2.07")
    assert raw["paver"] == {"version": "2.7.1.1", "hex": PAVER_20701}
    assert "game 2.07.01 (meta/0.paver 2.7.1.1, Steam build 27311695)" \
        in raw["about"]
    assert "the 2.07.01 executable reads the 2.07 layout's" in raw["about"]
    assert "exact game 2.07.01 bytes" in raw["dlc_about"]
    assert "on which the 2.07 layout tiles" in raw["dlc_about"]


def test_base_pins_are_the_2_07_pins_checked_on_the_2_07_01_exe():
    """Every base table is byte-identical in 2.07 and 2.07.01, so every pin
    but ``why`` equals 2.07's; ``why`` names the 2.07.01 exe."""
    p20701, p207 = _raw("2.07.01.json"), _raw("2.07.json")
    assert set(p20701["tables"]) == set(p207["tables"])
    assert len(p20701["tables"]) == 135
    for stem, pin in p20701["tables"].items():
        old = p207["tables"][stem]
        assert {k: v for k, v in pin.items() if k != "why"} == {
            k: v for k, v in old.items() if k != "why"}, stem
        assert pin["why"] == old["why"].replace("the 2.07 exe",
                                                "the 2.07.01 exe"), stem
        assert "the 2.07.01 exe" in pin["why"], stem
    assert {k: v.replace("game 2.07.01", "game 2.07")
            for k, v in p20701["excluded"].items()} == p207["excluded"]


def test_base_pins_agree_with_the_2_07_layout():
    layout = json.loads((_SCHEMAS / "2.07.json").read_text(encoding="utf-8"))
    for stem, pin in _raw("2.07.01.json")["tables"].items():
        lt = layout["tables"][stem]
        assert pin["layout_fields_sha256"] == F._layout_fields_sha(
            "2.07", pin["class"]), stem
        for k in ("class", "key_size", "records", "pabgb_sha256",
                  "pabgh_sha256", "field_ends_sha256"):
            assert pin[k] == lt[k], (stem, k)


def test_dlc_pins_differ_from_2_07_only_for_the_two_changed_copies():
    d20701 = _raw("2.07.01.json")["dlc_tables"]
    d207 = _raw("2.07.json")["dlc_tables"]["dlc_01"]
    assert set(d20701) == {"dlc_01"}
    pins = d20701["dlc_01"]
    assert set(pins) == set(d207) and len(pins) == 71
    assert {s for s in pins if pins[s] != d207[s]} == CHANGED_DLC
    base = _raw("2.07.01.json")["tables"]
    for stem in CHANGED_DLC:
        new, old = pins[stem], d207[stem]
        # Same table shape, new bytes.
        for k in ("class", "key_size", "records", "pabgb_size", "pabgh_size",
                  "layout_fields_sha256"):
            assert new[k] == old[k], (stem, k)
        assert new["pabgb_sha256"] != old["pabgb_sha256"], stem
        assert (new["class"], new["key_size"], new["layout_fields_sha256"]) == (
            base[stem]["class"], base[stem]["key_size"],
            base[stem]["layout_fields_sha256"]), stem


def test_bytes_both_2_07_policies_pin_open_on_the_2_07_layout():
    """Committed 2.06 fixtures that are byte-identical in 2.07 are pinned by
    2.07.01 too; the newest policy matches, and it walks the 2.07 layout."""
    same, _changed = _fixtures_by_207_pin()
    assert same
    p20701 = _policy("2.07.01")
    for stem in same:
        body, header = _fixture_206(stem)
        t, why = F.open_table(stem, body, header)
        assert why is None and t.schema.build == "2.07", (stem, why)
        t, why = F.open_table(stem, body, header, policy=p20701)
        assert why is None and t.schema.build == "2.07", (stem, why)


# ── a game 2.07.01 install (CDUMM_GAME_DIR) ──────────────────────────────


def _base_and_dlc(game: Path):
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz

    def by_stem(pamt: Path, suffix: str) -> dict[str, dict[str, object]]:
        by: dict[str, dict[str, object]] = {}
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, k in ((".staticinfobody", "b"),
                           (".staticinfoheader", "h")):
                if fn.endswith(suffix + ext):
                    by.setdefault(fn[:-len(suffix + ext)], {})[k] = e
        return by

    want = set(_policy("2.07.01").tables)
    base = by_stem(game / "0008" / "0.pamt", "")
    dlc = by_stem(game / "dlc" / "dlc_01" / "0008" / "0.pamt", ".dlc_01")
    base_t = {s: (_extract_from_paz(base[s]["b"]), _extract_from_paz(base[s]["h"]))
              for s in want if len(base.get(s, {})) == 2}
    dlc_t = {s: (_extract_from_paz(dlc[s]["b"]), _extract_from_paz(dlc[s]["h"]))
             for s in _policy("2.07.01").dlc_tables["dlc_01"]
             if len(dlc.get(s, {})) == 2}
    return base_t, dlc_t


@pytest.fixture(scope="module")
def install():
    return _base_and_dlc(GAME)


@needs_20701
def test_every_2_07_01_pin_matches_the_install(install):
    base, _dlc = install
    pol = _policy("2.07.01")
    b207 = next(b for b in BL.builds() if b.build == "2.07")
    raw = _raw("2.07.01.json")["tables"]
    assert set(base) == set(pol.tables)
    bad = {}
    for stem, pin in sorted(pol.tables.items()):
        body, header = base[stem]
        why = []
        if (len(body), len(header)) != (pin.pabgb_size, pin.pabgh_size):
            why.append("size")
        if (_sha(body), _sha(header)) != (pin.pabgb_sha256, pin.pabgh_sha256):
            why.append("sha256")
        ks, offs = parse_pabgh_index(header, stem, body=body)
        if not isinstance(offs, KeyOrdinalIndex) or len(offs) != pin.records \
                or ks != pin.key_size:
            why.append("records/key size")
        else:
            descs = [d for _n, d in b207.fields[pin.cls]]
            tiled, digest = _field_ends(descs, body, offs, ks)
            if tiled != pin.records or digest != raw[stem]["field_ends_sha256"]:
                why.append("field ends")
            if offs.count_width != raw[stem]["count_width"]:
                why.append("count width")
        t, refusal = F.open_table(stem, body, header, policy=pol)
        if t is None or t.schema.build != "2.07":
            why.append(f"open_table: {refusal}")
        if why:
            bad[stem] = why
    assert bad == {}


@needs_20701
def test_every_2_07_01_dlc_copy_opens_and_2_07_alone_refuses_the_two_changed(
        install, monkeypatch):
    base, dlc = install
    pins = _policy("2.07.01").dlc_tables["dlc_01"]
    assert set(dlc) == set(pins) and len(pins) == 71
    for stem, pin in pins.items():
        body, header = dlc[stem]
        assert (_sha(body), _sha(header)) == (pin.pabgb_sha256,
                                              pin.pabgh_sha256), stem
        t, why = F.open_dlc_copy(stem, "dlc_01", body, header, *base[stem])
        assert why is None and t.schema.build == "2.07", (stem, why)
        assert len(t.frame.entries) == pin.records, stem
    # The two changed copies keep the 2.07 layout pin's record shape: every
    # field ends where it did on the 2.07 bytes (only a key changed).
    b207 = next(b for b in BL.builds() if b.build == "2.07")
    for stem in CHANGED_DLC:
        body, header = dlc[stem]
        ks, offs = parse_pabgh_index(header, stem, body=body)
        lt = b207.dlc_tables[stem]
        tiled, digest = _field_ends([d for _n, d in b207.fields[lt.cls]],
                                    body, offs, ks)
        assert (tiled, digest) == (lt.records, lt.field_ends_sha256), stem
    # Without the 2.07.01 policy (CDUMM before this list), the two changed
    # copies are refused and the other 69 still open under 2.07's pins.
    only_207 = [p for p in F.load_policies()
                if p.game not in ("2.07.01", "2.07.02")]
    monkeypatch.setattr(F, "load_policies", lambda: only_207)
    refused = {}
    for stem in pins:
        t, why = F.open_dlc_copy(stem, "dlc_01", *dlc[stem], *base[stem])
        if t is None:
            refused[stem] = why
    assert set(refused) == CHANGED_DLC
    assert all("aren't the game 2.07 (Steam build 27279318) bytes" in w
               for w in refused.values())


@needs_20701
def test_the_2_07_01_exe_reads_the_2_07_layout_fields():
    """Gate 5 of the policy, on the 2.07.01 exe: every listed class's
    non-zero-width layout fields, with TRUNCATED_FIELDS applied, are the
    exe's read order after _key and _staticInfoIndex."""
    import sys
    sys.path.insert(0, str(_REPO / "tools"))
    import extract_field_order_win as X
    orders, _stats = X.extract_orders(GAME / "bin64" / "CrimsonDesert.exe")
    lay = json.loads((_SCHEMAS / "2.07.json").read_text(encoding="utf-8"))
    b = next(x for x in BL.builds() if x.build == "2.07")
    bad = []
    for cls in {p.cls for p in _policy("2.07.01").tables.values()}:
        fields = lay["classes"][cls]
        names = [n for n, _d in b.fields[cls]]
        back = {v: k for k, v in F.TRUNCATED_FIELDS.get(cls, {}).items()}
        want = [back.get(names[i], fields[i][0]) for i in range(len(fields))
                if fields[i][1] != ["fixed", 0]]
        got = orders.get(cls, [])
        if got[:2] != ["_key", "_staticInfoIndex"] or got[2:] != want:
            bad.append(cls)
    assert bad == []
