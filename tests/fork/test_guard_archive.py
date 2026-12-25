"""Archive preflight, target and post-unpack tree checks under fork_guard."""
from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.fork.test_guard import Case, _SRC, _run

_HELPERS = """
import io, sqlite3, struct, types, zipfile, zlib
import py7zr
from cdumm.engine.safe_extract import (
    UnsafeArchivePathError,
    safe_extract_7z,
    safe_extract_zip,
)
from cdumm.engine.import_handler import _extractall_collapsing_wrapper
from cdumm.engine import mod_companions

ext(X)
ARC = X / 'arc'
ARC.mkdir(exist_ok=True)
PolicyRefusal = P.PolicyRefusal
BS = chr(92)
NUL = chr(0)
BEL = chr(7)
LF = chr(10)
SUP1 = chr(0x00B9)
SUP2 = chr(0x00B2)
UML = 'R' + chr(0x00FC) + 'stung/Gr' + chr(0x00F6) + chr(0x00DF) + 'e_' + chr(0x00E4) + chr(0x00F6) + chr(0x00FC) + chr(0x00DF) + '.json'
JPN = chr(0x30AD) + chr(0x30E3) + chr(0x30E9) + '/' + chr(0x6B66) + chr(0x5668) + '_' + chr(0x30C6) + chr(0x30B9) + chr(0x30C8) + '.dds'
SHARP = 'stra' + chr(0x00DF) + 'e.txt'

def make_zip(name, members):
    p = ARC / name
    with zipfile.ZipFile(p, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for item in members:
            mname = item[0]
            data = item[1] if len(item) > 1 else None
            mode = item[2] if len(item) > 2 else None
            flags = item[3] if len(item) > 3 else 0
            zi = zipfile.ZipInfo('placeholder')
            zi.filename = mname
            zi.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                zi.create_system = 3 if (mode >> 16) else 0
                zi.external_attr = mode
            elif mname.endswith(('/', BS)):
                zi.external_attr = 0x10
            zf.writestr(zi, b'' if data is None else data)
            if flags:
                zf.filelist[-1].flag_bits |= flags
    return p

def make_7z(name, members, *, password=None):
    p = ARC / name
    stage = ARC / (name + '_stage')
    stage.mkdir(exist_ok=True)
    with py7zr.SevenZipFile(p, 'w', password=password) as zf:
        for idx, item in enumerate(members):
            mname, data, kind = (item + (None, ''))[:3]
            if kind == 'dir':
                d = stage / 'empty_dir'
                d.mkdir(exist_ok=True)
                zf.write(d, mname)
            else:
                zf.writestr(b'x' if data is None else data, f'slot_{idx}')
                zf.files.files_list[-1]['filename'] = mname
                if kind == 'symlink':
                    zf.files.files_list[-1]['attributes'] = ((0o120777 << 16) | 0x8000 | 0x400)
                elif kind == 'junction':
                    zf.files.files_list[-1]['attributes'] = 0x410
    return p

def expect_refused_zip(arc, dest=None, *, wrapper_stem=None, msg_part=None):
    target = X / ('out_' + arc.stem) if dest is None else dest
    existed = target.exists()
    before_items = sorted(p.name for p in target.iterdir()) if existed and target.is_dir() else None
    try:
        with zipfile.ZipFile(arc, 'r') as zf:
            if wrapper_stem is not None:
                _extractall_collapsing_wrapper(zf, target, wrapper_stem)
            else:
                safe_extract_zip(zf, target)
    except PolicyRefusal:
        raise
    except UnsafeArchivePathError as exc:
        if msg_part is not None:
            assert msg_part in str(exc), str(exc)
    else:
        raise AssertionError(f'expected UnsafeArchivePathError for {arc.name}')
    if existed:
        assert target.exists()
        if before_items is not None:
            assert sorted(p.name for p in target.iterdir()) == before_items
    else:
        assert not target.exists(), f'dest left behind: {target}'

def expect_refused_7z(arc, dest=None, *, msg_part=None):
    target = X / ('out7z_' + arc.stem) if dest is None else dest
    existed = target.exists()
    before_items = sorted(p.name for p in target.iterdir()) if existed and target.is_dir() else None
    try:
        with py7zr.SevenZipFile(arc, 'r') as zf:
            safe_extract_7z(zf, target)
    except PolicyRefusal:
        raise
    except UnsafeArchivePathError as exc:
        if msg_part is not None:
            assert msg_part in str(exc), str(exc)
    else:
        raise AssertionError(f'expected UnsafeArchivePathError for {arc.name}')
    if existed:
        assert target.exists()
        if before_items is not None:
            assert sorted(p.name for p in target.iterdir()) == before_items
    else:
        assert not target.exists(), f'dest left behind: {target}'
"""


