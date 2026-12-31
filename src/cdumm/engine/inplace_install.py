"""Experimental in-place install for games with a signed archive index.

Game 2.04 and newer sign ``meta/0.papgt`` with a 64-byte trailer nobody
can recompute, so CDUMM's overlay route (a new ``00NN`` folder listed in
a rewritten PAPGT) can't be used there (#458). This module is the
opt-in alternative: it writes each modded entry over its own bytes
inside the ``.paz`` it already lives in, at exactly the compressed and
decompressed sizes the PAMT records. Every ``0.pamt``, ``meta/0.papgt``
and ``meta/0.paver`` stays byte-identical; the one value that goes stale
is the PAMT's whole-file hash of each touched ``.paz``. Whether the game
accepts that is not known: it is what testers have to find out.

Everything fails safe:

* A mod with an entry that can't be put back at its exact size is left
  out whole, by name, and the Apply runs again without it. Nothing is
  written before every entry of the mods that stay fits. A reason that
  doesn't come from the mods refuses the Apply (:class:`InplaceRefused`).
* The original bytes of every range, and the sha256 of the original and
  the new bytes, are saved in ``CDMods/inplace`` and fsync'd before any
  game byte is written. The journal is replaced atomically.
* Before any write, the index files and the touched ``.paz`` files are
  checked against the journal (or, on a clean install, against CDUMM's
  snapshot). A Steam update or Verify since the journal was written
  makes it stale: nothing is ever written from a stale journal, and the
  user is sent to Steam Verify instead.
* A crash mid-Apply or mid-Revert leaves a ``pending``/``reverting``
  journal; :func:`recover` restores every range to its original bytes.

Nothing here writes into the game folder except the bytes of an
existing entry's range, and nothing writes into ``CDMods/vanilla``.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import re
import sqlite3
import struct
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from cdumm.engine.apply_progress import tick

logger = logging.getLogger(__name__)

SETTING_KEY = "inplace_signed_installs"
JOURNAL_SCHEMA = 1
INPLACE_DIRNAME = "inplace"
JOURNAL_NAME = "journal.json"

# Journal states. No journal file at all means "clean".
PENDING = "pending"       # an Apply is writing; recovery rolls it back
APPLIED = "applied"       # every range holds its new bytes
REVERTING = "reverting"   # a Revert is writing; recovery finishes it
STALE = "stale"           # the index changed under us; never write again

INDEX_FILES = ("meta/0.papgt", "meta/0.paver")

STEAM_VERIFY_HINT = (
    "To get back to an unmodded game, verify the game files in Steam "
    "(Steam > Crimson Desert > Properties > Installed Files > Verify "
    "integrity). That always works here, because CDUMM never changed the "
    "game's index files.")

STALE_MESSAGE = (
    "The game was updated or verified while CDUMM had mods installed in "
    "place, so CDUMM will not write to the game files from its old "
    "record. " + STEAM_VERIFY_HINT + " Then run Fix Everything and say "
    "Yes to Steam verify, and apply your mods again.")

BUSY_MESSAGE = (
    "CDUMM can't read some of the game's files right now, so it changed "
    "nothing. Close the game, the launcher and Steam's file check (an "
    "antivirus scan can also hold files for a moment), then try again.")

UNREADABLE_HINT = (
    STEAM_VERIFY_HINT + " Then run Fix Everything and say Yes to Steam "
    "verify: CDUMM sets this record aside, and you can apply mods "
    "again.")

SETTING_OFF_MESSAGE = (
    "CDUMM installed mods in place earlier, but Settings > \"Install mods "
    "by editing archives in place (experimental)\" is now off. Use Revert "
    "to remove them first, or verify the game files in Steam.")


@dataclass
class Fault:
    """A reason an Apply was refused that comes from the mods in it."""

    text: str                   # the reason, as InplaceRefused lists it
    file: str = ""              # what it is about; "" when ``why`` says so
    why: str = ""
    mods: list[str] = field(default_factory=list)   # who made the change
    mod_ids: tuple = ()         # the same by id, where that is known
    #: each of them alone would be refused too, not only all together
    every: bool = False
    #: the archive folder a mod adds, which is why the entry is refused
    added_dir: str = ""


class InplaceRefused(RuntimeError):
    """The in-place route refused; nothing was written to the game.

    ``faults`` has one :class:`Fault` for each reason that comes from the
    mods; with a fault for every reason, the Apply can go on without those
    mods (``ApplyWorker._inplace_leave_out``)."""

    def __init__(self, message: str, reasons: Iterable[str] = (),
                 faults: Iterable[Fault] = ()) -> None:
        self.head = message
        self.reasons = list(reasons)
        self.faults = list(faults)
        if self.reasons:
            shown = self.reasons[:8]
            more = len(self.reasons) - len(shown)
            message = message + "\n\n" + "\n".join(f"- {r}" for r in shown)
            if more > 0:
                message += f"\n- ...and {more} more"
        super().__init__(message)


#: Marks a card's skip note (``last_apply_skip_summary``) as one of a mod
#: an in-place Apply left out.
LEFT_OUT_MARK = '"in_place": true'


def was_left_out(skip_summary: str | None) -> bool:
    """Whether the last Apply left this card's mod out whole."""
    return LEFT_OUT_MARK in (skip_summary or "")


class InplaceStale(InplaceRefused):
    """The game's index changed since the journal was written."""


class InplaceBusy(InplaceRefused):
    """A game file couldn't be read right now; nothing was decided."""


class SimulatedCrash(BaseException):
    """Test hook: stops a write loop the way a power cut would, so no
    ``except Exception`` rollback runs."""


# ── setting ──────────────────────────────────────────────────────────


def setting_enabled_in_db(db_path: Path) -> bool:
    """Read the opt-in from ``cdumm.db`` without creating or changing it.

    A missing database, table or key all mean OFF.
    """
    try:
        if not Path(db_path).is_file():
            return False
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            row = con.execute(
                "SELECT value FROM config WHERE key = ?",
                (SETTING_KEY,)).fetchone()
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError) as e:
        logger.debug("in-place setting read failed: %s", e)
        return False
    return bool(row) and str(row[0]).strip().lower() == "true"


# ── small file helpers ──────────────────────────────────────────────


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except FileNotFoundError:
        return None


