"""Tests for descriptive progress: the JobStore, job endpoints, the
scraper's progress plumbing, the snapshot copier's counts, and the
job-based import endpoint end to end.
"""

import asyncio
import time
from pathlib import Path

import pytest

from backend.services.job_store import JobConflictError, JobStore


# ── JobStore ────────────────────────────────────────────────────────


def _stages():
    return [
        {"key": "send", "label": "Send table file"},
        {"key": "save", "label": "Save table to library"},
    ]


def test_job_lifecycle_and_status_shape():
    store = JobStore()
    job = store.create("import", "folder:Game (Williams 1997)", "Game", _stages())

    data = job.to_dict()
    assert data["state"] == "running"
    assert data["kind"] == "import"
    assert data["table_label"] == "Game"
    assert [s["state"] for s in data["stages"]] == ["pending", "pending"]
    assert data["can_cancel"] is False  # import saving is not cancellable
    assert data["error"] is None

    job.progress.begin_stage(
        "save", activity="Saving table to your library", message="Copying",
        current=3, total=7, unit="files",
    )
    data = job.to_dict()
    assert data["phase"] == "save"
    assert data["activity"] == "Saving table to your library"
    assert data["current"] == 3 and data["total"] == 7 and data["unit"] == "files"
    assert data["stages"][1]["state"] == "active"

    job.progress.complete_stage("save", fact="380 MB")
    job.complete(result={"id": 5})
    data = job.to_dict()
    assert data["state"] == "complete"
    assert data["result"] == {"id": 5}
    assert data["stages"][1]["fact"] == "380 MB"
    assert data["elapsed"] >= 0


def test_job_failure_marks_active_stage_error():
    store = JobStore()
    job = store.create("import", None, "Game", _stages())
    job.progress.begin_stage("save", activity="Saving")
    job.fail("Something went wrong while saving the table.", technical="disk full")
    data = job.to_dict()
    assert data["state"] == "error"
    assert data["error"] == {
        "message": "Something went wrong while saving the table.",
        "technical": "disk full",
    }
    assert data["stages"][1]["state"] == "error"


def test_per_table_lock_blocks_second_job_until_terminal():
    store = JobStore()
    first = store.create("update", "table:7", "Game", _stages())
    with pytest.raises(JobConflictError):
        store.create("update", "table:7", "Game", _stages())
    # A different table is fine.
    store.create("update", "table:8", "Other", _stages())
    # Once the holder finishes, the lock frees up.
    first.complete(result={})
    store.create("update", "table:7", "Game", _stages())


def test_cancel_flag_and_awaiting_client_finalizes():
    store = JobStore()
    job = store.create("scrape", "table:3", "Game", _stages())
    assert job.progress.is_cancelled() is False
    job.request_cancel()
    assert job.progress.is_cancelled() is True
    # A worker-driven job stays running until the worker notices.
    assert job.state == "running"

    waiting = store.create("update", "table:9", "Game", _stages())
    waiting.awaiting_client = True
    waiting.request_cancel()
    # No worker is running, so cancel finalizes immediately.
    assert waiting.state == "cancelled"
    assert waiting.to_dict()["partial"] is True


def test_skip_is_consumed_once():
    store = JobStore()
    job = store.create("scrape", "table:3", "Game", _stages())
    assert job.progress.consume_skip() is False
    job.request_skip()
    assert job.progress.consume_skip() is True
    assert job.progress.consume_skip() is False


def test_finish_from_client_outcomes():
    store = JobStore()
    job = store.create("update", "table:4", "Game", _stages())
    job.awaiting_client = True
    job.finish_from_client("partial", {"summary": "Some files failed"})
    data = job.to_dict()
    assert data["state"] == "complete"
    assert data["partial"] is True
    assert data["result"]["summary"] == "Some files failed"

    job2 = store.create("update", "table:5", "Game", _stages())
    job2.finish_from_client("error", {"message": "No files could be sent."})
    assert job2.to_dict()["state"] == "error"
    assert job2.to_dict()["error"]["message"] == "No files could be sent."


