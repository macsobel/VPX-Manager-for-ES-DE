"""Tests for the Remove actions in the VPMU and Head Tracking setup
services (``remove_install`` in vpmu_setup.py / headtracking_setup.py).

All fixtures are synthetic: fake home trees and fake release packages
in tmp dirs, following the patterns of test_vpmu_setup.py and
test_headtracking_update.py. No real binaries are used anywhere.
"""

import json
import shutil
import tarfile
import threading
import time
from pathlib import Path

import pytest

from backend.services import (
    headtracking_setup,
    headtracking_update,
    vpmu_setup,
    vpmu_update,
)
from backend.services.vpmu_setup import ini_get, ini_set

VPMU_LIB = "plugin-vpmu.dylib"
HT_LIB = "libheadtracking.so"


@pytest.fixture(autouse=True)
def _vpx_not_running(monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)


# ── VPMU fixtures ───────────────────────────────────────────────────


def make_vpmu_home(tmp_path):
    home = tmp_path / "home"
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text(
        "[Plugin.PinMAME]\nPinMAMEPath = /somewhere\n", encoding="utf-8"
    )
    support = tmp_path / "support"
    overrides = {"home": home, "os_name": "Linux", "support_dir": support}
    return home, user_dir, support, overrides


def _vpmu_plugin_cfg():
    lines = [
        "[configuration]",
        "id = VPMU",
        "version = 9.9.9-test",
        "",
        "[libraries]",
        "macos.arm64 = " + VPMU_LIB,
        "macos.x64 = " + VPMU_LIB,
        "linux.x64 = " + VPMU_LIB,
        "linux.aarch64 = " + VPMU_LIB,
    ]
    return "\n".join(lines) + "\n"


def make_vpmu_package(tmp_path):
    staging = tmp_path / "pkg-src" / "vpmu-9.9.9-test"
    plugin_dir = staging / "plugins" / "vpmu"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.cfg").write_text(_vpmu_plugin_cfg(), encoding="utf-8")
    (plugin_dir / VPMU_LIB).write_bytes(b"synthetic plugin library bytes")
    scripts_dir = staging / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "spike2.vbs").write_text("' synthetic spike2\n", encoding="utf-8")
    (scripts_dir / "cgc.vbs").write_text("' synthetic cgc\n", encoding="utf-8")
    package = tmp_path / "vpmu-9.9.9-test.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(staging, arcname=staging.name)
    return package


def install_vpmu(tmp_path, overrides):
    result = vpmu_setup.install_package(make_vpmu_package(tmp_path), **overrides)
    assert result["success"] is True, result
    return result


def make_vpmu_backup(support):
    backup = Path(support) / "vpmu-backups" / "20261201-120000-1.2.8"
    backup.mkdir(parents=True)
    (backup / "backup.json").write_text(
        json.dumps({"version": "1.2.8"}), encoding="utf-8"
    )
    (backup / "plugin.cfg").write_text("x", encoding="utf-8")
    return backup


# ── Head Tracking fixtures ──────────────────────────────────────────


def make_ht_home(tmp_path):
    home = tmp_path / "home"
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text("[Frontend]\n", encoding="utf-8")
    support = tmp_path / "support"
    overrides = {"home": home, "os_name": "Linux", "support_dir": support}
    return home, user_dir, support, overrides


def _ht_plugin_cfg():
    return (
        "[configuration]\n"
        'id = "HeadTracking"\n'
        'name = "Head Tracking"\n'
        'version = "0.0.40"\n'
        "\n"
        "[libraries]\n"
        'windows.x64 = "headtracking.dll"\n'
        f'linux.x64 = "{HT_LIB}"\n'
        f'linux.aarch64 = "{HT_LIB}"\n'
        'macos.x64 = "libheadtracking.dylib"\n'
        'macos.arm64 = "libheadtracking.dylib"\n'
    )


