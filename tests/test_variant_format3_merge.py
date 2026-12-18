"""A multi-variant mod whose variants are Format 3 files: merged.json is
a Format 3 file with every enabled variant's targets (it used to get only
byte ``patches``, so the intents vanished and Apply did nothing)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdumm.engine.format3_handler import parse_format3_mod_targets
from cdumm.engine.variant_handler import (
    build_variants_metadata,
    detect_conflict_groups,
    synthesize_merged_json,
)


def _f3(file: str, field: str, new: int) -> dict:
    return {"format": 3, "modinfo": {"title": "t"},
            "targets": [{"file": file, "intents": [
                {"entry": "E", "key": 1, "field": field, "op": "set",
                 "new": new}]}]}


def _write(mod_dir, name, data):
    (mod_dir / "variants").mkdir(parents=True, exist_ok=True)
    (mod_dir / "variants" / name).write_text(json.dumps(data),
                                             encoding="utf-8")


def test_format3_variants_merge_into_a_format3_file(tmp_path):
    _write(tmp_path, "a.json", _f3("buffinfo.pabgb", "x", 1))
    _write(tmp_path, "b.json", _f3("dropsetinfo.pabgb", "y", 2))
    _write(tmp_path, "c.json", _f3("buffinfo.pabgb", "z", 3))
    out = synthesize_merged_json(tmp_path, [
        {"filename": "a.json", "enabled": True},
        {"filename": "b.json", "enabled": True},
        {"filename": "c.json", "enabled": False}])
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["format"] == 3
    assert "patches" not in data
    assert [t["file"] for t in data["targets"]] == [
        "buffinfo.pabgb", "dropsetinfo.pabgb"]
    parsed = parse_format3_mod_targets(out)
    assert parsed is not None


def test_byte_patch_and_format3_variants_dont_mix(tmp_path):
    _write(tmp_path, "a.json", _f3("buffinfo.pabgb", "x", 1))
    _write(tmp_path, "b.json", {"patches": [{"game_file": "x", "changes": [
        {"offset": 0, "original": "00", "patched": "01"}]}]})
    with pytest.raises(ValueError, match="mix byte patches and Format 3"):
        synthesize_merged_json(tmp_path, [
            {"filename": "a.json", "enabled": True},
            {"filename": "b.json", "enabled": True}])


def test_byte_patch_variants_still_merge(tmp_path):
    _write(tmp_path, "b.json", {"patches": [{"game_file": "x", "changes": [
        {"offset": 0, "original": "00", "patched": "01"}]}]})
    out = synthesize_merged_json(tmp_path, [
        {"filename": "b.json", "enabled": True}])
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "format" not in data and len(data["patches"]) == 1


def _trust(name: str, n: int) -> tuple:
    return (Path(name), {
        "format": 3, "modinfo": {"title": name},
        "targets": [{"file": "dropsetinfo.pabgb", "intents": [
            {"entry": "DropSet_Friendly_Talk", "field": "list[0].raw_40",
             "op": "set", "new": 5 * n}]}]})


def test_format3_variants_of_one_value_are_one_group():
    """NPC Trust Gain's x2/x5/x10/x20 set the same field: one radio group
    (they used to be four independents, all enabled, values mixed), and
    the default is x2, the first in natural order."""
    presets = [_trust(f"friendly_gain_x{n}.json", n) for n in (10, 2, 20, 5)]
    groups = detect_conflict_groups([d for _p, d in presets])
    assert len(set(groups)) == 1 and groups[0] >= 0
    meta = build_variants_metadata(presets)
    assert [v["filename"] for v in meta if v["enabled"]] == [
        "friendly_gain_x2.json"]


def test_format3_variants_of_different_fields_stay_independent():
    a = _trust("a.json", 1)
    b = (Path("b.json"), {"format": 3, "targets": [
        {"file": "buffinfo.pabgb", "intents": [
            {"entry": "X", "field": "y", "op": "set", "new": 1}]}]})
    assert detect_conflict_groups([a[1], b[1]]) == [-1, -1]
