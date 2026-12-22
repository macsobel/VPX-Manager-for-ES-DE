"""Tests for the Spike pipeline wiring (classify / expected / pipeline).

All fixtures are synthetic: zips built in tmp dirs with made-up file
names and dummy bytes. ``set_builder.build_set`` and the parallel
``vpmu_setup`` readiness service are faked — the readiness module is
injected into ``sys.modules`` because spike_service imports it lazily
(and it may not exist yet).
"""

import sys
import types
import zipfile
from pathlib import Path

import pytest

import backend.services
from backend.services import spike_service
from backend.services.spike import nix_layout, set_builder
from backend.services.spike_service import (
    classify_game_code_file,
    expected_for_script,
    run_spike_pipeline,
)

WIRED_SWARS = (
    'Const cGameName = "swars_131h"\n'
    'LoadVPMALT "", "spike2.vbs", 3.61\n'
)

SWARS_IMAGE = "star_wars_le-1_31_0.Release.8G.sdcard.raw.zip"
GODZILLA_IMAGE = "godzilla_le-1_16_0.Release.8G.sdcard.raw.zip"
UNKNOWN_IMAGE = "unknown_game_le-9_99_9.Release.8G.sdcard.raw.zip"


# ── Helpers ─────────────────────────────────────────────────────────


