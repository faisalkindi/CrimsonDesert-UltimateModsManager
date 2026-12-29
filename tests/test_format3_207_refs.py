"""A change naming a record whose add was refused is left out with it
(the reference catalog, failed_adds, ref_plan, settle_group, the
closing pass and the check after every intent), with no install.

The check runs on the real game 2.06 bytes of interactioninfo and board
(``tests/fixtures/vanilla_b26949954``) with a stand-in catalog: members
naming records of a made-up table. The game's own catalog is proven on
game 2.07 in test_format3_207_refs_game.py.
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.table_lazy_206 import open_lazy

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b26949954"
GAME = "game 2.06"
REC = 1000182            # Npc_Shop_Gift_120: _interactionTag holds 2 u32s
BAD = 4_123_456_789      # a key of the made-up table whose add was refused


# ── the plan ────────────────────────────────────────────────────────────

ADDS = {"iteminfo", "stringinfo", "gimmickinfo", "interactioninfo",
        "dropsetinfo", "multichangeinfo"}


def test_targets_come_before_the_tables_that_name_them():
    stems = ["itemgroupinfo", "storeinfo", "characterinfo", "iteminfo",
             "stringinfo", "multichangeinfo", "dropsetinfo",
             "interactioninfo", "gimmickinfo", "patterndescriptioninfo",
             "itemuseinfo"]
    plan = E.ref_plan(stems, ADDS)
    pos = {s: i for i, g in enumerate(plan) for s in g}
    assert sorted(pos) == sorted(stems)
    for s in stems:
        for t in E.ref_targets(s, ADDS) & set(stems):
            assert pos[t] < pos[s] or pos[t] == pos[s], (s, t, plan)
    assert pos["iteminfo"] < pos["storeinfo"]
    for s in ("itemgroupinfo", "characterinfo", "storeinfo"):
        assert pos[s] > pos["iteminfo"], plan


def test_items_drop_sets_and_material_lists_are_one_group_item_first():
    plan = E.ref_plan(["multichangeinfo", "dropsetinfo", "iteminfo",
                       "stringinfo"], ADDS)
    cyc = [g for g in plan if len(g) > 1]
    assert cyc == [["iteminfo", "dropsetinfo", "multichangeinfo"]], plan
    assert E.ref_cyclic(cyc[0], ADDS)
    assert plan.index(["stringinfo"]) < plan.index(cyc[0])
    assert not E.ref_cyclic(["stringinfo"], ADDS)


def test_stems_with_no_edge_keep_their_order_and_come_last():
    plan = E.ref_plan(["skill", "itemgroupinfo", "buffinfo", "iteminfo",
                       "vehicleinfo"], {"iteminfo"})
    # skill and itemgroupinfo name items (skill's upgrade item by its
    # name), so they follow iteminfo in their own order
    assert plan == [["iteminfo"], ["skill"], ["itemgroupinfo"],
                    ["buffinfo"], ["vehicleinfo"]], plan


def test_only_edges_into_a_table_this_apply_adds_to_order_the_builds():
    """The map's tables that name each other form one big group; only
    the edges into a table with adds count, so an Apply adding only items
    keeps characters (which items name) out of the items' group."""
    stems = ["characterinfo", "iteminfo", "itemgroupinfo", "storeinfo"]
    plan = E.ref_plan(stems, {"iteminfo"})
    assert ["iteminfo"] in plan, plan
    pos = {s: i for i, g in enumerate(plan) for s in g}
    assert pos["characterinfo"] > pos["iteminfo"]
    assert E.ref_cyclic(["iteminfo"], {"iteminfo"})       # names itself
    assert not E.ref_cyclic(["characterinfo"], {"iteminfo"})
    both = E.ref_plan(stems, {"iteminfo", "characterinfo"})
    assert sorted(next(g for g in both if "iteminfo" in g)) == \
        ["characterinfo", "iteminfo"], both
    # nothing added: no edge, every stem in its own group, in order
    assert E.ref_plan(stems, set()) == [[s] for s in stems]


def test_plan_edges_come_from_single_target_entries(monkeypatch):
    """A member naming one table orders the builds; one that may name
    several (or is loose) doesn't."""
    cat = {"srcinfo": {"_a": ("onetable",), "_b": ("twotable", "three"),
                       "_c": ("~fourtable",), "_d": ()}}
    monkeypatch.setattr(CAT, "load", lambda layouts: cat)
    assert E.ref_targets("srcinfo", layouts="x") == {"onetable"}
    assert CAT.targets_of("srcinfo", "x") == {"onetable", "twotable",
                                              "three", "fourtable"}
    plan = E.ref_plan(["srcinfo", "twotable", "onetable"],
                      {"onetable", "twotable"}, "x")
    assert plan == [["onetable"], ["srcinfo"], ["twotable"]], plan


