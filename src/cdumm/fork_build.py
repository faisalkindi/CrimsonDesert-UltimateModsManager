"""Build-time checks and the companion release label."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

_NATIVE_EXPORTS = (
    "compute_hashlittle",
    "compute_pa_checksum",
    "lz4_compress",
    "lz4_decompress",
    "chacha20_encrypt",
    "chacha20_decrypt",
    "derive_key_iv",
    "is_encrypted_extension",
    "pattern_scan",
    "apply_byte_patches",
    "parse_pamt",
    "extract_entry",
    "build_overlay_paz",
    "find_sparse_diffs",
    "filter_changed_entries",
)


def _extension_paths(spec, module) -> list[Path]:
    paths = []
    if spec is not None and spec.origin and Path(spec.origin).suffix.lower() in {".pyd", ".so"}:
        paths.append(Path(spec.origin).resolve())
    locations = (spec.submodule_search_locations or ()) if spec is not None else (
        getattr(module, "__path__", ()) or ())
    for location in locations:
        package = Path(location)
        paths.extend(path.resolve() for path in package.iterdir()
                     if path.is_file() and path.suffix.lower() in {".pyd", ".so"})
    if not paths:
        module_path = getattr(module, "__file__", None)
        if module_path and Path(module_path).suffix.lower() in {".pyd", ".so"}:
            paths.append(Path(module_path).resolve())
    return paths


def native_status() -> dict:
    """Probe the compiled extension and return keyed diagnostics."""
    status = {"ok": False, "module": False, "extension": False, "errors": {}}
    try:
        spec = importlib.util.find_spec("cdumm_native")
        module = importlib.import_module("cdumm_native")
    except Exception as error:  # noqa: BLE001 - native loaders raise platform-specific failures
        status["errors"]["cdumm_native"] = f"import failed: {type(error).__name__}"
        return status

    status["module"] = True
    missing = [name for name in _NATIVE_EXPORTS
               if not callable(getattr(module, name, None))]
    if missing:
        status["errors"]["exports"] = "missing callable exports: " + ", ".join(missing)

    try:
        value = module.compute_hashlittle(b"", 0)
        if not isinstance(value, int):
            status["errors"]["empty_hash"] = "expected an integer result"
    except Exception as error:  # noqa: BLE001 - native call failures are diagnostic data
        status["errors"]["empty_hash"] = f"probe failed: {type(error).__name__}"

    extension_paths = _extension_paths(spec, module)
    if len(extension_paths) != 1:
        status["errors"]["extension"] = "expected exactly one native extension"
    else:
        extension = extension_paths[0]
        if not extension.is_file() or extension.stat().st_size == 0:
            status["errors"]["extension"] = "native extension is missing or empty"
        elif getattr(sys, "frozen", False):
            bundle_root = getattr(sys, "_MEIPASS", None)
            if bundle_root is None or not extension.is_relative_to(Path(bundle_root).resolve()):
                status["errors"]["origin"] = "native extension is outside the frozen bundle"
            else:
                status["extension"] = True
        elif not extension.is_relative_to(Path(sys.prefix).resolve()):
            status["errors"]["origin"] = "native extension is outside the active environment"
        else:
            status["extension"] = True

    status["ok"] = status["module"] and status["extension"] and not status["errors"]
    return status


def require_native() -> None:
    status = native_status()
    if not status["ok"]:
        details = "; ".join(f"{key}: {value}"
                            for key, value in sorted(status["errors"].items()))
        raise RuntimeError("cdumm_native is not ready" + (f" ({details})" if details else ""))


def _normalized(name: str) -> str:
    return name.replace("\\", "/").strip("/").lower()


def _contains_crimson_rs(name: str) -> bool:
    parts = _normalized(name).replace(".", "/").split("/")
    return "crimson_rs" in parts


def _contains_excluded_package(name: str) -> bool:
    first_component = _normalized(name).replace(".", "/").split("/", 1)[0]
    return first_component in {"pyinstaller", "win32ctypes"}


def _is_native_pyd(name: str) -> bool:
    normalized = _normalized(name)
    parts = normalized.split("/")
    basename = parts[-1]
    if not basename.endswith(".pyd"):
        return False
    return basename.startswith("cdumm_native.") or (
        len(parts) > 1 and parts[0] == "cdumm_native"
    )


def verify_bundle(exe: Path, asi: Path) -> None:
    """Verify the one-file executable contains the fresh ASI and native module."""
    exe = Path(exe)
    asi = Path(asi)
    if not exe.is_file() or exe.stat().st_size == 0:
        raise RuntimeError("PyInstaller did not produce a nonempty executable")
    if not asi.is_file() or asi.stat().st_size == 0:
        raise RuntimeError("fresh runtime plugin is missing or empty")

    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    names = list(archive.toc)
    asi_names = [name for name in names
                 if _normalized(name).endswith("runtime/cdummruntime.asi")]
    if len(asi_names) != 1 or archive.extract(asi_names[0]) != asi.read_bytes():
        raise RuntimeError("bundled runtime plugin does not match the fresh build")

    native_names = [name for name in names if _is_native_pyd(name)]
    if len(native_names) != 1:
        raise RuntimeError("bundle must contain exactly one cdumm_native PYD")

    pyz_names = [name for name, entry in archive.toc.items()
                 if isinstance(entry, tuple) and entry[-1] == "z"]
    if len(pyz_names) != 1:
        raise RuntimeError("bundle must contain exactly one PYZ archive")
    pyz = archive.open_embedded_archive(pyz_names[0])
    bundled_names = names + list(pyz.toc)
    if any(_contains_crimson_rs(name) for name in bundled_names):
        raise RuntimeError("bundle contains a crimson_rs package")
    if any(_contains_excluded_package(name) for name in bundled_names):
        raise RuntimeError("bundle contains an excluded package")


def display_version(base: str) -> str:
    return f"{base}+companion.1"


def app_name(base: str) -> str:
    return "CDUMM Companion"