def test_run_in_thread_completes_job():
    store = JobStore()
    job = store.create("import", None, "Game", _stages())

    def work(j):
        j.progress.begin_stage("save", activity="Saving")
        j.complete(result={"ok": True})

    thread = store.run_in_thread(job, work)
    thread.join(timeout=5)
    assert job.state == "complete"
    assert job.to_dict()["result"] == {"ok": True}


# ── Mega-pass fixes: stale jobs, leaked locks, shared table locks ───


def test_worker_returning_without_result_fails_job_and_frees_lock():
    # Mega-pass Medium: a target that returns normally without a
    # terminal transition used to strand the job RUNNING (and its
    # table lock held) forever.
    store = JobStore()
    job = store.create("import", "table:11", "Game", _stages())

    thread = store.run_in_thread(job, lambda j: None)
    thread.join(timeout=5)
    assert job.state == "error"
    assert "without reporting a result" in job.to_dict()["error"]["technical"]
    # The lock is free again.
    store.create("import", "table:11", "Game", _stages())


def test_worker_may_leave_job_awaiting_client():
    # The update flow's worker returns with the job still running on
    # purpose (the client drives the send phase); the finally guard
    # must not fail it.
    store = JobStore()
    job = store.create("update", "table:12", "Game", _stages())

    def work(j):
        with j._store.lock:
            j.awaiting_client = True

    thread = store.run_in_thread(job, work)
    thread.join(timeout=5)
    assert job.state == "running"
    assert job.awaiting_client is True


def test_abandoned_awaiting_client_job_expires_and_unlocks_table():
    # Mega-pass High: begin an update, walk away (browser refresh) —
    # the job sits awaiting_client forever and every later job for
    # the table 409s until the app restarts. After the TTL the job
    # is reaped to a cancelled state and the table unlocks.
    store = JobStore()
    store.awaiting_client_ttl_seconds = 60
    job = store.create("update", "table:13", "Game", _stages())
    job.awaiting_client = True
    # The browser was here a moment ago, then vanished.
    job.updated_at = time.time() - 61

    store.reap_stale()
    assert job.state == "cancelled"
    assert "browser went away" in job.to_dict()["result"]["note"]

    # A fresh job for the same table can start immediately.
    store.create("update", "table:13", "Game", _stages())


def test_fresh_awaiting_client_job_still_blocks():
    # Expiry must not eat a live client session: a recently touched
    # awaiting job keeps its lock.
    store = JobStore()
    store.awaiting_client_ttl_seconds = 60
    job = store.create("update", "table:14", "Game", _stages())
    job.awaiting_client = True
    with pytest.raises(JobConflictError):
        store.create("update", "table:14", "Game", _stages())
    assert job.state == "running"


def test_worker_driven_job_never_expires():
    # Only client-driven jobs expire; a long worker-driven job owns
    # its lifecycle however quiet it gets.
    store = JobStore()
    store.awaiting_client_ttl_seconds = 60
    job = store.create("import", "table:15", "Game", _stages())
    job.updated_at = time.time() - 3600
    store.reap_stale()
    assert job.state == "running"


def test_reaping_is_lazy_on_create_and_get():
    store = JobStore()
    store.awaiting_client_ttl_seconds = 60
    job = store.create("update", "table:16", "Game", _stages())
    job.awaiting_client = True
    job.updated_at = time.time() - 61
    # get() reaps: a polling client sees the terminal state, not a
    # zombie "running".
    assert store.get(job.id).state == "cancelled"


