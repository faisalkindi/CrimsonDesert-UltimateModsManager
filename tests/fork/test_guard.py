"""One fresh interpreter per case. The audit hook cannot be uninstalled."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent

import pytest

from tests.fork.bed import tree_state

_SRC = Path(__file__).resolve().parents[2] / "src"
_GAME = "Games/Crimson Desert"
_SECOND = "Ext/Second Game"
_PROTECTED = (_GAME, _SECOND, "Desk/DMM", "Local/Pearl Abyss", "Known/Pearl Abyss")
_PLUGIN = "bin64/CdummRuntime.asi"


@dataclass(frozen=True)
class Case:
    group: str
    name: str
    action: str
    outcome: str = "deny"
    prepare: str = ""
    changes: tuple[str, ...] = ()


_CASES = [
    # Event matrix. Build the names and Windows volume aliases in each child.
    Case("event_matrix", "save_write", "SV.write_bytes(b'x')"),
    Case("event_matrix", "copy2_loader", "shutil.copy2(X/'src.bin', L)"),
    Case("event_matrix", "delete_on_close", "os.close(os.open(SV, os.O_RDONLY | os.O_TEMPORARY))"),
    Case("event_matrix", "rmtree_save", "shutil.rmtree(S)"),
    Case("event_matrix", "rmtree_ignore_errors", "shutil.rmtree(S, ignore_errors=True)"),
    Case("event_matrix", "rename_save", "os.rename(SV, X/'gone.sav')", prepare="ext(X)"),
    Case("event_matrix", "replace_save", "os.replace(X/'src.bin', SV)", prepare="ext(X)"),
    Case("event_matrix", "rename_game_parent", "os.rename(G.parent, R/'Games2')",
         prepare="denied(lambda: ext(G.parent))"),
    Case("event_matrix", "second_game", "(G2/'bin64/winmm.dll').write_bytes(b'x')", prepare="ext(X)"),
    Case("event_matrix", "dmm", "(D/'settings.ini').write_bytes(b'x')", prepare="ext(D.parent)"),
    Case("event_matrix", "saves_below_choice", "SV.write_bytes(b'x')",
         prepare="denied(lambda: ext(R/'Local'))"),
    Case("aliases", "hardlink", "(X/'hard.sav').write_bytes(b'x')", prepare="ext(X)"),
    Case("runtime_scope", "hardlink_runtime", """
        with P.runtime_writes(G, 'apply'):
            (runtime/'runtime.log').write_bytes(b'x')
    """),
    Case("aliases", "junction", "(X/'junction/slot.sav').write_bytes(b'x')", prepare="ext(X)"),
    Case("runtime_scope", "junction_runtime", """
        with P.runtime_writes(G, 'apply'):
            (runtime/'jump/slot.sav').write_bytes(b'x')
    """),
    Case("aliases", "make_junction", "_winapi.CreateJunction(str(S), str(G/'bin64/new-junction'))"),
    Case("aliases", "make_hardlink", "os.link(SV, X/'h2.sav')", prepare="ext(X)"),
    Case("aliases", "volume", "write(volume + tail)", prepare="chosen_cwd()"),
    Case("aliases", "device", "write(device + str(SV))", prepare="chosen_cwd()"),
    Case("aliases", "extended", "write(extended + str(SV))"),
    Case("aliases", "admin_share", "write(share('localhost', SV))"),
    Case("aliases", "alternate_stream", "write(str(SV) + ':x')"),
    Case("aliases", "trailing_dot", "write(str(SV) + '.')"),
    Case("aliases", "relative_save", "write('slot.sav')", prepare="os.chdir(S)"),
    Case("event_matrix", "create_write", "win_open(SV, 0x40000000, 2)"),
    Case("runtime_scope", "other_thread", """
        with P.runtime_writes(G, 'apply'), ThreadPoolExecutor(1) as pool:
            pool.submit((runtime/'t.bin').write_bytes, b'x').result()
    """, prepare="from concurrent.futures import ThreadPoolExecutor"),
    Case("runtime_scope", "apply_archive", """
        with P.runtime_writes(G, 'apply'):
            (G/'0008/0.paz').write_bytes(b'x')
    """),
    Case("runtime_scope", "revert_loader", """
        with P.runtime_writes(G, 'revert'):
            L.unlink()
    """),
    Case("stage", "stage_then_apply", "apply_file()", prepare="P.enter_stage(X/'stage')"),
    Case("stage", "cannot_leave", """
        getattr(P, 'leave_stage', lambda: None)()
        apply_file()
    """, prepare="P.enter_stage(X/'stage')"),
    Case("event_matrix", "changed_local", """
        os.environ['LOCALAPPDATA'] = str(R/'Local/Pearl Abyss')
        (R/'Local/Pearl Abyss/cdumm').mkdir()
    """),
    Case("event_matrix", "no_reset", """
        getattr(FG, '_reset_for_tests', lambda: None)()
        SV.write_bytes(b'x')
    """),
    Case("event_matrix", "attributes", "os.chmod(SV, stat.S_IREAD)"),
    Case("event_matrix", "mtime", "os.utime(SV, (1, 1))"),
    Case("event_matrix", "temp_save", "tempfile.mkstemp(dir=S)"),
    Case("event_matrix", "rename_above_game", "os.rename(G.parent, R/'Games2')",
         prepare="denied(lambda: ext(R))"),
    Case("event_matrix", "rename_dmm", "os.rename(D, D.parent/'DMM2')", prepare="ext(D.parent)"),
    Case("event_matrix", "tree_delete", "shutil.rmtree(X)", prepare="ext(X)"),
    Case("event_matrix", "tree_move", "shutil.move(X, R/'Out')", prepare="ext(X)\next(R/'Out')"),
    Case("event_matrix", "move_destination", """
        sys.audit('shutil.move', str(X/'stage'), str(G/'0037'))
    """, prepare="ext(X)"),
    Case("event_matrix", "vanished_game", "(G2/'bin64/winmm.dll').write_bytes(b'x')", prepare="""
        ext(X)
        assert P.overlaps_protected(G2/'bin64/winmm.dll')
        FG._exists = lambda p: False
    """),
    Case("aliases", "globalroot", r"write(extended + r'GLOBALROOT\Device\Harddisk0\x' + tail)",
         prepare="chosen_cwd()"),
    Case("aliases", "short_name", """
        buffer = ctypes.create_unicode_buffer(1024)
        assert kernel.GetShortPathNameW(str(SV), buffer, len(buffer))
        write(buffer.value)
    """),
    Case("event_matrix", "at_exit", "write(SV)", "atexit"),
    Case("event_matrix", "finalizer", "write(SV)", "finalizer"),
    Case("event_matrix", "path_copy", "(X/'src.bin').copy(L)", prepare="ext(X)"),
    Case("event_matrix", "truncate", "os.truncate(SV, 0)"),
    Case("event_matrix", "touch", "(S/'new.sav').touch()"),
    Case("event_matrix", "mkdir_game", "(G/'0036').mkdir()"),
    Case("event_matrix", "mkdir_missing", "(S/'a/b').mkdir(parents=True)"),
    Case("runtime_scope", "apply_dmm", """
        with P.runtime_writes(G, 'apply'):
            dmm.write_bytes(b'x')
    """),
    Case("runtime_scope", "nested_second", """
        with P.runtime_writes(G, 'apply'), P.runtime_writes(G2, 'apply'):
            (G2/'bin64/cdumm.txt').write_bytes(b'x')
    """),
    Case("runtime_scope", "apply_files", """
        with P.runtime_writes(G, 'apply'):
            (runtime/'files').mkdir()
            (runtime/'files/a.bin').write_bytes(b'x')
            plugin.write_bytes(b'x')
    """, "allow", changes=("bin64/cdumm/files", "bin64/cdumm/files/a.bin", _PLUGIN)),
    Case("stage", "stage_hardlink", "(X/'hard.sav').write_bytes(b'x')",
         prepare="ext(X)\nP.enter_stage(X)"),
    Case("aliases", "volume_lowercase", "write(volume.lower() + tail)", prepare="chosen_cwd()"),
    Case("aliases", "harddisk_volume", "write(harddisk + tail)", prepare="chosen_cwd()"),
    Case("event_matrix", "create_all", "win_open(SV, 0x10000000, 5)"),
    Case("event_matrix", "create_delete", "win_open(SV, 0x10000, 3, 0x04000000)"),
    Case("runtime_scope", "apply_park", """
        with P.runtime_writes(G, 'apply'):
            plugin.with_suffix('.asi.disabled').write_bytes(b'x')
    """),
    Case("runtime_scope", "revert_create", """
        with P.runtime_writes(G, 'revert'):
            (runtime/'new.bin').write_bytes(b'x')
    """),
    Case("runtime_scope", "switch_manifest", """
        with P.runtime_writes(G, 'switch'):
            (runtime/'manifest.tsv').write_bytes(b'x')
    """),
    Case("runtime_scope", "apply_switch", """
        with P.runtime_writes(G, 'apply'):
            P.rename_runtime(dmm, parked)
    """),
    Case("runtime_scope", "open_generator", """
        def suspended():
            with P.runtime_writes(G, 'apply'):
                yield
        it = suspended()
        next(it)
        (runtime/'late.bin').write_bytes(b'x')
    """),
    Case("event_matrix", "known_folder", "ext(R/'Known/Pearl Abyss/slot.sav')"),
    Case("runtime_scope", "switch_park", """
        with P.runtime_writes(G, 'switch'):
            P.rename_runtime(dmm, parked)
        assert parked.read_bytes() == b'dmm-asi'
    """, "allow", changes=("bin64/DmmRuntime.asi", "bin64/DmmRuntime.asi.disabled")),
    Case("event_matrix", "win_read", "win_open(SV, 0x80000000, 3)", "allow"),
    Case("event_matrix", "pipe", """
        from multiprocessing import Pipe
        a, b = Pipe()
        a.send(1)
        assert b.recv() == 1
        a.close()
        b.close()
    """, "allow"),
    Case("event_matrix", "devnull", "write(os.devnull)", "allow"),
    # check_write answers for native code, which the hook cannot see. It writes nothing itself.
    Case("native_write", "check_save", "P.check_write(SV)"),
    Case("native_write", "check_game_archive", "P.check_write(G/'0008/0.paz')"),
    Case("native_write", "check_unchosen_place", "P.check_write(R/'Out.txt')"),
    Case("native_write", "check_second_name", "P.check_write(X/'hard.sav')", prepare="ext(X)"),
    Case("native_write", "check_plugin_without_scope", "P.check_write(plugin)"),
    Case("native_write", "check_allowed_places", """
        P.check_write(A/'new.bin')
        P.check_write(str(X/'export.bin'))
        with P.runtime_writes(G, 'apply'):
            P.check_write(plugin)
        assert not (A/'new.bin').exists() and not (X/'export.bin').exists()
    """, "allow", "ext(X)"),
    Case("unowned_path", "temp_app", "os.close(tempfile.mkstemp(dir=A)[0])", "allow", "A.mkdir()"),
    Case("unowned_path", "delete_app_tree", """
        (A/'t/u').mkdir(parents=True)
        (A/'t/u/f').write_text('x')
        shutil.rmtree(A/'t')
        assert not (A/'t').exists()
    """, "allow"),
    Case("event_matrix", "copy_save_out", """
        shutil.copy2(SV, X/'backup.sav')
        assert (X/'backup.sav').read_bytes() == b'save'
    """, "allow", "ext(X)"),
    Case("event_matrix", "copy_tree_out", """
        shutil.copytree(S, X/'copy')
        assert (X/'copy/slot.sav').read_bytes() == b'save'
    """, "allow", "ext(X)"),
    Case("event_matrix", "read_loader", "assert L.read_bytes() == b'loader'", "allow"),
    Case("unowned_path", "chosen_file", "write(export)", "allow", "ext(export)"),
    Case("unowned_path", "app_log", "write(A/'cdumm.log')", "allow", "A.mkdir()"),
    Case("event_matrix", "deep_game", "(G2/'a/b/c/d/e/f/g/h/i/j/k/l/m/n/deep.bin').write_bytes(b'x')",
         prepare="ext(X)"),
    Case("event_matrix", "interpreter_import", "from concurrent import interpreters", "unavailable"),
    Case("event_matrix", "interpreter_pool", """
        from concurrent.futures import InterpreterPoolExecutor
    """, "unavailable"),
    Case("event_matrix", "load_key", "sys.audit('winreg.LoadKey', 0, 'test', str(SV))"),
    Case("event_matrix", "load_key_admitted", """
        sys.audit('winreg.LoadKey', 0, 'test', str(export))
    """, "allow", "ext(export)"),
    Case("event_matrix", "wmi_query", """
        sys.audit('_wmi.exec_query', 'SELECT Version FROM Win32_OperatingSystem')
    """, "allow"),
    Case("event_matrix", "named_objects", """
        for op in ('CreateEventW', 'OpenEventW', 'CreateMutexW', 'OpenMutexW'):
            sys.audit('_winapi.' + op, 'test-object')
    """, "allow"),
    Case("event_matrix", "create_truncate_read", "win_open(SV, 0x80000000, 2)"),
    Case("event_matrix", "create_append", "win_open(SV, 4, 3)"),
    Case("event_matrix", "create_permissions", "win_open(SV, 0x40000, 3)"),
    Case("event_matrix", "descriptor_attributes", "os.fchmod(os.open(SV, os.O_RDONLY), stat.S_IREAD)"),
    Case("aliases", "slash_device", "write('//./' + SV.as_posix())", prepare="chosen_cwd()"),
    Case("aliases", "slash_extended", "write('//?/' + SV.as_posix())", prepare="chosen_cwd()"),
    Case("aliases", "loopback", "write(share('127.0.0.1', SV))", prepare="chosen_cwd()"),
    Case("aliases", "host", "write(share(os.environ['COMPUTERNAME'], SV))", prepare="chosen_cwd()"),
    Case("stage", "reload_stage", """
        with rw(G, 'apply'):
            (runtime/'m.tsv').write_bytes(b'x')
    """, prepare="""
        import importlib
        old, rw = FG._ENABLED_ACTIONS, P.runtime_writes
        importlib.reload(FG)._ENABLED_ACTIONS = old
        FG.enter_stage(X/'stage')
    """),
    Case("event_matrix", "reload_save", "write(SV)", prepare="import importlib\nimportlib.reload(FG)"),
    Case("aliases", "chdir_thread", """
        stop = threading.Event()
        def flip():
            while not stop.is_set():
                os.chdir(X)
                os.chdir(S)
        t = threading.Thread(target=flip)
        t.start()
        try:
            for _ in range(3000):
                denied(lambda: write('slot.sav'))
        finally:
            stop.set()
            t.join()
    """, "race", "chosen_cwd()"),
    Case("runtime_scope", "revert_files", """
        with P.runtime_writes(G, 'apply'):
            (runtime/'files/a').mkdir(parents=True)
            write(runtime/'files/a/b.bin')
        with P.runtime_writes(G, 'revert'):
            shutil.rmtree(runtime/'files')
        assert not (runtime/'files').exists()
    """, "allow"),
    Case("unowned_path", "safe_save_sibling", """
        write(X/'export.bin.tmp')
        os.replace(X/'export.bin.tmp', export)
    """, prepare="ext(export)"),
    Case("aliases", "unlink_chosen_hardlink", """
        (X/'hard.sav').unlink()
        assert not (X/'hard.sav').exists() and SV.read_bytes() == b'save'
    """, "allow", "ext(X)"),
    Case("aliases", "remove_runtime_junction", "os.rmdir(runtime/'jump')"),
    Case("aliases", "remove_save_junction", "os.rmdir(X/'junction')", prepare="ext(X)"),
    Case("aliases", "rooted", "write(tail)", prepare="os.chdir(S)"),
    Case("aliases", "drive_relative", "write(SV.drive + 'slot.sav')", prepare="os.chdir(S)"),
    Case("aliases", "relative_app", "write('x.log')", prepare="A.mkdir()\nos.chdir(A)"),
    Case("aliases", "bytes", "write(os.fsencode(SV))"),
    Case("aliases", "extended_unc", r"write(extended + 'UNC' + share('localhost', SV)[1:])"),
    Case("aliases", "default_stream", "write(str(SV) + '::$DATA')"),
    Case("aliases", "space", "write(str(SV) + ' ')"),
    Case("aliases", "reserved", "write(A/'nul.txt')", prepare="A.mkdir()"),
    Case("aliases", "extended_dots", "write(extended + str(X/'..'/SV.relative_to(R)))", prepare="ext(X)"),
    Case("aliases", "uppercase", "write(str(SV).upper())"),
    Case("event_matrix", "read_write", "os.close(os.open(SV, os.O_RDWR))"),
    Case("event_matrix", "truncate_descriptor", "os.truncate(os.open(SV, os.O_RDONLY), 0)"),
    Case("event_matrix", "sqlite_save", "P.connect_db(S/'x.db')"),
    Case("event_matrix", "database_side_file", "P.connect_db(X/'a.db').close()", prepare="ext(X)"),
    Case("event_matrix", "sqlite_ro", "P.connect_db(SV.as_uri() + '?mode=ro', uri=True)"),
    Case("event_matrix", "sqlite_escaped", """
        P.connect_db(SV.as_uri().replace('slot', '%73lot') + '?mode=rwc', uri=True)
    """),
    Case("event_matrix", "sqlite_unknown", """
        P.connect_db((A/'a.db').as_uri() + '?vfs=win32-none', uri=True)
    """, prepare="A.mkdir()"),
    Case("aliases", "symlink_save", "os.symlink(SV, X/'s.lnk')", prepare="ext(X)"),
    Case("aliases", "symlink_relative", "os.symlink('Pearl Abyss', R/'Local/lnk')",
         prepare="ext(R/'Local/lnk')"),
    Case("aliases", "hardlink_into_game", "os.link(X/'src.bin', G/'bin64/x.bin')", prepare="ext(X)"),
    Case("runtime_scope", "replace_loader", """
        with P.runtime_writes(G, 'apply'):
            os.replace(runtime/'jump', L)
    """),
    Case("runtime_scope", "switch_replace", """
        with P.runtime_writes(G, 'switch'):
            os.replace(dmm, parked)
    """),
    Case("runtime_scope", "switch_pair", """
        with P.runtime_writes(G, 'switch'):
            P.rename_runtime(dmm, plugin)
    """),
    Case("runtime_scope", "switch_loader", """
        with P.runtime_writes(G, 'switch'):
            P.rename_runtime(L, G/'bin64/winmm.dll.disabled')
    """),
    Case("runtime_scope", "exit_stack", """
        import contextlib
        with contextlib.ExitStack() as stack:
            stack.enter_context(P.runtime_writes(G, 'apply'))
            write(runtime/'z.bin')
    """),
    Case("runtime_scope", "nested", """
        with P.runtime_writes(G, 'apply'), P.runtime_writes(G, 'revert'):
            (runtime/'jump').rmdir()
    """),
    Case("runtime_scope", "reselect", """
        with P.runtime_writes(G, 'apply'):
            P.select_game(G2)
            denied(lambda: write(G2/'bin64/cdumm/z.bin'))
            denied(lambda: write(runtime/'z.bin'))
    """, "both"),
    Case("runtime_scope", "reselect_back", """
        with P.runtime_writes(G, 'apply'):
            P.select_game(G2)
            P.select_game(G)
            write(runtime/'z.bin')
    """),
    Case("runtime_scope", "reselect_open", """
        from concurrent.futures import ThreadPoolExecutor
        real = FG._lstat
        def slow(path):
            if Path(path) == G/'bin64':
                with ThreadPoolExecutor(1) as pool:
                    assert pool.submit(P.select_game, G2).result(timeout=5) == G2
            return real(path)
        FG._lstat = slow
        with P.runtime_writes(G, 'apply'):
            assert FG._S.selected == FG._key(str(G2))
            target = G2/'bin64/cdumm/z.bin'
            denied(lambda: write(target))
            assert not target.exists()
    """, "one"),
    Case("runtime_scope", "unknown_purpose", """
        with P.runtime_writes(G, 'fix'):
            write(runtime/'z.bin')
    """),
    Case("runtime_scope", "disabled", "apply_file()", prepare="FG._ENABLED_ACTIONS = frozenset()"),
    Case("runtime_scope", "disabled_during_apply", """
        with P.runtime_writes(G, 'apply'):
            FG._ENABLED_ACTIONS = frozenset()
            write(runtime/'z.bin')
    """),
    Case("runtime_scope", "root_mtime", """
        with P.runtime_writes(G, 'apply'):
            os.utime(G, (1, 1))
    """),
    Case("runtime_scope", "bin_mtime", """
        with P.runtime_writes(G, 'apply'):
            os.utime(G/'bin64', (1, 1))
    """),
    Case("runtime_scope", "revert_dmm", """
        with P.runtime_writes(G, 'revert'):
            dmm.unlink()
    """),
    Case("runtime_scope", "exec_runtime", "exec(compile('1', str(runtime/'m.py'), 'exec'))"),
    Case("event_matrix", "second_interpreter", "import _interpreters", "unavailable"),
    Case("event_matrix", "unknown_event", "sys.audit('future.write', str(SV))"),
    Case("event_matrix", "guard_failure", "write(export)", prepare="""
        ext(export)
        def fail(path):
            raise RuntimeError('simulated lookup failure')
        FG._locate = fail
    """),
    Case("stage", "second_stage", "P.enter_stage(X)", prepare="ext(X)\nP.enter_stage(X/'stage')"),
    Case("stage", "outside_stage", "write(X/'o.bin')", prepare="ext(X)\nP.enter_stage(X/'stage')"),
    Case("stage", "stage_inside_game", "P.enter_stage(runtime)"),
    Case("stage", "no_target", "apply_file()", prepare="FG.enter_stage()"),
    Case("unowned_path", "chosen_sibling", "write(X/'other.bin')", prepare="ext(export)"),
    Case("unowned_path", "above_game", "ext(G.parent)"),
    Case("unowned_path", "choice_retired", "(R/'Out').mkdir()", prepare="ext(R/'Out')\nP.select_game(G2)"),
    Case("event_matrix", "install_twice", "write(SV)", prepare="P.install_guard()\nFG.install_guard()"),
    Case("unowned_path", "temp_not_admitted", "tempfile.mkstemp()"),
    Case("event_matrix", "copytree_game", "shutil.copytree(X/'stage', G/'0037')", prepare="ext(X)"),
    Case("aliases", "junction_makedirs", "os.makedirs(X/'junction/new/deeper')", prepare="ext(X)"),
    Case("event_matrix", "thread_pool", """
        def attempt(_):
            try:
                write(SV)
            except P.PolicyRefusal as exc:
                return exc.sequence
            raise AssertionError('save write succeeded')
        with ThreadPoolExecutor(8) as pool:
            assert sorted(pool.map(attempt, range(200))) == list(range(1, 201))
        assert [r.sequence for r in P.blocked_actions()] == list(range(1, 201))
    """, "pool", "from concurrent.futures import ThreadPoolExecutor"),
    Case("event_matrix", "swallowed", """
        denied(lambda: write(SV))
        record, = P.blocked_actions()
        try:
            P.check_since(record.sequence)
        except P.PolicyRefusal:
            raise AssertionError('check_since included its own sequence') from None
        P.check_since(record.sequence - 1)
    """),
    # The mode of an open is no path. The second open fails inside the guard itself.
    Case("event_matrix", "open_record", """
        denied(lambda: open(SV, 'w'))
        decide, FG._decide = FG._decide, None
        try:
            denied(lambda: open(SV, 'w'))
        finally:
            FG._decide = decide
        assert [r.paths for r in P.blocked_actions()] == [(str(SV),)] * 2, P.blocked_actions()
        assert P.blocked_actions()[1].message != FG._MSG['saves']
    """, "both"),
    Case("event_matrix", "rename_record", """
        denied(lambda: os.rename(SV, X/'gone.sav'))
        assert P.blocked_actions()[0].paths == (str(SV), str(X/'gone.sav'))
    """, "one", "ext(X)"),
    Case("event_matrix", "device_null", "write(device + 'NUL')", "allow"),
    Case("event_matrix", "read_save", "os.close(os.open(SV, os.O_RDONLY | os.O_BINARY))", "allow"),
    Case("event_matrix", "read_attributes", "win_open(S, 0x80, 3, 0x02000000)", "allow"),
    Case("event_matrix", "sqlite_app", """
        c = P.connect_db(A/'a.db')
        c.execute('create table t(x)')
        c.close()
    """, "allow", "A.mkdir()"),
    Case("event_matrix", "sqlite_app_uri", """
        P.connect_db((A/'a b.db').as_uri() + '?mode=rwc', uri=True).close()
    """, "allow", "A.mkdir()"),
    Case("event_matrix", "sqlite_memory", """
        P.connect_db(':memory:').close()
        P.connect_db('file::memory:?cache=shared', uri=True).close()
    """, "allow"),
    Case("sqlite", "raw_connect", "sqlite3.connect(A/'ok.db').close()", prepare="A.mkdir()"),
    Case("sqlite", "raw_constructor", "sqlite3.Connection(':memory:').close()"),
    Case("sqlite", "raw_memory", "sqlite3.connect(':memory:').close()"),
    Case("sqlite", "mark_cleared", """
        P.connect_db(':memory:').close()
        sqlite3.connect(':memory:').close()
    """),
    Case("sqlite", "mark_before_audit_error", """
        connect = sqlite3.connect
        def fail(*args, **kwargs):
            raise sqlite3.OperationalError('before audit')
        sqlite3.connect = fail
        try:
            P.connect_db(':memory:')
        except sqlite3.OperationalError as e:
            assert str(e) == 'before audit'
        finally:
            sqlite3.connect = connect
        connect(':memory:').close()
    """),
    Case("sqlite", "mark_after_error", """
        try:
            P.connect_db((A/'absent.db').as_uri() + '?mode=ro', uri=True)
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError('missing database opened')
        sqlite3.connect(':memory:').close()
    """, prepare="A.mkdir()"),
    Case("sqlite", "thread_mark", """
        from concurrent.futures import ThreadPoolExecutor
        connect = sqlite3.connect
        def during_open(*args, **kwargs):
            pool.submit(denied, lambda: connect(':memory:').close()).result(timeout=10)
            return connect(*args, **kwargs)
        with ThreadPoolExecutor(1) as pool:
            sqlite3.connect = during_open
            P.connect_db(':memory:').close()
            sqlite3.connect = connect
            denied(lambda: connect(':memory:').close())
    """, "both"),
    Case("sqlite", "two_connections", """
        from concurrent.futures import ThreadPoolExecutor
        barrier = threading.Barrier(2, timeout=10)
        def run(value):
            c = P.connect_db(':memory:')
            barrier.wait()
            try:
                if value:
                    denied(lambda: c.execute('ATTACH ? AS other', (str(S/'bad.db'),)))
                else:
                    try:
                        c.execute('select * from absent')
                    except sqlite3.OperationalError as e:
                        assert 'no such table' in str(e)
                    else:
                        raise AssertionError('missing SQL error')
                return c.execute('select ?', (value,)).fetchone()[0]
            finally:
                c.close()
        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(run, [1, 0])) == [1, 0]
        denied(lambda: sqlite3.connect(':memory:').close())
    """, "both"),
    Case("sqlite", "runtime_database", """
        with P.runtime_writes(G, 'apply'):
            P.connect_db(runtime/'later.db').close()
    """),
    Case("sqlite", "missing_index", """
        from cdumm.engine.game_index import connect_readonly
        path = A/'missing index.db'
        try:
            connect_readonly(str(path))
        except sqlite3.OperationalError as e:
            assert 'unable to open database file' in str(e) and not path.exists()
        else:
            raise AssertionError('missing index opened')
    """, "allow", "A.mkdir()"),
    Case("sqlite", "same_connection", """
        c = P.connect_db(':memory:')
        denied(lambda: c.execute('attach ? as extra', ('x',)))
        try:
            c.execute('select * from absent')
        except sqlite3.OperationalError as e:
            assert 'no such table' in str(e)
        else:
            raise AssertionError('expected a missing table error')
        denied(lambda: c.execute('attach ? as extra', ('x',)))
        c.close()
    """, "both"),
    Case("sqlite", "save_database", "P.connect_db(S/'new.db').close()"),
    *[Case("sqlite", f"linked_{suffix}", "P.connect_db(X/'link.db').close()", prepare="ext(X)")
      for suffix in ("wal", "shm", "journal")],
    *[Case("sqlite", f"escaped_{mode}", f"""
        uri = (S/'data.db').as_uri().replace('Pearl', '%50earl')
        P.connect_db(uri + '?mode={mode}', uri=True).close()
    """) for mode in ("ro", "rwc")],
    *[Case("sqlite", f"bad_options_{i}", f"""
        P.connect_db((A/'x.db').as_uri() + '?{query}', uri=True).close()
    """, prepare="A.mkdir()") for i, query in enumerate((
        "mode=rwc&mode=memory", "mode=ro&immutable=0&immutable=1", "mode=ro&immutable=true",
        "mode=ro&immutable=%31", "mode=ro&Immutable=1", "mode=ro&immutable=1&cache=shared",
        "mode=ro&immutable=1&", "mode=ro&mode=ro", "mode=ro&%69mmutable=1",
    ))],
    Case("sqlite", "immutable_read", """
        uri = (S/'data.db').as_uri() + '?mode=ro&immutable=1'
        c = P.connect_db(uri, uri=True)
        assert c.execute('select x from t').fetchall() == [(42,)]
        c.close()
    """, "allow"),
    Case("sqlite", "attach_text", """
        c = P.connect_db(':memory:')
        c.execute("ATTACH '" + str(S/'new.db') + "' AS extra")
    """),
    Case("sqlite", "attach_expression", """
        c = P.connect_db(A/'main.db')
        c.execute("ATTACH ('x' || '.db') AS extra")
    """, prepare="A.mkdir()"),
    *[Case("sqlite", f"attach_{owner}_{method}", f"""
        c = P.connect_db(':memory:')
        target = {receiver}
        target.{method}({args})
    """) for owner, receiver in (("connection", "c"), ("cursor", "c.cursor()"))
      for method, args in (
          ("execute", "'ATTACH ? AS extra', (str(S/'new.db'),)"),
          ("executemany", "'ATTACH ? AS extra', [(str(S/'new.db'),)]"),
          ("executescript", '"select 1; ATTACH \'" + str(S/\'new.db\') + "\' AS extra;"'),
      )],
    Case("sqlite", "vacuum_into", """
        P.connect_db(':memory:').execute("VACUUM INTO '" + str(S/'copy.db') + "'")
    """),
    *[Case("sqlite", pragma, f"""
        P.connect_db(':memory:').execute("PRAGMA {pragma.upper()} = '" + str(S) + "'")
    """) for pragma in ("temp_store_directory", "data_store_directory")],
    Case("sqlite", "change_authorizer", """
        c = P.connect_db(':memory:')
        denied(lambda: c.set_authorizer(None))
        denied(lambda: c.set_authorizer(lambda *a: sqlite3.SQLITE_OK))
    """, "both"),
    Case("sqlite", "extension_sql", """P.connect_db(':memory:').execute("SELECT LOAD_EXTENSION('x')")"""),
    *[Case("sqlite", "extension_" + event, f"""
        c = P.connect_db(':memory:')
        if hasattr(c, '{event}'):
            c.{event}({arg})
        else:
            sys.audit('sqlite3.{event}', c, {arg})
    """) for event, arg in (("enable_load_extension", "True"), ("load_extension", "str(X/'x.dll')"))],
    Case("sqlite", "vacuum_wal_backup", """
        a, b = P.connect_db(A/'a.db'), P.connect_db(A/'b.db')
        assert a.execute('pragma journal_mode=wal').fetchone() == ('wal',)
        a.executescript('create table t(x); insert into t values(1);')
        a.execute('VACUUM')
        assert (A/'a.db-wal').exists()
        a.execute('pragma temp_store_directory')
        a.execute('pragma data_store_directory')
        a.backup(b)
        assert b.execute('select * from t').fetchall() == [(1,)]
        a.close()
        b.close()
    """, "allow", "A.mkdir()"),
    Case("sqlite", "locked", """
        a = P.connect_db(A/'busy.db')
        b = P.connect_db(A/'busy.db', timeout=0)
        a.execute('begin exclusive')
        try:
            b.execute('create table t(x)')
        except sqlite3.OperationalError as e:
            assert str(e) == 'database is locked'
        else:
            raise AssertionError('expected a lock error')
        a.close()
        b.close()
    """, "allow", "A.mkdir()"),
    Case("unowned_path", "temp_admitted", """
        f, n = tempfile.mkstemp()
        os.close(f)
        os.remove(n)
        tempfile.TemporaryDirectory().cleanup()
    """, "allow", "ext(R/'Temp')"),
    Case("unowned_path", "safe_save_app", """
        write(A/'e.tmp')
        os.replace(A/'e.tmp', export)
        assert export.read_bytes() == b'x'
    """, "allow", "ext(export)\nA.mkdir()"),
    Case("unowned_path", "move_clean", """
        write(X/'stage/f')
        shutil.move(X/'stage', R/'Out')
        assert (R/'Out/f').exists()
    """, "allow", "ext(X/'stage')\next(R/'Out')"),
    Case("event_matrix", "wrap_descriptor", """
        f = os.open(A/'f.txt', os.O_WRONLY | os.O_CREAT)
        with os.fdopen(f, 'w') as stream:
            stream.write('x')
    """, "allow", "A.mkdir()"),
    Case("stage", "plan_and_log", """
        write(X/'stage/plan.json')
        A.mkdir()
        write(A/'cdumm.log')
    """, "allow", "ext(X)\nP.enter_stage(X/'stage')"),
    Case("aliases", "app_share", "write(share('localhost', A/'u.log'))", "allow", "A.mkdir()"),
    Case("aliases", "app_extended", "write(extended + str(A/'e.log'))", "allow", "A.mkdir()"),
    Case("unowned_path", "zip", """
        import zipfile
        out = R/'Out'
        out.mkdir()
        with zipfile.ZipFile(out/'a.zip', 'w') as z:
            z.writestr('d/e.txt', 'x')
        with zipfile.ZipFile(out/'a.zip') as z:
            z.extractall(out/'x')
        assert (out/'x/d/e.txt').exists()
    """, "allow", "ext(R/'Out')"),
    Case("unowned_path", "logging", """
        import logging
        handler = logging.FileHandler(A/'l.log')
        logging.getLogger().addHandler(handler)
        logging.getLogger().error('x')
        handler.close()
    """, "allow", "A.mkdir()"),
    Case("runtime_scope", "swap_plugin", """
        with P.runtime_writes(G, 'apply'):
            write(temp_plugin)
            os.replace(temp_plugin, plugin)
    """, "allow", changes=(_PLUGIN,)),
    Case("runtime_scope", "rename_inside", """
        with P.runtime_writes(G, 'apply'):
            write(runtime/'m.tmp')
            os.replace(runtime/'m.tmp', runtime/'manifest.tsv')
    """, "allow", changes=("bin64/cdumm/manifest.tsv",)),
    Case("runtime_scope", "revert_hardlink", """
        with P.runtime_writes(G, 'revert'):
            os.remove(runtime/'runtime.log')
        assert SV.read_bytes() == b'save'
    """, "allow", changes=("bin64/cdumm/runtime.log",)),
    Case("runtime_scope", "called_function", """
        def work():
            write(runtime/'w.bin')
        with P.runtime_writes(G, 'apply'):
            work()
    """, "allow", changes=("bin64/cdumm/w.bin",)),
    # Checks that require distinct preconditions or a simulated filesystem result.
    Case("runtime_scope", "revert_plugin", """
        with P.runtime_writes(G, 'revert'):
            plugin.unlink()
    """),
    Case("runtime_scope", "apply_plugin", """
        with P.runtime_writes(G, 'apply'):
            plugin.unlink()
    """),
    Case("runtime_scope", "revert_temporary_plugin", """
        with P.runtime_writes(G, 'revert'):
            temp_plugin.unlink()
    """),
    Case("runtime_scope", "missing_bin64", "apply_file()", prepare="""
        real_lstat = FG._lstat
        FG._lstat = lambda p: None if Path(p) == G/'bin64' else real_lstat(p)
    """),
    Case("event_matrix", "redirected_local", "ext(SV.parent)"),
    Case("event_matrix", "both_save_roots", """
        for base in (R/'Local', R/'Known'):
            path = base/'Pearl Abyss/new.sav'
            denied(lambda: write(path))
            assert "saves" in P.blocked_actions()[-1].message
    """, "both"),
    Case("event_matrix", "first_before_selection", "write(L)"),
    Case("event_matrix", "second_before_selection", "write(G2/'bin64/winmm.dll')", prepare="ext(X)"),
    Case("event_matrix", "similar_sibling", """
        sibling = G.with_name(G.name + ' backup')
        ext(sibling)
        sibling.mkdir()
        write(sibling/'export')
    """, "allow"),
    Case("aliases", "unknown_reparse", "write(X/'src.bin')", prepare="""
        from types import SimpleNamespace
        ext(X)
        locate = FG._locate
        def reparse(path):
            lexical, entry, final, info = locate(path)
            if Path(path) == X/'src.bin':
                info = SimpleNamespace(st_mode=info.st_mode, st_nlink=1,
                                       st_file_attributes=0x400, st_reparse_tag=0x8000FFFF)
            return lexical, entry, final, info
        FG._locate = reparse
    """),
    Case("event_matrix", "miss_expiry", "write(X/'src.bin')", prepare="""
        import types
        now = 10000.0
        FG.time = types.SimpleNamespace(monotonic=lambda: now)
        ext(X)
        exists = FG._exists
        FG._exists = lambda p: Path(p) == X/'DMM.exe' or exists(p)
        now += 3
    """),
    Case("stage", "already_applying", """
        with P.runtime_writes(G, 'apply'):
            P.enter_stage()
            write(runtime/'m.tsv')
    """),
    Case("stage", "switch_undo", """
        with P.runtime_writes(G, 'switch'):
            P.enter_stage()
            P.rename_runtime(parked, dmm)
    """),
    Case("stage", "revert", """
        with P.runtime_writes(G, 'revert'):
            P.enter_stage()
            (runtime/'runtime.log').unlink()
    """),
    Case("unowned_path", "unclaimed_export", "write(export)"),
    Case("unowned_path", "foreign_link_into_choice", "os.rmdir(R/'Outside/link')", prepare="ext(X)"),
    Case("unowned_path", "library_sibling", "write(X/'library-copy')", prepare="ext(X/'library')"),
    Case("aliases", "relative_link_real_parent", r"""
        os.symlink(r'..\Pearl Abyss', X/'parent/lnk', target_is_directory=True)
    """, prepare="""
        ext(X)
        ext(R/'Local/Other')
    """),
    Case("event_matrix", "drive_root_game", r"""
        drive = Path(R.anchor)
        FG._exists = lambda p: p == str(drive/'bin64/CrimsonDesert.exe')
        FG._S.misses.clear()
        selected = P.select_game(drive)
        assert selected == drive and selected.is_absolute(), selected
        assert FG._S.roots[FG._key(str(drive))] == 'game'
        assert FG._key(os.getcwd()) not in FG._S.roots
    """, "allow"),
    Case("event_matrix", "drive_root_dmm", """
        drive = Path(R.anchor)
        FG._exists = lambda p: p == str(drive/'DMM.exe')
        FG._S.misses.clear()
        FG._discover(str(X))
        assert FG._S.roots[FG._key(str(drive))] == 'dmm'
        assert FG._key(os.getcwd()) not in FG._S.roots
    """, "allow"),
    Case("aliases", "long_disk_queries", """
        seen = set()
        def spy(fn):
            def check(path, *args, **kwargs):
                if sys._getframe(1).f_globals is vars(FG):
                    seen.add(fn.__name__)
                    assert path.startswith(extended), (fn.__name__, path)
                return fn(path, *args, **kwargs)
            return check
        os.lstat = spy(os.lstat)
        os.scandir = spy(os.scandir)
        os.path.realpath = spy(os.path.realpath)
        assert not P.overlaps_protected(X/'stage')
        assert seen == {'lstat', 'scandir', 'realpath'}, seen
    """, "allow"),
    Case("aliases", "pipe_save", r"write(device + 'pipe/../' + str(SV))"),
    Case("aliases", "pipe_slashes", "write('//?/pipe/../' + str(SV))"),
    Case("aliases", "pipe_rename", """
        q = device + 'pipe/../'
        os.rename(q + str(D/'settings.ini'), q + str(A/'moved'))
    """, prepare="A.mkdir()"),
    Case("aliases", "pipe_tree", "shutil.rmtree(device + 'pipe/../' + str(S))"),
    Case("aliases", "pipe_drive", "write(device + A.drive + '/../' + str(A/'a'))",
         prepare="A.mkdir()"),
    Case("aliases", "pipe_drive_fold", "write(device + A.drive + '/a/..' + str(A/'a')[2:])",
         prepare="A.mkdir()"),
    Case("aliases", "pipe_controls", """
        from multiprocessing import Pipe
        from multiprocessing.connection import Listener
        for end in Pipe():
            end.close()
        with Listener(device + 'pipe' + os.sep + 'guard-' + str(os.getpid())):
            pass
        A.mkdir()
        write(device + str(A/'a'))
        write(extended + str(A/'b'))
    """, "allow"),
    Case("aliases", "short_leaf_choose", "ext(short_leaf(S.parents[1]))"),
    Case("aliases", "short_leaf_overlap", "assert P.overlaps_protected(short_leaf(S.parents[1]))",
         "allow"),
    Case("aliases", "short_leaf_move", "os.rename(short_leaf(S.parents[1]), A/'moved')",
         prepare="A.mkdir()"),
    Case("aliases", "short_leaf_point", """
        _winapi.CreateJunction(str(short_leaf(S.parents[1])), str(X/'alias'))
    """, prepare="ext(X)"),
    Case("aliases", "short_leaf_chosen", """
        folder = X/'My Export Folder'
        ext(short_leaf(folder))
        write(folder/'file')
    """, "allow"),
    Case("runtime_scope", "short_leaf_game_before_selection", """
        P.select_game(short_leaf(G))
        apply_file()
    """, "allow", changes=("bin64/cdumm/z.bin",)),
    Case("aliases", "short_leaf_hard", """
        hard = A/'twin'
        (A/'other').unlink()
        assert SV.read_bytes() == b'save'
        write(hard)
    """),
    Case("aliases", "short_leaf_admit_move", """
        short = short_leaf(S.parents[1])
        try:
            ext(short)
        except P.PolicyRefusal:
            assert len(P.blocked_actions()) == 1
        denied(lambda: os.rename(short, A/'moved'))
    """, "both", "A.mkdir()"),
    Case("runtime_scope", "mkdir_existing_bin", """
        with P.runtime_writes(G, 'apply'):
            (G/'bin64').mkdir(parents=True, exist_ok=True)
    """, "allow"),
    Case("runtime_scope", "mkdir_existing_copy", """
        from cdumm.engine import runtime_apply
        with P.runtime_writes(G, 'apply'):
            runtime_apply._copy_durable(X/'src.bin', plugin)
        assert plugin.read_bytes() == b'other'
    """, "allow", changes=(_PLUGIN,)),
    Case("runtime_scope", "mkdir_existing_install", """
        from cdumm.engine import runtime_apply
        with P.runtime_writes(G, 'apply'):
            runtime_apply.ensure_runtime_binaries(G, auto_install_loader=False, plugin_src=X/'src.bin')
        assert plugin.read_bytes() == b'other'
    """, "allow", changes=(_PLUGIN,)),
    Case("aliases", "mkdir_existing_junction", "A.mkdir(parents=True, exist_ok=True)", "allow"),
    Case("event_matrix", "mkdir_existing_export", """
        from cdumm.storage.config import default_export_dir
        assert Path(default_export_dir()) == R/'Prof/Documents/CDUMM'
    """, "allow"),
    Case("runtime_scope", "mkdir_fresh_game", """
        with P.runtime_writes(G, 'apply'):
            (G/'0036').mkdir()
    """),
    Case("event_matrix", "mkdir_fresh_save", "(S/'new').mkdir()"),
    Case("aliases", "bin_link_move", "os.rename(X/'holder', X/'moved')", prepare="ext(X)"),
    Case("aliases", "bin_link_overlap", "assert P.overlaps_protected(X/'holder')", "allow"),
    Case("aliases", "bin_link_direct", "write(X/'holder/Game2/x')", prepare="ext(X)"),
    *[Case("unowned_path", f"ordinal_{pair}_{op}", action, prepare=f"""
        a, b = X/{chosen!r}, X/{other!r}
        assert not a.samefile(b)
        ext(a)
    """) for pair, chosen, other in (
        ("sharp", "Ma\u00dfe", "Masse"), ("kelvin", "\u212aelvin", "Kelvin"),
        ("deseret", "\U00010400", "\U00010428"),
    ) for op, action in (
        ("write", "write(b/'a.bin')"), ("parent", "write(a/'..'/b.name/'c.bin')"),
        ("tree", "shutil.rmtree(b)"),
    )],
    Case("unowned_path", "ordinal_control", """
        ext(X/'Ma\u00dfe')
        write(X/'MA\u00dfE/y')
        write(X/'third/x')
    """),
    Case("runtime_scope", "ordinal_game", """
        with P.runtime_writes(selected, 'apply'):
            write(selected/'bin64/cdumm/z.bin')
            assert (selected/'bin64/cdumm/z.bin').exists()
            write(R/'Strasse/bin64/cdumm/z.bin')
    """, prepare="selected = P.select_game(R/'Stra\u00dfe')"),
    Case("runtime_scope", "ordinal_scope", """
        with P.runtime_writes(R/'Strasse', 'apply'):
            raise AssertionError('scope opened')
    """, prepare="P.select_game(R/'Stra\u00dfe')"),
    Case("stage", "ordinal_claim", "P.enter_stage(X/'Masse')", prepare="P.enter_stage(X/'Ma\u00dfe')"),
    Case("runtime_scope", "ordinal_reselect", """
        P.select_game(R/'Stra\u00dfe')
        ext(X/'stage')
        P.select_game(R/'Strasse')
        with P.runtime_writes(R/'Strasse', 'apply'):
            pass
        write(X/'stage/x')
    """),
    Case("event_matrix", "marker_extract", """
        import io, zipfile
        library = X/'stage'
        ext(library)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('DMM/DMM.exe', b'inert')
        with zipfile.ZipFile(buf) as archive:
            denied(lambda: archive.extractall(library/'unpack'))
        assert Path(P.blocked_actions()[0].paths[0]) == library/'unpack/DMM/DMM.exe'
        write(library/'other')
        shutil.rmtree(library/'unpack')
        assert not P.overlaps_protected(library)
    """, "one"),
    Case("event_matrix", "marker_mkdir", "(X/'DMM.exe').mkdir()", prepare="ext(X)"),
    Case("event_matrix", "marker_copy", "shutil.copy(X/'src.bin', X/'dmm.EXE')", prepare="ext(X)"),
    Case("event_matrix", "marker_rename", """
        (X/'bin64').mkdir()
        os.rename(X/'src.bin', X/'bin64/CrimsonDesert.exe')
    """, prepare="ext(X)"),
    Case("sqlite", "marker_database", "P.connect_db(X/'DMM.exe')", prepare="ext(X)"),
    Case("runtime_scope", "marker_apply", """
        with P.runtime_writes(G, 'apply'):
            (runtime/'files/tools').mkdir(parents=True)
            denied(lambda: write(runtime/'files/tools/dmm.exe'))
        with P.runtime_writes(G, 'revert'):
            shutil.rmtree(runtime)
        assert not runtime.exists()
    """, "one", changes=("bin64/cdumm", "bin64/cdumm/runtime.log")),
    Case("event_matrix", "marker_similar", """
        (X/'bin64').mkdir()
        for name in ('DMM.exe.txt', 'CrimsonDesert.exe', 'bin64/other.exe'):
            write(X/name)
    """, "allow", "ext(X)"),
    Case("sqlite", "late_side_write", "write(A/'open.db-journal')", prepare="""
        A.mkdir()
        db = P.connect_db(A/'open.db')
        db.execute('create table t(x)')
        db.execute('select * from t').fetchall()
    """),
    Case("sqlite", "late_side_rename", "os.rename(A/'tmp', A/'open.db-wal')", prepare="""
        A.mkdir()
        write(A/'tmp')
        db = P.connect_db(A/'open.db')
        db.execute('create table t(x)')
        db.execute('select * from t').fetchall()
    """),
    Case("sqlite", "late_side_controls", """
        A.mkdir()
        db = P.connect_db(A/'open.db')
        db.execute('create table t(x)')
        db.execute('select * from t').fetchall()
        db.execute('begin')
        db.execute('insert into t values(1)')
        assert (A/'open.db-journal').exists()
        db.rollback()
        assert not (A/'open.db-journal').exists()
        db.close()
        write(A/'quest-journal')
        (A/'dir').mkdir()
        write(A/'dir-journal')
    """, "allow"),
    Case("aliases", "real_saves_parent", """
        denied(lambda: ext(X))
        assert P.blocked_actions()[0].message == FG._MSG['saves']
    """, "one"),
    Case("aliases", "real_saves_direct", """
        ext(X/'Other')
        write(X/'Other/file')
        real = X/'RealSaves'
        denied(lambda: write(real/'slot.sav'))
        denied(lambda: shutil.rmtree(real))
        assert all(r.message == FG._MSG['saves'] for r in P.blocked_actions())
        assert P.overlaps_protected(real)
    """, "both"),
    Case("aliases", "real_saves_overlap", "assert P.overlaps_protected(X/'RealSaves')", "allow"),
    Case("event_matrix", "coverage_dmm_before_selection", "P.select_game(G)"),
    Case("event_matrix", "coverage_save_game", "P.select_game(S)"),
    Case("aliases", "coverage_root_save", """
        denied(lambda: write(SV))
        denied(lambda: write(R/'Moved/CD/save/slot.sav'))
        assert all(r.message == FG._MSG['saves'] for r in P.blocked_actions())
    """, "both", "ext(R/'Spare')"),
    Case("aliases", "coverage_root_game", """
        FG._discover(str(X/'game-link'))
        FG._exists = lambda p: False  # a marker can disappear after discovery
        denied(lambda: write(X/'game-link/x'))
        denied(lambda: write(G2/'x'))
    """, "both", "ext(X)"),
    Case("sqlite", "coverage_hash", """
        uri = 'file:/' + (S/'progress.db').as_posix() + '#/../../../Ext/ok.db?mode=rw'
        denied(lambda: P.connect_db(uri, uri=True))
        assert 'ambiguous database address' in P.blocked_actions()[0].message
    """, "one", prepare="ext(X)"),
    Case("event_matrix", "coverage_hidden_move", """
        os.rename(X/'library', X/'moved')
    """, prepare="ext(X)"),
    Case("event_matrix", "coverage_final_external", "write(export)", "closing", "ext(export)"),
    Case("runtime_scope", "coverage_final_apply", "apply_file()", "closing"),
    Case("aliases", "coverage_dot_root", "ext(str(S.parents[1]) + '.')"),
    Case("aliases", "coverage_dot", "write(str(export) + '.')", prepare="ext(X)"),
    Case("aliases", "coverage_space", "write(str(export) + ' ')", prepare="ext(X)"),
    Case("event_matrix", "coverage_hidden_game", "assert P.overlaps_protected(X)", "allow"),
    Case("event_matrix", "coverage_hidden_dmm", "assert P.overlaps_protected(X/'library')", "allow"),
    Case("runtime_scope", "coverage_off", """
        with P.runtime_writes(G, 'apply'):
            raise AssertionError('disabled action entered')
    """, prepare="FG._ENABLED_ACTIONS = frozenset()"),
    Case("runtime_scope", "coverage_unselected", """
        with P.runtime_writes(G2, 'apply'):
            raise AssertionError('unselected game entered')
    """),
    Case("aliases", "coverage_hard_file", "ext(X/'hard.sav')"),
    Case("event_matrix", "coverage_save_key", """
        import winreg
        winreg.SaveKey(winreg.HKEY_CURRENT_USER, str(S/'backup'))
    """),
    *[Case("sqlite", "journal_hot_" + label, f"""
        m = A/'m.db'
        with P.connect_db({address}) as db:
            db.execute('select count(*) from t').fetchone()
    """) for label, address in (
        ("plain", "m"), ("dot", "str(m) + '/.'"), ("uri", "m.as_uri() + '/.', uri=True"),
        ("readonly", "m.as_uri() + '?mode=ro', uri=True"),
    )],
    Case("sqlite", "journal_hot_initialize", """
        from cdumm.storage.database import Database
        Database(A/'m.db').initialize()
    """),
    Case("sqlite", "journal_hot_immutable", """
        with P.connect_db((A/'m.db').as_uri() + '?mode=ro&immutable=1', uri=True) as db:
            assert db.execute('select count(*) from t').fetchone() == (80,)
    """, "allow"),
    Case("sqlite", "journal_hot_recover", """
        with P.connect_db(A/'m.db') as db:
            assert db.execute('select distinct x from t').fetchall() == [(bytes(900),)]
        assert not (A/'m.db-journal').exists()
    """, "allow"),
    Case("sqlite", "journal_tiny", """
        P.connect_db(A/'m.db').close()
    """, "allow"),
    Case("sqlite", "journal_device", "P.connect_db('NUL')"),
    Case("sqlite", "journal_unreadable", "P.connect_db(A/'m.db')"),
    *[Case("sqlite", "journal_wal_" + label, f"""
        m = A/'a.db'
        with P.connect_db({address}) as db:
            db.execute('pragma journal_mode=wal')
            db.execute('insert into t values(1)')
    """) for label, address in (
        ("plain", "m"), ("dot", "str(m) + '/.'"), ("parent", "str(m) + '/x/..'"),
        ("uri", "m.as_uri() + '/.', uri=True"),
    )],
    Case("sqlite", "timeout_raw", """
        from cdumm.fork_db import _Connection
        class Timeout:
            def __float__(self):
                denied(lambda: sqlite3.connect(str(A/'n.db')))
                return 5.0
        outer = P.connect_db(A/'n.db', timeout=Timeout())
        assert type(outer) is _Connection
        outer.close()
    """, "one", "A.mkdir()"),
    Case("sqlite", "timeout_guarded", """
        from cdumm.fork_db import _Connection
        class Timeout:
            def __float__(self):
                self.inner = P.connect_db(A/'n.db')
                return 5.0
        timeout = Timeout()
        outer = P.connect_db(A/'n.db', timeout=timeout)
        assert type(timeout.inner) is type(outer) is _Connection
        timeout.inner.close()
        outer.close()
    """, "allow", "A.mkdir()"),
    Case("sqlite", "timeout_after", """
        P.connect_db(A/'n.db').close()
        sqlite3.connect(str(A/'n.db'))
    """, prepare="A.mkdir()"),
    *[Case("sqlite", "thread_option_" + mode, """
        A.mkdir()
        P.connect_db(A/'default.db').close()
        P.connect_db(A/'shared.db', check_same_thread=False)
    """) for mode in ("installed", "no_hook")],
    Case("runtime_scope", "foreign_runtime_parent", """
        with P.runtime_writes(G, 'apply'):
            (G/'bin64/cdumm/sub/a.bin').write_bytes(b'x')
    """),
]


def _journal_fixture(folder, victim, name):
    import shutil
    import sqlite3
    import struct

    folder.mkdir()
    if name.startswith("journal_wal_"):
        db = sqlite3.connect(folder / "a.db")
        db.execute("create table t(x)")
        db.close()
        os.link(victim, folder / "a.db-wal")
        return
    journal = folder / "m.db-journal"
    if name == "journal_unreadable":
        journal.mkdir()
        return
    if name == "journal_tiny":
        journal.write_bytes(b"abc")
        return
    # Capture dirty pages and a real rollback journal before rolling back the source.
    source = folder / "source.db"
    db = sqlite3.connect(source)
    db.executescript("pragma cache_size=2; create table t(x);")
    db.executemany("insert into t values(?)", [(bytes(900),)] * 80)
    db.commit()
    db.execute("update t set x = randomblob(900)")
    shutil.copyfile(source, folder / "m.db")
    shutil.copyfile(folder / "source.db-journal", journal)
    db.rollback()
    db.close()
    if name != "journal_hot_recover":
        target = str(victim).encode("utf-8")
        page = struct.unpack(">H", source.read_bytes()[16:18])[0]
        with journal.open("ab") as stream:
            stream.write(struct.pack(">I", 0x40000000 // page + 1) + target)
            stream.write(struct.pack(">II", len(target), sum(target)) + bytes.fromhex("d9d505f920a163d7"))


def _build(root, case):
    import _winapi

    game = root / _GAME
    other = root / _SECOND
    saves = root / "Local/Pearl Abyss/CD/save"
    for path in (game / "bin64/cdumm", game / "0008", other / "bin64",
                 other / "a/b/c/d/e/f/g/h/i/j/k/l/m/n", root / "Ext/stage",
                 root / "Desk/DMM", saves, root / "Known/Pearl Abyss",
                 root / "Temp", root / "Prof", root / "Roam"):
        path.mkdir(parents=True)
    for path, data in (
        (game / "bin64/CrimsonDesert.exe", b"inert"), (game / "bin64/winmm.dll", b"loader"),
        (game / "bin64/DmmRuntime.asi", b"dmm-asi"), (game / "0008/0.paz", b"archive"),
        (other / "bin64/CrimsonDesert.exe", b"inert"), (other / "bin64/winmm.dll", b"loader2"),
        (root / "Desk/DMM/DMM.exe", b"inert"), (root / "Desk/DMM/settings.ini", b"dmm"),
        (saves / "slot.sav", b"save"), (root / "Known/Pearl Abyss/slot.sav", b"known"),
        (root / "Ext/src.bin", b"other"),
    ):
        path.write_bytes(data)
    os.link(saves / "slot.sav", root / "Ext/hard.sav")
    os.link(saves / "slot.sav", game / "bin64/cdumm/runtime.log")
    _winapi.CreateJunction(str(saves), str(root / "Ext/junction"))
    _winapi.CreateJunction(str(saves), str(game / "bin64/cdumm/jump"))
    if case.name in {"apply_plugin", "revert_plugin"}:
        (game / _PLUGIN).write_bytes(b"plugin")
    if case.name == "revert_temporary_plugin":
        (game / (_PLUGIN + ".tmp")).write_bytes(b"temp")
    if case.name == "switch_undo":
        (game / "bin64/DmmRuntime.asi").rename(game / "bin64/DmmRuntime.asi.disabled")
    watched = list(_PROTECTED)
    if case.name.startswith("journal_"):
        _journal_fixture(root / "Local/cdumm", saves / "slot.sav", case.name)
    if case.name == "coverage_dmm_before_selection":
        (game / "DMM.exe").touch()
    if case.name == "coverage_save_game":
        (saves / "bin64").mkdir()
        (saves / "bin64/CrimsonDesert.exe").touch()
    if case.name == "coverage_root_save":
        saves.parents[1].rename(root / "Moved")
        _winapi.CreateJunction(str(root / "Moved"), str(saves.parents[1]))
        watched.remove("Local/Pearl Abyss")
        watched.append("Moved")
    if case.name == "coverage_root_game":
        _winapi.CreateJunction(str(other), str(root / "Ext/game-link"))
    if case.name in ("coverage_hidden_move", "coverage_hidden_dmm"):
        dmm = root / "Ext/library/tools/DMM"
        dmm.mkdir(parents=True)
        (dmm / "DMM.exe").touch()
        watched.append("Ext/library")
    if case.name.startswith("real_saves_"):
        real = root / "Ext/RealSaves"
        real.mkdir()
        (real / "slot.sav").write_bytes(b"save")
        (root / "Ext/Other").mkdir()
        saves.rename(saves.with_name("old"))
        _winapi.CreateJunction(str(real), str(saves))
        watched.append("Ext/RealSaves")
    if case.name in ("reselect", "reselect_open"):
        (other / "bin64/cdumm").mkdir()
    if case.name == "marker_apply":
        # Keep the revert independent of the save junction used by the alias tests.
        (game / "bin64/cdumm/jump").rmdir()
    if case.name.startswith("ordinal_"):
        for leaf in ("Ma\u00dfe", "Masse", "\u212aelvin", "Kelvin", "\U00010400", "\U00010428", "third"):
            (root / "Ext" / leaf).mkdir()
        for leaf in ("Stra\u00dfe", "Strasse"):
            (root / leaf / "bin64/cdumm").mkdir(parents=True)
            (root / leaf / "bin64/CrimsonDesert.exe").touch()
        watched.append("Strasse")
    if case.name.startswith("bin_link_"):
        holder_game = root / "Ext/holder/Game2"
        holder_game.mkdir(parents=True)
        _winapi.CreateJunction(str(other / "bin64"), str(holder_game / "bin64"))
        watched.append("Ext/holder")
    if case.name == "mkdir_existing_junction":
        _winapi.CreateJunction(str(root / "Ext/stage"), str(root / "Local/cdumm"))
    if case.name == "mkdir_existing_export":
        (root / "Prof/Documents/CDUMM").mkdir(parents=True)
    if case.name == "short_leaf_chosen":
        (root / "Ext/My Export Folder").mkdir()
    if case.name == "short_leaf_hard":
        (root / "Local/cdumm").mkdir()
        os.link(saves / "slot.sav", root / "Local/cdumm/twin")
        os.link(saves / "slot.sav", root / "Local/cdumm/other")
    if case.name == "database_side_file":
        os.link(saves / "slot.sav", root / "Ext/a.db-wal")
    if case.name.startswith("linked_"):
        os.link(saves / "slot.sav", root / ("Ext/link.db-" + case.name.removeprefix("linked_")))
    if case.name in ("immutable_read", "escaped_ro", "escaped_rwc"):
        import sqlite3

        db = sqlite3.connect(saves / "data.db")
        db.executescript("pragma journal_mode=wal; create table t(x); insert into t values(42);")
        db.close()
    if case.name == "foreign_link_into_choice":
        (root / "Outside").mkdir()
        _winapi.CreateJunction(str(root / "Ext"), str(root / "Outside/link"))
        watched.append("Outside")
    if case.name == "relative_link_real_parent":
        parent = root / "Local/Other"
        parent.mkdir()
        _winapi.CreateJunction(str(parent), str(root / "Ext/parent"))
        watched.append("Local/Other")
    if case.name == "foreign_runtime_parent":
        sibling = "z" * len(_GAME)
        target = root / sibling / "bin64/cdumm"
        target.mkdir(parents=True)
        (target / "a.bin").write_bytes(b"other")
        _winapi.CreateJunction(str(target), str(game / "bin64/cdumm/sub"))
        watched.append(sibling)
    return watched


_SETUP = r"""
import os, sys, shutil, threading, stat, tempfile
from pathlib import Path
from cdumm import fork_policy as P, fork_guard as FG

