# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the macOS build of Crimson Desert Ultimate Mods
# Manager. Parallel to ``cdumm.spec`` (Windows), the Windows spec stays
# untouched. Differences from the Windows build:
#
#   * Drops ``cdumm.ico`` (Windows tray icon, replaced by ``cdumm.icns``).
#   * Drops the ASI loader payload (``asi_loader/winmm.dll``), ASI is
#     a Win32-only mod format and the page is hidden from the macOS
#     navigation at runtime.
#   * Drops the vendored ``crimson_rs`` Windows ``.pyd``; the loader at
#     ``engine/crimson_rs_loader.py`` returns ``None`` gracefully when
#     the binary fails to import. The pure-Python ``skillinfo_parser.py``
#     sidecar IS bundled so skill mods work on macOS too.
#   * Includes ``cdumm_native`` as a ``.so`` (Apple Silicon ARM64).
#     Built separately by ``scripts/build-macos.sh`` via maturin.
#   * Wraps the EXE in a ``BUNDLE(...)`` so PyInstaller emits a
#     ``CDUMM.app`` directory rather than a bare binary.
#   * Pins ``target_arch='arm64'`` because Crimson Desert macOS is
#     Apple-Silicon-only and shipping a universal2 binary would just
#     bloat the download for users who can't run the game anyway.
#
# The icon (`cdumm.icns`) is generated at build time by
# ``scripts/build-macos.sh`` from ``assets/cdumm-logo.png`` (1024x1024).
# The script must run before this spec.

import importlib.util
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files

# Read CDUMM's version so the same string lands in CFBundleVersion +
# CFBundleShortVersionString. Keeps the `.app`'s "About this Mac" /
# Spotlight metadata in sync with the in-app About page.
_src_root = os.path.join(os.path.abspath(os.path.dirname(SPEC)), 'src')
sys.path.insert(0, _src_root)
from cdumm import __version__ as VERSION  # noqa: E402

# cdumm_native Rust extension. On macOS the artifact is a ``.so``
# (despite the name, Python uses .so on POSIX regardless of dlopen
# semantics). maturin build --release puts it at
# native/target/wheels/, but `pip install` of that wheel into the
# build environment lands the .so under
# site-packages/cdumm_native/, which find_spec resolves below.
_native_spec = importlib.util.find_spec('cdumm_native')
_native_binaries = []
if _native_spec and _native_spec.submodule_search_locations:
    _native_dir = _native_spec.submodule_search_locations[0]
    for f in os.listdir(_native_dir):
        if f.endswith('.so'):
            _native_binaries.append(
                (os.path.join(_native_dir, f), 'cdumm_native'))
elif _native_spec and _native_spec.origin:
    _native_binaries.append((_native_spec.origin, '.'))

# qfluentwidgets resources (icons, stylesheets, compiled Qt resources)
_qfw_datas = collect_data_files('qfluentwidgets')

# qframelesswindow, collect everything (binaries, datas, hidden imports)
_qflw_datas, _qflw_binaries, _qflw_hiddenimports = collect_all(
    'qframelesswindow')

# certifi cacert.pem, bundled so cdumm.engine.ssl_ctx can build a fresh
# SSL context at runtime instead of trusting Python's frozen CA store
# (GitHub #175 / #178 / #179: CERTIFICATE_VERIFY_FAILED). Mirrors the
# Windows spec.
_certifi_datas = collect_data_files('certifi')

# Vendored pure-Python skillinfo_parser.py (MPL-2.0) plus its license,
# loaded lazily by cdumm.engine.skill_writer. Mirrors cdumm.spec.
_skill_parser_datas = []
_skill_parser_py = os.path.join('src', 'cdumm', '_vendor',
                                'skillinfo_parser.py')
if os.path.isfile(_skill_parser_py):
    _skill_parser_datas.append((_skill_parser_py, 'cdumm/_vendor'))
_skill_parser_lic = os.path.join('src', 'cdumm', '_vendor',
                                 'skillinfo_parser_LICENSE_MPL2')
