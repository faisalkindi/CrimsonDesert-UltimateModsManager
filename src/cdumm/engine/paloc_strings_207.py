"""Format 3 string adds and edits on game 2.07's string tables.

A Format 3 mod written for the old single string table per language
targets ``localizationstring_<lang>.paloc`` with intents such as::

    {"op": "new_record", "entry": "3700000000000000000", "key": 7,
     "field": "value", "new": "Sphezajon Cloth Armor"}

``entry`` is the string's key (a decimal string, as the table stores it),
``key`` is the record's category tag, ``new`` the text. Game 2.07 has no
``localizationstring_<lang>.paloc``: each language group (0019-0033) holds
45 tables, ``gamedata/stringtable/binary__/<lang>/<name>.paloc``
(:mod:`cdumm.engine.paloc_handler` reads and writes them). This module
routes each intent to the table of its language that holds it.

WHERE A STRING GOES (measured on game 2.07.03, every language)
--------------------------------------------------------------
- Every record of a table carries the same tag, and no two tables share
  one: 45 tables, 45 tags, in all 15 groups (3,341,249 records, 675
  tables; the table set and tags are the same in every group).
- A data table names a string by a LocalizableString ``{category, index}``.
  Joined against the English tables over every 2.07.03 data table the
  codec opens (first 4,000 records each): 82,180 indices that exist in a
  string table, every one of them in the table whose tag equals its
  category, 0 elsewhere (iteminfo: 7,001 ``_itemName`` and 6,993
  ``_itemDesc``, category 7, all in ``item.paloc``, tag 7).
- No key is in two tables (222,629 English keys).

So an existing key is edited where it is, and a new key goes to the table
whose tag is the intent's ``key``. A new key whose category matches no
table, or that names a string another table already holds, is refused.

ORDER
-----
The 40 tables with decimal keys (600 across the 15 groups) hold them in
strictly ascending unsigned order, all below 2**64; the 5 with text keys
are in no sorted order. A new decimal key is inserted in order, a text key
is appended.

LANGUAGES
---------
Each game language takes the mod's intents for that language. A string
the mod gives no text for in a language takes its English text there
(else the text of its lowest-numbered group), so the strings it adds
exist whatever language the player picks; a note says so. The string groups of game 2.07.03 are
the same on Windows and macOS (0.papgt lists the same PAMT checksum for
each of 0019-0033 on both).
"""
from __future__ import annotations

import bisect
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from cdumm.engine.apply_progress import stage, tick
from cdumm.engine.language import (
    GROUP_TO_PALOC_SUFFIX,
    LANGUAGE_NAMES,
    STRINGTABLE_PREFIX,
)

logger = logging.getLogger(__name__)

#: The ops a string-table target takes.
STRING_OPS = frozenset({"new_record", "set"})

_LANG_TO_GROUP = {v: k for k, v in GROUP_TO_PALOC_SUFFIX.items()}
_OLD_NAME = re.compile(r"localizationstring_([a-z]+(?:-[a-z]+)?)\.paloc")
_U64 = 1 << 64


def is_string_target(target: str) -> bool:
    return str(target).replace("\\", "/").lower().endswith(".paloc")


def string_target(target: str) -> tuple[str | None, str | None]:
    """``(lang, table)`` a ``.paloc`` target names.

    ``localizationstring_<lang>.paloc`` names a language and no table
    (the string goes where its key or category belongs);
    ``.../stringtable/binary__/<lang>/<name>.paloc`` names both. ``lang``
    is ``None`` when the target names no language CDUMM knows.
    """
    norm = str(target).replace("\\", "/").lower().strip("/")
    base = norm.rsplit("/", 1)[-1]
    m = _OLD_NAME.fullmatch(base)
    if m:
        lang = m.group(1)
        return (lang if lang in _LANG_TO_GROUP else None), None
    at = norm.find(STRINGTABLE_PREFIX)
    if at >= 0:
        parts = norm[at + len(STRINGTABLE_PREFIX):].split("/")
        if len(parts) == 2 and parts[0] in _LANG_TO_GROUP:
            return parts[0], parts[1]
    return None, None


def _langs() -> str:
    return ", ".join(sorted(_LANG_TO_GROUP))


