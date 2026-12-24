"""Preflight member checks, target checks and post-unpack tree checks for archives."""
from __future__ import annotations

import os
import shutil
import stat
import zipfile
from collections.abc import Iterable
from pathlib import Path

from cdumm import fork_guard, fork_policy
from cdumm.engine.safe_extract import UnsafeArchivePathError, win_long_path

_BS = chr(92)
_SEPS = ("/", _BS)
_ZIP_CLEAN_TABLE = str.maketrans('<>|"?*', "______")
_MSG_PASSWORD = "This archive is password protected."


def _part_key(part: str) -> str:
    return part.upper().casefold()


def _clash_key(parts: Iterable[str]) -> str:
    return "/".join(_part_key(p) for p in parts)


def _is_reserved(part: str) -> bool:
    stem = part.split(".")[0].rstrip(" ").upper()
    return stem in fork_guard._RESERVED


def _parse_parts(text: str, *, clean: bool) -> list[str]:
    if not isinstance(text, str) or not text:
        raise UnsafeArchivePathError("This archive contains an empty file name.")
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise UnsafeArchivePathError("This archive contains an invalid character in a file name.")
    if text[0] in _SEPS:
        raise UnsafeArchivePathError("This archive contains an absolute or network path.")
    if ":" in text:
        raise UnsafeArchivePathError("This archive contains a drive letter or file stream.")

    raw_parts = text.replace(_BS, "/").split("/")
    if ".." in raw_parts:
        raise UnsafeArchivePathError("This archive tries to write outside its folder.")

    mid = [p for p in raw_parts if p not in ("", ".")]
    if not mid:
        raise UnsafeArchivePathError("This archive contains an empty file name.")

    out: list[str] = []
    for part in mid:
        if _is_reserved(part):
            raise UnsafeArchivePathError(f"This archive uses a reserved Windows name ({part!r}).")
        cleaned = part.translate(_ZIP_CLEAN_TABLE).rstrip(" .")
        if not clean:
            if cleaned != part:
                raise UnsafeArchivePathError(
                    f"This archive contains a file name Windows cannot use ({part!r})."
                )
            out.append(part)
        else:
            if not cleaned or cleaned in (".", "..") or _is_reserved(cleaned):
                raise UnsafeArchivePathError(
                    f"This archive contains an unusable Windows file name ({part!r})."
                )
            out.append(cleaned)
    return out


def _strip_segments(strip: str | None) -> list[str]:
    if not strip:
        return []
    norm = strip.replace(_BS, "/").strip("/")
    return [p for p in norm.split("/") if p] if norm else []


def _resolved_member_parts(
    name: str, *, is_dir: bool, strip_segs: list[str], clean: bool
) -> list[str] | None:
    parts = _parse_parts(name, clean=clean)
    if not strip_segs:
        return parts

    rest = name
    matched = True
    for seg in strip_segs:
        sep_idx = len(rest)
        for idx, ch in enumerate(rest):
            if ch in _SEPS:
                sep_idx = idx
                break
        if _part_key(rest[:sep_idx]) != _part_key(seg):
            matched = False
            break
        rest = rest[sep_idx + 1 :] if sep_idx < len(rest) else ""

    if not matched:
        return parts
    if not rest:
        if is_dir:
            return None
        raise UnsafeArchivePathError("This archive writes a file onto the destination folder.")
    return _parse_parts(rest, clean=clean)


def check_names(
    entries: Iterable[tuple[str, bool, bool, bool]],
    strip: str | None = None,
    *,
    clean: bool = True,
) -> dict[str, bool]:
    """Validate archive member tuples ``(name, is_dir, link, encrypted)`` and return
    ``{relative_path_with_slashes: is_dir}`` including parent directories."""
    strip_segs = _strip_segments(strip)
    expected: dict[str, bool] = {}
    by_key: dict[str, tuple[str, bool]] = {}

    for name, is_dir, link, encrypted in entries:
        if encrypted:
            raise UnsafeArchivePathError(_MSG_PASSWORD)
        if link:
            raise UnsafeArchivePathError("This archive contains a link or special file.")

        parts = _resolved_member_parts(
            name, is_dir=bool(is_dir), strip_segs=strip_segs, clean=clean
        )
        if parts is None:
            continue

        parent_canon = ""
        for depth in range(1, len(parts)):
            dkey = _clash_key(parts[:depth])
            existing = by_key.get(dkey)
            if existing is not None:
                if not existing[1]:
                    raise UnsafeArchivePathError(
                        "This archive puts a file and a folder at the same path."
                    )
                parent_canon = existing[0]
            else:
                parent_canon = (
                    f"{parent_canon}/{parts[depth - 1]}" if parent_canon else parts[depth - 1]
                )
                by_key[dkey] = (parent_canon, True)
                expected[parent_canon] = True

        full_key = _clash_key(parts)
        existing_leaf = by_key.get(full_key)
        leaf_is_dir = bool(is_dir)
        if existing_leaf is not None:
            if existing_leaf[1] and leaf_is_dir:
                continue
            raise UnsafeArchivePathError(
                "This archive contains two entries that write to the same path."
            )

        canon_rel = f"{parent_canon}/{parts[-1]}" if parent_canon else parts[-1]
        by_key[full_key] = (canon_rel, leaf_is_dir)
        expected[canon_rel] = leaf_is_dir

    return expected


