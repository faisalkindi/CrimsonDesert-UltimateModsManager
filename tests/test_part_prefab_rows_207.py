"""Format 3 rows for the game's list of character parts
(``partprefabtable.pappt``, part_prefab_rows_207).

The rows are made up. The import and Apply tests run on
``test_inplace_install``'s synthetic game with a part list of three rows in
an encrypted, compressed archive, as the game keeps its own.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdumm import i18n
from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import inplace_install as IP
from cdumm.engine import part_prefab_rows_207 as P
from cdumm.engine import runtime_apply as RA
from cdumm.engine.conflict_detector import ConflictDetector
from cdumm.engine.format3_handler import (
    _parse_intents_block,
    validate_intents,
)
from cdumm.storage.config import Config
from tests.test_import_keeps_every_part import Bench, _f3
from tests.test_runtime_apply import _make_pe64

T = P.FILE
FULL = f"character/bin__/{T}"
GAME = P.PartTable(
    [("cd_aa_foot_1", "1_x/foot", "", 1, "", 0, (("Foot", 1),)),
     ("cd_aa_hand_1", "1_x/hand", "sockets/hand.xml", 1, "Heel", 1,
      (("Hand", 1), ("", 0))),
     ("cd_aa_bag_1", "1_x/acc", "", 1, "", 0, ())],
    [("cd_aa_foot_1", "1_x/foot")])
DATA = P.serialize_part_table(GAME)


def _new(key="cd_zz_foot_9", **kw) -> dict:
    return {"key_a": key, "key_b": "1_x/foot", "key_c": "", "bool_flag": 1,
            "asset_id": "", "flag": 0,
            "children": [{"sub_key": "Foot", "sub_flag": 1}], **kw}


def _raw(new, op="list_append", **kw) -> dict:
    return {"op": op, "field": "primary", "key": 0, "new": new, **kw}


def _its(*raws) -> list:
    return _parse_intents_block(list(raws), target=T)


def _edits(raws, mod_id=1, name="Mod A", prio=5) -> list[P.PartEdit]:
    return [P.PartEdit(mod_id, name, prio, T, i) for i in _its(*raws)]


def _keys(data: bytes) -> list[str]:
    return [r[0] for r in P.parse_part_table(data).rows]


# ── the file ────────────────────────────────────────────────────────────

def test_the_file_reads_whole_and_rebuilds():
    t = P.parse_part_table(DATA)
    assert t == GAME
    assert P.serialize_part_table(t) == DATA


@pytest.mark.parametrize(("data", "why"), [
    (DATA + b"\0", "left after its last list"),
    (DATA[:-3], "ends in the middle|no text"),
    (DATA[:40], "ends in the middle|no text"),
    (b"\1" + DATA[1:], "doesn't start like"),
    (DATA[:12] + b"\0" + DATA[13:], "no text where one belongs, in row 0"),
    (b"", "doesn't start like"),
    (DATA[:8] + b"\xff\xff\xff\xff" + DATA[12:], "ends in|no text")])
def test_a_file_that_does_not_read_whole_is_refused(data, why):
    with pytest.raises(P.PartTableError, match=why):
        P.parse_part_table(data)


# ── adding ──────────────────────────────────────────────────────────────

def test_a_new_row_goes_to_the_end_and_nothing_else_moves():
    res = P.add_rows(GAME, _edits([_raw(_new())]))
    t = P.parse_part_table(res.data)
    assert t.rows[:-1] == GAME.rows and t.pairs == GAME.pairs
    assert t.rows[-1] == ("cd_zz_foot_9", "1_x/foot", "", 1, "", 0,
                          (("Foot", 1),))
    assert not res.refused and res.added == 1


@pytest.mark.parametrize(("op", "new", "keys"), [
    ("list_append", _new("z1"), ["z1"]),
    ("array_append", _new("z1"), ["z1"]),
    ("append", _new("z1"), ["z1"]),
    ("list_union", _new("z1"), ["z1"]),
    ("list_union", [_new("z1"), _new("z2")], ["z1", "z2"]),
    ("list_extend", [_new("z1"), _new("z2")], ["z1", "z2"])])
def test_every_way_mods_write_an_added_row(op, new, keys):
    res = P.add_rows(GAME, _edits([_raw(new, op)]))
    assert _keys(res.data)[3:] == keys


@pytest.mark.parametrize(("raw", "why"), [
    (_raw(_new(key_b="")), "key_b can't be empty"),
    (_raw(_new(key="")), "key_a can't be empty"),
    (_raw(_new(key="a\0b")), "key_a must be plain text"),
    (_raw(_new(key="x" * 255)), "of at most 254 characters"),
    (_raw(_new(key_c="fu\u00df")), "key_c must be plain text"),
    (_raw(_new(asset_id=7)), "asset_id must be plain text"),
    (_raw(_new(bool_flag=0)), "bool_flag is 0, and the game only uses 1"),
    (_raw(_new(flag=2)), "flag is 2, and the game only uses 0, 1"),
    (_raw(_new(flag="1")), "flag is '1'"),
    (_raw(_new(flag=[1])), "flag is"),
    (_raw(_new(children=[{"sub_key": "Foot", "sub_flag": 9}])),
     "sub_flag is 9"),
    (_raw(_new(children=[{"sub_key": "Foot"}])),
     "each of its children must have exactly these members"),
    (_raw(_new(children="Foot")), "each of its children"),
    (_raw(_new(children=[{"sub_key": "Foot", "sub_flag": 1}] * 2)),
     "at most 255 different parts"),
    (_raw(_new(children=[{"sub_key": f"p{i}", "sub_flag": 1}
                         for i in range(256)])),
     "at most 255 different parts"),
    (_raw(_new(extra=1)), "exactly these members"),
    (_raw({"key_a": "z1"}), "row z1: it must have exactly these members"),
    (_raw("z1"), "row #1: it must have exactly these members"),
    (_raw([_new()]), "exactly these members"),
    (_raw(_new(), "list_extend"), "takes a JSON list"),
    (_raw([], "list_extend"), "holds no rows"),
    (_raw([], "list_union"), "holds no rows"),
    (_raw(_new(), "set"), "only add new rows to the end"),
    (_raw(_new(), "list_remove", where={"key_a": "cd_aa_foot_1"}),
     "only add new rows to the end"),
    (_raw(_new(), where={"key_a": "x"}), "only add new rows to the end"),
    ({**_raw(_new()), "field": "secondary"}, "only add new rows to the end"),
    (_raw(_new("cd_aa_foot_1", flag=1)), "the game already has row"),
    (_raw(_new("CD_AA_FOOT_1")), "the game already has row")])
def test_what_cannot_be_added_is_refused_with_the_reason(raw, why):
    res = P.add_rows(GAME, _edits([raw, _raw(_new("z_ok"))]))
    (_ed, got), = res.refused
    assert why in got
    assert _keys(res.data)[3:] == ["z_ok"]


def test_the_longest_text_the_file_can_hold_fits():
    res = P.add_rows(GAME, _edits([_raw(_new(key="x" * 254))]))
    assert _keys(res.data)[-1] == "x" * 254


def test_one_bad_row_of_several_leaves_that_change_out_whole():
    res = P.add_rows(GAME, _edits([
        _raw([_new("z1"), _new("z2", flag=5)], "list_union"),
        _raw(_new("z3"))]))
    assert len(res.refused) == 1 and _keys(res.data)[3:] == ["z3"]


def test_a_row_the_game_has_is_nothing_to_do():
    same = {**_new("cd_aa_foot_1")}
    res = P.add_rows(GAME, _edits([_raw(same)]))
    assert res.data is None and not res.refused and res.same == {1: 1}


def test_one_mod_giving_a_row_twice():
    res = P.add_rows(GAME, _edits([
        _raw(_new("z1")), _raw(_new("z1")), _raw(_new("z1", flag=1))]))
    (_ed, why), = res.refused
    assert "adds row z1 twice" in why
    assert _keys(res.data)[3:] == ["z1"]
    assert P.parse_part_table(res.data).rows[-1][5] == 0


def test_the_mod_with_the_higher_priority_wins_a_row_both_add():
    edits = _edits([_raw(_new("z1")), _raw(_new("z2"))], 1, "Low", 9) \
        + _edits([_raw(_new("z1", flag=1)), _raw(_new("z2"))], 2, "High", 1)
    res = P.add_rows(GAME, edits)
    (ed, why), = res.refused
    assert ed.mod_name == "Low"
    assert why.startswith("'High' adds row z1 too")
    rows = P.parse_part_table(res.data).rows[3:]
    assert [(r[0], r[5]) for r in rows] == [("z1", 1), ("z2", 0)]


def test_rows_go_on_top_of_a_whole_file():
    ours = ("z0", "1_x/foot", "", 1, "", 0, ())
    whole = P.PartTable([*GAME.rows, ours], GAME.pairs)

    def add(prio, *raws, name="Mod A"):
        return P.add_rows(GAME, _edits(raws, name=name, prio=prio),
                          whole=whole, whole_mods=["Whole"],
                          whole_priority=5)
    assert _keys(add(9, _raw(_new("z1"))).data)[3:] == ["z0", "z1"]
    # both add z0: the lower number wins, whichever that is
    res = add(9, _raw(_new("z0")))
    assert res.data is None
    assert res.refused[0][1].startswith("'Whole' adds row z0 too")
    res = add(1, _raw(_new("z0")))
    assert P.parse_part_table(res.data).rows[3][6] == (("Foot", 1),)
    assert "'Mod A' and 'Whole' both add row z0" in res.notes[0]
    # the same mod's own file and rows disagree
    res = add(1, _raw(_new("z0")), name="Whole")
    assert "adds row z0 twice" in res.refused[0][1]


def test_the_games_own_row_is_nothing_to_do_when_a_whole_file_changes_it():
    first = GAME.rows[0]
    changed = (*first[:5], 1, first[6])
    whole = P.PartTable([changed, *GAME.rows[1:]], GAME.pairs)

    def add(*raws):
        return P.add_rows(GAME, _edits(raws), whole=whole,
                          whole_mods=["Whole"], whole_priority=5)
    res = add(_raw(_new("cd_aa_foot_1")))
    assert res.data is None and not res.refused and res.same == {1: 1}
    res = add(_raw(_new("cd_aa_foot_1", asset_id="Other")))
    assert "the game already has row" in res.refused[0][1]


def test_a_mod_that_gives_the_winning_row_did_not_lose():
    def by(mod_id, name, flag):
        return _edits([_raw(_new("z1", flag=flag))], mod_id, name, 9 - mod_id)
    res = P.add_rows(GAME, by(1, "A", 0) + by(2, "B", 1) + by(3, "C", 0))
    assert [(e.mod_name, w.split(" adds")[0]) for e, w in res.refused] \
        == [("B", "'C'")]
    # the same with a whole file between them: 'Whole' holds flag 1
    whole = P.PartTable([*GAME.rows, ("z1", "1_x/foot", "", 1, "", 1,
                                      (("Foot", 1),))], GAME.pairs)
    low = _edits([_raw([_new("z1"), _new("z2")], "list_union")], 1, "A", 9)
    res = P.add_rows(GAME, low + by(3, "C", 0), whole=whole,
                     whole_mods=["Whole"], whole_priority=7)
    assert not res.refused
    assert _keys(res.data)[3:] == ["z1", "z2"]
    # alone, A loses that row to the whole file and keeps the other
    res = P.add_rows(GAME, low, whole=whole, whole_mods=["Whole"],
                     whole_priority=7)
    assert res.refused[0][1].startswith("'Whole' adds row z1 too")
    rows = P.parse_part_table(res.data).rows[3:]
    assert [(r[0], r[5]) for r in rows] == [("z1", 1), ("z2", 0)]


# ── import ──────────────────────────────────────────────────────────────

def test_the_add_is_supported_and_other_part_files_are_not():
    v = validate_intents(FULL, _its(_raw(_new())))
    assert v.supported and not v.skipped
    v = validate_intents("character/partprefabtable_dlc_01.pappt",
                         _its(_raw(_new())))
    assert not v.supported and "can't change this file" in v.skipped[0][1]


def test_two_mods_with_rows_of_their_own_do_not_conflict(tmp_path):
    def touches(name, key):
        p = tmp_path / f"{name}.json"
        p.write_text(_parts(name, _new(key)), encoding="utf-8")
        return [{"json_source": str(p)}]
    d = ConflictDetector(None)
    a, b, c = touches("A", "z1"), touches("B", "z2"), touches("C", "Z1")
    assert d._semantic_conflict_info(T, "A", "B", a, b)[1] is False
    assert d._semantic_conflict_info(T, "A", "C", a, c)[1] is True


def _as(target: str, title: str, *rows) -> dict:
    """A mod that writes the file's name as ``target``."""
    d = json.loads(_parts(title, *rows))
    d["targets"][0]["file"] = target
    return {f"{title}.field.json": json.dumps(d)}


