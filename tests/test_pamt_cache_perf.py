"""GitHub #61 (Loe-Aner, 2026-05-02): Apply stalls 3 minutes at
0010/0.paz with P3rdpc Mod V 3.5 (97k deltas / 130MB), watchdog
kills at 180s.

Root cause: _get_vanilla_entry_content() re-parses the entire PAMT
from disk on every call. The overlay dedup phase calls this once
per unique (pamt_dir, entry_path) group — for P3rdpc that's
hundreds of calls × ~2ms per parse = O(n²) blow-up.

Fix: cache parse_pamt results keyed by PAMT path within an apply
run. O(n) → O(1) per dir after first parse.
"""
from __future__ import annotations
from pathlib import Path

import pytest


def _make_fake_pamt(dir_path: Path, num_entries: int = 5) -> None:
    """Drop a minimal PAMT file. parse_pamt is stubbed so contents
    don't matter — only the path lookup needs to succeed."""
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "0.pamt").write_bytes(b"\x00" * 256)


def test_get_vanilla_entry_content_caches_pamt_parse(tmp_path: Path):
    """Repeated calls for the same pamt_dir must hit a cache instead
    of re-parsing the PAMT on every call. With 500+ overlay groups
    in a single dir (P3rdpc case), the un-cached path is O(n²)."""
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.archive.paz_parse import PazEntry
    from cdumm.engine import apply_engine as ae_mod

    vanilla_dir = tmp_path / "vanilla"
    game_dir = tmp_path / "game"
    _make_fake_pamt(vanilla_dir / "0010")
    (vanilla_dir / "0010" / "0.paz").write_bytes(bytes(10))

    worker = ApplyWorker.__new__(ApplyWorker)
    worker._vanilla_dir = vanilla_dir
    worker._game_dir = game_dir

    # Stub parse_pamt with a counter. Returns one entry whose
    # _extract_from_paz call is also stubbed to a fixed payload.
    parse_calls = {"count": 0}
    fake_entries = [PazEntry(
        path="gamedata/x.pabgb",
        paz_file=str(vanilla_dir / "0010" / "0.paz"),
        offset=0, comp_size=10, orig_size=10, flags=0, paz_index=0,
    )]

    def _fake_parse(pamt_path, paz_dir):
        parse_calls["count"] += 1
        return fake_entries

    def _fake_extract(entry, paz_path=None):
        return b"VANILLA_BODY"

    import cdumm.archive.paz_parse as pp_mod
    import cdumm.engine.json_patch_handler as jph_mod
    monkey_orig_parse = pp_mod.parse_pamt
    monkey_orig_extract = jph_mod._extract_from_paz
    pp_mod.parse_pamt = _fake_parse
    jph_mod._extract_from_paz = _fake_extract

    try:
        # Simulate 500 overlay-dedup lookups for the same pamt_dir
        # (the P3rdpc pattern: many entries inside 0010/0.paz).
        for i in range(500):
            body = worker._get_vanilla_entry_content(
                "0010/0.paz", "gamedata/x.pabgb")
            assert body == b"VANILLA_BODY"

        assert parse_calls["count"] == 1, (
            f"parse_pamt was called {parse_calls['count']} times for the "
            f"same PAMT — must be cached. P3rdpc's 500+ overlay dedup "
            f"calls trigger 500 disk re-parses without caching, blowing "
            f"past the 180s watchdog."
        )
    finally:
        pp_mod.parse_pamt = monkey_orig_parse
        jph_mod._extract_from_paz = monkey_orig_extract


def test_extract_sibling_entry_shares_pamt_cache(tmp_path: Path):
    """R2: _extract_sibling_entry has the same parse-per-call pattern
    as #61's _get_vanilla_entry_content. Format 3 mods that touch
    many .pabgb entries trigger one sibling-header lookup PER entry
    (in _try_semantic_merge), so without sharing the cache we still
    re-parse the PAMT N times — just from a different code path.
    The two methods should share a single _pamt_entries_cache."""
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.archive.paz_parse import PazEntry

    vanilla_dir = tmp_path / "vanilla"
    game_dir = tmp_path / "game"
    pamt_dir = vanilla_dir / "0009"
    pamt_dir.mkdir(parents=True)
    (pamt_dir / "0.pamt").write_bytes(b"\x00" * 256)

    worker = ApplyWorker.__new__(ApplyWorker)
    worker._vanilla_dir = vanilla_dir
    worker._game_dir = game_dir

    fake_entries = [PazEntry(
        path="gamedata/iteminfo.pabgh",
        paz_file=str(pamt_dir / "0.paz"),
        offset=0, comp_size=10, orig_size=10, flags=0, paz_index=0,
    )]

    parse_calls = {"count": 0}

    def _fake_parse(pamt_path, paz_dir):
        parse_calls["count"] += 1
        return fake_entries

    def _fake_extract(entry, paz_path=None):
        return b"HEADER_BYTES"

    import cdumm.archive.paz_parse as pp_mod
    import cdumm.engine.json_patch_handler as jph_mod
    pp_orig = pp_mod.parse_pamt
    jph_orig = jph_mod._extract_from_paz
    pp_mod.parse_pamt = _fake_parse
    jph_mod._extract_from_paz = _fake_extract

    try:
        # First call: _get_vanilla_entry_content (populates cache)
        worker._get_vanilla_entry_content("0009/0.paz", "iteminfo.pabgh")
        # Then 200 calls to _extract_sibling_entry on SAME pamt_dir
        for _ in range(200):
            worker._extract_sibling_entry("0009", "iteminfo.pabgh")

        assert parse_calls["count"] == 1, (
            f"Expected ONE parse total (shared cache between "
            f"_get_vanilla_entry_content and _extract_sibling_entry), "
            f"got {parse_calls['count']}. _extract_sibling_entry must "
            f"reuse the cache _get_vanilla_entry_content populates."
        )
    finally:
        pp_mod.parse_pamt = pp_orig
        jph_mod._extract_from_paz = jph_orig


