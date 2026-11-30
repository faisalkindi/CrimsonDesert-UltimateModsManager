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
3. It verifies every manifest entry: the file exists, its size matches, its sha256 matches (when
   given), and it is under 4 GiB. Entries that fail are dropped and logged.
4. It finds `pa::ResourceLoadWorker_Package`'s vtable through RTTI (type descriptor, then complete
   object locator, then vtable). Then it names the `open`, `exists`, `getFileSize` and
   `loadResourceFileAsync` slots **by what their code does**. It cross-checks the result against the
   known build and refuses on any disagreement.
5. It overrides those four vtable entries. A path in the manifest is served from the loose file:
   * open returns our own plain handler: offset 0, flags 0, our own file HANDLE;
   * the game's own read code does the I/O.

   Every other path goes to the game's original function untouched. Slot 14 only logs in v1.
6. It logs to `bin64\cdumm\runtime.log`.

The reverse engineering this relies on is in the CDUMM 2.06 notes (`RE-NOTES.md`, not in this repo).
The build and test notes for testers are in `BUILD-NOTES.md` next to it.

## Manifest (`bin64\cdumm\manifest.tsv`, UTF-8, tab-separated)

```
cdumm-runtime-manifest	v=1	exe_size=327148952	pe_timestamp=0x6B07E5E9	size_of_image=0x13D05000	paver=0200060000000100000006000000646c635f30310b0000004098bde1
gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody	vehicleinfo.staticinfobody	<size>	<sha256 or ->
```

The header can also carry three optional keys:
* `mode=observe` patches the vtable but only logs manifest hits and serves nothing.
* `delay_ms=N` waits before patching.
* `trace_opens=N` logs the first N paths the open slot sees (any path, at most 10000).

The header refuses unknown keys.

Each entry line is `<game path> TAB <file under bin64\cdumm\files> TAB <size> TAB <sha256|->`.

Game paths must be what the game passes, already normalised:
* lower case, `/` separators;
* no leading `/`, no `.` or `..` segments.

Paths under `meta/` and `.dds` textures are refused.

## Build and test

```
cargo test --offline                        # 25 tests; the locator test reads D:\Projects\cd-game-copies\2.06 (skipped if absent)
powershell -File build-asi.ps1             # release build -> dist\CdummRuntime.asi, prints size and sha256
```

`examples/smoke_host.rs` loads a build with `LoadLibraryW` and prints the log. Copy it into a fake
`<game>\bin64\` folder to exercise DllMain, the init thread and the gate without the game.
