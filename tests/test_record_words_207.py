"""Words a Format 3 mod gives as the text of a record: the record gets the
string's index, and the words go to the game's string tables.

The string half runs on made-up tables. The record half needs an install:
set CDUMM_GAME_DIR to a game 2.07.0x folder (read only).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import paloc_strings_207 as S
from cdumm.engine import table_codec_206 as C
from cdumm.engine.paloc_handler import serialize_paloc_file

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, lazies, table
from .test_paloc_strings_207 import _built, _loader, _pf, _recs

game = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _db(*sources) -> SimpleNamespace:
    """A mod list of ``(id, name, json path)``, all of one priority."""
    rows = [(i, n, str(p), 3) for i, n, p in sources]

    def execute(sql, args=()):
        return SimpleNamespace(
            fetchall=lambda: rows,
            fetchone=lambda: next(((r[2],) for r in rows if r[0] in args),
                                  None))
    return SimpleNamespace(connection=SimpleNamespace(execute=execute))


def _mod(tmp_path: Path, *strings: tuple[str, str], lang="eng") -> Path:
    p = tmp_path / f"mod{len(list(tmp_path.iterdir()))}.json"
    p.write_text(json.dumps({"format": 3, "targets": [
        {"file": f"localizationstring_{lang}.paloc", "intents": [
            {"op": "new_record", "entry": k, "key": 7, "field": "value",
             "new": t} for k, t in strings]}]}), encoding="utf-8")
    return p


def _groups(game: Path, *groups: str) -> Path:
    """A game folder with those language folders (``_loader`` reads them)."""
    for g in groups:
        (game / g).mkdir()
        for name in ("0.pamt", "0.paz"):
            (game / g / name).write_bytes(b"x")
    return game


# -- the string tables --------------------------------------------------

def test_words_need_a_string_of_their_own(tmp_path):
    ships = _mod(tmp_path, ("100", "Blade"))
    _groups(tmp_path, "0020")
    check = S.WordCheck(_db((1, "A", ships), (2, "B", tmp_path / "none")),
                        tmp_path, load=_loader())
    assert check(2, 7, 550, "Cloth Armor") is None
    assert check(2, 7, 100, "Sword") is None        # the game's own words
    assert "one of the game's ('Sword'" in check(2, 7, 100, "Blade")
    assert check(1, 7, 100, "whatever") is None     # the mod's own string
    assert "category 7 in its string table and 6" in check(1, 6, 100, "x")
    # the mod's own string that can't be written doesn't stand for them
    for file, key, tag, cat in (("quest.paloc", "100", 7, 7),
                                ("item.paloc", "150", 7, 7)):
        bad = S.WordCheck(None, tmp_path, load=_loader(), own=[
            (f"{S.STRINGTABLE_PREFIX}eng/{file}", [SimpleNamespace(
                entry=key, key=tag, field="value", op="new_record",
                new="Coat")])])
        assert "one of the game's" in bad(0, cat, int(key), "Pet")
    kor = S.WordCheck(None, tmp_path, load=_loader(), own=[
        ("localizationstring_kor.paloc", [SimpleNamespace(
            entry="550", key=7, field="value", op="set", new="Bogi")])])
    assert kor(0, 7, 550, "Pet") is None
    assert "holds category 99" in kor(0, 99, 550, "Pet")
    assert "holds category 99" in check(2, 99, 550, "x")
    assert "half of a character" in check(2, 7, 550, "Cloth \ud800")
    broken = S.WordCheck(_db(), tmp_path, load=_loader(fail=("0020",)))
    assert "can't be read" in broken(2, 7, 550, "x")


def test_words_are_a_new_string_in_every_language(tmp_path, monkeypatch):
    """One mod gives words only, one ships its strings in Korean and
    English and has words for another. No language is left without, and a
    string the mod ships keeps the mod's own text."""
    ships = _mod(tmp_path, ("560", "Coat"))
    db = _db((1, "Ships", ships), (2, "Words", tmp_path / "none.json"))
    (tmp_path / "none.json").write_text("{}", encoding="utf-8")
    _groups(tmp_path, "0019", "0020")
    monkeypatch.setattr(S, "has_string_tables", lambda r: True)
    real = S.build_string_tables
    monkeypatch.setattr(S, "build_string_tables", lambda root, edits, **k:
                        real(root, edits, **{**k, "load": _loader()}))
    out, msgs = S.apply_format3_strings(db, tmp_path, [], texts=[
        (2, "Words", 7, 550, "Cloth Armor"), (1, "Ships", 7, 560, "No"),
        (1, "Ships", 7, 570, "Hat")])
    res = SimpleNamespace(entries=out)
    for group in ("0019", "0020"):
        data, meta = _built(res, group)
        assert _recs(data) == [
            (7, "100", "Sword"), (7, "200", "Shield"),
            (7, "550", "Cloth Armor"), (7, "560", "Coat"), (7, "570", "Hat"),
            (7, "900", "Helm")]
        assert sorted(meta["mods"]) == ["Ships", "Words"]
    assert any(m.startswith("Words gives the text of 1 new string")
               for m in msgs)


