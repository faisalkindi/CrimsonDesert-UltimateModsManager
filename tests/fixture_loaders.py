"""Shared loaders for committed binary fixtures.

Audit finding C7 (2026-06-10): the byte-writer proof tests were gated
on machine-local paths (Temp extracts, gitignored issue_repro), so
the suite was green in CI while the round-trip proofs for the archive
writers never executed anywhere. The CD 1.10 vanilla extracts now
live zlib-compressed in tests/fixtures/vanilla110/ (10:1 on these
tables); the gitignored issue_repro copy is the fallback for files
not yet committed.
"""
from __future__ import annotations

import struct
import zlib
from functools import lru_cache
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parent


@lru_cache(maxsize=8)
def load_vanilla110(name: str) -> bytes:
    """Load a CD 1.10 vanilla extract (e.g. "iteminfo.pabgb").

    Raises FileNotFoundError when neither the committed compressed
    fixture nor the issue_repro fallback has the file.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla110" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    loose = _REPO_ROOT / "issue_repro" / "182" / "vanilla110" / name
    if loose.exists():
        return loose.read_bytes()
    raise FileNotFoundError(
        f"vanilla110 fixture {name!r} absent from tests/fixtures and "
        f"issue_repro")


def has_vanilla110(name: str) -> bool:
    try:
        load_vanilla110(name)
        return True
    except FileNotFoundError:
        return False


@lru_cache(maxsize=8)
def load_vanilla113(name: str) -> bytes:
    """Load a CD 1.13 vanilla extract (e.g. "iteminfo.pabgb").

    Same idea as :func:`load_vanilla110`, for the version the game
    actually ships. Needed because 1.13 restructured iteminfo's
    equipment records (SubItem tag 17 + _enchantDataList), so the 1.10
    fixture cannot exercise that code at all.

    This is finding C7 all over again, which is why it now has a
    committed fixture rather than an env var. The 1.13 tests were
    reading ``CDUMM_VANILLA_ITEMINFO_DIR`` or a ``tests/fixtures/iteminfo/``
    directory that has never existed in this repo -- so they skipped
    silently, in CI and on a fresh clone, and the strongest assertions in
    the suite (0 opaque records, the enchant-tier oracle, byte-exact
    re-serialization) guarded nothing. A test that can only run on one
    developer's machine is a test that does not exist.

    Compresses ~10:1 like the 1.10 tables (5.8 MB -> 549 KB).
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla113" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla113 fixture {name!r} absent from tests/fixtures")


def has_vanilla113(name: str) -> bool:
    try:
        load_vanilla113(name)
        return True
    except FileNotFoundError:
        return False


@lru_cache(maxsize=8)
def load_vanilla115(name: str) -> bytes:
    """Load a CD 1.15.00 vanilla extract (e.g. "equipslotinfo.pabgb").

    Same contract as :func:`load_vanilla110` / :func:`load_vanilla113`.
    Added for equipslotinfo, whose opaque per-record block shrank from
    66 bytes (1.10) to 63 -- a change no committed fixture could show,
    because ``tests/test_equipslotinfo_writer.py`` pointed at the
    gitignored ``issue_repro/190/`` copy and so all four of its tests
    skipped in CI and on every fresh clone. Finding C7 again, and again
    the fix is to commit the bytes: these two tables are 1.7 KB
    compressed.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla115" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla115 fixture {name!r} absent from tests/fixtures")


def load_vanilla116(name: str) -> bytes:
    """Load a CD 1.16.00 vanilla extract (e.g. "iteminfo.pabgb").

    Same contract as :func:`load_vanilla113` / :func:`load_vanilla115`.
    Added for iteminfo, whose record layout changed again in 1.16: every
    pre-1.16 layout round-trips 0 of 6,581 records, so field-level item
    mods were refused outright until the cd116 layout landed.

    Committing the bytes is what makes the cd116 layout testable at all.
    The bug that shipped in review -- a 10-byte block placed after
    ``max_endurance`` instead of before ``respawn_time_seconds`` -- is
    invisible to a round-trip, because both placements consume the same
    12 bytes and re-serialize identically. Only comparing decoded VALUES
    against 1.13 exposes it, and that needs both tables present.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla116" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla116 fixture {name!r} absent from tests/fixtures")