def _case(group: str, name: str, action: str, outcome: str = "allow", prepare: str = "") -> Case:
    full_prep = _HELPERS + (chr(10) + prepare if prepare else "")
    return Case(group, name, action, outcome=outcome, prepare=full_prep)


_CASES = [
    # Point 1: invalid names in zip and 7z, plus post-strip checks.
    _case("refuse_names", "zip_empty_name", """
        arc = make_zip('empty.zip', [('', b'a')])
        expect_refused_zip(arc)
    """),
    _case("refuse_names", "zip_nul_and_ctrl", """
        arc = make_zip('ctrl.zip', [('ok.txt', b'1'), ('bad' + BEL + '.txt', b'2')])
        expect_refused_zip(arc)
        arc2 = make_zip('nullbyte.zip', [('ok.txt', b'1')])
        with zipfile.ZipFile(arc2, 'r') as zf:
            zf.infolist()[0].filename = 'bad' + NUL + '.txt'
            dest = X / 'out_nul'
            try:
                safe_extract_zip(zf, dest)
            except UnsafeArchivePathError:
                pass
            else:
                raise AssertionError('expected NUL refusal')
            assert not dest.exists()
    """),
    _case("refuse_names", "7z_nul_and_ctrl", """
        expect_refused_7z(make_7z('ctrl.7z', [('ok.txt', b'1'), ('a' + LF + 'b.txt', b'2')]))
    """),
    _case("refuse_names", "zip_leading_slashes", """
        expect_refused_zip(make_zip('lead_f.zip', [('/abs.txt', b'1')]))
        expect_refused_zip(make_zip('lead_b.zip', [(BS + 'abs.txt', b'1')]))
        expect_refused_zip(make_zip('unc.zip', [(BS + BS + 'srv' + BS + 'share' + BS + 'x.txt', b'1')]))
    """),
    _case("refuse_names", "7z_leading_slashes", """
        expect_refused_7z(make_7z('lead_f.7z', [('/abs.txt', b'1')]))
        expect_refused_7z(make_7z('lead_b.7z', [(BS + 'abs.txt', b'1')]))
        expect_refused_7z(make_7z('unc.7z', [('//srv/share/x.txt', b'1')]))
    """),
    _case("refuse_names", "zip_drive_and_colon", """
        expect_refused_zip(make_zip('drv1.zip', [('C:/evil.txt', b'1')]))
        expect_refused_zip(make_zip('drv2.zip', [('C:evil.txt', b'1')]))
        for name in ('C:x', 'C:/x'):
            expect_refused_zip(make_zip('Mod.zip', [('Mod/' + name, b'1')]), wrapper_stem='Mod')
        dirty = make_zip('mac.zip', [('sub/a.txt:stream', b'1'), ('Part: 2.json', b'2')])
        with zipfile.ZipFile(dirty) as zf:
            safe_extract_zip(zf, X / 'mac')
        assert (X / 'mac/sub/a.txt_stream').read_bytes() == b'1'
        assert (X / 'mac/Part_ 2.json').read_bytes() == b'2'
        expect_refused_zip(make_zip('collision.zip', [('file:x', b'1'), ('file_x', b'2')]))
    """),
    _case("refuse_names", "7z_drive_and_colon", """
        expect_refused_7z(make_7z('drv1.7z', [('C:/evil.txt', b'1')]))
        expect_refused_7z(make_7z('drv2.7z', [('C:evil.txt', b'1')]))
        expect_refused_7z(make_7z('ads.7z', [('sub/a.txt:stream', b'1')]))
    """),
    _case("refuse_names", "zip_dotdot", """
        expect_refused_zip(make_zip('dd1.zip', [('ok.txt', b'1'), ('../up.txt', b'2')]))
        expect_refused_zip(make_zip('dd2.zip', [('a/b/../../../up.txt', b'2')]))
    """),
    _case("refuse_names", "7z_dotdot", """
        expect_refused_7z(make_7z('dd1.7z', [('ok.txt', b'1'), ('sub/../../up.txt', b'2')]))
    """),
    _case("refuse_names", "zip_reserved_devices", """
        expect_refused_zip(make_zip('res1.zip', [('CON', b'1')]))
        expect_refused_zip(make_zip('res2.zip', [('sub/nul.txt', b'1')]))
        expect_refused_zip(make_zip('res3.zip', [('com' + SUP1 + '.ini', b'1')]))
        expect_refused_zip(make_zip('res4.zip', [('CONIN$', b'1')]))
    """),
    _case("refuse_names", "7z_reserved_devices", """
        expect_refused_7z(make_7z('res1.7z', [('prn', b'1')]))
        expect_refused_7z(make_7z('res2.7z', [('sub/LPT1.json', b'1')]))
        expect_refused_7z(make_7z('res3.7z', [('COM' + SUP2 + '.txt', b'1')]))
    """),
    _case("working", "zip_double_separator_after_wrapper", """
        for i, sep in enumerate(('/', BS)):
            arc = make_zip(f'Mod{i}.zip', [('Mod/ok.json', b'{}'), ('Mod/' + sep + 'x.txt', b'1')])
            with zipfile.ZipFile(arc) as zf:
                _extractall_collapsing_wrapper(zf, X / f'mod{i}', 'Mod')
            assert sorted(p.name for p in (X / f'mod{i}').iterdir()) == ['ok.json', 'x.txt']
    """),

    # Point 2 & 3: zip cleaning + clashes vs 7z raw refusal + clashes.
    _case("clashes", "zip_clean_clash", """
        arc1 = make_zip('clean_clash.zip', [('a?b.txt', b'1'), ('a*b.txt', b'2')])
        expect_refused_zip(arc1)
        arc2 = make_zip('dot_clash.zip', [('readme.', b'1'), ('readme ', b'2')])
        expect_refused_zip(arc2)
    """),
    _case("clashes", "7z_dirty_names_refused", """
        expect_refused_7z(make_7z('qmark.7z', [('a?b.txt', b'1')]))
        expect_refused_7z(make_7z('trail_dot.7z', [('readme.', b'1')]))
        expect_refused_7z(make_7z('trail_space.7z', [('sub /a.txt', b'1')]))
    """),
    _case("clashes", "zip_file_clashes_and_dir_conflict", """
        expect_refused_zip(make_zip('dup.zip', [('a.txt', b'1'), ('a.txt', b'2')]))
        expect_refused_zip(make_zip('case.zip', [('UI/Menu.dds', b'1'), ('ui/menu.dds', b'2')]))
        expect_refused_zip(make_zip('sharp.zip', [(SHARP, b'1'), ('STRASSE.TXT', b'2')]))
        expect_refused_zip(make_zip('f_then_d.zip', [('ui', b'1'), ('ui/a.txt', b'2')]))
        expect_refused_zip(make_zip('d_then_f.zip', [('ui/a.txt', b'1'), ('UI', b'2')]))
    """),
    _case("clashes", "7z_file_clashes_and_dir_conflict", """
        expect_refused_7z(make_7z('dup.7z', [('a.txt', b'1'), ('a.txt', b'2')]))
        expect_refused_7z(make_7z('case.7z', [('UI/Menu.dds', b'1'), ('ui/menu.dds', b'2')]))
        expect_refused_7z(make_7z('f_then_d.7z', [('ui', b'1'), ('ui/a.txt', b'2')]))
        expect_refused_7z(make_7z('d_then_f.7z', [('ui/a.txt', b'1'), ('UI', b'2')]))
    """),

    # Point 5 & 6: links, special modes, OneDrive reparse bit, encrypted archives.
    _case("links_and_enc", "zip_links_and_special_modes", """
        expect_refused_zip(make_zip('sym.zip', [('ok.txt', b'1'), ('lnk', b'target', (0o120777 << 16))]))
        expect_refused_zip(make_zip('fifo.zip', [('ok.txt', b'1'), ('pipe', b'', (0o010600 << 16))]))
        expect_refused_zip(make_zip('chr.zip', [('dev', b'', (0o020600 << 16))]))
    """),
    _case("links_and_enc", "7z_links", """
        arc_sym = make_7z('sym.7z', [('ok.txt', b'1'), ('lnk', b'ok.txt', 'symlink')])
        expect_refused_7z(arc_sym)

        class FakeInfo:
            def __init__(self, filename, is_junction=False):
                self.filename = filename
                self.is_directory = False
                self.is_symlink = False
                self.is_junction = is_junction
        class Fake7z:
            password_protected = False
            def needs_password(self): return False
            def list(self): return [FakeInfo('ok.txt'), FakeInfo('junc', is_junction=True)]
            def extractall(self, path=None): raise AssertionError('must not extract')
        dest = X / 'out_junc7z'
        try:
            safe_extract_7z(Fake7z(), dest)
        except UnsafeArchivePathError:
            pass
        else:
            raise AssertionError('expected junction refusal')
        assert not dest.exists()
    """),
    _case("links_and_enc", "zip_encrypted", """
        arc = make_zip('enc.zip', [('plain.txt', b'1'), ('secret.txt', b'2', None, 0x1)])
        expect_refused_zip(arc, msg_part='This archive is password protected.')
    """),
    _case("links_and_enc", "7z_encrypted", """
        arc = make_7z('enc.7z', [('secret.txt', b'hello')], password='pw')
        expect_refused_7z(arc, msg_part='This archive is password protected.')
    """),

    # Protected targets -> PolicyRefusal with 1 record, nothing changed.
    _case("targets", "protected_saves_zip", """
        arc = make_zip('good.zip', [('a.txt', b'1')])
        with zipfile.ZipFile(arc, 'r') as zf:
            safe_extract_zip(zf, S)
    """, outcome="deny"),
    _case("targets", "protected_game_zip", """
        arc = make_zip('empty_ok.zip', [])
        with zipfile.ZipFile(arc, 'r') as zf:
            safe_extract_zip(zf, G)
    """, outcome="deny"),
    _case("targets", "protected_saves_7z", """
        arc = make_7z('good.7z', [('a.txt', b'1')])
        with py7zr.SevenZipFile(arc, 'r') as zf:
            safe_extract_7z(zf, S)
    """, outcome="deny"),
    _case("targets", "protected_game_7z", """
        arc = make_7z('good2.7z', [('a.txt', b'1')])
        with py7zr.SevenZipFile(arc, 'r') as zf:
            safe_extract_7z(zf, G)
    """, outcome="deny"),

    # Target not empty; target is a junction.
    _case("targets", "target_not_empty", """
        non_empty = X / 'already_used'
        non_empty.mkdir()
        (non_empty / 'keep.txt').write_bytes(b'stay')
        expect_refused_zip(make_zip('ok.zip', [('new.txt', b'1')]), dest=non_empty)
        expect_refused_7z(make_7z('ok.7z', [('new.txt', b'1')]), dest=non_empty)
        assert (non_empty / 'keep.txt').read_bytes() == b'stay'
    """),
    _case("targets", "target_is_junction", """
        real_empty = X / 'real_empty'
        real_empty.mkdir()
        jdest = X / 'jdest'
        _winapi.CreateJunction(str(real_empty), str(jdest))
        try:
            with zipfile.ZipFile(make_zip('okj.zip', [('a.txt', b'1')]), 'r') as zf:
                safe_extract_zip(zf, jdest)
        except UnsafeArchivePathError:
            pass
        else:
            raise AssertionError('expected junction target refusal for zip')
        try:
            with py7zr.SevenZipFile(make_7z('okj.7z', [('a.txt', b'1')]), 'r') as zf:
                safe_extract_7z(zf, jdest)
        except UnsafeArchivePathError:
            pass
        else:
            raise AssertionError('expected junction target refusal for 7z')
        assert list(real_empty.iterdir()) == []
    """),

    # Must still work: nested, unicode, >260 path, empty dir, mixed folder case, stripped wrapper, 7z, OneDrive bit, companions.
    _case("working", "valid_zip_features", """
        long_seg = 'd' * 90
        long_rel = f'{long_seg}/{long_seg}/{long_seg}/leaf_over_260.paa'
        arc = make_zip('features.zip', [
            ('nested/a/b/file.bin', b'nested'),
            ('nested' + BS + 'a//./sibling.bin', b'norm'),
            (UML, b'de'),
            (JPN, b'jp'),
            (long_rel, b'longdata'),
            ('empty_folder/', None),
            ('UI/first.dds', b'1'),
            ('ui/second.dds', b'2'),
            ('dirty?name.txt ', b'cleaned'),
            ('onedrive.txt', b'cloud', 0x420),
        ])
        dest = X / 'valid_out'
        with zipfile.ZipFile(arc, 'r') as zf:
            safe_extract_zip(zf, dest)
        assert (dest / 'nested/a/b/file.bin').read_bytes() == b'nested'
        assert (dest / 'nested/a/sibling.bin').read_bytes() == b'norm'
        assert (dest / UML).read_bytes() == b'de'
        assert (dest / JPN).read_bytes() == b'jp'
        long_full = dest / long_rel
        assert len(str(long_full)) > 260
        from cdumm.engine.safe_extract import win_long_path
        with open(win_long_path(long_full), 'rb') as fh:
            assert fh.read() == b'longdata'
        assert (dest / 'empty_folder').is_dir()
        assert (dest / 'UI/first.dds').read_bytes() == b'1'
        assert (dest / 'UI/second.dds').read_bytes() == b'2'
        assert (dest / 'dirty_name.txt').read_bytes() == b'cleaned'
        assert (dest / 'onedrive.txt').read_bytes() == b'cloud'
    """),
    _case("working", "valid_stripped_wrapper_and_7z_and_companions", """
        warc = make_zip('CoolMod.zip', [
            ('CoolMod/', None),
            ('CoolMod/CoolMod.json', b'{"format": 3}'),
            ('CoolMod/sub/data.bin', b'ok'),
        ])
        wdest = X / 'wrapped_out'
        wdest.mkdir()
        with zipfile.ZipFile(warc, 'r') as zf:
            _extractall_collapsing_wrapper(zf, wdest, 'CoolMod')
        assert (wdest / 'CoolMod.json').read_bytes() == b'{"format": 3}'
        assert (wdest / 'sub/data.bin').read_bytes() == b'ok'
        assert not (wdest / 'CoolMod').exists()

        s7 = make_7z('normal.7z', [
            ('nested/sub/item.bin', b'7zdata'),
            (UML, b'utf8'),
            (JPN, b'jp7z'),
            ('UI/a.dds', b'a'),
            ('ui/b.dds', b'b'),
            ('empty_dir', None, 'dir'),
        ])
        dest7 = X / 'out_normal7z'
        with py7zr.SevenZipFile(s7, 'r') as zf:
            safe_extract_7z(zf, dest7)
        assert (dest7 / 'nested/sub/item.bin').read_bytes() == b'7zdata'
        assert (dest7 / UML).read_bytes() == b'utf8'
        assert (dest7 / JPN).read_bytes() == b'jp7z'
        assert (dest7 / 'UI/a.dds').read_bytes() == b'a'
        assert (dest7 / 'UI/b.dds').read_bytes() == b'b'
        assert (dest7 / 'empty_dir').is_dir()

        # mod_companions.update_target refuses bad/unreadable archives via names_ok
        con = P.connect_db(':memory:')
        con.execute(
            'CREATE TABLE mod_companions (primary_id INT, kind TEXT, file TEXT, '
            'title TEXT, mod_id INT, refused INT, switched_off INT)'
        )
        con.execute("INSERT INTO mod_companions VALUES (1, 'files', '', '', 1, 0, 0)")
        con.execute("INSERT INTO mod_companions VALUES (1, 'f3', 'p.field.json', 'P', 2, 0, 0)")
        db = types.SimpleNamespace(connection=con)

        good_drop = make_zip('good_drop.zip', [('p.field.json', b'{"format": 3}')])
        bad_drop = make_zip('bad_drop.zip', [('p.field.json', b'{"format": 3}'), ('../escape.txt', b'x')])
        broken_drop = ARC / 'broken.zip'
        broken_drop.write_bytes(b'not a zip')
        plain_json = ARC / 'p.field.json'
        plain_json.write_bytes(b'{"format": 3}')

        assert mod_companions.update_target(db, 1, good_drop) == 2
        assert mod_companions.update_target(db, 1, bad_drop) == 1
        assert mod_companions.update_target(db, 1, broken_drop) == 1
        assert mod_companions.update_target(db, 1, plain_json) == 2
        assert mod_companions.update_target(db, 1, ARC) in (1, 2)
    """),

    # Broken mid-unpack & post-extract check_tree verification: nothing left behind.
    _case("cleanup_and_tree", "broken_mid_zip", """
        arc = make_zip('mid_corrupt.zip', [
            ('first.txt', b' intact first file '),
            ('second.txt', b'B' * 4096),
        ])
        raw = bytearray(arc.read_bytes())
        with zipfile.ZipFile(arc, 'r') as zf:
            second = zf.infolist()[1]
            bad_crc = struct.pack('<I', (second.CRC ^ 0xFFFFFFFF) & 0xFFFFFFFF)
            orig_crc = struct.pack('<I', second.CRC)
        idx = raw.find(orig_crc)
        while idx != -1:
            raw[idx:idx + 4] = bad_crc
            idx = raw.find(orig_crc, idx + 4)
        arc.write_bytes(bytes(raw))

        dest_new = X / 'mid_zip_new'
        try:
            with zipfile.ZipFile(arc, 'r') as zf:
                safe_extract_zip(zf, dest_new)
        except zipfile.BadZipFile:
            pass
        else:
            raise AssertionError('expected BadZipFile')
        assert not dest_new.exists(), 'dest_new should be removed on mid-archive error'

        dest_existing = X / 'mid_zip_existing'
        dest_existing.mkdir()
        try:
            with zipfile.ZipFile(arc, 'r') as zf:
                safe_extract_zip(zf, dest_existing)
        except zipfile.BadZipFile:
            pass
        else:
            raise AssertionError('expected BadZipFile')
        assert dest_existing.is_dir() and list(dest_existing.iterdir()) == []
    """),
    _case("cleanup_and_tree", "broken_mid_7z", """
        arc = make_7z('mid_corrupt.7z', [
            ('first.txt', b'first'),
            ('second.bin', os.urandom(65536)),
        ])
        raw = bytearray(arc.read_bytes())
        for i in range(48, 64):
            raw[i] ^= 0xFF
        arc.write_bytes(bytes(raw))

        dest_new = X / 'mid_7z_new'
        try:
            with py7zr.SevenZipFile(arc, 'r') as zf:
                assert len(zf.list()) == 2
                safe_extract_7z(zf, dest_new)
        except Exception as exc:
            assert not isinstance(exc, PolicyRefusal)
        else:
            raise AssertionError('expected corrupted 7z extraction failure')
        assert not dest_new.exists(), 'dest_new should be removed on mid-7z error'
    """),
    _case("cleanup_and_tree", "check_tree_catches_mismatch_and_link", """
        class SneakyInfo:
            def __init__(self, filename):
                self.filename = filename
                self.is_directory = False
                self.is_symlink = False
                self.is_junction = False

        class SneakyExtra7z:
            password_protected = False
            def needs_password(self): return False
            def list(self): return [SneakyInfo('expected.txt')]
            def extractall(self, path=None):
                p = Path(path)
                (p / 'expected.txt').write_bytes(b'1')
                (p / 'unlisted.txt').write_bytes(b'2')

        dest1 = X / 'sneaky_extra'
        dest1.mkdir()
        try:
            safe_extract_7z(SneakyExtra7z(), dest1)
        except UnsafeArchivePathError:
            pass
        else:
            raise AssertionError('expected check_tree to catch unlisted file')
        assert dest1.is_dir() and list(dest1.iterdir()) == []

        target_dir = X / 'sneaky_target'
        target_dir.mkdir()
        (target_dir / 'keep.txt').write_bytes(b'intact')

        class SneakyJunction7z:
            password_protected = False
            def needs_password(self): return False
            def list(self):
                i = SneakyInfo('sub')
                i.is_directory = True
                return [i]
            def extractall(self, path=None):
                _winapi.CreateJunction(str(target_dir), str(Path(path) / 'sub'))

        dest2 = X / 'sneaky_junc'
        try:
            safe_extract_7z(SneakyJunction7z(), dest2)
        except UnsafeArchivePathError:
            pass
        else:
            raise AssertionError('expected check_tree to catch materialized junction')
        assert not dest2.exists()
        assert (target_dir / 'keep.txt').read_bytes() == b'intact'
    """),
]


