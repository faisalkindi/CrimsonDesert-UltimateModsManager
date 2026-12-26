"""A table's own rules for the game 2.06+ Format 3 engine (``format3_207``).

npcfriendlyinfo's (``NpcFriendlyHook``) is one check: a record's key is
made of the two characters it holds.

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
written as given.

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

import logging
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
            f"rows would run {runs!r}")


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

    # -- what it owns ---------------------------------------------------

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
    def _restore_items(run, but: C.Node | None = None) -> list[int]:
        """The item of every restore row of every store, as the table is
        now (``but``: a row left out)."""
        idx = [n for n, _d in run.T.fields].index(LIST)
        sha = run.lazy.pinned.sha256
        game = _RESTORE.get(sha)
        if game is None:
            game = {r.key: tuple(_restored(run.T.vanilla_field(r, idx)))
                    for r in run.T.records if r.span is not None}
            # (a store a mod deleted before this is missing: not kept)
            if len(game) == len(run.T.frame.entries):
                _RESTORE[sha] = game
        out: list[int] = []
        for r in run.T.records:
            out += game.get(r.key, ()) if r.tree is None else \
                _restored(run.T.tree(r.key).children[idx], but)
        return out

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
        sub = js.get("sub_data")
        if isinstance(sub, dict) and not sub.get("flag"):
            # Older exports write an absent unlock as {"flag": 0, ...}
            # with leftover bytes after the flag.
            sub = None
        if sub is not None:
            raise _Refuse(f"unlock conditions (sub_data) can't be written for "
                          f"new rows on {game}; give null")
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
                from cdumm.engine.format3_207 import _Route
                if getattr(run, "dlc_route", False) \
                        and key in run.dlc_keys():
                    raise _Route(key, (
                        f"item {item} is in a DLC copy of iteminfo only, so "
                        f"the row goes into the DLC copy of store {key} "
                        f"only"))
                if getattr(run, "dlc_route", False):
                    raise _Refuse(
                        f"item {item} is in a DLC copy of iteminfo only, so "
                        f"a row naming it belongs in a DLC copy of the store "
                        f"(the game merges a DLC copy into storeinfo record "
                        f"by record when the DLC loads, its record replacing "
                        f"the base one), and no DLC copy of storeinfo holds "
                        f"store {key} (CDUMM doesn't add records to a DLC "
                        f"copy)")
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
            # mod's prices, quantity and threshold.
            self._take_numbers(run, key, row, js)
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

    def _take_numbers(self, run, key: int, row: C.Node, js: dict) -> None:
        for name in ("raw_a", "raw_b", "raw_c", "low_price_threshold_count",
                     "low_price_threshold_count_116"):
            if name in js and isinstance(js[name], int) \
                    and not isinstance(js[name], bool):
                n = row.child(_ROW_INTS[name][0])
                if int(n.value) != js[name]:
                    run.set_leaf(n, run.encode_int(key, n, js[name], None))
        if "sub_data" in js and js["sub_data"] is None \
                and len(row.child("m15").children) > 1:
            run.set_leaf(row.child("m15").children[0], 0)
        # The mark stays the row's own, as its save slot does: a plain 0
        # in a row given whole would take the game's restore row away.
        mark = _flag(js, "is_restore_item", 0)
        has = int(row.child("m11").value)
        if "is_restore_item" in js and isinstance(mark, int) \
                and bool(mark) != bool(has):
            run._sums.append((run._bi.mod_name, "mark", key,
                              f"item {_item(row)} stays {has}", 1))

    def translate_where(self, run, key: int, where: dict) -> dict:
        out = {}
        for k, v in where.items():
            out["value.raw_q" if k == "item_key" else k] = v
        return out

    def set_list(self, run, key: int, lst: C.Node, items: list, shape: str
                 ) -> None:
        """A whole stock list set: rows matched by (item, side) keep their
        bytes and take the mod's prices, quantity and threshold (and a
        null sub_data); new rows are built; rows the list leaves out go."""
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
                self._take_numbers(run, key, row, js)
                final.append(row)
                kept_js.append(js)
                matched += 1
                continue
            from cdumm.engine.format3_207 import _Refuse
            try:
                data, _notes, put = self._build(run, key, lst, js)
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

    def consumes(self, run, key: int, it) -> bool:
        return False

    def before(self, run, key: int) -> None:
        """Any record may be changed."""

    def after_set(self, run, key: int, r, new: Any) -> None:
        """Judged in ``after``."""

    @staticmethod
    def normalize(run, node: C.Node, v: Any) -> Any:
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


def hook_for(stem: str):
    """A new hook for table ``stem`` (base stem), or None."""
    if stem == "storeinfo":
        return StoreHook()
    if stem == "npcfriendlyinfo":
        return NpcFriendlyHook()
    return None
