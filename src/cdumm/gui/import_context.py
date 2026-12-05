"""Per-launch snapshot of the window's import-context fields.

mods_page.py stages fields like `_update_priority`, `_configurable_source`
on the main window before calling `_launch_import_worker(path)`. On
completion, `_on_finished` reads those same fields to persist their
values into the DB (priority restore, configurable flag, etc.).

Between launch and finished, the fields are stored on the shared
window instance. If the user triggers another swap before the first
proc completes, the new values would overwrite the first proc's
state, and the first proc's handler would persist the wrong values.

Snapshotting at launch + clearing the window-side slots lets each
launch ride with its own context on the QProcess instance.

`update_replaces_mid` is the row the launching drop's own "Update Mod?"
prompt parked (None without a prompt). `_import_with_prechecks` sets it
just before the launch, so `_on_finished` moves only that row's update
status to the new row, never a row an earlier drop left parked.
"""
from __future__ import annotations

IMPORT_CONTEXT_KEYS: tuple[str, ...] = (
    "update_priority",
    "update_enabled",
    "update_group_id",
    "configurable_source",
    "configurable_labels",
    "variant_leaf_rel",
    "original_drop_path",
    "update_replaces_mid",
)


def snapshot_and_clear_import_context(win) -> dict:
    """Read the import-context fields off `win`, reset them, return the snapshot.

    Reads are via getattr with a None default so missing attributes
    don't raise. Clears EVERY field including `_original_drop_path`
    so a later launch can't read a stale value while the first proc
    is still in flight. Callers that need the original drop path
    after _on_finished runs must read it from the proc-attached
    context dict (ctx['original_drop_path']), not self.
    """
    ctx = {k: getattr(win, f"_{k}", None) for k in IMPORT_CONTEXT_KEYS}
    win._update_priority = None
    win._update_enabled = None
    win._update_group_id = None
    win._configurable_source = None
    win._configurable_labels = None
    win._variant_leaf_rel = None
    win._original_drop_path = None
    win._update_replaces_mid = None
    return ctx
