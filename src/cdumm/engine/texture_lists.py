"""Mod changes to the game's texture lists (``ui/xml/texture/*.xml``).

A texture list gives a name to each picture the game's UI shows: one
``<Texture Name= Filename= Type= GetRect=/>`` per line and no root element
(a few lists also hold ``<Animation>`` blocks). A mod ships one in three
ways, and served as they are, all three go wrong:

* a file named like the game's list that holds only the mod's own entries.
  Served in place of the game's, every other icon in the game is gone;
* ``<list>__<suffix>.xml``, "add these to ``<list>.xml``", often inside a
  made-up root element. The game has no such file and never reads it;
* a copy of the whole list, usually from an older game build, which takes
  away what the game added since.

So a list a mod ships is never served. Its entries go into the game's own
list, by name:

* What a mod changes is what differs from the game's current list. An entry
  the mod only copied changes nothing, so a whole list made for another build
  carries no weight against another mod's real change.
* Where the mod's values differ, the mod's win. A whole list doesn't say
  which build it was made from, so an edit can't be told from an old value;
  but the values can be all there is to such a mod: one that swaps the
  button icons ships no picture, only the game's names pointed at other
  places of the game's own picture. The price is that an old value the mod
  never meant to set wins too. Two things keep that small: an attribute the
  mod doesn't write keeps the game's value (``Platform`` came with a later
  build), and an entry that names a texture found neither in the game nor
  among the served files keeps the game's. A new entry stays in even then:
  the game's own lists name over a thousand textures it doesn't have.
* Names are compared without case: the game's own tables spell several
  hundred icon names in another case than its lists do.
* Mods are applied from the lowest priority to the highest, each mod's files
  before its ``.xml.patch`` and ``.xml.merge`` files.

Everything that isn't changed keeps the game's bytes: a changed value is
replaced inside the game's own line, new entries go on lines of their own at
the end.

One file in that folder isn't a list: ``cursor.xml`` holds ``<Cursor>`` lines
only. It is replaced and patched like any other file.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from lxml import etree

from cdumm.engine import xml_patch_handler as xph

logger = logging.getLogger(__name__)

LIST_DIR = "ui/xml/texture/"

_ENTRY_TAGS = ("texture", "animation")
_QUOTED = r'"[^"]*"|\'[^\']*\''
_NODE = re.compile(
    r"<!--.*?-->|<\?.*?\?>|<![^>]*>"
    rf"|<(?P<tag>[A-Za-z_][\w:.-]*)(?P<attrs>(?:[^<>\"']|{_QUOTED})*?)"
    r"(?:/>|>(?P<inner>.*?)</(?:(?P=tag)\s*)?>)", re.DOTALL)
_ATTR = re.compile(rf"([\w:.-]+)(\s*=\s*)({_QUOTED})")
_COMMENTED = re.compile(r"<!--.*?<(?:texture|animation)\s",
                        re.DOTALL | re.IGNORECASE)
_XML_NOISE = re.compile(r"\s*(?:<\?xml.*?\?>|<!DOCTYPE[^>]*>)", re.DOTALL)

Key = tuple[str, str]


class BadList(ValueError):
    """A mod's list file that can't be read; the message says why."""


@dataclass
class Entry:
    """One element of a list. ``attrs`` maps the lower-case name of an
    attribute to its name and value as written."""
    raw: str
    tag: str
    attrs: dict[str, tuple[str, str]]
    inner: tuple | None

    @property
    def key(self) -> Key:
        return self.tag.lower(), self.name.lower()

    @property
    def name(self) -> str:
        return self.value("name").strip()

    def value(self, attr: str) -> str:
        return self.attrs.get(attr, ("", ""))[1]

    @property
    def meaning(self) -> tuple:
        """What the entry says, whatever its spacing."""
        return (tuple(sorted((k, _norm(k, v)) for k, (_n, v)
                             in self.attrs.items() if k != "name")),
                self.inner)


def _norm(attr: str, value: str) -> str:
    if attr == "filename":
        return texture_path(value)
    if attr in ("getrect", "size"):
        return "".join(value.split())
    return value.strip()


def texture_path(filename: str) -> str:
    """The game path a ``Filename`` names: the lists mix ``UI/texture`` and
    ``ui/texture``, the archives are lower case."""
    return filename.strip().replace("\\", "/").lower()


def _attrs(text: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for name, _eq, quoted in _ATTR.findall(text):
        out.setdefault(name.lower(), (name, html.unescape(quoted[1:-1])))
    return out


def _entry(m: re.Match) -> Entry:
    inner = m.group("inner")
    kids = None
    if inner is not None and inner.strip():
        kids = tuple(
            (k.group("tag").lower(),
             tuple((a, v[1].strip()) for a, v
                   in _attrs(k.group("attrs")).items()))
            for k in _NODE.finditer(inner) if k.group("tag"))
    return Entry(m.group(0), m.group("tag"), _attrs(m.group("attrs")), kids)


class ListText:
    """A texture list as text and entries; joined, the same text again."""

    def __init__(self, text: str) -> None:
        self.parts: list[str | Entry] = []
        at = 0
        for m in _NODE.finditer(text):
            if m.start() > at:
                self.parts.append(text[at:m.start()])
            at = m.end()
            self.parts.append(_entry(m) if m.group("tag") else m.group(0))
        self.parts.append(text[at:])
        self.eol = "\n" if "\n" in text and "\r\n" not in text else "\r\n"
        self.by_key: dict[Key, list[int]] = {}
        for i, p in enumerate(self.parts):
            if isinstance(p, Entry) and p.name:
                self.by_key.setdefault(p.key, []).append(i)

    def entries(self, key: Key) -> list[Entry]:
        return [self.parts[i] for i in self.by_key.get(key, ())]

    def text(self) -> str:
        return "".join(p if isinstance(p, str) else p.raw for p in self.parts)

    def append(self, entries: list[Entry]) -> None:
        if not entries:
            return
        last = next((p for p in reversed(self.parts) if p), "")
        open_line = bool(last) and not (
            isinstance(last, str) and last.endswith("\n"))
        for e in entries:
            if open_line:
                self.parts.append(self.eol)
            self.by_key.setdefault(e.key, []).append(len(self.parts))
            self.parts.append(e)
            if not open_line:
                self.parts.append(self.eol)

    @property
    def is_list(self) -> bool:
        """Whether this is a texture list. Three of the game's have all of
        their entries in comments."""
        tags = {p.tag.lower() for p in self.parts if isinstance(p, Entry)}
        if tags:
            return not tags.isdisjoint(_ENTRY_TAGS)
        return any(_COMMENTED.match(p) for p in self.parts)

    def meaning(self, key: Key) -> tuple | None:
        return tuple(e.meaning for e in self.entries(key)) or None


def _quote(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _render(e: Entry, eol: str) -> str:
    """A new entry on one line, spelled the way the game's lists are."""
    def tag(name: str, attrs) -> str:
        return f"<{name}" + "".join(
            f' {n}="{_quote(v.strip())}"' for n, v in attrs)

    attrs = [(n, v.replace("\\", "/") if k == "filename" else v)
             for k, (n, v) in e.attrs.items() if not k.startswith("__")]
    if e.inner is None:
        return tag(e.tag, attrs) + "/>"
    kids = [tag(m.group("tag"), _attrs(m.group("attrs")).values()) + "/>"
            for m in _NODE.finditer(e.raw[e.raw.index(">") + 1:])
            if m.group("tag")]
    return (tag(e.tag, attrs) + ">" + eol
            + "".join(f"    {k}{eol}" for k in kids) + f"</{e.tag}>")


