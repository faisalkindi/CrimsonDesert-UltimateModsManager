"""Preset and toggle picker dialogs for JSON mods."""

import json
import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup, QVBoxLayout, QListWidget, QListWidgetItem,
    QHBoxLayout, QCheckBox, QRadioButton, QWidget,
    QFrame,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    SingleDirectionScrollArea,
    SubtitleLabel,
)

from cdumm.engine.mod_json import on_screen, why_no_mod
from cdumm.i18n import tr

logger = logging.getLogger(__name__)


def compute_picker_labels(
    presets: list[tuple[Path, dict]],
) -> list[str]:
    """Thin wrapper around `variant_handler.compute_variant_labels`.

    Kept here so callers in the GUI layer have a single import
    surface. The canonical algorithm lives in engine/variant_handler
    so `build_variants_metadata` can use the same logic to populate
    the persisted `label` field (cog panel must show the same
    disambiguated names the picker showed).
    """
    from cdumm.engine.variant_handler import compute_variant_labels
    return compute_variant_labels(presets)


def untick_clashing(widgets: dict, clashes: list[set[int]]) -> None:
    """Make each button in ``widgets`` (index -> button) untick the ones it
    clashes with. The radio buttons of one group do that by themselves; of
    another group, the last one that fits is chosen ("None of these" if
    there is one). Where none fits, the button can't be ticked."""
    def make_room(i: int, j: int) -> bool:
        me, other = widgets[i], widgets.get(j)
        if other is None or not other.isChecked():
            return True
        if isinstance(other, QCheckBox):
            other.setChecked(False)
            return True
        if other.group() is None or other.group() is me.group():
            return True
        free = [k for k, w in widgets.items() if k not in clashes[i]
                and k != j and w.group() is other.group()]
        if free:
            widgets[free[-1]].setChecked(True)
        return bool(free)

    def follow(i: int):
        def ticked(on: bool) -> None:
            if on and not all([make_room(i, j) for j in sorted(clashes[i])]):
                widgets[i].setChecked(False)
        return ticked

    for i, w in widgets.items():
        if i < len(clashes) and clashes[i]:
            w.toggled.connect(follow(i))


def keep_first(on: list[int], clashes: list[set[int]]) -> set[int]:
    """Of the ticked ones, those that go together: the first of two that
    clash."""
    kept: set[int] = set()
    for i in on:
        if not clashes[i] & kept:
            kept.add(i)
    return kept


def _some(names: list[str], n: int = 5) -> str:
    """The first few names, and how many more there are."""
    shown = ", ".join(names[:n])
    return shown if len(names) <= n else tr(
        "preset.names_more", names=shown, count=len(names) - n)