# ── the map ─────────────────────────────────────────────────────────────

def _all_refs():
    for src, paths in E.REFS.items():
        for path in paths:
            for ref in E._refs_at(src, path):
                yield src, path, ref


def test_the_map_holds_only_normalised_paths():
    n = 0
    for src, path, ref in _all_refs():
        n += 1
        assert isinstance(ref, E.Ref), (src, path)
        assert not re.search(r"\[\d+\]", path), (src, path)
        assert "[*]" not in path and not path.startswith(".")
        assert ref.proof, (src, path)
        assert ref.view is None or (ref.view >= 0 and ref.view % 4 == 0), \
            (src, path)
    assert n >= 540
    from cdumm.engine import format3_207_refs as R
    assert E.REFS is R.REFS and E.Ref is R.Ref


def test_no_two_refs_of_a_member_read_it_the_same_way():
    """A member listed more than once names one table per tag (or per
    view): never two tables for the same reading."""
    for src, paths in E.REFS.items():
        for path in paths:
            refs = E._refs_at(src, path)
            how = [(r.view, r.tag, r.sibling_tag) for r in refs]
            assert len(set(how)) == len(how), (src, path, refs)


def test_characters_name_interactions_and_drop_sets():
    assert {"interactioninfo", "dropsetinfo", "iteminfo"} <= \
        E.ref_targets("characterinfo")


# ── failed_adds ─────────────────────────────────────────────────────────

def _bi(mod: int, seq: int, op: str, key: int = 0, new_key=None,
        field: str = "") -> E.BatchIntent:
    clone = {"source_key": 1, "new_key": new_key} if new_key is not None \
        else None
    return E.BatchIntent(mod, f"mod{mod}", seq,
                         Format3Intent("", key, field, op, None, clone=clone))


def test_a_refused_new_record_with_no_source_counts_by_its_key():
    res = E.TableResult("stringinfo")
    res.refused = [(_bi(1, 0, "new_record", key=2051751626), "no template")]
    got = E.failed_adds(res, set())
    assert set(got) == {2051751626}
    assert got[2051751626].why == "no template"
    assert got[2051751626].mods == ((1, "mod1"),)
    assert got[2051751626].via is None


def test_a_key_another_add_added_or_a_dlc_copy_holds_isnt_failed():
    res = E.TableResult("iteminfo")
    res.refused = [(_bi(1, 0, "clone_record", new_key=10), "lost"),
                   (_bi(1, 1, "clone_record", new_key=11), "bad"),
                   (_bi(1, 2, "set", key=12, field="x"), "a set")]
    res.added = {10}
    assert set(E.failed_adds(res, set())) == {11}
    assert E.failed_adds(res, {11}) == {}        # vanilla or a DLC copy's


def test_every_mod_whose_add_was_refused_is_listed_and_the_first_why_kept():
    res = E.TableResult("iteminfo")
    res.refused = [(_bi(1, 0, "clone_record", new_key=20), "first"),
                   (_bi(2, 1, "clone_record", new_key=20), "second")]
    fa = E.failed_adds(res, set())[20]
    assert fa.mods == ((1, "mod1"), (2, "mod2"))
    assert fa.why == "first"


def test_an_add_refused_for_naming_a_failed_record_carries_its_root():
    res = E.TableResult("iteminfo")
    res.refused = [(_bi(1, 3, "clone_record", new_key=30),
                    "it names gimmick 7 ...")]
    res.ref_hits = {(1, 3): ("gimmickinfo", 7)}
    failed = {"gimmickinfo": {7: E.FailedAdd("no field 'tail'",
                                             ((1, "mod1"),))}}
    fa = E.failed_adds(res, set(), failed)[30]
    assert fa.via == ("gimmickinfo", 7)
    assert fa.why == "no field 'tail'"
    assert fa.root == ("gimmickinfo", 7)


def test_a_chain_of_three_keeps_the_record_at_its_end():
    """string fails, the item naming it fails, the drop set naming the
    item fails: the drop set's add goes back to the string."""
    failed = {"stringinfo": {264530544: E.FailedAdd(
        "new_record needs a source_key", ((1, "mod1"),))}}
    it = E.TableResult("iteminfo")
    it.refused = [(_bi(1, 0, "clone_record", new_key=999004), "...")]
    it.ref_hits = {(1, 0): ("stringinfo", 264530544)}
    failed["iteminfo"] = E.failed_adds(it, set(), failed)
    ds = E.TableResult("dropsetinfo")
    ds.refused = [(_bi(1, 1, "clone_record", new_key=943154090), "...")]
    ds.ref_hits = {(1, 1): ("iteminfo", 999004)}
    fa = E.failed_adds(ds, set(), failed)[943154090]
    assert fa.via == ("iteminfo", 999004)
    assert fa.root == ("stringinfo", 264530544)
    assert fa.why == "new_record needs a source_key"


