"""RAR listing and extraction checks. Real 7-Zip runs only under the guard."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm import fork_archive as archive, fork_policy as policy, fork_process
from cdumm.engine.safe_extract import UnsafeArchivePathError as Invalid
from tests.fork.rar_fixtures import encrypted_header5, rar4, rar5
from tests.fork.test_guard import Case, _run

# Recorded from 7-Zip on a single stored member. Keep empty values intact.
HEADER = (
    "--\nPath = sample.rar\nType = Rar5\nPhysical Size = 48\nEncrypted = -\n"
    "Solid = -\nBlocks = 1\nMethod = v6:128K:m0\nMultivolume = -\nVolumes = 1\n\n"
    "----------\n"
)
ENTRY = (
    "Path = a\nFolder = -\nSize = 5\nPacked Size = 5\nModified = \nCreated = \n"
    "Accessed = \nAttributes = A\nAlternate Stream = -\nEncrypted = -\nSolid = -\n"
    "Split Before = -\nSplit After = -\nCRC = 3610A686\nHost OS = Windows\n"
    "Method = v6:m0:128K\nCharacteristics = CRC\nSymbolic Link = \nHard Link = \n"
    "Copy Link = \nVolume Index = \nChecksum = \nNT Security = \n\n"
)
LISTING = (HEADER + ENTRY).encode()


def test_recorded():
    assert archive._rar_entries(LISTING.replace(b"\n", b"\r\n")) == [("a", False, False, False)]


@pytest.mark.parametrize("old,new", [
    (b"Path = a\n", b""), (b"Path = a", b"Path = "), (b"Path = a", b"Path = \xff"),
    (b"Path = a", b"Path = a\nPath = b"), (b"Path = a", b"Path = a\n\nPath = b"),
    (b"Path = a", b"Path = a\rb"), (b"Path = a", b"Path = a\nerror"),
    (b"Folder = -", b"Folder = ?"), (b"Attributes = A\n", b""),
    (b"Hard Link = \n", b""), (b"Rar5", b"zip"), (b"----------", b"--"),
    (b"Multivolume = -", b"Multivolume = +"), (b"Volumes = 1", b"Volumes = 2"),
    (b"Split After = -", b"Split After = +"), (b"Encrypted = -", b"Encrypted = +"),
    (b"Alternate Stream = -", b"Alternate Stream = +"), (b"Solid = -", b"Solid = ?"),
    (b"Characteristics = CRC", b"Characteristics = CRC Link:WinJunction"),
    (b"Attributes = A", b"Attributes = A\nJunction = target"),
    (b"Solid = -", b"Solid = -\nErrors = Data Error"),
    (b"Packed Size = 5", b"Packed Size = ?"),
    (b"Path = a", b"Path = a\xe2\x80\xa8Path = b"),
])
def test_invalid_listing(old, new):
    with pytest.raises(Invalid):
        archive.check_names(archive._rar_entries(LISTING.replace(old, new)), clean=False)


def test_fake_second_entry():
    with pytest.raises(Invalid):
        archive._rar_entries(LISTING + ENTRY.replace("Path = a", "Path = b").encode())


def commented(body):
    return HEADER.replace("Volumes = 1\n", f"Volumes = 1\nComment = \n{{\n{body}\n}}\n")


@pytest.mark.parametrize("body", [
    "note\nmore", "note\n}\nmore", "a\nBlocks = 1\n--\n----------\nb",
    "}\n--\nPath = fake\nType = Rar5\nBlocks = 2\n----------\n" + ENTRY,
])
def test_comment_is_text(body):
    assert archive._rar_entries((commented(body) + ENTRY).encode()) == [("a", False, False, False)]


def test_comment_cannot_fake_header():
    fake = commented("note\n}\nBlocks = 1\nmore").replace("Blocks = 1\nMethod", "Blocks = 2\nMethod")
    with pytest.raises(Invalid):
        archive._rar_entries((fake + ENTRY).encode())


def test_comment_with_header_separator():
    text = commented("note\n--\nPath = fake").removeprefix("--\n")
    assert archive._rar_entries((text + ENTRY).encode()) == [("a", False, False, False)]


def test_comment_cannot_replace_listing():
    fake = commented("note\n}\n\n----------\n" + ENTRY)
    with pytest.raises(Invalid):
        archive.check_names(archive._rar_entries((fake + ENTRY.replace("Path = a", "Path = ../x")).encode()),
                            clean=False)
    with pytest.raises(Invalid):
        archive._rar_entries((commented("note").replace("\n}\n", "\n") + ENTRY).encode())


@pytest.mark.parametrize("key", [
    "Future Link", "XStream", "Volume ID", "was split", "ENCRYPTION", "Header Error", "Path",
])
@pytest.mark.parametrize("location", ["header", "entry"])
def test_sensitive_or_repeated_field(key, location):
    field = f"{key} = value\n"
    listing = HEADER + ENTRY
    anchor = "Physical Size" if location == "header" else "Folder"
    with pytest.raises(Invalid):
        archive._rar_entries(listing.replace(anchor, field + anchor).encode())


@pytest.mark.parametrize("anchor", ["Physical Size", "\nSize"])
def test_future_fields(anchor):
    start = "\n" * anchor.startswith("\n")
    text = (HEADER + ENTRY).replace(anchor, start + "Extra = value\n" + anchor.lstrip())
    assert archive._rar_entries(text.encode()) == [("a", False, False, False)]
    with pytest.raises(Invalid):
        archive._rar_entries(text.replace("Extra = value", "Extra = value\nExtra = again").encode())


@pytest.mark.parametrize("line", ["X = \\DMM.exe", "Size = 5"])
def test_nothing_between_name_and_record(line):
    """A line break in a name would put the rest of it right behind the Path line."""
    text = HEADER + ENTRY.replace("Size = 5\n", "", 1) if line == "Size = 5" else HEADER + ENTRY
    with pytest.raises(Invalid, match="clear list"):
        archive._rar_entries(text.replace("Path = a\n", f"Path = a\n{line}\n").encode())


def test_optional_fields():
    assert archive._rar_entries(LISTING.replace(b"NT Security = \n", b""))


def test_password_prompt(tmp_path, monkeypatch):
    src = tmp_path / "encrypted.rar"
    src.write_bytes(encrypted_header5())
    prompt = SimpleNamespace(returncode=255, stdout=b"\r\nEnter password (will not be echoed):\r\n",
                             stderr=b"\r\n\r\nBreak signaled\r\n")
    monkeypatch.setattr(policy, "run_7zip", lambda *args: prompt)
    with pytest.raises(Invalid, match=r"^This archive is password protected\.$"):
        policy.unpack_rar(src, tmp_path / "out")


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
@pytest.mark.parametrize("factory", [rar4, rar5])
def test_real_comments(tmp_path, factory):
    comments = ["note", "one\ntwo", "one\n}\ntwo", "one\nBlocks = 1\ntwo",
                "one\n----------\ntwo", "one\n--\nPath = fake\ntwo"]
    samples = [factory("a", comment=c) for c in comments]
    _run(tmp_path, Case("rar", "comments", """
        for i, raw in enumerate(samples):
            src.write_bytes(raw)
            target = X / str(i)
            P.unpack_rar(src, target)
            assert (target / 'a').read_bytes() == b'hello'
    """, "allow", f"ext(X)\nsrc = X / 'test.rar'\nsamples = {samples!r}"))


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
def test_real_encrypted_header(tmp_path):
    _run(tmp_path, Case("rar", "encrypted_header", """
        try:
            P.unpack_rar(src, X / 'out')
        except ValueError as exc:
            assert str(exc) == 'This archive is password protected.', exc
        else:
            raise AssertionError('expected password error')
    """, "allow", f"ext(X)\nsrc = X / 'test.rar'\nsrc.write_bytes({encrypted_header5()!r})"))


def test_recorded_solid():
    header = HEADER.replace("Solid = -", "Solid = +")
    second = ENTRY.replace("Path = a", "Path = b").replace("Solid = -", "Solid = +")
    assert len(archive._rar_entries((header + ENTRY + second).encode())) == 2


@pytest.mark.parametrize("field", ["Symbolic Link", "Hard Link", "Copy Link"])
def test_link_entry(field):
    key = field.encode() + b" = "
    with pytest.raises(Invalid, match="link"):
        archive.check_names(archive._rar_entries(LISTING.replace(key, key + b"target")), clean=False)


def result(code=0, out=LISTING):
    return SimpleNamespace(returncode=code, stdout=out, stderr=b"first\nlast detail\n" if code else b"")


@pytest.mark.parametrize("failure", [
    "list", "extract", "tree", "size", "time", "missing", "name", "during_list",
])
@pytest.mark.parametrize("existing", [True, False])
def test_rollback(tmp_path, monkeypatch, failure, existing):
    src = tmp_path / "sample.rar"
    src.write_bytes(rar5("a"))
    dest = tmp_path / "new" / "out"
    if existing:
        dest.mkdir(parents=True)

    def run(action, path, target=None):
        assert path == src
        if action == "list":
            if failure == "during_list":
                src.write_bytes(b"replaced")
            if failure == "missing":
                raise FileNotFoundError
            if failure == "name":
                return result(out=LISTING.replace(b"Path = a", b"Path = a?"))
            return result(int(failure == "list"))
        assert action == "extract" and target == dest
        assert failure not in ("name", "list", "missing", "during_list"), "extracted before preflight"
        (target / "a").write_bytes(b"hello")
        if failure == "tree":
            (target / "extra").touch()
        if failure == "size":
            src.write_bytes(b"changed")
        if failure == "time":
            import os
            os.utime(src, (100, 100))
        return result(int(failure == "extract"))

    monkeypatch.setattr(policy, "run_7zip", run)
    message = {"list": "last detail", "extract": "last detail", "tree": "do not match",
               "missing": "RAR mods need 7-Zip", "name": "Windows"}.get(failure, "changed")
    with pytest.raises(Invalid, match=message) as err:
        policy.unpack_rar(src, dest)
    if failure == "missing":
        assert fork_process.SEVEN_ZIP in str(err.value)
    if existing:
        assert list(dest.iterdir()) == []
    else:
        assert not dest.parent.exists()


def test_protected_rar_target(tmp_path):
    _run(tmp_path, Case("rar", "saves", """
        P.unpack_rar(src, S/'new')
    """, "deny", f"""
