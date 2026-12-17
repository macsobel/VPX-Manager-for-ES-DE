"""Tests for the Serum conversion service (backend/services/serum_service.py).

The native helper is never really downloaded or run against libserum
here: downloads go through the opener seam with in-memory payloads,
and conversions run a tiny stand-in shell script placed where the
downloaded helper would live.
"""

import hashlib
import os
import stat
from pathlib import Path

import pytest

from backend.services import serum_service


@pytest.fixture
def support(tmp_path):
    return tmp_path / "support"


# ── Platform assets ─────────────────────────────────────────────────


def test_platform_asset_names():
    assert serum_service.platform_asset_name("Darwin", "arm64") == (
        "serum-concentrate-macos-arm64"
    )
    assert serum_service.platform_asset_name("Darwin", "x86_64") == (
        "serum-concentrate-macos-x64"
    )
    assert serum_service.platform_asset_name("Linux", "x86_64") == (
        "serum-concentrate-linux-x64"
    )
    assert serum_service.platform_asset_name("Linux", "aarch64") is None
    assert serum_service.platform_asset_name("Windows", "AMD64") is None


# ── Helper status / download ────────────────────────────────────────


def _fake_helper_bytes():
    return b"\x7fELF-fake-serum-concentrate"


def _opener_for(asset_bytes, sums_text=None, fail=False):
    asset = serum_service.platform_asset_name()
    if sums_text is None:
        digest = hashlib.sha256(asset_bytes).hexdigest()
        sums_text = f"{digest}  {asset}\n"

    def opener(url, timeout):
        if fail:
            raise OSError("network is down")
        if url.endswith("/" + serum_service.SUMS_NAME):
            return sums_text.encode()
        if url.endswith("/" + asset):
            return asset_bytes
        raise AssertionError(f"unexpected URL: {url}")

    return opener


def test_helper_status_missing(support):
    status = serum_service.helper_status(support)
    assert status["platform_supported"] is True
    assert status["installed"] is False
    assert status["path"]


def test_ensure_helper_downloads_and_verifies(support):
    payload = _fake_helper_bytes()
    ok, error = serum_service.ensure_helper(support, opener=_opener_for(payload))
    assert ok, error
    dest = serum_service.helper_path(support)
    assert dest.read_bytes() == payload
    assert os.access(dest, os.X_OK)
    status = serum_service.helper_status(support)
    assert status["installed"] is True
    assert status["release"] == serum_service.HELPER_RELEASE_TAG


def test_ensure_helper_rejects_bad_checksum(support):
    payload = _fake_helper_bytes()
    bad_sums = f"{'0' * 64}  {serum_service.platform_asset_name()}\n"
    ok, error = serum_service.ensure_helper(
        support, opener=_opener_for(payload, sums_text=bad_sums)
    )
    assert ok is False
    assert "checksum" in error.lower()
    assert not serum_service.helper_path(support).exists()


def test_ensure_helper_download_failure_message(support):
    ok, error = serum_service.ensure_helper(
        support, opener=_opener_for(b"", fail=True)
    )
    assert ok is False
    assert "not downloaded yet" in error


def test_ensure_helper_unsupported_platform(support):
    ok, error = serum_service.ensure_helper(
        support, opener=_opener_for(b""), os_name="Linux", machine="aarch64"
    )
    assert ok is False
    assert "not available on this system" in error


# ── Conversion with a stand-in helper ───────────────────────────────


def _install_fake_helper(support, script):
    dest = serum_service.helper_path(support)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(script)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR)
    return dest


def test_convert_crz_with_fake_helper(support, tmp_path):
    _install_fake_helper(support, "#!/bin/sh\ncp \"$1\" \"$2\"\n")
    crz = tmp_path / "mm_109c.cRZ"
    crz.write_bytes(b"fake serum data")
    out = tmp_path / "mm_109c.cROMc"

    ok, error = serum_service.convert_crz(crz, out, support_dir=support)
    assert ok, error
    assert out.read_bytes() == b"fake serum data"


def test_convert_crz_helper_failure_reason(support, tmp_path):
    _install_fake_helper(
        support, "#!/bin/sh\necho 'Failed to load the colorization' >&2\nexit 3\n"
    )
    crz = tmp_path / "bad_10.cRZ"
    crz.write_bytes(b"junk")
    ok, error = serum_service.convert_crz(
        crz, tmp_path / "bad_10.cROMc", support_dir=support
    )
    assert ok is False
    assert "Failed to load" in error


def test_convert_crz_missing_source(support, tmp_path):
    ok, error = serum_service.convert_crz(
        tmp_path / "nope.cRZ", tmp_path / "nope.cROMc", support_dir=support
    )
    assert ok is False
    assert "no longer exists" in error


def test_convert_crz_helper_not_downloaded(support, tmp_path):
    """No helper on disk + a failing download = the clean missing state."""
    crz = tmp_path / "mm_109c.cRZ"
    crz.write_bytes(b"fake serum data")
    ok, error = serum_service.convert_crz(
        crz,
        tmp_path / "mm_109c.cROMc",
        support_dir=support,
        opener=_opener_for(b"", fail=True),
    )
    assert ok is False
    assert "not downloaded yet" in error
