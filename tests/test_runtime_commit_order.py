"""The runtime Apply's commit is ordered, not atomic (#458, PR #519 review,
minor i): served files are replaced in place before manifest.tsv is renamed,
so a failure in between leaves the old manifest naming changed files. The
comments used to claim the old manifest and its files stay intact; this test
pins what really happens, and that the mismatch is reported."""
from __future__ import annotations

import inspect

import pytest

from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import _make_signed_game


def _entry(body: bytes) -> ra.PlannedRuntimeEntry:
    return ra.PlannedRuntimeEntry(
        game_path="ui/hud/config.xml", pamt_dir="0008",
        entry_path="ui/config.xml", body=body, mods=["m"])


def test_failure_before_the_manifest_rename_is_reported(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=True)
    game = env["game"]
    ra.apply_runtime_entries(game, [_entry(b"<first/>")])
    old_manifest = ra.manifest_path(game).read_bytes()
    assert ra.post_apply_issues(game) == []

    real = ra._write_durable

    def fail_on_manifest(path, data):
        if path.name == ra.MANIFEST_NAME:
            raise OSError("disk full")
        return real(path, data)

    monkeypatch.setattr(ra, "_write_durable", fail_on_manifest)
    with pytest.raises(OSError, match="disk full"):
        ra.apply_runtime_entries(game, [_entry(b"<second!/>")])
    monkeypatch.undo()

    # The previous manifest is still in place, but its served file isn't.
    assert ra.manifest_path(game).read_bytes() == old_manifest
    served = ra.files_dir(game) / "ui" / "hud" / "config.xml"
    assert served.read_bytes() == b"<second!/>"
    issues = ra.post_apply_issues(game)
    assert any("ui/hud/config.xml" in d for _t, d in issues), issues

    # The next Apply puts it right.
    ra.apply_runtime_entries(game, [_entry(b"<second!/>")])
    assert ra.post_apply_issues(game) == []


def test_the_comments_no_longer_claim_an_atomic_commit():
    src = inspect.getsource(ra)
    assert "leaves the previous manifest.tsv (and its files) intact" not in src
    assert "* Atomic commit:" not in src
    assert "Ordered commit, not an atomic one" in (ra.__doc__ or "")
