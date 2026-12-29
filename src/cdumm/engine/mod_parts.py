"""A mod that comes in parts: a required part and optional ones on top.

A pack like this has one folder (or JSON file) per part. The player ticks
the optional parts he wants, and all of it is one mod in the list. What a
pack says about its parts:

* ``dmm_pack.json`` beside them: every folder or JSON mod there is a part;
* a part marked required, as in "Main (required)", "[Required] Main" or
  "Main - Required": it is always installed. The word anywhere else ("No
  Level Required x2", "ASI loader required") says nothing about the pack;
* folders named ``[01] ...``, ``[02] ...``: alternatives, one is chosen,
  on top of the files beside them;
* ``variants`` in ``modinfo.json`` (``options``, ``selection``): the parts,
  and whether one or several can be chosen.

Game files, archives and plugins that lie beside the parts belong to all
of them and are installed with every choice. A folder that starts with "_"
is offered as an optional part. What can't be used is named, in the window
or in the import's message.

The work is done by:

* :func:`read_pack` finds the parts in the pack's folder,
* :func:`compose` puts the ticked ones together,
* :func:`import_pack` installs the result as one mod row.

Optional parts are often byte patches written for the files the required
part ships, not for the game's. Their original bytes match nowhere in the
game, so on their own they are refused. ``compose`` changes them in the
required part's files, after checking every original byte there. Apply and
Revert then see an ordinary mod, on every route, and an optional part can
never be on without the files it was made for.

The whole pack stays in ``CDMods/sources/<id>`` next to a small file
(:data:`PARTS_FILE`) that says which parts are ticked. The settings panel,
Reimport and the recovery after a game update all go through that file, so
they keep the ticks.

No Qt here.
"""
from __future__ import annotations

import filecmp
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from cdumm.engine import mod_companions

if TYPE_CHECKING:
    from cdumm.engine.import_handler import ModImportResult
    from cdumm.engine.variant_handler import Writes

logger = logging.getLogger(__name__)

#: ``{"root": <pack folder, default: this file's>, "parts": [names],
#: "title": <mod name>}``. Importing this file imports the pack with
#: these parts ticked.
PARTS_FILE = "cdumm_parts.json"
#: the temp folder CDUMM writes such a file in when the pack lies elsewhere
CHOICE_TEMP = "cdumm_parts_"

_META_FILES = {"mod.json", "modinfo.json", "manifest.json", "dmm_pack.json",
               PARTS_FILE}
_DOC_SUFFIXES = {".txt", ".md", ".url", ".html", ".htm", ".pdf", ".rtf"}
#: loose files at the top of a part that are the game's, not a readme's
_TOP_FILES = {".xml", ".css", ".thtml", ".dds", ".ttf", ".otf", ".wem",
              ".bnk", ".prefab", ".app_xml", ".hkx", ".pabgb", ".pabgh",
              ".paloc", ".pac", ".pac_xml", ".pam", ".pami", ".pamlod",
              ".paa", ".paseq", ".paseqc", ".pastage",
              ".staticinfobody", ".staticinfoheader"}
_JSON_NAME = re.compile(r"(\.field)?\.json$", re.IGNORECASE)
#: "(required)", "[required]", a last "- Required", or nothing but that
_REQUIRED = re.compile(
    r"\s*[(\[]\s*required\s*[)\]]|\s+[-\u2013\u2014]\s*required\s*$"
    r"|^[\W\d_]*required\W*$", re.IGNORECASE)
_OPTION = re.compile(r"^\s*\[\d+\]")
_NUMBERED = re.compile(r"^\d{4}$")
_FILES_DIRS = ("files", "game_files")
_LOADERS = (".asi", ".addon64")
_ARCHIVE = re.compile(r"^\d+\.(?:paz|pamt)$", re.IGNORECASE)
#: how the importer treats the mod; the required part's own setting wins
_CARRIED = ("force_inplace", "conflict_mode", "target_language")


class PartsRefused(Exception):
    """The ticked parts can't be installed; the text is for the player."""


class PartsClash(PartsRefused):
    """Two of the parts can't be combined: one doesn't find the bytes it
    expects where the other has been."""


class PartsDontFit(PartsRefused):
    """The parts are fine, but can't become one mod: a part has a choice
    of its own, or two parts are whole archives of one number. They can
    still be installed as separate mods."""


def _not_one_mod(*names: str) -> PartsDontFit:
    shown = ", ".join(f"'{n}'" for n in names)
    return PartsDontFit(
        f"These parts can't be put together into one mod: {shown}.")


@dataclass(frozen=True)
class Part:
    name: str               # path below the pack's folder: its identity
    path: Path
    label: str
    required: bool = False
    choice: str | None = None   # parts sharing one are alternatives
    description: str = ""
    without: frozenset[str] = frozenset()   # folders here that are parts
    can_skip: bool = False      # an alternative that need not be chosen
    aside: bool = False         # a "_folder": never ticked by itself


@dataclass(frozen=True)
class Pack:
    root: Path
    title: str
    parts: tuple[Part, ...]
    version: str = ""
    author: str = ""
    description: str = ""
    declared: bool = False      # the author's own file lists the parts
    skipped: tuple[str, ...] = ()   # folders with nothing to install
    unread: tuple[str, ...] = ()    # broken JSON files, with the error
    left_out: tuple[str, ...] = ()  # other files that can't be installed

    def picked(self, names) -> list[Part]:
        """The ticked parts, the required ones first and always in."""
        want = {n.casefold() for n in names}
        return ([p for p in self.parts if p.required]
                + [p for p in self.parts
                   if not p.required and p.name.casefold() in want])


@dataclass
class Content:
    """What one part holds. ``loose`` maps the lower-case game path to
    the path as written and the file, ``plugins`` the same for plugins and
    the files that belong to them, by their path beside the plugin.
    ``unsure``: loose files beside a plugin that are its own if the game
    has none of that name, with their path there."""
    loose: dict[str, tuple[str, Path]] = field(default_factory=dict)
    archives: dict[str, Path] = field(default_factory=dict)
    patches: list[tuple[Path, dict]] = field(default_factory=list)
    format3: list[tuple[Path, dict]] = field(default_factory=list)
    plugins: dict[str, tuple[str, Path]] = field(default_factory=dict)
    unsure: dict[str, str] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)     # broken JSON files
    unused: list[str] = field(default_factory=list)     # nothing we know

    def __bool__(self) -> bool:
        return bool(self.loose or self.archives or self.patches
                    or self.format3 or self.plugins)

    @cached_property
    def writes(self) -> list[Writes]:
        from cdumm.engine.variant_handler import Writes
        return [Writes(d) for _f, d in (*self.patches, *self.format3)]


@dataclass
class Composed:
    folder: Path
    plugins: Path               # the plugins with their files, if any
    json_path: Path | None      # changes to files no part ships
    is_format3: bool
    has_files: bool

    @property
    def new_files(self) -> Path:
        """Where :func:`_unplaced` puts the files the importer can't
        place."""
        return self.folder.with_name(self.folder.name + "-new")


# ── reading ──────────────────────────────────────────────────────────

def _load(path: Path) -> dict:
    from cdumm.engine.json_repair import load_json_tolerant
    try:
        data = load_json_tolerant(path)
    except Exception:  # noqa: BLE001 - someone else's file
        return {}
    return data if isinstance(data, dict) else {}


def _read_error(path: Path) -> str | None:
    """Why a JSON file can't be read, or None when it can."""
    from cdumm.engine.json_repair import load_json_tolerant
    try:
        load_json_tolerant(path)
    except Exception as e:  # noqa: BLE001 - someone else's file
        return str(e) or type(e).__name__
    return None


def _few(names: Iterable[str]) -> str:
    names = list(names)
    return ", ".join(names[:5] + ["..."] * (len(names) > 5))


def _info(path: Path) -> dict:
    """A manifest's fields, whether at its top or under ``modinfo``."""
    data = _load(path) if path.is_file() else {}
    inner = data.get("modinfo")
    return {**data, **inner} if isinstance(inner, dict) else data


def _text(info: dict, *names: str) -> str:
    for n in names:
        v = info.get(n)
        if isinstance(v, (str, int, float)) and str(v).strip():
            return str(v).strip()
    return ""


def _shown(name: str) -> str:
    return " ".join(name.replace("_", " ").split())


def _hidden(name: str) -> bool:
    return name.startswith((".", "__MACOSX"))


def _own_choice(data: dict) -> bool:
    """Whether a byte patch holds alternatives itself: labelled changes
    that write different bytes to one place, or presets. CDUMM asks about
    those when the file is imported on its own."""
    from cdumm.engine.variant_handler import _change_spans
    from cdumm.gui.preset_picker import _detect_preset_groups
    places: dict[tuple, list[tuple[int, int, str]]] = {}
    for patch in data["patches"]:
        if not isinstance(patch, dict):
            continue
        key = (str(patch.get("game_file") or "").lower(),
               str(patch.get("signature") or "").lower())
        for change in patch.get("changes") or []:
            if not isinstance(change, dict) or not change.get("label") or (
                    change.get("type", "replace") != "replace"):
                continue
            what = str(change.get("patched") or "").replace(" ", "").lower()
            for place, a, b in _change_spans(change):
                places.setdefault((*key, place), []).append((a, b, what))
    for spans in places.values():
        last = None
        for span in sorted(spans):
            if last and span[0] < last[1] and span != last:
                return True
            if last is None or span[1] > last[1]:
                last = span
    try:
        return _detect_preset_groups(data) is not None
    except (AttributeError, TypeError):     # not the shape it reads
        return False