def find_json_presets(path: Path) -> list[tuple[Path, dict]]:
    """Find all valid JSON patch files in a path.

    Returns list of (file_path, parsed_json) for each valid preset.

    Optimisation: skip parsing entirely when there's only one .json
    candidate. The caller only shows the preset picker for ``> 1``
    presets, so for single-AIO-JSON folders (the common case for
    mods like 0xNobody's stamina-and-spirit pack with 4000+ offsets)
    we'd otherwise burn 10s+ on the GUI thread parsing a file the
    picker won't display anyway. The import worker re-parses on its
    own thread via :func:`detect_json_patch` later.
    """
    if path.is_file() and path.suffix.lower() == ".json":
        candidates = [path]
    elif path.is_dir():
        import re as _re_nnnn
        _NNNN = _re_nnnn.compile(r"^\d{4}$")

        def _legit(p: Path) -> bool:
            try:
                rel = p.relative_to(path)
            except ValueError:
                return False
            return not any(
                _NNNN.match(part) or part.lower() == "meta"
                for part in rel.parts[:-1]
            )

        # Try depth 1, then depth 2, then a full rglob. First non-empty
        # result wins so the fast path stays fast for normal layouts.
        # Same NNNN/meta filter detect_json_patches_all uses so the
        # picker doesn't false-positive on extracted vanilla content.
        candidates = [p for p in sorted(path.glob("*.json")) if _legit(p)]
        if not candidates:
            candidates = [p for p in sorted(path.glob("*/*.json")) if _legit(p)]
        if not candidates:
            candidates = [p for p in sorted(path.rglob("*.json")) if _legit(p)]
    else:
        candidates = []

    if len(candidates) <= 1:
        # Picker isn't shown for ≤1 preset; don't pay the parse cost
        # on the GUI thread. Return empty so the caller proceeds
        # straight to import_handler, which parses on a worker.
        return []

    presets = []
    for f in candidates:
        try:
            with open(f, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if (isinstance(data, dict)
                    and "patches" in data
                    and isinstance(data["patches"], list)
                    and len(data["patches"]) > 0
                    and "game_file" in data["patches"][0]
                    and "changes" in data["patches"][0]
                    and why_no_mod(data) is None):
                presets.append((f, on_screen(data)))
        except Exception:
            continue

    return presets


def find_folder_variants(path: Path) -> list[Path]:
    """Find folder-based mod variants (subdirectories that each contain a mod).

    Detects patterns like:
        ModName/
            VariantA/   (contains .paz, .pamt, .json, or numbered dirs)
            VariantB/

    Returns list of variant folder paths, or empty if not a variant mod.
    Ignores numbered PAZ directories (0001/, 0036/) — those are game data, not variants.
    """
    if not path.is_dir():
        return []

    import re
    subdirs = sorted([
        d for d in path.iterdir()
        if d.is_dir() and not d.name.startswith('.') and not d.name.startswith('_')
        # Exclude NNNN-numbered game-data directories and the 'meta'
        # companion. These are destination folders the import worker
        # writes to (Barber Unlocked, Enhanced Maps etc. produce a
        # sources/<id>/0009/ + 0036/ + meta/ tree). Without this
        # filter find_folder_variants treats 0009 and 0036 as
        # 'variants' because they each contain a 0.paz, and the mod
        # gets a phantom cog post-import.
        and not re.match(r'^\d{4}$', d.name)
        and d.name.lower() != 'meta'
    ])

    if len(subdirs) < 2:
        return []

    # Check if subdirs look like mod variants (contain game files)
    variants = []
    for d in subdirs:
        has_content = False
        for f in d.rglob("*"):
            if f.is_file() and f.suffix.lower() in ('.paz', '.pamt', '.json', '.bsdiff'):
                has_content = True
                break
            if f.is_dir() and re.match(r'^\d{4}$', f.name):
                has_content = True
                break
        if has_content:
            variants.append(d)

    return variants if len(variants) >= 2 else []


def has_structural_folder_variants(path: Path, max_depth: int = 4) -> bool:
    """Whether ``path`` (or a single wrapper folder inside it) holds two
    or more variant folders, each carrying its own game content (a PAZ /
    PAMT or a numbered data dir).

    This is the race/gender/body-type structure of character-creator
    style mods (mod 837 ships HumanFemale/, GoblinMale/, OrcFemale/ ...
    each with a 0036/0.paz). Such a mod usually ALSO ships a few loose
    Format-3 ``.json`` modules at its root, which the JSON-preset picker
    would otherwise grab first and import before the variant picker ever
    runs, so the user could never pick their race (#190).

    Descends single wrapper folders (a ZIP that wraps everything in one
    ``CharacterCreator/`` directory) before checking, because
    ``find_folder_variants`` only sees the wrapper at the top level.
    Deliberately keys on folder variants only, NOT loose-file or
    Format-3 variant packs, so pure JSON variant packs (e.g. CrimsonWings'
    five ``.field.json`` levels) keep flowing through the normal
    preset-picker path.
    """
    import re
    probe = path
    for _ in range(max_depth):
        if not probe.is_dir():
            return False
        if len(find_folder_variants(probe)) >= 2:
            return True
        subs = [
            d for d in probe.iterdir()
            if d.is_dir() and not d.name.startswith(('.', '_'))
            and not re.match(r'^\d{4}$', d.name)
            and d.name.lower() != 'meta'
        ]
        if len(subs) != 1:
            return False
        probe = subs[0]  # descend the single wrapper folder and retry
    return False


def descend_to_folder_variants(path: Path, max_depth: int = 4) -> Path:
    """Return the directory that actually holds 2+ variant subfolders,
    descending single wrapper directories on the way.

    A ZIP that wraps everything in one ``Character Creator/`` directory
    otherwise hides its race/gender variant folders: the import picker
    calls ``find_folder_variants`` on the extraction root, sees only the
    lone wrapper (``find_folder_variants`` doesn't descend), and never
    offers the choice (#302, mod 837). This mirrors
    ``has_structural_folder_variants``' descent but yields the path so
    the caller can run its picker there. Returns ``path`` unchanged when
    no wrapped variant level exists, so non-wrapped mods are unaffected.
    """
    import re
    probe = path
    for _ in range(max_depth):
        if not probe.is_dir():
            break
        if len(find_folder_variants(probe)) >= 2:
            return probe
        subs = [
            d for d in probe.iterdir()
            if d.is_dir() and not d.name.startswith(('.', '_'))
            and not re.match(r'^\d{4}$', d.name)
            and d.name.lower() != 'meta'
        ]
        if len(subs) != 1:
            break
        probe = subs[0]  # descend the single wrapper folder and retry
    return path


class FolderVariantDialog(MessageBoxBase):
    """Dialog for choosing which folder(s) of a drop to import.

    Without ``pack``, ``variants`` are folders nothing says how to combine,
    so what they really change decides:
      * folders that all change the same things (or can't be read) are a
        radio group: pick one. "Allow multi-select" turns it into
        checkboxes, for when the player knows better.
      * other folders are checkboxes; ticking one unticks the ones it
        clashes with.

    With ``pack`` (cdumm.engine.mod_parts), the parts of one mod: the
    required ones are ticked and locked, alternatives are radio buttons,
    the rest are checkboxes. ``selected_parts`` holds the ticked names.

    ``ticked`` names what an earlier version of the mod had ticked (None:
    a new mod), ``known`` the parts that version had.

    ``selected_paths`` always exposes the list of picked paths. The
    legacy ``selected_path`` attribute points at the first pick (back-
    compat for callers that haven't migrated yet).
    """

    def __init__(self, variants: list[Path], parent=None, *, pack=None,
                 ticked: set[str] | None = None,
                 known: list[str] | None = None):
        super().__init__(parent)
        from cdumm.engine.mod_parts import describe, folder_clashes
        from cdumm.engine.import_handler import prettify_mod_name
        from cdumm.engine.variant_handler import (
            clash_indices,
            groups_from_clashes,
        )
        self._pack = pack
        self.selected_path: Path | None = None
        self.selected_paths: list[Path] = []
        self.selected_parts: list[str] = []
        self._allow_all = False
        ticked = {t.casefold() for t in ticked} if ticked else set()
        if pack is not None:
            self._rows = describe(pack, ticked)
            paths = {p.name: p.path for p in pack.parts}
            self._variants = [paths.get(r["filename"]) for r in self._rows]
            self._clashes = clash_indices(self._rows)
            self._multi_select = True
        else:
            self._variants = variants
            try:
                self._clashes = folder_clashes(variants)
            except Exception as e:  # noqa: BLE001 - pick one is always safe
                logger.warning("could not compare the folders: %s", e)
                n = len(variants)
                self._clashes = [set(range(n)) - {i} for i in range(n)]
            groups = groups_from_clashes(self._clashes)
            # A radio group only when it is the whole choice. Beside other
            # folders, its members are checkboxes that untick each other,
            # so none of them has to be installed.
            self._multi_select = not (
                groups and groups[0] >= 0 and len(set(groups)) == 1)
            if self._multi_select:
                groups = [-1] * len(groups)
            self._rows = [
                {"label": prettify_mod_name(v.name), "filename": v.name,
                 "group": g, "enabled": v.name.casefold() in ticked}
                for v, g in zip(variants, groups, strict=True)]
        if not any(r["enabled"] and not r.get("required")
                   and not r.get("none") for r in self._rows) and not (
                       pack and ticked):
            self._tick_defaults()
        dropped = self._drop_clashing_ticks() if pack is not None else []
        for g in {r["group"] for r in self._rows} - {-1}:
            members = [r for r in self._rows if r["group"] == g]
            on = next((r for r in members if r["enabled"]), next(
                (r for r in members if r.get("none")), members[0]))
            for r in members:
                r["enabled"] = r is on

        self._title = SubtitleLabel()
        tf = self._title.font()
        tf.setPixelSize(20)
        tf.setWeight(QFont.Weight.Bold)
        self._title.setFont(tf)
        self._title.setWordWrap(True)
        self.viewLayout.addWidget(self._title)
        self._desc = CaptionLabel()
        self._desc.setWordWrap(True)
        self.viewLayout.addWidget(self._desc)
        # The notes scroll with the list: an update of a big pack can have
        # more to say than the window has room for.
        holder = QWidget()
        inside = QVBoxLayout(holder)
        inside.setContentsMargins(0, 0, 8, 0)
        self._notes = QVBoxLayout()
        inside.addLayout(self._notes)
        self._list = QVBoxLayout()
        self._list.setSpacing(2)
        inside.addLayout(self._list)
        inside.addStretch()
        if dropped:
            self._add_note("preset.clash_unticked", dropped)
        if pack is not None and known:
            have = {r["filename"].casefold() for r in self._rows}
            new = [r["label"] for r in self._rows if not r.get("none")
                   and r["filename"].casefold()
                   not in {k.casefold() for k in known}]
            gone = [k for k in known if k.casefold() not in have]
            if new:
                self._add_note("preset.parts_new", new)
            if gone:
                self._add_note("preset.parts_gone", gone)
        if pack is not None:
            for key, names in (("preset.parts_skipped", pack.skipped),
                               ("preset.parts_unread", pack.unread),
                               ("preset.parts_left_out", pack.left_out)):
                if names:
                    self._add_note(key, list(names))
        self.viewLayout.addSpacing(8)

        from qfluentwidgets import isDarkTheme

        # Explicit theme-aware stylesheet — without this the radio text
        # inherits an unstyled color and renders white-on-white in
        # light mode (bug reported against 3.1.31a on Vaxis LoD).
        # Also setAutoFillBackground + an explicit widget background
        # to prevent the 'black dialog' rendering bug users have
        # occasionally hit on Windows 11 + PySide6 6.11 (Qt forum
        # thread: 'Most widgets obscured, covered up by black' —
        # the fix is always the same: set a background).
        _is_dark = isDarkTheme()
        _bg = "#1C2028" if _is_dark else "#FAFBFC"
        _fg = "#E2E8F0" if _is_dark else "#1A202C"
        self._muted = "#94A3B8" if _is_dark else "#5B6676"
        self._button_style = (
            "QRadioButton, QCheckBox { color: %s; padding: 8px; "
            "spacing: 8px; font-size: 14px; } "
            "QCheckBox:disabled { color: %s; } "
            "QRadioButton::indicator, QCheckBox::indicator { "
            "width: 16px; height: 16px; } "
            "QRadioButton::indicator:unchecked { border: 1px solid %s; "
            "border-radius: 8px; width: 14px; height: 14px; } "
            "QCheckBox::indicator:unchecked { border: 1px solid %s; "
            "border-radius: 3px; width: 14px; height: 14px; }"
        ) % (_fg, self._muted, self._muted, self._muted)
        try:
            self.widget.setAutoFillBackground(True)
            self.widget.setStyleSheet(
                f"QWidget {{ background: {_bg}; color: {_fg}; }}")
        except AttributeError:
            pass

        scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.setWidget(holder)
        self.viewLayout.addWidget(scroll)

        self._widgets: list[QCheckBox | QRadioButton] = []
        self._groups: dict[int, QButtonGroup] = {}
        self._warning: BodyLabel | None = None
        if pack is not None and any(r.get("overlaps") for r in self._rows):
            self._warning = BodyLabel()
            self._warning.setWordWrap(True)
            self.viewLayout.addWidget(self._warning)
        if pack is None and any(self._clashes):
            self._override_btn = PushButton(tr("preset.override_allow_multi"))
            self._override_btn.setCheckable(True)
            self._override_btn.clicked.connect(self._on_allow_all)
            self.viewLayout.addWidget(self._override_btn)
        self._fill()
        self.widget.setMinimumWidth(460)
        height = holder.sizeHint().height()
        # the title, the texts and the buttons need the rest of the window
        room = max(140, parent.window().height() - 380) if parent else 320
        scroll.setMinimumHeight(min(height, 320, room))
        scroll.setMaximumHeight(max(320, min(height, 420)))

        # Wire Install to record the chosen path before accepting. The
        # previous _on_yesButton_clicked method was never connected, so
        # selected_path stayed None even after clicking Install, and
        # callers silently treated that as Cancel.
        self.yesButton.setText(tr("main.install"))
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_yesButton_clicked)
        self.cancelButton.setText(tr("main.cancel"))

    def _add_note(self, key: str, names: list[str]) -> None:
        note = BodyLabel(tr(key, names=_some(names)))
        note.setWordWrap(True)
        # As wide as the list, however long the names in it are.
        note.setFixedWidth(450)
        note.setMinimumHeight(note.heightForWidth(450))
        if len(names) > 5:
            note.setToolTip("\n".join(names))
        self._notes.addWidget(note)

    def _drop_clashing_ticks(self) -> list[str]:
        """Untick the parts that can't be combined with an earlier one, as
        can happen when a new version changes them. Returns their names. A
        choice that has to be made comes first."""
        must = {r["group"] for r in self._rows} - {-1} - {
            r["group"] for r in self._rows if r.get("none")}
        on = sorted((i for i, r in enumerate(self._rows) if r["enabled"]),
                    key=lambda i: self._rows[i]["group"] not in must)
        kept = keep_first(on, self._clashes)
        for i in on:
            self._rows[i]["enabled"] = i in kept
        return [self._rows[i]["label"] for i in sorted(on) if i not in kept]

    def _tick_defaults(self) -> None:
        """First import: the first of a pick-one choice, and every folder
        that can be installed with the ones before it. Optional parts on
        top of a required one start unticked: that one works alone. Files
        that lie beside the parts (".") are no such part."""
        if any(r.get("required") and r["filename"] != "."
               for r in self._rows):
            return
        taken: set[int] = set()
        for i, r in enumerate(self._rows):
            if r["group"] >= 0:         # the first of a choice is on
                r["enabled"] = r["group"] not in {
                    self._rows[j]["group"] for j in taken}
                if r["enabled"]:
                    taken.add(i)
        # the ones that go with the most others first
        for i in sorted(range(len(self._rows)),
                        key=lambda i: len(self._clashes[i])):
            r = self._rows[i]
            if r["group"] == -1 and not r.get("aside") and not (
                    self._clashes[i] & taken) and not r.get("overlaps"):
                r["enabled"] = True
                taken.add(i)

    def _fill(self) -> None:
        """(Re)build the rows; ``enabled`` says what is ticked."""
        while self._list.count():
            w = self._list.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for g in self._groups.values():
            g.deleteLater()
        self._groups = {}
        self._widgets = []
        for i, r in enumerate(self._rows):
            group = -1 if self._allow_all else r["group"]
            label = r["label"]
            if r.get("required"):
                label = tr("preset.part_required", name=label)
            elif r.get("none"):
                label = tr("preset.part_none")
            if group >= 0:
                if group not in self._groups:
                    self._groups[group] = QButtonGroup(self)
                    if self._pack is not None:
                        self._list.addWidget(
                            BodyLabel(tr("preset.part_pick_one")))
                w = QRadioButton(label)
                self._groups[group].addButton(w, i)
            else:
                w = QCheckBox(label)
            w.setStyleSheet(self._button_style)
            f = w.font()
            f.setPixelSize(14)
            w.setFont(f)
            if r.get("description"):
                w.setToolTip(r["description"])
            w.setChecked(bool(r["enabled"]))
            w.setEnabled(not r.get("required"))
            self._widgets.append(w)
            self._list.addWidget(w)
        if not self._allow_all:
            untick_clashing(dict(enumerate(self._widgets)), self._clashes)
        for w in self._widgets:
            w.toggled.connect(self._show_overlaps)
        self._show_overlaps()
        self._set_texts()

    def _set_texts(self) -> None:
        if self._pack is not None:
            title = self._pack.title
            desc = tr("preset.parts_desc")
        elif not self._multi_select:
            title = tr("preset.choose_one")
            desc = tr("preset.choose_one_desc",
                      button=tr("preset.override_allow_multi"))
        elif any(self._clashes):
            title = tr("preset.choose_many")
            desc = tr("preset.choose_some_desc")
        else:
            title = tr("preset.choose_many")
            desc = tr("preset.choose_desc_many")
        self._title.setText(title)
        self._desc.setText(desc)

    def _on_allow_all(self) -> None:
        for r, w in zip(self._rows, self._widgets, strict=True):
            r["enabled"] = w.isChecked()
        self._allow_all = self._multi_select = self._override_btn.isChecked()
        if not self._allow_all:
            groups = {r["group"] for r in self._rows}
            self._multi_select = groups == {-1}
            on = [r for r in self._rows if r["enabled"]]
            if not self._multi_select:
                for r in self._rows:
                    r["enabled"] = r is (on or self._rows)[0]
            else:
                kept = keep_first([i for i, r in enumerate(self._rows)
                                   if r["enabled"]], self._clashes)
                for i, r in enumerate(self._rows):
                    r["enabled"] = i in kept
        self._override_btn.setText(tr(
            "preset.override_revert" if self._allow_all
            else "preset.override_allow_multi"))
        self._fill()

    def _show_overlaps(self, *_a) -> None:
        """Warn about ticked parts that change some of the same things."""
        if self._warning is None:
            return
        on = {r["filename"]: r["label"]
              for r, w in zip(self._rows, self._widgets, strict=True)
              if w.isChecked()}
        names = [r["label"] for r in self._rows if r["filename"] in on
                 and any(o in on for o in r.get("overlaps") or ())]
        self._warning.setText(
            tr("preset.parts_overlap", names=_some(names))
            if names else "")

    def _on_yesButton_clicked(self):
        on = [i for i, w in enumerate(self._widgets)
              if w.isChecked() and not self._rows[i].get("none")]
        if not on:
            # Nothing checked — treat as cancel so we don't import
            # an empty pack.
            return
        self.selected_paths = [self._variants[i] for i in on]
        self.selected_parts = [self._rows[i]["filename"] for i in on]
        self.selected_path = self.selected_paths[0]
        self.accept()


