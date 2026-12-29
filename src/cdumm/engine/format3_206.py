"""Format 3 "set a field" intents on game 2.06 tables.

Game 2.06 moved every record's name into the .pabgh and framed each
record as ``[key][u32 ordinal][payload]`` (``semantic.table_frame``).
The 2.06 layouts (``schemas/layouts/2.06.json``) read every 2.06 table
whole, but a layout that tiles proves where fields end, not what they
are. So this path writes only into tables on a list pinned to the exact
bytes they were checked on, one list per game build: 135 tables each in
``schemas/layouts/writable/2.06.json`` (game 2.06), ``2.06.1.json``
(game 2.06.1), ``2.07.json`` (game 2.07, on the 2.07 layout,
``schemas/layouts/2.07.json``), ``2.07.01.json`` (game 2.07.01, on
the same 2.07 layout) and ``2.07.02.json`` (games 2.07.02 and 2.07.03,
all 136 tables, on the same 2.07 layout and its own bytes, but for the
entries that name the 2.07.02 layout, ``schemas/layouts/2.07.02.json``:
factionnode and inventory, where 2.07.02 reads a u32 LocalStringInfo key
where 2.07 read a LocalizableString in their list elements, and
dyeingcolorpalleteinfo, which 2.07.json has no layout for). That list
also holds the five tables only the dlc_01 folder has (``dlc_only``),
which open like a base table. The bytes of a table pick the list that
pins them, and the list (or the table's own entry) names the layout that
is walked. Only values that keep every record's size are
written here.

What the list vouches for, per table: on those bytes the 2.06 layout
tiles every record under the 2.06 framing, every record's u32 is its
position, and the 2.06 executable reads the layout's non-zero-width
fields for the class, by position and in the same order, after ``_key``
and ``_staticInfoIndex``. Twelve layout field names in six classes are
cut down from the executable's (``TRUNCATED_FIELDS``): an intent may use
either spelling, and a cut-down name two fields share (CharacterInfo's
``_IgnoreScale``) is refused as ambiguous.
That is the 2.06 counterpart of ``parser.vouches_for``: a curated field
order there, a field order the executable names here, both refused
anywhere the check didn't run. A table that isn't listed, or whose
.pabgb or .pabgh differs from its pins (a later game update), is refused
whole, with the reason.

What is written:

* a top-level field whose layout spec is a fixed-width integer (u8,
  u16, u32, u64), set to a whole number that fits that width. The layout
  gives a width, not a number type, so a float, a negative number or a
  bool is refused rather than guessed at, and so is any whole number for
  a 4- or 8-byte field whose values in the table mostly read as floats
  (``_holds_floats``; an 8-byte value counts when it is a double or two
  float32s), or whose values are all 0 or all ones, which can't show
  either way (``_number_kind``; 57 of the 481 settable 4- and 8-byte
  fields of the listed tables);
* a top-level CString, set to a string of the same UTF-8 byte length.

Everything else is refused with a reason: a different-length string, a
list or nested path, a record op, a ``match`` selector, a raw ``old``
replacement, a key that isn't in the table. The .pabgb keeps its exact
size, so the .pabgh is never touched, and every change is a literal
``offset`` replace checked against its ``original`` bytes at apply time.
Before anything is returned the changes are applied to a copy of the
table, which must keep its size, change no byte outside the changes, and
still tile on every edited record.
"""
from __future__ import annotations

import hashlib
import json
import logging
import struct
import sys
import threading
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path
from typing import Any

from cdumm.archive.table_ext import strip_body_ext, strip_table_ext
from cdumm.engine.format3_handler import (
    Format3Intent,
    _snake_to_camel,
)
from cdumm.semantic import pabgb_types
from cdumm.semantic.build_layouts import builds, schema_for_bytes
from cdumm.semantic.record_header import IndexEntry, looks_key_ordinal
from cdumm.semantic.table_frame import (
    Frame206,
    ordinals_are_positions,
    parse_header_206,
    payload_start,
)

logger = logging.getLogger(__name__)

POLICY_FORMAT = "cdumm-write-policy/1"
POLICY_FILE = "2.06.json"


@dataclass(frozen=True)
class PinnedTable:
    """One table of the write policy."""

    cls: str
    key_size: int
    records: int
    pabgb_size: int
    pabgh_size: int
    pabgb_sha256: str
    pabgh_sha256: str
    layout_fields_sha256: str
    #: The shipped layout build this table is walked with, when it isn't
    #: the policy's own ``layouts`` (``WritePolicy.layouts_for``).
    layouts: str | None = None
    #: The DLC folder (``dlc_01``) of a table only that DLC has, None for a
    #: base table or a DLC copy of one.
    dlc: str | None = None


@dataclass(frozen=True)
class WritePolicy:
    """One ``schemas/layouts/writable/<build>.json``, loaded.

    ``dlc_tables`` maps a DLC folder name (``dlc_01``) to the DLC copies
    of listed tables the runtime plugin route may mirror a value write
    onto (``open_dlc_copy``), pinned like ``tables``.

    ``tables`` also holds the tables only a DLC folder has (the file's
    ``dlc_only_tables``): no base table of that name exists, and the pin's
    ``dlc`` names the folder.
    """

    game: str
    steam_build: int
    layouts: str
    tables: dict[str, PinnedTable]
    excluded: dict[str, str]
    dlc_tables: dict[str, dict[str, PinnedTable]] = dc_field(
        default_factory=dict)

    def layouts_for(self, pin: PinnedTable) -> str:
        """The layout build ``pin``'s table is walked with: its own
        ``layouts`` when the policy entry names one (game 2.07.02's
        factionnode and inventory, on ``schemas/layouts/2.07.02.json``),
        else the policy's."""
        return pin.layouts or self.layouts


