"""Apply and the post-apply check know the game builds the runtime plugin
pins.

The plugin refuses every build its gate doesn't list (gate.rs KNOWN_BUILDS,
macho.rs KNOWN_MACOS_BUILDS) and logs that only to runtime.log. Apply used
to stage files for such a build and report success, so after a game patch
every mod was off in game while CDUMM said all was well.
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra
from cdumm.engine.apply_engine import ApplyWorker

from .test_runtime_apply import _add_entr_mod, _make_signed_game

CRATE_SRC = Path(__file__).resolve().parents[1] / "runtime" / "cdumm_runtime" / "src"

# The 2.06.1 Windows build (Steam build 27031466) as read_game_build_id reads it.
REAL_2061 = ra.BuildId(
    exe_size=333_369_752,
    pe_timestamp=0x6B0D18E9,
    size_of_image=0x142F3000,
    paver_hex="0200060001000100000006000000646c635f30310c000000753fe979",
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
    other_mac = replace(mac, exe_size=1)
    assert "it supports 2.06.1-macos)" in ra.unsupported_build_message(other_mac)


@pytest.mark.plugin_build_check
def test_unsupported_build_advice_depends_on_which_side_of_the_pins_the_game_is():
    assert ra.paver_version(REAL_2061.paver_hex) == (2, 6, 1)
    assert ra.paver_version("0200") is None and ra.paver_version("zz") is None
    newer = replace(REAL_2061, paver_hex="020007000000" + REAL_2061.paver_hex[12:])
    hotfix = replace(REAL_2061, pe_timestamp=0x6B20_0000)  # 2.6.1, another exe
    older = replace(REAL_2061, paver_hex="020004000800" + REAL_2061.paver_hex[12:])  # 2.4.8
    garbled = replace(REAL_2061, paver_hex="02")
    game, cdumm = "Update the game in Steam, then Apply again.", "Update CDUMM once"
    for b in (newer, hotfix):
        msg = ra.unsupported_build_message(b)
        assert cdumm in msg and game not in msg, msg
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