BUILD = S.build_string_tables
#: the game's own strings in three languages
SHOWN = {g: {"item.paloc": [(7, "100", sword), (7, "200", shield)]}
         for g, sword, shield in (("0019", "Geom", "Bangpae"),
                                  ("0020", "Sword", "Shield"),
                                  ("0027", "Schwert", "Schild"))}


def _apply(tmp_path, monkeypatch, *texts, mods=("A", "B"), ships=(),
           fail=()):
    _groups(tmp_path, *(g for g in SHOWN if not (tmp_path / g).is_dir()))
    (tmp_path / "none.json").write_text("{}", encoding="utf-8")
    db = _db(*((i, n, dict(ships).get(n, tmp_path / "none.json"))
               for i, n in enumerate(mods, 1)))
    monkeypatch.setattr(S, "has_string_tables", lambda r: True)
    monkeypatch.setattr(S, "build_string_tables", lambda root, edits, **k:
                        BUILD(root, edits, **{**k, "load": _loader(
                            per_group=SHOWN, fail=fail)}))
    out, msgs = S.apply_format3_strings(db, tmp_path, [], texts=texts)
    return {m["pamt_dir"]: {k: v for _t, k, v in _recs(d)}
            for d, m in out}, msgs


def test_the_games_own_words_change_no_language(tmp_path, monkeypatch):
    """A record that names the game's string by its English words needs its
    index only: no language's text is replaced with English."""
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 100, "Sword"))
    assert got == {} and msgs == []
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 100, "Sword"),
                       (1, "A", 7, 550, "Pet"))
    assert got == {g: {"100": t["item.paloc"][0][2],
                       "200": t["item.paloc"][1][2], "550": "Pet"}
                   for g, t in SHOWN.items()}
    assert msgs == [("A gives the text of 1 new string(s) in one language "
                     "only; it is used in every language of the game")]


def test_two_mods_with_one_new_index_and_other_words(tmp_path, monkeypatch):
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                       (2, "B", 7, 550, "Feed"))
    assert {t["550"] for t in got.values()} == {"Feed"} and len(got) == 3
    said = [m for m in msgs if "different words" in m]
    assert len(said) == 1       # not once per language
    assert "'A' and 'B' both use the new string 550" in said[0]
    assert "what 'A' adds shows 'Feed' and not 'Pet'" in said[0]
    # the same words are no clash
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                       (2, "B", 7, 550, "Pet"))
    assert not any("different words" in m for m in msgs)
    # another mod's text that stands in for English takes their place
    for lang in ("kor", "eng"):
        ships = {"B": _mod(tmp_path, ("550", "Bogi"), lang=lang)}
        got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                           ships=ships)
        assert {t["550"] for t in got.values()} == {"Bogi"}
        assert len([m for m in msgs
                    if "shows 'Bogi' and not 'Pet'" in m]) == 1
    # but a translation of them in its own language doesn't
    edits = S.edits_from_targets(2, "B", 3, [
        ("localizationstring_kor.paloc", [SimpleNamespace(
            entry="550", key=7, field="value", op="new_record",
            new="Bogi")])])[0]
    res = BUILD(tmp_path, S.word_edits([(1, "A", 7, 550, "Pet")], [1],
                                       {}) + edits,
                groups=["0019"], load=_loader(per_group=SHOWN))
    assert not any("different words" in n for n in res.notes)


