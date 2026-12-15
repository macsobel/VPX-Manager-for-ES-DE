"""Tests for the VPMU setup service (backend/services/vpmu_setup.py).

All fixtures are synthetic: a fake home tree and a fake VPMU release
.tar.gz are built in tmp dirs. No real VPMU binaries, VPX installs,
ROM sets, or table files are used anywhere in these tests.
"""

import tarfile
import zipfile
from pathlib import Path

import pytest

from backend.services import vpmu_setup
from backend.services.vpmu_setup import (
    audit_library,
    check_readiness,
    install_package,
    platform_libkey,
)

SPIKE2_MARKER = "' synthetic spike2.vbs for tests\n"
CGC_MARKER = "' synthetic cgc.vbs for tests\n"
LIB_NAME = "plugin-vpmu.dylib"


# ── Fixtures / helpers ──────────────────────────────────────────────


def make_home(tmp_path):
    """A fake home with a VPX 10.9 user folder and a PinMAME-only ini."""
    home = tmp_path / "home"
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text(
        "[Plugin.PinMAME]\nPinMAMEPath = /somewhere\n", encoding="utf-8"
    )
    support = tmp_path / "support"
    overrides = {
        "home": home,
        "os_name": "Linux",
        "support_dir": support,
    }
    return home, user_dir, support, overrides


def _plugin_cfg(include_current_platform=True):
    current = platform_libkey(os_name="Linux")
    libraries = {
        "macos.arm64": LIB_NAME,
        "macos.x64": LIB_NAME,
        "linux.x64": LIB_NAME,
        "linux.aarch64": LIB_NAME,
    }
    if not include_current_platform:
        libraries.pop(current, None)
    lines = [
        "[configuration]",
        "id = VPMU",
        "version = 9.9.9-test",
        "",
        "[libraries]",
    ]
    lines += [f"{key} = {value}" for key, value in libraries.items()]
    return "\n".join(lines) + "\n"


def make_package(tmp_path, include_current_platform=True):
    """A synthetic VPMU release .tar.gz (root folder one level down)."""
    staging = tmp_path / "pkg-src" / "vpmu-9.9.9-test"
    plugin_dir = staging / "plugins" / "vpmu"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.cfg").write_text(
        _plugin_cfg(include_current_platform), encoding="utf-8"
    )
    (plugin_dir / LIB_NAME).write_bytes(b"synthetic plugin library bytes")
    scripts_dir = staging / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "spike2.vbs").write_text(SPIKE2_MARKER, encoding="utf-8")
    (scripts_dir / "cgc.vbs").write_text(CGC_MARKER, encoding="utf-8")

    package = tmp_path / "vpmu-9.9.9-test.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(staging, arcname=staging.name)
    return package


def make_set_zip(path: Path, game_id: str = "star_wars_le") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"games/{game_id}/somefile.bin", b"synthetic game bytes")
        zf.writestr("usr/local/spike/VERSION.txt", "0.0.0-synthetic\n")
    return path


def make_table(tmp_path, name, script_text):
    table = tmp_path / name
    table.mkdir()
    (table / f"{name}.vpx").write_bytes(b"not a real vpx file")
    (table / f"{name}.vbs").write_text(script_text, encoding="utf-8")
    return table


@pytest.fixture(autouse=True)
def _vpx_not_running(monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)


# ── Readiness before install ────────────────────────────────────────


def test_readiness_before_install(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)

    result = check_readiness(**overrides)

    assert result["ready"] is False
    assert result["vpx_version"] == "10.9"
    assert result["vpx_version_ok"] is True
    assert result["plugin_present"] is False
    assert "plugin" in result["missing"]
    assert "script:spike2.vbs" in result["missing"]
    assert "script:cgc.vbs" in result["missing"]
    assert "not_enabled" in result["missing"]
    assert result["scripts"] == {"spike2.vbs": False, "cgc.vbs": False}
    assert result["enabled"] is False
    assert result["package_kept"] is False
    assert result["message"]  # one plain-language sentence


# ── Install ─────────────────────────────────────────────────────────