from types import SimpleNamespace
ext(X)
src = X / "test.rar"
src.write_bytes({rar5("a")!r})
def listing(action, path):
    assert action == "list"
    return SimpleNamespace(returncode=0, stdout={LISTING!r})
P.run_7zip = listing
"""))


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
@pytest.mark.parametrize("version", [4, 5])
def test_real_rar(tmp_path, version):
    factory = rar4 if version == 4 else rar5
    good = rar4("a", r"dir\b") if version == 4 else rar5("a", "dir/", "dir/b", "mod_\u65e5")
    bad = [factory(name) for name in (r"..\x", r"\abs", "C:x", "a.txt:stream", "CON", "a?")]
    bad.append(factory("Menu", "menu"))
    bad.append(factory("file", volume=True))
    if version == 4:
        bad += [rar4("sym", symlink=True), rar4("secret", flags=4), rar4("broken", flags=16)]
    else:
        bad += [rar5("link", link=k) for k in range(1, 6)]
        bad.append(rar5("secret", encrypted=True))
    broken = rar4("a", corrupt=True) if version == 4 else rar5("a", solid=True, corrupt=True)
    prepare = f"""
from cdumm.engine.safe_extract import UnsafeArchivePathError
ext(X)
src = X / 'input with spaces.rar'
dest = X / 'out'
real_run = P.run_7zip
def list_only(action, *args):
    assert action == 'list', 'unsafe extraction attempted'
    return real_run(action, *args)
