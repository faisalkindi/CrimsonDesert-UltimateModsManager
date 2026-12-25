"""Small process-boundary helpers for the companion fork."""

from __future__ import annotations

import io
import os
import stat
import sys

from cdumm import fork_guard

PolicyRefusal = fork_guard.PolicyRefusal
BlockedAction = fork_guard.BlockedAction
protect_game = fork_guard.protect_game
select_game = fork_guard.select_game
require_external = fork_guard.require_external
check_write = fork_guard.check_write
overlaps_protected = fork_guard.overlaps_protected
runtime_writes = fork_guard.runtime_writes
rename_runtime = fork_guard.rename_runtime
refuse = fork_guard.refuse
blocked_actions = fork_guard.blocked_actions
check_since = fork_guard.check_since
stage_only = fork_guard.stage_only


def install_guard() -> None:
    """Install the write guard unless policy is explicitly disabled."""
    if enabled():
        fork_guard.install_guard()


def connect_db(database, **kwargs):
    from cdumm import fork_db

    return fork_db.connect_db(database, **kwargs)


def run_7zip(action, archive, dest=None):
    from cdumm import fork_process

    return fork_process.run_7zip(action, archive, dest)


def unpack_rar(archive, dest) -> None:
    from cdumm import fork_archive

    fork_archive.unpack_rar(archive, dest)


def refill_folder(folder, unpack):
    from cdumm import fork_archive

    return fork_archive.refill_folder(folder, unpack)


def restore_folders(parent) -> dict[str, str]:
    if not enabled():
        return {}
    from cdumm import fork_archive

    return fork_archive.restore_folders(parent)


def restart_self(**kwargs):
    from cdumm import fork_process

    return fork_process.restart_self(**kwargs)


def bind_worker(exe, args):
    from cdumm import fork_process

    return exe, fork_process._WorkerArgs(exe, args) if enabled() else args


def start_worker(proc, exe: str, args: list[str]) -> None:
    from cdumm import fork_process

    fork_process.start_worker(proc, exe, args)


def end_text(proc, completed):
    if enabled():
        from PySide6.QtCore import QProcess

        reader = getattr(proc, "_cdumm_reader", None)
        if (reader and reader.failed) or proc.error() == QProcess.FailedToStart:
            return "Did not finish. See the message."
    return completed


def attach_reports(app):
    if enabled() and not hasattr(app, "_cdumm_reports"):
        from cdumm import fork_window

        app._cdumm_reports = fork_window.Reports(app)
        app._cdumm_reports.handle_links()


def worker_report():
    from cdumm.fork_reports import WorkerReport

    return WorkerReport()


def run_cli(command):
    if not enabled():
        return command()
    from cdumm import fork_reports

    return fork_reports.run_cli(command)


def refusal_checkpoint():
    if not enabled():
        return None
    from cdumm import fork_reports

    return fork_reports.checkpoint()


def already_recorded(message, start) -> bool:
    """Whether this text is a refusal recorded after ``start``, a refusal_checkpoint."""
    return enabled() and any(record.message == message for record in blocked_actions(start or 0))


def open_external(url) -> bool:
    from cdumm import fork_process

    return fork_process.open_external(url)


def enter_stage(target=None):
    return fork_guard.enter_stage(target)


def enabled() -> bool:
    return getattr(sys, "frozen", False) or os.environ.get("CDUMM_FORK_POLICY") != "0"


# The four names the game loads an ASI loader by. A name is no proof that the file works.
LOADER_NAMES = frozenset({"winmm.dll", "version.dll", "dinput8.dll", "dsound.dll"})


def _is_plain_file(path: str) -> bool:
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        with open(path, "rb") as stream:
            stream.read(1)
        return True
    except OSError:
        return False


def loader_present(bin64) -> bool:
    """Whether a readable file, no link and no folder, has the name of an ASI loader."""
    try:
        with os.scandir(bin64) as entries:
            return any(entry.name.lower() in LOADER_NAMES and _is_plain_file(entry.path)
                       for entry in entries)
    except OSError:
        return False


def require_loader(bin64) -> None:
    if enabled() and not loader_present(bin64):
        refuse("Restore your existing ASI loader before applying mods.",
               event="require_loader", paths=(bin64,))


def refuse_loader_change() -> None:
    if enabled():
        refuse("CDUMM leaves your ASI loader and the runtime plugin as they are.",
               event="loader_change")


