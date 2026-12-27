"""DMM's condition trees, written as the game's own condition nodes.

A mod gives a condition as nested objects::

    {"case": "BinaryOpA",
     "left":  {"case": "ConditionData", "data": {
         "base": {"tag": 11},
         "option_block": {"option_present": 0, "option_data": null},
         "variant": {"type": "ConditionData_CheckEquipItem",
                     "body": {"f0": 1000806, "f1": 65535}}}},
     "right": {...}}

The game (2.07.03) holds the same tree as ``cond.node`` variants. What
each part is was read off conditioninfo, whose rows keep the text a
condition was compiled from beside the compiled nodes
(``_originalString``: ``CheckEquipItem(Marni_Laser_Helm) ||
CheckEquipItem(Marni_Laser_Helm_Upgrade)``):

* node tag 0 is ``||``, 1 is ``&&``, 2 is ``!`` and 3 is one call. The
  text parsed with the usual precedence, left to right, has the shape of
  the nodes on 8,133 of 8,135 rows; the other two texts have a missing
  ``||`` and a missing ``)``.
* ``base.tag`` is the call's function number: 11 is CheckEquipItem, 14
  CheckTribe, 36 CheckKnowledge, 70 CompleteQuest and 72 CompleteMission
  in every text that has them. 486 and 487 are in no text; they are named
  by the mods' own trees, which repeat the game's calls at the same
  places.
* ``BinaryOpA`` is ``||`` and ``BinaryOpB`` is ``&&``: Spouse Overhaul's
  trees repeat the game's ``(CheckTribe || CheckTribe) &&
  IsMarriageable`` with those cases, and its quest trees the game's
  ``CompleteQuest && CompleteMission``.
* the three flags after the nodes of a condition are 0, 0, 1 on every
  condition of the game's tables that has one of the calls below, alone
  or with others, so a change of the nodes leaves them as they are.

A call that isn't in ``CALLS`` is refused: its arguments' places aren't
proven. tests/test_condition_tree_207_game.py proves all of this again.
"""
from __future__ import annotations

import struct
from typing import Any

from cdumm.engine import table_codec_206 as C

__all__ = ["CALLS", "CASES", "FLAGS", "PARTS", "PLACED", "TreeRefused",
           "calls_of", "encode_tree", "flags_of", "is_node", "name_call",
           "part_of", "root_of"]

#: a mod's case -> (the game's node tag, the names of its parts)
CASES: dict[str, tuple[int, tuple[str, ...]]] = {
    "BinaryOpA": (0, ("left", "right")),
    "BinaryOpB": (1, ("left", "right")),
    "UnaryOp": (2, ("child",)),
    "ConditionData": (3, ("data",)),
}
_CALL = 3

#: a call's type -> (function number, its arguments in the game's order:
#: the mod's name and the ``struct`` code of its width)
CALLS: dict[str, tuple[int, tuple[tuple[str, str], ...]]] = {
    "ConditionData_CheckEquipItem": (11, (("f0", "I"), ("f1", "H"))),
    "ConditionData_CheckTribe": (14, (("tribe_key", "I"), ("flag", "B"))),
    "ConditionData_CheckKnowledge": (36, (
        ("knowledge_key", "I"), ("field_at_28", "I"),
        ("field_at_32", "B"))),
    "ConditionData_CompleteQuest": (70, (("field_at_24", "I"),)),
    "ConditionData_CompleteMission": (72, (("field_at_24", "I"),)),
    "ConditionData_CheckMaritalState": (486, (
        ("f0", "B"), ("f1", "I"), ("f2", "B"), ("f3", "B"))),
    "ConditionData_IsMarriageable": (487, ()),
}

#: the three flags after the nodes, on every game condition with one of
#: ``CALLS``
FLAGS = (0, 0, 1)

#: a path step below a node -> (the node tags that have it, its member)
PARTS: dict[str, tuple[tuple[int, ...], str]] = {
    "left": ((0, 1), "m0"),
    "right": ((0, 1), "m1"),
    "child": ((2,), ""),
}

#: class -> its top-level field whose conditions a mod reaches by the
#: names above, without saying which condition it means to change
PLACED: dict[str, str] = {
    "InteractionInfo": "_interactionConditionDataList",
    "QuestInfo": "_factionStateData",
}

_NO_OPTION = {"option_present": 0, "option_data": None}


class TreeRefused(ValueError):
    """A condition tree that isn't written, with the reason."""


def is_node(n: C.Node) -> bool:
    return n.kind == C.VARIANT and n.desc.rsplit("/", 1)[-1] == "cond.node"


def _keys(v: Any, want: set[str], what: str) -> None:
    if not isinstance(v, dict):
        raise TreeRefused(f"{what} isn't an object")
    if set(v) != want:
        raise TreeRefused(f"{what} has {', '.join(sorted(map(str, v)))}; "
                          f"CDUMM reads {', '.join(sorted(want))}")


