"""The runtime route's DLC table mirror (#458, PR #519 review, major 2).

Game 2.06.1 reads ``vehicleinfo.dlc_01.staticinfobody`` as well as the base
table, and that DLC copy holds Horse (key 16960), so a base-only edit doesn't
show in game. CDUMM mirrors its own checked 2.06 value writes onto such a
copy, but only onto copies pinned in the write policies' ``dlc_tables``,
through the same final gates as base tables, and it refuses the Apply when a
copy that holds an edited record can't take the mirror.

The fixtures are the real game 2.06.1 (Steam build 27031466) bytes of
vehicleinfo and its dlc_01 copy (``tests/fixtures/vanilla_b27031466``).
"""
from __future__ import annotations

import os
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine import runtime_apply as ra
from cdumm.engine.format3_handler import Format3Intent

from .test_runtime_apply import _build_nested_pamt

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
BIN = "gamedata/binarystaticinfo__/bin"
BASE_BODY = f"{BIN}/vehicleinfo.staticinfobody"
BASE_HDR = f"{BIN}/vehicleinfo.staticinfoheader"
DLC_BODY = f"{BIN}/vehicleinfo.dlc_01.staticinfobody"
DLC_HDR = f"{BIN}/vehicleinfo.dlc_01.staticinfoheader"
HORSE = 16960


def _fx(name: str) -> bytes:
    return zlib.decompress((FX / name).read_bytes())


@pytest.fixture(scope="module")
def tables():
    return {
        "vb": _fx("vehicleinfo.pabgb.zlib"),
        "vh": _fx("vehicleinfo.pabgh.zlib"),
        "db": _fx("vehicleinfo.dlc_01.pabgb.zlib"),
        "dh": _fx("vehicleinfo.dlc_01.pabgh.zlib"),
    }


def _game(tmp_path: Path, t: dict, *, dlc_body: bytes | None = None) -> Path:
    game = tmp_path / "game"
    for rel, entries in (
        ("0008", [(BASE_BODY, t["vb"]), (BASE_HDR, t["vh"])]),
        ("dlc/dlc_01/0008", [(DLC_BODY, dlc_body if dlc_body is not None
                              else t["db"]), (DLC_HDR, t["dh"])]),
    ):
        d = game / rel
        d.mkdir(parents=True)
        pamt, paz = _build_nested_pamt(entries)
        (d / "0.pamt").write_bytes(pamt)
        (d / "0.paz").write_bytes(paz)
    return game


def _changes(t: dict, key: int = HORSE, entry: str = "Horse",
             new: int = 5385) -> list[dict]:
    changes, refused = F.intents_to_changes_206(
        "vehicleinfo.pabgb", t["vb"], t["vh"],
        [Format3Intent(entry=entry, key=key, field="_uiMapTextureInfo",
                       op="set", new=new)])
    assert changes and not refused, refused
    return [dict(c, **{ra.F3_206_TAG: True}) for c in changes]


def _planned(t: dict, changes: list[dict]) -> list[ra.PlannedRuntimeEntry]:
    body = bytearray(t["vb"])
    for c in changes:
        p = bytes.fromhex(c["patched"])
        body[c["offset"]:c["offset"] + len(p)] = p
    return [ra.PlannedRuntimeEntry(
        game_path=BASE_BODY, pamt_dir="0008", entry_path=BASE_BODY,
        body=bytes(body), mods=["Horse Map Icon"])]


def test_fixtures_are_the_pinned_2061_bytes(tables):
    pol = next(p for p in F.load_policies() if p.game == "2.06.1")
    base, dlc = pol.tables["vehicleinfo"], pol.dlc_tables["dlc_01"]["vehicleinfo"]
    assert (F._sha(tables["vb"]), F._sha(tables["vh"])) == (
        base.pabgb_sha256, base.pabgh_sha256)
    assert (F._sha(tables["db"]), F._sha(tables["dh"])) == (
        dlc.pabgb_sha256, dlc.pabgh_sha256)


def test_both_policies_pin_the_same_71_dlc_tables_with_base_classes():
    pols = {p.game: p for p in F.load_policies()}
    for game in ("2.06", "2.06.1"):
        dlc = pols[game].dlc_tables["dlc_01"]
        assert len(dlc) == 71
        for stem, pin in dlc.items():
            base = pols[game].tables[stem]
            assert (pin.cls, pin.key_size, pin.layout_fields_sha256) == (
                base.cls, base.key_size, base.layout_fields_sha256), stem
    assert set(pols["2.06"].dlc_tables["dlc_01"]) == set(
        pols["2.06.1"].dlc_tables["dlc_01"])