def make_ht_package(tmp_path):
    staging = tmp_path / "ht-pkg"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "plugin.cfg").write_text(_ht_plugin_cfg(), encoding="utf-8")
    (staging / HT_LIB).write_bytes(b"synthetic library 0.0.50")
    package = tmp_path / "ht.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(staging / "plugin.cfg", arcname="plugin.cfg")
        tar.add(staging / HT_LIB, arcname=HT_LIB)
    return package


def install_ht(tmp_path, overrides):
    result = headtracking_setup.install_package(
        make_ht_package(tmp_path), version="0.0.50", **overrides
    )
    assert result["success"] is True, result
    return result


def make_ht_backup(support):
    backup = Path(support) / "headtracking-backups" / "20261201-120000-0.0.49"
    backup.mkdir(parents=True)
    (backup / "backup.json").write_text(
        json.dumps({"version": "0.0.49"}), encoding="utf-8"
    )
    (backup / "plugin.cfg").write_text("x", encoding="utf-8")
    return backup


def ht_ini(user_dir, key):
    return ini_get(user_dir / "VPinballX.ini", "Plugin.HeadTracking", key)


# ── VPMU remove ─────────────────────────────────────────────────────


def test_vpmu_remove_deletes_everything_and_keeps_ini_settings(tmp_path):
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    make_vpmu_backup(support)
    ini_path = user_dir / "VPinballX.ini"
    ini_set(ini_path, "Plugin.VPMU", "CustomKey", "keepme")
    assert ini_get(ini_path, "Plugin.VPMU", "Enable") == "1"

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["error"] == ""
    for label in (
        "kept_package",
        "backups",
        "state",
        "plugin",
        "script:spike2.vbs",
        "script:cgc.vbs",
    ):
        assert label in result["removed"], result
    assert not (support / "vpmu-package").exists()
    assert not (support / "vpmu-backups").exists()
    assert not (support / "vpmu-setup-state.json").exists()
    assert result["readiness"]["plugin_present"] is False
    assert result["readiness"]["package_kept"] is False
    assert result["readiness"]["scripts"] == {
        "spike2.vbs": False,
        "cgc.vbs": False,
    }
    # Ini: disabled, but the rest of the section survives.
    assert result["ini_disabled"] is True
    assert ini_get(ini_path, "Plugin.VPMU", "Enable") == "0"
    assert ini_get(ini_path, "Plugin.VPMU", "PinMAMEPath") == "/somewhere"
    assert ini_get(ini_path, "Plugin.VPMU", "CustomKey") == "keepme"
    # A timestamped ini backup was made before the edit.
    assert list(user_dir.glob("VPinballX.ini.before-vpmu-*"))


def test_vpmu_remove_is_not_resurrected_by_repair(tmp_path):
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    result = vpmu_setup.remove_install(**overrides)
    assert result["success"] is True, result

    readiness = vpmu_setup.check_readiness(repair=True, **overrides)

    assert readiness["plugin_present"] is False
    assert readiness["enabled"] is False
    assert readiness["scripts"] == {"spike2.vbs": False, "cgc.vbs": False}
    assert readiness["package_kept"] is False


def test_vpmu_remove_refused_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is False
    assert "running" in result["error"]
    assert result["removed"] == []
    assert (support / "vpmu-package").exists()
    assert ini_get(user_dir / "VPinballX.ini", "Plugin.VPMU", "Enable") == "1"


def test_vpmu_remove_when_nothing_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_vpmu_home(tmp_path)

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["removed"] == []
    assert result["failed"] == []


def test_vpmu_remove_partial_install(tmp_path):
    """A foreign/partial install (plugin folder only, no kept copy or
    state) is still cleaned up."""
    _home, user_dir, _support, overrides = make_vpmu_home(tmp_path)
    plugin_dir = vpmu_setup.find_plugin_target(user_dir, None, os_name="Linux")
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.cfg").write_text(_vpmu_plugin_cfg(), encoding="utf-8")
    (plugin_dir / VPMU_LIB).write_bytes(b"synthetic")

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert "plugin" in result["removed"]
    assert not plugin_dir.exists()


