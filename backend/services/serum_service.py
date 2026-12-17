"""Serum .cRZ conversion service (DMD Colorization Converter).

VPX 10.9's Serum plugin (libserum 3.x) loads only ``.cROMc``
"concentrate" files; the older ``.cRZ`` colorizations are no longer
read at all. The last libserum release line that still reads ``.cRZ``
is PPUC/libserum v2.8.2, and the concentrate files it writes (format
version 9) are exactly what libserum 3.x accepts — see
``SERUM_CONCENTRATE_VERSION_STABLE`` in libserum 3.0.0's
``serum-version.h``.

Conversion is done by a tiny native helper, ``serum-concentrate``
(source: ``backend/services/serum/serum_concentrate.cpp``, built
against libserum v2.8.2, GPL — see ``backend/services/serum/NOTICE.md``).
The helper is not bundled with the app; it is downloaded on first use
from this project's own GitHub release (tag ``serum-concentrate-v1``),
verified against the release's ``SHA256SUMS.txt``, and kept in the
plugin's data folder inside the app support directory — the same
download pattern the VPMU and set-database updaters use (https only,
host-pinned, size-capped, SHA-256 verified).

Nothing in this module raises into callers for expected failure
modes: conversions return ``(success, error_message)`` with plain,
one-line reasons.
"""

import hashlib
import json
import logging
import os
import platform
import stat
import subprocess
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "HELPER_RELEASE_TAG",
    "convert_crz",
    "ensure_helper",
    "helper_status",
    "platform_asset_name",
]

# ── Published locations ─────────────────────────────────────────────

GITHUB_HOST = "github.com"
HELPER_RELEASE_TAG = "serum-concentrate-v1"
HELPER_BASE_URL = (
    f"https://github.com/macsobel/VPX-Manager-for-ES-DE/releases/download/"
    f"{HELPER_RELEASE_TAG}"
)
SUMS_NAME = "SHA256SUMS.txt"

# Hosts a release-asset download may legitimately end up on after
# GitHub's redirect (the asset URL itself is on github.com).
_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "media.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

FETCH_TIMEOUT = 15  # seconds, checksums fetch
DOWNLOAD_TIMEOUT = 60  # seconds per read on the helper download
MAX_SUMS_BYTES = 64 * 1024
MAX_HELPER_BYTES = 32 * 1024 * 1024
CONVERT_TIMEOUT = 600  # seconds, one .cRZ conversion

_STATE_NAME = "serum_helper.json"


def _norm_os(os_name):
    name = (os_name or platform.system() or "").strip()
    if name == "Darwin":
        return "Darwin"
    if name == "Linux":
        return "Linux"
    return name


def platform_asset_name(os_name=None, machine=None):
    """Release asset name for this platform, or None when unsupported.

    Assets are published for macOS (arm64 + x64) and Linux x64 — the
    platforms the manager's tools support.
    """
    os_name = _norm_os(os_name)
    machine = (machine or platform.machine() or "").lower()
    if os_name == "Darwin":
        if machine in ("arm64", "aarch64"):
            return "serum-concentrate-macos-arm64"
        if machine in ("x86_64", "amd64"):
            return "serum-concentrate-macos-x64"
        return None
    if os_name == "Linux":
        if machine in ("x86_64", "amd64"):
            return "serum-concentrate-linux-x64"
        return None
    return None


# ── Locations / state ───────────────────────────────────────────────


def _support_dir(support_dir=None):
    if support_dir:
        return Path(support_dir)
    from backend.core.config import config

    return Path(config.support_dir)


def helper_dir(support_dir=None):
    """The plugin data folder the downloaded helper lives in."""
    return _support_dir(support_dir) / "plugins" / "pac2vni" / "serum"


def helper_path(support_dir=None, os_name=None, machine=None):
    """Path of the downloaded helper binary, or None if unsupported."""
    asset = platform_asset_name(os_name, machine)
    if asset is None:
        return None
    return helper_dir(support_dir) / asset


def _state_path(support_dir=None):
    return helper_dir(support_dir) / _STATE_NAME