def _write_durable(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically: temp file, fsync, replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_range(path: Path, offset: int, size: int) -> bytes:
    with open(path, "rb") as f:
        f.seek(offset)
        return f.read(size)


_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _validate_journal_rel(rel: str) -> str:
    """Validate that a journal path is a safe relative POSIX path (no traversal)."""
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise InplaceRefused(
            f"CDUMM's in-place install record contains an invalid path ({rel!r}), "
            f"so CDUMM won't touch the game files. " + UNREADABLE_HINT)
    norm = rel.replace("\\", "/")
    if norm.startswith("/") or _WIN_DRIVE_RE.match(norm) or Path(rel).is_absolute():
        raise InplaceRefused(
            f"CDUMM's in-place install record contains an absolute path ({rel!r}), "
            f"so CDUMM won't touch the game files. " + UNREADABLE_HINT)
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise InplaceRefused(
            f"CDUMM's in-place install record contains an unsafe path ({rel!r}), "
            f"so CDUMM won't touch the game files. " + UNREADABLE_HINT)
    return "/".join(parts)


def _resolve_game_rel(game_dir: Path, rel: str) -> Path:
    """Resolve ``rel`` strictly under ``game_dir``; refuse traversal or escapes."""
    clean = _validate_journal_rel(rel)
    base = Path(game_dir).resolve()
    target = (base / Path(*clean.split("/"))).resolve()
    if target == base or not target.is_relative_to(base):
        raise InplaceRefused(
            f"CDUMM's in-place install record points outside the game folder "
            f"({rel!r}), so CDUMM won't touch the game files. " + UNREADABLE_HINT)
    return target


def pamt_paz_slots(pamt_bytes: bytes) -> list[tuple[int, int]]:
    """The PAMT's per-PAZ ``(hashlittle, size)`` slots, in PAZ order."""
    if len(pamt_bytes) < 8:
        raise ValueError(f"PAMT too short ({len(pamt_bytes)} bytes)")
    count = struct.unpack_from("<I", pamt_bytes, 4)[0]
    if count > 4096:
        raise ValueError(f"implausible PAZ count {count}")
    needed = 16 + (count * 12 - 4 if count else 0)
    if len(pamt_bytes) < needed:
        raise ValueError(
            f"PAMT truncated: need {needed} bytes for {count} PAZ slots, "
            f"have {len(pamt_bytes)}")
    out = []
    off = 16
    for i in range(count):
        out.append(struct.unpack_from("<II", pamt_bytes, off))
        off += 8
        if i < count - 1:
            off += 4
    return out


# ── journal ──────────────────────────────────────────────────────────


class Journal:
    """``CDMods/inplace/journal.json`` plus its blob store."""

    def __init__(self, cdmods_root: Path) -> None:
        self.root = Path(cdmods_root) / INPLACE_DIRNAME
        self.path = self.root / JOURNAL_NAME
        self.blobs = self.root / "blobs"
        self.data: dict | None = None

    # The journal exists iff the game may hold bytes CDUMM wrote.
    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict | None:
        if not self.path.exists():
            self.data = None
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise InplaceRefused(
                f"CDUMM's in-place install record ({self.path}) can't be "
                f"read ({e}), so CDUMM won't touch the game files. "
                + UNREADABLE_HINT) from e
        schema = data.get("schema") if isinstance(data, dict) else None
        if schema != JOURNAL_SCHEMA:
            raise InplaceRefused(
                f"CDUMM's in-place install record has schema "
                f"{schema!r}, which this version doesn't "
                f"know, so CDUMM won't touch the game files. "
                + UNREADABLE_HINT)
        # Validate every relative path stored in the journal up front so a
        # tampered journal.json can never read or write outside game_dir.
        for section in ("index", "paz"):
            mapping = data.get(section)
            if mapping is not None:
                if not isinstance(mapping, dict):
                    raise InplaceRefused(
                        f"CDUMM's in-place install record has invalid {section!r} "
                        f"section, so CDUMM won't touch the game files. "
                        + UNREADABLE_HINT)
                for rel in mapping:
                    _validate_journal_rel(rel)
        entries = data.get("entries")
        if entries is not None:
            if not isinstance(entries, list):
                raise InplaceRefused(
                    "CDUMM's in-place install record has invalid 'entries' "
                    "section, so CDUMM won't touch the game files. "
                    + UNREADABLE_HINT)
            for ent in entries:
                if not isinstance(ent, dict) or "paz" not in ent:
                    raise InplaceRefused(
                        "CDUMM's in-place install record contains a malformed "
                        "entry, so CDUMM won't touch the game files. "
                        + UNREADABLE_HINT)
                _validate_journal_rel(ent["paz"])
        self.data = data
        return data

    def save(self) -> None:
        assert self.data is not None
        self.data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_durable(self.path, json.dumps(
            self.data, indent=1, sort_keys=True).encode("utf-8"))

    def clear(self) -> None:
        """Forget the install: delete the journal and its blobs."""
        if self.path.exists():
            self.path.unlink()
        if self.blobs.exists():
            for b in self.blobs.iterdir():
                try:
                    b.unlink()
                except OSError as e:
                    logger.debug("in-place blob cleanup: %s", e)
        self.data = None

    def put_blob(self, data: bytes) -> str:
        sha = _sha256(data)
        p = self.blobs / f"{sha}.bin"
        if not (p.exists() and _sha256_file(p) == sha):
            _write_durable(p, data)
        return sha

    def get_blob(self, sha: str) -> bytes:
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise InplaceRefused(
                f"CDUMM's in-place install record references an invalid blob "
                f"hash ({sha!r}), so it can't restore it. " + STEAM_VERIFY_HINT)
        p = self.blobs / f"{sha}.bin"
        try:
            data = p.read_bytes()
        except OSError as e:
            raise InplaceRefused(
                f"CDUMM's saved original bytes {p.name} are missing ({e}), "
                f"so it can't restore them. " + STEAM_VERIFY_HINT) from e
        if _sha256(data) != sha:
            raise InplaceRefused(
                f"CDUMM's saved original bytes {p.name} are damaged, so it "
                f"can't restore them. " + STEAM_VERIFY_HINT)
        return data


# ── planning: overlay entries -> exact-size writes ───────────────────


@dataclass
class PlannedWrite:
    """One entry to rewrite inside its own range."""

    pamt_dir: str
    entry_path: str
    paz_rel: str          # e.g. "0008/1.paz"
    offset: int
    comp_size: int
    orig_size: int
    flags: int
    body: bytes           # the new decompressed (and decrypted) content
    mods: list[str] = field(default_factory=list)
    payload: bytes | None = None   # the new stored bytes, once encoded

    @property
    def comp_nibble(self) -> int:
        return (self.flags >> 16) & 0x0F

    @property
    def enc_nibble(self) -> int:
        return (self.flags >> 20) & 0x0F

    @property
    def label(self) -> str:
        return f"{self.pamt_dir}/{self.entry_path}"


def _mods_of(meta: dict) -> list[str]:
    names = []
    for k in ("mod_name", "mod_names"):
        v = meta.get(k)
        if isinstance(v, str) and v:
            names.append(v)
        elif isinstance(v, (list, tuple)):
            names.extend(str(x) for x in v if x)
    return names


_REFUSED_EXTENSIONS = (".dds",)


def plan_writes(game_dir: Path,
                overlay_entries: list[tuple[bytes, dict]]
                ) -> list[PlannedWrite]:
    """Map each ``(body, metadata)`` overlay entry to its live PAMT entry.

    Refuses (raises :class:`InplaceRefused` with every reason) unless
    every entry is in a base folder (0000-0035), is found exactly once in
    that folder's live PAMT, keeps the PAMT's decompressed size, and is
    stored raw or as LZ4, unencrypted or ChaCha20. ``.dds`` entries are
    refused: their headers are tied to ``meta/0.pathc``.
    """
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.archive.same_name import same_name_entries

    reasons: list[str] = []
    faults: list[Fault] = []

    def refuse(why: str, *, every: bool = True, added_dir: str = "") -> None:
        """The entry at hand can't be written because of its mods."""
        reasons.append(f"{label}: {why}")
        faults.append(Fault(reasons[-1], entry_path or pamt_dir, why,
                            _mods_of(meta), every=every,
                            added_dir=added_dir))

    writes: list[PlannedWrite] = []
    by_dir: dict[str, dict[str, list]] = {}
    seen: set[tuple[str, str]] = set()
    for body, meta in overlay_entries:
        pamt_dir = str(meta.get("pamt_dir") or "")
        entry_path = str(meta.get("entry_path") or "")
        who = ", ".join(_mods_of(meta)) or "a mod"
        label = f"{pamt_dir or '?'}/{entry_path or '?'} ({who})"
        if not (pamt_dir.isdigit() and len(pamt_dir) == 4
                and int(pamt_dir) < 36):
            refuse("only the game's own folders 0000-0035 can be edited in "
                   "place, so new folders, standalone mods and DLC aren't "
                   "supported", added_dir=pamt_dir)
            continue
        if not entry_path:
            reasons.append(f"{label}: the entry has no path")
            continue
        if entry_path.lower().endswith(_REFUSED_EXTENSIONS):
            refuse("textures (.dds) are tied to meta/0.pathc and can't be "
                   "edited in place")
            continue
        if (pamt_dir, entry_path.lower()) in seen:
            reasons.append(f"{label}: two writes target the same entry")
            continue
        seen.add((pamt_dir, entry_path.lower()))
        tick()
        if pamt_dir not in by_dir:
            pamt = Path(game_dir) / pamt_dir / "0.pamt"
            idx: dict[str, list] = {}
            try:
                for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent)):
                    idx.setdefault(e.path.lower(), []).append(e)
            except (OSError, ValueError, struct.error) as e:
                reasons.append(f"{label}: can't read {pamt_dir}/0.pamt ({e})")
                by_dir[pamt_dir] = {}
                continue
            by_dir[pamt_dir] = idx
        hits = by_dir[pamt_dir].get(entry_path.lower(), [])
        if meta.get("full_path"):
            # Several files have this name; the mod says which one it is
            hits = [e for e in same_name_entries(
                        Path(game_dir) / pamt_dir / "0.pamt", entry_path)
                    if e.path.lower() == entry_path.lower()] or hits
        if not hits:
            refuse(f"not found in {pamt_dir}/0.pamt, so it would be a new "
                   f"file")
            continue
        if len(hits) > 1:
            refuse(f"{pamt_dir}/0.pamt lists this path {len(hits)} times, "
                   f"and CDUMM can't tell which copy the mod meant")
            continue
        e = hits[0]
        pw = PlannedWrite(
            pamt_dir=pamt_dir, entry_path=e.path,
            paz_rel=f"{pamt_dir}/{Path(e.paz_file).name}",
            offset=e.offset, comp_size=e.comp_size, orig_size=e.orig_size,
            flags=e.flags, body=bytes(body), mods=_mods_of(meta))
        if len(pw.body) != pw.orig_size:
            refuse(f"the mod changes the file's size ({pw.orig_size:,} -> "
                   f"{len(pw.body):,} bytes). In-place installs need the "
                   f"exact original size", every=False)
            continue
        if pw.comp_nibble not in (0, 2):
            refuse(f"stored with compression type {pw.comp_nibble}, which "
                   f"can't be re-encoded in place")
            continue
        if pw.enc_nibble not in (0, 3):
            refuse(f"stored with encryption type {pw.enc_nibble}, which "
                   f"CDUMM can't re-encrypt")
            continue
        if pw.comp_nibble == 0 and pw.comp_size != pw.orig_size:
            refuse(f"stored uncompressed but its stored size "
                   f"({pw.comp_size:,}) isn't its file size "
                   f"({pw.orig_size:,})")
            continue
        writes.append(pw)
    if reasons:
        raise InplaceRefused(
            "In-place install refused, and no game file was changed. These "
            "entries can't be written over their own bytes:", reasons,
            faults)
    return writes


