"""Translated byte patches (``{"$raw": ...}`` sets) keep the Format 3
engine's rules (``format3_207``), with no install.

A translated edit names its field by the codec path the translator
proved and carries the author's bytes. These tests hold it to what every
other set is held to: names placed by position only, records whose add
was refused, records a mod adds, values CDUMM works out itself, the DLC
copies of the table, and a record changed whole or not at all, in every
build one Apply makes of the table.

The tables are the real game 2.06 bytes under ``tests/fixtures`` (the
installed 2.07 write policies pin the same bytes).
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import format3_apply as fa
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_lazy_206 as L
from cdumm.engine import table_names_207 as N
from cdumm.engine.format3_handler import Format3Intent

FX = Path(__file__).resolve().parent / "fixtures"
G = "game 2.07.03"
TAGS = 1000182            # Npc_Shop_Gift_120: _interactionTag holds 2 u32s
BAD = 4_123_456_789       # a key whose add was refused
HORSE, DRAGON = 16960, 16984      # in vehicleinfo and its dlc_01 copy


def _fx(name: str, build: str = "vanilla_b26949954") -> bytes:
    return zlib.decompress((FX / build / f"{name}.zlib").read_bytes())


def _pair(stem: str, build: str = "vanilla_b26949954"
          ) -> tuple[bytes, bytes]:
    return _fx(f"{stem}.pabgb", build), _fx(f"{stem}.pabgh", build)


def _open(stem: str, pair: tuple[bytes, bytes]):
    lz, why = L.open_lazy(stem, *pair)
    assert lz is not None, why
    return lz


@pytest.fixture(scope="module")
def inter():
    return _pair("interactioninfo")


@pytest.fixture(scope="module")
def vehicle():
    b = "vanilla_b27031466"
    return {"base": _pair("vehicleinfo", b),
            "dlc": _pair("vehicleinfo.dlc_01", b)}


def _raw(pair, stem: str, key: int, path: str, new: bytes | int
         ) -> Format3Intent:
    """The set the translator emits for ``path`` of record ``key``."""
    old = C.get(_open(stem, pair).tree(key), path).raw
    if isinstance(new, int):
        new = new.to_bytes(len(old), "little")
    return Format3Intent("", key, path, "set", {"$raw": new.hex()},
                         old={"$raw": old.hex()})


def _batch(*mods: list[Format3Intent]) -> list[E.BatchIntent]:
    """Mod 1, mod 2, ... in the order the Apply reads them (the last has
    the highest priority)."""
    out: list[E.BatchIntent] = []
    for m, its in enumerate(mods, start=1):
        for it in its:
            out.append(E.BatchIntent(m, f"mod{m}", len(out), it))
    return out


def _value(pair, stem: str, res, key: int, path: str) -> bytes:
    lz = _open(stem, pair)
    if not res.new_body:
        return C.get(lz.tree(key), path).raw
    t = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                      lz.table.frame.key_size, table=f"{stem}#chk")
    return C.get(t.tree(key), path).raw


# ── the field stays the one the translator proved ───────────────────────


def test_an_alias_or_a_grammar_never_moves_a_translated_edit(
        inter, monkeypatch):
    """The alias tables and an export grammar can make a mod's name mean
    another field. A plain set follows them; a translated edit names the
    layout's field and lands there whatever they hold."""
    lz = _open("interactioninfo", inter)
    names = lz.field_names()
    wide = [n for n in names
            if lz.tree(TAGS).children[names.index(n)].kind == C.INT
            and len(C.get(lz.tree(TAGS), n).raw) == 4]
    a, b = wide[:2]
    al = {lz.cls: {"fields": {a: {"path": b}},
                   "grammars": {"g": {"markers": [a], "fields": {a: b}}}}}
    monkeypatch.setattr(N, "aliases_for", lambda build: al)
    new = 0x01020304
    res = E.build_table_207("interactioninfo.pabgb", *inter, _batch(
        [Format3Intent("", TAGS, a, "set", {"$raw": "04030201"})]), game=G)
    assert not res.refused, res.refused
    assert _value(inter, "interactioninfo", res, TAGS, a) == \
        new.to_bytes(4, "little")
    assert _value(inter, "interactioninfo", res, TAGS, b) == \
        C.get(lz.tree(TAGS), b).raw
    # the same name in a mod's own set does follow the alias
    r = N.resolve(cls=lz.cls, build=lz.layout, game=G, stem=lz.stem,
                  field_names=names, tree=lz.tree(TAGS), path=a)
    assert r.path == b


