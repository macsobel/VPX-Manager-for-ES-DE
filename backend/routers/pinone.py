"""PinOne SDL patch endpoints (PinOne Ultra and original PinOne).

Thin wrappers over backend.services.pinone_sdl_patch. The status
endpoint feeds the Tools page card; apply/restore are plain POSTs
(the patch itself is six byte edits plus a re-sign, fast enough to
run synchronously). All safety gates (supported device connected,
known stock library hash, VPX closed, backup before patching)
live in the service.

The patch rewrites and re-signs a library inside a macOS .app
bundle, so the tool only exists on macOS: off macOS every route
answers 404 and the tool is simply absent.
"""

import logging
import sys

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, Depends, HTTPException

from backend.services import pinone_sdl_patch

logger = logging.getLogger(__name__)


def _require_macos():
    """Gate every PinOne route to macOS hosts (404 elsewhere)."""
    if sys.platform != "darwin":
        raise HTTPException(status_code=404)


router = APIRouter(
    prefix="/api/tools/pinone-sdl",
    tags=["tools"],
    dependencies=[Depends(_require_macos)],
)


@router.get("/status")
def get_pinone_sdl_status():
    """Patch + device status for the Tools page (never raises)."""
    return pinone_sdl_patch.patch_status()


@router.post("/apply")
def apply_pinone_sdl_patch():
    """Apply the SDL patches to the VPX bundle's SDL library."""
    return pinone_sdl_patch.apply_patch()


@router.post("/restore")
def restore_pinone_sdl_backup():
    """Restore the backed-up stock SDL library."""
    return pinone_sdl_patch.restore_backup()
