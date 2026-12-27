"""The numbers of CDUMM's own look: colours, type, spacing, lines, motion.

``game`` follows the way the game's menus are built: ink slabs without boxes,
one serif, lines that fade, a ring on a line for what is picked, dialogs as a
band over the page. ``classic`` is CDUMM as it was, and nothing of this
package runs.

Every text colour is at least 4.5:1 on every surface it is used on;
``tests/test_look.py`` holds that.
"""
from __future__ import annotations

from dataclasses import dataclass, field

CLASSIC, GAME = "classic", "game"
#: the first is what CDUMM looks like when nobody chose
LOOKS = (CLASSIC, GAME)

#: ground: behind it all, rail: the bar at the side, panel: a card or slab,
#: raised: a button or the hovered slab, well: a field, line: what divides,
#: edge: around what can be used (3:1), then the texts, then the tones.
DARK = {
    "ground": "#151618", "rail": "#0d0e10", "panel": "#262628",
    "raised": "#343437", "well": "#0a0a0c", "line": "#403f43",
    "edge": "#87847e", "text": "#f5efe6", "label": "#d8cfc2",
    "dim": "#aca59a", "gold": "#f2cb8b", "on_gold": "#1b1611",
    "good": "#83cfa0", "warn": "#ff9f4a", "bad": "#ff8d95",
    "info": "#a9c3d9", "gold_deep": "#6b4f1c", "good_deep": "#24573b",
    "warn_deep": "#7d4210", "bad_deep": "#8b2a3a", "info_deep": "#3b5469",
    "bone": "#e6dccb", "bone_text": "#211c16", "shade": "#010000",
}
LIGHT = {
    "ground": "#e9e1d1", "rail": "#dcd2bf", "panel": "#f5efe3",
    "raised": "#fffaf0", "well": "#fffdf8", "line": "#c9bca6",
    "edge": "#7f725f", "text": "#241f18", "label": "#3f372c",
    "dim": "#5a5042", "gold": "#6d5208", "on_gold": "#fff8ea",
    "good": "#1c5a38", "warn": "#97390a", "bad": "#8c1536",
    "info": "#2f5069", "gold_deep": "#6b4f1c", "good_deep": "#24573b",
    "warn_deep": "#7d4210", "bad_deep": "#8b2a3a", "info_deep": "#3b5469",
    "bone": "#342c22", "bone_text": "#f8f1e4", "shade": "#2a2116",
}
#: what a state's colour becomes when the user's accent looks too much like it
_INSTEAD = {
    True: {"good": "#6fd3dc", "warn": "#ece06a", "bad": "#f58ad0",
           "info": "#c9b6f2"},
    False: {"good": "#12585f", "warn": "#5c5600", "bad": "#8a1173",
            "info": "#57408f"},
}
SURFACES = ("ground", "rail", "panel", "raised", "well")
TEXTS = ("text", "label", "dim", "gold", "good", "warn", "bad", "info")


#: corners of buttons, fields and cards; the smallest text; above and below a
#: mod's name; the line around what has the keyboard: all in pixels
RADIUS, SMALLEST, ROW_PAD, FOCUS = 2, 13, 9, 2
#: milliseconds: hover, and what opens or moves
QUICK, SLOW = 120, 200
#: type, in pixels: a page's title, a dialog's, a group's, the title over an
#: empty page, a row, what is said about it, a badge
TYPE = {"page": 28, "dialog": 26, "group": 22, "empty": 34, "row": 16,
        "about": 14, "badge": 14}
#: every distance is one of these
SPACE = (4, 8, 12, 18, 24, 36)


# ── contrast ───────────────────────────────────────────────────────────


def rgb(colour: str) -> tuple[int, int, int]:
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _luminance(colour: str) -> float:
    parts = [v / 255 for v in rgb(colour)]
    r, g, b = (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
               for v in parts)
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def _lab(colour: str) -> tuple[float, float, float]:
    r, g, b = ((v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
               for v in (x / 255 for x in rgb(colour)))
    x, y, z = ((v ** (1 / 3) if v > .008856 else 7.787 * v + 16 / 116)
               for v in ((.4124 * r + .3576 * g + .1805 * b) / .9505,
                         .2126 * r + .7152 * g + .0722 * b,
                         (.0193 * r + .1192 * g + .9505 * b) / 1.089))
    return 116 * y - 16, 500 * (x - y), 200 * (y - z)


def apart(a: str, b: str) -> float:
    """How different two colours look; below 20 they are easily mixed up."""
    return sum((x - y) ** 2
               for x, y in zip(_lab(a), _lab(b), strict=True)) ** .5


def mix(a: str, b: str, share: float) -> str:
    """``a`` with ``share`` of ``b`` in it."""
    return "#" + "".join(f"{round(x + (y - x) * share):02x}"
                         for x, y in zip(rgb(a), rgb(b), strict=True))


def readable(colour: str, on: tuple[str, ...], towards: str,
             least: float = 4.5) -> str:
    """``colour``, moved towards ``towards`` as little as it needs to be read
    on all of ``on``."""
    for i in range(21):
        out = mix(colour, towards, i / 20)
        if all(contrast(out, s) >= least for s in on):
            return out
    return towards


@dataclass
class Palette:
    """The colours at work: theme, and the user's accent in place of gold."""

    dark: bool
    accent: str = ""
    c: dict[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.c = dict(DARK if self.dark else LIGHT)
        if self.accent:
            on = tuple(self.c[s] for s in SURFACES)
            gold = readable(self.accent, on, self.c["text"])
            # one step beside any colour a page has written down: picking
            # the green of "installed" must not make that text the accent
            gold = f"{gold[:5]}{int(gold[5:], 16) ^ 1:02x}"
            self.c["gold"] = gold
            self.c["on_gold"] = max(("#16130f", "#fffefb"),
                                    key=lambda t: contrast(t, gold))
            self.c["gold_deep"] = readable(self.accent, (DARK["text"],),
                                           "#000000")
            for tone, other in _INSTEAD[self.dark].items():
                if apart(gold, self.c[tone]) < min(32, apart(gold, other)):
                    self.c[tone] = other
        # a row: picked, and the page one is on
        self.c["slab"] = self.c["panel" if self.dark else "rail"]
        # as much of the accent as leaves every text on it readable
        tint = .18
        while True:
            self.c["picked"] = mix(self.c["panel" if self.dark else "raised"],
                                   self.c["gold"], tint)
            if tint < .02 or min(contrast(self.c[t], self.c["picked"])
                                 for t in TEXTS) >= 4.8:
                break
            tint -= .01
        for tint in (.16, .12, .08, .05, .03, 0):
            self.c["here"] = mix(self.c["rail"], self.c["gold"], tint)
            if contrast(self.c["gold"], self.c["here"]) >= 4.5:
                break
        # hovered and pressed, as far as the text on it stays readable
        for name, towards, most in (("gold_up", "text", 28),
                                    ("gold_down", "ground", 20)):
            self.c[name] = next(
                shade for share in range(most, -1, -2) if contrast(
                    shade := mix(self.c["gold"], self.c[towards],
                                 share / 100), self.c["on_gold"]) >= 4.5)
