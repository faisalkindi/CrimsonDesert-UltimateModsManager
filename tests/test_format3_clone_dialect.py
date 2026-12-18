"""DMM's clone_record dialect: patches spell the field ``path``, and a
patch of ``string_key`` (DMM's name for a record's own name, as in its
``match`` selectors) names the copy."""
from __future__ import annotations

import pytest

from cdumm.engine.format3_handler import _parse_intents_block


def _clone(**kw):
    d = {"op": "clone_record", "source_key": 9103, "new_key": 883000001,
         "patches": [{"path": "string_key", "new": "NPC_Armor_1"},
                     {"path": "item_tier", "new": 5},
                     {"field": "is_dyeable", "new": 1}]}
    d.update(kw)
    return d


def test_path_is_field_and_string_key_names_the_copy():
    (it,) = _parse_intents_block([_clone()])
    assert it.clone["new_name"] == "NPC_Armor_1"
    assert it.clone["patches"] == [{"field": "item_tier", "new": 5},
                                   {"field": "is_dyeable", "new": 1}]


def test_the_same_name_twice_is_fine():
    (it,) = _parse_intents_block([_clone(new_name="NPC_Armor_1")])
    assert it.clone["new_name"] == "NPC_Armor_1"


def test_a_string_key_that_cant_name_the_copy_stays_one_patch():
    """A string_key other than new_name, or not a string, doesn't fail
    the mod's import: it stays a patch, refused alone when built."""
    (it,) = _parse_intents_block([_clone(new_name="Other")])
    assert it.clone["new_name"] == "Other"
    assert {"field": "string_key", "new": "NPC_Armor_1"} \
        in it.clone["patches"]
    (it,) = _parse_intents_block([_clone(patches=[
        {"path": "string_key", "new": 5}])])
    assert it.clone["patches"] == [{"field": "string_key", "new": 5}]


def test_a_patch_without_a_field_is_still_refused():
    with pytest.raises(ValueError, match="'field' \\(or 'path'\\)"):
        _parse_intents_block([_clone(patches=[{"new": 1}])])


def test_a_string_table_add_parses_only_on_a_paloc_target():
    raw = {"op": "new_record", "entry": "3700000000000000000",
           "field": "value", "new": "Cloth Helm"}
    (it,) = _parse_intents_block([dict(raw)],
                                 target="localizationstring_eng.paloc")
    assert it.op == "new_record" and it.new == "Cloth Helm"
    with pytest.raises(ValueError, match="needs an integer 'new_key'"):
        _parse_intents_block([dict(raw)], target="iteminfo.pabgb")


def test_new_record_takes_the_same_dialect():
    (it,) = _parse_intents_block([{
        "op": "new_record", "template_key": 1, "new_key": 2,
        "patches": [{"path": "string_key", "new": "N"},
                    {"path": "x", "new": 0}]}])
    assert it.clone == {"source_key": 1, "new_key": 2, "new_name": "N",
                        "patches": [{"field": "x", "new": 0}]}
