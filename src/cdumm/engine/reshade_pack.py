"""ReShade preset packs: a preset .ini plus the shaders and textures it uses.

Packs such as Visual Redux ship one or more preset ``.ini`` files next to a
``Shaders/`` folder (``.fx`` / ``.fxh``) and a ``Textures/`` folder. A preset
on its own loads with its effects missing, so the pack is installed whole:

  - presets go into the preset folder (``[INSTALL] BasePath=``, else bin64),
    the folder the ReShade page lists;
  - shaders go into a folder of ``[GENERAL] EffectSearchPaths=`` in the
    ReShade.ini ReShade uses (the one in its base path), textures into one
    of ``TextureSearchPaths=``: the first that exists, else the first inside
    the game or base folder (see ``_pick_search_dir``). As in ReShade's
    resolve_path, relative entries are resolved against the base path and
    environment variables are expanded. With no ReShade.ini, or no such
    key, the folders ReShade's installer sets up are used:
    ``reshade-shaders/Shaders`` and ``reshade-shaders/Textures`` in the
    base path.
  - only shader (.fx/.fxh), image and preset files are installed; anything
    else in a pack is skipped and reported.

Every file a pack puts down is recorded in a registry, so removal is exact:

  - a file that was already on disk (ReShade's own shader pack, a file the
    user put there) is never deleted, even when a pack shipped the same bytes;
  - a file two packs share stays until the last of them is removed;
  - a file the user changed after install is kept, and so is one someone
    else rewrote at the same path, even with the same bytes (ReShade's
    installer putting its own ReShade.fxh back): CDUMM deletes only the
    exact file it wrote (same bytes, size, mtime and file id);
  - an existing file with different bytes is never overwritten. A preset
    goes in under a free name next to it (``VR (2).ini``): ReShade saves
    presets the user tunes, and those edits are theirs. For a shader or
    texture the whole install is refused before anything is written,
    unless the caller asks to keep the existing files and install the rest.

Which installed pack a drop updates is decided by its title and Nexus mod
id, not by its preset names alone (many packs ship a ``ReShadePreset.ini``):
see ``choose_pack``.

Pure logic; no Qt. The registry is a JSON-able dict the caller stores
(the GUI keeps it in the Config table, see ``load_registry``).
"""
from __future__ import annotations

import configparser
import contextlib
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from cdumm.engine.nexus_filename import NexusFilename, split_nexus_filename
from cdumm.engine.reshade_detect import _is_preset_file

logger = logging.getLogger(__name__)

CONFIG_KEY = "reshade_preset_packs"

_SHADER_DIR = "shaders"
_TEXTURE_DIR = "textures"
_SHADER_SUFFIXES = (".fx", ".fxh")
# Image formats ReShade loads for texture= annotations (stb_image + DDS).
_TEXTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".tga", ".dds",
                     ".hdr", ".gif", ".psd")
# Folder metadata the OS drops into any folder; never part of a pack.
_OS_JUNK = ("thumbs.db", "ehthumbs.db", "desktop.ini", ".ds_store")
_RESERVED_INI = "reshade.ini"
# A drop holding any of these is a game mod, a loader mod or a DLL mod,
# not a preset pack, and keeps going to the importers that handle those
# (a preset pack never needs a DLL; one would only be skipped here).
_NOT_A_PACK_SUFFIXES = (
    ".asi", ".addon64", ".addon32", ".addon", ".dll", ".paz", ".pamt",
    ".papgt", ".pathc", ".bsdiff", ".xdelta", ".pabgb", ".pabgh", ".cdmod")
_ARCHIVE_SUFFIXES = (".zip", ".7z")
# What a preset pack holds outside Shaders/ and Textures/: presets, loose
# shaders, readmes and screenshots. A drop with anything else there (a mesh,
# an .xml, a .dds, a script, an archive in the archive) may be a game mod
# that comes with an optional preset, and goes to the import worker.
_PACK_SIDE_SUFFIXES = (
    ".ini", ".txt", ".md", ".rtf", ".pdf", ".doc", ".docx", ".url", ".nfo",
    ".log", ".webp", *_SHADER_SUFFIXES,
    *(s for s in _TEXTURE_SUFFIXES if s != ".dds"))
_MOD_MANIFESTS = ("mod.json", "manifest.json", "modinfo.json")
_NESTED_ARCHIVES = (".zip", ".7z", ".rar")
# Preset .ini files read at drop time are small; skip anything bigger.
_INI_PEEK_LIMIT = 4 * 1024 * 1024


# ---- Where ReShade looks ---------------------------------------------------

@dataclass(frozen=True)
class SearchTargets:
    """The three folders a pack installs into."""
    presets_dir: Path
    shaders_dir: Path
    textures_dir: Path
    # (folder, with subfolders) for every entry of EffectSearchPaths= and
    # TextureSearchPaths=, empty when ReShade.ini has no such key.
    effect_paths: tuple[tuple[Path, bool], ...] = ()
    texture_paths: tuple[tuple[Path, bool], ...] = ()


def _split_search_paths(value: str) -> list[str]:
    """Split a ReShade ``*SearchPaths=`` value into its folder entries.

    Entries are comma separated, may be quoted, and may end in ``\\**``
    (search recursively) or ``\\*``. Returns the entries with quotes
    removed, recursive ones first so files in a pack's subfolders are found.
    """
    entries = []
    for raw in value.split(","):
        s = raw.strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
            s = s[1:-1].strip()
        if s:
            entries.append(s)
    recursive = [e for e in entries if e.replace("\\", "/").endswith("/**")]
    return recursive + [e for e in entries if e not in recursive]