@pytest.fixture(scope="module")
def results(request, tmp_path_factory):
    selected = [
        item.callspec.params["case"]
        for item in request.session.items
        if getattr(item, "module", None) is request.module and hasattr(item, "callspec")
        and "case" in item.callspec.params
    ]
    tmp_path = tmp_path_factory.mktemp("guard_archive")
    with ThreadPoolExecutor(max_workers=6) as pool:
        return {
            case.name: pool.submit(_run, tmp_path / str(i), case)
            for i, case in enumerate(selected)
        }


def _group(name: str):
    return pytest.mark.parametrize(
        "case", [pytest.param(c, id=c.name) for c in _CASES if c.group == name]
    )


@_group("refuse_names")
def test_refuse_names(case, results):
    results[case.name].result()


@_group("clashes")
def test_clashes(case, results):
    results[case.name].result()


@_group("links_and_enc")
def test_links_and_encrypted(case, results):
    results[case.name].result()


@_group("targets")
def test_targets(case, results):
    results[case.name].result()


@_group("working")
def test_working_archives(case, results):
    results[case.name].result()


@_group("cleanup_and_tree")
def test_cleanup_and_tree(case, results):
    results[case.name].result()


def test_8dot3_short_name_collision(tmp_path):
    probe = tmp_path / "probe_8dot3"
    probe.mkdir()
    (probe / "longfilename.txt").write_bytes(b"probe")
    if not (probe / "LONGFI~1.TXT").exists():
        pytest.skip("8.3 short names are disabled on this volume")

    case = _case("8dot3", "zip_8dot3_collision", """
        arc = make_zip('short83.zip', [
            ('longfilename.txt', b'first'),
            ('LONGFI~1.TXT', b'second'),
        ])
        dest = X / 'out_83'
        dest.mkdir()
        expect_refused_zip(arc, dest=dest)
        assert list(dest.iterdir()) == []
    """)
    _run(tmp_path / "run_8dot3", case)