class PresetPickerDialog(MessageBoxBase):
    """Dialog for choosing which JSON presets to import (multi-select)."""

    def __init__(self, presets: list[tuple[Path, dict]], parent=None, *,
                 ticked: set[str] | None = None, allow_all: bool = False):
        """``ticked`` holds the stored file names an earlier version of the
        mod had ticked, ``allow_all`` whether "Allow multi-select" was on."""
        super().__init__(parent)
        self._presets = presets
        self._ticked_before: set[int] = set()
        if ticked:
            from cdumm.engine.variant_handler import _disambiguate_basenames
            stored = _disambiguate_basenames(presets)
            self._ticked_before = {
                i for i, (p, _d) in enumerate(presets)
                if stored[p] in ticked}
        # Legacy single-select compat
        self.selected_path: Path | None = None
        self.selected_data: dict | None = None
        # Multi-select results
        self.selected_presets: list[tuple[Path, dict]] = []

        title = SubtitleLabel(tr("preset.choose"))
        tf = title.font()
        tf.setPixelSize(20)
        tf.setWeight(QFont.Weight.Bold)
        title.setFont(tf)
        self.viewLayout.addWidget(title)
        self.viewLayout.addSpacing(4)

        header = CaptionLabel(tr("preset.choose_desc"))
        hf = header.font()
        hf.setPixelSize(13)
        header.setFont(hf)
        header.setWordWrap(True)
        self.viewLayout.addWidget(header)
        self.viewLayout.addSpacing(8)

        # What can't be combined, worked out the same way the cog side
        # panel and the import do: plain alternatives are a radio group
        # (pick one). A preset that clashes with only some of the others
        # is a checkbox that unticks those, and one that clashes with
        # nothing a plain checkbox.
        from cdumm.engine.variant_handler import (
            groups_from_clashes,
            preset_clashes,
        )
        try:
            self._clashes = preset_clashes(presets)
        except Exception as _e:
            logger.debug("preset_clashes failed: %s", _e)
            self._clashes = [set() for _ in presets]
        self._auto_group_ids = groups_from_clashes(self._clashes)

        # Override toggle — when ON, every preset becomes a checkbox
        # regardless of detected conflicts. Lets users override the
        # auto-detect for mods whose author meant "pick any combo" but
        # the patches technically overlap.
        self._override_enabled = False

        has_any_conflict = any(self._clashes)
        if has_any_conflict:
            self._override_btn = PushButton(
                tr("preset.override_allow_multi") or "Allow multi-select")
            if (tr("preset.override_allow_multi")
                    == "preset.override_allow_multi"):
                self._override_btn.setText("Allow multi-select")
            self._override_btn.setToolTip(tr("preset.override_tooltip"))
            self._override_btn.setCheckable(True)
            self._override_btn.clicked.connect(self._on_override_toggled)
            self.viewLayout.addWidget(self._override_btn)
            self.viewLayout.addSpacing(4)
            if allow_all:
                self._override_enabled = True
                self._override_btn.setChecked(True)
                self._override_btn.setText(tr("preset.override_revert"))

        from qfluentwidgets import isDarkTheme
        self._is_dark = isDarkTheme()
        scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(200)
        scroll.setMaximumHeight(350)

        self._list_container = QWidget()
        if self._is_dark:
            self._list_container.setStyleSheet("QWidget { background: #1C2028; } "
                "QCheckBox, QRadioButton { color: #E2E8F0; padding: 10px; spacing: 8px; }"
                "QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }")
        else:
            self._list_container.setStyleSheet("QWidget { background: #FAFBFC; } "
                "QCheckBox, QRadioButton { color: #1A202C; padding: 10px; spacing: 8px; }"
                "QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }")
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(8, 8, 8, 8)
        self._list_layout.setSpacing(4)

        # names the ticks that had to go
        self._dropped_note = BodyLabel()
        self._dropped_note.setWordWrap(True)
        self.viewLayout.addWidget(self._dropped_note)

        self._widgets: list[QCheckBox | QRadioButton] = []
        self._button_groups: dict[int, QButtonGroup] = {}
        self._rebuild_preset_list()

        scroll.setWidget(self._list_container)
        self.viewLayout.addWidget(scroll)

        # Override default buttons
        self.yesButton.setText(tr("main.install"))
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_accept)
        self.cancelButton.setText(tr("main.cancel"))

        # #184 (devCKVargas): the floor of 500 was too narrow at 1440p
        # full screen, leaving a sliver of dialog against a sea of empty
        # space. Anchor the minimum width to roughly half the parent
        # main window so the dialog scales up on big monitors while
        # still being usable on small ones, and let the layout absorb
        # the rest. Hard floor of 500 stays in place for tiny windows.
        try:
            par_w = parent.window().width() if parent else 0
        except Exception:
            par_w = 0
        target_w = max(500, int(par_w * 0.55))
        self.widget.setMinimumWidth(target_w)
        # Raise the scroll viewport so on big screens the picker actually
        # shows more presets without a tiny inner scroller (#184), but cap
        # it so the whole dialog still fits inside the parent window with
        # the Install/Cancel buttons visible. Without the cap a long preset
        # list grew the dialog past the window and pushed the action
        # buttons off the bottom, so the user could not click Install
        # (#200, lupo1190). The dialog chrome around the list (title,
        # header, optional multi-select button, the action-button row and
        # the MessageBoxBase margins) is roughly 300px; reserve that so the
        # list scrolls internally instead of overflowing the window.
        try:
            par_h = parent.window().height() if parent else 0
        except Exception:
            par_h = 0
        DIALOG_CHROME = 300
        if par_h:
            avail = max(160, par_h - DIALOG_CHROME)
            target_h = min(max(200, int(par_h * 0.45)), avail)
            scroll.setMinimumHeight(target_h)
            scroll.setMaximumHeight(avail)

    def _on_customize(self, idx: int) -> None:
        """Open the TogglePickerDialog for one preset so the user can
        fine-tune which labelled changes apply. Result replaces the
        preset's data in-place so :meth:`_on_accept` picks up the
        filtered version.
        """
        if idx >= len(self._presets):
            return
        fp, data = self._presets[idx]
        dlg = TogglePickerDialog(data, parent=self)
        accepted = dlg.exec_() if hasattr(dlg, "exec_") else dlg.exec()
        if accepted and dlg.selected_data:
            self._presets[idx] = (fp, dlg.selected_data)
            if idx < len(self._widgets):
                self._widgets[idx].setChecked(True)
                new_count = sum(
                    len(p.get("changes", []))
                    for p in dlg.selected_data.get("patches", []))
                name = dlg.selected_data.get("name", fp.stem)
                desc = dlg.selected_data.get("description", "")
                label = name
                if desc:
                    label += f"\n{desc[:80]}"
                label += "\n" + tr("preset.n_changes_customised",
                                   count=new_count)
                self._widgets[idx].setText(label)

    def _on_accept(self) -> None:
        self.selected_presets = []
        for i, w in enumerate(self._widgets):
            if w.isChecked() and i < len(self._presets):
                fp, data = self._presets[i]
                self.selected_presets.append((fp, data))
        # Legacy compat: set first selected as primary
        if self.selected_presets:
            self.selected_path = self.selected_presets[0][0]
            self.selected_data = self.selected_presets[0][1]
        self.accept()

    def _rebuild_preset_list(self) -> None:
        """(Re)build the checkbox/radio list based on current override state.

        When override is OFF: respect auto-detected conflict groups
        (radio for grouped, checkbox for independent).
        When override is ON: every preset becomes a checkbox, no
        exclusivity enforced anywhere.
        """
        # Preserve current selection across rebuild so user doesn't lose
        # their picks when toggling override.
        prior_checked: set[int] = (
            set() if self._widgets else set(self._ticked_before))
        for i, w in enumerate(self._widgets):
            if w.isChecked():
                prior_checked.add(i)
        # Of ticks that can't be combined the first stays, as at import.
        dropped = [] if self._override_enabled else sorted(
            prior_checked - keep_first(sorted(prior_checked), self._clashes))
        prior_checked -= set(dropped)

        # Clear existing widgets and button groups
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for bg in self._button_groups.values():
            bg.setParent(None)
            bg.deleteLater()
        self._button_groups.clear()
        self._widgets.clear()

        # Force every preset to group=-1 (checkbox) when override is on
        effective_groups = (
            [-1] * len(self._presets)
            if self._override_enabled
            else list(self._auto_group_ids)
        )

        first_of_group_seen: set[int] = set()
        has_any_default = False

        # Disambiguate labels across the whole preset set so the user
        # can tell apart variants whose JSON `name` collides (e.g.
        # Character Creator's six FemaleAnimations.json files under
        # different race folders).
        disambiguated_labels = compute_picker_labels(self._presets)
        self._dropped_note.setText(tr(
            "preset.clash_unticked",
            names=_some([disambiguated_labels[i] for i in dropped]))
            if dropped else "")
        self._dropped_note.setVisible(bool(dropped))

        for i, (file_path, data) in enumerate(self._presets):
            desc = data.get("description", "")
            patch_count = sum(
                len(p.get("changes", [])) for p in data.get("patches", []))

            name = disambiguated_labels[i] if i < len(
                disambiguated_labels) else data.get("name", file_path.stem)
            label = name
            if desc:
                label += f"\n{desc[:80]}"
            label += "\n" + tr("preset.n_changes", count=patch_count)

            gid = effective_groups[i] if i < len(effective_groups) else -1
            if gid >= 0:
                rb = QRadioButton(label)
                rf = rb.font()
                rf.setPixelSize(13)
                rb.setFont(rf)
                bg = self._button_groups.get(gid)
                if bg is None:
                    bg = QButtonGroup(self)
                    bg.setExclusive(True)
                    self._button_groups[gid] = bg
                bg.addButton(rb)
                if i in prior_checked:
                    rb.setChecked(True)
                    has_any_default = True
                elif gid not in first_of_group_seen and not prior_checked:
                    rb.setChecked(True)
                    first_of_group_seen.add(gid)
                    has_any_default = True
                self._widgets.append(rb)
                self._list_layout.addWidget(
                    self._wrap_with_customize(rb, i, data))
            else:
                cb = QCheckBox(label)
                cbf = cb.font()
                cbf.setPixelSize(13)
                cb.setFont(cbf)
                if i in prior_checked:
                    cb.setChecked(True)
                    has_any_default = True
                elif (not has_any_default and not self._button_groups
                        and not prior_checked):
                    cb.setChecked(True)
                    has_any_default = True
                self._widgets.append(cb)
                self._list_layout.addWidget(
                    self._wrap_with_customize(cb, i, data))

        self._list_layout.addStretch()
        if not self._override_enabled:
            untick_clashing(dict(enumerate(self._widgets)), self._clashes)

    @property
    def allow_all(self) -> bool:
        """Whether "Allow multi-select" is on: every tick counts."""
        return self._override_enabled

    def _wrap_with_customize(self, widget, idx: int, data: dict):
        """Wrap a preset row with a per-preset Customize button when the
        preset has labelled toggles. Lets power users fine-tune which
        individual changes apply without touching other presets
        (butanokaabii's request, restored from v3.0.5 master)."""
        if not has_labeled_changes(data):
            return widget
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(8)
        row_layout.addWidget(widget, 1)
        btn = PushButton(tr("preset.customize"))
        btn.setFixedHeight(28)
        bf = btn.font()
        bf.setPixelSize(12)
        btn.setFont(bf)
        btn.clicked.connect(
            lambda _checked=False, i=idx: self._on_customize(i))
        row_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignTop)
        return row

    def _on_override_toggled(self) -> None:
        """Flip override state and rebuild the preset list."""
        self._override_enabled = self._override_btn.isChecked()
        if self._override_enabled:
            self._override_btn.setText(tr("preset.override_revert"))
        else:
            self._override_btn.setText(tr("preset.override_allow_multi"))
        self._rebuild_preset_list()


