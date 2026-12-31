"""The Game Data page in other languages than English: every text comes from
the translation files, a language change keeps the user's work, what goes
into a mod is the same in every language, and what the engine says in
English is shown in the user's language (``i18n.localize``)."""
# ruff: noqa: F811 - fixtures of test_mod_maker_view are used by name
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

from PySide6.QtCore import QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cdumm import i18n
from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.i18n import localize, tr

SRC = Path(__file__).resolve().parents[1] / "src" / "cdumm"
FILES = ("engine/mod_maker.py", "engine/mod_maker_data.py",
         "gui/pages/mod_maker_view.py", "gui/pages/mod_maker_widgets.py",
         "gui/pages/game_data_page.py")


def texts_of(lang: str) -> dict[str, str]:
    return json.loads((SRC / "translations" / f"{lang}.json").read_text(
        encoding="utf-8"))


EN, DE = texts_of("en"), texts_of("de")


@pytest.fixture
def language():
    yield i18n.load
    i18n.load("en")


# ── the source ──────────────────────────────────────────────────────


#: Texts that stay in English: they go into the mod, which is shared, or are
#: code of another kind.
ALLOWED = {
    "CDUMM Mod Maker", " change{} made with CDUMM's mod maker",
    "world pos (X, Y, Z)",              # looked for in code, shown through tr
    "asset not in index",               # shown through localize
    "video preview unavailable: %s",    # logged
    # looked for in what the engine says
    "set of one unrolled drop", "no DLC copy of",
    "only its DLC copy holds it", "isn't an item", "no element of",
    "one of DropSetInfo",
    " (*.field.json *.json)", "tuple[str, str]",
}
#: What sets a text on screen; a single word counts in these.
SETTERS = {"setText", "setToolTip", "setPlaceholderText", "setPlainText",
           "setAccessibleName", "setWindowTitle", "setOnText", "setOffText",
           "label", "button", "PushButton", "PrimaryPushButton", "BodyLabel",
           "CaptionLabel", "StrongBodyLabel", "SubtitleLabel", "QLabel",
           "Action", "_set_status", "_say", "_show_text", "_flash_maker",
           "MakerError", "BadValue"}


def _fixed(node) -> str | None:
    """The fixed words of a string or f-string."""
    if isinstance(node, ast.JoinedStr):
        return "{}".join(v.value for v in node.values
                         if isinstance(v, ast.Constant))
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _name(call: ast.Call) -> str:
    return getattr(call.func, "id", getattr(call.func, "attr", ""))


@pytest.mark.parametrize("rel", FILES)
def test_no_text_of_the_page_is_written_in_the_code(rel):
    tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
    skip: set[int] = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) \
                and n.body and isinstance(n.body[0], ast.Expr):
            skip.add(id(n.body[0].value))           # its docstring
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and getattr(n.func.value, "id", "") in (
                    "logger", "log"):
            skip.update(map(id, ast.walk(n)))
        elif isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) \
                and _name(n.exc) in ("ValueError", "TypeError"):
            skip.update(map(id, ast.walk(n)))       # caught in the code
        elif isinstance(n, ast.JoinedStr):
            skip.update(id(c) for c in ast.walk(n) if c is not n)
    direct = {id(a) for n in ast.walk(tree) if isinstance(n, ast.Call)
              and _name(n) in SETTERS for a in n.args}
    bad = []
    for n in ast.walk(tree):
        text = _fixed(n) if id(n) not in skip else None
        if not text or text in ALLOWED:
            continue
        if re.search(r"SELECT |UPDATE |[{;] *\n|\{ .*; \}", text):
            continue                    # SQL and style sheets
        if re.search(r"[A-Za-z]{2,}[ ,.:]+[A-Za-z]{2,}", text) \
                and " " in text.strip() \
                or id(n) in direct and re.search(r"[A-Za-z]{2,}", text) \
                and _call_arg_is_text(text):
            bad.append(f"{rel}:{n.lineno}: {text!r}")
    assert not bad, "text for the user outside the translation files:\n" \
        + "\n".join(bad)


