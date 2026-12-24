"""What CDUMM reads from a pack's folder names and manifests, and the
window that asks which parts to install. All packs here are made up."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

import cdumm.gui.fluent_window as fw
import cdumm.gui.preset_picker as pp
from cdumm.engine import mod_parts as mp
from tests.test_import_context_without_worker import (  # noqa: F401
    _FakeProc,
    _TickAllFolders,
    env,
)


def _json(offset: int, value="01", game_file="gamedata/x.pabgb") -> str:
    return json.dumps({"patches": [{"game_file": game_file, "changes": [
        {"offset": offset, "original": "00", "patched": value}]}]})


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, "utf-8")
    return root


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in files.items():
            zf.writestr(rel, text)
    return path


MAIN = {
    "Main (required)/files/0008/gamedata/x.pabgb": "\0" * 64,
    "Extra Red/r.json": _json(0),
    "Extra Blue/b.json": _json(1),
}
OPTIONS = {
    "files/0008/ui/shared.css": "shared",
    "shared.json": _json(9),
    "[01] Red/ui/colour.css": "red",
    "[02] Blue/ui/colour.css": "blue",
    "licenses/note.txt": "x",
}
LISTED = {
    "dmm_pack.json": json.dumps({"title": "Made Up", "version": "3"}),
    "One/0008/ui/a.css": "a", "One/0008/ui/both.css": "1",
    "Two/0008/ui/b.css": "b", "Two/0008/ui/both.css": "2",
    "Three/0008/ui/c.css": "c",
}
NAMED = {
    "modinfo.json": json.dumps({"title": "Made Up", "variants": {
        "selection": "single", "required": True,
        "options": ["Red", "Blue"]}}),
    "Red/files/0008/ui/colour.css": "red",
    "Blue/files/0008/ui/colour.css": "blue",
}
PLAIN = {"Red/files/0008/ui/red.css": "1",
         "Blue/files/0008/ui/blue.css": "2"}


def _read(tmp_path, files, wrapper="Wrapper/") -> mp.Pack | None:
    return mp.read_pack(_tree(
        tmp_path / "in", {wrapper + k: v for k, v in files.items()}))


# ── reading ──────────────────────────────────────────────────────────

def test_option_folders_are_alternatives_on_shared_files(tmp_path):
    pack = _read(tmp_path, OPTIONS)
    rows = mp.describe(pack, set())
    assert [(r["filename"], r["required"], r["group"]) for r in rows] == [
        (".", True, -1), ("[01] Red", False, 0), ("[02] Blue", False, 0)]
    out = mp.compose(pack, pack.picked(["[02] Blue"]), tmp_path / "out")
    assert {f.name: f.read_text() for f in (out.folder / "files").rglob("*")
            if f.is_file()} == {"shared.css": "shared", "colour.css": "blue"}
    assert out.json_path is not None        # the shared JSON
    for names in ([], ["[01] Red", "[02] Blue"]):
        with pytest.raises(mp.PartsRefused, match="Pick one of"):
            mp.compose(pack, pack.picked(names), tmp_path / "no")


def test_a_listed_pack_combines_everything_and_names_overlaps(tmp_path):
    pack = _read(tmp_path, LISTED)
    assert (pack.title, pack.version, pack.declared) == ("Made Up", "3", True)
    rows = {r["filename"]: r for r in mp.describe(pack, set())}
    assert {r["group"] for r in rows.values()} == {-1}
    assert rows["One"]["overlaps"] == ["Two"]
    assert "overlaps" not in rows["Three"]
    # the lower one in the list counts, as the window says
    out = mp.compose(pack, pack.picked(["One", "Two"]), tmp_path / "out")
    assert (out.folder / "files/0008/ui/both.css").read_text() == "2"


def test_named_variants_are_alternatives(tmp_path):
    rows = mp.describe(_read(tmp_path, NAMED), {"blue"})
    assert [(r["filename"], r["group"], r["enabled"]) for r in rows] == [
        ("Blue", 0, True), ("Red", 0, False)]


def test_folders_nothing_combines_are_no_pack(tmp_path):
    assert _read(tmp_path, PLAIN) is None
    assert not mp.names_suggest_parts(["W/" + n for n in PLAIN])


def test_not_required_is_not_required(tmp_path):
    assert _read(tmp_path, {"A (not required)/a.json": _json(0),
                            "B/b.json": _json(1)}) is None


@pytest.mark.parametrize("files", [MAIN, OPTIONS, LISTED, NAMED, PLAIN])
@pytest.mark.parametrize("wrapper", ["", "Wrapper/", "Outer/Inner/"])
def test_dropping_several_mods_still_asks_about_this_one(
        tmp_path, files, wrapper):
    z = _zip(tmp_path / "p.zip", {wrapper + k: v for k, v in files.items()})
    assert fw._archive_likely_needs_dialog(z)


def test_a_plain_wrapped_mod_does_not_ask(tmp_path):
    z = _zip(tmp_path / "p.zip", {
        "Mod/mod.json": "{}", "Mod/files/0008/ui/a.css": "",
        "Mod/files/0010/ui/b.css": ""})
    assert not fw._archive_likely_needs_dialog(z)


# ── the window ───────────────────────────────────────────────────────

@pytest.fixture
def host():
    from PySide6.QtWidgets import QApplication, QWidget
    _app = QApplication.instance() or QApplication([])
    w = QWidget()
    w.resize(1000, 700)
    yield w


def _kinds(dlg) -> list[str]:
    return [type(w).__name__ for w in dlg._widgets]


def _checked(dlg) -> list[bool]:
    return [w.isChecked() for w in dlg._widgets]


def test_required_part_is_locked_and_several_can_be_ticked(host, tmp_path):
    dlg = pp.FolderVariantDialog([], host, pack=_read(tmp_path, MAIN))
    assert _kinds(dlg) == ["QCheckBox"] * 3
    i = [r["filename"] for r in dlg._rows].index("Main (required)")
    main = dlg._widgets.pop(i)
    assert main.isChecked() and not main.isEnabled()
    assert _checked(dlg) == [False, False]
    for w in dlg._widgets:
        w.setChecked(True)
    assert _checked(dlg) == [True, True]
    dlg._widgets.insert(i, main)
    dlg._on_yesButton_clicked()
    assert set(dlg.selected_parts) == {
        "Main (required)", "Extra Red", "Extra Blue"}


def test_update_keeps_ticks_and_says_what_changed(host, tmp_path):
    from qfluentwidgets import BodyLabel
    pack = _read(tmp_path, MAIN)
    dlg = pp.FolderVariantDialog(
        [], host, pack=pack, ticked={"Main (required)", "Extra Blue"},
        known=["Main (required)", "Extra Blue", "Extra Green"])
    assert {r["filename"]: w.isChecked() for r, w in
            zip(dlg._rows, dlg._widgets, strict=True)} == {
        "Main (required)": True, "Extra Blue": True, "Extra Red": False}
    text = " ".join(w.text() for w in dlg.findChildren(BodyLabel))
    assert "Extra Red" in text and "Extra Green" in text


def test_only_alternatives_are_radio_buttons(host, tmp_path):
    dlg = pp.FolderVariantDialog([], host, pack=_read(tmp_path, OPTIONS))
    assert _kinds(dlg) == ["QCheckBox", "QRadioButton", "QRadioButton"]
    assert _checked(dlg) == [True, True, False]
    dlg._widgets[2].setChecked(True)
    assert _checked(dlg) == [True, False, True]


def test_overlap_is_shown_while_both_are_ticked(host, tmp_path):
    dlg = pp.FolderVariantDialog([], host, pack=_read(tmp_path, LISTED))
    assert _checked(dlg) == [False, True, False]    # One, Three, Two
    assert dlg._warning.text() == ""
    dlg._widgets[0].setChecked(True)
    dlg._widgets[2].setChecked(True)
    assert "One" in dlg._warning.text() and "Two" in dlg._warning.text()
    dlg._widgets[0].setChecked(False)
    assert dlg._warning.text() == ""


def test_unnamed_folders_go_by_what_they_change(host, tmp_path):
    root = _tree(tmp_path / "in", {
        "A/a.json": _json(0, "01"), "B/b.json": _json(0, "02"),
        "C/c.json": _json(1)})
    dlg = pp.FolderVariantDialog([root / "A", root / "C"], host)
    assert _kinds(dlg) == ["QCheckBox"] * 2 and _checked(dlg) == [True, True]

    dlg = pp.FolderVariantDialog([root / n for n in "ABC"], host)
    assert _kinds(dlg) == ["QCheckBox"] * 3
    assert _checked(dlg) == [True, False, True]
    dlg._widgets[1].setChecked(True)
    assert _checked(dlg) == [False, True, True]

    dlg = pp.FolderVariantDialog([root / "A", root / "B"], host)
    assert _kinds(dlg) == ["QRadioButton"] * 2
    dlg._override_btn.click()
    assert _kinds(dlg) == ["QCheckBox"] * 2
    for w in dlg._widgets:
        w.setChecked(True)
    dlg._on_yesButton_clicked()
    assert dlg.selected_paths == [root / "A", root / "B"]


# ── a drop, from the window to the worker ────────────────────────────

class _Ticks:
    """The choice window: ticks what the test says and notes what it was
    given."""
    want: list[str] = []  # noqa: RUF012
    seen: dict = {}  # noqa: RUF012

    def __init__(self, folders, parent=None, **k):
        _Ticks.seen = k
        self.selected_parts = list(self.want)
        self.selected_paths = []

    def exec(self):
        return bool(self.want)


def _drop(e, monkeypatch, files, want, name="Made Up Pack.zip") -> Path:
    monkeypatch.setattr(pp, "FolderVariantDialog", _Ticks)
    _Ticks.want, _Ticks.seen = want, {}
    z = _zip(e.drops / name, files)
    e.win._import_with_prechecks(z)
    return z


def _choice_given_to_worker() -> dict:
    path = next(a for a in _FakeProc.instances[-1].args
                if str(a).endswith(mp.PARTS_FILE))
    return {**json.loads(Path(path).read_text("utf-8")), "file": Path(path)}


def test_drop_asks_once_and_installs_one_mod(env, monkeypatch):  # noqa: F811
    e = env
    _drop(e, monkeypatch, MAIN, ["Main (required)", "Extra Red"])
    assert len(_FakeProc.instances) == 1
    choice = _choice_given_to_worker()
    assert choice["parts"] == ["Main (required)", "Extra Red"]
    assert choice["title"] == "Made Up Pack"
    assert (Path(choice["root"]) / "Extra Blue").is_dir()

    c = e.db.connection
    mid = c.execute(
        "INSERT INTO mods (name, mod_type, priority) "
        "VALUES ('Made Up Pack', 'paz', 1)").lastrowid
    c.commit()
    _FakeProc.instances[-1].worker_done(
        {"type": "done", "name": "Made Up Pack", "mod_id": mid})
    assert c.execute("SELECT drop_name FROM mods").fetchall() == [
        ("Made Up Pack.zip",)]
    assert not choice["file"].exists()      # the extracted copy is gone


def test_cancelling_installs_nothing(env, monkeypatch):  # noqa: F811
    _drop(env, monkeypatch, MAIN, [])
    assert _FakeProc.instances == []


def test_an_update_starts_from_the_old_ticks(env, monkeypatch):  # noqa: F811
    e = env
    parts = [{"filename": "Main (required)", "enabled": True},
             {"filename": "Extra Blue", "enabled": True},
             {"filename": "Extra Old", "enabled": False}]
    c = e.db.connection
    c.execute("INSERT INTO mods (name, mod_type, priority, version, parts) "
              "VALUES ('Made Up Pack', 'paz', 1, '1', ?)",
              (json.dumps(parts),))
    c.commit()
    _drop(e, monkeypatch, MAIN, ["Main (required)"], "Made Up Pack v2.zip")
    assert _Ticks.seen["ticked"] == {"Main (required)", "Extra Blue"}
    assert _Ticks.seen["known"] == [p["filename"] for p in parts]


def test_archives_of_one_number_stay_separate_mods(
        env, monkeypatch, tmp_path):  # noqa: F811
    """They can't be one mod, so the folder picker asks as before."""
    files = {"dmm_pack.json": "{}"}
    for n in ("One", "Two"):
        files |= {f"{n}/0036/0.paz": n, f"{n}/0036/0.pamt": n}
    seen = []

    class _Folders(_TickAllFolders):
        def __init__(self, folders, parent=None, **k):
            seen.append((k.get("pack"), [f.name for f in folders]))
            self.selected_paths = folders[:1]
    monkeypatch.setattr(pp, "FolderVariantDialog", _Folders)
    env.win._import_with_prechecks(_zip(env.drops / "Pair.zip", files))
    assert seen == [(None, ["One", "Two"])]