def _for_readers(rel: tuple[str, ...]) -> bool:
    """Whether a file only says something about the mod: documents,
    pictures, its manifest."""
    from cdumm.engine.crimson_browser_handler import READER_EXTENSIONS
    name = rel[-1].lower()
    return (Path(name).suffix in READER_EXTENSIONS | _DOC_SUFFIXES
            or name in _META_FILES
            or any(p.lower().startswith(("license", "licence", "readme"))
                   for p in (rel[0], name)))


def _bare_game_path(folder: Path) -> bool:
    """Whether ``folder`` is the first folder of a game path (``ui/``,
    ``character/``) and holds nothing but the game's files."""
    from cdumm.engine.import_handler import _GAME_VFS_ROOT_FOLDERS
    if folder.name.lower() not in _GAME_VFS_ROOT_FOLDERS:
        return False
    return _only_bare_files(folder)


def _only_bare_files(folder: Path) -> bool:
    """Whether a folder holds files and folders of the game's only, none
    of them below ``files`` or a folder number."""
    if any(d.is_dir() and (_NUMBERED.match(d.name)
                           or d.name.lower() in _FILES_DIRS)
           for d in folder.iterdir()):
        return False
    try:
        c = read_content(folder)
    except PartsDontFit:
        return False
    return not (c.archives or c.patches or c.format3 or c.plugins
                or c.unread)


def read_content(path: Path, without: frozenset[str] = frozenset(), *,
                 beside: bool = False) -> Content:
    """What the part at ``path`` changes, the folders in ``without`` left
    out. Raises PartsDontFit when it has a choice inside, or a kind of
    file that can't be put together. ``beside``: ``path`` is a pack and
    the rest of it is wanted; a script there is only named."""
    from cdumm.asi.asi_manager import SKIP_DOCUMENTATION, _skip_reason_for
    from cdumm.engine.crimson_browser_handler import (
        READER_EXTENSIONS,
        _numbered_dir_index,
    )
    from cdumm.engine.import_handler import _GAME_VFS_ROOT_FOLDERS
    from cdumm.engine.json_patch_handler import is_natt_format_3
    from cdumm.engine.variant_handler import detect_clashes
    out = Content()
    if path.is_file():
        files, base = [path], path.parent
    else:
        base = path
        files = [f for f in sorted(path.rglob("*")) if f.is_file()
                 and f.relative_to(base).parts[0] not in without
                 and not any(_hidden(p) for p in f.relative_to(base).parts)]
    own_choice = _not_one_mod(path.name)
    homes = {f.parent for f in files if f.suffix.lower() in _LOADERS}

    def plugin_file(f: Path, home: Path) -> None:
        rel = f.relative_to(home).as_posix()
        have = out.plugins.setdefault(rel.lower(), (rel, f))[1]
        if have != f and have.read_bytes() != f.read_bytes():
            raise own_choice
    for f in files:
        rel = f.relative_to(base).parts
        suffix = f.suffix.lower()
        home = next((d for d in f.parents if d in homes), None)
        if suffix in _LOADERS:
            plugin_file(f, f.parent)
            continue
        if home is None and suffix in (".bsdiff", ".xdelta", ".bat", ".py"):
            if beside:
                out.unused.append("/".join(rel))
                continue
            raise _not_one_mod(path.name)
        if any(_OPTION.match(p) for p in rel[:-1]):
            raise own_choice
        if suffix == ".json":
            if is_natt_format_3(f):
                out.format3.append((f, _load(f)))
                continue
            data = _load(f)
            if isinstance(data.get("patches"), list) and data["patches"]:
                out.patches.append((f, data))
                continue
            if len(rel) == 1 and f.name.lower() in _META_FILES:
                continue
            if f.name.lower().endswith(".field.json") or (
                    len(rel) == 1 and home is None):
                why = _read_error(f)
                if why:
                    out.unread.append(f"{'/'.join(rel)} ({why})")
                    continue
        at = _numbered_dir_index(rel)
        if at is not None and _ARCHIVE.match("/".join(rel[at + 1:])):
            number = rel[at].zfill(4)
            if out.archives.setdefault(number, f.parent) != f.parent:
                raise own_choice
            continue
        if len(rel) == 2 and rel[0].lower() == "meta":
            continue            # the game's index: CDUMM writes it itself
        if at is not None:
            name = "/".join((rel[at].zfill(4), *rel[at + 1:]))
        else:
            in_files = len(rel) > 1 and rel[0].lower() in _FILES_DIRS
            if home is not None and not in_files:
                # What lies beside a plugin is the plugin's, unless it is
                # one of the game's files.
                own = f.relative_to(home).parts
                if _skip_reason_for(own) == SKIP_DOCUMENTATION:
                    continue
                top = own[0].lower() if len(own) > 1 else ""
                if top not in _GAME_VFS_ROOT_FOLDERS and (
                        top or suffix not in _TOP_FILES):
                    plugin_file(f, home)
                    continue
                rel = own
                out.unsure["/".join(own).lower()] = "/".join(own)
            if in_files:
                rel = rel[1:]
            if (len(rel) < 2 and suffix not in _TOP_FILES and (
                    not in_files or suffix in READER_EXTENSIONS)) or (
                    suffix in _DOC_SUFFIXES
                    or rel[0].lower().startswith("license")):
                if not _for_readers(rel):
                    out.unused.append("/".join(rel))
                continue        # a readme, a preview picture
            name = "/".join(rel)
        if out.loose.setdefault(name.lower(), (name, f))[1] != f:
            raise own_choice
    for kind in (out.patches, out.format3):
        if any(detect_clashes([d for _p, d in kind])):
            raise own_choice
    if any(_own_choice(d) for _p, d in out.patches):
        raise own_choice
    return out


def _more_than_a_readme(folder: Path) -> bool:
    return any(not _for_readers(rel) and not any(map(_hidden, rel))
               for f in folder.rglob("*") if f.is_file()
               for rel in [f.relative_to(folder).parts])


def _parts_in(folder: Path, skipped: list[str], unread: list[str],
              split: Callable[[str], bool] = lambda _name: False,
              ) -> list[Part]:
    """The parts lying in ``folder``: subfolders and JSON mods. Names of
    folders CDUMM finds nothing to install in go to ``skipped``, unless
    they only hold documents and pictures, and JSON files that are broken
    to ``unread``. ``split``: whether a folder of folders may be taken
    apart (:func:`_inner_parts`)."""
    from cdumm.engine.json_patch_handler import is_natt_format_3
    found: list[Part] = []
    for p in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
        if p.name.startswith((".", "_")) or p.name.lower() in _META_FILES:
            continue
        if p.is_dir():
            if _belongs_to_all(p):
                continue
            info = {**_info(p / "mod.json"), **_info(p / "modinfo.json")}
            try:
                content = read_content(p)
                holds = bool(content)
            except PartsDontFit:
                holds = True
            if not holds:
                if content.unread:
                    unread += [f"{p.name}/{n}" for n in content.unread]
                elif _more_than_a_readme(p):
                    skipped.append(p.name)
                continue
            shown = p.name
        elif p.suffix.lower() == ".json":
            info = _info(p)
            if not (is_natt_format_3(p) or info.get("patches")):
                why = _read_error(p)
                if why:
                    unread.append(f"{p.name} ({why})")
                continue
            shown = _JSON_NAME.sub("", p.name)
        else:
            continue
        part = Part(
            # the window says "always installed" itself
            name=p.name, path=p,
            label=_shown(_REQUIRED.sub("", shown)) or _shown(shown),
            required=bool(_REQUIRED.search(shown) or _REQUIRED.search(
                _text(info, "title", "name"))),
            description=_text(info, "description"))
        found += (_inner_parts(part) if split(p.name) and not part.required
                  and p.is_dir() else None) or [part]
    return found


def _belongs_to_all(folder: Path) -> bool:
    """Whether a folder beside the parts is no part but game files or a
    packed archive."""
    return bool(_NUMBERED.match(folder.name)) or folder.name.lower() in (
        "meta", *_FILES_DIRS) or _bare_game_path(folder)


def _inner_parts(part: Part) -> list[Part] | None:
    """The parts in a folder like ``Optional`` that holds nothing but
    folders which can each be installed, or None for any other: ticking it
    would install all of them without a word."""
    skipped: list[str] = []
    unread: list[str] = []
    subs = _parts_in(part.path, skipped, unread)
    if len(subs) < 2 or skipped or unread or any(
            s.required or not s.path.is_dir() or _OPTION.match(s.path.name)
            or _only_bare_files(s.path) for s in subs):
        return None
    inside = {s.path.name for s in subs}
    if any(p.name not in inside and not _hidden(p.name) and (
            p.is_dir() or p.name.lower() in _META_FILES
            or not _for_readers((p.name,))) for p in part.path.iterdir()):
        return None             # a mod of its own
    return [replace(s, name=f"{part.name}/{s.name}",
                    label=f"{part.label} / {s.label}") for s in subs]


def _asides(root: Path, skipped: list[str]) -> list[Part]:
    """The folders of a pack that start with "_". Some authors keep extras
    there, some only leftovers: they are offered, and never ticked."""
    found = []
    for p in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if not p.is_dir() or not p.name.startswith("_") or _hidden(p.name):
            continue
        try:
            holds = bool(read_content(p))
        except PartsDontFit:
            holds = False
        if holds:
            found.append(Part(name=p.name, path=p, aside=True,
                              label=_shown(p.name) or p.name))
        elif _more_than_a_readme(p):
            skipped.append(p.name)
    return found