def _search_dir(entry: str, base: Path) -> tuple[Path, bool] | None:
    """Turn one search path entry into (folder, recursive), or None if it
    has wildcards anywhere but at its end.

    ReShade's resolve_path expands environment variables and anchors a
    relative entry at its base path (``[INSTALL] BasePath=``, else the
    folder of the game exe), not at the working directory.
    """
    s = entry.replace("\\", "/")
    recursive = s == "**" or s.endswith("/**")
    while s.endswith(("/**", "/*")):
        s = s.rsplit("/", 1)[0]
    if s in ("**", "*"):
        s = "."
    if "*" in s or "?" in s or not s:
        return None
    s = os.path.expandvars(s)
    p = Path(s)
    if not p.is_absolute():
        p = base / p
    return Path(os.path.normpath(str(p))), recursive


def _search_entries(raw: str, base: Path) -> list[tuple[Path, bool]]:
    return [d for d in (_search_dir(e, base)
                        for e in _split_search_paths(raw)) if d]


def _is_searched(folder: Path, paths: tuple[tuple[Path, bool], ...]) -> bool:
    """True when ReShade looks for files in ``folder`` itself."""
    return any(_same_path(folder, p) or (recursive and _inside(folder, p))
               for p, recursive in paths)


def _pick_search_dir(raw: str, base: Path, roots: list[Path],
                     sub: str) -> Path | None:
    """Choose the folder a pack's shaders (or textures) go into.

    Recursive entries come first, so a pack's subfolders are found. The
    first entry that already exists wins; failing that, the first one
    inside the game or base folder (it is created on install). A plain
    ``.\\`` entry (the game exe or base folder itself, without its
    subfolders) is used only when no other entry can be. An entry
    that neither exists nor lies inside those folders is never created,
    so CDUMM does not make folders elsewhere on the disk. A recursive
    entry that is the game exe or base folder itself gets the pack's
    files under ``reshade-shaders/<sub>`` inside it (still searched, and
    shaders don't end up loose next to the game exe).
    """
    entries = _search_entries(raw, base)

    def _is_root(folder: Path) -> bool:
        return any(_same_path(folder, r) for r in roots)

    def _place(folder: Path, recursive: bool) -> Path:
        if recursive and _is_root(folder):
            return folder / "reshade-shaders" / sub
        return folder

    preferred = [e for e in entries if e[1] or not _is_root(e[0])]
    for group in (preferred, entries):
        for folder, recursive in group:
            if folder.is_dir():
                return _place(folder, recursive)
        for folder, recursive in group:
            if any(_inside(folder, r) for r in roots):
                return _place(folder, recursive)
    if entries:
        logger.info("ReShade search paths %r: no listed folder exists or "
                    "lies inside the game folder; using the default", raw)
    return None


def _same_path(a: Path, b: Path) -> bool:
    return (os.path.normcase(os.path.normpath(str(a)))
            == os.path.normcase(os.path.normpath(str(b))))


def read_search_targets(bin64: Path, ini_path: Path | None,
                        presets_dir: Path | None = None) -> SearchTargets:
    """Read where ReShade looks for shaders and textures.

    ``ini_path`` is ReShade.ini next to the game exe (None if there is
    none). ``presets_dir`` is ReShade's base path (``[INSTALL] BasePath=``)
    and defaults to bin64. As in ReShade, the config in use is the
    ReShade.ini in the base path, and relative search paths are resolved
    against the base path.
    """
    bin64 = Path(bin64)
    base = Path(presets_dir) if presets_dir else bin64
    config = base / "ReShade.ini"
    if not config.is_file():
        config = Path(ini_path) if ini_path is not None else None
    shaders = textures = None
    effect_raw = texture_raw = ""
    roots = [bin64, bin64.parent, base]
    if config is not None and config.is_file():
        parser = configparser.RawConfigParser(strict=False, interpolation=None)
        try:
            parser.read_string(config.read_text(
                encoding="utf-8-sig", errors="replace"))
        except (OSError, configparser.Error) as e:
            logger.debug("read_search_targets: %s unreadable: %s", config, e)
        if parser.has_section("GENERAL"):
            effect_raw = parser.get("GENERAL", "EffectSearchPaths",
                                    fallback="")
            texture_raw = parser.get("GENERAL", "TextureSearchPaths",
                                     fallback="")
            shaders = _pick_search_dir(effect_raw, base, roots, "Shaders")
            textures = _pick_search_dir(texture_raw, base, roots, "Textures")
    default_root = base / "reshade-shaders"
    return SearchTargets(
        presets_dir=base,
        shaders_dir=shaders or default_root / "Shaders",
        textures_dir=textures or default_root / "Textures",
        effect_paths=tuple(_search_entries(effect_raw, base)),
        texture_paths=tuple(_search_entries(texture_raw, base)),
    )


def search_targets_for(install) -> SearchTargets:
    """SearchTargets for a :class:`ReshadeInstall` the detector returned."""
    bin64 = install.dll_path.parent if install.dll_path else (
        install.ini_path.parent if install.ini_path else install.base_path)
    return read_search_targets(bin64, install.ini_path,
                               presets_dir=install.base_path or bin64)


# ---- What a pack holds -----------------------------------------------------

@dataclass
class PackContents:
    """A pack's files, keyed by where they go (relative, '/'-separated)."""
    presets: dict[str, Path] = field(default_factory=dict)
    shaders: dict[str, Path] = field(default_factory=dict)
    textures: dict[str, Path] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    clashes: list[str] = field(default_factory=list)


def _add(bucket: dict[str, Path], rel: str, src: Path,
         clashes: list[str]) -> None:
    key = rel.lower()
    for existing_rel, existing in bucket.items():
        if existing_rel.lower() == key:
            if _sha256(existing) != _sha256(src):
                clashes.append(rel)
            return
    bucket[rel] = src


