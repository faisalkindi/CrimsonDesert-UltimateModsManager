"""Two mods that give one value of a data table: the one with the higher
priority wins, also when it names the value it was made for (``old``,
which every byte patch on a table has), as long as that is the game's own.

The tables are real game 2.06 bytes under ``tests/fixtures``.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import format3_apply as fa
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_lazy_206 as L
from cdumm.engine.format3_handler import Format3Intent

from .test_bytepatch_engine_rules_207 import (
    HORSE,
    TAGS,
    G,
    _batch,
    _Db,
    _dlc_differs,
    _open,
    _pair,
    _raw,
    _value,
)

STEM, PATH = "vehicleinfo", "_uiMapTextureInfo"
KIDS, CHILDREN = 1000350, "_childInteractionInfoList"


@pytest.fixture(scope="module")
def base():
    return _pair(STEM, "vanilla_b27031466")


@pytest.fixture(scope="module")
def inter():
    return _pair("interactioninfo")


def games(pair, stem: str, key: int, path: str) -> int:
    return C.get(_open(stem, pair).tree(key), path).value


def plain(new, *, key: int = HORSE, path: str = PATH, op: str = "set", **kw
          ) -> Format3Intent:
    return Format3Intent("", key, path, op, new, **kw)


def build(pair, *mods, stem: str = STEM) -> E.TableResult:
    return E.build_table_207(f"{stem}.pabgb", *pair, _batch(*mods), game=G)


def now(pair, res, *, stem: str = STEM, key: int = HORSE, path: str = PATH
        ) -> int:
    return int.from_bytes(_value(pair, stem, res, key, path), "little")


# ── who wins ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("lower", ["bytes", "field", "guarded field"])
@pytest.mark.parametrize("higher", ["bytes", "field", "guarded field"])
def test_the_higher_mod_wins_whatever_kind_the_two_are(base, lower, higher):
    was = games(base, STEM, HORSE, PATH)

    def mod(kind: str, v: int) -> list[Format3Intent]:
        return [_raw(base, STEM, HORSE, PATH, v) if kind == "bytes" else
                plain(v, old=was if kind == "guarded field" else None)]
    res = build(base, mod(lower, 7), mod(higher, 9))
    assert not res.refused, res.refused
    assert now(base, res) == 9
    said, = [n for n in res.notes if "overrides" in n]
    assert "'mod2' overrides 'mod1' on Horse." in said and "7" in said


def test_the_highest_of_three_wins(base):
    res = build(base, *([_raw(base, STEM, HORSE, PATH, v)]
                        for v in (7, 8, 9)))
    assert not res.refused, res.refused
    assert now(base, res) == 9


def test_all_of_the_higher_mods_record_is_written(base):
    """The byte patches of one mod to a record go together: the lower mod
    on one of them took the others away too."""
    other = "_showCountOnUI"
    v = games(base, STEM, HORSE, other) ^ 1
    items = _batch([_raw(base, STEM, HORSE, PATH, 7)],
                   [_raw(base, STEM, HORSE, PATH, 9),
                    _raw(base, STEM, HORSE, other, v)])
    b = {"vanilla": base, "items": items,
         "mods": {1: ["mod1", 1], 2: ["mod2", 2]},
         "bytepatch": {id(bi.intent) for bi in items}}
    res = fa._build_206(f"{STEM}.pabgb", b, None)
    assert not res.refused, res.refused
    assert (now(base, res), now(base, res, path=other)) == (9, v)


# ── what is still refused ───────────────────────────────────────────────


@pytest.mark.parametrize("raw", [True, False])
def test_a_mod_made_for_another_value_is_still_refused(base, raw):
    """The game holds another value than the mod says, so the mod was made
    for another version: the lower mod's value stays."""
    was = games(base, STEM, HORSE, PATH)
    it = _raw(base, STEM, HORSE, PATH, 9) if raw else plain(9, old=was)
    wrong = {"$raw": "0d0c0b0a"} if raw else was + 5
    it = dataclasses.replace(it, old=wrong)
    res = build(base, [plain(7)], [it])
    (bi, why), = res.refused
    assert bi.mod_name == "mod2"
    assert now(base, res) == 7
    # it is the game's value the mod doesn't fit, not the lower mod's
    assert "(the mod was made for other values)" in why
    assert "earlier mod" not in why
    assert (was.to_bytes(4, "little").hex() if raw else f"found {was} ") \
        in why


def test_a_mod_that_contradicts_itself_is_still_refused(base):
    """One mod's second change to a value says what the first one left."""
    was = games(base, STEM, HORSE, PATH)
    first, again, on = plain(7, old=was), plain(9, old=was), plain(9, old=7)
    for lower in ([], [plain(5)]):
        res = build(base, lower, [first, again])
        assert [bi.intent for bi, _w in res.refused] == [again]
        assert now(base, res) == 7
        res = build(base, lower, [first, on])
        assert not res.refused, res.refused
        assert now(base, res) == 9
    # nor does it matter that another mod changed something else of it
    more = plain(1, op="add")
    for lower in ([], [plain(1, path="_showCountOnUI")], [plain(5)]):
        res = build(base, lower, [more, again])
        assert [bi.intent for bi, _w in res.refused] == [again]


def test_a_record_a_mod_adds_is_as_that_mod_gives_it(base):
    """What the copied record holds isn't what the new one does."""
    was = games(base, STEM, HORSE, PATH)
    new = Format3Intent("", 0, "", "clone_record", None, clone={
        "source_key": HORSE, "new_key": 9001, "new_name": "Second_Horse",
        "patches": [{"field": PATH, "new": 7}]})
    res = build(base, [new], [plain(9, key=9001, old=was)])
    (_bi, why), = res.refused
    assert why.startswith(f"expected {was} here, found 7 (")
    assert now(base, res, key=9001) == 7
    res = build(base, [new], [plain(9, key=9001, old=7)])
    assert not res.refused, res.refused
    assert now(base, res, key=9001) == 9