def _unwrap(root: Path) -> Path:
    """Past the folders that only wrap the pack."""
    for _ in range(4):
        subs = [d for d in root.iterdir()
                if d.is_dir() and not _hidden(d.name)]
        if (len(subs) != 1 or _NUMBERED.match(subs[0].name)
                or subs[0].name.lower() in ("files", "game_files")
                or any(f.suffix.lower() == ".json" and f.name != PARTS_FILE
                       for f in root.iterdir() if f.is_file())):
            break
        root = subs[0]
    return root


def _named_options(info: dict) -> tuple[list[str], bool] | None:
    """The folders ``modinfo.json`` names as ``variants`` and whether only
    one of them can be chosen, or None."""
    variants = info.get("variants")
    if not isinstance(variants, dict):
        return None
    names = []
    for o in variants.get("options") or []:
        if isinstance(o, dict):
            o = _text(o, "folder", "path", "dir", "name", "id")
        if isinstance(o, str) and o.strip("/\\ "):
            names.append(o.strip("/\\ "))
    single = _text(variants, "selection").lower() not in (
        "multiple", "multi", "any", "many")
    return (names, single) if len(names) > 1 else None


def _places(c: Content) -> frozenset | None:
    """Every place a part writes to, or None when that can't be told."""
    from cdumm.engine.variant_handler import (
        _change_spans,
        _variant_f3_slots,
        _variant_ranges,
    )
    if c.archives or c.plugins or any(
            not isinstance(ch, dict) or not _change_spans(ch)
            for _f, d in c.patches for p in d["patches"]
            if isinstance(p, dict) for ch in p.get("changes") or []):
        return None
    out: set = {("file", k) for k in c.loose}
    for _f, d in c.patches:
        out |= {(*place, a, b) for place, spans in _variant_ranges(d).items()
                for a, b, _what in spans}
    for _f, d in c.format3:
        out |= {("field", *slot) for slot in _variant_f3_slots(d)}
    return frozenset(out) or None


def _with_alternatives(parts: list[Part],
                       contents: list[Content]) -> list[Part]:
    """``parts`` with those marked as alternatives that write different
    things to exactly the same places and to nothing else. They are put
    next to each other: the player sees one choice."""
    same: dict[frozenset, list[int]] = {}
    for i, (p, c) in enumerate(zip(parts, contents, strict=True)):
        places = None if p.required or p.choice else _places(c)
        if places:
            same.setdefault(places, []).append(i)
    groups = {idxs[0]: idxs for idxs in same.values()
              if len(idxs) > 1 and all(
                  _content_clash(contents[i], contents[j])
                  for n, i in enumerate(idxs) for j in idxs[n + 1:])}
    grouped = {i for idxs in groups.values() for i in idxs}
    out: list[Part] = []
    for i, p in enumerate(parts):
        if i not in grouped:
            out.append(p)
        out += [replace(parts[j], choice=f"same{i}", can_skip=True)
                for j in groups.get(i, ())]
    return out


def read_pack(root: Path, title: str = "") -> Pack | None:
    """The pack at ``root``, or None when it is no mod in parts: a plain
    mod, or folders nothing says how to combine. ``title`` is for a pack
    that names none and isn't in a folder of its own."""
    if not root.is_dir():
        return None
    given = root
    skipped: list[str] = []
    unread: list[str] = []
    try:
        root = _unwrap(root)
        info = _info(root / "modinfo.json")
        manifest = _info(root / "dmm_pack.json")
        named = _named_options(info)
        option_names = {n.casefold() for n in named[0]} if named else set()
        declared = bool(manifest) or named is not None
        # A folder the author lists is one part, whatever is in it.
        parts = _parts_in(root, skipped, unread, lambda name: (
            not declared or any(n.replace("\\", "/").startswith(
                name.casefold() + "/") for n in option_names)))
        options = [p for p in parts if (
            {p.name.casefold(), p.label.casefold()} & option_names if named
            else p.path.is_dir() and _OPTION.match(p.name))]
        if len(options) > 1:
            if named is None or named[1]:
                chosen = {p.name for p in options}
                parts = [replace(p, choice="1", required=False)
                         if p.name in chosen else p for p in parts]
            if not manifest:
                # A JSON mod beside the options belongs to what they share.
                parts = [p for p in parts if p in options or p.choice
                         or p.path.is_dir()]
        if len(parts) < 2 or not (declared or len(options) > 1
                                  or any(p.required for p in parts)):
            return None
        if all(p.required for p in parts):
            return None             # nothing to choose here
        try:
            contents = [read_content(p.path, p.without) for p in parts]
        except PartsDontFit:
            contents = None         # part_clashes says so too
        if contents is not None:
            always = [c for p, c in zip(parts, contents, strict=True)
                      if p.required]
            if any(_content_clash(a, b, on_files=False)
                   for i, a in enumerate(always) for b in always[i + 1:]):
                return None     # they can't all be meant to be installed
            if declared:
                parts = _with_alternatives(parts, contents)
        # What lies beside the parts is installed with every choice.
        others = frozenset(p.name.split("/")[0] for p in parts) | {
            d.name for d in root.iterdir()
            if d.is_dir() and not _belongs_to_all(d)}
        shared = Part(
            name=".", path=root, required=True, without=others,
            label=_text(info, "title", "name") or title or _shown(root.name))
        left_out: list[str] = []
        try:
            content = read_content(root, others, beside=len(options) < 2)
        except PartsDontFit:
            if len(options) > 1:
                return None
            content, left_out = None, _files_in(root, others)
        if content is not None:
            unread += [n for n in content.unread if n not in unread]
            left_out = list(content.unused)
        if content and len(options) < 2 and contents is not None and (
                _one_mod(parts, contents) and not _one_mod(
                    [shared, *parts], [content, *contents])
                or any(p.required and _content_clash(content, c, False)
                       for p, c in zip(parts, contents, strict=True))):
            content, left_out = None, _files_in(root, others)
        if content:
            parts.insert(0, shared)
        parts += _asides(root, skipped)
    except OSError as e:
        logger.warning("could not read %s as a pack: %s", root, e)
        return None
    info = {**info, **{k: v for k, v in manifest.items() if v}}
    return Pack(
        root=root, parts=tuple(parts), declared=declared,
        skipped=tuple(skipped), unread=tuple(unread),
        left_out=tuple(left_out),
        title=_text(info, "title", "name") or (
            title if title and root == given else _shown(root.name)),
        version=_text(info, "version"), author=_text(info, "author"),
        description=_text(info, "description"))


def _files_in(root: Path, without: frozenset[str]) -> list[str]:
    """The files in ``root`` a player would miss."""
    rels = (f.relative_to(root).parts for f in sorted(root.rglob("*"))
            if f.is_file())
    return ["/".join(r) for r in rels if r[0] not in without
            and not any(map(_hidden, r)) and not _for_readers(r)]


def names_suggest_parts(names: list[str]) -> bool:
    """Whether an archive's file names look like a pack with parts, so it
    is worth extracting to ask :func:`read_pack`."""
    options: dict[str, set[str]] = {}
    beside: dict[str, set[str]] = {}
    infos = set()
    for n in names:
        segments = [s for s in n.replace("\\", "/").split("/") if s]
        if not segments:
            continue
        if segments[-1].lower() in ("dmm_pack.json", PARTS_FILE):
            return True
        if segments[-1].lower() == "modinfo.json":
            infos.add("/".join(segments[:-1]))
        for i, s in enumerate(segments):
            if _REQUIRED.search(_JSON_NAME.sub("", s)) and (
                    i < len(segments) - 1 or s.lower().endswith(".json")):
                return True
            if i == len(segments) - 1:
                break
            parent = "/".join(segments[:i])
            if _OPTION.match(s):
                options.setdefault(parent, set()).add(s)
            elif not _NUMBERED.match(s) and s.lower() != "files":
                beside.setdefault(parent, set()).add(s)
    return any(len(s) > 1 for s in options.values()) or any(
        len(beside.get(d, ())) > 1 for d in infos)


# ── what can be combined ─────────────────────────────────────────────

def _content_clash(a: Content, b: Content, on_files: bool = True) -> bool:
    """Whether two parts write different things to one place.
    ``on_files``: a byte patch for a file the other part ships counts."""
    if a.archives.keys() & b.archives.keys() or _two_versions(a, b):
        return True
    for x, y in ((a, b), (b, a)) if on_files else ():
        files = {t for k in x.loose for t in (k, _split(k)[1])}
        if any(str(p.get("game_file") or "").replace("\\", "/").lower()
               in files for _f, d in y.patches for p in d["patches"]
               if isinstance(p, dict)):
            return True
    return any(x.clash(y) for x in a.writes for y in b.writes)


def _two_versions(a: Content, b: Content) -> str | None:
    """A file two parts both bring, with different content."""
    for k, (name, f) in a.plugins.items():
        if k in b.plugins and not filecmp.cmp(
                f, b.plugins[k][1], shallow=False):
            return name
    by_inner = {}
    for k, (_n, f) in b.loose.items():
        by_inner.setdefault(_split(k)[1], []).append((_split(k)[0], f))
    for k, (name, f) in a.loose.items():
        number, inner = _split(k)
        for other, g in by_inner.get(inner, ()):
            if (not number or not other or number == other) and (
                    not filecmp.cmp(f, g, shallow=False)):
                return name
    return None


