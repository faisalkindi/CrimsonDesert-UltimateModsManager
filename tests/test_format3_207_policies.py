"""Game 2.07 layout and write policy (Steam build 27279318, ``meta/0.paver``
2.7.0.1).

``schemas/layouts/2.07.json`` is the 2.06 layout with the 2.07 changes it
lists in ``changes_from_2.06``; ``schemas/layouts/writable/2.07.json`` pins
the 135 tables CDUMM writes on 2.07 to that layout (``"layouts": "2.07"``).
79 of the 135 base tables are byte-identical to 2.06.1, so two shipped
builds pin the same bytes: the Game Data grid gets the newer layout, and a
writer gets the layout of the policy whose pins matched
(``schema_for_bytes(..., build)``).

The JSON is checked against itself and against the shipped layouts here,
always. Against the game it needs a 2.07 install: set CDUMM_GAME_DIR to one
(read only) and the gated tests check every base and dlc_01 pin, the exe's
field order, a value oracle (Apple's stack size) and a write.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent
from cdumm.semantic import build_layouts as BL
from cdumm.semantic.parser import parse_pabgh_index, parse_records_display
from cdumm.semantic.record_header import KeyOrdinalIndex
from tests.fixture_loaders import load_vanilla_b26949954

from .test_build_layouts_206 import _field_ends

_REPO = Path(__file__).resolve().parents[1]
_SCHEMAS = _REPO / "schemas" / "layouts"
_WRITABLE = _SCHEMAS / "writable"
_FX_206 = _REPO / "tests" / "fixtures" / "vanilla_b26949954"
PAVER_207 = "0200070000000100000006000000646c635f30310d00000092a975a0"
GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")


def _is_207_install(game: Path) -> bool:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex() == PAVER_207
    except OSError:
        return False


needs_207 = pytest.mark.skipif(
    not _is_207_install(GAME),
    reason="set CDUMM_GAME_DIR to a game 2.07 install (read only)")


def _raw(name: str) -> dict:
    return json.loads((_WRITABLE / name).read_text(encoding="utf-8"))


def _layout(build: str) -> dict:
    return json.loads((_SCHEMAS / f"{build}.json").read_text(encoding="utf-8"))


def _policy(game: str) -> F.WritePolicy:
    return next(p for p in F.load_policies() if p.game == game)


def _build(build: str) -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == build)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _fixture_206(stem: str) -> tuple[bytes, bytes]:
    return (load_vanilla_b26949954(f"{stem}.pabgb"),
            load_vanilla_b26949954(f"{stem}.pabgh"))


def _fixtures_by_207_pin() -> tuple[list[str], list[str]]:
    """The committed 2.06 fixtures the 2.07 policy pins (byte-identical in
    2.07), and the listed ones it doesn't (2.07 changed them)."""
    pins = _policy("2.07").tables
    same, changed = [], []
    for p in sorted(_FX_206.glob("*.pabgb.zlib")):
        stem = p.name.split(".")[0]
        if stem not in pins:
            continue
        body, header = _fixture_206(stem)
        pin = pins[stem]
        (same if (_sha(body), _sha(header)) == (pin.pabgb_sha256,
                                                pin.pabgh_sha256)
         else changed).append(stem)
    return same, changed


# ── the JSON ─────────────────────────────────────────────────────────────


def test_the_2_07_layout_ships_and_is_read_the_2_06_way():
    b = _build("2.07")
    assert BL.framing_of("2.07") == BL.framing_of("2.06")
    # 2.07.02 comes first: it carries only the two classes 2.07.02
    # reshaped (test_format3_20702_policy.py).
    assert [x.build for x in BL.builds()][:3] == ["2.07.02", "2.07", "2.06"]
    assert len(b.tables) == 135 and len(b.dlc_tables) == 71
    data = _layout("2.07")
    assert data["paver"] == {"version": "2.7.0.1", "hex": PAVER_207}
    assert len(data["changes_from_2.06"]) == 26


def test_load_policies_puts_2_07_first():
    # 2.07.02 and 2.07.01 (the same 2.07 layout) come before it:
    # test_format3_20702_policy.py and test_format3_20701_policy.py.
    policies = [p for p in F.load_policies()
                if p.game not in ("2.07.01", "2.07.02")]
    assert [p.game for p in policies][:3] == ["2.07", "2.06.1", "2.06"]
    assert [p.layouts for p in policies][:3] == ["2.07", "2.06", "2.06"]
    assert [p.steam_build for p in policies][:3] == [27279318, 27031466,
                                                     26949954]


