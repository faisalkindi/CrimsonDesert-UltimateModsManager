"""What an update does with the cards of a mod, and what a pick keeps.

A new version often carries its version number in its file names, moves a
JSON file to a card of its own, or leaves a part out for a while. The
cards are found again, keep their on/off state, and where CDUMM can't tell
or takes something away it says so. A pick among the JSON files of a drop
doesn't lose the drop's other parts.

Same synthetic game and made-up mods as ``test_import_keeps_every_part``;
the window tests use the bench of ``test_import_context_without_worker``.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

import cdumm.gui.fluent_window as fw
import cdumm.gui.preset_picker as pp
from cdumm.engine import import_handler as I
from cdumm.engine import mod_companions as MC
from cdumm.engine.snapshot_manager import SnapshotManager
from tests.test_import_context_without_worker import (
    _CancelPicker,
    _FakeProc,
    _PickFirstFolder,
    _TickAllPresets,
    env,  # noqa: F401 - fixture
)
from tests.test_import_keeps_every_part import (
    LAYOUTS,
    _byte_patch,
    _f3,
    _pack,
)
from tests.test_import_updates_the_right_card import (
    THING,
    TWO,
    _hand_over,
    _on,
    _run,
    _value,
)
from tests.test_new_files_beside_field_json import (
    DATA,
    NEW,
    _bench,
    added,
)

V1 = {"helmet_v1.field.json": _f3("Helmet Colours 1.0", 1),
      "sword_v1.field.json": _f3("Sword Damage 1.0", 2)}
V2 = {"helmet_v2.field.json": _f3("Helmet Colours 2.0", 11),
      "sword_v2.field.json": _f3("Sword Damage 2.0", 12)}
OVERLAYS = {k: v for k, v in LAYOUTS.items() if k != "bytes"}
STACK = {"stack_2x.field.json": _f3("Stack 2x", 1),
         "stack_5x.field.json": _f3("Stack 5x", 2)}


@pytest.fixture(params=["folder", "zip", "7z"])
def bench(request, tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch, request.param)
    yield b
    b.db.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch)
    yield b
    b.db.close()


def _values(b) -> dict[int, tuple[int, int]]:
    """Each card's value and whether it is on."""
    return {i: (_value(b, i), on) for i, on in b.enabled().items()}


# ── a new version with other names ──────────────────────────────────────


def test_a_version_number_in_the_names_is_no_new_part(bench):
    r = bench.drop(V1, name="Bundle")
    _on(bench)
    a, b = bench.enabled()
    r = bench.drop(V2, name="Bundle", mod_id=r.mod_id)
    assert r.error is None and r.mod_id == a, r.error
    assert _values(bench) == {a: (11, 1), b: (12, 1)}
    assert "no longer" not in r.info and "could not tell" not in r.info
    assert bench.db.connection.execute(
        "SELECT file, mod_id FROM mod_companions ORDER BY file"
    ).fetchall() == [(f, i) for f, i in zip(V2, (a, b), strict=True)]


@pytest.mark.parametrize("window", [False, True], ids=["row", "window"])
@pytest.mark.parametrize("files", [LAYOUTS["cb"], {}], ids=["cb", "bundle"])
def test_cards_from_before_they_were_recorded(folder, files, window):
    r = folder.drop({**files, **V1}, name="Bundle")
    _on(folder)
    _run(folder, "DELETE FROM mod_companions")
    new = folder.drop({**files, **V2}, name="Bundle",
                      mod_id=None if window else r.mod_id)
    if window:
        assert _hand_over(folder, r.mod_id, new.mod_id,
                          "Helmet Colours").state_goes_on
        _run(folder, "UPDATE mods SET enabled = 1 WHERE id = ?", new.mod_id)
    assert set(folder.enabled().values()) == {1}
    assert len(folder.cards()) == (3 if files else 2)
    assert [_value(folder, c[0]) for c in folder.cards() if c[2]] == [11, 12]


