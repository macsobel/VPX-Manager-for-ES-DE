"""Job status/control endpoints for long-running background work.

The frontend polls GET /api/jobs/{id} while an import, scrape, or
update runs (see backend/services/job_store.py). Cancel and skip are
advisory flags the worker checks between items; finish is how a
client-driven job (the update flow's file-sending phase) is closed.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, Body, HTTPException

from backend.services.job_store import job_store

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("/{job_id}")
async def get_job(job_id: str):
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.to_dict()


@router.post("/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.request_cancel()
    return job.to_dict()


@router.post("/{job_id}/skip")
async def skip_job(job_id: str):
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.request_skip()
    return job.to_dict()


@router.post("/{job_id}/finish")
async def finish_job(job_id: str, payload: Optional[Dict[str, Any]] = Body(None)):
    """Close a client-driven job (update flow) with its final outcome."""
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    payload = payload or {}
    outcome = payload.get("outcome", "complete")
    if outcome not in ("complete", "partial", "error"):
        outcome = "complete"
    result = {k: v for k, v in payload.items() if k != "outcome"}
    job.finish_from_client(outcome, result)
    return job.to_dict()
