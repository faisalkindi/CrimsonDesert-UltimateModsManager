"""The JSON file a mod card keeps, read by Apply."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["load_mod_json"]


def _odd(doc: Any) -> str | None:
    """Why ``doc`` is no mod, or None."""
    if not isinstance(doc, dict):
        return "it isn't a JSON object"
    patches = doc.get("patches") or []
    if not isinstance(patches, list):
        return "its patches aren't a list"
    for n, p in enumerate(patches):
        changes = (p.get("changes") or []) if isinstance(p, dict) else None
        if not isinstance(changes, list) or not all(
                isinstance(c, dict) for c in changes):
            return f"patch #{n} isn't one"
        if not isinstance(p.get("game_file") or "", str):
            return f"patch #{n} names no file"
    return None


def load_mod_json(path: str | Path) -> dict:
    """The document of a mod's stored JSON file, with ``patches`` a list of
    objects, each with a text or nothing as ``game_file`` and a list of
    objects as ``changes``.

    Raises ``OSError`` when it can't be opened and ``ValueError`` for
    everything else, also a file that is JSON but no mod: one damaged card
    must not stop the Apply for every other mod.
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except RecursionError:
        raise ValueError("it is nested too deeply") from None
    why = _odd(doc)
    if why is not None:
        raise ValueError(why)
    return {**doc, "patches": [{**p, "changes": p.get("changes") or []}
                               for p in doc.get("patches") or []]}