def has_labeled_changes(data: dict) -> bool:
    """Check if a JSON patch mod has configurable options.

    Returns True for:
    1. Grouped presets with [BracketPrefix] pattern (radio buttons)
    2. Mods with 2+ labeled changes that represent independent options

    Does NOT trigger for mods where all changes share the same bracket
    prefix (like [Trust] Talk Gain x2, [Trust] Talk Gain x2). Those are
    parts of one feature, not separate toggles.
    """
    import re
    data = on_screen(data)
    if _detect_preset_groups(data) is not None:
        return True
    # Collect all labels across all patches
    labels = []
    for patch in data.get("patches", []):
        for change in patch.get("changes", []):
            if "label" in change:
                labels.append(change["label"])
    if len(labels) < 2:
        return False
    # Check bracket prefixes
    prefixes = set()
    has_any_bracket = False
    for label in labels:
        match = re.match(r'\[([^\]]+)\]', label)
        if match:
            prefixes.add(match.group(1))
            has_any_bracket = True
    # All same bracket prefix = one feature, not toggleable
    if has_any_bracket and len(prefixes) <= 1:
        return False
    # Multiple distinct bracket groups, but only if all patches target
    # the SAME game file. Different game files = different components
    # that need to be installed together (like LET ME SLEEP's sleep_left
    # + sleep_right), not independent options.
    if has_any_bracket and len(prefixes) >= 2:
        game_files = set()
        for patch in data.get("patches", []):
            gf = patch.get("game_file")
            if gf:
                game_files.add(gf)
        if len(game_files) <= 1:
            return True
        return False  # multiple game files = not configurable
    # Plain labels (no brackets): only show toggle for mods with many
    # changes (10+), suggesting a mod with lots of independent options.
    # Small numbers of plain labels are just descriptions, not toggles.
    if len(labels) >= 10:
        return True
    return False