def test_2_07_policy_counts_and_pins_agree_with_the_2_07_layout():
    raw = _raw("2.07.json")
    layout = _layout("2.07")
    assert raw["format"] == F.POLICY_FORMAT
    assert (raw["game"], raw["steam_build"], raw["layouts"]) == (
        "2.07", 27279318, "2.07")
    assert raw["paver"] == {"version": "2.7.0.1", "hex": PAVER_207}
    assert len(raw["tables"]) == 135
    assert sum(t["records"] for t in raw["tables"].values()) == 311215
    assert sum(t["settable_fields"] for t in raw["tables"].values()) == 1392
    assert raw["excluded"] == {
        "detectdetailinfo": "the table isn't in game 2.07",
        "dyeingcolorpalleteinfo": "it is new in game 2.07 and CDUMM has no layout for it yet",
        "frameeventattrgroupinfo": "the table isn't in game 2.07"}
    for stem, pin in raw["tables"].items():
        lt = layout["tables"][stem]
        spec = layout["classes"][pin["class"]]
        assert pin["layout_fields_sha256"] == hashlib.sha256(
            json.dumps(spec, separators=(",", ":")).encode()).hexdigest(), stem
        assert pin["layout_fields_sha256"] == F._layout_fields_sha(
            "2.07", pin["class"]), stem
        for k in ("class", "key_size", "records", "pabgb_sha256",
                  "pabgh_sha256", "field_ends_sha256"):
            assert pin[k] == lt[k], (stem, k)


def test_tables_identical_in_2_06_1_keep_every_2_06_1_pin():
    """79 tables are byte-identical in 2.06.1 and 2.07; their 2.07 pins equal
    the 2.06.1 ones field for field (the 2.07 layout reads them with the
    same class specs), only the ``why`` text names 2.07."""
    p207, p2061 = _raw("2.07.json")["tables"], _raw("2.06.1.json")["tables"]
    same = [s for s, p in p207.items()
            if (p["pabgb_sha256"], p["pabgh_sha256"]) == (
                p2061[s]["pabgb_sha256"], p2061[s]["pabgh_sha256"])]
    assert len(same) == 79
    for s in same:
        assert {k: v for k, v in p207[s].items() if k != "why"} == {
            k: v for k, v in p2061[s].items() if k != "why"}, s


def test_2_07_dlc_pins_match_the_layout_and_their_base_pins():
    raw = _raw("2.07.json")
    layout = _layout("2.07")
    assert set(raw["dlc_tables"]) == {"dlc_01"}
    pins = raw["dlc_tables"]["dlc_01"]
    assert len(pins) == 71
    for stem, pin in pins.items():
        base, lt = raw["tables"][stem], layout["dlc_tables"][stem]
        assert (pin["class"], pin["key_size"], pin["layout_fields_sha256"]) == (
            base["class"], base["key_size"], base["layout_fields_sha256"]), stem
        assert (pin["records"], pin["pabgb_sha256"], pin["pabgh_sha256"]) == (
            lt["records"], lt["pabgb_sha256"], lt["pabgh_sha256"]), stem
    assert "game 2.07 bytes" in raw["dlc_about"]
    assert "2.06.1" not in raw["dlc_about"]


# ── which layout, for the grid and for a writer ──────────────────────────


def test_bytes_two_builds_pin_get_the_2_07_layout_but_a_206_writer_the_206_one():
    same, _changed = _fixtures_by_207_pin()
    assert same, "no committed 2.06 fixture is byte-identical in 2.07"
    p206 = _policy("2.06")
    for stem in same:
        body, header = _fixture_206(stem)
        assert BL.schema_for_bytes(stem, body, header) is _build(
            "2.07").schema(stem, pinned=True), stem
        assert BL.schema_for_bytes(stem, body, header, "2.06") is _build(
            "2.06").schema(stem, pinned=True), stem
        t, why = F.open_table(stem, body, header)
        assert why is None and t.schema.build == "2.07", (stem, why)
        if stem in p206.tables:
            t, why = F.open_table(stem, body, header, policy=p206)
            assert why is None and t.schema.build == "2.06", (stem, why)


def test_bytes_only_2_06_pins_get_the_2_06_layout_without_a_walk(monkeypatch):
    """Pins first: 2.06 bytes of a table 2.07 changed never reach the 2.07
    layout by tiling while the 2.06 layout pins them."""
    _same, changed = _fixtures_by_207_pin()
    assert changed, "every committed 2.06 fixture is identical in 2.07"

    def no_walk(*_a, **_k):
        raise AssertionError("tiled pinned bytes")
    monkeypatch.setattr(BL, "tiles", no_walk)
    for stem in changed:
        body, header = _fixture_206(stem)
        assert BL.schema_for_bytes(stem, body, header) is _build(
            "2.06").schema(stem, pinned=True), stem


def test_a_write_on_bytes_2_07_pins_goes_through_the_2_07_policy():
    same, _changed = _fixtures_by_207_pin()
    stem = "wantedinfo" if "wantedinfo" in same else same[0]
    body, header = _fixture_206(stem)
    t, why = F.open_table(stem, body, header)
    assert why is None
    e = t.frame.entries[0]
    idx = next(i for i, f in enumerate(t.schema.fields)
               if f.type_descriptor == "u8" and f.name != "_isBlocked")
    off, _n = F._locate(t, body, e, idx)
    old = body[off]
    changes, refused = F.intents_to_changes_206(
        f"{stem}.pabgb", body, header,
        [Format3Intent(entry="", key=e.key, field=t.schema.fields[idx].name,
                       op="set", new=old ^ 1)])
    assert not refused and len(changes) == 1
    c = changes[0]
    assert (c["offset"], c["original"], c["patched"]) == (
        off, f"{old:02x}", f"{old ^ 1:02x}")


