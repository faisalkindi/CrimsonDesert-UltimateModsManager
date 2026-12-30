"""Format 3 field paths on game 2.06+ tables, resolved to codec paths.

The 2.07 layout names a table's top-level fields (``_stockDataList``)
but not the members of the structs below them (the codec calls them
``m0``, ``m1``, ...). Mods name both the way their tools do: DMM's
snake_case (``stock_data_list[3].raw_c``), the old CDUMM writers'
names (``value.payload.body``, ``cooltime.b``), or the codec's own
spelling (``_stockDataList[3].m3``). ``resolve`` walks one component at
a time against a decoded record and answers with the node the path
names, the codec path to it, and how a value is written there.

Top level, first hit wins: a per-table field alias
(``table_aliases_207``), then ``format3_206._field_index``'s spellings
(exact, ``_`` + name, snake to camel, both; the executable's full names
for the layout's cut-down ones; then case and ``_`` ignored, and the
words the game misspells put right, ``MISSPELT``), then ``#n``
(position).

Below it: member aliases by shape (``StoreInfo._stockDataList[]``) or
by shared reader (``sub_1424B1080``), longest dotted name first; views
of a fixed blob or integer (``fixed_material_data_list[0].count``);
then the codec's names (``mK``, ``#K``, ``v``, ``flag``, ``value``,
``tag``, ``pre``, ``category``/``index``/``text``). An optional is
stepped through when the next name isn't its own (``flag``/``value``),
and so is a reader's single ``v`` member and a variant's payload. An
alias that isn't proven on the game's bytes (``status: positional``)
resolves, so the refusal can name it, but is never written.
"""
from __future__ import annotations

import difflib
import functools
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from cdumm.engine import condition_tree_207 as CT
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_aliases_207 import aliases_for

__all__ = ["NameRefused", "Resolved", "View", "resolve", "resolve_top",
           "tokenize"]


class NameRefused(ValueError):
    """A path that names nothing writable, with the reason."""


class UnknownMember(NameRefused):
    """The value there has no part of that name; another case of a variant
    on the way may have one."""


class OtherCase(NameRefused):
    """A name of another case of the variant there (an alias's ``when``)."""


@dataclass(frozen=True)
class View:
    """A named part of a fixed blob or integer: ``width`` bytes at
    ``offset``, read as ``ntype`` (u8/u16/u32/u64/i8../i64/f32/f64)."""

    offset: int
    ntype: str

    @property
    def width(self) -> int:
        return int(self.ntype[1:]) // 8


@dataclass
class Resolved:
    node: C.Node
    path: str                       # codec path from the record root
    top: int                        # top-level field index
    top_name: str                   # its layout name
    shape: str                      # Cls.field[].mK ... (indices left out)
    view: View | None = None
    ntype: str | None = None        # declared number type (alias)
    transform: str | None = None    # "fixed24", "zero_flag", "disc_tag", ...
    positional: list[str] = field(default_factory=list)
    #: name -> why the alias isn't verified (its ``why``), when it says
    why: dict[str, str] = field(default_factory=dict)
    #: (list node, element node) for every index step, in order.
    indexed: list[tuple[C.Node, C.Node]] = field(default_factory=list)
    #: the views of the value that hold one value together (``view`` is
    #: one of them): a write sets them all
    group: tuple[View, ...] = ()
    #: the path as the mod named it
    display: str = ""
    #: why a write here is refused (a name proven only for some values
    #: of another member, ``write_when``); a read is fine
    write_refusal: str = ""
    #: a check the written value must pass once the batch is applied
    #: (``text_is_index``)
    check: str = ""
    #: names placed by position only that take just the value their slot
    #: already holds (``keep_ok``): a write that changes a byte is refused
    keep: list[str] = field(default_factory=list)
    #: (name, values, why): names proven only for some values (``only``),
    #: so a write of any other is refused
    only: list[tuple[str, tuple, str]] = field(default_factory=list)
    #: (name, table, values taken that are no key, whether a key it lacks is one of
    #: an older game version): names whose value is a key of that table
    #: (``ref``)
    refs: list[tuple[str, str, tuple[int, ...], bool]] = field(default_factory=list)
    #: names that make the struct they are in only together with all of its
    #: other members (``whole_only``)
    whole_only: list[str] = field(default_factory=list)
    #: what the Apply says about a write by this name (``note``)
    note: str = ""
    #: the value a ``keep`` name may give when a mod builds the whole
    #: struct it is in (``fresh``), as a 1-tuple
    fresh: tuple = ()
    #: the members of ``node`` the name stands for (``spread``): a write
    #: gives one value to each
    spread: tuple[str, ...] = ()
    #: the part of the condition ``node`` that is meant (``left``,
    #: ``right``, ``child`` steps); empty for the whole
    parts: tuple[str, ...] = ()


