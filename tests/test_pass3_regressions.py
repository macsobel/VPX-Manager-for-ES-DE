"""Regression tests for Pass 3 adversarial code review fixes."""

import asyncio
import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


# ── 1. config.py: relativize_path & save_config ─────────────────────────────


def test_relativize_path_does_not_corrupt_sibling_home_prefix(monkeypatch):
    from backend.core.config import relativize_path

    fake_home = "/home/user"
    monkeypatch.setattr(os.path, "expanduser", lambda p: fake_home if p == "~" else p.replace("~", fake_home, 1) if p.startswith("~/") else p)

    assert relativize_path("/home/user/ROMs/vpinball") == "~/ROMs/vpinball"
    assert relativize_path("/home/user") == "~"
    # Sibling directory sharing the same prefix must NOT be turned into ~2/...
    assert relativize_path("/home/user2/ROMs/vpinball") == "/home/user2/ROMs/vpinball"


def test_save_config_never_writes_dev_user_or_pass(tmp_path, monkeypatch):
    import backend.core.config as cfg_mod

    cfg_file = tmp_path / "vpx_manager.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", cfg_file)

    c = cfg_mod.AppConfig(
        screenscraper_devid="devid_secret",
        screenscraper_devpassword="devpass_secret",
        screenscraper_dev_user="dev_user_secret",
        screenscraper_dev_pass="dev_pass_secret",
    )
    cfg_mod.save_config(c)

    saved = json.loads(cfg_file.read_text())
    assert "screenscraper_devid" not in saved
    assert "screenscraper_devpassword" not in saved
    assert "screenscraper_dev_user" not in saved
    assert "screenscraper_dev_pass" not in saved


# ── 2. utils.py: get_clean_env on Linux ─────────────────────────────────────


def test_get_clean_env_linux_restores_path_without_gi_typelib_and_empty_appdir(monkeypatch):
    import platform
    from backend.core.utils import get_clean_env

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("GI_TYPELIB_PATH_ORIG", raising=False)
    monkeypatch.delenv("APPDIR", raising=False)
    monkeypatch.delenv("PATH_ORIG", raising=False)
    monkeypatch.setenv("PATH", "/custom/bin:/usr/bin")
    monkeypatch.setenv("PYTHONPATH", "/custom/pylib")

    env = get_clean_env()
    assert "/custom/bin" in env["PATH"]
    assert "/usr/bin" in env["PATH"]
    assert env.get("PYTHONPATH") == "/custom/pylib"


def test_get_clean_env_linux_strips_appdir_without_gi_typelib(monkeypatch):
    import platform
    from backend.core.utils import get_clean_env

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("GI_TYPELIB_PATH_ORIG", raising=False)
    monkeypatch.delenv("PATH_ORIG", raising=False)
    monkeypatch.setenv("APPDIR", "/tmp/.mount_VPX123")
    monkeypatch.setenv("PATH", "/tmp/.mount_VPX123/usr/bin:/usr/local/bin")
    monkeypatch.setenv("PYTHONPATH", "/tmp/.mount_VPX123/py:/opt/lib")

    env = get_clean_env()
    assert "/tmp/.mount_VPX123" not in env["PATH"]
    assert "/usr/local/bin" in env["PATH"]
    assert "/usr/bin" in env["PATH"]
    assert env.get("PYTHONPATH") == "/opt/lib"


# ── 3. display_utils.py: Linux multi-monitor primary detection ──────────────


def test_display_utils_linux_prefers_primary_over_earlier_connected(monkeypatch):
    import platform
    import subprocess
    from backend.core.display_utils import get_primary_display_rotation

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    fake_xrandr = (
        "Screen 0: minimum 320 x 200, current 3000 x 1920\n"
        "HDMI-1 connected 1920x1080+0+0 (normal left inverted right)\n"
        "DP-1 connected primary 1080x1920+1920+0 (normal left inverted right)\n"
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=fake_xrandr, returncode=0),
    )
    assert get_primary_display_rotation() == "270"


# ── 4. tables.py & table_file_service.py: flat layout safety ────────────────


