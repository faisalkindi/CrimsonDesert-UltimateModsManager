"""Whether Windows keeps files from being dragged into this window.

A program that UAC raised gets no drops from Explorer, which runs lower:
Windows throws the messages away and tells neither side. Being an
administrator is not the sign of it. With UAC off, and for the built-in
Administrator, Explorer runs as high as CDUMM and drops work. Only the type
of the own token tells the two apart.
"""
from __future__ import annotations

import logging

from cdumm import platform

logger = logging.getLogger(__name__)

_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION_TYPE = 18      # TOKEN_INFORMATION_CLASS
#: TOKEN_ELEVATION_TYPE: 1 no split token, 2 raised by UAC, 3 not raised
RAISED = 2


def token_elevation_type() -> int:
    """The TOKEN_ELEVATION_TYPE of this process. Windows only; raises
    ``OSError`` when it can't be read."""
    import ctypes
    from ctypes import wintypes as w

    # Own handles to the DLLs: the types set here touch nobody else's.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = ()
    kernel32.GetCurrentProcess.restype = w.HANDLE
    kernel32.CloseHandle.argtypes = (w.HANDLE,)
    kernel32.CloseHandle.restype = w.BOOL
    advapi32.OpenProcessToken.argtypes = (
        w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    advapi32.OpenProcessToken.restype = w.BOOL
    advapi32.GetTokenInformation.argtypes = (
        w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
        ctypes.POINTER(w.DWORD))
    advapi32.GetTokenInformation.restype = w.BOOL

    token = w.HANDLE()
    if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        kind, size = ctypes.c_int(), w.DWORD()
        if not advapi32.GetTokenInformation(
                token, _TOKEN_ELEVATION_TYPE, ctypes.byref(kind),
                ctypes.sizeof(kind), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return kind.value
    finally:
        kernel32.CloseHandle(token)


def drops_blocked() -> bool:
    """True when Explorer can't drop files on this process. False too when
    that can't be found out, and always on Mac, Linux and Wine."""
    if not platform.IS_WINDOWS or platform.is_wine():
        return False
    try:
        return token_elevation_type() == RAISED
    except Exception as e:  # noqa: BLE001 - then nothing is said
        logger.debug("elevation type not read: %s", e)
        return False