def _name_presets(found: list[tuple[tuple[str, ...], Path]],
                  out: PackContents) -> None:
    """Give each preset its flat file name in the preset folder.

    Presets with one name and the same bytes are one preset. Variants that
    share a name but differ (``Performance/Visual Redux.ini`` and
    ``Quality/Visual Redux.ini``) are each named after the folders they
    came from: ``Visual Redux (Performance).ini``.
    """
    by_name: dict[str, list[tuple[tuple[str, ...], Path]]] = {}
    for parts, f in found:
        by_name.setdefault(parts[-1].lower(), []).append((parts, f))
    for group in by_name.values():
        distinct: dict[str, tuple[tuple[str, ...], Path]] = {}
        for parts, f in group:
            distinct.setdefault(_sha256(f), (parts, f))
        if len(distinct) == 1:
            parts, f = next(iter(distinct.values()))
            out.presets[parts[-1]] = f
            continue
        for parts, f in distinct.values():
            leaf = Path(parts[-1])
            where = " - ".join(parts[:-1]) or "root"
            out.presets[f"{leaf.stem} ({where}){leaf.suffix}"] = f


def scan_pack(root: Path) -> PackContents:
    """Sort a pack's files into presets, shaders and textures.

    ``root`` is a folder or a single preset ``.ini``. Shader files
    (``.fx`` / ``.fxh``) under a folder named ``Shaders`` keep their path
    below it, likewise image files under ``Textures``. A loose ``.fx`` /
    ``.fxh`` outside both counts as a shader. A preset is an ``.ini`` with
    ``Techniques=`` or an ``[*.fx]`` section, anywhere outside those
    folders; presets are installed flat, by file name.

    Only those file types are installed: a DLL, an exe or a script in a
    ``Shaders/`` folder is never copied into ReShade's folders (a search
    path can be the game exe folder, where a DLL would be loaded).
    Everything else (ReShade.ini, readmes, screenshots, loose images,
    Thumbs.db and the like) is listed in ``skipped`` for the user.
    """
    root = Path(root)
    out = PackContents()
    if root.is_file():
        if (root.suffix.lower() == ".ini"
                and root.name.lower() != _RESERVED_INI
                and _is_preset_file(root)):
            out.presets[root.name] = root
        else:
            out.skipped.append(root.name)
        return out
    presets: list[tuple[tuple[str, ...], Path]] = []
    for f in sorted(root.rglob("*")):
        if not f.is_file():
            continue
        rel_parts = f.relative_to(root).parts
        lower = [p.lower() for p in rel_parts]
        if (lower[0] == "__macosx" or lower[-1].startswith("._")
                or lower[-1] in _OS_JUNK):
            continue
        suffix = f.suffix.lower()
        if _SHADER_DIR in lower[:-1] and suffix in _SHADER_SUFFIXES:
            i = len(lower) - 1 - lower[:-1][::-1].index(_SHADER_DIR) - 1
            _add(out.shaders, "/".join(rel_parts[i + 1:]), f, out.clashes)
        elif _TEXTURE_DIR in lower[:-1] and suffix in _TEXTURE_SUFFIXES:
            i = len(lower) - 1 - lower[:-1][::-1].index(_TEXTURE_DIR) - 1
            _add(out.textures, "/".join(rel_parts[i + 1:]), f, out.clashes)
        elif (_SHADER_DIR in lower[:-1] or _TEXTURE_DIR in lower[:-1]):
            out.skipped.append("/".join(rel_parts))
        elif suffix in _SHADER_SUFFIXES:
            _add(out.shaders, f.name, f, out.clashes)
        elif (suffix == ".ini" and f.name.lower() != _RESERVED_INI
              and _is_preset_file(f)):
            presets.append((rel_parts, f))
        else:
            out.skipped.append("/".join(rel_parts))
    _name_presets(presets, out)
    return out


def _ini_bytes_are_preset(data: bytes) -> bool:
    from cdumm.engine.reshade_detect import _FX_SECTION, _TECHNIQUES_KEY
    text = data.decode("utf-8", errors="replace")
    return bool(_FX_SECTION.search(text) or _TECHNIQUES_KEY.search(text))


def _may_be_game_file(parts: list[str]) -> bool:
    """Whether a file of a drop (its path parts, lower case) can belong to a
    game mod rather than to a preset pack."""
    from cdumm.engine.import_handler import _GAME_VFS_ROOT_FOLDERS
    from cdumm.engine.texture_mod_handler import _TEXTURE_MOD_GAME_CONTENT_EXTS
    leaf, dirs = parts[-1], parts[:-1]
    suffix = Path(leaf).suffix
    if leaf in _OS_JUNK or leaf in _MOD_MANIFESTS:
        return False
    if _SHADER_DIR in dirs or _TEXTURE_DIR in dirs:
        # ReShade's own folders hold all sorts of extras; only what a game
        # mod ships counts, as do textures on a game path
        # (character/.../textures/x.dds).
        if suffix == ".dds":
            return any(d in _GAME_VFS_ROOT_FOLDERS for d in dirs)
        return (suffix in _TEXTURE_MOD_GAME_CONTENT_EXTS
                or suffix in _NESTED_ARCHIVES)
    return bool(suffix) and suffix not in _PACK_SIDE_SUFFIXES


def _listing_is_pack(names: list[str], read_ini) -> bool:
    """True when an archive or folder listing is a preset pack: at least one
    preset ``.ini`` (judged by ``read_ini(name) -> bytes``) and nothing a game
    or loader mod may ship (see ``_may_be_game_file``)."""
    candidates = []
    for raw in names:
        name = raw.replace("\\", "/")
        if name.endswith("/"):
            continue
        parts = [p.lower() for p in name.split("/") if p]
        if not parts or parts[0] == "__macosx" or parts[-1].startswith("._"):
            continue
        leaf = parts[-1]
        if leaf.endswith(_NOT_A_PACK_SUFFIXES) or _may_be_game_file(parts):
            return False
        if (leaf.endswith(".ini") and leaf != _RESERVED_INI
                and _SHADER_DIR not in parts[:-1]
                and _TEXTURE_DIR not in parts[:-1]):
            candidates.append(raw)
    for name in candidates:
        try:
            data = read_ini(name)
        except Exception as e:  # noqa: BLE001 -- unreadable member: not a pack
            logger.debug("preset pack peek: %s unreadable: %s", name, e)
            continue
        if data is not None and _ini_bytes_are_preset(data):
            return True
    return False