def test_install_places_plugin_scripts_and_enables_ini(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    package = make_package(tmp_path)

    result = install_package(package, **overrides)

    assert result["success"] is True, result
    assert result["error"] == ""
    assert result["version"] == "9.9.9-test"
    assert result["ini_updated"] is True
    assert result["ini_deferred"] is False
    assert result["scripts_placed"] == ["spike2.vbs", "cgc.vbs"]

    plugin_target = user_dir / "plugins" / "vpmu"
    assert result["plugin_target"] == str(plugin_target)
    assert (plugin_target / "plugin.cfg").is_file()
    assert (plugin_target / LIB_NAME).is_file()
    assert (user_dir / "scripts" / "spike2.vbs").read_text(
        encoding="utf-8"
    ) == SPIKE2_MARKER
    assert (user_dir / "scripts" / "cgc.vbs").read_text(
        encoding="utf-8"
    ) == CGC_MARKER

    ini_text = (user_dir / "VPinballX.ini").read_text(encoding="utf-8")
    assert "[Plugin.VPMU]" in ini_text
    vpmu_section = ini_text.split("[Plugin.VPMU]", 1)[1]
    assert "Enable = 1" in vpmu_section
    # PinMAMEPath copied from [Plugin.PinMAME] because VPMU's was unset.
    assert "PinMAMEPath = /somewhere" in vpmu_section
    assert list(user_dir.glob("VPinballX.ini.before-vpmu-*"))

    # A copy of the package is kept in the support dir.
    assert (support / "vpmu-package" / "plugins" / "vpmu" / "plugin.cfg").is_file()
    assert (support / "vpmu-package" / "scripts" / "spike2.vbs").is_file()

    readiness = result["readiness"]
    assert readiness["ready"] is True
    assert readiness["missing"] == []
    assert readiness["message"] == ""
    assert readiness["plugin_version"] == "9.9.9-test"
    assert readiness["package_kept"] is True


def test_install_defers_ini_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    package = make_package(tmp_path)
    ini_before = (user_dir / "VPinballX.ini").read_text(encoding="utf-8")

    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    result = install_package(package, **overrides)

    assert result["success"] is True, result
    assert result["ini_deferred"] is True
    assert result["ini_updated"] is False
    # The ini is untouched while VPX is running.
    assert (user_dir / "VPinballX.ini").read_text(encoding="utf-8") == ini_before
    assert result["readiness"]["ini_pending"] is True
    assert result["readiness"]["enabled"] is False

    # Once VPX closes, a repairing readiness check applies the edit.
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    readiness = check_readiness(repair=True, **overrides)

    assert readiness["enabled"] is True
    assert readiness["ini_pending"] is False
    assert readiness["ready"] is True
    assert "ini" in readiness["repaired"]
    ini_text = (user_dir / "VPinballX.ini").read_text(encoding="utf-8")
    assert "Enable = 1" in ini_text.split("[Plugin.VPMU]", 1)[1]


def test_install_wrong_platform_package_places_nothing(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    package = make_package(tmp_path, include_current_platform=False)

    result = install_package(package, **overrides)

    assert result["success"] is False
    assert "different system" in result["error"]
    assert not (user_dir / "plugins" / "vpmu").exists()
    assert not (user_dir / "scripts" / "spike2.vbs").exists()
    assert not (user_dir / "scripts" / "cgc.vbs").exists()
    ini_text = (user_dir / "VPinballX.ini").read_text(encoding="utf-8")
    assert "[Plugin.VPMU]" not in ini_text


# ── Audit ───────────────────────────────────────────────────────────

WIRED_SCRIPT = (
    'Const cGameName = "swars_131h"\n'
    'LoadVPMALT "", "spike2.vbs", 3.61\n'
)


def test_audit_library(tmp_path):
    healthy = make_table(tmp_path, "Healthy Table", WIRED_SCRIPT)
    make_set_zip(healthy / "pinmame" / "roms" / "swars_131h.zip")

    missing = make_table(tmp_path, "Missing Set Table", WIRED_SCRIPT)

    plain = make_table(
        tmp_path,
        "Plain Table",
        'Const cGameName = "afm_113"\nSub Table_Init\nEnd Sub\n',
    )

    tables = [
        {"id": 1, "name": "Healthy Table", "folder_path": str(healthy)},
        {"id": 2, "name": "Missing Set Table", "folder_path": str(missing)},
        {"id": 3, "name": "Plain Table", "folder_path": str(plain)},
    ]
    result = audit_library(tables)

    assert result["summary"] == {"relevant": 2, "healthy": 1, "with_gaps": 1}
    by_id = {row["table_id"]: row for row in result["tables"]}
    assert set(by_id) == {1, 2}  # the plain table is excluded

    healthy_row = by_id[1]
    assert healthy_row["wiring"] == "wired"
    assert healthy_row["required_set"] == "swars_131h"
    assert healthy_row["set_status"] == "present"
    assert healthy_row["set_valid"] is True
    assert healthy_row["gaps"] == []

    missing_row = by_id[2]
    assert missing_row["set_status"] == "missing"
    assert missing_row["set_valid"] is False
    assert missing_row["can_auto_fix"] is False
    assert any(
        "star_wars_le-1_31_0.Release" in gap and "sdcard" in gap
        for gap in missing_row["gaps"]
    )
