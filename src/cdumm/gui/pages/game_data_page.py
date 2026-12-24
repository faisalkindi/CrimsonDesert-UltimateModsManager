"""Game Data page — make a mod, or build + browse a searchable catalog of the
installed game.

"Make a mod" (``mod_maker_view``) changes items, shops and loot drops by
their real names; "Browse files" is the page below.

A tool page over ``cdumm.engine.game_index``: one button builds (or refreshes)
a SQLite index of every archive asset + the keyed game-data tables, on a
background thread. You can choose where the index file is saved, open its
folder, and search the indexed assets in a table right in the app.

Texts come from the translation files (``gamedata.*``). Names out of the game
(paths, tables, fields) and the technical part of an error stay as they are.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, QThread, Signal
from PySide6.QtGui import (QColor, QFont, QImage, QPixmap, QSyntaxHighlighter,
                           QTextCharFormat)
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QHBoxLayout,
                               QHeaderView,
                               QLabel, QScrollArea, QSizePolicy, QSplitter,
                               QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import TableItemDelegate, isDarkTheme

from cdumm import fork_policy
from cdumm.archive.table_ext import (body_path_for, header_path_for,
                                     is_body_path, is_header_path,
                                     strip_table_ext)
from cdumm.engine import game_index
from cdumm.gui.page_texts import PageTexts
from cdumm.gui.pages.tool_page import ToolPageBase
from cdumm.i18n import is_rtl, localize, tr
from cdumm.platform import IS_MACOS, IS_WINDOWS, app_data_dir

logger = logging.getLogger(__name__)


class _GameIndexWorker(QObject):
    """Runs game_index.build_index off the UI thread."""

    progress = Signal(int, str)
    done = Signal(dict)
    error = Signal(str)
    cancelled = Signal()

    def __init__(self, game_dir: str, out_path: str,
                 cancel: threading.Event | None = None) -> None:
        super().__init__()
        self._game_dir = game_dir
        self._out = out_path
        # Set from any thread to stop before the next archive; the old index
        # is kept.
        self._cancel = cancel if cancel is not None else threading.Event()

    def run(self) -> None:
        try:
            total = max(1, len(game_index.archive_dirs(self._game_dir)))
            state = {"i": 0}

            def cb(archive: str, n: int) -> None:
                state["i"] += 1
                pct = min(99, int(state["i"] * 100 / total))
                self.progress.emit(pct, tr("gamedata.indexed_archive",
                                           archive=archive, n=f"{n:,}"))

            stats = game_index.build_index(
                self._game_dir, self._out, progress=cb, cancel=self._cancel)
            self.done.emit(stats)
        except game_index.BuildCancelled:
            self.cancelled.emit()
        except Exception as ex:  # noqa: BLE001 — surface any failure to the UI
            self.error.emit(str(ex))


def _stop_build_thread(cancel: threading.Event, thread: QThread,
                       timeout_ms: int = 60000) -> bool:
    """Stop an index build and wait for its thread to end.

    Qt aborts the whole process when a QThread is destroyed while it still
    runs, and that is what closing CDUMM mid-build did. The build checks
    ``cancel`` between archives, so the wait is one archive at most.
    Returns False if the thread did not end in time.
    """
    cancel.set()
    try:
        if thread.isRunning():
            thread.quit()
            return bool(thread.wait(timeout_ms))
    except RuntimeError:
        pass   # already deleted by Qt: nothing left to stop
    return True


_GRID_ROW_CAP = 500          # max records rendered in the table-preview grid


def _cell(v) -> str:
    """Stringify one field value for a grid cell (bounded)."""
    if v is None:
        return ""
    s = str(v)
    return s if len(s) <= 200 else s[:200] + "…"


#: What the game's files are: (section title, ((extensions, text, a best
#: guess), ...)). The texts are keys.
_FILE_TYPES = (
    ("gamedata.types_data", (
        (".staticinfobody", "gamedata.type_table", False),
        (".staticinfoheader", "gamedata.type_table_index", False),
        (".binarygimmick", "gamedata.type_gimmick", True),
        (".levelinfo / .palevel", "gamedata.type_level", True),
        (".nav", "gamedata.type_nav", True),
        (".paloc", "gamedata.type_text", False),
        (".paschedule / .paschedulepath", "gamedata.type_schedule", True),
        (".pashv", "gamedata.type_shared_values", True),
        (".road / .roadidx / .roadsector", "gamedata.type_road", True),
        (".save", "gamedata.type_save", True))),
    ("gamedata.types_pictures", (
        (".dds / .png / .tga", "gamedata.type_picture", False),
        (".ies", "gamedata.type_light", False),
        (".impostor", "gamedata.type_impostor", True),
        (".material / .mi / .technique", "gamedata.type_material", True),
        (".padxil", "gamedata.type_shader", True),
        (".ttf", "gamedata.type_font", False))),
    ("gamedata.types_models", (
        (".hkx", "gamedata.type_physics", False),
        (".meshinfo", "gamedata.type_mesh_data", True),
        (".pab", "gamedata.type_skeleton", True),
        (".pac", "gamedata.type_character_model", True),
        (".pam / .pamlod", "gamedata.type_object_model", True),
        (".pami / .pac_xml / .app_xml", "gamedata.type_model_settings", True),
        (".prefab / .prefabdata_xml", "gamedata.type_prefab", False),
        (".spline / .spline2d", "gamedata.type_curve", True))),
    ("gamedata.types_animation", (
        (".motionblending", "gamedata.type_blending", True),
        (".paa / .paa_metabin", "gamedata.type_animation", True),
        (".paac / .paatt", "gamedata.type_moves", True),
        (".paproj", "gamedata.type_projectile", True))),
    ("gamedata.types_effects", (
        (".mp4", "gamedata.type_video", False),
        (".pae / .paem / .parg / .seqmt", "gamedata.type_effect", True),
        (".paseq / .paseqc / .pastage", "gamedata.type_cutscene", True))),
    ("gamedata.types_sound", (
        (".bnk", "gamedata.type_sound_bank", False),
        (".pasound", "gamedata.type_sound_list", True),
        (".wem", "gamedata.type_sound", False))),
    ("gamedata.types_screens", (
        (".css / .html / .thtml / .uibinary", "gamedata.type_screen", False),
        (".dat / .txt / .xml", "gamedata.type_other", False))),
)
#: What the preview shows, one line each.
_PREVIEWS = ("gamedata.preview_pictures", "gamedata.preview_sound",
             "gamedata.preview_tables", "gamedata.preview_text",
             "gamedata.preview_names", "gamedata.preview_rest")


def _clear_of_arrow(combo) -> None:
    """Keep a dropdown's text off its arrow, which is always drawn on the
    right: where a right-to-left text starts."""
    from qfluentwidgets import setCustomStyleSheet
    qss = "ComboBox { padding: 5px 31px 6px 31px; }" if is_rtl() else ""
    setCustomStyleSheet(combo, qss, qss)


def file_type_guide() -> str:
    """The help on the game's file types, in the user's language."""
    # a line that starts with an extension is still a right-to-left one
    start = "\u200f" if is_rtl() else ""
    out = [tr("gamedata.types_intro"), "",
           tr("gamedata.types_use_maker", make_a_mod=tr("gamedata.tab_maker"))]
    for title, types in _FILE_TYPES:
        out += ["", f"━━ {tr(title)} ━━"]
        out += [f"{start}{exts} {tr(text)}{' ~' if guess else ''}"
                for exts, text, guess in types]
    out += ["", f"━━ {tr('gamedata.previews')} ━━"]
    out += [f"• {tr(key)}" for key in _PREVIEWS]
    return "\n".join(out)


def maker_help() -> str:
    """How to make a mod, step by step."""
    ui = {"items": tr("maker.kind_items"), "shops": tr("maker.kind_shops"),
          "loot": tr("maker.kind_loot"), "make": tr("maker.make"),
          "show_changes": tr("maker.show_changes"),
          "save_as_file": tr("maker.save_as_file"),
          "mods": tr("maker.mods_tab"), "apply": tr("health_check.apply")}
    steps = (tr("maker.help_find", **ui), tr("maker.help_change", **ui),
             tr("maker.help_list", **ui), tr("maker.help_make", **ui),
             tr("maker.help_apply", **ui))
    return "\n".join((*(f"{i}.  {s}" for i, s in enumerate(steps, 1)), "",
                      tr("maker.help_file", **ui)))


class _ExtHighlighter(QSyntaxHighlighter):
    """Colour the file-type tokens (.dds, .pabgb, .pac_xml, ...) in the
    file type help so each entry reads as a scannable line rather
    than one wall of grey text. The colour tracks the theme accent and
    updates live when the accent picker changes (same bus as the buttons)."""

    _RX = re.compile(r"\.[A-Za-z][A-Za-z0-9_]+")

    def __init__(self, document) -> None:
        super().__init__(document)
        self._fmt = QTextCharFormat()
        self._fmt.setFontWeight(QFont.Weight.Bold)
        self._apply_accent()
        try:   # the accent module ships in a separate PR; degrade if absent
            from cdumm.gui import accent
            accent.bus().changed.connect(self._on_accent)
        except Exception:
            pass

    def _apply_accent(self) -> None:
        try:
            from cdumm.gui import accent
            self._fmt.setForeground(accent.current_accent())
        except Exception:   # no accent module in this build -> brand blue
            self._fmt.setForeground(QColor("#2878D0"))

    def _on_accent(self) -> None:
        self._apply_accent()
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        for m in self._RX.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self._fmt)


def _human_size(n) -> str:
    """Bytes -> a short human string (e.g. ``512 B``, ``763 KB``, ``4.8 MB``)."""
    size = float(int(n))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.0f} {unit}" if size >= 100 else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{int(n)} B"


# Broad file-type category -> colour, so the Type column reads at a glance
# (audio vs texture vs table ...). Extensions not listed stay the default.
_CAT_COLOUR = {
    "table": "#5AD19A", "visual": "#4FA3FF", "anim": "#E0A85E",
    "audio": "#B98BE0", "video": "#E06A8B", "world": "#4FC9C9", "text": "#9AA0A6",
}
_EXT_CAT = {
    ".pabgb": "table", ".pabgh": "table",
    ".staticinfobody": "table", ".staticinfoheader": "table",
    ".wem": "audio", ".bnk": "audio", ".pasound": "audio",
    ".mp4": "video",
    ".dds": "visual", ".png": "visual", ".padxil": "visual", ".material": "visual",
    ".technique": "visual", ".mi": "visual", ".pamt": "visual", ".pami": "visual",
    ".pam": "visual", ".pamlod": "visual", ".pampg": "visual", ".meshinfo": "visual",
    ".prefab": "visual", ".prefabdata_xml": "visual", ".spline": "visual",
    ".spline2d": "visual", ".ies": "visual", ".ttf": "visual", ".impostor": "visual",
    ".paa": "anim", ".paa_metabin": "anim", ".paac": "anim", ".paatt": "anim",
    ".hkx": "anim", ".motionblending": "anim",
    ".pae": "world", ".paseq": "world", ".paseqc": "world", ".pastage": "world",
    ".paproj": "world", ".palevel": "world", ".levelinfo": "world", ".road": "world",
    ".roadsector": "world", ".roadidx": "world", ".paschedule": "world",
    ".paschedulepath": "world", ".binarygimmick": "world", ".pat": "world",
    ".pbd": "world", ".uianiminit": "world",
    ".pac": "visual", ".xml": "text", ".pac_xml": "text", ".app_xml": "text",
    ".html": "text", ".css": "text", ".thtml": "text", ".txt": "text",
    ".dat": "text", ".binarystring": "text", ".paloc": "text",
}


def _type_colour(ext: str) -> "str | None":
    """Hex colour for a file-type's category, or None if uncategorised."""
    return _CAT_COLOUR.get(_EXT_CAT.get((ext or "").lower()))


def _split_path(path: str) -> "tuple[str, str]":
    """Return ``(folder, name)`` from a game asset path (handles / and \\)."""
    sep = max(path.rfind("/"), path.rfind("\\"))
    return (path[:sep], path[sep + 1:]) if sep >= 0 else ("", path)


class _NumericItem(QTableWidgetItem):
    """Table cell that SORTS by a numeric key while DISPLAYING formatted text,
    so the Size column sorts by real byte count (not by its "763 KB" text)."""

    def __init__(self, text: str, value: float) -> None:
        super().__init__(text)
        self._value = value

    def __lt__(self, other) -> bool:
        if isinstance(other, _NumericItem):
            return self._value < other._value
        return super().__lt__(other)


class _ZebraDelegate(TableItemDelegate):
    """Stronger alternating-row shading. qfluentwidgets' stock alternate band
    is alpha 5/255 (near-invisible); pre-fill odd, non-selected rows with a
    firmer translucent band, then let the base delegate paint hover / selection
    / content on top. Keyed on the VISUAL row so it survives sorting, and it
    skips selected rows so the selection highlight still shows."""

    def paint(self, painter, option, index):  # noqa: N802
        if (index.row() % 2) and index.row() not in self.selectedRows:
            painter.save()
            _c = 255 if isDarkTheme() else 0
            painter.fillRect(option.rect, QColor(_c, _c, _c, 16))
            painter.restore()
        super().paint(painter, option, index)


# The Name cell's index rowid. One path can be indexed once per archive that
# carries it, so the path alone can't say which row was clicked.
_ROWID_ROLE = int(Qt.ItemDataRole.UserRole) + 1