def test_horse_edit_is_mirrored_onto_the_pinned_dlc_copy(tmp_path, tables):
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    planned = _planned(tables, changes)
    m = ra.mirror_dlc_table_entries(game, planned, [(BASE_BODY, changes)])
    assert m.refusals == []
    assert [e.game_path for e in m.entries] == [DLC_BODY]
    assert m.entries[0].pamt_dir == "dlc/dlc_01/0008"
    assert len(m.mirrored) == 1 and "16960" in m.mirrored[0]

    # Exactly the field's bytes changed, at the same width, in the DLC record.
    dlc_t, why = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                                 tables["dh"], tables["vb"], tables["vh"])
    assert why is None
    off, n = F.locate_field(dlc_t, HORSE, "_uiMapTextureInfo")
    body = m.entries[0].body
    assert len(body) == len(tables["db"])
    diff = [i for i in range(len(body)) if body[i] != tables["db"][i]]
    assert diff and min(diff) >= off and max(diff) < off + n
    assert body[off:off + n] == bytes.fromhex(changes[0]["patched"])
    assert tables["db"][off:off + n] == bytes.fromhex(changes[0]["original"])

    # add_dlc_mirrors returns base + mirror, sorted, with the note.
    out, notes = ra.add_dlc_mirrors(game, planned, [(BASE_BODY, changes)])
    assert [e.game_path for e in out] == sorted([BASE_BODY, DLC_BODY])
    assert notes == m.mirrored


def test_dlc_copy_that_doesnt_match_its_pins_refuses(tmp_path, tables):
    changes = _changes(tables)
    dlc_t, _ = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                               tables["dh"], tables["vb"], tables["vh"])
    # Change the same field of another record (bytes the mirror doesn't
    # touch, and the copy still frames and tiles): the pins no longer match.
    other_key = next(k for k in dlc_t.by_key if k != HORSE)
    off, _n = F.locate_field(dlc_t, other_key, "_uiMapTextureInfo")
    bad = bytearray(tables["db"])
    bad[off] ^= 0x01
    game = _game(tmp_path, tables, dlc_body=bytes(bad))
    planned = _planned(tables, changes)
    m = ra.mirror_dlc_table_entries(game, planned, [(BASE_BODY, changes)])
    assert m.entries == [] and m.mirrored == []
    assert len(m.refusals) == 1
    assert "shadow" in m.refusals[0] and "aren't the game" in m.refusals[0]
    with pytest.raises(ra.RuntimeApplyRefused, match="shadow"):
        ra.add_dlc_mirrors(game, planned, [(BASE_BODY, changes)])