if os.path.isfile(_skill_parser_lic):
    _skill_parser_datas.append((_skill_parser_lic, 'cdumm/_vendor'))


# All shipped 2.06+ write policy files (2.06.json, 2.06.1.json, ...).
import glob as _glob
_writable_policy_datas = [
    (f, 'schemas/layouts/writable')
    for f in sorted(_glob.glob(os.path.join('schemas', 'layouts', 'writable', '*.json')))
]

# Maps of the older versions of each table (cdumm.engine.older_tables).
_older_table_datas = [
    (f, 'schemas/older')
    for f in sorted(_glob.glob(os.path.join('schemas', 'older', '*.zip')))
]

# Native macOS ARM64 runtime plugin (libCdummRuntime.dylib), built by
# scripts/build-macos.sh for signed game 2.06+ loose-file serving via
# DYLD_INSERT_LIBRARIES. Bundled only if present: build-macos.sh builds it
# only with CDUMM_MACOS_RUNTIME=1 (tester builds) and removes it otherwise,
# and a .app without it hides the runtime route on macOS.
_runtime_plugin_binaries = []
_rt_dylib = os.path.join('runtime', 'cdumm_runtime', 'dist', 'libCdummRuntime.dylib')
if os.path.isfile(_rt_dylib):
    _runtime_plugin_binaries.append((_rt_dylib, 'runtime'))