def _conflicts(game) -> dict[str, tuple[str, str]]:
    """{"A B": (level, text)} of every pair the conflict list names."""
    return {" ".join(sorted((c.mod_a_name, c.mod_b_name))):
            (c.level, c.explanation)
            for c in ConflictDetector(game.db).detect_all()}


def test_the_conflict_list_sees_one_file_in_every_spelling(game):
    game.mod(_as(T, "Bare", _new("z1")), "Bare", 1)
    game.mod(_as(FULL, "Full", _new("z1", flag=1)), "Full", 2)
    game.mod(_as(T, "Third", _new("z2")), "Third", 3)
    got = _conflicts(game)
    level, text = got["Bare Full"]
    assert level == "semantic" and "Winner: Bare" in text
    level, text = got["Full Third"]
    assert level == "paz" and "Both apply" in text


def test_the_same_row_in_two_mods_is_no_conflict(game):
    game.mod(_as(T, "X", _new("z1")), "X", 1)
    game.mod(_as(FULL, "Y", _new("Z1"), _new("z2")), "Y", 2)
    game.mod(_as(T, "Z", _new("z1")), "Z", 3)
    got = _conflicts(game)
    level, text = got["X Z"]
    assert level == "paz" and "1 row(s) both add are the same" in text
    assert "Winner" not in text
    # another case of the letters is another value
    assert got["X Y"][0] == "semantic"


