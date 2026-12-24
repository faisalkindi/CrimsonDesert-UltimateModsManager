"""A pack of presets keeps what the player ticked.

Presets that can be installed together aren't locked into "pick one", and
with "Allow multi-select" on, every tick is kept: at import, in the
settings panel and through an update.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cdumm.engine.variant_handler import (
    build_variants_metadata,
    clash_indices,
    detect_clashes,
    detect_conflict_groups,
    import_multi_variant,
    update_variant_selection,
)
from cdumm.storage.database import Database

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _patch(*changes, **extra) -> dict:
    return {"patches": [{"game_file": "gamedata/made_up.bin",
                         "changes": list(changes), **extra}]}


def _at(offset, patched="02 02 02 02", **extra) -> dict:
    n = len(bytes.fromhex(patched))
    return {"offset": offset, "original": "01" * n, "patched": patched,
            **extra}


def _files(folder: Path, datas: dict[str, dict]) -> list[tuple[Path, dict]]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for name, data in datas.items():
        (folder / name).write_text(json.dumps(data), encoding="utf-8")
        out.append((folder / name, data))
    return out


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    d.initialize()
    yield d
    d.close()


def _variants(db, mod_id) -> list[dict]:
    return json.loads(db.connection.execute(
        "SELECT variants FROM mods WHERE id = ?", (mod_id,)).fetchone()[0])


def _on(variants) -> list[str]:
    return [v["filename"] for v in variants if v["enabled"]]


# ── what clashes ─────────────────────────────────────────────────────

def test_ranges_that_only_touch_are_no_clash():
    assert detect_conflict_groups(
        [_patch(_at(100)), _patch(_at(104))]) == [-1, -1]


def test_ranges_that_share_a_byte_clash():
    assert detect_conflict_groups(
        [_patch(_at(100)), _patch(_at(103))]) == [0, 0]


def test_the_same_edit_in_two_presets_is_no_clash():
    assert detect_conflict_groups(
        [_patch(_at(100)), _patch(_at(100))]) == [-1, -1]


def test_hex_offsets_are_read():
    assert detect_conflict_groups(
        [_patch(_at("0x64")), _patch(_at(100, "03 03 03 03"))]) == [0, 0]
    assert detect_conflict_groups(
        [_patch(_at("1F")), _patch(_at(31, "03 03 03 03"))]) == [0, 0]


def test_edits_placed_in_different_records_are_no_clash():
    a = _patch(_at(None, entry="Made_Up_Sword", rel_offset=8))
    b = _patch(_at(None, entry="Made_Up_Shield", rel_offset=8))
    c = _patch(_at(None, "03 03 03 03", entry="Made_Up_Sword", rel_offset=8))
    for d in (a, b, c):
        del d["patches"][0]["changes"][0]["offset"]
    assert detect_clashes([a, b, c]) == [{2}, set(), {0}]


def test_two_inserts_at_one_place_clash():
    ins = {"type": "insert", "offset": 8, "patched": "05"}
    assert detect_conflict_groups([_patch(ins), _patch(ins)]) == [0, 0]


def _f3(op, new) -> dict:
    return {"format": 3, "targets": [{"file": "madeup.pabgb", "intents": [
        {"entry": "Rec", "field": "items", "op": op, "new": new}]}]}


def test_adding_to_the_same_list_is_no_clash():
    assert detect_clashes([
        _f3("list_append", [1]), _f3("list_union", [2]),
        _f3("set", [3])]) == [{2}, {2}, {0, 1}]


def test_only_direct_clashes_lock():
    """A clashes with B and B with C. A and C go together, so the three
    are no radio group; each says what it can't be combined with."""
    chain = [_patch(_at(100)), _patch(_at(102)), _patch(_at(104))]
    assert detect_clashes(chain) == [{1}, {0, 2}, {1}]
    presets = [(Path(f"{n}.json"), d) for n, d in zip("abc", chain)]
    meta = build_variants_metadata(
        presets, initial_selection={Path("a.json"), Path("c.json")})
    assert [v["group"] for v in meta] == [-1, -1, -1]
    assert [v.get("clashes") for v in meta] == [
        ["b.json"], ["a.json", "c.json"], ["b.json"]]
    assert _on(meta) == ["a.json", "c.json"]
    assert clash_indices(meta) == detect_clashes(chain)


def test_plain_alternatives_stay_a_radio_group():
    alts = [_patch(_at(100, f"0{n} 00")) for n in (2, 3, 4)]
    presets = [(Path(f"{n}.json"), d) for n, d in zip("abc", alts)]
    meta = build_variants_metadata(presets, initial_selection={
        Path("b.json"), Path("c.json")})
    assert [v["group"] for v in meta] == [0, 0, 0]
    assert _on(meta) == ["b.json"]


# ── stored ticks ─────────────────────────────────────────────────────

def _import(db, tmp_path, presets, ticked=None, **kw):
    return import_multi_variant(
        presets, tmp_path / "Made Up Pack", tmp_path / "game",
        tmp_path / "mods", db, initial_selection=ticked, **kw)["mod_id"]


