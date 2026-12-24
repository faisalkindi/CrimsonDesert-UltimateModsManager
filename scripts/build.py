"""PyInstaller build script for Crimson Desert Ultimate Mods Manager.

Builds the runtime plugin (``runtime/cdumm_runtime/build-asi.ps1`` ->
``runtime/cdumm_runtime/dist/CdummRuntime.asi``) first, so the release
bundles the plugin built from this checkout, and stops if that build fails
or leaves no ``.asi``. ``cdumm.spec`` refuses to build without it too.
"""
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path


def build_runtime_asi(project_root: Path, run=subprocess.run) -> Path:
    """Run ``build-asi.ps1`` and return the built ``CdummRuntime.asi``.

    Exits the build (``SystemExit``) when PowerShell is missing, the
    script fails, or no ``.asi`` came out of it.
    """
    crate = project_root / "runtime" / "cdumm_runtime"
    script = crate / "build-asi.ps1"
    asi = crate / "dist" / "CdummRuntime.asi"
    asi.unlink(missing_ok=True)
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        raise SystemExit(
            "PowerShell not found: it runs runtime/cdumm_runtime/build-asi.ps1, "
            "which builds CdummRuntime.asi (needs the Rust toolchain).")
    cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
           str(script)]
    print(f"Running: {' '.join(cmd)}")
    result = run(cmd, cwd=str(crate))
    if result.returncode != 0:
        raise SystemExit(
            f"build-asi.ps1 failed (exit {result.returncode}); not building "
            f"a release without CdummRuntime.asi")
    if not asi.is_file() or asi.stat().st_size == 0:
        raise SystemExit(
            f"build-asi.ps1 left no nonempty {asi}; not building a release without it")
    sha = hashlib.sha256(asi.read_bytes()).hexdigest()
    print(f"CdummRuntime.asi: {asi.stat().st_size} bytes, sha256 {sha}")
    return asi


def build(project_root: Path | None = None, run=subprocess.run) -> None:
    if project_root is None:
        project_root = Path(__file__).resolve().parent.parent
    project_root = Path(project_root).resolve()
    if Path.cwd().resolve() != project_root and run is subprocess.run:
        raise SystemExit("Run scripts/build.py from the project root")

    source_dir = str(project_root / "src")
    if source_dir not in sys.path:
        sys.path.insert(0, source_dir)
    from cdumm import fork_policy

    fork_policy.require_native()
    spec_file = project_root / "cdumm.spec"

    if not spec_file.exists():
        print(f"Spec file not found: {spec_file}")
        sys.exit(1)

    asi = build_runtime_asi(project_root, run=run)

    cmd = [sys.executable, "-m", "PyInstaller", str(spec_file), "--clean"]
    exe = project_root / "dist" / "CDUMM.exe"
    exe.unlink(missing_ok=True)
    print(f"Running: {' '.join(cmd)}")
    result = run(cmd, cwd=str(project_root))
    if result.returncode == 0:
        if run is subprocess.run or exe.exists():
            fork_policy.verify_bundle(exe, asi)
    sys.exit(result.returncode)


if __name__ == "__main__":
    build()