def _with_values(raw: str, attrs: dict[str, tuple[str, str]]) -> str:
    """``raw`` with these attribute values, its other bytes as they are."""
    m = _NODE.fullmatch(raw)
    start, end = m.span("attrs")
    left = dict(attrs)

    def put(a: re.Match) -> str:
        new = left.pop(a.group(1).lower(), None)
        if new is None:
            return a.group(0)
        return f'{a.group(1)}{a.group(2)}"{_quote(new[1].strip())}"'

    body = _ATTR.sub(put, raw[start:end])
    if left:
        kept = body.rstrip()
        body = (kept + "".join(f' {n}="{_quote(v.strip())}"'
                               for n, v in left.values()) + body[len(kept):])
    return raw[:start] + body + raw[end:]


def _as_entry(raw: str) -> Entry:
    return _entry(_NODE.fullmatch(raw))


# ── reading what a mod ships ─────────────────────────────────────────

def _is_entry(el) -> bool:
    return isinstance(el.tag, str) and el.tag.lower() in _ENTRY_TAGS


def read_mod_list(data: bytes) -> list[Entry]:
    """The entries of a mod's list file, out of any made-up root element.

    Raises :class:`BadList` when the file isn't well-formed or holds no
    entry.
    """
    # Imports used to put the game's UTF-8 BOM in front of a UTF-16 file.
    data = re.sub(rb"\A\xef\xbb\xbf(?=\xff\xfe|\xfe\xff)", b"", data)
    try:
        text, _enc, _bom = xph._decode_with_bom(data)
        while (m := _XML_NOISE.match(text)) is not None:
            text = text[m.end():]
        if "</>" in text:
            text, _wrapped = xph._normalise_game_xml(text)
        root = etree.fromstring(
            f"<r>{text}</r>".encode(), xph._safe_parser())
    except (etree.XMLSyntaxError, UnicodeError) as e:
        # The added <r> shifts the first line by three columns only.
        raise BadList(f"broken XML ({getattr(e, 'msg', None) or e})") from e

    out: list[Entry] = []

    def walk(parent) -> None:
        for el in parent:
            if _is_entry(el):
                m = _NODE.fullmatch(
                    etree.tostring(el, encoding="unicode", with_tail=False))
                e = None if m is None else _entry(m)
                if e is None or not e.name:
                    raise BadList(f"a <{el.tag}> without a Name")
                if "�" in e.raw:
                    raise BadList("the text isn't UTF-8")
                out.append(e)
            elif isinstance(el.tag, str):
                walk(el)

    walk(root)
    if not out:
        raise BadList("no <Texture> entry in it")
    return out