# ── what may change a table, or any entry, on the in-place route ────
#
# Every table moved on game 2.06 (names went into the .pabgh, every
# record gained a u32), so a byte offset written for an older game points
# at other bytes there. The one writer that knows the 2.06 tables is
# ``format3_206``; its changes carry this tag. CDUMM sets the tag itself:
# ``aggregate_json_mods_into_synthetic_patches`` strips it from whatever
# a mod's JSON supplies.

F3_206_TAG = "_f3_206"
#: A mod's byte patch on a game 2.06+ table that the Apply took out and
#: translated into field edits (bytepatch_translate): it is never written
#: as bytes, so it is not refused here. Only CDUMM sets it.
BYTEPATCH_TAKEN_TAG = "_bp206_taken"
#: A change from CDUMM's Format 3 engine that resizes records of a game
#: 2.06+ table (format3_207): only the runtime plugin route serves those.
F3_206_REBUILD_TAG = "_f3_206_rebuild"

TABLE_206_WHY = (
    "every data table has a new layout on this game version, so byte "
    "offsets written for an older game land on the wrong bytes. CDUMM only "
    "writes table bytes it places itself: Format 3 field edits, and byte "
    "patches on a table's records that it could translate into them (a "
    "change to a table's header, or one it didn't translate, isn't "
    "written)")


def _table_stem(path: str) -> str | None:
    """``"iteminfo"`` for any path to a table body or header, else None."""
    from cdumm.archive.table_ext import split_table_ext
    stem, ext = split_table_ext(str(path).replace("\\", "/").rsplit("/", 1)[-1])
    return stem.lower() if ext is not None else None


def _replace_shape(c: dict) -> str | None:
    """Why a replace that carries ``original`` still can't be checked in
    place, or None when it can.

    The byte patcher writes ``patched`` over ``len(original)`` bytes once
    those bytes match. An empty ``original`` matches at any offset and
    turns the replace into an insert; one shorter or longer than
    ``patched`` shifts every byte after it, which a size change elsewhere
    in the same entry can hide from :func:`plan_writes`. In place, every
    replace keeps its own size.
    """
    try:
        orig = bytes.fromhex(c["original"])
        new = bytes.fromhex(c.get("patched") or "")
    except (TypeError, ValueError):
        return "malformed"
    if not new:
        return "malformed"
    if not orig:
        return "empty"
    if len(orig) != len(new):
        return "resize"
    return None


