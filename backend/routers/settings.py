import os

"""
Settings and system status API router.
Includes macOS native folder picker via osascript.
"""

import logging
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, Request
# pyrefly: ignore [missing-import]
from pydantic import BaseModel

import backend.core.database as db
from backend.core.config import VERSION, AppConfig, config, save_config

router = APIRouter(prefix="/api", tags=["settings"])

logger = logging.getLogger(__name__)


def check_is_local(request: Request) -> bool:
    """Check if the request originated from the same computer as the server."""
    if not request.client:
        return False
    client_host = request.client.host
    # Direct loopback
    if client_host in ("127.0.0.1", "::1", "localhost"):
        return True

    # Check against server's own LAN IPs
    import socket

    try:
        hostname = socket.gethostname()
        local_ips = socket.gethostbyname_ex(hostname)[2]
        if client_host in local_ips:
            return True
    except Exception:
        pass
    return False


class SettingsUpdate(BaseModel):
    tables_dir: Optional[str] = None
    vpx_standalone_app_path: Optional[str] = None
    vpx_use_flavor: Optional[str] = None
    vpx_display_mode: Optional[str] = None
    master_orientation: Optional[str] = None
    esde_app_path: Optional[str] = None
    media_storage_mode: Optional[str] = None
    esde_media_dir: Optional[str] = None
    esde_gamelists_dir: Optional[str] = None

    screenscraper_username: Optional[str] = None
    screenscraper_password: Optional[str] = None
    screenscraper_devid: Optional[str] = None
    screenscraper_devpassword: Optional[str] = None
    media_preferences: Optional[dict] = None
    display_count: Optional[int] = None
    displays: Optional[list] = None
    dmd_enabled: Optional[bool] = None
    backglass_enabled: Optional[bool] = None
    esde_focus_enabled: Optional[bool] = None
    hide_cursor_enabled: Optional[bool] = None
    hide_cursor_configured: Optional[bool] = None
    # Setup wizard state (see AppConfig.setup_state). Literal so an
    # invalid value is a 422 instead of a corrupt state machine.
    setup_state: Optional[Literal["pending", "dismissed", "completed"]] = None



@router.get("/settings")
async def get_settings(request: Request):
    # Return model data + dynamic properties
    data = config.model_dump()

    data.update(
        {
            "support_dir": config.support_dir,
            "vps_db_path": config.vps_db_path,
            "db_path": config.db_path,
            "is_local": check_is_local(request),
            "platform": sys.platform,
        }
    )
    return data


@router.get("/settings/defaults")
async def get_defaults():
    """Return hardcoded defaults from AppConfig."""
    return AppConfig().model_dump()


@router.put("/settings")
async def update_settings(update: SettingsUpdate):
    update_dict = update.model_dump(exclude_none=True)

    # Setup state only moves forward (pending -> dismissed ->
    # completed): a client must never un-complete a finished setup or
    # resurrect the auto-prompt after a dismissal, whatever it sends.
    # Completing stamps setup_completed_at here so no client has to
    # (and no client can forge it: the field is not in SettingsUpdate).
    if "setup_state" in update_dict:
        rank = {"pending": 0, "dismissed": 1, "completed": 2}
        new_state = update_dict["setup_state"]
        if rank[new_state] < rank.get(config.setup_state, 0):
            del update_dict["setup_state"]
        elif new_state == "completed" and config.setup_state != "completed":
            update_dict["setup_completed_at"] = datetime.now(
                timezone.utc
            ).isoformat()

    # hide_cursor_configured is marked only by an explicit marker in
    # the payload (hide_cursor_configured: true), sent by a client
    # when the user actually toggled the cursor switch — the wizard's
    # Displays step, or the Settings page when the switch changed.
    # Merely carrying hide_cursor_enabled must NOT mark it: the
    # Settings form sends the field on every save, and doing so used
    # to silently defeat the wizard's default-ON for anyone who saved
    # any setting first. The flag is forward-only: a payload can set
    # it, never clear it.
    if update_dict.get("hide_cursor_configured") is not True:
        update_dict.pop("hide_cursor_configured", None)

    current = config.model_dump()
    current.update(update_dict)

    new_config = AppConfig(**current)
    # Update global and persist
    for key, val in new_config.model_dump().items():
        setattr(config, key, val)
    save_config(new_config)

    # Keep the "Focus ES-DE" flag file (read by the generated ES-DE launch
    # script) in sync with the saved setting
    if "esde_focus_enabled" in update_dict:
        from backend.services.esde_focus_service import sync_focus_flag

        sync_focus_flag()

    # Keep VPX's global [ScoreView] window assigned to the cabinet's DMD
    # monitor whenever display assignments are saved (only while VPX is
    # closed; otherwise deferred until the next readiness check).
    if "displays" in update_dict:
        try:
            from backend.services import vpmu_setup

            vpmu_setup.sync_scoreview_ini(displays=new_config.displays)
        except Exception as e:
            logger.warning(f"ScoreView ini sync after display save failed: {e}")

    # Regenerate the ES-DE integration scripts when a setting they embed
    # changed (VPX path, tables dir, display assignments, focus toggle).
    # No-ops unless the integration was previously applied, and rewrites
    # only files whose generated content actually changed.
    if update_dict.keys() & {
        "vpx_standalone_app_path",
        "tables_dir",
        "displays",
        "esde_focus_enabled",
    }:
        try:
            from backend.services.esde_scripts import (
                refresh_esde_scripts_if_present,
            )

            refresh_esde_scripts_if_present()
        except Exception as e:
            logger.warning(f"ES-DE script refresh after settings save failed: {e}")

    # Invalidate cache so ScreenScraper auth is re-checked immediately
    from backend.services.screenscraper import clear_quota_cache

    clear_quota_cache()

    return config.model_dump()