def test_no_card_gets_another_ones_file(folder):
    r = folder.drop(V1, name="Bundle")
    _on(folder)
    a, b = folder.enabled()
    folder.drop({"new_sword.field.json": _f3("Sword Damage 2.0", 12),
                 "zz_helmet.field.json": _f3("Helmet Colours 2.0", 11)},
                name="Bundle", mod_id=r.mod_id)
    assert _values(folder) == {a: (11, 1), b: (12, 1)}


@pytest.mark.parametrize("files", LAYOUTS.values(), ids=LAYOUTS)
def test_renamed_parts_of_an_overlay_keep_their_cards(folder, files):
    r = folder.drop({**files, **V1})
    _on(folder)
    _main, a, b = folder.enabled()
    folder.drop({**files, **V2}, mod_id=r.mod_id)
    assert folder.enabled() == {r.mod_id: 1, a: 1, b: 1}
    assert (_value(folder, a), _value(folder, b)) == (11, 12)


HORSE = {"a.field.json": _f3("Helmet Colours", 11),
         "horse.field.json": _f3("Horse Speed", 12)}


def test_another_part_does_not_go_on_the_card_of_one_that_is_gone(bench):
    r = bench.drop(TWO, name="Bundle")
    _on(bench)
    a, b = bench.enabled()
    r = bench.drop(HORSE, name="Bundle", mod_id=r.mod_id)
    values = _values(bench)
    (new,) = set(values) - {a, b}
    assert values == {a: (11, 1), b: (2, 1), new: (12, 0)}
    assert "could not tell" in r.info and "Sword Damage" in r.info
    assert "horse.field.json" in r.info
    # in the version after that, every file has a card
    r = bench.drop(HORSE, name="Bundle", mod_id=a)
    assert bench.enabled() == {a: 1, b: 0, new: 0}
    assert "no longer has the file" in r.info and "Sword Damage" in r.info


def test_nor_in_the_windows_update(folder):
    old = folder.drop(TWO, name="Bundle")
    _on(folder)
    _a, b = folder.enabled()
    new = folder.drop(HORSE, name="Bundle")
    done = _hand_over(folder, old.mod_id, new.mod_id, "Helmet Colours")
    assert done.unsure == ["Sword Damage"] and not done.replaced
    assert done.state_goes_on and not done.keep_old
    assert folder.enabled()[b] == 1 and len(folder.cards()) == 3


@pytest.mark.parametrize("window", [False, True], ids=["same card", "window"])
@pytest.mark.parametrize("kind", ["f3", "json"])
def test_the_only_patch_of_an_overlay_is_replaced_and_named(
        folder, kind, window):
    make, end = ((_f3, ".field.json") if kind == "f3"
                 else (lambda n, _v: _byte_patch(n), ".json"))
    main = LAYOUTS["cb"]
    r = folder.drop({**main, f"s{end}": make("Sword Damage", 2)})
    _on(folder)
    b = folder.cards()[1][0]
    new = folder.drop({**main, f"h{end}": make("Horse Speed", 3)},
                      mod_id=None if window else r.mod_id)
    if window:
        done = _hand_over(folder, r.mod_id, new.mod_id, "Made Up")
        assert done.replaced == [("Sword Damage", "Horse Speed")]
        said = " ".join(fw._hand_over_notes(done))
    else:
        assert [c[0] for c in folder.cards()] == [r.mod_id, b]
        said = new.info
    assert "Sword Damage" in said and "Horse Speed" in said
    assert len(folder.cards()) == 2
    assert folder.cards()[1][1] != "Sword Damage"
    assert folder.enabled()[folder.cards()[1][0]] == 1


OTHERS = {"cape.field.json": _f3("Cape", 7), "ring.field.json": _f3("Ring", 8)}


