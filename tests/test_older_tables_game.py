"""The shipped maps of older table versions against the real tables.

Needs an install and older copies: set CDUMM_GAME_DIR to a game 2.07.02 or
2.07.03 folder and CDUMM_SOURCE_BANK to unmodified copies of the game
versions before it (read only; ``os.pathsep`` between them). A macOS copy
works for either.

* What a map calls different is what differs, byte for byte.
* Made-up groups of changes get the same answer from the maps as from
  holding the older tables.
* A patch made on an older version whose every original also sits in the
  installed table is still refused.
"""
from __future__ import annotations

import hashlib
import os
import random
from pathlib import Path

import pytest

from cdumm.engine import bytepatch_translate as T
from cdumm.engine import format3_206 as F
from cdumm.engine import older_tables as O
from cdumm.engine import table_codec_206 as C
from cdumm.engine.source_bank import SourceBank, _copy_root, _from_game_copy
from cdumm.engine.table_lazy_206 import open_lazy

GAME = os.environ.get("CDUMM_GAME_DIR", "")
STEMS = ("aieventtableinfo", "board", "buffinfo", "conditioninfo",
         "factionnode", "inventory", "iteminfo", "itemuseinfo", "questinfo",
         "skill", "storeinfo", "stringinfo")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _pair(stem: str):
    if not GAME or _copy_root(Path(GAME)) is None:
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.03 install "
                    "(read only)")
    pair = _from_game_copy(Path(GAME), stem)
    pin = F.load_policies()[0].tables[stem]
    if pair is None or _sha(pair[0]) != pin.pabgb_sha256:
        pytest.skip("CDUMM_GAME_DIR isn't the version the maps are for")
    return pair


def _older(stem: str, cur: bytes):
    got = {t.sha: t for t in SourceBank.from_env().tables(stem)
           if F.is_206_header(t.header) and t.body != cur}
    if not got:
        pytest.skip("set CDUMM_SOURCE_BANK to copies of the game versions "
                    "before it")
    return list(got.values())


@pytest.mark.parametrize("stem", STEMS)
def test_the_maps_answer_as_the_real_tables_do(stem):
    cur, _h = _pair(stem)
    rng = random.Random(stem)
    for t in _older(stem, cur):
        m = O.older_map(stem, _sha(cur), len(cur), _sha(t.body))
        assert m is not None and m.size == len(t.body), t.label
        edges = m.moved_at + m.moved_end + m.differs_at + m.differs_end
        seen = set()
        for _ in range(20000):
            lo = rng.choice(edges) + rng.randrange(-6, 6) \
                if rng.random() < .5 else rng.randrange(len(cur))
            lo = min(max(lo, 0), len(cur) - 1)
            hi = min(lo + rng.choice((1, 2, 4, 8, 60)), len(cur))
            real = t.body[lo:hi] != cur[lo:hi]
            assert m.differs(cur, lo, hi) == real, (t.label, lo, hi)
            seen.add(real)
        assert seen == {True, False}, t.label


@pytest.mark.parametrize("stem", ["skill", "buffinfo", "iteminfo"])
def test_a_patch_is_taken_only_when_no_older_table_holds_it(stem):
    """Patches on the installed values, no version named. All on bytes an
    older version shares: refused, with it named. One more on a byte none
    of them has there: taken, as when every older table is held."""
    cur, header = _pair(stem)
    olds = _older(stem, cur)
    pins = {p.tables[stem].pabgb_sha256 for p in F.load_policies()}
    if not pins <= {_sha(cur)} | {_sha(t.body) for t in olds}:
        pytest.skip("CDUMM_SOURCE_BANK lacks a pinned game version")
    lz, why = open_lazy(stem, cur, header)
    assert lz is not None, why
    rng = random.Random(stem)
    keys = sorted(lz.table.frame.by_key())
    rng.shuffle(keys)
    shared, own = [], []
    for k in keys:
        for _p, n in C.iter_paths(lz.tree(k)):
            q = n.parent
            if n.children is not None or n.kind != C.INT \
                    or n.end - n.start != 4 or (
                        q is not None and q.children
                        and q.kind in (C.OPT, C.VARIANT)
                        and q.children[0] is n):
                continue
            raw = cur[n.start:n.end]
            same = [t.body[n.start:n.end] == raw for t in olds]
            c = {"offset": n.start, "original": raw.hex(),
                 "patched": (bytes([raw[0] ^ 1]) + raw[1:]).hex()}
            into = shared if all(same) and len(shared) < 12 else (
                own if not any(same) and not own else None)
            if into is None or cur.count(raw) > 200:
                continue
            into.append(c)
            break
        if len(shared) == 12 and own:
            break
    assert len(shared) == 12 and own

    def run(changes, bank=None):
        return T.translate_group(1, "Mod", f"gamedata/{stem}.pabgb", changes,
                                 lz, bank=bank, game="game 2.07.03")
    res = run(shared)
    assert res.counts() == {"R-UNHELD": 12}, res.messages("g")
    res = run(shared + own)
    held = run(shared + own, SourceBank.from_env())
    assert not res.counts()["R-UNHELD"], res.messages("g")
    assert res.counts() == held.counts()
    assert [(e.key, e.path, e.expected) for e in res.emitted] \
        == [(e.key, e.path, e.expected) for e in held.emitted]
    assert res.translated == 13