def _call_arg_is_text(text: str) -> bool:
    """Not a style name (``flat``), a key or a colour."""
    return text[:1].isupper()


def _keys(tree) -> tuple[set[str], set[str]]:
    """(keys, keys that come as ``_one`` and ``_many``) named in a file."""
    named = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
             and isinstance(n.value, str)
             and re.fullmatch(r"(maker|gamedata)\.\w+", n.value)}
    counted = {k for k in named if f"{k}_many" in EN}
    return named - counted, counted


def test_every_key_exists_and_none_is_left_over():
    used: set[str] = set()
    for rel in FILES:
        one, counted = _keys(ast.parse((SRC / rel).read_text(
            encoding="utf-8")))
        used |= one | {f"{k}{end}" for k in counted
                       for end in ("_one", "_many")}
    there = {k for k in EN if k.startswith(("maker.", "gamedata."))}
    assert used - there == set()
    assert there - used == set()


# ── the engine's messages ───────────────────────────────────────────


#: These are put together from several strings in the code, so they are
#: looked for word for word in ``test_real_messages...`` instead, or are how
#: any two messages are joined.
GLUED = {
    "names_more", "strings_left_out", "strings_refused",
    "import_added_unreadable", "import_tables_with", "stale_differs_one",
    "stale_differs_many", "stale_lacks_one", "stale_lacks_many",
    "texture_game", "runtime_no_archive", "runtime_past_end",
    "runtime_not_that_file", "apply_warnings", "apply_warnings_bytes",
    "apply_skipped_no_folder", "apply_skipped_index", "f3_refused_elements",
    "bp_edits_refused", "bp_crashed", "bp_at", "bp_times", "bp_no_source",
    "bp_no_source_closest", "gear_enhance_kind", "game_versions",
    "half_character", "dlc_copy", "dlc_copies", "variant_nothing",
    "variant_something", "new_part_differs", "new_part_unknown",
    "restore_second", "unlock_unknown_pair", "restore_flag_own",
    "clash_base", "patch_old_one", "patch_old_many", "f3_lost",
    "f3_lost_added", "import_files_left", "import_files_left_paz",
    "import_json_folder", "import_f3_bundle_failed", "left_not_in_game",
    "left_no_folder", "left_other_folder", "left_option", "f3_overrides",
    "f3_element_twice", "f3_unnamed_removed", "f3_drop_fill",
    "f3_drop_total", "f3_name_not_written", "f3_field_bytes",
    "f3_drop_no_item", "f3_old_differs", "f3_old_changed_by",
    "f3_key_taken_by", "f3_list_together", "f3_names_refused",
    "f3_names_refused_via", "f3_table_not_checked", "f3_table_not_listed",
    "f3_no_field", "f3_member_unknown", "f3_list_row_twice",
    "f3_stock_added", "f3_stock_both", "f3_store_order", "ui_old"}


def test_the_engine_still_says_what_is_translated():
    """A message reworded in the engine would quietly be English again."""
    def plain(s: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"\{[^}]*\}", "{}", s)).strip()
    said = []
    for f in sorted((SRC / "engine").glob("*.py")) + sorted(
            (SRC / "archive").glob("*.py")) + [SRC / FILES[-1]]:
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.JoinedStr):
                said.append(plain("".join(
                    v.value if isinstance(v, ast.Constant) else "{}"
                    for v in n.values)))
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                said.append(plain(n.value))
    said = "\0".join(said)
    gone = [k for k, v in EN.items() if k.startswith("said.")
            and k.removeprefix("said.") not in GLUED and plain(v) not in said]
    assert gone == []
    assert not {f"said.{k}" for k in GLUED} - set(EN)


def _filled(text: str) -> str:
    """A template with something in every field."""
    odd = {"n": "3", "total": "1,204", "count": "7", "code": "R-HEADER",
           "version": "2.07.03", "other": "2.07.02", "places": "offset 12"}
    return re.sub(r"\{(\w+)\}", lambda m: odd.get(m[1], f"x{m[1]}x"), text)


def test_every_known_message_is_translated(language):
    language("de")
    for key, text in EN.items():
        if key.startswith("said."):
            assert localize(_filled(text)) == _filled(DE[key]), key