def test_external_lock_blocks_job_and_job_blocks_external():
    # Mega-pass High (cross-system): the tool-side lock and job
    # creation consult the same registry, in both directions.
    store = JobStore()
    assert store.acquire_table_lock("table:17", "tool:spike-build") is True
    with pytest.raises(JobConflictError):
        store.create("update", "table:17", "Game", _stages())
    store.release_table_lock("table:17", "tool:spike-build")
    job = store.create("update", "table:17", "Game", _stages())

    assert store.acquire_table_lock("table:17", "tool:spike-build") is False
    job.complete(result={})
    assert store.acquire_table_lock("table:17", "tool:spike-build") is True
    store.release_table_lock("table:17", "tool:spike-build")


def test_external_lock_release_requires_the_owner():
    store = JobStore()
    assert store.acquire_table_lock("table:18", "tool:a") is True
    store.release_table_lock("table:18", "tool:someone-else")
    assert store.table_lock_owner("table:18") == "tool:a"
    store.release_table_lock("table:18", "tool:a")
    assert store.table_lock_owner("table:18") is None


def test_table_write_lock_context_manager():
    store = JobStore()
    with store.table_write_lock("table:19", "tool:test"):
        assert store.table_lock_owner("table:19") == "tool:test"
        with pytest.raises(JobConflictError):
            with store.table_write_lock("table:19", "tool:other"):
                pass
    assert store.table_lock_owner("table:19") is None


def test_job_folder_extra_key_locks_both_names():
    # Update/scrape jobs hold their folder key alongside the id key,
    # so folder-keyed writers (imports, DMD conversion) are excluded
    # too — and vice versa.
    store = JobStore()
    job = store.create(
        "update", "table:20", "Game", _stages(),
        extra_keys=["folder:Game (Williams 1997)"],
    )
    assert store.acquire_table_lock(
        "folder:Game (Williams 1997)", "tool:pac-convert") is False
    with pytest.raises(JobConflictError):
        store.create(
            "import", "folder:Game (Williams 1997)", "Game", _stages())
    job.complete(result={})
    assert store.acquire_table_lock(
        "folder:Game (Williams 1997)", "tool:pac-convert") is True
    store.release_table_lock(
        "folder:Game (Williams 1997)", "tool:pac-convert")


# ── Scraper progress plumbing ───────────────────────────────────────


class _RecordingProgress:
    """JobProgress-compatible recorder for the scraper tests."""

    def __init__(self, real=None):
        self.real = real
        self.calls = []
        self.updates = []
        self._cancelled = False
        self._skip = False

    def __call__(self, phase, **kwargs):
        self.calls.append((phase, kwargs))
        if self.real:
            self.real(phase, **kwargs)

    def begin_stage(self, key, **kwargs):
        self.calls.append((key, kwargs))
        if self.real:
            self.real.begin_stage(key, **kwargs)

    def update(self, **kwargs):
        self.updates.append(kwargs)
        if self.real:
            self.real.update(**kwargs)

    def complete_stage(self, key, fact=None):
        self.calls.append((f"complete:{key}", {"fact": fact}))
        if self.real:
            self.real.complete_stage(key, fact=fact)

    def skip_stage(self, key):
        self.calls.append((f"skip:{key}", {}))
        if self.real:
            self.real.skip_stage(key)

    def is_cancelled(self):
        return self._cancelled

    def consume_skip(self):
        was, self._skip = self._skip, False
        return was


class _FakeStreamResponse:
    status_code = 200
    headers = {"content-length": "8"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aiter_bytes(self, chunk_size=1024):
        yield b"1234"
        yield b"5678"


class _FakeHttpxClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url):
        return _FakeStreamResponse()


