"""Tests for the VPMU update service (backend/services/vpmu_update.py).

All fixtures are synthetic: a fake home tree, synthetic VPMU release
.tar.gz packages, and a fake GitHub opener that serves a canned
releases response, SHA256SUMS.txt and package bytes. No live network
calls, real VPMU binaries, or real VPX installs are used.
"""

import hashlib
import json
import tarfile
from pathlib import Path

import pytest

from backend.services import vpmu_setup, vpmu_update
from backend.services.vpmu_setup import install_package

SPIKE2_MARKER = "' synthetic spike2.vbs for tests\n"
CGC_MARKER = "' synthetic cgc.vbs for tests\n"
LIB_NAME = "plugin-vpmu.so"

LATEST_TAG = "v1.2.10"
OLD_VERSION = "1.2.8"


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


def _plugin_cfg(version):
    lines = ["[configuration]", "id = VPMU"]
    if version is not None:
        lines.append(f"version = {version}")
    lines += [
        "",
        "[libraries]",
        "macos.arm64 = plugin-vpmu.dylib",
        "macos.x64 = plugin-vpmu.dylib",
        f"linux.x64 = {LIB_NAME}",
        f"linux.aarch64 = {LIB_NAME}",
        f"windows.x64 = {LIB_NAME}",
    ]
    return "\n".join(lines) + "\n"


def make_package_bytes(tmp_path, version, stanza="pkg"):
    """A synthetic VPMU release .tar.gz as bytes (root folder inside)."""
    staging = tmp_path / stanza / f"VPMU-v{version}-linux-x64"
    plugin_dir = staging / "plugins" / "vpmu"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.cfg").write_text(
        _plugin_cfg(version), encoding="utf-8"
    )
    (plugin_dir / LIB_NAME).write_bytes(f"synthetic library {version}".encode())
    scripts_dir = staging / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "spike2.vbs").write_text(SPIKE2_MARKER, encoding="utf-8")
    (scripts_dir / "cgc.vbs").write_text(CGC_MARKER, encoding="utf-8")
    package = tmp_path / f"{stanza}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(staging, arcname=staging.name)
    return package.read_bytes()


def make_package_file(tmp_path, version, stanza="pkgfile"):
    data = make_package_bytes(tmp_path, version, stanza=stanza)
    path = tmp_path / f"{stanza}.tar.gz"
    path.write_bytes(data)
    return path


def _asset(name, tag):
    return {
        "name": name,
        "browser_download_url": (
            f"https://github.com/VPMUnleashed/vpmu/releases/download/{tag}/{name}"
        ),
        "size": 12345,
    }


def make_release(tag, package_bytes, sums_hash=None, prerelease=False):
    """A GitHub release dict whose linux-x64 asset is package_bytes."""
    asset_name = f"VPMU-{tag}-linux-x64.tar.gz"
    digest = sums_hash or hashlib.sha256(package_bytes).hexdigest()
    sums = f"{digest}  {asset_name}\n".encode()
    assets = [
        _asset(asset_name, tag),
        _asset(f"VPMU-{tag}-macos-arm64.tar.gz", tag),
        _asset(f"VPMU-{tag}-windows-x64.zip", tag),
        _asset("SHA256SUMS.txt", tag),
    ]
    release = {
        "tag_name": tag,
        "draft": False,
        "prerelease": prerelease,
        "html_url": f"https://github.com/VPMUnleashed/vpmu/releases/tag/{tag}",
        "published_at": "2026-12-14T00:00:00Z",
        "assets": assets,
    }
    return release, sums


class FakeGitHub:
    """opener(url, timeout) serving the canned release payloads."""

    def __init__(self, releases, sums, package_bytes):
        self.releases = releases
        self.sums = sums
        self.package_bytes = package_bytes
        self.api_calls = 0
        self.downloads = []

    def __call__(self, url, timeout):
        if url.startswith("https://api.github.com/"):
            self.api_calls += 1
            return json.dumps(self.releases).encode()
        if url.endswith("SHA256SUMS.txt"):
            return self.sums
        if url.endswith(".tar.gz"):
            self.downloads.append(url)
            return self.package_bytes
        raise AssertionError(f"unexpected URL: {url}")