def test_real_messages_of_the_engine(language):
    from cdumm.archive.pathc_handler import dds_truncation_reason
    from cdumm.engine import bytepatch_translate as T
    from cdumm.engine import stale_archive as S
    from cdumm.engine.apply_engine import _build_206_format3_message, _table_warning_heading
    from cdumm.engine.runtime_apply import RuntimeApplyRefused
    from cdumm.engine.texture_mod_handler import TruncatedTextureError
    language("de")

    why = [(f"its index records other versions of "
           f"{S._show(f'{i}.paz' for i in range(7))} than your game has, "
           f"and the mod doesn't include those files"),
           "its meta/0.paver is from game 2.06.1; yours is 2.07.03"]
    got = localize("CDUMM didn't import this mod:\n- "
                   + S.stale_message("0008/0.paz", why))
    assert got.startswith("CDUMM hat diesen Mod nicht importiert:\n"
                          "- 0008/0.paz: Die Kopie dieses Mods")
    assert "4.paz und 2 weitere als dein Spiel" in got
    assert "stammt aus Spiel 2.06.1; deines ist 2.07.03)" in got

    bad = [T._Change(i, {"record_key": 5, "offset": 16 * i}, b"", b"")
           for i in range(5)]
    res = T.GroupResult(1, "Big; Mod", "iteminfo.pabgb", "iteminfo", 5)
    res.wheres = [c.where() for c in bad]
    text = ("'Big; Mod': iteminfo.pabgb: record 5, offset 0 (0x0): lands on "
            "Arrow's key, name or ordinal bytes, which a value change can't "
            "express")
    res.refusals = [T.Refusal("R-HEADER", [i], text) for i in range(5)]
    line = res.messages("game 2.07.03")[0]
    got = localize(f"Byte-patch mod 'Big; Mod': 0 of 5 change(s) to "
                   f"iteminfo.pabgb applied as field edits on game 2.07.03; "
                   f"the rest were refused. {line}")
    assert "trifft die Bytes von Schlüssel, Name oder Position von Arrow" \
        in got
    assert "(5 Änderungen); bei " in got and got.endswith("[R-HEADER]")
    assert "und 2 weitere [" in got and "Spiel 2.07.03" in got
    assert " change" not in got and " refused" not in got

    heading = _table_warning_heading(["Byte-patch mod 'x'", "y"]) + ":"
    assert localize(heading) == "2 Format-3-/Byte-Patch-Warnung(en):"
    said = _build_206_format3_message(
        [{"mod_id": 1, "mod_name": "Shops", "targets": ["storeinfo.pabgb"]},
         {"mod_id": 2, "mod_name": "Loot", "targets": ["dropsetinfo.pabgb"]}],
        [], [{"mod_id": 1, "target": "storeinfo.pabgb", "refused": 7,
              "intents": 9, "reasons": ["some reason"] * 7}], "")
    got = localize(said).split("\n")
    assert got[0].startswith("2 Format-3-Mod(s) ändern Datentabellen von "
                             "dieser Spielversion,")
    assert got[1] == ("  - „Shops“ an storeinfo.pabgb: 7 von 9 Änderung(en) "
                      "nicht möglich")
    assert got[2] == "      some reason"
    assert got[7] == "      ...und 2 weitere Gründe (siehe Aktivitätsprotokoll)"
    assert got[8] == "  - „Loot“ ändert dropsetinfo.pabgb"
    assert got[-1].startswith("Jede Datentabelle hat")

    refused = str(RuntimeApplyRefused(
        "Runtime plugin install refused, and no game file was changed:",
        [("0099/0.pamt: the game has no 0099 folder for this index to point "
         "into")] * 10))
    got = localize(refused).split("\n")
    assert got[2] == ("- 0099/0.pamt: das Spiel hat keinen Ordner 0099, auf "
                      "den dieser Index verweisen könnte")
    assert got[-1] == "- ...und 2 weitere"

    dds = (b"DDS " + (124).to_bytes(4, "little") + bytes(4)
           + (64).to_bytes(4, "little") * 2 + bytes(8)
           + (1).to_bytes(4, "little")).ljust(76, b"\0") \
        + (32).to_bytes(4, "little") + (4).to_bytes(4, "little") + b"DXT1"
    short = dds_truncation_reason(dds.ljust(140, b"\0"), (0, 0, 0, 0))
    assert short
    got = localize(str(TruncatedTextureError([f"ui/a.dds: {short}"])))
    assert got.startswith("1 Textur(en) in diesem Mod sind kürzer")
    assert "ui/a.dds: abgeschnittene Textur: Die Datei hat 140 Bytes" in got
    assert "jeder Array-Ebene und Würfelseite" in got


