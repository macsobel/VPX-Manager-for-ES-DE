import io
import logging
import os
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
import platform
import sys

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, File, UploadFile
# pyrefly: ignore [missing-import]
from pydantic import BaseModel

from backend.core.config import config
from backend.core.utils import get_clean_env
from backend.services.pac_service import (
    KEY_HELP_URL,
    convert_rows,
    is_valid_key,
    mask_key,
    scan_tables,
)
from backend.services.spike_service import (
    convert_table,
    place_set,
    run_spike_pipeline,
    table_spike_status,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools", tags=["tools"])

# ── NVRAM Repository Logic ──────────────────────────────────────────


def get_nvram_repo_dir() -> Path:
    return Path(config.support_dir) / "nvrams"


def ensure_nvram_repo():
    get_nvram_repo_dir().mkdir(parents=True, exist_ok=True)


@router.post("/nvram/upload")
async def upload_nvram(file: UploadFile = File(...)):
    """Uploads .nv files or a .zip containing .nv files to the master repository."""
    ensure_nvram_repo()

    filename = file.filename or "unknown"
    content = await file.read()
    added_count = 0

    if filename.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                for zip_info in zf.infolist():
                    if zip_info.filename.lower().endswith(".nv"):
                        # Extract just the file name without directories
                        nv_filename = Path(zip_info.filename).name
                        if nv_filename:
                            target_path = get_nvram_repo_dir() / nv_filename
                            with zf.open(zip_info) as source, open(
                                target_path, "wb"
                            ) as target:
                                shutil.copyfileobj(source, target)
                            added_count += 1
            return {"success": True, "added": added_count}
        except zipfile.BadZipFile:
            return {"success": False, "error": "Invalid zip file."}
        except Exception as e:
            return {"success": False, "error": f"Failed to extract zip: {e}"}

    elif filename.lower().endswith(".nv"):
        try:
            target_path = get_nvram_repo_dir() / filename
            with open(target_path, "wb") as f:
                f.write(content)
            return {"success": True, "added": 1}
        except Exception as e:
            return {"success": False, "error": f"Failed to save .nv file: {e}"}

    return {
        "success": False,
        "error": "Unsupported file type. Please upload .nv or .zip files.",
    }


@router.get("/nvram/list")
async def list_nvrams():
    """List all .nv files in the master repository."""
    repo_dir = get_nvram_repo_dir()
    if not repo_dir.exists():
        return {"files": []}

    files = []
    try:
        # Use rglob to be recursive in case of nested folders from zip uploads
        for f in repo_dir.rglob("*.nv"):
            if f.is_file():
                files.append(f.name)

        # Sort and return
        files = sorted(list(set(files)))  # deduplicate just in case
        logger.info(f"NVRAM Repo Scan: Found {len(files)} files in {repo_dir}")
        return {"files": files}
    except Exception as e:
        logger.error(f"Failed to list NVRAM repository: {e}")
        return {"files": [], "error": str(e)}


@router.delete("/nvram/{filename}")
async def delete_nvram(filename: str):
    """Delete a file from the master repository."""
    repo_dir = get_nvram_repo_dir()
    # Support subdirectories if any, but usually they are flat
    file_path = repo_dir / filename
    if file_path.exists():
        try:
            file_path.unlink()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}
    return {"success": False, "error": "File not found"}


@router.delete("/nvram/all/delete")
async def delete_all_nvrams():
    """Delete all files from the master repository."""
    repo_dir = get_nvram_repo_dir()
    if not repo_dir.exists():
        return {"success": True, "count": 0}

    try:
        count = 0
        for f in repo_dir.rglob("*.nv"):
            if f.is_file():
                f.unlink()
                count += 1
        return {"success": True, "count": count}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/nvram/install")