def test_delete_table_flat_layout_does_not_wipe_tables_dir(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.core.config import config
    from backend.routers.tables import delete_table

    tables_dir = tmp_path / "vpinball"
    tables_dir.mkdir()
    table_a = tables_dir / "TableA.vpx"
    table_a_b2s = tables_dir / "TableA.directb2s"
    table_b = tables_dir / "TableB.vpx"
    table_a.write_bytes(b"a")
    table_a_b2s.write_bytes(b"b2s")
    table_b.write_bytes(b"b")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "tables_dir", str(tables_dir))
    monkeypatch.setattr(config, "esde_media_dir", str(tmp_path / "media"))
    monkeypatch.setattr(config, "esde_gamelists_dir", str(tmp_path / "gamelists"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {"filename": "TableA.vpx", "display_name": "Table A", "folder_path": str(tables_dir)}
        )
        res = await delete_table(tid, delete_files=True)
        assert res["success"] is True

    asyncio.run(_run())
    assert tables_dir.exists()
    assert not table_a.exists()
    assert not table_a_b2s.exists()
    assert table_b.exists()


def test_standardize_names_flat_layout_does_not_rename_tables_dir_or_desync(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.core.config import config
    from backend.services.table_file_service import TableFileService

    tables_dir = tmp_path / "vpinball"
    tables_dir.mkdir()
    (tables_dir / "OldName.vpx").write_bytes(b"a")
    (tables_dir / "OtherTable.vpx").write_bytes(b"b")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "tables_dir", str(tables_dir))
    monkeypatch.setattr(config, "esde_media_dir", str(tmp_path / "media"))
    monkeypatch.setattr(config, "esde_gamelists_dir", str(tmp_path / "gamelists"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {
                "filename": "OldName.vpx",
                "display_name": "New Name",
                "manufacturer": "Bally",
                "year": "1995",
                "folder_path": str(tables_dir),
            }
        )
        res = await TableFileService.standardize_names(tid)
        assert res["success"] is True
        updated = await db.get_table(tid)
        assert Path(updated["folder_path"]).resolve() == tables_dir.resolve()
        assert updated["filename"] == "New Name (Bally 1995).vpx"

    asyncio.run(_run())
    assert tables_dir.exists()
    assert (tables_dir / "OtherTable.vpx").exists()
    assert (tables_dir / "New Name (Bally 1995).vpx").exists()


def test_standardize_names_collision_keeps_db_filename_in_sync(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.core.config import config
    from backend.services.table_file_service import TableFileService

    tables_dir = tmp_path / "vpinball"
    tdir = tables_dir / "MyTable"
    tdir.mkdir(parents=True)
    (tdir / "Old.vpx").write_bytes(b"old")
    (tdir / "Target (Bally 1995).vpx").write_bytes(b"existing_different_file")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "tables_dir", str(tables_dir))
    monkeypatch.setattr(config, "esde_media_dir", str(tmp_path / "media"))
    monkeypatch.setattr(config, "esde_gamelists_dir", str(tmp_path / "gamelists"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {
                "filename": "Old.vpx",
                "display_name": "Target",
                "manufacturer": "Bally",
                "year": "1995",
                "folder_path": str(tdir),
            }
        )
        await TableFileService.standardize_names(tid)
        updated = await db.get_table(tid)
        # Because Target (Bally 1995).vpx already existed, Old.vpx was NOT renamed;
        # DB must still point to Old.vpx!
        assert updated["filename"] == "Old.vpx"

    asyncio.run(_run())


# ── 5. tables.py: analyze_table preserves existing VBS & delete_table_file ──


def test_analyze_table_preserves_existing_vbs_sidecar(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.core.config import config
    from backend.routers.tables import analyze_table
    from backend.services.vbs_manager import vbs_manager

    tdir = tmp_path / "Table1"
    tdir.mkdir()
    vpx = tdir / "Table1.vpx"
    vbs = tdir / "Table1.vbs"
    vpx.write_bytes(b"not-ole")
    vbs.write_text("' Custom user VBS patch\n", encoding="utf-8")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "tables_dir", str(tmp_path))

    async def _fake_hashes(force_refresh=False):
        return []

    monkeypatch.setattr(vbs_manager, "get_patch_hashes", _fake_hashes)

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {"filename": "Table1.vpx", "display_name": "Table1", "folder_path": str(tdir)}
        )
        res = await analyze_table(tid)
        assert res["success"] is True

    asyncio.run(_run())
    assert vbs.exists()
    assert vbs.read_text(encoding="utf-8") == "' Custom user VBS patch\n"


def test_delete_table_file_rejects_table_dir_itself(tmp_path, monkeypatch):
    from fastapi import HTTPException
    import backend.core.database as db
    from backend.routers.tables import delete_table_file

    tdir = tmp_path / "Table1"
    tdir.mkdir()
    (tdir / "Table1.vpx").write_bytes(b"vpx")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {"filename": "Table1.vpx", "display_name": "Table1", "folder_path": str(tdir)}
        )
        for bad_path in (".", "", ".."):
            with pytest.raises(HTTPException) as exc:
                await delete_table_file(tid, path=bad_path)
            assert exc.value.status_code == 403

    asyncio.run(_run())
    assert tdir.exists()
    assert (tdir / "Table1.vpx").exists()


# ── 6. upload.py: archive extraction, Zip Slip, media_playfield vs video ────


def test_extract_archive_safely_preserves_dest_on_corrupt_or_zipslip(tmp_path):
    from backend.routers.upload import _extract_archive_safely

    dest = tmp_path / "pupvideos"
    dest.mkdir()
    existing = dest / "keep.txt"
    existing.write_text("precious")

    # Corrupt zip must NOT wipe dest
    res_bad = asyncio.run(_extract_archive_safely(b"not a zip", "bad.zip", dest, "PUP Pack", wipe=True))
    assert res_bad["success"] is False
    assert existing.exists()

    # Zip Slip archive must NOT wipe dest or write outside
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../escaped.txt", "evil")
    res_slip = asyncio.run(_extract_archive_safely(buf.getvalue(), "slip.zip", dest, "PUP Pack", wipe=True))
    assert res_slip["success"] is False
    assert existing.exists()
    assert not (tmp_path.parent / "escaped.txt").exists()

    # Valid zip succeeds and sets success=True
    ok_buf = io.BytesIO()
    with zipfile.ZipFile(ok_buf, "w") as zf:
        zf.writestr("romname/screens.pup", "data")
    res_ok = asyncio.run(_extract_archive_safely(ok_buf.getvalue(), "ok.zip", dest, "PUP Pack", wipe=True))
    assert res_ok["success"] is True
    assert (dest / "romname" / "screens.pup").exists()


def test_upload_playfield_does_not_delete_table_video(tmp_path, monkeypatch):
    from fastapi import UploadFile
    from starlette.requests import Request
    import backend.core.database as db
    from backend.routers.upload import upload_file_to_table

    tdir = tmp_path / "Table1"
    medias = tdir / "medias"
    medias.mkdir(parents=True)
    (tdir / "Table1.vpx").write_bytes(b"vpx")
    (medias / "table.mp4").write_bytes(b"video-data")

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    req = Request({"type": "http", "headers": []})

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {"filename": "Table1.vpx", "display_name": "Table1", "folder_path": str(tdir)}
        )
        up_img = UploadFile(filename="pf.png", file=io.BytesIO(b"png-data"))
        res = await upload_file_to_table(tid, req, file_type="media_playfield", file=up_img)
        assert res["success"] is True
        assert (medias / "table.png").exists()
        assert (medias / "table.mp4").exists()

        up_vid = UploadFile(filename="vid.mp4", file=io.BytesIO(b"new-video"))
        res2 = await upload_file_to_table(tid, req, file_type="media_table_video", file=up_vid)
        assert res2["success"] is True
        assert (medias / "table.png").exists()
        assert (medias / "table.mp4").read_bytes() == b"new-video"

    asyncio.run(_run())


