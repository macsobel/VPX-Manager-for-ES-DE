"""Tests for the VPX Standalone tool
(backend/services/vpx_standalone_setup.py + vpx_standalone_update.py).

All fixtures are synthetic: a fake home tree, synthetic standalone
packages (a flat Linux tree with a ``VPinballX_BGFX`` marker binary;
a fake DMG extractor producing a synthetic .app), and a fake GitHub
opener serving canned releases / workflow runs / artifacts with
API-style sha256 digests, plus canned nightly.link downloads. No
live network calls, real binaries, or real VPX installs are used.

Real-world shapes baked into the fixtures (verified Dec 17, 2026
against vpinball/vpinball): release tags look like
``v10.9.0-7328-01908a0fb``; release assets and Actions artifacts
share the ``VPinballX-<tag>-<platform>-Release.<ext>`` naming; the
macOS app is ``VPinballX_BGFX.app`` and its Info.plist reports
only "10.9.0" (no build number); the Linux tarball is a flat tree
whose executable is ``VPinballX_BGFX``.
"""

import hashlib
import io
import json
import plistlib
import tarfile
import zipfile
from pathlib import Path

import pytest

from backend.services import (
    vpmu_setup,
    vpx_standalone_setup as setup,
    vpx_standalone_update as update,
)

BETA1_TAG = "v10.9.0-7267-6a54969e2"
BETA2_TAG = "v10.9.0-7328-01908a0fb"
STABLE108_TAG = "v10.8.0-2051-28dd6c3"
RUN_ID = 50062288609
RUN_SHA = "342985cfb96ab9ab3e4d446fdb1396146a6b91b5"
NIGHTLY_ARTIFACT = (
    "VPinballX-10.9.0-7363-342985cfb-linux-x64-Release.tar.gz"
)


# ── Fixtures / helpers ──────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _vpx_closed(monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)


def linux_overrides(tmp_path):
    support = tmp_path / "support"
    return {
        "home": tmp_path / "home",
        "os_name": "Linux",
        "machine": "x86_64",
        "support_dir": support,
        "install_root": tmp_path / "VPXStandalone",
        "configured_app_path": "",
    }


