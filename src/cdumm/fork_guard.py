"""Fail-closed write guard for the companion build.

The guard has one audit hook and one decision function.  It accepts only
explicitly normalised Windows paths, pins saves and app data when installed,
discovers game and DMM markers before every write, and records every refusal.
Runtime operations require a selected game and a live thread-local scope.
Dry-run mode is latched for the process.  The module is standard-library-only,
has no mutable escape hatch or environment switch, and keeps the decision return as its final
statement so the test suite can pin the ordering of checks.
"""
from __future__ import annotations

import os
import stat
import sys
import threading
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

_SENTINEL = "_cdumm_fork_guard"
_AUDITED_PYTHON = (3, 14)        # the event table below was checked against this version only
_ENABLED_ACTIONS = frozenset()   # runtime purposes that may open a scope; later tasks add theirs
_MISS_SECONDS = 2.0              # how long "no marker in this folder" is believed
_TREE_LIMIT = 200_000            # entries looked at before a folder move or delete is refused
_RECORD_LIMIT = 2000

# ---------------------------------------------------------------- 1. state


class _State:
    """Everything that can change.  A second copy of this module adopts the first one's."""

    def __init__(self):
        self.lock: threading.RLock = threading.RLock()
        self.tls: threading.local = threading.local()
        self.installed: bool = False
        self.probed: bool = False
        self.sequence: int = 0
        self.records: list[BlockedAction] = []
        self.roots: dict[str, str] = {}
        self.misses: dict[str, float] = {}
        self.selected: str | None = None
        self.selected_path: str = ""
        self.epoch: int = 0
        self.app: tuple[str, ...] = ()
        self.external: frozenset[str] = frozenset()
        self.stage_on: bool = False
        self.stage: str | None = None
        self.hosts: frozenset[str] = frozenset()
        self.code_seen: dict[str, bool] = {}


_S = getattr(sys, _SENTINEL, None)
if _S is None:
    class PolicyRefusal(RuntimeError):
        def __init__(self, message: str, sequence: int | None = None):
            super().__init__(message)
            self.sequence = sequence

    class _InterpreterUnavailable(PolicyRefusal, ModuleNotFoundError):
        """Optional interpreter probes must see an absent module, without a report."""

    @dataclass(frozen=True)
    class BlockedAction:
        sequence: int
        event: str
        paths: tuple[str, ...]
        message: str

    _S = _State()
    _S.PolicyRefusal, _S.BlockedAction = PolicyRefusal, BlockedAction
    _S.InterpreterUnavailable = _InterpreterUnavailable
    setattr(sys, _SENTINEL, _S)      # set at first import, so a reload or a second copy shares it
else:
    # Imported a second time under another name: same state, same classes.
    PolicyRefusal, BlockedAction = _S.PolicyRefusal, _S.BlockedAction
    _InterpreterUnavailable = _S.InterpreterUnavailable


class _Deny(Exception):
    """Internal 'no'.  Turned into exactly one record and one PolicyRefusal by _refuse."""


_MSG = {
    "saves": "CDUMM stopped a change to your saves. Choose another folder.",
    "dmm": "CDUMM stopped a change to DMM's folder. Choose another folder.",
    "game": "CDUMM stopped a change to the game folder.",
}
_MSG_UNSURE = "CDUMM could not check this change, so it was stopped."
_MSG_FOREIGN = "CDUMM only writes to its own folders and to files you chose."

# ---------------------------------------------------------------- 2. location

_BAD_CHARS = frozenset('<>:"|?*')
_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{name}{n}" for name in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3"])
_HARMLESS_DEVICES = frozenset(["NUL", "CON", "CONIN$", "CONOUT$"])
_REPARSE = 0x400
_LINK_TAGS = frozenset([0xA000000C, 0xA0000003])      # symlink, junction: what rmtree treats as a link
_PLAIN_TAGS = frozenset([0x80000017, 0x80000013])     # compressed system file, deduplicated file


def _link_kind(info) -> str:
    """'' for an ordinary entry, 'link' for a symlink or junction, 'odd' for anything unknown.

    The reparse attribute alone says little: OneDrive, compressed and deduplicated files
    carry it too and are ordinary files.
    """
    if not info.st_file_attributes & _REPARSE:
        return ""
    tag = info.st_reparse_tag
    if tag in _LINK_TAGS:
        return "link"
    if tag in _PLAIN_TAGS or tag & 0xFFFF0FFF == 0x9000001A:      # cloud files
        return ""
    return "odd"


if os.name == "nt":
    import ctypes

    _compare_ordinal = ctypes.WinDLL("kernel32").CompareStringOrdinal
    _compare_ordinal.argtypes = (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p,
                                 ctypes.c_int, ctypes.c_int)
    _compare_ordinal.restype = ctypes.c_int
else:
    _compare_ordinal = None


def _same_name(a: str, b: str) -> bool:
    """Grants use Windows ordinal comparison. Case-sensitive directories remain unsupported."""
    return a == b or (len(a) == len(b) and _compare_ordinal(a, -1, b, -1, True) == 2)


def _below(path: str, root: str) -> bool:
    path, root = path.rstrip("\\"), root.rstrip("\\")
    return path[len(root):len(root) + 1] in ("", "\\") and _same_name(path[:len(root)], root)


def _key(path: str) -> str:
    # Coarser than NTFS on purpose: two names NTFS treats as one must never get two keys.
    return path.rstrip("\\").upper().casefold()


def _inside(key: str, root: str) -> bool:
    return key == root or key.startswith(root + "\\")


def _text(raw) -> str:
    if isinstance(raw, int):
        raise _Deny("a file descriptor instead of a path")
    value = os.fspath(raw)
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise _Deny("not a usable path")
    return value


