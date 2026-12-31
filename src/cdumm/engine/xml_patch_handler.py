"""XPath-based XML patch + identity-key merge handler for CDUMM.

Ports JMM V9.9.1 ``XmlPatchApplier`` (MPL-2.0) to Python / lxml. Applies
the same operation set — replace / add / add-before / add-after / remove
/ set-attr / remove-attr — against either JSON-encoded patch files
(``{"operations":[{"op":"replace","xpath":"//foo","value":"..."},...]}``)
or XML-encoded ``<xml-patch>`` documents. Also supports identity-key
merge for per-element attribute updates.

Key behaviours preserved from JMM:

  * BOM preserved (UTF-8 with BOM stays UTF-8 with BOM on output).
  * Multi-root XML fragments wrapped in a sentinel root during parsing,
    stripped back out on output.
  * ``</>`` shorthand closing tags rewritten to ``</tagname>`` before
    parsing (a Crimson-Desert-specific quirk).
  * Identity attribute priority on merge: Key > Name > Id > key > name
    > id, with fallback to any ``_key`` / ``_name`` / ``_id`` attribute
    found on the peer element.

Not ported (yet):

  * EXSLT regex extensions on XPath.
"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from lxml import etree

from cdumm.engine.apply_progress import tick
from cdumm.engine.cdmods_paths import get_cdmods_root

if TYPE_CHECKING:
    from cdumm.storage.config import Config

logger = logging.getLogger(__name__)


def _safe_parser(**kwargs) -> etree.XMLParser:
    """An ``XMLParser`` that will not expand entities or fetch anything.

    Patch files arrive inside imported third-party mods, so every document this
    module parses is untrusted input. lxml's default parser has
    ``resolve_entities=True``, which leaves two holes open:

    * **entity-expansion DoS** ("billion laughs") -- a few lines of nested
      entities expand to gigabytes and take the app down;
    * **XXE** -- ``<!ENTITY x SYSTEM "file:///...">`` reads local files, whose
      contents can then surface through patch output or an error message.

    ``resolve_entities=False`` closes both. ``no_network=True`` is lxml's
    default but is set explicitly so a future lxml default-change cannot
    silently re-open remote fetches.
    """
    kwargs.setdefault("resolve_entities", False)
    kwargs.setdefault("no_network", True)
    return etree.XMLParser(**kwargs)

_SENTINEL_ROOT = "__cdumm_root__"
_IDENTITY_ATTR_PRIORITY = ("Key", "Name", "Id", "key", "name", "id")
_KNOWN_OPS = {
    "replace", "add", "add-before", "add-after",
    "remove", "set-attr", "remove-attr",
}


@dataclass
class XmlPatchOp:
    op: str = ""
    xpath: str = ""
    value: Optional[str] = None
    attribute: Optional[str] = None
    comment: Optional[str] = None
    # Deferred ``find``/``key=`` form (JMM XmlPatchApplier.cs:617-662).
    # When set, the XPath is resolved against the live doc at apply time so
    # identity attribute priority (Key/Name/Id/…) matches JMM exactly.
    find_tag: Optional[str] = None
    find_key: Optional[str] = None


@dataclass
class XmlPatchFile:
    operations: list[XmlPatchOp] = field(default_factory=list)


# ── Detection ────────────────────────────────────────────────────────

def detect_patch_file(path: Path) -> Optional[str]:
    """Identify a file as an XML patch or merge.

    Returns ``"xml_patch"``, ``"xml_merge"``, or ``None``. JMM conventions:
      * ``*.xml.patch`` / ``*.json.patch`` / ``*.xml.merge`` extensions are
        strong hints.
      * Otherwise the file contents are sniffed: JSON ``{"operations": [...]}``
        or XML root ``<xml-patch>`` → patch; XML root ``<xml-merge>`` → merge.
    """
    path = Path(path)
    low = path.name.lower()
    if low.endswith(".xml.patch") or low.endswith(".json.patch"):
        return "xml_patch"
    if low.endswith(".xml.merge") or low.endswith(".json.merge"):
        return "xml_merge"
    if not path.is_file():
        return None
    # Probe only the first 8 KB. read_bytes()[:8192] used to pull the
    # WHOLE file into memory before slicing, which made archive scans
    # pay full-file I/O for every non-patch asset; open()+read(8192)
    # reads just the probe window.
    try:
        with open(path, "rb") as f:
            head_bytes = f.read(8192)
    except Exception:
        return None
    if head_bytes.startswith(b"\xef\xbb\xbf"):
        head_bytes = head_bytes[3:]
    head = head_bytes.decode("utf-8", errors="replace")
    stripped = head.lstrip()
    if stripped.startswith("<"):
        try:
            root = etree.fromstring(head.encode("utf-8"),
                                    parser=_safe_parser(recover=True))
            if root is None:
                return None
            tag = root.tag.lower() if isinstance(root.tag, str) else ""
            if tag == "xml-patch":
                return "xml_patch"
            if tag == "xml-merge":
                return "xml_merge"
        except etree.XMLSyntaxError:
            return None
        return None
    if stripped.startswith("{"):
        try:
            data = json.loads(head)
        except json.JSONDecodeError:
            # The truncated 8-KB probe may have cut the JSON off
            # mid-token. The probe already confirmed the content looks
            # like a JSON object (starts with '{' after BOM and
            # whitespace), so this full read only happens for genuine
            # JSON candidates, never for arbitrary large assets.
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                return None
        if isinstance(data, dict) and isinstance(data.get("operations"), list):
            return "xml_patch"
    return None


def normalize_patch_target_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
    """Strip wrapper directories above a 4-digit PAZ dir or leading ``files/``.

    Loose-file and Crimson Browser mods package partial patches under
    ``<Wrapper>/files/NNNN/<vfs_path>.xml.patch``, ``files/NNNN/...``, or
    ``files/<vfs_path>``. Normalising to ``NNNN/<vfs_path>`` (or
    ``<vfs_path>`` when unnumbered) ensures:
      1. ``mod_deltas.file_path`` carries the real game target rather than
         an author's wrapper folder name.
      2. Multiple mods patching the same target compose together cleanly.
      3. Plain relative layouts like ``ui/menu.css.patch`` stay unchanged.
    """
    if len(parts) <= 1:
        return parts
    # If any directory segment is a 4-digit PAZ dir (e.g. 0008, 0009),
    # strip any outer wrapper / files/ segments before it.
    for idx, part in enumerate(parts[:-1]):
        if len(part) == 4 and part.isdigit():
            return parts[idx:]
    # Otherwise, strip a leading "files/" wrapper used by CB / LFM mods.
    if parts[0].lower() == "files" and len(parts) > 1:
        return parts[1:]
    return parts


def strip_paz_dir_prefix(target_path: str) -> str:
    """Return the PAMT-relative VFS path for a stored partial-patch target.

    Unlike ``target_path.split("/", 1)[-1]``, this preserves non-numbered
    leading directories like ``ui/menu.css`` while still stripping wrapper
    prefixes and a 4-digit PAZ directory prefix (``0008/gamedata/foo.xml``
    -> ``gamedata/foo.xml``).
    """
    cleaned = target_path.strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        return ""
    parts = normalize_patch_target_parts(tuple(p for p in cleaned.split("/") if p))
    if len(parts) > 1 and len(parts[0]) == 4 and parts[0].isdigit():
        parts = parts[1:]
    return "/".join(parts)


def resolve_pamt_entry_for_patch(
    target_path: str,
    vanilla_dir: Path,
    game_dir: Path,
):
    """Resolve a partial-patch target path to a readable vanilla PazEntry.

    Checks ``vanilla_dir`` first (verifying the backing PAZ archive holds
    the file, so a partial backup folder never crashes extraction), then
    falls back to ``game_dir`` (the standard path on 2.06+ runtime-plugin
    installs where ``CDMods/vanilla/`` is not populated).
    """
    from cdumm.engine.game_source import entry_is_whole
    from cdumm.engine.json_patch_handler import _find_pamt_entry

    vfs_path = strip_paz_dir_prefix(target_path)
    if not vfs_path:
        return None
    for root in (vanilla_dir, game_dir):
        if root is None or not Path(root).exists():
            continue
        entry = _find_pamt_entry(vfs_path, Path(root))
        if entry is None or not entry_is_whole(entry):
            continue
        if game_dir is not None and Path(root) == Path(game_dir):
            entry = _lowest_dir_twin(entry, vfs_path, Path(root))
        return entry
    return None


def _lowest_dir_twin(entry, vfs_path: str, game_dir: Path):
    """Prefer the game's own copy of a file over a CDUMM overlay copy.

    The live index is last-wins, and CDUMM's overlay and standalone
    directories always get a higher number than every game directory, so
    after an earlier Apply the exact-path entry can be CDUMM's already
    patched copy. Patching that again would apply the patch twice. Among
    exact-path matches, the lowest-numbered directory is the game's own.
    """
    from cdumm.engine.json_patch_handler import _find_pamt_entries

    want = entry.path.lower().replace("\\", "/")

    def _dir_num(e) -> int:
        name = Path(e.paz_file).parent.name
        return int(name) if name.isdigit() else 1 << 30

    same = [
        e for e in _find_pamt_entries(vfs_path, game_dir)
        if e.path.lower().replace("\\", "/") == want
        and Path(e.paz_file).exists()
    ]
    if not same:
        return entry
    return min(same, key=_dir_num)


def derive_target_from_patch_path(patch_path: Path, mod_root: Path) -> Optional[str]:
    """Turn a patch file path into the target game-file path.

    Strategy:
      * Strip trailing ``.patch`` / ``.merge`` suffix.
      * Normalise wrapper / ``files/`` prefixes so ``files/0008/a/b.xml.patch``
        becomes ``0008/a/b.xml`` while ``ui/menu.xml.patch`` stays ``ui/menu.xml``.
      * Return the path RELATIVE to ``mod_root`` (forward slashes).
      * If the patch file isn't under ``mod_root`` or the extension chain
        doesn't yield a recognisable game file, returns None.
    """
    try:
        rel = Path(patch_path).relative_to(mod_root)
    except ValueError:
        return None
    name = rel.name
    low = name.lower()
    if low.endswith(".xml.patch") or low.endswith(".json.patch"):
        name = name[: -len(".patch")]
    elif low.endswith(".xml.merge") or low.endswith(".json.merge"):
        name = name[: -len(".merge")]
    # else: bare .json / .xml patch files keep their name as-is; caller
    # must provide an explicit target.
    target = rel.with_name(name)
    norm_parts = normalize_patch_target_parts(target.parts)
    return "/".join(norm_parts)


# ── Load ─────────────────────────────────────────────────────────────

def load_patch_file(patch_path: Path) -> tuple[Optional[XmlPatchFile], Optional[str]]:
    """Load a patch file. Returns ``(patch, error)``. Exactly one is None.

    Accepts both JSON patch files and XML-root ``<xml-patch>`` files. The
    file type is decided by the first non-whitespace character.
    """
    try:
        text = Path(patch_path).read_text(encoding="utf-8-sig")
    except Exception as e:
        return None, f"Error reading patch file: {e}"
    stripped = text.lstrip()
    if stripped.startswith("<"):
        return _load_xml_patch(stripped)
    return _load_json_patch(text)


def _load_json_patch(text: str) -> tuple[Optional[XmlPatchFile], Optional[str]]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as e:
        return None, f"JSON parse error: {e}"
    ops_raw = data.get("operations") if isinstance(data, dict) else None
    if not ops_raw or not isinstance(ops_raw, list):
        return None, "Empty or invalid patch file"
    patch = XmlPatchFile()
    for raw in ops_raw:
        if not isinstance(raw, dict):
            return None, "Operation not a dict"
        for name in ("op", "xpath", "attribute"):
            if not isinstance(raw.get(name) or "", str):
                return None, f"Operation's '{name}' isn't text"
        op = (raw.get("op") or "").strip().lower()
        xpath = (raw.get("xpath") or "").strip()
        if not op:
            return None, "Operation missing 'op' field"
        if not xpath:
            return None, "Operation missing 'xpath' field"
        if op not in _KNOWN_OPS:
            return None, f"Unknown operation '{op}'"
        attribute = raw.get("attribute")
        value = raw.get("value")
        if op in ("set-attr", "remove-attr") and not (attribute or "").strip():
            return None, f"'{op}' requires 'attribute' field"
        if op not in ("remove", "remove-attr") and value is None:
            return None, f"'{op}' requires 'value' field"
        patch.operations.append(XmlPatchOp(
            op=op, xpath=xpath, value=value,
            attribute=attribute, comment=raw.get("comment"),
        ))
    return patch, None


def _load_xml_patch(text: str) -> tuple[Optional[XmlPatchFile], Optional[str]]:
    try:
        root = etree.fromstring(text.encode("utf-8"), _safe_parser())
    except etree.XMLSyntaxError as e:
        return None, f"XML parse error: {e}"
    if root.tag.lower() != "xml-patch":
        return None, "XML patch: root element must be <xml-patch>"
    patch = XmlPatchFile()
    for el in root:
        if not isinstance(el.tag, str):     # a comment or <?...?> line
            continue
        tag = el.tag.lower()
        target = el.get("target")
        find = el.get("find")
        key_value = el.get("key")
        into = el.get("into")
        match_attrs = {
            k[len("match-"):]: v
            for k, v in el.attrib.items()
            if k.startswith("match-")
        }

        op_map = {
            "set":           ("set-attr",    None),
            "unset":         ("remove-attr", None),
            "insert":        ("add",         "inner"),
            "insert-before": ("add-before",  "inner"),
            "insert-after":  ("add-after",   "inner"),
            "replace":       ("replace",     "inner"),
            "delete":        ("remove",      None),
            "set-attr":      ("set-attr",    None),
            "remove-attr":   ("remove-attr", None),
            "add":           ("add",         "inner"),
            "add-before":    ("add-before",  "inner"),
            "add-after":     ("add-after",   "inner"),
            "remove":        ("remove",      None),
        }
        if tag not in op_map:
            return None, f"Unknown XML patch element: <{el.tag}>"
        canonical_op, value_source = op_map[tag]

        op = XmlPatchOp(op=canonical_op)
        if tag in ("set", "set-attr"):
            op.attribute = el.get("attr") or el.get("attribute")
            op.value = el.get("value")
        elif tag in ("unset", "remove-attr"):
            op.attribute = el.get("attr") or el.get("attribute")
        elif value_source == "inner":
            op.value = _get_inner_xml(el)
            if tag == "insert" and into is not None:
                # match-<attr> / key pick the element, as they do for find
                if match_attrs or key_value is not None:
                    find = into
                else:
                    target = "//" + into

        if target:
            op.xpath = target
        elif find:
            if match_attrs:
                # Fully specified — translate to a single XPath now.
                predicates = " and ".join(
                    f"@{k}='{_xpath_escape(v)}'" for k, v in match_attrs.items()
                )
                op.xpath = f"//{find}[{predicates}]"
            elif key_value is not None:
                # Identity-key lookup — defer resolution to apply time so
                # JMM's attr-priority (Key > Name > Id > key > name > id,
                # then any ``_key``/``_name``/``_id`` suffix attr on a
                # peer) fires against the actual target document.
                op.find_tag = find
                op.find_key = key_value
                op.xpath = f"//{find}"  # sentinel; _resolve_find_xpath overrides
            else:
                op.xpath = f"//{find}"
        elif not into:
            return None, f"<{el.tag}> requires 'target', 'find', or 'into' attribute"

        if not op.xpath:
            return None, f"<{el.tag}> requires 'target' or 'find' attribute"
        if op.op in ("set-attr", "remove-attr") and not (op.attribute or "").strip():
            return None, f"<{el.tag}> requires 'attr' attribute"
        if op.op not in ("remove", "remove-attr") and op.value is None:
            return None, f"<{el.tag}> requires content or 'value' attribute"
        patch.operations.append(op)

    if not patch.operations:
        return None, "XML patch: no operations found"
    return patch, None


# ── Helpers ──────────────────────────────────────────────────────────

def _get_inner_xml(el) -> str:
    """Serialise element's children + text (XmlReader.ReadInnerXml equivalent)."""
    parts: list[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        parts.append(etree.tostring(child, encoding="unicode", with_tail=False))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts).strip()


