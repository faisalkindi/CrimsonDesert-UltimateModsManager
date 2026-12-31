"""Minimal i18n for CDUMM - JSON key-value lookup with format substitution."""
import json
import logging
import re
import sys
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

_strings: dict[str, str] = {}
_fallback: dict[str, str] = {}
_current_lang: str = "en"

if getattr(sys, 'frozen', False):
    TRANSLATIONS_DIR = Path(sys._MEIPASS) / "cdumm" / "translations"
else:
    TRANSLATIONS_DIR = Path(__file__).parent / "translations"


def load(lang: str = "en") -> None:
    """Load a language file. Always loads English as fallback first."""
    global _strings, _fallback, _current_lang
    _current_lang = lang
    _said_templates.cache_clear()
    _fallback = _load_file("en")
    if lang == "en":
        _strings = _fallback
    else:
        _strings = _load_file(lang)


def _load_file(lang: str) -> dict[str, str]:
    path = TRANSLATIONS_DIR / f"{lang}.json"
    if not path.exists():
        logger.warning("Translation file not found: %s", path)
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error("Failed to load translations from %s: %s", path, e)
        return {}


def tr(key: str, **kwargs) -> str:
    """Look up a translated string by key, with optional format substitution.

    Falls back to English, then to the key itself. English is read the
    first time a text is asked for when nothing was loaded before.
    """
    if not _fallback:
        load(_current_lang)
    text = _strings.get(key) or _fallback.get(key) or key
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError):
            logger.debug("Format substitution failed for key '%s'", key)
    return text


def trn(key: str, n: int, **kwargs) -> str:
    """:func:`tr` for a text with a count: ``<key>_one`` for 1, else
    ``<key>_many``, with the number as ``{n}``."""
    return tr(f"{key}_one" if n == 1 else f"{key}_many", n=f"{n:,}", **kwargs)


# ── what the engine says ───────────────────────────────────────────────
#
# The engine writes its messages in English: they go through the worker's
# JSON, Qt signals, the log and bug reports, and some code looks at them.
# The window shows them through ``localize``, which finds the message among
# the ``said.*`` texts of en.json and gives the same one in the user's
# language. A message it doesn't know stays as it is.

_SAID = "said."
_FIELD = re.compile(r"\{(\w+)\}")
#: What messages are joined with, the widest first. Pieces that only mean
#: something together are put together again (``_localize_parts``).
_JOINTS = ("\n", " \u2022 ", "; ", ". ", ": ", ", ")
#: Fields that hold a message of its own, on one line or more.
_REASONS = ("why", "what", "error")
#: What some fields hold; the others match anything on one line.
_SHAPES = {**dict.fromkeys(("n", "total", "count"), r"\d[\d,.]*"),
           **dict.fromkeys(("version", "other"), r"\d+(?:\.\d+)*"),
           **dict.fromkeys(_REASONS, r"(?s:.+?)"),
           "code": r"R-[A-Z]+", "places": r"[^;\[\]]+"}
#: Where a note ends and the next one, which starts with a mod's name in
#: quotes, begins; and a field that took such a place in.
_NEXT_NOTE = re.compile(r"; (?=')")
_TWO_NOTES = re.compile(r"': .*; '|; '.*': ")
#: A reason in brackets after a file, or after how often it was given: a
#: message of its own.
_WITH_REASON = (re.compile(r"([^():\n]*\.\w+ \()([^\n]+)(\)\.?)"),
                re.compile(r"(\d+x )([^\n]+)()"))
#: The changes a refusal reason is about (``format3_apply._intent_label``,
#: several with commas between them), which stand before it.
#: No more than ``_some`` joins, and a name ends at its first dot: a long
#: list of files that isn't a label must not be tried in every way.
_CHANGE = (r"(?:[^\s;:'.]+\.[^\s;:,]+|match [^;\n]*?\.[^\s;:,]+"
           r"|(?:match [^;\n]*?|[^\s;:']+) \((?:clone|new|delete)_record\))")
_LABEL = re.compile(
    rf"({_CHANGE}(?:, {_CHANGE}){{0,3}}(?:, and \d+ more)?): ")
_AND_MORE = re.compile(r"([^\n]+); (and \d+ more)")


@lru_cache(maxsize=1)
def _said_templates() -> tuple[tuple[str, tuple[str, ...], re.Pattern], ...]:
    """(key, the fixed parts, the pattern) of every ``said.*`` text, the
    one with the most fixed words first."""
    out = []
    for key, text in (_fallback or _load_file("en")).items():
        if not key.startswith(_SAID):
            continue
        parts = _FIELD.split(text)      # fixed, name, fixed, name, ..., fixed
        seen: set[str] = set()
        rx = ""
        for i, part in enumerate(parts):
            if i % 2 == 0:
                rx += re.escape(part)
            elif part in seen:
                rx += f"(?P={part})"
            else:
                seen.add(part)
                rx += f"(?P<{part}>{_SHAPES.get(part, '[^\\n]+?')})"
        out.append((key, tuple(p for p in parts[::2] if p),
                    re.compile(rx)))
    # A line that names the mod and then gives the reasons comes before the
    # reasons, or a long one would take that start into its first field.
    heads = {k for k, v in (_fallback or _load_file("en")).items()
             if v.startswith(("Format 3 ", "Byte-patch mod "))
             and v.endswith("{why}")}
    out.sort(key=lambda t: (t[0] not in heads, -sum(map(len, t[1]))))
    return tuple(out)


