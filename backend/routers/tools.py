import io
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
import platform
import sys

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, File, Form, UploadFile
# pyrefly: ignore [missing-import]
from pydantic import BaseModel

from backend.core.config import config
from backend.core.utils import get_clean_env
from backend.services.colorization_service import (
    convert_colorizations,
    discover_pac_key,
    handle_drop,
    list_tables as list_colorization_tables,
    scan_colorizations,
    suggest_table,
)
from backend.services.esde_scripts import get_esde_dir, write_esde_scripts
from backend.services.pac_service import (
    KEY_HELP_URL,
    is_valid_key,
    mask_key,
)
from backend.services.job_store import JobConflictError, job_store
from backend.services.serum_service import helper_status as serum_helper_status
from backend.services.spike_service import (
    check_spike1_readiness,
    convert_table,
    place_set,
    run_spike_pipeline,
    set_video_key,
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
            safe_name = Path(filename).name
            if not safe_name:
                return {"success": False, "error": "Invalid filename."}
            target_path = get_nvram_repo_dir() / safe_name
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
    repo_dir = get_nvram_repo_dir().resolve()
    safe_name = Path(filename).name
    if not safe_name or safe_name != filename:
        return {"success": False, "error": "Invalid filename"}
    file_path = (repo_dir / safe_name).resolve()
    if not file_path.is_relative_to(repo_dir):
        return {"success": False, "error": "Invalid filename"}
    if not file_path.exists():
        # Match nested files listed by list_nvrams() (which uses rglob)
        file_path = next(
            (f for f in repo_dir.rglob("*.nv") if f.is_file() and f.name == safe_name),
            None,
        )
    if file_path and file_path.exists() and file_path.resolve().is_relative_to(repo_dir):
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
        for f in repo_dir.rglob("*.nv")
        if f.is_file()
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


@router.post("/esde-integration")
async def apply_esde_integration():
    """Configures ES-DE to work with VPX-Manager for both launch and backglass support."""
    try:
        is_linux = sys.platform != "darwin"
        esde_dir = get_esde_dir()
        
        logger.info(f"Applying ES-DE integration in: {esde_dir}")

        # Write the four ES-DE scripts (launch, backglass start/stop,
        # game-select) from the current settings. Generation lives in
        # backend.services.esde_scripts so saved-settings changes can
        # regenerate the same scripts later.
        script_path = write_esde_scripts(esde_dir)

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



# ── DMD Colorization Converter Logic ────────────────────────────────
# One tool for every DMD color file: Pin2DMD .pac files are converted
# with the vendored pac2vni (GPL-3.0, by KrakenByte) and Serum .cRZ
# files with the serum-concentrate helper (libserum, GPL, by PPUC).
# Routing is by file extension; the endpoints keep their original
# /pac prefix. The PAC key is user-supplied, stored in config, and
# only ever returned masked.


class PacKeyUpdate(BaseModel):
    key: str = ""


class PacConvertRequest(BaseModel):
    ids: list = []


@router.get("/pac/key")
async def get_pac_key():
    """Report whether a PAC key is saved (never the key itself).

    When no key is saved, also report whether one was discovered in
    the user's VPX files (VPinballX.ini / dmddevice.ini) so the UI
    can offer to use it.
    """
    response = {
        "success": True,
        "key_set": bool(config.pac_key),
        "key_masked": mask_key(config.pac_key),
        "help_url": KEY_HELP_URL,
        "discovered": {"available": False, "source": "", "key_masked": ""},
    }
    if not config.pac_key:
        key, source = discover_pac_key(config.expanded_tables_dir)
        if key:
            response["discovered"] = {
                "available": True,
                "source": source,
                "key_masked": mask_key(key),
            }
    return response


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


@router.post("/pac/key/discover")
async def discover_and_save_pac_key():
    """Save the PAC key found in the user's VPX files, if any."""
    from backend.core.config import save_config

    key, source = discover_pac_key(config.expanded_tables_dir)
    if not key:
        return {"success": False, "error": "No PAC key was found in your VPX files."}
    config.pac_key = key
    save_config(config)
    return {
        "success": True,
        "key_set": True,
        "key_masked": mask_key(key),
        "source": source,
    }


@router.get("/pac/scan")
async def scan_pac_files():
    """List unconverted color files (.pac and .cRZ) in altcolor folders."""
    items = scan_colorizations(config.expanded_tables_dir)
    return {
        "success": True,
        "items": items,
        "key_set": bool(config.pac_key),
        "serum_helper": serum_helper_status(),
    }


@router.post("/pac/convert")
async def convert_pac_files(req: PacConvertRequest):
    """Convert the selected scan rows; per-row results, batch never aborts."""
    results = convert_colorizations(
        config.expanded_tables_dir, config.pac_key, req.ids or []
    )
    converted = sum(1 for r in results if r.get("success"))
    return {"success": True, "results": results, "converted": converted}


@router.get("/pac/tables")
async def list_pac_tables(filename: str = ""):
    """All scanned tables (drop-target dropdown) + a suggested match."""
    import backend.core.database as db

    tables = await db.get_tables(limit=2000)
    items = list_colorization_tables(tables)
    suggested = suggest_table(filename, items) if filename else None
    return {
        "success": True,
        "tables": items,
        "suggested_id": suggested["id"] if suggested else None,
    }


@router.post("/pac/drop")
async def drop_color_file(file: UploadFile = File(...), table_id: int = Form(...)):
    """Convert or place one dropped color file into a table's folder."""
    import backend.core.database as db

    table = await db.get_table(table_id)
    if not table or not table.get("folder_path"):
        return {"success": False, "error": "Table not found"}
    targets = list_colorization_tables([table])
    if not targets:
        return {
            "success": False,
            "error": "Could not detect that table's ROM, so there is "
            "no colorization folder to place files in.",
        }

    filename = file.filename or "dropped-file"
    suffix = Path(filename).suffix
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            delete=False, suffix=suffix, prefix="dmd-upload-"
        ) as tmp:
            tmp_path = Path(tmp.name)
            while chunk := await file.read(1024 * 1024):
                tmp.write(chunk)
        # Same per-table write lock the job system uses: a drop must
        # not write the table folder while an import/update job (or
        # another tool operation) is writing it.
        try:
            with job_store.table_write_lock(f"table:{table_id}", "tool:pac-drop"):
                result = handle_drop(
                    tmp_path, filename, targets[0], config.pac_key
                )
        except JobConflictError as e:
            return {"success": False, "error": str(e)}
        return {"success": result.get("success", False), **result}
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