def test_safe_relative_parts_blocks_traversal():
    from backend.routers.upload import _safe_relative_parts

    assert _safe_relative_parts("/etc/passwd") == ("etc", "passwd")
    assert _safe_relative_parts("../../outside/file.txt") == ("outside", "file.txt")
    assert _safe_relative_parts("pupvideos\\rom\\screens.pup") == ("pupvideos", "rom", "screens.pup")


# ── 7. puppack: ini_helper, manager, router ─────────────────────────────────


def test_update_puppack_ini_preserves_other_plugin_enable_keys(tmp_path):
    from backend.services.puppack.ini_helper import (
        ensure_plugin_pup_section,
        update_puppack_ini_config,
    )

    ini_file = tmp_path / "table.ini"
    ini_file.write_text(
        "[Plugin.PinMAME]\nEnable = 1\n\n"
        "[Plugin.B2S]\nEnable = 1\n\n"
        "[Plugin.PUP]\n; keep this comment\nEnable = 0\n",
        encoding="utf-8",
    )

    assert update_puppack_ini_config(ini_file, {"Enable": 1})
    text = ini_file.read_text(encoding="utf-8")
    assert text.count("Enable = 1") == 3
    assert "[Plugin.PinMAME]\nEnable = 1" in text
    assert "[Plugin.B2S]\nEnable = 1" in text

    assert ensure_plugin_pup_section(ini_file)
    text2 = ini_file.read_text(encoding="utf-8")
    assert "; keep this comment" in text2


