"""i18n audit guardrails (2026-06 audit).

Four invariants:

1. Every literal ``tr("...")`` key used in the GUI modules touched by
   the audit resolves to a real entry in en.json (no raw-key fallback
   leaking into the UI).
2. de.json carries every key en.json has, and nothing extra: missing
   count == 0 AND extras count == 0.
3. Every ``{placeholder}`` that appears in an English string appears
   in the German string for the same key (and vice versa), so
   ``str.format(**kwargs)`` never drops or KeyErrors a substitution.
4. The same for every other language, but only for the keys it has: a key
   it doesn't have yet is shown in English, so new texts can be added
   without translating them everywhere first.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from string import Formatter

import pytest

REPO = Path(__file__).resolve().parents[1]
TRANSLATIONS = REPO / "src" / "cdumm" / "translations"

# Files reworked by the i18n audit. Every literal tr() key in these
# must exist in en.json.
AUDITED_FILES = [
    "src/cdumm/gui/pages/settings_page.py",
    "src/cdumm/gui/pages/asi_page.py",
    "src/cdumm/gui/pages/mods_page.py",
    "src/cdumm/gui/pages/about_page.py",
    "src/cdumm/gui/pages/reshade_page.py",
    "src/cdumm/gui/pages/bug_report_page.py",
    "src/cdumm/gui/pages/tool_page.py",
    "src/cdumm/gui/pages/activity_page.py",
    "src/cdumm/gui/components/config_panel.py",
    "src/cdumm/gui/preset_picker.py",
    "src/cdumm/gui/conflict_view.py",
    "src/cdumm/gui/bug_report.py",
    "src/cdumm/gui/pages/game_data_page.py",
    "src/cdumm/gui/pages/mod_maker_view.py",
    "src/cdumm/gui/pages/mod_maker_widgets.py",
    "src/cdumm/engine/mod_maker.py",
    "src/cdumm/engine/mod_maker_data.py",
    "src/cdumm/gui/fluent_window.py",
]

# Literal-only: tr("key" / tr('key'. Deliberately does NOT match
# tr(f"...") dynamic keys (e.g. activity.cat_{category}), those are
# covered by their own per-category keys.
_TR_RE = re.compile(r"""\btr\(\s*(["'])([^"'{}]+)\1""")

# Keys that reach tr() by another way: a table of keys, a page's
# PageTexts, or trn(), which adds _one or _many.
_NAMED_RE = re.compile(r"""["']((?:maker|gamedata)\.\w+)["']""")

# conflict_view routes level labels through a key dict + level_label();
# assert those keys too since no literal tr("conflicts.level_*") exists.
_LEVEL_KEY_RE = re.compile(r"""["'](conflicts\.level_\w+)["']""")


def _load(lang: str) -> dict:
    with open(TRANSLATIONS / f"{lang}.json", encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def en() -> dict:
    return _load("en")


@pytest.fixture(scope="module")
def de() -> dict:
    return _load("de")


def _placeholders(s: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", s))


def test_all_literal_tr_keys_resolve_in_en(en):
    missing: list[str] = []
    for rel in AUDITED_FILES:
        text = (REPO / rel).read_text(encoding="utf-8")
        keys = {m.group(2) for m in _TR_RE.finditer(text)}
        if rel.endswith("conflict_view.py"):
            keys |= {m.group(1) for m in _LEVEL_KEY_RE.finditer(text)}
        keys |= {m.group(1) for m in _NAMED_RE.finditer(text)}
        for key in sorted(keys):
            if key not in en and not {f"{key}_one", f"{key}_many"} <= set(en):
                missing.append(f"{rel}: {key}")
    assert not missing, (
        "tr() keys with no en.json entry (would render as raw keys):\n"
        + "\n".join(missing))


def test_audited_files_actually_use_tr(en):
    """Sanity check that the regex finds keys at all, guards against a
    silent regex break making the resolution test vacuous."""
    total = 0
    for rel in AUDITED_FILES:
        text = (REPO / rel).read_text(encoding="utf-8")
        total += len(list(_TR_RE.finditer(text)))
    assert total > 100, f"suspiciously few tr() literals found: {total}"


def test_de_missing_zero_vs_en(en, de):
    missing = [k for k in en if k not in de]
    assert not missing, (
        f"de.json missing {len(missing)} key(s) vs en.json: {missing}")


def test_de_has_no_extra_keys(en, de):
    extras = [k for k in de if k not in en]
    assert not extras, f"de.json has keys en.json lacks: {extras}"


def test_placeholder_parity_en_de(en, de):
    bad = []
    for key, en_val in en.items():
        de_val = de.get(key)
        if de_val is None:
            continue  # covered by the missing-keys test
        if _placeholders(en_val) != _placeholders(de_val):
            bad.append(
                f"{key}: en={_placeholders(en_val)} de={_placeholders(de_val)}")
    assert not bad, "placeholder mismatches en<->de:\n" + "\n".join(bad)


def _fields(s: str) -> list[str] | None:
    """The fields ``str.format`` finds in ``s``, or None when its braces
    don't pair up and it can't be formatted at all."""
    try:
        return sorted(name for _text, name, _spec, _conv
                      in Formatter().parse(s) if name is not None)
    except ValueError:
        return None


@pytest.mark.parametrize("lang", sorted(
    f.stem for f in TRANSLATIONS.glob("*.json") if f.stem != "en"))
def test_every_language_keeps_the_placeholders(en, lang):
    texts = _load(lang)
    bad = [f"{key}: en={_fields(en[key])} {lang}={_fields(text)}"
           for key, text in texts.items()
           if key in en and _fields(text) != _fields(en[key])]
    assert not bad, f"placeholder mismatches en<->{lang}:\n" + "\n".join(bad)


def test_translation_files_are_valid_json():
    for f in sorted(TRANSLATIONS.glob("*.json")):
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)
        assert isinstance(data, dict) and data, f"{f.name} empty/invalid"
        assert all(isinstance(v, str) for v in data.values()), (
            f"{f.name} has non-string values")


def test_no_key_is_written_twice():
    """JSON keeps the last of two equal keys, so the first text would lose
    its translation without a word. Two branches merged can do that."""
    from collections import Counter
    from pathlib import Path

    import cdumm.i18n as i18n
    twice = {}
    for f in sorted(Path(i18n.TRANSLATIONS_DIR).glob("*.json")):
        def pairs(items, name=f.name):
            again = [k for k, n in Counter(k for k, _v in items).items()
                     if n > 1]
            if again:
                twice[name] = again
            return dict(items)
        json.loads(f.read_text(encoding="utf-8-sig"),
                   object_pairs_hook=pairs)
    assert twice == {}


def _notes() -> dict[str, str]:
    """The engine's notes that start with a mod's name, filled in."""
    given = {"n": "3", "total": "5", "count": "2", "game": "game 2.07.03",
             "names": "record 5 'Sword'; list[2], My_Item",
             "why": "it is broken", "error": "no such file"}
    return {k: v.replace("{mod}", "Kliff's Mod").format_map(
        {f: given.get(f, f"x{f}") for f in _fields(v)})
        for k, v in _load("en").items()
        if k.startswith("said.") and v.startswith("'{mod}")}


@pytest.mark.parametrize("lang", ["de", "ja"])
def test_two_notes_on_one_line_are_both_translated(lang):
    """An Apply joins a mod's notes with "; ". One text took both for one
    message, and all but the end of it stayed English."""
    from cdumm import i18n
    notes = _notes()
    assert len(notes) > 20
    i18n.load(lang)
    try:
        said = {k: i18n.localize(v) for k, v in notes.items()}
        assert all(said[k] != v for k, v in notes.items())
        wrong = [(a, b) for a in notes for b in notes if i18n.localize(
            f"{notes[a]}; {notes[b]}") != f"{said[a]}; {said[b]}"]
        assert wrong == []
        many = i18n.localize("; ".join(notes.values()))
        assert many == "; ".join(said.values())
    finally:
        i18n.load("en")


def test_a_reason_of_several_parts_stays_with_its_message():
    from cdumm import i18n
    why = "element 1: no; 'list[2]': no such place; 'x' stays"
    given = {"mod": "A", "table": "iteminfo", "why": why}
    i18n.load("de")
    try:
        for key in ("said.apply_table_no_dlc", "said.apply_table_dlc"):
            en = _load("en")[key].format(**given)
            assert i18n.localize(en) == i18n.tr(key, **given)
    finally:
        i18n.load("en")
