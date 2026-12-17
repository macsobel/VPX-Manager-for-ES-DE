"""Tests for the ES-DE App services
(backend/services/esde_app_setup.py + esde_app_update.py).

All fixtures are synthetic: a fake home tree, a fake Forgejo
opener serving canned ES-DE releases, synthetic AppImage payloads,
and a fake .dmg extractor that stages a synthetic ES-DE.app bundle
(so no hdiutil, real binaries, or network are involved). ES-DE
publishes no checksums, so the download verification under test
is the exact-size check.
"""

import json
import os
import plistlib
import re
import stat
from pathlib import Path

import pytest

from backend.services import esde_app_setup, esde_app_update

OLD_VERSION = "3.4.1"
NEW_VERSION = "3.5.0"


# ── Fixtures / helpers ──────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _esde_not_running(monkeypatch):
    monkeypatch.setattr(esde_app_setup, "esde_running", lambda: False)


def make_env(tmp_path, os_name="Linux", machine="x86_64"):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    support = tmp_path / "support"
    apps_dir = tmp_path / "Applications"
    overrides = {
        "home": home,
        "os_name": os_name,
        "machine": machine,
        "support_dir": support,
        "apps_dir": apps_dir,
    }
    return home, support, apps_dir, overrides


def make_release(version, draft=False, prerelease=False):
    names = [
        f"ES-DE_{version}-arm64.dmg",
        f"ES-DE_{version}-x64.dmg",
        f"ES-DE_{version}-x64.exe",
        "ES-DE_x64.AppImage",
        "ES-DE_aarch64.AppImage",
        "ES-DE_x64_SteamDeck.AppImage",
    ]
    return {
        "tag_name": f"v{version}",
        "name": f"Version {version}",
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-09-30T11:21:15+02:00",
        "html_url": "https://git.es-de.org/application/es-de-frontend/releases",
        "assets": [
            {
                "name": n,
                "browser_download_url": (
                    f"https://git.es-de.org/attachments/{n}"
                ),
            }
            for n in names
        ],
    }


def download_url(version, asset_name):
    return f"https://packages.es-de.org/release/{version}/{asset_name}"


class FakeOpener:
    """Serves the releases API and release payloads, recording calls."""

    def __init__(self, releases, payloads):
        self.releases = releases
        self.payloads = payloads
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        if url == esde_app_update.RELEASES_API_URL:
            return json.dumps(self.releases).encode()
        if url in self.payloads:
            return self.payloads[url]
        raise AssertionError(f"unexpected fetch: {url}")


def linux_opener(version, payload=b"fake-appimage-bytes"):
    asset = "ES-DE_x64.AppImage"
    return FakeOpener(
        [make_release(version)],
        {download_url(version, asset): payload},
    )


def fake_dmg_extractor(dmg_path, work_dir):
    """Stage a synthetic ES-DE.app whose plist version matches the
    version embedded in the .dmg filename."""
    m = re.search(r"ES-DE_(\d+\.\d+\.\d+)-", Path(dmg_path).name)
    version = m.group(1) if m else "0.0.0"
    app = Path(work_dir) / "ES-DE.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump(
            {
                "CFBundleShortVersionString": version,
                "CFBundleExecutable": "ES-DE",
            },
            fh,
        )
    (app / "Contents" / "MacOS" / "ES-DE").write_bytes(b"fake binary")
    return app


def mac_opener(version, payload=b"fake-dmg-bytes"):
    asset = f"ES-DE_{version}-arm64.dmg"
    return FakeOpener(
        [make_release(version)],
        {download_url(version, asset): payload},
    )


# ── Versions & asset selection ──────────────────────────────────────


def test_version_comparison():
    assert esde_app_update.compare_versions("3.5.0", "3.4.1") == 1
    assert esde_app_update.compare_versions("3.4.1", "3.5.0") == -1
    assert esde_app_update.compare_versions("v3.5.0", "3.5.0") == 0
    assert esde_app_update.compare_versions("3.5", "3.5.0") == 0
    assert esde_app_update.compare_versions("junk", "3.5.0") is None
    assert esde_app_update.is_newer("3.5.0", "3.4.1")
    assert not esde_app_update.is_newer("3.5.0", "3.5.0")


