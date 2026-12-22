"""ASI plugin management — scan, install, enable/disable, conflict detection, config open."""
import configparser
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

ASI_SUFFIX = ".asi"
DISABLED_SUFFIX = ".asi.disabled"

# ReShade addons (GitHub #120 OneBluePumpkin). These live in bin64
# alongside ASI plugins but are loaded by ReShade at runtime, not by
# Ultimate ASI Loader. Same install / uninstall plumbing works for
# them since we only need to drop the file in bin64 and track it
# through the same sidecar manifest. Disabling appends ".disabled" to
# the add-on's own name (`Foo.addon64.disabled`) so the kind survives
# a disable / enable round trip (GitHub #481).
ADDON64_SUFFIX = ".addon64"
ADDON64_DISABLED_SUFFIX = ".addon64.disabled"
LOOSE_LOADER_SUFFIXES = (ASI_SUFFIX, ADDON64_SUFFIX)


def _classify_loader_suffix(name: str) -> str | None:
    """Return the suffix that classifies this name as a loose-loader
    file CDUMM should treat as a plugin/addon, or None.
    """
    lo = name.lower()
    if lo.endswith(ADDON64_DISABLED_SUFFIX) or lo.endswith(ADDON64_SUFFIX):
        return ADDON64_SUFFIX
    if lo.endswith(DISABLED_SUFFIX) or lo.endswith(ASI_SUFFIX):
        return ASI_SUFFIX
    return None


def _stem_from_installed(name: str) -> str | None:
    """Return the bare plugin stem from an installed file name, or
    None if the file isn't a plugin .asi or .addon64.

    Handles both enabled (`Foo.asi`, `Foo.addon64`) and disabled
    (`Foo.asi.disabled`, `Foo.addon64.disabled`) forms so callers that
    look up `asi_plugin_state` by name (PRIMARY KEY = stem) work
    regardless of which extension the install landed on.
    """
    lo = name.lower()
    for suffix in (DISABLED_SUFFIX, ASI_SUFFIX,
                   ADDON64_DISABLED_SUFFIX, ADDON64_SUFFIX):
        if lo.endswith(suffix):
            return name[: -len(suffix)]
    return None


def _resolve_version_filename(name: str) -> str | None:
    """Map an installed plugin file name to the matching `.version`
    sidecar filename. Returns None for non-plugin files."""
    stem = _stem_from_installed(name)
    if stem is None:
        return None
    return f"{stem}.version"


ASI_LOADER_NAMES = {"winmm.dll", "version.dll", "dinput8.dll", "dsound.dll"}
SIDECAR_SUFFIX = ".cdumm-files.json"
# OS-generated folder metadata INIs that must never be copied into bin64/.
_IGNORED_INI_NAMES = frozenset({"desktop.ini", "thumbs.ini"})


def _is_matching_ini(ini_path: Path, stem: str) -> bool:
    """Return True when ``ini_path`` is a companion .ini belonging to ``stem``."""
    name_lo = ini_path.name.lower()
    if not name_lo.endswith(".ini") or name_lo in _IGNORED_INI_NAMES:
        return False
    ini_stem = ini_path.stem.lower()
    stem_lo = stem.lower()
    return (ini_stem == stem_lo
            or ini_stem.startswith(stem_lo + "_")
            or ini_stem.startswith(stem_lo + "-"))


def _safe_bin64_target(bin64: Path, rel_name: str) -> Path | None:
    """Resolve ``bin64 / rel_name`` and ensure it stays strictly inside ``bin64``.

    Returns the resolved target path, or None if ``rel_name`` is empty,
    absolute, contains traversal segments, or escapes ``bin64`` (including
    via symlinks).
    """
    if not rel_name or "\x00" in rel_name:
        return None
    p = Path(rel_name)
    if p.is_absolute() or ".." in p.parts:
        return None
    base = bin64.resolve()
    try:
        target = (bin64 / rel_name).resolve()
    except OSError:
        return None
    if target == base or not target.is_relative_to(base):
        return None
    return bin64 / rel_name


# What a plugin folder carries besides its plugin: data folders, .json /
# .toml / .ini configs, DLLs the plugin loads. A folder install copies all
# of it into bin64/ (keeping sub-folders), except the files below.
#
# Archive and OS clutter, dropped without a word.
_JUNK_NAMES = frozenset({"desktop.ini", "thumbs.ini", "thumbs.db",
                         ".ds_store"})
_JUNK_DIRS = frozenset({"__macosx"})
# Files for people, not for the game, and only next to the plugin: a
# readme / licence / changelog text, a page, link or picture, and a
# screenshots / docs folder. The same names deeper down (a data folder's
# images/, a credits_roll.json) are the plugin's data and are copied.
_DOC_STEM_PREFIXES = ("readme", "read_me", "read me", "read-me", "license",
                      "licence", "changelog", "credits",
                      "copying")
_DOC_TEXT_EXTS = frozenset({"", ".txt", ".md", ".html", ".htm", ".pdf",
                            ".rtf", ".doc", ".docx", ".nfo"})
_DOC_TOP_EXTS = frozenset({".html", ".htm", ".pdf", ".url", ".md", ".rtf",
                           ".doc", ".docx", ".png", ".jpg", ".jpeg", ".gif",
                           ".webp", ".bmp"})
_DOC_DIRS = frozenset({"screenshots", "screenshot", "images", "docs",
                       "documentation", "preview", "previews"})
# DLLs the game (or the ASI loader) loads from bin64 by name alone. One
# shipped next to a plugin would stay active when the plugin is disabled
# and isn't the plugin's to manage (ReShade's dxgi.dll is its own install),
# so CDUMM leaves them out and says so. The ASI loader's own names are in
# ASI_LOADER_NAMES and handled apart.
_PROXY_DLL_NAMES = frozenset({
    "dxgi.dll", "d3d8.dll", "d3d9.dll", "d3d10.dll", "d3d11.dll",
    "d3d12.dll", "dinput.dll", "opengl32.dll", "wininet.dll",
    "winhttp.dll", "xinput1_1.dll", "xinput1_2.dll", "xinput1_3.dll",
    "xinput1_4.dll", "xinput9_1_0.dll", "xinputuap.dll", "msacm32.dll",
    "msvfw32.dll", "dbghelp.dll", "binkw64.dll", "vorbisfile.dll"})
# CDUMM's own runtime plugin (engine.runtime_apply.PLUGIN_FILENAME). An
# ASI mod never replaces it, and it never names a mod's install record.
_RESERVED_PLUGIN_NAMES = frozenset({"cdummruntime.asi"})
# Programs and scripts (installers mostly) are never copied into the
# game folder, nor are archives inside the archive.
_PROGRAM_EXTS = frozenset({".exe", ".bat", ".cmd", ".ps1", ".vbs", ".sh",
                           ".lnk", ".msi", ".reg", ".com", ".scr"})
_ARCHIVE_EXTS = frozenset({".zip", ".7z", ".rar"})

# Why a file in an ASI mod was not copied. Each code has an
# ``asi.skip_reason_<code>`` string in the translations.
SKIP_DOCUMENTATION = "documentation"
SKIP_PROGRAM = "program"
SKIP_ARCHIVE = "archive"
SKIP_OUTSIDE = "outside"
SKIP_GAME_FILE = "game_file"
SKIP_OTHER_MOD = "other_mod"
SKIP_LOADER_PRESENT = "loader_present"
SKIP_DUPLICATE = "duplicate"
SKIP_UNSAFE = "unsafe"
SKIP_PROXY_DLL = "proxy_dll"
SKIP_CDUMM_FILE = "cdumm_file"
SKIP_SINGLE_FILE = "single_file"
SKIP_NOTHING_INSTALLED = "nothing_installed"


def _is_loose_loader_file(name: str) -> bool:
    """A .asi plugin or .addon64 ReShade add-on (enabled form only)."""
    return name.lower().endswith(LOOSE_LOADER_SUFFIXES)


def _is_junk(rel_parts: tuple[str, ...]) -> bool:
    if any(p.lower() in _JUNK_DIRS for p in rel_parts[:-1]):
        return True
    name = rel_parts[-1]
    return name.lower() in _JUNK_NAMES or name.startswith("._")