def test_raw_bytes_never_go_through_a_mod_facing_name(inter):
    """Only the layout's own spelling is walked: a snake_case name that a
    plain set may use is refused with raw bytes."""
    res = E.build_table_207("interactioninfo.pabgb", *inter, _batch(
        [Format3Intent("", TAGS, "input_key_map_name", "set",
                       {"$raw": "04030201"})]), game=G)
    assert "isn't the layout's own name" in res.refused[0][1]


@pytest.mark.parametrize("same", [True, False])
def test_a_name_placed_by_position_only_keeps_its_slot_from_raw_bytes(
        inter, same):
    """``r.keep`` (a name CDUMM knows by position only) takes a write that
    changes nothing and refuses any other, raw bytes included."""
    lz = _open("interactioninfo", inter)
    run = E._Run(lz, G)
    run._bi = E.BatchIntent(1, "mod1", 0, Format3Intent("", TAGS, "x",
                                                        "set", None))
    r = run._resolve_codec(TAGS, "_inputKeyMapName")
    r = dataclasses.replace(r, keep=["order_index"])
    van = r.node.raw
    v = {"$raw": van.hex() if same else "04030201"}
    if same:
        run.set_node_value(TAGS, r.node, v, r)
        assert r.node.raw == van
        return
    with pytest.raises(E._Refuse, match="placed by position only"):
        run.set_node_value(TAGS, r.node, v, r)


def test_raw_bytes_never_set_a_flag_or_a_tag():
    n = SimpleNamespace(kind=C.INT, raw=b"\0")
    n.parent = SimpleNamespace(kind=C.OPT, children=[n])
    lz = _open("regioninfo", _pair("regioninfo"))
    with pytest.raises(E._Refuse, match="flag"):
        E._Run(lz, G)._set_raw(n, {"$raw": "01"}, None)


# ── the checks every set has ────────────────────────────────────────────


@pytest.fixture
def fake_map(monkeypatch):
    cats = {"interactioninfo": {"_inputKeyMapName": ("faketable",),
                                "_interactionTag[]": ("faketable",)}}
    monkeypatch.setattr(CAT, "catalog_for",
                        lambda stem, layouts: cats.get(stem, {}))
    return {"faketable": {BAD: E.FailedAdd("bad", ((9, "mod9"),))}}


def test_a_raw_value_naming_a_refused_record_is_refused(inter, fake_map):
    its = [_raw(inter, "interactioninfo", TAGS, "_inputKeyMapName", BAD),
           _raw(inter, "interactioninfo", TAGS, "_interactionTag[1]", BAD),
           _raw(inter, "interactioninfo", TAGS, "_interactionTag[0]", 7)]
    res = E.build_table_207("interactioninfo.pabgb", *inter, _batch(its),
                            game=G, failed=fake_map)
    assert [bi.seq for bi, _w in res.refused] == [0, 1]
    assert all(f"names faketable record {BAD}" in w
               for _b, w in res.refused)
    assert set(res.ref_hits) == {(1, 0), (1, 1)}


def test_what_a_raw_value_leaves_is_kept_for_the_closing_pass(
        inter, fake_map):
    """``capture`` keeps it, so the Apply judges it again when that key
    fails in a table built later."""
    it = _raw(inter, "interactioninfo", TAGS, "_inputKeyMapName", BAD)
    res = E.build_table_207("interactioninfo.pabgb", *inter, _batch([it]),
                            game=G, failed={}, capture=True,
                            add_keys={BAD})
    assert not res.refused
    assert res.ref_seen == {BAD: {"_inputKeyMapName"}}


def test_a_record_a_mod_adds_takes_no_translated_edit(inter):
    new = 4_000_000_777
    clone = Format3Intent("", 0, "", "clone_record", None, clone={
        "source_key": TAGS, "new_key": new, "new_name": "Raw_Clone"})
    old = _raw(inter, "interactioninfo", TAGS, "_inputKeyMapName", 5)
    res = E.build_table_207("interactioninfo.pabgb", *inter, _batch(
        [clone], [dataclasses.replace(old, key=new)]), game=G)
    assert res.added == {new}
    (bi, why), = res.refused
    assert bi.mod_id == 2 and "is one 'mod1' adds" in why