def test_platform_asset_name_matrix():
    tag = f"v{NEW_VERSION}"
    assert esde_app_update.platform_asset_name(
        tag, os_name="Darwin", machine="arm64"
    ) == f"ES-DE_{NEW_VERSION}-arm64.dmg"
    assert esde_app_update.platform_asset_name(
        tag, os_name="Darwin", machine="x86_64"
    ) == f"ES-DE_{NEW_VERSION}-x64.dmg"
    assert esde_app_update.platform_asset_name(
        tag, os_name="Linux", machine="x86_64"
    ) == "ES-DE_x64.AppImage"
    assert esde_app_update.platform_asset_name(
        tag, os_name="Linux", machine="aarch64"
    ) == "ES-DE_aarch64.AppImage"
    assert esde_app_update.platform_asset_name(
        tag, os_name="Windows", machine="x86_64"
    ) is None


def test_select_asset_builds_official_packages_url():
    release = make_release(NEW_VERSION)
    asset = esde_app_update.select_asset(
        release, os_name="Darwin", machine="arm64"
    )
    assert asset["name"] == f"ES-DE_{NEW_VERSION}-arm64.dmg"
    assert asset["url"] == download_url(
        NEW_VERSION, f"ES-DE_{NEW_VERSION}-arm64.dmg"
    )
    assert asset["kind"] == "dmg"
    # An asset the release does not list is not invented.
    stripped = make_release(NEW_VERSION)
    stripped["assets"] = [
        a for a in stripped["assets"] if "arm64.dmg" not in a["name"]
    ]
    assert esde_app_update.select_asset(
        stripped, os_name="Darwin", machine="arm64"
    ) is None


def test_fetch_latest_release_skips_drafts_and_prereleases():
    opener = FakeOpener(
        [
            make_release("9.9.9", draft=True),
            make_release("9.9.8", prerelease=True),
            make_release(NEW_VERSION),
            make_release(OLD_VERSION),
        ],
        {},
    )
    release = esde_app_update._fetch_latest_release(opener=opener)
    assert release["tag_name"] == f"v{NEW_VERSION}"


def test_check_latest_caches(monkeypatch, tmp_path):
    _home, support, _apps, overrides = make_env(tmp_path)
    opener = linux_opener(NEW_VERSION)
    first = esde_app_update.check_latest(
        now=1000.0, opener=opener, **overrides
    )
    assert first["checked"] is True
    assert first["latest"]["version"] == NEW_VERSION
    calls_after_first = len(opener.calls)
    second = esde_app_update.check_latest(
        now=1000.0 + 60, opener=opener, **overrides
    )
    assert second["checked"] is False
    assert len(opener.calls) == calls_after_first
    third = esde_app_update.check_latest(
        now=1000.0 + 60, opener=opener, force=True, **overrides
    )
    assert third["checked"] is True
    assert support.is_dir()


# ── Linux install / update ──────────────────────────────────────────


def test_perform_update_linux_installs_appimage(tmp_path):
    _home, support, apps_dir, overrides = make_env(tmp_path)
    opener = linux_opener(NEW_VERSION, payload=b"appimage-v-new")
    result = esde_app_update.perform_update(opener=opener, **overrides)
    assert result["success"] is True
    assert result["status"] == "installed"
    assert result["to_version"] == NEW_VERSION
    installed = apps_dir / "ES-DE_x64.AppImage"
    assert installed.read_bytes() == b"appimage-v-new"
    assert stat.S_IMODE(installed.stat().st_mode) & 0o111
    record = esde_app_setup._read_state(support)
    assert record["version"] == NEW_VERSION
    assert record["path"] == str(installed)
    update_state = esde_app_update._read_state(support)
    assert update_state["last_install"]["version"] == NEW_VERSION
    assert update_state["last_install"]["sha256"]


def test_perform_update_already_current(tmp_path):
    _home, _support, _apps, overrides = make_env(tmp_path)
    opener = linux_opener(NEW_VERSION)
    assert esde_app_update.perform_update(opener=opener, **overrides)["success"]
    again = esde_app_update.perform_update(opener=opener, **overrides)
    assert again["status"] == "current"
    assert again["success"] is False