# ── Head Tracking remove ────────────────────────────────────────────


def test_ht_remove_deletes_everything_and_keeps_tuned_ini(tmp_path):
    _home, user_dir, support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    make_ht_backup(support)
    ini_path = user_dir / "VPinballX.ini"
    ini_set(ini_path, "Plugin.HeadTracking", "Gain", "0.35")
    ini_set(ini_path, "Plugin.HeadTracking", "InvertY", "1")
    ini_set(ini_path, "Plugin.HeadTracking", "InvertZ", "1")
    assert ht_ini(user_dir, "Enable") == "1"

    result = headtracking_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["error"] == ""
    for label in ("kept_package", "backups", "state", "plugin"):
        assert label in result["removed"], result
    assert not (support / "headtracking-package").exists()
    assert not (support / "headtracking-backups").exists()
    assert not (support / "headtracking-setup-state.json").exists()
    assert not (user_dir / "plugins" / "headtracking").exists()
    assert result["readiness"]["plugin_present"] is False
    assert result["readiness"]["package_kept"] is False
    # Ini: disabled, but the user's tuning survives.
    assert result["ini_disabled"] is True
    assert ht_ini(user_dir, "Enable") == "0"
    assert ht_ini(user_dir, "Gain") == "0.35"
    assert ht_ini(user_dir, "InvertY") == "1"
    assert ht_ini(user_dir, "InvertZ") == "1"
    assert list(user_dir.glob("VPinballX.ini.before-vpmu-*"))


def test_ht_remove_is_not_undone_by_repair(tmp_path):
    """With the state file gone, a repairing readiness check must not
    re-apply the ini defaults (which would flip Enable back to 1)."""
    _home, user_dir, _support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    result = headtracking_setup.remove_install(**overrides)
    assert result["success"] is True, result

    readiness = headtracking_setup.check_readiness(repair=True, **overrides)

    assert readiness["plugin_present"] is False
    assert readiness["enabled"] is False
    assert ht_ini(user_dir, "Enable") == "0"


def test_ht_remove_refused_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)

    result = headtracking_setup.remove_install(**overrides)

    assert result["success"] is False
    assert "running" in result["error"]
    assert result["removed"] == []
    assert (user_dir / "plugins" / "headtracking").exists()
    assert (support / "headtracking-package").exists()
    assert ht_ini(user_dir, "Enable") == "1"


def test_ht_remove_when_nothing_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_ht_home(tmp_path)

    result = headtracking_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["removed"] == []
    assert result["failed"] == []


# ── Antigravity pass regressions ────────────────────────────────────


def test_ht_reinstall_after_remove_reenables(tmp_path):
    """Finding 1: Remove keeps the ini section with Enable = 0; a
    reinstall must turn it back on (and keep the user's tuning)."""
    _home, user_dir, _support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    ini_path = user_dir / "VPinballX.ini"
    ini_set(ini_path, "Plugin.HeadTracking", "Gain", "0.35")
    result = headtracking_setup.remove_install(**overrides)
    assert result["success"] is True, result
    assert ht_ini(user_dir, "Enable") == "0"

    result = install_ht(tmp_path, overrides)

    assert result["success"] is True, result
    assert ht_ini(user_dir, "Enable") == "1"
    assert ht_ini(user_dir, "Gain") == "0.35"


def _fail_rmtree_on(marker):
    real_rmtree = shutil.rmtree

    def fake(path, *args, **kwargs):
        if marker in str(path):
            raise OSError("simulated lock")
        return real_rmtree(path, *args, **kwargs)

    return fake