@pytest.fixture()
def scraper_env(tmp_path, monkeypatch):
    """Wire trigger_media_download to fakes: two vpinmediadb items."""
    from backend.services import scraper_service

    class FakeCfg:
        esde_media_base = tmp_path / "media"
        support_dir = str(tmp_path)
        media_storage_mode = "standard"
        media_preferences = {
            "covers": [{"source": "vpinmediadb", "key": "wheel.png"}],
            "videos": [{"source": "vpinmediadb", "key": "1k/table.mp4"}],
        }

        def get_gamelist_xml_path(self):
            return tmp_path / "gamelist.xml"

    class FakeGM:
        def __init__(self, *args, **kwargs):
            pass

        def update_game(self, *args, **kwargs):
            pass

    async def fake_vpmdb_check(vps_id):
        return {
            "wheel.png": "http://example.test/wheel.png",
            "1k/table.mp4": "http://example.test/table.mp4",
        }

    async def fake_test_credentials():
        return {"success": False, "message": "no credentials"}

    async def fake_save_media_dual(**kwargs):
        return (tmp_path / "a", tmp_path / "b")

    async def fake_get_table(table_id):
        return {
            "folder_path": str(tmp_path / "Game (Williams 1997)"),
            "filename": "Game.vpx",
            "display_name": "Game",
            "manufacturer": "Williams",
            "theme": None,
            "players": None,
        }

    monkeypatch.setattr(scraper_service, "load_config", lambda: FakeCfg())
    monkeypatch.setattr(scraper_service, "GamelistManager", FakeGM)
    monkeypatch.setattr(scraper_service, "vpmdb_check", fake_vpmdb_check)
    monkeypatch.setattr(scraper_service, "test_credentials", fake_test_credentials)
    monkeypatch.setattr(scraper_service.httpx, "AsyncClient", _FakeHttpxClient)

    import backend.core.database as db
    import backend.services.media_manager as media_manager
    import backend.services.media_processor as media_processor

    monkeypatch.setattr(db, "get_table", fake_get_table)
    monkeypatch.setattr(
        media_manager, "save_media_dual", fake_save_media_dual
    )
    monkeypatch.setattr(
        media_processor, "process_downloaded_image", lambda *a, **k: None
    )
    monkeypatch.setattr(
        media_processor, "normalize_video", lambda *a, **k: None
    )
    monkeypatch.setattr(
        media_processor, "process_downloaded_video", lambda *a, **k: None
    )
    return scraper_service


def test_scraper_emits_lookup_and_item_progress(scraper_env):
    store = JobStore()
    job = store.create(
        "scrape",
        "table:1",
        "Game",
        [
            {"key": "lookup", "label": "Look up artwork and details"},
            {"key": "download", "label": "Download artwork and videos"},
        ],
    )
    recorder = _RecordingProgress(real=job.progress)

    result = asyncio.run(
        scraper_env.trigger_media_download(
            table_id=1,
            vps_id="vps1",
            table_name="Game",
            filename="Game.vpx",
            missing_only=False,
            progress=recorder,
        )
    )

    assert result["success"] is True
    assert result["total_items"] == 2
    assert result["completed_items"] == 2
    assert len(result["downloaded"]) == 2
    assert result["cancelled"] is False and result["skipped"] is False

    data = job.to_dict()
    stages = {s["key"]: s for s in data["stages"]}
    assert stages["lookup"]["state"] == "done"
    assert stages["lookup"]["fact"] == "2 found"
    assert stages["download"]["state"] == "done"
    assert stages["download"]["fact"] == "2 of 2"
    # Per-item byte detail flowed through with the Content-Length total.
    byte_updates = [
        u["detail"] for u in recorder.updates if u.get("detail", {}).get("item_total") == 8
    ]
    assert byte_updates, "expected per-item byte progress updates"
    assert byte_updates[-1]["item_loaded"] == 8


def test_scraper_cancel_and_skip_stop_between_items(scraper_env):
    recorder = _RecordingProgress()
    recorder._cancelled = True
    result = asyncio.run(
        scraper_env.trigger_media_download(
            table_id=1, vps_id="vps1", table_name="Game",
            filename="Game.vpx", missing_only=False, progress=recorder,
        )
    )
    assert result["cancelled"] is True
    assert result["downloaded"] == []
    assert result["completed_items"] == 0

    recorder2 = _RecordingProgress()
    recorder2._skip = True
    result2 = asyncio.run(
        scraper_env.trigger_media_download(
            table_id=1, vps_id="vps1", table_name="Game",
            filename="Game.vpx", missing_only=False, progress=recorder2,
        )
    )
    assert result2["skipped"] is True
    assert result2["downloaded"] == []


