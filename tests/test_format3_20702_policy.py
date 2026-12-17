"""Game 2.07.02 write policy (Steam build 27464221, ``meta/0.paver``
2.7.2.1).

2.07.02 is a content patch on the 2.07 layout:
``schemas/layouts/writable/2.07.02.json`` walks it (``"layouts": "2.07"``).
16 base tables have new bytes (records added, removed or changed), and so
have 25 dlc_01 copies. The exe names every class's fields in the 2.07.01
order, and the 2.07 layout tiles every record of 14 of the 16 changed base
tables and 23 of the 25 changed DLC copies, so those are pinned to their new
bytes. factionnode and inventory are left out: in the elements of
FactionNodeInfo._factionScheduleInfoList and
InventoryInfo._inventoryMoveDataList, 2.07.02 stores a u32 LocalStringInfo
key where 2.07.01 stored a whole LocalizableString (u8 category, u64 index,
CString; 13 bytes even when empty), and the 2.07 layout reads only 415
of factionnode's 1120 records and 3 of inventory's 21 whole. The other
119 base tables and 46 DLC copies keep their 2.07.01 bytes and pins.

The JSON is checked against itself and the 2.07.01 policy here, always.
Against the game it needs a 2.07.02 or 2.07.03 install: set CDUMM_GAME_DIR
to one (read only) and the gated tests check every base and dlc_01 pin,
the two refused tables and the exe's field order.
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
PAVER_20702 = "0200070002000100000006000000646c635f30310f00000067f19c01"
# 2.07.03 (Steam build 27471360) came out the same day with a new exe and
# meta, and the same 0008 and dlc_01/0008 archives byte for byte, so this
# policy covers it too and the gated tests run on either install.
PAVER_20703 = "0200070003000100000006000000646c635f30311000000048a5b8b0"
CHANGED_BASE = {
    "conditioninfo", "gimmickgroupinfo", "gimmickinfo", "globalgameevent",
    "globalgameeventgroup", "housingobjectgroupinfo", "housingobjectinfo",
    "itemgroupinfo", "iteminfo", "localstringinfo", "questinfo", "stageinfo",
    "storeinfo", "stringinfo"}
CHANGED_DLC = {
    "characterappearanceindexinfo", "charactergroupinfo", "characterinfo",
    "conditioninfo", "dropsetinfo", "gameeventhandler", "gimmickgroupinfo",
    "gimmickinfo", "globalgameevent", "housingobjectinfo", "itemgroupinfo",
    "iteminfo", "itemuseinfo", "knowledgegroupinfo", "knowledgeinfo",
    "levelinfo", "localstringinfo", "missioninfo", "npcinfo", "questinfo",
    "stageinfo", "storeinfo", "stringinfo"}
REFUSED = {"factionnode": "the 2.07 layout tiles 415 of 1120 records",
           "inventory": "the 2.07 layout tiles 3 of 21 records"}
GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")


def _is_20702_install(game: Path) -> bool:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex() in (
            PAVER_20702, PAVER_20703)
    except OSError:
        return False


needs_20702 = pytest.mark.skipif(
    not _is_20702_install(GAME),
    reason="set CDUMM_GAME_DIR to a game 2.07.02 or 2.07.03 install (read only)")


def _raw(name: str) -> dict:
    return json.loads((_WRITABLE / name).read_text(encoding="utf-8"))


def _policy(game: str) -> F.WritePolicy:
    return next(p for p in F.load_policies() if p.game == game)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _b207() -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == "2.07")


# ── the JSON ─────────────────────────────────────────────────────────────


def test_load_policies_puts_2_07_02_first_on_the_2_07_layout():
    policies = F.load_policies()
    assert [p.game for p in policies][:5] == ["2.07.02", "2.07.01", "2.07",
                                              "2.06.1", "2.06"]
    assert [p.layouts for p in policies][:3] == ["2.07", "2.07", "2.07"]
    assert [p.steam_build for p in policies][:3] == [27464221, 27311695,
                                                     27279318]


def test_2_07_02_policy_header():
    raw = _raw("2.07.02.json")
    assert raw["format"] == F.POLICY_FORMAT
    assert (raw["game"], raw["steam_build"], raw["layouts"]) == (
        "2.07.02", 27464221, "2.07")
    assert raw["paver"] == {"version": "2.7.2.1", "hex": PAVER_20702}
    assert "game 2.07.02 (meta/0.paver 2.7.2.1, Steam build 27464221)" \
        in raw["about"]
    assert "the 2.07.02 executable reads the 2.07 layout's" in raw["about"]
    assert "exact game 2.07.02 bytes" in raw["dlc_about"]
    assert "on which the 2.07 layout tiles" in raw["dlc_about"]


def test_base_pins_are_2_07_01_s_but_for_the_changed_and_refused_tables():
    """119 base tables are byte-identical in 2.07.01 and 2.07.02: their pins
    equal 2.07.01's but for ``why``, which names the 2.07.02 exe. 14 have
    new bytes and the same class, key width and layout spec. 2 are
    refused."""
    p20702, p20701 = _raw("2.07.02.json"), _raw("2.07.01.json")
    tables, old = p20702["tables"], p20701["tables"]
    assert len(tables) == 133 and len(old) == 135
    assert set(old) - set(tables) == set(REFUSED)
    changed = set()
    for stem, pin in tables.items():
        was = old[stem]
        assert "the 2.07.02 exe" in pin["why"], stem
        if {k: v for k, v in pin.items() if k != "why"} == {
                k: v for k, v in was.items() if k != "why"}:
            assert pin["why"] == was["why"].replace("the 2.07.01 exe",
                                                    "the 2.07.02 exe"), stem
            continue
        changed.add(stem)
        for k in ("class", "key_size", "count_width", "layout_fields_sha256",
                  "settable_fields"):
            assert pin[k] == was[k], (stem, k)
        assert pin["pabgb_sha256"] != was["pabgb_sha256"], stem
        assert f"tiles {pin['records']} of {pin['records']} records" \
            in pin["why"], stem
    assert changed == CHANGED_BASE
    assert {k: v for k, v in p20702["excluded"].items() if k in REFUSED} \
        == REFUSED
    assert {k: v.replace("game 2.07.02", "game 2.07.01")
            for k, v in p20702["excluded"].items() if k not in REFUSED} \
        == p20701["excluded"]


def test_base_pins_agree_with_the_2_07_layout():
    layout = json.loads((_SCHEMAS / "2.07.json").read_text(encoding="utf-8"))
    for stem, pin in _raw("2.07.02.json")["tables"].items():
        lt = layout["tables"][stem]
        assert pin["layout_fields_sha256"] == F._layout_fields_sha(
            "2.07", pin["class"]), stem
        keys = ("class", "key_size")
        if stem not in CHANGED_BASE:
            keys += ("records", "pabgb_sha256", "pabgh_sha256",
                     "field_ends_sha256")
        for k in keys:
            assert pin[k] == lt[k], (stem, k)


def test_dlc_pins_differ_from_2_07_01_only_for_the_changed_copies():
    d20702 = _raw("2.07.02.json")["dlc_tables"]
    d20701 = _raw("2.07.01.json")["dlc_tables"]["dlc_01"]
    assert set(d20702) == {"dlc_01"}
    pins = d20702["dlc_01"]
    assert len(pins) == 69 and set(d20701) - set(pins) == set(REFUSED)
    assert {s for s in pins if pins[s] != d20701[s]} == CHANGED_DLC
    base = _raw("2.07.02.json")["tables"]
    for stem in CHANGED_DLC:
        new, old = pins[stem], d20701[stem]
        for k in ("class", "key_size", "layout_fields_sha256"):
            assert new[k] == old[k] == base[stem][k], (stem, k)
        assert new["pabgb_sha256"] != old["pabgb_sha256"], stem


def test_unchanged_fixtures_open_under_the_newest_policy():
    """Committed 2.06 fixtures that are byte-identical in 2.07 and still
    pinned by 2.07.02 open under it, on the 2.07 layout."""
    same, _changed = _fixtures_by_207_pin()
    p20702 = _policy("2.07.02")
    still = [s for s in same if s in p20702.tables
             and s not in CHANGED_BASE]
    assert still
    for stem in still:
        body, header = _fixture_206(stem)
        t, why = F.open_table(stem, body, header, policy=p20702)
        assert why is None and t.schema.build == "2.07", (stem, why)


# ── a game 2.07.02 or 2.07.03 install (CDUMM_GAME_DIR) ───────────────────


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

    want = set(_policy("2.07.02").tables) | set(REFUSED)
    base = by_stem(game / "0008" / "0.pamt", "")
    dlc = by_stem(game / "dlc" / "dlc_01" / "0008" / "0.pamt", ".dlc_01")
    base_t = {s: (_extract_from_paz(base[s]["b"]), _extract_from_paz(base[s]["h"]))
              for s in want if len(base.get(s, {})) == 2}
    dlc_t = {s: (_extract_from_paz(dlc[s]["b"]), _extract_from_paz(dlc[s]["h"]))
             for s in set(_policy("2.07.02").dlc_tables["dlc_01"]) | set(REFUSED)
             if len(dlc.get(s, {})) == 2}
    return base_t, dlc_t


@pytest.fixture(scope="module")
def install():
    return _base_and_dlc(GAME)


@needs_20702
def test_every_2_07_02_pin_matches_the_install(install):
    base, _dlc = install
    pol = _policy("2.07.02")
    b207 = _b207()
    raw = _raw("2.07.02.json")["tables"]
    assert set(base) == set(pol.tables) | set(REFUSED)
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


@needs_20702
def test_the_two_reshaped_tables_dont_tile_and_are_refused(install):
    base, _dlc = install
    b207 = _b207()
    for stem, reason in REFUSED.items():
        body, header = base[stem]
        ks, offs = parse_pabgh_index(header, stem, body=body)
        lt = b207.tables[stem]
        tiled, _digest = _field_ends([d for _n, d in b207.fields[lt.cls]],
                                     body, offs, ks)
        assert f"tiles {tiled} of {len(offs)} records" in reason, stem
        assert tiled < len(offs), stem
        # Older policies pin the 2.07.01 bytes, so the refusal says the
        # bytes aren't any checked build's.
        t, why = F.open_table(stem, body, header)
        assert t is None and "these bytes aren't any of the checked game " \
            "builds" in why, (stem, why)


@needs_20702
def test_every_2_07_02_dlc_copy_opens_and_older_policies_refuse_the_changed(
        install, monkeypatch):
    base, dlc = install
    pins = _policy("2.07.02").dlc_tables["dlc_01"]
    assert set(dlc) == set(pins) | set(REFUSED) and len(pins) == 69
    for stem, pin in pins.items():
        body, header = dlc[stem]
        assert (_sha(body), _sha(header)) == (pin.pabgb_sha256,
                                              pin.pabgh_sha256), stem
        t, why = F.open_dlc_copy(stem, "dlc_01", body, header, *base[stem])
        assert why is None and t.schema.build == "2.07", (stem, why)
        assert len(t.frame.entries) == pin.records, stem
    # Without the 2.07.02 policy (CDUMM before this list), every copy of a
    # changed base table, and every changed copy, is refused.
    older = [p for p in F.load_policies() if p.game != "2.07.02"]
    monkeypatch.setattr(F, "load_policies", lambda: older)
    refused = set()
    for stem in pins:
        t, _why = F.open_dlc_copy(stem, "dlc_01", *dlc[stem], *base[stem])
        if t is None:
            refused.add(stem)
    assert refused == CHANGED_BASE | CHANGED_DLC


@needs_20702
def test_the_2_07_02_exe_reads_the_2_07_layout_fields():
    """Gate 5 of the policy, on the 2.07.02 or 2.07.03 exe: every listed
    class's non-zero-width layout fields, with TRUNCATED_FIELDS applied,
    are the exe's read order after _key and _staticInfoIndex."""
    import sys
    sys.path.insert(0, str(_REPO / "tools"))
    import extract_field_order_win as X
    orders, _stats = X.extract_orders(GAME / "bin64" / "CrimsonDesert.exe")
    lay = json.loads((_SCHEMAS / "2.07.json").read_text(encoding="utf-8"))
    b = _b207()
    bad = []
    for cls in {p.cls for p in _policy("2.07.02").tables.values()}:
        fields = lay["classes"][cls]
        names = [n for n, _d in b.fields[cls]]
        back = {v: k for k, v in F.TRUNCATED_FIELDS.get(cls, {}).items()}
        want = [back.get(names[i], fields[i][0]) for i in range(len(fields))
                if fields[i][1] != ["fixed", 0]]
        got = orders.get(cls, [])
        if got[:2] != ["_key", "_staticInfoIndex"] or got[2:] != want:
            bad.append(cls)
    assert bad == []