def _detect_mutex_offset_groups(data: dict) -> list[dict] | None:
    """Detect changes that target the same (game_file, offset) — mutex presets.

    When a mod ships multiple labeled changes at the same byte offset
    (the Unlimited Dragon Flying case: five "Ride Duration" options at
    offset 21860562), only one can apply at a time — they overwrite
    each other. The toggle picker should present these as radio
    buttons, not checkboxes, so the user picks exactly one.

    Returns a list of group descriptors:
        [{"key": "Ride Duration", "changes": [change_dict, ...],
          "patch_idx": i, "group_label": "Ride Duration"}, ...]
    or None if no mutex groups found.

    A "group" is 2+ changes sharing the same numeric offset within one
    patch. Changes with distinct offsets stay independent (checkboxes).
    """
    groups: list[dict] = []
    data = on_screen(data)
    for pidx, patch in enumerate(data["patches"]):
        changes = patch.get("changes", [])
        # Preserve both the change dict AND its stable (patch_idx, change_idx)
        # key in each bucket so downstream renderers can filter via indices
        # rather than id() (HIGH #13: id() may alias after GC).
        by_offset: dict[int, list[tuple[dict, tuple[int, int]]]] = {}
        for cidx, ch in enumerate(changes):
            raw = ch.get("offset")
            if raw is None or "label" not in ch:
                continue
            try:
                off = int(raw, 0) if isinstance(raw, str) else int(raw)
            except (ValueError, TypeError, OverflowError):
                continue
            by_offset.setdefault(off, []).append((ch, (pidx, cidx)))
        for off, entries in by_offset.items():
            if len(entries) < 2:
                continue
            ch_list = [e[0] for e in entries]
            key_list = [e[1] for e in entries]
            labels = [c.get("label", "") for c in ch_list]
            group_label = _common_label_prefix(labels) or f"Offset 0x{off:X}"
            groups.append({
                "key": f"{patch.get('game_file', '')}:{off}",
                "group_label": group_label,
                "changes": ch_list,
                "change_keys": key_list,
                "patch_idx": pidx,
            })
    return groups if groups else None