a = Analysis(
    ['src/cdumm/main.py'],
    pathex=['src'],
    binaries=_native_binaries + _qflw_binaries + _runtime_plugin_binaries,
    datas=[
        ('src/cdumm/translations', 'cdumm/translations'),
        ('schemas/pabgb_complete_schema.json', 'schemas'),
        ('schemas/pabgb_type_overrides.json', 'schemas'),
        ('schemas/layouts/2.04.08.json', 'schemas/layouts'),
        ('schemas/layouts/2.06.json', 'schemas/layouts'),
        ('schemas/layouts/2.07.json', 'schemas/layouts'),
        ('schemas/layouts/2.07.02.json', 'schemas/layouts'),
        ('schemas/refs/2.07.02.json.gz', 'schemas/refs'),
        ('schemas/drift/2.07.02.json.gz', 'schemas/drift'),
        ('schemas/NOTICE', 'schemas'),
        # steam_fetch: game version -> Steam build/manifest ids
        ('schemas/steam_builds.json', 'schemas'),
        ('field_schema/README.md', 'field_schema'),
        ('field_schema/skill.json', 'field_schema'),
        ('field_schema/storeinfo.json', 'field_schema'),
        ('assets/fonts/Oxanium-VariableFont_wght.ttf', 'assets/fonts'),
        ('assets/cdumm-logo.png', 'assets'),
        ('assets/cdumm-logo-light.png', 'assets'),
        ('assets/cdumm-logo-dark.png', 'assets'),
        ('assets/store-steam.svg', 'assets'),
        ('assets/store-xbox.svg', 'assets'),
        ('assets/store-epic.svg', 'assets'),
        ('assets/store-steam-white.svg', 'assets'),
        ('assets/store-xbox-white.svg', 'assets'),
        ('assets/store-epic-white.svg', 'assets'),
        # The game's look (scripts/draw_look_art.py makes these)
        ('assets/look/emblem.png', 'assets/look'),
        ('assets/look/empty-dark.png', 'assets/look'),
        ('assets/look/empty-light.png', 'assets/look'),
        ('assets/look/splash.png', 'assets/look'),
    ] + _writable_policy_datas + _older_table_datas + _skill_parser_datas + _qfw_datas + _qflw_datas + _certifi_datas,
    hiddenimports=[
        # Fetching old game versions' tables from Steam (imported lazily).
        'cdumm.steam_fetch',
        'cdumm.steam_fetch.auth',
        'cdumm.steam_fetch.bank',
        'cdumm.steam_fetch.builds',
        'cdumm.steam_fetch.cm',
        'cdumm.steam_fetch.depot',
        'cdumm.steam_fetch.errors',
        'cdumm.steam_fetch.fetcher',
        'cdumm.steam_fetch.net',
        'cdumm.steam_fetch.offers',
        'cdumm.steam_fetch.pb',
        'cdumm.steam_fetch.plan',
        'cdumm.steam_fetch.redact',
        'cdumm.steam_fetch.session',
        'cdumm.steam_fetch.waits',
        'cdumm.gui.steam_fetch_dialog',
        # What it uses: the QR code, the credential store, zstd.
        'segno', 'keyring', 'keyring.backends', 'keyring.backends.fail',
        'keyring.backends.macOS', 'keyring.backends.macOS.api',
        'compression.zstd',
        'sqlite3',
        '_sqlite3',
        'cdumm.gui.notifications',
        'cdumm.gui.accent',
        'cdumm.gui.ui_scale',
        # The look: imported inside functions, as the classic one needs none
        'cdumm.gui.look',
        'cdumm.gui.look.art',
        'cdumm.gui.look.badge',
        'cdumm.gui.look.faces',
        'cdumm.gui.look.fonts',
        'cdumm.gui.look.paint',
        'cdumm.gui.look.parts',
        'cdumm.gui.look.plain',
        'cdumm.gui.look.recolour',
        'cdumm.gui.look.skin',
        'cdumm.gui.look.tokens',
        'cdumm.engine.game_pictures',
        'PySide6.QtSvg',
        'cdumm.cli',
        'cdumm.platform',
        'cdumm.worker_process',
        'cdumm.gui.setup_dialog',
        'cdumm.gui.conflict_view',
        'cdumm.gui.conflicts_dialog',
        'cdumm.gui.bug_report',
        # v3 Fluent UI
        'cdumm.gui.fluent_window',
        'cdumm.gui.pages.mods_page',
        'cdumm.gui.pages.asi_page',
        'cdumm.gui.pages.activity_page',
        'cdumm.gui.pages.about_page',
        'cdumm.gui.pages.settings_page',
        'cdumm.gui.pages.tool_page',
        'cdumm.gui.components.mod_card',
        'cdumm.gui.components.summary_bar',
        'cdumm.gui.components.config_panel',
        'cdumm.gui.components.drop_overlay',
        'cdumm.gui.import_context',
        'cdumm.gui.recovery_flow',
        'cdumm.engine.recovery_candidates',
        'cdumm.engine.compiled_merge',
        'cdumm.engine.mod_dedup',
        # PySide6-Fluent-Widgets + dependencies
        'qfluentwidgets',
        'qfluentwidgets._rc',
        'qfluentwidgets._rc.resource',
        'qfluentwidgets.common',
        'qfluentwidgets.components',
        'qfluentwidgets.window',
        'qframelesswindow',
        'qframelesswindow._rc',
        'qframelesswindow._rc.resource',
        'darkdetect',
        'xxhash', 'xxhash._xxhash',
        'cdumm_native',
        'cdumm.engine.snapshot_manager',
        'cdumm.engine.delta_engine',
        'cdumm.engine.import_handler',
        'cdumm.engine.conflict_detector',
        'cdumm.engine.apply_engine',
        'cdumm.engine.mod_manager',
        'cdumm.archive.transactional_io',
        'cdumm.archive.hashlittle',
        'cdumm.archive.papgt_manager',
        'cdumm.archive.format_parsers.base',
        'cdumm.archive.format_parsers.pabgb_parser',
        'cdumm.archive.format_parsers.paac_parser',
        'cdumm.archive.format_parsers.pamt_parser',
        'cdumm.archive.format_parsers.characterinfo_full_parser',
        'cdumm.semantic',
        'cdumm.semantic.changeset',
        'cdumm.semantic.parser',
        'cdumm.semantic.differ',
        'cdumm.semantic.merger',
        'cdumm.semantic.engine',
        'cdumm.archive.paz_parse',
        'cdumm.archive.paz_crypto',
        'cdumm.archive.paz_repack',
        'cdumm.engine.crimson_browser_handler',
        'cdumm.engine.json_patch_handler',
        'cdumm.engine.xml_patch_handler',
        'cdumm.engine.variant_handler',
        'cdumm.engine.language',
        'cdumm.engine.texture_mod_handler',
        # PIL DDS texture decode for the Game Data preview — name the core
        # codec + DDS plugin so the build actually bundles them (Pillow
        # registers plugins lazily, which PyInstaller can miss).
        'PIL', 'PIL.Image', 'PIL.ImageFile', 'PIL.DdsImagePlugin',
        # Qt3D for the Game Data texture 3D preview (sphere/cube). The
        # PySide6 hook bundles the Qt3D frameworks + plugins once these are
        # imported (and not excluded); QtOpenGL is what Qt3DRender renders
        # through. Matches cdumm.spec.
        'PySide6.Qt3DCore', 'PySide6.Qt3DRender', 'PySide6.Qt3DExtras',
        'PySide6.Qt3DInput', 'PySide6.Qt3DLogic', 'PySide6.Qt3DAnimation',
        'PySide6.QtOpenGL',
        # Qt Multimedia, the Game Data preview plays .mp4 clips inline. Listed
        # explicitly because the import is lazy/guarded, which PyInstaller's
        # static analysis can miss. QtMultimediaWidgets (the QVideoWidget)
        # links QtOpenGLWidgets, and QtMultimedia links QtSpatialAudio, so
        # name both: cdumm.spec copies their DLLs by hand, here the hook
        # collects the frameworks once the modules are imported.
        'PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets', 'PySide6.QtNetwork',
        'PySide6.QtOpenGLWidgets', 'PySide6.QtSpatialAudio',
        'cdumm.archive.pathc_handler',
        'cdumm.engine.mod_health_check',
        # Imported by the GUI even though the page is hidden on macOS , 
        # the AsiManager class is still referenced at module load time
        # via cdumm.gui.fluent_window. Excluding it crashes startup.
        'cdumm.asi.asi_manager',
        'cdumm.storage.database',
        'cdumm.storage.config',
        'cdumm.storage.game_finder',
        'cdumm.gui.splash',
        'cdumm.gui.profile_dialog',
        'cdumm.gui.welcome_wizard',
        'cdumm.engine.self_update',
        'cdumm.engine.update_checker',
        'cdumm.engine.version_detector',
        'cdumm.engine.profile_manager',
        'cdumm.engine.mod_list_io',
        'cdumm.gui.changelog',
        'cdumm.gui.preset_picker',
        'cdumm.engine.activity_log',
        'cdumm.engine.binary_search',
        'cdumm.engine.nexus_api',
        'cdumm.engine.ssl_ctx',
        'certifi',
        'cdumm.engine.game_monitor',
        'cdumm.engine.launcher',
        'cdumm.gui.binary_search_dialog',
        'py7zr',
        # XML XPath patch support (JMM XmlPatchApplier parity)
        'lxml',
        'lxml.etree',
        # PrivateBin upload for bug reports
        'privatebin',
        'privatebin._core',
        'privatebin._crypto',
        'privatebin._enums',
        'privatebin._errors',
        'privatebin._models',
        'privatebin._utils',
        'privatebin._version',
        'privatebin._wrapper',
        'base58',
        'msgspec',
        'msgspec.json',
        'httpx',
        'cryptography.hazmat.primitives.ciphers.aead',
        'cryptography.hazmat.primitives.kdf.pbkdf2',
        'cryptography.hazmat.backends',
        # macOS uses psutil for the cross-platform _check_game_running
        # branch (the Windows build uses ctypes.windll.psapi instead).
        # Listing it here matches the Windows runtime dep, psutil is
        # already in pyproject.toml so PyInstaller picks it up
        # automatically, but the explicit hidden-import is defensive.
        'psutil',
        # websocket-client (imported as `websocket`) for Nexus SSO login.
        # Without these explicit imports, PyInstaller can miss the package
        # entirely (it's imported lazily inside cdumm.engine.nexus_sso) and
        # SSO login surfaces "The 'websocket-client' Python package is
        # required". Matches the Windows spec (GitHub #113).
        'websocket',
        'websocket._app',
        'websocket._core',
        'websocket._exceptions',
        'websocket._handshake',
        'websocket._http',
        'websocket._socket',
        'websocket._url',
        'websocket._utils',
    ] + _qflw_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # PySide6 modules not used by CDUMM (only QtCore/QtGui/QtWidgets/QtSvg needed)
        'PySide6.QtWebEngine', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineCore',
        # Qt3D IS used, the Game Data texture 3D preview (sphere/cube). Do NOT
        # exclude Qt3DCore/Render/Input/Extras or the preview reports
        # "3D preview unavailable: No module named 'PySide6.Qt3DExtras'".
        # QtMultimedia + QtMultimediaWidgets KEPT, the Game Data preview plays
        # .mp4 clips inline through them.
        'PySide6.QtCharts',
        'PySide6.QtQuick', 'PySide6.QtQml', 'PySide6.QtBluetooth',
        'PySide6.QtPositioning', 'PySide6.QtSensors', 'PySide6.QtSerialPort',
        'PySide6.QtRemoteObjects', 'PySide6.QtNfc',
        # QtOpenGL kept (Qt3DRender renders through it). QtOpenGLWidgets KEPT
        # too, QtMultimediaWidgets (the .mp4 QVideoWidget) links it.
        # QtNetwork KEPT, PySide6's QtMultimedia binding declares QtNetwork as a
        # dependency and imports it, so excluding it breaks .mp4 playback with
        # "could not import module 'PySide6.QtMultimedia'".
        'PySide6.QtDataVisualization', 'PySide6.QtGraphs',
        'PySide6.QtAxContainer', 'PySide6.QtDesigner',
        'PySide6.QtHelp', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets',
        'PySide6.QtQuick3D',
        # QtShaderTools KEPT, Qt3D's RHI render plugin links it. QtSpatialAudio
        # KEPT, QtMultimedia links it.
        'PySide6.QtHttpServer',
        'PySide6.QtTest', 'PySide6.QtDBus', 'PySide6.QtConcurrent',
        # scipy/numpy, only needed for acrylic blur (disabled)
        'scipy', 'numpy', 'numpy.core', 'numpy.linalg',
        # PIL/Pillow IS used — it decodes DDS textures for the Game Data
        # preview, so it must be bundled (do NOT exclude it). Only colorthief
        # (which merely pulls PIL in transitively) is unused.
        'colorthief',
        # brotli, not used by CDUMM (transitive dep from py7zr)
        'brotli', '_brotli', 'brotlicffi',
        # cryptography used by privatebin for AES-GCM + PBKDF2. Keep minimal subset.
        'cryptography.x509', 'cryptography.fernet',
        # setuptools/pkg_resources not needed at runtime
        'setuptools', 'pkg_resources',
    ],
    noarchive=False,
)