def byte_patch_refusals(patches: Iterable[dict], mod_names: dict,
                        is_206_table: Callable[[str], bool],
                        faults_out: list[Fault] | None = None) -> list[str]:
    """Why the in-place route refuses these JSON byte patches, or ``[]``.

    ``patches`` is the aggregated ``[{"game_file", "changes"}]`` list the
    Apply feeds to the byte patcher (v2 changes and every Format 3 writer's
    changes). Refused:

    * any change to a game 2.06 table (``is_206_table``) that
      ``format3_206`` didn't produce;
    * on any entry, an ``insert`` (it changes the entry's size), a
      replace without ``original`` bytes, which nothing checks before it
      is written, and a replace whose ``original`` is empty, isn't valid
      hex or isn't as long as ``patched`` (:func:`_replace_shape`).

    A same-size replace that carries ``original`` bytes is checked
    against them at apply time and skipped when they don't match, so it
    is not refused. No key a change carries exempts it here except
    ``F3_206_TAG`` and ``BYTEPATCH_TAKEN_TAG`` (a change the Apply took out
    and translated), which the Apply strips from every mod's own JSON.

    ``faults_out`` receives a :class:`Fault` for each reason.
    """
    from cdumm.engine.format3_206 import dlc_only_target
    patches = list(patches)
    counts: dict[tuple[str, str, str], int] = {}
    ids: dict[tuple[str, str, str], set] = {}
    # The tables with a record that is resized: the records of the same
    # table that keep their size are rebuilt with it, but aren't why.
    resized = {
        str(p.get("game_file") or "") for p in patches
        for c in p.get("changes") or []
        if isinstance(c, dict) and c.get(F3_206_REBUILD_TAG)
        and len(str(c.get("original"))) != len(str(c.get("patched")))}
    t206: dict[str, bool] = {}
    for p in patches:
        gf = str(p.get("game_file") or "")
        changes = p.get("changes") or []
        if not gf or not changes:
            continue
        if gf not in t206:
            t206[gf] = _table_stem(gf) is not None and bool(is_206_table(gf))
        # a table only a DLC has isn't in the base game's index
        taken = t206[gf] or dlc_only_target(gf) is not None
        for c in changes:
            if not isinstance(c, dict):
                continue
            if taken and c.get(BYTEPATCH_TAKEN_TAG):
                continue
            mids: Iterable = (c.get("_source_mod_id"),)
            each = False        # one reason for each of ``mids``
            if t206[gf] and c.get(F3_206_REBUILD_TAG) \
                    and not c.get(F3_206_TAG):
                kind = "206grow"
                if gf in resized and len(str(c.get("original"))) \
                        == len(str(c.get("patched"))):
                    continue
                mids = c.get("_source_mod_ids") or mids
            elif t206[gf] and any(isinstance(op, dict) and op.get("dlc")
                                  for op in c.get("_f3_206_ops") or ()):
                kind = "206dlc"
                # these ride on another mod's change of the same table
                mids = {op.get("mod_id") for op in c["_f3_206_ops"]
                        if isinstance(op, dict) and op.get("dlc")}
                each = True
            elif t206[gf] and not c.get(F3_206_TAG):
                kind = "206"
            elif str(c.get("type", "replace")) == "insert":
                kind = "insert"
            elif "original" not in c:
                # No exemption for "_f3_rebuild" or a spoofed F3_206_TAG:
                # every legitimate change (including format3_206's) carries
                # same-size hex ``original`` and ``patched`` bytes.
                kind = "unchecked"
            else:
                kind = _replace_shape(c)
                if kind is None:
                    continue
            names = {mid: str(mod_names.get(mid) or (
                f"mod {mid}" if mid is not None else "a mod"))
                for mid in mids}
            for who in dict.fromkeys(
                    names.values() if each
                    else [" + ".join(dict.fromkeys(names.values()))]):
                key = (who, gf, kind)
                counts[key] = counts.get(key, 0) + 1
                ids.setdefault(key, set()).update(
                    mid for mid, name in names.items()
                    if not each or name == who)
    reasons = []
    for (who, gf, kind), n in counts.items():
        s = "" if n == 1 else "s"
        if kind == "206grow":
            reasons.append(
                f"'{who}': its Format 3 changes to {gf} add, remove or "
                f"resize records or list elements (store rows, for one), "
                f"which changes the table's size; in-place installs keep "
                f"every file's size, so only the runtime plugin route can "
                f"make them")
        elif kind == "206dlc":
            reasons.append(
                f"'{who}': some of its Format 3 changes to {gf} are for the "
                f"table's DLC copy only (records or items only the DLC "
                f"has); in-place installs never write a DLC copy, so only "
                f"the runtime plugin route can make them")
        elif kind == "206":
            reasons.append(
                f"'{who}' patches {n} byte offset{s} in {gf}, a game data "
                f"table: {TABLE_206_WHY}")
        elif kind == "insert":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} insert bytes, which changes "
                f"the file's size; in-place installs keep every file's size")
        elif kind == "unchecked":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} carry no \"original\" bytes, "
                f"so CDUMM can't check that they land on the bytes the mod "
                f"was made for, and won't write them in place")
        elif kind == "empty":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} carry empty \"original\" "
                f"bytes, which match anywhere and insert the new bytes, so "
                f"CDUMM won't write them in place")
        elif kind == "resize":
            reasons.append(
                f"'{who}': {n} change{s} in {gf} replace a different number "
                f"of bytes than they write, which moves every byte after "
                f"them; in-place installs keep each change's size")
        else:
            reasons.append(
                f"'{who}': {n} change{s} in {gf} have \"original\" or "
                f"\"patched\" bytes that aren't valid hex, so CDUMM can't "
                f"check them and won't write them in place")
        if faults_out is not None:
            made_by = ids[who, gf, kind]
            faults_out.append(Fault(
                reasons[-1], gf, reasons[-1].removeprefix(f"'{who}': "),
                mod_ids=() if None in made_by else tuple(sorted(made_by))))
    return reasons


def f3_206_spans(patches: Iterable[dict]
                 ) -> dict[str, list[tuple[int, bytes, bytes]]]:
    """``{table stem: [(offset, original, patched)]}`` of every change
    ``format3_206`` produced, for :func:`table_write_refusals`."""
    out: dict[str, list[tuple[int, bytes, bytes]]] = {}
    for p in patches:
        for c in p.get("changes") or []:
            if not (isinstance(c, dict) and c.get(F3_206_TAG)):
                continue
            stem = _table_stem(str(p.get("game_file") or ""))
            try:
                span = (int(c["offset"]), bytes.fromhex(c["original"]),
                        bytes.fromhex(c["patched"]))
            except (KeyError, TypeError, ValueError):
                continue
            if stem is not None:
                out.setdefault(stem, []).append(span)
    return out


def _live_entry_bytes(game_dir: Path, pamt_dir: str, entry_path: str,
                      cache: dict) -> bytes | None:
    """The decoded bytes of ``entry_path`` in ``pamt_dir``'s live PAMT,
    or None when it isn't listed exactly once or can't be decoded."""
    from cdumm.archive.paz_parse import parse_pamt
    if pamt_dir not in cache:
        idx: dict[str, list] = {}
        pamt = Path(game_dir) / pamt_dir / "0.pamt"
        try:
            for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent)):
                idx.setdefault(e.path.lower(), []).append(e)
        except (OSError, ValueError, struct.error):
            pass
        cache[pamt_dir] = idx
    hits = cache[pamt_dir].get(entry_path.lower(), [])
    if len(hits) != 1:
        return None
    e = hits[0]
    pw = PlannedWrite(pamt_dir=pamt_dir, entry_path=e.path,
                      paz_rel=f"{pamt_dir}/{Path(e.paz_file).name}",
                      offset=e.offset, comp_size=e.comp_size,
                      orig_size=e.orig_size, flags=e.flags, body=b"")
    if pw.comp_nibble not in (0, 2) or pw.enc_nibble not in (0, 3):
        return None
    try:
        return _decode_by_flags(
            _read_range(Path(game_dir) / pw.paz_rel, pw.offset,
                        pw.comp_size), pw)
    except Exception:  # noqa: BLE001 - unreadable means refused
        return None


def table_write_refusals(game_dir: Path, writes: list[PlannedWrite],
                         spans_206: dict[str, list[tuple[int, bytes, bytes]]],
                         faults_out: list[Fault] | None = None) -> list[str]:
    """Why these writes may not go into game 2.06 tables, or ``[]``.

    The last check before anything is encoded, whatever produced the
    entries (JSON patches, Format 3, PAZ or loose-file mods). For each
    write to a table body or header, its live header decides whether the
    table is a 2.06 one (``record_header.looks_key_ordinal``, the test
    every 2.04-era writer refuses on). On a 2.06 table:

    * a header never changes (``format3_206`` keeps every record's size);
    * every byte of the new body that differs from the live body must lie
      in a change ``format3_206`` produced (``spans_206``), holding exactly
      the bytes it wrote, over the original bytes it expected.

    A table whose header can't be read is refused too. ``faults_out``
    receives a :class:`Fault` for each reason that comes from the mods.
    """
    from cdumm.archive.table_ext import header_path_for, is_header_path
    from cdumm.semantic.record_header import looks_key_ordinal
    reasons: list[str] = []

    def refuse(why: str) -> None:
        reasons.append(f"{label}: {why}")
        if faults_out is not None:
            faults_out.append(Fault(reasons[-1], pw.entry_path, why, pw.mods))

    cache: dict = {}
    for pw in writes:
        stem = _table_stem(pw.entry_path)
        if stem is None:
            continue
        who = ", ".join(pw.mods) or "a mod"
        label = f"{pw.label} ({who})"
        try:
            live = _decode_by_flags(
                _read_range(Path(game_dir) / pw.paz_rel, pw.offset,
                            pw.comp_size), pw)
        except Exception as e:  # noqa: BLE001
            reasons.append(f"{label}: CDUMM can't read the table's current "
                           f"bytes ({e})")
            continue
        header = (live if is_header_path(pw.entry_path) else
                  _live_entry_bytes(game_dir, pw.pamt_dir,
                                    header_path_for(pw.entry_path), cache))
        if header is None:
            refuse("CDUMM can't read this table's header, so it can't tell "
                   "whether the table has the current game's layout, and "
                   "won't write it")
            continue
        if not looks_key_ordinal(header) or pw.body == live:
            continue
        if is_header_path(pw.entry_path):
            refuse(f"this would change the header of table '{stem}'; CDUMM "
                   f"never changes a table's header on this game version")
            continue
        work = bytearray(pw.body)
        for off, orig, new in spans_206.get(stem, ()):
            end = off + len(new)
            if (len(orig) == len(new) and 0 <= off and end <= len(work)
                    and live[off:end] == orig
                    and bytes(work[off:end]) == new):
                work[off:end] = orig
        if len(work) == len(live) and bytes(work) == live:
            continue
        first = next((i for i, (a, b) in enumerate(zip(work, live))
                      if a != b), min(len(work), len(live)))
        refuse(f"changes bytes of table '{stem}' (first at offset "
               f"{first:,}) that CDUMM's Format 3 table writer didn't "
               f"produce: {TABLE_206_WHY}")
    return reasons