def test_cards_nobody_can_tell_the_file_of_stay_on(folder):
    r = folder.drop(TWO, name="Bundle")
    _on(folder)
    a, b = folder.enabled()
    r = folder.drop(OTHERS, name="Bundle", mod_id=r.mod_id)
    assert r.error is None, r.error
    state = _values(folder)
    assert (state[a], state[b]) == ((1, 1), (2, 1)) and len(state) == 4
    assert [v for i, v in state.items() if i not in (a, b)] == [(7, 0), (8, 0)]
    assert "could not tell" in r.info and "Helmet Colours" in r.info
    assert "no longer has the file" not in r.info
    # the version after that has a card for each of its files
    r = folder.drop(OTHERS, name="Bundle", mod_id=a)
    assert len(folder.cards()) == 4
    assert (folder.enabled()[a], folder.enabled()[b]) == (0, 0)


def test_the_same_in_the_windows_update(folder):
    first = folder.drop(TWO, name="Bundle")
    _on(folder)
    a, b = folder.enabled()
    new = folder.drop(OTHERS, name="Bundle")
    done = _hand_over(folder, first.mod_id, new.mod_id, "Helmet Colours")
    assert done.keep_old and not done.state_goes_on and not done.off
    assert sorted(done.unsure) == ["Helmet Colours", "Sword Damage"]
    assert "Sword Damage" in fw._hand_over_notes(done)[0]
    assert (folder.enabled()[a], folder.enabled()[b]) == (1, 1)
    # ... and a renamed one is found
    first = folder.drop(V1, name="Other")
    _run(folder, "UPDATE mods SET enabled = 1, priority = 7")
    new = folder.drop(V2, name="Other")
    done = _hand_over(folder, first.mod_id, new.mod_id, "Helmet Colours")
    assert done.state_goes_on and not done.off and not done.unsure
    sword = folder.db.connection.execute(
        "SELECT mod_id, enabled FROM mod_companions JOIN mods ON id = mod_id "
        "WHERE file = 'sword_v2.field.json'").fetchall()
    assert len(sword) == 1 and sword[0][1] == 1


def test_a_mod_of_one_card_is_replaced(folder):
    r = folder.drop({"a.field.json": _f3("Helmet Colours")}, name="Bundle")
    _on(folder)
    again = folder.drop(OTHERS, name="Bundle", mod_id=r.mod_id)
    assert again.mod_id == r.mod_id
    assert sorted(_values(folder).values()) == [(7, 1), (8, 0)]
    assert "ring.field.json" in again.info
    assert "switched off" in again.info


# ── a part that moves to a card of its own ──────────────────────────────


@pytest.mark.parametrize("files", OVERLAYS.values(), ids=OVERLAYS)
@pytest.mark.parametrize("patch", [
    {"p.json": _byte_patch("Made Up")}, {"p.field.json": _f3("Made Up")}],
    ids=["byte-patch", "field-json"])
def test_a_json_that_moves_takes_its_state_along(bench, patch, files):
    r = bench.drop(patch)
    _run(bench, "UPDATE mods SET enabled = 1, priority = 7")
    r = bench.drop({**files, **patch}, mod_id=r.mod_id)
    assert r.error is None, r.error
    assert bench.db.connection.execute(
        "SELECT enabled, priority, json_source IS NOT NULL FROM mods "
        "ORDER BY id").fetchall() == [(1, 7, 0), (1, 7, 1)]
    assert "switched off" not in r.info


def test_a_mod_that_is_off_stays_off(folder):
    r = folder.drop({"p.field.json": _f3("Made Up")})
    r = folder.drop({**_pack(), "p.field.json": _f3("Made Up")},
                    mod_id=r.mod_id)
    assert set(folder.enabled().values()) == {0}
    assert "switched off" not in r.info


def test_a_part_the_card_never_held_is_off_and_named(folder):
    r = folder.drop(_pack())
    _on(folder)
    r = folder.drop({**_pack(), "p.field.json": _f3("Made Up")},
                    mod_id=r.mod_id)
    assert list(folder.enabled().values()) == [1, 0]
    assert "switched off: p.field.json" in r.info


