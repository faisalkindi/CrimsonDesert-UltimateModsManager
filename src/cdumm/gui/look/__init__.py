"""CDUMM's own look, in one place.

CDUMM looks ``classic`` unless the user picked the game's look in the
settings. Then ``start()``, which runs once, before the first window, changes
how the existing widgets draw themselves, and a page that wants a colour asks
``c()``. In the classic look only ``tokens``, ``parts`` and ``paint`` are
loaded, as the pages name them, and nothing in them changes a widget. The look
can't be changed while CDUMM runs, as it changes the widget classes: the
settings page offers a restart.

* ``tokens``   the numbers
* ``recolour`` the bridge for colours written into style sheets
* ``skin``     style sheet rules and drawing for widget classes
* ``plain``    the same for the widgets that come from Qt itself
* ``views``    the Save Editor's parts that copy the game's screens
* ``parts``    what a page asks for by name: a title, a row, a line
* ``paint``    paper, slabs, lines
* ``art``      page icons, the emblem, pictures
* ``fonts``    which letters come from which font, ``faces`` their use in Qt
* ``badge``    small widgets of the pages, plain ones in the classic look
"""
from __future__ import annotations

import logging
import math
import os
from functools import lru_cache

from qfluentwidgets import isDarkTheme
from qfluentwidgets import qconfig as _config

from cdumm.gui.accent import DEFAULT_ACCENT
from cdumm.gui.look import tokens as T
from cdumm.gui.look.tokens import CLASSIC, LOOKS

logger = logging.getLogger(__name__)

_name = CLASSIC
#: theme, accent, the colours made for them and the number of those
_made: tuple = (None, None, {}, 0)
#: every set of colours used so far, and its theme: a style sheet remembers
#: which of them it was written with
_sets: list[tuple[bool, dict[str, str]]] = []
#: all of those colours, and their names
_names: dict[str, str] = {}


def read() -> str:
    """The chosen look; a small file, as it is needed before the database."""
    name = os.environ.get("CDUMM_LOOK", "")
    if not name:
        from cdumm.platform import app_data_dir
        try:
            name = (app_data_dir() / "look").read_text("utf-8").strip()
        except (OSError, ValueError):
            name = CLASSIC
    return name if name in LOOKS else CLASSIC


def write(name: str) -> bool:
    """Choose the look for the next start; whether that could be saved."""
    from cdumm.platform import app_data_dir
    try:
        app_data_dir().mkdir(parents=True, exist_ok=True)
        (app_data_dir() / "look").write_text(name, "utf-8")
    except OSError as e:
        logger.warning("look: not saved: %s", e)
        return False
    return True


def name() -> str:
    return _name


def on() -> bool:
    return _name != CLASSIC


def c() -> dict[str, str]:
    """The colours now, in this theme and accent. Asked for thousands of
    times while a long list is built, so nothing is worked out twice.

    The accent CDUMM comes with stands for "none picked": each look has its
    own gold instead."""
    global _made
    theme, colour, made, _n = _made
    if theme is not _config.theme or colour is not _config.themeColor.value:
        theme, colour = _config.theme, _config.themeColor.value
        name = colour.name()
        now = isDarkTheme(), T.Palette(
            isDarkTheme(), "" if name.lower() == DEFAULT_ACCENT.lower()
            else name).c
        if now not in _sets:
            _sets.append(now)
            for what, value in now[1].items():
                _names.setdefault(value, what)
        at = _sets.index(now)
        made = _sets[at][1]
        _made = theme, colour, made, at
    return made


def dark() -> dict[str, str]:
    """The colours of the dark theme, for what is dark in both."""
    return c() if isDarkTheme() else _dark(c() and _made[1].name())


@lru_cache(maxsize=16)
def _dark(accent: str) -> dict[str, str]:
    return T.Palette(True, "" if accent.lower() == DEFAULT_ACCENT.lower()
                     else accent).c


def hover(t: dict[str, str] | None = None):
    """What lies over a line of a list under the mouse."""
    from PySide6.QtGui import QColor
    out = QColor((t or c())["text"])
    out.setAlpha(18)
    return out


def corner(classic: float) -> float:
    """How round a painted corner is."""
    return min(classic, T.RADIUS) if on() else classic


def number() -> int:
    """The number of the colours now, for :func:`colours_of`."""
    c()
    return _made[3]


