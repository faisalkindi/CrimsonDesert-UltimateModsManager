"""Format 3 strings (localizationstring_<lang>.paloc targets) on game 2.07's
per-language string tables (paloc_strings_207).

Synthetic tables cover the routing rules; the gated tests read the real
string groups (0019-0033) under ``$CDUMM_GAME_DIR`` and skip without them.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import paloc_strings_207 as S
from cdumm.engine.format3_handler import Format3Intent, validate_intents
from cdumm.engine.paloc_handler import (
    PalocEntry,
    PalocFile,
    parse_paloc_file,
    serialize_paloc_file,
)


def _pf(records) -> PalocFile:
    """A 2.07 container of ``records`` (tag, key, text), parsed."""
    fresh = PalocFile([PalocEntry(t, 0, k, v) for t, k, v in records],
                      b"", b"")
    return parse_paloc_file(serialize_paloc_file(fresh))


def _entry(name: str):
    return SimpleNamespace(path=f"gamedata/{name}", paz_index=0,
                           compression_type=0, flags=0, offset=0,
                           comp_size=1, orig_size=1)


#: item names (tag 7, numeric keys), characters (tag 3), dialog (text keys)
_TABLES = {
    "item.paloc": [(7, "100", "Sword"), (7, "200", "Shield"),
                   (7, "900", "Helm")],
    "character.paloc": [(3, "150", "Kliff"), (3, "250", "Oongka")],
    "questdialog.paloc": [(38, "q_b", "Hello"), (38, "q_a", "Bye")],
}


def _loader(per_group=None, fail=()):
    """``load`` for build_string_tables: the same synthetic tables in every
    group, or ``per_group[group]`` texts where given."""
    def load(_root, group):
        if group in fail:
            raise OSError("cannot read")
        tables = per_group.get(group, _TABLES) if per_group else _TABLES
        return [S._table(_entry(n), _pf(r), True) for n, r in tables.items()]
    return load


def _it(entry, new, *, op="new_record", key=7, field="value"):
    return Format3Intent(entry=entry, key=key, field=field, op=op, new=new,
                         old=None, match=None, clone=None)


def _edits(pairs, mod_id=1, name="Mod A", prio=5):
    edits, bad = S.edits_from_targets(mod_id, name, prio, pairs)
    assert not bad, bad
    return edits


def _built(res, group, name="item.paloc"):
    for data, meta in res.entries:
        if meta["pamt_dir"] == group and meta["entry_path"] == \
                f"gamedata/{name}":
            return data, meta
    return None


def _recs(data):
    return [(r.tag, r.key, r.value) for r in parse_paloc_file(data).entries]


# ── routing ─────────────────────────────────────────────────────────────

def test_a_new_string_goes_to_the_table_of_its_category_in_key_order():
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc",
                            [_it("550", "Cloth Armor")])]),
        groups=["0020"], load=_loader())
    assert not res.refused
    data, meta = _built(res, "0020")
    assert _recs(data) == [(7, "100", "Sword"), (7, "200", "Shield"),
                           (7, "550", "Cloth Armor"), (7, "900", "Helm")]
    assert meta["encrypted"] is True and meta["format3_strings"]
    assert meta["pamt_dir"] == "0020" and meta["mod_name"] == "Mod A"
    # only the table that changed is written
    assert [m["entry_path"] for _d, m in res.entries] == ["gamedata/item.paloc"]
    assert res.added == 1 and res.written == {1: 1}


def test_a_new_text_key_is_appended_to_a_text_keyed_table():
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc",
                            [_it("q_c", "Again", key=38)])]),
        groups=["0020"], load=_loader())
    data, _m = _built(res, "0020", "questdialog.paloc")
    assert _recs(data)[-1] == (38, "q_c", "Again")


def test_an_existing_string_is_set_where_it_is():
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc", [
            _it("250", "Oongka the Bold", op="set", key=0),
            _it("100", "Long Sword")])]),       # new_record of an item key
        groups=["0020"], load=_loader())
    assert not res.refused
    assert (3, "250", "Oongka the Bold") in _recs(
        _built(res, "0020", "character.paloc")[0])
    assert (7, "100", "Long Sword") in _recs(_built(res, "0020")[0])
    assert res.replaced == 2 and res.added == 0


@pytest.mark.parametrize("intent, why", [
    (_it("555", "x", key=99), "no English string table holds category 99"),
    (_it("150", "x", key=7), "already a string of the English character.paloc"),
    (_it("777", "x", op="set", key=0), "no English string has key 777"),
    (_it("abc", "x", key=7), "keys its strings by number"),
])
def test_what_cant_be_placed_is_refused_with_the_reason(intent, why):
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc", [intent])]),
        groups=["0020"], load=_loader())
    (_ed, got), = res.refused
    assert why in got
    assert not res.entries and not res.written


@pytest.mark.parametrize("target, intent, why", [
    ("localizationstring_xx.paloc", _it("1", "x"), "names no language"),
    ("item.paloc", _it("1", "x"), "names no language"),
    ("localizationstring_eng.paloc", _it("1", "x", op="delete_record"),
     "isn't one CDUMM applies"),
    ("localizationstring_eng.paloc", _it("1", 5), "not text"),
    ("localizationstring_eng.paloc", _it("1", "x", key=0),
     "needs its category as 'key'"),
    ("localizationstring_eng.paloc", _it("", "x"), "needs its key"),
    ("localizationstring_eng.paloc", _it(str(1 << 64), "x"), "u64"),
    ("localizationstring_eng.paloc", _it("1", "x", field="name"),
     "one field, 'value'"),
])
def test_a_shape_cdumm_cant_apply_is_refused_at_import(target, intent, why):
    v = validate_intents(target, [intent])
    assert not v.supported
    (_i, got), = v.skipped
    assert why in got


def test_the_string_add_form_is_supported_at_import():
    v = validate_intents("localizationstring_spa-mx.paloc",
                         [_it("3700000000000000000", "Cloth Armor")])
    assert v.supported and not v.skipped
    v = validate_intents(
        "gamedata/stringtable/binary__/zho-tw/item.paloc",
        [_it("3700000000000000000", "Cloth Armor")])
    assert v.supported and not v.skipped


def test_a_target_naming_a_table_limits_the_string_to_it():
    res = S.build_string_tables(
        Path("."), _edits([("gamedata/stringtable/binary__/eng/item.paloc",
                            [_it("150", "x", op="set", key=0)])]),
        groups=["0020"], load=_loader())
    (_ed, why), = res.refused
    assert "no English string has key 150" in why


# ── languages, mods, other tables ──────────────────────────────────────

def test_each_language_takes_its_own_text_and_the_rest_take_english():
    res = S.build_string_tables(
        Path("."), _edits([
            ("localizationstring_eng.paloc", [_it("550", "Cloth Armor")]),
            ("localizationstring_kor.paloc", [_it("550", "천 갑옷")])]),
        groups=["0019", "0020", "0026"], load=_loader())
    assert (7, "550", "천 갑옷") in _recs(_built(res, "0019")[0])
    assert (7, "550", "Cloth Armor") in _recs(_built(res, "0020")[0])
    assert (7, "550", "Cloth Armor") in _recs(_built(res, "0026")[0])
    assert res.notes == [("Mod A gives no text of their own for some of its "
                          "strings in French (1); its English text is "
                          "used there")]
    assert res.written == {1: 2}


def test_a_string_missing_from_one_language_takes_the_english_text():
    res = S.build_string_tables(
        Path("."), _edits([
            ("localizationstring_eng.paloc", [_it("550", "Cloth Armor"),
                                              _it("560", "Cloth Boots")]),
            ("localizationstring_kor.paloc", [_it("550", "천 갑옷")])]),
        groups=["0019"], load=_loader())
    recs = _recs(_built(res, "0019")[0])
    assert (7, "550", "천 갑옷") in recs and (7, "560", "Cloth Boots") in recs
    assert "in Korean (1); its English text is used there" in res.notes[0]


def test_the_later_mod_wins_a_string_both_give():
    edits = _edits([("localizationstring_eng.paloc",
                     [_it("550", "Low")])], 1, "Low", 9)
    edits += _edits([("localizationstring_eng.paloc",
                      [_it("550", "High")])], 2, "High", 1)
    res = S.build_string_tables(Path("."), edits, groups=["0020"],
                                load=_loader())
    data, meta = _built(res, "0020")
    assert [r for r in _recs(data) if r[1] == "550"] == [(7, "550", "High")]
    assert meta["mods"] == ["Low", "High"] and meta["priority"] == 1


def test_two_mods_with_different_words_for_one_new_string_are_named():
    """One of the two loses its words, which nobody was told."""
    def build(low, high):
        edits = []
        for i, (name, text) in enumerate((("Low", low), ("High", high))):
            edits += _edits([("localizationstring_eng.paloc",
                              [_it("550", text), _it("100", text, op="set")])],
                            i + 1, name, 9 - i)
        return S.build_string_tables(Path("."), edits, load=_loader(),
                                     groups=["0019", "0020"]).notes
    (note,) = [n for n in build("Mask", "Hood") if "both use" in n]
    assert "'Low' and 'High' both use the new string 550" in note
    assert "'Mask'" in note and "'Hood'" in note
    assert not [n for n in build("Mask", "Mask") if "both use" in n]


@pytest.mark.parametrize("half", ["\ud800", "a\udc00b"])
def test_half_a_character_costs_only_its_own_string(tmp_path, monkeypatch,
                                                    half):
    """JSON can hold one (``"\\ud800"``); no string table can, and writing
    it lost every mod's strings."""
    import json
    js = tmp_path / "strings.json"
    js.write_text(json.dumps({"format": 3, "targets": [{
        "file": "localizationstring_eng.paloc", "intents": [
            {"op": "new_record", "entry": e, "key": 7, "field": "value",
             "new": t} for e, t in (("550", half), ("560", "Boots"),
                                    (half, "x"))]}]}), encoding="utf-8")
    db = SimpleNamespace(connection=SimpleNamespace(
        execute=lambda *a, **k: SimpleNamespace(
            fetchall=lambda: [(4, "Strings", str(js), 3)])))
    monkeypatch.setattr(S, "has_string_tables", lambda r: True)
    monkeypatch.setattr(S, "load_group", _loader())
    (tmp_path / "0020").mkdir()
    for name in ("0.pamt", "0.paz"):
        (tmp_path / "0020" / name).write_bytes(b"")
    out, msgs = S.apply_format3_strings(db, tmp_path, [])
    (data, _meta), = out
    assert (7, "560", "Boots") in _recs(data) and len(_recs(data)) == 4
    assert "'Strings': 2 of 3 text(s)" in msgs[0]
    assert "half of a character (U+D" in msgs[0]
    msgs[0].encode("utf-8")
    # the import says it too
    ok, bad = S.classify("localizationstring_eng.paloc",
                         [_it("550", half), _it("560", "Boots")])
    assert len(ok) == 1 and "half of a character" in bad[0][1]


