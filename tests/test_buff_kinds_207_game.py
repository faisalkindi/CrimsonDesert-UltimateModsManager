"""``data.variant.body.f00`` / ``f01`` of a buff on a real game 2.07.0x:
where they lie depends on the buff's kind.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import json
import struct

import pytest

from cdumm.engine import table_codec_206 as C

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, built, lazies, replayed, table
from .test_whole_apply_207_game import applied

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

BODY = "data.variant.body"


def bodies(lz) -> list[tuple[int, int, int, bytes]]:
    """(record, element, kind, body) of every buff element."""
    out = []
    i = lz.field_names().index("_buffDataList")
    for r in lz.table.records:
        for j, e in enumerate(lz.tree(r.key).children[i].children):
            v = C.to_py(e)["m1"]["value"]
            body = v.get("value")
            if isinstance(body, dict) and isinstance(body.get("v"), bytes):
                out.append((r.key, j, v["tag"], body["v"]))
    return out


@pytest.fixture(scope="module")
def statuses() -> set[int]:
    body, header = table("statusinfo")
    return {e.key for e in C.parse_header_206(header, body).entries}


def test_kind_12_holds_a_status_and_an_amount(statuses):
    for lz, least in zip(lazies("buffinfo"), (100, 200), strict=True):
        got = [b for _k, _j, tag, b in bodies(lz) if tag == 12]
        assert len(got) > least
        assert {len(b) for b in got} == {28}
        assert {struct.unpack_from("<I", b)[0] for b in got} <= statuses


def _first(tag: int) -> tuple[int, int, bytes]:
    base, dlc = lazies("buffinfo")
    also = {k for k, _j, _t, _b in bodies(dlc)}
    return next((k, j, b) for k, j, t, b in bodies(base)
                if t == tag and k in also)


def _set(key: int, j: int, name: str, v) -> dict:
    return {"op": "set", "key": key, "new": v,
            "field": f"buff_data_list[{j}].{BODY}.{name}"}


def test_two_mods_change_a_status_buffs_two_parts():
    key, j, old = _first(12)
    res = build("buffinfo", [_set(key, j, "f00", 1000037)],
                [_set(key, j, "f01", -5_000_000_000)],
                live_in=lambda t, k: (t, k) == ("statusinfo", 1000037))
    assert not res.refused, res.refused
    dlc, _touched = replayed("buffinfo", res)
    i = lazies("buffinfo")[0].field_names().index("_buffDataList")
    for t in (built("buffinfo", res), dlc):
        v = C.to_py(t.tree(key).children[i].children[j])["m1"]["value"]
        assert v["tag"] == 12
        assert v["value"]["v"] == \
            struct.pack("<Iq", 1000037, -5_000_000_000) + old[12:]
    assert old[:12] != struct.pack("<Iq", 1000037, -5_000_000_000)


def test_a_status_the_game_lacks_is_refused():
    key, j, _old = _first(12)
    for bad in (5, 5.0, 0):     # (no buff of the game holds 0 there)
        res = build("buffinfo", [_set(key, j, "f00", bad)],
                    live_in=lambda _t, _k: False)
        assert "is a key of statusinfo" in res.refused[0][1]


def test_kind_104_keeps_its_own_places():
    key, j, old = _first(104)
    res = build("buffinfo", [_set(key, j, "f01", 77)])
    assert not res.refused, res.refused
    i = lazies("buffinfo")[0].field_names().index("_buffDataList")
    v = C.to_py(built("buffinfo", res).tree(key).children[i].children[j])
    assert v["m1"]["value"]["value"]["v"] == \
        old[:1] + struct.pack("<I", 77) + old[5:]


def test_another_kind_is_refused_by_name():
    base, _dlc = lazies("buffinfo")
    key, j = next((k, j) for k, j, t, _b in bodies(base)
                  if t not in (12, 104))
    res = build("buffinfo", [_set(key, j, "f00", 1)])
    assert "is proven only where m1.value.tag is 12 or 104" in \
        res.refused[0][1]


@pytest.mark.parametrize("bad", [False, True])
def test_a_new_buff_names_a_new_status_of_the_mod(tmp_path, statuses, bad):
    """The buffs are built before the statuses: the new buff was refused,
    since the status wasn't there yet. It goes only when the status goes."""
    k, j, _b = _first(12)
    path = tmp_path / "m.field.json"
    status = {"op": "clone_record", "source_key": min(statuses),
              "new_key": 1990077, "patches": [
                  {"path": "string_key", "new": "My_Status"},
                  *([{"path": "nope", "new": 1}] if bad else [])]}
    buff = {"op": "clone_record", "source_key": k, "new_key": 1990088,
            "patches": [{"path": "string_key", "new": "My_Buff"},
                        {"path": f"buff_data_list[{j}].{BODY}.f00",
                         "new": 1990077}]}
    path.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "m"}, "targets": [
            {"file": "statusinfo.pabgb", "intents": [status]},
            {"file": "buffinfo.pabgb", "intents": [buff]}]}), "utf-8")
    results, served = applied(path)
    if bad:
        assert not served
        (_bi, why), = results["buffinfo.pabgb"].refused
        assert "names statusinfo record 1990077, which this mod adds" in why
        return
    assert not any(r.refused for r in results.values())
    base = lazies("buffinfo")[0].table
    t = C.frame_table(served["buffinfo.staticinfobody"],
                      served["buffinfo.staticinfoheader"], base.fields,
                      base.frame.key_size, table="buffinfo")
    v = C.to_py(t.tree(1990088))["_buffDataList"][j]["m1"]["value"]
    assert struct.unpack_from("<I", v["value"]["v"])[0] == 1990077