def macos_overrides(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir(parents=True, exist_ok=True)
    return {
        "home": tmp_path / "home",
        "os_name": "Darwin",
        "machine": "arm64",
        "support_dir": tmp_path / "support",
        "apps_dir": apps,
        "configured_app_path": str(apps / "VPinballX_BGFX.app"),
    }


def make_linux_tarball(tmp_path, marker, stanza="pkg"):
    """A synthetic flat standalone tree, tarred like the real one."""
    staging = tmp_path / stanza
    staging.mkdir(parents=True, exist_ok=True)
    binary = staging / "VPinballX_BGFX"
    binary.write_bytes(marker.encode())
    binary.chmod(0o755)
    (staging / "libbgfx.so").write_bytes(b"lib")
    (staging / "plugins").mkdir(exist_ok=True)
    (staging / "plugins" / "plugin.cfg").write_text("[configuration]\n")
    package = tmp_path / f"{stanza}.tar.gz"
    with tarfile.open(package, "w:gz") as tar:
        tar.add(staging, arcname=".")
    return package.read_bytes()


def _asset(name, tag, digest=None, size=0, base="releases"):
    asset = {
        "name": name,
        "browser_download_url": (
            f"https://github.com/vpinball/vpinball/{base}/download/{tag}/{name}"
        ),
        "size": size,
    }
    if digest is not None:
        asset["digest"] = f"sha256:{digest}"
    return asset


def make_release(tag, linux_bytes, prerelease, digest=None):
    bare = tag[1:]
    real_digest = digest or hashlib.sha256(linux_bytes).hexdigest()
    assets = [
        _asset(
            f"VPinballX-{bare}-linux-x64-Release.tar.gz",
            tag, digest=real_digest, size=len(linux_bytes),
        ),
        _asset(
            f"VPinballX-{bare}-macos-arm64-Release.dmg",
            tag, digest="a" * 64, size=1000,
        ),
        _asset(
            f"VPinballX-{bare}-macos-x64-Release.dmg",
            tag, digest="b" * 64, size=1000,
        ),
        _asset(
            f"VPinballX-{bare}-rpi-linux-aarch64-Release.tar.gz",
            tag, digest="c" * 64, size=1000,
        ),
    ]
    return {
        "tag_name": tag,
        "name": f"Visual Pinball X {tag}",
        "draft": False,
        "prerelease": prerelease,
        "html_url": f"https://github.com/vpinball/vpinball/releases/tag/{tag}",
        "published_at": "2026-12-12T00:00:00Z",
        "assets": assets,
    }


def make_runs(artifacts, run_id=RUN_ID, created="2026-12-17T13:19:00Z"):
    return {
        "workflow_runs": [
            {
                "id": run_id,
                "run_number": 6735,
                "head_sha": RUN_SHA,
                "conclusion": "success",
                "created_at": created,
                "html_url": (
                    f"https://github.com/vpinball/vpinball/actions/runs/{run_id}"
                ),
            }
        ]
    }


def make_artifacts(inner_bytes, expired=False):
    return {
        "artifacts": [
            {
                "name": NIGHTLY_ARTIFACT,
                "size_in_bytes": len(inner_bytes),
                "digest": "sha256:" + hashlib.sha256(inner_bytes).hexdigest(),
                "expired": expired,
                "expires_at": "2027-03-17T00:00:00Z",
            },
            {
                "name": "VPinballX-10.9.0-7363-342985cfb-macos-arm64-Release.dmg",
                "size_in_bytes": 1000,
                "digest": "sha256:" + "d" * 64,
                "expired": expired,
                "expires_at": "2027-03-17T00:00:00Z",
            },
        ]
    }


def zip_of(name, data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, data)
    return buf.getvalue()


class FakeGitHub:
    """An opener serving canned API + download responses."""

    def __init__(self, releases=(), runs=None, artifacts=None,
                 downloads=None, nightly=None, fail_nightly=False):
        self.releases = list(releases)
        self.runs = runs
        self.artifacts = artifacts
        self.downloads = downloads or {}
        self.nightly = nightly
        self.fail_nightly = fail_nightly

    def __call__(self, url, timeout):
        if url == update.RELEASES_API_URL:
            return json.dumps(self.releases).encode()
        if url == update.RUNS_API_URL:
            return json.dumps(self.runs or {"workflow_runs": []}).encode()
        if "/actions/runs/" in url and url.endswith("/artifacts?per_page=100"):
            return json.dumps(self.artifacts or {"artifacts": []}).encode()
        if url.startswith("https://nightly.link/"):
            if self.fail_nightly:
                raise OSError("nightly.link unavailable")
            return self.nightly
        if url in self.downloads:
            return self.downloads[url]
        raise AssertionError(f"unexpected fetch: {url}")


def beta_downloads(tmp_path, tag, marker, stanza):
    """(release dict, downloads map) for one beta release."""
    payload = make_linux_tarball(tmp_path, marker, stanza=stanza)
    release = make_release(tag, payload, prerelease=True)
    url = release["assets"][0]["browser_download_url"]
    return release, {url: payload}


# ── Versions ────────────────────────────────────────────────────────


def test_parse_tag_and_compare():
    assert setup.parse_tag(BETA2_TAG)["build"] == 7328
    assert setup.parse_tag(BETA2_TAG)["parts"] == (10, 9, 0)
    assert setup.parse_tag("10.9.0")["build"] is None
    assert setup.compare_versions(
        "v10.9.0-7363-342985cfb", BETA2_TAG
    ) == 1
    assert setup.compare_versions(BETA2_TAG, BETA1_TAG) == 1
    assert setup.compare_versions(BETA1_TAG, STABLE108_TAG) == 1
    assert setup.compare_versions(BETA2_TAG, BETA2_TAG) == 0
    parsed = setup.parse_tag_in_name(NIGHTLY_ARTIFACT)
    assert parsed["build"] == 7363 and parsed["sha"] == "342985cfb"
    assert setup.display_version(parsed) == "10.9.0 (build 7363)"


def test_asset_selection_matrix():
    assets = make_release(BETA2_TAG, b"x", prerelease=True)["assets"]
    pick = update.select_asset(assets, os_name="Darwin", machine="arm64")
    assert pick["name"].endswith("-macos-arm64-Release.dmg")
    pick = update.select_asset(assets, os_name="Darwin", machine="x86_64")
    assert pick["name"].endswith("-macos-x64-Release.dmg")
    pick = update.select_asset(assets, os_name="Linux", machine="x86_64")
    assert pick["name"].endswith("-linux-x64-Release.tar.gz")
    # No generic ARM Linux build exists (rpi/rk3588 are device builds).
    assert update.select_asset(assets, os_name="Linux", machine="aarch64") is None
    assert "Raspberry Pi" in update.unsupported_reason(
        os_name="Linux", machine="aarch64"
    )


# ── The 10.9 floor ──────────────────────────────────────────────────


def test_floor_excludes_108_releases(tmp_path):
    payload = make_linux_tarball(tmp_path, "beta2")
    opener = FakeGitHub(releases=[
        make_release(STABLE108_TAG, payload, prerelease=False),
        make_release(BETA2_TAG, payload, prerelease=True),
    ])
    stable, beta = update._fetch_releases(
        opener=opener, **linux_overrides(tmp_path)
    )
    assert stable is None  # 10.8 is never offered
    assert beta["tag"] == BETA2_TAG

    opener = FakeGitHub(releases=[
        make_release(STABLE108_TAG, payload, prerelease=False),
    ])
    stable, beta = update._fetch_releases(
        opener=opener, **linux_overrides(tmp_path)
    )
    assert stable is None and beta is None


def test_user_on_108_sees_update_to_109_beta(tmp_path):
    overrides = linux_overrides(tmp_path)
    root = Path(overrides["install_root"])
    root.mkdir(parents=True)
    binary = root / "VPinballX_BGFX"
    binary.write_bytes(b"old")
    binary.chmod(0o755)
    setup._write_state(overrides["support_dir"], {
        "version": "10.8.0", "version_parts": [10, 8, 0], "build": 2051,
        "tag": STABLE108_TAG, "source": "release", "track": "release",
        "channel": "stable", "install_path": str(root),
    })
    payload = make_linux_tarball(tmp_path, "beta2")
    opener = FakeGitHub(
        releases=[make_release(BETA2_TAG, payload, prerelease=True)],
        runs=make_runs(None),
        artifacts={"artifacts": []},
    )
    info = update.update_status(opener=opener, force=True, **overrides)
    assert info["state"] == "update_available"
    assert info["release"]["relation"] == "update_available"
    assert info["release"]["tag"] == BETA2_TAG


# ── Release track: install / status / per-track relations ───────────


def test_linux_release_install_and_per_track_status(tmp_path):
    overrides = linux_overrides(tmp_path)
    release, downloads = beta_downloads(tmp_path, BETA2_TAG, "beta2", "b2")
    nightly_inner = make_linux_tarball(tmp_path, "nightly", stanza="n1")
    opener = FakeGitHub(
        releases=[release],
        downloads=downloads,
        runs=make_runs(None),
        artifacts=make_artifacts(nightly_inner),
        nightly=zip_of(NIGHTLY_ARTIFACT, nightly_inner),
    )
    result = update.perform_install(
        track="release", opener=opener, **overrides
    )
    assert result["success"] and result["status"] == "installed"
    binary = Path(overrides["install_root"]) / "VPinballX_BGFX"
    assert binary.read_bytes() == b"beta2"

    info = update.update_status(opener=opener, force=True, **overrides)
    assert info["track"] == "release"
    assert info["installed_version"] == "10.9.0"
    assert info["release"]["relation"] == "up_to_date"
    # The nightly (build 7363) is newer than the installed release
    # (7328) — but the user is on the release track, so it is an
    # available switch, NOT an update nag.
    assert info["nightly"]["relation"] == "available"
    assert info["state"] == "up_to_date"
    # The per-track latest-known builds were mirrored into the record.
    record = setup._read_state(overrides["support_dir"])
    assert record["last_known"]["release"]["tag"] == BETA2_TAG
    assert record["last_known"]["nightly"]["run_id"] == RUN_ID


def test_checksum_failure_aborts(tmp_path):
    overrides = linux_overrides(tmp_path)
    payload = make_linux_tarball(tmp_path, "beta2")
    release = make_release(BETA2_TAG, payload, prerelease=True,
                           digest="0" * 64)
    url = release["assets"][0]["browser_download_url"]
    opener = FakeGitHub(releases=[release], downloads={url: payload})
    result = update.perform_install(
        track="release", opener=opener, **overrides
    )
    assert result["status"] == "checksum_failed"
    assert not Path(overrides["install_root"]).exists()
    assert setup._read_state(overrides["support_dir"]) == {}


def test_backup_before_update_and_rollback(tmp_path):
    overrides = linux_overrides(tmp_path)
    rel1, dl1 = beta_downloads(tmp_path, BETA1_TAG, "beta1", "b1")
    opener1 = FakeGitHub(releases=[rel1], downloads=dl1)
    assert update.perform_install(
        track="release", opener=opener1, **overrides
    )["success"]

    rel2, dl2 = beta_downloads(tmp_path, BETA2_TAG, "beta2", "b2")
    opener2 = FakeGitHub(releases=[rel2, rel1], downloads=dl2)
    result = update.perform_install(
        track="release", opener=opener2, **overrides
    )
    assert result["success"] and result["backup"]
    binary = Path(overrides["install_root"]) / "VPinballX_BGFX"
    assert binary.read_bytes() == b"beta2"
    backup = setup.latest_backup(overrides["support_dir"])
    assert (backup["path"] / "install" / "VPinballX_BGFX").read_bytes() == b"beta1"

    rolled = update.rollback_update(**overrides)
    assert rolled["success"] and rolled["version"] == "10.9.0"
    assert binary.read_bytes() == b"beta1"
    record = setup._read_state(overrides["support_dir"])
    assert record["build"] == 7267 and record["track"] == "release"


def test_vpx_running_defers(tmp_path, monkeypatch):
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    overrides = linux_overrides(tmp_path)
    release, downloads = beta_downloads(tmp_path, BETA2_TAG, "beta2", "b2")
    opener = FakeGitHub(releases=[release], downloads=downloads)
    result = update.perform_install(
        track="release", opener=opener, **overrides
    )
    assert result["status"] == "deferred"
    assert not Path(overrides["install_root"]).exists()


# ── macOS install (fake DMG seam) ───────────────────────────────────


def _fake_app_from_dmg(marker):
    def _fake(dmg_path, staging):
        app = Path(staging) / "VPinballX_BGFX.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        with open(app / "Contents" / "Info.plist", "wb") as fh:
            plistlib.dump(
                {
                    "CFBundleShortVersionString": "10.9.0",
                    "CFBundleExecutable": "VPinballX_BGFX",
                },
                fh,
            )
        (app / "Contents" / "MacOS" / "VPinballX_BGFX").write_bytes(
            marker.encode()
        )
        return app

    return _fake


def test_macos_install_records_build_from_tag(tmp_path, monkeypatch):
    overrides = macos_overrides(tmp_path)
    monkeypatch.setattr(
        setup, "_app_from_dmg", _fake_app_from_dmg("mac-beta2")
    )
    dmg_bytes = b"fake dmg"
    release = make_release(BETA2_TAG, dmg_bytes, prerelease=True,
                           digest="a" * 64)
    # The macOS asset is the one this host downloads.
    dmg_asset = release["assets"][1]
    dmg_asset["digest"] = "sha256:" + hashlib.sha256(dmg_bytes).hexdigest()
    dmg_asset["size"] = len(dmg_bytes)
    opener = FakeGitHub(
        releases=[release],
        downloads={dmg_asset["browser_download_url"]: dmg_bytes},
    )
    result = update.perform_install(
        track="release", channel="beta", opener=opener, **overrides
    )
    assert result["success"], result
    app = Path(overrides["apps_dir"]) / "VPinballX_BGFX.app"
    assert (app / "Contents" / "MacOS" / "VPinballX_BGFX").read_bytes() == b"mac-beta2"
    detected = setup.detect_install(**overrides)
    assert detected["managed"] is True
    # The plist alone says only "10.9.0"; the record knows the build.
    assert detected["plist_version"] == "10.9.0"
    assert detected["version"] == "10.9.0 (build 7328)"


def test_linux_tarball_rejected_on_macos(tmp_path):
    overrides = macos_overrides(tmp_path)
    payload = make_linux_tarball(tmp_path, "linux-build")
    tarball = tmp_path / "VPinballX-10.9.0-7328-01908a0fb-linux-x64-Release.tar.gz"
    tarball.write_bytes(payload)
    result = setup.install_artifact(tarball, {"source": "user"}, **overrides)
    assert not result["success"]
    assert "Linux build" in result["error"]


# ── Nightly track ───────────────────────────────────────────────────


def _nightly_opener(tmp_path, fail=False):
    inner = make_linux_tarball(tmp_path, "nightly", stanza="n1")
    return FakeGitHub(
        runs=make_runs(None),
        artifacts=make_artifacts(inner),
        nightly=zip_of(NIGHTLY_ARTIFACT, inner),
        fail_nightly=fail,
    )


def test_nightly_install_via_nightly_link(tmp_path):
    overrides = linux_overrides(tmp_path)
    opener = _nightly_opener(tmp_path)
    result = update.perform_install(
        track="nightly", opener=opener, **overrides
    )
    assert result["success"], result
    binary = Path(overrides["install_root"]) / "VPinballX_BGFX"
    assert binary.read_bytes() == b"nightly"
    record = setup._read_state(overrides["support_dir"])
    assert record["track"] == "nightly"
    assert record["run_id"] == RUN_ID
    assert record["build"] == 7363

    info = update.update_status(opener=opener, force=True, **overrides)
    assert info["nightly"]["relation"] == "up_to_date"
    # Release track offers a switch, never a nag, while on nightly.
    assert info["state"] == "up_to_date"


def test_nightly_link_failure_surfaces_plainly(tmp_path):
    overrides = linux_overrides(tmp_path)
    opener = _nightly_opener(tmp_path, fail=True)
    result = update.perform_install(
        track="nightly", opener=opener, **overrides
    )
    assert result["status"] == "actions_download_failed"
    assert "nightly.link" in result["error"]
    assert "drop the zip" in result["error"]
    assert not Path(overrides["install_root"]).exists()


def test_expired_artifacts_fall_through_to_older_run(tmp_path):
    inner = make_linux_tarball(tmp_path, "nightly")
    runs = {
        "workflow_runs": [
            {"id": RUN_ID + 1, "run_number": 6736, "head_sha": RUN_SHA,
             "conclusion": "success", "created_at": "2026-12-17T15:00:00Z",
             "html_url": "https://github.com/x"},
            {"id": RUN_ID, "run_number": 6735, "head_sha": RUN_SHA,
             "conclusion": "success", "created_at": "2026-12-17T13:19:00Z",
             "html_url": "https://github.com/x"},
        ]
    }

    class Opener:
        def __call__(self, url, timeout):
            if url == update.RUNS_API_URL:
                return json.dumps(runs).encode()
            if f"/actions/runs/{RUN_ID + 1}/" in url:
                return json.dumps(make_artifacts(inner, expired=True)).encode()
            if f"/actions/runs/{RUN_ID}/" in url:
                return json.dumps(make_artifacts(inner)).encode()
            raise AssertionError(url)

    summary = update._fetch_actions_latest(
        opener=Opener(), **linux_overrides(tmp_path)
    )
    assert summary["run_id"] == RUN_ID


# ── Drop-in ─────────────────────────────────────────────────────────


def test_dropin_actions_zip_installs_as_nightly(tmp_path):
    overrides = linux_overrides(tmp_path)
    inner = make_linux_tarball(tmp_path, "dropped")
    dropped = tmp_path / (NIGHTLY_ARTIFACT + ".zip")
    dropped.write_bytes(zip_of(NIGHTLY_ARTIFACT, inner))
    result = update.install_supplied(
        dropped,
        claimed={
            "run_id": RUN_ID,
            "head_sha": RUN_SHA,
            "run_date": "2026-12-17T13:19:00Z",
        },
        **overrides,
    )
    assert result["success"], result
    assert result["identified"] == "10.9.0 (build 7363)"
    record = setup._read_state(overrides["support_dir"])
    assert record["track"] == "nightly" and record["run_id"] == RUN_ID
    binary = Path(overrides["install_root"]) / "VPinballX_BGFX"
    assert binary.read_bytes() == b"dropped"


def test_dropin_wrong_platform_rejected(tmp_path):
    overrides = linux_overrides(tmp_path)
    dropped = tmp_path / "VPinballX-10.9.0-7363-342985cfb-macos-arm64-Release.dmg.zip"
    dropped.write_bytes(
        zip_of(
            "VPinballX-10.9.0-7363-342985cfb-macos-arm64-Release.dmg",
            b"fake dmg",
        )
    )
    result = update.install_supplied(dropped, claimed={}, **overrides)
    assert not result["success"]
    assert not Path(overrides["install_root"]).exists()


def test_dropin_garbage_rejected(tmp_path):
    overrides = linux_overrides(tmp_path)
    junk = tmp_path / "random.zip"
    junk.write_bytes(zip_of("hello.txt", b"hi"))
    result = update.install_supplied(junk, claimed={}, **overrides)
    assert not result["success"]
    assert "does not contain a VPX standalone build" in result["error"]


# ── Remove ──────────────────────────────────────────────────────────


def test_remove_keeps_user_data(tmp_path):
    overrides = linux_overrides(tmp_path)
    release, downloads = beta_downloads(tmp_path, BETA2_TAG, "beta2", "b2")
    opener = FakeGitHub(releases=[release], downloads=downloads)
    assert update.perform_install(
        track="release", opener=opener, **overrides
    )["success"]

    home = Path(overrides["home"])
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    ini = user_dir / "VPinballX.ini"
    ini.write_text("[Player]\n", encoding="utf-8")
    tables = home / "ROMs" / "vpinball"
    tables.mkdir(parents=True)
    table = tables / "Some Table.vpx"
    table.write_bytes(b"table")

    result = setup.remove_install(**overrides)
    assert result["success"], result
    assert not Path(overrides["install_root"]).exists()
    assert ini.read_text(encoding="utf-8") == "[Player]\n"
    assert table.read_bytes() == b"table"
    assert setup._read_state(overrides["support_dir"]) == {}


def test_remove_refuses_unmanaged_install(tmp_path):
    overrides = linux_overrides(tmp_path)
    root = Path(overrides["install_root"])
    root.mkdir(parents=True)
    binary = root / "VPinballX_BGFX"
    binary.write_bytes(b"theirs")
    binary.chmod(0o755)
    result = setup.remove_install(**overrides)
    assert not result["success"]
    assert "not installed by VPX Manager" in result["error"]
    assert binary.read_bytes() == b"theirs"