def test_a_text_left_out_in_every_language_counts_once(tmp_path,
                                                       monkeypatch):
    js = tmp_path / "strings.json"
    js.write_text('{"format": 3, "targets": [{"file": '
                  '"localizationstring_eng.paloc", "intents": [{"op": '
                  '"set", "entry": "77", "field": "value", "new": "a"}, '
                  '{"op": "new_record", "entry": "550", "key": 7, "field": '
                  '"value", "new": "b"}]}]}', encoding="utf-8")
    db = SimpleNamespace(connection=SimpleNamespace(
        execute=lambda *a, **k: SimpleNamespace(
            fetchall=lambda: [(4, "Strings", str(js), 3)])))
    monkeypatch.setattr(S, "has_string_tables", lambda r: True)
    monkeypatch.setattr(S, "load_group", _loader())
    for g in ("0019", "0020", "0026"):
        (tmp_path / g).mkdir()
        for name in ("0.pamt", "0.paz"):
            (tmp_path / g / name).write_bytes(b"")
    out, msgs = S.apply_format3_strings(db, tmp_path, [])
    assert len(out) == 3
    assert "'Strings': 1 of 2 text(s)" in msgs[0]


def test_a_group_that_cant_be_read_refuses_its_strings_only():
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc",
                            [_it("550", "x")])]),
        groups=["0019", "0020"], load=_loader(fail={"0019"}))
    (_ed, why), = res.refused
    assert why.startswith("the game's Korean text can't be read, because "
                          "0019/0.paz is")
    assert _built(res, "0020") and not _built(res, "0019")


