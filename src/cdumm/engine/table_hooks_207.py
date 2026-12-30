"""A table's own rules for the game 2.06+ Format 3 engine (``format3_207``).

npcfriendlyinfo's (``NpcFriendlyHook``) is one check: a record's key is
made of the two characters it holds.

equipslotinfo's (``EquipSlotHook``) keeps a slot's number equal to its
place, and a weapon type a mod doesn't know in the slot that has it.

storeinfo's is ``StoreHook``. Its stock rows
(``_stockDataList``) are laid out the same way in every vanilla store:

* the buy rows (``m10`` set) come first and the sell-only rows (``m9``
  set, ``m10`` not) after them, or every row is both (runs ``''``,
  ``B``, ``BS``, ``X``, ``S``);
* ``_buyableStockCount`` and ``_sellableStockCount`` count the rows with
  ``m10`` and ``m9`` set;
* ``m5`` (DMM's ``raw_d``) is the row's position, and ``m0``
  (``lookup_a``) the store's key.

A store whose vanilla rows break any of those is refused whole. Rows a
mod adds are built from a real minimal vanilla row (case 0 DropInfo, no
conditions, no unlock, no order-count list), go in at the buy/sell
boundary (a sell-only row at the end), and every row is renumbered and
both counts recounted after the batch. ``m6`` of an existing row (likely
a save slot) is never changed; a new row keeps the mod's ``raw_e`` when
no other row of the store holds it, else gets the store's largest plus
one (a slot a removed vanilla row held is never handed to a new row). A
row is the item key and the side it is on; adding a row a store already
has (vanilla, or added by an earlier mod) is skipped with a note, so two
mods that add the same item stack. A count a mod sets, adds to or scales
on a store whose rows the batch changes is ignored (the counts are
computed, as DMM does); on a store whose rows nothing changes it is
written as given. The same goes for the counts of a store a mod gives as
bytes, but for the note: counts that are right for the rows of those bytes
come with them and need none.

A restore row (``m11``, ``is_restore_item``) is one the game checks when
it loads the shops: it walks every row of every store, and stops with
"[StoreInfo] the item that StockData has as RestoreItem must be Unique
across all stores" when an item has a second restore row (the check that
message belongs to in 2.07.03's executable; the macOS one has the same
message). Nothing else is asked of the item: 335 of the game's 336 restore
rows name an item no other row sells, and one names an item a normal row
sells too. So a new row keeps the mod's ``is_restore_item`` when no other
restore row names its item, and is written as a normal row, with a note,
when one does. ``_hasRestoreItem`` is 1 on the 49 stores with a restore
row and 0 on the 392 without, so on a store whose rows (or their marks)
the batch changes it is computed like the counts, and a value a mod gives
it there is noted, not used. A row a store already has keeps its mark when
a mod gives the row whole, with a note when the mod's mark is the other.
"""
from __future__ import annotations

import hashlib
import logging
import struct
from typing import Any

from cdumm.engine import table_codec_206 as C

logger = logging.getLogger(__name__)

LIST = "_stockDataList"
SHAPE = "StoreInfo._stockDataList[]"
COUNT_BUY = "_buyableStockCount"
COUNT_SELL = "_sellableStockCount"
HAS_RESTORE = "_hasRestoreItem"

_RAW_Q = ("m12", "v", "value", "v", "m0")
_BODY = ("m12", "v", "value", "v", "m1", "value")
_TAG = ("m12", "v", "value", "v", "m1", "tag")
_PRE = ("m12", "v", "value", "v", "m1", "pre")

#: Row members a mod may give for a new row, with their default.
_ROW_INTS = {"raw_a": ("m1", 1_000_000), "raw_b": ("m2", 1_000_000),
             "raw_c": ("m3", 1),
             "low_price_threshold_count": ("m4", 0xFFFFFFFF),
             "low_price_threshold_count_116": ("m4", 0xFFFFFFFF),
             "flag_a": ("m8", 1), "flag_b": ("m9", 0), "flag_c": ("m10", 0)}
#: Members the minimal row fixes, and the values a mod may give for them.
_FIXED_OK = {"order_index_113": (0xFFFFFFFF,), "is_restore_item": (0, 1),
             "lookup_b": (0,), "lookup_c": (0,),
             "max_refill_condition_201": (0,)}
_VALUE_FIXED = {"raw_a": 0, "raw_b": 0, "raw_d": 0, "raw_e": 1, "raw_f": 0,
                "raw_g": 65535}
#: DropInfo names a row's ``value`` may carry; anything else (the pre-1.18
#: ``raw_c``) has no place on 2.07 and is noted, not written.
_VALUE_KNOWN = set(_VALUE_FIXED) | {"raw_q", "disc", "payload", "lookup_a",
                                    "lookup_b", "lookup_c"}
_NO_COND = (None, 0, 0xFFFFFFFF)
_ROW_KNOWN = set(_ROW_INTS) | set(_FIXED_OK) | {
    "lookup_a", "raw_d", "raw_e", "value", "sub_data", "effect_list"}

_LOCK_ENDS: dict[str, set[bytes]] = {}
_TEMPLATES: dict[tuple[str, int], bytes | None] = {}
#: table sha -> store key -> the items its restore rows name
_RESTORE: dict[str, dict[int, tuple[int, ...]]] = {}


def _get(n: C.Node, steps: tuple) -> C.Node:
    for s in steps:
        n = n.child(s)
    return n


def _int(n: C.Node, steps: tuple) -> int:
    return int(_get(n, steps).value)


def _side(row: C.Node) -> str:
    buy = int(row.child("m10").value) != 0
    sell = int(row.child("m9").value) != 0
    return "X" if buy and sell else "B" if buy else "S" if sell else "-"


def _item(row: C.Node) -> int:
    if _int(row, _TAG) == 0:
        return _int(row, _BODY)
    return _int(row, _RAW_Q)


def _restored(lst: C.Node | None, but: C.Node | None = None) -> list[int]:
    """The items the restore rows of stock list ``lst`` name (``but`` left
    out)."""
    return [_item(r) for r in (lst.children if lst is not None else ())
            if r is not but and int(r.child("m11").value) != 0]


def _runs(rows: list[C.Node]) -> str:
    out = ""
    for r in rows:
        s = _side(r)
        if not out or out[-1] != s:
            out += s
    return out


#: The runs of sides a vanilla store's rows make (B buy, S sell only, X
#: both sides).
RUNS_OK = ("", "B", "BS", "X", "S")


def runs_rule(runs: str) -> str:
    """The rule a store's rows broke when their sides run ``runs``."""
    return (f"every vanilla store lists its buy rows first and its "
            f"sell-only rows after them, or has only rows that are on both "
            f"sides (runs {', '.join(repr(r) for r in RUNS_OK[1:])}); these "
            f"rows would run {runs!r}"
            + (" (every row of a store with an X is on both sides, so a row "
               "a mod adds there needs flag_b and flag_c 1)"
               if "X" in runs else ""))


def store_invariants(key: int, rows: list[C.Node], sell: int, buy: int,
                     *, counts: bool = True) -> str | None:
    """Why the rows of store ``key`` aren't laid out the way every vanilla
    store's are, or None. ``counts=False`` leaves the two counts out (a
    mod may set them on a store whose rows nothing changes)."""
    if counts and sum(int(r.child("m10").value) != 0 for r in rows) != buy:
        return f"{COUNT_BUY} is {buy}, and that many rows aren't buyable"
    if counts and sum(int(r.child("m9").value) != 0 for r in rows) != sell:
        return f"{COUNT_SELL} is {sell}, and that many rows aren't sellable"
    for i, r in enumerate(rows):
        if int(r.child("m5").value) != i:
            return f"row {i}'s slot number (m5) is {r.child('m5').value}"
        if int(r.child("m0").value) != key:
            return f"row {i} names store {r.child('m0').value}"
        if int(_get(r, ("m12", "v", "flag")).value) != 1:
            return f"row {i} has no item"
    if _runs(rows) not in RUNS_OK:
        return f"the rows' sides run {_runs(rows)!r}"
    return None


