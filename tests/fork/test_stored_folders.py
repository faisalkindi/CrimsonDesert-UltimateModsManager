"""A mod's stored folder survives crashes, open files and a full disk, over several starts.

Beside sources/<id> a swap uses .<id>-xxxxxxxx (what is to become the folder),
.<id>-xxxxxxxx-old (the stored folder, moved aside) and, when that can't be moved back,
.<id>-xxxxxxxx-copy.
"""
import errno
import os
import time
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


def test_a_refused_move_does_not_stop_the_start(crashed, monkeypatch):
    """The window calls the clean-up without a safety net, so a refusal must not get out."""
    crashed.add()
    before = crashed.rows()

    def refused(source, target):
        raise archive.fork_policy.PolicyRefusal("not this folder")
    with monkeypatch.context() as patch:
        patch.setattr(archive, "_move", refused)
        crashed.start()
    assert crashed.rows() == before and _tree(crashed.beside()["-old"]) == crashed.stored
    crashed.start()
    assert _tree(crashed.live) == crashed.stored and not crashed.beside()


def test_start_without_a_stored_folder(library):
    """A new library has no sources folder yet."""
    library.sources.rmdir()
    library.add(enabled=1)
    assert library.start()["errors"] == 0
    assert list(library.rows()) == [5] and not library.sources.exists()


def _copy_of_an_update(library, monkeypatch, name, files):
    """The importer's copy of a new version for mod 5, with the random part of its name given."""
    import tempfile

    from cdumm.engine.import_handler import _stage_source_refresh

    version = library.root / name
    version.mkdir()
    for file, data in files.items():
        (version / file).write_bytes(data)
    monkeypatch.setattr(tempfile, "_name_sequence", iter([name]))
    copy = library._with(
        lambda db: _stage_source_refresh(db, library.root / "deltas", 5, version))
    assert copy.name == f".5-{name}"
    return copy


def _end_in_the_importers_swap(library, copy):
    _end_between_the_moves(library, f"""
        from cdumm.engine.import_handler import _move_source_copy_in
        _move_source_copy_in(live, Path({str(copy)!r}))""")


@pytest.mark.parametrize("how", ["file held", "process ended"])
def test_start_puts_back_what_the_importers_swap_left(library, monkeypatch, other_program, how):
    """Its names have all letters, digits and "_", not only those of a hex number."""
    from cdumm.engine.import_handler import _move_source_copy_in

    stored = _stored_folder(library.live)
    library.add()
    copy = _copy_of_an_update(library, monkeypatch, "k_z9w0xy", {"b.txt": b"second"})
    if how == "file held":
        with monkeypatch.context() as patch:
            _hold_both_new_folders(patch, other_program)
            assert isinstance(_move_source_copy_in(library.live, copy), PermissionError)
        other_program.let_go()
    else:
        _end_in_the_importers_swap(library, copy)
    assert not library.live.exists() and _tree(library.beside()["-old"]) == stored
    for _ in range(2):
        library.start()
        assert _tree(library.live) == stored and not library.beside()
        assert list(library.rows()) == [5]


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("names", [("aaaaaaaa", "bbbbbbbb"), ("bbbbbbbb", "aaaaaaaa")])
def test_the_folder_in_use_last_is_put_back(library, monkeypatch, other_program, names, busy):
    """Two updates in one run. The first can't delete what it replaced, the second is cut off."""
    from cdumm.engine.import_handler import _move_source_copy_in

    _stored_folder(library.live)
    library.add()
    copy = _copy_of_an_update(library, monkeypatch, names[0], {"b.txt": b"second"})
    replace = os.replace
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda src, dst: (
            replace(src, dst), str(dst).endswith("-old") and other_program(Path(dst) / "one.json")))
        assert _move_source_copy_in(library.live, copy) is None
    assert _tree(library.live) == {"b.txt": b"second"} and set(library.beside()) == {"-old"}
    time.sleep(0.02)    # the two updates are not made within one tick of the clock
    copy = _copy_of_an_update(library, monkeypatch, names[1], {"c.txt": b"third"})
    other_program.let_go()
    last = library.sources / f".5-{names[1]}-old"
    _end_in_the_importers_swap(library, copy)
    if busy:
        other_program(last / "b.txt")
        library.start()
        assert [p.name for p in library.sources.iterdir()] == [last.name]
        other_program.let_go()
    for _ in range(2):
        library.start()
        assert _tree(library.sources) == {"5/b.txt": b"second"}
        assert list(library.rows()) == [5]


