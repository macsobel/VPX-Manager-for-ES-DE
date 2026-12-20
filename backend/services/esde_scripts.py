"""
ES-DE integration scripts — generation and upkeep.

The ES-DE integration writes four shell scripts into the user's ES-DE
directory (launch, backglass start/stop, game-select). Their contents
embed values from the saved settings: the manager executable path, the
VPX binary path (resolved exactly from the path the user picked — see
backend.services.vpx_binary), the tables directory, the backglass
screen index, and the ES-DE focus flag path.

apply_esde_integration (backend/routers/tools.py) writes them via
write_esde_scripts(). Because the values are baked in at generation
time, refresh_esde_scripts_if_present() regenerates them whenever a
relevant setting is saved (and once at startup): it only acts when the
integration was previously applied (the launch script exists), and it
rewrites a file only when its generated content actually changed.
"""

import logging
import os
import stat
import subprocess
import sys
from pathlib import Path

from backend.core.config import config
from backend.core.utils import get_clean_env
from backend.services.vpx_binary import resolve_vpx_binary

logger = logging.getLogger(__name__)


def get_esde_dir() -> Path:
    """Detects the active ES-DE data directory on Linux and macOS."""
    if sys.platform == "darwin":
        return Path.home() / ".emulationstation"
    
    # On Linux, check common locations in order of preference
    # 1. ~/ES-DE (Portable/Modern style)
    # 2. ~/.emulationstation (Legacy style)
    portable_dir = Path.home() / "ES-DE"
    legacy_dir = Path.home() / ".emulationstation"
    
    # If settings file exists in ES-DE, it's definitely the one
    if (portable_dir / "settings" / "es_settings.xml").exists():
        return portable_dir
    if legacy_dir.exists():
        return legacy_dir
    
    # Fallback to portable if it exists at all
    if portable_dir.exists():
        return portable_dir
        
    return legacy_dir