def test_the_reason_names_the_record_the_mod_and_the_root_cause():
    fa = E.FailedAdd("{'a': 1} isn't a whole number", ((1, "Sandals"),))
    mine = E.ref_why("iteminfo", 990244, fa, 1)
    assert mine.startswith("it names item 990244, which this mod adds, "
                           "but that add was refused ({'a': 1} isn't a "
                           "whole number)")
    assert mine.endswith("the game would look for an item that isn't "
                         "there")
    other = E.ref_why("iteminfo", 990244, fa, 2)
    assert "which 'Sandals' adds" in other
    via = E.FailedAdd("no template", ((1, "Angel"),),
                      via=("stringinfo", 2051751626))
    why = E.ref_why("iteminfo", 991341, via, 1)
    assert ("refused because the string 2051751626 it names wasn't added "
            "(no template)") in why
    same = E.ref_why("iteminfo", 991341, E.FailedAdd(
        "no template", ((1, "Angel"),), via=("stringinfo", 2051751626),
        root=("stringinfo", 2051751626)), 1)
    assert same == why
    chain = E.ref_why("dropsetinfo", 943154090, E.FailedAdd(
        "new_record needs a source_key", ((1, "Armour"),),
        via=("iteminfo", 999004), root=("stringinfo", 264530544)), 1)
    assert chain == (
        "it names drop set 943154090, which this mod adds, but that add was "
        "refused because the item 999004 it names wasn't added; that goes "
        "back to the string 264530544, whose add was refused (new_record "
        "needs a source_key), so this change was left out: the game would "
        "look for a drop set that isn't there"), chain
    long = E.ref_why("stringinfo", 5, E.FailedAdd("x" * 500, ((1, "m"),)), 1)
    assert "x" * 200 + "…" in long and "x" * 201 not in long
    for w in (mine, other, why, chain):
        assert "/" not in w and ".py" not in w and "tests" not in w


# ── the settle ──────────────────────────────────────────────────────────

class _World:
    """Fake tables: per table a list of intents ``(op, key, refs, bad)``;
    ``op`` "add" adds record ``key`` (refused when ``bad`` or a ref
    failed), "set" writes ``refs`` into a record. ``bad`` may be a
    function of the build count of the table."""

    def __init__(self, tables: dict[str, list[tuple]]):
        self.tables = tables
        self.failed: dict[str, dict[int, E.FailedAdd]] = {}
        self.builds: list[str] = []
        self.last: dict[str, E.TableResult] = {}

    def build(self, t: str) -> tuple[E.TableResult, set[int]]:
        n = self.builds.count(t)
        self.builds.append(t)
        res = E.TableResult(t)
        for seq, (op, key, refs, bad) in enumerate(self.tables[t]):
            if callable(bad):
                bad = bad(n)
            hit = next(((rt, rk) for rt, rk in refs
                        if rk in self.failed.get(rt, {})), None)
            if bad or hit:
                bi = _bi(1, seq, "clone_record" if op == "add" else "set",
                         new_key=key if op == "add" else None, key=key)
                res.refused.append((bi, f"own {t} {key}" if bad
                                    else f"names {hit}"))
                if hit and not bad:
                    res.ref_hits[(1, seq)] = hit
                continue
            if op == "add":
                res.added.add(key)
            for rt, rk in refs:
                res.ref_seen.setdefault(rk, set()).add(rt)
        self.last[t] = res
        got = E.failed_adds(res, set(), self.failed)
        old = self.failed.get(t, {})
        self.failed[t] = {**got, **old}
        return res, set(got) - set(old)

    def rejudge(self, u: str, new: set[int]) -> bool:
        """A value ``u`` left at a member naming table T is newly failed
        in T (the stand-in catalog names one table per value)."""
        r = self.last[u]
        return any(v in new and v in self.failed.get(rt, {})
                   for v, rts in r.ref_seen.items() for rt in rts)

    def settle(self, targets, cap=50):
        return E.settle_group(targets, self.build, self.rejudge,
                              lambda t: t, self.failed, cap=cap)


