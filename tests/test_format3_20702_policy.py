"""Game 2.07.02 write policy (Steam build 27464221, ``meta/0.paver``
2.7.2.1).

2.07.02 is a content patch on the 2.07 layout:
``schemas/layouts/writable/2.07.02.json`` walks it (``"layouts": "2.07"``).
16 base tables have new bytes (records added, removed or changed), and so
have 25 dlc_01 copies. The exe names every class's fields in the 2.07.01
order, and the 2.07 layout tiles every record of 14 of the 16 changed base
tables and 23 of the 25 changed DLC copies, so those are pinned to their new
bytes. The other two, factionnode and inventory, are reshaped: in the
elements of FactionNodeInfo._factionScheduleInfoList and
InventoryInfo._inventoryMoveDataList, 2.07.02 stores a u32 LocalStringInfo
key where 2.07.01 stored a whole LocalizableString (u8 category, u64 index,
CString; 13 bytes even when empty), and the 2.07 layout reads only 415
of factionnode's 1120 records and 3 of inventory's 21 whole. Their entries
(base and dlc_01) name the 2.07.02 layout (``"layouts": "2.07.02"``,
``schemas/layouts/2.07.02.json``), which tiles all of them. That layout
also reads dyeingcolorpalleteinfo, which the older policies leave out for
want of a layout, and the five tables only the dlc_01 folder has
(``dlc_only_tables``). The other 119 base tables and 46 DLC copies keep their 2.07.01 bytes and pins.
Game 2.07.03 ships the same table bytes (base and dlc_01).

The JSON is checked against itself and the 2.07.01 policy here, always.
Against the game it needs a 2.07.02 install: set CDUMM_GAME_DIR to one
(read only) and the gated tests check every base and dlc_01 pin, the two
reshaped tables and the exe's field order. The pin and table checks also
run on a 2.07.03 install. The synthetic tests of the
reshaped elements are in test_layouts_20702_reshaped.py.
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
#: Game 2.07.03 (2.7.3.1, Steam build 27471360) ships the same table
#: bytes, base and dlc_01, and the 2.07.02 policy is its write policy too.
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
#: The two tables 2.07.02 reshaped: (records, dlc_01 records, records the
#: 2.07 layout tiles, dlc_01 records it tiles), measured on 2.07.02.
RESHAPED = {"factionnode": (1120, 761, 415, 486),
            "inventory": (21, 9, 3, 0)}
#: The base table only this policy lists, and the tables only dlc_01 has
#: (their records), all on the 2.07.02 layout.
NEW_BASE = "dyeingcolorpalleteinfo"
DLC_ONLY = {"factionmanagement": 20, "managementbuffinfo": 159,
            "managementneedssynergyinfo": 30, "npcfriendlyinfo": 153,
            "npcnameinfo": 10}
ON_20702 = {*RESHAPED, NEW_BASE}
GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")


def _paver(game: Path) -> str | None:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex()
    except OSError:
        return None


needs_20702 = pytest.mark.skipif(
    _paver(GAME) != PAVER_20702,
    reason="set CDUMM_GAME_DIR to a game 2.07.02 install (read only)")
#: The table checks also run on a 2.07.03 install, whose tables the 2.07.02
#: policy pins as well.
needs_20702_tables = pytest.mark.skipif(
    _paver(GAME) not in (PAVER_20702, PAVER_20703),
    reason="set CDUMM_GAME_DIR to a game 2.07.02 or 2.07.03 install "
           "(read only)")


def _raw(name: str) -> dict:
    return json.loads((_WRITABLE / name).read_text(encoding="utf-8"))


def _policy(game: str) -> F.WritePolicy:
    return next(p for p in F.load_policies() if p.game == game)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _b207() -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == "2.07")


def _build(name: str) -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == name)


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
    assert ('An entry with its own "layouts" (factionnode, inventory, '
            'dyeingcolorpalleteinfo)') in raw["about"]
    assert "exact game 2.07.02 bytes" in raw["dlc_about"]
    assert "on which the 2.07 layout tiles" in raw["dlc_about"]


def test_base_pins_are_2_07_01_s_but_for_the_changed_and_reshaped_tables():
    """119 base tables are byte-identical in 2.07.01 and 2.07.02: their pins
    equal 2.07.01's but for ``why``, which names the 2.07.02 exe. 14 have
    new bytes and the same class, key width and layout spec. 2 are
    reshaped and walk the 2.07.02 layout. dyeingcolorpalleteinfo, left out
    there, is the 136th."""
    p20702, p20701 = _raw("2.07.02.json"), _raw("2.07.01.json")
    tables, old = p20702["tables"], p20701["tables"]
    assert len(tables) == 136 and len(old) == 135
    assert set(tables) == {*old, NEW_BASE}
    assert {s for s, t in tables.items() if "layouts" in t} == ON_20702
    assert "2.07.03 exe" in tables[NEW_BASE]["why"]
    changed = set()
    for stem, pin in tables.items():
        if stem == NEW_BASE:
            continue
        was = old[stem]
        assert "the 2.07.02 exe" in pin["why"], stem
        if stem in RESHAPED:
            assert pin["layouts"] == "2.07.02", stem
            for k in ("class", "key_size", "count_width", "settable_fields"):
                assert pin[k] == was[k], (stem, k)
            assert pin["layout_fields_sha256"] != was["layout_fields_sha256"]
            assert pin["records"] == RESHAPED[stem][0], stem
            assert pin["why"].startswith(
                f"on these bytes the 2.07.02 {pin['class']} layout tiles "
                f"{pin['records']} of {pin['records']} records"), stem
            continue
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
    assert {k: v.replace("game 2.07.02", "game 2.07.01")
            for k, v in p20702["excluded"].items()} == {
                k: v for k, v in p20701["excluded"].items()
                if NEW_BASE not in k}


def test_base_pins_agree_with_their_layouts():
    layouts = {b: json.loads((_SCHEMAS / f"{b}.json").read_text(
        encoding="utf-8")) for b in ("2.07", "2.07.02")}
    raw = _raw("2.07.02.json")
    assert set(raw["dlc_only_tables"]) == {"dlc_01"}
    only = raw["dlc_only_tables"]["dlc_01"]
    assert {s: p["records"] for s, p in only.items()} == DLC_ONLY
    assert not set(only) & {*raw["tables"], *raw["dlc_tables"]["dlc_01"]}
    for stem, pin in {**raw["tables"], **only}.items():
        build = pin.get("layouts", "2.07")
        assert build == ("2.07.02" if stem in {*ON_20702, *only}
                         else "2.07"), stem
        lt = layouts[build]["dlc_only_tables" if stem in only
                            else "tables"][stem]
        assert lt.get("dlc") == ("dlc_01" if stem in only else None), stem
        assert pin["layout_fields_sha256"] == F._layout_fields_sha(
            build, pin["class"]), stem
        keys = ("class", "key_size")
        if stem not in CHANGED_BASE:
            keys += ("records", "pabgb_sha256", "pabgh_sha256",
                     "field_ends_sha256")
        for k in keys:
            assert pin[k] == lt[k], (stem, k)


def test_the_dlc_only_tables_are_listed_and_named_by_either_file():
    pol = _policy("2.07.02")
    assert {s for s, t in pol.tables.items() if t.dlc} == set(DLC_ONLY)
    for stem in DLC_ONLY:
        assert F.listed(stem) and F.dlc_only(stem) == "dlc_01"
        for name in (f"{stem}.pabgb", f"{stem}.staticinfobody",
                     (f"gamedata/binarystaticinfo__/bin/{stem}.dlc_01"
                      f".staticinfobody"), f"{stem}.dlc_01.pabgb"):
            assert F.dlc_only_target(name) == f"{stem}.pabgb", name
        assert F.dlc_only_target(f"{stem}.dlc_02.pabgb") is None
    for name in ("iteminfo.pabgb", "iteminfo.dlc_01.staticinfobody",
                 f"{NEW_BASE}.pabgb", "item.paloc"):
        assert F.dlc_only_target(name) is None, name


def test_dlc_pins_differ_from_2_07_01_only_for_the_changed_copies():
    d20702 = _raw("2.07.02.json")["dlc_tables"]
    d20701 = _raw("2.07.01.json")["dlc_tables"]["dlc_01"]
    assert set(d20702) == {"dlc_01"}
    pins = d20702["dlc_01"]
    assert len(pins) == 71 and set(pins) == set(d20701)
    assert {s for s in pins if pins[s] != d20701[s]} \
        == CHANGED_DLC | set(RESHAPED)
    base = _raw("2.07.02.json")["tables"]
    for stem in CHANGED_DLC:
        new, old = pins[stem], d20701[stem]
        for k in ("class", "key_size", "layout_fields_sha256"):
            assert new[k] == old[k] == base[stem][k], (stem, k)
        assert new["pabgb_sha256"] != old["pabgb_sha256"], stem
        assert "layouts" not in new, stem
    layout = json.loads((_SCHEMAS / "2.07.02.json").read_text(
        encoding="utf-8"))
    for stem, (_n, dlc_records, _t, _dt) in RESHAPED.items():
        new = pins[stem]
        assert new["layouts"] == base[stem]["layouts"] == "2.07.02", stem
        for k in ("class", "key_size", "layout_fields_sha256"):
            assert new[k] == base[stem][k], (stem, k)
        assert new["records"] == dlc_records, stem
        lt = layout["dlc_tables"][stem]
        for k in ("records", "pabgb_sha256", "pabgh_sha256"):
            assert new[k] == lt[k], (stem, k)


def test_unchanged_fixtures_open_under_the_newest_policy():
    """Committed 2.06 fixtures that are byte-identical in 2.07 and still
    pinned by 2.07.02 open under it, on the 2.07 layout."""
    same, _changed = _fixtures_by_207_pin()
    p20702 = _policy("2.07.02")
    still = [s for s in same if s in p20702.tables
             and s not in CHANGED_BASE and s not in RESHAPED]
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

    pol = _policy("2.07.02")
    want = {s for s, t in pol.tables.items() if t.dlc is None}
    base = by_stem(game / "0008" / "0.pamt", "")
    dlc = by_stem(game / "dlc" / "dlc_01" / "0008" / "0.pamt", ".dlc_01")
    base_t = {s: (_extract_from_paz(base[s]["b"]), _extract_from_paz(base[s]["h"]))
              for s in want if len(base.get(s, {})) == 2}
    dlc_t = {s: (_extract_from_paz(dlc[s]["b"]), _extract_from_paz(dlc[s]["h"]))
             for s in {*pol.dlc_tables["dlc_01"], *DLC_ONLY}
             if len(dlc.get(s, {})) == 2}
    return base_t, dlc_t


@pytest.fixture(scope="module")
def install():
    return _base_and_dlc(GAME)


@needs_20702_tables
def test_every_2_07_02_pin_matches_the_install(install):
    base, dlc = install
    pol = _policy("2.07.02")
    raw = _raw("2.07.02.json")
    raw = {**raw["tables"], **raw["dlc_only_tables"]["dlc_01"]}
    assert len(base) == 136
    base = {**base, **{s: dlc[s] for s in DLC_ONLY}}
    assert set(base) == set(pol.tables) and len(base) == 141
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
            descs = [d for _n, d in _build(pol.layouts_for(pin)).fields[pin.cls]]
            tiled, digest = _field_ends(descs, body, offs, ks)
            if tiled != pin.records or digest != raw[stem]["field_ends_sha256"]:
                why.append("field ends")
            if offs.count_width != raw[stem]["count_width"]:
                why.append("count width")
        t, refusal = F.open_table(stem, body, header, policy=pol)
        if t is None or t.schema.build != pol.layouts_for(pin):
            why.append(f"open_table: {refusal}")
        if why:
            bad[stem] = why
    assert bad == {}


@needs_20702_tables
def test_the_two_reshaped_tables_tile_only_on_the_2_07_02_layout(
        install, monkeypatch):
    base, dlc = install
    b207, b20702 = _b207(), _build("2.07.02")
    for stem, (n, dn, t207, dt207) in RESHAPED.items():
        for (body, header), records, old in ((base[stem], n, t207),
                                             (dlc[stem], dn, dt207)):
            ks, offs = parse_pabgh_index(header, stem, body=body)
            assert len(offs) == records, stem
            cls = b207.tables[stem].cls
            tiled, _d = _field_ends([d for _n, d in b207.fields[cls]],
                                    body, offs, ks)
            assert tiled == old < records, stem
            tiled, _d = _field_ends([d for _n, d in b20702.fields[cls]],
                                    body, offs, ks)
            assert tiled == records, stem
        # The grid picks the 2.07.02 layout for these bytes, pinned.
        s = BL.schema_for_bytes(stem, *base[stem])
        assert s is not None and s.build == "2.07.02", stem
        t, why = F.open_table(stem, *base[stem])
        assert why is None and t.schema.build == "2.07.02", (stem, why)
    # Without the 2.07.02 policy (CDUMM before it), older policies pin the
    # 2.07.01 bytes, so the refusal says the bytes aren't any checked
    # build's.
    older = [p for p in F.load_policies() if p.game != "2.07.02"]
    monkeypatch.setattr(F, "load_policies", lambda: older)
    for stem in RESHAPED:
        t, why = F.open_table(stem, *base[stem])
        assert t is None and "these bytes aren't any of the checked game " \
            "builds" in why, (stem, why)


@needs_20702_tables
def test_every_2_07_02_dlc_copy_opens_and_older_policies_refuse_the_changed(
        install, monkeypatch):
    base, dlc = install
    pol = _policy("2.07.02")
    pins = pol.dlc_tables["dlc_01"]
    assert set(dlc) == {*pins, *DLC_ONLY} and len(pins) == 71
    for stem, pin in pins.items():
        body, header = dlc[stem]
        assert (_sha(body), _sha(header)) == (pin.pabgb_sha256,
                                              pin.pabgh_sha256), stem
        t, why = F.open_dlc_copy(stem, "dlc_01", body, header, *base[stem])
        assert why is None and t.schema.build == pol.layouts_for(pin) == (
            "2.07.02" if stem in RESHAPED else "2.07"), (stem, why)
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
    assert refused == CHANGED_BASE | CHANGED_DLC | set(RESHAPED)


@needs_20702
def test_the_2_07_02_exe_reads_the_2_07_layout_fields():
    """Gate 5 of the policy, on the 2.07.02 or 2.07.03 exe: every listed
    class's non-zero-width layout fields, with TRUNCATED_FIELDS applied,
    are the exe's read order after _key and _staticInfoIndex.
    ManagementBuffInfo's own ``_name`` is the schema's ``_name#2`` (the
    record's name comes first)."""
    import sys
    sys.path.insert(0, str(_REPO / "tools"))
    import extract_field_order_win as X
    orders, _stats = X.extract_orders(GAME / "bin64" / "CrimsonDesert.exe")
    pol = _policy("2.07.02")
    lays = {n: json.loads((_SCHEMAS / f"{n}.json").read_text(
        encoding="utf-8")) for n in ("2.07", "2.07.02")}
    bad = []
    for cls, build in {(p.cls, pol.layouts_for(p))
                       for p in pol.tables.values()}:
        fields = lays[build]["classes"][cls]
        names = [n for n, _d in _build(build).fields[cls]]
        back = {v: k for k, v in F.TRUNCATED_FIELDS.get(cls, {}).items()}
        want = [back.get(names[i], fields[i][0]) for i in range(len(fields))
                if fields[i][1] != ["fixed", 0]]
        got = orders.get(cls, [])
        if got[:2] != ["_key", "_staticInfoIndex"] or got[2:] != want:
            bad.append(cls)
    assert bad == []
