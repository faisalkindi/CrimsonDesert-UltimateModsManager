<p align="center">
  <img src="assets/cdumm-banner.png" alt="CDUMM Banner" width="100%">
</p>

<p align="center">
  <b>The only mod manager you need for Crimson Desert.</b><br>
  Every mod format. Every store (Steam, Epic, Xbox). One click.
</p>

<p align="center">
  <a href="https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases/latest"><img src="https://img.shields.io/github/v/release/faisalkindi/CrimsonDesert-UltimateModsManager?style=flat-square&color=2878D0&label=Download" alt="Download"></a>
  <a href="https://ko-fi.com/kindiboy"><img src="https://img.shields.io/badge/Support-Ko--fi-FF5E5B?style=flat-square&logo=ko-fi&logoColor=white" alt="Ko-fi"></a>
  <img src="https://img.shields.io/github/downloads/faisalkindi/CrimsonDesert-UltimateModsManager/total?style=flat-square&color=16A34A&label=Downloads" alt="Downloads">
</p>

> **CDUMM supports the current game version, 2.07.03. Turn on the runtime plugin before you install mods.** It is in **Settings > Game**, experimental and off by default. The game refuses to start if its archive list is changed, so the plugin hands your mods to the game while it runs and leaves the game's own files alone.
>
> - **Windows:** turn the setting on, then Apply.
> - **Linux (Proton):** the same, plus one Steam launch option. See [LINUX.md](LINUX.md).
> - **Mac:** the same, plus one Steam launch option (**Copy Launch Options** in the same place). You need 3.17.52 or later. See [MACOS.md](MACOS.md).
>
> A tester has played 2.07.03 with mods on a Mac. On Windows and Linux, mod support on 2.07.03 has been checked against the game's files but not yet in game. If the game won't start, use **Revert to Vanilla** or verify the game files in Steam. Progress is in [#458](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/issues/458).

---

## What's New

Recent releases, newest first. Every older version is in **[CHANGELOG.md](CHANGELOG.md)**, and the [Releases](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases) page has full notes and downloads (the in-app updater shows them too).

- **v3.17.65** — _January 2, 2027_ — **Mods that change the same file now follow your mod list, by AgentKush.** Changes no longer get lost or land in another file with the same name, and a mod that loses a file is named with the mod it lost to. Apply is faster with many mods. Press **Apply** once after updating.
- **v3.17.64** — _January 2, 2027_ — **CDUMM can update itself with one click, by AgentKush.** Press **Update now** and it downloads the new version, takes the old one's place and opens again. If the new one doesn't start, the old one comes back. It works from the update after this one.
- **v3.17.63** — _January 2, 2027_ — **Updating an ASI plugin no longer deletes it when only upper and lower case in its name changed, by AgentKush.** Plugins also show their version in more cases, the ASI page has an Add mod button, and pages open at once instead of sliding in.
- **v3.17.62** — _January 2, 2027_ — **When several JSON mods change the same number or word, the higher mod wins, by AgentKush.** Before, the later one in the file could win, or the two were mixed. The bundled ASI loader is now 9.7.4, the same file the co-op mod CDMP ships, so the two work side by side.
- **v3.17.61** — _January 1, 2027_ — **JSON mods work together with a mod that replaces the same file, by AgentKush.** Before, only one of them reached the game. Now both go in, and if they can't go together CDUMM names the one it left out. Old copies of outdated mods are no longer installed.
- **v3.17.60** — _January 1, 2027_ — **Badly made JSON mods no longer crash the import, by AgentKush.** The import says what is wrong with the file and goes on with the others. It also tells you when a byte patch doesn't fit your game version, and a mod from a zip or folder is no longer installed half-patched.
- **v3.17.59** — _January 1, 2027_ — **One mod that doesn't fit no longer stops the whole install, by AgentKush.** This is for the experimental "Install mods by editing archives in place" setting. The mod is left out whole, its card and the Apply message say why, and the other mods are installed.
- **v3.17.58** — _December 31, 2026_ — **Older table mods can be imported from a zip or a folder, by AgentKush.** Before, the same mod only worked as a bare `.json`. A mod with several patch files for the same game file now gets all of them, one mod's odd path can no longer stop every install, and about 230 more messages are in your language.
- **v3.17.57** — _December 31, 2026_ — **JSON mods that write the same game file differently now work together, by AgentKush.** Before, only one of them was installed. Where two JSON patches change the same value in a data table, the higher mod now wins, and more old bag and storage mods can work, such as CD Inventory Expander 2.5.0.
- **v3.17.56** — _December 31, 2026_ — **Small encrypted game files are read correctly, by AgentKush.** Mods that bring their own archive could give the game scrambled copies of small material, model and outfit files. A JSON mod with a signature also no longer moves other mods' changes to the same file, and a message says when one mod takes away another's changes to a list.
- **v3.17.55** — _December 30, 2026_ — **More broken or outdated mods no longer stop the others, by AgentKush.** Damaged or outdated archives, broken textures and patches that can't be checked are left out by name, and the rest installs. Two mods that change different files in the same game archive are now both installed. Outfit mods made for older game versions keep their shop entries, drops and recipes on 2.07.03.
- **v3.17.54** — _December 30, 2026_ — **One broken mod no longer stops the Apply for the others, by AgentKush.** CDUMM leaves out only the broken part, names the mod, and installs the rest. A comment in an XML mod, a comma in a texture mod's name or a deleted `CDMods/vanilla` folder no longer stops an Apply either.
- **v3.17.53** — _December 30, 2026_ — **More character, mission, vehicle, dialog and skill mods work, by AgentKush.** Mods that don't say which data table they change can be installed when CDUMM can work it out. A long Apply now shows what it is doing instead of looking frozen.
- **v3.17.52** — _December 29, 2026_ — **The Mac download can install mods now, with AgentKush's runtime plugin.** You no longer have to build the app yourself. OblixNeptune has played with it on a Mac up to game 2.07.03. On Linux and Steam Deck, CDUMM now notices when the game is running.
- **v3.17.51** — _December 29, 2026_ — **Old mods can work again with old game data from Steam, by AgentKush.** Some mods need the data of the game version they were made for. CDUMM now offers to fetch it with your own Steam account. More item, equipment and drop mods work too.
- **v3.17.50** — _December 29, 2026_ — **More mods work: ones that write new names straight into a record, by AgentKush.** The game only reads texts from its string tables, so CDUMM refused those mods. It now adds the words there, in every language. On a Mac, CDUMM's own title bar comes back after full screen.
- **v3.17.49** — _December 29, 2026_ — **More mods work: ones that carry a whole record of the game, by AgentKush.** Some tools export an item, shop or object as one block of raw bytes, which CDUMM refused. It now writes only what the mod changed in it, so your other mods' changes stay. Mods can also sell or drop DLC items in more shops and drop sets.
- **v3.17.48** — _December 28, 2026_ — **Outfits made for an earlier game version should no longer be invisible, by AgentKush.** Some outfit mods still use the game's old names for body parts, so their pieces didn't show when worn. CDUMM now gives them today's names when you press Apply, and says which mod it did that for.
- **v3.17.47** — _December 28, 2026_ — **Mods can change every data table, and two Mac fixes, by AgentKush.** The last base table and the five tables only the DLC has now work. Mods can pick records by what they hold, and one bad number no longer costs other mods their changes. On a Mac, the window's buttons stay in one corner and pages open at once.
- **v3.17.46** — _December 28, 2026_ — **CDUMM opens even when a Windows service hangs, by AgentKush.** If Windows' WMI service had stopped answering, CDUMM stayed in the task list and never showed a window. It no longer asks that service while starting.
- **v3.17.45** — _December 27, 2026_ — **Mods with a whole data table no longer block the others, and an Add mod button, by AgentKush.** CDUMM now makes only the changes such a mod's table holds, together with your other mods, and names one it can't use instead of refusing every Apply. You can add mods with a button instead of dragging them in, and CDUMM tells you when Windows blocks dragging because it runs as administrator.
- **v3.17.44** — _December 27, 2026_ — **Settings fit the window, and a faster Game look, by AgentKush.** Long descriptions in Settings now go on in a second line, so the boxes on the right are no longer off the side in smaller windows. The Game look is no longer slow in big windows and on Retina screens.
- **v3.17.43** — _December 27, 2026_ — **Mods no longer make the game's icons disappear, and a new look, by AgentKush.** A mod with its own icon list used to replace the game's whole list, or its own icons stayed blank. Now every mod's entries are added to the game's list, so outfit and icon mods work together. Settings has a new Look choice in the style of the game's menus. It is off unless you pick it, and some pages are still to be finished.
- **v3.17.42** — _December 27, 2026_ — **One bad mod no longer stops the others, by AgentKush.** Apply used to refuse everything when a mod's table change couldn't be used, when the game had a file's name in two folders, or when a mod's stored file was gone. Now only that part is left out, by name, and the rest installs. Mods can also change when an interaction or quest is allowed, for example so that a new mask counts as a mask for stealing.
- **v3.17.41** — _December 26, 2026_ — **New items and shop rows, XML patches and Russian texts, by AgentKush.** Mods that write out a whole new record now apply on many more tables. An XML patch puts in every entry it holds, and only where it says. Texts that mods add in Russian are no longer refused when the backup has no copy of that archive.
- **v3.17.40** — _December 25, 2026_ — **More up-to-date mods apply, by AgentKush.** Byte-patch mods made for game 2.07.02 or 2.07.03 were refused when CDUMM had no copy of the earlier game versions to compare with. It now ships a list of where those versions differ, so it can tell which one a mod was made for. Mods made for an earlier version are still refused.
- **v3.17.39** — _December 25, 2026_ — **CDUMM opens faster, and six fixes, by AgentKush.** The mod list and theme changes are quicker, and pages are built when you first open them. Mods keep their stored files when an archive is damaged or an update is cut off, a folder that can't be read no longer blocks other imports, an update no longer leaves two versions switched on, and logs no longer hold Nexus session ids or download keys. The bugs were found by paradoxsmokey-cyber.
- **v3.17.38** — _December 25, 2026_ — **Import and uninstall fixes, found by paradoxsmokey-cyber.** A batch uninstall whose Apply failed no longer removes the mods at a later Apply, mods dropped while CDUMM is busy start when it is done, and damaged ASI archives and mods that couldn't be removed are named with the reason.
- **v3.17.37** — _December 25, 2026_ — **Pick several options of a mod at once, by AgentKush.** Mods with a required part and optional ones open one window, and what you tick becomes one mod you can change later in its settings. Presets are only "pick one" when they really clash. Mods can also add new outfit parts to the game's part list. Not tested in game yet.
- **v3.17.36** — _December 24, 2026_ — **Imports keep every part of a mod, by AgentKush.** A field-name JSON, a byte patch or new game files next to another mod in the same archive are installed too, updates reuse the cards you have instead of adding a second set, and whatever can't be installed is named with the reason. Mods that add new items to a shop work on game 2.07.03. Not tested in game yet.
- **v3.17.35** — _December 23, 2026_ — **CDUMM is complete in all 16 languages, by AgentKush.** The Game Data tab, the mod maker and the messages after an import, Apply or revert follow your language, and the mod maker uses the game's own item names in it when they are installed. ASI plugin updates with the same size and file time are no longer missed.
- **v3.17.34** — _December 23, 2026_ — **Make a mod by picking items, shops and loot by name, and ASI mods and ReShade packs install whole, by AgentKush.** The Game Data tab opens on Make a mod. ASI mods bring their data folders and configs and take them away on uninstall, and ReShade preset packs install with their shaders and textures. Mods with old copies of game archives or cut-off textures are refused by name. Not tested in game yet.
- **v3.17.33** — _December 22, 2026_ — **Old byte-patch mods no longer stop the whole Apply on game 2.07, by AgentKush.** CDUMM turns a byte patch into field edits when it can prove which field was meant and refuses the rest with a reason, so your other mods still install. Most old byte-patch mods still can't be translated yet. Also, Apply now always runs after a CDUMM update (reported by yannickcare). Not tested in game yet.
- **v3.17.32** — _December 22, 2026_ — **Messages and docs describe the current game, by AgentKush.** The app, the README and the Mac and Linux pages no longer explain how CDUMM behaved on game 2.04 and 2.06, and the two install settings have shorter names. Mods install the same way as before.
- **v3.17.31** — _December 22, 2026_ — **More Format 3 mods work on game 2.07, by AgentKush.** All 135 tables are writable on 2.07.02 and 2.07.03, DMM exports are read the way DMM writes them, changes to DLC-only records go into the DLC copy, and translations, .cdmod localization patches and Format 3 strings go into 2.07's per-language string tables. The Game Data tab got a round of fixes too. Mods whose paths pass Windows' 260-character limit import again (reported by KoboltHai). Not tested in game yet.
- **v3.17.30** — _December 19, 2026_ — **Format 3 mods can do much more on game 2.07, by AgentKush.** List edits, text of another length, nested fields, new, cloned and deleted records and new store rows now work, through a new table engine that checks every rebuilt table before it is used. Changes that alter a table's size need the runtime plugin (Windows). Not tested in game yet.
- **v3.17.29** — _December 18, 2026_ — **Game 2.07.03 support by AgentKush.** The runtime plugin accepts game 2.07.03 on Windows, and Format 3 mods can write 133 of its tables (all 135 from 3.17.31). The plugin has a 2.07.03 Mac pin too, but the Mac download doesn't include the plugin yet, so on Mac CDUMM can't install mods. Untested in game.
- **v3.17.27** — _December 15, 2026_ — **Eleven fixes by AgentKush.** Removing a mod while it is applied now undoes it in the game, re-importing or updating a mod replaces the old version instead of stacking on it, switching a JSON mod's variant reaches the game, and Reimport and Start Recovery keep the variant you picked. Also fixes Nexus update status for two mods from one page, ASI mods that ship game files, 7z and RAR imports, and texture packs under one game folder.

---

## How It Works

Your original game files are **never modified**. Mods are applied through an overlay directory. Reverting is instant.

1. Download **CDUMM3.exe** and run it — no install needed
2. Welcome wizard guides you through language, theme, and game folder setup
3. Drop mods onto the window, or press **Add mod**, OR sign in to Nexus and use "Mod Manager Download" buttons
4. Click **Apply**

> If something goes wrong, click **Fix Everything** to restore clean state. After a Steam patch, click **Start Recovery** on the yellow banner.

---

## Supported Formats

| Format | Description |
|--------|-------------|
| `.zip` / `.7z` / `.rar` | Archives — auto-extracted, including nested zips for multi-language packs |
| Folders | Loose directories with PAZ/PAMT files or Crimson Browser mods. When a folder or archive holds several kinds of mod files, each part gets a card and anything left out is named |
| `.json` (byte-patch) | Offset-based JSON mods (`offset`, `original`, `patched`) |
| `.field.json` (field-name) | Field-name JSON mods — items, mounts, terrain, stages, regions, characters (appearance and animation swaps, mount re-summon cooldowns), buffs, drop sets, skills, stores (stock lists including appends and per-slot edits, reset timers, purchase currency), NPC dyers (colour groups, texture sets), and dye colour groups (colour lists). Accepts DMM's `array_append` shape. Supports both singular `target` and multi-target `targets: [...]` shapes. |
| `.cdmod` (v3.6) | Crimson Desert Mod Package — imports directly, including localization patches that tweak individual strings instead of replacing a whole language file |
| `.dds` | DDS texture mods with full PATHC index registration (BC1/BC3/BC4/BC5/BC7). A file shorter than its own header describes is refused by name |
| `OG_*.xml` | XML full replacement mods |
| `.asi` | ASI plugins — auto-detected, installed to `bin64/` with the data folders, configs and DLLs they ship (from a folder, `.zip` or `.7z`), and all of it removed again on uninstall |
| ReShade preset packs | A preset `.ini`, or a folder / `.zip` / `.7z` with presets, `Shaders/` and `Textures/`. Installed into ReShade's folders, with a Remove button per pack on the ReShade page. ReShade must be installed first |
| `.bnk` | Wwise soundbank mods |
| `.bat` / `.py` | Script installers — runs in console, captures changes |
| `.bsdiff` / `.xdelta` | Binary patches. When several game files could be a `.bsdiff`'s target, CDUMM asks you to name it after the file (`0035_0.paz.bsdiff`) |
| Whole game archives | A mod's own copy of `NNNN/N.paz`: only the files that differ from your game are imported, and a copy made for another game version is refused |
| Mixed archives | ZIPs with ASI + PAZ content — auto-separated |
| Multi-variant packs | Mods that ship multiple versions in one zip — variant picker appears. For mods with a required part and optional ones, the window lists the parts: tick the ones you want and they become one mod |

---

## Key Features

### Game Data & Mod Making (v3.5 – v3.13)
- **Make a mod by name** (v3.17.34): the **Game Data** tab opens on **Make a mod**: pick an item, shop or loot drop, change its price, stack size, stock or drop rate, add or remove things, and CDUMM makes a normal mod in the Mods tab or a file to share. Every change is tried on the game's tables first.
- **Browse the game's own data**: **Browse files** in the same tab indexes ~1.6M assets; search any of them and open a keyed data table as a decoded record grid.
- **Make mods without a hex editor** — edit a verified value in the grid (an item's price, a stack size…) and _Make mod from edits_ writes a shareable `.field.json`. Only fields verified byte-for-byte are editable, so you can't corrupt a file by hand. Editing in the grid isn't available on game 2.07 yet: its tables open read-only, so use Make a mod there.
- **Gear stat editor** (v3.6) — read and edit weapon / armour stats straight from the grid. Not available on game 2.07 yet.
- **Preview assets inline** — DDS textures (with a rotatable 3D view), Wwise audio (play / export to WAV), and text / structured formats, without leaving the app.
- **Keeps up with game patches** — a version-adaptive `iteminfo` decoder re-aligns to each record-layout change, so stackable-item, price, stat and socket mods keep applying byte-exact. It picks the layout by reading the file rather than by trusting a version number, and currently carries layouts up to the 4 September 2026 update.
- **Full table decoding** — all 136 base tables of the current game, their dlc_01 copies and the five tables only that DLC has open record by record (`schemas/layouts/`). Layouts are recovered from the game executable and held to exact byte-for-byte record tiling before acceptance.

### NexusMods Integration (v3.2)
- **One-click sign-in** — Login with Nexus opens your browser, you confirm, done. No API keys to copy and paste. CDUMM never sees your password.
- **Auto-check for mod updates** — every 30 minutes CDUMM checks Nexus for new versions of the mods you have installed. Outdated mods get a red "Click To Update" badge; current mods get a quiet green check.
- **Mod Manager Download buttons work** — toggle the handler in Settings and any "Mod Manager Download" button on a Nexus page sends the file straight to CDUMM. Premium users get one-click downloads; free users get sent to the right Files tab.
- **Manual API key still supported** — tucked behind an Advanced toggle in Settings if you'd rather paste your own key.

### Game Update Recovery (v3.2)
- **One-click recovery after Steam patches.** Yellow banner appears on launch, click Start Recovery, watch a 4-step progress bar repair everything: verify your game files, regenerate every mod against the new game version, reapply.
- **Old game data from Steam, when a mod needs it.** Some byte-patch mods were made for a game version whose tables CDUMM doesn't ship. It can download just those tables from Steam with your own account: scan a QR code in the Steam app, or type your name and password, which CDUMM never stores. Use **Fetch old game data** on the mod's card. Nothing in the game folder changes, and it may not make the mod work.
- **Two triggers, one banner.** Catches normal Steam patches AND any other change to your game files (antivirus rewrites, manual edits, half-finished Steam Verify).
- **Apply is blocked, not just flagged, if the game updates while CDUMM is open** (v3.7) — applying mods built against the old files could crash the game on launch, so it stops and points you at Rescan Game Files, which unlocks it again straight away.
- **Mods that can't be auto-recovered get safely disabled** instead of corrupting your save. CDUMM tells you which ones so you can drop their original archive back in.

### Performance
- **Apply is hundreds of times faster on big mod sets** (v3.2). Conflict detection is near-instant; cross-mod byte merging runs hundreds of times faster than the v3.1 line.
- **Batch import** — drop dozens of mods at once, single-process import
- **Fast apply** — overlay cache + Rust native engine, applies in seconds
- **~80 MB exe** — single standalone binary, no install needed

### Resilience
- **One bad mod can't kill the apply** (v3.2.3) — broken changes are skipped with a clear log naming the mod, the rest of your stack still applies
- **Fix Everything** — one click restores clean vanilla state if anything goes sideways
- **Atomic apply** — partial failures roll back; no half-applied state on disk

### Mod Management
- **Entry-level composition** — multiple mods safely modify the same PAZ file
- **Semantic merging** — field-level diffing for PABGB data tables
- **Conflict detection** — see exactly what overlaps and why. Compared at record and field level (v3.6), so two mods editing different items in the same table aren't flagged against each other
- **Override mode** — mod authors can declare conflict winners in `modinfo.json`
- **Partial apply opt-in** (v3.2.3) — authors can mark a mod as "apply what fits" for cost-only / scalar tweaks
- **Load order** — drag-and-drop reordering with folder groups
- **Configurable mods** — preset picker for multi-variant mods, per-patch toggle, multi-version pack picker (v3.2.3)

### Game Integration
- **Auto-detection** — finds your game on Steam, Epic Games, or Xbox Game Pass
- **Game update detection** — surfaces the Recovery banner the moment Crimson Desert patches
- **ASI management** — full plugin page with version tracking, enable/disable, config editing
- **Launch game** — start Crimson Desert directly from the manager

### Interface
- **Card-based UI** — Fluent Design with drag-reorder and folder groups
- **Welcome wizard** — guided first-time setup with store logos
- **In-app Patch Notes** — Settings → About → View Patch Notes opens the full version history any time
- **Light & Dark themes** — choose during setup or switch anytime
- **Two looks** — the classic one, or one in the style of the game's menus (Settings > Personalization > Look, after a restart)
- **16 languages** — English, Deutsch, Español, Français, 한국어, 日本語, 简体中文, 繁體中文, العربية, Italiano, Polski, Русский, Türkçe, Українська, Bahasa Indonesia, Português. Corrections to the translations are welcome.

### Safety
- **Apply preview** — see what changes before modifying anything
- **Verify game state** — scan all files, see vanilla vs modded
- **One-click revert** — restores all files including PATHC and PAMTs
- **Crash recovery** — atomic commits with `.pre-apply` markers
- **Find Culprit** — auto-bisect tool that finds which mod crashes the game by toggling halves on and off until stable. It launches the game through Steam, so it needs a Steam install, and it doesn't run on the current game yet. If a round can't be tested, it stops without blaming a mod

---

## Installation

### Standalone Executable (Recommended)

Download `CDUMM3.exe` from the [Releases](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/releases) page. No Python required. Just run it.

On macOS (Apple Silicon), download `CDUMM-<version>-macos-arm64.dmg` from the same page; [MACOS.md](MACOS.md) covers the two permission steps the first launch needs. ASI plugins and ReShade addons can't run on the native Mac game, so CDUMM skips them on import and names the files it skipped. On Linux, see [LINUX.md](LINUX.md) for the native and Wine setups; under Proton, ASI mods and the runtime plugin need `WINEDLLOVERRIDES="winmm=n,b" %command%` in Steam's Launch Options.

The Releases page is where current builds are published, and where the in-app updater looks for new ones. From 3.17.64 on, **Update now** in CDUMM replaces the program and restarts it, on Windows and macOS. If CDUMM can't write to its own folder, the new file goes to your Downloads folder instead.

### Run from Source

Requires Python 3.10+.

```bash
git clone https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager.git
cd CrimsonDesert-UltimateModsManager
pip install -e .
py -3 -m cdumm.main      # Windows
python3 -m cdumm.main    # macOS / Linux
```

### Building the Executable

```bash
# Optional: build and install the Rust native accelerator (cdumm_native) first
pip install maturin
(cd native && python -m maturin build --release)
pip install native/target/wheels/cdumm_native-*.whl

# Build the standalone Windows executable
# (needs a Rust toolchain and PowerShell: build.py first builds the runtime
# plugin with runtime/cdumm_runtime/build-asi.ps1, and stops if that fails or
# leaves no runtime/cdumm_runtime/dist/CdummRuntime.asi)
pip install pyinstaller
python scripts/build.py        # runs: build-asi.ps1, then pyinstaller cdumm.spec --clean
# Output: dist/CDUMM.exe — rename to CDUMM3.exe for distribution
```

---

## Requirements

- Windows 10/11 (or Linux via Wine 11 — see [LINUX.md](LINUX.md), or
  macOS — see [MACOS.md](MACOS.md))
- Crimson Desert from Steam, Epic Games Store, Xbox Game Pass, or
  the native macOS build

> **macOS:** native port (no Wine), Apple Silicon only. Each release
> includes `CDUMM-<version>-macos-arm64.dmg`, ad-hoc signed rather than
> notarised; [MACOS.md](MACOS.md) has the first-launch steps and the
> run-from-source route. ASI plugins and `nxm://` Mod Manager Download
> buttons are not available on macOS.

---

## Storage

By default, CDUMM keeps all of its working data (imported mods, vanilla snapshots, overlays, caches) in a `CDMods/` folder next to the game install, so for a Steam install that lands at `E:\SteamLibrary\steamapps\common\Crimson Desert\CDMods\`. This keeps everything next to the game it belongs to and survives moves of the game folder.

### Changing the location

If you want CDMods on a different drive (smaller SSD, dedicated mods drive, network share), open **Settings**, scroll to **Mod storage location**, and click **Change...**. Pick any empty folder on a writable drive, outside the current `CDMods/` folder. CDUMM updates the override, migrates the existing `CDMods/` contents to the new path, and points its stored mod paths at the new location. If you move the whole game folder with `CDMods/` inside it, CDUMM picks up the new location on its next launch.

### Migration safety

The migration is atomic with checksum verification. CDUMM copies every file from the old location to the new one, verifies each copy by hash, and only then removes the source. While this is in progress, a `.cdumm_migration_in_progress` marker file lives at the destination.

If a migration is interrupted partway through (network drive drops out, drive runs out of space, power loss, anything), the marker file stays behind. On the next launch CDUMM sees the marker and surfaces a recovery prompt instead of treating the half-copied destination as the live data. The original source is left intact until every byte at the destination has been verified, so an interrupted migration never loses data.

### Junction workaround (advanced)

If you would rather keep the path stable at the default `<game>\CDMods\` while the actual data lives on another drive, you can use a directory junction:

```
mklink /J "E:\SteamLibrary\steamapps\common\Crimson Desert\CDMods" "D:\CDMods"
```

This is supported but not the recommended path for most users. The Settings override is simpler, has explicit migration with checksums, and survives game folder moves better than a junction does. Use the junction only if you have a specific reason (for example, sharing one CDMods folder across multiple game installs).

---

## For Mod Authors

CDUMM supports these fields in `modinfo.json`:

```json
{
  "name": "My Mod",
  "version": "1.0",
  "author": "You",
  "description": "What it does",
  "conflict_mode": "override",
  "target_language": "ko"
}
```

- `conflict_mode: "override"` — your mod always wins conflicts regardless of load order
- `target_language` — marks the mod as a language/localization mod, shows a badge

### JSON byte-patch flags

```json
{
  "patches": [...],
  "allow_partial_apply": true
}
```

- `allow_partial_apply: true` (v3.2.3) — when some bytes drift after a game patch, CDUMM will apply the verified changes and skip the mismatched ones with a clear log instead of rejecting the whole mod. Useful for cost-only / scalar mods like Refinement Cost Reforged. Default is `false` — mismatches still reject so a half-broken mod can't crash structural data tables.

JSON patches also support `editable_value` metadata for inline value editing in the config panel.

On the current game, a byte patch on a data table (`.pabgb`) is turned into Format 3 field edits when CDUMM can prove which field the author meant: every original byte matches a game build CDUMM holds, the change is a plain value, and the record and field still exist with the value the author saw. The rest of that mod's changes are refused with a reason, and your other mods still install. A patch whose originals all match the installed table could still have been made for an earlier version, so CDUMM also checks that no earlier table could hold them, using a shipped list of where the tables differ ([docs/OLDER_TABLE_MAPS.md](docs/OLDER_TABLE_MAPS.md)). CDUMM holds the installed game's tables, so most patches made for older game versions can't be translated yet; `CDUMM_SOURCE_BANK` can point at a folder of older builds' tables. A patch to a table's header still stops the Apply.

### Field-name JSON mods (Format 3)

CDUMM supports the field-name JSON format (`.field.json`) for these tables: items (`iteminfo.pabgb`), mounts (`vehicleinfo.pabgb`), terrain (`fieldinfo.pabgb`), stages (`stageinfo.pabgb`), regions (`regioninfo.pabgb`), characters (`characterinfo.pabgb` — the appearance and animation fields character-swap mods set, and mount re-summon cooldowns), buffs (`buffinfo.pabgb`), drop sets (`dropsetinfo.pabgb`), skills (`skill.pabgb`), stores (`storeinfo.pabgb`), NPC dyers (`npcinfo.pabgb` — the dye colour-group and texture-set lists), dye colour groups (`dyecolorgroupinfo.pabgb`), and wanted-bounty prices (`wantedinfo.pabgb` — the `increase_price` field). Since the 4 September 2026 update the game names these files `<table>.staticinfobody` (`iteminfo.staticinfobody` and so on); a target may use either name. Other tables show a clean "no schema for this table yet" message naming the missing schema. See `field_schema/README.md` to author a schema for an unsupported table.

On the current game, Format 3 mods can write all 136 base tables and the five tables only the dlc_01 DLC has (`factionmanagement`, `managementbuffinfo`, `managementneedssynergyinfo`, `npcfriendlyinfo`, `npcnameinfo`), listed in `schemas/layouts/writable/2.07.02.json` (2.07.02 and 2.07.03 have the same tables) and checked against each table's exact SHA-256. List edits, text of another length, nested fields and new, cloned or deleted records work too; a change that alters a table's size, or one to a table only a DLC has, needs the runtime plugin. On a game without that DLC, those changes are left out by name and the rest of the mod applies. A change CDUMM can't place is refused rather than written to the wrong byte. [docs/FORMAT3_OPS.md](docs/FORMAT3_OPS.md) lists the operations.

Both file shapes work: the original singular `{"format": 3, "target": "iteminfo.pabgb", "intents": [...]}` and the newer multi-target `{"format": 3, "targets": [{"file": "...", "intents": [...]}, ...]}` form. The `op` key is optional and defaults to `"set"`.

---

## Credits

- **Lazorr** — PAZ parsing and repacking tools
- **PhorgeForge** — JSON byte-patch mod format
- **993499094** — PATHC texture format reference
- **callmeslinkycd** — Crimson Desert PATHC Tool
- **p1xel8ted** — Performance analysis
- **NattKh** — Field-name JSON mod format reference
- **Potter420 (corin)** — `crimson-rs` ItemInfo schema port (MIT)
- **HaZt** — German translation
- **Kyo-70** — Brazilian Portuguese translation
- **Code contributors** — everyone listed on GitHub's [contributors page](https://github.com/faisalkindi/CrimsonDesert-UltimateModsManager/graphs/contributors)

---

## Support

If CDUMM saves you time, consider supporting development:

[![Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/kindiboy)

## License

MIT