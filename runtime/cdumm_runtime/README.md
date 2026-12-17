# CdummRuntime (`CdummRuntime.asi` / `libCdummRuntime.dylib`)

A runtime plugin for Crimson Desert **2.06 / 2.06.1 / 2.07 / 2.07.01 / 2.07.02 / 2.07.03** (Windows x64 via Ultimate ASI Loader, and
native Apple Silicon macOS ARM64 via `DYLD_INSERT_LIBRARIES`). It serves CDUMM's loose files to the
game's package loader, so a mod's file can replace (or add) a file inside the archives without
rewriting any `.paz`, `.pamt`, or the signed `meta/0.papgt`.

It is a standalone crate with **no external dependencies** — it declares the Win32 FFI (Windows)
and Darwin/Mach/dyld/POSIX FFI (macOS) functions it uses itself.

## What it does

1. **Entry point:**
   * Windows: `DllMain` starts a background init thread (skips helper processes like `crashpad_handler.exe`).
   * macOS: `__DATA,__mod_init_func` runs build gating, file verification, Mach-O locating, and
     vtable patching synchronously before `main()` starts (so early `meta/0.pathc` and table opens
     cannot race init), then spawns a background thread for the watchdog.
2. **Fail-closed build gate:**
   * Reads `bin64\cdumm\manifest.tsv` (Windows) or `<packages>/cdumm/manifest.tsv` (macOS).
   * The manifest header must match the running build and a compiled-in pin:
     * Windows (`KNOWN_BUILDS` in `src/gate.rs`): `2.06`, `2.06.1`, `2.07`, `2.07.01`, `2.07.02` and `2.07.03` (`exe_size`, `pe_timestamp`,
       `size_of_image`, and `meta\0.paver` hex).
     * macOS (`KNOWN_MACOS_BUILDS` in `src/macho.rs`): `2.06.1-macos`, `2.07-macos`, `2.07.01-macos` and `2.07.03-macos` (`exe_size`, `macho_uuid`,
       and `packages/meta/0.paver` hex).
3. **File pinning & verification:**
   * Verifies every manifest entry's size and SHA-256 (when given), refusing files >= 4 GiB.
   * Windows opens loose files via extended-length paths (`\\?\...`) and pins read-only handles
     with no write/delete sharing for the process lifetime.
   * Windows patches first and verifies after: before the patch it reads only the two `0.pathc`
     files and the metadata of each `.dds` file, so the patch is in place before the game's
     single early open of `meta/0.pathc`, however large the texture set. A verifier thread then
     opens, pins and hashes every entry, textures first; a hook that meets an entry the thread
     hasn't reached checks that entry itself first. An entry that fails is marked broken and
     every hook forwards it to the game.
   * macOS opens via `O_RDONLY | O_CLOEXEC | O_NOFOLLOW`, streams SHA-256 via `pread` on the pinned
     fd, and re-verifies `(st_dev, st_ino, st_size)` via `fstat` on every served open.
4. **RTTI (or anchor) + behavioural locator:**
   * Windows locates `pa::ResourceLoadWorker_Package` (`open`, `exists`, `getFileSize`,
     `loadResourceFileAsync`) and `pa::FileLoaderWindows` (`open`) via MSVC RTTI + code shape,
     cross-checked against `KNOWN_BUILDS`.
     2.07, 2.07.01, 2.07.02 and 2.07.03 ship without RTTI; when a class's RTTI name is absent it is found from an anchor
     string only that class loads (`loadResourceFileAsync`, `Failed to ReadFile`), the one vtable
     slot holding that function, and the vtable bounds: the nearest addresses around that slot that
     code (`lea`) or data references.
   * macOS locates `pa::ResourceLoadWorker_Package` and `pa::FileLoaderApple` (`openFile`) via
     Itanium C++ RTTI + ARM64 instruction verification, cross-checked against `KNOWN_MACOS_BUILDS`.
5. **Atomic vtable patching & fallback:**
   * Overrides those vtable slots with rollback on any error (if partial rollback leaves any slot
     patched, serving is disabled so stuck hooks pass straight through).
   * Manifest paths are served from the verified loose file via our own plain handler; every other
     path goes to the game's original function untouched. If a loose open fails at runtime, that
     entry is marked broken and all hooks forward it to the game. A `.dds` whose open fails after
     the staged `0.pathc` was served is retried once first, and a WARNING names it either way
     (if it is forwarded, the game reads its own copy against the modded header).
   * On Windows, the plugin pins its own module (`GetModuleHandleExW` PIN flag) before patching.