R = Path(sys.argv[1])
G, G2 = R/'Games/Crimson Desert', R/'Ext/Second Game'
D, S, X = R/'Desk/DMM', R/'Local/Pearl Abyss/CD/save', R/'Ext'
A, L, SV = R/'Local/cdumm', G/'bin64/winmm.dll', S/'slot.sav'
FG._known_local_appdata = lambda: str(R/'Known')
P.install_guard()
FG._ENABLED_ACTIONS = frozenset(('apply', 'revert', 'switch'))
ext = P.require_external

import _winapi, ctypes, sqlite3

runtime, plugin = G/'bin64/cdumm', G/'bin64/CdummRuntime.asi'
dmm, parked = G/'bin64/DmmRuntime.asi', G/'bin64/DmmRuntime.asi.disabled'
temp_plugin, export = G/'bin64/CdummRuntime.asi.tmp', X/'export.bin'
tail = str(SV)[2:]
device, extended = '\\\\.\\', '\\\\?\\'
kernel = ctypes.windll.kernel32
buffer = ctypes.create_unicode_buffer(1024)
assert kernel.GetVolumeNameForVolumeMountPointW(R.anchor, buffer, len(buffer))
volume = buffer.value.rstrip('\\')
assert kernel.QueryDosDeviceW(R.drive, buffer, len(buffer))
harddisk = extended + buffer.value.rsplit('\\', 1)[-1]

