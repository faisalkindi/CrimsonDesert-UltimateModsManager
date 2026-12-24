"""Safe archive extraction guards (zip-slip, traversal, and symlink defense).

All archive extraction call sites across CDUMM should route through
:func:`safe_extract_zip` and :func:`safe_extract_7z` so untrusted mod
archives cannot write outside their destination directory or plant
escaping symlinks.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import zipfile
from pathlib import Path

logger = logging.getLogger(__name__)

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class UnsafeArchivePathError(ValueError):
    """Raised when an archive member attempts path traversal or symlink escape."""


class ArchiveTraversalError(UnsafeArchivePathError):
    """Raised when a relative archive member contains ``..`` or escapes dest."""


def validate_member_path(dest_dir: Path, member_name: str) -> Path:
    """Validate an archive member path and return its resolved target under ``dest_dir``.

    Rejects NUL bytes, leading slashes, Windows drive prefixes, UNC paths,
    parent-directory traversal (``..``), and any path that resolves outside
    ``dest_dir``.
    """
    if not isinstance(member_name, str) or not member_name:
        raise UnsafeArchivePathError(f"Empty or invalid archive member path: {member_name!r}")
    if "\x00" in member_name:
        raise UnsafeArchivePathError(f"Archive member contains NUL byte: {member_name!r}")

    norm = member_name.replace("\\", "/")
    if norm.startswith("/") or _WIN_DRIVE_RE.match(norm):
        raise UnsafeArchivePathError(
            f"Archive member uses an absolute or drive-qualified path: {member_name!r}"
        )

    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ArchiveTraversalError(
            f"Archive member attempts directory traversal: {member_name!r}"
        )

    dest_resolved = Path(dest_dir).resolve()
    if not parts:
        return dest_resolved

    target = (dest_resolved / Path(*parts)).resolve()
    if not target.is_relative_to(dest_resolved):
        raise ArchiveTraversalError(
            f"Archive member escapes destination directory: {member_name!r}"
        )
    return target


_WIN_ILLEGAL_NAME_TABLE = str.maketrans(':<>|"?*', "_" * 7)


def normalize_zip_member_name(member_name: str) -> str:
    """Return the relative path ``zipfile.extractall`` would write a member to.

    Mirrors the stdlib's ``ZipFile._extract_member``: backslashes become
    ``/``, a drive letter, UNC prefix or leading separators are dropped, and
    empty and ``.`` parts go. On Windows each part also gets the stdlib's
    name cleanup (``:<>|"?*`` become ``_``, trailing dots and spaces are
    stripped). Unlike the stdlib, ``..`` parts are kept, so
    :func:`validate_member_path` still sees and refuses the traversal, and a
    NUL byte is left for it to refuse too.
    """
    if not isinstance(member_name, str) or "\x00" in member_name:
        return member_name
    norm = member_name.replace("\\", "/")
    norm = os.path.splitdrive(norm.replace("/", os.sep))[1].replace(os.sep, "/")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if os.name == "nt":
        cleaned = []
        for p in parts:
            if p != "..":
                p = p.translate(_WIN_ILLEGAL_NAME_TABLE).rstrip(" .")
            if p:
                cleaned.append(p)
        parts = cleaned
    return "/".join(parts)


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    """Return True if a ZipInfo entry encodes a POSIX symlink."""
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def win_long_path(path: Path | str) -> str:
    """Return ``path`` as a string safe for the Win32 file APIs when the
    full extraction path may exceed MAX_PATH (260 chars).

    Deeply nested VFS mod trees (``character/motion/2_mon/.../long_name.paa``)
    combine with CDUMM's own ``CDMods/_import_staging/<32-hex-uuid>/`` root
    to push extracted paths past 260 characters. Without this, ``os.mkdir``/
    ``open`` fail with ``[Errno 2] No such file or directory`` on any system
    that hasn't had the "Enable Win32 long paths" policy turned on by an
    admin, which is most of them (GitHub #570, KoboltHai). The ``\\\\?\\``
    extended-length prefix opts a single call in to long paths without
    needing that policy.

    No-op outside Windows. Only meaningful for an already-resolved absolute
    path with no remaining ``.``/``..`` segments, which is what every caller
    here passes (``validate_member_path`` returns a ``.resolve()``d path).
    """
    s = str(path)
    if os.name != "nt" or s.startswith("\\\\?\\"):
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: str | Path,
    *,
    skip_traversal: bool = True,
) -> None:
    """Extract ``zf`` into ``dest_dir`` after validating every member.

    Always refuses absolute/drive paths, NUL bytes, and symlink members by
    raising :class:`UnsafeArchivePathError`. Relative parent-directory
    traversal members (``..``) are logged and skipped by default so a single
    malformed entry cannot write outside ``dest_dir`` or block the rest of an
    otherwise valid mod archive; pass ``skip_traversal=False`` to refuse them
    hard instead.
    Streams file bytes directly rather than delegating to ``ZipFile.extractall``
    so symlink metadata cannot be materialized on disk.
    """
    from cdumm import fork_policy

    if fork_policy.enabled():
        fork_policy.unpack_zip(zf, dest_dir)
        return

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    plan: list[tuple[zipfile.ZipInfo, Path, bool]] = []
    for info in zf.infolist():
        if _is_zip_symlink(info):
            raise UnsafeArchivePathError(
                f"Refusing symlink member in zip archive: {info.filename!r}"
            )
        name = normalize_zip_member_name(info.filename)
        if not name and info.is_dir():
            continue
        try:
            target = validate_member_path(dest_resolved, name)
        except ArchiveTraversalError:
            if skip_traversal:
                logger.warning(
                    "Skipping zip archive member with path traversal: %r",
                    info.filename,
                )
                continue
            raise
        is_dir = info.is_dir() or info.filename.endswith(("/", "\\"))
        if not is_dir and target == dest_resolved:
            raise UnsafeArchivePathError(
                f"Archive file member resolves to destination root: {info.filename!r}"
            )
        plan.append((info, target, is_dir))

    for info, target, is_dir in plan:
        if is_dir:
            os.makedirs(win_long_path(target), exist_ok=True)
            continue
        os.makedirs(win_long_path(target.parent), exist_ok=True)
        # Re-verify no intermediate parent is a symlink escaping dest_dir.
        if not target.parent.resolve().is_relative_to(dest_resolved):
            raise UnsafeArchivePathError(
                f"Archive member parent escapes destination: {info.filename!r}"
            )
        with zf.open(info) as src, open(win_long_path(target), "wb") as dst:
            shutil.copyfileobj(src, dst)


def safe_extract_7z(zf, dest_dir: str | Path) -> None:
    """Validate every member of an open ``py7zr.SevenZipFile`` before extracting."""
    from cdumm import fork_policy

    if fork_policy.enabled():
        fork_policy.unpack_7z(zf, dest_dir)
        return

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    infos = zf.list()
    for info in infos:
        name = getattr(info, "filename", None)
        if getattr(info, "is_symlink", False):
            raise UnsafeArchivePathError(
                f"Refusing symlink member in 7z archive: {name!r}"
            )
        target = validate_member_path(dest_resolved, name)
        if not getattr(info, "is_directory", False) and target == dest_resolved:
            raise UnsafeArchivePathError(
                f"Archive file member resolves to destination root: {name!r}"
            )

    zf.extractall(path=dest)

    # Post-extract sanity check: ensure no symlinks were materialized.
    for root, dirs, files in os.walk(dest_resolved):
        root_p = Path(root)
        for entry in list(dirs) + list(files):
            p = root_p / entry
            if p.is_symlink():
                p.unlink(missing_ok=True)
                raise UnsafeArchivePathError(
                    f"Refusing extracted symlink in 7z archive: {p.name!r}"
                )