def looks_like_preset_pack(path: Path) -> bool:
    """True when a drop is a ReShade preset or preset pack.

    A single preset ``.ini``, or a folder / ``.zip`` / ``.7z`` with at least
    one preset ``.ini`` and no ASI plugins, ReShade add-ons or game files.
    The GUI still checks the drop for game content before routing it here.
    """
    path = Path(path)
    try:
        if path.is_dir():
            names = [f.relative_to(path).as_posix()
                     for f in path.rglob("*") if f.is_file()]
            return _listing_is_pack(
                names, lambda n: (path / n).read_bytes()[:_INI_PEEK_LIMIT])
        if not path.is_file():
            return False
        suffix = path.suffix.lower()
        if suffix == ".ini":
            return (path.name.lower() != _RESERVED_INI
                    and _is_preset_file(path))
        if suffix == ".zip":
            with zipfile.ZipFile(path) as zf:
                infos = {i.filename: i for i in zf.infolist()}

                def _read(n):
                    if infos[n].file_size > _INI_PEEK_LIMIT:
                        return None
                    return zf.read(n)
                return _listing_is_pack(list(infos), _read)
        if suffix == ".7z":
            import py7zr
            from py7zr.io import BytesIOFactory
            with py7zr.SevenZipFile(path, "r") as zf:
                infos = {i.filename: i for i in zf.list()
                         if not getattr(i, "is_directory", False)}
            cache: dict[str, bytes] = {}

            def _read7(n):
                if (infos[n].uncompressed or 0) > _INI_PEEK_LIMIT:
                    return None
                if not cache:
                    wanted = [k for k in infos if k.lower().endswith(".ini")
                              and (infos[k].uncompressed or 0)
                              <= _INI_PEEK_LIMIT]
                    factory = BytesIOFactory(_INI_PEEK_LIMIT)
                    with py7zr.SevenZipFile(path, "r") as zf2:
                        zf2.extract(targets=wanted, factory=factory)
                    for k, buf in factory.products.items():
                        buf.seek(0)
                        cache[k] = buf.read()
                return cache.get(n)
            return _listing_is_pack(list(infos), _read7)
    except Exception as e:  # noqa: BLE001 -- a bad archive is not a pack
        logger.debug("looks_like_preset_pack(%s): %s", path, e)
    return False


def _mod_id_is_ambiguous(stem: str, nexus: NexusFilename) -> bool:
    """Whether another number in a dash-separated Nexus name could be its
    mod id: ``Cinematic v1-2-111-1-0-<timestamp>`` is mod 2 in version
    111.1.0, or mod 111 with a title ending in ``-2``.

    A later number counts when a version follows it and it is above the id
    read or has three digits, so ``Preset-111-1-10-2-<timestamp>`` is
    still mod 111. An earlier one is a year the parser skipped.
    """
    if stem[len(nexus.name)] != "-":
        return False  # space-separated: the id's place is certain
    if re.search(r"-\d+$", nexus.name):
        return True
    return any(re.fullmatch(r"[1-9]\d{0,5}", part)
               and (int(part) >= 100 or int(part) > nexus.mod_id)
               for part in nexus.version.split(".")[:-1])


def _pack_identity(path: Path) -> tuple[str, int | None]:
    """A dropped pack's title and Nexus mod id (None when its name is not
    one Nexus gives a download, or doesn't say which number is the id)."""
    path = Path(path)
    name = path.stem if path.is_file() else path.name
    nexus = split_nexus_filename(name)
    if nexus is None:
        return name, None
    mod_id = None if _mod_id_is_ambiguous(name, nexus) else nexus.mod_id
    return nexus.name.strip() or name, mod_id


def pack_name_for(path: Path) -> str:
    """The name a dropped pack is listed under: its file or folder name
    without the extension and without the mod id, version and timestamp
    Nexus adds, which change with every release of the same pack."""
    return _pack_identity(path)[0]