# ── Spike / VPMU Logic ──────────────────────────────────────────────
# Recognizes Stern Spike ROM sets and SD-card images in a table's
# folders (Spike 2 via the VPMU plugin; Spike 1 via PinMAME, including
# .spk packages), reports whether the table is wired for its system
# (or, for Spike 2, convertible with a vendored vpmu-patcher map),
# places built sets into pinmame/roms, and runs conversions.
# POST /spike/build runs the full pipeline — see
# spike_service.run_spike_pipeline.


class SpikePlaceSetRequest(BaseModel):
    table_id: int
    filename: str


class SpikeConvertRequest(BaseModel):
    table_id: int


class SpikeBuildRequest(BaseModel):
    table_id: int
    key: str | None = None
    parts_consent: bool = False
    cabinet_assets_path: str | None = None


class SpikeVideoKeyRequest(BaseModel):
    table_id: int
    key: str = ""


async def _spike_table_folder(table_id: int):
    """Resolve a table_id to its folder, the tables.py way."""
    import backend.core.database as db

    table = await db.get_table(table_id)
    if not table or not table.get("folder_path"):
        return None
    return Path(table["folder_path"])


@router.get("/spike/spike1-readiness")
def get_spike1_readiness():
    """Spike 1 (PinMAME) readiness: VPX >= 10.9 + spike1.vbs.

    ``readiness`` is None when no VPX install can be located. Kept
    separate from the VPMU status on purpose (see
    spike_service.check_spike1_readiness)."""
    return {"success": True, "readiness": check_spike1_readiness()}


@router.get("/spike/status/{table_id}")
async def get_spike_status(table_id: int):
    """Spike/VPMU status for one table (wiring, required set, files)."""
    folder = await _spike_table_folder(table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return {"success": True, **table_spike_status(folder)}


def _spike_write(table_id: int, folder: Path, operation, owner: str):
    """Run a Spike write operation under the shared per-table lock.

    The lock is the JobStore's (keyed the way update/scrape jobs key
    it), so a Spike build/place/convert and an import/update job for
    the same table can never write its folder at the same time; a
    busy table gets the same "already running" refusal a second job
    would get.
    """
    try:
        with job_store.table_write_lock(f"table:{table_id}", owner):
            return operation(folder)
    except JobConflictError as e:
        return {"success": False, "error": str(e)}


@router.post("/spike/place-set")
async def place_spike_set(req: SpikePlaceSetRequest):
    """Move a built set zip from the table folder into pinmame/roms."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return _spike_write(
        req.table_id, folder,
        lambda f: place_set(f, req.filename), "tool:spike-place-set",
    )


@router.post("/spike/convert")
async def convert_spike_table(req: SpikeConvertRequest):
    """Convert the table with the vendored vpmu-patcher (writes a copy)."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return _spike_write(
        req.table_id, folder, convert_table, "tool:spike-convert"
    )


@router.post("/spike/build")
async def build_spike_table(req: SpikeBuildRequest):
    """Run the Spike pipeline: readiness, set build/place, conversion."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return _spike_write(
        req.table_id,
        folder,
        lambda f: run_spike_pipeline(
            f,
            key=req.key,
            parts_consent=req.parts_consent,
            cabinet_assets_path=req.cabinet_assets_path,
        ),
        "tool:spike-build",
    )


@router.post("/spike/video-key")
async def set_spike_video_key(req: SpikeVideoKeyRequest):
    """Store a video key in <set>.txt beside a video_key Spike 1 set."""
    folder = await _spike_table_folder(req.table_id)
    if folder is None:
        return {"success": False, "error": "Table not found"}
    return _spike_write(
        req.table_id,
        folder,
        lambda f: set_video_key(f, req.key),
        "tool:spike-video-key",
    )


@router.post("/spike/fix-scoreview-priority")
def fix_spike_scoreview_priority():
    """Raise Priority.Nixie in VPinballX.ini [ScoreView] while VPX is closed."""
    from backend.services.vpmu_setup import fix_scoreview_priority

    return fix_scoreview_priority()


# ── Spike set-database updates ──────────────────────────────────────
# The game database section of the Tools page's "Spike (VPMU)" card:
# which database version (a YYYY-MM-DD date) is in use, whether it is
# the bundled copy or a downloaded update, when it was last checked,
# and a "Check now" button. Both endpoints are plain ``def`` so
# FastAPI runs them in a threadpool — the check is synchronous with
# a 5s fetch timeout, and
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