def _build_script_contents(esde_dir: Path) -> dict[Path, str]:
    """Generate the four ES-DE script contents from the current config."""
    is_linux = sys.platform != "darwin"
    esde_scripts_dir = esde_dir / "scripts"
    start_script_dir = esde_scripts_dir / "emulationstation-start"
    exit_script_dir = esde_scripts_dir / "emulationstation-exit"
    game_select_dir = esde_scripts_dir / "game-select"

    contents = {}
    script_path = esde_scripts_dir / "launch_vpinball.sh"

    # Path to this executable
    this_exe = sys.executable
    if getattr(sys, 'frozen', False):
        # If running as AppImage/bundled, use the actual executable
        manager_cmd = f'"{this_exe}"'
    else:
        # If running in dev mode
        manager_cmd = f'python3 "{Path(__file__).parents[2] / "main.py"}"'

    # Resolve backglass screen index from user's display config
    bg_screen_index = 1  # Fallback
    saved_displays = getattr(config, "displays", [])
    bg_display = next((d for d in saved_displays if d.get("role") == "Backglass"), None)
    if bg_display and "index" in bg_display:
        bg_screen_index = bg_display["index"]

    # 1. emulationstation-start script (Launch Backglass)
    start_script_path = start_script_dir / "vpx_backglass_start.sh"
    start_script_content = f"""#!/bin/bash
# Launch VPX Backglass Companion when ES-DE starts
if [ "$(uname)" = "Linux" ]; then
    env -u LD_LIBRARY_PATH -u APPDIR {manager_cmd} --backglass {bg_screen_index} &
else
    {manager_cmd} --backglass {bg_screen_index} &
fi
"""
    contents[start_script_path] = start_script_content

    # 2. emulationstation-exit script (Kill Backglass)
    exit_script_path = exit_script_dir / "vpx_backglass_stop.sh"
    exit_script_content = """#!/bin/bash
# Kill VPX Backglass Companion when ES-DE exits
pkill -f "--backglass"
"""
    contents[exit_script_path] = exit_script_content

    # 3. game-select script (existing logic)
    bg_script_path = game_select_dir / "vpx_backglass.sh"

    bg_script_content = """#!/bin/bash
# VPX Backglass Companion - Event Trigger
# This script is called by ES-DE when a user selects a game.
# Parameters: $1=ROM path, $2=game name, $3=system name, $4=system full name

if [ "$3" = "vpinball" ]; then
    rom_filename=$(basename "$1")
    echo "${rom_filename%.*}" > /tmp/vpx_backglass_current_game.txt
else
    rm -f /tmp/vpx_backglass_current_game.txt
fi
"""
    contents[bg_script_path] = bg_script_content

    # "Focus ES-DE" setting bridge: the generated launch script is bash
    # and cannot read the JSON config, so it checks for a flag file whose
    # presence mirrors the saved setting. Reconcile it here as well as on
    # toggle/startup so the two can never drift apart.
    from backend.services.esde_focus_service import sync_focus_flag

    focus_flag_path = sync_focus_flag()

    # We need the binary path to call it directly so bash waits for it
    # to exit. The exact name comes from the path the user picked in
    # Settings (the bundle's Info.plist / Contents/MacOS), never from
    # the vpx_use_flavor setting.
    vpx_bin = str(resolve_vpx_binary())

    _linux_focus_body = """
# Bring ES-DE back to the front on Linux after VPX exits.
# Strategy 1 (preferred): PID-based focus — immune to window title changes.
# Strategy 2 (fallback): WM_CLASS and title name matching.
sleep 1
_esde_focused=0

# Find ES-DE's PID using the stable binary name. The binary is always "es-de"
# regardless of version, even if the window title changes (e.g. "ES-DE 3.x.x").
_esde_pid=$(pgrep -x "es-de" 2>/dev/null | head -1)
[ -z "$_esde_pid" ] && _esde_pid=$(pgrep -x "emulationstation" 2>/dev/null | head -1)

for _attempt in 1 2 3; do
    # ── PID-based focus (most reliable) ──────────────────────────────────
    if [ -n "$_esde_pid" ]; then
        if command -v wmctrl >/dev/null 2>&1; then
            # Map PID to window ID, then activate by ID (not by name)
            _wid=$(wmctrl -l -p 2>/dev/null | awk -v pid="$_esde_pid" '$3==pid {print $1; exit}')
            if [ -n "$_wid" ]; then
                wmctrl -i -a "$_wid" 2>/dev/null && _esde_focused=1 && break
            fi
        fi
        if command -v xdotool >/dev/null 2>&1; then
            _wid=$(xdotool search --onlyvisible --pid "$_esde_pid" 2>/dev/null | head -1)
            if [ -n "$_wid" ]; then
                xdotool windowactivate --sync "$_wid" 2>/dev/null
                xdotool windowfocus --sync "$_wid" 2>/dev/null
                _esde_focused=1
                break
            fi
        fi
    fi

    # ── Name/class-based fallback ─────────────────────────────────────────
    if command -v wmctrl >/dev/null 2>&1; then
        # wmctrl -a does substring title match; -x does WM_CLASS match.
        # WM_CLASS "es-de" is stable even when the title includes a version string.
        wmctrl -x -a "es-de" 2>/dev/null && _esde_focused=1 && break
        wmctrl -a "ES-DE" 2>/dev/null && _esde_focused=1 && break
        wmctrl -a "EmulationStation" 2>/dev/null && _esde_focused=1 && break
    fi
    if command -v xdotool >/dev/null 2>&1; then
        _wid=$(xdotool search --onlyvisible --classname "es-de" 2>/dev/null | head -1)
        [ -z "$_wid" ] && _wid=$(xdotool search --onlyvisible --name "ES-DE" 2>/dev/null | head -1)
        [ -z "$_wid" ] && _wid=$(xdotool search --onlyvisible --name "EmulationStation" 2>/dev/null | head -1)
        if [ -n "$_wid" ]; then
            xdotool windowactivate --sync "$_wid" 2>/dev/null
            xdotool windowfocus --sync "$_wid" 2>/dev/null
            _esde_focused=1
            break
        fi
    fi
    sleep 1
done
if [ "$_esde_focused" -eq 1 ]; then
    echo "Restored ES-DE focus."
else
    echo "WARNING: Could not restore ES-DE focus. Install wmctrl or xdotool for automatic focus management."
fi
"""

    # Only restore focus when the manager's "Focus ES-DE" option is
    # enabled. The script cannot read the JSON config, so it checks for
    # the flag file the manager maintains in its support directory.
    linux_focus_logic = (
        f"""
# Restore ES-DE focus after VPX exits — only when "Focus ES-DE" is enabled
# in VPX Manager (flag file: {focus_flag_path}).
if [ -f "{focus_flag_path}" ]; then"""
        + _linux_focus_body
        + """fi
"""
    ) if is_linux else ""

    # Focus logic for macOS using LaunchServices (no Accessibility permission required)
    macos_focus_logic = f"""
# Bring ES-DE back to the front only on macOS, and only when "Focus ES-DE"
# is enabled in VPX Manager (flag file: {focus_flag_path}).
if [ "$(uname)" = "Darwin" ] && [ -f "{focus_flag_path}" ]; then
    for _attempt in 1 2 3; do
        sleep 0.4
        osascript -e 'if application "ES-DE" is running then activate application "ES-DE"' >/dev/null 2>&1 || true
        _front_pid=$(lsappinfo info -only pid "$(lsappinfo front 2>/dev/null)" 2>/dev/null | sed -n 's/.*pid = \\([0-9]*\\).*/\\1/p')
        _esde_pid=$(pgrep -x "ES-DE" 2>/dev/null | head -1)
        if [ -n "$_esde_pid" ] && [ "$_front_pid" = "$_esde_pid" ]; then
            break
        fi
    done
fi
""" if not is_linux else ""

    script_content = f"""#!/bin/bash
# Visual Pinball Launch Script for ES-DE
# Usage: launch_vpinball.sh "/path/to/table.vpx"

# Handle both calling conventions:
# ES-DE may pass: script.sh -play /path/to/table.vpx
# or simply:      script.sh /path/to/table.vpx
if [ "$1" = "-play" ]; then
    TABLE_PATH="$2"
else
    TABLE_PATH="$1"
fi

VP_BIN="{vpx_bin}"

# Linux-specific binary search fallback
if [ "$(uname)" != "Darwin" ]; then
    if ! command -v "$VP_BIN" >/dev/null 2>&1 && [ ! -f "$VP_BIN" ]; then
        echo "Searching for Visual Pinball binary..."
        # Try some common locations/names
        for fallback in "vpinballx" "VPinballX_Standalone" "$HOME/VPinballX_Standalone" "$HOME/vpinballx"; do
            if command -v "$fallback" >/dev/null 2>&1 || [ -f "$fallback" ]; then
                VP_BIN="$fallback"
                break
            fi
        done
    fi
fi

VP_DIR="$(dirname "$VP_BIN")"
TABLES_DIR="{config.expanded_tables_dir}"

# Ensure flatten.txt exists so ES-DE doesn't show subfolders
if [ ! -f "$TABLES_DIR/flatten.txt" ]; then
    touch "$TABLES_DIR/flatten.txt"
fi

# Check if the table file exists
if [ -z "$TABLE_PATH" ] || [ ! -f "$TABLE_PATH" ]; then
    echo "Error: Table file not found or empty: $TABLE_PATH"
    exit 1
fi

echo "Launching Visual Pinball with table: $(basename "$TABLE_PATH")"

# cd into the binary directory so it can find its relative dependencies
# Only if it's a path, otherwise stay here
if [ -d "$VP_DIR" ]; then
    cd "$VP_DIR" || exit 1
fi

# Focus logic for Linux to bring VPX to front when it starts
if [ "$(uname)" != "Darwin" ]; then
    (
        sleep 2
        if command -v wmctrl >/dev/null 2>&1; then
            wmctrl -a "Visual Pinball" || wmctrl -a "VPinballX"
        elif command -v xdotool >/dev/null 2>&1; then
            xdotool search --name "Visual Pinball" windowactivate || xdotool search --class "VPinballX" windowactivate
        fi
    ) &
fi

# Call binary directly — bash waits for it to exit before continuing
"$VP_BIN" -play "$TABLE_PATH"

echo "Visual Pinball has exited."
{linux_focus_logic}{macos_focus_logic}
echo "Script completed successfully."
"""
    contents[script_path] = script_content

    return contents


