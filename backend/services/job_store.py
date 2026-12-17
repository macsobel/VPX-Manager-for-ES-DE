"""In-memory background job store with descriptive progress.

Generic infrastructure for long-running operations (table import,
media scrape, table update) whose progress a page can poll:

    GET /api/jobs/{id}  ->  {state, phase, activity, current, total,
                             unit, message, stages, details, error,
                             result, ...}

Jobs run in worker threads; the store is plain in-memory state guarded
by one lock, so status reads are effectively free. Jobs are lost when
the app restarts, which is acceptable for a local single-user app: the
frontend detects the missing job and tells the user to check the
library.

A job may hold a per-table lock (``table_key``) so two jobs cannot
edit the same table at once. The lock is released when the job reaches
a terminal state (complete / error / cancelled).

The same per-table lock map doubles as the shared registry for
writers that are not jobs (the Spike tool's build/place/convert and
the DMD converter): they take the lock through
:meth:`JobStore.acquire_table_lock` / :meth:`JobStore.table_write_lock`
under the same key a job for that table would use, so a job and a
tool operation can never write the same table folder at once.

A job waiting on the client (``awaiting_client`` — the update flow's
file-sending phase) has no worker left to finish it: if the browser
goes away, nothing would ever release its lock. Such jobs expire
after :data:`AWAITING_CLIENT_TTL_SECONDS` without an update and are
reaped lazily (on job creation, lookup, and lock acquisition), which
moves them to a cancelled state with an explanation instead of
locking the table until the app restarts.
"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional

# Job states
RUNNING = "running"
COMPLETE = "complete"
ERROR = "error"
CANCELLED = "cancelled"
TERMINAL_STATES = (COMPLETE, ERROR, CANCELLED)

# How long a client-driven job may sit untouched in its
# awaiting_client phase before it counts as abandoned. Actively
# sending clients keep the job fresh (every saved file touches it),
# so this only fires when the browser really went away.
AWAITING_CLIENT_TTL_SECONDS = 30 * 60

# Stage states
STAGE_PENDING = "pending"
STAGE_ACTIVE = "active"
STAGE_DONE = "done"
STAGE_ERROR = "error"
STAGE_SKIPPED = "skipped"


class JobConflictError(Exception):
    """Raised when a job is requested for a table that already has one."""

    def __init__(self, table_key: str):
        super().__init__(
            "Another import or update is already running for this table."
        )
        self.table_key = table_key


class Job:
    """One background job and its live progress state."""

    def __init__(
        self,
        store: "JobStore",
        kind: str,
        table_key: Optional[str],
        table_label: str,
        stages: List[Dict[str, str]],
        extra_keys: Optional[List[str]] = None,
    ):
        self._store = store
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.table_key = table_key
        # Additional lock keys held for the job's lifetime, so the
        # same table can be locked under each name it is known by
        # (e.g. "table:<id>" for update/scrape jobs and
        # "folder:<name>" — the key imports and the DMD converter
        # use — for the same physical folder).
        self.extra_keys = list(extra_keys or [])
        self.table_label = table_label
        self.state = RUNNING
        self.phase: Optional[str] = None
        self.activity = ""
        self.message = ""
        self.current: Optional[int] = None
        self.total: Optional[int] = None
        self.unit: Optional[str] = None
        # Free-form per-item extras (current file name, byte counters...)
        self.detail: Dict[str, Any] = {}
        self.stages: List[Dict[str, Any]] = [
            {"key": s["key"], "label": s["label"], "state": STAGE_PENDING, "fact": None}
            for s in stages
        ]
        # Per-file detail rows for the collapsible details drawer.
        self.details: List[Dict[str, Any]] = []
        self.error: Optional[Dict[str, str]] = None
        self.result: Optional[Dict[str, Any]] = None
        self.partial = False
        # Non-fatal problems the user should hear about at the end
        # (e.g. a safety snapshot that could not be created).
        self.warnings: List[str] = []
        self.cancel_requested = False
        self.skip_requested = False
        # True while the job waits for the client to drive a phase
        # (the update flow's file-sending phase).
        self.awaiting_client = False
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.finished_at: Optional[float] = None
        self.progress = JobProgress(self)

    # ── internal helpers (called with the store lock held) ──────────

    def _touch(self) -> None:
        self.updated_at = time.time()

    def _stage(self, key: str) -> Optional[Dict[str, Any]]:
        for stage in self.stages:
            if stage["key"] == key:
                return stage
        return None

    def _set_terminal(self, state: str) -> None:
        self.state = state
        self.finished_at = time.time()
        self._touch()
        self._store._release_lock(self)

    # ── lifecycle (worker side) ─────────────────────────────────────

    def complete(self, result: Optional[Dict[str, Any]] = None, partial: bool = False) -> None:
        with self._store.lock:
            if self.state != RUNNING:
                return
            self.result = result or {}
            self.partial = partial
            for stage in self.stages:
                if stage["state"] == STAGE_ACTIVE:
                    stage["state"] = STAGE_DONE
            self._set_terminal(COMPLETE)

    def fail(self, message: str, technical: str = "") -> None:
        with self._store.lock:
            if self.state != RUNNING:
                return
            self.error = {"message": message, "technical": technical or ""}
            if self.phase:
                stage = self._stage(self.phase)
                if stage and stage["state"] == STAGE_ACTIVE:
                    stage["state"] = STAGE_ERROR
            self._set_terminal(ERROR)

    def mark_cancelled(self, result: Optional[Dict[str, Any]] = None) -> None:
        with self._store.lock:
            if self.state != RUNNING:
                return
            self.result = result or {}
            self.partial = True
            self._set_terminal(CANCELLED)

    # ── control (client side) ───────────────────────────────────────

    def request_cancel(self) -> None:
        with self._store.lock:
            self.cancel_requested = True
            self._touch()
            if self.awaiting_client:
                # No worker is running; finalize right away. Work the
                # client already sent stays in place.
                self.mark_cancelled(
                    {"note": "Stopped while waiting for files. Changes that were already sent stay in place."}
                )

    def request_skip(self) -> None:
        with self._store.lock:
            self.skip_requested = True
            self._touch()

    def finish_from_client(self, outcome: str, result: Dict[str, Any]) -> None:
        """Complete a client-driven job (update flow sending phase)."""
        with self._store.lock:
            if self.state != RUNNING:
                return
            self.awaiting_client = False
            self.result = result or {}
            if outcome == "error":
                self.error = {
                    "message": (result or {}).get("message", "The update did not finish."),
                    "technical": (result or {}).get("technical", ""),
                }
                self._set_terminal(ERROR)
                return
            self.partial = outcome == "partial"
            for stage in self.stages:
                if stage["state"] in (STAGE_ACTIVE, STAGE_PENDING):
                    stage["state"] = STAGE_DONE
            self._set_terminal(COMPLETE)

    # ── serialization ───────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        with self._store.lock:
            now = time.time()
            end = self.finished_at or now
            return {
                "id": self.id,
                "kind": self.kind,
                "table_label": self.table_label,
                "state": self.state,
                "phase": self.phase,
                "activity": self.activity,
                "message": self.message,
                "current": self.current,
                "total": self.total,
                "unit": self.unit,
                "detail": dict(self.detail),
                "stages": [dict(s) for s in self.stages],
                "details": [dict(d) for d in self.details],
                "error": self.error,
                "result": self.result,
                "partial": self.partial,
                "warnings": list(self.warnings),
                "elapsed": round(end - self.created_at, 1),
                "updated_at": self.updated_at,
                "can_cancel": self._can_cancel(),
                "can_skip": self._can_skip(),
            }

    def _can_cancel(self) -> bool:
        if self.state != RUNNING:
            return False
        if self.kind == "scrape":
            return True
        if self.kind == "update":
            return True
        # Import saving work is not safely cancellable.
        return False

    def _can_skip(self) -> bool:
        return (
            self.state == RUNNING
            and self.kind == "scrape"
            and self.phase in ("lookup", "download")
        )


class JobProgress:
    """Progress reporter bound to one job.

    Services call these methods (or call the reporter directly with a
    phase key) to describe what they are doing. All methods are cheap
    in-memory updates, safe to call from worker threads and from async
    code running on a worker thread's event loop.
    """

    def __init__(self, job: Job):
        self._job = job

    @property
    def job(self) -> Job:
        return self._job

    def __call__(
        self,
        phase: str,
        activity: Optional[str] = None,
        message: Optional[str] = None,
        current: Optional[int] = None,
        total: Optional[int] = None,
        unit: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.begin_stage(
            phase,
            activity=activity,
            message=message,
            current=current,
            total=total,
            unit=unit,
            detail=detail,
        )

    def begin_stage(
        self,
        key: str,
        activity: Optional[str] = None,
        message: Optional[str] = None,
        current: Optional[int] = None,
        total: Optional[int] = None,
        unit: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        job = self._job
        with job._store.lock:
            stage = job._stage(key)
            if stage is not None:
                stage["state"] = STAGE_ACTIVE
            job.phase = key
            if activity is not None:
                job.activity = activity
            if message is not None:
                job.message = message
            job.current = current
            job.total = total
            job.unit = unit
            if detail is not None:
                job.detail = dict(detail)
            job._touch()

    def update(
        self,
        activity: Optional[str] = None,
        message: Optional[str] = None,
        current: Optional[int] = None,
        total: Optional[int] = None,
        unit: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        job = self._job
        with job._store.lock:
            if activity is not None:
                job.activity = activity
            if message is not None:
                job.message = message
            if current is not None:
                job.current = current
            if total is not None:
                job.total = total
            if unit is not None:
                job.unit = unit
            if detail:
                job.detail.update(detail)
            job._touch()

    def complete_stage(self, key: str, fact: Optional[str] = None) -> None:
        job = self._job
        with job._store.lock:
            stage = job._stage(key)
            if stage is not None:
                stage["state"] = STAGE_DONE
                if fact is not None:
                    stage["fact"] = fact
            job._touch()

    def fail_stage(self, key: str, fact: Optional[str] = None) -> None:
        job = self._job
        with job._store.lock:
            stage = job._stage(key)
            if stage is not None:
                stage["state"] = STAGE_ERROR
                if fact is not None:
                    stage["fact"] = fact
            job._touch()

    def skip_stage(self, key: str) -> None:
        job = self._job
        with job._store.lock:
            stage = job._stage(key)
            if stage is not None and stage["state"] in (STAGE_PENDING, STAGE_ACTIVE):
                stage["state"] = STAGE_SKIPPED
            job._touch()

    def set_details(self, details: List[Dict[str, Any]]) -> None:
        job = self._job
        with job._store.lock:
            job.details = [dict(d) for d in details]
            job._touch()

    def update_detail(self, index: int, **fields: Any) -> None:
        job = self._job
        with job._store.lock:
            if 0 <= index < len(job.details):
                job.details[index].update(fields)
                job._touch()

    # ── control predicates (worker side) ────────────────────────────

    def is_cancelled(self) -> bool:
        return self._job.cancel_requested

    def skip_requested(self) -> bool:
        return self._job.skip_requested

    def consume_skip(self) -> bool:
        job = self._job
        with job._store.lock:
            was = job.skip_requested
            job.skip_requested = False
            return was


class JobStore:
    """Thread-safe registry of jobs plus per-table locks."""

    MAX_FINISHED_KEPT = 100

    def __init__(self):
        self.lock = threading.RLock()
        self._jobs: Dict[str, Job] = {}
        self._table_locks: Dict[str, str] = {}  # table_key -> job_id
        # table_key -> owner label, for writers that are not jobs
        # (tool operations; see acquire_table_lock).
        self._external_locks: Dict[str, str] = {}
        # Instance attribute so tests can shrink it.
        self.awaiting_client_ttl_seconds = AWAITING_CLIENT_TTL_SECONDS

    def create(
        self,
        kind: str,
        table_key: Optional[str],
        table_label: str,
        stages: List[Dict[str, str]],
        extra_keys: Optional[List[str]] = None,
    ) -> Job:
        with self.lock:
            self._reap_stale_locked()
            keys: List[str] = []
            for key in [table_key, *(extra_keys or [])]:
                if key and key not in keys:
                    keys.append(key)
            for key in keys:
                holder = self._table_locks.get(key)
                if holder and holder in self._jobs and self._jobs[holder].state == RUNNING:
                    raise JobConflictError(key)
                if key in self._external_locks:
                    raise JobConflictError(key)
            job = Job(self, kind, table_key, table_label, stages,
                      extra_keys=[k for k in keys if k != table_key])
            self._jobs[job.id] = job
            for key in keys:
                self._table_locks[key] = job.id
            self._prune()
            return job

    def get(self, job_id: str) -> Optional[Job]:
        with self.lock:
            self._reap_stale_locked()
            return self._jobs.get(job_id)

    def _release_lock(self, job: Job) -> None:
        # Every key this job holds (primary + extras) maps to its id.
        for key in [k for k, v in self._table_locks.items() if v == job.id]:
            del self._table_locks[key]

    # ── stale client-driven jobs ────────────────────────────────────

    def _reap_stale_locked(self) -> None:
        """Expire abandoned awaiting_client jobs (store lock held).

        Only client-driven jobs expire: a worker-driven job's worker
        owns its lifecycle (and run_in_thread guarantees it reaches a
        terminal state when the worker returns), while an
        awaiting_client job has no worker — if the browser closed or
        refreshed mid-update, expiring the job is the only thing that
        ever releases its table lock.
        """
        now = time.time()
        for job in list(self._jobs.values()):
            if (
                job.state == RUNNING
                and job.awaiting_client
                and now - job.updated_at > self.awaiting_client_ttl_seconds
            ):
                job.mark_cancelled(
                    {
                        "note": "Stopped because the browser went away "
                        "before the update finished, so this table is "
                        "unlocked again. Files that were already sent "
                        "stay in place."
                    }
                )

    def reap_stale(self) -> None:
        """Expire abandoned awaiting_client jobs now."""
        with self.lock:
            self._reap_stale_locked()

    # ── shared per-table locks for non-job writers ──────────────────

    def table_lock_owner(self, table_key: str) -> Optional[str]:
        """Who holds ``table_key``: a job id, an external owner label,
        or None when the table is free."""
        with self.lock:
            self._reap_stale_locked()
            holder = self._table_locks.get(table_key)
            if (
                holder
                and holder in self._jobs
                and self._jobs[holder].state == RUNNING
            ):
                return holder
            return self._external_locks.get(table_key)

    def acquire_table_lock(self, table_key: str, owner: str) -> bool:
        """Take the per-table write lock for a non-job writer.

        Returns False (taking nothing) when a running job or another
        external writer already holds the table. ``owner`` is a short
        label identifying the writer; the same label must be passed
        to :meth:`release_table_lock`.
        """
        with self.lock:
            if self.table_lock_owner(table_key) is not None:
                return False
            self._external_locks[table_key] = owner
            return True

    def release_table_lock(self, table_key: str, owner: str) -> None:
        """Release an external lock, only by the owner that took it."""
        with self.lock:
            if self._external_locks.get(table_key) == owner:
                del self._external_locks[table_key]

    @contextmanager
    def table_write_lock(
        self, table_key: str, owner: str
    ) -> Iterator[None]:
        """Hold a table's write lock for the block's duration.

        Raises :class:`JobConflictError` — the same "already running"
        refusal a second job gets — when the table is busy.
        """
        if not self.acquire_table_lock(table_key, owner):
            raise JobConflictError(table_key)
        try:
            yield
        finally:
            self.release_table_lock(table_key, owner)

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.state in TERMINAL_STATES]
        if len(finished) <= self.MAX_FINISHED_KEPT:
            return
        finished.sort(key=lambda j: j.finished_at or 0)
        for job in finished[: len(finished) - self.MAX_FINISHED_KEPT]:
            self._jobs.pop(job.id, None)

    def run_in_thread(self, job: Job, target: Callable[[Job], None]) -> threading.Thread:
        """Run ``target(job)`` on a daemon worker thread."""

        def _main() -> None:
            try:
                target(job)
            except Exception as e:  # Last-resort guard: never strand a job.
                job.fail("Something went wrong while working on this table.", technical=str(e))
            finally:
                # A worker that returns without a terminal transition
                # would strand the job RUNNING and its table lock held
                # forever. The one legitimate exception is a job left
                # awaiting_client: its worker is done on purpose and
                # the client drives the rest (such jobs expire via the
                # TTL reaper instead).
                with job._store.lock:
                    if job.state == RUNNING and not job.awaiting_client:
                        job.fail(
                            "Something went wrong while working on this table.",
                            technical="The worker finished without reporting a result.",
                        )

        thread = threading.Thread(target=_main, name=f"job-{job.kind}-{job.id}", daemon=True)
        thread.start()
        return thread


job_store = JobStore()