def refuse_self_update() -> None:
    if enabled():
        refuse("CDUMM Companion does not look for or install another version of itself.",
               event="self_update")


def write_new(path, fill, mode=None) -> None:
    from cdumm import fork_runtime

    fork_runtime.write_new(path, fill, mode)


def prepare_runtime(runtime, files, targets) -> None:
    from cdumm import fork_runtime

    fork_runtime.prepare(runtime, files, targets)


def runtime_card_text(text: str) -> str:
    """The setting's description without the pointer to the hidden Remove card."""
    if not enabled():
        return text
    return ("Serves modded files from bin64/cdumm/ through CdummRuntime.asi, without changing a "
            "game archive or index. To undo it, use Revert to Vanilla: that takes the served files "
            "away and leaves the plugin alone. Can't be on together with the in-place setting.")


def window_title(short_name: str, version: str) -> str:
    return f"{app_name(short_name)} v{display_version(version)}"


def display_version(base: str) -> str:
    return f"{base}+companion.1" if enabled() else base


def app_name(base: str) -> str:
    return "CDUMM Companion" if enabled() else base


def valid_text_stream(stream) -> bool:
    return (stream is not None and not getattr(stream, "closed", False)
            and callable(getattr(stream, "write", None))
            and callable(getattr(stream, "flush", None)))


def _duplicate_inherited_pipe(number: int):
    if os.name != "nt":
        return None

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.argtypes = (wintypes.DWORD,)
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetFileType.argtypes = (wintypes.HANDLE,)
    kernel32.GetFileType.restype = wintypes.DWORD
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = (
        wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL,
        wintypes.DWORD,
    )
    kernel32.DuplicateHandle.restype = wintypes.BOOL

    source = kernel32.GetStdHandle(number)
    if not source or source == wintypes.HANDLE(-1).value:
        return None
    if kernel32.GetFileType(source) != 3:
        return None

    duplicate = wintypes.HANDLE()
    process = kernel32.GetCurrentProcess()
    if not kernel32.DuplicateHandle(
        process, source, process, ctypes.byref(duplicate), 0, False, 2
    ):
        return None
    descriptor = None
    binary = None
    try:
        descriptor = msvcrt.open_osfhandle(duplicate.value, os.O_WRONLY | os.O_BINARY)
        binary = os.fdopen(descriptor, "wb", closefd=True)
        descriptor = None
        return io.TextIOWrapper(
            binary, encoding="utf-8", errors="backslashreplace",
            write_through=True,
        )
    except Exception:  # noqa: BLE001 - clean up a duplicated Windows handle on setup failure
        if binary is not None:
            binary.close()
        elif descriptor is not None:
            os.close(descriptor)
        else:
            kernel32.CloseHandle(duplicate)
        return None


def bind_stdio() -> None:
    """Keep valid streams and wrap only duplicated inherited Windows pipes."""
    if not enabled():
        return
    for name, handle in (("stdout", 0xFFFFFFF5), ("stderr", 0xFFFFFFF4)):
        stream = getattr(sys, name, None)
        if valid_text_stream(stream) or not getattr(sys, "frozen", False):
            continue
        replacement = _duplicate_inherited_pipe(handle)
        if replacement is not None:
            setattr(sys, name, replacement)


def native_status() -> dict:
    from cdumm.fork_build import native_status as probe

    return probe()


def require_native() -> None:
    from cdumm.fork_build import require_native as check

    check()


def verify_bundle(exe, asi) -> None:
    from cdumm.fork_build import verify_bundle as verify

    verify(exe, asi)


def check_names(entries, strip=None):
    from cdumm import fork_archive

    return fork_archive.check_names(entries, strip=strip)


def check_target(dest):
    from cdumm import fork_archive

    return fork_archive.check_target(dest)


def check_tree(dest, expected) -> None:
    from cdumm import fork_archive

    fork_archive.check_tree(dest, expected)


def unpack_zip(zf, dest, strip=None) -> None:
    from cdumm import fork_archive

    fork_archive.unpack_zip(zf, dest, strip=strip)


def unpack_7z(zf, dest) -> None:
    from cdumm import fork_archive

    fork_archive.unpack_7z(zf, dest)


def names_ok(path) -> bool:
    from cdumm import fork_archive

    return fork_archive.names_ok(path)