def _read_state(support_dir=None):
    try:
        data = json.loads(_state_path(support_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support_dir, state):
    directory = helper_dir(support_dir)
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(directory), prefix=".serum_helper.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp_name, _state_path(support_dir))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def helper_status(support_dir=None, os_name=None, machine=None):
    """Whether the Serum helper is ready, downloadable, or unavailable."""
    asset = platform_asset_name(os_name, machine)
    path = helper_path(support_dir, os_name, machine)
    installed = bool(path and path.is_file() and os.access(path, os.X_OK))
    state = _read_state(support_dir) if installed else {}
    return {
        "platform_supported": asset is not None,
        "asset": asset,
        "installed": installed,
        "path": str(path) if path else None,
        "release": state.get("release") if installed else None,
    }


# ── Download (host-pinned, SHA-256 verified) ────────────────────────


def _validate_host(url, hosts):
    parts = urllib.parse.urlparse(str(url))
    if parts.scheme != "https" or parts.hostname not in hosts:
        raise ValueError(f"refusing to fetch unexpected URL: {url!r}")
    return str(url)


def _fetch(url, cap, opener=None, timeout=FETCH_TIMEOUT):
    """Fetch ``url`` returning at most ``cap`` bytes (else raise).

    Same opener seam as the other updaters: a callable
    ``opener(url, timeout)`` returning bytes or a file-like object.
    """
    _validate_host(url, {GITHUB_HOST})
    if opener is not None:
        result = opener(url, timeout)
        if hasattr(result, "read"):
            geturl = getattr(result, "geturl", None)
            if callable(geturl):
                _validate_host(geturl(), _DOWNLOAD_HOSTS)
            data = result.read(cap + 1)
        else:
            data = result
    else:
        request = urllib.request.Request(
            url, headers={"User-Agent": "VPX-Manager Serum converter"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            _validate_host(response.geturl(), _DOWNLOAD_HOSTS)
            data = response.read(cap + 1)
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError(f"fetch of {url} did not return bytes")
    data = bytes(data)
    if len(data) > cap:
        raise ValueError(f"fetch of {url} exceeds {cap} byte cap")
    return data


def _download_to_file(url, dest, cap, opener=None):
    """Stream ``url`` to ``dest`` (at most ``cap`` bytes); returns size."""
    _validate_host(url, {GITHUB_HOST})
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    if opener is not None:
        result = opener(url, DOWNLOAD_TIMEOUT)
        if hasattr(result, "read"):
            chunks = []
            while True:
                chunk = result.read(256 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            data = b"".join(chunks)
        else:
            data = result
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError(f"download of {url} did not return bytes")
        data = bytes(data)
        if len(data) > cap:
            raise ValueError(f"download of {url} exceeds {cap} byte cap")
        dest.write_bytes(data)
        return len(data)

    request = urllib.request.Request(
        url, headers={"User-Agent": "VPX-Manager Serum converter"}
    )
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
        _validate_host(response.geturl(), _DOWNLOAD_HOSTS)
        with open(dest, "wb") as fh:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > cap:
                    raise ValueError(f"download of {url} exceeds {cap} byte cap")
                fh.write(chunk)
    return downloaded


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_sha256sums(text):
    """Parse ``SHA256SUMS.txt`` content into {filename: hex digest}."""
    result = {}
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts
        digest = digest.strip().lower()
        name = name.strip().lstrip("*").strip()
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) and name:
            result[name] = digest
    return result


def ensure_helper(support_dir=None, opener=None, os_name=None, machine=None):
    """Make sure the helper binary is downloaded and verified.

    Returns ``(ok, error_message)``. Downloads from the project's
    GitHub release on first use and verifies the SHA-256 against the
    release's SHA256SUMS.txt before marking the binary executable.
    """
    asset = platform_asset_name(os_name, machine)
    if asset is None:
        return False, "Serum conversion is not available on this system yet."
    dest = helper_path(support_dir, os_name, machine)
    if dest.is_file() and os.access(dest, os.X_OK):
        return True, ""

    tmp = None
    try:
        sums_raw = _fetch(f"{HELPER_BASE_URL}/{SUMS_NAME}", MAX_SUMS_BYTES, opener)
        sums = _parse_sha256sums(sums_raw.decode("utf-8", "replace"))
        expected = sums.get(asset)
        if not expected:
            return False, "The Serum converter download is missing its checksum."
        helper_dir(support_dir).mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(helper_dir(support_dir)), prefix=".serum-dl.", suffix=".tmp"
        )
        os.close(fd)
        tmp = Path(tmp_name)
        _download_to_file(f"{HELPER_BASE_URL}/{asset}", tmp, MAX_HELPER_BYTES, opener)
        actual = _sha256_file(tmp)
        if actual != expected:
            return False, "The Serum converter download failed its checksum check."
        os.replace(tmp, dest)
        tmp = None
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        try:
            _write_state(
                support_dir,
                {
                    "release": HELPER_RELEASE_TAG,
                    "asset": asset,
                    "sha256": actual,
                    "downloaded_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception as e:
            logger.warning(f"Serum helper: could not record state: {e}")
        logger.info(f"Serum helper: downloaded {asset} from {HELPER_RELEASE_TAG}")
        return True, ""
    except Exception as e:
        logger.warning(f"Serum helper download failed: {e}")
        return (
            False,
            "The Serum converter is not downloaded yet and the download "
            "failed. Check your connection and try again.",
        )
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


# ── Conversion ──────────────────────────────────────────────────────


def _run_helper(helper: Path, crz_path: Path, out_path: Path) -> tuple:
    """Run serum-concentrate once. Returns (success, error_message)."""
    try:
        proc = subprocess.run(
            [str(helper), str(crz_path), str(out_path)],
            capture_output=True,
            text=True,
            timeout=CONVERT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False, "Serum conversion timed out."
    except Exception as e:
        return False, f"Could not run the Serum converter: {e}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        lines = [ln for ln in detail.splitlines() if ln.strip()]
        msg = lines[-1] if lines else f"Serum converter exited with code {proc.returncode}."
        return False, msg
    if not out_path.is_file() or out_path.stat().st_size == 0:
        return False, "The Serum converter did not produce a .cROMc file."
    return True, ""


def convert_crz(crz_path, out_path, support_dir=None, opener=None) -> tuple:
    """Convert one .cRZ file to ``out_path`` (.cROMc).

    Downloads the helper on first use. Returns (success, error).
    """
    crz_path = Path(crz_path)
    out_path = Path(out_path)
    if not crz_path.is_file():
        return False, "Source .cRZ file no longer exists."
    ok, error = ensure_helper(support_dir, opener=opener)
    if not ok:
        return False, error
    helper = helper_path(support_dir)
    return _run_helper(helper, crz_path, out_path)
