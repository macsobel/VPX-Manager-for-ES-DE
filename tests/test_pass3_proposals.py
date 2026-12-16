"""Tests for the six approved Antigravity pass-3 proposals.

1. Config: Pydantic V2 field validators (tilde expansion, no deprecation).
2. INI manager: bulk generate writes the same defaults as single generate.
3. INI manager: FlexDMD patch matches combined DMD roles (DMD_FullDMD).
4. Upload: dead ``rom`` branch removed (covered by the existing suite).
5. main: unknown /api/* routes return 404; SPA fallback still serves index.
6. Media processor: Pillow rotation fallback normalizes angles (% 360).
"""

import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── 1. Config validators ─────────────────────────────────────────────


def test_config_tilde_defaults_are_expanded():
    from backend.core.config import AppConfig

    cfg = AppConfig()
    assert cfg.tables_dir == str(Path("~/ROMs/vpinball").expanduser())
    assert cfg.esde_media_dir == str(
        Path("~/ES-DE/downloaded_media/vpinball").expanduser()
    )
    assert not cfg.tables_dir.startswith("~")


def test_config_explicit_tilde_expanded_and_plain_paths_untouched():
    from backend.core.config import AppConfig

    cfg = AppConfig(tables_dir="~/custom-dir", esde_gamelists_dir="/abs/gl")
    assert cfg.tables_dir == str(Path("~/custom-dir").expanduser())
    assert cfg.esde_gamelists_dir == "/abs/gl"


def test_config_import_emits_no_pydantic_deprecation_warning():
    # The V1 @validator shim warned at class-definition (import) time.
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::DeprecationWarning",
            "-c",
            "import backend.core.config",
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, result.stderr


# ── 2. INI generation unification ────────────────────────────────────


def _make_table(tmp_path: Path, folder_name: str) -> dict:
    folder = tmp_path / folder_name
    folder.mkdir(parents=True)
    (folder / "Game.vpx").write_bytes(b"vpx")
    return {
        "folder_path": str(folder),
        "filename": "Game.vpx",
        "display_name": "Game",
    }


def test_bulk_generate_writes_default_content(tmp_path):
    from backend.routers import ini_manager

    table = _make_table(tmp_path, "BulkGame")
    asyncio.run(ini_manager._run_bulk_generate([table]))

    ini_path = Path(table["folder_path"]) / "Game.ini"
    assert ini_path.exists()
    content = ini_path.read_text(encoding="utf-8")
    assert content == ini_manager._default_ini_content()
    assert "[Player]" in content
    assert "CabinetAutofitMode = 1" in content


def test_single_and_bulk_generate_produce_identical_content(tmp_path, monkeypatch):
    from backend.routers import ini_manager

    single = _make_table(tmp_path, "SingleGame")

    async def fake_get_table(table_id):
        return single

    monkeypatch.setattr(ini_manager.db, "get_table", fake_get_table)
    result = asyncio.run(ini_manager.generate_ini(1))
    assert result["success"] is True
    single_content = (Path(single["folder_path"]) / "Game.ini").read_text(
        encoding="utf-8"
    )

    bulk = _make_table(tmp_path, "BulkGame")
    asyncio.run(ini_manager._run_bulk_generate([bulk]))
    bulk_content = (Path(bulk["folder_path"]) / "Game.ini").read_text(encoding="utf-8")

    assert bulk_content == single_content


# ── 3. FlexDMD combined roles ────────────────────────────────────────


def _flexdmd_table(tmp_path: Path):
    table_dir = tmp_path / "Game"
    (table_dir / "Game.flexDMD").mkdir(parents=True)
    ini_path = table_dir / "Game.ini"
    ini_path.write_text("[Player]\nRotation = 0\n", encoding="utf-8")
    return table_dir, ini_path


def _display(role, **overrides):
    d = {"role": role, "width": 800, "height": 200, "x": 10, "y": 20, "scale_factor": 1.0}
    d.update(overrides)
    return d


@pytest.mark.parametrize("role", ["DMD", "DMD_FullDMD", "FullDMD"])
def test_flexdmd_patch_matches_dmd_roles(tmp_path, monkeypatch, role):
    from backend.routers import ini_manager

    table_dir, ini_path = _flexdmd_table(tmp_path)
    monkeypatch.setattr(ini_manager.config, "displays", [_display(role)])

    ini_manager.apply_flexdmd_patch(ini_path, table_dir, "Game.vpx")

    content = ini_path.read_text(encoding="utf-8")
    assert "FlexDMDWindow = 1" in content
    assert "FlexDMDWindowWidth = 800" in content
    assert "FlexDMDWindowX = 10" in content


def test_flexdmd_patch_prefers_exact_dmd_over_combined(tmp_path, monkeypatch):
    from backend.routers import ini_manager

    table_dir, ini_path = _flexdmd_table(tmp_path)
    monkeypatch.setattr(
        ini_manager.config,
        "displays",
        [_display("DMD_FullDMD", width=111), _display("DMD", width=800)],
    )

    ini_manager.apply_flexdmd_patch(ini_path, table_dir, "Game.vpx")

    content = ini_path.read_text(encoding="utf-8")
    assert "FlexDMDWindowWidth = 800" in content


def test_flexdmd_patch_without_dmd_display_leaves_ini_unchanged(tmp_path, monkeypatch):
    from backend.routers import ini_manager

    table_dir, ini_path = _flexdmd_table(tmp_path)
    monkeypatch.setattr(ini_manager.config, "displays", [_display("Playfield")])
    before = ini_path.read_text(encoding="utf-8")

    ini_manager.apply_flexdmd_patch(ini_path, table_dir, "Game.vpx")

    assert ini_path.read_text(encoding="utf-8") == before


# ── 5. Unknown API routes → 404 ──────────────────────────────────────


@pytest.fixture(scope="module")
def app_client():
    from fastapi.testclient import TestClient

    import main as main_module

    return TestClient(main_module.app, raise_server_exceptions=False)


def test_unknown_api_route_returns_404(app_client):
    resp = app_client.get("/api/definitely-not-a-real-route")
    assert resp.status_code == 404
    assert resp.json() == {"error": "Not found"}


def test_spa_fallback_still_serves_index(app_client):
    resp = app_client.get("/some-spa-page")
    assert resp.status_code == 200


# ── 6. Rotation fallback angle normalization ─────────────────────────


def _make_png(path: Path, size=(4, 2)):
    Image.new("RGB", size, (255, 0, 0)).save(path)


def _rotate_with_fallback(path: Path, angle: int):
    from backend.services.media_processor import rotate_image

    # sips is macOS-only; force the Pillow fallback on every platform.
    with patch(
        "backend.services.media_processor.subprocess.check_call",
        side_effect=OSError("sips unavailable"),
    ):
        rotate_image(str(path), angle)
    with Image.open(path) as img:
        return img.size


def test_rotate_image_fallback_normalizes_450_degrees(tmp_path):
    img = tmp_path / "t.png"
    _make_png(img)
    assert _rotate_with_fallback(img, 450) == (2, 4)  # 450 % 360 == 90


def test_rotate_image_fallback_normalizes_negative_angle(tmp_path):
    img = tmp_path / "t.png"
    _make_png(img)
    assert _rotate_with_fallback(img, -90) == (2, 4)  # -90 % 360 == 270


def test_rotate_image_fallback_full_turn_is_noop(tmp_path):
    img = tmp_path / "t.png"
    _make_png(img)
    assert _rotate_with_fallback(img, 360) == (4, 2)  # 360 % 360 == 0