def _build_row_items(r) -> list:
    """Build the five cells for one search result: Name (full path stashed in
    UserRole and the index rowid in _ROWID_ROLE, for selection) - Folder
    (dimmed) - Archive - Type (category-coloured) - Size (human text, numeric
    sort key, right-aligned, exact bytes in the tooltip)."""
    path = str(r["path"])
    folder, name = _split_path(path)
    ext = str(r["ext"])
    size = int(r["orig_size"])

    name_item = QTableWidgetItem(name)
    name_item.setData(Qt.ItemDataRole.UserRole, path)
    if r.get("rowid") is not None:
        name_item.setData(_ROWID_ROLE, int(r["rowid"]))
    name_item.setToolTip(path)

    folder_item = QTableWidgetItem(folder)
    folder_item.setForeground(QColor("#9AA0A6"))
    folder_item.setToolTip(path)

    archive_item = QTableWidgetItem(str(r["archive"]))

    type_item = QTableWidgetItem(ext)
    type_item.setToolTip(ext)
    _tc = _type_colour(ext)
    if _tc:
        # Colour only — do NOT override the item font. A standalone item's
        # font() is the default (not the table's 15px), so bolding it here
        # rendered Type larger/heavier than every other column.
        type_item.setForeground(QColor(_tc))

    size_item = _NumericItem(_human_size(size), size)
    size_item.setTextAlignment(
        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    size_item.setToolTip(tr("gamedata.bytes", n=f"{size:,}"))

    return [name_item, folder_item, archive_item, type_item, size_item]


#: What a cell says when CDUMM doesn't show its value, and the column of
#: places on the map. Code looks for these, so they are English here whatever
#: the language; ``_show_grid`` puts the user's own words on screen.
UNVERIFIED = "(unverified)"
WORLD_POS = "world pos (X, Y, Z)"
#: On a grid cell: it is one of the UNVERIFIED ones.
_UNVERIFIED_ROLE = int(Qt.ItemDataRole.UserRole) + 2


def _shape_records(records: dict, schema, positions: dict | None = None
                   ) -> tuple[list, list, int, float]:
    """Turn parse_records output into (columns, rows, total, health).

    Columns are ``_key`` + ``_name`` + the schema's field names in order;
    rows are stringified and capped to the first ``_GRID_ROW_CAP`` by key.
    ``health`` is the fraction of schema-field columns whose sampled values
    look unusable — constant, all-zero/None, or simply mirroring the key —
    i.e. a signal that CDUMM's patch-oriented parser mis-read this table's
    fields (its job is diffing, not a clean human dump).
    """
    field_names = [f.name for f in schema.fields] if schema else []
    # _key and _name are shown as their own leading columns; several tables
    # (e.g. sequencerspawninfo) also list _key/_name among their schema
    # fields, which would render a redundant duplicate column — drop those.
    field_names = [f for f in field_names if f not in ("_key", "_name")]
    # Verified-only gate: for a hand-curated table, only fields the author
    # validated against real record data are shown decoded; the rest render
    # `(unverified)` so a guessed byte never masquerades as fact.
    verified = getattr(schema, "verified_fields", None) if schema else None

    # Mask fields the decoder can't trust. A field is an "unknown-width
    # placeholder" when it has no struct format, no walker type descriptor, and
    # isn't a CString — i.e. an upstream `direct_15B` / `reader_*` / complex
    # field whose real size is unknown. The decoder reads it left-to-right, so
    # the FIRST such field (wrong width) misaligns every field after it too.
    # Show fields up to that point; render it and everything after
    # `(unverified)` rather than present misleading bytes. (Tables with a
    # hand-built override have real type descriptors, so nothing trips this.)
    masked = set()
    if schema:
        hit = False
        for f in schema.fields:
            if f.name in ("_key", "_name"):
                continue          # metadata from the index/header, always shown
            if not hit and hasattr(f, "field_type") and (
                    not getattr(f, "struct_fmt", None)
                    and not getattr(f, "type_descriptor", None)
                    and f.field_type != "CString"):
                hit = True
            if hit:
                masked.add(f.name)

    def _fieldval(k, c):
        if (verified is not None and c not in verified) or c in masked:
            return UNVERIFIED
        return _cell(records[k].get(c))

    pos_col = WORLD_POS
    cols = ["_key", "_name"] + ([pos_col] if positions else []) + field_names
    keys = sorted(records)[:_GRID_ROW_CAP]

    def _posval(k):
        p = positions.get(k) if positions else None
        return f"{p[0]:.1f}, {p[1]:.1f}, {p[2]:.1f}" if p else ""

    rows = []
    for k in keys:
        row = [_cell(records[k].get("_key")), _cell(records[k].get("_name"))]
        if positions:
            row.append(_posval(k))
        row += [_fieldval(k, c) for c in field_names]
        rows.append(row)

    suspect = 0
    # Unverified fields are intentionally not decoded — exclude them from the
    # health score so a curated table isn't penalised for hiding guesses.
    scored_fields = [f for f in field_names
                     if (verified is None or f in verified) and f not in masked]
    sample = keys[:60]
    for fn in scored_fields:
        vals = [records[k].get(fn) for k in sample]
        sv = [str(v) for v in vals]
        const = len(set(sv)) == 1
        zero = all(s in ("", "None") or set(s) <= set("0") for s in sv)
        seq = False
        try:
            iv = [int(v) for v in vals]
            seq = len(iv) > 2 and all(
                (iv[i] - iv[0]) == (sample[i] - sample[0])
                for i in range(len(iv)))
        except (TypeError, ValueError):
            pass
        if const or zero or seq:
            suspect += 1
    health = (suspect / len(scored_fields)) if scored_fields else 0.0
    return cols, rows, len(records), health


def _grid_schema(table: str, body: bytes, header: bytes) -> tuple:
    """``(schema, no_204_layout)``: what the grid shapes, gates and edits with.

    When a shipped build layout fits these bytes (game 2.04 or 2.06), that layout,
    the one ``parse_records_display`` decoded the rows with. Otherwise
    ``get_schema(table)``, as before. On 2.04 bytes no layout fits, that is
    the pre-2.04 schema, whose verified fields sit at pre-2.04 offsets:
    read that way, 2.04 WantedInfo's price came out 256 times too high and
    still verified and editable. So a table that reads name first and has
    no fitting layout keeps the pre-2.04 columns, none of them verified,
    and ``no_204_layout`` is True. A table framed the game 2.06 way
    (``build_layouts.reads_key_ordinal``) with no fitting layout is shown
    the same way, for the same reason.
    """
    import dataclasses

    from cdumm.engine.schema_verify import schema_for_table
    from cdumm.semantic import build_layouts
    from cdumm.semantic import parser as sem
    schema = schema_for_table(table, body, header)
    if schema is not None and schema.build is not None:
        return schema, False
    schema = sem.get_schema(table)
    if schema is None or not (
            build_layouts.reads_name_first(table, body, header)
            or build_layouts.reads_key_ordinal(table, body, header)):
        return schema, False
    return dataclasses.replace(schema, verified_fields=frozenset()), True


_KEY_ORDINAL_CACHE: dict[tuple[str, bytes, bytes], bool] = {}
_KEY_ORDINAL_CACHE_LOCK = threading.Lock()
_KEY_ORDINAL_CACHE_MAX = 256


def _cached_reads_key_ordinal(table: str, body: bytes, header: bytes) -> bool:
    """Cached wrapper around ``build_layouts.reads_key_ordinal``.

    Avoids re-parsing the full ``.pabgh`` index on every table click in the
    Game Data browser while staying exact if the table's bytes change.
    """
    import hashlib
    from cdumm.semantic import build_layouts

    ck = (
        table.lower(),
        hashlib.sha256(header).digest(),
        hashlib.sha256(body).digest(),
    )
    with _KEY_ORDINAL_CACHE_LOCK:
        hit = _KEY_ORDINAL_CACHE.get(ck)
    if hit is not None:
        return hit
    result = bool(build_layouts.reads_key_ordinal(table, body, header))
    with _KEY_ORDINAL_CACHE_LOCK:
        if len(_KEY_ORDINAL_CACHE) >= _KEY_ORDINAL_CACHE_MAX:
            _KEY_ORDINAL_CACHE.clear()
        _KEY_ORDINAL_CACHE[ck] = result
    return result


def _build_layout_note(build: str, key_ordinal: bool | None,
                       values_shown: bool = False) -> str:
    """The grid's note for rows decoded with ``build``'s layout.

    ``key_ordinal`` says the bytes are framed the game 2.06 way. A
    name-first build's layout reaches 2.06 bytes only by tiling, when no
    2.06 layout fits them (``build_layouts.schema_for_bytes``), so the
    note says so instead of calling the layout the build's own.
    ``values_shown``: the table codec decoded every row shown, and the
    grid shows those values read-only instead of ``(unverified)``.
    """
    from cdumm.semantic import build_layouts
    from cdumm.semantic.record_header import KEY_ORDINAL
    values = tr("gamedata.values_shown") if values_shown else \
        tr("gamedata.values_unverified", unverified=tr("gamedata.unverified"))
    framing = build_layouts.framing_of(build)
    if key_ordinal and framing != KEY_ORDINAL:
        return "\n⚠ " + tr("gamedata.layout_tiled", build=build,
                            values=values)
    return "\n" + tr("gamedata.layout_derived" if framing == KEY_ORDINAL
                     else "gamedata.layout_read", build=build, values=values)


def _layout_source_note(res: dict) -> str:
    """The grid's note on where a table's columns come from, for one
    ``_PreviewWorker`` result: the build layout that decoded the rows
    (``_build_layout_note``, told by the worker whether the bytes are
    framed the game 2.06 way), or why the pre-2.04 layout is shown with
    nothing verified. ``""`` when neither applies."""
    build = getattr(res.get("schema"), "build", None)
    if build:
        return _build_layout_note(build, res.get("key_ordinal"))
    if res.get("framing_206"):
        return "\n⚠ " + tr("gamedata.no_current_layout")
    if res.get("no_204_layout"):
        return "\n⚠ " + tr("gamedata.no_older_layout")
    return ""


#: Where a grid shows decoded values that can be read but not edited (key).
_READ_ONLY_TIP = "gamedata.read_only_tip"


def _plain(v):
    """``v`` with every bytes value turned into text, for a grid cell."""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return v


def _node_value(n):
    """A codec node as plain Python for a grid cell: a string as text,
    raw bytes as hex (as the older decoder shows them), a struct as a
    dict and a list as a list."""
    from cdumm.engine import table_codec_206 as codec
    if n.children is None:
        if n.kind == codec.CSTRING:
            return n.text
        v = n.value
        return v.hex() if isinstance(v, (bytes, bytearray)) else v
    if n.kind in (codec.LIST, codec.ARRAY):
        return [_node_value(c) for c in n.children]
    return {name: _node_value(c) for name, c in zip(n.names, n.children)}


def _table_view_206(table: str, body: bytes, header: bytes) -> dict | None:
    """The grid for a table whose pair frames the game 2.06+ way, or None
    when it doesn't (or when only a name-first build's layout fits it,
    which the older path explains).

    Rows come from the 2.06+ table codec: the pair is framed without
    decoding, then only the first ``_GRID_ROW_CAP`` records by key are
    decoded, each to exactly its bytes, so a 28 MB table opens as fast as
    a small one. Those values are shown read-only (``values_read_only``);
    editing still goes through ``_editable_columns``, which offers nothing
    on a build layout. When no layout CDUMM ships reads the table, the
    grid still lists every record's key and name, and ``refused`` says
    why the fields aren't shown.
    """
    from cdumm.engine import table_codec_206 as codec
    from cdumm.engine.schema_verify import schema_for_table
    from cdumm.semantic import build_layouts
    from cdumm.semantic.record_header import KEY_ORDINAL
    from cdumm.semantic.table_frame import parse_header_206

    frame = parse_header_206(header, body)
    if frame is None:
        return None
    try:
        schema = schema_for_table(table, body, header)
    except Exception:  # no schema at all: keys and names only
        logger.info("%s: no schema for its game 2.06+ bytes", table,
                    exc_info=True)
        schema = None
    build = getattr(schema, "build", None)
    if build and build_layouts.framing_of(build) != KEY_ORDINAL:
        return None     # a name-first layout tiles it: _layout_source_note
    if not build:
        schema = None

    res = {"kind": "table", "table": table, "health": 0.0, "layout": None,
           "schema": schema, "no_204_layout": False, "key_ordinal": True,
           "framing_206": False, "gear_stats": {}, "total": len(
               frame.entries), "codec": True}
    keys = sorted(e.key for e in frame.entries)[:_GRID_ROW_CAP]
    fields: list = []
    trees: dict = {}
    refused = None
    if build:
        try:
            fields, ks = codec.layout_fields(table, build)
            t = codec.frame_table(body, header, fields, ks, table=table)
            trees = {k: t.tree(k) for k in keys}
        except codec.CodecError as exc:
            logger.warning("%s: the game %s layout doesn't read it: %s",
                           table, build, exc)
            refused = tr("gamedata.layout_refuses", build=build, error=exc)
            fields, trees = [], {}
    else:
        refused = _why_no_layout_206(table, body, header)

    by_key = frame.by_key()
    names = [n for n, _d in fields]
    shown = [i for i, n in enumerate(names) if n not in ("_key", "_name")]
    positions = None
    if trees:
        try:
            positions = game_index.decode_table_positions(table, body, header)
        except Exception:  # a missing column, not a failure
            logger.info("%s: no world positions", table, exc_info=True)
    pos_col = WORLD_POS
    cols = (["_key", "_name"] + ([pos_col] if positions else [])
            + [names[i] for i in shown])
    rows = []
    for k in keys:
        row = [_cell(k), _cell(_plain(by_key[k].name))]
        if positions:
            p = positions.get(k)
            row.append(f"{p[0]:.1f}, {p[1]:.1f}, {p[2]:.1f}" if p else "")
        tree = trees.get(k)
        if tree is not None:
            ch = tree.children
            row += [_cell(_node_value(ch[i])) for i in shown]
        rows.append(row)
    res.update(cols=cols, rows=rows, has_pos=bool(positions),
               values_read_only=bool(trees), refused=refused,
               framing_206=refused is not None)
    return res


def _why_no_layout_206(table: str, body: bytes, header: bytes) -> str:
    """Why no game 2.06+ layout CDUMM ships reads ``table``: the newest
    such layout's own refusal, or that none has the table at all."""
    from cdumm.engine import table_codec_206 as codec
    from cdumm.semantic import build_layouts
    from cdumm.semantic.record_header import KEY_ORDINAL

    stem = table.lower()
    for b in build_layouts.builds():
        if b.framing != KEY_ORDINAL or stem not in b.tables:
            continue
        try:
            fields, ks = codec.layout_fields(stem, b.build)
            t = codec.frame_table(body, header, fields, ks, table=stem)
            for r in t.records:
                t.tree(r.key)
        except codec.CodecError as exc:
            logger.warning("%s: the game %s layout doesn't read it: %s",
                           table, b.build, exc)
            return tr("gamedata.layout_refuses", build=b.build, error=exc)
        return tr("gamedata.layout_unexpected", build=b.build)
    return tr("gamedata.layout_missing", table=stem)


def _header_view_206(header: bytes, body: bytes) -> dict | None:
    """A table header's entries as a grid (key, name, offset and size of
    each record in its body), or None when the pair doesn't frame the
    game 2.06+ way."""
    from cdumm.semantic.table_frame import parse_header_206
    frame = parse_header_206(header, body)
    if frame is None:
        return None
    rows = [[_cell(e.key), _cell(_plain(e.name)), _cell(e.offset),
             _cell(e.size)] for e in frame.entries[:_GRID_ROW_CAP]]
    return {"kind": "header", "cols": ["key", "name", "offset", "size"],
            "rows": rows, "total": len(frame.entries),
            "key_size": frame.key_size, "count_width": frame.count_width}


def _world_pos_note() -> str:
    return "\n" + tr("gamedata.world_pos_note",
                     world_pos=tr("gamedata.world_pos"))


def _table_note(res: dict) -> str:
    """The note under a table grid's title, for one ``_PreviewWorker``
    result: how far its field columns can be trusted, then where they
    come from."""
    if res.get("codec"):
        if res.get("refused"):
            note = "\n⚠ " + tr("gamedata.fields_refused",
                                why=res["refused"])
        else:
            note = _build_layout_note(res["schema"].build, True,
                                      values_shown=True)
        if res.get("has_pos"):
            note += _world_pos_note()
        return note
    # Structural verdict first: it is measured rather than heuristic, and
    # it answers something `health` cannot -- whether the schema can frame
    # this build's records at all.
    fit = res.get("layout")
    if res.get("values_hidden"):
        # Every field column reads (unverified): a verdict on how well
        # they fit would be about values nobody can see.
        note = ""
    elif fit is not None and fit.broken:
        note = "\n⚠ " + tr("gamedata.fit_broken", n=fit.median_fields,
                            total=fit.schema_fields)
    elif res.get("health", 0.0) >= 0.9:
        note = "\n⚠ " + tr("gamedata.fit_unclean")
    elif fit is not None and fit.checked and not fit.usable:
        note = "\n⚠ " + tr("gamedata.fit_some", percent=f"{fit.ratio:.0%}")
    elif fit is not None and fit.usable and not fit.exact:
        note = "\n" + tr("gamedata.fit_loose")
    elif fit is not None and fit.exact:
        note = "\n" + tr("gamedata.fit_exact")
    else:
        note = "\n" + tr("gamedata.fit_unknown")
    if res.get("has_pos"):
        note += _world_pos_note()
    return note + _layout_source_note(res)


def _locate_gear_stats(table: str, body: bytes, header: bytes) -> dict:
    """``{item_key: [GearStat, ...]}`` for iteminfo, ``{}`` for anything else.

    Gear stats (armour defence, weapon damage, enhancement values) live in
    nested blocks that the display decoder flattens away, so they get no
    grid columns and have to be edited through their own dialog. They come
    from the native 1.13 decode — every stat at its exact path, nothing
    scanned or inferred.

    Best-effort: a table view must never fail because the stat locator did.
    """
    if table != "iteminfo":
        return {}
    try:
        from cdumm.semantic.record_header import looks_key_ordinal
        # The offsets below are read the pre-2.06 way ([count][key][u32
        # offset]); a 2.06 header isn't laid out like that.
        if looks_key_ordinal(header):
            return {}
        from cdumm.engine.gear_stat_view import locate_all_gear_stats
        from cdumm.engine.iteminfo_native_parser import (
            detect_iteminfo_layout, parse_iteminfo_from_bytes)
        n = int.from_bytes(header[:2], "little")
        starts = sorted(
            int.from_bytes(header[2 + i * 8 + 4:2 + i * 8 + 8], "little")
            for i in range(n))
        items = parse_iteminfo_from_bytes(
            body, starts, fields=detect_iteminfo_layout(body, starts))
        return locate_all_gear_stats(
            {it["key"]: it for it in items if "key" in it})
    except Exception:  # noqa: BLE001 — never break the table view
        logger.exception("gear-stat locator failed on %s", table)
        return {}


class _PreviewWorker(QObject):
    """Reads + decodes one asset off the UI thread so a large table or
    texture can never freeze the app. Emits exactly one ``ready`` dict
    carrying its generation id (stale results are ignored by the page)."""

    ready = Signal(dict)

    def __init__(self, index_path, game_dir, path, gen,
                 byte_limit, table_limit, image_limit, text_cap, hex_cap,
                 rowid=None):
        super().__init__()
        self._index_path = index_path
        self._game_dir = game_dir
        self._path = path
        self._rowid = rowid      # which copy of a path several archives carry
        self._gen = gen
        self._byte_limit = byte_limit
        self._table_limit = table_limit
        self._image_limit = image_limit
        self._text_cap = text_cap
        self._hex_cap = hex_cap
        self._video_limit = 256 * 1024 * 1024  # mp4 clips are small; cap anyway

    def run(self) -> None:
        res = {"gen": self._gen, "path": self._path, "rowid": self._rowid}
        try:
            con = game_index.connect_readonly(self._index_path)
            try:
                self._work(con, res)
            finally:
                con.close()
        except Exception as ex:  # noqa: BLE001 — surface to the pane
            res.update(kind="error", error=str(ex))
        self.ready.emit(res)

    def _table_pair(self, con, row) -> tuple[bytes, bytes]:
        """``(body, header)`` of the table body this worker previews."""
        gd = self._game_dir
        body = game_index.extract_asset(
            con, self._path, gd, rowid=self._rowid)
        # The header that pairs with this body sits in the same archive;
        # any copy will do only when that one has none.
        hpath = header_path_for(self._path)
        try:
            header = game_index.extract_asset(
                con, hpath, gd, archive=row["archive"])
        except KeyError:
            header = game_index.extract_asset(con, hpath, gd)
        return body, header

    def _work(self, con, res: dict) -> None:
        row = game_index.get_asset(con, self._path, rowid=self._rowid)
        if row is None:
            res.update(kind="error", error="asset not in index")
            return
        res["row"] = {k: row[k] for k in
                      ("ext", "orig_size", "archive", "compressed", "encrypted")}
        try:
            res["copies"] = game_index.asset_copies(con, self._path)
        except Exception:  # noqa: BLE001 - only labels the title
            res["copies"] = 1
        orig = int(row["orig_size"])
        gd = self._game_dir

        # 1) keyed game-data table → parsed grid (CDUMM's semantic schemas)
        if gd and is_body_path(self._path):
            try:
                from cdumm.semantic import build_layouts
                from cdumm.semantic import parser as sem
                # A 2.04 table with no pre-2.04 schema still has a build
                # layout. That lookup is the grid's alone: the writers keep
                # identify_table_from_path.
                table = (sem.identify_table_from_path(self._path)
                         or build_layouts.table_for_path(self._path))
            except Exception:  # noqa: BLE001
                table = None
            # A game 2.06+ pair is read with the table codec, a few
            # hundred records at a time, so its size doesn't matter and a
            # table with no layout still lists its keys and names. The
            # stem stands in for a table no schema or layout names.
            try:
                body, header = self._table_pair(con, row)
                view = _table_view_206(
                    table or strip_table_ext(
                        os.path.basename(self._path)).lower(),
                    body, header)
            except Exception:  # the older path, then raw
                logger.warning("table view of %s failed",
                               self._path, exc_info=True)
                body = header = view = None
            if view is not None:
                res.update(view)
                return
            if table:
                if orig > self._table_limit:
                    res.update(kind="toobig")
                    return
                try:
                    if body is None:
                        body, header = self._table_pair(con, row)
                    # Display-only decoder: honors override flags + walks
                    # variable-length fields so richly-schema'd tables
                    # (iteminfo, regioninfo, ...) show their real columns.
                    recs = sem.parse_records_display(table, body, header)
                    # Columns, the verified gate and editing come from the
                    # layout that decoded those rows on game 2.04, and from
                    # get_schema everywhere else, as before (_grid_schema).
                    schema, no_204_layout = _grid_schema(table, body, header)
                    from cdumm.semantic.record_header import KEY_ORDINAL as _KO
                    if (schema is not None
                            and getattr(schema, "build", None)
                            and build_layouts.framing_of(schema.build) == _KO):
                        key_ordinal = True
                    else:
                        key_ordinal = _cached_reads_key_ordinal(
                            table, body, header)
                    framing_206 = no_204_layout and key_ordinal
                except Exception:  # fall back to a raw view
                    logger.warning("table view of %s failed", self._path,
                                   exc_info=True)
                    recs, schema, no_204_layout = {}, None, False
                    framing_206 = key_ordinal = False
                if recs:
                    positions = game_index.decode_table_positions(
                        table, body, header)
                    cols, rows, total, health = _shape_records(
                        recs, schema, positions)
                    first = 3 if positions else 2
                    res["values_hidden"] = bool(rows) and len(cols) > first \
                        and all(v == UNVERIFIED
                                for r in rows for v in r[first:])
                    # Structural check, separate from `health`. `health` is
                    # a heuristic about VALUES looking unusable; this asks
                    # whether the schema can frame the record at all on
                    # this build. Sampled, so it stays cheap even on
                    # stageinfo's 51,595 records.
                    try:
                        from cdumm.engine.schema_verify import layout_fit
                        fit = layout_fit(table, body, header)
                    except Exception:  # noqa: BLE001 - never block the view
                        fit = None
                    res.update(kind="table", table=table, cols=cols,
                               rows=rows, total=total, health=health, layout=fit,
                               schema=schema, no_204_layout=no_204_layout,
                               framing_206=framing_206,
                               key_ordinal=key_ordinal,
                               has_pos=bool(positions),
                               gear_stats=_locate_gear_stats(
                                   table, body, header))
                    return

        # 1.5) a game 2.06+ table header → its entries, read with the body
        # it indexes (a word dump of it is misframed).
        if gd and is_header_path(self._path):
            try:
                header = game_index.extract_asset(
                    con, self._path, gd, rowid=self._rowid)
                bpath = body_path_for(self._path)
                try:
                    body = game_index.extract_asset(
                        con, bpath, gd, archive=row["archive"])
                except KeyError:
                    body = game_index.extract_asset(con, bpath, gd)
                view = _header_view_206(header, body)
            except Exception:  # the struct view below
                logger.warning("header view of %s failed", self._path,
                               exc_info=True)
                view = None
            if view is not None:
                res.update(view)
                return

        # 2) no game folder → metadata only
        if not gd:
            res.update(kind="meta")
            return

        # 3) image asset (chiefly DDS textures) → rendered PNG for the pane
        if self._path.lower().endswith(game_index._IMAGE_EXTS):
            if orig > self._image_limit:
                res.update(kind="toobig")
                return
            data = game_index.extract_asset(
                con, self._path, gd, rowid=self._rowid)
            img = game_index.decode_image(data, self._path)
            if img:
                res.update(kind="image", img=img)
            else:  # unsupported codec (e.g. BC7) → show the header bytes
                res.update(kind="hex",
                           text=game_index.hexdump(data, limit=self._hex_cap))
            return

        # 3.5) Wwise audio (.wem streams / .bnk soundbanks) → metadata + play
        if self._path.lower().endswith(game_index.WWISE_EXTS):
            if orig > self._image_limit:
                res.update(kind="toobig")
                return
            data = game_index.extract_asset(
                con, self._path, gd, rowid=self._rowid)
            audio = game_index.decode_audio(data, self._path)
            if audio:
                res.update(kind="audio", audio=audio,
                           vgmstream=bool(game_index.find_vgmstream()))
                return

        # 3.6) Video clips (.mp4) → play inline via Qt Multimedia.
        if self._path.lower().endswith(game_index.VIDEO_EXTS):
            if orig > self._video_limit:
                res.update(kind="toobig")
                return
            data = game_index.extract_asset(
                con, self._path, gd, rowid=self._rowid)
            res.update(kind="video", data=data)
            return

        # 4) too big for an inline byte preview
        if orig > self._byte_limit:
            res.update(kind="toobig")
            return
        # 5) text, structure outline, or hex
        data = game_index.extract_asset(
            con, self._path, gd, rowid=self._rowid)
        text = game_index.decode_text(data, limit=self._text_cap)
        if text is not None:
            res.update(kind="text", text=text[:self._text_cap],
                       truncated=len(text) >= self._text_cap)
            return
        # Verbose reflection binaries (.pae/.paseq/.prefab/.meshinfo/…) embed a
        # full field→type schema; surface it as a named table.
        refl = game_index.decode_reflection(data)
        if refl:
            res.update(kind="schema", **refl)
            return
        # The flat name outline is only meaningful for those same verbose
        # reflection formats. Packed value-only files (.pabgh/.paatt/…) and
        # third-party binaries (.hkx, .roadsector, …) embed no name schema, so
        # mining them yields misleading noise ("navigraphX" repeats, Havok type
        # tags) — route everything else to the struct/hex view instead.
        if game_index.ext_of(self._path) in game_index.REFLECTION_EXTS:
            strings = game_index.extract_strings(data)
            if len(strings) >= 6:
                res.update(kind="outline", strings=strings, nstr=len(strings))
                return
        # No embedded names, but a word-aligned struct (.paatt attribute
        # blocks, .pabgh key indexes) reads far better as a typed word
        # table than a raw hex wall.
        st = game_index.decode_struct(data)
        if st:
            res.update(kind="struct", **st)
        else:
            res.update(kind="hex",
                       text=game_index.hexdump(data, limit=self._hex_cap))


class _VgmDownloadWorker(QObject):
    """Downloads + installs the right vgmstream build off the UI thread so the
    one-click 'Enable audio playback' can't freeze the app."""

    done = Signal(bool, str)

    def __init__(self, dest_dir: str):
        super().__init__()
        self._dest = dest_dir

    def run(self) -> None:
        try:
            ok, msg = game_index.download_vgmstream(self._dest)
        except Exception as ex:  # noqa: BLE001
            ok, msg = False, str(ex)
        self.done.emit(ok, msg)


class _AudioDecodeWorker(QObject):
    """Decode a Wwise .wem to a temp WAV via vgmstream off the UI thread.

    vgmstream runs as a subprocess; doing that inline froze the window
    ('not responding') until it finished. This runs it on a worker thread and
    hands back the WAV path + real duration so the pane can play it and show a
    live timer.
    """

    done = Signal(dict)   # {token, wav, dur, name} on success; {token, error}

    def __init__(self, index_path, game_dir, path, data, name, token,
                 rowid=None):
        super().__init__()
        self._index_path = index_path
        self._game_dir = game_dir
        self._path = path
        self._rowid = rowid
        self._data = data
        self._name = name
        self._token = token

    def run(self) -> None:
        import contextlib
        import tempfile
        import wave
        res = {"token": self._token, "name": self._name}
        data = self._data
        try:
            if data is None:                       # large asset — read on demand
                con = game_index.connect_readonly(self._index_path)
                try:
                    data = game_index.extract_asset(
                        con, self._path, self._game_dir, rowid=self._rowid)
                finally:
                    con.close()
            fd, wav = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            if not game_index.convert_to_wav(
                    data, wav, os.path.splitext(self._path)[1] or ".wem"):
                with contextlib.suppress(OSError):
                    os.unlink(wav)
                res["error"] = tr("gamedata.audio_not_decoded")
                self.done.emit(res)
                return
            dur = 0.0
            with contextlib.suppress(Exception):
                with contextlib.closing(wave.open(wav, "rb")) as w:
                    if w.getframerate():
                        dur = w.getnframes() / float(w.getframerate())
            res["wav"] = wav
            res["dur"] = dur
        except Exception as ex:  # noqa: BLE001
            res["error"] = tr("gamedata.audio_read_failed", error=ex)
        self.done.emit(res)


_QT3D_MODULES = ("PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DExtras")


def _qt3d_available() -> bool:
    """True when this build ships the Qt3D modules _Texture3DView imports.

    Only looks the modules up (no import, so no Qt3D libraries load until the
    user opens a 3D preview). A build that excludes Qt3D, as the macOS app did,
    then hides "View in 3D" instead of offering a button that can only fail.
    """
    import importlib.util
    for name in _QT3D_MODULES:
        try:
            if importlib.util.find_spec(name) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


def _audio_backend() -> str | None:
    """How this system plays a decoded WAV, or None when it can't.

    "winsound" on Windows (the standard library's player), "afplay" on macOS
    (/usr/bin/afplay ships with every macOS; Python there has no winsound),
    otherwise "qt" when Qt Multimedia is in the build. Play stays disabled with
    a note when there is none; Export as WAV still works.
    """
    if IS_WINDOWS:
        try:
            import winsound  # noqa: F401
            return "winsound"
        except ImportError:
            pass
    if IS_MACOS:
        return "afplay"
    import importlib.util
    try:
        if importlib.util.find_spec("PySide6.QtMultimedia") is not None:
            return "qt"
    except (ImportError, ValueError):
        pass
    return None


# How long past the WAV's length a still-running afplay is left alone before
# Play gives up on it. afplay normally ends itself and that ends the timer.
_AFPLAY_GRACE_S = 2.0


def _write_picture(image: QImage, path: str | None = None, jpeg: bool = False) -> str:
    """Encode first, then let Python open the export or temporary preview."""
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(
            buffer, "JPG" if jpeg else "PNG", 92 if jpeg else -1):
        raise OSError
    data = bytes(buffer.data())
    created = True
    if path is None:
        folder = app_data_dir() if fork_policy.enabled() else None
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
        stream = tempfile.NamedTemporaryFile(suffix=".png", dir=folder, delete=False)
        path = stream.name
    else:
        try:
            stream = open(path, "xb")
        except FileExistsError:
            created = False
            stream = open(path, "wb")
    try:
        with stream:
            if stream.write(data) != len(data):
                raise OSError
    except OSError:
        if created:
            Path(path).unlink(missing_ok=True)
        raise
    return path


class _Texture3DView(QDialog):
    """Pop-up 3D material preview: the selected texture on a flat plane,
    sphere, or cube. Built with Qt3D, constructed lazily (Qt3D is only
    imported when the user opens a 3D preview), and the caller wraps
    construction in try/except so a GPU/driver problem can't crash the app.

    A flat plane is how billboard / decal / UI textures appear in game;
    solid game meshes aren't attainable (the mesh formats are proprietary),
    so the sphere/cube are for inspecting how a texture wraps and tiles."""

    def __init__(self, qimage, title: str, parent=None):
        super().__init__(parent)
        # PySide6 6.10 nests the Qt3D classes under a same-named namespace.
        from PySide6.Qt3DExtras import Qt3DExtras as _E
        from PySide6.Qt3DCore import Qt3DCore as _C
        from PySide6.Qt3DRender import Qt3DRender as _R
        from PySide6.QtGui import QVector3D, QColor
        from PySide6.QtCore import QUrl
        from qfluentwidgets import CaptionLabel, PushButton

        self.setWindowTitle(title)
        self.resize(760, 700)
        # A QDialog shows only a close button; make it a normal OS window with
        # minimize / maximize / close like any other program.
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint)

        # Most portable way to get a QImage into a Qt3D texture across PySide6
        # builds: a temp PNG loaded by QTextureLoader (a painted-texture
        # subclass rendered nothing on this build).
        self._tmp_png = _write_picture(qimage)

        self._window = _E.Qt3DWindow()
        self._window.defaultFrameGraph().setClearColor(QColor("#20222E"))
        self._window.installEventFilter(self)     # middle-mouse orbit
        container = QWidget.createWindowContainer(self._window, self)
        container.setMinimumSize(420, 420)
        container.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(8, 8, 8, 8)
        root_layout.setSpacing(8)
        bar = QHBoxLayout()
        for label, shape in ((tr("gamedata.plane"), "plane"),
                             (tr("gamedata.sphere"), "sphere"),
                             (tr("gamedata.cube"), "cube")):
            btn = PushButton(label, self)
            btn.clicked.connect(lambda _=False, s=shape: self._set_shape(s))
            bar.addWidget(btn)
        bar.addStretch(1)
        bar.addWidget(CaptionLabel(tr("gamedata.view_3d_help"), self))
        root_layout.addLayout(bar)
        root_layout.addWidget(container, 1)

        self._root = _C.QEntity()
        self._cam = self._window.camera()
        self._cam.lens().setPerspectiveProjection(45.0, 1.2, 0.05, 1000.0)
        # Unreal-style orbit: the camera revolves around a FIXED pivot at the
        # origin (where the shape sits) at a controllable distance, so the asset
        # stays centred and can never translate off-screen. Drag = orbit,
        # wheel = dolly. Driven by hand — QOrbitCameraController was removed
        # because it also pans the view centre, which let the asset fly out of
        # frame and vanish at the window edges (the reported bug).
        self._azimuth = 0.0        # degrees, around the vertical axis
        self._elevation = 0.0      # degrees, up/down (kept off the poles)
        self._distance = 3.2       # camera distance from the pivot
        self._orbit_last = None
        self._update_camera()

        # Unlit texture material — shows the texture at full brightness with
        # no lighting dependency, so the shape is always visible.
        tex = _R.QTextureLoader(self._root)
        tex.setSource(QUrl.fromLocalFile(self._tmp_png))
        mat = _E.QTextureMaterial(self._root)
        mat.setTexture(tex)

        # Keep Python references to every Qt3D node. PySide6 garbage-collects
        # unparented meshes / transforms / materials otherwise, destroying the
        # component and leaving the scene empty — the bug that made earlier
        # attempts render nothing. Parenting each mesh to its entity + holding
        # them in a list guarantees they survive.
        self._keep = [tex, mat]
        self._shapes = {}
        # Plane — a flat card (thin cuboid, visible from both sides).
        pe = _C.QEntity(self._root)
        pmesh = _E.QCuboidMesh(pe)
        ptx = _C.QTransform(pe)
        ptx.setScale3D(QVector3D(2.0, 2.0, 0.03))
        pe.addComponent(pmesh)
        pe.addComponent(mat)
        pe.addComponent(ptx)
        self._shapes["plane"] = pe
        self._keep += [pmesh, ptx]
        # Sphere
        se = _C.QEntity(self._root)
        smesh = _E.QSphereMesh(se)
        smesh.setRadius(1.2)
        smesh.setRings(60)
        smesh.setSlices(60)
        se.addComponent(smesh)
        se.addComponent(mat)
        self._shapes["sphere"] = se
        self._keep.append(smesh)
        # Cube
        ce = _C.QEntity(self._root)
        cmesh = _E.QCuboidMesh(ce)
        ce.addComponent(cmesh)
        ce.addComponent(mat)
        self._shapes["cube"] = ce
        self._keep.append(cmesh)

        self._window.setRootEntity(self._root)
        self._set_shape("plane")

    def _update_camera(self):
        """Position the camera on a sphere around the origin from the current
        azimuth / elevation / distance. The view centre is pinned to the
        origin, so the asset is always framed no matter how you spin it."""
        import math
        from PySide6.QtGui import QVector3D
        self._elevation = max(-89.0, min(89.0, self._elevation))
        a = math.radians(self._azimuth)
        e = math.radians(self._elevation)
        cos_e = math.cos(e)
        pos = QVector3D(self._distance * cos_e * math.sin(a),
                        self._distance * math.sin(e),
                        self._distance * cos_e * math.cos(a))
        self._cam.setViewCenter(QVector3D(0, 0, 0))
        self._cam.setPosition(pos)
        self._cam.setUpVector(QVector3D(0, 1, 0))

    def eventFilter(self, obj, event):  # noqa: N802
        """Drag (left or middle button) orbits the camera around the fixed
        pivot; the wheel dollies in and out. Same feel as an Unreal viewport —
        the asset stays put and you move the camera around it."""
        from PySide6.QtCore import QEvent
        t = event.type()
        _orbit_btns = (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton)
        if (t == QEvent.Type.MouseButtonPress
                and event.button() in _orbit_btns):
            self._orbit_last = event.position()
            return True
        if t == QEvent.Type.MouseMove and self._orbit_last is not None:
            p = event.position()
            self._azimuth -= (p.x() - self._orbit_last.x()) * 0.3
            self._elevation -= (p.y() - self._orbit_last.y()) * 0.3
            self._orbit_last = p
            self._update_camera()
            return True
        if (t == QEvent.Type.MouseButtonRelease
                and event.button() in _orbit_btns):
            self._orbit_last = None
            return True
        if t == QEvent.Type.Wheel:
            # positive delta = wheel up = zoom in (smaller distance)
            step = 0.88 if event.angleDelta().y() > 0 else 1.0 / 0.88
            self._distance = max(1.5, min(40.0, self._distance * step))
            self._update_camera()
            return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        try:
            w = max(1, self._window.width())
            h = max(1, self._window.height())
            self._cam.lens().setPerspectiveProjection(45.0, w / h, 0.05, 1000.0)
        except Exception:  # noqa: BLE001
            pass

    def _set_shape(self, which: str) -> None:
        for name, ent in self._shapes.items():
            ent.setEnabled(name == which)

    def closeEvent(self, event):  # noqa: N802
        try:
            if getattr(self, "_tmp_png", None) and os.path.exists(self._tmp_png):
                os.remove(self._tmp_png)
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)


