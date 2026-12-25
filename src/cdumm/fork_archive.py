"""Preflight member checks, target checks and post-unpack tree checks for archives."""
from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import subprocess
import time
import zipfile
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from cdumm import fork_guard, fork_policy
from cdumm.engine.safe_extract import UnsafeArchivePathError, win_long_path

_log = logging.getLogger(__name__)
_WAITS = (0.1, 0.2, 0.4, 0.8)   # a virus scanner holds new files for a moment
_BS = chr(92)
_SEPS = ("/", _BS)
_ZIP_CLEAN_TABLE = str.maketrans(':<>|"?*', "_______")
_MSG_PASSWORD = "This archive is password protected."
_MSG_MARKER = "This archive contains the mod manager or the game itself and is not a mod."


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
    if re.match(r"^[a-zA-Z]:", text) or (not clean and ":" in text):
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
    # As upstream, "Sample//a" and "Sample/./a" are a, and "Sample/./" is the wrapper itself.
    rest = "/".join(p for p in rest.replace(_BS, "/").split("/") if p not in ("", "."))
    if not rest:
        if is_dir:
            return None
        raise UnsafeArchivePathError("This archive writes a file onto the destination folder.")
    return _parse_parts(rest, clean=clean)


def _is_root(name: str, is_dir: bool) -> bool:
    """The packed folder itself, as some tools store it."""
    return bool(is_dir and name) and set(name.replace(_BS, "/").split("/")) <= {"", "."}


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
        if _is_root(name, is_dir):
            continue

        parts = _resolved_member_parts(
            name, is_dir=bool(is_dir), strip_segs=strip_segs, clean=clean
        )
        if parts is None:
            continue
        # The guard also sees implied parent directories as markers.
        full_key = _clash_key(parts)
        if "dmm.exe" in full_key.split("/") or "/bin64/crimsondesert.exe/" in f"/{full_key}/":
            raise UnsafeArchivePathError(_MSG_MARKER)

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


def _checked_destination(dest: str | Path, expected: dict[str, bool]) -> Path:
    target = check_target(dest)
    for rel in expected:
        if fork_guard._key(str(target / rel)).endswith(fork_guard._MARKERS):
            raise UnsafeArchivePathError(_MSG_MARKER)
    return target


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


def _remove(path: str, *, directory: bool) -> None:
    remove = os.rmdir if directory else os.unlink
    try:
        remove(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE, follow_symlinks=False)
        remove(path)


def _clear_children(dir_lp: str) -> None:
    with os.scandir(dir_lp) as it:
        entries = list(it)
    for entry in entries:
        # A locked entry must not prevent cleanup of its siblings.
        with suppress(OSError, fork_policy.PolicyRefusal):
            st = entry.stat(follow_symlinks=False)
            directory = stat.S_ISDIR(st.st_mode) or entry.is_junction()
            if stat.S_ISLNK(st.st_mode) or entry.is_junction() or fork_guard._link_kind(st):
                (os.rmdir if directory else os.unlink)(entry.path)
                continue
            if directory:
                _clear_children(entry.path)
            _remove(entry.path, directory=directory)


def _rollback(target: Path, existed_before: bool, created_parents: list[Path]) -> None:
    # Preserve the extraction error even if a partial tree remains locked.
    with suppress(OSError, fork_policy.PolicyRefusal):
        _clear_children(win_long_path(target))
    if not existed_before:
        for directory in (target, *reversed(created_parents)):
            with suppress(OSError, fork_policy.PolicyRefusal):
                _remove(win_long_path(directory), directory=True)


def _move(source: Path, target: Path) -> None:
    for wait in _WAITS:
        with suppress(PermissionError):
            os.replace(source, target)
            return
        time.sleep(wait)
    os.replace(source, target)


def _discard(folder: Path) -> None:
    for wait in (0, *_WAITS):
        time.sleep(wait)
        _rollback(folder, False, [])
        if not os.path.lexists(win_long_path(folder)):
            return


def _put_back(old: Path, folder: Path) -> None:
    """Give a stored folder its name back, as a copy if another program keeps it from moving.

    What has the name counts as complete at the next start, so it never holds a part.
    If nothing works, ``old`` stays as it is and :func:`restore_folders` tries again.
    """
    with suppress(OSError, fork_policy.PolicyRefusal):
        _move(old, folder)
        return
    copy = old.with_name(old.name.removesuffix("-old") + "-copy")
    try:
        shutil.copytree(old, copy)
        _move(copy, folder)
    except (OSError, fork_policy.PolicyRefusal) as exc:
        _log.warning("Could not put %s back yet: %s", folder, exc)
        _discard(copy)
    else:
        _discard(old)


