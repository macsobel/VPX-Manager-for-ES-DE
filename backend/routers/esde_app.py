"""ES-DE App endpoints: install state and the release update
check / one-click download-install.

Thin wrappers over backend.services.esde_app_setup and
backend.services.esde_app_update. This tool manages the ES-DE
application itself (download, install, update, remove) — the
separate ES-DE Integration tool configures ES-DE to launch VPX
tables. The update endpoints download the official release file
from the ES-DE project's own servers only after the user presses
the install button — ES-DE binaries are never bundled with
VPX Manager.
"""

import logging

from fastapi import APIRouter

from backend.services import esde_app_setup, esde_app_update
from backend.services.task_registry import task_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/esde-app", tags=["tools"])


@router.get("/readiness")
def get_esde_app_readiness():
    """ES-DE install snapshot (app location, version, data dir)."""
    return esde_app_setup.check_install()


@router.post("/remove")
def remove_esde_app():
    """Remove the ES-DE app, its roll-back backups, and the setup
    record. The user's ES-DE data tree (~/ES-DE) is never touched."""
    return esde_app_setup.remove_install()


# ── Release updates ─────────────────────────────────────────────────
# The Tools page ES-DE App drawer. GET /update/status is the
# on-visit check: it compares the installed version against the
# latest release on the ES-DE project's Forgejo (cached for a few
# hours, silent on error). Nothing downloads until
# POST /update/install — the user's button press — which runs the
# download/verify/install on a background thread reporting through
# the task registry. Both status endpoints are plain ``def`` so
# FastAPI runs them in a threadpool.


def _task_payload():
    task = task_registry.get_task(esde_app_update.TASK_ID)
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
def get_esde_app_update_status():
    """ES-DE App update status for the Tools page (never raises)."""
    return esde_app_update.update_status()


@router.post("/update/install")
def install_esde_app_update():
    """Start the download + install of the latest ES-DE release."""
    started = esde_app_update.start_update()
    return {"started": started, "task": _task_payload()}


@router.get("/update/progress")
def get_esde_app_update_progress():
    """Progress of the background ES-DE download/install."""
    return {"task": _task_payload()}


@router.post("/update/rollback")
def rollback_esde_app_update():
    """Restore the newest pre-update ES-DE backup."""
    return esde_app_update.rollback_update()