def test_what_is_not_known_stays_as_it_is(language):
    odd = "Something new; it says: a, b. 100% {braces}\n- and more\n\nend"
    assert localize(odd) == odd
    language("de")
    assert localize(odd) == odd
    assert localize("") == "" and localize(None) is None
    # known and unknown together
    assert localize("Mod.zip: There is nothing to install.\nOdd one.") == \
        "Mod.zip: Es gibt nichts zu installieren.\nOdd one."
    assert localize("max: There is nothing to install.") == \
        "max: Es gibt nichts zu installieren."      # a mod named max
    language("en")
    assert localize("There is nothing to install.") == \
        "There is nothing to install."


def test_a_long_message_doesnt_take_long(language):
    import time
    language("de")
    text = "\n".join(f"- mod {i}: reason {i}; and, some. more: words"
                     for i in range(300))
    t = time.perf_counter()
    assert localize(text) == text
    assert time.perf_counter() - t < 5


# ── what is stored ──────────────────────────────────────────────────


from tests.test_mod_maker_view import (  # noqa: F401 - fixtures
    ARROW,
    SHOP,
    FakeCatalog,
    _qapp,
    opened,
    show,
    type_in,
    wait,
)


def test_mods_and_drafts_are_the_same_in_every_language(
        language, tmp_path, monkeypatch):
    import cdumm.engine.mod_maker_data as data
    from tests.test_mod_maker_view import ROWS
    monkeypatch.setattr(data, "table_rows",
                        lambda kind, _lz, _t, key: ROWS[(kind, key)])
    made = {}
    for lang in ("en", "de", "ar"):
        language(lang)
        d = M.Draft(FakeCatalog(tmp_path))
        d.name = "Cheap arrows"
        d.set_text(D.SHOPS, SHOP, ARROW, "stock", "99")
        path = tmp_path / f"{lang}.json"
        assert M.save_draft(d, path)
        saved = json.loads(path.read_text(encoding="utf-8"))
        # what the change was, to be said if it can't be used any more
        assert "Hernand General, Arrow" in saved["edits"][0].pop("text")
        made[lang] = (M.to_format3(d, d.name), saved,
                      M.suggested_filename(d.name))
    assert made["en"] == made["de"] == made["ar"]
    assert "1 change made with CDUMM's mod maker" in json.dumps(made["ar"])
    # a draft of one language opens in another
    language("en")
    d = M.load_draft(FakeCatalog(tmp_path), tmp_path / "ar.json")
    assert d.problem == "" or d.problem is None
    assert [c.text for c in d.changes()] == [
        "Hernand General, Arrow: in stock 60 → 99"]


def test_typed_switch_and_number_values_work_in_german(language):
    language("de")
    s = D._setting("on", "Is dyeable", 0, 0, 1, kind="switch")
    assert D.parse_text(s, "Ein") == 1 and D.parse_text(s, "on") == 1
    assert D.parse_text(s, "Aus") == 0
    assert s.show(1) == "Ein"
    whole = D._setting("stock", "Vorrat", 5, 1, 1_000_000)
    for typed in ("12.000", "12,000", "12 000", "12000"):
        assert D.parse_text(whole, typed) == 12_000
    rate = D._setting("rate", "Droprate", 5, 0, 1_000_000, scale=10_000,
                      unit="%")
    assert D.parse_text(rate, "1,5") == D.parse_text(rate, "1.5 %") == 15_000
    with pytest.raises(D.BadValue, match="Vorrat: Gib eine ganze Zahl von 1 "
                                         "bis 1,000,000 ein"):
        D.parse_text(whole, "viel")