@pytest.mark.parametrize("window", [False, True], ids=["row", "window"])
def test_game_files_that_move_take_their_state_along(folder, window):
    r = folder.drop({"a.field.json": TWO["a.field.json"], NEW: DATA},
                    name="Bundle")
    _on(folder)
    new = folder.drop({**TWO, NEW: DATA}, name="Bundle",
                      mod_id=None if window else r.mod_id)
    if window:
        _hand_over(folder, r.mod_id, new.mod_id, "Helmet Colours")
    files = next(c for c in folder.cards() if c[3])
    assert folder.enabled()[files[0]] == 1


# ── game files a version comes without ──────────────────────────────────


@pytest.mark.parametrize("files", [
    {NEW: DATA, THING: b"modded"}, {THING: b"modded"}], ids=["new", "loose"])
@pytest.mark.parametrize("kept", [True, False], ids=["kept", "older-card"])
def test_files_a_lone_json_takes_off_are_named(
        folder, tmp_path, files, kept):
    r = folder.drop({"x.field.json": _f3("Made Up"), **files})
    if not kept:
        I._remove_tree(I._card_files_dir(
            folder.game.cdmods / "deltas", r.mod_id))
    p = tmp_path / "Made Up.json"
    p.write_text(_f3("Made Up", 9), encoding="utf-8")
    r = I.import_from_natt_format_3(
        p, folder.game.dir, folder.db, SnapshotManager(folder.db),
        folder.game.cdmods / "deltas", existing_mod_id=r.mod_id)
    assert r.error is None, r.error
    assert THING in r.info and "taken off this card" in r.info
    assert (NEW in r.info) == (kept and NEW in files)


def test_files_an_archive_comes_without_are_named(bench):
    r = bench.drop({"x.field.json": _f3("Made Up"), NEW: DATA,
                    THING: b"modded"})
    r = bench.drop({"x.field.json": _f3("Made Up", 2), NEW: DATA},
                   mod_id=r.mod_id)
    note = next(x for x in r.info.splitlines() if "taken off" in x)
    assert "1 game file(s)" in note and THING in note and NEW not in note
    r = bench.drop({"x.field.json": _f3("Made Up", 3), NEW: DATA},
                   mod_id=r.mod_id)
    assert "taken off" not in r.info


def test_the_windows_update_names_them_too(folder, monkeypatch):
    said = []
    monkeypatch.setattr(fw, "QWidget", object)
    monkeypatch.setattr(fw.InfoBar, "warning",
                        lambda **k: said.append(k["content"]))
    r = folder.drop({"x.field.json": _f3("Made Up"), NEW: DATA})
    new = folder.drop({"x.field.json": _f3("Made Up", 2)})
    _hand_over(folder, r.mod_id, new.mod_id, "Made Up")
    assert len(said) == 1 and NEW in said[0]


# ── a part that is missing for one version ──────────────────────────────


def test_a_part_that_is_back_goes_on_again(folder):
    r = folder.drop(TWO, name="Bundle")
    _on(folder)
    a, b = folder.enabled()
    folder.drop({"b.field.json": TWO["b.field.json"]}, name="Bundle",
                mod_id=a)
    assert folder.enabled() == {a: 0, b: 1}
    r = folder.drop(TWO, name="Bundle", mod_id=a)
    assert folder.enabled() == {a: 1, b: 1}
    assert "Switched on again" in r.info and "Helmet Colours" in r.info


def test_a_part_the_user_switched_off_stays_off(folder):
    folder.drop(TWO, name="Bundle")
    _on(folder)
    a, b = folder.enabled()
    folder.drop({"b.field.json": TWO["b.field.json"]}, name="Bundle",
                mod_id=a)
    folder.mm.set_enabled(a, True)
    folder.mm.set_enabled(a, False)
    r = folder.drop(TWO, name="Bundle", mod_id=a)
    assert folder.enabled() == {a: 0, b: 1}
    assert "Switched on" not in r.info