def _xpath_escape(value: str) -> str:
    """Mirror JMM's EscapeXPathString: only produce concat() when the string
    contains BOTH single and double quotes. Otherwise leave the caller's
    ``'...'`` wrapping intact and just return the raw value."""
    if "'" not in value or '"' not in value:
        return value
    parts = value.split("'")
    return "concat('" + "',\"'\",'".join(parts) + "')"


def _tag_end(text: str, i: int) -> int:
    """Where the tag, comment or declaration opening at ``i`` ends (its
    last character), or -1. The game's files hold comments with ``>`` and
    whole tags in them."""
    for start, end in (("<!--", "-->"), ("<![CDATA[", "]]>"), ("<?", "?>")):
        if text.startswith(start, i):
            j = text.find(end, i + len(start))
            return j + len(end) - 1 if j >= 0 else -1
    return text.find(">", i)


def _normalise_game_xml(text: str) -> tuple[str, bool]:
    """Rewrite ``</>`` shorthand closing tags to full ``</tagname>`` and
    wrap in a sentinel root when the document has multiple top-level
    elements. Returns ``(normalised_text, was_wrapped)``."""
    if "</>" in text:
        buf: list[str] = []
        stack: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text[i] == "<":
                j = _tag_end(text, i)
                if j < 0:
                    buf.append(text[i:])
                    break
                tag = text[i:j + 1]
                if tag == "</>":
                    name = stack.pop() if stack else ""
                    buf.append(f"</{name}>")
                elif tag.startswith("</"):
                    if stack:
                        stack.pop()
                    buf.append(tag)
                elif tag.startswith("<?") or tag.startswith("<!"):
                    buf.append(tag)
                elif tag.endswith("/>"):
                    buf.append(tag)
                else:
                    k = i + 1
                    while k < j and text[k] not in " \t\r\n>":
                        k += 1
                    stack.append(text[i + 1:k])
                    buf.append(tag)
                i = j + 1
            else:
                buf.append(text[i])
                i += 1
        text = "".join(buf)

    wrapped = _has_multiple_roots(text)
    if wrapped:
        # Pull any leading XML declaration and DOCTYPE out before wrapping
        # so they stay at the document start after sentinel-wrapping
        # (a leading comment goes inside, with the space around it).
        prologue = ""
        stripped = text.lstrip()
        lead_ws_len = len(text) - len(stripped)
        remaining = stripped
        while remaining.startswith(("<?", "<!")) and not \
                remaining.startswith("<!--"):
            end = _tag_end(remaining, 0) + 1
            if end <= 0:
                break
            prologue += remaining[:end]
            remaining = remaining[end:].lstrip()
        text = text[:lead_ws_len] + prologue + (
            f"<{_SENTINEL_ROOT}>" + remaining + f"</{_SENTINEL_ROOT}>"
        )
    return text, wrapped


