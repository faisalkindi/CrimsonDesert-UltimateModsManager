"""A real Steam fetch, signed in by a person. OFF by default.

Run only on purpose, with your own Steam account (one that owns
Crimson Desert)::

    CDUMM_STEAM_REAL_TEST=1  CDUMM_STEAM_REAL_TEST_DIR=<empty folder>
    pytest tests/test_steam_fetch_real.py -s

The sign-in dialog opens; you sign in yourself (CDUMM's own dialog:
the test never sees, asks for or stores a password, token or code).
Leave "Stay signed in" unticked: the token is revoked at the end. The
test then fetches three tables and checks them against bytes CDUMM
already holds (oracles):

* game 2.01.00 iteminfo, Windows depot: ``fixtures/vanilla_b25116796``;
* game 2.06.00 regioninfo, Windows depot: ``fixtures/vanilla_b26949954``
  and the 2.06 write policy's SHA-256 pin;
* game 1.18.02 iteminfo, macOS depot (no Windows manifest id is known):
  ``fixtures/vanilla_b24773079``.

Everything is written under ``CDUMM_STEAM_REAL_TEST_DIR`` (a pytest
temporary folder when unset); nothing goes to the game folder.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import zlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("CDUMM_STEAM_REAL_TEST") != "1",
    reason="real Steam sign-in: set CDUMM_STEAM_REAL_TEST=1 to run")

FIX = Path(__file__).parent / "fixtures"
CASES = [("2.01.00", "iteminfo", "vanilla_b25116796", "windows"),
         ("2.06.00", "regioninfo", "vanilla_b26949954", "windows"),
         ("1.18.02", "iteminfo", "vanilla_b24773079", "macos")]


def _fixture(folder: str, stem: str) -> tuple[bytes, bytes]:
    d = FIX / folder
    return tuple(zlib.decompress((d / f"{stem}.{x}.zlib").read_bytes())
                 for x in ("pabgb", "pabgh"))


def test_a_real_fetch_matches_the_held_bytes(qtbot, tmp_path, caplog):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    from cdumm.steam_fetch.session import TokenStore
    bank = Path(os.environ.get("CDUMM_STEAM_REAL_TEST_DIR") or tmp_path)
    bank.mkdir(parents=True, exist_ok=True)
    game = os.environ.get("CDUMM_GAME_DIR")
    if game:
        assert Path(game).resolve() not in bank.resolve().parents
    needs = [{"mod_id": i, "mod_name": f"real test {v} {stem}",
              "stem": stem, "game_file": f"gamedata/{stem}.pabgb",
              "reason": "R-UNHELD", "versions": [v], "stated": ""}
             for i, (v, stem, _f, _o) in enumerate(CASES)]
    caplog.set_level(logging.DEBUG)

    class _NoKeep(TokenStore):
        @classmethod
        def available(cls):
            return False                # never keep a token from a test

        @classmethod
        def load(cls):
            return None

        @classmethod
        def signed_in_as(cls):
            return None

    dlg = SteamFetchDialog(needs, bank=bank, token_store=_NoKeep)
    qtbot.addWidget(dlg)
    dlg.exec()                          # you sign in and fetch, then close
    got = {r.row.version: r for r in dlg.results}
    report = {}
    for v, stem, folder, os_name in CASES:
        r = got.get(v)
        assert r is not None and r.ok, (r.summary() if r else f"{v}: none")
        assert r.os_name == os_name, r.summary()
        d = bank / r.row.folder
        body = zlib.decompress((d / f"{stem}.pabgb.zlib").read_bytes())
        header = zlib.decompress((d / f"{stem}.pabgh.zlib").read_bytes())
        want = _fixture(folder, stem)
        report[f"{v} {stem}"] = {
            "os": r.os_name, "bytes": r.downloaded,
            "chunks": dict(r.chunk_kinds),
            "pabgb_sha256": hashlib.sha256(body).hexdigest(),
            "matches_fixture": (body, header) == want,
            "provenance": json.loads((d / "provenance.json").read_text(
                encoding="utf-8"))["builds"][os_name]}
        assert (body, header) == want, f"{v} {stem} differs from {folder}"
    (bank / "real-test-report.json").write_text(
        json.dumps(report, indent=1), encoding="utf-8")
    # Steam confirmed the sign-out over the fetch's own connection. Look on
    # the account's device list too: only you can see it
    outs = [r.getMessage() for r in caplog.records
            if "sign-out" in r.getMessage()]
    assert outs == ["Steam sign-out, the fetch's connection: OK"], outs
    # no token-shaped string reached a log
    assert not re.search(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.",
                         caplog.text)