def test_vpmu_remove_aborts_when_kept_package_cannot_delete(
    tmp_path, monkeypatch
):
    """Finding 3: if the kept package survives, the remove stops
    before touching the install — otherwise the readiness repair
    would silently resurrect it."""
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    monkeypatch.setattr(shutil, "rmtree", _fail_rmtree_on("vpmu-package"))

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is False
    assert "kept_package" in result["failed"]
    assert "plugin" not in result["removed"]
    # The setup record must survive an aborted remove too (it is the
    # install's version record) — the gate checks each step before
    # touching the next.
    assert (support / "vpmu-setup-state.json").exists()
    readiness = vpmu_setup.check_readiness(**overrides)
    assert readiness["plugin_present"] is True
    assert readiness["enabled"] is True
    assert ini_get(user_dir / "VPinballX.ini", "Plugin.VPMU", "Enable") == "1"


def test_ht_remove_aborts_when_kept_package_cannot_delete(
    tmp_path, monkeypatch
):
    _home, user_dir, support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    monkeypatch.setattr(
        shutil, "rmtree", _fail_rmtree_on("headtracking-package")
    )

    result = headtracking_setup.remove_install(**overrides)

    assert result["success"] is False
    assert "kept_package" in result["failed"]
    assert "plugin" not in result["removed"]
    assert (support / "headtracking-setup-state.json").exists()
    assert (user_dir / "plugins" / "headtracking").exists()
    assert ht_ini(user_dir, "Enable") == "1"


def _live_thread(monkeypatch, module):
    thread = threading.Thread(target=time.sleep, args=(5,), daemon=True)
    thread.start()
    monkeypatch.setattr(module, "_run_thread", thread)
    return thread


def test_vpmu_remove_refused_while_update_in_flight(tmp_path, monkeypatch):
    """Finding 2: a background update finishing after a remove would
    silently reinstall — so the remove refuses while one runs."""
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    thread = _live_thread(monkeypatch, vpmu_update)
    try:
        result = vpmu_setup.remove_install(**overrides)
    finally:
        thread.join(timeout=0.2)

    assert result["success"] is False
    assert "update is in progress" in result["error"]
    assert result["removed"] == []
    assert (support / "vpmu-package").exists()


def test_ht_remove_refused_while_update_in_flight(tmp_path, monkeypatch):
    _home, user_dir, support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    thread = _live_thread(monkeypatch, headtracking_update)
    try:
        result = headtracking_setup.remove_install(**overrides)
    finally:
        thread.join(timeout=0.2)

    assert result["success"] is False
    assert "update is in progress" in result["error"]
    assert result["removed"] == []
    assert (user_dir / "plugins" / "headtracking").exists()


def test_vpmu_remove_deletes_duplicate_copies(tmp_path):
    """Finding 5: a second plugin folder in the app bundle and a
    second script copy must go too, not just the first match."""
    _home, user_dir, support, overrides = make_vpmu_home(tmp_path)
    app = tmp_path / "VPinballX.app"
    overrides["app"] = app
    install_vpmu(tmp_path, overrides)

    app_plugin = app / "Contents" / "PlugIns" / "vpmu"
    app_plugin.mkdir(parents=True)
    (app_plugin / "plugin.cfg").write_text(_vpmu_plugin_cfg(), encoding="utf-8")
    (app_plugin / VPMU_LIB).write_bytes(b"synthetic app copy")
    extra_script = user_dir / "spike2.vbs"
    extra_script.write_text("' second copy\n", encoding="utf-8")

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert not app_plugin.exists()
    assert not extra_script.exists()
    readiness = vpmu_setup.check_readiness(**overrides)
    assert readiness["plugin_present"] is False
    assert readiness["scripts"] == {"spike2.vbs": False, "cgc.vbs": False}