_TOK = re.compile(r"\[(-?\d+)\]|\.?([^.\[\]\s]+)")


def tokenize(path: str) -> list[str | int]:
    """``a.b[3].c`` -> ``["a", "b", 3, "c"]``; ``#5`` stays a name."""
    out: list[str | int] = []
    pos = 0
    path = path.strip()
    while pos < len(path):
        m = _TOK.match(path, pos)
        if m is None or m.end() == pos:
            raise NameRefused(f"can't read the path {path!r} at {pos}")
        if m.group(1) is not None:
            out.append(int(m.group(1)))
        else:
            out.append(m.group(2))
        pos = m.end()
    if not out or not isinstance(out[0], str):
        raise NameRefused(f"the path {path!r} doesn't start with a field "
                          f"name")
    return out


def _bare(desc: str) -> str:
    return desc.rsplit("/", 1)[-1]


#: Words the game itself misspells in its field names (all of those of
#: layout 2.07; the executable's own messages spell them so too), and the
#: word each one is. DMM corrects some of them and keeps others:
#: ``complete_description`` for ``_complteDescription``, but
#: ``nee_slot_count`` for ``_neeSlotCount``.
MISSPELT = {
    "achor": "anchor", "alway": "always", "balace": "balance",
    "blance": "balance", "complte": "complete",
    "enviornment": "environment", "frquency": "frequency",
    "mercenarye": "mercenary", "nee": "need", "overried": "override",
    "pallete": "palette", "radgoll": "ragdoll", "threashold": "threshold",
}
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")


def corrected(name: str) -> str:
    """The layout's field ``name`` with the words the game misspells put
    right (``_complteDescription`` -> ``_completeDescription``)."""
    def fix(m: re.Match) -> str:
        w = m.group()
        good = MISSPELT.get(w.lower())
        return w if good is None else \
            good.capitalize() if w[0].isupper() else good
    return _WORD.sub(fix, name)


def resolve_top(cls: str, field_names: list[str], name: str, build: str,
                game: str, stem: str) -> int:
    """Index of top-level field ``name`` of ``cls``; ``NameRefused``
    with the table's fields when it names none (or is ambiguous)."""
    return _resolve_top(cls, tuple(field_names), name, build, game, stem)