def refill_folder(folder: Path, unpack) -> Path | None:
    """Unpack beside ``folder`` and take its place only once that has worked.

    A stored folder can hold the only copy of a card's files. Whatever fails or is
    refused, it stays as it was. ``unpack(path)`` gives None when it failed.
    """
    # A leading dot is never a mod id: the start-up clean-up removes what a crash leaves.
    fresh = folder.with_name(f".{folder.name}-{uuid4().hex[:8]}")
    old = fresh.with_name(fresh.name + "-old")
    try:
        if unpack(fresh) is None:
            return None
        if not any(files for _, _, files in os.walk(win_long_path(fresh))):
            _log.warning("Kept %s: the new one would hold no file", folder)
            return None
        _move(folder, old)
        try:
            _move(fresh, folder)
        except BaseException:
            _put_back(old, folder)
            raise
        _discard(old)
        return folder
    except OSError as exc:
        _log.warning("Could not renew %s: %s", folder, exc)
        return None
    finally:
        _discard(fresh)


def restore_folders(parent: Path) -> dict[str, str]:
    """Put back what a crash between the two moves of a swap left aside.

    :func:`refill_folder` swaps, and so does the importer (_move_source_copy_in), whose
    names come from mkdtemp.

    Gives the folders that can't be moved yet, each with the id of its mod. Until they are
    back they must not be deleted, and the mod must keep its row and get no new folder.
    """
    waiting = {}
    if not parent.is_dir():
        return waiting
    with os.scandir(parent) as entries:
        aside = [(entry.stat(follow_symlinks=False).st_birthtime_ns, entry.name, match[1])
                 for entry in entries
                 if (match := re.fullmatch(r"\.(\d+)-[a-z0-9_]{8}-old", entry.name))]
    # Of two for one mod, the one made last was in use last. The other is what an earlier
    # swap could not delete.
    for _, name, mod_id in sorted(aside, reverse=True):
        if mod_id not in waiting.values() and not (parent / mod_id).exists():
            try:
                _move(parent / name, parent / mod_id)
            except (OSError, fork_policy.PolicyRefusal) as exc:
                _log.warning("Could not put %s back: %s", parent / name, exc)
                waiting[name] = mod_id
    return waiting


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


_BAD_RAR = "7-Zip could not give a clear list of the files in this RAR archive."
_VOLUMES = "This RAR is split into parts. Please use a single archive."
_RAR_LINKS = ("Symbolic Link", "Hard Link", "Copy Link")
_RAR_HEADER = {"Path", "Type", "Solid", "Blocks", "Multivolume", "Volumes"}
_RAR_REQUIRED = {"Path", "Folder", "Size", "Packed Size", "Attributes", "Encrypted",
                 "Solid", "Split Before", "Split After"}
_RAR5_REQUIRED = _RAR_REQUIRED | {"Alternate Stream", "Characteristics", *_RAR_LINKS}
_RAR_SENSITIVE = re.compile(r"link|stream|volume|split|encrypt|error|junction", re.I)


def _rar_fields(block: str, required: set[str]) -> dict[str, str]:
    fields = {}
    seen = set()
    for line in block.split("\n"):
        key, sep, value = line.partition(" = ")
        if (not sep or not key or key.strip() != key or key.casefold() in seen
                or (not fields and key != "Path")
                or (key not in required and key not in ("Encrypted", "Volume Index")
                    and _RAR_SENSITIVE.search(key))):
            raise UnsafeArchivePathError(_BAD_RAR)
        seen.add(key.casefold())
        fields[key] = value
    if not required.issubset(fields) or not fields["Path"] or fields["Solid"] not in ("+", "-"):
        raise UnsafeArchivePathError(_BAD_RAR)
    return fields