def test_dlc_copy_holding_another_value_takes_the_set_value(tmp_path, tables):
    """Every 2.06 write is a 'set', so a DLC field that held another value
    than the base still takes the base write's new bytes, and the note says
    what it held. (It refused the whole Apply, for every mod, before.)"""
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    dlc_t, _ = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                               tables["dh"], tables["vb"], tables["vh"])
    off, n = F.locate_field(dlc_t, HORSE, "_uiMapTextureInfo")
    held = tables["db"][off:off + n]
    # The base held something else than the DLC copy does.
    changes[0]["original"] = "ffff" * (len(changes[0]["original"]) // 4)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.refusals == []
    assert [e.game_path for e in m.entries] == [DLC_BODY]
    body = m.entries[0].body
    assert body[off:off + n] == bytes.fromhex(changes[0]["patched"])
    assert body[:off] == tables["db"][:off]
    assert body[off + n:] == tables["db"][off + n:]
    assert len(m.mirrored) == 1
    assert f"the DLC copy held {held.hex()}" in m.mirrored[0]
    assert f"set to {changes[0]['patched']} like the base" in m.mirrored[0]


def test_dlc_field_already_holding_the_new_value_needs_no_mirror(
        tmp_path, tables):
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    dlc_t, _ = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                               tables["dh"], tables["vb"], tables["vh"])
    off, n = F.locate_field(dlc_t, HORSE, "_uiMapTextureInfo")
    changes[0]["patched"] = tables["db"][off:off + n].hex()
    changes[0]["original"] = "ffff" * (n // 2)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.entries == [] and m.refusals == [] and m.mirrored == []


def test_dlc_field_of_another_width_still_refuses(tmp_path, tables):
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    changes[0]["original"] = changes[0]["original"] + "00"
    changes[0]["patched"] = changes[0]["patched"] + "00"
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.entries == []
    assert len(m.refusals) == 1 and "the field is 4 bytes" in m.refusals[0]


def test_unpinned_dlc_copy_refuses(tmp_path, tables, monkeypatch):
    pols = [F.WritePolicy(game=p.game, steam_build=p.steam_build,
                          layouts=p.layouts, tables=p.tables,
                          excluded=p.excluded)
            for p in F.load_policies()]
    monkeypatch.setattr(F, "load_policies", lambda: pols)
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.entries == []
    assert len(m.refusals) == 1 and "isn't on CDUMM's list" in m.refusals[0]


def test_record_the_dlc_copy_doesnt_hold_needs_no_mirror(tmp_path, tables):
    from cdumm.semantic.record_header import parse_key_ordinal_index
    dlc_keys = {e.key for e in parse_key_ordinal_index(
        tables["dh"], tables["db"]).entries}
    base_t, _ = F.open_table("vehicleinfo", tables["vb"], tables["vh"])
    only_base = [e for e in base_t.frame.entries if e.key not in dlc_keys
                 and e.name]
    assert only_base, "every base vehicleinfo record is in the DLC copy"
    e = only_base[0]
    name = e.name.decode()
    old = F.locate_field(base_t, e.key, "_uiMapTextureInfo")
    cur = int.from_bytes(tables["vb"][old[0]:old[0] + old[1]], "little")
    changes = _changes(tables, key=e.key, entry=name, new=cur + 1)
    game = _game(tmp_path, tables)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.entries == [] and m.refusals == [] and m.mirrored == []


def test_mirrored_entry_goes_through_the_final_table_gate(tmp_path, tables,
                                                         monkeypatch):
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    seen = []

    def gate(game_dir, entries, spans=None):
        seen.append(([e.game_path for e in entries], dict(spans or {})))
        return ["blocked by the final gate"]

    monkeypatch.setattr(ra, "table_write_refusals", gate)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.entries == [] and m.refusals == ["blocked by the final gate"]
    assert seen and seen[0][0] == [DLC_BODY]
    assert list(seen[0][1]) == ["vehicleinfo.dlc_01"]


def test_mirrored_dlc_path_passes_validate_game_path():
    assert ra.validate_game_path(DLC_BODY, allow_dds=False) is None
    assert ra.validate_game_path("dlc/dlc_01/x.xml", allow_dds=False) == ra.DLC_WHY


# ── which policy's DLC pin (PR #519 review follow-up) ───────────────────────


def _pol(p: F.WritePolicy, game: str, **dlc_pin_changes) -> F.WritePolicy:
    """``p`` renamed to ``game``, with its vehicleinfo dlc_01 pin changed."""
    import dataclasses
    dlc = {k: dict(v) for k, v in p.dlc_tables.items()}
    if dlc_pin_changes:
        dlc["dlc_01"]["vehicleinfo"] = dataclasses.replace(
            dlc["dlc_01"]["vehicleinfo"], **dlc_pin_changes)
    return dataclasses.replace(p, game=game, dlc_tables=dlc)


def test_dlc_pin_is_taken_from_any_policy_whose_base_pin_matches(
        tmp_path, tables, monkeypatch):
    """A base table can be byte-identical in two builds while its DLC copy
    differs (conditioninfo and gameeventhandler, 2.06 vs 2.06.1). The newest
    policy whose base pin matches mustn't hide an older one whose DLC pin
    matches the DLC bytes."""
    real = next(p for p in F.load_policies() if p.game == "2.06.1")
    newer = _pol(real, "9.9.9", pabgb_sha256="0" * 64)
    older = _pol(real, "9.9.8")
    monkeypatch.setattr(F, "load_policies", lambda: [newer, older])
    t, why = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                             tables["dh"], tables["vb"], tables["vh"])
    assert why is None and t is not None
    game = _game(tmp_path, tables)
    changes = _changes(tables)
    m = ra.mirror_dlc_table_entries(game, _planned(tables, changes),
                                    [(BASE_BODY, changes)])
    assert m.refusals == [] and [e.game_path for e in m.entries] == [DLC_BODY]


def test_dlc_bytes_no_matching_policy_pins_name_every_build(tables, monkeypatch):
    real = next(p for p in F.load_policies() if p.game == "2.06.1")
    pols = [_pol(real, "9.9.9", pabgb_sha256="0" * 64),
            _pol(real, "9.9.8", pabgb_sha256="1" * 64)]
    monkeypatch.setattr(F, "load_policies", lambda: pols)
    t, why = F.open_dlc_copy("vehicleinfo", "dlc_01", tables["db"],
                             tables["dh"], tables["vb"], tables["vh"])
    assert t is None
    assert "aren't the game 9.9.9" in why and "game 9.9.8" in why


GAME_206 = Path(os.environ.get("CDUMM_GAME_DIR_206", "") or "__no_206_dir__")


@pytest.mark.skipif(
    not (GAME_206 / "dlc" / "dlc_01" / "0008" / "0.pamt").is_file(),
    reason="set CDUMM_GAME_DIR_206 to a game 2.06 install (read only)")