@functools.lru_cache(maxsize=4096)
def _resolve_top(cls: str, field_names: tuple[str, ...], name: str,
                 build: str, game: str, stem: str) -> int:
    from cdumm.engine import format3_206 as F
    twins = F._truncated_twins(cls, name)
    if twins:
        raise NameRefused(
            f"{name!r} is ambiguous on {stem}. The layout keeps this name "
            f"cut down from the executable's, and {len(twins)} fields "
            f"share it; name the one you mean: "
            f"{', '.join(repr(n) for n in twins)}")
    if name in field_names:
        return field_names.index(name)
    m = re.fullmatch(r"#(\d+)", name)
    if m:
        i = int(m.group(1))
        if i < len(field_names):
            return i
        raise NameRefused(f"{stem} has {len(field_names)} fields; there is "
                          f"no field #{i}")

    _S = SimpleNamespace(fields=[SimpleNamespace(name=n) for n in field_names])
    idx = F._field_index(_S, name, cls)
    if idx is None:
        # DMM's run-together spellings (``equipablehash`` for
        # ``_equipAbleHash``) and its words for capitals in a row
        # (``show_ui_intimacy`` for ``_showUIIntimacy``): the layout's
        # name letter for letter, with case and ``_`` ignored, when
        # exactly one field has it
        low = name.lower().replace("_", "")
        same = [i for i, n in enumerate(field_names)
                if n.lower().replace("_", "") == low]
        if not same:
            # ... or that name spelled right where the game misspells it
            same = [i for i, n in enumerate(field_names)
                    if corrected(n).lower().replace("_", "") == low]
        if len(same) == 1:
            idx = same[0]
    if idx is None:
        idx2 = F._field_index(_S, f"{name}#2", cls)
        if idx2 is not None:
            spelled = field_names[idx2]
            raise NameRefused(
                f"{name!r} is ambiguous on {stem}. The record's own name is "
                f"in the .pabgh, which a Format 3 field write doesn't change; "
                f"the payload field the game also calls "
                f"{spelled.split('#')[0]!r} is addressed as {spelled!r}")
    if idx is None:
        near = difflib.get_close_matches(name, field_names, n=12, cutoff=0.0)
        shown = near[:12]
        more = "" if len(field_names) <= 12 else ", ..."
        raise NameRefused(
            f"{stem} has no field {name!r} on {game} ({cls}'s fields: "
            f"{', '.join(shown)}{more}). Spell it as the layout does or in "
            f"DMM's snake_case")
    return idx


def _alias_entry(raw: Any) -> dict:
    if isinstance(raw, str):
        return {"path": raw}
    return dict(raw)


def _ref(name: str, ent: dict) -> tuple[str, str, tuple, bool]:
    """``Resolved.refs``' entry for the alias entry ``ent``. ``none`` lists
    the values the game holds there that are no key; without it every value
    has to be one."""
    return name, ent["ref"], tuple(ent.get("none", ())), bool(ent.get("gone"))


#: A LocalizableString is a category, an index and one text, and DMM names
#: them ``category``, ``index`` and ``default`` in every table. Like
#: iteminfo's, the text is taken only as the text of its own index.
_LOCALIZABLE = {"default": {"path": "text", "check": "text_is_index"}}


def _members_for(al: dict, shape: str, node: C.Node) -> dict:
    out: dict = {}
    reader = None
    if node.kind == C.STRUCT and node.names == ("v",):
        reader = _bare(node.desc)
    if reader is not None:
        out.update(al.get("__readers__", {}).get(reader, {}))
    if node.kind == C.STRUCT and _bare(node.desc) == "LocalizableString":
        out.update(_LOCALIZABLE)
    out.update(al.get("members", {}).get(shape, {}))
    if any(isinstance(e, dict) and "case" in e for e in out.values()):
        tag = _case_of(node)
        out = {k: e for k, e in out.items()
               if not isinstance(e, dict) or e.get("case", tag) == tag}
    return out


def _case_of(node: C.Node) -> int | None:
    """The tag of the nearest variant above ``node``, or None."""
    n = node.parent
    while n is not None and n.kind != C.VARIANT:
        n = n.parent
    return int(n.children[0].value) if n is not None and n.children \
        else None


IndexFn = Callable[[C.Node, int], tuple[C.Node, int]]
CreateFn = Callable[[C.Node], None]


def _class_aliases(build: str, cls: str) -> dict:
    al_all = aliases_for(build)
    al = dict(al_all.get(cls, {}))
    al["__readers__"] = al_all.get("__readers__", {})
    return al


def member_entry(build: str, cls: str, shape: str, node: C.Node,
                 name: str) -> dict | None:
    """The alias entry of member ``name`` of ``node`` (shape ``shape``),
    or None."""
    raw = _members_for(_class_aliases(build, cls), shape, node).get(name)
    return None if raw is None else _alias_entry(raw)


def members_at(build: str, cls: str, shape: str, node: C.Node
               ) -> dict[str, dict]:
    """The alias entries of the names of ``node``'s parts."""
    return {k: _alias_entry(e) for k, e in _members_for(
        _class_aliases(build, cls), shape, node).items()}


