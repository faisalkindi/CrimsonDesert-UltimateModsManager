"""Put a new version of CDUMM where the running one is, and start it.

The new program is downloaded next to the one that runs, so a folder that
can't be written to is noticed before anything is changed. GitHub lists the
SHA-256 of every release file, and a file that doesn't match is never used.

The swap happens after the window is closed, as the last thing CDUMM does.
The old program is only renamed (Windows allows that while it runs) and
waits until the new one says it has started. If it doesn't, the old one gets
its place back. The new one deletes the old one later.

From the rename on, another file has this program's name. A PyInstaller
program reads its modules from its own file when they are first imported, so
everything ``put_in_place`` needs is imported at the top here.

Only the built Windows exe and the macOS app can do this. From source, or in
a folder CDUMM can't write to, the update goes to Downloads as before.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

import psutil

from cdumm.engine.ssl_ctx import make_ssl_context
from cdumm.platform import IS_MACOS, IS_WINDOWS, app_data_dir

logger = logging.getLogger(__name__)

#: what the new program is started with, see ``say_up``
UPDATED = "--updated"

#: next to the program, after its name
_PART, _NEW = ".cdumm-part", ".cdumm-new"
_NEXT, _BAD = ".cdumm-next", ".cdumm-bad"
#: versions before this one also clean up a leftover ``.old``
_OLD = ".old"
_ALL = (_PART, _NEW, _NEXT, _BAD, _OLD)

#: how long the new program has to start. It unpacks itself first, and a
#: virus scanner reads all of it.
_PATIENCE = 180


class UpdateError(Exception):
    """The update wasn't installed."""


class Damaged(UpdateError):
    """What came isn't the file GitHub lists."""


class NotBack(UpdateError):
    """And the old program couldn't be given its name back."""

    def __init__(self, old: Path, name: str) -> None:
        super().__init__(f"{old} has to be renamed to {name}")
        self.old, self.name = old, name


class Stopped(Exception):
    """CDUMM is closing."""


# ── the program that runs ──────────────────────────────────────────────


def program() -> Path | None:
    """What a new version replaces: the exe, or the .app on macOS. None when
    CDUMM runs from source."""
    if not getattr(sys, "frozen", False):
        return None
    file = Path(sys.executable).resolve()
    if IS_WINDOWS:
        return file
    if IS_MACOS:
        return next((p for p in file.parents if p.suffix == ".app"), None)
    return None


def possible() -> bool:
    """Whether this CDUMM can be replaced. macOS runs an app that was never
    moved out of Downloads from a read-only copy, and one in an open disk
    image can't be replaced either."""
    at = program()
    return at is not None and "/AppTranslocation/" not in str(at) \
        and not str(at).startswith("/Volumes/")


def _beside(end: str) -> Path:
    at = program()
    return at.with_name(at.name + end)


def _away(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _drop(path: Path) -> None:
    try:
        _away(path)
    except OSError as e:
        logger.info("Update: %s stays for now: %s", path.name, e)


#: set once an update is being downloaded: its files are no leftovers
_begun = threading.Event()
_files = threading.Lock()


def tidy(most: float = 60) -> None:
    """Delete what an update left behind. The old program may still be
    ending, so this keeps trying for ``most`` seconds."""
    if program() is None:
        return
    end = time.monotonic() + most
    for name in _ALL:
        while True:
            try:
                with _files:
                    if name == _OLD or not _begun.is_set():
                        _away(_beside(name))
                break
            except OSError as e:
                if time.monotonic() > end:
                    logger.info("Update: leftover %s stays: %s", name, e)
                    break
            time.sleep(1)


# ── getting it ─────────────────────────────────────────────────────────


def _open(url: str):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "CDUMM"}),
        timeout=30, context=make_ssl_context())


def _listed(tag: str, asset: str) -> tuple[int, str]:
    """The size and SHA-256 GitHub lists for a file of a release."""
    from cdumm.engine.update_checker import GITHUB_REPO
    with _open(f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/"
               f"v{tag.lstrip('v')}") as f:
        release = json.loads(f.read())
    for a in release.get("assets") or []:
        if a.get("name") == asset:
            sha = str(a.get("digest") or "").removeprefix("sha256:")
            if not re.fullmatch("[0-9a-f]{64}", sha):
                raise UpdateError(f"GitHub lists no SHA-256 for {asset}")
            return int(a["size"]), sha
    raise UpdateError(f"{tag} has no {asset}")


def get(tag: str, asset: str, url: str, told: Callable[[int, int], None],
        stop: Callable[[], bool] = lambda: False) -> None:
    """Have the new program next to the one that runs, ready for
    ``put_in_place``. Raises when it can't, and then leaves nothing."""
    at = program()
    if at is None or not possible():
        raise UpdateError("this CDUMM can't be replaced")
    with _files:
        _begun.set()
    part, new = _beside(_PART), _beside(_NEW)
    try:
        _away(part)
        _away(new)
        part.touch()                    # or there is no access to the folder
        size, sha = _listed(tag, asset)
        # the file, what comes out of it, and some room for the player
        if shutil.disk_usage(at.parent).free < 5 * size:
            raise UpdateError("not enough free space")
        _load(url, part, size, sha, told, stop)
        if IS_MACOS:
            _from_image(part, new, stop)
        else:
            os.replace(part, new)
        if stop():
            raise Stopped
        logger.info("Update: %s is next to the running program", tag)
    except BaseException:
        _drop(new)
        raise
    finally:
        _drop(part)


