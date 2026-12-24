"""Headless game-launch logic, extracted from FluentWindow so the
CLI can launch the game without importing Qt.

GitHub #63 (AwkwardOrpheus, 2026-05-02): users on handheld devices
(Steam Deck, ROG Ally) want to register CDUMM as a non-Steam launcher
and press Play once instead of opening CDUMM, clicking Apply, then
clicking Play. The CLI subcommand `--launch-game` runs the apply
pipeline and then invokes this module on success.
"""
from __future__ import annotations
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def _open_uri(uri: str) -> None:
    """Open a URI via the OS default handler.

    Wrapped so tests can monkey-patch the dispatch without intercepting
    the lower-level platform-specific calls. Delegates to
    :func:`cdumm.platform.open_path`, which handles Windows
    (``os.startfile``), macOS (``open``), and Linux
    (``xdg-open`` / ``gio open``) correctly.

    Previously this used a manual ``if win32: os.startfile / else
    xdg-open`` branch, which was a latent macOS bug — ``xdg-open``
    is Linux-only and silently fails on macOS where ``open`` is the
    canonical handler. Routing through ``platform.open_path`` closes
    that gap (PR #64 review bonus sweep).
    """
    from cdumm.platform import open_path
    from cdumm import fork_policy
    if not open_path(uri) and fork_policy.enabled():
        fork_policy.refuse("CDUMM cannot launch the game yet.", event="launch_game")


def _run_exe(exe: Path, cwd: Path) -> None:
    """Spawn an executable in the given working directory."""
    subprocess.Popen([str(exe)], cwd=str(cwd))


def _find_game_exe(game_dir: Path) -> Path:
    """Locate the game executable in <game_dir>/bin64/.

    Raises FileNotFoundError if neither CrimsonDesert.exe nor the
    lowercase variant exists.
    """
    bin64 = game_dir / "bin64"
    for candidate in ["CrimsonDesert.exe", "crimsondesert.exe"]:
        exe = bin64 / candidate
        if exe.exists():
            return exe
    raise FileNotFoundError(
        f"CrimsonDesert.exe not found in {bin64}")


def _find_macos_app_bundle(game_dir: Path) -> Path | None:
    """Locate an enclosing or sibling ``.app`` bundle for a macOS install."""
    cur = game_dir
    for _ in range(5):
        if cur.suffix == ".app" and cur.exists():
            return cur
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    # Steam macOS layout (#463): packages/ sits next to Crimson Desert.app.
    if game_dir.parent.is_dir():
        for cand in sorted(game_dir.parent.glob("*.app")):
            if cand.is_dir():
                return cand
    return None


def _is_macos_steam_game(game_dir: Path) -> bool:
    """A native macOS game Steam starts, though its path doesn't name
    ``steamapps`` (say, reached through a symlink): its binary is Steam's
    ``CrimsonDesert_Steam``. Opening that ``.app`` outside Steam aborts or
    crashes the game while Steam runs."""
    from cdumm.engine.runtime_apply import is_macos_steam_game
    return is_macos_steam_game(game_dir)


def launch_game(game_dir: Path) -> None:
    """Launch Crimson Desert via the appropriate channel for the install.

    Detection order:
    1. Steam install -> ``steam://rungameid/<app_id>`` (preserves overlay/DRM;
       works on Windows, Linux, and macOS without requiring ``bin64/``). On
       macOS that includes a game whose binary is Steam's
       ``CrimsonDesert_Steam`` when its path doesn't name ``steamapps``.
    2. macOS non-Steam -> enclosing or sibling ``.app`` bundle via ``open``.
    3. Xbox install -> ``shell:AppsFolder`` URI (works for split Xbox installs
       whose PAZ root is ``Content/packages/`` without ``bin64/``).
    4. Direct exe in ``bin64/`` as fallback.

    Raises:
        FileNotFoundError: No launchable channel/executable found.
        Other exceptions propagate from the launch handler so callers
        can exit non-zero with a real error.
    """
    from cdumm.platform import IS_MACOS
    from cdumm.storage.game_finder import is_steam_install, is_xbox_install

    if is_steam_install(game_dir) or (IS_MACOS and _is_macos_steam_game(game_dir)):
        from cdumm.engine.game_monitor import get_steam_app_id
        app_id = get_steam_app_id(game_dir)
        logger.info("Launching Crimson Desert via Steam (app_id=%s)", app_id)
        _open_uri(f"steam://rungameid/{app_id}")
        return

    if IS_MACOS:
        app_bundle = _find_macos_app_bundle(game_dir)
        if app_bundle is not None:
            logger.info("Launching Crimson Desert macOS bundle: %s", app_bundle)
            _open_uri(str(app_bundle))
            return
        raise FileNotFoundError(
            f"Crimson Desert.app not found for macOS install at {game_dir}")

    if is_xbox_install(game_dir):
        logger.info("Launching Crimson Desert via Xbox shell URI")
        _open_uri(
            "shell:AppsFolder\\PearlAbyss.CrimsonDesert_8wekyb3d8bbwe!Game")
        return

    exe = _find_game_exe(game_dir)
    logger.info("Launching Crimson Desert directly: %s", exe)
    _run_exe(exe, exe.parent)
