"""``match`` on a real game 2.07.0x: edits of one list by nested match,
on the base table and on its dlc_01 copy, which hold different lists.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). interactioninfo record 1000350 lists 2 child interactions in the
base game and 30 in the DLC's copy; characterinfo keeps the trust a gift
or a greeting gives in ``_characterFriendlyItemDataList``.
"""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import match_207 as M
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.json_patch_handler import _extract_from_paz
from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc

from .test_format3_207_storeinfo_game import GAME

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

_HELD: dict = {}


def table(stem: str) -> tuple[bytes, bytes]:
    """``stem``'s body and header; ``x.dlc_01`` is the DLC's copy."""
    from cdumm.archive.paz_parse import parse_pamt
    if stem not in _HELD:
        root = GAME / "dlc" / "dlc_01" if "." in stem else GAME
        pamt = root / "0008" / "0.pamt"
        if not pamt.exists():
            pytest.skip(f"no {pamt.name} for {stem} in this install")
        got = {}
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext in (".staticinfobody", ".staticinfoheader"):
                if fn == stem + ext:
                    got[ext] = _extract_from_paz(e)
        _HELD[stem] = (got[".staticinfobody"], got[".staticinfoheader"])
    return _HELD[stem]


def lazies(stem: str):
    base, why = open_lazy(stem, *table(stem))
    assert base is not None, why
    dlc, why = open_lazy_dlc(stem, "dlc_01", *table(f"{stem}.dlc_01"),
                             *table(stem))
    assert dlc is not None, why
    return base, dlc


def batch(*mods) -> list[E.BatchIntent]:
    return [E.BatchIntent(m, f"mod {m}", i, it)
            for m, raw in enumerate(mods, start=1)
            for i, it in enumerate(_parse_intents_block(raw))]


def build(stem: str, *mods, **kw) -> E.TableResult:
    _base, dlc = lazies(stem)
    keys = {r.key for r in dlc.table.records}
    return E.build_table_207(
        f"{stem}.pabgb", *table(stem), batch(*mods), game="game 2.07.03",
        dlc_keys=lambda: keys,
        dlc_copies=lambda: [("dlc_01", *table(f"{stem}.dlc_01"))], **kw)


def built(stem: str, res: E.TableResult) -> C.Table:
    """The base table as ``res`` leaves it."""
    base, _dlc = lazies(stem)
    return C.frame_table(res.new_body, res.new_header, base.table.fields,
                         base.table.frame.key_size, table=stem)


def replayed(stem: str, res: E.TableResult):
    """The DLC's copy once an Apply has replayed ``res`` onto it."""
    _base, dlc = lazies(stem)
    _body, _header, touched, _notes, refusals = \
        E.replay_on(dlc, res.ops, "")
    assert not refusals, refusals
    return dlc, touched


def children(lz, key: int) -> list[int]:
    i = lz.field_names().index("_childInteractionInfoList")
    return [c.value for c in lz.tree(key).children[i].children]


FRONT = 1000351


def put_first(key: int, now: list[int], new: int = FRONT) -> list[dict]:
    """``new`` at the front of a list, as mods spell it out: every value
    but the first set from the one before it, the last one put back at
    the end, then the first set, each edit only where the list reads as
    the mod's author saw it."""
    f = "child_interaction_info_list"
    seen = {"key": key} | {f"{f}[{i}]": [v, now[i - 1]] if i else v
                           for i, v in enumerate(now)}

    def put(i: int, v: int) -> dict:
        return {"op": "set", "match": seen, "field": f"{f}[{i}]", "new": v}
    return [*(put(i, now[i - 1]) for i in reversed(range(1, len(now)))),
            {"op": "list_union", "match": seen, "field": f,
             "new": [now[-1]]}, put(0, new)]


def test_a_list_rebuilt_by_position_on_each_table_its_own_way():
    base, dlc = lazies("interactioninfo")
    here, there = children(base, 1000350), children(dlc, 1000350)
    assert len(here) < len(there)
    longer = put_first(1000350, there)
    res = build("interactioninfo", put_first(1000350, here) + longer)
    assert not res.refused, res.refused
    new = C.frame_table(res.new_body, res.new_header, base.table.fields,
                        base.table.frame.key_size,
                        table="interactioninfo")
    i = base.field_names().index("_childInteractionInfoList")
    assert [c.value for c in new.tree(1000350).children[i].children] == \
        [FRONT, *here]
    after, _ = replayed("interactioninfo", res)
    assert children(after, 1000350) == [FRONT, *there]


def test_a_list_is_never_left_half_changed():
    """One edit of the chain can't be made: none is, on either table."""
    base, dlc = lazies("interactioninfo")
    here, there = children(base, 1000350), children(dlc, 1000350)
    bad = put_first(1000350, here) + put_first(1000350, there)
    bad[-1]["new"] = "Pick_Lock"        # the last edit of the DLC's chain
    res = build("interactioninfo", bad)
    broken = [w for bi, w in res.refused if bi.seq == len(bad) - 1]
    assert len(broken) == 1
    rest = [w for bi, w in res.refused if bi.seq != len(bad) - 1]
    assert len(rest) == len(there)
    assert all(w.startswith(E.CHAIN_WHY) or E.CHAIN_WHY in w for w in rest)
    # the base's own chain is whole, so it stands
    after, _ = replayed("interactioninfo", res)
    assert children(after, 1000350) == there
    assert res.touched == {1000350}


