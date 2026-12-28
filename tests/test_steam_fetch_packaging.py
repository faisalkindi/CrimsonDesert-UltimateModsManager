"""The Steam fetch imports its libraries only when it needs them, so a build
without them would hide the QR code and "Stay signed in" and say nothing."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _strings(spec: str) -> set[str]:
    lines = (ROOT / spec).read_text(encoding="utf-8").splitlines()
    code = "\n".join(x for x in lines if not x.lstrip().startswith("#"))
    return set(re.findall(r"'([\w.]+)'", code))


def test_the_project_asks_for_them():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(
        encoding="utf-8"))["project"]["dependencies"]
    names = {re.match(r"[\w-]+", d).group() for d in deps}
    assert {"segno", "keyring", "zstandard"} <= names


@pytest.mark.parametrize("spec, backend", [
    ("cdumm.spec", "keyring.backends.Windows"),
    ("cdumm-macos.spec", "keyring.backends.macOS")])
def test_the_builds_carry_them(spec, backend):
    assert {"segno", "keyring", "keyring.backends.fail", backend,
            "compression.zstd"} <= _strings(spec)


def test_the_qr_code_is_drawn(qtbot):
    from cdumm.gui.steam_fetch_dialog import _qr_image
    img = _qr_image("https://s.team/q/1/1234567890")
    assert img is not None and not img.isNull()


def test_zstd_is_there():
    from cdumm.steam_fetch.depot import have_zstd
    assert have_zstd()


def test_tests_never_reach_the_credential_store():
    from cdumm.steam_fetch.session import TokenStore
    assert not TokenStore.available()