def test_the_conflict_list_on_a_whole_file_and_rows(game):
    game.mod({FULL: _whole(EXTRA)}, "Whole", 2)
    game.mod(_as(T, "Adds", _new("z1")), "Adds", 1)
    game.mod(_as(T, "Same", _new("z0")), "Same", 3)
    game.mod({FULL: _whole()}, "Second", 4)
    got = _conflicts(game)
    level, text = got["Adds Whole"]
    assert level == "paz" and "Whole installs the whole" in text
    assert "rows of Adds are added to it" in text
    level, text = got["Same Whole"]         # z0 with other values
    assert level == "semantic" and "Winner: Whole" in text, got
    assert got["Second Whole"][0] == "byte_range"


# ── import and Apply on the synthetic game ──────────────────────────────

def _parts(title: str, *rows) -> str:
    return json.dumps({"modinfo": {"title": title}, "format": 3, "targets": [
        {"file": T, "intents": [_raw(r) for r in rows]}]})


def _with_table(title: str, *rows) -> str:
    d = json.loads(_f3(title))
    return json.dumps({"modinfo": d["modinfo"], "format": 3, "targets": [
        {"file": d["target"], "intents": d["intents"]},
        *json.loads(_parts(title, *rows))["targets"]]})


class Parts(Bench):
    """The bench with the part list in the game, a runtime plugin to
    serve files and a way to Apply."""

    def __init__(self, tmp_path: Path, monkeypatch, data: bytes = DATA):
        super().__init__(tmp_path, monkeypatch)
        paz, pamt, _ = build_overlay([(data, {
            "entry_path": FULL, "pamt_dir": "0009", "compression_type": 2,
            "encrypted": True})], game_dir=None)
        assert b"cd_aa_foot_1" not in paz
        d = self.game.dir / "0009"
        d.mkdir()
        (d / "0.paz").write_bytes(paz)
        (d / "0.pamt").write_bytes(pamt)
        plugin = tmp_path / "plugin.bin"
        plugin.write_bytes(b"PLUGIN")
        monkeypatch.setattr(RA, "_find_bundled_runtime_plugin",
                            lambda *, macos=False: plugin)
        (self.game.dir / "bin64").mkdir()
        (self.game.dir / "bin64" / "CrimsonDesert.exe").write_bytes(
            _make_pe64())
        Config(self.db).set(IP.SETTING_KEY, "false")
        Config(self.db).set(RA.SETTING_KEY, "true")

    def mod(self, files: dict, name: str, prio: int, on: int = 1) -> int:
        r = self.drop(files, name)
        assert r.error is None, r.error
        self.set(r.mod_id, priority=prio, enabled=on)
        return r.mod_id

    def set(self, mod_id: int, **kw) -> None:
        for k, v in kw.items():
            self.db.connection.execute(
                f"UPDATE mods SET {k} = ? WHERE id = ?", (v, mod_id))
        self.db.connection.commit()

    def apply(self) -> tuple[P.PartTable | None, list[str]]:
        """The part list the plugin serves (None: the game's own), and
        what the player is told."""
        from cdumm.engine.apply_engine import ApplyWorker
        errors: list[str] = []
        said: list[str] = []
        w = ApplyWorker(self.game.dir, self.game.cdmods / "vanilla",
                        self.game.db_path)
        w.error_occurred.connect(errors.append)
        w.warning.connect(said.append)
        w.run()
        assert not errors, errors
        root = RA.runtime_dir(self.game.dir)
        m = root / "manifest.tsv"
        served = FULL in (m.read_text(encoding="utf-8") if m.exists() else "")
        got = [p for p in root.rglob(T)] if served else []
        assert len(got) == int(served)
        return (P.parse_part_table(got[0].read_bytes()) if got else None,
                said)