# ── Snapshot copier progress ────────────────────────────────────────


@pytest.fixture()
def snapshot_env(tmp_path, monkeypatch):
    from backend.services.snapshot_service import SnapshotService

    table_dir = tmp_path / "Game (Williams 1997)"
    (table_dir / "pinmame" / "roms").mkdir(parents=True)
    (table_dir / "Game.vpx").write_bytes(b"vpx")
    (table_dir / "Game.vbs").write_text("script")
    (table_dir / "pinmame" / "roms" / "game.zip").write_bytes(b"rom")

    async def fake_get_table(table_id):
        return {
            "folder_path": str(table_dir),
            "filename": "Game.vpx",
            "display_name": "Game",
        }

    import backend.core.database as db

    monkeypatch.setattr(db, "get_table", fake_get_table)
    monkeypatch.setattr(
        SnapshotService, "SNAPSHOT_DIR", tmp_path / "Snapshots"
    )
    return SnapshotService, tmp_path


def test_snapshot_reports_file_counts(snapshot_env):
    SnapshotService, _ = snapshot_env
    store = JobStore()
    job = store.create(
        "update", "table:1", "Game",
        [{"key": "snapshot", "label": "Create safety snapshot"}],
    )
    job.progress.begin_stage("snapshot")

    result = asyncio.run(
        SnapshotService.create_snapshot(
            1, "test", task_id="snap-test-1", progress=job.progress
        )
    )
    assert result["success"] is True
    data = job.to_dict()
    assert data["total"] == 3
    assert data["current"] == 3
    assert data["unit"] == "files"


def test_snapshot_cancel_removes_partial_archive(snapshot_env):
    SnapshotService, tmp_path = snapshot_env
    calls = {"n": 0}

    def cancel_check():
        calls["n"] += 1
        return calls["n"] > 1  # allow one file, then cancel

    result = asyncio.run(
        SnapshotService.create_snapshot(
            1, "test", task_id="snap-test-2", cancel_check=cancel_check
        )
    )
    assert result["success"] is False
    assert result["cancelled"] is True
    snap_dir = tmp_path / "Snapshots" / "1"
    assert not list(snap_dir.glob("*.zip"))


# ── Job endpoints + import end to end ───────────────────────────────


@pytest.fixture(scope="module")
def app_client():
    from fastapi.testclient import TestClient

    import main as main_module

    return TestClient(main_module.app, raise_server_exceptions=False)


@pytest.fixture()
def import_env(tmp_path, monkeypatch):
    """Point the tables dir at tmp and stub the heavy import steps."""
    import backend.core.database as db
    from backend.core.config import config
    from backend.services.table_file_service import TableFileService
    from backend.services.vbs_manager import vbs_manager
    from backend.services.vpx_parser import VPXParser

    monkeypatch.setattr(config, "tables_dir", str(tmp_path / "tables"))

    async def fake_upsert_table(data):
        return 42

    async def fake_get_table(table_id):
        return {
            "id": table_id,
            "display_name": "Test Table",
            "filename": "Test Table.vpx",
            "folder_path": str(tmp_path / "tables" / "Test Table (Williams 1997)"),
            "vps_id": "",
        }

    async def fake_extract_vbs(path):
        return {"success": True}

    async def fake_standardize(table_id):
        return {"success": True}

    monkeypatch.setattr(db, "upsert_table", fake_upsert_table)
    monkeypatch.setattr(db, "get_table", fake_get_table)
    monkeypatch.setattr(vbs_manager, "extract_vbs", fake_extract_vbs)
    monkeypatch.setattr(TableFileService, "standardize_names", fake_standardize)
    monkeypatch.setattr(
        VPXParser, "get_metadata",
        staticmethod(lambda p: {"version": None, "author": None, "display_name": None}),
    )
    monkeypatch.setattr(VPXParser, "get_vbs_hash", staticmethod(lambda p: None))
    monkeypatch.setattr(
        VPXParser, "process_vpx_table", staticmethod(lambda *a, **k: [])
    )
    return tmp_path


