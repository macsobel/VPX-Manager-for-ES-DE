"""Tests for the Head Tracking services
(backend/services/headtracking_setup.py + headtracking_update.py).

All fixtures are synthetic: a fake home tree, synthetic Head
Tracking release packages (plugin.cfg deliberately carrying the
stale upstream version "0.0.40"), and a fake GitHub opener serving
canned releases with API-style sha256 digests. No live network
calls, real binaries, or real VPX installs are used.
"""

import hashlib
import io
import json
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from backend.services import headtracking_setup, headtracking_update, vpmu_setup

LIB_NAME = "libheadtracking.so"
STALE_CFG_VERSION = "0.0.40"

OLD_VERSION = "0.0.49"
NEW_VERSION = "0.0.50"
OLD_TAG = f"v{OLD_VERSION}-preview"
NEW_TAG = f"v{NEW_VERSION}-preview"


# ── Fixtures / helpers ──────────────────────────────────────────────


def make_home(tmp_path):
    """A fake Linux home with a VPX 10.9 user folder and a bare ini."""
    home = tmp_path / "home"
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text("[Frontend]\n", encoding="utf-8")
    support = tmp_path / "support"
    overrides = {
        "home": home,
        "os_name": "Linux",
        "support_dir": support,
    }
    return home, user_dir, support, overrides


def _plugin_cfg():
    """The upstream plugin.cfg shape — version stuck at 0.0.40."""
    return (
        "[configuration]\n"
        'id = "HeadTracking"\n'
        'name = "Head Tracking"\n'
        f'version = "{STALE_CFG_VERSION}"\n'
        "\n"
        "[libraries]\n"
        'windows.x64 = "headtracking.dll"\n'
        f'linux.x64 = "{LIB_NAME}"\n'
        f'linux.aarch64 = "{LIB_NAME}"\n'
        'macos.x64 = "libheadtracking.dylib"\n'
        'macos.arm64 = "libheadtracking.dylib"\n'
    )


def make_package_bytes(tmp_path, version, stanza="pkg"):
    """A synthetic release .tar.gz (flat layout, like upstream)."""
    staging = tmp_path / stanza
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "plugin.cfg").write_text(_plugin_cfg(), encoding="utf-8")
    (staging / LIB_NAME).write_bytes(f"synthetic library {version}".encode())
    (staging / "headtracking-demo").write_bytes(b"demo binary")
    (staging / "README.md").write_text("readme", encoding="utf-8")
    (staging / "LICENSE").write_text("GPL", encoding="utf-8")
    package = tmp_path / f"{stanza}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        for name in ("plugin.cfg", LIB_NAME, "headtracking-demo",
                     "README.md", "LICENSE"):
            tar.add(staging / name, arcname=name)
    return package.read_bytes()


def _asset(name, tag, digest=None, size=12345):
    asset = {
        "name": name,
        "browser_download_url": (
            f"https://github.com/Le-Syl21/headtracking/releases/download/{tag}/{name}"
        ),
        "size": size,
    }
    if digest is not None:
        asset["digest"] = f"sha256:{digest}"
    return asset


def make_release(tag, package_bytes, digest=None, prerelease=False,
                 with_digest=True):
    """A GitHub release dict whose linux-x86_64 asset is package_bytes."""
    asset_name = f"headtracking-{tag[1:]}-linux-x86_64.tar.gz"
    real_digest = digest or hashlib.sha256(package_bytes).hexdigest()
    assets = [
        _asset(asset_name, tag,
               digest=real_digest if with_digest else None),
        _asset(f"headtracking-{tag[1:]}-linux-aarch64.tar.gz", tag,
               digest="a" * 64),
        _asset(f"headtracking-{tag[1:]}-macos-aarch64.tar.gz", tag,
               digest="b" * 64),
        _asset(f"headtracking-{tag[1:]}-windows-x86_64.zip", tag,
               digest="c" * 64),
    ]
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": prerelease,
        "html_url": f"https://github.com/Le-Syl21/headtracking/releases/tag/{tag}",
        "published_at": "2026-12-15T00:00:00Z",
        "assets": assets,
    }


