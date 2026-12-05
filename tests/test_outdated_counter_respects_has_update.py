"""Stats summary bar must only count outdated entries, not every Nexus
update entry.

Bug: ``_update_stats`` summed every entry in ``_nexus_updates`` whose
nexus_id was on the page — but the dict carries BOTH outdated
(``has_update=True``) and confirmed-current (``has_update=False``)
entries since the three-state-pill rewrite. The PAZ page summary said
"10 outdated" alongside zero red pills because all 10 entries were
confirmed-current.

Both pages had the same bug; both must filter by has_update.

These call the pages' real ``_update_stats`` on a stand-in page, with
the update dict keyed the way the window keys it: by local row
(``mod_update_key``) or plugin (``asi_update_key``), not by Nexus page.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace


@dataclass
class _Status:
    mod_id: int
    has_update: bool
    local_name: str = ""
    local_version: str = ""
    latest_version: str = ""
    mod_url: str = ""
    latest_file_id: int = 0


def _card(**attrs):
    return SimpleNamespace(
        _checkbox=SimpleNamespace(isChecked=lambda: True), **attrs)


def _paz_outdated(nexus_updates, nexus_map, row_ids) -> int:
    """Outdated count the real ModsPage._update_stats reports."""
    from cdumm.gui.pages.mods_page import ModsPage
    reported = []
    page = SimpleNamespace(
        _mod_cards=[_card(mod_id=r) for r in row_ids],
        _applied_state={},
        _nexus_updates=nexus_updates,
        _nexus_id_map=nexus_map,
        _summary_bar=SimpleNamespace(
            update_stats=lambda *a, **k: reported.append(k["outdated"])))
    ModsPage._update_stats(page)
    return reported[0]


def _asi_outdated(nexus_updates, nexus_map, plugin_names) -> int:
    """Outdated count the real AsiPluginsPage._update_stats reports."""
    from cdumm.gui.pages.asi_page import AsiPluginsPage
    reported = []
    page = SimpleNamespace(
        _cards=[_card(plugin_name=n) for n in plugin_names],
        _nexus_updates=nexus_updates,
        _nexus_id_map=nexus_map,
        _summary_bar=SimpleNamespace(
            update_stats=lambda *a, **k: reported.append(k["outdated"])))
    AsiPluginsPage._update_stats(page)
    return reported[0]


def test_paz_outdated_counter_ignores_confirmed_current():
    from cdumm.engine.nexus_api import mod_update_key
    nexus_updates = {
        mod_update_key(1): _Status(mod_id=100, has_update=False),
        mod_update_key(2): _Status(mod_id=200, has_update=True),
        mod_update_key(3): _Status(mod_id=300, has_update=False),
        mod_update_key(4): _Status(mod_id=400, has_update=True),
    }
    nexus_map = {1: 100, 2: 200, 3: 300, 4: 400}
    # only the two has_update=True entries
    assert _paz_outdated(nexus_updates, nexus_map, [1, 2, 3, 4]) == 2


def test_paz_outdated_counter_zero_when_all_current():
    """The exact symptom the user reported: 0 red pills, but stats
    must show 0 outdated, not 10."""
    from cdumm.engine.nexus_api import mod_update_key
    nexus_updates = {mod_update_key(i): _Status(mod_id=100 + 10 * i,
                                                has_update=False)
                     for i in range(10)}  # 10 entries
    nexus_map = {i: 100 + 10 * i for i in range(10)}
    assert _paz_outdated(nexus_updates, nexus_map, list(range(10))) == 0


def test_asi_outdated_counter_ignores_confirmed_current():
    """ASI page uses plugin_name -> nid lookup, but the has_update
    filter is identical."""
    from cdumm.engine.nexus_api import asi_update_key
    nexus_updates = {
        asi_update_key("PluginA"): _Status(mod_id=500, has_update=False),
        asi_update_key("PluginB"): _Status(mod_id=600, has_update=True),
    }
    nexus_map = {"PluginA": 500, "PluginB": 600}
    assert _asi_outdated(nexus_updates, nexus_map,
                         ["PluginA", "PluginB"]) == 1
