# Changelog

All released versions of CDUMM, newest first. The project's first commit was **2026-03-26**.
Summaries are condensed; each version links to its full release notes. See the
[Releases](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases) page for complete notes and downloads (the in-app updater also shows them).


## v3.17

- **[v3.17.32](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.32)** -- _2026-12-22_ -- AgentKush's wording pass (#579): user-facing messages in `papgt_manager`, `apply_engine`, `runtime_apply`, `inplace_install`, `format3_206`, the Game Data page and the en/de translations say "this game version" or "the current game" instead of "game 2.04+" / "2.06 or later", and both install settings drop "on game 2.04+" from their names. `format3_206.THIS_GAME` is the one phrase `format3_207` swaps for the detected version, which also stops "game 2.06.1" in the checked-build list from turning into "game 2.07.03.1". New `tests/test_current_game_wording.py`. Docs (#578): README, MACOS.md and LINUX.md describe 2.07.03 only; older What's New entries stay here.
- **[v3.17.31](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.31)** -- _2026-12-22_ -- AgentKush's r207 stack (#561 to #569): the 2.07 field names of the old writers derived from their readers' data (`table_aliases_207`); factionnode and inventory writable on 2.07.02 and 2.07.03 through their own `schemas/layouts/2.07.02.json` layout (all 135 tables); DMM's clone_record dialect (`path`, `string_key`) and a zip of Format 3 variants kept as intents; DMM's names on 2.07 (iteminfo sockets and lists, NPC Wardrobe's grammar, `[*]`/`where`/`guard_max`, drop amounts and sets, character copies, docking flags, mission UI, prefab lists, skill raw bytes; `format3_207_refs`, `format3_207_catalog`); intents on DLC-only records routed to the DLC copy only (`mirror_dlc_replays`, refused in place); game 2.07's per-language string tables for `.cdmod` localization patches, loose translations and Format 3 strings (`paloc_strings_207`, served under the player's language); whole 2.06+ tables a lone Format 3 archive ships turned into intents (`shipped_table_207`) and its other game files installed; same-title mods keep their own JSON. On top: the macOS launcher test stores its fingerprint with the runtime root set, and a loose `localizationstring_<lang>.paloc` for a game before 2.06 skips the 2.07 container check. AgentKush's Game Data stack (#571 to #575): Mac preview modules, audio on macOS and `.bnk` decoding, actions on the previewed row (`rowid`), 2.07 table grids at any size, and index rebuilds into a `.building` file swapped in when complete, with Cancel. #570 (KoboltHai): extraction uses the `\\?\` prefix and the import staging folder name is 8 hex characters, so files past 260 characters import without the long-paths policy. On game 2.07.03 all 135 tables open under `writable/2.07.02.json`. Not tested in game.
- **[v3.17.30](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.30)** -- _2026-12-19_ -- A record codec and Format 3 op engine for game 2.06+ tables by AgentKush (#559). `table_codec_206` decodes each record into a tree that follows its compiled layout and encodes it back byte for byte; `format3_207.build_table_207` applies every mod's intents on a listed table at once (`set` at any depth, `add`, `scale`, DMM's list ops, `clone_record`/`new_record`/`delete_record`, `match`, `where`, `merge_key`, `index`), each intent whole or not at all, and verifies the result twice. Same-size results are the old writer's `F3_206_TAG` changes; resized ones are tagged `F3_206_REBUILD_TAG`, which the in-place route refuses and the runtime route accepts only when `table_write_refusals` rebuilds the table from the op log on the live bytes to exactly the served body and header. DLC copies are mirrored by replaying the op log (`mirror_dlc_replays`). storeinfo rows and dropsetinfo drops have their own rules (`table_hooks_207`). On game 2.07.03, 133 base tables (310,363 records) round-trip byte for byte on a Windows install; factionnode and inventory are refused. The write policies' `about` texts and `docs/FORMAT3_OPS.md` describe the engine, and `test_table_codec_206_game.py` runs on an install without `dlc_01`. Not tested in game.
- **[v3.17.29](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.29)** -- _2026-12-18_ -- Game 2.07.03 (Steam build 27471360) support by AgentKush. `KNOWN_BUILDS` (`gate.rs`), `KNOWN_MACOS_BUILDS` (`macho.rs`) and `PLUGIN_BUILDS` (`runtime_apply.py`) pin the 2.07.03 Windows exe (vtables where 2.07.02 has them) and the 2.07.03 Mac binary (both classes moved, same slots). The 0008 and dlc_01/0008 archives are byte for byte 2.07.02's, so `writable/2.07.02.json` covers 2.07.03 as it is. There is no 2.07.02 Mac pin. Tagged Mac builds still leave `libCdummRuntime.dylib` out because the repository variable `CDUMM_MACOS_RUNTIME` is unset, so the Mac pins only take effect in builds made with it.
- **[v3.17.28](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.28)** -- _2026-12-17_ -- Game 2.07.02 (Steam build 27464221) support by AgentKush. `KNOWN_BUILDS` (`gate.rs`) and `PLUGIN_BUILDS` (`runtime_apply.py`) pin the 2.07.02 Windows exe; its `ResourceLoadWorker_Package` and `FileLoaderWindows` vtables moved with the same slots, and the anchor locator finds both. `schemas/layouts/writable/2.07.02.json` pins 133 of 135 base tables and 69 of 71 dlc_01 copies on the 2.07 layout; factionnode and inventory are refused because 2.07.02 stores a u32 LocalStringInfo key where 2.07.01 stored a LocalizableString in two nested lists. No 2.07.02 Mac pin yet.
- **[v3.17.27](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.27)** -- _2026-12-15_ -- Eleven fixes by AgentKush. `ModManager.remove_mod` records a removed mod's footprint in a new `pending_reverts` table, which the next Apply or Revert undoes and the apply fingerprint includes (#538). `_process_extracted_files` with an `existing_mod_id` swaps the new version's rows in for the old in one transaction instead of appending them (#539). The apply fingerprint hashes enabled mods' `json_source` contents, so a variant or option change is applied (#536). Reimport from source and Start Recovery rebuild a folder-variant mod from the picked variant (#534) and share `resolve_reimport_source`, and Recovery disables and names a mod its reimport skips (#530). Nexus update status is keyed by local mod, not by Nexus page (#535). The ASI gate's game-file check covers numbered folders at any depth, 7z listings and JSON next to an `.asi` (#533). 7z and RAR conversions use a staging dir of their own (#531), a texture pack under one game VFS folder keeps it (#532), a fresh import no longer diffs against another mod's applied 0036+ folder (#537), and each drop keeps its own import context (#529).
- **[v3.17.26](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.26)** -- _2026-12-14_ -- Game 2.07 (Steam build 27279318) ships without RTTI, so `locate()` and `locate_file_loader()` find `ResourceLoadWorker_Package` and `FileLoaderWindows` from anchor strings when the RTTI names are absent; on 2.06 and 2.06.1 the anchor route gives the same vtables and slots as RTTI. 2.07 and 2.07.01 (build 27311695) are pinned in `gate.rs`, `macho.rs` and `PLUGIN_BUILDS` for Windows and macOS (#544, #547). `schemas/layouts/2.07.json` and `writable/2.07.json` cover all 135 base tables and 71 `dlc_01` copies on 2.07, `writable/2.07.01.json` covers the two DLC copies 2.07.01 changed, and writers walk only the layout their policy was checked with (#545, #548). `AsiManager.install` refuses on the native macOS game and every import route names the skipped files (#546). MACOS.md covers `CDUMM_MACOS_RUNTIME=1` builds and the macOS plugin messages are updated (#549, #550). All by AgentKush. Not yet tested in game on 2.07 or 2.07.01.
- **[v3.17.25](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.25)** -- _2026-12-10_ -- Under Wine/Proton the game loads Wine's built-in `winmm.dll`, so the ASI loader and `CdummRuntime.asi` never load without `WINEDLLOVERRIDES="winmm=n,b" %command%` in Steam's Launch Options. `runtime_apply.wine_loader_hint()` returns that advice under Wine while a runtime manifest is active and `bin64/cdumm/runtime.log` doesn't exist yet, and the GUI shows it after Apply (#541). Under Wine, `_hide_for_game_launch` leaves the window visible, since a `steam://` link from a Proton prefix may never reach the host Steam and the tray may not show (#542). LINUX.md covers the launch option and the runtime plugin route on 2.04+. Confirmed in game on 2.06.1 by Polantaris (#540): 2552 of 2552 manifest entries verified, 792 files served.
- **[v3.17.24](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.24)** -- _2026-12-05_ -- An opt-in, experimental runtime plugin install for signed games (2.04 and newer): Apply stages modded files under `bin64/cdumm/` with a manifest, and `CdummRuntime.asi` (Rust, `runtime/cdumm_runtime/`) serves them to the game from memory hooks, leaving every `.paz`, `0.pamt`, `meta/0.papgt` and `meta/0.paver` untouched. The plugin refuses any game build it doesn't pin (`gate.rs`), Apply carries a copy of those pins and refuses an unpinned build before staging, the post-apply check replaces a plugin that differs from the bundled one, and texture redirects go through a staged `0.pathc` with every served file hashed. Settings > Game holds the switch (off by default) and a Remove runtime plugin button; the in-place switch from 3.17.22 and this one can't both be on. Format 3 writes cover all 135 base tables in `schemas/layouts/writable/2.06.1.json` and mirror onto pinned DLC copies. `0.pathc` handling preserves collision buckets, writes clean DDS records, and reports m1 as stored size and m2 as original size for non-streamable textures; `convert_texture_mod` strips a wrapper and `NNNN/` prefix from texture paths. The release build compiles the plugin (`scripts/build.py` runs `build-asi.ps1`). The macOS dylib stays out of release builds until a Mac release run passes (#519, AgentKush, refs #458). `get_dds_metadata` reads the bit count of luminance, alpha and YUV formats, which the game's L8/L16 masks use (#527).
- **[v3.17.23](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.23)** -- _2026-12-05_ -- Archive extraction goes through `engine/safe_extract.py` everywhere: `..`, NUL bytes and symlinks are refused, and absolute, drive and UNC member names extract inside the destination with the stdlib's Windows name cleanup, as `zipfile.extractall` does. The PAMT index cache is JSON instead of pickle (v6, rebuilt on first use). Rescan deletes the vanilla backups only after the new snapshot is verified and committed, CDMods migration rewrites only exact path prefixes, `AsiManager` keeps uninstalls inside `bin64` and handles `.addon64`, `TransactionalIO` validates paths and rolls back atomically, the in-place journal validates its paths and hashes, the vgmstream download checks its URL and installs under app data, script imports no longer build `cmd /c` strings, download URLs are logged without signed query parameters, exported mod lists show `~` for the home folder, and the CLI refuses to change mods while the GUI or the game runs (#522). Partial patches (`.xml/.json/.css/.html` `.patch` and `.merge`) inside Crimson Browser and loose-file mods are registered and applied instead of packed as new files, and `detect_texture_mod` declines packs that hold other game content (#523). Both by AgentKush. Review follow-ups: texture packs with author extras (`.psd`, `.tga`, readmes, previews) stay texture mods, no patch registration after a failed import, `patches_dir` byte patches are kept, partial patches on the live game folder resolve to the lowest-numbered (game) directory, nested `mod.json` sub-mods no longer drop the root mod's files, the CLI detects a running GUI through the lock probe, `release_gui_lock()` works in the exe, and live `.bat` imports keep their console open with no timeout (#525).
- **[v3.17.22](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.22)** -- _2026-12-03_ -- An opt-in, experimental in-place install for signed games (2.04 and newer): each modded entry is written over its own bytes inside the `.paz` that holds it, at exactly the size the PAMT records, and every `0.pamt`, `meta/0.papgt` and `meta/0.paver` stays byte-identical, with a journal in `CDMods\inplace\journal.json` for Revert. Off by default and untested in game (#516). On that route, Format 3 `set` intents write same-size top-level values into 131 pinned game 2.06 tables on the 2.06 layouts (`schemas/layouts/writable/2.06.json`); floats stored as two float32s and 4- or 8-byte fields of unknown number type are refused (#518). The native module matches the Python compact PAMT reader on 2.04+ and 2.06+, and its LZ4, DDS and ChaCha20 paths no longer panic or overflow on bad input (#521). Repository cleanup, packaging and CI hygiene, translations and docs (#520). All by AgentKush, refs #458.
- **[v3.17.21](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.21)** -- _2026-11-30_ -- `schemas/layouts/2.06.json` holds a game 2.06 layout for every 2.06 table: 2.04.08's with 80 listed changes, each with its evidence in `changes_from_2.04.08`, and pins (record count, .pabgb and .pabgh sha256, `field_ends_sha256`) for 135 base and 71 DLC tables. A new `record_header` key says which framing a build was proven under, and `schema_for_bytes` tries only the builds of the bytes' own framing, newest first; 2.06 bytes fall back to 2.04.08's layout by tiling only when the 2.06 layout doesn't fit. Nothing on 2.06 is verified or editable, and no writer reaches these schemas. The Game Data note names the layout that decoded a 2.06 table, `post_update_check` reports 2.06 tables against the 2.06 layout, and both PyInstaller specs ship the file, with a test that every layout file is in both (#515, AgentKush, refs #458).
- **[v3.17.20](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.20)** -- _2026-11-29_ -- Game 2.06 (Steam build 26949954) frames every table `[key][u32 ordinal][payload]` and moves record names into the .pabgh. `record_header.KEY_ORDINAL` is a third record-header order, `parse_pabgh_index` reads the 2.06 header first (taking `body=` for the three one-record tables two framings fit) and returns a `KeyOrdinalIndex` with names and sizes, and every reader that handled `NAME_FIRST` handles it. `schema_for_bytes` gives a 2.06 table the 2.04.08 layout only when every record tiles, with nothing verified: 91 of 135 base tables, 27 flagged, 15 raw. `record_header.writer_refusal` replaces the name-first pair at all 16 writer gates and refuses any header that reads as 2.06, and the v2 JSON record and name indexes refuse it on Import, mount and convert. The post-update check reports 2.06 tables on their own line and fails on a framing nothing recognises (#511, AgentKush, refs #458). `schema_verify._iteminfo_oracle` returns no truth on a 2.06 header (#513).
- **[v3.17.19](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.19)** -- _2026-11-08_ -- `scrub_windows_paths` ends a name at `; , [ ] @` and at the next path's drive letter, so `PATH=C:\Users\a;D:\Users\a\bin` loses both names, and first replaces the reporter's own profile folder name whole after `Users` or `home`, which covers `O'Brien` and macOS, Linux and Wine homes. The failed-imports, diagnostic, Find Culprit and Inspect **Copy Report** buttons scrub what they copy. The Bug Report page rebuilds its report in `showEvent`, so it no longer carries the start-up log. `settings.privatebin_hint` describes **Upload to PrivateBin**, and the 14 untranslated languages fall back to it in English (#508). All found by AgentKush in #503.
- **[v3.17.18](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.18)** -- _2026-11-07_ -- **Report on GitHub** copies the scrubbed report and opens `bug_report.yml` or `crash_report.yml` with the title and description filled in, through the new `gui/issue_link.py`; the link is capped at 4,000 characters and never carries the report, labels or dropdowns. **Submit Bug Report** is now **Upload to PrivateBin** and no longer opens GitHub (#502). Copy, Save and the preview now scrub too, the scrub catches doubled backslashes and a path that stops at the name, and the report says when the user name has non-ASCII characters (#506). `parser.vouches_for` refuses Format 3 writes, matches and clone patches on a table still in memory order, on both the per-record and the record-op path, and the mod's warning names the field; on the 1.13 dropsetinfo fixture all 7 scalar fields missed on all 14,575 records (#504). `tools/derive_table_layout.py` reads name-first record headers (#505). All from AgentKush's work.
- **[v3.17.17](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.17)** -- _2026-11-07_ -- On game 2.04 the Game Data tab reads every table with a per-build layout: `schemas/layouts/2.04.08.json` holds all 137 tables as read from the 2.04.08 exe, and `semantic/build_layouts.py` compiles it into ordinary `pabgb_types` descriptors. `schema_for_table` hands one out only to a table that reads name first and whose layout fits (byte-identical to the proven files, or every record tiles); verified fields apply only on the proven bytes (wantedinfo `_increasePrice`, regioninfo `_parentRegionInfo` and `_childRegionInfoList`), nothing on a build layout is editable, 33 tables with no pre-2.04 schema now open, and no writer reaches any of it. 2.04 bytes no layout fits keep the pre-2.04 columns with nothing verified, and the post-update check reports them as LOST; on build 2.4.5.1 that's iteminfo and spawningpoolautospawninfo (#495, refs #458). The native iteminfo layout was a byte short after `discard_offset_y`, so seven fields from `hide_from_inventory_on_pop_item` to `convert_item_info_by_drop_npc` read one byte early on every build; it now has `discard_attach_terrain` and a 4-byte `unk_pre_pattern`, and each name moves onto the byte it describes, which changes what a mod naming those fields writes (#492, #497). `ItemDrop.max_amt`/`min_amt` are now `min_value`/`max_value`, the game's own order; the JSON keys `max_amt`/`min_amt` keep their bytes, `min_value`/`max_value` are new keys, and a drop mixing the pairs is refused (#491, #496). All 15 table writers and the generic Format 3 path refuse a name-first table outright through `record_header.is_name_first`, so lifting Apply's 2.04 gate can't switch one on before its 2.04 locator is checked (#493, #498). `.github/workflows/sync-labels.yml` creates the labels in `.github/labels.yml`, so the crash and mod-compatibility forms apply theirs (#499). All by AgentKush.
- **[v3.17.16](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.16)** -- _2026-11-06_ -- Game 2.04 writes every .pabgb record name first (`[u32 name_len][name][key]`, previously `[key][u32 name_len][name]`), and the byte that followed the name now follows the key. New `semantic/record_header.py` decides the order once per table against the table's .pabgh index (key first when both fit every record, None when neither does), and the shared readers take it: `_parse_entry_header`, `parse_records`, `parse_records_display`, `format3_apply._payload_offset`, schema_verify, game_index, storeinfo's layout detection and statusgroupinfo's `parse_record_full`. Without an order every reader behaves as before; writers still read key first, and Apply still refuses on 2.04. On a 2.04 install the post-update check goes from 9 problems to 6 (storeinfo 405 located + 35 provably empty, statusgroupinfo 9/9, fieldinfo 19/19, wantedinfo 3/3), and the Game Data tab shows every record's name. RegionInfo, skill and 2.04's in-record field reorders (wantedinfo's two price fields among them) remain (#489, AgentKush, refs #458).
- **[v3.17.15](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.15)** -- _2026-11-05_ -- A failed update or reimport of a JSON mod deleted the installed mod: import_json_as_entr cleared its deltas up front and every failure exit deleted the existing row (config and profiles cascaded); it now builds in a staging folder and swaps in only on success (#479). Settings > Mod storage location now refuses a destination inside the source, which deleted the library (#475), rewrites stored delta, JSON and source paths after the move (#477), and switches to the new folder when only the old folder's cleanup fails (#478); launch cleanup also re-roots those paths after the game folder itself moves. Launch cleanup no longer deletes mount-time stub delta rows or auto-removes same-name variants; duplicate detection is the content-based banner only (#476). Inspect Mod's trial import no longer writes the Format 3 JSON over CDMods/mods (#480). Find Culprit stops instead of scoring a crash when an apply is refused or the game can't be launched or found, and refuses to start on 2.04 or a non-Steam path (#483); disabled ReShade add-ons are now `.addon64.disabled`, so they no longer turn into `.asi` plugins (#481). The drop-time toggle picker now writes its filtered JSON (it failed on the detector's Path key and imported every option) into its own temp folder; its cleanup used to target the system temp folder (#485). Fix Everything again sweeps a CDUMM standalone mod in a language slot (#474). All found by AgentKush, who also wrote the #474 fix.
- **[v3.17.14](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.14)** -- _2026-11-05_ -- Game 2.04 (29 Oct) switched PAMT name trees to backwards-varint parents with extensions in a trailing table, and moved meta/0.papgt to a 4-byte prefix plus an opaque 64-byte trailer; the game refuses to start with a rewritten PAPGT. 3.17.13 built an empty PAMT index (and cached it), skipped every JSON mod while reporting success, rebuilt the PAPGT with 2 entries, and read 0 PAPGT entries back, which emptied language_pack_dirs so Rescan's snapshot step deleted populated 0036-0040 folders. The readers now handle both layouts (#460, GSharpd, with Vi-gilo's reverse-engineered format in #458); on a 2.04 install, detected from the PAPGT or the base 0000/0.pamt, Apply and Revert refuse up front, the startup auto-fix and strip_dangling_entries never write, and every directory the live PAPGT lists counts as the game's. Fix Everything's orphan sweep now exempts voice packs on all versions (a pack with no snapshot rows was deleted). PAMT index cache bumped to v5, and a build that failed to read a base PAMT is no longer cached. Deletion paths found and measured by AgentKush. Also: space-separated Nexus download names and nxm:// mod ids for the update check (#469, #379), the Steam appmanifest on native macOS (#471), packages/ next to the .app (#463, KSNdodgob), bin64 no longer flagged missing in macOS bug reports (#457, madcatnoir), and a non-string Format 3 'old' no longer rejects the whole mod (#467, turiyski). README facts corrected by AgentKush (#472).
- **[v3.17.13](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.13)** -- _2026-10-28_ -- Loose-file (CB) imports: a wrapper folder above NNNN/ sent every file to basename lookup, every new non-DDS file with no vanilla PAMT entry was dropped, and new DDSes were packed under the wrapper path, so Character Creator Enhanced 9.1.15 mounted 14 of 1,145 files and the game hung on load. The importer now strips the wrapper, packs every new file into one overlay group with the vanilla per-extension storage convention, and matches by full PAMT path (new `_pamt_full_paths`, checked against parse_pamt on all 2,052,523 game entries) before falling back to basename, which no longer runs inside a folder that exists in vanilla (#451, #452, #454; reported and fixed by 7uk0).
- **[v3.17.12](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.12)** -- _2026-10-21_ -- _merge_same_target_overlay_entries byte-merges every mod that patches one PAMT entry and kept only the first mod's metadata, including its delta_hash; overlay_builder reuses cached compressed bytes whenever delta_hash is unchanged, so a change to any later mod in the merge shipped the stale merge with no warning. The merged entry is now keyed on a hash of its own bytes. An intermediate fix that hashed the components' metadata instead was replaced before release: components built in memory carry no delta_hash or delta_path, which made that hash a constant and the merge cached forever (#447, reported and traced by Vi-gilo; #448, #449).
- **[v3.17.11](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.11)** -- _2026-10-15_ -- The frameless first-run wizard overrode closeEvent/keyPressEvent to swallow ALT+F4, the taskbar close and Escape, with no close button, leaving Task Manager as the only exit; it now falls back to QDialog and a closed-without-finishing wizard exits the app instead of continuing with nothing configured (#442, reported by Ahplla). Non-Windows: import_from_script hardcoded the "py" launcher so every script-mod import failed on macOS/Linux, and extract_asset's PAZ re-resolution used os.path.basename on a path that can carry Windows separators, so a Windows-built index read back on POSIX produced a bogus path; both were invisible because the fast-tests job runs windows-latest only (#445). README's source-run command is now platform-explicit.
- **[v3.17.10](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.10)** -- _2026-10-06_ -- Full Reset + Rescan wiped vanilla_dir but left the sibling .pamt_index_<ver>_vanilla.cache, whose staleness check only compares mtimes; a fresh backup copy can carry the source mtime, so a cache built against the old backups survived the reset and kept serving offsets that no longer matched, failing JSON patch mods silently. _run_fix now deletes it on the Steam-verified path. #439, reported by baramjeoung.
- **[v3.17.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.9)** -- _2026-10-01_ -- Corrects 3.17.8. The ASI note blamed the Microsoft Store and suggested hunting for a Game Pass build; the real cause is that an ASI plugin is pinned to one game build and refuses on any other, Steam included (QuickSlotLockFilter wants 1.0.0.2850; a current Steam install is 1.0.0.2976). The note now fires for every ASI install, names the installed build, and points at the plugin's own log in bin64. Retracts an unevidenced claim about Female Kliff Longsword Animation Fix. #435, reported by woowoots.
- **[v3.17.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.8)** -- _2026-09-21_ -- Both ASI install paths follow the success toast with a warning on a Microsoft Store / Game Pass install: most ASI plugins target the Steam exe and there either refuse themselves or load and do nothing. Advice, not a refusal. Two strings in all 16 locales. #429, reported by woowoots.
- **[v3.17.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.7)** -- _2026-09-21_ -- A loose-file mod that ships a Format 3 .field.json beside its numbered folder had the JSON dropped by the CB resolver with one log warning and nothing shown; the JSON now imports as a companion card under the same name. The converter also paired the vanilla snapshot's PAMT with the live game PAZ, which after a game update without a rescan meant two different builds: it now checks the PAMT's declared PAZ sizes against the files, falls back to the game's own PAMT and says to rescan. Custom CDMods root is threaded to the converter. #414, reported by woowoots.
- **[v3.17.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.6)** -- _2026-09-11_ -- Three of the four call sites into the per-intent writer path dropped warnings_out, so a refusal raised there was discarded: the intent was skipped, nothing was written, and the user was told nothing. All four thread it now. Found while working #414.
- **[v3.17.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.5)** -- _2026-09-09_ -- A launch blocked by the RUNASADMIN compatibility flag (WinError 740) now names the flag instead of reporting Steam as unreachable, so all three launch methods no longer look identical. Reported by ombre03. (#415)
- **[v3.17.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.4)** -- _2026-09-08_ -- StageInfo is gated with _verified_fields to the five fields the game's own deserializer confirms. The exe reads three fields the ported schema does not contain and reads eight bytes for _stageCategory where it declares u32, so everything past _sequencerDesc was misaligned; the grid now marks those columns (unverified) and Format 3 refuses to write to them. (#409)
- **[v3.17.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.3)** -- _2026-09-08_ -- QuestGaugeInfo and AIEventTableInfo each had two fields in the wrong order, derived in August by a tool whose block ordering was missing a leader at the fall-through of a conditional branch. The pair is the same total width either way, so the byte-consumption proof could not see it. Corrected and pinned by the deserializer, the declared widths and the value domains. (#409)
- **[v3.17.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.2)** -- _2026-09-07_ -- iteminfo reads the four bytes the 4 September update added inside default_sub_item on the type_id 0 shape. 392 of 6,813 item records had stopped decoding, so mods targeting them applied nothing silently; the previous build is unaffected. Spotted by Gleb Kogtev.
- **[v3.17.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.1)** -- _2026-09-06_ -- Inspect Mod recognises multi-target Format 3 mods instead of reporting them as an unsupported format; it now routes through the importer's own parser and lists each target with its intent count.
- **[v3.17.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.17.0)** -- _2026-09-06_ -- Mods work again after the 4 September game update, which renamed every data table to .staticinfobody and grew the shop stock record by eight bytes. Both namings are now aliases, the new shop layout is derived and pinned, unknown builds are refused instead of mis-read, and switching off a no-op mod no longer wedges Apply. Fixes by Gleb Kogtev.

## v3.16

- **[v3.16.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.7)** -- _2026-09-02_ -- Rescan then Apply no longer leaves the game unable to start (stale index entry for a deleted mod folder was being restored every apply). Linux/Steam Deck: CDUMM starts under any Wine/Proton version (ICU bundled).
- **[v3.16.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.6)** -- _2026-09-01_ -- Expanded Vendor Inventory Rebuilt V3 applies, with its Dye Addon and Bran's Specialty Store: DMM's add-to-list operation is accepted, shops can gain stock records and per-slot edits, Dyers can gain colour groups and texture sets, and the dye colour group table is writable.
- **[v3.16.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.5)** -- _2026-08-31_ -- CDUMM no longer deletes installed 2.0 language packs (Steam's optional voice packs in slots 0036-0040); a scan, rescan or startup health check used to remove them.
- **[v3.16.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.4)** -- _2026-08-31_ -- Dye Hard applies (new NPC dye-list writer). Greylight Special fully applies (store purchase-currency field pinned). README, CHANGELOG and Linux guide caught up.
- **[v3.16.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.3)** -- _2026-08-29_ -- No more false "5 issues that may crash the game" after every Apply on 2.0. Rescan no longer sits on "Initiating rescan..." forever. Linux / Steam Deck / Bazzite: CDUMM now finds the game when run under Proton or Wine. Bug reports generated under Wine no longer lead with a bogus "running as administrator" warning (Wine always reports that).
- **[v3.16.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.2)** -- _2026-08-26_ -- CDUMM now cleans up after interrupted imports.
- **[v3.16.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.1)** -- _2026-08-26_ -- Mods actually load in game on 2.0.
- **[v3.16.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.16.0)** -- _2026-08-26_ -- Item mods work again on the 26 August game update (2.0). Reset and Rescan work on 2.0. Disabling all your mods now actually removes them from the game. Apply no longer sits at 100% looking hung. "Check for Mod Updates" tells you what it actually checked. Also: apply no longer logs a scary error on game versions whose item layout is unknown, and the Game Data grid reads the 2.0 item table at full depth again.

## v3.15

- **[v3.15.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.15.1)** -- _2026-08-24_ -- Store mods no longer apply only part of their edits.
- **[v3.15.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.15.0)** -- _2026-08-20_ -- Item price mods work again. Store mods can add stock again. Mods that identify a record by number alone now import. The Game Data grid says when it cannot read a table. Three more of the game's tables are readable, taking it to 55.

## v3.14

- **[v3.14.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.14.0)** -- _2026-08-13_ -- CDUMM reads 53 of the game's data tables, up from 29. Two table layouts shipped in 3.13.0 were wrong and have been withdrawn. One more field of the wanted-list table is read, taking it to all three.

## v3.13

- **[v3.13.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.13.0)** -- _2026-08-12_ -- CDUMM reads five more of the game's tables correctly. Twenty-two more of the game's tables can be read. Nothing that worked before changes.

## v3.12

- **[v3.12.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.12.0)** -- _2026-08-11_ -- Skill mods work again on the current game. Character Creator's Female Animations starts the game again. Status-group mods apply again.

## v3.11

- **[v3.11.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.11.0)** -- _2026-08-07_ -- A mod can no longer smuggle extra commands past you when CDUMM runs its script. A mod can no longer use an XML patch to stall CDUMM or read files off your disk. Both of these need a mod built on purpose to do it, so this is hardening rather than a fix for anything that has been reported happening. The warning after Apply no longer tells you a mod did nothing when it did.

## v3.10

- **[v3.10.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.10.0)** -- _2026-08-05_ -- CDUMM now tells you when a UI mod is too old for the current game. Status-group mods apply.

## v3.9

- **[v3.9.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.9.0)** -- _2026-08-04_ -- Item mods work again on the August 1 game update. Fixed a crash caused by a half-applied character mod. Four more kinds of mod apply instead of doing nothing. CDUMM finds Xbox and moved game installs it used to reject. Character Creator's race and gender picker appears again. Several places where CDUMM could have written to the wrong bytes now refuse instead.

## v3.8

- **[v3.8.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.8.0)** -- _2026-07-29_ -- Four more kinds of mod now apply instead of doing nothing. A wrong value can no longer be written when the game's layout shifts. A failed mod update can no longer delete the mod you already had. CDUMM reads game files it previously mistook for corrupt. When Apply is locked, it now tells you the real reason.

## v3.7

- **[v3.7.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.7.0)** -- _2026-07-27_ -- Character Creator mods apply again: equipslotinfo's record block size is read from your files instead of an older build's constant (#190), Character Creator 7.6's appearance / model fields are written (#302), and wrapper-nested race / gender packs show the picker. Ultra Hard Mode goes 0 of 5 to 5 of 5 -- nine of the eleven unknown buff-variant lengths derived, so the item walk no longer loses its place. Apply is blocked, not just flagged, after a mid-session game update (#307). Same-named nested folders import on Windows (#191). Variant packs keep the selected option across an update. macOS: window restores after closing the game (#300), Find Culprit Mod works (#299). Skipped-file notices are dark-theme readable and copyable.

## v3.6

- **[v3.6.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.6.0)** -- _2026-07-18_ -- `prefab_data_list` decoded again after the 1.13 relocation, unblocking Equip Everything and AXIOM Mask Mega Collection (#285). New `.cdmod` package format, including partial localization patches (#288, #290). Conflict detection compares record and field, not just filename (#292). Offset mods are re-anchored onto a rebuilt table, or refused with a reason, instead of corrupting it (#293). Long-path zip import fix (#191). Gear stat editor in the Game Data tab. New Format 3 operations: `clone_record`, `new_record`, `delete_record`, `array_append`, `match`. DMM Mod Builder parity: match-all, `$in`, inventory slots, character cooldowns, stat mods. Bug reports no longer report a phantom previous-session crash.

## v3.5

- **[v3.5.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.5.0)** -- _2026-07-08_ -- The Game Data tab: ~1.6M assets indexed and searchable, keyed data tables shown as decoded grids (only byte-verified fields render as values), DDS and Wwise previews. Make a mod from grid edits -- writes a shareable `.field.json` with no hex editor (#242). Item mods work again on game 1.13 via a version-adaptive `iteminfo` decoder; large iteminfo applies no longer stall the watchdog (#252, #248). Compound armor mods install fully (#241).

## v3.4

- **[v3.4.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.4.2)** -- _2026-06-30_ -- Text / string mods apply -- variable-length string entries are rewritten by key and the table index rebuilt (#224). The "Missing directory" error when disabling a folder-adding mod is fixed and names the mod (#225).
- **[v3.4.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.4.1)** -- _2026-06-23_ -- Item mods work again on game 1.12 (the June 20 item-table relayout, #219). One-click **Update All** button. Large-mod apply no longer killed early by the progress watchdog (#218).
- **[v3.4.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.4.0)** -- _2026-06-17_ -- `equipable_hash` equipment-unlock mods apply (#191). Bare ReShade `.addon64` mods install into bin64 (#202). Folder group survives a mod update (#161). Preset / toggle picker height capped (#196).

## v3.3

- **[v3.3.23](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.23)** -- _2026-06-16_ -- storeinfo 1.11 parser; AbyssGearUnlock equip-field resolver.
- **[v3.3.22](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.22)** -- _2026-06-13_ -- iteminfo 1.11 parser fix; update-status fixes.
- **[v3.3.21](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.21)** -- _2026-06-11_
- **[v3.3.20](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.20)** -- _2026-06-10_ -- Hotfix: mixing item mods no longer drops the JSON ones -- the whole-table change rebuilds against the live bytes (#191).
- **[v3.3.19](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.19)** -- _2026-06-10_ -- Item mods apply again after the item-table relayout (#182, #191); store `stock_data_list` mods (#183); equip-slot hash lists (#190); encrypted material mods like VAXIS Water Physics (#199); a "Game exe (skip Steam)" launch option; available updates no longer vanish from the list (#194).
- **[v3.3.18](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.18)** -- _2026-06-08_ -- Recovery no longer loops after a game update (#163); preset chooser keeps its Install button on screen (#200); character-creator mods ask race / gender first (#190).
- **[v3.3.17](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.17)** -- _2026-06-05_ -- Steam Launch works on more setups (#186); characterinfo mesh / model fields apply (#192); failed imports surfaced (#193); Crimson Browser preview textures kept (#193); Find Culprit disabled on Linux / macOS (#195); reimport keeps the original archive (#165).
- **[v3.3.16](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.16)** -- _2026-06-02_ -- Downloads and update checks fixed after the 1.09 patch (certifi trust store); self-update freeze properly fixed; mod version respects the manifest.
- **[v3.3.15](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.15)** -- _2026-05-29_ -- Self-update freeze fixes (#170/#172); Format 3 import retry for skipped mods (#167); iteminfo socket-field aliases (#171).
- **[v3.3.14](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.14)** -- _2026-05-27_
- **[v3.3.13](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.13)** -- _2026-05-26_
- **[v3.3.12](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.12)** -- _2026-05-23_
- **[v3.3.11](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.11)** -- _2026-05-22_
- **[v3.3.10](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.10)** -- _2026-05-20_ -- `gamedata/` wrapper import (#146); 4 GB texture-pack guard (#148).
- **[v3.3.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.9)** -- _2026-05-20_ -- DMM v3.1 missing-key handling; Format 3 macOS writer diagnostic.
- **[v3.3.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.8)** -- _2026-05-18_ -- Stale overlay-dir cleanup via a marker file (#141).
- **[v3.3.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.7)** -- _2026-05-18_ -- HAWT regression, updater hang, and macOS Format 3 diagnostic fixes.
- **[v3.3.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.6)** -- _2026-05-17_ -- Hide-on-launch toggle; HAWT protection; preset persistence; addon64 zip import; malformed-JSON line numbers; Format 3 + legacy collision fix.
- **[v3.3.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.5)** -- _2026-05-14_
- **[v3.3.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.4)** -- _2026-05-12_
- **[v3.3.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.3)** -- _2026-05-12_
- **[v3.3.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.2)** -- _2026-05-11_
- **[v3.3.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.1)** -- _2026-05-10_
- **[v3.3.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.3.0)** -- _2026-05-10_

## v3.2

- **[v3.2.16](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.16)** -- _2026-05-09_
- **[v3.2.15](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.15)** -- _2026-05-09_
- **[v3.2.14](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.14)** -- _2026-05-09_ -- hotfix
- **[v3.2.13](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.13)** -- _2026-05-09_
- **[v3.2.12](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.12)** -- _2026-05-08_ -- hotfix
- **[v3.2.11](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.11)** -- _2026-05-08_ -- hotfix
- **[v3.2.10](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.10)** -- _2026-05-08_
- **[v3.2.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.9)** -- _2026-05-05_
- **[v3.2.8.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.8.2)** -- _2026-05-03_ -- Diagnostic guard for stage_file absolute paths
- **[v3.2.8.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.8.1)** -- _2026-05-03_ -- Click-To-Update + revert + uninstall fixes
- **[v3.2.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.8)** -- _2026-05-03_ -- Game patch 1.05 fixes + multi-mod dir collision + launch-game CLI
- **[v3.2.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.7)** -- _2026-04-30_ -- plain XML drop + dropped-mod naming + robustness sweep
- **[v3.2.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.6)** -- _2026-04-30_ -- Format 3 list-of-dict writers, ASI/variant fixes, apply diagnostics
- **[v3.2.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.5)** -- _2026-04-29_ -- Multi-file partial-skip, stale-signature fallback, Format 3 hardening
- **[v3.2.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.4)** -- _2026-04-28_ -- Field-name JSON basename fix + BC7 texture rainbow-noise fix
- **[v3.2.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.3)** -- _2026-04-27_ -- Field-name JSON mods finally apply
- **[v3.2.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.2)** -- _2026-04-26_ -- Crimson Browser warning fix + Nexus update detection overhaul + UI polish
- **[v3.2.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2.1)** -- _2026-04-26_ -- CSS mod crash fix + Format 3 routing + auto-detect improvements
- **[v3.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.2)** -- _2026-04-25_ -- NexusMods Integration + One-Click Game Update Recovery

## v3.1

- **[v3.1.7.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.7.1)** -- _2026-04-24_
- **[v3.1.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.7)** -- _2026-04-24_ -- Post-update recovery + silent-stuck-apply fixes
- **[v3.1.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.6)** -- _2026-04-23_
- **[v3.1.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.5)** -- _2026-04-23_
- **[v3.1.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.4)** -- _2026-04-21_
- **[v3.1.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.3)** -- _2026-04-20_
- **[v3.1.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.1.1)** -- _2026-04-19_

## v3.0

- **[v3.0.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.0.4)** -- _2026-04-17_
- **[v3.0.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v3.0.0)** -- _2026-04-16_

## v2.5

- **[v2.5.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.5.0)** -- _2026-04-13_

## v2.4

- **[v2.4.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.4.4)** -- _2026-04-13_
- **[v2.4.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.4.3)** -- _2026-04-12_
- **[v2.4.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.4.2)** -- _2026-04-12_
- **[v2.4.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.4.1)** -- _2026-04-12_
- **[v2.4.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.4.0)** -- _2026-04-12_

## v2.3

- **[v2.3.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.3.1)** -- _2026-04-11_
- **[v2.3.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.3.0)** -- _2026-04-10_

## v2.2

- **[v2.2.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.9)** -- _2026-04-10_
- **[v2.2.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.8)** -- _2026-04-10_
- **[v2.2.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.7)** -- _2026-04-10_
- **[v2.2.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.6)** -- _2026-04-08_
- **[v2.2.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.5)** -- _2026-04-08_
- **[v2.2.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.4)** -- _2026-04-08_
- **[v2.2.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.3)** -- _2026-04-08_
- **[v2.2.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.2)** -- _2026-04-08_
- **[v2.2.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.1)** -- _2026-04-08_
- **[v2.2.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.2.0)** -- _2026-04-07_

## v2.1

- **[v2.1.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.1.9)** -- _2026-04-07_
- **[v2.1.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.1.8)** -- _2026-04-07_
- **[v2.1.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.1.2)** -- _2026-04-06_
- **[v2.1.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.1.1)** -- _2026-04-05_
- **[v2.1.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.1.0)** -- _2026-04-05_

## v2.0

- **[v2.0.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.0.3)** -- _2026-04-04_
- **[v2.0.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.0.2)** -- _2026-04-04_
- **[v2.0.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.0.1)** -- _2026-04-04_
- **[v2.0.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v2.0.0)** -- _2026-04-04_

## v1.9

- **[v1.9.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.9.4)** -- _2026-04-04_
- **[v1.9.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.9.3)** -- _2026-04-03_
- **[v1.9.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.9.2)** -- _2026-04-03_
- **[v1.9.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.9.1)** -- _2026-04-03_
- **[v1.9.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.9.0)** -- _2026-04-03_

## v1.8

- **[v1.8.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.9)** -- _2026-04-03_
- **[v1.8.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.8)** -- _2026-04-03_
- **[v1.8.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.7)** -- _2026-04-03_
- **[v1.8.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.6)** -- _2026-04-03_
- **[v1.8.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.5)** -- _2026-04-03_
- **[v1.8.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.4)** -- _2026-04-03_
- **[v1.8.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.3)** -- _2026-04-03_
- **[v1.8.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.2)** -- _2026-04-03_
- **[v1.8.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.1)** -- _2026-04-03_
- **[v1.8.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.8.0)** -- _2026-04-02_

## v1.7

- **[v1.7.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.7)** -- _2026-04-02_
- **[v1.7.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.6)** -- _2026-04-02_
- **[v1.7.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.5)** -- _2026-04-02_
- **[v1.7.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.4)** -- _2026-04-02_
- **[v1.7.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.2)** -- _2026-04-01_
- **[v1.7.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.1)** -- _2026-04-01_
- **[v1.7.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.7.0)** -- _2026-03-31_

## v1.6

- **[v1.6.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.6.3)** -- _2026-03-31_
- **[v1.6.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.6.2)** -- _2026-03-31_
- **[v1.6.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.6.1)** -- _2026-03-31_
- **[v1.6.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.6.0)** -- _2026-03-31_

## v1.3

- **[v1.3.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.3.0)** -- _2026-03-31_

## v1.2

- **[v1.2.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.2.1)** -- _2026-03-31_
- **[v1.2.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.2.0)** -- _2026-03-31_

## v1.1

- **[v1.1.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.1.2)** -- _2026-03-31_
- **[v1.1.1](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.1.1)** -- _2026-03-31_

## v1.0

- **[v1.0.9](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.9)** -- _2026-03-31_
- **[v1.0.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.8)** -- _2026-03-31_
- **[v1.0.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.5)** -- _2026-03-31_
- **[v1.0.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.4)** -- _2026-03-31_
- **[v1.0.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.3)** -- _2026-03-31_
- **[v1.0.2](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.2)** -- _2026-03-31_
- **[v1.0.0](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v1.0.0)** -- _2026-03-31_

## v0.9

- **[v0.9.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.8)** -- _2026-03-31_
- **[v0.9.7](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.7)** -- _2026-03-31_
- **[v0.9.6](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.6)** -- _2026-03-31_
- **[v0.9.5](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.5)** -- _2026-03-31_
- **[v0.9.4](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.4)** -- _2026-03-31_
- **[v0.9.3](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.9.3)** -- _2026-03-31_

## v0.7

- **[v0.7.8](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/tag/v0.7.8)** -- _2026-03-31_