def delta_name(source: str, entry_path: str) -> str:
    """What to call the stored copy of a mod's file for ``entry_path``:
    several ``<list>__<suffix>.xml`` of one mod are for the same entry."""
    file = source.replace("\\", "/").rsplit("/", 1)[-1]
    if ("__" not in file or not file.lower().endswith(".xml")
            or file.lower() == entry_path.rsplit("/", 1)[-1].lower()):
        return entry_path
    return f"{entry_path.rpartition('/')[0]}/{file}"


def entries_in(data: bytes) -> dict[Key, tuple] | None:
    """What each entry of a stored texture list says, or ``None`` when the
    bytes aren't a texture list."""
    try:
        found = read_mod_list(data)
    except BadList:
        return None
    out: dict[Key, tuple] = {}
    for e in found:
        out[e.key] = (*out.get(e.key, ()), e.meaning)
    return out


def textures_named(data: bytes) -> set[str]:
    """The file names of the textures a mod's list points at."""
    try:
        return {texture_path(e.value("filename")).rsplit("/", 1)[-1]
                for e in read_mod_list(data)} - {""}
    except BadList:
        return set()


# ── one step of a merge ──────────────────────────────────────────────

def merge_entries(
    now: ListText, game: ListText, entries: list[Entry],
    known: Callable[[str], bool] = lambda _path: True,
) -> tuple[set[Key], list[str]]:
    """Put a mod's entries into ``now``, the game's list with the mods
    before it already in. Returns what was written, and the names that kept
    the game's value because the mod's texture doesn't exist."""
    by_key: dict[Key, list[Entry]] = {}
    for e in entries:
        by_key.setdefault(e.key, []).append(e)
    new: list[Entry] = []
    stale: list[str] = []
    written: set[Key] = set()
    for key, mine in by_key.items():
        if mine[-1].value("__delete").strip().lower() == "true":
            for i in now.by_key.pop(key, ()):
                now.parts[i] = ""
                after = now.parts[i + 1] if i + 1 < len(now.parts) else None
                if isinstance(after, str):
                    now.parts[i + 1] = re.sub(r"\A[ \t]*\r?\n", "", after)
                written.add(key)
            continue
        base = game.entries(key)
        if not base:
            if key[0] == "texture" and not mine[-1].value("filename"):
                logger.info("texture lists: %s has no Filename; left out",
                            mine[-1].name)
                continue
            result = [_as_entry(_render(mine[-1], game.eol))]
        else:
            # The game lists some names twice. A copy of the whole list
            # does too, and pairs up; one entry speaks for all of them.
            if len(mine) != len(base):
                mine = [mine[-1]] * len(base)
            result = [_changed(b, m, game.eol) for b, m in zip(base, mine)]
            if all(r is b for r, b in zip(result, base)):
                continue
            if any(texture_path(r.value("filename"))
                   != texture_path(b.value("filename"))
                   and not known(texture_path(r.value("filename")))
                   and known(texture_path(b.value("filename")))
                   for r, b in zip(result, base)):
                stale.append(base[0].name)
                continue
        written.add(key)
        at = now.by_key.get(key, ())
        if not at:
            new.extend(result)
        elif len(at) == len(result):
            for i, r in zip(at, result):
                now.parts[i] = r
        else:
            for i in at:
                now.parts[i] = result[-1]
    now.append(new)
    return written, stale