GROUP = ["iteminfo", "dropsetinfo", "multichangeinfo"]


def test_only_a_table_that_wrote_a_newly_failed_key_is_built_again():
    w = _World({
        "iteminfo": [("add", 1, [("multichangeinfo", 50)], False)],
        "dropsetinfo": [("set", 7, [("iteminfo", 2)], False)],
        "multichangeinfo": [("add", 50, [], True)],
    })
    built = w.settle(GROUP)
    assert w.builds == ["iteminfo", "dropsetinfo", "multichangeinfo",
                        "iteminfo"]
    assert set(w.failed["iteminfo"]) == {1}
    assert w.failed["iteminfo"][1].via == ("multichangeinfo", 50)
    assert w.failed["iteminfo"][1].why == "own multichangeinfo 50"
    assert built["iteminfo"].added == set()


def test_a_back_edge_builds_items_again_then_what_names_them():
    w = _World({
        "iteminfo": [("add", 1, [("multichangeinfo", 50)], False)],
        "dropsetinfo": [("set", 7, [("iteminfo", 1)], False),
                        ("set", 8, [("iteminfo", 2)], False)],
        "multichangeinfo": [("add", 50, [], True)],
    })
    built = w.settle(GROUP)
    assert w.builds == ["iteminfo", "dropsetinfo", "multichangeinfo",
                        "iteminfo", "dropsetinfo"]
    refused = [bi.seq for bi, _w in built["dropsetinfo"].refused]
    assert refused == [0]
    assert built["dropsetinfo"].ref_hits == {(1, 0): ("iteminfo", 1)}


def test_a_chain_of_failures_settles_with_the_deepest_reason():
    w = _World({
        "iteminfo": [("add", 1, [("multichangeinfo", 50)], False)],
        "dropsetinfo": [("add", 900, [], True)],
        "multichangeinfo": [("add", 50, [("dropsetinfo", 900)], False)],
    })
    w.settle(GROUP)
    assert w.failed["multichangeinfo"][50].via == ("dropsetinfo", 900)
    assert w.failed["iteminfo"][1].via == ("multichangeinfo", 50)
    assert w.failed["iteminfo"][1].why == "own dropsetinfo 900"
    assert w.builds == ["iteminfo", "dropsetinfo", "multichangeinfo",
                        "iteminfo"]


def test_the_union_of_failed_keys_only_grows_and_the_first_reason_sticks():
    w = _World({"iteminfo": [("add", 1, [], True)],
                "dropsetinfo": [], "multichangeinfo": []})
    w.failed["iteminfo"] = {1: E.FailedAdd("earlier", ((1, "mod1"),))}
    w.failed["dropsetinfo"] = {5: E.FailedAdd("kept", ((1, "mod1"),))}
    w.settle(GROUP)
    assert w.failed["iteminfo"][1].why == "earlier"
    assert set(w.failed["dropsetinfo"]) == {5}


def test_a_key_failed_early_but_added_in_the_end_is_taken_back_once():
    w = _World({
        # item 1 is refused in its first build only; item 2 names a
        # material list whose add fails, which builds iteminfo again
        "iteminfo": [("add", 1, [], lambda n: n == 0),
                     ("add", 2, [("multichangeinfo", 50)], False)],
        "dropsetinfo": [("set", 7, [("iteminfo", 1)], False)],
        "multichangeinfo": [("add", 50, [], True)],
    })
    built = w.settle(GROUP)
    assert 1 not in w.failed["iteminfo"] and 2 in w.failed["iteminfo"]
    assert built["iteminfo"].added == {1}
    assert not built["dropsetinfo"].refused
    assert w.builds == ["iteminfo", "dropsetinfo", "multichangeinfo",
                        "iteminfo", "dropsetinfo"]


def test_a_settle_that_doesnt_end_raises():
    n = iter(range(10_000))

    def build(t):
        return E.TableResult(t), {next(n)}
    with pytest.raises(RuntimeError, match="settle didn't end"):
        E.settle_group(GROUP, build, lambda u, new: True, lambda t: t, {},
                       cap=5)


# ── the closing pass (format3_apply) ────────────────────────────────────

def _closing(built, failed, snap, rejudge, live_in=None, live_any=None):
    from cdumm.engine.format3_apply import _closing_pass
    order = list(built)
    builds: list[str] = []

    def build(t):
        builds.append(t)
        snap[t] = {(s, k) for s, d in failed.items() for k in d}
        r = E.TableResult(t)
        built[t] = r
        return r, set()
    out = _closing_pass(order, built, {}, failed, snap, lambda t: t,
                        rejudge, live_in, live_any, build, cap=5)
    return builds, out