def _archive(library, how):
    """What the scan is to unpack for mod 5, and what is wrong with it."""
    import zipfile

    source = library.root / "pack.zip"
    if how == "no archive":
        source.write_bytes(b"not a zip")
        return source
    with zipfile.ZipFile(source, "w") as zf:
        for name in {"two names for one file": ["One.txt", "one.txt"],
                     "damaged": ["a.txt", "b.txt"]}[how]:
            zf.writestr(name, "content of " + name)
    if how == "damaged":
        source.write_bytes(source.read_bytes().replace(b"content of b", b"cOntent of b", 1))
    return source


def _presets(folder):
    """A source the scan finds two presets in."""
    folder.mkdir()
    for name in ("one", "two"):
        (folder / f"{name}.json").write_text(
            '{"patches": [{"game_file": "a/b.pabgb", "changes": []}]}', encoding="utf-8")
    return str(folder)


@pytest.mark.parametrize("how", ["two names for one file", "no archive", "damaged"])
def test_failed_rescue_leaves_the_mod_as_it_was(library, how):
    """As after a refusal: neither flag nor files change, and the next mod has its turn."""
    stored = _stored_folder(library.live)
    source, presets = str(_archive(library, how)), _presets(library.root / "presets")
    library.add(configurable=1, source_path=source)
    library.add(6, source_path=presets)
    assert library.scan()["errors"] == 1
    assert _tree(library.live) == stored and not library.beside()
    assert library.rows() == {5: (1, source), 6: (1, presets)}


def test_failed_rescue_policy_off(library, monkeypatch):
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    source = str(_archive(library, "damaged"))
    library.add(configurable=1, source_path=source)
    assert library.scan()["errors"] == 1
    assert library.rows() == {5: (0, source)}


@pytest.mark.parametrize("kind", ["zip", "7z"])
@pytest.mark.parametrize("names", [["./"], ["ui/", "ui/texture/"]])
def test_archive_without_a_file_replaces_nothing(library, kind, names):
    """The source was packed anew with nothing in it. The stored files are all there is."""
    import zipfile

    import py7zr

    source = library.root / f"pack.{kind}"
    if kind == "zip":
        with zipfile.ZipFile(source, "w") as zf:
            for name in names:
                zf.writestr(name, b"")
    else:
        with py7zr.SevenZipFile(source, "w") as zf:
            for name in names:
                zf.write(library.sources, name.rstrip("/"))
    stored = _stored_folder(library.live)
    library.add(configurable=1, source_path=str(source))
    before = library.rows()
    for _ in range(2):
        stats = library.start()
        assert _tree(library.live) == stored and not library.beside()
        assert library.rows() == before and stats["errors"] == 1


@pytest.mark.parametrize("unpacked", [[], [""], ["ui/texture/"], ["ui/texture/a.dds"]])
def test_only_unpacked_files_count(library, unpacked):
    """Whatever the archive's list said and however the unpacking ended."""
    stored = _stored_folder(library.live)

    def unpack(fresh):
        for name in unpacked:
            (fresh / name).parent.mkdir(parents=True, exist_ok=True)
            if name.endswith("a.dds"):
                (fresh / name).write_bytes(b"new")
            else:
                (fresh / name).mkdir(exist_ok=True)
        return fresh

    good = unpacked == ["ui/texture/a.dds"]
    assert archive.refill_folder(library.live, unpack) == (library.live if good else None)
    assert _tree(library.live) == ({"ui/texture/a.dds": b"new"} if good else stored)
    assert not library.beside()


_KILLS = """
import os, sys
from cdumm import fork_archive as archive
from cdumm.engine.configurable_scanner import _rescue_archive
from cdumm.engine.import_handler import _move_source_copy_in, _stage_source_refresh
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

sys.addaudithook(end_here)
archive._WAITS = ()
replace, fails = os.replace, ()

def moving(src, dst):
    step = {"old": "back", "copy": "copy in"}.get(str(src).rpartition("-")[2], "in")
    if not str(dst).endswith("-old") and step in fails:
        raise PermissionError(f"{step}: in use")
    replace(src, dst)

os.replace = moving

def every_kill(action, failing=(), *, before=lambda: None):
    global more, fails
    count, killed = 0, True
    while killed:
        archive._discard(library.sources)
        stored = _stored_folder(library.live)
        before()
        fails, more, killed = failing, count, False
        try:
            action()
        except Killed:
            killed = True
        fails, more = (), None
        # The name holds a complete folder, or it is free and the backup is complete.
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
"""