def has_vanilla116(name: str) -> bool:
    try:
        load_vanilla116(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla1161(name: str) -> bytes:
    """Load a CD 1.16.1 vanilla extract (the 15 August 2026 patch).

    Added for storeinfo (GitHub #365). That patch is the first storeinfo
    change that did not move a field ahead of the const tripwire: the
    four bytes came out of the opaque ``vgap`` interior instead, 71 -> 67,
    so the record shrank while everything up to the const stayed put.

    Both this and the vanilla116 extract have to be present to test it.
    The 1.16 table needs vgap 71 and this one needs 67, and each decodes
    0 not-found under its own layout and hundreds under the other's, so
    one table alone cannot show that detection picks correctly.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla1161" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla1161 fixture {name!r} absent from tests/fixtures")


def has_vanilla1161(name: str) -> bool:
    try:
        load_vanilla1161(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla_b24773079(name: str) -> bytes:
    """Load a vanilla extract from Steam buildid 24773079.

    Added for iteminfo's PrefabData: each ``prefab_data_list`` element
    grew one u32 (``unk_prefab_hash``, see
    ``_read_PrefabData_CD116b``), which the committed vanilla116 fixture
    predates. Named by Steam buildid rather than a game version string
    because, unlike storeinfo's CD 1.16.1 fixture, no in-app version
    label for this build was available to cite with the same
    confidence -- the buildid is machine-checkable instead of guessed.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla_b24773079" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla_b24773079 fixture {name!r} absent from tests/fixtures")


def has_vanilla_b24773079(name: str) -> bool:
    try:
        load_vanilla_b24773079(name)
        return True
    except FileNotFoundError:
        return False

