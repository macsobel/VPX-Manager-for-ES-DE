"""VPMU setup endpoints: readiness, one-drop install, library audit,
and the release update check / one-click download-install.

Thin wrappers over backend.services.vpmu_setup and
backend.services.vpmu_update. The install endpoint accepts the
official VPMU release .tar.gz supplied by the user; the update
endpoints download the official release package from VPMU's GitHub
only after the user presses the install button — VPMU binaries are
never bundled with VPX Manager.
"""

import logging
import shutil
import tempfile
from pathlib import Path

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, File, UploadFile

from backend.services import vpmu_update
from backend.services.task_registry import task_registry
from backend.services.vpmu_setup import (
    audit_library,
    check_readiness,
    install_package,
    remove_install,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/vpmu", tags=["tools"])


@router.get("/readiness")
def get_vpmu_readiness():
    """VPMU readiness for the user's VPX install (repairs applied)."""
    return check_readiness(repair=True)


@router.post("/install")
async def install_vpmu(file: UploadFile = File(...)):
    """Install VPMU from an uploaded official release .tar.gz."""
    suffix = Path(file.filename or "vpmu.tar.gz").suffix or ".gz"
    tmp = tempfile.NamedTemporaryFile(
        prefix="vpmu-upload-", suffix=suffix, delete=False
    )
    tmp_path = Path(tmp.name)
    try:
        with tmp:
            shutil.copyfileobj(file.file, tmp)
        return install_package(tmp_path)
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


# ── Release updates ─────────────────────────────────────────────────
# The Tools page VPMU card. GET /update/status is the on-visit check:
# it compares the installed VPMU version against the latest stable
# release on VPMU's GitHub (cached for a few hours, silent on error).
# Nothing downloads until POST /update/install — the user's button
# press — which runs the download/verify/install on a background
# thread reporting through the task registry. Both status endpoints
# are plain ``def`` so FastAPI runs them in a threadpool.


def _task_payload():
    task = task_registry.get_task(vpmu_update.TASK_ID)
    return {
        "status": task.status,
        "message": task.message,
        "current": task.current,
        "total": task.total,
        "percentage": task.percentage,
        "error": task.error,
        "result": task.extra_data.get("result"),
    }


@router.get("/update/status")
def get_vpmu_update_status():
    """VPMU update status for the Tools page (never raises)."""
    return vpmu_update.update_status()


@router.post("/update/install")
def install_vpmu_update():
    """Start the download + install of the latest VPMU release."""
    started = vpmu_update.start_update()
    return {"started": started, "task": _task_payload()}


@router.get("/update/progress")
def get_vpmu_update_progress():
    """Progress of the background VPMU download/install."""
    return {"task": _task_payload()}


@router.post("/update/rollback")
def rollback_vpmu_update():
    """Restore the newest pre-update VPMU backup."""
    return vpmu_update.rollback_update()


@router.post("/remove")
def remove_vpmu():
    """Remove the VPMU plugin, its system scripts, its kept package
    copy, its update backups, and its setup state, and disable it in
    VPinballX.ini (the rest of the ini section is kept)."""
    return remove_install()


@router.get("/audit")
async def audit_vpmu_library():
    """Audit the table library for Spike gaps, plus current readiness."""
    import backend.core.database as db

    rows = await db.get_tables(limit=10000)
    tables = [
        {
            "id": row.get("id"),
            "name": row.get("display_name") or row.get("filename") or "",
            "folder_path": row.get("folder_path") or "",
        }
        for row in rows
    ]
    result = audit_library(tables)
    result["readiness"] = check_readiness(repair=True)
    return result
