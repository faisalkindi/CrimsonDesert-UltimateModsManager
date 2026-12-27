"""A mod that ships a data table whole, whatever the rest of it is.

A quest mod with an XML patch, some schedules and a whole questinfo table
imported without a word on 3.17.36, and then every Apply was refused, for
every mod: the runtime plugin only serves a table CDUMM's Format 3 engine
built. A table shipped whole is kept as it is on the card, and each Apply
turns it into Format 3 changes to the game's own table; one CDUMM can't
use is left out, and named, and costs nothing else.

Made-up mods on ``test_import_keeps_every_part``'s synthetic game, whose
formationinfo is a pinned game table; the game tests need a copy of the
game (``CDUMM_GAME_DIR``, read only).
"""
from __future__ import annotations

import json

import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import inplace_install as IP
from cdumm.engine import runtime_apply as RA
from cdumm.engine import table_codec_206 as C
from cdumm.engine import whole_tables as W
from cdumm.engine.delta_engine import save_entry_delta
from cdumm.engine.table_lazy_206 import open_lazy
from cdumm.storage.config import Config
from tests.test_import_keeps_every_part import (
    BODY,
    CB,
    HEADER,
    Bench,
    _byte_patch,
    _f3,
)
from tests.test_runtime_apply import _make_pe64

TABLE = "gamedata/binarystaticinfo__/bin/formationinfo"
PREFAB = "gamedata/thing.prefab"
NEW_KEY = 9_000_001


def _table() -> C.Table:
    lz, why = open_lazy("formationinfo", BODY, HEADER)
    assert lz is not None, why
    return lz.table


KEYS = [r.key for r in _table().records]


def _shipped(*, change=KEYS[3], value=1, add=NEW_KEY, gone=None):
    """The game's formationinfo as a mod would ship it: one record
    changed, one added, perhaps one taken out."""
    t = _table()
    if change is not None:
        t.set_value(change, "_absoluteOffset", value)
    if add is not None:
        t.add_record(add, "Formation_MadeUp", t.tree(KEYS[7]).encode())
    if gone is not None:
        t.delete_record(gone)
    return C.encode_table(t)


SHIPPED = _shipped()
GROWN_HEADERLESS = SHIPPED[0]
SAME_SIZE = _shipped(add=None)


def _archive(folder: str, entries: dict[str, bytes]) -> dict[str, bytes]:
    paz, pamt, _ = build_overlay([(data, {
        "entry_path": path, "pamt_dir": folder, "compression_type": 0})
        for path, data in entries.items()], game_dir=None)
    return {f"{folder}/0.paz": bytes(paz), f"{folder}/0.pamt": bytes(pamt)}


def _table_patch(value: int) -> str:
    """A byte patch that writes ``value`` in KEYS[5] and enough other
    records of formationinfo to show which build it was made for."""
    changes = []
    for key in (KEYS[5], *KEYS[8:20]):
        new = _shipped(change=key, value=value, add=None)[0]
        at = [i for i, (a, b) in enumerate(zip(BODY, new)) if a != b]
        lo, hi = at[0], at[-1] + 1
        changes.append({"offset": lo, "original": BODY[lo:hi].hex(),
                        "patched": new[lo:hi].hex()})
    # the version the made-up game says it is
    return json.dumps({"name": "Made Up",
                       "description": "for game 16720.21078", "patches": [{
        "game_file": "gamedata/formationinfo.pabgb", "changes": changes}]})


def _pair(root: str = "", body=".staticinfobody", header=".staticinfoheader",
          shipped=SHIPPED) -> dict[str, bytes]:
    return {f"{root}{TABLE}{body}": shipped[0],
            f"{root}{TABLE}{header}": shipped[1]}


