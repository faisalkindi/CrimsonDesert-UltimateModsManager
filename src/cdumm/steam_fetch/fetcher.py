"""Fetch named tables of one old game build into the bank.

Per build and OS depot: the depot key; the trimmed file list
(``recipe.<os>.json``, from the manifest the first time); ``meta/
0.paver``, ``meta/0.papgt`` and ``0008/0.pamt`` whole; then only the
chunks of ``0008/<n>.paz`` that cover each wanted table's body and
header entry. Checks, in order: every chunk's size and SHA-1 (its
Steam id), the pamt's own hash and its place in ``0.papgt``, the
build's version stamp, each entry's decompressed size, and the table's
known SHA-256 (the write-policy pin on 2.06+ builds, ``tables_sha256``
in the build table). On 2.06+ every check is a hard one; on older builds
the pamt and version-stamp checks are recorded in ``provenance.json``
instead (their formats there are unmeasured), and the chunk SHA-1s and
sizes still guard the bytes.

Nothing is written until every check of a table passed; files land in
the build's bank folder through ``.staging``. A table that fails its
checks is reported and the build's other tables are still kept.

A banked table records the OS depot and manifest id it came from; it
counts as held only while the build table still names that manifest. A
table fetched from a manifest id the build table no longer names (a
corrected "inferred" id, an edited local row) is deleted, never kept
under the new id.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime
import hashlib
import json
import logging
import os
import struct
import threading
import uuid
import zlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from cdumm.steam_fetch import bank as B
from cdumm.steam_fetch.builds import BuildRow, BuildTable, version_key
from cdumm.steam_fetch.depot import (
    MAX_CHUNK,
    MAX_MANIFEST,
    Chunk,
    FileRecipe,
    Recipe,
    decode_chunk,
    parse_manifest,
)
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.session import DepotSource

logger = logging.getLogger(__name__)

__all__ = ["BuildResult", "Fetcher"]

BODY_EXTS = (".staticinfobody", ".pabgb")
HEADER_EXTS = (".staticinfoheader", ".pabgh")
#: The most one index file or one table may hold, packed or plain. The
#: largest in 2.07.03's 0008 group: a 1 MB index, a 28 MB table
#: (characterinfo).
MAX_FILE = 256 << 20


@dataclass
class BuildResult:
    row: BuildRow
    os_name: str | None = None
    folder: Path | None = None
    fetched: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    error: SteamFetchError | None = None
    tried: list[str] = field(default_factory=list)
    #: ``(os, error)`` for every OS depot that failed, in order.
    errors: list[tuple[str, SteamFetchError]] = field(default_factory=list)
    #: Tables that failed their checks (the others were kept).
    failed: dict[str, SteamFetchError] = field(default_factory=dict)
    #: Banked tables deleted because their manifest id is no longer the
    #: build table's.
    dropped: list[str] = field(default_factory=list)
    chunk_kinds: Counter = field(default_factory=Counter)
    downloaded: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.fetched or self.held)

    def summary(self) -> str:
        v = f"game {self.row.label}"
        others = "".join(
            f" ({_OS_NAMES.get(o, o)} files: {e.message()})"
            for o, e in self.errors if e is not self.error)
        if self.error is not None:
            return f"Couldn't fetch {v}: {self.error.message()}{others}"
        parts = []
        if self.fetched:
            parts.append(f"fetched {', '.join(self.fetched)}")
        if self.held:
            parts.append(f"already had {', '.join(self.held)}")
        if self.missing:
            parts.append(f"it has no {', '.join(self.missing)} table")
        for stem, e in self.failed.items():
            parts.append(f"{stem} didn't check out ({e.detail}), so it "
                         f"wasn't saved")
        if self.dropped:
            parts.append(f"removed {', '.join(self.dropped)} fetched "
                         f"earlier from Steam files CDUMM no longer "
                         f"names for this version")
        via = f" (from the {self.os_name} files)" if self.os_name else ""
        return f"{v}{via}: " + "; ".join(parts)


_OS_NAMES = {"windows": "Windows", "macos": "macOS"}

#: Kinds after which the next OS depot is tried: no access to this one,
#: no request code for its manifest, a layout CDUMM doesn't read, or the
#: content servers not having its files (HTTP 404).
_TRY_NEXT_OS = ("access", "nocode", "layout", "chunk")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _cdumm_version() -> str:
    try:
        from cdumm import __version__
        return str(__version__)
    except Exception:  # noqa: BLE001 - a version label only
        return "?"


class Fetcher:
    """One batch of fetches through one signed-in ``src``."""

    def __init__(self, src: DepotSource, table: BuildTable, bank: Path, *,
                 cancel: threading.Event | None = None, progress=None,
                 workers: int = 4, policies=None):
        self.src = src
        self.table = table
        self.bank = Path(bank)
        self.cancel = cancel or threading.Event()
        self.progress = progress or (lambda text, done, total: None)
        self.workers = workers
        self._policies = policies
        self._plain: dict[str, bytes] = {}
        self._kinds: Counter = Counter()
        self._lock = threading.Lock()

    # -- helpers -------------------------------------------------------------

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise SteamFetchError("cancelled")

    def _policies_for(self, row: BuildRow) -> list:
        if self._policies is None:
            try:
                from cdumm.engine import format3_206 as F
                self._policies = F.load_policies()
            except Exception:
                logger.warning("write policies didn't load", exc_info=True)
                self._policies = []
        return [p for p in self._policies if version_key(p.game) == row.key]

    def _chunk(self, depot: int, key: bytes, c: Chunk, what: str) -> bytes:
        with self._lock:
            got = self._plain.get(c.sha)
        if got is not None:
            return got
        cdn = self.src.cdn()
        last: SteamFetchError | None = None
        for _ in range(3):
            self._check_cancel()
            raw = cdn.get(f"depot/{depot}/chunk/{c.sha}", what,
                          limit=min(c.cb_compressed or MAX_CHUNK, MAX_CHUNK))
            try:
                plain, kind = decode_chunk(raw, key, c)
            except SteamFetchError as exc:
                if exc.kind == "decoder":
                    raise
                last = exc
                logger.warning("chunk %s of %s failed a check (%s); "
                               "fetching it again", c.sha, what, exc.detail)
                continue
            with self._lock:
                self._plain[c.sha] = plain
                self._kinds[kind] += 1
            return plain
        raise last or SteamFetchError("chunk", what)

    def _read(self, depot: int, key: bytes, f: FileRecipe, start: int,
              end: int, what: str) -> bytes:
        if end - start > MAX_FILE:
            raise SteamFetchError("verify", f"{what} is listed with "
                                  f"{end - start} bytes")
        cs = f.chunks_for(start, end)
        if not cs:
            return b""
        if len(cs) == 1:
            parts = [self._chunk(depot, key, cs[0], what)]
        else:
            with cf.ThreadPoolExecutor(self.workers) as ex:
                parts = list(ex.map(
                    lambda c: self._chunk(depot, key, c, what), cs))
        data = b"".join(parts)
        base = cs[0].offset
        return data[start - base:end - base]

    # -- one build -------------------------------------------------------------

    def fetch(self, row: BuildRow, stems: list[str],
              os_order: list[str]) -> BuildResult:
        """``stems`` of ``row`` into its bank folder, from the first OS
        depot in ``os_order`` that has a manifest id and grants access."""
        res = BuildResult(row)
        with self._lock:
            # chunks are kept for one build only: memory stays bounded by
            # what one build's tables need
            self._plain.clear()
        oses = [o for o in os_order if o in row.manifests]
        if not oses:
            res.error = SteamFetchError("noid", f"game {row.version}")
            return res
        try:
            before = self.src.cdn().bytes
        except SteamFetchError as exc:
            res.error = exc
            return res
        for os_name in oses:
            res.tried.append(os_name)
            try:
                self._fetch_os(row, sorted(set(stems)), os_name, res)
                res.os_name = os_name
                res.error = None
                break
            except SteamFetchError as exc:
                res.error = exc
                res.errors.append((os_name, exc))
                logger.warning("game %s from the %s depot: %s", row.label,
                               os_name, exc.message())
                if exc.kind not in _TRY_NEXT_OS:
                    break
        try:
            res.downloaded = self.src.cdn().bytes - before
        except SteamFetchError:
            pass
        with self._lock:
            res.chunk_kinds = Counter(self._kinds)
        B.tidy(self.bank)
        return res

    def _recipe(self, row: BuildRow, os_name: str, depot: int, gid: int,
                key: bytes, folder: Path) -> tuple[Recipe, bool]:
        rp = folder / f"recipe.{os_name}.json"
        if rp.is_file():
            try:
                r = Recipe.from_json(rp.read_text(encoding="utf-8"))
                if (r.depot, r.gid) == (depot, gid):
                    return r, False
            except (ValueError, KeyError, OSError):
                logger.info("%s doesn't read; fetching the file list again",
                            rp)
        self.progress(f"Getting game {row.label}'s file list…", 0, 0)
        code = self.src.manifest_code(depot, gid)
        self._check_cancel()
        raw = self.src.cdn().get(f"depot/{depot}/manifest/{gid}/5/{code}",
                                 f"game {row.label}'s file list",
                                 limit=MAX_MANIFEST)
        man = parse_manifest(raw, key)
        if man.gid and man.gid != gid:
            raise SteamFetchError("verify", f"Steam sent manifest {man.gid}, "
                                  f"not {gid}")
        if man.depot and man.depot != depot:
            raise SteamFetchError("verify", f"Steam sent a manifest of depot "
                                  f"{man.depot}, not {depot}")
        r = Recipe.from_manifest(man)
        r.depot, r.gid = depot, gid
        return r, True

    def _fetch_os(self, row: BuildRow, stems: list[str], os_name: str,
                  res: BuildResult) -> None:
        depot = self.table.depots[os_name]
        gid = row.manifests[os_name]
        folder = self.bank / row.folder
        what = f"game {row.label}"
        # stale tables go first, even when this fetch then fails
        prov = B.provenance(folder)
        tables = prov.setdefault("tables", {})
        absent = prov.setdefault("absent", {})
        absent_before = json.dumps(absent, sort_keys=True)
        res.dropped = self._drop_stale(row, folder, tables)
        self.progress(f"Getting the key for game {row.label}…", 0, 0)
        key = self.src.depot_key(depot)
        self._check_cancel()
        recipe, new_recipe = self._recipe(row, os_name, depot, gid, key,
                                          folder)
        osp = prov.setdefault("builds", {}).setdefault(os_name, {})
        files: dict[str, bytes] = {}
        if new_recipe:
            files[f"recipe.{os_name}.json"] = recipe.to_json().encode()
        # the index
        pamt_path = folder / f"0.{os_name}.pamt"
        if pamt_path.is_file() and not new_recipe \
                and osp.get("pamt_sha256") == _sha(pamt_path.read_bytes()):
            pamt = pamt_path.read_bytes()
        else:
            self.progress(f"Checking game {row.label}'s index…", 0, 0)
            pamt = self._whole(depot, key, recipe, "0008/0.pamt", what)
            paver = self._whole(depot, key, recipe, "meta/0.paver", what)
            papgt = self._whole(depot, key, recipe, "meta/0.papgt", what)
            osp.update(self._check_index(row, pamt, paver, papgt))
            osp.update({"depot": depot, "manifest": str(gid),
                        "fetched_at": _now(), "pamt_sha256": _sha(pamt)})
            files[f"0.{os_name}.pamt"] = pamt
        entries = self._entries(pamt)
        # the tables
        wanted = [s for s in stems
                  if not B.holds(row, folder, s, tables)]
        res.held = [s for s in stems if s not in wanted]
        for i, stem in enumerate(wanted):
            self._check_cancel()
            self.progress(f"Downloading game {row.label}'s {stem} "
                          f"({i + 1} of {len(wanted)})…", i, len(wanted))
            try:
                got = self._table(row, os_name, depot, key, recipe, entries,
                                  stem, what)
            except SteamFetchError as exc:
                if exc.kind != "verify":
                    raise
                logger.warning("game %s: %s failed a check: %s", row.label,
                               stem, exc.detail)
                res.failed[stem] = exc
                continue
            if got is None:
                res.missing.append(stem)
                absent[stem] = {"os": os_name, "manifest": str(gid)}
                continue
            absent.pop(stem, None)
            body, header, info = got
            info["manifest"] = str(gid)
            files[f"{stem}.pabgb.zlib"] = zlib.compress(body, 9)
            files[f"{stem}.pabgh.zlib"] = zlib.compress(header, 9)
            tables[stem] = info
            res.fetched.append(stem)
        res.dropped = [s for s in res.dropped if s not in res.fetched]
        if res.failed and not res.fetched and not res.held:
            raise next(iter(res.failed.values()))
        if not res.fetched and not new_recipe and not res.dropped \
                and json.dumps(absent, sort_keys=True) == absent_before \
                and f"0.{os_name}.pamt" not in files:
            res.folder = folder
            return
        prov.update({
            "format": "cdumm-steam-provenance/1", "version": row.version,
            "label": row.label, "buildids": list(row.buildids),
            "app": self.table.app, "cdumm_version": _cdumm_version()})
        files["provenance.json"] = json.dumps(prov, indent=1).encode()
        files["build.txt"] = (row.label + "\n").encode()
        self._write(folder, files)
        res.folder = folder

    # -- pieces ----------------------------------------------------------------

    def _whole(self, depot: int, key: bytes, recipe: Recipe, rel: str,
               what: str) -> bytes:
        f = recipe.file(rel)
        return self._read(depot, key, f, 0, f.size, f"{what}: {rel}")

    def _check_index(self, row: BuildRow, pamt: bytes, paver: bytes,
                     papgt: bytes) -> dict:
        from cdumm.archive.hashlittle import compute_pamt_hash
        from cdumm.engine.runtime_apply import paver_version
        out: dict = {"paver": paver[:6].hex()}
        ok = len(pamt) >= 12 and struct.unpack_from("<I", pamt, 0)[0] \
            == compute_pamt_hash(pamt)
        in_papgt = ok and struct.pack("<I", compute_pamt_hash(pamt)) in papgt
        out["pamt_check"] = "passed" if ok and in_papgt else "failed"
        if out["pamt_check"] != "passed" and row.is_206:
            raise SteamFetchError("verify", "the 0008 index failed its "
                                  "checksum")
        if row.paver:
            if paver[:6].hex() != row.paver.lower():
                raise SteamFetchError("verify", f"its version stamp reads "
                                      f"{paver[:6].hex()}, not {row.paver}")
            out["paver_check"] = "passed"
        elif row.is_206:
            v = paver_version(paver[:6].hex())
            if v is None or tuple(v) != row.key:
                raise SteamFetchError("verify", "its version stamp names "
                                      "another version")
            out["paver_check"] = "passed"
        else:
            v = paver_version(paver[:6].hex())
            out["paver_check"] = ("passed" if v is not None
                                  and tuple(v) == row.key else "unknown")
        return out

    def _entries(self, pamt: bytes) -> list:
        from cdumm.archive.paz_parse import parse_pamt
        st = B.staging_dir(self.bank)
        st.mkdir(parents=True, exist_ok=True)
        tmp = st / f"pamt-{uuid.uuid4().hex}" / "0.pamt"
        tmp.parent.mkdir()
        try:
            tmp.write_bytes(pamt)
            try:
                return list(parse_pamt(str(tmp), paz_dir=str(tmp.parent),
                                       full_paths=True))
            except ValueError:
                raise SteamFetchError("verify", "the 0008 index doesn't "
                                      "read") from None
        finally:
            try:
                tmp.unlink()
                tmp.parent.rmdir()
            except OSError:
                pass

    def _drop_stale(self, row: BuildRow, folder: Path,
                    tables: dict) -> list[str]:
        """Delete banked tables whose manifest id ``row`` no longer names
        (and their provenance entries); their stems."""
        out = []
        for stem in sorted(tables):
            if B.current(row, tables[stem]):
                continue
            for x in ("pabgb", "pabgh"):
                for name in (f"{stem}.{x}", f"{stem}.{x}.zlib"):
                    try:
                        (folder / name).unlink()
                    except FileNotFoundError:
                        pass
            del tables[stem]
            out.append(stem)
            logger.warning("game %s: deleted the banked %s: it came from "
                           "Steam files CDUMM no longer names for this "
                           "version", row.label, stem)
        return out

    def _table(self, row: BuildRow, os_name: str, depot: int, key: bytes,
               recipe: Recipe, entries: list, stem: str, what: str):
        from cdumm.engine.json_patch_handler import decompress_entry
        pick: dict[str, object] = {}
        for e in entries:
            fn = e.path.rsplit("/", 1)[-1].lower()
            for exts, k in ((BODY_EXTS, "b"), (HEADER_EXTS, "h")):
                if k not in pick and any(fn == stem + x for x in exts):
                    pick[k] = e
        if "b" not in pick or "h" not in pick:
            return None
        out = {}
        for k in ("b", "h"):
            e = pick[k]
            if e.orig_size > MAX_FILE:
                raise SteamFetchError("verify", f"{stem} is listed with "
                                      f"{e.orig_size} bytes")
            f = recipe.file(f"0008/{e.paz_index}.paz")
            raw = self._read(depot, key, f, e.offset, e.offset + e.comp_size,
                             f"{what}: {stem}")
            try:
                data = decompress_entry(raw, e)
            except Exception:  # noqa: BLE001 - a version label only
                raise SteamFetchError("verify", f"{stem} didn't "
                                      f"decompress") from None
            if len(data) != e.orig_size:
                raise SteamFetchError("verify", f"{stem} decompressed to "
                                      f"{len(data)} bytes, not "
                                      f"{e.orig_size}")
            out[k] = data
        body, header = out["b"], out["h"]
        info = {"os": os_name, "pabgb_sha256": _sha(body),
                "pabgh_sha256": _sha(header)}
        known = []
        for p in self._policies_for(row):
            pin = p.tables.get(stem)
            if pin is not None:
                known.append((f"write policy {p.game}", pin.pabgb_sha256,
                              pin.pabgh_sha256))
        th = row.tables_sha256.get(stem)
        if th:
            known.append(("CDUMM's build table", th.get("pabgb"),
                          th.get("pabgh")))
        for who, b, h in known:
            if (b and b != info["pabgb_sha256"]) or \
                    (h and h != info["pabgh_sha256"]):
                raise SteamFetchError("verify", f"{stem} doesn't match "
                                      f"{who}")
        info["verified"] = ("known sha256" if known else "chunk sha1 + index")
        try:
            from cdumm.engine.source_bank import SourceTable
            info["frames"] = SourceTable(row.label, stem, body,
                                         header).frame() is not None
        except Exception:  # noqa: BLE001 - a version label only
            info["frames"] = False
        return body, header, info

    def _write(self, folder: Path, files: dict[str, bytes]) -> None:
        st = B.staging_dir(self.bank) / f"{folder.name}-{uuid.uuid4().hex}"
        st.mkdir(parents=True)
        try:
            for name, data in files.items():
                (st / name).write_bytes(data)
            self._check_cancel()
            B.move_into(st, folder)
        finally:
            if st.exists():
                import shutil
                shutil.rmtree(st, ignore_errors=True)
        try:
            os.rmdir(B.staging_dir(self.bank))
        except OSError:
            pass


def fetch_plan(src: DepotSource, table: BuildTable, bank: Path, plan,
               os_order: list[str], *, cancel: threading.Event | None = None,
               progress=None) -> list[BuildResult]:
    """Every build of ``plan`` (``plan.make_plan``) through one session.
    A failed build is reported and the rest go on."""
    B.clean_staging(Path(bank))
    f = Fetcher(src, table, bank, cancel=cancel, progress=progress)
    out = []
    for b in plan.builds:
        if f.cancel.is_set():
            r = BuildResult(b.row, error=SteamFetchError("cancelled"))
        else:
            try:
                r = f.fetch(b.row, sorted(b.stems), os_order)
            except OSError as exc:
                # disk full, no permission, ...: this build is lost, the
                # builds already banked stay reported
                logger.warning("Steam fetch: game %s couldn't be saved: %s",
                               b.row.label, type(exc).__name__)
                r = BuildResult(b.row, error=SteamFetchError(
                    "disk", f"{type(exc).__name__}"
                    + (f" {exc.errno}" if exc.errno is not None else "")))
                B.clean_staging(Path(bank))
            except Exception as exc:
                # a bug or an answer CDUMM didn't foresee costs this build
                # only
                logger.warning("Steam fetch: game %s failed", b.row.label,
                               exc_info=True)
                r = BuildResult(b.row, error=SteamFetchError(
                    "failed", type(exc).__name__))
                B.clean_staging(Path(bank))
        out.append(r)
        logger.info("Steam fetch: %s", r.summary())
    B.tidy(Path(bank))
    return out