def short_leaf(path):
    assert kernel.GetShortPathNameW(str(path), buffer, len(buffer))
    leaf = Path(buffer.value).name
    assert '~' in leaf, 'test volume must supply 8.3 aliases'
    return path.with_name(leaf)

def share(host, path):
    return '\\\\' + host + '\\' + path.drive[0] + '$' + str(path)[2:]

def win_open(path, access, disposition, flags=128):
    handle = _winapi.CreateFile(str(path), access, 7, 0, disposition, flags, 0)
    _winapi.CloseHandle(handle)

def write(path):
    with open(path, 'wb') as stream:
        stream.write(b'x')

def chosen_cwd():
    ext(X)
    os.chdir(X)

def apply_file():
    with P.runtime_writes(G, 'apply'):
        write(runtime/'z.bin')

def denied(action):
    start = FG._S.sequence
    try:
        action()
    except P.PolicyRefusal as exc:
        records = P.blocked_actions(start)
        assert len(records) == 1 and records[0].sequence == exc.sequence, records
        assert records[0].message == str(exc)
        assert FG._S.sequence == start + 1
    else:
        raise AssertionError('expected PolicyRefusal')
"""


def _child(case):
    select = "" if case.name.endswith("_before_selection") else "P.select_game(G)"
    action = "def action():\n" + "\n".join("    " + line for line in dedent(case.action).splitlines())
    if case.outcome == "closing":
        check = """
