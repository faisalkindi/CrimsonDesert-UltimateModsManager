"""Game 2.06+ tables opened for writing without decoding every record.

``format3_206.open_table`` checks a table against its write policy (the
exact pinned bytes, the layout spec it was checked with, the 2.06
framing, ordinals that are positions, and every record tiling under the
layout). ``open_lazy`` does that, then frames the same bytes as a
``table_codec_206.Table`` whose records stay undecoded until a writer
touches them (``Table.tree``). A change to a few records of iteminfo
(about 289 MB of trees when every record is decoded) decodes those
records only; the rest are written back from their spans by
``encode_table``, which checks them byte for byte.

``open_lazy_dlc`` does the same for a pinned DLC copy
(``format3_206.open_dlc_copy``), whose u32 after each key isn't the
record's position: records can be changed there, not added or deleted.
"""
from __future__ import annotations

import dataclasses
import threading
from dataclasses import dataclass, field

from cdumm.engine import format3_206 as F
from cdumm.engine import table_codec_206 as C

__all__ = ["LazyTable", "open_lazy", "open_lazy_dlc"]

#: ``number_kind`` answers per (stem, body sha256): they depend on the
#: vanilla bytes only, so every Apply on the same game shares them.
_KINDS: dict[tuple[str, str], dict[tuple, str]] = {}
_KINDS_LOCK = threading.Lock()


@dataclass
class LazyTable:
    """A pinned table (``pinned``) and its lazily decoded records
    (``table``). ``policy`` is the write policy whose pins matched (None
    for a DLC copy opened through its base's policy search), ``layout``
    the layout build its fields come from."""

    stem: str
    pinned: F._Table206
    table: C.Table
    policy: F.WritePolicy | None
    layout: str
    dlc: str | None = None
    cls: str = ""
    names: dict[int, str] = field(default_factory=dict)
    #: a DLC copy's base table, body and header
    base: tuple[bytes, bytes] | None = None
    _field_names: list[str] | None = field(default=None, repr=False)

    def base_table(self) -> C.Table:
        """The base table of a DLC copy, framed."""
        body, header = self.base or (b"", b"")
        return C.frame_table(body, header, self.table.fields,
                             self.table.frame.key_size,
                             table=self.stem.split(".", 1)[0])

    def tree(self, key: int) -> C.Node:
        return self.table.tree(key)

    def again(self) -> LazyTable:
        """The same table as it was opened, without a change made to this
        one since. The bytes were checked then, so they aren't again."""
        table = _frame(self.pinned, self.table.header, self.stem)
        return dataclasses.replace(self, table=table, names={})

    def touched(self) -> set[int]:
        return {r.key for r in self.table.records
                if r.span is None or r.tree is not None}

    def field_names(self) -> list[str]:
        """The names of the table's fields, in order (one list, asked for
        on every change: don't change it)."""
        if self._field_names is None:
            self._field_names = [n for n, _d in self.table.fields]
        return self._field_names

    def entry_name(self, key: int) -> str:
        got = self.names.get(key)
        if got is None:
            try:
                raw = self.table.record(key).name
            except KeyError:
                raw = b""
            got = raw.decode("utf-8", "replace") if raw else ""
            self.names[key] = got
        return got


def _fields(t: F._Table206) -> list[tuple[str, str]]:
    return [(f.name, f.type_descriptor) for f in t.schema.fields]


def _frame(t: F._Table206, header: bytes, name: str) -> C.Table:
    table = C.frame_table(t.body, header, _fields(t), t.frame.key_size,
                          table=name)
    with _KINDS_LOCK:
        table._kinds = _KINDS.setdefault((name, t.sha256), {})
    return table


def open_lazy(stem: str, body: bytes, header: bytes,
              policy: F.WritePolicy | None = None
              ) -> tuple[LazyTable | None, str | None]:
    """``(table, None)`` when ``body``/``header`` pass
    ``format3_206.open_table``, else ``(None, reason)``."""
    stem = stem.lower()
    t, why = F.open_table(stem, body, header, policy)
    if t is None:
        return None, why
    pol = policy or F.policy_for(stem, body, header)
    layout = getattr(t.schema, "build", "") or (pol.layouts if pol else "")
    try:
        table = _frame(t, bytes(header), stem)
    except C.TableRefused as exc:
        return None, F._refuse(stem, str(exc.reason))
    return LazyTable(stem, t, table, pol, layout, None, t.cls), None


def open_lazy_dlc(stem: str, dlc: str, body: bytes, header: bytes,
                  base_body: bytes, base_header: bytes, *, tile: bool = True
                  ) -> tuple[LazyTable | None, str | None]:
    """The DLC copy ``stem.dlc`` lazily, when ``open_dlc_copy`` accepts
    it against the base bytes (``tile``: as there), else ``(None,
    reason)``."""
    stem, dlc = stem.lower(), dlc.lower()
    t, why = F.open_dlc_copy(stem, dlc, body, header, base_body, base_header,
                             tile=tile)
    if t is None:
        return None, why
    pol = F.policy_for(stem, base_body, base_header)
    layout = getattr(t.schema, "build", "") or (pol.layouts if pol else "")
    try:
        table = _frame(t, bytes(header), f"{stem}.{dlc}")
    except C.TableRefused as exc:
        return None, f"{stem}.{dlc}: {exc.reason}"
    return LazyTable(f"{stem}.{dlc}", t, table, pol, layout, dlc, t.cls,
                     base=(base_body, base_header)), None