def member_names(build: str, cls: str, shape: str, node: C.Node) -> list[str]:
    """The names a mod may use for the parts of ``node``."""
    return list(_members_for(_class_aliases(build, cls), shape, node))


def only_whole(build: str, cls: str, shape: str, node: C.Node) -> bool:
    """Whether every name of ``node``'s members is ``whole_only``: a record
    without it gets it only with all of them."""
    ents = _members_for(_class_aliases(build, cls), shape, node).values()
    return bool(ents) and all(
        _alias_entry(e).get("whole_only") for e in ents)


def name_of(build: str, cls: str, shape: str, node: C.Node,
            member: str) -> str:
    """The name a mod gives ``member`` of ``node`` by, or ``member``."""
    for name, raw in _members_for(_class_aliases(build, cls), shape,
                                  node).items():
        if _alias_entry(raw).get("path") == member:
            return name
    return member


def grammars_for(build: str, cls: str) -> dict:
    """The export grammars of ``cls`` (``grammars``): name -> markers
    and field renames."""
    return dict(_class_aliases(build, cls).get("grammars", {}))


def raw_field_spec(build: str, cls: str, name: str) -> dict | None:
    """How a raw byte region named ``name`` (``raw_fields``) is placed in
    a record of ``cls``, or None."""
    return _class_aliases(build, cls).get("raw_fields", {}).get(name)


def list_set_spec(build: str, cls: str, shape: str) -> dict | None:
    """How a whole-list set of ``shape`` (``Cls.field[]``) is read when
    the mod's export shows only some elements (``list_sets``), or None."""
    return _class_aliases(build, cls).get("list_sets", {}).get(shape)


def new_element_spec(build: str, cls: str, shape: str) -> dict | None:
    """How a new element of ``shape`` built from a mod's names is
    completed (``new_elements``), or None."""
    return _class_aliases(build, cls).get("new_elements", {}).get(shape)


#: a field's descriptor when it is one number
_NUMBER = re.compile(r"[uif](?:8|16|32|64)")


def tables_with(paths: Iterable[str]) -> list[str]:
    """The tables of the game that have every field of ``paths`` (for a mod
    that doesn't say which table it changes): each path is a name of the
    table's class, and a path into a field goes into one that isn't a
    number."""
    return list(_tables_with(tuple(sorted(set(paths)))))


@functools.lru_cache(maxsize=256)
def _tables_with(paths: tuple[str, ...]) -> tuple[str, ...]:
    from cdumm.semantic.build_layouts import builds
    by_name = {b.build: b for b in builds()}
    out: dict[str, bool] = {}
    # a table in both is laid out as in the later one
    for build in ("2.07.02", "2.07"):
        b = by_name[build]
        for stem, pin in b.tables.items():
            if stem not in out:
                out[stem] = all(_has_field(build, pin.cls, stem,
                                           b.fields[pin.cls], p)
                                for p in paths)
    return tuple(stem for stem, has in out.items() if has)


def _has_field(build: str, cls: str, stem: str,
               fields: list[tuple[str, str]], path: str) -> bool:
    """Whether ``path`` starts in a field of ``cls``, by the names
    :func:`resolve` and the raw and export names take."""
    al = _class_aliases(build, cls)
    known = al.get("fields", {})
    if path in known or path in al.get("raw_fields", {}) or any(
            path in g.get("fields", {})
            for g in al.get("grammars", {}).values()):
        return True
    try:
        comps = tokenize(path)
        for j in range(len(comps), 0, -1):
            if not all(isinstance(p, str) for p in comps[:j]):
                continue
            entry = known.get(".".join(comps[:j]))
            if entry is not None:
                to = _alias_entry(entry).get("path")
                if to is None:      # a name of the table without a place
                    return True
                comps = tokenize(to) + comps[j:]
                break
        desc = fields[resolve_top(cls, [n for n, _d in fields], comps[0],
                                  build, "", stem)][1]
    except NameRefused:
        return False
    return len(comps) == 1 or not _NUMBER.fullmatch(desc)


