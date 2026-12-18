"""Name resolution for game 2.07 Format 3 paths (``table_names_207``).

Needs no game install: every alias in ``table_aliases_207`` is resolved
against the shipped 2.07 layout (``schemas/layouts/2.07.json``) on
default-valued nodes, and must land on a node that exists, with a view
that fits inside its value; the refusal texts are checked on the same
nodes.
"""
from __future__ import annotations

import itertools

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.table_aliases_207 import ALIASES, aliases_for
from cdumm.semantic import build_layouts as BL

BUILD = "2.07"


def _fields(cls: str) -> list[tuple[str, str]]:
    b = next(b for b in BL.builds() if b.build == BUILD)
    return list(b.fields[cls])


def _mk(opt: C.Node) -> None:
    C.set_node(opt.children[0], 1)


def _record(cls: str) -> C.Node:
    fields = _fields(cls)
    payload = b"".join(C.default_node(d).encode() for _n, d in fields)
    return C.decode_record(fields, payload)


def _element(cls: str, shape: str) -> C.Node:
    """A default element of the list ``shape`` (``Cls.field[]``)."""
    field = shape.split(".", 1)[1].rstrip("[]")
    desc = dict(_fields(cls))[field]
    node = C.default_node(desc)
    assert node.kind == C.LIST, shape
    return C.default_node(node.plan[1])


def _shape_node(cls: str, shape: str) -> C.Node:
    """A default node of ``shape`` (``Cls.field``, ``Cls.field[].m0.m1``,
    ...): optionals are made present, a list step is a default element."""
    import re
    rest = shape.split(".", 1)[1]
    head = re.match(r"[^.\[]+", rest).group(0)
    node = C.default_node(dict(_fields(cls))[head])
    for step in re.findall(r"\[\]|\.[^.\[]+", rest[len(head):]):
        if node.kind == C.OPT:
            _mk(node)
            node = node.children[1]
        if step == "[]":
            assert node.kind == C.LIST, shape
            node = C.default_node(node.plan[1])
        else:
            node = node.child(step[1:])
    return node


def _resolve(cls: str, tree: C.Node, path: str, **kw) -> N.Resolved:
    return N.resolve(cls=cls, build=BUILD, game="game 2.07.03",
                     stem=cls.lower(), field_names=[n for n, _ in
                                                    _fields(cls)],
                     tree=tree, path=path, **kw)


def test_tokenize():
    assert N.tokenize("a.b[3].c") == ["a", "b", 3, "c"]
    assert N.tokenize("_list[-1].#2") == ["_list", -1, "#2"]
    with pytest.raises(N.NameRefused):
        N.tokenize("[0].a")


def _class_aliases():
    for cls, spec in aliases_for(BUILD).items():
        if cls.startswith("__"):
            continue
        yield cls, spec


@pytest.mark.parametrize("cls", sorted(c for c, _ in _class_aliases()))
def test_every_alias_lands_on_a_node(cls):
    spec = aliases_for(BUILD)[cls]
    tree = _record(cls)
    for name, ent in spec.get("fields", {}).items():
        if isinstance(ent, dict) and "path" not in ent:
            # a name with no 2.07 place: refused with its reason
            with pytest.raises(N.NameRefused, match=ent["why"][:20]):
                _resolve(cls, tree, name, create=_mk)
            continue
        r = _resolve(cls, tree, name, create=_mk)
        assert r.node is not None, (cls, name)
    for shape, members in spec.get("members", {}).items():
        elem = _shape_node(cls, shape)
        for name, ent in members.items():
            if isinstance(ent, dict) and "path" not in ent \
                    and "view" not in ent:
                # a name with no 2.07 place: refused with its reason
                with pytest.raises(N.NameRefused, match=ent["why"][:20]):
                    N.resolve_in(cls=cls, build=BUILD, node=elem,
                                 shape=shape, path=name, create=_mk)
                continue
            if isinstance(ent, dict) and ent.get("when"):
                # a name for one variant case: a default element is case
                # 0, so it is refused there with the case it needs
                wpath, want = ent["when"]
                with pytest.raises(N.NameRefused,
                                   match=f"only where {wpath} is {want}"):
                    N.resolve_in(cls=cls, build=BUILD, node=elem,
                                 shape=shape, path=name, create=_mk)
                continue
            r = N.resolve_in(cls=cls, build=BUILD, node=elem, shape=shape,
                             path=name, create=_mk)
            assert r.node is not None, (shape, name)
    for shape, views in spec.get("views", {}).items():
        base = _shape_node(cls, shape)
        if base.kind == C.OPT:
            _mk(base)
            base = base.children[1]
        size = len(base.encode())
        seen: dict[int, tuple[int, str]] = {}
        groups: dict[str, set] = {}
        for name, v in views.items():
            off, ntype = v["view"]
            if v.get("group"):
                groups.setdefault(v["group"], set()).add(ntype)
            width = N.View(off, ntype).width
            assert off + width <= size, (shape, name, off, width, size)
            # Two names at one offset must be the same view (synonyms).
            if off in seen:
                assert seen[off] == (width, ntype), (shape, name)
            seen[off] = (width, ntype)
        # A group's views are one number type (one value held n times).
        assert all(len(t) == 1 for t in groups.values()), (shape, groups)
        # Distinct views don't overlap.
        spans = sorted((o, o + w) for o, (w, _t) in seen.items())
        for (_a0, a1), (b0, _b1) in itertools.pairwise(spans):
            assert a1 <= b0, (shape, spans)


