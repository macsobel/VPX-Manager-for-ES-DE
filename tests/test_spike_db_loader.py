"""Tests for the sets_db.json loader and the regen JSON emission.

All fixtures are synthetic: small hand-built payloads written to tmp
dirs, never real ROM data. BUNDLED_VERSION is read from the bundled
database itself, never hardcoded: the weekly sets-db workflow
regenerates sets_db.json (bumping db_version) and then runs this
file as its publish gate, so a hardcoded date would fail the gate
on exactly the runs that have an update to publish.
"""

import copy
import importlib.util
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from backend.services.spike import sets_db
from backend.services.spike.sets_db import SetsDBError

REPO_ROOT = Path(__file__).resolve().parents[1]
SPIKE_DIR = REPO_ROOT / "backend" / "services" / "spike"
BUNDLED_VERSION = json.loads(
    (SPIKE_DIR / "sets_db.json").read_text(encoding="utf-8"))["db_version"]
# A version safely newer than whatever is bundled right now, for the
# "downloaded update is adopted" tests.
NEWER_VERSION = (date.fromisoformat(BUNDLED_VERSION)
                 + timedelta(days=30)).isoformat()


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


regen = _load("regen_sets_data_loader_test", SPIKE_DIR / "regen_sets_data.py")

from tests.test_spike_sets_data import SNIPPET  # noqa: E402


def make_payload(db_version=NEWER_VERSION, title="Demo LE 1.00.0"):
    """A minimal valid payload with one synthetic set."""
    return {
        "format_version": 1,
        "db_version": db_version,
        "upstream": {"repo": "VPMUnleashed/vpmu", "commit": None},
        "attribution": "Synthetic BSD attribution for tests.",
        "data": {
            "spike2_root": [["root/lib/libc.so.6", 10, 0x11111111]],
            "spike2_sets": [{
                "set": "demo_100h", "folder": "demo_le", "title": title,
                "kernel": ["boot/zImage", 20, 0x22222222],
                "own": [["game", 30, 0x33333333]],
            }],
            "spike1_sets": [{
                "set": "demo1_100", "folder": "demo1", "title": "Demo 1",
                "video_key": False, "files": [["a.bin", 1, 0x1]],
            }],
            "cgc_roms": {"pf": [["pf.bin", 2, 0x2]]},
            "fh2_roms": [["fh.bin", 3, 0x3]],
        },
    }


def write_downloaded(support_dir: Path, payload) -> Path:
    path = support_dir / "sets_db.json"
    if isinstance(payload, bytes):
        path.write_bytes(payload)
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.fixture()
def support(tmp_path):
    return tmp_path / "support"


# ── Bundled loading ─────────────────────────────────────────────────


def test_bundled_loads_and_matches_known_values(support):
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"
    assert db.db_version == BUNDLED_VERSION
    entry = next(s for s in db.SPIKE2_SETS if s["set"] == "swars_131h")
    assert entry["kernel"] == ("boot/zImage", 0x005C2EA8, 0xEEC4346E)
    assert isinstance(entry["kernel"], tuple)
    assert all(isinstance(f, tuple) for f in db.SPIKE2_ROOT)


def test_bundled_missing_raises(tmp_path):
    with pytest.raises(SetsDBError):
        sets_db.load_database(support_dir=tmp_path,
                              bundled=tmp_path / "nope.json")


# ── Downloaded adoption (date monotonicity) ─────────────────────────


def test_downloaded_newer_date_adopted(support):
    support.mkdir()
    write_downloaded(support, make_payload(db_version=NEWER_VERSION))
    db = sets_db.load_database(support_dir=support)
    assert db.source == "downloaded"
    assert db.db_version == NEWER_VERSION
    assert db.SPIKE2_SETS[0]["set"] == "demo_100h"


def test_downloaded_older_date_rejected(support):
    support.mkdir()
    write_downloaded(support, make_payload(db_version="2026-01-01"))
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"
    assert db.db_version == BUNDLED_VERSION


def test_downloaded_same_date_different_content_adopted(support):
    support.mkdir()
    write_downloaded(support, make_payload(db_version=BUNDLED_VERSION))
    db = sets_db.load_database(support_dir=support)
    assert db.source == "downloaded"
    assert db.db_version == BUNDLED_VERSION
    assert db.SPIKE2_SETS[0]["set"] == "demo_100h"


def test_downloaded_same_date_identical_content_uses_bundled(support):
    support.mkdir()
    bundled_payload = json.loads(sets_db.bundled_path().read_text())
    write_downloaded(support, bundled_payload)
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"  # identical content: no adoption, no error
    assert db.db_version == BUNDLED_VERSION


def test_downloaded_newer_date_identical_content_not_adopted(support):
    support.mkdir()
    payload = json.loads(sets_db.bundled_path().read_text())
    payload["db_version"] = NEWER_VERSION  # newer stamp, same data
    write_downloaded(support, payload)
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"


def test_downloaded_update_picked_up_mid_session(support):
    support.mkdir()
    first = sets_db.load_database(support_dir=support)
    assert first.source == "bundled"
    write_downloaded(support, make_payload(db_version=NEWER_VERSION))
    second = sets_db.load_database(support_dir=support)
    assert second.source == "downloaded"
    assert second.db_version == NEWER_VERSION


# ── Bad downloaded copies are ignored ───────────────────────────────


def test_corrupt_json_downloaded_ignored(support):
    support.mkdir()
    write_downloaded(support, b"{not json at all")
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"