def _changed(base: Entry, mod: Entry, eol: str) -> Entry:
    """The game's entry with the mod's values, or ``base`` itself when the
    mod says the same."""
    diff = {k: (n, v.replace("\\", "/") if k == "filename" else v)
            for k, (n, v) in mod.attrs.items()
            if k != "name" and not k.startswith("__")
            and (k not in base.attrs
                 or _norm(k, v) != _norm(k, base.attrs[k][1]))}
    if mod.inner is not None and mod.inner != base.inner:
        return _as_entry(_render(
            Entry(mod.raw, base.tag, {**base.attrs, **diff}, mod.inner), eol))
    return _as_entry(_with_values(base.raw, diff)) if diff else base


def _keep_lines_whole(root, before, prevs: dict, follows: set) -> None:
    """Give the elements a patch added lines of their own, so that no line
    of the game's is cut in two.

    ``before`` holds the elements that were there, ``prevs`` what each came
    after and ``follows`` those that share its line.
    """
    def comment(el) -> bool:
        return el is not None and el.tag is etree.Comment

    # A comment stays with the entry on its line.
    for el in [e for e in root if e in before and e in follows]:
        prev, new = prevs[el], el.getprevious()
        if prev.getparent() is None or new is None or new in before:
            continue
        if comment(el):
            while (up := new.getprevious()) is not None and up not in before:
                new = up
            root.insert(root.index(new), el)
        elif comment(prev) and prev not in follows:
            root.insert(root.index(el), prev)

    last = next(reversed(before), None)
    kids = list(root)
    for i, first in enumerate(kids):
        if first in before or (i and kids[i - 1] not in before):
            continue
        run = [first]
        while (end := run[-1].getnext()) is not None and end not in before:
            run.append(end)
        gone = last if end is None else prevs.get(end)
        tail = run[-1].tail or ""
        replaced = gone is not None and gone.getparent() is None and (
            end is None or end in follows or "\n" in tail)
        indent = ""
        if not replaced:
            lead = (kids[i - 1].tail if i else root.text) or ""
            start = lead.rfind("\n") + 1
            if (start or not i) and not lead[start:].strip():
                lead, indent = lead[:start], lead[start:]
            if i:
                kids[i - 1].tail = lead if lead.endswith("\n") else lead + "\n"
            else:
                root.text = lead
        for el in run[:-1] if replaced else run:
            if not (el.tail or "").strip():
                el.tail = "\n" * max(1, (el.tail or "").count("\n"))
        if indent:
            run[-1].tail += indent