# Changes to a data table's fields and byte patches can't share a card.
MIX = {
    "Main (required)/m.field.json": json.dumps({
        "format": 3, "modinfo": {"title": "Core"},
        "target": "formationinfo.pabgb", "intents": [
            {"key": 1, "field": "x", "op": "set", "new": 2}]}),
    "Extra/p.json": _json(0), "Other/o.json": _json(8)}


def test_a_part_that_cannot_join_becomes_a_mod_of_its_own(
        env, monkeypatch):  # noqa: F811
    """As when each folder was a mod: ticking it must not stop the rest."""
    e, said = env, []
    monkeypatch.setattr(fw.InfoBar, "info", lambda **k: said.append(
        k["content"]))
    _drop(e, monkeypatch, MIX, ["Main (required)", "Extra"])
    choice = _choice_given_to_worker()
    assert choice["parts"] == ["Main (required)"]
    assert len(said) == 1 and "Extra" in said[0] and "Main" not in said[0]
    queued, = e.win._import_queue
    assert queued.name == "Extra"
    # it outlives the pack's own copy, and is imported like any other mod
    import shutil
    shutil.rmtree(choice["file"].parent)
    assert (queued / "p.json").is_file()
    e.win._active_worker = None
    e.win._import_with_prechecks(queued)
    assert str(queued) in _FakeProc.instances[-1].args