def _policy_dirs() -> list[Path]:
    here = Path(__file__).resolve()
    dirs = [here.parents[2] / "schemas" / "layouts" / "writable",
            here.parents[3] / "schemas" / "layouts" / "writable"]
    if getattr(sys, "frozen", False):
        dirs.insert(0, Path(sys._MEIPASS) / "schemas" / "layouts"
                    / "writable")
    return dirs


def policy_from_dict(data: dict[str, Any]) -> WritePolicy:
    """A ``WritePolicy`` from the JSON document. Raises on a bad one."""
    if data.get("format") != POLICY_FORMAT:
        raise ValueError(f"write policy format {data.get('format')!r}, "
                         f"expected {POLICY_FORMAT!r}")
    def pinned(t: dict[str, Any], dlc: str | None = None) -> PinnedTable:
        return PinnedTable(
            cls=t["class"], key_size=int(t["key_size"]),
            records=int(t["records"]), pabgb_size=int(t["pabgb_size"]),
            pabgh_size=int(t["pabgh_size"]),
            pabgb_sha256=t["pabgb_sha256"], pabgh_sha256=t["pabgh_sha256"],
            layout_fields_sha256=t["layout_fields_sha256"],
            layouts=str(t["layouts"]) if t.get("layouts") else None,
            dlc=dlc)

    tables = {stem: pinned(t) for stem, t in data["tables"].items()}
    for dlc, pins in (data.get("dlc_only_tables") or {}).items():
        for stem, t in pins.items():
            if stem in tables:
                raise ValueError(f"{stem} is listed twice")
            tables[stem] = pinned(t, str(dlc).lower())
    dlc_tables = {
        str(dlc).lower(): {stem: pinned(t) for stem, t in pins.items()}
        for dlc, pins in (data.get("dlc_tables") or {}).items()}
    return WritePolicy(game=str(data["game"]),
                       steam_build=int(data["steam_build"]),
                       layouts=str(data["layouts"]), tables=tables,
                       excluded=dict(data.get("excluded", {})),
                       dlc_tables=dlc_tables)


_POLICY: list[WritePolicy | None] = []
_POLICIES: list[list[WritePolicy]] = []
_POLICY_LOCK = threading.Lock()


def _policy_sort_key(name: str) -> tuple[tuple[int, ...], str]:
    """Sort policy filenames newest build first (e.g. 2.06.1.json > 2.06.json)."""
    stem = name.removesuffix(".json")
    parts: list[int] = []
    for tok in stem.split("."):
        try:
            parts.append(int(tok))
        except ValueError:
            parts.append(-1)
    return tuple(parts), name


def load_policies() -> list[WritePolicy]:
    """All shipped write policies (newest build first), or ``[]`` when
    missing or none load (then every 2.06+ table is refused)."""
    if _POLICIES:
        return _POLICIES[0]
    with _POLICY_LOCK:
        if _POLICIES:
            return _POLICIES[0]
        found: dict[str, Path] = {}
        for d in _policy_dirs():
            if d.is_dir():
                for p in sorted(d.glob("*.json")):
                    found.setdefault(p.name, p)
        out: list[WritePolicy] = []
        for name in sorted(found, key=_policy_sort_key, reverse=True):
            p = found[name]
            try:
                out.append(policy_from_dict(
                    json.loads(p.read_text(encoding="utf-8-sig"))))
            except Exception:  # refusing every 2.06 table is the fallback
                logger.exception("write policy %s didn't load; skipped", p)
        _POLICIES.append(out)
        return out


def load_policy() -> WritePolicy | None:
    """The game 2.06 write policy (``2.06.json``) alone, or None when that
    file is missing or doesn't load. It never falls back to another build's
    policy. Writes go through :func:`load_policies` (every shipped policy,
    newest build first); this is kept for tests and tools that want the
    2.06 pins specifically."""
    if _POLICY:
        return _POLICY[0]
    with _POLICY_LOCK:
        if _POLICY:
            return _POLICY[0]
        got = None
        for d in _policy_dirs():
            p = d / POLICY_FILE
            if p.is_file():
                try:
                    got = policy_from_dict(
                        json.loads(p.read_text(encoding="utf-8-sig")))
                except Exception:  # refusing every 2.06 table is the fallback
                    logger.exception("write policy %s didn't load; every "
                                     "table it pins is refused", p)
                break
        _POLICY.append(got)
        return got


def listed(table: str, policy: WritePolicy | None = None) -> bool:
    """True when any shipped 2.06+ write policy (or ``policy``) lists ``table``.

    That includes tables whose Format 3 intents go to a dedicated writer
    on older games (iteminfo, skill, storeinfo and the others
    ``format3_apply`` routes to one). Those writers refuse 2.06
    (``record_header.writer_refusal``), so on 2.06 bytes this path is
    the only one that writes them, through the Format 3 engine
    (``format3_207``) and its record codec.
    """
    stem = table.lower()
    if policy is not None:
        return stem in policy.tables
    return any(stem in p.tables for p in load_policies())


def dlc_only(table: str) -> str | None:
    """The DLC folder (``"dlc_01"``) of ``table`` (a stem or
    ``<stem>.pabgb``) when only that DLC has it, by the newest write policy
    that lists it, else None."""
    stem = strip_table_ext(table)
    for p in load_policies():
        pin = p.tables.get(stem)
        if pin is not None:
            return pin.dlc
    return None


def dlc_only_target(target: str) -> str | None:
    """``<stem>.pabgb`` when ``target`` names a table only a DLC has, by
    its plain name (``factionmanagement.pabgb``) or by the DLC's own file
    (``.../factionmanagement.dlc_01.staticinfobody``), else None."""
    stem = strip_table_ext(target)
    base, _dot, dlc = stem.partition(".")
    have = dlc_only(base)
    return f"{base}.pabgb" if have and dlc in ("", have) else None