def test_a_clone_holding_the_raw_form_is_refused_and_so_is_its_name(
        inter, fake_map):
    """A mod's own JSON can't use ``$raw``, in a clone's patches either;
    the record it would have added then counts as not added."""
    it = Format3Intent("", 0, "", "clone_record", None, clone={
        "source_key": TAGS, "new_key": 4_000_000_778, "new_name": "R",
        "patches": [{"field": "_inputKeyMapName",
                     "new": {"$raw": "04030201"}}]})
    assert E.uses_raw(it)
    val, _res = E.dry_run("interactioninfo.pabgb", *inter, [it], game=G)
    assert "internal form" in val.skipped[0][1]
    b = {"vanilla": inter, "items": _batch([it]), "mods": {1: ["mod1", 1]},
         "pre_refused": {(1, 0): "raw"}}
    res = fa._build_206("interactioninfo.pabgb", b, None)
    assert [w for _b, w in res.refused] == ["raw"] and not res.added
    assert set(E.failed_adds(res, set())) == {4_000_000_778}


def test_two_copies_of_one_value_written_by_one_mod_both_count(inter):
    """An edit whose value already holds the very bytes it writes (the
    engine set it with its twin) changes nothing and isn't refused; one
    where the mod itself wrote anything else is."""
    it = _raw(inter, "interactioninfo", TAGS, "_inputKeyMapName", 5)
    res = E.build_table_207("interactioninfo.pabgb", *inter,
                            _batch([it], [it]), game=G)
    assert not res.refused
    other = dataclasses.replace(it, new={"$raw": "06000000"})
    res = E.build_table_207("interactioninfo.pabgb", *inter,
                            _batch([it, other]), game=G)
    assert [bi.seq for bi, _w in res.refused] == [1]
    # another mod's is the one that counts when it has the higher priority
    res = E.build_table_207("interactioninfo.pabgb", *inter,
                            _batch([it], [other]), game=G)
    assert not res.refused, res.refused
    assert _value(inter, "interactioninfo", res, TAGS,
                  "_inputKeyMapName") == b"\x06\0\0\0"


def test_a_value_cdumm_works_out_itself_refuses_the_edit(
        inter, monkeypatch):
    """A store row's position and the row counts are CDUMM's to write. A
    plain set of one is passed over with a note; a translated edit is
    refused, so what goes with it goes too."""
    hook = SimpleNamespace(
        consumes=lambda run, key, it: it.field == "_inputKeyMapName",
        owns_top=lambda n: False)
    run = E._Run(_open("interactioninfo", inter), G)
    monkeypatch.setattr(run, "hook", hook)
    it = _raw(inter, "interactioninfo", TAGS, "_inputKeyMapName", 5)
    with pytest.raises(E._Refuse, match="works out itself"):
        run._apply_raw(E.BatchIntent(1, "mod1", 0, it), it)


# ── the DLC copies ──────────────────────────────────────────────────────


def _dlc_differs(monkeypatch, key: int, path: str) -> None:
    """Every open of vehicleinfo's DLC copy holds another value at
    ``path`` of record ``key`` than the base does."""
    real = L.open_lazy_dlc

    def fake(*a, **k):
        lz, why = real(*a, **k)
        assert lz is not None, why
        t = lz.table
        n = C.get(t.tree(key), path)
        at = t.record(key).span[0] + t.frame.key_size + 4 + n.start \
            - t.tree(key).start
        body = bytearray(t.body)
        assert body[at:at + len(n.raw)] == n.raw
        body[at] ^= 1
        lz.table = C.frame_table(bytes(body), t.header, t.fields,
                                 t.frame.key_size, table=lz.stem)
        return lz, why
    monkeypatch.setattr(L, "open_lazy_dlc", fake)


def _vehicle_batch(vehicle, *mods) -> dict:
    items = _batch(*mods)
    return {"vanilla": vehicle["base"], "items": items,
            "mods": {m: [f"mod{m}", len(its)]
                     for m, its in enumerate(mods, start=1)},
            "bytepatch": {id(bi.intent) for bi in items
                          if E.is_raw(bi.intent.new)}}


