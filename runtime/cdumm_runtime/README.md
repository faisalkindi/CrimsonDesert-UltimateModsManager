# CdummRuntime.asi

A runtime plugin for Crimson Desert **2.06** (Ultimate ASI Loader). It serves CDUMM's loose files
to the game's package loader, so a mod's file can replace (or add) a file inside the archives
without rewriting any `.paz`, `.pamt` or the signed `meta\0.papgt`.

It is a standalone crate with **no dependencies**. It declares the Win32 functions it uses itself.

## What it does

1. `DllMain` only starts a thread.
2. That thread runs a fail-closed **build gate**:
   * It reads `bin64\cdumm\manifest.tsv`.
   * The manifest header must name the running build: exe file size, PE TimeDateStamp and
     SizeOfImage from the exe's headers in memory, and the hex of `meta\0.paver`.
   * That build must also be in the plugin's compiled-in table (only 2.06 today).
3. It verifies every manifest entry: the file opens with the exact `CreateFileW` call the open
   hook makes, its size matches, its sha256 matches (when given), and it is under 4 GiB. Entries
   that fail are dropped and logged.
   * Loose files are opened by their extended-length path (`\\?\C:\...`), because the game exe
     is not long-path aware. There is no 260-character limit on the paths a manifest names.
   * Each served file stays open read-only, with no write, delete or rename sharing, for as long
     as the game runs. So nothing can change it after the check: write `bin64\cdumm` only while
     the game is closed.
   * The size check runs first. The hashing runs on a second thread while the locator waits for
     the loader, and the patch waits only for whichever of the two finishes last.
4. It finds `pa::ResourceLoadWorker_Package`'s vtable through RTTI (type descriptor, then complete
   object locator, then vtable). Then it names the `open`, `exists`, `getFileSize` and
   `loadResourceFileAsync` slots **by what their code does**. It cross-checks the result against the
   known build and refuses on any disagreement.
5. It overrides those four vtable entries. A path in the manifest is served from the loose file:
   * open returns our own plain handler: offset 0, flags 0, our own file HANDLE;
   * the game's own read code does the I/O.

   Every other path goes to the game's original function untouched. Slot 14 only logs in v1.

   Before it patches, the plugin pins its own module (`GetModuleHandleExW` with the PIN flag), so
   it can never be unloaded while game vtables point into it. If an open of a loose file fails at
   run time, that entry is marked broken, and exists, getFileSize and open all send its path to
   the game from then on.
6. It logs to `bin64\cdumm\runtime.log`. That includes the game's own exists and getFileSize
   answers, once per manifest path, and in observe mode the fields of the handler the game's own
   open returned.

The reverse engineering this relies on is in the CDUMM 2.06 notes (`RE-NOTES.md`, not in this repo).
The build and test notes for testers are in `BUILD-NOTES.md` next to it.

## Manifest (`bin64\cdumm\manifest.tsv`, UTF-8, tab-separated)

```
cdumm-runtime-manifest	v=1	exe_size=327148952	pe_timestamp=0x6B07E5E9	size_of_image=0x13D05000	paver=0200060000000100000006000000646c635f30310b0000004098bde1
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

The header can also carry optional keys:
* `mode=observe` patches the vtable(s) but only logs manifest hits and serves nothing.
* `delay_ms=N` waits before patching.
* `trace_opens=N` logs the first N paths the open slot sees (any path, at most 10000).
* `pathc=<file>` names a staged `0.pathc` relative to `bin64\cdumm` (for example `pathc=0.pathc`).
  Requires both `pathc_sha256` and `pathc_vanilla_sha256`. When set, the plugin structurally
  validates every section, index, and collision range of the staged `0.pathc` (`dds_record_size == 148`),
  verifies both its digest and the live vanilla `<game>\meta\0.pathc` digest, locates
  `pa::FileLoaderWindows` by RTTI + behaviour (`CreateFile2` + `GetFileSizeEx` IAT calls,
  cross-checked against the known build), redirects base `meta/0.pathc` opens (matched relative to
  the game root, never DLC `dlc/.../meta/0.pathc`), and gates `.dds` serving in `open`, `exists`,
  and `getFileSize` until the staged `0.pathc` redirect has actually succeeded. If any `.dds` line
  drops at parse, open/size, or sha256 verification, the entire `0.pathc` redirect is refused and
  all remaining `.dds` entries are dropped. When omitted, `FileLoaderWindows` is not touched and
  `.dds` entries are refused.
* `pathc_sha256=<64 hex>` verifies the staged `0.pathc` digest (required when `pathc` is set).
* `pathc_vanilla_sha256=<64 hex>` verifies the live vanilla `<game>\meta\0.pathc` digest that the
  staged file was built from (required when `pathc` is set).

The header refuses unknown keys.

Each entry line is `<game path> TAB <file under bin64\cdumm\files> TAB <size> TAB <sha256|->`.

Game paths must be what the game passes, already normalised:
* lower case, `/` separators;
* no leading `/`, no `.` or `..` segments.

Paths under `meta/` are always refused. `.dds` textures are refused unless the header sets `pathc=`.

## Build and test

```
cargo test --offline                        # 43 tests; the locator tests read D:\Projects\cd-game-copies\2.06 (skipped if absent)
powershell -File build-asi.ps1             # release build -> dist\CdummRuntime.asi, prints size and sha256
```

`examples/smoke_host.rs` loads a build with `LoadLibraryW` and prints the log. Copy it into a fake
`<game>\bin64\` folder to exercise DllMain, the init thread and the gate without the game.