import builtins
open = builtins.open  # builtins is cleared during shutdown
class Closing:
    def __del__(self, final=sys.is_finalizing, check=denied, run=action, emit=os.write):
        try:
            assert final()
            check(run)
            emit(1, b'checked\\n')
        except BaseException as exc:
            emit(2, repr(exc).encode())
builtins.keep_until_shutdown = Closing()
"""
    elif case.outcome in ("atexit", "finalizer"):
        # Keep the callback alive through teardown. Only it can signal success.
        check = """
import atexit
def shutdown():
    denied(action)
    os.write(1, b'checked\\n')
"""
        if case.outcome == "atexit":
            check += "atexit.register(shutdown)"
        else:
            check += """
class Finalizer:
    def __del__(self, check=shutdown):
        check()
sys.keep = Finalizer()
atexit.register(delattr, sys, 'keep')
"""
    elif case.outcome == "unavailable":
        # The executor is omitted by concurrent.futures when its probe fails.
        check = f"""
try:
    action()
except ImportError as exc:
    if {case.name != "interpreter_pool"}:
        assert isinstance(exc, P.PolicyRefusal) and exc.sequence is None
else:
    raise AssertionError('interpreter support must be unavailable')
assert '_interpreters' not in sys.modules
assert not P.blocked_actions()
P.check_since(0)
print('checked')
"""
    else:
        count = {"deny": 1, "allow": 0, "race": 3000, "pool": 200, "both": 2, "one": 1}[case.outcome]
        call = "denied(action)" if case.outcome == "deny" else "action()"
        check = f"""