@pytest.mark.parametrize("name", [
    "dMm.EXE", "sub/DMM.exe", r"sub\BIN64\CrimsonDesert.EXE",
    "DMM.exe/a", "sub/bin64/CrimsonDesert.exe/a",
])
@pytest.mark.parametrize("clean", [True, False])
def test_marker_names(name, clean):
    from cdumm import fork_archive
    from cdumm.engine.safe_extract import UnsafeArchivePathError

    for prefix in ("", "Mod/"):
        with pytest.raises(UnsafeArchivePathError, match="mod manager or the game itself"):
            fork_archive.check_names([(prefix + name, False, False, False)],
                                     strip=prefix, clean=clean)
    for ordinary in ("DMM.exe.txt", "CrimsonDesert.exe", "bin64/sub/CrimsonDesert.exe"):
        assert fork_archive.check_names([(ordinary, False, False, False)], clean=clean)


@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("root", ["./", ".\\", "/", ".//./"])
def test_entry_for_the_archive_root_is_no_member(root, clean):
    # Some tools store the packed folder itself. It adds nothing to unpack.
    from cdumm.fork_archive import check_names

    assert check_names([(root, True, False, False), ("a.txt", False, False, False)],
                       clean=clean) == {"a.txt": False}


@pytest.mark.parametrize("name, is_dir", [
    ("./", False), ("", True), ("../", True), ("./../", True), ("/a/", True), ("C:/", True),
])
def test_only_the_root_folder_itself_is_skipped(name, is_dir):
    from cdumm.engine.safe_extract import UnsafeArchivePathError
    from cdumm.fork_archive import check_names

    with pytest.raises(UnsafeArchivePathError):
        check_names([(name, is_dir, False, False)])


