"""What a record given as bytes changes in a list, element by element
(``record_blob_207.edits``). No game needed."""
from __future__ import annotations

import json
import random
import struct

import pytest

from cdumm.engine import record_blob_207 as B
from cdumm.engine import table_codec_206 as C

PAIRS = "CArray<[u32;2]>"


def _list(desc: str, *items) -> C.Node:
    data = struct.pack("<I", len(items))
    for i in items:
        data += struct.pack(f"<{len(i)}I", *i) if isinstance(i, tuple) \
            else struct.pack("<I", i)
    return C.decode_value(desc, data)


def _first(_top, _lst):
    return lambda e: (e.children[0].value,)


def _done(old: C.Node, edits: list[B.Edit]) -> bytes:
    """``old`` after ``edits``, as the engine makes them: places are the
    old list's throughout."""
    was = list(old.children)
    now = list(was)
    for e in edits:
        if e.data is not None:
            node = was[e.steps[0]]
            for s in e.steps[1:]:
                node = node.children[s]
            C.set_node(node, int.from_bytes(e.data, "little"))
    for e in edits:
        if e.data is not None:
            continue
        away = {*e.gone, *(x for p in e.put for x in p.items
                           if isinstance(x, int))}
        now = [x for i, x in enumerate(was) if i not in away]
        for p in e.put:
            at = len(now) if p.before is None else \
                next(i for i, x in enumerate(now) if x is was[p.before])
            now[at:at] = [was[x] if isinstance(x, int) else
                          C.decode_value(old.plan[1], x) for x in p.items]
    return struct.pack("<I", len(now)) + b"".join(x.encode() for x in now)


def _edits(old: C.Node, new: C.Node, keys=None) -> list[B.Edit]:
    got = B.edits(0, [old], [new], keys)
    # the op log keeps them as JSON
    assert [B.Edit.from_json(json.loads(json.dumps(e.to_json())))
            for e in got] == got
    return got


@pytest.mark.parametrize("new, gone, put", [
    ([1, 2, 3, 4], (), [(None, 2, 1)]),                  # one at the end
    ([4, 1, 2, 3], (), [(0, None, 1)]),                  # one in front
    ([2, 3, 4], (0,), [(None, 2, 1)]),                   # as many, moved up
    ([1, 3], (1,), []),
    ([], (0, 1, 2), []),
])
def test_a_plain_list(new, gone, put):
    old = _list("CArray<u32>", 1, 2, 3)
    [e] = _edits(old, _list("CArray<u32>", *new),
                 lambda _t, _l: lambda n: (n.value,))
    assert (e.data, e.gone) == (None, gone)
    assert [(p.before, p.after, len(p.items)) for p in e.put] == put


def test_one_element_moved_stays_that_element():
    old = _list("CArray<u32>", 1, 2, 3, 4)
    [e] = _edits(old, _list("CArray<u32>", 2, 3, 4, 1))
    assert e.gone == () and e.put == (B.Put(None, 3, (0,)),)


def test_the_same_thing_with_another_amount_is_changed_in_place():
    old = _list(PAIRS, (10, 1), (20, 2), (30, 3))
    [e] = _edits(old, _list(PAIRS, (10, 1), (20, 9), (30, 3)), _first)
    assert (e.steps, e.data) == ((1, 1), struct.pack("<I", 9))


def test_another_thing_in_the_same_place_is_another_element():
    old = _list(PAIRS, (10, 1), (20, 2), (30, 3))
    [e] = _edits(old, _list(PAIRS, (10, 1), (40, 2), (30, 3)), _first)
    assert (e.steps, e.data, e.gone) == ((), None, (1,))
    # where nothing says what an element is about, its place does
    [e] = _edits(old, _list(PAIRS, (10, 1), (40, 2), (30, 3)))
    assert (e.steps, e.data) == ((1, 0), struct.pack("<I", 40))