def _judging(built, failed, cats, live_in=None, live_any=None):
    """format3_apply's rejudge over the stand-in catalogs ``cats``."""
    def rejudge(u, keys):
        r = built[u]
        for v in keys & r.ref_seen.keys():
            for m in r.ref_seen[v]:
                if CAT.judge(cats[u].get(m, CAT.UNKNOWN), v, failed,
                             live_in, live_any) is not None:
                    return True
        return False
    return rejudge


def test_the_closing_pass_rebuilds_only_on_a_real_hit():
    """Key 7 of faketable fails after both tables were built: the table
    that left 7 at a member naming faketable is built again, the one
    that left it only at a member proven not a reference isn't."""
    fa = E.FailedAdd("bad", ((1, "mod1"),))
    failed: dict = {}
    snap = {"named": set(), "number": set()}
    built = {"named": E.TableResult("named"),
             "number": E.TableResult("number")}
    built["named"].ref_seen = {7: {"_ref"}}
    built["number"].ref_seen = {7: {"_count"}}
    cats = {"named": {"_ref": ("faketable",)},
            "number": {"_count": ()}}
    failed["faketable"] = {7: fa}
    builds, out = _closing(built, failed, snap, _judging(built, failed, cats))
    assert builds == ["named"] and out["builds"] == 1
    # nothing failed since: nothing is built again
    builds, out = _closing(built, failed, snap, _judging(built, failed, cats))
    assert builds == [] and out["builds"] == 0


def test_an_ambiguity_refusal_is_taken_back_when_a_later_table_adds_the_key(
        monkeypatch):
    """A change was refused at a member that may name faketable or
    othertable, when 7 was a record of neither; othertable then added
    7, so the refusal no longer holds and the table is built again."""
    cat = {"names": {"_ref": ("faketable", "othertable")}}
    monkeypatch.setattr(CAT, "load", lambda layouts: cat)
    fa = E.FailedAdd("bad", ((1, "mod1"),))
    failed = {"faketable": {7: fa}}
    live: dict[str, set[int]] = {}
    r = E.TableResult("names")
    r.ref_hits = {(1, 0): ("faketable", 7)}
    r.ref_ctx = {(1, 0): "_ref"}
    built = {"names": r}
    snap = {"names": {("faketable", 7)}}

    def live_in(t, v):
        return v in live.get(t, set())
    builds, _out = _closing(built, failed, snap, lambda u, k: False,
                            live_in, lambda v: False)
    assert builds == []                      # still refused
    built["names"] = r
    live["othertable"] = {7}
    builds, out = _closing(built, failed, snap, lambda u, k: False,
                           live_in, lambda v: False)
    assert builds == ["names"] and out["builds"] == 1


# ── the write-time check (game 2.06 bytes, a stand-in map) ──────────────

def _fx(name: str) -> bytes:
    return zlib.decompress((FX / name).read_bytes())


@pytest.fixture(scope="module")
def table():
    return _fx("interactioninfo.pabgb.zlib"), _fx("interactioninfo.pabgh.zlib")


def _fake_catalog(monkeypatch, cats: dict[str, dict[str, tuple]]):
    """The stand-in catalog (stem -> context -> entry) for every
    write policy."""
    monkeypatch.setattr(CAT, "catalog_for",
                        lambda stem, layouts: cats.get(stem, {}))


@pytest.fixture
def fake_map(monkeypatch):
    _fake_catalog(monkeypatch, {"interactioninfo": {
        "_inputKeyMapName": ("faketable",),
        "_interactionTag[]": ("faketable",),
    }})


FAILED = {"faketable": {BAD: E.FailedAdd("bad", ((1, "mod1"),))}}


def _it(field: str, op: str, new, key: int = REC, **kw) -> Format3Intent:
    return Format3Intent("", key, field, op, new, **kw)


def _build(table, *mods: list[Format3Intent], failed=FAILED,
           stem="interactioninfo", **kw) -> E.TableResult:
    batch = [E.BatchIntent(m, f"mod{m}", i, it)
             for m, its in enumerate(mods, start=1)
             for i, it in enumerate(its)]
    batch = [E.BatchIntent(bi.mod_id, bi.mod_name, n, bi.intent)
             for n, bi in enumerate(batch)]
    return E.build_table_207(f"{stem}.pabgb", *table, batch,
                             game=GAME, failed=failed, **kw)