# Strip Qt translations for languages CDUMM doesn't support (~4.4 MB win on
# Windows; on macOS Qt translations live as ``.qm`` inside Frameworks/QtCore
# Resources but the same filter pattern catches them).
_keep_langs = {
    'en', 'de', 'es', 'fr', 'ko', 'pt', 'zh', 'ar', 'it', 'pl',
    'ru', 'tr', 'ja', 'uk', 'id',
}
def _should_keep_data(name):
    if name.endswith('.qm') and 'translations' in name:
        basename = os.path.basename(name)[:-3]
        parts = basename.split('_')
        # Handle both ``<prefix>_<lang>`` (e.g. qtbase_de) and
        # ``<prefix>_<lang>_<REGION>`` (e.g. qtbase_zh_CN, qtbase_pt_BR).
        if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-1].isupper():
            lang = parts[-2]
        elif len(parts) >= 2:
            lang = parts[-1]
        else:
            lang = ''
        return lang in _keep_langs
    return True
a.datas = [d for d in a.datas if _should_keep_data(d[0])]


pyz = PYZ(a.pure)

# ── Onedir mode + BUNDLE = .app the right way ─────────────────────
# The Windows spec is onefile (single CDUMM.exe). For macOS, onefile
# inside a .app is deprecated by PyInstaller (clashes with Gatekeeper
# notarisation requirements and will become an error in PyInstaller
# v7.0). Onedir is the canonical macOS pattern: PyInstaller emits a
# directory of files, BUNDLE wraps it in a .app. The end-user
# experience is unchanged, they still see a single ``CDUMM.app`` , 
# but the internals match what Apple's tooling expects.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,    # ← onedir: COLLECT below gathers binaries/datas
    name='CDUMM',
    debug=False,
    bootloader_ignore_signals=False,
    # ``strip`` removes debug symbols from binaries; PyInstaller delegates
    # to /usr/bin/strip on macOS. Saves ~10-20 MB on the .app.
    strip=True,
    # UPX disabled, same heuristic-AV concern as Windows. macOS Gatekeeper
    # also flags UPX-packed binaries. Trade ~50% size for distribution
    # cleanliness.
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    icon='cdumm.icns',
    disable_windowed_traceback=False,
    argv_emulation=False,
    # ARM64 only. Crimson Desert macOS is Apple-Silicon-exclusive; an
    # Intel build would just bloat downloads for users who can't run
    # the game anyway. Setting target_arch is what makes maturin's
    # arm64 .so the only architecture in the .app, a universal build
    # would need both targets pre-built and ``target_arch='universal2'``.
    target_arch='arm64',
    codesign_identity=None,    # ad-hoc sign happens after PyInstaller
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=True,
    upx=False,
    upx_exclude=[],
    name='CDUMM',
)