def _has_multiple_roots(text: str) -> bool:
    root_count = 0
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "<":
            i += 1
            continue
        j = _tag_end(text, i)
        if j < 0:
            break
        tag = text[i:j + 1]
        if tag.startswith("<?") or tag.startswith("<!--") or tag.startswith("<!"):
            i = j + 1
            continue
        if tag.startswith("</"):
            depth -= 1
            i = j + 1
            continue
        self_closing = tag.endswith("/>")
        if depth == 0:
            root_count += 1
            if root_count > 1:
                return True
        if not self_closing:
            depth += 1
        i = j + 1
    return False


def _decode_with_bom(data: bytes) -> tuple[str, str, bool]:
    """Decode bytes → (text, encoding_name, had_bom)."""
    # UTF-8 BOM
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8"), "utf-8", True
    # UTF-16 LE/BE
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le"), "utf-16-le", True
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be"), "utf-16-be", True
    return data.decode("utf-8", errors="replace"), "utf-8", False


def _encode_with_bom(text: str, encoding: str, add_bom: bool) -> bytes:
    raw = text.encode(encoding)
    if not add_bom:
        return raw
    bom = {
        "utf-8": b"\xef\xbb\xbf",
        "utf-16-le": b"\xff\xfe",
        "utf-16-be": b"\xfe\xff",
    }.get(encoding, b"")
    return bom + raw