@contextlib.contextmanager
def open_pack(path: Path) -> Iterator[Path]:
    """Yield a folder (or single .ini) holding the pack's files.

    Archives are extracted to a temporary folder with the same safe
    extractors the mod importer uses; it is removed afterwards.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if path.is_dir() or suffix == ".ini":
        yield path
        return
    if suffix not in _ARCHIVE_SUFFIXES:
        raise PresetPackError(
            "not_archive", f"{path.name!r} is not a preset pack archive",
            name=path.name)
    from cdumm.engine.safe_extract import safe_extract_7z, safe_extract_zip
    tmp = Path(tempfile.mkdtemp(prefix="cdumm_reshade_pack_"))
    try:
        if suffix == ".zip":
            with zipfile.ZipFile(path) as zf:
                safe_extract_zip(zf, tmp)
        else:
            import py7zr
            with py7zr.SevenZipFile(path, "r") as zf:
                safe_extract_7z(zf, tmp)
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- Registry --------------------------------------------------------------

def new_registry() -> dict:
    return {"version": 1, "packs": {}, "files": {}, "dirs": {}}


def _normalize_registry(reg: dict | None) -> dict:
    if not isinstance(reg, dict):
        return new_registry()
    out = new_registry()
    for k in ("packs", "files", "dirs"):
        if isinstance(reg.get(k), dict):
            out[k] = reg[k]
    return out


def load_registry(db) -> dict:
    """Read the registry from the Config table (empty when absent)."""
    if db is None:
        return new_registry()
    from cdumm.storage.config import Config
    raw = Config(db).get(CONFIG_KEY)
    if not raw:
        return new_registry()
    try:
        return _normalize_registry(json.loads(raw))
    except (ValueError, TypeError):
        logger.warning("reshade preset pack registry unreadable; starting empty")
        return new_registry()


def save_registry(db, registry: dict) -> None:
    from cdumm.storage.config import Config
    Config(db).set(CONFIG_KEY, json.dumps(registry, sort_keys=True))


def installed_packs(registry: dict) -> dict[str, list[str]]:
    """{pack name: [file path, ...]} for every installed pack."""
    reg = _normalize_registry(registry)
    out = {}
    for name, info in sorted(reg["packs"].items()):
        out[name] = [reg["files"][k]["path"] for k in info.get("files", [])
                     if k in reg["files"]]
    return out


def _key(p: Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(p))))


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- Install / remove ------------------------------------------------------

class ReshadeNotInstalled(RuntimeError):
    """The game has no ReShade, so there is nowhere to put a pack."""


class PresetPackError(ValueError):
    """A pack CDUMM refuses to install. ``code`` names the reason and
    ``params`` the details, so the GUI can show a translated message
    (``reshade.pack_err_<code>``); the exception text is English."""

    def __init__(self, code: str, message: str, **params: str) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


class PresetPackConflict(Exception):
    """The pack would overwrite files that already exist with other bytes.

    ``conflicts`` lists the existing files and ``packs`` the other installed
    packs they came with; nothing was written. ``can_keep`` is True when the
    install works with ``keep_existing=True``.
    """

    def __init__(self, conflicts: list[Path], packs: list[str] | None = None,
                 can_keep: bool = False) -> None:
        self.conflicts = list(conflicts)
        self.packs = list(packs or [])
        self.can_keep = can_keep
        names = ", ".join(str(p) for p in self.conflicts[:5])
        more = (f" (+{len(self.conflicts) - 5} more)"
                if len(self.conflicts) > 5 else "")
        super().__init__(
            "Not installed: these files already exist with different "
            f"contents: {names}{more}. Nothing was changed.")


class PresetPackExists(Exception):
    """An installed pack may be another version of this one, or a different
    pack that shares its name; only the user can tell. Nothing was written.

    ``name`` is the installed pack. Install again with
    ``on_same_name="replace"`` or ``"beside"``.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(
            f"Not installed: a pack listed as {name!r} is already installed "
            "with different contents. Nothing was changed.")


@dataclass
class PackInstallResult:
    name: str
    presets: list[Path] = field(default_factory=list)
    written: list[Path] = field(default_factory=list)
    already_present: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    # Existing shaders/textures of another version that were left alone.
    kept_existing: list[Path] = field(default_factory=list)
    # (existing preset left alone, name the pack's own one got)
    renamed: list[tuple[Path, Path]] = field(default_factory=list)
    # Folders holding pack files that ReShade's search paths don't cover.
    unsearched_dirs: list[Path] = field(default_factory=list)


@dataclass
class PackRemoveResult:
    name: str
    deleted: list[Path] = field(default_factory=list)
    kept_shared: list[Path] = field(default_factory=list)
    kept_not_ours: list[Path] = field(default_factory=list)
    kept_modified: list[Path] = field(default_factory=list)


def _inside(child: Path, parent: Path) -> bool:
    try:
        Path(os.path.normcase(os.path.normpath(str(child)))).relative_to(
            Path(os.path.normcase(os.path.normpath(str(parent)))))
        return True
    except ValueError:
        return False


def _stamp(p: Path) -> dict:
    """What identifies the exact file CDUMM wrote, beyond its bytes: a file
    ReShade's installer (or anyone) later writes at the same path with the
    same bytes is a different file, and is not CDUMM's to delete."""
    st = p.stat()
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "ino": st.st_ino}


def _is_ours_unchanged(entry: dict, p: Path) -> bool:
    """True when ``p`` is still the very file CDUMM wrote: created by CDUMM,
    same bytes, and not rewritten since (same size, mtime and file id).
    An entry without a stamp is never treated as ours."""
    if not entry.get("created") or not isinstance(entry.get("stamp"), dict):
        return False
    try:
        if _stamp(p) != entry["stamp"]:
            return False
        return _sha256(p) == entry.get("sha256")
    except OSError:
        return False


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _choose_action(dest: Path, sha: str, name: str, files: dict) -> str:
    """What installing bytes ``sha`` at ``dest`` for pack ``name`` means:
    "new", "present" (same bytes there), "replace" (this pack's own
    unchanged file) or "conflict"."""
    if not (dest.exists() or dest.is_symlink()):
        return "new"
    if not dest.is_file():
        return "conflict"
    if _sha256(dest) == sha:
        return "present"
    entry = files.get(_key(dest))
    if (entry is not None and entry.get("owners") == [name]
            and _is_ours_unchanged(entry, dest)):
        return "replace"
    return "conflict"


def _free_preset_name(dest: Path, sha: str, name: str, files: dict,
                      taken: set[str]) -> tuple[Path, str]:
    """``VR (2).ini`` and so on: the first name next to ``dest`` that is
    free or already this pack's, and the action for it."""
    i = 2
    while True:
        cand = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if _key(cand) not in taken:
            kind = _choose_action(cand, sha, name, files)
            if kind != "conflict":
                return cand, kind
        i += 1


