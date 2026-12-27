"""The fonts of the game's look: every letter is in one of them, a word never
mixes two, and a game without them, or with broken ones, does no harm. The
fonts here are made up; the last test reads the player's, where there are
some."""
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from cdumm.gui.look import fonts as F

TRANSLATIONS = Path(F.__file__).parents[2] / "translations"
LANGUAGES = sorted(p.stem for p in TRANSLATIONS.glob("*.json"))
CN, TW, JA = "basefont_zho-cn", "basefont_zho-tw", "basefont_jpn"
KO, AR = "basefont_kor", "basefont_ara"


def made_up(letters: str) -> bytes:
    """A font in which each of these letters is a box."""
    box = struct.pack(">h4hH", 1, 100, 0, 900, 700, 3)
    box += struct.pack(">H", 0) + b"\1\1\1\1"
    box += struct.pack(">8h", 100, 800, 0, -800, 0, 0, 700, 0) + b"\0\0"
    tables = {
        b"OS/2": struct.pack(
            ">H3H 11h", 4, 500, 400, 5, *(0,) * 11) + bytes(10 + 16)
        + b"MADE" + struct.pack(">3H 3h 2H 2I 2h 3H", 0x40, 32, 0xFFFF,
                                800, -200, 90, 1000, 300, 0, 0, 500, 700,
                                0, 32, 1),
        b"cmap": F._cmap({ord(c): 1 for c in letters}),
        b"glyf": box,
        b"head": struct.pack(">4I2H2Q4h2H3h", 0x10000, 0x10000, 0,
                             0x5F0F3CF5, 3, 1000, 0, 0, 0, 0, 1000, 1000,
                             0, 8, 2, 1, 0),
        b"hhea": struct.pack(">I3hH 11hH", 0x10000, 800, -200, 0, 1000,
                             *(0,) * 11, 2),
        b"hmtx": struct.pack(">4H", 1000, 0, 1000, 100),
        b"loca": struct.pack(">3I", 0, 0, len(box)),
        b"maxp": struct.pack(">I14H", 0x10000, 2, 4, 1, *(0,) * 11),
        b"name": F._names("Made Up"),
        b"post": struct.pack(">2I2h5I", 0x30000, 0, 0, 0, *(0,) * 5),
    }
    out = struct.pack(">I4H", 0x10000, len(tables), 128, 3, 32)
    at, body = 12 + 16 * len(tables), b""
    for name, data in sorted(tables.items()):
        data += bytes(-len(data) % 4)
        out += struct.pack(">4s3I", name, 0, at + len(body), len(data))
        body += data
    return out + body


def test_a_script_known_only_in_part_is_left_to_another_font():
    text = "Aéж가漢かー"
    kept = {F.LATIN: "Aéж", KO: "Aéж가漢", JA: "Aéж漢かー", CN: text}
    for file, letters in kept.items():
        done = F.ready(file, made_up(text))
        assert {chr(c) for c in F.letters(done)} == set(letters), file
        assert set(F.letters(done).values()) == {1}


def test_every_font_makes_lines_of_the_same_height():
    def height(file):
        data = F.ready(file, made_up("A"))
        at = F._tables(data)[b"hhea"][1]
        return struct.unpack_from(">3h", data, at + 4)
    assert len({height(f) for f in F.FILES if f != AR}) == 1
    assert height(AR)[0] > height(F.LATIN)[0]    # room for the marks


def test_what_is_no_font_is_refused():
    good = made_up("A")
    for bad in (b"", b"OggS" + good[4:], good[:200], good[:-40]):
        with pytest.raises((ValueError, struct.error, KeyError)):
            F.ready(F.LATIN, bad)


@pytest.mark.parametrize("a, b, glyph", (
    (65, 0xFFFFFFFF, 1), (65, 64, 1), (65, 66, 1), (0x10FFFF, 0x110000, 0)))
def test_a_damaged_list_of_letters_is_refused_at_once(a, b, glyph):
    """One wrong number stood for billions of letters: CDUMM hung."""
    good = made_up("A")
    at = good.index(struct.pack(">3I", 65, 65, 1))
    bad = good[:at] + struct.pack(">3I", a, b, glyph) + good[at + 12:]
    assert F.letters(good) == {65: 1}
    with pytest.raises(ValueError, match="damaged"):
        F.ready(F.LATIN, bad)


def test_a_language_gets_its_own_signs_first():
    systems = ("Malgun Gothic", "Yu Gothic UI", "Microsoft YaHei UI",
               "Microsoft JhengHei UI")
    for there, faces in ((), systems), (F.FILES, tuple(
            F.family(f) for f in (KO, JA, CN, TW))):
        got = [min(faces, key=F.families(k, there, title=True).index)
               for k in ("ko", "ja", "zh-CN", "zh-TW")]
        assert got == list(faces)
    # Latin letters are the game's Latin ones, but beside Arabic they are
    # those that go with it
    for lang in LANGUAGES:
        order = F.families(lang, F.FILES, title=True)
        assert order[0] == F.family(AR if lang == "ar" else F.LATIN), lang
        assert len(order) == len(set(order))
        # with none of the game's: the same as if they had never been there
        assert F.families(lang) == [f for f in order if "CDUMM" not in f]