def test_process_screens_pup_without_custompos_does_not_corrupt_in_place(tmp_path):
    from backend.services.puppack.manager import PupPackManager

    src = tmp_path / "screens.pup"
    original = "ScreenNum,ScreenDes,Active\n1,DMD,1\n"
    src.write_text(original, encoding="utf-8")

    # In-place call where CustomPos column is absent must not truncate or corrupt src
    PupPackManager.process_screens_pup(src, src)
    assert src.read_text(encoding="utf-8") == original


def test_puppack_apply_option_blocks_traversal(tmp_path):
    from backend.services.puppack.manager import PupPackManager

    pup_dir = tmp_path / "pupvideos"
    pup_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("do not delete")

    evil_bat = pup_dir / "evil.bat"
    evil_bat.write_text("del ..\\outside.txt\n")

    assert PupPackManager.apply_option(pup_dir, "evil.bat") is False
    assert outside.exists()
    assert PupPackManager.apply_option(pup_dir, "../outside.txt") is False


def test_resolve_pup_root_skips_macosx_and_screen_model_keeps_full_row(tmp_path):
    from backend.routers.puppack import ScreenPupConfig, resolve_pup_root

    pup_dir = tmp_path / "pupvideos"
    (pup_dir / "__MACOSX").mkdir(parents=True)
    (pup_dir / "__MACOSX" / "screens.pup").write_text("junk")
    real_root = pup_dir / "afm"
    real_root.mkdir()
    (real_root / "screens.pup").write_text("real")

    assert resolve_pup_root(pup_dir) == real_root

    cfg = ScreenPupConfig(
        id=0, screen_num="1", active="1", custom_pos="", full_row={"Volume": "80"}
    )
    assert cfg.full_row == {"Volume": "80"}


# ── 8. gamelist_manager.py: case-only rename ────────────────────────────────


def test_gamelist_rename_game_case_only_does_not_delete_entry(tmp_path):
    from backend.services.gamelist_manager import GamelistManager

    xml_path = tmp_path / "gamelist.xml"
    gm = GamelistManager(str(xml_path))
    gm.update_game("./afm/afm.vpx", {"display_name": "Attack from Mars"})

    assert gm.rename_game("./afm/afm.vpx", "./AFM/AFM.vpx") is True

    gm2 = GamelistManager(str(xml_path))
    game = gm2.get_game("./AFM/AFM.vpx")
    assert game is not None
    assert game["path"] == "./AFM/AFM.vpx"
    assert game["name"] == "Attack from Mars"


# ── 9. database.py: upsert_tables_batch updates renamed row by id ───────────


def test_upsert_tables_batch_updates_existing_row_by_id(tmp_path, monkeypatch):
    import backend.core.database as db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {
                "filename": "old_name.vpx",
                "display_name": "My Table",
                "vps_id": "abc123",
                "folder_path": str(tmp_path),
            }
        )
        await db.upsert_tables_batch(
            [{"id": tid, "filename": "new_name.vpx", "folder_path": str(tmp_path)}]
        )
        count = await db.get_table_count()
        assert count == 1
        row = await db.get_table(tid)
        assert row["filename"] == "new_name.vpx"
        assert row["vps_id"] == "abc123"

    asyncio.run(_run())


# ── 10. snapshot_service.py & vpx_snapshot_service.py ───────────────────────


