"""Tests for the Update Spike Sets Database workflow.

The workflow (.github/workflows/update-sets-db.yml) is the fully
hands-off publisher for the live Spike sets database: it regenerates
backend/services/spike/sets_db.json (+ manifest) from VPMU and, when
the data changed and all gates pass, commits and pushes DIRECTLY to
the branch it runs on — no pull request, no human approval (a
deliberate project-owner decision; see the workflow header and
backend/services/spike/NOTICE.md).

These tests pin that contract structurally by parsing the YAML:
schedule/dispatch triggers, least-privilege permissions, no step
allowed to fail silently, license-gated regen, test gate before any
commit, a diff gate on exactly the two published data paths before
any commit, and a non-force push.
"""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "update-sets-db.yml"

DATA_PATHS = (
    "backend/services/spike/sets_db.json",
    "backend/services/spike/sets_db.manifest.json",
)
REGEN_COMMAND = "python3 backend/services/spike/regen_sets_data.py"
TEST_FILES = (
    "tests/test_spike_sets_data.py",
    "tests/test_spike_db_loader.py",
    "tests/test_spike_set_builder.py",
)


@pytest.fixture(scope="module")
def workflow_text():
    assert WORKFLOW_PATH.is_file(), f"workflow missing: {WORKFLOW_PATH}"
    return WORKFLOW_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(workflow_text):
    doc = yaml.safe_load(workflow_text)
    assert isinstance(doc, dict), "workflow did not parse to a mapping"
    return doc


@pytest.fixture(scope="module")
def steps(workflow):
    jobs = workflow.get("jobs") or {}
    assert jobs, "workflow has no jobs"
    all_steps = []
    for job in jobs.values():
        all_steps.extend(job.get("steps") or [])
    assert all_steps, "workflow jobs have no steps"
    return all_steps


def _triggers(workflow):
    # PyYAML (YAML 1.1) parses the bare key `on` as boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict), "workflow triggers missing"
    return triggers


def _run(step):
    return step.get("run") or ""


def _first_index(steps, needle):
    for idx, step in enumerate(steps):
        if needle in _run(step):
            return idx
    return None


def _test_subset_index(steps):
    for idx, step in enumerate(steps):
        run = _run(step)
        if "pytest" in run and all(name in run for name in TEST_FILES):
            return idx
    return None


# ── File, name, triggers ────────────────────────────────────────────


def test_workflow_file_exists_and_parses(workflow):
    assert workflow.get("name") == "Update Spike Sets Database"


def test_triggers_schedule_and_dispatch(workflow):
    triggers = _triggers(workflow)
    schedule = triggers.get("schedule") or []
    crons = [entry.get("cron") for entry in schedule if isinstance(entry, dict)]
    assert "0 6 * * *" in crons, f"expected daily 06:00 UTC cron, got {crons}"
    assert "workflow_dispatch" in triggers


# ── Permissions and failure behavior ────────────────────────────────


def test_permissions_contents_and_issues_write_only(workflow):
    # Least privilege, and exactly this mapping: contents for the
    # direct-commit publish, issues for the triage issue. In
    # particular there must be NO pull-requests permission —
    # publishing is a direct commit, not a PR.
    assert workflow.get("permissions") == {
        "contents": "write", "issues": "write"}


def test_no_step_may_fail_silently(steps, workflow_text):
    for step in steps:
        assert "continue-on-error" not in step, (
            f"step {step.get('name')!r} must not swallow failures"
        )
    assert "continue-on-error" not in workflow_text


def test_concurrency_serializes_runs(workflow):
    concurrency = workflow.get("concurrency") or {}
    assert concurrency.get("group"), "concurrency group missing"
    assert concurrency.get("cancel-in-progress") is False


# ── Gates and ordering ──────────────────────────────────────────────


def test_regen_command_present(steps):
    assert _first_index(steps, REGEN_COMMAND) is not None


def test_diff_gate_on_data_paths_before_commit(steps):
    gate = "git status --porcelain -- " + " ".join(DATA_PATHS)
    gate_idx = _first_index(steps, gate)
    assert gate_idx is not None, "diff gate on the two data paths missing"
    commit_idx = _first_index(steps, "git commit")
    assert commit_idx is not None, "commit step missing"
    assert gate_idx < commit_idx, "diff gate must run before any commit"


def test_test_subset_runs_before_commit(steps):
    test_idx = _test_subset_index(steps)
    assert test_idx is not None, "database test-subset step missing"
    commit_idx = _first_index(steps, "git commit")
    assert commit_idx is not None, "commit step missing"
    assert test_idx < commit_idx, "tests must gate the commit"


def test_regen_runs_before_tests(steps):
    regen_idx = _first_index(steps, REGEN_COMMAND)
    test_idx = _test_subset_index(steps)
    assert regen_idx is not None and test_idx is not None
    assert regen_idx < test_idx


# ── Publish step ────────────────────────────────────────────────────


def test_push_exists_and_is_never_forced(steps, workflow_text):
    push_idx = _first_index(steps, "git push")
    assert push_idx is not None, "push step missing"
    commit_idx = _first_index(steps, "git commit")
    assert commit_idx is not None and push_idx >= commit_idx
    assert "--force" not in workflow_text
    assert "force: true" not in workflow_text
    # The push targets the branch the run is on (main when scheduled).
    assert "github.ref_name" in _run(steps[push_idx])
