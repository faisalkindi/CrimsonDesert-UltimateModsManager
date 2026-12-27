"""The one place that puts knowledge in a save.

Qt-free. Fast travel points, areas and the Journal's entries are all rows of
one list, ``KnowledgeSaveData._list``, and a skill can bring some of the same
ones. The game keeps one row for each, so whoever comes second finds it there
already and leaves it.
"""
from __future__ import annotations

from collections.abc import Mapping

from cdumm.engine import save_file as F

__all__ = ["learn"]

_BLOCK, _LIST, _ROW = (
    "KnowledgeSaveData", "_list", "KnowledgeElementSaveData")


def learn(body: F.Body, wanted: Mapping[int, int], *, new_mark: bool
          ) -> dict[tuple, tuple]:
    """Put knowledge, key -> level, at the end of the list, without what is
    there already. ``new_mark`` is the game's own sign for something not
    looked at yet. What comes back are the differences there must be, as
    ``save_file.differences`` gives them."""
    nth = next((i for i, b in enumerate(body.blocks)
                if b.type.name == _BLOCK), None)
    held = None if nth is None else body.blocks[nth].raw(_LIST)
    row = next((t for t in body.types if t.name == _ROW), None)
    if held is None or row is None:
        raise F.UnknownSave("no list of knowledge")
    known = {x.int("_key") for x in held.items}
    # the newest time there is: nothing may look learned later than the
    # game's own clock says
    values = {"_learnedFieldTime": max((
        x.int("_learnedFieldTime", 0) for x in held.items), default=0)}
    if new_mark:
        values["_isNewMark"] = 1
    out: dict[tuple, tuple] = {}
    for key, level in wanted.items():
        if key in known:
            continue
        x = F.Obj(row, [None] * len(row.fields))
        for f, v in {"_key": key, "_level": level, **values}.items():
            x.values[row.index[f]] = x.bytes_for(f, v)
        out[nth, _LIST, len(held.items), F.NEW] = (None, x)
        held.items.append(x)
    return out
