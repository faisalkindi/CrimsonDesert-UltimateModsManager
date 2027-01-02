"""Apply engine — composes enabled mod deltas into a valid game state.

Pipeline:
  1. Ensure vanilla range backups exist for all mod-affected files
  2. Read game files, restore vanilla at mod byte ranges
  3. Apply each enabled mod's delta in sequence
  4. Rebuild PAPGT from scratch
  5. Stage all modified files
  6. Atomic commit (transactional I/O)

Vanilla backups are byte-range level (not full file copies) for files with
sparse deltas. Only the specific byte ranges that mods modify are backed up.
Bsdiff deltas use full file backups (but those files are always small).
"""
import logging
import os
import re
import struct
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from PySide6.QtCore import QObject, Signal

from cdumm.engine import apply_progress
from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.engine.mod_json import load_mod_json

if TYPE_CHECKING:
    from cdumm.storage.config import Config


def persist_skip_summary(
    db_connection,
    patch_skips: list[dict],
    participating_mod_ids: set,
) -> None:
    """Write per-mod skip counts to the mods table after Apply.

    For each mod in ``participating_mod_ids``, set:
    - ``last_apply_skipped_count`` = number of patch_skips with that
      mod's id
    - ``last_apply_skip_summary`` = JSON list of {label, reason, file}
      for the badge tooltip, or NULL when count is 0

    Mods NOT in ``participating_mod_ids`` (e.g. disabled this apply)
    are left untouched so their last-known skip state persists in the
    badge until they participate again. Lets the user see the badge
    after disabling a broken mod without it disappearing.

    The skipped-mod-badge work (chunk 2A): without this persistence,
    the apply pipeline emitted a transient warning toast and
    `stamp_enabled_mods_as_current` then cleared the only adjacent
    badge. Mods looked fine afterward even though half their patches
    silently failed.
    """
    import json as _json
    # Tally skips per mod_id. A skip entry can carry either:
    #   _source_mod_id  (single int)  , the v2 / per-mod Format 3 path
    #   _source_mod_ids (list[int])   , whole-table Format 3 merged
    # H3 fix: fan _source_mod_ids out so all contributors get credited.
    by_mod: dict[int, list[dict]] = {}
    for s in patch_skips:
        ids: list[int] = []
        single = s.get("_source_mod_id")
        if single is not None:
            ids.append(int(single))
        plural = s.get("_source_mod_ids")
        if plural:
            ids.extend(int(i) for i in plural)
        if not ids:
            continue
        for mid in ids:
            by_mod.setdefault(mid, []).append(s)

    for mod_id in participating_mod_ids:
        skips = by_mod.get(int(mod_id), [])
        if skips:
            summary = [
                {"label": s.get("label", ""),
                 "reason": s.get("reason", ""),
                 "file": s.get("_target_file", "")}
                for s in skips
            ]
            db_connection.execute(
                "UPDATE main.mods SET last_apply_skipped_count = ?, "
                "last_apply_skip_summary = ? WHERE id = ?",
                (len(skips), _json.dumps(summary), int(mod_id))
            )
        else:
            db_connection.execute(
                "UPDATE main.mods SET last_apply_skipped_count = 0, "
                "last_apply_skip_summary = NULL WHERE id = ?",
                (int(mod_id),)
            )
    db_connection.commit()


def log_patch_skips(
    patch_skips: list[dict], limit: int = 15,
) -> tuple[list[str], int]:
    """Format skipped byte-patches, log them at WARNING, and return
    ``(lines, overflow)`` so the caller can reuse the same lines for the
    post-apply InfoBar.

    ``lines`` holds at most ``limit`` ``"  - <label> (expected <hex>,
    got <hex>, <reason>)"`` strings; ``overflow`` is the count beyond it.
    Hex fields are truncated to 32 chars (+ a byte count) so whole-table
    changes — whose expected/actual can be multiple MB of hex — don't
    blow up the message (falobos76, #191 retest).

    Issue #222 (falobos76): the skip detail previously reached only the
    transient InfoBar, so a saved bug report — which tails cdumm.log —
    had no record of WHICH patches were skipped and couldn't be
    diagnosed without the user's screenshot. Logging the same lines the
    InfoBar shows closes that gap and keeps the two sinks in lock-step.
    """
    def _short_hex(h: str) -> str:
        h = h or ""
        if len(h) <= 32:
            return h
        return f"{h[:32]}... ({len(h) // 2:,} bytes)"

    lines = [
        f"  - {s.get('label') or '(unnamed)'}"
        f" (expected {_short_hex(s.get('expected'))}, "
        f"got {_short_hex(s.get('actual'))}, "
        f"{s.get('reason')})"
        for s in patch_skips[:limit]
    ]
    overflow = max(0, len(patch_skips) - limit)
    logger.warning(
        "%d JSON patch(es) skipped (expected bytes don't match the "
        "current game; mod likely built for an older version):",
        len(patch_skips))
    for ln in lines:
        logger.warning("%s", ln.strip())
    if overflow:
        logger.warning("  ... and %d more", overflow)
    return lines, overflow


def invalidate_apply_fingerprint(
    game_dir: Path,
    config: "Config | None" = None,
) -> None:
    """Remove ``CDMods/.apply_fingerprint`` so the next Apply genuinely
    re-runs the pipeline.

    The fingerprint hashes mod_deltas by PATH, not contents (an enabled
    mod's json_source is hashed by contents too). A re-import that
    overwrites a mod's files but keeps the same paths can produce an
    identical hash, and the next Apply fast-paths 'Already up to date'.
    Re-import call sites must invoke this after the DB commit.
    Idempotent (no-op if the file is missing).
    """
    fp_path = get_cdmods_root(config, game_dir) / ".apply_fingerprint"
    try:
        if fp_path.exists():
            fp_path.unlink()
    except OSError as e:
        logger.debug(
            "invalidate_apply_fingerprint: could not remove %s: %s",
            fp_path, e)


# Set of file extensions where partial-byte-edits across mods can be
# safely merged. Anything else falls back to last-wins to avoid
# corrupting self-contained binary blobs (textures, audio, images,
# compressed data) that would crash the game when byte-merged.
# Nexus regression report (mrkillerhomer, 2026-05-03 v3.2.7→v3.2.8):
# the byte-merge fallback enabled in commit 57cfa29 for non-pabgb
# entries fired on overlapping DDS textures and produced a corrupt
# Frankenstein file that froze the game on the loading screen.
_BYTE_MERGEABLE_EXTS = frozenset({
    # PABGB tables and their headers, under both the pre- and
    # post-2026-09-04 names (cdumm.archive.table_ext).
    "pabgb", "pabgh", "staticinfobody", "staticinfoheader",
    # Pearl Abyss XML / sequencer formats
    "pac_xml", "pamb_xml", "paseq", "paac", "xml",
    # UI text formats
    "css", "html",
})


def _entry_supports_byte_merge(entry_path: str) -> bool:
    """Return True iff ``entry_path``'s extension is one where a
    multi-mod byte-merge is meaningful. Self-contained binary blobs
    (textures, audio) and unknown extensions return False so the
    apply pipeline falls through to last-wins for them.
    """
    name = entry_path.rsplit("/", 1)[-1].lower()
    if "." not in name:
        return False
    ext = name.rsplit(".", 1)[-1]
    return ext in _BYTE_MERGEABLE_EXTS


def _is_plain_file(path: str) -> bool:
    """Whether mods' copies of a file are only laid over each other, and
    not put together by what they hold, like a table or a language file."""
    return not (is_table_path(path) or is_header_path(path)
                or path.lower().endswith((".paloc", ".pappt", ".pathc")))


def _merged_delta_hash(merged_body: bytes) -> str:
    """Change-fingerprint for a byte-merged overlay entry: a hash of the
    merged bytes themselves.

    ``overlay_builder.build_overlay`` skips rebuilding an entry, and
    reuses last apply's compressed bytes verbatim, whenever the entry's
    ``delta_hash`` is unchanged from the cached one (#447). A merged
    entry used to keep a single component mod's ``delta_hash``, so a
    change to any OTHER mod in the merge went unseen. Fingerprinting
    the component metadata instead is not enough either: components
    built in memory carry neither ``delta_hash`` nor ``delta_path``,
    and their fingerprint would be a constant that never invalidates.
    The merged bytes are what the cache stores, so they are what it is
    keyed on: identical bytes reuse the cache, any change rebuilds.
    """
    import hashlib

    return "merged:" + hashlib.sha256(merged_body).hexdigest()


def _yield_gil() -> None:
    """Release the GIL momentarily so the GUI thread can process events.

    Python's GIL means QThread workers starve the main thread of CPU time
    during pure-Python loops.  time.sleep(0) is the standard way to yield
    the GIL without any real delay.
    """
    time.sleep(0)


def _dirs_losing_pamt(deferred_file_deletions: "list[Path]") -> "set[str]":
    """Directory names (e.g. ``'0037'``) whose ``0.pamt`` index file is
    queued for post-commit deletion.

    GitHub #225: a disabled mod's new files (``0037/0.pamt`` +
    ``0037/0.paz``) go into ``deferred_file_deletions``, deleted only
    AFTER the transaction commits. The Phase 4 PAPGT rebuild runs before
    the commit, while those files are still on disk, so without this the
    rebuilt index keeps an entry for ``0037`` — then the now-empty dir is
    removed post-commit and Post-Apply Verification reports
    "Missing directory 0037". Feeding these dirs into the rebuild's
    ``exclude_dirs`` keeps the index consistent with the post-commit
    on-disk state.

    Keyed on the ``0.pamt`` index file specifically (the file that makes
    a directory a real PAPGT entry, per the rebuild's disk-discovery and
    the post-apply verify): a dir losing only its ``.paz`` keeps a valid
    index and is not a "missing directory" case.
    """
    out: set[str] = set()
    for fp in deferred_file_deletions:
        if fp.name.lower() == "0.pamt":
            out.add(fp.parent.name)
    return out

from cdumm.archive.papgt_manager import PapgtManager
from cdumm.archive.table_ext import (
    alias_paths, header_path_for, is_header_path, is_table_path,
    BODY_EXTS, HEADER_EXTS,
)
from cdumm.archive.transactional_io import TransactionalIO
from cdumm.engine.delta_engine import (
    SPARSE_MAGIC, apply_delta_from_file,
)
from cdumm.storage.database import Database

logger = logging.getLogger(__name__)


def _same_target(entry_path: str, target: str) -> bool:
    """True when a mod's declared ``target`` names ``entry_path``: the same
    path, a path suffix, or the same data table under either naming."""
    from cdumm.engine.inplace_install import _table_stem
    ep, t = entry_path.lower(), target.lower()
    if ep == t or ep.endswith("/" + t):
        return True
    stem = _table_stem(ep)
    return stem is not None and stem == _table_stem(t)


def _build_silent_apply_failure_message(
    mod_summary: list[dict],
) -> str:
    """Build the user-facing warning shown when every enabled JSON
    mod produced 0 overlay entries at apply time.

    `mod_summary` comes from `aggregate_json_mods_into_synthetic_patches`
    and lists per-mod contributions: name, priority, targets, change
    count. The warning names each contributing mod (skipping mods that
    contributed 0 changes already) plus their target files, and points
    at Fix Everything as the next step.

    Bug from Robhood19 (Nexus, 2026-04-29): the previous warning just
    said "X JSON mods produced no game changes" without naming which
    mods or files; users had no way to act.
    """
    contributors = [
        m for m in mod_summary
        if m.get("change_count", 0) > 0 and m.get("targets")
    ]
    if not contributors:
        return (
            "Enabled JSON mods produced no game changes at apply. "
            "Run Settings > Fix Everything to rebuild vanilla backups, "
            "then re-Apply. If the warning persists, the mods are "
            "likely outdated for your current game version."
        )
    lines = []
    for m in contributors:
        targets = ", ".join(m["targets"])
        lines.append(f"  - '{m['mod_name']}' targets {targets}")
    detail = "\n".join(lines)
    return (
        f"{len(contributors)} JSON mod(s) were enabled but produced "
        f"no game changes:\n{detail}\n\n"
        f"Most likely cause: the patch bytes don't match your current "
        f"game version (the game was updated after the mod was made), "
        f"so every patch was skipped. Try Settings > Fix Everything "
        f"to rebuild vanilla backups, then re-Apply. If the same "
        f"warning shows up again, the mods are outdated and need a "
        f"fresh release from their authors."
    )


def _written_later(m: dict) -> bool:
    """True for a Format 3 mod (an entry of ``mod_summary``) that changes
    only files written after the JSON patches: string tables (.paloc) and
    the list of character parts (.pappt)."""
    targets = m.get("targets") or []
    return bool(m.get("is_format3") and targets and all(
        str(t).lower().endswith((".paloc", ".pappt")) for t in targets))


def _vanilla_table_is_206(gf: str, resolver) -> bool:
    """True when ``gf`` is a data table whose vanilla header reads as a
    game 2.06 header (``looks_key_ordinal``).

    The header is found the way the byte patcher finds the table
    (``resolver``). False for a path that isn't a table, and for a header
    that can't be read: callers that write leave that case to the check
    before writing (``inplace_install.table_write_refusals``), which
    refuses it.
    """
    from cdumm.archive.table_ext import header_path_for, is_header_path, is_table_path
    from cdumm.engine.json_patch_handler import _extract_from_paz
    from cdumm.semantic.record_header import looks_key_ordinal
    if not is_table_path(str(gf)):
        return False
    hp = gf if is_header_path(gf) else header_path_for(gf)
    try:
        return looks_key_ordinal(_extract_from_paz(resolver(hp)))
    except Exception as e:  # noqa: BLE001 - see the docstring
        logger.debug("header of %s not read: %s", gf, e)
        return False


def _without_left_out(mod_summary: list[dict],
                      refused_206: list[dict]) -> list[dict]:
    """``mod_summary`` without the byte-patch mods whose every change was
    to a table only a DLC has and was left out: their own warning said so,
    and neither a game update nor Fix Everything has to do with it."""
    left: dict = {}
    for r in refused_206:
        if r.get("dlc_only"):
            left[r.get("mod_id")] = left.get(r.get("mod_id"), 0) \
                + r["refused"]
    return [m for m in mod_summary if m.get("is_format3")
            or not 0 < m.get("change_count", 0) <= left.get(
                m.get("mod_id"), 0)]


_INPLACE_NOTHING_FITS = (
    "In-place install refused, and no game file was changed. None of these "
    "mods can be installed in place:")


def _inplace_left_lines(left: "Iterable[_LeftOut]") -> str:
    """One line for each mod left out, so none goes unnamed."""
    why: dict[str, dict[str, None]] = {}
    for m in sorted(left, key=lambda m: m.priority):
        why.setdefault(m.name, {}).update(
            dict.fromkeys(text for _file, text in m.reasons))
    lines = []
    for name, texts in why.items():
        first, *more = texts
        who = f"'{name}': "
        lines.append(f"- {who}{first.removeprefix(who)}"
                     + (f" (and {len(more)} more)" if more else ""))
    return "\n".join(lines)


def _inplace_left_out_message(left: "Iterable[_LeftOut]",
                              others: bool = True) -> str:
    """The warning that names the mods an in-place Apply went on without.
    Without ``others`` there was no mod to go on with."""
    from cdumm.engine.runtime_apply import runtime_route_offered
    left = list(left)
    msg = (f"{len({m.name for m in left})} mod(s) can't be installed in "
           f"place and were left out. "
           + ("The other mods were installed." if others else
              "No other mod that is on changes the game, so the game files "
              "are now unmodded.")
           + f"\n\n{_inplace_left_lines(left)}")
    if runtime_route_offered():
        msg += (
            "\n\nCDUMM's runtime plugin can install more kinds of mods. To "
            "change over, use Revert, then in Settings > Game turn off "
            "\"Install mods by editing archives in place (experimental)\" "
            "and turn on \"Install mods through the CDUMM runtime plugin "
            "(experimental)\", then Apply again.")
    return msg


def _table_warning_heading(warnings: list[str]) -> str:
    """``N Format 3 warning(s)``, or ``N Format 3 / byte-patch
    warning(s)`` when a byte-patch mod's translation is among them."""
    bp = any(w.startswith("Byte-patch mod") for w in warnings)
    return (f"{len(warnings)} Format 3{' / byte-patch' if bp else ''} "
            f"warning(s)")


def _table_warnings_message(warnings: list[str],
                            refused_206: list[dict]) -> str:
    """What the player reads of an Apply's Format 3 table warnings: first
    which mods' new items aren't in the game, then the first few warnings."""
    from cdumm.engine.format3_apply import missing_new_items
    msg = (f"{_table_warning_heading(warnings)}:\n\n"
           + "\n\n".join(f"- {w}" for w in warnings[:5]))
    if len(warnings) > 5:
        msg += (f"\n\n…and {len(warnings) - 5} more "
                f"(see Activity log for full list).")
    return "\n\n".join([*missing_new_items(refused_206), msg])


def _build_206_format3_message(mods_206: list[dict],
                               mod_summary: list[dict],
                               refused_206: list[dict] | None = None,
                               game: str = "") -> str:
    """The warning when enabled JSON mods produced no game changes and
    some are Format 3 mods on game 2.06 tables (``mods_206``, entries of
    ``mod_summary``).

    ``refused_206`` comes from ``expand_format3_into_aggregated``: what
    the 2.06 value writer (``format3_206``) refused, by mod and table,
    with its reasons. A mod with no entry there had no change reach that
    writer (validation dropped them; the Activity log says why). Those
    mods get these reasons, not the "game was updated, run Fix
    Everything" advice of ``_build_silent_apply_failure_message``, which
    can't help. Other mods that came to nothing still get that message
    after it. ``game`` names the game version (``format3_206.game_label``);
    without it the message says "this game version".
    """
    by_mod: dict = {}
    for r in refused_206 or []:
        by_mod.setdefault(r.get("mod_id"), []).append(r)
    lines = []
    for m in mods_206:
        rows = by_mod.get(m.get("mod_id"))
        if not rows:
            lines.append(f"  - '{m['mod_name']}' targets "
                         f"{', '.join(m.get('targets') or [])}")
            continue
        for r in rows:
            lines.append(
                f"  - '{m['mod_name']}' on {r['target']}: {r['refused']} of "
                f"{r['intents']} change(s) can't be made")
            whys = r.get("whys") or r["reasons"]
            for why in whys[:5]:
                lines.append(f"      {why}")
            if len(whys) > 5:
                lines.append(f"      ...and {len(whys) - 5} more "
                             f"reasons (see the Activity log)")
    left_out = refused_206 and all(
        r.get("dlc_only") for m in mods_206
        for r in by_mod.get(m.get("mod_id")) or [{}])
    count = len({m.get("mod_id") for m in mods_206})
    only_dlc = (
        f"{count} mod(s) change only tables that belong to a DLC, and none "
        f"of those changes can be made here, so they changed no game file:"
    ) if any(m.get("whole") for m in mods_206) else (
        f"{count} Format 3 mod(s) change only tables that belong to a DLC, "
        f"and none of those changes can be made here, so they changed no "
        f"game file:")
    msg = only_dlc + "\n" + "\n".join(lines) if left_out else (
        f"{len(mods_206)} Format 3 mod(s) change data tables of "
        f"{game or 'this game version'}, and CDUMM couldn't make those "
        f"changes, so they "
        f"changed no game file:\n" + "\n".join(lines) + "\n\n"
        "Every data table has a new layout on this game version (each "
        "record opens with its key and a u32). CDUMM writes a table only "
        "when its bytes are the ones it checked the layout on, and only "
        "changes it "
        "can check: each reason above says what stopped one. Fix "
        "Everything or rebuilding vanilla backups won't change that; the "
        "mod needs updating for this game version, or CDUMM does.")
    ids = {m.get("mod_id") for m in mods_206}
    others = [m for m in mod_summary if m.get("mod_id") not in ids]
    if any(m.get("change_count", 0) > 0 and m.get("targets") for m in others):
        msg += "\n\n" + _build_silent_apply_failure_message(others)
    return msg


def _compose_merged_mod_name(
    mod_names: list[str], merge_kind: str,
) -> str:
    """Build a user-facing mod_name for a merged delta produced by
    semantic-merge or byte-merge.

    Used to keep real contributing mod names visible in downstream
    warnings (size-merge fallback, conflict viewer, etc.) instead of
    leaking the synthetic merge-kind label. The merge-kind tag still
    lives on `_merged_metadata` for internal routing.

    Deduplicates and skips empty / "unknown" entries. Caps the inline
    list at 3 names plus a "+ N more" tail so banner layouts don't
    blow up on big multi-mod merges.
    """
    seen: list[str] = []
    for n in mod_names:
        if not n or n == "unknown":
            continue
        if n not in seen:
            seen.append(n)
    if not seen:
        return f"({merge_kind} of unidentified mods)"
    if len(seen) <= 3:
        return " + ".join(seen)
    return " + ".join(seen[:3]) + f" + {len(seen) - 3} more"


def _rewrite_mount_error_with_mod_names(
    raw_error: str, targets_to_mods: dict[str, list[str]]
) -> str:
    """Replace the synth-file error with real mod names + an action.

    The mount-time patcher emits errors of the form::

        "<json_source_stem>: all N patches mismatched against vanilla
         <game_file> -- the mod was built for a different game version."

    When the caller pre-aggregates JSON mods, ``json_source_stem`` is
    the synth filename (e.g. ``aggregated``) and the message tells the
    user nothing useful. We re-derive the contributing mod names from
    ``targets_to_mods`` (built upstream from per_mod_summary) and emit
    a message that names the actual mods AND tells the user what to
    do about it.

    Falls back to the original ``raw_error`` if the regex doesn't match
    so we never silently drop diagnostic information.
    """
    import re
    # Match BOTH the "aborting -- N of M patches mismatched" data-table
    # form AND the "all N patches mismatched" generic form. game_file
    # capture group is what we need for the lookup.
    m = re.search(
        r"(?:all|of)\s+\d+\s+patches\s+(?:mismatched|don['’]t\s+match)\s+"
        r"(?:against\s+)?(?:vanilla\s+)?([^\s\n]+\.\w+)",
        raw_error)
    if not m:
        return raw_error
    game_file = m.group(1).rstrip(".,:;")
    contributors = targets_to_mods.get(game_file, [])
    if not contributors:
        # Lookup miss -- preserve original error rather than mislead.
        return raw_error
    if len(contributors) == 1:
        who = f"'{contributors[0]}'"
    elif len(contributors) <= 3:
        who = ", ".join(f"'{n}'" for n in contributors)
    else:
        head = ", ".join(f"'{n}'" for n in contributors[:3])
        who = f"{head} (+{len(contributors) - 3} more)"
    plural = "mod" if len(contributors) == 1 else "mods"
    return (
        f"Skipped {who}: the {plural} cannot patch the current "
        f"{game_file} -- they were built for an older version of "
        "the game. After a Steam update, click 'Start Recovery' on "
        "the banner (or right-click each mod -> Reimport from source) "
        "to regenerate them against your current game files."
    )


def _normalize_target(name: str) -> str:
    """Compare a Format 3 `target` with a Format 2 `game_file` fairly.

    One ships ``gamedata/binary__/client/bin/iteminfo.pabgb`` and the other
    ``gamedata/iteminfo.pabgb``. Comparing them raw silently never matches --
    the exact path-vs-bare-name trap that made `match` select zero records
    (#275) and array_append no-op (#278). Compare on the bare table name.
    """
    return (str(name or "").replace("\\", "/").rsplit("/", 1)[-1].lower())


def aggregate_json_mods_into_synthetic_patches(
    db, overlay_priority_tiebreak: bool = True,
    name_of: Callable[[str], str] | None = None,
    told: Callable[[dict], dict] = lambda doc: doc,
) -> tuple[dict, list[dict]]:
    """Collect enabled JSON mods' patches, group by game_file, return
    a combined patch list suitable for ONE pass through
    ``process_json_patches_for_overlay``.

    Option Y: when two mods patch the same `.pabgb` but one of them
    inserts bytes, byte-merging their independent outputs is impossible
    (offset drift). The fix is to stop processing mods independently
    and instead feed ALL their patches to ``_apply_byte_patches`` in a
    single pass — its cumulative-delta tracking then handles inserts
    across mod boundaries correctly.

    Returns ``(synth_patch_data, per_mod_summary)`` where:
      * ``synth_patch_data`` is a dict shaped like a JSON-mod source
        (`{"patches": [...]}`) with one patch entry per game_file and
        all contributing mods' changes concatenated in priority order.
      * ``per_mod_summary`` is a list of dicts (one per contributing
        mod) used for logging / UI — never fed back into the patcher.

    Priority ordering: CDUMM's convention is "lowest priority number
    wins". To mirror `_apply_byte_patches`'s stable-sort-by-offset
    behaviour (on offset ties, later-in-list wins), we emit the lowest-
    priority-number mod's changes LAST so they overwrite on tie.

    For a file that isn't a data table each mod's changes are made by
    themselves, and then laid over each other in this order
    (``json_patch_handler.laid_over``). The single pass stays for tables,
    for a mod that moves bytes and for a signature of the whole patch.

    ``name_of`` (``json_patch_handler.file_namer``) gives the one name of a
    file. Grouped by the names mods write, two that write it differently
    became two copies of the file, and only one is installed.
    ``told`` (``json_patch_handler.files_told``) finds the file first, where
    several have the name.
    """
    import json as _json

    from cdumm.engine.json_patch_handler import (
        PARTIAL_TAG,
        _allow_partial_apply,
        own_signature,
    )

    rows = db.connection.execute(
        "SELECT m.id, m.name, m.json_source, m.disabled_patches, "
        "       m.priority, mc.custom_values "
        "FROM mods m LEFT JOIN mod_config mc ON mc.mod_id = m.id "
        "WHERE m.enabled = 1 AND m.json_source IS NOT NULL "
        "AND m.json_source != '' "
        "ORDER BY m.priority DESC, m.id ASC"
    ).fetchall()

    # {game_file: list[change]} — changes concatenated in priority DESC
    # order (highest priority number first, lowest last).
    aggregated: dict[str, list[dict]] = {}
    per_mod_summary: list[dict] = []

    from pathlib import Path as _Path

    # ── Byte offsets vs a rebuilt table (GitHub #293) ──────────────────
    #
    # A Format 3 mod does not patch bytes: CDUMM parses the whole table,
    # edits records, and RE-SERIALIZES it. Records change size, so every
    # byte offset after the first edited record MOVES.
    #
    # A Format 2 mod patches fixed offsets. Applied against a table that a
    # Format 3 mod has rebuilt, those offsets no longer point where the
    # author measured them -- the write lands in the middle of some other
    # record. The result is a structurally invalid table and the game will
    # not start. falobos76 hit exactly this (GitHub #191): pinapana's
    # socket mods (Format 3, iteminfo) plus any of three offset mods that
    # also patch iteminfo -> crash on startup. Each works alone.
    #
    # CDUMM already knew which tables get rebuilt -- `f3_target_files` was
    # collected and then used ONLY for a display label. Nothing guarded on
    # it. So: find them first, and refuse the unsafe combination rather
    # than corrupt the file. An honest refusal beats a broken install the
    # user only discovers when the game won't launch.
    f3_rebuilt: dict[str, str] = {}      # {game_file: mod that rebuilds it}
    for _mid, _mname, _src, _dis, _pri, _cv in rows:
        _p = _Path(_src)
        if not _p.exists():
            continue
        try:
            _d = load_mod_json(_p)
        except (ValueError, OSError):
            continue
        if _d.get("format") != 3:
            continue
        try:
            from cdumm.engine.format3_handler import (
                parse_format3_mod_targets as _pf3)
            for _tgt, _ints in _pf3(_p):
                if _ints:
                    f3_rebuilt.setdefault(
                        _normalize_target(_tgt), _mname or f"mod {_mid}")
        except Exception:  # noqa: BLE001 - never break apply over the guard
            logger.exception(
                "aggregate: could not read Format 3 targets for mod %s; "
                "the byte-offset guard cannot protect its tables", _mid)

    refused_offset_mods: list[dict] = []

    for mod_id, mod_name, json_source, disabled_raw, priority, cv_raw in rows:
        jp_path = _Path(json_source)
        if not jp_path.exists():
            logger.debug(
                "aggregate: mod %d json_source missing, skipping: %s",
                mod_id, json_source)
            continue
        try:
            data = told(load_mod_json(jp_path))
        except (ValueError, OSError) as e:
            logger.warning(
                "aggregate: mod %d json parse failed (%s), skipping",
                mod_id, e)
            continue

        try:
            disabled = set(_json.loads(disabled_raw) if disabled_raw else [])
        except (ValueError, TypeError):
            disabled = set()
        try:
            custom_vals = _json.loads(cv_raw) if cv_raw else None
        except (ValueError, TypeError):
            custom_vals = None

        # Format 3 mods carry their target + intent count in a different
        # shape than Format 1 / 2 patch-list mods. They are routed
        # through cdumm.engine.format3_apply which produces its own
        # summary line, but the per-mod display log here used to render
        # them as "0 change(s) → []" because data.get("patches", [])
        # returned an empty list. That misled pitonpp GitHub #105 into
        # thinking his Format 3 mods were not applying when the real
        # problem (the iteminfo intent silently dropping on macOS) was
        # separate. Detect Format 3 here so the display log can label
        # the entry honestly. Parsing failures fall through to the
        # legacy 0-change record (which matches the old behaviour).
        is_format3 = False
        f3_target_files: list[str] = []
        f3_intent_count = 0
        if data.get("format") == 3:
            try:
                from cdumm.engine.format3_handler import (
                    parse_format3_mod_targets)
                target_pairs = parse_format3_mod_targets(jp_path)
                is_format3 = True
                for tgt, ints in target_pairs:
                    f3_target_files.append(tgt)
                    f3_intent_count += len(ints)
            except (ValueError, OSError, ImportError) as _e_f3:
                logger.debug(
                    "aggregate: mod %d parse_format3_mod_targets failed "
                    "(%s); falling back to legacy summary row",
                    mod_id, _e_f3)

        targets_this_mod: set[str] = set()
        flat_idx = 0
        for patch in data.get("patches", []):
            game_file = patch.get("game_file")
            if not game_file:
                continue

            # GitHub #293: this mod patches fixed byte offsets in a table
            # that a Format 3 mod rebuilds. Those offsets are stale the
            # moment the table is re-serialized.
            #
            # #294 refused the mod outright here. #296 can do better --
            # work out where those bytes MOVED to and rewrite the offsets --
            # but that needs the rebuilt table, which doesn't exist yet:
            # expand_format3_into_aggregated() runs later. So tag the
            # changes now and re-anchor them once the rebuild is in hand
            # (_reanchor_offsets_onto_rebuilds, below). Anything that can't
            # be re-anchored is still refused, which is the whole point.
            rebuilder = f3_rebuilt.get(_normalize_target(game_file))
            all_changes = patch.get("changes", [])
            if rebuilder:
                logger.info(
                    "%r patches %s at fixed byte offsets and %r rebuilds "
                    "that table (Format 3) — the offsets will be re-anchored "
                    "onto the rebuilt table (#296).",
                    mod_name, game_file, rebuilder)
                all_changes = [
                    {**c, "_needs_reanchor": rebuilder} for c in all_changes]
            # Apply custom values BEFORE the disabled filter so both
            # operations key by ORIGINAL patch index. Earlier this
            # ran custom_values on the already-filtered list, which
            # used enumerate-by-filtered-position keys; if any patch
            # before an editable was disabled, the editable's stored
            # value (keyed by original index per FIX 4) silently
            # missed and the patch fell back to the mod author's
            # default. Round 4 mount-time audit MEDIUM-2.
            if custom_vals:
                from cdumm.engine.json_patch_handler import (
                    apply_custom_values)
                all_changes = apply_custom_values(all_changes, custom_vals)
            # Per-mod disabled_patches filter (flat indexed across all
            # of THIS mod's changes, matching how the picker records it).
            # Also tag each surviving change with `_source_mod_id` so
            # downstream skip-recording can attribute byte-mismatch
            # failures back to the mod that supplied the change.
            # Without this tag, a partial-skip apply knows "N patches
            # skipped total" but can't badge the responsible mod card.
            filtered = []
            # Half a data table can stop the game from starting.
            partial = (_allow_partial_apply(data)
                       and not is_table_path(game_file))
            for c in all_changes:
                if flat_idx not in disabled:
                    tagged = dict(c)
                    # Only CDUMM's Format 3 writers set these (#458): a
                    # mod's own JSON never vouches for its bytes on a 2.06
                    # table (_f3_206), nor asks the byte patcher to
                    # rebuild a table from intents it supplies
                    # (_f3_rebuild), which also skips the original-bytes
                    # check on a mismatch or a short buffer.
                    for _k in ("_f3_206", "_f3_rebuild", "_f3_206_rebuild",
                               "_f3_206_ops", "_f3_206_table",
                               "_bp206_taken", PARTIAL_TAG):
                        tagged.pop(_k, None)
                    if partial:
                        tagged[PARTIAL_TAG] = True
                    tagged["_source_mod_id"] = mod_id
                    tagged["_target_file"] = game_file
                    filtered.append(tagged)
                flat_idx += 1
            if not filtered:
                continue

            # Each keeps its own patch's signature: another patch's
            # offsets, or CDUMM's own edits, don't count from it.
            file = name_of(game_file) if name_of else game_file
            aggregated.setdefault(file, []).extend(own_signature(
                {**patch, "changes": filtered}))
            targets_this_mod.add(file)

        if is_format3 and not targets_this_mod:
            # Pure Format 3 mod (no legacy patches[] entries): report
            # the parsed intent count + targets so the display log
            # reflects what the mod actually ships. The Format 3 apply
            # pipeline runs separately and writes its own summary line.
            per_mod_summary.append({
                "mod_id": mod_id, "mod_name": mod_name,
                "priority": priority,
                "targets": sorted(set(f3_target_files)),
                "change_count": f3_intent_count,
                "is_format3": True,
            })
        else:
            per_mod_summary.append({
                "mod_id": mod_id, "mod_name": mod_name,
                "priority": priority,
                "targets": sorted(targets_this_mod),
                "change_count": flat_idx - len(disabled),
                "is_format3": is_format3,
            })

    synth_patch_data = {
        "modinfo": {
            "title": "CDUMM aggregated JSON mods",
            "description": (
                "Virtual combined patch produced by Option Y — all "
                "enabled JSON mods' changes folded into a single "
                "pass so cumulative-offset tracking works across "
                "mod boundaries."),
        },
        "patches": [
            {
                "game_file": gf,
                "changes": changes,
            }
            for gf, changes in aggregated.items()
        ],
    }
    if refused_offset_mods:
        # Carried so the apply path / bug report can name the combination
        # instead of the user discovering it when the game won't launch.
        # Consumers read "patches"; an extra key is inert to them.
        synth_patch_data["_refused_offset_mods"] = refused_offset_mods
    return synth_patch_data, per_mod_summary


def _make_format3_vanilla_extractor(
    *, vanilla_dir, game_dir, snapshot_mgr,
    get_vanilla_entry_content, extract_sibling_entry,
):
    """Build the ``vanilla_extractor`` callable used by
    ``expand_format3_into_aggregated``.

    Resolution order mirrors the v2 ``resolve_vanilla_source`` path:
      1. ``vanilla_dir`` backup PAMT entry — return its bytes.
      2. ``game_dir`` live PAMT entry — return its bytes ONLY when
         the live PAZ's hash matches the snapshot fingerprint. If the
         live file is modded, return None so the caller surfaces a
         clean "vanilla bytes unavailable" warning instead of feeding
         modded bytes to a downstream parser (GitHub #62/#68).

    Without the hash check, a Format 3 iteminfo mod applied on top of
    a previously-applied v2 iteminfo mod hands the writer the modded
    bytes; the writer hits "CArray count exceeds remaining bytes" and
    crashes the apply.
    """
    from cdumm.engine.game_source import backup_file, entry_is_whole
    from cdumm.engine.json_patch_handler import (
        _derive_pamt_dir, _find_pamt_entry,
    )
    from cdumm.engine.snapshot_manager import hash_file

    def _extractor(target):
        from cdumm.engine.format3_206 import dlc_only_target
        if dlc_only_target(target):
            # A table only a DLC has: the DLC's own archive, which CDUMM
            # never changes. The writer checks its bytes against the pins.
            from cdumm.engine.runtime_apply import dlc_only_pair
            try:
                return dlc_only_pair(game_dir, target)
            except (OSError, ValueError):
                logger.warning("%s not read from its DLC", target,
                               exc_info=True)
                return None
        try:
            backup_entry = _find_pamt_entry(target, vanilla_dir)
            chosen_entry = None
            if backup_entry is not None and entry_is_whole(backup_entry):
                chosen_entry = backup_entry
            else:
                live_entry = _find_pamt_entry(target, game_dir)
                if live_entry is None:
                    return None
                paz_path = Path(live_entry.paz_file)
                if not paz_path.exists():
                    return None
                # Hash-verify before trusting live bytes.
                try:
                    paz_rel = str(paz_path.relative_to(
                        game_dir)).replace("\\", "/")
                except ValueError:
                    paz_rel = paz_path.name
                snap_hash = snapshot_mgr.get_file_hash(paz_rel)
                if snap_hash is None:
                    logger.warning(
                        "Format 3 vanilla extraction refused for %s: "
                        "no snapshot hash for %s. Run Settings -> "
                        "Fix Everything to refresh.",
                        target, paz_rel)
                    return None
                try:
                    live_hash, _size = hash_file(paz_path)
                except FileNotFoundError:
                    return None
                if live_hash != snap_hash:
                    logger.warning(
                        "Format 3 vanilla extraction refused for %s: "
                        "live PAZ %s diverged from snapshot (already "
                        "modded). Run Settings -> Fix Everything or "
                        "revert before re-applying.",
                        target, paz_rel)
                    return None
                chosen_entry = live_entry
                # Lazy backup so the next Format 3 apply finds the
                # backup directly. Mirrors the behavior in
                # ``resolve_vanilla_source`` for the v2 path.
                # GitHub #68. Skip when paz_rel is just a bare
                # filename (relative_to fallback) — would write the
                # backup to the wrong location otherwise.
                if "/" in paz_rel:
                    try:
                        backup_paz = vanilla_dir / paz_rel
                        if backup_file(vanilla_dir, paz_rel) is None:
                            backup_paz.parent.mkdir(
                                parents=True, exist_ok=True)
                            _backup_copy(paz_path, backup_paz)
                            sibling_pamt = paz_path.with_suffix(".pamt")
                            if sibling_pamt.exists():
                                backup_pamt = backup_paz.with_suffix(".pamt")
                                if not backup_pamt.exists():
                                    _backup_copy(sibling_pamt, backup_pamt)
                    except Exception as e:
                        logger.debug(
                            "Lazy vanilla backup failed for %s: %s",
                            paz_rel, e)
            pamt_dir = _derive_pamt_dir(chosen_entry.paz_file)
            if not pamt_dir:
                return None
            file_path = f"{pamt_dir}/{Path(chosen_entry.paz_file).name}"
            body = get_vanilla_entry_content(file_path, target)
            if body is None:
                return None
            header_path = header_path_for(target)
            header = extract_sibling_entry(pamt_dir, header_path)
            if header is None:
                return None
            return body, header
        except Exception:
            logger.warning(
                "Format 3 vanilla extraction failed for %s",
                target, exc_info=True)
            return None

    return _extractor


#: Why the routes that change the game's own files leave out a table only
#: a DLC has.
DLC_ONLY_ROUTE_WHY = (
    "this table belongs to a DLC, and only the runtime plugin route can "
    "change one of those")


def _take_dlc_only_tables(
    aggregated: dict[str, list[dict]], results: dict[str, tuple],
    dlc_only_out: list[dict] | None, warnings_out: list[str] | None,
    refused_206_out: list[dict] | None,
    byte_patches: dict[tuple[str, int], int] | None = None,
) -> None:
    """Move the tables only a DLC has out of ``aggregated``: into
    ``dlc_only_out`` as ``{"stem", "body", "header", "mods", "ops"}``, or,
    without it, left out by name (``DLC_ONLY_ROUTE_WHY``).
    ``byte_patches``: how many changes each mod's JSON byte patch makes to
    them (``_dlc_only_byte_patches``)."""
    from cdumm.engine.format3_206 import dlc_only_target
    from cdumm.engine.format3_apply import leave_out_dlc_only
    from cdumm.engine.runtime_apply import f3_206_ops
    for key in [k for k in aggregated if is_header_path(k)
                and dlc_only_target(k)]:
        del aggregated[key]     # the pair is served from the build itself
    for key in [k for k in aggregated
                if is_table_path(k) and dlc_only_target(k)]:
        changes = aggregated.pop(key)
        got = results.get(key)
        if got is None or not got[1].changes:
            continue
        items, res = got
        names = {bi.mod_id: bi.mod_name for bi in items}
        written = {m: n for m, n in res.written.items() if n}
        if dlc_only_out is None:
            refused = {(bi.mod_id, bi.seq) for bi, _why in res.refused}
            for mid, n in written.items():
                def leave(n: int, _mid=mid, **kind) -> None:
                    leave_out_dlc_only(_mid, names.get(_mid, ""), key, n,
                                       DLC_ONLY_ROUTE_WHY, warnings_out,
                                       refused_206_out, **kind)
                sent = (byte_patches or {}).get((key, mid), 0)
                if sent:
                    # those that couldn't be translated were named before
                    sent -= sum(r["refused"] for r in refused_206_out or ()
                                if r.get("mod_id") == mid
                                and r.get("target") == key)
                # A mod can ship the table whole next to its own changes.
                made = [bi.whole for bi in items if bi.mod_id == mid
                        and (bi.mod_id, bi.seq) not in refused]
                if any(made):
                    leave(sum(made), whole=True)
                if sent > 0:
                    leave(sent, byte_patch=True)
                elif not any(made):
                    leave(n)
                elif not all(made):
                    leave(len(made) - sum(made))
            continue
        stem = key.rsplit("/", 1)[-1].split(".", 1)[0].lower()
        ops = f3_206_ops([{"game_file": key, "changes": changes}])
        dlc_only_out.append({
            "stem": stem, "body": res.new_body, "header": res.new_header,
            "mods": [names[m] for m in written if m in names],
            "ops": ops.get(stem, [])})


def _dlc_only_byte_patches(
    aggregated: dict[str, list[dict]]) -> dict[tuple[str, int], int]:
    """``{(table, mod id): changes}`` of the JSON byte patches to tables
    only a DLC has, whatever name they give the table."""
    from cdumm.engine.format3_206 import dlc_only_target
    out: dict[tuple[str, int], int] = {}
    for gf, changes in aggregated.items():
        only = dlc_only_target(gf) if is_table_path(gf) else None
        for c in changes if only else ():
            at = (only, c.get("_source_mod_id"))
            out[at] = out.get(at, 0) + 1
    return out


def _expand_format3_into_synth_data(
    synth_data: dict, db, vanilla_dir, game_dir,
    get_vanilla_entry_content, extract_sibling_entry,
    warnings_out: list[str] | None = None,
    participating_mod_ids: set | None = None,
    refused_206_out: list[dict] | None = None,
    dlc_only_out: list[dict] | None = None,
    whole_tables: list | None = None,
    in_place: bool = False,
) -> None:
    """Wire-up helper: decompose synth_data, run Format 3 expansion,
    repack synth_data["patches"] with the extended set.

    Lives here (not inside aggregate_json_mods_into_synthetic_patches)
    so the v2 aggregator function stays load-bearing-stable. This
    helper is the ONE place apply_engine knows about Format 3
    expansion; the rest of the apply pipeline sees v2-shaped changes.

    ``warnings_out`` collects user-facing warnings (zero-change mods,
    extraction failures) that the caller routes through the
    ``warning`` Qt signal so on_apply_done renders them in the
    InfoBar.

    Tables only a DLC has never join ``synth_data``: no archive of the
    base game holds them, so the byte patcher can't. ``dlc_only_out`` (the
    runtime plugin route) gets each one built whole, for
    ``runtime_apply.plan_dlc_only_tables``; without it (the other routes,
    which don't write DLC files) their changes are left out by name.
    ``in_place``: this is an in-place install.
    """
    from cdumm.engine.format3_apply import expand_format3_into_aggregated
    from cdumm.engine.snapshot_manager import SnapshotManager

    snapshot_mgr = SnapshotManager(db)
    _vanilla_extractor = _make_format3_vanilla_extractor(
        vanilla_dir=vanilla_dir,
        game_dir=game_dir,
        snapshot_mgr=snapshot_mgr,
        get_vanilla_entry_content=get_vanilla_entry_content,
        extract_sibling_entry=extract_sibling_entry,
    )

    # Decompose synth_data → mutable dicts the expansion mutates
    aggregated = {p["game_file"]: list(p.get("changes", []))
                  for p in synth_data.get("patches", [])}

    pre_keys = set(aggregated.keys())
    byte_patches = _dlc_only_byte_patches(aggregated)
    results: dict[str, tuple] = {}
    expand_format3_into_aggregated(
        aggregated, {}, db,
        vanilla_extractor=_vanilla_extractor,
        warnings_out=warnings_out,
        participating_mod_ids=participating_mod_ids,
        refused_206_out=refused_206_out,
        game_dir=game_dir,
        results_out=results,
        whole_tables=whole_tables,
        in_place=in_place,
    )
    _take_dlc_only_tables(aggregated, results, dlc_only_out, warnings_out,
                          refused_206_out, byte_patches)

    # GitHub #121 BloodGozilla: Format 3 mods use the bare basename
    # form for their `target` field (e.g. "iteminfo.pabgb"), while
    # legacy Format 1 / 2 patch mods use the full PAZ-internal path
    # (e.g. "gamedata/iteminfo.pabgb"). Both resolve to the same
    # physical PAZ entry at mount time, but `aggregated` keys them
    # separately so process_json_patches_for_overlay produces two
    # overlay entries with the same destination path. The PAMT
    # lookup at game launch then returns only one, silently dropping
    # the other mod's changes. Normalising bare basenames to their
    # canonical full path here merges Format 3 + legacy contributors
    # for the same target into a single overlay entry.
    try:
        from cdumm.engine.json_patch_handler import _find_pamt_entry
        normalized: dict[str, list] = {}
        for key in list(aggregated.keys()):
            canonical = key
            # Only tables: other files can share even the path of an entry.
            if "/" not in key and is_table_path(key):
                entry = _find_pamt_entry(key, game_dir)
                if entry is None and vanilla_dir is not None:
                    entry = _find_pamt_entry(key, vanilla_dir)
                if entry is not None and entry.path and entry.path != key:
                    canonical = entry.path
            normalized.setdefault(canonical, []).extend(aggregated[key])
        # Log any merges so a bundle shows the normalisation worked.
        merges = {
            k: v for k, v in normalized.items()
            if k not in aggregated and len(v) > 1
        }
        if merges:
            for canonical, changes in merges.items():
                logger.info(
                    "Format 3 aggregator: merged %d change(s) under "
                    "canonical path %r (was split across bare-name + "
                    "full-path keys)", len(changes), canonical)
        aggregated.clear()
        aggregated.update(normalized)
    except Exception as _e_norm:
        logger.warning(
            "Format 3 aggregator: bare-basename normalisation failed "
            "(%s); falling through with original keys", _e_norm)

    # The Format 3 rebuild now exists in `aggregated`, so the byte-offset
    # changes tagged during aggregation can finally be moved onto it (#296).
    _reanchor_offsets_onto_rebuilds(aggregated, synth_data)

    new_keys = set(aggregated.keys()) - pre_keys
    # Compared by identity, not count: the byte-patch translator takes a
    # mod's changes out of a key and its field edits can come back under
    # the same key in the same number.
    if new_keys or any(
            [id(c) for c in aggregated.get(k, ())] != [
                id(c) for c in next(
                    (p["changes"] for p in synth_data.get("patches", [])
                     if p["game_file"] == k), [])]
            for k in pre_keys):
        # Format 3 contributed something — repack
        synth_data["patches"] = [
            {"game_file": gf, "changes": aggregated[gf]}
            for gf in aggregated
        ]
    # A byte patch the translator took never reaches the byte patcher:
    # its field edits (or its refusal) stand for it, and the byte-patch
    # gates let the tagged dict through on that understanding.
    for p in synth_data.get("patches", []):
        chs = p.get("changes") or []
        if any(isinstance(c, dict) and c.get("_bp206_taken") for c in chs):
            p["changes"] = [c for c in chs if not (
                isinstance(c, dict) and c.get("_bp206_taken"))]


def _rebuilt_header_for(
    aggregated: dict[str, list[dict]], vanilla_header: bytes,
) -> bytes:
    """The .pabgh index that frames the REBUILT body.

    When a Format 3 mod grows records, the whole-table writer emits a companion
    change that replaces the whole .pabgh (offset 0, ``original`` == the vanilla
    header). That rebuilt header is what frames the rebuilt body; vanilla's no
    longer does. Find it by its vanilla-header ``original`` -- which is unique
    across the whole apply set, so no path-normalisation guessing is needed --
    and fall back to vanilla when no record changed size (no companion emitted).
    """
    vh = vanilla_header.hex()
    for changes in aggregated.values():
        for c in changes:
            if (c.get("offset") == 0 and c.get("original") == vh
                    and c.get("patched")):
                try:
                    return bytes.fromhex(c["patched"])
                except ValueError:
                    pass
    return vanilla_header


def _rescue_refused_as_fields(
    whole: dict, dropped: list[dict],
    aggregated: dict[str, list[dict]], game_file: str,
) -> bytes | None:
    """Name refused byte offsets by item+field and fold them into the rebuild.

    GitHub #50 (falobos76). #296 re-anchors offsets that merely MOVED; it
    refuses the ones whose record a Format 3 mod rewrote, because a byte offset
    can no longer say which item it meant once the surrounding bytes are gone.
    But CDUMM can: each refused change's ``original`` still matches VANILLA, so
    resolve it to (item, field) there -- the only table it anchors in -- and
    re-apply it as a field edit on top of the rebuilt table. Durability and
    sockets on the same armor then both land.

    All-or-nothing: if any refused change can't be named (opaque record, lands
    between fields, non-scalar, or built for another game version), the whole
    rescue is abandoned and the caller keeps them refused. A partial rescue
    would silently drop what it couldn't name -- the #285-class guess this
    project refuses to make.

    Returns the new rebuilt-body bytes on success, or None to keep refusing.
    """
    f3 = whole.get("_f3_rebuild") or {}
    if f3.get("table") != "iteminfo":
        return None                 # only iteminfo has a v2->field decoder
    header_hex = f3.get("header")
    if not header_hex:
        return None
    try:
        vanilla_body = bytes.fromhex(whole["original"])
        rebuilt_body = bytes.fromhex(whole["patched"])
        vanilla_header = bytes.fromhex(header_hex)
    except (KeyError, ValueError):
        return None

    from cdumm.engine.v2_to_format3 import ConversionRefused, convert_iteminfo
    try:
        rep = convert_iteminfo(dropped, vanilla_body, vanilla_header)
    except ConversionRefused:
        return None                 # stale for this version -> can't name it
    if rep.unconverted or not rep.intents:
        return None                 # couldn't name every one -> all-or-nothing

    from cdumm.engine.format3_handler import Format3Intent
    from cdumm.engine.iteminfo_writer import build_iteminfo_intent_change
    intents = [
        Format3Intent(entry=i["entry"], key=i["key"], field=i["field"],
                      op=i["op"], new=i["new"], old=None)
        for i in rep.intents
    ]

    # The field edits go ON TOP of the rebuilt body, which the socket mod's
    # rebuilt .pabgh frames (a socket add moves record offsets), not vanilla's.
    rebuilt_header = _rebuilt_header_for(aggregated, vanilla_header)
    change = build_iteminfo_intent_change(
        rebuilt_body, intents, vanilla_header=rebuilt_header)
    if change is None:
        return None
    new_body = bytes.fromhex(change["patched"])

    # A rescued field edit is a fixed-size scalar `set`; it must NOT resize a
    # record. If it did, the companion .pabgh offsets and the already
    # re-anchored offsets would move under us -- refuse the fold rather than
    # corrupt them. (The converter only emits scalar sets, so this is a guard
    # against a future non-scalar path, not an expected branch.)
    if len(new_body) != len(rebuilt_body) or change.get("_pabgh_companion"):
        return None
    return new_body


def _reanchor_offsets_onto_rebuilds(
    aggregated: dict[str, list[dict]], synth_data: dict,
) -> None:
    """Move byte-offset changes onto the table a Format 3 mod rebuilt.

    GitHub #293. Without this, #296's re-anchor module is dead code: it was
    shipped with its tests but never called, so falobos76's mods would still
    be REFUSED by #294 rather than made to work. (Same mistake as #288 —
    a translator nothing called. Wiring is not a detail.)

    Refuses, rather than guesses, in the two cases that matter:
      * the rebuild didn't materialise (Format 3 expansion failed) — the
        offsets are still stale, so they must not be written;
      * a change can't be re-anchored because the Format 3 mod changed the
        very bytes it patches — the two mods genuinely disagree.
    """
    from cdumm.engine.json_patch_handler import SIGNATURE_TAG
    from cdumm.engine.offset_reanchor import (
        reanchor_changes, whole_table_change,
    )

    refused: list[dict] = list(synth_data.get("_refused_offset_mods") or [])

    def _refuse(change: dict, game_file: str, why: str) -> None:
        refused.append({
            "mod_id": change.get("_source_mod_id"),
            "mod_name": change.get("_source_mod_name") or "a byte-offset mod",
            "game_file": game_file,
            "rebuilt_by": change.get("_needs_reanchor"),
            "reason": why,
        })

    for game_file, changes in list(aggregated.items()):
        tagged = [c for c in changes if c.get("_needs_reanchor")]
        if not tagged:
            continue

        whole = whole_table_change(changes)
        if whole is None:
            # A Format 3 mod claims this table but produced no rebuilt body
            # (extraction failed, zero supported intents, ...). The offsets
            # are stale and there is nothing to re-anchor them onto.
            logger.warning(
                "REFUSED: %d byte-offset change(s) on %s — %r rebuilds this "
                "table but its rebuild is not present, so the offsets cannot "
                "be re-anchored and would write to the wrong bytes.",
                len(tagged), game_file, tagged[0].get("_needs_reanchor"))
            for c in tagged:
                _refuse(c, game_file, "the Format 3 rebuild is missing")
            aggregated[game_file] = [
                c for c in changes if not c.get("_needs_reanchor")]
            continue

        kept, dropped = reanchor_changes(changes)

        # #50: a REFUSED offset means a Format 3 mod rewrote that record, so
        # the offset no longer says which item it meant -- but its `original`
        # still matches vanilla, where CDUMM can name the item and field and
        # re-apply the change as a field edit on top of the rebuilt table
        # instead of dropping it. Mutating `whole["patched"]` in place is safe:
        # `whole` is the same object reanchor kept, and the rescue is a
        # fixed-size scalar fold, so the offsets already re-anchored onto it do
        # not move.
        if dropped:
            rescued = _rescue_refused_as_fields(
                whole, dropped, aggregated, game_file)
            if rescued is not None:
                whole["patched"] = rescued.hex()
                logger.info(
                    "offset re-anchor on %s: %d refused change(s) rescued as "
                    "field edits folded into the rebuilt table (both the "
                    "Format 3 mod and the byte-offset mod now apply)",
                    game_file, len(dropped))
                dropped = []

        for c in dropped:
            _refuse(c, game_file,
                    c.get("_refuse_reason") or "could not be re-anchored")
        moved = sum(1 for c in kept if "_reanchored_from" in c)
        logger.info(
            "offset re-anchor on %s: %d change(s) moved onto the rebuilt "
            "table, %d refused", game_file, moved, len(dropped))
        aggregated[game_file] = [
            {k: v for k, v in c.items() if k not in (
                "_needs_reanchor", SIGNATURE_TAG)}
            for c in kept
        ]

    if refused:
        synth_data["_refused_offset_mods"] = refused


def collect_enabled_json_targets(
    db, left_out: set[tuple[int, str]] = frozenset(),
    name_of: Callable[[str], str] | None = None,
    told: Callable[[dict], dict] = lambda doc: doc,
) -> set[str]:
    """Return the set of game_files every enabled JSON mod patches.

    Used by cross-layer merge to decide whether a PAZ-dir mod's entry
    should skip direct staging. If NO enabled JSON mod targets a given
    logical file, there's no one to layer on top and skipping leaves
    the game with an orphaned PAMT entry pointing at a missing paz.
    ``left_out``: the (mod id, file) whose patch won't be made.
    ``name_of``, ``told``: as for
    ``aggregate_json_mods_into_synthetic_patches``.
    """
    from pathlib import Path as _Path

    from cdumm.engine.runtime_apply import same_file

    def on(mod_id: int, path: str) -> bool:
        return not any(mid == mod_id and same_file(path, file)
                       for mid, file in left_out)
    rows = db.connection.execute(
        "SELECT id, json_source FROM mods "
        "WHERE enabled = 1 AND json_source IS NOT NULL "
        "AND json_source != ''").fetchall()
    targets: set[str] = set()
    for mod_id, json_source in rows:
        # json_source holds a filesystem path to the archived JSON,
        # written by import_json_fast / import_json_as_entr. Earlier
        # code parsed the path string itself, which always failed —
        # silently masking this whole loop.
        jp = _Path(json_source)
        if not jp.exists():
            continue
        try:
            data = told(load_mod_json(jp))
        except (ValueError, OSError):
            continue        # _drop_covered_copies names the mod
        for patch in data["patches"]:
            gf = patch.get("game_file")
            if gf and name_of:
                gf = name_of(gf)
            if gf and on(mod_id, gf):
                targets.add(gf)
    # ENTR-delta JSON mods (imported pre-v3.1) stored their patches
    # at import time as entry-level deltas rather than keeping
    # json_source. Their mod_deltas rows carry the entry_path, which
    # equals the logical game_file for single-target JSON mods.
    entr_rows = db.connection.execute(
        "SELECT DISTINCT d.mod_id, d.entry_path FROM mod_deltas d "
        "JOIN mods m ON m.id = d.mod_id "
        "WHERE m.enabled = 1 AND m.mod_type = 'paz' "
        "AND d.entry_path IS NOT NULL AND d.entry_path != ''"
    ).fetchall()
    targets.update(ep for mod_id, ep in entr_rows if on(mod_id, ep))
    return targets


def precheck_enabled_mod_pamts(db) -> list[str]:
    """Placeholder — was the v3.1.7 apply-time PAMT precheck.

    Disabled in v3.1.7.2 because the implementation was fundamentally
    wrong: it called ``parse_pamt`` on stored delta files, which are
    BSDIFF patches — not PAMT bytes. Two failure modes:

    1. Parsing bsdiff binary as PAMT produced garbage headers that
       tripped the paz_count sanity guard, false-flagging every valid
       mod as corrupt.
    2. The bsdiff filename stem (e.g. ``0036_0.pamt``) is non-numeric,
       so ``int(pamt_stem)`` in parse_pamt blew up before any header
       parsing — same failure shape as the v3.1.7 B1 bug.

    Reported as a warning banner on every Apply in issue #38
    (LeoBodnar). A proper version of this precheck would reconstruct
    the modified PAMT bytes via ``bsdiff4.patch(vanilla, delta)`` and
    validate them — that's real work and should land in a later
    release. Meanwhile, B1 (v3.1.7.1) catches corrupt PAMTs at import
    time, and the apply flow's existing error handling catches them
    downstream if a legacy broken delta still exists.

    Kept as a callable no-op so the call site in ``_apply()`` doesn't
    need a conditional.
    """
    return []


def collect_paz_dir_overrides(
    db, enabled_only: bool = True,
    warnings_out: list | None = None, *, skip_empty: bool = False,
    names_only: bool = False,
) -> dict:
    """Scan enabled PAZ-dir mods, return a map of game_file → override.

    #145 cross-layer merge. When a mod ships ``0036/0.paz`` containing
    its own ``gamedata/iteminfo.pabgb``, ANOTHER mod's JSON patches on
    that same logical file would normally land in CDUMM's overlay
    (0037+) while the PAZ-dir mod stages 0036/0.paz separately. The
    game then loads one of the two and silently drops the other.

    This helper walks every enabled PAZ-dir mod's stored ``NNNN/0.paz``
    + ``NNNN/0.pamt`` delta pair and records which logical entries
    each mod provides, so the JSON-patch resolver can layer on top:
    use the PAZ-dir mod's bytes as the patch base and emit the
    combined result to a higher overlay dir where it wins in-game.

    Returns a dict keyed by the file's whole path, as two files can have one
    short path (``file_namer`` leads a patch's name there). Data tables keep
    the short one (``gamedata/iteminfo.pabgb``). Each value is a dict with:

      * ``mod_id``, ``mod_name``, ``priority`` — source mod identity
      * ``pamt_dir`` — the 4-digit dir the mod claimed (e.g. ``"0036"``)
      * ``paz_delta_path`` — absolute path to the stored ``NNNN/0.paz``
      * ``pamt_delta_path`` — absolute path to the stored ``NNNN/0.pamt``
      * ``entry`` — parsed :class:`PazEntry` rebound to the delta paz
      * ``short`` — the path an index of short paths has for it

    When multiple enabled mods provide the same game_file the lowest
    priority number wins (CDUMM convention — priority=1 is top).
    ``skip_empty``: an empty (0-byte) file is no base for a patch.
    ``names_only``: for a caller that reads no file from the archives;
    they aren't copied, and nothing is left to clean up.
    """
    from cdumm.archive.paz_parse import parse_pamt

    rows = db.connection.execute(
        "SELECT d.mod_id, m.name, m.priority, d.file_path, d.delta_path "
        "FROM mod_deltas d JOIN mods m ON m.id = d.mod_id "
        "WHERE m.mod_type = 'paz' "
        + ("AND m.enabled = 1 " if enabled_only else "")
        + "AND d.file_path LIKE '____/0.paz' "
        "ORDER BY m.priority ASC, m.id ASC"
    ).fetchall()

    from cdumm.engine.runtime_apply import normalize_game_path
    overrides: dict[str, dict] = {}
    key_of: dict[str, str] = {}     # two mods may write one path differently
    # Track which mod_ids have already produced a parse-failure warning
    # in this call so a single broken mod that ships many NNNN dirs
    # doesn't flood the InfoBar with the same message N times. Bug
    # report from Faisal 2026-04-26 — Enhanced Internal Graphics fired
    # 30+ identical warnings for one mod.
    warned_mod_ids: set[int] = set()
    for mod_id, mod_name, priority, file_path, paz_delta_path in rows:
        # file_path looks like 'NNNN/0.paz'; sibling PAMT lives at
        # 'NNNN/0.pamt' in the same mod's deltas.
        pamt_dir = file_path.split("/", 1)[0]
        if not (len(pamt_dir) == 4 and pamt_dir.isdigit()):
            continue
        pamt_file_path = f"{pamt_dir}/0.pamt"
        pamt_row = db.connection.execute(
            "SELECT delta_path FROM mod_deltas "
            "WHERE mod_id = ? AND file_path = ?",
            (mod_id, pamt_file_path)).fetchone()
        if pamt_row is None:
            continue
        pamt_delta_path = pamt_row[0]

        # The cross-layer override scan only handles full-file PAZ-dir
        # replacements. Crimson Browser converted mods (e.g. r457
        # Graphics Tweaks, mod 602) store their PAMT as an SPRS sparse
        # patch and the PAZ as a BSDIFF40 binary diff against vanilla.
        # Neither can be parsed as a standalone PAMT or PAZ — feeding
        # them to parse_pamt yields the bogus 'folder_size exceeds
        # file size' rejection users were seeing in the InfoBar. Skip
        # silently when EITHER stored delta is a sparse/binary patch.
        # A changed copy of a game archive stored whole (FULL) is no
        # added archive either, and starts with that marker.
        # Bug report from Faisal 2026-04-26.
        try:
            with open(pamt_delta_path, "rb") as _f:
                if _f.read(4) in (b"SPRS", b"BSDI", b"FULL"):
                    continue
            with open(paz_delta_path, "rb") as _f:
                if _f.read(4) in (b"SPRS", b"BSDI", b"FULL"):
                    continue
        except OSError:
            continue

        # Stored deltas land on disk as ``0036_0.pamt.newfile`` /
        # ``0036_0.paz.newfile`` — parse_pamt derives the PAZ number
        # from the filename stem (expects plain ``0.pamt``). Stage
        # both into a tracked temp workspace with the canonical names
        # first. make_temp_dir registers atexit cleanup, the prefix is
        # in temp_workspace.CDUMM_PREFIXES so sweep_stale reclaims
        # leftovers from crashed runs, and ApplyWorker releases these
        # at the end of the apply (the staged copies are consumed
        # during the run).
        import shutil as _shutil
        from cdumm.engine.temp_workspace import (
            make_temp_dir, release_temp_dir)
        stage_root = make_temp_dir(f"cdumm_xlayer_{pamt_dir}_")
        canonical_pamt = stage_root / "0.pamt"
        canonical_paz = stage_root / "0.paz"
        try:
            _shutil.copyfile(pamt_delta_path, str(canonical_pamt))
            if not names_only:
                _shutil.copyfile(paz_delta_path, str(canonical_paz))
            entries = parse_pamt(
                str(canonical_pamt), paz_dir=str(stage_root))
            whole = [e.path for e in parse_pamt(
                str(canonical_pamt), paz_dir=str(stage_root),
                full_paths=True)]
        except Exception as e:
            logger.debug(
                "collect_paz_dir_overrides: skip mod %d — pamt parse "
                "failed: %s", mod_id, e)
            if warnings_out is not None and mod_id not in warned_mod_ids:
                # A2 fix: surface this to the GUI InfoBar. The silent
                # DEBUG log made every corrupt-archive case look like
                # "stuck at 2%" to users. Tell them what broke and
                # what to do next. Dedup per mod — see warned_mod_ids.
                warnings_out.append(
                    f"Mod '{mod_name}' has a corrupt archive "
                    f"(pamt parse failed: {e}) and was skipped. "
                    "Re-import it from the original zip.")
                warned_mod_ids.add(mod_id)
            release_temp_dir(stage_root)
            continue
        if names_only:
            release_temp_dir(stage_root)

        for entry, full in zip(entries, whole, strict=True):
            if skip_empty and not entry.orig_size:
                continue
            short = entry.path
            if not (is_table_path(short) or is_header_path(short)):
                # An index may end its folder's name with a slash: ui//x,
                # or have no folder for the file, only the first one.
                entry.path = entry.full_path = re.sub(
                    "/{2,}", "/", full if "/" in full else short)
            key = key_of.setdefault(
                normalize_game_path(entry.path), entry.path)
            # Lower priority number wins — skip if a higher-priority
            # mod already claimed this game_file.
            prior = overrides.get(key)
            # entry.paz_file already points at the canonicalised
            # stage_root/0.paz so _extract_from_paz reads from there.
            this = {
                "mod_id": mod_id,
                "mod_name": mod_name,
                "priority": priority,
                "pamt_dir": pamt_dir,
                "paz_delta_path": paz_delta_path,
                "pamt_delta_path": pamt_delta_path,
                "stage_root": stage_root,  # for later cleanup
                "entry": entry,
                "short": short,
                "next": [],     # lower mods' copies (_without_overrides)
            }
            if prior is None:
                overrides[key] = this
            else:               # rows come highest priority first
                prior["next"].append(this)
    return overrides


def _without_overrides(overrides: dict[str, dict],
                       paz_paths: set[str]) -> dict[str, dict]:
    """``overrides`` without the archives ``paz_paths`` (stored files),
    which turned out not to read: the next mod's copy of a file is its base
    then."""
    if not paz_paths:
        return overrides
    out = {}
    for key, ov in overrides.items():
        good = [o for o in (ov, *ov.get("next", ()))
                if o["paz_delta_path"] not in paz_paths]
        if good:
            out[key] = {**good[0], "next": good[1:]}
    return out


def _without_beaten(game_dir: Path, overrides: dict[str, dict],
                    file_deltas: dict[str, list[dict]],
                    is_patch: Callable[[dict], bool] = lambda _d: False,
                    cache: dict | None = None) -> dict[str, dict]:
    """``overrides`` without the files a mod higher in the list ships loose
    and whole. A patch of such a file is made on the game's, and then goes
    on that mod's (``_with_patches``). Made on the archive's copy it would
    be lost with it. ``is_patch`` tells a stored row that is only the game's
    file with its mod's patch, which an older import didn't mark."""
    from cdumm.engine.delta_engine import load_entry_delta
    from cdumm.engine.runtime_apply import (
        normalize_game_path,
        resolve_full_game_path,
    )
    worst: dict[str, int] = {}
    for k, o in overrides.items():
        if not is_table_path(k):
            worst[_name_of(k)] = max(worst.get(_name_of(k), -1),
                                     o["priority"])
    best: dict[str, int] = {}
    cache = {} if cache is None else cache
    for file_path, rows in file_deltas.items():
        for d in rows:
            path = d.get("entry_path")
            if not path or d.get("is_new") or d.get(
                    "priority", 10_000) >= worst.get(_name_of(path), -1):
                continue        # beats none of them
            try:
                body, meta = load_entry_delta(Path(d["delta_path"]))
            except Exception as e:  # noqa: BLE001 - named where it is used
                logger.debug("%s not read: %s", path, e)
                continue
            if not body or meta.get("byte_patch") or (
                    meta.get("byte_patch") is None and is_patch(d)):
                continue
            full, why = resolve_full_game_path(
                game_dir, file_path.split("/", 1)[0],
                str(meta.get("full_path") or path), cache)
            if full and not why:
                best[full] = min(best.get(full, 10_000),
                                 d.get("priority", 10_000))
    return {k: o for k, o in overrides.items() if is_table_path(k)
            or best.get(normalize_game_path(k), 10_001) >= o["priority"]}


def _mod_key(d: dict) -> object:
    """Which mod a stored change belongs to. Two mods may have one name."""
    return d["mod_id"] if d.get("mod_id") is not None \
        else str(d.get("mod_name") or "")


def _is_sparse(d: dict) -> bool:
    """Whether a stored change is one of a few places of a file, not a
    whole new version of it."""
    try:
        with open(d["delta_path"], "rb") as f:
            return f.read(4) == SPARSE_MAGIC
    except OSError:
        return False


def resolve_vanilla_source(
    game_file: str,
    vanilla_dir: Path,
    game_dir: Path,
    snapshot_mgr,
    warn_callback=None,
    paz_dir_overrides: dict | None = None,
    *,
    runtime_mode: bool = False,
):
    """Return a :class:`PazEntry` pointing at a known-clean PAZ.

    Resolution order:

    1. ``vanilla_dir`` — returned as-is when the PAMT entry exists AND
       its PAZ file is on disk and long enough to hold it.
    2. ``game_dir`` — returned only when the live PAZ's full-file hash
       equals the snapshot fingerprint stored in the ``snapshots``
       table. Passing ``warn_callback`` is the opportunity to surface
       a one-time InfoBar so users see the self-heal happened and can
       refresh their vanilla backups.
    3. Raise :class:`cdumm.engine.json_patch_handler.VanillaSourceUnavailable`
       with a descriptive reason. Callers should log and skip.

    Extracted from :meth:`ApplyWorker._make_vanilla_source_resolver`
    for unit-test access without needing a full Qt worker fixture.
    """
    from cdumm.engine.game_source import backup_file, entry_is_whole
    from cdumm.engine.json_patch_handler import (
        VanillaSourceUnavailable, _find_pamt_entry, backup_entry,
    )
    from cdumm.engine.snapshot_manager import hash_file

    # #145 cross-layer merge: if an enabled PAZ-dir mod ships this
    # logical file in its own numbered dir, use its bytes as the base
    # instead of vanilla. The mod's entry is already bound to its
    # delta-stored 0.paz so _extract_from_paz will read from there.
    if paz_dir_overrides is not None and game_file in paz_dir_overrides:
        ov = paz_dir_overrides[game_file]
        if warn_callback is not None:
            # Build the complete sentence here so the callback is a
            # thin pass-through. Earlier the callback prepended
            # "Vanilla backup missing for {arg}, using hash-verified
            # live copy ..." to whatever it received, which produced
            # a grammatically broken message when the cross-layer
            # call site passed a complete sentence as the argument
            # (scottykyzer Nexus 2026-05-09 against
            # 'Better Unique Gears' + iteminfo.pabgb on v3.2.13).
            warn_callback(
                f"Mod {ov['mod_name']!r} is providing the base "
                f"for {game_file} (priority={ov['priority']}). "
                f"CDUMM is stacking JSON patches on top of the "
                f"mod's bytes.")
        return ov["entry"]

    vanilla_entry = backup_entry(game_file, vanilla_dir, game_dir)
    if vanilla_entry is not None and entry_is_whole(vanilla_entry):
        return vanilla_entry

    live_entry = _find_pamt_entry(game_file, game_dir)
    if live_entry is None:
        raise VanillaSourceUnavailable(
            f"no PAMT entry for '{game_file}' in vanilla or live")

    paz_path = Path(live_entry.paz_file)
    try:
        paz_rel = str(paz_path.relative_to(game_dir)).replace("\\", "/")
    except ValueError:
        paz_rel = paz_path.name

    snap_hash = snapshot_mgr.get_file_hash(paz_rel)
    if snap_hash is None:
        raise VanillaSourceUnavailable(
            f"no snapshot hash for '{paz_rel}' "
            "\u2014 run Settings \u2192 Fix Everything")

    try:
        live_hash, _size = hash_file(paz_path)
    except FileNotFoundError:
        raise VanillaSourceUnavailable(
            f"live PAZ missing at '{paz_path}'") from None

    if live_hash != snap_hash:
        raise VanillaSourceUnavailable(
            f"live PAZ '{paz_rel}' diverged from snapshot "
            "\u2014 cannot safely patch (user has modded the base install)")

    # Runtime plugin route never modifies game archives, so there is no
    # reason to lazily copy gigabyte PAZ files into vanilla_dir or emit a
    # "Vanilla backup missing" warning once the live hash matches snapshot.
    if runtime_mode:
        return live_entry

    # Lazy backup: copy the verified-vanilla live PAZ + sibling PAMT
    # into vanilla_dir so the next apply finds the backup directly and
    # skips the warn path entirely. Otherwise the warning fires on
    # every apply forever, and the recommended "Run Fix Everything"
    # action doesn't actually create the missing backup (it only
    # backs up archives critical for currently-enabled JSON mods).
    # GitHub #68 (mit999sif).
    # Only attempt lazy backup when paz_rel is a real relative path
    # (contains a directory component). When relative_to(game_dir)
    # fell back to ``paz_path.name`` we'd otherwise write the backup
    # to the wrong location (vanilla_dir/0.paz instead of
    # vanilla_dir/0008/0.paz).
    if "/" in paz_rel:
        try:
            backup_paz = vanilla_dir / paz_rel
            if backup_file(vanilla_dir, paz_rel) is None:
                backup_paz.parent.mkdir(parents=True, exist_ok=True)
                _backup_copy(paz_path, backup_paz)
                sibling_pamt = paz_path.with_suffix(".pamt")
                if sibling_pamt.exists():
                    backup_pamt = backup_paz.with_suffix(".pamt")
                    if not backup_pamt.exists():
                        _backup_copy(sibling_pamt, backup_pamt)
        except Exception as e:
            # Backup failure is non-fatal \u2014 the apply itself can still
            # proceed with the verified-live bytes, the warning just
            # fires again next apply.
            logger.debug(
                "Lazy vanilla backup failed for %s: %s", paz_rel, e)

    if warn_callback is not None:
        # Build the complete sentence here so the callback is a thin
        # pass-through. The worker's deduper used to wrap the paz_rel
        # fragment with the "Vanilla backup missing for X, using hash-
        # verified live copy ..." template; moving the template here
        # lets the cross-layer call site emit its own clean message
        # without inheriting this prefix.
        warn_callback(
            f"Vanilla backup missing for {paz_rel}, using "
            f"hash-verified live copy and creating the backup "
            f"now. Subsequent applies will use the backup "
            f"directly.")
    return live_entry

def _snapshot_hash_lookup(db):
    """``rel_path -> snapshot hash`` (or None) for the in-place route."""
    def lookup(rel: str) -> str | None:
        try:
            row = db.connection.execute(
                "SELECT file_hash FROM snapshots WHERE file_path = ?",
                (rel,)).fetchone()
        except Exception as e:  # noqa: BLE001 - no snapshot means refuse
            logger.debug("snapshot lookup failed for %s: %s", rel, e)
            return None
        return row[0] if row and row[0] else None
    return lookup


def _live_matches_snapshot(db, game_dir: Path, rel: str) -> bool | None:
    """Whether game_dir/rel has the vanilla snapshot's size and hash.

    None when the snapshot doesn't list it or the file can't be read."""
    from cdumm.engine.snapshot_manager import hash_matches
    try:
        row = db.connection.execute(
            "SELECT file_hash, file_size FROM snapshots WHERE file_path = ?",
            (rel,)).fetchone()
        if not row:
            return None
        path = game_dir / rel.replace("/", os.sep)
        return path.stat().st_size == row[1] and hash_matches(path, row[0])
    except Exception as e:  # noqa: BLE001 - a failed check means "can't tell"
        logger.debug("snapshot check failed for %s: %s", rel, e)
        return None


RANGE_BACKUP_EXT = ".vranges"  # sparse range backup extension


def _backup_copy(src: Path, dst: Path) -> None:
    """Copy a file for vanilla backup. Always a real copy, never a hard link.

    Hard links are unsafe for backups — if a script mod writes directly to
    the game file, it corrupts the backup too (same inode).
    """
    import shutil
    shutil.copy2(src, dst)


def _delta_changes_size(delta_path: Path, vanilla_size: int) -> bool:
    """Check if a delta replaces or resizes the file.

    Returns True for:
    - FULL_COPY deltas (always replace entire file — must be applied first)
    - SPRS deltas that write past vanilla_size
    - bsdiff deltas that produce different size (checked by output size)
    """
    try:
        with open(delta_path, "rb") as f:
            magic = f.read(4)

            if magic == b"FULL":
                # FULL_COPY replaces the entire file — always "changes size"
                # conceptually, even if output happens to be same length.
                # Must be applied before SPRS patches from other mods.
                return True

            if magic == b"BSDI":  # bsdiff4 header "BSDIFF40"
                # bsdiff output size is at offset 16 (8 bytes LE)
                f.seek(16)
                new_size = struct.unpack("<q", f.read(8))[0]
                return new_size != vanilla_size

            if magic == SPARSE_MAGIC:
                count = struct.unpack("<I", f.read(4))[0]
                for _ in range(count):
                    offset = struct.unpack("<Q", f.read(8))[0]
                    length = struct.unpack("<I", f.read(4))[0]
                    if offset + length > vanilla_size:
                        return True
                    f.seek(length, 1)
    except Exception:
        pass
    return False


def _find_insertion_point(delta_path: Path) -> int:
    """Find the first offset in a sparse delta (the insertion/shift point)."""
    try:
        with open(delta_path, "rb") as f:
            f.read(4)  # skip magic
            count = struct.unpack("<I", f.read(4))[0]
            if count > 0:
                offset = struct.unpack("<Q", f.read(8))[0]
                return offset
    except Exception:
        pass
    return 0


def _apply_sparse_shifted(
    buf: bytearray, delta_path: Path, insertion_point: int, shift: int,
) -> None:
    """Apply a sparse delta with offset adjustment for shifted data.

    Entries at or after insertion_point have their offset shifted. Raises
    ``ValueError``, with ``buf`` unchanged, when the delta is damaged.
    """
    from cdumm.engine.delta_engine import sparse_entries
    with open(delta_path, "rb") as f:
        magic = f.read(4)
        if magic != SPARSE_MAGIC:
            return  # can't shift bsdiff
        for _ in sparse_entries(f):
            pass        # read it all before the first change
        for offset, data in sparse_entries(f):
            # Adjust offset if past the insertion point
            if offset >= insertion_point:
                offset += shift

            end = offset + len(data)
            if end > len(buf):
                buf.extend(b"\x00" * (end - len(buf)))
            buf[offset:end] = data


# ── Range backup helpers ─────────────────────────────────────────────

def _save_range_backup(game_dir: Path, vanilla_dir: Path,
                       file_path: str, byte_ranges: list[tuple[int, int]]) -> None:
    """Save vanilla bytes at specific byte ranges from the game file.

    Stored in sparse format: SPRS + count + (offset, length, data)*

    If a backup already exists, merges new ranges into it — reads any
    not-yet-backed-up positions from the current game file (which must
    still be vanilla at those positions, since backups run before apply).
    """
    game_file = game_dir / file_path.replace("/", os.sep)
    if not game_file.exists():
        return

    backup_path = vanilla_dir / (file_path.replace("/", "_") + RANGE_BACKUP_EXT)
    merged = _merge_ranges(byte_ranges)

    if backup_path.exists():
        # Load existing backup, find ranges not yet covered
        existing = _load_range_backup(vanilla_dir, file_path)
        if existing:
            covered: set[tuple[int, int]] = set()
            for offset, data in existing:
                covered.add((offset, offset + len(data)))
            # Find new ranges not covered by existing backup
            new_ranges: list[tuple[int, int]] = []
            for start, end in merged:
                # Check if this range is already fully covered
                is_covered = any(
                    cs <= start and ce >= end for cs, ce in covered)
                if not is_covered:
                    new_ranges.append((start, end))
            if not new_ranges:
                return  # all ranges already backed up

            # Read new range data from game file and rebuild backup
            all_entries: list[tuple[int, bytes]] = list(existing)
            with open(game_file, "rb") as f:
                for start, end in new_ranges:
                    f.seek(start)
                    all_entries.append((start, f.read(end - start)))

            # Rebuild backup file with all entries, deduplicating
            seen_offsets: dict[int, bytes] = {}
            for offset, data in all_entries:
                if offset not in seen_offsets or len(data) > len(seen_offsets[offset]):
                    seen_offsets[offset] = data
            sorted_entries = sorted(seen_offsets.items())

            buf = bytearray(SPARSE_MAGIC)
            buf += struct.pack("<I", len(sorted_entries))
            for offset, data in sorted_entries:
                buf += struct.pack("<QI", offset, len(data))
                buf += data
            backup_path.write_bytes(bytes(buf))
            logger.info("Range backup updated: %s (+%d new ranges)",
                        file_path, len(new_ranges))
            return

    # First backup — create from scratch
    buf = bytearray(SPARSE_MAGIC)
    buf += struct.pack("<I", len(merged))

    with open(game_file, "rb") as f:
        for start, end in merged:
            length = end - start
            f.seek(start)
            data = f.read(length)
            buf += struct.pack("<QI", start, len(data))
            buf += data

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_bytes(bytes(buf))
    total_bytes = sum(e - s for s, e in merged)
    logger.info("Range backup: %s (%d ranges, %d bytes)",
                file_path, len(merged), total_bytes)


def _load_range_backup(vanilla_dir: Path, file_path: str
                       ) -> list[tuple[int, bytes]] | None:
    """Load a range backup. Returns [(offset, data), ...] or None."""
    backup_path = vanilla_dir / (file_path.replace("/", "_") + RANGE_BACKUP_EXT)
    if not backup_path.exists():
        return None

    raw = backup_path.read_bytes()
    if raw[:4] != SPARSE_MAGIC:
        return None

    entries: list[tuple[int, bytes]] = []
    offset = 4
    count = struct.unpack_from("<I", raw, offset)[0]
    offset += 4

    for _ in range(count):
        file_offset = struct.unpack_from("<Q", raw, offset)[0]
        offset += 8
        length = struct.unpack_from("<I", raw, offset)[0]
        offset += 4
        data = raw[offset:offset + length]
        offset += length
        entries.append((file_offset, data))

    return entries


def _apply_ranges_to_buf(buf: bytearray, entries: list[tuple[int, bytes]]) -> None:
    """Overwrite byte ranges in a buffer."""
    for file_offset, data in entries:
        end = file_offset + len(data)
        if end > len(buf):
            buf.extend(b"\x00" * (end - len(buf)))
        buf[file_offset:end] = data


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping/adjacent byte ranges."""
    if not ranges:
        return []
    sorted_r = sorted(ranges)
    merged = [sorted_r[0]]
    for start, end in sorted_r[1:]:
        if start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _apply_pamt_entry_update(data: bytearray, update: dict) -> None:
    """Update a single PAMT file record based on entry-level delta changes.

    Finds the record by matching vanilla offset/comp_size/orig_size/flags,
    then updates offset, comp_size, and optionally PAZ size in the header.
    """
    entry = update["entry"]  # PazEntry with vanilla values
    new_comp = update["new_comp_size"]
    new_offset = update["new_offset"]
    new_orig = update.get("new_orig_size", entry.orig_size)
    new_paz_size = update.get("new_paz_size")

    # Update PAZ size table in PAMT header if entry was appended
    if new_paz_size is not None:
        paz_count = struct.unpack_from("<I", data, 4)[0]
        paz_index = entry.paz_index
        if paz_index < paz_count:
            table_off = 16
            for i in range(paz_index):
                table_off += 8
                if i < paz_count - 1:
                    table_off += 4
            size_off = table_off + 4  # skip hash, point to size
            old_size = struct.unpack_from("<I", data, size_off)[0]
            # Use the larger of current and new size (multiple entries may append)
            final_size = max(old_size, new_paz_size)
            struct.pack_into("<I", data, size_off, final_size)
            logger.debug("Updated PAMT PAZ[%d] size: %d -> %d",
                         paz_index, old_size, final_size)

    # Find and update the file record (20 bytes: node_ref + offset + comp + orig + flags)
    search = struct.pack("<IIII", entry.offset, entry.comp_size,
                         entry.orig_size, entry.flags)
    pos = data.find(search)
    if pos >= 4:  # at least 4 bytes for node_ref
        struct.pack_into("<I", data, pos, new_offset)
        struct.pack_into("<I", data, pos + 4, new_comp)
        if new_orig != entry.orig_size:
            struct.pack_into("<I", data, pos + 8, new_orig)
        logger.debug("Patched PAMT record for %s: offset %d->%d, comp %d->%d",
                     entry.path, entry.offset, new_offset,
                     entry.comp_size, new_comp)
    else:
        logger.warning("Could not find PAMT record for %s (offset=0x%X, comp=%d)",
                       entry.path, entry.offset, entry.comp_size)


# ── Workers ──────────────────────────────────────────────────────────

def cdumm_to_xml_priority(cdumm_priority: int) -> int:
    """Map CDUMM priority (lower = wins) to xml_patch_handler priority
    (JMM convention: higher = wins, sorted last).

    xml_patch_handler sorts ASC and lets the last item win, so we negate
    the CDUMM value: CDUMM=1 becomes xml-priority=-1 (largest), sorting
    last and winning conflicts, matching the JSON overlay's winning
    order.
    """
    return -int(cdumm_priority or 0)


class _LeftOut(NamedTuple):
    """Why an in-place Apply leaves a mod out."""

    name: str
    priority: int
    reasons: list[tuple[str, str]]      # the file, and the whole reason


class _HeldSignals:
    """Keeps what an in-place Apply says until it is known whether this run
    of it counts: one that has to start again without a mod said it all for
    nothing."""

    NAMES = ("warning", "fetch_needs", "error_occurred", "finished")

    class _One:
        def __init__(self, held: "_HeldSignals", name: str) -> None:
            self._held, self._name = held, name

        def emit(self, *args) -> None:
            self._held.said.append((self._name, args))

    def __init__(self, worker: QObject) -> None:
        self.worker = worker
        self.said: list[tuple[str, tuple]] = []
        self._own = {n: vars(worker)[n] for n in self.NAMES
                     if n in vars(worker)}
        for name in self.NAMES:
            setattr(worker, name, self._One(self, name))

    def let_go(self) -> None:
        for name in self.NAMES:
            delattr(self.worker, name)
            if name in self._own:
                setattr(self.worker, name, self._own[name])
        for name, args in self.said:
            getattr(self.worker, name).emit(*args)


class ApplyWorker(QObject):
    """Background worker for apply operation."""

    progress_updated = Signal(int, str)
    finished = Signal()
    error_occurred = Signal(str)
    # Non-fatal messages surfaced to the GUI as InfoBar.warning so users
    # learn about mount-time extraction fallbacks or silently-empty
    # JSON mod overlays without needing to read the log.
    warning = Signal(str)
    # Byte-patch mods refused for want of an older game version's tables
    # (steam_fetch.plan.FetchNeed dicts): the GUI offers to fetch them.
    fetch_needs = Signal(list)

    def __init__(self, game_dir: Path, vanilla_dir: Path, db_path: Path,
                 force_outdated: bool = False) -> None:
        super().__init__()
        self._game_dir = game_dir
        self._vanilla_dir = vanilla_dir
        self._db_path = db_path
        self._force_outdated = force_outdated
        self._soft_warnings: list[str] = []
        # Set to the CDMods root while an in-place or runtime Apply runs (#458).
        self._inplace_root: Path | None = None
        # In place: the mods this route can't install (id -> why), those
        # out for now because they don't fit beside another (id -> name,
        # priority), and those of them being tried again.
        self._inplace_left: dict[int, _LeftOut] = {}
        self._inplace_beside: dict[int, tuple[str, int]] = {}
        self._inplace_trying: set[int] = set()
        self._inplace_again = False
        self._inplace_faults: list = []
        self._inplace_reverted = False
        #: What the last Apply said about the mods it left out, if any.
        self.inplace_left_out = ""
        self._inplace_file_mods: dict[str, set[int]] = {}
        self._inplace_indexes: list[str] = []
        self._runtime_root: Path | None = None
        self._runtime_spans_206: dict = {}
        self._runtime_ops_206: dict = {}
        self._runtime_f3_206_changes: list = []
        self._runtime_dlc_only: list[dict] = []
        # The words Format 3 mods give for strings of the records they
        # change, for the string tables (format3_207.texts_of).
        self._f3_texts: list[tuple] = []
        # pending_reverts rows, loaded once by _apply (see _pending_revert_rows)
        self._pending_reverts: list | None = None
        # ids of those rows Phase 3 leaves for a later Apply (_pending_rows_held)
        self._pending_held: set[int] = set()

    def run(self) -> None:
        try:
            from cdumm.archive.papgt_manager import game_uses_signed_index
            if game_uses_signed_index(self._game_dir):
                from cdumm.engine import inplace_install as _ip
                from cdumm.engine import runtime_apply as _ra
                try:
                    _ra.check_setting_conflict(self._db_path)
                except _ra.RuntimeApplyRefused as e:
                    logger.warning("Runtime apply refused: %s", e)
                    self.error_occurred.emit(str(e))
                    return
                rt_on = _ra.setting_enabled_in_db(self._db_path)
                ip_on = _ip.setting_enabled_in_db(self._db_path)
                if not rt_on and not ip_on:
                    logger.warning(
                        "Apply refused: game uses a signed archive index")
                    journal = (Path(self._db_path).parent
                               / _ip.INPLACE_DIRNAME / _ip.JOURNAL_NAME)
                    if _ra.has_active_manifest(self._game_dir):
                        msg = _ra.SETTING_OFF_MESSAGE
                    elif journal.exists():
                        msg = _ip.SETTING_OFF_MESSAGE
                    else:
                        msg = _ra.signed_index_message()
                    self.error_occurred.emit(msg)
                    return
                if not rt_on and _ra.has_runtime_state(self._game_dir):
                    # Switching routes: the old manifest would keep
                    # serving files over the archives edited in place.
                    logger.warning(
                        "In-place apply refused: runtime plugin state is "
                        "still on disk")
                    self.error_occurred.emit(
                        _ra.RUNTIME_STATE_CONFLICT_MESSAGE)
                    return
                self._db = Database(self._db_path)
                self._db.initialize()
                try:
                    if rt_on:
                        self._run_runtime_apply()
                    else:
                        self._run_inplace_apply()
                finally:
                    self._db.close()
                return
            self._db = Database(self._db_path)
            self._db.initialize()
            self._apply()
            self._db.close()
        except FileNotFoundError as e:
            # Bug C (Nexus 2026-05-03, Jyoungy13): bare
            # [WinError 2] strings have no path. Surface
            # e.filename so users can see which vanilla file
            # vanished after a game patch.
            logger.error("Apply failed: %s", e, exc_info=True)
            path = getattr(e, "filename", None) or "(unknown path)"
            self.error_occurred.emit(
                f"Apply failed: file not found: {path} ({e})")
        except Exception as e:
            logger.error("Apply failed: %s", e, exc_info=True)
            self.error_occurred.emit(f"Apply failed: {e}")

    # ── Experimental in-place install (signed installs, #458) ──────────

    def _run_inplace_apply(self) -> None:
        """Apply on a signed install by editing entries in place.

        Only reached when the opt-in setting is on. Any previous in-place
        install is reverted to the original bytes first, so the normal
        pipeline below reads an unmodded game. The pipeline then builds
        the modded entries exactly as the overlay route does, and
        ``_inplace_commit`` writes them over their own bytes instead of
        building an overlay. A mod that can't be written that way is left
        out whole (``_inplace_leave_out``) before the first write, and the
        Apply runs again without it.
        """
        from cdumm.engine import inplace_install as _ip
        from cdumm.storage.config import Config as _Config
        root = get_cdmods_root(_Config(self._db), self._game_dir)
        self._inplace_root = root
        lookup = _snapshot_hash_lookup(self._db)
        try:
            for note in _ip.recover(self._game_dir, root):
                self._soft_warnings.append(note)
                self.warning.emit(note)
            # Nothing changed since the last in-place Apply, and every
            # range still holds what it wrote: skip.
            fp_path = root / ".apply_fingerprint"
            st = _ip.journal_status(self._game_dir, root)
            if (st["state"] == _ip.APPLIED and st["entries"]
                    and st["patched"] == st["entries"]
                    and fp_path.exists()
                    and fp_path.read_text(encoding="utf-8").strip()
                    == self._compute_apply_fingerprint()):
                journal = _ip.Journal(root)
                journal.load()
                _ip.check_journal_current(self._game_dir, journal)
                logger.info("In-place apply: already up to date")
                left = self._inplace_left_before()
                if left:        # still not in the game
                    self._inplace_say_left(left)
                self.progress_updated.emit(100, "Already up to date!")
                self.finished.emit()
                return
            if _ip.Journal(root).exists():
                self.progress_updated.emit(
                    1, "Restoring the previous in-place install...")
                _ip.revert_all(self._game_dir, root, lookup)
                self._inplace_reverted = True
                try:
                    fp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except _ip.InplaceRefused as e:
            logger.warning("In-place apply refused: %s", e)
            self.error_occurred.emit(str(e))
            return
        self._inplace_forget_left()
        self._inplace_apply_what_fits()

    def _inplace_apply_what_fits(self) -> None:
        """Run the Apply, and run it again without the mods it had to leave
        out until the rest can be written.

        Half a mod can be worse than none in the game's own archives, and
        what two mods make of one file can't be taken apart afterwards. So
        a mod is left out before anything is built, as if it were off.

        Of mods that don't fit together, the one of lowest priority goes
        first. Any of them may be the one at fault, so before anything is
        written each is tried once more beside those that do fit, the
        highest priority first. (Mods whose changes of size only cancel
        each other out may all be left out.)"""
        from cdumm.engine import inplace_install as _ip
        said_before = list(self._soft_warnings)
        held = _HeldSignals(self)
        try:
            while True:
                self._inplace_again = False
                self._apply()
                done = any(name == "finished" for name, _ in held.said)
                if done and self._inplace_beside:
                    self._inplace_try_next()    # nothing is written yet
                if not self._inplace_again:
                    break
                held.said.clear()
                self._soft_warnings[:] = said_before
                self._inplace_hide_left_out()
            if done and self._inplace_left:
                if _ip.Journal(self._inplace_root).exists():
                    self._inplace_say_left(list(self._inplace_left.values()))
                    self._inplace_mark_left()
                    # what was left out comes before the rest
                    held.said.insert(0, held.said.pop())
                else:       # the mods that stayed have nothing to install
                    held.said = [s for s in held.said if s[0] != "finished"]
                    self._inplace_none_left(self._inplace_none_fit())
        finally:
            self._inplace_left, self._inplace_beside = {}, {}
            self._inplace_trying = set()
            self._inplace_hide_left_out()
            held.let_go()

    def _inplace_none_left(self, e) -> None:
        """No mod can be installed: refuse the Apply with ``e``. When it
        has put back an earlier install it did do what was asked, though,
        such as taking out the last mod that fits."""
        self._inplace_mark_left()
        if self._inplace_reverted:
            self._inplace_say_left(list(self._inplace_left.values()),
                                   others=False)
            self.finished.emit()
        else:
            self._emit_inplace_refusal(e)

    def _inplace_say_left(self, left: list[_LeftOut],
                          others: bool = True) -> None:
        self.inplace_left_out = msg = _inplace_left_out_message(left, others)
        logger.warning("In-place apply: %s", msg)
        self._soft_warnings.append(msg)
        self.warning.emit(msg)

    def _inplace_none_fit(self):
        from cdumm.engine.inplace_install import InplaceRefused
        return InplaceRefused(
            f"{_INPLACE_NOTHING_FITS}\n\n"
            f"{_inplace_left_lines(self._inplace_left.values())}")

    def _inplace_mark_left(self) -> None:
        """Note on the cards of the mods left out that they aren't in the
        game, and why, for the badge and for the next Apply."""
        import json as _json
        import sqlite3
        con = self._db.connection
        try:
            for i, m in self._inplace_left.items():
                con.execute(
                    "UPDATE main.mods SET last_apply_skipped_count = ?, "
                    "last_apply_skip_summary = ? WHERE id = ?",
                    (len(m.reasons), _json.dumps(
                        [{"label": "", "file": file, "in_place": True,
                          # the card says whose it is, and may be renamed
                          "reason": why.removeprefix(f"'{m.name}': ")}
                         for file, why in m.reasons]), i))
            con.commit()
        except sqlite3.Error as e:
            # The game files are right; only the cards aren't. The next
            # Apply mustn't take itself for done and leave it at that.
            logger.warning("In-place apply: no note on the cards of the "
                           "mods left out: %s", e)
            con.rollback()
            (self._inplace_root / ".apply_fingerprint").unlink(
                missing_ok=True)

    def _inplace_left_before(self) -> list[_LeftOut]:
        """The mods the last Apply left out, from ``_inplace_mark_left``."""
        import json as _json

        from cdumm.engine.inplace_install import was_left_out
        out = []
        for name, prio, note in self._db.connection.execute(
                "SELECT name, priority, last_apply_skip_summary FROM mods "
                "WHERE enabled = 1 AND last_apply_skipped_count > 0"):
            if was_left_out(note):
                out.append(_LeftOut(name or "?", prio, [
                    (r["file"], r["reason"]) for r in _json.loads(note)]))
        return out

    def _inplace_forget_left(self) -> None:
        """Take the notes of ``_inplace_mark_left`` off again: this Apply
        finds out anew what fits, or goes another way."""
        from cdumm.engine.inplace_install import LEFT_OUT_MARK
        con = self._db.connection
        ids = con.execute(
            "SELECT id FROM main.mods "
            "WHERE instr(COALESCE(last_apply_skip_summary, ''), ?)",
            (LEFT_OUT_MARK,)).fetchall()
        if not ids:     # an UPDATE locks the database, even of no row
            return
        con.executemany(
            "UPDATE main.mods SET last_apply_skipped_count = 0, "
            "last_apply_skip_summary = NULL WHERE id = ?", ids)
        con.commit()

    def _inplace_hide_left_out(self) -> None:
        """Have every query of this Apply read the mods left out as off.

        A temporary view of this connection stands in front of the ``mods``
        table; the table itself, and what the window shows, stay as they
        are. What must see or change the real rows says ``main.mods``."""
        con = self._db.connection
        con.execute("DROP VIEW IF EXISTS temp.mods")
        left = sorted({*self._inplace_left, *self._inplace_beside})
        if not left:
            return
        ids = ", ".join(str(int(i)) for i in left)
        columns = ", ".join(
            f"CASE WHEN id IN ({ids}) THEN 0 ELSE enabled END AS enabled"
            if name == "enabled" else f'"{name}"'
            for _n, name, *_ in con.execute("PRAGMA main.table_info(mods)"))
        con.execute(f"CREATE TEMP VIEW mods AS SELECT {columns} "
                    f"FROM main.mods")

    def _inplace_refused(self, e) -> None:
        """Have the Apply run again without the mods an in-place refusal
        comes from, or, when it doesn't come from the mods or no other mod
        would be left, report it."""
        first = not self._inplace_left and not self._inplace_beside
        none_fit = self._inplace_leave_out(e)
        if self._inplace_again:
            return
        if none_fit and self._inplace_reverted:
            self.finished.emit()    # _inplace_apply_what_fits says the rest
        elif none_fit:
            self._inplace_none_left(
                e if first and len(e.reasons) <= 8 and all(
                    any(m.name in r for m in self._inplace_left.values())
                    for r in e.reasons)
                else self._inplace_none_fit())
        else:
            self._emit_inplace_refusal(e)

    def _inplace_leave_out(self, e) -> bool:
        """Leave out the mods ``e`` comes from (``_inplace_again`` says
        whether to go on). True when that leaves none."""
        if not e.faults or {f.text for f in e.faults} != set(e.reasons):
            return False
        on = {i: (name or f"mod {i}", prio) for i, name, prio in
              self._db.connection.execute(
                  "SELECT id, name, priority FROM mods "
                  "WHERE enabled = 1 AND mod_type = 'paz'")}
        found = [(f, self._inplace_mods_of(f, on)) for f in e.faults]
        if not all(ids for _f, ids in found):
            return False

        left: dict[int, list[tuple[str, str]]] = {}
        beside: set[int] = set()

        def out(name: str, f, ids: set[int]) -> None:
            """``name`` can't be installed because of ``f``."""
            others = ", ".join(dict.fromkeys(
                f"'{on[i][0]}'" for i in sorted(ids, key=lambda i: on[i][1])
                if on[i][0] != name))
            text = f"'{name}': {f.why}" if f.mod_ids and f.why \
                and not f.every else f"'{name}': {f.file}: {f.why}"
            if others and not f.every:
                text = (f"'{name}': {f.file}, which is also changed by "
                        f"{others}: {f.why}")
            for i, (n, _p) in on.items():
                if n == name:
                    left.setdefault(i, []).append((f.file, text))

        trying = {on[i][0] for i in self._inplace_trying if i in on}
        if trying:
            # Without this one everything fits, so it is the one that
            # doesn't.
            for name in trying:
                mine = [x for x in found
                        if name in {on[i][0] for i in x[1]}] or found
                for f, ids in mine:
                    out(name, f, ids)
        else:
            for f, ids in found:
                names = {on[i][0] for i in ids}
                if f.every or len(names) == 1:
                    for name in names:
                        out(name, f, ids)
            if not left:
                for _f, ids in found:
                    last = on[max(ids, key=lambda i: (on[i][1], -i))][0]
                    beside |= {i for i in ids if on[i][0] == last}
        self._inplace_trying = set()
        for i, reasons in left.items():
            self._inplace_left[i] = _LeftOut(*on[i], reasons)
            logger.warning("In-place apply: again without mod %d: %s",
                           i, "; ".join(why for _file, why in reasons))
        for i in beside:
            self._inplace_beside[i] = on[i]
            logger.info("In-place apply: again without mod %d, which may not "
                        "fit beside another", i)
        if set(on) - set(left) - beside:
            self._inplace_again = True
        elif self._inplace_beside:
            self._inplace_try_next()
        else:
            return True
        return False

    def _inplace_try_next(self) -> None:
        """Put the best of the mods back that went because of another."""
        name = min(self._inplace_beside.values(), key=lambda m: m[1])[0]
        self._inplace_trying = {
            i for i, m in self._inplace_beside.items() if m[0] == name}
        for i in self._inplace_trying:
            del self._inplace_beside[i]
        logger.info("In-place apply: again with %s",
                    sorted(self._inplace_trying))
        self._inplace_again = True

    def _inplace_mods_of(self, fault, on: dict[int, tuple]) -> set[int]:
        """The ids of the mods (of ``on``) a fault comes from. The cards of
        one name are the halves of one mod and go together."""
        # A patch made on a file of a folder another mod adds isn't at
        # fault. Such a file is read from a copy of that folder.
        added_dir = next((
            o["pamt_dir"] for top in self._paz_dir_overrides.values()
            for o in (top, *top["next"])
            if Path(o["stage_root"]).name == fault.added_dir),
            fault.added_dir) if fault.added_dir else ""
        added = self._inplace_file_mods.get(
            f"{added_dir}/0.paz", set()) & set(on)
        ids = added or fault.mod_ids
        if ids:
            names = {on[i][0] for i in ids if i in on}
        else:
            # Names of several mods can be one text ("A, B", "A + B"), and
            # hold a comma themselves.
            def times(name: str, text: str) -> int:
                return len(re.findall(
                    rf"(?:^|(?<=, )|(?<= \+ )){re.escape(name)}"
                    rf"(?=$|, | \+ )", text))
            made = ", ".join(fault.mods)
            seen = {name: times(name, made) for name, _p in on.values()}
            names = {n for n, many in seen.items() if many and not any(
                n != o and times(n, o) and many <= seen[o] for o in seen)}
        return {i for i, (name, _p) in on.items() if name in names}

    def _emit_inplace_refusal(self, e: Exception) -> None:
        """Report an in-place refusal, saying what state the game is in."""
        from cdumm.engine import inplace_install as _ip
        logger.warning("In-place apply refused: %s", e)
        msg = str(e)
        # Some refusals come after bytes were written (the check
        # afterwards failed, or a rollback failed): the journal is
        # still on record then, and the game is not unmodded.
        if _ip.Journal(self._inplace_root).exists():
            msg += ("\n\nCDUMM's in-place install is still on record. "
                    "Use Revert to put the original bytes back, or "
                    + _ip.STEAM_VERIFY_HINT)
        elif getattr(self, "_inplace_reverted", False):
            msg += ("\n\nCDUMM had already put back the mods it "
                    "installed in place earlier, so the game files are "
                    "now unmodded.")
        self.error_occurred.emit(msg)

    def _inplace_check_byte_patches(self, patches: list[dict],
                                    mod_summary: list[dict],
                                    resolver) -> None:
        """Refuse (``InplaceRefused``) the JSON byte patches the in-place
        route can't check: any change to a game 2.06 table that
        ``format3_206`` didn't produce, and inserts or replaces without
        ``original`` bytes anywhere (``inplace_install.byte_patch_refusals``).

        A table is a 2.06 one when its vanilla header reads as a 2.06
        header; the header is found the way the byte patcher finds the
        table (``resolver``). One that can't be read is left to the check
        before writing (``inplace_install.table_write_refusals``), which
        refuses it.
        """
        from cdumm.engine import inplace_install as _ip

        def is_206_table(gf: str) -> bool:
            return _vanilla_table_is_206(gf, resolver)

        seen: set[int] = set()
        unique = []
        for p in patches:
            changes = [c for c in (p.get("changes") or [])
                       if id(c) not in seen and not seen.add(id(c))]
            unique.append({"game_file": p.get("game_file"),
                           "changes": changes})
        names = {m["mod_id"]: m["mod_name"] for m in mod_summary}
        faults: list = []
        reasons = _ip.byte_patch_refusals(
            unique, names, is_206_table, faults)
        if reasons:
            raise _ip.InplaceRefused(
                "In-place install refused, and no game file was changed. "
                "These mods patch bytes CDUMM can't check on this game:",
                reasons, faults)

    def _inplace_commit(self, txn, fingerprint: str) -> None:
        """Write ``self._overlay_entries`` in place (see ``_run_inplace_apply``).

        The overlay route's other outputs (whole files staged in ``txn``,
        PAMT entry updates) have no in-place form, so the mods that make
        one are left out, or refuse the Apply with the files named.
        """
        from cdumm import __version__ as _ver
        from cdumm.engine import inplace_install as _ip
        faults = list(self._inplace_faults)

        def refuse(rel: str, why: str) -> None:
            faults.append(_ip.Fault(
                f"{rel}: {why}", rel, why, every=True,
                mod_ids=tuple(sorted(self._inplace_file_mods.get(rel, ())))))

        for rel in txn.staged_files():
            refuse(rel, "this mod replaces or patches the whole file (not "
                        "one entry), which needs a changed archive index")
        # The entries put into an archive a mod replaces go by themselves
        # once that mod is out.
        for rel in sorted({*self._inplace_indexes, *(
                f"{d}/0.pamt" for d in self._pamt_entry_updates
                if not faults)}):
            refuse(rel, "this mod changes the archive index")
        try:
            if faults:
                raise _ip.InplaceRefused(
                    "In-place install refused, and no game file was "
                    "changed:", dict.fromkeys(f.text for f in faults),
                    faults)
            if not self._overlay_entries:
                logger.info("In-place apply: nothing to install")
                self.progress_updated.emit(
                    100, "No mod changes to install; game files are "
                         "unmodded.")
                self.finished.emit()
                return
            apply_progress.stage(
                f"Planning {len(self._overlay_entries)} in-place "
                f"write(s)", 62)
            writes = _ip.plan_writes(self._game_dir, self._overlay_entries)
            trial = bool(self._inplace_beside)
            report = _ip.apply_writes(
                self._game_dir, self._inplace_root, writes,
                _snapshot_hash_lookup(self._db), cdumm_version=_ver,
                progress=lambda pct, m: apply_progress.stage(m, pct),
                spans_206=getattr(self, "_inplace_spans_206", None),
                dry_run=trial)
        except _ip.InplaceRefused as e:
            self._inplace_refused(e)
            return
        if trial:       # _inplace_apply_what_fits has more mods to try
            self.finished.emit()
            return
        apply_progress.hush()
        logger.info("In-place apply wrote %d entr%s in %s",
                    report["written"],
                    "y" if report["written"] == 1 else "ies",
                    ", ".join(report.get("paz", [])))
        try:
            (self._inplace_root / ".apply_fingerprint").write_text(
                fingerprint, encoding="utf-8")
        except OSError:
            pass
        self.progress_updated.emit(100, "Apply complete!")
        self.finished.emit()

    # ── Experimental runtime plugin install (signed installs, #458) ────

    def _run_runtime_apply(self) -> None:
        """Apply on a signed 2.04+ install by staging loose files under
        ``bin64/cdumm/`` for ``CdummRuntime.asi`` without modifying any game
        archive or index file."""
        from cdumm.engine import runtime_apply as _ra
        from cdumm.storage.config import Config as _Config

        root = get_cdmods_root(_Config(self._db), self._game_dir)
        self._runtime_root = root
        mac_why = _ra.macos_runtime_refusal(self._game_dir)
        if mac_why:
            logger.warning("Runtime apply refused: %s", mac_why)
            self.error_occurred.emit(mac_why)
            return
        try:
            _ra.check_setting_conflict(self._db_path, root)
        except _ra.RuntimeApplyRefused as e:
            logger.warning("Runtime apply refused: %s", e)
            self.error_occurred.emit(str(e))
            return

        # Fast-path: fingerprint matches AND manifest + served files + binaries
        # are intact for this game build.
        try:
            fp_path = root / ".apply_fingerprint"
            if (fp_path.exists()
                    and _ra.has_active_manifest(self._game_dir)
                    and fp_path.read_text(encoding="utf-8").strip()
                    == self._compute_apply_fingerprint()
                    and not _ra.post_apply_issues(self._game_dir)):
                logger.info("Runtime apply: already up to date")
                self.progress_updated.emit(100, "Already up to date!")
                self.finished.emit()
                return
        except Exception as e:
            logger.debug("Runtime fingerprint check failed, continuing: %s", e)

        self._apply()

    def _runtime_check_byte_patches(
        self,
        patches: list[dict],
        mod_summary: list[dict],
        resolver,
    ) -> None:
        """Refuse (``RuntimeApplyRefused``) JSON byte patches that violate
        the runtime plugin safety rules (missing/empty/malformed ``original``,
        raw ``insert``, DLC targets, or unverified edits on 2.06 tables)."""
        from cdumm.engine import runtime_apply as _ra

        mod_names = {
            m["mod_id"]: m["mod_name"]
            for m in mod_summary if "mod_id" in m
        }
        reasons = _ra.byte_patch_refusals(
            patches, mod_names,
            lambda gf: _vanilla_table_is_206(gf, resolver),
        )
        if reasons:
            raise _ra.RuntimeApplyRefused(
                "Runtime plugin install refused, and no game file was changed:",
                reasons,
            )

    def _say_left_out(self, msg: str) -> None:
        logger.warning("Runtime plugin: %s", msg)
        if msg not in self._soft_warnings:
            self._soft_warnings.append(msg)
            self.warning.emit(msg)

    def _leave_out_byte_patches(
        self, synth_data: dict, mod_summary: list[dict], resolver,
        file_deltas: dict[str, list[dict]],
    ) -> tuple[set[int], set[tuple[int, str]]]:
        """Take the byte patches that can't be checked out, by name, so
        they don't refuse every other mod, and with them the patched copies
        their import stored (``_drop_covered_copies``). Returns the ids of
        the mods with nothing left, and the (id, file) taken out."""
        from cdumm.engine import runtime_apply as _ra

        by_id = {m["mod_id"]: m for m in mod_summary}
        gone: set[int] = set()
        taken: set[tuple[int, str]] = set()
        for mid, file, why in _ra.take_unsafe_byte_patches(
                synth_data, lambda gf: _vanilla_table_is_206(gf, resolver)):
            m = by_id.get(mid) or {}
            if not any(mid == i and _ra.same_file(file, f) for i, f in taken):
                self._say_left_out(_ra.left_out(m.get("mod_name"), file, why))
            taken.add((mid, file))
            if m:
                m["targets"] = [t for t in m["targets"] if t != file]
                if not m["targets"]:
                    gone.add(mid)
        for fp in list(file_deltas) if taken else ():
            # A patch may name its file without the folders, and the same
            # mod another of that name in full.
            kept = [d for d in file_deltas[fp] if not any(
                d.get("mod_id") == mid and _ra.same_file(
                    d.get("entry_path"), file) for mid, file in taken)
                or d.get("entry_path") in (
                    by_id.get(d.get("mod_id")) or {}).get("targets", ())]
            if kept:
                file_deltas[fp] = kept
            else:
                del file_deltas[fp]
        return gone, taken

    def _told_files(self) -> Callable[[dict], dict]:
        """This Apply's ``files_told``."""
        if getattr(self, "_files_told", None) is None:
            from cdumm.engine.json_patch_handler import files_told
            self._files_told = files_told(self._game_dir, self._vanilla_dir)
        return self._files_told

    def _hold_patched_copies(
            self, file_deltas: dict[str, list[dict]]) -> None:
        """Take the patched copies JSON mods' imports stored out of
        ``file_deltas``. The patches themselves are made later, every mod's
        on one file together; next to that a copy would win and take the
        other mods' changes with it. ``_use_held_copies`` has the rest."""
        self._held_copies: dict[str, list[dict]] = {}
        self._refused_ids: set[object] = set()
        for fp in list(file_deltas):
            held = _patched_copies(
                self._db, file_deltas[fp], self._remade, self._told_files())
            if not held:
                continue
            self._held_copies[fp] = held
            its = {d["delta_path"] for d in held}
            left = [d for d in file_deltas[fp]
                    if d["delta_path"] not in its]
            if left:
                file_deltas[fp] = left
            else:
                del file_deltas[fp]

    def _use_held_copies(self) -> None:
        """Use the held copies of the files their mod's patches weren't made
        on, such as one whose name several archives have. Not the copy of a
        patch that was refused: it can hold another game version's file."""
        made = [meta["_made_on"] for _, meta in self._overlay_entries
                if "_made_on" in meta]
        held, self._held_copies = getattr(self, "_held_copies", {}), {}
        for fp, rows in held.items():
            rows = [now for d in rows if not any(
                d.get("mod_id") in ids and _is_of(d["_file"], file, patch_of)
                for file, patch_of, ids in made)
                and (now := self._usable_copy(d)) is not None]
            for d in rows:
                # By itself: two mods' copies of a file are put together
                # with what else there is of it, each at its own priority.
                first = len(self._overlay_entries)
                self._compose_file(fp, [d])
                for _, meta in self._overlay_entries[first:]:
                    meta["_patched"] = True
                    meta["_places"] = d.get("_places", [])

    def _remade(self, d: dict
                ) -> tuple[bytes, list[dict] | None, bool] | None:
        """The game's file that the stored copy ``d`` is of, and the changes
        in it: a mod can patch several files of one name. They are ``None``
        when the copy isn't this game's file with them made. Last, whether
        the game's file has the changes already. ``None``: no such file."""
        from cdumm.engine.delta_engine import load_entry_delta
        pamt_dir, path, _ = d["_file"]
        game = self._get_vanilla_entry_content(
            f"{pamt_dir}/0.pamt", str(d.get("entry_path") or path))
        if game is None:
            return None
        copy = load_entry_delta(Path(d["delta_path"]))[0]
        had = False
        for changes in d["_changes"]:
            skipped: list[dict] = []
            now, _ = _with_changes(game, changes, skipped)
            if now == copy:
                return game, changes, had
            had = had or now == game and not skipped
        return game, None, had

    def _usable_copy(self, d: dict) -> dict | None:
        """A held copy without the changes that are switched off. ``None``
        when it isn't this game's file with its mod's changes."""
        from cdumm.engine import runtime_apply as _ra
        from cdumm.engine.delta_engine import load_entry_meta
        _, path, whole = d["_file"]
        had = False
        try:
            got = self._remade(d)
            if got is None:             # nothing to compare it with
                if not d["_off"]:
                    return d
            else:
                game, changes, had = got
                if changes is not None:
                    on = [c for c in changes if not c.get("_off")]
                    body, places = _with_changes(game, on)
                    if len(on) == len(changes):
                        return {**d, "_places": places}
                    if body == game:
                        return None     # what is left changes nothing
                    return {**d, "_places": places, "_merged_content": body, "_merged_metadata": {
                        **load_entry_meta(Path(d["delta_path"])),
                        "delta_hash": _merged_delta_hash(body)}}
        except Exception:
            logger.warning("can't tell whether the copy of %s still fits",
                           path, exc_info=True)
        # Those refused are named, and so is a mod that changes nothing.
        if d.get("mod_id") not in self._refused_ids and not had:
            self._say_left_out(_ra.left_out(
                d.get("mod_name"), whole or path,
                "its changes don't fit the game's file"))
        return None

    def _runtime_take_new(
        self,
        file_path: str,
        new_deltas: list[dict],
        file_deltas: dict[str, list[dict]],
        skip_paths: set[str] | None,
    ) -> None:
        """Serve the files of an archive mods add, the last one that reads
        winning. Those that don't are left out by name."""
        from cdumm.engine import runtime_apply as _ra

        whole = _ra.parse_paz_file_path(file_path) is None
        left: list[dict] = []
        for d in reversed(new_deltas):
            try:
                data = None if whole else Path(d["delta_path"]).read_bytes()
            except OSError as e:
                logger.warning("Runtime plugin: %s", e)
                data = None
            if data is not None and self._runtime_unpack_standalone_paz(
                    file_path, d, data, file_deltas, skip_paths=skip_paths):
                break
            left.append(d)
        self._paz_dir_overrides = _without_overrides(
            getattr(self, "_paz_dir_overrides", None) or {},
            {d["delta_path"] for d in left})
        if len(left) == len(new_deltas) \
                and self._runtime_skip_added_paz(file_path, new_deltas):
            return
        for d in left:
            # collect_paz_dir_overrides may have named it
            corrupt = f"Mod '{d.get('mod_name')}' has a corrupt archive "
            if not any(m.startswith(corrupt) for m in self._soft_warnings):
                self._say_archive_left(d.get("mod_name"), file_path)

    def _say_archive_left(self, mod: str | None, file_path: str,
                          stale: Exception | None = None,
                          why: str = "") -> None:
        from cdumm.engine import runtime_apply as _ra
        if stale is not None:
            msg = f"Mod '{mod or '(unknown mod)'}' was skipped for {stale}"
        else:
            msg = _ra.left_out(
                mod, file_path,
                _ra.WHY_DLC if _ra.is_dlc_path(file_path) else why or (
                    _ra.WHY_ARCHIVE if _ra.parse_paz_file_path(file_path)
                    else _ra.WHY_WHOLE_FILE))
        self._say_left_out(msg)

    def _runtime_take_modified(
        self,
        file_path: str,
        deltas: list[dict],
        file_deltas: dict[str, list[dict]],
    ) -> None:
        """Serve the files mods change in one of the game's archives.

        Each mod's archive is read by itself, with its own index: built on
        top of each other, one that is damaged, for another game build or
        of another size would take the others with it. Copies of one file
        are put together then (``_one_copy_each``). An archive that doesn't
        read is left out by name."""
        singles = [d for d in deltas if d.get("entry_path")]
        if singles:             # they go to self._overlay_entries
            self._compose_file(file_path, singles)
        by_mod: dict[object, list[dict]] = {}
        for d in deltas:
            if not d.get("entry_path"):
                by_mod.setdefault(_mod_key(d), []).append(d)
        first = len(self._overlay_entries)
        game_copies: dict[str, bytes] = {}
        for mod, rows in by_mod.items():
            before = len(self._overlay_entries)
            index = [d for d in file_deltas.get(
                f"{file_path.rpartition('/')[0]}/0.pamt", ())
                if _mod_key(d) == mod and not d.get("_skipped")]
            fault = self._runtime_take_archive(
                file_path, rows, file_deltas, game_copies)
            # a row or an index found damaged has been named already
            if fault and not any(d.get("_skipped") for d in (*rows, *index)):
                self._say_archive_left(
                    rows[0].get("mod_name"), file_path, *fault)
            sparse = all(map(_is_sparse, rows))
            for _, meta in self._overlay_entries[before:]:
                meta["_sparse"] = sparse
                _made_by(meta, rows[0])
        self._overlay_entries[first:] = self._one_copy_each(
            file_path, self._overlay_entries[first:], game_copies)

    def _one_copy_each(
        self,
        file_path: str,
        entries: list[tuple[bytes, dict]],
        game_copies: dict[str, bytes],
    ) -> list[tuple[bytes, dict]]:
        """``entries``, unpacked from several mods' copies of one archive of
        the game, with one copy of each file.

        Byte changes of a few places are put together with each other and
        with the best copy a mod ships whole, each number or word by the mod
        with the higher priority. Where they don't go together the best mod's copy is
        used, and the others are told. A texture the game can't be given
        goes on by itself (``_leave_out_broken_textures``).
        """
        from cdumm.engine import runtime_apply as _ra

        by_path: dict[str, list[tuple[bytes, dict]]] = {}
        for body, meta in entries:
            by_path.setdefault(meta["full_path"], []).append((body, meta))
        out: list[tuple[bytes, dict]] = []
        lost: dict[tuple[str, str], list[str]] = {}
        for path, copies in by_path.items():
            if len(copies) > 1 and path.endswith(".dds"):
                broken = [c for c in copies if _ra.texture_reason(c[0])]
                for _, meta in broken:
                    meta.pop("_sparse", None)
                out += broken
                copies = [c for c in copies
                          if not any(c is b for b in broken)]
            sparse = [m.pop("_sparse", False) for _, m in copies]
            if len(copies) < 2 or is_table_path(path) \
                    or is_header_path(path) \
                    or self._is_texture_list(path, file_path):
                out += copies       # those are merged by what they hold
                continue
            first, *rest = sorted(range(len(copies)), key=lambda i: (
                copies[i][1].get("priority", 10_000), -i))
            game = game_copies.get(path)
            body, use, unused = copies[first][0], [first], []
            for i in rest:
                both = None
                if game is not None and (
                        sparse[i] or all(sparse[k] for k in use)):
                    under = copies[i][0]
                    for k in () if _ra.is_text_path(path) else use:
                        under, _ = _ra.beside_file(
                            under, copies[k][0], body, game, path)
                    both = _ra.with_changed_bytes(under, body, game, path, ())
                if both is None:
                    unused.append(i)
                else:
                    body = both
                    use.append(i)
            names = [str(copies[i][1].get("mod_name") or "") for i in use]
            out.append((body, {
                **copies[first][1],
                "_in": [m for i in use for m in _ra.mods_in(copies[i][1])],
                "mod_name": ", ".join(filter(None, dict.fromkeys(names)))}))
            for i in unused:
                if copies[i][0] not in (body, *(copies[k][0] for k in use)):
                    lost.setdefault((
                        str(copies[i][1].get("mod_name") or ""),
                        names[0] or "?"), []).append(path)
        for (mod, by_mod), paths in lost.items():
            more = f" (+{len(paths) - 3})" if len(paths) > 3 else ""
            self._say_left_out(_ra.left_out(
                mod, ", ".join(paths[:3]) + more,
                f"'{by_mod}' has a file or folder of the same name and a "
                f"higher priority"))
        return out

    def _runtime_take_archive(
        self,
        file_path: str,
        rows: list[dict],
        file_deltas: dict[str, list[dict]],
        game_copies: dict[str, bytes],
    ) -> tuple[Exception | None, str] | None:
        """Unpack the files one mod's ``rows`` change in an archive. ``(the
        other-build reason, why)`` when it can't be."""
        from cdumm.engine import runtime_apply as _ra

        before = len(self._overlay_entries)
        body = self._big_full_copy(rows)
        if body is None:
            body = self._compose_file(file_path, rows)
        if body is None:
            return None if len(self._overlay_entries) > before \
                else (None, _ra.WHY_NO_ARCHIVE)
        ok, stale = self._runtime_unpack_modified_paz(
            file_path, rows, body, file_deltas, game_copies)
        return None if ok else (stale, "")

    @staticmethod
    def _big_full_copy(rows: list[dict]) -> bytes | None:
        """The archive one mod ships whole, without reading the game's
        (900 MB and more) for nothing."""
        if len(rows) != 1 or rows[0].get("entry_path"):
            return None
        try:
            with open(rows[0]["delta_path"], "rb") as f:
                if f.read(4) == b"FULL" \
                        and os.fstat(f.fileno()).st_size > 50 * 1024 * 1024:
                    return f.read()
        except OSError:
            pass
        return None

    def _runtime_unpack_standalone_paz(
        self,
        file_path: str,
        paz_delta: dict,
        paz_bytes: bytes,
        file_deltas: dict[str, list[dict]],
        *,
        skip_paths: set[str] | None = None,
    ) -> bool:
        """Unpack a standalone ``NNNN/I.paz`` + ``NNNN/0.pamt`` mod into
        ``self._overlay_entries`` for the runtime plugin route.

        Returns ``True`` when the archive was unpacked cleanly (or every entry
        was already handed off to Phase 1a via ``skip_paths``) so the caller
        doesn't leave it out. Returns ``False`` when it can't be read.
        """
        from cdumm.engine import runtime_apply as _ra

        parsed = _ra.parse_paz_file_path(file_path)
        if parsed is None:
            return False
        dir_name, paz_index = parsed
        pamt_deltas = [
            d for d in file_deltas.get(f"{dir_name}/0.pamt", [])
            if d.get("is_new")
        ]
        if not pamt_deltas:
            logger.warning(
                "Runtime plugin: standalone %s has no sibling %s/0.pamt; "
                "cannot unpack entries",
                file_path, dir_name,
            )
            return False

        mod_name = str(paz_delta.get("mod_name") or "")
        pamt_delta = next(
            (d for d in reversed(pamt_deltas)
             if _mod_key(d) == _mod_key(paz_delta)), None)
        if pamt_delta is None:      # another mod's would misread it
            logger.warning("Runtime plugin: %s (%s) has no index of its own",
                           file_path, mod_name or "?")
            return False
        pamt_bytes = pamt_delta.get("_rewritten_bytes")
        if pamt_bytes is None:
            pamt_src = Path(pamt_delta["delta_path"])
            if not pamt_src.is_file():
                return False
            try:
                pamt_bytes = pamt_src.read_bytes()
            except OSError as e:
                logger.warning(
                    "Runtime plugin: cannot read sibling PAMT %s: %s",
                    pamt_src, e,
                )
                return False

        try:
            unpacked, skipped = _ra.unpack_standalone_paz_entries(
                pamt_bytes,
                paz_bytes,
                paz_index=paz_index,
                pamt_dir=dir_name,
                mod_name=mod_name,
                priority=paz_delta.get("priority", 0),
                skip_paths=skip_paths,
                held=(held := []),
            )
        except Exception as e:
            logger.warning(
                "Runtime plugin: failed to unpack standalone archive %s (%s): %s",
                file_path, mod_name or "?", e,
            )
            return False

        if not unpacked and skipped == 0:
            logger.warning(
                "Runtime plugin: standalone archive %s (%s) contained 0 entries",
                file_path, mod_name or "?",
            )
            return False

        for _, meta in (*unpacked, *held):
            _made_by(meta, paz_delta)
        self._overlay_entries.extend(unpacked)
        self._json_bases = [*getattr(self, "_json_bases", ()), *held]
        logger.info(
            "Runtime plugin: unpacked %d entr%s from standalone archive %s "
            "(%s%s)",
            len(unpacked),
            "y" if len(unpacked) == 1 else "ies",
            file_path,
            mod_name or "?",
            f", {skipped} layered by JSON" if skipped else "",
        )
        return True

    def _without_lower(self, overrides: dict[str, dict], synth: dict,
                       mods: list[dict]) -> dict[str, dict]:
        """``overrides`` without the files of an archive on which a patch for
        the game's file would take the archive's values, lose its own, or land
        elsewhere. It is made on the game's then, and both are put together by
        their priority (``_join_archives``)."""
        from cdumm.engine import runtime_apply as _ra
        from cdumm.engine.json_patch_handler import _extract_from_paz

        rank = {m["mod_id"]: m["priority"] for m in mods}
        out = dict(overrides)
        self._joined: set[str] = set()
        for p in synth.get("patches") or ():
            file, changes = p.get("game_file"), p.get("changes") or []
            ov = overrides.get(file)
            if ov is None or not _is_plain_file(file):
                continue
            above = min((rank.get(c.get("_source_mod_id"), 10_000)
                         for c in changes), default=10_000) < ov["priority"]
            game = self._game_file(_ra.normalize_game_path(file))
            try:
                its = bytes(_extract_from_paz(ov["entry"]))
                if not game:
                    continue
                no: list[dict] = []
                body, places = _with_changes(game, changes, no)
                if no:
                    continue            # made for the archive's file
                two = (its, body) if above else (body, its)
                both = None if places is None else _ra.with_changed_bytes(
                    *two, game, file, places)
                made, at = _with_changes(its, changes, no)
                if both is not None:
                    better = bool(no) or both != made
                elif above:
                    better = bool(no)
                else:       # what fits may stay, if it is what a join makes
                    some = bytearray(game)
                    for start, end in at or ():
                        some[start:end] = body[start:end]
                    better = not at or not set(at) <= set(places or ()) \
                        or made != _ra.with_changed_bytes(
                            bytes(some), its, game, file, at)
                if better:
                    self._joined.add(_ra.normalize_game_path(file))
                    del out[file]
            except Exception as e:  # noqa: BLE001 - named where it is used
                logger.warning("%s not compared: %s", file, e)
        return out

    def _join_archives(self) -> None:
        """Give an added archive's copy of a file whose patch was made on the
        game's (``_without_lower``) the place of that, to be put together."""
        from cdumm.engine import runtime_apply as _ra
        if not getattr(self, "_joined", None):
            return
        cache = self._whole_paths()
        by_path: dict[str, list[dict]] = {}
        for _, meta in self._overlay_entries:
            full, why = _ra.resolve_full_game_path(
                self._game_dir, str(meta.get("pamt_dir") or ""),
                str(meta.get("full_path") or meta.get("entry_path") or ""),
                cache)
            if not why and full in self._joined:
                by_path.setdefault(full, []).append(meta)
        for metas in by_path.values():
            made = next((m for m in metas if _is_made(m)), None)
            for m in metas if made else ():
                m.update({k: made[k] for k in (
                    "pamt_dir", "entry_path", "full_path") if k in made})

    def _take_json_bases(self, entries: list[tuple[bytes, dict]]) -> None:
        """The files of added archives the patched ``entries`` were made on
        aren't served besides. A patched one gets the path of its file: it
        was read from a copy of the archive, whose folder the game doesn't
        know."""
        from cdumm.engine.runtime_apply import mods_in, normalize_game_path
        left = getattr(self, "_json_bases", ())
        folder = {Path(o["stage_root"]).name: o["pamt_dir"]
                  for top in self._paz_dir_overrides.values()
                  for o in (top, *top["next"])}
        for _, meta in entries:
            path = meta.get("entry_path", "")
            if is_table_path(path) or is_header_path(path):
                its = [b for b in left if _same_target(
                    b[1].get("flat_path") or b[1]["entry_path"], path)]
            else:       # of the archive it was made on, or the game's file
                if folder.get(meta.get("pamt_dir")) is None:
                    continue
                made_on = (folder[meta["pamt_dir"]], normalize_game_path(path))
                # Only the best mod's archive was held back. When that is
                # damaged, the next one's file is among the others.
                its = [b for b in (*left, *self._overlay_entries)
                       if (b[1].get("pamt_dir"), b[1].get("full_path"))
                       == made_on]
                self._overlay_entries = [
                    b for b in self._overlay_entries
                    if not any(b is one for one in its)]
            if not its:
                continue
            top = min(its, key=lambda b: b[1].get("priority", 10_000))[1]
            meta["_in"] = [*mods_in(meta), *mods_in(top)]
            meta["_made_on_mod"] = {mod for mod, _, _ in mods_in(top)}
            # another of that name in another folder is another file
            left = [b for b in left
                    if b[1]["full_path"] != top["full_path"]]
            for k in ("pamt_dir", "entry_path", "full_path"):
                meta[k] = top[k]
        self._json_bases = list(left)

    def _runtime_skip_added_paz(
        self, file_path: str, deltas: list[dict],
    ) -> bool:
        """Skip, by mod name, an archive added to one of the game's own
        folders (``0008/1.paz``) that couldn't be unpacked.

        An import stores such an archive as a folder of its own now;
        earlier CDUMM versions stored it under the game folder's number,
        and staging that made the plan refuse every mod. Returns ``False``
        when the folder isn't one of the game's.
        """
        from cdumm.engine import runtime_apply as _ra

        parsed = _ra.parse_paz_file_path(file_path)
        if parsed is None or not any(
                (root / parsed[0] / "0.pamt").is_file()
                for root in (self._game_dir, self._vanilla_dir)):
            return False
        for name in dict.fromkeys(str(d.get("mod_name") or "") for d in deltas):
            msg = (
                f"Mod '{name or '(unknown mod)'}' was skipped for "
                f"{file_path}: it adds this archive to one of the game's "
                f"own folders, and an older CDUMM version stored it in a "
                f"way that can't be installed. Import the mod again")
            logger.warning("Runtime plugin: %s", msg)
            self._soft_warnings.append(msg)
            self.warning.emit(msg)
        return True

    def _runtime_unpack_modified_paz(
        self,
        file_path: str,
        mod_deltas: list[dict],
        paz_bytes: bytes,
        file_deltas: dict[str, list[dict]],
        game_copies: dict[str, bytes] | None = None,
    ) -> tuple[bool, Exception | None]:
        """Diff a whole-file modified vanilla PAZ (bsdiff / FULL_COPY / SPRS)
        against vanilla and append its changed/added entries to
        ``self._overlay_entries`` for the runtime plugin route.

        Returns whether it unpacked, and the reason when it was made for
        another game build.
        """
        from cdumm.engine import runtime_apply as _ra
        from cdumm.engine.stale_archive import StaleArchiveError

        parsed = _ra.parse_paz_file_path(file_path)
        if parsed is None:
            return False, None
        dir_name, paz_index = parsed
        pamt_path = f"{dir_name}/0.pamt"
        raw_pamt_deltas = file_deltas.get(pamt_path, [])
        # A mod whose patch of this archive was damaged isn't in
        # paz_bytes. Its index would misread them, and its place in the
        # load order isn't theirs.
        mod_deltas = [d for d in mod_deltas if not d.get("_skipped")]
        if not mod_deltas:
            return True, None
        # The archive is read with the index of the mod that ships it, or
        # the game's. An index another mod ships points into its own
        # archive, or the game's (index-only,
        # _runtime_unpack_pamt_only); read with it, this one is misread.
        archive_mods = {_mod_key(d) for d in mod_deltas}
        raw_pamt_deltas = [d for d in raw_pamt_deltas
                           if _mod_key(d) in archive_mods]
        if any(d.get("_skipped") for d in raw_pamt_deltas):
            return False, None      # its own index is damaged
        byte_pamt = [
            d for d in raw_pamt_deltas
            if not d.get("entry_path") and not d.get("is_new")
        ]
        new_pamt = [d for d in raw_pamt_deltas if d.get("is_new")]

        mod_pamt_bytes: bytes | None = None
        if new_pamt and not byte_pamt:
            last_pamt = new_pamt[-1]
            mod_pamt_bytes = last_pamt.get("_rewritten_bytes")
            if mod_pamt_bytes is None:
                src = Path(last_pamt["delta_path"])
                if src.is_file():
                    try:
                        mod_pamt_bytes = src.read_bytes()
                    except OSError:
                        return False, None
        elif byte_pamt:
            mod_pamt_bytes = self._compose_pamt(
                pamt_path, dir_name, byte_pamt, [])
            if mod_pamt_bytes is None \
                    or any(d.get("_skipped") for d in byte_pamt):
                return False, None

        # Lowest priority number = highest CDUMM precedence.
        sorted_mods = sorted(
            mod_deltas, key=lambda d: d.get("priority", 10_000))
        mod_names = list(dict.fromkeys(
            str(d.get("mod_name") or "").strip()
            for d in sorted_mods if d.get("mod_name")
        ))
        mod_name = ", ".join(mod_names)
        priority = (
            sorted_mods[0].get("priority", 0) if sorted_mods else 0
        )

        shipped_paz = {
            p[1] for p, rows in ((_ra.parse_paz_file_path(fp), rows)
                                 for fp, rows in file_deltas.items())
            if p is not None and p[0] == dir_name
            and any(_mod_key(d) in archive_mods for d in rows)
        }
        try:
            unpacked = _ra.unpack_modified_paz_entries(
                self._game_dir,
                self._vanilla_dir,
                dir_name,
                paz_index,
                paz_bytes,
                mod_pamt_bytes,
                mod_name=mod_name,
                priority=priority,
                shipped_paz=shipped_paz,
                game_copies=game_copies,
            )
        except StaleArchiveError as e:
            # Serving it would put files the game updated back to the
            # mod author's copies.
            return False, e
        except Exception as e:
            logger.warning(
                "Runtime plugin: failed to unpack modified archive %s (%s): %s",
                file_path, mod_name or "?", e,
            )
            return False, None

        self._overlay_entries.extend(unpacked)
        logger.info(
            "Runtime plugin: unpacked %d changed/added entr%s from modified "
            "archive %s (%s)",
            len(unpacked),
            "y" if len(unpacked) == 1 else "ies",
            file_path,
            mod_name or "?",
        )
        return True, None

    def _runtime_unpack_pamt_only(
        self,
        file_path: str,
        deltas: list[dict],
        file_deltas: dict[str, list[dict]],
    ) -> None:
        """Serve or skip each mod's ``NNNN/0.pamt`` that comes without an
        archive of that mod's own in the folder (an index-only mod).

        An index shipped with the mod's archive is read by the archive's
        unpacker. An index alone can only point into the game's own
        archives: :func:`runtime_apply.unpack_pamt_only_entries` serves the
        files it points somewhere else. One for a folder the game doesn't
        have points at nothing, and one made for another game build at the
        wrong bytes. Such a mod is skipped by name and the others install:
        nothing of its index is served, and mods imported by older CDUMM
        versions can hold such a row (the index of an archive the import
        left out for its size).
        """
        from cdumm.engine import runtime_apply as _ra
        from cdumm.engine.stale_archive import StaleArchiveError

        dir_name = file_path.split("/", 1)[0]
        mods_with_paz = {
            _mod_key(d)
            for fp, ds in file_deltas.items()
            if (p := _ra.parse_paz_file_path(fp)) is not None
            and p[0] == dir_name
            for d in ds
        }
        by_mod: dict[object, list[dict]] = {}
        for d in deltas:
            if _mod_key(d) not in mods_with_paz:
                by_mod.setdefault(_mod_key(d), []).append(d)

        def _skip(name: str, why: str) -> None:
            msg = f"Mod '{name or '(unknown mod)'}' was skipped for {why}"
            logger.warning("Runtime plugin: %s", msg)
            self._soft_warnings.append(msg)
            self.warning.emit(msg)

        game_pamt = self._game_dir / dir_name / "0.pamt"
        for mod_ds in by_mod.values():
            name = str(mod_ds[0].get("mod_name") or "")
            who = name or "a mod"
            if _ra.is_dlc_path(file_path):
                self._say_archive_left(name, file_path)
                continue
            if not game_pamt.is_file() and not (
                    self._vanilla_dir / dir_name / "0.pamt").is_file():
                _skip(
                    name,
                    f"{file_path}: this mod ships an archive index "
                    f"for a folder your game doesn't have, with no archive "
                    f"(.paz) for it to point into, so there is nothing to "
                    f"install. The download is incomplete, or the mod needs "
                    f"files from another mod or game version")
                continue
            new = [d for d in mod_ds if d.get("is_new")]
            pamt_bytes = None
            if new:
                src = Path(new[-1]["delta_path"])
                try:
                    pamt_bytes = src.read_bytes()
                except OSError as e:
                    logger.warning("Runtime plugin: cannot read %s: %s", src, e)
            else:
                pamt_bytes = self._compose_file(file_path, mod_ds)
            if pamt_bytes is None:
                _skip(
                    name,
                    f"{file_path}: CDUMM couldn't rebuild this mod's "
                    f"archive index from its stored change. Re-import the mod")
                continue
            try:
                unpacked = _ra.unpack_pamt_only_entries(
                    self._game_dir, self._vanilla_dir, dir_name, pamt_bytes,
                    mod_name=name,
                    priority=min(d.get("priority", 10_000) for d in mod_ds),
                )
            except (StaleArchiveError, ValueError, OSError) as e:
                _skip(name, str(e))
                continue
            if not unpacked:
                logger.info(
                    "Runtime plugin: index-only %s (%s) points every file "
                    "where the game's own index does; nothing to serve",
                    file_path, who)
                continue
            for _, meta in unpacked:
                _made_by(meta, mod_ds[0])
            self._overlay_entries.extend(unpacked)
            logger.info(
                "Runtime plugin: served %d file(s) the index-only %s (%s) "
                "points at other data in the game's archives",
                len(unpacked), file_path, who)

    def _runtime_commit(self, txn, fingerprint: str) -> None:
        """Commit ``self._overlay_entries`` into ``bin64/cdumm/`` atomically
        and never touch any game archive or index file."""
        from cdumm.engine import runtime_apply as _ra
        from cdumm.storage.config import Config as _Config

        apply_progress.stage(
            f"Checking {len(self._overlay_entries)} changed file(s)", 62)
        staged_whole = list(getattr(txn, "_staged_files", ()))
        pamt_updates = list(getattr(self, "_pamt_entry_updates", {}).keys())
        # String tables live under a per-language folder from game 2.07
        # (gamedata/stringtable/binary__/<lang>/); serve a translation under
        # the folder of the language this player's game loads. This replaces
        # the PAMT rewrite of _apply_language_redirect on this route.
        from cdumm.engine.language import retarget_paloc_entries
        self._overlay_entries, _lang_notes = retarget_paloc_entries(
            self._overlay_entries, self._runtime_user_group())
        for _note in _lang_notes:
            # Every note is shown: a table moved to the player's language
            # replaces that language's text, and one mod's table hiding
            # another's is a conflict the player should see.
            logger.info("Runtime plugin: %s", _note)
            self._soft_warnings.append(_note)
            self.warning.emit(_note)
        _left: list[str] = []
        try:
            planned = _ra.plan_runtime_entries(
                self._game_dir,
                self._overlay_entries,
                staged_whole_files=staged_whole,
                pamt_updates=pamt_updates,
                spans_206=self._runtime_spans_206,
                ops_206=getattr(self, "_runtime_ops_206", None),
                left_out_msgs=_left,
                path_cache=self._whole_paths(),
            )
            for _msg in _left:
                self._say_left_out(_msg)
            self._say_lost_copies(planned, _left)
            apply_progress.stage("Checking the DLC's copies of the tables")
            planned, dlc_notes = _ra.add_dlc_mirrors(
                self._game_dir,
                planned,
                getattr(self, "_runtime_f3_206_changes", ()),
                getattr(self, "_runtime_ops_206", None),
            )
            planned = sorted(
                [*planned, *_ra.plan_dlc_only_tables(
                    self._game_dir, getattr(self, "_runtime_dlc_only", ()))],
                key=lambda e: e.game_path)
            auto_loader = _Config(self._db).get("asi_auto_install_loader") != "false"
            report = _ra.apply_runtime_entries(
                self._game_dir,
                planned,
                auto_install_loader=auto_loader,
                progress=lambda pct, m: apply_progress.stage(m, pct),
            )
        except _ra.RuntimeApplyRefused as e:
            logger.warning("Runtime apply refused: %s", e)
            self.error_occurred.emit(str(e))
            return

        apply_progress.hush()
        logger.info(
            "Runtime plugin commit complete: %d file(s), %d texture(s), "
            "pathc=%s, removed_stale=%d",
            report.get("written", 0),
            report.get("dds", 0),
            report.get("pathc", False),
            report.get("removed_stale", 0),
        )
        for note in dlc_notes:
            logger.info("Runtime plugin apply summary: DLC mirror: %s", note)

        # Save fingerprint only when we actually committed entries or reverted
        # cleanly without warnings, so a failed Format 3 / skipped JSON apply
        # isn't falsely cached as up-to-date.
        try:
            fp_path = self._runtime_root / ".apply_fingerprint"
            if planned or not self._soft_warnings:
                fp_path.write_text(fingerprint, encoding="utf-8")
            elif fp_path.exists():
                fp_path.unlink()
        except Exception:
            pass

        done = "Apply complete!"
        if dlc_notes:
            n = len(dlc_notes)
            copies = f"{n} DLC table cop{'y' if n == 1 else 'ies'}"
            done += f" (value edits also mirrored onto {copies})"
            # Tell the user: CDUMM serves a file no mod named.
            self.warning.emit(
                f"CDUMM also serves {copies} with the same value edits, "
                f"because the game loads them too and they hold the edited "
                f"records:\n" + "\n".join(f"- {note}" for note in dlc_notes))
        self.progress_updated.emit(100, done)
        self.finished.emit()

    def _without_empty_files(self, file_path: str,
                             deltas: list[dict], *, every: bool
                             ) -> list[dict]:
        """``deltas`` less the empty (0-byte) files, which are named. Before
        one mod's copy of a file is chosen, so another mod's isn't lost to
        an empty one. A file only one mod has is opened here with ``every``
        alone: ``_leave_out_empty_files`` sees it later without a second
        read."""
        from cdumm.engine.delta_engine import load_entry_delta
        if getattr(self, "_runtime_root", None) is None \
                and getattr(self, "_inplace_root", None) is None:
            return deltas
        kept: list[dict] = []
        copies = Counter(d.get("entry_path") for d in deltas)
        for d in deltas:
            stored = d.get("delta_path")
            if not (every or d.get("force_inplace")
                    or copies[d.get("entry_path")] > 1):
                kept.append(d)
                continue
            try:
                if stored and d.get("_merged_content") is None \
                        and os.path.getsize(stored) < 4096:
                    body, meta = load_entry_delta(Path(stored))
                    if not body:
                        self._say_empty_file(
                            d.get("mod_name"), meta.get("pamt_dir")
                            or file_path.split("/")[0], d["entry_path"])
                        continue
            except Exception:   # damaged: named where it is loaded
                logger.debug("not read: %s", stored, exc_info=True)
            kept.append(d)
        return kept

    def _leave_out_empty_files(self) -> None:
        """Take the empty (0-byte) files mods ship out of the overlay, by
        name. A signed game can't be given one: the plans of both routes
        refuse it, and every other mod with it."""
        if self._runtime_root is None and self._inplace_root is None:
            return
        kept: list[tuple[bytes, dict]] = []
        for body, meta in self._overlay_entries:
            if len(body):
                kept.append((body, meta))
                continue
            self._say_empty_file(
                meta.get("mod_name"), meta.get("pamt_dir"),
                meta.get("full_path") or meta.get("entry_path"))
        self._overlay_entries = kept

    def _say_empty_file(self, mod: str | None, folder: str | None,
                        path: str | None) -> None:
        where = f"{folder or '?'}/{path or '?'}"
        msg = (f"'{mod or '?'}' was installed without {where}: the mod's "
               f"copy of this file is empty (0 bytes).")
        logger.warning("%s", msg)
        if msg not in self._soft_warnings:
            self._soft_warnings.append(msg)
            self.warning.emit(msg)

    def _make_vanilla_source_resolver(self):
        """Wire :func:`resolve_vanilla_source` to this worker's state.

        Emits :attr:`warning` once per distinct archive that falls back
        to the hash-verified live PAZ, so users see the self-heal
        instead of silently depending on it.
        """
        from cdumm.engine.snapshot_manager import SnapshotManager
        snapshot_mgr = SnapshotManager(self._db)
        warned_once: set[str] = set()

        def _warn(msg: str) -> None:
            # resolve_vanilla_source now passes complete sentences for
            # both the self-heal path and the cross-layer base path.
            # This used to prepend "Vanilla backup missing for X, ..."
            # to whatever the caller passed, which produced grammatical
            # nonsense when the cross-layer call site passed a
            # complete sentence (scottykyzer Nexus 2026-05-09 with
            # 'Better Unique Gears' on iteminfo.pabgb v3.2.13).
            if msg in warned_once:
                return
            warned_once.add(msg)
            logger.warning("mount-time: %s", msg)
            self._soft_warnings.append(msg)
            self.warning.emit(msg)

        # #145 cross-layer override map was already built at _apply()
        # start (so Phase 1 can skip direct-staging overridden files).
        # Read it from self here; don't re-collect.
        if not hasattr(self, "_paz_dir_overrides"):
            _fallback_warn_before = len(self._soft_warnings)
            self._paz_dir_overrides = collect_paz_dir_overrides(
                self._db, warnings_out=self._soft_warnings)
            for _w in self._soft_warnings[_fallback_warn_before:]:
                self.warning.emit(_w)

        def resolver(game_file: str):
            return resolve_vanilla_source(
                game_file, self._vanilla_dir, self._game_dir,
                snapshot_mgr, warn_callback=_warn,
                paz_dir_overrides=self._paz_dir_overrides,
                runtime_mode=(self._runtime_root is not None),
            )
        return resolver

    def _paz_dir_file_paths_to_skip(self) -> set[str]:
        """Return `NNNN/0.paz` + `NNNN/0.pamt` file_paths whose content
        is being layered via the cross-layer override path and should
        NOT be staged directly in Phase 1. These mods' entries flow
        into the overlay with JSON patches applied on top.
        """
        to_skip: set[str] = set()
        for ov in (getattr(self, "_paz_dir_overrides", None) or {}).values():
            to_skip.add(f"{ov['pamt_dir']}/0.paz")
            to_skip.add(f"{ov['pamt_dir']}/0.pamt")
        return to_skip

    def _warn_entr_load_failure(self, d: dict, exc: Exception) -> None:
        """Surface a user-visible warning when an entry delta can't be
        loaded (missing ENTRY_MAGIC, truncated file, decode failure).

        Bug D (Nexus 2026-05-03, Torie1985): Barber Unlocked's
        customizationcolorpalette.xml.entr lacked the 'ENTR' magic
        header so load_entry_delta raised ValueError; apply caught
        the exception, logged to logger only, and silently continued.
        The user saw zero errors and zero in-game effect.

        The fix: emit to self.warning AND log, so users see an
        actionable message in the GUI / CLI and know to re-import
        the mod (typical cause: legacy import format or file system
        corruption since import).
        """
        mod_name = d.get("mod_name") or "(unknown mod)"
        delta_path = d.get("delta_path", "?")
        msg = (
            f"Mod '{mod_name}' has a corrupt entry delta — "
            f"re-import the mod to regenerate it. "
            f"Affected file: {delta_path}. Error: {exc}"
        )
        logger.warning(
            "Entry delta load failed for %s (%s): %s",
            mod_name, delta_path, exc)
        if hasattr(self, "_soft_warnings"):
            self._soft_warnings.append(msg)
        try:
            self.warning.emit(msg)
        except Exception:
            pass

    def _stage_with_pamt_tracking(
        self, txn, file_path: str, data: bytes,
        modified_pamts: dict[str, bytes],
    ) -> None:
        """Stage a file via the transactional IO and, when the path is
        a .pamt, also record the bytes in modified_pamts so PapgtManager.
        rebuild() hashes the staged bytes instead of the stale on-disk
        copy.

        Bug A (Nexus 2026-05-03): michael2k + timelesscjing reported
        post-apply verification mismatches on 0009 / 0015 PAMT entries
        after game patch 1.05.00. Mods that ship complete PAMTs as
        is_new entries (or as FULL_COPY deltas) were going through
        stage_file call sites that didn't update modified_pamts. Result:
        PAPGT entry held the hash of the pre-apply PAMT (whatever was
        on disk), but commit then replaced it with the mod's bytes —
        hash mismatch every time.

        All stage_file calls that may target a PAMT MUST go through
        this helper so the next refactor can't accidentally diverge.
        """
        txn.stage_file(file_path, data)
        if file_path.endswith(".pamt"):
            dir_name = file_path.split("/")[0]
            modified_pamts[dir_name] = data

    def _fingerprint_mod_rows(self) -> list:
        """The mod state _compute_apply_fingerprint hashes, read now.

        Each row ends with a digest of an enabled mod's json_source
        CONTENT, read now too. The cog's variant switch and "Configure
        options..." picks (variant_handler.update_variant_selection)
        rewrite merged.json at the same path; with the path alone the
        hash didn't change, the next Apply said "Already up to date!"
        and the old variant stayed in game.
        """
        import hashlib
        rows = self._db.connection.execute(
            "SELECT m.id, m.enabled, m.json_source, m.disabled_patches, "
            "       m.priority, m.conflict_mode, m.force_inplace, "
            "       mc.custom_values, "
            "       GROUP_CONCAT(md.delta_path || ':' || md.file_path, '|') "
            "FROM main.mods m "
            "LEFT JOIN mod_deltas md ON m.id = md.mod_id "
            "LEFT JOIN mod_config mc ON mc.mod_id = m.id "
            "GROUP BY m.id ORDER BY m.id"
        ).fetchall()
        out = []
        for row in rows:
            content = None
            if row[1] and row[2]:
                try:
                    content = hashlib.sha256(
                        Path(row[2]).read_bytes()).hexdigest()
                except OSError:
                    content = "json_source unreadable"
            out.append(tuple(row) + (content,))
        return out

    def _compute_apply_fingerprint(self, pending_rows=(), mod_rows=None) -> str:
        """Compute a hash of all inputs that affect Apply output.

        If this fingerprint matches the last Apply, the game files are
        already correct and the entire Apply can be skipped.

        GitHub #59 (DoRoon, 2026-05-01): priority, conflict_mode,
        force_inplace, and mod_config.custom_values all change apply
        output — they must each be in the hash or drag-reorder /
        slot-edit / override-toggle gets silently skipped.

        ``pending_rows`` are the pending_reverts rows still to undo. They
        add one line only while there are any, so with an empty record the
        hash is the same as before and stored fingerprints stay valid.

        ``mod_rows`` is an earlier _fingerprint_mod_rows() result, so the
        hash describes the mods as an Apply read them at its start; by
        default they are read now.

        CDUMM's own version is hashed too: an update can change what the
        same mods write (new Format 3 field names, say), so the first
        Apply after one always runs (reported by yannickcare on #564).
        """
        import hashlib

        from cdumm import __version__
        h = hashlib.sha256()
        h.update(f"cdumm:{__version__}\n".encode())

        rows = self._fingerprint_mod_rows() if mod_rows is None else mod_rows
        for row in rows:
            h.update(
                f"{row[0]}:{row[1]}:{row[2]}:{row[3]}:"
                f"{row[4]}:{row[5]}:{row[6]}:{row[7]}:{row[8]}\n".encode()
            )
            if len(row) > 9 and row[9] is not None:
                h.update(f"content:{row[9]}\n".encode())
        if pending_rows:
            h.update(f"pending:{len(pending_rows)}:"
                     f"{max(r[0] for r in pending_rows)}\n".encode())
        if getattr(self, "_runtime_root", None) is not None:
            # The runtime route serves translated string tables under the
            # player's language folder, so a language switch in Steam
            # changes what it writes.
            h.update(f"language:{self._runtime_user_group()}\n".encode())
            # So does a DLC that is added or removed: its copies of the
            # tables, and the tables only it has.
            from cdumm.engine.runtime_apply import installed_dlcs
            h.update(f"dlc:{','.join(installed_dlcs(self._game_dir))}\n"
                     .encode())

        return h.hexdigest()[:16]

    def _runtime_user_group(self) -> str | None:
        """The localisation group (``0020`` ...) of the player's Steam
        language, or ``None`` when it can't be read."""
        from cdumm.engine.language import detect_steam_language, lang_to_group
        try:
            return lang_to_group(detect_steam_language(self._game_dir))
        except Exception as e:  # noqa: BLE001 - detection is best-effort
            logger.debug("language detection failed: %s", e)
            return None

    def _apply(self) -> None:
        # every stage and tick from here on reaches the window
        with apply_progress.reporting(self.progress_updated.emit, 0):
            self._apply_phases()

    def _apply_phases(self) -> None:
        _t0 = time.perf_counter()
        def _phase(name):
            elapsed = time.perf_counter() - _t0
            logger.info("APPLY PHASE [%.1fs]: %s", elapsed, name)

        _phase("Starting apply")

        # Fast-path: check if game files already match the current mod state
        import json as _json_mod

        # A mod removed while still applied left its footprint in
        # pending_reverts, which Phase 3 undoes like a disabled mod's rows.
        # Loaded once, so the fingerprint, Phase 3 and the clear after the
        # commit all see the same rows. The in-place route (#458) has no
        # Phase 3: it puts back what it wrote from its own journal first.
        # The runtime route stages loose files for the plugin and never
        # writes a game file, so it has nothing of a removed mod's to undo.
        from cdumm.engine.pending_reverts import pending_revert_rows
        self._pending_reverts = (
            [] if (self._inplace_root is not None
                   or self._runtime_root is not None)
            else pending_revert_rows(self._db.connection))
        self._pending_held = set()
        if self._inplace_root is None:
            self._inplace_forget_left()
        # The mods as this run reads them. Every fingerprint it stores is
        # built from these rows, so a toggle made while it runs still
        # differs at the next Apply.
        fingerprint_mods = self._fingerprint_mod_rows()
        fingerprint = self._compute_apply_fingerprint(
            self._pending_reverts, fingerprint_mods)
        # What a committed run stores: no pending line, or one for only the
        # rows Phase 3 held. A run that cleared every row then fast-paths
        # next time, and one that had to keep a row (its file could not be
        # deleted) runs in full again.
        settled_fingerprint = (
            self._compute_apply_fingerprint((), fingerprint_mods)
            if self._pending_reverts else fingerprint)
        from cdumm.storage.config import Config as _Config
        _cdmods = get_cdmods_root(_Config(self._db), self._game_dir)
        fp_path = _cdmods / ".apply_fingerprint"
        try:
            # In-place and runtime routes have their own fast paths
            # (journal / manifest checks) in _run_inplace_apply /
            # _run_runtime_apply.
            if (fp_path.exists()
                    and self._inplace_root is None
                    and self._runtime_root is None):
                stored = fp_path.read_text(encoding="utf-8").strip()
                if stored == fingerprint:
                    # Verify overlay PAZ is intact
                    cache_json = _cdmods / ".overlay_cache.json"
                    if cache_json.exists():
                        manifest = _json_mod.loads(cache_json.read_text(encoding="utf-8"))
                        overlay_dir = manifest.get("_overlay_dir", "")
                        overlay_paz = self._game_dir / overlay_dir / "0.paz" if overlay_dir else None
                        if overlay_paz and overlay_paz.exists():
                            _phase("SKIPPED — game files already up to date")
                            self.progress_updated.emit(100, "Already up to date!")
                            self.finished.emit()
                            return
                    # No overlay needed (all mods disabled?) — check PAPGT
                    papgt = self._game_dir / "meta" / "0.papgt"
                    if papgt.exists():
                        _phase("SKIPPED — game files already up to date (no overlay)")
                        self.progress_updated.emit(100, "Already up to date!")
                        self.finished.emit()
                        return
        except Exception as e:
            logger.debug("Fingerprint check failed, proceeding with full apply: %s", e)

        file_deltas = self._get_file_deltas()
        for _note in _drop_covered_copies(self._db, file_deltas, tables=(
                self._runtime_root is not None
                or self._inplace_root is not None)):
            logger.warning("%s", _note)
            self._soft_warnings.append(_note)
            self.warning.emit(_note)
        revert_files = self._get_files_to_revert(set(file_deltas.keys()))
        _phase(f"Loaded {len(file_deltas)} file deltas, {len(revert_files)} reverts")

        # JMM-parity localisation redirect. If a standalone PAZ mod targets
        # a language group (0019-0032) that doesn't match the user's Steam
        # language, rename the delta keys to point at the user's group and
        # rewrite the PAMT's embedded .paloc filename in one pass so the
        # game's VFS resolves the mod under the correct language slot.
        file_deltas, revert_files = self._apply_language_redirect(
            file_deltas, revert_files)
        if self._inplace_root is not None:
            # whose a file is that this route has no place for
            self._inplace_file_mods = {}
            self._inplace_indexes = []
            self._inplace_faults = []
            for fp, ds in file_deltas.items():
                for d in ds:
                    # one entry of an archive isn't the archive
                    if d.get("mod_id") is not None \
                            and not d.get("entry_path"):
                        self._inplace_file_mods.setdefault(
                            fp, set()).add(d["mod_id"])

        # #145 Option Y: enabled JSON mods with json_source do their
        # work in Phase 1a via mount-time aggregation, not through
        # file_deltas. Don't early-exit just because file_deltas is
        # empty — check for enabled JSON mods too.
        has_enabled_json = self._db.connection.execute(
            "SELECT 1 FROM mods WHERE enabled = 1 "
            "AND json_source IS NOT NULL AND json_source != '' "
            "LIMIT 1").fetchone() is not None
        # XML / CSS / HTML partial patches are applied in Phase 1a-xml/css/html
        # rather than Phase 1's file_deltas loop; keep apply running when a
        # partial-patch-only mod is enabled.
        has_enabled_partial_patch = self._db.connection.execute(
            "SELECT 1 FROM mod_deltas md "
            "JOIN mods m ON md.mod_id = m.id "
            "WHERE m.enabled = 1 AND COALESCE(md.kind, '') IN "
            "('xml_patch', 'xml_merge', 'css_patch', 'css_merge', "
            "'html_patch', 'html_merge') LIMIT 1").fetchone() is not None
        # _get_files_to_revert only tracks mod_type='paz' deltas, so it's
        # blind to json_source mods entirely (they never write a
        # mod_deltas row — their overlay is built fresh at mount time).
        # Disabling every json_source mod at once made file_deltas,
        # revert_files, AND has_enabled_json all empty, so Apply bailed
        # out here before reaching Phase 4's orphan-cleanup, leaving the
        # previous overlay (built by the mods that are now disabled)
        # mounted forever (report 2026-08-26). If a CDUMM-managed overlay
        # dir is still on disk, there's real cleanup work to do even with
        # nothing to apply or revert -- don't bail, let the normal apply
        # flow reach orphan-cleanup so it can remove it.
        has_stale_overlay = any(
            (d / "_cdumm_overlay.marker").exists()
            for d in self._game_dir.iterdir()
            if d.is_dir() and d.name.isdigit() and len(d.name) == 4
            and int(d.name) >= 36
        )
        # The stale-overlay probe above only fires when the disabled mods
        # actually managed to BUILD an overlay. A json_source mod whose
        # patches all got skipped (APPLY_SILENT_FAILURE: "no PAMT entry
        # for ...") is still snapshotted as applied=1 when that apply
        # finishes, yet it left nothing on disk. Turning it off then gave
        # empty file_deltas/revert_files/has_enabled_json AND no overlay
        # dir, so Apply bailed with "No mod changes to apply or revert" —
        # error, no finished() signal, so the GUI never re-snapshotted and
        # the card kept its "Apply to Deactivate" badge forever, with
        # every retry hitting the same error (report 2026-09-04).
        # The DB's own applied-vs-enabled bookkeeping is the authority on
        # whether the user has a pending change: if any paz mod's applied
        # flag disagrees with its enabled flag, run the normal flow (it
        # reaches orphan-cleanup, the PAPGT rebuild and a clean commit)
        # so the state gets reconciled and the badge clears.
        try:
            has_pending_state_change = self._db.connection.execute(
                "SELECT 1 FROM mods WHERE mod_type = 'paz' "
                "AND COALESCE(applied, 0) != COALESCE(enabled, 0) "
                "LIMIT 1").fetchone() is not None
        except Exception as e:  # noqa: BLE001 - bookkeeping must never
            # break apply (a pre-migration DB has no `applied` column)
            logger.debug("applied/enabled sync check failed: %s", e)
            has_pending_state_change = False
        has_stale_runtime = False
        if self._runtime_root is not None:
            from cdumm.engine import runtime_apply as _ra
            has_stale_runtime = (
                _ra.has_active_manifest(self._game_dir)
                or _ra.staged_pathc_path(self._game_dir).exists()
                or _ra.files_dir(self._game_dir).exists()
            )
        if (not file_deltas and not revert_files and not has_enabled_json
                and not has_enabled_partial_patch
                and not has_stale_overlay and not has_stale_runtime
                and not has_pending_state_change):
            if self._inplace_root is not None:
                # _run_inplace_apply already put back any earlier
                # in-place install, so there is nothing left to do.
                self.progress_updated.emit(
                    100, "No mod changes to install; game files are "
                         "unmodded.")
                self.finished.emit()
                return
            self.error_occurred.emit("No mod changes to apply or revert.")
            return
        if (not file_deltas and not revert_files and not has_enabled_json
                and not has_enabled_partial_patch
                and not has_stale_overlay and not has_stale_runtime):
            logger.info(
                "Nothing to write, but mod applied/enabled state is out of "
                "sync — running apply to reconcile it")

        # Entry-level deltas (from script mods) require updating the PAMT
        # after PAZ composition. Track updates here for Phase 2.
        self._pamt_entry_updates: dict[str, list[dict]] = {}

        # Overlay PAZ: collect ENTR delta entries to write to an overlay
        # directory instead of modifying original game PAZ files in-place.
        self._overlay_entries: list[tuple[bytes, dict]] = []
        # The game's texture lists (which icon is which texture) take the
        # entries of every mod; a mod's own list is never installed as is.
        from cdumm.engine.texture_lists import TextureLists
        self._texture_lists = TextureLists(self._game_dir, self._vanilla_dir)
        # In place & runtime (#458): the changes format3_206 produced, by table.
        self._inplace_spans_206: dict = {}
        self._runtime_spans_206 = {}
        self._runtime_ops_206 = {}
        self._f3_texts = []
        self._runtime_f3_206_changes = []
        # Runtime route: the tables only a DLC has, built whole by the
        # Format 3 engine (_take_dlc_only_tables).
        self._runtime_dlc_only = []

        # Pre-load overlay cache before orphan cleanup deletes the previous overlay
        from cdumm.archive.overlay_builder import _load_overlay_cache
        from cdumm.storage.config import Config as _Config
        self._cached_overlay = _load_overlay_cache(
            self._game_dir, config=_Config(self._db))
        self._overlay_dir_name: str | None = None

        # Also ensure PAMTs are backed up for directories with entry deltas
        entry_pamt_dirs = set()
        for file_path, deltas in file_deltas.items():
            if any(d.get("entry_path") for d in deltas):
                entry_pamt_dirs.add(file_path.split("/")[0])

        all_files = set(file_deltas.keys()) | set(revert_files)
        total_files = len(all_files) + len(entry_pamt_dirs)
        self.progress_updated.emit(0, f"Applying {total_files} file(s)...")

        # Ensure vanilla backups exist BEFORE any modifications.
        # Skip on the runtime plugin route (no game archive is ever modified)
        # and skip if all backups already exist (common case after first apply).
        if self._runtime_root is None:
            needs_backup = False
            for file_path in all_files:
                delta_infos = file_deltas.get(file_path, [])
                if all(d.get("is_new") for d in delta_infos) and delta_infos:
                    continue
                full_path = self._vanilla_dir / file_path.replace("/", os.sep)
                range_path = self._vanilla_dir / (file_path.replace("/", "_") + RANGE_BACKUP_EXT)
                if not full_path.exists() and not range_path.exists():
                    needs_backup = True
                    break

            if needs_backup:
                self.progress_updated.emit(2, "Backing up vanilla files...")
                unbacked = self._ensure_backups(file_deltas, revert_files)
                if unbacked:
                    files_str = ", ".join(unbacked[:5])
                    if len(unbacked) > 5:
                        files_str += f" (+{len(unbacked) - 5} more)"
                    self.error_occurred.emit(
                        f"Cannot apply — these game files don't match vanilla "
                        f"and can't be safely backed up:\n\n{files_str}\n\n"
                        f"To fix: Verify game files through Steam, then click "
                        f"Fix Everything (say Yes to Steam verify)."
                    )
                    return
            # Ensure PAMT backups for directories with entry-level deltas
            for pamt_dir in entry_pamt_dirs:
                pamt_path = f"{pamt_dir}/0.pamt"
                full_path = self._vanilla_dir / pamt_path.replace("/", os.sep)
                if not full_path.exists():
                    game_pamt = self._game_dir / pamt_path.replace("/", os.sep)
                    if game_pamt.exists():
                        full_path.parent.mkdir(parents=True, exist_ok=True)
                        _backup_copy(game_pamt, full_path)
                        logger.info("Full vanilla backup (PAMT for entries): %s", pamt_path)

        if self._inplace_root is not None:
            # Nothing is ever committed on the in-place route, and it
            # must not create anything in the game folder: stage (and
            # refuse) whole-file outputs under CDMods instead.
            staging_dir = self._inplace_root / "inplace" / "staging"
            staging_dir.mkdir(parents=True, exist_ok=True)
        elif self._runtime_root is not None:
            staging_dir = self._runtime_root / "runtime" / "staging"
            staging_dir.mkdir(parents=True, exist_ok=True)
        else:
            staging_dir = self._game_dir / ".cdumm_staging"
            staging_dir.mkdir(exist_ok=True)
        txn = TransactionalIO(self._game_dir, staging_dir)
        modified_pamts: dict[str, bytes] = {}
        # Destructive deletions collected during the run and executed
        # ONLY after txn.commit() succeeds; a failed commit rolls back
        # to PAMTs/PAPGT that still reference them (audit C1).
        deferred_file_deletions: list[Path] = []
        deferred_dir_deletions: list[Path] = []
        # Game-relative path of each deferred file, so a pending_reverts
        # row whose file could not be deleted can be kept for a retry.
        deferred_file_rel: dict[Path, str] = {}

        # #145 cross-layer merge: build the PAZ-dir override map once
        # upfront so Phase 1 knows which `NNNN/0.paz` file_paths to
        # skip (their content flows through the overlay instead).
        # Bug-A fix: only skip staging when an ENABLED JSON mod will
        # actually patch that file. Skipping without a replacement
        # leaves an orphaned PAMT pointing at a missing PAZ and the
        # game crashes on load.
        # B3: upfront corrupt-archive precheck. Runs BEFORE the
        # cross-layer override build so users see the warning at the
        # top of apply, not mid-run.
        for _pw in precheck_enabled_mod_pamts(self._db):
            self._soft_warnings.append(_pw)
            self.warning.emit(_pw)

        # A2 fix: forward any pamt-parse failures through
        # self._soft_warnings so the GUI InfoBar surfaces "mod X has
        # a corrupt archive" instead of silently losing the mod.
        _dedup_warn_before = len(self._soft_warnings)
        self._paz_dir_overrides = collect_paz_dir_overrides(
            self._db, warnings_out=self._soft_warnings,
            skip_empty=self._runtime_root is not None
            or self._inplace_root is not None)
        self._xlayer_roots = {
            o["stage_root"] for top in self._paz_dir_overrides.values()
            for o in (top, *top["next"])}
        for _w in self._soft_warnings[_dedup_warn_before:]:
            self.warning.emit(_w)
        if self._runtime_root is not None:
            self._paz_dir_overrides = _without_beaten(
                self._game_dir, self._paz_dir_overrides, file_deltas,
                lambda d: bool(_patched_copies(
                    self._db, [d], self._remade, self._told_files())),
                self._whole_paths())
        if self._runtime_root is not None or self._inplace_root is not None:
            # A mod's whole table is never what other mods' changes to it
            # are built on: it takes part in the Format 3 build itself.
            from cdumm.engine.format3_206 import table_stem
            from cdumm.engine.whole_tables import game_tables, is_other_game
            _game_table = game_tables(self._game_dir)
            self._paz_dir_overrides = {
                k: v for k, v in self._paz_dir_overrides.items()
                if not is_table_path(k) or is_other_game(
                    _game_table, table_stem(k))}
        from cdumm.engine.json_patch_handler import file_namer
        _name_of = file_namer(
            self._game_dir, self._vanilla_dir,
            added={k: o["entry"]
                   for k, o in self._paz_dir_overrides.items()})
        _left_ids: set[int] = set()
        _left_files: set[tuple[int, str]] = set()
        _json_mods = None
        if self._runtime_root is not None:
            # Before Phase 1: it would serve the patched copies of the
            # changes left out here, and hold back the files other mods
            # ship for a patch that never comes.
            _json_mods = aggregate_json_mods_into_synthetic_patches(
                self._db, name_of=_name_of, told=self._told_files())
            _json_resolver = self._make_vanilla_source_resolver()
            self._paz_dir_overrides = self._without_lower(
                self._paz_dir_overrides, *_json_mods)
            _left_ids, _left_files = self._leave_out_byte_patches(
                *_json_mods, _json_resolver, file_deltas)
        _json_targets = collect_enabled_json_targets(
            self._db, _left_files, _name_of, self._told_files())
        _active_overrides = {
            k: v for k, v in self._paz_dir_overrides.items()
            if k in _json_targets
        }
        # The FULL map stays on self for the resolver (it's safe to
        # return the override entry even if no JSON mod hits it —
        # that branch just never fires). But `skip_paz_dir_files`
        # restricts to ACTIVE overrides only.
        skip_paz_dir_files: set[str] = set()
        for ov in _active_overrides.values():
            skip_paz_dir_files.add(f"{ov['pamt_dir']}/0.paz")
            skip_paz_dir_files.add(f"{ov['pamt_dir']}/0.pamt")
        if self._paz_dir_overrides:
            logger.info(
                "cross-layer: %d PAZ-dir override(s) available, "
                "%d active (JSON mod patches the same file): %s",
                len(self._paz_dir_overrides),
                len(_active_overrides),
                sorted(skip_paz_dir_files) or "[none — PAZ-dir mods "
                "stage normally]")

        try:
            file_idx = 0

            _phase("Phase 1: Compose PAZ files")
            # ── Phase 1: Compose PAZ and other non-PAMT files ──────────
            _rt_deferred_pathc: list[dict] | None = None
            # Signed game (2.06+): a data table a mod ships whole goes
            # through the Format 3 build, never to the game as shipped.
            _whole = None
            if self._runtime_root is not None \
                    or self._inplace_root is not None:
                from cdumm.engine.whole_tables import WholeTables
                _whole = WholeTables(self._db, _game_table)
                _whole.take_rows(file_deltas, self._warn_entr_load_failure)
                self._hold_patched_copies(file_deltas)
            for file_path, deltas in file_deltas.items():
                pct = int((file_idx / total_files) * 55)
                apply_progress.stage(f"Processing {file_path}", pct)
                file_idx += 1
                _yield_gil()

                # Skip PAPGT (rebuilt at end) and PAMT (Phase 2)
                if file_path == "meta/0.papgt":
                    continue
                if file_path.endswith(".pamt"):
                    # Phase 2 never runs on the runtime route, so an index a
                    # mod ships without any archive of its own is served or
                    # skipped by name here, not dropped without a word.
                    if self._runtime_root is not None:
                        self._runtime_unpack_pamt_only(
                            file_path, deltas, file_deltas)
                    elif self._inplace_root is not None:
                        self._inplace_indexes.append(file_path)
                    continue

                # Runtime plugin route rebuilds a staged 0.pathc directly from
                # modded .dds entries. Defer meta/0.pathc until after Phase 1
                # so texture / standalone PAZ mods that bundle a meta/0.pathc
                # delta aren't refused as whole-file edits, while a mod that
                # ONLY edits meta/0.pathc without any .dds is still refused.
                if (self._runtime_root is not None
                        and file_path == "meta/0.pathc"):
                    _rt_deferred_pathc = deltas
                    continue

                # #145 cross-layer merge: this NNNN/0.paz is being
                # layered via overlay (a JSON mod is patching its
                # content). Don't stage it directly — skip here and
                # let Phase 1a feed its bytes into the overlay as the
                # JSON-patch base. On the runtime route, still unpack
                # any OTHER entries in this PAZ that aren't overridden
                # by JSON so compound mods keep their meshes/textures.
                _rt_skip_paths: set[str] | None = None
                if file_path in skip_paz_dir_files:
                    if self._runtime_root is None:
                        logger.info(
                            "cross-layer: skipping direct stage of %s — "
                            "JSON patches will layer onto overlay",
                            file_path)
                        continue
                    _rt_skip_paths = {
                        k for k, v in _active_overrides.items()
                        if f"{v['pamt_dir']}/0.paz" == file_path
                    }

                # New files: copy from stored full file (last mod wins)
                new_deltas = [d for d in deltas if d.get("is_new")]
                mod_deltas = [d for d in deltas if not d.get("is_new")]

                if self._runtime_root is not None:
                    # A signed game's archives are never written, so what
                    # can't be served is left out instead of staged.
                    if new_deltas and not mod_deltas:
                        self._runtime_take_new(
                            file_path, new_deltas, file_deltas,
                            _rt_skip_paths)
                    else:
                        self._runtime_take_modified(
                            file_path, mod_deltas, file_deltas)
                    continue

                if new_deltas and not mod_deltas:
                    src = Path(new_deltas[-1]["delta_path"])
                    if src.exists():
                        result_bytes = src.read_bytes()
                        # Bug A: route through helper so PAMT-shipping
                        # mods don't desync modified_pamts vs disk.
                        self._stage_with_pamt_tracking(
                            txn, file_path, result_bytes, modified_pamts)
                        logger.info("Applying new file: %s from %s",
                                    file_path, new_deltas[-1]["mod_name"])
                    continue

                # Fast-track: single mod with FULL_COPY delta — stream-copy
                # directly instead of loading 900MB+ into memory
                if len(mod_deltas) == 1 and not mod_deltas[0].get("entry_path"):
                    dp = Path(mod_deltas[0]["delta_path"])
                    try:
                        with open(dp, "rb") as f:
                            magic = f.read(4)
                        if magic == b"FULL" and dp.stat().st_size > 50 * 1024 * 1024:
                            # Stream the FULL_COPY content directly to staging
                            with open(dp, "rb") as f:
                                f.seek(4)  # skip FULL magic
                                result_bytes = f.read()
                            # Bug A: PAMT-aware staging
                            self._stage_with_pamt_tracking(
                                txn, file_path, result_bytes, modified_pamts)
                            logger.info("Fast-track apply: %s (%.1f MB)",
                                        file_path, len(result_bytes) / 1048576)
                            continue
                    except OSError:
                        pass

                result_bytes = self._compose_file(file_path, mod_deltas)
                if result_bytes is None:
                    continue

                # Bug A: PAMT-aware staging
                self._stage_with_pamt_tracking(
                    txn, file_path, result_bytes, modified_pamts)

            if (self._runtime_root is not None
                    and _rt_deferred_pathc is not None):
                # Mod names of the texture entries; those of several
                # mods are one text, and a name may hold a comma.
                _dds_mods: set[str] = set()
                for _, _m in self._overlay_entries:
                    _ep = str(
                        _m.get("full_path") or _m.get("entry_path") or ""
                    ).lower()
                    if _ep.endswith(".dds"):
                        _mn = _m.get("mod_name")
                        if isinstance(_mn, str) and _mn.strip():
                            _dds_mods.add(f", {_mn.strip()}, ")
                _pathc_mods = {
                    str(d.get("mod_name") or "").strip()
                    for d in _rt_deferred_pathc
                    if d.get("mod_name")
                }
                for _n in sorted(_pathc_mods):
                    if any(f", {_n}, " in _d for _d in _dds_mods):
                        logger.info(
                            "Runtime plugin: skipping '%s''s delta for "
                            "meta/0.pathc: the staged 0.pathc is rebuilt "
                            "from modded .dds entries", _n)
                    else:
                        self._say_archive_left(_n, "meta/0.pathc")

            _whole_mods: list = []
            if _whole is not None:
                from cdumm.engine.whole_tables import translate_all
                self._overlay_entries = _whole.take_entries(
                    self._overlay_entries)
                _whole_warn: list[str] = []
                _whole_mods = translate_all(
                    _whole.shipped, _game_table, self._game_dir,
                    _whole_warn, db=self._db,
                    in_place=self._inplace_root is not None,
                    progress=lambda m: apply_progress.stage(m, 55))
                for _w in _whole_warn:
                    self._soft_warnings.append(_w)
                    self.warning.emit(_w)

            _phase("Phase 1a: Mount-time JSON patching")
            # ── Phase 1a: Mount-time patching for JSON mods ──────────
            # JSON mods with json_source are patched fresh from vanilla
            # at Apply time (no stored ENTR deltas needed).
            # CDUMM convention (mod_manager.py:541): **lower priority
            # number wins**. merge_compiled_mod_files (compiled_merge.py:47-50)
            # expects "lowest priority first, highest last" in its input
            # list so the highest-priority mod's bytes win in any overlap.
            # Process LOW-precedence (high priority number) mods FIRST, so
            # the HIGH-precedence (priority=1) mod applies LAST and wins.
            # Use DESC so 10, 9, ..., 1 feeds merge in the correct order.
            json_mods = self._db.connection.execute(
                "SELECT id, name FROM mods "
                "WHERE enabled = 1 AND json_source IS NOT NULL "
                "AND json_source != ''"
            ).fetchall()
            if json_mods or _whole_mods:
                from cdumm.engine.json_patch_handler import (
                    process_json_patches_for_overlay,
                )
                import json as _json
                resolver = (_json_resolver if _json_mods is not None
                            else self._make_vanilla_source_resolver())
                overlay_count_before = len(self._overlay_entries)

                # #145 Option Y — aggregate ALL enabled JSON mods'
                # patches into ONE combined pass so cumulative-offset
                # tracking inside _apply_byte_patches works correctly
                # across mod boundaries. Without this, two mods both
                # targeting iteminfo.pabgb (e.g. Fat Stacks + Extra
                # Sockets) produce separate overlay entries that can't
                # be byte-merged when one mod inserts bytes and the
                # other doesn't.
                synth_data, mod_summary = _json_mods or (
                    aggregate_json_mods_into_synthetic_patches(
                        self._db, name_of=_name_of,
                        told=self._told_files()))
                mod_summary.extend({
                    "mod_id": w.mod_id, "mod_name": w.mod_name,
                    "priority": w.priority, "targets": [w.target],
                    "change_count": len(w.intents), "is_format3": True,
                    "whole": True}
                    for w in _whole_mods)
                _v2_patches = [
                    {"game_file": p.get("game_file"),
                     "changes": list(p.get("changes") or [])}
                    for p in synth_data.get("patches") or ()
                ]
                _v2_change_ids = {
                    id(c)
                    for p in _v2_patches
                    for c in p["changes"]
                }

                # Phase 4 of #208: expand Format 3 mods alongside v2
                # patches. Format 3 mods don't have "patches" keys, so
                # the v2 aggregator above didn't pick them up. Resolve
                # their intents into v2-style change dicts and append
                # to the same synth_data so the rest of the apply
                # pipeline doesn't need to know which side a change
                # came from.
                # NB: this list mixes whole-mod dropouts (which really did
                # write nothing) with per-record characterinfo refusals,
                # where the mod's OTHER records applied normally. So the
                # InfoBar header below must not claim "0 byte changes" for
                # all of them -- on GitHub #302 it did, contradicting the
                # refusal text printed directly beneath it ("the mod's other
                # records still apply") and misdirecting diagnosis. Each
                # genuine dropout already names itself as "produced 0 byte
                # changes for '<table>'" in its own message text.
                # The v2 changes as aggregated, before Format 3 expansion
                # re-anchors or drops any (the in-place check reads both).
                _v2_patches = [
                    {"game_file": p.get("game_file"),
                     "changes": list(p.get("changes") or [])}
                    for p in synth_data.get("patches", [])]
                from cdumm.engine.inplace_install import (
                    f3_206_spans as _ip_spans)
                # Format 3 intents format3_206 refused on 2.06 tables.
                f3_refused_206: list[dict] = []
                dlc_only = (self._runtime_dlc_only
                            if self._runtime_root is not None else None)
                apply_progress.stage("Building data tables", 55)
                f3_warnings: list[str] = []
                # Format 3 mods that contributed, so that
                # persist_skip_summary can reset their rows (H2 fix).
                f3_participating: set[int] = set()
                _expand_format3_into_synth_data(
                    synth_data, self._db,
                    self._vanilla_dir, self._game_dir,
                    self._get_vanilla_entry_content,
                    self._extract_sibling_entry,
                    warnings_out=f3_warnings,
                    participating_mod_ids=f3_participating,
                    refused_206_out=f3_refused_206, dlc_only_out=dlc_only,
                    whole_tables=_whole_mods,
                    in_place=self._inplace_root is not None)
                if f3_warnings:
                    # Same surfacing pattern v3.2.1's skipped-patches
                    # feature uses — InfoBar after Apply via the
                    # warning signal.
                    # No "0 byte changes" claim here: see the note on
                    # f3_warnings above (GitHub #302).
                    self.warning.emit(_table_warnings_message(
                        f3_warnings, f3_refused_206))
                _needs = [r["fetch"] for r in f3_refused_206
                          if r.get("fetch")]
                try:
                    from cdumm.steam_fetch import offers as _offers
                    _offers.record_apply(
                        self._db.connection, _needs,
                        {m["mod_id"] for m in mod_summary}
                        | f3_participating)
                except Exception:
                    logger.warning("the refused mods' fetch offers weren't "
                                   "saved", exc_info=True)
                if _needs:
                    self.fetch_needs.emit(_needs)

                if self._inplace_root is not None:
                    # In place (#458): refuse byte patches CDUMM can't
                    # check before anything is patched or written.
                    from cdumm.engine.inplace_install import (
                        InplaceRefused as _Refused)
                    try:
                        self._inplace_check_byte_patches(
                            _v2_patches + synth_data.get("patches", []),
                            mod_summary, resolver)
                    except _Refused as e:
                        self._inplace_refused(e)
                        return
                    self._inplace_spans_206 = _ip_spans(
                        synth_data.get("patches", []))

                logger.info(
                    "Phase 1a: aggregated %d JSON mod(s) into %d target "
                    "file(s) for single-pass patching",
                    len(mod_summary), len(synth_data.get("patches", [])))
                for m in mod_summary:
                    # Format 3 mods route through a separate writer
                    # pipeline (cdumm.engine.format3_apply); annotate the
                    # display line so the count is read as "intents this
                    # mod ships" not "bytes written through this path".
                    # The Format 3 apply summary logs actual write counts
                    # at INFO level immediately after this loop.
                    if m.get("is_format3"):
                        logger.info(
                            "  mod %d '%s' (priority=%d): %d Format 3 "
                            "intent(s) → %s (applied via Format 3 "
                            "pipeline, see Format 3 apply summary)",
                            m["mod_id"], m["mod_name"], m["priority"],
                            m["change_count"], m["targets"])
                    else:
                        logger.info(
                            "  mod %d '%s' (priority=%d): %d change(s) → %s",
                            m["mod_id"], m["mod_name"], m["priority"],
                            m["change_count"], m["targets"])

                if self._runtime_root is not None:
                    from cdumm.engine import runtime_apply as _ra
                    _v2_change_ids = {
                        id(c)
                        for p in _v2_patches
                        for c in (p.get("changes") or ())
                    }
                    _extra_patches = [
                        {
                            "game_file": p.get("game_file"),
                            "changes": [
                                c for c in (p.get("changes") or ())
                                if id(c) not in _v2_change_ids
                            ],
                        }
                        for p in (synth_data.get("patches") or ())
                    ]
                    try:
                        self._runtime_check_byte_patches(
                            _v2_patches + _extra_patches,
                            mod_summary, resolver)
                    except _ra.RuntimeApplyRefused as e:
                        logger.warning("Runtime apply refused: %s", e)
                        self.error_occurred.emit(str(e))
                        return
                    self._runtime_spans_206 = _ra.f3_206_spans(
                        synth_data.get("patches") or ())
                    # The op logs of the Format 3 engine's tables: the
                    # final gate builds those tables again from them, and
                    # the DLC mirror replays them.
                    self._runtime_ops_206 = _ra.f3_206_ops(
                        synth_data.get("patches") or ())
                    # Keep the Format 3 2.06 change dicts (record_key, label,
                    # original, patched) so runtime apply can safely mirror
                    # edited records onto dlc_01 copies when present.
                    self._runtime_f3_206_changes = [
                        (p.get("game_file") or "", [
                            c for c in (p.get("changes") or ())
                            if c.get("_f3_206")
                        ])
                        for p in (synth_data.get("patches") or ())
                        if any(c.get("_f3_206") for c in (p.get("changes") or ()))
                    ]

                from cdumm.engine.format3_207 import texts_of
                from cdumm.engine.runtime_apply import f3_206_ops
                self._f3_texts = texts_of(
                    op for ops in f3_206_ops(
                        synth_data.get("patches") or ()).values()
                    for op in ops)

                if synth_data.get("patches"):
                    # Write synth JSON to a temp file so
                    # process_json_patches_for_overlay (which reads
                    # json_source from disk) can consume it. Tracked
                    # via temp_workspace (cdumm_agg_ is in
                    # CDUMM_PREFIXES) and released in the apply's
                    # finally block; the JSON is consumed within this
                    # run.
                    from cdumm.engine.temp_workspace import (
                        make_temp_dir as _make_temp_dir)
                    synth_temp = _make_temp_dir("cdumm_agg_")
                    self._synth_temp = synth_temp
                    synth_path = synth_temp / "aggregated.json"
                    synth_path.write_text(
                        _json.dumps(synth_data), encoding="utf-8")

                    apply_progress.stage(
                        f"Patching {len(synth_data['patches'])} "
                        "target file(s) from vanilla", 55)
                    patch_errors: list[str] = []
                    patch_skips: list[dict] = []
                    from cdumm.storage.config import Config as _Config
                    entries = process_json_patches_for_overlay(
                        0,  # pseudo mod_id — no single mod owns this
                        str(synth_path), self._game_dir,
                        disabled_indices=None,
                        custom_values=None,
                        vanilla_source_resolver=resolver,
                        errors_out=patch_errors,
                        skipped_out=patch_skips,
                        config=_Config(self._db))
                    # JMM-parity UX: surface the per-patch skip details
                    # to the user. CDUMM previously logged these at
                    # debug-level only, so users with mods that
                    # partially-fail (mod built for an older game
                    # version where some byte offsets shifted) saw
                    # "Apply complete" with no warning and concluded
                    # CDUMM was broken when in fact 121/140 patches
                    # applied and 19 silently skipped. JMM v9.9.3
                    # prints "121 applied, 19 skipped" inline; this
                    # match brings parity. The skip list goes to the
                    # warning signal which on_apply_done renders in
                    # the post-apply InfoBar.
                    if patch_skips:
                        # Whole-table changes carry the FULL file as
                        # expected/actual hex (5+ MB); interpolating
                        # them raw turned the post-apply warning into
                        # an unreadable hex wall (falobos76, #191
                        # retest). Show a short prefix + total size.
                        # Shared formatter also writes these lines to the
                        # log at WARNING so a saved bug report records them
                        # (issue #222) — not just the transient InfoBar.
                        skip_lines, more = log_patch_skips(patch_skips)
                        suffix = (f"\n  ... and {more} more"
                                  if more else "")
                        msg = (
                            f"{len(patch_skips)} JSON patch(es) "
                            "skipped because the bytes they expect "
                            "don't match the current game. The mod "
                            "was probably built for an older game "
                            "version. Affected entries:\n"
                            + "\n".join(skip_lines) + suffix)
                        try:
                            self.warning.emit(msg)
                        except Exception:
                            pass
                        if hasattr(self, "_soft_warnings"):
                            self._soft_warnings.append(msg)
                    # Persist per-mod skip results so the mod card can
                    # render a yellow badge after the toast dismisses.
                    # Resets cleanly for mods that participated this
                    # apply with no skips, so the badge clears when the
                    # user fixes the underlying issue (skipped-mod
                    # badge work, chunk 2A).
                    try:
                        participating = {m["mod_id"] for m in mod_summary}
                        # Union in Format 3 contributors so their rows
                        # also clear on a clean apply (H2 fix).
                        participating |= f3_participating
                        persist_skip_summary(
                            self._db.connection, patch_skips, participating)
                    except Exception as _e:
                        logger.debug(
                            "persist_skip_summary failed: %s", _e)
                    # Tag each overlay entry with the LOWEST priority
                    # number among its contributors (lowest = highest
                    # precedence = CDUMM winner on downstream collisions
                    # like mixed JSON+XML).
                    min_priority_per_target = {}
                    self._refused_ids = {
                        s.get("_source_mod_id") for s in patch_skips}
                    not_made = _not_made(
                        synth_data["patches"], patch_skips)
                    for m in mod_summary:
                        for gf in m["targets"]:
                            if (m["mod_id"], gf) in not_made:
                                continue
                            prior = min_priority_per_target.get(
                                gf, float("inf"))
                            if m["priority"] < prior:
                                min_priority_per_target[gf] = m["priority"]
                    bases: dict[str, tuple[int, str]] = {}
                    # A mod's file the patches were made on is not to win
                    # over the patched one.
                    if self._runtime_root is not None:
                        for gf, ov in self._paz_dir_overrides.items():
                            if gf in min_priority_per_target:
                                bases[gf] = (
                                    ov["priority"],
                                    str(ov.get("mod_name") or ""))
                                min_priority_per_target[gf] = min(
                                    min_priority_per_target[gf],
                                    ov["priority"])
                    for _body, _meta in entries:
                        ep = _meta.get("entry_path", "")
                        # derive game_file from entry_path — JSON mods
                        # target paths that match directly. An index leaves
                        # out folders; the name patched has them.
                        patch_of = _meta.pop("_patch_of", None)
                        for gf, prio in min_priority_per_target.items():
                            # Match on suffix so "gamedata/iteminfo.pabgb"
                            # matches entry_paths with folder prefix.
                            if gf == patch_of or _same_target(ep, gf) \
                                    or ep.endswith(gf):
                                _meta.setdefault("priority", prio)
                                break
                        its = [
                            m for m in mod_summary
                            if any((t == patch_of or _same_target(ep, t))
                                   and (m["mod_id"], t) not in not_made
                                   for t in m["targets"])
                        ]
                        ranks = [(m["priority"], m["mod_name"]) for m in its]
                        owners = [name for _, name in ranks]
                        # By mod, for _with_patches. The file of an added
                        # archive isn't the game's: that one stays whole.
                        layers = _meta.pop("_layers", None)
                        of = {m["mod_id"]: m for m in mod_summary}
                        if layers and layers.keys() <= of.keys() and not any(
                                gf == patch_of or _same_target(ep, gf)
                                for gf in bases):
                            # now with the mod's priority and name
                            _meta["_layers"] = [
                                (of[mod]["priority"],
                                 str(of[mod]["mod_name"] or ""), layer)
                                for mod, layer in layers.items()]
                        _meta["_in"] = [
                            (m["mod_id"], str(m["mod_name"] or ""),
                             m["priority"]) for m in its]
                        _meta["_ranks"] = ranks + [
                            b for gf, b in bases.items() if gf == patch_of
                            or _same_target(ep, gf)]
                        # the file may get another path and archive below
                        _meta["_made_on"] = (
                            _file_of(_meta), patch_of or "",
                            {m["mod_id"] for m in its})
                        _meta.setdefault(
                            "mod_name",
                            ", ".join(dict.fromkeys(owners)) or "aggregated JSON",
                        )
                        _meta.setdefault("_aggregated_from",
                                          len(mod_summary))
                    had = len(self._overlay_entries)
                    self._take_json_bases(entries)      # may take one out
                    overlay_count_before -= had - len(self._overlay_entries)
                    self._overlay_entries.extend(entries)
                    if entries:
                        logger.info(
                            "Mount-time: aggregated %d JSON mod(s) → "
                            "%d overlay entries",
                            len(mod_summary), len(entries))
                    # Build {game_file: [mod_name, ...]} so we can replace
                    # the synth-named error with the real contributing mod
                    # names. Without this the user sees "aggregated: all
                    # N patches mismatched..." which is unhelpful — it
                    # names the temp synth file, not the mod(s) at fault.
                    targets_to_mods: dict[str, list[str]] = {}
                    for m in mod_summary:
                        for gf in m["targets"]:
                            targets_to_mods.setdefault(gf, []).append(
                                m["mod_name"])

                    for err in patch_errors:
                        logger.warning("Mount-time abort: %s", err)
                        # Try to rewrite the synth-named error with real
                        # mod names. If we can't parse out the game_file
                        # (different message shape), fall through to the
                        # original text rather than dropping context.
                        friendly = _rewrite_mount_error_with_mod_names(
                            err, targets_to_mods)
                        self._soft_warnings.append(friendly)
                        self.warning.emit(friendly)

                    # Keep the temp dir alive until apply finishes;
                    # Python's tempfile cleanup on process exit is
                    # adequate for a ~KB synth file.
                # Task 1.3: loud error when enabled JSON mods produced no
                # overlay at all — the user thought their mods applied but
                # mount-time extraction failed silently for every target.
                # Mods that only add strings or character parts are written
                # by the two passes below, which say what they refuse.
                # One that was left out whole has been named with the reason.
                _gone = _left_ids | {r["mod_id"] for r in f3_refused_206
                                     if r.get("left_out")}
                _here = [m for m in mod_summary if not _written_later(m)
                         and m.get("mod_id") not in _gone]
                if (len(self._overlay_entries) == overlay_count_before
                        and not self._runtime_dlc_only
                        and (_here or not mod_summary)):
                    mod_summary = _here
                    refused_ids = {r.get("mod_id") for r in f3_refused_206}
                    # A byte-patch mod whose table changes were refused has
                    # been named with the reason (_translate_byte_patch_mod).
                    untold = [m for m in mod_summary if m.get("is_format3")
                              or m.get("mod_id") not in refused_ids]
                    f3_206 = [
                        m for m in untold
                        if m.get("is_format3") and m.get("change_count", 0)
                        and (m.get("mod_id") in refused_ids
                             or any(_vanilla_table_is_206(t, resolver)
                                    for t in m.get("targets") or []))]
                    rest = _without_left_out(untold, f3_refused_206)
                    msg = ""
                    if f3_206:
                        # Format 3 mods on game 2.06 tables: say which
                        # changes CDUMM can't make there and why, not
                        # "the game was updated, run Fix Everything"
                        # (#458).
                        from cdumm.engine.format3_206 import game_label
                        msg = _build_206_format3_message(
                            f3_206, rest, f3_refused_206,
                            game_label(self._game_dir))
                        logger.warning("APPLY_206_FORMAT3: %s", msg)
                    elif rest or not mod_summary:
                        msg = _build_silent_apply_failure_message(rest)
                        logger.error("APPLY_SILENT_FAILURE: %s", msg)
                    if msg:
                        self._soft_warnings.append(msg)
                        self.warning.emit(msg)

            # The files held back for a patch that wasn't made after all.
            self._overlay_entries.extend(getattr(self, "_json_bases", ()))
            self._json_bases = []
            self._use_held_copies()

            def _stamp_partial_patch_priorities(
                entries: list[tuple[bytes, dict]],
                rows: list[tuple],
            ) -> None:
                """Stamp CDUMM winning (min) priority onto XML/CSS/HTML overlay entries."""
                from cdumm.engine.xml_patch_handler import strip_paz_dir_prefix

                min_prio_by_target: dict[str, int] = {}
                names: dict[str, list[str]] = {}
                mods: dict[str, list[tuple[object, str, int]]] = {}
                for _mod_id, _mod_name, _kind, _dp, fp, prio in rows:
                    vfs = strip_paz_dir_prefix(fp or "")
                    keys = {
                        (fp or "").lower(),
                        vfs.lower(),
                        vfs.rsplit("/", 1)[-1].lower() if vfs else "",
                    }
                    for k in keys:
                        if not k:
                            continue
                        names.setdefault(k, []).append(str(_mod_name or ""))
                        mods.setdefault(k, []).append(
                            (_mod_id, str(_mod_name or ""), prio))
                        if k not in min_prio_by_target or prio < min_prio_by_target[k]:
                            min_prio_by_target[k] = prio
                for _body, _meta in entries:
                    # Whose changes are in it.
                    made_by = _meta.pop("patched_by", ())
                    ep = (_meta.get("entry_path") or "").lower()
                    pamt_dir = (_meta.get("pamt_dir") or "").lower()
                    candidates = (
                        ep,
                        f"{pamt_dir}/{ep}" if pamt_dir else ep,
                        strip_paz_dir_prefix(ep).lower(),
                        ep.rsplit("/", 1)[-1] if "/" in ep else ep,
                    )
                    for k in candidates:
                        if k and k in min_prio_by_target:
                            _meta.setdefault("priority", min_prio_by_target[k])
                            _meta["_named"] = ", ".join(
                                filter(None, dict.fromkeys(names[k])))
                            _meta["_in"] = [
                                m for m in dict.fromkeys(mods[k])
                                if not made_by or m[1] in made_by]
                            break
                    made_by = made_by or [
                        m[1] for m in _meta.get("_in", ())
                        if self._runtime_root is not None]
                    if made_by and (self._runtime_root is not None
                                    or self._inplace_root is not None):
                        _meta.setdefault("mod_name", ", ".join(
                            filter(None, dict.fromkeys(made_by))))

            _phase("Phase 1a-xml: Mount-time XML patches")
            # Collect xml_patch / xml_merge deltas for all enabled mods and
            # feed them to xml_patch_handler.process_xml_patches_for_overlay.
            # xml_patch_handler follows JMM convention ("higher priority
            # number wins, executes last") but CDUMM uses the inverse
            # ("priority=1 is top, wins"). Transform priorities via
            # cdumm_to_xml_priority so the handler's ASC sort places
            # CDUMM's lowest-priority mods LAST.
            xml_rows = self._db.connection.execute(
                "SELECT d.mod_id, m.name, d.kind, d.delta_path, d.file_path, "
                "m.priority FROM mod_deltas d "
                "JOIN mods m ON m.id = d.mod_id "
                "WHERE m.enabled = 1 AND d.kind IN ('xml_patch', 'xml_merge') "
                "ORDER BY m.priority DESC, d.id ASC"
            ).fetchall()
            list_patches: list[dict] = []
            if xml_rows:
                apply_progress.stage(
                    f"Applying XML patches ({len(xml_rows)})", 58)
                from cdumm.engine.xml_patch_handler import process_xml_patches_for_overlay
                items = [
                    {
                        "mod_id": mod_id, "mod_name": mod_name, "kind": kind,
                        "delta_path": dp, "file_path": fp,
                        "priority": cdumm_to_xml_priority(prio),
                    }
                    for (mod_id, mod_name, kind, dp, fp, prio) in xml_rows
                ]
                items, list_patches = self._texture_lists.split_patches(items)
                from cdumm.storage.config import Config as _Config
                _unread: list[str] = []
                xml_entries = process_xml_patches_for_overlay(
                    items, self._game_dir, config=_Config(self._db),
                    warnings_out=_unread)
                for _m in _unread:
                    logger.warning("%s", _m)
                    self._soft_warnings.append(_m)
                    self.warning.emit(_m)
                # Stamp CDUMM priority onto each XML overlay entry so
                # the merge function can resolve mixed JSON+XML
                # collisions by priority instead of feed order (C-H6).
                _stamp_partial_patch_priorities(xml_entries, xml_rows)
                self._overlay_entries.extend(xml_entries)
                if xml_entries:
                    logger.info("xml_patch: produced %d overlay entries from %d deltas",
                                len(xml_entries), len(xml_rows))

            _phase("Phase 1a-css: Mount-time CSS patches")
            # CSS patch / merge mods (JMM v9.9.3 parity). Same priority
            # transform as XML — CDUMM low priority = highest winner,
            # handler sorts ASC and lets the last item win.
            css_rows = self._db.connection.execute(
                "SELECT d.mod_id, m.name, d.kind, d.delta_path, d.file_path, "
                "m.priority FROM mod_deltas d "
                "JOIN mods m ON m.id = d.mod_id "
                "WHERE m.enabled = 1 AND d.kind IN ('css_patch', 'css_merge') "
                "ORDER BY m.priority DESC, d.id ASC"
            ).fetchall()
            if css_rows:
                apply_progress.stage(
                    f"Applying CSS patches ({len(css_rows)})", 59)
                from cdumm.engine.css_patch_handler import (
                    process_css_patches_for_overlay,
                )
                items = [
                    {
                        "mod_id": mod_id, "mod_name": mod_name,
                        "kind": kind, "delta_path": dp,
                        "file_path": fp,
                        "priority": cdumm_to_xml_priority(prio),
                    }
                    for (mod_id, mod_name, kind, dp, fp, prio) in css_rows
                ]
                from cdumm.storage.config import Config as _Config
                css_entries = process_css_patches_for_overlay(
                    items, self._game_dir, config=_Config(self._db))
                _stamp_partial_patch_priorities(css_entries, css_rows)
                self._overlay_entries.extend(css_entries)
                if css_entries:
                    logger.info(
                        "css_patch: produced %d overlay entries from "
                        "%d deltas", len(css_entries), len(css_rows))

            _phase("Phase 1a-html: Mount-time HTML patches")
            html_rows = self._db.connection.execute(
                "SELECT d.mod_id, m.name, d.kind, d.delta_path, d.file_path, "
                "m.priority FROM mod_deltas d "
                "JOIN mods m ON m.id = d.mod_id "
                "WHERE m.enabled = 1 AND d.kind IN ('html_patch', 'html_merge') "
                "ORDER BY m.priority DESC, d.id ASC"
            ).fetchall()
            if html_rows:
                apply_progress.stage(
                    f"Applying HTML patches ({len(html_rows)})", 60)
                from cdumm.engine.html_patch_handler import (
                    process_html_patches_for_overlay,
                )
                items = [
                    {
                        "mod_id": mod_id, "mod_name": mod_name,
                        "kind": kind, "delta_path": dp,
                        "file_path": fp,
                        "priority": cdumm_to_xml_priority(prio),
                    }
                    for (mod_id, mod_name, kind, dp, fp, prio) in html_rows
                ]
                from cdumm.storage.config import Config as _Config
                html_entries = process_html_patches_for_overlay(
                    items, self._game_dir, config=_Config(self._db))
                _stamp_partial_patch_priorities(html_entries, html_rows)
                self._overlay_entries.extend(html_entries)
                if html_entries:
                    logger.info(
                        "html_patch: produced %d overlay entries from "
                        "%d deltas", len(html_entries), len(html_rows))

            _phase("Phase 1a-strings: Format 3 string tables")
            apply_progress.stage("Reading the mods' texts", 60)
            # Format 3 strings (.paloc targets) go into the game's
            # per-language string tables, every mod's in one pass, built on
            # any table another mod replaces whole.
            from cdumm.engine.paloc_strings_207 import apply_format3_strings
            self._overlay_entries, _str_msgs = apply_format3_strings(
                self._db, self._game_dir, self._overlay_entries,
                texts=self._f3_texts)
            if _str_msgs:
                for _m in _str_msgs:
                    logger.warning("%s", _m)
                self._soft_warnings.extend(_str_msgs)
                _msg = (f"{len(_str_msgs)} Format 3 string warning(s):\n\n"
                        + "\n\n".join(f"- {m}" for m in _str_msgs[:5]))
                if len(_str_msgs) > 5:
                    _msg += (f"\n\n…and {len(_str_msgs) - 5} more (see "
                             f"Activity log for full list).")
                self.warning.emit(_msg)

            _phase("Phase 1a-parts: Format 3 character part rows")
            apply_progress.stage("Reading the mods' character parts", 60)
            # Format 3 rows for partprefabtable.pappt: every mod's in one
            # pass, added to the copy another mod installs if there is one.
            from cdumm.engine.part_prefab_rows_207 import (
                apply_format3_part_rows,
            )
            self._overlay_entries, _row_msgs = apply_format3_part_rows(
                self._db, self._game_dir, self._overlay_entries,
                in_place=self._inplace_root is not None)
            if _row_msgs:
                for _m in _row_msgs:
                    logger.warning("%s", _m)
                self._soft_warnings.extend(_row_msgs)
                _msg = (_table_warning_heading(_row_msgs) + ":\n\n"
                        + "\n\n".join(f"- {m}" for m in _row_msgs[:5]))
                if len(_row_msgs) > 5:
                    _msg += (f"\n\n…and {len(_row_msgs) - 5} more (see "
                             f"Activity log for full list).")
                self.warning.emit(_msg)

            self._leave_out_empty_files()

            # A file whose name the game has in several folders is left out
            # when the mod doesn't say which one it means; the rest installs.
            from cdumm.archive.same_name import settle_overlay_entries
            self._overlay_entries, _same_msgs = settle_overlay_entries(
                self._game_dir, self._overlay_entries)
            for _m in _same_msgs:
                logger.warning("%s", _m)
                self._soft_warnings.append(_m)
                self.warning.emit(_m)

            _phase("Phase 1a-lists: Texture lists")
            apply_progress.stage("Combining the mods' files", 60)
            self._overlay_entries, _list_msgs = self._texture_lists.merge(
                self._overlay_entries, list_patches)
            for _m in _list_msgs:
                logger.warning("%s", _m)
                self._soft_warnings.append(_m)
                self.warning.emit(_m)

            # Merge overlay entries that target the same (pamt_dir, entry_path).
            # Without this, two JSON mods patching iteminfo.pabgb produce two
            # separate overlay entries and only one wins in PAMT — the other
            # mod silently drops. butanokaabii's "same-file mods no longer
            # combine" regression report traces to this. Mirrors the JMM-parity
            # MergeCompiledModFiles byte-merge already used for ENTR deltas.
            if self._runtime_root is not None:
                self._leave_out_broken_textures()
                self._note_copies()
                self._join_archives()
            self._overlay_entries = self._merge_same_target_overlay_entries(
                self._overlay_entries)
            for _, _meta in self._overlay_entries:
                _meta.pop("_layers", None)      # several copies of the file

            # ── Cross-layer overlay de-dup ──────────────────────────
            # When multiple apply phases contributed an entry for the
            # same (pamt_dir, entry_path) — e.g. JSON Phase 1a + an
            # ENTR rewrite both targeting the same prefab — collapse
            # them into a single byte-merged entry instead of silently
            # priority-picking one. Runs BEFORE Phase 1b so the
            # overlay builder sees one entry per target.
            if self._overlay_entries:
                from cdumm.engine.overlay_dedup import (
                    merge_duplicate_overlay_entries,
                )

                def _dedup_vanilla_resolver(pamt_dir: str,
                                             entry_path: str):
                    if not entry_path:
                        return None
                    # _get_vanilla_entry_content takes (file_path, entry_path)
                    # where file_path is a PAMT-relative archive path (e.g.
                    # '0009/0.paz'). pamt_dir alone isn't enough — but the
                    # canonical "0.paz" suffix is what vanilla stores.
                    try:
                        return self._get_vanilla_entry_content(
                            f"{pamt_dir}/0.paz", entry_path)
                    except Exception as e:
                        logger.debug(
                            "dedup resolver failed for %s/%s: %s",
                            pamt_dir, entry_path, e)
                        return None

                before_count = len(self._overlay_entries)
                merged_entries, dedup_warnings = (
                    merge_duplicate_overlay_entries(
                        self._overlay_entries, _dedup_vanilla_resolver))
                self._overlay_entries = merged_entries
                if before_count != len(merged_entries):
                    logger.info(
                        "overlay-dedup: %d entries collapsed into %d",
                        before_count, len(merged_entries))
                for w in dedup_warnings:
                    self._soft_warnings.append(w)
                    try:
                        self.warning.emit(w)
                    except Exception:
                        pass

            # Mods made for an earlier game call the character's parts by
            # names it no longer has. Last, on the bytes the game gets, and
            # not in place, where a file keeps its size.
            if self._overlay_entries and self._inplace_root is None:
                from cdumm.engine.old_part_names_207 import (
                    put_part_names_right,
                )
                self._overlay_entries, _part_msgs = put_part_names_right(
                    self._db, self._game_dir, self._overlay_entries)
                for _m in _part_msgs:
                    logger.warning("%s", _m)
                    self._soft_warnings.append(_m)
                    self.warning.emit(_m)

            if self._inplace_root is not None:
                # Signed install, opt-in route: write the same entries
                # over their own bytes. Phases 1b-5 (overlay, PAMT
                # compose, whole-file reverts, PAPGT rebuild, commit)
                # all rewrite index files, so none of them runs.
                _phase(f"In-place: {len(self._overlay_entries)} entries")
                self._inplace_commit(txn, fingerprint)
                return
            if self._runtime_root is not None:
                _phase(
                    f"Phase 1b (runtime plugin): Commit "
                    f"{len(self._overlay_entries)} entries"
                )
                self._runtime_commit(txn, fingerprint)
                return

            _phase(f"Phase 1b: Build overlay ({len(self._overlay_entries)} entries)")
            apply_progress.hush()
            # ── Phase 1b: Build overlay PAZ for ENTR deltas ─────────
            if self._overlay_entries:
                # Collect directories claimed by standalone mods so overlay
                # doesn't collide with them
                _staged_mod_dirs = set()
                for fp in file_deltas:
                    d = fp.split("/")[0]
                    if d.isdigit() and len(d) == 4 and int(d) >= 36:
                        _staged_mod_dirs.add(d)

                # Restore vanilla PAZ/PAMT for directories moving to overlay.
                # Users upgrading from v2.1.7 (in-place) have modified PAZ/PAMT
                # files that must be reverted before overlay takes over.
                overlay_dirs_used = set()
                for _, meta in self._overlay_entries:
                    paz_file = meta.get("pamt_dir", "")
                    if paz_file:
                        overlay_dirs_used.add(paz_file)
                for od in overlay_dirs_used:
                    for suffix in ["0.pamt"]:
                        vanilla_path = self._vanilla_dir / od / suffix
                        if vanilla_path.exists():
                            game_path = self._game_dir / od / suffix
                            if game_path.exists():
                                snap = self._db.connection.execute(
                                    "SELECT file_size FROM snapshots WHERE file_path = ?",
                                    (f"{od}/{suffix}",)).fetchone()
                                if snap and game_path.stat().st_size != snap[0]:
                                    # PAMT was modified in-place, restore vanilla
                                    txn.stage_file(f"{od}/{suffix}", vanilla_path.read_bytes())
                                    modified_pamts[od] = vanilla_path.read_bytes()
                                    logger.info("Restored vanilla %s/%s (overlay migration)",
                                                od, suffix)

                from cdumm.archive.overlay_builder import build_overlay

                _last_report = [0.0]
                def _overlay_progress(idx, total, entry_name=""):
                    # Emit progress every 0.5 seconds to keep GUI responsive
                    now = time.perf_counter()
                    if now - _last_report[0] > 0.5 or idx == total - 1:
                        _last_report[0] = now
                        pct = 60 + int((idx / max(total, 1)) * 25)
                        self.progress_updated.emit(pct, f"Building overlay ({idx + 1}/{total})...")

                # DDS reserved1 / reserved2 are rewritten inside build_overlay
                # itself now, as part of JMM-parity BuildPartialDdsPayload
                # handling for `comp_type==1` entries. The builder needs the
                # backed-up vanilla PATHC to resolve each DDS's expected last4.
                vanilla_pathc_for_build = self._vanilla_dir / "meta" / "0.pathc"
                if not vanilla_pathc_for_build.exists():
                    game_pathc_fallback = self._game_dir / "meta" / "0.pathc"
                    vanilla_pathc_for_build = game_pathc_fallback if game_pathc_fallback.exists() else None

                paz_bytes, pamt_bytes, overlay_packed = build_overlay(
                    self._overlay_entries,
                    game_dir=self._game_dir,
                    progress_cb=_overlay_progress,
                    preloaded_cache=self._cached_overlay,
                    vanilla_pathc_path=vanilla_pathc_for_build,
                )
                overlay_dir = self._allocate_overlay_dir(_staged_mod_dirs)
                self._overlay_dir_name = overlay_dir
                overlay_path = self._game_dir / overlay_dir
                overlay_path.mkdir(parents=True, exist_ok=True)
                # Stage through transactional IO so overlay files are committed
                # atomically with everything else (and not overwritten by other staged files)
                self.progress_updated.emit(86, f"Staging overlay PAZ ({len(paz_bytes) // 1048576} MB)...")
                txn.stage_file(f"{overlay_dir}/0.paz", paz_bytes)
                self.progress_updated.emit(88, "Staging overlay PAMT...")
                txn.stage_file(f"{overlay_dir}/0.pamt", pamt_bytes)
                # GitHub #141 mrkillerhomerxD: write an unambiguous
                # marker file inside the overlay dir so the next apply
                # can tell CDUMM-managed overlays apart from external-
                # tool dirs (HAWT, etc.). Stale overlay dirs from prior
                # applies carry .pamt/.paz files just like external
                # dirs, so widened orphan protection (#83) was leaving
                # them on disk and the user accumulated 004X..006X dirs
                # over time. With this marker, the cleanup loop deletes
                # the previous overlay dir while still protecting any
                # 0036+ dir an external tool wrote.
                marker_body = (
                    "CDUMM overlay marker. Do not edit by hand.\n"
                    f"overlay_dir={overlay_dir}\n"
                ).encode("utf-8")
                txn.stage_file(
                    f"{overlay_dir}/_cdumm_overlay.marker", marker_body)
                modified_pamts[overlay_dir] = pamt_bytes
                logger.info("Overlay PAZ: %s (%d entries, PAZ=%d bytes, PAMT=%d bytes)",
                            overlay_dir, len(self._overlay_entries),
                            len(paz_bytes), len(pamt_bytes))

                # Save overlay cache for incremental rebuild on next Apply
                if hasattr(build_overlay, '_last_cache') and build_overlay._last_cache:
                    from cdumm.archive.overlay_builder import _save_overlay_cache
                    from cdumm.storage.config import Config as _Config
                    _save_overlay_cache(
                        self._game_dir, overlay_dir,
                        build_overlay._last_cache,
                        config=_Config(self._db))

                # Register DDS entries in PATHC (meta/0.pathc) so the game
                # can find textures via its texture path index.
                # DMM does this for all DDS overlay entries.
                self._update_pathc_for_overlay(txn, overlay_packed)

            _phase("Phase 2: Compose PAMT files")
            # ── Phase 2: Compose PAMT files (entry updates + byte deltas) ──
            # Collect all PAMTs that need processing
            pamt_paths = set()
            for fp in file_deltas:
                if fp.endswith(".pamt"):
                    pamt_paths.add(fp)
            for pamt_dir in self._pamt_entry_updates:
                pamt_paths.add(f"{pamt_dir}/0.pamt")

            for pamt_path in sorted(pamt_paths):
                pct = int((file_idx / total_files) * 80)
                self.progress_updated.emit(pct, f"Processing {pamt_path}...")
                file_idx += 1

                pamt_dir = pamt_path.split("/")[0]
                byte_deltas = file_deltas.get(pamt_path, [])
                # Filter out entry_path deltas (shouldn't be on PAMT, but be safe)
                byte_deltas = [d for d in byte_deltas
                               if not d.get("entry_path") and not d.get("is_new")]

                new_pamt_deltas = [d for d in file_deltas.get(pamt_path, [])
                                   if d.get("is_new")]

                entry_updates = self._pamt_entry_updates.get(pamt_dir, [])

                if new_pamt_deltas and not byte_deltas and not entry_updates:
                    # Purely new PAMT — use last copy. If the language-
                    # redirect pass rewrote this PAMT's .paloc filename in
                    # memory, prefer those bytes over the raw delta file.
                    last_delta = new_pamt_deltas[-1]
                    result_bytes = last_delta.get("_rewritten_bytes")
                    if result_bytes is None:
                        src = Path(last_delta["delta_path"])
                        if src.exists():
                            result_bytes = src.read_bytes()
                    if result_bytes:
                        txn.stage_file(pamt_path, result_bytes)
                        modified_pamts[pamt_dir] = result_bytes
                    continue

                result_bytes = self._compose_pamt(
                    pamt_path, pamt_dir, byte_deltas, entry_updates)
                if result_bytes is None:
                    continue

                txn.stage_file(pamt_path, result_bytes)
                modified_pamts[pamt_dir] = result_bytes

            _phase("Phase 3: Revert disabled mods")
            # ── Phase 3: Revert files from disabled mods ───────────────
            new_files_to_delete = self._get_new_files_to_delete(set(file_deltas.keys()))
            # Hash-first short-circuit: if the live game file already
            # matches the snapshot (vanilla) hash, skip the ~100 MB read
            # + stage + rename entirely. Phase 3 dominates wallclock on
            # texture-mod toggles; most reverted files are already vanilla
            # from a prior apply/revert and only need the hash to confirm.
            from cdumm.engine.snapshot_manager import hash_matches
            held_paz, self._pending_held = self._pending_rows_held(
                set(file_deltas.keys()), revert_files, txn.staged_files())
            phase3_skipped = 0
            for file_path in revert_files:
                pct = int((file_idx / total_files) * 80)
                self.progress_updated.emit(pct, f"Reverting {file_path}...")
                file_idx += 1
                _yield_gil()

                if file_path in held_paz:
                    continue

                if file_path in new_files_to_delete:
                    # Deletion DEFERRED until after txn.commit():
                    # deleting before commit meant a failed commit
                    # rolled back to PAMTs that referenced already
                    # deleted files (audit finding C1, 2026-06-10).
                    game_path = self._game_dir / file_path.replace("/", os.sep)
                    if game_path.exists():
                        deferred_file_deletions.append(game_path)
                        deferred_file_rel[game_path] = file_path
                    continue

                game_path = self._game_dir / file_path.replace("/", os.sep)
                if game_path.exists():
                    try:
                        snap_row = self._db.connection.execute(
                            "SELECT file_hash, file_size FROM snapshots "
                            "WHERE file_path = ?", (file_path,)).fetchone()
                        if snap_row:
                            snap_hash, snap_size = snap_row
                            if (game_path.stat().st_size == snap_size
                                    and hash_matches(game_path, snap_hash)):
                                phase3_skipped += 1
                                continue
                    except OSError:
                        pass

                vanilla_bytes = self._get_vanilla_bytes(file_path)
                if vanilla_bytes is None:
                    logger.warning("Cannot revert %s — no backup", file_path)
                    continue

                txn.stage_file(file_path, vanilla_bytes)
                if file_path.endswith(".pamt"):
                    modified_pamts[file_path.split("/")[0]] = vanilla_bytes

            if phase3_skipped:
                logger.info("Phase 3: skipped %d file(s) already matching "
                            "vanilla snapshot (no read/write needed)",
                            phase3_skipped)

            # ── Phase 3b: Safety net — restore orphaned modded files ────
            # Files can be left modded if a previous CDUMM version modified
            # them without recording a delta (e.g., PAMT PAZ size updates).
            # Scan all files with vanilla backups and restore any that differ
            # from the snapshot but aren't managed by an enabled mod.
            if not file_deltas:  # only when reverting everything
                try:
                    from cdumm.engine.snapshot_manager import hash_matches
                    snap_cursor = self._db.connection.execute(
                        "SELECT file_path, file_hash, file_size FROM snapshots")
                    already_staged = set(txn.staged_files()) if hasattr(txn, 'staged_files') else set()
                    for rel, snap_hash, snap_size in snap_cursor.fetchall():
                        if rel == "meta/0.papgt":
                            continue  # handled in Phase 4
                        if rel in already_staged:
                            continue  # already being reverted
                        game_file = self._game_dir / rel.replace("/", os.sep)
                        if not game_file.exists():
                            continue
                        try:
                            actual_size = game_file.stat().st_size
                            needs_restore = False
                            if actual_size != snap_size:
                                needs_restore = True
                            elif actual_size < 50 * 1024 * 1024:
                                # Small file — quick hash check
                                if not hash_matches(game_file, snap_hash):
                                    needs_restore = True
                            if needs_restore:
                                vanilla = self._get_vanilla_bytes(rel)
                                if vanilla:
                                    txn.stage_file(rel, vanilla)
                                    if rel.endswith(".pamt"):
                                        modified_pamts[rel.split("/")[0]] = vanilla
                                    logger.info("Safety net: restored orphan %s", rel)
                        except OSError:
                            pass
                except Exception as e:
                    logger.debug("Safety net scan failed: %s", e)

            _phase("Phase 4: PAPGT rebuild")
            # ── Phase 4: PAPGT ─────────────────────────────────────────
            self.progress_updated.emit(90, "Updating PAPGT...")

            # Check if any mod has a PAPGT delta (overlay mods that add
            # new directories ship their own PAPGT with correct entries/ordering).
            # BUT: skip mod-shipped PAPGTs from remapped mods — their PAPGT
            # references the original dir (e.g. 0036) not the remapped one
            # (e.g. 0043), so it's stale and would break other mods.
            papgt_deltas = file_deltas.get("meta/0.papgt", [])
            mod_papgt_data = None
            if papgt_deltas:
                # Check if the mod that ships PAPGT was remapped
                # by looking at whether its other files use the directory
                # referenced in its PAPGT or a different (remapped) one.
                use_mod_papgt = True
                for d in papgt_deltas:
                    dp = d.get("delta_path")
                    if not dp:
                        continue
                    # Find which mod this PAPGT belongs to
                    mod_row = self._db.connection.execute(
                        "SELECT mod_id FROM mod_deltas WHERE delta_path = ? LIMIT 1",
                        (dp,)).fetchone()
                    if not mod_row:
                        continue
                    # Get the mod's actual file paths (non-PAPGT)
                    mod_files = self._db.connection.execute(
                        "SELECT DISTINCT file_path FROM mod_deltas "
                        "WHERE mod_id = ? AND file_path != 'meta/0.papgt'",
                        (mod_row[0],)).fetchall()
                    mod_dirs = {f[0].split("/")[0] for f in mod_files}
                    # If any mod dir is >= 0036 and NOT 0036, the mod was remapped
                    has_remapped = any(
                        d.isdigit() and len(d) == 4 and int(d) >= 36 and d != "0036"
                        for d in mod_dirs
                    )
                    if has_remapped:
                        use_mod_papgt = False
                        logger.info("Skipping mod-shipped PAPGT — mod was remapped "
                                    "(dirs: %s)", mod_dirs)
                        break

                if use_mod_papgt:
                    # Don't use mod PAPGT as the full rebuild base.
                    # Mod-shipped PAPGTs often have string table formats that
                    # our parser can't handle, causing all vanilla directories
                    # to be removed. Instead, just ensure the mod's new
                    # directories exist on disk and let rebuild discover them.
                    logger.info("Mod ships PAPGT — new directories will be "
                                "discovered from disk during rebuild")

            # Clean up orphan mod directories (0036+) not used by any enabled mod.
            # Must happen before PAPGT rebuild so orphans aren't re-added.
            enabled_dirs = set()
            for fp in file_deltas:
                d = fp.split("/")[0]
                if d.isdigit() and len(d) == 4 and int(d) >= 36:
                    enabled_dirs.add(d)
            # Also include new files from enabled mods
            for fp, deltas in file_deltas.items():
                for d in deltas:
                    if d.get("is_new"):
                        mod_dir = fp.split("/")[0]
                        if mod_dir.isdigit() and len(mod_dir) == 4:
                            enabled_dirs.add(mod_dir)
            # Include the overlay directory (just created in Phase 1b)
            if hasattr(self, '_overlay_dir_name') and self._overlay_dir_name:
                enabled_dirs.add(self._overlay_dir_name)

            # External-tool protection (GitHub #83 mrkillerhomerxD): some
            # users layer a separate patcher on top (HAWT writes to 0036+
            # with its own 0.pamt + .paz). That directory is not in the
            # CDUMM vanilla snapshot, not managed by any CDUMM mod, but
            # has a fully-valid PAMT + PAZ pair on disk. Nuking it
            # silently breaks the external patch and the user's game
            # crashes at boot. Treat any 0036+ directory with a 0.pamt
            # file as externally-managed and leave it alone. Also pick
            # them up below for PAPGT rebuild discovery.
            user_protected = set()
            try:
                from cdumm.storage.config import Config as _Cfg
                _raw = _Cfg(self._db).get("protected_external_dirs") or ""
                if _raw.strip():
                    user_protected = {
                        s.strip() for s in _raw.split(",") if s.strip()}
            except Exception as _e:
                logger.debug("protected_external_dirs lookup failed: %s", _e)

            # GitHub #83 mrkillerhomerxD reported HAWT's 0036 still being
            # deleted on v3.3.6 even after the externally-managed-dir
            # protection landed. Add INFO logging at every decision branch
            # so the next bundle from a hit reveals which path fired.
            candidate_dirs = sorted(
                d for d in self._game_dir.iterdir()
                if d.is_dir() and d.name.isdigit() and len(d.name) == 4
                and int(d.name) >= 36
            )
            if candidate_dirs:
                logger.info(
                    "Orphan-cleanup scan: %d candidate dir(s) found at "
                    ">=0036; enabled_dirs=%s, user_protected=%s",
                    len(candidate_dirs),
                    sorted(enabled_dirs), sorted(user_protected))
            for d in candidate_dirs:
                if d.name in enabled_dirs:
                    logger.info(
                        "Orphan-cleanup: %s is in enabled_dirs, skip",
                        d.name)
                    continue
                if d.name in user_protected:
                    logger.info(
                        "Skipping orphan cleanup for user-protected dir: %s",
                        d.name)
                    continue
                # GitHub #141 mrkillerhomerxD: stale CDUMM-managed
                # overlay dirs from prior applies carry .pamt/.paz
                # files just like external-tool dirs, so the widened
                # protection in #83 was leaving them on disk and the
                # user accumulated dirs over time. Look for the
                # marker file CDUMM writes inside every overlay dir
                # it produces (apply_engine line ~2257). If the
                # marker is present AND this dir is not the current
                # overlay (already excluded via enabled_dirs above),
                # it is a stale CDUMM overlay and is safe to delete.
                marker_path = d / "_cdumm_overlay.marker"
                if marker_path.exists():
                    # Deletion DEFERRED until after txn.commit(); the
                    # PAPGT rebuild below excludes these via
                    # exclude_dirs so the new index never references
                    # them, while a failed commit rolls back to the
                    # OLD PAPGT with the dirs still on disk (audit
                    # finding C1, 2026-06-10: pre-commit rmtree made
                    # rollback restore an index pointing at deleted
                    # dirs, which crashes the game at boot).
                    deferred_dir_deletions.append(d)
                    logger.info(
                        "Stale CDUMM overlay dir %s queued for "
                        "post-commit deletion (carried "
                        "_cdumm_overlay.marker, not current overlay)",
                        d.name)
                    continue
                # Externally-managed dirs carry a .pamt + .paz pair on
                # disk. Originally the check was only ``0.pamt`` which
                # missed setups where the external tool numbered its
                # files differently (1.pamt, etc.) or wrote a .paz first
                # with the .pamt landing a moment later. Widen the check
                # to "any .pamt OR .paz file in the dir" — if anything
                # PAZ-shaped sits there, some other tool owns the slot
                # and we must not delete it.
                try:
                    has_paz_artifacts = any(
                        c.suffix.lower() in (".pamt", ".paz")
                        for c in d.iterdir()
                    )
                except OSError as _e:
                    logger.warning(
                        "Orphan-cleanup: could not list %s, treating "
                        "as protected to be safe: %s", d.name, _e)
                    has_paz_artifacts = True
                if has_paz_artifacts:
                    contents = []
                    try:
                        contents = sorted(c.name for c in d.iterdir())
                    except OSError:
                        pass
                    logger.info(
                        "Skipping orphan cleanup for externally-managed "
                        "dir %s (contents: %s)", d.name, contents)
                    continue
                # Check if directory is in snapshot (vanilla)
                snap_check = self._db.connection.execute(
                    "SELECT COUNT(*) FROM snapshots WHERE file_path LIKE ?",
                    (d.name + "/%",),
                ).fetchone()[0]
                if snap_check == 0:
                    deferred_dir_deletions.append(d)
                    logger.info(
                        "Orphan directory queued for post-commit "
                        "deletion: %s (not in snapshot, no PAZ "
                        "artifacts present)", d.name)
                else:
                    logger.info(
                        "Orphan-cleanup: %s is in vanilla snapshot, keep",
                        d.name)

            papgt_mgr = PapgtManager(self._game_dir, self._vanilla_dir)
            try:
                # exclude_dirs must cover BOTH whole-dir deletions and
                # dirs that lose their 0.pamt index via deferred FILE
                # deletions (disabled mods that added a whole directory).
                # Both kinds are still on disk now (deletion deferred to
                # post-commit), so without the second set the rebuilt
                # index keeps an entry for a dir that gets removed right
                # after commit -> "Missing directory NNNN" (GitHub #225).
                exclude_dirs = {d.name for d in deferred_dir_deletions}
                exclude_dirs |= _dirs_losing_pamt(deferred_file_deletions)
                papgt_bytes = papgt_mgr.rebuild(
                    modified_pamts, exclude_dirs=exclude_dirs)
                txn.stage_file("meta/0.papgt", papgt_bytes)
            except FileNotFoundError:
                logger.warning("PAPGT not found, skipping rebuild")

            _phase("Phase 5: Committing changes")
            self.progress_updated.emit(95, "Committing changes...")
            txn.commit()

            # Destructive deletions run ONLY after the commit landed:
            # a failed commit rolls back to the old PAMTs/PAPGT, which
            # still reference these files/dirs, so they must still be
            # on disk at that point (audit finding C1, 2026-06-10).
            import shutil as _shutil
            failed_file_deletions: set[str] = set()
            for fp in deferred_file_deletions:
                try:
                    fp.unlink()
                    logger.info(
                        "Deleted new file from disabled mod: %s", fp)
                    parent = fp.parent
                    if parent != self._game_dir and parent.exists():
                        if not any(parent.iterdir()):
                            parent.rmdir()
                            logger.info(
                                "Removed empty mod directory: %s",
                                parent.name)
                except OSError as _e:
                    logger.warning(
                        "Post-commit file deletion failed for %s: %s",
                        fp, _e)
                    if fp.exists():  # the unlink failed, not the rmdir after it
                        failed_file_deletions.add(deferred_file_rel.get(fp, ""))
            for d in deferred_dir_deletions:
                _shutil.rmtree(d, ignore_errors=True)
                logger.info("Post-commit cleanup removed %s", d.name)

            # pending_reverts: the rows loaded at the start are now undone,
            # or claimed by an enabled mod. A row whose new file is still on
            # disk stays, so the next Apply retries it: the committed PAPGT
            # already dropped its folder, and clearing the row would let the
            # next Phase 4 keep the folder and the rebuild list it again.
            # So do the rows Phase 3 held (_pending_rows_held). Rows
            # recorded while this Apply ran have higher ids and stay.
            if self._pending_reverts:
                try:
                    from cdumm.engine.pending_reverts import clear_pending_reverts
                    done = [pid for pid, fp, _new, _ep in self._pending_reverts
                            if fp not in failed_file_deletions
                            and pid not in self._pending_held]
                    clear_pending_reverts(self._db.connection, done)
                    logger.info("pending_reverts: cleared %d row(s), kept %d",
                                len(done), len(self._pending_reverts) - len(done))
                except Exception as _e:  # noqa: BLE001 - bookkeeping must never fail a committed apply
                    logger.warning("pending_reverts: clear failed, the next "
                                   "Apply retries: %s", _e)

            # Save fingerprint so next Apply can skip if nothing changed
            try:
                from cdumm.storage.config import Config as _Config
                fp_path = (
                    get_cdmods_root(_Config(self._db), self._game_dir)
                    / ".apply_fingerprint"
                )
                if self._pending_held:
                    # Held rows wait for the mod set to change, which changes
                    # the fingerprint anyway, so they keep the fast path.
                    settled_fingerprint = self._compute_apply_fingerprint(
                        [r for r in self._pending_reverts
                         if r[0] in self._pending_held], fingerprint_mods)
                fp_path.write_text(settled_fingerprint, encoding="utf-8")
            except Exception:
                pass

            _phase("DONE — Apply complete")
            self.progress_updated.emit(100, "Apply complete!")
            self.finished.emit()

        except Exception:
            txn.cleanup_staging()
            raise
        finally:
            txn.cleanup_staging()
            # End-of-run temp reclamation: the cross-layer stage roots
            # and the aggregated-JSON dir were consumed during this
            # apply; delete them now instead of leaking one dir per run
            # into %TEMP% (audit finding, 2026-06-11).
            self._cleanup_apply_temp_dirs()

    def _cleanup_apply_temp_dirs(self) -> None:
        """Delete temp dirs created for this apply run.

        Covers the ``cdumm_xlayer_*`` stage roots referenced by
        ``self._paz_dir_overrides`` (their canonical 0.pamt/0.paz copies
        feed Phase 1a extraction and are not needed once the run ends)
        and the ``cdumm_agg_*`` aggregated-JSON dir. Also drops the
        override map so any later resolver build re-collects instead of
        pointing at deleted paths. Safe to call more than once.
        """
        from cdumm.engine.temp_workspace import release_temp_dir
        overrides = getattr(self, "_paz_dir_overrides", None) or {}
        # Those of archives that turned out damaged aren't in the map now.
        roots = set(getattr(self, "_xlayer_roots", ()))
        roots.update(ov.get("stage_root") for ov in overrides.values())
        for root in roots - {None}:
            release_temp_dir(root)
        self._xlayer_roots = set()
        if hasattr(self, "_paz_dir_overrides"):
            try:
                del self._paz_dir_overrides
            except AttributeError:
                pass
        synth = getattr(self, "_synth_temp", None)
        if synth is not None:
            release_temp_dir(synth)
            self._synth_temp = None

    def _ensure_backups(self, file_deltas: dict, revert_files: list[str]) -> list[str]:
        """Create vanilla backups for all files about to be modified.

        Validates each backup against the snapshot hash to ensure we're
        backing up actual vanilla files, not modded ones. A dirty backup
        poisons the entire restore chain.

        Returns list of file paths that couldn't be backed up (game file
        doesn't match vanilla snapshot). Caller should abort if non-empty.
        """
        unbacked_files: list[str] = []
        self._vanilla_dir.mkdir(parents=True, exist_ok=True)

        # Always back up PAPGT — it's rebuilt on every Apply and the rebuild
        # produces different bytes from vanilla. Need the original for Revert.
        papgt_backup = self._vanilla_dir / "meta" / "0.papgt"
        if not papgt_backup.exists():
            game_papgt = self._game_dir / "meta" / "0.papgt"
            if game_papgt.exists():
                # Validate against snapshot before backing up
                snap = self._db.connection.execute(
                    "SELECT file_hash, file_size FROM snapshots WHERE file_path = ?",
                    ("meta/0.papgt",)).fetchone()
                if snap:
                    try:
                        actual_size = game_papgt.stat().st_size
                        if actual_size == snap[1]:
                            papgt_backup.parent.mkdir(parents=True, exist_ok=True)
                            _backup_copy(game_papgt, papgt_backup)
                            logger.info("Full vanilla backup: meta/0.papgt")
                    except OSError:
                        pass

        # Load snapshot hashes for validation
        snap_hashes: dict[str, tuple[str, int]] = {}
        try:
            cursor = self._db.connection.execute(
                "SELECT file_path, file_hash, file_size FROM snapshots")
            for rel, h, s in cursor.fetchall():
                snap_hashes[rel] = (h, s)
        except Exception:
            pass

        all_files = set(file_deltas.keys()) | set(revert_files)

        # ENTR deltas modify PAMTs during apply (Phase 2) without having
        # delta records. Back up PAMTs for any directory with ENTR deltas.
        # Also back up PATHC — texture mods modify it during apply.
        implicit_backups: set[str] = set()
        for file_path, deltas in file_deltas.items():
            if any(d.get("entry_path") for d in deltas) and "/" in file_path:
                pamt_path = file_path.rsplit("/", 1)[0] + "/0.pamt"
                implicit_backups.add(pamt_path)
        if "meta/0.pathc" in snap_hashes:
            implicit_backups.add("meta/0.pathc")

        for imp_path in implicit_backups:
            backup_path = self._vanilla_dir / imp_path.replace("/", os.sep)
            if not backup_path.exists():
                game_path = self._game_dir / imp_path.replace("/", os.sep)
                if game_path.exists() and self._verify_is_vanilla(
                        game_path, imp_path, snap_hashes):
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    _backup_copy(game_path, backup_path)
                    logger.info("Implicit vanilla backup: %s", imp_path)
        # A3 fix: emit per-file progress across the loop so the UI
        # advances from 2% through the backup phase (previously silent
        # until Phase 1 kicked in at 55% — users called this "stuck
        # at 2%"). Reserve 2-15 for backups, leaving 15+ for Phase 1.
        _total_backup_files = max(1, len(all_files))
        for backup_idx, file_path in enumerate(all_files):
            pct = 2 + int((backup_idx / _total_backup_files) * 13)
            self.progress_updated.emit(
                pct,
                f"Backing up vanilla files... "
                f"({backup_idx + 1}/{_total_backup_files}) {file_path}")
            delta_infos = file_deltas.get(file_path, [])

            # Skip revert-only files — they don't need new backups,
            # they need existing backups to restore FROM
            if not delta_infos:
                continue

            # Skip new files — no vanilla version to back up
            if all(d.get("is_new") for d in delta_infos) and delta_infos:
                continue

            # Skip mod directories (0036+) — these aren't vanilla files
            dir_num = file_path.split("/")[0]
            if dir_num.isdigit() and len(dir_num) == 4 and int(dir_num) >= 36:
                continue

            # PAMT files always get full backups — they're small (<14MB)
            # and range backups are unreliable when the PAMT structure changes.
            # ENTR deltas also need full backups (entry-level composition).
            has_bsdiff = self._has_bsdiff_delta(file_path)
            needs_full = has_bsdiff or file_path.endswith(".pamt")

            if needs_full:
                full_path = self._vanilla_dir / file_path.replace("/", os.sep)
                game_path = self._game_dir / file_path.replace("/", os.sep)
                if full_path.exists():
                    # Validate existing backup against snapshot
                    snap = snap_hashes.get(file_path)
                    if snap:
                        snap_hash, snap_size = snap
                        try:
                            backup_size = full_path.stat().st_size
                            is_contaminated = backup_size != snap_size
                            # Also verify hash for files where size matches
                            # (catches same-size but different-content contamination)
                            if not is_contaminated and snap_hash:
                                from cdumm.engine.snapshot_manager import hash_file
                                actual_hash, _ = hash_file(full_path)
                                if actual_hash != snap_hash:
                                    is_contaminated = True
                                    logger.debug("Backup hash mismatch for %s", file_path)

                            if is_contaminated:
                                # Backup is contaminated — try to refresh from game file
                                if game_path.exists() and self._verify_is_vanilla(
                                        game_path, file_path, snap_hashes):
                                    _backup_copy(game_path, full_path)
                                    logger.info(
                                        "Refreshed contaminated backup: %s", file_path)
                                else:
                                    # Both the backup and the live game
                                    # file diverge from the snapshot, so
                                    # the restore chain is poisoned.
                                    # Report it so the caller aborts
                                    # with the Steam-verify guidance
                                    # instead of silently proceeding.
                                    logger.warning(
                                        "Backup for %s is contaminated and game file "
                                        "is modded; cannot safely back up.",
                                        file_path)
                                    unbacked_files.append(file_path)
                        except OSError:
                            pass
                else:
                    if game_path.exists():
                        is_vanilla = self._verify_is_vanilla(game_path, file_path, snap_hashes)
                        if is_vanilla:
                            full_path.parent.mkdir(parents=True, exist_ok=True)
                            _backup_copy(game_path, full_path)
                            logger.info("Full vanilla backup: %s", file_path)
                        else:
                            # Game file is modded and no vanilla backup
                            # exists: composing from this base would bake
                            # foreign bytes into the result and revert
                            # could never restore. Report it so the
                            # caller's abort path fires with actionable
                            # advice (Steam verify + Fix Everything).
                            # This list was previously never appended to,
                            # which left the caller's abort path dead and
                            # silently proceeded without any backup.
                            logger.warning(
                                "No vanilla backup for %s and game file is modded; "
                                "cannot safely back up.",
                                file_path)
                            unbacked_files.append(file_path)
            else:
                # Byte-range backup — only the positions mods touch
                ranges = self._get_all_byte_ranges(file_path)
                if ranges:
                    _save_range_backup(
                        self._game_dir, self._vanilla_dir, file_path, ranges)

        return unbacked_files

    def _verify_is_vanilla(self, game_path: Path, file_path: str,
                           snap_hashes: dict[str, tuple[str, int]]) -> bool:
        """Check if a game file matches its snapshot hash (is truly vanilla)."""
        snap = snap_hashes.get(file_path)
        if snap is None:
            return False  # not in snapshot = not a vanilla file

        snap_hash, snap_size = snap
        # Quick size check first
        try:
            if game_path.stat().st_size != snap_size:
                return False
        except OSError:
            return False

        # Full hash check for small files (<50MB). For large files, trust
        # the size match — hashing 900MB PAZ on every apply is too slow.
        if snap_size < 50 * 1024 * 1024:
            from cdumm.engine.snapshot_manager import hash_file
            try:
                current_hash, _ = hash_file(game_path)
                return current_hash == snap_hash
            except Exception:
                return False

        return True  # large file, size matches

    def _has_bsdiff_delta(self, file_path: str) -> bool:
        """Check if any mod delta for this file is bsdiff format."""
        cursor = self._db.connection.execute(
            "SELECT md.delta_path FROM mod_deltas md "
            "JOIN mods m ON md.mod_id = m.id "
            "WHERE md.file_path = ? AND m.mod_type = 'paz'",
            (file_path,),
        )
        for (delta_path,) in cursor.fetchall():
            try:
                with open(delta_path, "rb") as f:
                    magic = f.read(4)
                if magic != SPARSE_MAGIC:
                    return True
            except OSError:
                continue
        return False

    def _get_all_byte_ranges(self, file_path: str) -> list[tuple[int, int]]:
        """Get union of all mod byte ranges for a file."""
        cursor = self._db.connection.execute(
            "SELECT byte_start, byte_end FROM mod_deltas "
            "WHERE file_path = ? AND byte_start IS NOT NULL",
            (file_path,),
        )
        return [(row[0], row[1]) for row in cursor.fetchall()]

    def _compose_file(self, file_path: str, deltas: list[dict]) -> bytes | None:
        """Compose a file by starting from vanilla and applying deltas.

        Handles three delta types:
        - ENTR (entry-level): decompressed PAMT entry content, repacked per-entry
        - FULL_COPY/bsdiff: replace entire file
        - SPRS: sparse byte-level patches

        JSON patch merging: when multiple mods have json_patches data for the
        same decompressed game file, their patches are merged at the decompressed
        level (three-way merge against vanilla) instead of last-wins at PAZ level.

        ENTR deltas are applied first (different entries compose perfectly),
        then byte-level deltas on top for backward compatibility.
        """
        # Check for JSON patch merge opportunities BEFORE byte-level composition.
        # If multiple mods have json_patches for the same game file, merge them
        # into a single ENTR-style delta, then skip their byte deltas.
        merged_deltas, remaining_deltas = self._merge_json_patch_deltas(
            file_path, deltas)

        # Separate entry-level and byte-level deltas from remaining
        entry_deltas = [d for d in remaining_deltas if d.get("entry_path")]
        # Include merged deltas as entry deltas
        entry_deltas.extend(merged_deltas)
        byte_deltas = [d for d in remaining_deltas if not d.get("entry_path")]
        shipped = len(entry_deltas)
        entry_deltas = self._without_empty_files(
            file_path, entry_deltas, every=bool(byte_deltas))
        if shipped and not entry_deltas and not byte_deltas:
            return None         # nothing is left to change in this archive

        # ── Semantic merge: when multiple mods touch the same PABGB entry ──
        # Try field-level merge instead of last-wins. Falls back silently.
        if len(entry_deltas) > 1:
            entry_deltas = self._try_semantic_merge(file_path, entry_deltas)

        # ── Overlay routing: ENTR-only files go to overlay PAZ ──
        # If a file has ONLY entry deltas (no byte-range), route all entries
        # to the overlay builder. The original PAZ is left untouched.
        # Exception: force_inplace mods bypass overlay (for game dirs that
        # merge base+overlay entries instead of overlay-wins).
        any_force_inplace = any(d.get("force_inplace") for d in remaining_deltas)
        if entry_deltas and not byte_deltas and (
                not any_force_inplace
                or getattr(self, "_runtime_root", None) is not None
                or getattr(self, "_inplace_root", None) is not None):
            by_entry: dict[tuple, list[dict]] = {}
            for i, d in enumerate(entry_deltas):
                ep = d.get("entry_path") or d.get("_merged_metadata", {}).get("entry_path")
                if not ep:
                    continue
                # Every mod's texture list is kept: they are merged below.
                every = self._is_texture_list(ep, file_path)
                by_entry.setdefault((ep, i if every else None), []).append(d)
            for entry_path, every, d, content, metadata in \
                    self._read_entry_rows(by_entry):
                if "pamt_dir" not in metadata and "/" in file_path:
                    metadata["pamt_dir"] = file_path.split("/")[0]
                metadata.setdefault("entry_path", entry_path)
                # Propagate mod_name from the delta dict so the size-merge
                # fallback warning at _merge_same_target_overlay_entries can
                # name the actual mod that got dropped, not "mod #0".
                # DerBambusbjoern report 2026-04-30: dropsetinfo conflict
                # warning showed "Dropped: 'mod #0'" because metadata lost
                # the name during routing.
                if "mod_name" not in metadata:
                    name_from_d = d.get("mod_name")
                    if name_from_d:
                        metadata["mod_name"] = name_from_d
                if "priority" not in metadata and "priority" in d:
                    metadata["priority"] = d["priority"]
                if every is not None:
                    metadata["mod_id"] = d.get("mod_id")
                _made_by(metadata, d)
                self._overlay_entries.append((content, metadata))
                logger.info("Routed to overlay: %s in %s from %s",
                            entry_path, file_path, d.get("mod_name", "?"))
            return None  # Don't modify the original PAZ

        # Get vanilla content
        full_vanilla = self._vanilla_dir / file_path.replace("/", os.sep)
        if full_vanilla.exists():
            current = full_vanilla.read_bytes()
        else:
            game_path = self._game_dir / file_path.replace("/", os.sep)
            if not game_path.exists():
                logger.warning("Game file not found: %s", file_path)
                return None

            current_buf = bytearray(game_path.read_bytes())
            range_entries = _load_range_backup(self._vanilla_dir, file_path)
            if range_entries:
                _apply_ranges_to_buf(current_buf, range_entries)
            current = bytes(current_buf)

        vanilla_size = len(current)

        # ── Entry-level deltas (script mods) ───────────────────────
        if entry_deltas:
            current = self._apply_entry_deltas(
                file_path, bytearray(current), entry_deltas)

        # ── Byte-level deltas (zip/JSON/legacy mods) ───────────────
        if not byte_deltas:
            return current

        # Classify byte deltas by type
        full_replace = []
        sprs_shifted = []
        size_preserving = []

        for d in byte_deltas:
            dp = Path(d["delta_path"])
            try:
                with open(dp, "rb") as f:
                    magic = f.read(4)
            except OSError:
                continue

            if magic == b"FULL" or (magic == b"BSDI"):
                full_replace.append(d)
            elif _delta_changes_size(dp, vanilla_size):
                sprs_shifted.append(d)
            else:
                size_preserving.append(d)

        # Step 1: Apply ONE full-replace delta (the priority winner).
        # When multiple mods ship a full-replace bsdiff for the same
        # .paz, each bsdiff was computed against vanilla. Applying
        # them sequentially feeds the second bsdiff a non-vanilla
        # input (the first mod's output), which produces a corrupted
        # paz: the bsdiff control stream issues copies/inserts that
        # don't reconcile with the actual base bytes, the result is
        # truncated or scrambled, and PAMT entries point past the
        # end of the file → game crashes on launch.
        # Bug confirmed 2026-05-08 against Graphics Mod (Nexus 651)
        # + Vaxis Water Physics Overhaul Mod (Nexus 2376) both
        # full-replacing 0003/0.paz: the staged paz was 756563 bytes
        # but PAMT expected 816735, the trailing renderpass entries
        # all failed LZ4 decompression with "expected another byte,
        # found none" or "offset to copy not contained in
        # decompressed buffer".
        # Sort by priority so the highest-priority mod wins
        # deterministically. Lower priority value wins in CDUMM.
        if full_replace:
            full_replace_sorted = sorted(
                full_replace,
                key=lambda d: d.get("priority", 0))
            winner = None
            while full_replace_sorted and winner is None:
                try:
                    current = apply_delta_from_file(
                        current, Path(full_replace_sorted[0]["delta_path"]))
                    winner = full_replace_sorted[0]
                    logger.info(
                        "Applied full-replace delta for %s from %s",
                        file_path, winner.get("mod_name", "?"))
                except ValueError as e:
                    # Truncated "BSDI" header that is not a full BSDIFF40
                    # magic: the next mod's is used instead of replacing
                    # the file with the raw delta bytes.
                    self._warn_corrupt_delta(full_replace_sorted.pop(0), e)
            if len(full_replace_sorted) > 1:
                skipped = [
                    d.get("mod_name", "?")
                    for d in full_replace_sorted[1:]
                ]
                # Plain-English banner. Replaces the previous
                # dev-style version that confused users (Faisal
                # screenshot 2026-05-09). Matches the overlay-merge
                # branch's voice for consistency.
                winner_name = winner.get("mod_name", "?")
                shown = skipped[:5]
                more = len(skipped) - len(shown)
                names_block = ", ".join(f"'{n}'" for n in shown)
                if more > 0:
                    names_block += f" and {more} more"
                if len(skipped) == 1:
                    msg = (
                        f"'{shown[0]}' could not be applied."
                        f" '{winner_name}' is changing the same game"
                        f" data and CDUMM can only keep one of them."
                        f" To use '{shown[0]}' instead,"
                        f" move it higher in the mod list"
                        f" than '{winner_name}'."
                        f" (File: {file_path})"
                    )
                else:
                    msg = (
                        f"Some mods could not be applied:"
                        f" {names_block}. '{winner_name}' is changing"
                        f" the same game data and CDUMM can only keep"
                        f" one. To activate one of these,"
                        f" move it higher in the mod list"
                        f" than '{winner_name}'."
                        f" (File: {file_path})"
                    )
                logger.warning(msg)
                if hasattr(self, "_soft_warnings"):
                    self._soft_warnings.append(msg)
                try:
                    self.warning.emit(msg)
                except Exception:
                    pass

        # Step 2: Apply SPRS deltas that shift file size
        for d in sprs_shifted:
            try:
                current = apply_delta_from_file(
                    current, Path(d["delta_path"]))
            except ValueError as e:
                # Corrupt/unrecognized delta: skip this one mod's delta
                # instead of replacing the game file with garbage or
                # aborting the whole apply.
                self._warn_corrupt_delta(d, e)
        sprs_shifted = [d for d in sprs_shifted if not d.get("_skipped")]

        if not size_preserving:
            return current

        # Step 3: Apply same-size SPRS patches on top
        shift = len(current) - vanilla_size
        if shift != 0 and (full_replace or sprs_shifted):
            if sprs_shifted:
                insertion_point = _find_insertion_point(
                    Path(sprs_shifted[0]["delta_path"]))
            else:
                insertion_point = vanilla_size

            if insertion_point < vanilla_size:
                logger.info(
                    "PAZ shift detected: %+d bytes at offset %d, "
                    "adjusting %d remaining delta(s)",
                    shift, insertion_point, len(size_preserving))
                result = bytearray(current)
                for d in size_preserving:
                    try:
                        _apply_sparse_shifted(
                            result, Path(d["delta_path"]), insertion_point,
                            shift)
                    except ValueError as e:
                        self._warn_corrupt_delta(d, e)
                return bytes(result)

        for d in size_preserving:
            try:
                current = apply_delta_from_file(
                    current, Path(d["delta_path"]))
            except ValueError as e:
                self._warn_corrupt_delta(d, e)
        return current

    def _read_entry_rows(self, by_entry: dict[tuple, list[dict]]):
        """Of each file the last mod's copy, or the next one's if it
        doesn't read. Every mod's where they are put together later, each at
        its own priority, with what other mods' patches and archives bring
        of the file (``_merge_same_target_overlay_entries``)."""
        from cdumm.engine.delta_engine import load_entry_delta
        for (entry_path, every), rows in by_entry.items():
            both = every is None and self._joined_later(entry_path)
            for d in rows if both else reversed(rows):
                if d.get("_merged_content") is not None:
                    content = d["_merged_content"]
                    metadata = d["_merged_metadata"]
                elif d.get("delta_path"):
                    try:
                        content, metadata = load_entry_delta(
                            Path(d["delta_path"]))
                        metadata["delta_path"] = d["delta_path"]
                    except Exception as e:  # noqa: BLE001 - told to the user
                        self._warn_entr_load_failure(d, e)
                        continue
                else:
                    continue
                yield entry_path, every, d, content, metadata
                if not both:
                    break

    def _whole_paths(self) -> dict:
        """The ``cache`` of ``resolve_full_game_path`` for this Apply. The
        game's indexes are big, and the plugin route never changes them."""
        lists = getattr(self, "_texture_lists", None)
        return {} if lists is None else lists.paths

    def _note_copies(self) -> None:
        """Keep the files several mods ship, for ``_say_lost_copies``."""
        from cdumm.engine import runtime_apply as _ra
        by_path: dict[str, list[tuple[bytes, dict]]] = {}
        cache = self._whole_paths()
        for body, meta in self._overlay_entries:
            path = str(meta.get("full_path") or meta.get("entry_path") or "")
            if not _is_plain_file(path):
                continue
            full, why = _ra.resolve_full_game_path(
                self._game_dir, str(meta.get("pamt_dir") or ""), path, cache)
            if full and not why:
                by_path.setdefault(full, []).append((body, meta))
        self._copies_of = {
            p: its for p, its in by_path.items() if len(its) > 1}

    def _say_lost_copies(self, planned: list, said: list[str]) -> None:
        """Name the mods whose copy of a file isn't used, because a mod
        higher in the list has it too: once for two mods, with the files.
        Not the ones the player reads about already (``said`` has the
        plan's), nor a copy that is the game's own file or the served one.
        """
        from cdumm.engine import runtime_apply as _ra

        def form(path: str, body: bytes) -> bytes:
            try:
                return _ra.runtime_plain_dds(body) \
                    if path.endswith(".dds") else body
            except ValueError:
                return body

        served = {e.game_path: e for e in planned}
        names: dict[object, str] = {}
        lost: dict[tuple[object, tuple[str, ...]], list[str]] = {}
        copies_of, self._copies_of = getattr(self, "_copies_of", {}), {}
        for path, copies in copies_of.items():
            apply_progress.tick()
            ent = served.get(path)
            if ent is None:
                continue
            inside = {mod for mod, _, _ in ent.made_by}
            # a patch is named only where no other mod's file is the reason
            ships = {mod for _, m in copies if "_aggregated_from" not in m
                     and "_patched" not in m for mod, _, _ in _ra.mods_in(m)}
            ships.update(*(m.get("_made_on_mod", ()) for _, m in copies))
            used = [b for b, m in copies
                    if {mod for mod, _, _ in _ra.mods_in(m)} <= inside]
            game = None
            for body, meta in copies:
                out = [m for m in _ra.mods_in(meta)
                       if m[0] not in inside and not any(t.startswith(
                           f"'{m[1]}' was installed without {path}: ")
                           for t in said)]
                if not out or "_told" in meta or "_patched" in meta \
                        or "_aggregated_from" in meta \
                        or body in used or form(path, body) == ent.body:
                    continue
                if game is None:
                    game = self._game_file(path) or b""
                if body == game:
                    continue
                for mod, name, prio in out:
                    names[mod] = name
                    better = [m for m in ent.made_by if m[2] <= prio]
                    by = [n for _, n, _ in
                          [m for m in better if m[0] in ships]
                          or better or ent.made_by]
                    its = lost.setdefault(
                        (mod, tuple(dict.fromkeys(by))), [])
                    if path not in its:
                        its.append(path)
        for (mod, by), paths in lost.items():
            more = f" (+{len(paths) - 3})" if len(paths) > 3 else ""
            self._say_left_out(_ra.left_out(
                names[mod], ", ".join(paths[:3]) + more,
                _ra.WHY_BOTH if by == (names[mod],) else
                f"'{', '.join(by)}' has a file or folder of the same name "
                f"and a higher priority"))

    def _game_file(self, path: str) -> bytes | None:
        """The game's own file of this whole path, on the runtime plugin
        route, which never changes the game's archives."""
        from cdumm.archive.same_name import whole_path
        from cdumm.engine.json_patch_handler import (
            _extract_from_paz,
            _find_pamt_entry,
        )
        from cdumm.engine.runtime_apply import normalize_game_path
        e = _find_pamt_entry(path, self._game_dir)
        if e is None or normalize_game_path(e.full_path or whole_path(
                Path(e.paz_file).parent / "0.pamt", e) or "") != path:
            return None
        try:
            return bytes(_extract_from_paz(e))
        except Exception as ex:  # noqa: BLE001 - only asked to compare
            logger.warning("%s not read from the game: %s", path, ex)
            return None

    def _leave_out_broken_textures(self) -> None:
        """Of several mods' copies of a texture the best is used; when the
        game can't be given that one, name it and use the next."""
        from cdumm.engine import runtime_apply as _ra
        by_path: dict[tuple, list[int]] = {}
        for i, (_, meta) in enumerate(self._overlay_entries):
            path = str(meta.get("entry_path") or "")
            if path.lower().endswith(".dds"):
                by_path.setdefault(
                    (meta.get("pamt_dir"), path), []).append(i)
        gone: set[int] = set()
        for (_, path), copies in by_path.items():
            if len(copies) == 1:
                continue
            copies.sort(key=lambda i: (
                self._overlay_entries[i][1].get("priority", 10_000), -i))
            bad = []
            for i in copies:
                body, meta = self._overlay_entries[i]
                why = _ra.texture_reason(body)
                if why is None:
                    break
                logger.warning("Runtime plugin: %s: %s", path, why)
                bad.append((i, _ra.left_out(
                    meta.get("mod_name"), meta.get("full_path") or path,
                    _ra.WHY_NOT_DDS if why == _ra.NOT_DDS
                    else _ra.WHY_TEXTURE)))
            for i, msg in bad:
                gone.add(i)
                self._say_left_out(msg)
        if gone:
            self._overlay_entries = [
                e for i, e in enumerate(self._overlay_entries)
                if i not in gone]

    def _warn_corrupt_delta(self, d: dict, exc: Exception) -> None:
        """Surface a per-delta corruption skip (unknown delta magic).

        apply_delta no longer falls back to raw replacement for
        unrecognized magics (a truncated delta would silently replace a
        game file with garbage); callers downgrade the raised ValueError
        to a per-file skip through here. The row is marked ``_skipped``.
        """
        d["_skipped"] = True
        from cdumm.engine.delta_engine import DeltaSourceMismatch
        mod_name = d.get("mod_name") or "(unknown mod)"
        if isinstance(exc, DeltaSourceMismatch):
            # Not corrupt: made from another version of the file than the
            # one it now applies to. Re-importing doesn't change that.
            msg = (
                f"Mod '{mod_name}' was skipped for "
                f"{d.get('file_path', 'this file')}: its patch was made "
                f"from another version of that file than the one it "
                f"applies to (the game's after an update, or the file as "
                f"other mods before it changed it). Get a version of the "
                f"mod made for your game version, or change the load "
                f"order. Error: {exc}"
            )
        else:
            msg = (
                f"Mod '{mod_name}' has a corrupt stored delta and was "
                f"skipped for this file. Re-import the mod to regenerate "
                f"it. Affected file: {d.get('delta_path', '?')}. "
                f"Error: {exc}"
            )
        logger.warning(msg)
        if hasattr(self, "_soft_warnings"):
            self._soft_warnings.append(msg)
        try:
            self.warning.emit(msg)
        except Exception:
            pass

    def _is_texture_list(self, entry_path: str, file_path: str) -> bool:
        """True for a texture list of the game's: every mod's copy goes to
        ``TextureLists.merge``, so no step before it may drop one."""
        lists = getattr(self, "_texture_lists", None)
        # An XML-only import stores the archive's full path.
        return lists is not None and lists.target(
            entry_path, Path(file_path).parent.name) is not None

    def _joined_later(self, path: str) -> bool:
        """Whether mods' whole copies of a file stay apart until what JSON
        mods change in it is there too (``_with_patches``)."""
        return _is_plain_file(path) and (
            getattr(self, "_runtime_root", None) is not None
            or getattr(self, "_inplace_root", None) is not None)

    def _try_semantic_merge(self, file_path: str,
                           entry_deltas: list[dict]) -> list[dict]:
        """Attempt semantic field-level merge for overlapping ENTR deltas.

        When multiple mods modify the same PABGB entry, semantic merge
        combines their changes at the field level instead of last-wins.
        Falls back to the original deltas if semantic merge is unavailable.
        """
        from cdumm.engine.delta_engine import load_entry_delta

        # Group deltas by entry_path
        by_entry: dict[str, list[dict]] = {}
        for d in entry_deltas:
            ep = d.get("entry_path", "")
            if ep and not self._is_texture_list(ep, file_path):
                by_entry.setdefault(ep, []).append(d)

        # Only attempt merge on entries with 2+ mods
        entries_to_merge = {ep: ds for ep, ds in by_entry.items() if len(ds) > 1}
        if not entries_to_merge:
            return entry_deltas

        try:
            from cdumm.semantic.parser import identify_table_from_path
        except ImportError:
            return entry_deltas

        merged_deltas = list(entry_deltas)  # start with original list

        # Tell the user what's happening BEFORE the merge loop runs.
        # This phase can take 10-30+ seconds with many overlapping mods
        # and the percentage doesn't move during it (we're still on the
        # same file). Without this emit, progress looks frozen.
        total_entries = len(entries_to_merge)
        total_mods = sum(len(d) for d in entries_to_merge.values())
        try:
            apply_progress.stage(
                f"Merging {total_mods} mods into {total_entries} entries "
                f"in {file_path} (this can take a while with many mods)...")
        except Exception:
            pass

        for idx, (entry_path, conflicting) in enumerate(entries_to_merge.items()):
            # Skip byte-merge entirely for self-contained binary blobs
            # (textures, audio, images, unknown formats). Merging a
            # DDS texture from two mods produces a corrupt Frankenstein
            # file the GPU chokes on. Last-wins is the right fallback
            # for these formats. Nexus regression mrkillerhomer
            # 2026-05-03 (texture mods 920/2233/2126 broke on v3.2.8).
            # Some are put together with the rest there is of the file, where
            # each has its own priority (_with_patches).
            if not _entry_supports_byte_merge(entry_path) \
                    or self._joined_later(entry_path):
                logger.debug(
                    "skipping merge for %s (extension not in byte-"
                    "merge whitelist; falling through to last-wins)",
                    entry_path)
                continue
            # Populate mod_bodies BEFORE the table_name check so the byte-
            # merge tier 2 fallback below works for entries that aren't
            # known pabgb tables. GitHub #59 (DoRoon, 2026-05-01): two
            # mods on the same non-pabgb entry (sequencer .paseq, NPC
            # interaction definition, .paac, etc.) used to hit
            # `if not table_name: continue` and skip the byte-merge
            # entirely, last-wins silently dropped one mod's changes.
            mod_bodies: dict[str, bytes] = {}
            for d in conflicting:
                dp = d.get("delta_path")
                if not dp:
                    continue
                try:
                    content, _meta = load_entry_delta(Path(dp))
                    mod_bodies[d.get("mod_name", "unknown")] = content
                except Exception as e:
                    # R2: same Bug D class — surface to user instead of
                    # logger-only silence so corrupt entry deltas don't
                    # silently skip mods during merge.
                    self._warn_entr_load_failure(d, e)

            if len(mod_bodies) < 2:
                continue

            pamt_dir = file_path.split("/")[0]
            table_name = identify_table_from_path(entry_path)

            # Tier 1: schema-aware semantic merge, only for known pabgb
            # tables. Falls through to byte-merge tier 2 (always-on)
            # below if it can't run or doesn't produce a merged body.
            if table_name:
                try:
                    from cdumm.semantic.engine import SemanticEngine
                    engine = SemanticEngine(self._db)

                    header_entry_path = header_path_for(entry_path)
                    header_bytes = self._extract_sibling_entry(
                        pamt_dir, header_entry_path)
                    vanilla_content = self._get_vanilla_entry_content(
                        file_path, entry_path)

                    if header_bytes and vanilla_content:
                        # Heartbeat so the progress bar text changes for huge
                        # tables. analyze_bytes can take many seconds on
                        # 6000+ record tables like iteminfo with multiple
                        # conflicting mods. Without this emit, the bar
                        # message stays stale on the same file/percentage.
                        try:
                            apply_progress.stage(
                                f"Merging entry {idx + 1}/{total_entries} in "
                                f"{file_path}: {entry_path} ({len(mod_bodies)} mods)...")
                        except Exception:
                            pass

                        result = engine.analyze_bytes(
                            table_name, vanilla_content, header_bytes,
                            mod_bodies)
                        if result and not result.has_conflicts:
                            merged_body = engine.build_merged_body(
                                table_name, vanilla_content, header_bytes,
                                result.table_changeset)
                            if merged_body and merged_body != vanilla_content:
                                merged_meta = {
                                    "pamt_dir": pamt_dir,
                                    "entry_path": entry_path,
                                    "_semantic_merged": True,
                                }
                                first_d = conflicting[0]
                                _, first_meta = load_entry_delta(
                                    Path(first_d["delta_path"]))
                                merged_meta.update({
                                    k: first_meta[k] for k in (
                                        "paz_index", "compression_type", "flags",
                                        "vanilla_offset", "vanilla_comp_size",
                                        "vanilla_orig_size", "encrypted")
                                    if k in first_meta
                                })
                                merged_d = dict(first_d)
                                merged_d["_merged_content"] = merged_body
                                merged_d["_merged_metadata"] = merged_meta
                                merged_d["mod_name"] = _compose_merged_mod_name(
                                    list(mod_bodies.keys()), "semantic merge")
                                ep_set = {entry_path}
                                merged_deltas = [
                                    d for d in merged_deltas
                                    if d.get("entry_path") not in ep_set
                                ]
                                merged_deltas.append(merged_d)
                                logger.info(
                                    "Semantic merge SUCCESS: %s, %s",
                                    entry_path, result.summary)
                                continue

                        if result and result.has_conflicts:
                            logger.info(
                                "Semantic merge: %d conflict(s) in %s, "
                                "trying byte-merge fallback",
                                len(result.conflicts), entry_path)
                    else:
                        logger.debug(
                            "Semantic merge skipped for %s: missing %s",
                            entry_path,
                            "PABGH header" if not header_bytes
                            else "vanilla body")
                except Exception as e:
                    logger.debug(
                        "Semantic merge failed for %s: %s", entry_path, e)

            # JMM-parity byte-level fallback (MergeCompiledModFiles). Fires
            # when the schema-aware semantic merge couldn't cleanly combine
            # the conflicting entries. We have vanilla + each mod's body in
            # memory already — walk each mod's bytes against vanilla, copy
            # differing runs into a shared buffer, log overlaps.
            try:
                vanilla_for_bytes = self._get_vanilla_entry_content(
                    file_path, entry_path)
                if vanilla_for_bytes and mod_bodies and len(mod_bodies) >= 2:
                    from cdumm.engine.compiled_merge import merge_compiled_mod_files
                    ordered = list(mod_bodies.items())  # priority order preserved
                    # merge_compiled_mod_files always emits a buffer
                    # the same length as vanilla and silently drops
                    # bytes past that length. If any mod grew or
                    # shrank the body (inserts of new XML elements,
                    # added attributes, etc.), three-way byte-merge
                    # would truncate the inserts mid-token, producing
                    # malformed XML/CSS/HTML that the engine accepts
                    # at parse but renders unusable. Fall back to the
                    # priority-winning mod's full body when ANY
                    # contributor changes the file size, mirroring the
                    # guard in _merge_same_target_overlay_entries.
                    # Bug confirmed 2026-05-08 against Faster
                    # Interactions All RAW (Nexus 146): the mod adds
                    # 789 bytes to ui/inputmap_common.xml; when stacked
                    # with Better Radial Menus + No Intro the byte-
                    # merge truncated those bytes, the resulting
                    # inputmap loaded but no input action dispatched,
                    # the user could not even ALT+F4 out of the game.
                    size_changed = [
                        (n, len(body)) for n, body in ordered
                        if len(body) != len(vanilla_for_bytes)
                    ]
                    if size_changed:
                        self._inplace_other_size(
                            entry_path, len(vanilla_for_bytes), size_changed)
                        winner_name, winner_body = ordered[-1]
                        # Plain-English banner. Replaces the previous
                        # dev-style version that confused users
                        # (Faisal screenshot 2026-05-09). Matches the
                        # overlay-merge branch's voice for consistency.
                        dropped_names = [n for n, body in ordered[:-1]
                                         if body != winner_body]
                        shown = dropped_names[:5]
                        more = len(dropped_names) - len(shown)
                        names_block = ", ".join(
                            f"'{n}'" for n in shown)
                        if more > 0:
                            names_block += f" and {more} more"
                        if len(dropped_names) == 1:
                            msg = (
                                f"'{shown[0]}' could not be applied."
                                f" It changes the same game data as"
                                f" '{winner_name}' but in a way that"
                                f" cannot be combined with the others."
                                f" To use '{shown[0]}' instead,"
                                f" move it higher in the mod list"
                                f" than '{winner_name}'."
                                f" (File: {entry_path})"
                            )
                        else:
                            msg = (
                                f"Some mods could not be applied:"
                                f" {names_block}. They change the same"
                                f" game data as '{winner_name}' in a"
                                f" way that cannot be combined with the"
                                f" others. To activate one,"
                                f" move it higher in the mod list"
                                f" than '{winner_name}'."
                                f" (File: {entry_path})"
                            )
                        if dropped_names:
                            logger.warning(msg)
                            if hasattr(self, "_soft_warnings"):
                                self._soft_warnings.append(msg)
                            try:
                                self.warning.emit(msg)
                            except Exception:
                                pass
                        merged_body, warnings = winner_body, []
                    else:
                        merged_body, warnings = merge_compiled_mod_files(
                            vanilla_for_bytes, ordered)
                    if warnings:
                        logger.info(
                            "byte-merge: %d byte-range overlap(s)",
                            len(warnings))
                        for w in warnings:
                            logger.debug("byte-merge: %s", w)
                    if merged_body and merged_body != vanilla_for_bytes:
                        from cdumm.engine.delta_engine import load_entry_delta
                        pamt_dir = file_path.split("/")[0]
                        merged_meta = {
                            "pamt_dir": pamt_dir,
                            "entry_path": entry_path,
                            "_byte_merged": True,
                        }
                        first_d = conflicting[0]
                        _, first_meta = load_entry_delta(Path(first_d["delta_path"]))
                        merged_meta.update({
                            k: first_meta[k] for k in (
                                "paz_index", "compression_type", "flags",
                                "vanilla_offset", "vanilla_comp_size",
                                "vanilla_orig_size", "encrypted")
                            if k in first_meta
                        })
                        merged_d = dict(first_d)
                        merged_d["_merged_content"] = merged_body
                        merged_d["_merged_metadata"] = merged_meta
                        merged_d["mod_name"] = _compose_merged_mod_name(
                            list(mod_bodies.keys()), "byte merge")
                        ep_set = {entry_path}
                        merged_deltas = [
                            d for d in merged_deltas
                            if d.get("entry_path") not in ep_set
                        ]
                        merged_deltas.append(merged_d)
                        logger.info(
                            "Byte-merge fallback SUCCESS: %s — %d mod(s) merged, "
                            "%d overlap warning(s)",
                            entry_path, len(ordered), len(warnings))
            except Exception as e:
                logger.debug("Byte-merge fallback failed for %s: %s",
                             entry_path, e)

        return merged_deltas

    def _usable(self, base: Path, entry) -> bool:
        """Whether ``entry``'s bytes in ``base`` can pass for the game's
        own: its archive holds them and, when the game's own archive stands
        in for the backup's, that hasn't been changed. The runtime plugin
        route reads the game first and never changes it."""
        from cdumm.engine.game_source import (
            GameFileError,
            GameSource,
            entry_is_whole,
        )
        if not entry_is_whole(entry):
            # no archive beside the backup's index is the normal state
            usual = base != self._game_dir \
                and not Path(entry.paz_file).exists()
            logger.log(logging.DEBUG if usual else logging.WARNING,
                       "%s doesn't hold %s; not read from there",
                       entry.paz_file, entry.path)
            return False
        if base != self._game_dir \
                or getattr(self, "_runtime_root", None) is not None:
            return True
        if getattr(self, "_game_source", None) is None:
            self._game_source = GameSource(
                self._game_dir, self._vanilla_dir, self._db)
        paz = Path(entry.paz_file)
        try:
            self._game_source.check_game_file(f"{paz.parent.name}/{paz.name}")
        except GameFileError as e:
            logger.warning("%s not read from the game: %s", entry.path, e)
            return False
        return True

    @staticmethod
    def _same_name_entry(pamt_path: Path, entry_path: str):
        """The entry whose whole path is ``entry_path`` when several files
        of the archive have its name, else None."""
        from cdumm.archive.same_name import same_name_entries
        return next(
            (e for e in same_name_entries(pamt_path, entry_path)
             if e.path.lower() == entry_path.lower()), None)

    def _extract_sibling_entry(self, pamt_dir: str, entry_path: str) -> bytes | None:
        """Extract a sibling entry (e.g., .pabgh) from the same PAZ
        directory.

        Like ``_get_vanilla_entry_content``, accepts either the
        exact PAMT path or a basename. Format 3 callers compute the
        sibling header path from the user's basename target
        ("iteminfo.pabgb" -> "iteminfo.pabgh"); without basename
        fallback, the PAMT entry stored as
        "gamedata/iteminfo.pabgh" wouldn't match.
        """
        from cdumm.archive.paz_parse import parse_pamt
        from cdumm.engine.json_patch_handler import _extract_from_paz

        if not hasattr(self, "_pamt_entries_cache"):
            self._pamt_entries_cache: dict[str, list] = {}

        wanted_paths = set(alias_paths(entry_path.lower()))
        wanted_names = {a.rsplit("/", 1)[-1] for a in wanted_paths}
        bases = (
            [self._game_dir, self._vanilla_dir]
            if getattr(self, "_runtime_root", None) is not None
            else [self._vanilla_dir, self._game_dir]
        )
        for base in bases:
            pamt_path = base / pamt_dir / "0.pamt"
            if not pamt_path.exists():
                continue
            cache_key = str(pamt_path)
            entries = self._pamt_entries_cache.get(cache_key)
            if entries is None:
                try:
                    entries = parse_pamt(
                        str(pamt_path), paz_dir=str(base / pamt_dir))
                except Exception as e:
                    logger.warning(
                        "Vanilla PAMT parse failed for %s: %s", pamt_path, e)
                    continue
                # R2: share cache with _get_vanilla_entry_content so
                # Format 3 mods that touch many .pabgb entries don't
                # re-parse the PAMT once per sibling-header lookup
                # (#61 fix only covered the other call site).
                self._pamt_entries_cache[cache_key] = entries
            same = self._same_name_entry(pamt_path, entry_path)
            try:
                if same is not None and self._usable(base, same):
                    return _extract_from_paz(same)
                # Alias-aware: a caller-derived "iteminfo.pabgh" must
                # also match the post-update
                # "gamedata/iteminfo.staticinfoheader" (table_ext).
                for e in entries:
                    if e.path.lower() in wanted_paths \
                            and self._usable(base, e):
                        return _extract_from_paz(e)
                for e in entries:
                    if e.path.rsplit("/", 1)[-1].lower() in wanted_names \
                            and self._usable(base, e):
                        return _extract_from_paz(e)
            except Exception as e:
                # R2: same #62 visibility fix — log the real cause
                # instead of silently dropping it.
                logger.warning(
                    "Sibling extraction failed for %s in %s: %s",
                    entry_path, pamt_dir, e)
        return None

    def _inplace_other_size(self, entry_path: str, size: int,
                            changed: list[tuple[str, int]]) -> None:
        """In place, note the mods whose copy of a file has another size,
        also where a better mod's copy is used: they are left out whole."""
        if getattr(self, "_inplace_root", None) is None:
            return
        from cdumm.engine.inplace_install import Fault
        for name, now in changed:
            why = (f"the mod changes the file's size ({size:,} -> {now:,} "
                   f"bytes). In-place installs need the exact original size")
            self._inplace_faults.append(Fault(
                f"{entry_path} ({name}): {why}", entry_path, why, [name],
                every=False))

    def _with_patches(self, copies: list[tuple[bytes, dict]]
                      ) -> tuple[bytes, dict] | None:
        """One file of ``copies``, several of one game file in the order they
        came: JSON mods' patches go together with a copy a mod ships whole,
        each number or word by the mod with the higher priority, and so do
        whole files of a kind that can. Whose patch can't be in it is named,
        and who ships a file the patch doesn't go with. ``None``: nothing to
        put together, or the game's own file can't be read."""
        from cdumm.engine import runtime_apply as _ra

        def rank(c: tuple[int, tuple[bytes, dict]]) -> tuple[int, int]:
            return c[1][1].get("priority", 10_000), -c[0]

        came = list(enumerate(copies))
        copies = [c for _, c in sorted(came, key=rank)]
        patch = [_is_made(m) for _, m in copies]
        runtime = getattr(self, "_runtime_root", None) is not None
        meta = copies[0][1]
        merges = _entry_supports_byte_merge(str(meta.get("entry_path") or ""))
        if not (any(patch) or merges) or not (
                runtime or getattr(self, "_inplace_root", None) is not None):
            return None
        path = str(meta.get("full_path") or meta.get("entry_path") or "")
        game = self._get_vanilla_entry_content(
            f"{meta.get('pamt_dir', '')}/0.pamt", meta.get("entry_path", ""))
        if not game:
            return None
        split = [c for _, c in sorted((
            (i, one) for i, c in came for one in _by_rank(
                c, i, [rank(o) for o in came if o[0] != i], game,
                _ra.is_text_path(path))), key=rank)]
        body, use, lost = self._fitted(split, game, path, merges)
        if lost:
            # Of several JSON mods in one copy only some may not fit
            single = [one for i, c in enumerate(split)
                      for one in (_by_mod(c) if i in lost else [c])]
            if len(single) > len(split):
                fits = self._fitted(single, game, path, merges)
                if len(_ranks_in(single, fits[2])) < len(
                        _ranks_in(split, lost)):
                    split, (body, use, lost) = single, fits
        if lost and len(split) > len(copies):
            # Together more of them can fit. That is no reason to leave out
            # a mod that is better than those left out now.
            fits = self._fitted(copies, game, path, merges)
            less, now = _ranks_in(copies, fits[2]), _ranks_in(split, lost)
            if len(less) < len(now) and (not less or less[0] >= now[0]):
                split, (body, use, lost) = copies, fits
        if lost and _ra.is_text_path(path):
            fits = self._one_by_one(split, game, path, merges)
            new, now = sorted(fits[3]), _ranks_in(split, lost)
            if len(new) < len(now) and (not new or new[0] >= now[0]):
                split, body, use, _, lost = fits
        if not runtime:             # _say_lost_copies does it there
            ships = [str(split[i][1].get("mod_name") or "") for i in use
                     if not _is_made(split[i][1])]
            for i, (own, m) in enumerate(split):
                if ships and i not in use and i not in lost \
                        and not _is_made(m) and own != body:
                    lost[i] = _ra.left_out(
                        m.get("mod_name"), path, f"'{ships[0]}' has a file or "
                        f"folder of the same name and a higher priority")
        for i, why in lost.items():
            self._say_left_out(why)
            if i < len(split):
                split[i][1]["_told"] = True
        _ra._changed_parts.cache_clear()        # they hold the texts
        _ra._word_parts.cache_clear()
        names = [str(split[i][1].get("mod_name") or "") for i in use]
        return body, {
            **meta, "delta_hash": _merged_delta_hash(body),
            "_in": [m for i in use for m in _ra.mods_in(split[i][1])],
            "mod_name": ", ".join(filter(None, dict.fromkeys(names)))}

    @staticmethod
    def _fitted(copies: list[tuple[bytes, dict]], game: bytes, path: str,
                merges: bool = False
                ) -> tuple[bytes, list[int], dict[int, str]]:
        """Those of ``copies`` that go together, the best mod's first: the
        file, which ones are in it, and what to say of each that isn't.
        ``merges``: whole files of this kind go together too. Of one that
        doesn't, without a patch, ``_say_lost_copies`` tells."""
        from cdumm.engine import runtime_apply as _ra

        patch = [_is_made(m) for _, m in copies]
        said: dict[int, str] = {}
        body, use = copies[0][0], [0]
        text = _ra.is_text_path(path)
        whole = None if patch[0] else body      # without the patches

        def beside(own: bytes, of: bytes) -> tuple[bytes, list[int]]:
            lines: list[int] = []
            for one in () if whole is None else (whole,) if text else [
                    copies[k][0] for k in use if not patch[k]]:
                own, lines = _ra.beside_file(own, one, of, game, path)
            return own, lines

        for i in range(1, len(copies)):
            if not merges and not patch[i] \
                    and not all(patch[k] for k in use):
                continue        # two whole files: the better mod's
            places = [copies[k][1].get("_places", []) for k in (*use, i)]
            both = None
            if None not in places or text:
                under, lines = (copies[i][0], []) if patch[i] \
                    else beside(copies[i][0], body)
                both = _ra.with_changed_bytes(
                    under, body, game, path,
                    [p for its in places for p in its or ()],
                    {at for _, m in copies[i + 1:]
                     for place in m.get("_places") or () for at in place},
                    lines)
            if both is not None:
                if not patch[i]:
                    own, lines = (copies[i][0], []) if whole is None \
                        else beside(copies[i][0], whole)
                    files = own if whole is None else _ra.with_changed_bytes(
                        own, whole, game, path, (), lines=lines) or whole
                    if both == body and files == whole and _ra.nothing_left(
                            copies[i][0], whole, game, path):
                        continue        # better mods' files have its places
                    whole = files
                body = both
                use.append(i)
            elif copies[i][0] != body and (
                    patch[i] or any(patch[k] for k in use)):
                top = copies[i][1].get("priority", 10_000)
                lost = _who(copies[i][1])
                better = [n for k in use for n in _who(copies[k][1], top)
                          if n not in lost]
                said[i] = _ra.left_out(
                    ", ".join(lost), path,
                    "the changes it makes to that file don't fit the one it "
                    "ships" if not better else
                    f"'{', '.join(dict.fromkeys(better))}' "
                    f"changes that file too, "
                    f"has a higher priority, and the two don't go together")
        return body, use, said

    def _one_by_one(self, split: list[tuple[bytes, dict]], game: bytes,
                    path: str, merges: bool
                    ) -> tuple[list[tuple[bytes, dict]], bytes, list[int],
                               list[int], dict[int, str]]:
        """Take the copies of a text in by mod, the best one first, and each
        JSON mod's changes with those of the others that are in: two that
        clash are then no reason to leave out a third. The copies that are
        in, the file, which of them are used, the priorities of the mods
        left out, and what to say of those."""
        from cdumm.engine.json_patch_handler import laid_over

        def joined(its: list[tuple[bytes, dict]]) -> list[tuple[bytes, dict]]:
            made = [c for c in its if c[1].get("_layers")]
            if len(made) < 2:
                return list(its)
            layers = [one for c in reversed(made) for one in c[1]["_layers"]]
            best = _of_layers(made[0][1], layers, laid_over(
                game, [layer for _, _, layer in layers], True))
            return [best if c is made[0] else c for c in its
                    if c is made[0] or not any(c is m for m in made)]

        kept: list[tuple[bytes, dict]] = []
        gone: list[tuple[int, str]] = []
        for c in [one for copy in split for one in _by_mod(copy)]:
            apply_progress.tick()
            if not kept or not self._fitted(
                    joined([*kept, c]), game, path, merges)[2]:
                kept.append(c)
                continue
            now = [*joined(kept), c]    # named against what is in
            why = self._fitted(now, game, path, merges)[2].get(len(now) - 1)
            if why:
                c[1]["_told"] = True
                gone.append((c[1].get("priority", 10_000), why))
            else:
                kept.append(c)
        kept = joined(kept)
        body, use, lost = self._fitted(kept, game, path, merges)
        said = dict(lost)
        for n, (_, why) in enumerate(gone):
            said[len(kept) + n] = why
        return kept, body, use, [
            *(prio for prio, _ in gone), *_ranks_in(kept, lost)], said

    def _merge_same_target_overlay_entries(
        self, entries: list[tuple[bytes, dict]],
    ) -> list[tuple[bytes, dict]]:
        """Collapse overlay entries that hit the same (pamt_dir, entry_path).

        Multiple JSON mods can each produce an overlay entry for the same
        PABGB (e.g. ALOO PC's Mega Stacks + Abyss Gear Stacking both patch
        gamedata/iteminfo.pabgb). Without merging, the overlay PAMT ends up
        with two entries at the same path and the game resolves only one,
        silently discarding the other mod's changes. This runs a three-way
        byte merge against vanilla — non-overlapping byte ranges from all
        mods are kept; overlaps go to the later (higher-priority) entry.
        """
        if not entries or len(entries) < 2:
            return entries
        from collections import OrderedDict
        grouped: "OrderedDict[tuple[str, str], list[int]]" = OrderedDict()
        for i, (_, meta) in enumerate(entries):
            key = (meta.get("pamt_dir", ""), meta.get("entry_path", ""))
            grouped.setdefault(key, []).append(i)
        if not any(len(v) >= 2 for v in grouped.values()):
            return entries

        from cdumm.engine.compiled_merge import merge_compiled_mod_files
        # Byte-merge is safe ONLY on structured data tables where each
        # non-overlapping delta region means "one record field changed".
        # Opaque assets (.dds textures, .bnk audio, compiled shaders) and
        # text formats (XML, JSON, CSS) would get spliced into corrupt
        # output because either (a) both mods rewrite overlapping header
        # / offset tables or (b) byte-level diffs on serialised text can
        # land inside tokens. XML is further handled upstream by
        # xml_patch_handler.process_xml_patches_for_overlay, which does
        # structural merging; byte-merging its output would undo that.
        # Stick to last-wins (priority-ordered) for everything else.
        _MERGEABLE_EXTS = BODY_EXTS + HEADER_EXTS + (".pamt",)
        # CDUMM priority: lower number wins. Entries now carry a
        # 'priority' key in their meta (stamped at the JSON / XML
        # extend sites). Resolve ties by meta priority instead of
        # feed order — mixed JSON+XML collisions used to pick the
        # LAST extend, which always meant XML regardless of the
        # user's priorities. C-H6.
        def _winner_idx(idxs: list[int]) -> int:
            # Lowest priority number wins; fall back to LAST index
            # (old behaviour) for entries without priority meta.
            return min(idxs, key=lambda i: (
                entries[i][1].get("priority", 10_000),
                -i,   # prefer later feed position on priority tie
            ))

        result: list[tuple[bytes, dict]] = []
        for (pamt_dir, entry_path), indices in grouped.items():
            apply_progress.tick()
            if len(indices) < 2:
                result.append(entries[indices[0]])
                continue
            ep_lower = entry_path.lower()
            if not ep_lower.endswith(_MERGEABLE_EXTS):
                if getattr(self, "_inplace_root", None) is not None:
                    was = self._get_vanilla_entry_content(
                        f"{pamt_dir}/0.pamt", entry_path)
                    if was:
                        self._inplace_other_size(entry_path, len(was), [
                            (str(entries[i][1].get("mod_name") or ""),
                             len(entries[i][0])) for i in indices
                            if len(entries[i][0]) != len(was)])
                both = self._with_patches([entries[i] for i in indices])
                if both is not None:
                    result.append(both)
                    continue
                winner = _winner_idx(indices)
                logger.info(
                    "Overlay merge: %s is not a mergeable table type "
                    "(%d entries) — keeping priority-winning entry "
                    "(priority=%s)",
                    entry_path, len(indices),
                    entries[winner][1].get("priority", "?"))
                result.append(entries[winner])
                continue
            # Need a vanilla base for three-way byte merge. The
            # _get_vanilla_entry_content helper expects file_path with a
            # pamt_dir/ prefix; constructing it from pamt_dir + the PAMT
            # filename gets us into the lookup.
            vanilla = self._get_vanilla_entry_content(
                f"{pamt_dir}/0.pamt", entry_path)
            if not vanilla:
                winner = _winner_idx(indices)
                logger.warning(
                    "Overlay merge: no vanilla for %s, falling back to "
                    "priority-winner (entry %d)",
                    entry_path, winner)
                result.append(entries[winner])
                continue
            ordered_bodies = [
                (f"overlay_{i}", entries[i][0]) for i in indices
            ]
            # merge_compiled_mod_files always emits a buffer the same
            # length as vanilla and silently drops bytes past that
            # length. If any mod grew or shrank the decomp body (inserts
            # for table extensions, etc.), three-way byte-merge would
            # truncate the inserts. Fall back to last-wins (highest
            # priority) instead so at least one mod's growth survives.
            size_changed = [
                len(body) for _n, body in ordered_bodies
                if len(body) != len(vanilla)
            ]
            if size_changed:
                logger.warning(
                    "Overlay merge: %s has size-changing entries "
                    "(vanilla=%d, mod lens=%s) — using priority-winning "
                    "entry instead of lossy byte-merge",
                    entry_path, len(vanilla), size_changed)
                self._inplace_other_size(entry_path, len(vanilla), [
                    (str(entries[i][1].get("mod_name") or ""),
                     len(entries[i][0])) for i in indices
                    if len(entries[i][0]) != len(vanilla)])
                winner = _winner_idx(indices)
                kept_mod_meta = entries[winner][1]
                kept_name = kept_mod_meta.get(
                    "mod_name", "highest-priority mod")
                # Collect the names of every dropped mod so the user
                # can actually act on the message — earlier versions
                # only said "1 mod(s) were dropped" which left users
                # hunting through the conflict viewer to find which
                # mod silently lost (GioGr on Nexus reported the
                # conflict viewer didn't even show his case).
                dropped_names: list[str] = []
                for i in indices:
                    if i == winner:
                        continue
                    name = entries[i][1].get("mod_name") if entries[i][1] else None
                    dropped_names.append(name or f"mod #{i}")
                # Cap the inline list at 5 to keep banners readable
                # on huge conflict sets; the activity log captures all.
                shown = dropped_names[:5]
                more = len(dropped_names) - len(shown)
                names_block = ", ".join(f"'{n}'" for n in shown)
                if more > 0:
                    names_block += f" and {more} more"
                # Plain-English banner: lead with which mod is
                # currently inactive and the action the user can take.
                # Drop technical phrasing ("file size", "inserts",
                # "byte-level merge", internal "aggregated JSON" label)
                # in favor of one sentence + one action + an affected-
                # file footnote for users who want to dig in.
                if len(dropped_names) == 1:
                    msg = (
                        f"'{shown[0]}' could not be applied. Another "
                        f"enabled mod is changing the same game data, "
                        f"and the two mods cannot be combined. To use "
                        f"'{shown[0]}' instead, move it higher in the "
                        f"mod list than the other mod. "
                        f"(File: {entry_path})"
                    )
                else:
                    msg = (
                        f"Some mods could not be applied: "
                        f"{names_block}. Other enabled mods are "
                        f"changing the same game data, and these mods "
                        f"cannot be combined with them. To activate "
                        f"one of these, move it higher in the mod "
                        f"list than the other mods. "
                        f"(File: {entry_path})"
                    )
                if hasattr(self, "_soft_warnings"):
                    self._soft_warnings.append(msg)
                try:
                    self.warning.emit(msg)
                except Exception:
                    pass
                result.append(entries[winner])
                continue
            try:
                merged_body, warnings = merge_compiled_mod_files(
                    vanilla, ordered_bodies)
            except Exception as e:
                logger.warning(
                    "Overlay merge for %s failed (%s) — last-wins fallback",
                    entry_path, e)
                result.append(entries[indices[-1]])
                continue
            if warnings:
                logger.info(
                    "Overlay byte-merge: %d byte-range overlap(s) "
                    "collapsed (last-mod-wins in each)",
                    len(warnings))
                for w in warnings:
                    logger.debug("Overlay byte-merge: %s", w)
            if merged_body and merged_body != vanilla:
                first_meta = dict(entries[indices[0]][1])
                first_meta["_merged_from"] = len(indices)
                # GitHub #447 (Vi-gilo): the merged entry used to keep
                # ONLY the first mod's delta_hash/delta_path, so the
                # overlay cache's change-detection in
                # overlay_builder.build_overlay saw no change (same
                # delta_hash) when a LATER mod in the merge was the one
                # that actually changed, and kept serving the stale
                # pre-merge compressed bytes. Key the merged entry on
                # its own bytes so any change to the merge invalidates
                # the cache.
                first_meta["delta_hash"] = _merged_delta_hash(merged_body)
                result.append((merged_body, first_meta))
                logger.info(
                    "Overlay merge: collapsed %d entries for %s",
                    len(indices), entry_path)
            else:
                result.append(entries[indices[-1]])
        return result

    def _get_vanilla_entry_content(self, file_path: str, entry_path: str) -> bytes | None:
        """Get vanilla decompressed content for a specific PAMT entry.

        Accepts ``entry_path`` as either the exact PAMT path
        (e.g. "gamedata/iteminfo.pabgb") OR a basename
        ("iteminfo.pabgb"). Format 3 mods target by basename, so
        exact-match-only would silently fail to extract vanilla
        bytes for them.

        GitHub #61 (Loe-Aner, 2026-05-02): the overlay dedup phase
        calls this once per unique entry group. P3rdpc Mod V 3.5
        with 97k deltas hit it 500+ times for the same pamt_dir,
        and each call re-parsed the PAMT from disk (~2ms each), so
        Apply stalled past the 180s watchdog. Cache the parsed
        entries per-PAMT-path within an apply run.
        """
        from cdumm.archive.paz_parse import parse_pamt
        from cdumm.engine.json_patch_handler import _extract_from_paz

        pamt_dir = file_path.split("/")[0]
        wanted_paths = set(alias_paths(entry_path.lower()))
        wanted_names = {a.rsplit("/", 1)[-1] for a in wanted_paths}

        if not hasattr(self, "_pamt_entries_cache"):
            self._pamt_entries_cache: dict[str, list] = {}

        bases = (
            [self._game_dir, self._vanilla_dir]
            if getattr(self, "_runtime_root", None) is not None
            else [self._vanilla_dir, self._game_dir]
        )
        for base in bases:
            pamt_path = base / pamt_dir / "0.pamt"
            if not pamt_path.exists():
                continue
            cache_key = str(pamt_path)
            entries = self._pamt_entries_cache.get(cache_key)
            if entries is None:
                try:
                    entries = parse_pamt(
                        str(pamt_path), paz_dir=str(base / pamt_dir))
                except Exception as e:
                    logger.warning(
                        "Vanilla PAMT parse failed for %s: %s", pamt_path, e)
                    continue
                self._pamt_entries_cache[cache_key] = entries
            same = self._same_name_entry(pamt_path, entry_path)
            try:
                if same is not None and self._usable(base, same):
                    return _extract_from_paz(same)
                # Prefer exact path match. Matching runs over the
                # entry's alias set so a mod-declared
                # "gamedata/iteminfo.pabgb" still resolves against the
                # post-2026-09-04 "gamedata/iteminfo.staticinfobody"
                # the live PAMT actually stores (table_ext).
                for e in entries:
                    if e.path.lower() in wanted_paths \
                            and self._usable(base, e):
                        return _extract_from_paz(e)
                # Fall back to basename match — mirrors
                # _find_pamt_entry's behavior (json_patch_handler.py
                # :1462) so callers passing a Format-3 basename
                # target resolve correctly.
                for e in entries:
                    if e.path.rsplit("/", 1)[-1].lower() in wanted_names \
                            and self._usable(base, e):
                        return _extract_from_paz(e)
            except Exception as e:
                # GitHub #62 (UnLuckyLust, 2026-05-02): the prior
                # bare except Exception:pass swallowed extraction
                # errors silently and surfaced as a misleading
                # "file may not exist" warning. Log the real cause.
                logger.warning(
                    "Vanilla extraction failed for %s in %s: %s",
                    entry_path, file_path, e)
        return None

    def _merge_json_patch_deltas(
        self, file_path: str, deltas: list[dict],
    ) -> tuple[list[dict], list[dict]]:
        """Merge multiple mods that modify the same decompressed game file.

        Two paths:
        1. Fast path (v1.5.0+ imports): json_patches data is stored — apply
           all patches from all mods to vanilla content directly.
        2. Fallback (pre-v1.5.0 imports): no json_patches data — apply each
           mod's byte delta to vanilla independently, diff each result against
           vanilla to derive per-mod patches, then three-way merge.

        Both paths produce a merged decompressed content that contains all
        non-overlapping changes. Overlapping bytes go to the higher-priority mod.

        Returns (merged_entry_deltas, remaining_deltas).
        """
        import json
        from cdumm.archive.paz_parse import PazEntry
        from cdumm.engine.delta_engine import apply_delta_from_file

        pamt_dir = file_path.split("/")[0]
        from cdumm.storage.config import Config as _Config
        vanilla_dir = (
            get_cdmods_root(_Config(self._db), self._game_dir) / "vanilla"
        )
        base_dir = vanilla_dir if vanilla_dir.exists() else self._game_dir

        # ── Step 1: Find which deltas overlap at the same PAMT entry ──
        # Group deltas by the PAMT entry they modify (via byte range overlap
        # or json_patches entry_path).
        # For JSON mods, multiple deltas for the same PAZ often target the
        # same compressed entry — detect this via overlapping byte ranges.

        # Collect json_patches info (fast path)
        patches_by_game_file: dict[str, list[tuple[dict, dict]]] = {}
        for d in deltas:
            jp = d.get("json_patches")
            if not jp:
                continue
            try:
                patch_info = json.loads(jp)
                game_file = patch_info.get("entry_path") or patch_info.get("game_file")
                if game_file:
                    patches_by_game_file.setdefault(game_file, []).append(
                        (d, patch_info))
            except (json.JSONDecodeError, TypeError):
                continue

        # Check for fast-path merges (2+ mods with json_patches for same file)
        fast_merges = {gf: patches for gf, patches in patches_by_game_file.items()
                       if len(patches) >= 2}

        # Check for fallback merges: 2+ mods with overlapping byte ranges
        # but no json_patches data. Group by byte range overlap.
        fallback_groups = self._find_overlapping_delta_groups(deltas, fast_merges)

        if not fast_merges and not fallback_groups:
            return [], deltas

        from cdumm.engine.json_patch_handler import _find_pamt_entry, _extract_from_paz
        merged_deltas = []
        deltas_to_exclude: set[str] = set()

        # ── Fast path: merge using stored JSON patch data ──
        for game_file, mod_patches in fast_merges.items():
            entry = _find_pamt_entry(game_file, base_dir)
            if not entry:
                continue

            try:
                van_paz = base_dir / pamt_dir / f"{entry.paz_index}.paz"
                van_entry = PazEntry(
                    path=entry.path, paz_file=str(van_paz),
                    offset=entry.offset, comp_size=entry.comp_size,
                    orig_size=entry.orig_size, flags=entry.flags,
                    paz_index=entry.paz_index,
                )
                vanilla_content = _extract_from_paz(van_entry)
            except Exception as e:
                logger.warning("JSON merge: can't extract vanilla %s: %s",
                               game_file, e)
                continue

            # Apply all patches: lowest precedence first, highest last
            # (wins). _get_file_deltas orders by m.priority DESC and
            # CDUMM's convention is "lower priority number wins", so
            # the list already arrives losers-first / winner-last.
            # Iterating in list order makes the winner write last and
            # own any overlapping bytes. (A reversed() here previously
            # inverted that and let the lowest-precedence mod win.)
            # Detect the mod's offset convention from its first few
            # string offsets: if any contain a-f, treat ALL string
            # offsets for this mod as hex (Kliff Wears Damiane convention).
            # Otherwise fall back to int(s, 0) which handles "0x..." and
            # decimal. This avoids misinterpreting '120460' as decimal
            # when the mod actually meant 0x120460.
            merged = bytearray(vanilla_content)
            mod_names = []
            import re as _re
            _HEX_ONLY = _re.compile(r"^[0-9a-fA-F]+$")
            _HAS_AF = _re.compile(r"[a-fA-F]")
            for d, patch_info in mod_patches:
                mod_is_bare_hex = False
                try:
                    for ch in patch_info.get("changes", []):
                        r = ch.get("offset")
                        if isinstance(r, str) and _HAS_AF.search(r):
                            mod_is_bare_hex = True
                            break
                except Exception:
                    pass
                for change in patch_info.get("changes", []):
                    raw_off = change.get("offset", 0)
                    try:
                        if isinstance(raw_off, str):
                            if mod_is_bare_hex and _HEX_ONLY.match(raw_off):
                                offset = int(raw_off, 16)
                            else:
                                offset = int(raw_off, 0)
                        else:
                            offset = int(raw_off)
                    except (ValueError, TypeError):
                        logger.warning(
                            "JSON merge: unreadable offset %r in %s — "
                            "skipping patch", raw_off,
                            d.get("mod_name", "?"))
                        continue
                    try:
                        patched = bytes.fromhex(change.get("patched", ""))
                        if offset + len(patched) <= len(merged):
                            merged[offset:offset + len(patched)] = patched
                    except (ValueError, IndexError):
                        continue
                mod_names.append(d.get("mod_name", "?"))
                deltas_to_exclude.add(d["delta_path"])

            if bytes(merged) != vanilla_content:
                merged_deltas.append(self._make_merged_entry(
                    entry, pamt_dir, bytes(merged), mod_names))
                logger.info("JSON merge (fast): %s from %s",
                            game_file, ", ".join(mod_names))

        # ── Fallback: derive patches by diffing each mod's result vs vanilla ──
        for entry_key, group_deltas in fallback_groups.items():
            # entry_key is (pamt_dir, approximate_offset)
            # All deltas in the group overlap at roughly the same PAZ region.
            # Find which PAMT entry they target by parsing the PAMT.
            entry = self._find_entry_at_offset(
                pamt_dir, group_deltas[0], base_dir)
            if not entry:
                continue

            try:
                van_paz = base_dir / pamt_dir / f"{entry.paz_index}.paz"
                van_entry = PazEntry(
                    path=entry.path, paz_file=str(van_paz),
                    offset=entry.offset, comp_size=entry.comp_size,
                    orig_size=entry.orig_size, flags=entry.flags,
                    paz_index=entry.paz_index,
                )
                vanilla_content = _extract_from_paz(van_entry)
            except Exception as e:
                logger.warning("JSON merge fallback: can't extract %s: %s",
                               entry.path, e)
                continue

            # Get vanilla PAZ bytes to apply each mod's delta independently
            van_paz_path = base_dir / pamt_dir / f"{entry.paz_index}.paz"
            if not van_paz_path.exists():
                van_paz_path = self._game_dir / pamt_dir / f"{entry.paz_index}.paz"
            if not van_paz_path.exists():
                continue
            vanilla_paz = van_paz_path.read_bytes()

            # Three-way merge: for each mod, apply its delta to vanilla PAZ,
            # extract the entry, diff against vanilla decompressed content.
            # Collect per-byte changes, then merge.
            merged = bytearray(vanilla_content)
            mod_names = []

            # Apply lowest precedence first. _get_file_deltas orders by
            # m.priority DESC (lower number wins), so the list is already
            # losers-first: iterating in order lets the winner write last.
            for d in group_deltas:
                try:
                    mod_paz = apply_delta_from_file(
                        vanilla_paz, Path(d["delta_path"]))
                    # Extract the entry from the mod's PAZ
                    mod_entry = PazEntry(
                        path=entry.path, paz_file="",
                        offset=entry.offset, comp_size=entry.comp_size,
                        orig_size=entry.orig_size, flags=entry.flags,
                        paz_index=entry.paz_index,
                    )
                    # Read from mod PAZ bytes at the entry offset
                    raw = mod_paz[mod_entry.offset:
                                  mod_entry.offset + mod_entry.comp_size]
                    # Decompress using shared utility
                    from cdumm.engine.json_patch_handler import decompress_entry
                    mod_content = decompress_entry(raw, entry)

                    # Three-way merge: only apply bytes that THIS mod changed
                    for i in range(min(len(vanilla_content), len(mod_content))):
                        if mod_content[i] != vanilla_content[i]:
                            merged[i] = mod_content[i]

                    mod_names.append(d.get("mod_name", "?"))
                    deltas_to_exclude.add(d["delta_path"])
                except Exception as e:
                    logger.debug("JSON merge fallback: failed for %s: %s",
                                 d.get("mod_name", "?"), e)
                    continue

            if len(mod_names) >= 2 and bytes(merged) != vanilla_content:
                merged_deltas.append(self._make_merged_entry(
                    entry, pamt_dir, bytes(merged), mod_names))
                logger.info("JSON merge (fallback): %s from %s",
                            entry.path, ", ".join(mod_names))

        remaining = [d for d in deltas if d["delta_path"] not in deltas_to_exclude]
        return merged_deltas, remaining

    def _make_merged_entry(self, entry, pamt_dir: str,
                           content: bytes, mod_names: list[str]) -> dict:
        """Create a synthetic ENTR-style delta dict for merged content."""
        return {
            "entry_path": entry.path,
            "delta_path": None,
            "_merged_content": content,
            "_merged_metadata": {
                "pamt_dir": pamt_dir,
                "entry_path": entry.path,
                "paz_index": entry.paz_index,
                "compression_type": entry.compression_type,
                "flags": entry.flags,
                "vanilla_offset": entry.offset,
                "vanilla_comp_size": entry.comp_size,
                "vanilla_orig_size": entry.orig_size,
                "encrypted": entry.encrypted,
            },
            "mod_name": " + ".join(mod_names),
        }

    def _find_overlapping_delta_groups(
        self, deltas: list[dict], already_merged: dict,
    ) -> dict[tuple, list[dict]]:
        """Find groups of 2+ deltas with overlapping byte ranges and no json_patches.

        Returns {(pamt_dir, approx_offset): [deltas]} for groups that need
        fallback merging.
        """
        # Skip deltas already handled by fast-path or that have entry_path
        already_files = set()
        for gf, patches in already_merged.items():
            for d, _ in patches:
                already_files.add(d["delta_path"])

        # Group byte-range deltas by approximate region (same file, overlapping ranges).
        # Skip FULL_COPY deltas — they replace the entire file and are handled
        # correctly by _compose_file's standard full_replace logic.
        range_deltas = []
        for d in deltas:
            if d["delta_path"] in already_files:
                continue
            if d.get("entry_path") or d.get("is_new") or d.get("json_patches"):
                continue
            # Skip FULL_COPY deltas (byte_start=0 and huge range = full file)
            try:
                dp = Path(d["delta_path"])
                with open(dp, "rb") as f:
                    magic = f.read(4)
                if magic == b"FULL":
                    continue
            except Exception:
                continue
            # Read byte range from DB
            try:
                row = self._db.connection.execute(
                    "SELECT byte_start, byte_end FROM mod_deltas WHERE delta_path = ? LIMIT 1",
                    (d["delta_path"],)).fetchone()
                if row and row[0] is not None:
                    range_deltas.append((row[0], row[1], d))
            except Exception:
                continue

        if len(range_deltas) < 2:
            return {}

        # Find overlapping pairs
        range_deltas.sort(key=lambda x: x[0])
        groups: dict[int, list[dict]] = {}
        used = set()

        for i in range(len(range_deltas)):
            if i in used:
                continue
            s1, e1, d1 = range_deltas[i]
            group = [d1]
            group_id = i
            for j in range(i + 1, len(range_deltas)):
                if j in used:
                    continue
                s2, e2, d2 = range_deltas[j]
                if s2 < e1:  # overlap
                    group.append(d2)
                    used.add(j)
                    e1 = max(e1, e2)
            if len(group) >= 2:
                used.add(i)
                groups[s1] = group

        # Convert to keyed format
        pamt_dir = ""
        if groups:
            pamt_dir = list(groups.values())[0][0].get("delta_path", "").split("/")[-1]
            # Actually get from file_path
        result = {}
        for offset, grp in groups.items():
            result[("", offset)] = grp

        return result

    def _find_entry_at_offset(self, pamt_dir: str, delta: dict,
                              base_dir) -> "PazEntry | None":
        """Find the PAMT entry whose compressed data occupies a given
        PAZ offset.

        R3: shares the PAMT entries cache with _get_vanilla_entry_content
        so the JSON-merge fallback loop doesn't re-parse the PAMT once
        per overlapping group.
        """
        from cdumm.archive.paz_parse import parse_pamt

        try:
            row = self._db.connection.execute(
                "SELECT byte_start, byte_end FROM mod_deltas WHERE delta_path = ? LIMIT 1",
                (delta["delta_path"],)).fetchone()
            if not row or row[0] is None:
                return None
            target_offset = row[0]

            pamt_path = base_dir / pamt_dir / "0.pamt"
            if not pamt_path.exists():
                return None

            if not hasattr(self, "_pamt_entries_cache"):
                self._pamt_entries_cache: dict[str, list] = {}
            cache_key = str(pamt_path)
            entries = self._pamt_entries_cache.get(cache_key)
            if entries is None:
                entries = parse_pamt(
                    str(pamt_path), str(base_dir / pamt_dir))
                self._pamt_entries_cache[cache_key] = entries
            # Find entry whose offset range contains our target
            for e in entries:
                if e.offset <= target_offset < e.offset + e.comp_size:
                    return e
        except Exception as e:
            logger.debug("Failed to find entry at offset: %s", e)
        return None

    def _apply_entry_deltas(self, file_path: str, buf: bytearray,
                            entry_deltas: list[dict]) -> bytes:
        """Apply entry-level deltas to a PAZ file buffer.

        Each entry delta stores decompressed file content + PAMT entry metadata.
        The content is recompressed and written at the entry's offset in the PAZ.
        If the recompressed data doesn't fit, it's appended to the end.

        PAMT updates are tracked in self._pamt_entry_updates for Phase 2.
        """
        from cdumm.archive.paz_parse import PazEntry
        from cdumm.archive.paz_repack import repack_entry_bytes
        from cdumm.engine.delta_engine import load_entry_delta

        pamt_dir = file_path.split("/")[0]

        # Group by entry_path — last mod (highest priority in sorted order) wins
        by_entry: dict[str, dict] = {}
        for d in entry_deltas:
            by_entry[d["entry_path"]] = d

        for entry_path, d in by_entry.items():
            # Support both on-disk ENTR deltas and in-memory merged content
            if d.get("_merged_content") is not None:
                content = d["_merged_content"]
                metadata = d["_merged_metadata"]
            elif d.get("delta_path"):
                try:
                    content, metadata = load_entry_delta(Path(d["delta_path"]))
                except Exception as e:
                    # Bug D: surface to user
                    self._warn_entr_load_failure(d, e)
                    continue
            else:
                continue

            entry = PazEntry(
                path=metadata["entry_path"],
                paz_file="",
                offset=metadata["vanilla_offset"],
                comp_size=metadata["vanilla_comp_size"],
                orig_size=metadata["vanilla_orig_size"],
                flags=metadata["flags"],
                paz_index=metadata["paz_index"],
                _encrypted_override=metadata.get("encrypted"),
            )

            try:
                payload, actual_comp, actual_orig = repack_entry_bytes(
                    content, entry, allow_size_change=True)
            except Exception as e:
                logger.warning("Failed to repack entry %s: %s", entry_path, e)
                continue

            new_offset = entry.offset
            new_paz_size = None

            if actual_comp > entry.comp_size:
                # Doesn't fit — append to end of PAZ
                new_offset = len(buf)
                buf.extend(payload)
                new_paz_size = len(buf)
                logger.info("Entry %s appended at offset %d (grew %d->%d)",
                            entry_path, new_offset, entry.comp_size, actual_comp)
            else:
                # Fits in original slot
                buf[entry.offset:entry.offset + len(payload)] = payload

            # Track PAMT update for Phase 2
            self._pamt_entry_updates.setdefault(pamt_dir, []).append({
                "entry": entry,
                "new_comp_size": actual_comp,
                "new_offset": new_offset,
                "new_orig_size": actual_orig,
                "new_paz_size": new_paz_size,
            })

            logger.info("Applied entry delta: %s in %s from %s",
                        entry_path, file_path, d.get("mod_name", "?"))

        return bytes(buf)

    def _compose_pamt(self, pamt_path: str, pamt_dir: str,
                      byte_deltas: list[dict],
                      entry_updates: list[dict]) -> bytes | None:
        """Compose a PAMT file from vanilla + entry updates + byte deltas.

        Entry updates come from PAZ entry-level composition (Phase 1).
        Byte deltas come from non-script mods that modify the PAMT directly.
        """
        vanilla = self._get_vanilla_bytes(pamt_path)
        if vanilla is None:
            game_path = self._game_dir / pamt_path.replace("/", os.sep)
            if game_path.exists():
                vanilla = game_path.read_bytes()
            else:
                logger.warning("PAMT not found: %s", pamt_path)
                return None

        buf = bytearray(vanilla)

        # Apply entry-level PAMT updates (from PAZ entry composition)
        for update in entry_updates:
            _apply_pamt_entry_update(buf, update)

        # Apply byte-level PAMT deltas on top (from zip/JSON mods)
        if byte_deltas:
            current = bytes(buf)
            for d in byte_deltas:
                try:
                    current = apply_delta_from_file(
                        current, Path(d["delta_path"]))
                except ValueError as e:
                    # Corrupt delta: skip this mod's PAMT delta rather
                    # than writing garbage over the index.
                    self._warn_corrupt_delta(d, e)
            buf = bytearray(current)

        if len(buf) < 12:
            logger.warning("PAMT cut short: %s", pamt_path)
            return None

        # Recompute PAMT hash
        from cdumm.archive.hashlittle import compute_pamt_hash
        correct_hash = compute_pamt_hash(bytes(buf))
        stored_hash = struct.unpack_from("<I", buf, 0)[0]
        if stored_hash != correct_hash:
            struct.pack_into("<I", buf, 0, correct_hash)
            logger.info("Recomputed PAMT hash for %s: %08X -> %08X",
                        pamt_path, stored_hash, correct_hash)

        return bytes(buf)

    def _get_vanilla_bytes(self, file_path: str) -> bytes | None:
        """Get vanilla version of a file from backup (range or full).

        Warning: range backup only covers positions that mods explicitly
        touched. If the game file has modifications outside those positions
        (from other mods or manual edits), those leak into the result.
        """
        # Try full backup first
        full_path = self._vanilla_dir / file_path.replace("/", os.sep)
        if full_path.exists():
            return full_path.read_bytes()

        # Try range backup — reconstruct vanilla from game file + ranges
        game_path = self._game_dir / file_path.replace("/", os.sep)
        if not game_path.exists():
            return None

        range_entries = _load_range_backup(self._vanilla_dir, file_path)
        if range_entries:
            buf = bytearray(game_path.read_bytes())
            _apply_ranges_to_buf(buf, range_entries)
            result = bytes(buf)
            # Verify reconstructed vanilla against snapshot
            try:
                snap = self._db.connection.execute(
                    "SELECT file_hash FROM snapshots WHERE file_path = ?",
                    (file_path,)).fetchone()
                if snap:
                    import xxhash
                    h = xxhash.xxh3_128(result).hexdigest()
                    if h != snap[0]:
                        logger.warning(
                            "Range-reconstructed vanilla for %s doesn't match snapshot "
                            "(game file may have untracked modifications)", file_path)
            except Exception:
                pass
            return result

        return None

    def _verify_vanilla_files(self, txn, active_files: set[str],
                              modified_pamts: dict[str, bytes]) -> None:
        """Safety net: find files that should be vanilla but aren't.

        After a mod is removed, its deltas are deleted from the DB. But the
        game files may still be modded. Two detection methods:
        1. Size mismatch vs snapshot (fast, catches most cases)
        2. Vanilla backup exists but no enabled mod manages the file
           (catches same-size modifications like PAMT byte patches)
        """
        try:
            cursor = self._db.connection.execute(
                "SELECT file_path, file_hash, file_size FROM snapshots")
            snap_map = {r[0]: (r[1], r[2]) for r in cursor.fetchall()}
        except Exception:
            return

        # Method 1: size mismatch
        for file_path, (snap_hash, snap_size) in snap_map.items():
            if file_path in active_files or file_path == "meta/0.papgt":
                continue
            game_file = self._game_dir / file_path.replace("/", os.sep)
            if not game_file.exists():
                continue
            try:
                actual_size = game_file.stat().st_size
            except OSError:
                continue
            if actual_size != snap_size:
                vanilla_bytes = self._get_vanilla_bytes(file_path)
                if vanilla_bytes:
                    txn.stage_file(file_path, vanilla_bytes)
                    if file_path.endswith(".pamt"):
                        modified_pamts[file_path.split("/")[0]] = vanilla_bytes
                    logger.warning("Restored orphaned file to vanilla: %s "
                                   "(size %d != snapshot %d)",
                                   file_path, actual_size, snap_size)

        # Method 2: vanilla backup exists but file isn't actively managed.
        # If we have a backup (range or full) for a file, it was previously
        # modified. If no enabled mod touches it now, restore it.
        if not self._vanilla_dir or not self._vanilla_dir.exists():
            return
        for backup in self._vanilla_dir.rglob("*"):
            if not backup.is_file():
                continue
            # Determine the game file path from backup path
            if backup.name.endswith(".vranges"):
                # Range backup: filename is file_path with / replaced by _
                rel = backup.name[:-len(".vranges")].replace("_", "/")
            else:
                rel = str(backup.relative_to(self._vanilla_dir)).replace("\\", "/")

            if rel in active_files or rel == "meta/0.papgt":
                continue
            if rel not in snap_map:
                continue

            game_file = self._game_dir / rel.replace("/", os.sep)
            if not game_file.exists():
                continue

            # This file has a backup but no enabled mod manages it — restore
            vanilla_bytes = self._get_vanilla_bytes(rel)
            if vanilla_bytes:
                snap_hash, snap_size = snap_map[rel]
                # Only restore if file actually differs from vanilla
                if len(vanilla_bytes) == snap_size:
                    game_bytes = game_file.read_bytes()
                    if game_bytes != vanilla_bytes:
                        txn.stage_file(rel, vanilla_bytes)
                        if rel.endswith(".pamt"):
                            modified_pamts[rel.split("/")[0]] = vanilla_bytes
                        logger.warning("Restored orphaned file to vanilla: %s "
                                       "(backup exists, no active mod)", rel)

    def _update_pathc_for_overlay(self, txn, overlay_packed) -> None:
        """Register DDS overlay entries in meta/0.pathc.

        The game uses PATHC as a texture path index to find DDS files.
        Without registration, DDS textures in the overlay PAZ are invisible
        to the game's texture loader.

        Mirrors JMM's ``UpdatePathcForTextures``: reads the m-values and
        DDS template header straight from the bytes build_overlay produced
        (``BuildPartialDdsPayload`` output), not from pre-build content, so
        PATHC and overlay PAZ agree on reserved1 / last4.

        If the vanilla PATHC cannot be decompressed (game-version
        compression change, encrypted file, corrupted backup), log a
        warning and skip DDS registration rather than failing the
        whole apply. The user's non-DDS mods still apply successfully;
        DDS-only mods may not appear in-game until the PATHC issue is
        resolved (usually by re-running 'Fix Everything' to rebuild
        the vanilla backup).
        """
        if not overlay_packed:
            return
        try:
            self._update_pathc_for_overlay_inner(txn, overlay_packed)
        except Exception as e:
            msg = (f"DDS texture registration failed: {e}. "
                   f"Non-DDS mods still applied. If any DDS texture mods "
                   f"look wrong in-game, run Settings → Fix Everything "
                   f"to rebuild the vanilla PATHC backup, then Apply "
                   f"again.")
            logger.error("PATHC update skipped: %s", e, exc_info=True)
            if hasattr(self, "_soft_warnings"):
                self._soft_warnings.append(msg)
            try:
                self.warning.emit(msg)
            except Exception:
                pass

    def _update_pathc_for_overlay_inner(self, txn, overlay_packed) -> None:
        """Inner implementation — kept separate so the public entry
        point can wrap it in a broad try/except."""

        # Build a lookup of DDS entries {entry_path: (OverlayEntry, content_bytes)}.
        dds_entries: list[tuple[str, "OverlayEntry", bytes]] = []
        for content, metadata in self._overlay_entries:
            entry_path = metadata.get("entry_path", "")
            if entry_path.lower().endswith(".dds"):
                dds_entries.append((entry_path, None, content))
        if not dds_entries:
            return

        # Index overlay_packed by "dir_path/filename" so we can pair each
        # source (entry_path, content) with the OverlayEntry carrying the
        # final m-values.
        packed_by_filename: dict[str, "OverlayEntry"] = {}
        for oe in overlay_packed:
            packed_by_filename[oe.filename.lower()] = oe

        # Backup vanilla PATHC if not already backed up.
        pathc_path = self._game_dir / "meta" / "0.pathc"
        if not pathc_path.exists():
            logger.debug("No meta/0.pathc found, skipping DDS registration")
            return

        vanilla_pathc = self._vanilla_dir / "meta" / "0.pathc"
        if not vanilla_pathc.exists():
            vanilla_pathc.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(pathc_path, vanilla_pathc)
            logger.info("Backed up vanilla PATHC: %s", vanilla_pathc)

        try:
            from cdumm.archive.pathc_handler import (
                read_pathc, serialize_pathc, update_entry, get_path_hash,
            )
        except ImportError:
            logger.debug("PATHC handler not available, skipping DDS registration")
            return

        try:
            pathc = read_pathc(vanilla_pathc)
            import bisect

            updated = 0
            added = 0
            preserved = 0
            for entry_path, _placeholder, content in dds_entries:
                filename = entry_path.rsplit("/", 1)[-1]
                oe = packed_by_filename.get(filename.lower())
                # Prefer m-values from the OverlayEntry (authoritative for
                # what went into the overlay PAZ). Fall back to re-reading
                # from the content bytes if the field is missing.
                if oe and oe.dds_m_values is not None:
                    m = oe.dds_m_values
                elif len(content) >= 128 and content[:4] == b"DDS ":
                    # Pathological fallback — OverlayEntry lost its m-values
                    # (e.g. old cache schema). Recompute from the source bytes
                    # so we never register PATHC entries with zero m-values
                    # (game would reject the texture).
                    try:
                        from cdumm.archive.overlay_builder import (
                            _build_dds_partial_payload,
                        )
                        _, m = _build_dds_partial_payload(content)
                    except Exception as e:
                        logger.warning(
                            "PATHC update: partial-payload fallback "
                            "failed for %s: %s — skipping entry",
                            entry_path, e)
                        continue
                else:
                    logger.warning(
                        "PATHC update: entry %s has neither OverlayEntry "
                        "m-values nor a valid DDS header — skipping",
                        entry_path)
                    continue

                # PATHC keys are FULL hierarchical paths (e.g. "/ui/texture/
                # cd_icon_map_00.dds"), NOT the flattened PAMT entry_path
                # ("ui/cd_icon_map_00.dds"). OverlayEntry.dir_path carries
                # the full folder path resolved via _build_full_path_map;
                # prefer that when available. Fall back to entry_path for
                # cases where the builder couldn't resolve a dir_path.
                if oe and oe.dir_path:
                    vpath = "/" + oe.dir_path.strip("/") + "/" + filename
                else:
                    vpath = "/" + entry_path.lstrip("/")
                target_hash = get_path_hash(vpath)
                idx = bisect.bisect_left(pathc.key_hashes, target_hash)
                existing = (idx < len(pathc.key_hashes)
                            and pathc.key_hashes[idx] == target_hash)
                is_collision = (
                    existing
                    and (pathc.map_entries[idx].selector & 0xFFFF) == 0xFFFF
                )
                if existing and not is_collision and pathc.map_entries[idx].m1 == m[0]:
                    preserved += 1
                    continue

                # Normalized DDS template record: zeros non-DX10 tail and
                # clears dwReserved1[0..10] so pixel bytes / encoder tags
                # never break template deduplication.
                from cdumm.archive.pathc_handler import create_dds_record_from_bytes
                record_size = pathc.header.dds_record_size
                try:
                    dds_rec = create_dds_record_from_bytes(content, record_size, vpath)
                except ValueError as e:
                    logger.warning("Skipping invalid DDS for PATHC %s: %s", vpath, e)
                    continue

                try:
                    dds_idx = pathc.dds_records.index(dds_rec)
                except ValueError:
                    pathc.dds_records.append(dds_rec)
                    dds_idx = len(pathc.dds_records) - 1

                update_entry(pathc, vpath, dds_idx, m)
                if existing:
                    updated += 1
                else:
                    added += 1

            pathc.header.dds_record_count = len(pathc.dds_records)
            pathc.header.hash_count = len(pathc.key_hashes)

            pathc_bytes = serialize_pathc(pathc)
            # Fast path: if every DDS overlay entry was preserved (same m1
            # as vanilla) we're writing bytes identical to vanilla. Check
            # live file and skip the stage+commit cycle if it already
            # matches. Saves ~6.8 MB staging write + atomic-rename churn
            # every texture apply where no DDS index actually changed.
            staged = txn.stage_file_if_changed("meta/0.pathc", pathc_bytes)
            logger.info("Updated PATHC: %d updated, %d added, %d preserved "
                        "(%d DDS overlay entries)%s",
                        updated, added, preserved, len(dds_entries),
                        "" if staged else " — already in sync, skipped write")

        except Exception as e:
            logger.error("Failed to update PATHC for DDS overlay: %s", e, exc_info=True)

    def _apply_language_redirect(self, file_deltas: dict, revert_files: set
                                 ) -> tuple[dict, set]:
        """Redirect standalone PAZ deltas from a localisation group that
        doesn't match the user's Steam language.

        Ports JMM ``CmdApply`` language-redirect logic (ModManager.cs:3403-
        3472): when a PAZ-replacement mod targets ``0020`` (English) but
        the user is running Korean (``0019``), rewrite every ``0020/``
        delta key to ``0019/`` and — for the ``.pamt`` file — replace the
        embedded ``localizationstring_eng.paloc`` filename with
        ``localizationstring_kor.paloc`` so the game's VFS resolves the
        mod under the correct per-language slot.

        Safety invariants:
        - ENTR deltas (entry-level overlays/patches with ``entry_path``)
          carry their language-specific entry path and PAMT dir inside the
          ``.delta`` metadata; renaming their outer ``file_deltas`` key
          does not rewrite ``entry_path`` and would clobber another
          language's deltas. Leave ENTR deltas under their own key.
        - Never redirect a foreign language group onto ``user_group`` if
          ``user_group`` already has native deltas in ``file_deltas`` (e.g.
          multi-language mods shipping both ``0020`` English and ``0022``
          Russian on an English install).
        - If a single mod ships multiple foreign standalone-PAZ groups and
          none matches ``user_group``, pick one canonical source group
          (prefer ``0020`` English, else lowest group dir) to redirect so
          a second group cannot overwrite the first.
        - When merging redirected deltas from distinct mods into the same
          target key, append and preserve CDUMM priority order instead of
          overwriting.

        Returns a possibly new ``(file_deltas, revert_files)`` pair. If no
        redirect is needed the inputs are returned unchanged.

        Not on the runtime plugin route: it never writes a PAMT, and moving a
        ``0020`` delta onto ``0019`` would compose it against the Korean
        archive's bytes. That route serves the mod's string tables under the
        player's language folder instead (``retarget_paloc_entries`` in
        ``_runtime_commit``).
        """
        if getattr(self, "_runtime_root", None) is not None:
            return file_deltas, revert_files
        try:
            from cdumm.engine.language import (
                STEAM_LANG_TO_GROUP, LOCALIZATION_GROUPS,
                GROUP_TO_PALOC_SUFFIX, detect_steam_language,
            )
            from cdumm.archive.paz_parse import rewrite_pamt_localization_filename
        except ImportError:
            return file_deltas, revert_files

        lang = detect_steam_language(self._game_dir)
        user_group = STEAM_LANG_TO_GROUP.get(lang.lower()) if lang else None
        if not user_group or user_group not in LOCALIZATION_GROUPS:
            return file_deltas, revert_files

        # Identify which (mod_name, rel_tail) pairs ship multiple foreign
        # standalone-PAZ groups so a multi-language standalone PAZ mod on a
        # third language (e.g. 0020+0022 on Korean 0019) redirects only one
        # canonical source group (English 0020 preferred, else lowest dir).
        foreign_groups_by_mod_tail: dict[tuple[str, str], set[str]] = {}
        for fp, deltas in file_deltas.items():
            if "/" not in fp:
                continue
            top, rel_tail = fp.split("/", 1)
            if top not in LOCALIZATION_GROUPS or top == user_group:
                continue
            new_key = f"{user_group}/{rel_tail}"
            if new_key in file_deltas:
                continue
            for d in deltas:
                if d.get("entry_path"):
                    continue
                mod_key = (d.get("mod_name") or "", rel_tail)
                foreign_groups_by_mod_tail.setdefault(mod_key, set()).add(top)

        preferred_group_for: dict[tuple[str, str], str] = {}
        for mod_key, groups in foreign_groups_by_mod_tail.items():
            preferred_group_for[mod_key] = (
                "0020" if "0020" in groups else min(groups)
            )

        # Collect per-key standalone-PAZ redirects, leaving ENTR deltas and
        # keys whose target ``user_group/<tail>`` already exists untouched.
        redirects: list[tuple[str, str, str, list[dict], list[dict]]] = []
        for fp in list(file_deltas.keys()):
            if "/" not in fp:
                continue
            top, rel_tail = fp.split("/", 1)
            if top not in LOCALIZATION_GROUPS or top == user_group:
                continue
            new_key = f"{user_group}/{rel_tail}"
            if new_key in file_deltas:
                logger.info(
                    "language redirect: keeping native %s instead of "
                    "redirecting %s", new_key, fp)
                continue
            deltas = file_deltas[fp]
            to_redirect: list[dict] = []
            keep_here: list[dict] = []
            for d in deltas:
                if d.get("entry_path"):
                    keep_here.append(d)
                    continue
                mod_key = (d.get("mod_name") or "", rel_tail)
                if preferred_group_for.get(mod_key) == top:
                    to_redirect.append(d)
                else:
                    keep_here.append(d)
            if to_redirect:
                redirects.append((fp, new_key, top, to_redirect, keep_here))

        if not redirects:
            return file_deltas, revert_files

        to_suffix = GROUP_TO_PALOC_SUFFIX.get(user_group)
        logger.info(
            "language redirect: user=%s group=%s — redirecting %d delta key(s)",
            lang, user_group, len(redirects))

        new_file_deltas: dict = dict(file_deltas)
        for old_key, new_key, src_group, to_redirect, keep_here in redirects:
            if keep_here:
                new_file_deltas[old_key] = list(keep_here)
            else:
                new_file_deltas.pop(old_key, None)
            # Copy each delta dict so `_rewritten_bytes` never leaks onto
            # the underlying objects that other code paths may share.
            deltas_copy = [dict(d) for d in to_redirect]
            from_suffix = GROUP_TO_PALOC_SUFFIX.get(src_group)
            # Rewrite PAMT bytes in-place for every is_new PAMT delta under
            # this key so the staged bytes carry the correct .paloc name.
            if old_key.endswith(".pamt") and from_suffix and to_suffix:
                for d in deltas_copy:
                    if not d.get("is_new"):
                        continue
                    dp = d.get("delta_path")
                    if not dp:
                        continue
                    try:
                        src_bytes = Path(dp).read_bytes()
                    except OSError as e:
                        logger.warning("lang redirect: read failed %s: %s", dp, e)
                        continue
                    rewritten = rewrite_pamt_localization_filename(
                        src_bytes, from_suffix, to_suffix)
                    if rewritten:
                        # Stash rewritten bytes on the delta so _compose_pamt
                        # / new-PAMT handler picks them up.
                        d["_rewritten_bytes"] = rewritten
                        logger.info(
                            "lang redirect: %s → %s (PAMT filename: %s→%s)",
                            old_key, new_key, from_suffix, to_suffix)
            existing_target = new_file_deltas.get(new_key)
            if existing_target:
                merged = list(existing_target) + deltas_copy
                # Preserve CDUMM precedence: higher priority number first,
                # lower priority number (winner) last.
                merged.sort(key=lambda d: -int(d.get("priority", 0)))
                new_file_deltas[new_key] = merged
            else:
                new_file_deltas[new_key] = deltas_copy

        # Also redirect revert paths pointing at a redirected language dir,
        # without ever adding an actively-modded user_group path to reverts.
        active_dirs = {
            fp.split("/", 1)[0] for fp in new_file_deltas if "/" in fp
        }
        new_reverts_set: set[str] = set()
        for rf in revert_files:
            top = rf.split("/", 1)[0] if "/" in rf else rf
            if top in LOCALIZATION_GROUPS and top != user_group and "/" in rf:
                new_rf = rf.replace(f"{top}/", f"{user_group}/", 1)
                if new_rf in new_file_deltas or (
                    new_rf == f"{user_group}/0.pamt"
                    and user_group in active_dirs
                ):
                    new_reverts_set.add(rf)
                else:
                    new_reverts_set.add(new_rf)
            else:
                new_reverts_set.add(rf)

        if isinstance(revert_files, set):
            return new_file_deltas, new_reverts_set
        return new_file_deltas, sorted(new_reverts_set)

    def _allocate_overlay_dir(self, staged_dirs: set[str] | None = None) -> str:
        """Find the next available 4-digit directory >= 0037 for the overlay PAZ.

        Args:
            staged_dirs: directories already claimed by standalone mods in this
                         apply session (from file_deltas). Overlay must not
                         collide with these.
        """
        taken = staged_dirs or set()
        max_num = 36  # start after 0036 (used by standalone mods)
        for d in self._game_dir.iterdir():
            if d.is_dir() and d.name.isdigit() and len(d.name) == 4:
                num = int(d.name)
                if num > max_num:
                    max_num = num
        for d in taken:
            if d.isdigit() and len(d) == 4:
                num = int(d)
                if num > max_num:
                    max_num = num
        # Never collide with dir numbers the live or vanilla PAPGT
        # already claims. Crimson Desert 2.0 ships placeholder entries
        # 0036-0040 (optional language-pack slots with NO dir on disk);
        # squatting one hands the overlay the placeholder's
        # is_optional=1 flags and the game silently never mounts it
        # (GitHub #383). Both indexes are scanned because a pre-fix
        # apply may have stripped the placeholders from the live one.
        from cdumm.archive.papgt_manager import reserved_papgt_dir_numbers
        for num in reserved_papgt_dir_numbers(self._game_dir, self._vanilla_dir):
            if num > max_num:
                max_num = num
        overlay_num = max_num + 1
        return f"{overlay_num:04d}"

    def _pending_revert_rows(self) -> list:
        """pending_reverts rows [(id, file_path, is_new, entry_path)].

        _apply loads them once. A worker that only has _db set reads them
        here."""
        rows = getattr(self, "_pending_reverts", None)
        if rows is None:
            from cdumm.engine.pending_reverts import pending_revert_rows
            rows = pending_revert_rows(self._db.connection)
        return rows

    def _pending_rows_acting(self, enabled_files: set[str]) -> list:
        """The pending_reverts rows this Apply undoes.

        A recorded new file in a 0036+ folder that an enabled mod still has
        files in is left alone. That mod is entry patches of the folder (an
        import from before the applied-folder check, or CDUMM's converted
        output, which keeps the size rule), so deleting a file there, its
        0.pamt above all, would unmount it. The row is cleared with the
        others and the folder stays with the enabled mod."""
        used = {fp.split("/", 1)[0] for fp in enabled_files if "/" in fp}
        acting = []
        for row in self._pending_revert_rows():
            top = row[1].split("/", 1)[0]
            if (row[2] and top in used and top.isdigit() and len(top) == 4
                    and int(top) >= 36):
                logger.debug("pending_reverts: leaving %s, an enabled mod "
                             "still uses %s", row[1], top)
                continue
            acting.append(row)
        return acting

    def _pending_rows_held(self, enabled_files: set[str], revert_files,
                           staged) -> tuple[set[str], set[int]]:
        """Recorded in-place entry edits this Apply leaves for a later one.

        While an enabled mod has files in the folder, _get_files_to_revert
        doesn't restore the folder's 0.pamt, and Phase 2 rewrites it only
        for an in-place entry or a .pamt delta. When neither happens and the
        live 0.pamt differs from the snapshot, it can still index the
        removed mod's edit (an entry it moved past the vanilla end of the
        PAZ, say), so restoring the PAZ alone would leave a PAMT that points
        at the wrong bytes. The PAZ stays as well, and so do its rows, for
        the Apply after that folder is free.

        Returns (the PAZ paths Phase 3 leaves alone, the row ids to keep)."""
        written = {p for p in (*staged, *revert_files) if p.endswith("/0.pamt")}
        acting = self._pending_rows_acting(enabled_files)
        checked: set[str] = set()
        held_dirs: set[str] = set()
        for _pid, fp, _new, ep in acting:
            if not ep or "/" not in fp:
                continue
            folder = fp.rsplit("/", 1)[0]
            pamt = f"{folder}/0.pamt"
            if folder in checked or pamt in written:
                continue
            checked.add(folder)
            if _live_matches_snapshot(self._db, self._game_dir, pamt) is False:
                held_dirs.add(folder)
                logger.info("pending_reverts: leaving %s and the entry edits in "
                            "%s as they are while an enabled mod uses the folder",
                            pamt, folder)
        held_paz = {fp for _pid, fp, _new, ep in acting
                    if ep and "/" in fp and fp.rsplit("/", 1)[0] in held_dirs}
        held_ids = {pid for pid, fp, _new, _ep in acting if fp in held_paz}
        return held_paz, held_ids

    def _get_files_to_revert(self, enabled_files: set[str]) -> list[str]:
        """Find files modified by disabled mods that no enabled mod covers.

        For ENTR deltas (entry-level PAZ modifications), the PAMT is also
        modified during apply but has no delta record. Include the PAMT
        for any PAZ directory being reverted so it's restored to vanilla too.

        A mod removed while still applied (pending_reverts) counts as a
        disabled one.
        """
        cursor = self._db.connection.execute(
            "SELECT DISTINCT md.file_path, md.entry_path "
            "FROM mod_deltas md "
            "JOIN mods m ON md.mod_id = m.id "
            "WHERE m.enabled = 0 AND m.mod_type = 'paz' "
            "AND COALESCE(md.kind, '') NOT IN "
            "('xml_patch', 'xml_merge', 'css_patch', 'css_merge', "
            "'html_patch', 'html_merge')"
        )
        rows = cursor.fetchall()
        rows += [(fp, ep) for _pid, fp, _new, ep
                 in self._pending_rows_acting(enabled_files)]
        disabled_files: set[str] = set()
        disabled_pamt_dirs: set[str] = set()
        for file_path, entry_path in rows:
            disabled_files.add(file_path)
            # Track directories where disabled ENTR deltas modified the PAMT
            if entry_path and "/" in file_path:
                disabled_pamt_dirs.add(file_path.rsplit("/", 1)[0])

        # Only add PAMTs for directories where NO enabled mod has ENTR deltas.
        # If an enabled mod uses the same directory, the PAMT will be updated
        # by the ENTR apply (Phase 2) and must NOT be overwritten by revert.
        enabled_entr_dirs: set[str] = set()
        for fp in enabled_files:
            if "/" in fp:
                enabled_entr_dirs.add(fp.rsplit("/", 1)[0])
        for pamt_dir in disabled_pamt_dirs - enabled_entr_dirs:
            disabled_files.add(pamt_dir + "/0.pamt")

        return sorted(disabled_files - enabled_files)

    def _get_new_files_to_delete(self, enabled_files: set[str]) -> set[str]:
        """Find new files from disabled mods that no enabled mod provides."""
        cursor = self._db.connection.execute(
            "SELECT DISTINCT md.file_path "
            "FROM mod_deltas md "
            "JOIN mods m ON md.mod_id = m.id "
            "WHERE m.enabled = 0 AND m.mod_type = 'paz' AND md.is_new = 1"
        )
        disabled_new = {row[0] for row in cursor.fetchall()}
        # ...and so are a removed mod's (pending_reverts). Their is_new reads
        # 0 for a path the vanilla snapshot lists, so a vanilla file never is.
        disabled_new |= {fp for _pid, fp, is_new, _ep
                         in self._pending_rows_acting(enabled_files) if is_new}
        # Don't delete if an enabled mod also provides this new file
        return disabled_new - enabled_files

    def _get_file_deltas(self) -> dict[str, list[dict]]:
        """Get all deltas for enabled mods, grouped by file path."""
        cursor = self._db.connection.execute(
            "SELECT DISTINCT md.file_path, md.delta_path, m.name, "
            "md.is_new, md.entry_path, md.json_patches, m.force_inplace, "
            "m.game_version_hash, md.byte_end, m.json_source, m.priority, "
            "m.id "
            "FROM mod_deltas md "
            "JOIN mods m ON md.mod_id = m.id "
            "WHERE m.enabled = 1 AND m.mod_type = 'paz' "
            "AND COALESCE(md.kind, '') NOT IN "
            "('xml_patch', 'xml_merge', 'css_patch', 'css_merge', "
            "'html_patch', 'html_merge') "
            "ORDER BY CASE WHEN m.conflict_mode='override' THEN 1 ELSE 0 END, "
            "m.priority DESC, md.file_path"
        )

        file_deltas: dict[str, list[dict]] = {}
        seen_deltas: set[str] = set()

        for file_path, delta_path, mod_name, is_new, entry_path, json_patches, force_inplace, game_ver_hash, byte_end, json_source, m_priority, mod_id in cursor.fetchall():
            # #145 Option Y originally hard-skipped ENTR deltas from
            # mods with json_source, assuming the Phase 1a aggregator
            # would always cover them. That silently dropped a mod
            # whenever process_json_patches_for_overlay skipped its
            # patch (byte identity vs vanilla, mount-time extract
            # failure, non-data-table mismatch, missing source.json).
            # SirFapZalot's packed Improved Controller hit that on
            # v3.1.3 — aggregator drops, ENTR skipped, mod inert.
            #
            # Fix: keep the ENTR delta in play. When the aggregator
            # DOES produce an overlay entry, we end up with two
            # entries for the same (pamt_dir, entry_path); they
            # collide in _merge_same_target_overlay_entries, which
            # picks the priority-winner (aggregator tags its entries
            # with the lowest priority number among contributors, so
            # it wins on overlap while the ENTR remains as fallback).
            if delta_path in seen_deltas:
                continue
            # Skip deltas whose files are missing (zombie entries from old resets)
            if not Path(delta_path).exists():
                logger.warning("Skipping missing delta: %s (%s)", delta_path, mod_name)
                continue
            seen_deltas.add(delta_path)
            d = {
                "delta_path": delta_path,
                "mod_id": mod_id,
                "mod_name": mod_name,
                "is_new": bool(is_new),
                # Carried so downstream winner-selection (e.g. the
                # full-replace branch in _compose_file, which sorts
                # ascending and picks [0] because the lower priority
                # number wins) has a real key to sort on. Without it,
                # every delta sorted as 0 and the winner was whatever
                # order the SQL produced.
                "priority": m_priority if m_priority is not None else 0,
            }
            if entry_path:
                d["entry_path"] = entry_path
            if json_patches:
                d["json_patches"] = json_patches
            if force_inplace:
                d["force_inplace"] = True
            file_deltas.setdefault(file_path, []).append(d)

        return file_deltas


REVERT_BOTH_MESSAGE = (
    "Revert complete! Both install routes were on record: CDUMM removed the "
    "runtime plugin's manifest and served files, and put back the bytes it "
    "had edited in place. The runtime plugin itself stays installed but "
    "does nothing without a manifest; Settings > Game > \"Remove runtime "
    "plugin\" removes it.")


def _file_of(meta: dict) -> tuple[str, str, str]:
    """The archive and the file an overlay entry or a stored copy is of. The
    last, the whole path, is there when the game has the name twice."""
    return tuple(str(meta.get(k) or "").lower()
                 for k in ("pamt_dir", "entry_path", "full_path"))


def _is_of(copy: tuple[str, str, str], file: tuple[str, str, str],
           patch_of: str) -> bool:
    """Whether ``copy`` is of the ``file`` a patch for ``patch_of`` was made
    on (``_file_of``)."""
    from cdumm.engine.runtime_apply import same_file
    if file[0].isdigit():
        return copy[:2] == file[:2] and (
            copy[2] == file[2] or not (copy[2] and file[2]))
    # Made on the file of an archive a mod adds, which has its own folders.
    return _name_of(copy[1]) == _name_of(patch_of) and (
        not copy[2] or same_file(copy[2], patch_of))


def _not_made(patches: list[dict],
              skips: list[dict]) -> set[tuple[object, str]]:
    """The (mod, file) of ``patches`` whose every change was skipped. Not
    for data tables, whose changes are counted elsewhere."""
    left: dict[tuple[object, str], int] = {}
    file_of: dict[tuple[object, object], tuple[object, str]] = {}
    for p in patches:
        gf = str(p.get("game_file") or "")
        for c in p.get("changes") or ():
            mid = c.get("_source_mod_id")
            if mid is not None and not is_table_path(gf):
                file_of[mid, c.get("_target_file")] = mid, gf
                left[mid, gf] = left.get((mid, gf), 0) + 1
    for s in skips:
        key = file_of.get((s.get("_source_mod_id"), s.get("_target_file")))
        if key:
            left[key] -= 1
    return {key for key, n in left.items() if n <= 0}


def _made_by(meta: dict, row: dict) -> None:
    """Write the mod of a stored row into the overlay entry made from it
    (``runtime_apply.mods_in``)."""
    meta["_in"] = [(_mod_key(row), str(row.get("mod_name") or ""),
                    row.get("priority", 10_000))]


def _is_made(meta: dict) -> bool:
    """Whether an overlay entry is the game's file with mods' patches, and
    not one a mod ships."""
    return "_aggregated_from" in meta or "_patched" in meta


def _who(meta: dict, above: int | None = None) -> list[str]:
    """The mods whose changes are in an overlay entry, or only those with
    the priority ``above`` or a higher one: of two with the same, the one
    that came last wins."""
    ranks = meta.get("_ranks")
    if above is not None and ranks:
        return [name for prio, name in ranks if name and prio <= above]
    name = meta.get("mod_name") or meta.get("_named")
    return [str(name)] if name else []


def _ranks_in(copies: list[tuple[bytes, dict]], which: Iterable[int]
              ) -> list[int]:
    """The priorities of the mods in ``which`` of ``copies``, best first."""
    return sorted(prio for i in which for prio, _ in
                  copies[i][1].get("_ranks")
                  or [(copies[i][1].get("priority", 10_000), "")])


def _by_rank(copy: tuple[bytes, dict], came: int,
             others: list[tuple[int, int]], game: bytes, text: bool
             ) -> list[tuple[bytes, dict]]:
    """An overlay entry several JSON mods made, as one for each group of
    them that no other copy of the file ranks between. ``others`` are the
    ranks of those copies."""
    from cdumm.engine.json_patch_handler import laid_over
    groups: dict[int, list] = {}
    for prio, name, layer in copy[1].get("_layers") or ():
        better = sum(o < (prio, -came) for o in others)
        groups.setdefault(better, []).append((prio, name, layer))
    if len(groups) < 2:
        return [copy]
    return [_of_layers(copy[1], its, laid_over(
        game, [layer for _, _, layer in its], text))
        for its in groups.values()]


def _by_mod(copy: tuple[bytes, dict]) -> list[tuple[bytes, dict]]:
    """An overlay entry several JSON mods made, as one for each of them, the
    best mod's first."""
    its = copy[1].get("_layers") or ()
    if len(its) < 2:
        return [copy]
    return [_of_layers(copy[1], [one], one[2][0]) for one in reversed(its)]


def _of_layers(meta: dict, its: list, body: bytes) -> tuple[bytes, dict]:
    """The overlay entry of some of the JSON mods in ``meta``'s."""
    names = {name for _, name, _ in its}
    return body, {
        **meta, "_layers": its,
        "_in": [m for m in meta.get("_in") or () if m[1] in names],
        "priority": min(prio for prio, _, _ in its),
        "mod_name": ", ".join(dict.fromkeys(name for _, name, _ in its)),
        "_ranks": [(prio, name) for prio, name, _ in its],
        "_places": [(at, at + old) for _, _, (_, pieces) in its
                    for at, old, _ in pieces]}


def _name_of(path: object) -> str:
    """A file's name without its folders."""
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_unmarked(stored: str) -> bool:
    """Whether an older import stored the file, which didn't say if it is
    the mod's own or the game's with a patch."""
    from cdumm.engine.delta_engine import load_entry_meta
    return load_entry_meta(Path(stored)).get("byte_patch") is None


def _is_own_patch(stored: str, changes: list[dict]) -> bool:
    """Whether a stored file is only the game's with ``changes`` made, and
    not one the mod ships whole."""
    from cdumm.engine.delta_engine import load_entry_delta, load_entry_meta
    from cdumm.engine.json_patch_handler import SIGNATURE_TAG
    from cdumm.engine.whole_tables import holds_change
    own = load_entry_meta(Path(stored)).get("byte_patch")
    if own is None:                     # older imports didn't mark it
        if any(isinstance(c, dict) and c.get(SIGNATURE_TAG)
               for c in changes):
            return True                 # the places count from that
        return holds_change(load_entry_delta(Path(stored))[0], changes)
    return bool(own)


def _with_changes(game: bytes, changes: list[dict],
                  skipped: list[dict] | None = None
                  ) -> tuple[bytes, list[tuple[int, int]] | None]:
    """The game's file with those of ``changes`` made that fit, and where
    they wrote."""
    from cdumm.engine.json_patch_handler import (
        Piece,
        _apply_byte_patches,
        places_of,
    )
    now = bytearray(game)
    pieces: list[Piece] = []
    _apply_byte_patches(now, changes, vanilla_data=game,
                        skipped_out=[] if skipped is None else skipped,
                        pieces_out=pieces)
    return bytes(now), places_of(pieces)


def _patched_copies(db, rows: list[dict],
                    remade: Callable[[dict], tuple | None],
                    told: Callable[[dict], dict] = lambda doc: doc
                    ) -> list[dict]:
    """Those of ``rows`` that are only the game's file with the mod's own
    JSON patch on it. Not data tables: ``_drop_covered_copies`` has taken
    those. Nor the copy of a mod whose JSON file can't be read: it is all
    there is.

    Each has its ``_file``, the ``_changes`` that can be in it, a list for
    each file of that name the mod patches and one of all, and whether any
    is ``_off``, as such a change is marked too. ``remade`` tells an unmarked
    copy of an older import from a file the mod ships."""
    import json as _json

    from cdumm.engine.delta_engine import load_entry_meta
    from cdumm.engine.json_patch_handler import own_signature

    patches: dict[int, dict[str, dict[str, list[dict]]]] = {}
    out = []
    for d in rows:
        mod_id, path = d.get("mod_id"), d.get("entry_path")
        if not path or is_table_path(path):
            continue
        if mod_id not in patches:
            source, off_raw = db.connection.execute(
                "SELECT json_source, disabled_patches FROM mods "
                "WHERE id = ?", (mod_id,)).fetchone() or (None, None)
            by_name = patches[mod_id] = {}
            try:
                off = set(_json.loads(off_raw) if off_raw else [])
            except (ValueError, TypeError):
                off = set()
            try:
                n = 0
                for p in told(load_mod_json(source))["patches"]:
                    file = str(p.get("game_file") or "")
                    if not file:
                        continue        # has no place in the list
                    its = by_name.setdefault(_name_of(file), {}).setdefault(
                        file.replace("\\", "/").lower(), [])
                    for c in own_signature(p):
                        its.append({**c, "_off": True} if n in off else c)
                        n += 1
            except (OSError, TypeError, ValueError):
                by_name.clear()
        files = list(patches[mod_id].get(_name_of(path), {}).values())
        every = [c for changes in files for c in changes]
        if not every:
            continue
        try:
            d = {**d, "_changes": files + [every] * (len(files) > 1),
                 "_off": any(c.get("_off") for c in every),
                 "_file": _file_of({"entry_path": path, **load_entry_meta(
                     Path(d["delta_path"]))})}
            if _is_own_patch(d["delta_path"], every) or (
                    _is_unmarked(d["delta_path"])
                    and (got := remade(d)) is not None
                    and got[1] is not None):
                out.append(d)
        except (OSError, ValueError):
            continue            # whoever needs it says so
    return out


def _drop_covered_copies(db, file_deltas: dict[str, list[dict]],
                         tables: bool) -> list[str]:
    """Take a JSON byte patch's own ready-patched copies out of
    ``file_deltas`` where they would stand in for changes that must not
    be made. Its import keeps every file it patches both as the patch and
    as a patched copy; the copy is there for a patch the Apply can't use
    (``_get_file_deltas``), and it holds every change, whatever became of
    them:

    * a data table (``tables``: game 2.06+): the changes CDUMM can prove
      reach the table as field edits (``bytepatch_translate``). The copy
      would bring the refused ones back as raw bytes, which stops the
      whole Apply. A whole table the mod ships besides stays: that one is
      no copy (``whole_tables``);
    * without ``tables``, a file with a change the player switched off
      (``_hold_patched_copies`` sees to those else).

    A table's copy goes whether or not the mod's JSON file can still be
    read: the card names one, the row holds the JSON's changes
    (``json_patches``), or the import left its ``source.json`` beside the
    copy. So does any copy when changes are switched off and the file can't
    be read: nobody knows which. Returns what to tell the player: the mods whose
    JSON file is gone or can't be read, and what of them is left out for it.
    """
    import json as _json

    def ships(stored: str, changes: list[dict] | None = None) -> bool:
        """Whether the mod ships this file whole, besides its patches."""
        try:
            return not _is_own_patch(stored, changes or [])
        except (OSError, TypeError, ValueError):
            return False

    from cdumm.archive.table_ext import is_table_path
    from cdumm.engine.json_patch_handler import own_signature
    from cdumm.engine.whole_tables import own_patch_rows
    drop: set[str] = set()
    notes: list[str] = []
    for mod_id, name, source, off_raw in db.connection.execute(
            "SELECT id, name, json_source, disabled_patches FROM mods "
            "WHERE enabled = 1 ORDER BY id").fetchall():
        rows = db.connection.execute(
            "SELECT delta_path, entry_path, json_patches FROM mod_deltas "
            "WHERE mod_id = ?", (mod_id,)).fetchall()
        try:
            off = set(_json.loads(off_raw) if off_raw else [])
        except (ValueError, TypeError):
            off = set()
        try:
            if not source:
                raise ValueError("the card names no JSON file")
            patches = [p for p in load_mod_json(source)["patches"]
                       if p.get("game_file")]
        except (OSError, ValueError):
            lost = set()
            for dpath, epath, changes in rows:
                if not epath:
                    continue
                if tables and is_table_path(epath) and (
                        source or changes or (dpath and Path(
                            dpath).with_name("source.json").is_file())):
                    drop.add(dpath)
                    lost.add(epath)
                elif source and (not (dpath and Path(dpath).is_file())
                                 or off and not ships(dpath)):
                    drop.add(dpath)     # only the JSON file tells
                    lost.add(epath)
            if lost:
                notes.append(
                    f"The stored JSON file of '{name}' is missing or can't "
                    f"be read, so its changes to {', '.join(sorted(lost))} "
                    f"were left out. Import the mod again.")
            elif source and not rows:
                notes.append(
                    f"The stored JSON file of '{name}' is missing or can't "
                    f"be read, so none of its changes were made. Import the "
                    f"mod again.")
            continue
        copies = own_patch_rows(db, mod_id) if tables else set()
        # the files with a change switched off, and all their changes
        changed: dict[str, list[dict]] = {}
        i = 0
        for p in patches:
            gf = str(p["game_file"]).lower()
            n = len(p.get("changes") or [])
            if not off.isdisjoint(range(i, i + n)):
                changed.setdefault(_name_of(gf), [])
            i += n
        for p in patches:
            if _name_of(p["game_file"]) in changed:
                changed[_name_of(p["game_file"])] += own_signature(p)
        for dpath, epath, _changes in rows:
            if not epath:
                continue
            if (epath, dpath) in copies or (
                    not tables and _name_of(epath) in changed
                    and not ships(dpath, changed[_name_of(epath)])):
                drop.add(dpath)
    for fp in list(file_deltas):
        kept = [d for d in file_deltas[fp] if d["delta_path"] not in drop]
        if kept:
            file_deltas[fp] = kept
        else:
            del file_deltas[fp]
    return notes


class RevertWorker(QObject):
    """Background worker for revert operation."""

    progress_updated = Signal(int, str)
    finished = Signal()
    error_occurred = Signal(str)
    warning = Signal(str)

    def __init__(self, game_dir: Path, vanilla_dir: Path, db_path: Path) -> None:
        super().__init__()
        self._game_dir = game_dir
        self._vanilla_dir = vanilla_dir
        self._db_path = db_path

    def run(self) -> None:
        try:
            from cdumm.archive.papgt_manager import game_uses_signed_index
            if game_uses_signed_index(self._game_dir):
                from cdumm.engine import inplace_install as _ip
                from cdumm.engine import runtime_apply as _ra
                journal = (Path(self._db_path).parent
                           / _ip.INPLACE_DIRNAME / _ip.JOURNAL_NAME)
                has_runtime_state = _ra.has_runtime_state(self._game_dir)
                rt_on = _ra.setting_enabled_in_db(self._db_path)
                ip_on = _ip.setting_enabled_in_db(self._db_path)
                if not (has_runtime_state or rt_on or journal.exists() or ip_on):
                    logger.warning(
                        "Revert refused: game uses a signed archive index")
                    self.error_occurred.emit(_ra.signed_index_message())
                    return
                self._db = Database(self._db_path)
                self._db.initialize()
                try:
                    if has_runtime_state and journal.exists():
                        self._revert_both()
                    elif has_runtime_state or (rt_on and not journal.exists()):
                        self._revert_runtime()
                    else:
                        self._revert_inplace()
                finally:
                    self._db.close()
                return
            self._db = Database(self._db_path)
            self._db.initialize()
            self._revert()
            self._db.close()
        except Exception as e:
            logger.error("Revert failed: %s", e, exc_info=True)
            self.error_occurred.emit(f"Revert failed: {e}")

    def _revert_both(self) -> None:
        """A runtime manifest and an in-place journal are both on record
        (a route switch an older CDUMM allowed): undo both, runtime first,
        and say so."""
        logger.warning(
            "Revert: both a runtime plugin manifest and an in-place journal "
            "are on record; reverting both")
        self._revert_runtime(finish=False)
        if not self._revert_inplace(finish=False):
            return
        self.progress_updated.emit(100, REVERT_BOTH_MESSAGE)
        self.finished.emit()

    def _revert_inplace(self, *, finish: bool = True) -> bool:
        """Revert an in-place install on a signed game (#458). Returns
        False when it was refused (the error is already emitted)."""
        from cdumm.engine import inplace_install as _ip
        from cdumm.storage.config import Config as _Config
        root = get_cdmods_root(_Config(self._db), self._game_dir)
        try:
            (root / ".apply_fingerprint").unlink(missing_ok=True)
        except OSError:
            pass
        try:
            report = _ip.revert_all(
                self._game_dir, root, _snapshot_hash_lookup(self._db),
                progress=self.progress_updated.emit)
        except _ip.InplaceRefused as e:
            logger.warning("In-place revert refused: %s", e)
            self.error_occurred.emit(str(e))
            return False
        for note in report.get("notes", []):
            self.warning.emit(note)
        if report.get("nothing"):
            logger.info("In-place revert: nothing installed in place")
            if finish:
                self.progress_updated.emit(
                    100, "Nothing to revert; CDUMM has no mods installed "
                         "in place.")
        else:
            logger.info("In-place revert restored %d of %d range(s)",
                        report["restored"], report["entries"])
            if finish:
                self.progress_updated.emit(100, "Revert complete!")
        if finish:
            self.finished.emit()
        return True

    def _revert_runtime(self, *, finish: bool = True) -> None:
        """Revert a runtime plugin install: delete ``manifest.tsv`` first,
        then staged ``0.pathc`` and ``files/``, leaving ``CdummRuntime.asi``
        and the ASI loader installed and inert."""
        from cdumm.engine import runtime_apply as _ra
        from cdumm.storage.config import Config as _Config

        try:
            fp_path = (
                get_cdmods_root(_Config(self._db), self._game_dir)
                / ".apply_fingerprint"
            )
            if fp_path.exists():
                fp_path.unlink()
        except Exception:
            pass

        _ra.revert_runtime_install(
            self._game_dir, progress=self.progress_updated.emit)
        if finish:
            self.finished.emit()

    def _revert(self) -> None:
        """Revert all mod-affected files to vanilla using range or full backups."""
        # Invalidate apply fingerprint
        try:
            from cdumm.storage.config import Config as _Config
            fp_path = (
                get_cdmods_root(_Config(self._db), self._game_dir)
                / ".apply_fingerprint"
            )
            if fp_path.exists():
                fp_path.unlink()
        except Exception:
            pass

        # Get all files any mod has ever touched
        cursor = self._db.connection.execute(
            "SELECT DISTINCT file_path, is_new, entry_path FROM mod_deltas")
        rows = cursor.fetchall()
        # A mod removed while still applied (pending_reverts) is reverted
        # like any row. Read after mod_deltas, so a removal that commits in
        # between is seen in one of the two reads.
        from cdumm.engine.pending_reverts import pending_revert_rows
        pending = pending_revert_rows(self._db.connection)
        pending_paths = {fp for _pid, fp, _new, _ep in pending}
        _seen = set(rows)
        for _pid, fp, is_new, ep in pending:
            if (fp, is_new, ep) not in _seen:
                _seen.add((fp, is_new, ep))
                rows.append((fp, is_new, ep))
        mod_files = [row[0] for row in rows]
        new_files = {row[0] for row in rows if row[1]}
        # Files with ONLY entry deltas (overlay) — game files are untouched
        entr_files: set[str] = set()
        byte_files: set[str] = set()
        for fp, is_new, entry_path in rows:
            if entry_path:
                entr_files.add(fp)
            else:
                byte_files.add(fp)
        overlay_only_files = entr_files - byte_files  # files that ONLY have ENTR deltas

        if not mod_files:
            self.error_occurred.emit("No mod data found. Nothing to revert.")
            return

        total = len(mod_files)
        self.progress_updated.emit(0, f"Reverting {total} file(s) to vanilla...")

        staging_dir = self._game_dir / ".cdumm_staging"
        staging_dir.mkdir(exist_ok=True)
        txn = TransactionalIO(self._game_dir, staging_dir)

        reverted = 0
        failed_files: list[str] = []
        # Paths this Revert deleted, restored or found vanilla: only their
        # pending_reverts rows are cleared after the commit.
        undone: set[str] = set()
        try:
            for i, file_path in enumerate(mod_files):
                pct = int((i / total) * 90)
                self.progress_updated.emit(pct, f"Restoring {file_path}...")
                _yield_gil()

                if file_path in new_files:
                    # New file — delete it (didn't exist in vanilla)
                    game_path = self._game_dir / file_path.replace("/", os.sep)
                    if game_path.exists():
                        game_path.unlink()
                        logger.info("Deleted mod-added file: %s", file_path)
                        reverted += 1
                    elif file_path in pending_paths:
                        # A removed mod's new file that is already gone has
                        # nothing left to undo. Counting it keeps a stale
                        # record from ending in "No vanilla backups found".
                        reverted += 1
                    undone.add(file_path)
                    continue

                if file_path in overlay_only_files:
                    # ENTR-only file — game file was never modified (overlay handles it)
                    # No backup needed, just skip. Overlay cleanup happens below.
                    reverted += 1
                    continue

                vanilla_bytes = self._get_vanilla_bytes(file_path)
                if vanilla_bytes:
                    txn.stage_file(file_path, vanilla_bytes)
                    reverted += 1
                    undone.add(file_path)
                else:
                    logger.warning("Cannot revert %s — no backup found", file_path)
                    failed_files.append(file_path)

            if reverted == 0:
                self.error_occurred.emit(
                    "No vanilla backups found. Use Steam 'Verify Integrity' to restore.")
                return

            # Restore implicitly modified files (PATHC, PAMTs with CRC fixes)
            for implicit_file in ["meta/0.pathc"]:
                vanilla_bytes = self._get_vanilla_bytes(implicit_file)
                if vanilla_bytes:
                    game_path = self._game_dir / implicit_file.replace("/", os.sep)
                    if game_path.exists():
                        current = game_path.read_bytes()
                        if current != vanilla_bytes:
                            txn.stage_file(implicit_file, vanilla_bytes)
                            logger.info("Restored implicit backup: %s", implicit_file)
                            reverted += 1
                        undone.add(implicit_file)

            # Restore any PAMTs and PAZs that differ from vanilla.
            # GitHub #71 (jscrump1278): this loop reads every vanilla
            # backup PAZ (some 100+MB) AND the matching live PAZ for a
            # bytes-equal check, with NO progress updates between 90%
            # and 91%. On a typical 36-dir install that's ~7GB of disk
            # I/O while the progress bar appears frozen, leading users
            # to assume the worker hung. Emit per-dir progress so the
            # bar moves and add a fast hash-comparison short-circuit
            # before the full bytes-compare.
            vanilla_dirs = sorted(
                d for d in self._game_dir.iterdir()
                if d.is_dir() and d.name.isdigit() and len(d.name) == 4
                and int(d.name) < 36
            )
            for vd_idx, d in enumerate(vanilla_dirs):
                # The percent stays at 90 (orphan cleanup is at 91),
                # but the status message changes per dir so users see
                # the worker is actively making progress (not hung).
                self.progress_updated.emit(
                    90,
                    f"Verifying {d.name}/ "
                    f"({vd_idx + 1}/{len(vanilla_dirs)})...")
                _yield_gil()
                for fname in ["0.pamt", "0.paz"]:
                    rel = f"{d.name}/{fname}"
                    # Per-file try/except so a single read failure
                    # (locked file, antivirus interference, transient
                    # I/O error) doesn't abort the entire revert and
                    # leave the user stuck. Log + continue.
                    try:
                        vanilla_bytes = self._get_vanilla_bytes(rel)
                    except OSError as e:
                        logger.warning(
                            "Revert verify: skipped %s due to read "
                            "error: %s", rel, e)
                        continue
                    if vanilla_bytes:
                        fpath = d / fname
                        if fpath.exists():
                            try:
                                actual_size = fpath.stat().st_size
                                if actual_size == len(vanilla_bytes):
                                    # Same size — check content. For
                                    # large files, stream-hash live
                                    # and compare to in-memory hash of
                                    # vanilla_bytes. Avoids loading
                                    # 200MB at once for 100MB PAZ.
                                    if actual_size > 5 * 1024 * 1024:
                                        import hashlib
                                        h = hashlib.sha256()
                                        with open(fpath, "rb") as f:
                                            while True:
                                                chunk = f.read(1024 * 1024)
                                                if not chunk:
                                                    break
                                                h.update(chunk)
                                        live_h = h.digest()
                                        van_h = hashlib.sha256(
                                            vanilla_bytes).digest()
                                        if live_h != van_h:
                                            txn.stage_file(rel, vanilla_bytes)
                                            logger.info(
                                                "Restored %s (content diff)",
                                                rel)
                                            reverted += 1
                                    else:
                                        if fpath.read_bytes() != vanilla_bytes:
                                            txn.stage_file(rel, vanilla_bytes)
                                            logger.info(
                                                "Restored %s (content diff)",
                                                rel)
                                            reverted += 1
                                elif actual_size != len(vanilla_bytes):
                                    txn.stage_file(rel, vanilla_bytes)
                                    logger.info(
                                        "Restored %s (size diff)", rel)
                                    reverted += 1
                            except OSError as e:
                                # File locked / antivirus / transient
                                # I/O. Log + continue to next file
                                # rather than aborting the whole
                                # revert.
                                logger.warning(
                                    "Revert verify: read failure on "
                                    "%s, skipping: %s", rel, e)
                                continue
                            undone.add(rel)

            # A removed mod's entry-only path that the loop above left alone
            # (overlay-only) and this check didn't cover is done only if it
            # is vanilla now; otherwise its row stays for the next Apply.
            for fp in (pending_paths & overlay_only_files) - undone:
                if _live_matches_snapshot(self._db, self._game_dir, fp):
                    undone.add(fp)

            # Clean up orphan mod directories (0036+) that are empty or
            # only existed because of standalone mods. Respect the same
            # external-tool protection as the apply path (#83): a 0036+
            # dir with a 0.pamt file is being actively used by some
            # other patcher (e.g. HAWT) and must not be touched.
            self.progress_updated.emit(91, "Cleaning orphan directories...")
            try:
                from cdumm.storage.config import Config as _Cfg
                _raw = _Cfg(self._db).get("protected_external_dirs") or ""
                _user_protected = {
                    s.strip() for s in _raw.split(",") if s.strip()}
            except Exception:
                _user_protected = set()
            # Deletions are DEFERRED until after txn.commit(); the
            # vanilla PAPGT restored below has no entries for mod dirs
            # anyway, and a failed commit rolls back to the pre-revert
            # PAPGT which may still reference them (audit finding C1).
            revert_dir_deletions: list[Path] = []
            for d in sorted(self._game_dir.iterdir()):
                if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
                    continue
                if int(d.name) < 36:
                    continue
                if d.name in _user_protected:
                    logger.info(
                        "Fix Everything: keeping user-protected dir %s",
                        d.name)
                    continue
                # #141 marker check: stale CDUMM overlay dir (from a
                # prior apply) should always be cleaned during Fix
                # Everything since the user's intent is "revert to
                # vanilla".
                if (d / "_cdumm_overlay.marker").exists():
                    revert_dir_deletions.append(d)
                    logger.info(
                        "Fix Everything: queued stale CDUMM overlay "
                        "dir %s for post-commit deletion", d.name)
                    continue
                # Same widened check as the apply path (#83): any
                # .pamt or .paz artifact in the dir means an external
                # tool owns the slot and we must not delete it.
                try:
                    has_paz_artifacts = any(
                        c.suffix.lower() in (".pamt", ".paz")
                        for c in d.iterdir()
                    )
                except OSError as _e:
                    logger.warning(
                        "Fix Everything: could not list %s, keeping "
                        "to be safe: %s", d.name, _e)
                    has_paz_artifacts = True
                if has_paz_artifacts:
                    logger.info(
                        "Fix Everything: keeping externally-managed "
                        "dir %s (has PAZ artifacts)", d.name)
                    continue
                # Check if this directory is in the snapshot (vanilla)
                snap_check = self._db.connection.execute(
                    "SELECT COUNT(*) FROM snapshots WHERE file_path LIKE ?",
                    (d.name + "/%",),
                ).fetchone()[0]
                if snap_check == 0:
                    # Not in snapshot: orphan from mods, queue removal
                    revert_dir_deletions.append(d)
                    logger.info(
                        "Queued orphan mod directory for post-commit "
                        "deletion: %s", d.name)

            # Restore vanilla PAPGT.
            # Always rebuild from scratch during revert to ensure only vanilla
            # directories are included. The backup may be stale (created after
            # a standalone mod added directory 0036+).
            self.progress_updated.emit(92, "Restoring PAPGT...")
            vanilla_papgt = self._vanilla_dir / "meta" / "0.papgt"
            snap_papgt = self._db.connection.execute(
                "SELECT file_size FROM snapshots WHERE file_path = 'meta/0.papgt'"
            ).fetchone()

            # Use backup only if its size matches the snapshot (truly vanilla)
            if (vanilla_papgt.exists() and snap_papgt
                    and vanilla_papgt.stat().st_size == snap_papgt[0]):
                txn.stage_file("meta/0.papgt", vanilla_papgt.read_bytes())
                logger.info("Restored vanilla PAPGT from backup (size matches snapshot)")
            else:
                # Backup is stale or missing — rebuild with only vanilla directories.
                # Feed vanilla PAMT data so all hashes are correct.
                if vanilla_papgt.exists() and snap_papgt:
                    logger.info("PAPGT backup stale (size %d != snapshot %d), rebuilding",
                                vanilla_papgt.stat().st_size, snap_papgt[0])
                papgt_mgr = PapgtManager(self._game_dir, self._vanilla_dir)
                vanilla_pamts: dict[str, bytes] = {}
                # Read all vanilla PAMTs from backed up or game files
                for d in sorted(self._game_dir.iterdir()):
                    if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
                        continue
                    if int(d.name) >= 36:
                        continue  # skip mod directories
                    pamt_path = f"{d.name}/0.pamt"
                    pamt_bytes = self._get_vanilla_bytes(pamt_path)
                    if pamt_bytes:
                        vanilla_pamts[d.name] = pamt_bytes
                try:
                    # exclude_dirs: the queued-for-deletion dirs are
                    # still on disk at this point (deletion deferred
                    # until post-commit), so without the exclusion the
                    # disk scan would re-add them to the index.
                    papgt_bytes = papgt_mgr.rebuild(
                        modified_pamts=vanilla_pamts if vanilla_pamts else None,
                        exclude_dirs={
                            d.name for d in revert_dir_deletions})
                    txn.stage_file("meta/0.papgt", papgt_bytes)
                    logger.info("Rebuilt vanilla PAPGT for revert (%d dirs)",
                                len(vanilla_pamts))
                except FileNotFoundError:
                    pass

            self.progress_updated.emit(95, "Committing revert...")
            txn.commit()

            # Deferred destructive deletions, post-commit only (C1).
            import shutil as _shutil
            for d in revert_dir_deletions:
                _shutil.rmtree(d, ignore_errors=True)
                logger.info(
                    "Post-commit revert cleanup removed %s", d.name)

            # The removed mods' footprint read above: clear what this Revert
            # undid. A path it left modified (overlay-only, or no backup)
            # keeps its row for the next Apply.
            if pending:
                try:
                    from cdumm.engine.pending_reverts import clear_pending_reverts
                    done = [pid for pid, fp, _new, _ep in pending if fp in undone]
                    clear_pending_reverts(self._db.connection, done)
                    logger.info("pending_reverts: cleared %d row(s), kept %d",
                                len(done), len(pending) - len(done))
                except Exception as _e:  # noqa: BLE001 - a committed revert must not report failure
                    logger.warning("pending_reverts: clear after revert failed: %s", _e)

            if failed_files:
                self.warning.emit(
                    f"{len(failed_files)} file(s) could not be reverted "
                    f"(no backup found). Use Steam 'Verify Integrity' to "
                    f"fully restore: {', '.join(failed_files[:5])}"
                    + (f" (+{len(failed_files)-5} more)" if len(failed_files) > 5 else ""))

            self.progress_updated.emit(100, "Revert complete!")
            self.finished.emit()

        except Exception:
            txn.cleanup_staging()
            raise
        finally:
            txn.cleanup_staging()

    def _get_vanilla_bytes(self, file_path: str) -> bytes | None:
        """Get vanilla version from full backup or range backup.

        GitHub #67 (Doleun, 2026-05-03): when the vanilla backup is
        missing (e.g. large PAZ file skipped by _refresh_vanilla_backups,
        or a newly-vanilla path after a game patch), fall back to the
        live game file IF its hash matches the snapshot. That means the
        file is already vanilla on disk — restoring is a no-op for the
        bytes but the path returns successfully so revert doesn't error
        with 'no backup found'.
        """
        full_path = self._vanilla_dir / file_path.replace("/", os.sep)
        if full_path.exists():
            return full_path.read_bytes()

        game_path = self._game_dir / file_path.replace("/", os.sep)
        if not game_path.exists():
            return None

        range_entries = _load_range_backup(self._vanilla_dir, file_path)
        if range_entries:
            buf = bytearray(game_path.read_bytes())
            _apply_ranges_to_buf(buf, range_entries)
            return bytes(buf)

        # Snapshot-hash fallback: if the live file matches the snapshot,
        # it IS vanilla. Return its bytes so revert treats this path
        # as already-clean instead of failing.
        try:
            from cdumm.engine.snapshot_manager import hash_matches
            row = self._db.connection.execute(
                "SELECT file_hash FROM snapshots WHERE file_path = ?",
                (file_path,)).fetchone()
            if row and row[0] and hash_matches(game_path, row[0]):
                return game_path.read_bytes()
        except Exception as e:
            logger.debug(
                "snapshot-hash fallback failed for %s: %s", file_path, e)

        return None