def _strip_sentinel(serialised: str) -> str:
    open_tag = f"<{_SENTINEL_ROOT}>"
    close_tag = f"</{_SENTINEL_ROOT}>"
    start = serialised.find(open_tag)
    end = serialised.rfind(close_tag)
    if start < 0 or end <= start:
        return serialised
    return (
        serialised[:start]
        + serialised[start + len(open_tag):end]
        + serialised[end + len(close_tag):]
    )


# ── Apply ────────────────────────────────────────────────────────────

def _resolve_find_xpath(tree, find_tag: str, key_value: str) -> str:
    """Return the XPath JMM would have built for ``find="tag" key="..."``.

    Attempts each attribute in ``_IDENTITY_ATTR_PRIORITY`` in order; if
    none of those have any hits on the live document, scans the first
    matching element's attributes for a suffix-based identity attr
    (``*_key``, ``*_id``, ``*_name``). Falls back to ``@Key='…'`` — JMM's
    last-resort behaviour at ``XmlPatchApplier.cs:662``.
    """
    escaped = _xpath_escape(key_value)
    for attr in _IDENTITY_ATTR_PRIORITY:
        probe = f"//{find_tag}[@{attr}='{escaped}']"
        try:
            if tree.xpath(probe):
                return probe
        except etree.XPathEvalError:
            continue

    # Peer-attribute inspection: look at the first element of this tag and
    # see which suffix-based attr it carries.
    try:
        peer = next(iter(tree.xpath(f"//{find_tag}")), None)
    except etree.XPathEvalError:
        peer = None
    if peer is not None:
        for attr in _IDENTITY_ATTR_PRIORITY:
            if peer.get(attr) is not None:
                probe = f"//{find_tag}[@{attr}='{escaped}']"
                try:
                    if tree.xpath(probe):
                        return probe
                except etree.XPathEvalError:
                    continue
        for k in peer.attrib.keys():
            lk = k.lower()
            if lk.endswith("_key") or lk.endswith("_id") or lk.endswith("_name"):
                probe = f"//{find_tag}[@{k}='{escaped}']"
                try:
                    if tree.xpath(probe):
                        return probe
                except etree.XPathEvalError:
                    continue
    return f"//{find_tag}[@Key='{escaped}']"