def test_update_backs_up_previous_and_rollback_restores(tmp_path):
    _home, support, apps_dir, overrides = make_env(tmp_path)
    old_opener = linux_opener(OLD_VERSION, payload=b"appimage-v-old")
    assert esde_app_update.perform_update(
        opener=old_opener, **overrides
    )["success"]
    new_opener = linux_opener(NEW_VERSION, payload=b"appimage-v-new")
    result = esde_app_update.perform_update(opener=new_opener, **overrides)
    assert result["success"] is True
    assert result["backup"]
    installed = apps_dir / "ES-DE_x64.AppImage"
    assert installed.read_bytes() == b"appimage-v-new"
    backup = esde_app_update.latest_backup(support)
    assert backup["version"] == OLD_VERSION

    rolled = esde_app_update.rollback_update(**overrides)
    assert rolled["success"] is True
    assert rolled["version"] == OLD_VERSION
    assert installed.read_bytes() == b"appimage-v-old"
    assert esde_app_setup._read_state(support)["version"] == OLD_VERSION


def test_perform_update_size_mismatch_installs_nothing(
    monkeypatch, tmp_path
):
    _home, support, apps_dir, overrides = make_env(tmp_path)
    payload = b"appimage-v-new"
    opener = linux_opener(NEW_VERSION, payload=payload)
    monkeypatch.setattr(
        esde_app_update,
        "_expected_size",
        lambda url, opener=None: len(payload) + 5,
    )
    result = esde_app_update.perform_update(opener=opener, **overrides)
    assert result["success"] is False
    assert result["status"] == "size_failed"
    assert not (apps_dir / "ES-DE_x64.AppImage").exists()
    assert esde_app_setup._read_state(support) == {}


def test_perform_update_defers_while_esde_running(monkeypatch, tmp_path):
    _home, _support, apps_dir, overrides = make_env(tmp_path)
    monkeypatch.setattr(esde_app_setup, "esde_running", lambda: True)
    opener = linux_opener(NEW_VERSION)
    result = esde_app_update.perform_update(opener=opener, **overrides)
    assert result["status"] == "deferred"
    assert not (apps_dir / "ES-DE_x64.AppImage").exists()
    # The download itself never started.
    assert not any("packages.es-de.org" in c for c in opener.calls)


def test_update_status_states(tmp_path):
    _home, _support, _apps, overrides = make_env(tmp_path)
    opener = linux_opener(NEW_VERSION)
    status = esde_app_update.update_status(opener=opener, **overrides)
    assert status["state"] == "not_installed"
    assert status["latest_version"] == NEW_VERSION
    assert status["asset_supported"] is True

    assert esde_app_update.perform_update(opener=opener, **overrides)["success"]
    status = esde_app_update.update_status(opener=opener, **overrides)
    assert status["state"] == "up_to_date"
    assert status["installed_version"] == NEW_VERSION
    assert status["installed_source"] == "record"

    newer = linux_opener("3.6.0")
    status = esde_app_update.update_status(
        opener=newer, force=True, **overrides
    )
    assert status["state"] == "update_available"
    assert status["latest_version"] == "3.6.0"


def test_update_status_disabled_env(monkeypatch, tmp_path):
    _home, _support, _apps, overrides = make_env(tmp_path)
    monkeypatch.setenv("VPX_MANAGER_DISABLE_ESDE_APP_UPDATES", "1")
    status = esde_app_update.update_status(
        opener=linux_opener(NEW_VERSION), **overrides
    )
    assert status["state"] == "disabled"


def test_unmanaged_linux_appimage_reports_unknown_version(tmp_path):
    _home, _support, apps_dir, overrides = make_env(tmp_path)
    apps_dir.mkdir(parents=True)
    (apps_dir / "ES-DE_x64.AppImage").write_bytes(b"manual install")
    detected = esde_app_update.detect_installed(**overrides)
    assert detected["installed"] is True
    assert detected["version"] is None
    status = esde_app_update.update_status(
        opener=linux_opener(NEW_VERSION), **overrides
    )
    assert status["state"] == "unknown_version"


# ── macOS install ───────────────────────────────────────────────────