def was_dark(which: int) -> bool:
    return _sets[which][0]


def names() -> dict[str, str]:
    return _names


def px(what: str) -> int:
    """A size of type, by its name."""
    return T.TYPE[what]


def tone(name: str, classic: str) -> str:
    """The colour ``name`` of the look; ``classic`` is what it was before."""
    return c()[name] if on() else classic


def qss(kind: str, classic: str = "") -> str:
    """The style sheet for a text box, a list ... in the look, or the one
    that the classic look has there."""
    if not on():
        return classic
    from cdumm.gui.look import plain
    return plain.sheet(kind)


def warn(box, error: bool = False):
    """Mark a dialog that asks before something is lost, or says that
    something failed; gives it back."""
    if on() and hasattr(box, "setProperty"):
        box.setProperty("lookTone", "error" if error else "warning")
    return box


def start(which: str = "") -> None:
    global _name
    _name = which or read()
    if not on():
        return
    from cdumm.gui.look import badge, faces, skin
    skin.put_on()
    badge.put_on()
    faces.put_on()
    faces.use_game(None)
    logger.info("look: %s", _name)


def use_game(game_dir) -> None:
    """Write with the fonts of the player's own game. They are kept in memory
    only; where there are none, the system's take their place."""
    if on():
        from cdumm.gui.look import faces
        faces.use_game(game_dir)


def language_changed() -> None:
    """Another language needs other fonts first."""
    if on():
        from cdumm.gui.look import faces
        faces.language_changed()


def text_families() -> list[str]:
    from cdumm.gui.look import faces
    return faces.families()


def too_small(family: str, px: int) -> bool:
    """Whether text of this size needs a clearer font than ``family``, one of
    the game's."""
    if not on() or px >= T.TYPE["row"]:
        return False
    from cdumm.gui.look import faces
    return faces.big_only(family)


def _rtl() -> bool:
    from cdumm.i18n import is_rtl
    return is_rtl()


def dress(win) -> None:
    """What needs the finished main window."""
    if on():
        from cdumm.gui.look import skin
        skin.dress(win)


# ── what the pages ask ─────────────────────────────────────────────────


def at_least(px: int) -> int:
    """Text of ``px``, big enough for the look's font."""
    return max(px + 1, T.SMALLEST) if on() else px


def badge_qss(colours: dict[str, str]) -> str:
    """A badge from CDUMM's {bg, text, border}; ``recolour`` does the rest."""
    # without its box, a white text takes the colour of the box
    return _badge_qss(colours["bg" if colours["text"].upper() == "#FFFFFF"
                              else "text"])


@lru_cache(maxsize=256)
def _badge_qss(ink: str) -> str:
    return (f"background: transparent; color: {ink};"
            "border: none; padding: 0 0 0 16px;"
            f"font-size: {px('badge')}px;")


def fit_badge(label, width: int, texts=()) -> None:
    """At least ``width``, and enough for each of ``texts``, so that a column
    stays a column in a long language."""
    if on():
        from qfluentwidgets import fontFamilies
        label.setMinimumWidth(max(width, _wide(
            (*texts, label.text()), *fontFamilies())))
        label.setMaximumWidth(16777215)


@lru_cache(maxsize=64)
def _wide(texts: tuple[str, ...], *_fonts: str) -> int:
    from PySide6.QtGui import QFont, QFontMetrics
    from qfluentwidgets import getFont
    room = QFontMetrics(getFont(px("badge"), QFont.Weight.DemiBold))
    return max(map(room.horizontalAdvance, texts)) + 24


def page_colours() -> dict[str, str]:
    """For ``mod_maker_widgets.colours``."""
    t = c()
    r, g, b = T.rgb(t["text"])
    card = f"rgba({', '.join(map(str, T.rgb(t['panel'])))}, 200)"
    return {
        "accent": t["gold"], "accent_hover": T.mix(t["gold"], t["text"], .3),
        "on_accent": t["on_gold"], "text": t["text"], "dim": t["dim"],
        "label": t["label"], "card": card, "line": t["line"],
        "field": t["well"], "well": t["well"], "button": t["panel"],
        "button_hover": t["raised"], "control": t["edge"], "mark": t["warn"],
        "mark_text": t["warn"], "bad": t["bad"], "bad_text": t["bad"],
        "good": t["good"], "dlc": t["label"], "bar": t["rail"],
        "hover": f"rgba({r}, {g}, {b}, {18 if isDarkTheme() else 14})"}