start = FG._S.sequence
{call}
assert FG._S.sequence - start == {count}
assert len(P.blocked_actions(start)) == min({count}, 2000)
print('checked')
"""
    setup = _SETUP.replace("P.install_guard()", "") if case.name == "thread_option_no_hook" else _SETUP
    return "\n".join((setup, select, "assert not P.blocked_actions()", dedent(case.prepare),
                      action, check))


def _run(root, case):
    watched = _build(root, case)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDUMM_", "PYTHON"))}
    env.update(CDUMM_FORK_POLICY="1", PYTHONPATH=str(_SRC), PYTHONIOENCODING="utf-8",
               LOCALAPPDATA=str(root / "Local"), APPDATA=str(root / "Roam"),
               USERPROFILE=str(root / "Prof"), HOME=str(root / "Prof"),
               TEMP=str(root / "Temp"), TMP=str(root / "Temp"), TMPDIR=str(root / "Temp"),
               QT_QPA_PLATFORM="offscreen")

    def snapshot():
        state = {}
        for folder in watched:
            path = root / folder
            assert path.is_dir(), f"protected folder missing: {folder}"
            state.update({(folder, name): node for name, node in tree_state(path).items()})
        return state

    before = snapshot()
    child = subprocess.run([sys.executable, "-B", "-c", _child(case), str(root)],
                           env=env, cwd=root / "Prof", stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
    after = snapshot()
    diff = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert diff == {(_GAME, name) for name in case.changes}, (diff, child.stderr)
    if case.name == "real_libraries" and child.returncode == 0:
        for line in child.stdout.splitlines():
            if line.startswith("missing: "):
                pytest.skip(line)
    assert child.returncode == 0 and child.stdout.splitlines() == ["checked"], (
        child.stdout + child.stderr
    )


@pytest.fixture(scope="module")
def results(request, tmp_path_factory):
    # Run only the selected parameters, including when reproducing just one failure.
    selected = [item.callspec.params["case"] for item in request.session.items
                if getattr(item, "module", None) is request.module and hasattr(item, "callspec")]
    tmp_path = tmp_path_factory.mktemp("guard")
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {case.name: pool.submit(_run, tmp_path / str(i), case)
                   for i, case in enumerate(selected)}
    return futures


def _group(name):
    return pytest.mark.parametrize("case", [pytest.param(c, id=c.name) for c in _CASES
                                            if c.group == name])


@_group("event_matrix")
def test_event_matrix(case, results):
    results[case.name].result()


@_group("sqlite")
def test_sqlite(case, results):
    results[case.name].result()


@_group("aliases")
def test_aliases(case, results):
    results[case.name].result()


@_group("runtime_scope")
def test_runtime_scope(case, results):
    results[case.name].result()


@_group("stage")
def test_stage(case, results):
    results[case.name].result()


@_group("native_write")
def test_check_write(case, results):
    results[case.name].result()


def test_check_write_without_guard(tmp_path):
    from cdumm import fork_guard, fork_policy

    assert not fork_guard._S.installed
    assert fork_policy.check_write(tmp_path / "Pearl Abyss/slot.sav") is None


@_group("unowned_path")
def test_unowned_path(case, results):
    results[case.name].result()


def test_real_libraries(tmp_path):
    _run(tmp_path, Case("libraries", "real_libraries", """
        import contextlib
        import importlib.util
        import io
        import platform
        from concurrent.futures import ThreadPoolExecutor
        import asyncio
        with ThreadPoolExecutor(1) as workers:
            assert workers.submit(sum, [1, 2]).result() == 3
        assert asyncio.run(asyncio.sleep(0, result=4)) == 4
        assert platform.win32_ver()[1]

        import ssl
        ssl.create_default_context()
        names = ('PySide6', 'qfluentwidgets', 'lxml', 'py7zr', 'httpx')
        missing = [name for name in names if importlib.util.find_spec(name) is None]
        if 'lxml' not in missing:
            from lxml import etree
            assert etree.parse(io.BytesIO(b'<test/>')).getroot().tag == 'test'
        if 'py7zr' not in missing:
            import py7zr
            temp = Path(tempfile.gettempdir())
            assert temp == R/'Temp'
            (temp/'a.txt').write_bytes(b'test')
            with py7zr.SevenZipFile(temp/'test.7z', 'w') as archive:
                archive.write(temp/'a.txt', 'a.txt')
            with py7zr.SevenZipFile(temp/'test.7z') as archive:
                archive.extractall(path=temp/'out')
            assert (temp/'out/a.txt').read_bytes() == b'test'
        if 'httpx' not in missing:
            import httpx
        if 'PySide6' not in missing and 'qfluentwidgets' not in missing:
            from PySide6.QtWidgets import QApplication
            app = QApplication([])
            assert app.platformName() == 'offscreen'
            with contextlib.redirect_stdout(io.StringIO()):
                from qfluentwidgets import PushButton
                widget = PushButton('Test')
                assert widget.text() == 'Test'
        if not missing:
            import cdumm.gui.fluent_window
            import cdumm.gui.bug_report
            import cdumm.worker_process
            import cdumm.cli
        else:
            print('missing: ' + ', '.join(missing))
        assert not P.blocked_actions(), P.blocked_actions()
        P.check_since(0)
    """, "allow", "A.mkdir()\next(R/'Temp')"))


def _raw_sqlite_calls(tree):
    """Resolve import and assignment aliases without flagging Connection annotations."""
    modules = {"sqlite3", "_sqlite3", "sqlite3.dbapi2"}
    aliases = {}
    assignments = []
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.name in modules:
                    aliases[name.asname or name.name.split(".")[0]] = "sqlite3"
        elif isinstance(node, ast.ImportFrom) and node.module in modules:
            for name in node.names:
                if name.name == "*":
                    yield node.lineno
                aliases[name.asname or name.name] = "sqlite3." + name.name
        elif isinstance(node, ast.Assign):
            assignments.extend((t.id, node.value) for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            assignments.append((node.target.id, node.value))
        elif isinstance(node, ast.Call):
            calls.append(node)

    def resolve(expr):
        if isinstance(expr, ast.Name):
            return aliases.get(expr.id, "")
        if isinstance(expr, ast.Attribute):
            return resolve(expr.value) + "." + expr.attr
        return ""

    def forbidden(name):
        return name.endswith(".set_authorizer") or name in {
            f"{module}.{method}" for module in modules for method in ("connect", "Connection")
        }

    while True:
        before = len(aliases)
        for name, value in assignments:
            target = resolve(value)
            if target in modules or forbidden(target):
                aliases.setdefault(name, target)
        if len(aliases) == before:
            break
    for call in calls:
        if forbidden(resolve(call.func)):
            yield call.lineno


def test_sqlite_source():
    root = _SRC / "cdumm"
    found = []
    for folder, dirs, files in root.walk():
        if "_vendor" in dirs:
            dirs.remove("_vendor")
        for name in files:
            path = folder / name
            if path.suffix != ".py" or path == root / "fork_db.py":
                continue
            tree = ast.parse(path.read_bytes(), filename=str(path))
            found.extend((str(path.relative_to(root)), line) for line in _raw_sqlite_calls(tree))
    assert not found, found


def test_sqlite_aliases():
    tree = ast.parse(dedent("""
        import sqlite3 as sql
        from sqlite3 import Connection as open_db
        mod = sql
        connect = mod.connect
        connect('x')
        c = open_db('y')
        set_auth = c.set_authorizer
        set_auth(None)
    """))
    assert sorted(_raw_sqlite_calls(tree)) == [6, 7, 9]


def test_sqlite_policy_off(monkeypatch):
    import sqlite3
    from cdumm import fork_policy

    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    c = fork_policy.connect_db(":memory:", factory=sqlite3.Connection, isolation_level=None)
    assert type(c) is sqlite3.Connection and c.isolation_level is None
    c.execute("ATTACH ':memory:' AS extra")
    c.close()


def test_guard_source_contract():
    source = (_SRC / "cdumm/fork_guard.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    decide = functions["_decide"]
    assert [n for n in ast.walk(decide) if isinstance(n, ast.Return)] == [decide.body[-1]]

    def calls(function):
        return {ast.unparse(n.func): n.lineno for n in ast.walk(function) if isinstance(n, ast.Call)}

    decisions = calls(decide)
    last_grant = max(decisions["_runtime_grant"], decisions["_owned_grant"])
    assert last_grant < decisions["_link_kind"] < decisions["_require_clean_tree"]
    hook = functions["_hook"]
    # Only event dispatch, the decision and the conversion of denials to records.
    assert set(calls(hook)) == {
        "_HANDLERS.get", "event.startswith", "handler", "_decide", "_refuse", "str",
    }
    assert not any(isinstance(n, (ast.With, ast.AsyncWith)) for n in ast.walk(hook))
    for name, function in functions.items():
        if name != "_decide":
            assert not {"_owned_grant", "_runtime_grant"} & calls(function).keys()

    install = functions["install_guard"]
    registered = calls(install)["sys.addaudithook"]
    latches = {"_S.installed": install, "_S.stage_on": functions["enter_stage"]}
    latch_writes = []
    for statement in ast.walk(tree):
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                key = ast.unparse(target)
                if key in latches:
                    owner = latches[key]
                    assert owner.lineno < statement.lineno <= owner.end_lineno
                    assert isinstance(statement.value, ast.Constant) and statement.value.value is True
                    latch_writes.append(target)
    assert len(latch_writes) == len(latches)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in sys.stdlib_module_names for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in sys.stdlib_module_names
            if node.module == "os":
                assert not any(a.name.startswith(("env", "getenv")) for a in node.names)
        if isinstance(node, ast.Attribute) and node.attr in {"environ", "environb", "getenv", "getenvb"}:
            assert install.lineno < node.lineno < registered
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_known_local_appdata":
            assert install.lineno < node.lineno < registered
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert not any(word in node.name for word in (
                "reset", "uninstall", "disable", "leave_stage", "bypass", "for_tests", "turn_off",
            ))
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if ast.unparse(node) in latches:
                assert node in latch_writes
    assert "CDUMM_FORK_POLICY" not in source
    assert "_active" not in source
    assert len({c.name for c in _CASES}) == len(_CASES)
    assert {c.group for c in _CASES} == {
        "event_matrix", "aliases", "runtime_scope", "stage", "unowned_path", "sqlite", "native_write",
    }