def _touched(path: Path) -> set[str]:
    """The names of the game files a folder is about, for one that
    :func:`read_content` can't put together (it has a choice inside)."""
    from cdumm.engine.crimson_browser_handler import _numbered_dir_index
    names = set()
    for f in path.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(path).parts
        at = _numbered_dir_index(rel)
        if f.suffix.lower() == ".json":
            data = _load(f)
            if isinstance(data.get("patches"), list):
                names |= {p.get("game_file") for p in data["patches"]
                          if isinstance(p, dict)}
            elif data.get("intents") or data.get("targets"):
                names |= {b.get("file") for b in _format3_blocks(data)}
        elif at is not None and _ARCHIVE.match("/".join(rel[at + 1:])):
            names.add(rel[at].zfill(4))
        elif at is not None or any(
                r.lower() in ("files", "game_files") for r in rel[:-1]):
            names.add(f.name)
    return {re.sub(r"\.(pabgb|pabgh)$", "", n.replace("\\", "/").lower()
                   ).rsplit("/", 1)[-1]
            for n in names if isinstance(n, str) and n}


def folder_clashes(paths: list[Path]) -> list[set[int]]:
    """For each folder of a pack, the indices of those it can't be
    combined with, from what they really change: bytes, fields, files and
    archives. A folder with a choice of its own is compared by the names
    of its files, and one that holds nothing known clashes with all."""
    contents: list[Content | None] = []
    for p in paths:
        try:
            contents.append(read_content(p) or None)
        except (PartsDontFit, OSError):
            contents.append(None)
    out = _clashes(contents)
    if None in contents:
        names = [_touched(p) for p in paths]
        for i, c in enumerate(contents):
            for j in out[i].copy():
                if (c is None or contents[j] is None) and (
                        names[i] and names[j] and not names[i] & names[j]):
                    out[i].discard(j)
                    out[j].discard(i)
    return out


def _clashes(contents: list[Content | None]) -> list[set[int]]:
    out: list[set[int]] = [set() for _ in contents]
    for i, a in enumerate(contents):
        for j in range(i + 1, len(contents)):
            b = contents[j]
            if a is None or b is None or _content_clash(a, b):
                out[i].add(j)
                out[j].add(i)
    return out


def part_clashes(pack: Pack) -> list[set[int]] | None:
    """:func:`folder_clashes` for a pack's optional parts, or None when
    the pack can't be one mod whatever is ticked. The required parts
    clash with nothing: the others are made to go on top of them. Parts
    that would be a mod of their own when ticked: :func:`split_ticks`."""
    try:
        contents = [read_content(p.path, p.without) for p in pack.parts]
    except (PartsDontFit, OSError):
        return None
    if not _one_mod(pack.parts, contents):
        return None
    try:
        _join([(p, c) for p, c in zip(pack.parts, contents, strict=True)
               if p.required], None)
    except PartsDontFit:
        return None
    except PartsRefused:
        pass                    # the import says why
    always = [i for i, p in enumerate(pack.parts) if p.required]
    clashes = _clashes(contents)
    for i in always:
        clashes[i] = set()
    clashes = [c - set(always) for c in clashes]
    for i, p in enumerate(pack.parts):
        for j, q in enumerate(pack.parts):
            if i != j and p.choice and p.choice == q.choice:
                clashes[i].add(j)
    return clashes


def _one_mod(parts: Iterable[Part], contents: list[Content]) -> bool:
    """Whether these parts can be one mod as far as whole archives go: no
    loose files or JSON changes beside them (Apply would refuse the whole
    mod for the archive), and none with the number of a required one."""
    if not any(c.archives for c in contents):
        return True
    if any(c.loose or c.patches or c.format3 for c in contents):
        return False
    always = [n for p, c in zip(parts, contents, strict=True)
              if p.required for n in c.archives]
    return len(set(always)) == len(always) and not any(
        c.archives.keys() & set(always)
        for p, c in zip(parts, contents, strict=True) if not p.required)


# ── putting parts together ───────────────────────────────────────────

def _split(key: str) -> tuple[str, str]:
    """A game path's folder number ("" when it has none) and the rest."""
    head, _, rest = key.partition("/")
    return (head, rest) if _NUMBERED.match(head) else ("", key)


def _add_loose(tree: dict[str, tuple[str, Path]],
               new: dict[str, tuple[str, Path]]) -> None:
    """Lay a part's files over ``tree``. A path without a folder number
    means the file of that path, whatever number it has."""
    for key, (name, file) in new.items():
        number, inner = _split(key)
        if number:
            tree.pop(inner, None)
            tree[key] = (name, file)
            continue
        same = [k for k in tree if _split(k)[1] == key]
        if len(same) > 1:
            raise PartsRefused(
                f"'{name}' could replace more than one file of this mod.")
        at = same[0] if same else key
        tree[at] = (tree[at][0] if same else name, file)