def _rar_entries(output: bytes) -> list[tuple[str, bool, bool, bool]]:
    """Read the Windows 7-Zip technical listing without trimming member names."""
    try:
        text = output.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise UnsafeArchivePathError(_BAD_RAR) from exc
    # 7-Zip prints multiline comments verbatim as the last header field.
    # Only the complete closing boundary is structural. Never restart the
    # header at a "--" inside a comment or accept two possible boundaries.
    if not text.startswith("Path = "):
        text = ("\n" + text).partition("\n--\n")[2]
    separator = "\n----------\n"
    prefix, opening, body = text.partition("\nComment = \n{\n")
    if opening and separator not in prefix:
        closing = "\n}\n" + separator
        if body.count(closing) != 1:
            raise UnsafeArchivePathError(_BAD_RAR)
        text = prefix + "\nComment = \n" + separator + body.partition(closing)[2]
    if re.search(r"[\r\x85\u2028\u2029]", text) or text.count(separator) != 1:
        raise UnsafeArchivePathError(_BAD_RAR)
    preamble, members = text.split(separator)
    # Bytes behind the archive: 7-Zip says so in the header and counts it at the end.
    note, count = "\nWARNINGS:\nThere are data after the end of archive\n", "\n\nWarnings: 1\n"
    if preamble.count(note) == 1 and members.endswith(count):
        preamble, members = preamble.replace(note, "\n"), members[:-len(count)]
    header = _rar_fields(preamble.rstrip("\n"), _RAR_HEADER)
    if header["Type"] not in ("Rar", "Rar5"):
        raise UnsafeArchivePathError(_BAD_RAR)
    if header.get("Multivolume") != "-" or header.get("Volumes") != "1":
        raise UnsafeArchivePathError(_VOLUMES)
    rar5 = header["Type"] == "Rar5"
    if header.get("Encrypted", None if rar5 else "-") != "-":
        raise UnsafeArchivePathError(_MSG_PASSWORD)

    entries = []
    blocks = 0
    for block in members.rstrip("\n").split("\n\n"):
        item = _rar_fields(block, _RAR5_REQUIRED if rar5 else _RAR_REQUIRED)
        # Nothing may stand between a name and its record.
        if (not block.partition("\n")[2].startswith("Folder = ")
                or item["Folder"] not in ("+", "-") or item["Encrypted"] not in ("+", "-")
                or not item["Size"].isdigit() or not item["Packed Size"].isdigit()):
            raise UnsafeArchivePathError(_BAD_RAR)
        if item.get("Split Before") != "-" or item.get("Split After") != "-":
            raise UnsafeArchivePathError(_VOLUMES)
        if rar5 and item["Alternate Stream"] != "-":
            raise UnsafeArchivePathError("This RAR contains a file stream.")
        # RAR4 reports Unix links only in the mode, e.g. " lrwxrwxrwx".
        attrs = item["Attributes"].split()
        link = (any(item.get(k) for k in _RAR_LINKS) or "Link:" in item.get("Characteristics", "")
                or any(a.startswith(("l", "b", "c", "s", "p")) or "L" in a for a in attrs))
        if item["Solid"] == "-":
            blocks += 1
        elif not entries or header["Solid"] != "+":
            raise UnsafeArchivePathError(_BAD_RAR)
        entries.append((item["Path"], item["Folder"] == "+", link, item["Encrypted"] == "+"))

    # A line break in a name must not manufacture another complete record.
    # Solid continuations belong to the preceding compression block.
    if header.get("Blocks") != str(blocks):
        raise UnsafeArchivePathError(_BAD_RAR)
    return entries


def _run_rar(action: str, archive: Path, *args) -> bytes:
    try:
        result = fork_policy.run_7zip(action, archive, *args)
    except FileNotFoundError as exc:
        from cdumm.fork_process import SEVEN_ZIP

        raise UnsafeArchivePathError(f"RAR mods need 7-Zip installed at {SEVEN_ZIP}.") from exc
    except subprocess.TimeoutExpired as exc:
        raise UnsafeArchivePathError("7-Zip took too long to read this RAR.") from exc
    if result.returncode:
        if b"Enter password" in result.stdout or b"Enter password" in result.stderr:
            raise UnsafeArchivePathError(_MSG_PASSWORD)
        detail = result.stderr.strip() or result.stdout.strip() or b"Archive error"
        last = detail.splitlines()[-1].decode("utf-8", errors="replace")
        raise UnsafeArchivePathError(f"7-Zip could not read this RAR. {last}")
    return result.stdout


def unpack_rar(archive: str | Path, dest: str | Path) -> None:
    """Only give 7-Zip a checked RAR and an empty, writable destination."""
    source = Path(archive).absolute()
    before = source.stat()

    def check_source():
        current = source.stat()
        if (before.st_size, before.st_mtime_ns) != (current.st_size, current.st_mtime_ns):
            raise UnsafeArchivePathError("This RAR changed while it was being read.")

    entries = _rar_entries(_run_rar("list", source))
    expected = check_names(entries, clean=False)
    target = _checked_destination(dest, expected)
    existed_before, created_parents = _missing_chain(target)
    try:
        os.makedirs(win_long_path(target), exist_ok=True)
        check_source()
        _run_rar("extract", source, target)
        check_tree(target, expected)
        check_source()
    except BaseException:
        _rollback(target, existed_before, created_parents)
        raise


def unpack_zip(
    zf: zipfile.ZipFile, dest: str | Path, strip: str | None = None
) -> None:
    """Validate archive members and target, extract zip members, and verify the tree."""
    entries, plan = _zip_entries(zf)
    expected = check_names(entries, strip=strip, clean=True)
    target = _checked_destination(dest, expected)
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
    target = _checked_destination(dest, expected)
    existed_before, created_parents = _missing_chain(target)

    try:
        os.makedirs(win_long_path(target), exist_ok=True)
        members = [name for name, is_dir, *_ in entries if not _is_root(name, is_dir)]
        if len(members) < len(entries):
            zf.extract(path=target, targets=members)    # py7zr refuses the root itself
        elif entries:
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