def _tags(table, res: E.TableResult, key: int = REC) -> bytes:
    lz, why = open_lazy("interactioninfo", *table)
    assert lz is not None, why
    if not res.new_body:
        t = lz.tree(key)
    else:
        from cdumm.engine import table_codec_206 as C
        t = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                          lz.table.frame.key_size,
                          table="interactioninfo").tree(key)
    return t.children[lz.field_names().index("_interactionTag")].encode()


def test_a_set_naming_the_refused_record_is_refused(table, fake_map):
    res = _build(table, [_it("_inputKeyMapName", "set", BAD)])
    assert len(res.refused) == 1 and not res.written.get(1)
    why = res.refused[0][1]
    assert f"names faketable record {BAD}, which this mod adds" in why
    assert "(bad)" in why
    assert res.ref_hits == {(1, 0): ("faketable", BAD)}


def test_other_values_there_are_written(table, fake_map):
    res = _build(table, [_it("_inputKeyMapName", "set", 7),
                         _it("_inputKeyMapName", "set", BAD + 1,
                             key=1000341)])
    assert not res.refused, res.refused
    assert res.written == {1: 2}


def test_a_list_append_or_union_holding_it_is_refused_and_rolled_back(
        table, fake_map):
    res = _build(table, [_it("_interactionTag", "array_append", BAD),
                         _it("_interactionTag", "list_union", [5, BAD]),
                         _it("_interactionTag", "array_append", 5)])
    assert [bi.seq for bi, _w in res.refused] == [0, 1], res.refused
    lz, _w = open_lazy("interactioninfo", *table)
    van = lz.tree(REC).children[
        lz.field_names().index("_interactionTag")].encode()
    got = _tags(table, res)
    assert BAD.to_bytes(4, "little") not in got
    assert len(got) == len(van) + 4 and got.endswith((5).to_bytes(4, "little"))


@pytest.mark.parametrize("at", [0, 150, 299])
@pytest.mark.parametrize("op", ["set", "list_union", "list_merge"])
def test_one_of_many_new_elements_holding_it_is_refused(table, fake_map, op,
                                                        at):
    many = list(range(7_000, 7_300))
    assert not _build(table, [_it("_interactionTag", op, many)]).refused
    many[at] = BAD
    res = _build(table, [_it("_interactionTag", op, many)])
    assert len(res.refused) == 1 and not res.new_body, res.refused
    assert res.ref_hits == {(1, 0): ("faketable", BAD)}


def test_a_clone_naming_it_is_refused_and_its_key_counts_as_failed(
        table, fake_map):
    new = 4_000_000_777
    clone = {"source_key": REC, "new_key": new,
             "new_name": "Refs_Clone_Test",
             "patches": [{"field": "_inputKeyMapName", "new": BAD}]}
    res = _build(table, [_it("", "clone_record", None, key=0, clone=clone)])
    assert len(res.refused) == 1 and new not in res.added
    assert not res.new_body or new not in {
        r.key for r in open_lazy("interactioninfo", res.new_body,
                                 res.new_header)[0].table.records}
    got = E.failed_adds(res, set(), FAILED)
    assert got[new].via == ("faketable", BAD) and got[new].why == "bad"


def test_a_star_set_naming_it_is_refused_per_element(table, fake_map):
    res = _build(table, [_it("_interactionTag[*]", "set", BAD)])
    assert len(res.refused) == 2, res.refused
    assert all("faketable record" in w for _bi, w in res.refused)


def test_a_star_counts_in_the_mods_own_view(table):
    """Another mod's removal and insertion move the elements, and the
    star's changes still go to the game's own."""
    n = lambda *v: b"".join(x.to_bytes(4, "little") for x in v)
    lz, _w = open_lazy("interactioninfo", *table)
    van = lz.tree(REC).children[
        lz.field_names().index("_interactionTag")].encode()
    assert len(van) == 12
    star = _it("_interactionTag[*]", "set", 9)
    gone = _it("_interactionTag", "list_remove", None, index=0)
    res = _build(table, [gone], [star])
    assert not res.refused, res.refused
    assert _tags(table, res) == n(1, 9)
    new = _it("_interactionTag", "list_insert", 5, index=0)
    res = _build(table, [new], [star])
    assert not res.refused, res.refused
    assert _tags(table, res) == n(3, 5, 9, 9)


def test_the_reason_names_the_other_mod_when_it_isnt_this_one(
        table, fake_map):
    res = _build(table, [], [_it("_inputKeyMapName", "set", BAD)])
    assert len(res.refused) == 1
    why = res.refused[0][1]
    assert "which 'mod1' adds" in why
    assert "/" not in why and ".py" not in why and "tests" not in why