def _paz_entry_for(pw: PlannedWrite, paz_file: Path):
    from cdumm.archive.paz_parse import PazEntry
    return PazEntry(path=pw.entry_path, paz_file=str(paz_file),
                    offset=pw.offset, comp_size=pw.comp_size,
                    orig_size=pw.orig_size, flags=pw.flags,
                    paz_index=pw.flags & 0xFFFF)


def _decode_by_flags(stored: bytes, pw: PlannedWrite) -> bytes:
    """Decode stored bytes using only the PAMT flags (nibbles)."""
    from cdumm.archive.lz4_exact import decode_block
    from cdumm.archive.paz_crypto import decrypt
    data = stored
    if pw.enc_nibble == 3:
        data = decrypt(data, os.path.basename(pw.entry_path))
    if pw.comp_nibble == 2:
        data, _seqs = decode_block(data, pw.orig_size)
    return data


def encode_write(pw: PlannedWrite, stored: bytes, paz_file: Path) -> bytes:
    """Encode ``pw.body`` into exactly ``pw.comp_size`` stored bytes.

    ``stored`` is the entry's current (vanilla) stored bytes. The result
    is accepted only when both the PAMT-flag decoder and CDUMM's own
    reader (``json_patch_handler.decompress_entry``) read the vanilla
    bytes the same way and read the new bytes back as ``pw.body``.
    """
    from cdumm.archive.lz4_exact import LZ4Error, NotEncodable, encode_exact
    from cdumm.archive.paz_crypto import decrypt, encrypt
    from cdumm.engine.json_patch_handler import decompress_entry

    name = os.path.basename(pw.entry_path)
    if len(stored) != pw.comp_size:
        raise InplaceBusy(      # the game's file, not a mod's fault
            f"{pw.label}: read {len(stored):,} of {pw.comp_size:,} stored "
            f"bytes")
    try:
        vanilla_by_flags = _decode_by_flags(stored, pw)
    except (LZ4Error, ValueError) as e:
        raise InplaceRefused(
            f"{pw.label}: the stored bytes don't decode the way the PAMT "
            f"flags say ({e})") from e
    try:
        vanilla_by_reader = decompress_entry(
            stored, _paz_entry_for(pw, paz_file))
    except Exception as e:
        raise InplaceRefused(
            f"{pw.label}: CDUMM's reader can't read the stored bytes "
            f"({e})") from e
    if vanilla_by_reader != vanilla_by_flags:
        raise InplaceRefused(
            f"{pw.label}: CDUMM's reader and the PAMT flags disagree about "
            f"how this entry is stored")
    if pw.comp_nibble == 2:
        plain_stored = decrypt(stored, name) if pw.enc_nibble == 3 else stored
        try:
            block = encode_exact(pw.body, pw.comp_size,
                                 stored_blob=plain_stored)
        except NotEncodable as e:
            raise InplaceRefused(f"{pw.label}: {e}") from e
    else:
        block = pw.body
    payload = encrypt(block, name) if pw.enc_nibble == 3 else block
    if len(payload) != pw.comp_size:
        raise InplaceRefused(
            f"{pw.label}: encoded {len(payload):,} bytes, the slot holds "
            f"{pw.comp_size:,}")
    if _decode_by_flags(payload, pw) != pw.body:
        raise InplaceRefused(f"{pw.label}: the new bytes don't decode back")
    if decompress_entry(payload, _paz_entry_for(pw, paz_file)) != pw.body:
        raise InplaceRefused(
            f"{pw.label}: CDUMM's reader doesn't read the new bytes back as "
            f"the mod's content")
    return payload


# ── preflight ───────────────────────────────────────────────────────


