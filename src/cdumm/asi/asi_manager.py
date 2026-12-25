"""ASI plugin management — scan, install, enable/disable, conflict detection, config open."""
import configparser
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from cdumm import fork_policy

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
SKIP_CHANGED = "changed"
# Not a skip: the file was installed over a different version that another
# install record lists too (see AsiManager.last_notes).
NOTE_REPLACED = "replaced"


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
    # not filecmp.cmp: it remembers answers by size and time, so another
    # version of the same size and time got the previous one's answer
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                chunk = fa.read(1 << 20)
                if chunk != fb.read(1 << 20):
                    return False
                if not chunk:
                    return True
    except OSError:
        return False


def _digest(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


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


def _top_name(key: str) -> str:
    """The first folder of a bin64-relative ``key``, or a top-level file's
    name without its extension."""
    top, sep, _rest = key.partition("/")
    return top if sep else os.path.splitext(top)[0]


def _name_match(key: str, stem: str) -> int:
    """How well the bin64-relative ``key`` (lower case) carries the plugin
    name ``stem``: 0 not at all, else the length of the name matched.
    Foo.toml, Foo_keys.json and Foo/data.bin all carry Foo."""
    top, base = _top_name(key), _unversioned(stem)
    if _unversioned(top) == base or top.startswith((base + "_", base + "-")):
        return len(base)
    return 0


def summarize_installed(installed: list[str], limit: int = 8) -> str:
    """Short list of what an install put in bin64: each top-level file,
    and each folder once with its file count (``Seasons/ (120 files)``),
    so a plugin with a data folder doesn't print every file."""
    from cdumm.i18n import tr, trn
    tops: list[str] = []
    folders: dict[str, int] = {}
    for name in installed:
        parts = name.replace("\\", "/").split("/")
        if len(parts) == 1:
            tops.append(name)
        else:
            folders[parts[0]] = folders.get(parts[0], 0) + 1
    shown = tops + [trn("asi.installed_folder", n, folder=d)
                    for d, n in folders.items()]
    if len(shown) > limit:
        shown = shown[:limit] + [
            tr("asi.installed_more", n=len(shown) - limit)]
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
        # (file, plugins) for each file the last install() put over a
        # different version that is also on the install records named after
        # those plugins.
        self.last_replaced: list[tuple[str, list[str]]] = []
        # Files the last uninstall() left because another mod's install
        # record lists them too or a plugin that stays may use them, and
        # the plugins whose records list them now.
        self.last_kept: list[str] = []
        self.last_kept_by: list[str] = []

    @property
    def last_notes(self) -> list[tuple[str, str]]:
        """What to tell the user about the last install():
        :attr:`last_skipped`, then the :attr:`last_replaced` files as
        ``("Core.asi (Weather)", NOTE_REPLACED)``."""
        return self.last_skipped + [
            (f"{name} ({', '.join(mods)})", NOTE_REPLACED)
            for name, mods in self.last_replaced]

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
        if fork_policy.enabled():
            return fork_policy.loader_present(self._bin64)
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
        ``hashes`` = key -> SHA-256 of a data file as it was installed).

        A sidecar that can't be parsed keeps its text as ``raw`` (lower
        case) and still counts as listing a file it may name (see
        :meth:`_lists`), so uninstalling another mod never deletes a file
        a damaged record may name."""
        def _strings(value) -> list[str] | None:
            if isinstance(value, list) and all(
                    isinstance(v, str) for v in value):
                return value
            return None

        records: dict[str, dict] = {}
        if not self._bin64.is_dir():
            return records
        for sc in self._bin64.glob(f"*{SIDECAR_SUFFIX}"):
            try:
                text = sc.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                text = ""
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
            if not isinstance(data, dict):
                data = {}
            files = _strings(data.get("files"))
            hashes = data.get("hashes")
            records[sc.name[: -len(SIDECAR_SUFFIX)]] = {
                "files": files or [],
                "dirs": _strings(data.get("dirs")) or [],
                "keys": {_loader_key(f) for f in files or []},
                "hashes": hashes if isinstance(hashes, dict) else {},
                "raw": text.lower() if files is None else None}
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
    def _main_first(loaders: list[Path]) -> list[Path]:
        """``loaders`` with the plugins first that have a config or data
        folder of their name next to them: the install record is best
        named after the mod's main plugin, not after a helper that sorts
        before it."""
        def _bare(f: Path) -> bool:
            base = _unversioned(f.stem)
            return not any(
                _unversioned(p.name if p.is_dir() else p.stem) == base
                for p in f.parent.iterdir()
                if not _is_loose_loader_file(_loader_key(p.name)))

        return sorted(loaders, key=_bare)

    @classmethod
    def _record_name(cls, loaders: list[Path], records: dict[str, dict]) -> str:
        """Name of the install record for a mod whose plugin files are
        ``loaders``: the record of one of its plugins that lists them all
        (the mod installed before), else its first plugin that has no
        record (one that no other record lists, if it can be: that one may
        be a helper several mods bundle), else the first one's record.
        ``""`` when it has no plugin a record can be named after."""
        loaders = [f for f in loaders
                   if f.name.lower() not in _RESERVED_PLUGIN_NAMES]
        ships = {_unversioned_key(f.name.lower()) for f in loaders}
        by_lower = {n.lower(): n for n in records}
        taken = [by_lower[f.stem.lower()] for f in loaders
                 if f.stem.lower() in by_lower]
        readable = [n for n in taken if records[n]["raw"] is None]
        for name in readable:
            if ships <= {_unversioned_key(k) for k in records[name]["keys"]}:
                return name
        free = [f for f in loaders if f.stem.lower() not in by_lower]
        if free:
            return min(free, key=lambda f: bool(
                cls._owners(records, f.name.lower()))).stem
        return (readable or taken or [""])[0]

    @staticmethod
    def _related(plugins: list[str], records: dict[str, dict]) -> set[str]:
        """Records that list one of ``plugins`` (enabled file names), or an
        earlier version of one under another name (Foo_v1.asi for
        Foo_v2.asi). A damaged record counts by its own name."""
        ships = {_unversioned_key(n.lower()) for n in plugins}
        stems = {os.path.splitext(n.lower())[0] for n in plugins}
        return {n for n, rec in records.items()
                if n.lower() in stems
                or any(_unversioned_key(k) in ships for k in rec["keys"])}

    def _add_to_record(self, name: str, files: list[str], dirs: list[str],
                       hashes: dict[str, str]) -> bool:
        """Add files to the install record ``name``, making it if there is
        none. Of two hashes for one file, the one that fits the file in
        bin64 counts. False when it is damaged or can't be written."""
        records = self._sidecar_records()
        name = next((n for n in records if n.lower() == name.lower()), name)
        rec = records.get(name)
        if rec is not None:
            if rec["raw"] is not None:
                return False
            files = files + rec["files"]
            dirs = dirs + rec["dirs"]
            fits = {k: h for k, h in hashes.items()
                    if rec["hashes"].get(k) != h
                    and _digest(self._bin64 / k) == h}
            hashes = {**hashes, **rec["hashes"], **fits}
        return self._write_record(name, files, dirs, hashes)

    def _still_there(self, name: str) -> bool:
        """True when the recorded file is in bin64. (A plugin may have
        been turned on or off since.)"""
        return any((self._bin64 / form).is_file() for form in (
            name, name + ".disabled", name.removesuffix(".disabled")))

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

    def _write_record(self, name: str, files: list[str], dirs: list[str],
                      hashes: dict[str, str]) -> bool:
        """Write the install record ``name`` in one step, so an interrupted
        write never leaves half of one. Of two forms of one file the later
        counts. False when it couldn't be written."""
        by_key = {_loader_key(n): n for n in files}
        payload: dict = {"version": 1, "files": sorted(by_key.values())}
        if dirs:
            payload["version"] = 2
            payload["dirs"] = sorted(set(dirs))
        hashes = {k: h for k, h in sorted(hashes.items()) if k in by_key}
        if hashes:
            payload["hashes"] = hashes
        sidecar = self._bin64 / f"{name}{SIDECAR_SUFFIX}"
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

    def _note_replaced(self, name: str, records: dict[str, dict],
                       record: str) -> None:
        """Remember that ``name`` replaced a different file, and which
        records besides this mod's own ``record`` list it."""
        others = self._owners(records, _loader_key(name), exclude=record)
        self.last_replaced.append((name, sorted(others, key=str.lower)))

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

        Every plugin the mod ships is installed, over any version already
        there; when another mod's record lists the one replaced, it is
        named in :attr:`last_replaced`. The only exception is CDUMM's own
        CdummRuntime.asi. Of the other files, one already in bin64/ is
        replaced when it is

        * an .ini next to the plugin that carries a plugin's name or that
          CDUMM installed (as before);
        * a file CDUMM installed for a mod with one of these plugins, and
          (DLLs aside) still as it was installed.

        Anything else stays: a loader DLL, a file CDUMM didn't install, a
        data file or .json / .toml config the user changed, one of a mod
        that shares no plugin with this one. Everything not copied is
        listed in :attr:`last_skipped` as ``(path in the mod, reason
        code)``. If a copy fails, the files made are removed and the files
        replaced are put back.

        An update never deletes what an earlier version installed and
        this one doesn't ship: an archive with only the new .asi is a
        normal update, and the files may be the user's settings. They stay
        on an install record, so uninstall still removes them.

        Writes a sidecar manifest `<plugin>.cdumm-files.json` listing
        every file this mod uses (``files``, bin64-relative, shared loader
        DLLs excluded), the folders it made (``dirs``) and how its data
        files looked (``hashes``), named after one of its plugins
        (:meth:`_record_name`). A file can be on several records; the last
        one to be uninstalled removes it.

        Returns list of installed file names (bin64-relative, ``/``).

        Raises :class:`AsiUnsupportedError` on the native macOS game
        (:func:`asi_supported`), before creating bin64/ or copying
        anything: the plugin could never load there.
        """
        self.last_skipped = []
        self.last_replaced = []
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
        plugin_name = ""
        # Key -> SHA-256 of each data file as it was installed.
        hashes: dict[str, str] = {}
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

        def _copy_plugin(f: Path, name: str) -> None:
            """Copy the plugin ``f`` into bin64 as ``name`` (its enabled
            file name)."""
            # A plugin that is turned off is `<name>.disabled`. The new one
            # goes over it: landing beside it would list the plugin twice,
            # and the user's "off" survives the update. (Bug from Faisal
            # 2026-04-30.)
            there = next((p for p in (self._bin64 / name,
                                      self._bin64 / f"{name}.disabled")
                          if p.is_file()), None)
            if there is not None and _same_bytes(f, there):
                installed.append(there.name)
                owned.append(there.name)
                return
            if there is not None:
                self._note_replaced(name, records, plugin_name)
                _backup(there)
            # Shipped turned off and not installed yet: it stays off.
            dest = there or self._bin64 / f.name
            created_paths.append(dest)
            shutil.copy2(f, dest)
            installed.append(dest.name)
            owned.append(dest.name)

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
                if not _same_bytes(f, target):
                    self._note_replaced(f.name, records, plugin_name)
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
                plugin_name = source.stem
                _copy_plugin(source, source.name)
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
                plugin_name = source.stem
                _copy_plugin(source, source.name)
            elif source.is_dir():
                files = sorted(
                    (f for f in source.rglob("*") if f.is_file()
                     and not _is_junk(f.relative_to(source).parts)),
                    key=lambda p: p.relative_to(source).as_posix().lower())
                loaders = [f for f in files if _is_loose_loader_file(f.name)]
                if loaders:
                    plugin_name = self._record_name(
                        self._main_first(loaders), records)
                    self._install_tree(
                        source, files, loaders, records, plugin_name,
                        installed, owned, owned_dirs, hashes, created_paths,
                        created_dirs, _copy_loader_dll, _copy_plugin, _backup)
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
            self._record_install(plugin_name, records, owned, owned_dirs,
                                 hashes)
        self.last_replaced = [r for r in self.last_replaced if r[1]]

        if installed:
            logger.info("Installed ASI files: %s", installed)
        if self.last_skipped:
            logger.info("ASI install skipped: %s", self.last_skipped)
        if self.last_replaced:
            logger.info("ASI install replaced files also on the records of "
                        "other plugins: %s", self.last_replaced)
        return installed

    def _record_install(self, name: str, records: dict[str, dict],
                        files: list[str], dirs: list[str],
                        hashes: dict[str, str]) -> None:
        """Write the record of an install, keeping what the record of that
        name already lists and is still there: uninstall removes the files
        an update no longer ships.

        A plugin on it that this install didn't bring (nor a new version
        of) may be another mod's: Core.asi on its own after Weather.asi +
        Core.asi. What was listed then moves to a record of that plugin,
        so uninstalling this mod leaves it alone."""
        name = next((n for n in records if n.lower() == name.lower()), name)
        rec = records.get(name)
        if rec is not None:
            old = list(filter(self._still_there, rec["files"]))
            ships = {_unversioned_key(_loader_key(n)) for n in files}
            taken = {n.lower() for n in records}
            left = sorted(
                (stem for stem in map(_stem_from_installed, (
                    n for n in old
                    if _unversioned_key(_loader_key(n)) not in ships))
                 if stem and stem.lower() != name.lower()),
                key=lambda stem: stem.lower() in taken)
            if left and self._add_to_record(
                    left[0], old, rec["dirs"], rec["hashes"]):
                for replaced, mods in self.last_replaced:
                    if (_loader_key(replaced) in rec["keys"]
                            and left[0] not in mods):
                        mods.append(left[0])
            else:
                files = old + files
                dirs = rec["dirs"] + dirs
                hashes = {**rec["hashes"], **hashes}
        self._write_record(name, files, dirs, hashes)

    def _install_tree(self, source: Path, files: list[Path],
                      loaders: list[Path], records: dict[str, dict],
                      record: str, installed: list[str], owned: list[str],
                      owned_dirs: list[str], hashes: dict[str, str],
                      created_paths: list[Path], created_dirs: list[Path],
                      copy_loader_dll, copy_plugin, backup) -> None:
        """Copy the ``files`` of a plugin folder into bin64 (see
        :meth:`install`). ``record``: the name of its install record."""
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

        related = self._related(
            [n for n in map(_enabled_name, files)
             if _is_loose_loader_file(n)], records)

        def _as_installed(key: str, target: Path) -> bool:
            # Not touched since CDUMM put it there.
            digest = _digest(target)
            return digest is not None and any(
                rec["hashes"].get(key) == digest for rec in records.values())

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
                copy_plugin(f, enabled_name)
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
            if target.is_dir():
                self.last_skipped.append((shown, SKIP_GAME_FILE))
                continue
            top_ini = len(rel_parts) == 1 and key.endswith(".ini")
            keep = None
            if target.exists():
                owners = self._owners(records, key)
                if not owners and not (top_ini and any(
                        _is_matching_ini(target, s) for s in loader_stems)):
                    # In bin64 and not put there by CDUMM: a game file
                    # or the user's own. Never overwritten.
                    keep = SKIP_GAME_FILE
                elif top_ini or _same_bytes(f, target):
                    pass
                elif not owners & related:
                    keep = SKIP_OTHER_MOD
                elif not (key.endswith(".dll")
                          or _as_installed(key, target)):
                    keep = SKIP_CHANGED
            if keep is not None:
                self.last_skipped.append((shown, keep))
                if keep != SKIP_CHANGED:
                    continue
                # The user's version of this mod's file: still on its record.
                hashes.update(
                    (key, records[n]["hashes"][key]) for n in owners
                    if key in records[n]["hashes"])
                self._claim_dirs(rel_parts, records, owned_dirs, created_dirs)
            else:
                self._claim_dirs(rel_parts, records, owned_dirs, created_dirs)
                if not target.exists():
                    created_paths.append(target)
                    shutil.copy2(f, target)
                elif not _same_bytes(f, target):
                    self._note_replaced(rel, records, record)
                    backup(target)
                    shutil.copy2(f, target)
                if not top_ini:
                    hashes[key] = _digest(f) or ""
                installed.append(rel)
            placed[key] = f
            owned.append(rel)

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

    @staticmethod
    def _still_used_by(key: str, leaving: set[str], staying: list[AsiPlugin],
                       listed: set[str]) -> AsiPlugin | None:
        """The plugin that may go on using the data or config file ``key``
        when the plugins ``leaving`` (loader keys) are removed, or None.

        A file that carries a plugin's name is that plugin's; the closest
        name counts. Any other could be of each plugin on the uninstalled
        record (``listed``), or of a newer version of one under another
        file name, so it stays while one of those does."""
        stems = {os.path.splitext(k)[0] for k in leaving}
        if any(_top_name(key) == s != _unversioned(s) for s in stems):
            return None  # Foo_v1.ini goes with Foo_v1.asi
        gone = max((_name_match(key, s) for s in stems), default=0)
        near = max(staying, default=None,
                   key=lambda p: _name_match(key, p.name))
        match = _name_match(key, near.name) if near else 0
        if match or gone:
            return near if match >= gone else None
        bases = {_unversioned(s) for s in stems}
        return next((p for p in staying
                     if _loader_key(p.path.name) in listed
                     or _unversioned(p.name) in bases), None)

    def uninstall(self, plugin: AsiPlugin) -> list[str]:
        """Remove ASI plugin and every file the install recorded.

        Reads the sidecar manifest `<plugin>.cdumm-files.json` to
        determine exactly which files to delete. A file another plugin's
        sidecar also lists stays (both mods installed it), and so does one
        that a plugin which stays may use (:meth:`_still_used_by`); that
        one moves to the plugin's record. Folders the install made are
        removed once empty. Falls back to the legacy stem-prefix heuristic
        for plugins installed before sidecars existed (so existing installs
        survive the upgrade).

        Returns list of deleted file names.
        """
        deleted: list[str] = []
        self.last_kept = []
        self.last_kept_by = []

        def _keep(name: str, others: set[str]) -> None:
            logger.info("Keeping %s: also used by %s",
                        name, ", ".join(sorted(others)))
            if name not in self.last_kept:
                self.last_kept.append(name)
            self.last_kept_by = sorted({*self.last_kept_by, *others})

        sidecar = self._bin64 / f"{plugin.name}{SIDECAR_SUFFIX}"

        records = self._sidecar_records()
        own = next((rec for n, rec in records.items()
                    if n.lower() == plugin.name.lower()
                    and rec["raw"] is None), None)
        # A record whose own plugin is gone has no row left to uninstall,
        # so it doesn't hold a plugin back.
        plugins = self.scan()
        rows = {p.name.lower() for p in plugins}
        with_row = {n: rec for n, rec in records.items()
                    if n.lower() != plugin.name.lower() and n.lower() in rows}

        def _others(name: str) -> set[str]:
            key = _loader_key(name)
            return self._owners(
                with_row if _is_loose_loader_file(key) else records, key,
                exclude=plugin.name)

        if own is not None:
            enabled_suf, disabled_suf = self._suffixes(plugin)
            leaving = {key for key in (
                *own["keys"], _loader_key(plugin.name + enabled_suf))
                if _is_loose_loader_file(key) and not _others(key)}
            staying = [p for p in plugins
                       if _loader_key(p.path.name) not in leaving]
            # Record -> files of this one that move to it.
            handed: dict[str, list[str]] = {}
            for name in own["files"]:
                others = _others(name)
                if (not others and self._still_there(name)
                        and not _is_loose_loader_file(_loader_key(name))):
                    user = self._still_used_by(
                        name.lower(), leaving, staying, own["keys"])
                    if user is not None:
                        heirs = sorted(
                            self._owners(with_row,
                                         _loader_key(user.path.name)),
                            key=lambda n: (n.lower() != user.name.lower(), n))
                        heir = heirs[0] if heirs else user.name
                        handed.setdefault(
                            heir, [] if heirs else [user.path.name]
                        ).append(name)
                        others = {heir}
                elif others and _loader_key(name) in own["hashes"]:
                    # This record may be the only one that knows the file
                    # as it was last installed.
                    for heir in others & records.keys():
                        handed.setdefault(heir, []).append(name)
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
            for heir, names in handed.items():
                self._add_to_record(
                    heir, names,
                    [d for d in own["dirs"]
                     if any(n.lower().startswith(d.lower() + "/")
                            for n in names)],
                    own["hashes"])
            self._prune_dirs(own["dirs"])
            # Cover both enabled and disabled filenames for this plugin's
            # kind in case the sidecar only tracked one state.
            for fallback_name in (plugin.name + enabled_suf,
                                  plugin.name + disabled_suf):
                fallback = _safe_bin64_target(self._bin64, fallback_name)
                if fallback is None or not fallback.exists():
                    continue
                others = _others(fallback_name)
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
            # Its own record, if there is one, can't be read here.
            others = _others(plugin.path.name)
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
                others = self._owners(with_row, f.name.lower())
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