@pytest.mark.parametrize("strip", [None, "Mod/"])
def test_real_zip_with_a_root_entry(tmp_path, strip):
    import zipfile
    from cdumm.fork_archive import unpack_zip

    names = ["./", "./Mod/", "./Mod/a.txt"] if strip is None else ["./", "Mod/", "Mod/a.txt"]
    with zipfile.ZipFile(tmp_path / "m.zip", "w") as archive:
        for name in names:
            archive.writestr(name, b"" if name.endswith("/") else b"1")
    with zipfile.ZipFile(tmp_path / "m.zip") as archive:
        unpack_zip(archive, tmp_path / "out", strip=strip)
    found = sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*"))
    assert found == (["Mod", "Mod/a.txt"] if strip is None else ["a.txt"])


# Written by Windows itself with "tar -a -cf Voices.7z -C folder .", which stores
# ./readme.txt, ./0008/0.paz, ./empty, ./0008 and the folder as ".".
_TAR_7Z = (
    "N3q8ryccAAM/jdUWrgAAAAAAAAAiAAAAAAAAANXKdf4AORlISGbSTMhrYbBkVZRx///4hOAAAACBMweuD89dLwwHyEOA"
    "g4Fb/6x2z3g/Dmy7/bUF4abnMFAQkreE5tKEp0HT3y6VLBiRioi5OhiGblprdZEaFNZt32EMZryWa2eN0ovAayTGSpN/"
    "PCeiTufns8brK1WgdH33zHjYfPDZtwmnTWl0r/DdliIky6y9Rr6QivR8YlbwWKcDOqbpGusfXsoVwxWrm0g//5+VgAAX"
    "BhYBCYCYAAcLAQABIwMBAQVdAACAAAyBJwoBA+lFugAA")