def test_small_korean_is_written_with_a_clear_font():
    """The game's own is for titles; in every language, as a mod may have a
    Korean name."""
    clear, big = "Malgun Gothic", F.family(KO)
    for lang in LANGUAGES:
        text = F.families(lang, F.FILES)
        assert text.index(clear) < text.index(big), lang
        assert text.index(F.family(F.LATIN)) < text.index(clear)
        title = F.families(lang, F.FILES, title=True)
        assert title.index(big) < title.index(clear), lang
        assert sorted(title) == sorted(text)


@pytest.mark.parametrize("lang, text, other, files", (
    ("en", "更快的坐骑", "", (CN,)),
    ("en", "武器強化 與", "zh-TW", (TW,)),
    ("en", "强化 與", "", (CN, TW)),            # no font has all of these
    ("en", "武器強化パック 戦闘", "ja", (JA,)),
    ("en", "빠른 말", "", (KO,)),
    ("en", "متجر الأسلحة 2", "", (AR,)),
    ("en", "Быстрые лошади Ğğ ớ", "", ()),
    ("ja", "戦闘の強化", "", (JA,)),
    ("ja", "更快的坐骑", "zh-CN", (CN,)),
    ("zh-CN", "更快的坐骑", "", (CN,)),
    ("zh-CN", "モード", "ja", (JA,)),
    ("zh-CN", "更快的坐騎", "zh-TW", (TW,)),
    ("ja", "你的坐騎", "zh-TW", (TW,)),
    ("zh-TW", "更快的坐騎", "", (TW,)),
    ("zh-TW", "更快的坐骑", "zh-CN", (CN,)),
    ("ko", "모드 強化", "zh-TW", (KO, TW)),
    ("ar", "モード", "ja", (JA,)),
))
def test_a_name_is_written_with_the_font_of_its_language(lang, text, other,
                                                         files):
    assert F.asked(lang, text) == (other, files)


def test_hangul_in_pieces_is_put_together():
    import unicodedata
    name = "빠른 말 é"
    pieces = unicodedata.normalize("NFD", name)
    assert pieces != name and F.whole(pieces) == name
    assert F.whole("e\u0301") == "e\u0301"          # the rest stays as it is


# ── in the widgets ─────────────────────────────────────────────────────