def check_target(dest: str | Path) -> Path:
    """Verify ``dest`` is writable under policy and, if present, an empty real directory."""
    fork_policy.check_write(dest)
    raw = Path(os.path.abspath(os.fspath(dest)))
    lp = win_long_path(raw)
    try:
        st = os.lstat(lp)
    except FileNotFoundError:
        st = None

    if st is not None:
        if (
            stat.S_ISLNK(st.st_mode)
            or os.path.isjunction(lp)
            or fork_guard._link_kind(st) != ""
        ):
            raise UnsafeArchivePathError("The destination folder must not be a link or junction.")
        if not stat.S_ISDIR(st.st_mode):
            raise UnsafeArchivePathError("The destination path is not a folder.")
        with os.scandir(lp) as it:
            if next(it, None) is not None:
                raise UnsafeArchivePathError("The destination folder must be empty.")

    return Path(fork_guard._real(str(raw)))


def check_tree(dest: str | Path, expected: dict[str, bool]) -> None:
    """Verify unpacked contents under ``dest`` match ``expected`` by clash key with no links."""
    root = Path(os.path.abspath(os.fspath(dest)))
    root_lp = win_long_path(root)
    try:
        st_root = os.lstat(root_lp)
    except OSError as exc:
        raise UnsafeArchivePathError("The destination folder is missing after unpacking.") from exc

    if (
        stat.S_ISLNK(st_root.st_mode)
        or os.path.isjunction(root_lp)
        or fork_guard._link_kind(st_root) != ""
        or not stat.S_ISDIR(st_root.st_mode)
    ):
        raise UnsafeArchivePathError("The destination folder is invalid after unpacking.")

    expected_by_key = {
        _clash_key(p for p in rel.replace(_BS, "/").split("/") if p): bool(is_dir)
        for rel, is_dir in expected.items()
    }
    actual_by_key: dict[str, bool] = {}
    stack: list[tuple[str, tuple[str, ...]]] = [(root_lp, ())]

    while stack:
        cur_lp, rel_parts = stack.pop()
        with os.scandir(cur_lp) as it:
            for entry in it:
                st = entry.stat(follow_symlinks=False)
                if (
                    stat.S_ISLNK(st.st_mode)
                    or entry.is_junction()
                    or fork_guard._link_kind(st) != ""
                ):
                    raise UnsafeArchivePathError("An unpacked entry is a link or junction.")
                parts = rel_parts + (entry.name,)
                key = _clash_key(parts)
                if key in actual_by_key:
                    raise UnsafeArchivePathError("Unpacked entries collide by name.")
                if stat.S_ISDIR(st.st_mode):
                    actual_by_key[key] = True
                    stack.append((entry.path, parts))
                elif stat.S_ISREG(st.st_mode):
                    actual_by_key[key] = False
                else:
                    raise UnsafeArchivePathError("An unpacked entry is not a regular file.")

    if actual_by_key != expected_by_key:
        raise UnsafeArchivePathError("Unpacked files do not match the checked archive list.")


def _missing_chain(target: Path) -> tuple[bool, list[Path]]:
    existed = os.path.lexists(win_long_path(target))
    if existed:
        return True, []
    missing: list[Path] = []
    cur = target.parent
    while cur != cur.parent and not os.path.lexists(win_long_path(cur)):
        missing.append(cur)
        cur = cur.parent
    missing.reverse()
    return False, missing


def _clear_children(dir_lp: str) -> None:
    if not os.path.lexists(dir_lp):
        return
    with os.scandir(dir_lp) as it:
        entries = list(it)
    for entry in entries:
        st = entry.stat(follow_symlinks=False)
        is_link = (
            stat.S_ISLNK(st.st_mode)
            or entry.is_junction()
            or fork_guard._link_kind(st) != ""
        )
        if is_link:
            if stat.S_ISDIR(st.st_mode) or entry.is_junction():
                os.rmdir(entry.path)
            else:
                os.unlink(entry.path)
        elif stat.S_ISDIR(st.st_mode):
            _clear_children(entry.path)
            os.rmdir(entry.path)
        else:
            try:
                os.unlink(entry.path)
            except PermissionError:
                os.chmod(entry.path, stat.S_IWRITE)
                os.unlink(entry.path)


