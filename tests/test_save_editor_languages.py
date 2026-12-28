"""The Save Editor in other languages than English: every text comes from the
translation files, and a language change keeps an open save with its changes."""
# ruff: noqa: F811 - fixtures of test_save_editor_page are used by name
from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt

from cdumm import i18n
from cdumm.engine import save_editor as S
from tests import save_editor_synthetic as Y
from tests.test_mod_maker_languages import SETTERS, _call_arg_is_text, _fixed, _name
from tests.test_save_editor_page import (  # noqa: F401 - fixtures
    _qapp,
    click,
    open_first,
    opened,
    pick,
    place,
    texts,
    type_in,
    wait,
)

pytestmark = pytest.mark.save_editor

SRC = Path(__file__).resolve().parents[1] / "src" / "cdumm"
ENGINE = ("dlc_gate", "item_origins", "journal_tables", "knowledge_rule",
          "map_tables", "people_links", "people_tables", "quest_edits",
          "quest_finish", "quest_guard", "quest_layout", "quest_tables",
          "quest_work", "save_alerts", "save_bag", "save_camp", "save_editor",
          "save_everything", "save_file", "save_items", "save_journal",
          "save_knowledge", "save_look", "save_map", "save_people", "save_place",
          "save_quests", "save_storage", "save_supplies", "skill_tree")
PAGES = ("alert_view", "bag_dialog", "bulk_dialogs", "everything_view",
         "item_grid", "item_panel",
         "journal_board", "journal_view", "people_canvas", "people_view",
         "quest_dialogs", "quest_tree_view", "quest_view", "save_editor_page",
         "skill_tree_view", "slot_art", "world_map_canvas", "world_map_view",
         "worn_view")
FILES = (*(f"engine/{n}.py" for n in ENGINE),
         *(f"gui/pages/{n}.py" for n in PAGES))
KEY = re.compile(r"save\.[a-z]+\.\w+")


def texts_of(lang: str) -> dict[str, str]:
    return json.loads((SRC / "translations" / f"{lang}.json").read_text(
        encoding="utf-8"))


EN, DE = texts_of("en"), texts_of("de")


@pytest.fixture
def language():
    yield i18n.load
    i18n.load("en")


def _tree(rel: str) -> ast.Module:
    return ast.parse((SRC / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("rel", [f for f in FILES if "/pages/" in f])
def test_no_text_of_the_page_is_written_in_the_code(rel):
    """What is put on screen directly; the engine's texts are asked for in
    the test of the whole page."""
    bad = [f"{rel}:{a.lineno}: {_fixed(a)!r}"
           for n in ast.walk(_tree(rel)) if isinstance(n, ast.Call)
           and _name(n) in SETTERS for a in n.args
           if re.search(r"[A-Za-z]{2,}", _fixed(a) or "")
           and _call_arg_is_text(_fixed(a))]
    assert not bad, "\n".join(bad)


def test_every_key_exists_and_none_is_left_over():
    used: set[str] = set()
    for rel in FILES:
        for n in ast.walk(_tree(rel)):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                    and KEY.fullmatch(n.value) and n.value != "save.save":
                used |= {n.value} if n.value in EN else {
                    f"{n.value}_one", f"{n.value}_many"}
    there = {k for k in EN if KEY.fullmatch(k)}
    assert used - there == set()
    assert there - used == set()


def test_a_language_change_keeps_the_open_save(language, opened, place):
    Y.write_slot(place / "slot0")
    p = opened()
    open_first(p)
    assert not p.in_use()
    pick(p, Y.OATS)
    type_in(p, S.COUNT, "99")
    assert p.in_use()
    before = [c.id for c in p._doc.changes()]
    assert before and EN["save.page.discard"] in texts(p)
    doc = p._doc
    language("de")
    p.retranslate_ui()
    wait(lambda: not p._tasks)
    assert p._doc is doc and [c.id for c in doc.changes()] == before
    assert p.in_use() and p._kind == "bag"
    seen = texts(p).split("\n")
    assert DE["save.page.discard"] in seen
    assert not [t for t in seen if KEY.fullmatch(t)]
    labels = {EN[k] for k in EN if k.startswith("save.page.")
              and EN[k] != DE[k] and "{" not in EN[k]} - set(DE.values())
    # the made-up tables have their names only in English
    labels -= {it.title for it in doc.listed()}
    assert not labels & set(seen)
    language("en")
    p.retranslate_ui()
    wait(lambda: not p._tasks)
    assert EN["save.page.discard"] in texts(p)
    assert [c.id for c in p._doc.changes()] == before


def test_the_page_turns_round_for_arabic(language, _qapp, opened, place):
    Y.write_slot(place / "slot0")
    language("ar")
    _qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    try:
        p = opened()
        open_first(p)
        click(p._kind_buttons["bag"])
        assert not p.grab().isNull()
        assert p._list.mapTo(p, p._list.rect().center()).x() \
            < p._editor.mapTo(p, p._editor.rect().center()).x()
    finally:
        _qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def _ink(w, left: int, right: int) -> bool:
    """Whether anything is painted between two columns of ``w``."""
    image = w.grab().toImage()
    ground = image.pixel(image.width() // 2, image.height() - 1)
    scale = image.devicePixelRatio()
    return any(image.pixel(x, y) != ground
               for x in range(int(left * scale), int(right * scale))
               for y in range(image.height()))


def test_a_wrapped_line_keeps_its_last_letter(_qapp):
    """Right-to-left, Qt paints a line one space too far to the left."""
    from cdumm.gui.page_texts import Wrapped
    word = "\u0634\u062e\u0635"
    lb = Wrapped(" ".join([word] * 12))
    lb.setWordWrap(True)
    assert lb.contentsMargins().left() == 0
    lb.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    assert lb.contentsMargins().left() > 0
    line = lb.fontMetrics().horizontalAdvance(" ".join([word] * 4))
    lb.resize(line + 1 + lb.contentsMargins().left(), 200)
    assert lb.heightForWidth(lb.width()) >= 3 * lb.fontMetrics().height()
    assert _ink(lb, 0, lb.width()) and not _ink(lb, 0, 1)
    lb.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    assert lb.contentsMargins().left() == 0


def test_a_box_to_tick_stands_where_its_text_starts(_qapp):
    from cdumm.gui.pages.world_map_view import _Check
    box = _Check(14)
    box.setText("")
    box.resize(200, 24)
    assert _ink(box, 0, 20) and not _ink(box, 180, 200)
    box.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    assert _ink(box, 180, 200) and not _ink(box, 0, 20)
