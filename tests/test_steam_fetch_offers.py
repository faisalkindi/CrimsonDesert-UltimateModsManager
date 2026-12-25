"""When the Steam fetch window opens by itself, and the buttons that open
it later.

Once per mod and table: the window has shown them. The mods go through a
real import and Apply on a made-up game that holds the committed 2.07
``regioninfo`` table; ``Win`` runs the main window's own methods. Nothing
is fetched and no Steam sign-in happens here.
"""
from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QWidget

from cdumm import i18n
from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import format3_apply as fa
from cdumm.engine.import_handler import import_from_json_patch
from cdumm.engine.mod_manager import ModManager
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.gui import fluent_window as FW
from cdumm.gui import steam_fetch_dialog as D
from cdumm.gui.components.mod_card import ModCard
from cdumm.gui.pages.mods_page import ModsPage
from cdumm.steam_fetch import bank, offers
from tests import test_import_context_without_worker as ctx
from tests.test_bytepatch_fetch_need import GF, _pair
from tests.test_import_keeps_every_part import Bench, _byte_patch, _f3

LANGS = sorted(p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json"))


def _patch(title: str, n: int = 4) -> str:
    """A byte patch whose original bytes are in no version of the table."""
    return json.dumps({
        "modinfo": {"title": title, "version": "1.0"},
        "patches": [{"game_file": GF, "changes": [
            {"offset": 100 + 64 * i, "original": f"fe{i:02x}dcba98765432",
             "patched": f"fe{i:02x}dcba98765433"} for i in range(n)]}]})


def _need(mod_id: int, stem: str = "skill", stated: str = "for game 1.04"):
    return {"mod_id": mod_id, "mod_name": f"Mod {mod_id}", "stem": stem,
            "game_file": f"gamedata/{stem}.pabgb", "reason": "R-NOSOURCE",
            "versions": [], "stated": stated, "installed": "2.07.03"}


class Old(Bench):
    """The bench with ``regioninfo`` in the game, and Apply."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        body, header = _pair("vanilla_b26949954")
        d = self.game.dir / "0011"
        d.mkdir()
        paz, pamt, _ = build_overlay([
            (data, {"entry_path": f"gamedata/regioninfo.{x}",
                    "pamt_dir": "0011", "compression_type": 0})
            for x, data in (("pabgb", body), ("pabgh", header))],
            game_dir=None)
        (d / "0.paz").write_bytes(paz)
        (d / "0.pamt").write_bytes(pamt)

    def mod(self, title: str, mod_id: int | None = None) -> int:
        self.n += 1
        f = self.tmp / f"drop{self.n}" / f"{title}.json"
        f.parent.mkdir()
        f.write_text(_patch(title), encoding="utf-8")
        r = import_from_json_patch(
            f, self.game.dir, self.db, SnapshotManager(self.db),
            self.game.cdmods / "deltas", existing_mod_id=mod_id)
        assert r.error is None, r.error
        self.db.connection.execute(
            "UPDATE mods SET enabled = 1 WHERE id = ?", (r.mod_id,))
        self.db.connection.commit()
        return r.mod_id

    def apply(self) -> list[dict]:
        """The messages the window gets from an Apply."""
        from cdumm.engine.apply_engine import ApplyWorker
        msgs = []
        w = ApplyWorker(self.game.dir, self.game.cdmods / "vanilla",
                        self.game.db_path)
        w.warning.connect(lambda m: msgs.append(
            {"type": "warning", "msg": m}))
        w.fetch_needs.connect(lambda n: msgs.append(
            {"type": "fetch_needs", "needs": json.loads(json.dumps(n))}))
        w.run()
        return msgs


@pytest.fixture
def old(tmp_path, monkeypatch):
    b = Old(tmp_path, monkeypatch)
    monkeypatch.setattr(bank, "default_bank_dir", lambda: tmp_path / "bank")
    yield b
    b.db.close()


class Win(QWidget):
    """The main window as far as Apply's end and the fetch buttons go."""

    _add_fetch_button = FW.CdummWindow._add_fetch_button
    _fetch_needs_of = FW.CdummWindow._fetch_needs_of
    _on_fetch_old_data = FW.CdummWindow._on_fetch_old_data
    _after_fetch_window = FW.CdummWindow._after_fetch_window

    def __init__(self, db, tmp_path):
        super().__init__()
        self.resize(1100, 700)
        self._db = db
        self._game_dir = tmp_path
        self._active_worker = None
        self._startup_context = {}
        self._pending_removals = []
        self._applied_state = {}
        self.applied = 0
        self.page = ModsPage(self)
        self.page._mod_manager = ModManager(db, tmp_path / "deltas")
        self.page._db = db
        self.page.fetch_requested.connect(
            lambda mod_id: self._on_fetch_old_data([mod_id]))
        self._refresh_all()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return MagicMock()

    def _refresh_all(self):
        self.page._build_mod_cards()

    def _on_apply(self):
        self.applied += 1

    def end_of_apply(self, msgs) -> None:
        """What the window does when its Apply worker is done."""
        done = []
        self.__dict__["_run_qprocess"] = lambda _a, _t, fn: done.append(fn)
        FW.CdummWindow._on_apply(self)
        done[0](msgs)
        QTest.qWait(50)                   # the offer comes on a timer

    def cards(self) -> dict[int, QPushButton]:
        """The fetch button of each card that has one."""
        return {c.mod_id: b for c in self.page._mod_cards
                if (b := c.findChild(QPushButton, "fetchOldDataButton"))}

    def bar_button(self) -> QPushButton:
        return self.findChildren(QPushButton, "fetchOldDataBarButton")[-1]


@pytest.fixture
def windows(monkeypatch):
    """Every fetch window that opened. Each is closed as ``windows.how``
    says, "Not now" unless a test changes it."""
    class Shown(list):
        how = staticmethod(lambda dlg: dlg.not_now.click())

        def took(self) -> list[list[tuple[int, str]]]:
            """The mods and tables of each window, and forget them."""
            got = [sorted((n.mod_id, n.stem) for n in d.needs) for d in self]
            self.clear()
            return got
    shown = Shown()
    real = D.SteamFetchDialog.exec

    def run(dlg):
        shown.append(dlg)
        QTimer.singleShot(0, lambda: shown.how(dlg))
        return real(dlg)
    monkeypatch.setattr(D.SteamFetchDialog, "exec", run)
    monkeypatch.setattr("cdumm.engine.version_detector.detect_game_version",
                        lambda _d: None)
    monkeypatch.setattr(
        "cdumm.engine.version_detector.stamp_enabled_mods_as_current",
        lambda *_a: None)
    return shown


@pytest.fixture
def win(qtbot, old, tmp_path):
    w = Win(old.db, tmp_path)
    qtbot.addWidget(w)
    return w


@pytest.mark.parametrize("how", [
    lambda d: d.not_now.click(),
    lambda d: d.close(),                                      # the X
    lambda d: QTest.keyClick(d, Qt.Key.Key_Escape),
], ids=["not now", "X", "Esc"])
def test_it_opens_by_itself_only_once_also_after_a_restart(
        qtbot, old, win, windows, tmp_path, how):
    windows.how = how
    a = old.mod("Region Tweak for game 1.04")
    msgs = old.apply()
    assert any(fa.FETCH_HINT in m.get("msg", "") for m in msgs)
    win.end_of_apply(msgs)
    assert windows.took() == [[(a, "regioninfo")]]
    win.end_of_apply(old.apply())
    assert windows.took() == []

    old.db.close()                                            # a restart
    old.db.initialize()
    again = Win(old.db, tmp_path)
    qtbot.addWidget(again)
    assert set(again.cards()) == {a}
    again.end_of_apply(old.apply())
    assert windows.took() == []


def test_a_new_mod_is_offered_without_the_old_one(old, win, windows):
    a = old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    b = old.mod("Other Region Tweak for game 1.04")
    windows.clear()
    msgs = old.apply()
    assert {n["mod_id"] for m in msgs for n in m.get("needs", ())} == {a, b}
    win.end_of_apply(msgs)
    assert windows.took() == [[(b, "regioninfo")]]
    assert set(win.cards()) == {a, b}


def test_a_new_table_of_the_same_mod_is_offered_alone(old, win, windows):
    a = old.mod("Region Tweak for game 1.04")
    msgs = old.apply()
    win.end_of_apply(msgs)
    windows.clear()
    both = [*msgs, {"type": "fetch_needs", "needs": [_need(a)]}]
    win.end_of_apply(both)
    assert windows.took() == [[(a, "skill")]]
    win.end_of_apply(both)
    assert windows.took() == []


def test_a_mod_updated_in_place_stays_answered_a_removed_one_is_forgotten(
        old, win, windows):
    a = old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    windows.clear()
    assert old.mod("Region Tweak for game 1.04", mod_id=a) == a
    win._refresh_all()
    assert win.cards() == {}        # what Apply said was about the old files
    win.end_of_apply(old.apply())
    assert windows.took() == [] and set(win.cards()) == {a}

    old.mm.remove_mod(a)
    assert old.db.connection.execute(
        "SELECT COUNT(*) FROM steam_fetch_offers").fetchone() == (0,)
    b = old.mod("Region Tweak for game 1.04")
    assert b != a
    win.end_of_apply(old.apply())
    assert windows.took() == [[(b, "regioninfo")]]


@pytest.fixture
def dropper(old, monkeypatch):
    """Drops a file on the window: its real pre-checks and the real end of
    the import worker. "Update Mod?" is answered with yes."""
    def drop(title: str, in_process: bool) -> int:
        f = old.tmp / f"again{old.n}" / f"{title}.json"
        f.parent.mkdir()
        f.write_text(_patch(title), encoding="utf-8")
        with monkeypatch.context() as m:
            m.setattr(FW, "MessageBox", ctx._YesBox)
            m.setattr(FW, "InfoBar", ctx._InfoBar)
            m.setattr(FW, "QTimer", ctx._FakeTimer)
            m.setattr(ctx.QtCore, "QProcess", ctx._FakeProc)
            m.setattr(ctx.QtCore, "QTimer", ctx._FakeTimer)
            m.setattr(FW, "worker_command", lambda a: ("fake", list(a)))
            ctx._YesBox.titles.clear()
            w = ctx._Win(old.game.dir, old.game.cdmods, old.db, old.mm)
            w._import_with_prechecks(f)
            assert ctx._YesBox.titles == ["Update Mod?"]
            parked = w._pending_update_remove_mid
            new = old.mod(title)
            if in_process:              # as after a variant pack's import
                w = ctx._Win(old.game.dir, old.game.cdmods, old.db, old.mm)
                w._pending_update_remove_mid = parked
                FW._settle_parked_update(w, new)
            else:
                ctx._FakeProc.instances[-1].worker_done(
                    {"type": "done", "name": title, "mod_id": new})
        assert [i for (i,) in old.db.connection.execute(
            "SELECT id FROM mods")] == [new] != [parked]
        return new
    return drop


@pytest.mark.parametrize("in_process", [False, True],
                         ids=["worker", "in process"])
def test_update_mod_keeps_the_answer(old, win, windows, dropper, in_process):
    """The update is a new row, the old one is removed."""
    old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    assert len(windows.took()) == 1
    for _ in range(2):                              # and the update after it
        b = dropper("Region Tweak for game 1.04", in_process)
        win._refresh_all()
        assert win.cards() == {}
        win.end_of_apply(old.apply())
        assert windows.took() == [] and set(win.cards()) == {b}


def test_update_mod_before_it_was_offered(old, win, windows, dropper):
    old.mod("Region Tweak for game 1.04")
    old.apply()
    b = dropper("Region Tweak for game 1.04", False)
    win.end_of_apply(old.apply())
    assert windows.took() == [[(b, "regioninfo")]]


@pytest.mark.parametrize("files", [
    {"ui/thing.xml.patch": '<xml-patch><add at="/a"><b/></add></xml-patch>'},
    {"x.field.json": _f3("Region Tweak")},
    {"x.json": _byte_patch("Region Tweak")},
], ids=["xml patch", "field.json", "byte patch that fits"])
def test_no_button_after_an_update_to_other_files(old, win, windows, files):
    a = old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    assert set(win.cards()) == {a}
    r = old.drop(files, name="Region Tweak", mod_id=a)
    assert r.error is None and r.mod_id == a
    win._refresh_all()
    assert win.cards() == {}


def test_the_cards_button_opens_it_for_that_mod_whatever_was_answered(
        old, win, windows):
    a = old.mod("Region Tweak for game 1.04")
    b = old.mod("Other Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    windows.clear()
    for _ in range(2):
        win.cards()[a].click()
        assert windows.took() == [[(a, "regioninfo")]]
    assert "regioninfo" in win.cards()[b].toolTip()
    assert win.applied == 0
    windows.how = lambda d: d.accept()                  # "Apply again"
    win.cards()[a].click()
    assert win.applied == 1


def test_the_button_beside_the_refusal(old, win, windows, monkeypatch):
    """It opens the window for the refused mods, and is there only while
    something can still be fetched."""
    a = old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    windows.clear()
    btn = win.bar_button()
    assert btn.isVisibleTo(win) and btn.text() == "Fetch old game data"
    btn.click()
    assert windows.took() == [[(a, "regioninfo")]]
    assert btn.isVisibleTo(win) and set(win.cards()) == {a}

    # the window fetched the last version there was
    def fetched(dlg):
        monkeypatch.setattr(bank.Settled, "__call__", lambda *_a: True)
        dlg.close()
    windows.how = fetched
    btn.click()
    assert not btn.isVisibleTo(win) and win.cards() == {}


def test_no_button_while_an_apply_runs(old, win, windows, monkeypatch):
    a = old.mod("Region Tweak for game 1.04")
    win.end_of_apply(old.apply())
    windows.clear()
    monkeypatch.setattr(FW, "InfoBar", MagicMock())
    win._active_worker = object()
    win.cards()[a].click()
    assert windows.took() == [] and FW.InfoBar.warning.called


def test_the_button_goes_when_apply_no_longer_refuses(old, win):
    a, b = old.mod("A for game 1.04"), old.mod("B for game 1.04")
    old.apply()
    win._refresh_all()
    assert set(win.cards()) == {a, b}
    conn = old.db.connection
    conn.execute("UPDATE mods SET enabled = 0 WHERE id = ?", (b,))
    conn.commit()
    offers.record_apply(conn, [], {a})          # an Apply without b
    win._refresh_all()
    assert set(win.cards()) == {b}


@pytest.mark.parametrize("lang", LANGS)
def test_the_new_texts_are_in_every_language(qtbot, monkeypatch, lang):
    texts, en = i18n._load_file(lang), i18n._load_file("en")
    monkeypatch.setattr(i18n, "_current_lang", lang)
    monkeypatch.setattr(i18n, "_strings", texts)
    monkeypatch.setattr(i18n, "_fallback", en)
    i18n._said_templates.cache_clear()
    name = texts["mod_card.fetch_old_data"]
    for key in ("tooltip.fetch_old_data", "steam_fetch.intro",
                "steam_fetch.may_not_help", "steam_fetch.later",
                "said.bp_fetch_hint"):
        assert texts[key] and (lang == "en" or texts[key] != en[key]), key
    assert name in D._later_text()
    said = i18n.localize(
        f"Byte-patch mod 'M': 0 of 4 change(s) to {GF} applied as field "
        "edits on game 2.07.03; the rest were refused. no version matches; "
        + fa.FETCH_HINT)
    assert texts["said.bp_fetch_hint"] in said
    card = ModCard(mod_id=1, order=1, name="M", author="", version="1",
                   status="active", file_count=1, fetch_tables=["skill"])
    qtbot.addWidget(card)
    btn = card.findChild(QPushButton, "fetchOldDataButton")
    assert btn.text() == name and "skill" in btn.toolTip()