def _find_unsearched(actions, targets: SearchTargets) -> list[Path]:
    """Folders with pack files that ReShade won't look in: effects are found
    only in a listed folder (or below a ``\\**`` one), textures by their
    path below one."""
    out: list[Path] = []
    for _src, dest, root, _h, _kind, bucket in actions:
        if bucket == "shader" and dest.suffix.lower() == ".fx":
            folder, paths = dest.parent, targets.effect_paths
        elif bucket == "texture":
            folder, paths = root, targets.texture_paths
        else:
            continue
        if folder not in out and not _is_searched(folder, paths):
            out.append(folder)
    return out


def install_preset_pack(source: Path, name: str, targets: SearchTargets,
                        registry: dict, *, keep_existing: bool = False,
                        commit: Callable[[dict], None] | None = None,
                        title: str | None = None,
                        nexus_id: int | None = None,
                        replaces: str | None = None) -> PackInstallResult:
    """Install the pack at ``source`` (folder or single preset .ini).

    ``registry`` is updated in place. Installing a name that is already
    installed replaces that pack: its own unchanged files may be rewritten,
    and files the new version no longer ships are released as on removal.
    A preset whose name is taken by a file with other bytes is installed
    under a free name. With ``keep_existing``, shaders and textures that
    exist in another version stay as they are and the rest is installed.
    ``title`` (default ``name``) and ``nexus_id`` are stored so a later drop
    can be matched to this pack (see ``choose_pack``). ``replaces`` names an
    installed pack this one is a new version of when its name changed.
    ``commit`` is called with the updated registry once the files are in
    place, to store it; if it raises, the files are taken back.

    Raises PresetPackError (a ValueError) when there is no preset in
    ``source``, the pack ships two different files for one destination,
    or the source is already in ReShade's folders, and PresetPackConflict
    when a shader or texture exists with different bytes. Nothing is
    written in those cases. If writing fails part way, every file this call wrote or
    replaced is put back as it was and the registry is left unchanged.
    """
    reg = _normalize_registry(registry)
    registry.clear()
    registry.update(reg)
    contents = scan_pack(Path(source))
    if not contents.presets:
        raise PresetPackError(
            "no_preset",
            f"{Path(source).name!r} holds no ReShade preset (no .ini with "
            "a Techniques= line or an [*.fx] section).",
            name=Path(source).name)
    if contents.clashes:
        files_txt = ", ".join(sorted(contents.clashes))
        raise PresetPackError(
            "clashes",
            "The pack ships two different files for the same place: "
            + files_txt, files=files_txt)

    # (src, dest, target root, bucket)
    plan: list[tuple[Path, Path, Path, str]] = []
    for bucket, found, root in (
            ("preset", contents.presets, targets.presets_dir),
            ("shader", contents.shaders, targets.shaders_dir),
            ("texture", contents.textures, targets.textures_dir)):
        for rel, src in sorted(found.items()):
            dest = Path(os.path.normpath(str(root / rel)))
            if not _inside(dest, root):
                raise PresetPackError(
                    "outside", f"Refusing a path outside {root}: {rel!r}",
                    file=rel)
            if _same_file(src, dest):
                # A preset picked from ReShade's own folder: it is already
                # installed, and listing it as a CDUMM pack would offer a
                # Remove that can't remove it.
                raise PresetPackError(
                    "already_there",
                    f"{dest.name!r} is already in ReShade's folder; there "
                    "is nothing to install.", file=dest.name)
            plan.append((src, dest, root, bucket))

    # Worked on as a copy: the caller's registry changes only on success.
    new_reg = copy.deepcopy(registry)
    if replaces is not None and replaces != name:
        _rename_pack(new_reg, replaces, name)
    files = new_reg["files"]
    old_files = set(new_reg["packs"].get(name, {}).get("files", []))
    result = PackInstallResult(name=name, skipped=list(contents.skipped))
    conflicts: list[Path] = []
    taken = {_key(dest) for _src, dest, _root, _b in plan}
    actions: list[tuple[Path, Path, Path, str, str, str]] = []
    for src, dest, root, bucket in plan:
        h = _sha256(src)
        kind = _choose_action(dest, h, name, files)
        if kind == "conflict" and bucket == "preset":
            existing = dest
            dest, kind = _free_preset_name(dest, h, name, files, taken)
            taken.add(_key(dest))
            result.renamed.append((existing, dest))
        elif kind == "conflict":
            if not (keep_existing and dest.is_file()):
                conflicts.append(dest)
                continue
            kind = "kept"
            result.kept_existing.append(dest)
        actions.append((src, dest, root, h, kind, bucket))
    if conflicts:
        owners = {o for p in conflicts
                  for o in files.get(_key(p), {}).get("owners", [])}
        raise PresetPackConflict(conflicts, sorted(owners - {name}),
                                 can_keep=all(p.is_file() for p in conflicts))
    result.unsearched_dirs = _find_unsearched(actions, targets)

    written: list[Path] = []  # files this call created
    backups: list[tuple[Path, Path]] = []  # (dest, its previous version)
    made_dirs: list[Path] = []
    stamps: dict[str, dict] = {}
    tmp: Path | None = None
    try:
        for src, dest, _root, _h, kind, _bucket in actions:
            if kind == "kept":
                continue
            if kind == "present":
                result.already_present.append(dest)
                continue
            missing = []
            d = dest.parent
            while not d.exists():
                missing.append(d)
                if d.parent == d:
                    break
                d = d.parent
            for d in reversed(missing):
                d.mkdir()
                made_dirs.append(d)
            tmp = dest.with_name(dest.name + ".cdumm-tmp")
            shutil.copyfile(src, tmp)
            if kind == "replace":
                bak = dest.with_name(dest.name + ".cdumm-bak")
                os.replace(dest, bak)
                backups.append((dest, bak))
            os.replace(tmp, dest)
            tmp = None
            if kind == "new":
                written.append(dest)
            stamps[_key(dest)] = _stamp(dest)
            result.written.append(dest)
        stale = _record_install(name, new_reg, actions, stamps, made_dirs,
                                old_files, contents, result)
        info = new_reg["packs"][name]
        info["title"] = title or name
        info["shipped"] = _shipped(contents)
        old = registry["packs"].get(replaces or name, {})
        if nexus_id is None and old.get("shipped") == info["shipped"]:
            # The same pack again from a renamed download: still that mod.
            nexus_id = old.get("nexus_id")
        info["nexus_id"] = nexus_id
        if commit is not None:
            commit(new_reg)
    except BaseException:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
        for p in written:
            with contextlib.suppress(OSError):
                p.unlink()
        for dest, bak in reversed(backups):
            # os.replace keeps the old file's id and mtime, so its stamp
            # in the registry matches again.
            try:
                os.replace(bak, dest)
            except OSError as e:
                logger.error("ReShade pack install: could not restore %s "
                             "from %s: %s", dest, bak, e)
        for d in reversed(made_dirs):
            with contextlib.suppress(OSError):
                d.rmdir()
        raise
    for _dest, bak in backups:
        with contextlib.suppress(OSError):
            bak.unlink()
    # Files the previous version of this pack had and this one doesn't.
    if stale:
        _release(name, sorted(stale), new_reg, PackRemoveResult(name))
        info = new_reg["packs"][name]
        info["files"] = [k for k in info["files"] if k not in stale]
    registry.clear()
    registry.update(new_reg)
    logger.info("ReShade preset pack %r installed: %d written, %d already "
                "present, %d kept in another version, %d skipped", name,
                len(result.written), len(result.already_present),
                len(result.kept_existing), len(result.skipped))
    return result


