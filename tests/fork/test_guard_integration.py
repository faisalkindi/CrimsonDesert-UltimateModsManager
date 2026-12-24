"""Compiled writes must reach the same policy as Python file operations."""
from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

from tests.fork.test_guard import Case, _run


def test_restore_timestamps(tmp_path):
    _run(tmp_path, Case("integration", "restore", """
        from cdumm.archive.paz_repack import _save_timestamps

        def times(path):
            s = path.stat()
            return s.st_birthtime_ns, s.st_atime_ns, s.st_mtime_ns

        A.mkdir()
        own = A/'own.paz'
        own.write_bytes(b'archive')
        os.utime(own, (1234567000, 1234567001))
        original = times(own)
        restore = _save_timestamps(str(own))
        os.utime(own, (1234567010, 1234567011))
        assert times(own) != original
        restore()
        assert times(own) == original

        protected = G/'0008/0.paz'
        before = times(protected)
        real = ctypes.WinDLL('kernel32', use_last_error=True)
        create = real.CreateFileW
        def read_only(path, access, *args):
            assert access == 0x80000000, 'write handle requested before refusal'
            return create(path, access, *args)
        real.CreateFileW = read_only
        ctypes.WinDLL = lambda *args, **kwargs: real
        try:
            _save_timestamps(str(protected))()
        finally:
            assert times(protected) == before
    """, "deny"))


_GUI = """
import contextlib, io
from unittest.mock import Mock, patch
with contextlib.redirect_stdout(io.StringIO()):
    from cdumm.gui.pages import game_data_page as page
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage, QColor, QPainter
app = QApplication.instance() or QApplication([])
A.mkdir(exist_ok=True)
img = QImage(11, 9, QImage.Format.Format_RGBA8888)
img.fill(QColor(23, 101, 44, 93))
meta = Mock()
meta.text.return_value = 'info'
ui = page.QWidget()
ui._pv_qimage = img
ui._preview_name = 'preview'
ui._pv_meta = meta
ui._set_status = Mock()

def save(path):
    with patch.object(page.QFileDialog, 'getSaveFileName', return_value=(str(path), '')):
        page.GameDataPage._on_save_image(ui)

def message(path, success=False):
    key = 'gamedata.picture_saved' if success else 'gamedata.picture_not_saved'
    meta.setText.assert_called_once_with(page.tr(key, path=str(path)) + '\\ninfo')
    meta.reset_mock()
"""


def test_export_bytes(tmp_path):
    _run(tmp_path, Case("integration", "export", """
        white = QImage(img.size(), QImage.Format.Format_RGB32)
        white.fill(QColor('white'))
        painter = QPainter(white)
        painter.drawImage(0, 0, img)
        painter.end()
        opened = []
        def audit(event, args):
            if event == 'open' and args[2] & os.O_WRONLY:
                opened.append(args[0])
        sys.addaudithook(audit)
        for ext, source, fmt, quality in [('png', img, 'PNG', -1), ('jpg', white, 'JPG', 92)]:
            ref = A/('original.' + ext)
            assert source.save(str(ref), fmt, quality)
            path = A/('export.' + ext)
            save(path)
            message(path, True)
            assert path.read_bytes() == ref.read_bytes()
            assert str(path) in opened, 'export bypassed Python'
    """, "allow", _GUI))


def test_export_refusal(tmp_path):
    _run(tmp_path, Case("integration", "refuse_picture", """
        try:
            save(G/'picture.png')
        finally:
            meta.setText.assert_not_called()
    """, "deny", _GUI))


def test_encode_failure(tmp_path):
    _run(tmp_path, Case("integration", "encode", """
        path = A/'old.png'
        path.write_bytes(b'keep')
        with patch.object(QImage, 'save', return_value=False) as encode:
            save(path)
            from PySide6.QtCore import QBuffer
            assert isinstance(encode.call_args.args[0], QBuffer), 'expected QBuffer'
            message(path)
            assert path.read_bytes() == b'keep'
            save(A/'new.png')
            message(A/'new.png')
            assert not (A/'new.png').exists()
    """, "allow", _GUI))