def test_an_overlay_that_is_back_goes_on_again(folder):
    files = {**LAYOUTS["cb"], "x.field.json": _f3("Made Up")}
    r = folder.drop(files)
    _on(folder)
    a, b = folder.enabled()
    folder.drop({"x.field.json": _f3("Made Up", 2)}, mod_id=a)
    assert folder.enabled() == {a: 0, b: 1}
    r = folder.drop(files, mod_id=a)
    assert r.mod_id == a and folder.enabled() == {a: 1, b: 1}


def test_a_part_that_is_back_in_the_windows_update(folder):
    first = folder.drop(TWO, name="Bundle")
    _on(folder)
    new = folder.drop({"a.field.json": TWO["a.field.json"]}, name="Bundle")
    b = folder.cards()[1][0]
    assert _hand_over(folder, first.mod_id, new.mod_id, "Helmet Colours").off
    _run(folder, "UPDATE mods SET enabled = 1 WHERE id = ?", new.mod_id)
    third = folder.drop(TWO, name="Bundle")
    done = _hand_over(folder, new.mod_id, third.mod_id, "Helmet Colours")
    assert not done.off and len(folder.cards()) == 2
    second = next(i for i in folder.enabled() if i != third.mod_id)
    assert second != b and folder.enabled()[second] == 1


# ── the mod's first card is removed ─────────────────────────────────────


def test_a_bundle_without_its_first_card_is_still_one_mod(
        folder, tmp_path):
    folder.drop({**TWO, NEW: DATA}, name="Bundle")
    _on(folder)
    a, b, files = (c[0] for c in folder.cards())
    folder.mm.remove_mod(a)
    assert MC.primary_of(folder.db, files) == b
    r = folder.drop({**TWO, NEW: DATA + b"2"}, name="Bundle", mod_id=b)
    assert r.error is None, r.error
    assert [c[0] for c in folder.cards()] == [b, files]
    assert folder.enabled() == {b: 1, files: 1}
    assert "you removed the card(s): a.field.json" in r.info
    # only the game files are left
    folder.mm.remove_mod(b)
    folder.drop({**TWO, NEW: DATA}, name="Bundle", mod_id=files)
    assert sum(c[3] for c in folder.cards()) == 1
    assert folder.enabled()[files] == 1
    assert added(folder, tmp_path) == {files: [NEW]}


# ── versions of one mod, with other files beside them ───────────────────


@pytest.mark.parametrize("extra", [
    {}, {NEW: DATA}, {"preview.mp4": b"v"}, {"credits.xml": b"<a/>"}],
    ids=["none", "prefab", "video", "xml"])
def test_versions_in_a_folder_with_other_files(bench, extra):
    r = bench.drop({**STACK, **extra}, name="Stack")
    assert r.error is None, r.error
    cards = bench.cards()
    assert len(cards) == (2 if NEW in extra else 1)
    assert json.loads(bench.db.connection.execute(
        "SELECT variants FROM mods WHERE id = ?",
        (r.mod_id,)).fetchone()[0])
    assert all(Path(n).name in r.info for n in extra)


# ── the window ──────────────────────────────────────────────────────────


def _put(root: Path, files: dict) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return root


def _zip(path: Path, files: dict) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for rel, data in files.items():
            z.writestr(rel, data)
    return path


def _worker_gets(e) -> dict[str, bytes] | str | None:
    if not _FakeProc.instances:
        return None
    args = _FakeProc.instances[-1].args
    p = Path(args[args.index("import") + 1])
    if p.is_file():
        return p.name
    return {f.relative_to(p).as_posix(): f.read_bytes()
            for f in p.rglob("*") if f.is_file()}


