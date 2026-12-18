"""DMM's names on game 2.07 tables, proven on the game's bytes and
applied through ``build_table_207``.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
Every name below was taken from what real mods write; each test proves
the place the name lands on with data the game ships (or an old CDUMM
reader's values of the same records), then applies a mod-shaped intent
and reads the result back from the new bytes.
"""
from __future__ import annotations

import copy
import os
import struct
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

WANT = ("iteminfo", "dropsetinfo", "characterinfo", "storeinfo",
        "multichangeinfo", "itemgroupinfo")


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    out = {}
    for pamt, suffix in ((GAME / "0008" / "0.pamt", ""),
                         (GAME / "dlc" / "dlc_01" / "0008" / "0.pamt",
                          ".dlc_01")):
        if not pamt.exists():
            continue
        got: dict[str, dict] = {}
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, k in ((".staticinfobody", "b"),
                           (".staticinfoheader", "h")):
                if fn.endswith(ext) and fn[:-len(ext)] in {
                        w + suffix for w in WANT}:
                    got.setdefault(fn[:-len(ext)], {})[k] = e
        for stem, d in got.items():
            if "b" in d and "h" in d:
                out[stem] = (_extract_from_paz(d["b"]),
                             _extract_from_paz(d["h"]))
    return out


def _lazy(tables, stem):
    body, header = tables[stem]
    lz, why = open_lazy(stem, body, header)
    assert lz is not None, why
    return lz


def _batch(*mods: list[dict]) -> list[E.BatchIntent]:
    out = []
    for m, raw in enumerate(mods, start=1):
        for i, it in enumerate(_parse_intents_block(copy.deepcopy(raw))):
            out.append(E.BatchIntent(m, f"mod{m}", i, it))
    return out


def _build(tables, stem, *mods, **kw) -> E.TableResult:
    body, header = tables[stem]
    return E.build_table_207(f"{stem}.pabgb", body, header, _batch(*mods),
                             game="game 2.07.03", **kw)


def _tree(tables, stem, res: E.TableResult, key: int) -> C.Node:
    lz = _lazy(tables, stem)
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table=stem)
    return t2.tree(key)


def _field(lz, tree: C.Node, name: str) -> C.Node:
    return tree.children[lz.field_names().index(name)]


# ── iteminfo: drop_default_data (the socket mods) ───────────────────────

def _old_drop_default_data() -> dict[int, dict]:
    """iteminfo_native_parser's drop_default_data on vanilla 2.03."""
    from cdumm.engine import iteminfo_native_parser as P
    from cdumm.semantic.parser import parse_pabgh_index
    fx = FIXTURES / "vanilla_b25116796"
    body = zlib.decompress((fx / "iteminfo.pabgb.zlib").read_bytes())
    header = zlib.decompress((fx / "iteminfo.pabgh.zlib").read_bytes())
    _ks, offs = parse_pabgh_index(header, "iteminfo", body)
    starts = sorted(set(offs.values()))
    fields = P.detect_iteminfo_layout(body, starts)
    if isinstance(fields, tuple):
        fields = fields[-1]
    items = P.parse_iteminfo_from_bytes(body, starts, fields=fields)
    return {int(it["key"]): it["drop_default_data"] for it in items
            if not it.get("_opaque_record")
            and isinstance(it.get("drop_default_data"), dict)}


def test_the_socket_names_hold_on_the_games_bytes(tables):
    """Each DMM socket name, resolved by the aliases, holds the old
    reader's value of the same item on >= 99% of the joined items."""
    old = _old_drop_default_data()
    lz = _lazy(tables, "iteminfo")
    names = {"drop_enchant_level": lambda o: o["drop_enchant_level"],
             "socket_item_list": lambda o: list(o["socket_item_list"]),
             "add_socket_material_item_list": lambda o: [
                 (e["item"], e["value"])
                 for e in o["add_socket_material_item_list"]],
             "socket_valid_count": lambda o: o["socket_valid_count"],
             "use_socket": lambda o: o["use_socket"]}
    hits = dict.fromkeys(names, 0)
    joined = 0
    distinct: dict[str, set] = {n: set() for n in names}
    for r in lz.table.records:
        if r.key not in old:
            continue
        tree = lz.tree(r.key)
        opt = _field(lz, tree, "_dropDefaultData")
        if len(opt.children) < 2:
            continue
        joined += 1
        for nm, want in names.items():
            res = N.resolve(cls=lz.cls, build=lz.layout, game="game 2.07",
                            stem="iteminfo", field_names=lz.field_names(),
                            tree=tree, path=f"drop_default_data.{nm}")
            assert not res.positional, nm
            n = res.node
            if n.kind == C.LIST and nm == "add_socket_material_item_list":
                got = []
                for el in n.children:
                    i = N.resolve_in(cls=lz.cls, build=lz.layout, node=el,
                                     shape=res.shape + "[]", path="item")
                    v = N.resolve_in(cls=lz.cls, build=lz.layout, node=el,
                                     shape=res.shape + "[]", path="value")
                    got.append((
                        struct.unpack_from("<I", el.value,
                                           i.view.offset)[0],
                        struct.unpack_from("<Q", el.value,
                                           v.view.offset)[0]))
            elif n.kind == C.LIST:
                got = [c.value for c in n.children]
            else:
                got = n.value
            distinct[nm].add(repr(got))
            hits[nm] += got == want(old[r.key])
    assert joined >= 1000, joined
    for nm in names:
        assert hits[nm] >= 0.99 * joined, (nm, hits[nm], joined)
    # the values aren't one constant: the join tells the places apart
    assert len(distinct["socket_valid_count"]) >= 4
    assert len(distinct["use_socket"]) == 2
    assert len(distinct["add_socket_material_item_list"]) >= 5


def _socket_mod(key: int, entry: str) -> list[dict]:
    """The intents pinapana's socket mods write (DMM's export)."""
    return [
        {"entry": entry, "key": key,
         "field": "drop_default_data.add_socket_material_item_list",
         "op": "set", "new": [{"item": 1, "value": v}
                              for v in (500, 1000, 2000, 3000, 4000)]},
        {"entry": entry, "key": key,
         "field": "drop_default_data.socket_valid_count", "op": "set",
         "new": 5},
        {"entry": entry, "key": key, "field": "drop_default_data.use_socket",
         "op": "set", "new": 1},
    ]


def test_a_socket_mod_applies(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    entry = lz.entry_name(key)
    res = _build(tables, "iteminfo", _socket_mod(key, entry))
    assert not res.refused, res.refused
    tree = _tree(tables, "iteminfo", res, key)
    dd = _field(lz, tree, "_dropDefaultData").children[1]
    assert [struct.unpack("<IQ", e.value) for e in dd.children[2].children] \
        == [(1, v) for v in (500, 1000, 2000, 3000, 4000)]
    assert dd.children[4].value == 5
    assert dd.children[5].value == 1


def test_a_socket_element_must_name_every_part(tables):
    lz = _lazy(tables, "iteminfo")
    key = 8502
    mod = [{"entry": lz.entry_name(key), "key": key,
            "field": "drop_default_data.add_socket_material_item_list",
            "op": "set", "new": [{"item": 1}]}]
    res = _build(tables, "iteminfo", mod)
    assert len(res.refused) == 1
    assert "must give every part of its 12 bytes" in res.refused[0][1]
    assert "item, value" in res.refused[0][1]