def _kill_everywhere(tmp_path, script):
    """Run ``script`` in a process of its own: its audit hook can't be taken out again."""
    from tests.fork.test_reports import _child

    here = f"sys.path.insert(0, {str(Path(__file__).parents[2])!r})"
    proc = _child(tmp_path, here + _KILLS + f"library = Library(Path({str(tmp_path)!r}))\n"
                  + "library.add()\n" + script)
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout.split()[-1]) > 5


@pytest.mark.parametrize("failing", [(), ("in",), ("in", "back"), ("in", "back", "copy in")])
def test_kill_at_any_point_of_a_swap(tmp_path, monkeypatch, failing):
    source = _rescue_source(tmp_path, monkeypatch, "good")
    _kill_everywhere(tmp_path, f"""
new = {{"new/a.txt": b"new", "b.txt": b"second"}}
every_kill(lambda: _rescue_archive(Path({str(source)!r}), library.live), {failing!r})
""")


@pytest.mark.parametrize("failing", [(), ("in",), ("in", "back")])
def test_kill_at_any_point_of_the_importers_swap(tmp_path, failing):
    _kill_everywhere(tmp_path, f"""
new = {{"b.txt": b"second"}}
version = library.root / "version"
version.mkdir()
(version / "b.txt").write_bytes(b"second")

def update():
    copy = library._with(lambda db: _stage_source_refresh(db, library.root / "deltas", 5, version))
    _move_source_copy_in(library.live, copy)

every_kill(update, {failing!r})
""")


def test_kill_at_any_point_of_a_start(tmp_path):
    """The start after a crash is cut off as well, wherever it is."""
    _kill_everywhere(tmp_path, """
new = None

def crash():
    os.rename(library.live, library.sources / ".5-k_z9w0xy-old")
    _stored_folder(library.sources / ".5-k_z9w0xy")

every_kill(library.start, before=crash)
""")


def test_the_guard_refuses_nothing_of_a_swap(tmp_path):
    """Neither the copy that takes the name nor what a start puts back."""
    from tests.fork.test_guard import Case, _run

    _run(tmp_path, Case("stored", "folders", """
        fails[:] = "in", "back"
        assert archive.refill_folder(live, unpack) is None
        assert tree(sources) == {"5/deep/a.bin": b"only copy"} and not left

        fails[:] = "in", "back", "copy"
        assert archive.refill_folder(live, unpack) is None
        assert not live.exists()
        assert archive.restore_folders(sources) == {left[-1]: "5"}
        fails.clear()
        assert archive.restore_folders(sources) == {}
        assert tree(sources) == {"5/deep/a.bin": b"only copy"}

        (sources / ".5-k_z9w0xy").mkdir()
        (sources / ".5-k_z9w0xy/b.txt").write_bytes(b"new")
        assert _move_source_copy_in(live, sources / ".5-k_z9w0xy") is None
        assert archive.refill_folder(live, unpack) == live
        assert tree(sources) == {"5/new.txt": b"new"}
    """, "allow", """
        from cdumm import fork_archive as archive
        from cdumm.engine.import_handler import _move_source_copy_in
        ext(X)
        sources = X / "sources"
        live = sources / "5"
        (live / "deep").mkdir(parents=True)
        (live / "deep/a.bin").write_bytes(b"only copy")
        archive._WAITS = ()
        fails, left, replace = [], [], os.replace

        def moving(src, dst):
            step = {"old": "back", "copy": "copy"}.get(str(src).rpartition("-")[2], "in")
            if str(dst).endswith("-old"):
                left[:] = [Path(dst).name]
            elif step in fails:
                raise PermissionError("in use")
            replace(src, dst)
            if step == "copy":
                left.clear()
        os.replace = moving

        def unpack(fresh):
            fresh.mkdir()
            (fresh / "new.txt").write_bytes(b"new")
            return fresh

        def tree(folder):
            return {p.relative_to(folder).as_posix(): p.read_bytes()
                    for p in folder.rglob("*") if p.is_file()}
    """))
