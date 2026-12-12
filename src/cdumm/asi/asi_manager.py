"""ASI plugin management — scan, install, enable/disable, conflict detection, config open."""
import configparser
import json
import logging
import os
import shutil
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

    def install(self, source: Path) -> list[str]:
        """Install ASI mod from a file or folder into bin64/.

        Copies .asi, .ini, and ASI loader .dll files.
        Writes a sidecar manifest `<plugin>.cdumm-files.json` listing
        every file copied EXCEPT shared loader DLLs (which other mods
        depend on). Uninstall reads the sidecar to remove exactly the
        files this mod added.

        Returns list of installed file names.

        Raises :class:`AsiUnsupportedError` on the native macOS game
        (:func:`asi_supported`), before creating bin64/ or copying
        anything: the plugin could never load there.
        """
        if not asi_supported(self._bin64.parent):
            raise AsiUnsupportedError(
                "ASI plugins and ReShade addons are Windows DLLs and can't "
                "run on the native macOS game; nothing was installed.")
        installed: list[str] = []
        # Files this specific mod owns (excludes shared loader DLLs).
        owned: list[str] = []
        # Plugin name = stem of the .asi we copy. Falls back to the
        # source folder name if multiple .asi end up here (rare).
        plugin_name: str | None = None
        self._bin64.mkdir(parents=True, exist_ok=True)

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
        def _resolve_dest_for_asi(stem: str, default_name: str) -> Path:
            stale = self._bin64 / f"{stem}{DISABLED_SUFFIX}"
            if stale.exists():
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
                return self._bin64 / f"{stem}{DISABLED_SUFFIX}"
            return self._bin64 / default_name

        # Same for a ReShade add-on that is currently disabled
        # (`<stem>.addon64.disabled`).
        def _resolve_dest_for_addon64(stem: str, default_name: str) -> Path:
            stale = self._bin64 / f"{stem}{ADDON64_DISABLED_SUFFIX}"
            if stale.exists():
                try:
                    stale.unlink()
                    logger.info(
                        "Removed stale disabled sibling on update: %s",
                        stale.name)
                except OSError as e:
                    logger.warning(
                        "Could not remove stale disabled sibling %s: %s",
                        stale.name, e)
                return self._bin64 / f"{stem}{ADDON64_DISABLED_SUFFIX}"
            return self._bin64 / default_name

        # Track files we created (not pre-existing loader DLLs) so a
        # mid-install failure can roll them back. Without this, a
        # partially-installed mod leaves loose .ini / .dll files in
        # bin64/ that the legacy uninstall heuristic can't clean up.
        # Round 8 audit catch.
        created_paths: list[Path] = []
        try:
            if source.is_file() and source.suffix.lower() == ASI_SUFFIX:
                dest = _resolve_dest_for_asi(source.stem, source.name)
                shutil.copy2(source, dest)
                created_paths.append(dest)
                installed.append(dest.name)
                owned.append(dest.name)
                plugin_name = source.stem
                for f in source.parent.iterdir():
                    if f == source or not f.is_file():
                        continue
                    if _is_matching_ini(f, source.stem):
                        target = self._bin64 / f.name
                        existed_before = target.exists()
                        shutil.copy2(f, target)
                        if not existed_before:
                            created_paths.append(target)
                        installed.append(f.name)
                        owned.append(f.name)
                    elif f.name.lower() in ASI_LOADER_NAMES:
                        if not (self._bin64 / f.name).exists():
                            shutil.copy2(f, self._bin64 / f.name)
                            created_paths.append(self._bin64 / f.name)
                            installed.append(f.name)
                            # NOT owned — shared between mods.
            elif source.is_file() and source.suffix.lower() == ADDON64_SUFFIX:
                # ReShade addon (GitHub #120). Plain copy into bin64 with
                # sidecar tracking so uninstall picks it up. No .ini /
                # loader-DLL companion handling — ReShade addons ship
                # standalone.
                target = _resolve_dest_for_addon64(source.stem, source.name)
                shutil.copy2(source, target)
                created_paths.append(target)
                installed.append(target.name)
                owned.append(source.name)
                plugin_name = source.stem
            elif source.is_dir():
                for f in source.rglob("*"):
                    if not f.is_file():
                        continue
                    ext = f.suffix.lower()
                    if ext == ASI_SUFFIX:
                        dest = _resolve_dest_for_asi(f.stem, f.name)
                        shutil.copy2(f, dest)
                        created_paths.append(dest)
                        installed.append(dest.name)
                        owned.append(dest.name)
                        if plugin_name is None:
                            plugin_name = f.stem
                    elif ext == ADDON64_SUFFIX:
                        # ReShade addon, plain copy. GitHub #120.
                        target = _resolve_dest_for_addon64(f.stem, f.name)
                        shutil.copy2(f, target)
                        created_paths.append(target)
                        installed.append(target.name)
                        owned.append(f.name)
                        if plugin_name is None:
                            plugin_name = f.stem
                    elif ext == ".ini" and f.name.lower() not in _IGNORED_INI_NAMES:
                        target = self._bin64 / f.name
                        existed_before = target.exists()
                        shutil.copy2(f, target)
                        if not existed_before:
                            created_paths.append(target)
                        installed.append(f.name)
                        owned.append(f.name)
                    elif f.name.lower() in ASI_LOADER_NAMES:
                        if not (self._bin64 / f.name).exists():
                            shutil.copy2(f, self._bin64 / f.name)
                            created_paths.append(self._bin64 / f.name)
                            installed.append(f.name)
                            # NOT owned — shared between mods.
        except (OSError, shutil.Error) as e:
            # Roll back files we created so the user doesn't end up
            # with orphan .ini / .dll fragments in bin64/.
            logger.error(
                "ASI install failed mid-copy (%s); rolling back %d "
                "created file(s)", e, len(created_paths))
            for p in created_paths:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        if plugin_name and owned:
            sidecar = self._bin64 / f"{plugin_name}{SIDECAR_SUFFIX}"
            try:
                sidecar.write_text(
                    json.dumps({"version": 1, "files": sorted(set(owned))},
                               indent=2),
                    encoding="utf-8",
                )
            except OSError as e:
                logger.warning("Could not write ASI sidecar %s: %s", sidecar, e)

        if installed:
            logger.info("Installed ASI files: %s", installed)
        return installed

    def uninstall(self, plugin: AsiPlugin) -> list[str]:
        """Remove ASI plugin and every file the install recorded.

        Reads the sidecar manifest `<plugin>.cdumm-files.json` to
        determine exactly which files to delete. Falls back to the
        legacy stem-prefix heuristic for plugins installed before
        sidecars existed (so existing installs survive the upgrade).

        Returns list of deleted file names.
        """
        deleted: list[str] = []
        sidecar = self._bin64 / f"{plugin.name}{SIDECAR_SUFFIX}"

        sidecar_files: list[str] | None = None
        if sidecar.exists():
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                files = data.get("files")
                if isinstance(files, list) and all(isinstance(f, str) for f in files):
                    sidecar_files = files
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("Could not read ASI sidecar %s: %s — "
                               "falling back to legacy uninstall", sidecar, e)

        if sidecar_files is not None:
            for name in sidecar_files:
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
                    if target.exists():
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
            # Cover both enabled and disabled filenames for this plugin's
            # kind in case the sidecar only tracked one state.
            enabled_suf, disabled_suf = self._suffixes(plugin)
            for fallback_name in (plugin.name + enabled_suf,
                                  plugin.name + disabled_suf):
                fallback = _safe_bin64_target(self._bin64, fallback_name)
                if fallback is not None and fallback.exists():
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
            if plugin.path.exists():
                plugin.path.unlink()
                deleted.append(plugin.path.name)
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