def test_the_words_shown_are_named_right_with_three_mods(tmp_path,
                                                         monkeypatch):
    def said(c):
        return [m for m in _apply(
            tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
            (2, "B", 7, 550, "Feed"), (3, "C", 7, 550, c),
            mods=("A", "B", "C"))[1] if "different words" in m]
    msgs = said("Hug")
    assert len(msgs) == 2
    assert "what 'A' adds shows 'Hug' and not 'Pet'" in msgs[0]
    assert "what 'B' adds shows 'Hug' and not 'Feed'" in msgs[1]
    (msg,) = said("Pet")
    assert "what 'B' adds shows 'Pet' and not 'Feed'" in msg


def test_a_mods_words_are_its_english_text(tmp_path, monkeypatch):
    """It ships the same string in Korean only: Korean shows that one, and
    every other language the record's words."""
    ships = {"A": _mod(tmp_path, ("550", "Bogi"), ("560", "Moja"),
                       lang="kor")}
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                       ships=ships)
    assert {g: t["550"] for g, t in got.items()} == {
        "0019": "Bogi", "0020": "Pet", "0027": "Pet"}
    assert {t["560"] for t in got.values()} == {"Moja"}
    assert not any("every language" in m or "left out" in m for m in msgs)
    assert any("German (1); its English text is used there" in m
               for m in msgs), msgs


def test_one_mod_with_two_texts_for_a_string_is_told(tmp_path, monkeypatch):
    """In two tables, which are built apart."""
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                       (1, "A", 7, 550, "Sword of Pet"))
    assert {t["550"] for t in got.values()} == {"Sword of Pet"}
    assert len([m for m in msgs if "gives the new string 550 two texts" in m
                and "shows 'Sword of Pet' and not 'Pet'" in m]) == 1


def test_one_new_index_in_two_categories(tmp_path):
    tables = {"0020": {"item.paloc": [(7, "100", "Sword")],
                       "interaction.paloc": [(6, "300", "Open")]}}
    res = BUILD(tmp_path, S.word_edits(
        [(1, "A", 7, 550, "Pet"), (2, "B", 6, 550, "Feed")], [1, 2], {}),
        groups=["0020"], load=_loader(per_group=tables))
    ((ed, why),) = res.refused
    assert ed.mod_name == "B" and "'A' uses the new string 550 too" in why
    # nothing of B's is in the game, so nothing says it is
    assert [n for n in res.notes if n.startswith("B")] == []
    # one mod isn't told that it clashes with another
    res = BUILD(tmp_path, S.word_edits(
        [(1, "A", 7, 550, "Pet"), (1, "A", 6, 550, "Feed")], [1], {}),
        groups=["0020"], load=_loader(per_group=tables))
    assert "the mod gives the new string 550 two categories (7 and 6)" \
        in res.refused[0][1]


def test_one_index_in_two_tables_is_no_clash(tmp_path):
    """Both texts are shown: a record finds its own by its category."""
    tables = {"0020": {"item.paloc": [(7, "100", "Sword")],
                       "interaction.paloc": [(6, "300", "Open")]}}
    mine = S.edits_from_targets(2, "B", 3, [
        (f"{S.STRINGTABLE_PREFIX}eng/interaction.paloc", [SimpleNamespace(
            entry="550", key=6, field="value", op="new_record",
            new="Feed")])])[0]
    res = BUILD(tmp_path, S.word_edits([(1, "A", 7, 550, "Pet")], [1], {})
                + mine, groups=["0020"], load=_loader(per_group=tables))
    assert not res.refused and res.added == 2
    assert not any("different words" in n for n in res.notes)