async def install_nvrams():
    """Bulk install NVRAMs from repo to matching table folders."""
    import backend.core.database as db
    from backend.services.vpx_parser import VPXParser

    repo_dir = get_nvram_repo_dir()
    if not repo_dir.exists():
        return {"success": False, "error": "NVRAM repository does not exist."}

    repo_files = {
        f.name.lower(): f
        for f in repo_dir.iterdir()
        if f.is_file() and f.suffix.lower() == ".nv"
    }
    if not repo_files:
        return {"success": False, "error": "NVRAM repository is empty."}

    tables = await db.get_tables(limit=2000)  # Get all tables
    installed_count = 0
    failures = []

    for table in tables:
        try:
            folder_path = Path(table["folder_path"])
            if not folder_path.exists():
                continue

            # Identify ROMs for this table
            vpx_path = folder_path / table["filename"]
            if not vpx_path.exists():
                continue

            # detect_rom returns the most likely ROM name as a string
            rom_name = VPXParser.detect_rom(vpx_path, vps_id=table.get("vps_id"))
            if not rom_name:
                continue

            nv_filename = f"{rom_name.lower()}.nv"
            if nv_filename in repo_files:
                # Target: <table_dir>/pinmame/nvram/<rom>.nv
                nv_dest_dir = folder_path / "pinmame" / "nvram"
                nv_dest_dir.mkdir(parents=True, exist_ok=True)

                # Copy with original case from repo if possible, though .nv is usually lowercase
                shutil.copy2(
                    repo_files[nv_filename], nv_dest_dir / repo_files[nv_filename].name
                )
                installed_count += 1
        except Exception as e:
            failures.append(f"Error installing for {table['display_name']}: {str(e)}")

    return {"success": True, "installed": installed_count, "failures": failures}


# ── ES-DE Integration Logic ──────────────────────────────────────────


class ESDEIntegrationResponse(BaseModel):
    success: bool
    message: str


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


