"""Changelog data and patch notes dialog for CDUMM."""

import re

from PySide6.QtWidgets import QTextBrowser

from qfluentwidgets import (
    BodyLabel,
    MessageBoxBase,
    SubtitleLabel,
)

from cdumm.i18n import tr

# Changelog entries — newest first. Add new versions at the top.
# UNRELEASED entries land here, no version field, no date. At tag time
# move them up under a real {"version": "X.Y.Z", "date": "..."} block.
# This keeps __version__ stable until you actually cut a release.
_UNRELEASED_NOTES: list[str] = [
]

CHANGELOG = [
    {
        "version": "3.17.65",
        "date": "2027-01-02",
        "notes": [
            "<b>Press Apply once after updating.</b> Your installed mods get these fixes then. You don't need to import anything again.",
            "<b>Mods that change the same file now follow your mod list.</b> Some changes could get lost, or end up in another file with the same name, without a word. Now the mod higher in the list wins, and the other one is named with the file and the mod it lost to. By <b>AgentKush</b> (#687).",
            "<b>A mod that only gives a file's name finds the right file.</b> The game has several files with the same name, and CDUMM used to take the first. It now takes the one the mod's changes fit. If they fit two files equally well in one archive, the mod is left out and named. By <b>AgentKush</b> (#687).",
            "<b>Two mods no longer mix inside one number or word</b> when both bring the whole file: 15px and 90px could become 95px. By <b>AgentKush</b> (#687).",
            "<b>Apply is faster with many mods.</b> It reads the game's big file lists once instead of several times.",
            "A zip or folder mod for an older game version is now refused when you import it, if its changes don't fit and the game has several files with the name it gives. It used to be added with a note.",
        ],
    },
    {
        "version": "3.17.64",
        "date": "2027-01-02",
        "notes": [
            "<b>CDUMM can now update itself with one click.</b> Press <b>Update now</b> and it downloads the new version, closes, takes the old one's place and opens again. This starts with the update after this one. By <b>AgentKush</b> (#685).",
            "<b>If the new version doesn't start, the old one comes back by itself.</b> The download is only used if it matches the size and checksum GitHub lists. If CDUMM can't write to its own folder, the file goes to Downloads as before. By <b>AgentKush</b> (#685).",
            "<b>An update waits until running work is done</b>, such as an Apply, an import or a download from Nexus. By <b>AgentKush</b> (#685).",
            "You don't need to press Apply or import anything again. Not tried on a Mac or under Wine/Proton yet.",
        ],
    },
    {
        "version": "3.17.63",
        "date": "2027-01-02",
        "notes": [
            "<b>Updating an ASI plugin from Nexus no longer deletes it when only upper and lower case in its name changed.</b> Updating Chat.asi to a version called chat.asi removed the plugin you had just installed. If one of yours went missing after an update, install it again. By <b>AgentKush</b> (#683).",
            "<b>ASI plugins show their version in more cases.</b> CDUMM now reads it from names such as CDMP-0.5.190.zip, or else from the plugin file itself. By <b>AgentKush</b> (#683).",
            "<b>The ASI page has an Add mod button next to New Folder, and pages open at once.</b> They used to slide in, so a quick click could miss the button. By <b>AgentKush</b> (#683).",
            "You don't need to press Apply or import anything again. Checked in the app's own window with test plugins, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.62",
        "date": "2027-01-02",
        "notes": [
            "<b>When several JSON mods change the same number or word, the higher mod now wins.</b> Before, the one that came later in the file could win, or the two were mixed into a value neither mod asked for. By <b>AgentKush</b> (#680).",
            "<b>Next to a mod that replaces the whole file, each JSON mod now counts at its own place in the list.</b> Before, a low JSON mod could win just because another JSON mod was high up. If two mods can't go together, only the one that clashes is left out, and it is named. By <b>AgentKush</b> (#680).",
            "<b>The bundled ASI loader is now version 9.7.4</b>, the same file the co-op mod CDMP ships, so you can use both without turning off \"Manage ASI loader\". By <b>AgentKush</b> (#681).",
            "Click Apply once after updating. You don't need to import anything again. Data tables aren't affected. Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.61",
        "date": "2027-01-01",
        "notes": [
            "<b>JSON mods now work together with a mod that replaces the same file.</b> Before, only one of them reached the game. Now both go in, and where they change the same thing the higher mod wins. If they can't go together, CDUMM names the one it left out and says why. By <b>AgentKush</b> (#678).",
            "<b>Old copies of outdated mods are no longer installed.</b> A mod imported from a zip or folder for an older game version could still get in after its changes were refused. You don't need to import it again. By <b>AgentKush</b> (#678).",
            "<b>Mods that allow a partial install now get every change that fits</b>, also when you imported them as a bare .json. By <b>AgentKush</b> (#678).",
            "<b>The list of changes on a mod's card now matches what Apply switches off.</b> In some mods, switching off one change switched off another. By <b>AgentKush</b> (#678).",
            "Data tables aren't affected. Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.60",
        "date": "2027-01-01",
        "notes": [
            "<b>A badly made JSON mod no longer crashes the import.</b> The import says what is wrong with the file, and the other mods you dropped with it still go in. By <b>AgentKush</b> (#676).",
            "<b>The import tells you when a byte patch doesn't fit your game version</b>: which file, how many changes, and why. Until now you only found out at Apply. By <b>AgentKush</b> (#676).",
            "<b>A mod from a zip or folder is no longer installed half-patched.</b> If not all of its changes to a game file fit, CDUMM leaves that file alone, as it already did for a bare .json. Mods you installed earlier keep their old copy until you import them again. By <b>AgentKush</b> (#676).",
            "<b>Updating a mod no longer switches off the wrong changes.</b> Changes you switched off stay off only if the new version has the same changes. By <b>AgentKush</b> (#676).",
            "Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.59",
        "date": "2027-01-01",
        "notes": [
            "<b>One mod that doesn't fit no longer stops the whole install.</b> This is for the experimental setting \"Install mods by editing archives in place\". A mod that can't be written that way is left out whole, and the others are installed. Apply names each mod it left out and says why. By <b>AgentKush</b> (#674).",
            "<b>The card of a mod that was left out shows SKIPPED</b>, and its tooltip says that the mod isn't in the game and why. By <b>AgentKush</b> (#674).",
            "<b>Find Culprit stops when a mod had to be left out</b>, instead of counting a round without that mod. By <b>AgentKush</b> (#674).",
            "Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.58",
        "date": "2026-12-31",
        "notes": [
            "<b>Older table mods can be imported from a zip or a folder.</b> Some JSON mods that change data tables only worked as a bare <code>.json</code>, and the same mod in a zip was called incompatible. Now it is accepted when Apply can make its changes, and the mod check report says the same as Apply. If a mod was refused before, import it again. By <b>AgentKush</b> (#670).",
            "<b>One mod can no longer stop every install by writing a table's path with backslashes.</b> It is applied like any other. By <b>AgentKush</b> (#670).",
            "<b>A mod with several patch files gets all of them.</b> When two of its JSONs changed the same game file, only the last one was installed. Now all are, and a JSON that doesn't fit is named. If you have such a mod, import it again. By <b>AgentKush</b> (#671).",
            "<b>About 230 more messages are in your language</b>, in all 15 translations. A reason that stops many changes is said once, and the bug report keeps the part of a crash that says what crashed. By <b>AgentKush</b> (#672).",
            "Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.57",
        "date": "2026-12-31",
        "notes": [
            "<b>JSON mods that write the same game file differently now work together.</b> One mod may write <code>x.html</code> and another <code>ui/x.html</code>. Each got its own copy of the file and only one was installed, so the other mods were lost without a word. Now they all go into one copy, and where they change the same bytes the higher mod wins. By <b>AgentKush</b> (#667).",
            "<b>The higher mod wins a value in a data table.</b> When two JSON patches changed the same value, the lower mod won and the higher one was refused. Now it is the other way round, and a message names both mods. By <b>AgentKush</b> (#668).",
            "<b>More old bag and storage mods can work.</b> JSON mods that count their offsets from a signature were always refused on data tables. <i>CD Inventory Expander 2.5.0</i> works now, with 448 and 700 slots, once CDUMM has game 1.13's table: click <b>Fetch old game data</b> when CDUMM offers it. For other mods the message names what is missing. By <b>AgentKush</b> (#666).",
            "<b>CDUMM3.exe now carries its name, publisher and version</b>, which Windows shows in the file's properties.",
            "You don't need to import mods again. Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.56",
        "date": "2026-12-31",
        "notes": [
            "<b>Small encrypted game files are read correctly.</b> CDUMM guessed which files in the game's archives are encrypted and got about 19,000 wrong, mostly small material, model and outfit files. Mods that bring their own archive could give the game scrambled copies of them, and the Game Data tab showed them as raw bytes. Now CDUMM goes by the archive's own mark. If such a mod was imported with an earlier version and still doesn't work, import it again. By <b>AgentKush</b> (#663).",
            "<b>A JSON mod with a signature no longer moves other mods' changes to the same file.</b> Each patch now counts its offsets from its own signature. If the file doesn't have it, only that mod's changes to that file are left out, with the reason. By <b>AgentKush</b> (#662).",
            "<b>A message now says when one mod takes away another's changes to the same list.</b> It names both mods and the field. Before, a lower mod's added item could be gone without a word. By <b>AgentKush</b> (#664).",
            "Checked against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.55",
        "date": "2026-12-30",
        "notes": [
            "<b>More broken or outdated mods no longer stop the others.</b> A damaged archive, a mod archive made for another game version, a texture that isn't a real DDS file or is cut short, or a byte patch without the original bytes is now left out, and a message names the mod, the file and the reason. The rest installs. By <b>AgentKush</b> (#659).",
            "<b>Two mods that change different files in the same game archive are now both installed.</b> Before, if both replaced the whole archive, only the higher one was. Where two changes can't be combined, the higher mod's file is used and the other mod is named (#659).",
            "Fixed JSON patches on a file from another mod's pack that could end up where the game never loads them (#659).",
            "<b>Outfit mods made for older game versions install more of what they add.</b> New outfits lost their shop entries, drops and recipes on 2.07.03 because one old field was refused. In five outfit mods AgentKush tried, all 1,083 changes are taken now instead of 547. By <b>AgentKush</b> (#660).",
            "A mod can also copy an item that only the DLC has. The message says that the mod needs that DLC (#660).",
            "The first three points are for installing with the runtime plugin. The in-place way still refuses everything over one unsuitable mod.",
            "Checked with real mods and more than 1,000 randomly damaged ones against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.54",
        "date": "2026-12-30",
        "notes": [
            "<b>One broken mod no longer stops the Apply for the others.</b> If a mod has an empty or damaged file, or a change CDUMM can't make sense of, only that part is left out, and a message names the mod. The rest installs. By <b>AgentKush</b> (#657).",
            "<b>Three things stopped every mod although no mod was broken</b>, and are fixed: a comment or stray text in an XML mod, a comma in the name of a texture mod, and a deleted CDMods/vanilla folder (#657).",
            "Some faults still stop the whole Apply, for example a texture that isn't a real DDS file.",
            "Checked with damaged mods on a small made-up game and against the real game's files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.53",
        "date": "2026-12-30",
        "notes": [
            "<b>More mods work on game 2.07.03.</b> CDUMM now knows the names that mods use for characters, missions, vehicles, interactions, dialogs and skills. By <b>AgentKush</b> (#653).",
            "<b>Skill mods made with a hex tool</b> go to the right level and buff of the skill, also when the game added or moved buffs since the mod was made. If CDUMM can't tell which buff is meant, it leaves that change out and says why (#653).",
            "<b>Mods that don't say which data table they change can be installed</b>, such as CD Food Cooldown JSONv3. CDUMM works out the table from the mod's fields and tells you which one it used. If it can't be sure, it says what the author has to add. By <b>AgentKush</b> (#654).",
            "<b>Import some packs again:</b> in a pack where each version names one table with \"target\", the version you picked lost all its changes without a message. New imports are fixed; a pack you already installed has to be imported once more (#654).",
            "<b>A long Apply no longer looks frozen.</b> The progress line says what CDUMM is doing and counts the seconds. On slower PCs a large Apply could also be stopped by mistake, because it had said nothing for three minutes. By <b>AgentKush</b> (#655).",
            "Checked against the game's own files, not in the running game yet.",
        ],
    },
    {
        "version": "3.17.52",
        "date": "2026-12-29",
        "notes": [
            "<b>Mac: the download can install mods now.</b> It includes the CDUMM runtime plugin, so you no longer have to build the app yourself. Turn the plugin on in Settings > Game, press Apply, then use \"Copy Launch Options\" there and paste the line into the game's Launch Options in Steam. The plugin is by <b>AgentKush</b>.",
            "<b>OblixNeptune</b> has played with the plugin on a Mac up to game 2.07.03, with many kinds of mods and for hours at a time. The game crashed now and then on that Mac; the crash looked into came from the game itself.",
            "<b>Linux and Steam Deck: CDUMM notices when the game is running.</b> Before, Apply went ahead while the game was open, Find Culprit couldn't see the game, and ReShade presets could be switched while it ran. By <b>AgentKush</b> (#651).",
            "The Linux fix was tested with a stand-in for the game, not with the real game under Proton yet.",
        ],
    },
    {
        "version": "3.17.51",
        "date": "2026-12-29",
        "notes": [
            "<b>Mods made for an older game version can work again.</b> Some of them can only be converted with the game data of the version they were made for. When Apply refuses such a mod, CDUMM now offers to fetch just that data from Steam, with your own account, and then you can apply again. By <b>AgentKush</b> (#582).",
            "<b>Fetching is your choice.</b> The window opens by itself only once per mod and table, and a \"Fetch old game data\" button stays on the mod's card for later. It doesn't help every mod.",
            "<b>Signing in to Steam:</b> scan a QR code, or use your name and password. The password is never saved. CDUMM signs out again after the fetch unless you tick \"Stay signed in\". The data goes to CDUMM's own folder, never the game folder.",
            "<b>More item, equipment and drop mods work.</b> CDUMM now knows the names they use for equipment slots, item values, inventories, item uses, some buffs and drops. By <b>AgentKush</b> (#648).",
            "<b>Two mods that add an equipment slot with the same number:</b> the one with the higher priority keeps it, and CDUMM names both. By <b>AgentKush</b> (#648).",
            "The Steam sign-in and download were tested on real Steam by AgentKush on Windows, and an earlier version on a Mac by a tester. The mod changes were tested on the real game files, but not with the running game yet.",
        ],
    },
    {
        "version": "3.17.50",
        "date": "2026-12-29",
        "notes": [
            "<b>More mods work: ones that write a new name or text straight into a record.</b> The game doesn't read words there, only the number of a text in its string tables, so CDUMM refused those mods. It now adds the words to the string tables under the number the mod gives, in every language of the game. By <b>AgentKush</b> (#645).",
            "The words count as English. If a mod ships its own text for a language, that language shows it. The game's own texts are never changed this way.",
            "<b>When two mods give one new text different words, CDUMM says so</b> and names the words that are shown. By <b>AgentKush</b> (#645).",
            "<b>One broken text no longer costs every mod its texts.</b> CDUMM leaves out a text that holds half of a character and names it. By <b>AgentKush</b> (#645).",
            "<b>Mac: CDUMM's own title bar comes back after full screen.</b> The system's bar could stay on top of it, hide the menu button and keep the window from being dragged. By <b>AgentKush</b> (#646).",
            "This was tested on the real game files, but not with the running game or on a Mac yet.",
        ],
    },
    {
        "version": "3.17.49",
        "date": "2026-12-29",
        "notes": [
            "<b>More mods work: ones that carry a whole record of the game.</b> Some tools export an item, shop or object as one block of the game's raw bytes (<code>_blob_b64</code>), and CDUMM refused those mods. It now compares the block with the game's own record and writes only what the mod changed, so your other mods' changes to the same record stay. By <b>AgentKush</b> (#643).",
            "<b>Mods can sell or drop items only the DLC has in more places.</b> If the DLC's copy doesn't have that shop or drop set yet, CDUMM adds it there. The base game's shop stays as it is without the DLC. By <b>AgentKush</b> (#643).",
            "<b>A new shop row can be unlocked by a knowledge</b>, the way the game's own rows are. By <b>AgentKush</b> (#643).",
            "<b>When two mods change the same thing, CDUMM says which one's change is lost.</b> This covers mods that carry whole records. By <b>AgentKush</b> (#643).",
            "<b>One change that fails unexpectedly no longer costs the other mods theirs.</b> CDUMM leaves out that one change and names it. By <b>AgentKush</b> (#643).",
            "If a mod's block was made for an older game version and still fits, it can put older values back. CDUMM says so after Apply.",
            "This was tested on the real game files, but not with the running game yet.",
        ],
    },
    {
        "version": "3.17.48",
        "date": "2026-12-28",
        "notes": [
            "<b>Outfits made for an earlier game version should no longer be invisible.</b> Some outfit mods still use the game's old names for body parts, so their pieces were in your bag but didn't show when worn. CDUMM now gives those pieces today's names when you press Apply, and tells you which mod it did that for. The mod's own files stay as they are. By <b>AgentKush</b> (#641).",
            "<b>If you have such an outfit, press Apply once</b> after updating.",
            "<b>Two outfit mods no longer conflict</b> just because one uses the old name of a part and the other the new one. By <b>AgentKush</b> (#641).",
            "If you install mods in place, into the game's own files, the old names stay as they are.",
            "This was tested on the real game files, but nobody has worn a repaired outfit in the game yet.",
        ],
    },
    {
        "version": "3.17.47",
        "date": "2026-12-28",
        "notes": [
            "<b>Mods can now change every data table of the game.</b> The last base table CDUMM couldn't read (<code>dyeingcolorpalleteinfo</code>) and the five tables only the DLC has now work, and the Game Data tab shows them. The DLC's five need the CDUMM runtime plugin. Without the DLC, changes to them are left out by name and the rest of the mod is applied. By <b>AgentKush</b> (#636).",
            "<b>If you have the DLC, build the Game Data index again once</b> to find the DLC's tables there. The tab reminds you.",
            "<b>One bad number no longer costs the other mods their changes.</b> A number too large for its field now refuses only that one change. It used to drop every mod's changes to that table. By <b>AgentKush</b> (#636).",
            "<b>Mods can pick records by what they hold.</b> A Format 3 <code>match</code> now takes tests such as more than, one of, contains, and and/or, also on values inside lists, and reads the DLC's own copy of a table too. By <b>AgentKush</b> (#637).",
            "<b>A mod that changes every element of a list changes the right ones</b>, also when another mod added or removed some. Before, the wrong drop could be changed. By <b>AgentKush</b> (#637).",
            "<b>On a Mac, the window's buttons stay in one corner.</b> They jumped to the left, on top of the menu button. They now look like the ones on Windows. By <b>AgentKush</b> (#638).",
            "<b>On a Mac, pages open at once.</b> The slide between pages made them lag on large screens. By <b>AgentKush</b> (#639).",
            "The table changes were tested on the real game files, but not with the running game yet. The two Mac changes haven't been tried on a Mac yet.",
        ],
    },
    {
        "version": "3.17.46",
        "date": "2026-12-28",
        "notes": [
            "<b>CDUMM opens even when a Windows service hangs.</b> If Windows' WMI service had stopped answering, CDUMM stayed in the task list and never showed a window, with no error. It no longer asks that service while starting. By <b>AgentKush</b> (#634).",
            "This was tested with an imitation of the hanging service, not with a real one.",
        ],
    },
    {
        "version": "3.17.45",
        "date": "2026-12-27",
        "notes": [
            "<b>A mod that brings a whole data table no longer blocks every other mod.</b> Such a mod imported without a word, and then every Apply was refused. CDUMM now finds what the mod's table changes and makes only those changes, together with your other mods. A table it can't use is left out, with the mod's name and the reason, and the rest is still applied. Mods you already have work after the next Apply. By <b>AgentKush</b> (#631).",
            "<b>The import tells you what a mod's data table does.</b> It says how many records are changed, added and removed. If a mod holds nothing CDUMM can use, it says so instead of adding a card. By <b>AgentKush</b> (#631).",
            "<b>There is an Add mod button now.</b> Choose files or a folder instead of dragging them in. It is on the Mods page, and on the ASI page while that is empty. By <b>AgentKush</b> (#630).",
            "<b>CDUMM tells you when Windows blocks dragging.</b> While CDUMM runs as administrator, Windows quietly ignores files you drag in. A notice on the Mods page now says so and what to do. By <b>AgentKush</b> (#630).",
            "The tables were tested on the real game files, but not with the running game yet.",
        ],
    },
    {
        "version": "3.17.44",
        "date": "2026-12-27",
        "notes": [
            "<b>Settings fit the window again.</b> In the Classic look, long descriptions pushed the boxes and buttons on the right off the side in smaller windows. They now go on in a second line. By <b>AgentKush</b> (#628).",
            "<b>The Game look is no longer slow in big windows and on Retina screens.</b> It drew its background and rows again for every small movement. By <b>AgentKush</b> (#627).",
            "Both were checked by drawing the window without a screen. The faster drawing hasn't been tried on a Mac yet.",
        ],
    },
    {
        "version": "3.17.43",
        "date": "2026-12-27",
        "notes": [
            "<b>Mods no longer make the game's icons disappear.</b> The game keeps lists of which picture each icon uses. A mod with its own list used to replace the whole list, so every other icon was gone, or its own icons stayed blank. Now each mod's entries are added to the game's list, and several mods can share one. Mods you already have work after the next Apply. If a mod's own icons are still blank, import it again. By <b>AgentKush</b> (#625).",
            "<b>Two mods that add to the same icon list are no longer shown as a conflict.</b> They only clash when both change the same icon in different ways. By <b>AgentKush</b> (#625).",
            "<b>A new look in the style of the game's menus.</b> Choose it under Settings, Personalization, Look, then restart CDUMM. It is off unless you pick it. The window, the sidebar and the Settings page are finished; the other pages have the new colours and fonts, and the rest follows in later versions. By <b>AgentKush</b> (#624).",
            "This was tested on the real game files, but it hasn't been tried with the running game yet.",
        ],
    },
    {
        "version": "3.17.42",
        "date": "2026-12-27",
        "notes": [
            "<b>A table change CDUMM has to refuse no longer stops the other mods.</b> Apply used to fall back to a ready-made copy of the table, and then refused everything. Now the change is left out by name and the rest installs, also for mods you already have. The import tells you which table changes will work. By <b>AgentKush</b> (#621).",
            "<b>Files whose name the game has in two folders go to the right one.</b> Some sound and animation mods made Apply refuse every mod. If the mod doesn't say which file it means, only that file is left out. If you imported such a mod with an older CDUMM version, import it again. By <b>AgentKush</b> (#620).",
            "<b>Mods with a numbered folder of their own import properly.</b> A mod that keeps its files in, for example, files/0036 came in as a card with no files. By <b>AgentKush</b> (#620).",
            "<b>Mods can change when an interaction or quest is allowed.</b> For example, a new mask can count as a mask for stealing. Seven of the game's checks can be written so far, and any other is refused by name. These messages are in English only for now. By <b>AgentKush</b> (#622).",
            "This was tested on the real game files, but it hasn't been tried with the running game yet.",
        ],
    },
    {
        "version": "3.17.41",
        "date": "2026-12-26",
        "notes": [
            "<b>More item and shop mods apply.</b> A mod can now add a new record by writing out all its fields, on every table whose own records show how one is made. Before, that worked on two tables only. CDUMM guesses nothing: a record it can't check is refused with the reason. By <b>AgentKush</b> (#618).",
            "<b>Mods can add restore rows to shops.</b> If the item already has one, the row is added as a normal row and CDUMM says so, because the game refuses to load its shops when an item has two. By <b>AgentKush</b> (#618).",
            "<b>XML patches put in everything they hold.</b> When a mod added several entries at once, only the first arrived, and an entry meant for one element went into every element of that kind. That could make a new shoe invisible, for example. By <b>AgentKush</b> (#616).",
            "<b>Texts a mod adds in Russian are no longer refused.</b> CDUMM's backup leaves out files over 10 MB, and the Russian texts are in one. CDUMM now reads the game's own file when it is unchanged. If a language still can't be read, the message says which one, why and what to do. By <b>AgentKush</b> (#617).",
            "The new messages are in all 16 languages, but no native speakers have checked them. All of this was tested on the real game files, but it hasn't been tried with the running game yet.",
        ],
    },
    {
        "version": "3.17.40",
        "date": "2026-12-25",
        "notes": [
            "<b>More mods made for the current game now apply.</b> CDUMM refused many byte-patch mods made for game 2.07.02 or 2.07.03, because they might have been made for an earlier version it had no copy of. It now ships a list of where the earlier versions differ, so it can tell them apart. In AgentKush's tests No Cooldown And Durability V7.2 went from 0 to all 185 changes, and the LMBits Block, Spirit and Stamina mods apply too. By <b>AgentKush</b> (#613).",
            "<b>Mods made for an earlier version are still refused,</b> and so are mods whose changes fit more than one version. The message now names only the versions that are still possible.",
            "This was checked against the real game files, but it hasn't been tried with the running game yet.",
        ],
    },
    {
        "version": "3.17.39",
        "date": "2026-12-25",
        "notes": [
            "<b>CDUMM opens faster, and the mod list and theme changes are quicker.</b> The mod list is built with less than half the work, and pages other than Mods and ASI are built when you first open them. With 300 mods the window took about 0.7 seconds instead of 2.1 in our test. How much you gain depends on your PC. By <b>AgentKush</b> (#610, #611).",
            "<b>A mod's stored files are safe when something goes wrong.</b> A damaged archive no longer costs a mod its stored files and options at start-up, and an update that is cut off halfway is finished at the next start. Found by <b>paradoxsmokey-cyber</b>, fixed by <b>AgentKush</b> (#604, #607).",
            "<b>A folder CDUMM can't read no longer blocks the others.</b> It is named in the import report, and the rest of your mods are imported. Found by <b>paradoxsmokey-cyber</b>, fixed by <b>AgentKush</b> (#606).",
            "<b>An update no longer leaves two versions switched on.</b> If the old version can't be removed, it is switched off, named as the old version, and CDUMM tells you. Found by <b>paradoxsmokey-cyber</b>, fixed by <b>AgentKush</b> (#608).",
            "<b>Logs no longer hold Nexus session ids or download keys.</b> Found by <b>paradoxsmokey-cyber</b>, fixed by <b>AgentKush</b> (#605). Logs written before this version can still contain them, so check an old log before you share it.",
            "<b>The mod diagnosis and the bug report know every ASI loader name,</b> not only <code>winmm.dll</code>. Found by <b>paradoxsmokey-cyber</b>, fixed by <b>AgentKush</b> (#609).",
            "The new messages are in all 16 languages, but no native speakers have checked them. The speed was measured without a real window on screen, and none of this has been tried with the running game yet.",
        ],
    },
    {
        "version": "3.17.38",
        "date": "2026-12-25",
        "notes": [
            "<b>A failed batch uninstall no longer removes mods later.</b> If the Apply it needs failed, or couldn't start because the game was running, the next Apply removed those mods even if you had turned them back on. Now nothing is removed, and you can uninstall them again. Found by <b>paradoxsmokey-cyber</b> (#602).",
            "<b>Dropped mods no longer wait forever.</b> Mods dropped during an Apply, a rescan or a batch reimport start when it ends. Mods that still need a choice are asked about even when everything else in the drop was installed already or was an ASI plugin. Found by <b>paradoxsmokey-cyber</b> (#602).",
            "<b>Problems are named.</b> A damaged ASI archive shows up in the import report with the reason, and a batch uninstall names each mod it couldn't remove instead of counting it as removed. Found by <b>paradoxsmokey-cyber</b> (#602).",
        ],
    },
    {
        "version": "3.17.37",
        "date": "2026-12-25",
        "notes": [
            "<b>Pick several options of a mod at once.</b> Some mods come as a required part plus optional ones. One window now lists the parts: the required one is always installed, options that go together are checkboxes, and real alternatives are pick one. What you tick becomes one mod, and you can change it later in the mod's settings. An update starts from your old choice and names new and missing parts. By <b>AgentKush</b> (#598).",
            "<b>Presets are only pick one when they really clash.</b> Two presets now exclude each other when they write different things to the same place, not when they only touch. Allow multi-select is remembered after the import and through updates. By <b>AgentKush</b> (#598).",
            "<b>Mods can add new outfit parts to the game's part list.</b> CDUMM refused these rows in <code>partprefabtable.pappt</code> before. Rows from several mods go into one file, and the game's own rows never change. If an outfit mod had rows refused, import it again. By <b>AgentKush</b> (#599).",
            "If you turn off a part that brought an ASI plugin, the plugin stays installed, because another mod may use it. CDUMM names it so you can remove it on the ASI Mods page. New outfit parts can't be added in an in-place install.",
            "None of this has been tested in the running game yet, and it isn't known whether the new rows alone fix outfits that had no icon or were invisible. Please report how it goes.",
        ],
    },
    {
        "version": "3.17.36",
        "date": "2026-12-24",
        "notes": [
            "<b>Imports keep every part of a mod.</b> When a folder, zip, 7z or rar held a <code>.field.json</code> next to other mod files, one of them could be dropped without a word, so half the mod did nothing. Each part now gets a card, new game files such as a mesh go in with the <code>.field.json</code> they came with, and whatever can't be installed is named with the reason. By <b>AgentKush</b> (#595).",
            "<b>Updates reuse the cards you have.</b> CDUMM remembers which cards came from one archive, so updating a mod no longer adds a second set. On/off, priority and folder stay with each file, a card you removed stays removed, and a card whose file is gone from the new version is switched off and named. If you already have double cards from an earlier update, remove the extra one yourself. By <b>AgentKush</b> (#595).",
            "<b>Mods that add new items to a shop work on game 2.07.03.</b> CDUMM knows more of the field names these mods use, and the import message now counts only the changes that will really go in. Rows for <code>.pappt</code> files still can't be added. By <b>AgentKush</b> (#594).",
            "If an archive has two different files for the same game file, CDUMM treats them as options, installs neither and names both. Import it again with only the one you want.",
            "None of this has been tested in the running game yet, so please report anything that looks wrong.",
        ],
    },
    {
        "version": "3.17.35",
        "date": "2026-12-23",
        "notes": [
            "<b>All of CDUMM's languages are complete.</b> Most were missing about 440 texts, and the Game Data tab was in English only. That tab, the mod maker and the messages after an import, Apply or revert now follow your language. Item, shop and region names in the mod maker follow CDUMM's language too when the game has it installed; with CDUMM in English they are in English even if Steam runs the game in another language. By <b>AgentKush</b> (#592).",
            "Bug reports, the log, the Inspect report and the detailed reasons for a refused field edit stay in English. No native speaker has read the new translations yet, so corrections are welcome on GitHub.",
            "<b>Labels fit.</b> The sidebar is as wide as its longest label needs, and the Enabled and Disabled badges on ASI plugins no longer cut off longer words. By <b>AgentKush</b> (#592).",
            "<b>ASI plugin updates are always noticed.</b> When two versions of a plugin had the same size and file time, 3.17.34 could leave out the update in the same session. CDUMM now compares the files themselves every time. By <b>AgentKush</b> (#591).",
        ],
    },
    {
        "version": "3.17.34",
        "date": "2026-12-23",
        "notes": [
            "<b>Make a mod without knowing the tables.</b> The Game Data tab opens on a new <b>Make a mod</b> view: pick an item, shop or loot drop by name, change its numbers, add or remove things, and CDUMM makes a normal mod in your Mods tab, turned off. Save as file writes one you can share. Every change is tried on the game's own tables first, and nothing is made if one is refused. The page is in English only. By <b>AgentKush</b> (#585).",
            "<b>ASI mods install whole.</b> A plugin's data folder, .json or .toml config and its own DLLs are now copied next to it from a folder, .zip or .7z, and uninstalling removes them again. A data file you changed is kept, and files another mod uses stay. By <b>AgentKush</b> (#588).",
            "<b>ReShade preset packs.</b> Drop a pack (folder, .zip or .7z) on the window, or use Import on the ReShade page: its presets, shaders and textures go into ReShade's folders, and each pack has a Remove button. By <b>AgentKush</b> (#587).",
            "<b>Old copies of game archives are refused.</b> A mod that ships a whole game archive made for an older game version would put back every file the game has updated since. CDUMM now refuses it by name when the mod's index shows it, and says which files it replaces when it can't tell. If one you installed earlier is still turned on, Apply stops and names it: turn it off or get an updated version. Mods that add an archive to a game folder, or ship only an index, now work instead of doing nothing or blocking every Apply. By <b>AgentKush</b> (#589).",
            "<b>Cut-off textures are refused by name.</b> A mod with a texture shorter than its own header says is no longer imported, because the game could read past its end. CDUMM also keeps all the detail levels of game textures it used to cut down to the first. By <b>AgentKush</b> (#586).",
            "None of this has been tested in game yet.",
        ],
    },
    {
        "version": "3.17.33",
        "date": "2026-12-22",
        "notes": [
            "<b>Old byte-patch mods no longer stop the whole Apply on game 2.07.</b> A JSON byte patch names offsets in an older game's table, which usually point at something else on 2.07. CDUMM now turns each change into a field edit when it can prove which field the author meant, refuses the rest with a reason, and installs your other mods. Most old byte-patch mods still can't be translated, because CDUMM only has the installed game's tables. Patches made on 2.07.03 itself can work. Not tested in game yet. By <b>AgentKush</b> (#581).",
            "<b>Apply runs after a CDUMM update.</b> After an update that changes what the same mods write, Apply said \"Already up to date\" and wrote nothing. The first Apply after an update now always runs. Reported by <b>yannickcare</b> (#583).",
        ],
    },
    {
        "version": "3.17.32",
        "date": "2026-12-22",
        "notes": [
            "<b>Messages and docs describe the current game.</b> Settings, the Apply, Revert and import messages, Find Culprit and the Game Data tab no longer talk about game 2.04+ or 2.06+, the two install settings have shorter names (\"Install mods through the CDUMM runtime plugin\" and \"Install mods by editing archives in place\"), and the README, Mac and Linux pages cover 2.07.03 only. Mods install the same way as before. By <b>AgentKush</b> (#578, #579).",
        ],
    },
    {
        "version": "3.17.31",
        "date": "2026-12-22",
        "notes": [
            "<b>More Format 3 mods work on game 2.07.</b> factionnode and inventory can now be written on 2.07.02 and 2.07.03, so all 135 tables are writable. DMM exports are read the way DMM writes them (clone_record's path and string_key, iteminfo sockets and lists, [*], where and guard_max, drop amounts and drop sets, character copies, docking flags, mission UI, prefab lists and skill raw bytes), and changes to records only the DLC has go into the table's DLC copy. Not tested in game yet: if the game won't start after Apply, use Revert to Vanilla and report it. By <b>AgentKush</b> (#561 to #566).",
            "<b>String tables on game 2.07.</b> Translations, .cdmod localization patches and Format 3 strings are written into 2.07's per-language string tables, in the language your game uses. Whole tables a lone Format 3 archive ships are turned into Format 3 changes, its other game files are installed with it, and two mods with the same title keep their own JSON. By <b>AgentKush</b> (#567 to #569).",
            "<b>Game Data tab fixes.</b> 2.07 table grids show their values, Extract, Play and Export WAV act on the asset you are previewing, audio plays on macOS, the Mac app plays video previews and opens textures in 3D, and rebuilding the index never breaks the old one or crashes when you quit mid-build. By <b>AgentKush</b> (#571 to #575).",
            "<b>Mods with very deep folders import again.</b> A mod whose file paths go past Windows' 260-character limit (Wyvern Bounty Carrier) failed to import with \"No such file or directory\" on PCs without long paths turned on. Reported by <b>KoboltHai</b> (#570).",
        ],
    },
    {
        "version": "3.17.30",
        "date": "2026-12-19",
        "notes": [
            "<b>Format 3 mods can do much more on game 2.06 and later.</b> Until now CDUMM could only change top-level values that keep their size in 2.06+ tables, and refused list edits, longer or shorter text, nested fields, new records and new store rows. A new table engine now makes those changes and checks every rebuilt table before it is used. Changes that alter a table's size only work through the runtime plugin (Settings > Game, Windows). factionnode and inventory stay refused on 2.07.02 and later. Not tested in game yet: if the game won't start after Apply, use Revert to Vanilla and report it. By <b>AgentKush</b> (#559).",
        ],
    },
    {
        "version": "3.17.29",
        "date": "2026-12-18",
        "notes": [
            "<b>Game 2.07.03 support on Windows.</b> The runtime plugin now accepts game 2.07.03 (Steam build 27471360), which came out a few hours after 2.07.02, so Apply works on the current game again. Its tables are the same as 2.07.02's, so Format 3 mods can still write 133 of the 135 tables. The plugin is pinned for the Mac game too, but the Mac download doesn't include it yet. By <b>AgentKush</b> (#556).",
        ],
    },
    {
        "version": "3.17.28",
        "date": "2026-12-17",
        "notes": [
            "<b>Game 2.07.02 support on Windows.</b> The runtime plugin now accepts game 2.07.02 (Steam build 27464221), so the experimental runtime plugin install works on the current game again. Mac support for 2.07.02 comes once a Mac build has been read. By <b>AgentKush</b> (#553).",
            "<b>Format 3 mods can write 133 tables on game 2.07.02.</b> A new write policy pins the 2.07.02 tables and their DLC copies. Two tables, factionnode and inventory, changed how they store some texts and stay refused until their layout is updated. By <b>AgentKush</b> (#554).",
        ],
    },
    {
        "version": "3.17.27",
        "date": "2026-12-15",
        "notes": [
            "<b>Removing a mod now undoes it in the game.</b> If you removed a mod while it was applied, its changes stayed in the game, because nothing remembered what it had changed. CDUMM now keeps that record, and the next Apply or Revert undoes them. By <b>AgentKush</b> (#538).",
            "<b>Re-importing a mod replaces the old version.</b> Updating a mod, switching its variant, Reimport from source and Start Recovery all added the new version's changes next to the old ones. The new version now replaces the old one, and if anything fails the installed version stays as it was. By <b>AgentKush</b> (#539).",
            "<b>Switching a JSON mod's variant or options now reaches the game.</b> After a variant switch or a change in Configure options, the next Apply said 'Already up to date!' and kept the old variant. It now applies the change. By <b>AgentKush</b> (#536).",
            "<b>Reimport and Start Recovery keep the variant you picked.</b> For a mod with one folder per variant, they rebuilt it from the last variant by name instead of your pick. By <b>AgentKush</b> (#534).",
            "<b>Start Recovery no longer applies a mod it couldn't reimport.</b> A mod whose source was gone could be skipped by the reimport and then applied with changes made for the old game files. It is now disabled and named. By <b>AgentKush</b> (#530).",
            "<b>Two mods from the same Nexus page keep their own update status.</b> One could hide the other's update, or Update All could download the wrong file into it. By <b>AgentKush</b> (#535).",
            "<b>A mod with an ASI plugin and game files installs both.</b> Some of these were installed as the plugin only and the rest was dropped without a word. By <b>AgentKush</b> (#533).",
            "<b>7z and RAR mods no longer pick up the previous import.</b> Importing two loose-file, Crimson Browser or texture mods from .7z or .rar in one session gave the second one the first one's changes too. By <b>AgentKush</b> (#531).",
            "<b>Texture packs under one game folder keep that folder.</b> A pack whose textures all sat under one folder such as ui/ was installed at the wrong path. By <b>AgentKush</b> (#532).",
            "<b>A mod's own numbered folder is no longer read as another mod's.</b> A new mod shipping its own 0036 or later folder could be imported as a patch of another mod's folder at the same number. By <b>AgentKush</b> (#537).",
            "<b>Imports started close together no longer mix their settings.</b> A cancelled picker or two overlapping imports could hand one import's choices to the next. By <b>AgentKush</b> (#529).",
        ],
    },
    {
        "version": "3.17.26",
        "date": "2026-12-14",
        "notes": [
            "<b>Game 2.07 and 2.07.01: the runtime plugin works again.</b> 2.07 changed how the game is built, so the plugin could no longer find the code it hooks and refused to load, and the 2.07.01 hotfix changed the build again. The plugin now finds that code another way and accepts 2.07 and 2.07.01 on Windows (it is pinned for Mac too, but the Mac download doesn't include it yet). It has been checked against the game files, not yet in game. By <b>AgentKush</b> (#544, #547).",
            "<b>Game 2.07 and 2.07.01: value mods can change all 135 tables again.</b> 2.07 changed 56 of the tables CDUMM writes, so it refused those. CDUMM now has the 2.07 layouts and write lists, and 2.07.01 gets its own for the two DLC tables it changed. Some GimmickInfo values were renumbered in 2.07, so mods made for 2.06 that set them need updating. By <b>AgentKush</b> (#545, #548).",
            "<b>Mac: ASI plugins are no longer copied into the game.</b> They are Windows files and can never run on the Mac game. CDUMM now skips them on import and names the files it skipped. By <b>AgentKush</b> (#546).",
            "<b>Mac: clearer runtime plugin notes.</b> MACOS.md explains how to build CDUMM with the runtime plugin, and the messages about it are up to date. By <b>AgentKush</b> (#549, #550).",
        ],
    },
    {
        "version": "3.17.25",
        "date": "2026-12-10",
        "notes": [
            "<b>Linux (Proton): the runtime plugin works, with one Steam setting.</b> Proton loads its own winmm.dll and ignores the ASI loader CDUMM puts in bin64, so the game started without your mods. In Steam, set Crimson Desert's Launch Options to <code>WINEDLLOVERRIDES=\"winmm=n,b\" %command%</code>. After Apply under Wine, CDUMM now shows this line until the plugin has loaded once. Polantaris confirmed it on game 2.06.1: all 2,552 files checked and served, the first full in-game report of the plugin. Reported by <b>Polantaris</b> (#540).",
            "<b>Linux (Wine): CDUMM stays visible after Launch.</b> Inside a Proton prefix the Steam link may never reach your Linux Steam, and CDUMM hid itself anyway, leaving a process you had to force close. Under Wine it now stays on screen. If the game doesn't start, launch it from Steam. Reported by <b>Polantaris</b> (#540).",
        ],
    },
    {
        "version": "3.17.24",
        "date": "2026-12-05",
        "notes": [
            "<b>Game 2.04+: install mods through the CDUMM runtime plugin (Windows, experimental).</b> A new switch in Settings > Game, off by default. With it on, Apply stages your mods next to the game and a small plugin serves them while the game runs, so no game archive or index file is ever changed. Revert removes them. The plugin only runs on game builds it knows, and Apply tells you if your build isn't one of them. It has had little testing in game so far, so please report what happens on #458. By AgentKush.",
            "<b>Game 2.06.1: value mods for all 135 tables.</b> On the runtime plugin route, Format 3 mods can change values in every 2.06.1 table, and the DLC copies of a table get the same change. By AgentKush.",
            "<b>Texture mods get the right sizes in the texture index.</b> Single-mip UI icons, cubemaps, grayscale masks and uncompressed formats were recorded with wrong sizes, and textures that share a name hash could knock each other out. Texture paths inside a numbered folder (like 0012/ui/...) now land on the game's own path. By AgentKush, grayscale fix by Faisal.",
            "<b>macOS:</b> the plugin isn't in the Mac build yet. It will be once it has been tested on a Mac release build.",
        ],
    },
    {
        "version": "3.17.23",
        "date": "2026-12-05",
        "notes": [
            "<b>Safer mod imports.</b> Archives can no longer write files outside the mod's folder, script mods run more safely, and CDUMM's mod index cache no longer uses a format that could run code. The first Apply after updating rebuilds that cache, so it takes a little longer. By AgentKush.",
            "<b>Rescan keeps your vanilla backups until it has finished.</b> A rescan that failed part way could leave you with no backups. Moving the mod storage folder no longer touches a sibling folder with a similar name. By AgentKush.",
            "<b>Loose-file mods apply their patch files.</b> .xml.patch, .json.patch, .css and .html patch and merge files inside a loose-file or Crimson Browser mod were packed as dead files and never applied. They now apply, and Apply no longer warns \"Game file not found\" for them. By AgentKush.",
            "<b>Mixed mods are no longer imported as texture packs.</b> A mod with textures plus meshes, tables or other game files used to keep only its textures. A texture pack that ships a readme, preview or source image still imports as a texture pack. By AgentKush.",
            "<b>Fixes.</b> Script mods keep their console window open until you close it. The command line sees a running CDUMM window. A main mod with optional sub-folders keeps its own files. Your user folder name is hidden in exported mod lists and download logs. By AgentKush.",
        ],
    },
    {
        "version": "3.17.22",
        "date": "2026-12-03",
        "notes": [
            "<b>Game 2.04+: an experimental way to install mods.</b> A new switch in Settings > Game, off by default, installs mods by writing each changed file over its own bytes inside the game's archives, at the same size, without touching the game's index files. It hasn't been tested in game yet. If the game won't start, use Revert to Vanilla or verify the game files in Steam. By AgentKush.",
            "<b>Game 2.06: value mods for 131 tables.</b> With that switch on, Format 3 mods that change a value without changing a record's size can write 131 of the 2.06 tables. By AgentKush.",
            "<b>Safer archive reading.</b> CDUMM's native module no longer crashes on a damaged or unexpected archive. By AgentKush.",
            "<b>Cleanup.</b> Translation and packaging fixes. By AgentKush.",
        ],
    },
    {
        "version": "3.17.21",
        "date": "2026-11-30",
        "notes": [
            "<b>Game 2.06: every table opens in its own 2.06 layout.</b> 3.17.20 borrowed game 2.04.08's layout, which fit 91 of the 135 tables. All 135 now show their columns. It's read-only, and nothing on 2.06 is marked verified. By AgentKush.",
            "<b>The Game Data note says which layout it used.</b> On 2.06 it no longer calls a borrowed 2.04.08 layout the table's own.",
        ],
    },
    {
        "version": "3.17.20",
        "date": "2026-11-29",
        "notes": [
            "<b>Game 2.06: the Game Data tab reads its tables again.</b> 2.06 moved each record's name out of the table and into its index, and 3.17.19 read none of the 135 tables right there. 91 now show their columns, read-only and unverified, 27 keep the older columns with the \"no layout fits\" warning, and 15 open raw. Found and fixed by AgentKush.",
            "<b>Nothing writes to a 2.06 table.</b> Every mod writer refuses one with \"game 2.06 isn't supported for this table yet\". Mods still can't be installed on game 2.04 or newer.",
        ],
    },
    {
        "version": "3.17.19",
        "date": "2026-11-08",
        "notes": [
            "<b>The bug report shows what just happened.</b> The Bug Report page built its report once, when CDUMM started, so a bug hit later went out with the start-up log unless you pressed Refresh Report. It now builds a fresh report each time you open the page. Found by AgentKush.",
            "<b>Your user name is hidden in more places.</b> A line listing several paths, such as PATH, could keep a name, and a name with an apostrophe, like O'Brien, kept the part after it. Your own user folder name is now replaced whole, in macOS, Linux and Wine paths too, and the Copy Report buttons in the failed-imports and diagnostic windows, Find Culprit and Inspect hide it as well. Found by AgentKush.",
            "<b>The PrivateBin setting describes the button as it is now.</b> It still named Submit Bug Report and said GitHub opens after the upload.",
        ],
    },
    {
        "version": "3.17.18",
        "date": "2026-11-07",
        "notes": [
            "<b>Reporting a bug takes one click.</b> Report on GitHub copies the report and opens the right form with your title and description filled in. Paste the report, fill in the rest and submit. Submit Bug Report is now Upload to PrivateBin, for NexusMods or Discord. By AgentKush.",
            "<b>Your Windows user name stays out of the report.</b> Copy to Clipboard and Save as File used to keep it. Every button and the preview now replace it with USER, including the way Python error messages quote a path. Found by AgentKush.",
            "<b>For mod authors, on games before 2.04: Format 3 mods no longer write to guessed positions.</b> A set on a field whose position CDUMM never proved is now refused, and the mod's warning names the field. A field_schema entry can still place it. By AgentKush.",
        ],
    },
    {
        "version": "3.17.17",
        "date": "2026-11-07",
        "notes": [
            "<b>Game 2.04: the Game Data tab reads every table in 2.04's own layout.</b> The columns are the game's own field names in its read order, 33 more tables open (skill, inventory and equipslotinfo among them), and wantedinfo's prices, which read about 256 times too high on 2.04, are right. It's read-only, and almost everything shows as (unverified), because a layout proves where a field sits, not what it means. If a table's bytes don't fit, as on an older 2.04 build, the tab keeps the old columns, marks none as verified and says why. By AgentKush.",
            "<b>For mod authors: item flags now reach the field they name, on any game version.</b> CDUMM's item layout was a byte short, so seven fields read one byte early: is_wild, for example, was really the tower-shield flag. A mod that names hide_from_inventory_on_pop_item, is_shield_item, is_tower_shield_item, is_wild, packed_item_info, unpacked_item_info or convert_item_info_by_drop_npc now changes that field. If you tuned a mod in game around the old behaviour, check it. Found and fixed by AgentKush.",
            "<b>For mod authors: drop amounts have correct names.</b> CDUMM had a drop's two amounts backwards: max_amt is the game's minimum and min_amt its maximum. Those keys still write what they always did, so existing mods don't change. New mods can use min_value and max_value, and a drop that mixes the two pairs is refused. Found and fixed by AgentKush.",
            "<b>Table writers now refuse 2.04 tables outright.</b> They only know the older layout. Nothing changes today, because Apply already stops on 2.04. By AgentKush.",
        ],
    },
    {
        "version": "3.17.16",
        "date": "2026-11-06",
        "notes": [
            "<b>Game 2.04: the Game Data tab shows record names again.</b> 2.04 put each data record's name before its id, and CDUMM kept reading the old order, so on 2.04 the tab showed no names and the columns after them read the wrong bytes. Characters, items, stores and vehicles now show their names on 2.04. 2.04 also reordered fields inside many tables, so many columns still read wrong there, and mods still can't be installed on 2.04. Found and fixed by AgentKush.",
        ],
    },
    {
        "version": "3.17.15",
        "date": "2026-11-05",
        "notes": [
            "<b>A failed update no longer deletes the mod it was updating.</b> When an update or reimport of a JSON mod failed, for example because the new version was made for another game version, CDUMM removed the installed mod along with its settings and profiles, while the error read as if the old version were still there. The old version now stays exactly as it was, and the error says so. Found by AgentKush.",
            "<b>Moving your mod storage no longer loses mods.</b> After Settings moved the CDMods folder, or after you moved the game folder with CDMods inside it, CDUMM kept looking for mod files at the old place, and the next launch deleted their records. Picking a folder inside the current CDMods folder deleted the whole library and is now refused. If the old folder can't be fully removed after a verified move, CDUMM keeps using the new one and tells you what was left behind. Found by AgentKush.",
            "<b>Mod variants are no longer removed as duplicates at launch.</b> Two variants of one mod, like Loot 2x and Loot 10x, could be deleted on restart, and JSON and Format 3 mods lost their file records every time CDUMM started. Found by AgentKush.",
            "<b>Inspect Mod no longer overwrites an installed Format 3 mod</b> with the version you were inspecting. Found by AgentKush.",
            "<b>Find Culprit no longer blames an innocent mod when it can't test.</b> A refused Apply, a game that didn't launch, or a non-Steam install counted as a crash, so it flagged and turned off the first mod in the list. It now stops and says why, and it doesn't start on game 2.04, where CDUMM can't apply mods yet. ReShade add-ons (.addon64) also stay add-ons when Find Culprit or the ASI page turns them off and on again; they used to come back as ASI plugins. Found by AgentKush.",
            "<b>Options you untick in the toggle picker are left out again</b> when you drop a JSON mod. Every option was imported, whatever you picked. Found by AgentKush.",
            "<b>Fix Everything again removes an old CDUMM mod sitting in a language pack folder.</b> Fixed by AgentKush.",
        ],
    },
    {
        "version": "3.17.14",
        "date": "2026-11-05",
        "notes": [
            "<b>Game 2.04: CDUMM now leaves your game files alone, but can't install mods on 2.04 yet.</b> 2.04 changed the format of the game's archive index, and the game now refuses to start once its archive list has been rewritten, which is how CDUMM installs mods. 3.17.13 could not read the new format: JSON mods were skipped while Apply reported success, Apply could cut the archive list down to 2 entries, and Rescan or Fix Everything could delete an installed voice pack. CDUMM now reads 2.04's archives, and on 2.04 it stops Apply and Revert with a message instead of touching the game. If you applied mods with 3.17.13 on 2.04, verify the game files in Steam once. The 2.04 reader is by GSharpd and Vi-gilo; the voice pack deletions were found and measured by AgentKush.",
            "<b>Fix Everything no longer deletes a voice pack Steam installed after your last rescan</b>, on any game version. It treated any folder from 0036 up that the last rescan had not seen as a mod leftover. Found by AgentKush.",
            "<b>Check for mod updates now covers mods downloaded under Nexus's newer file names</b>, like <code>No Peach Fuzz 3941 1 2026-10-31T18-11Z vEjq5ZqS9.zip</code>. CDUMM couldn't read the mod id from those names, so the update check skipped the mod. A mod installed with Mod Manager Download now also keeps the mod id from the download link itself. By AgentKush.",
            "<b>macOS: a game whose packages folder sits next to the app is accepted</b> (reported by KSNdodgob), the bug report no longer lists bin64 as missing (reported by madcatnoir), and CDUMM finds the Steam build and language again, so a rescan no longer ends in \"Game Version Unknown\" (fixed by AgentKush).",
            "<b>A Format 3 mod with one malformed change now imports.</b> A change whose original value was a number instead of text rejected the whole mod; that value is only used for a few tables, and is now checked per change. Reported by turiyski.",
        ],
    },
    {
        "version": "3.17.13",
        "date": "2026-10-28",
        "notes": [
            "<b>Loose-file mods that add new game files now install completely.</b> Character Creator Enhanced puts its files one folder deeper than CDUMM expected, and most of them are new files the game does not have yet. CDUMM kept only the 14 files that replace existing ones and quietly dropped the other 1,131, so the game never finished loading. Its new icons also landed under the wrong path. All 1,145 files now go where the game looks for them, and a new file is never mistaken for an unrelated game file that happens to share its name. Reported and fixed by 7uk0.",
        ],
    },
    {
        "version": "3.17.12",
        "date": "2026-10-21",
        "notes": [
            "<b>Two mods that change the same game table now both reach the game after you change one of them.</b> When two enabled mods edit the same file, CDUMM merges them into one. To save time on the next Apply, it reuses the previous result if nothing changed, but it only checked the first mod in the merge. So if you edited, updated or swapped the other one, Apply said it worked while the game kept getting the old merge. It now checks the merged result itself, so any change is picked up. Reported and traced by Vi-gilo.",
        ],
    },
    {
        "version": "3.17.11",
        "date": "2026-10-15",
        "notes": [
            "<b>The first-run setup window can be closed again.</b> It swallowed ALT+F4, the taskbar close command and Escape, and being frameless it had no close button of its own, so anyone who opened it and changed their mind had to kill CDUMM from Task Manager. All three now close it like any other dialog, and closing it without finishing exits CDUMM rather than carrying on with no language, theme or game folder set. It reappears next launch. Reported by Ahplla.",
            "<b>macOS and Linux: importing a script mod works, and extracting a game asset no longer fails.</b> Script import called the Windows-only <code>py</code> launcher, so every script mod import failed outright off Windows. Separately, a fallback path that locates an archive split file paths on the host system's separator only, so an index built on Windows and read back on macOS or Wine produced a nonsense path instead of finding the file. Both were invisible in CI because the fast tests only run on Windows.",
        ],
    },
    {
        "version": "3.17.10",
        "date": "2026-10-06",
        "notes": [
            "<b>Full Reset + Rescan now really starts clean.</b> It wiped the vanilla backups but left behind the index CDUMM keeps of what is inside them, which lives next to that folder rather than in it. That index decides it is still current by comparing file dates, and a freshly copied backup can carry the old date, so a stale index could survive the reset and keep pointing at positions that no longer matched the rebuilt backups. JSON patch mods then failed for no visible reason. The reset deletes that index too, so the next mod apply rebuilds it from the fresh backups. Reported by baramjeoung.",
        ],
    },
    {
        "version": "3.17.9",
        "date": "2026-10-01",
        "notes": [
            "<b>Correction to 3.17.8.</b> That version told you an ASI plugin might not work because the game came from the Microsoft Store, and to look for a Game Pass build. That was wrong. An ASI plugin is tied to one specific game build, and refuses or silently does nothing on any other build, on Steam exactly as much as on Game Pass. The note now appears after every ASI install, tells you which build your game actually is so you can compare it against what the mod page asks for, and points at the plugin's own log file in bin64, which is where the reason is usually written. Thanks to woowoots for pushing back on the wrong answer twice.",
        ],
    },
    {
        "version": "3.17.8",
        "date": "2026-09-21",
        "notes": [
            "<b>ASI plugins on a Microsoft Store / Game Pass install now come with a heads-up.</b> Most ASI plugins are built against the Steam exe. On a Store install such a plugin either refuses to run or loads and does nothing, even though CDUMM copied it into bin64 correctly, so the success message was the last thing you saw before a silent no-op. After installing an ASI plugin on a Store install, CDUMM now says so and suggests checking the mod page for a Game Pass build. Nothing is blocked; some plugins, Character Creator among them, work on both.",
        ],
    },
    {
        "version": "3.17.7",
        "date": "2026-09-21",
        "notes": [
            "<b>Mods that ship animation files and a data patch together now install as a whole.</b> Some mods, Female Kliff Glide Override among them, ship loose game files under a numbered folder and a .field.json beside them, and need both. CDUMM imported the files and quietly dropped the JSON, so dragging the zip gave you half the mod and dragging the JSON alone gave you the other half. The JSON now imports as a second card with the same name; keep both enabled.",
            "<b>Importing a loose-file mod after a game update no longer produces a corrupt import.</b> When the game had updated since your last Rescan, CDUMM paired the old snapshot's index with the new game archive, which could fail with a read error or record thousands of unrelated files as changed. It now notices the mismatch, uses the game's own index, and tells you to Rescan.",
            "A custom CDMods location is now honoured when converting loose-file mods; it was silently ignored before.",
        ],
    },
    {
        "version": "3.17.6",
        "date": "2026-09-11",
        "notes": [
            "<b>Mods that quietly skipped part of their changes now say so.</b> When a mod edits one of the tables CDUMM rebuilds whole (shops, items, skills and a few others), any change the rebuild does not handle falls through to a second path. If that path refused a change, the refusal was thrown away: nothing was written and nothing was said. Those refusals now reach you as a Format 3 warning after Apply, the same way other skipped changes already do. Nothing about which changes apply has altered, only whether you are told when one does not.",
        ],
    },
    {
        "version": "3.17.5",
        "date": "2026-09-09",
        "notes": [
            "<b>A launch failure caused by the \"Run as administrator\" flag now says so instead of blaming Steam.</b> If <code>CrimsonDesert.exe</code> has that compatibility flag set, Windows refuses to let CDUMM start it, and CDUMM was reporting it as Steam being unreachable. That sent people to check a Steam client that was running fine, and every launch method looked identical because they all failed the same way. The message now names the flag and where to clear it: right-click <code>CrimsonDesert.exe</code>, Properties, Compatibility, uncheck \"Run this program as an administrator\". Reported by <b>ombre03</b>.",
        ],
    },
    {
        "version": "3.17.4",
        "date": "2026-09-08",
        "notes": [
            "<b>The Stage table no longer shows numbers it cannot stand behind.</b> Its layout was taken from someone else's parser years of game updates ago, and the game's own loader reads it differently: three fields the layout does not even list, and a field read as eight bytes where the layout says four. Everything past the fifth field was therefore lined up wrong, so the grid was showing 76 columns of numbers that looked real and were not, and a mod could write to them and land on the wrong byte. Those columns now read <i>(unverified)</i> and refuse writes until the table is worked out properly. The five fields the game confirms are unchanged. No other table is affected.",
        ],
    },
    {
        "version": "3.17.3",
        "date": "2026-09-08",
        "notes": [
            "<b>Two data tables were showing two of their values under the wrong names.</b> In the quest gauge table the completion percentage and the gauge timer were swapped, and in the AI event table the interrupt flag and the delay type were. Both were mapped from the game's own code back in August by a tool that had a bug in how it ordered fields, and the check that was supposed to catch a bad order could not see this kind: the fields are the same total size either way, so the table still read cleanly end to end with the two swapped. It showed up as a percentage of 1113255523123200 and a yes/no flag with a value of 2. Corrected, and confirmed three ways against the game code, the declared field sizes and the real values. Anyone editing those two tables was writing to the wrong field; nothing else was affected.",
        ],
    },
    {
        "version": "3.17.2",
        "date": "2026-09-07",
        "notes": [
            "<b>Item mods apply to 392 more items.</b> The 4 September game update added four bytes inside 392 item records, all of them the same kind of equipment entry. CDUMM could no longer read those records, so any mod touching one of them applied nothing and said nothing: no error, no warning, the item just came out unchanged. Nothing was ever damaged, the items simply stopped being editable. They read and apply normally again, and items on the previous game version are unaffected. Spotted by <b>Gleb Kogtev</b>.",
        ],
    },
    {
        "version": "3.17.1",
        "date": "2026-09-06",
        "notes": [
            "<b>Inspect Mod no longer calls a working mod unsupported.</b> Its report said \"No recognized mod format detected\" for any mod that edits more than one game table, even though importing the very same file worked. It was checking for an older single-target layout that almost no current mod uses. It now asks the same reader the importer uses, so the two can never disagree again, and it lists each table the mod touches with how many changes it makes. Reported by <b>woowoots</b>.",
        ],
    },
    {
        "version": "3.17.0",
        "date": "2026-09-06",
        "notes": [
            "<b>Mods work again after the 4 September game update.</b> That patch renamed every game data table: what used to be <code>iteminfo.pabgb</code> is now <code>iteminfo.staticinfobody</code>, and there is not a single old-style name left in the game. Every mod on Nexus still asks for the old name, so CDUMM could not find a single target file. Imports were rejected with \"the target files couldn't be located in your game's PAZ archives\", and Apply finished having changed nothing while telling you your mods were outdated. Both names are now treated as the same file, so existing mods work untouched. Reported by <b>woowoots</b>, fixed by <b>Gleb Kogtev</b>.",
            "<b>Shop mods apply again.</b> The same update also added eight bytes to every stock record, which pushed CDUMM onto the wrong reading of the shop table. It then refused most stores one at a time with messages that named the mod, so it read like the mod was broken when the game had changed underneath it. On Shop Smart. Shop H-Mart that was 16 of 17 stores silently dropped, which is why shops opened empty. All 17 apply now and read back byte for byte. Fixed by <b>Gleb Kogtev</b>.",
            "<b>CDUMM also refuses outright when it does not recognise a build</b>, instead of picking the closest-looking layout and blaming your mods. The message now names the real cause.",
            "<b>Turning a mod off no longer gets stuck.</b> Switching off a mod whose patches had all been skipped left Apply with nothing to do, so it errored with \"No mod changes to apply or revert\" and the card kept its pending badge forever. Fixed by <b>Gleb Kogtev</b>.",
            "Reported by <b>woowoots</b> and <b>delichandelarosse</b>.",
        ],
    },
    {
        "version": "3.16.7",
        "date": "2026-09-02",
        "notes": [
            "<b>Rescan then Apply no longer leaves the game unable to start.</b> Rescan deleted leftover mod folders before taking its snapshot but did not remove them from the game's archive index, so the snapshot recorded an index pointing at a folder that no longer existed. Every later Apply put that entry back (the repeated \"[PAPGT] Missing directory\" warning) until the game refused to launch with \"There may be a problem with the game installation\". Rescan now cleans the index first, and Apply never brings back an index entry for a mod folder that is gone. If you hit this: Steam file verify, then Rescan on this version.",
            "<b>Linux / Steam Deck: CDUMM starts under any Wine or Proton version.</b> The UI toolkit needs a Windows system library (ICU) that Wine before 11.5 does not ship, so the app died at startup with a QtWidgets error. CDUMM now carries its own copy.",
            "Checked against today's game patch (build 25050808): every table CDUMM edits still decodes.",
            "Reported by <b>delichandelarosse</b> and <b>NonDScript</b>.",
        ],
    },
    {
        "version": "3.16.6",
        "date": "2026-09-01",
        "notes": [
            "<b>Expanded Vendor Inventory Rebuilt V3 applies, with its Dye Addon and Bran's Specialty Store.</b> The mod was refused at import because it uses DMM's way of adding items to a list, and past that it needed three things CDUMM could not do: add new stock records to a shop and edit existing slots, add colour groups and texture sets to the Dyers, and write the dye colour group table at all. All of that is in. Checked on a clean 2.00.01 install: every one of the 3,619 shop edits, 2,128 price edits and 400 dye colour additions applies, and the rebuilt tables read back byte-exact.",
            "Any mod built with DMM's add-to-list operation now imports instead of failing with a missing-value error.",
            "Requested by <b>Damascinas</b>; mod by <b>AerowynX</b>.",
        ],
    },
    {
        "version": "3.16.5",
        "date": "2026-08-31",
        "notes": [
            "<b>CDUMM no longer deletes your installed language packs.</b> The 26 August update added voice packs for German, French, Spanish, Brazilian Portuguese and Japanese, and Steam downloads the one you pick into one of the game's five reserved data slots (0036 to 0040). CDUMM treated anything in those slots as a mod folder, so the first scan, a Rescan, or the startup health check removed the language pack and the game silently went back to English. Those slots are now recognised as Steam-owned content: left alone, included in the vanilla snapshot, and no longer reported as extra folders.",
            "<b>If a language already went missing:</b> run a Steam file verify (or re-select the language in Steam) once after updating CDUMM and it downloads again.",
            "Reported by <b>Dante1963</b> on Nexus.",
        ],
    },
    {
        "version": "3.16.4",
        "date": "2026-08-31",
        "notes": [
            "<b>Dye Hard applies.</b> The mod unlocks every dye colour group and material at all ten world Dyers by editing two lists on each Dyer's NPC record, and CDUMM had no way to write that table, so all of it was skipped. CDUMM can now rebuild those lists. The layout was worked out from the game's own files: the Camp Dyer is the one NPC that ships with all ten groups, and its record was the proof.",
            "<b>Greylight Special fully applies.</b> Its price edits already worked, but the part that makes the bond and contribution shops take copper (the store's purchase-currency field) was refused because CDUMM did not know that field. It does now, pinned across all 436 stores.",
            "Shop Smart. Shop H-Mart and Refined Life were checked in the same pass and already applied in full.",
            "README, CHANGELOG and the Linux guide caught up: every release from 3.8 to 3.16.3 is listed, and the Wine/Proton auto-detect from 3.16.3 is documented.",
            "Reported by <b>delichandelarosse</b>; mods by <b>donr484</b>.",
        ],
    },
    {
        "version": "3.16.3",
        "date": "2026-08-29",
        "notes": [
            "<b>No more false \"5 issues that may crash the game\" after every Apply on 2.0.</b> The post-apply check was flagging the game's five reserved language-pack slots (0036-0040) as missing folders. They are supposed to have no folder; 3.16.1 taught Apply to leave them alone but this check still used the old rule. It now reads each entry's own optional flag. Reported by <b>MaldronM</b>, fixed by <b>Gleb Kogtev</b>.",
            "<b>Rescan no longer sits on \"Initiating rescan...\" forever.</b> The scan finished fine underneath, but the Rescan page never learned it had, so the button stayed dead and users kicked off a second scan by clicking again. Fixed by <b>Gleb Kogtev</b>.",
            "<b>Linux / Steam Deck / Bazzite: CDUMM now finds the game when run under Proton or Wine.</b> Auto-detect only looked at Windows-side locations, and Wine's folder browser cannot enter hidden folders like .local, so there was no way to reach a Steam library under /home. CDUMM now detects it is running under Wine, scans the host's Steam libraries through the Z: drive, and uses a folder picker that shows hidden folders. Reported by <b>NonDScript</b>.",
            "Bug reports generated under Wine no longer lead with a bogus \"running as administrator\" warning (Wine always reports that).",
        ],
    },
    {
        "version": "3.16.2",
        "date": "2026-08-26",
        "notes": [
            "<b>CDUMM now cleans up after interrupted imports.</b> Every mod import extracts its archive into a working folder and deletes it when done -- but if an import crashed or CDUMM was force-closed mid-way, the extracted files stayed behind forever. One user found 25 GB of these leftovers. CDUMM now sweeps them out automatically at startup. Reported by <b>SyDant</b>.",
        ],
    },
    {
        "version": "3.16.1",
        "date": "2026-08-26",
        "notes": [
            "<b>Mods actually load in game on 2.0.</b> The 26 August game update added five reserved slots (0036-0040) to the game's archive index -- placeholder entries for optional language packs, with no folder on disk. CDUMM mistook four of them for leftover mod folders and deleted them from the index on every Apply, and parked its own mod overlay in the fifth, which the game treats as a not-installed language pack and silently never loads. So Apply reported success and verified clean, while not a single mod had any effect in game. Mod overlays now go in slot 0041 and up, the reserved slots are left alone, and an index damaged by an earlier version repairs itself on the next Apply -- no Steam file verify needed.",
            "Thanks to <b>EnefFlow</b>, whose bug report contained the one log line that gave this away.",
        ],
    },
    {
        "version": "3.16.0",
        "date": "2026-08-26",
        "notes": [
            "<b>Item mods work again on the 26 August game update (2.0).</b> The update changed the item table's layout and CDUMM could not read a single one of its 6,810 records, so every item mod -- stack sizes, prices, durability, gear stats -- was accepted, validated, and then applied nothing. The new layout is decoded, checked byte-for-byte against every record, and mods apply again.",
            "<b>Reset and Rescan work on 2.0.</b> Both were permanently refused with \"game files appear to be modded\" on a completely clean install, because a version check was pinned to the old game's file count. The check now reads the file's own structure instead of assuming a count.",
            "<b>Disabling all your mods now actually removes them from the game.</b> Turning every mod off and hitting Apply used to report \"nothing to do\" while the game kept loading the old mod data from disk -- which after a game update is exactly the state that crashes the game at launch. The leftover data is now cleaned up properly.",
            "<b>Apply no longer sits at 100% looking hung.</b> The verification step after Apply was re-checking every part of the game install every single time; it now only re-checks what actually changed.",
            "<b>\"Check for Mod Updates\" tells you what it actually checked.</b> Mods imported from a manually downloaded archive have no NexusMods link and cannot be checked -- but the summary still said \"All mods are up to date!\", even when not one mod was checkable. It now says how many mods were checked and how many could not be, and warns instead of celebrating when the answer is none.",
            "Also: apply no longer logs a scary error on game versions whose item layout is unknown, and the Game Data grid reads the 2.0 item table at full depth again.",
            "Thanks to <b>Gleb Kogtev</b> for four of these fixes, and to <b>CoryFT</b>, <b>vizionblind</b>, <b>DikiDR</b> and <b>delakula123</b> on Nexus, whose reports shaped this release.",
        ],
    },
    {
        "version": "3.15.1",
        "date": "2026-08-24",
        "notes": [
            "<b>Store mods no longer apply only part of their edits.</b> When a mod changed an item a store already sold, CDUMM discarded the mod's values for that item and wrote the vanilla ones back, silently. On one mod's shop this dropped 5 of 41 edits while the other 36 went through, so the mod looked like it was working. Changing an item already on sale now works the same as adding a new one.",
            "Thanks to <b>Gleb Kogtev</b> for finding and fixing this.",
        ],
    },
    {
        "version": "3.15.0",
        "date": "2026-08-20",
        "notes": [
            "<b>Item price mods work again.</b> A game update added four bytes to part of the item table, and CDUMM could no longer read 5,548 of the game's 6,573 items. Those items fell back to a limited mode that only supports two fields, so a mod editing anything else, a price above all, was accepted when you imported it, passed every check, and then changed nothing when applied. It reported success. That is the worst way for this to fail and it is fixed.",
            "<b>Store mods can add stock again.</b> The August 15 update moved four bytes inside each stock record. CDUMM could read and edit existing stock after the first fix, but adding a new item to a shop was still refused because the layout inside that record was not pinned down. It is now, checked against every one of the 6,376 records in the table.",
            "<b>Mods that identify a record by number alone now import.</b> Some mods name the record they change, some give its number, and CDUMM only accepted the first. The second was rejected at import with a missing-field error, before it ever reached the part of CDUMM that has always understood numbers perfectly well.",
            "<b>The Game Data grid says when it cannot read a table.</b> Instead of one vague note, it now tells you whether the layout accounts for every byte of every record, reads most of them, or cannot frame the records at all on your build.",
            "Three more of the game's tables are readable, taking it to 55. Readable, not editable, as before.",
            "Thanks to <b>Gleb Kogtev</b> for the first three fixes above, all found by chasing a single broken mod down to three separate causes rather than special-casing it, and for correcting a conclusion of mine that was wrong. Thanks to <b>AgentKush</b> for the table work and for the post-update check that caught the store break the day the patch landed, before anyone had to report it. And thanks to <b>lupo1190</b> and <b>Srimk1</b>, who reported the mod that led to all of it.",
        ],
    },
    {
        "version": "3.14.0",
        "date": "2026-08-13",
        "notes": [
            "<b>CDUMM reads 53 of the game's data tables, up from 29.</b> The layouts were recovered from the game's own code and each is held to the same rule as before: the walk has to account for every byte of every record in the table, and if any other layout the format allows fits it equally well, the table is left alone rather than guessed at. These are readable, not editable. Only one table in the app accepts edits today, and that has not changed.",
            "<b>Two table layouts shipped in 3.13.0 were wrong and have been withdrawn.</b> Both described a repeating element as a fixed size when it is not. They fitted the data perfectly, but only because every piece of text inside them happens to be the same length in the current game build, so no amount of checking against the game's files could have told the difference. Reading the game's code could, and did. Nothing was ever shown or written from either table, so this changed nothing you could see; it is recorded here because a wrong layout that nobody noticed is still worth saying out loud.",
            "One more field of the wanted-list table is read, taking it to all three.",
            "Thanks to AgentKush, who did the derivation work, and who found and withdrew the two wrong layouts rather than leaving them sitting behind a gate where they happened to be harmless.",
        ],
    },
    {
        "version": "3.13.0",
        "date": "2026-08-12",
        "notes": [
            "<b>CDUMM reads five more of the game's tables correctly.</b> It was working out how wide each record's id is with a rule that only held for the two most common widths, so on tables using any other width it read the id too wide and swallowed part of the record with it. Mercenary data, mercenary groups, sockets, spawn filters and the game-start table were all affected: CDUMM could not recover a single entry name from any of them, and now recovers every one. A sixth table was reading 3,508 of its records as nonsense and is now read correctly as having no names at all.",
            "<b>Twenty-two more of the game's tables can be read.</b> Their layouts were worked out from the game's own code and each one is checked by requiring it to account for every byte of every record, rather than merely reaching the end. These are readable only for now, not editable: no mod can write to them until each field has been checked against real values, which is deliberate.",
            "Nothing that worked before changes. The id-width fix is inert on every table using the two common widths, which is 126 of the 135 on this build.",
            "Thanks to AgentKush, who found the id-width bug while deriving the new layouts, and who also added a post-update check that answers whether a game patch has broken CDUMM's readers before users have to discover it.",
        ],
    },
    {
        "version": "3.12.0",
        "date": "2026-08-11",
        "notes": [
            "<b>Skill mods work again on the current game.</b> The August update added one byte to every record in the game's skill table, and CDUMM could no longer read 589 of its 2,013 entries. Any mod touching one of those skills reported success and changed nothing. Worse, the entries CDUMM did read were being read from one byte too far in, so the first half of each skill's data was wrong without anything looking wrong. Both are fixed: all 2,013 entries now read correctly, and CDUMM works out which layout your game uses instead of assuming.",
            "<b>Character Creator's Female Animations starts the game again.</b> CDUMM was writing the character's gender value into the wrong place, so the part of the mod that actually switches the character over never happened, and an unrelated slot was overwritten instead. This mod had never once worked in CDUMM, on any version. Confirmed working in game by woowoots (#302), who tested it three times and whose observation that it had never worked is what found the cause.",
            "<b>Status-group mods apply again.</b> The writer checked the table against a size that was correct when it was written and is not correct now, so it refused every record and reported a layout error. Nothing was wrong with the table. It now measures the size from the file instead of assuming it. Found by AgentKush (#356) while investigating something else.",
            "Thanks to AgentKush, who found the skill-table break and built the tool that identified the missing field from the game's own data, and to woowoots and lurkser for testing the character fix and reporting results that repeatedly proved earlier theories wrong.",
        ],
    },
    {
        "version": "3.11.0",
        "date": "2026-08-07",
        "notes": [
            "<b>A mod can no longer smuggle extra commands past you when CDUMM runs its script.</b> The command was being handed to the Windows shell as a line of text, so anything the shell treats as punctuation inside a file name was read as a further instruction rather than as part of the name. CDUMM now starts the script directly and never gives the shell a second look at it, which means a file name is only ever a file name.",
            "<b>A mod can no longer use an XML patch to stall CDUMM or read files off your disk.</b> Mod-supplied XML was parsed with external entities left on. That allows a tiny file to unpack into an enormous one, and allows the document to pull in files from your machine while it parses. A four-line test file expanded to ten thousand characters before this change and expands to nothing after it. Entity resolution and network access are now off for every mod-supplied document.",
            "Both of these need a mod built on purpose to do it, so this is hardening rather than a fix for anything that has been reported happening. Neither changes how ordinary mods behave.",
            "<b>The warning after Apply no longer tells you a mod did nothing when it did.</b> When CDUMM skipped a single character record, it still announced that the mod had \"produced 0 byte changes\", while the note directly underneath said the mod's other records had applied. Both could not be true, and the one on top was the wrong one: in the case that surfaced this, 19 of the mod's 25 edits had been written. The header now reports what it actually is, a warning, and the detail underneath still names any mod that genuinely wrote nothing. Found via woowoots (#302).",
            "Thanks to AgentKush, who found and fixed the two security issues above.",
        ],
    },
    {
        "version": "3.10.0",
        "date": "2026-08-05",
        "notes": [
            "<b>CDUMM now tells you when a UI mod is too old for the current game.</b> The August 1 update renamed the attributes the game's interface reads, so any mod that replaces a game screen and was built before that date installs perfectly and then does nothing at all — no error, no skipped file, no clue. CDUMM now compares the mod's file against the game's own copy and says plainly that the mod predates the change and needs an update from its author. It cannot repair those mods, but it will no longer stay silent about them. Found via umibozuT (#337).",
            "<b>Status-group mods apply.</b> These edit a table that also carries an index pointing back into the list being changed, so writing the list alone left the two disagreeing. CDUMM now updates both together, and refuses edits that cannot be represented consistently rather than writing a table the game never ships.",
            "Thanks to AgentKush, who wrote both of these.",
        ],
    },
    {
        "version": "3.9.0",
        "date": "2026-08-04",
        "notes": [
            "<b>Item mods work again on the August 1 game update.</b> That patch changed the item table's layout, and CDUMM could no longer read a single one of its 6,581 records — so every mod that edits an item (stack sizes, prices, durability, sockets, gear stats) was refused outright. The new layout is decoded and those mods apply again.",
            "<b>Fixed a crash caused by a half-applied character mod.</b> When a mod set several fields on one character and CDUMM could place some but not all of them, it wrote the ones it could — leaving that character with another character's appearance driven by its own animation data, which crashes the game on load. A character is now either fully updated or left untouched, and you are told which one was skipped and why. Found via lurkser (#329).",
            "<b>Four more kinds of mod apply instead of doing nothing.</b> Recipe unlocks, pickup-range mods, weapon and armour stat edits, and the status-group mods each needed a different part of the game's data decoded. Each previously reported success while changing no bytes.",
            "<b>CDUMM finds Xbox and moved game installs it used to reject.</b> It was deciding whether a folder was your game by looking at the folder's <i>name</i> rather than what was inside it, so a perfectly good install in an unusual location was refused with no way forward. It now checks for the game's actual data files. Found via Bambola01 (#342).",
            "<b>Character Creator's race and gender picker appears again.</b> Version 7.7 stopped packing its files and ships them loose instead, which the picker did not recognise, so it silently offered nothing. Found via lurkser (#329).",
            "<b>Several places where CDUMM could have written to the wrong bytes now refuse instead.</b> When the game's layout shifts underneath it, CDUMM would previously carry on and use a position it could not actually account for. It now stops and says so, rather than guessing. This is prevention rather than a bug anyone reported.",
            "Thanks to AgentKush, who wrote nearly all of this release, and to lurkser, umibozuT, Bambola01 and woowoots for reports detailed enough to act on.",
        ],
    },
    {
        "version": "3.8.0",
        "date": "2026-07-29",
        "notes": [
            "<b>Four more kinds of mod now apply instead of doing nothing.</b> Unlock All Recipes was applying 0 of its 166 changes, Fast Pickup 0 of 10, and the DIRECT SPEED stat mods and Ultra Hard Mode were writing nothing at all. Each needed a different part of the game's data decoded, and in each case CDUMM reported success while changing no bytes. All four apply now.",
            "<b>A wrong value can no longer be written when the game's layout shifts.</b> The buff table stores entries whose lengths vary. If a future game patch changes one of those lengths, CDUMM used to keep walking and hand back a position that was slightly off, which is how a mod silently writes to the wrong place. It now only uses positions it can actually account for, and refuses the rest rather than guessing.",
            "<b>A failed mod update can no longer delete the mod you already had.</b> Re-importing an updated pack used to remove the installed copy before writing the new one, so anything going wrong in between (a locked file, a full disk) left you with neither. The new copy is now staged first and only swapped in once it is complete, and the previous one is kept if anything fails.",
            "<b>CDUMM reads game files it previously mistook for corrupt.</b> A number of the game's own file types are encrypted, and CDUMM only recognised that by file extension, so anything else came back as unreadable noise. It now detects the encryption itself, which makes roughly 90,000 more files in a normal install readable.",
            "<b>When Apply is locked, it now tells you the real reason.</b> If CDUMM could not read your game's version during the last scan, usually because antivirus or Steam was holding the file, it used to say the game had been updated. That was simply wrong. It now says the version could not be read, that this is normally temporary, and what to do about it. The Activity log records what actually happened too, rather than always logging success.",
            "Thanks to AgentKush, who wrote effectively all of this release.",
        ],
    },
    {
        "version": "3.7.0",
        "date": "2026-07-27",
        "notes": [
            "<b>Character Creator mods apply properly again.</b> Three separate things were stopping them. The shield module quietly applied nothing because CDUMM was using a record size from an older game build instead of reading it from your actual files. The appearance and model fields Character Creator 7.6 sets were not being written at all. And packs where the race and gender folders sit inside another folder never showed the picker, so you could not choose a variant. All three are fixed. Found via woowoots on GitHub (#302, #190).",
            "<b>Ultra Hard Mode works.</b> It sets five values on one buff record and was writing none of them, while reporting success. The buff table stores entries whose lengths vary, and CDUMM did not know the size of eleven of those entry types, so it lost its place partway through the record and everything after that point became unreachable. Those sizes are now worked out from the game's own files. Ultra Hard Mode goes from 0 of 5 values applied to 5 of 5.",
            "<b>CDUMM now blocks Apply if the game updates while it is open.</b> Previously it warned you but still let you apply, and applying mods built against the old files could crash the game on launch. It now stops and points you at Rescan Game Files, which unlocks Apply again straight away. Found via a bug report on GitHub (#307).",
            "<b>Mods packaged as a folder inside a same-named folder now import on Windows.</b> Some tools export a mod that way, and the doubled long name could push the path past a Windows length limit, so the import failed with a confusing error. Found via falobos76 on GitHub (#191).",
            "<b>Variant packs keep the option you picked when you update them.</b> If you chose a stack size and later dropped in an updated version of the same pack, CDUMM silently put you back on the first option in the list. Your choice now survives the update.",
            "<b>macOS: the window comes back after you close the game.</b> Once CDUMM hid itself, clicking its Dock icon or menu bar entry did nothing and the only way back was to relaunch it. Contributed by lwjiyuan (#300).",
            "<b>macOS: Find Culprit Mod works.</b> It was only looking for the Windows game executable, so it never found a running game on a Mac (#299).",
            "<b>Clearer messages when a mod cannot be fully applied.</b> Skipped-file notices are now readable in dark theme and can be selected and copied, and when CDUMM cannot place part of a mod it names the exact fields involved instead of suggesting your game version is wrong.",
            "Thanks to AgentKush for the bulk of this release, to lwjiyuan for the macOS window fix, and to falobos76 and woowoots for the detailed reports and files that made these reproducible.",
        ],
    },
    {
        "version": "3.6.0",
        "date": "2026-07-18",
        "notes": [
            "<b>Popular item mods that need 'DMM' now work in CDUMM too.</b> A field the July 1.13 patch relocated inside the item table, prefab_data_list, is decoded again. This is what mods like Equip Everything and the AXIOM Mask Mega Collection need, and both were 100% blocked before this fix. Found via a sweep of the top 59 mods on Nexus (#285).",
            "<b>New mod format: .cdmod.</b> Mods exported by the new Crimson Desert Mod Package converter now import directly, including localization patches that only tweak specific strings rather than replacing the whole language file. Found via AgentKush's Nexus sweep (#288, #290).",
            "<b>Mods that edit different items in the same table no longer show as conflicting.</b> Two socket mods, one for helmets and one for gloves, both touch iteminfo.pabgb, so CDUMM flagged them as conflicting even though both apply cleanly in game. It now checks the actual item and field each mod touches, not just which file they share. Found via falobos76 on GitHub (#292).",
            "<b>Fixed a rare cause of a crash-on-launch when combining certain mods.</b> A byte-offset mod and a mod that rebuilds the whole item table could end up disagreeing about where in the file things are, corrupting the table. CDUMM now moves the byte-offset change onto the rebuilt table when it safely can, and refuses the change with a clear reason instead of writing to the wrong bytes when it can't. Found via falobos76 on GitHub (#293).",
            "<b>Large DMM-exported zip mods no longer fail to import on Windows.</b> Some mods are packaged as a folder and file sharing the same long name, which could push the extracted path past Windows' 260-character limit. CDUMM now keeps the extracted path short. Found via falobos76 on GitHub (#191).",
            "<b>Bug reports no longer cry wolf about a 'previous session crashed' that never happened.</b> A harmless, already-handled warning during the splash screen's first paint was being logged as a crash, so every single bug report opened with a false alarm. CDUMM now tells that apart from a real fault, and also keeps the actual previous crash trace around instead of overwriting it on the next launch.",
            "<b>New Format 3 mod operations: clone_record, new_record, delete_record, array_append, and the match selector.</b> Mod authors can now duplicate an existing item as a base for a new one, remove records, append to certain lists, and target a batch of records by a shared property instead of listing every key by hand.",
            "New: a gear stat editor in the Game Data tab, and broader support for DMM Mod Builder-style mods (match-all selectors, the $in operator, inventory slot counts, character cooldowns, and stat mods).",
            "Thanks to AgentKush for consolidating and testing all of the above, and to falobos76 for the detailed bug reports and reproductions that made several of these fixes possible.",
        ],
    },
    {
        "version": "3.5.0",
        "date": "2026-07-08",
        "notes": [
            "<b>Item and character mods work again on game version 1.13.</b> The July patch changed the item table layout again, so most item mods (stack sizes, sockets, durability) applied with zero changes, and some large mods were stalling the apply process entirely. Character mods (mesh, skeleton and appearance swaps) were also affected: every record failed to parse, so those mods silently did nothing. Both tables are readable again, and the parser now recognizes when a table's layout has shifted instead of hanging. Found via woowoots, lupo1190 and Yorivel on GitHub (#247, #257).",
            "<b>Female Armor Module now installs its model, not just its icons.</b> That mod bundles a compiled model swap alongside a separate icon mod in the same download. CDUMM was only picking up the icons and quietly skipping the model. Both halves now install as two separate mods you can toggle on their own. Found via woowoots on GitHub (#241).",
            "<b>New: Game Data tab.</b> A built-in browser for everything your Crimson Desert install ships: search and preview any of the game's 1.6 million archived files and 133 data tables without leaving CDUMM. Textures decode and preview in 3D, audio plays back and exports to WAV, and data tables show their real fields where the layout is known.",
            "<b>New: in-app mod maker.</b> From the Game Data tab, double-click a verified field to edit its value, then turn your edits into a real mod with one click. Only fields CDUMM has confirmed the exact byte layout for are editable, so there's no risk of writing to a guessed offset.",
            "Launching the game on macOS Steam installs no longer fails with 'Steam needs to be running' when Steam is, in fact, running.",
            "Fixed a color bug in the Activity Log's filter chips that made some categories render with the wrong tint.",
            "Thanks to AgentKush and raxjinn, who contributed the 1.13 fixes, the Female Armor Module fix, the Game Data tab and mod maker, and the macOS launch fix in this release.",
        ],
    },
    {
        "version": "3.4.2",
        "date": "2026-06-30",
        "notes": [
            "<b>Mods that edit in-game text now apply.</b> Some mods (like the Female Armor Module) change string entries CDUMM stores as a variable-length field, and those used to be skipped with a 'comes in a later update' note. CDUMM now rewrites the text in place, found by its key, and rebuilds the table index so the file stays valid. Checked against the whole vanilla string table, where every entry comes back byte for byte identical. Found via lurkser, pinapana and woowoots on GitHub (#224).",
            "<b>Disabling a mod no longer leaves a 'Missing directory' error.</b> Turning off a mod that added its own game folder used to delete that folder while the master index still pointed at it, so the post-apply check reported a missing directory and the only way out was to re-verify the game files. CDUMM now keeps the index in step with what is actually on disk after the mod's files are removed, and the message names the mod responsible. Found via falobos76 on GitHub (#225).",
            "Thanks to AgentKush, who contributed the change that names the mod behind a 'Missing directory' notice (#231) and a clearer message for mods that edit variable-length text fields (#227), plus build-system fixes.",
        ],
    },
    {
        "version": "3.4.1",
        "date": "2026-06-23",
        "notes": [
            "<b>Item mods work again on game version 1.12.</b> The June 20 game update (build 23831243) changed the item table layout again, and every Format 3 item mod stopped applying with a '0 byte changes' result. The parser now reads the 1.12 layout, so stack mods, store mods, equipment unlocks and the rest apply on 1.12 again. A small group of guild-flag items uses a shape that is not fully decoded yet, so those are carried through untouched, which is fine since no mod edits them. Found via woowoots, pinapana and falobos76 on GitHub (#219).",
            "<b>One-click Update All.</b> A new button on the mods page downloads and reimports every outdated mod in one go, one at a time, keeping each mod's enabled state, load order and folder group. Press Apply afterwards to write the updates to the game.",
            "<b>Applying a very large mod no longer gets cut off partway through.</b> The progress watchdog judged a stall by the percentage bar, which does not move while one huge archive is being composed (the No Camera Auto Zoom mod routes thousands of animation files into a single archive), so it killed a working apply after about three minutes. It now treats ongoing work as alive and only stops a genuinely hung process. Found via drayvenvindell on GitHub (#218).",
            "<b>Configurable mods no longer vanish when you re-pick their options.</b> Opening the gear on an already imported configurable mod and choosing different options used to delete the mod and re-import it as new entries, so the original disappeared from your list. It now updates the existing mod in place. Found via lurkser on GitHub (#203).",
            "<b>Remove ReShade from inside CDUMM.</b> The ReShade panel has a new Remove ReShade button that deletes the proxy DLL, ReShade.ini and the shaders folder after a confirmation. Your imported preset files are kept and you can reinstall any time. Requested on GitHub (#205).",
            "<b>The 'ReShade is not installed' steps are easier to spot.</b> The title and the steps now sit in a highlighted box that draws the eye, with the Download button below it. Suggested by ProfessorRaltheraz on Nexus.",
        ],
    },
    {
        "version": "3.4.0",
        "date": "2026-06-17",
        "notes": [
            "<b>Equipment unlock mods that edit equipable_hash now actually apply.</b> The previous fix taught the writer the field name, but the importer was still skipping every one of these edits before they reached the writer, so the mod imported with nothing to apply and came back with a '0 byte changes' result. The importer now passes these edits through. Verified on AbyssGearUnlock (all 190 edits land and the item table stays valid). Found via pinapana's retest on GitHub (#191).",
            "<b>Bare ReShade <code>.addon64</code> mods now import and install into bin64 instead of being detected but never applied.</b> The loose-loader gate <code>AsiManager.contains_asi()</code> still only recognised <code>.asi</code>, even though staging, install and scan were all extended to handle <code>.addon64</code> via <code>LOOSE_LOADER_SUFFIXES</code>. A bare <code>.addon64</code> drop, or a zip/7z whose only loader content was a ReShade addon, therefore failed the gate and was never routed to install -- the addon showed up as detected/staged but never landed in bin64. The gate now counts both loose-loader suffixes. Reported on GitHub (#202).",
            "<b>A mod's folder group is no longer lost when you update it.</b> Updating a mod (dropping a new version, or click-to-update) dup-removes the old row and re-imports; the post-import state restore re-applied <code>priority</code> and <code>enabled</code> but not the user's folder <code>group_id</code>, so updated mods silently fell out of their group. The group is now snapshotted with the rest of the update state and restored. Reported on GitHub (#161).",
            "<b>Mod preset/toggle picker no longer traps the app off-screen.</b> A JSON mod whose preset opens the toggle picker with many options grew the modal taller than the window, pushing the Apply/Cancel buttons off the bottom -- the dialog was unclickable and the whole app looked frozen, forcing an End Task. The toggle picker now caps its scroll height to the parent window the same way the import preset picker already does (#200), so the list scrolls internally and the buttons stay visible. Reported on GitHub (#196).",
            "<b>Two latent bugs fixed (found via static analysis).</b> (1) Picking an invalid game directory in Settings raised an <code>UnboundLocalError</code> instead of showing the invalid-directory warning -- a redundant local <code>InfoBar</code>/<code>InfoBarPosition</code> import shadowed the module-level one, leaving the name unbound on that path. (2) The main window defined <code>resizeEvent</code> twice; the second silently overrode the first, so the update banner stopped following the window on resize. Both restored.",
            "<b>CDUMM no longer crashes when importing a .zip mod on Python 3.10.</b> The zip reader requested a UTF-8 filename-decoding option that only exists on Python 3.11 and newer, so on 3.10 (still a supported version) every .zip import failed with an unhandled error before the mod could load. That option is now used only where the running Python provides it, with a clean fallback on 3.10.",
            "Thanks to AgentKush, who contributed five of the fixes in this release: the ReShade .addon64 install gate, folder-group preservation across updates, the preset picker height cap, the two static-analysis bug fixes, and the Python 3.10 zip-import guard.",
        ],
    },
    {
        "version": "3.3.23",
        "date": "2026-06-16",
        "notes": [
            "<b>Store and refinement mods now apply on game version 1.11.</b> The June 12 game update changed the store table layout the same way it changed the item table, so any mod editing a shop's stock list (refinement cost mods, store mods) came back with a '0 byte changes' result. The store parser now reads the new layout. Found through pinapana's report on GitHub (#183).",
            "<b>Equipment unlock mods now apply.</b> AbyssGearUnlock and mods like it write a field name in a mixed-case style the apply step could not match to the game's own name for it, so the edit silently did nothing. Those names now resolve. Found via the AbyssGearUnlock retest on GitHub (#191).",
        ],
    },
    {
        "version": "3.3.22",
        "date": "2026-06-13",
        "notes": [
            "<b>Item mods work again on game version 1.11.</b> The June 12 game update (build 23693656) changed the item table layout one more time, and every item mod stopped applying with a '0 byte changes' result. The parser now reads the new layout, so stack mods, socket mods, refinement and store mods, and all other item-table mods apply on 1.11 again. Found through retests from falobos76, pinapana, woowoots, and bjbutcher on GitHub (#191, #207, #209).",
            "<b>Mods with a hidden or removed Nexus page, and mods you renamed locally, no longer sit with a blank up-to-date status.</b> A page that was taken down now shows a clear source-removed mark instead of being re-checked forever, and a mod you renamed on your own machine is matched back to its original Nexus file so its status resolves.",
            "<b>Mods skipped by the API-saving optimization now show their real up-to-date state.</b> Mods confirmed current within the past week are not re-checked against Nexus (by design, to save API calls), but they showed up grey as if never checked. They now show green from their cached state, and a cached state can never hide a known pending update. Thanks to Faisal for the report.",
        ],
    },
    {
        "version": "3.3.21",
        "date": "2026-06-11",
        "notes": [
            "<b>Socket mods and other item mods that grow the item table now apply.</b> The apply step measured a change by its NEW size instead of the region it replaces, so any item-table change that made the table bigger (the Sockets modules of CD QOL Suite add about 2 KB) was always skipped with an 'exceeds file size' warning before it could even be compared. Found via falobos76's retest on GitHub (#191).",
            "<b>The item table's offset index is now rebuilt whenever the table grows or shrinks.</b> Without it, every record after the first size change had a stale index entry and the game read garbage. The same protection that storeinfo and equipslotinfo mods already had now covers item and skill mods (#191).",
            "<b>Mods editing different files inside the same small archive no longer fight each other.</b> Entry-level composition previously only ran for archives over 10 MB, so two mods touching the same small config archive (the materials/renderpass one both VAXIS mods use) were winner-takes-all even with zero file overlap. Reimport both mods on this version to pick up the fix. Found via RoGreat's report on GitHub (#199).",
            "Encrypted-but-uncompressed files (the technique/.material class from #199) now import correctly through entry-level composition too; they used to be stored scrambled and the game read garbage.",
            "<b>ALL item-table edits now go through the version-correct parser.</b> Simple field edits (cooldowns, tiers, categories) used to walk an outdated layout description on game version 1.10 and could silently do nothing or write to the wrong place. They now use the same parser that tracks the live game layout.",
            "<b>Mods that run scripts now ask for your permission first.</b> Dropping an archive containing a script used to execute it immediately with no prompt. CDUMM now explains what the script is and only runs it after you confirm.",
            "<b>Updating a mod by dropping a new version no longer deletes the old one first.</b> If the new import fails, your working version is restored instead of being lost.",
            "Startup cleanup no longer deletes mods that merely share a display name. Two variants like 'Trust Me 2x' and 'Trust Me 5x' look identical after name prettifying; removal now requires identical version and content.",
            "Cleanup of old overlay folders now happens only after an apply fully commits. A failed apply used to be able to roll back to game files that pointed at already-deleted folders, which crashed the game at boot.",
            "Mods applying on top of each other now adapt to the item table's real size when other mods already grew or shrank it, instead of reading a stale-length slice that cut the table mid-record (#191).",
            "Relocated patches that change size no longer overwrite the bytes right after them (grow) or leave stale bytes behind (shrink).",
            "Plugin INI files saved with a byte-order mark no longer lose their hook info in the ASI panel.",
            "Reapplying unchanged structure-changing mods no longer drops their index file from the overlay on the second apply.",
            "Test Mod mode can no longer delete your newest real mod when the trial import fails.",
            "The Nexus API key is no longer written into the log file.",
            "Renaming an ASI plugin works again (the rename used to silently revert).",
            "Switching language no longer paints every version pill green; unknown update state stays grey.",
            "Recovery flow no longer reports success when the apply never started, and no longer times out while a long rescan is still working.",
            "A worker process that fails to launch (e.g. blocked by antivirus) no longer leaves the app stuck on Busy until restart.",
            "Theme switching now restyles all tool pages, not just one.",
            "Find Culprit's progress log shows live progress lines again.",
            "Fixed the corrupted Chinese welcome message.",
            "Mods that target items by name instead of numeric key now apply on item and skill tables.",
            "The German translation is complete again (84 missing strings filled), and large parts of the settings, mods, and tools pages that were English-only are now translatable.",
            "Mod load-order priority is respected again when two JSON mods edit the same bytes (the merge order was inverted).",
            "Directories with more than 255 archives no longer resolve files to the wrong archive (a numeric field was read one byte short in three places).",
            "Many smaller fixes from a full code audit: stale-drive launch hangs, secure connections for Nexus login, update-banner version comparisons, batch import cleanup, HTML patches applying to every match, and more.",
        ],
    },
    {
        "version": "3.3.20",
        "date": "2026-06-10",
        "notes": [
            "<b>Mixing item mods no longer silently drops the JSON ones.</b> When the combined item-table change was checked at apply time, a single stale byte anywhere (an old contaminated backup, or another mod already touching the table) failed the whole comparison and every JSON item mod was skipped at once, with a warning that printed megabytes of raw data. The change now rebuilds itself against the bytes actually present, so it layers cleanly on top, and the warning shows a short summary instead of the data dump. Thanks to falobos76 on GitHub (#191).",
        ],
    },
    {
        "version": "3.3.19",
        "date": "2026-06-10",
        "notes": [
            "<b>A mod you just updated no longer keeps asking to be updated.</b> After updating a mod through CDUMM, closing and reopening the app would flag the same mod as needing an update again, every time. The update was applied correctly, but the stored version number was left at the old value, so the next update check thought you were still on the old file. The version is now recorded with the update, so once a mod is current it stays current. Thanks to Faisal for the report.",
            "<b>Available updates no longer vanish from the mods list.</b> A check could find updates and show the red Click To Update pills, then a second check moments later made them disappear and report everything up-to-date. The second check skipped mods it had just verified (by design, to save API calls), but the result handling threw away what the first check had found about them. Each check now keeps the known state of mods it skipped, so updates stay visible until you actually install them. Thanks to GabrielNunesIT on GitHub (#194).",
            "<b>Item mods work again on the current game version.</b> Mods that edit item data (stack sizes, durability, cooldowns, buffs, sockets, and similar) were importing with zero changes on recent game versions, because the game updates changed the item table layout in four places and CDUMM was still reading the old one. The reader now matches the current game, verified byte-for-byte against the full item table, and a 1,820-change stack mod applies completely in testing. Thanks to IliyaBrook (#182) and falobos76 (#191) on GitHub.",
            "<b>Store mods that add items to a shop now apply.</b> Mods using the stock_data_list field (like adding pets to the Hernand pet store) were rejected because CDUMM could not write the store table's stock records. CDUMM now reads and rebuilds store stock lists natively, keeps existing store entries byte-identical, and refuses cleanly instead of guessing when a mod uses a part of the format that is not mapped yet. Thanks to pinapana on GitHub (#183).",
            "<b>Character Creator's equipment modules import now.</b> The Female Rapier and Shield module (and anything else editing equip slot hash lists) was rejected because CDUMM had no layout for the equip slot table. CDUMM now reads and rewrites those hash lists natively, leaving every other byte of the table untouched. Thanks to woowoots and lurkser on GitHub (#190).",
            "<b>A third launch option for Steam installs that refuse to start the game.</b> On some machines Steam answers both of CDUMM's launch methods with \"Game configuration unavailable\" even though pressing Play inside Steam works. Settings now offers Game exe (skip Steam), which starts CrimsonDesert.exe directly while Steam runs in the background, the same approach another manager uses successfully on an affected machine. The default behavior is unchanged. Thanks to lupo1190 on GitHub (#186).",
            "<b>VAXIS Water Physics Overhaul (and similar material mods) work on the current game again.</b> The latest game update moved those material files and started storing them encrypted. CDUMM already followed the move, but it was writing the mod's plain text where the game now expects encrypted data, so the materials silently failed to load. CDUMM now detects encrypted slots even when the file is not compressed and encrypts the replacement to match. Thanks to lupo1190 on GitHub (#199).",
        ],
    },
    {
        "version": "3.3.18",
        "date": "2026-06-08",
        "notes": [
            "<b>Recovery no longer loops forever after a game update.</b> Some setups got stuck where Start Recovery took a fresh snapshot, but the next launch said the files did not match and asked to recover again. The snapshot was saving the file list correctly but failing to record the new game version because the database was briefly locked, and the error was being hidden. The game version is now saved as part of the snapshot itself, so it sticks and the prompt stops coming back. Thanks to xenoi60 on GitHub (#163).",
            "<b>The preset chooser keeps its Install button on screen with long preset lists.</b> Mods that ship many presets grew the Choose Mod Preset(s) window taller than the screen, so the Install and Cancel buttons ended up below the bottom edge and could not be clicked. The preset list now scrolls inside the window instead of pushing the buttons off, so they stay visible at any window size. Thanks to lupo1190 on GitHub (#200).",
            "<b>Character creator mods now ask which race and gender to install.</b> Mods that ship per-race body folders (Human, Goblin, Orc, male and female) alongside a few JSON option files were skipping straight to the JSON options and never showing the race picker, so there was no way to choose your character. The race and gender picker now comes first for these mods. Thanks to lurkser and woowoots on GitHub (#190).",
        ],
    },
    {
        "version": "3.3.17",
        "date": "2026-06-05",
        "notes": [
            "<b>The Launch button now works on more Steam setups.</b> On some installs CDUMM sent a truncated Steam app id and Steam answered 'Game configuration unavailable', and the Direct launch option could not find steam.exe when Steam lived in a custom folder. Both now resolve from the actual game folder. Thanks to lupo1190 on GitHub (#186).",
            "<b>characterinfo mods can patch the appearance/mesh and model-path fields.</b> The lookup_22 (appearance) and lookup_24 (model path) fields were silently rejected before and are now applied. Thanks to Yorivel on GitHub (#192).",
            "<b>A failed import is no longer reported as a success.</b> When the import worker died without printing an error, CDUMM treated it as a completed import. It now surfaces the worker's exit code so a silent failure is visible instead of looking like it worked. Thanks to RoGreat on GitHub (#193).",
            "<b>Crimson Browser mods that add new preview textures no longer lose them.</b> Barber and character-creator images shipped under a numbered folder were treated as replacements of existing files and skipped, so they never loaded in game. They now go through the new-texture path. Thanks to RoGreat on GitHub (#193).",
            "<b>Find Culprit Mod is disabled on Linux and macOS.</b> It decides crash vs stable from Windows crash dumps that do not exist on those systems, so it would report a false crash every round and blame an innocent mod. It is now turned off there with a short explanation, like the ASI plugins section. Thanks to RoGreat on GitHub (#195).",
            "<b>Reimport from source now works for Crimson Browser, loose-file and texture mods.</b> CDUMM was storing the converted files as the mod source instead of the original download, so reimport re-applied stale data built for the old game version and the mod stayed outdated. It now keeps the original archive, so reimport rebuilds the mod against the current game. Mods imported before this update need one fresh import (re-download) to store the right source. Thanks to jikulopo on GitHub (#165).",
        ],
    },
    {
        "version": "3.3.16",
        "date": "2026-06-02",
        "notes": [
            "<b>NexusMods downloads and the in-app update check no longer fail with CERTIFICATE_VERIFY_FAILED.</b> OmiCron07, linkinzelda, animalt68, HaZt-Panda and devCKVargas (GitHub #175 / #178 / #179 / #185) all hit the same error after the latest Crimson Desert game patch, with messages like 'certificate has expired (_ssl.c:1032)'. PyInstaller freezes whatever CA bundle ships with the Python build at exe-build time, so once any root in that bundle expires the frozen exe stops trusting half the internet, including api.nexusmods.com. CDUMM now builds its SSL contexts from certifi's Mozilla-tracked CA bundle (added as an explicit runtime dependency and shipped inside the exe), so the trust store stays current as long as certifi is updated. The three places this matters, Nexus API requests, GitHub release polling, and the NXM direct download, all go through the new helper now. Reporter and concept credit to OmiCron07 (PR #180).",
            "<b>The in-app update download path no longer hangs the UI on a different repro than v3.3.15 thought it fixed.</b> jikulopo (GitHub #170) ran v3.3.15 from source after the QueuedConnection fix landed, instrumented the download flow with extra log lines, and showed that the slot still ran on the worker thread and the InfoBar parent assignment still crashed with 'QObject::setParent: Cannot set parent, new parent is in a different thread'. Verified empirically against PySide6 6.11: connecting a worker signal to a free Python callable with QueuedConnection routes the call to the sender's thread, not the receiver's, because Qt has no QObject receiver to anchor the queue. The worker signals now go through a tiny QObject dispatcher parented to the main window, so the bound methods carry main-thread affinity and the slot really does run on main where InfoBar.success works. The mechanism is locked in by a regression test that pins both the old broken pattern and the fix pattern.",
            "<b>The Launch button writes useful diagnostics now.</b> lupo1190 (GitHub #186) reported the game stopped launching from CDUMM after their game install transitioned past a particular Steam state, but the cdumm.log contained zero entries from the click because every branch of _on_launch_game was silent. The handler now logs which channel it hands the launch off to (Steam URI with the resolved app_id, Xbox shell URI, or the direct bin64 exe) and the install-type detection result, so the next launch regression can be triaged from the log instead of asking the user to add instrumentation. Pure observability add, no behaviour change.",
            "<b>CDUMM respects the version in your mod's manifest instead of overwriting it with whatever the Nexus filename happens to encode.</b> Balzhur (GitHub #187): downloaded 'Easier QTE x2 v1.2.1' (Nexus 664) and CDUMM displayed it as v1.1. The mod author had bumped modinfo.json to 1.2.1 without renaming the Nexus file, so the archive filename still carried the 1-1 version slot, and the post-import block was running a filename parser whose output overwrote the manifest value the import worker had just written. The block now reads the existing mods.version row (which the import worker writes from modinfo.json or the JSON-mod top-level version BEFORE the post-import path runs) and only falls back to the filename or cached Nexus latest_version when the manifest path was empty or returned the import-handler default '1.0', or when the import is the click-to-update flow that lands an nxm_<mod>_<file>.bin temp with no manifest (the GitHub #164 case, still works).",
            "<b>Three Configure-window and click-target polish items from devCKVargas (GitHub #184).</b> One, the preset-picker dialog now scales with the parent window instead of capping at a 500 px sliver against empty space on 1440p. Floor stays at 500 px wide / 200 px tall for small windows, ceiling becomes max(500, 55 percent of parent width) and max(200, 45 percent of parent height) so big monitors get a usable picker. Two, the About-page link cards are clickable on the whole row now, not just the small Open button on the right, with a pointing-hand cursor on hover so the affordance is obvious. The Open button stays for discoverability. Three, double-clicking a mod card toggles its enabled state; the double-click programmatically toggles the existing checkbox so the same signal path runs as a manual click.",
            "<b>Settings has a new 'Steam launch method' dropdown.</b> lupo1190 (GitHub #186) hit a Steam-side regression where the URI launch path (steam://rungameid) fires 'Game configuration unavailable' on his 1.09 install while pressing Play in the Steam Client launches the game fine. The new Game-group setting in Settings exposes an opt-in 'Direct (-applaunch)' mode that runs steam.exe -applaunch <appid> instead of the URI, mirroring exactly what the Steam Client uses for its Play button. Default stays on URI so nothing changes for working installs. Affected users now have a one-click workaround they can flip without hand-editing the config table.",
            "<b>Clearer log line when the iteminfo / skill native parser fails on CD 1.09.</b> The raw struct.error that the parser threw before was hard to read in a bug-report bundle; the log now explicitly names GitHub #182 as the tracking issue for the 1.09 schema shift and points users at Format 2 offset-based byte patches as the working alternative until the Format 3 list-of-dict path catches up. Pure log-quality improvement, no behaviour change.",
        ],
    },
    {
        "version": "3.3.15",
        "date": "2026-05-29",
        "notes": [
            "<b>The in-app updater no longer freezes the GUI on download complete, and the new exe actually replaces the running one on Windows.</b> Elec0, jikulopo, devCKVargas and AwfulLon GitHub #170/#172 all reported the same symptom on different installs: the download bar fills, CDUMM3.exe.part appears, the bar disappears, and the UI hangs forever. There were two bugs feeding the same failure. First, the worker-thread signals connected to local Python callables defaulted to Qt's DirectConnection, so the slot that creates the success InfoBar ran inside the download thread; Qt refused to parent the InfoBar to the main window across thread boundaries and the GUI quietly froze (jikulopo identified this from a Python-source run: 'QObject::setParent: Cannot set parent, new parent is in a different thread'). The three slots (progress, done, failed) now connect with Qt.ConnectionType.QueuedConnection so they always run on the main thread. Second, when CDUMM3.exe lives at the same path the updater downloads to (Downloads folder, the default), os.replace fails with WinError 5 because Windows will not overwrite a running exe. The updater now uses the Chrome / Discord pattern: rename the live exe to CDUMM3.exe.old (Windows DOES allow that on a running binary), put the new exe in place, and clean up the .old file on the next launch. macOS and Linux are unaffected because their kernels allow overwriting a running binary outright.",
            "<b>Skip More Animations and similar Format 3 mods now actually import all of their paseq patches.</b> jikulopo GitHub #167: retested v3.3.14 and reported the same 18 patches skipped on a fresh apply with all the twin-retry code shipped to convert_json_patch_to_paz and process_json_patches_for_overlay. The bundle showed why: Format 3 JSON mods come through import_json_as_entr, which had no twin-retry at all. With the wrong twin picked at import time, all 6 changes per file failed the original-bytes check, the file was logged as skipped, and the mount-time retry that was supposed to catch this never got a chance because the import had already discarded the changes. import_json_as_entr now walks the same basename twins as the other two import paths and adopts whichever twin lands the most patches.",
            "<b>Socket-equipment mods exported from DMM now import on CDUMM.</b> pinapana GitHub #171: a new socket mod that targets the three iteminfo drop-default-data fields (_addSocketMaterialItemList, _socketValidCount, _useSocket) was rejected with 'no field_schema entry' and 'no list writer yet' messages, while neighbouring fields like equipable_hash applied cleanly. CDUMM already had the parser and writer support for all three (they live under drop_default_data inside the iteminfo native parser), but Format 3 field-name routing did not bridge DMM's binary-side underscored camelCase exports to CDUMM's dotted snake_case paths. The format3 parser now aliases the three names at parse time so both the validator and the iteminfo nested-path writer see drop_default_data.add_socket_material_item_list / .socket_valid_count / .use_socket and handle them with the existing nested-path machinery. No new RE was needed, the layout was already pinned by the 6235-record vanilla round-trip walk.",
            "<b>CDUMM has a native Linux build now, no Wine prefix required for the manager itself.</b> Andy Hunne contributed a Linux native path (PR #123): the manager runs as native Python on Linux while Crimson Desert itself keeps running under Proton/Steam. Includes Steam install auto-detection across the XDG default, the ~/.steam symlinks, Flatpak and Snap layouts, an nxm:// URL scheme handler via .desktop + xdg-mime, a placeholder ASI page (ASI plugins are intentionally not in scope because they need WINEDLLOVERRIDES on the Steam launch options, which the native build deliberately avoids), a launcher script that provisions the venv and optional Rust component, XDG portal file dialogs, and a Wayland app icon via cdumm.desktop + a hicolor theme entry. Tested end-to-end on Arch Linux with Python 3.14, and RoGreat helped validate the Nix-derivation packaging path. Windows users see no behaviour change, every new branch is gated behind IS_LINUX.",
        ],
    },
    {
        "version": "3.3.14",
        "date": "2026-05-27",
        "notes": [
            "<b>Skip More Animations now lands all 18 of its previously-skipped paseq patches.</b> jikulopo GitHub #167 retested v3.3.13 and reported the same 18-patch skip on a fresh apply with the v3.3.13 twin-retry in place. The bundle showed the cause: the v3.3.13 retry fires AFTER _apply_byte_patches reports a mismatch, but the tainted-mod guard runs BEFORE the apply and drops every change from a mod when any one of them fails the original-bytes check against the picked PAMT entry. With the wrong twin picked, the guard wiped all 6 changes for each of the three gimmick_craft_*.paseq files and the apply loop skipped the file before the retry could trigger. The retry now runs at the guard step too: when the guard drops every change against the first pick, the apply path walks the basename twins, retests with each, and adopts whichever twin keeps the most changes. Wrong-twin skip records do not leak into the user-visible skipped list when a clean twin is found.",
        ],
    },
    {
        "version": "3.3.13",
        "date": "2026-05-26",
        "notes": [
            "<b>CDUMM relaunches cleanly after you quit it from the system tray.</b> umibozuT GitHub #162 reported that once they closed CDUMM (after launching the game through it, which hides the window to tray) they could not start CDUMM again until a full system restart. Root cause: the tray's Quit action calls close() on the main window, but Qt's quitOnLastWindowClosed only fires when a VISIBLE window is closed; the window had already been hidden by the launch-game flow, so the close did nothing for the event loop. The Qt event loop stayed running invisibly with the process still holding the single-instance .gui_lock, and every subsequent launch was rejected as 'another instance is already running'. closeEvent now explicitly calls QApplication.quit() so the event loop unwinds and atexit can release the lock file handle.",
            "<b>Mods that target a file whose archive holds two copies of it under the same internal path now apply against the correct copy.</b> AeGhBrA and jikulopo GitHub #167: Skip More Animations (Nexus 774) patches three paseq files (gimmick_craft_stone_repair_01.paseq and friends) where 0014/0.pamt stores the file twice with the same logical path but different blobs. CDUMM only kept the second-parsed entry and the apply loop silently skipped every change with a byte-mismatch. The PAMT index now records every twin under a sidecar key, and the JSON apply loop retries on the alternate when the first pick produces zero applied patches, adopting whichever twin actually carries the patch's expected original bytes. Same retry runs at mount-time, so JSON-only mods land correctly without needing to re-import. Pure additive code path: files with a unique entry behave exactly as before.",
            "<b>Reimport from source now refreshes the stored vanilla file sizes, so the Mod check warning clears after one reimport instead of sticking.</b> jikulopo GitHub #165 reported right-click then Reimport from source produced no visible effect: the mod stayed flagged with 'size changed (NNN -> NNN). Game updated, mod needs re-importing' and uninstall plus redownload from Nexus was the only thing that worked. Root cause: every site that persisted a per-mod vanilla file size used INSERT OR IGNORE, so the size was written once at the first import and never overwritten. After a Steam patch the new vanilla size never reached the row, the size-check kept firing against the old stored value, and reimport looked like a no-op even though it had run cleanly. All seven storage sites now use INSERT OR REPLACE so reimport refreshes the size in place.",
            "<b>The red 'Click to update' pill stays GREEN after a successful click-to-update download, instead of bouncing back to red on the next Nexus poll.</b> LordOfRhun GitHub #164: after updating a mod via the in-card pill, the pill turned green for a moment, Apply ran, and the next 15-minute Nexus poll re-flagged the same mod as outdated. Root cause: click-to-update downloads land as nxm_MODID_FILEID.bin temp files with no version embedded in the filename and no modinfo.json alongside, so the post-import version probe returned an empty string and the row's stored version stayed the OLD value. The fallback wrote that OLD value back, the next poll saw local less-than latest, and the pill went red again. The post-import path now consults the cached Nexus update entry (which already carries the latest_version that triggered the pill in the first place) when the filename probes come up empty, so the row stores the correct new version.",
        ],
    },
    {
        "version": "3.3.12",
        "date": "2026-05-23",
        "notes": [
            "<b>The self-update download is now written atomically, so a failed download cannot leave you with a half-written CDUMM3.exe that refuses to launch.</b> cde2496 GitHub #147 reported \"Failed to load Python DLL python314.dll. LoadLibrary: The specified module could not be found.\" after a CDUMM self-update. The PyInstaller-frozen exe carries its embedded Python DLL inside the exe itself, so a partial write at the destination either fails to load that DLL or extracts an incomplete _MEIPASS bundle. The downloader now streams into <code>CDUMM3.exe.part</code> and only renames it onto the real path on full success. A network drop, an antivirus pause, or a user closing CDUMM mid-download now leaves the existing exe untouched and the .part file cleaned up.",
            "<b>The post-update reveal-the-file step no longer spawns an explorer subprocess, which closes one of the freeze paths the updater cluster keeps reporting.</b> jscouron #108, #142, AeGhBrA / JustDen1234 #151, xenoi60 #158 and HantooS0l0 #160 all see the GUI freeze around the post-download stage despite v3.3.7's deferred-timer plus DETACHED_PROCESS plus close_fds mitigations. CDUMM used to run <code>explorer.exe /select,&lt;path&gt;</code> via subprocess.Popen to highlight the downloaded file in Explorer; that Popen call was the one piece of the post-download flow that touched external processes and shell extensions. The reveal now goes through Qt's QDesktopServices.openUrl with no subprocess, no inherited handles, and no shared event-loop context. You lose the \"file highlighted in Explorer\" UX but the file is the only CDUMM3.exe in your Downloads folder, so it stands out fine. This is honest defensive mitigation, not a confirmed fix, because the cluster cannot be reproduced locally; it removes the one external-process touchpoint the freeze flow was passing through.",
        ],
    },
    {
        "version": "3.3.11",
        "date": "2026-05-22",
        "notes": [
            "<b>Refinement Cost Reforged and similar mods that retune crafting costs now apply.</b> AgentRatchet GitHub #125: Refinement Cost Reforged (Nexus 1342) imported but all 13216 of its intents were skipped, because they target multichangeinfo.pabgb with field paths like fixed_material_data_list[N].item_info and CDUMM had no reader or writer for that table. CDUMM now has a clean-room multichangeinfo.pabgb writer. It patches the item and count of a refinement recipe's material slots in place, or extends the slot list when a mod adds slots, and rebuilds the companion index file so the table stays consistent. Verified against the mod on a clean 1.07.00 file: 4720 refinement recipes get patched. About 6 percent of recipes sit behind a variable-length field the locator cannot pin down yet and are skipped rather than risk a corrupt crafting table; the rest apply.",
            "<b>Female Animations and similar character-swap mods now apply.</b> shaurya1188 GitHub #150: the mod targets characterinfo.pabgb with five fields (upper_chart.group_lookup, lower_chart.group_lookup, skeleton_name, lookup_25 and flag_c) and every intent was skipped because CDUMM's characterinfo layout carries no field names. CDUMM now writes those five fields. The field positions were verified against the vanilla 1.07.00 file, not guessed: the mod copies one character's animation setup onto Kliff, and the source character's record holds the exact target values, which pins each field to its slot. Verified end to end, all 15 intents across the three Kliff records write the expected values.",
            "<b>Better Unique Gears now applies all 205 of its intents instead of 156.</b> Luxxbell GitHub #135: the mod's Format 3 export writes a few iteminfo fields as a three-part a/b/c group (cooltime.a/.b/.c and the max_charged_useable_count equivalents) and also sets docking_child_data, an optional struct. CDUMM skipped all of those as nested writes it could not do. Verified against a vanilla iteminfo dump that the three a/b/c slots always hold one identical value per record, so they are one logical field. CDUMM now maps the dotted a/b/c names onto its flat field names and accepts the docking_child_data struct, so the 49 previously-skipped intents land.",
            "<b>Mesh mods that bundle an XML sidecar with a mesh and textures now import every file from a zip.</b> Axlred GitHub #146 and xenoi60 GitHub #153: mods like DragonSlayer-Berserk (Nexus 1430) ship a .pac mesh, several .dds textures, and a small .pac_xml sidecar. Importing the extracted folder worked, but importing the zip imported only the .pac_xml and silently dropped the mesh and every texture. Root cause: the zip and 7z import paths route any drop containing a loose XML-family file straight through the XML-only importer, and for a mixed mod that one sidecar tripped it. CDUMM now checks whether the drop also ships non-XML game content and, when it does, falls through to the normal matcher so every file is imported. Verified against the real mod, the zip import now produces the same result as the folder import.",
            "<b>A zip that bundles many Format 3 mods now imports each as its own entry instead of being rejected.</b> cde2496 GitHub #154: CD QOL Suite (Nexus 1591) ships 18 Format 3 mods in one zip, and CDUMM refused the whole archive and told the user to extract and import 18 files by hand. CDUMM now imports each Format 3 mod in a bundle as its own row in the mod list; mods in the bundle that target tables CDUMM cannot write yet are reported by name rather than aborting the rest. Separately, variant packs that use the newer multi-target JSON shape (such as Stamina and Spirit Unlimited, Nexus 2684) are now correctly detected and routed to the variant picker instead of falling through to the same rejection.",
        ],
    },
    {
        "version": "3.3.10",
        "date": "2026-05-20",
        "notes": [
            "<b>Mesh and texture mods that wrap their files in a gamedata/ folder now import without needing a manual rename.</b> Axlred GitHub #146 reported that mods like Nexus 1430 and 2130 would not import unless the user renamed the mod's gamedata/ folder to files/. Root cause: when CDUMM walks a dropped folder it builds candidate paths by stripping one leading directory at a time, then checked each candidate against the vanilla snapshot AND a game-file regex, breaking on the first hit. For a mesh file at gamedata/character/model/.../foo.pac the gamedata-prefixed candidate matched the regex first, so the file imported as a brand-new file at gamedata/character/... and the real vanilla character/... file was never replaced. The matcher now does two passes: first it tries the snapshot exact-match for every candidate slice, so the correctly-stripped path that names a real vanilla file always wins, then it falls back to the regex only for genuinely new files. This is wrapper-name-agnostic, so gamedata/, files/, game_files/, or any nesting all strip correctly.",
            "<b>Importing a texture pack that exceeds 4 GB now gives a clear error instead of an opaque worker crash.</b> mrkillerhomerxD GitHub #148 reported that importing HD Upscale x2 (Nexus 2618) failed with the cryptic message 'Worker crashed: I format requires 0 <= number <= 4294967295'. HD Upscale roughly 8x's every object texture, which pushes the object-texture PAZ archive past 4 GB. The PAMT record stores file offsets and sizes as 32-bit values, so any offset above 4 GB cannot be written and the underlying struct call raised. The 4 GB ceiling is a hard limit of Crimson Desert's archive format, the game itself cannot load a PAZ larger than that. CDUMM now detects the overflow before it happens and raises a clear message naming the mod and explaining the limit, so the user knows to use a lower-resolution variant rather than seeing a generic crash.",
        ],
    },
    {
        "version": "3.3.9",
        "date": "2026-05-20",
        "notes": [
            "<b>DMM Field JSON v3.1 mods that ship intents without a numeric 'key' field now import correctly.</b> AgentRatchet GitHub #125 retested Refinement Cost Reforged v2.3 (Nexus 1342) on v3.3.8 and the parser still rejected with 'targets[0] (multichangeinfo.pabgb) intents intent #0 is missing required key key'. The v3.1 spec lists key as required but also defines lookup as 'try entry name first, then numeric key' (CrimsonGameMods/FIELD_JSON_V3_1_SPEC.md), so in practice mod authors omit key when the entry name is unique. The parser now treats key as optional when entry is present and defaults to 0 as a sentinel for 'no numeric fallback'. The apply path resolves by entry name first so a 0 default cannot silently land on the wrong record (real iteminfo / multichangeinfo keys are 8 to 9 digit ints). When key IS present it still has to be an integer; bools and strings still raise. Two new tests in tests/test_format3_v3_1_dmm_dialect lock the contract.",
            "<b>Format 3 whole-table writer now logs the per-byte diff between vanilla and the writer's output.</b> pitonpp GitHub #105 retested v3.3.7 on macOS with Better Unique Gears (156 intents) and the new diagnostic logging showed the writer producing exactly one big change at file offset 0 spanning the whole table. mount-time then applied 0 of that change, which points at a content match between writer output and vanilla. New WARNING line fires when the writer's 'original' and 'patched' hex strings compare equal (meaning the writer effectively wrote vanilla despite the intent batch), and an INFO line otherwise shows the first byte index where they diverge along with both lengths. The next macOS bundle will pinpoint whether the writer is failing to mutate (writes vanilla unchanged) or whether mount-time is failing to find the modified bytes that the writer DID produce.",
        ],
    },
    {
        "version": "3.3.8",
        "date": "2026-05-19",
        "notes": [
            "<b>Stale CDUMM overlay dirs from prior applies are cleaned up again.</b> mrkillerhomerxD GitHub #141 reported that 004X and 005X dirs were not being deleted after each Apply, so the count of mod dirs grew on every run. Root cause: v3.3.6's external-tool protection (#83) and v3.3.7's widened version both keyed off 'any .pamt/.paz file in the dir', which meant the previous Apply's overlay dir (which always carries 0.paz + 0.pamt) was being protected as if it were a HAWT-style external tool. The fix is to write an unambiguous marker file (<code>_cdumm_overlay.marker</code>) inside every overlay dir CDUMM creates from v3.3.8 onward, and to let the orphan-cleanup loop delete dirs that carry this marker but are not the current Apply's overlay. External-tool dirs (HAWT, etc.) never carry the marker, so they continue to be protected as before. Same logic applied to the Fix Everything revert path. Pre-existing 004X/005X dirs from earlier builds do not carry the marker so this build will not delete them automatically; they need a one-time manual cleanup. After that, every new overlay dir CDUMM creates gets the marker and the next Apply tidies it up.",
        ],
    },
    {
        "version": "3.3.7",
        "date": "2026-05-19",
        "notes": [
            "<b>HAWT and other external 0036+ patchers now actually survive a CDUMM Apply.</b> mrkillerhomerxD GitHub #83 retested v3.3.6 and reported HAWT's 0036 was still being deleted on apply, even though the v3.3.6 release added the externally-managed-dir protection (commit 3b783aa). Two changes: first, the protection check widens from 'exactly 0.pamt exists' to 'any .pamt or .paz file in the dir', which catches setups where the external tool numbers its files differently or where the .pamt lands a moment after the .paz. Second, INFO-level logging now fires at every decision branch of the orphan-cleanup loop (which dirs were scanned, what enabled_dirs / protected_external_dirs contained, what files were found in each candidate dir, which branch fired the rmtree vs keep). On the next bundle from a HAWT hit, the log will pinpoint exactly which decision was made so we can iterate again if anything is still slipping through. On OSError when listing the dir, the loop now defaults to keeping the dir rather than nuking it. Same hardening applied to the Fix Everything revert path.",
            "<b>In-app updater no longer wedges the GUI at 'Not Responding' after the v3.3.x download completes.</b> jscouron and ZapZockt GitHub #108 both reported v3.3.5 to v3.3.6 updates hanging forever at 100%. No updater code changed between v3.3.5 and v3.3.6, so the cause was environmental, but the mitigation makes the GUI immune to any subprocess weirdness in the post-download reveal step. The Explorer reveal now runs through <code>QTimer.singleShot(50, ...)</code> so the StateToolTip close and the InfoBar success toast paint first, on the main event loop, before any subprocess.Popen runs. The Popen itself spawns explorer.exe with <code>DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP</code> plus <code>stdin/stdout/stderr=DEVNULL</code> and <code>close_fds=True</code>, so explorer cannot share any handles with CDUMM, which means antivirus / shell extensions that hold the explorer subprocess open can no longer stall CDUMM's event loop. The user always sees the download-complete toast even if the file-manager reveal hits a snag. INFO log lines were also added at each post-download stage so any future hang report makes the failing stage obvious.",
            "<b>DMM Field JSON v3.1 documents (format_minor: 1) are now first-class in CDUMM, alongside the pre-existing targets[] support.</b> RichmondS1337 GitHub #125 reported that Refinement Cost Reforged (Nexus 1342) would not import because the mod author marked it as a DMM-exclusive format. Investigation against NattKh's open MPL-2.0 spec (CrimsonGameMods/FIELD_JSON_V3_1_SPEC.md) confirmed v3.1 is the same wire format CDUMM already accepted via the plural targets[] path that landed in v3.2.13. Three hardening changes make the dialect explicit and safe: the parser logs at INFO level when it sees format_minor >= 1 so bundles show which dialect a mod used, the intent validator now partitions intents that use v3.2-reserved ops (list_set / list_append / list_remove / list_merge) into 'skipped' with a clear 'reserved for Field JSON v3.2' reason so the mod author sees the gap instead of having the intent silently drop through to the set-only writer, and a new test fixture (dmm_v3_1_multi_target.json) plus 10 dialect tests guard the end-to-end path so a future refactor cannot regress this.",
            "<b>Mount-time apply now logs the v2 index state and the change-shape sample for entry-anchored Format 3 mods.</b> pitonpp GitHub #105 retested v3.3.6 on macOS with two Format 3 mods (Buffed Axiom Bracelet, Better Unique Gears) and showed the writer reporting it had applied 156 intents but mount-time immediately reporting 0 changes landed. The aggregator handoff between the whole-table writer and the byte-apply step is breaking on macOS. Diagnostic logging added: when the v2 entry-name index is built from the companion .pabgh, mount-time logs the named-offset count and the entry-anchored-change count so a mismatch shows up. When the companion .pabgh is missing entirely, a WARNING line names the lookup target and the count of changes that cannot resolve without it. Just before _apply_byte_patches runs, the first three changes' shape is logged (entry / rel_offset / offset / original / patched truncated to 24 hex chars), so a writer that emits the wrong shape on macOS surfaces immediately. Pure observability, no behaviour change. The actual macOS fix lands once the next bundle returns.",
        ],
    },
    {
        "version": "3.3.6",
        "date": "2026-05-18",
        "notes": [
            "<b>Launch Game button can now be configured to keep the manager window visible instead of hiding to tray.</b> d3dsh0t GitHub #102 reported that the launch button minimised CDUMM to the taskbar every time and they wanted to keep it visible while playing. The hide-to-tray behaviour shipped in v3.3.5 to stop CDUMM contending with the game for GPU. New toggle at Settings, Game, 'Hide window when launching the game' (default on, preserving existing behaviour) lets each user pick. <code>_hide_for_game_launch</code> reads <code>hide_on_game_launch</code> from the config table and returns early when set to false. Setting persists across restarts.",
            "<b>Externally-managed mod directories (HAWT, third-party patchers writing to 0036+) survive a CDUMM Apply.</b> mrkillerhomerxD GitHub #83 reported the game crashing at boot after running CDUMM Apply on top of an existing HAWT patch. Root cause: CDUMM's orphan-cleanup pass at Phase 4 of Apply was nuking HAWT's 0036 directory because the dir is not in the CDUMM vanilla snapshot and not registered against any CDUMM mod row. With HAWT's directory removed, the PAPGT rebuild downstream had no entry for the files HAWT was patching and the game refused to boot. Orphan cleanup now skips any 0036+ directory that has a live 0.pamt file (unambiguous signal that some other tool owns this slot) and also honours a new <code>protected_external_dirs</code> config value (comma-separated NNNN names) for advanced users who need to whitelist a dir without a 0.pamt yet. Same protection added to the Fix Everything revert path so the manual revert button stops nuking HAWT too.",
            "<b>Picking a preset at import time now actually sticks. The cog no longer reopens with every preset checkbox ticked.</b> Zowbaid GitHub #92 reported that for mods like More Inventory that ship multiple in-JSON presets, picking one at the import dialog applied the right bytes, but reopening the cog later showed all preset checkboxes ticked and forced a re-pick. Root cause: when the user picked a single preset, the TogglePickerDialog correctly filtered the JSON, but the single-select fallthrough at fluent_window line 4000 overwrote <code>path</code> back to the ORIGINAL JSON file on disk. The worker then re-read the original (still has every preset's patches) and stored that as the mod's source. The cog later read the unfiltered source and showed all presets ticked. Fix writes the filtered subset to a temp dir keeping the original file name (so the activity-log drop name stays clean) and feeds the temp path to the worker. The imported mod's stored source now matches what the user picked at the dialog.",
            "<b>Nexus SSO login now works on macOS builds.</b> The websocket-client package (imported as <code>websocket</code>) was missing from <code>cdumm-macos.spec</code>'s hidden-imports block. The Windows spec has had it since v3.3.4 (commit 219b012, hhkbble GitHub #113) but the macOS spec was never updated to match. Without these explicit imports, PyInstaller's static analyser cannot see the lazy <code>import websocket</code> inside <code>cdumm.engine.nexus_sso</code> and skips the package entirely. macOS users hitting SSO got the same 'The websocket-client Python package is required' error that Windows users saw before v3.3.4. Mirrored the Windows hidden-imports block (<code>websocket</code>, <code>websocket._app</code>, <code>websocket._core</code>, <code>websocket._exceptions</code>, <code>websocket._handshake</code>, <code>websocket._http</code>, <code>websocket._socket</code>, <code>websocket._url</code>, <code>websocket._utils</code>) into the macOS spec.",
            "<b>Zipped .addon64 ReShade addon mods now import correctly through import_from_zip, not just through the 7z / rar paths.</b> OneBluePumpkin GitHub #120 dropped Crimson Weather 0.6.0 (Nexus 632), a zip containing CrimsonWeather.addon64 plus CrimsonWeather.ini plus an unrelated second .ini, and still got the 'no recognised content' rejection on v3.3.5 even after the v3.3.5 .addon64 support landed. Root cause: v3.3.5's commit 2a1fc37 extended the _stage_asi_files helper that import_from_7z and import_from_rar call, but import_from_zip has an inline staging block that does the same job for zip drops and that inline block was not updated to include .addon64. So zipped .addon64 mods fell through unstaged, the bare-loader soft-success branch never saw the staged files, and the user got the generic rejection. The inline block now stages .addon64 alongside .asi and matches companion .ini files against either suffix's stem. Zipped Crimson Weather and any other zipped ReShade addon imports cleanly from this build onward.",
            "<b>Dropping a bare malformed .json file now reports the exact line and column of the syntax error instead of 'Unsupported file format: .json'.</b> lupo1190 GitHub #136 dropped the Double Resource Buff Effect Field JSON v2 (Nexus 2276) .json directly, not the zip, and got the unsupported-format error. The matching zip-drop fix shipped on master in 5857010 surfaces line / column for that file shape, but the bare-.json route through worker_process did not have the same probe. Every detector (detect_json_patch, is_natt_format_3) internally calls json.load() and treats JSONDecodeError as 'not my format', so a malformed JSON falls through to the dispatch with no format match and the worker emits the generic unsupported error. The worker now tries json.load directly when it has fallen through with a .json suffix, captures JSONDecodeError's lineno / colno / msg, and surfaces those in the error toast so the mod author can fix the file.",
            "<b>Newly imported PAZ / CB / loose-file mods that have not been applied yet no longer get silently deleted from the mod list on CDUMM relaunch.</b> xenoi60 GitHub #132 reported that mod 906 (Genitals 2 Trimmed Medium Nipples Pink Bikini Tan, a CB-style mod) kept disappearing from his mod list after every CDUMM session unless he applied it first. Activity log pinned the culprit: the startup zombie-mod cleanup removed the row with the log line 'Removed zombie mod (0 deltas, disabled)' because the import produced 0 deltas (the CB handler detected the mod's 1 file in directory 0032 but the byte diff was empty so no mod_deltas rows got written). The cleanup predicate was 'disabled + no json_source + no deltas' which incorrectly classified legitimate imports that simply produced 0 deltas as failed imports. Now the cleanup also requires that the mod's archived source folder under sources/N/ does not exist. Mods that imported successfully into sources/ but produced 0 deltas (CB byte-zero edge case, PAZ-replacement mods awaiting Apply, etc.) are preserved across restarts so the user can apply / reimport them. The CB import producing 0 deltas in the first place is a separate bug being investigated.",
            "<b>Importing a JSON-only mod whose .json file is malformed now reports the exact line and column of the syntax error instead of the generic 'no recognised format' rejection.</b> The Double Resource Buff Effect Field JSON v2 (Nexus 2276) shipped with missing commas between intent objects in the targets array. Every Format 3 and Format 1 / 2 detector internally calls json.load(), which raised JSONDecodeError and returned None, so the import fell through to the generic unrecognised-format error and the mod author had no way to tell that their JSON was malformed rather than their format unsupported. When the drop is JSON-only (no PAZ, no DDS, no Crimson Browser manifest, no script) and every .json fails to parse, the new branch runs json.load on each, captures the parse error with line / column / message, and surfaces those directly so the mod author or user can run the file through a JSON validator and fix it. Falls back to the original 'unrecognised format' message when some JSONs parse fine (e.g. mixed-content archives where the unrecognised piece is something other than malformed JSON).",
            "<b>Bug-report panel now shows your current snapshot timestamp instead of a stale one from hours or days ago.</b> BloodGozilla GitHub #127 noticed that the bug report he generated right after a Rescan Game Files still showed the snapshot Created timestamp from before his rescan. Root cause: SQLite in WAL mode with the default deferred isolation level holds an open read transaction on the GUI's connection until a non-SELECT closes it. The snapshot itself is written by SnapshotManager on a different worker-thread connection, so the GUI's lingering read transaction blocked it from seeing the worker's COMMIT until the next app restart. The bug-report panel now calls commit() on the GUI connection before reading the snapshot table so the very next SELECT sees the fresh data. Pure UI / reporting fix, no apply-pipeline impact.",
            "<b>Format 3 mods that target a bare basename (e.g. iteminfo.pabgb) no longer collide with legacy mods that target the same file via its full path (gamedata/iteminfo.pabgb), so a mod mix that has both kinds now actually applies both kinds.</b> BloodGozilla GitHub #121 sent a worker log showing two mount-time overlay entries for iteminfo, one keyed under the bare name (the Format 3 whole-table writer's output) and one under the full path (legacy mod patches). Both resolved to the same physical PAZ entry, but the synth aggregator kept them in separate buckets, so process_json_patches_for_overlay produced two overlay entries with the same destination path inside the overlay PAZ. The PAMT lookup at game launch only returned one of them, silently dropping the other mod's changes. The aggregator now normalises bare-basename keys to their canonical full path before mount-time runs, so Format 3 and legacy contributors for the same target merge into one overlay entry and both sets of changes land in game. Affects any user running a mix of Format 3 mods (cooltime, enchant_data_list, etc.) alongside classic offset-based JSON mods on iteminfo.pabgb or skill.pabgb.",
            "<b>Mount-time JSON overlay path now logs which early-exit branch dropped each patch group.</b> pitonpp GitHub #105 retested v3.3.5 on macOS and confirmed via file modification time that the iteminfo.pabgb on disk did not change even though the Format 3 dispatcher reported 5.4MB of bytes applied. Traced the failure to <code>process_json_patches_for_overlay</code> returning zero overlay entries, but the function's early-exit branches were silent (debug level or no log at all) so the bundle did not reveal which branch fired. The function now logs an entry summary at INFO level (how many patch groups it received, which game_file went through which early-exit, and how many overlay entries it returned). The next macOS bundle from pitonpp will pinpoint the exact failure branch in one line of log. No behavioural change otherwise.",
        ],
    },
    {
        "version": "3.3.5",
        "date": "2026-05-14",
        "notes": [
            "<b>Variant rows in the cog side panel wrap long labels and show the full text on hover.</b> Inosakiii GitHub #112 hit a panel state where mutex variant labels formatted as <code>SourceFile_Name -> DestFile_Name</code> got truncated and they did not realise the panel had a drag handle to widen it. Two fixes: the variant title QLabel now uses a Preferred / MinimumExpanding size policy with heightForWidth set so the wrapped text grows the row instead of getting clipped, and the label has a setToolTip with the full original text so hovering reveals the whole string even if the panel is still narrow. Both are pure UI changes, no apply pipeline impact.",
            "<b>ReShade addon (.addon64) files now import + install into bin64 alongside ASI plugins.</b> OneBluePumpkin GitHub #120 reported that Crimson Weather (Nexus 632) and its .addon64 ReShade module could not be imported by CDUMM, the archive contained only a .addon64 file with no PAZ patches or JSON intents, so the import pipeline rejected it as 'no recognised content'. The staging pipeline now treats .addon64 the same way it treats .asi: extracts the file from the archive, stages it into the per-import _asi_staging subdir, and copies it into bin64 at install time. The AsiManager scan also lists .addon64 entries as a new 'addon64' kind so the UI can distinguish them from .asi plugins later. Bare-loader archives (only .addon64, or only .asi, no other game content) now succeed as a soft-success with an info banner instead of the previous red 'doesn't look like a CDUMM-supported mod' error. Companion .ini lookup, enable / disable, and the existing sidecar manifest uninstall pipeline all still apply for .asi only; ReShade addons currently install and uninstall but do not have a per-addon disable toggle (enable / disable lands when a user asks for it).",
            "<b>New 'Show changed game files' entry in the mod card right-click menu.</b> OneBluePumpkin GitHub #118 asked for a way to confirm exactly what a mod is going to touch before they enable it. CDUMM already tracks the per-mod file list internally (the <code>mod_deltas</code> table for PAZ byte deltas, plus <code>patches[].game_file</code> for Format 1 / 2 JSON mods, plus <code>parse_format3_mod_targets</code> for Format 3), it just had not been surfaced in the UI. New <code>ModManager.list_mod_game_files()</code> unions all three sources and the context menu entry pops a small scrollable dialog with the resulting list. Loose-file mods (ASI, ReShade addon, presets) still show as empty for now since those are not in the same tracking pipeline yet.",
            "<b>Per-mod apply summary now labels Format 3 mods honestly instead of reporting 0 changes for every Format 3 entry.</b> pitonpp GitHub #105 spent extra back-and-forth diagnosing what looked like every Format 3 mod failing because the per-mod summary line in the bundle showed <code>change(s) -> []</code> regardless of whether the mod actually applied. Root cause: <code>aggregate_json_mods_into_synthetic_patches</code> only walked the legacy <code>patches[]</code> array, which Format 3 mods do not ship, so every Format 3 mod was recorded with <code>change_count=0</code> and an empty targets list. The aggregator now detects <code>format: 3</code>, calls <code>parse_format3_mod_targets</code> to pull the real target file list and intent count, and stamps an <code>is_format3</code> flag on the summary row. The apply log then renders Format 3 mods as <code>N Format 3 intent(s) -> [...targets] (applied via Format 3 pipeline, see Format 3 apply summary)</code> so the count is read as intents the mod ships, not bytes written through the legacy path. The real apply outcome is still the Format 3 apply summary INFO line further down the bundle.",
            "<b>Format 3 apply path now logs the whole-table-writer queue depth per target.</b> pitonpp GitHub #105 reported on macOS that Buffed Axiom Bracelet (iteminfo Format 3 intent on Daeil_Band, key 1001129, field enchant_data_list) produced zero byte changes silently with no whole-table-writer log line for iteminfo in the bundle. The fix for the identical scenario hhkbble hit on Windows is in v3.3.4, so something in the macOS path is dropping the intent before it reaches the writer. Two new INFO log lines added in <code>format3_apply.py</code>: one when a mod's supported intents are batched into the whole-table queue (with mod id and queue depth), and one when the dispatch loop encounters an empty queue for a known whole-table target. The next macOS bundle that reproduces the same symptom will pinpoint whether the intent reaches the batch or never gets there. No behavioural change otherwise.",
            "<b>Launching the game now truly hides CDUMM to the system tray instead of just minimising it.</b> DankKnight250 GitHub #117 reported that launching Crimson Desert through CDUMM dropped frames from 60+ to 10-30 while launching directly through Steam stayed at 60+. Killing CDUMM3.exe from Task Manager mid-game restored the frame rate, which pinned the cause to CDUMM continuing to consume GPU while the game ran. The old <code>showMinimized()</code> call left the window in DWM's compositor and qfluentwidgets kept painting for the Alt-Tab thumbnail and acrylic effects even though nothing was on screen. The new behaviour creates a system tray icon on startup and calls <code>hide()</code> on launch, which removes the window from the compositor entirely. Double-click the tray icon or right-click and pick Show CDUMM to bring it back. If the platform does not provide a system tray (some Linux sessions, headless environments), the launch path falls back to <code>showMinimized()</code> so the window does not vanish without a way to restore it.",
        ],
    },
    {
        "version": "3.3.4",
        "date": "2026-05-12",
        "notes": [
            "<b>Launch Game now succeeds when steam_appid.txt or your appmanifest contains stray non-digit characters.</b> zvitko-hue GitHub #88 spent days with the launcher silently failing on a Steam install where everything else looked fine. The diagnostic-log split shipped in v3.3.3 finally revealed the underlying Windows exception: <code>ValueError: startfile: embedded null character in filepath</code>. Root cause traced from there: <code>get_steam_app_id</code> read either <code>steam_appid.txt</code> or the <code>appmanifest_*.acf</code> filename, applied only <code>.strip()</code>, and returned the result. <code>.strip()</code> removes surrounding whitespace but NOT embedded NUL bytes, BOM markers, or interleaved characters from a UTF-16 / mixed-encoding file. Franci's file had a NUL byte in it, the resulting app id was <code>3321460\\x00</code>, the URI built from it was <code>steam://rungameid/3321460\\x00</code>, and Windows refused it. A new <code>_sanitise_app_id</code> helper now filters the read string to digits only before returning it. Steam app ids are always purely numeric, so this strict filter is safe; malformed files fall back to the known-good Crimson Desert app id instead of poisoning the URI.",
            "<b>Login with Nexus (SSO) works again in the frozen Windows build.</b> hhkbble GitHub #113 reported the in-app SSO login throwing <i>The 'websocket-client' Python package is required for Login with Nexus</i>. The Nexus SSO flow imports <code>websocket</code> inside a try/except block on demand. PyInstaller's static analyser only sees unconditional top-level imports, so the package was being skipped at bundle time even though it is listed in the project's runtime requirements. The Windows build now declares <code>websocket</code> and its submodules as hidden imports in <code>cdumm.spec</code>, so the package ships with the frozen exe and the SSO handshake completes normally. Personal API key login was never affected and remains a supported alternative.",
            "<b>The in-app update banner no longer hangs or crashes CDUMM when the download reaches 100%.</b> Three reporters within 24 hours (#90 MalodedNX, #108 jscouron, #109 Dragoon853) reported CDUMM either freezing on Not Responding or hard-crashing the moment the update download finished. Read the code: the post-download callback ran three Qt operations back-to-back (StateToolTip teardown, InfoBar success, file-manager reveal), and only the first two were wrapped in try / except. The third one (spawning <code>explorer.exe /select,&lt;path&gt;</code>) can fail for many real-world reasons including transient COM failures, antivirus interception, and missing app associations; any unhandled exception propagated up and froze the GUI thread. Each call is now independently try-wrapped, and the StateToolTip gets an explicit close after setState so it does not linger at 100% on qfluentwidgets builds where setState alone leaves it on screen.",
        ],
    },
    {
        "version": "3.3.3",
        "date": "2026-05-12",
        "notes": [
            "<b>The first-run wizard no longer closes CDUMM silently after you click OK on a valid game folder.</b> Two reporters (zvitko-hue GitHub #104 and GoGOD7 GitHub #106) moved their Steam install out of Program Files, restarted CDUMM, picked the new game directory in the setup dialog, watched it accept the path with green Valid Crimson Desert installation found, clicked OK, and CDUMM closed silently with No game directory selected in the log. Root cause traced locally: the dialog tore down its self-managed temp parent (the backing widget used when no real parent exists) from inside its close handler, but the qfluentwidgets MaskDialogBase close handler runs an asynchronous 100ms fade-out animation and only sets the real modal result when the animation's finished signal fires. Destroying the temp parent mid-animation implicitly hid the dialog (a child of temp_parent), which cancelled the running animation, prevented the finished signal, and left the modal result unset. The modal returned Rejected=0 regardless of what the user clicked. Cleanup now happens AFTER the modal call returns rather than inside the close handler, so the modal result is locked in before any parent teardown.",
            "<b>Apply no longer hard-fails when an old mod row carries an absolute file_path in the database.</b> Some prior CDUMM import code paths wrote the full absolute path (e.g. <code>E:\\\\SteamLibrary\\\\steamapps\\\\common\\\\Crimson Desert\\\\0009\\\\6.paz</code>) into <code>mod_deltas.file_path</code> instead of the relative form (e.g. <code>0009/6.paz</code>). Phase 3 of Apply (Revert disabled mods) then handed those absolute strings to the staging boundary, which had a guard that hard-raised ValueError and killed the whole apply. OneManErmey GitHub #103 was permanently stuck on this. The guard now normalises absolute paths that are under your game directory into the expected relative form and continues with a warning instead, while still raising for genuinely-broken paths outside your game directory. Existing buggy DB rows from older imports now apply cleanly without forcing a re-import.",
            "<b>Format 3 mods that target a bare filename like iteminfo.pabgb now resolve to the correct gamedata file.</b> Crimson Desert ships two files with the same basename iteminfo.pabgb: <code>gamedata/iteminfo.pabgb</code> in 0008/0.paz (the item table everyone wants) and <code>ui/iteminfo.pabgb</code> in 0072/0.paz (a UI variant). CDUMMs PAMT index for bare-basename lookups walked the directories in ascending order but used a naive overwrite, so 0072s UI version clobbered 0008s gamedata version. A mod author who wrote <code>target: \"iteminfo.pabgb\"</code> without the gamedata/ prefix had their intents land on the wrong file and produced the misleading vanilla bytes unavailable warning even on a healthy install. paloroycevincent-sketch GitHub #99 hit this against Combat Gods Plate Gloves mod 2353. The index now uses setdefault so the lowest-numbered PAZ directory wins, which for iteminfo.pabgb is 0008 = gamedata. On-disk cache version bumped to invalidate any existing buggy caches on first launch.",
            "<b>Format 3 cooltime / unk_post_cooltime intents on iteminfo now actually apply.</b> The iteminfo native writer round-trips three primitive fields (<code>cooltime</code>, <code>unk_post_cooltime_a</code>, <code>unk_post_cooltime_b</code>) byte-perfectly against all 6235 vanilla records, but the Format 3 validator's schema-walker reachability check rejected them upstream because a preceding variable-length field has no walker descriptor. The intents never got to the writer that knows how to land them, so apply produced 0 byte changes with a misleading no field_schema entry warning. The validator now early-accepts those three fields on iteminfo so they flow through to the writer.",
            "<b>The Update pill on configurable variant mods now clears immediately after a successful update import, instead of staying red for up to 30 minutes.</b> When you updated a configurable (multi-variant JSON) mod through the picker, CDUMM persisted the new Nexus IDs to the row but left the in-memory updates cache untouched. The pill renderer reads from that cache, so the red Click To Update pill stayed visible until the next 30-minute Nexus poll. The single-import path had this fix already; the variant path was missing it. Mirrored the same logic into <code>_store_nexus_metadata_on_row</code> so the pill flips green right after the update lands. Same robustness pass added to the single-import path: if your dropped file does not have a Nexus-style filename, the pill clear now falls back to the row's stored nexus_mod_id instead of requiring a filename parse.",
            "<b>Select all checkbox now actually selects cards for batch right-click operations.</b> Zowbaid on GitHub #92 reported the obvious confusion: he clicked the Select all checkbox above the mods list, right-clicked a card expecting the batch context menu (Enable N, Disable N, Reimport N, Uninstall N), and instead got the single-mod menu. The checkbox was only flipping each cards Enable / Disable state without setting the is_selected flag the batch right-click menu reads. Now it does both in one pass, matching what users expect from any list UI.",
            "<b>Dropping multiple loose .json mods together now prompts the preset picker on the ones that have meaningful internal choices.</b> The batch-import path used to send loose .json files straight to the worker with no picker, even when one of those JSONs shipped multiple mutex-offset radios (e.g. Unlimited Dragon Flying mod 356s five Ride Duration variants at one byte offset). All variants got applied silently and the cog later showed the all-enabled state. Multi-drop pre-scan now peeks into each loose JSONs content and defers any file with a real mutex / preset-group choice to single-import so the picker fires. Plain offset patches (the common case of dropping 50 unrelated JSON mods at once) still batch without prompts because the detector returns no choice for those.",
            "<b>Two diagnostic-only improvements that make future failure reports easier to triage.</b> First, the launcher's <code>open_path: unexpected error</code> log line used to wrap on long URIs when bundles came in via email reply, dropping the exception type and message off the end. The line is now split into two short lines so the exception type survives any reasonable wrap (zvitko-hue GitHub #88). Second, the wizards No game directory selected exit warning now prints both the dialog return code and the game_directory property verbatim, so future regressions can be diagnosed from a single bundle line instead of needing a local repro pass (GitHub #104 and #106).",
        ],
    },
    {
        "version": "3.3.2",
        "date": "2026-05-11",
        "notes": [
            "<b>The Launch Game button no longer pretends the game started when Steam never actually got the request.</b> CDUMM hands the launch off to Steam via a <code>steam://rungameid/</code> URI so the DRM and overlay attach the normal way. If that hand-off failed for any reason (Steam client not running, the URI handler refusing the call, Steam offline), the previous code silently fell through to spawning the bare game exe. Crimson Desert is Themida plus Denuvo protected, so the bare exe spawns and gets killed within a fraction of a second. The <code>subprocess.Popen</code> call did not raise though, so CDUMM still showed a green Game launched toast and minimized itself to the taskbar while the game never actually appeared. Steam and Xbox installs now bail with a clear Could not reach Steam, make sure the Steam client is running message instead of the silent fake-success. Non-storefront installs keep the bare-exe fallback because they have no DRM bootstrap to bypass. zvitko-hue on GitHub #88 and d3dsh0t on GitHub #91 both hit this exact path; their bug-report logs contained <code>open_path: unexpected error opening steam://rungameid/3321460</code> right at the click moment, which proved the silent fallback was firing.",
        ],
    },
    {
        "version": "3.3.1",
        "date": "2026-05-10",
        "notes": [
            "<b>Hotfix: companion .asi plugins bundled with variant-pack mods now actually land in bin64.</b> The v3.2.16 variant-pack picker (Character Creator and similar layouts) collected sibling .asi files from the extracted archive into a pending list so they could be installed alongside whichever body type the user picked. The post-import handler then deleted the archive's pre-extract temp directory at the very top of its work, before reaching the ASI install loop further down. By the time the loop tried to copy <code>CharacterCreatorHead.asi</code> into <code>bin64\\\\</code>, the staged path no longer existed on disk and every <code>p.exists()</code> check returned false, so the .asi was silently skipped. The post-import banner read \"imported\" with no plugin count, the ASI Mods tab stayed empty, and the in-game features that depended on the plugin never worked. Cleanup of the pre-extract directory is now deferred to AFTER the ASI install loop runs, so the staged plugins survive long enough to be copied. Caught and patched by Democles85 (PR #86).",
            "<b>Format 3 mods that target <code>enchant_data_list</code> on iteminfo now report a clear skip reason instead of silently saying \"0 byte changes\".</b> v3.2.16 added an additive-write branch that accepted intents adding a list field to a record that didn't already carry it (e.g. adding enchants to an item with no enchants in vanilla). The branch reached the parsed-record dict but the native parser's serializer walks a fixed schema list that does not include <code>enchant_data_list</code> (the live binary's EnchantData layout has not been reverse-engineered). The new key was silently dropped on serialise, the resulting bytes equalled vanilla, and the apply pipeline reported \"0 byte changes\" with no useful explanation. The writer now skips <code>enchant_data_list</code> intents up front with a log line that names the field and explains it is not currently writeable, so the user understands the failure mode instead of guessing. Real EnchantData support is on the queue and will lift this restriction when the schema entry plus paired read/write round-trip lands. UnLuckyLust on GitHub #79 reported v3.2.16 still produced \"0 byte changes\" against a buff-adding mod targeting Axiom Bracelet.",
        ],
    },
    {
        "version": "3.3.0",
        "date": "2026-05-10",
        "notes": [
            "<b>The crewny23 ALL Weapons and Armor Fully Usable mod (Nexus 1543) now imports the armor portion when you drop the extracted folder or the 7z/rar variant.</b> v3.2.15's fix only patched the zip-drop path; folder drops and 7z/rar archives still skipped the sibling raw-file PAMT lookup, so users got weapons but no armor. Three Nexus reporters (goodygoosey, IIIF0RERUNNER, niyaruza) hit this on v3.2.15. Both remaining branches now run the same sibling pass that the zip path got, so all three drop shapes import the JSON byte-patch and the loose-file iteminfo.pabgb together as one mod.",
            "<b>A Crimson Desert crash mid-run no longer wipes your CDUMM mod list, theme, and snapshot record on the next launch.</b> unqltango on Nexus reported that after the game crashed, CDUMM came up in 'almost new state' with every PAZ mod gone, the snapshot prompt back, and dark mode reset. The bootstrap was using a 200 KB size threshold to decide whether the live cdumm.db was 'fresh', but a real install with a handful of mods sits below that line, so a torn or 0-byte file got silently overwritten or handed to SQLite which treats 0 bytes as a brand-new database. The bootstrap now checks for actual user data via SQLite instead of file size, writes a rolling cdumm.db.bak1 / cdumm.db.bak2 next to the live DB on every startup using SQLite's online .backup() API (so a write in flight is never captured mid-transaction), and recovers from the sibling backup when the live file is missing, zero, corrupt, or empty.",
            "<b>The Conflicts dialog's load-order panel no longer says one thing and does the opposite.</b> The hint read 'Higher rows win' but the sort put the highest priority NUMBER at the top, while the engine treats the lowest priority number as the winner. So row 1 of the panel was actually the LOSER. scottykyzer on Nexus walked through three mods at priorities 3, 2, 0 and reported 'all of this is backward'. They were right. The list now sorts so the engine winner sits at the top, the hint reads 'The mod at the top wins when two of these touch the same byte', and the move-up / move-down arrows say 'this mod wins more conflicts' / 'other mods win more conflicts'. The numeric priority is still shown next to each row for users who want to see the underlying value.",
            "<b>The Apply Completed with Warnings banner stops mashing two unrelated things into one broken sentence.</b> The cross-layer base case (a mod's PAZ becomes the base for JSON stacking) and the live-PAZ self-heal case (vanilla missing, hash-verified live used as fallback) used to share one warning template, and the cross-layer call site passed a complete sentence that the template prepended 'Vanilla backup missing for' onto. Result: 'Vanilla backup missing for cross-layer base ...'. Each path now emits its own clean sentence. scottykyzer reported the broken phrasing on Nexus.",
            "<b>The mod options side panel got Select All and Deselect All buttons, plus a visible resize handle.</b> Mods like Simple BackPack Visual Swap ship dozens of independent toggles; the side panel made the user click each one. A Select-All / Deselect-All bar now sits above the patch list whenever there are five or more independent toggles, and indices that are part of a mutex preset family (Ride Duration radios) are excluded so a Select-All cannot break the mutex pick. The resize handle on the right edge was a 4 pixel transparent strip that nobody could find; it is now 8 pixels wide with a faint vertical hairline that brightens on hover. scottykyzer and Bekwit reported both.",
            "<b>The 'new version available' banner now downloads CDUMM3.exe directly instead of dropping you on the GitHub releases page.</b> scottykyzer reported confusion picking the right file from the GitHub list ('Why are there so many files? What is a .dmg?'). The banner button now grabs the right asset for your platform, shows a progress indicator, and on success opens Explorer or Finder with the file selected so you can drag it into place. A secondary 'Release notes' link still points at the GitHub page for users who want them. Network failure falls back to opening the release page.",
            "<b>CDUMM stops scanning all 26 drive letters at launch.</b> The Steam-install detection probed A through Z, and on Windows a probe against a disconnected or stale network drive letter blocks for around 30 seconds each. A user with a couple of stale mounts could hang the splash screen for minutes. The launch path now asks Windows for the list of mounted local drives via GetLogicalDrives and only probes those. spike1234 + studoo12 reported the no-launch symptom after moving Steam out of Program Files; this is a defensive fix targeting the most likely cause. If launch still fails for you, please grab cdumm.log and crash-pre-qt.log from %LOCALAPPDATA%\\\\cdumm\\\\ and we can see exactly where it stops.",
            "<b>Drag-drop crashes now leave an actionable trace in cdumm.log.</b> RubyR47 reported a crash whenever they drag a mod into a folder, but their bug report captured an unrelated splash crash, not the drag-drop one. The four drag-drop entry points in the mod-card layout now wrap their bodies with try/except that logs the full stack trace at ERROR before re-raising, so the next time the crash happens the trace lands in the log file ready to ship in a bug report.",
        ],
    },
    {
        "version": "3.2.16",
        "date": "2026-05-10",
        "notes": [
            "<b>Variant packs that wrap multiple body-type folders under one mod.json now show a picker at import.</b> Some authors ship a mod with a top-level mod.json plus several sibling subfolders, each holding its own NNNN/0.paz archive (Character Creator on Nexus puts HumanFemale, HumanMale, GoblinFemale, GoblinMale, OrcFemale, OrcMale next to one mod.json and one shared FemaleAnimations.json). CDUMM only saw the wrapper before and silently picked one of the body types alphabetically, so the user could not actually choose. The variant picker now fires for these layouts the same way it does for any other multi-variant pack, the picked body type imports as a Character Creator card, and the FemaleAnimations.json sibling lands as its own separate mod card alongside it. The cog on the Character Creator card opens the side panel with a radio row for the six body types so you can swap to a different body type later without re-dropping the zip. Thanks to Democles85 (GitHub #81).",
            "<b>The configuration panel surfaces the same preset choice at import time, not only after the fact.</b> Mods that ship multiple labelled changes at the same byte offset (Zowbaid's Unlimited Dragon Flying packs five Ride Duration variants at one offset alongside Cooldown, HP Regen, and Stamina toggles) used to import with all options in some default state. You had to open the cog and click Configure options to actually pick a Ride Duration. Now the patch-level picker fires at drop time, you choose Ride Duration up front, and the always-on toggles stay independent so picking a Ride Duration radio does not unselect Cooldown or HP Regen.",
            "<b>Format 3 iteminfo intents that add a list field to a record without one in vanilla now apply.</b> A common pattern is a mod that adds enchant_data_list to an item that has no enchants in vanilla. The writer was looking up the field in the parsed record dict, finding nothing because the record has no enchant_data_list key in the first place, and skipping the intent with a misleading log line. The writer now treats any of its known list field names (enchant_data_list, equip_passive_skill_list, item_tag_list, the sealable family, transmutation_material_*, and others) as additive when the record does not already carry them. Thanks to hhkbble (GitHub #79) for the Oh_My_Thief.field.json minimal repro on Axiom Bracelet.",
        ],
    },
    {
        "version": "3.2.15",
        "date": "2026-05-09",
        "notes": [
            "<b>Mods that ship a JSON byte-patch alongside loose-file replacements at the game's true folder layout now import as one mod, not half a mod.</b> Some authors bundle a JSON byte-patch and a folder of <code>.pabgb</code>/<code>.pabgh</code> replacements at the engine's internal path inside one zip (e.g. crewny23's mod 1543 ships <code>Kliff_Damiane_Runtimepackages.json</code> driving weapons / animations alongside <code>UniEquip - 1.05.01 Update/files/gamedata/binary__/.../iteminfo.pabgb</code> driving armor equipping). CDUMM picked up the JSON byte-patch and exited, silently dropping the loose files, so users got weapons but no armor. The import flow now does a follow-up PAMT lookup on the same drop after the JSON branch lands and adds the resolved loose files as additional deltas under the same mod row. Thanks to goodygoosey and IIIF0RERUNNER on Nexus.",
            "<b>Loose mod-file detection picks up the game's XML-family extensions, not just .xml.</b> Crimson Desert ships several XML-family extensions in vanilla data: <code>.xml</code>, <code>.app_xml</code>, <code>.pac_xml</code>, <code>.prefabdata_xml</code>. The basename-replacement detector only knew about <code>.xml</code>, so a mod author dropping a loose <code>.app_xml</code> file at the top level of their mod folder got silently ignored even though that file was a real game replacement target. Detector now iterates all four extensions. Thanks to Threelite on Nexus.",
        ],
    },
    {
        "version": "3.2.14",
        "date": "2026-05-09",
        "notes": [
            "<b>Hotfix: Format 3 iteminfo mods with nested-path intents now actually import on v3.2.13's writer.</b> The v3.2.11 release added an iteminfo nested-path whitelist to the validator's nested-write check, intending to let <code>prefab_data_list[N].x</code>, <code>drop_default_data.x</code>, and <code>gimmick_visual_prefab_data_list[N].x</code> through to the apply-time path-walker. The whitelist did suppress the \"nested writes not implemented\" rejection, but the validator then continued to a flat field_specs lookup that doesn't know about dotted paths and rejected with a misleading \"no field_schema entry, author needs to add one\" message instead. The validator now mirrors the existing buffinfo nested-path early-accept for iteminfo, so these intents reach the writer's path-walker the same way buff_data_list[N] paths already do. Bug reported on Nexus 2026-05-09 by helmysaini, niyaruza, and cajae against kliff_Wears_Damiane_Armor_Update_1.05.01.json on v3.2.13.",
        ],
    },
    {
        "version": "3.2.13",
        "date": "2026-05-09",
        "notes": [
            "<b>JSON patch mods stop failing with \"Target game file(s) not found\" when the vanilla snapshot is incomplete.</b> The PAMT index used a single shared disk cache (<code>.pamt_index.cache</code>) for both the live game directory and the vanilla snapshot. Whichever path was indexed first wrote that cache file; subsequent lookups against the other path loaded the stale entries off disk and returned PAZ paths that pointed at the wrong tree. For Democles85's Character Creator import (GitHub #81), the cache had been built from <code>vanilla/</code>, so the import code asked for <code>gamedata/characterinfo.pabgb</code> against the live game directory but got back an entry whose <code>paz_file</code> pointed at <code>CDMods/vanilla/0008/0.paz</code>. That paz wasn't in the snapshot, the extract failed, and the import bailed out with the misleading \"target not found\" error even though the file is right there in the live install. The cache filename is now scoped per directory: <code>.pamt_index_vanilla.cache</code> for the snapshot and <code>.pamt_index_game_&lt;hash&gt;.cache</code> for the live game, so they can never overwrite each other. Two different game installs sharing one CDMods root also stay separate. Old <code>.pamt_index.cache</code> files are left in place as harmless leftovers — they are never read again.",
            "<b>Loose-file mods that ship raw replacement files at the game's true folder layout now import without a manifest.</b> Mod authors who ship a .pac mesh or a .pabgb table at the engine's actual inner path (e.g. <code>character/model/.../cd_phm_02_sword_0042.pac</code> or <code>gamedata/binary__/client/bin/skill.pabgb</code>) and skip the <code>mod.json</code> wrapper now drop in cleanly. Previously CDUMM only knew about packaged PAZ-archive layouts and folder-with-manifest layouts, so these manifest-less inner-path mods got rejected as \"not a CDUMM-supported mod\" even though every file the user dropped corresponded to a real game entry. CDUMM now does a final PAMT lookup pass for any unmatched files and routes the resolved hits through the same delta engine the JSON byte-patch path uses. Confirmed against Aeserion Dragonslayer Greatsword V3 (1 match) and Healthbar Always On (2 matches) on a real game install.",
            "<b>Huge mods (think 50,000-file audio packs and full-voice translations) no longer get killed mid-import by the stall watchdog.</b> The five-minute timeout that landed in v3.2.8 was tight enough that a real-world Crimson Desert audio mod could legitimately spend longer than that inside a single zip-extract or PAMT-scan stage and get hard-killed before it could emit another progress event. The watchdog still fires for genuinely hung subprocesses but the threshold is now thirty minutes, which is enough headroom for the largest mods seen on Nexus while still freeing the user from a wedged worker in a reasonable window. Thanks to Ny4tsuru and srimk for the report and the v3.2.7-as-workaround diagnosis.",
            "<b>Format 3 mods that target multiple game files in one file no longer get silently dropped at import.</b> The detector that decides whether a JSON file is a Format 3 mod only knew about the original singular shape with one <code>target</code> string and a top-level <code>intents</code> list. The newer plural shape, which lets a single file declare multiple <code>targets</code> (each with its own intents), failed detection and slipped past the Format 3 branch into the generic \"no recognized format\" path. CDUMM's downstream parser already handled the plural shape correctly, so this was just a missing case in the front-door check. Thanks to jhs9354 on Nexus.",
            "<b>The \"your game is in Program Files\" warning stops mis-firing when steamapps is a junction.</b> Some users symlink Steam's <code>steamapps</code> folder out of <code>C:\\Program Files (x86)\\Steam\\</code> into a user-writable location like <code>Documents\\steamapps</code>. The data lives outside Program Files, so the Windows restricted-writes warning shouldn't apply, but CDUMM was matching on the path text and tripping the warning anyway. The check now resolves junctions and symlinks first, so it asks where the data actually sits on disk. Real Program-Files installs still get the warning. Thanks to DemonBigj781 (GitHub #69).",
            "<b>The Apply Completed with Warnings banner now reads in plain English.</b> The two warning paragraphs that fired when CDUMM had to skip conflicting size-changing or full-replace mods used to talk in developer-internal vocabulary (delta, byte-merge, mid-token, raw byte counts, Kept: / Size-changing mods: labels). Now they read as normal sentences: name the mods that could not be applied, name the one that won, tell the user to move the desired mod higher in the mod list, and put the affected file in a parenthetical at the end. Same shape both branches use, same shape the overlay-merge branch already uses.",
            "<b>Preset radios in the configuration panel can no longer be clipped off the right edge.</b> When a Format 3 mod ships many preset variants (mod 1103 has twelve percent presets, for example) and the panel is at its narrow end, the row of radio buttons wraps to a second line instead of being chopped off where the panel ends. Short preset lists still sit on a single line. Thanks to wootwoots on Nexus.",
            "<b>Format 3 iteminfo cooltime mods actually take effect in game.</b> v3.2.12 shipped a defensive guard that refused cooltime / unk_post_cooltime_a / unk_post_cooltime_b intents on records where the parser was misaligned (preventing the crash but leaving the cooltime values stuck at vanilla). v3.2.13 fixes the parser layout itself: the trailing 13-byte block (i64 + u32 + u8) that the pre-fix parser misattributed to <code>sharpness_data.p_prefix</code> on PW shape actually belongs to <code>default_sub_item</code> when its <code>type_id &lt; 14</code> (the populated form). With the corrected schema, <code>cooltime</code>, <code>unk_post_cooltime_a</code>, and <code>unk_post_cooltime_b</code> read at the right on-disk byte offsets across all 6235 vanilla records (verified byte-perfect round-trip), and Format 3 intents on these fields land where mod authors target them. Confirmed against hhkbble's My_ItemBuffs_Mod on item 1001250 (thief gloves) — the modded cooltime bytes are now byte-identical to a known-good standalone packaging of the same content. The defensive guard from v3.2.12 is removed.",
        ],
    },
    {
        "version": "3.2.12",
        "date": "2026-05-08",
        "notes": [
            "<b>Hotfix: Format 3 iteminfo intents on cooltime / unk_post_cooltime_a / unk_post_cooltime_b no longer crash the game on launch.</b> Bug confirmed against hhkbble's My_ItemBuffs_Mod targeting item 1001250 (thief gloves cooldown). The native iteminfo parser's reported byte offsets for cooltime, unk_post_cooltime_a, and unk_post_cooltime_b are 13 bytes earlier on-disk than where mod authors actually target those fields. The parser is byte-roundtrip consistent within itself (an upstream variable-length field consumes fewer bytes than reality, balancing out), but a Format 3 intent on these fields would write at the parser's claimed offset, which is 13 bytes too early on disk. The bytes that get overwritten belong to other game data the engine validates on load, and the engine crashes during initial scan. As a defensive hotfix, the writer now refuses these specific cooltime-family intents on records detected as misaligned (opaque prefab_data_list, OR non-zero unk_post_cooltime_a/b values, both reliable markers of the misalignment), with a clear log line naming which intent was dropped. Other intents on the same mod (max_stack_count, enchant_data_list, etc.) still apply. The full parser layout fix is on the queue for a subsequent build; this hotfix prevents the crash.",
        ],
    },
    {
        "version": "3.2.11",
        "date": "2026-05-08",
        "notes": [
            "<b>Hotfix: Format 3 iteminfo mods with nested-field paths now actually apply.</b> v3.2.10's release notes claimed nested PrefabData paths were handled by the new native parser. The parser does round-trip those paths byte-perfect on read+write, but the writer's <code>_resolve_field_name</code> only accepted FLAT field names and the validator rejected any field with a dot in it. So mods using <code>prefab_data_list[N].tribe_gender_list</code> (gmVIP233's Marni armor, niyaruza's kliff_Wears_Damiane_Armor) and <code>drop_default_data.add_socket_material_item_list</code> / <code>drop_default_data.use_socket</code> (floozo's cloak) imported as 'none of N intents can be applied' even on v3.2.10. Apologies for the confusion in the prior changelog. The writer now ships a path-walker that resolves dotted/indexed paths to the assignment target inside the parsed item dict, the validator allows these paths through, and the apply path force-batches them into the iteminfo writer the same way list-of-dict intents are batched.",
        ],
    },
    {
        "version": "3.2.10",
        "date": "2026-05-08",
        "notes": [
            "<b>Format 3 primitive mods on skill.pabgb apply correctly. Thanks to voiddoiv for the contribution.</b> Mods that target a primitive field on skill.pabgb (mission effects, attack-stamina drains, etc.) used to be silently dropped at validation because skill.pabgb has no CDUMM PABGB record schema. The validator and apply path now consult <code>field_schema/skill.json</code> in the no-schema branch, so any tid + value_offset + type entry there resolves the write position and emits a v2 change. Voiddoiv reverse-engineered the pattern in their own patched build and shared it on Nexus 2026-05-08; CDUMM ships their starter entry for <code>mission_eff_farming_i</code> and the loader picks up any community additions to the file automatically. Authors can PR more skill primitives.",
            "<b>Conflicts tree no longer resets every time anything refreshes the view.</b> Previously each rebuild called <code>removeRows</code> + <code>expandAll</code>, which wiped the user's expansion state, scroll position, and selection. The tree visibly snapped back to the top with all groups reset every time you toggled a mod, clicked Apply, or a background scan finished. The tree now captures expansion state by stable identity (mod-pair tuple + child file-path), restores it after the rebuild, and only auto-expands on first population. Scroll and current selection survive too. Same path also fixed a latent bug where the empty-conflicts branch returned without re-enabling updates, freezing the tree forever if no conflicts ever populated.",
            "<b>Multi-mod XML/CSS/HTML byte-merge no longer truncates size-changing mods to vanilla length.</b> The byte-merge fallback in apply_engine called <code>merge_compiled_mod_files</code> which always emits a buffer the same length as vanilla and silently drops bytes past that length. When one of the contributing mods grew the file (added new XML elements, attributes, or rules), those bytes were truncated mid-token, producing malformed XML that the engine accepted at parse but rendered unusable. Bug confirmed 2026-05-08 against Faster Interactions All RAW (Nexus 146): the mod adds 789 bytes to <code>ui/inputmap_common.xml</code>; stacked with Better Radial Menus + No Intro on the same file, byte-merge truncated those bytes, the resulting inputmap loaded but no input action dispatched, the user could not even ALT+F4 out of the game. CDUMM now mirrors the same size-change guard used in the overlay-merge path: when ANY contributor changes the file size, fall back to the priority-winning mod's full body and surface a warning naming the size-changing mod(s). To use a different mod's version, raise its priority above the kept one.",
            "<b>Game no longer crashes on launch when two mods both ship a full-replace bsdiff for the same .paz file.</b> CDUMM was applying every full-replace bsdiff sequentially when more than one targeted the same archive. Each bsdiff is computed against the vanilla base, so feeding the second one a non-vanilla input (the first mod's output) produced a corrupted paz: bsdiff control bytes addressed offsets that didn't reconcile, the result was truncated, PAMT entries pointed past the end of the file, and the engine crashed during initial archive scan. CDUMM now picks only the priority-winning full-replace, applies it once, and surfaces a clear warning naming the skipped mod(s). Bug confirmed 2026-05-08 against Enhanced Internal Graphics V2.8 (Nexus 651, BekFromKrkw) + Vaxis Water Physics Overhaul Mod (Nexus 2376) both full-replacing 0003/0.paz: the staged paz was 756,563 bytes but the merged PAMT expected 816,735, and every renderpass entry past the truncation point failed LZ4 decompression. To use the skipped mod's version of a contested .paz instead, raise its priority above the other.",
            "<b>Imported XML mods no longer crash the game on launch.</b> Earlier builds rewrote every imported XML to add a UTF-8 BOM, strip the <code>&lt;?xml ...?&gt;</code> declaration, and force CRLF line endings, on the premise that the game's parser required all three. That premise was wrong: vanilla Crimson Desert XMLs are inconsistent — some files have a BOM, some do not, some use mixed line endings. Forcing every modded XML into one uniform shape corrupted files whose vanilla didn't match. Confirmed against Enhanced Internal Graphics V2.8 (Nexus 651, BekFromKrkw): the mod ships <code>largescaleplacementinfo.xml</code> with no BOM and mixed line endings (matching vanilla), CDUMM's rewrite added a BOM, and the engine's parser rejected the result so the game crashed before the title screen. Other mod managers ship the author's bytes verbatim and the same mod loads. CDUMM now reads the vanilla XML for each imported entry and matches only its BOM presence and declaration presence, leaving the mod author's line endings alone. <b>If you previously imported a non-loading XML mod under an older build, re-import it after updating to pick up the corrected bytes.</b>",
            "<b>Format 3 raw-record replacement intents (<code>_buff_data_raw</code> style) supported.</b> Some skill.pabgb mods ship their changes as a literal byte search-and-replace: the intent declares both <code>old</code> (the vanilla bytes the mod expects) and <code>new</code> (the modded bytes it wants in their place), and the apply path searches the entry's payload for the old bytes and rewrites them. Used for whole-record buff data overrides where the mod author already exported the binary instead of decomposing the field. Skips with a clear log line when the old bytes don't match (game version drift), match at multiple positions (ambiguous, refuses to guess), or differ in length from new (would shift trailing bytes and corrupt subsequent fields). voiddoiv contribution 2026-05-08.",
            "<b>Iteminfo Format 3 mods (buff, enchant, item-stack, drop, prefab, sealable, transmutation, etc.) apply correctly on the post-2026-04-29 Crimson Desert patch.</b> Pearl Abyss shipped a game update that added 10 bytes per iteminfo record and changed several nested struct shapes (PrefabData tribe layout, sharpness data discriminator, lantern equip block, pattern description list, post-cooltime fields). The previous parser misaligned and either crashed mid-parse or silently produced 0 byte changes. CDUMM now ships a clean-room native Python parser that walks all 6236 iteminfo records byte-perfect (verified by parse + serialize round-trip identity) and handles every nested struct variant the new layout introduced. Originally reported by UnLuckyLust on GitHub #62 (enchant_data_list crash with 'CArray count exceeds remaining bytes'); also fixes gmVIP233's Cliff-armor tribe override and joaomafer's Axiom + stack-mod composition reported on Nexus 2026-05-06.",
            "<b>Lantern items (equip_type 0x97C2FAE8) parse correctly.</b> The post-patch binary inserts a 12-byte block (3 u32 hashes) between material_match_info and item_desc on items declared as lanterns. Without the conditional branch, the parser overran the record on every lantern and bailed at item_desc2 with an IndexError. The native parser now reads the extra block conditionally on equip_type and round-trips it byte-identical.",
            "<b>End-to-end Format 3 apply test added.</b> The new test/test_iteminfo_native_apply_e2e.py walks the full intent-to-bytes-to-reparse path against the live extracted iteminfo: primitive intent, list-of-dict intent, mixed batch on one item, and unknown-key skip. Catches regressions before they hit users.",
            "<b>Post-Apply 0-bytes-changed warning text updated.</b> The diagnostic for Format 3 mods that produce no changes used to suggest the vendored writer 'failed to load' as a possible cause, which was misleading after the parser swap (the native parser is always available). Now lists the two real causes: missing item/skill keys in this game version, or set-to-current-value no-op intents.",
        ],
    },
    {
        "version": "3.2.9",
        "date": "2026-05-05",
        "notes": [
            "<b>New yellow SKIPPED badge on the mod card.</b> When the most recent Apply could not land all of a mod's patches because the bytes on disk did not match what the mod expected (usually a game patch shifted the file), the card shows a yellow pill with the count and a tooltip listing every dropped patch with its game file and reason. Right-click the mod and pick 'Reimport from source' to regenerate patches against the new game bytes; the badge clears the moment the reimport row commits, before you even rerun Apply.",
            "<b>All-or-nothing per mod on Apply.</b> Earlier builds applied whatever patches matched and silently dropped the rest, leaving multi-patch mods (max stamina at offset A plus drain rate at offset B plus regen rate at offset C) in a half-baked state worse than fully off. CDUMM now drops every patch from any mod with even one byte mismatch, so a mod is either fully in-game or fully out, never partially applied.",
            "<b>Active status pill hides when a mod is in the SKIPPED state.</b> Showing green Active alongside yellow SKIPPED gave contradictory signals. SKIPPED now owns the status surface so it is unambiguous that the mod is not effectively active.",
            "<b>Post-Apply Verification 'PAMT hash mismatch' for groups 0009 and 0015 after a game update is fixed.</b> The PAPGT rebuild trusted hash values cached in its base for any PAMT file at or above 2 MB, so when a Crimson Desert patch rewrote those big PAMTs the rebuilt PAPGT shipped the old hashes and verification correctly flagged the inconsistency. CDUMM now always rehashes from live disk regardless of size. Reported by michael2k and timelesscjing on Nexus 2026-05-03 after game patch 1.05.",
            "<b>Reimport from source clears the SKIPPED badge immediately</b> instead of carrying stale entries from before the reimport. The badge tooltip directs users at exactly that action, so the badge persisting after the reimport made the whole flow look broken.",
            "<b>Format 3 mods now contribute to the SKIPPED badge.</b> The Format 3 expansion path emitted changes without source-mod attribution, so partial-apply failures on Format 3 mods produced no badge at all. Both per-mod and whole-table dispatches now tag changes with the originating mod and target file so the badge fires and the tooltip names the asset.",
            "<b>Tooltip on the SKIPPED badge now names the entry and the game file together.</b> Multi-target mods (one mod patching items.pabgb and skill.pabgb) used to render skip lines named only by entry label, no way to tell which asset each line referred to.",
            "<b>Format 3 buffinfo mods now apply.</b> Mods exported from external Format 3 tools that target buffinfo.pabgb (entry-name + intent format) used to silently produce 0 byte changes because the in-tree PABGB schema for buffinfo declared <code>_isBlocked</code> as 15 bytes when it is 1 byte, and the schema walker landed at the wrong offset on every patch. CDUMM now routes buffinfo intents through a clean-room parser that decodes the actual on-disk layout: 28 of 39 buff_data variant tag sizes derived from vanilla, 21 of those with full body field offsets so paths like <code>buff_data_list[0].data.variant.body.f01</code> resolve correctly. norva2's Double Resource Buff Effect mod (Nexus 2276, 4185 intents) goes from 0 percent applying to 100 percent applying. Anyone who installed a buffinfo Format 3 mod on prior versions should re-extract vanilla after this update because the prior schema was overwriting unrelated bytes.",
            "<b>Click To Update on a Format 3 mod no longer creates a duplicate card.</b> The existing-mod-id was correctly threaded from the GUI through the worker subprocess, but two import dispatchers (zip and folder paths) dropped the parameter when forwarding to the Format 3 importer, which then INSERTed a fresh row instead of UPDATEing the original. Result: original card stayed at the old version and a duplicate card appeared with the new version. Both call sites now forward the parameter; a regression guard scans the importer module for any future caller that drops it. Reported by Faisal on the 3.2.9 build update test 2026-05-05.",
            "<b>Format 3 multi-target dialect supported.</b> Newer Format 3 exports declare several .pabgb targets in a single file via <code>targets: [{file, intents}]</code> instead of the singular <code>target</code> + top-level <code>intents</code> shape. CDUMM accepts both shapes now, with one mod row covering every target the file declares.",
            "<b>Format 3 'op' key is optional.</b> The newer skill .field.json files omit <code>op</code> because <code>set</code> is implicit. Imports were failing with 'intent #0 is missing required key op'. CDUMM now defaults to <code>set</code> when the key is absent. Reported by deadriver35 on GitHub #66.",
            "<b>Format 3 mods targeting iteminfo no longer crash with 'CArray count exceeds remaining bytes' when applied on top of other iteminfo mods.</b> The vanilla extractor was falling back to live game files without checking whether they had been modded, and feeding modded bytes to the iteminfo writer produced garbage offsets that crashed mid-parse. The extractor now hash-verifies live files against the snapshot before treating them as vanilla, and refuses to feed modded bytes downstream. Reported by UnLuckyLust on GitHub #62 with the parse error in the log.",
            "<b>'Vanilla backup missing for X' warning no longer fires forever after Settings &rarr; Fix Everything.</b> Fix Everything clears backups, and the post-apply 'using hash-verified live copy' self-heal trusted the live bytes but never wrote a backup, so the next apply tripped the same warning. The self-heal path now lazily creates the backup the first time it succeeds, so subsequent applies find it directly. Reported by mit999sif on GitHub #68 with v3.2.8.x reproducing the loop.",
            "<b>Revert to Vanilla no longer freezes for minutes around 90 percent on installs with many archives.</b> The verify-and-restore loop after the main revert was reading every vanilla PAZ and the matching live PAZ for a bytes-equal compare with no progress updates between 90 and 91 percent. On a typical install with 36 numbered dirs that was several gigabytes of disk reads while the bar appeared frozen. CDUMM now emits a per-dir 'Verifying NN/MM' status message and uses a SHA-256 stream comparison for files over 5 MB which is faster than the bytes-equal compare. A single locked file no longer aborts the whole revert either; transient I/O on one archive logs and skips. Reported by jscrump1278 on GitHub #71.",
            "<b>Xbox installs at custom paths are detected.</b> The launcher's Xbox detection only checked for the standard install-root tokens (XboxGames, WindowsApps, ModifiableWindowsApps). A user who moved the install to a custom drive (e.g. F:\\Games\\Crimson Desert\\Content\\packages\\) hit the fallback exe-launch path which on Xbox installs is a stub that needs the shell:AppsFolder URI to start the game. CDUMM now also detects via the universal Microsoft publisher-hash suffix and the canonical Content/packages layout token, so custom-path Xbox installs launch through the right URI. Reported by JofeMofe on GitHub #74.",
            "<b>Three texture mods touching the same file no longer hang the loading screen.</b> A change in 3.2.8 enabled byte-level merging for non-pabgb entries to fix a sequencer-merge bug, but the new code path also fired on DDS textures and produced corrupt Frankenstein files the GPU rejected. Byte-merge is now whitelist-gated to formats where partial-byte-edits are meaningful (pabgb, pabgh, pac_xml, paseq, paac, css, html). Textures, audio, images and unknown formats fall back to last-wins (priority order). Reported by mrkillerhomer on Nexus 2026-05-03 with the v3.2.7 vs v3.2.8 regression on three full-body replacer mods.",
            "<b>Barber Unlocked and similar OG_ XML mods apply correctly.</b> The OG_ XML import path was writing the raw XML bytes to .entr files without the standard ENTRY_MAGIC and metadata framing that the apply-time loader requires. Apply found the file, hit 'corrupt entry delta' and silently no-opped the mod. Re-import didn't help because the same buggy path overwrote the file with the same broken framing. The encryption flag was also being hardcoded to false, so an entry that was originally encrypted in the PAZ ended up as plaintext after pack-back and the game refused to decrypt it. Reported by Torie1985, cremlins and Robhood19 on Nexus 2026-05-03.",
            "<b>Worker process crashes during Apply with 'OSError [Errno 22] Invalid argument' fixed.</b> The worker's stdout-write helper was raising on EINVAL or EPIPE without a fallback, and the outer error handler then called the same helper to report the error upward, which raised the same exception and propagated unhandled. The helper now catches OSError and TypeError on the JSON encode itself, falls back to stderr when stdout is broken, and silently drops messages only when both pipes are unusable. The worker now never crashes inside the error-reporting boundary. Reported by zellmann21b on Nexus 2026-05-03.",
            "<b>Mod Config panel option labels render fully on long file names and non-Latin scripts.</b> The fixed 520px panel width was clipping label text on the CC - Female Armor Expansion mod (long filenames as option names) and on Korean / Japanese / Chinese option names that render visually wider per character than English at the same font size. Bumped to 640px. Reported by Malowded and AsteiosSaber on Nexus 2026-05-05.",
        ],
    },
    {
        "version": "3.2.8.2",
        "date": "2026-05-03",
        "notes": [
            "<b>Apply / uninstall errors that previously failed with a confusing <code>[WinError 2] '&lt;path&gt;' -&gt; '&lt;path&gt;'</code> (same path on both sides) now produce a clear actionable error.</b> The transactional file IO layer rejects absolute paths up-front instead of letting them collapse staged and target paths to the same string inside Python's shutil.move. The caller stack frames are also logged so the next bug report tells us exactly which call site is constructing absolute paths. Reported by tbyk101 / GitHub #65 on uninstall flow.",
        ],
    },
    {
        "version": "3.2.8.1",
        "date": "2026-05-03",
        "notes": [
            "<b>Mod re-import via 'Click To Update' actually updates the version stamp now.</b> The variant-mod re-import path was rewriting the merged.json content on disk but never updating <code>mods.version</code>, so the red 'Click To Update' pill stayed red even after a successful download + re-import. Reported by Faisal on NPC Trust Gain v1.04 -> v1.05 update 2026-05-03.",
            "<b>Re-import now invalidates the apply fingerprint.</b> The apply-skip fast path hashes <code>json_source</code> path (not contents) plus <code>mod_deltas</code>, so a re-import that overwrote the merged.json in place produced an identical hash and the next Apply silently fast-pathed 'Already up to date'. Without this fix, even after the version bump, you'd have to Revert + Apply to actually land the new mod content. Centralized via <code>invalidate_apply_fingerprint(game_dir)</code> called from both the variant in-process re-import path and the regular worker post-import path.",
            "<b>'Apply failed' errors for missing PAPGT now show the path</b> instead of '(unknown path)'. The PapgtManager raise was using the 1-arg <code>FileNotFoundError(message)</code> form which leaves <code>.filename</code> as None; the apply error handler then fell back to the placeholder. Fixed by switching to the 3-arg <code>FileNotFoundError(errno, msg, path)</code> form. Reported by tbyk101 / GitHub #65 on uninstall.",
            "<b>Revert to Vanilla no longer fails with 'no backup found' on files that are already vanilla on disk.</b> When the vanilla backup is missing (e.g. large PAZ skipped by the lazy-backup logic, or a newly-vanilla path after a game patch added a new PAZ group), RevertWorker now falls back to the live game file IF its hash matches the snapshot. Same hash-verified-live mechanism the Apply path already used. Reported by Doleun / GitHub #67 after game patch 1.05.01 added group 0042.",
        ],
    },
    {
        "version": "3.2.8",
        "date": "2026-05-03",
        "notes": [
            "<b>Apply now finishes for very large mods like P3rdpc V3.5 (130MB / 97k deltas) instead of stalling 3 minutes and getting killed by the watchdog at 0010/0.paz.</b> The overlay dedup phase was re-parsing the PAMT from disk on every entry-group lookup, an O(n) cost per call across hundreds of groups. CDUMM now caches parsed PAMTs per-apply across the three call sites that needed it. Game patch 1.05.00 increased 0010/0.paz entry count enough to push the un-cached path past the 180s watchdog. Reported by Loe-Aner / GitHub #61 and torukMakto12 on Nexus.",
            "<b>The post-apply 'PAMT hash mismatch' warning for dirs 0009 / 0015 after Apply is fixed.</b> Three stage_file call sites for is_new / FULL_COPY / compose paths wrote PAMT bytes to staging but did not update the modified_pamts dict that PapgtManager.rebuild reads. Result: PAPGT held the stale pre-apply hash while disk got the new bytes, post-apply verification flagged the mismatch on every apply that involved a PAMT-shipping mod. Now all stage sites flow through one helper that keeps both in sync. Reported by michael2k and timelesscjing on Nexus 2026-05-03.",
            "<b>Two mods that ship the same brand-new numbered directory (e.g. 0036/0.paz) now coexist instead of one wiping the other.</b> Standalone-mod detection skipped dirs whose vanilla counterpart didn't exist, leaving both mods at the same path so the second-applied archive overwrote the first. Truly-new dirs are now treated as standalone and remapped to unique slots (0036, 0037, 0038...). The dir assignment also now queries the DB so cross-process imports without an Apply between them don't collide. Reported by DoRoon / GitHub #59 (SwapButcherWithBarber + Character Creator Female) and Doleun on Nexus.",
            "<b>Load order priority changes between two mods now take effect on the very next Apply instead of requiring a full Revert + Apply cycle.</b> The apply fingerprint hash that gates the 'Already up to date — skip' fast-path was missing four load-bearing fields: priority, mod_config.custom_values, conflict_mode, and force_inplace. Drag-reordering mods, editing inline custom values, or flipping override mode all silently slipped past the fast-path and the next Apply did nothing. Reported by DoRoon as part of GitHub #59 and DerBambusbjoern on Nexus.",
            "<b>Two mods on the same non-pabgb entry now byte-merge instead of last-wins.</b> The merge engine had a 3-tier ladder (semantic merge / byte merge / last-wins) but the second tier was unreachable for entries that aren't known pabgb tables (sequencer .paseq, NPC interaction defs, etc.) because of an early continue that bypassed the byte-merge fallback. Now non-pabgb entries fall through to byte-merge, and AestheticAdvocate's Character Underwear + Nude Damiane / DoRoon's SwapButcher cases that JMM merged but CDUMM dropped should now coexist.",
            "<b>'Apply failed' errors for missing files now show the path.</b> A bare '[WinError 2] The system cannot find the file specified' was useless for diagnosis. The top-level handler now extracts e.filename from FileNotFoundError so the user sees 'Apply failed: file not found: C:\\\\Game\\\\0010\\\\0.paz' instead. Reported by Jyoungy13 on Nexus.",
            "<b>Mods with corrupt entry deltas no longer apply silently and produce zero in-game effect.</b> When load_entry_delta fails (truncated file, missing ENTR magic, decompression error), apply caught the exception with a logger-only warning and silently moved on, so the user saw 'Apply complete' with no errors and nothing changed in-game. CDUMM now surfaces the failure as an InfoBar warning naming the mod and asking the user to re-import. Reported by Torie1985 on Nexus (Barber Unlocked).",
            "<b>Importing large voice / texture mods on systems where C:/ is near full but the game drive has space now works.</b> Extraction was using Python's default tempfile location (%TEMP% on C:/) and failing with WinError 112 when the uncompressed mod didn't fit. CDUMM now stages extraction under game_dir/CDMods/_import_staging/ on the same drive that holds the game install. Falls back to system temp if the game drive can't be written. Reported by unqltango on Nexus (Kliff Female Voice).",
            "<b>New CLI subcommand: <code>cdumm launch-game</code>.</b> Applies enabled mods, then launches Crimson Desert (Steam URI / Xbox shell URI / direct exe) on success, exits non-zero without launching if Apply errors. Designed for handheld setups (Steam Deck, ROG Ally) where users register CDUMM as a non-Steam launcher and want one Play button. Requested by AwkwardOrpheus / GitHub #63.",
            "<b>Startup logs now include breadcrumbs around the heavy initialization steps</b> (schema load, fingerprint backfill, window construction). Schema-load failures previously logged at debug-only and never surfaced in user logs; now they log at warning. This is a diagnostic improvement so future launch-hang reports include actionable info — gabagoolboi47 and Pr0nt's 'crashes immediately' reports had no logs to dig into.",
            "<b>Format 3 vanilla extraction errors now log the underlying cause</b> instead of a generic 'could not extract vanilla bytes — file may not exist'. The bare except in <code>_get_vanilla_entry_content</code> swallowed the real LZ4 / encryption / I/O failure, leaving users with a misleading suggestion to run Steam Verify on a file that's already there. Now you'll see 'Vanilla extraction failed for iteminfo.pabgb in 0009/0.paz: <real error>' in the log so we can fix the actual cause. Surfaced by UnLuckyLust / GitHub #62 (still partial — needs a follow-up release after we see the real exception in user logs).",
            "<b>Format 3 mods that change a primitive field on iteminfo (item stack count, durability, item flags, etc.) now actually take effect in-game.</b> The Format 3 expansion was emitting per-mod byte offsets relative to the record start, but the apply pipeline anchors offsets at the position AFTER each item's name string. The two coordinate systems differed by 8 + name_length bytes per record, so primitive Format 3 intents were silently writing to the wrong byte position on every record. The verification check then caught the mismatch and skipped the patch, leaving the mod with zero effect. Bug from Faisal's Can It Stack JSON V3 test on 2026-05-01 (1812 of 1827 patches reported \"byte mismatch\"); latent since v3.2.3 when Format 3 primitive support shipped. ZirconX1, Lichtnocht, jscrump1278's earlier \"applies cleanly but doesn't work in-game\" reports likely trace back to this.",
            "<b>RAR and 7z mod archives that ship Format 3 / OG_ XML / plain XML drop content now import.</b> The shared RAR/7z helper (`_import_from_extracted`) was missing the format detectors that import_from_zip already had, so the same JSON dropped as a ZIP imported fine while the same JSON dropped as a RAR errored with \"no recognized mod format\". Bug from RockNBeard's Standard Gamepad Layout test (Nexus mod 1489) and Lovexvirus007's Can It Stack JSON V3 (Nexus mod 2180), both 2026-05-01.",
            "<b>RAR and 7z mod archives that mix .asi plugins with PAZ data now install both halves.</b> The ZIP path stages ASI plugins to a persistent dir before format detection so the GUI handler can copy them into bin64/, but the RAR/7z path had no such staging. Mixed RAR/7z mods silently dropped the ASI half. Now the RAR/7z wrappers run the same staging as the ZIP wrapper.",
            "<b>The \"X mods were dropped during apply\" warning now names real mod names instead of the placeholders \"byte_merge\" or \"semantic_merge\".</b> When two mods conflict on the same entry and CDUMM merges them via the byte-level or semantic-level fallback, the merged delta was being tagged with a synthetic mod_name that then leaked into the size-merge fallback warning at apply time. The v3.2.7 fix that named dropped mods correctly was being undone by this layer. Now the merged delta carries a composed name like \"Mod A + Mod B\" (with a +N more tail for big merges) so the conflict warning stays informative.",
            "<b>Variant packs (multiple Format 3 JSONs in one archive) dropped as RAR/7z now show the same \"drop on the main window to pick a variant\" message that ZIP imports get.</b> Before, RAR/7z drops with multiple Format 3 JSONs fell through to the generic \"no recognized format\" error.",
            "<b>iteminfo and skill Format 3 writers now log clear warnings when an intent gets dropped.</b> Earlier: silent debug-level skips for unsupported ops (only `set` is supported), unknown record keys, and unknown field names. Now: warning-level log lines that name the intent, plus a per-change skip summary in the change label so the apply summary shows \"3 intents applied, 5 skipped: 2 unknown key, 3 unknown field\". Also surfaces a warning when zero intents apply at all, instead of silently producing no change.",
            "<b>DropSet entries with tagged-extras (friendship talk, abyss-gear pet friendship, etc.) now apply correctly through the Format 3 drops writer.</b> Records like <i>DropSet_Friendly_Talk</i> have a tagged-extras trailer in the binary layout (`unk4=7` plus a 28-byte friendship data block, or `unk4=10` plus a u32, or `unk4=13` plus a u8). The drops writer's intent-to-ItemDrop conversion was defaulting `unk4` to 0 and the trailing block to None, so applying a `field=drops, op=set` intent on those records stripped the trailer, made the record the wrong byte length, and shifted every subsequent record's bytes. In-game effect: NPC friendship gain went to zero (not even vanilla) instead of the modded multiplier. Now the writer falls back to the template record's `unk4` and trailing block when the JSON intent doesn't specify them, AND the serializer now raises a clear error at apply time if a tagged-trailer field is missing (caught at the apply boundary so the mod skips gracefully instead of crashing the apply). Thanks to kori228 on GitHub.",
            "<b>Worker subprocess crashes are now surfaced to the user instead of showing a silent \"Import succeeded\" toast.</b> If the worker hits a segfault or a native extension OOMs, the GUI now detects QProcess.CrashExit and reports the failure with the path to the worker log. Imports also gain a stall watchdog (5 minutes with no progress kills the worker) so a hung 7z extraction or infinite-loop scan can no longer freeze the import indefinitely. closeEvent now kills any active worker QProcess before shutdown so workers don't outlive the GUI and collide with the next launch.",
            "<b>JSON byte-patch mods that ship a stale signature plus would-also-fail-absolute now restore the buffer cleanly.</b> When the signature-relative pass and the absolute-fallback pass both produced zero successful writes, the previous code returned without restoring the buffer to vanilla. The absolute pass can mutate bytes via fallback-offset / pattern-scan paths even when its overall return is `applied=0`, so the caller could write a corrupted overlay. Now we always restore on dual-fail. The aggregator also logs a warning when two mods ship different signatures for the same target file, which previously silently mis-applied the second mod's changes against the first's anchor.",
            "<b>Inline JSON value editing now applies correctly when the mod has both toggles AND editable values, even if a toggle is disabled.</b> v3.2.7 fixed the picker-side index alignment (toggles + editables now carry the original patch index). v3.2.8 closes the matching apply-side gap: custom values are now applied to the original-indexed change list BEFORE the disabled-patches filter, so a disabled toggle ahead of an editable no longer shifts the editable's value into the wrong slot.",
            "<b>SQLite robustness pass:</b> added `PRAGMA busy_timeout=5000` so worker / GUI write races wait up to 5 seconds instead of failing with \"database is locked\". Added a composite index on `mod_deltas(mod_id, file_path)` for the apply-time hot path. `activity_log` now caps at 5000 newest rows on each startup so it stops growing forever.",
        ],
    },
    {
        "version": "3.2.7",
        "date": "2026-04-30",
        "notes": [
            "<b>Gamepad / UI XML mods that ship as raw .xml files in a folder now import.</b> Some mod authors package XML replacements as plain files (e.g. <i>Standard Gamepad Layout/ui/inputmap_common.xml</i>) with a <i>modinfo.json</i>, no <code>OG_</code> prefix and no Crimson Browser manifest. Earlier versions rejected those with \"no recognised mod format\". CDUMM now scans for plain .xml files at vanilla basenames, looks each up in the game's PAMT, and routes the matches through the same full-file-replacement pipeline OG_ mods use. RockNBeard's <i>Standard Gamepad Layout</i> (Nexus mod 1489) is the test case. Thanks to RockNBeard on Nexus for the report.",
            "<b>The \"X mod(s) targeting Y were dropped\" warning now names the actual dropped mod instead of \"mod #0\".</b> The v3.2.6 fix that named which mod got dropped was working at the merge function but the overlay-routing path upstream lost the <i>mod_name</i> field before the entry reached the merge. Result: the warning template fell back to a placeholder that was useless for users trying to figure out which mod to re-prioritise. CDUMM now propagates <i>mod_name</i> (and <i>priority</i>) from the delta dict into the routed metadata so the warning shows real names like \"Active: 'aggregated JSON'. Dropped: 'My Loot Mod'\". Thanks to DerBambusbjoern on Nexus for the screenshot.",
            "<b>Mod cards no longer crash when a mod declares a target language or override mode.</b> The language badge (shown for mods with <i>target_language</i> in modinfo) and the override badge (shown for mods with <i>conflict_mode: override</i>) were both built with the wrong colour-dict keys, so the moment a mod with either field rendered, the card constructor raised <i>KeyError</i> and the entire mods list failed to draw. The bug was latent until the first language / override mod imported. Fixed both badges to use the standard pill-stylesheet keys.",
            "<b>Mixed ZIPs (.asi + PAZ in one archive) now actually install the .asi half.</b> The staging path used a temporary directory that auto-deleted before the GUI handler could copy the staged plugins, AND the ASI metadata was being thrown away when a later format detector reassigned the import-result object. Result: every mixed-ZIP import silently dropped its ASI plugins even though the toast claimed success. Staging now uses a per-import UUID subdir under deltas/, the per-import dir gets cleaned up after install, stale dirs from prior crashes are swept on app start, and the GUI handler copies into bin64/ from a path that still exists.",
            "<b>The .ini filter on mixed-ZIP staging no longer steals game-data .ini files.</b> The previous build moved every .ini file out of the extract tree and into ASI staging, so any mod that ships a configuration .ini inside a numbered PAZ folder lost it. Now only .ini files whose stem matches a sibling .asi (proper ASI companion config) are staged.",
            "<b>OG_ XML full-replacement mods now create a real mod row instead of an orphan delta file.</b> The v3.2.6 detector wrote the replacement bytes to disk but never inserted into the mods table or mod_deltas, so pure OG_ mods imported as \"no recognised mod format\" with the orphan .entr sitting in deltas/. CDUMM now creates a full mod row with author / version / game version stamp and registers each OG_ entry in mod_deltas, mirroring the pipeline used for JSON-source mods. Detection is also case-insensitive on the OG_ prefix (Linux-authored ZIPs) and rejects empty XML files instead of writing a 3-byte BOM-only delta.",
            "<b>OG_ XML re-import is now atomic.</b> When updating an existing OG_ mod, mid-loop write failures used to roll back the database but leave overwritten .entr files on disk, so the restored DB rows pointed at corrupted bytes. CDUMM now writes new deltas with a .entr.new suffix during the loop and atomically swaps them into place only after the database commit succeeds. Failed renames are surfaced via the result info banner so the user knows to re-import.",
            "<b>JSON mod inline value editing now stores edits at the correct patch index.</b> When a JSON mod's config panel mixed toggles and editable spinboxes (e.g. some changes were on/off, others let you adjust a number), the apply pipeline saved the spinbox values keyed by the wrong patch slot. Result: spinbox edits silently fell back to the mod author's defaults at apply time. The config panel now tags each emitted entry with its original patch index and the apply pipeline keys custom values by that index, not by emit order.",
            "<b>conflict_mode in modinfo.json is now case-insensitive.</b> A mod author who wrote <code>\"conflict_mode\": \"Override\"</code> (capitalised) was silently downgraded to normal because the validator did exact-string comparison. CDUMM now strips and lowercases the value before checking, and logs a warning when the supplied value doesn't normalise to a known mode.",
            "<b>target_language in modinfo.json is now normalised and length-capped.</b> Authors writing \"EN\" vs \"en\" used to bucket separately, and a long value like \"english\" overflowed the language badge. The value is now stripped, lowercased, and truncated to 12 characters (covers extended BCP47 tags like <i>zh-Hant-TW</i>).",
            "<b>fix_xml_format is now idempotent.</b> Running the BOM/CRLF fixup on an XML file that already had both a BOM and an &lt;?xml?&gt; declaration left the declaration intact (the declaration check ran before the BOM was stripped) and the game's parser then rejected the \"fixed\" file. The fixup now strips any leading BOM before checking for the declaration so two passes produce the same output as one.",
        ],
    },
    {
        "version": "3.2.6",
        "date": "2026-04-29",
        "notes": [
            "<b>v3 Format 3 mods that target large data tables (like \"No Cooldown for All Items\") now apply their working patches instead of dropping the whole file.</b> When part of a Format 3 mod no longer matches the current game (e.g. Pearl Abyss already zeroed some cooldowns the mod expected to change), CDUMM was correctly applying the working entries during import, but at apply time the mount-time guard was hardcoded to skip the entire <i>iteminfo.pabgb</i> file on any mismatch. Result: \"Apply Completed with Warnings\" with 80 of 201 patches surfaced and the other 121 verified patches silently dropped. The v3.2.3 <code>allow_partial_apply</code> opt-in only worked at import; the apply-time guard now honors it too. Mods that opt in get the verified changes through, the rest are skipped with a clear log line.",
            "<b>The Character Creator mod (and other multi-folder variant zips) now show distinguishable picker labels.</b> Mods like Character Creator v4.9 ship six JSONs all internally named \"Female Animations\" (or \"Male Animations\") under different race folders (HumanFemale, OrcFemale, GoblinFemale). The picker was rendering three identical rows because it only used the JSON's internal name field. Now CDUMM detects label collisions and appends the parent folder name in parentheses, so you see \"Female Animations (HumanFemale)\", \"Female Animations (OrcFemale)\", etc. Thanks to ZapZockt on GitHub.",
            "<b>Variant mods with shared filenames no longer overwrite each other on disk.</b> When two or more variants share a basename (e.g. several FemaleAnimations.json files under different parent folders), CDUMM was copying them all to the same destination so only the last file survived. Switching variants in the cog panel did nothing because every variant's metadata pointed at the same overwritten file. CDUMM now adds a parent-folder prefix to each on-disk filename so all variants survive and the cog can actually toggle between them.",
            "<b>Mixed zips that ship an .asi plugin alongside JSON variants now install both.</b> Character Creator's zip ships <i>CharacterCreator.asi</i> next to its variant JSONs. The variant import path was extracting the zip, picking the JSON, and dropping the .asi on the floor. The ASI never showed up in the ASI Mods tab and the in-game features that depend on it never worked. CDUMM now scans the extracted archive for any .asi files after a variant import and installs them via the normal ASI manager. Thanks to ZapZockt on GitHub.",
            "<b>NattKh field-name mods that rewrite drop tables (the <i>drops</i> field on <i>dropsetinfo.pabgb</i>) now apply.</b> Mods like kori228's 100% drop rate and the original 5x drops + bags + bandits + bleed pack target a variable-length list of drop entries. Earlier CDUMM versions skipped these intents with a 'requires list writer' message because changing the list size shifts every record after it. CDUMM now ports NattKh's drop-entry layout, serializes the new list, and rides the existing cumulative-shift cascade so all 695 records in a multi-target mod apply cleanly. Thanks to kori228 and the original #41 reporter on GitHub.",
            "<b>NattKh field-name mods that rewrite item buffs / enchant data (the <i>enchant_data_list</i>, <i>equip_passive_skill_list</i>, and 16 other list fields on <i>iteminfo.pabgb</i>) now apply.</b> The example case is UnLuckyLust's Item Buffs export which sets <i>enchant_data_list</i> with nested <i>buy_price_list</i> and <i>equip_buffs</i> entries. CDUMM now bundles NattKh's verified iteminfo parser/serializer (Rust extension, MPL-2.0) and dispatches all iteminfo list-of-dict intents through it. The full 5.3 MB iteminfo table parses, mutates, and re-serializes byte-perfectly in under a second. Thanks to UnLuckyLust on GitHub.",
            "<b>NattKh field-name mods that rewrite skill data (the <i>_useResourceStatList</i> and <i>_buffLevelList</i> fields on <i>skill.pabgb</i>) now apply.</b> Test case is timuela's <i>focus_aerial_roll</i> mod. CDUMM now bundles NattKh's verified skill parser (pure Python port, MPL-2.0) so skill mods can be applied alongside item, drop, and other Format 3 mods. Thanks to timuela on GitHub.",
            "<b>Updating a disabled ASI plugin no longer creates a duplicate entry in the list.</b> When an ASI plugin was disabled (file renamed to <i>.asi.disabled</i>) and the user dropped a new version of the same mod, CDUMM wrote the new <i>.asi</i> next to the old <i>.asi.disabled</i> instead of replacing it. The plugin scanner then reported both files as separate plugins, so the ASI Plugins list showed two entries for the same name (one enabled, one disabled). CDUMM now removes the stale <i>.asi.disabled</i> sibling on update.",
            "<b>The 'Apply Completed with Warnings' message now names the specific JSON mods that produced no game changes.</b> Before, the warning just said 'X JSON mods produced no changes' with no way to tell which mods failed or which game files were targeted. Now you see each contributing mod by name plus the files it tried to patch, so you know exactly what to investigate. Thanks to Robhood19 on Nexus for the report that surfaced the missing attribution.",
            "<b>Bug report no longer shows the misleading 'vanilla_backup=no' for JSON mount-time mods.</b> JSON mods that apply at apply-time (rather than from pre-computed deltas) legitimately have no entries in the deltas table, but the bug-report's vanilla-backup check iterated those entries and always returned 'no' for them, making the field actively misleading during triage. Now those rows render as 'vanilla_backup=n/a (mount-time)' so users and triagers can tell the field doesn't apply, instead of assuming a missing backup.",
        ],
    },
    {
        "version": "3.2.5",
        "date": "2026-04-29",
        "notes": [
            "<b>Multi-file mods now show a clear \"X file(s) skipped\" warning when some files were dropped.</b> The earlier multi-file fix (one bad file no longer rejects the whole mod) was applying the working files but not telling you which ones were skipped. Now you get a yellow banner listing the skipped files so you can ask the mod author what to fix. Same warning shows for batch imports too.",
            "<b>A malformed Format 3 intent no longer crashes the whole mod import.</b> If a mod's JSON has a missing or null `field` name on any single intent, the importer now skips just that intent with a clear message. Other intents in the same mod still apply normally.",
            "<b>Bug Report stops showing fake \"missing key\" errors for normal byte-patch mods.</b> The diagnostic was flagging every change in a classic byte-offset JSON mod as \"ISSUE: missing 'entry' key\" — but that key is optional in v2 (only used by the newer entry-anchored format). The warning was a false positive that made perfectly-valid mods look broken when they weren't. Now the diagnostic only flags changes that genuinely have nowhere to write to. Thanks to lycusz and jscrump1278 on GitHub.",
            "<b>Reimporting a Format 3 mod no longer fails with \"file is being used by another process\".</b> When you right-clicked a Format 3 mod and chose Reimport from source, CDUMM was trying to copy the mod's JSON file onto itself (because the mod's stored source path points at CDUMM's own copy in the mods folder). On Windows, that fails with WinError 32 if anything is briefly holding the file open — antivirus scanning, CDUMM's apply worker, etc. Now CDUMM detects the same-source case and skips the unnecessary copy. Thanks to Matrixz on Nexus.",
            "<b>Multi-file mods no longer reject the whole mod when one file is incompatible.</b> Mods like Faster NPC Animations (Instant) ship hundreds of patch files at once. Before, if even ONE of those files had byte offsets that didn't match the current game, CDUMM rejected the entire mod — even if the other 115 files were perfectly fine. Now CDUMM applies all the working files and clearly tells you which specific files were skipped, so you get the working parts of the mod and a useful note for the author about exactly what needs updating.",
            "<b>Mods that work in older managers but failed here with \"byte patches don't match\" now apply.</b> Some mods ship a leftover \"signature\" header in their JSON that's stale — meaning the offsets in the mod are actually meant to be absolute but the signature points at a wrong spot in the current game. Before, CDUMM trusted the signature blindly and rejected the whole mod. Now CDUMM detects this case (signature-relative apply produces zero matches but absolute would work), falls back to absolute offsets, and applies the mod cleanly with a clear log line. Max Inventory Storage v1.04.02 is the test case — 10 of 10 patches apply now where 0 of 9 applied before. Thanks to ecbrown777 and jeffersonalves71 on GitHub.",
            "<b>CDUMM no longer fails to start if a previous launch crashed without cleanup.</b> Sshuvzz reported \"logo flash for 2 seconds, then nothing\" even after restarting the PC. CDUMM was checking a leftover lock file but didn't notice the recorded process was already dead — so launches kept thinking another instance was running. Now CDUMM checks if the recorded process is actually alive; if it's dead or the file is empty/corrupt, the lock is treated as stale and CDUMM acquires it cleanly. Real running instances still block as before. Thanks to Sshuvzz on Nexus.",
            "<b>NattKh-style mods with multi-word field names now apply.</b> Mods exported from CrimsonGameMods using snake-case field names like <i>gimmick_info</i> or <i>item_charge_type</i> were silently rejected because the game's internal schema uses camelCase (<i>_gimmickInfo</i>, <i>_itemChargeType</i>). CDUMM now bridges the two case styles in both the validator and the writer. Earlier short names like <i>cooltime</i> already worked; this completes the coverage. Thanks to Matrixz on Nexus.",
            "<b>Field-name mods with nested or list values get a clear \"coming in v3.3\" message.</b> Some NattKh exports include intents like <i>enchant_data_list = [{...}]</i> or <i>docking_child_data.gimmick_info_key</i>. Those need writer-side support that lands in v3.3 — CDUMM now says exactly that instead of the misleading \"add a field_schema entry\" message. Other intents in the same mod still apply normally. Thanks to UnLuckyLust on GitHub.",
            "<b>A mod with a malformed signature no longer takes down the apply.</b> If a mod's <i>signature</i> field has a typo, a leading \"0x\", or an odd number of hex characters, CDUMM now logs a clear warning and treats the mod as if no signature were present (absolute offsets). Before, this would crash the entire apply for that file before any patches even ran. Found during this round's systematic-debugging sweep.",
        ],
    },
    {
        "version": "3.2.4",
        "date": "2026-04-28",
        "notes": [
            "<b>BC7 texture mods no longer show as rainbow noise.</b> Mods that ship single-mip BC7 textures (common for UI elements, icons, HUD bars) were producing scrambled multi-coloured noise in-game after CDUMM applied them. CDUMM was writing the texture's 148-byte DX10 header correctly but flagging the entry as a layout the game reads with a 128-byte header — the 20-byte mismatch shifted every pixel by 20 bytes and the result looked like static. Now ships the texture bytes raw at the same layout vanilla BC7 textures use, so the game's loader reads them correctly. Thanks to BANDU on Nexus for the report.",
            "<b>Field-name JSON mods that target by short name (like \"iteminfo.pabgb\") now apply.</b> Some Format 3 mods, including exports from CrimsonGameMods v3 that target item buffs and equip data, were failing with \"could not extract vanilla bytes\" even on a clean game install with verified files. The mod's target is the file's short name; CDUMM's vanilla extraction was only matching against the full path the game stores (e.g. \"gamedata/iteminfo.pabgb\"). The lookup now tries both, so short-name targets resolve correctly. Thanks to Matrixz on Nexus.",
        ],
    },
    {
        "version": "3.2.3",
        "date": "2026-04-27",
        "notes": [
            "<b>Field-name JSON mods finally apply to your game.</b> The new modding format (the kind that says \"change <i>cooltime</i> to 0\" instead of \"change byte 1632 to <code>00 00 00 00</code>\") was announced in v3.2.1 and import-supported in v3.2.2 — but no schemas shipped, so dropping one of these mods got you a clean error message and not much else. This release is the breakthrough: six game tables are now covered, and a mod targeting one of them imports, applies, and works in your game.",
            "<b>What this unlocks.</b> Items (durability, stack size, drop rates, costs, item flags), mounts and horses (speed, stamina, jump, \"can call in safe zone\"), terrain and zones (field info, stage info, region info), and the part of character data mounts use. NoCooldownForALLItems is the test case — worked nowhere a week ago, works now. Skill data, NPC info, item pools, and other tables aren't covered yet — mods targeting those still get a clean \"no schema for this table yet\" message naming exactly what's missing, so anyone can add it. See <code>field_schema/README.md</code> next to CDUMM3.exe.",
            "<b>Why this matters going forward.</b> The new format survives game patches. When Pearl Abyss shifts bytes around in an update, byte-offset mods break and need every author to repush. Field-name mods just keep working — the field's meaning didn't change, only its location, and CDUMM tracks the location for you.",
            "<b>One broken mod can't kill your whole loadout anymore.</b> A single mod with a corrupt change used to abort the entire Apply — every other mod skipped, every patch undone. Now CDUMM skips just the broken change, tells you which mod and which entry was wrong, and applies the rest cleanly. Thanks to ZirconX1 on Nexus.",
            "<b>Multi-version mod packs let you pick which version you want.</b> Mods like CrimsonWings ship five strength levels (10%, 25%, 50%, 75%, infinite) as five files in one zip. Drop the zip, pick a level, done. Thanks to gleglezao on Nexus.",
            "<b>Uninstalling an ASI mod cleans up properly.</b> Companion files used to get left behind in your game folder if their names didn't match the .asi exactly. They're tracked at install now and removed cleanly on uninstall. Shared loader files (winmm.dll etc.) are intentionally left alone — those belong to the loader, not any one mod. Thanks to enowai on Nexus.",
            "<b>RAR mods import even if 7-Zip is in an unusual place.</b> Scoop, NanaZip, portable copies, custom paths — all detected via the Windows registry now, not just the standard Program Files location. Thanks to femdogga on Nexus.",
            "<b>Multi-language mod packs install correctly.</b> Mods that ship one zip per language inside a parent zip used to fail with \"no recognized format\". They unpack automatically now. Thanks to femdogga on Nexus.",
            "<b>Updates land on the right card.</b> Clicking \"Mod Manager Download\" to update a renamed mod no longer creates a duplicate card next to the old one.",
            "<b>No more confusing \"crash\" log when you close CDUMM normally.</b> Closing the app the usual way was leaving behind a crash-pre-qt.log file every time, even when nothing actually crashed. Real crashes still get logged.",
            "<b>The configuration gear only shows up when there's a real choice to make.</b> Mods with nothing to configure no longer display an empty cog when you click it. Variant pickers and preset choices still get the gear as before.",
            "<b>For mod authors: a new \"apply what fits, skip what doesn't\" flag.</b> A mod that's mostly compatible — only a handful of values drifted in a recent game patch — can now ship <code>\"allow_partial_apply\": true</code> at the top of its JSON. CDUMM applies the verified changes, skips the mismatched ones with a clear log, and tells the user. Without the flag, mismatches still reject so a half-broken mod can't crash your game silently. Thanks to XxDman10311xX on Nexus (Refinement Cost Reforged).",
            "<b>Heads up: did a Format 3 mod fail before?</b> Try reimporting it. If it targets one of the six covered tables, it'll work now. If you get a \"no schema\" message, that's honest — the table just isn't covered yet, and the message names what's missing. Existing v2 byte-offset JSON mods are unaffected.",
        ],
    },
    {
        "version": "3.2.2",
        "date": "2026-04-26",
        "notes": [
            "<b>Crimson Browser format mods stop spamming the warning bar.</b> Mods like r457 Graphics Tweaks were producing 30+ identical 'corrupt archive' warnings on every Apply, all bogus. CDUMM was trying to parse the mod's binary patch deltas as full index files and choking on the bytes. The mods themselves were never broken, just the false alarm. Both fixed: the false alarm is gone and the duplicate-warning flood is capped at one per mod. Thanks to Richardker2545, DerBambusbjoern, and Giony on Nexus for the report.",
            "<b>Update detection actually works for mods with multiple file versions on the page.</b> Some mods host several versioned files at once (Fat Stacks had v1 and v2 sitting side-by-side on its Nexus page). CDUMM was latching onto the wrong file at import and then forever after reporting 'up to date' even when a real update existed. Fully fixed end-to-end: the matcher now picks the file that matches your version, the engine self-corrects when it finds a previously-wrong file ID stored, and the database actually overwrites instead of silently keeping the bad value.",
            "<b>NattKh-style Format 3 mods import even when wrapped in a ZIP or folder.</b> The new field-name JSON format used to fail import if the .json was inside a zip or shipped in a folder. Drop them as-is now and they route through the apply pipeline correctly. The Inspect Mod dialog also recognizes them properly instead of saying 'no recognized mod format'.",
            "<b>Update check fires the moment CDUMM opens.</b> No more 5-second wait to see whether anything's outdated. The check now posts immediately and surfaces results as soon as Nexus responds.",
            "<b>The CDUMM auto-updater no longer rare-crashes on close-and-reopen.</b> A Qt threading edge case could crash the Check For Updates worker if the previous one had been cleaned up out from under it. Defensive fix added. Thanks to priston201 on GitHub for the bug report.",
            "<b>Mod-config sidebar shows long option names without cutting them off.</b> Configs like 'Insect_Collect_Cooldown' or 'Plant_Collect_Bandit' no longer get clipped to '...'. Sidebar bumped from 400 to 520 pixels. Thanks to nknwn on GitHub for the report.",
            "<b>Nexus update-check is more resilient to weird API responses.</b> When Nexus returns null timestamps, missing fields, or one bad entry mixed in with good ones, the update check now silently skips the bad entries instead of dropping the whole feed. Mostly invisible to you — its job is to keep the red 'click to update' pill working consistently.",
        ],
    },
    {
        "version": "3.2.1",
        "date": "2026-04-26",
        "notes": [
            "<b>Dark Mode Map (and any CSS mod) stops crashing the game.</b> If you had a mod modifying any <code>.css</code>, <code>.html</code>, or <code>.js</code> file — Dark Mode Map being the famous one — opening the screen that used the modded file would crash you to desktop. CDUMM was forgetting to encrypt the file when packing it back up, and the game's loader couldn't read it. Fixed. Same fix v2.1.2 originally landed and the v3.0 rewrite quietly broke. Thanks to TheUnLuckyOnes on Nexus for the bug report.",
            "<b>Your shop and inventory mods stack properly now.</b> If you had two mods touching the same shop or inventory file — one tweaks prices, the other adds stock — only one was silently winning since v3.0. You probably never knew. Both now combine like they should. Some of your mods that looked broken? They were. They're not anymore.",
            "<b>You can finally see which mod got dropped in a conflict.</b> When two mods clash and one has to lose, the warning used to say '1 mod was dropped' with no name. Now: <i>Active: ModA. Dropped: ModB.</i> Want to swap them? Drag ModB to the top of the load order. Done.",
            "<b>Apply stops gaslighting you.</b> If you hit Apply and the game looks identical to before, CDUMM now tells you exactly why — 'Mod X did nothing because the value was out of range' or 'no schema for this table yet'. No more 'I applied, why didn't anything change?' guesswork.",
            "<b>Find Culprit works again.</b> The 'when 20 mods are on and the game crashes, which one broke it?' tool was broken on click in v3.2. Fixed. Now you can bisect properly when something goes sideways.",
            "<b>The update banner stops nagging you.</b> The 'CDUMM vX.Y is available' strip at the top of the window has an X button now. Click to dismiss until the next release lands. The badge stays in the sidebar so you can find the update later if you change your mind.",
            "<b>NattKh's new mod format opens up.</b> NattKh's GameMods recently switched to a new JSON style — the kind that says 'change <i>price</i> to 100' instead of 'change byte 24 to <code>64 00 00 00</code>'. CDUMM v3.2.1 understands the format and routes these mods through the apply pipeline, including when they're zipped or in a folder. <b>Caveat:</b> for any specific mod to actually change bytes, CDUMM needs a 'field_schema' file mapping that mod's field names to byte locations. <b>None ship in v3.2.1.</b> If you drop one of these mods today, you'll get a clean 'here's exactly what's missing' message that tells the mod author what to add, instead of a silent failure or 'unsupported format' error. Once schemas start landing (community-authored, see <code>field_schema/README.md</code> next to CDUMM3.exe), more of NattKh's mods will Just Work.",
            "<b>Game-folder auto-detect is more reliable.</b> If your Crimson Desert install lives on a secondary Steam library (e.g. <code>F:/Steam/...</code>) that Steam itself never properly registered, CDUMM used to ask you to pick the folder manually. Now it scans the common Steam library locations across all your drives directly, so the folder picker only appears as a fallback. Thanks to Feikaz on GitHub for the report.",
            "<b>Used Format 3 mods on v3.2? You need to reimport them.</b> Old v3.2 imports stored a placeholder, not the real mod data. Right-click each → Reimport from source. New imports after this update are fine. Existing v2-format JSON mods are completely unaffected.",
            "<b>Quiet protections for the new format.</b> When mod authors ship buggy schemas (and they will), CDUMM refuses to guess where to write, won't spill bytes into the wrong record, and rejects malformed schema files at load time. You won't see this — it's protection that runs silently when needed.",
        ],
    },
    {
        "version": "3.2",
        "date": "2026-04-25",
        "notes": [
            "<b>NexusMods is now built in.</b> Sign in once and CDUMM "
            "keeps an eye on every mod you have installed. When an "
            "author pushes an update you see a red badge on the card. "
            "Click \"Mod Manager Download\" on a Nexus page and it "
            "lands straight in CDUMM. This is the headline feature.",
            "<b>One-click sign-in to Nexus.</b> Open Settings, hit "
            "\"Login with Nexus\", browser pops up, you confirm it is "
            "you, done. No API keys to copy and paste. CDUMM never "
            "sees your password.",
            "<b>CDUMM tells you when your mods need updating.</b> "
            "Every 30 minutes CDUMM quietly checks Nexus for new "
            "versions of the mods you have installed. Outdated mods "
            "get a bright red \"Click To Update\" badge. Up-to-date "
            "mods get a quiet green check.",
            "<b>Download from Nexus with one click.</b> On any mod's "
            "Nexus page, the \"Mod Manager Download\" button now "
            "sends the file straight to CDUMM. Premium members get "
            "one-click imports; free members get sent to the right "
            "Files tab.",
            "<b>Game updates can't break your day anymore.</b> Steam "
            "patches Crimson Desert overnight, your mods don't work "
            "in the morning? CDUMM now catches that on launch and "
            "offers a Start Recovery button. One click runs the whole "
            "repair: verify your game files, regenerate every mod, "
            "reapply them. Live progress bar. Cancel any time.",
            "<b>Apply is way faster.</b> Two engine rewrites: conflict "
            "detection is near-instant on big mod sets, and merging "
            "mod changes runs hundreds of times faster. Files that "
            "took minutes now take seconds. Real progress bar — no "
            "more frozen 95% mystery.",
            "<b>Cleaner Settings page.</b> Login is the recommended "
            "flow now and it leads. Manual API key paste is still "
            "there for power users, tucked behind an Advanced toggle.",
            "<b>Mods stop multiplying during Recovery.</b> Some mods "
            "ship multiple presets in one archive (Glider Stamina with "
            "5 options, Infinite Horse with 9). Recovery used to "
            "clone each preset into its own card. One mod is one mod "
            "again.",
            "<b>No more black command-prompt windows flashing</b> "
            "while CDUMM is working.",
            "<b>No more false \"corrupt PAMT\" warning</b> popping up "
            "after every Apply when nothing was wrong (rolled in from "
            "the unreleased v3.1.7.2 hotfix).",
            "<b>Recovery doesn't false-alarm.</b> A bug was making "
            "the Recovery banner appear on every launch right after a "
            "successful Apply. Fixed.",
            "<b>Cleaner error messages.</b> When a mod fails you see "
            "which mod failed instead of a generic placeholder.",
            "<b>ASI plugin polish.</b> Uninstalling cleans up sidecar "
            "files. If an author renames their .asi between versions, "
            "CDUMM removes the old one. Outdated badge clears the "
            "moment you update a plugin.",
        ],
    },
    {
        "version": "3.1.7.2",
        "date": "2026-04-24",
        "notes": [
            "Hotfix: v3.1.7 / v3.1.7.1 showed an \"Apply Completed "
            "with Warnings\" banner after every Apply saying your "
            "mods had corrupt PAMT files, even when the Apply itself "
            "worked. The precheck that produced that banner was "
            "examining the wrong file (the binary patch, not the "
            "reconstructed PAMT) and false-flagging every valid mod. "
            "The precheck is now disabled; the actual import and "
            "apply flows still catch truly corrupt files. The banner "
            "should not appear anymore.",
        ],
    },
    {
        "version": "3.1.7.1",
        "date": "2026-04-24",
        "notes": [
            "Hotfix: v3.1.7 was rejecting some mods at import time "
            "with a \"corrupt PAMT\" error that mentioned a weird "
            "temp-file name (e.g. invalid literal for int() with "
            "base 10: 'tmp9wk9wy2h'). The mods weren't actually "
            "corrupt — CDUMM's new import-time PAMT validator was "
            "writing to a randomly-named temp file that confused "
            "the parser into flagging valid files. Fixed by using "
            "the mod's real PAMT filename for validation. Affected "
            "mods should re-import cleanly now.",
        ],
    },
    {
        "version": "3.1.7",
        "date": "2026-04-24",
        "notes": [
            "Apply is now locked when CDUMM detects Crimson Desert "
            "has been updated but you haven't rescanned yet. Applying "
            "mods on a stale baseline is what caused most of the "
            "recent \"stuck at 2%\" reports — patches land on the "
            "wrong bytes and mods silently fail. You'll see a clear "
            "banner telling you to run Rescan Game Files; once the "
            "rescan finishes, Apply unlocks automatically.",
            "If your game is installed under Program Files, CDUMM "
            "now shows a persistent warning banner every session "
            "instead of a one-time dialog you'd forget about. "
            "Windows restricts writes under Program Files, which "
            "causes silent mod failures. Move your Steam library to "
            "a different drive (e.g. D:\\SteamLibrary) to resolve it "
            "permanently.",
            "Rescan Game Files now refuses to run when the live "
            "game files don't match your vanilla backups. Before "
            "this, if the disk was modded (from a stale backup, a "
            "silent Steam patch, etc.), rescan would happily hash "
            "the modded bytes as \"vanilla\" — and every future "
            "Revert would restore the wrong state forever. CDUMM "
            "now detects the mismatch, blocks the rescan, and tells "
            "you exactly what to do (Revert first, or Steam Verify "
            "then Fix Everything with the verified option).",
            "Fix Everything no longer overwrites a just-verified "
            "game. When you pick the \"Steam verified\" option, the "
            "revert step is now skipped — your clean Steam-repaired "
            "files stay untouched, vanilla backups are wiped, and a "
            "fresh snapshot captures the real game state. Before "
            "this fix, Fix Everything's revert would paste stale "
            "pre-update backups over Steam's freshly downloaded "
            "files, which is why \"40 files reacquired\" kept "
            "coming back every time.",
            "Right-click a mod (or multi-select several) and pick "
            "\"Reimport from source\" to regenerate patches against "
            "the current game without re-dragging each zip. After a "
            "Steam update this is the fastest way to unstick every "
            "mod that silently stopped working. The mod's priority, "
            "notes, enabled state, and everything else you set on "
            "it are preserved.",
            "Fixed the Post-Apply Verification dialog falsely "
            "reporting dozens of mods as \"imported on a different "
            "game version\". Two bugs rolled together: (1) the "
            "version fingerprint used to change every apply/revert "
            "cycle (now stable, based only on Steam build ID + game "
            "exe); (2) mods kept the fingerprint from their import "
            "moment and were never re-stamped even after working on "
            "a newer game version. Successful apply now stamps "
            "every enabled mod with the current game version, so "
            "the \"outdated\" signal self-heals after a Steam patch "
            "if your mods still work. Existing installs are "
            "auto-migrated on first launch.",
            "CDUMM no longer gets stuck when a mod's files are damaged. "
            "If a mod archive is corrupt or the apply step stops "
            "making progress, CDUMM now stops the operation and tells "
            "you which mod caused it instead of sitting frozen on a "
            "progress bar.",
            "The vanilla-backup step shows per-file progress now, so "
            "the progress bar actually moves through that phase "
            "instead of sitting at 2% for the whole run.",
            "Importing a mod now checks the mod's internal index "
            "files up front. A damaged archive gets rejected at "
            "import time with a clear message instead of silently "
            "failing every time you try to apply.",
            "Folder imports that contain both mesh/texture data and "
            "sibling .json files (e.g. Character Creator preset "
            "folders with an extra animations JSON inside) now "
            "import BOTH parts instead of only the .json. Thanks to "
            "kori228 on GitHub for the report.",
            "Compatibility improvements for mod packaging.",
            "Improved handling of edge case files in mods.",
        ],
    },
    {
        "version": "3.1.6",
        "date": "2026-04-23",
        "notes": [
            "Fixed the Program Files warning dialog that was telling users to move their Steam library to C:\\SteamLibrary. Steam only allows one library per drive, so if the game is already on C: you can't make a second library there. The dialog now says to use a different drive (e.g. D:\\SteamLibrary) and explains why Steam would reject a second folder on C:. Thanks to 1Phase1 on Nexus for catching this.",
        ],
    },
    {
        "version": "3.1.5",
        "date": "2026-04-23",
        "notes": [
            "Texture mods render correctly in game again. Icons from mods like Bigger Minimap Tweaks were being written into the overlay without a specific header the game expects, so enemies and dropped items showed as blank on the minimap. Those render again. Thanks to RoninWoof and AvariceHnt for the bug reports.",
            "Apply is about 4x faster on typical loadouts. An Apply run with 33 mods that used to take 35 seconds now finishes in about 9. CDUMM skips rewriting files already at vanilla state, and skips a small but repeated texture table write that was running on every apply even when nothing changed.",
            "Texture mods now work correctly on first install. A leftover issue from v3.0.0 was writing a garbage value into the game's texture table every apply, so some textures could fail to load cleanly. The table is now written exactly as the game expects, byte for byte.",
            "Fix Everything runs the revert step correctly instead of crashing partway through with a signal error.",
        ],
    },
    {
        "version": "3.1.4",
        "date": "2026-04-22",
        "notes": [
            "ReShade integration — new sidebar page detects whether ReShade is installed next to CrimsonDesert.exe. Distinguishes ReShade vs ReShade + Add-on Support, detects addons like RenoDX.",
            "ReShade preset picker — activate, revert last switch, import preset from disk, soft-hide presets from the list. Blocks activation while the game is running so ReShade doesn't overwrite your change on exit.",
            "ReShade preset merging — pick a main preset and layer pieces from another. Categorised UI (New / Existing / Advanced), collapsible groups, Select-all per category, tick preservation across 'Include advanced' rebuilds.",
            "Right-click 'Open source files' on any mod card opens its source folder in Explorer.",
            "Linux support via Wine (BETA — needs more testing). Bundled launcher script scripts/cdumm-linux.sh and LINUX.md install guide. Smoke-tested on Ubuntu 24.04 with Wine 11 + vcrun2022 + corefonts. Please report what works.",
            "Settings → Game → Manage ASI loader (winmm.dll) toggle. Default on. Turn off if OptiScaler or another tool already ships its own winmm proxy so CDUMM stops stomping on it.",
            "Packed JSON mod regression fix. v3.1.3 could silently drop zip-imported JSON mods when the cross-mod aggregator couldn't cover them. The ENTR delta now stays in play as a fallback so the mod applies either way.",
            "Crimson Browser handler now walks sibling Tex/ directories. CrimsonForge-generated mesh mods (Berserk Dragon Slayer, etc.) ship textures in Tex/ outside files/ — previously silently dropped.",
            "Config panel indicator moved left of label so the checkbox stays visible when the side panel gets clipped on narrow windows.",
            "ReShade merge dialog polish — scroll overflow, background bleed, category headers, Select-all button, tick preservation across toggle rebuilds, wider/taller default.",
            "15-second ReShade page startup hang fixed on installs with huge bin64 subdirectories. Flat-scan preset enumeration plus name-only process detection (10–200× faster).",
            "ReShade audit fixes — atomic preset writes, subfolder preset support, relative BasePath resolution, Windows-safe hidden state, INI key casing preserved.",
            "README clarifies 'every platform' means every store (Steam / Epic / Xbox), not every OS. macOS isn't supported natively.",
        ],
    },
    {
        "version": "3.1.3",
        "date": "2026-04-20",
        "notes": [
            "Same-file conflicts now combine. Two JSON mods editing the same file (Fat Stacks + ExtraSockets) no longer silently drop each other — all enabled JSON mods' patches feed through one patching pass so size-changing inserts work correctly across mod boundaries. After updating, uninstall and re-import any mod pair that modifies the same file.",
            "Apply no longer hangs at 7%. Thousands of per-byte-overlap INFO log lines were saturating the subprocess pipe; those are now DEBUG.",
            "Apply no longer crashes on partial-compressed textures. zlib Error -3 while reading PATHC now downgrades to a soft warning with a 'Run Fix Everything' hint instead of killing the whole apply.",
            "Bug Report stops lying. The byte-verification summary now uses the same counting as the import rejection — no more '0 mismatched' on the report while import says 'N don't match'.",
            "Silent launch crash catcher. If CDUMM dies before the main window paints, you now get crash-pre-qt.log in %LOCALAPPDATA%\\cdumm or %TEMP% to paste into a bug report.",
            "Revert button tooltip now spells out that your save games are not touched.",
            "Cross-layer PAZ + JSON merge. A PAZ-directory mod that ships its own copy of a file now layers correctly with a JSON mod patching the same file.",
            "'Cdumm Variant XXXX' name leak defense — the prettifier refuses to surface internal temp-dir stems as mod titles.",
        ],
    },
    {
        "version": "3.1.1",
        "date": "2026-04-19",
        "notes": [
            "Batch import 60% faster thanks to a Rust native module for the hot loops (PAMT parsing, sparse delta scanning, ENTR byte comparison).",
            "Nested folder-variant mods work end to end. Mods like Character Creator with Female/Male at the top and Goblin/Human/Orc inside now show a second picker, render per-axis radio groups in the cog, and install bundled ASI plugins alongside the picked variant.",
            "Kliff Wears Damiane-style mods no longer crash the game. Half-patched data tables are now refused at import with a clear 'incompatible with your game version' message.",
            "ExtraSockets and Rings/Earrings Abyss Sockets work: generic name-offset resolver for iteminfo.pabgb.",
            "New compatibility: ExtraSockets (1274), Rings and Earrings Abyss Sockets (1379), Character Creator (837), Barber Unlocked 4.0 (591), Vaxis LoD Improvements (733), Faster Vanilla Animations Trimmer (774).",
            "Cog icon moved next to the mod name, outdated summary tile, NEW badge + auto-sort for freshly imported mods, grid-grouped radio picker for multi-axis variants, follow-Windows-theme live (no restart).",
            "Brazilian Portuguese translation complete.",
            "Many smaller fixes: uninstall crash on bare-hex JSON offsets, RAR support in main import, closeEvent crash on exit, PrivateBin bundled so Bug Report uploads actually work.",
        ],
    },
    {
        "version": "3.0.4",
        "date": "2026-04-17",
        "notes": [
            "JSON mods apply reliably now. Root cause was large vanilla archives (like ~100MB 0008/0.paz) exceeding the backup size threshold — they never got saved so mount-time extraction failed silently while reporting 'apply successful'. CDUMM now dynamically discovers which archives your enabled JSON mods target and always backs those up, with hash-verified live fallback and clear error banners if neither source is usable.",
            "Texture mods finally work. Barber Unlocked, Character Creator, Stone Floor Textures Overhaul and similar mods now produce a full PAZ + PAMT + PATHC overlay instead of only patching the PATHC index.",
            "Conflicts dialog redesigned: 'Needs attention' vs 'Auto-resolved' split, in-dialog reordering, tooltips make the #1-wins rule unambiguous, resizable Fluent dialog.",
            "Import improvements: script mods in zips import without manual extraction, multi-part mods (Trust Me + Pet Abyss Gear) become separate rows, Xbox Game Pass installs under C:/XboxGames/ auto-detect, strict duplicate detection with an Update/Add-as-new/Cancel dialog, clearer 'no recognized game files' errors.",
            "Version tracking: Nexus filename parser reads versions from both Nexus-formatted names and free-form names; backfills versions for existing mods on first startup.",
            "Dark mode stays dark on Windows theme changes and wallpaper slideshows.",
            "Bug reports, mod-list exports and compatibility reports now default to Documents/CDUMM/ instead of the launch folder.",
            "Fixed startup crash on Python 3.13, Linux launch crash, Steam/Xbox protocol-handler launch.",
        ],
    },
    {
        "version": "3.0.1",
        "date": "2026-04-17",
        "notes": [
            "Settings page redesigned: Bug Report section now uses a proper Fluent card group with icons, titles, and inline descriptions — no more floating labels or empty vertical gaps.",
            "Settings status messages use theme-aware icon badges instead of hardcoded hex colors — readable in both light and dark themes.",
            "Conflicts dialog redesigned: Fluent header with count badge, cleaner tree rhythm, scannable load-order cards with rank pills.",
            "Conflicts dialog: theme-aware surface colors, no more raw Qt chrome.",
            "Broad format-support pass: DDS partial payload, PATHC hierarchical paths, PABGH fixup after inserts, XML patch/merge with identity keys, language redirect + PAMT .paloc rewrite, compiled-file byte-merge fallback, ChaCha20 overlay re-encryption.",
            "Texture mods now render correctly (Enhanced Map Icons, Barber Unlocked, Kliff Wears Damiane hair).",
            "Multi-variant JSON mods: one card per drop with cog switcher, conflict-group radio selection, title wraps correctly in dark theme.",
            "Miki990 UX fixes: rename propagation, conflict re-detect on reorder, long-name wrap, multi-drop crash-guards, dedicated conflict-order dialog.",
            "Linux startup crash fixed, Steam/Xbox launch fixed.",
        ],
    },
    {
        "version": "3.0.0",
        "date": "2026-04-16",
        "notes": [
            "New look: completely redesigned interface with card-based mod list, folder groups, and side panel.",
            "First-time welcome wizard: pick your language, theme, and game folder in a guided setup.",
            "Batch import: drop many mods at once and they all import in a single fast pass.",
            "ASI mods auto-detected when dropped alongside PAZ mods and installed to the right place.",
            "Configurable mods with multiple presets now show a picker dialog.",
            "Folder variant mods now prompt you to choose which variant to install.",
            "Mod names are automatically cleaned up for readability.",
            "ASI plugins now show version numbers from folder names and modinfo.",
            "Smaller app size: removed unused libraries, optimized build.",
            "More mods just work out of the box: better handling of sound mods, XML replacements, and hand-edited files.",
            "Override mode: mod authors can declare conflict winners in modinfo.json.",
            "Correct compression type for new files added by mods (DDS textures, soundbanks).",
            "Full app translation: all UI text can now be translated, not just the main pages.",
            "Steam, Xbox, and Epic Games auto-detection with store logos in setup.",
            "8 new languages: Italian, Polish, Russian, Turkish, Japanese, Simplified Chinese, Ukrainian, Indonesian.",
        ],
    },
    {
        "version": "2.5.0",
        "date": "2026-04-13",
        "notes": [
            "Performance: Apply is dramatically faster — core operations now run through native compiled code.",
            "JSON mod import is now instant (mount-time patching).",
            "Mods now survive game updates without needing to reimport.",
            "Per-patch toggle: right-click a JSON mod to enable/disable individual changes.",
            "Find Problem Mod now includes ASI plugins alongside PAZ mods.",
            "DDS texture mods now register in PATHC for correct in-game rendering.",
            "Added support for modinfo.json + files/ mod format (CrimsonSaveEditor exports).",
            "PABGH auto-included alongside PABGB entries in overlay.",
            "Font, audio, and video mod support.",
            "Fixed DDS repack errors, conflict detector threshold, transactional I/O edge case.",
            "6 new translations: German (by HaZt), Spanish, French, Korean, Portuguese (BR), Chinese (TW).",
        ],
    },
    {
        "version": "2.4.4",
        "date": "2026-04-13",
        "notes": [
            "Added format 2 JSON mod support: hex offsets and insert operations. Mods like Kliff Wears Damiane that use hex offsets (e.g. '12079F') and insert operations now import correctly.",
            "Fixed hex offset parsing in all code paths (import, apply, collision detection).",
            "Single instance: only one CDUMM GUI window can run at a time. Opening a second brings the existing window to front.",
        ],
    },
    {
        "version": "2.4.3",
        "date": "2026-04-12",
        "notes": [
            "Fixed KeyError on JSON mods with incomplete change entries (missing 'patched' or 'offset' fields). Changes are now skipped gracefully instead of crashing the import.",
        ],
    },
    {
        "version": "2.4.2",
        "date": "2026-04-12",
        "notes": [
            "Fixed import crash on JSON mods with string offsets (e.g. Taller Damiane). Mod authors writing \"offset\": \"107\" instead of \"offset\": 107 now works.",
            "Added crimson_sharp_mod_v1 manifest format support (e.g. Silver Fang Boss Size). Both files_dir and patches_dir are handled.",
            "Database watcher: CDUMM UI auto-refreshes when mods are toggled by external tools.",
        ],
    },
    {
        "version": "2.4.1",
        "date": "2026-04-12",
        "notes": [
            "Fixed Apply silently skipping outdated mods. All enabled mods now apply regardless of game version. The 'outdated' status label remains as an informational warning only.",
        ],
    },
    {
        "version": "2.4.0",
        "date": "2026-04-12",
        "notes": [
            "Semantic diffing and merging: PABGB binary records are now parsed at the field level using community schemas (322 tables, 3700+ fields). Mods that change different fields in the same record are automatically merged instead of conflicting.",
            "Field-level conflict detection: conflicts now show exactly which fields each mod changes (e.g. 'Mod A changes maxSlot, Mod B changes defaultSlot — compatible') instead of generic byte-range overlaps.",
            "Offset collision detection for JSON byte-patch mods: overlapping byte ranges across mods are detected and reported before Apply.",
            "Semantic merge during Apply: when multiple mods modify the same PABGB entry, CDUMM attempts a three-way merge at the field level. Falls back to byte-level for unknown formats.",
            "Conflict resolutions persisted in database: user decisions on field-level conflicts survive across sessions.",
            "Light and dark theme: toggle between warm-neutral light mode and refined dark mode in Tools. Theme preference saved.",
            "ASI panel: enable/disable now refreshes the table immediately. ASI Loader auto-updated via SHA-512 hash comparison on every refresh.",
            "Fixed startup crash (NameError on COL_NOTES) in column auto-sizing when Notes column was added.",
        ],
    },
    {
        "version": "2.3.1",
        "date": "2026-04-11",
        "notes": [
            "Outdated mod detection: mods imported for an older game version show amber 'outdated' status. Combined statuses: 'active (outdated)', 'disabled (outdated)'.",
            "Apply skips outdated mods automatically. When only 1 outdated mod is enabled, you get the option to force apply it to test.",
            "Post-update validation: after a game update, CDUMM checks each mod's entry metadata against the new game data and notes what broke.",
            "Version mismatch error: importing incompatible JSON byte-patch mods now shows a clear 'mod is incompatible' message instead of 'changes already present'.",
            "Vanilla directories (0000-0035) always use ENTR decomposition even when PAMT sizes differ after a game update. Prevents 900MB full PAZ copies.",
            "Reimport from source: right-click a mod to reimport from stored source files against the current game version.",
            "User notes: new Notes column, right-click to add/edit notes per mod. Notes shown in details dialog and as tooltips.",
            "Fixed Qt crash on startup caused by 237+ conflicts in the conflict tree view (signal storm during batch model rebuild).",
            "Revert no longer fails with 'No vanilla backups found' for overlay mods (ENTR-only mods don't need backup restoration).",
            "Auto-sized columns: all columns auto-fit to their widest content.",
            "Updated bundled ASI Loader with SHA-512 hash-based auto-update.",
        ],
    },
    {
        "version": "2.3.0",
        "date": "2026-04-10",
        "notes": [
            "Apply now blocked when game files don't match vanilla snapshot. Prevents contaminated backups that poison the restore chain. Shows a clear error with instructions to verify through Steam and Fix Everything.",
            "Fix Everything no longer deletes vanilla backups when you say No to Steam verify. Backups are only cleared after a confirmed Steam verification.",
            "Backup refresh now hash-verifies game files against the snapshot before overwriting existing backups. Prevents modded files from replacing clean backups.",
        ],
    },
    {
        "version": "2.2.9",
        "date": "2026-04-10",
        "notes": [
            "Fixed 'not applied' status for mods that modify game files without a vanilla snapshot. The status check now detects applied mods by the presence of vanilla backups. Fixes Barber Unlocked and similar mods showing 'not applied' even though they were correctly applied.",
        ],
    },
    {
        "version": "2.2.8",
        "date": "2026-04-10",
        "notes": [
            "Hotfix: restricted mixed-format import to only trigger for mods with standalone PAZ directories alongside loose files. Prevents false triggers on normal mods with README/config files.",
            "Narrowed loose file detection to .json and .xml only (removed .txt, .ini, .cfg, .csv that matched non-game files).",
            "Fixed source archive being overwritten during second import pass.",
        ],
    },
    {
        "version": "2.2.7",
        "date": "2026-04-10",
        "notes": [
            "Force in-place mode: mod authors can set \"force_inplace\": true in modinfo.json to bypass the overlay system. Fixes mods like HAWT that need to replace vanilla entries in game directories that use merge behavior (e.g., conditionalpartprefab).",
            "Mixed-format mod import: mods that ship both standalone PAZ directories and loose game files (JSON, XML) are now fully imported. Previously the loose files were silently dropped. Fixes Character Creator Female and similar mods.",
        ],
    },
    {
        "version": "2.2.6",
        "date": "2026-04-09",
        "notes": [
            "Multi-select enable/disable for PAZ mods. Select multiple mods with Ctrl+click or Shift+click, right-click to enable or disable them all at once.",
            "Multi-select enable/disable for ASI plugins. Same bulk toggle support in the ASI Plugins tab.",
            "Ctrl+A to select all mods in both PAZ and ASI tabs.",
        ],
    },
    {
        "version": "2.2.5",
        "date": "2026-04-09",
        "notes": [
            "Auto-fix XML formatting on import. Mods with broken XML (missing UTF-8 BOM, added XML declaration, LF line endings) are automatically corrected to match what the game expects. Fixes VAXIS Dynamic Ragdolls and similar mods that crashed the game.",
            "ASI mods in 7z archives now detected and installed correctly.",
        ],
    },
    {
        "version": "2.2.4",
        "date": "2026-04-09",
        "notes": [
            "Fixed standalone PAZ mods (like Proper 3rd Person Camera) being incorrectly detected as loose-file mods. Numbered directories containing 0.paz are now correctly routed to the PAZ import path.",
        ],
    },
    {
        "version": "2.2.3",
        "date": "2026-04-08",
        "notes": [
            "DX10 multi-mip DDS textures (BC7 with mipmaps) now handled correctly. Written raw to overlay without inner LZ4 compression. Fixes Enhanced Map Icons and similar mods using DX10/BC7 format.",
            "Standard DDS textures (DXT1/DXT5 single mip) continue using inner LZ4 compression. Both formats work together in the same overlay.",
            "Vanilla backup gap closed. All game files are now backed up before modification, even if they don't match the snapshot. A potentially dirty backup is better than no backup.",
            "Revert to Vanilla button restored in the action bar.",
            "DDS decompression fallback: if all LZ4 decompression attempts fail, raw DDS data is returned instead of crashing. Handles DX10 raw passthrough entries during import.",
        ],
    },
    {
        "version": "2.2.2",
        "date": "2026-04-08",
        "notes": [
            "Localization system: language selector in Tools page. English and Arabic included. Translators can contribute by copying en.json to their language code. RTL layout support for Arabic.",
            "CDUMM minimizes to taskbar when Launch Game is clicked.",
            "Fixed text clipping on Tools page header and combo boxes (descenders cut off).",
        ],
    },
    {
        "version": "2.2.1",
        "date": "2026-04-08",
        "notes": [
            "Bare numbered directory mods now recognized. Mods that ship game files directly in NNNN/ directories without a files/ wrapper or mod.json (e.g. VAXIS Blood Mod with 0010/actionchart/...) are now detected and imported correctly.",
            "Fixed PAPGT stale hash causing game crash. The PAPGT rebuild now verifies PAMT hashes against disk for small PAMTs (<2MB), catching stale hashes from previous in-place applies or other mod managers without memory issues.",
        ],
    },
    {
        "version": "2.2.0",
        "date": "2026-04-07",
        "notes": [
            "Removed auto-update download for NexusMods TOS compliance. CDUMM no longer downloads executables from the internet. Update checks still work: when a new version is found, you are prompted to open the GitHub releases page in your browser to download manually.",
        ],
    },
    {
        "version": "2.1.9",
        "date": "2026-04-07",
        "notes": [
            "Fixed overlay PAZ entries not being found by the game. The overlay PAMT was using flattened folder paths (e.g. sequencer/) instead of the full hierarchical paths the game uses for lookups (e.g. sequencer/baseseq/gamesystemfx/ui/). Full paths are now resolved from the vanilla PAMT's folder tree.",
            "Fixed overlay PAMT format: corrected folder record structure and file record prefix to match vanilla format exactly.",
            "Fixed overlay directory collision with standalone mods. Overlay now allocates a directory number that doesn't conflict with any staged mod directories.",
            "Fixed standalone PAZ mods with mod.json being incorrectly detected as loose-file mods. Mods with numbered directories containing 0.paz are now correctly routed to the PAZ import path.",
            "Fixed PAPGT crash during rebuild when reading all PAMTs from disk in the worker thread.",
        ],
    },
    {
        "version": "2.1.8",
        "date": "2026-04-07",
        "notes": [
            "Overlay PAZ system: ENTR delta mods now write to a fresh overlay directory instead of modifying original game files. Original PAZ and PAMT files stay vanilla. The game loads modded entries from the overlay, which improves stability and makes revert cleaner.",
            "DDS texture mod support: fixed type 0x01 DDS split handling. The compression check no longer relies on comp_size vs orig_size (which is always equal for DDS split). DDS headers are automatically fixed with correct flags, depth, mip sizes, and format identifier. Mods like Modern Controller Icons now work correctly.",
            "DDS decompression reads inner LZ4 size from the DDS header instead of using the full padded body. Fixes decompression failures for overlay DDS entries.",
            "Removed PATHC update for DDS mods that was causing hash collisions with existing textures.",
            "PAPGT rebuild always verifies PAMT hashes against actual files on disk instead of trusting cached values from the base. Fixes stale hash mismatches after switching from in-place to overlay.",
            "CB handler uses game directory for PAZ file paths instead of vanilla backup which may be incomplete. Fixes import failures for mods in directories with partial backups.",
            "Loose file mods without a files/ directory now recognized. Mods with game paths directly next to mod.json are resolved via PAMT lookup.",
            "Automatic migration from in-place to overlay on first apply after update. PAMTs modified by previous versions are restored to vanilla before the overlay is created.",
            "Stale overlay directories from previous applies are cleaned up automatically.",
            "Mod status correctly shows active for ENTR delta mods when overlay directory exists.",
        ],
    },
    {
        "version": "2.1.7",
        "date": "2026-04-06",
        "notes": [
            "Fixed PAMT revert overwriting active mod changes. When a disabled mod shared a PAZ directory with enabled mods, the revert would restore the vanilla PAMT on top of the ENTR-updated PAMT, corrupting all active entries in that directory. PAMT revert now skips directories where enabled mods have active entry-level deltas.",
            "Fix Everything no longer requires Steam verify. Asks if you verified, takes a snapshot only if yes, proceeds either way.",
            "Contaminated ENTR deltas from pre-v2.1.6 imports are automatically cleaned on startup. Duplicate entry_paths across mods are detected and the foreign copies removed.",
        ],
    },
    {
        "version": "2.1.6",
        "date": "2026-04-06",
        "notes": [
            "Fixed disabling a mod breaking other active mods. The import handler was copying the current (modded) game PAZ instead of the vanilla backup. This caused other mods' entry changes to be attributed to the new mod. Disabling that mod would then revert all of them. Now uses vanilla backup as the base for PAZ copies and PAMT parsing.",
        ],
    },
    {
        "version": "2.1.5",
        "date": "2026-04-06",
        "notes": [
            "Loose file mods without a files/ directory now recognized. Mods that ship game file paths (gamedata/, sequencer/, ui/) directly next to mod.json are resolved via PAMT lookup. Supports mods like Skip All Loading Scene.",
        ],
    },
    {
        "version": "2.1.4",
        "date": "2026-04-06",
        "notes": [
            "Fixed removing a mod leaving game files partially modded. When a mod with entry-level deltas was removed, the PAZ was reverted but the PAMT index was not, causing corrupted game state (wrong texture sizes, missing icons, crashes). Both PAZ and PAMT are now reverted together.",
            "Fixed vanilla backups not created for PAMT and PATHC files. These files get modified during Apply by entry-level deltas and texture mods but had no backup, making revert impossible without Steam verify. Backups are now created automatically before any modification.",
        ],
    },
    {
        "version": "2.1.3",
        "date": "2026-04-06",
        "notes": [
            "Fixed false byte_range conflicts showing for mods that use entry-level deltas. Conflict panel now compares at the game file level instead of raw byte offsets. Two mods modifying different files inside the same PAZ archive correctly show as compatible.",
            "Fixed stale PAMT byte-range deltas left behind after entry-level PAZ import. PAMT files were processed before PAZ files alphabetically, creating unnecessary deltas that caused false conflict reports.",
            "Multi-variant loose file mods now detected and show a picker dialog. Mods like VAXIS Partial LOD Fix with multiple quality options (x1/x2/x3/x4/x5 folders) are recognized even when nested several folders deep inside the archive.",
            "Fixed null-byte padding crash for mods with smaller content than vanilla. XML and CSS files that are shorter than the original (common with line ending differences) no longer get padded with null bytes that crash the game's parser. PAMT orig_size is now updated to the actual content size.",
        ],
    },
    {
        "version": "2.2.0",
        "date": "2026-04-07",
        "notes": [
            "Removed auto-update download for NexusMods TOS compliance. CDUMM no longer downloads executables from the internet. Update checks still work: when a new version is found, you are prompted to open the GitHub releases page in your browser to download manually.",
        ],
    },
    {
        "version": "2.1.2",
        "date": "2026-04-06",
        "notes": [
            "Fixed game directory not updating when Steam library is moved. CDUMM now validates the saved path has the actual game exe, and auto-detects the new location if the game was moved.",
            "Fixed loose file mods in zip archives not being detected (VAXIS LOD Fix and similar mods).",
            "Auto migration no longer triggers on every version update. Only triggers when the delta format actually changes. No more unnecessary reimports that wipe working mods.",
            "Migration never clears deltas. If a mod has no stored source, its existing deltas are kept as-is instead of being destroyed.",
            "Fix Everything button in the action bar. One click to revert, clear backups, rescan, and reimport. Recommends Steam verify first.",
            "Startup health check silently auto-fixes dirty game state (orphan directories, wrong PAPGT) when no mods are enabled.",
            "Auto migration now clears old deltas before reimport. Mods with no source get disabled instead of keeping stale wrong deltas that crash the game.",
            "Fixed configurable source leak between imports. Failed imports no longer pollute the next mod's source path or configure options.",
            "Fixed source archiving for filtered JSON mods. Original source path is preserved so reimport and Configure work correctly.",
            "Configure now shows preset picker for multi-preset mods (like Trust Me variants) and auto-applies after selection. Mod name updates to reflect current configuration.",
            "Toggle picker only shows when changes target the same game file. Mods like LET ME SLEEP that patch multiple files no longer show a confusing options dialog.",
            "Smarter configurable detection. Only mods with real options (multiple bracket groups in same file, or 10+ independent changes) show the gear icon.",
            "Bare loose file mods now detected without mod.json (files/NNNN/ structure).",
            "Notifies users on startup if mods are missing source files and need reimport.",
            "Fixed orphan mod directories not cleaned up when mods disabled via Apply.",
            "Fixed stale PAPGT backup causing modded state after revert.",
            "Bare loose file mods now detected without mod.json. Mods with files/NNNN/ structure (like Enhanced Internal Graphics) import correctly.",
            "Auto migration now runs on background thread with progress dialog instead of freezing the UI.",
            "Configure now shows preset picker for multi-preset mods (like Trust Me) and auto-applies after selection.",
            "Mod name updates to reflect current configuration after reconfiguring.",
            "JSON mods now archive source files to CDMods/sources/ for auto-reimport and Configure support.",
            "Notifies users on startup if mods are missing source files and need reimport.",
            "Configurable flag only set for mods with real configurable options (not simple labeled descriptions).",
            "Rescan now clears stale vanilla backups automatically. After Steam verify, old backups from previous modded state are wiped so reverts always use clean data.",
            "Fixed JSON mods in ZIP archives using the old FULL_COPY path instead of entry level deltas. ZIP JSON mods now compose correctly like folder and standalone JSON imports.",
            "Consolidated duplicate extraction code into single decompress_entry utility.",
            "Range backup revert now verifies result against snapshot hash and warns if reconstruction may be incomplete.",
            "Stale staging directory cleaned up on startup after crash.",
            "Database entry_path index created safely after migration for old databases.",
            "JSON patch merge metadata now scoped to specific entry instead of overwriting all entries in same directory.",
            "Empty JSON imports now show error instead of creating a mod with no data.",
            "Directory assignment ceiling raised from 200 to 9999 with proper error instead of silent collision.",
            "Assigned directory numbers cleared on startup to prevent leaks across sessions.",
            "Per patch toggle now works for ALL labeled JSON mods, not just bracket prefixed ones.",
            "Fixed mods importing with 'no data' when game files are already modded.",
            "Fixed game directory not persisting between launches. The setup dialog no longer appears every time you open CDUMM.",
            "Auto migration after update. When CDUMM updates, it offers to revert and reimport all mods automatically so they use the new internal format. Mod list, enabled state, and load order are preserved.",
            "Fixed critical PAPGT crash with standalone mods (Better Minimap, Better Trade Menu, Better Inventory UI, save editors). Mod shipped PAPGTs were being parsed incorrectly, removing all 33 vanilla directories and leaving only the mod's directory. PAPGT is now always built from vanilla base with new directories discovered from disk.",
            "Update dialog only shows once per session, no more repeated popups every 15 minutes",
            "Fixed JSON import crash — preset picker had a variable rename bug that silently killed all labeled JSON imports",
            "Detects and offers to clean up stale data from old CDUMM versions in AppData",
            "Warns when game is installed under Program Files (admin restrictions can cause mod issues)",
            "Update check interval reduced to 15 minutes (was 4 hours)",
            "Epic Games Store support — CDUMM now auto-detects Crimson Desert installed via Epic",
            "Improved Xbox Game Pass detection — scans .GamingRoot drives",
            "Partially compressed textures now supported — DDS mods with split header+body compression (type 0x01) work correctly",
            "Fixed preset picker auto-selecting first option — single-patch mods with bracket-labeled variants now show radio buttons instead of checkboxes",
            "Fixed v1.8.0 regression — encryption probe was falsely marking all large entries as encrypted, causing game crashes on every mod",
            "PAZ replacement mods now decompose into entry-level deltas — mods modifying different entries in the same PAZ no longer conflict",
            "Fixed slow/laggy UI — mod list no longer queries database on every cell paint",
            "Added database indexes for mod_deltas and conflicts tables",
            "Build spec no longer has hardcoded paths — other contributors can build from source",
            "Patches with mismatched original bytes are now skipped instead of applied blindly",
            "JSON mods no longer crash when sharing a PAZ file — Trust Me + Loot Multiplier etc. now compose correctly",
            "JSON mods produce entry-level deltas instead of copying the entire 955MB PAZ",
            "Fixed Dark Map and other CSS mods crashing the game — encrypted files were being repacked without encryption",
            "Loose file mods now supported — mods with mod.json + files/ directory (e.g. Mute Vendor Music) import correctly",
            "Fixed Revert leaving files modded — range backups now accumulate when new mods touch the same file",
            "Fixed PAPGT rebuild during Revert using stale modded hashes — now recomputes from vanilla PAMTs",
            "Revert now warns if any files couldn't be restored and advises Steam Verify",
            "Preset picker shows summary instead of hundreds of change labels",
        ],
    },
    {
        "version": "1.7.1",
        "date": "2026-04-01",
        "notes": [
            "Fixed auto-update dialog not showing — users on old versions now get prompted correctly",
            "Fixed 'too many SQL variables' crash on startup for users with many mods",
            "Persistent red update banner at the bottom — stays visible until you update",
            "Critical versions (below v1.7.0) are force-updated — no option to skip",
            "Update download applies immediately — no second confirmation dialog",
            "If automatic download fails, opens the browser to GitHub releases as fallback",
            "Re-checks for updates every 4 hours for users who leave the app open",
        ],
    },
    {
        "version": "1.7.0",
        "date": "2026-04-01",
        "notes": [
            "Mods survive game updates — auto-reimported from stored sources after rescan",
            "Database moved to CDMods/ in game directory — everything in one place",
            "File hashing 16x faster with xxh3_128",
            "Verify Game State detects in-place mods (same size, different content)",
            "Stale vanilla backups auto-cleaned after Steam verify",
            "Game-running check no longer gives false positives",
            "Duplicate mods and orphaned files cleaned up on startup",
            "About tab with update indicator and links",
            "Resizable columns, readable progress bar",
        ],
    },
    {
        "version": "1.6.3",
        "date": "2026-03-31",
        "notes": [
            "Fixed decompression error when importing JSON mods on modded game files",
            "CDUMM now retries extraction with fresh offsets when vanilla offsets don't match",
            "Mods that both use directory 0036 (like PlayStation Icons + Clean Kills) now work together",
            "Each standalone mod gets its own directory and all are added to PAPGT correctly",
            "After updating: Disable all → Apply → Re-enable all → Apply",
        ],
    },
    {
        "version": "1.6.1",
        "date": "2026-03-31",
        "notes": [
            "JSON mods no longer fail when vanilla PAZ backup doesn't exist",
            "Variant mods like Fat Stacks now show a picker to choose which option to install",
            "Mods with plain labels no longer incorrectly show the preset picker",
            "Standalone mods (Free Gliding, LET ME SLEEP, etc.) now work — new directories placed first in PAPGT",
            "New mod directories use correct flags matching what mod authors expect",
            "All columns in the mod list are now resizable by dragging",
            "After updating: Disable all → Apply → Re-enable all → Apply for changes to take effect",
        ],
    },
    {
        "version": "1.6.0",
        "date": "2026-03-31",
        "notes": [
            "Import is dramatically faster — large files use streaming comparison",
            "Apply responds instantly — removed blocking dialogs and slow process checks",
            "PAPGT integrity check only rehashes directories that changed (not all 33)",
            "Revert now guarantees ALL files return to vanilla — safety net catches orphaned files",
            "Multiple mods modifying the same PAZ compose correctly (FULL + sparse patches)",
            "Overlay mods like Helmet and Armor Hider now work (mod-shipped PAPGT preserved)",
            "JSON mods patching the same file get changes merged (e.g. Stamina + Fat Stacks)",
            ".bsdiff patches auto-detect target game file — no special naming needed",
            "PAPGT backed up before first Apply — Revert restores exact vanilla copy",
            "Xbox Game Pass game directory detection",
            "Import progress shows per-file status instead of freezing at 0%",
            "Conflicts shown in panel instead of blocking popup",
        ],
    },
    {
        "version": "1.4.0",
        "date": "2026-03-30",
        "notes": [
            # ── Mod Composition Engine (NEW) ──
            "Script mods now captured at PAMT entry level — mods that change different files in the same PAZ compose correctly",
            "Multiple script mods modifying the same PAZ no longer corrupt each other",
            "PAMT index rebuilt from entry-level changes during Apply instead of raw byte diffs",
            "Apply now processes PAZ files first, then rebuilds PAMT, then PAPGT — correct dependency order",
            # ── Conflict Detection & Safety ──
            "Dangerous byte-range overlaps shown as a blocking warning before Apply — lists every conflict and winner",
            "Apply preview — shows exactly what files will be changed before modifying anything",
            "Post-apply integrity verification — checks PAPGT hash, PAMT entries, and PAZ bounds",
            "Safety net catches orphaned modded files left by removed mods and restores them",
            # ── Game Update Detection ──
            "Game update/hotfix detection now shows Steam build ID in the notification",
            "Automatic reset and rescan when game files change (update, hotfix, or Steam verify)",
            "Mod version mismatch warnings — flags mods imported for a different game version",
            # ── Reliability Overhaul ──
            "PAPGT always rebuilt from scratch — never restored from stale backup",
            "PAPGT rebuild removes entries for deleted mod directories (fixes reinstall errors)",
            "Vanilla backups validated against snapshot before creation (rejects modded files)",
            "Snapshot refuses to run on modded files — blocks with clear error message",
            "Orphan mod directories (0036+) cleaned up automatically",
            "Corrupted vanilla backups detected and purged on startup",
            "PAMT hash always recomputed after composing multiple mod deltas",
            # ── Trust & Transparency ──
            "Verify Game State tool — scan all files and see what's vanilla vs modded",
            "Activity Log tab — persistent, color-coded history of every action across sessions",
            "No more silent snapshot refresh — always asks before rescanning",
            # ── New Formats & Import ──
            "JSON preset picker — choose which variant when a mod has labeled presets",
            "7z archive support",
            "Batch import — drop multiple mods at once, imported sequentially",
            "New mods import as disabled — must enable and Apply explicitly",
            # ── ASI Mods ──
            "ASI Loader detection recognizes version.dll, dinput8.dll, dsound.dll",
            "Bundled ASI Loader auto-install when missing",
            # ── UX Improvements ──
            "Script capture progress now shows per-file scanning status instead of freezing at 0%",
            "Configurable mods show gear icon in mod list",
            "Import date shows local time instead of UTC",
            "Leftover .bak files from mod scripts detected and offered for cleanup",
            # ── Bug Fixes ──
            "Fixed script mods leaving game files modded after capture — vanilla restored automatically",
            "Fixed CB mod content truncation — mod files are never modified or stripped",
            "Fixed FULL_COPY delta ordering — applied before SPRS patches from other mods",
            "Fixed ASI panel not showing installed plugins after loader install",
            "Fixed binary search wizard crash on round 10 (NameError in result display)",
            "Fixed uninstall not reverting game files (now disables, applies, then deletes)",
        ],
    },
    {
        "version": "1.2.0",
        "date": "2026-03-29",
        "notes": [
            "Added DDS texture mod support (PATHC format) — install texture replacement mods",
            "Added Crimson Browser mod support for game update directories (prefers latest PAZ)",
            "Fixed Hair Physics mod crash — CB handler now resolves to correct PAZ directory",
            "Added patch notes dialog — see what changed after each update",
            "Drop zone now shows hints about updating mods and right-click options",
            "Snapshot now tracks meta/0.pathc for texture mod revert support",
        ],
    },
    {
        "version": "1.1.2",
        "date": "2026-03-28",
        "notes": [
            "Fixed stale snapshot detection causing repeated reset prompts",
            "Improved game update detection using Steam build ID",
            "Silent snapshot refresh when files are stale but game version unchanged",
        ],
    },
    {
        "version": "1.1.1",
        "date": "2026-03-27",
        "notes": [
            "Fixed app freeze when importing large mods (LootMultiplier 954MB PAZ)",
            "Added FULL_COPY delta format for files >500MB with different sizes",
            "Fixed mod update detection for concatenated names",
        ],
    },
    {
        "version": "1.1.0",
        "date": "2026-03-26",
        "notes": [
            "Added game update auto-detection and reset flow",
            "Added one-time reset for users upgrading from pre-1.0.7",
            "Improved snapshot integrity — prevents dirty snapshots from modded files",
            "Fixed conflict detector capped at 200 to prevent UI freeze",
        ],
    },
    {
        "version": "1.0.9",
        "date": "2026-03-25",
        "notes": [
            "Fixed PAMT hash conflict when multiple mods modify the same PAMT",
            "Health check now uses vanilla backup for accurate validation",
            "Bug report version now reads from __version__ instead of hardcoded",
        ],
    },
    {
        "version": "1.0.0",
        "date": "2026-03-22",
        "notes": [
            "First stable release",
            "PAZ mod import from zip, folder, .bat, .py scripts",
            "JSON byte-patch mod format support",
            "Crimson Browser mod format support",
            "ASI plugin management",
            "Drag-and-drop import with auto-update detection",
            "Mod conflict detection and resolution",
            "Vanilla backup and restore system",
            "Health check with auto-fix for common mod issues",
        ],
    },
]


# A note usually opens with a bold headline ("<b>Sockets work again.</b>")
# followed by several sentences of detail. Rendered as one run of text they
# read as a single unbroken blob, which is what the dialog looked like.
# Split the headline onto its own line and let the detail follow beneath it.
_LEAD_IN = re.compile(r"^\s*<b>(?P<head>.*?)</b>\s*(?P<body>.*)$", re.DOTALL)


def _render_note(note: str) -> str:
    """One changelog note as a headline line + an indented detail line.

    Falls back to the note verbatim when it has no bold lead-in, so notes
    that are a single plain sentence still render normally.
    """
    m = _LEAD_IN.match(note)
    if not m:
        return f'<div style="margin-bottom: 20px;">{note}</div>'
    head = m.group("head").strip()
    body = m.group("body").strip()
    # Qt's rich-text engine ignores margin-bottom on <li>, so the separation
    # BETWEEN notes has to live on the last block INSIDE each one -- otherwise
    # items end up packed tighter than the gap within a single item, which
    # reads backwards. Keep the headline tight to its own detail, and put the
    # breathing room after the detail.
    out = (f'<div style="font-weight: 600; margin-top: 0; '
           f'margin-bottom: 1px;">{head}</div>')
    if body:
        # No inline colour: the QTextBrowser stylesheet owns the theme-aware
        # foreground, and an inline `color:` here is exactly what once made
        # the notes unreadable in light mode.
        out += (f'<div style="margin-top: 0; margin-bottom: 20px;">'
                f'{body}</div>')
    return out


def get_changelog_html(versions: list[dict] | None = None) -> str:
    """Generate HTML changelog from version data.

    Body text colour is intentionally NOT hardcoded — the wrapping
    QTextBrowser sets a theme-aware foreground colour via its
    stylesheet (dark text on light theme, light text on dark theme).
    Inline ``color:`` declarations override that stylesheet, which
    is what caused the unreadable washed-out bullets in light mode.

    Spacing matters as much as content here: the notes are long, and with
    3px between items and no line-height they rendered as one continuous
    wall of text (reported 2026-07-12). Each note now gets a headline line,
    a detail line, generous leading, and real separation from its neighbour.
    """
    entries = versions or CHANGELOG
    lines = ['<div style="font-family: Segoe UI, sans-serif;">']
    for i, entry in enumerate(entries):
        if i:
            # Visual break between releases when showing the full history.
            lines.append(
                '<hr style="border: 0; border-top: 1px solid #3A4150; '
                'margin: 26px 0 22px 0;" />')
        lines.append(
            f'<h3 style="color: #D4A43C; margin-top: 0; margin-bottom: 14px;">'
            f'v{entry["version"]} &mdash; {entry["date"]}</h3>'
        )
        # line-height is a Qt-rich-text-supported property and is what turns
        # the dense paragraphs into something readable.
        lines.append(
            '<ul style="margin-top: 0; margin-bottom: 8px; '
            'line-height: 150%;">')
        for note in entry["notes"]:
            lines.append(
                f'<li style="line-height: 150%;">{_render_note(note)}</li>')
        lines.append('</ul>')
    lines.append('</div>')
    return "\n".join(lines)


def get_latest_notes_html() -> str:
    """Get HTML for just the latest version's notes."""
    if not CHANGELOG:
        return ""
    return get_changelog_html([CHANGELOG[0]])


class PatchNotesDialog(MessageBoxBase):
    """Dialog showing patch notes — either latest or full history."""

    def __init__(self, parent=None, latest_only: bool = False):
        super().__init__(parent)
        version = CHANGELOG[0]["version"] if CHANGELOG else "?"

        if latest_only:
            self.titleLabel = SubtitleLabel(tr("changelog.whats_new", version=version))
        else:
            self.titleLabel = SubtitleLabel(tr("changelog.patch_notes"))
        self.viewLayout.addWidget(self.titleLabel)

        if latest_only:
            header = BodyLabel(tr("changelog.updated", version=version))
            font = header.font()
            font.setPixelSize(15)
            font.setBold(True)
            header.setFont(font)
            self.viewLayout.addWidget(header)

        from qfluentwidgets import isDarkTheme
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        if isDarkTheme():
            browser.setStyleSheet(
                "QTextBrowser { background: #1C2028; color: #E2E8F0; "
                "border: 1px solid #2D3340; border-radius: 6px; "
                "padding: 16px; }")
        else:
            browser.setStyleSheet(
                "QTextBrowser { background: #FAFBFC; color: #1A202C; "
                "border: 1px solid #E2E8F0; border-radius: 6px; "
                "padding: 16px; }")
        if latest_only:
            browser.setHtml(get_latest_notes_html())
        else:
            browser.setHtml(get_changelog_html())
        self.viewLayout.addWidget(browser)

        # Override default buttons
        self.yesButton.setText(tr("main.close"))
        self.cancelButton.hide()

        # Scale with the window rather than sitting at a fixed 560x350 sliver.
        # Same approach devCKVargas asked for on the preset picker (#184): a
        # floor so it stays usable on a small window, a share of the parent so
        # a big monitor gets a big dialog, and a ceiling so the lines don't
        # stretch to an unreadable length on an ultrawide.
        w, h = self._sized_to(parent)
        self.widget.setMinimumWidth(w)
        browser.setMinimumHeight(h)

    @staticmethod
    def _sized_to(parent) -> tuple[int, int]:
        """(width, height) for the dialog, given the parent window.

        Pure and static so the sizing rule is testable without a window.
        """
        floor_w, floor_h = 760, 460
        ceil_w, ceil_h = 1040, 760
        pw = parent.width() if parent is not None else 0
        ph = parent.height() if parent is not None else 0
        width = max(floor_w, min(ceil_w, int(pw * 0.66))) if pw else floor_w
        height = max(floor_h, min(ceil_h, int(ph * 0.58))) if ph else floor_h
        return width, height