def test_what_is_said_of_words_is_true(tmp_path, monkeypatch):
    every = "used in every language"
    # not the text that is shown
    msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                  (2, "B", 7, 550, "Feed"))[1]
    assert [m.split()[0] for m in msgs if every in m] == ["B"]
    # not in a language that can't be read
    msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                  fail=("0027",))[1]
    assert not any(every in m for m in msgs)
    # both texts another mod's replaced
    msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                  (1, "A", 7, 550, "Wave"), (2, "B", 7, 550, "Feed"))[1]
    for lost in ("Pet", "Wave"):
        assert len([m for m in msgs if f"'Feed' and not '{lost}'" in m]) == 1
    # the English text is the one quoted
    two = []
    for n, name in enumerate("AB", 1):
        two += S.edits_from_targets(n, name, 3, [
            (f"localizationstring_{lang}.paloc", [SimpleNamespace(
                entry="550", key=7, field="value", op="new_record",
                new=name + lang)]) for lang in ("kor", "eng")])[0]
    res = BUILD(tmp_path, two, groups=["0019", "0020"], load=_loader())
    (msg,) = [m for m in res.notes if "different words" in m]
    assert "shows 'Beng' and not 'Aeng'" in msg


def test_words_stay_when_the_mods_own_string_cant_be_written(tmp_path,
                                                             monkeypatch):
    p = _mod(tmp_path, ("550", "Coat"))
    p.write_text(p.read_text(encoding="utf-8").replace(
        "localizationstring_eng.paloc",
        S.STRINGTABLE_PREFIX + "eng/quest.paloc"), encoding="utf-8")
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                       ships={"A": p})
    assert {t["550"] for t in got.values()} == {"Pet"} and len(got) == 3
    assert any("by the name quest.paloc" in m for m in msgs)


def test_a_string_shipped_and_given_as_words_counts_once(tmp_path,
                                                         monkeypatch):
    msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                  ships={"A": _mod(tmp_path, ("550", "Pet"))},
                  fail=("0027",))[1]
    assert any("'A': 1 of 1 text(s)" in m for m in msgs), msgs


def test_an_in_place_install_takes_no_new_words(tmp_path):
    _groups(tmp_path, "0020")
    check = S.WordCheck(_db((1, "A", tmp_path / "none")), tmp_path,
                        load=_loader(), in_place=True)
    assert "in-place install" in check(1, 7, 550, "Pet")
    assert check(1, 7, 100, "Sword") is None    # needs no new string


@pytest.mark.parametrize("lang", ["de", "ja", "ar"])
def test_the_notes_are_translated(tmp_path, monkeypatch, lang):
    from cdumm import i18n
    msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 550, "Pet"),
                  (1, "A", 7, 550, "Wave"))[1]
    i18n.load(lang)
    try:
        said = [i18n.localize(m) for m in msgs]
    finally:
        i18n.load("en")
    assert all(s != m and "'Wave'" in s for s, m in zip(
        said, msgs, strict=True) if "two texts" in m)


def test_words_over_a_new_string_of_a_replaced_table(tmp_path):
    other = serialize_paloc_file(_pf([(7, "100", "Sword"),
                                      (7, "550", "Paz words")]))
    for text, n in (("Pet", 1), ("Paz words", 0)):
        edits = S.word_edits([(1, "A", 7, 550, text)], [1], {})
        res = BUILD(tmp_path, edits, groups=["0020"], load=_loader(),
                    base_for=lambda _g, p: other
                    if p.endswith("item.paloc") else None,
                    base_mods=lambda _g, _p: ["PazMod"])
        said = [m for m in res.notes if "different words" in m]
        assert len(said) == n
        assert all("'PazMod' and 'A' both use" in m for m in said)