def test_find_entry_at_offset_uses_pamt_cache(tmp_path: Path):
    """R3: _find_entry_at_offset is called once per fallback-merge
    group inside the JSON merge fallback loop. With many overlapping
    mods on the same dir, this is another N-call hot path that
    re-parses the PAMT per call. Same shared cache should serve."""
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.archive.paz_parse import PazEntry
    from cdumm.storage.database import Database

    vanilla_dir = tmp_path / "vanilla"
    game_dir = tmp_path / "game"
    pamt_dir_path = vanilla_dir / "0009"
    pamt_dir_path.mkdir(parents=True)
    (pamt_dir_path / "0.pamt").write_bytes(b"\x00" * 256)

    worker = ApplyWorker.__new__(ApplyWorker)
    worker._vanilla_dir = vanilla_dir
    worker._game_dir = game_dir

    db = Database(tmp_path / "test.db")
    db.initialize()
    # Seed mod_deltas so byte_start row exists for the test delta_path
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled) "
        "VALUES (1, 'TestMod', 'paz', 1)"
    )
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
        "byte_start, byte_end, is_new) "
        "VALUES (1, '0009/0.paz', 'd1', 100, 200, 0)"
    )
    db.connection.commit()
    worker._db = db

    parse_calls = {"count": 0}
    fake_entries = [PazEntry(
        path="gamedata/x.pabgb",
        paz_file=str(pamt_dir_path / "0.paz"),
        offset=50, comp_size=200, orig_size=200, flags=0, paz_index=0,
    )]

    def _fake_parse(pamt_path, paz_dir):
        parse_calls["count"] += 1
        return fake_entries

    import cdumm.archive.paz_parse as pp_mod
    pp_orig = pp_mod.parse_pamt
    pp_mod.parse_pamt = _fake_parse

    try:
        # Pre-warm cache via _get_vanilla_entry_content
        worker._get_vanilla_entry_content("0009/0.paz", "gamedata/x.pabgb")
        # Now 100 _find_entry_at_offset calls for the same dir
        for _ in range(100):
            worker._find_entry_at_offset("0009", {"delta_path": "d1"}, vanilla_dir)

        assert parse_calls["count"] == 1, (
            f"Expected 1 parse total (shared cache covers "
            f"_find_entry_at_offset), got {parse_calls['count']}."
        )
    finally:
        pp_mod.parse_pamt = pp_orig
        db.close()


def test_pamt_cache_separate_per_pamt_path(tmp_path: Path):
    """Different PAMT files (different pamt_dir) must each parse once,
    not share a single cache slot."""
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.archive.paz_parse import PazEntry

    vanilla_dir = tmp_path / "vanilla"
    game_dir = tmp_path / "game"
    _make_fake_pamt(vanilla_dir / "0010")
    _make_fake_pamt(vanilla_dir / "0020")

    worker = ApplyWorker.__new__(ApplyWorker)
    worker._vanilla_dir = vanilla_dir
    worker._game_dir = game_dir

    parse_calls = {"count": 0, "paths": []}
    fake_entries = [PazEntry(
        path="gamedata/x.pabgb",
        paz_file="dummy",
        offset=0, comp_size=10, orig_size=10, flags=0, paz_index=0,
    )]

    def _fake_parse(pamt_path, paz_dir):
        parse_calls["count"] += 1
        parse_calls["paths"].append(str(pamt_path))
        return fake_entries

    def _fake_extract(entry, paz_path=None):
        return b"VANILLA_BODY"

    import cdumm.archive.paz_parse as pp_mod
    import cdumm.engine.json_patch_handler as jph_mod
    pp_mod_orig = pp_mod.parse_pamt
    jph_mod_orig = jph_mod._extract_from_paz
    pp_mod.parse_pamt = _fake_parse
    jph_mod._extract_from_paz = _fake_extract

    try:
        for _ in range(50):
            worker._get_vanilla_entry_content("0010/0.paz", "gamedata/x.pabgb")
            worker._get_vanilla_entry_content("0020/0.paz", "gamedata/x.pabgb")
        assert parse_calls["count"] == 2, (
            f"Expected exactly 2 parses (one per pamt_dir), got "
            f"{parse_calls['count']}. Paths: {parse_calls['paths'][:5]}"
        )
    finally:
        pp_mod.parse_pamt = pp_mod_orig
        jph_mod._extract_from_paz = jph_mod_orig