@pytest.fixture
def game(tmp_path, monkeypatch):
    b = Parts(tmp_path, monkeypatch)
    yield b
    b.db.close()


def _tail(t: P.PartTable) -> list[str]:
    assert t.rows[:3] == GAME.rows and t.pairs == GAME.pairs
    return [r[0] for r in t.rows[3:]]


def test_import_counts_the_rows_that_can_go_in(game):
    r = game.drop({"a.field.json": _with_table(
        "A", _new("z1"), _new("z2"))}, "A")
    assert r.error is None and "all 3 intent(s)" in r.info
    r = game.drop({"b.field.json": _with_table(
        "B", _new("z1"), _new("cd_aa_foot_1", flag=1),
        _new("cd_aa_foot_1"))}, "B")
    assert "3 intent(s) ready to apply, 1 can't yet" in r.info
    assert "the game already has row cd_aa_foot_1" in r.info
    r = game.drop({"c.field.json": _parts("C", _new("z1", flag=4))}, "C")
    assert "none of the 1 intent(s) can be applied" in r.error


def test_rows_of_every_enabled_mod_are_served_until_it_is_off(game):
    a = game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 2)
    b = game.mod({"b.field.json": _with_table("B", _new("z2"))}, "B", 1)
    t, said = game.apply()
    assert _tail(t) == ["z1", "z2"] and said == []
    game.set(a, enabled=0)
    assert _tail(game.apply()[0]) == ["z2"]
    game.mm.remove_mod(b)
    assert game.apply()[0] is None
    assert not list(RA.runtime_dir(game.game.dir).rglob(T))


