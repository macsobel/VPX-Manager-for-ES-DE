"""Head Tracking endpoints: readiness and the release update
check / one-click download-install.

Thin wrappers over backend.services.headtracking_setup and
backend.services.headtracking_update. The update endpoints download
the official release package from the Head Tracking project's
GitHub only after the user presses the install button — Head
Tracking binaries are never bundled with VPX Manager.
"""

import logging

from fastapi import APIRouter

from backend.services import headtracking_setup, headtracking_update
from backend.services.task_registry import task_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/headtracking", tags=["tools"])


@router.get("/readiness")
def get_headtracking_readiness():
    """Head Tracking readiness for the user's VPX install (repairs applied)."""
    return headtracking_setup.check_readiness(repair=True)


@router.post("/remove")
def remove_headtracking():
    """Remove the Head Tracking plugin, its kept package copy, its
    update backups, and its setup state, and disable it in
    VPinballX.ini (the rest of the ini section is kept)."""
    return headtracking_setup.remove_install()


# ── Release updates ─────────────────────────────────────────────────
# The Tools page Head Tracking card. GET /update/status is the
# on-visit check: it compares the installed version against the
# latest release on the project's GitHub (cached for a few hours,
# silent on error). Nothing downloads until POST /update/install —
# the user's button press — which runs the download/verify/install
# on a background thread reporting through the task registry. Both
# status endpoints are plain ``def`` so FastAPI runs them in a
# threadpool.


def _task_payload():
    task = task_registry.get_task(headtracking_update.TASK_ID)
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
def get_headtracking_update_status():
    """Head Tracking update status for the Tools page (never raises)."""
    return headtracking_update.update_status()


@router.post("/update/install")
def install_headtracking_update():
    """Start the download + install of the latest Head Tracking release."""
    started = headtracking_update.start_update()
    return {"started": started, "task": _task_payload()}


@router.get("/update/progress")
def get_headtracking_update_progress():
    """Progress of the background Head Tracking download/install."""
    return {"task": _task_payload()}


@router.post("/update/rollback")
def rollback_headtracking_update():
    """Restore the newest pre-update Head Tracking backup."""
    return headtracking_update.rollback_update()