def _poll_job(client, job_id, timeout=15.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["state"] != "running":
            return last
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish: {last}")


def test_import_endpoint_returns_job_and_completes(app_client, import_env):
    resp = app_client.post(
        "/api/upload/import-table",
        data={
            "table_name": "Test Table",
            "manufacturer": "Williams",
            "year": "1997",
            "auto_scrape": "false",
        },
        files={"vpx_file": ("Test Table.vpx", b"fake-vpx-bytes")},
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["success"] is True
    job_id = body["job_id"]

    final = _poll_job(app_client, job_id)
    assert final["state"] == "complete", final
    assert final["result"]["success"] is True
    assert final["result"]["id"] == 42
    stages = {s["key"]: s for s in final["stages"]}
    assert stages["send"]["state"] == "done"
    assert stages["save"]["state"] == "done"

    table_dir = import_env / "tables" / "Test Table (Williams 1997)"
    assert (table_dir / "Test Table (Williams 1997).vpx").exists()


def test_import_job_visible_while_running(app_client, import_env, monkeypatch):
    import asyncio as _asyncio

    import backend.core.database as db

    async def slow_upsert(data):
        await _asyncio.sleep(1.5)
        return 42

    # The import no longer extracts a VBS sidecar while saving, so the
    # slow step that keeps the job in the save phase is the DB upsert.
    monkeypatch.setattr(db, "upsert_table", slow_upsert)

    resp = app_client.post(
        "/api/upload/import-table",
        data={
            "table_name": "Slow Table",
            "manufacturer": "Williams",
            "year": "1997",
            "auto_scrape": "false",
        },
        files={"vpx_file": ("Slow Table.vpx", b"fake")},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    mid = app_client.get(f"/api/jobs/{job_id}").json()
    assert mid["state"] == "running"
    assert mid["phase"] == "save"
    stages = {s["key"]: s for s in mid["stages"]}
    assert stages["send"]["state"] == "done"
    assert stages["save"]["state"] == "active"
    assert mid["activity"] == "Saving table to your library"

    final = _poll_job(app_client, job_id)
    assert final["state"] == "complete"


def test_job_not_found(app_client):
    resp = app_client.get("/api/jobs/does-not-exist")
    assert resp.status_code == 404


def test_begin_update_conflict_and_finish_flow(app_client, import_env):
    from backend.services.job_store import job_store

    # A running job for the same table blocks begin-update with a 409.
    blocker = job_store.create(
        "scrape", "table:7", "Test Table",
        [{"key": "lookup", "label": "Look up"}],
    )
    try:
        resp = app_client.post(
            "/api/upload/begin-update/7",
            json={"backup": False, "delete_paths": [], "file_count": 0},
        )
        assert resp.status_code == 409
        assert "already running" in resp.json()["error"]
    finally:
        blocker.fail("cleanup")

    # Happy path: no server phases, job waits in the send phase, then
    # the client finishes it and the lock is released.
    resp = app_client.post(
        "/api/upload/begin-update/7",
        json={"backup": False, "delete_paths": [], "file_count": 2},
    )
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]

    deadline = time.time() + 10
    state = None
    while time.time() < deadline:
        state = app_client.get(f"/api/jobs/{job_id}").json()
        if state["phase"] == "send":
            break
        time.sleep(0.1)
    assert state["state"] == "running"
    assert state["phase"] == "send"
    stages = {s["key"]: s for s in state["stages"]}
    assert stages["snapshot"]["state"] == "skipped"
    assert stages["cleanup"]["state"] == "skipped"
    assert stages["send"]["state"] == "active"

    resp = app_client.post(
        f"/api/jobs/{job_id}/finish",
        json={"outcome": "complete", "summary": "done"},
    )
    assert resp.json()["state"] == "complete"

    # Lock released: another update for the same table can begin.
    resp = app_client.post(
        "/api/upload/begin-update/7",
        json={"backup": False, "delete_paths": [], "file_count": 0},
    )
    assert resp.status_code == 202
    app_client.post(f"/api/jobs/{resp.json()['job_id']}/cancel")


def test_begin_update_cancel_while_waiting(app_client, import_env):
    resp = app_client.post(
        "/api/upload/begin-update/8",
        json={"backup": False, "delete_paths": [], "file_count": 1},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    deadline = time.time() + 10
    while time.time() < deadline:
        state = app_client.get(f"/api/jobs/{job_id}").json()
        if state["phase"] == "send":
            break
        time.sleep(0.1)
    resp = app_client.post(f"/api/jobs/{job_id}/cancel")
    assert resp.json()["state"] == "cancelled"


def _wait_for_send_phase(client, job_id, timeout=10.0):
    deadline = time.time() + timeout
    state = None
    while time.time() < deadline:
        state = client.get(f"/api/jobs/{job_id}").json()
        if state["phase"] == "send":
            return state
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} never reached the send phase: {state}")


def test_begin_update_after_browser_refresh_abandonment(app_client, import_env, monkeypatch):
    # The mega-pass High scenario end to end: the user begins an
    # update, the browser refreshes mid-send (stranding the job in
    # awaiting_client), and later begins the update again. Before the
    # fix the second begin 409'd until the app restarted.
    from backend.services.job_store import job_store

    monkeypatch.setattr(job_store, "awaiting_client_ttl_seconds", 60)
    resp = app_client.post(
        "/api/upload/begin-update/21",
        json={"backup": False, "delete_paths": [], "file_count": 1},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    _wait_for_send_phase(app_client, job_id)

    # Still fresh: a second begin is a genuine conflict.
    resp = app_client.post(
        "/api/upload/begin-update/21",
        json={"backup": False, "delete_paths": [], "file_count": 1},
    )
    assert resp.status_code == 409

    # The browser went away; time passes with no word from it.
    job = job_store.get(job_id)
    job.updated_at = time.time() - 61

    resp = app_client.post(
        "/api/upload/begin-update/21",
        json={"backup": False, "delete_paths": [], "file_count": 1},
    )
    assert resp.status_code == 202, resp.text
    # And the abandoned job reads as cancelled, with the explanation.
    old = app_client.get(f"/api/jobs/{job_id}").json()
    assert old["state"] == "cancelled"
    assert "browser went away" in old["result"]["note"]
    app_client.post(f"/api/jobs/{resp.json()['job_id']}/cancel")


def test_spike_tool_refused_while_job_runs_for_table(app_client, import_env, monkeypatch):
    # Cross-system mutual exclusion at the HTTP seam: a Spike tool
    # operation and a job for the same table can never write at once.
    import backend.core.database as db
    import backend.routers.tools as tools_router
    from backend.services.job_store import job_store

    table_dir = import_env / "tables" / "Test Table (Williams 1997)"

    async def fake_get_table(table_id):
        return {"id": table_id, "folder_path": str(table_dir)}

    monkeypatch.setattr(db, "get_table", fake_get_table)
    placed = []
    monkeypatch.setattr(
        tools_router, "place_set",
        lambda folder, filename: placed.append(filename) or {"success": True},
    )

    blocker = job_store.create(
        "update", "table:31", "Test Table",
        [{"key": "send", "label": "Send updated files"}],
    )
    try:
        resp = app_client.post(
            "/api/tools/spike/place-set",
            json={"table_id": 31, "filename": "set.zip"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert "already running" in body["error"]
        assert placed == []
    finally:
        blocker.fail("cleanup")

    resp = app_client.post(
        "/api/tools/spike/place-set",
        json={"table_id": 31, "filename": "set.zip"},
    )
    assert resp.json()["success"] is True
    assert placed == ["set.zip"]