def _is_zero(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v == 0


def _flag(js: dict, name: str, default: int) -> int:
    v = js.get(name, default)
    if isinstance(v, bool):
        return int(v)
    return v


class StoreHook:
    """storeinfo's stock rows (see the module docstring)."""

    def __init__(self) -> None:
        self.checked: set[int] = set()
        self.structural: set[int] = set()
        #: the stores whose ``_hasRestoreItem`` is computed: those, and
        #: the ones a row's restore mark is set on
        self.marked: set[int] = set()
        #: (store key, mod id) -> why: a mod's row changes to the store
        #: that were refused and left out of this build (``note_dropped``),
        #: and the same with the refused changes of a restore mark
        self.dropped_rows: dict[tuple[int, int], str] = {}
        self.dropped_marks: dict[tuple[int, int], str] = {}
        #: (a replay on a DLC copy) the items of the restore rows of the
        #: base stores the copy doesn't hold
        self._base_marks: list[int] | None = None

    # -- what it owns ---------------------------------------------------

    #: the values of a row CDUMM works out itself: its place and save slot
    OWN_VALUES = frozenset({"m5", "m6"})

    @staticmethod
    def ident(row: C.Node) -> tuple[int, str]:
        """What tells a row: its item, and whether it is bought or sold."""
        return _item(row), _side(row)

    def owns(self, shape: str) -> bool:
        return shape == SHAPE

    def owns_top(self, top: str) -> bool:
        return top == LIST

    @staticmethod
    def _rows(run, key: int) -> C.Node:
        tree = run.T.tree(key)
        return tree.children[[n for n, _d in run.T.fields].index(LIST)]

    def identity(self, run, key: int, lst: C.Node, elem: C.Node) -> Any:
        if elem.kind != C.STRUCT or len(elem.children) != 19:
            return None
        if lst is not None and lst.parent is not None \
                and lst is not self._rows(run, key):
            return None
        try:
            return (_item(elem), _side(elem))
        except C.CodecError:
            return None

    @staticmethod
    def identity_js(run, key: int, js: Any) -> Any:
        if not isinstance(js, dict):
            return None
        val = js.get("value") if isinstance(js.get("value"), dict) else {}
        pay = val.get("payload") if isinstance(val.get("payload"), dict) \
            else {}
        item = pay.get("body", val.get("raw_q"))
        if not isinstance(item, int) or isinstance(item, bool):
            return None
        buy = bool(_flag(js, "flag_c", 0))
        sell = bool(_flag(js, "flag_b", 0))
        side = "X" if buy and sell else "B" if buy else "S" if sell else "-"
        return (item, side)

    @staticmethod
    def describe(hid: Any) -> str:
        if isinstance(hid, (tuple, list)) and len(hid) == 2:
            side = {"B": "buy side", "S": "sell side", "X": "both sides"}.get(
                hid[1], "no side")
            return f"item {hid[0]} ({side})"
        return f"the row {hid!r}"

    # -- batch ----------------------------------------------------------

    def prescan(self, run, order) -> None:
        """The stores whose rows a structural op changes (their counts
        and ``_hasRestoreItem`` are computed, so a value a mod sets there
        is ignored), and those with a restore mark set."""
        for key, _bi, structural in self._row_ops(run, order):
            self.marked.add(key)
            if structural:
                self.structural.add(key)

    def note_dropped(self, run, dropped) -> None:
        """Row changes refused before this build (``(BatchIntent, why)``):
        a count the same mod gives that store counts rows that aren't
        there, so it is refused with them (``consumes``), and so is its
        ``_hasRestoreItem``."""
        whys = {(bi.mod_id, bi.seq): why for bi, why in dropped}
        for key, bi, structural in self._row_ops(
                run, [bi for bi, _w in dropped]):
            why = whys[(bi.mod_id, bi.seq)]
            self.dropped_marks.setdefault((key, bi.mod_id), why)
            if structural:
                self.dropped_rows.setdefault((key, bi.mod_id), why)

    def _row_ops(self, run, order) -> list[tuple[int, Any, bool]]:
        """Each intent that changes a store's rows or a row's restore
        mark: (store key, intent, whether it can change the counts)."""
        from cdumm.engine import table_names_207 as N
        names = run.lazy.field_names()
        out = []
        for bi in order:
            it = bi.intent
            f = it.field if isinstance(it.field, str) else ""
            if not f:
                continue
            if self._bytes_change_rows(run, it):
                out.append((run.record_key(it), bi, True))
                continue
            try:
                comps = N.tokenize(f)
                top = names[N.resolve_top(run.lazy.cls, names, comps[0],
                                          run.lazy.layout, run.game,
                                          run.lazy.stem)]
            except (N.NameRefused, IndexError):
                continue
            if top != LIST:
                continue
            # anything that can add, remove, reorder or re-side a row
            structural = (it.op != "set" or len(comps) <= 2
                          or str(comps[-1]) in ("flag_b", "flag_c", "m9",
                                                "m10"))
            if not structural and str(comps[-1]) not in (
                    "is_restore_item", "m11"):
                continue
            try:
                key = run.record_key(it)
            except Exception:  # noqa: BLE001, S112 - refused when applied
                continue
            out.append((key, bi, structural))
        return out

    def _bytes_change_rows(self, run, it) -> bool:
        """Whether ``it`` gives a store as bytes with other rows than the
        game's (``from_blob``); one its record refuses changes none."""
        from cdumm.engine import format3_207 as E
        span = E._bytes_span(run.lazy, it)
        if span is None:
            return False
        try:
            key = run.record_key(it)
            old, new = E._blob_nodes(run, key, it.field, it.new, span)
        except E._Refuse:
            return False
        at = run.lazy.field_names().index(LIST) - span[0]

        def rows(lst: C.Node) -> dict:
            got: dict = {}
            for r in lst.children:
                got.setdefault((_item(r), _side(r)), [
                    c.encode() for n, c in zip(r.names, r.children,
                                               strict=True)
                    if n not in ("m5", "m6")])
            return got
        return rows(old[at]) != rows(new[at])

    def guard_member(self, run, key: int, name: str, value: Any,
                     op: str = "set") -> bool:
        """The store's rules for a mod's write of row member ``name``:
        raises ``_Refuse`` for one CDUMM never writes, returns False
        (with a note) for one it computes itself, True otherwise."""
        from cdumm.engine.format3_207 import _Refuse
        name = str(name)
        if name in ("raw_e", "m6"):
            raise _Refuse(
                "a stock row's raw_e (m6) isn't changed: it looks like the "
                "row's save slot, and moving it could mix up stock the game "
                "has saved")
        if name in ("is_restore_item", "m11") and (op != "set" or value):
            raise _Refuse(
                "a stock row's is_restore_item isn't set to anything but 0: "
                "the game refuses to load its shops when an item has two "
                "restore rows, so CDUMM gives that mark only to a row a mod "
                "adds")
        if name in ("raw_d", "m5"):
            run.notes.append(
                f"'{run._bi.mod_name}': {run.lazy.entry_name(key) or key}: "
                f"a row's raw_d is its position, which CDUMM keeps in step "
                f"itself, so the value ({value!r}) isn't used")
            return False
        return True

    def guard_members(self, run, key: int, js: dict) -> dict:
        """``js`` (row members a list_set or list_merge names) without the
        ones ``guard_member`` drops."""
        return {k: v for k, v in js.items()
                if self.guard_member(run, key, k, v)}

    def consumes(self, run, key: int, it) -> bool:
        f = it.field if isinstance(it.field, str) else ""
        from cdumm.engine import table_names_207 as N
        names = run.lazy.field_names()
        comps = N.tokenize(f) if f else []
        if it.op not in ("set", "add", "scale"):
            return False
        try:
            top = names[N.resolve_top(run.lazy.cls, names,
                                      comps[0] if comps else f,
                                      run.lazy.layout, run.game,
                                      run.lazy.stem)]
        except (N.NameRefused, IndexError):
            return False
        v = it.factor if it.op == "scale" and it.factor is not None \
            else it.new
        if top == LIST and len(comps) == 3 and isinstance(comps[1], int):
            return not self.guard_member(run, key, comps[2], v, it.op)
        gone = self.dropped_rows.get((key, run._bi.mod_id))
        if top in (COUNT_BUY, COUNT_SELL) and len(comps) == 1 \
                and key not in self.structural and gone is not None:
            from cdumm.engine.format3_207 import _Refuse
            raise _Refuse(
                f"{f} is the number of the store's rows on that side, and "
                f"this mod's row changes to the store were refused ({gone}), "
                f"so the count that goes with them isn't written either")
        if top in (COUNT_BUY, COUNT_SELL) and len(comps) == 1 \
                and key in self.structural:
            verb = {"set": "sets", "add": "adds", "scale": "scales by"}[it.op]
            run.notes.append(
                f"'{run._bi.mod_name}': {run.lazy.entry_name(key) or key}."
                f"{f} is the number of the store's rows on that side, and "
                f"this Apply changes the store's rows, so CDUMM counts them "
                f"itself and the value the mod {verb} ({v!r}) isn't used")
            return True
        if top == HAS_RESTORE and len(comps) == 1:
            gone = self.dropped_marks.get((key, run._bi.mod_id))
            if key not in self.marked and gone is not None:
                from cdumm.engine.format3_207 import _Refuse
                raise _Refuse(
                    f"{f} says whether a row of the store has "
                    f"is_restore_item 1, and this mod's row changes to the "
                    f"store were refused ({gone}), so it isn't written "
                    f"either")
            if key in self.marked:
                run.notes.append(
                    f"'{run._bi.mod_name}': "
                    f"{run.lazy.entry_name(key) or key}.{f} says whether a "
                    f"row of the store has is_restore_item 1, and this Apply "
                    f"changes the store's rows, so CDUMM works it out itself "
                    f"and the value the mod gives ({v!r}) isn't used")
                return True
        return False

    def before(self, run, key: int) -> None:
        if key in self.checked:
            return
        from cdumm.engine.format3_207 import _Refuse
        why = self._check(run, key)
        if why:
            raise _Refuse(f"store {key} ({run.lazy.entry_name(key)})'s stock "
                          f"list isn't laid out the way every vanilla store's "
                          f"is ({why}), so CDUMM doesn't change its rows")
        self.checked.add(key)

    def _check(self, run, key: int) -> str | None:
        tree = run.T.tree(key)
        names = [n for n, _d in run.T.fields]
        rows = list(tree.children[names.index(LIST)].children)
        # The counts of a store whose rows nothing changes may have been
        # set by a mod already (they are written as given there).
        return store_invariants(
            key, rows, int(tree.children[names.index(COUNT_SELL)].value),
            int(tree.children[names.index(COUNT_BUY)].value),
            counts=key in self.structural)

    def after_set(self, run, key: int, r, new: Any) -> None:
        """Nothing beyond the engine's own rules (an item swap's twin key
        is set by ``format3_207._sync_drop_key``)."""

    def after_op(self, run, key: int) -> None:
        """Judged in ``after``."""

    def list_value(self, run, key: int, node: C.Node, v: Any) -> Any:
        """What is written for a list a mod gives as ``v``."""
        return v

    @staticmethod
    def normalize(run, node: C.Node, v: Any) -> Any:
        """A row's ``sub_data`` (m15) given as ``{"flag": 0, ...}`` is how
        older exports write "no unlock": the same as null."""
        p = node.parent
        if node.kind == C.OPT and isinstance(v, dict) and not v.get("flag") \
                and p is not None and p.kind == C.STRUCT \
                and len(p.children) == 19 and p.child("m15") is node:
            return None
        return v

    # -- rows -----------------------------------------------------------

    def template(self, run) -> bytes:
        from cdumm.engine.format3_207 import _Refuse
        tk = (run.lazy.stem.split(".", 1)[0], len(run.T.body))
        got = _TEMPLATES.get(tk)
        if got is None and tk not in _TEMPLATES:
            got = None
            names = [n for n, _d in run.T.fields]
            idx = names.index(LIST)
            for rec in run.T.records:
                if rec.span is None:
                    continue
                lst = run.T.vanilla_field(rec, idx)
                if lst is None:
                    continue
                for row in lst.children:
                    if self._minimal(row):
                        got = row.encode()
                        break
                if got is not None:
                    break
            _TEMPLATES[tk] = got
        if got is None:
            raise _Refuse(f"no vanilla stock row of {run.lazy.stem} is the "
                          f"plain kind a new row is built from")
        return got

    @staticmethod
    def _minimal(row: C.Node) -> bool:
        try:
            if _int(row, _TAG) != 0 or int(_get(row, ("m12", "v", "flag"))
                                           .value) != 1:
                return False
            pre = _get(row, _PRE)
            for i in range(3):
                if int(pre.children[i].children[0].children[0].value) != 0:
                    return False
            vals = [int(pre.children[i].value) for i in range(3, 9)]
            return (vals == [0, 0, 0, 1, 0, 65535]
                    and int(row.child("m7").value) == 0xFFFFFFFF
                    and int(row.child("m11").value) == 0
                    and int(row.child("m13").value) == 0
                    and int(row.child("m14").value) == 0
                    and len(row.child("m15").children) == 1
                    and int(row.child("m16").value) == 0
                    and int(row.child("m17").value) == 0
                    and len(row.child("m18").children) == 0)
        except (C.CodecError, IndexError, AttributeError):
            return False

    @staticmethod
    def _game_marks(T: C.Table, sha: str) -> dict[int, tuple[int, ...]]:
        """Store key -> the items the game's restore rows name there."""
        idx = [n for n, _d in T.fields].index(LIST)
        game = _RESTORE.get(sha)
        if game is None:
            game = {r.key: tuple(_restored(T.vanilla_field(r, idx)))
                    for r in T.records if r.span is not None}
            # (a store a mod deleted before this is missing: not kept)
            if len(game) == len(T.frame.entries):
                _RESTORE[sha] = game
        return game

    def _only_in_base(self, run) -> list[int]:
        """On a DLC copy: the items of the restore rows of the finished
        base stores it doesn't hold. The game loads both tables' stores
        together, so those count too."""
        if not run.lazy.dlc or run.lazy.base is None:
            return []
        if self._base_marks is None:
            sha = hashlib.sha256(run.lazy.base[0]).hexdigest()
            marks = dict(_RESTORE.get(sha) or self._game_marks(
                run.lazy.base_table(), sha))
            marks.update(run.base_marks)
            self._base_marks = [i for k, got in marks.items()
                                if not run.T.has(k) for i in got]
        return self._base_marks

    def finish(self, run) -> None:
        """Log the restore rows of each store whose marks a build changed,
        for the DLC copy's replay (``_only_in_base``)."""
        idx = [n for n, _d in run.T.fields].index(LIST)
        game = self._game_marks(run.T, run.lazy.pinned.sha256)
        for key, ops in run.ops.items():
            mine = [op for op in ops if not op.get("dlc")]
            if not mine:
                continue
            now = _restored(run.T.tree(key).children[idx]) \
                if run.T.has(key) else []
            if sorted(now) != sorted(game.get(key, ())):
                mine[-1]["marks"] = now

    def _restore_items(self, run, but: C.Node | None = None) -> list[int]:
        """The item of every restore row of every store, as the table is
        now (``but``: a row left out)."""
        idx = [n for n, _d in run.T.fields].index(LIST)
        game = self._game_marks(run.T, run.lazy.pinned.sha256)
        out: list[int] = list(self._only_in_base(run))
        for r in run.T.records:
            out += game.get(r.key, ()) if r.tree is None else \
                _restored(run.T.tree(r.key).children[idx], but)
        return out

    @staticmethod
    def _sub_data(js: dict) -> Any:
        """The unlock a mod gives for a row, None for none. Older exports
        write an absent one as {"flag": 0, ...} with leftover bytes after
        the flag. Without a flag it is an unlock: the condition says so."""
        sub = js.get("sub_data")
        if not isinstance(sub, dict):
            return sub
        if sub.get("flag") is None:
            return {**sub, "flag": 1}
        return sub if sub["flag"] else None

    def _same_lock(self, row: C.Node, sub: Any) -> bool:
        """Whether ``sub`` is the unlock ``row`` has: its condition and its
        two hashes (the byte between them has no name in ``sub_data``)."""
        from cdumm.engine import condition_tree_207 as CT
        raw = row.child("m15").encode()
        try:
            cond = sub["lookup_a"]
            want = b"\1\1\1" + CT.encode_tree(cond["tree"]) + bytes(
                cond[t] for t in ("tail_a", "tail_b", "tail_c"))
            return len(raw) == len(want) + 9 and raw[:-9] == want \
                and raw[-8:] == struct.pack("<II", sub["lookup_b"],
                                            sub["lookup_c"])
        except (CT.TreeRefused, KeyError, TypeError, ValueError,
                struct.error):
            return False

    @staticmethod
    def _dead_lock(run, lock: bytes) -> str | None:
        """Why the knowledge of unlock ``lock`` can't unlock a row."""
        know = struct.unpack_from("<I", lock, 6)[0]
        if run.live_in is None or run.live_in("knowledgeinfo", know):
            return None
        return (f"the row is unlocked by knowledge {know}, which isn't in "
                f"{run.game}'s knowledgeinfo")

    @staticmethod
    def _put_lock(row: C.Node, lock: bytes) -> None:
        opt = row.child("m15")
        opt.children[:] = C.decode_value(opt.desc, lock).children
        for c in opt.children:
            c.parent = opt
        opt._touch()

    def _unlock(self, run, sub: Any) -> bytes:
        """The bytes of a new row's ``sub_data``: the condition that
        unlocks it, and the two hashes after it. The row's m15 holds the
        condition with its flags, then a u8 and the hashes (DMM's lookup_b
        and lookup_c). Only a single CheckKnowledge is written, on a
        knowledge the game has, with a pair of hashes a store row of the
        game unlocked by one CheckKnowledge has too: what the hashes
        name isn't known."""
        from cdumm.engine import condition_tree_207 as CT
        from cdumm.engine.format3_207 import _is_int, _Refuse
        tail = ("tail_a", "tail_b", "tail_c")
        cond = sub.get("lookup_a") if isinstance(sub, dict) else None
        if not isinstance(cond, dict) or set(cond) != {"tree", *tail} \
                or set(sub) != {"flag", "lookup_a", "lookup_b", "lookup_c"} \
                or sub["flag"] != 1:
            raise _Refuse(f"a new row's unlock (sub_data) is null or a flag "
                          f"of 1, a condition in lookup_a, lookup_b and "
                          f"lookup_c, not {sub!r:.200}")
        try:
            tree = CT.encode_tree(cond["tree"])
        except CT.TreeRefused as exc:
            raise _Refuse(f"the row's unlock condition: {exc}") from None
        if tree[:3] != b"\3\x24\0" or \
                tuple(cond[t] for t in tail) != CT.FLAGS:
            raise _Refuse(f"a new row can only be unlocked by one "
                          f"CheckKnowledge on {run.game}, not by "
                          f"{sub['lookup_a']!r:.200}")
        pair = (sub["lookup_b"], sub["lookup_c"])
        if not all(_is_int(v) and 0 <= v < 1 << 32 for v in pair):
            raise _Refuse(f"lookup_b and lookup_c are whole numbers, not "
                          f"{pair!r}")
        end = struct.pack("<BII", 1, *pair)
        if end not in self._lock_ends(run):
            raise _Refuse(
                f"no store row of {run.game} unlocked by a knowledge has the "
                f"lookup_b and lookup_c the mod gives ({pair[0]}, {pair[1]}), "
                f"and what they name isn't known")
        return b"\1\1\1" + tree + bytes(CT.FLAGS) + end

    @staticmethod
    def _lock_ends(run) -> set[bytes]:
        """What follows the condition of the game's store rows that one
        CheckKnowledge unlocks (of the base table, for a DLC copy: a row
        that goes there was judged by it)."""
        dlc = run.lazy.dlc and run.lazy.base is not None
        sha = hashlib.sha256(run.lazy.base[0]).hexdigest() if dlc \
            else run.lazy.pinned.sha256
        if sha not in _LOCK_ENDS:
            i = run.lazy.field_names().index(LIST)
            T = run.lazy.base_table() if dlc else run.lazy.table
            got = set()
            for rec in T.records:
                stock = T.vanilla_field(rec, i) if rec.span else None
                for row in stock.children if stock is not None else ():
                    raw = row.child("m15").encode()
                    if raw[:6] == b"\1\1\1\3\x24\0" and len(raw) == 28 \
                            and raw[-9] == 1:
                        got.add(raw[-9:])
            _LOCK_ENDS[sha] = got
        return _LOCK_ENDS[sha]

    def _build(self, run, key: int, lst: C.Node, js: Any,
               gone: C.Node | None = None) -> tuple[bytes, list[str], Any]:
        """A new row from the mod's JSON (plan rules 2b), as bytes, the
        notes about it, and the JSON of the row as it was written (``js``
        itself unless its restore mark was left out). ``gone`` is the row
        it takes the place of."""
        from cdumm.engine.format3_207 import _Refuse
        if not isinstance(js, dict):
            raise _Refuse(f"a stock row is an object of row values, not "
                          f"{js!r}")
        notes: list[str] = []
        game = run.game
        la = js.get("lookup_a", key)
        if la != key:
            raise _Refuse(f"the row's lookup_a ({la!r}) isn't the store's "
                          f"key {key}")
        for name, ok in _FIXED_OK.items():
            if name in js and js[name] not in ok:
                raise _Refuse(f"{name} must be {' or '.join(map(str, ok))} "
                              f"(or left out) for a new row on {game}; the "
                              f"mod gives {js[name]!r}")
        sub = self._sub_data(js)
        lock = self._unlock(run, sub) if sub is not None else None
        dead = self._dead_lock(run, lock) if lock is not None else None
        if dead:
            raise _Refuse(dead)
        if js.get("effect_list") not in (None, []):
            raise _Refuse(f"effect_list must be empty for a new row on "
                          f"{game}")
        val = js.get("value")
        if not isinstance(val, dict):
            raise _Refuse("the row has no 'value' object naming its item")
        pay = val.get("payload") if isinstance(val.get("payload"), dict) \
            else {}
        disc = val.get("disc", pay.get("type", 0))
        if disc not in (0, "Disc0", None):
            raise _Refuse(f"only case 0 items (value.disc 0) can be added on "
                          f"{game}; the row gives {disc!r}")
        q, b = val.get("raw_q"), pay.get("body")
        item = b if q is None else q
        if not isinstance(item, int) or isinstance(item, bool) or item <= 0:
            raise _Refuse("the row's item key (value.raw_q / "
                          "value.payload.body) is missing")
        if q is not None and b is not None and q != b:
            raise _Refuse(f"value.raw_q ({q}) and value.payload.body ({b}) "
                          f"must be the same item key")
        if item >= 1 << 32:
            raise _Refuse(f"item key {item} doesn't fit")
        for name, want in _VALUE_FIXED.items():
            if name == "raw_g" and _is_zero(val.get(name)):
                # an enchant level: 65535 (none) on all 7,340 stock rows of
                # game 2.07.03, and what 0 does in a row isn't known. The
                # row is written as the game's are, and the mod's player
                # is told (``raw_g`` in ``format3_207``'s summaries)
                continue
            if name in val and val[name] != want:
                raise _Refuse(f"value.{name} must be {want} (or left out) for "
                              f"a new row on {game}; the mod gives "
                              f"{val[name]!r}")
        for name in ("lookup_a", "lookup_b", "lookup_c"):
            if val.get(name) not in _NO_COND:
                raise _Refuse(
                    f"value.{name} is {val[name]!r}, an older game version's "
                    f"condition key; {game} rows carry the condition itself, "
                    f"and CDUMM writes only rows with no condition")
        fa = getattr(run, "failed", {}).get("iteminfo", {}).get(item)
        if fa is not None:
            from cdumm.engine.format3_207 import ref_why
            raise _Refuse(ref_why("iteminfo", item, fa,
                                  run._bi.mod_id if run._bi else -1))
        keys = run.item_keys()
        if keys is not None and item not in keys:
            if item in run.dlc_items():
                # The game adds the DLC's items only when it loads the DLC,
                # and then its DLC copy of a store replaces the base store
                # of the same key: the row belongs in that copy only.
                from cdumm.engine.format3_207 import _NoCopy, _Route
                if getattr(run, "dlc_route", False):
                    got = run.dlc_only(key, (
                        f"item {item} is in a DLC copy of iteminfo only, so "
                        f"the row goes into the DLC copy of store {key} "
                        f"only"))
                    if isinstance(got, _Route):
                        raise got
                    raise _NoCopy(
                        f"item {item} is in a DLC copy of iteminfo only, so "
                        f"a row naming it belongs in a DLC copy of the store "
                        f"(the game merges a DLC copy into storeinfo record "
                        f"by record when the DLC loads, its record replacing "
                        f"the base one), and no DLC copy of storeinfo holds "
                        f"store {key} or can be given it ({got})")
                raise _Refuse(
                    f"item {item} is in a DLC copy of iteminfo only, not in "
                    f"the base table on {game}; CDUMM writes store rows into "
                    f"the base storeinfo and doesn't route a row into a DLC "
                    f"copy of it, so a row naming a DLC-only item isn't "
                    f"written")
            raise _Refuse(f"item {item} isn't an item in {game}'s iteminfo "
                          f"or its DLC copies")
        if keys is None:
            notes.append(f"item {item} wasn't checked against iteminfo")
        ints = {}
        for name, (m, default) in _ROW_INTS.items():
            if name.endswith("_116") and "low_price_threshold_count" in js:
                continue
            v = js.get(name, default)
            if isinstance(v, bool):
                v = int(v)
            if not isinstance(v, int) or v < 0:
                raise _Refuse(f"{name} must be a whole number, not {v!r}")
            ints[m] = v
        if not ints["m9"] and not ints["m10"]:
            raise _Refuse("the row is on no side: set flag_c (buy) or "
                          "flag_b (sell)")
        ignored = sorted(k for k in js if k not in _ROW_KNOWN) + sorted(
            f"value.{k}" for k in val if k not in _VALUE_KNOWN)
        if ignored:
            notes.append(f"ignored row field(s) {', '.join(ignored)}")
        row = C._coerce(lst.plan[1], C._plan(lst.plan[1]), self.template(run))
        C.set_node(row.child("m0"), key)
        for m, v in ints.items():
            n = row.child(m)
            try:
                C.set_node(n, v)
            except C.CodecError:
                raise _Refuse(f"{v} doesn't fit row member {m}") from None
        C.set_node(_get(row, _RAW_Q), item)
        C.set_node(_get(row, _BODY), item)
        if lock is not None:
            self._put_lock(row, lock)
        # save slot: the mod's raw_e when it is free in this store (a
        # slot a removed vanilla row held counts as taken)
        used = {int(r.child("m6").value) for r in lst.children} | {
            int(r.child("m6").value) for r in run._state(lst).vanilla}
        want = js.get("raw_e")
        if isinstance(want, int) and not isinstance(want, bool) \
                and want not in used and 0 <= want < 0xFFFFFFFF:
            slot = want
        else:
            slot = (max(used) + 1) if used else 0
            if want is not None:
                # the row works all the same, so this is for the log only
                logger.info("'%s': %s: raw_e %r is taken in this store, so "
                            "the row's save slot is %d", run._bi.mod_name,
                            run.lazy.entry_name(key) or key, want, slot)
        C.set_node(row.child("m6"), slot)
        if js.get("is_restore_item"):
            if item in self._restore_items(run, gone):
                run._sums.append((run._bi.mod_name, "restore", key,
                                  f"item {item}", 1))
                js = {**js, "is_restore_item": 0}
            else:
                C.set_node(row.child("m11"), 1)
        data = row.encode()
        again = C.decode_value(row.desc, data)
        if again.encode(fresh=True) != data:
            raise _Refuse("the new row doesn't encode back to its bytes")
        if _is_zero(val.get("raw_g")):
            run._sums.append((run._bi.mod_name, "raw_g", key,
                              f"item {item}", 1))
        return data, notes, js

    def from_blob(self, run, key: int, given: dict[str, tuple]
                  ) -> tuple[list[dict], tuple[str, ...]]:
        """What a store a mod gives as bytes does to its stock rows, as
        the changes a mod would write for it, and the fields that follow
        from the rows. ``given``: field name -> (the game's node, the
        mod's). A row is the item and the side it is on, as everywhere
        here: one the store has takes the prices, the amount and the
        threshold that differ from the game's, and loses its unlock when
        the mod's has none; the others are added (the items only the DLC
        has apart, for they go into its copy), and a row of the game the
        mod leaves out goes. A row's place and save slot are the store's
        own; a note says so when the mod's are others."""
        from cdumm.engine.format3_207 import _Refuse
        was, now = given.get(LIST, (None, None))
        if was is None or was.encode() == now.encode():
            return [], ()       # (``consumes`` has the counts)
        have: dict[tuple[int, str], C.Node] = {}
        for r in was.children:
            have.setdefault((_item(r), _side(r)), r)
        lst = self._rows(run, key)
        mine = {self.identity(run, key, lst, r): r for r in lst.children}
        st = run._state(lst)
        run.whole_rows(key, lst, now)
        #: the game's rows other changes took out -> the mod that did
        away = {hid: st.removed_by[id(r)] for r in st.vanilla
                if id(r) in st.removed_by
                and (hid := self.identity(run, key, lst, r)) not in mine}
        #: and those the mod itself did, by name
        out = {hid: h for r in st.vanilla
               if (hid := self.identity(run, key, lst, r)) in away
               and (h := run._takers.get(id(r))) is not None
               and h.mod_id == run._bi.mod_id and not h.by_bytes}
        said = f"'{run._bi.mod_name}': {run.lazy.entry_name(key) or key}"
        ops: list[dict] = []
        adds: dict[bool, list[dict]] = {False: [], True: []}
        seen: set = set()
        #: the rows both have, in the mod's order, and what of their place
        #: or save slot is another
        order: list = []
        slots: set[str] = set()
        keys = run.item_keys()
        for n, row in enumerate(now.children):
            hid = (_item(row), _side(row))
            if hid in seen:
                run.notes.append(
                    f"'{run._bi.mod_name}': {run.lazy.entry_name(key) or key}"
                    f": {self.describe(hid)} is listed more than once; the "
                    f"first one is used")
                continue
            seen.add(hid)
            js = {name: int(row.child(m).value)
                  for name, (m, _d) in _ROW_INTS.items()
                  if name != "low_price_threshold_count_116"}
            js.update(lookup_a=int(row.child("m0").value),
                      raw_e=int(row.child("m6").value),
                      value={"raw_q": hid[0],
                             "payload": {"type": "Disc0", "body": hid[0]}})
            old = have.get(hid)
            if old is None:
                if not self._minimal(row):
                    raise _Refuse(
                        f"the row the mod adds for {self.describe(hid)} has "
                        f"more to it than an item, prices and an amount, "
                        f"which CDUMM can't take from bytes")
                adds[keys is not None and hid[0] not in keys
                     and hid[0] in run.dlc_items()].append(js)
                continue
            other = [n for n, a, b in zip(row.names, old.children,
                                          row.children, strict=True)
                     if a.encode() != b.encode()]
            order.append(hid)
            slots.update(m for m in ("m5", "m6") if m in other and not (
                m == "m5" and int(row.child(m).value) == n))
            if "m15" in other and len(row.child("m15").children) == 1:
                js["sub_data"] = None
                other.remove("m15")
            odd = set(other) - {"m1", "m2", "m3", "m4", "m5", "m6"}
            if odd:
                raise _Refuse(
                    f"the mod carries the store as bytes and changes more in "
                    f"the row of {self.describe(hid)} than its prices and "
                    f"amount ({', '.join(sorted(odd))}), which CDUMM can't "
                    f"take from bytes")
            change = {name: js[name] for name in (
                "raw_a", "raw_b", "raw_c", "low_price_threshold_count")
                if _ROW_INTS[name][0] in other}
            if "sub_data" in js:
                change["sub_data"] = None
            for name in change:
                m = "m15" if name == "sub_data" else _ROW_INTS[name][0]
                if hid in mine and mine[hid].child(m).encode() \
                        != row.child(m).encode():
                    run._note_lost(key, mine[hid].child(m),
                                   f"{LIST} ({self.describe(hid)}).{name}",
                                   "sets it")
            if change and hid in out:
                run._taken_out(f"{LIST} ({self.describe(hid)})", out[hid],
                               (run._bi.mod_id, run._bi.seq))
            if change and hid in away:
                raise _Refuse(f"the mod's bytes change the row of "
                              f"{self.describe(hid)}, which "
                              f"'{away[hid]}' took out of the shop")
            if change:
                # (the rest of the row may be another mod's by now)
                ops.append({"op": "list_set", "where": self._where(hid),
                            "new": {**change, **{n: js[n] for n in (
                                "flag_b", "flag_c", "value")}}})
        what = [w for w, hit in (
            ("the place", "m5" in slots or order != [
                h for h in have if h in seen]),
            ("the save slot", "m6" in slots)) if hit]
        if what:
            run.notes.append(
                f"{said}: the record this mod carries as bytes gives rows of "
                f"the shop {' and '.join(what)} of their own. The shop's rows "
                f"keep theirs, so that part of the mod isn't written")
        for h in have:
            if h in seen or h in out:
                continue
            if h in away:
                run.notes.append(
                    f"'{run._bi.mod_name}': {run.lazy.entry_name(key) or key}"
                    f".{LIST}: the row of {self.describe(h)} was already "
                    f"removed by '{away[h]}'")
                continue
            ops.append({"op": "list_remove", "new": None,
                        "where": self._where(h)})
            if h in mine:
                run._note_lost(key, mine[h], f"{LIST} ({self.describe(h)})",
                               "leaves it out")
        ops += [{"op": "list_extend", "new": rows, "where": None}
                for rows in adds.values() if rows]
        if ops:
            self.structural.add(key)
            self.marked.add(key)
        # Counts that are right for these rows only go with them; others
        # are a wish like one given by name (``consumes``).
        right = {COUNT_BUY: sum(_side(r) in "BX" for r in now.children),
                 COUNT_SELL: sum(_side(r) in "SX" for r in now.children),
                 HAS_RESTORE: int(bool(_restored(now)))}
        return [{"field": LIST, **op} for op in ops], (LIST, *(
            name for name, n in right.items()
            if key in (self.marked if name == HAS_RESTORE
                       else self.structural)
            and int(given[name][1].value) == n))

    def rows_differ(self, run, key: int, lst: C.Node, given: C.Node
                    ) -> tuple[str, str] | None:
        """Where the shop's rows as the current mod has them aren't the
        ones its bytes give: ``(what it has, what they give)``. A row's
        place and save slot don't count, nor a row only the DLC's copy
        can have."""
        keys = run.item_keys()

        def rows(nodes: list[C.Node]) -> dict[tuple[int, str], C.Node]:
            got: dict[tuple[int, str], C.Node] = {}
            for r in nodes:
                if keys is None or _item(r) in keys \
                        or _item(r) not in run.dlc_items():
                    got.setdefault((_item(r), _side(r)), r)
            return got
        mine = rows(run._state(lst).view(run._bi.mod_id))
        its = rows(given.children)
        for hid in dict.fromkeys((*mine, *its)):
            a, b = mine.get(hid), its.get(hid)
            what = self.describe(hid)
            if a is None or b is None:
                there = f"a row of {what}", f"no row of {what}"
                return there[::-1] if a is None else there
            for m in ("m1", "m2", "m3", "m4"):
                if not run._as_given(a.child(m), b.child(m)):
                    name = next(n for n, (x, _d) in _ROW_INTS.items()
                                if x == m)
                    return tuple(f"{int(x.child(m).value)} ({name} of "
                                 f"{what})" for x in (a, b))
            if len(a.child("m15").children) != len(b.child("m15").children):
                return tuple(
                    f"{'an' if len(x.child('m15').children) > 1 else 'no'} "
                    f"unlock of {what}" for x in (a, b))
        return None

    @staticmethod
    def _where(hid: tuple[int, str]) -> dict:
        return {"item_key": hid[0], "flag_c": int(hid[1] in "BX"),
                "flag_b": int(hid[1] in "SX")}

    def _place(self, lst: C.Node, side: str) -> int:
        if side == "S":
            return len(lst.children)
        last = -1
        for i, r in enumerate(lst.children):
            if int(r.child("m10").value) != 0:
                last = i
        return last + 1

    def new_element(self, run, key: int, lst: C.Node, shape: str, js: Any,
                    pos: int | None) -> C.Node:
        self.before(run, key)
        data, notes, put = self._build(run, key, lst, js)
        if put is not js:
            run.log_part(js, put)
        # The store's own order decides where a row goes (a mod's index
        # can't put a buy row among the sell rows).
        side = self.identity_js(run, key, js)[1]
        node = run.insert(lst, self._place(lst, side), data)
        for n in notes:
            run.notes.append(f"'{run._bi.mod_name}': "
                             f"{run.lazy.entry_name(key) or key}: {n}")
        run.hook_keys.add(key)
        return node

    def list_set(self, run, key: int, lst: C.Node, row: C.Node, js: Any,
                 shape: str) -> bool:
        """A ``list_set`` on a stock row. A whole row (it names its item
        in ``value``) replaces the row: the old row goes and a row built
        from the mod's values goes in on its side. Returns False when the
        set names members only (the engine sets those)."""
        if not isinstance(js, dict) or not isinstance(js.get("value"), dict):
            for name in ("raw_e", "m6"):
                if name in js:
                    from cdumm.engine.format3_207 import _Refuse
                    raise _Refuse("a stock row's raw_e (m6) isn't changed: "
                                  "it looks like the row's save slot")
            return False
        self.before(run, key)
        hid = self.identity_js(run, key, js)
        if hid is not None and hid == self.identity(run, key, lst, row):
            # The same item on the same side: keep the row, take the
            # mod's prices, quantity, threshold and unlock.
            put = self._take_numbers(run, key, row, js)
            if put is not js:
                run.log_part(js, put)
            return True
        data, notes, put = self._build(run, key, lst, js, row)
        if put is not js:
            run.log_part(js, put)
        st = run._state(lst)
        run.remove(lst, row)
        st.removed_by[id(row)] = run._bi.mod_name
        node = run.insert(lst, self._place(lst, hid[1]), data)
        view = st.view(run._bi.mod_id)
        run._log_view(view)
        for i, v in enumerate(view):
            if v is row:
                view[i] = node
        for n in notes:
            run.notes.append(f"'{run._bi.mod_name}': "
                             f"{run.lazy.entry_name(key) or key}: {n}")
        run.hook_keys.add(key)
        return True

    def _take_numbers(self, run, key: int, row: C.Node, js: dict) -> dict:
        """Give ``row`` the prices, amount, threshold and unlock of the
        same row as a mod gives it. Returns ``js`` as it was taken: without
        an unlock CDUMM can't write, for which the row keeps its own."""
        from cdumm.engine.format3_207 import _Refuse
        its = self.describe((_item(row), _side(row)))
        for name in ("raw_a", "raw_b", "raw_c", "low_price_threshold_count",
                     "low_price_threshold_count_116"):
            if name in js and isinstance(js[name], int) \
                    and not isinstance(js[name], bool):
                n = row.child(_ROW_INTS[name][0])
                v = run.encode_int(key, n, js[name], None)
                run.give(n, struct.pack(n.plan[1], v), f"{name} of {its}",
                         js[name])
                if int(n.value) != v:
                    run.set_leaf(n, v)
                elif run.bytes_mods:
                    run._log_val(n)     # (it is this mod's now as well)
        sub = self._sub_data(js)
        opt = row.child("m15")
        if sub is None:
            if "sub_data" in js:
                run.give(opt, b"\0", f"sub_data of {its}")
                if len(opt.children) > 1:
                    run.set_leaf(opt.children[0], 0)
        elif self._same_lock(row, sub):
            run.give(opt, opt.encode(), f"sub_data of {its}", "an unlock")
        else:
            try:
                lock = self._unlock(run, sub)
            except _Refuse as exc:
                why = str(exc)
            else:
                why = self._dead_lock(run, lock)
                if why and run.replay:
                    raise _Refuse(why)  # (the mirror can't tell this again)
                if not why:
                    run.give(opt, lock, f"sub_data of {its}", "an unlock")
                    run._log_kids(opt)
                    self._put_lock(row, lock)
            if why:
                run._sums.append((run._bi.mod_name, "lock", key,
                                  f"item {_item(row)}: {why}", 1))
                js = {k: v for k, v in js.items() if k != "sub_data"}
        # The mark stays the row's own, as its save slot does: a plain 0
        # in a row given whole would take the game's restore row away.
        mark = _flag(js, "is_restore_item", 0)
        has = int(row.child("m11").value)
        if "is_restore_item" in js and isinstance(mark, int) \
                and bool(mark) != bool(has):
            run._sums.append((run._bi.mod_name, "mark", key,
                              f"item {_item(row)} stays {has}", 1))
        return js

    def translate_where(self, run, key: int, where: dict) -> dict:
        out = {}
        for k, v in where.items():
            out["value.raw_q" if k == "item_key" else k] = v
        return out

    def set_list(self, run, key: int, lst: C.Node, items: list, shape: str
                 ) -> None:
        """A whole stock list set: rows matched by (item, side) keep their
        bytes and take the mod's prices, quantity, threshold and unlock;
        new rows are built; rows the list leaves out go."""
        self.before(run, key)
        st = run._state(lst)
        cur = list(lst.children)
        pool: dict[Any, list[C.Node]] = {}
        for r in cur:
            pool.setdefault(self.identity(run, key, lst, r), []).append(r)
        final: list[C.Node] = []
        matched = 0
        added_ids: list[str] = []
        skipped: list[str] = []
        kept_js: list = []
        late: dict[str, list] = {}
        late_at: int | None = None
        seen: set = set()
        for js in items:
            hid = self.identity_js(run, key, js)
            if hid is not None and hid in seen:
                skipped.append(f"{self.describe(hid)} is listed more than "
                               f"once; the first one is used")
                continue
            if hid is not None:
                seen.add(hid)
            hit = pool.get(hid) if hid is not None else None
            if hit:
                row = hit.pop(0)
                kept_js.append(self._take_numbers(run, key, row, js))
                final.append(row)
                matched += 1
                continue
            from cdumm.engine.format3_207 import _Refuse, _Route
            try:
                data, _notes, put = self._build(run, key, lst, js)
            except _Route as exc:
                if not exc.adds:
                    # The copy has its own rows for this store, and the
                    # mod's list may name them: it takes the list whole.
                    exc.miss = lst, 0
                    exc.said = (
                        f"'{run._bi.mod_name}': "
                        f"{run.lazy.entry_name(key) or key}: the stock list "
                        f"it sets names items only the DLC has, so it goes "
                        f"into the DLC's copy of the shop only; the base "
                        f"game's shop, the one used without the DLC, keeps "
                        f"its rows")
                    raise
                # The DLC has no copy of this store, so the base store
                # takes the list, and the copy it gets the rows only the
                # DLC has the items of.
                if late_at is None:
                    late_at = len(final)
                late.setdefault(exc.why, []).append(js)
                continue
            except _Refuse as exc:
                skipped.append(f"{self.describe(hid) if hid else 'a row'}: "
                               f"{exc}")
                continue
            node = run.insert(lst, len(lst.children), data)
            final.append(node)
            kept_js.append(put)
            added_ids.append(str(hid[0]) if hid else "?")
        if len(kept_js) != len(items) \
                or any(a is not b for a, b in zip(kept_js, items)):
            # What was applied is logged, so a build again from the log
            # (the runtime gate, which has no iteminfo to check items
            # against, and the DLC replay) gives the same rows.
            run.log_new(items, kept_js)
        removed = [r for r in cur if not any(r is f for f in final)]
        run._whole_now.append(lst)
        run._log_kids(lst)
        for r in removed:
            st.removed_by[id(r)] = run._bi.mod_name
        lst.children[:] = final
        for r in final:
            r.parent = lst
        lst._touch()
        view = st.view(run._bi.mod_id)
        run._log_view(view)
        view[:] = final
        run._miss(lst, None)
        if late_at is not None:
            run._miss(lst, late_at)
        name = run.lazy.entry_name(key) or key
        gone = [str(_item(r)) for r in removed]
        run.notes.append(
            f"'{run._bi.mod_name}': {name}: stock list set: {matched} row(s) "
            f"kept, {len(added_ids)} added"
            + (f" (items {', '.join(added_ids)})" if added_ids else "")
            + f", {len(removed)} removed"
            + (f" (items {', '.join(gone)}, not in the mod's list)"
               if gone else ""))
        for s in skipped:
            run.notes.append(f"'{run._bi.mod_name}': {name}: a row of the "
                             f"list wasn't added: {s}")
        if late:
            run.dlc_too(key, next(iter(late)), {
                "field": LIST, "op": "list_extend",
                "new": [js for rows in late.values() for js in rows]})
        run.hook_keys.add(key)

    def merge_members(self, run, key: int, row: C.Node, js: Any,
                      merge_key: str) -> dict:
        """The members a ``list_merge`` element sets on the row it matched:
        everything it names but the merge key itself, its item (which
        must be the row's) and the store key; the rules of
        ``guard_member`` apply."""
        from cdumm.engine.format3_207 import _Refuse
        if not isinstance(js, dict):
            raise _Refuse(f"a list_merge element is an object of row values, "
                          f"not {js!r}")
        top = merge_key.split(".", 1)[0]
        out = {}
        for k, v in js.items():
            if k == merge_key or k == top and k != "value":
                continue
            if k == "lookup_a":
                if v != key:
                    raise _Refuse(f"the row's lookup_a ({v!r}) isn't the "
                                  f"store's key {key}")
                continue
            if k == "value":
                hid = self.identity_js(run, key, {"value": v})
                if hid is not None and hid[0] != _item(row):
                    raise _Refuse(
                        f"the element names item {hid[0]}, and the row "
                        f"its {merge_key} matched holds item {_item(row)}")
                continue
            out[k] = v
        return self.guard_members(run, key, out)

    def check_new(self, run, key: int) -> None:
        """The rules every store of the game follows, for a store a mod
        gives whole (``format3_207._record_from_fields``): nothing in it is
        put right, so what breaks one is refused."""
        from cdumm.engine.format3_207 import _Refuse
        tree = run.T.tree(key)
        names = [n for n, _d in run.T.fields]
        rows = list(tree.children[names.index(LIST)].children)
        why = store_invariants(
            key, rows, int(tree.children[names.index(COUNT_SELL)].value),
            int(tree.children[names.index(COUNT_BUY)].value))
        slots = [int(r.child("m6").value) for r in rows]
        if why is None and len(set(slots)) != len(slots):
            why = "two rows have one save slot (raw_e)"
        if why is None:
            has = int(tree.child(HAS_RESTORE).value)
            if has != any(int(r.child("m11").value) for r in rows):
                why = (f"{HAS_RESTORE} is {has}, and it says whether a "
                       f"row's is_restore_item is 1")
        if why is None:
            why = self._restore_twice(run, rows)
        if why:
            raise _Refuse(f"the new store isn't laid out the way every "
                          f"store of the game is: {why}")
        keys = run.item_keys()
        for r in rows if keys is not None else ():
            if _int(r, _TAG) == 0 and _item(r) not in keys:
                raise _Refuse(f"item {_item(r)} isn't an item in "
                              f"{run.game}'s iteminfo")
        # its counts and its flag follow its rows from here on
        self.structural.add(key)
        self.marked.add(key)

    def check_clone(self, run, key: int) -> None:
        """Refuses a copy of a store that brings its restore rows along:
        each of those items then has two."""
        from cdumm.engine.format3_207 import _Refuse
        why = self._restore_twice(
            run, list(self._rows(run, key).children))
        if why:
            raise _Refuse(f"the copy of the store can't be added: {why}")

    def _restore_twice(self, run, rows: list[C.Node]) -> str | None:
        """Why the game wouldn't load the shops with these rows of one
        store (an item with a second restore row), or None."""
        mine = {_item(r) for r in rows if int(r.child("m11").value) != 0}
        every = self._restore_items(run) if mine else []
        two = sorted(i for i in mine if every.count(i) > 1)
        return (f"item {two[0]} has two rows with is_restore_item 1, and "
                f"the game refuses to load its shops then") if two else None

    def after(self, run, key: int) -> str | None:
        tree = run.T.tree(key)
        names = [n for n, _d in run.T.fields]
        lst = tree.children[names.index(LIST)]
        rows = list(lst.children)
        order = sorted(range(len(rows)),
                       key=lambda i: (1 if _side(rows[i]) == "S" else 0, i))
        if order != list(range(len(rows))):
            run._log_kids(lst)
            lst.children[:] = [rows[i] for i in order]
            lst._touch()
            rows = list(lst.children)
        for i, r in enumerate(rows):
            if int(r.child("m5").value) != i:
                run.set_leaf(r.child("m5"), i)
        buy = sum(int(r.child("m10").value) != 0 for r in rows)
        sell = sum(int(r.child("m9").value) != 0 for r in rows)
        counts = key in self.structural
        if counts:
            for name, v in ((COUNT_BUY, buy), (COUNT_SELL, sell)):
                n = tree.children[names.index(name)]
                if int(n.value) != v:
                    run.set_leaf(n, v)
        if key in self.marked:
            has = tree.child(HAS_RESTORE)
            want = int(bool(_restored(lst)))
            if int(has.value) != want:
                run.set_leaf(has, want)
        if _runs(rows) not in RUNS_OK:
            return (f"store {key} ({run.lazy.entry_name(key)}): "
                    f"{runs_rule(_runs(rows))}, so the row changes that make "
                    f"them so were left out")
        why = store_invariants(key, rows, sell, buy, counts=counts)
        why = why or self._restore_twice(run, rows)
        if why:
            return (f"store {key} ({run.lazy.entry_name(key)})'s rows came "
                    f"out wrong after the batch ({why}); its row changes "
                    f"were left out")
        return None


class NpcFriendlyHook:
    """npcfriendlyinfo: a record's key is ``_fromCharacterInfo`` in its
    high 32 bits and ``_toCharacterInfo`` in its low 32, on all 153 of game
    2.07.03's. A change that leaves a record under another key is refused
    with the key to use. It is judged after the batch, so a new record and
    the characters set on it later go together."""

    TO, FROM = "_toCharacterInfo", "_fromCharacterInfo"

    def owns(self, shape: str) -> bool:
        return False

    def owns_top(self, top: str) -> bool:
        return top in (self.TO, self.FROM)

    def identity(self, run, key: int, lst: C.Node, elem: C.Node) -> Any:
        return None

    def prescan(self, run, order) -> None:
        """Nothing to know beforehand."""

    def note_dropped(self, run, dropped) -> None:
        """Nothing depends on what was left out."""

    def finish(self, run) -> None:
        """Nothing to log for the DLC copies."""

    def consumes(self, run, key: int, it) -> bool:
        return False

    def from_blob(self, run, key: int, given: dict[str, tuple]
                  ) -> tuple[list, tuple[str, ...]]:
        """Nothing here is worked out from anything else."""
        return [], ()

    def before(self, run, key: int) -> None:
        """Any record may be changed."""

    def after_set(self, run, key: int, r, new: Any) -> None:
        """Judged in ``after``."""

    def after_op(self, run, key: int) -> None:
        """Judged in ``after``."""

    @staticmethod
    def normalize(run, node: C.Node, v: Any) -> Any:
        return v

    def list_value(self, run, key: int, node: C.Node, v: Any) -> Any:
        """What is written for a list a mod gives as ``v``."""
        return v

    def check_new(self, run, key: int) -> None:
        """A record a mod adds: judged in ``after`` like a changed one."""
        run.hook_keys.add(key)

    check_clone = check_new

    def after(self, run, key: int) -> str | None:
        if not run.T.has(key):
            return None
        tree = run.T.tree(key)
        to, frm = (int(tree.child(n).value) for n in (self.TO, self.FROM))
        want = frm << 32 | to
        if key == want:
            return None
        return (f"the key of an npcfriendlyinfo record is made of its two "
                f"characters ({self.FROM} x 4294967296 + {self.TO}, on every "
                f"one of the game's records), and this would leave record "
                f"{key} with {self.FROM} {frm} and {self.TO} {to}, whose key "
                f"is {want}. For that pair, clone a record with new_key "
                f"{want} and set both characters in its patches")


def _slot_no(slot: C.Node) -> int:
    """The number (``_equipSlotNo``) of an equipment slot."""
    return int(slot.child("m0").child("m2").value)


class EquipSlotHook(NpcFriendlyHook):
    """equipslotinfo: the equipment slots of a character (``_list``).

    A slot's place in the list is its ``_equipSlotNo`` (m2) on all 259 of
    game 2.07.03's, so a change that leaves one elsewhere is refused.

    ``_equipTypeList`` (m0) lists the weapon and armour types a slot takes.
    A mod gives it whole, and one made before a type was added to the game
    would take it away without meaning to (Kliff's one-hand spear gun). So
    a type of the game's list that the mod's list lacks is kept, with a
    note, unless the mod names it anywhere: then it knows it."""

    LIST = "_list"

    def __init__(self) -> None:
        #: mod id -> every number its changes to the table give
        self.named: dict[int, set[int]] = {}
        #: (mod id, seq, record key) of the changes that set the whole list,
        #: and of those that add the record
        self.whole: set[tuple[int, int, int]] = set()
        self.adds: set[tuple[int, int, int]] = set()

    def owns_top(self, top: str) -> bool:
        return top == self.LIST

    def prescan(self, run, order) -> None:
        def walk(v: Any, out: set[int]) -> None:
            if isinstance(v, dict):
                v = list(v.values())
            if isinstance(v, list):
                for x in v:
                    walk(x, out)
            elif isinstance(v, (int, float)):
                out.add(v)
        for bi in order:
            it = bi.intent
            walk([it.new, it.old, it.where, it.clone],
                 self.named.setdefault(bi.mod_id, set()))

    def list_value(self, run, key: int, node: C.Node, v: Any) -> Any:
        """A slot's types as the mod gives them, with the ones it doesn't
        know kept after the type they follow in the game's list. The slot
        may be one the mod gives anew in a whole ``entries``: what the game
        has is then its slot of the same place."""
        from cdumm.engine.format3_207 import TYPES_KEY, _Refuse
        slot = node.parent
        elem = slot.parent if slot is not None else None
        lst = elem.parent if elem is not None else None
        if lst is None or lst.kind != C.LIST or len(slot.children) != 22 \
                or slot.children[0] is not node:
            return v
        no = next(i for i, e in enumerate(lst.children) if e is elem)
        at = run._setting.get(id(lst), 0)
        no -= at if no >= at else 0
        if isinstance(v, dict) and set(v) == {TYPES_KEY}:
            if str(no) not in v[TYPES_KEY]:
                raise _Refuse(f"the types of slot {no} weren't recorded")
            return v[TYPES_KEY][str(no)]
        if not isinstance(v, list):
            return v
        game = run._state(lst).vanilla
        if no >= len(game):     # a slot the game's record doesn't have
            if id(v) in run._types_now:     # (one of its slots has it too)
                run._types_now[id(v)][TYPES_KEY][str(no)] = list(v)
            return v
        held = [int(e.value) for e in run._state(
            game[no].child("m0").children[0]).vanilla]
        knows = self.named.get(run._bi.mod_id, set())
        out = list(v)
        kept = [k for k in held if k not in knows and k not in out]
        for k in kept:
            before = held[:held.index(k)]
            at = max((out.index(b) + 1 for b in before if b in out),
                     default=0)
            out.insert(at, k)
        if kept:
            run._sums.append((run._bi.mod_name, "unknown", key,
                              f"slot {no}: {', '.join(map(str, kept))}",
                              len(kept)))
        # What the mod names is told by all its changes to the table, the
        # refused ones too, and those aren't in the op log: a build again
        # from the log takes the list as it is written here. (One list may
        # go into several slots, each with types of its own kept.)
        if id(v) not in run._types_now:
            logged: dict = {TYPES_KEY: {}}
            run.log_inside(v, logged)
            run._types_now[id(v)] = logged
        run._types_now[id(v)][TYPES_KEY][str(no)] = out
        return out

    @staticmethod
    def _misplaced(slots: list[C.Node]) -> tuple[int, int] | None:
        """(number, place) of the first slot that isn't in its place."""
        return next(((no, i) for i, no in enumerate(map(_slot_no, slots))
                     if no != i), None)

    def after_op(self, run, key: int) -> None:
        from cdumm.engine.format3_207 import _Refuse
        lst = run.T.tree(key).child(self.LIST)
        if any(x is lst for x in run._whole_now):
            self.whole.add((run._bi.mod_id, run._bi.seq, key))
        bad = self._misplaced(lst.children)
        if bad is None or self._outdoes(run, key, lst):
            return
        no, at = bad
        has = run._state(lst).added_by.get(id(lst.children[no])) \
            if no < at else None
        raise _Refuse(
            f"an equipment slot's number (slot_index) is its place in the "
            f"record's list on every slot of {run.game}, and this would "
            f"leave number {no} at place {at}" + (
                f", because '{run._mod_names.get(has[0], has[0])}' has a "
                f"slot there" if has and has[0] != run._bi.mod_id else ""))

    def _outdoes(self, run, key: int, lst: C.Node) -> bool:
        """Whether the slots are in their places without the ones other
        mods added from a number on that this change's new slot has too.
        The batch has the mod with the higher priority last, so this mod
        keeps the number, and the others' changes go, with the reason.
        Without a change that sets the whole list, the game's own slots it
        changes are back. One that adds the record can't go: this change
        needs it."""
        by = {id(e): by for e in lst.children if (
            by := run._state(lst).added_by.get(id(e))) is not None}
        me = run._bi.mod_id
        mine = {_slot_no(e) for e in lst.children
                if by.get(id(e), (None,))[0] == me}
        theirs = {id(e): _slot_no(e) for e in lst.children
                  if id(e) in by and by[id(e)][0] != me}
        no = min(mine & set(theirs.values()), default=None)
        if no is None:
            return False
        gone = {by[e][:2] for e, n in theirs.items() if n >= no}
        if any((*i, key) in self.adds for i in gone):
            return False
        games = min(no, len(run._state(lst).vanilla))

        def left(e: C.Node) -> bool:
            who = by.get(id(e), (None, None))[:2]
            return who not in gone or (*who, key) in self.whole \
                and _slot_no(e) < games
        if self._misplaced(list(filter(left, lst.children))) is not None:
            return False
        run.outdone = dict.fromkeys(((*i, key) for i in gone), (
            f"'{run._bi.mod_name}' adds slot number {no} to record {key} "
            f"too and has the higher priority, so this change was left out "
            f"as a whole, with everything else it gives for the record"))
        return True

    def check_new(self, run, key: int) -> None:
        """A record a mod adds, copied or given whole."""
        self.adds.add((run._bi.mod_id, run._bi.seq, key))
        self.after_op(run, key)

    check_clone = check_new

    def after(self, run, key: int) -> str | None:
        return None


class AiDialogHook(NpcFriendlyHook):
    """aidialogstringinfo: the lines a voice says in a dialog name that
    voice again, on all 22,298 of game 2.07.03's (28,174 in the DLC's
    copy), and no dialog lists a voice twice. Judged after the batch."""

    LIST = "_aiDialogTextList"

    def owns_top(self, top: str) -> bool:
        return top == self.LIST

    def after(self, run, key: int) -> str | None:
        if not run.T.has(key):
            return None
        seen: set[int] = set()
        for voice in run.T.tree(key).child(self.LIST).children:
            want = int(voice.child("m0").value)
            if want in seen:
                return (f"no dialog of {run.game} lists a voice twice, and "
                        f"this would list voice {want} (outer_key) a second "
                        f"time. To give a voice that is there more lines, "
                        f"add them to its localized_entries")
            seen.add(want)
            for line in voice.child("m1").children:
                got = int(line.child("m0").child("m0").value)
                if got != want:
                    return (f"a dialog's line names the voice it is listed "
                            f"under on every record of {run.game}, and this "
                            f"would list a line of voice {got} (inner_key) "
                            f"under voice {want} (outer_key)")
        return None


class CharacterHook(NpcFriendlyHook):
    """characterinfo: an equipment is an item or a drop set, never both,
    and its first two rates are 0 together or not at all, on all 15,813 of
    game 2.07.03's (16,183 in the DLC's copy). Judged after the batch: a
    mod sets the two rates one by one."""

    LIST = "_equipItemInfoList"
    LEVELS = "_characterLevelDataList"

    def owns_top(self, top: str) -> bool:
        return top == self.LIST

    @staticmethod
    def _elements(field: C.Node) -> C.Node | None:
        """The list of a field, whatever is around it; None without one."""
        while field.kind != C.LIST:
            if field.kind == C.OPT and len(field.children) < 2:
                return None
            field = field.children[-1]
        return field

    def identity(self, run, key: int, lst: C.Node, elem: C.Node) -> Any:
        """A level is found in a DLC copy by its number, which its first
        value starts with. (307 levels of game 2.07.03 on 265 characters,
        the three heroes among them, have other bytes there.)"""
        if not run.T.has(key) or lst is not self._elements(
                run.T.tree(key).child(self.LEVELS)):
            return None
        no = [struct.unpack_from("<I", e.child("m0").encode())[0]
              for e in run._state(lst).vanilla]
        at = next((i for i, e in enumerate(run._state(lst).vanilla)
                   if e is elem), None)
        return None if at is None or no.count(no[at]) > 1 else no[at]

    @staticmethod
    def describe(hid: Any) -> str:
        return f"level {hid}"

    def after(self, run, key: int) -> str | None:
        if not run.T.has(key):
            return None
        lst = self._elements(run.T.tree(key).child(self.LIST))
        if lst is None:
            return None
        who = run.lazy.entry_name(key) or key
        for i, e in enumerate(lst.children):
            item, drops, p0, p1 = struct.unpack_from("<2I2q", e.value)
            if item and drops:
                return (f"equipment {i} of character {who} is drop set "
                        f"{drops}, and on every record of {run.game} it is "
                        f"an item or a drop set, never both, so item {item} "
                        f"(equip_item_info) can't be given too")
            if (p0 == 0) != (p1 == 0):
                return (f"the rates p0 and p1 of an equipment are 0 together "
                        f"or not at all on every record of {run.game}, and "
                        f"this would leave them {p0} and {p1} on equipment "
                        f"{i} of character {who}. A mod has to set both to 0")
        return None


class SkillHook(NpcFriendlyHook):
    """skill: a level of ``_buffLevelList`` is found in a DLC copy by its
    number. The DLC's copies of 28 skills of game 2.07.03 add buffs to a
    level after the base table's, so its bytes are others there. (A buff
    in the level is still found by its own.)"""

    LIST = "_buffLevelList"

    def owns_top(self, top: str) -> bool:
        return False

    def identity(self, run, key: int, lst: C.Node, elem: C.Node) -> Any:
        if not run.T.has(key) or lst is not run.T.tree(key).child(self.LIST):
            return None
        van = run._state(lst).vanilla
        at = next((i for i, e in enumerate(van) if e is elem), None)
        return None if at is None else (at + 1, len(van))

    @staticmethod
    def describe(hid: Any) -> str:
        return f"level {hid[0]} of {hid[1]}"

    def check_new(self, run, key: int) -> None:
        """Nothing to check."""

    check_clone = check_new

    def after(self, run, key: int) -> str | None:
        return None


def hook_for(stem: str):
    """A new hook for table ``stem`` (base stem), or None."""
    if stem == "storeinfo":
        return StoreHook()
    if stem == "npcfriendlyinfo":
        return NpcFriendlyHook()
    if stem == "equipslotinfo":
        return EquipSlotHook()
    if stem == "aidialogstringinfo":
        return AiDialogHook()
    if stem == "characterinfo":
        return CharacterHook()
    if stem == "skill":
        return SkillHook()
    return None