def _bytes_of(data: dict, which: str) -> bytes | None:
    raw = data.get(which)
    try:
        return bytes.fromhex(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def _patch_in(data: bytes, game_file: str,
              edits: list[tuple[str, dict, dict]]) -> bytes:
    """``data`` (a file the pack ships) with byte patches made in it.
    Each original is checked against ``data`` as shipped, at the offset
    the patch gives and nowhere else. ``edits``: (part, patch, change)."""
    from cdumm.engine.variant_handler import _number, _spans_overlap
    # each patch with its changes: (offset as written, original, patched)
    wants: dict[int, tuple[str, dict, list[tuple[int, bytes, bytes]]]] = {}
    for part, patch, change in edits:
        where = f"'{part}' changes {game_file}"
        old, new = _bytes_of(change, "original"), _bytes_of(change, "patched")
        if (change.get("type", "replace") != "replace" or not old
                or new is None or len(old) != len(new)):
            raise PartsRefused(
                f"{where} in a way that can't be made in this mod's own "
                "copy of the file.")
        offset = _number(change.get("offset"))
        if (offset is None or change.get("entry")
                or change.get("record_key") is not None):
            raise PartsRefused(
                f"{where} in a way that can't be made in this mod's own "
                "copy of the file.")
        wants.setdefault(id(patch), (part, patch, []))[2].append(
            (offset, old, new))
    writes: dict[tuple[int, int], tuple[bytes, str]] = {}
    for part, patch, changes in wants.values():
        # A patch is made in one place as a whole: after its signature, or
        # at its plain offsets if every change fits there (some mods carry
        # a signature their offsets don't count from).
        bases = [0]
        sig = _bytes_of(patch, "signature")
        if sig:
            at = data.find(sig)
            if at >= 0 and data.find(sig, at + 1) >= 0:
                raise PartsRefused(
                    f"'{part}' changes {game_file} in a way that can't be "
                    "made in this mod's own copy of the file.")
            bases = [at + len(sig), 0] if at >= 0 else []
        base = next((b for b in bases if all(
            b + o >= 0 and data[b + o:b + o + len(old)] == old
            for o, old, _new in changes)), None)
        if base is None:
            raise PartsClash(
                f"'{part}' changes {game_file}, but the bytes it expects "
                "aren't in this mod's copy of that file. The parts are from "
                "different versions, or this part was made for something "
                "else.")
        for offset, old, new in changes:
            span = (base + offset, base + offset + len(old))
            for other_span, (now, other) in writes.items():
                if not _spans_overlap(other_span, span):
                    continue
                if other == part:
                    if (other_span, now) != (span, new):
                        raise _twice(part, game_file)
                elif other_span != span:
                    raise PartsClash(
                        f"'{part}' and '{other}' change the same bytes of "
                        f"{game_file} and can't be combined.")
            writes[span] = (new, part)
    out = bytearray(data)
    for (a, b), (new, _part) in writes.items():
        out[a:b] = new
    return bytes(out)


def _twice(part: str, game_file: str) -> PartsRefused:
    return PartsRefused(
        f"'{part}' changes the same bytes of {game_file} more than once, "
        "and CDUMM can't tell which change is meant.")


def _stack(change: dict, at: int, mine: dict, mine_at: int) -> bool:
    """Make ``change`` inside the earlier change ``mine`` when it expects
    the bytes ``mine`` writes, or the ones it replaces."""
    old, new = _bytes_of(change, "original"), _bytes_of(change, "patched")
    was, now = _bytes_of(mine, "original"), _bytes_of(mine, "patched")
    if (not old or new is None or not was or now is None
            or len(old) != len(new) or len(was) != len(now)):
        return False
    a, b = at - mine_at, at - mine_at + len(old)
    if a < 0 or b > len(now) or old not in (now[a:b], was[a:b]):
        return False
    mine["patched"] = (now[:a] + new + now[b:]).hex()
    return True


def _merge_patches(items: list[tuple[str, dict]]) -> list[dict]:
    """The byte patches of several JSON parts as one list. A later part
    may change bytes an earlier one writes, if it expects them there."""
    from cdumm.engine.variant_handler import _change_spans, _spans_overlap
    out: list[dict] = []
    seen: dict[tuple, list[tuple[int, int, dict, str]]] = {}
    for part, patch in items:
        gf = str(patch.get("game_file") or "")
        key = (gf.lower(), str(patch.get("signature") or "").lower())
        kept = []
        for raw in patch.get("changes") or []:
            if not isinstance(raw, dict):
                continue
            change = dict(raw)
            spans = _change_spans(change)
            stacked = False
            for place, a, b in spans:
                for c, d, mine, other in seen.get((*key, place), []):
                    if not _spans_overlap((a, b), (c, d)):
                        continue
                    if other == part:
                        if a < b and c < d and (a, b, _bytes_of(
                                change, "patched")) != (c, d, _bytes_of(
                                    mine, "patched")):
                            raise _twice(part, gf)
                        continue
                    if not stacked and not _stack(change, a, mine, c):
                        raise PartsClash(
                            f"'{part}' and '{other}' change the same bytes "
                            f"of {gf} and can't be combined.")
                    stacked = True
            if stacked:
                continue
            kept.append(change)
            for place, a, b in spans:
                seen.setdefault((*key, place), []).append(
                    (a, b, change, part))
        if kept:
            out.append({**patch, "changes": kept})
    return out


def _format3_blocks(data: dict) -> list[dict]:
    if isinstance(data.get("targets"), list):
        return [b for b in data["targets"] if isinstance(b, dict)]
    return [{"file": data.get("target") or data.get("file"),
             "intents": data.get("intents") or []}]


def _join_format3(items: list[tuple[int, dict]]) -> list[dict]:
    """The target blocks of several Format 3 parts, given with their
    part's number. A value or new record an earlier part already gives is
    left out: Apply would refuse the second copy."""
    from cdumm.engine.variant_handler import _variant_f3_slots
    out: list[dict] = []
    last: dict[tuple, tuple[int, set[str]]] = {}
    for part, data in items:
        for block in _format3_blocks(data):
            if not isinstance(block.get("intents"), list):
                out.append(block)
                continue
            kept = []
            for it in block["intents"]:
                slots = _variant_f3_slots({"format": 3, "targets": [
                    {"file": block.get("file"), "intents": [it]}]})
                if slots and it.get("op", "set") in (
                        "set", "clone_record", "new_record") and all(
                        s in last and last[s][0] != part
                        and last[s][1] == what for s, what in slots.items()):
                    continue
                kept.append(it)
                last.update({s: (part, what) for s, what in slots.items()})
            if kept or not block["intents"]:
                out.append({**block, "intents": kept})
    return out


def _entry_id(entry) -> tuple[str, int]:
    return str(entry.paz_file).lower(), entry.offset


def _norm(path: str) -> str:
    """A path to compare: lower case, a data table under one of its two
    names (cdumm.archive.table_ext)."""
    from cdumm.archive.table_ext import to_legacy_name
    return to_legacy_name(path.lower())


def _game_places(path: str, game_dir: Path) -> list:
    """The game's files with the name of ``path``, from its own folders
    (from a mod's only when those have none)."""
    from cdumm.engine.json_patch_handler import _find_pamt_entries
    found = [e for e in _find_pamt_entries(path, game_dir)
             if Path(e.paz_file).parent.name.isdigit()]
    return [e for e in found
            if int(Path(e.paz_file).parent.name) <= 35] or found


def _place_shipped(key: str, game_dir: Path) -> tuple[str, int] | None:
    """The game file a shipped file replaces, found as the importer finds
    it (crimson_browser_handler.convert_to_paz_mod); None for a new one."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.crimson_browser_handler import _pamt_full_paths
    number, inner = _split(_norm(key))
    named = _game_places(inner, game_dir)
    if not number and named:
        number = max(Path(e.paz_file).parent.name for e in named)
    named = [e for e in named if Path(e.paz_file).parent.name == number]
    hits = [e for e in named if _norm(e.path) == inner]
    if named and not hits and "/" in inner:
        pamt = game_dir / number / "0.pamt"
        full = [_norm(p) for p in _pamt_full_paths(pamt) or ()]
        entries = parse_pamt(str(pamt), paz_dir=str(pamt.parent))
        hits = [e for p, e in zip(full, entries, strict=False) if p == inner]
        if not hits and inner.rsplit("/", 1)[0] in {
                p.rsplit("/", 1)[0] for p in full if "/" in p}:
            return None         # a new file in one of the game's folders
    hits = hits or [e for e in named if _norm(e.path).endswith("/" + inner)]
    if not hits and len(named) == 1:
        hits = named
    return _entry_id(hits[0]) if hits else None


def _own_file(tree: dict[str, tuple[str, Path]], game_file: str,
              part: str, game_dir: Path | None) -> str | None:
    """The key in ``tree`` a byte patch's ``game_file`` means: the exact
    path, with or without its folder number, or another way to write the
    path of the same game file (a pack may give just its name). None when
    the pack ships no such file."""
    low = _norm(game_file)
    unclear = PartsRefused(
        f"'{part}' changes {game_file} in a way that can't be made in "
        "this mod's own copy of the file.")
    hits = [k for k in tree if low in (_norm(k), _split(_norm(k))[1])]
    if not hits:
        name = low.rsplit("/", 1)[-1]
        named = [k for k in tree if _norm(k).rsplit("/", 1)[-1] == name]
        if not named:
            return None
        if game_dir is None:
            raise unclear
        number, inner = _split(low)
        found = [e for e in _game_places(inner, game_dir)
                 if not number or Path(e.paz_file).parent.name == number]
        meant = {_entry_id(e) for e in (
            [e for e in found if _norm(e.path) == inner] or found)}
        hits = [k for k in named if _place_shipped(k, game_dir) in meant]
        if not meant or (hits and len(meant) > 1):
            raise unclear
    if len(hits) > 1:
        raise unclear
    return hits[0] if hits else None


@dataclass
class _Joined:
    """What the ticked parts make together, before it is written."""
    tree: dict[str, tuple[str, Path]]
    baked: dict[str, bytes]
    archives: dict[str, Path]
    plugins: dict[str, tuple[str, Path]]
    patches: list[dict]
    format3: list[tuple[int, dict]]
    json_info: dict             # what the JSON's own fields say


def _join(items: list[tuple[Part, Content]],
          game_dir: Path | None) -> _Joined:
    """Put the parts on top of each other, or raise what stops it."""
    tree: dict[str, tuple[str, Path]] = {}
    archives: dict[str, Path] = {}
    brought: dict[str, str] = {}        # what brings an archive
    plugins: dict[str, tuple[str, Path]] = {}
    names = [p.label for p, _c in items]
    for part, c in items:
        loose = dict(c.loose)
        for key, own in c.unsure.items():
            if game_dir is not None and key in loose and not _game_places(
                    key, game_dir):
                plugins[key] = own, loose.pop(key)[1]
        _add_loose(tree, loose)
        for number, folder in c.archives.items():
            if number in archives:
                raise _not_one_mod(brought[number], part.label)
            archives[number] = folder
            brought[number] = part.label
        plugins.update(c.plugins)
    f3 = [(i, d) for i, (_p, c) in enumerate(items) for _f, d in c.format3]

    inside: dict[str, list[tuple[str, dict, dict]]] = {}
    outside: list[tuple[str, dict]] = []
    sources: list[tuple[dict, bool]] = []   # (JSON, whether for a table)
    for part, c in items:
        for _f, data in c.patches:
            for patch in data["patches"]:
                if not isinstance(patch, dict):
                    continue
                gf = str(patch.get("game_file") or "").replace(
                    "\\", "/").strip("/")
                key = _own_file(tree, gf, part.label, game_dir)
                if key is None:
                    outside.append((part.label, patch))
                    sources.append((data, _norm(gf).endswith(
                        (".pabgb", ".pabgh"))))
                    continue
                inside.setdefault(key, []).extend(
                    (part.label, patch, ch)
                    for ch in patch.get("changes") or []
                    if isinstance(ch, dict))
    if archives and (tree or outside or f3):
        raise _not_one_mod(*names)      # whole archives and files
    if outside and f3:
        raise _not_one_mod(*names)      # one mod has one kind of JSON
    baked = {key: _patch_in(tree[key][1].read_bytes(), tree[key][0], edits)
             for key, edits in inside.items()}
    return _Joined(tree, baked, archives, plugins, _merge_patches(outside),
                   f3, _json_info(sources or [(d, False) for _i, d in f3]))


def _json_info(sources: list[tuple[dict, bool]]) -> dict:
    """What the parts' JSON files say about themselves that counts when
    their changes are read: the game version, if they agree, and whether a
    table may be changed only in part, if every one for a table says so."""
    from cdumm.engine.json_patch_handler import _allow_partial_apply
    out = {}
    versions = {v for d, _t in sources for v in [
        _text({**(d["modinfo"] if isinstance(d.get("modinfo"), dict)
                  else {}), **d}, "game_version")] if v}
    if len(versions) == 1:
        out["game_version"] = versions.pop()
    tables = [d for d, table in sources if table]
    if tables and all(map(_allow_partial_apply, tables)):
        out["allow_partial_apply"] = True
    return out


def split_ticks(pack: Pack, names: Iterable[str], game_dir: Path | None,
                ) -> tuple[list[str], list[Part]] | None:
    """The parts ticked in the window: the names of those to install as one
    mod, and the ones that need a mod of their own, like a byte patch for a
    file this mod doesn't ship next to a Format 3 file. None when the pack
    can't be split that way. A refusal for any other reason is left to the
    import, which tells the player."""
    items = [(p, read_content(p.path, p.without, beside=p.name == "."))
             for p in pack.picked(names)]

    def fits(some: list[tuple[Part, Content]]) -> bool:
        try:
            _join(some, game_dir)
        except PartsDontFit:
            return False
        except PartsRefused:
            pass
        return True
    if fits(items):
        return [p.name for p, _c in items], []
    one = [i for i in items if i[0].required]
    alone = [i for i in items if not i[0].required]
    for _ in range(2):          # a later part can bring the file for one
        for item in list(alone):
            if fits([*one, item]):
                one.append(item)
                alone.remove(item)
    if not one or any(p.choice and not p.can_skip for p, _c in alone):
        return None
    together = {p.name for p, _c in one}
    return ([p.name for p, _c in items if p.name in together],
            [p for p, _c in alone])


def compose(pack: Pack, picked: list[Part], dest: Path,
            game_dir: Path | None = None) -> Composed:
    """Write the ticked parts of ``pack`` to ``dest`` as one plain mod.

    Files of a later part replace an earlier part's, if the author lists
    the parts or one of the two is required. Raises PartsRefused
    or PartsDontFit, and guesses nothing: a patch whose original bytes
    aren't there stops it. ``game_dir`` tells whether a path that is
    written another way than the pack's own file means the same one."""
    for choice in {p.choice for p in pack.parts if p.choice}:
        ticked = sum(p.choice == choice for p in picked)
        if ticked != 1 and (ticked or not all(
                p.can_skip for p in pack.parts if p.choice == choice)):
            names = ", ".join(
                f"'{p.label}'" for p in pack.parts if p.choice == choice)
            raise PartsRefused(f"Pick one of: {names}")
    items = [(p, read_content(p.path, p.without, beside=p.name == "."))
             for p in picked]
    optional = [] if pack.declared else [
        i for i in items if not i[0].required]
    for n, (part, c) in enumerate(optional):
        for other, d in optional[:n]:
            both = _two_versions(d, c)
            if both:
                raise PartsClash(
                    f"'{part.label}' and '{other.label}' both bring {both}, "
                    "each its own version. Only one of them can be used.")
    made = _join(items, game_dir)
    tree, archives, f3 = made.tree, made.archives, made.format3
    if not (archives or tree or made.patches or f3):
        raise PartsRefused("The ticked parts hold nothing CDUMM can install.")

    info = {"title": pack.title, "name": pack.title}
    for k in ("version", "author", "description"):
        if getattr(pack, k):
            info[k] = getattr(pack, k)
    for part in reversed([p for p in picked if p.path.is_dir()]):
        own = {**_info(part.path / "mod.json"),
               **_info(part.path / "modinfo.json")}
        info.update({k: own[k] for k in _CARRIED if own.get(k)})
    dest.mkdir(parents=True, exist_ok=True)
    if archives:
        (dest / "modinfo.json").write_text(json.dumps(info), encoding="utf-8")
        for number, folder in archives.items():
            shutil.copytree(folder, dest / number)
    elif tree:
        (dest / "mod.json").write_text(
            json.dumps({"modinfo": info}), encoding="utf-8")
        for key, (name, file) in tree.items():
            to = dest / "files" / name
            to.parent.mkdir(parents=True, exist_ok=True)
            if key in made.baked:
                to.write_bytes(made.baked[key])
            else:
                shutil.copyfile(file, to)
    # These two beside the mod's folder, so its import doesn't see them.
    plugins = dest.with_name(dest.name + "-plugins")
    for name, file in made.plugins.values():
        to = plugins / name
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, to)
    json_path = None
    if made.patches or f3:
        json_path = dest.with_name(dest.name + "-changes") / "changes.json"
        json_path.parent.mkdir()
        info |= made.json_info
        body = ({"format": 3, "modinfo": info,
                 "targets": _join_format3(f3)}
                if f3 else {**info, "modinfo": info,
                            "patches": made.patches})
        json_path.write_text(json.dumps(body, indent=1), encoding="utf-8")
    return Composed(dest, plugins, json_path, bool(f3),
                    bool(archives or tree))


