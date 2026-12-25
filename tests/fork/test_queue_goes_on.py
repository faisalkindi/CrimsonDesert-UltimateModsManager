"""A file that waits in the import queue is imported without another drop.

It waits because a batch goes first that turns out to need no worker, or because it was dropped
while something else ran. Real queue, batch launch, Apply, rescan and batch reimport; the
workers are stand-ins or small Python processes (test_batch_uninstall.py).
"""
import zipfile
from unittest.mock import Mock

import pytest

from cdumm.gui import fluent_window as gui
from cdumm.gui.pages.mods_page import ModsPage
from tests.fork.test_batch_uninstall import _idle, window  # noqa: F401 - the fixture
from tests.fork.test_import_owner import _pack
from tests.fork.test_parked_update import (  # noqa: F401
    _install,
    _json,
    _timers,
    e,
    env,
    up,
)


def _plugin(e, name):  # noqa: F811
    path = e.drops / f"{name}.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"{name}.asi", b"MZ")
    return path


@pytest.fixture
def batch(e):  # noqa: F811
    """Drops files while a worker runs, then lets the queue go on."""
    for name, value in (("_launch_batch_import", gui.CdummWindow._launch_batch_import),
                        ("_store_asi_version", lambda *args: None),
                        ("_warn_asi_build_specific", lambda *args: None),
                        ("_warn_asi_skipped", lambda *args: None)):
        e.monkeypatch.setattr(type(e.win), name, value, raising=False)

    def drop(*paths):
        e.win._active_worker = object()
        for path in paths:
            e.win._queue_import(path)
        e.win._active_worker = None
        e.win._process_next_import()
        _timers()
    return drop


@pytest.mark.parametrize("kind", ["installed already", "plugins"])
def test_pack_behind_a_batch_without_a_worker(e, batch, kind):  # noqa: F811
    """The pack asks something, so the two others go first, as a batch."""
    if kind == "plugins":
        first = [_plugin(e, "Quick"), _plugin(e, "Slow")]
    else:
        first = [_json(e, name, version="1") for name in ("Blue Sky", "Red Hat")]
        for i, name in enumerate(("Blue Sky", "Red Hat")):
            _install(e, name, i + 1, 1)
    batch(*first, _pack(e, "Cat A", "Cat B"))
    installed = sorted(path.name for path in (e.win._game_dir / "bin64").glob("*.asi"))
    assert installed == (["Quick.asi", "Slow.asi"] if kind == "plugins" else [])
    assert e.win._import_queue == [] and len(up._FakeProc.instances) == 2
    assert up._YesBox.titles == [] and e.win.shown == []


@pytest.mark.parametrize("kind", ["installed already", "plugins"])
def test_error_behind_a_batch_without_a_worker(e, batch, kind):  # noqa: F811
    """What went wrong before is shown as soon as the queue is empty."""
    if kind == "plugins":
        first = [_plugin(e, "Quick"), _plugin(e, "Slow")]
    else:
        first = [_json(e, name, version="1") for name in ("Blue Sky", "Red Hat")]
        for i, name in enumerate(("Blue Sky", "Red Hat")):
            _install(e, name, i + 1, 1)
    e.win._import_errors = ["Old Mod.zip: bad"]
    batch(*first)
    assert up._FakeProc.instances == [] and e.win.shown == ["Old Mod.zip: bad"]


@pytest.mark.parametrize("how", ["success", "error", "crash"])
@pytest.mark.parametrize("what", ["apply", "rescan", "batch reimport"])
def test_file_dropped_meanwhile(window, tmp_path, monkeypatch, qtbot, what, how):  # noqa: F811
    started, cls = [], type(window)
    for name, value in (("_on_refresh_snapshot", gui.CdummWindow._on_refresh_snapshot),
                        ("_ctx_batch_reimport", ModsPage._ctx_batch_reimport),
                        ("_queue_import", gui.CdummWindow._queue_import),
                        ("_process_next_import", gui.CdummWindow._process_next_import),
                        ("_import_with_prechecks", lambda self, path: started.append(path))):
        monkeypatch.setattr(cls, name, value, raising=False)
    window._on_snapshot_finished = Mock()
    window._snapshot_in_progress, window._deltas_dir = False, tmp_path / "deltas"
    window.how = how
    if what == "apply":
        window._on_apply()
    elif what == "rescan":
        window._vanilla_dir = None
        window._on_refresh_snapshot(skip_verify_prompt=True)
    else:
        source = tmp_path / "mod 1.zip"
        source.write_bytes(b"sample")
        window._db.connection.execute("UPDATE mods SET source_path = ? WHERE id = 1", (str(source),))
        window._db.connection.commit()
        window._ctx_batch_reimport([1], skip_confirm=True)
    assert window._active_worker is not None
    late = tmp_path / "Late.zip"
    window._queue_import(late)
    assert started == [] and window._import_queue == [late]
    _idle(window, qtbot)
    qtbot.waitUntil(lambda: started == [late], timeout=3000)
    assert window._import_queue == []