def test_names_follow_cdumms_language_then_steams(language, monkeypatch,
                                                  tmp_path):
    from cdumm.engine import language as L
    monkeypatch.setattr(L, "detect_steam_language", lambda _g: "french")
    language("de")
    assert D.name_groups(tmp_path) == ["0027", "0026", "0020"]
    language("uk")                      # the game has no Ukrainian
    assert D.name_groups(tmp_path) == ["0026", "0020"]


# ── on screen ───────────────────────────────────────────────────────


def _on_screen(w) -> list[str]:
    from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit, QPlainTextEdit, QWidget
    out = []
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    for c in (w, *w.findChildren(QWidget)):
        out += [c.toolTip(), c.accessibleName()]
        if isinstance(c, (QLabel, QAbstractButton)):
            out.append(c.text())
        if isinstance(c, QLineEdit):
            out.append(c.placeholderText())
        if isinstance(c, QPlainTextEdit):
            out += [c.placeholderText(), *c.toPlainText().split("\n")]
    return [t for t in out if t]


def _still_english(w) -> set[str]:
    """English texts of the page on screen that German has another for."""
    english = {v for k, v in EN.items() if v != DE[k]
               and k.startswith(("maker.", "gamedata.", "main.", "nav."))}
    return {t for t in _on_screen(w) if t in english} - set(DE.values())


def test_the_mod_maker_in_german(language, opened, monkeypatch):
    language("de")
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "99")
    v._see.click()
    shown = _on_screen(v)
    assert "Mod erstellen" in shown and "Läden" in shown
    assert "Was dieser Laden verkauft" in shown
    assert "Vorrat" in shown and "Original: 60" in shown
    assert "Hernand General, Arrow: Vorrat 60 → 99" in shown
    assert not any(re.fullmatch(r"(maker|gamedata)\.\w+", t) for t in shown)
    assert _still_english(v) == set()


def test_a_language_change_keeps_the_changes(language, opened):
    v = opened()
    show(v, D.SHOPS, SHOP)
    type_in(v, ARROW, "stock", "99")
    v._name.setFocus()
    QTest.keyClicks(v._name, "Arrows")
    assert v._make.text() == "Make mod"
    language("de")
    v.retranslate_ui()
    wait(lambda: v._load is None)
    assert v._name.text() == "Arrows"
    assert v._make.text() == "Mod erstellen"
    assert [c.text for c in v._draft.changes()] == [
        "Hernand General, Arrow: Vorrat 60 → 99"]
    assert v._kind == D.SHOPS
    assert _still_english(v) == set()
    language("en")
    v.retranslate_ui()
    wait(lambda: v._load is None)
    assert v._make.text() == "Make mod"
    assert [c.text for c in v._draft.changes()] == [
        "Hernand General, Arrow: in stock 60 → 99"]