def test_snapshot_services_block_traversal_and_zipslip(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.services.snapshot_service import SnapshotService
    from backend.services.vpx_snapshot_service import VpxSnapshotService

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(SnapshotService, "SNAPSHOT_DIR", tmp_path / "snaps")
    monkeypatch.setattr(VpxSnapshotService, "SNAPSHOT_DIR", tmp_path / "vpx_snaps")

    # Path traversal in delete_snapshot must be rejected
    outside_zip = tmp_path / "secret.zip"
    outside_zip.write_bytes(b"keep")
    res_del = asyncio.run(SnapshotService.delete_snapshot(1, "../../secret"))
    assert res_del["success"] is False
    assert outside_zip.exists()

    res_vpx_del = asyncio.run(VpxSnapshotService.delete_snapshot("../secret"))
    assert res_vpx_del["success"] is False
    assert outside_zip.exists()

    # VpxSnapshotService.restore_snapshot must NOT delete app_path on corrupt zip
    vpx_snaps = tmp_path / "vpx_snaps"
    vpx_snaps.mkdir()
    app_bin = tmp_path / "vpinballx"
    app_bin.write_bytes(b"precious-binary")
    bad_snap = vpx_snaps / "20260101_000000.zip"
    with zipfile.ZipFile(bad_snap, "w") as zf:
        zf.writestr(
            "metadata.json",
            json.dumps({"app_path": str(app_bin), "settings_path": str(tmp_path / "settings"), "app_is_bundle": False}),
        )
        zf.writestr("app/../../escape.txt", "evil")
    res_restore = asyncio.run(VpxSnapshotService.restore_snapshot("20260101_000000"))
    assert res_restore["success"] is False
    assert app_bin.exists()


# ── 11. vpx_parser.py: truncated CODE header ────────────────────────────────


def test_extract_script_from_stream_handles_truncated_code_header():
    from backend.services.vpx_parser import VPXParser

    # b"CODE" followed by only 2 bytes (less than 4-byte length) must return b"", not struct.error
    stream = io.BytesIO(b"XXXXCODE\x01\x02")
    assert VPXParser._extract_script_from_stream(stream, chunk_size=6) == b""


# ── 12. media_manager.py: glob metacharacters in table names ────────────────


def test_delete_all_media_for_table_handles_brackets_in_filename(tmp_path, monkeypatch):
    from backend.core.config import config
    from backend.services.media_manager import delete_all_media_for_table

    media_base = tmp_path / "media"
    covers = media_base / "covers"
    covers.mkdir(parents=True)
    target = covers / "Batman [VPW].png"
    other = covers / "Batman V.png"
    target.write_bytes(b"img1")
    other.write_bytes(b"img2")

    monkeypatch.setattr(config, "media_storage_mode", "standard")
    monkeypatch.setattr(config, "esde_media_dir", str(media_base))

    asyncio.run(delete_all_media_for_table("Batman [VPW].vpx"))
    assert not target.exists()
    assert other.exists()


# ── 13. vbs_manager router: save updates vbs_hash ───────────────────────────


def test_save_vbs_editor_updates_db_hash(tmp_path, monkeypatch):
    import backend.core.database as db
    from backend.routers.vbs_manager import EditorSaveRequest, save_vbs_editor
    from backend.services.vbs_manager import vbs_manager

    tdir = tmp_path / "Table1"
    tdir.mkdir()
    (tdir / "Table1.vpx").write_bytes(b"vpx")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))

    async def _run():
        await db.init_db()
        tid = await db.upsert_table(
            {"filename": "Table1.vpx", "display_name": "Table1", "folder_path": str(tdir), "vbs_hash": "old_hash"}
        )
        res = await save_vbs_editor(tid, EditorSaveRequest(vbs_content="Dim x\nx = 1\n"))
        assert res["success"] is True
        updated = await db.get_table(tid)
        expected = vbs_manager.calculate_vbs_hash(tdir / "Table1.vbs")
        assert updated["vbs_hash"] == expected
        assert updated["vbs_hash"] != "old_hash"

    asyncio.run(_run())


# ── 14. tools.py: delete_nvram traversal & nested files ─────────────────────


def test_delete_nvram_blocks_traversal_and_deletes_nested(tmp_path, monkeypatch):
    import backend.core.config as cfg_mod
    from backend.routers.tools import delete_nvram

    monkeypatch.setattr(cfg_mod, "APP_SUPPORT_DIR", tmp_path)
    nv_dir = tmp_path / "nvrams" / "sub"
    nv_dir.mkdir(parents=True)
    nested_nv = nv_dir / "afm.nv"
    nested_nv.write_bytes(b"nv")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")

    res_bad = asyncio.run(delete_nvram("../outside.txt"))
    assert res_bad["success"] is False
    assert outside.exists()

    res_ok = asyncio.run(delete_nvram("afm.nv"))
    assert res_ok["success"] is True
    assert not nested_nv.exists()