# ── installing ───────────────────────────────────────────────────────

def write_choice(file: Path, names: list[str], *, root: Path | None = None,
                 title: str | None = None) -> Path:
    """Write the file that says which parts are ticked. Without ``root``
    the pack is the folder it lies in."""
    data: dict = {"parts": list(names)}
    if root is not None:
        data["root"] = str(root)
    if title:
        data["title"] = title
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data, indent=1, ensure_ascii=False),
                    encoding="utf-8")
    return file


def installed_parts(db, mod_id: int) -> list[dict]:
    """The parts of an installed mod, as :func:`describe` made them, or
    [] for a mod without parts."""
    row = db.connection.execute(
        "SELECT parts FROM mods WHERE id = ?", (mod_id,)).fetchone()
    try:
        data = json.loads(row[0]) if row and row[0] else []
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def describe(pack: Pack, ticked: set[str]) -> list[dict]:
    """The pack's parts as the choice window and the settings panel show
    them: ``group`` 0 and up for alternatives (one is chosen), else -1.
    Parts that can't be combined are named in ``clashes`` (ticking one
    unticks those). When the author lists the parts himself, those that
    can be made on top of each other are in ``overlaps`` instead: both can
    be ticked, the lower one counts.
    Alternatives that need not be chosen end with a row for none of them
    (``none``, with no file name)."""
    clashes = part_clashes(pack) or [set() for _ in pack.parts]
    fits = _fit_on_each_other(pack, clashes) if pack.declared else set()
    choices = sorted({p.choice for p in pack.parts if p.choice})
    out = []
    for i, (p, others) in enumerate(zip(pack.parts, clashes, strict=True)):
        row = {"label": p.label, "filename": p.name, "required": p.required,
               "description": p.description,
               "group": choices.index(p.choice) if p.choice else -1,
               "enabled": p.required or p.name.casefold() in ticked}
        if p.aside:
            row["aside"] = True
        for j in sorted(others):
            q = pack.parts[j]
            if not p.choice or q.choice != p.choice:
                row.setdefault("overlaps" if (min(i, j), max(i, j)) in fits
                               else "clashes", []).append(q.name)
        out.append(row)
        members = [q for q in pack.parts if q.choice == p.choice]
        if p.can_skip and p is members[-1]:
            out.append({
                "label": "None of these", "filename": "", "none": True,
                "required": False, "description": "", "group": row["group"],
                "enabled": not any(
                    q.name.casefold() in ticked for q in members)})
    return out


def _fit_on_each_other(pack: Pack,
                       clashes: list[set[int]]) -> set[tuple[int, int]]:
    """The pairs in ``clashes`` that can be installed together, the later
    part on top of the earlier one."""
    if not any(clashes):
        return set()
    items = [(p, read_content(p.path, p.without, beside=p.name == "."))
             for p in pack.parts]
    base = [i for i in items if i[0].required]

    def works(*nums: int) -> bool:
        try:
            _join(base + [items[n] for n in nums], None)
        except PartsClash:
            return False
        except PartsRefused:
            pass                # for a reason that isn't the other part
        return True
    return {(i, j) for i, others in enumerate(clashes) for j in others
            if i < j and (works(i, j) or not (works(i) and works(j)))}


def choice_title(path: Path) -> str:
    """What to call the import of ``path`` in the window: the mod's name
    for a choice file, else the file's."""
    if path.name != PARTS_FILE:
        return path.name
    return str(_load(path).get("title") or path.parent.name)


def _pack_root(choice: Path, data: dict) -> Path:
    """The pack's folder. A mod can ship a file of this name too, so
    ``root`` counts only in one CDUMM wrote to its own temp folder. Any
    other could name every folder of the PC, or one on the network."""
    home = choice.parent
    if data.get("root") and home.name.startswith(CHOICE_TEMP) and (
            home.parent.resolve() == Path(tempfile.gettempdir()).resolve()):
        return Path(str(data["root"]))
    return home


def import_pack(choice: Path, game_dir: Path, db, snapshot, deltas_dir: Path,
                existing_mod_id: int | None = None) -> ModImportResult:
    """Install the pack named by a choice file as one mod."""
    from cdumm.engine.import_handler import _checks_whole_tables
    return _checks_whole_tables(_import_pack)(
        choice, game_dir, db, snapshot, deltas_dir,
        existing_mod_id=existing_mod_id)


def _import_pack(choice: Path, game_dir: Path, db, snapshot,
                 deltas_dir: Path,
                 existing_mod_id: int | None = None) -> ModImportResult:
    from cdumm.engine import import_handler as ih
    if choice.is_dir():
        choice = choice / PARTS_FILE
    data = _load(choice)
    root = _pack_root(choice, data)
    result = ih.ModImportResult(str(data.get("title") or root.name))
    names = data.get("parts")
    pack = (read_pack(root, title=str(data.get("title") or ""))
            if isinstance(names, list) else None)
    if pack is None:
        result.error = (f"{root.name} is not a mod in parts CDUMM can read."
                        + ih._still_installed_note(existing_mod_id))
        return result
    if data.get("title"):
        pack = replace(pack, title=str(data["title"]))
    before = None
    if existing_mod_id is not None and not ih._is_own_source(
            root, deltas_dir, existing_mod_id):
        # A new version, not another choice in the installed one.
        before = mod_companions.before_update(db, existing_mod_id, False)
        own_files = own_game_files(db, deltas_dir, existing_mod_id)
    try:
        # The importers below see one part of the mod each: what an update
        # takes off its cards is told here.
        with ih._outermost_import(), ih.import_staging_dir(
                game_dir, ih._cfg_for(db)) as tmp:
            picked = pack.picked([str(n) for n in names])
            composed = compose(pack, picked, Path(tmp) / "mod", game_dir)
            left_out = _unplaced(composed, game_dir)
            result = _install(pack, picked, composed, root, game_dir, db,
                              snapshot, deltas_dir, existing_mod_id)
            if left_out and not result.error:
                left_out = _add_new_files(
                    composed, left_out, result, game_dir, db, snapshot,
                    deltas_dir)
    except PartsRefused as e:
        result.error = str(e) + ih._still_installed_note(existing_mod_id)
        return result
    if not result.error:
        for text in _not_installed(pack, picked, left_out):
            _note(result, text)
        if before is not None:
            for text in mod_companions.settle_pack(
                    db, existing_mod_id, before, _held(pack, picked),
                    lambda mid: ih.card_game_files(db, deltas_dir, mid),
                    files_to_miss(db, existing_mod_id, own_files)):
                _note(result, text)
            db.connection.commit()
    return result


def own_game_files(db, deltas_dir: Path, mod_id: int,
                   ) -> list[tuple[str, list[str]]]:
    """The game files of mod ``mod_id``, before an update of it: those of
    each ticked part with the part's name, or, for a mod without parts,
    those that came next to its JSON, with ''."""
    from cdumm.engine.import_handler import card_game_files
    ticked = [r["filename"] for r in installed_parts(db, mod_id)
              if r.get("enabled") and r.get("filename")]
    if not ticked:
        return [("", card_game_files(db, deltas_dir, mod_id))]
    pack = read_pack(_source(db, mod_id))
    out = []
    for p in pack.picked(ticked) if pack else ():
        with suppress(PartsDontFit, OSError):
            out.append((p.name, [n for n, _f in read_content(
                p.path, p.without, beside=p.name == ".").loose.values()]))
    return out