def _index_hashes(game_dir: Path, pamt_dirs: Iterable[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in list(INDEX_FILES) + [f"{d}/0.pamt" for d in sorted(set(pamt_dirs))]:
        out[rel] = _sha256_file(_resolve_game_rel(game_dir, rel)) or ""
    return out


def _paz_state(game_dir: Path, paz_rels: Iterable[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for rel in sorted(set(paz_rels)):
        paz_path = _resolve_game_rel(game_dir, rel)
        pamt_dir, name = rel.split("/", 1)
        pamt_path = _resolve_game_rel(game_dir, f"{pamt_dir}/0.pamt")
        pamt = pamt_path.read_bytes()
        index = int(Path(name).stem)  # 0.pamt lists 0.paz, 1.paz, ...
        slots = pamt_paz_slots(pamt)
        if not 0 <= index < len(slots):
            raise InplaceRefused(
                f"{rel}: not listed in {pamt_dir}/0.pamt")
        size = paz_path.stat().st_size
        out[rel] = {"size": size, "slot": list(slots[index])}
    return out


def _game_running() -> bool:
    try:
        from cdumm.engine.game_monitor import find_game_process
        return find_game_process() is not None
    except Exception as e:  # noqa: BLE001 - a probe failure isn't a refusal
        logger.debug("game process probe failed: %s", e)
        return False


def check_journal_current(game_dir: Path, journal: Journal) -> None:
    """Raise :class:`InplaceStale` unless the index files, the touched
    PAMTs' per-PAZ slots and the ``.paz`` sizes still match the journal.

    A mismatch marks the journal stale (persisted), so no later run
    writes from it either. Only a mismatch that was actually read counts:
    a file that can't be opened right now (an antivirus scan, Steam or the
    launcher holding it) refuses this run with :class:`InplaceBusy` and
    leaves the journal as it was.
    """
    data = journal.data or {}
    if data.get("state") == STALE:
        raise InplaceStale(STALE_MESSAGE)
    problems = []
    busy = []
    for rel, sha in sorted(data.get("index", {}).items()):
        target = _resolve_game_rel(game_dir, rel)
        try:
            now = _sha256_file(target) or ""   # missing: ""
        except OSError as e:
            busy.append(f"{rel} ({e})")
            continue
        if now != sha:
            problems.append(f"{rel} changed")
    for rel, rec in sorted(data.get("paz", {}).items()):
        # Resolve first so a symlink/path escape raises InplaceRefused
        # instead of being swallowed as a PAMT mismatch below.
        _resolve_game_rel(game_dir, rel)
        try:
            cur = _paz_state(game_dir, [rel])[rel]
        except FileNotFoundError as e:
            problems.append(f"{rel} or its PAMT is missing ({e})")
            continue
        except (ValueError, struct.error, InplaceRefused) as e:
            problems.append(f"{rel}'s PAMT no longer lists it the same way "
                            f"({e})")
            continue
        except OSError as e:
            busy.append(f"{rel} ({e})")
            continue
        if cur["slot"] != rec["slot"]:
            problems.append(f"{rel}'s entry in its PAMT changed")
        if cur["size"] != rec["size"] or cur["size"] != cur["slot"][1]:
            problems.append(f"{rel} changed size")
    if not problems and busy:
        raise InplaceBusy(BUSY_MESSAGE, busy)
    if problems:
        data["state"] = STALE
        data["stale_reason"] = "; ".join(problems)
        journal.data = data
        try:
            journal.save()
        except OSError as e:
            logger.warning("could not mark the in-place journal stale: %s", e)
        logger.warning("in-place journal is stale: %s", data["stale_reason"])
        raise InplaceStale(STALE_MESSAGE, problems)


def classify(game_dir: Path, ent: dict) -> str:
    """``patched``, ``original`` or ``foreign`` for one journaled range."""
    target = _resolve_game_rel(game_dir, ent["paz"])
    try:
        live = _read_range(target, ent["offset"], ent["comp_size"])
    except OSError:
        return "foreign"
    sha = _sha256(live)
    if sha == ent["new_sha256"]:
        return "patched"
    if sha == ent["orig_sha256"]:
        return "original"
    return "foreign"


# ── writing ─────────────────────────────────────────────────────────


def _open_for_write(game_dir: Path, paz_rels: Iterable[str]) -> dict:
    handles = {}
    try:
        for rel in sorted(set(paz_rels)):
            # Held open across the whole write loop; callers close them.
            target = _resolve_game_rel(game_dir, rel)
            handles[rel] = open(target, "r+b")  # noqa: SIM115
    except OSError as e:
        for h in handles.values():
            h.close()
        raise InplaceRefused(
            f"CDUMM can't open the game's archives for writing ({e}). "
            f"Close the game and the launcher, then try again.") from e
    except Exception:
        for h in handles.values():
            h.close()
        raise
    return handles


def _write_range(handle, offset: int, data: bytes) -> None:
    handle.seek(offset)
    handle.write(data)
    handle.flush()
    os.fsync(handle.fileno())
    handle.seek(offset)
    if handle.read(len(data)) != data:
        raise OSError(f"read-back mismatch at offset {offset}")


def _restore_entries(game_dir: Path, journal: Journal, entries: list[dict],
                     report: dict) -> None:
    """Put each entry's original bytes back (only where it's ours)."""
    todo = []
    for ent in entries:
        cls = classify(game_dir, ent)
        if cls == "original":
            report["already_original"] += 1
            continue
        if cls == "foreign" and ent.get("state") != "planned":
            # applied entries must read back as ours; a planned or
            # writing entry may be torn mid-write by a crash.
            report["foreign"].append(ent["label"])
            continue
        todo.append(ent)
    if report["foreign"]:
        return
    if not todo:
        return
    handles = _open_for_write(game_dir, (e["paz"] for e in todo))
    try:
        for ent in todo:
            orig = journal.get_blob(ent["orig_sha256"])
            _write_range(handles[ent["paz"]], ent["offset"], orig)
            report["restored"] += 1
    finally:
        for h in handles.values():
            h.close()


def recover(game_dir: Path, cdmods_root: Path) -> list[str]:
    """Finish what a crash interrupted. Returns user-facing notes.

    A ``pending`` (Apply) or ``reverting`` (Revert) journal means the
    last run stopped part-way. Every range that isn't original again is
    restored (torn ranges included: the preflight proved they were
    original, and the original bytes were saved before the first write),
    then the journal is cleared. An ``applied`` or ``stale`` journal is
    left alone. If the index changed, nothing is written.
    """
    journal = Journal(cdmods_root)
    data = journal.load()
    if not data or data.get("state") not in (PENDING, REVERTING):
        return []
    check_journal_current(game_dir, journal)
    report = {"restored": 0, "already_original": 0, "foreign": []}
    entries = data.get("entries", [])
    for ent in entries:
        ent["state"] = "planned"   # every range may be torn
    _restore_entries(game_dir, journal, entries, report)
    if report["foreign"]:
        raise InplaceRefused(
            "CDUMM found an in-place install that stopped part-way, but "
            "some of its ranges hold bytes CDUMM didn't write. "
            + STEAM_VERIFY_HINT, report["foreign"])
    bad = [e["label"] for e in entries if classify(game_dir, e) != "original"]
    if bad:
        raise InplaceRefused(
            "CDUMM couldn't restore an interrupted in-place install. "
            + STEAM_VERIFY_HINT, bad)
    journal.clear()
    note = (f"An in-place install was interrupted earlier; CDUMM restored "
            f"{report['restored']} range(s) to their original bytes.")
    logger.warning(note)
    return [note]


def _verify_against_snapshot(game_dir: Path, rels: Iterable[str],
                             snapshot_hash: Callable[[str], str | None]
                             ) -> list[str]:
    from cdumm.engine.snapshot_manager import hash_matches
    problems = []
    for rel in sorted(set(rels)):
        want = snapshot_hash(rel)
        if not want:
            problems.append(
                f"{rel} has no snapshot hash (run Fix Everything or Rescan "
                f"on an unmodded game first)")
            continue
        if not hash_matches(_resolve_game_rel(game_dir, rel), want):
            problems.append(f"{rel} doesn't match CDUMM's snapshot")
    return problems


def apply_writes(game_dir: Path, cdmods_root: Path,
                 writes: list[PlannedWrite],
                 snapshot_hash: Callable[[str], str | None],
                 cdumm_version: str = "",
                 progress: Callable[[int, str], None] | None = None,
                 _crash_after: int | None = None,
                 spans_206: dict | None = None,
                 dry_run: bool = False) -> dict:
    """Write every planned entry over its own range. All or nothing.

    The journal must be clean (callers revert first). Returns a report.
    ``_crash_after`` is a test hook: raise after that many range writes.
    ``spans_206`` holds the changes ``format3_206`` produced
    (:func:`f3_206_spans`); a write to a game 2.06 table is refused
    unless it changes only those (:func:`table_write_refusals`).
    ``dry_run`` stops before the first write: it raises what a real run
    would refuse, and otherwise changes nothing.
    """
    game_dir = Path(game_dir)
    journal = Journal(cdmods_root)
    if journal.load() is not None:
        raise InplaceRefused(
            "CDUMM still has an in-place install on record; it has to be "
            "reverted before a new one is written.")
    if not writes:
        return {"written": 0, "entries": 0}
    if _game_running():
        raise InplaceRefused(
            "Crimson Desert is running. Close it, then apply again.")

    pamt_dirs = {w.pamt_dir for w in writes}
    paz_rels = {w.paz_rel for w in writes}
    index = _index_hashes(game_dir, pamt_dirs)
    missing = [rel for rel in INDEX_FILES if not index.get(rel)]
    if missing:
        raise InplaceRefused("In-place install refused: missing "
                             + ", ".join(missing))
    try:
        paz = _paz_state(game_dir, paz_rels)
    except (ValueError, struct.error) as e:
        raise InplaceRefused(
            f"In-place install refused: could not read PAMT slots ({e})") from e
    size_bad = [f"{rel} is {rec['size']:,} bytes but its PAMT says "
                f"{rec['slot'][1]:,}" for rel, rec in paz.items()
                if rec["size"] != rec["slot"][1]]
    if size_bad:
        raise InplaceRefused(
            "In-place install refused, and no game file was changed:",
            size_bad)

    # The archives must be the game's own bytes before the first write.
    if progress:
        progress(70, "Checking the game's archives against the snapshot...")
    problems = _verify_against_snapshot(
        game_dir,
        list(paz_rels) + [f"{d}/0.pamt" for d in pamt_dirs] + ["meta/0.papgt"],
        snapshot_hash)
    if problems:
        raise InplaceRefused(
            "In-place install refused, and no game file was changed. The "
            "game files have to be unmodded before CDUMM edits them in "
            "place. " + STEAM_VERIFY_HINT, problems)

    # A game 2.06 table takes only the 2.06 value writer's changes.
    faults: list[Fault] = []
    bad = table_write_refusals(game_dir, writes, spans_206 or {}, faults)
    if bad:
        raise InplaceRefused(
            "In-place install refused, and no game file was changed:", bad,
            faults)

    # Encode everything before writing anything.
    if progress:
        progress(75, f"Encoding {len(writes)} entr"
                     f"{'y' if len(writes) == 1 else 'ies'} at their exact "
                     f"sizes...")
    originals: dict[int, bytes] = {}
    for i, w in enumerate(writes):
        stored = _read_range(game_dir / w.paz_rel, w.offset, w.comp_size)
        originals[i] = stored
        try:
            w.payload = encode_write(w, stored, game_dir / w.paz_rel)
        except InplaceBusy:
            raise
        except InplaceRefused as e:
            faults.append(Fault(
                str(e), w.entry_path, str(e).removeprefix(f"{w.label}: "),
                w.mods))
    if faults:
        raise InplaceRefused(
            "In-place install refused, and no game file was changed. These "
            "entries can't be written over their own bytes:",
            [f.text for f in faults], faults)
    overlaps = _overlaps(writes)
    if overlaps:
        raise InplaceRefused("In-place install refused: entries overlap",
                             overlaps)
    if dry_run:
        return {"written": 0, "entries": len(writes)}

    handles = _open_for_write(game_dir, paz_rels)
    try:
        # Originals and new bytes first, durable, then the plan.
        entries = []
        for i, w in enumerate(writes):
            orig_sha = journal.put_blob(originals[i])
            new_sha = journal.put_blob(w.payload)
            entries.append({
                "label": w.label, "pamt_dir": w.pamt_dir,
                "entry_path": w.entry_path, "paz": w.paz_rel,
                "offset": w.offset, "comp_size": w.comp_size,
                "orig_size": w.orig_size, "flags": w.flags,
                "orig_sha256": orig_sha, "new_sha256": new_sha,
                "body_sha256": _sha256(w.body), "mods": w.mods,
                "state": "planned"})
        journal.data = {
            "schema": JOURNAL_SCHEMA, "state": PENDING,
            "cdumm_version": cdumm_version,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "index": index, "paz": paz, "entries": entries}
        journal.save()

        try:
            for n, (w, ent) in enumerate(zip(writes, entries)):
                if _crash_after is not None and n >= _crash_after:
                    raise SimulatedCrash("simulated crash")
                if progress:
                    progress(80 + int(15 * n / len(writes)),
                             f"Writing {w.entry_path}...")
                ent["state"] = "writing"
                journal.save()
                _write_range(handles[w.paz_rel], w.offset, w.payload)
                ent["state"] = "applied"
            journal.data["state"] = APPLIED
            journal.save()
        except Exception:
            # Roll every range back now. If that fails too, the pending
            # journal stays and recover() finishes the job next time.
            logger.exception("in-place write failed; rolling back")
            for h in handles.values():
                h.close()
            handles = {}
            recover(game_dir, cdmods_root)
            raise
    finally:
        for h in handles.values():
            h.close()

    issues = post_apply_issues(game_dir, cdmods_root)
    if issues:
        raise InplaceRefused(
            "The in-place install finished, but the check afterwards "
            "failed. Use Revert, or " + STEAM_VERIFY_HINT,
            [f"{s}: {d}" for s, d in issues])
    return {"written": len(writes), "entries": len(writes),
            "paz": sorted(paz_rels)}


def _overlaps(writes: list[PlannedWrite]) -> list[str]:
    out = []
    by_paz: dict[str, list[PlannedWrite]] = {}
    for w in writes:
        by_paz.setdefault(w.paz_rel, []).append(w)
    for rel, ws in by_paz.items():
        ws.sort(key=lambda w: w.offset)
        for a, b in itertools.pairwise(ws):
            if a.offset + a.comp_size > b.offset:
                out.append(f"{a.label} and {b.label} share bytes in {rel}")
    return out


def revert_all(game_dir: Path, cdmods_root: Path,
               snapshot_hash: Callable[[str], str | None] | None = None,
               progress: Callable[[int, str], None] | None = None) -> dict:
    """Restore every journaled range to its original bytes, then check
    each one (and, when a snapshot hash exists, each whole ``.paz``)."""
    game_dir = Path(game_dir)
    notes = recover(game_dir, cdmods_root)
    journal = Journal(cdmods_root)
    data = journal.load()
    if data is None:
        return {"restored": 0, "already_original": 0, "notes": notes,
                "nothing": True}
    check_journal_current(game_dir, journal)
    if _game_running():
        raise InplaceRefused(
            "Crimson Desert is running. Close it, then revert again.")
    entries = data.get("entries", [])
    report = {"restored": 0, "already_original": 0, "foreign": []}
    # Refuse before writing anything if any range isn't ours.
    foreign = [e["label"] for e in entries
               if classify(game_dir, e) == "foreign"]
    if foreign:
        raise InplaceRefused(
            "CDUMM won't revert: some ranges it wrote now hold other bytes "
            "(another tool, or a partial Steam update). " + STEAM_VERIFY_HINT,
            foreign)
    if progress:
        progress(20, f"Restoring {len(entries)} range(s)...")
    data["state"] = REVERTING
    journal.save()
    _restore_entries(game_dir, journal, entries, report)
    bad = [e["label"] for e in entries if classify(game_dir, e) != "original"]
    if bad or report["foreign"]:
        raise InplaceRefused(
            "CDUMM couldn't restore every range. " + STEAM_VERIFY_HINT,
            bad + report["foreign"])
    whole = []
    if snapshot_hash is not None:
        if progress:
            progress(80, "Checking the restored archives...")
        rels = {e["paz"] for e in entries}
        whole = [p for p in _verify_against_snapshot(
            game_dir, rels, snapshot_hash) if "no snapshot hash" not in p]
    journal.clear()
    if whole:
        # Every range is back byte for byte; something else in the file
        # differs from the snapshot. Say so rather than claim vanilla.
        notes.append("Every range CDUMM wrote is restored, but these "
                     "archives still differ from CDUMM's snapshot: "
                     + "; ".join(whole) + ". " + STEAM_VERIFY_HINT)
    report["notes"] = notes
    report["entries"] = len(entries)
    return report


# ── status, for Fix Everything, rescan and post-apply checks ────────


def journal_status(game_dir: Path, cdmods_root: Path) -> dict:
    """Read-only summary: ``{"state", "patched", "original", "foreign"}``.

    ``state`` is ``"clean"`` when there is no journal.
    """
    journal = Journal(cdmods_root)
    try:
        data = journal.load()
    except InplaceRefused as e:
        return {"state": "unreadable", "error": str(e), "patched": 0,
                "original": 0, "foreign": 0, "entries": 0}
    if data is None:
        return {"state": "clean", "patched": 0, "original": 0,
                "foreign": 0, "entries": 0}
    counts = {"patched": 0, "original": 0, "foreign": 0}
    for ent in data.get("entries", []):
        counts[classify(game_dir, ent)] += 1
    return {"state": data.get("state", "?"),
            "entries": len(data.get("entries", [])), **counts}


VERIFY_NOT_DETECTED = "Steam verify not detected"


_PAZ_REL = re.compile(r"^\d{4}/\d{1,4}\.paz$")


def _set_aside_unreadable(game_dir: Path, journal: Journal,
                          err: Exception,
                          snapshot_hash: Callable[[str], str | None] | None
                          ) -> tuple[bool, str, str]:
    """A journal this CDUMM can't read, after the user said they verified
    the game files in Steam.

    Nothing can be written from such a record, so it would otherwise
    block Revert, Apply and Rescan for good. If it still names the
    ``.paz`` files it touched and CDUMM has snapshot hashes for them,
    those files must match the snapshot (the verify really ran); then,
    or when nothing can be checked, the record is moved aside, with its
    saved bytes, to ``CDMods/inplace/unreadable-<time>/`` and Fix
    Everything goes on.
    """
    rels: list[str] = []
    try:
        raw = json.loads(journal.path.read_text(encoding="utf-8"))
        paz = raw.get("paz") if isinstance(raw, dict) else None
        if isinstance(paz, dict):
            rels = sorted(k for k in paz
                          if isinstance(k, str) and _PAZ_REL.match(k))
    except (OSError, ValueError):
        rels = []
    if rels and snapshot_hash is not None:
        try:
            problems = [p for p in _verify_against_snapshot(
                game_dir, rels, snapshot_hash) if "no snapshot hash" not in p]
        except OSError as e:
            problems = [f"the archives it names can't be read ({e})"]
        if problems:
            return False, VERIFY_NOT_DETECTED, (
                "CDUMM can't read its in-place install record, and the "
                "archives it names still differ from CDUMM's snapshot of "
                "the unmodded game (" + "; ".join(problems) + "), so the "
                "Steam verify doesn't seem to have run. CDUMM kept the "
                "record. " + STEAM_VERIFY_HINT)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside = journal.root / f"unreadable-{stamp}"
    n = 1
    while aside.exists():
        n += 1
        aside = journal.root / f"unreadable-{stamp}-{n}"
    try:
        aside.mkdir(parents=True)
        os.replace(journal.path, aside / JOURNAL_NAME)
        if journal.blobs.exists():
            os.replace(journal.blobs, aside / "blobs")
    except OSError as e:
        return False, "In-place install record kept", (
            f"CDUMM can't read its in-place install record and couldn't "
            f"move it aside ({e}). Close CDUMM, move the folder "
            f"{journal.root} somewhere else, and run Fix Everything again.")
    logger.warning("unreadable in-place journal set aside as %s: %s",
                   aside, err)
    return True, "In-place install record set aside", (
        f"CDUMM couldn't read its record of mods installed in place (it "
        f"is damaged, or a newer CDUMM wrote it). You said you verified "
        f"the game files in Steam, so CDUMM moved that record and its "
        f"saved bytes to {aside} and carried on. You can delete that "
        f"folder once the game runs unmodded.")


def clear_after_steam_verify(game_dir: Path, cdmods_root: Path,
                             snapshot_hash: Callable[[str], str | None]
                             | None = None) -> tuple[bool, str, str]:
    """Fix Everything's Steam-verified branch: ``(ok, title, note)``.

    Clears the journal only when the disk proves Steam put the original
    bytes back. Every range is checked whose ``.paz`` is still the same
    vanilla file the journal was written against, which the PAMT's slot
    for it (the whole-file hash and size of the vanilla ``.paz``) and the
    ``.paz`` size say. That holds even when the journal is stale: an
    update that changes only ``meta/0.paver`` or ``meta/0.papgt``, or
    other archives, leaves CDUMM's bytes in the touched ``.paz``, and
    Steam only rewrites the files an update or a verify changes. Only
    the ranges of a ``.paz`` whose slot or size changed are skipped: that
    file was replaced, so its old offsets mean nothing. If any checked
    range doesn't read as original, the verify didn't happen: the journal
    is kept and the reason returned. A journal this version can't read
    goes to :func:`_set_aside_unreadable`.
    """
    journal = Journal(cdmods_root)
    try:
        data = journal.load()
    except InplaceRefused as e:
        return _set_aside_unreadable(game_dir, journal, e, snapshot_hash)
    if data is None:
        return True, "", ""
    stale = False
    try:
        check_journal_current(game_dir, journal)
    except InplaceStale:
        stale = True
    except InplaceBusy as e:
        return False, "Game files busy", str(e)
    entries = data.get("entries", [])
    replaced: set[str] = set()
    if stale:
        for rel, rec in sorted(data.get("paz", {}).items()):
            _resolve_game_rel(game_dir, rel)
            try:
                cur = _paz_state(game_dir, [rel])[rel]
            except FileNotFoundError:
                replaced.add(rel)
                continue
            except (ValueError, struct.error, InplaceRefused):
                replaced.add(rel)
                continue
            except OSError as e:
                return False, "Game files busy", str(
                    InplaceBusy(BUSY_MESSAGE, [f"{rel} ({e})"]))
            if cur["slot"] != rec["slot"] or cur["size"] != rec["size"]:
                replaced.add(rel)
    checked = [e for e in entries if e.get("paz") not in replaced]
    counts = {"patched": 0, "original": 0, "foreign": 0}
    for ent in checked:
        counts[classify(game_dir, ent)] += 1
    left = counts["patched"] + counts["foreign"]
    if left:
        return False, VERIFY_NOT_DETECTED, (
            f"{left} of {len(entries)} range(s) CDUMM wrote in place still "
            f"differ from the game's original bytes, so the Steam verify "
            f"doesn't seem to have run. CDUMM kept its record of them. "
            + STEAM_VERIFY_HINT)
    journal.clear()
    if replaced:
        return True, "In-place install cleared", (
            f"Steam replaced {len(replaced)} archive(s) CDUMM had edited in "
            f"place, and every other range CDUMM wrote reads as the "
            f"original bytes; CDUMM forgot that install.")
    return True, "In-place install cleared", (
        "Steam put back every range CDUMM had edited in place; CDUMM "
        "forgot that install.")


def post_apply_issues(game_dir: Path, cdmods_root: Path
                      ) -> list[tuple[str, str]]:
    """The signed-install counterpart of the PAPGT/PAMT post-apply check:
    the index files are byte-identical to the journal's, every ``.paz``
    keeps its size, and every range holds the bytes CDUMM wrote."""
    journal = Journal(cdmods_root)
    try:
        data = journal.load()
    except InplaceRefused as e:
        return [("in-place", str(e))]
    if data is None:
        return []
    issues: list[tuple[str, str]] = []
    dirs = {k.split("/")[0] for k in data.get("index", {})
            if k.endswith("/0.pamt")}
    now = _index_hashes(game_dir, dirs)
    for rel, sha in sorted(data.get("index", {}).items()):
        if now.get(rel) != sha:
            issues.append(("in-place", f"{rel} changed"))
    for rel, rec in sorted(data.get("paz", {}).items()):
        try:
            size = _resolve_game_rel(game_dir, rel).stat().st_size
        except (OSError, InplaceRefused):
            size = -1
        if size != rec["size"]:
            issues.append(("in-place", f"{rel} changed size"))
    if data.get("state") != APPLIED:
        issues.append(("in-place", f"the install record is {data.get('state')}"))
    for ent in data.get("entries", []):
        cls = classify(game_dir, ent)
        if cls != "patched":
            issues.append((", ".join(ent.get("mods") or []) or "in-place",
                           f"{ent['label']} reads as {cls}"))
    return issues
