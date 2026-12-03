"""load_policy's docstring matches its code, and the current-state docs
count 135 tables over both write policies (#458, PR #519 review, minor k)."""
from __future__ import annotations

import shutil
from pathlib import Path

from cdumm.engine import format3_206 as F

REPO = Path(__file__).resolve().parents[1]
WRITABLE = REPO / "schemas" / "layouts" / "writable"


def _fresh(monkeypatch, d: Path) -> None:
    monkeypatch.setattr(F, "_policy_dirs", lambda: [d])
    monkeypatch.setattr(F, "_POLICY", [])
    monkeypatch.setattr(F, "_POLICIES", [])


def test_load_policy_never_falls_back_to_another_build(tmp_path, monkeypatch):
    only_2061 = tmp_path / "w"
    only_2061.mkdir()
    shutil.copy(WRITABLE / "2.06.1.json", only_2061 / "2.06.1.json")
    _fresh(monkeypatch, only_2061)
    assert F.load_policy() is None
    assert [p.game for p in F.load_policies()] == ["2.06.1"]
    doc = F.load_policy.__doc__ or ""
    assert "never falls back" in doc and "or newest loaded" not in doc


def test_load_policy_is_the_206_policy(tmp_path, monkeypatch):
    _fresh(monkeypatch, WRITABLE)
    assert F.load_policy().game == "2.06"
    assert len(F.load_policy().tables) == 135


def test_docs_count_135_tables_over_both_policies():
    assert "2.06.1.json" in (F.__doc__ or "")
    assert "135 tables each" in (F.__doc__ or "")
    for rel in ("docs/FORMAT3_OPS.md", "docs/EXTRACT_FIELD_ORDER.md",
                "docs/GAME_DATA_UNLOCK_ROADMAP.md"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "2.06.1.json" in text, rel
        assert "131 pinned" not in text and "131 / 135" not in text, rel