def _skip_reason_for(rel_parts: tuple[str, ...]) -> str | None:
    """Why a companion file at ``rel_parts`` (relative to where it would
    land in bin64) is not copied, or None to copy it."""
    name = rel_parts[-1].lower()
    ext = os.path.splitext(name)[1]
    top = len(rel_parts) == 1
    if not top and rel_parts[0].lower() in _DOC_DIRS:
        return SKIP_DOCUMENTATION
    if top and name.startswith(_DOC_STEM_PREFIXES) and ext in _DOC_TEXT_EXTS:
        return SKIP_DOCUMENTATION
    if top and ext in _DOC_TOP_EXTS:
        return SKIP_DOCUMENTATION
    if top and name in _PROXY_DLL_NAMES:
        return SKIP_PROXY_DLL
    if ext in _PROGRAM_EXTS:
        return SKIP_PROGRAM
    if ext in _ARCHIVE_EXTS:
        return SKIP_ARCHIVE
    if name.endswith((SIDECAR_SUFFIX, ".version")):
        # CDUMM's own bookkeeping names: a mod must not plant them.
        return SKIP_UNSAFE
    return None


def _same_bytes(a: Path, b: Path) -> bool:
    import filecmp
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _loader_key(name: str) -> str:
    """Case-folded name with a loader's ``.disabled`` dropped, so the
    enabled and disabled forms of one plugin compare equal."""
    lo = name.replace("\\", "/").lower()
    if lo.endswith((DISABLED_SUFFIX, ADDON64_DISABLED_SUFFIX)):
        lo = lo[: -len(".disabled")]
    return lo


# A version at the end of a plugin's name: EnhancedFlightv31, Foo_v2,
# Foo-1.2.0. A bare number (Part2) isn't taken as one.
_VERSION_TAIL = re.compile(r"[ ._-]*(?:v\d+(?:[._]\d+)*|\d+(?:\.\d+)+)$")


def _unversioned(stem: str) -> str:
    """``stem`` in lower case without a version at its end."""
    lo = stem.lower()
    return _VERSION_TAIL.sub("", lo) or lo


def _unversioned_key(key: str) -> str:
    """A plugin's :func:`_loader_key` without a version in its name."""
    stem, ext = os.path.splitext(key)
    return _unversioned(stem) + ext


def summarize_installed(installed: list[str], limit: int = 8) -> str:
    """Short list of what an install put in bin64: each top-level file,
    and each folder once with its file count (``Seasons/ (120 files)``),
    so a plugin with a data folder doesn't print every file."""
    tops: list[str] = []
    folders: dict[str, int] = {}
    for name in installed:
        parts = name.replace("\\", "/").split("/")
        if len(parts) == 1:
            tops.append(name)
        else:
            folders[parts[0]] = folders.get(parts[0], 0) + 1
    shown = tops + [f"{d}/ ({n} file{'s' if n != 1 else ''})"
                    for d, n in folders.items()]
    if len(shown) > limit:
        shown = shown[:limit] + [f"+{len(shown) - limit} more"]
    return ", ".join(shown)


class AsiUnsupportedError(RuntimeError):
    """The game can't load ASI plugins or ReShade addons.

    Raised by :meth:`AsiManager.install` on the native macOS game, before
    anything is created or copied.
    """


def asi_supported(game_dir: Path) -> bool:
    """True when the game in ``game_dir`` can load ASI plugins.

    The native macOS game can't: .asi and .addon64 files are Windows DLLs,
    there is no CrimsonDesert.exe to load them into, and CDUMM's macOS
    runtime plugin (libCdummRuntime.dylib) doesn't load them either. A
    Windows game run under Wine, CrossOver or Proton keeps its
    bin64/CrimsonDesert.exe, so this is about the game, not the OS CDUMM
    runs on.
    """
    from cdumm.engine.runtime_apply import is_macos_game_dir
    return not is_macos_game_dir(game_dir)


@dataclass
class AsiPlugin:
    name: str
    path: Path
    enabled: bool
    ini_path: Path | None
    hook_targets: list[str] = field(default_factory=list)
    # "asi" (Ultimate ASI Loader plugin) or "addon64" (ReShade addon).
    # GitHub #120 OneBluePumpkin: ReShade addons live next to ASI
    # plugins in bin64 but are loaded by ReShade at runtime, not by
    # the ASI loader. The kind flag lets UI distinguish the two and
    # skip operations that do not apply (ini lookup, hook parsing).
    kind: str = "asi"


@dataclass
class AsiConflict:
    plugin_a: str
    plugin_b: str
    reason: str