def apply_patches(xml_data: bytes,
                  patches: list[tuple[str, XmlPatchFile]]
                  ) -> tuple[Optional[bytes], list[str]]:
    """Apply a list of patch files to ``xml_data``.

    ``patches`` is ``[(mod_name, XmlPatchFile), ...]``. Returns the new
    bytes (or None on parse failure) and a human-readable log list.
    """
    log: list[str] = []
    try:
        text, encoding, had_bom = _decode_with_bom(xml_data)
        normalised, wrapped = _normalise_game_xml(text)
        # Preserve whitespace so re-serialising doesn't reformat the file.
        tree = etree.ElementTree(etree.fromstring(
            normalised.encode("utf-8"),
            parser=_safe_parser(remove_blank_text=False),
        ))
    except Exception as e:
        log.append(f"    [XML] ERROR: Failed to parse XML: {e}")
        return None, log

    run_operations(tree, patches, log)

    try:
        serialised = etree.tostring(tree, encoding="unicode")
        if wrapped:
            serialised = _strip_sentinel(serialised)
        return _encode_with_bom(serialised, encoding, had_bom), log
    except Exception as e:
        log.append(f"    [XML] ERROR: Failed to serialize XML: {e}")
        return None, log


def run_operations(tree, patches: list[tuple[str, XmlPatchFile]],
                   log: list[str]) -> tuple[int, int]:
    """Run patch files' operations on a parsed document. Returns how many
    operations applied and how many did not."""
    applied_total = 0
    failed_total = 0
    for mod_name, patch in patches:
        log.append(f"    [XML] Applying {len(patch.operations)} operation(s) from {mod_name}")
        for i, op in enumerate(patch.operations, 1):
            # Resolve `find`/`key=` lookups at apply time so JMM's identity-
            # attribute priority (Key, Name, Id, key, name, id, then any
            # ``_key`` / ``_name`` / ``_id`` suffix attr on a peer) can
            # actually inspect the live target doc.
            if op.find_tag and op.find_key is not None:
                xpath = _resolve_find_xpath(tree, op.find_tag, op.find_key)
            else:
                xpath = op.xpath
            label = f"#{i} {op.op} xpath=\"{xpath}\""
            if op.comment:
                label += f" ({op.comment})"
            try:
                targets = tree.xpath(xpath)
            except etree.XPathEvalError as xe:
                log.append(f"    [XML]   {label} — ERROR: Invalid XPath: {xe}")
                failed_total += 1
                continue
            except Exception as ex:
                log.append(f"    [XML]   {label} — ERROR: {ex}")
                failed_total += 1
                continue

            if not targets:
                log.append(f"    [XML]   {label} — WARNING: no elements matched")
                failed_total += 1
                continue

            try:
                _run_op(op, targets)
            except Exception as ex:
                log.append(f"    [XML]   {label} — ERROR: {ex}")
                failed_total += 1
                continue
            log.append(f"    [XML]   {label} — OK ({len(targets)} element(s))")
            applied_total += 1
    log.append(f"    [XML] Result: {applied_total} applied, {failed_total} failed")
    return applied_total, failed_total