def test_a_clash_is_said_when_a_language_cant_be_read(tmp_path, monkeypatch):
    """The other languages get the words, the clash is said once, and the
    language left out is named the way the player knows it."""
    got, msgs = _apply(tmp_path, monkeypatch, (1, "A", 7, 100, "Sword"),
                       (1, "A", 7, 550, "Pet"), (2, "B", 7, 550, "Feed"),
                       fail=("0027",))
    assert {g: t["550"] for g, t in got.items()} == {
        "0019": "Feed", "0020": "Feed"}
    assert got["0019"]["100"] == "Geom"
    assert len([m for m in msgs if "different words" in m]) == 1
    left = [m for m in msgs if "left out" in m]
    assert len(left) == 2
    assert all("the game's German text can't be read" in m for m in left)


def test_a_mods_strings_still_stand_in_for_each_other(tmp_path):
    """Words are English; a mod whose strings are Korean only still fills
    the other languages with its Korean text."""
    edits, _bad = S.edits_from_targets(1, "K", 3, [
        ("localizationstring_kor.paloc", [SimpleNamespace(
            entry="550", key=7, field="value", op="new_record", new="K")])])
    edits += S.word_edits([(1, "K", 7, 570, "Hat")], [1], {1: 3})
    res = S.build_string_tables(tmp_path, edits, groups=["0020"],
                                load=_loader())
    texts = {k: v for _t, k, v in _recs(_built(res, "0020")[0])}
    assert texts["550"] == "K" and texts["570"] == "Hat"


# -- the records --------------------------------------------------------

KEY, SRC = 3000000001, 1000350
INDEX = (KEY << 32) | 0x60


def _clone(name: dict | str, key: int = KEY) -> dict:
    return {"op": "clone_record", "source_key": SRC, "new_key": key,
            "new_name": f"Made_Up_{key}", "patches": [
                {"path": f"interaction_name.{k}", "new": v}
                for k, v in name.items()]}


def _build(*mods, words=lambda *_a: None) -> E.TableResult:
    _base, dlc = lazies("interactioninfo")
    return E.build_table_207(
        "interactioninfo.pabgb", *table("interactioninfo"), batch(*mods),
        game="game 2.07.03", dlc_keys=lambda: {
            r.key for r in dlc.table.records},
        dlc_copies=lambda: [("dlc_01", *table("interactioninfo.dlc_01"))],
        words=words)


def _name(body: bytes, header: bytes, key: int) -> tuple:
    base, _dlc = lazies("interactioninfo")
    t = C.frame_table(body, header, base.table.fields,
                      base.table.frame.key_size, table="interactioninfo")
    n = t.tree(key).children[base.field_names().index("_interactionName")]
    return tuple(c.value for c in n.children)


@game
def test_the_record_gets_the_index_and_the_log_the_words():
    asked = []
    res = _build([_clone({"index": INDEX, "default": "Pet the bear"})],
                 words=lambda *a: asked.append(a))
    assert not res.refused, res.refused
    assert _name(res.new_body, res.new_header, KEY) == \
        (6, INDEX, str(INDEX).encode())
    ops = [op for v in res.ops.values() for op in v]
    want = (1, "mod 1", 6, INDEX, "Pet the bear")
    assert E.texts_of(ops) == [want]
    assert asked[-1] == (1, 6, INDEX, "Pet the bear")
    # the final gate builds the table again from the log
    again = E.build_table_207(
        "interactioninfo.pabgb", *table("interactioninfo"),
        [E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                       E.intent_from_json(op["intent"])) for op in ops],
        words=lambda *_a: None)
    assert again.new_body == res.new_body