class FakeGitHub:
    """opener(url, timeout) serving the canned release payloads."""

    def __init__(self, releases, package_bytes):
        self.releases = releases
        self.package_bytes = package_bytes
        self.api_calls = 0
        self.downloads = []

    def __call__(self, url, timeout):
        if url.startswith("https://api.github.com/"):
            self.api_calls += 1
            return json.dumps(self.releases).encode()
        if url.endswith((".tar.gz", ".zip")):
            self.downloads.append(url)
            return self.package_bytes
        raise AssertionError(f"unexpected URL: {url}")


def serve(tmp_path, version=NEW_VERSION, tag=NEW_TAG, stanza="latest",
          **release_kw):
    package_bytes = make_package_bytes(tmp_path, version, stanza=stanza)
    release = make_release(tag, package_bytes, **release_kw)
    return FakeGitHub([release], package_bytes), package_bytes


@pytest.fixture(autouse=True)
def _vpx_not_running(monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)


def plugin_dir(user_dir):
    return user_dir / "plugins" / "headtracking"


def installed_lib_text(user_dir):
    return (plugin_dir(user_dir) / LIB_NAME).read_text(encoding="utf-8")


def ini_value(user_dir, key):
    return vpmu_setup.ini_get(user_dir / "VPinballX.ini",
                              "Plugin.HeadTracking", key)


def install_via_update(tmp_path, overrides, version=OLD_VERSION,
                       tag=OLD_TAG, stanza="old"):
    github, _pkg = serve(tmp_path, version=version, tag=tag, stanza=stanza)
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"], result
    return result


# ── Version comparison ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("0.0.49", "0.0.50", -1),
        ("0.0.50", "0.0.49", 1),
        ("v0.0.50-preview", "0.0.50", 0),
        ("0.0.50", "0.0.50", 0),
        ("0.1.0", "0.0.99", 1),
    ],
)
def test_compare_versions(a, b, expected):
    assert headtracking_update.compare_versions(a, b) == expected


def test_release_version_strips_tag_decorations():
    assert headtracking_update.release_version("v0.0.50-preview") == "0.0.50"
    assert headtracking_update.release_version("v0.0.49-preview") == "0.0.49"
    assert headtracking_update.release_version("junk") is None


# ── Asset selection ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "os_name,machine,expected",
    [
        ("Linux", "x86_64", "headtracking-0.0.50-preview-linux-x86_64.tar.gz"),
        ("Linux", "aarch64", "headtracking-0.0.50-preview-linux-aarch64.tar.gz"),
        ("Darwin", "arm64", "headtracking-0.0.50-preview-macos-aarch64.tar.gz"),
        ("Darwin", "x86_64", None),  # no Intel Mac build upstream
        ("Windows", "x86_64", "headtracking-0.0.50-preview-windows-x86_64.zip"),
    ],
)
def test_platform_asset_name(os_name, machine, expected):
    assert (
        headtracking_update.platform_asset_name(
            NEW_TAG, os_name=os_name, machine=machine
        )
        == expected
    )


def test_select_asset_exact_fallback_and_intel(tmp_path):
    _github, package_bytes = serve(tmp_path)
    release = make_release(NEW_TAG, package_bytes)
    asset = headtracking_update.select_asset(
        release, os_name="Linux", machine="x86_64"
    )
    assert asset["name"].endswith("-linux-x86_64.tar.gz")
    assert (
        headtracking_update.select_asset(release, os_name="Darwin",
                                         machine="x86_64")
        is None
    )
    win = headtracking_update.select_asset(
        release, os_name="Windows", machine="x86_64"
    )
    assert win["name"].endswith("-windows-x86_64.zip")
    renamed = dict(release)
    renamed["assets"] = [
        {"name": "mirror-linux-x86_64.tar.gz",
         "browser_download_url": "https://github.com/x"}
    ]
    asset = headtracking_update.select_asset(
        renamed, os_name="Linux", machine="x86_64"
    )
    assert asset["name"] == "mirror-linux-x86_64.tar.gz"


