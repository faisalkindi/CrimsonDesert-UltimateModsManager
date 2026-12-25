"""A mod's stored folder survives crashes, open files and a full disk, over several starts.

Beside sources/<id> a swap uses .<id>-xxxxxxxx (what is to become the folder),
.<id>-xxxxxxxx-old (the stored folder, moved aside) and, when that can't be moved back,
.<id>-xxxxxxxx-copy.
"""
import errno
import os
from pathlib import Path

import pytest

from cdumm import fork_archive as archive
from tests.fork.test_import_archives import _rescue_source, _stored_folder, _tree


class Library:
    """One library over several starts. After add() only the app itself changes its rows."""

    def __init__(self, root):
        self.root, self.sources = root, root / "sources"
        self.live = self.sources / "5"
        self.sources.mkdir()

    def _with(self, use):
        from cdumm.storage.database import Database

        db = Database(self.root / "library.db")
        db.initialize()
        try:
            return use(db)
        finally:
            db.close()

    def add(self, mid=5, **columns):
        """By default a mod the clean-up only keeps because of its stored folder."""
        columns = {"id": mid, "name": f"mod {mid}", "mod_type": "paz", "enabled": 0,
                   "source_path": str(self.live), **columns}

        def insert(db):
            db.connection.execute(
                f"INSERT INTO mods ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                tuple(columns.values()))
            db.connection.commit()
        self._with(insert)

    def rows(self):
        return self._with(lambda db: {row[0]: row[1:] for row in db.connection.execute(
            "SELECT id, configurable, source_path FROM mods")})

    def clean_up(self):
        from cdumm.engine.mod_manager import ModManager

        self._with(lambda db: ModManager(db, self.root / "deltas").cleanup_orphaned_deltas())

    def scan(self):
        from cdumm.engine.configurable_scanner import scan_configurable_mods

        return self._with(lambda db: scan_configurable_mods(db, self.sources))

    def start(self):
        """What the window does with the library, in its order."""
        self.clean_up()
        return self.scan()

    def beside(self):
        """The folders next to the stored one, without the random part of their names."""
        return {p.name[len(".5-xxxxxxxx"):]: p for p in self.sources.iterdir() if p.name != "5"}


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "_WAITS", (0, 0))
    return Library(tmp_path)


@pytest.fixture
def other_program():
    """Opens files the way another program does; Windows then moves no folder above them."""
    import _winapi

    handles = []

    def hold(path, *, readable=True):
        handles.append(_winapi.CreateFile(str(path), _winapi.GENERIC_READ, int(readable), 0,
                                          _winapi.OPEN_EXISTING, 0, 0))

    def let_go():
        while handles:
            _winapi.CloseHandle(handles.pop())

    hold.let_go = let_go
    yield hold
    let_go()


def _hold_both_new_folders(monkeypatch, hold, **how):
    """From the moment the stored folder stands aside, neither move to its name works."""
    replace = os.replace

    def grab(src, dst):
        replace(src, dst)
        if str(dst).endswith("-old"):
            hold(Path(dst) / "_game_files/0008/only copy.bin", **how)
            hold(Path(str(dst).removesuffix("-old")) / "b.txt")

    monkeypatch.setattr(os, "replace", grab)


def _full_disk(monkeypatch, *, after):
    """The disk takes ``after`` files and a part of the next one."""
    import _winapi

    copy, seen = _winapi.CopyFile2, []

    def full(src, dst, flags):
        seen.append(dst)
        if len(seen) <= after:
            return copy(src, dst, flags)
        Path(dst).write_bytes(b"ha")
        raise OSError(errno.ENOSPC, "No space left on device", dst)

    monkeypatch.setattr(_winapi, "CopyFile2", full)
    return seen


@pytest.mark.parametrize("why", ["disk full", "file held exclusively"])
def test_failed_copy_back_leaves_the_backup(library, monkeypatch, other_program, why):
    from cdumm.engine.configurable_scanner import _rescue_archive

    source = _rescue_source(library.root, monkeypatch, "good")
    stored = _stored_folder(library.live)
    library.add()
    with monkeypatch.context() as patch:
        _hold_both_new_folders(patch, other_program, readable=why == "disk full")
        copied = _full_disk(patch, after=1) if why == "disk full" else ["held"] * 2
        assert _rescue_archive(source, library.live) is None
    assert len(copied) == 2
    left = library.live.exists(), "-copy" in library.beside()
    other_program.let_go()
    for _ in range(2):
        library.start()
        assert _tree(library.live) == stored
        assert library.beside() == {} and list(library.rows()) == [5]
    assert left == (False, False)



def _end_between_the_moves(library, swap):
    """A process that ends while the stored folder stands aside and its name is free."""
    from tests.fork.test_reports import _child

    proc = _child(library.root, f"""
        import os
        replace = os.replace
        def end(src, dst):
            if Path(dst).name == "5":
                os._exit(7)
            replace(src, dst)
        os.replace = end
        live = Path({str(library.live)!r})
        {swap}
    """)
    assert proc.returncode == 7, proc.stderr
    assert not library.live.exists() and set(library.beside()) == {"", "-old"}


