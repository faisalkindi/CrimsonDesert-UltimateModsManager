"""Maps of the older versions of a table (``engine.older_tables``), their
generator (``tools/derive_older_table_maps.py``) and the refusal they lift
(``R-UNHELD`` in ``engine.bytepatch_translate``), on made-up tables.

The installed table is the committed ``regioninfo`` fixture. Each "older
version" is that table edited here, pinned by a made-up write policy and
mapped by the real generator.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import re
import sys
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_206 as F
from cdumm.engine import older_tables as O
from cdumm.engine import table_codec_206 as C
from cdumm.engine.source_bank import SourceTable
from cdumm.engine.table_lazy_206 import open_lazy

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "vanilla_b26949954"
GF = "gamedata/regioninfo.pabgb"
N = 24


def _tool():
    name = "derive_older_table_maps"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "tools" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _z(name: str) -> bytes:
    return zlib.decompress((FIX / f"{name}.zlib").read_bytes())


@pytest.fixture(scope="module")
def live():
    lz, why = open_lazy("regioninfo", _z("regioninfo.pabgb"),
                        _z("regioninfo.pabgh"))
    assert lz is not None, why
    return lz


@pytest.fixture(scope="module")
def spots(live):
    """``N`` offsets of 4-byte values, rare enough to settle the version
    by themselves, in body order."""
    body, out = live.table.body, []
    for e in sorted(live.table.frame.entries, key=lambda e: e.offset):
        for _p, n in C.iter_paths(live.tree(e.key)):
            p = n.parent
            if n.children is None and n.kind == C.INT \
                    and n.end - n.start == 4 \
                    and body.count(body[n.start:n.end]) <= 4 \
                    and not (p is not None and p.children
                             and p.kind in (C.OPT, C.VARIANT)
                             and p.children[0] is n):
                out.append(n.start)
                break
        if len(out) == N:
            return out
    raise AssertionError("not enough values")


@pytest.fixture
def ship(live, monkeypatch, tmp_path):
    """``ship({"2.06": older body, ...})`` pins those versions and ships
    their maps; ``current`` the table the maps are made against."""
    def go(older: dict[str, bytes], current: bytes | None = None,
           mapped: list[str] | None = None) -> Path:
        cur = live.table.body
        monkeypatch.setattr(F, "load_policies", lambda: [
            SimpleNamespace(game=g, tables={
                "regioninfo": SimpleNamespace(pabgb_sha256=_sha(b))})
            for g, b in [("2.07", cur), *older.items()]])
        against = cur if current is None else current
        doc = {"regioninfo": {
            "current": _sha(against), "size": len(against),
            "older": {_sha(b): _tool().make_map(against, b)
                      for g, b in older.items()
                      if mapped is None or g in mapped}}}
        p = tmp_path / "2.07.zip"
        p.write_bytes(_tool().dump(doc))
        monkeypatch.setattr(O, "_dirs", lambda: [tmp_path])
        O._load.cache_clear()
        return p
    yield go
    O._load.cache_clear()


def _changes(body: bytes, spots: list[int]) -> list[dict]:
    return [{"offset": o, "original": body[o:o + 4].hex(),
             "patched": bytes([body[o] ^ 1]).hex() + body[o + 1:o + 4].hex()}
            for o in spots]


def _run(live, changes):
    return T.translate_group(1, "Mod", GF, changes, live, game="game 2.07")


def _edited(body: bytes, *at: int) -> bytes:
    b = bytearray(body)
    for o in at:
        b[o] ^= 0x55
    return bytes(b)


# ── the refusal ──────────────────────────────────────────────────────

def test_one_change_on_a_byte_that_differs_rules_the_version_out(
        live, spots, ship):
    body = live.table.body
    ship({"2.06": _edited(body, spots[5] + 3)})
    res = _run(live, _changes(body, spots))
    assert res.translated == N and not res.refusals, res.messages("g")


def test_all_changes_on_equal_bytes_refuse_as_before(live, spots, ship):
    body = live.table.body
    # a byte on each side of a change isn't in it
    old = _edited(body, spots[5] - 1, spots[5] + 4)
    ship({"2.06": old})
    res = _run(live, _changes(body, spots))
    assert res.counts() == {"R-UNHELD": N}
    # holding that version matches everything too: nothing is ruled out
    held = SourceTable("2.06", "regioninfo", old, live.table.header)
    assert all(T._locate(held, ch) is not None
               for ch in T._shape(_changes(body, spots), "m", GF)[0])


def test_the_refusal_names_only_the_versions_still_possible(
        live, spots, ship):
    body = live.table.body
    ship({"2.06": _edited(body, spots[0]), "2.06.1": _edited(body, 0),
          "2.07.01": _edited(body, spots[1])})
    msg, _summary = _run(live, _changes(body, spots)).messages("g")
    assert "regioninfo differs on game 2.06.1, which" in msg
    assert not re.search(r"game 2\.06\b(?!\.1)|2\.07\.01", msg)


def test_a_change_past_an_older_tables_end_rules_it_out(live, spots, ship):
    body = live.table.body
    ship({"2.06": body[:spots[-1] + 3]})
    assert _run(live, _changes(body, spots)).translated == N
    ship({"2.06": body[:spots[-1] + 4]})
    assert _run(live, _changes(body, spots)).counts() == {"R-UNHELD": N}


def test_a_longer_older_table_is_not_ruled_out_by_its_length(
        live, spots, ship):
    body = live.table.body
    ship({"2.06": body + b"\1\2\3"})
    assert _run(live, _changes(body, spots)).counts() == {"R-UNHELD": N}


def test_records_that_moved_are_told_from_the_installed_table(
        live, spots, ship):
    body = live.table.body
    at = spots[3] - 40
    old = body[:at] + b"\x7f\x31\x9e" + body[at:]
    ship({"2.06": old})
    # before the insert nothing moved, so those changes fit both
    few = _changes(body, spots[:3])
    m = O.older_map("regioninfo", _sha(body), len(body), _sha(old))
    assert m.moved_at and not m.rules_out(
        body, [(c["offset"], c["offset"] + 4) for c in few])
    assert _run(live, _changes(body, spots)).translated == N


@pytest.mark.parametrize("anchor", ["record_key", "entry"])
def test_a_change_placed_by_its_record_rules_nothing_out(
        live, spots, ship, anchor):
    """Its record may sit elsewhere in the older version, original and
    all. A plain change beside it still counts."""
    body = live.table.body
    src = SourceTable("2.07", "regioninfo", body, live.table.header)
    ship({"2.06": _edited(body, *spots)})
    changes = _changes(body, spots)
    for c in changes:
        rec = src.record_at(c["offset"])
        if anchor == "record_key":
            c.update(record_key=rec.key,
                     record_rel_offset=c["offset"] - rec.start)
        else:
            c.update(entry=rec.name, rel_offset=c["offset"] - rec.payload)
    assert _run(live, changes).counts() == {"R-UNHELD": N}
    del changes[0]["record_key" if anchor == "record_key" else "entry"]
    assert _run(live, changes).translated == N


def test_a_map_against_another_build_counts_for_nothing(live, spots, ship):
    body = live.table.body
    ship({"2.06": _edited(body, *spots)}, current=_edited(body, 0))
    assert _run(live, _changes(body, spots)).counts() == {"R-UNHELD": N}


def test_a_version_without_a_map_stays_unheld(live, spots, ship):
    body = live.table.body
    ship({"2.06": _edited(body, *spots), "2.06.1": _edited(body, 0, *spots)},
         mapped=["2.06"])
    msg = _run(live, _changes(body, spots)).messages("g")[0]
    assert "differs on game 2.06.1, which" in msg and "R-UNHELD" in msg


@pytest.mark.parametrize("damage", ["missing", "cut", "flipped", "runs"])
def test_a_damaged_file_rules_nothing_out(live, spots, ship, damage):
    body = live.table.body
    p = ship({"2.06": _edited(body, *spots)})
    raw = p.read_bytes()
    if damage == "missing":
        p.unlink()
    elif damage == "cut":
        p.write_bytes(raw[:len(raw) // 2])
    elif damage == "flipped":
        i = len(raw) // 3
        p.write_bytes(raw[:i] + bytes([raw[i] ^ 0xFF]) + raw[i + 1:])
    else:
        with zipfile.ZipFile(p) as z:
            doc = json.loads(z.read("regioninfo.json"))
        (m,) = doc["older"].values()
        m["differs"][0][0] = len(body)
        p.write_bytes(_tool().dump({"regioninfo": doc}))
    assert _run(live, _changes(body, spots)).counts() == {"R-UNHELD": N}


def test_a_change_that_proves_its_place_stays_beside_unsettled_ones(
        live, spots, ship, monkeypatch):
    """While an older version could be the mod's, only a change that holds
    its whole record is taken. A map that rules the version out lets the
    others in too, and the whole record counts for that."""
    from tests.test_byte_patch_whole_records import _bump, _pick, _value, _whole
    monkeypatch.setattr(T, "_other_layouts", lambda *_a: [])
    body = live.table.body
    (key, _path, off), = _pick(live)
    whole = _whole(live, key, off, _bump(_value(live, key, off)))
    lo = whole["offset"]
    hi = lo + len(whole["original"]) // 2
    weak = _changes(body, [o for o in spots if not lo <= o < hi])
    assert len(weak) >= N - 1
    ship({"2.06": _edited(body, 0)})
    res = _run(live, [*weak, whole])
    assert res.counts() == {"R-UNHELD": len(weak)}
    assert [e.key for e in res.emitted] == [key]
    for differs in (weak[5]["offset"], lo):
        ship({"2.06": _edited(body, differs)})
        res = _run(live, [*weak, whole])
        assert res.translated == len(weak) + 1, res.messages("g")
        assert not res.refusals


# ── the map ──────────────────────────────────────────────────────────

def _older(rng: random.Random, cur: bytes) -> bytes:
    """``cur`` with bytes changed, records grown and cut."""
    b = bytearray(cur)
    for _ in range(rng.randrange(1, 9)):
        at, n = rng.randrange(len(b)), rng.randrange(1, 60)
        kind = rng.randrange(3)
        if kind == 0:
            b[at] ^= rng.randrange(1, 256)
        elif kind == 1:
            b[at:at] = rng.randbytes(n)
        else:
            del b[at:at + n]
    return bytes(b)


@pytest.mark.parametrize("seed", range(40))
def test_a_map_says_differs_exactly_where_the_real_table_does(seed):
    rng = random.Random(seed)
    # few values, so moved bytes are often equal by chance
    cur = bytes(rng.choice(b"\0\0\0\1\2\xff") for _ in range(3000))
    old = _older(rng, cur)
    m = O.parse_map(_tool().make_map(cur, old), len(cur))
    for _ in range(800):
        lo = rng.randrange(len(cur))
        hi = min(lo + rng.choice((1, 2, 4, 40)), len(cur))
        assert m.differs(cur, lo, hi) == (old[lo:hi] != cur[lo:hi])


@pytest.mark.parametrize("bad", [
    {"moved": [[0], [1], [8]]},             # read past the current table
    {"moved": [[0], [-1], [4]]},            # read before it
    {"moved": [[5], [1], [4]]},             # past the older table
    {"moved": [[0, -2], [1, 0], [3, 3]]},   # overlap
    {"moved": [[0], [], [4]]},
    {"differs": [[0], [0]]},
    {"differs": [[7], [2]]},
    {"differs": [[1, 2], [1]]},
])
def test_a_map_that_cannot_be_is_refused(bad):
    good = {"size": 8, "moved": [[], [], []], "differs": [[], []]}
    assert O.parse_map(good, 8).size == 8
    with pytest.raises(ValueError):
        O.parse_map({**good, **bad}, 8)


# ── the generator ────────────────────────────────────────────────────

def test_the_generator_takes_only_pinned_tables(live, monkeypatch, tmp_path):
    tool = _tool()
    pair = (live.table.body, live.table.header)
    monkeypatch.setattr(tool, "_from_game_copy", lambda g, s: pair)
    assert list(tool.tables_of("regioninfo", [tmp_path])) == [_sha(pair[0])]
    monkeypatch.setattr(tool, "_from_game_copy",
                        lambda g, s: (_edited(pair[0], 9), pair[1]))
    with pytest.raises(SystemExit, match="isn't the unmodified table"):
        tool.tables_of("regioninfo", [tmp_path])


def test_the_generator_refuses_a_game_install(tmp_path):
    g = tmp_path / "steamapps" / "common" / "Crimson Desert"
    with pytest.raises(SystemExit, match="game install"):
        _tool().main([str(g), "--out", str(tmp_path / "x.zip")])


def test_the_generators_file_checks_and_is_the_same_twice(
        live, monkeypatch, tmp_path, capsys):
    tool, cur = _tool(), live.table.body
    old = _edited(cur, 50, 900)
    pol = [SimpleNamespace(game=g, tables={"regioninfo": SimpleNamespace(
        pabgb_sha256=_sha(b))}) for g, b in (("2.07", cur), ("2.06", old))]
    monkeypatch.setattr(F, "load_policies", lambda: pol)
    monkeypatch.setattr(F, "policy_for", lambda *_a: pol[0])
    bodies = {"new": cur, "old": old}
    monkeypatch.setattr(tool, "_from_game_copy",
                        lambda g, s: (bodies[g.name], b""))
    games = [str(tmp_path / "new"), str(tmp_path / "old")]
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    assert tool.main([*games, "--out", str(a)]) == 0
    assert tool.main([*games, "--out", str(b)]) == 0
    assert a.read_bytes() == b.read_bytes()
    assert tool.main([*games, "--check", str(a)]) == 0
    with zipfile.ZipFile(a) as z:
        doc = {"regioninfo": json.loads(z.read("regioninfo.json"))}
    doc["regioninfo"]["older"][_sha(old)]["differs"][0][0] += 1
    a.write_bytes(tool.dump(doc))
    assert tool.main([*games, "--check", str(a)]) == 1
    with pytest.raises(SystemExit, match="no copy given holds"):
        tool.main([games[0], "--out", str(a)])


# ── what ships ───────────────────────────────────────────────────────

def test_a_map_ships_for_every_older_version_the_policies_pin():
    """Every table the newest write policy lists, every other version."""
    policies = F.load_policies()
    want = _tool().wanted(policies)
    (p,) = (ROOT / "schemas" / "older").glob("*.zip")
    with zipfile.ZipFile(p) as z:
        assert z.namelist() == [f"{s}.json" for s in want]
    for stem, (cur, older) in want.items():
        pin = policies[0].tables[stem]
        maps = O._load(stem, cur, pin.pabgb_size)
        assert set(maps) == older, stem
        for q in policies[1:]:
            if (m := maps.get(q.tables[stem].pabgb_sha256)) is not None:
                assert m.size == q.tables[stem].pabgb_size, stem
                assert m.differs_at or m.moved_at \
                    or m.size != pin.pabgb_size, stem


def test_both_builds_pack_the_maps():
    for spec in ("cdumm.spec", "cdumm-macos.spec"):
        text = (ROOT / spec).read_text(encoding="utf-8")
        assert "os.path.join('schemas', 'older', '*.zip')" in text, spec
        assert "+ _older_table_datas +" in text, spec