def test_one_put_in_the_place_of_another_says_which():
    old = _list(PAIRS, (10, 1), (20, 2), (30, 3), (40, 4))
    [e] = _edits(old, _list(PAIRS, (10, 1), (50, 2), (30, 3), (60, 4)),
                 _first)
    assert e.gone == (1, 3)
    assert [p.over for p in e.put] == [(1,), (3,)]
    # as many out as in, or it isn't known which is for which
    [e] = _edits(old, _list(PAIRS, (10, 1), (50, 2), (51, 2), (30, 3),
                            (40, 4)), _first)
    assert e.gone == (1,) and [p.over for p in e.put] == [()]
    [e] = _edits(old, _list(PAIRS, (10, 1), (30, 3), (40, 4), (50, 2)),
                 _first)
    assert e.gone == (1,) and [p.over for p in e.put] == [()]


def test_any_two_lists():
    """The edits always make the mod's list of the game's."""
    rnd = random.Random(7)
    for keys in (None, _first):
        for _ in range(400):
            old = [(rnd.randrange(6), rnd.randrange(3))
                   for _ in range(rnd.randrange(8))]
            new = [x if rnd.random() < .7 else (x[0], 7) for x in old
                   if rnd.random() < .8]
            for _ in range(rnd.randrange(3)):
                new.insert(rnd.randrange(len(new) + 1),
                           (rnd.randrange(9), rnd.randrange(3)))
            if rnd.random() < .3:
                rnd.shuffle(new)
            a, b = _list(PAIRS, *old), _list(PAIRS, *new)
            assert _done(a, _edits(a, b, keys)) == b.encode(), (old, new)


def test_long_lists_too(monkeypatch):
    monkeypatch.setattr(B, "_LCS_CAP", 0)
    test_any_two_lists()


TRIPLES = "CArray<[u32;3]>"


def _pairs(old: list, new: list, key_of=lambda e: (e.children[0].value,)
           ) -> dict[int, int]:
    a, b = _list(TRIPLES, *old), _list(TRIPLES, *new)
    return B.align(a.children, b.children, key_of)


def test_elements_about_the_same_thing_are_told_apart():
    """By the place and by how much they differ, when the two agree."""
    old = [(1, 10, 0), (1, 20, 0), (1, 30, 0), (1, 40, 0)]
    # two of them changed in their places
    assert _pairs(old, [old[0], (1, 20, 9), (1, 30, 9), old[3]]) == {
        i: i for i in range(4)}
    # one taken out and the next one changed: the change isn't the other's
    assert _pairs(old, [old[0], (1, 30, 9), old[3]]) == {0: 0, 1: 2, 2: 3}
    assert _pairs(old, [old[0], (1, 20, 9), old[3]]) == {0: 0, 1: 1, 2: 3}
    # it could be either: a new one
    assert _pairs(old, [old[0], (1, 99, 0), old[3]]) == {0: 0, 2: 3}
    # as like the one in the other place as the one in its own: its own
    assert _pairs(old, [old[0], (1, 30, 9), (1, 20, 9), old[3]]) in (
        {0: 0, 3: 3}, {0: 0, 1: 2, 2: 1, 3: 3})


def test_one_level_given_the_values_of_the_next_isnt_that_one():
    old = [(1, 10, 0), (1, 20, 0), (1, 30, 0)]
    got = _pairs(old, [old[0], old[2], (1, 40, 0)])
    assert got.get(1) in (None, 1) and got[0] == 0
    # only another order is one
    assert _pairs(old, [old[0], old[2], old[1]]) == {0: 0, 1: 2, 2: 1}


def test_an_unclear_run_keeps_the_ones_it_can_tell():
    """As many in as out are for each other in turn; else one stands for
    the one it is like, and no other for any."""
    old = _list(TRIPLES, (1, 5, 5), (2, 6, 6), (3, 7, 7), (4, 8, 8))
    [e] = _edits(old, _list(TRIPLES, (1, 5, 5), (9, 7, 7), (4, 8, 8)),
                 _first)
    assert e.gone == (1, 2) and [p.over for p in e.put] == [(2,)]
    [e] = _edits(old, _list(TRIPLES, (1, 5, 5), (9, 0, 0), (4, 8, 8)),
                 _first)
    assert e.gone == (1, 2) and [p.over for p in e.put] == [()]