class Desk(Bench):
    """The bench, and Apply on the plugin route."""

    def __init__(self, tmp_path, monkeypatch, kind="folder"):
        super().__init__(tmp_path, monkeypatch, kind)
        plugin = tmp_path / "plugin.bin"
        plugin.write_bytes(b"PLUGIN")
        monkeypatch.setattr(RA, "_find_bundled_runtime_plugin",
                            lambda *, macos=False: plugin)
        (self.game.dir / "bin64").mkdir()
        (self.game.dir / "bin64" / "CrimsonDesert.exe").write_bytes(
            _make_pe64())
        Config(self.db).set(IP.SETTING_KEY, "false")
        Config(self.db).set(RA.SETTING_KEY, "true")
        self.warned: list[str] = []

    def turn(self, on: bool, mod_id: int | None = None) -> None:
        self.db.connection.execute(
            "UPDATE mods SET enabled = ? WHERE ? IS NULL OR id = ?",
            (int(on), mod_id, mod_id))
        self.db.connection.commit()

    def apply(self) -> dict[str, bytes]:
        """What the plugin serves after an Apply: file name -> bytes."""
        from cdumm.engine.apply_engine import ApplyWorker
        errors: list[str] = []
        self.warned = []
        w = ApplyWorker(self.game.dir, self.game.cdmods / "vanilla",
                        self.game.db_path)
        w.error_occurred.connect(errors.append)
        w.warning.connect(self.warned.append)
        w.run()
        assert not errors, errors
        root = RA.files_dir(self.game.dir)
        return {p.name: p.read_bytes() for p in root.rglob("*")
                if p.is_file()} if root.is_dir() else {}

    def add_raw(self, name: str, files: dict[str, bytes],
                priority: int = 5) -> int:
        """A card as CDUMM 3.17.36 left it: the files as they are."""
        con = self.db.connection
        mod_id = con.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority) "
            "VALUES (?, 'paz', 1, ?)", (name, priority)).lastrowid
        for path, data in files.items():
            at = (self.game.cdmods / "deltas" / str(mod_id)
                  / (path.replace("/", "_") + ".entr"))
            at.parent.mkdir(parents=True, exist_ok=True)
            save_entry_delta(data, {"pamt_dir": "0008", "entry_path": path,
                                    "compression_type": 0}, at)
            con.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                "entry_path) VALUES (?, '0008/0.paz', ?, ?)",
                (mod_id, str(at), path))
        con.commit()
        return mod_id


@pytest.fixture(params=["folder", "zip", "7z"])
def desk(request, tmp_path, monkeypatch):
    d = Desk(tmp_path, monkeypatch, request.param)
    yield d
    d.db.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = Desk(tmp_path, monkeypatch)
    yield d
    d.db.close()


def _value(served: dict[str, bytes], key: int):
    body = served.get("formationinfo.staticinfobody", BODY)
    header = served.get("formationinfo.staticinfoheader", HEADER)
    t0 = _table()
    t = C.frame_table(body, header, t0.fields, t0.frame.key_size)
    if not t.has(key):
        return None
    tr = t.tree(key)
    return tr.children[tr.names.index("_absoluteOffset")].value


# ── every shape a mod comes in ──────────────────────────────────────────


SHAPES = {
    "loose": {**_pair(), PREFAB: b"modded"},
    "loose-wrapped": {**_pair("My Mod/"), f"My Mod/{PREFAB}": b"modded"},
    "loose-old-names": {**_pair("", ".pabgb", ".pabgh"), PREFAB: b"modded"},
    "flat-path": {"gamedata/formationinfo.staticinfobody": SHIPPED[0],
                  "gamedata/formationinfo.staticinfoheader": SHIPPED[1],
                  PREFAB: b"modded"},
    "mod-json": {"mod.json": json.dumps({"modinfo": {"title": "Made Up"}}),
                 **_pair(), PREFAB: b"modded"},
    "crimson-browser": {"manifest.json": CB, **_pair("files/"),
                        f"files/{PREFAB}": b"modded"},
    "crimson-browser-numbered": {
        "manifest.json": CB, **_pair("files/0008/"),
        f"files/0008/{PREFAB}": b"modded"},
    "own-archive": _archive("0036", {
        "gamedata/formationinfo.staticinfobody": SHIPPED[0],
        "gamedata/formationinfo.staticinfoheader": SHIPPED[1],
        PREFAB: b"modded"}),
    "beside-a-byte-patch": {"bytes.json": _byte_patch("Made Up", b"m"),
                            **_pair()},
}


@pytest.mark.parametrize("files", SHAPES.values(), ids=SHAPES.keys())
def test_the_table_and_the_rest_of_the_mod_are_applied(desk, files):
    r = desk.drop(files)
    assert r.error is None, r.error
    assert len(desk.cards()) == 1
    assert "Data table formationinfo" in r.info
    assert "1 record(s) changed, 1 added, 0 removed" in r.info
    desk.turn(True)
    served = desk.apply()
    assert (served["formationinfo.staticinfobody"],
            served["formationinfo.staticinfoheader"]) == SHIPPED
    assert served["thing.prefab"].startswith(b"m")
    assert not [w for w in desk.warned if "table" in w], desk.warned
    desk.turn(False)
    assert "formationinfo.staticinfobody" not in desk.apply()
    desk.turn(True)
    assert "formationinfo.staticinfobody" in desk.apply()
    desk.mm.remove_mod(r.mod_id)
    assert "formationinfo.staticinfobody" not in desk.apply()


