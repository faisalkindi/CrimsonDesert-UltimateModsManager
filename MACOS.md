# Running CDUMM on macOS

Native macOS support, no Wine. Crimson Desert ships a real macOS build,
so CDUMM reads and writes mod files directly inside the
`Crimson Desert.app` bundle on the host filesystem. Apple Silicon
only — Crimson Desert macOS doesn't run on Intel.

> **Game 2.04 / 2.06:** CDUMM can't install mods on game 2.04 or newer yet,
> on macOS or anywhere else (archive installation is tracked in
> [#458](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/issues/458)).
> The Game Data tab reads all 137 tables on 2.04 and all 135 base tables on
> 2.06 (read-only), and the Format 3 engine supports same-size value writes
> into 131 pinned 2.06 tables. See the note at the top of the
> [README](README.md) for details.

## Install — recommended

Download `CDUMM-<version>-macos-arm64.dmg` from the
[Releases](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases)
page, double-click to mount, drag `CDUMM.app` into `/Applications`.

**First launch — two macOS permission steps**:

1. **Gatekeeper**: macOS will refuse to open the app with "Apple
   cannot check it for malicious software" — the build is ad-hoc
   signed (no Apple Developer ID). Right-click `CDUMM.app` → Open →
   Open. The prompt only appears once; subsequent launches are
   silent. If you prefer to skip the right-click dance entirely:

   ```bash
   xattr -dr com.apple.quarantine /Applications/CDUMM.app
   ```

2. **App Management** (macOS Sonoma 14+ / Sequoia 15+ / 26+):
   modding Crimson Desert means CDUMM has to write inside
   `Crimson Desert.app`'s bundle. Apps launched from Finder need
   *App Management* permission to do that, and the first launch
   will appear to do nothing (CDUMM exits silently because SQLite
   gets EPERM on its database file).
   - Open **System Settings → Privacy & Security → App Management**.
   - Toggle **CDUMM** on. (It only appears in the list after CDUMM
     has tried to launch at least once.)
   - Re-open CDUMM. It should now boot all the way to the welcome
     wizard.

   *Why this happens*: macOS sandboxes Finder-launched apps by
   default and blocks writes into other `.app` bundles unless the
   user explicitly grants permission. Run-from-source via
   `python -m cdumm.main` doesn't trigger this because the terminal
   is already exempt from App Management TCC.

## Install — from source

For development, or if you want to run an unreleased branch. Homebrew
Python on macOS is PEP 668 "externally-managed", so everything below
runs inside a venv. (The `build-macos.sh` script bails out with a
helpful message if you forget — don't `--break-system-packages`, that
way lies a corrupted Homebrew Python.)

```bash
# 1. Toolchain (one-time)
brew install python@3.13 rust sevenzip unar

# 2. Clone + venv
git clone https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager.git
cd CrimsonDesert-UltimateModsManager
python3 -m venv .venv
source .venv/bin/activate

# 3. Install CDUMM (deps come along)
python3 -m pip install -e .

# 4. Build + install the native Rust extension
python3 -m pip install maturin
( cd native && python3 -m maturin build --release )
python3 -m pip install native/target/wheels/cdumm_native-*.whl

# 5. Run
python3 -m cdumm.main
```

To build a `.app` and `.dmg` from source the same way CI does:

```bash
source .venv/bin/activate         # if not already active
./scripts/build-macos.sh           # → dist/CDUMM.app + dist/CDUMM-<version>-macos-arm64.dmg
./scripts/build-macos.sh --no-dmg  # skip the .dmg if you only want the .app
./scripts/build-macos.sh --no-wheel # skip Rust rebuild (cdumm_native already installed)
```

**For game 2.04 and newer, build with the runtime plugin.** The script leaves
the macOS runtime plugin (`libCdummRuntime.dylib`) out unless
`CDUMM_MACOS_RUNTIME=1` is set. A `.app` built without it can't install mods
on game 2.04+: Settings > Game doesn't offer "Install mods on game 2.04+
through the CDUMM runtime plugin", and Apply stops with a message instead. To
include it:

```bash
CDUMM_MACOS_RUNTIME=1 ./scripts/build-macos.sh
```

The log then shows `Building libCdummRuntime.dylib`, and the plugin ends up
inside the `.app`; without the variable it shows `Skipping
libCdummRuntime.dylib (CDUMM_MACOS_RUNTIME is not 1)`. The plugin is built
with Cargo, which the `brew install rust` in step 1 provides. The options
combine, e.g. `CDUMM_MACOS_RUNTIME=1 ./scripts/build-macos.sh --no-dmg`.

The script auto-installs `maturin`, `pyinstaller`, and CDUMM itself into
the active venv if any of them are missing, so step 4 above is optional
when you just want a `.app`.

The first launch shows the welcome wizard. Pick your
`Crimson Desert.app` (CDUMM finds its `packages/` directory
automatically, inside the bundle or next to it) — or let
auto-detect locate it under `~/Games`, `~/Applications`,
`/Applications`, or your Steam library at
`~/Library/Application Support/Steam/steamapps/common/`.

## What is and isn't supported

| Feature                                 | macOS |
|-----------------------------------------|-------|
| PAZ mods (drag-drop import + apply)     | ✓ |
| `.json` byte-patch mods                 | ✓ |
| `.field.json` field-name mods           | ✓ |
| `.dds` texture mods                     | ✓ |
| `.bnk` Wwise soundbank mods             | ✓ |
| `.bsdiff` / `.xdelta` binary patches    | ✓ |
| Multi-variant pickers, configurable mods | ✓ |
| Mod conflict detection + load order     | ✓ |
| Game Update Recovery banner             | ✓ |
| Find Culprit (auto-bisect crash search) | ✓ — bisection classifies each round from whether the game process appears and survives (via `psutil`), not from Windows crash dumps. Detects the Proton/Wine `CrimsonDesert.exe` and the native macOS Steam `CrimsonDesert_Steam` process (#299). |
| ASI plugins                             | Not possible — ASI is a Win32-only proxy DLL format. The page is hidden on macOS. |
| `nxm://` Mod Manager Download buttons   | Windows and Linux only for now — `CDUMM.app` now has a `CFBundleIdentifier`, but `LSSetDefaultHandlerForURLScheme` registration is not wired up yet (see [What's next](#whats-next)). |
| RAR archive import                      | Works out-of-box on most macOS systems via the built-in `/usr/bin/bsdtar`. RAR5 archives with v6 compression need `unar` (`brew install unar`) — the open-source `sevenzip` formula doesn't ship RARLAB's codec, so it can't decode v6 RAR5 files. CDUMM tries 7z, then unar, then bsdtar in sequence. |

## Where CDUMM stores its data

| Path                                                         | What           |
|--------------------------------------------------------------|----------------|
| `~/Library/Application Support/cdumm/`                       | Per-user state (log, single-instance lock, game-dir pointer, welcome-wizard marker) |
| `<Crimson Desert.app>/Contents/Resources/packages/CDMods/`   | Mod database, vanilla backups, deltas, sources, overlay |

On a release that keeps `packages/` next to the `.app` (see
[Game directory](#game-directory)), `CDMods/` is in that `packages/`
folder, outside the bundle.

Putting `CDMods/` inside the `.app` bundle invalidates the bundle's
code signature. macOS does not re-verify a previously-launched
unsigned app on subsequent launches, so the game still runs — but if
you ever need to re-verify or re-sign the app, take a backup of
`CDMods/` first and copy it back afterwards.

## Game directory

Auto-detect scans:

- `~/Library/Application Support/Steam/steamapps/common/`
  (parses `libraryfolders.vdf` for additional library locations)
- `~/Games/`
- `~/Applications/`
- `/Applications/`

For each location it looks for a `.app` bundle with "Crimson" in its
name, one folder down as well (Steam installs it as
`Crimson Desert/CrimsonDesert_Steam.app`),
and validates the install by checking its PAZ layout (`0008/0.paz` and
`meta/0.papgt` exist). The PAZ data is normally inside the bundle at
`Contents/Resources/packages/`. Some Steam releases put a `packages/`
folder next to the `.app` instead, and from v3.17.14 CDUMM accepts that
too (#463). The Windows-only `bin64/CrimsonDesert.exe`
check does not apply on macOS — the native Mac build doesn't ship a
Windows executable.

## Game launch

For Steam installs, the "Launch Game" button (and `cdumm launch-game`) always
launches through Steam via `open steam://rungameid/<APP_ID>` so Steam's DRM /
ownership check passes and Steam runs the game's Launch Options (calling
`open` directly on a Steam-installed `.app` aborts with "Steam needs to be
running", and starting the game binary outside Steam while Steam runs crashes
it at startup). CDUMM counts a game as a Steam install when its folder path
contains `steamapps` or its game binary is Steam's `CrimsonDesert_Steam` (a
game folder reached through a symlink, say). For non-Steam standalone `.app`
bundles, CDUMM calls
`open <Crimson Desert.app>`, falling back to the `steam://rungameid/<APP_ID>`
URI if no `.app` bundle is found above the saved game directory.

### Runtime plugin and Steam Launch Options (game 2.04+)

This needs a CDUMM build that includes `libCdummRuntime.dylib`. A build
without it doesn't show the setting below; to build one with it, see
`CDUMM_MACOS_RUNTIME=1` in [Install — from source](#install--from-source).

With "Install mods on game 2.04+ through the CDUMM runtime plugin" on, Apply
installs `libCdummRuntime.dylib` and writes `launch.sh` in
`<Crimson Desert>/packages/cdumm/`. Steam loads the plugin only when its Launch
Options run that script. Click Settings > Game > "Copy Launch Options" (it is
offered once `launch.sh` exists), then replace everything in Steam > Crimson
Desert > Properties > General > Launch Options with it: Steam runs the line's
first word, so anything put before it stops `launch.sh` from running. It looks
like this:

```
"/Users/<you>/Library/Application Support/Steam/steamapps/common/Crimson Desert/packages/cdumm/launch.sh" %command%
```

- Steam on macOS runs the first word of the line as a program, so the older
  line `DYLD_INSERT_LIBRARIES='.../libCdummRuntime.dylib' %command%` fails
  with "OS Error 260". Replace it with the line above. Settings and Launch
  Game say so when they find it.
- `launch.sh` starts the game with the plugin when `libCdummRuntime.dylib` is
  there and without it when it isn't (or when the folder path has a `:`,
  which `DYLD_INSERT_LIBRARIES` can't hold), and logs one line per launch to
  `launch.log` next to it. It only starts the game, so it is safe to keep.
  Apply rewrites it when an older CDUMM wrote it.
- Revert never deletes `launch.sh`. "Remove runtime plugin" deletes the dylib
  and keeps `launch.sh`, saying why, while any Steam account's Launch Options
  name it, while Steam is running (Steam may only save a line pasted since it
  started when it closes), or when it can't read Steam's settings: Steam can't
  start the game while the line names a file that isn't there ("OS Error
  260"). To remove it too, delete the line in Steam, quit Steam, then use
  Remove again.
- Steam keeps Launch Options per account. When one account's line starts the
  game through `launch.sh` and another's can't, Launch Game names the other
  account and launches anyway.
- The Steam overlay doesn't show when the game starts this way: `/bin/sh` is a
  protected binary, so macOS drops Steam's own `DYLD_INSERT_LIBRARIES` (its
  overlay) when Steam runs the script.
- CDUMM never starts the game with `DYLD_INSERT_LIBRARIES` itself; a non-Steam
  `.app` opened by Launch Game starts without the plugin.

## Troubleshooting

**"This app cannot be opened" the first time CDUMM modifies the .app**
macOS refuses to launch newly-unsigned apps via Gatekeeper. After
the first apply, right-click `Crimson Desert.app` → Open → Open. The
prompt appears once; after that the game launches normally.

**Crimson Desert reports "missing files" after applying mods**
CDUMM's vanilla backups are atomic but Apple's launch services
sometimes cache the bundle's executable hashes. Quit Crimson Desert,
wait 30 seconds, and relaunch. If the message persists, click
**Fix Everything** in CDUMM to restore the vanilla state.

**Slow hashing / batch imports when running from source (`cdumm_native` missing)**
The prebuilt `.dmg` bundles `cdumm_native`, and `./scripts/build-macos.sh`
builds it automatically. When running from source without building `native/`,
CDUMM automatically falls back to pure-Python LZ4 / ChaCha20 / hashing paths —
everything still works, just slower. To enable the Rust accelerator, run the
`maturin build` + `pip install` steps in the source install guide above.

**The .app exits silently on first launch with no error window**
You missed the App Management permission step above. Open
**System Settings → Privacy & Security → App Management** and
toggle **CDUMM** on, then re-launch. The crash log at
`~/Library/Application Support/cdumm/crash-pre-qt.log` will show
`sqlite3.OperationalError: unable to open database file` —
that's macOS denying CDUMM write access to the game's `.app`
bundle.

**Old mod source paths point at `Z:\` (Windows VM holdover)**
If you previously ran CDUMM in a Windows VM with the macOS host
mounted as `Z:\`, your existing `cdumm.db` has source paths that
look like `Z:\Games\Crimson Desert.app\...`. Native CDUMM can't
resolve those. The mod rows still load and apply (the deltas are
already on disk), but reimport-from-source and "open source folder"
won't work for those rows. Re-drop the original archive on top of
the existing card to relink.

## Common issues

**App appears to launch but no GUI shows.**
macOS blocks Finder-launched apps from writing into other `.app`
bundles unless you grant App Management permission. CDUMM needs this
to write mod overlays into `Crimson Desert.app`. Open
**System Settings → Privacy & Security → App Management** and toggle
CDUMM on. If CDUMM doesn't appear in the list, click **+** and add it
manually. (See goodygoosey / Harlo75 reports on Nexus #2253.)

**App is stuck in a broken state — won't launch even after granting permission.**
If a previous CDUMM run crashed mid-startup it can leave a stale
state directory behind. Quit CDUMM if it's running, then:

```bash
rm -rf "$HOME/Library/Application Support/cdumm"
```

Re-launch CDUMM and run through the welcome wizard again. Your mods
themselves live in `Crimson Desert.app/Contents/Resources/packages/CDMods/`
and aren't affected. (CptUndies workaround on Nexus #2253.)

**Gatekeeper warning: "Apple cannot check it for malicious software."**
The .dmg is ad-hoc signed (no Apple Developer ID — it's a free
project). On the first run, right-click `CDUMM.app` → Open → Open.
Or run once:

```bash
xattr -dr com.apple.quarantine /Applications/CDUMM.app
```

## What's next

- **Notarisation**: would suppress the first-launch Gatekeeper prompt
  but requires a paid Apple Developer ID. Tracked but no concrete
  plan; ad-hoc signing is the realistic compromise for a free tool.
- **`nxm://` URL scheme handler** via
  `LSSetDefaultHandlerForURLScheme`. Now possible because the .app
  has a real `CFBundleIdentifier`; the runtime registration code in
  `cdumm/engine/nxm_handler.py` would grow a macOS branch parallel
  to the Windows registry path.
