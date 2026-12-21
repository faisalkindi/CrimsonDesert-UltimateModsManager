"""The aliases tools/derive_aliases_207.py proved, re-proven on the game.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Each table's old fixture (tests/fixtures/vanilla*) is decoded
with CDUMM's old reader, the game's table with the 2.07 codec, the two
joined by entry name where the old fixture carries names (dropsetinfo,
statusinfo, npcinfo, ...: keys were renumbered) or by key, and every
name below must come out ``verified``: one 2.07 location (or copies of
it) holds >= 99% of >= 20 joined values, with enough distinct values,
its width fits, and the resolver (table_names_207 with
table_aliases_207) reaches that same location; or the tool's second
oracle for the name holds (``ORACLE`` below).

This runs the tool itself, so it checks the tool's verdicts stay put;
tests/test_table_aliases_207_oracles.py proves the oracle names again
without any of the tool's code. The tool writes only its cache, here
under pytest's tmp_path.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

from cdumm.engine import table_aliases_207 as A
from cdumm.engine import table_names_207 as N

ROOT = Path(__file__).resolve().parent.parent


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _tool():
    spec = importlib.util.spec_from_file_location(
        "derive_aliases_207", ROOT / "tools" / "derive_aliases_207.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod      # its dataclasses look it up
    spec.loader.exec_module(mod)
    return mod


#: per table, the old names the aliases (or the layout's own names) must
#: reach on the game's bytes
VERIFIED = {
    "dropsetinfo": ["drop_roll_count", "drop_roll_type", "drops.item_key",
                    "drops.item_key_dup", "drops.rates", "drops.min_value",
                    "drops.max_value", "drops.max_amt", "drops.min_amt"],
    "statusinfo": ["stat_level_data."],
    "interactioninfo": ["interaction_pivot_list.raw_a",
                        "interaction_pivot_list.raw_b"],
    "knowledgeinfo": ["is_default", "isDefault"],
    "npcinfo": ["dye_texture_set_data_list.dye_target_key",
                "dye_texture_set_data_list.texture_set_lookup",
                "dye_color_group_data_list.dye_color_group_key",
                "dye_color_group_data_list.dye_target_key"],
    "dyecolorgroupinfo": ["dye_color_data_list.raw_color"],
    "skill": [f"use_resource_stat_list.{m}" for m in (
        "a", "stat_type", "b", "stat_hash", "c", "flag", "d", "value", "e",
        "hash2", "f", "hash3")],
    "stringinfo": ["buffer"],
    "iteminfo": ["convert_item_info_by_drop_npc", "equipable_hash",
                 "destroy_effec_info", "unk_pre_repair_20_b",
                 "apply_max_stack_cap", "item_tier", "category_info",
                 "equip_type_info", "is_wild", "knowledge_info"],
    "buffinfo": [f"buff_data_list.{m}" for m in (
        "leading_lookup", "data.base.name_id", "data.base.qword_c",
        "data.base.category", "data.base.by58", "data.base.lookup_b_62")]
    + ["min_level", "buff_level_calculate_type"],
}


#: the names only an oracle proves (the first rule can't), and the
#: oracle's kind, as its evidence opens
ORACLE = {
    "dropsetinfo": {f"drops.{m}": "sum/order oracle" for m in (
        "rates", "min_value", "max_value", "max_amt", "min_amt")},
    "interactioninfo": {"interaction_pivot_list.raw_a": "chain oracle"},
    "skill": {f"use_resource_stat_list.{m}": "identity oracle"
              for m in ("a", "stat_type")},
    "npcinfo": {f"{x}.dye_target_key": "identity oracle" for x in (
        "dye_color_group_data_list", "dye_texture_set_data_list")},
}


@pytest.fixture(scope="module")
def tool():
    return _tool()


@pytest.mark.parametrize("stem", sorted(VERIFIED))
def test_each_derived_alias_is_reproven(stem, tool, tmp_path):
    t = tool.derive_table(stem, [GAME], tmp_path, VERIFIED[stem])
    if "error" in t:
        pytest.skip(f"{stem} doesn't open on this build: {t['error']}")
    got = {v["name"]: v for v in t["names"]}
    for nm in VERIFIED[stem]:
        v = got.get(nm)
        assert v is not None, f"{stem}: {nm} wasn't joined"
        assert v["verdict"] == "verified", (stem, nm, v["reason"],
                                            v["resolver_status"])
        kind = ORACLE.get(stem, {}).get(nm)
        if kind:
            assert v["reason"].startswith(kind), (nm, v["reason"])
        assert v["resolver_status"].startswith("verified"), (nm, v)


def test_the_npc_colour_group_key_needs_no_oracle(tool, tmp_path):
    """A pair of old u32 packed into one 2.07 u64: the first rule reads
    an int leaf's 32-bit halves too (it used to see only the whole
    u64, which holds the key on the 50% of elements whose target is 0)."""
    nm = "dye_color_group_data_list.dye_color_group_key"
    t = tool.derive_table("npcinfo", [GAME], tmp_path, [nm])
    v = {x["name"]: x for x in t["names"]}[nm]
    assert v["verdict"] == "verified"
    assert v["reason"].startswith("one location agrees: 100.00% of 20")
    assert v["best"] == "_dyeColorGroupDataList[] @0 u32"


def _fake_install(root: Path) -> Path:
    """An install-shaped folder: meta/0.paver of game 2.07 and a 0008."""
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "0.paver").write_bytes(b"\x02\x00\x07\x00")
    (root / "0008").mkdir()
    return root


def test_the_tool_refuses_to_write_inside_the_install(tool, tmp_path):
    """Never pointed at the real install: a fake one under tmp_path."""
    inst = _fake_install(tmp_path / "inst")
    with pytest.raises(SystemExit, match="inside the install"):
        tool.run(["stringinfo"], [inst], inst / "derived")
    assert not (inst / "derived").exists()
    with pytest.raises(SystemExit, match="CDMods"):
        tool.run(["stringinfo"], [inst], tmp_path / "x" / "CDMods" / "d")
    assert not (tmp_path / "x").exists()
    # _check_out decides before anything is written
    with pytest.raises(SystemExit, match="E:"):
        tool._check_out(Path("E:/derived"), [inst])


def _resolve(tool, stem: str, path: str, tmp: Path):
    lz, _used, notes = tool.open_game_table(stem, [GAME], tmp)
    if lz is None:
        pytest.skip("; ".join(notes))
    key = lz.table.records[0].key
    return N.resolve(cls=lz.cls, build=lz.layout, game="game 2.07",
                     stem=stem, field_names=lz.field_names(),
                     tree=lz.tree(key), path=path)


def test_unproven_names_are_refused_with_the_data(tool, tmp_path):
    r = _resolve(tool, "dropsetinfo", "drops[0].raw_b", tmp_path)
    assert r.positional == ["raw_b"]
    with pytest.raises(N.NameRefused, match="pre.m5, is 0 on every one"):
        _resolve(tool, "dropsetinfo", "drops[0].rates_100", tmp_path)


def test_every_refused_derived_entry_says_why():
    """An entry the tool tested and couldn't prove carries its reason."""
    seen = 0

    def walk(x):
        nonlocal seen
        if isinstance(x, dict):
            if x.get("status") in ("unprovable", "refuted"):
                seen += 1
                assert x.get("why"), x
            for v in x.values():
                walk(v)

    walk(A.ALIASES)
    assert seen > 20
    assert "fixed24" not in repr(A.ALIASES["2.07"]["StatusInfo"])