@pytest.mark.parametrize("inner", [False, True])
@pytest.mark.parametrize("made_by", ["tar.exe", "py7zr"])
def test_real_7z_with_a_root_entry(tmp_path, made_by, inner):
    """py7zr itself refuses the entry. The rest is unpacked, folders without a file as well."""
    import base64

    import py7zr

    from cdumm.engine.import_handler import _extract_nested_archives
    from cdumm.engine.safe_extract import safe_extract_7z

    source = tmp_path / "stage" / "Voices.7z"
    source.parent.mkdir()
    expected = {"readme.txt": b"read me", "0008": None, "0008/0.paz": b"hello", "empty": None}
    if made_by == "tar.exe":
        source.write_bytes(base64.b64decode(_TAR_7Z))
    else:
        for name in ("folder/0008", "folder/empty"):
            (tmp_path / name).mkdir(parents=True)
        for name, data in expected.items():
            if data is not None:
                (tmp_path / "folder" / name).write_bytes(data)
        with py7zr.SevenZipFile(source, "w") as zf:
            zf.writeall(tmp_path / "folder", ".")
    with py7zr.SevenZipFile(source) as zf:
        assert "." in zf.getnames()
        if not inner:
            safe_extract_7z(zf, source.parent / "Voices")
    if inner:
        _extract_nested_archives(source.parent)
        assert not source.exists()
    found = {p.relative_to(source.parent / "Voices").as_posix(): p.read_bytes() if p.is_file() else None
             for p in (source.parent / "Voices").rglob("*")}
    assert found == expected


