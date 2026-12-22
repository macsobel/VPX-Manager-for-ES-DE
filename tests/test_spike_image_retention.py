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
    def fake_build_set(image_path, out_dir, expected_set=None, db=None, progress=None, **kwargs):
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

    def stub_pipeline(folder, extra_files=None, **kwargs):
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

    def boom(folder, extra_files=None, **kwargs):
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


def test_stage_upload_preserves_stern_filename_and_cleans_up(tmp_path):
    """_stage_upload must preserve the Stern filename so inspect_spike_file
    recognizes it as an sd_image instead of filing it into pinmame/roms."""
    src_zip = _make_sd_image(tmp_path / SWARS_IMAGE)
    raw_bytes = src_zip.read_bytes()

    class FakeUpload:
        filename = SWARS_IMAGE

        def __init__(self, payload: bytes):
            self._buf = payload
            self._pos = 0

        async def read(self, size: int = -1):
            if self._pos >= len(self._buf):
                return b""
            if size < 0:
                chunk = self._buf[self._pos :]
                self._pos = len(self._buf)
                return chunk
            chunk = self._buf[self._pos : self._pos + size]
            self._pos += len(chunk)
            return chunk

    staged = asyncio.run(upload_router._stage_upload(FakeUpload(raw_bytes)))
    assert staged is not None
    assert staged.name == SWARS_IMAGE
    assert spike_service.inspect_spike_file(staged)["kind"] == "sd_image"
    staged_dir = staged.parent
    upload_router._cleanup_staged(staged)
    assert not staged.exists()
    assert not staged_dir.exists()


def test_upload_file_to_table_streams_sd_image_without_retaining(
    tmp_path, monkeypatch, fake_readiness
):
    """upload_file_to_table must stream ROM uploads in chunks (never read()
    whole), recognize Stern SD images, build the set, and never save the
    SD image into pinmame/roms."""
    import backend.core.database as db_mod

    table = _make_table(tmp_path)
    src_zip = _make_sd_image(tmp_path / "src" / SWARS_IMAGE)
    raw_bytes = src_zip.read_bytes()

    async def fake_get_table(table_id):
        return {
            "id": table_id,
            "filename": "Sidecar Table.vpx",
            "folder_path": str(table),
        }

    upserts = []

    async def fake_upsert_table(row):
        upserts.append(row)

    monkeypatch.setattr(db_mod, "get_table", fake_get_table)
    monkeypatch.setattr(db_mod, "upsert_table", fake_upsert_table)

    calls = []
    monkeypatch.setattr(set_builder, "build_set", _successful_build(calls))

    class ChunkedOnlyUpload:
        filename = SWARS_IMAGE

        def __init__(self, payload: bytes):
            self._buf = payload
            self._pos = 0

        async def read(self, size: int = -1):
            assert size > 0, "must stream in chunks, never read() whole file into RAM"
            if self._pos >= len(self._buf):
                return b""
            chunk = self._buf[self._pos : self._pos + size]
            self._pos += len(chunk)
            return chunk

    resp = asyncio.run(
        upload_router.upload_file_to_table(
            table_id=1,
            request=None,
            file_type="rom",
            file=ChunkedOnlyUpload(raw_bytes),
        )
    )
    assert resp["success"] is True
    assert resp["destination"] is None
    assert resp["spike_pipeline"]["success"] is True
    assert len(calls) == 1
    assert not calls[0].exists(), "staged SD image must be deleted after build"
    assert (table / "pinmame" / "roms" / "swars_131h.zip").is_file()
    assert not (table / "pinmame" / "roms" / SWARS_IMAGE).exists()


def test_pipeline_reports_incompatible_staged_sd_image_on_non_spike_table(
    tmp_path, monkeypatch, fake_readiness
):
    table = tmp_path / "Plain Williams (1992)"
    table.mkdir()
    (table / "Plain Williams.vpx").write_bytes(b"not a real vpx")
    (table / "Plain Williams.vbs").write_text('Const cGameName = "taf_l7"\n')
    staged = _make_sd_image(tmp_path / "staging" / SWARS_IMAGE)

    result = spike_service.run_spike_pipeline(table, [str(staged)])
    assert result["ran"] is True
    assert result["success"] is False
    assert result["match_state"] == "incompatible"