def test_trust_rewards_by_the_value_they_hold_now():
    f = "character_friendly_item_data_list[0].reward_friendly"
    base, dlc = lazies("characterinfo")
    cond = M.compile_match({f: {"$gt": 0, "$lt": 100}})
    want = {n: {r.key for r in M.Matcher(z, "game 2.07.03").select(cond)}
            for n, z in (("base", base), ("dlc", dlc))}
    assert want["base"] and want["dlc"] - want["base"]
    res = build("characterinfo", [{"op": "set", "field": f, "new": 100,
                                   "match": {f: {"$gt": 0, "$lt": 100}}}])
    assert not res.refused
    assert res.touched == want["base"]
    after, got = replayed("characterinfo", res)
    assert got == want["dlc"]
    i = after.field_names().index("_characterFriendlyItemDataList")
    for k in want["dlc"]:
        gifts = after.tree(k).children[i].children[0].children[0]
        held = gifts.children[0].child("m2").value
        assert struct.unpack_from("<q", held, 4)[0] == 100


# ── what the game's own tables hold ─────────────────────────────────────


@pytest.mark.parametrize("stem, field, want, fits", [
    ("terrainregionautospawninfo", "_tagList", {"$contains": "Fish"},
     lambda v: "Fish" in v),
    ("terrainregionautospawninfo", "_tagList", {"$ncontains": "Fish"},
     lambda v: "Fish" not in v),
    ("buffinfo", "_minLevel", {"$lt": 0}, lambda v: v >= 1 << 31),
    ("buffinfo", "_minLevel", {"$gt": 10}, lambda v: 10 < v < 1 << 31),
    ("buffinfo", "_minLevel", -5, lambda v: v == (1 << 32) - 5),
    ("missioninfo", "_displaySubMission", {"$gt": 0}, lambda v: v > 0),
    ("missioninfo", "_displaySubMission", {"$gte": 4294964237},
     lambda v: v >= 4294964237),
    ("missioninfo", "_subMissionList[]", {"$gte": 4294960000},
     lambda v: any(x >= 4294960000 for x in v)),
    ("storeinfo", "_priceIncreasePercentList", {"$contains": -10000},
     lambda v: any(x & 0xFFFFFFFF == 2 ** 32 - 10000 for x in v)),
    ("knowledgeinfo", "_knowledgeGroupList", {"$in": [[164], [66]]},
     lambda v: v in ([164], [66])),
])
def test_values_only_some_tables_hold(stem, field, want, fits):
    lz, why = open_lazy(stem, *table(stem))
    assert lz is not None, why
    i = lz.field_names().index(field.removesuffix("[]"))
    held = {r.key: M._py(lz.tree(r.key).children[i])
            for r in lz.table.records}
    got = [r.key for r in M.Matcher(lz, "game 2.07.03").select(
        M.compile_match({field: want}))]
    assert got == [k for k, v in held.items() if fits(v)]
    if want != {"$gt": 10}:
        assert got


def test_a_condition_cant_be_matched():
    lz, _why = open_lazy("interactioninfo", *table("interactioninfo"))
    with pytest.raises(M.MatchRefused, match="can't be matched"):
        M.Matcher(lz, "game 2.07.03").select(M.compile_match(
            {"cond_data_list[0].cond_a.tree": {"case": "ConditionData"}}))


# ── the reference ───────────────────────────────────────────────────────

DOC = Path(__file__).resolve().parents[1] / "docs" / "FORMAT3_OPS.md"


def test_the_examples_in_the_reference_do_what_they_say():
    text = DOC.read_text(encoding="utf-8")
    section = text.split("## `match`", 1)[1].split("\n## ", 1)[0]
    mods = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", section,
                                              re.DOTALL)]
    assert len(mods) == 2
    for mod in mods:
        stem = mod["target"].removesuffix(".pabgb")
        res = build(stem, mod["intents"])
        assert res.changes and not res.refused, (mod, res.refused)
        assert not [n for n in res.notes if "does nothing" in n]
        for n in range(len(mod["intents"])):
            assert build(stem, [mod["intents"][n]]).touched
    # the conditions named in the text
    items = re.findall(r"^\| `(\"max_stack_count\".*?)` \|", section,
                       re.MULTILINE)
    assert len(items) == 3
    paths = re.findall(r"`\"([\w.\[\]]+)\"` in `(\w+)`", section)
    assert len(paths) == 2
    for stem, cond in [("iteminfo", json.loads(f"{{{c}}}")) for c in items] \
            + [(s, {p: {"$gt": 0}}) for p, s in paths]:
        lz, why = open_lazy(stem, *table(stem))
        assert lz is not None, why
        assert M.Matcher(lz, "game 2.07.03").select(M.compile_match(cond)), \
            (stem, cond)