def test_nothing_is_split_off_that_can_join(tmp_path):
    """A byte patch is made in a file another ticked part brings."""
    game_file = "gamedata/thing.bin"
    pack = _read(tmp_path, {**MIX, "Extra/p.json": _json(
        0, game_file=game_file), f"Zed/files/{game_file}": "0123"})
    both = ["Main (required)", "Extra", "Zed"]
    assert mp.split_ticks(pack, both, None) == (both, [])
    for want in (both, ["Main (required)", "Extra"]):
        names, alone = mp.split_ticks(pack, [*want, "Other"], None)
        assert names == [n for n in want if n != "Extra" or "Zed" in want]
        assert "Other" in [p.name for p in alone]


def test_required_parts_that_cannot_join_stay_separate_mods(tmp_path):
    pack = _read(tmp_path, {**MIX, "Main (required)/p.json": _json(4)})
    assert mp.part_clashes(pack) is None


def test_an_alternative_that_cannot_join_goes_to_the_folder_picker(
        env, monkeypatch):  # noqa: F811
    """Left out of the mod, the choice it stands for would have no pick."""
    files = {"a.field.json": MIX["Main (required)/m.field.json"],
             "[01] One/x.field.json": MIX["Main (required)/m.field.json"],
             "[02] Two/p.json": _json(0)}
    pack = _read(env.drops, files)
    two = next(p.name for p in pack.parts if "Two" in p.name)
    assert mp.split_ticks(pack, [two], None) is None


