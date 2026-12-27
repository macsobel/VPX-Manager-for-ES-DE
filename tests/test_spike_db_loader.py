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
    """A minimal valid payload with one synthetic set per family."""
    all_os = {"windows": True, "macos": True, "linux": True}
    win_only = {"windows": True, "macos": False, "linux": False}
    return {
        "format_version": 3,
        "db_version": db_version,
        "upstream": {"repo": "VPMUnleashed/vpmu", "commit": None},
        "attribution": "Synthetic BSD attribution for tests.",
        "data": {
            "spike2_root": [["root/lib/libc.so.6", 10, 0x11111111]],
            "spike2_sets": [{
                "set": "demo_100h", "folder": "demo_le", "title": title,
                "kernel": ["boot/zImage", 20, 0x22222222],
                "own": [["game", 30, 0x33333333]],
                "family": "spike2", "input_kind": "card_image",
                "key_required": False, "parts": [],
                "playable": dict(all_os),
                "display_layout": [{"width": 1360, "height": 768}],
            }],
            "spike1_sets": [{
                "set": "demo1_100", "folder": "demo1", "title": "Demo 1",
                "video_key": False, "files": [["a.bin", 1, 0x1]],
                "family": "spike1", "input_kind": "spk",
                "key_required": False, "parts": [],
                "playable": dict(all_os), "display_layout": [],
            }],
            "cgc_roms": {"pf": [["pf.bin", 2, 0x2]]},
            "fh2_roms": [["fh.bin", 3, 0x3]],
            "ww_roms": [["ww.bin", 4, 0x4]],
            "totan_files": [["totan.bin", 5, 0x5]],
            "cgc_sets": [{
                "set": "demo_100", "title": "Demo CGC", "code": "1.00",
                "roms": "pf",
                "family": "cgc", "input_kind": "card_image",
                "key_required": False, "parts": [],
                "playable": dict(all_os),
                "display_layout": [{"width": 1280, "height": 768}],
            }],
            "pedretti_sets": [{
                "set": "demo2_10", "title": "Demo Pedretti", "code": "1.0",
                "roms": "fh2_roms",
                "family": "pedretti", "input_kind": "code_package",
                "key_required": False, "parts": [],
                "playable": dict(all_os), "display_layout": [],
            }],
            "spooky_sets": [{
                "set": "demo3_100", "title": "Demo Spooky", "code": "1.0.0",
                "files": [["d.bin", 6, 0x6]],
                "unity": {"version": "2022.3.6f1", "changeset": "abc123"},
                "family": "spooky", "input_kind": "ed",
                "key_required": False,
                "parts": [{"kind": "unity_player",
                           "detail": "Unity 2022.3.6f1", "approx_mb": 18}],
                "playable": dict(win_only), "display_layout": [],
            }],
            "proc_sets": [{
                "set": "demo4_100", "title": "Demo AP", "code": "1.0",
                "package": "demo.pkg", "maker": "American Pinball",
                "files": [["p.bin", 7, 0x7]], "unity": None,
                "family": "american_pinball", "input_kind": "pkg",
                "key_required": True,
                "parts": [{"kind": "python_kit",
                           "detail": "Python 2.7 and its packages",
                           "approx_mb": 32}],
                "playable": dict(win_only),
                "display_layout": [{"width": 1366, "height": 768}],
            }],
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
    # bool size (bool is an int subclass, must be rejected)
    lambda p: p["data"]["spike2_root"][0].__setitem__(1, True),
    # missing required key
    lambda p: p["data"].pop("fh2_roms"),
    # bad db_version (not a real date)
    lambda p: p.__setitem__("db_version", "2026-13-40"),
    # wrong upstream repo
    lambda p: p["upstream"].__setitem__("repo", "someone/else"),
    # format_version set back to 1
    lambda p: p.__setitem__("format_version", 1),
])
def test_schema_invalid_downloaded_ignored(support, mutate):
    support.mkdir()
    payload = make_payload(db_version="2027-06-01")
    mutate(payload)
    write_downloaded(support, payload)
    db = sets_db.load_database(support_dir=support)
    assert db.source == "bundled"