def test_asset_digest_parsing():
    assert headtracking_update.asset_digest(
        {"digest": "sha256:" + "a" * 64}
    ) == "a" * 64
    assert headtracking_update.asset_digest({"digest": "A" * 64}) == "a" * 64
    assert headtracking_update.asset_digest({"digest": "sha256:xyz"}) is None
    assert headtracking_update.asset_digest({}) is None
    assert headtracking_update.asset_digest(None) is None


def test_fetch_allows_github_redirect_hosts():
    class Redirected(io.BytesIO):
        def geturl(self):
            return (
                "https://release-assets.githubusercontent.com/"
                "github-production-release-asset/1/abc?sig=x"
            )

    data = headtracking_update._fetch(
        "https://github.com/Le-Syl21/headtracking/releases/download/"
        "v0.0.50-preview/x.tar.gz",
        1024,
        opener=lambda url, timeout: Redirected(b"pkg"),
    )
    assert data == b"pkg"

    class Evil(io.BytesIO):
        def geturl(self):
            return "https://evil.example.com/x.tar.gz"

    with pytest.raises(ValueError):
        headtracking_update._fetch(
            "https://github.com/Le-Syl21/headtracking/releases/download/"
            "v0.0.50-preview/x.tar.gz",
            1024,
            opener=lambda url, timeout: Evil(b"pkg"),
        )
    with pytest.raises(ValueError):
        headtracking_update._fetch(
            "https://evil.example.com/releases",
            1024,
            opener=lambda url, timeout: b"{}",
        )


# ── Installed-version detection ─────────────────────────────────────


def test_detect_not_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    info = headtracking_update.detect_installed(**overrides)
    assert info["installed"] is False
    assert info["version"] is None


def test_detect_foreign_install_is_unknown(tmp_path):
    """A plugin placed by hand has no manager record: version unknown,
    and the stale plugin.cfg version (0.0.40) is never reported."""
    _home, user_dir, _support, overrides = make_home(tmp_path)
    target = plugin_dir(user_dir)
    target.mkdir(parents=True)
    (target / "plugin.cfg").write_text(_plugin_cfg(), encoding="utf-8")
    (target / LIB_NAME).write_bytes(b"foreign library")
    info = headtracking_update.detect_installed(**overrides)
    assert info["installed"] is True
    assert info["version"] is None
    assert info["source"] is None