@pytest.mark.parametrize("mutate", [
    # crc out of range
    lambda p: p["data"]["spike2_root"][0].__setitem__(2, 0x1_0000_0000),
    # bool size (bool is an int subclass — must be rejected)
    lambda p: p["data"]["spike2_root"][0].__setitem__(1, True),
    # missing required key
    lambda p: p["data"].pop("fh2_roms"),
    # bad db_version (not a real date)
    lambda p: p.__setitem__("db_version", "2026-13-40"),
    # video_key not a real bool
    lambda p: p["data"]["spike1_sets"][0].__setitem__("video_key", 1),
    # extra key in a spike2 set dict
    lambda p: p["data"]["spike2_sets"][0].__setitem__("extra", 1),
    # wrong upstream repo
    lambda p: p["upstream"].__setitem__("repo", "someone/else"),
])
def test_schema_invalid_downloaded_ignored(support, mutate):
    support.mkdir()
    payload = make_payload(db_version="2027-06-01")
    mutate(payload)
    write_downloaded(support, payload)
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"


def test_oversized_list_rejected_by_validator():
    payload = make_payload()
    payload["data"]["spike2_root"] = [["f", 0, 0]] * 100_001
    with pytest.raises(SetsDBError):
        sets_db.validate_payload(payload)


def test_parse_database_bytes_size_cap():
    raw = b" " * (16 * 1024 * 1024 + 1)
    with pytest.raises(SetsDBError):
        sets_db.parse_database_bytes(raw, "downloaded")


def test_parse_database_bytes_roundtrip_shapes():
    raw = json.dumps(make_payload()).encode("utf-8")
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert db.SPIKE2_SETS[0]["kernel"] == ("boot/zImage", 20, 0x22222222)
    assert db.SPIKE2_SETS[0]["own"] == [("game", 30, 0x33333333)]
    assert db.SPIKE1_SETS[0]["files"] == [("a.bin", 1, 0x1)]
    assert db.CGC_ROMS == {"pf": [("pf.bin", 2, 0x2)]}
    assert db.FH2_ROMS == [("fh.bin", 3, 0x3)]
    assert db.version == db.db_version == NEWER_VERSION


# ── Regen JSON emission ─────────────────────────────────────────────


def test_regen_payload_roundtrip_through_validator():
    parsed = regen.parse_sets_data(SNIPPET)
    payload = regen.build_payload(parsed, "2026-12-14",
                                  upstream_commit="abc123")
    assert payload["db_version"] == "2026-12-14"
    assert payload["upstream"] == {"repo": "VPMUnleashed/vpmu",
                                   "commit": "abc123"}
    assert "BSD" in payload["attribution"]
    raw = regen.render_data_file(payload)
    assert raw.endswith(b"\n")
    db = sets_db.parse_database_bytes(raw, "bundled")
    assert db.SPIKE2_SETS[0]["set"] == "demo_100h"
    assert db.SPIKE2_SETS[0]["kernel"] == ("boot/zImage", 0x2000, 0x1234ABCD)
    # deterministic: same payload renders byte-identically
    assert regen.render_data_file(payload) == raw


def test_regen_manifest_shape():
    parsed = regen.parse_sets_data(SNIPPET)
    payload = regen.build_payload(parsed, "2026-12-14")
    data_bytes = regen.render_data_file(payload)
    manifest = json.loads(regen.render_manifest(payload, data_bytes))
    import hashlib
    assert manifest["db_version"] == "2026-12-14"
    assert manifest["data_file"] == "sets_db.json"
    assert manifest["sha256"] == hashlib.sha256(data_bytes).hexdigest()
    assert manifest["size"] == len(data_bytes)
    assert manifest["upstream_commit"] is None
    assert manifest["counts"]["spike2_sets"] == 2


def test_regen_no_change_writes_nothing(tmp_path):
    parsed = regen.parse_sets_data(SNIPPET)
    data_path = tmp_path / "sets_db.json"
    manifest_path = tmp_path / "sets_db.manifest.json"
    payload, changed, _old = regen.write_database(
        parsed, db_version="2026-12-14",
        data_path=data_path, manifest_path=manifest_path)
    assert changed
    first_bytes = data_path.read_bytes()
    first_manifest = manifest_path.read_bytes()

    payload2, changed2, old2 = regen.write_database(
        parsed, db_version="2026-12-15",
        data_path=data_path, manifest_path=manifest_path)
    assert not changed2  # identical data: nothing written, stamp untouched
    assert old2 == "2026-12-14"
    assert data_path.read_bytes() == first_bytes
    assert manifest_path.read_bytes() == first_manifest


def test_regen_same_day_change_rewrites_with_same_date(tmp_path):
    parsed = regen.parse_sets_data(SNIPPET)
    data_path = tmp_path / "sets_db.json"
    manifest_path = tmp_path / "sets_db.manifest.json"
    regen.write_database(parsed, db_version="2026-12-14",
                         data_path=data_path, manifest_path=manifest_path)
    changed_parsed = copy.deepcopy(parsed)
    changed_parsed["spike2_sets"][0]["title"] = "Demo LE 1.01.0"
    payload, changed, old = regen.write_database(
        changed_parsed, db_version="2026-12-14",
        data_path=data_path, manifest_path=manifest_path)
    assert changed and old == "2026-12-14"
    assert payload["db_version"] == "2026-12-14"  # same-day stamp kept
    on_disk = json.loads(data_path.read_text())
    assert on_disk["data"]["spike2_sets"][0]["title"] == "Demo LE 1.01.0"


@pytest.mark.parametrize("bad_name", ["../escape", "a/b", "a\\b", "", "..", "."])
def test_validator_rejects_unsafe_set_and_folder_names(bad_name):
    base = json.loads(sets_db.bundled_path().read_text(encoding="utf-8"))
    for field in ("set", "folder"):
        mutated = copy.deepcopy(base)
        mutated["data"]["spike2_sets"][0][field] = bad_name
        with pytest.raises(sets_db.SetsDBError):
            sets_db.validate_payload(mutated)
