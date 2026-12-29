"""DMM's names for the lines of a dialog (aidialogstringinfo), on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import lz4.block
import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy

from .test_character_names_207_game import (
    field,
    in_every_language,
    leaves,
    ok,
    one,
)
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, lazies, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STEM = "aidialogstringinfo"


def voices() -> set[int]:
    return {e.key for e in C.parse_header_206(
        *reversed(table("dialogvoiceinfo"))).entries}


def line(voice: int, **over) -> dict:
    out = {"inner_key": voice, "condition_keys": [], "flag": 0,
           "lookup": 123456, "text": {"category": 0, "index": 0,
                                      "default": ""}}
    out.update(over)
    return out


def dialog(t, key: int) -> list[dict]:
    return leaves(field(t, key, "_aiDialogTextList"))


def test_a_line_names_its_voice_again():
    lz, _why = open_lazy(STEM, *table(STEM))
    known, n = voices(), 0
    for r in lz.table.records:
        for v in dialog(lz.table, r.key):
            assert v["m0"] in known or v["m0"] == 0
            for x in v["m1"]:
                n += 1
                assert x["m0"]["m0"] == v["m0"] and x["m0"]["m2"] == 0
    assert n > 20000


def talk(key: int, entries: list) -> list[dict]:
    """A new dialog made from ``key``'s with ``entries`` as its lines."""
    return [{"op": "clone_record", "source_key": key, "new_key": 1950001,
             "patches": [{"path": "string_key", "new": "My_Talk"},
                         {"path": "dialog_map", "new": entries}]}]


def source() -> int:
    lz, _why = open_lazy(STEM, *table(STEM))
    return next(r.key for r in lz.table.records if dialog(lz.table, r.key))


def build_talk(key: int, entries: list, **kw):
    """On the base table alone: one of our macOS copies has a damaged DLC
    table."""
    return E.build_table_207(
        f"{STEM}.pabgb", *table(STEM), batch(talk(key, entries)),
        game="game 2.07.03", **kw)


def test_a_new_dialog():
    a, b = sorted(voices())[:2]
    given = [{"outer_key": v, "localized_entries": [
        line(v), line(v, lookup=99)]} for v in (a, b)]
    known = voices()

    def live(stem: str, k: int) -> bool:
        return stem != "dialogvoiceinfo" or k in known
    res = build_talk(source(), given, live_in=live)
    assert not res.refused, res.refused
    lz, _why = open_lazy(STEM, *table(STEM))
    got = dialog(C.frame_table(res.new_body, res.new_header, lz.table.fields,
                               lz.table.frame.key_size, table=STEM), 1950001)
    assert [v["m0"] for v in got] == [a, b]
    assert [[x["m0"]["m3"] for x in v["m1"]] for v in got] == [
        [123456, 99]] * 2
    assert {x["m0"]["m0"] for x in got[1]["m1"]} == {b}


@pytest.mark.parametrize(("over", "says"), [
    ({"inner_key": 65000}, "a line of voice 65000 (inner_key)"),
    ({"flag": 1}, "flag can only be 0, not 1"),
    ({"lookup": None}, ""),
])
def test_a_line_that_cannot_be(over, says):
    v = sorted(voices())[1]
    res = build_talk(source(), [{
        "outer_key": v, "localized_entries": [line(v, **over)]}])
    assert res.refused and says in res.refused[0][1], res.refused
    missing = line(v)
    del missing["lookup"]
    res = build_talk(source(), [{
        "outer_key": v, "localized_entries": [missing]}])
    assert "missing: m0.m3" in res.refused[0][1]


def test_a_voice_that_does_not_exist():
    known, v = voices(), sorted(voices())[1]
    assert 65001 not in known
    for bad in (65001, 65001.0):
        res = build_talk(source(), [{
            "outer_key": bad, "localized_entries": [line(bad)]}],
            live_in=lambda stem, k: stem != "dialogvoiceinfo" or k in known)
        assert "outer_key is a key of dialogvoiceinfo" in res.refused[0][1]
    assert not build_talk(source(), [{
        "outer_key": v, "localized_entries": [line(v)]}]).refused


def test_a_voice_is_listed_once():
    lz, _why = open_lazy(STEM, *table(STEM))
    for r in lz.table.records:
        had = [v["m0"] for v in dialog(lz.table, r.key)]
        assert len(set(had)) == len(had)
    key = source()
    v = dialog(lz.table, key)[0]["m0"]
    new = {"outer_key": v, "localized_entries": [line(v)]}
    for it in (one(key, "dialog_map", [new, new]),
               {"op": "list_append", "key": key, "field": "dialog_map",
                "new": new},
               {"op": "list_union", "key": key, "field": "dialog_map",
                "new": [new]}):
        res = E.build_table_207(f"{STEM}.pabgb", *table(STEM), batch([it]),
                                game="game 2.07.03")
        assert res.refused, it
        assert f"list voice {v} (outer_key) a second time" in \
            res.refused[0][1]
    # more lines for a voice that is there
    res = E.build_table_207(f"{STEM}.pabgb", *table(STEM), batch([{
        "op": "list_append", "key": key, "new": line(v),
        "field": "dialog_map[0].localized_entries"}]), game="game 2.07.03")
    assert not res.refused and res.changes


@pytest.mark.parametrize("text", [
    "Hello", {"category": 0, "index": 0, "default": "Hello"}])
def test_a_line_cannot_carry_words_without_an_index(text):
    v = sorted(voices())[1]
    res = build_talk(source(), [{
        "outer_key": v, "localized_entries": [line(v, text=text)]}])
    assert res.refused and 'says "no text"' in res.refused[0][1]
    assert not build_talk(source(), [{
        "outer_key": v, "localized_entries": [line(v, text="")]}]).refused


def test_a_dialog_changed_in_both_copies():
    try:
        base, dlc = lazies(STEM)
    except lz4.block.LZ4BlockError:
        pytest.skip("this copy's DLC table is damaged")
    key = next(r.key for r in base.table.records if dlc.table.has(r.key)
               and dialog(base.table, r.key))
    v = sorted(voices())[1]
    for t in ok(STEM, [one(key, "dialog_map", [{
            "outer_key": v, "localized_entries": [line(v)]}])]):
        got, = dialog(t, key)
        assert got["m0"] == v and got["m1"][0]["m0"]["m3"] == 123456


def test_a_voice_listed_twice_is_said_in_every_language():
    key = source()
    v = dialog(open_lazy(STEM, *table(STEM))[0].table, key)[0]["m0"]
    res = E.build_table_207(f"{STEM}.pabgb", *table(STEM), batch([{
        "op": "list_append", "key": key, "field": "dialog_map",
        "new": {"outer_key": v, "localized_entries": [line(v)]}}]),
        game="game 2.07.03")
    in_every_language(res.refused[0][1], "said.f3_voice_twice", n=v)