def _record_install(name: str, registry: dict, actions, stamps: dict,
                    made_dirs: list[Path], old_files: set[str],
                    contents: PackContents,
                    result: PackInstallResult) -> set[str]:
    """Write an install into ``registry``. Returns the keys of files the
    previous version of the pack had and this one doesn't; they stay listed
    until the caller releases them."""
    files = registry["files"]
    new_keys: list[str] = []
    dir_keys: set[str] = set(
        registry["packs"].get(name, {}).get("dirs", []))
    for d in made_dirs:
        dk = _key(d)
        registry["dirs"].setdefault(dk, {"path": str(d), "owners": []})
    for _src, dest, _root, h, kind, bucket in actions:
        k = _key(dest)
        if kind == "kept" and not (
                k in files and _is_ours_unchanged(files[k], dest)):
            continue  # not CDUMM's file; one of another pack is shared
        new_keys.append(k)
        entry = files.get(k)
        if entry is None:
            entry = {"path": str(dest), "sha256": h,
                     "created": kind == "new", "owners": []}
            files[k] = entry
        elif kind == "new":
            # The registry still listed a file that has since gone (the
            # user or "Remove ReShade" deleted it): this pack made it now.
            entry.update(path=str(dest), sha256=h, created=True)
        elif kind == "replace":
            entry["sha256"] = h
        if k in stamps:
            entry["stamp"] = stamps[k]
        if name not in entry["owners"]:
            entry["owners"].append(name)
        if bucket == "preset":
            result.presets.append(dest)
        # Claim every CDUMM-made folder above the file, so a folder another
        # pack made is not removed while this one still uses it.
        d = dest.parent
        while True:
            dk = _key(d)
            if dk in registry["dirs"]:
                owners = registry["dirs"][dk]["owners"]
                if name not in owners:
                    owners.append(name)
                dir_keys.add(dk)
            if d.parent == d:
                break
            d = d.parent

    registry["packs"][name] = {"files": sorted(old_files | set(new_keys)),
                               "dirs": sorted(dir_keys),
                               "presets": sorted(contents.presets)}
    return old_files - set(new_keys)


def _release(name: str, keys: list[str], registry: dict,
             result: PackRemoveResult) -> None:
    files = registry["files"]
    for k in keys:
        entry = files.get(k)
        if entry is None:
            continue
        p = Path(entry["path"])
        if name in entry["owners"]:
            entry["owners"].remove(name)
        if entry["owners"]:
            result.kept_shared.append(p)
            continue
        del files[k]
        if not entry.get("created"):
            result.kept_not_ours.append(p)
            continue
        if not p.is_file():
            continue
        if not _is_ours_unchanged(entry, p):
            # Changed by the user, or rewritten by someone else (ReShade's
            # installer putting its own ReShade.fxh there): not ours now.
            result.kept_modified.append(p)
            continue
        try:
            p.unlink()
            result.deleted.append(p)
        except OSError as e:
            logger.warning("ReShade pack remove: could not delete %s: %s",
                           p, e)
            result.kept_modified.append(p)


def remove_preset_pack(name: str, registry: dict) -> PackRemoveResult:
    """Remove an installed pack: delete the files it put down that no other
    pack still uses, unless they were there before or changed since.

    ``registry`` is updated in place. Raises KeyError for an unknown name.
    """
    reg = _normalize_registry(registry)
    registry.clear()
    registry.update(reg)
    info = registry["packs"].pop(name)
    result = PackRemoveResult(name=name)
    _release(name, list(info.get("files", [])), registry, result)
    dirs = registry["dirs"]
    for dk in sorted(info.get("dirs", []), key=len, reverse=True):
        entry = dirs.get(dk)
        if entry is None:
            continue
        if name in entry["owners"]:
            entry["owners"].remove(name)
        if entry["owners"]:
            continue
        del dirs[dk]
        with contextlib.suppress(OSError):
            Path(entry["path"]).rmdir()  # only succeeds when empty
    logger.info("ReShade preset pack %r removed: %d deleted, %d shared, "
                "%d not installed by CDUMM, %d changed since install",
                name, len(result.deleted), len(result.kept_shared),
                len(result.kept_not_ours), len(result.kept_modified))
    return result