_WIDGETS = """
import site
import sys
for folder in [p for p in sys.path if p.endswith("site-packages")]:
    site.addsitedir(folder)
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from PySide6.QtGui import QFont, QTextLayout
from PySide6.QtWidgets import QApplication, QLabel
app = QApplication(sys.argv[:1])
from qfluentwidgets import BodyLabel, InfoBadge, MessageBox, PushButton
from cdumm import i18n
from cdumm.engine import game_pictures as P
from cdumm.gui import look
from cdumm.gui.look import faces, fonts as F
from test_look_fonts import AR, CN, JA, KO, TW, made_up
HAS = {F.LATIN: "Remov?Aé 2", AR: "Aمتجر 2", CN: "强化器モド",
       TW: "強與器", JA: "強化器ード戦モ", KO: "빠른말"}
read = []

def read_font(file):
    read.append(file)
    if file == KO:
        return b"broken"
    return made_up(HAS[file])
P.font_files = lambda _game, names: {n: n for n in names if n in HAS}
P.read_font = read_font

def written(w, text):
    "Which fonts the letters of a text come from."
    w.ensurePolished()
    lay = QTextLayout(text, w.font())
    lay.beginLayout(); lay.createLine(); lay.endLayout()
    return {run.rawFont().familyName() for run in lay.glyphRuns()}

i18n.load("en")
look.start("game")
plain = BodyLabel("Aé")
assert plain.font().families()[0] != "CDUMM Eng"
look.use_game(Path("game"))
plain, button = BodyLabel("Aé"), PushButton("Ao")
assert read == [F.LATIN], read             # the others only when needed
assert written(plain, "Aé") == {"CDUMM Eng"}, written(plain, "Aé")
for text, faces_, file in (
        ("强化", {"CDUMM Zho-Cn"}, CN),
        ("強化器ード戦", {"CDUMM Jpn"}, JA),
        ("متجر", {"CDUMM Ara"}, AR)):
    label = BodyLabel(text)
    assert read[-1] == file
    assert written(label, text) == faces_, (text, written(label, text))
label.setText("빠른")                       # broken: the system's, no crash
assert read[-1] == KO and label.text() == "빠른"
n = len(read)
label.setText("強化器ード")
label.setText("Aé")                          # and back
assert written(label, "Aé") == {"CDUMM Eng"} and len(read) == n
label.setText("强化")
assert written(label, "强化") == {"CDUMM Zho-Cn"}
label.setText("強化器ード")

win = BodyLabel("Aé")
win.resize(600, 400)
box = MessageBox("Remove?", "Remove 強化器ード戦?", win)
box.show()                                   # its sheet names a font
app.processEvents()
assert written(box.contentLabel, "強化器ード戦") == {"CDUMM Jpn"}, written(
    box.contentLabel, "強化器ード戦")
assert box.contentLabel.font().pixelSize() == 14

def fixed(sheet="font-size: 12px; padding: 4px 14px;"):
    "A badge and a button with a height made for Latin letters."
    badge, small, big = QLabel("Aم"), PushButton("Aم"), PushButton("Aم")
    for w, high in ((badge, 22), (small, 26), (big, 60)):
        w.setFixedHeight(high)
    badge.setStyleSheet(sheet)               # the font comes later
    for w in (badge, small, big):
        w.show()
    return badge, small, big
early = fixed()

for lang, first in (("ja", JA), ("zh-CN", CN), ("ar", CN), ("en", CN)):
    i18n.load(lang)
    look.language_changed()
    app.processEvents()
    want = F.families(lang, HAS)
    late = PushButton("Ao")
    late.show()
    for w in (plain, button, late, app):
        got = w.font().families()
        assert got == want, (lang, w, got[:4])
    sign = written(plain, "器")
    assert sign == {F.family(first)}, (lang, sign)
    assert written(label, "強化器ード") == {"CDUMM Jpn"}, (lang, label)
    late = fixed()
    app.processEvents()
    for made in early, late:
        got = [w.height() for w in made]
        if lang == "ar":                     # room for the marks
            line = made[0].fontMetrics().height()
            assert line > 20 and got[0] >= 22 + line - 17, (got, line)
            assert got[1] > 30 and got[2] == 60, got
        else:
            assert got == [22, 26, 60], (lang, got)
empty = QLabel("")
from cdumm.gui.look import parts
for lang in ("ko", "en"):                    # a title keeps the list of one
    i18n.load(lang)
    look.language_changed()
    head = QLabel("Aé")
    parts.title(head)
    i18n.load("de" if lang == "en" else "ja")
    look.language_changed()
    now = i18n.current_language()
    assert head.font().families() == F.families(now, HAS, True), now
    head.setText("強化器ード")
    head.setText("Aé")
    assert head.font().families() == F.families(now, HAS, True), now
    assert head.font().pixelSize() == look.px("group")
i18n.load("ar")
look.language_changed()
empty.setFixedHeight(22)
count = InfoBadge.info(4)
count.setFixedHeight(20)
app.processEvents()
empty.setText("Aم")                          # the text comes last
app.processEvents()
assert empty.minimumHeight() > 22, empty.minimumHeight()
count.setText("5")
app.processEvents()
assert count.minimumHeight() == 20           # it stays round
label.setText("\u1108\u1161\u1105\u1173\u11ab")   # as a Mac names files
assert label.text() == "빠른"
print("fine")
"""


def test_the_widgets_use_them_and_follow_the_language(tmp_path):
    """In its own process: a look once put on stays on."""
    script = tmp_path / "widgets.py"
    script.write_text(_WIDGETS, "utf-8")
    run = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(script),
         str(Path(__file__).parent)],
        capture_output=True, text=True, encoding="utf-8", timeout=300,
        cwd=tmp_path, check=False, env={
            **os.environ, "PYTHONPATH": os.pathsep.join(sys.path),
            "QT_QPA_PLATFORM": "offscreen", "LOCALAPPDATA": str(tmp_path),
            "APPDATA": str(tmp_path)})
    assert "fine" in run.stdout, run.stderr[-2000:]


def test_a_game_without_fonts(tmp_path):
    from cdumm.engine.game_pictures import font_files
    assert font_files(tmp_path / "nowhere", F.FILES) == {}
    assert font_files(tmp_path, F.FILES) == {}


# ── the player's own ───────────────────────────────────────────────────


def test_the_games_fonts_have_every_letter_of_the_translations():
    from cdumm.engine.game_pictures import font_files, read_font
    folder = os.environ.get("CDUMM_GAME_DIR", "")
    there = font_files(Path(folder), F.FILES) if folder else {}
    if len(there) < len(F.FILES):
        pytest.skip("no game with its fonts")
    has = {f: set(F.letters(F.ready(f, read_font(e))))
           for f, e in there.items()}
    signs = set(map(ord, "☐⚠✔←•\n\u200e\u200f"))   # the system has these
    for lang in LANGUAGES:
        text = "".join(json.loads((TRANSLATIONS / f"{lang}.json"
                                   ).read_text("utf-8")).values())
        known = set().union(*(has[f] for f in F.first(lang)))
        assert not set(map(ord, text)) - known - signs, lang