def test_partial_write(tmp_path):
    _run(tmp_path, Case("integration", "partial", """
        path = A/'partial.png'
        opened = []
        def disk_full(name, mode, *args, **kwargs):
            stream = open(name, mode, *args, **kwargs)
            opened.append(name)
            write = stream.write
            def fail(data):
                write(data[:len(data)//2])
                raise OSError('disk full')
            stream.write = fail
            return stream
        with patch.object(page, 'open', disk_full, create=True):
            save(path)
            assert opened, 'Python writer not called'
            assert not path.exists(), 'partial file remains'
            message(path)
            path.write_bytes(b'old')
            save(path)
            assert path.exists(), 'deleted an existing file'
            message(path)
    """, "allow", _GUI))


def test_preview_png(tmp_path):
    _run(tmp_path, Case("integration", "preview", """
        from PySide6.Qt3DExtras import Qt3DExtras
        ref = A/'original.png'
        assert img.save(str(ref), 'PNG')
        class StopBeforeWindow(Exception):
            pass
        with patch.object(Qt3DExtras, 'Qt3DWindow', side_effect=StopBeforeWindow):
            try:
                page._Texture3DView(img, 'test')
            except StopBeforeWindow:
                pass
        preview, = set(A.glob('*.png')) - {ref}
        assert preview.read_bytes() == ref.read_bytes()
    """, "allow", _GUI))


def test_preview_failure(tmp_path):
    _run(tmp_path, Case("integration", "preview_error", """
        with patch.object(QImage, 'save', return_value=False):
            page.GameDataPage._open_3d_deferred(ui)
        assert not list(A.glob('*.png'))
        status = ui._set_status.call_args.args[0]
        assert page.tr('gamedata.picture_not_saved', path='') in status, status
    """, "allow", _GUI))


def test_preview_refusal(tmp_path):
    _run(tmp_path, Case("integration", "preview_refused", """
        with patch.object(page.tempfile, 'NamedTemporaryFile',
                          side_effect=lambda **kw: open(G/'preview.png', 'xb')):
            try:
                page.GameDataPage._open_3d_deferred(ui)
            finally:
                ui._set_status.assert_not_called()
    """, "deny", _GUI))


def test_vgmstream_engine(tmp_path):
    _run(tmp_path, Case("integration", "vgm_engine", """
        from cdumm.engine import game_index
        from unittest.mock import patch
        dest = A/'tools'
        with patch('urllib.request.urlopen', side_effect=OSError('offline')) as net:
            result = game_index.download_vgmstream(str(dest))
            net.assert_not_called()
            assert not dest.exists()
            assert result == (False, 'CDUMM Companion disables vgmstream downloads.'), result
            os.environ['CDUMM_FORK_POLICY'] = '0'
            ok, msg = game_index.download_vgmstream(str(dest))
            net.assert_called_once()
            assert dest.is_dir() and not ok and 'offline' in msg
    """, "allow"))


def test_vgmstream_page(tmp_path):
    _run(tmp_path, Case("integration", "vgm_ui", """
        from cdumm import i18n
        i18n.load('fr')
        with patch.object(page.game_index, 'vgmstream_install_dir') as dest, \\
             patch('urllib.request.urlopen', side_effect=OSError('offline')) as net, \\
             patch.object(page, '_VgmDownloadWorker'), patch.object(page, 'QThread') as thread:
            ui._pv_getvgm_btn = Mock()
            ui._on_vgm_downloaded = Mock()
            ui._pv_jobs = []
            page.GameDataPage._on_get_vgmstream(ui)
            dest.assert_not_called()
            net.assert_not_called()
            thread.assert_not_called()
            assert ui._set_status.call_args.args[0] == 'CDUMM Companion disables vgmstream downloads.'
            os.environ['CDUMM_FORK_POLICY'] = '0'
            page.GameDataPage._on_get_vgmstream(ui)
            dest.assert_called_once()
            thread.return_value.start.assert_called_once()
    """, "allow", _GUI))


# Each exception is one call. Even another call in the same function needs review.
_SITES = [
    ("archive/paz_repack.py", "_save_timestamps", "CreateFileW", "GENERIC_READ only"),
    ("archive/paz_repack.py", "_save_timestamps.restore", "CreateFileW", "check_write before open"),
    ("archive/paz_repack.py", "_save_timestamps.restore", "SetFileTime", "same checked handle"),
    ("engine/game_index.py", "download_vgmstream", "extractall", "only with policy disabled"),
    ("engine/safe_extract.py", "safe_extract_7z", "extractall", "only with policy disabled"),
    ("fork_archive.py", "unpack_7z", "extractall", "names checked before, tree checked after"),
]


