"""Which refused mods the fetch window was offered for, and which could
still be.

Kept in CDUMM's database (``steam_fetch_offers``), one row per mod and
table, so it outlives a restart:

* ``need``: what the mod's last Apply left refused there (a
  ``plan.FetchNeed`` as JSON), or NULL. The "Fetch old game data" button
  on the mod's card goes by it.
* ``offered``: the fetch window has shown this mod and table. It then
  never opens by itself for them again, however it was closed.

A row belongs to a ``mods`` row. Reimporting or updating a mod keeps that
row, so it is still the same mod: its refusals are forgotten until the
next Apply, the answer isn't. The "Update Mod?" question imports the new
version as a row of its own and removes the old one: ``carry_offered``
moves the answers over first. Removing the mod deletes both, and
importing it again makes a new one.
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

__all__ = ["carry_offered", "fetchable", "forget_refusals", "mark_offered",
           "not_offered", "open_needs", "record_apply"]


def record_apply(conn, needs: list[dict], mod_ids) -> None:
    """An Apply ran with ``mod_ids``: ``needs`` is all it left refused for
    them. Mods it ran without keep what their last Apply said."""
    ids = {int(i) for i in mod_ids} | {int(n["mod_id"]) for n in needs}
    conn.executemany("UPDATE steam_fetch_offers SET need = NULL "
                     "WHERE mod_id = ?", [(i,) for i in ids])
    conn.executemany(
        "INSERT INTO steam_fetch_offers (mod_id, stem, need) "
        "VALUES (?, ?, ?) "
        "ON CONFLICT(mod_id, stem) DO UPDATE SET need = excluded.need",
        [(int(n["mod_id"]), n["stem"], json.dumps(n)) for n in needs])
    conn.commit()


def forget_refusals(conn, mod_id: int) -> None:
    """The mod's files were replaced: what Apply said about the old ones no
    longer counts. The caller commits."""
    conn.execute("UPDATE steam_fetch_offers SET need = NULL "
                 "WHERE mod_id = ?", (mod_id,))


def carry_offered(conn, old_id: int, new_id: int) -> None:
    """Card ``new_id`` takes the place of ``old_id``: the window doesn't
    open by itself again for the tables it was shown for on the old one.
    What Apply refused there is not carried, the files are new. The caller
    commits."""
    conn.execute(
        "INSERT INTO steam_fetch_offers (mod_id, stem, offered) "
        "SELECT ?, stem, 1 FROM steam_fetch_offers "
        "WHERE mod_id = ? AND offered = 1 "
        "ON CONFLICT(mod_id, stem) DO UPDATE SET offered = 1",
        (new_id, old_id))


def open_needs(conn) -> dict[int, list[dict]]:
    """What the mods' last Apply left refused, by mod."""
    out: dict[int, list[dict]] = {}
    for mod_id, text in conn.execute(
            "SELECT mod_id, need FROM steam_fetch_offers "
            "WHERE need IS NOT NULL ORDER BY mod_id, stem"):
        out.setdefault(mod_id, []).append(json.loads(text))
    return out


def not_offered(conn, needs: list[dict]) -> list[dict]:
    """The ``needs`` whose mod and table the window hasn't shown yet, of
    mods that are still installed."""
    seen = set(conn.execute("SELECT mod_id, stem FROM steam_fetch_offers "
                            "WHERE offered = 1"))
    mods = {i for (i,) in conn.execute("SELECT id FROM mods")}
    return [n for n in needs if n["mod_id"] in mods
            and (n["mod_id"], n["stem"]) not in seen]


def mark_offered(conn, needs: list[dict]) -> None:
    """The window shows ``needs`` now."""
    conn.executemany(
        "INSERT INTO steam_fetch_offers (mod_id, stem, offered) "
        "SELECT id, ?, 1 FROM mods WHERE id = ? "
        "ON CONFLICT(mod_id, stem) DO UPDATE SET offered = 1",
        [(n["stem"], n["mod_id"]) for n in needs])
    conn.commit()


def fetchable(needs_by_mod: dict[int, list[dict]]) -> dict[int, list[dict]]:
    """The mods the fetch window has something to offer for, with their
    needs. All of them when the build table can't be read: the window then
    says what it can't do."""
    if not needs_by_mod:
        return {}
    try:
        from cdumm.steam_fetch.bank import default_bank_dir
        from cdumm.steam_fetch.builds import load_builds
        from cdumm.steam_fetch.plan import FetchNeed, offer_plan, offerable
        bank = default_bank_dir()
        table = load_builds(bank)
        return {i: needs for i, needs in needs_by_mod.items()
                if offerable(offer_plan([FetchNeed.from_dict(n)
                                         for n in needs], table, bank))}
    except Exception:
        logger.debug("fetch plan unread", exc_info=True)
        return dict(needs_by_mod)