def _run_op(op: XmlPatchOp, targets: list) -> None:
    op_name = op.op
    for el in targets:
        if not isinstance(el, etree._Element):
            # Attribute/text results from XPath are not supported for ops.
            continue
        if op_name == "replace":
            _replace_element(el, op.value)
        elif op_name == "add":
            _add_into(el, op.value)
        elif op_name == "add-before":
            _add_sibling(el, op.value, before=True)
        elif op_name == "add-after":
            _add_sibling(el, op.value, before=False)
        elif op_name == "remove":
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
        elif op_name == "set-attr":
            el.set(op.attribute, "" if op.value is None else op.value)
        elif op_name == "remove-attr":
            if op.attribute in el.attrib:
                del el.attrib[op.attribute]


def _replace_element(el, value: Optional[str]) -> None:
    """``el`` gives way to every element of ``value``, or takes it as its
    text."""
    if value is None:
        return
    parsed = _parse_fragments(value)
    if parsed is not None:
        parent = el.getparent()
        if parent is None:
            # Replacing root — copy tag + children into place.
            roots = [p for p in parsed if isinstance(p.tag, str)]
            if len(roots) != 1:
                raise ValueError(f"the file's root element can only be "
                                 f"replaced by one element, not {len(roots)}")
            parsed = roots[0]
            el.tag = parsed.tag
            el.attrib.clear()
            for k, v in parsed.attrib.items():
                el.set(k, v)
            for child in list(el):
                el.remove(child)
            el.text = parsed.text
            for child in parsed:
                el.append(child)
            return
        idx = parent.index(el)
        tail = el.tail
        parent.remove(el)
        for i, p in enumerate(parsed):
            parent.insert(idx + i, p)
        if tail is not None:    # the text that followed the element
            parsed[-1].tail = tail
    else:
        for child in list(el):
            el.remove(child)
        el.text = value


def _add_into(el, value: Optional[str]) -> None:
    if value is None:
        return
    parsed = _parse_fragments(value)
    if parsed is not None:
        el.extend(parsed)
    else:
        # Plain text — append to last existing child's tail or element's text.
        existing = list(el)
        if existing:
            existing[-1].tail = (existing[-1].tail or "") + value
        else:
            el.text = (el.text or "") + value


def _add_sibling(el, value: Optional[str], *, before: bool) -> None:
    if value is None:
        return
    parent = el.getparent()
    if parent is None:
        return
    idx = parent.index(el)
    parsed = _parse_fragments(value)
    if parsed is not None:
        for i, p in enumerate(parsed, 0 if before else 1):
            parent.insert(idx + i, p)
    else:
        # Plain text as sibling is unusual; attach as tail text.
        if before:
            prev_tail = el.getprevious()
            if prev_tail is not None:
                prev_tail.tail = (prev_tail.tail or "") + value
            else:
                parent.text = (parent.text or "") + value
        else:
            el.tail = (el.tail or "") + value


def _parse_fragments(value: str) -> list | None:
    """Every element of ``value`` in order, comments among them included;
    None when it isn't markup."""
    stripped = value.lstrip()
    if not stripped.startswith("<"):
        return None
    try:
        return [etree.fromstring(value, _safe_parser())]
    except etree.XMLSyntaxError:
        # Several elements: wrap in sentinel and return them all.
        try:
            wrapped = f"<{_SENTINEL_ROOT}>{value}</{_SENTINEL_ROOT}>"
            root = etree.fromstring(wrapped, _safe_parser())
            return list(root) or None
        except etree.XMLSyntaxError:
            return None


# ── Merge ────────────────────────────────────────────────────────────

