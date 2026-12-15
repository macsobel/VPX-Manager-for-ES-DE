"""Tests for SD-image non-retention in the Spike pipeline.

Rule (Aaron, Dec 14, 2026): the manager never persists a copy of a
raw SD-card image. Uploads are processed from a staging copy: the
pipeline builds the set from staging, only the built set is kept in
the library, and the upload layer clears the staged copy when
processing ends — on success, on failure, and on an
incompatible/unrecognized verdict (only the result record remains).
The user's own source file is never touched by any of this (uploads
are copies by construction).

set_builder.build_set is faked; classification and placement run for
real against synthetic fixtures (the same sidecar-script and
named-zip patterns as tests/test_spike_pipeline.py).
"""

import asyncio
import sys
import types
import zipfile
from pathlib import Path

import pytest

import backend.services
from backend.services import spike_service
from backend.services.spike import set_builder
from backend.routers import upload as upload_router

WIRED_SWARS = (
    'Const cGameName = "swars_131h"\n'
    'LoadVPMALT "", "spike2.vbs", 3.61\n'
)
SWARS_IMAGE = "star_wars_le-1_31_0.Release.8G.sdcard.raw.zip"
GODZILLA_IMAGE = "godzilla_le-1_16_0.Release.8G.sdcard.raw.zip"


def _make_table(tmp_path: Path) -> Path:
    table = tmp_path / "Sidecar Table (Stern 2020)"
    table.mkdir()
    (table / "Sidecar Table.vpx").write_bytes(b"not a real vpx file")
    (table / "Sidecar Table.vbs").write_text(WIRED_SWARS, encoding="utf-8")
    return table


def _make_sd_image(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(path.name[: -len(".zip")], b"synthetic raw bytes")
    return path


def _make_set_zip(path: Path, game_id: str = "star_wars_le") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"games/{game_id}/somefile.bin", b"synthetic game bytes")
        zf.writestr("usr/local/spike/VERSION.txt", "1.31.0\n")
    return path


@pytest.fixture
def fake_readiness(monkeypatch):
    module = types.ModuleType("backend.services.vpmu_setup")
    module.check_readiness = lambda repair=False: {
        "ready": True,
        "missing": [],
        "message": "",
        "ini_pending": False,
        "enabled": True,
        "plugin_present": True,
        "scripts": [],
        "vpx_version_ok": True,
        "user_dir": "/tmp/fake-user",
        "ini_path": "/tmp/fake-user/VPinballX.ini",
    }
    monkeypatch.setitem(sys.modules, "backend.services.vpmu_setup", module)
    monkeypatch.setattr(backend.services, "vpmu_setup", module, raising=False)
    return module


def _successful_build(calls):
    def fake_build_set(image_path, out_dir, expected_set=None, db=None, progress=None):
        calls.append(Path(image_path))
        out = Path(out_dir) / f"{expected_set}.zip"
        _make_set_zip(out)
        return {
            "success": True,
            "set": expected_set,
            "path": str(out),
            "notes": [],
            "error": None,
            "already_present": False,
        }

    return fake_build_set


def test_pipeline_builds_from_staging_and_keeps_only_the_set(
    tmp_path, monkeypatch, fake_readiness
):
    table = _make_table(tmp_path)
    staging = tmp_path / "staging"
    image = _make_sd_image(staging / SWARS_IMAGE)
    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    result = spike_service.run_spike_pipeline(table, [str(image)])

    assert result["success"], result["error"]
    assert calls == [image], "the set must be built from the staging copy"
    built = table / "pinmame" / "roms" / "swars_131h.zip"
    assert built.is_file()
    # Non-retention: no copy of the image exists anywhere in the
    # library folder, and the service itself never deletes the
    # caller's staging file (the upload layer owns its lifecycle).
    assert image.is_file()
    in_folder = [p for p in table.rglob("*") if p.is_file()]
    assert all(p.suffix.lower() != ".raw" for p in in_folder)
    assert not any(SWARS_IMAGE in p.name for p in in_folder)


def test_pipeline_incompatible_staging_image_builds_nothing(
    tmp_path, monkeypatch, fake_readiness
):
    table = _make_table(tmp_path)
    image = _make_sd_image(tmp_path / "staging" / GODZILLA_IMAGE)
    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    result = spike_service.run_spike_pipeline(table, [str(image)])

    assert result["ran"] is True
    assert result["success"] is False
    assert result["match_state"] == "incompatible"
    assert calls == [], "an incompatible image must never reach the builder"
    assert image.is_file(), "the staging copy is the caller's to clear"
    assert not (table / "pinmame" / "roms" / "swars_131h.zip").exists()


def test_upload_helper_clears_staging_on_success(tmp_path, monkeypatch):
    table = _make_table(tmp_path)
    staged = _make_sd_image(tmp_path / "staging" / SWARS_IMAGE)
    seen = {}

    def stub_pipeline(folder, extra_files=None):
        seen["extra"] = extra_files
        return {"ran": True, "success": True, "error": ""}

    monkeypatch.setattr(spike_service, "run_spike_pipeline", stub_pipeline)

    result = asyncio.run(
        upload_router._run_spike_pipeline_if_game_code(table, [], [staged])
    )

    assert result == {"ran": True, "success": True, "error": ""}
    assert seen["extra"] == [str(staged)]
    assert not staged.exists(), "the staged copy clears when processing ends"


def test_upload_helper_clears_staging_on_pipeline_error(tmp_path, monkeypatch):
    table = _make_table(tmp_path)
    staged = _make_sd_image(tmp_path / "staging" / SWARS_IMAGE)

    def boom(folder, extra_files=None):
        raise RuntimeError("pipeline exploded")

    monkeypatch.setattr(spike_service, "run_spike_pipeline", boom)

    result = asyncio.run(
        upload_router._run_spike_pipeline_if_game_code(table, [], [staged])
    )

    assert result["ran"] is True and result["success"] is False
    assert not staged.exists(), "staging clears even when processing fails"


def test_upload_helper_ignores_non_game_code(tmp_path):
    table = _make_table(tmp_path)
    plain = table / "pinmame" / "roms" / "some_rom.zip"
    _make_set_zip(plain)  # contents look like a set, name does not
    # A plain ROM zip (not set-shaped by name or content) is no trigger.
    rom = table / "pinmame" / "roms" / "taf_l7.zip"
    with zipfile.ZipFile(rom, "w") as zf:
        zf.writestr("taf_l7.rom", b"rom bytes")

    result = asyncio.run(
        upload_router._run_spike_pipeline_if_game_code(table, [rom], [])
    )
    assert result is None