@game
def test_neither_half_without_the_other():
    ask = _clone({"index": INDEX, "default": "Pet the bear"})
    for words, why in ((None, "proven only as the text"),
                       (lambda *_a: "no room", "no room")):
        res = _build([ask], words=words)
        assert why in res.refused[0][1] and not res.touched
    # another number is a mistake, not words
    res = _build([_clone({"index": INDEX, "default": "12345"})])
    assert "isn't str(" in res.refused[0][1]
    # a text that is refused is none: the next one isn't held against it
    res = _build([_clone({"category": 99, "index": INDEX, "default": "Hug"}),
                  _clone({"index": INDEX, "default": "Pet"}, KEY + 1)],
                 words=lambda _m, cat, *_a: "no room" if cat == 99 else None)
    ((bi, why),) = res.refused
    assert bi.seq == 0 and "no room" in why
    # a copy of the mod's own record that forgets the index: only it goes
    copy = _clone({"default": "Feed it"}, KEY + 1)
    copy["source_key"] = KEY
    res = _build([_clone({"index": INDEX, "default": "Pet"}), copy])
    ((bi, why),) = res.refused
    assert bi.seq == 1 and "two texts" in why
    # one string of one mod has one text
    res = _build([_clone({"index": INDEX, "default": "Pet the bear"}),
                  _clone({"index": INDEX, "default": "Feed it"}, KEY + 1)])
    assert len(res.refused) == 1 and "two texts" in res.refused[0][1]


@game
def test_no_string_is_index_0_and_no_text():
    ok = _build([_clone({"category": 0, "index": 0, "default": ""})])
    assert not ok.refused, ok.refused
    bad = _build([_clone({"category": 0, "index": 0, "default": "Hi"})])
    assert "index 0" in bad.refused[0][1]


@game
def test_words_for_a_record_only_the_dlc_has():
    base, dlc = lazies("interactioninfo")
    held = {r.key for r in base.table.records}
    key = next(r.key for r in dlc.table.records if r.key not in held)
    sets = [{"key": key, "op": "set", "field": f"interaction_name.{k}",
             "new": v} for k, v in (("index", INDEX), ("default", "Wave"))]
    res = _build(sets)
    assert not res.refused, res.refused
    ops = [op for v in res.ops.values() for op in v]
    assert E.texts_of(ops) == [(1, "mod 1", 6, INDEX, "Wave")]
    nb, nh, _t, _n, bad = E.replay_on(dlc, res.ops, "")
    assert not bad and _name(nb, nh, key) == (6, INDEX, str(INDEX).encode())
    res = _build(sets, words=lambda *_a: "no room")
    assert any("no room" in w for _b, w in res.refused)


def _set(key: int, **name) -> list[dict]:
    return [{"key": key, "op": "set", "field": f"interaction_name.{k}",
             "new": v} for k, v in name.items()]


@game
def test_the_dlc_copy_never_keeps_the_words():
    """A mod gives a record both tables have and one only the DLC has the
    same index with other words: the second is refused by name, and the
    first shows its text in the DLC's copy too."""
    base, dlc = lazies("interactioninfo")
    held = {r.key for r in base.table.records}
    only = next(r.key for r in dlc.table.records if r.key not in held)
    for mods in ([_set(SRC, index=INDEX, default="Pet")
                  + _set(only, index=INDEX, default="Wave")],
                 [_set(only, index=INDEX, default="Wave")
                  + _set(SRC, index=INDEX, default="Pet")]):
        res = _build(*mods)
        assert any("two texts" in w for _b, w in res.refused)
        ops = [op for v in res.ops.values() for op in v]
        assert E.texts_of(ops) == [(1, "mod 1", 6, INDEX, "Pet")]
        nb, nh, *_ = E.replay_on(dlc, res.ops, "")
        assert _name(nb, nh, SRC) == (6, INDEX, str(INDEX).encode())


@game
def test_words_belong_to_the_index_their_mod_gave():
    """Another mod's index takes the place of the first one's, and the
    first one's words with it."""
    res = _build(_set(SRC, index=INDEX, default="Pet"),
                 _set(SRC, index=INDEX + 1))
    assert not res.refused, res.refused
    ops = [op for v in res.ops.values() for op in v]
    assert E.texts_of(ops) == []
    want = (6, INDEX + 1, str(INDEX + 1).encode())
    assert _name(res.new_body, res.new_header, SRC) == want
    nb, nh, _t, _n, bad = E.replay_on(lazies("interactioninfo")[1], res.ops,
                                      "")
    assert not bad and _name(nb, nh, SRC) == want
    # words without an index of their own
    res = _build(_set(SRC, index=INDEX), _set(SRC, default="Pet"))
    ((bi, why),) = res.refused
    assert bi.mod_id == 2 and "is another mod's ('mod 1')" in why