@pytest.mark.parametrize("mutate,list_attr", [
    # video_key not a real bool
    (lambda p: p["data"]["spike1_sets"][0].__setitem__("video_key", 1), "SPIKE1_SETS"),
    # wrong family for spike2 set
    (lambda p: p["data"]["spike2_sets"][0].__setitem__("family", "cgc"), "SPIKE2_SETS"),
    # invalid part kind
    (lambda p: p["data"]["spooky_sets"][0]["parts"][0].__setitem__("kind", "other"), "SPOOKY_SETS"),
    # missing playable OS key
    (lambda p: p["data"]["spike2_sets"][0]["playable"].pop("linux"), "SPIKE2_SETS"),
    # cgc_sets roms key not in cgc_roms
    (lambda p: p["data"]["cgc_sets"][0].__setitem__("roms", "nope"), "CGC_SETS"),
    # proc_sets family disagrees with maker
    (lambda p: p["data"]["proc_sets"][0].__setitem__("family", "spooky"), "PROC_SETS"),
    # missing display_layout height key
    (lambda p: p["data"]["spike2_sets"][0]["display_layout"][0].pop("height"), "SPIKE2_SETS"),
])
def test_per_set_invalid_downloaded_adopted_and_skipped(tmp_path, mutate, list_attr):
    support = tmp_path / "support"
    support.mkdir()
    bundled_file = tmp_path / "bundled.json"
    bundled_file.write_text(
        json.dumps(make_payload(db_version=BUNDLED_VERSION, title="Bundled LE")),
        encoding="utf-8",
    )
    payload = make_payload(db_version="2027-06-01")
    mutate(payload)
    write_downloaded(support, payload)
    db = sets_db.load_database(support_dir=support, bundled=bundled_file)
    assert db.source == "downloaded"
    assert getattr(db, list_attr) == []
    assert len(db.skipped_sets) == 1
    assert db.skipped_sets[0]["reason"]


def test_extra_key_in_set_adopted_and_preserved(tmp_path):
    support = tmp_path / "support"
    support.mkdir()
    bundled_file = tmp_path / "bundled.json"
    bundled_file.write_text(
        json.dumps(make_payload(db_version=BUNDLED_VERSION, title="Bundled LE")),
        encoding="utf-8",
    )
    payload = make_payload(db_version="2027-06-01")
    payload["data"]["spike2_sets"][0]["extra"] = 1
    write_downloaded(support, payload)
    db = sets_db.load_database(support_dir=support, bundled=bundled_file)
    assert db.source == "downloaded"
    assert len(db.SPIKE2_SETS) == 1
    assert db.SPIKE2_SETS[0]["set"] == "demo_100h"
    assert db.skipped_sets == []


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
    assert db.WW_ROMS == [("ww.bin", 4, 0x4)]
    assert db.TOTAN_FILES == [("totan.bin", 5, 0x5)]
    assert db.CGC_SETS[0]["roms"] == "pf"
    assert db.CGC_SETS[0]["family"] == "cgc"
    assert db.PEDRETTI_SETS[0]["roms"] == "fh2_roms"
    assert db.SPOOKY_SETS[0]["files"] == [("d.bin", 6, 0x6)]
    assert db.SPOOKY_SETS[0]["unity"]["version"] == "2022.3.6f1"
    assert db.PROC_SETS[0]["maker"] == "American Pinball"
    assert db.PROC_SETS[0]["key_required"] is True
    assert db.SPIKE2_SETS[0]["family"] == "spike2"
    assert db.SPIKE2_SETS[0]["display_layout"] == [{"width": 1360, "height": 768}]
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
    for field in ("set", "folder"):
        mutated = make_payload()
        mutated["data"]["spike2_sets"][0][field] = bad_name
        raw = json.dumps(mutated).encode("utf-8")
        db = sets_db.parse_database_bytes(raw, "downloaded")
        assert db.SPIKE2_SETS == []
        assert len(db.skipped_sets) == 1
        assert db.skipped_sets[0]["family"] == "spike2"
        assert db.skipped_sets[0]["reason"]


