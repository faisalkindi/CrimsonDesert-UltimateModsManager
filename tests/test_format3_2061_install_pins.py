"""Game 2.06.1 write policy against real 2.06.1 bytes (#458, PR #519 review,
minor g).

The policy tests check the 2.06.1 JSON against itself; these check it against
the game. Two of the four tables this PR unlocked
(formationinfo, uimaptextureinfo) have small real 2.06.1 fixtures
(tests/fixtures/vanilla_b27031466). Everything else needs a 2.06.1 install:
set CDUMM_GAME_DIR to one (read only) and the gated tests check every base
pin (size, sha256, records, count width, field ends, layout spec, open_table)
and every dlc_01 pin, and write into characterinfo (27 MB, too big for a
fixture).
"""
from __future__ import annotations

import hashlib
import os
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent
from cdumm.semantic import build_layouts as BL
from cdumm.semantic.parser import parse_pabgh_index
from cdumm.semantic.record_header import KeyOrdinalIndex

from .test_build_layouts_206 import _field_ends

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
PAVER_2061 = "0200060001000100000006000000646c635f30310c000000753fe979"
GAME = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")


def _is_2061_install(game: Path) -> bool:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex() == PAVER_2061
    except OSError:
        return False


needs_2061 = pytest.mark.skipif(
    not _is_2061_install(GAME),
    reason="set CDUMM_GAME_DIR to a game 2.06.1 install (read only)")


def _policy_2061() -> F.WritePolicy:
    return next(p for p in F.load_policies() if p.game == "2.06.1")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _apply(body: bytes, changes: list[dict]) -> bytes:
    buf = bytearray(body)
    for c in changes:
        old, new = bytes.fromhex(c["original"]), bytes.fromhex(c["patched"])
        assert bytes(buf[c["offset"]:c["offset"] + len(old)]) == old
        buf[c["offset"]:c["offset"] + len(new)] = new
    return bytes(buf)


def _one_write(stem: str, body: bytes, header: bytes,
               field: str | None = None) -> tuple[dict, bytes]:
    """Write one settable integer field of one record through
    intents_to_changes_206 and check that only that field's bytes moved."""
    pol = _policy_2061()
    t, why = F.open_table(stem, body, header, policy=pol)
    assert why is None, why
    fields = [(i, f) for i, f in enumerate(t.schema.fields)
              if f.type_descriptor in ("u8", "u16", "u32", "u64")
              and (field is None or f.name == field)]
    for e in t.frame.entries[:50]:
        for i, f in fields:
            loc = F._locate(t, body, e, i)
            if loc is None:
                continue
            off, n = loc
            old = int.from_bytes(body[off:off + n], "little")
            new = old - 1 if old else 1
            changes, refused = F.intents_to_changes_206(
                f"{stem}.pabgb", body, header,
                [Format3Intent(entry="", key=e.key, field=f.name, op="set",
                               new=new)], policy=pol)
            if refused or not changes:
                continue
            out = _apply(body, changes)
            assert len(out) == len(body)
            diff = [k for k in range(len(body)) if out[k] != body[k]]
            assert diff and min(diff) >= off and max(diff) < off + n
            assert int.from_bytes(out[off:off + n], "little") == new
            assert F.record_tiles(t, out, e.key)
            return changes[0], out
    raise AssertionError(f"{stem}: no settable integer field found")


# ── fixtures (always run) ──────────────────────────────────────────────


@pytest.mark.parametrize("stem", ["formationinfo", "uimaptextureinfo"])
def test_2061_fixture_tables_are_pinned_and_take_a_write(stem):
    body = zlib.decompress((FX / f"{stem}.pabgb.zlib").read_bytes())
    header = zlib.decompress((FX / f"{stem}.pabgh.zlib").read_bytes())
    pin = _policy_2061().tables[stem]
    assert (len(body), len(header)) == (pin.pabgb_size, pin.pabgh_size)
    assert (_sha(body), _sha(header)) == (pin.pabgb_sha256, pin.pabgh_sha256)
    change, _out = _one_write(stem, body, header)
    assert change["label"]


# ── a game 2.06.1 install (CDUMM_GAME_DIR) ───────────────────────────────


def _install_tables(game: Path) -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    want = set(_policy_2061().tables)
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


@needs_2061
def test_every_2061_pin_matches_the_install(install_tables):
    pol = _policy_2061()
    b206 = next(b for b in BL.builds() if b.build == pol.layouts)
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
            descs = [d for _n, d in b206.fields[pin.cls]]
            tiled, digest = _field_ends(descs, body, offs, ks)
            raw = pol_raw_pin(stem)
            if tiled != pin.records or digest != raw["field_ends_sha256"]:
                why.append("field ends")
            if offs.count_width != raw["count_width"]:
                why.append("count width")
        if F._layout_fields_sha(pol.layouts, pin.cls) != pin.layout_fields_sha256:
            why.append("layout spec")
        t, refusal = F.open_table(stem, body, header, policy=pol)
        if t is None:
            why.append(f"open_table: {refusal}")
        if why:
            bad[stem] = why
    assert bad == {}
    assert len(pol.tables) == 135


def pol_raw_pin(stem: str) -> dict:
    import json
    path = (Path(__file__).resolve().parents[1] / "schemas" / "layouts"
            / "writable" / "2.06.1.json")
    return json.loads(path.read_text(encoding="utf-8"))["tables"][stem]


@needs_2061
def test_every_2061_dlc_pin_matches_the_install(install_tables):
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    pol = _policy_2061()
    pamt = GAME / "dlc" / "dlc_01" / "0008" / "0.pamt"
    by_fn = {e.path.rsplit("/", 1)[-1].lower(): e for e in parse_pamt(
        str(pamt), paz_dir=str(pamt.parent), full_paths=True)}
    pins = pol.dlc_tables["dlc_01"]
    assert len(pins) == 71
    for stem, pin in pins.items():
        body = _extract_from_paz(by_fn[f"{stem}.dlc_01.staticinfobody"])
        header = _extract_from_paz(by_fn[f"{stem}.dlc_01.staticinfoheader"])
        assert (_sha(body), _sha(header)) == (pin.pabgb_sha256, pin.pabgh_sha256), stem
        t, why = F.open_dlc_copy(stem, "dlc_01", body, header,
                                 *install_tables[stem])
        assert why is None and len(t.frame.entries) == pin.records, (stem, why)


@needs_2061
def test_characterinfo_takes_a_write_on_the_2061_install(install_tables):
    body, header = install_tables["characterinfo"]
    change, _out = _one_write("characterinfo", body, header,
                              field="_IgnoreScale#2")
    assert change["label"].endswith("._IgnoreScale#2")
    # The full executable name reaches the same field; the cut name two
    # fields share is refused.
    pol = _policy_2061()
    key = change["record_key"]
    new = int(change["patched"], 16)
    by_full, refused = F.intents_to_changes_206(
        "characterinfo.pabgb", body, header,
        [Format3Intent(entry="", key=key, field="_isRandomAppearance_IgnoreScale",
                       op="set", new=new)], policy=pol)
    assert not refused and by_full == [change]
    none, refused = F.intents_to_changes_206(
        "characterinfo.pabgb", body, header,
        [Format3Intent(entry="", key=key, field="_IgnoreScale", op="set",
                       new=new)], policy=pol)
    assert none == [] and "ambiguous" in refused[0][1]
