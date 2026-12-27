## What's New in v98

- **PinOne & DragonRise USB detection on macOS 26/27**: Fixed USB controller detection in the PinOne SDL Patch tool on macOS 26 (Tahoe) and newer, where `system_profiler SPUSBDataType` no longer returns USB devices. VPX Manager now falls back to `SPUSBHostDataType` and `ioreg` so connected PinOne Ultra, original PinOne, and DragonRise encoders are detected reliably.

## What's New in v97

- **PinOne SDL Patch on newer VPX builds**: The PinOne SDL Patch tool now verifies the Mach-O code payload before Apple's code signature, so newer VPX 10.9 Release Candidate builds (like RC4) that re-sign the same SDL 3.4.22 library are recognized and patchable automatically.

- **Automatic PinOne refresh after VPX updates**: Installing, updating, rolling back, or removing VPX Standalone in VPX Manager now immediately refreshes the PinOne SDL Patch card and drawer so it reflects the new VPX build's stock SDL library right away.

## What's New in v96

- **Head Tracking updates on macOS**: Fixed Head Tracking 0.0.55+ installation and updates on macOS, where the upstream release tarball now includes a `headtracking-demo` symlink alongside `Headtracking Demo.app`.

- **VPMU 1.4.2 & 1.4.3 games and families**: Wired up **Beetlejuice** (`.beetlejuice`), **Texas Chainsaw Massacre** (plain `.pkg` with no passphrase prompt), **Galactic Tank Force** (Python 3.14 / root `game/` layout), **Looney Tunes** (`.looney`), **Labyrinth** (Barrels of Fun, `.fun`), and **Alien 4.0** (Pinball Brothers, `.iso`). All quarantined sets are now cleared from the game database.

## What's New in v95

- **Bride of Pinbot 2.0**: The VPMU tool now builds Dutch Pinball's Bride of Pinbot 2.0. Its updates hold only the files that changed, and the set can take the rest from a copy of a cabinet's game files or from the full version 1.16 update, whichever you have.

- **A sturdier game database**: The daily database update now takes new VPMU games in stride. A game shaped in a way this version does not know yet no longer holds up the update: it waits, named in the Tools page, and every other game keeps flowing. Texas Chainsaw Massacre (Spooky Pinball) arrived in the database this way.

## What's New in v94

- **Three more VPMU games**: The VPMU tool now builds sets for The Big Lebowski (Dutch Pinball), Halloween, and Ultraman (Spooky Pinball), the games VPMU 1.4.0 added. The setup wizard and Tools page name Dutch Pinball alongside the other families.

- **Passphrases for the PinHeck games**: Halloween and Ultraman updates are encrypted with a passphrase rather than a key. Their key field asks for the passphrase and accepts it exactly as typed, capitals and all. As always, it is used for the build only and never saved.

- **Big Lebowski cabinet files**: A Big Lebowski update carries only the files that changed. If a zip of the cabinet's game files sits in the table folder, the build finds it on its own and takes the remaining game files from it, so the set comes out complete.

## What's New in v93

- **Sets and building for every VPMU family**: The VPMU tool now covers all five families VPMU supports: Spike 1 and Spike 2, Chicago Gaming, Pedretti Gaming, Spooky Pinball, and American Pinball. Sets for every family build in the manager from the game software you supply, including card images, .code packages, and the newer Spooky package formats.

- **Keys and build parts, out in the open**: Some game updates are encrypted. When a set needs a key, the Add and Edit Table pages ask for it beside the set, use it for that build only, and never save it. When a build needs parts VPMU does not ship, the manager says what would be downloaded and asks first; cancelling downloads nothing and stops the build.

- **Key entry matches VPMU 1.3.0**: Keys are accepted in the same forms VPMU 1.3.0 accepts, including spaced and comma-separated hex, with the same guidance wording.

- **Tables recognized across all families**: The tables list and detail view recognize tables for every family, including Spooky and American Pinball tables that start VPMU themselves with no system script. An original game wired for PinMAME is never mistaken for its remake.

- **Script patcher patterns for the new families**: The patcher writes the right VPMU start for each family, covering the Chicago Gaming sets, the WPC and System 11 remakes, and the Pedretti kits, and it leaves tables that are already correct untouched.

- **Per-game display layouts**: Tables for the new families get a display layout matched to their game, including the two-screen games (FunHouse 2.0, Houdini, and Scooby-Doo).

- **A game database that keeps up**: The database moves to a new format built for change. When VPMU adds a game type this version does not know yet, database updates keep working for every table it does know, and the Tools page names any sets that are waiting on a newer VPX Manager instead of passing over them silently.

