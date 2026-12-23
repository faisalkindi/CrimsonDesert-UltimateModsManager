"""ASI plugins and ReShade addons are never copied into the native macOS game.

They are Windows DLLs. The native macOS game has no CrimsonDesert.exe to
load them into, and CDUMM's macOS runtime plugin (libCdummRuntime.dylib)
doesn't load them either, so a copy can never run. The ASI page already
said so, but every import path still called AsiManager.install, which
created ``packages/bin64/`` inside the app's game folder and copied the
files there, and the import then reported "N ASI plugin(s) installed".

Now AsiManager.install refuses on the native macOS game before it creates
or copies anything, and each import path tells the user which plugins it
skipped. A Windows game run under Wine/CrossOver/Proton keeps
``bin64/CrimsonDesert.exe`` and installs as before.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from cdumm.asi.asi_manager import AsiManager, AsiUnsupportedError, asi_supported
from cdumm.engine.import_handler import install_companion_asis
from cdumm.i18n import load as load_translations
from cdumm.i18n import tr

SRC = (Path(__file__).resolve().parents[1]
       / "src" / "cdumm" / "gui" / "fluent_window.py")


def _mac_game(root: Path) -> Path:
    exe = root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    (packages / "meta").mkdir(parents=True)
    return packages


def _win_game(root: Path) -> Path:
    (root / "bin64").mkdir(parents=True)
    (root / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ" + bytes(64))
    return root


def _asi_mod(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "Foo.asi").write_bytes(b"MZ\x90\x00")
    (root / "Foo.ini").write_text("[Settings]\nA=1\n", encoding="utf-8")
    (root / "Bar.addon64").write_bytes(b"MZ\x90\x00")
    return root


def test_asi_supported_follows_the_game_not_the_os(tmp_path):
    assert not asi_supported(_mac_game(tmp_path / "mac"))
    assert asi_supported(_win_game(tmp_path / "win"))
    # A Windows game next to a macOS .app (a CrossOver/Wine bottle
    # mounted beside it) still has its exe: ASI can load there.
    wine = _win_game(tmp_path / "wine" / "packages")
    exe = tmp_path / "wine" / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe")
    assert asi_supported(wine)


def test_install_refuses_on_the_macos_game_and_creates_nothing(tmp_path):
    packages = _mac_game(tmp_path / "Crimson Desert")
    mod = _asi_mod(tmp_path / "mod")
    with pytest.raises(AsiUnsupportedError):
        AsiManager(packages / "bin64").install(mod)
    assert not (packages / "bin64").exists()
    assert sorted(p.name for p in packages.iterdir()) == ["meta"]


def test_install_still_works_on_the_windows_game(tmp_path):
    game = _win_game(tmp_path / "game")
    mod = _asi_mod(tmp_path / "mod")
    installed = AsiManager(game / "bin64").install(mod)
    assert "Foo.asi" in installed and "Bar.addon64" in installed
    assert (game / "bin64" / "Foo.asi").is_file()


def test_companion_asis_report_what_they_skipped_on_macos(tmp_path):
    packages = _mac_game(tmp_path / "Crimson Desert")
    extract = _asi_mod(tmp_path / "extract")
    (extract / "variant").mkdir()
    (extract / "variant" / "x.json").write_text("{}", encoding="utf-8")
    refused = MagicMock()
    out = install_companion_asis(extract, AsiManager(packages / "bin64"),
                                 on_refused=refused)
    assert out == []
    refused.assert_called_once_with(["Bar.addon64", "Foo.asi"])
    assert not (packages / "bin64").exists()


def test_companion_asis_without_a_callback_still_copy_nothing(tmp_path):
    packages = _mac_game(tmp_path / "Crimson Desert")
    extract = _asi_mod(tmp_path / "extract")
    assert install_companion_asis(extract, AsiManager(packages / "bin64")) == []
    assert not (packages / "bin64").exists()


# ── the GUI paths ────────────────────────────────────────────────────────


@pytest.fixture
def _english():
    load_translations("en")


def test_the_message_names_the_skipped_files_in_english_and_german():
    import json
    tdir = SRC.parents[1] / "translations"
    for lang in ("en", "de"):
        d = json.loads((tdir / f"{lang}.json").read_text(encoding="utf-8"))
        assert "{names}" in d["asi.macos_skipped"], lang
        assert "asi.macos_unavailable_title" in d, lang


def test_a_pure_asi_drop_on_macos_warns_and_copies_nothing(tmp_path, _english):
    pytest.importorskip("pytestqt")
    from cdumm.gui.fluent_window import CdummWindow
    packages = _mac_game(tmp_path / "Crimson Desert")
    mod = _asi_mod(tmp_path / "mod")
    fake_self = SimpleNamespace(_game_dir=packages,
                                _warn_asi_unsupported=MagicMock())
    with patch("cdumm.gui.fluent_window.InfoBar") as bar:
        CdummWindow._install_asi_mod(fake_self, mod)
    fake_self._warn_asi_unsupported.assert_called_once_with(
        ["Bar.addon64", "Foo.asi"])
    bar.success.assert_not_called()
    bar.warning.assert_not_called()  # no "ASI loader missing" either
    assert not (packages / "bin64").exists()


def test_the_warning_lists_each_file_once(tmp_path, _english):
    pytest.importorskip("pytestqt")
    from cdumm.gui.fluent_window import CdummWindow
    with patch("cdumm.gui.fluent_window.InfoBar") as bar:
        CdummWindow._warn_asi_unsupported(
            SimpleNamespace(), ["a/Foo.asi", "b/Foo.asi", "Bar.addon64"])
    kw = bar.warning.call_args.kwargs
    assert kw["title"] == tr("asi.macos_unavailable_title")
    assert kw["content"] == tr("asi.macos_skipped", names="Bar.addon64, Foo.asi")
    assert "Bar.addon64, Foo.asi" in kw["content"]


def test_the_mixed_zip_copy_is_guarded():
    """The post-import path checks the game first, so nothing is gathered
    or installed there and the skipped plugins are named."""
    src = SRC.read_text(encoding="utf-8")
    install = src.find("_asi_mgr.install(_stage)")
    guard = src.rfind("if not asi_supported(self._game_dir):", 0, install)
    assert install != -1 and guard != -1
    between = src[guard:install]
    assert "self._warn_asi_unsupported(" in between and "else:" in between


def test_every_install_site_in_the_window_is_covered():
    """Each GUI call into an ASI install either checks asi_supported first
    or handles AsiUnsupportedError / passes on_refused."""
    src = SRC.read_text(encoding="utf-8")
    calls = [i for i in range(len(src))
             if src.startswith("install_companion_asis(", i)]
    assert len(calls) == 4
    for i in calls:
        assert "on_refused=self._warn_asi_unsupported" in src[i:i + 200], (
            src[i:i + 200])
    assert "except AsiUnsupportedError:" in src
    assert src.count("asi_supported(self._game_dir)") == 3


# ── review follow-ups ────────────────────────────────────────────────────


def test_loose_loader_names_reads_folders_and_zips(tmp_path):
    import zipfile
    mod = _asi_mod(tmp_path / "mod")
    assert AsiManager.loose_loader_names(mod) == ["Bar.addon64", "Foo.asi"]
    z = tmp_path / "CoolMod-123-1-0.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("CoolMod/CoolMod.asi", b"MZ")
        zf.writestr("CoolMod/CoolMod.ini", "[a]\n")
        zf.writestr("fx/EffectX.addon64", b"MZ")
    assert AsiManager.loose_loader_names(z) == ["CoolMod.asi", "EffectX.addon64"]
    assert AsiManager.loose_loader_names(tmp_path / "missing.zip") == []


def _staged(tmp_path: Path) -> list[str]:
    d = tmp_path / "deltas" / "_asi_staging" / "abc"
    d.mkdir(parents=True)
    out = []
    for n in ("Foo.asi", "Foo.ini"):
        (d / n).write_bytes(b"x")
        out.append(str(d / n))
    return out


def test_a_bare_asi_archive_is_an_error_on_macos_and_leaves_nothing(tmp_path):
    from cdumm.engine.import_handler import ModImportResult, _bare_loose_loader_result
    packages = _mac_game(tmp_path / "Crimson Desert")
    staged = _staged(tmp_path)
    r = ModImportResult("Foo")
    r.error, r.asi_staged = "no recognized content", list(staged)
    _bare_loose_loader_result(r, staged, packages)
    assert r.error.startswith("Not installed: Foo.asi.")
    assert "into bin64" not in r.error
    assert r.info is None and r.asi_staged == []
    assert not Path(staged[0]).parent.exists()


def test_a_bare_asi_archive_still_imports_on_windows(tmp_path):
    from cdumm.engine.import_handler import ModImportResult, _bare_loose_loader_result
    game = _win_game(tmp_path / "game")
    staged = _staged(tmp_path)
    r = ModImportResult("Foo")
    r.error, r.asi_staged = "no recognized content", list(staged)
    _bare_loose_loader_result(r, staged, game)
    assert r.error is None
    assert r.info.startswith("Imported 2 loose loader file(s) into bin64 (asi, ini).")
    assert r.asi_staged == staged and Path(staged[0]).exists()


def test_every_bare_archive_route_uses_the_helper():
    src = (SRC.parents[1] / "engine" / "import_handler.py").read_text(encoding="utf-8")
    assert src.count("_bare_loose_loader_result(") == 4  # def + 7z, rar, zip
    assert src.count('"into bin64 ("') == 1


def test_the_skip_message_makes_no_claim_about_the_rest_of_the_mod():
    """A pure-ASI drop imports nothing else, so the message can't say the
    rest imported; mixed mods report their other content themselves."""
    import json
    tdir = SRC.parents[1] / "translations"
    for lang in ("en", "de"):
        text = json.loads((tdir / f"{lang}.json").read_text(encoding="utf-8"))[
            "asi.macos_skipped"]
        for phrase in ("imports as usual", "wie gewohnt importiert"):
            assert phrase not in text, lang