@router.post("/esde-integration")
async def apply_esde_integration():
    """Configures ES-DE to work with VPX-Manager for both launch and backglass support."""
    try:
        is_linux = sys.platform != "darwin"
        esde_dir = get_esde_dir()
        
        logger.info(f"Applying ES-DE integration in: {esde_dir}")
        
        # Ensure directories exist
        esde_scripts_dir = esde_dir / "scripts"
        esde_scripts_dir.mkdir(parents=True, exist_ok=True)
        (esde_dir / "custom_systems").mkdir(parents=True, exist_ok=True)
        
        # New event script directories
        start_script_dir = esde_scripts_dir / "emulationstation-start"
        exit_script_dir = esde_scripts_dir / "emulationstation-exit"
        game_select_dir = esde_scripts_dir / "game-select"
        
        for d in [start_script_dir, exit_script_dir, game_select_dir]:
            d.mkdir(parents=True, exist_ok=True)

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
        with open(start_script_path, "w") as f:
            f.write(start_script_content)
        os.chmod(start_script_path, os.stat(start_script_path).st_mode | stat.S_IEXEC)

        # 2. emulationstation-exit script (Kill Backglass)
        exit_script_path = exit_script_dir / "vpx_backglass_stop.sh"
        exit_script_content = """#!/bin/bash
# Kill VPX Backglass Companion when ES-DE exits
pkill -f "--backglass"
"""
        with open(exit_script_path, "w") as f:
            f.write(exit_script_content)
        os.chmod(exit_script_path, os.stat(exit_script_path).st_mode | stat.S_IEXEC)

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
        with open(bg_script_path, "w") as f:
            f.write(bg_script_content)

        st = os.stat(bg_script_path)
        os.chmod(bg_script_path, st.st_mode | stat.S_IEXEC)

        # "Focus ES-DE" setting bridge: the generated launch script is bash
        # and cannot read the JSON config, so it checks for a flag file whose
        # presence mirrors the saved setting. Reconcile it here as well as on
        # toggle/startup so the two can never drift apart.
        from backend.services.esde_focus_service import sync_focus_flag

        focus_flag_path = sync_focus_flag()

        vpx_path = config.vpx_standalone_app_path

        # We need the binary path to call it directly so bash waits for it to exit
        if vpx_path.endswith(".app"):
            # If they provided an .app path, try to guess the binary inside
            vpx_bin = vpx_path + "/Contents/MacOS/VPinballX_BGFX"
        else:
            vpx_bin = vpx_path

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

        # Focus logic for macOS using osascript
        macos_focus_logic = f"""
# Bring ES-DE back to the front only on macOS, and only when "Focus ES-DE"
# is enabled in VPX Manager (flag file: {focus_flag_path}).
if [ "$(uname)" = "Darwin" ] && [ -f "{focus_flag_path}" ]; then
osascript <<'EOF'
tell application "System Events"
    try
        set frontmost of process "ES-DE" to true
    on error
        try
            set frontmost of process "EmulationStation Desktop Edition" to true
        on error
            try
                tell application "ES-DE" to activate
            end try
        end try
    end try
end tell
EOF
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
        with open(script_path, "w") as f:
            f.write(script_content)

        # Make script executable
        st = os.stat(script_path)
        os.chmod(script_path, st.st_mode | stat.S_IEXEC)

        # Remove quarantine flag (macOS only)
        if not is_linux:
            subprocess.run(
                ["xattr", "-d", "com.apple.quarantine", str(script_path)],
                stderr=subprocess.DEVNULL,
                check=False,
                env=get_clean_env()
            )

        # 2. Ensure tables directory exists
        tables_dir = Path(config.expanded_tables_dir)
        if not tables_dir.exists():
            try:
                tables_dir.mkdir(parents=True, exist_ok=True)
                logger.info(f"Created missing tables directory: {tables_dir}")
            except Exception as e:
                logger.warning(f"Could not create tables directory {tables_dir}: {e}")

        legacy_systeminfo = tables_dir / "systeminfo.txt"
        if legacy_systeminfo.exists():
            try:
                legacy_systeminfo.unlink()
            except Exception as e:
                logger.warning(f"Could not remove legacy systeminfo.txt: {e}")

        # 3. Setup es_find_rules.xml to point the %EMULATOR_VISUAL-PINBALL% variable to our script
        # esde_dir already set above
        custom_systems_dir = esde_dir / "custom_systems"
        custom_systems_dir.mkdir(parents=True, exist_ok=True)

        find_rules_file = custom_systems_dir / "es_find_rules.xml"
        if find_rules_file.exists():
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            fr_tree = ET.parse(find_rules_file, parser=parser)
            fr_root = fr_tree.getroot()
        else:
            fr_root = ET.Element("ruleList")
            fr_tree = ET.ElementTree(fr_root)

        # Add or update VISUAL-PINBALL rule
        vp_rule = None
        for emu in fr_root.findall("emulator"):
            if emu.get("name") == "VISUAL-PINBALL":
                vp_rule = emu
                break

        if vp_rule is None:
            vp_rule = ET.SubElement(fr_root, "emulator", name="VISUAL-PINBALL")

        # Check if staticpath rule for our script exists
        rule_exists = False
        for rule in vp_rule.findall("rule"):
            if rule.get("type") == "staticpath":
                for entry in rule.findall("entry"):
                    if entry.text == str(script_path):
                        rule_exists = True
                        break

        if not rule_exists:
            new_rule = ET.SubElement(vp_rule, "rule", type="staticpath")
            ET.SubElement(new_rule, "entry").text = str(script_path)

        fr_tree.write(find_rules_file, encoding="utf-8", xml_declaration=True)

        # 4. Modify ES-DE custom_systems.xml
        xml_file = custom_systems_dir / "custom_systems.xml"

        # Read existing XML or create new
        if xml_file.exists():
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            tree = ET.parse(xml_file, parser=parser)
            root = tree.getroot()
        else:
            root = ET.Element("systemList")
            tree = ET.ElementTree(root)

        vpinball_system = None
        for system in root.findall("system"):
            name = system.find("name")
            if name is not None and name.text == "vpinball":
                vpinball_system = system
                break

        if vpinball_system is not None:
            # Update root command
            command_elem = vpinball_system.find("command")
            if command_elem is None:
                command_elem = ET.SubElement(vpinball_system, "command")
            command_elem.set("label", "Visual Pinball X (Script)")
            command_elem.text = "%EMULATOR_VISUAL-PINBALL% %ROM%"

            # For Linux, we ensure the emulators block is present and correct
            if is_linux:
                emulators = vpinball_system.find("emulators")
                if emulators is None:
                    emulators = ET.SubElement(vpinball_system, "emulators")
                
                # Check if VISUAL-PINBALL emulator exists
                vp_emu = None
                for emu in emulators.findall("emulator"):
                    if emu.get("name") == "VISUAL-PINBALL":
                        vp_emu = emu
                        break
                
                if vp_emu is None:
                    vp_emu = ET.SubElement(emulators, "emulator", name="VISUAL-PINBALL")
                
                # Ensure rules block exists
                rules = vp_emu.find("rules")
                if rules is None:
                    rules = ET.SubElement(vp_emu, "rules")
                
                # Check if staticpath rule exists
                rule_exists = False
                for rule in rules.findall("rule"):
                    if rule.get("type") == "staticpath":
                        for entry in rule.findall("entry"):
                            if entry.text == str(script_path):
                                rule_exists = True
                                break
                
                if not rule_exists:
                    new_rule = ET.SubElement(rules, "rule", type="staticpath")
                    ET.SubElement(new_rule, "entry").text = str(script_path)
            else:
                # macOS logic: Remove old emulators block to use root command fallback
                emulators = vpinball_system.find("emulators")
                if emulators is not None:
                    vpinball_system.remove(emulators)
        else:
            # Create new system
            new_system = ET.SubElement(root, "system")
            ET.SubElement(new_system, "name").text = "vpinball"
            ET.SubElement(new_system, "fullname").text = "Visual Pinball"
            ET.SubElement(new_system, "path").text = str(config.expanded_tables_dir)
            ET.SubElement(new_system, "extension").text = ".vpx .VPX"
            cmd = ET.SubElement(new_system, "command")
            cmd.set("label", "Visual Pinball X (Script)")
            cmd.text = "%EMULATOR_VISUAL-PINBALL% %ROM%"

            if is_linux:
                emulators = ET.SubElement(new_system, "emulators")
                vp_emu = ET.SubElement(emulators, "emulator", name="VISUAL-PINBALL")
                rules = ET.SubElement(vp_emu, "rules")
                new_rule = ET.SubElement(rules, "rule", type="staticpath")
                ET.SubElement(new_rule, "entry").text = str(script_path)

            ET.SubElement(new_system, "platform").text = "vpinball"
            ET.SubElement(new_system, "theme").text = "vpinball"

        tree.write(xml_file, encoding="utf-8", xml_declaration=True)

        # 5. Pre-set the preferred emulator without UI by modifying es_settings.xml
        # Check both the root and the settings/ subfolder (used in ~/ES-DE)
        for settings_path in [
            esde_dir / "es_settings.xml",
            esde_dir / "settings" / "es_settings.xml",
        ]:
            if settings_path.exists():
                try:
                    with open(settings_path, "r", encoding="utf-8") as f:
                        lines = f.readlines()

                    new_lines = []
                    found_scripts = False
                    found_browsing = False
                    found_emu = False

                    for line in lines:
                        if 'name="CustomEventScripts"' in line:
                            new_lines.append('    <bool name="CustomEventScripts" value="true" />\n')
                            found_scripts = True
                        elif 'name="CustomEventScriptsBrowsing"' in line:
                            new_lines.append('    <bool name="CustomEventScriptsBrowsing" value="true" />\n')
                            found_browsing = True
                        elif 'name="AlternativeEmulator_vpinball"' in line:
                            new_lines.append('    <string name="AlternativeEmulator_vpinball" value="Visual Pinball X (Script)" />\n')
                            found_emu = True
                        elif '</settings>' in line:
                            # Insert missing settings before closing tag
                            if not found_scripts:
                                new_lines.append('    <bool name="CustomEventScripts" value="true" />\n')
                            if not found_browsing:
                                new_lines.append('    <bool name="CustomEventScriptsBrowsing" value="true" />\n')
                            if not found_emu:
                                new_lines.append('    <string name="AlternativeEmulator_vpinball" value="Visual Pinball X (Script)" />\n')
                            new_lines.append(line)
                        else:
                            new_lines.append(line)

                    # If </settings> was never found (rare), just append
                    if not any('</settings>' in l for l in new_lines):
                        if not found_scripts:
                            new_lines.append('<bool name="CustomEventScripts" value="true" />\n')
                        if not found_browsing:
                            new_lines.append('<bool name="CustomEventScriptsBrowsing" value="true" />\n')
                        if not found_emu:
                            new_lines.append('<string name="AlternativeEmulator_vpinball" value="Visual Pinball X (Script)" />\n')

                    with open(settings_path, "w", encoding="utf-8") as f:
                        f.writelines(new_lines)
                except Exception as e:
                    logger.warning(f"Could not update {settings_path}: {e}")

        # 6. Create flatten.txt in the ROMs directory
        flatten_file = tables_dir / "flatten.txt"
        if not flatten_file.exists():
            with open(flatten_file, "w") as f:
                f.write("")

        return ESDEIntegrationResponse(
            success=True, message="ES-DE Integration applied successfully."
        )
    except Exception as e:
        logger.error(f"Error applying ES-DE integration: {e}")
        return ESDEIntegrationResponse(success=False, message=str(e))

@router.post("/migrate-flat-layout")
async def migrate_flat_layout():
    """
    Migrates tables from a flat layout to a per-table-folder layout.
    It copies .vpx, .directb2s, .vbs, and .ini files into new folders.
    It also copies matching ROMs, altcolor, altsound, and nvram from the global_pinmame_dir.
    """
    from backend.services.vpx_parser import VPXParser
    
    tables_dir = Path(config.expanded_tables_dir)
    global_pinmame_dir = Path(config.expanded_global_pinmame_dir)
    
    if not tables_dir.exists():
        return {"success": False, "error": "Tables directory does not exist."}
        
    flat_vpx_files = [f for f in tables_dir.iterdir() if f.is_file() and f.suffix.lower() == ".vpx"]
    
    if not flat_vpx_files:
        return {"success": True, "migrated_count": 0, "message": "No flat tables found."}
        
    migrated_count = 0
    failures = []
    
    for vpx_file in flat_vpx_files:
        try:
            # Create subfolder based on the .vpx file name
            table_folder = tables_dir / vpx_file.stem
            table_folder.mkdir(parents=True, exist_ok=True)
            
            # Copy main table file
            shutil.copy2(vpx_file, table_folder / vpx_file.name)
            
            # Copy companion files from the same flat directory
            for ext in [".directb2s", ".vbs", ".ini", ".res"]:
                companion_file = tables_dir / f"{vpx_file.stem}{ext}"
                if companion_file.exists() and companion_file.is_file():
                    shutil.copy2(companion_file, table_folder / companion_file.name)
            
            # Try to detect ROM name to copy PinMAME files from global_pinmame_dir
            rom_name = VPXParser.detect_rom(vpx_file)
            
            if rom_name and global_pinmame_dir.exists():
                rom_name_lower = rom_name.lower()
                
                # 1. Copy ROM
                global_roms_dir = global_pinmame_dir / "roms"
                if global_roms_dir.exists():
                    rom_zip = global_roms_dir / f"{rom_name_lower}.zip"
                    if rom_zip.exists():
                        target_rom_dir = table_folder / "pinmame" / "roms"
                        target_rom_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(rom_zip, target_rom_dir / rom_zip.name)
                
                # 2. Copy NVRAM
                global_nvram_dir = global_pinmame_dir / "nvram"
                if global_nvram_dir.exists():
                    nv_file = global_nvram_dir / f"{rom_name_lower}.nv"
                    if nv_file.exists():
                        target_nv_dir = table_folder / "pinmame" / "nvram"
                        target_nv_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(nv_file, target_nv_dir / nv_file.name)
                        
                # 3. Copy AltColor
                global_altcolor_dir = global_pinmame_dir / "altcolor" / rom_name_lower
                if global_altcolor_dir.exists() and global_altcolor_dir.is_dir():
                    target_altcolor_dir = table_folder / "pinmame" / "altcolor" / rom_name_lower
                    if not target_altcolor_dir.exists():
                        shutil.copytree(global_altcolor_dir, target_altcolor_dir)
                
                # 4. Copy AltSound
                global_altsound_dir = global_pinmame_dir / "altsound" / rom_name_lower
                if global_altsound_dir.exists() and global_altsound_dir.is_dir():
                    target_altsound_dir = table_folder / "pinmame" / "altsound" / rom_name_lower
                    if not target_altsound_dir.exists():
                        shutil.copytree(global_altsound_dir, target_altsound_dir)
                        
            migrated_count += 1
        except Exception as e:
            logger.error(f"Failed to migrate {vpx_file.name}: {e}")
            failures.append(f"{vpx_file.name}: {str(e)}")
            
    return {
        "success": True, 
        "migrated_count": migrated_count,
        "failures": failures,
        "message": f"Successfully migrated {migrated_count} tables to per-table folders. Your original files have been left in place."
    }



# ── Pac2VNI Converter Logic ─────────────────────────────────────────
# Converts Pin2DMD .pac colorizations to pin2dmd.pal + pin2dmd.vni pairs
# with the vendored pac2vni (GPL-3.0, by KrakenByte). The decryption key
# is user-supplied, stored in config, and only ever returned masked.


class PacKeyUpdate(BaseModel):
    key: str = ""


class PacConvertRequest(BaseModel):
    ids: list = []


@router.get("/pac/key")
async def get_pac_key():
    """Report whether a PAC key is saved (never the key itself)."""
    return {
        "success": True,
        "key_set": bool(config.pac_key),
        "key_masked": mask_key(config.pac_key),
        "help_url": KEY_HELP_URL,
    }


@router.post("/pac/key")
async def set_pac_key(update: PacKeyUpdate):
    """Save (or clear, with an empty value) the PAC key in config."""
    from backend.core.config import save_config

    key = (update.key or "").strip()
    if key and not is_valid_key(key):
        return {
            "success": False,
            "error": "The key must be 32 hex characters.",
        }
    config.pac_key = key
    save_config(config)
    return {"success": True, "key_set": bool(key), "key_masked": mask_key(key)}


@router.get("/pac/scan")
async def scan_pac_files():
    """List unconverted .pac files in table altcolor folders."""
    items = scan_tables(config.expanded_tables_dir)
    return {"success": True, "items": items, "key_set": bool(config.pac_key)}


@router.post("/pac/convert")
async def convert_pac_files(req: PacConvertRequest):
    """Convert the selected scan rows; per-row results, batch never aborts."""
    results = convert_rows(config.expanded_tables_dir, config.pac_key, req.ids or [])
    converted = sum(1 for r in results if r.get("success"))
    return {"success": True, "results": results, "converted": converted}


# ── Spike / VPMU Logic ──────────────────────────────────────────────
# Recognizes Stern Spike 2 ROM sets and SD-card images in a table's
# folders, reports whether the table is wired for the VPMU plugin (or
# convertible with a vendored vpmu-patcher map), places built sets into
# pinmame/roms, and runs conversions. POST /spike/build runs the full
# pipeline (VPMU readiness check/repair, set build from an SD image via
# the in-repo set builder, placement, and conversion) — see
# spike_service.run_spike_pipeline.


class SpikePlaceSetRequest(BaseModel):
    table_id: int
    filename: str


class SpikeConvertRequest(BaseModel):
    table_id: int


class SpikeBuildRequest(BaseModel):
    table_id: int


async def _spike_table_folder(table_id: int):
    """Resolve a table_id to its folder, the tables.py way."""
    import backend.core.database as db

    table = await db.get_table(table_id)
    if not table or not table.get("folder_path"):
        return None
    return Path(table["folder_path"])


@router.get("/spike/status/{table_id}")
async def get_spike_status(table_id: int):
    """Spike/VPMU status for one table (wiring, required set, files)."""
    folder = await _spike_table_folder(table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return {"success": True, **table_spike_status(folder)}


@router.post("/spike/place-set")
async def place_spike_set(req: SpikePlaceSetRequest):
    """Move a built set zip from the table folder into pinmame/roms."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return place_set(folder, req.filename)


