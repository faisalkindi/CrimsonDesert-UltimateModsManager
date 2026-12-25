"""Turns the colours written into CDUMM's and qfluentwidgets' style sheets
into the look's.

A bridge: there are over 500 colours in 31 files. Pages that ask for tokens
don't need it, and when all do it can go. It keeps what a colour *means*: a
grey stays as light or dark as it was, blue was the accent, green, red and
orange stay good, bad and warning.
"""
from __future__ import annotations

import colorsys
import re
from functools import lru_cache
from itertools import pairwise

from cdumm.gui.look.tokens import contrast, mix, rgb

_COLOUR = re.compile(
    r"(?:(?<![\w-])"
    r"(?P<name>[\w-]*(?:color|background|border)[\w-]*\s*:\s*[^;:{}#]*?))?"
    r"(?P<c>#[0-9a-fA-F]{8}\b|#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b"
    r"|rgba?\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*(?:,\s*[\d.]+%?\s*)?\)"
    r"|(?<=[\s:])(?:white|black)(?=\s*[;}]))")
_BLOCK = re.compile(r"[^{}]+")
_TEXT = re.compile(r"(?<![\w-])(color\s*:\s*)(#[0-9a-f]{6}\b)", re.IGNORECASE)
_FILL = re.compile(r"(?<![\w-])(background(?:-color)?\s*:\s*)(#[0-9a-f]{6}\b)",
                   re.IGNORECASE)
_RADIUS = re.compile(r"(border(?:-[a-z]+){0,2}-radius\s*:\s*)([\d.]+)(px)")

#: how light a grey was -> what it is now
_DARK_RAMP = ((0.0, "well"), (.10, "ground"), (.16, "panel"), (.23, "raised"),
              (.36, "line"), (.50, "edge"), (.62, "dim"), (.84, "label"),
              (1.0, "text"))
_LIGHT_RAMP = ((0.0, "text"), (.28, "label"), (.48, "dim"), (.62, "edge"),
               (.86, "line"), (.94, "panel"), (1.0, "raised"))


def _split(text: str) -> tuple[str, str] | None:
    """A colour as (#rrggbb, its opacity as written)."""
    t = text.strip().lower()
    if t in ("white", "black"):
        return ("#ffffff" if t == "white" else "#000000"), ""
    if t.startswith("#"):
        if len(t) == 4:
            return "#" + "".join(ch * 2 for ch in t[1:]), ""
        if len(t) == 9:                     # Qt writes the opacity first
            return "#" + t[3:], str(int(t[1:3], 16))
        return t, ""
    parts = [p.strip() for p in t[t.index("(") + 1:-1].split(",")]
    try:
        r, g, b = (min(255, round(float(p))) for p in parts[:3])
    except ValueError:
        return None
    return f"#{r:02x}{g:02x}{b:02x}", parts[3] if len(parts) > 3 else ""


def _grey(light: float, c: dict[str, str], dark: bool) -> str:
    ramp = _DARK_RAMP if dark else _LIGHT_RAMP
    for (a, x), (b, y) in pairwise(ramp):
        if light <= b:
            return mix(c[x], c[y], (light - a) / (b - a))
    return c[ramp[-1][1]]


def recolour_one(colour: str, name: str, c: dict[str, str], dark: bool,
                 sign: bool = False) -> str:
    """One #rrggbb, where ``name`` is the property it is for. ``sign``: it
    fills something without text, a dot or a bar."""
    h, light, s = colorsys.rgb_to_hls(*(v / 255 for v in rgb(colour)))
    h, chroma = h * 360, s * (1 - abs(2 * light - 1))
    fill = "background" in name
    blue = 175 <= h <= 262
    if chroma < .10 or (blue and chroma < .22):
        out = _grey(light, c, dark)
        if not fill and "border" not in name and "color" in name:
            # a text's grey says how loud it is, and nothing is too quiet
            far = light if dark else 1 - light
            out = c["text"] if far > .85 else c["label"] if far > .66 else (
                c["dim"] if far > .25 else c["on_gold"])
        return out
    tone = ("gold" if blue else "good" if 75 <= h < 175 else
            "warn" if 14 <= h < 75 else "info" if 262 < h < 325 else "bad")
    if not fill:
        return mix(c[tone], c["panel"], .45) if "border" in name else c[tone]
    if light < .27 if dark else light > .8:       # a tint of the ground
        return mix(c["panel"], c[tone], .13)
    if sign or dark and light > .62:               # had dark text on it
        return c[tone]
    return c[f"{tone}_deep"]


def _legible(block: str, c: dict[str, str]) -> str:
    """The declarations of one rule: a text on a fill that it can't be read
    on gets the light or the dark ink."""
    text, fill = _TEXT.search(block), _FILL.search(block)
    if not text or not fill or contrast(text[2], fill[2]) >= 4.5:
        return block
    ink = max((c["text"], c["on_gold"], c["bone_text"]),
              key=lambda t: contrast(t, fill[2]))
    return block[:text.start(2)] + ink + block[text.end(2):]


def recolour(qss: str, c: dict[str, str], dark: bool, radius: int,
             names: dict[str, str] | None = None) -> str:
    """``qss`` in the colours ``c``. ``dark`` is the theme it was written
    for. ``names`` has the look's own colours, also those of the other theme
    and of earlier accents: one of them becomes what has its name now."""
    return _recolour(qss, tuple(c.items()), dark, radius, _Names(
        names or {v: k for k, v in reversed(c.items())}))


class _Names(dict):
    """Colours and their names. It only ever grows, so its size tells one
    from another for the cache."""

    def __hash__(self) -> int:
        return len(self)


@lru_cache(maxsize=2048)
def _recolour(qss: str, colours: tuple[tuple[str, str], ...], dark: bool,
              radius: int, names: _Names) -> str:
    c = dict(colours)
    sign = not _TEXT.search(qss) and "{" not in qss

    def one(m: re.Match) -> str:
        got = _split(m["c"])
        if got is None:
            return m[0]
        new = c[names[got[0]]] if got[0] in names else recolour_one(
            got[0], (m["name"] or "").lower(), c, dark, sign)
        if got[1]:
            new = f"rgba({', '.join(map(str, rgb(new)))}, {got[1]})"
        return (m["name"] or "") + new
    out = _BLOCK.sub(lambda m: _legible(m[0], c), _COLOUR.sub(one, qss))
    return _RADIUS.sub(
        lambda m: f"{m[1]}{min(float(m[2]), radius):g}{m[3]}", out)