def files_to_miss(db, mod_id: int,
                  had: list[tuple[str, list[str]]]) -> list[str]:
    """The files of :func:`own_game_files` to look for in the new version on
    card ``mod_id``. Not those of a part the player has just unticked."""
    off = {str(r.get("filename")).casefold()
           for r in installed_parts(db, mod_id) if not r.get("enabled")}
    return list(dict.fromkeys(
        f for part, files in had if part.casefold() not in off
        for f in files))


def _held(pack: Pack, picked: list[Part]) -> mod_companions.PackFiles:
    """What ``pack`` holds, to find the cards its files were on."""
    out = mod_companions.PackFiles()
    ticked = {p.name for p in picked}
    for part in pack.parts:
        on = part.name in ticked
        try:
            c = read_content(part.path, part.without, beside=part.name == ".")
        except (PartsDontFit, OSError):
            out.unclear = True
            continue
        out.unclear |= bool(c.archives)     # their files aren't listed
        for f, doc in (*c.patches, *c.format3):
            out.docs.append((f.relative_to(pack.root).as_posix(),
                             mod_companions.doc_title(doc), part.label, on))
        for _name, f in c.loose.values():
            key = f.name.lower()
            out.files[key] = on or out.files.get(key, False)
    return out


def installed_pack(db, mod_id: int) -> mod_companions.PackFiles | None:
    """:func:`_held` for an installed mod, or None for one that isn't in
    parts."""
    rows = installed_parts(db, mod_id)
    if not rows:
        return None
    pack = read_pack(_source(db, mod_id))
    if pack is None:
        return mod_companions.PackFiles(unclear=True)
    return _held(pack, pack.picked(
        [r["filename"] for r in rows if r.get("enabled")]))


def _source(db, mod_id: int) -> Path:
    row = db.connection.execute(
        "SELECT source_path FROM mods WHERE id = ?", (mod_id,)).fetchone()
    return Path((row and row[0]) or "-")


def _not_installed(pack: Pack, picked: list[Part],
                   left_out: list[str]) -> list[str]:
    """What the message says about files that weren't installed."""
    unread, unused = list(pack.unread), list(pack.left_out)
    for p in picked:
        if p.name == ".":
            continue            # the pack's own lists have those
        c = read_content(p.path, p.without)
        at = f"{p.name}/" if p.path.is_dir() else ""
        unread += [at + n for n in c.unread]
        unused += [at + n for n in c.unused]
    out = []
    if left_out:
        out.append(
            f"{len(left_out)} game file(s) of this mod were not installed: "
            f"{_few(left_out)}")
    if unread:
        out.append(
            f"{len(unread)} .json file(s) of this mod could not be read, so "
            f"nothing of them was installed: {_few(unread)}")
    if unused:
        out.append(
            f"{len(unused)} file(s) of this mod were not installed, because "
            f"CDUMM can't use them here: {_few(unused)}")
    return out


def _note(result: ModImportResult, text: str | None) -> None:
    if text:
        result.info = f"{result.info}\n{text}" if result.info else text


def _unplaced(composed: Composed, game_dir: Path) -> list[str]:
    """Files given without a folder number that the game doesn't have:
    the importer can't place them (a new texture it can). They are taken
    out of what it gets, for :func:`_add_new_files`."""
    from cdumm.engine.crimson_browser_handler import (
        _resolve_files_to_directories,
    )
    files = composed.folder / "files"
    if not files.is_dir():
        return []
    every = [f for f in files.rglob("*") if f.is_file()]
    bare = [(f.relative_to(files).as_posix(), f) for f in every
            if not _NUMBERED.match(f.relative_to(files).parts[0])]
    if not bare:
        return []
    _found, missing = _resolve_files_to_directories(bare, game_dir)
    left = sorted(n for n, _f in missing if not n.lower().endswith(".dds"))
    if left and len(left) == len(every):
        if composed.json_path is None:
            raise PartsRefused(
                "The game has none of this mod's files, and they came "
                "without a folder number, so CDUMM can't tell where they "
                f"belong: {_few(left)}")
        composed.has_files = False
    for name in left:
        to = composed.new_files / name
        to.parent.mkdir(parents=True, exist_ok=True)
        os.replace(files / name, to)
    return left


def _add_new_files(composed: Composed, names: list[str],
                   result: ModImportResult, game_dir: Path, db, snapshot,
                   deltas_dir: Path) -> list[str]:
    """Add the files :func:`_unplaced` took out to the game as new ones, on
    the mod's card. As in a mod without parts, that takes a Format 3 file
    beside them, which is what makes the game look for them. Returns the
    others, each with the reason."""
    from cdumm.engine import import_handler as ih
    why = dict.fromkeys(names, ih.NO_SUCH_FILE)
    done: set[str] = set()
    if composed.is_format3:
        _res, added, done = ih._install_new_game_files(
            composed.new_files, names, result.mod_id, result.name, game_dir,
            db, snapshot, deltas_dir, why)
        if added:
            result.changed_files = list(result.changed_files) + added
            _note(result, ih._new_files_note(added))
    return [f"{n} ({why[n]})" for n in names if n not in done]


def _plugins_before(db, mod_id: int | None, source: Path) -> set[str]:
    """The plugins of the parts that are ticked in the installed mod."""
    ticked = [p["filename"] for p in (
        installed_parts(db, mod_id) if mod_id is not None else [])
        if p.get("enabled")]
    try:
        old = read_pack(source) if ticked else None
        return {k for p in (old.picked(ticked) if old else ())
                for k in read_content(p.path, p.without,
                                      beside=p.name == ".").plugins
                if k.endswith(_LOADERS)}
    except (PartsDontFit, OSError):
        return set()


def _plugins_stay_note(names: set[str], game_dir: Path) -> str | None:
    """A plugin in bin64 may belong to another mod too, so changing the
    choice doesn't remove it. The player is told."""
    from cdumm.asi.asi_manager import AsiManager
    on = ", ".join(
        p.path.name for p in AsiManager(game_dir / "bin64").scan()
        if p.enabled and p.path.name.lower() in names) if names else ""
    return (
        "The plugins of the parts you turned off are still installed and "
        f"running: {on}. Turn them off or remove them on the ASI Mods page."
        ) if on else None


def _install(pack: Pack, picked: list[Part], composed: Composed, root: Path,
             game_dir: Path, db, snapshot, deltas_dir: Path,
             existing: int | None) -> ModImportResult:
    from cdumm.engine import import_handler as ih
    sources = deltas_dir.parent / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    # The pack's own copy, made before anything is installed: it may be
    # read from sources/<id>, and the importers refill that folder.
    kept = Path(tempfile.mkdtemp(prefix=".parts-", dir=sources))
    swapping = False
    try:
        try:
            shutil.copytree(root, kept, dirs_exist_ok=True)
            write_choice(kept / PARTS_FILE, [p.name for p in picked],
                         title=pack.title)
        except OSError as e:
            raise PartsRefused(
                "The mod's files could not be copied into CDMods "
                f"({e}).") from e
        old_json = _json_source(db, existing)
        old_plugins = _plugins_before(db, existing, sources / str(existing))
        result = _install_composed(composed, sources, game_dir, db, snapshot,
                                   deltas_dir, existing)
        if result.error or not result.mod_id:
            result.error = (result.error
                            or "The mod's files could not be installed.")
            return result
        mod_id = result.mod_id
        result.asi_staged = _stage_plugins(composed.plugins, deltas_dir)
        ticked = {p.name.casefold() for p in picked}
        conn = db.connection
        conn.execute(
            "UPDATE mods SET parts = ?, configurable = 1, variants = NULL, "
            "disabled_patches = NULL, source_path = ?, "
            "version = COALESCE(?, version), author = COALESCE(?, author), "
            "description = COALESCE(?, description) WHERE id = ?",
            (json.dumps(describe(pack, ticked), ensure_ascii=False),
             str(sources / str(mod_id)), pack.version or None,
             pack.author or None, pack.description or None, mod_id))
        conn.commit()
        swapping = True  # from here the swap looks after the copy
        error = ih._move_source_copy_in(sources / str(mod_id), kept)
        if error is not None:
            _note(result, ih._source_not_saved_note(
                sources / str(mod_id), error))
        _delete_unused_json(conn, old_json, deltas_dir)
        _note(result, _plugins_stay_note(old_plugins - {
            f.name.lower() for f in composed.plugins.glob("*")},
            game_dir))
        return result
    finally:
        if kept.exists() and not swapping:
            ih._remove_tree(kept)


def _json_source(db, mod_id: int | None) -> str | None:
    row = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
    return row[0] if row else None


def _stage_plugins(folder: Path, deltas_dir: Path) -> list[str]:
    """Copy the plugins, with the files beside them, to where the window
    installs them from after the import. It takes that whole folder, and
    names what it leaves out."""
    if not folder.is_dir():
        return []
    to = deltas_dir / "_asi_staging" / uuid.uuid4().hex
    shutil.copytree(folder, to)
    return [str(f) for f in sorted(to.iterdir()) if f.is_file()]