- **Setup guide wording**: The setup wizard's VPMU section now names all five families it covers.

- **WWE WrestleMania video key**: One Spike 1 set's LCD videos need a key file beside the set. When that file is missing or does not hold a key, the table's detail card offers a video key field and writes the key beside the set; it is not stored anywhere else.

## What's New in v92

- **Sets database download hardened**: When the manager fetches the Spike sets database, it now validates every redirect before following it, the same protection the plugin catalog download got in v91. A download steered to an unexpected address is refused instead of followed.

## What's New in v91

- **No more automatic script sidecars**: Adding a table, or replacing a table file, no longer creates a .vbs sidecar next to the table. VPX reads the script from inside the table file, and the VBS Manager tool is still there whenever you want a sidecar on purpose.
- **Your edited scripts are safe**: If a table's sidecar differs from the script inside the table (an override, or a script you edited yourself), the manager never replaces or deletes it, including during a table update.
- **PuP Pack tables update cleanly**: When you replace the table file on a PuP Pack table, the script is regenerated from the new table and PuP support is switched back on in it, so a table update no longer leaves the old version's script running the new table.
- **Linux update check fixed**: The built-in update check now counts only real version releases, so helper releases published alongside the app can no longer trigger a false "update available" prompt.
- **macOS 12 is now the minimum**: The app requires macOS 12 (Monterey) or newer, the same floor the automatic updater has always needed.
- **Script patcher updated for current VPMU support**: The Spike script patcher now writes the current VPMU controller start, so newly patched tables skip the per-launch notice suggesting a script update. Tables patched the old way upgrade cleanly when patched again, and tables already using the new start are recognized as done.
- **Small hardening**: The PinOne tool's routes now only exist on macOS hosts, where the tool works, and plugin catalog downloads validate redirects before following them.

## What's New in v90

- **Fixed Backglass Companion & Settings display matching on macOS**: Backglass Companion now reads real macOS monitor names via AppKit `NSScreen.localizedName()` (instead of SDL2 2.28's numeric `'0'`/`'1'`/`'2'` fallback names) and Settings matches saved Cabinet Display Profile roles by monitor name first rather than index placeholders—preventing Backglass/DMD swaps and false standby.
- **VPMU multi-platform upgrade**: Renamed the tool and catalog entry to **VPMU** (covering Stern Spike 1 & Spike 2, Chicago Gaming, and Pedretti Gaming, while clearly noting Spike 3 is not supported yet), integrated headless `VPMU --build` CLI staging for Chicago Gaming & Pedretti ROM packages (`.code`, `.img`, `.7z`, `.raw`, `.iso`, `.spk`, `.zip`), updated Add & Edit Table ROM slots with platform-aware guidance, switched the GitHub database sync to daily, and chained automatic database checks after VPMU updates.

## What's New in v89

- **Reliable Backglass Companion monitor locking**: Matches your configured backglass display by live SDL2 display name first (surviving macOS monitor index swaps and resolution changes), with resolution tiebreaking for duplicate names and clean standby mode if the backglass monitor is disconnected instead of covering the playfield.
- **Reordered & grouped Tools menu**: Organized tools into three responsive, theme-matched labeled sections (**Core Apps & ES-DE**, **Table & File Tools**, and **Add-ons & Hardware**) that automatically hide empty sections for uninstalled or platform-hidden plugins.
- **Improved macOS Auto-Focus ES-DE**: Uses AppKit PID activation with `lsappinfo` frontmost verification across startup, Backglass Companion launch, and post-Visual Pinball exit—strictly gated on the menu bar toggle, without requiring macOS Accessibility permissions or stealing focus when you switch apps.
- **Reliable macOS background cursor hiding**: Sets macOS's `SetsCursorInBackground` connection property and logs hide/restore events so **Hide Cursor While Playing** works reliably from the background without third-party helpers.

## What's New in v88

- **Aligned with VPMU 1.2.16**: VPMU 1.2.16 moved the Spike 2 and CGC system scripts inside the plugin, and tables now start it by making the plugin's controller directly. The table converter writes that new start, so converted tables no longer get VPMU's update notice each time they launch.
- **New-style tables recognized**: The Spike (VPMU) tool now recognizes tables that already use the new controller start as wired for VPMU, alongside tables using the older form.
- Tables converted by earlier versions keep working under VPMU 1.2.16 with no changes needed.

## What's New in v87

- **First Automatic Update**: This release is delivered through the new macOS updater. If you are running v86, pick **Check for Updates...** in the menu bar and v87 downloads, verifies, and installs itself. No manual download needed.
- No other changes in this release. Everything from v86 is included, including the PupPack Manager small screen fix and the corrected update key.