def table_stem(path: str) -> str:
    """:func:`strip_table_ext`, with the plain name of a table only a DLC
    has (:func:`dlc_only_target`) for the DLC's own file name."""
    return strip_table_ext(dlc_only_target(path) or path)


def dlc_copy_target(target: str) -> str | None:
    """``<stem>.pabgb`` when ``target`` names a DLC's own copy of a table
    the game also has (``itemgroupinfo.dlc_01.pabgb``), else None."""
    base, _dot, dlc = strip_table_ext(target).partition(".")
    if not dlc.startswith("dlc_") or not listed(base) or dlc_only(base):
        return None
    return f"{base}.pabgb"


def dlc_copy_refusal(target: str) -> str | None:
    """Why the changes a mod gives for a DLC's own copy of a table alone
    aren't made, or None when ``target`` is no such copy."""
    base = dlc_copy_target(target)
    if base is None:
        return None
    return (f"the mod gives this change only for the DLC's own copy of "
            f"{base}. CDUMM makes every change in both copies by itself, "
            f"so the change has to be given for the table itself")


def is_206_header(header: bytes) -> bool:
    """True when ``header`` reads as a 2.06 header at all: the same test
    every 2.04-era writer refuses on (``record_header.writer_refusal``)."""
    return looks_key_ordinal(header)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_CLASS_SPECS: dict[str, dict[str, Any] | None] = {}


def _layout_fields_sha(build: str, cls: str) -> str | None:
    """sha256 of the shipped ``build`` layout's spec for ``cls``, the way
    the policy pinned it, or None when there is none."""
    with _POLICY_LOCK:
        cached = _CLASS_SPECS.get(build)
        have = build in _CLASS_SPECS
    if not have:
        loaded: dict[str, Any] | None = None
        for b in builds():
            if b.build == build and b.source is not None:
                try:
                    loaded = json.loads(b.source.read_text(
                        encoding="utf-8-sig"))["classes"]
                except Exception:  # None refuses the table
                    logger.exception("couldn't read %s", b.source)
                break
        with _POLICY_LOCK:
            cached = _CLASS_SPECS.setdefault(build, loaded)
    spec = (cached or {}).get(cls)
    if spec is None:
        return None
    return _sha(json.dumps(spec, separators=(",", ":")).encode())


@dataclass(frozen=True)
class _Table206:
    stem: str
    body: bytes
    sha256: str
    frame: Frame206
    schema: Any
    by_key: dict[int, IndexEntry]
    by_name: dict[str, list[int]]
    cls: str = ""


#: How this module's reasons name the game. ``format3_207`` puts the
#: detected version (``game_label``) in its place, so a reason names the
#: game only with these exact words.
THIS_GAME = "this game version"


def _refuse(stem: str, why: str) -> str:
    return f"{stem}.pabgb: {why}, so nothing was written"


def open_table(table: str, body: bytes, header: bytes,
               policy: WritePolicy | None = None
               ) -> tuple[_Table206 | None, str | None]:
    """``(table, None)`` when ``body``/``header`` may take value writes on
    2.06+, else ``(None, reason)``."""
    stem = table.lower()
    policies = [policy] if policy is not None else load_policies()
    if not policies:
        return None, _refuse(stem, f"CDUMM's list of the tables it can "
                                   f"write on {THIS_GAME} is missing")
    candidates = [(p, p.tables[stem]) for p in policies if stem in p.tables]
    if not candidates:
        why = next((p.excluded[stem] for p in policies if stem in p.excluded),
                   None)
        return None, _refuse(
            stem, f"values can't be written into this table on {THIS_GAME} "
                  f"yet (it isn't on CDUMM's list of tables whose layout is "
                  f"proven" + (f": {why}" if why else "") + ")")
    body_len, header_len = len(body), len(header)
    body_sha, header_sha = _sha(body), _sha(header)
    matched = next(
        ((p, pin) for p, pin in candidates
         if (body_len, header_len) == (pin.pabgb_size, pin.pabgh_size)
         and (body_sha, header_sha) == (pin.pabgb_sha256, pin.pabgh_sha256)),
        None,
    )
    if matched is None:
        if len(candidates) == 1:
            p0 = candidates[0][0]
            checked = (f"the game {p0.game} bytes (Steam build "
                       f"{p0.steam_build})")
        else:
            builds_str = ", ".join(
                f"game {p.game} (Steam build {p.steam_build})"
                for p, _ in candidates
            )
            checked = f"any of the checked game builds ({builds_str})"
        return None, _refuse(
            stem, f"these bytes aren't {checked} the table was checked on; "
                  f"the game has probably been updated, and the table has "
                  f"to be checked again before CDUMM writes into it")
    policy, pin = matched
    layouts = policy.layouts_for(pin)
    if _layout_fields_sha(layouts, pin.cls) != pin.layout_fields_sha256:
        return None, _refuse(
            stem, f"the shipped {layouts} layout for {pin.cls} isn't "
                  f"the one the table was checked with")
    frame = parse_header_206(header, body, pin.key_size)
    if frame is None or not ordinals_are_positions(body, frame):
        return None, _refuse(stem, f"its .pabgh and .pabgb don't frame as a "
                                   f"table of {THIS_GAME}")
    # The policy's own layout only: a newer build that pins or tiles the
    # same bytes (2.07 and 2.06.1 share most tables) isn't the one the
    # policy was checked with.
    schema = schema_for_bytes(stem, body, header, layouts)
    if schema is None or getattr(schema, "build", None) != layouts:
        return None, _refuse(
            stem, f"the {layouts} layout doesn't tile every record")
    by_name: dict[str, list[int]] = {}
    for e in frame.entries:
        if e.name:
            try:
                by_name.setdefault(e.name.decode("utf-8"), []).append(e.key)
            except UnicodeDecodeError:
                pass
    return _Table206(stem, body, pin.pabgb_sha256, frame, schema,
                     frame.by_key(),
                     by_name, pin.cls), None