def make_zip(path: Path, entries: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def make_set_zip(path: Path, game_id: str = "star_wars_le") -> Path:
    return make_zip(
        path,
        {
            f"games/{game_id}/somefile.bin": b"synthetic game bytes",
            "usr/local/spike/VERSION.txt": "1.31.0\n",
        },
    )


def make_sd_image(path: Path) -> Path:
    """A zip whose name is a Stern SD-image name, holding a dummy .raw."""
    return make_zip(path, {path.name[: -len(".zip")]: b"synthetic raw bytes"})


def make_table(tmp_path, script_text, name="Sidecar Table (Stern 2020)"):
    table = tmp_path / name
    table.mkdir()
    (table / "Sidecar Table.vpx").write_bytes(b"not a real vpx file")
    (table / "Sidecar Table.vbs").write_text(script_text, encoding="utf-8")
    return table


def _fake_vpmu_setup(ready=True, message=""):
    module = types.ModuleType("backend.services.vpmu_setup")
    module.find_vpmu_cli = lambda *args, **kwargs: None
    module.check_readiness = lambda repair=False: {
        "ready": ready,
        "missing": [] if ready else ["plugin"],
        "message": message,
        "ini_pending": False,
        "enabled": ready,
        "plugin_present": ready,
        "scripts": [],
        "vpx_version_ok": True,
        "user_dir": "/tmp/fake-user",
        "ini_path": "/tmp/fake-user/VPinballX.ini",
    }
    return module


@pytest.fixture
def fake_readiness(monkeypatch):
    """Inject a ready vpmu_setup so pipeline tests are deterministic."""

    def install(ready=True, message=""):
        module = _fake_vpmu_setup(ready=ready, message=message)
        monkeypatch.setitem(sys.modules, "backend.services.vpmu_setup", module)
        monkeypatch.setattr(backend.services, "vpmu_setup", module, raising=False)
        return module

    install(ready=True)
    return install


def _successful_build(calls):
    def fake_build_set(image_path, out_dir, expected_set=None, db=None, progress=None, **kwargs):
        calls.append({"image_path": image_path, "expected_set": expected_set})
        out_dir = Path(out_dir)
        make_set_zip(out_dir / f"{expected_set}.zip")
        return {
            "success": True,
            "set": expected_set,
            "path": str(out_dir / f"{expected_set}.zip"),
            "notes": [],
            "error": None,
            "already_present": False,
        }

    return fake_build_set


# ── classify_game_code_file ─────────────────────────────────────────


def test_classify_set_zip_named_required_is_match(tmp_path):
    path = make_set_zip(tmp_path / "swars_131h.zip")
    result = classify_game_code_file(path, "swars_131h")
    assert result["state"] == "match"
    assert result["set"] == "swars_131h"


def test_classify_misnamed_set_zip_with_right_contents_is_match(tmp_path):
    path = make_set_zip(tmp_path / "download.zip", game_id="star_wars_le")
    result = classify_game_code_file(path, "swars_131h")
    assert result["state"] == "match"
    assert result["set"] == "swars_131h"


def test_classify_other_game_image_is_incompatible(tmp_path):
    path = make_sd_image(tmp_path / GODZILLA_IMAGE)
    result = classify_game_code_file(path, "swars_131h")
    assert result["state"] == "incompatible"
    assert result["set"] == "godzilla_116h"


def test_classify_unknown_image_is_unrecognized(tmp_path):
    path = make_sd_image(tmp_path / UNKNOWN_IMAGE)
    result = classify_game_code_file(path, "swars_131h")
    assert result["state"] == "unrecognized"
    assert result["set"] is None


def test_classify_plain_rom_zip_is_not_game_code(tmp_path):
    path = make_zip(tmp_path / "taf_l7.zip", {"cpu.bin": b"\x00" * 64})
    result = classify_game_code_file(path, "swars_131h")
    assert result["state"] == "not_game_code"


def test_classify_known_set_with_no_required_set_is_incompatible(tmp_path):
    # Documented choice: with no required set, an exact known set is
    # "incompatible" (real game code this table cannot use).
    path = make_sd_image(tmp_path / SWARS_IMAGE)
    result = classify_game_code_file(path, None)
    assert result["state"] == "incompatible"
    assert result["set"] == "swars_131h"


# ── expected_for_script ─────────────────────────────────────────────


def test_expected_for_script_plain_table_is_none():
    script = (
        "' Attack From Mars (Bally 1995)\n"
        'Const cGameName = "afm_113"\n'
        'LoadVPM "02000000", "WPC.VBS", 3.26\n'
    )
    assert expected_for_script(script) is None


def test_expected_for_script_wired_swars():
    result = expected_for_script(WIRED_SWARS)
    assert result["set"] == "swars_131h"
    assert result["folder"] == "star_wars_le"
    assert result["version"] == "1.31.0"
    assert result["image_display"] == (
        "star_wars_le-1_31_0.Release.*G.sdcard.raw.zip"
    )


def test_expected_for_script_convertible_godzilla():
    script = (
        "' Godzilla Limited Edition (Stern 2021)\n"
        'Const cGameName = "godzilla"\n'
        'LoadVPM "01560000", "SEGA.VBS", 3.10\n'
        "Dim mMagnaSave2\n"
        "magnettimer002.Enabled = 1\n"
    )
    result = expected_for_script(script)
    assert result["set"] == "godzilla_116h"
    assert result["folder"] == "godzilla_le"


# ── run_spike_pipeline ──────────────────────────────────────────────


def test_pipeline_builds_set_from_image(tmp_path, monkeypatch, fake_readiness):
    table = make_table(tmp_path, WIRED_SWARS)
    make_sd_image(table / SWARS_IMAGE)
    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    result = run_spike_pipeline(table)

    assert result["ran"] is True
    assert result["success"] is True
    assert result["error"] == ""
    assert result["match_state"] == "match"
    assert calls and calls[0]["expected_set"] == "swars_131h"
    assert result["status"]["set_status"] == "present"
    assert (table / "pinmame" / "roms" / "swars_131h.zip").is_file()


def test_pipeline_build_failure_carries_error(tmp_path, monkeypatch, fake_readiness):
    table = make_table(tmp_path, WIRED_SWARS)
    make_sd_image(table / SWARS_IMAGE)

    def failing_build(image_path, out_dir, expected_set=None, db=None, progress=None, **kwargs):
        return {
            "success": False,
            "set": expected_set,
            "path": None,
            "notes": [],
            "error": "no set for this code version",
            "already_present": False,
        }

    monkeypatch.setattr(set_builder, "build_set", failing_build)

    result = run_spike_pipeline(table)

    assert result["success"] is False
    assert "no set for this code version" in result["error"]
    assert result["status"]["set_status"] != "present"


def test_pipeline_incompatible_image_is_not_built(
    tmp_path, monkeypatch, fake_readiness
):
    table = make_table(tmp_path, WIRED_SWARS)
    make_sd_image(table / GODZILLA_IMAGE)
    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    result = run_spike_pipeline(table)

    assert calls == []
    assert result["success"] is False
    assert result["match_state"] == "incompatible"
    assert GODZILLA_IMAGE in result["error"]


def test_pipeline_renames_misnamed_set_zip_in_roms(
    tmp_path, monkeypatch, fake_readiness
):
    table = make_table(tmp_path, WIRED_SWARS)
    roms = table / "pinmame" / "roms"
    make_set_zip(roms / "some_download.zip", game_id="star_wars_le")
    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    result = run_spike_pipeline(table)

    assert result["success"] is True
    assert calls == []
    assert (roms / "swars_131h.zip").is_file()
    assert not (roms / "some_download.zip").exists()
    assert result["status"]["set_status"] == "present"


def test_pipeline_readiness_not_ready_blocks_success(
    tmp_path, monkeypatch, fake_readiness
):
    table = make_table(tmp_path, WIRED_SWARS)
    make_set_zip(table / "pinmame" / "roms" / "swars_131h.zip")
    fake_readiness(ready=False, message="VPMU is not set up yet.")

    result = run_spike_pipeline(table)

    assert result["readiness"]["ready"] is False
    assert result["success"] is False
    assert result["error"] == "VPMU is not set up yet."


def test_pipeline_readiness_ready_leaves_result_unaffected(
    tmp_path, monkeypatch, fake_readiness
):
    table = make_table(tmp_path, WIRED_SWARS)
    make_set_zip(table / "pinmame" / "roms" / "swars_131h.zip")
    fake_readiness(ready=True)

    result = run_spike_pipeline(table)

    assert result["readiness"]["ready"] is True
    assert result["success"] is True
    assert result["error"] == ""


def test_pipeline_not_relevant_table_does_not_run(tmp_path, fake_readiness):
    table = make_table(
        tmp_path, "' A normal table\nConst SomeNumber = 42\n", name="Plain (Bally 1995)"
    )
    result = run_spike_pipeline(table)
    assert result["ran"] is False
    assert result["success"] is False


SCRIPTLESS_EVILDEAD = (
    'ExecuteGlobal GetTextFile("controller.vbs")\n'
    'Set Controller = CreateObject("VPMU.Controller")\n'
    'Controller.GameName = "evildead_261030"\n'
    "Controller.Run\n"
)

WIRED_MMR = (
    'Const cGameName = "mmr_300"\n'
    'LoadVPMALT "", "WPC.VBS", 3.61\n'
    'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName\n'
)

WIRED_PULPF = (
    'Const cGameName = "pulpf_102"\n'
    'LoadVPMALT "", "cgc.vbs", 3.61\n'
)


def test_pipeline_writes_nix_for_scriptless_evildead(tmp_path, fake_readiness):
    table = make_table(tmp_path, SCRIPTLESS_EVILDEAD, name="Evil Dead (Spooky)")
    make_zip(
        table / "pinmame" / "roms" / "evildead_261030.zip",
        {"game.bin": b"synthetic"},
    )

    result = run_spike_pipeline(table)

    assert result["success"] is True, result["error"]
    assert any(
        s["name"] == "ScoreView layout (.nix)" and s["status"] == "ok"
        for s in result["stages"]
    )
    nix = table / "Sidecar Table.nix"
    assert nix.is_file()
    assert "Size: [1280, 720]" in nix.read_text(encoding="utf-8")
    layout = set_builder.set_entry("evildead_261030")["display_layout"]
    assert nix_layout.inspect_layout(nix, layout)["valid"] is True


def test_pipeline_writes_nix_for_wired_mmr(tmp_path, fake_readiness):
    table = make_table(tmp_path, WIRED_MMR, name="Medieval Madness Remake (CGC)")
    make_zip(
        table / "pinmame" / "roms" / "mmr_300.zip",
        {"game.bin": b"synthetic"},
    )

    result = run_spike_pipeline(table)

    assert result["success"] is True, result["error"]
    nix = table / "Sidecar Table.nix"
    assert nix.is_file()
    assert "Size: [1280, 320]" in nix.read_text(encoding="utf-8")


def test_pipeline_skips_nix_for_pulpf(tmp_path, fake_readiness):
    table = make_table(tmp_path, WIRED_PULPF, name="Pulp Fiction (CGC)")
    make_zip(
        table / "pinmame" / "roms" / "pulpf_102.zip",
        {"game.bin": b"synthetic"},
    )

    result = run_spike_pipeline(table)

    assert result["success"] is True, result["error"]
    assert not any(
        s["name"] == "ScoreView layout (.nix)" for s in result["stages"]
    )
    assert not (table / "Sidecar Table.nix").exists()