def test_detect_via_record(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    info = headtracking_update.detect_installed(**overrides)
    assert info["installed"] is True
    assert info["version"] == OLD_VERSION
    assert info["source"] == "record"


# ── Check / status states ───────────────────────────────────────────


def test_status_not_installed(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    github, _pkg = serve(tmp_path)
    info = headtracking_update.update_status(opener=github, **overrides)
    assert info["state"] == "not_installed"
    assert info["latest_version"] == NEW_VERSION
    assert info["latest_tag"] == NEW_TAG
    assert info["asset_supported"] is True


def test_status_update_available(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    github, _pkg = serve(tmp_path, stanza="newer")
    info = headtracking_update.update_status(
        opener=github, force=True, **overrides
    )
    assert info["state"] == "update_available"
    assert info["installed_version"] == OLD_VERSION
    assert info["latest_version"] == NEW_VERSION


def test_status_up_to_date(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides, version=NEW_VERSION,
                       tag=NEW_TAG, stanza="current")
    github, _pkg = serve(tmp_path, stanza="newer2")
    info = headtracking_update.update_status(
        opener=github, force=True, **overrides
    )
    assert info["state"] == "up_to_date"


def test_status_unknown_version_offers_install(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    target = plugin_dir(user_dir)
    target.mkdir(parents=True)
    (target / "plugin.cfg").write_text(_plugin_cfg(), encoding="utf-8")
    (target / LIB_NAME).write_bytes(b"foreign library")
    github, _pkg = serve(tmp_path)
    info = headtracking_update.update_status(opener=github, **overrides)
    assert info["state"] == "unknown_version"
    assert info["installed_version"] is None
    assert info["latest_version"] == NEW_VERSION


def test_status_offline_is_silent_error(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)

    def boom(url, timeout):
        raise ConnectionError("no network")

    info = headtracking_update.update_status(opener=boom, **overrides)
    assert info["state"] == "error"
    assert info["check_error"]


def test_status_disabled_by_env(tmp_path, monkeypatch):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    monkeypatch.setenv("VPX_MANAGER_DISABLE_HEADTRACKING_UPDATES", "1")
    github, _pkg = serve(tmp_path)
    info = headtracking_update.update_status(opener=github, **overrides)
    assert info["state"] == "disabled"
    assert github.api_calls == 0


def test_status_intel_mac_unsupported(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    overrides = dict(overrides, os_name="Darwin", machine="x86_64")
    github, _pkg = serve(tmp_path)
    info = headtracking_update.update_status(opener=github, **overrides)
    assert info["asset_supported"] is False
    assert "Intel" in info["unsupported_reason"]


def test_check_cache_throttles_and_force_bypasses(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    github, _pkg = serve(tmp_path)
    now = 1_700_000_000.0
    headtracking_update.update_status(now=now, opener=github, **overrides)
    headtracking_update.update_status(now=now + 60, opener=github, **overrides)
    assert github.api_calls == 1
    headtracking_update.update_status(
        now=now + 120, opener=github, force=True, **overrides
    )
    assert github.api_calls == 2
    headtracking_update.update_status(
        now=now + 120 + headtracking_update.CHECK_INTERVAL_SECONDS + 1,
        opener=github,
        **overrides,
    )
    assert github.api_calls == 3


def test_status_reports_app_copy_shadow(tmp_path):
    """A copy inside the VPX install folder shadows the managed one."""
    home, user_dir, _support, overrides = make_home(tmp_path)
    app = tmp_path / "VPinballX.app"
    shadow = app / "Contents" / "plugins" / "headtracking"
    shadow.mkdir(parents=True)
    (shadow / "plugin.cfg").write_text(_plugin_cfg(), encoding="utf-8")
    (shadow / LIB_NAME).write_bytes(b"shadow library")
    overrides = dict(overrides, app=app)
    readiness = headtracking_setup.check_readiness(**overrides)
    assert readiness["app_copy_present"] is True
    github, _pkg = serve(tmp_path)
    info = headtracking_update.update_status(opener=github, **overrides)
    assert info["app_copy_present"] is True


# ── Download + install flow ─────────────────────────────────────────


def test_perform_update_first_install(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    github, _pkg = serve(tmp_path)
    result = headtracking_update.perform_update(opener=github, **overrides)

    assert result["success"], result
    assert result["status"] == "installed"
    assert result["from_version"] is None
    assert result["to_version"] == NEW_VERSION
    assert result["backup"] is None
    # Exactly two files installed — no demo, README, or LICENSE.
    names = sorted(p.name for p in plugin_dir(user_dir).iterdir())
    assert names == ["libheadtracking.so", "plugin.cfg"]
    assert installed_lib_text(user_dir) == f"synthetic library {NEW_VERSION}"
    # The install record carries the release version, not the stale
    # plugin.cfg version.
    record = json.loads(
        (support / "headtracking-setup-state.json").read_text(encoding="utf-8")
    )
    assert record["version"] == NEW_VERSION
    # Kept copy refreshed with the same two files.
    kept = support / "headtracking-package"
    assert sorted(p.name for p in kept.iterdir()) == [
        "libheadtracking.so", "plugin.cfg",
    ]
    # First install wrote the full ini defaults block.
    assert result["readiness"]["ready"] is True
    for key, value in headtracking_setup.INI_DEFAULTS:
        assert ini_value(user_dir, key) == value, key
    # Update state remembers the install.
    update_state = json.loads(
        (support / "headtracking_update.json").read_text(encoding="utf-8")
    )
    assert update_state["last_install"]["version"] == NEW_VERSION


def test_perform_update_end_to_end_with_backup(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    github, _pkg = serve(tmp_path, stanza="newer3")
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"], result
    assert result["from_version"] == OLD_VERSION
    assert result["to_version"] == NEW_VERSION
    assert installed_lib_text(user_dir) == f"synthetic library {NEW_VERSION}"
    assert result["backup"]
    backup = headtracking_update.latest_backup(_support)
    assert backup["version"] == OLD_VERSION


def test_update_preserves_tuned_ini_values(tmp_path):
    """Aaron's proof case: tuned values survive; only missing keys
    are (re)added, with their defaults."""
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    ini = user_dir / "VPinballX.ini"
    for key, value in [("Backend", "1"), ("Notifications", "1"),
                       ("Gain", "0.35"), ("InvertY", "1"), ("InvertZ", "1")]:
        vpmu_setup.ini_set(ini, "Plugin.HeadTracking", key, value)
    # Drop one default key entirely: the update must re-add it.
    text = ini.read_text(encoding="utf-8")
    text = "\n".join(
        line for line in text.splitlines()
        if not line.startswith("MedianWindow")
    )
    ini.write_text(text + "\n", encoding="utf-8")
    assert ini_value(user_dir, "MedianWindow") is None

    github, _pkg = serve(tmp_path, stanza="newer4")
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"], result
    assert ini_value(user_dir, "Gain") == "0.35"
    assert ini_value(user_dir, "Backend") == "1"
    assert ini_value(user_dir, "Notifications") == "1"
    assert ini_value(user_dir, "InvertY") == "1"
    assert ini_value(user_dir, "InvertZ") == "1"
    assert ini_value(user_dir, "MedianWindow") == "3"


def test_perform_update_checksum_mismatch_aborts(tmp_path):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    package_bytes = make_package_bytes(tmp_path, NEW_VERSION, stanza="badsum")
    release = make_release(NEW_TAG, package_bytes, digest="0" * 64)
    github = FakeGitHub([release], package_bytes)
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "checksum_failed"
    assert installed_lib_text(user_dir) == f"synthetic library {OLD_VERSION}"


def test_perform_update_missing_digest_aborts(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    package_bytes = make_package_bytes(tmp_path, NEW_VERSION, stanza="nodigest")
    release = make_release(NEW_TAG, package_bytes, with_digest=False)
    github = FakeGitHub([release], package_bytes)
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "error"
    assert "digest" in result["error"]


def test_perform_update_defers_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    github, _pkg = serve(tmp_path, stanza="newer5")
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "deferred"
    assert github.downloads == []
    assert installed_lib_text(user_dir) == f"synthetic library {OLD_VERSION}"


def test_perform_update_already_current(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides, version=NEW_VERSION,
                       tag=NEW_TAG, stanza="current2")
    github, _pkg = serve(tmp_path, stanza="newer6")
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "current"
    assert github.downloads == []


def test_perform_update_intel_mac_unsupported(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    overrides = dict(overrides, os_name="Darwin", machine="x86_64")
    github, _pkg = serve(tmp_path)
    result = headtracking_update.perform_update(opener=github, **overrides)
    assert result["success"] is False
    assert result["status"] == "unsupported"
    assert "Intel" in result["error"]
    assert github.downloads == []


# ── Ini deferral + repair ───────────────────────────────────────────


def test_install_defers_ini_while_vpx_running(tmp_path, monkeypatch):
    _home, user_dir, support, overrides = make_home(tmp_path)
    package_bytes = make_package_bytes(tmp_path, NEW_VERSION, stanza="defer")
    package = tmp_path / "defer.tar.gz"
    package.write_bytes(package_bytes)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    result = headtracking_setup.install_package(
        package, version=NEW_VERSION, **overrides
    )
    assert result["success"], result
    assert result["ini_deferred"] is True
    assert ini_value(user_dir, "Enable") is None
    state = json.loads(
        (support / "headtracking-setup-state.json").read_text(encoding="utf-8")
    )
    assert state["ini_pending"] is True
    # Once VPX is closed, a repairing readiness check applies them.
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    readiness = headtracking_setup.check_readiness(repair=True, **overrides)
    assert "ini" in readiness["repaired"]
    assert ini_value(user_dir, "Enable") == "1"
    assert ini_value(user_dir, "Gain") == "1.0"


# ── Windows package (.zip) ──────────────────────────────────────────


def test_windows_zip_install(tmp_path):
    home = tmp_path / "whome"
    user_dir = home / "AppData" / "Roaming" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text("[Frontend]\n", encoding="utf-8")
    support = tmp_path / "wsupport"
    overrides = {"home": home, "os_name": "Windows", "support_dir": support}

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("plugin.cfg", _plugin_cfg())
        zf.writestr("headtracking.dll", "synthetic windows library")
        zf.writestr("headtracking-demo.exe", "demo")
    package = tmp_path / "win.zip"
    package.write_bytes(buf.getvalue())

    result = headtracking_setup.install_package(
        package, version=NEW_VERSION, **overrides
    )
    assert result["success"], result
    target = user_dir / "plugins" / "headtracking"
    assert sorted(p.name for p in target.iterdir()) == [
        "headtracking.dll", "plugin.cfg",
    ]
    assert ini_value(user_dir, "Enable") == "1"


# ── macOS v0.0.55+ app bundle tarball (root demo symlink) ───────────


def test_macos_tar_with_demo_symlink_installs_cleanly(tmp_path):
    """Upstream v0.0.55+ macOS packages include a root symlink
    ``headtracking-demo -> Headtracking Demo.app/Contents/MacOS/headtracking-demo``.
    Extraction must skip symlinks and install plugin.cfg + libheadtracking.dylib."""
    home = tmp_path / "mhome"
    user_dir = home / "Library" / "Application Support" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    (user_dir / "VPinballX.ini").write_text("[Frontend]\n", encoding="utf-8")
    support = tmp_path / "msupport"
    overrides = {
        "home": home,
        "os_name": "Darwin",
        "machine": "arm64",
        "support_dir": support,
    }

    package = tmp_path / "headtracking-0.0.56-preview-app-macos-aarch64.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        cfg_bytes = _plugin_cfg().encode("utf-8")
        info = tarfile.TarInfo("./plugin.cfg")
        info.size = len(cfg_bytes)
        tar.addfile(info, io.BytesIO(cfg_bytes))

        lib_bytes = b"synthetic macos dylib 0.0.56"
        info = tarfile.TarInfo("./libheadtracking.dylib")
        info.size = len(lib_bytes)
        tar.addfile(info, io.BytesIO(lib_bytes))

        demo_bytes = b"synthetic demo binary"
        info = tarfile.TarInfo("./Headtracking Demo.app/Contents/MacOS/headtracking-demo")
        info.size = len(demo_bytes)
        tar.addfile(info, io.BytesIO(demo_bytes))

        link = tarfile.TarInfo("./headtracking-demo")
        link.type = tarfile.SYMTYPE
        link.linkname = "Headtracking Demo.app/Contents/MacOS/headtracking-demo"
        tar.addfile(link)

    result = headtracking_setup.install_package(
        package, version="0.0.56", **overrides
    )
    assert result["success"], result
    target = user_dir / "plugins" / "headtracking"
    assert sorted(p.name for p in target.iterdir()) == [
        "libheadtracking.dylib", "plugin.cfg",
    ]
    assert (target / "libheadtracking.dylib").read_bytes() == lib_bytes
    assert ini_value(user_dir, "Enable") == "1"


def test_select_asset_matches_macos_app_archive_name():
    release = {
        "tag_name": "v0.0.56-preview",
        "assets": [
            _asset(
                "headtracking-0.0.56-preview-app-macos-aarch64.tar.gz",
                "v0.0.56-preview",
                digest="b" * 64,
            ),
        ],
    }
    asset = headtracking_update.select_asset(
        release, os_name="Darwin", machine="arm64"
    )
    assert asset is not None
    assert asset["name"] == "headtracking-0.0.56-preview-app-macos-aarch64.tar.gz"


def test_tar_still_rejects_hardlinks_and_symlinked_plugin_cfg(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)

    # Hardlink entry must still be rejected.
    hardlink_pkg = tmp_path / "hardlink.tar.gz"
    with tarfile.open(hardlink_pkg, "w:gz") as tar:
        cfg_bytes = _plugin_cfg().encode("utf-8")
        info = tarfile.TarInfo("plugin.cfg")
        info.size = len(cfg_bytes)
        tar.addfile(info, io.BytesIO(cfg_bytes))

        link = tarfile.TarInfo("link.cfg")
        link.type = tarfile.LNKTYPE
        link.linkname = "plugin.cfg"
        tar.addfile(link)

    result = headtracking_setup.install_package(
        hardlink_pkg, version=NEW_VERSION, **overrides
    )
    assert result["success"] is False
    assert "unsupported link or special entry" in result["error"]

    # A symlink posing as plugin.cfg is skipped, so package validation fails.
    symlink_cfg_pkg = tmp_path / "symlink_cfg.tar.gz"
    with tarfile.open(symlink_cfg_pkg, "w:gz") as tar:
        link = tarfile.TarInfo("plugin.cfg")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)

        lib_bytes = b"synthetic library"
        info = tarfile.TarInfo(LIB_NAME)
        info.size = len(lib_bytes)
        tar.addfile(info, io.BytesIO(lib_bytes))

    result = headtracking_setup.install_package(
        symlink_cfg_pkg, version=NEW_VERSION, **overrides
    )
    assert result["success"] is False
    assert "does not look like a Head Tracking release" in result["error"]


# ── Rollback ────────────────────────────────────────────────────────


def test_rollback_restores_previous_version(tmp_path):
    _home, user_dir, support, overrides = make_home(tmp_path)
    install_via_update(tmp_path, overrides)
    github, _pkg = serve(tmp_path, stanza="newer7")
    assert headtracking_update.perform_update(
        opener=github, **overrides
    )["success"]
    assert installed_lib_text(user_dir) == f"synthetic library {NEW_VERSION}"

    result = headtracking_update.rollback_update(**overrides)

    assert result["success"], result
    assert result["status"] == "rolled_back"
    assert result["version"] == OLD_VERSION
    assert installed_lib_text(user_dir) == f"synthetic library {OLD_VERSION}"
    record = json.loads(
        (support / "headtracking-setup-state.json").read_text(encoding="utf-8")
    )
    assert record["version"] == OLD_VERSION
    # Ini defaults written along the way stay (additive by design).
    assert ini_value(user_dir, "Enable") == "1"
    assert ini_value(user_dir, "Gain") == "1.0"


def test_rollback_without_backup(tmp_path):
    _home, _user_dir, _support, overrides = make_home(tmp_path)
    result = headtracking_update.rollback_update(**overrides)
    assert result["success"] is False
    assert "no Head Tracking backup" in result["error"]


# ── Setup state writes are atomic ───────────────────────────────────


def test_setup_state_write_round_trips(tmp_path):
    support = tmp_path / "support"
    state = {"version": NEW_VERSION, "installed_at": "2026-12-16T00:00:00Z"}
    headtracking_setup._write_state(support, state)
    assert headtracking_setup._read_state(support) == state
    # The write goes through a temp file; none may be left behind.
    assert [p.name for p in support.iterdir()] == ["headtracking-setup-state.json"]


def test_setup_state_failed_write_keeps_previous_state(tmp_path, monkeypatch):
    support = tmp_path / "support"
    previous = {"version": OLD_VERSION}
    headtracking_setup._write_state(support, previous)

    def boom(*_args, **_kwargs):
        raise OSError("simulated crash during state write")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        headtracking_setup._write_state(support, {"version": NEW_VERSION})
    monkeypatch.undo()
    # Previous record intact and parseable; temp file cleaned up.
    assert headtracking_setup._read_state(support) == previous
    assert [p.name for p in support.iterdir()] == ["headtracking-setup-state.json"]