good, bad, broken = {good!r}, {bad!r}, {broken!r}
"""
    _run(tmp_path, Case("rar", f"real{version}", """
        P.run_7zip = list_only
        for raw in bad:
            src.write_bytes(raw)
            try:
                P.unpack_rar(src, dest)
            except UnsafeArchivePathError:
                assert not dest.exists()
            else:
                raise AssertionError(raw)
        P.run_7zip = real_run
        src.write_bytes(broken)
        try:
            P.unpack_rar(src, dest)
        except UnsafeArchivePathError as exc:
            assert '7-Zip' in str(exc), exc
            assert not dest.exists()
        else:
            raise AssertionError('accepted broken CRC')
        src.write_bytes(good)
        P.unpack_rar(src, dest)
        assert (dest/'a').read_bytes() == (dest/'dir/b').read_bytes() == b'hello'
    """, "allow", prepare))


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
@pytest.mark.parametrize("nested", [False, True])
def test_real_read_only_leftovers(tmp_path, nested):
    """What 7-Zip unpacked before the damaged file goes away, read-only folders too."""
    names = ("adir/", "adir/bdir/", "adir/bdir/in.txt", "adir/in.txt", "b.txt", "zz.txt")
    good, bad = rar5(*names, readonly=True), rar5(*names, readonly=True, corrupt="zz.txt")
    prepare = f"""