def cased_spec(build: str, cls: str, shape: str) -> dict | None:
    """How a new element of ``shape`` that is a variant is built from a
    mod's names (``cased``), or None."""
    return _class_aliases(build, cls).get("cased", {}).get(shape)


def level_list(build: str, cls: str, shape: str) -> str | None:
    """The one member of an element of ``shape`` that mods leave out of
    their paths: the list the element is (``levels``)."""
    return _class_aliases(build, cls).get("levels", {}).get(shape)


def constants_for(build: str, cls: str, shape: str) -> dict:
    """The members of an element of ``shape`` that hold one value on every
    element of the game's table (``constants``): member -> value."""
    return dict(_class_aliases(build, cls).get("constants", {}).get(shape, {}))


def whole_spec(build: str, cls: str, shape: str) -> dict | None:
    """How a new element of ``shape`` that is one struct is held to name
    every member of it (``whole``), or None."""
    return _class_aliases(build, cls).get("whole", {}).get(shape)


def new_element_specs(build: str, cls: str) -> dict:
    """Every ``new_elements`` entry of ``cls``: shape -> spec."""
    return dict(_class_aliases(build, cls).get("new_elements", {}))


def new_record_spec(build: str, cls: str) -> dict | None:
    """What a record of ``cls`` built from its fields alone is held to
    beyond the rules measured on the table (``new_record``), or None."""
    return _class_aliases(build, cls).get("new_record")


def totals_spec(build: str, cls: str) -> dict:
    """Top-level fields of ``cls`` that hold the sum of a member of a
    list's elements (``totals``): field -> (list field, member path)."""
    return dict(_class_aliases(build, cls).get("totals", {}))


def views_for(build: str, cls: str, shape: str) -> dict:
    """The named parts of a fixed value of ``shape`` (name -> entry)."""
    return dict(_class_aliases(build, cls).get("views", {}).get(shape, {}))


def moved_to(al: dict, top_name: str, comps: list, node: C.Node, game: str,
             path: str) -> str | None:
    """The list that holds what a mod's tool shows as the member
    ``comps[2]`` of an element of the list ``top_name`` (``moved``), or
    None when the name means that list. ``node`` is that list."""
    moved = al.get("moved", {}).get(top_name)
    if not moved or len(comps) != 3 or isinstance(comps[1], str) \
            or comps[2] not in moved["members"]:
        return None
    if node.children:
        raise NameRefused(
            f"the mission's list of branches holds {path} on {game}, and "
            f"this mission has stages of its own too, so which of the two "
            f"lists the mod means isn't known")
    return moved["to"]