def test_the_page_turns_round_for_arabic(language, _qapp, opened):
    from PySide6.QtCore import Qt
    language("ar")
    _qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    try:
        v = opened()
        show(v, D.SHOPS, SHOP)
        wait(lambda: v._editor.field(ARROW, "stock").width() > 0)
        left = v._list.mapTo(v, v._list.rect().topLeft()).x()
        right = v._editor.mapTo(v, v._editor.rect().topLeft()).x()
        assert left > right             # the list is on the right side
        assert not v.grab().isNull()    # and its rows can be painted
        # a Latin name stands beside its picture, not on the far side
        name = v._editor._cards[ARROW].name
        assert name.text() == "Arrow"
        assert name.alignment() & Qt.AlignmentFlag.AlignRight
        assert name.alignment() & Qt.AlignmentFlag.AlignAbsolute
        # and an Arabic sentence that starts with one still reads from the
        # right
        type_in(v, ARROW, "stock", "99")
        v._see.click()
        line, = v._lines.values()
        assert line.text.text().startswith("\u200fHernand General")
        assert not v._draft.changes()[0].text.startswith("\u200f")
        _qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        assert not name.alignment() & Qt.AlignmentFlag.AlignAbsolute
    finally:
        _qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def test_the_whole_page_in_german_and_back(language, _qapp):
    from cdumm.gui.pages.game_data_page import GameDataPage, file_type_guide, maker_help
    language("de")
    page = GameDataPage()
    try:
        assert _still_english(page) == set()
        assert page._maker_tab.text() == "Mods erstellen"
        assert "„Mods erstellen“" in file_type_guide()
        assert "„Mod erstellen“" in maker_help()
        assert not re.search(r"\{\w+\}", file_type_guide() + maker_help())
        language("en")
        page.retranslate_ui()
        assert page._maker_tab.text() == "Make a mod"
        assert page._type_combo.itemText(0) == "All types"
        assert [page._table.horizontalHeaderItem(i).text()
                for i in range(5)] == ["Name", "Folder", "Archive", "Type",
                                       "Size"]
        language("de")
        page.retranslate_ui()
        assert _still_english(page) == set()
        assert tr("gamedata.title") == "Spieldaten"
    finally:
        page.maker.stop()
        page.close()


def test_a_grid_marks_unverified_cells_by_more_than_their_text(language,
                                                               _qapp):
    from cdumm.gui.pages import game_data_page as P
    language("de")
    page = P.GameDataPage()
    try:
        page._show_grid(["_key", P.WORLD_POS, "x"],
                        [["1", "2", P.UNVERIFIED]])
        assert page._pv_grid.horizontalHeaderItem(1).text() == \
            "Weltposition (X, Y, Z)"
        it = page._pv_grid.item(0, 2)
        assert it.text() == "(ungeprüft)" and it.data(P._UNVERIFIED_ROLE)
    finally:
        page.maker.stop()
        page.close()


@pytest.mark.parametrize("lang", sorted(
    p.stem for p in (SRC / "translations").glob("*.json")))
def test_the_sidebar_fits_its_labels(language, _qapp, lang):
    """The menu cut long labels off ("Rescan Game Files" in most
    languages); it also has to widen while it is open."""
    from PySide6.QtWidgets import QWidget
    from qfluentwidgets import FluentIcon, NavigationInterface
    from qfluentwidgets.components.navigation.navigation_widget import NavigationWidget

    from cdumm.gui.fluent_window import fit_navigation
    keys = [k for k in json.loads((SRC / "translations" / "en.json")
                                  .read_text(encoding="utf-8"))
            if k.startswith("nav.") and not k.endswith("tooltip")]
    before = NavigationWidget.EXPAND_WIDTH
    win = QWidget()
    win.resize(1700, 800)
    nav = NavigationInterface(win)
    nav.setMinimumExpandWidth(1400)
    try:
        nav.setExpandWidth(220)
        language("en")
        for k in keys:
            nav.addItem(k, FluentIcon.INFO, tr(k))
            # the font offscreen can be far wider than the real one
            font = nav.widget(k).itemWidget.font()
            font.setPixelSize(8)
            nav.widget(k).itemWidget.setFont(font)
        nav.panel.expand(useAni=False)
        language(lang)
        items = [i.widget for i in nav.panel.items.values()]
        for k in keys:
            nav.widget(k).setText(tr(k))
        fit_navigation(nav.panel, items)
        assert 220 <= nav.panel.width() == nav.panel.expandWidth < 340
        for k in keys:
            w = nav.widget(k).itemWidget
            # what qfluentwidgets leaves for the text beside the icon
            assert w.fontMetrics().horizontalAdvance(tr(k)) <= w.width() - 57, k
    finally:
        NavigationWidget.EXPAND_WIDTH = before
        win.deleteLater()


def test_a_reason_with_a_semicolon_after_a_file_name(language):
    language("de")
    why = ("the changes match game 1.13 and game 2.00, which give different "
           "fields; CDUMM can't tell which was meant")
    alone = localize(why)
    assert alone != why
    assert localize(f"'Big; Mod': iteminfo.pabgb: {why}") \
        == f"'Big; Mod': iteminfo.pabgb: {alone}"
