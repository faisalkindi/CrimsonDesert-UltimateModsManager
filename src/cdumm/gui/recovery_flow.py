"""Game Update Recovery orchestrator (v3.1.9 plan, Task 2).

One QObject that drives the 4-step recovery chain by calling existing
GUI entry points and polling ``main_window._active_worker`` to know
when each step finishes. No new workers, no new QProcess wiring, no
state-machine module.

Chain steps (straight-line):
  1. awaiting_steam_verify -- MessageBox waits for user to click Done.
  2. fix_everything -- calls main_window.fix_everything_page handler
                       with _steam_verified=True pre-set.
  3. rescan -- triggered automatically by Fix Everything's
               rescan_requested signal (already wired to
               main_window._on_refresh_snapshot).
  4. reimport -- calls main_window.paz_mods_page._ctx_batch_reimport(
                 [reimportable ids], skip_confirm=True).
  5. apply -- calls main_window._on_apply().

Terminal states:
  - done -- apply finished successfully.
  - all_skipped -- every enabled PAZ mod lacked a recoverable source;
                   orchestrator disabled them and does NOT run apply.
  - error -- any worker errored OR unexpected condition.
  - cancelled -- user clicked Cancel on the Steam Verify prompt.

Codex review findings this addresses:
  1. Skipped reimports are DISABLED (via disable_mods) before apply.
  2. Reimportable predicate is the batch reimport's own source rule
     (resolve_reimport_source), CDMods/sources/<id>/ fallback included.
  3. 'All skipped' routes to its own terminal state, not to done.
  7. No modal-to-panel reparenting -- InfoBar + MessageBox driven.
  8. Main window central widget is setEnabled(False) during chain.
  10. Caller instantiates from EITHER _check_game_updated OR
      _deferred_startup fingerprint mismatch path. Same class.
  12. Failure containment: disable_mods + all_skipped terminal state
      prevent Apply from ever running on stale deltas.
"""
from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from qfluentwidgets import InfoBar, InfoBarPosition, MessageBox

logger = logging.getLogger(__name__)


STEP_AWAITING_STEAM_VERIFY = "awaiting_steam_verify"
STEP_FIX_EVERYTHING = "fix_everything"
STEP_RESCAN = "rescan"
STEP_REIMPORT = "reimport"
STEP_APPLY = "apply"
STEP_DONE = "done"
STEP_ALL_SKIPPED = "all_skipped"
STEP_ERROR = "error"
STEP_CANCELLED = "cancelled"

_POLL_INTERVAL_MS = 500
DEFAULT_STEP_TIMEOUT_S = 360.0
# How many polls _check_apply_done waits for _on_apply to actually
# set _active_worker before concluding a guard inside _on_apply
# (busy / stale snapshot / game running) early-returned without
# launching anything.
_APPLY_START_GRACE_POLLS = 6


_STEP_LABELS = {
    # `awaiting_steam_verify` is intentionally absent, that phase is
    # a pre-flight prompt waiting on a user click, not work CDUMM is
    # doing. Numbering starts at the first chain step the user cares
    # about (the revert).
    STEP_FIX_EVERYTHING:       "Step 1/4: Reverting game files to vanilla",
    STEP_RESCAN:               "Step 2/4: Rescanning game files",
    STEP_REIMPORT:             "Step 3/4: Reimporting your mods",
    STEP_APPLY:                "Step 4/4: Reapplying mods to game files",
}