def policy_for(table: str, body: bytes, header: bytes
               ) -> WritePolicy | None:
    """The newest shipped write policy whose pins for ``table`` are
    exactly ``body``/``header``, or None."""
    stem = table.lower()
    sha = (_sha(body), _sha(header))
    for p in load_policies():
        pin = p.tables.get(stem)
        if pin is not None and (pin.pabgb_sha256, pin.pabgh_sha256) == sha \
                and (len(body), len(header)) == (pin.pabgb_size,
                                                 pin.pabgh_size):
            return p
    return None


def game_label(game_dir: Path | str | None = None,
               policy: WritePolicy | None = None) -> str:
    """The game version to name in messages, e.g. ``"game 2.07.03"``.

    In order: the runtime plugin's pinned build the install is
    (``runtime_apply.plugin_build_name``); else the install's
    ``meta/0.paver`` version; else the write policy whose pins the table
    bytes matched (``"game 2.07.02 (or a later build with the same table
    bytes)"``); else ``THIS_GAME`` (``"this game version"``)."""
    if game_dir:
        try:
            from cdumm.engine.runtime_apply import (
                paver_version,
                plugin_build_name,
                read_game_build_id,
            )
            b = read_game_build_id(Path(game_dir))
            name = plugin_build_name(b)
            if name:
                return f"game {name.removesuffix('-macos')}"
            v = paver_version(b.paver_hex)
            if v is not None:
                ma, mi, pa = v
                return f"game {ma}.{mi:02d}" + (f".{pa:02d}" if pa else "")
        except Exception:
            logger.debug("game version not read from %s", game_dir,
                         exc_info=True)
    if policy is not None:
        return (f"game {policy.game} (or a later build with the same table "
                f"bytes)")
    return THIS_GAME


#: Whether a layout tiles a pinned DLC copy: (layout build, class, the
#: copy's two sha256) -> the answer, which can't change.
_DLC_TILES: dict[tuple[str, str, str, str], bool] = {}


def open_dlc_copy(table: str, dlc: str, body: bytes, header: bytes,
                  base_body: bytes, base_header: bytes,
                  *, tile: bool = True,
                  ) -> tuple[_Table206 | None, str | None]:
    """``(table, None)`` when the DLC copy ``body``/``header`` of ``table``
    in folder ``dlc`` (``dlc_01``) may take a mirrored value write, else
    ``(None, reason)``.

    The copy must be pinned in the ``dlc_tables`` of a write policy
    whose ``tables`` pin also matches the base ``base_body`` /
    ``base_header`` (so a mirror never mixes game builds), with the same
    class and ``layout_fields_sha256`` as the base pin, and the policy's
    layout must tile every record of the copy under the 2.06 framing
    with the base pin's key width. A base table can be byte-identical in
    two builds while its DLC copy differs (conditioninfo and
    gameeventhandler between 2.06 and 2.06.1, and again between 2.07 and
    2.07.01; 11 copies, characterinfo and npcinfo among them, between
    2.07.01 and 2.07.02), so every policy whose
    base pin matches is tried, newest first, and the first whose DLC pin
    matches the DLC bytes is used. A DLC copy's u32 after the key is not
    the record's position (68 of the 71 measured copies), so that rule
    of ``open_table`` doesn't apply here.

    ``tile=False`` leaves the walk over every record out (seconds on a
    large table): for showing pinned bytes, never for writing them. The
    walk's answer for pinned bytes is kept.
    """
    stem, dlc = table.lower(), dlc.lower()
    where = f"{stem}.{dlc}"
    base_sha = (_sha(base_body), _sha(base_header))
    policies = [
        p for p in load_policies()
        if stem in p.tables
        and (p.tables[stem].pabgb_sha256,
             p.tables[stem].pabgh_sha256) == base_sha]
    if not policies:
        return None, (f"{where}: the base table isn't one CDUMM's write "
                      f"policies pin, so its DLC copy isn't checked")
    pinned = [(p, p.dlc_tables.get(dlc, {}).get(stem)) for p in policies]
    pinned = [(p, pin) for p, pin in pinned if pin is not None]
    if not pinned:
        games = " or ".join(f"game {p.game}" for p in policies)
        return None, (f"{where}: this DLC copy isn't on CDUMM's list of "
                      f"DLC tables checked for {games}")
    dlc_sha = (_sha(body), _sha(header))
    matched = next(
        ((p, pin) for p, pin in pinned
         if (len(body), len(header)) == (pin.pabgb_size, pin.pabgh_size)
         and dlc_sha == (pin.pabgb_sha256, pin.pabgh_sha256)),
        None)
    if matched is None:
        builds = " or ".join(f"game {p.game} (Steam build {p.steam_build})"
                             for p, _pin in pinned)
        return None, (f"{where}: these DLC bytes aren't the {builds} "
                      f"bytes the copy was checked on")
    policy, pin = matched
    base_pin = policy.tables[stem]
    layouts = policy.layouts_for(base_pin)
    if (pin.cls, pin.key_size, pin.layout_fields_sha256,
            policy.layouts_for(pin)) != (
            base_pin.cls, base_pin.key_size, base_pin.layout_fields_sha256,
            layouts) \
            or _layout_fields_sha(layouts, pin.cls) \
            != pin.layout_fields_sha256:
        return None, (f"{where}: the DLC pin doesn't match the base "
                      f"table's class or the shipped {layouts} "
                      f"layout")
    frame = parse_header_206(header, body, pin.key_size)
    if frame is None or len(frame.entries) != pin.records:
        return None, (f"{where}: its .pabgh and .pabgb don't frame as a "
                      f"table of {THIS_GAME}")
    schema = schema_for_bytes(stem, body, header, layouts)
    if schema is None or getattr(schema, "build", None) != layouts:
        return None, (f"{where}: the {layouts} layout doesn't "
                      f"tile every record")
    t = _Table206(where, body, pin.pabgb_sha256, frame, schema,
                  frame.by_key(), {}, pin.cls)
    if tile:
        ck = (layouts, pin.cls, *dlc_sha)
        if ck not in _DLC_TILES:
            _DLC_TILES[ck] = all(_tiles(t, body, e) for e in frame.entries)
        if not _DLC_TILES[ck]:
            return None, (f"{where}: the {layouts} layout doesn't "
                          f"tile every record")
    return t, None