def test_an_update_and_a_reimport_replace_the_table(desk):
    r = desk.drop({**_pair(), PREFAB: b"modded"})
    desk.turn(True)
    assert _value(desk.apply(), KEYS[3]) == 1
    two = _pair(shipped=_shipped(value=2, add=None))
    r2 = desk.drop({**two, PREFAB: b"modded"}, mod_id=r.mod_id)
    assert r2.error is None and len(desk.cards()) == 1
    served = desk.apply()
    assert _value(served, KEYS[3]) == 2 and _value(served, NEW_KEY) is None
    desk.drop({PREFAB: b"modded"}, mod_id=r.mod_id)
    assert "formationinfo.staticinfobody" not in desk.apply()


def _patch_and_table(desk):
    r = desk.drop({"bytes.json": _table_patch(7), **_pair(),
                   PREFAB: b"modded"})
    assert r.error is None, r.error
    assert "1 record(s) changed, 1 added, 0 removed" in r.info
    desk.turn(True)
    return r


def _both_are_there(desk):
    served = desk.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5])] == [1, 7]
    assert _value(served, NEW_KEY) is not None
    assert not [w for w in desk.warned if "whole" in w], desk.warned


def test_a_byte_patch_on_the_same_table_takes_nothing_from_it(desk):
    r = _patch_and_table(desk)
    _both_are_there(desk)
    r2 = desk.drop({"bytes.json": _table_patch(7),
                    PREFAB: b"modded"}, mod_id=r.mod_id)
    assert r2.error is None, r2.error
    served = desk.apply()
    assert [_value(served, k) for k in (KEYS[5], NEW_KEY)] == [7, None]


def test_an_unusable_table_beside_its_own_byte_patch_is_named(desk):
    r = desk.drop({"bytes.json": _table_patch(7),
                   f"{TABLE}.staticinfobody": GROWN_HEADERLESS})
    assert r.error is None and "header" in r.info
    assert "other files are not affected" in r.info
    desk.turn(True)
    assert _value(desk.apply(), KEYS[5]) == 7


def _as_3_17_36(db):
    """The stored tables as that version left them: nothing says which
    one a byte patch made, and a shipped one is written over that."""
    from pathlib import Path

    from cdumm.engine.delta_engine import load_entry_delta
    seen: dict[str, str] = {}
    con = db.connection
    for i, path, stored in con.execute(
            "SELECT id, entry_path, delta_path FROM mod_deltas "
            "WHERE delta_path != '' AND entry_path LIKE '%formationinfo%' "
            "ORDER BY id").fetchall():
        data, meta = load_entry_delta(Path(stored))
        del meta["byte_patch"]
        first = seen.setdefault(path, stored)
        save_entry_delta(data, meta, Path(first))
        con.execute("UPDATE mod_deltas SET delta_path = ? WHERE id = ?",
                    (first, i))
    con.commit()


def test_an_old_card_with_a_byte_patch_on_the_same_table(folder):
    _patch_and_table(folder)
    _as_3_17_36(folder.db)
    _both_are_there(folder)


def test_an_old_card_with_only_a_byte_patch_ships_no_table(folder):
    r = folder.drop({"bytes.json": _table_patch(7)})
    assert r.error is None and "whole" not in (r.info or "")
    _as_3_17_36(folder.db)
    folder.turn(True)
    assert len(W.own_patch_rows(folder.db, r.mod_id)) == 1
    assert _value(folder.apply(), KEYS[5]) == 7
    assert not [w for w in folder.warned if "whole" in w], folder.warned


# ── without its header ──────────────────────────────────────────────────


def test_a_table_without_its_header_is_read_with_the_games(desk):
    r = desk.drop({f"{TABLE}.staticinfobody": SAME_SIZE[0],
                   PREFAB: b"modded"})
    assert r.error is None and "1 record(s) changed" in r.info
    desk.turn(True)
    assert desk.apply()["formationinfo.staticinfobody"] == SAME_SIZE[0]


@pytest.mark.parametrize(("files", "why"), [
    ({f"{TABLE}.staticinfobody": GROWN_HEADERLESS}, "without its header"),
    ({f"{TABLE}.staticinfoheader": SHIPPED[1]}, "without the table itself"),
    (_pair(shipped=(b"\x01\x02" * 900, HEADER)),
     "another game build, or the file is damaged"),
], ids=["grown-no-header", "header-only", "another-build"])
def test_a_table_that_cannot_be_used_is_left_out_and_named(desk, files, why):
    r = desk.drop({**files, PREFAB: b"modded"})
    assert r.error is None, r.error
    assert "Left out: the whole data table formationinfo" in r.info
    assert why in r.info
    assert not W.table_rows(desk.db)
    assert not [f for f in r.changed_files if "formationinfo" in str(f)]
    desk.turn(True)
    assert set(desk.apply()) == {"thing.prefab"}
    assert not [w for w in desk.warned if "formationinfo" in w]


