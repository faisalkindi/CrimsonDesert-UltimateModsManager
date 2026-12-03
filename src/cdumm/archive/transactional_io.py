"""Transactional file I/O using stage + atomic rename pattern.

Ensures game files are never left in a corrupted state. If any step fails,
the previous valid state is preserved. On crash, .pre-apply files serve as
recovery markers.
"""
import errno
import logging
import os
import re
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

PRE_APPLY_SUFFIX = ".pre-apply"
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class TransactionalIO:
    """Manages atomic file swaps for apply/revert operations."""

    def __init__(self, game_dir: Path, staging_dir: Path) -> None:
        self._game_dir = game_dir
        self._staging_dir = staging_dir
        self._staged_files: list[str] = []  # relative POSIX paths

    def _validate_rel_path(self, rel_path: str, *, allow_in_game_abs: bool = True) -> str:
        """Validate and normalize ``rel_path`` to a safe relative POSIX path under ``game_dir``.

        Rejects NUL bytes, empty paths, ``..`` traversal segments, absolute paths
        outside ``game_dir``, and any path resolving outside ``game_dir`` or
        ``staging_dir``.
        """
        if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
            raise ValueError(f"stage_file requires a non-empty relative path; got {rel_path!r}")

        game_resolved = self._game_dir.resolve()
        staging_resolved = self._staging_dir.resolve()

        raw_path = Path(rel_path)
        if raw_path.is_absolute():
            if not allow_in_game_abs:
                raise ValueError(
                    f"transactional_io requires a relative path; got absolute {rel_path!r}."
                )
            try:
                normalised = raw_path.resolve().relative_to(game_resolved)
                rel_path = normalised.as_posix()
                import traceback
                stack = "".join(traceback.format_stack()[-5:-1])
                logger.warning(
                    "stage_file received absolute path %r under "
                    "game_dir; normalising to %r and continuing. "
                    "Upstream caller stack (please fix the importer "
                    "if this repeats):\n%s",
                    str(raw_path), rel_path, stack)
            except ValueError:
                import traceback
                stack = "".join(traceback.format_stack()[-5:-1])
                logger.error(
                    "stage_file got absolute path %r outside game_dir "
                    "%r — refusing. Caller stack:\n%s",
                    rel_path, str(self._game_dir), stack)
                raise ValueError(
                    f"stage_file requires a relative path; got "
                    f"absolute {rel_path!r}. Pass the path relative to "
                    f"game_dir (e.g. '0012/4.paz')."
                )

        norm = rel_path.replace("\\", "/")
        if norm.startswith("/") or _WIN_DRIVE_RE.match(norm):
            raise ValueError(
                f"stage_file requires a relative path; got {rel_path!r}"
            )
        parts = [p for p in norm.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise ValueError(
                f"stage_file refuses unsafe traversal path {rel_path!r}"
            )

        clean_rel = "/".join(parts)
        rel_native = Path(*parts)
        target_resolved = (game_resolved / rel_native).resolve()
        if target_resolved == game_resolved or not target_resolved.is_relative_to(game_resolved):
            raise ValueError(
                f"stage_file refuses path escaping game_dir: {rel_path!r}"
            )
        staged_resolved = (staging_resolved / rel_native).resolve()
        if (staged_resolved == staging_resolved
                or not staged_resolved.is_relative_to(staging_resolved)):
            raise ValueError(
                f"stage_file refuses path escaping staging_dir: {rel_path!r}"
            )
        return clean_rel

    def stage_file(self, rel_path: str, data: bytes) -> None:
        """Write a modified file to the staging directory.

        If the same file is staged again, the data is overwritten (last write wins).
        """
        rel_path = self._validate_rel_path(rel_path, allow_in_game_abs=True)
        staged_path = self._staging_dir / rel_path.replace("/", os.sep)
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        staged_path.write_bytes(data)
        if rel_path not in self._staged_files:
            self._staged_files.append(rel_path)
        logger.debug("Staged: %s (%d bytes)", rel_path, len(data))

    def staged_files(self) -> list[str]:
        """Relative POSIX paths staged so far (copy). Phase 3b's
        already-staged guard called this for months while it did not
        exist; the hasattr fallback made the guard silently empty
        (audit finding I4, 2026-06-10)."""
        return list(self._staged_files)

    def stage_file_if_changed(self, rel_path: str, data: bytes) -> bool:
        """Stage only if the target differs from ``data``.

        Returns True if a stage was performed, False if skipped.
        """
        rel_path = self._validate_rel_path(rel_path, allow_in_game_abs=True)
        target = self._game_dir / rel_path.replace("/", os.sep)
        if target.exists():
            try:
                if target.stat().st_size == len(data):
                    if target.read_bytes() == data:
                        logger.debug(
                            "Skipped stage (target already matches): %s "
                            "(%d bytes)", rel_path, len(data))
                        return False
            except OSError as e:
                logger.debug("Identity check for %s failed (%s) — "
                             "falling through to stage", rel_path, e)
        self.stage_file(rel_path, data)
        return True

    def commit(self) -> None:
        """Atomically swap staged files into the game directory.

        Phase 1: Rename originals to .pre-apply
        Phase 2: Atomically replace staged files into game directory
        If phase 1 or phase 2 fails, rollback phase 1 AND remove newly created files.
        """
        renamed: list[str] = []  # tracks pre-existing files backed up in phase 1
        renamed_set: set[str] = set()
        created: list[str] = []  # tracks brand-new files written in phase 2

        try:
            # Validate every queued path up front (defense in depth if
            # _staged_files was mutated externally).
            validated: list[str] = []
            for rel_path in self._staged_files:
                staged = self._staging_dir / rel_path.replace("/", os.sep)
                target = self._game_dir / rel_path.replace("/", os.sep)
                if str(staged) == str(target):
                    raise ValueError(
                        f"transactional_io: staged path equals target "
                        f"path for {rel_path!r}, refusing to move "
                        f"identical paths. This means {rel_path!r} was "
                        f"added as an absolute path despite stage_file's "
                        f"guard, or _staged_files was mutated externally. "
                        f"staged={staged!s}, target={target!s}"
                    )
                validated.append(
                    self._validate_rel_path(rel_path, allow_in_game_abs=False)
                )

            # Phase 1: move existing originals to .pre-apply atomically
            for rel_path in validated:
                original = self._game_dir / rel_path.replace("/", os.sep)
                backup = original.with_suffix(original.suffix + PRE_APPLY_SUFFIX)

                if original.exists():
                    os.replace(original, backup)
                    renamed.append(rel_path)
                    renamed_set.add(rel_path)
                    logger.debug("Backed up: %s -> %s", original, backup)

            # Phase 2: move staged files to game directory
            for rel_path in validated:
                staged = self._staging_dir / rel_path.replace("/", os.sep)
                target = self._game_dir / rel_path.replace("/", os.sep)
                target.parent.mkdir(parents=True, exist_ok=True)
                if rel_path not in renamed_set:
                    created.append(rel_path)
                try:
                    os.replace(staged, target)
                except OSError as move_err:
                    if move_err.errno == errno.EXDEV:
                        shutil.move(str(staged), str(target))
                    else:
                        raise
                logger.debug("Committed: %s", rel_path)

        except Exception as e:
            logger.error("Commit failed at file swap, rolling back: %s", e)
            self._rollback(renamed, created)
            raise

        # Phase 3: cleanup .pre-apply files
        for rel_path in renamed:
            original = self._game_dir / rel_path.replace("/", os.sep)
            backup = original.with_suffix(original.suffix + PRE_APPLY_SUFFIX)
            if backup.exists():
                backup.unlink()

        logger.info("Transaction committed: %d files", len(self._staged_files))

    def _rollback(self, renamed: list[str],
                  created: list[str] | None = None) -> None:
        """Restore .pre-apply files back to originals and delete newly created files."""
        for rel_path in renamed:
            original = self._game_dir / rel_path.replace("/", os.sep)
            backup = original.with_suffix(original.suffix + PRE_APPLY_SUFFIX)

            if backup.exists():
                os.replace(backup, original)
                logger.debug("Rolled back: %s", rel_path)
            elif original.exists():
                original.unlink(missing_ok=True)

        for rel_path in created or ():
            target = self._game_dir / rel_path.replace("/", os.sep)
            if target.exists():
                try:
                    target.unlink()
                    logger.debug("Removed newly created file on rollback: %s", rel_path)
                except OSError as e:
                    logger.warning(
                        "Could not remove newly created file %s on rollback: %s",
                        target, e)

        logger.info("Rollback complete: %d files restored, %d created removed",
                    len(renamed), len(created or ()))

    def cleanup_staging(self) -> None:
        """Remove staging directory."""
        if self._staging_dir.exists():
            shutil.rmtree(self._staging_dir)

    @staticmethod
    def detect_interrupted_apply(game_dir: Path) -> list[Path]:
        """Detect .pre-apply files indicating a crashed apply operation."""
        return list(game_dir.rglob(f"*{PRE_APPLY_SUFFIX}"))

    @staticmethod
    def recover_from_interrupted(game_dir: Path) -> int:
        """Restore .pre-apply files to originals. Returns count of recovered files."""
        pre_apply_files = TransactionalIO.detect_interrupted_apply(game_dir)
        count = 0
        for backup in pre_apply_files:
            # Strip the .pre-apply suffix (handles multi-dotted names like 0.pamt.pre-apply)
            original = backup.with_name(backup.name.removesuffix(".pre-apply"))
            os.replace(backup, original)
            count += 1
            logger.info("Recovered: %s", original)
        return count