def locate_field(t: _Table206, key: int, field_name: str
                 ) -> tuple[int, int] | None:
    """``(offset, length)`` of the layout field named exactly
    ``field_name`` in record ``key`` of ``t``, or None."""
    e = t.by_key.get(key)
    names = [f.name for f in t.schema.fields]
    if e is None or field_name not in names:
        return None
    return _locate(t, t.body, e, names.index(field_name))


def record_tiles(t: _Table206, body: bytes, key: int) -> bool:
    """True when record ``key`` of ``t`` still tiles in ``body``."""
    e = t.by_key.get(key)
    return e is not None and _tiles(t, body, e)


#: Layout field names that are cut-down executable names. The tool the 2.06
#: layout was built with (``tools/extract_field_order_win.py``) took a field
#: name only from its last ``_`` part, so ``_isRandomCharacter_IgnoreScale``
#: went into the layout as ``_IgnoreScale``. The layout keeps those names
#: (renaming them would change ``layout_fields_sha256`` in both write
#: policies); this table maps each full executable name to the layout field
#: at the same position, the schema's ``#2`` spelling for a repeated name.
#: Measured with the fixed extractor on the 2.06 and 2.06.1 executables
#: (identical on both): 129 of 135 classes read exactly the layout's names
#: in its order, and these 6 differ only by the cut, position for position.
TRUNCATED_FIELDS: dict[str, dict[str, str]] = {
    "CharacterInfo": {
        "_isUseScheduleInfo_Dev": "_Dev",
        "_isRandomCharacter_IgnoreScale": "_IgnoreScale",
        "_isRandomAppearance_IgnoreScale": "_IgnoreScale#2",
        "_characterInfoOverridableFlags_Origin": "_Origin",
        "_characterInfoOverridableFlags_Mercenary": "_Mercenary",
    },
    "FactionNodeInfo": {"_wayPointDataList_deprecated": "_deprecated"},
    "FieldInfo": {"_alwaysCallVehicle_dev": "_dev"},
    "GimmickInfo": {
        "_gimmickInfo_NavigationType": "_NavigationType",
        "_collectFilter_Dev": "_Dev",
    },
    "RoyalSupplyInfo": {
        "_royalSupplyRandomMap_Quest": "_Quest",
        "_royalSupplyRandomMap_Mission": "_Mission",
    },
    "SpawningPoolAutoSpawnInfo": {"_collectFilter_Dev": "_Dev"},
}


def _truncated_twins(cls: str, field: str) -> list[str]:
    """The full executable names a cut-down layout name stands for in
    ``cls`` when it stands for more than one (CharacterInfo's
    ``_IgnoreScale``), else ``[]``."""
    full = TRUNCATED_FIELDS.get(cls, {})
    for c in (field, f"_{field}"):
        hits = [exe for exe, lay in full.items()
                if lay.split("#", 1)[0] == c]
        if len(hits) > 1:
            return hits
    return []


def _field_index(schema, field: str, cls: str = "") -> int | None:
    """Index of ``field`` in the layout, by the spellings the generic
    path accepts: exact, ``_`` + field, snake to camel, and both. A full
    executable name the layout keeps cut down (``TRUNCATED_FIELDS``)
    resolves to the field it was cut to."""
    names = [f.name for f in schema.fields]
    full = TRUNCATED_FIELDS.get(cls, {})
    for c in (field, f"_{field}"):
        if c in full and full[c] in names:
            return names.index(full[c])
    cands = [field, f"_{field}"]
    if "_" in field:
        camel = _snake_to_camel(field)
        if camel != field:
            cands += [camel, f"_{camel}"]
    for c in cands:
        if c in names:
            return names.index(c)
    return None


def _record_for(t: _Table206, intent: Format3Intent
                ) -> tuple[IndexEntry | None, str | None]:
    """The record ``intent`` names: its key, or else its entry name when
    the header holds that name exactly once.

    Key 0 is also what every intent without a key arrives as (the parser's
    and ``format3_apply``'s sentinel), and two listed 2.06 tables have a
    real record 0 (relationinfo, partprefabdyetexturepalleteinfo). So key
    0 with an entry name is looked up by the name alone, and key 0 without
    one is refused instead of guessed at: record 0 is written only when
    its own name is given.
    """
    entry = intent.entry or ""
    key = intent.key if isinstance(intent.key, int) else None
    if key == 0:
        if not entry:
            e0 = t.by_key.get(0)
            hint = ""
            if e0 is not None and e0.name:
                hint = (f"; to write record 0, name it by its entry "
                        f"{e0.name.decode('utf-8', 'replace')!r}")
            return None, (f"key 0 is also what an intent without a key "
                          f"reads as, so on {THIS_GAME} a record is only "
                          f"written at key 0 when its entry name is given"
                          + hint)
        key = None
    e = t.by_key.get(key) if key is not None else None
    if e is not None:
        if entry and e.name and e.name.decode("utf-8", "replace") != entry:
            return None, (f"key {intent.key} is named "
                          f"{e.name.decode('utf-8', 'replace')!r} in the "
                          f".pabgh, not {entry!r}")
        return e, None
    keys = t.by_name.get(entry, []) if entry else []
    if len(keys) == 1:
        return t.by_key[keys[0]], None
    if len(keys) > 1:
        return None, f"{len(keys)} records are named {entry!r}"
    if entry:
        if key is None:
            return None, (f"no record is named {entry!r} and the intent "
                          f"gives no key (many records have no name, and "
                          f"those can only be addressed by key)")
        return None, (f"no record has key {key} or the name "
                      f"{entry!r} (many records have no name, and those "
                      f"can only be addressed by key)")
    return None, f"no record has key {intent.key}"