def test_a_mod_that_only_adds_rows_is_not_called_broken(game):
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 1)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    assert said == []


def test_the_apply_names_the_mod_whose_row_is_used(game):
    game.mod({"a.field.json": _parts("Low", _new("z1"))}, "Low", 9)
    game.mod({"b.field.json": _parts("High", _new("z1", flag=1))}, "High", 1)
    t, said = game.apply()
    assert _tail(t) == ["z1"] and t.rows[3][5] == 1
    (msg,) = said
    assert "Format 3 mod 'Low': 1 of 1 change(s)" in msg
    assert "'High' adds row z1 too" in msg


def _whole(*rows) -> bytes:
    return P.serialize_part_table(P.PartTable(
        [*GAME.rows, *rows], GAME.pairs))


EXTRA = ("z0", "1_x/foot", "", 1, "", 0, ())


def test_rows_are_added_to_the_whole_file_another_mod_installs(game):
    game.mod({FULL: _whole(EXTRA)}, "Whole", 1)
    game.mod({FULL: _whole()}, "Loser", 5)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z0", "z1"]
    assert "added to the copy 'Whole' installs" in said[0]


def test_a_mod_with_the_whole_file_and_rows(game):
    r = game.drop({"a.field.json": _with_table("A", _new("z1")),
                   FULL: _whole(EXTRA)}, "A")
    assert r.error is None, r.error
    game.db.connection.execute("UPDATE mods SET enabled = 1")
    game.db.connection.commit()
    assert _tail(game.apply()[0]) == ["z0", "z1"]