@router.post("/spike/convert")
async def convert_spike_table(req: SpikeConvertRequest):
    """Convert the table with the vendored vpmu-patcher (writes a copy)."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return convert_table(folder)


@router.post("/spike/build")
async def build_spike_table(req: SpikeBuildRequest):
    """Run the Spike pipeline: readiness, set build/place, conversion."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return run_spike_pipeline(folder)


# ── Spike set-database updates ──────────────────────────────────────
# The Tools page's "Stern game database" card: which database version
# (a YYYY-MM-DD date) is in use, whether it is the bundled copy or a
# downloaded update, when it was last checked, and a "Check now"
# button. Both endpoints are plain ``def`` so FastAPI runs them in a
# threadpool — the check is synchronous with a 5s fetch timeout, and
# the POST runs the very same check_for_update(force=True) the
# automatic startup check uses (one code path, two triggers).


@router.get("/sets-db/status")
def get_sets_db_status():
    """Set-database status for the Tools page (never raises)."""
    from backend.services.spike import db_update

    return db_update.current_db_info()


@router.post("/sets-db/check")
def check_sets_db_now():
    """Run the set-database update check now, ignoring the throttle."""
    from backend.services.spike import db_update

    outcome = db_update.check_for_update(force=True)
    return {"outcome": outcome, **db_update.current_db_info()}