def half_character(text: str) -> str | None:
    """Why ``text`` can't be stored: JSON may hold one half of a character
    (``\\ud800``), which no string table can. None when it can be."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as e:
        return (f"it holds half of a character "
                f"(U+{ord(text[e.start]):04X}), which can't be stored")
    return None


def intent_refusal(target: str, intent: Any) -> str | None:
    """Why an intent on a string-table target can't be applied, judged
    without the game's tables (shape only), or ``None``."""
    lang, _table = string_target(target)
    if lang is None:
        return (f"'{target}' names no language of the game's string tables "
                f"(CDUMM reads localizationstring_<lang>.paloc or "
                f"gamedata/stringtable/binary__/<lang>/<name>.paloc, with "
                f"<lang> one of {_langs()})")
    op = getattr(intent, "op", None)
    if op not in STRING_OPS:
        return (f"op {op!r} isn't one CDUMM applies to a string table "
                f"(it applies 'new_record' and 'set' of a string's text)")
    key = getattr(intent, "entry", "")
    if not isinstance(key, str) or not key.strip():
        return ("a string needs its key as 'entry' (the decimal or text "
                "key the string table stores)")
    if key.isdigit() and int(key) >= _U64:
        return f"key {key} is past the u64 range string keys use"
    if half_character(key):
        return f"string key {key!r} can't be used: {half_character(key)}"
    if getattr(intent, "field", "value") not in ("value", "", None):
        return (f"a string has one field, 'value', not "
                f"{getattr(intent, 'field', '')!r}")
    if not isinstance(getattr(intent, "new", None), str):
        return (f"the new text of string {key} is a "
                f"{type(getattr(intent, 'new', None)).__name__}, not text")
    if half_character(intent.new):
        return (f"the new text of string {key} can't be used: "
                f"{half_character(intent.new)}")
    if op == "new_record":
        tag = getattr(intent, "key", None)
        if isinstance(tag, bool) or not isinstance(tag, int) or tag <= 0:
            return (f"new string {key} needs its category as 'key' (the "
                    f"tag every record of its table carries, e.g. 7 for "
                    f"item names and descriptions); it has {tag!r}")
    return None


def classify(target: str, intents: Iterable[Any]
             ) -> tuple[list[Any], list[tuple[Any, str]]]:
    """``(supported, [(intent, why), ...])`` by shape (see
    :func:`intent_refusal`). Which table a string lands in is decided
    when it is built against the game's tables."""
    ok: list[Any] = []
    bad: list[tuple[Any, str]] = []
    for it in intents:
        why = intent_refusal(target, it)
        if why is None:
            ok.append(it)
        else:
            bad.append((it, why))
    return ok, bad


# ── the game's tables ──────────────────────────────────────────────────

@dataclass
class _Table:
    entry: Any                 # PazEntry
    name: str                  # item.paloc
    pf: Any                    # PalocFile
    encrypted: bool
    tags: frozenset[int]
    numeric: bool              # every key decimal and ascending
    changed: bool = False
    keys: list[int] = field(default_factory=list)   # when numeric
    mods: set[int] = field(default_factory=set)     # mods that changed it


def load_group(root: Path, group: str) -> list[_Table]:
    """Every string table of one language group, decrypted and parsed.
    Raises ``PalocError``/``OSError`` when one can't be read."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import decompress_entry
    from cdumm.engine.paloc_handler import (
        PalocError,
        decode_paloc_entry,
        parse_paloc_file,
    )
    pamt = Path(root) / group / "0.pamt"
    out: list[_Table] = []
    for entry in parse_pamt(str(pamt), paz_dir=str(pamt.parent)):
        if not entry.path.lower().endswith(".paloc"):
            continue
        tick()
        with open(entry.paz_file, "rb") as f:
            f.seek(entry.offset)
            raw = f.read(entry.comp_size)
        if entry.comp_size != entry.orig_size or entry.compression_type:
            raw = decompress_entry(raw, entry)
        plain, enc = decode_paloc_entry(raw, entry.path)
        pf = parse_paloc_file(plain)
        out.append(_table(entry, pf, enc))
    if not out:
        raise PalocError(f"{group}/0.pamt holds no .paloc string table")
    return out


def _table(entry, pf, enc: bool) -> _Table:
    keys = [r.key for r in pf.entries]
    numeric = all(k.isdigit() for k in keys)
    ints: list[int] = []
    if numeric:
        ints = [int(k) for k in keys]
        numeric = all(a < b for a, b in pairwise(ints))
    return _Table(entry, entry.path.replace("\\", "/").rsplit("/", 1)[-1],
                  pf, enc, frozenset(r.tag for r in pf.entries), numeric,
                  keys=ints if numeric else [])


def unread_reason(lang: str, e: Exception) -> str:
    """Why the game's text in ``lang`` can't be changed, for the player."""
    from cdumm.engine.game_source import CHANGED, LOCKED, MISSING, GameFileError
    name = LANGUAGE_NAMES.get(lang, lang)
    kind, rel = ((e.kind, e.rel) if isinstance(e, GameFileError)
                 else ("", f"{_LANG_TO_GROUP.get(lang, lang)}/0.paz"))
    if kind == CHANGED:
        return (f"the {name} text was left as it is, because {rel} isn't the "
                f"game's original file. Verify the game files in Steam, then "
                f"run Fix Everything and try again")
    if kind == LOCKED:
        return (f"the game's {name} text can't be read, because {rel} can't "
                f"be opened. Close the game and other mod tools, then try "
                f"again")
    if kind == MISSING:
        return (f"the game's {name} text can't be read, because {rel} is "
                f"missing. Verify the game files in Steam, then try again")
    return (f"the game's {name} text can't be read, because {rel} is "
            f"damaged. Verify the game files in Steam, then try again")


def has_string_tables(root: Path) -> bool:
    """True when the game keeps its text in per-language string tables
    (game 2.06+): group 0020 lists ``.paloc`` entries and no
    ``localizationstring_eng.paloc``."""
    from cdumm.archive.paz_parse import parse_pamt
    pamt = Path(root) / "0020" / "0.pamt"
    if not pamt.is_file():
        return False
    try:
        names = [e.path.lower() for e in parse_pamt(str(pamt),
                                                   paz_dir=str(pamt.parent))]
    except Exception:  # noqa: BLE001 - unreadable: not known
        return False
    return (any(n.endswith(".paloc") for n in names)
            and not any("localizationstring" in n for n in names))


# ── building ───────────────────────────────────────────────────────────

@dataclass
class StringEdit:
    """One mod's intent on one language's text."""
    mod_id: int
    mod_name: str
    priority: int
    seq: int                   # the intent's index within the mod
    lang: str
    table: str | None          # a table the target names, else None
    intent: Any
    words: bool = False        # from a record (``word_edits``)

    @property
    def who(self) -> tuple[int, bool]:
        """The edits whose languages stand in for each other's."""
        return self.mod_id, self.words


