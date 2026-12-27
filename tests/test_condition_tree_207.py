"""DMM's condition trees as the game's condition nodes: what is written,
byte for byte, and what is refused. No game needed; the places and
numbers are proven in test_condition_tree_207_game.py."""
from __future__ import annotations

import copy

import pytest

from cdumm.engine import condition_tree_207 as CT
from cdumm.engine import table_codec_206 as C


def equip(item: int, slot: int = 65535) -> dict:
    return {"case": "ConditionData", "data": {
        "base": {"tag": 11},
        "option_block": {"option_data": None, "option_present": 0},
        "variant": {"type": "ConditionData_CheckEquipItem",
                    "body": {"f0": item, "f1": slot}}}}


def either(*trees: dict) -> dict:
    out = trees[0]
    for t in trees[1:]:
        out = {"case": "BinaryOpA", "left": out, "right": t}
    return out


@pytest.fixture(autouse=True, scope="module")
def _layout():
    C.layout_fields("interactioninfo")


def _node(raw: bytes) -> C.Node:
    return C.decode_value("2.07/cond.node", raw)


def test_a_call_is_its_number_its_values_and_no_option_block():
    raw = CT.encode_tree(equip(1000806))
    assert raw.hex() == "03" "0b00" "66450f00" "ffff" "00"
    assert _node(raw).encode() == raw


def test_two_calls_joined_by_or():
    raw = CT.encode_tree(either(equip(1), equip(2)))
    assert raw == b"\x00" + CT.encode_tree(equip(1)) + \
        CT.encode_tree(equip(2))
    n = _node(raw)
    assert int(n.children[0].value) == 0
    assert CT.calls_of(n) == {CT.encode_tree(equip(1)),
                              CT.encode_tree(equip(2))}


def test_and_and_not():
    t = {"case": "BinaryOpB", "left": equip(1),
         "right": {"case": "UnaryOp", "child": equip(2)}}
    assert CT.encode_tree(t) == b"\x01" + CT.encode_tree(equip(1)) + \
        b"\x02" + CT.encode_tree(equip(2))


def test_the_parts_of_a_condition():
    t = {"case": "BinaryOpB", "left": equip(1),
         "right": {"case": "UnaryOp", "child": equip(2)}}
    root = _node(CT.encode_tree(t))
    inner = CT.part_of(root, ("right", "child"))
    assert inner.encode() == CT.encode_tree(equip(2))
    assert CT.root_of(inner) == (root, ("right", "child"))
    assert CT.root_of(root) == (root, ())
    for parts, why in ((("child",), "isn't a !"),
                       (("left", "left"), "isn't an && or")):
        with pytest.raises(CT.TreeRefused, match=why):
            CT.part_of(root, parts)


def test_a_call_in_words():
    assert CT.name_call(CT.encode_tree(equip(7))) == "CheckEquipItem(7, 65535)"
    assert CT.name_call(bytes.fromhex("03e80100")) == "check 488"
    assert CT.name_call(bytes.fromhex("0327000500000000")) == \
        "check 39 (bytes 0500000000)"


def test_a_long_chain_reads_back():
    """The game's deepest condition is 66 nodes deep."""
    raw = CT.encode_tree(either(*map(equip, range(1, 67))))
    n = _node(raw)
    assert n.encode(fresh=True) == raw
    assert len(CT.calls_of(n)) == 66


def _broken(path: str, value) -> dict:
    t = copy.deepcopy(equip(1))
    *walk, last = path.split(".")
    d = t
    for p in walk:
        d = d[p]
    d[last] = value
    return t


@pytest.mark.parametrize("tree, why", [
    (None, "with a 'case'"),
    ({"case": "TernaryOp"}, "not 'TernaryOp'"),
    ({"case": "BinaryOpA", "left": equip(1)}, "CDUMM reads"),
    ({**equip(1), "extra": 1}, "CDUMM reads"),
    (_broken("data.variant.type", "ConditionData_CheckHaveItem"),
     "isn't proven"),
    (_broken("data.variant.type", ["x"]), "isn't proven"),
    (_broken("data.base.tag", 14), "is check 11"),
    (_broken("data.option_block", {"option_present": 1,
                                   "option_data": {}}), "option block"),
    (_broken("data.variant.body", {"f0": 1}), "body has f0"),
    (_broken("data.variant.body.f1", 65536), "f1 can't be 65536"),
    (_broken("data.variant.body.f0", -1), "f0 can't be -1"),
    (_broken("data.variant.body.f0", True), "f0 can't be True"),
    (_broken("data.variant.body.f0", "Kliff_Mask"), "can't be"),
])
def test_what_isnt_known_is_refused(tree, why):
    with pytest.raises(CT.TreeRefused, match=why):
        CT.encode_tree(tree)


def test_a_tree_nested_past_what_python_can_walk_is_refused():
    t = equip(1)
    for _ in range(5000):
        t = {"case": "UnaryOp", "child": t}
    with pytest.raises(CT.TreeRefused, match="too deep"):
        CT.encode_tree(t)


def test_every_call_fits_the_layout():
    """The widths here and the layout's reader of the same call agree."""
    for name, (fid, args) in CT.CALLS.items():
        t = {"case": "ConditionData", "data": {
            "base": {"tag": fid},
            "option_block": {"option_present": 0, "option_data": None},
            "variant": {"type": name, "body": {
                a: i + 1 for i, (a, _w) in enumerate(args)}}}}
        call = _node(CT.encode_tree(t)).children[1]
        assert int(call.children[0].value) == fid
        vals = [int(c.value) for c in call.children[1].children[:-1]]
        assert vals == list(range(1, len(args) + 1)), name
