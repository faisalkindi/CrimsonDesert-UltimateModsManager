"""Layout field names cut down from the executable's (#458, PR #519 review,
minor f).

The tool the 2.06 layout was built with kept only the last ``_`` part of a
field name with internal underscores, so CharacterInfo's
``_isRandomCharacter_IgnoreScale`` and ``_isRandomAppearance_IgnoreScale``
are both ``_IgnoreScale`` in the layout. The regex is fixed in the tool; the
layout keeps its names (renaming would change the pinned
``layout_fields_sha256``), and ``format3_206.TRUNCATED_FIELDS`` maps the full
executable names, so an intent may use either spelling and an ambiguous cut
name is refused.
"""
from __future__ import annotations

import re
import sys
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent
from cdumm.semantic.build_layouts import builds

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import extract_field_order_win as X

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b26949954"


def _b206():
    return next(b for b in builds() if b.build == "2.06")


def test_every_full_name_maps_to_its_cut_layout_field():
    b = _b206()
    n = 0
    for cls, full in F.TRUNCATED_FIELDS.items():
        names = [name for name, _d in b.fields[cls]]
        for exe_name, lay_name in full.items():
            assert lay_name in names, (cls, lay_name)
            assert exe_name.endswith(lay_name.split("#", 1)[0])
            assert len(exe_name) > len(lay_name.split("#", 1)[0])
            n += 1
    assert (len(F.TRUNCATED_FIELDS), n) == (6, 12)


def test_full_names_resolve_and_twins_are_ambiguous():
    b = _b206()
    schema = b.schema("characterinfo", pinned=False)
    names = [f.name for f in schema.fields]
    idx = F._field_index(schema, "_isRandomAppearance_IgnoreScale", "CharacterInfo")
    assert names[idx] == "_IgnoreScale#2"
    idx = F._field_index(schema, "isRandomCharacter_IgnoreScale", "CharacterInfo")
    assert names[idx] == "_IgnoreScale"
    assert F._truncated_twins("CharacterInfo", "_IgnoreScale") == [
        "_isRandomCharacter_IgnoreScale", "_isRandomAppearance_IgnoreScale"]
    assert F._truncated_twins("CharacterInfo", "IgnoreScale") != []
    assert F._truncated_twins("CharacterInfo", "_Dev") == []
    assert F._truncated_twins("CharacterInfo", "_IgnoreScale#2") == []
    # Without the class nothing changes for other tables.
    assert F._field_index(schema, "_isRandomAppearance_IgnoreScale") is None


def test_an_intent_with_the_full_name_writes_the_cut_field():
    body = zlib.decompress((FX / "fieldinfo.pabgb.zlib").read_bytes())
    header = zlib.decompress((FX / "fieldinfo.pabgh.zlib").read_bytes())
    t, why = F.open_table("fieldinfo", body, header)
    assert why is None and t.cls == "FieldInfo"
    key = t.frame.entries[0].key
    loc = F.locate_field(t, key, "_dev")
    old = body[loc[0]]
    new = 0 if old else 1
    by_full, r1 = F.intents_to_changes_206("fieldinfo.pabgb", body, header, [
        Format3Intent(entry="", key=key, field="_alwaysCallVehicle_dev",
                      op="set", new=new)])
    by_cut, r2 = F.intents_to_changes_206("fieldinfo.pabgb", body, header, [
        Format3Intent(entry="", key=key, field="_dev", op="set", new=new)])
    assert not r1 and not r2, (r1, r2)
    assert by_full == by_cut and len(by_full) == 1
    assert by_full[0]["offset"] == loc[0]
    assert by_full[0]["label"].endswith("._dev")


def test_the_extractor_keeps_internal_underscores():
    blob = (b"xx CharacterInfo\xec\x9d\x98 _isRandomCharacter_IgnoreScale"
            b"\xeb\xa5\xbc yy")
    m = X._PAIR.search(blob)
    assert m.group(1) == b"CharacterInfo"
    assert m.group(2) == b"_isRandomCharacter_IgnoreScale"
    old = re.compile(rb"([A-Za-z][A-Za-z0-9]{1,60})\xec\x9d\x98.{0,48}?"
                     rb"(_[A-Za-z][A-Za-z0-9]{0,60})\xeb\xa5\xbc", re.DOTALL)
    assert old.search(blob).group(2) == b"_IgnoreScale"


def _install_is_2_06_series() -> bool:
    """The install has an exe and its meta/0.paver says 2.6.x (this test reads
    the 2.06 layout; tests/test_format3_207_policies.py checks a 2.07 exe)."""
    import os
    game = Path(os.environ.get("CDUMM_GAME_DIR", ""))
    paver = game / "meta" / "0.paver"
    if not (game / "bin64" / "CrimsonDesert.exe").is_file() or not paver.is_file():
        return False
    return paver.read_bytes()[:4] == b"\x02\x00\x06\x00"


@pytest.mark.skipif(
    not _install_is_2_06_series(),
    reason="CDUMM_GAME_DIR is not a game 2.06.x install with bin64/CrimsonDesert.exe")
def test_exe_reads_the_layout_fields_once_cut_names_are_mapped():
    """On the install's exe: every layout class's non-zero-width fields, with
    TRUNCATED_FIELDS applied, equal the executable's read order."""
    import json
    import os
    exe = Path(os.environ["CDUMM_GAME_DIR"]) / "bin64" / "CrimsonDesert.exe"
    orders, _stats = X.extract_orders(exe)
    lay = json.loads((REPO / "schemas" / "layouts" / "2.06.json").read_text(
        encoding="utf-8-sig"))
    b = _b206()
    skip = {"_key", "_staticInfoIndex", "_stringKey"}
    bad = []
    for cls, fields in lay["classes"].items():
        names = [n for n, _d in b.fields[cls]]
        back = {v: k for k, v in F.TRUNCATED_FIELDS.get(cls, {}).items()}
        want = [back.get(names[i], fields[i][0]) for i in range(len(fields))
                if fields[i][1] != ["fixed", 0]]
        got = [f for f in orders.get(cls, []) if f not in skip]
        if got != want:
            bad.append(cls)
    assert bad == [] and len(lay["classes"]) == 135