def serve_latest(tmp_path, version="1.2.10", tag=LATEST_TAG, **release_kw):
    """(FakeGitHub, package_bytes) for one stable release."""
    package_bytes = make_package_bytes(tmp_path, version, stanza="latest")
    release, sums = make_release(tag, package_bytes, **release_kw)
    return FakeGitHub([release], sums, package_bytes), package_bytes


@pytest.fixture(autouse=True)
def _vpx_not_running(monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)


def install_old(tmp_path, overrides, version=OLD_VERSION):
    package = make_package_file(tmp_path, version, stanza="old")
    result = install_package(package, **overrides)
    assert result["success"], result
    return result


def installed_cfg_version(user_dir):
    cfg = user_dir / "plugins" / "vpmu" / "plugin.cfg"
    return vpmu_setup._plugin_version(cfg.parent)


# ── Version comparison ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("1.2.8", "1.2.10", -1),
        ("1.2.10", "1.2.8", 1),
        ("1.2.10", "1.2.10", 0),
        ("v1.2.9", "1.2.10", -1),
        ("1.3", "1.2.10", 1),
        ("1.2", "1.2.0", 0),
        ("2.0.0", "1.9.9", 1),
    ],
)
def test_compare_versions(a, b, expected):
    assert vpmu_update.compare_versions(a, b) == expected


def test_compare_versions_unparseable():
    assert vpmu_update.compare_versions("abc", "1.2.3") is None
    assert vpmu_update.compare_versions("1.2.3", None) is None
    assert vpmu_update.parse_version("") is None
    assert vpmu_update.parse_version("v1.2.8-test") == (1, 2, 8)


# ── Asset selection ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "os_name,machine,expected",
    [
        ("Darwin", "arm64", "VPMU-v1.2.10-macos-arm64.tar.gz"),
        ("Darwin", "x86_64", "VPMU-v1.2.10-macos-x64.tar.gz"),
        ("Linux", "x86_64", "VPMU-v1.2.10-linux-x64.tar.gz"),
        ("Linux", "aarch64", "VPMU-v1.2.10-linux-aarch64.tar.gz"),
        ("Windows", "x86_64", None),
    ],
)
def test_platform_asset_name(os_name, machine, expected):
    assert (
        vpmu_update.platform_asset_name(
            "v1.2.10", os_name=os_name, machine=machine
        )
        == expected
    )


def test_select_asset_exact_and_fallback(tmp_path):
    package_bytes = make_package_bytes(tmp_path, "1.2.10")
    release, _sums = make_release(LATEST_TAG, package_bytes)
    asset = vpmu_update.select_asset(release, os_name="Linux", machine="x86_64")
    assert asset["name"] == "VPMU-v1.2.10-linux-x64.tar.gz"
    # Windows has no .tar.gz package the installer can consume.
    assert (
        vpmu_update.select_asset(release, os_name="Windows", machine="x86_64")
        is None
    )
    # A renamed-but-suffixed asset still matches as a fallback.
    renamed = dict(release)
    renamed["assets"] = [
        {"name": "mirror-linux-x64.tar.gz", "browser_download_url": "https://github.com/x"}
    ]
    asset = vpmu_update.select_asset(renamed, os_name="Linux", machine="x86_64")
    assert asset["name"] == "mirror-linux-x64.tar.gz"


def test_fetch_allows_github_redirect_hosts():
    """Asset fetches redirect to release-assets.githubusercontent.com;
    the final URL may be a download host, but not an arbitrary one."""
    import io

    class Redirected(io.BytesIO):
        def geturl(self):
            return (
                "https://release-assets.githubusercontent.com/"
                "github-production-release-asset/1/abc?sig=x"
            )

    data = vpmu_update._fetch(
        "https://github.com/VPMUnleashed/vpmu/releases/download/"
        "v1.2.10/SHA256SUMS.txt",
        1024,
        opener=lambda url, timeout: Redirected(b"sums"),
    )
    assert data == b"sums"

    class Evil(io.BytesIO):
        def geturl(self):
            return "https://evil.example.com/SHA256SUMS.txt"

    with pytest.raises(ValueError):
        vpmu_update._fetch(
            "https://github.com/VPMUnleashed/vpmu/releases/download/"
            "v1.2.10/SHA256SUMS.txt",
            1024,
            opener=lambda url, timeout: Evil(b"sums"),
        )
    # And a non-GitHub starting URL is refused outright.
    with pytest.raises(ValueError):
        vpmu_update._fetch(
            "https://evil.example.com/releases",
            1024,
            opener=lambda url, timeout: b"{}",
        )