@pytest.fixture
def dlc_game(vehicle, monkeypatch):
    db, dh = vehicle["dlc"]
    keys = {r.key for r in L.open_lazy_dlc(
        "vehicleinfo", "dlc_01", db, dh, *vehicle["base"])[0].table.records}
    monkeypatch.setattr(ra, "dlc_copy_tables",
                        lambda g, s: [("dlc_01", db, dh)])
    monkeypatch.setattr(ra, "dlc_copy_keys", lambda g, s: keys)
    return "no such game folder"


def test_a_dlc_copy_holding_the_same_value_takes_the_edit(
        vehicle, dlc_game):
    it = _raw(vehicle["base"], "vehicleinfo", HORSE, "_uiMapTextureInfo", 7)
    res = fa._build_206("vehicleinfo.pabgb", _vehicle_batch(vehicle, [it]),
                        None, dlc_game)
    assert not res.refused and not res.routed
    lz, _w = L.open_lazy_dlc("vehicleinfo", "dlc_01", *vehicle["dlc"],
                             *vehicle["base"])
    _b, _h, touched, _n, refusals = E.replay_on(lz, res.ops, G)
    assert not refusals and touched == {HORSE}


def test_a_dlc_copy_holding_another_value_keeps_the_edit_out(
        vehicle, dlc_game, monkeypatch):
    """The copy's record replaces the base one when the DLC loads. An
    edit made against other bytes than the copy holds never lands there,
    and the mod's other edit to the record goes with it; its edit to
    another record, and another mod's, are written. The op log the DLC
    mirror replays holds none of the refused ones, so the rest of the
    Apply goes on."""
    base = vehicle["base"]
    p = "_uiMapTextureInfo"
    _dlc_differs(monkeypatch, HORSE, p)
    its = [_raw(base, "vehicleinfo", HORSE, p, 7),
           _raw(base, "vehicleinfo", HORSE, "_maxVehicleSeat", 3),
           _raw(base, "vehicleinfo", DRAGON, p, 9)]
    other = Format3Intent("", HORSE, "_showCountOnUI", "set", 1)
    b = _vehicle_batch(vehicle, its, [other])
    res = fa._build_206("vehicleinfo.pabgb", b, None, dlc_game)
    why = {(bi.mod_id, bi.seq): w for bi, w in res.refused}
    assert set(why) == {(1, 0), (1, 1)}
    assert "vehicleinfo.dlc_01" in why[(1, 0)]
    assert "expected the bytes" in why[(1, 0)]
    assert why[(1, 1)] == E.RAW_SIBLING_WHY
    assert _value(base, "vehicleinfo", res, HORSE, p) == \
        C.get(_open("vehicleinfo", base).tree(HORSE), p).raw
    assert _value(base, "vehicleinfo", res, DRAGON, p)[0] == 9
    assert {(o["mod_id"], o["seq"]) for ops in res.ops.values()
            for o in ops} == {(1, 2), (2, 3)}
    lz, _w = L.open_lazy_dlc("vehicleinfo", "dlc_01", *vehicle["dlc"], *base)
    _b, _h, _t, _n, refusals = E.replay_on(lz, res.ops, G)
    assert not refusals
    # without the check, the mirror refuses the whole Apply over it
    res = E.build_table_207("vehicleinfo.pabgb", *base, b["items"], game=G)
    lz, _w = L.open_lazy_dlc("vehicleinfo", "dlc_01", *vehicle["dlc"], *base)
    assert E.replay_on(lz, res.ops, G)[4]


def test_a_translated_edit_is_never_routed_to_a_dlc_copy_only(
        vehicle, dlc_game):
    """A record only the DLC copy holds has no vanilla record the
    translator could have proven: a plain set is routed there, and the
    translator refuses the record before the engine sees it."""
    from cdumm.engine import bytepatch_translate as T
    lz = _open("vehicleinfo", vehicle["base"])
    db, dh = vehicle["dlc"]
    dlc, _w = L.open_lazy_dlc("vehicleinfo", "dlc_01", db, dh,
                              *vehicle["base"])
    shark = dlc.table.record(16971)
    leaves = [n for n in dlc.tree(16971).children if n.kind == C.INT]
    start = shark.span[0] + dlc.table.frame.key_size + 4 \
        - dlc.tree(16971).start
    # one whose bytes the base table doesn't hold at the same offset
    n = next(n for n in leaves
             if vehicle["base"][0][start + n.start:start + n.end] != n.raw)
    assert db[start + n.start:start + n.end] == n.raw
    ch = {"offset": start + n.start, "original": n.raw.hex(),
          "patched": bytes(b ^ 1 for b in n.raw).hex()}
    got = T.translate_group(1, "Shark Mod", "gamedata/vehicleinfo.pabgb",
                            [ch], lz, game=G, stated="for game 2.05",
                            bank=SimpleNamespace(tables=lambda s: [
                                T.SourceTable("2.05", s, db, dh,
                                              fields=lz.table.fields)]))
    assert not got.emitted
    assert [r.code for r in got.refusals] == ["R-RECORDGONE"], got.refusals