def _filter_patches_by_keys(data: dict,
                            selected_keys: set[tuple[int, int]]) -> dict:
    """Return a deep copy of `data` keeping only changes whose
    (patch_idx, change_idx) tuple is in `selected_keys`.

    Used by the toggle-mode Apply handler. Index-based keys survive
    deepcopy, JSON round-trips, and GC recycling — unlike id().

    Content-hash tiebreaker: keys may optionally carry a 3rd element
    — a short hash of the change's (offset, original, patched) tuple
    captured at pick time. If the hash is present AND doesn't match
    the change currently at that index, the key is ignored (a silent
    position mismatch is logged as a warning). Protects against
    callers re-sorting or re-emitting patches between pick and
    filter. E5 defensive.
    """
    import copy as _copy
    out = _copy.deepcopy(data)
    # Split keys into pure-index vs indexed-with-hash so the filter
    # can validate the hashed ones.
    index_only: set[tuple[int, int]] = set()
    index_with_hash: dict[tuple[int, int], str] = {}
    for k in selected_keys:
        if len(k) >= 3:
            index_with_hash[(int(k[0]), int(k[1]))] = str(k[2])
        else:
            index_only.add((int(k[0]), int(k[1])))
    kept_patches: list[dict] = []
    for p_idx, patch in enumerate(data.get("patches", [])):
        kept_changes: list[dict] = []
        for c_idx, change in enumerate(patch.get("changes", [])):
            key = (p_idx, c_idx)
            if key in index_only:
                kept_changes.append(_copy.deepcopy(change))
            elif key in index_with_hash:
                expected = index_with_hash[key]
                actual = _change_content_hash(change)
                if actual == expected:
                    kept_changes.append(_copy.deepcopy(change))
                else:
                    logger.warning(
                        "preset filter: change at (%d,%d) content-hash "
                        "mismatch (expected %s got %s) — skipping. "
                        "Upstream likely re-sorted the patches list.",
                        p_idx, c_idx, expected, actual)
        if kept_changes:
            new_patch = _copy.deepcopy(patch)
            new_patch["changes"] = kept_changes
            kept_patches.append(new_patch)
    out["patches"] = kept_patches
    return out


def _change_content_hash(change: dict) -> str:
    """Short stable hash of a change's identity fields.

    Uses offset + original + patched since label can repeat. Not a
    security primitive; just a tiebreaker for position-key validation.
    """
    import hashlib
    parts = (
        str(change.get("offset", "")),
        str(change.get("original", "")),
        str(change.get("patched", "")),
    )
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:8]


def _common_label_prefix(labels: list[str]) -> str:
    """Pull a human group title from 2+ labels that share a common prefix.

    'Ride Duration: 30 Minutes' + 'Ride Duration: 60 Minutes' → 'Ride Duration'.
    Falls back to empty string if labels don't share a clean separator.
    """
    if not labels:
        return ""
    for sep in (": ", " - ", " – "):
        prefixes = {lbl.split(sep, 1)[0] for lbl in labels if sep in lbl}
        if len(prefixes) == 1:
            candidate = prefixes.pop().strip()
            if candidate:
                return candidate
    # Character-level common prefix fallback
    first = labels[0]
    shortest = min(len(lbl) for lbl in labels)
    common_len = 0
    for i in range(shortest):
        if all(lbl[i] == first[i] for lbl in labels):
            common_len = i + 1
        else:
            break
    if common_len >= 4:
        return first[:common_len].rstrip(" :-–").strip()
    return ""


