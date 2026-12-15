"""VPMU setup endpoints: readiness, one-drop install, library audit.

Thin wrappers over backend.services.vpmu_setup. The install endpoint
accepts the official VPMU release .tar.gz supplied by the user —
VPMU binaries are never bundled with VPX Manager.
"""

import logging
import shutil
import tempfile
from pathlib import Path

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, File, UploadFile

from backend.services.vpmu_setup import (
    audit_library,
    check_readiness,
    install_package,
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