def _install_composed(composed: Composed, sources: Path, game_dir: Path, db,
                      snapshot, deltas_dir: Path,
                      existing: int | None) -> ModImportResult:
    """Import what :func:`compose` wrote, as one row."""
    from cdumm.engine import import_handler as ih
    conn = db.connection
    changes = None
    if composed.json_path is not None:
        importer = (ih.import_from_natt_format_3 if composed.is_format3
                    else ih.import_from_json_patch)
        # Beside files, the changes are a row of their own until the files
        # are in, so a refusal here leaves the installed mod alone.
        changes = importer(
            composed.json_path, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=None if composed.has_files else existing)
        if changes.error or not changes.mod_id:
            return changes
        if not composed.has_files:
            return changes
        conn.execute("UPDATE mods SET enabled = 0 WHERE id = ?",
                     (changes.mod_id,))
        conn.commit()
    json_source = _json_source(db, changes.mod_id) if changes else None
    ok = False
    try:
        result = ih.import_from_folder(
            composed.folder, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=existing)
        if not result.error and result.mod_id:
            conn.execute("UPDATE mods SET json_source = ? WHERE id = ?",
                         (json_source, result.mod_id))
            if changes is not None:
                conn.execute(
                    "UPDATE mod_deltas SET mod_id = ? WHERE mod_id = ?",
                    (result.mod_id, changes.mod_id))
                _note(result, changes.info)
            ok = True
        conn.commit()
    finally:
        # The changes' own row goes, also when the import raised.
        if changes is not None:
            conn.rollback()
            conn.execute("DELETE FROM mod_deltas WHERE mod_id = ?",
                         (changes.mod_id,))
            conn.execute("DELETE FROM mods WHERE id = ?", (changes.mod_id,))
            conn.commit()
            left = [sources / str(changes.mod_id)]
            if not ok:
                left.append(deltas_dir / str(changes.mod_id))
                _delete_unused_json(conn, json_source, deltas_dir)
            for folder in left:
                if folder.exists():
                    ih._remove_tree(folder)
    return result


def _delete_unused_json(conn, path: str | None, deltas_dir: Path) -> None:
    if not path or Path(path).parent != deltas_dir.parent / "mods":
        return
    if conn.execute("SELECT 1 FROM mods WHERE json_source = ?",
                    (path,)).fetchone() is None:
        try:
            os.unlink(path)
        except OSError as e:
            logger.debug("could not delete %s: %s", path, e)


def _stamp(f: Path) -> tuple[int, int]:
    s = f.stat()
    return s.st_size, s.st_mtime_ns


def _delete_pack(folder: Path, files: dict[Path, tuple[int, int]]) -> bool:
    """Delete a pack's copy, but nothing the new version put there. Returns
    whether the folder is gone too."""
    from cdumm.engine.mod_manager import _unlink_clearing_read_only
    # first the file that makes it a mod in parts
    for f in sorted(files, key=lambda f: f.name != PARTS_FILE):
        try:
            if _stamp(f) == files[f]:
                _unlink_clearing_read_only(f)
        except OSError as e:
            logger.warning("could not delete %s: %s", f, e)
    for d in sorted((d for d in folder.rglob("*") if d.is_dir()),
                    key=lambda d: -len(d.parts)):
        with suppress(OSError):
            d.rmdir()           # only empty ones go
    with suppress(OSError):
        folder.rmdir()
    return not folder.exists()


def updating_without_parts(db, mod_id: int | None,
                           run: Callable[[], ModImportResult],
                           ) -> ModImportResult:
    """``run`` an import that isn't a pack's over ``mod_id``. When that
    mod has parts, the new version ends that: its files replace the pack
    in ``sources/<id>`` and the settings panel shows no parts. The
    importers leave that folder alone when the new version is only a JSON;
    then the pack is deleted here, or Reimport would bring it back."""
    if mod_id is None or not installed_parts(db, mod_id):
        return run()
    conn = db.connection

    def configurable(on: int) -> None:
        conn.execute("UPDATE mods SET configurable = ? WHERE id = ?",
                     (on, mod_id))
        conn.commit()

    pack = _source(db, mod_id)
    had = _ticked_parts(db, mod_id)
    before = ({f: _stamp(f) for f in pack.rglob("*") if f.is_file()}
              if (pack / PARTS_FILE).is_file() else {})
    # A time of its own shows whether the new version wrote the JSON again.
    json_file = _json_source(db, mod_id)
    json_time = None
    if json_file and Path(json_file).is_file():
        with suppress(OSError):
            os.utime(json_file)
            json_time = _stamp(Path(json_file))
    # the importers keep a configurable mod's sources/<id>
    configurable(0)
    ok = False
    try:
        result = run()
        ok = result is not None and not result.error
    finally:
        if not ok:
            conn.rollback()
            configurable(1)
    if ok:
        conn.execute("UPDATE mods SET parts = NULL WHERE id = ?", (mod_id,))
        if (json_time and _json_source(db, mod_id) == json_file
                and Path(json_file).is_file()
                and _stamp(Path(json_file)) == json_time):
            # The new version has game files only.
            from cdumm.steam_fetch.offers import forget_refusals
            forget_refusals(conn, mod_id)
            conn.execute("UPDATE mods SET json_source = NULL WHERE id = ?",
                         (mod_id,))
            _delete_unused_json(conn, json_file, pack.parent.parent / "deltas")
        if before and (pack / PARTS_FILE).is_file() and _delete_pack(
                pack, before):
            conn.execute("UPDATE mods SET source_path = NULL WHERE id = ? "
                         "AND source_path = ?", (mod_id, str(pack)))
        conn.commit()
        for text in _lost_parts(db, had, mod_id):
            _note(result, text)
    return result


@dataclass
class _TickedPart:
    """What was installed of a part, to look for it in another version."""
    label: str
    required: bool
    places: set = field(default_factory=set)    # what its JSON files write
    names: set[str] = field(default_factory=set)    # its other files
    plugins: set[str] = field(default_factory=set)


def _ticked_parts(db, mod_id: int) -> list[_TickedPart]:
    """The ticked parts of an installed mod, [] for one without parts."""
    rows = [r for r in installed_parts(db, mod_id)
            if r.get("enabled") and not r.get("none")]
    pack = read_pack(_source(db, mod_id)) if rows else None
    parts = {p.name: p for p in pack.parts} if pack else {}
    out = []
    for r in rows:
        had = _TickedPart(str(r.get("label")), bool(r.get("required")))
        out.append(had)
        part = parts.get(r.get("filename"))
        if part is None:
            continue
        try:
            c = read_content(part.path, part.without, beside=part.name == ".")
        except (PartsDontFit, OSError):
            continue
        had.places = _doc_places([d for _f, d in (*c.patches, *c.format3)])
        had.names = {f.name.lower() for _n, f in c.loose.values()} | {
            f"{number}/" for number in c.archives}
        had.plugins = {k for k in c.plugins if k.endswith(_LOADERS)}
    return out


def _doc_places(docs: list[dict]) -> set:
    """Every place these JSON files write to. A change it can't tell the
    place of counts as itself."""
    out: set = set()
    for d in docs:
        f3 = d.get("format") == 3
        found = _places(Content(format3=[(Path(), d)]) if f3
                        else Content(patches=[(Path(), d)])
                        ) if f3 or isinstance(d.get("patches"), list) else ()
        out |= found if found is not None else {
            json.dumps(p, sort_keys=True) for p in d.get("patches") or []}
    return out


def _lost_parts(db, had: list[_TickedPart], mod_id: int) -> list[str]:
    """What to tell the player when the mod has no parts any more, now it
    is on card ``mod_id``: the parts he had ticked that aren't all in it. A
    required part changes with every version, so it is only named when
    nothing of it is there."""
    if not had:
        return []
    from cdumm.engine.import_handler import card_game_files
    conn = db.connection
    cards = {mod_id} | {m for (m,) in conn.execute(
        "SELECT mod_id FROM mod_companions WHERE primary_id = ? AND "
        "mod_id IS NOT NULL AND switched_off = 0", (mod_id,))}
    docs: list[dict] = []
    names: set[str] = set()
    for card in cards:
        source = _json_source(db, card)
        if not source:
            continue
        docs.append(_load(Path(source)))
        # the deltas folder: beside the one with the JSON files
        names |= {n.rsplit("/", 1)[-1].lower() for n in card_game_files(
            db, Path(source).parent.parent / "deltas", card)}
    for card in cards:
        folder = _source(db, card)
        for f in folder.rglob("*") if folder.is_dir() else ():
            if f.is_file():
                names |= {f.name.lower(), f"{f.parent.name}/"}
        names |= {e.rsplit("/", 1)[-1].lower() for (e,) in conn.execute(
            "SELECT DISTINCT entry_path FROM mod_deltas WHERE mod_id = ? "
            "AND entry_path IS NOT NULL", (card,))}
    places = _doc_places(docs)
    gone, plugins = [], set()
    for p in had:
        what = p.places | p.names
        there = p.places & places | p.names & names
        if not what and p.plugins:
            plugins |= p.plugins - names
        elif not there or (not p.required and there != what):
            gone.append(p.label)
            plugins |= p.plugins - names
    out = []
    if gone:
        out.append(
            "This version doesn't have everything from the parts you had "
            "ticked. What is missing no longer changes the game: "
            f"{_few(gone)}")
    if plugins:
        out.append(
            "These plugins came with parts of the version you had and stay "
            f"installed: {_few(sorted(plugins))}. Turn them off or remove "
            "them on the ASI Mods page if you don't want them.")
    return out


def lost_parts(db, old_id: int, mod_id: int) -> list[str]:
    """:func:`_lost_parts` where card ``mod_id`` takes the place of
    ``old_id``. [] when it is in parts too: the window lists those."""
    if installed_parts(db, mod_id):
        return []
    return _lost_parts(db, _ticked_parts(db, old_id), mod_id)