def _detect_preset_groups(data: dict) -> dict[str, list[int]] | None:
    """Detect if patches represent mutually exclusive preset groups.

    Returns {group_name: [patch_indices]} if grouped presets found, None if
    independent toggles.

    Supports two patterns:
    1. Multiple patches targeting the same game_file, each with [GroupName] labels
    2. Single patch with changes labeled [GroupName] — groups changes by prefix

    For pattern 2, returns negative indices (-1, -2, ...) as sentinel values
    so _on_accept knows to filter changes within the patch, not filter patches.
    """
    import re
    patches = on_screen(data)["patches"]
    if not patches:
        return None

    # Pattern 1: multiple patches with bracket prefixes
    if len(patches) >= 2:
        files = [p.get("game_file") for p in patches]
        if len(set(files)) == 1:
            groups: dict[str, list[int]] = {}
            all_have_prefix = True
            for i, patch in enumerate(patches):
                changes = patch.get("changes", [])
                if not changes or "label" not in changes[0]:
                    all_have_prefix = False
                    break
                label = changes[0].get("label", "")
                match = re.match(r'\[([^\]]+)\]', label)
                if match:
                    groups.setdefault(match.group(1), []).append(i)
                else:
                    all_have_prefix = False
                    break
            if all_have_prefix and len(groups) >= 2:
                return groups

    # Pattern 2 removed: single-patch bracket labels should use toggle mode
    # (checkboxes) not preset mode (radio buttons), since categories like
    # [Swimming], [Flying], [Combat] are independent, not mutually exclusive.

    return None


