"""One mod with something wrong in it doesn't stop the Apply for the
others: what can't be used is left out, by name, and the rest installs.

Full Applies through the runtime plugin route on
``test_part_prefab_rows_207``'s made-up game.
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

from tests.test_import_keeps_every_part import _byte_patch
from tests.test_part_prefab_rows_207 import game  # noqa: F401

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