def test_a_mod_with_nothing_else_is_refused_and_leaves_no_card(desk):
    r = desk.drop({f"{TABLE}.staticinfobody": GROWN_HEADERLESS})
    assert r.error and "formationinfo" in r.error and "header" in r.error
    assert r.mod_id is None and desk.cards() == []


NOTHING_USABLE = {
    "loose": {f"{TABLE}.staticinfobody": GROWN_HEADERLESS},
    "own-archive": _archive("0036", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS}),
    "crimson-browser": {
        "manifest.json": CB,
        f"files/0008/{TABLE}.staticinfobody": GROWN_HEADERLESS},
}


@pytest.mark.parametrize("files", NOTHING_USABLE.values(),
                         ids=NOTHING_USABLE.keys())
def test_no_dead_card_wherever_the_table_is(desk, files):
    r = desk.drop(files)
    assert r.error and "formationinfo" in r.error and "header" in r.error
    assert r.mod_id is None and desk.cards() == []
    # as an update there is a card, and nothing claims it does anything
    r = desk.drop({PREFAB: b"modded"})
    r2 = desk.drop(files, mod_id=r.mod_id)
    assert r2.error is None, r2.error
    assert "card holds nothing else" in r2.info
    assert "other files" not in r2.info
    desk.turn(True)
    assert desk.apply() == {}
    said = "\n".join(desk.warned)
    assert "nothing was applied for this mod" in said
    assert "The rest of the mod" not in said


def test_a_dead_table_in_an_archive_with_other_files(desk):
    r = desk.drop(_archive("0036", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS,
        PREFAB: b"modded"}))
    assert r.error is None and "other files are not affected" in r.info
    desk.turn(True)
    assert set(desk.apply()) == {"thing.prefab"}
    assert "The rest of the mod was applied" in "\n".join(desk.warned)


def test_a_field_json_beside_a_dead_archive_is_kept(desk):
    r = desk.drop({**NOTHING_USABLE["own-archive"],
                   "x.field.json": _f3("Fields", 7, KEYS[5])})
    assert r.error is None and "formationinfo" in r.info
    desk.turn(True)
    assert _value(desk.apply(), KEYS[5]) == 7


def test_an_update_with_nothing_usable_keeps_the_card(desk):
    r = desk.drop({PREFAB: b"modded"})
    r2 = desk.drop({f"{TABLE}.staticinfobody": GROWN_HEADERLESS},
                   mod_id=r.mod_id)
    assert len(desk.cards()) == 1
    assert "header" in (r2.error or r2.info)
    desk.turn(True)
    desk.apply()


def test_two_versions_of_one_table_are_named_as_options(desk):
    r = desk.drop({**_pair("Option A/"),
                   **_pair("Option B/", shipped=SAME_SIZE),
                   f"Option A/{PREFAB}": b"modded"})
    assert r.error is None, r.error
    assert "more than one version of the same data table" in r.info
    desk.turn(True)
    assert set(desk.apply()) == {"thing.prefab"}


def test_a_table_the_same_as_the_games_changes_nothing(folder):
    r = folder.drop({**_pair(shipped=(BODY, HEADER)), PREFAB: b"modded"})
    assert "changes nothing" in r.info
    folder.turn(True)
    assert set(folder.apply()) == {"thing.prefab"}
    assert not folder.warned


# ── a card from an older CDUMM ──────────────────────────────────────────


def _raw(shipped=SHIPPED) -> dict[str, bytes]:
    return {"gamedata/formationinfo.staticinfobody": shipped[0],
            "gamedata/formationinfo.staticinfoheader": shipped[1]}


def test_a_card_imported_before_is_not_stuck(folder):
    folder.add_raw("Old Card", _raw())
    folder.add_raw("Other", {PREFAB: b"modded"})
    served = folder.apply()
    assert served["formationinfo.staticinfobody"] == SHIPPED[0]
    assert served["thing.prefab"] == b"modded"


