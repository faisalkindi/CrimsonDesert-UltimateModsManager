"""The game 2.06+ record codec on every table of a game 2.07.0x install.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
Every base table of the 2.07 layout (``schemas/layouts/2.07.json``) and
every dlc_01 copy it lists is pulled out of the install, every record is
decoded and encoded again from its tree (``fresh``: every node rebuilt
from its values, no bytes copied) and must give its exact bytes back,
and ``encode_table`` of the untouched table must give the .pabgb and
.pabgh back exactly.

Game 2.07.02 reshaped factionnode and inventory (a u32 key where 2.07
had a LocalizableString, see test_format3_20702_policy.py), so the 2.07
layout doesn't read them there: the codec must refuse those, by name,
and nothing else.

Then a growth check on storeinfo: store 2004 gets a copy of one of its
own stock rows through the path API; after ``encode_table`` every other
record must be byte for byte what it was, each record after it shifted
by exactly the row's size, and the store must read back with the row.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.semantic import build_layouts as BL

#: Tables 2.07.02 reshaped, which the 2.07 layout no longer reads.
RESHAPED_IN_20702 = {"factionnode", "inventory"}


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        # u16 major, u16 minor: 2.07.0x
        if paver[:4] == b"\x02\x00\x07\x00":
            return root
        return None
    return None


GAME = _game_root()

needs_207 = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _b207() -> BL.BuildLayouts:
    return next(b for b in BL.builds() if b.build == "2.07")


def _by_stem(pamt: Path, suffix: str) -> dict[str, dict[str, object]]:
    from cdumm.archive.paz_parse import parse_pamt
    by: dict[str, dict[str, object]] = {}
    for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                        full_paths=True):
        fn = e.path.rsplit("/", 1)[-1].lower()
        for ext, k in ((".staticinfobody", "b"), (".staticinfoheader", "h")):
            if fn.endswith(suffix + ext):
                by.setdefault(fn[:-len(suffix + ext)], {})[k] = e
    return by


@pytest.fixture(scope="module")
def install() -> dict[tuple[str, str], tuple[bytes, bytes] | str]:
    """``(where, stem) -> (body, header)``, or why it couldn't be read,
    for every table the 2.07 layout lists (``where``: base or dlc_01)."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    b = _b207()
    out: dict[tuple[str, str], tuple[bytes, bytes] | str] = {}
    for where, pins, pamt, suffix in (
            ("base", b.tables, GAME / "0008" / "0.pamt", ""),
            ("dlc_01", b.dlc_tables,
             GAME / "dlc" / "dlc_01" / "0008" / "0.pamt", ".dlc_01")):
        # An install without the DLC has no dlc_01 PAMT: its copies are
        # "not in the install", not a setup error for every test.
        found = _by_stem(pamt, suffix) if pamt.is_file() else {}
        for stem in pins:
            got = found.get(stem, {})
            if len(got) != 2:
                out[(where, stem)] = "not in the install"
                continue
            try:
                pair = (_extract_from_paz(got["b"]),
                        _extract_from_paz(got["h"]))
            except Exception as exc:                       # noqa: BLE001
                out[(where, stem)] = f"can't be extracted: {exc}"
                continue
            # A damaged entry can decompress short without an error.
            short = [f"{k} {len(d)} of {got[k].orig_size} bytes"
                     for k, d in zip("bh", pair) if len(d) != got[k].orig_size]
            out[(where, stem)] = (f"extracted short: {', '.join(short)}"
                                  if short else pair)
    return out


def _fields(where: str, stem: str):
    return C.layout_fields(stem, "2.07",
                           dlc=None if where == "base" else where)