def test_every_pinned_dlc_copy_opens_on_a_206_install():
    """On game 2.06, conditioninfo and gameeventhandler have base bytes the
    2.06.1 policy also pins, but 2.06 DLC bytes; both must open under the
    2.06 policy's DLC pins (they were refused before)."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz

    def tables_in(pamt: Path) -> dict[str, dict[str, object]]:
        by: dict[str, dict[str, object]] = {}
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, k in ((".staticinfobody", "b"),
                           (".staticinfoheader", "h")):
                if fn.endswith(ext):
                    by.setdefault(fn[:-len(ext)], {})[k] = e
        return by

    pol = next(p for p in F.load_policies() if p.game == "2.06")
    base = tables_in(GAME_206 / "0008" / "0.pamt")
    dlc = tables_in(GAME_206 / "dlc" / "dlc_01" / "0008" / "0.pamt")
    refused = {}
    for stem in sorted(pol.dlc_tables["dlc_01"]):
        b, d = base[stem], dlc[f"{stem}.dlc_01"]
        t, why = F.open_dlc_copy(
            stem, "dlc_01", _extract_from_paz(d["b"]),
            _extract_from_paz(d["h"]), _extract_from_paz(b["b"]),
            _extract_from_paz(b["h"]))
        if t is None:
            refused[stem] = why
    assert refused == {}

GAME_2061 = Path(os.environ.get("CDUMM_GAME_DIR", "") or "__no_game_dir__")
PAVER_2061 = "0200060001000100000006000000646c635f30310c000000753fe979"


def _is_2061(game: Path) -> bool:
    try:
        return (game / "meta" / "0.paver").read_bytes().hex() == PAVER_2061
    except OSError:
        return False


@pytest.mark.skipif(not _is_2061(GAME_2061),
                    reason="set CDUMM_GAME_DIR to a game 2.06.1 install "
                           "(read only)")
def test_storeinfo_field_whose_dlc_value_differs_is_mirrored_on_2061():
    """The review's probe: storeinfo key 1121 _sellableStockCount is 5 in the
    base table and 10 in storeinfo.dlc_01 on game 2.06.1. Setting it to 20
    refused every Apply; now both copies read 20."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz

    found = {}
    for d in sorted(p.name for p in GAME_2061.iterdir()
                    if p.is_dir() and p.name.isdigit()):
        pamt = GAME_2061 / d / "0.pamt"
        if not pamt.is_file():
            continue
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            if fn in ("storeinfo.staticinfobody", "storeinfo.staticinfoheader"):
                found.setdefault(fn, (d, e))
        if len(found) == 2:
            break
    (bdir, be), (_hdir, he) = (found["storeinfo.staticinfobody"],
                               found["storeinfo.staticinfoheader"])
    body, header = _extract_from_paz(be), _extract_from_paz(he)
    changes, refused = F.intents_to_changes_206(
        "storeinfo.pabgb", body, header,
        [Format3Intent(entry=None, key=1121, field="_sellableStockCount",
                       op="set", new=20)])
    assert changes and not refused, refused
    assert changes[0]["original"] == (5).to_bytes(4, "little").hex()
    changes = [dict(c, **{ra.F3_206_TAG: True}) for c in changes]
    patched = bytearray(body)
    for c in changes:
        p = bytes.fromhex(c["patched"])
        patched[c["offset"]:c["offset"] + len(p)] = p
    vfs = ra.normalize_game_path(be.path)
    planned = [ra.PlannedRuntimeEntry(game_path=vfs, pamt_dir=bdir,
                                      entry_path=vfs, body=bytes(patched),
                                      mods=["probe"])]
    m = ra.mirror_dlc_table_entries(GAME_2061, planned, [(vfs, changes)])
    assert m.refusals == []
    assert [e.game_path for e in m.entries] == [
        vfs.replace("storeinfo.staticinfobody",
                    "storeinfo.dlc_01.staticinfobody")]
    assert "the DLC copy held 0a000000" in m.mirrored[0]
    dlc_pamt = GAME_2061 / "dlc" / "dlc_01" / "0008" / "0.pamt"
    dlc = {ra.normalize_game_path(e.path): e
           for e in parse_pamt(str(dlc_pamt), paz_dir=str(dlc_pamt.parent),
                               full_paths=True)}
    served = m.entries[0].game_path
    vanilla_db = _extract_from_paz(dlc[served])
    vanilla_dh = _extract_from_paz(dlc[served.replace(".staticinfobody",
                                                      ".staticinfoheader")])
    t, why = F.open_dlc_copy("storeinfo", "dlc_01", vanilla_db, vanilla_dh,
                             body, header)
    assert why is None
    off, n = F.locate_field(t, 1121, "_sellableStockCount")
    assert int.from_bytes(vanilla_db[off:off + n], "little") == 10
    assert int.from_bytes(m.entries[0].body[off:off + n], "little") == 20