def patch_list(now: ListText, name: str, patch: xph.XmlPatchFile
               ) -> tuple[ListText, int]:
    """Run an ``.xml.patch`` on a list. Returns the new list and how many of
    the patch's operations found nothing to change.

    The operations run on a parsed copy; every line they leave alone is
    written back from ``now``, not from the parser, which would change
    the line ends and the spacing between attributes.
    """
    root = etree.fromstring(
        f"<{xph._SENTINEL_ROOT}>{now.text()}</{xph._SENTINEL_ROOT}>".encode(),
        xph._safe_parser(remove_blank_text=False))
    nodes = [p for p in now.parts if isinstance(p, Entry) or p[:2] == "<!"]
    if len(nodes) != len(root):
        raise BadList("broken XML (its entries can't be told apart)")

    def said(el) -> tuple:
        return (tuple(el.attrib.items()), "".join(
            etree.tostring(c, encoding="unicode") for c in el))

    # The parser's objects stay the same while they are held here.
    before = {el: (p, said(el)) for el, p in zip(root, nodes)}
    prevs = {el: prev for prev, el in pairwise(root)}
    follows = {el for el, prev in prevs.items()
               if "\n" not in (prev.tail or "")}
    log: list[str] = []
    _done, failed = xph.run_operations(
        etree.ElementTree(root), [(name, patch)], log)
    for line in log:
        logger.info(line)
    _keep_lines_whole(root, before, prevs, follows)

    def eols(s: str | None) -> str:
        return (s or "").replace("\n", now.eol)

    out: list[str] = [eols(root.text)]
    for el in root:
        old = before.get(el)
        if old is not None and old[1] == said(el):
            out.append(old[0] if isinstance(old[0], str) else old[0].raw)
        else:
            text = etree.tostring(el, encoding="unicode", with_tail=False)
            m = _NODE.fullmatch(text)
            if m is not None and m.group("tag"):
                e = _entry(m)
                if (old is not None and isinstance(old[0], Entry)
                        and old[0].inner == e.inner
                        and old[0].attrs.keys() <= e.attrs.keys()):
                    text = _with_values(old[0].raw, {
                        k: v for k, v in e.attrs.items()
                        if old[0].attrs.get(k, ("", None))[1] != v[1]})
                else:
                    text = _render(e, now.eol)
            out.append(text)
        out.append(eols(el.tail))
    return ListText("".join(out)), failed


# ── the Apply step ───────────────────────────────────────────────────

