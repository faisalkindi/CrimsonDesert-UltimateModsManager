"""The 2.07 aliases proven by an oracle, re-checked without the tool.

tools/derive_aliases_207.py promotes a few names its equality rule
can't reach (rebalanced or constant values) through a second oracle.
This file proves the same places on its own, with no code from the tool:
the old fixtures read with CDUMM's old writers' own readers, the game's
tables decoded with the 2.07 codec, records joined by entry name (keys
were renumbered between builds), and each oracle written out here:

* dropsetinfo ``rates`` -> pre.m4, ``min_value`` -> pre.m6, ``max_value``
  -> pre.m7: a set's m4 add up to its ``_totalDropRate`` on every set of
  the game, m6 <= m7 on every drop, the old rates add up to 1,000,000 and
  min <= max; equality on most joined drops and on >= 99% of the drops
  of sets whose other field the game left alone;
* interactioninfo ``raw_a`` -> m10: through game 2.06 (the committed
  fixture), whose pivots 2.07 keeps member for member;
* skill ``a``/``stat_type`` @0 and npcinfo's dye views: whole elements
  equal byte for byte.

Then the resolver (table_names_207 with table_aliases_207) must send
each name there, verified, and the engine must write it there.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import copy
import os
import struct
import zlib
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

FIXTURES = Path(__file__).resolve().parent / "fixtures"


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
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STEMS = ("dropsetinfo", "interactioninfo", "skill", "npcinfo")


@pytest.fixture(scope="module")
def game() -> dict:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    got: dict[str, dict] = {}
    for e in parse_pamt(str(GAME / "0008" / "0.pamt"),
                        paz_dir=str(GAME / "0008"), full_paths=True):
        fn = e.path.rsplit("/", 1)[-1].lower()
        for ext, k in ((".staticinfobody", "b"), (".staticinfoheader", "h"),
                       (".pabgb", "b"), (".pabgh", "h")):
            if fn.endswith(ext) and fn[:-len(ext)] in STEMS:
                got.setdefault(fn[:-len(ext)], {})[k] = e
    out = {}
    for stem, d in got.items():
        body, header = _extract_from_paz(d["b"]), _extract_from_paz(d["h"])
        lz, _why = open_lazy(stem, body, header)
        if lz is not None:
            out[stem] = (lz, body, header)
    return out


def _lz(game, stem):
    if stem not in game:
        pytest.skip(f"{stem} doesn't open on this build")
    return game[stem][0]


def _fixture(build: str, name: str) -> bytes:
    return zlib.decompress((FIXTURES / build / f"{name}.zlib").read_bytes())


def _old_records(build: str, stem: str):
    """``[(key, name, lo, hi, body)]`` of an old fixture; a name more than
    one record carries is left out."""
    from cdumm.semantic.parser import parse_pabgh_index
    body, header = _fixture(build, f"{stem}.pabgb"), _fixture(
        build, f"{stem}.pabgh")
    _ks, offs = parse_pabgh_index(header, stem, body)
    order = sorted(offs.items(), key=lambda kv: kv[1])
    out, seen = [], Counter()
    for i, (k, lo) in enumerate(order):
        hi = order[i + 1][1] if i + 1 < len(order) else len(body)
        n = struct.unpack_from("<I", body, lo + 4)[0]
        name = body[lo + 8:lo + 8 + n].decode("utf-8", "replace") \
            if 0 < n < 256 else None
        out.append((k, name, lo, hi, body))
        seen[name] += 1
    return [(k, (nm if seen[nm] == 1 else None), lo, hi, b)
            for k, nm, lo, hi, b in out]


def _list(n: C.Node) -> list[C.Node]:
    while n.kind not in (C.LIST, C.ARRAY):
        n = n.children[-1]
    return list(n.children)


def _u(n: C.Node) -> int:
    return int.from_bytes(n.buf[n.start:n.end], "little")


def _resolve(lz, stem: str, key: int, path: str) -> N.Resolved:
    return N.resolve(cls=lz.cls, build=lz.layout, game="game 2.07",
                     stem=stem, field_names=lz.field_names(),
                     tree=lz.tree(key), path=path)


def _by_name(lz) -> dict[str, int]:
    return {lz.entry_name(r.key): r.key for r in lz.table.records}


# ── dropsetinfo ─────────────────────────────────────────────────────


def _drop_ints(el: C.Node) -> dict[str, int]:
    v = C.get(el, "m0.v.value.v")
    pre = C.get(v, "m1.pre")
    out = {f"m{i}": _u(C.get(pre, f"m{i}")) for i in range(3, 9)}
    out["item"] = _u(C.get(v, "m0"))
    return out


def test_drop_rates_add_up_to_the_set_total_and_amounts_are_ordered(game):
    lz = _lz(game, "dropsetinfo")
    names = lz.field_names()
    li, ti = names.index("_list"), names.index("_totalDropRate")
    sets = summed = drops = ordered = 0
    for r in lz.table.records:
        t = lz.tree(r.key)
        els = [_drop_ints(e) for e in _list(t.children[li])]
        if not els:
            continue
        sets += 1
        summed += sum(e["m4"] for e in els) == _u(t.children[ti])
        drops += len(els)
        ordered += sum(e["m6"] <= e["m7"] for e in els)
    assert sets > 10_000 and summed == sets
    assert drops > 15_000 and ordered == drops


def test_old_drop_rates_add_up_to_a_million_and_amounts_are_ordered():
    from cdumm.engine.dropset_writer import parse_dropset_record
    sets = million = drops = ordered = 0
    for _k, _nm, lo, hi, body in _old_records("vanilla113", "dropsetinfo"):
        ds = parse_dropset_record(body[lo:hi])
        if not ds.drops:
            continue
        sets += 1
        million += sum(d.rates for d in ds.drops) == 1_000_000
        drops += len(ds.drops)
        ordered += sum(d.min_value <= d.max_value for d in ds.drops)
    assert sets > 10_000 and million / sets >= 0.95
    assert ordered == drops


def _joined_drops(lz):
    """``[(set name, old drop, 2.07 ints, set resized)]``: sets by name,
    drops by an item key each side holds once."""
    from cdumm.engine.dropset_writer import parse_dropset_record
    li = lz.field_names().index("_list")
    keys = _by_name(lz)
    out = []
    for _k, nm, lo, hi, body in _old_records("vanilla113", "dropsetinfo"):
        if nm is None or nm not in keys:
            continue
        ds = parse_dropset_record(body[lo:hi])
        new = [_drop_ints(e) for e in _list(lz.tree(keys[nm]).children[li])]
        by = defaultdict(list)
        for e in new:
            by[e["item"]].append(e)
        oc = Counter(d.item_key for d in ds.drops)
        for d in ds.drops:
            if oc[d.item_key] == 1 and len(by[d.item_key]) == 1:
                out.append((nm, d, by[d.item_key][0],
                            len(new) != len(ds.drops)))
    return out


def test_drop_rate_and_amounts_sit_at_m4_m6_m7(game):
    lz = _lz(game, "dropsetinfo")
    j = _joined_drops(lz)
    assert len(j) > 3_000
    M = (1 << 64) - 1

    def share(pairs, old, loc):
        return sum((getattr(d, old) & M) == g[loc]
                   for d, g in pairs) / len(pairs)

    every = [(d, g) for _s, d, g, _r in j]
    assert share(every, "rates", "m4") >= 0.98
    assert share(every, "min_value", "m6") >= 0.95
    assert share(every, "max_value", "m7") >= 0.95
    # no rival place: crossed or any other int of the DropInfo
    for old, loc in (("rates", "m4"), ("min_value", "m6"),
                     ("max_value", "m7")):
        for other in ("m3", "m4", "m5", "m6", "m7", "m8", "item"):
            if other != loc:
                assert share(every, old, other) < 0.75, (old, other)
    # the sets the game left alone, judged by the *other* field
    rates_hold: dict = defaultdict(lambda: True)
    amounts_hold: dict = defaultdict(lambda: True)
    for s, d, g, resized in j:
        rates_hold[s] &= not resized and (d.rates & M) == g["m4"]
        amounts_hold[s] &= not resized and (d.min_value & M) == g["m6"] \
            and (d.max_value & M) == g["m7"]
    calm_r = [(d, g) for s, d, g, _r in j if amounts_hold[s]]
    calm_a = [(d, g) for s, d, g, _r in j if rates_hold[s]]
    assert len(calm_r) > len(j) // 2 and len(calm_a) > len(j) // 2
    assert share(calm_r, "rates", "m4") >= 0.99
    assert share(calm_a, "min_value", "m6") >= 0.99
    assert share(calm_a, "max_value", "m7") >= 0.99
    # the slot after the rate holds nothing on 2.07
    assert all(g["m5"] == 0 for _s, _d, g, _r in j)


PRE = "m0.v.value.v.m1.pre"


@pytest.mark.parametrize("name,loc", [
    ("rates", "m4"), ("min_value", "m6"), ("max_amt", "m6"),
    ("max_value", "m7"), ("min_amt", "m7")])
def test_the_resolver_sends_drop_names_there_verified(game, name, loc):
    lz = _lz(game, "dropsetinfo")
    li = lz.field_names().index("_list")
    key = next(r.key for r in lz.table.records
               if _list(lz.tree(r.key).children[li]))
    r = _resolve(lz, "dropsetinfo", key, f"drops[0].{name}")
    assert r.path == f"_list[0].{PRE}.{loc}"
    assert not r.positional


def test_rates_100_is_refused_with_the_reason(game):
    lz = _lz(game, "dropsetinfo")
    li = lz.field_names().index("_list")
    key = next(r.key for r in lz.table.records
               if _list(lz.tree(r.key).children[li]))
    with pytest.raises(N.NameRefused, match="pre.m5, is 0"):
        _resolve(lz, "dropsetinfo", key, "drops[0].rates_100")


def test_a_drop_rate_mod_writes_m4_m6_m7(game):
    lz, body, header = game["dropsetinfo"] if "dropsetinfo" in game \
        else pytest.skip("no dropsetinfo")
    li = lz.field_names().index("_list")
    key = next(r.key for r in lz.table.records
               if len(_list(lz.tree(r.key).children[li])) >= 2)
    raw = [{"key": key, "op": "set", "field": "drops[1].rates",
            "new": 123_456},
           {"key": key, "op": "set", "field": "drops[1].min_value",
            "new": 7},
           {"key": key, "op": "set", "field": "drops[1].max_value",
            "new": 9}]
    batch = [E.BatchIntent(1, "mod1", i, it) for i, it in
             enumerate(_parse_intents_block(copy.deepcopy(raw)))]
    res = E.build_table_207("dropsetinfo.pabgb", body, header, batch,
                            game="game 2.07")
    assert not res.refused, res.refused
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size)
    before = _drop_ints(_list(lz.tree(key).children[li])[1])
    after = _drop_ints(_list(t2.tree(key).children[li])[1])
    assert (after["m4"], after["m6"], after["m7"]) == (123_456, 7, 9)
    assert {k: v for k, v in after.items() if k not in ("m4", "m6", "m7")} \
        == {k: v for k, v in before.items() if k not in ("m4", "m6", "m7")}


# ── interactioninfo ─────────────────────────────────────────────────


def _pivots(lz) -> dict[str, list[C.Node]]:
    i = lz.field_names().index("_interactionPivotList")
    return {lz.entry_name(r.key): _list(lz.tree(r.key).children[i])
            for r in lz.table.records}


def test_interaction_raw_a_is_m10_through_game_206(game):
    from cdumm.engine.interactioninfo_writer import locate_pivot_pair
    lz7 = _lz(game, "interactioninfo")
    lz6, why = open_lazy("interactioninfo",
                         _fixture("vanilla_b26949954",
                                  "interactioninfo.pabgb"),
                         _fixture("vanilla_b26949954",
                                  "interactioninfo.pabgh"))
    assert lz6 is not None and lz6.layout == "2.06", why
    p6, p7 = _pivots(lz6), _pivots(lz7)
    # 1.15 -> 2.06: raw_a is m10, nothing else comes close
    n = 0
    agree: Counter = Counter()
    vals: set = set()
    for _k, nm, lo, hi, body in _old_records("vanilla115",
                                             "interactioninfo"):
        p = locate_pivot_pair(body, lo, hi)
        if p is None or nm is None or not p6.get(nm):
            continue
        a, b = struct.unpack_from("<II", body, p)
        el = p6[nm][0]
        n += 1
        vals.add(a)
        for m, c in zip(el.names, el.children):
            if c.children is None and c.end - c.start == 4:
                agree[(m, "a")] += _u(c) == a
                agree[(m, "b")] += _u(c) == b
    assert n > 250 and len(vals) >= 10
    assert agree[("m10", "a")] / n >= 0.99
    assert agree[("m11", "b")] / n >= 0.99
    assert max(v for (m, x), v in agree.items()
               if x == "a" and m != "m10") / n < 0.5
    # 2.06 -> 2.07: the same members, and the same values bar rebalances
    elems = same_shape = whole = 0
    for nm, l6 in p6.items():
        l7 = p7.get(nm)
        if l7 is None or len(l7) != len(l6):
            continue
        for a, b in zip(l6, l7):
            elems += 1
            same_shape += (list(a.names) == list(b.names) and [
                c.end - c.start for c in a.children] == [
                c.end - c.start for c in b.children])
            whole += a.buf[a.start:a.end] == b.buf[b.start:b.end]
    assert elems > 500 and same_shape == elems and whole / elems >= 0.99
    key = next(r.key for r in lz7.table.records
               if p7.get(lz7.entry_name(r.key)))
    for name, loc in (("raw_a", "m10"), ("raw_b", "m11")):
        r = _resolve(lz7, "interactioninfo", key,
                     f"interaction_pivot_list[0].{name}")
        assert r.path.endswith(f"[0].{loc}") and not r.positional
        assert r.transform == "f32bits"


# ── whole elements byte for byte ────────────────────────────────────


def test_skill_resource_stat_elements_are_the_old_bytes(game):
    from cdumm.engine import skill_writer as W
    lz = _lz(game, "skill")
    i = lz.field_names().index("_useResourceStatList")
    parser = W._get_parser()
    entries = parser.parse_all(_fixture("vanilla116", "skill.pabgh"),
                               _fixture("vanilla116", "skill.pabgb"))
    n = same = 0
    bad: set = set()
    for e in entries:
        k = int(e["key"])
        f = e.get("fields") or e
        rsl = f.get("_useResourceStatList") if isinstance(f, dict) else None
        if not isinstance(rsl, list) or not lz.table.has(k):
            continue
        new = _list(lz.tree(k).children[i])
        if len(new) != len(rsl):
            continue
        for rs, el in zip(rsl, new):
            ob = struct.pack("<BIBqII", rs["stat_type"] & 0xFF,
                             rs["stat_hash"] & 0xFFFFFFFF, rs["flag"] & 0xFF,
                             rs["value"], rs["hash2"] & 0xFFFFFFFF,
                             rs["hash3"] & 0xFFFFFFFF)
            nb = bytes(el.buf[el.start:el.end])
            n += 1
            same += ob == nb
            bad |= {j for j, (x, y) in enumerate(zip(ob, nb)) if x != y}
            assert len(ob) == len(nb) == 22
    assert n > 300 and same / n >= 0.99
    assert bad <= set(range(6, 14))      # only d (value) was rebalanced
    key = next(r.key for r in lz.table.records
               if _list(lz.tree(r.key).children[i]))
    for name in ("a", "stat_type"):
        r = _resolve(lz, "skill", key, f"use_resource_stat_list[0].{name}")
        assert (r.view.offset, r.view.ntype) == (0, "u8")
        assert not r.positional


def test_npc_dye_elements_are_the_old_bytes(game):
    from cdumm.engine import npcinfo_writer as W
    from cdumm.semantic.parser import _parse_entry_header
    lz = _lz(game, "npcinfo")
    names = lz.field_names()
    gi = names.index("_dyeColorGroupDataList")
    ti = names.index("_dyeTextureSetDataList")
    keys = _by_name(lz)
    stats = Counter()
    for k, nm, lo, hi, body in _old_records("vanilla_b24994088", "npcinfo"):
        if nm is None or nm not in keys:
            continue
        _k, _n, payload = _parse_entry_header(body, lo)
        try:
            dl = W.locate_dye_lists(body, payload, hi, k)
        except W.NpcinfoWriteRefused:
            continue
        tree = lz.tree(keys[nm])
        for tag, idx, olds, fmt in (("group", gi, dl.groups, "<II"),
                                    ("texset", ti, dl.texsets, "<HI")):
            new = _list(tree.children[idx])
            if len(new) != len(olds):
                stats[f"{tag} resized"] += 1
                continue
            for (a, b), el in zip(olds, new):
                stats[tag] += 1
                stats[f"{tag} same"] += struct.pack(fmt, a, b) == bytes(
                    el.buf[el.start:el.end])
    for tag in ("group", "texset"):
        assert stats[tag] >= 20 and stats[f"{tag} same"] == stats[tag], stats
    key = next(keys[nm] for nm in keys
               if _list(lz.tree(keys[nm]).children[gi])
               and _list(lz.tree(keys[nm]).children[ti]))
    for path, want in (
            ("dye_color_group_data_list[0].dye_color_group_key", (0, "u32")),
            ("dye_color_group_data_list[0].dye_target_key", (4, "u32")),
            ("dye_texture_set_data_list[0].texture_set_lookup", (0, "u16")),
            ("dye_texture_set_data_list[0].dye_target_key", (2, "u32"))):
        r = _resolve(lz, "npcinfo", key, path)
        assert (r.view.offset, r.view.ntype) == want, path
        assert not r.positional, path