def test_reader_aliases_land_in_every_stock_row_member():
    shape = "StoreInfo._stockDataList[]"
    elem = _element("StoreInfo", shape)
    for name in ALIASES[BUILD]["__readers__"]["sub_1424B1080"]:
        r = N.resolve_in(cls="StoreInfo", build=BUILD, node=elem,
                         shape=shape, path=f"value.{name}", create=_mk)
        assert r.node is not None, name


def test_stock_row_paths_resolve_to_codec_paths():
    tree = _record("StoreInfo")
    lst = _resolve("StoreInfo", tree, "_stockDataList").node
    C.list_append(tree, "_stockDataList")
    assert len(lst.children) == 1
    r = _resolve("StoreInfo", tree, "stock_data_list[0].value.payload.body",
                 index_fn=lambda lst_, i: (lst_.children[i], i), create=_mk)
    assert r.path == "_stockDataList[0].m12.v.value.v.m1.value"
    assert r.top_name == "_stockDataList"
    assert not r.positional
    r = _resolve("StoreInfo", tree, "stock_data_list[0].value.raw_e",
                 index_fn=lambda lst_, i: (lst_.children[i], i), create=_mk)
    assert r.positional == ["raw_e"]
    r = _resolve("StoreInfo", tree, "stock_data_list[0].value.disc",
                 index_fn=lambda lst_, i: (lst_.children[i], i), create=_mk)
    assert r.transform == "disc_tag"
    r = _resolve("StoreInfo", tree, "buyable_stock_count")
    assert r.path == "_buyableStockCount"


def test_refusals_name_what_is_known():
    tree = _record("StoreInfo")
    C.list_append(tree, "_stockDataList")
    idx = (lambda lst_, i: (lst_.children[i], i))
    with pytest.raises(N.NameRefused) as e:
        _resolve("StoreInfo", tree, "stok_data_list")
    assert "_stockDataList" in str(e.value)
    with pytest.raises(N.NameRefused) as e:
        _resolve("StoreInfo", tree, "stock_data_list[0].raw_zz",
                 index_fn=idx)
    assert "raw_c" in str(e.value) and "m0" in str(e.value)

    def strict(lst_, i):
        if not 0 <= i < len(lst_.children):
            raise N.NameRefused(f"has {len(lst_.children)} element(s)")
        return lst_.children[i], i
    with pytest.raises(N.NameRefused) as e:
        _resolve("StoreInfo", tree, "stock_data_list[5].raw_c",
                 index_fn=strict)
    assert "1 element" in str(e.value)


def test_opt_without_value_needs_create():
    tree = _record("StoreInfo")
    C.list_append(tree, "_stockDataList")
    idx = (lambda lst_, i: (lst_.children[i], i))
    # m15 (sub_data) is an optional; a member of it can't be reached
    # while it holds no value, unless the caller may create it.
    with pytest.raises(N.NameRefused) as e:
        _resolve("StoreInfo", tree, "stock_data_list[0].sub_data.m1",
                 index_fn=idx)
    assert "no value" in str(e.value)
    r = _resolve("StoreInfo", tree, "stock_data_list[0].sub_data.m1",
                 index_fn=idx, create=_mk)
    assert r.path == "_stockDataList[0].m15.value.m1"


def test_run_together_spelling_finds_one_field():
    # DMM's ``equipablehash`` is ``_equipAbleHash``: the layout name with
    # its case and leading ``_`` ignored, when one field has it
    tree = _record("ItemInfo")
    r = _resolve("ItemInfo", tree, "equipablehash")
    assert r.top_name == "_equipAbleHash"
    with pytest.raises(N.NameRefused):
        _resolve("ItemInfo", tree, "equipable")


def test_keep_only_member_is_marked():
    tree = _record("ItemInfo")
    r = _resolve("ItemInfo", tree, "docking_child_data.is_bag_docking",
                 create=_mk)
    assert r.keep == ["is_bag_docking"] and not r.positional
    # under the bar for a two-valued flag (35 off): keep-only too
    r = _resolve("ItemInfo", tree, "docking_child_data.is_player_only",
                 create=_mk)
    assert r.keep == ["is_player_only"] and not r.positional
    r = _resolve("ItemInfo", tree, "docking_child_data.is_summoner_team",
                 create=_mk)
    assert not r.keep and not r.positional


def test_export_specs_are_found():
    assert N.raw_field_spec(BUILD, "SkillInfo", "_buff_data_raw")
    assert "dmm76" in N.grammars_for(BUILD, "CharacterInfo")
    spec = N.list_set_spec(BUILD, "ItemInfo", "ItemInfo._prefabDataList[]")
    assert spec["hidden"] == ["m8", 3]