def test_allow_multi_select_keeps_every_tick(db, tmp_path):
    presets = _files(tmp_path / "Made Up Pack", {
        f"{n}.json": _patch(_at(100, f"0{i} 00"))
        for i, n in enumerate("abc", 2)})
    ticked = {presets[0][0], presets[2][0]}
    mid = _import(db, tmp_path, presets, ticked, free=True)
    got = _variants(db, mid)
    assert _on(got) == ["a.json", "c.json"]
    assert [v["group"] for v in got] == [-1] * 3
    merged = json.loads(
        (tmp_path / "mods" / str(mid) / "merged.json").read_text("utf-8"))
    assert sum(len(p["changes"]) for p in merged["patches"]) == 2

    # the settings panel keeps them all too
    for v in got:
        v["enabled"] = True
    update_variant_selection(mid, got, tmp_path / "mods", db)
    assert _on(_variants(db, mid)) == ["a.json", "b.json", "c.json"]

    # and so does an update that doesn't ask again
    _import(db, tmp_path, presets, existing_mod_id=mid)
    assert _on(_variants(db, mid)) == ["a.json", "b.json", "c.json"]


def test_settings_panel_keeps_presets_of_a_chain(db, tmp_path):
    presets = _files(tmp_path / "Made Up Pack", {
        "a.json": _patch(_at(100)), "b.json": _patch(_at(102)),
        "c.json": _patch(_at(104))})
    mid = _import(db, tmp_path, presets, {presets[0][0]})
    # as an earlier version stored them: one radio group
    old = _variants(db, mid)
    for v in old:
        v["group"] = 0
        v.pop("clashes", None)
        del v["related"]
    db.connection.execute("UPDATE mods SET variants = ? WHERE id = ?",
                          (json.dumps(old), mid))
    pick = [dict(v, enabled=v["filename"] != "b.json") for v in old]
    update_variant_selection(mid, pick, tmp_path / "mods", db)
    assert _on(_variants(db, mid)) == ["a.json", "c.json"]
    pick = [dict(v, enabled=True) for v in old]
    update_variant_selection(mid, pick, tmp_path / "mods", db)
    assert _on(_variants(db, mid)) == ["a.json", "c.json"]


def test_update_keeps_ticks_of_files_with_one_name(db, tmp_path):
    pack = tmp_path / "Made Up Pack"
    presets = (_files(pack / "Red", {"mod.json": _patch(_at(100))})
               + _files(pack / "Blue", {"mod.json": _patch(_at(200))}))
    mid = _import(db, tmp_path, presets, {presets[1][0]})
    before = _on(_variants(db, mid))
    assert len(before) == 1
    _import(db, tmp_path, presets, existing_mod_id=mid)
    assert _on(_variants(db, mid)) == before


# ── the choice window and the settings panel ─────────────────────────

@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def test_window_unticks_only_what_clashes(app, tmp_path):
    from PySide6.QtWidgets import QCheckBox, QWidget

    from cdumm.gui.preset_picker import PresetPickerDialog
    presets = _files(tmp_path / "p", {
        "a.json": _patch(_at(100)), "b.json": _patch(_at(102)),
        "c.json": _patch(_at(104))})
    host = QWidget()
    dlg = PresetPickerDialog(presets, host)
    a, b, c = dlg._widgets
    assert all(isinstance(w, QCheckBox) for w in (a, b, c))
    a.setChecked(True)
    c.setChecked(True)
    assert a.isChecked() and c.isChecked()
    b.setChecked(True)
    assert [w.isChecked() for w in (a, b, c)] == [False, True, False]
    assert not dlg.allow_all


def test_settings_panel_unticks_only_what_clashes(app, tmp_path):
    from cdumm.gui.components.config_panel import ConfigPanel
    meta = build_variants_metadata(
        [(Path("a.json"), _patch(_at(100))),
         (Path("b.json"), _patch(_at(102))),
         (Path("c.json"), _patch(_at(104)))],
        initial_selection={Path("a.json"), Path("c.json")})
    panel = ConfigPanel()
    panel.show_variant_mod(1, "Made Up", "", "", "active", meta)
    w = panel._variant_widgets
    assert [w[i].isChecked() for i in range(3)] == [True, False, True]
    w[1].setChecked(True)
    assert [w[i].isChecked() for i in range(3)] == [False, True, False]


def _big(i: int, n: int = 7000, last: int | None = None) -> dict:
    """``n`` changes, the same in every preset but the last one."""
    return _patch(*(_at(k * 8, f"02 {k % 250:02x} 02 "
                        f"{last if k == n - 1 and last else 1:02x}")
                    for k in range(n)))


def test_big_presets_are_compared_at_once():
    import time
    start = time.perf_counter()
    late = detect_clashes([_big(i, last=i + 2) for i in range(20)])
    same = detect_clashes([_big(i) for i in range(20)])
    apart = detect_clashes([_patch(*(
        _at(k * 80 + 4 * i) for k in range(7000))) for i in range(20)])
    assert time.perf_counter() - start < 30     # was minutes for each
    assert late[0] == set(range(1, 20))
    assert not any(same) and not any(apart)


def test_relations_are_worked_out_once(tmp_path):
    """The settings panel stores them for a mod of an earlier version."""
    from cdumm.engine.variant_handler import regroup_variants
    files = _files(tmp_path, {"a.json": _patch(_at(100)),
                              "b.json": _patch(_at(104))})
    old = [{"filename": f.name, "group": 0, "enabled": True}
           for f, _d in files]
    assert regroup_variants(old, tmp_path)
    assert [v["group"] for v in old] == [-1, -1]
    assert not regroup_variants(old, tmp_path)