# Wrap the COLLECT output in a macOS .app bundle. CFBundleIdentifier
# matches the repo owner's namespace (faisalkindi on GitHub). The
# Info.plist keys below are the minimum needed for a
# Gatekeeper-acceptable ad-hoc-signed .app on macOS 11+, no
# NSDocumentClass, no URL schemes, no file-type associations yet
# (those come later when nxm:// support lands).
app = BUNDLE(
    coll,
    name='CDUMM.app',
    icon='cdumm.icns',
    bundle_identifier='com.faisalkindi.cdumm',
    version=VERSION,
    info_plist={
        'CFBundleName': 'CDUMM',
        'CFBundleDisplayName': 'Crimson Desert Ultimate Mods Manager',
        'CFBundleIdentifier': 'com.faisalkindi.cdumm',
        'CFBundleVersion': VERSION,
        'CFBundleShortVersionString': VERSION,
        'CFBundleExecutable': 'CDUMM',
        'CFBundleIconFile': 'cdumm.icns',
        # macOS 15 (Sequoia) is what Crimson Desert itself requires , 
        # advertising any lower in our Info.plist would be a lie and
        # also wouldn't help, since the game can't run on older macOS.
        # Matches the Nexus page's "macOS 15 Sequoia or later" line.
        # The build script (scripts/build-macos.sh) post-processes
        # every bundled Mach-O with vtool to enforce this, without
        # that, setup-python on macos-26-arm64 ships a Python with
        # minos=26 which dyld refuses to load on Sequoia.
        'LSMinimumSystemVersion': '15.0',
        # Retina rendering, without this, Qt apps look fuzzy on HiDPI.
        'NSHighResolutionCapable': True,
        'LSApplicationCategoryType': 'public.app-category.utilities',
        'NSPrincipalClass': 'NSApplication',
        # No NSDocumentTypes / CFBundleURLTypes yet, nxm:// URL handler
        # registration is on the macOS roadmap (see MACOS.md) but needs
        # the .app to exist (which it now does) before we can register
        # via LSSetDefaultHandlerForURLScheme.
    },
)