LAUNCH_SCRIPT_NAME = "launch_vpinball.sh"


def _write_script_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    # Remove the quarantine flag from the launch script (macOS only),
    # matching what the integration has always done.
    if sys.platform == "darwin" and path.name == LAUNCH_SCRIPT_NAME:
        subprocess.run(
            ["xattr", "-d", "com.apple.quarantine", str(path)],
            stderr=subprocess.DEVNULL,
            check=False,
            env=get_clean_env(),
        )


def write_esde_scripts(esde_dir: Path) -> Path:
    """Write all four ES-DE scripts (used by the integration endpoint).

    Returns the launch script path. Raises on failure, like the
    integration endpoint always has.
    """
    (esde_dir / "custom_systems").mkdir(parents=True, exist_ok=True)
    contents = _build_script_contents(esde_dir)
    for path, content in contents.items():
        _write_script_file(path, content)
    return esde_dir / "scripts" / LAUNCH_SCRIPT_NAME


def refresh_esde_scripts_if_present(esde_dir: Path | None = None) -> bool:
    """Regenerate the ES-DE scripts if settings drifted from their contents.

    Only acts when the integration was previously applied (the launch
    script exists) — never creates scripts for users who never opted
    in. Rewrites only files whose generated content changed. Never
    raises; returns True when at least one file was rewritten.
    """
    try:
        if esde_dir is None:
            esde_dir = get_esde_dir()
        launch_path = esde_dir / "scripts" / LAUNCH_SCRIPT_NAME
        if not launch_path.exists():
            return False
        contents = _build_script_contents(esde_dir)
        changed = False
        for path, content in contents.items():
            try:
                current = path.read_text() if path.exists() else None
            except Exception:
                current = None
            if current != content:
                _write_script_file(path, content)
                changed = True
        if changed:
            logger.info(
                f"Regenerated ES-DE scripts in {esde_dir} after a settings change."
            )
        return changed
    except Exception as e:
        logger.warning(f"Could not refresh ES-DE scripts: {e}")
        return False