def test_a_whole_file_that_does_not_read_is_left_out_by_name(game):
    """It is named and not served, and the rows of the other mods go into
    the next copy that reads, or the game's own."""
    keep = (b"x", {"entry_path": "gamedata/a.prefab", "pamt_dir": "0009"})
    broken = (b"junk", {"entry_path": FULL, "pamt_dir": "0009",
                        "mod_name": "Broken", "priority": 1})
    said = (f"'Broken' was installed without {T}: the mod's copy of this "
            f"file can't be read (it doesn't start like the game's own file).")
    assert P.apply_format3_part_rows(
        game.db, game.game.dir, [keep, broken]) == ([keep], [said])
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    out, msgs = P.apply_format3_part_rows(game.db, game.game.dir, [broken])
    assert _tail(P.parse_part_table(out[0][0])) == ["z1"]
    assert msgs == [said]
    whole = (_whole(EXTRA), {**broken[1], "mod_name": "Whole", "priority": 2})
    out, msgs = P.apply_format3_part_rows(
        game.db, game.game.dir, [broken, whole])
    assert _tail(P.parse_part_table(out[0][0])) == ["z0", "z1"]
    assert msgs[0] == said and "'Whole' installs" in msgs[1]


def test_a_game_file_that_cannot_be_read_changes_nothing(
        tmp_path, monkeypatch):
    b = Parts(tmp_path, monkeypatch, DATA + b"more of it " * 9)
    try:
        r = b.drop({"a.field.json": _with_table("A", _new("z1"))}, "A")
        assert "1 intent(s) ready to apply, 1 can't yet" in r.info
        assert f"the game's own {T} can't be read" in r.info
        b.set(r.mod_id, enabled=1)
        out, msgs = P.apply_format3_part_rows(b.db, b.game.dir, [])
        assert out == [] and "can't be read" in msgs[0]
    finally:
        b.db.close()


