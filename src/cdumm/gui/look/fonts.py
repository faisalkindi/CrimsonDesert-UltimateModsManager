"""Which letters come from which font.

The faces are the game's own, read from the player's files at run time and
kept in memory only. The game has one font for each language. Qt takes each
letter from the first font that has it, so a font that knows a script only in
part would mix two faces in one word: such a part is taken out of the copy in
memory (:func:`ready`), and the word comes whole from a font that has all of
it. A name in another language, of a mod say, gets the font of that language
(:func:`asked`). Where the game has none, or its files aren't there, the
system's fonts do the work.

Qt-free.
"""
from __future__ import annotations

import re
import struct
import unicodedata
from collections.abc import Iterable
from functools import lru_cache

#: the game's font for a CDUMM language; all the others use the Latin one,
#: which has Cyrillic, Greek and Vietnamese too
_OWN = {"ko": "basefont_kor", "ja": "basefont_jpn", "ar": "basefont_ara",
        "zh-CN": "basefont_zho-cn", "zh-TW": "basefont_zho-tw"}
LATIN = "basefont_eng"
FILES = (LATIN, *_OWN.values())
#: above and below the line for text that is 1 high. The same for every font,
#: as a name in another script would make its row higher otherwise; only
#: Arabic letters need more room.
LINE, _ARABIC_LINE = (.952, .441), (1.34, .64)

#: what a font knows only in part: the Latin one has 2,350 of the 11,172
#: Hangul syllables, and kana without the long vowel sign
_IN_PART = {
    LATIN: ((0x1100, 0x11FF), (0x2E80, 0xFAFF), (0xFE30, 0xFE4F),
            (0xFF00, 0xFFEF)),
    "basefont_kor": ((0x3040, 0x30FF), (0x31F0, 0x31FF)),
    "basefont_jpn": ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7A3)),
}


def language(code: str) -> str:
    """A CDUMM language as the lists here have it."""
    low = code.replace("_", "-").lower()
    if low.startswith("zh"):
        return "zh-TW" if "tw" in low or "hant" in low else "zh-CN"
    return low[:2]


def first(code: str) -> list[str]:
    """The game's files a window in this language is written with, best
    first."""
    lang = language(code)
    if lang not in _OWN:
        return [LATIN]
    # the Arabic one has Latin letters that go with it; those of the
    # Chinese, Japanese and Korean ones are poor
    return [_OWN[lang], LATIN] if lang == "ar" else [LATIN, _OWN[lang]]


def _signs(lang: str) -> list[str]:
    """Whose Chinese signs come first. The simplified font has kana as well,
    and the traditional one looks the same and has what it lacks."""
    order = ["zh-CN", "zh-TW", "ja", "ko"]
    return sorted(order, key=lambda k: (k != lang, order.index(k)))


def family(file: str) -> str:
    """The name a file's copy has in CDUMM: its own, as the player may have
    the same font installed, or another page may have loaded it whole."""
    return "CDUMM " + file.removeprefix("basefont_").title()


#: the pieces of Hangul syllables, as names of files from a Mac have them
_JAMO = re.compile("[\u1100-\u11ff]")


def whole(text: str) -> str:
    """``text`` with its Hangul in whole syllables: the game's font has only
    those."""
    return unicodedata.normalize("NFC", text) if _JAMO.search(text) else text


_ARABIC_TEXT = re.compile(
    "[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufefc]")