def apply_merge(xml_data: bytes,
                merge_files: list[tuple[str, Path]],
                unread: list[tuple[str, str]] | None = None,
                ) -> tuple[Optional[bytes], list[str]]:
    """Apply identity-key merge. Mirrors JMM ``ApplyMerge``. ``unread``
    gets ``(mod name, why)`` of the merge files that aren't XML."""
    log: list[str] = []
    try:
        text, encoding, had_bom = _decode_with_bom(xml_data)
        normalised, wrapped = _normalise_game_xml(text)
        tree = etree.ElementTree(etree.fromstring(
            normalised.encode("utf-8"),
            parser=_safe_parser(remove_blank_text=False),
        ))
    except Exception as e:
        log.append(f"    [MERGE] ERROR: Failed to parse target XML: {e}")
        return None, log

    merged_total = added_total = deleted_total = failed = 0
    for mod_name, merge_path in merge_files:
        try:
            raw = Path(merge_path).read_text(encoding="utf-8-sig")
        except Exception as e:
            log.append(f"    [MERGE] ERROR in {mod_name}: {e}")
            failed += 1
            if unread is not None:
                unread.append((mod_name, str(e)))
            continue
        stripped = raw.lstrip()
        if not stripped:
            log.append(f"    [MERGE] WARNING in {mod_name}: empty merge file — skipped")
            continue
        used_sentinel = False
        try:
            merge_root = etree.fromstring(raw.encode("utf-8"), _safe_parser())
        except etree.XMLSyntaxError:
            try:
                merge_root = etree.fromstring(
                    f"<{_SENTINEL_ROOT}>{raw}</{_SENTINEL_ROOT}>".encode("utf-8"),
                    _safe_parser())
                used_sentinel = True
            except etree.XMLSyntaxError as e:
                log.append(f"    [MERGE] ERROR in {mod_name}: {e}")
                failed += 1
                if unread is not None:
                    unread.append((mod_name, str(e)))
                continue

        log.append(f"    [MERGE] Applying merge from {mod_name}")
        elements_to_process = (
            list(merge_root)
            if (merge_root.tag == _SENTINEL_ROOT
                or merge_root.tag.lower() == "xml-merge"
                or used_sentinel)
            else [merge_root]
        )
        for entry in elements_to_process:
            if not isinstance(entry.tag, str):  # a comment or <?...?> line
                continue
            children = [c for c in entry if isinstance(c.tag, str)]
            if children:
                section_name = entry.tag
                section = None
                for candidate in tree.getroot().iter(section_name):
                    section = candidate
                    break
                if section is None:
                    log.append(f"    [MERGE]   Section <{section_name}> not found — skipping")
                    failed += 1
                    continue
                for child in children:
                    m, a, d = _merge_element(child, section, tree, log)
                    merged_total += m
                    added_total += a
                    deleted_total += d
            else:
                m, a, d = _merge_element(entry, None, tree, log)
                merged_total += m
                added_total += a
                deleted_total += d

    log.append(f"    [MERGE] Result: {merged_total} merged, {added_total} added, "
               f"{deleted_total} deleted, {failed} failed")

    try:
        serialised = etree.tostring(tree, encoding="unicode")
        if wrapped:
            serialised = _strip_sentinel(serialised)
        return _encode_with_bom(serialised, encoding, had_bom), log
    except Exception as e:
        log.append(f"    [MERGE] ERROR: Failed to serialize XML: {e}")
        return None, log


def _merge_element(merge_el, parent_hint, tree, log) -> tuple[int, int, int]:
    """Return (merged, added, deleted)."""
    tag = merge_el.tag
    key_attr, key_value = _find_identity_attribute(merge_el, parent_hint, tree, tag)
    delete_attr = merge_el.get("__delete")
    is_delete = (delete_attr is not None
                 and delete_attr.lower() == "true")

    if not key_attr or key_value is None:
        if is_delete:
            log.append(f"    [MERGE]   - <{tag}> cannot delete without identity key")
            return 0, 0, 0
        target_parent = parent_hint if parent_hint is not None else tree.getroot()
        if target_parent is not None:
            target_parent.append(etree.fromstring(
                etree.tostring(merge_el, with_tail=False), _safe_parser()))
            log.append(f"    [MERGE]   + <{tag}> added (no identity key)")
            return 0, 1, 0
        return 0, 0, 0

    # Find existing element matching (tag, key_attr, key_value).
    matches = (parent_hint.iter(tag) if parent_hint is not None
               else tree.getroot().iter(tag))
    existing = next(
        (el for el in matches if el.get(key_attr) == key_value), None)

    if is_delete:
        if existing is not None:
            parent = existing.getparent()
            if parent is not None:
                parent.remove(existing)
                log.append(f"    [MERGE]   - <{tag} {key_attr}=\"{key_value}\"> deleted")
                return 0, 0, 1
        log.append(f"    [MERGE]   - <{tag} {key_attr}=\"{key_value}\"> not found for delete")
        return 0, 0, 0

    if existing is not None:
        updated = 0
        for k, v in merge_el.attrib.items():
            if k == key_attr or k.startswith("__"):
                continue
            existing.set(k, v)
            updated += 1
        log.append(f"    [MERGE]   ~ <{tag} {key_attr}=\"{key_value}\"> merged "
                   f"({updated} attr(s))")
        return 1, 0, 0

    # Not found — add new element under the best parent we can find.
    clone_bytes = etree.tostring(merge_el, with_tail=False)
    clone = etree.fromstring(clone_bytes, _safe_parser())
    if "__delete" in clone.attrib:
        del clone.attrib["__delete"]
    if parent_hint is not None:
        parent_hint.append(clone)
    else:
        anchor = next(iter(tree.getroot().iter(tag)), None)
        anchor_parent = anchor.getparent() if anchor is not None else tree.getroot()
        anchor_parent.append(clone)
    log.append(f"    [MERGE]   + <{tag} {key_attr}=\"{key_value}\"> added (new)")
    return 0, 1, 0


