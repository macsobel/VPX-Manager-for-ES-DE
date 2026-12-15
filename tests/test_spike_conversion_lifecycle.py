"""Tests for the conversion naming/storage lifecycle.

Design (Aaron, Dec 14, 2026): the converted table takes the plain
``<Table>.vpx`` name; the original is stored in the same folder as
``<Table> (Original).zip`` (the original .vpx inside under its plain
name, plus its .vbs sidecar). If the converted file is removed, the
original is restored from the zip (CRC-verified). If the user uploads
a newer version of the table, the upload supersedes both the
converted copy and the stored original, and converts fresh — no
third version is ever left behind.

The patcher subprocess and the status gate are faked; the file
operations (zip store, rename, restore) run for real on synthetic
byte fixtures.
"""

import zipfile
from pathlib import Path

import pytest

from backend.services import spike_service

TABLE = "Demo Game (Maker 2000)"
STEM = TABLE
PLAIN = f"{STEM}.vpx"
SIDECAR = f"{STEM}.vbs"
STORED = f"{STEM} (Original).zip"


def _folder(tmp_path: Path, vpx_bytes: bytes = b"original-v1", sidecar=True) -> Path:
    folder = tmp_path / TABLE
    folder.mkdir(parents=True)
    (folder / PLAIN).write_bytes(vpx_bytes)
    if sidecar:
        (folder / SIDECAR).write_text('Const cGameName = "demo_100h"\n')
    return folder


def _convertible_status(monkeypatch):
    monkeypatch.setattr(
        spike_service,
        "table_spike_status",
        lambda folder: {
            "script": {
                "c_game_name": "demo_100h",
                "wiring": "convertible",
                "map_title": "Demo",
            },
            "set_status": "present",
            "message": "",
        },
    )


def _fake_patcher(converted_bytes: bytes):
    def fake_run_patcher(vpx_path):
        out = vpx_path.with_name(f"{vpx_path.stem} (VPMU).vpx")
        out.write_bytes(converted_bytes)
        return True, "", ""

    return fake_run_patcher


def _convert(tmp_path, monkeypatch, converted_bytes=b"converted-v1"):
    folder = _folder(tmp_path)
    _convertible_status(monkeypatch)
    monkeypatch.setattr(spike_service, "_run_patcher", _fake_patcher(converted_bytes))
    result = spike_service.convert_table(folder)
    assert result["success"], result["message"]
    return folder


def test_convert_installs_plain_name_and_stores_original_zip(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)

    # The converted table owns the plain name; no (VPMU) file remains.
    assert (folder / PLAIN).read_bytes() == b"converted-v1"
    assert not (folder / f"{STEM} (VPMU).vpx").exists()

    # The original is stored as a zip holding the plain-named .vpx and
    # its sidecar; the loose original files are gone.
    stored = folder / STORED
    assert stored.is_file()
    with zipfile.ZipFile(stored) as zf:
        assert zf.testzip() is None
        assert zf.read(PLAIN) == b"original-v1"
        assert SIDECAR in zf.namelist()
    assert not (folder / SIDECAR).exists()

    state = spike_service.conversion_state(folder)
    assert state == {"converted": True, "stored_original": STORED}


def test_restore_from_zip_when_converted_removed(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)

    (folder / PLAIN).unlink()  # user removes the converted table
    state = spike_service.sync_conversion_state(folder)

    assert (folder / PLAIN).read_bytes() == b"original-v1"
    assert (folder / SIDECAR).is_file()
    assert not (folder / STORED).exists(), "zip is consumed by the restore"
    assert state == {"converted": False, "stored_original": None}


def test_corrupt_stored_zip_is_not_restored(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)
    (folder / PLAIN).unlink()
    (folder / STORED).write_bytes(b"this is not a zip at all")

    state = spike_service.sync_conversion_state(folder)

    assert not (folder / PLAIN).exists()
    assert (folder / STORED).exists(), "a corrupt zip is left in place"
    assert state["stored_original"] == STORED


def test_reupload_supersedes_and_reconverts_cleanly(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)

    # The user uploads a newer version: it lands on the plain name,
    # replacing the converted copy, and the old stored original is
    # superseded.
    (folder / PLAIN).write_bytes(b"original-v2")
    assert spike_service.supersede_conversion(folder) is True
    assert not (folder / STORED).exists()

    # The pipeline converts the new upload fresh.
    monkeypatch.setattr(spike_service, "_run_patcher", _fake_patcher(b"converted-v2"))
    result = spike_service.convert_table(folder)
    assert result["success"], result["message"]

    assert (folder / PLAIN).read_bytes() == b"converted-v2"
    with zipfile.ZipFile(folder / STORED) as zf:
        assert zf.read(PLAIN) == b"original-v2", "the stored original is v2's"
    # Exactly one table file and one stored original — no third version.
    assert sorted(p.name for p in folder.glob("*.vpx")) == [PLAIN]
    assert sorted(p.name for p in folder.glob("*.zip")) == [STORED]


def test_supersede_without_stored_original_is_noop(tmp_path):
    folder = _folder(tmp_path)
    assert spike_service.supersede_conversion(folder) is False
    assert (folder / PLAIN).read_bytes() == b"original-v1"


def test_legacy_vpmu_layout_is_normalized_by_sync(tmp_path):
    folder = _folder(tmp_path)
    (folder / f"{STEM} (VPMU).vpx").write_bytes(b"converted-legacy")

    state = spike_service.sync_conversion_state(folder)

    assert (folder / PLAIN).read_bytes() == b"converted-legacy"
    assert not (folder / f"{STEM} (VPMU).vpx").exists()
    with zipfile.ZipFile(folder / STORED) as zf:
        assert zf.read(PLAIN) == b"original-v1"
    assert state == {"converted": True, "stored_original": STORED}


def test_convert_refuses_when_original_already_stored(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)
    result = spike_service.convert_table(folder)
    assert result["success"] is False
    assert "already" in result["message"]