from cdumm.engine.import_handler import _extract_nested_archives
from cdumm.engine.safe_extract import UnsafeArchivePathError
ext(X)
folder = X/'staging'
folder.mkdir()
src = folder/'part.rar'
(folder/'main.paz').write_bytes(b'x')
def unpack():
    if {nested}:
        _extract_nested_archives(folder)
    else:
        P.unpack_rar(src, folder/'part')
"""
    _run(tmp_path, Case("rar", "readonly", f"""
        src.write_bytes({bad!r})
        try:
            unpack()
        except UnsafeArchivePathError as exc:
            start = 'part.rar: ' if {nested} else ''
            assert str(exc).startswith(start + '7-Zip could not read this RAR. ERROR: CRC Failed'), exc
        else:
            raise AssertionError('accepted a damaged file')
        assert sorted(p.name for p in folder.iterdir()) == ['main.paz', 'part.rar']
        src.write_bytes({good!r})
        unpack()
        assert (folder/'part/adir/bdir/in.txt').read_bytes() == b'hello'
        assert not os.access(folder/'part/zz.txt', os.W_OK), 'the sample is not read-only'
    """, "allow", prepare))


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
def test_real_rescue_under_guard(tmp_path):
    """The start-up scan's swap of a stored folder is made of moves the guard allows."""
    names = ("adir/", "adir/in.txt", "b.txt")
    good, bad = rar5(*names, readonly=True), rar5(*names, readonly=True, corrupt="b.txt")
    _run(tmp_path, Case("rar", "rescue", f"""
        src.write_bytes({bad!r})
        assert _rescue_archive(src, folder) is None
        assert kept.read_bytes() == b'only copy' and [p.name for p in sources.iterdir()] == ['5']
        src.write_bytes({good!r})
        assert _rescue_archive(src, folder) == folder
        assert (folder/'adir/in.txt').read_bytes() == b'hello' and not kept.exists()
        assert [p.name for p in sources.iterdir()] == ['5']
    """, "allow", """
import contextlib, io
with contextlib.redirect_stdout(io.StringIO()):     # the library prints a banner
    from cdumm.gui import preset_picker
from cdumm.engine.configurable_scanner import _rescue_archive
ext(X)
sources, src = X/'library/sources', X/'pack.rar'
folder = sources/'5'
kept = folder/'_game_files/only copy'
kept.parent.mkdir(parents=True)
kept.write_bytes(b'only copy')
"""))


@pytest.mark.skipif(not Path(fork_process.SEVEN_ZIP).is_file(), reason="7-Zip not installed")
def test_real_marker_through_folder_name(tmp_path):
    """bin64.rar with CrimsonDesert.exe would turn the staging folder into a game folder."""
    names = ("CrimsonDesert.exe", "readme.txt")
    _run(tmp_path, Case("rar", "marker_folder", """
        for kind, member, folder, good in cases:
            stage = library/'stage'/kind
            target = stage/folder
            src = X/f'{folder}.{kind}'
            make(kind, src, member)
            calls.clear()
            try:
                unpack(kind, src, target)
            except UnsafeArchivePathError as exc:
                assert not good and 'the game itself' in str(exc), (kind, exc)
                assert not target.exists() and calls in ([], ['list']), calls
            else:
                assert good, (kind, member, folder)
                assert (target/'readme.txt').is_file()
            if stage.exists():
                shutil.rmtree(stage)
            assert not P.overlaps_protected(library)
    """, "allow", f"""
import zipfile, py7zr
from cdumm.engine.safe_extract import UnsafeArchivePathError, safe_extract_7z, safe_extract_zip
ext(X)
library = X/'library'
library.mkdir()
rars = {{'CrimsonDesert.exe': {rar5(*names)!r}, 'other.exe': {rar5("other.exe", "readme.txt")!r}}}
cases = [(kind, *rest) for kind in ('zip', '7z', 'rar') for rest in (
    ('CrimsonDesert.exe', 'bin64', False), ('CrimsonDesert.exe', 'plain', True),
    ('other.exe', 'bin64', True))]
calls, real = [], P.run_7zip
P.run_7zip = lambda action, *args: (calls.append(action), real(action, *args))[1]
def make(kind, src, member):
    if kind == 'rar':
        src.write_bytes(rars[member])
        return
    with zipfile.ZipFile(src, 'w') if kind == 'zip' else py7zr.SevenZipFile(src, 'w') as zf:
        for name in (member, 'readme.txt'):
            zf.writestr(name, b'x') if kind == 'zip' else zf.writestr(b'x', name)
def unpack(kind, src, target):
    if kind == 'rar':
        P.unpack_rar(src, target)
        return
    with zipfile.ZipFile(src) if kind == 'zip' else py7zr.SevenZipFile(src) as zf:
        (safe_extract_zip if kind == 'zip' else safe_extract_7z)(zf, target)
"""))