class AsiManager:
    """Manages ASI plugins in the game's bin64 directory."""

    def __init__(self, bin64_dir: Path) -> None:
        self._bin64 = bin64_dir
        # (path in the mod, reason code) for each file the last
        # install() didn't copy. See SKIP_*.
        self.last_skipped: list[tuple[str, str]] = []
        # Files the last uninstall() left because another mod's install
        # record lists them too, and the plugins those records are named
        # after.
        self.last_kept: list[str] = []
        self.last_kept_by: list[str] = []

    def scan(self) -> list[AsiPlugin]:
        """Scan bin64/ for ASI plugins."""
        plugins: list[AsiPlugin] = []

        if not self._bin64.exists():
            return plugins

        for f in sorted(self._bin64.iterdir()):
            if f.suffix.lower() == ASI_SUFFIX:
                ini = self._find_ini(f)
                hooks = self._parse_hook_targets(ini) if ini else []
                plugins.append(AsiPlugin(
                    name=f.stem, path=f, enabled=True,
                    ini_path=ini, hook_targets=hooks, kind="asi",
                ))
            elif f.name.lower().endswith(DISABLED_SUFFIX):
                base_name = f.name[: -len(DISABLED_SUFFIX)]
                ini = self._find_ini(f.with_name(base_name + ".ini"))
                hooks = self._parse_hook_targets(ini) if ini else []
                plugins.append(AsiPlugin(
                    name=base_name, path=f, enabled=False,
                    ini_path=ini, hook_targets=hooks, kind="asi",
                ))
            elif f.suffix.lower() == ADDON64_SUFFIX:
                # ReShade addons. No ini lookup, no hook targets.
                # GitHub #120.
                plugins.append(AsiPlugin(
                    name=f.stem, path=f, enabled=True,
                    ini_path=None, hook_targets=[], kind="addon64",
                ))
            elif f.name.lower().endswith(ADDON64_DISABLED_SUFFIX):
                plugins.append(AsiPlugin(
                    name=f.name[: -len(ADDON64_DISABLED_SUFFIX)], path=f,
                    enabled=False, ini_path=None, hook_targets=[],
                    kind="addon64",
                ))

        return plugins

    def has_loader(self) -> bool:
        """Check if Ultimate ASI Loader is present (any known proxy DLL name)."""
        return any((self._bin64 / name).exists() for name in ASI_LOADER_NAMES)

    @staticmethod
    def _suffixes(plugin: AsiPlugin) -> tuple[str, str]:
        """(enabled, disabled) file suffix for this plugin's kind."""
        if plugin.kind == "addon64":
            return ADDON64_SUFFIX, ADDON64_DISABLED_SUFFIX
        return ASI_SUFFIX, DISABLED_SUFFIX

    def enable(self, plugin: AsiPlugin) -> None:
        """Enable a disabled ASI plugin."""
        if plugin.enabled:
            return
        new_path = plugin.path.with_name(
            plugin.name + self._suffixes(plugin)[0])
        # os.replace is atomic on Windows even when the destination
        # already exists (e.g., a stale .asi sibling left after a
        # crash). Path.rename() raises FileExistsError on Windows in
        # that case and leaves the plugin in an indeterminate state.
        # Round 8 audit catch.
        import os as _os
        _os.replace(str(plugin.path), str(new_path))
        plugin.path = new_path
        plugin.enabled = True
        logger.info("Enabled ASI: %s", plugin.name)

    def disable(self, plugin: AsiPlugin) -> None:
        """Disable an enabled ASI plugin."""
        if not plugin.enabled:
            return
        new_path = plugin.path.with_name(
            plugin.name + self._suffixes(plugin)[1])
        import os as _os
        _os.replace(str(plugin.path), str(new_path))
        plugin.path = new_path
        plugin.enabled = False
        logger.info("Disabled ASI: %s", plugin.name)

    def _sidecar_records(self) -> dict[str, dict]:
        """Every install record in bin64: plugin name -> parsed sidecar
        (``files`` and ``dirs`` lists, ``keys`` = case-folded files,
        ``folder`` = written by a folder install, ``refused`` = plugins
        the mod ships that another mod's kept out).

        A sidecar that can't be parsed keeps its text as ``raw`` (lower
        case) and still counts as listing a file it may name (see
        :meth:`_lists`), so uninstalling another mod never deletes a file
        a damaged record may name."""
        records: dict[str, dict] = {}
        if not self._bin64.is_dir():
            return records
        for sc in self._bin64.glob(f"*{SIDECAR_SUFFIX}"):
            name = sc.name[: -len(SIDECAR_SUFFIX)]
            try:
                text = sc.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                text = ""
            files = dirs = None
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                files = data.get("files")
                dirs = data.get("dirs", [])
            if not (isinstance(files, list)
                    and all(isinstance(f, str) for f in files)):
                records[name] = {"files": [], "dirs": [], "keys": set(),
                                 "folder": False, "refused": [],
                                 "raw": text.lower()}
                continue
            if not (isinstance(dirs, list)
                    and all(isinstance(d, str) for d in dirs)):
                dirs = []
            refused = data.get("refused")
            if not (isinstance(refused, list)
                    and all(isinstance(f, str) for f in refused)):
                refused = []
            records[name] = {"files": files, "dirs": dirs,
                             "keys": {_loader_key(f) for f in files},
                             "folder": data.get("folder") is True,
                             "refused": refused,
                             "raw": None}
        return records

    @staticmethod
    def _lists(rec: dict, key: str) -> bool:
        """True when the record ``rec`` lists the bin64-relative ``key``."""
        if key in rec["keys"]:
            return True
        raw = rec.get("raw")
        if raw is None:
            return False
        if '"files"' not in raw:
            # Nothing of its file list is left to read: assume it may
            # list any data or config file. (Plugin files are still
            # removed, so the plugin itself can be uninstalled.)
            return not _is_loose_loader_file(key)
        return json.dumps(key)[1:-1] in raw or key in raw

    @classmethod
    def _owners(cls, records: dict[str, dict], key: str,
                exclude: str | None = None) -> set[str]:
        """Plugins (other than ``exclude``) whose record lists ``key``."""
        ex = exclude.lower() if exclude else None
        return {name for name, rec in records.items()
                if name.lower() != ex and cls._lists(rec, key)}

    @staticmethod
    def _plugin_only(name: str, rec: dict) -> bool:
        """True for the record of a plugin installed on its own: it lists
        only that plugin and its .ini, and no folder install wrote it."""
        plugins = {name.lower() + s for s in LOOSE_LOADER_SUFFIXES}
        return (rec.get("raw") is None and not rec["folder"]
                and bool(rec["keys"] & plugins)
                and all("/" not in k and _is_matching_ini(Path(k), name)
                        for k in rec["keys"] - plugins))

    def _would_change(self, files: list[Path], rec: dict) -> bool:
        """True when a plugin or config in ``files`` is on the record
        ``rec`` and differs from the copy in bin64."""
        for f in files:
            key = _loader_key(f.name)
            if key in rec["keys"] and any(
                    p.is_file() and not _same_bytes(f, p)
                    for p in (self._bin64 / key,
                              self._bin64 / f"{key}.disabled")):
                return True
        return False

    def _split_records(self, files: list[Path], records: dict[str, dict],
                       mine: set[str]) -> list[str]:
        """Records of this mod's own plugins that were installed one by
        one, for a folder install of ``files`` that changes them.

        Dropping Foo.asi and Bar.asi separately gives each its own record,
        listing only the plugin and its .ini. The next version installed
        as a folder is the same mod, so those records become part of its
        own. A record a folder install wrote is a whole mod's and never
        counts, nor does one whose plugin another mod lists too, nor one
        whose files all match (sharing them is enough), unless the folder
        brings the plugin's data, which a loose drop left behind.
        ``mine``: records (lower-case names) already known to be this
        mod's."""
        ships = {_loader_key(f.name) for f in files}
        split = {n: rec for n, rec in records.items()
                 if n.lower() not in mine and self._plugin_only(n, rec)
                 and all(k in ships for k in rec["keys"]
                         if _is_loose_loader_file(k))}
        others = {n: rec for n, rec in records.items()
                  if n not in split and n.lower() not in mine}
        return sorted(
            (n for n, rec in split.items()
             if (self._would_change(files, rec)
                 or any(self._own_files(f, files) - rec["keys"]
                        for f in files if _is_loose_loader_file(f.name)
                        and f.stem.lower() == n.lower()))
             and not any(self._owners(others, k) for k in rec["keys"]
                         if _is_loose_loader_file(k))), key=str.lower)

    @staticmethod
    def _own_record(loaders: list[Path], records: dict[str, dict]) -> str:
        """The record an earlier install of the mod whose plugin files are
        ``loaders`` wrote, or ``""``.

        An existing record is this mod's own when it is named after one
        of the mod's plugins and it lists every plugin the mod ships (the
        same ones, or the mod dropped one), or the mod ships every plugin
        it lists and the added ones carry its name (Foo, then Foo +
        FooHelper). A version in a plugin's name doesn't count (Camera +
        Foo_v1, then Camera + Foo_v2), and a plugin that was refused last
        time isn't an added one. For any other record named after one of
        the mod's plugins see :meth:`_named_records`."""
        stems = [f.stem for f in loaders
                 if f.name.lower() not in _RESERVED_PLUGIN_NAMES]
        new = {_unversioned_key(f.name.lower()) for f in loaders
               if f.name.lower() not in _RESERVED_PLUGIN_NAMES}
        by_lower = {n.lower(): n for n in records}
        for stem in stems:
            name = by_lower.get(stem.lower())
            if name is None or records[name].get("raw") is not None:
                continue
            old = {_unversioned_key(k)
                   for k in (*records[name]["keys"], *records[name]["refused"])
                   if _is_loose_loader_file(k)}
            if old and (new <= old or (
                    old <= new
                    and all(k.startswith(name.lower()) for k in new - old))):
                return name
        return ""

    def _named_records(self, files: list[Path], records: dict[str, dict],
                       mine: set[str]) -> set[str]:
        """Records (lower-case names) named after a plugin that is among
        the mod's ``files``, besides ``mine``.

        They count as this mod's: a new version may add a plugin of any
        name or swap one ({Foo}, then {Foo, Bar}), and its Foo must not
        stay behind. The record could also be of another mod whose plugin
        this one bundles, so the files on it that this mod doesn't ship
        stay. Not among them is a record whose plugin a record of yet
        another mod lists too: that plugin can't change."""
        ships = {_loader_key(f.name) for f in files}
        named = {n.lower(): {n.lower() + s for s in LOOSE_LOADER_SUFFIXES}
                 & ships & rec["keys"]
                 for n, rec in records.items()
                 if n.lower() not in mine and rec.get("raw") is None}
        named = {n: keys for n, keys in named.items() if keys}
        while True:
            others = {n: rec for n, rec in records.items()
                      if n.lower() not in named and n.lower() not in mine}
            held = [n for n, keys in named.items()
                    if any(self._owners(others, k) for k in keys)]
            if not held:
                return set(named)
            for n in held:
                del named[n]

    @staticmethod
    def _own_files(plugin: Path, files: list[Path]) -> set[str]:
        """Configs and data folders next to ``plugin`` that carry its name:
        the bin64 keys of the ``files`` in them."""
        base = _unversioned(plugin.stem)
        keys: set[str] = set()
        for f in files:
            if plugin.parent not in f.parents or _is_loose_loader_file(
                    _loader_key(f.name)):
                continue
            parts = f.relative_to(plugin.parent).parts
            top = parts[0] if len(parts) > 1 else f.stem
            if _unversioned(top) == base and _skip_reason_for(parts) is None:
                keys.add("/".join(parts).lower())
        return keys

    @classmethod
    def _main_first(cls, loaders: list[Path], files: list[Path]) -> list[Path]:
        """``loaders`` with the plugins first that have a config or data
        folder of their name next to them. The install record is best
        named after one of those: a helper plugin without one is what the
        next version may drop or swap, or another mod may bundle too."""
        return sorted(loaders, key=lambda f: not cls._own_files(f, files))

    @classmethod
    def _pick_record_name(cls, loaders: list[Path], records: dict[str, dict],
                          own: str, split: list[str]) -> str:
        """Name of the install record for a mod whose plugin files are
        ``loaders``: its earlier one (``own``), else one of
        its ``split`` records (:meth:`_split_records`), else the first of
        its plugins no record is named after. One that another record lists
        comes last there, after a record of one of the mod's plugins alone:
        it may be refused, and a record needs its plugin in bin64 to be
        uninstalled by. When every name is taken the first one is used and
        added to. Returns ``""`` when the mod has no
        plugin a record can be named after."""
        if own:
            return own
        stems = [f.stem for f in loaders
                 if f.name.lower() not in _RESERVED_PLUGIN_NAMES]
        by_lower = {n.lower(): n for n in records}
        for stem in stems:
            if by_lower.get(stem.lower()) in split:
                return by_lower[stem.lower()]
        for f in loaders:
            if (f.stem in stems and f.stem.lower() not in by_lower
                    and not cls._owners(records, f.name.lower())):
                return f.stem
        for stem in stems:
            name = by_lower.get(stem.lower())
            if name is not None and cls._plugin_only(name, records[name]):
                return name
        for stem in stems:
            if stem.lower() not in by_lower:
                return stem
        return stems[0] if stems else ""

    @staticmethod
    def _earlier_versions(loaders: list[Path],
                          records: dict[str, dict]) -> set[str]:
        """Records (lower-case names) of the same plugin under another
        version's file name (Foo.asi or Foo_v1.asi when the mod ships
        Foo_v2.asi)."""
        stems = {f.stem.lower() for f in loaders}
        bases = {_unversioned(s) for s in stems}
        return {n.lower() for n, rec in records.items()
                if rec.get("raw") is None and n.lower() not in stems
                and _unversioned(n) in bases}

    def _still_there(self, name: str) -> bool:
        """True when the recorded file is in bin64. (A plugin may have
        been turned on or off since.)"""
        return any((self._bin64 / form).is_file() for form in (
            name, name + ".disabled", name.removesuffix(".disabled")))

    def _inherited(self, owned: list[str],
                   records: dict[str, dict]) -> tuple[list[str], list[str]]:
        """(files, dirs) of an earlier version with another file name that
        a plugin just installed goes on using: Foo_v2.asi dropped over
        Foo_v1.asi and its data. On both records, they stay until both are
        uninstalled. The old plugin itself, and an .ini that carries its
        version, are not among them."""
        loaders = [Path(k) for k in map(_loader_key, owned)
                   if _is_loose_loader_file(k)]
        bases = {_unversioned(f.stem) for f in loaders}
        earlier = self._earlier_versions(loaders, records)
        files: list[str] = []
        dirs: list[str] = []
        for name, rec in records.items():
            if name.lower() not in earlier:
                continue
            for n in rec["files"]:
                key = Path(_loader_key(n))
                old_plugin = (_is_loose_loader_file(key.name)
                              and _unversioned(key.stem) in bases)
                old_ini = (key.suffix == ".ini" and key.stem == name.lower()
                           and _unversioned(key.stem) != key.stem)
                if not old_plugin and not old_ini and self._still_there(n):
                    files.append(n)
            dirs += rec["dirs"]
        return files, dirs

    @staticmethod
    def left_by_single_file(source: Path) -> list[tuple[str, str]]:
        """What installing the single plugin file ``source`` can't bring
        from the folder it is in: a data folder, or a config other than
        its .ini, with the plugin's name. As ``(name, reason code)``."""
        stem_lo = source.stem.lower()
        left: list[tuple[str, str]] = []
        for f in source.parent.iterdir():
            if f.is_dir():
                if f.name.lower() == stem_lo:
                    left.append((f.name + "/", SKIP_SINGLE_FILE))
            elif (f != source and f.stem.lower() == stem_lo
                    and not _is_matching_ini(f, source.stem)
                    and f.name.lower() not in ASI_LOADER_NAMES
                    and not _is_loose_loader_file(f.name)
                    and not f.name.lower().endswith(".disabled")
                    and _skip_reason_for((f.name,)) is None):
                # Seasons.toml next to a dropped Seasons.asi.
                left.append((f.name, SKIP_SINGLE_FILE))
        return left

    @staticmethod
    def _write_sidecar(sidecar: Path, payload: dict) -> bool:
        """Write an install record in one step, so an interrupted write
        never leaves half of one. False when it couldn't be written."""
        tmp = sidecar.with_name(sidecar.name + ".tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, sidecar)
        except OSError as e:
            logger.warning("Could not write ASI sidecar %s: %s", sidecar, e)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        return True

    def install(self, source: Path) -> list[str]:
        """Install ASI mod from a file or folder into bin64/.

        A single .asi brings its matching .ini and any absent loader DLL
        from the same folder, and names (in :attr:`last_skipped`) a data
        folder or file of its name it can't bring. A folder brings the
        plugin's whole tree: the .asi / .addon64 files land in bin64/
        itself, and everything next to them or below them (data folders,
        .json / .toml / .ini configs, companion DLLs) keeps its place
        relative to the plugin. A ``bin64`` folder inside the mod is
        mapped onto the game's bin64/. Documentation next to the plugin,
        programs, archives and proxy DLLs the game loads by name
        (dxgi.dll, ...) are not copied.

        A file already in bin64/ is never overwritten unless this mod
        installed it before (an update), it is the plugin's own .ini (as
        before), or it is a loader DLL (kept, never replaced). A file or
        plugin another mod installed is shared when the bytes match,
        refused when they don't. A record named after one of the plugins
        this mod ships counts as its own there, so the plugins of a new
        version update together (:meth:`_named_records`). When every plugin
        the mod has is refused, nothing of it is installed. CDUMM's own CdummRuntime.asi is
        never replaced. Everything not copied is listed in :attr:`last_skipped`
        as ``(path in the mod, reason code)``. If a copy fails, the files
        made are removed and the files replaced are put back.

        An update never deletes what an earlier version installed and
        this one doesn't ship: an archive with only the new .asi is a
        normal update, and the files may be the user's settings. They stay
        on the install record, so uninstall still removes them.

        Writes a sidecar manifest `<plugin>.cdumm-files.json` listing
        every file this mod owns (``files``, bin64-relative, shared loader
        DLLs excluded) and the folders it made (``dirs``), named after one
        of its plugins (:meth:`_pick_record_name`). A folder install says
        so in it (``folder``), and takes over the records of its plugins
        that were installed one by one before. Uninstall reads the
        sidecar to remove exactly those files, sparing any another mod's
        sidecar also lists.

        Returns list of installed file names (bin64-relative, ``/``).

        Raises :class:`AsiUnsupportedError` on the native macOS game
        (:func:`asi_supported`), before creating bin64/ or copying
        anything: the plugin could never load there.
        """
        self.last_skipped = []
        if not asi_supported(self._bin64.parent):
            raise AsiUnsupportedError(
                "ASI plugins and ReShade addons are Windows DLLs and can't "
                "run on the native macOS game; nothing was installed.")
        installed: list[str] = []
        # Files this specific mod owns (excludes shared loader DLLs).
        owned: list[str] = []
        # Folders this mod uses that weren't in vanilla bin64.
        owned_dirs: list[str] = []
        # Name of the install record (sidecar): one of the mod's plugins.
        plugin_name: str | None = None
        # Other records of this same mod, merged into that one.
        split: list[str] = []
        self._bin64.mkdir(parents=True, exist_ok=True)
        records = self._sidecar_records()

        # Rollback state. Track files we created (not pre-existing loader
        # DLLs) so a mid-install failure can roll them back; without this
        # a partially-installed mod leaves loose .ini / .dll files in bin64/
        # that the legacy uninstall heuristic can't clean up (Round 8 audit
        # catch). Files an update replaces are copied aside first and put
        # back too, so a failed update doesn't leave half the mod new.
        created_paths: list[Path] = []
        created_dirs: list[Path] = []
        backups: list[tuple[Path, Path]] = []
        backup_dir: list[Path] = []

        def _backup(target: Path) -> None:
            if not target.is_file():
                return
            if not backup_dir:
                backup_dir.append(Path(tempfile.mkdtemp(prefix="cdumm-asi-")))
            copy = backup_dir[0] / str(len(backups))
            shutil.copy2(target, copy)
            backups.append((target, copy))

        # Update-over-disabled handling: when an existing plugin with
        # the same stem is currently disabled, the on-disk file is
        # `<stem>.asi.disabled`. Without intervention, a fresh install
        # writes `<stem>.asi` next to the disabled one, so `scan()`
        # reports two plugins with the same name (one enabled, one
        # disabled). Two fixes happen here:
        #   1. Remove the stale `.asi.disabled` sibling.
        #   2. Land the new payload AS DISABLED so the user's
        #      explicit "I turned this off" choice survives the
        #      update. Returns the actual destination path.
        # Bug from Faisal 2026-04-30.
        def _resolve_dest(stem: str, default_name: str,
                          disabled_suffix: str) -> Path:
            stale = self._bin64 / f"{stem}{disabled_suffix}"
            if stale.exists():
                _backup(stale)
                try:
                    stale.unlink()
                    logger.info(
                        "Removed stale disabled sibling on update: %s",
                        stale.name)
                except OSError as e:
                    logger.warning(
                        "Could not remove stale disabled sibling %s: %s",
                        stale.name, e)
                # Land new payload as disabled to preserve user state.
                return stale
            dest = self._bin64 / default_name
            _backup(dest)
            return dest

        def _resolve_dest_for_asi(stem: str, default_name: str) -> Path:
            return _resolve_dest(stem, default_name, DISABLED_SUFFIX)

        # Same for a ReShade add-on that is currently disabled
        # (`<stem>.addon64.disabled`).
        def _resolve_dest_for_addon64(stem: str, default_name: str) -> Path:
            return _resolve_dest(stem, default_name, ADDON64_DISABLED_SUFFIX)

        def _copy_loader_dll(f: Path, shown: str) -> None:
            # Shared between mods, never owned, never replaced.
            target = self._bin64 / f.name
            if target.exists():
                if not _same_bytes(f, target):
                    self.last_skipped.append((shown, SKIP_LOADER_PRESENT))
                return
            created_paths.append(target)
            shutil.copy2(f, target)
            installed.append(f.name)

        def _copy_single_ini(f: Path) -> None:
            target = self._bin64 / f.name
            if target.exists():
                _backup(target)
            else:
                created_paths.append(target)
            shutil.copy2(f, target)
            installed.append(f.name)
            owned.append(f.name)

        try:
            if (source.is_file()
                    and source.name.lower() in _RESERVED_PLUGIN_NAMES):
                self.last_skipped.append((source.name, SKIP_CDUMM_FILE))
            elif source.is_file() and source.suffix.lower() == ASI_SUFFIX:
                dest = _resolve_dest_for_asi(source.stem, source.name)
                created_paths.append(dest)
                shutil.copy2(source, dest)
                installed.append(dest.name)
                owned.append(dest.name)
                plugin_name = source.stem
                self.last_skipped += self.left_by_single_file(source)
                for f in source.parent.iterdir():
                    if f == source or not f.is_file():
                        continue
                    if _is_matching_ini(f, source.stem):
                        _copy_single_ini(f)
                    elif f.name.lower() in ASI_LOADER_NAMES:
                        _copy_loader_dll(f, f.name)
            elif source.is_file() and source.suffix.lower() == ADDON64_SUFFIX:
                # ReShade addon (GitHub #120). Plain copy into bin64 with
                # sidecar tracking so uninstall picks it up. No .ini /
                # loader-DLL companion handling — ReShade addons ship
                # standalone.
                target = _resolve_dest_for_addon64(source.stem, source.name)
                created_paths.append(target)
                shutil.copy2(source, target)
                installed.append(target.name)
                owned.append(source.name)
                plugin_name = source.stem
            elif source.is_dir():
                plugin_name, split = self._install_tree(
                    source, records, installed, owned, owned_dirs,
                    created_paths, created_dirs, _copy_loader_dll,
                    _resolve_dest_for_asi, _resolve_dest_for_addon64,
                    _backup)
        except (OSError, shutil.Error) as e:
            # Roll back files we created so the user doesn't end up
            # with orphan .ini / .dll fragments in bin64/, and put back
            # the files we replaced.
            logger.error(
                "ASI install failed mid-copy (%s); rolling back %d "
                "created and %d replaced file(s)", e, len(created_paths),
                len(backups))
            for p in created_paths:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            for target, copy in reversed(backups):
                try:
                    shutil.copy2(copy, target)
                except OSError as re:
                    logger.warning("Could not restore %s: %s", target, re)
            for d in sorted(created_dirs, key=lambda p: len(p.parts),
                            reverse=True):
                try:
                    d.rmdir()
                except OSError:
                    pass
            raise
        finally:
            if backup_dir:
                shutil.rmtree(backup_dir[0], ignore_errors=True)

        if plugin_name and owned:
            merged = {n.lower() for n in (plugin_name, *split)}
            whole = source.is_dir()
            refused = {_loader_key(n.rsplit("/", 1)[-1])
                       for n, why in self.last_skipped
                       if why == SKIP_OTHER_MOD}
            kept_files, kept_dirs = self._inherited(owned, records)
            for name, rec in records.items():
                if name.lower() not in merged:
                    continue
                # Keep what the record already lists and is still there:
                # uninstall removes the files an update no longer ships.
                kept_files += filter(self._still_there, rec["files"])
                kept_dirs += rec["dirs"]
                whole = whole or rec["folder"]
                if source.is_file():
                    refused.update(rec["refused"])
            owned = kept_files + owned
            owned_dirs = kept_dirs + owned_dirs
            by_key = {_loader_key(n): n for n in owned}
            sidecar = self._bin64 / f"{plugin_name}{SIDECAR_SUFFIX}"
            payload: dict = {"version": 1, "files": sorted(by_key.values())}
            if owned_dirs:
                payload["version"] = 2
                payload["dirs"] = sorted(set(owned_dirs))
            if whole:
                payload["folder"] = True
            refused = {k for k in refused - by_key.keys()
                       if _is_loose_loader_file(k)}
            if refused:
                payload["refused"] = sorted(refused)
            if self._write_sidecar(sidecar, payload):
                for name in split:
                    if name.lower() == plugin_name.lower():
                        continue
                    try:
                        (self._bin64 / f"{name}{SIDECAR_SUFFIX}").unlink(
                            missing_ok=True)
                    except OSError as e:
                        logger.warning(
                            "Could not remove merged ASI record %s: %s",
                            name, e)

        if installed:
            logger.info("Installed ASI files: %s", installed)
        if self.last_skipped:
            logger.info("ASI install skipped: %s", self.last_skipped)
        return installed

    def _install_tree(self, source: Path, records: dict[str, dict],
                      installed: list[str], owned: list[str],
                      owned_dirs: list[str], created_paths: list[Path],
                      created_dirs: list[Path], copy_loader_dll,
                      resolve_asi, resolve_addon64,
                      backup) -> tuple[str | None, list[str]]:
        """Copy a plugin folder's tree into bin64 (see :meth:`install`).
        Returns the install record's name (:meth:`_pick_record_name`) and
        the mod's records to merge into it (:meth:`_split_records`)."""
        files = sorted((f for f in source.rglob("*") if f.is_file()),
                       key=lambda p: p.relative_to(source).as_posix().lower())
        files = [f for f in files
                 if not _is_junk(f.relative_to(source).parts)]
        loaders = [f for f in files if _is_loose_loader_file(f.name)]
        if not loaders:
            return None, []
        # The same plugin under an older version's name: its data files
        # are this mod's to update, and go on both records.
        earlier = self._earlier_versions(loaders, records)
        by_main = self._main_first(loaders, files)
        own = self._own_record(by_main, records)
        named = self._named_records(files, records, earlier | {own.lower()})
        if not own:
            # The mod's earlier record though it lists other plugins too.
            # (One that nothing changes is shared instead: see _split_records,
            # which also handles a plugin installed on its own.)
            by_lower = {n.lower(): n for n in records}
            own = next((n for n in (by_lower[f.stem.lower()] for f in by_main
                                    if f.stem.lower() in named)
                        if not self._plugin_only(n, records[n])
                        and self._would_change(files, records[n])), "")
        split = self._split_records(files, records, earlier | {own.lower()})
        plugin_name = (self._pick_record_name(by_main, records, own, split)
                       or None)
        merged = {(plugin_name or "").lower(), *earlier,
                  *(n.lower() for n in split)}
        others_records = {n: rec for n, rec in records.items()
                          if n.lower() not in merged | named}

        def _mine(key: str, names: set[str] = merged) -> bool:
            return any(n.lower() in names and key in rec["keys"]
                       for n, rec in records.items())

        loader_dirs = {f.parent for f in loaders}
        # A folder named bin64 above a plugin maps onto the game's bin64.
        bin64_roots: set[Path] = set()
        for f in loaders:
            for anc in f.parents:
                if anc == source or source not in anc.parents:
                    break
                if anc.name.lower() == "bin64":
                    bin64_roots.add(anc)
                    break
        # Companion .ini files matching a plugin stem keep the old rule:
        # they may replace an .ini already in bin64 (a re-install over a
        # plugin installed before sidecars), and one outside the plugin's
        # folder still lands next to the plugin.
        loader_stems = [f.stem for f in loaders]
        placed: dict[str, Path] = {}  # dest key -> source, this install

        def _base_for(f: Path) -> Path | None:
            for anc in f.parents:
                if anc in loader_dirs or anc in bin64_roots:
                    return anc
                if anc == source:
                    break
            return None

        def _enabled_name(f: Path) -> str:
            # A plugin shipped turned off (Opt.asi.disabled next to the
            # others) is a plugin file too: over an installed one it takes
            # that one's state instead of landing beside it.
            if (f.name.lower().endswith((DISABLED_SUFFIX,
                                         ADDON64_DISABLED_SUFFIX))
                    and _base_for(f) == f.parent):
                return f.name[: -len(".disabled")]
            return f.name

        def _installed_as(name: str) -> Path | None:
            return next((p for p in (self._bin64 / name,
                                     self._bin64 / f"{name}.disabled")
                         if p.is_file()), None)

        def _refused(f: Path) -> bool:
            # Another mod installed this plugin too, with other bytes.
            name = _enabled_name(f)
            there = _installed_as(name)
            return (there is not None and not _same_bytes(f, there)
                    and bool(self._owners(others_records, name.lower())))

        plugins = [f for f in files if _is_loose_loader_file(_enabled_name(f))
                   and _enabled_name(f).lower() not in _RESERVED_PLUGIN_NAMES]
        if plugins and all(map(_refused, plugins)):
            # Its data and settings are no use without a plugin of its own,
            # and could mismatch the one that stays.
            for f in files:
                rel_parts = f.relative_to(_base_for(f) or f.parent).parts
                self.last_skipped.append((
                    f.relative_to(source).as_posix(),
                    _skip_reason_for(rel_parts) or SKIP_NOTHING_INSTALLED))
            return None, []

        for f in files:
            shown = f.relative_to(source).as_posix()
            enabled_name = _enabled_name(f)
            if _is_loose_loader_file(enabled_name):
                key = enabled_name.lower()
                if key in placed:
                    if not _same_bytes(placed[key], f):
                        self.last_skipped.append((shown, SKIP_DUPLICATE))
                    continue
                placed[key] = f
                if key in _RESERVED_PLUGIN_NAMES:
                    # CDUMM's own runtime plugin: never a mod's to replace.
                    self.last_skipped.append((shown, SKIP_CDUMM_FILE))
                    continue
                existing = _installed_as(enabled_name)
                if (existing is not None
                        and self._owners(others_records, key)):
                    # Another mod installed this plugin too.
                    if _same_bytes(f, existing):
                        installed.append(existing.name)
                        owned.append(existing.name)
                    else:
                        if _mine(key):
                            # Still there for the other mod, still ours.
                            owned.append(existing.name)
                        self.last_skipped.append((shown, SKIP_OTHER_MOD))
                    continue
                land_as = f.name if existing is None else enabled_name
                stem = Path(enabled_name).stem
                if enabled_name.lower().endswith(ASI_SUFFIX):
                    dest = resolve_asi(stem, land_as)
                    owned_name = dest.name
                else:
                    # ReShade addon, plain copy. GitHub #120.
                    dest = resolve_addon64(stem, land_as)
                    owned_name = enabled_name
                created_paths.append(dest)
                shutil.copy2(f, dest)
                installed.append(dest.name)
                owned.append(owned_name)
                continue
            base = _base_for(f)
            if base is None:
                rel_parts: tuple[str, ...] = (f.name,)
                if f.name.lower() in ASI_LOADER_NAMES:
                    copy_loader_dll(f, shown)
                    continue
                if not any(_is_matching_ini(f, s) for s in loader_stems):
                    reason = _skip_reason_for(rel_parts) or SKIP_OUTSIDE
                    self.last_skipped.append((shown, reason))
                    continue
            else:
                rel_parts = f.relative_to(base).parts
                if len(rel_parts) == 1 and f.name.lower() in ASI_LOADER_NAMES:
                    copy_loader_dll(f, shown)
                    continue
            reason = _skip_reason_for(rel_parts)
            if reason is not None:
                self.last_skipped.append((shown, reason))
                continue
            rel = "/".join(rel_parts)
            key = rel.lower()
            target = _safe_bin64_target(self._bin64, rel)
            if target is None:
                self.last_skipped.append((shown, SKIP_UNSAFE))
                continue
            if key in placed:
                if not _same_bytes(placed[key], f):
                    self.last_skipped.append((shown, SKIP_DUPLICATE))
                continue
            if target.exists():
                if target.is_dir():
                    self.last_skipped.append((shown, SKIP_GAME_FILE))
                    continue
                others = self._owners(others_records, key)
                mine = _mine(key)
                if others:
                    if _same_bytes(f, target):
                        # Same file another mod installed: share it.
                        placed[key] = f
                        owned.append(rel)
                        self._claim_dirs(rel_parts, records, owned_dirs,
                                         created_dirs)
                    else:
                        if mine:
                            # This mod's earlier version is still there
                            # for the other mod: keep it on the record so
                            # removing the other mod doesn't delete it.
                            placed[key] = f
                            owned.append(rel)
                            self._claim_dirs(rel_parts, records, owned_dirs,
                                             created_dirs)
                        self.last_skipped.append((shown, SKIP_OTHER_MOD))
                    continue
                own_ini = (len(rel_parts) == 1
                           and any(_is_matching_ini(target, s)
                                   for s in loader_stems))
                if not (own_ini or _mine(key, merged | named)):
                    # In bin64 and not put there by CDUMM: a game file
                    # or the user's own. Never overwritten.
                    self.last_skipped.append((shown, SKIP_GAME_FILE))
                    continue
                self._claim_dirs(rel_parts, records, owned_dirs,
                                 created_dirs)
                backup(target)
                shutil.copy2(f, target)
            else:
                self._claim_dirs(rel_parts, records, owned_dirs,
                                 created_dirs)
                created_paths.append(target)
                shutil.copy2(f, target)
            placed[key] = f
            installed.append(rel)
            owned.append(rel)
        return plugin_name, split

    def _claim_dirs(self, rel_parts: tuple[str, ...],
                    records: dict[str, dict], owned_dirs: list[str],
                    created_dirs: list[Path]) -> None:
        """Make the folders above ``rel_parts`` and record each one this
        mod made, or that another mod's record lists (so the last mod
        out removes it). Folders vanilla bin64 already had are left out."""
        claimed = {d.lower() for rec in records.values() for d in rec["dirs"]}
        for i in range(1, len(rel_parts)):
            rel_dir = "/".join(rel_parts[:i])
            d = self._bin64 / rel_dir
            if not d.exists():
                d.mkdir()
                created_dirs.append(d)
                owned_dirs.append(rel_dir)
            elif rel_dir.lower() in claimed:
                owned_dirs.append(rel_dir)

    def _prune_dirs(self, rel_dirs: list[str]) -> list[str]:
        """Remove each listed bin64 folder that is now empty, deepest
        first. Returns the ones removed."""
        removed: list[str] = []
        for rel_dir in sorted(set(rel_dirs),
                              key=lambda d: d.count("/"), reverse=True):
            d = _safe_bin64_target(self._bin64, rel_dir)
            if d is None or not d.is_dir():
                continue
            try:
                d.rmdir()  # only succeeds when empty
                removed.append(rel_dir)
            except OSError:
                pass
        return removed

    def uninstall(self, plugin: AsiPlugin) -> list[str]:
        """Remove ASI plugin and every file the install recorded.

        Reads the sidecar manifest `<plugin>.cdumm-files.json` to
        determine exactly which files to delete. A file another plugin's
        sidecar also lists stays (both mods installed it). Folders the
        install made are removed once empty. Falls back to the legacy
        stem-prefix heuristic for plugins installed before sidecars
        existed (so existing installs survive the upgrade).

        Returns list of deleted file names.
        """
        deleted: list[str] = []
        self.last_kept = []
        self.last_kept_by = []

        def _keep(name: str, others: set[str]) -> None:
            logger.info("Keeping %s: also installed by %s",
                        name, ", ".join(sorted(others)))
            if name not in self.last_kept:
                self.last_kept.append(name)
            self.last_kept_by = sorted({*self.last_kept_by, *others})

        sidecar = self._bin64 / f"{plugin.name}{SIDECAR_SUFFIX}"

        sidecar_files: list[str] | None = None
        sidecar_dirs: list[str] = []
        if sidecar.exists():
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                files = data.get("files")
                if isinstance(files, list) and all(isinstance(f, str) for f in files):
                    sidecar_files = files
                dirs = data.get("dirs", [])
                if isinstance(dirs, list) and all(isinstance(d, str) for d in dirs):
                    sidecar_dirs = dirs
            except (json.JSONDecodeError, OSError, AttributeError) as e:
                logger.warning("Could not read ASI sidecar %s: %s — "
                               "falling back to legacy uninstall", sidecar, e)

        if sidecar_files is not None:
            records = self._sidecar_records()
            for name in sidecar_files:
                others = self._owners(records, _loader_key(name),
                                      exclude=plugin.name)
                if others:
                    _keep(name, others)
                    continue
                # The sidecar names the as-installed file (which may be
                # either enabled or .disabled if updated while disabled).
                # Cover both enabled and disabled forms for loose loaders.
                candidates = [name]
                lo_name = name.lower()
                if lo_name.endswith(LOOSE_LOADER_SUFFIXES):
                    candidates.append(name + ".disabled")
                elif lo_name.endswith((DISABLED_SUFFIX, ADDON64_DISABLED_SUFFIX)):
                    candidates.append(name[: -len(".disabled")])
                for cand in candidates:
                    target = _safe_bin64_target(self._bin64, cand)
                    if target is None:
                        logger.warning(
                            "Refusing unsafe ASI sidecar path outside bin64: %r",
                            cand)
                        continue
                    if target.is_file():
                        try:
                            target.unlink()
                            deleted.append(cand)
                        except OSError as e:
                            logger.warning(
                                "Could not delete %s: %s", target, e)
            try:
                sidecar.unlink()
            except OSError:
                pass
            self._prune_dirs(sidecar_dirs)
            # Cover both enabled and disabled filenames for this plugin's
            # kind in case the sidecar only tracked one state.
            enabled_suf, disabled_suf = self._suffixes(plugin)
            for fallback_name in (plugin.name + enabled_suf,
                                  plugin.name + disabled_suf):
                fallback = _safe_bin64_target(self._bin64, fallback_name)
                if fallback is None or not fallback.exists():
                    continue
                others = self._owners(records, _loader_key(fallback_name),
                                      exclude=plugin.name)
                if others:
                    # Another mod installed this plugin too.
                    _keep(fallback_name, others)
                    continue
                try:
                    fallback.unlink()
                    deleted.append(fallback.name)
                except OSError:
                    pass
        else:
            # Legacy path: pre-sidecar install. Delete the .asi plus
            # the INI that belongs to THIS plugin only. The old
            # prefix heuristic (stem startswith plugin name) deleted
            # every sibling whose name shared the prefix, so
            # uninstalling "CD" also nuked CDNoHelm.ini etc.
            # Its own record, if there is one, can't be read here. A
            # record whose own plugin is gone has no row left to
            # uninstall, so it doesn't hold this one back.
            rows = {p.name.lower() for p in self.scan()}
            records = {n: rec for n, rec in self._sidecar_records().items()
                       if n.lower() != plugin.name.lower()
                       and n.lower() in rows}
            others = self._owners(records, _loader_key(plugin.path.name))
            if others:
                # Installed as part of another mod, which still needs its
                # config too.
                _keep(plugin.path.name, others)
                return deleted
            if plugin.path.exists():
                plugin.path.unlink()
                deleted.append(plugin.path.name)
            try:
                sidecar.unlink(missing_ok=True)
            except OSError:
                pass
            stem = plugin.name.lower()
            resolved_ini = plugin.ini_path
            for f in self._bin64.iterdir():
                if f.suffix.lower() != ".ini":
                    continue
                same_stem = f.stem.lower() == stem
                is_resolved = (resolved_ini is not None
                               and f.name.lower() == resolved_ini.name.lower())
                if not (same_stem or is_resolved):
                    continue
                if is_resolved and not same_stem:
                    # ini_path can come from _find_ini's forward-prefix
                    # fallback, which has no ownership guard. Skip the
                    # delete when another plugin with the INI's exact
                    # stem still lives in bin64 (it owns this INI).
                    sibling_asi = self._bin64 / (f.stem + ASI_SUFFIX)
                    sibling_disabled = self._bin64 / (f.stem + DISABLED_SUFFIX)
                    if sibling_asi.exists() or sibling_disabled.exists():
                        continue
                others = self._owners(records, f.name.lower())
                if others:
                    _keep(f.name, others)
                    continue
                try:
                    f.unlink()
                    deleted.append(f.name)
                except OSError as e:
                    logger.warning("Could not delete %s: %s", f, e)

        if deleted:
            logger.info("Uninstalled ASI: %s (%s)", plugin.name, deleted)
        return deleted

    def update(self, plugin: AsiPlugin, source: Path) -> list[str]:
        """Update an ASI plugin by replacing its files with newer versions.

        Accepts a single .asi file, or a folder (searches recursively).
        Copies .asi and all companion .ini files. Returns list of updated file names.

        Any INI that already exists in bin64 is backed up to
        ``<name>.ini.bak`` before the overwrite so user-tuned config
        survives the update (one .bak generation; a stale .bak is
        overwritten). Fresh installs (``install()``) are unaffected.
        """
        updated: list[str] = []
        self._bin64.mkdir(parents=True, exist_ok=True)

        def _backup_existing_ini(target: Path) -> None:
            if not target.exists():
                return
            bak = target.with_name(target.name + ".bak")
            try:
                shutil.copy2(target, bak)
                logger.info(
                    "Backed up existing INI before update: %s -> %s",
                    target.name, bak.name)
            except OSError as e:
                logger.warning(
                    "Could not back up %s before update: %s",
                    target.name, e)

        # Clean any opposite-state sibling on disk so we don't end up
        # with both `<stem>.<ext>` and `<stem>.<ext>.disabled` after the
        # update. Mirrors `install()`'s disabled-sibling cleanup and
        # honours `plugin.kind` (both `.asi` and `.addon64`).
        enabled_suf, disabled_suf = self._suffixes(plugin)
        opposite = disabled_suf if plugin.enabled else enabled_suf
        dest_name = plugin.name + (enabled_suf if plugin.enabled else disabled_suf)
        opposite_path = self._bin64 / (plugin.name + opposite)
        if opposite_path.exists():
            try:
                opposite_path.unlink()
                logger.info(
                    "Removed opposite-state sibling on update: %s",
                    opposite_path.name)
            except OSError as e:
                logger.warning(
                    "Could not remove opposite-state sibling %s: %s",
                    opposite_path.name, e)

        if source.is_file() and source.suffix.lower() == enabled_suf:
            dest = self._bin64 / dest_name
            shutil.copy2(source, dest)
            updated.append(dest.name)
            if plugin.kind == "asi":
                # Only copy companion .ini matching this plugin's stem
                # (never unrelated INIs like Downloads/desktop.ini).
                for ini in source.parent.iterdir():
                    if not ini.is_file():
                        continue
                    if (_is_matching_ini(ini, source.stem)
                            or _is_matching_ini(ini, plugin.name)):
                        target = self._bin64 / ini.name
                        _backup_existing_ini(target)
                        shutil.copy2(ini, target)
                        updated.append(ini.name)
        elif source.is_dir():
            for f in source.rglob("*"):
                if not f.is_file():
                    continue
                if f.suffix.lower() == enabled_suf:
                    dest = self._bin64 / dest_name
                    shutil.copy2(f, dest)
                    updated.append(dest.name)
                elif (plugin.kind == "asi"
                      and f.suffix.lower() == ".ini"
                      and f.name.lower() not in _IGNORED_INI_NAMES):
                    target = self._bin64 / f.name
                    _backup_existing_ini(target)
                    shutil.copy2(f, target)
                    updated.append(f.name)

        if updated:
            logger.info("Updated ASI: %s (%s)", plugin.name, updated)
        return updated

    @staticmethod
    def loose_loader_names(path: Path) -> list[str]:
        """File names of the .asi / .addon64 files in ``path`` (a loose
        file, a folder searched recursively, or a .zip / .7z), sorted and
        without folders. Empty when there are none or the archive can't
        be read. Names what an import skipped (macOS refusal)."""
        def _is_loader(name: str) -> bool:
            lo = name.lower()
            return any(lo.endswith(s) for s in LOOSE_LOADER_SUFFIXES)

        names: list[str] = []
        try:
            if path.is_file():
                lo = path.suffix.lower()
                if _is_loader(path.name):
                    names = [path.name]
                elif lo == ".zip":
                    import zipfile
                    with zipfile.ZipFile(path) as zf:
                        names = [n for n in zf.namelist() if _is_loader(n)]
                elif lo == ".7z":
                    import py7zr
                    with py7zr.SevenZipFile(path, 'r') as zf:
                        names = [n for n in zf.getnames() if _is_loader(n)]
            elif path.is_dir():
                names = [p.name for p in path.rglob("*")
                         if p.is_file() and _is_loader(p.name)]
        except Exception:  # noqa: BLE001 - an unreadable archive names nothing
            return []
        return sorted({n.replace("\\", "/").rsplit("/", 1)[-1] for n in names})

    @staticmethod
    def contains_asi(path: Path) -> bool:
        """Check if a path contains ASI plugin or ReShade addon files
        (searches subdirectories and archives).

        #202: ReShade ``.addon64`` mods are loose-loader files that
        install into bin64 exactly like ``.asi`` plugins (hence
        ``LOOSE_LOADER_SUFFIXES``); scan(), install() and the import
        staging path already treat both. This gate did not -- it only
        matched ``.asi``, so a bare ``.addon64`` drop, or a zip/7z whose
        only loader content was a ReShade addon, failed the check and was
        never routed to install. The addon showed as detected/staged but
        never landed in bin64. Both loose-loader suffixes now count.
        """
        def _is_loader(name: str) -> bool:
            lo = name.lower()
            return any(lo.endswith(s) for s in LOOSE_LOADER_SUFFIXES)

        if path.is_file():
            if _is_loader(path.name):
                return True
            # Check inside zip files
            if path.suffix.lower() == ".zip":
                import zipfile
                try:
                    with zipfile.ZipFile(path) as zf:
                        return any(_is_loader(n) for n in zf.namelist())
                except (zipfile.BadZipFile, Exception):
                    return False
            # Check inside 7z files
            if path.suffix.lower() == ".7z":
                try:
                    import py7zr
                    with py7zr.SevenZipFile(path, 'r') as zf:
                        return any(_is_loader(n) for n in zf.getnames())
                except Exception:
                    return False
        if path.is_dir():
            return any(
                _is_loader(p.name)
                for p in path.rglob("*") if p.is_file())
        return False

    def open_config(self, plugin: AsiPlugin) -> bool:
        """Open plugin's INI file in default text editor. Returns True if opened."""
        if plugin.ini_path and plugin.ini_path.exists():
            from cdumm.platform import open_path
            return open_path(plugin.ini_path)
        return False

    def detect_conflicts(self, plugins: list[AsiPlugin]) -> list[AsiConflict]:
        """Detect potential conflicts between ASI plugins based on INI configs."""
        conflicts: list[AsiConflict] = []
        enabled = [p for p in plugins if p.enabled]

        for i in range(len(enabled)):
            for j in range(i + 1, len(enabled)):
                a, b = enabled[i], enabled[j]

                # Check for overlapping hook targets
                common_hooks = set(a.hook_targets) & set(b.hook_targets)
                if common_hooks:
                    conflicts.append(AsiConflict(
                        plugin_a=a.name, plugin_b=b.name,
                        reason=f"Both hook: {', '.join(common_hooks)}",
                    ))

                # Check for same DLL proxy name
                if a.name.lower() == b.name.lower():
                    conflicts.append(AsiConflict(
                        plugin_a=a.name, plugin_b=b.name,
                        reason="Same plugin name — only one can load",
                    ))

        return conflicts

    def _find_ini(self, asi_or_ini_path: Path) -> Path | None:
        """Find companion INI file for an ASI plugin."""
        stem = asi_or_ini_path.stem.lower()
        # Try exact match first
        ini = asi_or_ini_path.with_suffix(".ini")
        if ini.exists():
            return ini
        # Try any INI whose name starts with the plugin stem (e.g. Foo_settings.ini for Foo.asi)
        for f in self._bin64.iterdir():
            if f.suffix.lower() == ".ini" and f.stem.lower().startswith(stem):
                return f
        # Reverse fallback: the .asi stem starts with an INI stem.
        # Handles authors who bake the version into the .asi filename
        # but keep the .ini name stable so the user's existing config
        # carries across updates (e.g. EnhancedFlightv31.asi reads
        # EnhancedFlight.ini). Pick the LONGEST matching INI stem and
        # skip INIs that already belong to a different .asi plugin.
        best: Path | None = None
        best_len = 0
        for f in self._bin64.iterdir():
            if f.suffix.lower() != ".ini":
                continue
            ini_stem = f.stem.lower()
            if len(ini_stem) < 4 or ini_stem == stem:
                continue
            if not stem.startswith(ini_stem):
                continue
            # Don't steal another plugin's INI: skip when an .asi (or
            # .asi.disabled) with this exact stem also lives in bin64.
            sibling_asi = self._bin64 / (f.stem + ASI_SUFFIX)
            sibling_disabled = self._bin64 / (f.stem + DISABLED_SUFFIX)
            if sibling_asi.exists() or sibling_disabled.exists():
                continue
            if len(ini_stem) > best_len:
                best = f
                best_len = len(ini_stem)
        return best

    def _parse_hook_targets(self, ini_path: Path | None) -> list[str]:
        """Extract hook targets from INI config."""
        if not ini_path or not ini_path.exists():
            return []

        targets: list[str] = []
        try:
            config = configparser.ConfigParser(strict=False)
            # utf-8-sig: some plugin INIs ship with a UTF-8 BOM
            # (SuperAxiomForce.ini); plain utf-8 leaves the BOM glued
            # to the first section header and configparser raises
            # MissingSectionHeaderError, dropping all hook targets.
            config.read(str(ini_path), encoding="utf-8-sig")

            for section in config.sections():
                for key in config[section]:
                    key_lower = key.lower()
                    # Look for common hook target indicators
                    if any(kw in key_lower for kw in ["hook", "target", "dll", "function", "address"]):
                        value = config[section][key].strip()
                        if value:
                            targets.append(f"{section}/{key}={value}")

        except Exception:
            logger.debug("Failed to parse INI: %s", ini_path, exc_info=True)

        return targets