def _locate(t: _Table206, body: bytes, e: IndexEntry, idx: int
            ) -> tuple[int, int] | None:
    """``(offset, length)`` of field ``idx`` of record ``e`` in ``body``,
    walking the layout from the record's first payload byte."""
    p = payload_start(t.frame, e)
    end = e.offset + e.size
    consume = pabgb_types.consume_bytes
    for i, f in enumerate(t.schema.fields):
        try:
            n = consume(f.type_descriptor, body, p, end)
        except RecursionError:
            return None
        if n is None:
            return None
        if i == idx:
            return p, n
        p += n
    return None


def _tiles(t: _Table206, body: bytes, e: IndexEntry) -> bool:
    p = payload_start(t.frame, e)
    end = e.offset + e.size
    consume = pabgb_types.consume_bytes
    try:
        for f in t.schema.fields:
            n = consume(f.type_descriptor, body, p, end)
            if n is None:
                return False
            p += n
    except RecursionError:
        return False
    return p == end


def _looks_float(raw: bytes) -> bool:
    """True when ``raw`` (4 or 8 bytes) reads as an ordinary IEEE float and
    not as a small whole number: the value is at least 2**24 (2**53), its
    exponent is neither all zeros nor all ones, and its magnitude is
    between 1e-6 and 1e9. The largest finite float and its negative (the
    "no limit" sentinel) count too. 0 and all ones (-1) never look like
    floats.

    About 20% of random 32-bit hashes pass this, which is why
    ``_holds_floats`` asks for half of a field's values.
    """
    i = int.from_bytes(raw, "little")
    if len(raw) == 4:
        small, ebits, mbits, fmt = 1 << 24, 8, 23, "<f"
    elif len(raw) == 8:
        small, ebits, mbits, fmt = 1 << 53, 11, 52, "<d"
    else:
        return False
    top = ((1 << (ebits - 1 + mbits + 1)) - 1) ^ (1 << mbits)
    if i & ~(1 << (8 * len(raw) - 1)) == top:
        return True
    exp = (i >> mbits) & ((1 << ebits) - 1)
    if i < small or exp in (0, (1 << ebits) - 1):
        return False
    return 1e-6 <= abs(struct.unpack(fmt, raw)[0]) <= 1e9


_Z4, _F4 = b"\x00" * 4, b"\xff" * 4


def _value_looks_float(raw: bytes) -> bool:
    """``_looks_float``, and for 8 bytes also two float32s (a vec2: every
    half that isn't 0 or all ones passes ``_looks_float``).

    On 2.06 an 8-byte field can be a position or an area held as two
    float32s, which never reads as a double: fieldinfo's
    ``_boundaryPositionMin`` is ``000082c2000082c2``, (-65.0f, -65.0f).
    """
    if _looks_float(raw):
        return True
    if len(raw) != 8:
        return False
    halves = [h for h in (raw[:4], raw[4:]) if h != _Z4 and h != _F4]
    return bool(halves) and all(_looks_float(h) for h in halves)


def _kind(seen: int, look: int) -> str:
    if not seen:
        return "blind"
    return "float" if 2 * look >= seen else "int"


# (stem, sha256, field index) -> "float", "int" or "blind" (no value
# other than 0 or all ones, so the bytes can't tell).
_FLOATS_CACHE: dict[tuple[str, str, int], str] = {}
_FLOATS_TABLES_SCANNED: set[tuple[str, str]] = set()


def _scan_table_floats(t: _Table206) -> None:
    """Populate ``_FLOATS_CACHE`` for every 4- and 8-byte scalar field
    of ``t`` in a single pass over ``t.frame.entries``.

    A field counts in a record when every field before it walks, as with
    ``_locate``, so this gives the per-field walk's answer for each field
    (442 of 442 fields compared on the listed 2.06 tables). One pass
    costs about one walk to the last such field: on the 2.06 tables,
    5.6 s for every field of 88 tables, where walking each field on its
    own took 21.5 s.
    """
    tkey = (t.stem, t.sha256)
    with _POLICY_LOCK:
        if tkey in _FLOATS_TABLES_SCANNED:
            return
    fields = t.schema.fields
    target_indices = [
        i for i, f in enumerate(fields)
        if f.type_descriptor in ("u32", "u64")
    ]
    computed: dict[tuple[str, str, int], str] = {}
    if target_indices:
        max_idx = target_indices[-1]
        target_set = set(target_indices)
        seen = {i: 0 for i in target_indices}
        look = {i: 0 for i in target_indices}
        descs = [f.type_descriptor for f in fields[:max_idx + 1]]
        consume = pabgb_types.consume_bytes
        body = t.body
        frame = t.frame
        z4, f4 = _Z4, _F4
        z8, f8 = b"\x00" * 8, b"\xff" * 8
        for e in frame.entries:
            p = payload_start(frame, e)
            end = e.offset + e.size
            for i, d in enumerate(descs):
                try:
                    n = consume(d, body, p, end)
                except RecursionError:
                    break
                if n is None:
                    break
                if i in target_set:
                    raw = body[p:p + n]
                    if ((n == 4 and raw != z4 and raw != f4)
                            or (n == 8 and raw != z8 and raw != f8)):
                        seen[i] += 1
                        if _value_looks_float(raw):
                            look[i] += 1
                p += n
        for i in target_indices:
            computed[(t.stem, t.sha256, i)] = _kind(seen[i], look[i])
    with _POLICY_LOCK:
        _FLOATS_CACHE.update(computed)
        _FLOATS_TABLES_SCANNED.add(tkey)