@pytest.fixture
def said(env, monkeypatch) -> list[str]:  # noqa: F811
    out: list[str] = []
    monkeypatch.setattr(fw.InfoBar, "warning", staticmethod(lambda **k: out.append(k["content"])))
    return out


class _First:
    def __init__(self, presets, parent=None, **_kwargs):
        self.selected_presets = [presets[0]]

    def exec(self):
        return True


class _KeepFast:
    """The option picker: only the change labelled [Speed]."""

    def __init__(self, data, parent=None, **_kwargs):
        self.selected_labels = None
        self.selected_data = json.loads(json.dumps(
            {k: v for k, v in data.items() if not k.startswith("_")}))
        c = self.selected_data["patches"][0]["changes"]
        c[:] = [x for x in c if "Speed" in x["label"]]

    def exec(self):
        return True


@pytest.mark.parametrize("extra", [
    {}, {"gamedata/thing.prefab": b"m"}, {"preview.mp4": b"v"}],
    ids=["none", "prefab", "video"])
def test_the_window_lets_a_folder_of_versions_through(
        env, monkeypatch, extra):  # noqa: F811
    seen = []

    class Pick(_PickFirstFolder):
        def __init__(self, folders, parent=None, **_kwargs):
            super().__init__(folders)
            seen.append(len(folders))
    monkeypatch.setattr(pp, "FolderVariantDialog", Pick)
    env.win._import_with_prechecks(_put(env.drops / "Stack", STACK | extra))
    got = _worker_gets(env)
    if extra:
        assert seen == [] and set(got) == {*STACK, *extra}
    else:
        assert seen == [2] and set(got) == {"stack_2x.field.json"}


PARTS = {**_pack(), "x.field.json": _f3("X"), THING: b"m"}
JSONS = {"a.json": _byte_patch("Aye"), "b.json": _byte_patch("Bee", b"U")}


@pytest.mark.parametrize("kind", ["zip", "folder"])
def test_a_picked_json_brings_the_rest_along(
        env, monkeypatch, said, kind):  # noqa: F811
    monkeypatch.setattr(pp, "PresetPickerDialog", _First)
    drop = (_zip(env.drops / "Mix.zip", PARTS | JSONS) if kind == "zip"
            else _put(env.drops / "Mix", PARTS | JSONS))
    env.win._import_with_prechecks(drop)
    got = _worker_gets(env)
    assert set(got) == {*PARTS, "a.json"}
    assert got[THING] == b"m" and said == []
    assert json.loads(got["a.json"]) == json.loads(JSONS["a.json"])
    if kind == "folder":
        assert (drop / "a.json").read_text() == JSONS["a.json"]
        assert (drop / "b.json").is_file()
    args = _FakeProc.instances[-1].args
    whole = Path(args[args.index("import") + 1])
    assert whole.name == "Mix"
    # the options belong to the card of the JSON, not to the pack's
    con = env.db.connection
    con.execute("INSERT INTO mods (id, name, mod_type) VALUES "
                "(41, 'Mix', 'paz'), (42, 'Aye', 'paz')")
    con.execute("INSERT INTO mod_companions (primary_id, kind, file, mod_id) "
                "VALUES (41, 'json', 'a.json', 42)")
    con.commit()
    _FakeProc.instances[-1].worker_done(
        {"type": "done", "name": "Mix", "mod_id": 41})
    assert con.execute("SELECT id, configurable, source_path FROM mods "
                       "ORDER BY id").fetchall() == [
                           (41, 0, None), (42, 1, str(drop))]
    assert not whole.parent.exists()


@pytest.mark.parametrize("kind", ["zip", "folder"])
@pytest.mark.parametrize("rest", [{}, PARTS], ids=["alone", "with parts"])
@pytest.mark.parametrize("pick", [_First, _TickAllPresets],
                         ids=["one", "several"])