def test_perform_update_macos_installs_bundle(monkeypatch, tmp_path):
    _home, support, apps_dir, overrides = make_env(
        tmp_path, os_name="Darwin", machine="arm64"
    )
    monkeypatch.setattr(
        esde_app_setup, "_extract_app_from_dmg", fake_dmg_extractor
    )
    opener = mac_opener(NEW_VERSION)
    result = esde_app_update.perform_update(opener=opener, **overrides)
    assert result["success"] is True
    bundle = apps_dir / "ES-DE.app"
    assert (bundle / "Contents" / "MacOS" / "ES-DE").is_file()
    assert esde_app_setup.bundle_version(bundle) == NEW_VERSION
    record = esde_app_setup._read_state(support)
    assert record["version"] == NEW_VERSION
    assert record["path"] == str(bundle)


def test_unmanaged_macos_bundle_reports_plist_version(tmp_path):
    _home, _support, apps_dir, overrides = make_env(
        tmp_path, os_name="Darwin", machine="arm64"
    )
    apps_dir.mkdir(parents=True)
    bundle = apps_dir / "ES-DE.app"
    (bundle / "Contents").mkdir(parents=True)
    with open(bundle / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": OLD_VERSION}, fh)
    detected = esde_app_update.detect_installed(**overrides)
    assert detected["installed"] is True
    assert detected["version"] == OLD_VERSION
    assert detected["source"] == "bundle"


def test_install_artifact_rejects_wrong_kind(tmp_path):
    _home, _support, _apps, overrides = make_env(tmp_path)  # Linux env
    dmg = tmp_path / f"ES-DE_{NEW_VERSION}-arm64.dmg"
    dmg.write_bytes(b"not an appimage")
    result = esde_app_setup.install_artifact(
        dmg, version=NEW_VERSION, **overrides
    )
    assert result["success"] is False
    assert "AppImage" in result["error"]


# ── Remove ──────────────────────────────────────────────────────────


def test_remove_keeps_user_data_tree(tmp_path):
    home, support, apps_dir, overrides = make_env(tmp_path)
    data_dir = home / "ES-DE"
    (data_dir / "settings").mkdir(parents=True)
    sentinel = data_dir / "settings" / "es_settings.xml"
    sentinel.write_text("<settings/>", encoding="utf-8")
    rom = home / "ROMs" / "snes" / "game.zip"
    rom.parent.mkdir(parents=True)
    rom.write_bytes(b"rom")

    opener = linux_opener(NEW_VERSION)
    assert esde_app_update.perform_update(opener=opener, **overrides)["success"]
    # Make a backup too, so the remove has something to clean up.
    newer = linux_opener("3.6.0")
    assert esde_app_update.perform_update(opener=newer, **overrides)["success"]
    assert esde_app_update.latest_backup(support) is not None

    result = esde_app_setup.remove_install(**overrides)
    assert result["success"] is True, result
    assert not (apps_dir / "ES-DE_x64.AppImage").exists()
    assert esde_app_setup._read_state(support) == {}
    assert esde_app_update.latest_backup(support) is None
    # The user's data tree and ROMs are untouched.
    assert sentinel.read_text(encoding="utf-8") == "<settings/>"
    assert rom.read_bytes() == b"rom"
    assert result["install"]["installed"] is False


def test_remove_refused_while_esde_running(monkeypatch, tmp_path):
    _home, _support, apps_dir, overrides = make_env(tmp_path)
    opener = linux_opener(NEW_VERSION)
    assert esde_app_update.perform_update(opener=opener, **overrides)["success"]
    monkeypatch.setattr(esde_app_setup, "esde_running", lambda: True)
    result = esde_app_setup.remove_install(**overrides)
    assert result["success"] is False
    assert (apps_dir / "ES-DE_x64.AppImage").exists()


# ── Router smoke ────────────────────────────────────────────────────


def test_router_status_answers(monkeypatch):
    monkeypatch.setenv("VPX_MANAGER_DISABLE_ESDE_APP_UPDATES", "1")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.routers import esde_app

    app = FastAPI()
    app.include_router(esde_app.router)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/tools/esde-app/update/status")
    assert resp.status_code == 200
    assert resp.json()["state"] == "disabled"
    resp = client.get("/api/tools/esde-app/readiness")
    assert resp.status_code == 200
    assert "data_dir" in resp.json()
