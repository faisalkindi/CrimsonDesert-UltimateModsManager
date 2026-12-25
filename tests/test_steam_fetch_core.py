"""``steam_fetch`` pieces without a network: the protobuf codec, Steam's
chunk and manifest formats, byte ranges over a chunk list, the shipped
build table and the fetch planner."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from cdumm.steam_fetch import pb
from cdumm.steam_fetch.builds import BuildRow, BuildTable, load_builds, version_key
from cdumm.steam_fetch.depot import (
    Chunk,
    FileRecipe,
    ManifestFile,
    Recipe,
    build_manifest,
    decode_chunk,
    encrypt,
    parse_manifest,
)
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.plan import FetchNeed, estimate, make_plan, stated_versions
from tests.steam_fake import CODECS, HAVE_ZSTD

ROOT = Path(__file__).resolve().parents[1]


# ── protobuf ─────────────────────────────────────────────────────────────

def test_pb_round_trips_every_wire_type():
    msg = pb.encode([(1, 150), (2, "héllo"), (3, b"\x00\xff"),
                     (4, pb.fixed64(2 ** 63 + 5)), (5, pb.fixed32(7)),
                     (6, True), (7, -2), (3, b"again"), (9, None)])
    f = pb.decode(msg)
    assert f.int(1) == 150 and f.str(2) == "héllo"
    assert f[3] == [b"\x00\xff", b"again"]
    assert f.int(4) == 2 ** 63 + 5 and f.int(5) == 7
    assert f.int(6) == 1 and f.signed(7) == -2 and 9 not in f


def test_pb_known_bytes():
    # protobuf's documented example: field 1 = 150 -> 08 96 01
    assert pb.encode([(1, 150)]) == bytes.fromhex("089601")
    assert pb.encode([(2, "testing")]) == bytes.fromhex("120774657374696e67")


@pytest.mark.parametrize("bad", [b"\x08", b"\x12\x05ab", b"\x0b", b"\x00"])
def test_pb_refuses_bad_bytes(bad):
    with pytest.raises(pb.DecodeError):
        pb.decode(bad)


# ── chunks ───────────────────────────────────────────────────────────────

def _chunk(codec: str, plain: bytes, key: bytes):
    enc = encrypt(CODECS[codec](plain), key, os.urandom(16))
    c = Chunk(hashlib.sha1(plain).hexdigest(), 0, len(plain), len(enc))
    return enc, c


@pytest.mark.parametrize("codec", ["VZa", "VSZa", "zip"])
def test_chunks_decrypt_and_decompress(codec):
    if codec == "VSZa" and not HAVE_ZSTD:
        pytest.skip("no zstd here")
    key = os.urandom(32)
    plain = os.urandom(3000) + b"\0" * 5000
    enc, c = _chunk(codec, plain, key)
    out, kind = decode_chunk(enc, key, c)
    assert out == plain and kind == codec


def test_a_chunk_whose_sha1_is_not_its_id_is_refused():
    key = os.urandom(32)
    enc, c = _chunk("zip", b"abc" * 100, key)
    bad = Chunk("00" * 20, 0, c.cb_original, c.cb_compressed)
    with pytest.raises(SteamFetchError, match="SHA-1"):
        decode_chunk(enc, key, bad)


def test_a_short_chunk_or_the_wrong_key_is_refused():
    key = os.urandom(32)
    enc, c = _chunk("VZa", b"xyz" * 100, key)
    short = Chunk(c.sha, 0, c.cb_original + 1, c.cb_compressed)
    with pytest.raises(SteamFetchError):
        decode_chunk(enc, key, short)
    with pytest.raises(SteamFetchError):
        decode_chunk(enc, os.urandom(32), c)


def test_a_vza_chunk_with_a_bad_crc_is_refused():
    key = os.urandom(32)
    plain = b"q" * 999
    z = bytearray(CODECS["VZa"](plain))
    z[-10] ^= 1
    enc = encrypt(bytes(z), key, os.urandom(16))
    with pytest.raises(SteamFetchError, match="CRC32"):
        decode_chunk(enc, key, Chunk(hashlib.sha1(plain).hexdigest(), 0,
                                     len(plain), len(enc)))


def test_a_chunk_cannot_unpack_to_more_than_the_manifest_says():
    """A few kB can unpack to hundreds of MB; the zstd frame's own size, a
    chunk's footer and a zip's directory are all the sender's word."""
    import struct
    import tracemalloc

    from cdumm.steam_fetch.depot import MAX_CHUNK, decompress_chunk
    big = bytes(MAX_CHUNK + 1)
    zips = [CODECS["zip"](big), CODECS["VZa"](big)]
    if HAVE_ZSTD:
        z = CODECS["VSZa"](big)
        # the same frame, its footer claiming 10 bytes
        zips += [z, z[:-11] + struct.pack("<I", 10) + z[-7:]]
    tracemalloc.start()
    try:
        for data in zips:
            for limit in (1000, MAX_CHUNK):
                with pytest.raises(SteamFetchError) as e:
                    decompress_chunk(data, limit)
                assert e.value.kind == "verify"
        assert tracemalloc.get_traced_memory()[1] < 4_000_000
    finally:
        tracemalloc.stop()
    key = os.urandom(32)
    enc, c = _chunk("zip", b"abc" * 100, key)
    with pytest.raises(SteamFetchError, match="listed with"):
        decode_chunk(enc, key, Chunk(c.sha, 0, MAX_CHUNK + 1, len(enc)))