def _call(data: Any) -> bytes:
    _keys(data, {"base", "option_block", "variant"}, "a condition's call")
    var = data["variant"]
    _keys(var, {"type", "body"}, "a condition's variant")
    name = var["type"]
    spec = CALLS.get(name) if isinstance(name, str) else None
    if spec is None:
        raise TreeRefused(
            f"the condition uses {name}, and where the game keeps that "
            f"check's values isn't proven")
    fid, args = spec
    if data["base"] != {"tag": fid} or isinstance(data["base"]["tag"], bool):
        raise TreeRefused(f"{name} is check {fid} in the game, and the mod "
                          f"gives {data['base']!r}")
    if data["option_block"] != _NO_OPTION:
        raise TreeRefused(f"{name} has an option block, and only one that "
                          f"isn't there can be written")
    body = var["body"]
    _keys(body, {a for a, _w in args}, f"{name}'s body")
    out = struct.pack("<BH", _CALL, fid)
    for arg, code in args:
        v = body[arg]
        if isinstance(v, bool) or not isinstance(v, int) \
                or not 0 <= v < 1 << (8 * struct.calcsize(code)):
            raise TreeRefused(f"{name}'s {arg} can't be {v!r}: the game "
                              f"holds a whole number of "
                              f"{struct.calcsize(code)} byte(s) there")
        out += struct.pack("<" + code, v)
    return out + b"\x00"             # no option block


def encode_tree(tree: Any) -> bytes:
    """The bytes of the ``cond.node`` the mod's ``tree`` stands for."""
    if not isinstance(tree, dict) or not isinstance(tree.get("case"), str):
        raise TreeRefused("a condition is an object with a 'case'")
    case = tree["case"]
    if case not in CASES:
        raise TreeRefused(f"a condition's case can be {', '.join(CASES)}, "
                          f"not {case!r}")
    tag, parts = CASES[case]
    _keys(tree, {"case", *parts}, f"a {case}")
    if tag == _CALL:
        return _call(tree["data"])
    try:
        return bytes([tag]) + b"".join(encode_tree(tree[p]) for p in parts)
    except RecursionError:
        raise TreeRefused("the condition is nested too deep") from None


def calls_of(node: C.Node) -> set[bytes]:
    """Every call under ``node``, as its bytes (function and values)."""
    out: set[bytes] = set()
    todo = [node]
    while todo:
        n = todo.pop()
        if is_node(n) and int(n.children[0].value) not in (0, 1, 2):
            out.add(n.encode())
        else:
            todo.extend(n.children or ())
    return out


def name_call(raw: bytes) -> str:
    """A call (one of ``calls_of``) in words: ``CheckTribe(457470046, 0)``,
    or its number and bytes when its name isn't known."""
    fid = struct.unpack_from("<H", raw, 1)[0]
    for name, (n, args) in CALLS.items():
        fmt = "<" + "".join(w for _a, w in args)
        if n == fid and len(raw) == 4 + struct.calcsize(fmt):
            vals = ", ".join(map(str, struct.unpack_from(fmt, raw, 3)))
            return f"{name.split('_', 1)[1]}({vals})"
    return f"check {fid}" + (
        f" (bytes {raw[3:].hex()})" if raw[3:].strip(b"\0") else "")


def root_of(node: C.Node) -> tuple[C.Node, tuple[str, ...]]:
    """The whole condition ``node`` is a part of, and the ``PARTS`` steps
    that lead from there to ``node``."""
    steps: list[str] = []
    while True:
        up = node.parent
        if up is not None and is_node(up) and up.children[1] is node:
            step = "child"
        elif up is not None and up.parent is not None \
                and is_node(up.parent) \
                and int(up.parent.children[0].value) in (0, 1):
            step = "left" if up.children[0] is node else "right"
            up = up.parent
        else:
            return node, tuple(reversed(steps))
        steps.append(step)
        node = up


def part_of(root: C.Node, parts: tuple[str, ...]) -> C.Node:
    """The part of the condition ``root`` that ``parts`` lead to."""
    node = root
    for p in parts:
        tags, member = PARTS[p]
        if int(node.children[0].value) not in tags:
            raise TreeRefused(
                f"the condition there has no {p!r}: it isn't "
                f"{'a !' if p == 'child' else 'an && or ||'}")
        node = node.children[1]
        if member:
            node = node.child(member)
    return node


def flags_of(node: C.Node) -> tuple[int, ...] | None:
    """The flags of the condition ``node`` is in."""
    n = node
    while n.parent is not None:
        n = n.parent
        if n.kind == C.STRUCT and len(n.children) == 4 \
                and is_node(n.children[0]) and all(
                    c.desc.rsplit("/", 1)[-1] == "cond.flag"
                    for c in n.children[1:]):
            return tuple(int(c.children[0].value) for c in n.children[1:])
    return None
