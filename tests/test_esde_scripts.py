"""ES-DE script generation: exact VPX binary resolution + regeneration.

The generated ES-DE scripts must use the exact executable name from the
path the user picked in Settings (a bundle's Info.plist
CFBundleExecutable, or the path exactly as given) — never a name
synthesized from the removed vpx_use_flavor toggle. They must also
regenerate when a relevant setting changes, but only if the integration
was previously applied, and only rewriting files whose content changed.
"""

import asyncio
import os
import plistlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.core.config import config
from backend.services import esde_scripts
from backend.services.vbs_manager import VBSManagerService
from backend.services.vpx_binary import resolve_vpx_binary


def make_bundle(base: Path, plist_name=None, executables=(), stem="VPinballX"):
    """Create a fake .app bundle; returns the bundle path."""
    app = base / f"{stem}.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    for name in executables:
        exe = macos / name
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
    if plist_name is not None:
        with open(app / "Contents" / "Info.plist", "wb") as f:
            plistlib.dump({"CFBundleExecutable": plist_name}, f)
    return app


@pytest.fixture
def esde_dir(tmp_path):
    return tmp_path / "esde"


@pytest.fixture
def scripts_written(tmp_path, esde_dir, monkeypatch):
    monkeypatch.setattr(config, "tables_dir", str(tmp_path / "tables"))
    monkeypatch.setattr(config, "vpx_standalone_app_path", "vpinballx")
    monkeypatch.setattr(config, "displays", [])
    esde_scripts.write_esde_scripts(esde_dir)
    return esde_dir


def script_mtimes(esde_dir):
    return {
        p: p.stat().st_mtime_ns
        for p in sorted((esde_dir / "scripts").rglob("*.sh"))
    }


# ── Exact-name resolution ─────────────────────────────────────────────


def test_direct_executable_path_used_exactly(tmp_path):
    exe = tmp_path / "some" / "my-vpx-build"
    assert resolve_vpx_binary(exe) == exe
    assert resolve_vpx_binary(str(exe)) == exe


def test_bundle_plist_name_is_authoritative(tmp_path):
    app = make_bundle(tmp_path, plist_name="VPinballX", executables=["VPinballX"])
    assert resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "VPinballX"


def test_bundle_custom_name_used_exactly(tmp_path):
    app = make_bundle(
        tmp_path, plist_name="MyPinball", executables=["MyPinball"], stem="Custom"
    )
    assert resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "MyPinball"


def test_flavor_setting_never_overrides_bundle(tmp_path, monkeypatch):
    app = make_bundle(
        tmp_path, plist_name="VPinballX_BGFX", executables=["VPinballX_BGFX"]
    )
    monkeypatch.setattr(config, "vpx_use_flavor", "GL")
    assert (
        resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "VPinballX_BGFX"
    )


def test_bundle_without_plist_uses_present_executable(tmp_path):
    app = make_bundle(tmp_path, plist_name=None, executables=["OnlyBinary"])
    assert resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "OnlyBinary"


def test_bundle_with_unreadable_plist_falls_back_to_scan(tmp_path):
    app = make_bundle(tmp_path, plist_name=None, executables=["Scanned"])
    (app / "Contents" / "Info.plist").write_bytes(b"not a plist")
    assert resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "Scanned"


def test_empty_bundle_falls_back_to_generic_name(tmp_path):
    app = make_bundle(tmp_path, plist_name=None, executables=())
    # Last resort: the generic name (such a bundle is not launchable by
    # macOS either; this only avoids crashing generation).
    assert resolve_vpx_binary(app) == app / "Contents" / "MacOS" / "VPinballX"


# ── Generation embeds the exact binary ────────────────────────────────


def test_launch_script_uses_custom_bundle_name(tmp_path, esde_dir, monkeypatch):
    app = make_bundle(
        tmp_path, plist_name="MyPinball", executables=["MyPinball"], stem="Custom"
    )
    monkeypatch.setattr(config, "vpx_standalone_app_path", str(app))
    monkeypatch.setattr(config, "tables_dir", str(tmp_path / "tables"))
    esde_scripts.write_esde_scripts(esde_dir)
    script = (esde_dir / "scripts" / "launch_vpinball.sh").read_text()
    assert f'VP_BIN="{app}/Contents/MacOS/MyPinball"' in script


def test_launch_script_uses_direct_path_exactly(tmp_path, esde_dir, monkeypatch):
    exe = tmp_path / "bin" / "vpx-custom"
    monkeypatch.setattr(config, "vpx_standalone_app_path", str(exe))
    monkeypatch.setattr(config, "tables_dir", str(tmp_path / "tables"))
    esde_scripts.write_esde_scripts(esde_dir)
    script = (esde_dir / "scripts" / "launch_vpinball.sh").read_text()
    assert f'VP_BIN="{exe}"' in script


# ── Regeneration ──────────────────────────────────────────────────────


