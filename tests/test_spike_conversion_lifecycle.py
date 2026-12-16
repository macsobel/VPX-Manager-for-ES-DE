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


def test_convert_moves_nix_and_cleans_duplicate_vpmu_companions(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    (folder / f"{STEM}.directb2s").write_bytes(b"orig-b2s")
    (folder / f"{STEM}.ini").write_text("orig-ini")
    _convertible_status(monkeypatch)

    def patcher_with_companions(vpx_path):
        out = vpx_path.with_name(f"{vpx_path.stem} (VPMU).vpx")
        out.write_bytes(b"converted-v1")
        out.with_suffix(".nix").write_text("nix-content")
        out.with_suffix(".directb2s").write_bytes(b"orig-b2s")
        out.with_suffix(".ini").write_text("orig-ini")
        return True, "", ""

    monkeypatch.setattr(spike_service, "_run_patcher", patcher_with_companions)
    result = spike_service.convert_table(folder)
    assert result["success"], result["message"]
    assert (folder / f"{STEM}.nix").read_text() == "nix-content"
    assert not (folder / f"{STEM} (VPMU).nix").exists()
    assert not (folder / f"{STEM} (VPMU).directb2s").exists()
    assert not (folder / f"{STEM} (VPMU).ini").exists()
    assert (folder / f"{STEM}.directb2s").read_bytes() == b"orig-b2s"


def test_convert_rollback_removes_vpmu_file_and_restores_original(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _convertible_status(monkeypatch)
    monkeypatch.setattr(spike_service, "_run_patcher", _fake_patcher(b"converted-v1"))

    orig_replace = Path.replace

    def fail_vpx_replace(self, target):
        if self.name.endswith("(VPMU).vpx"):
            raise OSError("simulated replace failure")
        return orig_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_vpx_replace)
    result = spike_service.convert_table(folder)
    assert result["success"] is False
    assert (folder / PLAIN).read_bytes() == b"original-v1"
    assert not (folder / f"{STEM} (VPMU).vpx").exists()
    assert not (folder / STORED).exists()


def test_restore_failure_leaves_no_partial_vpx_and_keeps_zip(tmp_path, monkeypatch):
    folder = _convert(tmp_path, monkeypatch)
    (folder / PLAIN).unlink()

    def boom_copy(src, dst):
        dst.write(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(spike_service.shutil, "copyfileobj", boom_copy)
    assert spike_service._restore_original(folder) is False
    assert not (folder / PLAIN).exists()
    assert (folder / STORED).is_file()
    assert not list(folder.glob("*.restore.tmp"))


def test_misnamed_set_zip_with_wrong_version_is_incompatible(tmp_path):
    zip_path = tmp_path / "wrong_version_swars.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("games/star_wars_le/game", b"x")
        zf.writestr("usr/local/spike/VERSION.txt", "1.02.0\n")
    verdict = spike_service.classify_game_code_file(zip_path, "swars_131h")
    assert verdict["state"] == "incompatible"


def test_delete_table_file_restores_stored_original(tmp_path, monkeypatch):
    import asyncio
    import backend.core.database as db_mod
    from backend.routers import tables as tables_router

    folder = _convert(tmp_path, monkeypatch)

    async def fake_get_table(table_id):
        return {"id": table_id, "filename": PLAIN, "folder_path": str(folder)}

    monkeypatch.setattr(db_mod, "get_table", fake_get_table)
    resp = asyncio.run(tables_router.delete_table_file(table_id=1, path=PLAIN))
    assert resp["success"] is True
    assert (folder / PLAIN).read_bytes() == b"original-v1"
    assert not (folder / STORED).exists()