def test_strings_are_added_to_a_table_another_mod_replaces():
    other = serialize_paloc_file(_pf([(7, "100", "Translated Sword"),
                                      (7, "200", "Translated Shield")]))
    res = S.build_string_tables(
        Path("."), _edits([("localizationstring_eng.paloc",
                            [_it("120", "Cloth Armor")])]),
        groups=["0020"], load=_loader(),
        base_for=lambda g, p: other if p == "gamedata/item.paloc" else None)
    assert _recs(_built(res, "0020")[0]) == [
        (7, "100", "Translated Sword"), (7, "120", "Cloth Armor"),
        (7, "200", "Translated Shield")]


def test_the_apply_pass_takes_over_the_replaced_entry_and_names_both(
        tmp_path, monkeypatch):
    js = tmp_path / "strings.json"
    js.write_text('{"format": 3, "targets": [{"file": '
                  '"localizationstring_eng.paloc", "intents": [{"op": '
                  '"new_record", "entry": "550", "key": 7, "field": "value",'
                  ' "new": "Cloth Armor"}]}]}', encoding="utf-8")
    db = SimpleNamespace(connection=SimpleNamespace(
        execute=lambda *a, **k: SimpleNamespace(
            fetchall=lambda: [(4, "Strings", str(js), 3)])))
    monkeypatch.setattr(S, "has_string_tables", lambda r: True)
    monkeypatch.setattr(S, "load_group", _loader())
    monkeypatch.setattr(S, "GROUP_TO_PALOC_SUFFIX", {"0020": "eng"})
    (tmp_path / "0020").mkdir()
    (tmp_path / "0020" / "0.pamt").write_bytes(b"")
    (tmp_path / "0020" / "0.paz").write_bytes(b"")
    other = serialize_paloc_file(_pf([(7, "100", "Translated Sword")]))
    keep = (b"x", {"pamt_dir": "0008", "entry_path": "gamedata/a.pabgb"})
    entries = [keep, (other, {"pamt_dir": "0020",
                              "entry_path": "gamedata/item.paloc",
                              "mod_name": "Translation"})]
    out, msgs = S.apply_format3_strings(db, tmp_path, entries)
    assert out[0] == keep and len(out) == 2
    data, meta = out[1]
    assert _recs(data) == [(7, "100", "Translated Sword"),
                           (7, "550", "Cloth Armor")]
    assert meta["mods"] == ["Strings", "Translation"]
    assert any("added to the table Translation replaces" in m for m in msgs)


