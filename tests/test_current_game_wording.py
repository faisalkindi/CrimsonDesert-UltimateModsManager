"""Only the current game is supported, so what a player reads doesn't talk
about game 2.04 to 2.06, and a message that sends them to an install setting
quotes the label Settings really shows."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from cdumm.archive import papgt_manager as pm
from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207 as E
from cdumm.engine import inplace_install as ip
from cdumm.engine import runtime_apply as ra
from cdumm.engine.format3_handler import Format3Intent
from cdumm.semantic.record_header import key_ordinal_refusal
from tests.test_format3_206_values import _206, _load

TRANSLATIONS = (Path(__file__).resolve().parents[1]
                / "src" / "cdumm" / "translations")
LANGS = {p.stem: json.loads(p.read_text(encoding="utf-8"))
         for p in sorted(TRANSLATIONS.glob("*.json"))}

RUNTIME = "settings.runtime_plugin_signed_installs"
INPLACE = "settings.inplace_signed_installs"

_OLD_GAME = re.compile(r"\b2\.0[4-6]")
#: A quoted setting label, in either language's quotes.
_QUOTED = {
    "en": re.compile(r'"(Install mods [^"]*)"'),
    "de": re.compile(r"„(Mods [^“]*installieren[^“]*)“"),
}


@pytest.mark.parametrize("lang", sorted(LANGS))
def test_no_translation_names_an_old_game_version(lang):
    assert [k for k, v in LANGS[lang].items() if _OLD_GAME.search(v)] == []


@pytest.mark.parametrize(("lang", "count"), [("en", 5), ("de", 5)])
def test_translations_quote_the_runtime_label_as_settings_shows_it(
        lang, count):
    quoted = [q for k, v in LANGS[lang].items() if not k.startswith("said.")
              for q in _QUOTED[lang].findall(v)]
    assert quoted == [LANGS[lang][RUNTIME]] * count


def _messages(monkeypatch) -> dict[str, tuple[str, list[str]]]:
    """Each message that quotes a setting label: its text, and the keys of
    the labels it quotes, in order."""
    monkeypatch.setattr(ra, "runtime_route_offered", lambda **_k: True)
    return {
        "signed index": (pm.SIGNED_INDEX_MESSAGE, [RUNTIME, INPLACE]),
        "signed index, macOS": (
            ra.SIGNED_INDEX_MACOS_NO_PLUGIN_MESSAGE, [RUNTIME, INPLACE]),
        "both on": (ra.CONFLICT_MESSAGE, [RUNTIME, INPLACE]),
        "runtime off": (ra.SETTING_OFF_MESSAGE, [RUNTIME]),
        "in place off": (ip.SETTING_OFF_MESSAGE, [INPLACE]),
        "launcher missing": (
            ra.launch_options_launcher_missing_message("/x/launch.sh"),
            [RUNTIME]),
        "old line": (ra.launch_options_old_line_message(), [RUNTIME]),
    }


def test_messages_quote_the_labels_settings_shows(monkeypatch):
    for name, (text, keys) in _messages(monkeypatch).items():
        assert _QUOTED["en"].findall(text) == [
            LANGS["en"][k] for k in keys], name
        assert not _OLD_GAME.search(text), name


def test_the_german_messages_quote_the_labels_settings_shows(monkeypatch):
    """What ``localize`` makes of the engine's messages."""
    from cdumm import i18n
    messages = _messages(monkeypatch)
    # said through a translation key of their own
    del messages["launcher missing"], messages["old line"]
    i18n.load("de")
    try:
        for name, (text, keys) in messages.items():
            said = i18n.localize(text)
            assert said != text and "nstall mods" not in said, name
            assert _QUOTED["de"].findall(said) == [
                LANGS["de"][k] for k in keys], name
    finally:
        i18n.load("en")


def test_other_refusals_name_no_old_game_version():
    for text in (ra.MACOS_RUNTIME_UNAVAILABLE_MESSAGE, ra.TABLE_206_WHY,
                 ra.DLC_WHY, ip.TABLE_206_WHY, F.game_label(),
                 key_ordinal_refusal("iteminfo.pabgb")):
        assert not _OLD_GAME.search(text), text


def test_a_refusal_still_names_the_detected_game_version():
    """``format3_207`` puts the detected version where ``format3_206``'s
    reasons say "this game version": for a change it can't place, and for a
    table it can't open."""
    body, header = _load(_206, "wantedinfo")
    batch = [E.BatchIntent(1, "m", 0, Format3Intent(
        entry="", key=0, field="_increasePrice", op="set", new=1))]
    res = E.build_table_207("wantedinfo.pabgb", body, header, batch,
                            game="game 9.08.07")
    (_bi, why), = res.refused
    assert "so on game 9.08.07 a record is only written at key 0" in why
    assert F.THIS_GAME not in why

    res = E.build_table_207("notatable.pabgb", body, header, batch,
                            game="game 9.08.07")
    (_bi, why), = res.refused
    assert "values can't be written into this table on game 9.08.07" in why
    assert F.THIS_GAME not in why
