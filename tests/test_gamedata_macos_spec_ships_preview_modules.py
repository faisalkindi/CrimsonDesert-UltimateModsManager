"""The macOS app must ship the Qt modules the Game Data preview uses.

cdumm-macos.spec used to exclude QtMultimedia, QtMultimediaWidgets, QtNetwork,
QtOpenGL(Widgets), QtSpatialAudio, QtShaderTools and Qt3D*, so on a Mac every
.mp4 said "Video playback isn't available in this build" and "View in 3D"
failed with "No module named 'PySide6.Qt3DExtras'". The Windows spec keeps and
hidden-imports them for exactly this tab. Nobody can build the .app here, so
this reads the Analysis() call of both specs and checks what they ship.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Imported by the preview: video (QtMultimedia + QtMultimediaWidgets, whose
# binding imports QtNetwork) and the texture 3D view (Qt3D, rendering through
# QtOpenGL). Both specs must hidden-import these.
HIDDEN_FOR_PREVIEW = (
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtNetwork",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput", "PySide6.QtOpenGL",
)

# Linked by the above, so neither spec may exclude them either.
LINKED = ("PySide6.QtOpenGLWidgets", "PySide6.QtSpatialAudio")


def _analysis_lists(spec: Path) -> tuple[set[str], set[str]]:
    """(excludes, hiddenimports) string literals of the spec's Analysis()."""
    tree = ast.parse(spec.read_text(encoding="utf-8"), filename=str(spec))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "Analysis"):
            kw = {k.arg: k.value for k in node.keywords}
            break
    else:
        raise AssertionError(f"no Analysis() call in {spec.name}")

    def strings(expr) -> set[str]:
        # hiddenimports is ``[...] + _qflw_hiddenimports``: keep the literals.
        return {n.value for n in ast.walk(expr)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)}

    return strings(kw["excludes"]), strings(kw["hiddenimports"])


@pytest.fixture(scope="module")
def mac():
    return _analysis_lists(ROOT / "cdumm-macos.spec")


@pytest.fixture(scope="module")
def win():
    return _analysis_lists(ROOT / "cdumm.spec")


@pytest.mark.parametrize("module", HIDDEN_FOR_PREVIEW + LINKED)
def test_mac_spec_does_not_exclude_preview_module(mac, module):
    excludes, _ = mac
    assert module not in excludes


@pytest.mark.parametrize("module", HIDDEN_FOR_PREVIEW)
def test_mac_spec_hidden_imports_preview_module(mac, module):
    _, hidden = mac
    assert module in hidden


def test_mac_spec_keeps_qt3d_render_plugin_dependency(mac):
    # Qt3D's RHI render plugin links QtShaderTools (cdumm.spec bundles the
    # DLL by hand for the same reason).
    excludes, _ = mac
    assert "PySide6.QtShaderTools" not in excludes


@pytest.mark.parametrize("module", HIDDEN_FOR_PREVIEW)
def test_windows_spec_still_ships_the_same_modules(win, module):
    # Parity anchor: the list above is what the Windows build already ships.
    excludes, hidden = win
    assert module in hidden
    assert module not in excludes