class TogglePickerDialog(MessageBoxBase):
    """Dialog for picking which labeled changes to apply from a JSON mod.

    Handles two patterns:
    - Independent toggles: checkboxes for each change
    - Grouped presets: radio buttons for mutually exclusive groups
    """

    def __init__(self, data: dict, parent=None, previous_labels: list[str] | None = None):
        super().__init__(parent)
        self._data = data = on_screen(data)
        self._previous = set(previous_labels) if previous_labels else None
        self.selected_data: dict | None = None

        self.titleLabel = SubtitleLabel(tr("preset.choose_apply"))
        self.viewLayout.addWidget(self.titleLabel)

        name = data.get("name", "Mod")
        desc = data.get("description", "")
        name_label = BodyLabel(name)
        font = name_label.font()
        font.setPixelSize(14)
        font.setBold(True)
        name_label.setFont(font)
        self.viewLayout.addWidget(name_label)

        if desc:
            desc_label = CaptionLabel(desc)
            desc_label.setWordWrap(True)
            self.viewLayout.addWidget(desc_label)

        if self._previous:
            prev_hint = CaptionLabel(
                tr("preset.previously_selected", count=len(self._previous)))
            self.viewLayout.addWidget(prev_hint)

        # Detect which mode to use
        self._groups = _detect_preset_groups(data)

        if self._groups:
            self._build_preset_mode()
        else:
            self._build_toggle_mode()

        # Override default buttons
        self.yesButton.setText(tr("preset.apply_selected"))
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_accept)
        self.cancelButton.setText(tr("main.cancel"))

        self.widget.setMinimumWidth(500)

    def _cap_scroll_height(self, scroll):
        """#196: keep the dialog inside the parent window so a mod with
        many presets/toggles doesn't grow the modal past the screen and
        push the Apply/Cancel buttons off the bottom (the same screen-fit
        cap PresetPickerDialog got for #200). Without it the dialog is
        unclickable and the whole app appears frozen."""
        try:
            par = self.parent()
            par_h = par.window().height() if par else 0
        except Exception:
            par_h = 0
        if par_h:
            avail = max(160, par_h - 300)
            scroll.setMaximumHeight(avail)
            scroll.setMinimumHeight(min(250, avail))

    def _build_preset_mode(self):
        """Mutually exclusive presets — radio buttons."""
        from PySide6.QtWidgets import QRadioButton

        hint = BodyLabel(tr("preset.choose_preset"))
        self.viewLayout.addWidget(hint)

        from qfluentwidgets import isDarkTheme
        scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(250)
        self._cap_scroll_height(scroll)
        scroll_widget = QWidget()
        if isDarkTheme():
            scroll_widget.setStyleSheet("QWidget { background: #1C2028; } "
                "QRadioButton { color: #E2E8F0; padding: 10px; }")
        else:
            scroll_widget.setStyleSheet("QWidget { background: #FAFBFC; } "
                "QRadioButton { color: #1A202C; padding: 10px; }")
        scroll_layout = QVBoxLayout(scroll_widget)
        scroll_layout.setContentsMargins(12, 12, 12, 12)
        scroll_layout.setSpacing(8)

        self._radio_buttons: list[tuple] = []  # (radio, group_name, indices)
        first = True
        for group_name, indices in self._groups.items():
            # Collect details about this preset
            patches = self._data["patches"]
            detail_parts = []
            group_labels = []
            for idx in indices:
                for c in patches[idx].get("changes", []):
                    label = c.get("label", "")
                    group_labels.append(label)
                    import re
                    clean = re.sub(r'^\[[^\]]+\]\s*', '', label)
                    if clean:
                        detail_parts.append(clean)

            radio = QRadioButton(f"{group_name}")
            radio_font = radio.font()
            radio_font.setPixelSize(13)
            radio_font.setBold(True)
            radio.setFont(radio_font)
            # Pre-select based on previous choice
            if self._previous and any(l in self._previous for l in group_labels):
                radio.setChecked(True)
                first = False
            elif first:
                radio.setChecked(True)
                first = False
            scroll_layout.addWidget(radio)

            if detail_parts:
                MAX_SHOWN = 3
                if len(detail_parts) <= MAX_SHOWN:
                    summary = ", ".join(detail_parts)
                else:
                    summary = ", ".join(detail_parts[:MAX_SHOWN]) + f"  (+{len(detail_parts) - MAX_SHOWN} more)"
                detail = CaptionLabel("  " + summary)
                detail.setWordWrap(True)
                scroll_layout.addWidget(detail)

            self._radio_buttons.append((radio, group_name, indices))

        scroll_layout.addStretch()
        scroll.setWidget(scroll_widget)
        self.viewLayout.addWidget(scroll)

    def _build_toggle_mode(self):
        """Independent toggles — checkboxes, with radio groups for mutex presets.

        When multiple labeled changes target the same byte offset
        (Unlimited Dragon Flying: 5 Ride Duration options at one offset)
        they're mutually exclusive — rendered as a radio group so the
        user picks exactly one, instead of checkboxes where enabling
        all of them silently lets the last one win.
        """
        from PySide6.QtWidgets import QRadioButton, QButtonGroup

        self._mutex_groups = _detect_mutex_offset_groups(self._data) or []
        # Collect (patch_idx, change_idx) keys for change dicts that
        # belong to a mutex group — stable under deepcopy, unlike id().
        mutex_keys: set[tuple[int, int]] = set()
        for g in self._mutex_groups:
            for key in g.get("change_keys", []):
                mutex_keys.add(tuple(key))

        hint = BodyLabel(tr("preset.check_items"))
        self.viewLayout.addWidget(hint)

        sel_row = QHBoxLayout()
        sel_all = PushButton(tr("preset.select_all"))
        sel_all.setFixedWidth(90)
        sel_all.clicked.connect(self._select_all)
        sel_row.addWidget(sel_all)
        desel_all = PushButton(tr("preset.deselect_all"))
        desel_all.setFixedWidth(100)
        desel_all.clicked.connect(self._deselect_all)
        sel_row.addWidget(desel_all)
        sel_row.addStretch()
        self.viewLayout.addLayout(sel_row)

        from qfluentwidgets import isDarkTheme
        scroll = SingleDirectionScrollArea(orient=Qt.Orientation.Vertical)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(SingleDirectionScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(250)
        self._cap_scroll_height(scroll)
        scroll_widget = QWidget()
        if isDarkTheme():
            scroll_widget.setStyleSheet("QWidget { background: #1C2028; } "
                "QCheckBox { color: #E2E8F0; padding: 8px; } "
                "QRadioButton { color: #E2E8F0; padding: 6px 20px; } "
                "QLabel.mutexHeader { color: #E2E8F0; font-weight: bold; "
                "padding: 6px 0 0 0; }")
        else:
            scroll_widget.setStyleSheet("QWidget { background: #FAFBFC; } "
                "QCheckBox { color: #1A202C; padding: 8px; } "
                "QRadioButton { color: #1A202C; padding: 6px 20px; } "
                "QLabel.mutexHeader { color: #1A202C; font-weight: bold; "
                "padding: 6px 0 0 0; }")
        scroll_layout = QVBoxLayout(scroll_widget)
        scroll_layout.setContentsMargins(8, 8, 8, 8)
        scroll_layout.setSpacing(4)

        self._checkboxes: list[tuple[QCheckBox, tuple[int, int]]] = []
        # Store: list of (button_group, [(radio, (p_idx,c_idx)), ...], group_label)
        self._toggle_radio_groups: list[tuple] = []

        # Render mutex groups first so they're visually at the top
        for group in self._mutex_groups:
            header_text = (group["group_label"] + "  "
                           + tr("preset.pick_one_suffix"))
            header = BodyLabel(header_text)
            header.setProperty("class", "mutexHeader")
            hfont = header.font()
            hfont.setBold(True)
            header.setFont(hfont)
            scroll_layout.addWidget(header)

            button_group = QButtonGroup(scroll_widget)
            button_group.setExclusive(True)
            radios: list[tuple] = []
            prefix_strip = group["group_label"]
            preselected_any = False
            for ch, ck in zip(group["changes"], group.get("change_keys", [])):
                label = ch.get("label", "")
                # Show just the option suffix if label starts with the
                # group's common prefix (e.g. "Ride Duration: 30 Minutes"
                # → "30 Minutes").
                display = label
                for sep in (": ", " - ", " – "):
                    if label.startswith(prefix_strip + sep):
                        display = label[len(prefix_strip) + len(sep):]
                        break
                radio = QRadioButton(display)
                if self._previous and label in self._previous:
                    radio.setChecked(True)
                    preselected_any = True
                button_group.addButton(radio)
                scroll_layout.addWidget(radio)
                radios.append((radio, tuple(ck)))
            # Default: first radio if nothing was pre-selected
            if not preselected_any and radios:
                radios[0][0].setChecked(True)
            self._toggle_radio_groups.append(
                (button_group, radios, group["group_label"]))

        # Then render independent changes as checkboxes
        has_any_independent = False
        for p_idx, patch in enumerate(self._data.get("patches", [])):
            for c_idx, change in enumerate(patch.get("changes", [])):
                key = (p_idx, c_idx)
                if key in mutex_keys:
                    continue
                label = change.get("label",
                                   f"offset {change.get('offset', '?')}")
                cb = QCheckBox(label)
                if self._previous is not None:
                    cb.setChecked(label in self._previous)
                else:
                    cb.setChecked(True)
                scroll_layout.addWidget(cb)
                self._checkboxes.append((cb, key))
                has_any_independent = True

        scroll_layout.addStretch()
        scroll.setWidget(scroll_widget)
        self.viewLayout.addWidget(scroll)

        # Hide select/deselect-all buttons if there are no independent
        # toggles (only mutex radios) — those buttons don't apply.
        if not has_any_independent:
            sel_all.setVisible(False)
            desel_all.setVisible(False)

        total = len(self._checkboxes) + len(self._toggle_radio_groups)
        self._count_label = CaptionLabel(
            tr("preset.configurable_items", count=total))
        self.viewLayout.addWidget(self._count_label)
        for cb, _ in self._checkboxes:
            cb.toggled.connect(self._update_count)
        # Also refresh the count line when the user swaps a mutex radio
        # pick — previously the label only reflected checkbox state.
        for _bg, radios, _glabel in self._toggle_radio_groups:
            for radio, _change in radios:
                radio.toggled.connect(self._update_count)

    def _select_all(self):
        for cb, _ in self._checkboxes:
            cb.setChecked(True)

    def _deselect_all(self):
        for cb, _ in self._checkboxes:
            cb.setChecked(False)

    def _update_count(self):
        cb_count = sum(1 for cb, _ in self._checkboxes if cb.isChecked())
        total = len(self._checkboxes) + len(
            getattr(self, "_toggle_radio_groups", []))
        picked = cb_count + len(
            getattr(self, "_toggle_radio_groups", []))
        self._count_label.setText(
            tr("preset.items_selected", picked=picked, total=total))

    def _on_accept(self):
        import copy as _copy
        filtered = _copy.deepcopy(self._data)

        if self._groups:
            # Preset mode — keep only the selected group's patches
            selected_indices = set()
            for radio, group_name, indices in self._radio_buttons:
                if radio.isChecked():
                    selected_indices.update(indices)
            filtered["patches"] = [
                p for i, p in enumerate(filtered["patches"])
                if i in selected_indices
            ]
        else:
            # Toggle mode — keep checked changes PLUS the one chosen
            # radio from each mutex group (same-offset presets).
            # Stable (patch_index, change_index) keys instead of id() —
            # id() may alias after GC or fail if dicts ever get copied.
            selected_keys = {
                key for cb, key in self._checkboxes if cb.isChecked()
            }
            for _bg, radios, _glabel in getattr(
                    self, "_toggle_radio_groups", []):
                for radio, key in radios:
                    if radio.isChecked():
                        selected_keys.add(key)
                        break
            if not selected_keys:
                return
            filtered = _filter_patches_by_keys(self._data, selected_keys)

        self.selected_data = filtered
        self.accept()