def _number_kind(t: _Table206, idx: int) -> str:
    """What field ``idx``'s values across the table (0 and all ones left
    out) say about its number type: ``"float"`` when at least half of
    them look like floats (``_value_looks_float``), ``"blind"`` when it
    has no other value at all, else ``"int"``.

    The 2.06 layout gives a field's width and not its number type. A
    whole number written into a float field is valid bytes with the
    wrong meaning, so ``"float"`` fields are refused. A ``"blind"`` field
    is refused too: 0 and -1 read the same as integers and floats, and
    tables have blind fields beside float siblings (gameglobaleffectinfo's
    ``_shotYaw`` is 0 on 116 of 116 records, ``_shotPitch`` and
    ``_shotSpeed`` are doubles).
    """
    ck = (t.stem, t.sha256, idx)
    with _POLICY_LOCK:
        got = _FLOATS_CACHE.get(ck)
    if got is not None:
        return got
    _scan_table_floats(t)
    with _POLICY_LOCK:
        got = _FLOATS_CACHE.get(ck)
    if got is not None:
        return got
    # Fallback for any non-u32/u64 4- or 8-byte descriptor.
    look = seen = 0
    for e in t.frame.entries:
        loc = _locate(t, t.body, e, idx)
        if loc is None:
            continue
        raw = t.body[loc[0]:loc[0] + loc[1]]
        if raw in (bytes(len(raw)), b"\xff" * len(raw)):
            continue
        seen += 1
        look += _value_looks_float(raw)
    got = _kind(seen, look)
    with _POLICY_LOCK:
        _FLOATS_CACHE[ck] = got
    return got


def _holds_floats(t: _Table206, idx: int) -> bool:
    """True when ``_number_kind`` says ``"float"``: regioninfo's
    ``_overriedMaxHeight`` is -1.0f on record 1, fieldinfo's
    ``_boundaryPositionMin`` two float32s."""
    return _number_kind(t, idx) == "float"


def _encode(desc: str, old: bytes, new: Any) -> tuple[bytes | None, str]:
    """``(bytes, "")`` for ``new`` in the field's encoding at the old
    field's width, or ``(None, why)``."""
    width = pabgb_types.primitive_width(desc)
    if width is not None and desc in ("u8", "u16", "u32", "u64"):
        top = 2 ** (8 * width) - 1
        size = f"{width} byte{'s' if width > 1 else ''}"
        if isinstance(new, bool) or not isinstance(new, int):
            return None, (
                f"the value {new!r} isn't a whole number. The layout gives "
                f"this field's width ({size}), not its number type, so only "
                f"whole numbers from 0 to {top} are written")
        if not 0 <= new <= top:
            return None, (f"{new} doesn't fit in the field's {size} "
                          f"(0 to {top})")
        return new.to_bytes(width, "little"), ""
    if desc == "CString":
        if not isinstance(new, str):
            return None, f"the value {new!r} isn't a string"
        raw = new.encode("utf-8")
        old_len = len(old) - 4
        if len(raw) != old_len:
            return None, (
                f"the new string is {len(raw)} bytes and the old one "
                f"{old_len}; on {THIS_GAME} a write has to keep the "
                f"record's size")
        return len(raw).to_bytes(4, "little") + raw, ""
    return None, (f"the field is a {desc!r}, and on {THIS_GAME} only "
                  f"fixed-width integers and same-length strings are "
                  f"written")