@game
def test_a_copy_of_a_new_record_has_its_words():
    two = _clone({}, KEY + 1)
    two["source_key"] = KEY
    three = _clone({"index": INDEX + 1, "default": "Feed"}, KEY + 2)
    three["source_key"] = KEY
    res = _build([_clone({"index": INDEX, "default": "Pet"}), two, three])
    assert not res.refused, res.refused
    for key, idx in ((KEY, INDEX), (KEY + 1, INDEX), (KEY + 2, INDEX + 1)):
        assert _name(res.new_body, res.new_header, key) == \
            (6, idx, str(idx).encode())
    ops = [op for v in res.ops.values() for op in v]
    assert sorted(t[3:] for t in E.texts_of(ops)) == [
        (INDEX, "Pet"), (INDEX + 1, "Feed")]


@game
def test_the_example_of_the_docs_can_be_imported(tmp_path):
    from .test_format3_import_whole_mod_game import _import
    if not (GAME / "0020" / "0.paz").is_file():
        pytest.skip("the game copy has no English text archive")
    docs = (Path(__file__).parents[1] / "docs" / "FORMAT3_OPS.md").read_text(
        encoding="utf-8")
    example = json.loads(docs.split("### Texts")[1].split("```json")[1]
                         .split("```")[0])
    mod = {"modinfo": {"title": "Bear"}, "format": 3, "targets": [
        {"file": "interactioninfo.pabgb", "intents": [example]}]}
    res, n = _import(tmp_path, mod)
    assert res.error is None and n == 1
    assert "1 intent(s)" in res.info and "can't" not in res.info
    # its words refused, it says why
    example["patches"][0]["new"] = 0xDEAD
    example["patches"][1]["new"] = "12345"
    (tmp_path / "2").mkdir()
    res, n = _import(tmp_path / "2", mod)
    assert n == 0 and "'12345' isn't str(" in res.error, res.error


@game
def test_each_record_logs_its_own_words():
    """One intent on many records, each with an index of its own."""
    keys = [r.key for r in lazies("interactioninfo")[0].table.records[:9]]
    sets = [s for i, k in enumerate(keys) for s in _set(k, index=INDEX + i)]
    res = _build([*sets, {"op": "set", "field": "interaction_name.default",
                          "match": {"key": {"$in": keys}}, "new": "Same"}])
    assert not res.refused, res.refused
    logged = [t for v in res.ops.values() for op in v
              for t in op.get(E.TEXTS_KEY) or ()]
    assert sorted(t[1] for t in logged) == [INDEX + i for i in range(9)]


@game
def test_the_dlc_copy_has_its_string_when_the_base_shows_another():
    """The second mod's match finds the record by its list, which is
    longer in the DLC's copy: only the base table takes its words, and the
    first mod's stand in the DLC's."""
    base_only = {"key": SRC, "_childInteractionInfoList": [1000341, 1000182]}
    theirs = [{"match": base_only, "op": "set", "field": "interaction_name",
               "new": {"index": INDEX + 7, "default": "Feed"}}]
    mine = _set(SRC, index=INDEX, default="Pet")
    res = _build(mine, theirs)
    assert not res.refused, res.refused
    ops = [op for v in res.ops.values() for op in v]
    assert sorted(t[3:] for t in E.texts_of(ops)) == [
        (INDEX, "Pet"), (INDEX + 7, "Feed")]
    nb, nh, *_ = E.replay_on(lazies("interactioninfo")[1], res.ops, "")
    assert _name(nb, nh, SRC) == (6, INDEX, str(INDEX).encode())
    # its string refused, the change goes, by name
    res = _build(mine, theirs, words=lambda _m, _c, idx, _t: "no room"
                 if idx == INDEX else None)
    assert any(bi.mod_id == 1 and "no room" in w for bi, w in res.refused)