def page_qss() -> str:
    """After the style sheet of the game data and save editor pages."""
    if not on():
        return ""
    t, r = c(), T.RADIUS
    # the same strip as a mod's row: full at the start, gone at the end
    a, b, near = ("1", "0", "right") if _rtl() else ("0", "1", "left")
    ink = ", ".join(map(str, T.rgb(t["slab"])))
    strip = (f"qlineargradient(x1:{a}, y1:0, x2:{b}, y2:0, "
             f"stop:0 {t['slab']}, stop:0.45 {t['slab']}, "
             f"stop:1 rgba({ink}, 60))")
    return f"""
QFrame[mm="card"], QFrame[mm="add"], QFrame[mm="notice"],
QLabel[mm="pic"], QLineEdit[mm="number"], QPushButton[mm],
QPushButton[mm="pill"], QPushButton[mm="pill"]:focus {{
    border-radius: {r}px; }}
QPushButton[mm]:focus {{ border: 1px solid {t['gold']}; padding: 0 12px; }}
QPushButton[mm="step"]:focus {{ padding: 0; }}
QPushButton[mm="pill"]:focus {{ padding: 0 16px; }}
QLabel[mm="dlc"] {{ border: none; padding: 0; }}
QFrame[mm="card"], QFrame[mm="notice"] {{ background: {strip};
    border: none; }}
QFrame[mm="card"][state="changed"] {{ border: none;
    border-{near}: 3px solid {t['warn']}; }}
QFrame[mm="card"][state="bad"] {{ border: none;
    border-{near}: 3px solid {t['bad']}; }}
QPushButton[mm], QPushButton[mm]:hover, QPushButton[mm]:focus {{
    background: transparent; border: none; padding: 0 12px; }}
QPushButton[mm="step"], QPushButton[mm="step"]:focus {{ padding: 0; }}
QPushButton[mm="tab"] {{ font-size: {T.TYPE["row"] + 1}px; }}
QPushButton[mm="pill"], QPushButton[mm="tab"],
QPushButton[mm="pill"]:focus, QPushButton[mm="tab"]:focus {{
    background: transparent;
    border: none; border-bottom: 2px solid {t['line']}; padding: 0 16px; }}
QPushButton[mm="pill"]:hover, QPushButton[mm="tab"]:hover {{
    background: {t['raised']}; }}
QPushButton[mm="pill"]:checked, QPushButton[mm="tab"]:checked,
QPushButton[mm="pill"]:checked:hover, QPushButton[mm="tab"]:checked:hover {{
    background: transparent; color: {t['gold']};
    border-bottom: 2px solid {t['gold']}; }}
"""


def logo(widget, high: int = 72, dark: bool | None = None):
    """The emblem and the name beside it, for the screen of ``widget``."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QPainter, QPixmap

    from cdumm.gui.look import art
    if dark is None:
        dark = isDarkTheme()
    dpr, letters = widget.devicePixelRatioF(), high * .42
    side, gap = high / art.TALL, high * .26
    wide = math.ceil(side + gap + art.lettering_width(letters))
    pm = QPixmap(round(wide * dpr), round(high * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    art.emblem(p, QRectF(0, 0, side, high), rim=dark)
    art.lettering(p, side + gap, (high - letters) / 2, letters,
                  (T.DARK if dark else T.LIGHT)["text"])
    p.end()
    return pm


def paper(win) -> None:
    """The ground of a window of its own, from its ``paintEvent``."""
    if on():
        from PySide6.QtGui import QPainter

        from cdumm.gui.look import paint
        p = QPainter(win)
        paint.ground(p, win.width(), win.height(), c(), isDarkTheme())
        p.end()


def picked_row(p, r, t: dict[str, str] | None = None) -> None:
    from cdumm.gui.look import skin
    skin.picked_row(p, r, t)


def show_focus(win) -> None:
    """Frame what the keyboard is on in a window that opens before the main
    one."""
    if on():
        from cdumm.gui.look import skin
        skin.show_focus(win)


def empty_picture(card, layout) -> None:
    """The picture on a page that has nothing to show yet."""
    if on():
        from cdumm.gui.look import skin
        skin.empty_picture(card, layout)