def test_parse_sha256sums():
    text = (
        "a" * 64 + "  VPMU-v1.2.10-linux-x64.tar.gz\n"
        + "b" * 64 + " *VPMU-v1.2.10-macos-arm64.tar.gz\n"
        + "not a checksum line\n"
    )
    sums = vpmu_update.parse_sha256sums(text)
    assert sums["VPMU-v1.2.10-linux-x64.tar.gz"] == "a" * 64
    assert sums["VPMU-v1.2.10-macos-arm64.tar.gz"] == "b" * 64
    assert len(sums) == 2


# ── Installed-version detection ─────────────────────────────────────


def test_detect_not_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    info = vpmu_update.detect_installed(**overrides)
    assert info["installed"] is False
    assert info["version"] is None


def test_detect_via_record_then_plugin_marker(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    info = vpmu_update.detect_installed(**overrides)
    assert info["installed"] is True
    assert info["version"] == OLD_VERSION
    assert info["source"] == "record"
    # Remove the manager's install record: the plugin.cfg marker is
    # the fallback source.
    (support / "vpmu-setup-state.json").unlink()
    info = vpmu_update.detect_installed(**overrides)
    assert info["version"] == OLD_VERSION
    assert info["source"] == "plugin"


def test_detect_record_wins_over_marker(tmp_path):
    _home, _user_dir, support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    state_path = support / "vpmu-setup-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["version"] = "1.2.9"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    info = vpmu_update.detect_installed(**overrides)
    assert info["version"] == "1.2.9"
    assert info["source"] == "record"


def test_detect_unknown_version(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    package = make_package_file(tmp_path, None, stanza="noversion")
    result = install_package(package, **overrides)
    assert result["success"], result
    info = vpmu_update.detect_installed(**overrides)
    assert info["installed"] is True
    assert info["version"] is None
    assert info["source"] is None


# ── Check / status states ───────────────────────────────────────────


def test_status_not_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    github, _pkg = serve_latest(tmp_path)
    info = vpmu_update.update_status(opener=github, **overrides)
    assert info["state"] == "not_installed"
    assert info["latest_version"] == "1.2.10"
    assert info["asset_name"] == "VPMU-v1.2.10-linux-x64.tar.gz"
    assert info["asset_supported"] is True


def test_status_update_available(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    github, _pkg = serve_latest(tmp_path)
    info = vpmu_update.update_status(opener=github, **overrides)
    assert info["state"] == "update_available"
    assert info["installed_version"] == OLD_VERSION
    assert info["latest_version"] == "1.2.10"


def test_status_up_to_date(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides, version="1.2.10")
    github, _pkg = serve_latest(tmp_path)
    info = vpmu_update.update_status(opener=github, **overrides)
    assert info["state"] == "up_to_date"


def test_status_unknown_version_offers_update(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    package = make_package_file(tmp_path, None, stanza="noversion2")
    assert install_package(package, **overrides)["success"]
    github, _pkg = serve_latest(tmp_path)
    info = vpmu_update.update_status(opener=github, **overrides)
    assert info["state"] == "unknown_version"
    assert info["installed_version"] is None
    assert info["latest_version"] == "1.2.10"


def test_status_offline_is_silent_error(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)

    def boom(url, timeout):
        raise ConnectionError("no network")

    info = vpmu_update.update_status(opener=boom, **overrides)
    assert info["state"] == "error"
    assert info["check_error"]


def test_status_skips_prereleases(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    package_bytes = make_package_bytes(tmp_path, "1.2.10", stanza="stable")
    stable, sums = make_release(LATEST_TAG, package_bytes)
    beta, _ = make_release("v1.3.0", package_bytes, prerelease=True)
    github = FakeGitHub([beta, stable], sums, package_bytes)
    info = vpmu_update.update_status(opener=github, **overrides)
    assert info["latest_version"] == "1.2.10"
    assert info["state"] == "update_available"


def test_check_cache_throttles_and_force_bypasses(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    github, _pkg = serve_latest(tmp_path)
    now = 1_700_000_000.0
    vpmu_update.update_status(now=now, opener=github, **overrides)
    vpmu_update.update_status(now=now + 60, opener=github, **overrides)
    assert github.api_calls == 1
    vpmu_update.update_status(now=now + 120, opener=github, force=True, **overrides)
    assert github.api_calls == 2
    # After the cache window (measured from the last check, which the
    # forced check moved to now+120) the next visit checks again.
    vpmu_update.update_status(
        now=now + 120 + vpmu_update.CHECK_INTERVAL_SECONDS + 1,
        opener=github,
        **overrides,
    )
    assert github.api_calls == 3


# ── Download + install flow ─────────────────────────────────────────


def test_perform_update_end_to_end(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    github, _pkg = serve_latest(tmp_path)

    result = vpmu_update.perform_update(opener=github, **overrides)

    assert result["success"], result
    assert result["status"] == "installed"
    assert result["from_version"] == OLD_VERSION
    assert result["to_version"] == "1.2.10"
    assert installed_cfg_version(user_dir) == "1.2.10"
    assert result["readiness"]["ready"] is True
    # The install record and kept copy moved to the new version.
    record = json.loads(
        (support / "vpmu-setup-state.json").read_text(encoding="utf-8")
    )
    assert record["version"] == "1.2.10"
    kept_cfg = support / "vpmu-package" / "plugins" / "vpmu" / "plugin.cfg"
    assert vpmu_setup._plugin_version(kept_cfg.parent) == "1.2.10"
    # A rollback backup of the old version exists.
    assert result["backup"]
    backup = vpmu_update.latest_backup(support)
    assert backup["version"] == OLD_VERSION
    # The update state remembers the install.
    update_state = json.loads(
        (support / "vpmu_update.json").read_text(encoding="utf-8")
    )
    assert update_state["last_install"]["version"] == "1.2.10"
    assert update_state["last_install"]["from_version"] == OLD_VERSION


def test_perform_update_first_install(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    github, _pkg = serve_latest(tmp_path)
    result = vpmu_update.perform_update(opener=github, **overrides)
    assert result["success"], result
    assert result["backup"] is None
    assert installed_cfg_version(user_dir) == "1.2.10"


def test_perform_update_checksum_mismatch_aborts(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    package_bytes = make_package_bytes(tmp_path, "1.2.10", stanza="badsum")
    release, sums = make_release(
        LATEST_TAG, package_bytes, sums_hash="0" * 64
    )
    github = FakeGitHub([release], sums, package_bytes)
    result = vpmu_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "checksum_failed"
    assert installed_cfg_version(user_dir) == OLD_VERSION


def test_perform_update_defers_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    github, _pkg = serve_latest(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    result = vpmu_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "deferred"
    assert github.downloads == []
    assert installed_cfg_version(user_dir) == OLD_VERSION


def test_perform_update_already_current(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides, version="1.2.10")
    github, _pkg = serve_latest(tmp_path)
    result = vpmu_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "current"
    assert github.downloads == []


def test_rollback_restores_previous_version(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    install_old(tmp_path, overrides)
    github, _pkg = serve_latest(tmp_path)
    assert vpmu_update.perform_update(opener=github, **overrides)["success"]
    assert installed_cfg_version(user_dir) == "1.2.10"

    result = vpmu_update.rollback_update(**overrides)

    assert result["success"], result
    assert result["status"] == "rolled_back"
    assert result["version"] == OLD_VERSION
    assert installed_cfg_version(user_dir) == OLD_VERSION
    record = json.loads(
        (support / "vpmu-setup-state.json").read_text(encoding="utf-8")
    )
    assert record["version"] == OLD_VERSION
    kept_cfg = support / "vpmu-package" / "plugins" / "vpmu" / "plugin.cfg"
    assert vpmu_setup._plugin_version(kept_cfg.parent) == OLD_VERSION


def test_rollback_without_backup(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    result = vpmu_update.rollback_update(**overrides)
    assert result["success"] is False
    assert "no VPMU backup" in result["error"]