def _rollback(target: Path, existed_before: bool, created_parents: list[Path]) -> None:
    target_lp = win_long_path(target)
    if os.path.lexists(target_lp):
        _clear_children(target_lp)
        if not existed_before:
            os.rmdir(target_lp)
    if not existed_before:
        for parent in reversed(created_parents):
            parent_lp = win_long_path(parent)
            try:
                if os.path.lexists(parent_lp):
                    os.rmdir(parent_lp)
            except OSError:
                break


def _zip_entries(
    zf: zipfile.ZipFile,
) -> tuple[list[tuple[str, bool, bool, bool]], list[tuple[zipfile.ZipInfo, bool]]]:
    entries: list[tuple[str, bool, bool, bool]] = []
    plan: list[tuple[zipfile.ZipInfo, bool]] = []
    for info in zf.infolist():
        mode = info.external_attr >> 16
        fmt = stat.S_IFMT(mode)
        link = fmt not in (0, stat.S_IFREG, stat.S_IFDIR)
        is_dir = (
            info.is_dir()
            or info.filename.endswith(_SEPS)
            or fmt == stat.S_IFDIR
        )
        encrypted = bool(info.flag_bits & 0x1)
        entries.append((info.filename, is_dir, link, encrypted))
        plan.append((info, is_dir))
    return entries, plan


def _7z_entries(zf) -> list[tuple[str, bool, bool, bool]]:
    needs_pw = getattr(zf, "needs_password", None)
    if bool(getattr(zf, "password_protected", False)) or bool(
        callable(needs_pw) and needs_pw()
    ):
        raise UnsafeArchivePathError(_MSG_PASSWORD)

    entries: list[tuple[str, bool, bool, bool]] = []
    for info in zf.list():
        raw_name = getattr(info, "filename", "")
        posix_mode = getattr(info, "posix_mode", None)
        bad_mode = (
            isinstance(posix_mode, int)
            and stat.S_IFMT(posix_mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
        )
        link = (
            bool(getattr(info, "is_symlink", False))
            or bool(getattr(info, "is_junction", False))
            or bad_mode
        )
        is_dir = bool(getattr(info, "is_directory", False)) or (
            isinstance(raw_name, str) and raw_name.endswith(_SEPS)
        )
        encrypted = bool(getattr(info, "encrypted", False)) or bool(
            getattr(info, "password_protected", False)
        )
        entries.append((raw_name, is_dir, link, encrypted))
    return entries


def unpack_zip(
    zf: zipfile.ZipFile, dest: str | Path, strip: str | None = None
) -> None:
    """Validate archive members and target, extract zip members, and verify the tree."""
    entries, plan = _zip_entries(zf)
    expected = check_names(entries, strip=strip, clean=True)
    target = check_target(dest)
    existed_before, created_parents = _missing_chain(target)
    strip_segs = _strip_segments(strip)

    try:
        os.makedirs(win_long_path(target), exist_ok=True)
        for rel, is_dir in expected.items():
            if is_dir:
                os.makedirs(win_long_path(target.joinpath(*rel.split("/"))), exist_ok=True)
        for info, is_dir in plan:
            if is_dir:
                continue
            parts = _resolved_member_parts(
                info.filename, is_dir=False, strip_segs=strip_segs, clean=True
            )
            assert parts is not None
            out = target.joinpath(*parts)
            os.makedirs(win_long_path(out.parent), exist_ok=True)
            with zf.open(info) as src, open(win_long_path(out), "wb") as dst:
                shutil.copyfileobj(src, dst)
        check_tree(target, expected)
    except BaseException:
        _rollback(target, existed_before, created_parents)
        raise


def unpack_7z(zf, dest: str | Path) -> None:
    """Validate 7z archive members and target, extract via py7zr, and verify the tree."""
    entries = _7z_entries(zf)
    expected = check_names(entries, clean=False)
    target = check_target(dest)
    existed_before, created_parents = _missing_chain(target)

    try:
        os.makedirs(win_long_path(target), exist_ok=True)
        if entries:
            zf.extractall(path=target)
        check_tree(target, expected)
    except BaseException:
        _rollback(target, existed_before, created_parents)
        raise


def names_ok(path: str | Path) -> bool:
    """Return False if ``path`` is a zip or 7z that is unreadable or fails ``check_names``."""
    p = Path(path)
    try:
        if p.is_dir():
            return True
        suffix = p.suffix.lower()
        if suffix == ".zip":
            with zipfile.ZipFile(p, "r") as zf:
                entries, _ = _zip_entries(zf)
                check_names(entries, clean=True)
            return True
        if suffix == ".7z":
            import py7zr

            with py7zr.SevenZipFile(p, "r") as zf:
                check_names(_7z_entries(zf), clean=False)
            return True
        return True
    except fork_policy.PolicyRefusal:
        raise
    except Exception:  # noqa: BLE001 - unreadable or unsafe archive returns False
        return False
