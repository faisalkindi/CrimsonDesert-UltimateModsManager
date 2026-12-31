"""The Windows exe names itself: product, publisher and version."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

import cdumm

SPEC = Path(__file__).parent.parent / "cdumm.spec"


def test_the_spec_gives_the_exe_its_version_details():
    assert "version=_version_info()," in SPEC.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="only a Windows exe has them")
def test_the_details_hold_the_programs_version(monkeypatch):
    pytest.importorskip("PyInstaller")
    text = SPEC.read_text(encoding="utf-8")
    func = re.search(r"^def _version_info\(\):.*?(?=^\S)", text,
                     re.DOTALL | re.MULTILINE).group(0)
    monkeypatch.chdir(SPEC.parent)
    space: dict = {"os": os}
    exec(func, space)  # noqa: S102
    info = space["_version_info"]()
    said = {s.name: s.val for s in info.kids[0].kids[0].kids}
    assert said["ProductName"] == "CDUMM"
    assert said["FileVersion"] == said["ProductVersion"] == cdumm.__version__
    assert info.toRaw()