# ── a record is changed whole or not at all ─────────────────────────────


def _fake_build(rule):
    """``build`` for ``build_whole_records``: ``rule(kept seqs)`` gives
    ``{seq: why}`` refused."""
    calls = []

    def build(items):
        calls.append([bi.seq for bi in items])
        res = E.TableResult("t")
        bad = rule({bi.seq for bi in items})
        res.refused = [(bi, bad[bi.seq]) for bi in items if bi.seq in bad]
        res.ref_hits = {(bi.mod_id, bi.seq): ("x", 5) for bi in items
                        if bad.get(bi.seq) == "ref"}
        return res
    return build, calls


def _whole(batch, rule, mirror=lambda r: {}):
    build, calls = _fake_build(rule)
    res = E.build_whole_records(
        batch, {(bi.mod_id, bi.seq) for bi in batch}, build, mirror)
    return {bi.seq: w for bi, w in res.refused}, res, calls


def _keys(*spec: tuple[int, int]) -> list[E.BatchIntent]:
    return [E.BatchIntent(m, f"mod{m}", i, Format3Intent(
        "", k, "f", "set", {"$raw": "00"})) for i, (m, k) in enumerate(spec)]


def test_an_edit_refused_only_beside_its_sibling_isnt_left_alone():
    """Seq 1 is refused because of seq 0 of the same mod and record, and
    fits once seq 0 is left out: the record would be half-changed. Both
    go, with the reason of the one that was refused."""
    got, res, _c = _whole(_keys((1, 9), (1, 9), (1, 8)),
                          lambda s: {1: "ref"} if 0 in s else {})
    assert got == {0: E.RAW_SIBLING_WHY, 1: "ref"}
    # the Apply's closing pass still knows why seq 1 went
    assert res.ref_hits == {(1, 1): ("x", 5)}


def test_a_mod_refused_only_for_another_mods_left_out_edit_is_written():
    """Mod 1's record goes (seq 1 is always refused); mod 2's seq 2 was
    refused only because of mod 1's seq 0, so all of mod 2's edits to the
    record are written in the end."""
    def rule(s):
        bad = {1: "no"}
        if 0 in s:
            bad[2] = "changed by mod1"
        return bad
    got, _res, calls = _whole(_keys((1, 9), (1, 9), (2, 9), (2, 9)), rule)
    assert got == {0: E.RAW_SIBLING_WHY, 1: "no"}
    assert calls[-1] == [1, 2, 3]


def test_a_dlc_copy_that_refuses_an_edit_takes_the_record_out():
    said = iter([{(1, 0): "dlc"}])      # only the first build holds seq 0
    got, _res, calls = _whole(_keys((1, 9), (1, 9), (1, 8)), lambda s: {},
                              lambda r: next(said, {}))
    assert got == {0: "dlc", 1: E.RAW_SIBLING_WHY}
    assert calls == [[0, 1, 2], [2]]


class _Db:
    """Mods 1, 2, ..., the first with the highest priority."""

    def __init__(self, mods: list[tuple[str, Path]]):
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute(
            "CREATE TABLE mods (id INTEGER PRIMARY KEY, name TEXT, "
            "json_source TEXT, enabled INT, mod_type TEXT, priority INT, "
            "disabled_patches TEXT, custom_values TEXT)")
        for i, (name, src) in enumerate(mods, start=1):
            self.connection.execute(
                "INSERT INTO mods VALUES (?, ?, ?, 1, 'paz', ?, NULL, NULL)",
                (i, name, str(src), 10 - i))


