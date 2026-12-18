"""A multi-variant mod whose variants are Format 3 files: merged.json is
a Format 3 file with every enabled variant's targets (it used to get only
byte ``patches``, so the intents vanished and Apply did nothing)."""
from __future__ import annotations

import json

import pytest

from cdumm.engine.format3_handler import parse_format3_mod_targets
from cdumm.engine.variant_handler import synthesize_merged_json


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