# ── a game 2.07 install (CDUMM_GAME_DIR) ─────────────────────────────────


def _install_tables(game: Path) -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    want = set(_policy("2.07").tables)
    found: dict[str, dict[str, object]] = {}
    dirs = ["0008"] + sorted(p.name for p in game.iterdir()
                             if p.is_dir() and p.name.isdigit() and p.name != "0008")
    for d in dirs:
        pamt = game / d / "0.pamt"
        if not pamt.is_file():
            continue
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent), full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, kind in ((".staticinfobody", "b"), (".staticinfoheader", "h")):
                if fn.endswith(ext) and fn[:-len(ext)] in want:
                    found.setdefault(fn[:-len(ext)], {}).setdefault(kind, e)
        if all(len(found.get(s, {})) == 2 for s in want):
            break
    return {s: (_extract_from_paz(v["b"]), _extract_from_paz(v["h"]))
            for s, v in found.items() if len(v) == 2}


@pytest.fixture(scope="module")
def install_tables():
    return _install_tables(GAME)


@needs_207
def test_every_2_07_pin_matches_the_install(install_tables):
    pol = _policy("2.07")
    b207 = _build("2.07")
    raw = _raw("2.07.json")["tables"]
    assert set(install_tables) == set(pol.tables)
    bad = {}
    for stem, pin in sorted(pol.tables.items()):
        body, header = install_tables[stem]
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
        t, refusal = F.open_table(stem, body, header)
        if t is None or t.schema.build != "2.07":
            why.append(f"open_table: {refusal}")
        if why:
            bad[stem] = why
    assert bad == {}


@needs_207
def test_every_2_07_dlc_pin_matches_the_install(install_tables):
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    pins = _policy("2.07").dlc_tables["dlc_01"]
    pamt = GAME / "dlc" / "dlc_01" / "0008" / "0.pamt"
    by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in parse_pamt(
        str(pamt), paz_dir=str(pamt.parent), full_paths=True)}
    assert len(pins) == 71
    for stem, pin in pins.items():
        body = _extract_from_paz(by_fn[f"{stem}.dlc_01.staticinfobody"])
        header = _extract_from_paz(by_fn[f"{stem}.dlc_01.staticinfoheader"])
        assert (_sha(body), _sha(header)) == (pin.pabgb_sha256,
                                              pin.pabgh_sha256), stem
        t, why = F.open_dlc_copy(stem, "dlc_01", body, header,
                                 *install_tables[stem])
        assert why is None and t.schema.build == "2.07", (stem, why)
        assert len(t.frame.entries) == pin.records, stem


@needs_207
def test_the_2_07_exe_reads_the_2_07_layout_fields():
    """Gate 5 of the policy, on the install's exe: every listed class's
    non-zero-width layout fields, with TRUNCATED_FIELDS applied, are the
    exe's read order after _key and _staticInfoIndex."""
    import sys
    sys.path.insert(0, str(_REPO / "tools"))
    import extract_field_order_win as X
    orders, _stats = X.extract_orders(GAME / "bin64" / "CrimsonDesert.exe")
    lay = _layout("2.07")
    b = _build("2.07")
    bad = []
    for cls in {p.cls for p in _policy("2.07").tables.values()}:
        fields = lay["classes"][cls]
        names = [n for n, _d in b.fields[cls]]
        back = {v: k for k, v in F.TRUNCATED_FIELDS.get(cls, {}).items()}
        want = [back.get(names[i], fields[i][0]) for i in range(len(fields))
                if fields[i][1] != ["fixed", 0]]
        got = orders.get(cls, [])
        if got[:2] != ["_key", "_staticInfoIndex"] or got[2:] != want:
            bad.append(cls)
    assert bad == []


@needs_207
def test_apple_reads_and_takes_a_write_on_the_2_07_install(install_tables):
    body, header = install_tables["iteminfo"]
    apple = parse_records_display("iteminfo", body, header)[750006]
    assert (apple["_name"], apple["_maxStackCount"], apple["_discardable"],
            apple["_discardSingleCount"]) == ("Apple", 100, 1, 0)
    changes, refused = F.intents_to_changes_206(
        "iteminfo.pabgb", body, header,
        [Format3Intent(entry="Apple", key=750006, field="_maxStackCount",
                       op="set", new=999)])
    assert not refused and len(changes) == 1
    c = changes[0]
    out = bytearray(body)
    out[c["offset"]:c["offset"] + 8] = bytes.fromhex(c["patched"])
    diff = [k for k in range(len(body)) if out[k] != body[k]]
    assert diff and min(diff) >= c["offset"] and max(diff) < c["offset"] + 8
    assert parse_records_display("iteminfo", bytes(out), header)[750006][
        "_maxStackCount"] == 999
