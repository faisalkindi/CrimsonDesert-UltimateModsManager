"""A Format 3 target that is a game string table (.paloc) is refused with
the true reason, and the mod's other targets still parse."""
from __future__ import annotations

from cdumm.engine.format3_handler import Format3Intent, validate_intents


def test_a_paloc_target_is_refused_with_the_reason():
    it = Format3Intent(entry="883000126", key=0, field="value",
                       op="new_record", new="Cloth Helm", old=None,
                       match=None, clone=None)
    v = validate_intents("localizationstring_eng.paloc", [it])
    assert not v.supported
    (_i, why), = v.skipped
    assert "string tables (.paloc)" in why
    assert "data tables still apply" in why