@pytest.mark.parametrize("mode", ["success", "deny", "error"])
@pytest.mark.parametrize("caller", ["rescue", "nested", "top", "cog", "picker"])
def test_callers(tmp_path, monkeypatch, caller, mode):
    import subprocess
    import tempfile
    from contextlib import nullcontext
    from cdumm.engine import configurable_scanner, import_handler, temp_workspace
    from cdumm.gui import fluent_window
    from cdumm.gui.pages.mods_page import ModsPage

    src = tmp_path / "pack.rar"
    src.write_bytes(rar5("a"))
    dest = tmp_path / "pack"
    calls = []

    def unpack(path, target):
        calls.append((path, target))
        if mode == "deny":
            raise policy.PolicyRefusal("stopped")
        if mode == "error":
            raise Invalid("bad archive")
        target.mkdir(exist_ok=True)
        (target / "a").touch()

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected extractor discovery or subprocess")

    monkeypatch.setattr(policy, "unpack_rar", unpack)
    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(import_handler, "_find_7z", unexpected)
    monkeypatch.setattr(import_handler, "import_staging_dir", lambda _: nullcontext(dest))
    monkeypatch.setattr(temp_workspace, "make_temp_dir", lambda _: dest)
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kw: str(dest))
    launches, continued = [], []
    window = SimpleNamespace(_active_worker=None, _mod_manager=None, _game_dir=tmp_path,
                             _snapshot=SimpleNamespace(has_snapshot=lambda: True),
                             _launch_import_worker=lambda *args: launches.append(args),
                             _process_next_import=lambda: continued.append(True))
    # The picker ends a refused import itself: the drop's context is still on the window there.
    with (pytest.raises(policy.PolicyRefusal, match="stopped") if mode == "deny" and caller != "picker"
          else nullcontext()):
        if caller == "rescue":
            out = configurable_scanner._rescue_archive(src, dest)
            assert out == (dest if mode == "success" else None)
        elif caller == "nested":
            with (pytest.raises(Invalid, match=r"^pack\.rar: bad archive$") if mode == "error"
                  else nullcontext()):
                import_handler._extract_nested_archives(tmp_path)
            assert src.exists() == (mode == "error")
            assert (dest / "a").exists() == (mode == "success")
        elif caller == "top":
            if mode == "success":
                assert import_handler._extract_rar(src, dest) is None
            else:
                result = import_handler.import_from_rar(src, tmp_path, None, None, tmp_path)
                assert "bad archive" in result.error
        elif caller == "cog":
            out = ModsPage._extract_archive_for_cog(window, src, 1)
            assert out == (dest if mode == "success" else None)
            assert (1 in window._folder_variant_extract_cache) == (mode == "success")
        else:
            fluent_window.CdummWindow._import_with_prechecks(window, src)
            refused = mode == "deny"
            assert launches == ([] if refused else [(src, None)])
            assert getattr(window, "_import_errors", []) == ["pack.rar: stopped"] * refused
            assert len(continued) == refused
    assert calls == [(src, dest)]


def test_fixed_7zip_discovery(monkeypatch):
    from cdumm.engine import import_handler

    def unexpected(*args):
        pytest.fail("searched PATH or registry")

    monkeypatch.setattr(import_handler, "_find_7z_in_registry", unexpected)
    monkeypatch.setattr(import_handler.shutil, "which", unexpected)
    for exists in (True, False):
        seen = []
        monkeypatch.setattr(Path, "is_file", lambda p: seen.append(str(p)) or exists)
        assert import_handler._find_7z() == (fork_process.SEVEN_ZIP if exists else None)
        assert seen == [fork_process.SEVEN_ZIP]


def test_rar_policy_off(tmp_path, monkeypatch):
    from cdumm.engine import import_handler

    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    monkeypatch.setattr(policy, "unpack_rar", lambda *a: pytest.fail("policy is off"))
    monkeypatch.setattr(import_handler, "_find_7z", lambda: "upstream")
    calls = []
    def extract(cmd, **kw):
        calls.append(cmd)
        (tmp_path / "file").touch()
        return result()

    monkeypatch.setattr(import_handler.subprocess, "run", extract)
    src = tmp_path / "pack.rar"
    assert import_handler._extract_rar(src, tmp_path) is None
    assert calls == [["upstream", "x", str(src), f"-o{tmp_path}", "-y"]]