def test_a_record_is_kept_whole_through_the_applys_closing_pass(
        inter, tmp_path, monkeypatch):
    """One Apply through ``expand_format3_into_aggregated``. A byte-patch
    mod's two edits to one interactioninfo record fit when the table is
    first built; one names a key a second mod's add to regioninfo then
    fails to add. The closing pass builds interactioninfo again: that
    edit is refused there, and the mod's other edit to the record goes
    with it, while its edit to another record is written."""
    region = _pair("regioninfo")
    new = 60_123
    monkeypatch.setattr(CAT, "catalog_for", lambda stem, layouts: {
        "interactioninfo": {"_inputKeyMapName": ("regioninfo", "other")},
    }.get(stem, {}))
    monkeypatch.setattr(CAT, "load", lambda layouts: {
        "interactioninfo": {"_inputKeyMapName": ("regioninfo", "other")}})
    lz = _open("interactioninfo", inter)
    names = lz.field_names()
    small = next(n for n in names
                 if n != "_inputKeyMapName"
                 and lz.tree(TAGS).children[names.index(n)].kind == C.INT)
    other = next(r.key for r in lz.table.records if r.key != TAGS)

    def change(key: int, path: str, v: int) -> dict:
        rec = lz.table.record(key)
        n = C.get(lz.tree(key), path)
        at = rec.span[0] + lz.table.frame.key_size + 4 + n.start \
            - lz.tree(key).start
        w = n.end - n.start
        assert inter[0][at:at + w] == n.raw
        return {"offset": at, "original": n.raw.hex(),
                "patched": v.to_bytes(w, "little").hex()}
    changes = [change(TAGS, "_inputKeyMapName", new),
               change(TAGS, small, 1 ^ C.get(lz.tree(TAGS), small).raw[0]),
               change(other, small, 1 ^ C.get(lz.tree(other), small).raw[0])]
    gf = "gamedata/interactioninfo.pabgb"
    old = tmp_path / "old.json"
    old.write_text(json.dumps({
        "name": "Old Patch for game 2.06.1",
        "patches": [{"game_file": gf, "changes": changes}]}),
        encoding="utf-8")
    src = _open("regioninfo", region).table.records[0].key
    f3 = tmp_path / "f3.json"
    f3.write_text(json.dumps({
        "modinfo": {"title": "Adder"}, "format": 3, "format_minor": 1,
        "targets": [{"file": "regioninfo.pabgb", "intents": [
            {"op": "clone_record", "source_key": src, "new_key": new,
             "patches": [{"path": "string_key", "new": "Raw_Region"},
                         {"path": "no_such_field", "new": 1}]}]}]}),
        encoding="utf-8")
    db = _Db([("Old Patch for game 2.06.1", old), ("Adder", f3)])
    tabs = {"interactioninfo.pabgb": inter, "regioninfo.pabgb": region}
    builds: list[str] = []
    real = fa._build_206
    monkeypatch.setattr(fa, "_build_206", lambda t, *a, **k: (
        builds.append(t), real(t, *a, **k))[1])
    agg = {gf: [dict(c, _source_mod_id=1) for c in changes]}
    warns: list[str] = []
    refused: list[dict] = []
    fa.expand_format3_into_aggregated(
        agg, {}, db,
        vanilla_extractor=lambda t: tabs.get(t.rsplit("/", 1)[-1]),
        warnings_out=warns, refused_206_out=refused)
    assert builds.count("interactioninfo.pabgb") == 2, "\n".join(
        [*builds, *warns])
    out = bytearray(inter[0])
    for c in agg.get("interactioninfo.pabgb", []):
        pb = bytes.fromhex(c["patched"])
        out[c["offset"]:c["offset"] + len(pb)] = pb
    want = bytearray(inter[0])
    c = changes[2]
    want[c["offset"]:c["offset"] + len(c["patched"]) // 2] = \
        bytes.fromhex(c["patched"])
    assert bytes(out) == bytes(want), warns
    (mine,) = [r for r in refused if r["mod_id"] == 1]
    assert mine["refused"] == 2 and mine["intents"] == 3
    assert any("which 'Adder' adds" in x for x in mine["reasons"])
    assert any(E.RAW_SIBLING_WHY in x for x in mine["reasons"])


# ── one Apply: a byte patch beside a Format 3 mod ───────────────────────


def _apply(tmp_path, monkeypatch, pair, desc, f3_file="vehicleinfo.pabgb"):
    """A byte patch on Horse's ``_uiMapTextureInfo`` and a Format 3 set of
    the same field, through ``expand_format3_into_aggregated``:
    ``(byte changes, warnings, tables built)``."""
    path = "_uiMapTextureInfo"
    lz = _open("vehicleinfo", _pair("vehicleinfo", "vanilla_b27031466"))
    n = C.get(lz.tree(HORSE), path)
    at = lz.table.record(HORSE).span[0] + lz.table.frame.key_size + 4 \
        + n.start - lz.tree(HORSE).start
    assert lz.table.body[at:at + len(n.raw)] == n.raw
    ch = {"offset": at, "original": n.raw.hex(),
          "patched": (7).to_bytes(len(n.raw), "little").hex()}
    gf = "gamedata/vehicleinfo.pabgb"
    old = tmp_path / "old.json"
    old.write_text(json.dumps({
        "modinfo": {"title": "Old Patch", "description": desc},
        "patches": [{"game_file": gf, "changes": [ch]}]}),
        encoding="utf-8")
    f3 = tmp_path / "f3.json"
    f3.write_text(json.dumps({
        "modinfo": {"title": "Fields"}, "format": 3, "format_minor": 1,
        "targets": [{"file": f3_file, "intents": [
            {"entry": lz.entry_name(HORSE), "key": HORSE, "field": path,
             "op": "set", "new": 9}]}]}), encoding="utf-8")
    db = _Db([("Old Patch", old), ("Fields", f3)])
    builds: list[str] = []
    real = fa._build_206
    monkeypatch.setattr(fa, "_build_206", lambda t, *a, **k: (
        builds.append(t), real(t, *a, **k))[1])
    agg = {gf: [dict(ch, _source_mod_id=1)]}
    warns: list[str] = []
    fa.expand_format3_into_aggregated(
        agg, {}, db, warnings_out=warns,
        vanilla_extractor=lambda t: pair
        if t.rsplit("/", 1)[-1] == "vehicleinfo.pabgb" else None)
    return agg, warns, builds


def test_an_unknown_table_names_the_checked_builds_as_they_are(
        vehicle, tmp_path, monkeypatch):
    """The installed table isn't one CDUMM knows (a game update): the
    byte-patch message lists the builds it was checked on by their own
    numbers, not with the installed game's written over them."""
    from cdumm.engine import format3_206 as F
    body, header = vehicle["base"]
    monkeypatch.setattr(F, "game_label", lambda *_a, **_k: G)
    _agg, warns, _b = _apply(
        tmp_path, monkeypatch, (body[:-1] + bytes([body[-1] ^ 1]), header),
        "for game 2.07.03")
    (mine,) = [w for w in warns if "R-NOTARGET" in w]
    assert "game 2.06.1 (Steam build 27031466)" in mine
    assert "game 2.06 (Steam build 26949954)" in mine
    assert "2.07.03.1" not in mine


@pytest.mark.parametrize("desc, written", [
    ("Made for game 2.06.1.", True),
    ("Made for game 2.06. Not compatible with game 2.06.1 yet.", False),
    ("Made for game 2.06. Will be updated for patch 2.06.1 soon.", False),
    ("patch 2.06.1: new offsets. patch 2.05: first version.", False),
])
def test_a_small_patch_is_written_only_when_one_version_is_named(
        vehicle, tmp_path, monkeypatch, desc, written):
    _agg, warns, _b = _apply(tmp_path, monkeypatch, vehicle["base"], desc)
    refused = [w for w in warns if "[R-EVIDENCE]" in w]
    assert bool(refused) is not written, warns


@pytest.mark.parametrize("f3_file", ["vehicleinfo.pabgb",
                                     "gamedata/vehicleinfo.pabgb"])
def test_a_table_named_with_its_folder_is_built_once(
        vehicle, tmp_path, monkeypatch, f3_file):
    """"gamedata/x.pabgb" and "x.pabgb" are one table: the byte patch
    and the Format 3 mod over it are checked against each other."""
    agg, warns, builds = _apply(tmp_path, monkeypatch, vehicle["base"],
                                "for game 2.06.1", f3_file)
    assert set(builds) == {"vehicleinfo.pabgb"}
    assert set(agg) == {"vehicleinfo.pabgb"}
    assert any("'Fields' overrides 'Old Patch' on Horse." in w
               for w in warns), warns