def resolve(*, cls: str, build: str, game: str, stem: str,
            field_names: list[str], tree: C.Node, path: str,
            index_fn: IndexFn | None = None,
            create: CreateFn | None = None) -> Resolved:
    """The node ``path`` names in ``tree`` (a record of ``cls``).

    ``index_fn(list_node, i)`` turns a mod's index into ``(element,
    position)`` (the batch ledger keeps each mod's indices stable); by
    default it is the list's own position ``i``. ``create(opt)`` is
    called for an absent optional on the way, and must make it present
    (zero value) so the path can go on; without it an absent optional
    is refused.
    """
    comps = tokenize(path)
    al = _class_aliases(build, cls)
    pending: dict = {}
    fmap = al.get("fields", {})
    for j in range(len(comps), 0, -1):
        part = comps[:j]
        if not all(isinstance(p, str) for p in part):
            continue
        key = ".".join(part)
        if key in fmap and fmap[key] != key:
            pending = _alias_entry(fmap[key])
            pending["_key"] = key
            if "path" not in pending:
                # a name a mod uses that has no 2.07 place
                raise NameRefused(
                    f"{key!r} isn't written on {game}: "
                    f"{pending.get('why', 'it has no place on this layout')}")
            comps = tokenize(pending["path"]) + comps[j:]
            break
    top = resolve_top(cls, field_names, comps[0], build, game, stem)
    top_name = field_names[top]
    node = tree.children[top]
    to = moved_to(al, top_name, comps, node, game, path)
    if to is not None:
        comps = [to, *comps[1:]]
        top = resolve_top(cls, field_names, comps[0], build, game, stem)
        top_name = field_names[top]
        node = tree.children[top]
    codec: list[str] = [top_name]
    shape = f"{cls}.{top_name}"
    res = Resolved(node, top_name, top, top_name, shape)
    if pending:
        if pending.get("status", "verified") != "verified":
            res.positional.append(pending["_key"])
            if pending.get("why"):
                res.why[pending["_key"]] = pending["why"]
        res.ntype = pending.get("type")
        res.transform = pending.get("transform")
        if pending.get("ref"):
            res.refs.append(_ref(pending["_key"], pending))
    elif len(comps) == 1 and isinstance(fmap.get(top_name), dict) \
            and fmap[top_name].get("path") == top_name:
        # the layout's field itself has an entry (its number type, the
        # table it names): it holds whichever name the mod reached it by
        ent = _alias_entry(fmap[top_name])
        res.ntype = ent.get("type")
        if ent.get("ref"):
            res.refs.append(_ref(comps[0], ent))
    # (a yes or no kept as a number: its values are the mod's, not the
    # field's, so the mod's name says which was given)
    shown = pending["_key"] if res.transform == "zero_flag" else comps[0]
    return _walk(res, al, node, codec, shape, comps, 1, shown, index_fn,
                 create)


def resolve_in(*, cls: str, build: str, node: C.Node, shape: str,
               path: str, prefix: str = "",
               index_fn: IndexFn | None = None,
               create: CreateFn | None = None) -> Resolved:
    """``resolve`` from ``node`` (whose shape is ``shape``, e.g. a list
    element ``StoreInfo._stockDataList[]``) instead of a record root;
    ``prefix`` is the codec path to ``node``."""
    comps = tokenize(path)
    al = _class_aliases(build, cls)
    res = Resolved(node, prefix, -1, "", shape)
    return _walk(res, al, node, [prefix], shape, comps, 0, prefix or shape,
                 index_fn, create)