@dataclass
class StringBuild:
    #: ``(container bytes, overlay metadata)`` per changed table
    entries: list[tuple[bytes, dict]] = field(default_factory=list)
    #: intents written (in at least one language), per mod id
    written: dict[int, int] = field(default_factory=dict)
    #: ``(mod_id, lang, seq)`` of every intent written
    done: set[tuple[int, str, int]] = field(default_factory=set)
    #: ``(edit, why)`` per intent refused in a language
    refused: list[tuple[StringEdit, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: strings added / replaced, all languages together
    added: int = 0
    replaced: int = 0


def _fallback_lang(langs: Iterable[str]) -> str | None:
    langs = set(langs)
    if not langs:
        return None
    if "eng" in langs:
        return "eng"
    return min(langs, key=lambda lg: _LANG_TO_GROUP.get(lg, "9999"))


def build_string_tables(
    root: Path, edits: list[StringEdit], *,
    groups: Iterable[str] | None = None,
    base_for: Callable[[str, str], bytes | None] | None = None,
    load: Callable[[Path, str], list[_Table]] | None = None,
    base_mods: Callable[[str, str], list[str]] | None = None,
) -> StringBuild:
    """Apply every mod's string edits to the game's tables.

    ``edits`` in apply order: a later edit of the same string wins (the
    caller orders mods lowest precedence first). ``groups`` limits the
    languages built (default: every group the game has). ``base_for(group,
    entry_path)`` may return a table another mod replaces whole (decrypted
    container) to build on instead of vanilla, ``base_mods`` the names of
    the mods it is from. Never raises for a mod's
    data; a group that can't be read refuses its edits with the reason.
    ``load(root, group)`` reads a group's tables (default
    :func:`load_group`).
    """
    from cdumm.engine.game_source import GameFileError
    from cdumm.engine.paloc_handler import (
        PalocEntry,
        PalocError,
        parse_paloc_file,
        serialize_paloc_file,
    )
    out = StringBuild()
    if not edits:
        return out
    load = load or load_group
    by_mod_lang: dict[tuple[int, bool], dict[str, list[StringEdit]]] = {}
    names: dict[int, str] = {}
    prios: dict[int, int] = {}
    for ed in edits:
        by_mod_lang.setdefault(ed.who, {}).setdefault(
            ed.lang, []).append(ed)
        names[ed.mod_id] = ed.mod_name
        prios[ed.mod_id] = ed.priority
    mod_order = list(dict.fromkeys(ed.mod_id for ed in edits))
    who_order = list(dict.fromkeys(ed.who for ed in edits))
    written_seq: dict[int, set[tuple[str, int]]] = {}
    want = sorted(groups) if groups is not None else sorted(
        g for g in GROUP_TO_PALOC_SUFFIX
        if (Path(root) / g / "0.pamt").is_file())
    #: mod -> fallback language -> {language: the strings it gave there}
    fell_back: dict[tuple[int, bool], dict[str, dict[str, set[str]]]] = {}
    #: (table, string, mod, mod) -> (language, the notes that they give it
    #: different words there; another language's text is a translation)
    clashes: dict[tuple, tuple[str, list[str]]] = {}
    #: the strings a mod ships and those its records' words make: words are
    #: the mod's English text, unless it ships that or the language's own
    shipped = {(ed.mod_id, ed.intent.entry) for ed in edits if not ed.words}
    worded = {(ed.mod_id, ed.intent.entry) for ed in edits if ed.words}
    #: (mod, string) of a record's words -> the languages that show them
    shows: dict[tuple[int, str], set[str]] = {}

    for group in want:
        lang = GROUP_TO_PALOC_SUFFIX[group]
        name = LANGUAGE_NAMES[lang]
        todo: list[StringEdit] = []
        for who in who_order:
            per = by_mod_lang[who]
            own = per.get(lang, [])
            todo += own
            src = _fallback_lang(per)
            if src is None or src == lang:
                continue
            have = {ed.intent.entry for ed in own}
            extra = [ed for ed in per[src] if ed.intent.entry not in have
                     and (ed.words or src == "eng"
                          or (ed.mod_id, ed.intent.entry) not in worded)]
            todo += extra
            if extra and not who[1]:
                fell_back.setdefault(who, {}).setdefault(src, {})[lang] = \
                    {ed.intent.entry for ed in extra}
        if not todo:
            continue
        stage(f"Building the {name} texts")
        try:
            tables = load(root, group)
        except (PalocError, OSError, ValueError) as e:
            if not isinstance(e, GameFileError):
                logger.warning("strings: %s not read", group, exc_info=True)
            for ed in todo:
                out.refused.append((ed, unread_reason(lang, e)))
            continue
        # A record's words for a string the game has are its own English
        # text (``WordCheck``): the record's index is enough, and the text
        # would only take the place of this language's.
        asked = {ed.intent.entry for ed in todo if ed.words}
        games = {r.key for t in tables for r in t.pf.entries
                 if r.key in asked} if asked else set()
        for ed in todo:
            if ed.words and ed.intent.entry in games:
                written_seq.setdefault(ed.mod_id, set()).add(
                    (ed.lang, ed.seq))
        todo = [ed for ed in todo
                if not (ed.words and ed.intent.entry in games)]
        #: new strings of a table another mod replaces -> (its mods, text)
        theirs: dict[tuple[int, str], tuple[list[str], str]] = {}
        if base_for is not None:
            for t in tables:
                got = base_for(group, t.entry.path)
                if got is None:
                    continue
                try:
                    pf = parse_paloc_file(got)
                except PalocError as e:
                    logger.warning("strings: %s/%s from another mod isn't a "
                                   "string table (%s); building on vanilla",
                                   group, t.entry.path, e)
                    continue
                nt = _table(t.entry, pf, t.encrypted)
                if asked:
                    own = {r.key for r in t.pf.entries}
                    by = base_mods(group, t.entry.path) if base_mods else []
                    theirs.update(((id(t), r.key), (by, r.value))
                                  for r in pf.entries
                                  if r.key in asked and r.key not in own)
                t.pf, t.numeric, t.keys = nt.pf, nt.numeric, nt.keys
                t.tags = nt.tags
        by_tag: dict[int, list[_Table]] = {}
        for t in tables:
            if len(t.tags) == 1:
                by_tag.setdefault(next(iter(t.tags)), []).append(t)
        owner: dict[str, list[_Table]] = {}
        for t in tables:
            for r in t.pf.entries:
                owner.setdefault(r.key, []).append(t)
        rec_of: dict[tuple[int, str], Any] = {}
        #: (table, string) -> the edits that gave it a text, the last
        #: one's stays
        gave: dict[tuple[int, str], list[StringEdit]] = {}
        #: the strings the mods add here
        fresh: set[tuple[int, str]] = set()

        def wrote(ed: StringEdit, t: _Table, gave=gave) -> None:
            gave.setdefault((id(t), ed.intent.entry), []).append(ed)
            written_seq.setdefault(ed.mod_id, set()).add((ed.lang, ed.seq))

        for ed in todo:
            tick()
            it = ed.intent
            key = it.entry
            text = it.new
            if ed.words and any(
                    not e.words and e.mod_id == ed.mod_id
                    for t in by_tag.get(it.key, ())
                    for e in gave.get((id(t), key), ())):
                # the mod's own string is there already
                written_seq.setdefault(ed.mod_id, set()).add(
                    (ed.lang, ed.seq))
                continue
            where = list({id(t): t for t in owner.get(key, [])}.values())
            if ed.table is not None:
                where = [t for t in where if t.name == ed.table]
            if len(where) > 1:
                out.refused.append((ed, (
                    f"key {key} is in {len(where)} {name} tables "
                    f"({', '.join(t.name for t in where)}), so CDUMM can't "
                    f"tell which string the mod means")))
                continue
            if where:
                t = where[0]
                if it.op == "new_record" and it.key not in t.tags \
                        and (id(t), key) in fresh:
                    other = gave[(id(t), key)][-1]
                    out.refused.append((ed, (
                        f"the mod gives the new string {key} two categories "
                        f"({_tag_text(t.tags)} and {it.key}). The author "
                        f"must give one of them another index"
                        if other.mod_id == ed.mod_id else
                        f"'{other.mod_name}' uses the new string {key} too, "
                        f"for a text of another category "
                        f"({_tag_text(t.tags)}, not {it.key}). One of the "
                        f"authors must choose another index")))
                    continue
                if it.op == "new_record" and it.key not in t.tags:
                    out.refused.append((ed, (
                        f"key {key} is already a string of the {name} "
                        f"{t.name} (category {_tag_text(t.tags)}), not category "
                        f"{it.key}")))
                    continue
                r = rec_of.get((id(t), key))
                if r is None:
                    r = next(x for x in t.pf.entries if x.key == key)
                    rec_of[(id(t), key)] = r
                if r.value != text:
                    r.value = text
                    t.changed = True
                t.mods.add(ed.mod_id)
                out.replaced += 1
                wrote(ed, t)
                continue
            if it.op == "set":
                out.refused.append((ed, (
                    f"no {name} string has key {key}, so there is nothing "
                    f"to set (a new string needs op 'new_record' with its "
                    f"category as 'key')")))
                continue
            cands = by_tag.get(it.key, [])
            if ed.table is not None:
                cands = [t for t in cands if t.name == ed.table]
            if len(cands) != 1:
                have = ", ".join(f"{tag} {ts[0].name}" for tag, ts in sorted(
                    by_tag.items())[:4] if len(ts) == 1)
                out.refused.append((ed, (
                    f"no {name} string table holds category {it.key}"
                    + (f" by the name {ed.table}" if ed.table else "")
                    + (f" (it is {len(cands)} tables)" if cands else "")
                    + f", so CDUMM can't tell where new string {key} goes "
                    f"(every table's records carry one category, e.g. "
                    f"{have})")))
                continue
            t = cands[0]
            if t.numeric and not key.isdigit():
                out.refused.append((ed, (
                    f"{t.name} keys its strings by number and {key!r} isn't "
                    f"one")))
                continue
            rec = PalocEntry(it.key, 0, key, text)
            if t.numeric:
                k = int(key)
                at = bisect.bisect_left(t.keys, k)
                t.keys.insert(at, k)
                t.pf.entries.insert(at, rec)
            else:
                t.pf.entries.append(rec)
            owner[key] = [t]
            fresh.add((id(t), key))
            rec_of[(id(t), key)] = rec
            t.changed = True
            t.mods.add(ed.mod_id)
            out.added += 1
            wrote(ed, t)

        lost: dict[tuple, list[str]] = {}
        new = fresh | theirs.keys()
        for at, eds in gave.items():
            key, end = at[1], eds[-1]
            for ed in eds[:-1]:
                if at in new \
                        and ed.intent.new != end.intent.new \
                        and (ed.mod_id != end.mod_id
                             or ed.words and end.words) \
                        and not (end.lang == lang != ed.lang):
                    lost.setdefault((key, ed.mod_id, end.mod_id), []).append(
                        _clash(key, ed, end))
            by, text = theirs.get(at, ([], end.intent.new))
            if text != end.intent.new and end.words:
                lost.setdefault((key, tuple(by), end.mod_id), []).append(
                    f"'{', '.join(by) or 'another mod'}' and "
                    f"'{end.mod_name}' both use the new string {key}, with "
                    f"different words. Both show the text of "
                    f"'{end.mod_name}', {end.intent.new!r} and not {text!r}. "
                    f"One of the authors must choose another index")
            for ed in eds:
                if ed.words and ed.intent.new == end.intent.new:
                    shows.setdefault((ed.mod_id, key), set()).add(lang)
        for who, notes in lost.items():
            # said once, with the English texts where there are some
            if who not in clashes or lang == "eng":
                clashes[who] = lang, notes

        for t in tables:
            tick()
            if not t.changed:
                continue
            mods_here = [mid for mid in mod_order if mid in t.mods]
            data = serialize_paloc_file(t.pf)
            check = parse_paloc_file(data)
            if [(r.tag, r.key, r.value) for r in check.entries] != [
                    (r.tag, r.key, r.value) for r in t.pf.entries]:
                raise PalocError(
                    f"{group}/{t.entry.path} doesn't read back as built")
            e = t.entry
            meta = {
                "pamt_dir": group,
                "entry_path": e.path,
                "paz_index": e.paz_index,
                "compression_type": e.compression_type,
                "flags": e.flags,
                "vanilla_offset": e.offset,
                "vanilla_comp_size": e.comp_size,
                "vanilla_orig_size": e.orig_size,
                "encrypted": t.encrypted,
                "mod_name": ", ".join(names[m] for m in mods_here),
                "mods": [names[m] for m in mods_here],
                "priority": min(prios[m] for m in mods_here),
                "format3_strings": True,
            }
            out.entries.append((data, meta))

    for mid, seqs in written_seq.items():
        out.written[mid] = len(seqs)
        out.done |= {(mid, lang, seq) for lang, seq in seqs}
    for _lang, notes in clashes.values():
        out.notes += dict.fromkeys(notes)
    every = {GROUP_TO_PALOC_SUFFIX[g] for g in want}
    new_words: dict[int, int] = {}
    for (mid, key), langs in shows.items():
        if (mid, key) in shipped:
            for lang in langs - {"eng"}:
                fell_back.setdefault((mid, False), {}).setdefault(
                    "eng", {}).setdefault(lang, set()).add(key)
        elif langs == every:
            new_words[mid] = new_words.get(mid, 0) + 1
    for mid, n in new_words.items():
        out.notes.append(
            f"{names[mid]} gives the text of {n} new string(s) in "
            f"one language only; it is used in every language of the game")
    for (mid, _words), by_src in fell_back.items():
        for src, langs in by_src.items():
            shown = ", ".join(f"{LANGUAGE_NAMES.get(lg, lg)} ({len(keys)})"
                              for lg, keys in sorted(langs.items()))
            out.notes.append(
                f"{names[mid]} gives no text of their own for some of its "
                f"strings in {shown}; its "
                f"{LANGUAGE_NAMES.get(src, src)} text is used there")
    return out


def _clash(key: str, ed: StringEdit, end: StringEdit) -> str:
    """That the text ``ed`` gives the new string ``key`` isn't shown, but
    ``end``'s."""
    if ed.mod_id == end.mod_id:
        return (f"'{ed.mod_name}' gives the new string {key} two texts, so "
                f"everything that uses it shows {end.intent.new!r} and not "
                f"{ed.intent.new!r}. The author must give one of them "
                f"another index")
    return (f"'{ed.mod_name}' and '{end.mod_name}' both use the new string "
            f"{key}, with different words. '{end.mod_name}' has the higher "
            f"priority, so what '{ed.mod_name}' adds shows "
            f"{end.intent.new!r} and not {ed.intent.new!r}. One of the "
            f"authors must choose another index")


def _tag_text(tags: frozenset[int]) -> str:
    return "/".join(str(t) for t in sorted(tags))


def edits_from_targets(mod_id: int, mod_name: str, priority: int,
                       pairs: Iterable[tuple[str, list]]
                       ) -> tuple[list[StringEdit], list[tuple[Any, str]]]:
    """A mod's string edits from its ``(target, intents)`` pairs, and the
    intents refused by shape. Intents on other targets are ignored.
    ``seq`` is the intent's position in its target, so ``(lang, seq)``
    names one intent of the mod."""
    edits: list[StringEdit] = []
    bad: list[tuple[Any, str]] = []
    for target, intents in pairs:
        if not is_string_target(target):
            continue
        lang, table = string_target(target)
        for seq, it in enumerate(intents):
            why = intent_refusal(target, it)
            if why is not None:
                bad.append((it, why))
                continue
            edits.append(StringEdit(mod_id, mod_name, priority, seq, lang,
                                    table, it))
    return edits, bad


# ── words given in a record ────────────────────────────────────────────

def _shipped(pairs: Iterable[tuple[str, list]]
             ) -> dict[str, dict[str, tuple[int | None, str | None]]]:
    """The strings a mod's ``(target, intents)`` pairs add or change:
    ``{key: {language: (category, table)}}``, the category None for a
    change of a string the game has, the table None when none is named."""
    out: dict[str, dict[str, tuple[int | None, str | None]]] = {}
    for target, its in pairs:
        if not is_string_target(target):
            continue
        lang, table = string_target(target)
        for it in its:
            if intent_refusal(target, it) is None:
                out.setdefault(it.entry, {})[lang] = (
                    it.key if it.op == "new_record" else None, table)
    return out


class WordCheck:
    """Whether the words a Format 3 mod gives as the text of a record can
    go to the string tables (``format3_207._Run.settle_texts``), judged on
    the game's English tables. Called with (mod id, category, index,
    text); the answer is why not, or None.

    The words make a new string. One the game has under that index is
    refused: records share strings, a copy keeps its source's index, and
    changing the game's text there would change it for them all. The
    game's own English words are fine there and change no string. Where the
    mod ships the English string itself (a ``.paloc`` target), that text is
    the one used, and the record's words aren't needed. ``own``: the
    ``(target, intents)`` pairs of the one mod asked about, when it isn't
    installed yet. ``in_place``: the Apply can't make a file longer, so no
    words are taken (they would stop every mod)."""

    def __init__(self, db, game_dir: Path,
                 load: Callable[[Path, str], list[_Table]] | None = None,
                 own: Iterable[tuple[str, list]] | None = None,
                 in_place: bool = False):
        self._db, self._dir = db, Path(game_dir)
        self._load = load or load_group
        self._in_place = in_place
        self._own: dict[int, dict[str, dict]] = {}
        self._one = None if own is None else _shipped(own)
        self._tables: list[_Table] | str | None = None
        #: key -> (the table's name, its record)
        self._held: dict[str, tuple[str, Any]] = {}

    def shipped(self, mod_id: int) -> dict[str, dict]:
        if self._one is not None:
            return self._one
        if mod_id not in self._own:
            from cdumm.engine.format3_handler import parse_format3_mod_targets
            keys: dict[str, dict] = {}
            try:
                row = self._db.connection.execute(
                    "SELECT json_source FROM mods WHERE id = ?",
                    (mod_id,)).fetchone()
                path = Path(row[0])
                if ".paloc" in path.read_text(
                        encoding="utf-8", errors="replace").lower():
                    keys = _shipped(parse_format3_mod_targets(path))
            except Exception:  # then it ships none we would write
                logger.debug("strings of mod %s not read", mod_id,
                             exc_info=True)
            self._own[mod_id] = keys
        return self._own[mod_id]

    def tables(self) -> list[_Table] | str:
        if self._tables is None:
            group = _LANG_TO_GROUP["eng"]
            try:
                from cdumm.engine.game_source import GameSource
                self._tables = GameSource(self._dir, db=self._db).read(
                    group, lambda root: self._load(root, group))
                self._held = {r.key: (t.name, r) for t in self._tables
                              for r in t.pf.entries}
            except Exception as exc:  # said to the player
                logger.debug("string tables not read", exc_info=True)
                self._tables = (f"the game's string tables ({group}) can't "
                                f"be read: {exc}")
        return self._tables

    def __call__(self, mod_id: int, cat: int, idx: int, text: str
                 ) -> str | None:
        ships = self.shipped(mod_id).get(str(idx), {})
        other = next((c for c, _t in ships.values() if c not in (None, cat)),
                     None)
        if other is not None:
            return (f"the mod gives the new string {idx} the category "
                    f"{other} in its string table and {cat} in the record")
        tables = self.tables()
        known = not isinstance(tables, str)
        where, r = self._held.get(str(idx), ("", None))
        if "eng" in ships and (r is None or r.tag == cat):
            # the mod's own English text is used, where it can be written
            tag, table = ships["eng"]
            if r is not None:
                if table in (None, where):
                    return None
            elif tag == cat and (not known or any(
                    cat in t.tags and table in (None, t.name)
                    for t in tables)):
                return None
        half = half_character(text)
        if half:
            return f"the words {text!r} can't be used: {half}"
        if not known:
            return (f"the words {text!r} belong in the game's string tables, "
                    f"and {tables}")
        if r is not None and (r.tag != cat or r.value != text):
            return (f"the string {idx} is one of the game's ({r.value!r}, "
                    f"in {where}), and other records may use it; the words "
                    f"{text!r} need an index of their own")
        if sum(cat in t.tags and len(t.tags) == 1 for t in tables) != 1:
            return (f"no string table of the game holds category {cat}, so "
                    f"there is no place for the words {text!r}")
        if r is None and self._in_place:
            return (f"the words {text!r} make the game's string table larger, "
                    f"which an in-place install can't do")
        return None


def word_edits(texts: Iterable[tuple[int, str, int, int, str]],
               order: list[int], prios: dict[int, int]) -> list[StringEdit]:
    """New English strings for the words mods give in records (``texts``:
    ``format3_207.texts_of``). ``order``: the mods, lowest precedence
    first."""
    from cdumm.engine.format3_handler import Format3Intent
    out = []
    for seq, (mid, name, cat, idx, text) in enumerate(sorted(
            texts, key=lambda t: order.index(t[0]) if t[0] in order else -1)):
        out.append(StringEdit(
            mid, name, prios.get(mid, 0), -1 - seq, "eng", None,
            Format3Intent(entry=str(idx), key=cat, field="value",
                          op="new_record", new=text), words=True))
    return out


# ── Apply ──────────────────────────────────────────────────────────────

def _plain_container(content: bytes, entry_path: str) -> bytes | None:
    from cdumm.engine.paloc_handler import (
        PalocError,
        decode_paloc_entry,
        is_paloc_container,
    )
    if is_paloc_container(content):
        return content
    try:
        return decode_paloc_entry(content, entry_path)[0]
    except PalocError:
        return None


def apply_format3_strings(
    db, game_dir: Path, entries: list[tuple[bytes, dict]],
    texts: Iterable[tuple[int, str, int, int, str]] = (),
) -> tuple[list[tuple[bytes, dict]], list[str]]:
    """Write every enabled Format 3 mod's string intents into the game's
    string tables, as overlay entries, with the words mods give in the
    records they change (``texts``: ``format3_207.texts_of``).

    Returns ``(entries, messages)``: ``entries`` with one entry per table
    a string changed (a table another mod replaces whole in the same
    language is built on and its entry taken over), and what to tell the
    player (refusals, with reasons; strings written). Never raises.
    """
    from cdumm.engine.format3_handler import (
        paloc_reason,
        parse_format3_mod_targets,
    )
    from cdumm.engine.game_source import GameSource
    msgs: list[str] = []
    try:
        rows = db.connection.execute(
            "SELECT id, name, json_source, priority FROM mods "
            "WHERE enabled = 1 AND json_source IS NOT NULL "
            "AND json_source != '' ORDER BY priority DESC, id ASC"
        ).fetchall()
    except Exception:
        logger.debug("strings: mods not read", exc_info=True)
        return entries, msgs
    edits: list[StringEdit] = []
    pairs_of: dict[int, list] = {}
    names: dict[int, str] = {}
    totals: dict[int, int] = {}
    for mid, name, js, prio in rows:
        try:
            # most mods have no string target: skip them unparsed
            if ".paloc" not in Path(js).read_text(
                    encoding="utf-8", errors="replace").lower():
                continue
            pairs = parse_format3_mod_targets(Path(js))
        except (ValueError, OSError):
            continue
        mine, bad = edits_from_targets(mid, name, prio, pairs)
        n = sum(len(i) for t, i in pairs if is_string_target(t))
        if not n:
            continue
        pairs_of[mid] = pairs
        names[mid] = name
        totals[mid] = n
        edits += mine
        if bad:
            msgs.append(_refusal_msg(name, n, [w for _i, w in bad]))
    words = word_edits(texts, [r[0] for r in rows],
                       {r[0]: r[3] for r in rows})
    own = {(ed.mod_id, ed.lang, ed.intent.entry): ed.intent for ed in edits}
    for ed in words:
        names.setdefault(ed.mod_id, ed.mod_name)
        totals.setdefault(ed.mod_id, 0)
        if (ed.mod_id, "eng", ed.intent.entry) not in own:
            totals[ed.mod_id] += 1
    # each mod's words with its strings, in the mods' order
    at = {r[0]: i for i, r in enumerate(rows)}
    edits = sorted(edits + words, key=lambda ed: at.get(ed.mod_id, -1))
    if not totals:
        return entries, msgs
    # not one root for all: the backup may hold a language's index without
    # its archive, or only some of the languages
    source = GameSource(game_dir, db=db)
    if not (has_string_tables(source.vanilla_dir)
            or has_string_tables(source.game_dir)):
        from cdumm.engine.format3_apply import _paloc_names
        for mid, pairs in pairs_of.items():
            for t, (strings, named) in _paloc_names(pairs).items():
                msgs.append(f"Format 3 mod '{names[mid]}': "
                            + paloc_reason(t, strings=strings, named=named))
        return entries, msgs

    by_target: dict[tuple[str, str], int] = {}
    for i, (_b, meta) in enumerate(entries):
        by_target[(str(meta.get("pamt_dir") or ""),
                   str(meta.get("entry_path") or "").lower())] = i
    based: dict[tuple[str, str], int] = {}

    def base_for(group: str, entry_path: str) -> bytes | None:
        i = by_target.get((group, entry_path.lower()))
        if i is None:
            return None
        got = _plain_container(entries[i][0], entry_path)
        if got is not None:
            based[(group, entry_path.lower())] = i
        return got

    def mods_of(meta: dict) -> list[str]:
        return [m for m in ([meta.get("mod_name")]
                            + list(meta.get("mods") or []))
                if isinstance(m, str) and m]

    try:
        res = build_string_tables(
            source.game_dir, edits, base_for=base_for,
            base_mods=lambda group, path: list(dict.fromkeys(mods_of(
                entries[by_target[(group, path.lower())]][1]))),
            groups=[g for g in GROUP_TO_PALOC_SUFFIX if source.has_group(g)],
            load=lambda _root, group: source.read(
                group, lambda root: load_group(root, group)))
    except Exception as e:
        logger.exception("strings: build failed")
        msgs.append(f"Format 3 strings of {', '.join(map(repr, names.values()))}"
                    f" weren't written: building the string tables failed "
                    f"({e})")
        return entries, msgs

    out = list(entries)
    drop: set[int] = set()
    for data, meta in res.entries:
        k = (meta["pamt_dir"], meta["entry_path"].lower())
        if k in based:
            i = based[k]
            others = mods_of(out[i][1])
            meta = dict(meta)
            meta["mods"] = list(dict.fromkeys(meta["mods"] + others))
            meta["mod_name"] = ", ".join(meta["mods"])
            drop.add(i)
            msgs.append(
                f"{meta['entry_path'].rsplit('/', 1)[-1]} "
                f"({LANGUAGE_NAMES[GROUP_TO_PALOC_SUFFIX[meta['pamt_dir']]]}): "
                f"the Format 3 strings are added to the table "
                f"{', '.join(others) or 'another mod'} replaces")
        out.append((data, meta))
    out = [e for i, e in enumerate(out) if i not in drop]

    by_mod: dict[int, list[str]] = {}
    #: the changes left out: one can be, in several languages
    lost: dict[int, set[int]] = {}
    for ed, why in res.refused:
        by_mod.setdefault(ed.mod_id, []).append(why)
        # (words the mod ships in English too are one text with that)
        one = own.get((ed.mod_id, "eng", ed.intent.entry), ed.intent) \
            if ed.words else ed.intent
        lost.setdefault(ed.mod_id, set()).add(id(one))
    for mid, whys in by_mod.items():
        msgs.append(_refusal_msg(names[mid], totals[mid], whys,
                                 len(lost[mid])))
    for mid, n in res.written.items():
        tables = sorted({m["entry_path"].rsplit("/", 1)[-1]
                         for _d, m in res.entries if names[mid] in m["mods"]})
        langs = len({m["pamt_dir"] for _d, m in res.entries
                     if names[mid] in m["mods"]})
        logger.info("Format 3 mod '%s': %d of %d string intent(s) written "
                    "to %s in %d language(s)", names[mid], n, totals[mid],
                    ", ".join(tables), langs)
    msgs += res.notes
    return out, msgs


def _refusal_msg(name: str, total: int, whys: list[str],
                 n: int | None = None) -> str:
    """``n``: the texts left out, when it isn't one per reason."""
    uniq = list(dict.fromkeys(whys))
    # a line each, as the window translates line by line
    shown = "\n".join(uniq[:6])
    if len(uniq) > 6:
        shown += f"\nand {len(uniq) - 6} more"
    n = len(whys) if n is None else n
    return (f"Format 3 mod '{name}': {n} of {total} text(s) it adds "
            f"or changes were left out:\n{shown}")