def test_an_unusable_table_on_an_old_card_costs_only_itself(folder):
    folder.add_raw("Old Card", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS,
        PREFAB: b"modded"})
    assert set(folder.apply()) == {"thing.prefab"}
    said = "\n".join(folder.warned)
    assert "Mod 'Old Card': its whole formationinfo table was left out" in said
    assert "header" in said and "Ask the mod's author" in said


def test_an_old_card_with_only_an_unusable_table_does_not_block(folder):
    folder.add_raw("Old Card", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS})
    assert folder.apply() == {}
    assert "Old Card" in "\n".join(folder.warned)


def test_in_place_the_table_is_built_too(folder):
    """The route that writes the game's own archives takes tables only
    from the Format 3 engine as well."""
    from tests.test_inplace_byte_patch_guard import _apply
    Config(folder.db).set(IP.SETTING_KEY, "true")
    Config(folder.db).set(RA.SETTING_KEY, "false")
    folder.add_raw("Old Card", _raw(SAME_SIZE))
    folder.add_raw("Broken", {
        "gamedata/regioninfo.staticinfobody": b"junk" * 50})
    errors, warned, done = _apply(folder.game)
    assert done and not errors, errors
    assert folder.game.read_entry("ft") == SAME_SIZE[0]
    assert "Mod 'Broken': its whole regioninfo table was left out" in \
        "\n".join(warned)


def test_in_place_a_table_that_grows_costs_only_itself(folder):
    from tests.test_inplace_byte_patch_guard import _apply
    Config(folder.db).set(IP.SETTING_KEY, "true")
    Config(folder.db).set(RA.SETTING_KEY, "false")
    folder.add_raw("Old Card", _raw())
    r = folder.drop({"x.field.json": _f3("Fields", 7, KEYS[5])}, "Fields")
    folder.turn(True, r.mod_id)
    errors, warned, done = _apply(folder.game)
    assert done and not errors, errors
    assert folder.game.read_entry("ft") == _shipped(
        change=KEYS[5], value=7, add=None)[0]
    said = "\n".join(warned)
    assert "Mod 'Old Card': its whole formationinfo table was left out" \
        in said
    assert "CDUMM runtime plugin" in said


def test_a_table_the_game_cannot_check_now_is_kept(folder):
    """With mods in place, the game's own table is one of them, which says
    nothing about the table a mod ships."""
    from tests.test_inplace_byte_patch_guard import _apply
    Config(folder.db).set(IP.SETTING_KEY, "true")
    Config(folder.db).set(RA.SETTING_KEY, "false")
    r = folder.drop({**_pair(shipped=SAME_SIZE), PREFAB: b"m" * 48}, "Whole")
    folder.turn(True)
    errors, _warned, done = _apply(folder.game)
    assert done and not errors, errors
    assert folder.game.read_entry("ft") == SAME_SIZE[0]
    two = _shipped(value=2, add=None)
    r2 = folder.drop({**_pair(shipped=two), PREFAB: b"m" * 48}, "Whole",
                     mod_id=r.mod_id)
    alone = folder.drop(_pair(shipped=_shipped(
        change=KEYS[5], value=6, add=None)), "Alone")
    dead = folder.drop({**_pair(shipped=SAME_SIZE), "gamedata/regioninfo"
                        ".staticinfoheader": b"junk" * 50}, "Half Dead")
    for got in (r2, alone, dead):
        assert got.error is None and got.mod_id, got.error
        assert "isn't checked yet" in got.info
        assert "formationinfo: the game's own" not in got.info
    folder.turn(False, dead.mod_id)
    folder.turn(True, alone.mod_id)
    errors, warned, done = _apply(folder.game)
    assert done and not errors, errors
    assert not [w for w in warned if "whole" in w], warned
    assert [_value({"formationinfo.staticinfobody":
                    folder.game.read_entry("ft")}, k)
            for k in (KEYS[3], KEYS[5])] == [2, 6]


def test_a_hidden_setting_is_not_recommended(folder, monkeypatch):
    warned: list[str] = []
    monkeypatch.setattr(RA, "runtime_route_offered", lambda *a: False)
    assert W.translate_all(
        [W.Shipped(1, "Made Up", 1, "formationinfo", *SHIPPED)],
        W.game_tables(folder.game.dir), folder.game.dir, warned,
        in_place=True) == []
    assert "can't change a file's size" in warned[0]
    assert "Settings" not in warned[0]