# ── the settings panel ───────────────────────────────────────────────

def test_panel_locks_the_required_part(host, tmp_path):
    from cdumm.gui.components.config_panel import ConfigPanel
    rows = mp.describe(_read(tmp_path, MAIN), {"extra blue"})
    panel = ConfigPanel()
    panel.show_variant_mod(1, "Made Up", "", "", "active", rows)
    by_name = {r["filename"]: panel._variant_widgets[i]
               for i, r in enumerate(rows)}
    assert by_name["Main (required)"].isChecked()
    assert not by_name["Main (required)"].isEnabled()
    by_name["Extra Red"].setChecked(True)
    assert by_name["Extra Blue"].isChecked()


def test_changing_the_choice_goes_through_the_stored_pack(
        host, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from cdumm.gui.pages.mods_page import ModsPage
    root = tmp_path / "sources" / "7"
    mp.write_choice(root / mp.PARTS_FILE, ["Extra Red"])
    db = SimpleNamespace(connection=SimpleNamespace(execute=lambda *_a: (
        SimpleNamespace(fetchone=lambda: ('[{"filename": "Extra Red"}]',)))))
    launched = []
    window = SimpleNamespace(
        _launch_import_worker=lambda p, existing_mod_id: launched.append(
            (json.loads(p.read_text("utf-8")), existing_mod_id)))
    page = SimpleNamespace(
        _mod_manager=SimpleNamespace(list_mods=lambda: [
            {"id": 7, "name": "Renamed", "priority": 4, "enabled": 1,
             "group_id": 2, "drop_name": "Made Up.zip"}]),
        _db=db, _cdmods_root=lambda: tmp_path, window=lambda: window,
        _config_panel=SimpleNamespace(close_panel=lambda: None))
    page._change_parts = lambda *a: ModsPage._change_parts(page, *a)
    ModsPage._on_variants_apply(page, 7, [
        {"filename": "Extra Red", "enabled": False},
        {"filename": "Extra Blue", "enabled": True}])
    assert launched == [({"parts": ["Extra Blue"], "root": str(root),
                          "title": "Renamed"}, 7)]
    assert (window._update_priority, window._update_enabled,
            window._update_group_id) == (4, 1, 2)


def test_refusals_are_shown_in_the_users_language(tmp_path):
    from cdumm import i18n
    pack = _read(tmp_path, {**MAIN, "Extra Bad/x.json": json.dumps(
        {"patches": [{"game_file": "gamedata/x.pabgb", "changes": [
            {"offset": 0, "original": "77", "patched": "01"}]}]})})
    texts = []
    for names in (["Extra Bad"],):
        with pytest.raises(mp.PartsRefused) as e:
            mp.compose(pack, pack.picked(names), tmp_path / "out")
        texts.append(str(e.value))
    texts.append(str(mp._not_one_mod("Extra Red", "Extra Blue")))
    try:
        i18n.load("de")
        for text in texts:
            said = i18n.localize(text)
            assert said != text and "Extra" in said and "the" not in said
    finally:
        i18n.load("en")


# ── what "required" and "pick one" are read from ─────────────────────

@pytest.mark.parametrize("name", [
    "Main (required)", "[Required] Main", "Main - REQUIRED", "01 Required"])
def test_a_part_marked_required(tmp_path, name):
    files = {f"{name}.json": _json(0), "Extra.json": _json(1)}
    pack = _read(tmp_path, files)
    assert [p.name for p in pack.parts if p.required] == [f"{name}.json"]
    assert mp.names_suggest_parts(list(files))
    label = next(p.label for p in pack.parts if p.required)
    assert "Main" not in name or label == "Main"


@pytest.mark.parametrize("names", [
    ["Required XP x2", "Required XP x5", "Required XP x10"],
    ["No Level Required x2", "No Level Required x5"],
    ["Standard - no loader required", "Plus - ASI loader required"],
    # marked, but only one of them can have its way
    ["x2 (required)", "x5 (required)", "Extra"],
])
def test_required_is_not_read_into_plain_alternatives(
        env, monkeypatch, tmp_path, names):  # noqa: F811
    files = {f"{n}.json": _json(0 if "x" in n[-3:] or "x" in n[:2] else 9 + i,
                                f"0{i + 1}") for i, n in enumerate(names)}
    assert _read(tmp_path, files) is None
    asked = []

    class _Presets:
        def __init__(self, presets, parent=None, **_k):
            asked.append(sorted(p.stem for p, _d in presets))
            self.selected_presets = []

        def exec(self):
            return False
    monkeypatch.setattr(pp, "PresetPickerDialog", _Presets)
    env.win._import_with_prechecks(_zip(env.drops / "XP.zip", files))
    assert asked == [sorted(names)]


def test_only_required_parts_are_no_choice(tmp_path):
    assert _read(tmp_path, {"A (required).json": _json(0),
                            "B (required).json": _json(1)}) is None


SPEEDS = {
    "dmm_pack.json": json.dumps({"title": "Made Up"}),
    "Main (required)/m.json": _json(20),
    "Speed x2/s.json": _json(0, "02"),
    "Quiet/q.json": _json(1),
    "Speed x5/s.json": _json(0, "05"),
    "Wide/w.json": json.dumps({"patches": [{
        "game_file": "gamedata/x.pabgb", "changes": [
            {"offset": 0, "original": "0000", "patched": "0909"}]}]}),
}


def test_listed_alternatives_are_one_choice_that_can_be_skipped(tmp_path):
    pack = _read(tmp_path, SPEEDS)
    rows = mp.describe(pack, set())
    assert [(r["filename"], r["group"], r["enabled"]) for r in rows] == [
        ("Main (required)", -1, True), ("Quiet", -1, False),
        ("Speed x2", 0, False), ("Speed x5", 0, False), ("", 0, True),
        ("Wide", -1, False)]
    # one that changes more than they do can't be made on top of them
    assert "overlaps" not in rows[0] and "overlaps" not in rows[5]
    assert set(rows[5]["clashes"]) == {"Quiet", "Speed x2", "Speed x5"}
    assert mp.compose(pack, pack.picked([]), tmp_path / "none").json_path
    with pytest.raises(mp.PartsRefused, match="Pick one of"):
        mp.compose(pack, pack.picked(["Speed x2", "Speed x5"]),
                   tmp_path / "both")


def test_the_window_offers_none_of_them(host, tmp_path):
    pack = _read(tmp_path, SPEEDS)
    dlg = pp.FolderVariantDialog([], host, pack=pack)
    assert [w.text() for w in dlg._widgets
            if type(w).__name__ == "QRadioButton"] == [
        "Speed x2", "Speed x5", "None of these"]
    assert _checked(dlg) == [True, False, False, False, True, False]
    dlg._widgets[3].setChecked(True)
    dlg._on_yesButton_clicked()
    assert dlg.selected_parts == ["Main (required)", "Speed x5"]
    assert dlg.selected_paths[1].name == "Speed x5"
    dlg._widgets[4].setChecked(True)
    dlg._on_yesButton_clicked()
    assert dlg.selected_parts == ["Main (required)"]


def test_alternatives_alone_start_with_the_first(host, tmp_path):
    pack = _read(tmp_path, {k: SPEEDS[k] for k in SPEEDS
                            if k[:5] in ("dmm_p", "Speed")})
    dlg = pp.FolderVariantDialog([], host, pack=pack)
    assert _checked(dlg) == [True, False, False]
    dlg._widgets[2].setChecked(True)
    dlg._on_yesButton_clicked()             # nothing chosen: stays open
    assert dlg.selected_parts == []


def test_the_panel_offers_none_of_them(host, tmp_path):
    from cdumm.gui.components.config_panel import ConfigPanel
    rows = mp.describe(_read(tmp_path, SPEEDS), {"speed x2"})
    panel = ConfigPanel()
    panel.show_variant_mod(1, "Made Up", "", "", "active", rows)
    assert [panel._variant_widgets[i].isChecked() for i in (2, 3, 4)] == [
        True, False, False]
    sent = []
    panel.variants_apply_clicked.connect(lambda _id, out: sent.append(out))
    panel._variant_widgets[4].setChecked(True)
    panel._on_apply()
    assert [r["filename"] for r in sent[0] if r["enabled"]] == [
        "Main (required)", ""]


def test_folders_with_nothing_to_install_are_named(host, tmp_path):
    from qfluentwidgets import BodyLabel
    pack = _read(tmp_path, {**MAIN, "Tool/tool.exe": "x", "Tool/a.txt": "x",
                            "Pictures/a.png": "x", "Pictures/read.md": "x"})
    assert pack.skipped == ("Tool",)
    dlg = pp.FolderVariantDialog([], host, pack=pack)
    text = " ".join(w.text() for w in dlg.findChildren(BodyLabel))
    assert "Tool" in text and "Pictures" not in text


def test_joined_field_edits_are_not_given_twice(tmp_path):
    clone = {"op": "clone_record", "key": 1, "new_key": 9, "new_name": "Z"}
    price = {"op": "set", "key": 1, "field": "price", "new": 5}
    more = {"op": "list_append", "key": 1, "field": "tags", "new": 3}

    def part(*intents):
        return json.dumps({"format": 3, "target": "made_up.pabgb",
                           "intents": list(intents)})
    pack = _read(tmp_path, {
        "Main (required)/a.field.json": part(clone, price, more),
        "Coin/b.field.json": part(clone, {**price, "new": 6}),
        "Stack/c.field.json": part(clone, price, more),
        "Same/d.field.json": part(clone)})
    out = mp.compose(pack, pack.picked(p.name for p in pack.parts),
                     tmp_path / "out")
    joined = json.loads(out.json_path.read_text("utf-8"))["targets"]
    # the last value counts, also when it is one that was given before
    assert [b["intents"] for b in joined] == [
        [clone, price, more], [{**price, "new": 6}], [price, more]]
    assert mp.part_clashes(pack)[0]


def test_new_texts_are_localized():
    from cdumm import i18n
    try:
        i18n.load("de")
        plugins = ("The plugins of the parts you turned off are still "
                   "installed and running: a.asi, b.asi. Turn them off or "
                   "remove them on the ASI Mods page.")
        for text in (str(mp._twice("Extra", "gamedata/x.bin")), plugins):
            assert i18n.localize(text) != text
    finally:
        i18n.load("en")
