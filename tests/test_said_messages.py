"""What the engine says is shown in the user's language (``i18n.localize``).

Every ``said.*`` text is filled in and has to be found again, and messages
as the engine writes them are looked up.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from cdumm import i18n

TRANSLATIONS = Path(i18n.__file__).resolve().parent / "translations"
LANGS = sorted(p.stem for p in TRANSLATIONS.glob("*.json") if p.stem != "en")
_FIELD = re.compile(r"\{(\w+)\}")


def _texts(lang: str) -> dict[str, str]:
    d = json.loads((TRANSLATIONS / f"{lang}.json").read_text("utf-8"))
    return {k: v for k, v in d.items() if k.startswith("said.")}


@pytest.fixture
def language():
    yield i18n.load
    i18n.load("en")


def _filled(text: str) -> str:
    shapes = {"n": "3", "total": "4", "count": "5", "version": "2.07",
              "other": "2.06", "code": "R-WHERE"}
    return _FIELD.sub(lambda m: shapes.get(m[1], f"Zz{m[1].title()}"), text)


def test_no_text_has_a_field_tr_takes_itself():
    """``tr(key, **fields)``: a field called key was an error, not a text."""
    bad = [k for k, v in _texts("en").items() if "key" in _FIELD.findall(v)]
    assert bad == []


@pytest.mark.parametrize("lang", LANGS)
def test_every_text_is_found_and_translated(lang, language):
    en, there = _texts("en"), _texts(lang)
    language(lang)
    lost = [k for k, v in en.items()
            if there.get(k, v) != v
            and i18n.localize(_filled(v)) == _filled(v)]
    assert lost == []


#: as the engine writes them; none of these was translated
MESSAGES = [
    ("'Food' gives no text of their own for some of its strings in Korean "
     "(1), Russian (3); its English text is used there"),
    ("CDUMM couldn't tell which language your game uses, so translated string "
     "tables are served only for the language they were made for"),
    ("the condition uses CheckX, and where the game keeps that check's values "
     "isn't proven"),
    ("the mod removes the condition here without saying which one it means, "
     "and game 2.07.03 has one at this place that may not be the one the mod "
     "was made for. Its checks can be changed with '.tree'"),
    ("key 12 is already in a DLC copy of iteminfo, whose record would take "
     "the new one's place when the game loads the DLC"),
    ("match on _list[]: '[]' is any element of the list, and with $ne, $nin "
     "or $ncontains that could mean one element or every one; name the "
     "element by its number"),
    ("an equipment slot's number (slot_index) is its place in the record's "
     "list on every slot of game 2.07.03, and this would leave number 5 at "
     "place 3"),
    ("the new store isn't laid out the way every store of the game is: two "
     "rows have one save slot (raw_e)"),
    ("'A': its changes to every element of a list leave the elements other "
     "mods add to 5 record(s) as those mods give them (a, b, c and 2 more)"),
    ("'A' was installed without 0008/gamedata/x.prefab: the mod's copy of "
     "this file is empty (0 bytes)."),
]
_ENGLISH = re.compile(r"\b(the|this|isn't|couldn't|which|every|with|used)\b")


@pytest.mark.parametrize("text", MESSAGES)
def test_a_message_of_the_engine_is_translated(text, language):
    language("de")
    said = i18n.localize(text)
    assert said != text
    rest = said.split(": two rows")[0]      # that reason stays English
    assert not _ENGLISH.search(rest), said


#: several reasons in one message, and a reason with something round it
TOGETHER = [
    ("Format 3 mod 'My Mod': 2 of 5 intent(s) on 'iteminfo.pabgb' refused on "
     "game 2.07.03. A.b: 1e300 is too large for a 32-bit floating-point "
     "number; C.d: the change's number is too large for its field"),
    ("R0.f, R1.f, R2.f, and 20 more: key 12 is already in the table; "
     "R23.f: op grow isn't one CDUMM knows; R24.f: no record has key 7"),
    ("A.b: no record has key 7; C.d: no record has key 8; and 3 more"),
    ("A.b: the key of record 12 (Sword) is the hash of its _count, which is "
     "5 for A, and the mod gives 6; the game would never find the record; "
     "C.d: no record has key 7"),
    ("A.b: member _a of element 3 has no place on game 2.07.03 (no record "
     "has key 7)"),
    "  - 12x no record has key 7",
    "ui/a.xml (the game's archives hold no file of that path)",
]


@pytest.mark.parametrize("text", TOGETHER)
def test_every_reason_of_a_message_is_translated(text, language):
    language("de")
    said = i18n.localize(text)
    # (a record's own label, "record 12 (Sword)", stays as it is)
    assert not _ENGLISH.search(said) and "no record" not in said, said
    assert said.count(";") == text.count(";")


def test_a_reason_stays_whole_where_a_value_stands_inside_it(language):
    language("ja")
    first, second = ("A.b: no element of _l matches 5",
                     "C.d: no record has key 7")
    assert i18n.localize(f"{first}; {second}") == (
        i18n.localize(first) + "; " + i18n.localize(second))


@pytest.mark.parametrize("lang", ["de", "ja"])
@pytest.mark.parametrize("reason", [
    ("drops.item_key: 5 is too large for its 4-byte floating-point "
     "number"),
    ("CheckItem's count can't be 5: the game holds a whole number of 4 "
     "byte(s) there"),
    "no record has key 8"])
def test_the_start_of_a_refusal_is_not_taken_into_a_reason(
        reason, lang, language):
    head = ("Format 3 mod 'My Mod': 2 of 5 intent(s) on 'iteminfo.pabgb' "
            "refused on game 2.07.03. ")
    other = "Axe.y: no record has key 7"
    language(lang)
    alone = i18n.localize(head + other).removesuffix(i18n.localize(other))
    assert "refused" not in alone
    why = "Sword.x: " + i18n.localize(reason)
    assert why != "Sword.x: " + reason
    assert i18n.localize(f"{head}Sword.x: {reason}") == alone + why
    assert i18n.localize(f"{head}Sword.x: {reason}; {other}") == (
        alone + why + "; " + i18n.localize(other))
    assert i18n.localize(f"{head}{other}; Sword.x: {reason}") == (
        alone + i18n.localize(other) + "; " + why)


def test_a_long_list_of_files_does_not_hold_up_the_window(language):
    language("de")
    began = time.perf_counter()
    for name in ("gamedata/iteminfo{}.dlc_01.pabgb", "My.Mod.v{}.txt",
                 "match {{'a': {}}}.b"):
        i18n.localize("'My Mod' targets " + ", ".join(
            name.format(i) for i in range(40)))
        i18n.localize(", ".join(name.format(i) for i in range(40)))
    assert time.perf_counter() - began < 5


def test_the_note_on_dlc_copies_is_translated(language):
    language("de")
    for copies in ("1 DLC table copy", "12 DLC table copies"):
        said = i18n.localize(
            f"CDUMM also serves {copies} with the same value edits, because "
            f"the game loads them too and they hold the edited records:\n"
            f"- iteminfo.pabgb")
        assert said.startswith("CDUMM liefert auch ")
        assert said.endswith("\n- iteminfo.pabgb")