def process_xml_patches_for_overlay(
    patch_items: list[dict],
    game_dir: Path,
    config: "Config | None" = None,
    warnings_out: list[str] | None = None,
) -> list[tuple[bytes, dict]]:
    """Apply all XML patches / merges against the vanilla XMLs they target
    and emit ``(content_bytes, metadata)`` tuples ready for the overlay
    builder.

    ``patch_items`` is a list of dicts with keys::

        {
            "mod_id":     int,
            "mod_name":   str,
            "kind":       "xml_patch" | "xml_merge",
            "delta_path": str,   # path on disk to the patch / merge file
            "file_path":  str,   # "NNNN/relative/path.xml" — target game file
            "priority":   int,   # higher = later (JMM convention)
        }

    Patches for the same target are applied in priority order (ascending),
    so higher-priority mods' operations execute LAST and win conflicts.
    Merges run AFTER all patches for a given target. ``warnings_out`` gets
    one message for each patch or merge file that can't be read.
    """
    # Lazy imports to keep this module importable without the full engine.
    from cdumm.engine.json_patch_handler import _extract_from_paz

    vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir

    # Resolve PAMT entries first and group by canonical (pamt_dir, entry_path)
    # so mods using different path shapes ("0008/gamedata/a.xml" vs
    # "gamedata/a.xml" vs legacy "files/0008/gamedata/a.xml") compose onto
    # the exact same target instead of colliding as separate overlay entries.
    by_canonical: dict[tuple[str, str], tuple[object, list[dict]]] = {}
    for item in patch_items:
        fp = (item.get("file_path") or "").strip()
        if not fp:
            continue
        entry = resolve_pamt_entry_for_patch(fp, vanilla_dir, game_dir)
        if entry is None:
            logger.warning("xml_patch: target not found in PAMT — %s", fp)
            continue
        pamt_dir = Path(entry.paz_file).parent.name
        canon_key = (pamt_dir, entry.path.lower())
        if canon_key not in by_canonical:
            by_canonical[canon_key] = (entry, [])
        by_canonical[canon_key][1].append(item)

    overlay_entries: list[tuple[bytes, dict]] = []
    for (pamt_dir, _canon_path), (entry, items) in by_canonical.items():
        tick()
        items.sort(key=lambda d: (int(d.get("priority") or 0), int(d.get("mod_id") or 0)))
        target_path = f"{pamt_dir}/{entry.path}"

        try:
            vanilla_bytes = _extract_from_paz(entry)
        except Exception as e:
            logger.error("xml_patch: extract failed for %s: %s", target_path, e)
            continue

        def cant_read(mod: str, suffix: str, why: str,
                      target: str = target_path) -> None:
            if warnings_out is not None:
                warnings_out.append(
                    f"'{mod}' was installed without {target}{suffix}: the "
                    f"mod's copy of this file can't be read ({why}).")

        # Collect patches + merges.
        patches: list[tuple[str, XmlPatchFile]] = []
        merges: list[tuple[str, Path]] = []
        for it in items:
            kind = it.get("kind")
            dp = Path(it.get("delta_path") or "")
            if not dp.exists():
                logger.warning("xml_patch: patch file missing: %s", dp)
                continue
            if kind == "xml_patch":
                p, err = load_patch_file(dp)
                if err or p is None:
                    logger.warning("xml_patch: load failed (%s): %s",
                                   dp.name, err)
                    cant_read(it.get("mod_name") or dp.stem, ".patch",
                              err or "")
                    continue
                patches.append((it.get("mod_name") or dp.stem, p))
            elif kind == "xml_merge":
                merges.append((it.get("mod_name") or dp.stem, dp))

        current = bytes(vanilla_bytes)
        if patches:
            out, log = apply_patches(current, patches)
            for line in log:
                logger.info(line)
            if out is not None:
                current = out
        if merges:
            unread: list[tuple[str, str]] = []
            out, log = apply_merge(current, merges, unread)
            for line in log:
                logger.info(line)
            for mod, why in unread:
                cant_read(mod, ".merge", why)
            if out is not None:
                current = out

        if current == vanilla_bytes:
            logger.debug("xml_patch: no net change for %s, skipping", target_path)
            continue

        pamt_dir = Path(entry.paz_file).parent.name
        meta: dict = {
            "entry_path": entry.path,
            "full_path": entry.full_path,
            "pamt_dir": pamt_dir,
            "compression_type": entry.compression_type,
            "patched_by": list(dict.fromkeys(
                [*(n for n, _p in patches), *(n for n, _p in merges)])),
        }
        if getattr(entry, "encrypted", False):
            meta["encrypted"] = True
            meta["crypto_filename"] = entry.path.rsplit("/", 1)[-1]
            meta["vanilla_flags"] = entry.flags & 0xFFFF
        overlay_entries.append((bytes(current), meta))
        logger.info("xml_patch: produced overlay entry for %s (%d bytes) "
                    "from %d patch/merge file(s)",
                    target_path, len(current), len(items))

    return overlay_entries


def _find_identity_attribute(merge_el, parent_hint, tree, tag_name
                             ) -> tuple[Optional[str], Optional[str]]:
    for name in _IDENTITY_ATTR_PRIORITY:
        v = merge_el.get(name)
        if v is not None:
            return name, v
    for k, v in merge_el.attrib.items():
        if k.startswith("__"):
            continue
        lk = k.lower()
        if lk.endswith("_key") or lk.endswith("_id") or lk.endswith("_name"):
            return k, v
    # Fall back to inspecting an existing peer for a likely identity attr.
    peers = (parent_hint.iter(tag_name) if parent_hint is not None
             else tree.getroot().iter(tag_name))
    peer = next(peers, None)
    if peer is not None:
        for name in _IDENTITY_ATTR_PRIORITY:
            if peer.get(name) is not None:
                v = merge_el.get(name)
                if v is not None:
                    return name, v
        for k in peer.attrib.keys():
            lk = k.lower()
            if lk.endswith("_key") or lk.endswith("_id") or lk.endswith("_name"):
                v = merge_el.get(k)
                if v is not None:
                    return k, v
    return None, None