@pytest.fixture
def crashed(library, monkeypatch):
    """The process ended in the middle of a swap by the start-up scan."""
    library.archive = _rescue_source(library.root, monkeypatch, "good")
    library.stored = _stored_folder(library.live)
    _end_between_the_moves(library, f"""
        from cdumm.engine.configurable_scanner import _rescue_archive
        _rescue_archive(Path({str(library.archive)!r}), live)""")
    return library


def test_mod_stays_while_its_folder_waits(crashed, other_program):
    """Switched off and without a delta: only the stored folder tells it from an empty row."""
    crashed.add()
    before = crashed.rows()
    other_program(crashed.beside()["-old"] / "one.json")
    crashed.start()
    assert crashed.rows() == before
    assert _tree(crashed.beside()["-old"]) == crashed.stored
    other_program.let_go()
    for _ in range(2):
        crashed.start()
        assert _tree(crashed.live) == crashed.stored and not crashed.beside()
        assert list(crashed.rows()) == [5]


@pytest.mark.parametrize("source", ["archive", "live"])
def test_scan_leaves_a_waiting_folder_alone(crashed, other_program, source):
    crashed.add(enabled=1, configurable=1, source_path=str(getattr(crashed, source)))
    before = crashed.rows()
    other_program(crashed.beside()["-old"] / "one.json")
    for _ in range(2):
        crashed.start()
        assert not crashed.live.exists() and _tree(crashed.beside()["-old"]) == crashed.stored
        assert crashed.rows() == before
    other_program.let_go()
    crashed.clean_up()
    assert _tree(crashed.live) == crashed.stored and not crashed.beside()


def test_folder_is_back_once_the_scan_can_move_it(crashed, other_program):
    """The scan runs a moment after the clean-up. A virus scanner may be done by then."""
    crashed.add()
    other_program(crashed.beside()["-old"] / "one.json")
    crashed.clean_up()
    other_program.let_go()
    crashed.scan()
    assert _tree(crashed.live) == crashed.stored and not crashed.beside()
    assert list(crashed.rows()) == [5]


_KILLS = """
import os, sys
from cdumm import fork_archive as archive
from cdumm.engine.configurable_scanner import _rescue_archive
from tests.fork.test_stored_folders import Library, _stored_folder, _tree

class Killed(BaseException):
    pass

more = None     # changes the process still makes before it ends; None: as many as it likes
CHANGES = {"open", "os.rename", "os.mkdir", "os.remove", "os.rmdir", "os.chmod", "_winapi.CopyFile2"}

def end_here(event, args):
    global more
    if more is None or event not in CHANGES or event == "open" and set(args[1] or "r") <= set("rb"):
        return
    if not more:
        raise Killed    # and at every later change too: a dead process tidies nothing up
    more -= 1

def killed_after(count, action):
    global more
    more = count
    try:
        action()
    except Killed:
        return True
    finally:
        more = None
    return False

sys.addaudithook(end_here)
archive._WAITS = ()
replace, fails = os.replace, ()

def moving(src, dst):
    step = {"old": "back", "copy": "copy in"}.get(str(src).rpartition("-")[2], "in")
    if not str(dst).endswith("-old") and step in fails:
        raise PermissionError(f"{step}: in use")
    replace(src, dst)

os.replace = moving
"""


def _kill_everywhere(tmp_path, script):
    """Run ``script`` in a process of its own: its audit hook can't be taken out again."""
    from tests.fork.test_reports import _child

    here = f"sys.path.insert(0, {str(Path(__file__).parents[2])!r})"
    proc = _child(tmp_path, here + _KILLS + f"library = Library(Path({str(tmp_path)!r}))\n" + script)
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout.split()[-1]) > 10


@pytest.mark.parametrize("failing", [(), ("in",), ("in", "back"), ("in", "back", "copy in")])
def test_kill_at_any_point_of_a_swap(tmp_path, monkeypatch, failing):
    """The name holds a complete folder, or it is free and the backup is complete."""
    source = _rescue_source(tmp_path, monkeypatch, "good")
    _kill_everywhere(tmp_path, f"""
source, new = Path({str(source)!r}), {{"new/a.txt": b"new", "b.txt": b"second"}}
library.add()
count, killed = 0, True
while killed:
    archive._discard(library.sources)
    stored = _stored_folder(library.live)
    fails = {failing!r}
    killed = killed_after(count, lambda: _rescue_archive(source, library.live))
    fails = ()
    if library.live.exists():
        expected = _tree(library.live)
        assert expected in (stored, new), (count, expected)
        assert killed or not library.beside(), library.beside()
    else:
        expected = stored
        assert _tree(library.beside()["-old"]) == stored, (count, library.beside())
        assert killed or len(library.beside()) == 1, library.beside()
    for _ in range(2):
        library.start()
        assert _tree(library.live) == expected and not library.beside(), (count, library.beside())
        assert list(library.rows()) == [5], count
    count += 1
print(count)
""")
