from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

# Product policy must be fixed before collection imports any CDUMM module.
os.environ["CDUMM_FORK_POLICY"] = "0"

import pytest

if TYPE_CHECKING:
    from cdumm.storage.database import Database


@pytest.fixture(autouse=True)
def _runtime_plugin_test_isolation(request):
    """Two things every test gets, each with this fixture's own MonkeyPatch
    (so a test's ``monkeypatch.undo()`` leaves them in place):

    * No bundled runtime plugin, as on CI: a plugin built in this checkout
      (``runtime/cdumm_runtime/dist``, or ``target/release`` on a Mac) would
      otherwise be installed by Apply and compared against the fakes tests
      install. Tests that need a bundled plugin patch
      ``_find_bundled_runtime_plugin`` themselves.
    * Synthetic games pass the build check: runtime-route tests build tiny
      games (a 4 KiB exe, a made-up ``0.paver``), and none is a build the
      plugin pins, which Apply now refuses
      (``runtime_apply.unsupported_build_message``). Tests marked
      ``plugin_build_check`` test that check itself and keep it."""
    from cdumm.engine import runtime_apply
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runtime_apply, "_find_bundled_runtime_plugin",
                   lambda *, macos=False: None)
        if not request.node.get_closest_marker("plugin_build_check"):
            mp.setattr(runtime_apply, "unsupported_build_message", lambda build: None)
        yield


#: game test modules whose every table build is audited for a value
#: naming a record whose add was refused (format3_207.AUDIT)
_FORMAT3_AUDITED = {
    "test_format3_207_refs_game", "test_format3_207_storeinfo_game",
    "test_format3_207_dlc_routing_game", "test_format3_207_dmm_names_game",
    "test_format3_207_dmm_names2_game"}


@pytest.fixture(autouse=True)
def _format3_reference_audit(request):
    """In the game test modules above: walk every record a table build
    changed or added, after everything it writes, and fail the test if
    any value there names a record whose add was refused."""
    name = request.node.module.__name__.rsplit(".", 1)[-1] \
        if request.node.module is not None else ""
    if name not in _FORMAT3_AUDITED:
        yield
        return
    from cdumm.engine import format3_207 as E
    hits: list = []
    real = E.build_table_207

    def audited(*a, **k):
        res = real(*a, **k)
        hits.extend((res.stem, *h) for h in res.audit_hits)
        return res
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(E, "AUDIT", True)
        mp.setattr(E, "build_table_207", audited)
        yield
    assert not hits, hits[:10]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """Provide an initialized in-memory-like database for tests."""
    from cdumm.storage.database import Database

    database = Database(tmp_path / "test.db")
    database.initialize()
    yield database
    database.close()


# ── derive_table_layout tests: resolve readers by FIELD NAME, not address ──
#
# The game moved from build 25116796 to 25381195 on 2026-09-20 and every
# function address in the exe changed. Tests that pinned a reader by its
# address all failed at once, although every property they checked still
# held. A reader is identified by the field whose error string it guards,
# and field_reads() already maps names to callees, so that is the handle
# tests use. The historical addresses stay in the docstrings as the
# build-25116796 record. GitHub #409.

def _crimson_desert_dir() -> Path | None:
    import os
    env = os.environ.get("CDUMM_GAME_DIR")
    if env and (Path(env) / "bin64").is_dir():
        return Path(env)
    for root in ("C:", "D:", "E:", "F:"):
        for lib in ("SteamLibrary", "Steam"):
            p = Path(f"{root}/{lib}/steamapps/common/Crimson Desert")
            if (p / "bin64").is_dir():
                return p
    return None


@pytest.fixture(scope="session")
def deriver():
    """A Deriver over the installed game, or skip."""
    import sys
    pytest.importorskip("capstone", reason="analysis-only dependency")
    pytest.importorskip("pefile", reason="analysis-only dependency")
    game = _crimson_desert_dir()
    if game is None:
        pytest.skip("no Crimson Desert install found (set CDUMM_GAME_DIR)")
    tools = Path(__file__).resolve().parents[1] / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    from derive_table_layout import Deriver
    return Deriver(game)


@pytest.fixture(scope="session")
def reader_of(deriver):
    """``reader_of(table, field)``: the callee that reads that field."""
    def _lookup(table: str, field: str) -> int:
        for name, kind, val in deriver.field_reads(table):
            if name == field:
                assert kind == "call", (
                    f"{table}.{field} is read inline ({kind} {val})")
                return val
        raise AssertionError(f"{table}.{field} not found in field_reads")
    return _lookup