def _load(url: str, to: Path, size: int, sha: str, told, stop) -> None:
    seen, have, last = 0, hashlib.sha256(), -1
    with _open(url) as f, open(to, "wb") as out:
        while data := f.read(1 << 16):
            if stop():
                raise Stopped
            seen += len(data)
            if seen > size:
                break
            have.update(data)
            out.write(data)
            if (now := 100 * seen // size) != last:
                last = now
                told(seen, size)
    if seen != size or have.hexdigest() != sha:
        raise Damaged("the download isn't the file GitHub lists")


def _run(words: tuple[str, ...], stop: Callable[[], bool]) -> None:
    going = subprocess.Popen(words, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    end = time.monotonic() + 300
    while (code := going.poll()) is None:
        if stop() or time.monotonic() > end:
            going.kill()
            going.wait()
            raise Stopped if stop() else UpdateError(f"{words[0]} hangs")
        time.sleep(.05)
    if code:
        raise UpdateError(f"{words[0]} ended with {code}")


def _from_image(image: Path, new: Path, stop: Callable[[], bool]) -> None:
    """Copy the app out of the disk image."""
    def run(*words: str) -> None:
        _run(words, stop)

    def close() -> None:
        if seen.is_mount():
            subprocess.run(["/usr/bin/hdiutil", "detach", "-force", str(seen)],
                           check=False, capture_output=True, timeout=60)
    seen = app_data_dir() / "update-image"
    seen.mkdir(parents=True, exist_ok=True)
    close()                             # one from a CDUMM that was ended
    run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
        "-mountpoint", str(seen), str(image))
    try:
        app = next(iter(seen.glob("*.app")), None)
        if app is None:
            raise UpdateError("no app in the disk image")
        run("/usr/bin/ditto", str(app), str(new))
    finally:
        close()
    run("/usr/bin/codesign", "--verify", "--deep", str(new))


# ── putting it in place ────────────────────────────────────────────────


def _rename(a: Path, b: Path) -> None:
    """A virus scanner may hold a new file for a moment."""
    for again in range(20):
        try:
            os.replace(a, b)
            return
        except PermissionError:
            if again == 19:
                raise
            time.sleep(.5)


def start(*words: str) -> subprocess.Popen:
    """Start the program that has the name now, on its own."""
    at = program()
    # What this one unpacked goes away with it, so the new one must not use
    # it (see ``notifications.restart_app``).
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("_MEI", "_PYI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    run = at / "Contents" / "MacOS" / Path(sys.executable).name \
        if IS_MACOS else at
    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    kw = {"creationflags": 0x00000008 | 0x00000200} if IS_WINDOWS \
        else {"start_new_session": True}
    return subprocess.Popen(
        [str(run), *words], env=env, cwd=at.parent, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **kw)


def _up() -> Path:
    return app_data_dir() / "update-started"


def say_up() -> None:
    """The new program tells the old one, which waits for it, that it has
    started. It does so before it opens the database: until then the old one
    may end it and take its place back."""
    try:
        _up().touch()
    except OSError as e:
        logger.warning("Update: couldn't say that it started: %s", e)


def _wait_for(going: subprocess.Popen) -> None:
    end = time.monotonic() + _PATIENCE
    while not _up().exists():
        code = going.poll()
        if code is not None and not _up().exists():
            raise OSError(f"the new version ended with {code}")
        if time.monotonic() > end:
            _end(going.pid)
            raise OSError("the new version didn't start in time")
        time.sleep(.2)


def _end(pid: int) -> None:
    """A one-file program is two processes: one unpacks, one is CDUMM."""
    try:
        first = psutil.Process(pid)
        them = [*first.children(recursive=True), first]
        for p in them:
            p.kill()
        psutil.wait_procs(them, 10)
    except psutil.Error as e:
        logger.info("Update: the new version wasn't ended: %s", e)


def put_in_place() -> None:
    """Give the new program the old one's place, start it and wait until it
    says so. After an :class:`UpdateError` the old program has its place
    again, unless it is :class:`NotBack`."""
    at, new, old = program(), _beside(_NEW), _beside(_OLD)
    following, moved = _beside(_NEXT), False
    try:
        # the new one has to be able to write this, or it would be ended
        _up().parent.mkdir(parents=True, exist_ok=True)
        _up().touch()
        _up().unlink()
        _away(old)
        _away(following)
        # whoever still reads the new file lets go of it first, so that the
        # program's name is missing for as short as possible
        _rename(new, following)
        _rename(at, old)
        moved = True
        _rename(following, at)
        _wait_for(start(UPDATED))
        _drop(_up())
        logger.info("Update: the new version runs")
    except OSError as e:
        logger.warning("Update: not installed: %s: %s", type(e).__name__, e)
        if moved and not _back(at, old):
            raise NotBack(old, at.name) from e
        raise UpdateError(str(e)) from e


def _back(at: Path, old: Path) -> bool:
    """Give the old program its name back."""
    bad = _beside(_BAD)
    try:
        if not old.exists():
            return at.exists()
        if at.exists():
            _drop(bad)
            _rename(at, bad)
        _rename(old, at)
    except OSError:
        logger.exception("Update: the old version is still %s", old.name)
        return False
    _drop(bad)
    return True