class _NativeCalls(ast.NodeVisitor):
    """Track imported, assigned and bound methods within their lexical scope."""

    def __init__(self):
        self.stack = []
        self.aliases = {}
        self.calls = []

    def visit_ImportFrom(self, node):
        for item in node.names:
            self.aliases[item.asname or item.name] = item.name

    visit_Import = visit_ImportFrom

    def visit_FunctionDef(self, node):
        outer = self.aliases.copy()
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()
        self.aliases = outer

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def resolve(self, node):
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            key = self.resolve(node.value) + "." + node.attr
            return self.aliases.get(key, key)
        if isinstance(node, ast.Call):
            op = self.resolve(node.func)
            if op == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                return self.resolve(node.args[0]) + "." + str(node.args[1].value)
            return op + "()"
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            return self.resolve(node.value) + "." + str(node.slice.value)
        return ""

    def visit_Assign(self, node):
        self.generic_visit(node)
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Name):
                self.aliases[target.id] = self.resolve(node.value)
            elif isinstance(target, ast.Attribute):
                key = self.resolve(target.value) + "." + target.attr
                self.aliases[key] = self.resolve(node.value)

    visit_AnnAssign = visit_NamedExpr = visit_Assign

    def visit_Call(self, node):
        owner, _, op = self.resolve(node.func).rpartition(".")
        if op == "save" and (node.args or node.keywords):
            # Unknown receivers might be Qt. Admit only known memory destinations.
            skip = int(owner.split(".")[-1] in {"QImage", "QPixmap"})
            args = node.args[skip:] + [kw.value for kw in node.keywords
                                      if kw.arg in {"device", "fileName", "filename"}]
            if not args or self.resolve(args[0]).split(".")[-1] not in {"QBuffer()", "BytesIO()"}:
                self.calls.append((".".join(self.stack), op))
        elif op in {"extractall", "QFile", "QSaveFile", "QImageWriter", "QSettings"} or re.fullmatch(
                r"(?:CreateFile2?|OpenFile|CopyFile(?:Ex|2)?|MoveFile(?:Ex|WithProgress)?|"
                r"DeleteFile|ReplaceFile|SetFileTime|WriteFile|RemoveDirectory|CreateDirectory|"
                r"SHFileOperation|NtCreateFile|NtOpenFile|NtDeleteFile)[AW]?", op):
            self.calls.append((".".join(self.stack), op))
        self.generic_visit(node)


def test_native_source_aliases():
    tree = ast.parse("""
from PySide6.QtGui import QImage as Image
from PySide6.QtCore import QBuffer as Buffer
import ctypes as c
from zipfile import ZipFile as Archive
def run(pic, path):
    encode = pic.save
    buf = Buffer()
    encode(buf, "PNG")
    encode(path, "PNG")
    pic.export = pic.save
    pic.export(path)
    Image.save(pic, fileName=path)
    Image.save(pic, buf, "PNG")
    k = c.WinDLL('kernel32')
    create = k.CreateFileW
    create(path)
    move = c.windll.kernel32.MoveFileExW
    move(path, path)
    remove = getattr(k, 'DeleteFileW')
    remove(path)
    unpack = Archive(path).extractall
    unpack(path)
""")
    scan = _NativeCalls()
    scan.visit(tree)
    assert scan.calls == [('run', op) for op in (
        'save', 'save', 'save', 'CreateFileW', 'MoveFileExW', 'DeleteFileW', 'extractall')]


def test_native_source():
    root = Path(__file__).resolve().parents[2] / "src/cdumm"
    found = Counter()
    for folder, dirs, files in root.walk():
        dirs[:] = [name for name in dirs if name != "_vendor"]
        for name in files:
            if name.endswith(".py"):
                path = folder / name
                scan = _NativeCalls()
                scan.visit(ast.parse(path.read_text(encoding="utf-8-sig")))
                for function, op in scan.calls:
                    found[path.relative_to(root).as_posix(), function, op] += 1
    expected = Counter((file, function, op) for file, function, op, reason in _SITES)
    assert found == expected, (found - expected, expected - found)
