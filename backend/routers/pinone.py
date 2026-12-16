"""PinOne SDL patch endpoints (PinOne Ultra and original PinOne).

Thin wrappers over backend.services.pinone_sdl_patch. The status
endpoint feeds the Tools page card; apply/restore are plain POSTs
(the patch itself is six byte edits plus a re-sign, fast enough to
run synchronously). All safety gates — supported device connected,
known stock library hash, VPX closed, backup before patching —
live in the service.
"""

import logging

# pyrefly: ignore [missing-import]
from fastapi import APIRouter

from backend.services import pinone_sdl_patch

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/pinone-sdl", tags=["tools"])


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
