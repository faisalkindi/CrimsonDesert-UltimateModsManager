"""The notifications a save remembers, newest first, in plain words. They
are only read.

Qt-free. The game keeps up to 2,000 of them, in no order, each with the time
of the player's clock. What a number of ``_alertType`` means was measured on
game 2.07.03: by which fields it fills in, and by what those are in the same
save. A kind that couldn't be told for sure gets words that say no more than
is known, and is under "Other".
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from cdumm.engine import save_file as F
from cdumm.i18n import tr, trn

__all__ = ["GROUPS", "OF_THE_DLC", "Alert", "Later", "named", "read_alerts"]

#: what the kinds are under, the same in every language
QUESTS, LEARNED, PEOPLE, ITEMS, PLACES, OTHER = GROUPS = (
    "Quests", "Knowledge", "People", "Items", "Places", "Other")

#: Texts that others use by these names (``__getattr__``), in place of a name:
#: only the DLC's files have it, or none CDUMM reads.
_TEXTS = {"OF_THE_DLC": "save.quests.alert_of_dlc",
          "NO_NAME": "save.quests.alert_no_name"}
OF_THE_DLC: str
NO_NAME: str

_BLOCK, _LIST = "ContentsMiscSaveData", "_alertHistorySaveDataList"
_FIELDS = {"_alertType": (2, 1), "_generatedLocalTime": (0, 8)}


def __getattr__(name: str) -> str:
    """The texts in ``_TEXTS``, in the language of the moment."""
    if name in _TEXTS:
        return tr(_TEXTS[name])
    raise AttributeError(name)


@dataclass(frozen=True, slots=True)
class Alert:
    #: seconds since 1970
    when: int
    group: str
    title: str
    #: what it is about, or ""
    text: str = ""
    #: who or where: ``Later`` names them. The number of a character or a
    #: place, or what was found and its id
    who: int = 0
    where: int = 0
    found: tuple[int, bytes] | None = None


@dataclass(frozen=True, slots=True)
class Names:
    """Where the names in them come from: a key gives a title, or ""."""

    knowledge: Callable[[int], str]
    step: Callable[[int], str]
    item: Callable[[int], str]


@dataclass(frozen=True, slots=True)
class Later:
    """The names that the People and the Map parts read, which takes longer.
    None as long as a part wasn't read, "" for what it can't name."""

    who: Callable[[int], str] | None = None
    where: Callable[[int], str] | None = None
    found: Callable[[int, bytes], str] | None = None


def named(a: Alert, names: Later) -> Alert:
    """A notification that says who or where it is about too."""
    got = None
    if a.who and names.who:
        got = names.who(a.who)
    elif a.where and names.where:
        got = names.where(a.where)
    elif a.found and names.found:
        got = names.found(*a.found)
    if got is None:
        return a
    got = got or tr("save.quests.alert_no_name")
    return replace(a, text=tr("save.quests.alert_about", name=got,
                              what=a.text) if a.text else got)


#: the kinds that name a place, and where
_WHERE = {21: "_blockadedFactionInfoKey",
          **dict.fromkeys((39, 40, 41, 42, 54), "_operationFactionInfo"),
          **dict.fromkeys(range(44, 49), "_researchNode")}


def _about(x: F.Obj) -> dict:
    """Who or where a notification is about, as ``Alert`` keeps it."""
    def n(field: str) -> int:
        return (x.int(field) or 0) if field in x.type.index else 0
    kind = n("_alertType")
    if kind in (11, 16):
        return {"who": n("_characterKey")}
    if kind in _WHERE:
        return {"where": n(_WHERE[kind])}
    if kind == 33 and "_sceneObjectUuid" in x.type.index:
        return {"found": (n("_levelGimmickSceneObjectKey"),
                          bytes(x.raw("_sceneObjectUuid") or b""))}
    return {}


def _say(x: F.Obj, names: Names) -> tuple[str, str, str]:
    """What a notification says: its group, a title and a text."""
    def n(field: str) -> int:
        return (x.int(field) or 0) if field in x.type.index else 0
    def name(of: Callable[[int], str], field: str) -> str:
        key = n(field)
        return (of(key) or tr("save.quests.alert_no_name")) if key else ""
    kind = n("_alertType")
    if kind == 0:
        level = n("_level")
        return LEARNED, tr("save.quests.alert_learned") if level < 2 \
            else tr("save.quests.alert_learned_level", level=level), \
            name(names.knowledge, "_knowledgeKey")
    if kind in (3, 8, 30):
        return QUESTS, tr({3: "save.quests.alert_step_finished",
                           8: "save.quests.alert_new_goal",
                           30: "save.quests.alert_goal_reached"}[kind]), \
            name(names.step, "_missionKey")
    if kind == 11:
        more = n("_varyValue")
        # a loss is stored as a big number
        more -= (more >> 63) << 64
        return PEOPLE, tr("save.quests.alert_trust_up") if more >= 0 \
            else tr("save.quests.alert_trust_down"), \
            f"{more:+,}" if more else ""
    if kind == 12:
        return ITEMS, tr("save.quests.alert_item"), name(names.item, "_itemKey")
    if kind == 14:
        more = n("_expandVaryCount")
        return ITEMS, tr("save.quests.alert_more_room"), \
            trn("save.quests.alert_slots", more) if more else ""
    if kind == 33:
        return PLACES, tr("save.quests.alert_place_found"), ""
    if kind == 26:
        level = n("_toLevel")
        return OTHER, tr("save.quests.alert_progress"), \
            tr("save.quests.alert_level", level=level) if level else ""
    if kind == 49:
        return OTHER, tr("save.quests.alert_hint"), ""
    if kind == 21:
        return PLACES, tr("save.quests.alert_changed_hands"), ""
    if kind in (39, 40, 41, 42, 54):
        return OTHER, tr("save.quests.alert_comrades"), ""
    if kind in range(44, 49):
        return OTHER, tr("save.quests.alert_research"), ""
    if kind == 50:
        return OTHER, tr("save.quests.alert_world_event"), ""
    if kind in (51, 52):
        return OTHER, tr("save.quests.alert_rent"), ""
    return OTHER, tr("save.quests.alert_unknown"), \
        names.item(n("_itemKey")) if n("_itemKey") else ""


def read_alerts(body: F.Body, names: Names) -> list[Alert]:
    """All of them, the newest first. Raises :class:`save_file.UnknownSave`
    when they are kept in a way that isn't known."""
    try:
        rows = body.block(_BLOCK).list(_LIST)
    except (LookupError, AttributeError) as e:
        raise F.UnknownSave("no notifications") from e
    out = []
    for x in rows:
        has = {f.name: (f.kind, f.size) for f in x.type.fields}
        if any(has.get(f) != how for f, how in _FIELDS.items()):
            raise F.UnknownSave("notifications are stored differently")
        out.append(Alert(x.int("_generatedLocalTime", 0),
                         *_say(x, names), **_about(x)))
    # of those from the same second, the one further down is the newer one
    out.reverse()
    return sorted(out, key=lambda a: -a.when)