@pytest.mark.parametrize("extra", [
    "Sample/./", "Sample//", "Sample//a.txt", "Sample/./a.txt", "Sample/.//./a.txt",
])
def test_entries_inside_the_wrapper_as_upstream(tmp_path, monkeypatch, extra):
    """Empty and "." parts add nothing to a name, whether or not the wrapper goes."""
    import zipfile

    from cdumm.engine.import_handler import _extractall_collapsing_wrapper

    with zipfile.ZipFile(tmp_path / "Sample.zip", "w") as zf:
        for name in ("Sample/", extra, "Sample/data/file.txt"):
            zf.writestr(name, b"" if name.endswith("/") else name.encode())
    found = {}
    for policy in "01":
        monkeypatch.setenv("CDUMM_FORK_POLICY", policy)
        out = tmp_path / policy
        with zipfile.ZipFile(tmp_path / "Sample.zip") as zf:
            _extractall_collapsing_wrapper(zf, out, "Sample")
        found[policy] = {p.relative_to(out).as_posix(): p.read_bytes()
                         for p in out.rglob("*") if p.is_file()}
    assert set(found["0"]) == {"data/file.txt"} | ({"a.txt"} if extra.endswith("a.txt") else set())
    assert found["1"] == found["0"]


@pytest.mark.parametrize("name", [
    "Sample/../x", "Sample//../x", "Sample/./../x", "/Sample/x", "//Sample/x", "C:/Sample/x",
    "Sample/C:/x", "Sample//C:/x", "Sample/./C:x", "Sample", "Sample/.", "Sample//.",
])
def test_wrapper_hides_no_bad_file_name(name):
    from cdumm.engine.safe_extract import UnsafeArchivePathError
    from cdumm.fork_archive import check_names

    with pytest.raises(UnsafeArchivePathError):
        check_names([(name, False, False, False)], strip="Sample/")