def forget_missing_files(registry: dict) -> int:
    """Drop registry entries for files that are no longer on disk (after
    "Remove ReShade" deleted the shaders folder, say), so nothing is
    later done to a new file at the same path. Returns how many."""
    reg = _normalize_registry(registry)
    registry.clear()
    registry.update(reg)
    gone = [k for k, e in registry["files"].items()
            if not Path(e.get("path", "")).is_file()]
    for k in gone:
        del registry["files"][k]
    for info in registry["packs"].values():
        info["files"] = [k for k in info.get("files", []) if k not in gone]
    gone_dirs = [k for k, e in registry["dirs"].items()
                 if not Path(e.get("path", "")).is_dir()]
    for k in gone_dirs:
        del registry["dirs"][k]
    for info in registry["packs"].values():
        info["dirs"] = [k for k in info.get("dirs", []) if k not in gone_dirs]
    return len(gone)


def _shipped(contents: PackContents) -> dict[str, str]:
    """{"<kind>/<path>": sha256} of what a pack installs, which tells the
    same pack dropped again from one with other contents."""
    return {f"{kind}/{rel.lower()}": _sha256(src)
            for kind, found in (("preset", contents.presets),
                                ("shader", contents.shaders),
                                ("texture", contents.textures))
            for rel, src in found.items()}


def _rename_pack(registry: dict, old: str, new: str) -> None:
    """List the installed pack ``old`` as ``new`` (a name not in use)."""
    registry["packs"][new] = registry["packs"].pop(old)
    for entry in (*registry["files"].values(), *registry["dirs"].values()):
        entry["owners"] = [new if o == old else o for o in entry["owners"]]


def _without_version(title: str) -> str:
    return re.sub(r"[\d.]+", "#", title.casefold())


def choose_pack(registry: dict, title: str, nexus_id: int | None,
                contents: PackContents, on_same_name: str | None = None,
                ) -> tuple[str, str | None]:
    """Which installed pack a drop is a new version of, if any.

    Returns (name to install under, installed pack it replaces or None).

    - Different Nexus mod ids are never the same pack.
    - The same mod id and title is an update, whatever the presets in it
      are called (``VR 1.0.ini``, then ``VR 1.1.ini``).
    - The same title and the same contents is that pack again.
    - Otherwise the drop may or may not be a new version: the title and a
      preset name match but an id is missing (``ReShadePreset.ini`` from
      two authors), or one mod page has it under another title (a version
      in the title, or an optional file next to the main one). That raises
      :class:`PresetPackExists`, unless ``on_same_name`` says "replace" or
      "beside".
    - Anything else is a new pack. If its title is taken it gets
      ``Title (2)``.
    """
    packs = _normalize_registry(registry)["packs"]
    presets = {n.lower() for n in contents.presets}

    def _shares_preset(info: dict) -> bool:
        return bool(presets & {p.lower() for p in info.get("presets", [])})

    def _free_name(skip: str | None = None) -> str:
        name, i = title, 2
        while name in packs and name != skip:
            name, i = f"{title} ({i})", i + 1
        return name

    unsure: list[str] = []
    same_title: list[str] = []
    for name, info in packs.items():
        known = info.get("nexus_id")
        both = nexus_id is not None and known is not None
        if both and known != nexus_id:
            continue
        if info.get("title", name) == title:
            if both:
                return name, name
            same_title.append(name)
            if _shares_preset(info):
                unsure.append(name)
        elif both and (_shares_preset(info) or _without_version(
                info.get("title", name)) == _without_version(title)):
            unsure.append(name)
    if not unsure:
        return _free_name(), None
    shipped = _shipped(contents)
    for name in same_title:
        if packs[name].get("shipped") == shipped:
            return name, name
    if on_same_name == "beside":
        return _free_name(), None
    # The one most alike, by the files it ships.
    best = max(sorted(unsure), key=lambda n: len(
        shipped.keys() & packs[n].get("shipped", {}).keys()))
    if on_same_name != "replace":
        raise PresetPackExists(best)
    if packs[best].get("title", best) == title:
        return best, best
    return _free_name(skip=best), best


def install_pack_from_path(path: Path, game_dir: Path, db, *,
                           keep_existing: bool = False,
                           on_same_name: str | None = None,
                           ) -> PackInstallResult:
    """Install a dropped or picked preset / preset pack into the game's
    ReShade and record it in the db's registry.

    Raises ReshadeNotInstalled when ReShade isn't installed,
    PresetPackExists when the user has to say whether the pack is a new
    version of an installed one (``on_same_name`` is their answer), plus
    whatever :func:`install_preset_pack` raises.
    """
    from cdumm.engine.reshade_detect import detect_reshade_install
    install = detect_reshade_install(Path(game_dir))
    if not install.installed:
        raise ReshadeNotInstalled(
            "ReShade is not installed for this game. Install ReShade "
            "first, then add the preset pack again.")
    targets = search_targets_for(install)
    registry = load_registry(db)
    with open_pack(Path(path)) as root:
        title, nexus_id = _pack_identity(Path(path))
        name, replaces = choose_pack(registry, title, nexus_id,
                                     scan_pack(root), on_same_name)
        try:
            result = install_preset_pack(
                root, name, targets, registry, keep_existing=keep_existing,
                commit=lambda reg: save_registry(db, reg),
                title=title, nexus_id=nexus_id, replaces=replaces)
        except PresetPackError as e:
            if "name" in e.params:
                # Name the file the user dropped, not the temporary
                # folder an archive was unpacked into.
                e.params["name"] = Path(path).name
            raise
    try:
        # Again without the files an update dropped. The pack is recorded
        # already, so a failure here only leaves entries for deleted files.
        save_registry(db, registry)
    except Exception as e:  # noqa: BLE001 -- the install itself is stored
        logger.warning("ReShade pack install: registry cleanup not saved: %s",
                       e)
    return result