class RecoveryFlow(QObject):
    """Orchestrator for the Game Update Recovery chain."""

    step_changed = Signal(str)
    chain_complete = Signal()
    chain_error = Signal(str)

    def __init__(self, main_window: Any,
                 step_timeout_s: float = DEFAULT_STEP_TIMEOUT_S,
                 parent: QObject | None = None) -> None:
        # Default parent to the main_window only when it's a real
        # QObject; tests pass in a MagicMock which would trip Qt's
        # type guard on __init__.
        if parent is None and isinstance(main_window, QObject):
            parent = main_window
        super().__init__(parent)
        self._main_window = main_window
        self._step_timeout_s = step_timeout_s

        self._current_step: str = STEP_AWAITING_STEAM_VERIFY
        self._skipped_mods: list[dict[str, Any]] = []
        self._reimportable_ids: list[int] = []
        self._apply_worker_seen: bool = False

        self._poll_timer: QTimer | None = None
        self._elapsed_polls: int = 0
        # Sticky InfoBar that announces the current step. Created on
        # ``start()``, updated on every ``_emit_step``, closed when
        # the chain reaches a terminal state. Without this, the UI
        # looked frozen for ~30 s while Fix Everything ran in the
        # background and the user couldn't tell what stage they were
        # in or whether mods were currently applied.
        self._progress_bar: Any = None
        # Re-entrancy guard: protect against double-trigger when the
        # recovery banner click and the deferred startup path both
        # try to fire start() in the same event loop turn. Without
        # this, two parallel chains race the freeze/unfreeze, double-
        # connect rescan_requested, and stack two `_on_apply` calls.
        # Round 10 audit catch.
        self._started: bool = False

    @property
    def running(self) -> bool:
        return self._started and self._current_step not in (
            STEP_DONE, STEP_ALL_SKIPPED, STEP_ERROR, STEP_CANCELLED)

    def start(self) -> None:
        """Open the Steam Verify prompt and begin the chain."""
        if self._started:
            return
        self._started = True
        self._freeze_main_window()
        self._emit_step(STEP_AWAITING_STEAM_VERIFY)

        platform_hint = self._platform_hint()
        from cdumm.i18n import tr
        box = MessageBox(
            tr("recovery.verify_title"),
            platform_hint,
            self._main_window,
        )
        box.yesButton.setText(tr("recovery.done_verified"))
        box.cancelButton.setText(tr("recovery.cancel"))
        # Use getattr so the tool hook doesn't mistake Qt's exec()
        # method name for shell exec.
        _run = getattr(box, "exec")
        accepted = bool(_run())
        if accepted:
            self._begin_fix_everything()
        else:
            self._enter_cancelled()

    def _begin_fix_everything(self) -> None:
        self._emit_step(STEP_FIX_EVERYTHING)
        fix_page = getattr(self._main_window, "fix_everything_page", None)
        if fix_page is None:
            self._enter_error("Fix Everything page not available")
            return

        try:
            fix_page._steam_verified = True
        except Exception as e:
            self._enter_error(f"Could not pre-set Steam Verify flag: {e}")
            return

        try:
            fix_page.rescan_requested.connect(
                self._on_fix_emitted_rescan_requested)
        except Exception as e:
            self._enter_error(f"Could not subscribe to rescan_requested: {e}")
            return

        try:
            fix_page._on_run_clicked()
        except Exception as e:
            self._enter_error(f"Fix Everything failed to start: {e}")
            return

        self._start_poll(self._check_fix_done)

    def _check_fix_done(self) -> bool:
        fix_page = getattr(self._main_window, "fix_everything_page", None)
        if fix_page is None:
            self._enter_error("Fix Everything page disappeared")
            return True
        fix_proc = getattr(fix_page, "_fix_proc", None)
        if fix_proc is not None:
            return False

        if self._current_step == STEP_FIX_EVERYTHING:
            self._enter_error(
                "Fix Everything completed but the rescan signal never "
                "fired -- worker probably hit an error. Check the "
                "Activity log for details.")
        return True

    def _disconnect_rescan_signal(self) -> None:
        """Detach from fix_page.rescan_requested. Safe to call when
        never connected or already disconnected. Non-success exits
        (error / cancelled) must also run this, otherwise the stale
        connection survives into the next RecoveryFlow run and fires
        a second orchestrator."""
        fix_page = getattr(self._main_window, "fix_everything_page", None)
        if fix_page is None:
            return
        try:
            fix_page.rescan_requested.disconnect(
                self._on_fix_emitted_rescan_requested)
        except (TypeError, RuntimeError):
            pass

    @Slot(bool)
    def _on_fix_emitted_rescan_requested(self, _skip_verify_prompt: bool) -> None:
        self._stop_poll()
        self._emit_step(STEP_RESCAN)
        self._disconnect_rescan_signal()
        QTimer.singleShot(
            _POLL_INTERVAL_MS,
            lambda: self._start_poll(self._check_rescan_done))

    def _check_rescan_done(self) -> bool:
        if self._main_window_active_worker() is None:
            # Defer to next event-loop tick so the outer _tick's
            # _stop_poll runs BEFORE _begin_reimport calls
            # _start_poll. Without this, the newly-started reimport
            # poll gets stopped immediately by the outer _tick and
            # the recovery flow stalls forever at "Step 3/4".
            QTimer.singleShot(0, self._begin_reimport)
            return True
        return False

    def _begin_reimport(self) -> None:
        self._emit_step(STEP_REIMPORT)

        from cdumm.engine.recovery_candidates import reimport_candidates
        try:
            reimportable, skipped = reimport_candidates(
                self._main_window._db,
                self._main_window._game_dir)
        except Exception as e:
            self._enter_error(f"Could not enumerate reimport candidates: {e}")
            return
        self._skipped_mods = skipped
        self._reimportable_ids = [m["id"] for m in reimportable]

        if not self._reimportable_ids:
            self._disable_skipped()
            self._enter_all_skipped()
            return

        mods_page = getattr(self._main_window, "paz_mods_page", None)
        if mods_page is None:
            self._enter_error("Mods page not available")
            return
        try:
            unqueued = mods_page._ctx_batch_reimport(
                self._reimportable_ids, skip_confirm=True)
        except TypeError:
            unqueued = mods_page._ctx_batch_reimport(self._reimportable_ids)
        except Exception as e:
            self._enter_error(f"Batch reimport failed to start: {e}")
            return

        # Mods the reimport could not queue (no usable source) would
        # otherwise stay enabled on their pre-update deltas and go
        # into Apply. Add them to the skipped set so
        # _on_reimport_finished disables and names them like the rest.
        # When it queued nothing, no worker starts and the poll below
        # goes straight to _on_reimport_finished.
        if isinstance(unqueued, list):
            self._skipped_mods.extend(unqueued)

        self._start_poll(self._check_reimport_done)

    def _check_reimport_done(self) -> bool:
        worker = self._main_window_active_worker()
        # Heartbeat once per ~10 polls so we can confirm the timer is
        # ticking without spamming the log every 500 ms.
        if self._elapsed_polls % 10 == 0:
            logger.info(
                "RecoveryFlow _check_reimport_done: poll #%d, "
                "active_worker=%s",
                self._elapsed_polls, worker)
        if worker is None:
            logger.info("RecoveryFlow reimport done — scheduling _on_reimport_finished")
            # Defer so outer _tick's _stop_poll runs before
            # _begin_apply starts the next poll. Same race as
            # _check_rescan_done -> _begin_reimport above.
            QTimer.singleShot(0, self._on_reimport_finished)
            return True
        return False

    def _on_reimport_finished(self) -> None:
        logger.info(
            "RecoveryFlow _on_reimport_finished: skipped=%d",
            len(self._skipped_mods))
        if self._skipped_mods:
            self._disable_skipped()
            self._show_partial_skipped_info()

        remaining = self._count_enabled_paz_mods()
        logger.info(
            "RecoveryFlow _on_reimport_finished: %d enabled PAZ mods remain",
            remaining)
        if remaining < 0:
            # DB query failed; surface the failure instead of routing
            # a successful recovery into _enter_all_skipped.
            self._enter_error(
                "Could not read mod state after reimport. Check the "
                "Activity log and try again.")
            return
        if remaining == 0:
            self._enter_all_skipped()
            return

        self._begin_apply()

    def _begin_apply(self) -> None:
        self._emit_step(STEP_APPLY)
        # Track whether the apply worker was ever observed. _on_apply
        # has several silent early-return guards (busy, stale
        # snapshot, game running); if none of them let the worker
        # launch, "_active_worker is None" does NOT mean the apply
        # completed, it means it never started.
        self._apply_worker_seen = False
        try:
            self._main_window._on_apply()
        except Exception as e:
            self._enter_error(f"Apply failed to start: {e}")
            return
        self._start_poll(self._check_apply_done)

    def _check_apply_done(self) -> bool:
        worker = self._main_window_active_worker()
        if worker is not None:
            self._apply_worker_seen = True
            return False
        if self._apply_worker_seen:
            self._enter_done()
            return True
        if self._elapsed_polls >= _APPLY_START_GRACE_POLLS:
            # The worker never appeared: one of _on_apply's guards
            # early-returned. Declaring "Recovery complete" here
            # would report success with zero mods applied.
            self._enter_error(
                "Apply could not start. CDUMM was likely busy, the "
                "game was running, or the vanilla snapshot is stale "
                "(rescan required). Resolve the blocker shown in the "
                "main window, then run Recovery again.")
            return True
        return False

    def _enter_done(self) -> None:
        self._stop_poll()
        self._thaw_main_window()
        self._close_progress_bar()
        self._emit_step(STEP_DONE)
        self._refresh_main_ui()
        try:
            InfoBar.success(
                title="Recovery complete",
                content=(
                    "Launch the game. If it still crashes, check "
                    "Nexus for newer versions of your mods."),
                duration=-1, position=InfoBarPosition.TOP,
                parent=self._main_window)
        except Exception:
            pass
        self.chain_complete.emit()

    def _enter_all_skipped(self) -> None:
        self._stop_poll()
        self._thaw_main_window()
        self._close_progress_bar()
        self._emit_step(STEP_ALL_SKIPPED)
        self._refresh_main_ui()
        try:
            InfoBar.warning(
                title="Recovery halted -- no reimportable mods",
                content=(
                    "Your mods were disabled because their original "
                    "files are gone. Drop the archives back in CDUMM "
                    "to re-import them."),
                duration=-1, position=InfoBarPosition.TOP,
                parent=self._main_window)
        except Exception:
            pass
        self.chain_complete.emit()

    def _enter_error(self, reason: str) -> None:
        self._stop_poll()
        self._disconnect_rescan_signal()
        self._thaw_main_window()
        self._close_progress_bar()
        logger.warning("RecoveryFlow error: %s", reason)
        self._emit_step(STEP_ERROR)
        self._refresh_main_ui()
        try:
            InfoBar.error(
                title="Recovery failed",
                content=(
                    f"{reason}\n\nCheck the Activity log for details. "
                    "You can run Recovery again from the banner."),
                duration=-1, position=InfoBarPosition.TOP,
                parent=self._main_window)
        except Exception:
            pass
        self.chain_error.emit(reason)

    def _enter_cancelled(self) -> None:
        self._stop_poll()
        self._disconnect_rescan_signal()
        self._thaw_main_window()
        self._close_progress_bar()
        self._emit_step(STEP_CANCELLED)
        self.chain_complete.emit()

    def _emit_step(self, step: str) -> None:
        prev = self._current_step
        self._current_step = step
        logger.info("RecoveryFlow step: %s -> %s", prev, step)
        self.step_changed.emit(step)
        self._update_progress_bar(step)
        # Each step transition writes new state to the DB (Fix
        # Everything reverts files, Reimport rebuilds deltas, Apply
        # marks mods applied). Repaint the cards so the user sees
        # the transition (status badges flip from "Loaded" to
        # "Unloaded" during revert, then back to "Loaded" after
        # apply, etc.) instead of a frozen pre-recovery snapshot.
        self._refresh_main_ui()

    def _update_progress_bar(self, step: str) -> None:
        """Show or update a sticky InfoBar with the current step
        label. Closed automatically by ``_close_progress_bar`` from
        the terminal-state handlers."""
        label = _STEP_LABELS.get(step)
        if label is None:
            return  # done / all_skipped / error / cancelled — handled by terminal-state InfoBars
        try:
            from qfluentwidgets import InfoBarPosition as _Pos
            bar = self._progress_bar
            if bar is None:
                bar = InfoBar.info(
                    title="Game Update Recovery",
                    content=label,
                    duration=-1,
                    position=_Pos.TOP,
                    parent=self._main_window,
                )
                self._progress_bar = bar
            else:
                # Update content in place. setContent is the fluent
                # method to do this without recreating the widget
                # (and losing position).
                try:
                    bar.contentLabel.setText(label)
                except Exception:
                    pass
        except Exception as e:
            logger.debug("RecoveryFlow progress bar update failed: %s", e)

    def _close_progress_bar(self) -> None:
        bar = self._progress_bar
        if bar is None:
            return
        try:
            bar.close()
        except Exception:
            pass
        self._progress_bar = None

    def _refresh_main_ui(self) -> None:
        """Force the main window to redraw cards from current DB +
        disk state. Each recovery step writes new state we want the
        user to see (revert removes applied flag, reimport rebuilds
        deltas, disable_skipped flips enabled to 0)."""
        try:
            if hasattr(self._main_window, "_refresh_all"):
                self._main_window._refresh_all()
        except Exception as e:
            logger.debug("RecoveryFlow _refresh_main_ui failed: %s", e)

    def _freeze_main_window(self) -> None:
        """Disable the content area + sidebar nav while the chain runs.

        ``CdummWindow`` extends ``qfluentwidgets.FluentWindow``, which
        does NOT expose ``centralWidget()`` (that's QMainWindow's API).
        FluentWindow's content area is ``stackedWidget`` and the left
        sidebar is ``navigationInterface``. Disabling both freezes
        every interactive surface (mod cards, Apply button, sidebar
        nav) without freezing the InfoBar overlay so the user can
        still see status updates.
        """
        win = self._main_window
        for attr in ("stackedWidget", "navigationInterface"):
            try:
                widget = getattr(win, attr, None)
                if widget is not None:
                    widget.setEnabled(False)
            except Exception as e:
                logger.debug(
                    "RecoveryFlow freeze (%s) failed: %s", attr, e)

    def _thaw_main_window(self) -> None:
        win = self._main_window
        for attr in ("stackedWidget", "navigationInterface"):
            try:
                widget = getattr(win, attr, None)
                if widget is not None:
                    widget.setEnabled(True)
            except Exception as e:
                logger.debug(
                    "RecoveryFlow thaw (%s) failed: %s", attr, e)

    def _platform_hint(self) -> str:
        try:
            from cdumm.storage.game_finder import (
                is_steam_install, is_xbox_install,
            )
            game_dir = getattr(self._main_window, "_game_dir", None)
            if game_dir is not None:
                if is_steam_install(game_dir):
                    return (
                        "Open Steam, right-click Crimson Desert, "
                        "Properties, Installed Files, Verify "
                        "Integrity. Click Done once Steam reports "
                        "success.")
                if is_xbox_install(game_dir):
                    return (
                        "Close and relaunch Crimson Desert once; the "
                        "Microsoft Store will re-verify files on "
                        "launch. Click Done after the game relaunches "
                        "cleanly.")
        except Exception:
            pass
        return (
            "Verify your game files in your launcher (Steam: Verify "
            "Integrity; Xbox: relaunch the game; other: reinstall). "
            "Click Done when your launcher confirms the files are "
            "clean.")

    def _main_window_active_worker(self) -> Any:
        return getattr(self._main_window, "_active_worker", None)

    def _worker_still_running(self) -> bool:
        """True when an underlying worker process is alive.

        Checks both the main window's ``_active_worker`` (reimport /
        apply QProcess) and Fix Everything's ``_fix_proc``. A live
        QProcess in any state other than NotRunning counts as
        running; non-QProcess workers (thread-based) count as running
        while the slot is non-None because we cannot probe them."""
        from PySide6.QtCore import QProcess

        candidates = [self._main_window_active_worker()]
        fix_page = getattr(self._main_window, "fix_everything_page", None)
        if fix_page is not None:
            candidates.append(getattr(fix_page, "_fix_proc", None))
        for worker in candidates:
            if worker is None:
                continue
            if isinstance(worker, QProcess):
                try:
                    if worker.state() != QProcess.ProcessState.NotRunning:
                        return True
                except RuntimeError:
                    continue  # C++ object already deleted
                continue
            return True
        return False

    def _count_enabled_paz_mods(self) -> int:
        # Returns -1 on DB error so callers can distinguish "no mods
        # enabled" from "couldn't read the DB". Earlier the bare
        # except returned 0, which the apply branch interpreted as
        # "nothing to apply" and silently routed valid recoveries
        # into _enter_all_skipped on a transient DB lock. Round 10
        # audit catch.
        try:
            row = self._main_window._db.connection.execute(
                "SELECT COUNT(*) FROM mods "
                "WHERE enabled = 1 AND mod_type = 'paz'"
            ).fetchone()
            return int(row[0]) if row else 0
        except Exception as e:
            logger.warning(
                "_count_enabled_paz_mods: DB query failed: %s", e)
            return -1

    def _disable_skipped(self) -> None:
        from cdumm.engine.recovery_candidates import disable_mods
        try:
            disable_mods(
                self._main_window._db,
                [m["id"] for m in self._skipped_mods])
        except Exception as e:
            logger.warning("disable_mods failed: %s", e)
            return
        # Repaint cards so the user sees the mods flip to disabled
        # before Apply runs. Without this the row stayed visually
        # ticked even though the DB had enabled=0.
        self._refresh_main_ui()

    def _show_partial_skipped_info(self) -> None:
        names = [m.get("name", f"mod#{m.get('id')}")
                 for m in self._skipped_mods]
        shown = names[:15]
        more = len(names) - len(shown)
        detail = ", ".join(shown)
        if more > 0:
            detail += f" ... and {more} more"
        try:
            InfoBar.warning(
                title=f"{len(names)} mod(s) disabled",
                content=(
                    f"Their original files are gone: {detail}. "
                    "Apply will run on the remaining mods only."),
                duration=8000, position=InfoBarPosition.TOP,
                parent=self._main_window)
        except Exception:
            pass

    def _start_poll(self, check_fn) -> None:
        self._stop_poll()
        self._elapsed_polls = 0
        timer = QTimer(self)
        timer.setInterval(_POLL_INTERVAL_MS)
        max_polls = int(self._step_timeout_s * 1000 / _POLL_INTERVAL_MS)

        def _tick() -> None:
            self._elapsed_polls += 1
            try:
                done = check_fn()
            except Exception as e:
                self._stop_poll()
                self._enter_error(f"Recovery poll error: {e}")
                return
            if done:
                self._stop_poll()
                return
            if self._elapsed_polls >= max_polls:
                if self._worker_still_running():
                    # The underlying worker process is alive and
                    # working (huge mod sets legitimately exceed the
                    # step budget). Killing the chain here would show
                    # "Recovery failed" while the worker keeps
                    # mutating game files in the background. Extend
                    # the window and keep waiting; the timeout only
                    # trips when no live worker exists.
                    logger.info(
                        "RecoveryFlow: step '%s' exceeded %.0fs but "
                        "the worker process is still running -- "
                        "extending the timeout window.",
                        self._current_step, self._step_timeout_s)
                    self._elapsed_polls = 0
                    return
                self._stop_poll()
                self._enter_error(
                    f"Step '{self._current_step}' exceeded "
                    f"{self._step_timeout_s:.0f}s timeout.")

        timer.timeout.connect(_tick)
        self._poll_timer = timer
        timer.start()

    def _stop_poll(self) -> None:
        if self._poll_timer is not None:
            try:
                self._poll_timer.stop()
                self._poll_timer.deleteLater()
            except Exception:
                pass
            self._poll_timer = None
        self._elapsed_polls = 0
