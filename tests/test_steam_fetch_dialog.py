"""The post-Apply Steam fetch dialog, driven with a fake depot: the plan
it shows, the version picker for a mod that names none, a fetch, and
"Apply again". No Steam sign-in happens here."""
from __future__ import annotations

import zlib
from pathlib import Path

import pytest

pytest.importorskip("pytestqt")

from cdumm.steam_fetch.builds import BuildRow, BuildTable
from tests.steam_fake import CdnServer, FakeDepot, FakeSource

FIX = Path(__file__).parent / "fixtures" / "vanilla113"


class _NoStore:
    @staticmethod
    def available():
        return False

    @staticmethod
    def signed_in_as():
        return None

    @staticmethod
    def load():
        return None


def _need(stated, mod_id=1):
    return {"mod_id": mod_id, "mod_name": f"Mod {mod_id}", "stem": "skill",
            "game_file": "gamedata/skill.pabgb", "reason": "R-NOSOURCE",
            "versions": [], "stated": stated}


@pytest.fixture
def table():
    return BuildTable([BuildRow("1.13.00", "2026-07-04", (1,),
                                {"windows": 4}),
                       BuildRow("1.14.00", "2026-07-10", (2,), {})],
                      3321460, {"windows": 3321461, "macos": 3321462})


def test_the_plan_lists_builds_and_the_picker_fills_it(qtbot, tmp_path,
                                                       table):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    dlg = SteamFetchDialog([_need("Skill tweak for 1.13"),
                            _need("Mystery v5", mod_id=2)], bank=tmp_path,
                           table=table, token_store=_NoStore,
                           source_factory=lambda t: None)
    qtbot.addWidget(dlg)
    text = dlg.plan_text.toPlainText()
    assert "1.13.00" in text and "skill" in text and "Mod 1" in text
    assert "Mod 2" not in text
    assert set(dlg._pickers) == {2}
    cb = dlg._pickers[2]
    assert cb.findData("1.14.00") == -1        # no manifest id: not offered
    cb.setCurrentIndex(cb.findData("1.13.00"))
    assert "Mod 2" in dlg.plan_text.toPlainText()
    assert not dlg.remember.isVisible()


def test_fetch_then_apply_again(qtbot, tmp_path, table):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    skill = tuple(zlib.decompress((FIX / f"skill.{x}.zlib").read_bytes())
                  for x in ("pabgb", "pabgh"))
    cdn = CdnServer()
    try:
        src = FakeSource(cdn, [FakeDepot({"skill": skill}, gid=4)])
        dlg = SteamFetchDialog([_need("Skill tweak for 1.13")],
                               bank=tmp_path, table=table,
                               token_store=_NoStore,
                               source_factory=lambda t: src)
        qtbot.addWidget(dlg)
        dlg.go.click()
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                        timeout=30000)
    finally:
        cdn.close()
    assert "fetched skill" in dlg.done_text.toPlainText()
    assert dlg.apply_again.isVisibleTo(dlg)
    assert (tmp_path / "1.13.00" / "skill.pabgb.zlib").is_file()
    with qtbot.waitSignal(dlg.accepted, timeout=2000):
        dlg.apply_again.click()
