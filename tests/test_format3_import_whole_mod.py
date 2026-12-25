"""The import counts what the Apply will do with the mod's tables together.

Each table of a Format 3 mod used to be checked on its own at import, so
a change naming a new item counted as ready although the item itself was
refused in another table, and the Apply then left both out.
"""
from __future__ import annotations

import json

import pytest

from cdumm.engine import import_handler as I
from cdumm.engine.format3_handler import (
    Format3Validation,
    parse_format3_mod_targets,
)


def _clone(key: int, src: int = 1) -> dict:
    return {"op": "clone_record", "source_key": src, "new_key": key,
            "patches": []}


def _append(key: int, item: int) -> dict:
    return {"op": "array_append", "key": key, "entry": "", "field": "list",
            "new": item}


def _checked(tmp_path, targets, *, pinned=("iteminfo", "itemgroupinfo")):
    """(the mod's file, its tables each checked on its own: all fine)."""
    p = tmp_path / "m.field.json"
    p.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "Made up"}, "targets": [
            {"file": f, "intents": i} for f, i in targets]}),
        encoding="utf-8")
    out = []
    for t, intents in parse_format3_mod_targets(p):
        v = Format3Validation(list(intents), [])
        v.game_206 = t.split(".")[0] in pinned
        out.append((t, intents, v))
    return p, out


def _found(monkeypatch, refused: set[int]):
    """The Apply refuses each intent that adds or names a ``refused`` key."""
    calls = []

    def fake(path, name, extractor, game_dir=None):
        calls.append(path)
        res = {}
        for t, intents in parse_format3_mod_targets(path):
            if t.endswith(".paloc"):
                continue
            res.setdefault(t.split(".")[0], []).extend(
                (i, "no" if ((i.clone or {}).get("new_key") in refused
                             or i.new in refused) else None)
                for i in intents)
        return res
    monkeypatch.setattr("cdumm.engine.format3_apply.check_whole_mod", fake)
    return calls


def _counts(validations):
    return [(len(v.supported), len(v.skipped)) for _t, _i, v in validations]


def test_what_needs_a_refused_item_is_not_counted_as_ready(
        tmp_path, monkeypatch):
    p, vals = _checked(tmp_path, [
        ("iteminfo.pabgb", [_clone(901), _clone(902)]),
        ("itemgroupinfo.pabgb", [_append(5, 901), _append(5, 902),
                                 _append(5, 7)])])
    _found(monkeypatch, {901, 902})
    got, note = I._check_format3_tables_together(p, "Made up", vals, tmp_path)
    assert _counts(got) == [(0, 2), (1, 2)]
    assert note == ("CDUMM can't add this mod's 2 new item(s) to the game "
                    "yet, so every table change in the mod that needs them "
                    "is left out too.")


def test_some_refused_items_are_counted(tmp_path, monkeypatch):
    p, vals = _checked(tmp_path, [
        ("iteminfo.pabgb", [_clone(901), _clone(902), _clone(903)]),
        ("itemgroupinfo.pabgb", [_append(5, 901), _append(5, 902)])])
    _found(monkeypatch, {902})
    got, note = I._check_format3_tables_together(p, "Made up", vals, tmp_path)
    assert _counts(got) == [(2, 1), (1, 1)]
    assert note.startswith("CDUMM can't add 1 of this mod's 3 new items to")


def test_a_table_listed_twice_keeps_each_parts_own_result(
        tmp_path, monkeypatch):
    p, vals = _checked(tmp_path, [
        ("itemgroupinfo.pabgb", [_append(5, 901)]),
        ("iteminfo.pabgb", [_clone(901)]),
        ("itemgroupinfo.pabgb", [_append(5, 7), _append(5, 8)])])
    _found(monkeypatch, {901})
    got, _note = I._check_format3_tables_together(p, "M", vals, tmp_path)
    assert _counts(got) == [(0, 1), (0, 1), (2, 0)]


def test_a_mod_whose_items_can_be_added_has_no_warning(tmp_path, monkeypatch):
    p, vals = _checked(tmp_path, [
        ("iteminfo.pabgb", [_clone(901)]),
        ("itemgroupinfo.pabgb", [_append(5, 901), _append(5, 7)])])
    _found(monkeypatch, {7})
    got, note = I._check_format3_tables_together(p, "M", vals, tmp_path)
    assert _counts(got) == [(1, 0), (1, 1)] and note is None


@pytest.mark.parametrize("targets", [
    # nothing is added
    [("iteminfo.pabgb", [_append(1, 3)]),
     ("itemgroupinfo.pabgb", [_append(5, 7)])],
    # one table only
    [("iteminfo.pabgb", [_clone(901)])],
    # a table CDUMM doesn't write through the codec
    [("iteminfo.pabgb", [_clone(901)]), ("other.pabgb", [_append(5, 901)])],
])
def test_a_mod_with_nothing_to_check_across_tables_isnt_built_again(
        tmp_path, monkeypatch, targets):
    p, vals = _checked(tmp_path, targets)
    calls = _found(monkeypatch, {901})
    got, note = I._check_format3_tables_together(p, "M", vals, tmp_path)
    assert got is vals and note is None and not calls


@pytest.mark.parametrize("stem", ["dropsetinfo", "storeinfo"])
def test_a_new_record_that_names_items_is_checked_on_its_own_too(
        tmp_path, monkeypatch, stem):
    p, vals = _checked(tmp_path, [(f"{stem}.pabgb", [_clone(901)])],
                       pinned=(stem,))
    calls = _found(monkeypatch, {901})
    got, note = I._check_format3_tables_together(p, "M", vals, tmp_path)
    assert _counts(got) == [(0, 1)] and note is None and len(calls) == 1


def test_a_check_that_fails_keeps_the_per_table_result(tmp_path, monkeypatch):
    p, vals = _checked(tmp_path, [
        ("iteminfo.pabgb", [_clone(901)]),
        ("itemgroupinfo.pabgb", [_append(5, 901)])])

    def boom(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr("cdumm.engine.format3_apply.check_whole_mod", boom)
    got, note = I._check_format3_tables_together(p, "M", vals, tmp_path)
    assert got is vals and note is None


def test_the_warning_is_translated():
    from cdumm import i18n
    text = ("CDUMM can't add {} new item{} to the game yet, so every table "
            "change in the mod that needs them is left out too.")
    try:
        i18n.load("de")
        for what, s in (("this mod's 4", "(s)"), ("1 of this mod's 4", "s")):
            en = text.format(what, s)
            said = i18n.localize(f"{en}\n\nFormat 3 mod imported: 1")
            assert "CDUMM kann" in said and "left out" not in said, said
    finally:
        i18n.load("en")