_HANGUL_TEXT = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
_KANA_TEXT = re.compile("[\u3041-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
_HAN_TEXT = re.compile("[\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")


def _all_in(text: str, codec: str) -> bool:
    try:
        text.encode(codec)
    except UnicodeEncodeError:
        return False
    return True


def _chinese(han: str, first: str) -> list[str]:
    """The languages whose fonts have these signs, ``first`` before the
    other; one alone if it has all of them. The game's two fonts have just
    what these codecs have, and a little more."""
    codecs = {"zh-CN": "gb2312", "zh-TW": "big5"}
    both = sorted(codecs, key=lambda k: k != first)
    return next(([k] for k in both if _all_in(han, codecs[k])), both)


@lru_cache(maxsize=4096)
def asked(code: str, text: str) -> tuple[str, tuple[str, ...]]:
    """The language whose list of fonts ``text`` is written with, "" for the
    window's own, and the game's files it needs. Chinese and Japanese share
    signs, and one font for all of a name looks better than two."""
    lang, files, other = language(code), [], ""
    if _ARABIC_TEXT.search(text):
        files.append(_OWN["ar"])
    if _HANGUL_TEXT.search(text):
        files.append(_OWN["ko"])
    han, kana = "".join(_HAN_TEXT.findall(text)), _KANA_TEXT.search(text)
    if han or kana:
        usual = _signs(lang)[0] if lang != "ko" else "zh-CN"
        want = usual
        if kana or lang == "ja":
            # some Chinese names have a kana for looks
            want = "ja" if _all_in(han, "shift_jis") else (
                "zh-CN" if usual == "ja" else usual)
        langs = ["ja"] if want == "ja" else _chinese(han, want)
        want = langs[0]
        files += [_OWN[k] for k in langs]
        if want != usual:
            other = want
    return other, tuple(files)


# ── the font file ──────────────────────────────────────────────────────


def _tables(data: bytes) -> dict[bytes, tuple[int, int, int]]:
    """A table's name -> its entry in the directory, its place, its length."""
    if data[:4] not in (b"\0\1\0\0", b"OTTO", b"true"):
        raise ValueError("not a font")
    out = {}
    for i in range(struct.unpack_from(">H", data, 4)[0]):
        name, _sum, at, size = struct.unpack_from(">4s3I", data, 12 + 16 * i)
        if at + size > len(data):
            raise ValueError("a font that is cut off")
        out[name] = 12 + 16 * i, at, size
    return out


def letters(data: bytes) -> dict[int, int]:
    """The font's own character map: letter -> number of its drawing."""
    tables = _tables(data)
    start = tables[b"cmap"][1]
    best = 0, 0
    for i in range(struct.unpack_from(">H", data, start + 2)[0]):
        who, what, at = struct.unpack_from(">HHI", data, start + 4 + 8 * i)
        kind = struct.unpack_from(">H", data, start + at)[0]
        if who in (0, 3) and kind in (4, 12) and (who, what) != (3, 0):
            best = max(best, (kind, start + at))
    kind, at = best
    out: dict[int, int] = {}
    if kind == 12:
        drawn = struct.unpack_from(">H", data, tables[b"maxp"][1] + 4)[0]
        last = -1
        for i in range(struct.unpack_from(">I", data, at + 12)[0]):
            a, b, glyph = struct.unpack_from(">3I", data, at + 16 + 12 * i)
            # one wrong number here could stand for billions of letters
            if not last < a <= b <= 0x10FFFF or glyph + b - a >= drawn:
                raise ValueError("a damaged list of letters")
            last = b
            out.update(zip(range(a, b + 1), range(glyph, glyph + b - a + 1),
                           strict=True))
    elif kind == 4:
        n = struct.unpack_from(">H", data, at + 6)[0] // 2
        ends = struct.unpack_from(f">{n}H", data, at + 14)
        rest = at + 16 + 2 * n
        starts = struct.unpack_from(f">{n}H", data, rest)
        deltas = struct.unpack_from(f">{n}H", data, rest + 2 * n)
        ranges = struct.unpack_from(f">{n}H", data, rest + 4 * n)
        for i, (a, b, d, far) in enumerate(zip(starts, ends, deltas, ranges,
                                               strict=True)):
            for c in range(a, min(b, 0xFFFE) + 1):
                glyph = c
                if far:
                    glyph = struct.unpack_from(
                        ">H", data, rest + 4 * n + 2 * i + far + 2 * (c - a)
                        )[0]
                    if not glyph:
                        continue
                if (glyph + d) & 0xFFFF:
                    out[c] = (glyph + d) & 0xFFFF
    return out


def _runs(marks: dict[int, int]) -> list[tuple[int, int, int]]:
    out: list[list[int]] = []
    for c, glyph in sorted(marks.items()):
        if out and c == out[-1][1] + 1 and \
                glyph == out[-1][2] + c - out[-1][0]:
            out[-1][1] = c
        else:
            out.append([c, c, glyph])
    return [tuple(r) for r in out]


def _cmap(marks: dict[int, int]) -> bytes:
    """A character map in the two forms every system reads."""
    low = [*_runs({c: g for c, g in marks.items() if c < 0xFFFF}),
           (0xFFFF, 0xFFFF, 0)]
    n = len(low)
    size, short = 16 + 8 * n, b""
    if size < 0x10000:
        two = 1 << n.bit_length() - 1        # for the search the format wants
        short = struct.pack(
            ">7H", 4, size, 0, 2 * n, 2 * two, two.bit_length() - 1,
            2 * (n - two))
        short += struct.pack(f">{n}H", *(b for _a, b, _g in low)) + b"\0\0"
        short += struct.pack(f">{n}H", *(a for a, _b, _g in low))
        short += struct.pack(f">{n}H", *(g - a & 0xFFFF for a, _b, g in low))
        short += bytes(2 * n)
    runs = _runs(marks)
    long = struct.pack(">HHIII", 12, 0, 16 + 12 * len(runs), 0, len(runs))
    long += b"".join(struct.pack(">3I", *r) for r in runs)
    kinds = [(1, short)] if short else []
    kinds.append((10, long))
    head, at = struct.pack(">HH", 0, len(kinds)), 4 + 8 * len(kinds)
    for what, body in kinds:
        head += struct.pack(">HHI", 3, what, at)
        at += len(body)
    return head + short + long


def _names(name: str) -> bytes:
    all_of_them = {1: name, 2: "Regular", 3: name, 4: name,
                   6: name.replace(" ", "")}
    head = struct.pack(">3H", 0, len(all_of_them), 6 + 12 * len(all_of_them))
    text = b""
    for number, words in all_of_them.items():
        raw = words.encode("utf-16-be")
        head += struct.pack(">6H", 3, 1, 0x409, number, len(raw), len(text))
        text += raw
    return head + text


def ready(file: str, data: bytes) -> bytes:
    """The font for use beside the others: without the scripts it knows only
    in part, with the height of line they all have, and with
    :func:`family` as its name. A ValueError or struct.error for a file that
    isn't a font."""
    tables, out = _tables(data), bytearray(data)
    size = struct.unpack_from(">H", data, tables[b"head"][1] + 18)[0]
    up, down = (round(size * part) for part in (
        _ARABIC_LINE if file == _OWN["ar"] else LINE))
    struct.pack_into(">3h", out, tables[b"hhea"][1] + 4, up, -down, 0)
    if b"OS/2" in tables:
        struct.pack_into(">3h2H", out, tables[b"OS/2"][1] + 68,
                         up, -down, 0, up, down)
        if file != LATIN:
            # made bold by the system, their dense signs would run together
            struct.pack_into(">H", out, tables[b"OS/2"][1] + 4, 600)
    new = {b"name": _names(family(file))}
    if file in _IN_PART:
        gone = _IN_PART[file]
        new[b"cmap"] = _cmap({
            c: g for c, g in letters(data).items()
            if not any(a <= c <= b for a, b in gone)})
    for name, body in new.items():
        out += bytes(-len(out) % 4)
        whole = body + bytes(-len(body) % 4)
        total = sum(struct.unpack(f">{len(whole) // 4}I", whole))
        struct.pack_into(">3I", out, tables[name][0] + 4,
                         total & 0xFFFFFFFF, len(out), len(body))
        out += whole
    return bytes(out)


# ── the list of fonts ──────────────────────────────────────────────────

#: a serif when the game's own isn't there; the first that the system has
SERIFS = ("Vollkorn", "Palatino Linotype", "Palatino", "Georgia",
          "Noto Serif", "DejaVu Serif")
_SANS = ("Segoe UI", ".AppleSystemUIFont", "Noto Sans", "DejaVu Sans")
_CJK = {
    "ko": ("Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR"),
    "ja": ("Yu Gothic UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP"),
    "zh-TW": ("Microsoft JhengHei UI", "PingFang TC", "Noto Sans CJK TC"),
    "zh-CN": ("Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC"),
}
_ARABIC = ("Segoe UI", "Geeza Pro", "Noto Naskh Arabic")
#: Thai, then signs, then pictures
_REST = ("Leelawadee UI", "Thonburi", "Noto Sans Thai",
         "Segoe UI Symbol", "Apple Symbols", "Noto Sans Symbols 2",
         "Segoe UI Emoji", "Apple Color Emoji", "Noto Color Emoji")


def families(code: str, there: Iterable[str] = (), title: bool = False
             ) -> list[str]:
    """Font families, best first. ``there`` are the files the player's game
    has; one that isn't read yet is passed over until it is. The user's own
    language's signs come before the others', or Japanese text gets Chinese
    shapes. The game's Korean font is for a ``title``: it is drawn for big
    type, and in a text its strokes run together, so there a clear one of the
    system comes before it."""
    lang, there = language(code), set(there)
    signs = _signs(lang)
    game = [name for f in (*first(lang), *(_OWN[k] for k in signs),
                           _OWN["ar"]) if f in there
            for name in ((*(() if title or f != _OWN["ko"] else _CJK["ko"]),
                          family(f)))]
    serifs = list(SERIFS)
    if lang in ("ru", "uk"):                 # the Mac's Palatino has no
        serifs.remove("Palatino")            # such letters, and Georgia has
    if lang == "ar":
        serifs = [*_ARABIC, *serifs]
    return list(dict.fromkeys([
        *game, *serifs, *_SANS, *(f for k in signs for f in _CJK[k]),
        *_ARABIC, *_REST]))