def test_spooky_scooby_with_folder_loads():
    payload = make_payload()
    payload["data"]["spooky_sets"][0]["input_kind"] = "scooby"
    payload["data"]["spooky_sets"][0]["folder"] = "scooby_doo"
    raw = json.dumps(payload).encode("utf-8")
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert len(db.SPOOKY_SETS) == 1
    assert db.SPOOKY_SETS[0]["input_kind"] == "scooby"
    assert db.SPOOKY_SETS[0]["folder"] == "scooby_doo"
    assert db.skipped_sets == []


def test_top_level_quarantine_loads():
    payload = make_payload()
    payload["quarantine"] = [
        {"set": "mystery_100", "family": "spooky", "reason": "unknown input kind"},
    ]
    raw = json.dumps(payload).encode("utf-8")
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert db.quarantine == [
        {"set": "mystery_100", "family": "spooky", "reason": "unknown input kind"},
    ]
    assert db.skipped_sets == []


def test_unknown_top_level_and_data_keys_ignored():
    payload = make_payload()
    payload["future_top_level"] = {"note": "additive"}
    payload["data"]["future_section"] = [1, 2, 3]
    raw = json.dumps(payload).encode("utf-8")
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert len(db.SPIKE2_SETS) == 1
    assert db.skipped_sets == []


def test_graceful_degradation_unknown_maker_skips_only_that_entry(monkeypatch):
    """Simulating an older loader that does not know Dutch Pinball:
    the regenerated bundled database loads cleanly, skipping only the
    Dutch Pinball entries into skipped_sets without rejecting the whole database."""
    raw = Path(sets_db.__file__).with_name("sets_db.json").read_bytes()
    baseline = sets_db.parse_database_bytes(raw, "downloaded")
    expected_dutch = {
        s["set"] for s in baseline.PROC_SETS if s["maker"] == "Dutch Pinball"
    }
    assert expected_dutch

    older_map = {
        k: v for k, v in sets_db._PROC_MAKER_FAMILY.items()
        if k != "Dutch Pinball"
    }
    monkeypatch.setattr(sets_db, "_PROC_MAKER_FAMILY", older_map)
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert len(db.SPOOKY_SETS) == len(baseline.SPOOKY_SETS)
    assert {s["set"] for s in db.PROC_SETS} == (
        {s["set"] for s in baseline.PROC_SETS} - expected_dutch
    )
    assert {s["set"] for s in db.skipped_sets} == expected_dutch


def test_graceful_degradation_unknown_spooky_input_kind_skips_only_that_entry(
    monkeypatch,
):
    """Simulating an older loader that does not know spooky input_kind 'pkg':
    spooky pkg entries are skipped while the rest of the DB loads."""
    raw = Path(sets_db.__file__).with_name("sets_db.json").read_bytes()
    baseline = sets_db.parse_database_bytes(raw, "downloaded")
    expected_pkg = {
        s["set"] for s in baseline.SPOOKY_SETS if s["input_kind"] == "pkg"
    }
    assert expected_pkg

    monkeypatch.setattr(
        sets_db, "_SPOOKY_INPUT_KINDS", sets_db._SPOOKY_INPUT_KINDS - {"pkg"}
    )
    db = sets_db.parse_database_bytes(raw, "downloaded")
    assert {s["set"] for s in db.SPOOKY_SETS} == (
        {s["set"] for s in baseline.SPOOKY_SETS} - expected_pkg
    )
    assert len(db.PROC_SETS) == len(baseline.PROC_SETS)
    assert {s["set"] for s in db.skipped_sets} == expected_pkg