class TextureLists:
    """Collects what the enabled mods do to the game's texture lists and
    turns it into one entry per list."""

    def __init__(self, game_dir: Path, vanilla_dir: Path) -> None:
        self._game_dir = Path(game_dir)
        self._vanilla_dir = Path(vanilla_dir)
        # The game's whole paths by archive. The rest of Apply reads them too.
        self.paths: dict = {}
        self._targets: dict[str, object | None] = {}

    def _full_path(self, pamt_dir: str, path: str) -> str:
        from cdumm.engine.runtime_apply import (
            normalize_game_path,
            resolve_full_game_path,
        )
        full, _err = resolve_full_game_path(
            self._game_dir, pamt_dir, path, self.paths)
        return full or normalize_game_path(path)

    def _game_list(self, name: str):
        """The game's own ``ui/xml/texture/<name>``, or ``None``."""
        if name not in self._targets:
            from cdumm.engine.json_patch_handler import _find_pamt_entry
            # Without its archive the list is still one of the game's:
            # merge() then says so instead of letting a mod's list through.
            entry = (xph.resolve_pamt_entry_for_patch(
                LIST_DIR + name, self._vanilla_dir, self._game_dir)
                or _find_pamt_entry(LIST_DIR + name, self._game_dir))
            if entry is not None and (self._full_path(
                    Path(entry.paz_file).parent.name, entry.path
                    ) != LIST_DIR + name or not self._holds_a_list(entry)):
                entry = None
            self._targets[name] = entry
        return self._targets[name]

    @staticmethod
    def _holds_a_list(entry) -> bool:
        from cdumm.engine.json_patch_handler import _extract_from_paz
        try:
            data = _extract_from_paz(entry)
        except Exception:  # noqa: BLE001 - merge() reports it
            return True
        return ListText(xph._decode_with_bom(data)[0]).is_list

    def target(self, path: str, pamt_dir: str = "") -> str | None:
        """The game list a mod's file is for: the list of that name, or
        ``<list>.xml`` for ``<list>__<anything>.xml``."""
        name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if not name.endswith(".xml"):
            return None
        own = self._game_list(name)
        if own is not None:
            # Another folder may have a file of the same name.
            full = self._full_path(pamt_dir, path)
            return name if "/" not in full or full == LIST_DIR + name else None
        stem = name[:-4]
        for s in dict.fromkeys((stem, stem.removeprefix("og_"))):
            while "__" in s:
                s = s.rpartition("__")[0]
                if s and self._game_list(s + ".xml") is not None:
                    return s + ".xml"
        return None

    def base_of(self, path: str):
        """The game's list a ``<list>__<suffix>.xml`` adds to, as its archive
        entry; ``None`` for any other file."""
        file = path.replace("\\", "/").rsplit("/", 1)[-1]
        name = self.target(LIST_DIR + file) if "__" in file else None
        return None if name in (None, file.lower()) else self._game_list(name)

    def _patch_target(self, file_path: str) -> str | None:
        """The list a patch row is for, found the way the XML patch handler
        finds any other file, so that no row is for both."""
        entry = xph.resolve_pamt_entry_for_patch(
            file_path, self._vanilla_dir, self._game_dir)
        if entry is None:
            return self.target(xph.strip_paz_dir_prefix(file_path))
        name = entry.path.rsplit("/", 1)[-1].lower()
        own = self._game_list(name) if name.endswith(".xml") else None
        same = own is not None and (own.paz_file, own.offset) == (
            entry.paz_file, entry.offset)
        return name if same else None

    def split_patches(self, items: list[dict]) -> tuple[list[dict], list[dict]]:
        """``(others, for texture lists)`` of the enabled XML patch rows."""
        others: list[dict] = []
        mine: list[dict] = []
        for it in items:
            name = self._patch_target(it.get("file_path") or "")
            if name is None:
                others.append(it)
            else:
                mine.append({**it, "list": name})
        return others, mine

    def _known(self, entries: list[tuple[bytes, dict]]
               ) -> Callable[[str], bool]:
        from cdumm.engine.json_patch_handler import _find_pamt_entry
        served = {
            str(m.get("full_path") or m.get("entry_path") or "")
            .lower().replace("\\", "/").rsplit("/", 1)[-1]
            for _b, m in entries}

        def known(path: str) -> bool:
            return (path.rsplit("/", 1)[-1] in served
                    or _find_pamt_entry(path, self._game_dir) is not None)
        return known

    def merge(self, entries: list[tuple[bytes, dict]], patches: list[dict],
              ) -> tuple[list[tuple[bytes, dict]], list[str]]:
        """Replace every list in ``entries`` by one built from the game's.

        ``patches`` are the rows :meth:`split_patches` kept back. Returns
        the entries and what the player should be told.
        """
        rest: list[tuple[bytes, dict]] = []
        jobs: dict[str, list[tuple[tuple, str, object, dict]]] = {}
        for i, (body, meta) in enumerate(entries):
            name = self.target(
                str(meta.get("full_path") or meta.get("entry_path") or ""),
                str(meta.get("pamt_dir") or ""))
            if name is None:
                rest.append((body, meta))
                continue
            prio = int(meta.get("priority", 10_000))
            jobs.setdefault(name, []).append(((-prio, 0, i), "file", body, {
                "mod": str(meta.get("mod_name") or "a mod"),
                "id": meta.get("mod_id"), "prio": prio}))
        for i, it in enumerate(patches):
            # The rows carry the XML patch handler's priority: CDUMM's,
            # negated (cdumm_to_xml_priority).
            prio = -int(it.get("priority") or 0)
            step = 1 if it.get("kind") == "xml_patch" else 2
            jobs.setdefault(it["list"], []).append((
                (-prio, step, i), str(it.get("kind")),
                Path(it.get("delta_path") or ""),
                {"mod": str(it.get("mod_name") or "a mod"),
                 "id": it.get("mod_id"), "prio": prio}))
        if not jobs:
            return entries, []

        messages: list[str] = []
        known = self._known(rest)
        for name, steps in jobs.items():
            made = self._merge_one(
                name, sorted(steps, key=lambda s: s[0]), known, messages)
            if made is not None:
                rest.append(made)
        return rest, messages

    def _merge_one(self, name: str, steps: list, known, messages: list[str],
                   ) -> tuple[bytes, dict] | None:
        from cdumm.engine.json_patch_handler import _extract_from_paz

        entry = self._game_list(name)
        try:
            data = _extract_from_paz(entry)
            text, encoding, bom = xph._decode_with_bom(data)
            if xph._encode_with_bom(text, encoding, bom) != data:
                raise BadList("the text isn't UTF-8")
        except Exception as e:  # noqa: BLE001 - reported to the player
            mods = ", ".join(dict.fromkeys(s[3]["mod"] for s in steps))
            messages.append(
                f"The game's own {name} can't be read, so CDUMM left out "
                f"the entries of these mods: {mods}. ({e})")
            return None
        game = ListText(text)
        now = ListText(text)
        # A card is its id and name: two can have the same name.
        owner: dict[Key, tuple[tuple, tuple | None]] = {}
        clashes: dict[tuple[tuple, tuple], list[str]] = {}
        used: list[str] = []
        for _order, kind, what, meta in steps:
            mod = meta["mod"]
            card = (meta["id"], mod)
            try:
                stale: list[str] = []
                if kind == "xml_patch":
                    patch, err = xph.load_patch_file(what)
                    if patch is None:
                        raise BadList(err or "unreadable")
                    after, failed = patch_list(now, mod, patch)
                    written = {
                        k for k in now.by_key.keys() | after.by_key.keys()
                        if now.meaning(k) != after.meaning(k)}
                    now = after
                    if failed:
                        messages.append(
                            f"{failed} change(s) '{mod}' makes to {name} "
                            f"found nothing to change. The rest is in.")
                else:
                    body = (what if kind == "file"
                            else Path(what).read_bytes())
                    written, stale = merge_entries(
                        now, game, read_mod_list(body), known)
            except (BadList, OSError, etree.LxmlError) as e:
                logger.warning("texture lists: %s from %s refused: %s",
                               name, mod, e)
                messages.append(
                    f"'{mod}' was left out of {name}: {e}. Its icons there "
                    f"stay blank; other mods aren't affected.")
                continue
            if stale:
                messages.append(
                    f"'{mod}' names textures in {name} that neither the "
                    f"game nor your mods have. The game's own stay: "
                    f"{_some(stale)}.")
            if written and mod not in used:
                used.append(mod)
            for key in written:
                says = now.meaning(key)
                prev = owner.get(key)
                if prev is not None and prev[1] != says and (
                        not _same_card(prev[0], card)):
                    clashes.setdefault((prev[0], card), []).append(key[1])
                owner[key] = (card, says)
        for ((_a, lost), (_b, won)), keys in clashes.items():
            messages.append(
                f"'{lost}' and '{won}' change the same entries of {name}: "
                f"{_some(sorted(keys))}. '{won}' is higher in the mod list, "
                f"so its version is used.")

        body = xph._encode_with_bom(now.text(), encoding, bom)
        if body == data:
            return None
        logger.info("texture lists: %s built from the game's %d name(s) and "
                    "%s", name, len(game.by_key), ", ".join(used))
        from cdumm.engine.apply_engine import _merged_delta_hash
        meta = {
            "entry_path": entry.path,
            "pamt_dir": Path(entry.paz_file).parent.name,
            "compression_type": entry.compression_type,
            "mod_name": ", ".join(used),
            "priority": min(s[3]["prio"] for s in steps),
            "delta_hash": _merged_delta_hash(body),
        }
        if entry.encrypted:
            meta["encrypted"] = True
            meta["crypto_filename"] = entry.path.rsplit("/", 1)[-1]
            meta["vanilla_flags"] = entry.flags & 0xFFFF
        return body, meta


def _same_card(a: tuple, b: tuple) -> bool:
    """By id; by name where a file doesn't say which card it is from."""
    return a[0] == b[0] if None not in (a[0], b[0]) else a[1] == b[1]


def _some(names: list[str]) -> str:
    more = len(names) - 3
    return ", ".join(names[:3]) + (f", +{more}" if more > 0 else "")