def test_an_element_the_lower_mod_took_out_or_made_anew(inter):
    """The value isn't the game's any more: there is nothing the patch was
    made for."""
    it = _raw(inter, "interactioninfo", TAGS, "_interactionTag[0]", 9)
    for lower in (plain(None, key=TAGS, path="_interactionTag",
                        op="list_remove", index=0),
                  plain([1, 2], key=TAGS, path="_interactionTag")):
        res = build(inter, [lower], [it], stem="interactioninfo")
        assert [bi.mod_name for bi, _w in res.refused] == ["mod2"]


# ── lists ───────────────────────────────────────────────────────────────


def test_a_whole_list_given_with_the_games_own_list(inter):
    tree = _open("interactioninfo", inter).tree(TAGS)
    was = C.to_py(C.get(tree, "_interactionTag"))
    kw = {"key": TAGS, "path": "_interactionTag"}
    lower = plain(5, op="list_append", **kw)
    for old, taken in ((was, True), ([*was, 1], False)):
        res = build(inter, [lower], [plain([3, 4], old=old, **kw)],
                    stem="interactioninfo")
        assert bool(res.refused) is not taken, res.refused
        got = C.frame_table(res.new_body, res.new_header, _open(
            "interactioninfo", inter).table.fields, 4, table="chk")
        assert C.to_py(C.get(got.tree(TAGS), "_interactionTag")) == (
            [3, 4] if taken else [*was, 5])
    # one mod's own change to the list isn't another mod's
    res = build(inter, [lower, plain([3, 4], old=was, **kw)],
                stem="interactioninfo")
    assert len(res.refused) == 1


# ── the DLC's copy ──────────────────────────────────────────────────────


def test_a_dlc_copy_gets_the_higher_mods_value_too(base):
    dlc = _pair(f"{STEM}.dlc_01", "vanilla_b27031466")
    res = build(base, [_raw(base, STEM, HORSE, PATH, 7)],
                [_raw(base, STEM, HORSE, PATH, 9)])
    lz, why = L.open_lazy_dlc(STEM, "dlc_01", *dlc, *base)
    assert lz is not None, why
    nb, nh, touched, _n, refusals = E.replay_on(lz, res.ops, G)
    assert not refusals and touched == {HORSE}
    got = C.frame_table(nb, nh, lz.table.fields, lz.table.frame.key_size,
                        table="chk")
    assert C.get(got.tree(HORSE), PATH).value == 9


def test_a_dlc_copy_with_a_value_of_its_own_still_refuses(
        base, monkeypatch):
    """The lower mod's value in the copy doesn't hide that the copy never
    held the one the byte patch was made for."""
    body, header = _pair(f"{STEM}.dlc_01", "vanilla_b27031466")
    res = build(base, [plain(7)], [_raw(base, STEM, HORSE, PATH, 9)])
    was = games(base, STEM, HORSE, PATH)
    _dlc_differs(monkeypatch, HORSE, PATH)
    lz, _why = L.open_lazy_dlc(STEM, "dlc_01", body, header, *base)
    refusal, = E.replay_on(lz, res.ops, G)[4]
    here, there = (v.to_bytes(4, "little").hex() for v in (was, was ^ 1))
    assert f"expected the bytes {here} here, and the game has {there}" in \
        refusal


# ── one Apply ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("names", [("Low Mod", "High Mod"),
                                   ("Same Mod", "Same Mod")])
def test_two_json_patches_on_one_spot_through_the_apply(
        base, tmp_path, names):
    """Two byte-patch mods as a player has them: the one further up the
    list (with the lower priority number, here the second) wins and
    nothing is refused."""
    lz = _open(STEM, base)
    n = C.get(lz.tree(HORSE), PATH)
    at = lz.table.record(HORSE).span[0] + lz.table.frame.key_size + 4 \
        + n.start - lz.tree(HORSE).start
    gf = f"gamedata/{STEM}.pabgb"
    mods, agg = [], {gf: []}
    for i, (name, v) in enumerate(zip(names, (7, 9), strict=True), start=1):
        ch = {"offset": at, "original": n.raw.hex(),
              "patched": v.to_bytes(len(n.raw), "little").hex()}
        src = tmp_path / f"{i}.json"
        src.write_text(json.dumps({
            "modinfo": {"title": name, "description": "for game 2.06.1"},
            "patches": [{"game_file": gf, "changes": [ch]}]}),
            encoding="utf-8")
        mods.append((name, src))
        agg[gf].append(dict(ch, _source_mod_id=i))
    warns: list[str] = []
    refused: list[dict] = []
    fa.expand_format3_into_aggregated(
        agg, {}, _Db(mods), warnings_out=warns, refused_206_out=refused,
        vanilla_extractor=lambda t: base
        if t.rsplit("/", 1)[-1] == f"{STEM}.pabgb" else None)
    assert not refused, refused
    out = bytearray(base[0])
    for c in agg[f"{STEM}.pabgb"]:
        pb = bytes.fromhex(c["patched"])
        out[c["offset"]:c["offset"] + len(pb)] = pb
    assert int.from_bytes(out[at:at + len(n.raw)], "little") == 9, warns
    assert any(f"'{names[1]}' overrides '{names[0]}'" in w for w in warns)
