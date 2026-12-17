"""Steam language detection + localisation-group mapping.

Ports JMM V9.9.1's ``STEAM_LANG_TO_GROUP`` / ``GROUP_TO_PALOC_SUFFIX`` tables
plus ``DetectSteamLanguage``. Lets a PAZ-replacement mod that ships localised
assets target the user's actual Steam language by redirecting its group dir
and rewriting the ``localizationstring_<suffix>.paloc`` filename inside the
mod's PAMT (see ``paz_parse.rewrite_pamt_localization_filename``).
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

STEAM_APP_ID = "3321460"

# Steam language → Crimson Desert group directory.
STEAM_LANG_TO_GROUP: dict[str, str] = {
    "korean":    "0019",
    "english":   "0020",
    "japanese":  "0021",
    "russian":   "0022",
    "turkish":   "0023",
    "spanish":   "0024",
    "latam":     "0025",
    "french":    "0026",
    "german":    "0027",
    "italian":   "0028",
    "polish":    "0029",
    "brazilian": "0030",
    "tchinese":  "0031",
    "schinese":  "0032",
    "arabic":    "0033",   # new in game 2.07
}

# Group → .paloc suffix embedded in the PAMT.
GROUP_TO_PALOC_SUFFIX: dict[str, str] = {
    "0019": "kor",
    "0020": "eng",
    "0021": "jpn",
    "0022": "rus",
    "0023": "tur",
    "0024": "spa-es",
    "0025": "spa-mx",
    "0026": "fre",
    "0027": "ger",
    "0028": "ita",
    "0029": "pol",
    "0030": "por-br",
    "0031": "zho-tw",
    "0032": "zho-cn",
    "0033": "ara",
}

LOCALIZATION_GROUPS: frozenset[str] = frozenset(GROUP_TO_PALOC_SUFFIX.keys())


def detect_steam_language(game_dir: Path) -> str | None:
    """Read the Crimson Desert appmanifest for the active Steam language.

    Mirrors JMM ``DetectSteamLanguage`` — looks at
    ``<steamapps>/appmanifest_3321460.acf``. Steam keeps these in the
    library's ``steamapps`` folder: two levels above the game install on
    Windows/Linux (JMM's ``<game_dir>/../..``), further up on native macOS
    (see ``steamapps_dir_for``). Returns the language token (e.g.
    ``"english"``, ``"korean"``) or ``None`` if the manifest can't be
    parsed.
    """
    from cdumm.storage.game_finder import steamapps_dir_for
    manifest = steamapps_dir_for(game_dir) / f"appmanifest_{STEAM_APP_ID}.acf"
    if not manifest.exists():
        return None
    try:
        for raw in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line.lower().startswith('"language"'):
                continue
            parts = [p for p in line.split('"') if p]
            if len(parts) >= 2:
                return parts[-1]
    except OSError as e:
        logger.debug("Steam language detection failed: %s", e)
    return None


def lang_to_group(language: str | None) -> str | None:
    """Resolve ``detect_steam_language`` output to a group dir (or None)."""
    if not language:
        return None
    return STEAM_LANG_TO_GROUP.get(language.lower())


def rewrite_localization_pamt_for_language(
    pamt_bytes: bytes, source_group: str, target_group: str,
) -> bytes | None:
    """Rewrite a single-file localisation PAMT so its embedded ``.paloc``
    filename uses ``target_group``'s suffix instead of ``source_group``'s.

    Returns the rewritten bytes or None if the rewrite isn't applicable
    (non-localisation group, unchanged target, or pattern not found).
    """
    if source_group == target_group:
        return None
    from_suffix = GROUP_TO_PALOC_SUFFIX.get(source_group)
    to_suffix = GROUP_TO_PALOC_SUFFIX.get(target_group)
    if not from_suffix or not to_suffix:
        return None
    from cdumm.archive.paz_parse import rewrite_pamt_localization_filename
    return rewrite_pamt_localization_filename(
        pamt_bytes, from_suffix, to_suffix)


# ── game 2.07 string tables (runtime plugin route) ───────────────────────
#
# From game 2.07 each language group holds 45 string tables at
# ``gamedata/stringtable/binary__/<lang>/<name>.paloc``, where ``<lang>`` is
# exactly the group's GROUP_TO_PALOC_SUFFIX value (measured on 2.07.03: 0019
# kor ... 0032 zho-cn, 0033 ara). The runtime plugin serves files by that
# full path, so a translation built on the English tables only shows for a
# player whose game loads ``.../eng/``. Moving the entry to the player's own
# language folder is the runtime equivalent of JMM's group redirect, and
# needs no PAMT rewrite.

STRINGTABLE_PREFIX = "gamedata/stringtable/binary__/"

_SUFFIX_TO_GROUP = {v: k for k, v in GROUP_TO_PALOC_SUFFIX.items()}


def stringtable_path(lang: str, name: str) -> str:
    """``gamedata/stringtable/binary__/<lang>/<name>``."""
    return f"{STRINGTABLE_PREFIX}{lang}/{name}"


def paloc_entry_language(meta: dict) -> tuple[str, str] | None:
    """``(lang, file_name)`` for an overlay entry that is a base-game string
    table, else ``None``. Reads the full path when it has one, otherwise the
    localisation group the entry came from (a flat ``gamedata/item.paloc``
    in ``0020`` is English)."""
    path = str(meta.get("full_path") or meta.get("entry_path") or "")
    norm = path.replace("\\", "/").lower().lstrip("/")
    if not norm.endswith(".paloc"):
        return None
    pamt_dir = str(meta.get("pamt_dir") or "").strip("/\\").replace("\\", "/")
    if pamt_dir.lower().startswith("dlc/") or "/dlc/" in pamt_dir.lower():
        return None
    name = norm.rsplit("/", 1)[-1]
    if norm.startswith(STRINGTABLE_PREFIX):
        parts = norm[len(STRINGTABLE_PREFIX):].split("/")
        if len(parts) == 2:
            return parts[0], name
        return None
    lang = GROUP_TO_PALOC_SUFFIX.get(pamt_dir)
    return (lang, name) if lang else None


def retarget_paloc_entries(
    entries: list[tuple[bytes, dict]], user_group: str | None,
) -> tuple[list[tuple[bytes, dict]], list[str]]:
    """Serve translated string tables under the player's own language.

    For each table name (``item.paloc`` ...) that no entry targets in the
    player's language, the entry built for another language moves to
    ``.../<player lang>/<name>`` in the player's group. English is preferred
    when a mod ships several languages, then the lowest group. A table the
    player's language already gets from a mod keeps that entry.

    Entries marked ``paloc_string_patch`` (a ``.cdmod`` string patch, built
    from one language's vanilla text) are never moved: moving them would
    show that language's text. A note says so when one was built for a
    language other than the player's.

    Returns ``(entries, notes)``; the input list is not modified.
    """
    notes: list[str] = []
    user_lang = GROUP_TO_PALOC_SUFFIX.get(user_group or "")
    tagged = [(i, paloc_entry_language(m)) for i, (_b, m) in enumerate(entries)]
    tagged = [(i, t) for i, t in tagged if t is not None]
    if not tagged:
        return entries, notes
    if user_lang is None:
        notes.append(
            "CDUMM couldn't tell which language your game uses, so "
            "translated string tables are served only for the language "
            "they were made for")
        return entries, notes

    out = list(entries)
    native = {name for i, (lang, name) in tagged if lang == user_lang}
    foreign: dict[str, dict[str, list[int]]] = {}
    for i, (lang, name) in tagged:
        meta = entries[i][1]
        if lang == user_lang:
            continue
        if meta.get("paloc_string_patch"):
            notes.append(
                f"{name}: the string patch from "
                f"{meta.get('mod_name') or 'a mod'} was made for the {lang} "
                f"text and your game uses {user_lang}; re-import it to "
                f"patch your language")
            continue
        if name in native:
            continue
        foreign.setdefault(name, {}).setdefault(lang, []).append(i)

    for name, by_lang in sorted(foreign.items()):
        if "eng" in by_lang:
            src = "eng"
        else:
            src = min(by_lang, key=lambda lg: _SUFFIX_TO_GROUP.get(lg, "9999"))
        new_path = stringtable_path(user_lang, name)
        for i in by_lang[src]:
            body, meta = out[i]
            moved = dict(meta)
            moved["pamt_dir"] = user_group
            moved["entry_path"] = new_path
            moved["full_path"] = new_path
            moved["paloc_retargeted_from"] = src
            out[i] = (body, moved)
        logger.info(
            "language: serving the %s %s as %s (player language %s)",
            src, name, new_path, user_lang)
    if foreign:
        notes.append(
            f"{len(foreign)} translated string table(s) made for another "
            f"language are served as your game's {user_lang} text")
    return out, notes