def intents_to_changes_206(
    target: str, body: bytes, header: bytes,
    intents: list[Format3Intent],
    *, policy: WritePolicy | None = None,
) -> tuple[list[dict], list[tuple[Format3Intent, str]]]:
    """Byte changes for ``intents`` on a 2.06 table, and the refusals.

    Returns ``(changes, refused)``. Each change is ``{"offset",
    "original", "patched", "record_key", "record_rel_offset", "label"}``
    with ``len(patched) == len(original)``: a literal replace at a body
    offset. ``refused`` pairs each intent that wasn't turned into a change
    with the reason. When the table can't be written at all, every intent
    is refused with the same reason.
    """
    stem = strip_body_ext(target.rsplit("/", 1)[-1]).lower()
    t, why = open_table(stem, body, header, policy)
    if t is None:
        return [], [(i, why) for i in intents]

    refused: list[tuple[Format3Intent, str]] = []
    chosen: dict[int, tuple[Format3Intent, dict]] = {}
    for intent in intents:
        label = f"{intent.entry or intent.key}.{intent.field}"
        if intent.op != "set":
            refused.append((intent, (
                f"{label}: op {intent.op!r} isn't supported on {THIS_GAME}; "
                f"only 'set' is, because records can't be added, removed "
                f"or resized there yet")))
            continue
        if intent.match is not None or intent.clone is not None:
            refused.append((intent, (
                f"{label}: a 'match' selector or clone isn't supported on "
                f"{THIS_GAME} yet; name each record by key")))
            continue
        if intent.old is not None:
            refused.append((intent, (
                f"{label}: raw 'old'/'new' byte replacements aren't "
                f"supported on {THIS_GAME}")))
            continue
        field = intent.field if isinstance(intent.field, str) else ""
        if not field or any(c in field for c in ".[]"):
            refused.append((intent, (
                f"{label}: only a top-level field can be set on "
                f"{THIS_GAME}, not a nested path or a list element")))
            continue
        twins = _truncated_twins(t.cls, field)
        if twins:
            refused.append((intent, (
                f"{label}: {field!r} is ambiguous on {stem}. The layout "
                f"keeps this name cut down from the executable's, and "
                f"{len(twins)} fields share it; name the one you mean: "
                f"{', '.join(repr(n) for n in twins)}")))
            continue
        idx = _field_index(t.schema, field, t.cls)
        idx2 = (_field_index(t.schema, f"{field}#2", t.cls) if idx is None
                else None)
        if idx2 is not None:
            # The layout reads a payload field called _name, which the
            # schema spells _name#2 because _key and _name are the record
            # header's (build_layouts._unique). A plain _name could mean
            # either, so it is refused, and the message says which
            # spelling reaches the payload field.
            spelled = t.schema.fields[idx2].name
            refused.append((intent, (
                f"{label}: {field!r} is ambiguous on {stem}. The record's "
                f"own name is in the .pabgh, which this path doesn't "
                f"write; the payload field the game also calls "
                f"{spelled.split('#')[0]!r} is addressed as {spelled!r}")))
            continue
        if idx is None:
            refused.append((intent, (
                f"{label}: {stem} has no field {field!r} in its "
                f"{getattr(t.schema, 'build', '')} layout")))
            continue
        rec, rwhy = _record_for(t, intent)
        if rec is None:
            refused.append((intent, f"{label}: {rwhy}"))
            continue
        loc = _locate(t, body, rec, idx)
        if loc is None:
            refused.append((intent, (
                f"{label}: the layout doesn't walk to the field in record "
                f"{rec.key}")))
            continue
        off, n = loc
        old = bytes(body[off:off + n])
        desc = t.schema.fields[idx].type_descriptor
        new_bytes, ewhy = _encode(desc, old, intent.new)
        if new_bytes is None:
            refused.append((intent, f"{label}: {ewhy}"))
            continue
        if (desc in ("u32", "u64")
                and _number_kind(t, idx) == "blind"):
            refused.append((intent, (
                f"{label}: every record of the game's table holds 0 or "
                f"all ones (-1) in this field, which read the same as "
                f"whole numbers and as floating-point numbers, and the "
                f"layout gives only its width, so the field's number type "
                f"is unknown and a whole number written there could be the "
                f"wrong encoding")))
            continue
        if desc in ("u32", "u64") and n in (4, 8) and _holds_floats(t, idx):
            refused.append((intent, (
                f"{label}: at least half of this field's values in the "
                f"game's table read as floating-point numbers"
                f"{' (a double or two 32-bit floats)' if n == 8 else ''}"
                f", and the "
                f"layout gives only its width, so a whole number written "
                f"there could be the wrong encoding")))
            continue
        if len(new_bytes) != len(old):
            refused.append((intent, (
                f"{label}: encoded length ({len(new_bytes)}) differs from "
                f"field length ({len(old)}); refusing size-changing write")))
            continue
        if off in chosen:
            refused.append((chosen[off][0], (
                f"{label}: a later intent sets the same field of record "
                f"{rec.key}, and the later one is kept")))
        chosen[off] = (intent, {
            "offset": off,
            "original": old.hex(),
            "patched": new_bytes.hex(),
            "record_key": rec.key,
            "record_rel_offset": off - rec.offset,
            "label": f"{intent.entry or rec.key}.{t.schema.fields[idx].name}",
        })

    changes = [c for _i, c in sorted(chosen.values(),
                                     key=lambda ic: ic[1]["offset"])]
    if not changes:
        return [], refused
    bad = _self_check(t, body, changes)
    if bad:
        logger.warning("%s", bad)
        return [], refused + [(i, bad) for i, _c in chosen.values()]
    return changes, refused


def _self_check(t: _Table206, body: bytes, changes: list[dict],
                checked: bytes | None = None) -> str | None:
    """None when the changes, applied to a copy of ``body``, keep its size,
    change nothing outside themselves, and leave every edited record
    tiling with the layout; else why not. ``checked`` is a body whose
    changed records are already known to tile: when the changes make
    exactly it, they aren't walked again."""
    work = bytearray(body)
    spans = []
    for c in changes:
        off = c["offset"]
        old, new = bytes.fromhex(c["original"]), bytes.fromhex(c["patched"])
        if len(old) != len(new) or bytes(work[off:off + len(old)]) != old:
            return _refuse(t.stem, "a change didn't match the bytes it "
                                   "replaces (self-check)")
        work[off:off + len(new)] = new
        spans.append((off, off + len(new)))
    out = bytes(work)
    if len(out) != len(body):
        return _refuse(t.stem, "the table changed size (self-check)")
    # Changes are sorted by offset and don't overlap (one per offset, and
    # each lies inside its own field), so the bytes between them must be
    # the original ones.
    prev = 0
    for a, b in sorted(spans):
        if a < prev or out[prev:a] != body[prev:a]:
            return _refuse(t.stem, "a byte outside the changes moved "
                                   "(self-check)")
        prev = b
    if out[prev:] != body[prev:]:
        return _refuse(t.stem, "a byte outside the changes moved "
                               "(self-check)")
    if checked is not None and out == checked:
        return None
    for k in {c["record_key"] for c in changes}:
        if not _tiles(t, out, t.by_key[k]):
            return _refuse(t.stem, f"record {k} no longer tiles with the "
                                   f"layout after the change (self-check)")
    return None
