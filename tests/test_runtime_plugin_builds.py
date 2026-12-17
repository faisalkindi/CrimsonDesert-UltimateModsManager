"""Apply and the post-apply check know the game builds the runtime plugin
pins, and notice when the installed plugin isn't the one this CDUMM ships.

* The plugin refuses every build its gate doesn't list (gate.rs
  KNOWN_BUILDS, macho.rs KNOWN_MACOS_BUILDS) and logs that only to
  runtime.log. Apply used to stage files for such a build and report
  success, so after a game patch every mod was off in game while CDUMM said
  all was well.
* Apply's "Already up to date!" path checked only that a plugin file was
  installed, so after a CDUMM update that ships a new plugin the old one
  stayed in place.
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from cdumm.engine import apply_engine as ae
from cdumm.engine import runtime_apply as ra
from cdumm.engine.apply_engine import ApplyWorker
from cdumm.storage.database import Database

from .test_runtime_apply import _add_entr_mod, _make_signed_game
from .test_runtime_macos_launcher import _entry, _mac_apply_game

CRATE_SRC = Path(__file__).resolve().parents[1] / "runtime" / "cdumm_runtime" / "src"

# The 2.06.1 Windows build (Steam build 27031466) as read_game_build_id reads it.
REAL_2061 = ra.BuildId(
    exe_size=333_369_752,
    pe_timestamp=0x6B0D18E9,
    size_of_image=0x142F3000,
    paver_hex="0200060001000100000006000000646c635f30310c000000753fe979",
)

# The 2.07 Windows build (Steam build 27279318), built without RTTI.
REAL_207 = ra.BuildId(
    exe_size=325_690_264,
    pe_timestamp=0x6B196C20,
    size_of_image=0x13BA7000,
    paver_hex="0200070000000100000006000000646c635f30310d00000092a975a0",
)

# The 2.07.01 Windows build (Steam build 27311695), also without RTTI.
REAL_20701 = ra.BuildId(
    exe_size=318_307_736,
    pe_timestamp=0x6B1B65C1,
    size_of_image=0x1349D000,
    paver_hex="0200070001000100000006000000646c635f30310e0000007bf95ca3",
)

# The 2.07.02 Windows build (Steam build 27464221), also without RTTI.
REAL_20702 = ra.BuildId(
    exe_size=324_255_640,
    pe_timestamp=0x6B22B315,
    size_of_image=0x13A49000,
    paver_hex="0200070002000100000006000000646c635f30310f00000067f19c01",
)

# The 2.07.03 Windows build (Steam build 27471360), out the same day as 2.07.02.
REAL_20703 = ra.BuildId(
    exe_size=326_183_832,
    pe_timestamp=0x6B2386B5,
    size_of_image=0x13C1F000,
    paver_hex="0200070003000100000006000000646c635f30311000000048a5b8b0",
)


# ── the Python copy of the pins ──────────────────────────────────────


def _rust_table(src: str, static: str, struct: str) -> list[str]:
    """The ``struct { ... }`` blocks of ``pub static <static>``."""
    start = src.index(f"pub static {static}")
    body = src[start:src.index("\n];", start)]
    return re.findall(rf"{struct} \{{(.*?)\n    \}},", body, re.DOTALL)


def _bytes_hex(block: str, field: str) -> str:
    m = re.search(rf"{field}: &?\[(.*?)\]", block, re.DOTALL)
    assert m, f"{field} not found in {block!r}"
    return "".join(b.lower() for b in re.findall(r"0x([0-9a-fA-F]{2})", m.group(1)))


def _int(block: str, field: str) -> int:
    m = re.search(rf"\b{field}: (0x[0-9A-Fa-f_]+|[0-9_]+),", block)
    assert m, f"{field} not found in {block!r}"
    return int(m.group(1).replace("_", ""), 0)


def _name(block: str) -> str:
    return re.search(r'name: "([^"]+)"', block).group(1)


def test_python_pins_match_the_plugins_rust_tables():
    gate = (CRATE_SRC / "gate.rs").read_text(encoding="utf-8")
    macho = (CRATE_SRC / "macho.rs").read_text(encoding="utf-8")
    rust = [
        ra.PluginBuild(
            name=_name(b),
            exe_size=_int(b, "exe_size"),
            pe_timestamp=_int(b, "pe_timestamp"),
            size_of_image=_int(b, "size_of_image"),
            paver_hex=_bytes_hex(b, "paver"),
        )
        for b in _rust_table(gate, "KNOWN_BUILDS", "KnownBuild")
    ] + [
        ra.PluginBuild(
            name=_name(b),
            exe_size=_int(b, "exe_size"),
            macho_uuid_hex=_bytes_hex(b, "uuid"),
            paver_hex=_bytes_hex(b, "paver"),
        )
        for b in _rust_table(macho, "KNOWN_MACOS_BUILDS", "KnownMacBuild")
    ]
    assert len(rust) >= 3
    assert sorted(rust, key=lambda k: k.name) == sorted(ra.PLUGIN_BUILDS, key=lambda k: k.name)


@pytest.mark.plugin_build_check
def test_plugin_build_name_matches_every_field():
    assert ra.plugin_build_name(REAL_2061) == "2.06.1"
    assert ra.unsupported_build_message(REAL_2061) is None
    assert ra.plugin_build_name(REAL_207) == "2.07"
    assert ra.unsupported_build_message(REAL_207) is None
    assert ra.paver_version(REAL_207.paver_hex) == (2, 7, 0)
    assert ra.plugin_build_name(REAL_20701) == "2.07.01"
    assert ra.unsupported_build_message(REAL_20701) is None
    assert ra.paver_version(REAL_20701.paver_hex) == (2, 7, 1)
    # Each 2.07 exe needs its own paver: the 2.07.01 exe with the 2.07 paver is neither pin.
    assert ra.plugin_build_name(replace(REAL_20701, paver_hex=REAL_207.paver_hex)) is None
    assert ra.plugin_build_name(REAL_20702) == "2.07.02"
    assert ra.unsupported_build_message(REAL_20702) is None
    assert ra.paver_version(REAL_20702.paver_hex) == (2, 7, 2)
    # Nor is the 2.07.02 exe with the 2.07.01 paver, or the 2.07.01 exe with the 2.07.02 one.
    assert ra.plugin_build_name(replace(REAL_20702, paver_hex=REAL_20701.paver_hex)) is None
    assert ra.plugin_build_name(replace(REAL_20701, paver_hex=REAL_20702.paver_hex)) is None
    assert ra.plugin_build_name(REAL_20703) == "2.07.03"
    assert ra.unsupported_build_message(REAL_20703) is None
    assert ra.paver_version(REAL_20703.paver_hex) == (2, 7, 3)
    # 2.07.03 kept the 2.07.02 vtables, but its exe and paver are its own: neither crosses over.
    assert ra.plugin_build_name(replace(REAL_20703, paver_hex=REAL_20702.paver_hex)) is None
    assert ra.plugin_build_name(replace(REAL_20702, paver_hex=REAL_20703.paver_hex)) is None
    patched = [
        replace(REAL_2061, exe_size=REAL_2061.exe_size + 512),
        replace(REAL_2061, pe_timestamp=0x6B20_0000),
        replace(REAL_2061, size_of_image=0x1430_0000),
        replace(REAL_2061, paver_hex=REAL_2061.paver_hex[:-2] + "00"),
        # A Windows exe never matches the macOS pin, nor the other way round.
        replace(REAL_2061, macho_uuid_hex="3c7e95b5f3763810a9037641da5502c0"),
    ]
    for b in patched:
        assert ra.plugin_build_name(b) is None, b
        msg = ra.unsupported_build_message(b)
        assert "isn't one this CDUMM's runtime plugin supports" in msg
    assert "2.06, 2.06.1" in ra.unsupported_build_message(patched[0])
    mac = ra.BuildId(exe_size=164_892_656, pe_timestamp=0, size_of_image=0,
                     paver_hex=REAL_2061.paver_hex,
                     macho_uuid_hex="3C7E95B5F3763810A9037641DA5502C0")
    assert ra.plugin_build_name(mac) == "2.06.1-macos"
    mac207 = ra.BuildId(exe_size=165_851_184, pe_timestamp=0, size_of_image=0,
                        paver_hex=REAL_207.paver_hex,
                        macho_uuid_hex="C30C1FC97534384D90EBC0B08CD91F9A")
    assert ra.plugin_build_name(mac207) == "2.07-macos"
    assert ra.unsupported_build_message(mac207) is None
    # The 2.07 Mac binary with the 2.06.1 paver is neither pin.
    assert ra.plugin_build_name(replace(mac207, paver_hex=REAL_2061.paver_hex)) is None
    mac20701 = replace(mac207, paver_hex=REAL_20701.paver_hex,
                       macho_uuid_hex="E0EA7B688E93368DA36E2E9FBA16B367")
    assert ra.plugin_build_name(mac20701) == "2.07.01-macos"
    assert ra.unsupported_build_message(mac20701) is None
    # 2.07.01 kept the 2.07 binary size: only the UUID tells the two Mac builds apart.
    assert ra.plugin_build_name(replace(mac20701, macho_uuid_hex=mac207.macho_uuid_hex)) is None
    mac20703 = ra.BuildId(exe_size=165_869_984, pe_timestamp=0, size_of_image=0,
                          paver_hex=REAL_20703.paver_hex,
                          macho_uuid_hex="B63DE74A9A073F2AB1E1BB94BA401A43")
    assert ra.plugin_build_name(mac20703) == "2.07.03-macos"
    assert ra.unsupported_build_message(mac20703) is None
    # The 2.07.03 Mac binary with the 2.07.01 paver is neither pin.
    assert ra.plugin_build_name(replace(mac20703, paver_hex=REAL_20701.paver_hex)) is None
    other_mac = replace(mac, exe_size=1)
    assert "it supports 2.06.1-macos, 2.07-macos, 2.07.01-macos, 2.07.03-macos)" in ra.unsupported_build_message(other_mac)


@pytest.mark.plugin_build_check
def test_unsupported_build_advice_depends_on_which_side_of_the_pins_the_game_is():
    assert ra.paver_version(REAL_2061.paver_hex) == (2, 6, 1)
    assert ra.paver_version("0200") is None and ra.paver_version("zz") is None
    newer = replace(REAL_2061, paver_hex="020008000000" + REAL_2061.paver_hex[12:])  # 2.8.0
    hotfix = replace(REAL_20703, pe_timestamp=0x6B30_0000)  # 2.7.3, another exe
    # An unknown 2.7.0, 2.7.1 or 2.7.2 exe is older than the newest pin (2.7.3): update the game.
    old_hotfix = replace(REAL_20701, pe_timestamp=0x6B20_0000)
    msg = ra.unsupported_build_message(replace(REAL_207, pe_timestamp=0x6B20_0000))
    assert "Update the game in Steam, then Apply again." in msg, msg
    older = replace(REAL_2061, paver_hex="020004000800" + REAL_2061.paver_hex[12:])  # 2.4.8
    garbled = replace(REAL_2061, paver_hex="02")
    game, cdumm = "Update the game in Steam, then Apply again.", "Update CDUMM once"
    for b in (newer, hotfix):
        msg = ra.unsupported_build_message(b)
        assert cdumm in msg and game not in msg, msg
    msg = ra.unsupported_build_message(old_hotfix)
    assert game in msg and "CDUMM once" not in msg, msg
    msg = ra.unsupported_build_message(replace(REAL_20702, pe_timestamp=0x6B20_0000))
    assert game in msg and "CDUMM once" not in msg, msg
    msg = ra.unsupported_build_message(older)
    assert game in msg and "CDUMM once" not in msg, msg
    msg = ra.unsupported_build_message(garbled)
    assert game in msg and "update CDUMM once" in msg, msg
    # macOS compares with the macOS pins only.
    mac_older = ra.BuildId(exe_size=1, pe_timestamp=0, size_of_image=0,
                           paver_hex="020006000000" + REAL_2061.paver_hex[12:],
                           macho_uuid_hex="00" * 16)
    assert game in ra.unsupported_build_message(mac_older)


# ── Apply on a build the plugin refuses ──────────────────────────────


def _apply(env: dict) -> dict:
    """Run the real ApplyWorker.run(), as worker_process._run_apply does."""
    w = ApplyWorker(env["game"], env["vanilla"], env["db_path"])
    out: dict = {"finished": False, "errors": [], "progress": []}
    w.finished.connect(lambda: out.__setitem__("finished", True))
    w.error_occurred.connect(out["errors"].append)
    w.progress_updated.connect(lambda pct, msg: out["progress"].append((pct, msg)))
    w.run()
    return out


def _game_with_mod(tmp_path: Path) -> dict:
    env = _make_signed_game(tmp_path, install_binaries=True)
    _add_entr_mod(env["db_path"], env["deltas"], "ui_override",
                  file_path="0008/0.paz", pamt_dir="0008",
                  entry_path="ui/config.xml",
                  content=b"<config><speed>7</speed></config>")
    return env


def _pin_current_build(monkeypatch, game: Path) -> None:
    b = ra.read_game_build_id(game)
    monkeypatch.setattr(ra, "PLUGIN_BUILDS", ra.PLUGIN_BUILDS + (ra.PluginBuild(
        name="synthetic", exe_size=b.exe_size, paver_hex=b.paver_hex.lower(),
        pe_timestamp=b.pe_timestamp, size_of_image=b.size_of_image),))


@pytest.mark.plugin_build_check
def test_apply_refuses_a_build_the_plugin_refuses(tmp_path):
    env = _game_with_mod(tmp_path)
    r = _apply(env)
    assert not r["finished"]
    assert len(r["errors"]) == 1
    assert "isn't one this CDUMM's runtime plugin supports" in r["errors"][0]
    assert "Apply complete!" not in [m for _, m in r["progress"]]
    # Nothing staged, and no fingerprint for the fast path to trust later.
    assert not ra.manifest_path(env["game"]).exists()
    assert not ra.files_dir(env["game"]).exists()
    cdmods = env["db_path"].parent
    assert not (cdmods / ".apply_fingerprint").exists()


@pytest.mark.plugin_build_check
def test_game_patch_to_an_unpinned_build_is_reported_and_refused(tmp_path, monkeypatch):
    env = _game_with_mod(tmp_path)
    _pin_current_build(monkeypatch, env["game"])
    r1 = _apply(env)
    assert r1["finished"] and r1["errors"] == []
    assert r1["progress"][-1] == (100, "Apply complete!")
    assert ra.post_apply_issues(env["game"]) == []
    assert _apply(env)["progress"] == [(100, "Already up to date!")]

    # A Steam patch: the build moves on to one the plugin doesn't know.
    (env["game"] / "meta" / "0.paver").write_bytes(b"2.6.2.1")
    issues = ra.post_apply_issues(env["game"])
    msgs = [m for _, m in issues]
    assert any("isn't one this CDUMM's runtime plugin supports" in m for m in msgs), msgs
    # Not "re-apply mods": re-applying can't help on this build.
    assert not any("different game build" in m for m in msgs), msgs

    r2 = _apply(env)
    assert not r2["finished"]
    assert any("isn't one this CDUMM's runtime plugin supports" in e for e in r2["errors"])
    assert (100, "Already up to date!") not in r2["progress"]


# ── a CDUMM update that ships a new plugin ───────────────────────────


def _bundled_plugins(tmp_path: Path, monkeypatch) -> tuple[dict, Path, Path]:
    rel = tmp_path / "cdumm_release"
    rel.mkdir()
    loader = rel / "winmm.dll"
    loader.write_bytes(b"BUNDLED-WINMM")
    plugin_a = rel / "CdummRuntime_vN.asi"
    plugin_a.write_bytes(b"CdummRuntime.asi from CDUMM vN")
    plugin_b = rel / "CdummRuntime_vN1.asi"
    plugin_b.write_bytes(b"CdummRuntime.asi from CDUMM vN+1")
    current = {"plugin": plugin_a}
    monkeypatch.setattr(ra, "_find_bundled_loader", lambda: loader)
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin", lambda **kw: current["plugin"])
    return current, plugin_a, plugin_b


def test_apply_installs_a_changed_bundled_plugin_instead_of_fast_pathing(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=False)
    _add_entr_mod(env["db_path"], env["deltas"], "ui_override",
                  file_path="0008/0.paz", pamt_dir="0008",
                  entry_path="ui/config.xml",
                  content=b"<config><speed>42</speed></config>")
    current, plugin_a, plugin_b = _bundled_plugins(tmp_path, monkeypatch)
    installed = env["game"] / "bin64" / ra.PLUGIN_FILENAME

    assert _apply(env)["errors"] == []
    assert installed.read_bytes() == plugin_a.read_bytes()
    assert ra.post_apply_issues(env["game"]) == []
    assert _apply(env)["progress"] == [(100, "Already up to date!")]

    current["plugin"] = plugin_b  # the user installs the next CDUMM
    issues = ra.post_apply_issues(env["game"])
    assert [k for k, _ in issues] == ["Runtime plugin"]
    assert "isn't the CdummRuntime.asi this CDUMM ships" in issues[0][1]

    r = _apply(env)
    assert r["errors"] == [] and r["progress"][-1] == (100, "Apply complete!")
    assert installed.read_bytes() == plugin_b.read_bytes()
    assert ra.post_apply_issues(env["game"]) == []
    assert _apply(env)["progress"] == [(100, "Already up to date!")]


def test_no_bundled_plugin_means_nothing_to_compare(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=True)
    _add_entr_mod(env["db_path"], env["deltas"], "ui_override",
                  file_path="0008/0.paz", pamt_dir="0008",
                  entry_path="ui/config.xml",
                  content=b"<config><speed>42</speed></config>")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin", lambda **kw: None)
    assert _apply(env)["errors"] == []
    # Source runs without a built plugin keep whatever is installed.
    assert (env["game"] / "bin64" / ra.PLUGIN_FILENAME).read_bytes() == b"FAKE-CDUMM-RUNTIME-ASI"
    assert ra.post_apply_issues(env["game"]) == []


def test_macos_fast_path_installs_a_changed_bundled_dylib(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    packages, dylib_a = _mac_apply_game(tmp_path)
    dylib_b = tmp_path / "bundled_vN1" / ra.MACOS_PLUGIN_FILENAME
    dylib_b.parent.mkdir()
    dylib_b.write_bytes(b"dylib vN+1")
    current = {"plugin": dylib_a}
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin", lambda **kw: current["plugin"])
    installed = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME

    ra.apply_runtime_entries(packages, [_entry()])
    assert installed.read_bytes() == dylib_a.read_bytes()
    assert ra.post_apply_issues(packages) == []

    current["plugin"] = dylib_b
    issues = ra.post_apply_issues(packages)
    assert [k for k, _ in issues] == ["Runtime plugin"]
    assert "isn't the libCdummRuntime.dylib this CDUMM ships" in issues[0][1]

    # The fast path sees the issue, so Apply runs and the commit installs B.
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    cdmods = tmp_path / "CDMods"
    cdmods.mkdir()
    monkeypatch.setattr(ae, "get_cdmods_root", lambda cfg, gd: cdmods)
    monkeypatch.setattr(ra, "check_setting_conflict", lambda *a, **kw: None)
    try:
        worker = ae.ApplyWorker(packages, tmp_path / "vanilla", tmp_path / "cdumm.db")
        worker._db = db
        (cdmods / ".apply_fingerprint").write_text(
            worker._compute_apply_fingerprint(), encoding="utf-8")
        progress: list = []
        worker.progress_updated.connect(lambda p, m: progress.append((p, m)))
        slow: list = []

        def _slow_path():
            slow.append(True)
            ra.apply_runtime_entries(packages, [_entry()])
        monkeypatch.setattr(worker, "_apply", _slow_path)
        worker._run_runtime_apply()
        assert slow == [True] and (100, "Already up to date!") not in progress
        assert installed.read_bytes() == dylib_b.read_bytes()
        assert ra.post_apply_issues(packages) == []
    finally:
        db.close()