@router.post("/settings/pick-path")
async def pick_path(prompt: str = "Select a path", pick_files: bool = False):
    """
    Open a native picker dialog. Uses osascript on macOS and zenity or tkinter on Linux.
    Can pick folders or files (including .app bundles).
    """
    if sys.platform == "linux":
        try:
            from backend.services.linux_dialogs import pick_folder, pick_file

            if pick_files:
                picked_path = pick_file(prompt)
            else:
                picked_path = pick_folder(prompt)

            if picked_path:
                return {"path": picked_path}
            return {"path": None}
        except Exception as e:
            return {"path": None, "error": f"Linux folder picker failed: {str(e)}"}

    elif sys.platform != "darwin":
        return {"path": None, "error": "Folder picker only supported on macOS and Linux"}

    # choose file allows selecting .app bundles as files which is often what users expect for 'App Path'
    # choose folder is better for directories like 'Tables'
    cmd = "choose file" if pick_files else "choose folder"

    safe_prompt = prompt.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")
    script = f"""
    set chosen to {cmd} with prompt "{safe_prompt}"
    return POSIX path of chosen
    """
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0 and result.stdout.strip():
            selected = result.stdout.strip().rstrip("/")
            return {"path": selected}
        return {"path": None}
    except subprocess.TimeoutExpired:
        return {"path": None, "error": "Dialog timed out"}
    except Exception as e:
        return {"path": None, "error": str(e)}


@router.get("/system/status")
async def system_status(request: Request):
    """System overview: table counts, disk usage, directory status, software checks."""
    tables_dir = config.expanded_tables_dir

    # Count files and track sizes separately
    vpx_count = 0
    flat_vpx_count = 0
    b2s_count = 0
    rom_count = 0
    media_count = 0
    table_size = 0
    media_size = 0

    if tables_dir.exists():
        for f in tables_dir.rglob("*"):
            try:
                if not f.is_file():
                    continue
                fsize = f.stat().st_size
            except OSError:
                continue
            ext = f.suffix.lower()
            parent_name = f.parent.name.lower()
            
            # If a .vpx file is directly in the tables_dir root, it's a flat layout file
            if ext == ".vpx" and f.parent == tables_dir:
                flat_vpx_count += 1

            # Classify as media or table content
            is_media = parent_name == "medias" or parent_name in (
                "covers", "screenshots", "titlescreens", "videos",
                "fanart", "marquees", "miximages", "backglasses",
            )
            if is_media:
                media_size += fsize
                media_count += 1
            else:
                table_size += fsize

            if ext == ".vpx":
                vpx_count += 1
            elif ext == ".directb2s":
                b2s_count += 1
            elif ext == ".zip" and "roms" in str(f.parent).lower():
                rom_count += 1

    # Disk usage
    disk = shutil.disk_usage(
        str(tables_dir.parent) if tables_dir.parent.exists() else "/"
    )

    db_tables = await db.get_table_count()

    # Software path checks
    vpx_raw = config.vpx_standalone_app_path.strip()
    esde_raw = config.esde_app_path.strip()
    
    vpx_path = Path(os.path.expanduser(vpx_raw)) if vpx_raw else None
    esde_path = Path(os.path.expanduser(esde_raw)) if esde_raw else None
    
    return {
        "directories": {
            "tables_dir": {
                "path": str(tables_dir),
                "exists": tables_dir.exists(),
            },
            "support_dir": {
                "path": config.support_dir,
                "exists": Path(config.support_dir).exists(),
            },
        },
        "counts": {
            "vpx_files": vpx_count,
            "flat_vpx_files": flat_vpx_count,
            "b2s_files": b2s_count,
            "rom_files": rom_count,
            "media_files": media_count,
            "db_tables": db_tables,
        },
        "has_flat_layout": flat_vpx_count > 0,
        "storage": {
            "tables_size_mb": round(table_size / (1024 * 1024), 1),
            "media_size_mb": round(media_size / (1024 * 1024), 1),
            "disk_total_gb": round(disk.total / (1024**3), 1),
            "disk_used_gb": round(disk.used / (1024**3), 1),
            "disk_free_gb": round(disk.free / (1024**3), 1),
        },
        "software": {
            "vpx": {
                "path": str(vpx_path) if vpx_path else "",
                "exists": vpx_path.exists() if vpx_path else False,
                "label": "Visual Pinball Standalone",
            },
            "esde": {
                "path": str(esde_path) if esde_path else "",
                "exists": esde_path.exists() if esde_path else False,
                "label": "Emulation Station DE",
            },
        },
        "is_local": check_is_local(request),
        "version": VERSION,
        "platform": sys.platform,
    }



@router.post("/migrate-media")
async def migrate_media():
    """Migrate media based on the current storage strategy."""
    import asyncio

    from backend.core.config import config
    from backend.services.media_manager import migrate_media_strategy

    # Run in background to avoid timeout
    asyncio.create_task(migrate_media_strategy(config.media_storage_mode))

    return {
        "success": True,
        "message": f"Migration to {config.media_storage_mode} started in background. Check global progress.",
    }


@router.get("/scraper/sources")
async def get_scraper_sources():
    """Return available scraper sources and their valid keys."""
    from backend.services.vpinmediadb import SOURCES_TO_CHECK as vpmdb_keys

    # ScreenScraper keys are somewhat dynamic but we have a standard set we use
    ss_keys = [
        "wheel-tarcisios",
        "wheel",
        "manuel",
        "ss",
        "videotable",
        "video-normalized",
        "fanart",
        "box-2d",
    ]

    return [
        {"id": "vpinmediadb", "name": "VPinMediaDB", "keys": vpmdb_keys},
        {"id": "screenscraper", "name": "ScreenScraper", "keys": ss_keys},
    ]
