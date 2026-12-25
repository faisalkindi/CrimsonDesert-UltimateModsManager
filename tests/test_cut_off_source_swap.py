"""``_move_source_copy_in`` swaps ``sources/<id>`` with two renames. When
CDUMM is cut off between them there is no ``sources/<id>``, and the next
start used to delete both the old folder and the new copy as orphans."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from cdumm.engine.import_handler import _move_source_copy_in
from cdumm.engine.mod_manager import ModManager
from cdumm.storage.database import Database


class _CutOff(BaseException):
    """CDUMM ends here."""


@pytest.fixture
def mods(tmp_path):
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority) "
        "VALUES (5, 'Mod', 'paz', 1, 1)")
    db.connection.commit()
    sources = tmp_path / "sources"
    for name, text in (("5", "old"), (".5-ab_12cd3", "new")):
        (sources / name).mkdir(parents=True)
        (sources / name / "f.txt").write_text(text, encoding="utf-8")
    yield db, ModManager(db, tmp_path / "deltas"), sources
    db.close()


def _swap(monkeypatch, sources: Path, error: BaseException,
          fails=lambda a, b: b.name == "5") -> OSError | None:
    """Run the swap while a rename that ``fails`` raises ``error``."""
    real = os.replace

    def replace(a, b):
        if fails(Path(a), Path(b)):
            raise error
        real(a, b)
    with monkeypatch.context() as m:
        m.setattr(os, "replace", replace)
        return _move_source_copy_in(sources / "5", sources / ".5-ab_12cd3")


def _cut_off(monkeypatch, sources: Path) -> None:
    with pytest.raises(_CutOff):
        _swap(monkeypatch, sources, _CutOff())
    assert not (sources / "5").exists()
    assert len(list(sources.iterdir())) == 2


def _stored(sources: Path) -> dict[str, str]:
    return {p.name: (p / "f.txt").read_text(encoding="utf-8")
            for p in sources.iterdir()}


def test_the_next_start_puts_the_new_copy_in(mods, monkeypatch):
    _db, mm, sources = mods
    _cut_off(monkeypatch, sources)

    mm.cleanup_orphaned_deltas()

    assert _stored(sources) == {"5": "new"}


def test_the_old_folder_goes_back_when_the_new_copy_is_gone(mods, monkeypatch):
    _db, mm, sources = mods
    _cut_off(monkeypatch, sources)
    (sources / ".5-ab_12cd3" / "f.txt").unlink()
    (sources / ".5-ab_12cd3").rmdir()

    mm.cleanup_orphaned_deltas()

    assert _stored(sources) == {"5": "old"}


def test_folders_that_cannot_be_moved_wait_for_the_next_start(
        mods, monkeypatch):
    """The mod waits with them: switched off and without deltas, it is
    otherwise taken for a failed import, as it has no sources/<id>."""
    db, mm, sources = mods
    db.connection.execute("UPDATE mods SET enabled = 0")
    db.connection.commit()
    _cut_off(monkeypatch, sources)
    left = _stored(sources)

    def held_open(a, b):
        raise PermissionError(13, "in use", str(a))
    with monkeypatch.context() as m:
        m.setattr(os, "replace", held_open)
        mm.cleanup_orphaned_deltas()
    assert _stored(sources) == left
    assert db.connection.execute("SELECT id FROM mods").fetchall() == [(5,)]

    mm.cleanup_orphaned_deltas()
    assert _stored(sources) == {"5": "new"}


def test_a_removed_mods_leftovers_are_still_deleted(mods, monkeypatch):
    db, mm, sources = mods
    _cut_off(monkeypatch, sources)
    db.connection.execute("DELETE FROM mods")
    db.connection.commit()

    mm.cleanup_orphaned_deltas()

    assert _stored(sources) == {}


def test_a_swap_that_can_neither_finish_nor_go_back_keeps_both(
        mods, monkeypatch):
    """The other way to end up without sources/<id>: the second rename
    fails, and so does putting the old folder back."""
    _db, mm, sources = mods
    error = PermissionError(13, "in use")
    assert _swap(monkeypatch, sources, error) is error
    assert sorted(_stored(sources).values()) == ["new", "old"]

    mm.cleanup_orphaned_deltas()

    assert _stored(sources) == {"5": "new"}


def test_a_second_update_that_cannot_go_in_either_wins(mods, monkeypatch):
    """The database names the second one's version. The next start used to
    put the first one's files in, and the second one's were deleted."""
    _db, mm, sources = mods
    error = PermissionError(13, "in use")
    assert _swap(monkeypatch, sources, error) is error
    (sources / ".5-ab_12cd3").rename(sources / "first")
    newest = sources / ".5-ab_12cd3"
    newest.mkdir()
    (newest / "f.txt").write_text("newest", encoding="utf-8")
    (sources / ".5-ab_12cd3-5-old").rename(sources / ".5-first123-5-old")
    (sources / "first").rename(sources / ".5-first123")
    assert _swap(monkeypatch, sources, error) is error
    assert not (sources / "5").exists()

    mm.cleanup_orphaned_deltas()

    assert _stored(sources) == {"5": "newest"}


def test_a_swap_that_goes_back_leaves_only_the_old_folder(mods, monkeypatch):
    _db, _mm, sources = mods
    error = PermissionError(13, "in use")
    assert _swap(monkeypatch, sources, error,
                 lambda a, b: a.name == ".5-ab_12cd3") is error
    assert _stored(sources) == {"5": "old"}