def test_without_per_language_tables_the_strings_are_refused_with_why(
        tmp_path):
    js = tmp_path / "strings.json"
    js.write_text('{"format": 3, "targets": [{"file": '
                  '"localizationstring_eng.paloc", "intents": [{"op": '
                  '"new_record", "entry": "550", "key": 7, "field": "value",'
                  ' "new": "Cloth Armor"}]}]}', encoding="utf-8")
    db = SimpleNamespace(connection=SimpleNamespace(
        execute=lambda *a, **k: SimpleNamespace(
            fetchall=lambda: [(4, "Strings", str(js), 3)])))
    out, msgs = S.apply_format3_strings(db, tmp_path, [])
    assert out == []
    (m,) = msgs
    assert "Format 3 mod 'Strings'" in m
    assert "this install doesn't have them" in m
    assert "the 1 string(s)" in m


def test_the_data_table_pass_leaves_string_targets_to_the_string_pass():
    import tempfile

    from cdumm.engine.format3_apply import expand_format3_into_aggregated
    with tempfile.TemporaryDirectory() as d:
        js = Path(d) / "s.json"
        js.write_text('{"format": 3, "targets": [{"file": '
                      '"localizationstring_eng.paloc", "intents": [{"op": '
                      '"new_record", "entry": "550", "key": 7, "field": '
                      '"value", "new": "x"}]}]}', encoding="utf-8")
        db = SimpleNamespace(connection=SimpleNamespace(
            execute=lambda *a, **k: SimpleNamespace(
                fetchall=lambda: [(1, "S", str(js), 0)])))
        agg, warns = {}, []
        expand_format3_into_aggregated(agg, {}, db, lambda t: None,
                                       warnings_out=warns)
    assert agg == {} and warns == []


