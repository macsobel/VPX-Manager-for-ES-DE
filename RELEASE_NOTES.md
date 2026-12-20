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