def test_a_damaged_vsza_chunk_is_a_failed_check():
    if not HAVE_ZSTD:
        pytest.skip("no zstd here")
    z = bytearray(CODECS["VSZa"](os.urandom(500)))
    z[8:12] = b"\0\0\0\0"             # not a zstd frame any more
    from cdumm.steam_fetch.depot import decompress_chunk
    with pytest.raises(SteamFetchError) as e:
        decompress_chunk(bytes(z))
    assert e.value.kind == "verify"


def test_an_oversized_or_broken_manifest_zip_is_refused(monkeypatch):
    from cdumm.steam_fetch import depot
    raw = build_manifest(1, 2, _files("", "/"), None)
    assert parse_manifest(raw).gid == 2
    monkeypatch.setattr(depot, "MAX_MANIFEST_PLAIN", 100)
    for bad in (raw, raw[:-30], b"PK\5\6" + bytes(18)):
        with pytest.raises(SteamFetchError) as e:
            parse_manifest(bad)
        assert e.value.kind == "verify"


# ── manifests and recipes ────────────────────────────────────────────────

def _files(prefix: str, sep: str) -> list[ManifestFile]:
    def f(rel, size):
        cs = [Chunk(hashlib.sha1(rel.encode() + bytes([i])).hexdigest(),
                    i * 1000, 1000, 900) for i in range(size // 1000)]
        return ManifestFile(prefix + rel.replace("/", sep), size, 0, cs)
    return [f("meta/0.paver", 1000), f("meta/0.papgt", 1000),
            f("0008/0.pamt", 2000), f("0008/0.paz", 5000),
            f("0008/1.paz", 3000), f("0009/0.paz", 1000),
            f("bin64/CrimsonDesert.exe", 1000)]


@pytest.mark.parametrize("prefix,sep", [
    ("", "\\"),                                   # Windows depot
    ("Crimson Desert.app/Contents/Resources/packages/", "/")])  # app bundle
def test_a_manifest_parses_and_trims_to_the_files_cdumm_needs(prefix, sep):
    key = os.urandom(32)
    raw = build_manifest(3321461, 42, _files(prefix, sep), key)
    m = parse_manifest(raw, key)
    assert (m.depot, m.gid, m.filenames_encrypted) == (3321461, 42, True)
    r = Recipe.from_manifest(m)
    assert r.root == prefix.lower()
    assert sorted(r.files) == ["0008/0.pamt", "0008/0.paz", "0008/1.paz",
                               "meta/0.papgt", "meta/0.paver"]
    back = Recipe.from_json(r.to_json())
    assert back.files["0008/0.paz"].chunks == r.files["0008/0.paz"].chunks
    with pytest.raises(SteamFetchError):
        parse_manifest(raw, None)        # names encrypted, no key


def test_a_manifest_with_two_game_roots_is_refused():
    files = _files("", "/") + _files("copy/", "/")
    m = parse_manifest(build_manifest(1, 2, files, None))
    with pytest.raises(SteamFetchError) as e:
        Recipe.from_manifest(m)
    assert e.value.kind == "layout"


def test_ranges_map_onto_uneven_chunks():
    cs, pos = [], 0
    for size in (1000, 1048144 % 977 + 300, 1000, 50):
        cs.append(Chunk(f"{len(cs):040x}", pos, size, size))
        pos += size
    f = FileRecipe(pos, cs)
    assert f.chunks_for(0, 1) == cs[:1]
    assert f.chunks_for(999, 1001) == cs[:2]           # across an edge
    assert f.chunks_for(1000, pos) == cs[1:]           # 3 chunks, last short
    assert f.chunks_for(pos - 1, pos) == cs[-1:]
    assert f.chunks_for(5, 5) == []
    with pytest.raises(SteamFetchError):
        f.chunks_for(0, pos + 1)
    gap = FileRecipe(3000, [cs[0], Chunk("ab" * 20, 2000, 1000, 1000)])
    with pytest.raises(SteamFetchError):
        gap.chunks_for(500, 2500)


# ── the build table ──────────────────────────────────────────────────────

def test_the_shipped_build_table_is_sound():
    data = json.loads((ROOT / "schemas" / "steam_builds.json")
                      .read_text(encoding="utf-8"))
    t = load_builds()
    assert t.app == 3321460
    assert t.depots == {"windows": 3321461, "macos": 3321462}
    dates = [r["date"] for r in data["builds"]]
    assert dates == sorted(dates)
    bids = [b for r in t.rows for b in r.buildids]
    assert len(bids) == len(set(bids))
    gids = [g for r in t.rows for g in r.manifests.values()]
    assert len(gids) == len(set(gids))
    for r in data["builds"]:
        for os_name, gid in r["manifests"].items():
            assert isinstance(gid, str) and gid.isdigit()   # u64 > 2^53
            assert r["confidence"][os_name] in ("measured", "reported",
                                                "inferred")
    folders = [r.folder for r in t.rows]
    labels = [r.label for r in t.rows]
    assert len(set(folders)) == len(folders) and len(set(labels)) == \
        len(labels)
    # the installed game and the measured anchors
    (r20703,) = t.by_version("2.07.03")
    assert r20703.manifests == {"windows": 131567423428803613,
                                "macos": 3226983618206849087}
    assert r20703.paver == "020007000300"
    (r201,) = t.by_version("2.01")
    assert r201.manifests["windows"] == 3540302611239512787


def test_every_write_policy_game_has_a_row():
    from cdumm.engine import format3_206 as F
    t = load_builds()
    for p in F.load_policies():
        assert t.by_version(p.game), p.game


def test_both_release_specs_ship_the_build_table():
    for spec in ("cdumm.spec", "cdumm-macos.spec"):
        text = (ROOT / spec).read_text(encoding="utf-8")
        assert "schemas/steam_builds.json" in text, spec
        assert "cdumm.steam_fetch" in text, spec


def test_a_version_twice_gets_two_folders():
    t = load_builds()
    two = t.by_version("2.04.00")
    assert len(two) == 2
    assert {r.folder for r in two} == {"2.04.00+26308950", "2.04.00+26317560"}
    assert two[1].label == "2.04.00 (Steam build 26317560)"
    from cdumm.engine.bytepatch_translate import _stated
    assert all(_stated("for game 2.04", r.label) for r in two)


def test_a_local_row_adds_a_missing_build(tmp_path):
    (tmp_path / "steam_builds.local.json").write_text(json.dumps({
        "format": "cdumm-steam-builds/1",
        "builds": [{"version": "1.13.00", "date": "2026-07-04",
                    "buildids": [24048102],
                    "manifests": {"windows": "123"}}]}), encoding="utf-8")
    t = load_builds(tmp_path)
    (r,) = t.by_version("1.13")
    assert r.local and r.manifests == {"windows": 123}
    assert len(t.rows) == len(load_builds().rows)


def test_version_keys():
    assert version_key("2.06.1") == version_key("2.06.01") == (2, 6, 1)
    assert version_key("2.07") == (2, 7, 0)
    assert version_key("game") == ()


# ── planning ─────────────────────────────────────────────────────────────

def _need(reason="R-NOSOURCE", stated="", versions=(), stem="iteminfo",
          mod_id=1):
    return FetchNeed(mod_id, f"Mod {mod_id}", stem, f"gamedata/{stem}.pabgb",
                     reason, list(versions), stated)


def _folders(plan):
    return [b.row.folder for b in plan.builds]


def test_an_unheld_neighbour_plans_exactly_that_build():
    t = load_builds()
    p = make_plan([_need("R-UNHELD", versions=["2.06", "2.07.01"])], t,
                  ["windows", "macos"])
    assert _folders(p) == ["2.06.00", "2.07.01"]
    assert all(b.stems == {"iteminfo"} for b in p.builds)


def test_a_stated_family_plans_every_build_of_it_and_its_neighbours():
    t = load_builds()
    p = make_plan([_need(stated="Max Inventory for game 1.04")], t,
                  ["windows", "macos"])
    assert _folders(p) == ["1.03.01", "1.04.00", "1.04.01", "1.04.02",
                           "1.05.00"]
    assert {b.row.folder for b in p.builds if "neighbour" in b.why} \
        >= {"1.03.01", "1.05.00"}


def test_a_stated_build_on_206_or_later_needs_no_neighbours():
    t = load_builds()
    p = make_plan([_need(stated="Trust Me 2.07.01 fix")], t, ["windows"])
    assert _folders(p) == ["2.07.01"]


def test_nothing_stated_is_never_guessed():
    t = load_builds()
    p = make_plan([_need(stated="Lightning Ring v5.0")], t, ["windows"])
    assert p.builds == [] and len(p.unknown) == 1
    p = make_plan([_need(stated="Lightning Ring v5.0")], t, ["windows"],
                  picked={1: "2.01.00"})
    assert "2.01.00" in _folders(p)
    p = make_plan([_need(stated="x")], t, ["windows"], every_version=True)
    assert len(p.builds) == sum(1 for r in t.rows if r.fetchable())


def test_a_build_with_no_manifest_id_is_unreachable_and_named():
    t = load_builds()
    p = make_plan([_need(stated="2714 pack 1.13.00")], t, ["windows",
                                                           "macos"])
    assert p.builds == []
    assert {v for _n, v, _w in p.unreachable} == {"1.13.00", "1.13.01"}


def test_mac_ids_fill_the_windows_gap():
    t = load_builds()
    (r,) = t.by_version("1.18.02")
    assert r.fetchable() == ["macos"]
    p = make_plan([_need(stated="for game 1.18.02")], t, ["windows",
                                                          "macos"])
    assert "1.18.02" in _folders(p)


def test_stated_versions_read_the_mods_words():
    t = load_builds()
    assert stated_versions("EasyMoney 3.0-Pldada (1.04 rebase)", t) == \
        ["1.04"]
    assert stated_versions("Glider Stamina 100% (1.01.01)", t) == ["1.01.01"]
    assert stated_versions("v5.0 / 3.0", t) == []


def test_the_estimate_counts_what_isnt_held():
    t = load_builds()
    p = make_plan([_need("R-UNHELD", versions=["2.06"]),
                   _need("R-UNHELD", versions=["2.06"], stem="skill")], t,
                  ["windows"])
    full = estimate(p)
    assert full == 6_000_000 + 1_000_000 + 2 * 1_000_000
    assert estimate(p, {"2.06.00": {"#recipe", "#pamt", "skill"}}) == \
        1_000_000


def test_no_secret_shaped_strings_in_the_build_table():
    text = (ROOT / "schemas" / "steam_builds.json").read_text(
        encoding="utf-8")
    assert not re.search(r"eyJ[A-Za-z0-9_-]{6,}\.", text)
    assert "password" not in text.lower()


def test_build_rows_order_by_date():
    t = BuildTable([BuildRow("2.0", "2026-02-01", (2,)),
                    BuildRow("1.0", "2026-01-01", (1,))], 1, {})
    assert [r.version for r in t.rows] == ["1.0", "2.0"]


def test_a_local_row_cannot_name_a_folder_outside_the_bank(tmp_path):
    from cdumm.steam_fetch.builds import LOCAL_FILE, load_builds
    good = load_builds(None)
    (tmp_path / LOCAL_FILE).write_text(json.dumps({
        "format": "cdumm-steam-builds/1",
        "builds": [{"version": "../../evil", "date": "2026-01-01",
                    "buildids": [5], "manifests": {"windows": "7"}}]}),
        encoding="utf-8")
    got = load_builds(tmp_path)          # the bad row is ignored
    assert [r.version for r in got.rows] == [r.version for r in good.rows]
    assert all(".." not in r.folder and "/" not in r.folder
               for r in got.rows)


@pytest.mark.parametrize("local", [
    ["x"], {"format": "cdumm-steam-builds/1", "builds": ["x"]},
    {"format": "cdumm-steam-builds/1", "builds": 5},
    {"format": "cdumm-steam-builds/1",
     "builds": [{"version": "1.01", "manifests": ["windows"]}]},
    {"format": "cdumm-steam-builds/1",
     "builds": [{"version": "1.01", "tables_sha256": 5}]},
    {"format": "cdumm-steam-builds/1",
     "builds": [{"version": "1.01", "buildids": [None]}]}])
def test_a_malformed_local_file_is_ignored(tmp_path, local):
    from cdumm.steam_fetch.builds import LOCAL_FILE
    (tmp_path / LOCAL_FILE).write_text(json.dumps(local), encoding="utf-8")
    assert load_builds(tmp_path).rows == load_builds(None).rows