def test_each_table_is_named_while_it_is_read(folder):
    """The window stops an Apply that reports no progress for minutes."""
    from cdumm.engine.apply_engine import ApplyWorker
    folder.add_raw("One", _raw())
    folder.add_raw("Two", _raw(SAME_SIZE))
    steps: list[str] = []
    w = ApplyWorker(folder.game.dir, folder.game.cdmods / "vanilla",
                    folder.game.db_path)
    w.progress_updated.connect(lambda _pct, m: steps.append(m))
    w.run()
    at = [i for i, m in enumerate(steps)
          if "formationinfo table of" in m or m == "Building data tables..."]
    assert [steps[i] for i in at] == [
        "Reading the formationinfo table of One...",
        "Reading the formationinfo table of Two...",
        "Building data tables..."]


# ── with other mods on the table ────────────────────────────────────────


def test_it_merges_with_a_field_json_in_the_load_order(folder):
    whole = folder.add_raw("Whole", _raw())
    r = folder.drop({"x.field.json": _f3("Fields", 7, KEYS[5])}, "Fields")
    s = folder.drop({"y.field.json": _f3("Same", 9, KEYS[3])}, "Same")
    folder.turn(True)
    con = folder.db.connection

    def order(*ids):
        for n, i in enumerate(ids, 1):
            con.execute("UPDATE mods SET priority = ? WHERE id = ?", (n, i))
        con.commit()
    order(s.mod_id, r.mod_id, whole)        # the first in the list wins
    served = folder.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5])] == [9, 7]
    assert _value(served, NEW_KEY) is not None
    order(whole, r.mod_id, s.mod_id)
    served = folder.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5])] == [1, 7]


def test_two_whole_tables_merge(folder):
    folder.add_raw("One", _raw(), 1)
    folder.add_raw("Two", _raw(_shipped(change=KEYS[5], value=6, add=None,
                                        gone=KEYS[10])), 2)
    served = folder.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5], KEYS[10])] == [
        1, 6, None]
    assert _value(served, NEW_KEY) is not None


def test_a_table_in_an_archive_is_no_base_for_a_field_json(folder):
    folder.drop(SHAPES["own-archive"], "Archive")
    folder.drop({"x.field.json": _f3("Fields", 7, KEYS[5])}, "Fields")
    folder.turn(True)
    served = folder.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5])] == [1, 7]
    assert served["thing.prefab"] == b"modded"


def test_a_field_json_beside_its_own_table_is_one_card(desk):
    r = desk.drop({"x.field.json": _f3("Made Up", 7, KEYS[5]),
                   f"{TABLE}.staticinfobody": SAME_SIZE[0]})
    assert r.error is None, r.error
    assert len(desk.cards()) == 1
    desk.turn(True)
    served = desk.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5])] == [1, 7]


def test_several_field_json_beside_a_table(desk):
    r = desk.drop({"a.field.json": _f3("Part A", 7, KEYS[5]),
                   "b.field.json": _f3("Part B", 8, KEYS[6]), **_pair()})
    assert r.error is None, r.error
    desk.turn(True)
    served = desk.apply()
    assert [_value(served, k) for k in (KEYS[3], KEYS[5], KEYS[6])] == [
        1, 7, 8], r.info


# ── records the game itself updated since the mod was made ──────────────


@pytest.fixture
def drifted(monkeypatch):
    """Say how the game's formationinfo changed since an older build."""
    from cdumm.engine import shipped_table_207 as S
    from cdumm.engine import table_drift_207 as D

    def say(drift):
        monkeypatch.setattr(S, "_other_builds", lambda *a: "2.07.x")
        monkeypatch.setattr(D, "between", lambda *a: drift)
    return say


def _digest_of(t: C.Table, key: int) -> str:
    from cdumm.engine.shipped_table_207 import _payload
    from cdumm.engine.table_drift_207 import digest
    return digest(t.record(key).name, _payload(t, t.record(key)))


def _read(shipped):
    from cdumm.engine.shipped_table_207 import translate
    return translate("formationinfo", BODY, HEADER, *shipped,
                     game="game 2.07.03")


def _framed(shipped) -> C.Table:
    t = _table()
    return C.frame_table(*shipped, t.fields, t.frame.key_size)


def test_the_games_own_updates_since_are_kept(drifted):
    """The mod was made on an older build: where its table holds what that
    build held, the installed game's record stays."""
    from cdumm.engine.table_drift_207 import Drift
    old = _shipped(change=KEYS[5], value=77, add=None, gone=KEYS[10])
    t = _framed(old)
    t.set_value(KEYS[3], "_absoluteOffset", 1)          # the mod's own
    mod = C.encode_table(t)
    drifted([Drift({KEYS[5]: _digest_of(_framed(old), KEYS[5])},
                   frozenset({KEYS[10]}))])
    s = _read(mod)
    assert s.why is None and s.refused == []
    assert (s.changed, s.added, s.removed, s.older) == (1, 0, 0, 2)
    assert [i["key"] for i in s.intents] == [KEYS[3]]