def test_refresh_without_integration_creates_nothing(tmp_path):
    esde_dir = tmp_path / "esde"
    assert esde_scripts.refresh_esde_scripts_if_present(esde_dir) is False
    assert not esde_dir.exists()


def test_refresh_no_change_rewrites_nothing(scripts_written):
    before = script_mtimes(scripts_written)
    assert esde_scripts.refresh_esde_scripts_if_present(scripts_written) is False
    assert script_mtimes(scripts_written) == before


def test_refresh_after_tables_dir_change(scripts_written, tmp_path, monkeypatch):
    before = script_mtimes(scripts_written)
    new_tables = tmp_path / "elsewhere"
    monkeypatch.setattr(config, "tables_dir", str(new_tables))
    assert esde_scripts.refresh_esde_scripts_if_present(scripts_written) is True
    launch = scripts_written / "scripts" / "launch_vpinball.sh"
    assert f'TABLES_DIR="{new_tables}"' in launch.read_text()
    after = script_mtimes(scripts_written)
    changed = [p for p in before if before[p] != after[p]]
    assert changed == [launch]


def test_refresh_after_backglass_display_change(scripts_written, monkeypatch):
    monkeypatch.setattr(
        config, "displays", [{"role": "Backglass", "index": 2}]
    )
    assert esde_scripts.refresh_esde_scripts_if_present(scripts_written) is True
    start = (
        scripts_written
        / "scripts"
        / "emulationstation-start"
        / "vpx_backglass_start.sh"
    )
    assert "--backglass 2" in start.read_text()


def test_refresh_after_vpx_path_change(scripts_written, tmp_path, monkeypatch):
    app = make_bundle(
        tmp_path, plist_name="NewBinary", executables=["NewBinary"], stem="New"
    )
    monkeypatch.setattr(config, "vpx_standalone_app_path", str(app))
    assert esde_scripts.refresh_esde_scripts_if_present(scripts_written) is True
    launch = (scripts_written / "scripts" / "launch_vpinball.sh").read_text()
    assert f'VP_BIN="{app}/Contents/MacOS/NewBinary"' in launch


def test_settings_save_triggers_refresh(
    scripts_written, tmp_path, monkeypatch
):
    import backend.routers.settings as settings

    monkeypatch.setattr(esde_scripts, "get_esde_dir", lambda: scripts_written)
    monkeypatch.setattr(settings, "save_config", lambda cfg: None)
    new_tables = str(tmp_path / "new-tables")
    asyncio.run(
        settings.update_settings(settings.SettingsUpdate(tables_dir=new_tables))
    )
    launch = (scripts_written / "scripts" / "launch_vpinball.sh").read_text()
    assert f'TABLES_DIR="{new_tables}"' in launch


def test_settings_save_unrelated_change_leaves_scripts(
    scripts_written, monkeypatch
):
    import backend.routers.settings as settings

    monkeypatch.setattr(esde_scripts, "get_esde_dir", lambda: scripts_written)
    monkeypatch.setattr(settings, "save_config", lambda cfg: None)
    before = script_mtimes(scripts_written)
    asyncio.run(
        settings.update_settings(
            settings.SettingsUpdate(screenscraper_username="someone")
        )
    )
    assert script_mtimes(scripts_written) == before


# ── VBS manager shares the resolver + gate ────────────────────────────


def test_vbs_manager_resolves_custom_bundle_name(tmp_path, monkeypatch):
    app = make_bundle(
        tmp_path, plist_name="MyPinball", executables=["MyPinball"], stem="Custom"
    )
    monkeypatch.setattr(config, "vpx_standalone_app_path", str(app))
    svc = VBSManagerService()
    assert svc._get_vpx_executable_path() == app / "Contents" / "MacOS" / "MyPinball"
    assert svc._executable_allowed(app / "Contents" / "MacOS" / "MyPinball")


def test_vbs_gate_rejects_custom_name_outside_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "vpx_standalone_app_path", "/Applications/VPinballX_BGFX.app")
    svc = VBSManagerService()
    assert not svc._executable_allowed(tmp_path / "MyPinball")
    assert svc._executable_allowed(tmp_path / "VPinballX_BGFX")


def test_extract_vbs_runs_custom_named_bundle_binary(tmp_path, monkeypatch):
    macos_dir = tmp_path / "Custom.app" / "Contents" / "MacOS"
    macos_dir.mkdir(parents=True)
    exe = macos_dir / "MyPinball"
    exe.write_text(
        '#!/bin/sh\nfor a in "$@"; do case "$a" in *.vpx) touch "${a%.vpx}.vbs";; esac; done\nexit 0\n'
    )
    exe.chmod(0o755)
    with open(tmp_path / "Custom.app" / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleExecutable": "MyPinball"}, f)
    monkeypatch.setattr(
        config, "vpx_standalone_app_path", str(tmp_path / "Custom.app")
    )
    table = tmp_path / "Some Table.vpx"
    table.write_bytes(b"fake")
    result = asyncio.run(VBSManagerService().extract_vbs(table))
    assert result["success"], result