def load_vanilla_b24934353(name: str) -> bytes:
    """Load a CD 2.0 (buildid 24934353, 26 Aug 2026) vanilla extract.

    Added for iteminfo (GitHub #377): 2.0 inserted a u16 pair before
    ``repair_data_list`` and renumbered the SubItem None tag 17 -> 18,
    so every pre-2.0 layout decodes 0 of its 6,810 records. Committing
    the bytes is what lets CI hold the cd20 layout to exact tiling, and
    lets the next drift be diffed against a known-good build the way
    this one was diffed against b24773079.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla_b24934353" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla_b24934353 fixture {name!r} absent from tests/fixtures")


def has_vanilla_b24934353(name: str) -> bool:
    try:
        load_vanilla_b24934353(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla_b24994088(name: str) -> bytes:
    """Load a CD 2.00.01 (buildid 24994088, 29 Aug 2026) vanilla extract.

    npcinfo + storeinfo were captured for GitHub #393 (donr484's Dye
    Hard and Greylight Special): the npcinfo dye-list layout and the
    storeinfo exchange-item field are held to these bytes.
    dyecolorgroupinfo was captured for AerowynX's Expanded Vendor
    Inventory Rebuilt V3 Dye Addon (#191): its colour list layout.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla_b24994088" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla_b24994088 fixture {name!r} absent from tests/fixtures")


def has_vanilla_b24994088(name: str) -> bool:
    try:
        load_vanilla_b24994088(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla_b25116796(name: str) -> bytes:
    """Load a vanilla extract from Steam buildid 25116796 (4 Sep 2026).

    The update that renamed every table to ``.staticinfoheader`` /
    ``.staticinfobody`` also changed the storeinfo stock record: 8 zero
    bytes appeared between ``sub_data`` and the ``effect_list`` count,
    with nothing ahead of them moving. Every pre-existing layout reads
    at most 17 of the 436 entries, so the writer refused 16 of the 17
    stores in donr484's "Shop Smart. Shop H-Mart".

    Named by buildid, not by a version string: this build's
    bin64/CrimsonDesert.exe still reports 1.0.0.2760, so there is no
    in-app label to cite (same reasoning as ``load_vanilla_b24773079``).
    Extracted from ``gamedata/storeinfo.staticinfo*`` but stored under
    the logical ``.pabgb`` / ``.pabgh`` names the codebase uses
    throughout (see ``cdumm.archive.table_ext``).
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla_b25116796" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla_b25116796 fixture {name!r} absent from tests/fixtures")


def has_vanilla_b25116796(name: str) -> bool:
    try:
        load_vanilla_b25116796(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla20408(name: str) -> bytes:
    """Load a game 2.04.08 extract (``meta/0.paver`` 2.4.8.1).

    The first committed tables of game 2.04, where every record opens
    name first. Each is byte-identical to the bytes its layout in
    ``schemas/layouts/2.04.08.json`` was proven on: the build file
    records both files' sha256. Base game only, nothing from the DLC.
    Named by the version in ``0.paver``: the folder the tables were
    copied from has no Steam buildid to go by.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla20408" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla20408 fixture {name!r} absent from tests/fixtures")


def has_vanilla20408(name: str) -> bool:
    try:
        load_vanilla20408(name)
        return True
    except FileNotFoundError:
        return False


def load_vanilla_b26949954(name: str) -> bytes:
    """Load a game 2.06 extract (Steam buildid 26949954, ``meta/0.paver``
    2.6.0.1, 26 Nov 2026).

    The first committed tables framed the 2.06 way: the .pabgh lists each
    record's key, name, offset and size, and each record opens with its
    key and a u32 (``record_header.KEY_ORDINAL``). Base game only, read
    with ``v2_to_format3._load_vanilla_table``, the loader every writer
    uses, and stored under the logical ``.pabgb`` / ``.pabgh`` names.
    """
    packed = _TESTS_DIR / "fixtures" / "vanilla_b26949954" / (name + ".zlib")
    if packed.exists():
        return zlib.decompress(packed.read_bytes())
    raise FileNotFoundError(
        f"vanilla_b26949954 fixture {name!r} absent from tests/fixtures")


def has_vanilla115(name: str) -> bool:
    try:
        load_vanilla115(name)
        return True
    except FileNotFoundError:
        return False


class _FixtureHandle110:
    """Same handle, over the CD 1.10 fixtures.

    Which era a test wants is not cosmetic. The iteminfo writer/parser
    tests were pinned against Faisal's extract from the 2026-04-29 patch
    (records grew 10 bytes) and assert against *that* layout, so they
    belong on vanilla110. Pointing them at the 1.13 table makes the
    parser desync -- it doesn't just fail, it spins -- which is a fair
    demonstration of why "just make it not skip" isn't the same as
    "make it test the right thing".
    """

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def exists(self) -> bool:
        return has_vanilla110(self._name)

    def read_bytes(self) -> bytes:
        return load_vanilla110(self._name)

    def with_suffix(self, suffix: str) -> "_FixtureHandle110":
        stem = self._name.rsplit(".", 1)[0]
        return _FixtureHandle110(stem + suffix)

    @property
    def name(self) -> str:
        return self._name

    def __fspath__(self) -> str:
        return self._name

    def __repr__(self) -> str:
        return f"<vanilla110 fixture {self._name!r}>"


def vanilla110_file(name: str) -> _FixtureHandle110:
    """A Path-like handle onto a committed CD 1.10 fixture."""
    return _FixtureHandle110(name)


class _FixtureHandle:
    """A committed fixture that quacks like the ``Path`` it replaces.

    Finding C7 was fixed for *some* tests but not all: 16 test modules
    still pointed at ``C:\\Users\\faisa\\AppData\\Local\\Temp\\...`` and
    ``C:\\Users\\faisa\\Downloads\\...`` -- one maintainer's machine. Those
    tests could not run in CI, could not run on a fresh clone, and could
    not run for any contributor. They were not "tests that need a game
    install"; they were tests that had quietly stopped existing.

    They all consumed the path the same way (``.exists()``,
    ``.read_bytes()``, occasionally ``.with_suffix()``), so exposing that
    tiny surface over the committed fixture turns each of those modules
    into a one-line change instead of a rewrite -- and, more importantly,
    makes the skip conditions evaluate to "present" so the assertions
    finally execute.
    """

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def exists(self) -> bool:
        return has_vanilla113(self._name)

    def read_bytes(self) -> bytes:
        return load_vanilla113(self._name)

    def with_suffix(self, suffix: str) -> "_FixtureHandle":
        stem = self._name.rsplit(".", 1)[0]
        return _FixtureHandle(stem + suffix)

    @property
    def name(self) -> str:
        return self._name

    def __fspath__(self) -> str:            # so os.fspath()/str() stay sane
        return self._name

    def __repr__(self) -> str:
        return f"<vanilla113 fixture {self._name!r}>"


def vanilla113_file(name: str) -> _FixtureHandle:
    """A Path-like handle onto a committed CD 1.13 fixture.

    Use this instead of hardcoding an absolute path to a game extract.
    """
    return _FixtureHandle(name)


def real_mod_fixture(relpath: str) -> Path:
    """Locate a real third-party mod file used as a test fixture.

    These are other people's mods from Nexus, so they are deliberately
    NOT committed -- that would be redistributing someone else's work.
    But they must not be pinned to one maintainer's Downloads folder
    either: four tests hardcoded ``C:/Users/faisa/Downloads/Compressed/``
    and therefore skipped for literally every other human and every CI
    run, while looking like they were covering the real-mod import path.

    Resolution order:
      1. ``$CDUMM_MOD_FIXTURES/<relpath>``
      2. ``tests/fixtures/mods/<relpath>``  (gitignored; drop files here)

    Returns the resolved Path (which may not exist -- callers skip on
    ``.exists()``, and the skip reason should say how to enable it).
    """
    import os
    env = os.environ.get("CDUMM_MOD_FIXTURES")
    if env:
        p = Path(env) / relpath
        if p.exists():
            return p
    return _TESTS_DIR / "fixtures" / "mods" / relpath


MOD_FIXTURE_HOWTO = (
    "real third-party mod fixture not present -- drop it in "
    "tests/fixtures/mods/ or set $CDUMM_MOD_FIXTURES (these mods are not "
    "committed: they're other authors' work)"
)


def to_name_first(body: bytes, header: bytes, table: str) -> bytes:
    """The game 2.04 shape of a committed pre-2.04 table (#458).

    Up to 2.03 every .pabgb record opens ``[key][u32 name_len][name]``;
    2.04 writes ``[u32 name_len][name][key]`` and changes nothing after
    them. No 2.04 table can be committed, so a test builds one from a
    fixture by swapping the two fields in every record -- which is
    exactly, and only, what 2.04 changed. The copy is the same size and
    uses the fixture's own .pabgh unchanged.
    """
    # Imported here so that loading a fixture never imports cdumm.
    from cdumm.semantic.parser import parse_pabgh_index
    from cdumm.semantic.record_header import KEY_FIRST, read_header

    ks, offs = parse_pabgh_index(header, table)
    ents = sorted(offs.items(), key=lambda kv: kv[1])
    out = bytearray(body)
    for i, (key, off) in enumerate(ents):
        end = ents[i + 1][1] if i + 1 < len(ents) else len(body)
        got = read_header(body, off, ks, KEY_FIRST)
        assert got is not None and got[0] == key, (table, off)
        _k, name, hdr_end = got
        assert hdr_end <= end
        out[off:hdr_end] = (struct.pack("<I", len(name)) + name
                            + key.to_bytes(ks if ks > 0 else 4, "little"))
    assert len(out) == len(body)
    return bytes(out)


def to_key_ordinal(body: bytes, header: bytes, table: str,
                   count_width: int | None = None) -> tuple[bytes, bytes]:
    """The game 2.06 shape of a committed pre-2.06 table: ``(body, header)``.

    2.06 takes each record's name out of the record and into the .pabgh,
    writes a u32 (the record's position in offset order, on base tables)
    after the key, and lists every record's offset and size::

        .pabgh  [count][key][u32 name_len][name][u32 offset][u32 size] ...
        .pabgb  [key][u32 ordinal] + the bytes that followed the name

    That is all 2.06 changed in the framing: the same mapping turned the
    other way gives 42 of the 135 2.06 tables back their 2.04.08 bytes,
    sha256 for sha256. A name-first (2.04) fixture converts the same way.
    The header keeps the fixture's own key order. ``count_width`` is the
    width of the count (1, 2 or 4); by default 2, or 4 when the count
    doesn't fit in 2.
    """
    from cdumm.semantic.parser import parse_pabgh_index
    from cdumm.semantic.record_header import (
        KEY_FIRST,
        NAME_FIRST,
        read_header,
        table_header_order,
    )

    ks, offs = parse_pabgh_index(header, table)
    order = table_header_order(body, offs, ks)
    assert order in (KEY_FIRST, NAME_FIRST), (table, order)
    kw = ks if ks > 0 else 4
    ents = sorted(offs.items(), key=lambda kv: kv[1])
    new_body = bytearray()
    placed: dict[int, tuple[bytes, int, int]] = {}
    for i, (key, off) in enumerate(ents):
        end = ents[i + 1][1] if i + 1 < len(ents) else len(body)
        got = read_header(body, off, ks, order)
        assert got is not None and got[0] == key, (table, off)
        _k, name, hdr_end = got
        rec = (key.to_bytes(kw, "little") + struct.pack("<I", i)
               + body[hdr_end:end])
        placed[key] = (name, len(new_body), len(rec))
        new_body += rec
    if count_width is None:
        count_width = 2 if len(offs) < 0x10000 else 4
    new_header = bytearray(len(offs).to_bytes(count_width, "little"))
    for key in offs:                         # the fixture's own key order
        name, off, size = placed[key]
        new_header += (key.to_bytes(kw, "little") + struct.pack("<I", len(name))
                       + name + struct.pack("<II", off, size))
    return bytes(new_body), bytes(new_header)