def _served(game) -> str:
    m = RA.runtime_dir(game.game.dir) / "manifest.tsv"
    return m.read_text(encoding="utf-8") if m.exists() else ""


@pytest.mark.parametrize("cut", ["zeros", "short"])
def test_a_damaged_archive_only_stops_the_rows(game, cut):
    game.mod({"o.field.json": _f3("Other")}, "Other", 1)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 2)
    paz = game.game.dir / "0009" / "0.paz"
    raw = paz.read_bytes()
    paz.write_bytes(bytes(len(raw)) if cut == "zeros" else raw[:20])
    t, said = game.apply()
    assert t is None and "formationinfo" in _served(game)
    (msg,) = said
    assert "Format 3 mod 'A': 1 of 1" in msg
    assert f"the game's own {T} can't be read" in msg
    r = game.drop({"b.field.json": _with_table("B", _new("z2"))}, "B")
    assert r.error is None
    assert "1 intent(s) ready to apply, 1 can't yet" in r.info
    assert "can't be unpacked" in r.info


def test_a_missing_archive_is_named_without_its_folder(game):
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 2)
    (game.game.dir / "0009" / "0.paz").unlink()
    _out, (msg,) = P.apply_format3_part_rows(game.db, game.game.dir, [])
    assert "can't be read (0.paz is missing)" in msg


@pytest.mark.parametrize("damage", ["empty", "zeros", "junk"])
def test_a_damaged_backup_leaves_the_games_own_archive(game, damage):
    src = game.game.dir / "0009"
    van = game.game.cdmods / "vanilla" / "0009"
    van.mkdir(parents=True, exist_ok=True)
    pamt, paz = (src / "0.pamt").read_bytes(), (src / "0.paz").read_bytes()
    if damage == "junk":        # unpacks, and isn't a part list
        paz, pamt, _ = build_overlay([(b"not a part list", {
            "entry_path": FULL, "pamt_dir": "0009",
            "compression_type": 0})], game_dir=None)
    else:
        paz = b"" if damage == "empty" else bytes(len(paz))
    (van / "0.pamt").write_bytes(pamt)
    (van / "0.paz").write_bytes(paz)
    from cdumm.engine.json_patch_handler import _find_pamt_entry
    hit = _find_pamt_entry(T, game.game.cdmods / "vanilla")
    assert hit is not None and Path(hit.paz_file) == van / "0.paz"
    game.mod({"a.field.json": _with_table("A", _new("z1"))}, "A", 1)
    t, said = game.apply()
    assert _tail(t) == ["z1"] and said == []


def test_an_in_place_install_leaves_only_the_rows_out(game):
    from cdumm.engine.apply_engine import ApplyWorker
    game.mod({"a.field.json": _with_table(
        "A", _new("z1"), _new("cd_aa_foot_1"))}, "A", 1)
    Config(game.db).set(IP.SETTING_KEY, "true")
    Config(game.db).set(RA.SETTING_KEY, "false")
    before = {p: p.read_bytes() for p in game.game.dir.glob("0*/*.paz")}
    errors: list[str] = []
    said: list[str] = []
    w = ApplyWorker(game.game.dir, game.game.cdmods / "vanilla",
                    game.game.db_path)
    w.error_occurred.connect(errors.append)
    w.warning.connect(said.append)
    w.run()
    assert not errors, errors
    changed = [p.parent.name for p, b in before.items()
               if p.read_bytes() != b]
    assert changed and "0009" not in changed
    text = "\n".join(said)
    assert "Format 3 mod 'A': 1 of 2 change(s)" in text
    assert "only an install through the CDUMM runtime plugin" in text
    assert "1 row(s) it adds" in text