def _localize_labelled(text: str) -> str | None:
    """``change: reason; change: reason; and 3 more`` with every reason
    localized, or None when ``text`` isn't of that kind."""
    if m := _AND_MORE.fullmatch(text):
        return localize(m[1]) + "; " + localize(m[2])
    if "\n" in text or not (first := _LABEL.match(text)):
        return None
    pieces, at = [first], first.end()
    while (cut := text.find("; ", at)) >= 0:
        at = cut + 2
        if m := _LABEL.match(text, at):
            pieces.append(m)
            at = m.end()
    if len(pieces) == 1 and _localize_whole(text[at:]) is None \
            and _localize_one(text) is not None:
        return None                     # a text that starts with a file
    ends = [m.start() - 2 for m in pieces[1:]] + [len(text)]
    return "; ".join(
        f"{localize(m[1])}: {localize(text[m.end():end])}"
        for m, end in zip(pieces, ends))


def _localize_whole(text: str) -> str | None:
    """``text`` in the user's language when it is one known message, on a
    list line or not, and with or without its full stop."""
    m = re.match(r"\s*(?:- )?", text)
    lead, text = m[0], text[m.end():]
    if not text:
        return None
    if (said := _localize_labelled(text)) is not None:
        return lead + said
    said = _localize_one(text)
    if said is None and not text.endswith((".", ":")):
        said = _localize_one(text + ".")
        said = said and said.rstrip(".\u3002")
    for rx in _WITH_REASON if said is None else ():
        m = rx.fullmatch(text)
        why = m and _localize_one(m[2])
        if why:
            said = m[1] + why + m[3]
    return None if said is None else lead + said


def _localize_one(text: str) -> str | None:
    for key, fixed, rx in _said_templates():
        at = 0
        for part in fixed:              # quick, and rules out nearly all
            at = text.find(part, at)
            if at < 0:
                break
            at += len(part)
        else:
            m = rx.fullmatch(text)
            if m is not None and not _several(text, m):
                return tr(key, **{k: localize(v)
                                  for k, v in m.groupdict().items()})
    return None


def _several(text: str, m: re.Match) -> bool:
    """Whether ``m`` took several notes for one message, with the end of
    one and the start of the next in one of its fields. (A reason may be
    several pieces: it is taken apart on its own, unless each is a note.)"""
    held = {k: v for k, v in m.groupdict().items() if _NEXT_NOTE.search(v)}
    return any(_TWO_NOTES.search(v) for k, v in held.items()
               if k not in _REASONS) or bool(held) and all(
        _localize_whole(p) is not None
        for p in _NEXT_NOTE.split(text.removesuffix(".")))


def _localize_parts(text: str, joints: tuple[str, ...]) -> str:
    """``text`` with the known messages among its pieces localized. The
    longest run of pieces that is a message counts as one, and a piece that
    isn't one is taken apart further."""
    while joints and joints[0] not in text:
        joints = joints[1:]
    if not joints:
        return text
    joint, rest = joints[0], joints[1:]
    if joint == "; " and _NEXT_NOTE.search(text):
        notes = [_localize_whole(p) for p in _NEXT_NOTE.split(text)]
        if None not in notes:
            return "; ".join(notes)
    # "'mod': file: why", where the why is one message with a "; " in it,
    # and a last note that is one message, with others before it
    if joint in ("; ", ". "):
        for m in re.finditer(": |; (?=')", text):
            said = _localize_whole(text[m.end():])
            if said is not None:
                head = text[:m.start()]
                if m[0] == "; ":
                    return localize(head) + "; " + said
                # (what stands before it can hold other reasons)
                return _localize_parts(
                    head, joints if joint in head else rest) + ": " + said
    # ". " stays with the sentence it ends
    parts = re.split(r"(?<=\.) ", text) if joint == ". " \
        else text.split(joint)
    joint = joint.removeprefix(".")
    if len(parts) > 400:
        return text
    out, i = [], 0
    while i < len(parts):
        for j in range(min(len(parts), i + 12), i, -1):
            if j - i == len(parts):
                continue                # all of it was tried already
            piece = joint.join(parts[i:j])
            # one word (a mod's name, say) isn't a message
            said = _localize_whole(piece) if " " in piece.strip() else None
            if said is not None:
                out.append(said)
                i = j
                break
        else:
            out.append(_localize_parts(parts[i], rest))
            i += 1
    return joint.join(out)


def localize(text: str) -> str:
    """An English message of the engine in the user's language, piece by
    piece when it is several, and as it is when it isn't known."""
    if not text or _current_lang == "en" or not isinstance(text, str):
        return text
    said = _localize_whole(text)
    return _localize_parts(text, _JOINTS) if said is None else said


_RTL_LANGUAGES = {"ar", "he", "fa", "ur"}


def current_language() -> str:
    return _current_lang


def is_rtl() -> bool:
    """Check if the current language is right-to-left."""
    return _current_lang in _RTL_LANGUAGES


def available_languages() -> list[tuple[str, str]]:
    """Return list of (code, display_name) for all available translations."""
    langs = []
    if not TRANSLATIONS_DIR.exists():
        return [("en", "English")]
    for f in sorted(TRANSLATIONS_DIR.glob("*.json")):
        code = f.stem
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
            name = data.get("_language_name", code)
        except Exception:
            name = code
        langs.append((code, name))
    return langs or [("en", "English")]