def _clone_naming(a: int, b: int, new: int = 4_000_000_778
                  ) -> Format3Intent:
    return _it("", "clone_record", None, key=0, clone={
        "source_key": REC, "new_key": new, "new_name": "Refs_Clone_Two",
        "patches": [{"field": "_inputKeyMapName", "new": a},
                    {"field": "_interactionTag[0]", "new": b}]})


@pytest.mark.parametrize("direct", ["name", "tag"])
def test_of_two_refused_records_the_reason_names_the_direct_cause(
        table, fake_map, direct):
    """A clone naming two refused records: one whose add failed for its
    own reason, one whose add failed through a chain that comes back to
    the clone itself. The reason names the first, whichever is met
    first (3813's items name their string, not the cycle)."""
    new = 4_000_000_778
    a, b = BAD, BAD + 1
    looped = E.FailedAdd("root", ((1, "mod1"),), via=("interactioninfo", new),
                         root=("stringinfo", 7))
    plain = E.FailedAdd("own reason", ((1, "mod1"),))
    fa = {a: plain, b: looped} if direct == "name" else {a: looped, b: plain}
    failed = {"faketable": fa, "interactioninfo": {new: plain}}
    res = _build(table, [_clone_naming(a, b, new)], failed=failed)
    assert len(res.refused) == 1, res.refused
    want = a if direct == "name" else b
    why = res.refused[0][1]
    assert f"names faketable record {want}," in why, why
    assert "(own reason)" in why and "goes back" not in why
    assert res.ref_hits == {(1, 0): ("faketable", want)}


def test_of_two_refused_records_the_shorter_chain_is_named(table, fake_map):
    """Neither chain comes back to the record: the shorter one is named,
    whichever is met first."""
    a, b = BAD, BAD + 1
    plain = E.FailedAdd("own reason", ((1, "mod1"),))
    longer = E.FailedAdd("own reason", ((1, "mod1"),),
                         via=("stringinfo", 7), root=("stringinfo", 7))
    for fa, want in (({a: plain, b: longer}, a), ({a: longer, b: plain}, b)):
        res = _build(table, [_clone_naming(a, b)],
                     failed={"faketable": fa, "stringinfo": {7: plain}})
        assert len(res.refused) == 1, res.refused
        assert f"names faketable record {want}," in res.refused[0][1]


def test_without_failed_nothing_is_refused(table, fake_map):
    res = _build(table, [_it("_inputKeyMapName", "set", BAD),
                         _it("_interactionTag", "array_append", BAD)],
                 failed=None)
    assert not res.refused and res.written == {1: 2}


def test_a_value_live_in_another_candidate_table_is_written(
        table, monkeypatch):
    _fake_catalog(monkeypatch, {"interactioninfo": {
        "_inputKeyMapName": ("faketable", "othertable")}})
    res = _build(table, [_it("_inputKeyMapName", "set", BAD)],
                 live_in=lambda t, v: t == "othertable" and v == BAD,
                 live_any=lambda v: v == BAD)
    assert not res.refused and res.written == {1: 1}, res.refused


def test_one_live_nowhere_is_refused(table, monkeypatch):
    _fake_catalog(monkeypatch, {"interactioninfo": {
        "_inputKeyMapName": ("faketable", "othertable")}})
    res = _build(table, [_it("_inputKeyMapName", "set", BAD)],
                 live_in=lambda t, v: False, live_any=lambda v: False)
    assert len(res.refused) == 1
    assert f"names faketable record {BAD}" in res.refused[0][1]
    assert res.ref_ctx == {(1, 0): "_inputKeyMapName"}


def test_a_member_with_no_catalog_entry_is_refused_only_when_live_nowhere(
        table, monkeypatch):
    _fake_catalog(monkeypatch, {"interactioninfo": {}})
    live = _build(table, [_it("_inputKeyMapName", "set", BAD)],
                  live_in=lambda t, v: False, live_any=lambda v: True)
    assert not live.refused
    nowhere = _build(table, [_it("_inputKeyMapName", "set", BAD)],
                     live_in=lambda t, v: False, live_any=lambda v: False)
    assert len(nowhere.refused) == 1
    assert f"names faketable record {BAD}" in nowhere.refused[0][1]


def test_a_member_proven_not_a_reference_is_never_refused(
        table, monkeypatch):
    _fake_catalog(monkeypatch, {"interactioninfo": {
        "_inputKeyMapName": (), "_interactionTag[]": ()}})
    res = _build(table, [_it("_inputKeyMapName", "set", BAD),
                         _it("_interactionTag", "array_append", BAD)])
    assert not res.refused and res.written == {1: 2}