class GameDataPage(ToolPageBase):
    """Build, locate, and search an index of the installed game's data."""

    def __init__(self, parent=None) -> None:
        super().__init__(
            object_name="GameDataPage",
            title=tr("gamedata.title"),
            description=tr("gamedata.description"),
            run_label=tr("gamedata.build"),
            title_key="gamedata.title", desc_key="gamedata.description",
            run_key="gamedata.build",
            parent=parent,
        )
        self._text = PageTexts()
        self._largest_card = None
        self._app_data_dir = None
        self._index_path = os.path.join(
            tempfile.gettempdir(), "cdumm_game_index.sqlite")
        self._thread: QThread | None = None
        self._worker: _GameIndexWorker | None = None
        # The running build's stop flag and the file it writes. _on_done reads
        # that file, not self._index_path, which can change while it runs.
        self._build_cancel: threading.Event | None = None
        self._build_out: str | None = None

        self._stat_assets = self._add_stat_card(
            "--", tr("gamedata.stat_assets"), "#2878D0",
            label_key="gamedata.stat_assets")
        self._stat_archives = self._add_stat_card(
            "--", tr("gamedata.stat_archives"), "#8B5CF6",
            label_key="gamedata.stat_archives")
        self._stat_tables = self._add_stat_card(
            "--", tr("gamedata.stat_tables"), "#0EA5E9",
            label_key="gamedata.stat_tables")

        self._build_controls()
        self._build_views()

    # ── Make a mod | Browse files ────────────────────────────────────
    def _build_views(self) -> None:
        """Put the title and the switch over the two views: the mod maker,
        which fills the page, and the page built so far, which scrolls."""
        from PySide6.QtWidgets import QButtonGroup

        from cdumm.gui.pages.mod_maker_view import ModMakerView
        from cdumm.gui.pages.mod_maker_widgets import button, label
        browse = self.takeWidget()
        self._views = views = QWidget()
        views.setObjectName("gameDataViews")
        views.setStyleSheet("#gameDataViews { background: transparent; }")
        col = QVBoxLayout(views)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self._view_head = QWidget()
        head = QVBoxLayout(self._view_head)
        head.setContentsMargins(36, 18, 36, 0)
        head.setSpacing(10)
        head.addWidget(self._title_label)
        tabs = QHBoxLayout()
        tabs.setSpacing(8)
        self._view_tabs = QButtonGroup(self)
        self._maker_tab = button("", "tab", 34)
        self._browse_tab = button("", "tab", 34)
        self._text(self._maker_tab.setText, "gamedata.tab_maker")
        self._text(self._browse_tab.setText, "gamedata.tab_browse")
        for tab in (self._maker_tab, self._browse_tab):
            tab.setCheckable(True)
            self._view_tabs.addButton(tab)
            tabs.addWidget(tab)
        tabs.addStretch(1)
        self._maker_help_btn = button("", "flat", 34)
        self._text(self._maker_help_btn.setText, "gamedata.how_to_make")
        self._maker_help_btn.setCheckable(True)
        tabs.addWidget(self._maker_help_btn)
        head.addLayout(tabs)
        self._maker_help = QFrame()
        self._maker_help.setProperty("mm", "notice")
        inside = QVBoxLayout(self._maker_help)
        inside.setContentsMargins(14, 10, 14, 10)
        steps = label("", "label", 13, wrap=True)
        self._text.do(lambda: steps.setText(maker_help()))
        inside.addWidget(steps)
        self._maker_help.hide()
        self._maker_help_btn.toggled.connect(self._maker_help.setVisible)
        head.addWidget(self._maker_help)
        col.addWidget(self._view_head)
        self.maker = ModMakerView()
        self._maker_box = QWidget()
        box = QVBoxLayout(self._maker_box)
        self._text.margins(box, 36, 0, 0, 0)
        box.addWidget(self.maker)
        col.addWidget(self._maker_box, 1)
        self._browse_view = browse
        self._text.margins(browse.layout(), 36, 16, 48, 32)
        col.addWidget(browse, 1)
        self._maker_tab.clicked.connect(lambda: self.show_view(maker=True))
        self._browse_tab.clicked.connect(lambda: self.show_view(maker=False))
        self._style_views()
        from qfluentwidgets import qconfig

        from cdumm.gui.accent import bus
        qconfig.themeChangedFinished.connect(self._style_views)
        bus().changed.connect(self._style_views)
        self.show_view(maker=True)
        self.setWidget(views)

    def _style_views(self) -> None:
        from cdumm.gui.pages.mod_maker_widgets import stylesheet
        self._view_head.setStyleSheet(stylesheet())

    def retranslate_ui(self) -> None:
        """The language changed: the page's own texts, the mod maker, and
        what is on screen of a search and a preview."""
        super().retranslate_ui()
        self._text.again()
        self._style_views()
        self.maker.retranslate_ui()
        if self._largest_card is not None:
            self._largest_card._title_label.setText(
                tr("gamedata.largest_tables"))
        if self._hits.text() and self._thread is None:
            self._on_search(self._search.text())
        self._refresh_maker_buttons()
        # the pane is read again, but no edits made in it are lost for that
        if self._preview_ref is not None and not self._pending_edits \
                and self._thread is None:
            self._start_preview(*self._preview_ref)

    def show_view(self, *, maker: bool) -> None:
        """Show the mod maker, or the file browser."""
        (self._maker_tab if maker else self._browse_tab).setChecked(True)
        self._browse_view.setVisible(not maker)
        self._maker_box.setVisible(maker)
        self._maker_help_btn.setVisible(maker)
        self._maker_help.setVisible(
            maker and self._maker_help_btn.isChecked())
        self.verticalScrollBar().setValue(0)

    # ── extra controls (persistent — not wiped by _clear_results) ────
    def _build_controls(self) -> None:
        from qfluentwidgets import (BodyLabel, CaptionLabel, ComboBox, LineEdit,
                                     PlainTextEdit, PushButton,
                                     StrongBodyLabel, TableWidget)
        root = self._container.layout()

        # Save-location row: path label + Change + Open folder
        loc_row = QHBoxLayout()
        loc_row.setSpacing(8)
        self._path_label = CaptionLabel(
            "", self._container)
        self._text.do(self._show_path)
        self._path_label.setWordWrap(True)
        loc_row.addWidget(self._path_label)
        loc_row.addSpacing(12)
        self._change_btn = PushButton(self._container)
        self._text(self._change_btn.setText, "gamedata.change")
        self._change_btn.clicked.connect(self._choose_location)
        loc_row.addWidget(self._change_btn)
        self._open_btn = PushButton(self._container)
        self._text(self._open_btn.setText, "gamedata.open_folder")
        self._open_btn.clicked.connect(self._open_location)
        loc_row.addWidget(self._open_btn)
        loc_row.addStretch(1)   # keep the buttons grouped by the path, not far right
        root.insertLayout(root.count() - 1, loc_row)
        root.insertSpacing(root.count() - 1, 16)

        # Cancel sits under the Build button and shows only while a build runs.
        self._cancel_btn = PushButton(self._container)
        self._text(self._cancel_btn.setText, "gamedata.cancel_build")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._cancel_build)
        self._action_row.insertWidget(
            1, self._cancel_btn, 0, Qt.AlignmentFlag.AlignCenter)

        # Search box — capped width + left-aligned (it doesn't need to span
        # the whole page), so it also stops crowding the buttons above it.
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        self._search = LineEdit(self._container)
        self._text(self._search.setPlaceholderText, "gamedata.search_hint")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedHeight(38)
        self._search.setMaximumWidth(480)
        _sf = self._search.font()
        _sf.setPixelSize(15)
        self._search.setFont(_sf)
        self._search.textChanged.connect(self._on_search)
        search_row.addWidget(self._search, 3)
        # File-type filter — narrow results to one extension (e.g. .dds). The
        # list is curated until the index is built, then repopulated from the
        # actual extensions present (with counts) in _populate_type_filter().
        _type_lbl = CaptionLabel("", self._container)
        self._text(_type_lbl.setText, "gamedata.type")
        self._text.margins(_type_lbl, 14, 0, 6, 0)
        search_row.addWidget(_type_lbl)
        self._type_combo = ComboBox(self._container)
        self._type_combo.setFixedHeight(38)
        self._type_combo.setMinimumWidth(150)
        self._text.do(lambda: _clear_of_arrow(self._type_combo))
        self._type_exts: list[str | None] = []
        self._set_type_items(self._DEFAULT_TYPE_FILTERS)
        self._text.do(lambda: self._type_combo.setItemText(
            0, tr("gamedata.all_types")))
        self._type_combo.currentIndexChanged.connect(
            lambda _i: self._on_search(self._search.text()))
        search_row.addWidget(self._type_combo)
        _show_lbl = CaptionLabel("", self._container)
        self._text(_show_lbl.setText, "gamedata.show")
        self._text.margins(_show_lbl, 14, 0, 6, 0)
        search_row.addWidget(_show_lbl)
        self._limit_combo = ComboBox(self._container)
        self._text.do(lambda: _clear_of_arrow(self._limit_combo))
        self._limit_combo.addItems([f"{n:,}" for n in self._LIMIT_OPTIONS])
        self._limit_combo.setCurrentIndex(1)          # default 300 (unchanged)
        self._limit_combo.setFixedHeight(38)
        self._limit_combo.setMinimumWidth(104)
        self._limit_combo.currentIndexChanged.connect(
            lambda _i: self._on_search(self._search.text()))
        search_row.addWidget(self._limit_combo)
        search_row.addStretch(1)
        root.insertLayout(root.count() - 1, search_row)

        self._hits = BodyLabel("", self._container)
        self._hits.setContentsMargins(2, 4, 0, 0)
        _hitf = self._hits.font()
        _hitf.setPixelSize(15)
        self._hits.setFont(_hitf)
        root.insertWidget(root.count() - 1, self._hits)
        root.insertSpacing(root.count() - 1, 8)

        # ── Info row — two columns side by side ────────────────
        # The "Largest keyed game-data tables" summary (filled after a build)
        # sits next to the collapsible help on what the file types mean. (How
        # to make a mod is explained in the mod maker's view.)
        info_row = QHBoxLayout()
        info_row.setContentsMargins(0, 0, 0, 0)
        info_row.setSpacing(12)

        # Column 1 — the largest-tables card lands here in _on_done().
        self._largest_col = QVBoxLayout()
        self._largest_col.setContentsMargins(0, 0, 0, 0)
        self._largest_col.setSpacing(0)
        info_row.addLayout(self._largest_col, 3)

        # Column 2 — "What these file types mean".
        types_col = QVBoxLayout()
        types_col.setContentsMargins(0, 0, 0, 0)
        types_col.setSpacing(6)
        self._guide_btn = PushButton(self._container)
        self._text.do(lambda: self._guide_btn.setText(
            "📖  " + tr("gamedata.what_types_mean")))
        self._guide_btn.setCheckable(True)
        self._guide_btn.clicked.connect(
            lambda: self._guide_box.setVisible(self._guide_btn.isChecked()))
        types_col.addWidget(self._guide_btn)
        self._guide_box = PlainTextEdit(self._container)
        self._guide_box.setReadOnly(True)
        self._text.do(
            lambda: self._guide_box.setPlainText(file_type_guide()))
        self._guide_hl = _ExtHighlighter(self._guide_box.document())
        _gbf = self._guide_box.font()
        _gbf.setPixelSize(13)
        self._guide_box.setFont(_gbf)
        self._guide_box.setFixedHeight(300)
        self._guide_box.setVisible(False)
        types_col.addWidget(self._guide_box)
        types_col.addStretch(1)
        info_row.addLayout(types_col, 4)

        root.insertLayout(root.count() - 1, info_row)
        root.insertSpacing(root.count() - 1, 8)

        # Results table (left) + live preview pane (right), in a draggable
        # splitter. It's given stretch=1 (below) + an Expanding policy so it
        # fills the page down to the bottom instead of sitting short with a
        # big dead zone beneath it.
        split = QSplitter(Qt.Horizontal, self._container)
        split.setChildrenCollapsible(False)
        split.setMinimumHeight(460)
        split.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Expanding)

        self._table = TableWidget(split)
        self._table.setColumnCount(5)
        self._text.do(lambda: self._table.setHorizontalHeaderLabels(
            [tr("gamedata.col_name"), tr("gamedata.col_folder"),
             tr("gamedata.col_archive"), tr("gamedata.type"),
             tr("gamedata.col_size")]))
        self._table.verticalHeader().hide()
        self._table.setEditTriggers(self._table.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(
            self._table.SelectionBehavior.SelectRows)
        self._table.setSortingEnabled(True)          # click a header to sort
        self._table.setAlternatingRowColors(True)    # zebra (via _ZebraDelegate)
        self._table.setItemDelegate(_ZebraDelegate(self._table))
        self._table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_table_menu)
        # Reserve a gutter for the vertical scrollbar so it sits beside the
        # rows instead of overlaying the last column (which caused mis-clicks
        # landing on a row instead of the scrollbar).
        self._table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        # Larger, more readable text + roomier rows.
        _tf = self._table.font()
        _tf.setPixelSize(15)
        self._table.setFont(_tf)
        _hdr = self._table.horizontalHeader()
        _hf = _hdr.font()
        _hf.setPixelSize(15)
        _hdr.setFont(_hf)
        # Folder stretches to fill the slack; the rest get fixed widths, so the
        # columns still span the full width (scrollbar hugs the last column)
        # WITHOUT ResizeToContents, which re-measures every row and can stall.
        _hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for _c in (0, 2, 3, 4):
            _hdr.setSectionResizeMode(_c, QHeaderView.ResizeMode.Interactive)
        self._table.setColumnWidth(0, 260)   # Name
        self._table.setColumnWidth(2, 80)    # Archive
        self._table.setColumnWidth(3, 120)   # Type
        self._table.setColumnWidth(4, 110)   # Size
        self._table.verticalHeader().setDefaultSectionSize(36)
        self._table.itemSelectionChanged.connect(self._on_asset_selected)
        split.addWidget(self._table)

        # Preview pane: title + metadata + monospace text/hex view + extract.
        pane = QWidget(split)
        self._pv_pane = pane
        pv = QVBoxLayout(pane)
        self._text.margins(pv, 10, 0, 0, 0)
        pv.setSpacing(6)
        self._pv_title = StrongBodyLabel("", pane)
        self._text.do(lambda: self._pv_title.setText(
            getattr(self, "_preview_name", None)
            or tr("gamedata.select_asset")))
        _ptf = self._pv_title.font()
        _ptf.setPixelSize(16)
        self._pv_title.setFont(_ptf)
        pv.addWidget(self._pv_title)
        self._pv_meta = CaptionLabel("", pane)
        self._pv_meta.setWordWrap(True)
        pv.addWidget(self._pv_meta)
        self._pv_text = PlainTextEdit(pane)
        self._pv_text.setReadOnly(True)
        self._pv_text.setLineWrapMode(PlainTextEdit.LineWrapMode.NoWrap)
        _mf = self._pv_text.font()
        _mf.setFamily("Consolas")
        _mf.setStyleHint(_mf.StyleHint.Monospace)
        _mf.setPixelSize(13)
        self._pv_text.setFont(_mf)
        self._text.do(lambda: self._pv_text.setPlaceholderText(
            tr("gamedata.preview_hint") + "\n\n"
            + tr("gamedata.preview_hint_kinds")))
        pv.addWidget(self._pv_text, 1)

        # Grid view for keyed game-data tables (.pabgb), parsed via CDUMM's
        # semantic schemas. Hidden until a table is selected.
        self._pv_grid = TableWidget(pane)
        self._pv_grid.verticalHeader().hide()
        self._pv_grid.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self._pv_grid.setEditTriggers(self._pv_grid.EditTrigger.NoEditTriggers)
        _gf = self._pv_grid.font()
        _gf.setPixelSize(13)
        self._pv_grid.setFont(_gf)
        self._pv_grid.verticalHeader().setDefaultSectionSize(30)
        self._pv_grid.setVisible(False)
        # Mod maker: capture edits to verified cells (staged into a Format 3
        # mod). Always connected; the handler no-ops unless the current
        # preview is an editable table (self._pv_table is set).
        self._pv_grid.itemChanged.connect(self._on_grid_cell_edited)
        # Gear-stat editor: the button only appears when the selected row is
        # an item that actually carries stats.
        self._pv_grid.itemSelectionChanged.connect(self._update_gear_button)
        pv.addWidget(self._pv_grid, 1)

        # Image view for textures (DDS decoded to PNG). Hidden until selected.
        self._pv_image = QLabel(pane)
        self._pv_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pv_img_scroll = QScrollArea(pane)
        self._pv_img_scroll.setWidget(self._pv_image)
        self._pv_img_scroll.setWidgetResizable(True)
        self._pv_img_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pv_img_scroll.setVisible(False)
        pv.addWidget(self._pv_img_scroll, 1)

        # Video view for .mp4 clips — plays inline via Qt Multimedia (FFmpeg
        # backend). Guarded so the Game Data page still loads if a build ships
        # without multimedia. Hidden until a video is selected.
        self._video_ok = False
        self._video_err = ""
        self._pv_vtemp = None
        try:
            from PySide6.QtMultimediaWidgets import QVideoWidget
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PySide6.QtWidgets import QSlider
            self._pv_video = QVideoWidget(pane)
            self._pv_video.setMinimumHeight(240)
            self._pv_video.setVisible(False)
            pv.addWidget(self._pv_video, 1)
            self._pv_player = QMediaPlayer(self)
            self._pv_audio_out = QAudioOutput(self)
            self._pv_player.setAudioOutput(self._pv_audio_out)
            self._pv_player.setVideoOutput(self._pv_video)
            self._pv_vrow = QWidget(pane)
            _vr = QHBoxLayout(self._pv_vrow)
            _vr.setContentsMargins(0, 0, 0, 0)
            self._pv_vplay = PushButton(self._pv_vrow)
            self._video_playing = True
            self._text.do(
                lambda: self._say_video_playing(self._video_playing))
            self._pv_vplay.clicked.connect(self._on_video_playpause)
            _vr.addWidget(self._pv_vplay)
            self._pv_vslider = QSlider(Qt.Orientation.Horizontal, self._pv_vrow)
            self._pv_vslider.sliderMoved.connect(self._pv_player.setPosition)
            _vr.addWidget(self._pv_vslider, 1)
            self._pv_vrow.setVisible(False)
            pv.addWidget(self._pv_vrow)
            self._pv_player.durationChanged.connect(
                lambda d: self._pv_vslider.setRange(0, max(0, d)))
            self._pv_player.positionChanged.connect(self._on_video_pos)
            self._pv_player.errorOccurred.connect(self._on_video_error)
            self._video_ok = True
        except Exception as _ve:  # noqa: BLE001
            _cause = getattr(_ve, "__cause__", None) or getattr(_ve, "__context__", None)
            self._video_err = str(_ve) + (f" | {_cause!r}" if _cause else "")
            import logging as _lg
            _lg.getLogger(__name__).warning(
                "video preview unavailable: %s", self._video_err)

        # "View in 3D" — only shown for image previews; opens a pop-up with
        # the texture on a rotatable sphere/cube (Qt3D). Never shown when this
        # build has no Qt3D, so the button can't lead to "3D preview
        # unavailable: No module named 'PySide6.Qt3DExtras'".
        self._qt3d_ok = _qt3d_available()
        self._pv_3d_btn = PushButton(pane)
        self._text.do(lambda: self._pv_3d_btn.setText(
            tr("gamedata.view_3d") + "  ⬤"))
        self._pv_3d_btn.setVisible(False)
        self._pv_3d_btn.clicked.connect(self._on_view_3d)
        pv.addWidget(self._pv_3d_btn)

        # Save the decoded texture as a normal image — PNG keeps the
        # transparent background, JPEG flattens it. Only shown for images.
        self._pv_saveimg_btn = PushButton(pane)
        self._text(self._pv_saveimg_btn.setText, "gamedata.save_picture")
        self._pv_saveimg_btn.setVisible(False)
        self._pv_saveimg_btn.clicked.connect(self._on_save_image)
        pv.addWidget(self._pv_saveimg_btn)

        # Wwise audio controls — only shown for .wem/.bnk previews. Play/Export
        # need the bundled vgmstream; they stay disabled (with a note) if it
        # isn't present, but raw extract always works.
        self._pv_play_btn = PushButton(pane)
        self._text.do(lambda: self._pv_play_btn.setText(
            "▶  " + tr("gamedata.play")))
        self._pv_play_btn.setVisible(False)
        self._pv_play_btn.clicked.connect(self._on_play_audio)
        pv.addWidget(self._pv_play_btn)
        self._pv_export_btn = PushButton(pane)
        self._text(self._pv_export_btn.setText, "gamedata.export_wav")
        self._pv_export_btn.setVisible(False)
        self._pv_export_btn.clicked.connect(self._on_export_wav)
        pv.addWidget(self._pv_export_btn)

        # One-click "get the right vgmstream for my OS" — only shown for audio
        # when vgmstream isn't found yet.
        self._pv_getvgm_btn = PushButton(pane)
        self._text.do(self._name_vgm_button)
        self._pv_getvgm_btn.setVisible(False)
        self._pv_getvgm_btn.clicked.connect(self._on_get_vgmstream)
        pv.addWidget(self._pv_getvgm_btn)

        self._pv_extract = PushButton(pane)
        self._text(self._pv_extract.setText, "gamedata.extract_raw")
        self._pv_extract.setEnabled(False)
        self._pv_extract.clicked.connect(self._extract_raw)
        pv.addWidget(self._pv_extract)

        # ── Mod maker (Format 3) — shown only for a verified, editable table.
        # Double-clicking a verified value stages an edit; these turn the
        # staged edits into a Format 3 (.field.json) mod (import or export).
        self._mm_status = CaptionLabel("", pane)
        self._mm_status.setWordWrap(True)
        self._mm_status.setVisible(False)
        pv.addWidget(self._mm_status)
        self._mm_make_btn = PushButton(tr("gamedata.make_from_edits"), pane)
        self._mm_make_btn.setVisible(False)
        self._mm_make_btn.setEnabled(False)
        self._mm_make_btn.clicked.connect(self._on_make_mod)
        pv.addWidget(self._mm_make_btn)
        self._mm_export_btn = PushButton(pane)
        self._text(self._mm_export_btn.setText, "gamedata.export_json")
        self._mm_export_btn.setVisible(False)
        self._mm_export_btn.setEnabled(False)
        self._mm_export_btn.clicked.connect(self._on_export_field_json)
        pv.addWidget(self._mm_export_btn)
        # Gear stats sit in nested blocks that the grid flattens away, so
        # they get their own dialog. Shown only for rows that have them.
        self._mm_gear_btn = PushButton(pane)
        self._text(self._mm_gear_btn.setText, "gamedata.edit_gear")
        self._mm_gear_btn.setVisible(False)
        self._mm_gear_btn.clicked.connect(self._on_edit_gear_stats)
        pv.addWidget(self._mm_gear_btn)
        split.addWidget(pane)

        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        self._preview_bytes: bytes | None = None
        self._preview_name: str | None = None
        # (path, rowid) of the asset the pane shows. Extract, Play and
        # Export WAV act on this, never on whichever row is highlighted now:
        # a new search refills the rows under a live selection.
        self._preview_ref: tuple | None = None
        self._pv_gen = 0                 # bumped per selection; ignore stale
        self._play_token = 0             # bumped per Play; ignore stale finish
        self._audio_backend = _audio_backend()   # winsound / afplay / qt / None
        self._play_proc = None           # the afplay process while it plays
        self._qt_audio = None            # QMediaPlayer for the "qt" backend
        self._pv_jobs: list = []         # live (thread, worker) — keep refs
        self._pv_qimage: QImage | None = None   # current texture, for 3D
        self._pv_3d_dlg = None                   # open 3D dialog (keep a ref)
        # Mod-maker state (Format 3): the currently editable table, its
        # columns, its schema, and the edits staged from the grid so far.
        self._pv_table: str | None = None
        self._pv_cols: list = []
        self._pv_schema = None
        self._mm_editable_cols: dict = {}        # grid col index -> FieldSpec
        self._pending_edits: dict = {}           # (key, field) -> FieldEdit
        # Gear stats for the current table: {item_key: [GearStat, ...]}.
        # Populated for iteminfo only; empty for every other table.
        self._gear_stats: dict = {}
        # Stat id -> name, read from the game's own statusinfo table. Loaded
        # once, lazily, the first time the editor is opened.
        self._stat_names: dict | None = None
        # stretch=1 makes this row absorb the page's spare vertical space
        # (the base layout's trailing addStretch() has factor 0, so it yields).
        root.insertWidget(root.count() - 1, split, 1)

    def _show_path(self) -> None:
        self._path_label.setText(
            tr("gamedata.save_location", path=self._index_path))

    def _say_video_playing(self, on: bool) -> None:
        self._video_playing = on
        self._pv_vplay.setText("⏸  " + tr("gamedata.pause") if on
                               else "▶  " + tr("gamedata.play"))

    def _name_vgm_button(self) -> None:
        self._pv_getvgm_btn.setText("⬇  " + tr("gamedata.enable_audio"))

    # ── engine wiring ────────────────────────────────────────────────
    def set_managers(self, **kwargs) -> None:
        super().set_managers(**kwargs)
        # Preserve across re-wire calls that don't pass app_data_dir.
        self._app_data_dir = kwargs.get("app_data_dir") or self._app_data_dir
        saved = self._load_pref()
        if saved and not self._folder_exists(saved):
            # A saved location on a drive or folder that is gone would make
            # every build fail. Use the default; the saved choice is kept in
            # case the drive comes back.
            logger.warning("Game data index folder is gone, using the "
                           "default location: %s", saved)
            saved = None
        if saved:
            self._index_path = saved
        elif self._app_data_dir:
            self._index_path = self._default_index_path()
        if hasattr(self, "_path_label"):
            self._show_path()
        if hasattr(self, "_open_btn"):
            self._open_btn.setEnabled(os.path.exists(self._index_path))
        self._wire_maker()

    def _wire_maker(self) -> None:
        cdmods = db_path = None
        if self._game_dir:
            from cdumm.engine.cdmods_paths import get_cdmods_root
            from cdumm.storage.config import Config
            try:
                cdmods = get_cdmods_root(
                    Config(self._db) if self._db else None,
                    Path(self._game_dir))
            except Exception as ex:  # noqa: BLE001 — the default then
                logger.warning("CDMods folder not looked up: %s", ex)
        if self._db:
            db_path = getattr(self._db, "db_path", None)
        self.maker.set_context(
            game_dir=self._game_dir, db_path=db_path,
            deltas_dir=self._deltas_dir, cdmods=cdmods,
            app_data_dir=self._app_data_dir)

    def stop_maker(self, timeout_ms: int = 60000) -> bool:
        """Keep the mod maker's changes and end its threads. The main window
        calls this when CDUMM closes."""
        return self.maker.stop(timeout_ms)

    @staticmethod
    def _folder_exists(path: str) -> bool:
        return os.path.isdir(os.path.dirname(os.path.abspath(path)))

    def _default_index_path(self) -> str:
        if self._app_data_dir:
            return os.path.join(str(self._app_data_dir), "game_index.sqlite")
        return os.path.join(tempfile.gettempdir(), "cdumm_game_index.sqlite")

    def _load_pref(self):
        try:
            if self._db:
                from cdumm.storage.config import Config
                return Config(self._db).get("game_index_path") or None
        except Exception:  # noqa: BLE001
            pass
        return None

    def _save_pref(self, path: str) -> None:
        try:
            if self._db:
                from cdumm.storage.config import Config
                Config(self._db).set("game_index_path", path)
        except Exception:  # noqa: BLE001
            pass

    # ── location actions ─────────────────────────────────────────────
    def _choose_location(self) -> None:
        if self._thread is not None:
            return   # the build in progress writes to the current location
        path, _ = QFileDialog.getSaveFileName(
            self, tr("gamedata.choose_location"), self._index_path,
            f"{tr('gamedata.sqlite_file')} (*.sqlite)")
        if path:
            self._index_path = path
            self._save_pref(path)
            self._show_path()
            self._open_btn.setEnabled(os.path.exists(path))

    def _open_location(self) -> None:
        p = self._index_path
        folder = os.path.dirname(p) or "."
        try:
            if IS_WINDOWS:
                if os.path.exists(p):
                    subprocess.Popen(["explorer", "/select,",
                                      os.path.normpath(p)])
                else:
                    os.startfile(folder)  # noqa: S606
            elif IS_MACOS:
                args = ["open", "-R", p] if os.path.exists(p) else ["open",
                                                                     folder]
                subprocess.Popen(args)
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as ex:  # noqa: BLE001
            self._set_status(tr("gamedata.folder_not_opened", error=ex),
                             "#BF616A")

    # ── run ─────────────────────────────────────────────────────────
    def _on_run_clicked(self) -> None:
        if not self._can_run():
            return
        if not self._game_dir:
            self._set_status(tr("gamedata.no_game_folder"), "#BF616A")
            return

        self._clear_results()
        if not self._folder_exists(self._index_path):
            gone = self._index_path
            self._index_path = self._default_index_path()
            self._show_path()
            self._add_result_card(
                tr("gamedata.location_gone"),
                tr("gamedata.location_gone_text", old=gone,
                   new=self._index_path), "#D08770")
        self._set_running(True)
        # A preview still reading the old index is dropped: its result is
        # ignored when it lands, and the pane is locked until the build ends.
        if self._pv_jobs:
            self._pv_gen += 1
            self._show_text(tr("gamedata.rebuilding"), wrap=True)

        out = self._index_path
        cancel = threading.Event()
        self._build_out = out
        self._build_cancel = cancel
        self._thread = thread = QThread(self)
        self._worker = _GameIndexWorker(str(self._game_dir), out, cancel)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.error.connect(self._on_error)
        self._worker.cancelled.connect(self._on_cancelled)
        for sig in (self._worker.done, self._worker.error,
                    self._worker.cancelled):
            sig.connect(self._thread.quit)
            sig.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)
        # If the page is torn down with the build still running (the window
        # closes), stop the thread before Qt deletes it. destroyed fires
        # before the page's children go, and the lambda holds no page ref.
        self.destroyed.connect(
            lambda *_a, c=cancel, t=thread: _stop_build_thread(c, t))
        self._thread.start()

    def _on_thread_finished(self) -> None:
        # finished lands a pass after done/error/cancelled re-enabled Build,
        # so a new build may already own these fields. Only the thread that
        # is still the current one clears them.
        if self.sender() is not self._thread:
            return
        self._thread = None
        self._worker = None
        self._build_cancel = None

    def _cancel_build(self) -> None:
        if self._build_cancel is None:
            return
        self._build_cancel.set()
        self._cancel_btn.setEnabled(False)
        self._progress_detail.setText(tr("gamedata.cancelling"))

    def stop_build(self, timeout_ms: int = 60000) -> bool:
        """Cancel a running build and wait for it to end. The main window
        calls this when CDUMM closes. Returns False on a timeout."""
        thread, cancel = self._thread, self._build_cancel
        if thread is None or cancel is None:
            return True
        return _stop_build_thread(cancel, thread, timeout_ms)

    def _set_running(self, running: bool) -> None:
        super()._set_running(running)
        # While the index is rebuilt nothing reads it or moves it: searching,
        # previewing and Change… wait for the build to finish.
        for w in (self._change_btn, self._search, self._type_combo,
                  self._limit_combo, self._table, self._pv_pane):
            w.setEnabled(not running)
        self._cancel_btn.setEnabled(running)
        self._cancel_btn.setVisible(running)

    # ── worker callbacks (main thread, via queued signals) ──────────
    def _on_progress(self, pct: int, msg: str) -> None:
        self._set_progress(pct, msg)

    def _on_done(self, stats: dict) -> None:
        self._set_running(False)
        try:
            self._stat_assets.set_value(
                f"{int(stats.get('assets_total', 0)):,}")
            self._stat_archives.set_value(str(stats.get("archives", "--")))
            self._stat_tables.set_value(
                str(stats.get("data_table_distinct", "--")))
        except Exception:  # noqa: BLE001
            pass
        self._set_status(tr("gamedata.built"), "#2E7D32")
        out = self._build_out or self._index_path   # the file just written
        self._open_btn.setEnabled(os.path.exists(out))

        # Record the build in the Activity Log, the same way the other pages
        # log their actions (shows up as a "snapshot" entry).
        self._log_activity(
            "snapshot",
            tr("gamedata.log_built",
               n=f"{int(stats.get('assets_total', 0)):,}"),
            tr("gamedata.log_built_detail",
               archives=stats.get("archives", "?"),
               tables=stats.get("data_table_distinct", "?")))

        detail = ""
        try:
            con = game_index.connect_readonly(out)
            try:
                self._populate_type_filter(con)   # real extensions + counts
                tables = game_index.list_data_tables(con)[:12]
            finally:
                con.close()
            detail = "\n".join(
                f"• {t['name']}  "
                f"({tr('gamedata.bytes', n=format(t['orig_size'], ','))})"
                for t in tables)
        except Exception as ex:  # noqa: BLE001
            detail = tr("gamedata.tables_not_read", error=ex)
        # Drop the fresh card into the info row's left column (next to the
        # help boxes). Clear any prior card first so a rebuild replaces it.
        from cdumm.gui.pages.tool_page import _ResultCard
        while self._largest_col.count():
            old = self._largest_col.takeAt(0)
            w = old.widget()
            if w is not None:
                w.deleteLater()
        self._largest_card = card = _ResultCard(
            tr("gamedata.largest_tables"), detail, "", self._container)
        card.setMaximumWidth(600)   # hug the content instead of spanning the page
        self._largest_col.addWidget(card)
        self._largest_col.addStretch(1)
        # refresh the viewer if a search is active
        self._on_search(self._search.text())

    def _on_error(self, msg: str) -> None:
        self._set_running(False)
        self._set_status(tr("gamedata.build_failed"), "#BF616A")
        self._add_result_card(tr("gamedata.error"),
                              self._kept_note(localize(msg)), "#BF616A")

    def _on_cancelled(self) -> None:
        self._set_running(False)
        self._set_status(tr("gamedata.build_cancelled"), "")
        self._add_result_card(
            tr("gamedata.cancelled"),
            self._kept_note(tr("gamedata.build_was_cancelled")))

    def _kept_note(self, msg: str) -> str:
        """``msg`` plus whether a previous index is still there to search."""
        out = self._build_out or self._index_path
        if os.path.exists(out):
            return f"{msg}\n\n{tr('gamedata.old_index_kept')}"
        return msg

    # ── search / viewer ──────────────────────────────────────────────
    # Result-count choices for the "Show" selector. Capped at 20,000: a broad
    # 2-char substring can match >1,000,000 paths and the results table renders
    # on the UI thread, so an unbounded "All" would freeze the app — 20,000
    # already covers every realistic per-type query (e.g. .pae is 6,638).
    _LIMIT_OPTIONS = (100, 300, 1_000, 5_000, 20_000)

    def _result_limit(self) -> int:
        combo = getattr(self, "_limit_combo", None)
        idx = combo.currentIndex() if combo is not None else 1
        if 0 <= idx < len(self._LIMIT_OPTIONS):
            return self._LIMIT_OPTIONS[idx]
        return 300

    # Curated file-type filter shown before the index is built (and as a
    # fallback). Once built, _populate_type_filter() replaces this with the
    # extensions actually present, each with its count.
    _DEFAULT_TYPE_FILTERS = (("", None), *((ext, ext) for ext in (
        ".bnk", ".dds", ".hkx", ".meshinfo", ".mp4", ".paa", ".pae",
        ".paseq", ".prefab", ".staticinfobody", ".wem", ".xml")))

    def _set_type_items(self, items) -> None:
        """Rebuild the Type dropdown from ``items`` (list of (label, ext);
        ext None is every type, whose label comes from the translations),
        keeping the current selection by extension when it still exists."""
        prev = self._type_filter() if getattr(self, "_type_exts", None) else None
        self._type_combo.blockSignals(True)
        self._type_combo.clear()
        self._type_exts = [ext for _lbl, ext in items]
        self._type_combo.addItems(
            [lbl if ext is not None else tr("gamedata.all_types")
             for lbl, ext in items])
        if prev in self._type_exts:
            self._type_combo.setCurrentIndex(self._type_exts.index(prev))
        self._type_combo.blockSignals(False)

    def _type_filter(self) -> str | None:
        """The currently selected extension filter, or None for 'All types'."""
        exts = getattr(self, "_type_exts", None)
        if not exts:
            return None
        idx = self._type_combo.currentIndex()
        return exts[idx] if 0 <= idx < len(exts) else None

    def _populate_type_filter(self, con) -> None:
        """Fill the Type dropdown from EVERY extension actually indexed, in
        alphabetical order, each labelled with its file count.

        No cap: rare but modding-relevant formats (e.g. .staticinfobody
        tables, ~200 files) must not be dropped just because bulk assets
        (.wem / .paa / .dds, hundreds of thousands each) dwarf them in count.
        """
        try:
            rows = con.execute(
                "SELECT ext, COUNT(*) c FROM assets GROUP BY ext "
                "ORDER BY ext").fetchall()
        except Exception:  # noqa: BLE001
            return
        items = [("", None)]
        for ext, c in rows:
            if ext and ext != "(none)":
                items.append((f"{ext}  ({c:,})", ext))
        if len(items) > 1:
            self._set_type_items(items)

    def _on_search(self, text: str) -> None:
        text = (text or "").strip()
        ext = self._type_filter()
        if not os.path.exists(self._index_path):
            self._hits.setText(tr("gamedata.build_first"))
            self._table.setRowCount(0)
            return
        # A type filter lets you browse every file of that type with no search
        # text; without one, require 2+ chars so a bare query can't scan all
        # 1.6M paths.
        if ext is None and len(text) < 2:
            self._hits.setText(tr("gamedata.type_more"))
            self._table.setRowCount(0)
            return
        limit = self._result_limit()
        try:
            con = game_index.connect_readonly(self._index_path)
            try:
                rows = game_index.search_assets(
                    con, query=text, ext=ext, limit=limit)
            finally:
                con.close()
        except Exception as ex:  # noqa: BLE001
            self._hits.setText(tr("gamedata.search_failed", error=ex))
            return
        capped = len(rows) >= limit
        self._hits.setText(tr(
            "gamedata.matches_first" if capped else "gamedata.matches",
            n=f"{len(rows):,}", shown=f"{limit:,}"))
        # Refilling the cells keeps the highlighted row number but puts
        # another asset in it, and no selection signal fires. Highlight the
        # previewed asset if it is among the new rows, and nothing otherwise,
        # without starting a new preview either way.
        self._table.blockSignals(True)
        try:
            self._table.clearSelection()
            self._table.setSortingEnabled(False)   # bulk-fill, then re-enable
            self._table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                for c, cell in enumerate(_build_row_items(r)):
                    self._table.setItem(i, c, cell)
            self._table.setSortingEnabled(True)
            self._reselect_previewed()
        finally:
            self._table.blockSignals(False)

    def _reselect_previewed(self) -> None:
        """Highlight the row of the asset the pane shows, if it is listed."""
        ref = self._preview_ref
        if ref is None:
            return
        for i in range(self._table.rowCount()):
            if self._row_ref(i) == ref:
                self._table.selectRow(i)
                return

    # ── preview pane ─────────────────────────────────────────────────
    _PREVIEW_TEXT_CAP = 200_000            # chars shown for text assets
    _PREVIEW_HEX_CAP = 4096               # bytes shown for the hex view
    _PREVIEW_SIZE_LIMIT = 4 * 1024 * 1024   # inline byte-preview ceiling
    # Pre-2.06 tables only: a game 2.06+ table decodes just the rows shown.
    _TABLE_SIZE_LIMIT = 8 * 1024 * 1024     # parse .pabgb data tables up to here
    _IMAGE_SIZE_LIMIT = 64 * 1024 * 1024    # decode DDS textures up to here
    #   Reading / decoding / parsing all run on a background worker, so these
    #   caps just bound memory + latency — they no longer gate the UI thread.

    def _row_ref(self, row: int) -> tuple | None:
        """(path, rowid) of one result row. The Name cell carries the full
        path in UserRole and the index rowid in _ROWID_ROLE."""
        cell = self._table.item(row, 0)
        if cell is None:
            return None
        full = cell.data(Qt.ItemDataRole.UserRole)
        rowid = cell.data(_ROWID_ROLE)
        return (str(full) if full else cell.text(),
                int(rowid) if rowid is not None else None)

    def _selected_ref(self) -> tuple | None:
        items = self._table.selectedItems()
        if not items:
            return None
        return self._row_ref(items[0].row())

    def _selected_path(self) -> str | None:
        ref = self._selected_ref()
        return ref[0] if ref else None

    def _set_type_filter(self, ext: str) -> None:
        """Point the Type dropdown at ``ext`` (re-runs the search)."""
        exts = getattr(self, "_type_exts", [])
        if ext in exts:
            self._type_combo.setCurrentIndex(exts.index(ext))

    def _on_table_menu(self, pos) -> None:
        """Right-click a result row: copy its path / filename, or filter the
        list to that file type."""
        item = self._table.itemAt(pos)
        if item is None:
            return
        name_cell = self._table.item(item.row(), 0)
        full = name_cell.data(Qt.ItemDataRole.UserRole) if name_cell else None
        if not full:
            return
        full = str(full)
        _folder, name = _split_path(full)
        type_cell = self._table.item(item.row(), 3)
        ext = type_cell.text() if type_cell else ""
        from PySide6.QtWidgets import QApplication
        from qfluentwidgets import Action, RoundMenu
        menu = RoundMenu(parent=self._table)
        _act_path = Action(tr("gamedata.copy_path"))
        _act_path.triggered.connect(
            lambda: QApplication.clipboard().setText(full))
        menu.addAction(_act_path)
        _act_name = Action(tr("gamedata.copy_name"))
        _act_name.triggered.connect(
            lambda: QApplication.clipboard().setText(name))
        menu.addAction(_act_name)
        if ext and ext in getattr(self, "_type_exts", []):
            menu.addSeparator()
            _act_filter = Action(tr("gamedata.show_only", type=ext))
            _act_filter.triggered.connect(
                lambda e=ext: self._set_type_filter(e))
            menu.addAction(_act_filter)
        menu.exec(self._table.viewport().mapToGlobal(pos))

    def _on_asset_selected(self) -> None:
        """Kick off a background read of the clicked asset. The heavy work
        (extract / decompress / decode / parse) runs on a worker thread;
        results land in _on_preview_ready, so the UI can never freeze."""
        ref = self._selected_ref()
        if not ref or not ref[0]:
            return
        self._start_preview(*ref)

    def _start_preview(self, path: str, rowid: int | None = None) -> None:
        """Preview one indexed row; every action then acts on that row."""
        self._preview_ref = (path, rowid)
        self._pv_gen += 1
        # Sound from the previous asset stops here, and a decode still running
        # for it is dropped when it lands (its token is now stale).
        _t = getattr(self, "_play_timer", None)
        if _t is not None and _t.isActive():
            self._set_status(tr("gamedata.stopped",
                                name=getattr(self, "_play_name", "")), "")
        self._play_token += 1
        self._stop_playback()
        self._preview_bytes = None
        self._preview_name = os.path.basename(path)
        self._pv_extract.setEnabled(False)
        self._pv_title.setText(self._preview_name)
        self._pv_meta.setText("")
        self._show_text(tr("gamedata.reading"), wrap=True)

        th = QThread(self)
        w = _PreviewWorker(
            self._index_path,
            str(self._game_dir) if self._game_dir else "",
            path, self._pv_gen, self._PREVIEW_SIZE_LIMIT,
            self._TABLE_SIZE_LIMIT, self._IMAGE_SIZE_LIMIT,
            self._PREVIEW_TEXT_CAP, self._PREVIEW_HEX_CAP, rowid=rowid)
        w.moveToThread(th)
        th.started.connect(w.run)
        w.ready.connect(self._on_preview_ready)
        w.ready.connect(th.quit)
        w.ready.connect(w.deleteLater)
        th.finished.connect(th.deleteLater)
        job = (th, w)
        self._pv_jobs.append(job)
        th.finished.connect(
            lambda job=job: job in self._pv_jobs and self._pv_jobs.remove(job))
        th.start()

    def _on_preview_ready(self, res: dict) -> None:
        if res.get("gen") != self._pv_gen:
            return   # a newer selection superseded this result
        self._reset_maker()   # clear any staged edits/controls from a prior asset
        self._stop_video()    # stop + hide any video playing from a prior asset
        # Image-only button; _show_image re-shows it, every other branch leaves
        # it hidden.
        self._pv_saveimg_btn.setVisible(False)
        row = res.get("row")
        if row and res.get("copies", 1) > 1:
            # The same path in several archives (one per language, texture
            # tier...): name the copy shown so the rows can be told apart.
            self._pv_title.setText(
                f"{os.path.basename(res.get('path', ''))}  ·  "
                + tr("gamedata.in_archive", archive=row["archive"]))
        meta = ""
        if row:
            flags = []
            if row["compressed"]:
                flags.append("LZ4")
            if row["encrypted"]:
                flags.append(tr("gamedata.encrypted"))
            meta = "  ·  ".join((
                row["ext"],
                tr("gamedata.bytes", n=f"{int(row['orig_size']):,}"),
                tr("gamedata.in_archive", archive=row["archive"]),
                ", ".join(flags) or tr("gamedata.stored_raw")))
        kind = res.get("kind")

        if kind == "table":
            total = res.get("total", 0)
            shown = len(res.get("rows", []))
            self._pv_meta.setText(
                tr("gamedata.data_table", table=res.get("table", ""))
                + "  ·  "
                + tr("gamedata.records_first" if shown < total
                     else "gamedata.records", n=f"{total:,}",
                     shown=f"{shown:,}")
                + f"{_table_note(res)}\n{res.get('path', '')}")
            cols = res.get("cols", [])
            self._show_grid(
                cols, res.get("rows", []),
                read_only_from=(cols.index(WORLD_POS) + 1
                                if WORLD_POS in cols else 2)
                if res.get("values_read_only") else None)
            self._pv_extract.setEnabled(True)
            self._enable_table_editing(
                res.get("table", ""), res.get("cols", []),
                res.get("schema"))
            self._gear_stats = res.get("gear_stats") or {}
            self._update_gear_button()
            return

        if kind == "header":
            total = res.get("total", 0)
            shown = len(res.get("rows", []))
            self._pv_meta.setText(
                "  ·  ".join((
                    tr("gamedata.table_header"),
                    tr("gamedata.entries_first" if shown < total
                       else "gamedata.entries", n=f"{total:,}",
                       shown=f"{shown:,}"),
                    tr("gamedata.key_size", n=res.get("key_size", "?"))))
                + "\n" + tr("gamedata.table_header_note")
                + (f"\n{meta}" if meta else "")
                + f"\n{res.get('path', '')}")
            self._show_grid(
                [tr("gamedata.head_key"), tr("gamedata.head_name"),
                 tr("gamedata.head_offset"), tr("gamedata.head_size")],
                res.get("rows", []))
            self._pv_extract.setEnabled(True)
            return

        if kind == "image":
            img = res.get("img", {})
            self._pv_meta.setText(
                f"{tr('gamedata.texture')}  ·  {img.get('orig_w', '?')}×"
                f"{img.get('orig_h', '?')}  ·  {img.get('mode', '')}"
                + (f"  ·  {meta}" if meta else "")
                + f"\n{res.get('path', '')}")
            self._show_image(img.get("png", b""))
            self._pv_extract.setEnabled(True)
            return

        if kind == "video":
            self._pv_meta.setText(
                tr("gamedata.video") + (f"  ·  {meta}" if meta else "")
                + f"\n{res.get('path', '')}")
            self._show_video(res)
            self._pv_extract.setEnabled(True)
            return

        self._pv_meta.setText(f"{meta}\n{res.get('path', '')}" if meta
                              else res.get("path", ""))
        if kind == "text":
            body = res.get("text", "")
            if res.get("truncated"):
                body += "\n\n… " + tr("gamedata.truncated")
            self._show_text(body, wrap=True)
            self._pv_extract.setEnabled(True)
        elif kind == "schema":
            self._show_schema(res)
            self._pv_extract.setEnabled(True)
        elif kind == "outline":
            strings = res.get("strings", [])
            self._show_text(
                tr("gamedata.outline", n=res.get("nstr", len(strings)),
                   extract=tr("gamedata.extract_raw"))
                + "\n\n" + "\n".join(strings),
                wrap=True)
            self._pv_extract.setEnabled(True)
        elif kind == "struct":
            self._show_struct(res)
            self._pv_extract.setEnabled(True)
        elif kind == "audio":
            self._show_audio(res)
            self._pv_extract.setEnabled(True)
        elif kind == "hex":
            self._show_text(
                tr("gamedata.binary") + "\n\n" + res.get("text", ""),
                wrap=False)
            self._pv_extract.setEnabled(True)
        elif kind == "toobig":
            self._show_text(
                tr("gamedata.too_large") + "\n"
                + tr("gamedata.too_large_extract",
                     extract=tr("gamedata.extract_raw")), wrap=True)
            self._pv_extract.setEnabled(True)
        elif kind == "meta":
            self._show_text(tr("gamedata.no_folder_no_bytes"), wrap=True)
        else:  # error
            self._show_text(
                tr("gamedata.asset_not_read") + "\n"
                + localize(res.get("error", "")), wrap=True)

    def _show_text(self, text: str, *, wrap: bool) -> None:
        self._pv_grid.setVisible(False)
        self._pv_img_scroll.setVisible(False)
        self._pv_3d_btn.setVisible(False)
        self._pv_play_btn.setVisible(False)
        self._pv_export_btn.setVisible(False)
        self._pv_getvgm_btn.setVisible(False)
        self._pv_text.setVisible(True)
        self._pv_text.setLineWrapMode(
            self._pv_text.LineWrapMode.WidgetWidth if wrap
            else self._pv_text.LineWrapMode.NoWrap)
        self._pv_text.setPlainText(text)

    def _show_video(self, res: dict) -> None:
        # Hide the other preview views, write the clip to a temp .mp4 and play.
        self._pv_text.setVisible(False)
        self._pv_grid.setVisible(False)
        self._pv_img_scroll.setVisible(False)
        self._pv_3d_btn.setVisible(False)
        self._pv_saveimg_btn.setVisible(False)
        self._pv_play_btn.setVisible(False)
        self._pv_export_btn.setVisible(False)
        self._pv_getvgm_btn.setVisible(False)
        if not self._video_ok:
            self._pv_text.setVisible(True)
            _why = getattr(self, "_video_err", "")
            self._pv_text.setPlainText(
                tr("gamedata.no_video", extract=tr("gamedata.extract_raw"))
                + (f"\n\n({_why})" if _why else ""))
            return
        import os as _os
        import tempfile as _tf
        from PySide6.QtCore import QUrl
        try:
            fd, tmp = _tf.mkstemp(suffix=".mp4", prefix="cdumm_vid_")
            with _os.fdopen(fd, "wb") as fh:
                fh.write(res.get("data", b""))
            self._pv_vtemp = tmp
            self._pv_video.setVisible(True)
            self._pv_vrow.setVisible(True)
            self._say_video_playing(True)
            self._pv_player.setSource(QUrl.fromLocalFile(tmp))
            self._pv_player.play()
        except Exception as e:  # noqa: BLE001
            self._pv_text.setVisible(True)
            self._pv_text.setPlainText(
                tr("gamedata.video_failed", error=e))

    def _stop_video(self) -> None:
        """Stop playback, hide the video widgets and delete the temp clip.
        Safe to call whether or not a video is showing (or supported)."""
        if not getattr(self, "_video_ok", False):
            return
        try:
            from PySide6.QtCore import QUrl
            self._pv_player.stop()
            self._pv_player.setSource(QUrl())
        except Exception:  # noqa: BLE001
            pass
        self._pv_video.setVisible(False)
        self._pv_vrow.setVisible(False)
        if getattr(self, "_pv_vtemp", None):
            try:
                import os as _os
                _os.unlink(self._pv_vtemp)
            except OSError:
                pass
            self._pv_vtemp = None

    def _on_video_playpause(self) -> None:
        if not getattr(self, "_video_ok", False):
            return
        from PySide6.QtMultimedia import QMediaPlayer as _MP
        if self._pv_player.playbackState() == _MP.PlaybackState.PlayingState:
            self._pv_player.pause()
            self._say_video_playing(False)
        else:
            self._pv_player.play()
            self._say_video_playing(True)

    def _on_video_error(self, error, message: str = "") -> None:
        """Qt Multimedia couldn't open or decode the clip. Without this the
        pane stayed a black box with "Pause" and no word of what went wrong."""
        if not getattr(self, "_video_ok", False) or not self._pv_vtemp:
            return   # no clip of ours is loaded (e.g. the source was cleared)
        from PySide6.QtMultimedia import QMediaPlayer as _MP
        if error == _MP.Error.NoError:
            return
        logger.info("video preview failed: %s (%s)", message, error)
        self._pv_player.stop()
        self._pv_video.setVisible(False)
        self._pv_vrow.setVisible(False)
        self._pv_text.setVisible(True)
        self._pv_text.setLineWrapMode(self._pv_text.LineWrapMode.WidgetWidth)
        self._pv_text.setPlainText(
            (tr("gamedata.video_error_why", error=message) if message
             else tr("gamedata.video_error"))
            + "\n\n" + tr("gamedata.video_extract",
                          extract=tr("gamedata.extract_raw")))

    def _on_video_pos(self, pos: int) -> None:
        if getattr(self, "_video_ok", False) and not self._pv_vslider.isSliderDown():
            self._pv_vslider.setValue(pos)

    def _show_struct(self, res: dict) -> None:
        total = res.get("total_words", 0)
        shown = res.get("shown", 0)
        trailing = res.get("trailing", 0)
        counts = [tr("gamedata.words", n=f"{total:,}")]
        if shown < total:
            counts.append(tr("gamedata.first_of", shown=f"{shown:,}",
                             n=f"{total:,}"))
        if trailing:
            counts.append(tr("gamedata.trailing_bytes", n=trailing))
        fmt = res.get("format")
        self._pv_meta.setText(
            (tr("gamedata.format", format=localize(fmt)) + "  "
             if fmt else "")
            + tr("gamedata.struct_note") + f"  ({' · '.join(counts)})\n"
            + self._pv_meta.text())
        cols = [tr("gamedata.col_offset"), tr("gamedata.col_bytes"),
                "UInt32", "Int32", "Float32", "ASCII", ""]
        key = tr("gamedata.head_key")
        rows = [[r[0], r[1], r[2], r[3], r[4], r[5], key if r[6] else ""]
                for r in res.get("rows", [])]
        self._show_grid(cols, rows)

    def _show_schema(self, res: dict) -> None:
        fields = res.get("fields", [])
        objects = res.get("objects", [])
        refs = res.get("refs", [])
        rows = []
        last_obj = None
        for obj, name, typ in fields:            # object name only on its first
            rows.append([obj if obj != last_obj else "", name, typ])
            last_obj = obj
        if refs:                                 # asset references / values
            rows.append(["", "", ""])
            rows.append([tr("gamedata.references", n=len(refs)), "", ""])
            for r in refs:
                rows.append(["", r, ""])
        note = tr("gamedata.schema_refs" if refs else "gamedata.schema",
                  fields=res.get("nfields", len(fields)),
                  objects=len(objects), refs=len(refs))
        self._pv_meta.setText(
            f"{note} {tr('gamedata.schema_note')}\n" + self._pv_meta.text())
        self._show_grid([tr("gamedata.col_object"), tr("gamedata.col_field"),
                         tr("gamedata.type")], rows)

    def _show_audio(self, res: dict) -> None:
        a = res.get("audio", {})
        has_vgm = res.get("vgmstream", False)
        if a.get("kind") == "wem":
            dur = a.get("duration")
            title = tr("gamedata.wem")
            facts = (
                (tr("gamedata.codec"), a.get("codec")),
                (tr("gamedata.channels"), a.get("channels")),
                (tr("gamedata.sample_rate"), f"{a.get('sample_rate', 0):,} Hz"),
                (tr("gamedata.audio_bytes"), f"{a.get('data_bytes', 0):,}"),
                (tr("gamedata.duration"), f"{dur:.2f} s" if dur
                 else tr("gamedata.duration_later")),
                (tr("gamedata.chunks"), ", ".join(a.get("chunks", []))))
            playable = has_vgm
        else:  # .bnk SoundBank
            _ns = a.get('embedded_streams', 0)
            title = tr("gamedata.bnk")
            facts = (
                (tr("gamedata.bank_version"), a.get("bank_version")),
                (tr("gamedata.sections"), ", ".join(a.get("sections", []))),
                (tr("gamedata.embedded"), _ns))
            # A bank that carries embedded audio (DIDX/DATA) is playable —
            # vgmstream decodes its first embedded sound. Banks with no streams
            # (event / metadata only) have nothing to play.
            playable = has_vgm and _ns > 0
        width = max(len(name) for name, _v in facts) + 3
        body = f"{title}\n\n" + "".join(
            f"{name:<{width}}{value}\n" for name, value in facts)
        note = "\n" + tr("gamedata.wwise") + "\n"
        can_play = playable and self._audio_backend is not None
        ui = {"play": "▶ " + tr("gamedata.play"),
              "enable": tr("gamedata.enable_audio")}
        if has_vgm:
            note += tr("gamedata.play_bank" if a.get("kind") != "wem"
                       and playable else "gamedata.play_wem", **ui)
            if playable and not can_play:
                note += "\n" + tr("gamedata.no_player")
        else:
            note += tr(
                "gamedata.needs_vgmstream", **ui,
                exe="vgmstream-cli.exe" if IS_WINDOWS else "vgmstream-cli",
                folder=game_index.vgmstream_install_dir())
        self._show_text(body + note, wrap=True)
        self._pv_play_btn.setVisible(True)
        self._pv_play_btn.setEnabled(can_play)
        self._pv_export_btn.setVisible(True)
        self._pv_export_btn.setEnabled(playable)
        self._pv_getvgm_btn.setVisible(not has_vgm)   # one-click auto-install

    def _show_image(self, png: bytes) -> None:
        self._pv_text.setVisible(False)
        self._pv_grid.setVisible(False)
        self._pv_play_btn.setVisible(False)
        self._pv_export_btn.setVisible(False)
        self._pv_getvgm_btn.setVisible(False)
        self._pv_img_scroll.setVisible(True)
        self._pv_qimage = QImage.fromData(png, "PNG") if png else None
        _has_img = self._pv_qimage is not None and not self._pv_qimage.isNull()
        self._pv_3d_btn.setVisible(_has_img and self._qt3d_ok)
        self._pv_saveimg_btn.setVisible(_has_img)
        pm = QPixmap()
        if png:
            pm.loadFromData(png, "PNG")
        # Fit to the pane width (preserve aspect); the scroll area handles
        # anything taller than the viewport.
        avail = self._pv_img_scroll.viewport().width() or 600
        if not pm.isNull() and pm.width() > avail:
            pm = pm.scaledToWidth(
                avail, Qt.TransformationMode.SmoothTransformation)
        self._pv_image.setPixmap(pm)

    # ── Mod maker (Format 3) ─────────────────────────────────────────
    def _reset_maker(self) -> None:
        """Clear staged edits + hide maker controls (called every preview)."""
        self._pv_table = None
        self._pv_cols = []
        self._pv_schema = None
        self._mm_editable_cols = {}
        self._pending_edits = {}
        self._gear_stats = {}
        for w in (getattr(self, "_mm_status", None),
                  getattr(self, "_mm_make_btn", None),
                  getattr(self, "_mm_export_btn", None),
                  getattr(self, "_mm_gear_btn", None)):
            if w is not None:
                w.setVisible(False)
        grid = getattr(self, "_pv_grid", None)
        if grid is not None:
            try:
                grid.setEditTriggers(grid.EditTrigger.NoEditTriggers)
            except Exception:  # noqa: BLE001
                pass

    def _enable_table_editing(self, table: str, cols: list,
                              schema=None) -> None:
        """Make verified fixed-width cells of the just-shown table editable
        and reveal the maker controls. Stays read-only (no controls) when the
        table has no curated/verified fixed-width fields — so a guessed byte
        is never editable. ``schema`` is the one the grid was shaped with;
        without it, ``get_schema(table)``."""
        self._pv_cols = list(cols)
        if schema is None:
            try:
                from cdumm.semantic import parser as sem
                schema = sem.get_schema(table)
            except Exception:  # noqa: BLE001
                schema = None
        editable = self._editable_columns(cols, schema)
        grid = self._pv_grid
        grid.blockSignals(True)
        try:
            for r in range(grid.rowCount()):
                for c in range(grid.columnCount()):
                    it = grid.item(r, c)
                    if it is None:
                        continue
                    if c in editable and not it.data(_UNVERIFIED_ROLE):
                        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsEditable)
                        it.setData(Qt.ItemDataRole.UserRole, it.text())
                    else:
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        finally:
            grid.blockSignals(False)
        if not editable:
            grid.setEditTriggers(grid.EditTrigger.NoEditTriggers)
            return
        grid.setEditTriggers(grid.EditTrigger.DoubleClicked)
        self._pv_table = table
        self._pv_schema = schema
        self._mm_editable_cols = editable
        self._mm_status.setVisible(True)
        self._mm_make_btn.setVisible(True)
        self._mm_export_btn.setVisible(True)
        self._refresh_maker_buttons()

    def _editable_columns(self, cols: list, schema) -> dict:
        """Map grid column index -> FieldSpec for columns a user may edit: a
        verified (or un-gated) fixed-width scalar field that isn't in the
        masked tail and isn't a metadata column (_key / _name / world pos)."""
        from cdumm.engine.format3_builder import is_editable_scalar_field
        out: dict = {}
        if not schema:
            return out
        # A per-build layout (game 2.04) is for reading only: the writers
        # still place fields with the pre-2.04 layouts, and Apply refuses
        # on 2.04, so an edit made here couldn't be installed.
        if getattr(schema, "build", None):
            return out
        verified = getattr(schema, "verified_fields", None)
        by_name = {f.name: f for f in schema.fields}
        # Same masking _shape_records uses: the first field with no decodable
        # width, and everything after it, can't be trusted byte-for-byte.
        masked, hit = set(), False
        for f in schema.fields:
            if f.name in ("_key", "_name"):
                continue
            if not hit and hasattr(f, "field_type") and (
                    not getattr(f, "struct_fmt", None)
                    and not getattr(f, "type_descriptor", None)
                    and f.field_type != "CString"):
                hit = True
            if hit:
                masked.add(f.name)
        for c, name in enumerate(cols):
            if name in ("_key", "_name", WORLD_POS):
                continue
            spec = by_name.get(name)
            if spec is None or name in masked:
                continue
            # Only a curated table (verified set present) may be edited, and
            # only its verified fields — never an unproven offset. An
            # un-curated table (verified is None) exposes nothing to the maker.
            if verified is None or name not in verified:
                continue
            if is_editable_scalar_field(spec):
                out[c] = spec
        return out

    def _on_grid_cell_edited(self, item) -> None:
        """Stage a verified-cell edit as a FieldEdit, validated against the
        field type. Reverts the cell (to its original) on invalid input."""
        if item is None or not self._pv_table:
            return
        c = item.column()
        spec = self._mm_editable_cols.get(c)
        if spec is None:
            return
        from cdumm.engine.format3_builder import FieldEdit, parse_scalar_value
        grid = self._pv_grid
        r = item.row()
        key_item = grid.item(r, 0)
        name_item = grid.item(r, 1)
        try:
            key = int(str(key_item.text()).strip()) if key_item else 0
        except (ValueError, AttributeError):
            key = 0
        entry = name_item.text() if name_item else ""
        field = self._pv_cols[c] if c < len(self._pv_cols) else spec.name
        try:
            new_val = parse_scalar_value(spec, item.text())
        except (ValueError, TypeError):
            bad = item.text()
            orig = item.data(Qt.ItemDataRole.UserRole)
            grid.blockSignals(True)
            item.setText("" if orig is None else str(orig))
            grid.blockSignals(False)
            self._flash_maker(
                tr("gamedata.bad_value", value=bad, field=field), error=True)
            return
        self._pending_edits[(key, field)] = FieldEdit(
            target=f"{self._pv_table}.pabgb", entry=entry, key=key,
            field=field, new=new_val,
            old=item.data(Qt.ItemDataRole.UserRole))
        self._refresh_maker_buttons()

    def _refresh_maker_buttons(self) -> None:
        n = len(self._pending_edits)
        self._mm_make_btn.setEnabled(n > 0)
        self._mm_export_btn.setEnabled(n > 0)
        self._mm_make_btn.setText(
            tr("gamedata.make_from_n_edits", n=n) if n
            else tr("gamedata.make_from_edits"))
        base = tr("gamedata.editable")
        self._mm_status.setText(
            base if n == 0 else f"{tr('gamedata.pending', n=n)}  {base}")

    def _flash_maker(self, msg: str, error: bool = False) -> None:
        try:
            from qfluentwidgets import InfoBar, InfoBarPosition
            fn = InfoBar.warning if error else InfoBar.success
            fn(tr("gamedata.mod_maker"), msg, duration=6000,
               position=InfoBarPosition.TOP, parent=self)
        except Exception:  # noqa: BLE001
            if getattr(self, "_mm_status", None) is not None:
                self._mm_status.setText(msg)

    def _mm_prompt_name(self, purpose: str) -> "str | None":
        from PySide6.QtWidgets import QInputDialog
        default = tr("gamedata.name_edits", table=self._pv_table) \
            if self._pv_table else tr("gamedata.name_my_mod")
        name, ok = QInputDialog.getText(
            self, purpose, tr("gamedata.mod_name"), text=default)
        name = (name or "").strip()
        return name if (ok and name) else None

    def _on_make_mod(self) -> None:
        if not self._pending_edits:
            return
        if not (self._game_dir and self._db and self._snapshot
                and self._deltas_dir):
            self._flash_maker(tr("gamedata.set_folder_first"), error=True)
            return
        name = self._mm_prompt_name(tr("gamedata.make_from_edits_title"))
        if not name:
            return
        from cdumm.engine.format3_builder import create_mod_from_edits
        try:
            res = create_mod_from_edits(
                list(self._pending_edits.values()), title=name,
                game_dir=self._game_dir, db=self._db,
                snapshot=self._snapshot, deltas_dir=self._deltas_dir)
        except Exception as e:  # noqa: BLE001
            self._flash_maker(tr("gamedata.mod_not_created", error=e),
                              error=True)
            return
        if getattr(res, "error", None):
            self._flash_maker(localize(res.error), error=True)
            return
        n = len(self._pending_edits)
        self._pending_edits = {}
        self._refresh_maker_buttons()
        self._flash_maker(
            tr("gamedata.mod_created", name=name, n=n,
               mods=tr("maker.mods_tab"), apply=tr("health_check.apply")),
            error=False)

    def _on_export_field_json(self) -> None:
        if not self._pending_edits:
            return
        name = self._mm_prompt_name(tr("gamedata.export_json_title"))
        if not name:
            return
        path, _sel = QFileDialog.getSaveFileName(
            self, tr("gamedata.export_mod"), f"{name}.field.json",
            f"{tr('gamedata.format3_file')} (*.field.json *.json)")
        if not path:
            return
        from cdumm.engine.format3_builder import (build_format3_json,
                                                  write_field_json)
        try:
            mod = build_format3_json(
                list(self._pending_edits.values()), title=name)
            write_field_json(mod, path)
        except Exception as e:  # noqa: BLE001
            self._flash_maker(tr("gamedata.export_failed", error=e),
                              error=True)
            return
        self._flash_maker(
            tr("gamedata.exported", n=len(self._pending_edits),
               file=os.path.basename(path)), error=False)

    # ── gear-stat editor ─────────────────────────────────────────────
    def _selected_record_key(self) -> "int | None":
        """Record key of the selected grid row (column 0), or None."""
        grid = self._pv_grid
        r = grid.currentRow()
        if r < 0:
            return None
        cell = grid.item(r, 0)
        try:
            return int(str(cell.text()).strip()) if cell else None
        except (ValueError, AttributeError):
            return None

    def _update_gear_button(self) -> None:
        """Show 'Edit gear stats…' only for a row that actually has stats."""
        btn = getattr(self, "_mm_gear_btn", None)
        if btn is None:
            return
        key = self._selected_record_key()
        btn.setVisible(key is not None and key in self._gear_stats)

    def _get_stat_names(self) -> dict:
        """Stat id -> name, from the game's own statusinfo table.

        Read from the installed game rather than a hardcoded map, because a
        hardcoded map is exactly what rots when the game patches. Falls back
        to the CD 1.13 snapshot when the game isn't reachable.
        """
        if self._stat_names is None:
            from cdumm.engine.stat_names import load_stat_names
            try:
                self._stat_names = load_stat_names()
            except Exception:  # noqa: BLE001 — names are a nicety, not the data
                logger.exception("could not read stat names from the game")
                self._stat_names = {}
        return self._stat_names

    def _on_edit_gear_stats(self) -> None:
        """Edit the selected item's gear stats, staging each change as a
        Format 3 edit on that stat's exact nested path."""
        key = self._selected_record_key()
        stats = self._gear_stats.get(key) if key is not None else None
        if not stats:
            self._flash_maker(tr("gamedata.gear_select"), error=True)
            return
        grid = self._pv_grid
        name_cell = grid.item(grid.currentRow(), 1)
        entry = name_cell.text() if name_cell else ""

        edits = self._prompt_gear_stats(
            entry or tr("gamedata.gear_item", number=key), stats)
        if not edits:
            return
        from cdumm.engine.format3_builder import FieldEdit
        target = f"{self._pv_table}.pabgb"
        for stat, new in edits:
            # Keyed by path, so each tier is its own edit. The old editor
            # keyed by stat id and could only ever write one of them.
            self._pending_edits[(key, stat.path)] = FieldEdit(
                target=target, entry=entry, key=key, field=stat.path,
                new=new, old=stat.value)
        self._refresh_maker_buttons()
        self._flash_maker(
            tr("gamedata.gear_staged", n=len(edits), item=entry or key),
            error=False)

    def _prompt_gear_stats(self, title: str, stats: list) -> list:
        """Modal editor for one item's stats. Returns ``[(GearStat, new)]``
        for the values the user actually changed.

        Every occurrence gets its own row — base and each enhancement tier —
        because they are separate values in the file. Editing one does not
        touch the others, and the dialog says so rather than hiding it.
        """
        from PySide6.QtWidgets import (QAbstractItemView, QDialog,
                                       QDialogButtonBox, QHeaderView, QLabel,
                                       QTableWidget, QTableWidgetItem,
                                       QVBoxLayout)
        from cdumm.engine.stat_names import stat_label

        names = self._get_stat_names()
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("gamedata.gear_title", item=title))
        dlg.resize(560, 460)
        outer = QVBoxLayout(dlg)
        blurb = QLabel(tr("gamedata.gear_note") + "\n"
                       + tr("gamedata.gear_note_rows"))
        blurb.setWordWrap(True)
        outer.addWidget(blurb)

        tbl = QTableWidget(len(stats), 3, dlg)
        tbl.setHorizontalHeaderLabels([
            tr("gamedata.gear_stat"), tr("gamedata.gear_where"),
            tr("gamedata.gear_value")])
        tbl.verticalHeader().hide()
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for row, s in enumerate(stats):
            for col, text in ((0, stat_label(s.stat, names)),
                              (1, localize(s.where))):
                cell = QTableWidgetItem(text)
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled)   # read-only
                tbl.setItem(row, col, cell)
            val = QTableWidgetItem(str(s.value))
            val.setData(Qt.ItemDataRole.UserRole, s.value)
            tbl.setItem(row, 2, val)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        outer.addWidget(tbl, 1)

        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(tr("maker.ok"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(
            tr("main.cancel"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        outer.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return []

        out = []
        for row, s in enumerate(stats):
            cell = tbl.item(row, 2)
            text = (cell.text() if cell else "").strip()
            if not text:
                continue
            try:
                new = int(text)
            except ValueError:
                self._flash_maker(
                    tr("gamedata.gear_not_whole", value=text,
                       stat=stat_label(s.stat, names),
                       where=localize(s.where)), error=True)
                continue
            if not (-(2 ** 63) <= new < 2 ** 63):
                self._flash_maker(
                    tr("gamedata.gear_out_of_range",
                       stat=stat_label(s.stat, names),
                       where=localize(s.where)), error=True)
                continue
            if new != s.value:
                out.append((s, new))
        return out

    def _show_grid(self, cols: list, rows: list,
                   read_only_from: int | None = None) -> None:
        """Fill the grid. Columns from ``read_only_from`` on hold decoded
        values that can be read but not edited: greyed, with a tooltip."""
        self._pv_text.setVisible(False)
        self._pv_img_scroll.setVisible(False)
        self._pv_3d_btn.setVisible(False)
        self._pv_play_btn.setVisible(False)
        self._pv_export_btn.setVisible(False)
        self._pv_getvgm_btn.setVisible(False)
        self._pv_grid.setVisible(True)
        self._pv_grid.clear()
        self._pv_grid.setColumnCount(len(cols))
        self._pv_grid.setHorizontalHeaderLabels(
            [tr("gamedata.world_pos") if c == WORLD_POS else str(c)
             for c in cols])
        self._pv_grid.setRowCount(len(rows))
        grey = QColor("#8A8F98")
        unverified, tip = tr("gamedata.unverified"), tr(_READ_ONLY_TIP)
        for r, rowvals in enumerate(rows):
            for c, v in enumerate(rowvals):
                it = QTableWidgetItem(unverified if v == UNVERIFIED else v)
                if v == UNVERIFIED:
                    it.setData(_UNVERIFIED_ROLE, True)
                if read_only_from is not None and c >= read_only_from:
                    it.setForeground(grey)
                    it.setToolTip(tip)
                self._pv_grid.setItem(r, c, it)
        if read_only_from is not None:
            for c in range(read_only_from, len(cols)):
                hi = self._pv_grid.horizontalHeaderItem(c)
                if hi is not None:
                    hi.setToolTip(tip)
        # Auto-size only for narrow tables; wide ones (e.g. iteminfo's 113
        # fields) keep a default width and scroll, so sizing stays instant.
        if len(cols) <= 25:
            try:
                self._pv_grid.resizeColumnsToContents()
            except Exception:  # noqa: BLE001
                pass
        else:
            for c in range(len(cols)):
                self._pv_grid.setColumnWidth(c, 130)

    def _on_view_3d(self) -> None:
        """Open the current texture on a rotatable sphere/cube (pop-up).

        Qt3DWindow creates a native OpenGL window; doing that *inside* this
        click handler triggers a COM input-synchronous crash
        (0x8001010d / RPC_E_CANTCALLOUT_ININPUTSYNCCALL) in the packaged
        build — a hard native crash the try/except below can't catch. Defer to
        the next event-loop tick so the click event finishes dispatching first.
        """
        if self._pv_qimage is None or self._pv_qimage.isNull():
            return
        from PySide6.QtCore import QTimer
        self._set_status(tr("gamedata.opening_3d"), "")
        QTimer.singleShot(0, self._open_3d_deferred)

    def _open_3d_deferred(self) -> None:
        if self._pv_qimage is None or self._pv_qimage.isNull():
            return
        try:
            dlg = _Texture3DView(
                self._pv_qimage,
                self._preview_name or tr("gamedata.texture_title"), self)
        except fork_policy.PolicyRefusal:
            raise
        except OSError:
            self._set_status(tr("gamedata.picture_not_saved",
                                path=self._preview_name or "texture.png"), "#BF616A")
            return
        except Exception as ex:  # noqa: BLE001 — Qt3D / GPU/driver issue
            self._set_status(tr("gamedata.no_3d", error=ex), "#BF616A")
            return
        self._pv_3d_dlg = dlg          # keep a ref so it isn't GC'd
        dlg.show()
        self._set_status("", "")

    def _on_save_image(self) -> None:
        """Save the decoded texture as a standard image the OS can open.

        PNG by default — it keeps the transparent background exactly as shown
        in the preview. JPEG is offered too (smaller, but no transparency, so
        transparent areas are flattened onto white).
        """
        img = self._pv_qimage
        if img is None or img.isNull():
            return
        base = os.path.splitext(self._preview_name or "texture")[0]
        start = os.path.join(os.path.expanduser("~"), base + ".png")
        path, _sel = QFileDialog.getSaveFileName(
            self, tr("gamedata.save_picture_title"), start,
            f"{tr('gamedata.png_file')} (*.png);;"
            f"{tr('gamedata.jpeg_file')} (*.jpg *.jpeg)")
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        is_jpeg = ext in (".jpg", ".jpeg")
        out = img
        if is_jpeg and img.hasAlphaChannel():
            # JPEG has no alpha — flatten onto white so transparent regions
            # don't turn black.
            from PySide6.QtGui import QPainter, QColor
            out = QImage(img.size(), QImage.Format.Format_RGB32)
            out.fill(QColor("white"))
            p = QPainter(out)
            p.drawImage(0, 0, img)
            p.end()
        try:
            _write_picture(out, path, is_jpeg)
            ok = True
        except OSError:
            ok = False
        base_meta = self._pv_meta.text()
        self._pv_meta.setText(
            tr("gamedata.picture_saved" if ok else
               "gamedata.picture_not_saved", path=path) + "\n" + base_meta)

    def _extract_raw(self) -> None:
        """Save the previewed asset's real (decoded) bytes to a file."""
        if not self._preview_ref:
            return
        path, rowid = self._preview_ref
        data = self._preview_bytes
        if data is None:                       # large asset — extract on demand
            try:
                con = game_index.connect_readonly(self._index_path)
                try:
                    data = game_index.extract_asset(
                        con, path, str(self._game_dir), rowid=rowid)
                finally:
                    con.close()
            except Exception as ex:  # noqa: BLE001
                self._set_status(tr("gamedata.extract_failed", error=ex),
                                 "#BF616A")
                return
        default = os.path.join(
            os.path.expanduser("~"),
            self._preview_name or os.path.basename(path))
        out, _ = QFileDialog.getSaveFileName(
            self, tr("gamedata.save_asset"), default,
            f"{tr('gamedata.all_files')} (*.*)")
        if not out:
            return
        try:
            with open(out, "wb") as f:
                f.write(data)
            self._set_status(tr("gamedata.saved_bytes", n=f"{len(data):,}",
                                path=out), "#2E7D32")
        except Exception as ex:  # noqa: BLE001
            self._set_status(tr("gamedata.save_failed", error=ex), "#BF616A")

    # ── Wwise audio playback / export (via bundled vgmstream) ─────────
    def _audio_wav(self, path: str, rowid: int | None = None) -> str | None:
        """Decode the previewed .wem to a temp WAV via vgmstream. Returns the
        temp path or None (with a status message) on failure."""
        data = self._preview_bytes
        if data is None:                       # large asset — read on demand
            try:
                con = game_index.connect_readonly(self._index_path)
                try:
                    data = game_index.extract_asset(
                        con, path, str(self._game_dir), rowid=rowid)
                finally:
                    con.close()
            except Exception as ex:  # noqa: BLE001
                self._set_status(tr("gamedata.read_failed", error=ex),
                                 "#BF616A")
                return None
        import tempfile
        fd, wav = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        if not game_index.convert_to_wav(
                data, wav, os.path.splitext(path)[1] or ".wem"):
            self._set_status(tr("gamedata.audio_not_decoded"), "#BF616A")
            try:
                os.unlink(wav)
            except OSError:
                pass
            return None
        return wav

    def _on_play_audio(self) -> None:
        """Decode the .wem off the UI thread (vgmstream is a subprocess and
        froze the window if run inline), then play + show a live timer."""
        if not self._preview_ref:
            return
        path, rowid = self._preview_ref
        self._play_token += 1
        token = self._play_token
        name = self._preview_name or os.path.basename(path)
        self._stop_playback()                 # halt any current sound + timer
        self._pv_play_btn.setEnabled(False)
        self._set_status(tr("gamedata.decoding", name=name), "")
        th = QThread(self)
        w = _AudioDecodeWorker(
            self._index_path,
            str(self._game_dir) if self._game_dir else "",
            path, self._preview_bytes, name, token, rowid=rowid)
        w.moveToThread(th)
        th.started.connect(w.run)
        w.done.connect(self._on_audio_decoded)
        w.done.connect(th.quit)
        w.done.connect(w.deleteLater)
        th.finished.connect(th.deleteLater)
        job = (th, w)
        self._pv_jobs.append(job)
        th.finished.connect(
            lambda job=job: job in self._pv_jobs and self._pv_jobs.remove(job))
        th.start()

    def _on_audio_decoded(self, res: dict) -> None:
        if res.get("token") != self._play_token:
            # a newer Play (or a different asset) superseded this — drop the
            # stale temp WAV so decodes don't pile up in %TEMP%.
            if res.get("wav"):
                try:
                    os.unlink(res["wav"])
                except OSError:
                    pass
            return
        self._pv_play_btn.setEnabled(True)
        if res.get("error"):
            self._set_status(res["error"], "#BF616A")
            return
        self._start_playback(
            res.get("wav"), res.get("name", ""), res.get("dur", 0.0))

    def _start_playback(self, wav: str, name: str, dur: float) -> None:
        backend = self._audio_backend
        try:
            if backend == "winsound":          # Windows
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)  # stop any prior
                winsound.PlaySound(
                    wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
            elif backend == "afplay":          # macOS: no winsound there
                import shutil
                self._stop_playback()
                self._play_proc = subprocess.Popen(
                    [shutil.which("afplay") or "afplay", wav],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
            elif backend == "qt":
                from PySide6.QtCore import QUrl
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
                if self._qt_audio is None:
                    self._qt_audio = QMediaPlayer(self)
                    self._qt_audio.setAudioOutput(QAudioOutput(self._qt_audio))
                self._qt_audio.setSource(QUrl.fromLocalFile(wav))
                self._qt_audio.play()
            else:
                raise RuntimeError(tr("gamedata.no_player_export"))
        except Exception as ex:  # noqa: BLE001
            self._set_status(tr("gamedata.playback_failed", error=ex),
                             "#BF616A")
            return
        import time
        from PySide6.QtCore import QTimer
        self._play_name = name
        self._play_dur = float(dur or 0.0)
        self._play_started = time.monotonic()
        if getattr(self, "_play_timer", None) is None:
            self._play_timer = QTimer(self)
            self._play_timer.setInterval(200)   # live countdown, 5×/second
            self._play_timer.timeout.connect(self._tick_play)
        self._play_timer.start()
        self._tick_play()                       # paint the timer immediately
        # temp WAV is left for the async player; the OS reclaims %TEMP%.

    def _tick_play(self) -> None:
        import time
        dur = getattr(self, "_play_dur", 0.0)
        name = getattr(self, "_play_name", "")
        elapsed = time.monotonic() - getattr(
            self, "_play_started", time.monotonic())
        proc = self._play_proc
        if proc is not None and proc.poll() is not None:   # afplay exited
            code = proc.returncode
            self._stop_playback()
            if code:
                self._set_status(
                    tr("gamedata.afplay_failed", code=code), "#BF616A")
            else:
                self._set_status(tr("gamedata.finished", name=name), "")
            return
        # afplay reports its own end (above), and it starts a little after
        # Popen returns, so cutting it off at the WAV length would clip the
        # tail. Its cutoff is only a safety net for a hung afplay.
        cutoff = dur + _AFPLAY_GRACE_S if (dur and proc is not None) else dur
        if cutoff and elapsed >= cutoff:
            self._stop_playback()
            self._set_status(tr("gamedata.finished", name=name), "")
            return
        if dur:
            elapsed = min(elapsed, dur)
            self._set_status(
                f"▶ {name}   {elapsed:0.1f} / {dur:0.1f}s", "#2E7D32")
        else:
            self._set_status(f"▶ {name}   {elapsed:0.1f}s", "#2E7D32")

    def _stop_playback(self) -> None:
        """Stop the async sound + the live timer (new Play, or playback end)."""
        t = getattr(self, "_play_timer", None)
        if t is not None:
            t.stop()
        proc, self._play_proc = self._play_proc, None
        if proc is not None:
            import contextlib
            with contextlib.suppress(Exception):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=2)
        if self._qt_audio is not None:
            self._qt_audio.stop()
        if self._audio_backend == "winsound":
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:  # noqa: BLE001
                pass

    def _on_export_wav(self) -> None:
        if not self._preview_ref:
            return
        path, rowid = self._preview_ref
        wav = self._audio_wav(path, rowid)
        if not wav:
            return
        base = os.path.splitext(
            self._preview_name or os.path.basename(path))[0]
        default = os.path.join(os.path.expanduser("~"), base + ".wav")
        out, _ = QFileDialog.getSaveFileName(
            self, tr("gamedata.save_wav"), default,
            f"{tr('gamedata.wav_file')} (*.wav)")
        try:
            if out:
                import shutil
                shutil.copyfile(wav, out)
                self._set_status(tr("gamedata.saved_wav", path=out),
                                 "#2E7D32")
        except Exception as ex:  # noqa: BLE001
            self._set_status(tr("gamedata.save_failed", error=ex), "#BF616A")
        finally:
            try:
                os.unlink(wav)
            except OSError:
                pass

    def _on_get_vgmstream(self) -> None:
        """One-click: download the right vgmstream build for this OS from the
        official GitHub releases and install it into persistent app data."""
        if fork_policy.enabled():
            self._set_status(tr("gamedata.vgm_disabled"), "#BF616A")
            return
        dest = game_index.vgmstream_install_dir()
        self._pv_getvgm_btn.setEnabled(False)
        self._pv_getvgm_btn.setText("⬇  " + tr("gamedata.vgm_downloading"))
        self._set_status(tr("gamedata.vgm_from_github"), "#2E7D32")
        th = QThread(self)
        w = _VgmDownloadWorker(dest)
        w.moveToThread(th)
        th.started.connect(w.run)
        w.done.connect(self._on_vgm_downloaded)
        w.done.connect(th.quit)
        w.done.connect(w.deleteLater)
        th.finished.connect(th.deleteLater)
        job = (th, w)
        self._pv_jobs.append(job)
        th.finished.connect(
            lambda job=job: job in self._pv_jobs and self._pv_jobs.remove(job))
        th.start()

    def _on_vgm_downloaded(self, ok: bool, msg: str) -> None:
        self._pv_getvgm_btn.setEnabled(True)
        self._name_vgm_button()
        if ok:
            self._set_status(
                tr("gamedata.vgm_installed", version=msg), "#2E7D32")
            if self._preview_ref:           # re-preview → Play/Export enable
                self._start_preview(*self._preview_ref)
        else:
            self._set_status(
                tr("gamedata.vgm_failed", error=localize(msg)), "#BF616A")