def _is_letter(char: str) -> bool:
    return len(char) == 1 and char.isascii() and char.isalpha()


def _drive_path(text: str) -> str | None:
    """Return 'X:\\a\\b' for an accepted form, None for a harmless device, else refuse.

    Accepted: X:\\..., \\\\?\\X:\\..., \\\\.\\X:\\..., local admin shares \\\\localhost\\X$\\... (also behind
    \\\\?\\UNC\\), NUL, the console names and \\\\.\\pipe\\name.  Everything else is refused:
    there is no branch that strips an unknown prefix and carries on.
    """
    s = text.replace("/", "\\")
    if s.upper() in _HARMLESS_DEVICES:
        return None
    if s.startswith(("\\\\?\\", "\\\\.\\")):
        rest = s[4:]
        # Even a pipe prefix can name a file when Windows folds dots.
        if any(part in (".", "..") or part[-1] in ". " for part in rest.split("\\") if part):
            raise _Deny("dots in a device path")
        upper = rest.upper()
        if upper in _HARMLESS_DEVICES or (upper.startswith("PIPE\\") and len(rest) > 5):
            return None
        if upper.startswith("UNC\\"):
            s = "\\\\" + rest[4:]
        elif len(rest) >= 3 and _is_letter(rest[0]) and rest[1:3] == ":\\":
            s = rest
        else:
            raise _Deny("a device or volume path")       # Volume{..}, GLOBALROOT, HarddiskVolumeN, C: raw
    if s.startswith("\\\\"):
        parts = s[2:].split("\\", 2)
        local = len(parts) >= 2 and parts[0].upper() in _S.hosts
        if not (local and len(parts[1]) == 2 and _is_letter(parts[1][0]) and parts[1][1] == "$"):
            raise _Deny("a network path")
        s = parts[1][0] + ":\\" + (parts[2] if len(parts) > 2 else "")
    elif len(s) >= 2 and s[1] == ":":
        if not _is_letter(s[0]) or len(s) < 3 or s[2] != "\\":
            raise _Deny("a drive-relative path")         # 'C:' and 'C:name'
    else:
        # Relative and rooted paths depend on the working folder, which another thread or a
        # file dialog can change between this check and the write.  Callers pass full paths.
        raise _Deny("a path without a drive (relative)")
    parts = []
    for part in s[3:].split("\\"):
        if part == "":
            continue
        if part in (".", ".."):
            if part == ".." and parts:
                parts.pop()                              # Windows folds '..' as text, before any link
            continue
        if part[-1] in ". ":
            raise _Deny("a name ending in a dot or space")
        if any(c in _BAD_CHARS or c < " " for c in part):
            raise _Deny("a stream or a character Windows does not allow")
        if part.split(".")[0].rstrip(" ").upper() in _RESERVED:
            raise _Deny("a reserved device name")
        parts.append(part)
    return s[0].upper() + ":\\" + "\\".join(parts)


def _long(path: str) -> str:
    """Use extended names for disk queries even if the process has a MAX_PATH limit."""
    return "\\\\?\\" + path


def _real(path: str) -> str:
    """Follow every link, subst drive and short name; a missing end is kept as written."""
    try:
        found = os.path.realpath(_long(path), strict=os.path.ALLOW_MISSING)
    except (OSError, ValueError) as exc:
        raise _Deny(f"a path that cannot be resolved ({type(exc).__name__})") from None
    resolved = _drive_path(found)          # a mapped drive comes back as \\server\share
    if resolved is None:
        raise _Deny("a path that resolves to a device")
    return resolved


