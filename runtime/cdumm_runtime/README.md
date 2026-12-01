# CdummRuntime (`CdummRuntime.asi` / `libCdummRuntime.dylib`)

A runtime plugin for Crimson Desert **2.06 / 2.06.1** (Windows x64 via Ultimate ASI Loader, and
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
     * Windows (`KNOWN_BUILDS` in `src/gate.rs`): `2.06` and `2.06.1` (`exe_size`, `pe_timestamp`,
       `size_of_image`, and `meta\0.paver` hex).
     * macOS (`KNOWN_MACOS_BUILDS` in `src/macho.rs`): `2.06.1-macos` (`exe_size`, `macho_uuid`,
       and `packages/meta/0.paver` hex).
3. **File pinning & verification:**
   * Verifies every manifest entry's size and SHA-256 (when given), refusing files >= 4 GiB.
   * Windows opens loose files via extended-length paths (`\\?\...`) and pins read-only handles
     with no write/delete sharing for the process lifetime.
   * macOS opens via `O_RDONLY | O_CLOEXEC | O_NOFOLLOW`, streams SHA-256 via `pread` on the pinned
     fd, and re-verifies `(st_dev, st_ino, st_size)` via `fstat` on every served open.
4. **RTTI + behavioural locator:**
   * Windows locates `pa::ResourceLoadWorker_Package` (`open`, `exists`, `getFileSize`,
     `loadResourceFileAsync`) and `pa::FileLoaderWindows` (`open`) via MSVC RTTI + code shape,
     cross-checked against `KNOWN_BUILDS`.
   * macOS locates `pa::ResourceLoadWorker_Package` and `pa::FileLoaderApple` (`openFile`) via
     Itanium C++ RTTI + ARM64 instruction verification, cross-checked against `KNOWN_MACOS_BUILDS`.
5. **Atomic vtable patching & fallback:**
   * Overrides those vtable slots with rollback on any error (if partial rollback leaves any slot
     patched, serving is disabled so stuck hooks pass straight through).
   * Manifest paths are served from the verified loose file via our own plain handler; every other
     path goes to the game's original function untouched. If a loose open fails at runtime, that
     entry is marked broken and all hooks forward it to the game.
   * On Windows, the plugin pins its own module (`GetModuleHandleExW` PIN flag) before patching.
6. **Logging & watchdog:**
   * Logs to `bin64\cdumm\runtime.log` (Windows) or `<packages>/cdumm/runtime.log` (macOS).

## Manifest (`manifest.tsv`, UTF-8, tab-separated)

Windows example (`bin64\cdumm\manifest.tsv`):
```text
cdumm-runtime-manifest	v=1	exe_size=333369752	pe_timestamp=0x6B0D18E9	size_of_image=0x142F3000	paver=...
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

macOS example (`<packages>/cdumm/manifest.tsv`, uses `macho_uuid` instead of `pe_timestamp`/`size_of_image`):
```text
cdumm-runtime-manifest	v=1	exe_size=164892656	macho_uuid=3c7e95b5-f376-3810-a903-7641da5502c0	paver=...
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

Optional header keys:
* `mode=serve|observe` (`observe` patches vtables and logs manifest hits without serving loose files).
* `delay_ms=N` waits `N` ms before patching (`0..=600000`).
* `trace_opens=N` logs the first `N` paths seen by `open` (`0..=10000`).
* `pathc=<file>` names a staged `0.pathc` relative to `cdumm/` (for example `pathc=0.pathc`).
  Requires both `pathc_sha256` and `pathc_vanilla_sha256`. Structurally validates every section,
  index, and collision range (`dds_record_size == 148`), checks both digests against staged and
  live vanilla `meta/0.pathc`, redirects only base `meta/0.pathc` (never DLC), falls back to
  vanilla if the redirect returns null, and gates `.dds` serving fail-closed until the redirect
  succeeds. If any `.dds` entry drops during verification, `0.pathc` redirect and all `.dds`
  entries are refused.

The header refuses unknown keys.

Each entry line is `<game path> TAB <file under cdumm/files> TAB <size> TAB <sha256|->`.
Game paths must be lower-case, `/`-separated, with no leading `/` and no `.`/`..` segments.
Paths under `meta/` are always refused. `.dds` textures are refused unless `pathc=` is set.

## Build and test

```text
# Windows x64:
cargo test --offline                        # 47 tests; offline locator tests read D:\Projects\cd-game-copies\{2.06,2.06.1,2.06.1-macos} when present
cargo clippy --all-targets -- -D warnings
powershell -File build-asi.ps1              # release build -> dist\CdummRuntime.asi

# macOS ARM64 (Apple Silicon; also automated by scripts/build-macos.sh):
cargo clippy --target aarch64-apple-darwin -- -D warnings
MACOSX_DEPLOYMENT_TARGET=15.0 cargo build --release
```

`examples/smoke_host.rs` loads a Windows build with `LoadLibraryW` and prints the log. Copy it into
a fake `<game>\bin64\` folder to exercise DllMain, the init thread, and the build gate without the game.