def test_a_record_the_mod_and_the_game_both_changed_is_not_written(drifted):
    from cdumm.engine.table_drift_207 import Drift
    t = _framed(_shipped(change=KEYS[5], value=88, add=None))
    drifted([Drift({KEYS[5]: "00000000", KEYS[6]: _digest_of(t, KEYS[6])})])
    s = _read(C.encode_table(t))
    assert s.intents == [] and len(s.refused) == 1
    assert "the game changed formationinfo between builds" in s.refused[0]


def test_nothing_is_assumed_about_a_build_that_is_not_known(drifted):
    drifted(None)
    s = _read(_shipped(gone=KEYS[10]))
    assert (s.added, s.changed, s.removed) == (1, 0, 0)
    assert len(s.refused) == 2


def test_a_table_none_of_whose_changes_can_be_made_is_left_out(
        folder, drifted):
    drifted(None)
    r = folder.drop({**_pair(shipped=SAME_SIZE), PREFAB: b"modded"})
    assert "none of its 1 change(s) can be made" in r.info
    assert not W.table_rows(folder.db)
    folder.turn(True)
    assert set(folder.apply()) == {"thing.prefab"}


def test_a_sum_the_engine_works_out_is_not_set():
    """A drop set's total, set by one mod, would stand when another mod
    adds a drop."""
    from cdumm.engine.shipped_table_207 import _worked_out

    class Node:
        def __init__(self, value=None, **kids):
            self.value, self.names = value, list(kids)
            self.children = list(kids.values()) or None

        def child(self, name):
            return self.children[self.names.index(name)]

    def drops(total, *rates):
        rows = Node(r=Node(0))
        rows.children = [Node(rate=Node(r)) for r in rates]
        return Node(total=Node(total), list=rows)
    spec = {"total": ["list", "rate"]}
    game = drops(30, 10, 20)
    assert _worked_out(drops(35, 10, 20, 5), game, spec) == {"total"}
    assert _worked_out(drops(99, 10, 20, 5), game, spec) == set()
    assert _worked_out(drops(99, 10, 20), game, spec) == set()
    # no rate changes, so the engine leaves the total alone
    assert _worked_out(game, drops(1, 10, 20), spec) == set()


def test_the_shipped_drift_file_reads():
    from cdumm.engine import table_drift_207 as D
    tables = D._load("2.07.02")
    assert "questinfo" in tables
    assert D.between("questinfo", "2.07.02", ["no such build"]) is None


# ── what the player reads ───────────────────────────────────────────────


def test_every_message_is_said_in_the_users_language(folder, monkeypatch):
    from cdumm import i18n
    con = folder.db.connection
    folder.add_raw("Old Card", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS,
        PREFAB: b"modded"})
    folder.apply()
    folder.add_raw("Dead Card", {
        "gamedata/formationinfo.staticinfobody": GROWN_HEADERLESS})
    folder.apply()
    said = [w for w in folder.warned if "formationinfo" in w]
    W.translate_all([W.Shipped(1, "Old Card", 1, "formationinfo", *SHIPPED)],
                    W.game_tables(folder.game.dir), folder.game.dir, said,
                    in_place=True)
    with monkeypatch.context() as m:
        m.setattr(RA, "runtime_route_offered", lambda *a: False)
        W.translate_all(
            [W.Shipped(1, "Old Card", 1, "formationinfo", *SHIPPED)],
            W.game_tables(folder.game.dir), folder.game.dir, said,
            in_place=True)
    con.execute("UPDATE mods SET enabled = 0")
    with monkeypatch.context() as m:
        m.setattr(W, "game_tables", lambda _dir: lambda _stem: SAME_SIZE)
        got = folder.drop({**_pair(), PREFAB: b"m"}).info
        assert "isn't checked yet" in got
        said += got.split("\n")
    for files in (_pair(), _pair(shipped=(BODY, HEADER)),
                  {f"{TABLE}.staticinfoheader": SHIPPED[1]},
                  _pair(shipped=(b"\x01\x02" * 900, HEADER)),
                  {**_pair("Option A/"), **_pair("Option B/",
                                                 shipped=SAME_SIZE)}):
        said += folder.drop({**files, PREFAB: b"m"}).info.split("\n")
    r = folder.drop({PREFAB: b"m"})
    said += folder.drop(NOTHING_USABLE["loose"],
                        mod_id=r.mod_id).info.split("\n")
    said += folder.drop({f"{TABLE}.staticinfobody":
                         GROWN_HEADERLESS}).error.split("\n")
    said = [s for s in said if "table" in s or "header" in s]
    assert len(said) >= 13
    try:
        for lang, _name in i18n.available_languages():
            if lang == "en":
                continue
            i18n.load(lang)
            for s in said:
                got = i18n.localize(s)
                for left in (" the ", "table was", "record(s)", "This mod", "nothing",
                             "Not installed", "checked", "damaged"):
                    assert left not in got, (lang, got)
    finally:
        i18n.load("en")