# ── the real game (gated) ──────────────────────────────────────────────

def _game() -> Path:
    gd = os.environ.get("CDUMM_GAME_DIR")
    if not gd or not (Path(gd) / "0020" / "0.paz").is_file() \
            or not S.has_string_tables(Path(gd)):
        pytest.skip("set $CDUMM_GAME_DIR to a game 2.07 install or copy whose "
                    "0019-0033 string groups have their .paz")
    return Path(gd)


def test_every_table_carries_one_category_of_its_own():
    """The routing rule, on the game: in every language each table's
    records share one tag and no two tables share a tag (2.07.03: 45
    tables, 45 tags, the same in all 15 groups)."""
    gd = _game()
    first = None
    for g in sorted(S.GROUP_TO_PALOC_SUFFIX):
        if not (gd / g / "0.pamt").is_file():
            continue
        tags = {t.name: t.tags for t in S.load_group(gd, g)}
        assert all(len(t) == 1 for t in tags.values()), g
        assert len({next(iter(t)) for t in tags.values()}) == len(tags), g
        first = first or tags
        assert tags == first, g
    assert first["item.paloc"] == frozenset({7})


def test_npc_wardrobe_style_item_names_land_in_every_language():
    from cdumm.engine.runtime_apply import plan_runtime_entries
    gd = _game()
    strings = [_it("3700000000000000000", "Cloth Armor"),
               _it("3700000000000000001", "")]
    res = S.build_string_tables(
        gd, _edits([("localizationstring_eng.paloc", strings),
                    ("localizationstring_kor.paloc",
                     [_it("3700000000000000000", "천 갑옷")])]))
    assert not res.refused
    groups = {m["pamt_dir"] for _d, m in res.entries}
    assert groups == {g for g in S.GROUP_TO_PALOC_SUFFIX
                      if (gd / g / "0.pamt").is_file()}
    assert {m["entry_path"] for _d, m in res.entries} == {
        "gamedata/item.paloc"}
    for data, meta in res.entries:
        van = next(t for t in S.load_group(gd, meta["pamt_dir"])
                   if t.name == "item.paloc")
        got = parse_paloc_file(data)
        recs = {r.key: (r.tag, r.value) for r in got.entries}
        want = "천 갑옷" if meta["pamt_dir"] == "0019" else "Cloth Armor"
        assert recs["3700000000000000000"] == (7, want)
        # no Korean text of its own: the English one
        assert recs["3700000000000000001"] == (7, "")
        assert len(recs) == len(van.pf.entries) + 2
        assert all(recs[r.key] == (r.tag, r.value) for r in van.pf.entries)
        keys = [int(r.key) for r in got.entries]
        assert keys == sorted(keys)
        assert meta["encrypted"] is True
    planned = plan_runtime_entries(gd, list(res.entries))
    paths = {p.game_path for p in planned}
    assert "gamedata/stringtable/binary__/eng/item.paloc" in paths
    assert "gamedata/stringtable/binary__/kor/item.paloc" in paths