def _walk(res: Resolved, al: dict, node: C.Node, codec: list[str],
          shape: str, comps: list, i: int, display: str,
          index_fn: IndexFn | None, create: CreateFn | None) -> Resolved:
    raw_codec = 0     # how many coming components are codec spellings
    while i < len(comps):
        c = comps[i]
        k = node.kind
        if k == C.OPT and c != "flag" \
                and (c != "value" or len(node.children) == 1):
            if len(node.children) == 1:
                if create is None:
                    raise NameRefused(
                        f"{display} holds no value (its optional value "
                        f"isn't set in this record)")
                create(node)
            node = node.children[1]
            codec.append(".value")
            if c == "value":
                i += 1
            continue
        if isinstance(c, int):
            if k in (C.LIST, C.ARRAY):
                if index_fn is not None and k == C.LIST:
                    node2, pos = index_fn(node, c)
                else:
                    n = len(node.children)
                    pos = c + n if c < 0 else c
                    if not 0 <= pos < n:
                        raise NameRefused(
                            f"{display} has {n} element(s); there is no "
                            f"element {c}")
                    node2 = node.children[pos]
                res.indexed.append((node, node2))
                node = node2
                codec.append(f"[{pos}]")
                shape += "[]"
                display += f"[{c}]"
                raw_codec = max(0, raw_codec - 1)
                i += 1
                continue
            if k == C.STRUCT and node.names == ("v",):
                node = node.children[0]
                codec.append(".v")
                continue
            if k == C.VARIANT and len(node.children) == len(node.plan[1]):
                node = node.children[-1]
                codec.append(".value")
                continue
            if k == C.STRUCT and node.names == (al.get("levels", {}).get(
                    shape),):
                # a level is a struct holding only its list
                codec.append(f".{node.names[0]}")
                shape += f".{node.names[0]}"
                node = node.children[0]
                continue
            raise NameRefused(f"{display} is a {node.kind_name}, not a list, "
                              f"so it has no element {c}")
        # a name
        if raw_codec == 0 and k == C.STRUCT:
            amap = _members_for(al, shape, node)
            hit = None
            for j in range(len(comps), i, -1):
                part = comps[i:j]
                if not all(isinstance(p, str) for p in part):
                    continue
                key = ".".join(part)
                if key in amap:
                    hit = (j, _alias_entry(amap[key]), key)
                    break
            if hit is not None:
                j, ent, key = hit
                if ent.get("by"):
                    # a name whose place depends on a variant's case
                    wpath, cases = ent["by"]
                    got = _peek(node, wpath)
                    if got not in cases:
                        raise NameRefused(
                            f"{display}.{key} is proven only where {wpath} "
                            f"is {' or '.join(map(str, sorted(cases)))}, and "
                            f"here it is {got}: {ent.get('why', '')}"
                            .rstrip(": "))
                    ent = {**ent, **cases[got]}
                if ent.get("ref"):
                    res.refs.append(_ref(key, ent))
                if ent.get("whole_only"):
                    res.whole_only.append(key)
                if ent.get("note"):
                    res.note = ent["note"]
                if ent.get("when"):
                    # a name that holds only for one case of a variant
                    wpath, want = ent["when"]
                    got = _peek(node, wpath)
                    if got != want:
                        raise OtherCase(
                            f"{display}.{key} is proven only where {wpath} "
                            f"is {want}, and here it is {got}: "
                            f"{ent.get('why', '')}".rstrip(": "))
                if ent.get("write_when"):
                    # a name proven only where another member holds one
                    # value: it reads anywhere, and writes only there
                    wpath, want = ent["write_when"]
                    got = _peek(node, wpath)
                    if got != want and not res.write_refusal:
                        res.write_refusal = (
                            f"{display}.{key} is written only where {wpath} "
                            f"is {want}, and here it is {got}: "
                            f"{ent.get('why', '')}".rstrip(": "))
                if ent.get("check"):
                    res.check = ent["check"]
                if ent.get("only") is not None:
                    res.only.append((key, tuple(ent["only"]),
                                     ent.get("why", "")))
                if "fresh" in ent:
                    res.fresh = (ent["fresh"],)
                if ent.get("spread") and j == len(comps) \
                        and "why" not in ent:
                    res.spread = tuple(ent["spread"])
                    display += f".{key}"
                    i = j
                    break
                if "path" not in ent and ent.get("view") is None:
                    # a name a reader knows that has no 2.07 location
                    raise NameRefused(
                        f"{display}.{key}: "
                        f"{ent.get('why', 'it has no place on this layout')}")
                if ent.get("status", "verified") != "verified":
                    (res.keep if ent.get("keep_ok") else
                     res.positional).append(key)
                    if ent.get("why"):
                        res.why[key] = ent["why"]
                if ent.get("type"):
                    res.ntype = ent["type"]
                if ent.get("transform"):
                    res.transform = ent["transform"]
                if ent.get("view") is not None:
                    off, nt = ent["view"]
                    sub = tokenize(ent["path"]) if ent.get("path") else []
                    comps = comps[:i] + sub + comps[j:]
                    raw_codec = len(sub)
                    res.view = View(int(off), str(nt))
                    display += f".{key}"
                    if not sub:
                        i = len(comps)
                        break
                    continue
                sub = tokenize(ent["path"])
                comps = comps[:i] + sub + comps[j:]
                raw_codec = len(sub)
                display += f".{key}"
                continue
        if k in (C.BYTES, C.INT) and raw_codec == 0:
            views = al.get("views", {}).get(shape, {})
            ent = None
            # a dotted part name (``price.price``) longest first
            for j in range(len(comps), i, -1):
                part = comps[i:j]
                if all(isinstance(p, str) for p in part) \
                        and ".".join(part) in views:
                    c = ".".join(part)
                    ent = views[c]
                    i = j - 1
                    break
            if ent is None:
                raise _unknown_member(c, display, node, shape, al)
            ent = _alias_entry(ent)
            if ent.get("status", "verified") != "verified":
                res.positional.append(c)
                if ent.get("why"):
                    res.why[c] = ent["why"]
            if ent.get("only") is not None:
                res.only.append((c, tuple(ent["only"]), ent.get("why", "")))
            if ent.get("ref"):
                res.refs.append(_ref(c, ent))
            if ent.get("note"):
                res.note = ent["note"]
            off, nt = ent["view"]
            res.view = View(int(off), str(nt))
            if ent.get("group"):
                res.group = tuple(
                    View(int(e["view"][0]), str(e["view"][1]))
                    for e in map(_alias_entry, views.values())
                    if e.get("group") == ent["group"])
            if ent.get("type"):
                res.ntype = ent["type"]
            if ent.get("transform"):
                res.transform = ent["transform"]
            display += f".{c}"
            i += 1
            if i < len(comps):
                raise NameRefused(f"{display} is a part of a fixed value; "
                                  f"nothing is below it")
            break
        if k == C.LIST:
            raise NameRefused(f"{display} is a list; give an element index "
                              f"before {c!r}")
        if c in CT.PARTS and CT.is_node(node):
            # a side of an && or ||, or what a ! turns round: found by
            # the writer, in the condition as the mod sees it (another
            # mod may have changed the one in the tree)
            rest = comps[i:]
            if not all(p in CT.PARTS for p in rest):
                raise NameRefused(
                    f"{display}: only {', '.join(CT.PARTS)} name a part "
                    f"of a condition")
            res.parts = tuple(rest)
            shape += "".join(f".{p}" for p in rest)
            display += "".join(f".{p}" for p in rest)
            break
        pm = re.fullmatch(r"#(\d+)", c)
        try:
            nxt = node.child(int(pm.group(1)) if pm else c)
        except C.PathError:
            nxt = None
        if nxt is not None:
            nm = node.names[node.children.index(nxt)] \
                if node.kind in (C.STRUCT, C.OPT, C.VARIANT) else str(c)
            node = nxt
            codec.append(f".{nm}")
            shape += "" if nm == "value" and k in (C.OPT, C.VARIANT) \
                else f".{nm}"
            display += f".{c}"
            raw_codec = max(0, raw_codec - 1)
            i += 1
            continue
        # Transparent steps: a reader's single member, a variant's payload.
        if k == C.STRUCT and node.names == ("v",):
            node = node.children[0]
            codec.append(".v")
            shape += ".v"
            continue
        if k == C.VARIANT and len(node.children) == len(node.plan[1]):
            node = node.children[-1]
            codec.append(".value")
            continue
        if k == C.VARIANT:
            raise UnknownMember(
                f"{display}.{c}: this variant's case "
                f"{int(node.children[0].value)} holds no value with that "
                f"name")
        raise _unknown_member(c, display, node, shape, al)
    res.node = node
    res.path = "".join(codec).lstrip(".")
    res.shape = shape
    res.display = display
    return res


def _peek(node: C.Node, path: str) -> Any:
    """The value at the codec path ``path`` below ``node`` (names only),
    or None."""
    for c in path.split("."):
        try:
            node = node.child(c)
        except C.PathError:
            return None
        if node is None:
            return None
    return node.value if node.children is None else None


def _unknown_member(c, display, node, shape, al) -> UnknownMember:
    known = sorted(_members_for(al, shape, node)) \
        or sorted(al.get("views", {}).get(shape, {}))
    n = len(node.children or ())
    codec = f"m0..m{n - 1}" if node.kind == C.STRUCT and n else \
        "its codec member names"
    if known:
        return UnknownMember(
            f"{display}.{c}: the layout doesn't name the members of "
            f"{shape.split('.', 1)[-1]}; CDUMM knows "
            f"{', '.join(known[:16])}{', ...' if len(known) > 16 else ''} "
            f"for it, or address a member as {codec}")
    return UnknownMember(
        f"{display}.{c}: the layout doesn't name the members of "
        f"{shape.split('.', 1)[-1]} (a {node.kind_name}); address a member "
        f"as {codec}")