def test_vpmu_update_status_remnants(tmp_path, monkeypatch):
    """Finding 4: the card's Remove visibility follows `remnants`,
    not the update state — leftovers keep it visible, a clean
    system hides it, in every update state."""
    monkeypatch.setenv("VPX_MANAGER_DISABLE_VPMU_UPDATES", "1")
    _home, user_dir, _support, overrides = make_vpmu_home(tmp_path)

    info = vpmu_update.update_status(**overrides)
    assert info["remnants"] is False

    install_vpmu(tmp_path, overrides)
    info = vpmu_update.update_status(**overrides)
    assert info["remnants"] is True

    # Partial remove by hand: plugin gone, ini still enabled.
    plugin_dir = vpmu_setup.find_plugin_target(user_dir, None, os_name="Linux")
    shutil.rmtree(plugin_dir)
    info = vpmu_update.update_status(**overrides)
    assert info["state"] == "disabled"  # state alone would hide it
    assert info["remnants"] is True

    result = vpmu_setup.remove_install(**overrides)
    assert result["success"] is True, result
    info = vpmu_update.update_status(**overrides)
    assert info["remnants"] is False


def test_ht_update_status_remnants(tmp_path, monkeypatch):
    monkeypatch.setenv("VPX_MANAGER_DISABLE_HEADTRACKING_UPDATES", "1")
    _home, _user_dir, _support, overrides = make_ht_home(tmp_path)

    info = headtracking_update.update_status(**overrides)
    assert info["remnants"] is False

    install_ht(tmp_path, overrides)
    info = headtracking_update.update_status(**overrides)
    assert info["remnants"] is True

    result = headtracking_setup.remove_install(**overrides)
    assert result["success"] is True, result
    info = headtracking_update.update_status(**overrides)
    assert info["remnants"] is False


# ── Re-review regressions ───────────────────────────────────────────


def test_vpmu_remove_ini_disabled_false_when_nothing_installed(tmp_path):
    """ini_disabled means the remove actually turned it off — an
    ini that was never enabled must not claim it did."""
    _home, _user_dir, _support, overrides = make_vpmu_home(tmp_path)

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["ini_disabled"] is False


def test_ht_remove_ini_disabled_false_when_nothing_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_ht_home(tmp_path)

    result = headtracking_setup.remove_install(**overrides)

    assert result["success"] is True, result
    assert result["ini_disabled"] is False


def _hold_lock(lock):
    """Hold ``lock`` from another thread until released (an RLock
    is re-entrant for its owner, so the holder must not be the
    thread that calls remove_install)."""
    acquired = threading.Event()
    release = threading.Event()

    def holder():
        with lock:
            acquired.set()
            release.wait(timeout=10)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert acquired.wait(timeout=5)
    return thread, release


def test_vpmu_remove_refused_while_work_lock_held(tmp_path):
    """An install/update/rollback holding the work lock (the update
    service holds it for a whole update run) blocks the remove."""
    _home, _user_dir, support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    thread, release = _hold_lock(vpmu_setup._work_lock)
    try:
        result = vpmu_setup.remove_install(**overrides)
    finally:
        release.set()
        thread.join(timeout=5)

    assert result["success"] is False
    assert "in progress" in result["error"]
    assert result["removed"] == []
    assert (support / "vpmu-package").exists()


def test_ht_remove_refused_while_work_lock_held(tmp_path):
    _home, user_dir, _support, overrides = make_ht_home(tmp_path)
    install_ht(tmp_path, overrides)
    thread, release = _hold_lock(headtracking_setup._work_lock)
    try:
        result = headtracking_setup.remove_install(**overrides)
    finally:
        release.set()
        thread.join(timeout=5)

    assert result["success"] is False
    assert "in progress" in result["error"]
    assert result["removed"] == []
    assert (user_dir / "plugins" / "headtracking").exists()


def test_vpmu_remove_plugin_failure_reported_once(tmp_path, monkeypatch):
    """The default plugin folder is attempted exactly once even
    though it is reachable through two lookups."""
    _home, _user_dir, _support, overrides = make_vpmu_home(tmp_path)
    install_vpmu(tmp_path, overrides)
    monkeypatch.setattr(shutil, "rmtree", _fail_rmtree_on("plugins"))

    result = vpmu_setup.remove_install(**overrides)

    assert result["success"] is False
    assert result["failed"].count("plugin") == 1, result
