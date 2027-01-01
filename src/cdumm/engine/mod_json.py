"""A mod's JSON file: what the import and Apply both take for one."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

__all__ = ["NotAMod", "load_mod_json", "on_screen", "plain_details",
           "plain_text",
           "stored_name", "switches", "tidied", "usable_mod", "why_no_mod"]


class NotAMod(ValueError):
    """A JSON file CDUMM can't use as a mod; says why, for the player.
    ``why`` is the reason alone."""

    def __init__(self, name: str, why: str) -> None:
        super().__init__(f"{name} can't be used as a mod: {why}. "
                         f"Its author has to correct the file.")
        self.why = why


def plain_text(value: Any) -> str | None:
    """``value`` as text the database and the screen can take, or None when
    it is neither text nor a number. Half of an emoji becomes a question
    mark."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return str(value)
        except ValueError:              # thousands of digits
            return None
    if not isinstance(value, str):
        return None
    return value.encode("utf-16", "surrogatepass").decode(
        "utf-16", "replace").replace("\0", "")


#: What a mod says about itself, all of it text
_DETAILS = ("name", "title", "id", "author", "version", "description")


def plain_details(info: Any) -> dict:
    """The details a mod's author wrote, those above as ``plain_text``;
    one that isn't text is left out."""
    if not isinstance(info, dict):
        return {}
    out = dict(info)
    for key in _DETAILS:
        if key in out:
            text = plain_text(out[key])
            if text is None:
                del out[key]
            else:
                out[key] = text
    return out


#: Names Windows keeps for devices, whatever follows the first dot
_DEVICE = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)\s*(\.|$)", re.IGNORECASE)

#: As long as the part of a file's name that comes from the title may be
_LONGEST = 100


def stored_name(title: str) -> str:
    """The name, without ``.json``, of the file a mod called ``title`` is
    kept in. Titles that need other characters get a mark of their own, so
    ``Foo:Bar`` and ``Foo?Bar`` don't share a file."""
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip()
    if _DEVICE.match(safe):
        safe = f"_{safe}"
    safe = safe[:_LONGEST].strip() or "mod"
    if safe == title:
        return safe
    mark = hashlib.sha1(title.encode("utf-8", "replace")).hexdigest()[:8]
    return f"{safe}_{mark}"


def why_no_mod(doc: Any) -> str | None:
    """Why ``doc`` is no mod, or None."""
    if not isinstance(doc, dict):
        return "it isn't a JSON object"
    patches = doc.get("patches") or []
    if not isinstance(patches, list):
        return "its patches aren't a list"
    for n, p in enumerate(patches, 1):
        changes = (p.get("changes") or []) if isinstance(p, dict) else None
        if not isinstance(changes, list) or not all(
                isinstance(c, dict) for c in changes):
            return f"patch number {n} in it isn't written as one"
        if not isinstance(p.get("game_file") or "", str):
            return f"patch number {n} in it doesn't name its game file"
        if not isinstance(p.get("signature") or "", str):
            return f"the signature of patch number {n} in it isn't text"
    return None


def _labelled(part: dict) -> dict:
    """A patch or change, what the screen shows of it text or not there."""
    texts = {k: plain_text(part[k]) for k in ("label", "description")
             if k in part}
    if all(t is not None and t == part[k] for k, t in texts.items()):
        return part
    return {k: v for k, v in {**part, **texts}.items()
            if k not in texts or v is not None}


def _change(change: dict) -> dict:
    """``change``, its bytes text. What an author wrote instead (a list, a
    number, null) is no hex, and stays to be told as that."""
    odd = {k: f"not text: {str(change[k])[:40]}"
           for k in ("original", "patched", "bytes")
           if k in change and not isinstance(change[k], str)}
    change = _labelled(change)
    return {**change, **odd} if odd else change


def tidied(doc: dict) -> dict:
    """``doc``, a mod by ``why_no_mod``, with every patch it has in its
    place, each with a list of changes, and all text as text."""
    return {**doc, "patches": [
        {**_labelled(p),
         "changes": [_change(c) for c in p.get("changes") or []]}
        for p in doc.get("patches") or []]}


def on_screen(doc: Any) -> dict:
    """``doc`` for a screen that lists its changes: ``tidied``, its details
    text too. One that is no mod has none to list."""
    if why_no_mod(doc) is None:
        return plain_details(tidied(doc))
    return {**plain_details(doc), "patches": []}


def switches(doc: dict) -> list[tuple[int, dict, int, dict]]:
    """The changes of ``doc`` (``on_screen``) that a player can switch off,
    in the order Apply counts them: patch number, patch, change number and
    change. A patch that names no file has none."""
    return [(i, p, k, c) for i, p in enumerate(doc["patches"])
            if p.get("game_file") for k, c in enumerate(p["changes"])]


def usable_mod(doc: Any) -> dict:
    """A byte patch mod as the import takes it: ``load_mod_json``'s document
    with the patches that change something. Raises ``NotAMod``."""
    path = doc.get("_json_path") if isinstance(doc, dict) else None
    name = Path(path).name if path else "This JSON file"
    why = why_no_mod(doc)
    if why is None:
        nameless = any(not p.get("game_file") for p in doc["patches"] or ())
        doc = tidied(doc)
        doc["patches"] = [p for p in doc["patches"]
                          if p.get("game_file") and p["changes"]]
        if not doc["patches"]:
            why = ("a part of it doesn't name its game file" if nameless
                   else "it changes nothing in any game file")
    if why is not None:
        raise NotAMod(name, why)
    return doc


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
    why = why_no_mod(doc)
    if why is not None:
        raise ValueError(why)
    return tidied(doc)