def test_the_values_left_at_members_that_may_name_a_record_are_kept(
        table, fake_map):
    """``capture`` keeps what may be judged again later: only values an
    add of this Apply names, only at members that may name a record."""
    res = _build(table, [_it("_inputKeyMapName", "set", 77),
                         _it("_interactionTag", "array_append", 78)],
                 failed={}, capture=True, add_keys={77, 78, 79})
    assert res.ref_seen == {77: {"_inputKeyMapName"},
                            78: {"_interactionTag[]"}}
    res = _build(table, [_it("_inputKeyMapName", "set", 77)],
                 failed={}, capture=True, add_keys={78})
    assert res.ref_seen == {}


# ── a member's meaning switched by a tag (board) ────────────────────────
# board 1000007's first group's condition holds a struct of four
# VARIANTs (m0..m3); m1's two cases are both empty, so setting its tag
# changes only what the members beside it mean. A u16 under m0 is the
# member the stand-in catalog says names faketable when m1's tag is 1,
# and nothing when it is 0 (as the game has it).

BOARD = 1000007
CONDS = "_boardDataGroupList[0].m0.m5.v.value.m0.value"
LEAF = CONDS + ".m0.value.m0.value.value.m0[0]"
TAG = CONDS + ".m1.tag"
SMALL = 4321          # a u16 key of faketable whose add was refused


@pytest.fixture(scope="module")
def board():
    return _fx("board.pabgb.zlib"), _fx("board.pabgh.zlib")


@pytest.fixture
def board_map(monkeypatch, board):
    lz, why = open_lazy("board", *board)
    assert lz is not None, why
    ctx = CAT.ctx_of(C.get(lz.tree(BOARD), LEAF))
    assert "{m0=1,m1=0,m2=0,m3=1}" in ctx, ctx
    _fake_catalog(monkeypatch, {"board": {
        ctx: (), ctx.replace("{m0=1,m1=0,m2=0,m3=1}", "{m0=1,m1=1,m2=0,m3=1}"):
            ("faketable",)}})


BFAILED = {"faketable": {SMALL: E.FailedAdd("bad", ((1, "mod1"),))}}


def _board_tree(board, res):
    lz, _why = open_lazy("board", *board)
    if not res.new_body:
        return lz.tree(BOARD)
    return C.frame_table(res.new_body, res.new_header, lz.table.fields,
                         lz.table.frame.key_size, table="board").tree(BOARD)


def test_a_tag_switched_in_a_later_intent_is_refused(board, board_map):
    """T1: the payload is written under the tag where it names nothing;
    the intent switching the tag is refused, the payload stays."""
    res = _build(board, [_it(LEAF, "set", SMALL, key=BOARD),
                         _it(TAG, "set", 1, key=BOARD)],
                 failed=BFAILED, stem="board")
    assert [bi.seq for bi, _w in res.refused] == [1], res.refused
    assert f"names faketable record {SMALL}" in res.refused[0][1]
    t = _board_tree(board, res)
    assert C.get_value(t, LEAF) == SMALL and C.get_value(t, TAG) == 0


def test_a_tag_switched_by_another_mod_is_refused(board, board_map):
    """T2: mod 1 writes the payload, mod 2 switches the tag: mod 2's
    switch is refused, and the reason names the add's mod."""
    res = _build(board, [_it(LEAF, "set", SMALL, key=BOARD)],
                 [_it(TAG, "set", 1, key=BOARD)], failed=BFAILED,
                 stem="board")
    assert [(bi.mod_id, bi.seq) for bi, _w in res.refused] == [(2, 1)]
    assert "which 'mod1' adds" in res.refused[0][1]
    assert C.get_value(_board_tree(board, res), TAG) == 0


def test_a_payload_written_after_the_tag_is_refused(board, board_map):
    """T3: the tag first, then the payload: the payload is refused."""
    res = _build(board, [_it(TAG, "set", 1, key=BOARD),
                         _it(LEAF, "set", SMALL, key=BOARD)],
                 failed=BFAILED, stem="board")
    assert [bi.seq for bi, _w in res.refused] == [1], res.refused
    t = _board_tree(board, res)
    assert C.get_value(t, TAG) == 1 and C.get_value(t, LEAF) != SMALL


def test_the_audit_finds_nothing_after_a_refused_switch(
        board, board_map, monkeypatch):
    monkeypatch.setattr(E, "AUDIT", True)
    res = _build(board, [_it(LEAF, "set", SMALL, key=BOARD),
                         _it(TAG, "set", 1, key=BOARD)],
                 failed=BFAILED, stem="board")
    assert len(res.refused) == 1 and res.audit_hits == []
