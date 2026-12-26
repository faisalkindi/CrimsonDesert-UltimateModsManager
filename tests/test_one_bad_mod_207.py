"""One mod with something wrong in it doesn't stop the Apply for the
others: what can't be used is left out, by name, and the rest installs.

Full Applies through the runtime plugin route on
``test_part_prefab_rows_207``'s made-up game.
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from cdumm.engine import apply_progress as AP
from cdumm.engine import runtime_apply as RA
from cdumm.engine.paloc_handler import parse_paloc_file
from tests.test_game_source import _archive, _text
from tests.test_import_keeps_every_part import _byte_patch
from tests.test_part_prefab_rows_207 import (  # noqa: F401
    _new,
    _parts,
    game,
)

STRINGS = "gamedata/stringtable/binary__"


def _names(game) -> list[str]:  # noqa: F811
    root = RA.runtime_dir(game.game.dir)
    return sorted(p.relative_to(root / "files").as_posix()
                  for p in (root / "files").rglob("*") if p.is_file())


def _raw_mod(game, name: str, text: str, prio: int = 1) -> int:  # noqa: F811
    """A card whose stored JSON file holds ``text``."""
    p = game.tmp / f"{name}.stored.json"
    p.write_text(text, encoding="utf-8")
    got = game.db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, json_source) "
        "VALUES (?, 'paz', 1, ?, ?)", (name, prio, str(p)))
    game.db.connection.commit()
    return got.lastrowid


# ── progress ────────────────────────────────────────────────────────────

def _progress(game) -> list[tuple[int, str]]:  # noqa: F811
    from cdumm.engine.apply_engine import ApplyWorker
    got: list[tuple[int, str]] = []
    errors: list[str] = []
    w = ApplyWorker(game.game.dir, game.game.cdmods / "vanilla",
                    game.game.db_path)
    w.progress_updated.connect(lambda pct, msg: got.append((pct, msg)))
    w.error_occurred.connect(errors.append)
    w.run()
    assert not errors, errors
    return got


def test_every_step_after_the_tables_says_what_it_does(
        game, monkeypatch):  # noqa: F811
    for group, lang in (("0019", "kor"), ("0020", "eng"), ("0022", "rus")):
        _archive(game.game.dir, group,
                 [(f"{STRINGS}/{lang}/item.paloc", _text(lang))])
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    _raw_mod(game, "Words", json.dumps({"format": 3, "targets": [
        {"file": "localizationstring_eng.paloc", "intents": [
            {"op": "new_record", "entry": "550", "key": 7,
             "field": "value", "new": "Mask"}]}]}))
    clock = [0.0]

    def later() -> float:
        clock[0] += AP.EVERY + 1
        return clock[0]
    monkeypatch.setattr(AP, "time", SimpleNamespace(monotonic=later))
    got = _progress(game)
    said = [m for _pct, m in got]
    for text in ("Reading the mods' texts", "Building the Korean texts",
                 "Building the English texts", "Building the Russian texts",
                 "Reading the mods' character parts",
                 "Combining the mods' files",
                 "Checking the DLC's copies of the tables"):
        assert f"{text}..." in said, said
    assert any(m.startswith("Checking 4 changed file(s)... ") for m in said)
    # a piece of a language's work repeats its stage
    assert any(m.startswith("Building the Russian texts... ")
               and m.endswith(" s") for m in said)
    pcts = [p for p, _m in got]
    assert pcts == sorted(pcts), got
    served = [n for n in _names(game) if n.endswith("item.paloc")]
    assert len(served) == 3
    body = (RA.runtime_dir(game.game.dir) / "files" / served[0]).read_bytes()
    assert "Mask" in [r.value for r in parse_paloc_file(body).entries]


# ── a preset pack's note ────────────────────────────────────────────────

def test_the_note_on_presets_is_worked_out_beside_the_window(
        game, monkeypatch):  # noqa: F811
    """It reads the game's tables for seconds, and froze the window."""
    from cdumm.engine import import_handler as I
    from cdumm.engine.variant_handler import import_multi_variant
    from cdumm.gui import fluent_window as W
    where: list = []

    def note(db, mid, doc, _dir) -> str:
        where.append(threading.current_thread())
        (cards,), = db.connection.execute("SELECT COUNT(*) FROM mods")
        return f"{len(doc['patches'])} patch(es) of mod {mid}, {cards} card(s)"
    monkeypatch.setattr(I, "_table_patch_note", note)
    presets = []
    for n in "ab":
        p = game.tmp / f"{n}.json"
        p.write_text(_byte_patch(n), encoding="utf-8")
        presets.append((p, json.loads(p.read_text(encoding="utf-8"))))
    res = import_multi_variant(
        presets, game.tmp / "Pack.zip", game.game.dir,
        game.game.cdmods / "mods", game.db,
        initial_selection={presets[0][0]}, note=False)
    assert where == [] and res["info"] == ""
    done = threading.Event()
    told: list[str] = []
    monkeypatch.setattr(W, "_tell_parts_lost",
                        lambda _win, note: told.append(note))
    win = SimpleNamespace(
        _db=game.db, _game_dir=game.game.dir,
        _dispatcher=SimpleNamespace(call=lambda f, *a: (f(*a), done.set())))
    W._tell_table_note(win, res)
    assert done.wait(20)
    assert told == [f"1 patch(es) of mod {res['mod_id']}, 1 card(s)"]
    assert where[0] is not threading.main_thread()