6. **Logging & watchdog:**
   * Logs to `bin64\cdumm\runtime.log` (Windows) or `<packages>/cdumm/runtime.log` (macOS).
   * The first line names the build: `CdummRuntime <version> (git <commit>) loaded from ...`
     (the commit is compiled in from `CDUMM_RUNTIME_GIT_COMMIT` by `build-asi.ps1` /
     `scripts/build-macos.sh`, `unknown` otherwise), and on Windows the next line gives the
     sha256 of the plugin file itself. CDUMM's own log names the sha256 of the binary it installed.

## Manifest (`manifest.tsv`, UTF-8, tab-separated)

Windows example (`bin64\cdumm\manifest.tsv`):
```text
cdumm-runtime-manifest	v=1	exe_size=333369752	pe_timestamp=0x6B0D18E9	size_of_image=0x142F3000	paver=...
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

macOS example (`<packages>/cdumm/manifest.tsv`, uses `macho_uuid` instead of `pe_timestamp`/`size_of_image`;
`macho_uuid` is the LC_UUID as 32 hex digits with no dashes, or the parser refuses it):
```text
cdumm-runtime-manifest	v=1	exe_size=164892656	macho_uuid=3c7e95b5f3763810a9037641da5502c0	paver=...
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

Optional header keys:
* `mode=serve|observe` (`observe` patches vtables and logs manifest hits without serving loose files).
* `delay_ms=N` waits `N` ms before patching (`0..=600000`).
* `trace_opens=N` logs the first `N` paths seen by `open` (`0..=10000`).
* `pathc=<file>` names a staged `0.pathc` relative to `cdumm/` (for example `pathc=0.pathc`).
  Requires both `pathc_sha256` and `pathc_vanilla_sha256`. Structurally validates every section,
  index, and collision range (`dds_record_size == 148`), checks both digests against staged and
  live vanilla `meta/0.pathc` (whose first two header words must be 0, as in every vanilla file),
  redirects only base `meta/0.pathc` (never DLC: on Windows only the absolute
  `<game root>\meta\0.pathc`; on macOS the absolute `<packages>/meta/0.pathc`, relative paths
  resolved against the working directory at the time of the open, and the first one logged with it; a `..` above the start of a path never matches), falls back to
  vanilla if the redirect returns null, and gates `.dds` serving fail-closed until the redirect
  succeeds. If any `.dds` entry drops before the game opens `meta/0.pathc` (on Windows: rejected
  by the manifest parse, its file missing or the wrong size, or failing its SHA-256 check before
  that open), the `0.pathc` redirect and all `.dds` entries are refused, so every texture stays
  vanilla. On Windows a `.dds` that fails its SHA-256 check only after that open is forwarded to
  the game with a WARNING naming it (the game reads its own copy against the modded header),
  like a run-time open failure.

The header refuses unknown keys.

Each entry line is `<game path> TAB <file under cdumm/files> TAB <size> TAB <sha256|->`.
Game paths must be lower-case, `/`-separated, with no leading `/` and no `.`/`..` segments.
Paths under `meta/` are always refused. `.dds` textures are refused unless `pathc=` is set.

## Build and test

```text
# Windows x64:
cargo test --offline                        # 73 tests; offline locator tests read D:\Projects\cd-game-copies\{2.06,2.06.1,2.06.1-macos,2.07,2.07-macos,2.07.01,2.07.01-macos,2.07.02,2.07.03,2.07.03-macos} when present
cargo clippy --all-targets -- -D warnings
powershell -File build-asi.ps1              # release build -> dist\CdummRuntime.asi, prints size, sha256 and git commit

# macOS ARM64 (Apple Silicon; also automated by scripts/build-macos.sh):
cargo clippy --target aarch64-apple-darwin -- -D warnings
MACOSX_DEPLOYMENT_TARGET=15.0 cargo build --release
```

`scripts/build.py` (the Windows release build) runs `build-asi.ps1` before PyInstaller and stops
if it fails; `cdumm.spec` refuses to build without `dist\CdummRuntime.asi`.

The macOS dylib has been run on Apple Silicon only from tester builds so far.
`scripts/build-macos.sh` builds and bundles it only with `CDUMM_MACOS_RUNTIME=1`. `release-macos.yml` sets that for manual runs
(input `macos_runtime`, on by default) and for tag releases only when the repository variable
`CDUMM_MACOS_RUNTIME` is `1`. A CDUMM build without the dylib hides the runtime route on macOS.
The Mach-O code (`macho.rs`, `macos.rs`) is compiled only for macOS (and `macho.rs` for tests).

`examples/smoke_host.rs` loads a Windows build with `LoadLibraryW` and prints the log. Copy it into
a fake `<game>\bin64\` folder to exercise DllMain, the init thread, and the build gate without the game.
