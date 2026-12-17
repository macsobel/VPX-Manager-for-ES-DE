"""VPX Standalone endpoints: status for the two tracks (Release
and Nightly), one-click download/install, the drop-in install for
user-downloaded Actions artifacts, rollback, and removal.

Thin wrappers over backend.services.vpx_standalone_setup and
backend.services.vpx_standalone_update. Nothing downloads until
the user presses a button (POST /update/install) or drops a file
(POST /install-file) — VPX binaries are never bundled with
VPX Manager.
"""

import logging
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, UploadFile

from backend.services import vpx_standalone_setup, vpx_standalone_update
from backend.services.task_registry import task_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/vpx-standalone", tags=["tools"])


@router.get("/status")
def get_vpx_standalone_status():
    """VPX Standalone status for the Tools page (never raises)."""
    return vpx_standalone_update.update_status()


@router.post("/remove")
def remove_vpx_standalone():
    """Remove the VPX Standalone build at the managed location
    (including one the manager adopted rather than installed),
    its backups, and its setup records. VPX user folders,
    tables, ROMs, and Settings are never touched."""
    return vpx_standalone_setup.remove_install()


# ── Downloads / installs ────────────────────────────────────────────
# GET /update/progress reports the background download/install
# through the task registry. POST /install-file is the drop-in
# route: the user downloads an Actions artifact zip from GitHub
# themselves (artifacts need a signed-in account) and drops it
# here; it installs through the same verified path.


def _task_payload():
    task = task_registry.get_task(vpx_standalone_update.TASK_ID)
    return {
        "status": task.status,
        "message": task.message,
        "current": task.current,
        "total": task.total,
        "percentage": task.percentage,
        "error": task.error,
        "result": task.extra_data.get("result"),
    }


@router.post("/update/install")
def install_vpx_standalone_update(payload: dict = None):
    """Start the download + install from one track.

    Body: ``{"track": "release"|"nightly", "channel":
    "stable"|"beta"}`` — channel only applies to the release
    track (default: its newest build).
    """
    payload = payload or {}
    track = payload.get("track") or "release"
    if track not in ("release", "nightly"):
        track = "release"
    channel = payload.get("channel")
    if channel not in ("stable", "beta"):
        channel = None
    started = vpx_standalone_update.start_install(
        track=track, channel=channel
    )
    return {"started": started, "task": _task_payload()}


@router.get("/update/progress")
def get_vpx_standalone_update_progress():
    """Progress of the background VPX Standalone download/install."""
    return {"task": _task_payload()}


@router.post("/update/rollback")
def rollback_vpx_standalone_update():
    """Restore the newest pre-install VPX Standalone backup."""
    return vpx_standalone_update.rollback_update()


@router.post("/install-file")
async def install_vpx_standalone_file(
    file: UploadFile = File(...),
    run_id: str = Form(default=""),
    head_sha: str = Form(default=""),
    run_date: str = Form(default=""),
):
    """Install VPX Standalone from an uploaded package: an Actions
    artifact zip from GitHub, a release .dmg/.tar.gz, or a zip
    wrapping one of those. The run fields are the drawer's claim
    about which Actions run the zip came from (optional)."""
    suffix = Path(file.filename or "vpx-package.zip").suffix or ".zip"
    tmp = tempfile.NamedTemporaryFile(
        prefix="vpx-standalone-upload-", suffix=suffix, delete=False
    )
    tmp_path = Path(tmp.name)
    try:
        with tmp:
            shutil.copyfileobj(file.file, tmp)
        # install_supplied identifies the build from the real
        # filename, not the temp one.
        named_path = tmp_path.with_name(
            Path(file.filename or "vpx-package.zip").name
        )
        if named_path != tmp_path:
            try:
                tmp_path.replace(named_path)
                tmp_path = named_path
            except OSError:
                pass
        claimed = {}
        if run_id:
            try:
                claimed["run_id"] = int(run_id)
            except (TypeError, ValueError):
                claimed["run_id"] = run_id
            claimed["head_sha"] = head_sha or None
            claimed["run_date"] = run_date or None
        return vpx_standalone_update.install_supplied(
            tmp_path, claimed=claimed
        )
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass
