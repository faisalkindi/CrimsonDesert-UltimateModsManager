"""The Save Editor's parts that copy the game's own screens: the skill tree,
the map, the people and the Journal.

They are dark in both themes, so they get the colours of the dark theme, and
from ``skin`` the same buttons, tabs, fields and bars as the page around
them. What only the game has (a branch's colour, the map's pins) stays as it
is. Those files are left alone: their names for colours are filled in here.
"""
from __future__ import annotations

import re
import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets.components.dialog_box.mask_dialog_base import (
    MaskDialogBase,
)

from cdumm.gui import look
from cdumm.gui.look import tokens as T

_FILES = ("skill_tree_view", "people_view", "people_canvas", "quest_view",
          "quest_tree_view", "journal_view", "journal_board",
          "world_map_view", "world_map_canvas")
MODULES = {f"cdumm.gui.pages.{name}" for name in _FILES}
#: what the files call a colour -> its name in the look
_MEANS = {"DARK": "ground", "TEXT": "text", "DIM": "dim", "GOLD": "gold",
          "BLOCKED": "bad", "GREEN": "good", "_BAR": "gold"}
#: the colours in their style sheets
_SHEET = {
    "#121316": "ground", "#3a3b40": "line", "#7d7a77": "dim",
    "#1b1c20": "well", "#232428": "panel",
    "#18191c": "ground", "#26272b": "raised", "#2c2d31": "line",
    "#3a3a3c": "line", "#4a4b50": "line", "#5e5e5e": "edge",
    "#f6f0f0": "text", "#acacac": "dim", "#ffd292": "gold",
    "#ffb305": "gold", "#ff9b8f": "bad", "#9ed27a": "good",
    "#8a8683": "label", "#a19c98": "label", "#77726f": "dim",
    "#55524f": "dim", "#b48f58": "gold", "#3a3226": "picked",
    "#4a3f2e": "picked", "#6b4c16": "gold_deep"}
_HEX = re.compile(r"#[0-9a-f]{6}\b")
#: the game's own for what is chosen; an accent of the user's replaces it
_PICKED = "#ffb305"


def inside(w: QWidget | None) -> bool:
    """Whether ``w`` is a part of one of these screens. What they ask is
    asked in a dialog like any other."""
    found = False
    while w is not None and not w.isWindow():
        if isinstance(w, MaskDialogBase):
            return False
        found = found or type(w).__module__ in MODULES
        w = w.parentWidget()
    return found


def colours_for(w: QWidget) -> dict[str, str]:
    return look.dark() if inside(w) else look.c()


def fit() -> None:
    """Fill in the colours: once the Save Editor's page is loaded, and for
    another accent. Until then there is nothing to do, and nothing is
    loaded for it."""
    files = [sys.modules[name] for name in MODULES if name in sys.modules]
    if len(files) < len(MODULES):       # they take each other's colours
        return
    t = look.dark()
    chosen = _PICKED if t["gold"] == T.DARK["gold"] else t["gold_up"]
    for file in files:
        for what, means in _MEANS.items():
            if hasattr(file, what):
                setattr(file, what, t[means])
        if hasattr(file, "PICKED"):
            file.PICKED = chosen
    from cdumm.gui.pages import people_canvas, quest_tree_view
    q, ties = quest_tree_view, people_canvas.STYLES
    q._COLOURS.update({q.DONE: t["good"], q.NOW: t["gold"],
                       q.UNMET: t["dim"], q.ENDS: t["info"],
                       q.STARTS_ANEW: t["warn"]})
    for kind, means in ((people_canvas.L.FAMILY, "gold"),
                        (people_canvas.L.FRIEND, "good"),
                        (people_canvas.L.RIVAL, "bad")):
        # a frozen one, and other files hold the same
        object.__setattr__(ties[kind], "colour", t[means])
    for w in QApplication.allWidgets() if QApplication.instance() else ():
        if type(w).__module__ in MODULES:
            if hasattr(w, "_sprites"):
                w._sprites.clear()
            w.update()


def sheet(w: QWidget, qss: str) -> str:
    """A style sheet of theirs in the look, with the look's own rules."""
    t = look.dark()
    out = _HEX.sub(lambda m: t[_SHEET[m[0]]] if m[0] in _SHEET else m[0], qss)
    v, r = type(w).__name__, T.RADIUS
    if f"{v} QPushButton" not in qss:
        return out
    off = T.mix(t["dim"], t["ground"], .3)
    b = f"{v} QPushButton"
    more = f"""
{b}, {b}:hover, {b}:focus, {b}:disabled {{ background: transparent;
    border: none; color: {t['text']}; }}
{b}:disabled {{ color: {off}; }}
{b}[part="main"], {b}[part="main"]:hover, {b}[part="main"]:focus {{
    background: transparent; border: none; color: {t['bone_text']}; }}
{b}[part="main"]:disabled {{ background: transparent; border: none;
    color: {off}; }}
{b}[part="chip"], {b}[part="chip"]:hover, {b}[part="chip"]:focus {{
    background: transparent; border: none; color: {t['text']}; }}
{b}[part="chip"]:checked {{ background: transparent; border: none;
    color: {t['gold']}; }}
{b}[part="tab"]:focus {{ background: transparent; border: none;
    border-bottom: 2px solid transparent; }}
{b}[part="tab"]:checked {{ color: {t['gold']};
    border-bottom: 2px solid {t['gold']}; }}
{b}[part="tab"]:disabled {{ color: {off}; }}
{b}[part="flat"]:focus, {b}[part="link"]:focus {{
    border: 1px solid transparent; color: {t['gold']}; }}
{v} QLineEdit, {v} QLineEdit:focus {{ background: {t['well']};
    border: none; border-bottom: 1px solid {t['edge']};
    border-radius: {r}px; }}
{v} QLineEdit:hover {{ background: {t['raised']}; }}
{v} QLineEdit:focus {{ border-bottom: 1px solid {t['gold']}; }}
#peopleBox, #peopleNote, #journalBox, #mapNote {{
    background: {t['panel']}; border: none; }}
{v} QListView QScrollBar::handle:vertical {{ background: {t['edge']};
    border-radius: 0; margin: 0 3px; }}
"""
    return out + more


def tick(p: QPainter, box: QRectF, w: QWidget, on: bool,
         one: bool = False) -> None:
    """The ring of a choice, and the tick that leaves it. Where ``one`` of a
    few is chosen there is a dot, and a small ring in the others."""
    from cdumm.gui.look import plain
    t = colours_for(w)
    p.save()
    plain.ring(p, box, w, on, t)
    if one:                                  # an empty one is no box to tick
        p.setPen(Qt.PenStyle.NoPen if on else QColor(t["edge"]))
        p.setBrush(QColor(t["gold"]) if on else Qt.BrushStyle.NoBrush)
        p.drawEllipse(box.center(), box.width() * .24, box.width() * .24)
    elif on:
        plain.tick(p, box, t["gold"], False)
    p.restore()


def row(p: QPainter, at: QRectF, chosen: bool) -> None:
    """The ground of a line in a list that is chosen or under the mouse."""
    t = look.dark()
    if chosen:
        look.picked_row(p, at, t)
    else:
        p.fillRect(at, look.hover(t))