def test_policy_off_does_not_use_fork_archive(tmp_path):
    script = """
import importlib.abc, os, sqlite3, sys, types, zipfile
from pathlib import Path
import py7zr

assert os.environ.get("CDUMM_FORK_POLICY") == "0"

class PoisonArchiveFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "cdumm.fork_archive" or fullname.endswith(".fork_archive"):
            raise AssertionError("fork_archive imported while policy is off")
        return None

sys.meta_path.insert(0, PoisonArchiveFinder())

from cdumm import fork_policy
assert fork_policy.enabled() is False

from cdumm.engine.safe_extract import safe_extract_7z, safe_extract_zip
from cdumm.engine.import_handler import _extractall_collapsing_wrapper
from cdumm.engine import mod_companions

root = Path(sys.argv[1])
zpath = root / "Sample.zip"
with zipfile.ZipFile(zpath, "w") as zf:
    zf.writestr("Sample/Sample.json", '{"format": 3}')
with zipfile.ZipFile(zpath, "r") as zf:
    safe_extract_zip(zf, root / "out_zip")
with zipfile.ZipFile(zpath, "r") as zf:
    _extractall_collapsing_wrapper(zf, root / "out_wrap", "Sample")

s7path = root / "Sample.7z"
with py7zr.SevenZipFile(s7path, "w") as zf:
    zf.writestr(b'{"format": 3}', "Sample.json")
with py7zr.SevenZipFile(s7path, "r") as zf:
    safe_extract_7z(zf, root / "out_7z")

con = sqlite3.connect(":memory:")
con.execute(
    "CREATE TABLE mod_companions (primary_id INT, kind TEXT, file TEXT, "
    "title TEXT, mod_id INT, refused INT, switched_off INT)"
)
con.execute("INSERT INTO mod_companions VALUES (1, 'files', '', '', 1, 0, 0)")
con.execute("INSERT INTO mod_companions VALUES (1, 'f3', 'Sample.json', '', 2, 0, 0)")
db = types.SimpleNamespace(connection=con)
assert mod_companions.update_target(db, 1, s7path) == 2

assert "cdumm.fork_archive" not in sys.modules
print("policy_off_ok")
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDUMM_", "PYTHON"))}
    env.update(
        CDUMM_FORK_POLICY="0",
        PYTHONPATH=str(_SRC),
        PYTHONIOENCODING="utf-8",
        QT_QPA_PLATFORM="offscreen",
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", script, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0 and proc.stdout.strip() == "policy_off_ok", (
        proc.stdout + proc.stderr
    )