@needs_207
def test_every_table_round_trips(install):
    report, failures, refused = [], [], {}
    totals = [0, 0, 0]
    for (where, stem), got in sorted(install.items()):
        if isinstance(got, str):
            continue
        body, header = got
        fields, ks = _fields(where, stem)
        try:
            t = C.decode_table(body, header, fields, ks, table=stem)
        except C.TableRefused as exc:
            refused[(where, stem)] = str(exc)
            report.append(f"{where:6} {stem:40} REFUSED {exc.reason}")
            continue
        bad = 0
        for r in t:
            so, ss = r.span
            if r.tree.encode(fresh=True) != body[so + ks + 4:so + ss]:
                bad += 1
        same = C.encode_table(t) == (body, header)
        if bad or not same:
            failures.append(f"{where} {stem}: {bad} records differ, "
                            f"table {'same' if same else 'DIFFERS'}")
        totals[0] += 1
        totals[1] += len(t)
        totals[2] += len(body)
        report.append(f"{where:6} {stem:40} {len(t):7} records "
                      f"{len(body):10} bytes  "
                      f"{'ok' if not bad and same else 'FAIL'}")
    report.append(f"round-tripped {totals[0]} tables, {totals[1]} records, "
                  f"{totals[2]} body bytes; refused {len(refused)}")
    print("\n".join(report))
    assert failures == []
    assert totals[0] > 0
    # Refusals: only the two tables 2.07.02 reshaped, and only on bytes
    # the 2.07 layout wasn't pinned on.
    b = _b207()
    for (where, stem), why in refused.items():
        pins = b.tables if where == "base" else b.dlc_tables
        assert stem in RESHAPED_IN_20702, why
        assert BL._sha256(install[(where, stem)][0]) \
            != pins[stem].pabgb_sha256, why


@needs_207
def test_every_layout_table_could_be_read_from_the_install(install):
    missing = sorted(f"{stem}{'' if w == 'base' else '.' + w}: {got}"
                     for (w, stem), got in install.items()
                     if isinstance(got, str))
    if missing:
        pytest.skip(f"{len(missing)} tables couldn't be read from this "
                    f"install, so they weren't round-tripped: "
                    + "; ".join(missing))


@needs_207
@pytest.mark.parametrize("where", ["base", "dlc_01"])
def test_a_stock_row_appended_to_store_2004(install, where):
    got = install.get((where, "storeinfo"))
    if not isinstance(got, tuple):
        pytest.skip(f"storeinfo ({where}): {got}")
    body, header = got
    fields, ks = _fields(where, "storeinfo")
    t = C.decode_table(body, header, fields, ks, table="storeinfo")
    if 2004 not in {r.key for r in t}:
        pytest.skip(f"no store 2004 in storeinfo ({where})")
    rec = t.record(2004)
    n0 = len(C.get(rec.tree, "_stockDataList"))
    assert n0 > 0
    row = C.get(rec.tree, "_stockDataList[0]").raw
    C.list_append(rec.tree, "_stockDataList",
                  C.get(rec.tree, "_stockDataList[0]"))
    nb, nh = C.encode_table(t)
    assert len(nb) == len(body) + len(row) and len(nh) == len(header)

    t2 = C.decode_table(nb, nh, fields, ks, table="storeinfo")
    old = {e.key: e for e in t.frame.entries}
    new = {e.key: e for e in t2.frame.entries}
    assert list(old) == list(new)
    store = t2.record(2004)
    assert len(C.get(store.tree, "_stockDataList")) == n0 + 1
    assert C.get(store.tree, "_stockDataList[-1]").raw == row
    assert new[2004].size == old[2004].size + len(row)
    after = False
    for e in t.frame.entries:
        n = new[e.key]
        assert n.name == e.name
        if e.key == 2004:
            after = True
            continue
        assert n.size == e.size, e.key
        assert n.offset == e.offset + (len(row) if after else 0), e.key
        assert nb[n.offset:n.offset + n.size] \
            == body[e.offset:e.offset + e.size], e.key
    assert [r.ordinal for r in t2] == [r.ordinal for r in t]


@needs_207
@pytest.mark.parametrize("stem, field, kind", [
    ("skill", "_needUpgradeItemInfo", "blind"),
    ("dropsetinfo", "_dropTagNameHash", "float"),
])
def test_table_set_value_refuses_what_format3_206_refuses(install, stem,
                                                          field, kind):
    # Two whole-number writes format3_206 refuses on the game's tables
    # (a field only ever 0/-1, a hash field that mostly reads as floats);
    # Table.set_value must refuse them too, and leave the record alone.
    got = install.get(("base", stem))
    if not isinstance(got, tuple):
        pytest.skip(f"{stem}: {got}")
    fields, ks = _fields("base", stem)
    t = C.decode_table(*got, fields, ks, table=stem)
    key = t.records[0].key
    assert t.number_kind(key, field) == kind
    with pytest.raises(C.CodecError, match="wrong encoding"):
        t.set_value(key, field, 1)
    assert not t.record(key).changed
    assert C.encode_table(t) == got