def test_a_change_without_rows_is_refused_at_import(game):
    d = json.loads(_parts("E"))
    d["targets"][0]["intents"] = [_raw([], "list_union")]
    r = game.drop({"e.field.json": json.dumps(d)}, "E")
    assert r.error and "holds no rows to add" in r.error


# ── what the player reads ───────────────────────────────────────────────

def test_what_the_player_is_told_is_translated(game):
    """Every text this module can say is known to ``localize``."""
    whys = {why for raw in [
        _raw(_new(key_b="")), _raw(_new(key_c=1)), _raw(_new(flag=2)),
        _raw("x"), _raw(_new(children=[1])),
        _raw(_new(children=[{"sub_key": "a", "sub_flag": 1}] * 2)),
        _raw(_new(), "set"), _raw(_new(), "list_extend"),
        _raw([], "list_union"),
        _raw(_new("cd_aa_foot_1", flag=1))]
        for _e, why in P.add_rows(GAME, _edits([raw])).refused}
    whys |= {w for _i, w in P.classify("other.pappt", _its(_raw(_new())))[1]}
    whys |= {P._no_file(), P._unread(P.PartTableError("it ends")),
             P._lost("My; Mod", "z1"), P._IN_PLACE,
             "this mod adds row z1 twice with different values"}
    assert len(whys) == 16
    said = {P._refusal("My; Mod", 1, 2, [w]) for w in whys}
    game.mod({FULL: _whole(EXTRA)}, "Whole", 5)
    game.mod({"a.field.json": _parts(
        "A", _new("cd_aa_foot_1"), _new("z0"))}, "A", 1)
    _t, warned = game.apply()
    said |= {line[2:] for w in warned for line in w.splitlines()
             if line.startswith("- ")}
    assert len(said) == 16 + 3
    en = i18n.load("en") or json.loads(
        (i18n.TRANSLATIONS_DIR / "en.json").read_text(encoding="utf-8"))
    used = {k for k in en if k.startswith("said.part_rows_")}
    assert len(used) == 20
    try:
        for lang in ("de", "ja", "ar"):
            i18n.load(lang)
            for text in said:
                out = i18n.localize(text)
                for word in ("Format 3 mod", " row", " file", " the "):
                    assert word not in out, (lang, text, out)
            for why in whys:
                assert i18n.localize(why) != why, why
    finally:
        i18n.load("en")


@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_several_reasons_are_each_translated(lang):
    """Reasons hold "; " and ", " themselves; none may run into the next."""
    reasons = [
        "row z0: key_b can't be empty; no row of the game leaves it empty",
        "row z1: key_b can't be empty; no row of the game leaves it empty",
        "row z2: flag is 5, and the game only uses 0, 1",
        ("row z3: it must have exactly these members: "
         + ", ".join(P.MEMBERS)),
        P._lost("B's; mod", "z4"),
        "this change holds no rows to add",
        "row z6: flag is 5, and the game only uses 0, 1",
        "row z7: flag is 5, and the game only uses 0, 1"]
    one = P._refusal("A", 8, 9, reasons)
    two = P._refusal("My; Mod", 3, 3, reasons[2:5])
    text = f"2 Format 3 warning(s):\n\n- {one}\n\n- {two}"
    try:
        i18n.load(lang)
        want = [i18n.localize(r) for r in reasons]
        assert not set(want) & set(reasons)
        for i, r in enumerate(want):
            assert "no row of the game" not in r
            if i < 5:
                assert f"z{i}" in r
        for msg in (one, two, text):
            out = i18n.localize(msg)
            assert "Format 3 mod '" not in out, out
            assert "row z" not in out and " more" not in out, out
        got = i18n.localize(text).split("\n")
        assert len(got) == len(text.split("\n"))
        assert got[3:8] == want[1:6]
        assert got[2].endswith(want[0])
        assert got[10].endswith(want[2]) and got[11:] == want[3:5]
    finally:
        i18n.load("en")
