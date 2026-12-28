"""CDUMM starts even when Windows' WMI service hangs."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="only Windows has WMI")

#: a WMI that is asked never answers
_START = """
import sys
class Hangs:
    def exec_query(self, _q):
        print("ASKED", flush=True)
        import time
        time.sleep(600)
sys.modules["_wmi"] = Hangs()
"""


def _run(code: str, tmp_path: Path) -> str:
    env = os.environ | {
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "LOCALAPPDATA": str(tmp_path), "APPDATA": str(tmp_path),
        "QT_QPA_PLATFORM": "offscreen"}
    return subprocess.run(
        [sys.executable, "-c", _START + code], env=env, timeout=60,
        capture_output=True, text=True, check=True).stdout


def test_the_start_never_asks_wmi(tmp_path):
    out = _run("import cdumm.main, qfluentwidgets, platform\n"
               "platform.uname(); print('STARTED')", tmp_path)
    assert "STARTED" in out and "ASKED" not in out


def test_the_version_and_the_processor_are_the_real_ones(tmp_path):
    out = _run("import cdumm.main, platform\n"
               "print(platform.version(), platform.release(), "
               "platform.machine(), platform.platform(), sep='|')", tmp_path)
    version, release, machine, whole = \
        out.strip().splitlines()[-1].split("|")
    import winreg
    with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        real = [winreg.QueryValueEx(key, name)[0] for name in (
            "CurrentMajorVersionNumber", "CurrentMinorVersionNumber",
            "CurrentBuildNumber")]
    assert version == ".".join(map(str, real))
    assert release and release != "0"
    assert machine and machine in (
        os.environ.get("PROCESSOR_ARCHITEW6432"),
        os.environ.get("PROCESSOR_ARCHITECTURE"))
    assert whole.startswith(f"Windows-{release}-{version}")


@pytest.mark.parametrize(("said", "file", "right"), [
    ((10, 0, 26200), (10, 0, 26100), "10.0.26200"),     # an update moved it on
    ((6, 2, 9200), (10, 0, 26100), "10.0.26100"),       # compatibility mode
    ((10, 0, 19045), None, "10.0.19045"),
])
def test_the_higher_version_is_the_real_one(monkeypatch, said, file, right):
    import platform

    from cdumm.platform import dont_wait_for_wmi

    class Version(tuple):
        platform_version = file
        product_type = 1
        service_pack_major = service_pack_minor = 0
    monkeypatch.setattr(sys, "getwindowsversion", lambda: Version(said))
    monkeypatch.setattr(platform, "_wmi_query", None, raising=False)
    dont_wait_for_wmi()
    assert next(iter(platform._wmi_query("OS", "Version"))) == right