def test_a_plugin_beside_a_picked_json_is_installed(
        env, monkeypatch, said, kind, rest, pick):  # noqa: F811
    """From a folder with more than the JSON files, the worker stages them."""
    seen = []
    monkeypatch.setattr(pp, "PresetPickerDialog", pick)
    monkeypatch.setattr(
        I, "install_companion_asis",
        lambda root, *_a, **_k: seen.append(
            [p.name for p in Path(root).rglob("*.asi")]))
    for name in ("_warn_asi_unsupported", "_warn_asi_skipped"):
        monkeypatch.setattr(env.win, name, None, raising=False)
    files = rest | JSONS | {"bin/m.asi": b"MZ"}
    env.win._import_with_prechecks(
        _zip(env.drops / "Mix.zip", files) if kind == "zip"
        else _put(env.drops / "Mix", files))
    if kind == "folder" and rest and pick is _First:
        assert seen == [] and "bin/m.asi" in _worker_gets(env)
    else:
        assert seen == [["m.asi"]]


def test_a_plugin_beside_the_json_whose_options_are_picked(
        env, monkeypatch):  # noqa: F811
    doc = json.loads(_byte_patch("Aye"))
    c = doc["patches"][0]["changes"]
    c[0]["label"] = "[Speed] fast"
    c.append({**c[0], "offset": 4, "label": "[Stamina] more"})
    monkeypatch.setattr(pp, "TogglePickerDialog", _KeepFast)
    seen = []
    monkeypatch.setattr(I, "gather_loose_loaders", lambda paths, *_a: (
        seen.extend(Path(p).name for p in paths), (None, []))[1])
    monkeypatch.setattr("cdumm.asi.asi_manager.asi_supported",
                        lambda *_a: True)
    env.win._import_with_prechecks(_put(env.drops / "Mix", {
        "a.json": json.dumps(doc), "cam.asi": b"MZ"}))
    assert _worker_gets(env) == "Mix.json"
    _FakeProc.instances[-1].worker_done(
        {"type": "done", "name": "Aye", "mod_id": 1})
    assert seen == ["cam.asi"]


@pytest.mark.parametrize("ok", [True, False], ids=["picked", "cancelled"])
def test_two_picks_in_a_row_leave_no_folder(
        env, tmp_path, monkeypatch, ok):  # noqa: F811
    import tempfile
    doc = json.loads(JSONS["a.json"])
    c = doc["patches"][0]["changes"]
    c[0]["label"] = "[Speed] fast"
    c.append({**c[0], "offset": 4, "label": "[Stamina] more"})
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(pp, "PresetPickerDialog", _First)
    monkeypatch.setattr(pp, "TogglePickerDialog",
                        _KeepFast if ok else _CancelPicker)
    env.win._import_with_prechecks(_zip(
        env.drops / "Mix.zip", PARTS | JSONS | {"a.json": json.dumps(doc)}))
    if ok:
        got = _worker_gets(env)
        assert set(got) == {*PARTS, "a.json"}
        assert "Stamina" not in got["a.json"].decode()
        _FakeProc.instances[-1].worker_done(
            {"type": "done", "name": "Mix", "mod_id": 1})
    assert [p.name for p in temp.iterdir()
            if p.name.startswith(fw._TOGGLE_TMP_PREFIX)] == []


def test_only_json_files_still_import_the_picked_one(
        env, monkeypatch, said):  # noqa: F811
    monkeypatch.setattr(pp, "PresetPickerDialog", _First)
    env.win._import_with_prechecks(
        _zip(env.drops / "Mix.zip", JSONS | {"readme.txt": "x"}))
    assert _worker_gets(env) == "a.json" and said == []


def test_ticking_several_names_what_is_left_out(
        env, monkeypatch, said):  # noqa: F811
    monkeypatch.setattr(pp, "PresetPickerDialog", _TickAllPresets)
    env.win._import_with_prechecks(
        _zip(env.drops / "Mix.zip", PARTS | JSONS))
    assert _worker_gets(env) is None and len(env.mm.list_mods()) == 1
    assert len(said) == 1
    assert all(n in said[0] for n in ("x.field.json", THING, "0036/0.paz"))