# ── a copy of the game (CDUMM_GAME_DIR, read only) ──────────────────────


def _game():
    from tests.test_shipped_table_207 import GAME207
    return GAME207


needs_game = pytest.mark.skipif(
    _game() is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _game_table(stem: str) -> C.Table:
    lz, why = open_lazy(stem, *W.game_tables(_game())(stem))
    assert lz is not None, why
    return lz.table


def _translated(stem, shipped, mod_id=1):
    warned: list[str] = []
    got = W.translate_all(
        [W.Shipped(mod_id, f"Mod {mod_id}", mod_id, stem, *shipped)],
        W.game_tables(_game()), _game(), warned)
    return got, warned


def _built(stem, whole):
    from cdumm.engine.format3_207 import BatchIntent, build_table_207
    batch = [(w, it) for w in whole for it in w.intents]
    res = build_table_207(
        f"{stem}.pabgb", *W.game_tables(_game())(stem),
        [BatchIntent(w.mod_id, w.mod_name, i, it)
         for i, (w, it) in enumerate(batch)], game="game 2.07.03")
    assert not res.refused, res.refused
    return res.new_body, res.new_header


@needs_game
def test_the_games_questinfo_changed_and_added_to():
    t = _game_table("questinfo")
    keys = [r.key for r in t.records]
    for k in keys[100:105]:
        t.set_value(k, "_enableNewGamePlus",
                    t.tree(k).child("_enableNewGamePlus").value ^ 1)
    for i in range(3):
        t.add_record(4_000_000_001 + i, f"Quest_MadeUp_{i}",
                     t.tree(keys[200 + i]).encode())
    shipped = C.encode_table(t)
    got, warned = _translated("questinfo", shipped)
    assert not warned and len(got[0].intents) == 8
    assert _built("questinfo", got) == shipped


@needs_game
def test_drops_two_mods_add_to_one_drop_set_are_both_there():
    """A drop set's rows are variants, which a list can't be set to; the
    rows a mod adds are appended, so another mod's stay too."""
    vanilla = _game_table("dropsetinfo")
    item = "m0.v.value.v.m0"
    key = next(r.key for r in vanilla.records
               if len(rows := vanilla.tree(r.key).child("_list").children) > 2
               and all(C.get_value(x, "m0.v.value.v.m1.tag") == 0
                       for x in rows))
    first, second = [x.encode() for x in vanilla.tree(
        key).child("_list").children[:2]]
    rate = "m0.v.value.v.m1.pre.m4"
    whole, fields = [], []
    for mod_id, row in ((1, first), (2, second)):
        t = _game_table("dropsetinfo")
        C.list_append(t.tree(key), "_list", row)
        if total := t.tree(key).child("_totalDropRate").value:
            # the game's own sum of the rates
            t.set_value(key, "_totalDropRate", total + C.get_value(
                t.tree(key), f"_list[-1].{rate}"))
        got, warned = _translated("dropsetinfo", C.encode_table(t), mod_id)
        assert not warned, warned
        whole += got
        # the same row from a .field.json, which gives no total
        fields.append(W.Translated(
            mod_id, f"Fields {mod_id}", mod_id, "dropsetinfo.pabgb",
            [i for i in got[0].intents if i.field == "_list"]))
        assert len(fields[-1].intents) == 1
    was = vanilla.tree(key).child("_list").children
    for mods, rows in ((whole, was[:2]), (whole[::-1], was[1::-1]),
                       ([whole[0], fields[1]], was[:2]),
                       ([fields[0], whole[1]], was[:2])):
        t = C.frame_table(*_built("dropsetinfo", mods), vanilla.fields,
                          vanilla.frame.key_size)
        now = t.tree(key).child("_list").children
        assert len(now) == len(was) + 2
        assert [C.get_value(x, item) for x in now[-2:]] == [
            C.get_value(x, item) for x in rows]
        assert t.tree(key).child("_totalDropRate").value == sum(
            C.get_value(x, rate) for x in now)