def _lstat(path: str):
    try:
        return os.lstat(_long(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _Deny(f"a path that cannot be examined ({type(exc).__name__})") from None


def _locate(raw):
    """None for a harmless device, else (lexical, entry, final, stat of final or None).

    entry = the name inside its real parent folder: what delete, rename and mkdir act on.
    final = what the name leads to after its own link: what open and chmod act on.
    Both are judged, always, so no event needs to know which of the two it uses.
    """
    lexical = _drive_path(_text(raw))
    if lexical is None:
        return None
    head, _, leaf = lexical.rpartition("\\")
    entry = _real(lexical) if not leaf else _real(head + "\\").rstrip("\\") + "\\" + leaf
    info = _lstat(entry)
    final = entry
    if info is not None:
        final = _real(entry)
        if info.st_file_attributes & _REPARSE:
            info = _lstat(final)
        else:
            entry = final
    return lexical, entry, final, info


# ---------------------------------------------------------------- 3. roots

_RANK = {"game": 1, "dmm": 2, "saves": 3}            # saves and DMM win an overlap


def _add_root(path: str, kind: str) -> None:
    keys = {_key(path)}
    try:
        keys.add(_key(_real(path)))
    except _Deny:
        pass
    with _S.lock:
        roots = dict(_S.roots)
        for key in keys:
            if _RANK[kind] > _RANK.get(roots.get(key), 0):
                roots[key] = kind
        _S.roots = roots                             # replaced whole: readers never see half an update


def _exists(path: str) -> bool:
    try:
        os.lstat(_long(path))
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:                           # a marker we cannot look at counts as uncertain
        raise _Deny(f"a folder whose owner cannot be checked ({type(exc).__name__})") from None


def _discover(path: str) -> None:
    """Look for DMM.exe and bin64\\CrimsonDesert.exe in path and every folder above it.

    No depth limit: a path has few parts.  A hit is remembered for good (the marker may
    vanish later); a miss is believed for _MISS_SECONDS, then looked at again.
    """
    now = time.monotonic()
    parts = path.rstrip("\\").split("\\")
    for count in range(len(parts), 0, -1):
        folder = "\\".join(parts[:count])
        key = _key(folder)
        if key in _S.roots or _S.misses.get(key, 0.0) > now:
            continue
        if count == 1:
            folder += "\\"  # A bare drive means its current directory.
        if _exists(os.path.join(folder, "DMM.exe")):
            _add_root(folder, "dmm")
        elif _exists(os.path.join(folder, "bin64\\CrimsonDesert.exe")):
            _add_root(folder, "game")
        else:
            if len(_S.misses) > 20_000:
                _S.misses.clear()
            _S.misses[key] = now + _MISS_SECONDS


def _covering(keys) -> dict:
    """Protected roots that hold any of the keys; refuses a key that holds a root itself."""
    found = {}
    for root, kind in _S.roots.items():
        for key in keys:
            if _inside(key, root):
                found[root] = kind
            elif _inside(root, key):
                raise _Deny(_MSG[kind])               # the folder above a protected one
    return found


def _worst(covering: dict) -> str:
    return max(covering.values(), key=_RANK.__getitem__)


def _require_clean_tree(folder: str) -> None:
    """Before a whole folder is moved or deleted: nothing protected may be inside.

    Does not enter links (deleting or moving a link leaves its target alone) and gives
    up with a refusal at _TREE_LIMIT entries, so it can never crawl a drive.
    """
    seen = 0
    todo = [folder]
    while todo:
        current = todo.pop()
        try:
            with os.scandir(_long(current)) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _TREE_LIMIT:
                        raise _Deny("CDUMM will not move or delete a folder this large "
                                    "because it cannot check what is inside.")
                    name = _key(entry.name)
                    if name == "dmm.exe":
                        _add_root(current, "dmm")
                        raise _Deny(_MSG["dmm"])
                    info = entry.stat(follow_symlinks=False)
                    if _link_kind(info) == "odd":
                        raise _Deny("a folder with an entry of an unknown kind inside")
                    child = current + "\\" + entry.name
                    if name == "bin64" and _exists(child + "\\CrimsonDesert.exe"):
                        _add_root(current, "game")
                        raise _Deny(_MSG["game"])
                    if stat.S_ISDIR(info.st_mode) and not _link_kind(info):
                        todo.append(child)
        except OSError as exc:
            raise _Deny(f"a folder whose content cannot be checked ({type(exc).__name__})") from None


# ---------------------------------------------------------------- 4. the decision

_RT = "bin64\\cdumm"
_ASI = "bin64\\cdummruntime.asi"
_DMM_ASI = "bin64\\dmmruntime.asi"
_MARKERS = ("\\dmm.exe", "\\bin64\\crimsondesert.exe")
_SIDE_FILES = ("-journal", "-wal", "-shm")


@dataclass(frozen=True)
class _Purpose:
    """What one runtime purpose may do, as names relative to the selected game (keys)."""
    write: frozenset = frozenset()       # exact names that may be created or written
    write_below: bool = False            # ... and anything below bin64\cdumm
    delete: frozenset = frozenset()
    delete_below: bool = False
    renames: frozenset = frozenset()     # exact (from, to) pairs
    rename_below: bool = False           # both ends below bin64\cdumm
    by_function: bool = False            # renames only through rename_runtime()


_OWN = frozenset([_RT, _ASI, _ASI + ".tmp"])
_SCOPES = {
    # Apply may stage and replace the runtime plugin, but never deletes the
    # live plugin itself.  Revert removes only CDUMM's private runtime folder.
    "apply": _Purpose(write=_OWN, write_below=True,
                      delete=frozenset([_RT, _ASI + ".tmp"]), delete_below=True,
                      renames=frozenset([(_ASI + ".tmp", _ASI)]), rename_below=True),
    "revert": _Purpose(delete=frozenset([_RT]), delete_below=True),
    "switch": _Purpose(by_function=True, renames=frozenset([
        (_DMM_ASI, _DMM_ASI + ".disabled"), (_DMM_ASI + ".disabled", _DMM_ASI),
        (_ASI, _ASI + ".disabled"), (_ASI + ".disabled", _ASI)])),
}


@dataclass(frozen=True)
class _Scope:
    purpose: str
    epoch: int
    frame: object
    root: str


def _live_scope():
    """The runtime scope of this thread, only while the frame that opened it is running.

    A scope left open by a suspended generator, or by a thread that is gone, has its
    frame off the stack and therefore allows nothing.
    """
    scope = getattr(_S.tls, "scope", None)
    if scope is None or scope.epoch != _S.epoch or scope.purpose not in _ENABLED_ACTIONS:
        return None
    frame = sys._getframe(1)
    while frame is not None:
        if frame is scope.frame:
            return scope
        frame = frame.f_back
    return None


def _runtime_grant(op: str, entry: str, final: str, covering: dict, partner) -> str:
    """Inside a protected folder only an exact runtime permission helps."""
    message = _MSG[_worst(covering)]
    scope = _live_scope()
    if scope is None or _S.stage_on or sys.is_finalizing():
        raise _Deny(message)
    root = scope.root
    if root != _S.selected or set(covering) != {root}:
        raise _Deny(message)
    here = _key(entry)
    if here != _key(final) or here == root:
        raise _Deny(message)                           # a link inside the runtime folder; the root itself
    if not _inside(here, root) or not _below(entry, _S.selected_path):
        raise _Deny(message)
    rel = here[len(root) + 1:]
    rules = _SCOPES[scope.purpose]
    below = rel.startswith(_RT + "\\")
    if op in ("rename-from", "rename-to"):
        other = _locate(partner)
        if other is None or not _inside(_key(other[1]), root) or _key(other[1]) == root:
            raise _Deny(message)
        other_rel = _key(other[1])[len(root) + 1:]
        pair = (rel, other_rel) if op == "rename-from" else (other_rel, rel)
        allowed = pair in rules.renames or (
            rules.rename_below and below and other_rel.startswith(_RT + "\\"))
        if rules.by_function:                          # switching: no os.replace, only our own rename
            ends = (here, _key(other[1])) if op == "rename-from" else (_key(other[1]), here)
            allowed = allowed and getattr(_S.tls, "pending", None) == ends
    elif op in ("delete", "tree"):
        allowed = rel in rules.delete or (rules.delete_below and below)
    elif op == "write":
        allowed = rel in rules.write or (rules.write_below and below)
    else:
        allowed = False
    if not allowed:
        raise _Deny(message)
    return "runtime:" + scope.purpose


def _owned_grant(entry: str, final: str) -> str:
    """Outside protected folders: our app data, the claimed dry-run folder, chosen places."""
    zone = None
    for path in (entry, final):                        # the name and what it leads to, both
        if any(_below(path, root) for root in _S.app):
            zone = "appdata"
        elif _S.stage is not None and _below(path, _S.stage):
            zone = "stage"
        elif not _S.stage_on and any(_below(path, root) for root in _S.external):
            zone = "external"                          # a dry run closes every chosen place but its own
        else:
            raise _Deny(_MSG_FOREIGN)
        if sys.is_finalizing() and zone != "appdata":
            raise _Deny("CDUMM stopped a change made while it was closing.")
    return zone


def _decide(op: str, raw, partner=None) -> str:
    """Judge one target of one change.  Returns the name of the rule that allows it.

    THE ONLY RETURN IS THE LAST LINE.  Every refusal is a raise.  Whatever grants the
    change (runtime scope, dry run, app data, chosen file), the link and tree checks
    after it still run.  tests/fork pins this with an AST check; keep it that way.

    op: "write" (create, write, metadata), "delete", "tree" (delete or move a folder),
        "rename-from" / "rename-to" (partner = the other end), "point" (what a new link
        will lead to), "pipe" (must be a pipe name).
    """
    place = _locate(raw)
    if place is None:
        grant = "device"                               # NUL, console, \\.\pipe\name: not a file
    elif op == "pipe":
        raise _Deny("a pipe name that is a file")
    else:
        lexical, entry, final, info = place
        for path in dict.fromkeys((lexical, entry, final)):
            _discover(path)
        covering = _covering(dict.fromkeys((_key(lexical), _key(entry), _key(final))))
        if op == "point":
            if covering:
                raise _Deny(_MSG[_worst(covering)])    # no new link may lead into a protected folder
            grant = "pointer"
        else:
            if covering:
                grant = _runtime_grant(op, entry, final, covering, partner)
            else:
                grant = _owned_grant(entry, final)
            if op in ("write", "rename-to", "sqlite") and any(
                    _key(path).endswith(_MARKERS) for path in (entry, final)):
                raise _Deny("CDUMM does not create a file named like the program of the game or of DMM.")
            # A journal planted by native code or another process beside an open
            # rollback-mode database is invisible to Python's audit hook.
            if op in ("write", "rename-to") and _key(entry).endswith(_SIDE_FILES):
                owner = _lstat(entry[:entry.rindex("-")])
                if owner is not None and not stat.S_ISDIR(owner.st_mode):
                    raise _Deny("CDUMM does not write the side files of a database.")
            if info is not None and _link_kind(info):
                raise _Deny("a link that could not be followed to its end")
            # Removing one name of a file leaves its content alone; every other change through
            # a file with a second name could reach a save.
            if op != "delete" and info is not None and stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                raise _Deny("CDUMM stopped a change to a file that has a second name (hard link).")
            if op in ("tree", "rename-from") and info is not None and stat.S_ISDIR(info.st_mode):
                _require_clean_tree(final)
    return grant


# ---------------------------------------------------------------- 5. event table
#
# Each handler returns the targets of one audit event as (op, path, partner) tuples.
# DESIGN.md has the same table in words.  Three classes, nothing else:
#   listed in _HANDLERS            -> its targets go through _decide
#   listed in _IGNORED / prefixes  -> reads, network events, interpreter internals
#   anything else                  -> refused if it carries text or a path (closed default)

_OPEN_READ_FLAGS = (os.O_BINARY | os.O_TEXT | os.O_NOINHERIT | os.O_SEQUENTIAL | os.O_RANDOM
                    | getattr(os, "O_SHORT_LIVED", 0) | 0x2000 | 0x10000 | 0x20000 | 0x40000
                    ) if os.name == "nt" else 0
_FILE_READ_ACCESS = 0x80000000 | 0x20000000 | 0x1 | 0x8 | 0x20 | 0x80 | 0x20000 | 0x100000
_OPEN_EXISTING = 3
_DELETE_ON_CLOSE = 0x04000000


def _no_dir_fd(args, *positions) -> None:
    for position in positions:
        if len(args) > position and args[position] not in (None, -1):
            raise _Deny("a path relative to an open folder (dir_fd)")


def _arg(args, index):
    if len(args) <= index:
        raise _Deny("an audit event with fewer arguments than expected")
    return args[index]


def _ev_open(args):
    path, mode, flags = _arg(args, 0), _arg(args, 1), _arg(args, 2)
    if isinstance(path, int):
        return ()          # wraps a descriptor that exists already: no new access is handed out
    reads = isinstance(flags, int) and not flags & 3 and not flags & ~_OPEN_READ_FLAGS
    if reads and (mode is None or (isinstance(mode, str) and not set(mode) & set("wax+"))):
        return ()          # read only: plain flags and a plain mode, everything else is a write
    return (("write", path, None),)


def _ev_create_file(args):
    name, access, flags = _arg(args, 0), _arg(args, 1), _arg(args, 4)
    reads = (isinstance(access, int) and not access & ~_FILE_READ_ACCESS
             and _arg(args, 3) == _OPEN_EXISTING
             and isinstance(flags, int) and not flags & _DELETE_ON_CLOSE)
    return () if reads else (("write", name, None),)


def _first(op, *dir_fds):
    def handler(args):
        _no_dir_fd(args, *dir_fds)
        return ((op, _arg(args, 0), None),)
    return handler


def _second(op):
    return lambda args: ((op, _arg(args, 1), None),)


def _ev_mkdir(args):
    _no_dir_fd(args, 2)
    path = _arg(args, 0)
    lexical = _drive_path(_text(path))
    if lexical is not None and _exists(lexical):
        return ()
    return (("write", path, None),)


def _ev_rename(args):
    _no_dir_fd(args, 2, 3)
    src, dst = _arg(args, 0), _arg(args, 1)
    return (("rename-from", src, dst), ("rename-to", dst, src))


def _ev_move(args):
    return (("tree", _arg(args, 0), None), ("write", _arg(args, 1), None))


def _ev_link(args):
    _no_dir_fd(args, 2, 3)
    return (("write", _arg(args, 0), None), ("write", _arg(args, 1), None))


def _ev_symlink(args):
    _no_dir_fd(args, 2)
    target, link = _text(_arg(args, 0)).replace("/", "\\"), _text(_arg(args, 1))
    if not target.startswith("\\") and target[1:2] != ":":
        # The stored target is relative to the actual parent, including junction hops.
        place = _locate(link)
        if place is None:
            raise _Deny("a device instead of a link")
        target = os.path.join(os.path.dirname(place[1]), target)
    return (("write", link, None), ("point", target, None))


def _ev_junction(args):
    return (("write", _arg(args, 1), None), ("point", _arg(args, 0), None))


_SQLITE_OPTIONS = {
    "mode": ("ro", "rw", "rwc", "memory"),
    "cache": ("private", "shared"),
    "immutable": ("1",),
    "nolock": ("0", "1"),
}


def _ev_sqlite_extension(args):
    raise _Deny("CDUMM does not load SQLite extensions.")


def _no_super_journal(journal: str) -> None:
    """SQLite recovery can remove a second file named by the journal trailer."""
    try:
        with open(_long(journal), "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(size - 8, 0))
            trailer = stream.read(8)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:
        raise _Deny(f"a database journal that cannot be examined ({type(exc).__name__})") from None
    if trailer == b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7":
        raise _Deny("CDUMM does not open a database whose journal names another file.")


def _ev_sqlite_handle(args):
    if getattr(type(_arg(args, 0)), "_cdumm_guarded", None) is not True:
        raise _Deny("CDUMM only opens databases through connect_db.")
    return ()


def _ev_sqlite(args):
    """SQLite writes in C, unseen.  The database and its three side files are judged here."""
    mark = getattr(_S.tls, "sqlite_open", None)
    if mark is None or mark[0] != _arg(args, 0):
        raise _Deny("CDUMM only opens databases through connect_db.")
    name = _text(_arg(args, 0))
    if name == ":memory:":
        return ()
    if name.startswith("file:"):
        if mark[1] is not True or "#" in name:
            raise _Deny("an ambiguous database address")
        body, _, query = name[5:].partition("?")
        options = {}
        if query:
            for item in query.split("&"):
                key, _, value = item.partition("=")
                if key in options or value not in _SQLITE_OPTIONS.get(key, ()):
                    raise _Deny("an ambiguous database option")
                options[key] = value
        if "immutable" in options and options != {"mode": "ro", "immutable": "1"}:
            raise _Deny("an ambiguous immutable database address")
        if body.startswith("//"):
            host, _, rest = body[2:].partition("/")
            if host.lower() not in ("", "localhost"):
                raise _Deny("a database address on another computer")
            body = "/" + rest
        raw = body.encode("utf-8")
        out, i = bytearray(), 0
        while i < len(raw):
            if raw[i] == 0x25:
                pair = raw[i + 1:i + 3]
                if len(pair) != 2 or any(c not in b"0123456789abcdefABCDEF" for c in pair):
                    raise _Deny("a database address with a broken escape")
                out.append(int(pair, 16))
                i += 3
            else:
                out.append(raw[i])
                i += 1
        try:
            name = out.decode("utf-8")
        except UnicodeDecodeError:
            raise _Deny("a database address with a broken escape") from None
        if not name or "\x00" in name:
            raise _Deny("an invalid database name")
        if name == ":memory:" or options.get("mode") == "memory" or "immutable" in options:
            return ()
        if len(name) >= 3 and name[0] == "/" and name[2] == ":":
            name = name[1:]
    # A live runtime scope grants ordinary writes, never a database handle
    # that could continue writing after the scope ends. Even ro can create WAL files.
    # SQLite appends suffixes to the normalized lexical name, preserving aliases.
    base = _drive_path(name)
    if base is None:
        raise _Deny("a device instead of a database")
    _no_super_journal(base + "-journal")
    return tuple(("sqlite", base + tail, None) for tail in ("", "-wal", "-shm", "-journal"))


def _code_is_protected(name: str) -> bool:
    try:
        text = name.replace("/", "\\")
        if not (text[1:3] == ":\\" or text.startswith("\\\\")):
            return False                               # only real, absolute file names are judged
        place = _locate(text)
        if place is None:
            return False
        for path in dict.fromkeys(place[:3]):
            _discover(path)
        return bool(_covering({_key(p) for p in place[:3]}))
    except _Deny:
        return False                                   # e.g. a module inside a zip: not a folder path


def _check_code(name) -> None:
    """No Python code is run from a game, DMM or save folder (bin64\\cdumm included)."""
    if not isinstance(name, str) or name[:1] == "<":
        return
    verdict = _S.code_seen.get(name)
    if verdict is None:
        if len(_S.code_seen) > 20_000:
            _S.code_seen.clear()
        verdict = _S.code_seen[name] = _code_is_protected(name)
    if verdict:
        raise _Deny("CDUMM does not run code from a game, DMM or save folder.")


_NO_SECOND_INTERPRETER = frozenset(["_interpreters", "_interpchannels", "_interpqueues",
                                    "_xxsubinterpreters", "concurrent.interpreters"])


def _ev_import(args):
    module = _arg(args, 0)
    if isinstance(module, str) and module in _NO_SECOND_INTERPRETER:
        raise _InterpreterUnavailable("CDUMM does not start a second Python interpreter (it would be unguarded).")
    _check_code(_arg(args, 1))
    return ()


def _ev_exec(args):
    _check_code(getattr(_arg(args, 0), "co_filename", None))
    return ()


def _ev_probe(args):
    _S.probed = True
    return ()


def _ev_unlisted(args):
    if any(isinstance(a, (str, bytes, os.PathLike)) for a in args):
        raise _Deny("an action CDUMM has no rule for")
    return ()


_PROCESS_EVENTS = (
    "subprocess.Popen", "_winapi.CreateProcess", "os.startfile", "os.startfile/2",
    "os.system", "os.exec", "os.spawn", "os.posix_spawn", "webbrowser.open",
)
_PROCESS_DENIED = "CDUMM stopped an unexpected program or external link."


def _consume_process(phase, args):
    mark = getattr(_S.tls, "process", None)
    _S.tls.process = None
    if mark is None or _S.stage_on or mark[0] != phase:
        raise _Deny(_PROCESS_DENIED)
    expected = mark[1]
    if len(args) < 3 or any(type(a) is not str for a in args[:3]):
        raise _Deny(_PROCESS_DENIED)
    app, line, cwd = args[:3]
    if app != expected[0] or cwd != expected[2]:
        raise _Deny(_PROCESS_DENIED)
    if line != expected[1]:
        # CPython 3.14.10 on Windows reports a control character here
        # instead of the command. Only the immediate call from our checked
        # wrapper may supply this broken field. Never infer it from Popen.
        if not (phase == "_winapi.CreateProcess" and line in ("\x01", "\x02")
                and sys._getframe(3).f_code is _create_process.__code__):
            raise _Deny(_PROCESS_DENIED)
    return expected


def _ev_process(event, args):
    expected = _consume_process(event, args)
    if event == "subprocess.Popen":
        _S.tls.process = ("native", expected)
    return ()


def _check_create_process(app, line, cwd):
    expected = _public(lambda: _consume_process("native", (app, line, cwd)))(
        "_winapi.CreateProcess", ())
    _S.tls.process = ("_winapi.CreateProcess", expected)


def _create_process(app, line, process_attrs, thread_attrs, inherit, flags, env, cwd, startup):
    _check_create_process(app, line, cwd)
    try:
        return _S.create_process(app, line, process_attrs, thread_attrs, inherit, flags, env, cwd, startup)
    finally:
        _S.tls.process = None


_HANDLERS = {
    **{event: partial(_ev_process, event) for event in _PROCESS_EVENTS},
    "open": _ev_open,
    "os.mkdir": _ev_mkdir, "os.chmod": _first("write", 2), "os.utime": _first("write", 3),
    "os.truncate": _first("write"), "os.chflags": _first("write"), "os.chown": _first("write", 3),
    "os.lchown": _first("write"), "os.setxattr": _first("write"), "os.removexattr": _first("write"),
    "os.remove": _first("delete", 1), "os.rmdir": _first("delete", 1),
    "os.rename": _ev_rename, "os.link": _ev_link, "os.symlink": _ev_symlink,
    "shutil.rmtree": _first("tree", 1), "shutil.move": _ev_move, "shutil.chown": _first("write"),
    "shutil.copyfile": _second("write"), "shutil.copymode": _second("write"),
    "shutil.copystat": _second("write"), "shutil.copytree": _second("write"),
    "tempfile.mkstemp": _first("write"), "tempfile.mkdtemp": _first("write"),
    "_winapi.CopyFile2": _second("write"), "_winapi.CreateFile": _ev_create_file,
    "_winapi.CreateJunction": _ev_junction, "_winapi.CreateNamedPipe": _first("pipe"),
    "winreg.SaveKey": _second("write"),
    "winreg.LoadKey": lambda args: (("write", _arg(args, 2), None),),
    "sqlite3.connect": _ev_sqlite,
    "sqlite3.connect/handle": _ev_sqlite_handle,
    "sqlite3.enable_load_extension": _ev_sqlite_extension,
    "sqlite3.load_extension": _ev_sqlite_extension,
    "import": _ev_import, "exec": _ev_exec,
    "cdumm.guard.probe": _ev_probe,
}

# Reads and events without a file or process target.
_IGNORED = frozenset([
    "compile", "setopencodehook",
    "os.chdir", "os.listdir", "os.scandir", "os.walk", "os.fwalk", "os.getxattr", "os.listxattr",
    "os.listdrives", "os.listvolumes", "os.listmounts", "os.add_dll_directory",
    "os.putenv", "os.unsetenv", "os.kill", "os.killpg", "os.fork", "os.forkpty", "os.lockf",
    "shutil.make_archive", "shutil.unpack_archive",   # their writes arrive as open / os.mkdir
    "_winapi.CreatePipe", "_winapi.OpenProcess", "_winapi.TerminateProcess",
    "_wmi.exec_query", "_winapi.CreateEventW", "_winapi.CreateMutexW",
    "_winapi.OpenEventW", "_winapi.OpenMutexW",
    "_posixsubprocess.fork_exec", "ensurepip.bootstrap", "tempfile.mkstemp/handle",
])
_IGNORED_PREFIXES = (
    "sys.", "cpython.", "gc.", "ctypes.", "object.", "function.", "code.", "builtins.", "array.",
    "marshal.", "pickle.", "glob.", "pathlib.", "msvcrt.", "mmap.", "winreg.", "signal.", "time.",
    "_thread.", "socket.", "http.client.", "urllib.", "smtplib.", "ftplib.", "imaplib.", "poplib.",
    "nntplib.", "telnetlib.", "pdb.", "cdumm.",
)


def _hook(event: str, args) -> None:
    handler = _HANDLERS.get(event)
    if handler is None:
        if event in _IGNORED or event.startswith(_IGNORED_PREFIXES):
            return
        handler = _ev_unlisted
    try:
        for op, path, partner in handler(args):
            _decide(op, path, partner)
    except _InterpreterUnavailable:
        raise
    except _Deny as denial:
        _refuse(str(denial), event, args[:1] if event == "open" else args)
    except BaseException:  # noqa: BLE001 - a failure inside the guard must stop the change, not allow it
        _refuse(_MSG_UNSURE, event, args[:1] if event == "open" else args)


def _refuse(message: str, event: str, paths) -> None:
    if event in _PROCESS_EVENTS:
        paths = ()  # command lines and SSO links can carry credentials
    shown = []
    for item in paths:
        if isinstance(item, (str, bytes, os.PathLike)) and len(shown) < 2:
            shown.append(str(item)[:400])
    if not message.startswith("CDUMM"):
        message = f"CDUMM stopped a change it could not place: {message}."
    with _S.lock:
        _S.sequence += 1
        record = BlockedAction(_S.sequence, str(event), tuple(shown), message)
        _S.records.append(record)
        del _S.records[:-_RECORD_LIMIT]
    raise PolicyRefusal(message, record.sequence)


# ---------------------------------------------------------------- 6. public API


def _known_local_appdata() -> str:
    """The real LocalAppData of this Windows user, whatever the environment says.

    The one place that asks Windows.  Tests replace this function before install_guard.
    """
    import ctypes
    from ctypes import wintypes

    class _Guid(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                    ("d", ctypes.c_ubyte * 8)]

    folder = _Guid(0xF1B32785, 0x6FBA, 0x4FCF,
                   (ctypes.c_ubyte * 8)(0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91))
    shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = (ctypes.POINTER(_Guid), wintypes.DWORD,
                                             wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p))
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    found = ctypes.c_void_p()
    status = shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0x4000, None, ctypes.byref(found))
    try:
        if status != 0 or not found.value:
            raise OSError("the LocalAppData folder is unknown")
        return ctypes.wstring_at(found.value)
    finally:
        ole32.CoTaskMemFree(found)


def _public(action):
    """Run a check outside the hook and turn its 'no' into one record and one refusal."""
    def run(event, paths, *args):
        try:
            return action(*args)
        except _Deny as denial:
            _refuse(str(denial), event, paths)
        except OSError:
            _refuse(_MSG_UNSURE, event, paths)
    return run


def install_guard() -> None:
    """Register the hook once per process.  Roots are read here, never again."""
    if os.name != "nt" or sys.version_info[:2] != _AUDITED_PYTHON:
        raise PolicyRefusal("CDUMM's write guard knows only Windows and Python "
                            + ".".join(map(str, _AUDITED_PYTHON)) + ".")
    with _S.lock:
        if _S.installed:                                # second call or second copy: nothing is reset
            return
        _S.hosts = frozenset(h.upper() for h in
                             ("localhost", "127.0.0.1", os.environ.get("COMPUTERNAME", "")) if h)
        try:
            bases = [_drive_path(_known_local_appdata())]
            if os.environ.get("LOCALAPPDATA"):
                bases.insert(0, _drive_path(os.environ["LOCALAPPDATA"]))
            if None in bases:
                raise _Deny("a device")
            for base in bases:
                # A deeper junction is protected only when reached through a pinned root.
                for below in ("", "\\CD", "\\CD\\save"):
                    _add_root(base + "\\Pearl Abyss" + below, "saves")
            own = _real(bases[0] + "\\cdumm")
            _S.app = () if _covering([_key(own)]) else (own,)
        except (_Deny, OSError, ValueError):
            raise PolicyRefusal("CDUMM could not find your Windows app data folder "
                                "and will not start without it.") from None
        sys.dont_write_bytecode = True
        import _winapi
        _S.create_process = _winapi.CreateProcess
        _winapi.CreateProcess = _create_process
        sys.addaudithook(_hook)
        _S.installed = True
    sys.audit("cdumm.guard.probe")
    if not _S.probed:
        raise PolicyRefusal("CDUMM's write guard did not start.")


def _game_root(path) -> str:
    place = _locate(path)
    if place is None:
        raise _Deny("a device instead of a game folder")
    for candidate in dict.fromkeys(place[:3]):
        _discover(candidate)
    parts = place[2].rstrip("\\").split("\\")
    for count in range(len(parts), 0, -1):
        folder = "\\".join(parts[:count])
        if count == 1:
            folder += "\\"
        if _exists(os.path.join(folder, "bin64\\CrimsonDesert.exe")):
            _add_root(folder, "game")
            return folder
    raise _Deny("CDUMM needs a game folder that has bin64\\CrimsonDesert.exe")


def protect_game(path) -> Path:
    """Mark the game that holds path as protected.  Returns its resolved root."""
    return Path(_public(_game_root)("protect", (path,), path))


def select_game(path) -> Path:
    """Protect and select a game.  A new selection ends older scopes and chosen places."""
    def choose():
        root = _game_root(path)
        if _S.roots.get(_key(root)) != "game":
            raise _Deny(_MSG[_S.roots[_key(root)]])     # a 'game' inside saves or with DMM.exe in it
        with _S.lock:
            if not _same_name(_S.selected_path, root):
                _S.selected = _key(root)
                _S.selected_path = root
                _S.epoch += 1
                _S.external = frozenset()
        return root
    return Path(_public(choose)("select", (path,)))


def _free_place(path, walk: bool) -> str:
    """Resolve path and refuse it if it touches a protected folder in either direction."""
    place = _locate(path)
    if place is None:
        raise _Deny("a device instead of a folder")
    lexical, entry, final, info = place
    for candidate in dict.fromkeys((lexical, entry, final)):
        _discover(candidate)
    covering = _covering(dict.fromkeys((_key(lexical), _key(entry), _key(final))))
    if covering:
        raise _Deny(_MSG[_worst(covering)])
    if info is not None and stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise _Deny("CDUMM does not use a file that has a second name (hard link).")
    if walk and info is not None and stat.S_ISDIR(info.st_mode):
        _require_clean_tree(final)
    return final


def require_external(path) -> Path:
    """Admit one file or folder the user chose.  Protected folders inside stay protected."""
    def admit():
        final = _free_place(path, walk=False)
        with _S.lock:
            _S.external = _S.external | {final}
        return final
    return Path(_public(admit)("external", (path,)))


def check_write(path) -> None:
    """Ask before compiled code writes path: the hook never sees that write."""
    if _S.installed:
        _public(_decide)("native write", (path,), "write", path)


def overlaps_protected(path) -> bool:
    """True if path is in, above or (bounded look) around a protected folder, or unclear."""
    try:
        _free_place(path, walk=True)
        return False
    except (_Deny, OSError, ValueError, TypeError):
        return True


class _RuntimeWrites:
    """Context manager behind runtime_writes.  Checks happen on entry, not on creation."""

    def __init__(self, game, action):
        self._game, self._action = game, action

    def _open(self, frame):
        if self._action not in _SCOPES or self._action not in _ENABLED_ACTIONS:
            raise _Deny("CDUMM has this game operation switched off in this build.")
        if _S.stage_on:
            raise _Deny("CDUMM changes nothing in the game during a dry run.")
        epoch = _S.epoch
        place = _locate(self._game)
        if _S.selected is None or place is None or not _same_name(place[2], _S.selected_path):
            raise _Deny("CDUMM only changes the game you selected.")
        if _live_scope() is not None:
            raise _Deny("CDUMM does one game operation at a time.")
        info = _lstat(place[2] + "\\bin64")
        if info is None or not stat.S_ISDIR(info.st_mode) or _link_kind(info):
            raise _Deny("CDUMM found no ordinary bin64 folder in the game.")
        _S.tls.scope = _Scope(self._action, epoch, frame, _key(place[2]))

    def __enter__(self):
        # The caller's frame is the owner: the scope works only while that frame runs.
        _public(self._open)("runtime", (self._game,), sys._getframe(1))
        return None

    def __exit__(self, *exc):
        _S.tls.scope = None
        return False


def runtime_writes(game, action: str):
    """with runtime_writes(game, "apply"): ... allows that purpose's exact names, this thread only."""
    return _RuntimeWrites(game, action)


def rename_runtime(src, dst) -> None:
    """The only way to park or unpark a plugin: one exact, non-replacing rename."""
    def ends():
        scope = _live_scope()
        if scope is None or scope.purpose != "switch":
            raise _Deny(_MSG["game"])
        a, b = _locate(src), _locate(dst)
        if a is None or b is None:
            raise _Deny(_MSG["game"])
        return a[1], b[1]
    a, b = _public(ends)("os.rename", (src, dst))
    _S.tls.pending = (_key(a), _key(b))
    try:
        os.rename(a, b)             # judged by the hook like any rename; fails if dst exists
    finally:
        _S.tls.pending = None


def enter_stage(target=None) -> Path | None:
    """Latch dry-run mode (for good) and, when given, claim its one output folder."""
    with _S.lock:
        _S.stage_on = True          # first, so a refused folder still leaves the process in dry run

    def claim():
        final = _free_place(target, walk=False)
        with _S.lock:
            if _S.stage is not None and not _same_name(_S.stage, final):
                raise _Deny("CDUMM already has a dry-run folder in this run.")
            _S.stage = final
        return final
    return None if target is None else Path(_public(claim)("stage", (target,)))


def stage_only() -> bool:
    return _S.stage_on


def refuse(message: str, *, event: str, paths: tuple = ()):
    """Record a refusal decided elsewhere in the fork and raise it."""
    _refuse(str(message) if str(message).startswith("CDUMM") else "CDUMM: " + str(message),
            event, tuple(str(p) for p in paths))


def blocked_actions(since: int = 0) -> tuple:
    with _S.lock:
        return tuple(item for item in _S.records if item.sequence > since)


def check_since(sequence: int) -> None:
    """Raise if anything was refused after the given sequence, even if the error was swallowed."""
    with _S.lock:
        last = _S.records[-1] if _S.sequence > sequence and _S.records else None
    if last is not None:
        raise PolicyRefusal(last.message, last.sequence)