def test_options_of_one_json_bring_the_rest_along(
        env, monkeypatch):  # noqa: F811
    doc = json.loads(_byte_patch("Aye"))
    c = doc["patches"][0]["changes"]
    c[0]["label"] = "[Speed] fast"
    c.append({**c[0], "offset": 4, "label": "[Stamina] more"})
    monkeypatch.setattr(pp, "TogglePickerDialog", _KeepFast)
    drop = _put(env.drops / "Mix", PARTS | {"a.json": json.dumps(doc)})
    env.win._import_with_prechecks(drop)
    got = _worker_gets(env)
    assert set(got) == {*PARTS, "a.json"}
    assert [x["label"] for x in json.loads(got["a.json"])["patches"][0][
        "changes"]] == ["[Speed] fast"]
    assert json.loads((drop / "a.json").read_text()) == doc


def test_the_nexus_details_stay_on_the_mods_card(env):  # noqa: F811
    con = env.db.connection
    con.execute("INSERT INTO mods (id, name, mod_type, nexus_mod_id, version) "
                "VALUES (41, 'Aye', 'paz', 77, '1'), (42, 'Bee', 'paz', "
                "NULL, '1')")
    con.commit()
    drop = _zip(env.drops / "Mix-77-2-0-1776536785.zip",
                {"b.field.json": _f3("Bee")})
    env.win._existing_mod_id_map = {str(drop): 41}
    env.win._nexus_real_file_id_map = {str(drop): 555}
    env.win._import_with_prechecks(drop)
    _FakeProc.instances[-1].worker_done(
        {"type": "done", "name": "Bee", "mod_id": 42, "update_of": 41})
    assert con.execute("SELECT nexus_mod_id, nexus_real_file_id FROM mods "
                       "ORDER BY id").fetchall() == [(77, 555), (None, None)]


def test_a_dmm_manifest_is_no_broken_mod_file(folder):
    r = folder.drop({"x.field.json": _f3("Made Up"),
                     "dmm_pack.json": '{"name": "Made Up"}'})
    assert "dmm_pack" not in (r.info or "")


# ── the words ───────────────────────────────────────────────────────────

def test_what_an_update_says_is_translated(monkeypatch):
    """Every sentence, as the update writes it, in every language."""
    from types import SimpleNamespace

    from cdumm import i18n
    names = [f"part {i}.prefab" for i in range(8)]      # "; and 2 more"
    monkeypatch.setattr(I, "_shipped_with", lambda _r: set())
    monkeypatch.setattr(I, "files_taken_off", lambda *_a: names)
    monkeypatch.setattr(MC, "settle_unshipped",
                        lambda *_a, **_k: (["Sword"], names))
    monkeypatch.setattr(MC, "settle_state",
                        lambda *_a, **_k: (["Horse"], ["a.field.json"]))
    done = SimpleNamespace(info=None, unsure_kinds=set(), primary_gone=False,
                           primary_unsure=False, mod_id=1)
    I._settle_update(SimpleNamespace(connection=SimpleNamespace(
        commit=lambda: None)), Path(), 1, done, None, [])
    said = [*done.info.split("\n"), I._new_files_note([NEW]),
            "Updated on the card(s) they already had: a.field.json.",
            ("Not imported again, because you removed the card(s): "
             "a.field.json. To have one back, import that file on its own.")]
    assert len(said) == 8, said
    before = i18n.current_language()
    try:
        for f in sorted(i18n.TRANSLATIONS_DIR.glob("*.json")):
            i18n.load(f.stem)
            whole = i18n.localize("\n".join(said)).split("\n")
            for text, shown in zip(said, whole, strict=True):
                if f.stem != "en":
                    assert shown != text and "and 2 more" not in shown, (
                        f.stem, shown)
                assert "{" not in shown
    finally:
        i18n.load(before)
