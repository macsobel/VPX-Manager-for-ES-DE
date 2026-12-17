"""VPX Standalone release + nightly check and one-click
download/install, on top of :mod:`backend.services.vpx_standalone_setup`.

The tool tracks two **tracks** separately (Aaron, Dec 17, 2026):

- **Release** — the newest stable and newest beta (prerelease)
  GitHub releases of vpinball/vpinball, but only 10.9 and newer
  are ever offered ("10.8 stable is ancient. 10.9 beta should be
  the floor."). Downloads are verified against the SHA-256 digest
  the GitHub API publishes for the asset (verified present for
  vpinball releases) plus the exact byte size.
- **Nightly** — the newest successful run of the project's
  ``vpinball`` workflow on ``master`` whose artifacts have not
  expired. The workflow uploads its standalone files unarchived,
  so each artifact is named exactly like a release asset
  (``VPinballX-<version>-<build>-<sha>-macos-arm64-Release.dmg``)
  and carries the same parseable version tag. GitHub requires a
  signed-in account to download artifacts, so the one-click path
  goes through the nightly.link service (a public service that
  serves artifact downloads without a login); when that fails,
  the user can download the artifact from the run page on GitHub
  and drop the zip into the tool instead
  (:func:`install_supplied`) — both routes feed the same
  verified install path in the setup service.

Update detection is **per-track**: a user on the release track
is compared only against the latest release, never nagged about
a newer nightly, and vice versa. Installing from the other
track is a switch — same backup-before-replace + rollback
flow — and the install record then names the other track as
active. The per-track latest-known builds are mirrored into
the install record (``last_known``) on every successful check.

Checks happen on Tools-page visit only, cached for
:data:`CHECK_INTERVAL_SECONDS`, silent on failure. Nothing is
ever downloaded until the user presses a button. Installs never
replace files while VPX is running.

Pure stdlib. Public functions take the setup service's overrides
plus an ``opener`` test seam: a callable ``opener(url, timeout)``
returning response bytes (or a file-like object with ``read()``).
"""

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from backend.services import vpmu_setup, vpx_standalone_setup as setup
from backend.services.task_registry import task_registry

logger = logging.getLogger(__name__)

__all__ = [
    "RELEASES_API_URL",
    "RELEASES_PAGE_URL",
    "ACTIONS_PAGE_URL",
    "WORKFLOW_FILE",
    "WORKFLOW_BRANCH",
    "CHECK_INTERVAL_SECONDS",
    "STATE_FILENAME",
    "TASK_ID",
    "select_asset",
    "asset_digest",
    "check_latest",
    "update_status",
    "perform_install",
    "start_install",
    "install_supplied",
    "rollback_update",
    "nightly_artifact_url",
]

# ── Published locations ─────────────────────────────────────────────

GITHUB_API_HOST = "api.github.com"
GITHUB_HOST = "github.com"
NIGHTLY_HOST = "nightly.link"
_API_BASE = f"https://{GITHUB_API_HOST}/repos/vpinball/vpinball"
_REPO_PAGE = "https://github.com/vpinball/vpinball"

RELEASES_API_URL = _API_BASE + "/releases?per_page=10"
RELEASES_PAGE_URL = _REPO_PAGE + "/releases"
ACTIONS_PAGE_URL = _REPO_PAGE + "/actions"

WORKFLOW_FILE = "vpinball.yml"
WORKFLOW_NAME = "vpinball"
WORKFLOW_BRANCH = "master"
RUNS_API_URL = (
    _API_BASE + f"/actions/workflows/{WORKFLOW_FILE}/runs"
    f"?branch={WORKFLOW_BRANCH}&status=success&per_page=10"
)
ARTIFACTS_API_URL = _API_BASE + "/actions/runs/{run_id}/artifacts?per_page=100"
RUN_PAGE_URL = _REPO_PAGE + "/actions/runs/{run_id}"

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

# The nightly link service serves the file itself or redirects
# to GitHub's storage hosts; anything else is refused. (The
# payload is still verified against the artifacts API's size +
# digest and layout-checked before install — the transport is
# never trusted alone.)
_NIGHTLY_HOSTS = _DOWNLOAD_HOSTS | {NIGHTLY_HOST}

# ── Limits / cadence ────────────────────────────────────────────────

CHECK_INTERVAL_SECONDS = 4 * 3600
FETCH_TIMEOUT = 10  # seconds, API
DOWNLOAD_TIMEOUT = 60  # seconds per read on a package download
MAX_API_BYTES = 4 * 1024 * 1024
MAX_PACKAGE_BYTES = 512 * 1024 * 1024

STATE_FILENAME = "vpx_standalone_update.json"
DOWNLOAD_DIR_NAME = "vpx-standalone-downloads"

_DISABLE_ENV = "VPX_MANAGER_DISABLE_VPX_STANDALONE_UPDATES"

TASK_ID = "vpx-standalone-update"

_HEX_DIGITS = frozenset("0123456789abcdef")


# ── Platform asset selection ────────────────────────────────────────


def _asset_suffix(os_name=None, machine=None):
    """The release/artifact filename suffix for this host, or None.

    Release assets and Actions artifacts share one naming scheme.
    There is no generic Linux ARM build — the aarch64 assets are
    Raspberry Pi / RK3588 device builds — so ARM Linux maps to
    None (the drawer explains).
    """
    import platform as _platform

    os_name = vpmu_setup._norm_os(os_name)
    machine = (machine or _platform.machine() or "").lower()
    arm = machine in ("arm64", "aarch64")
    if os_name == "Darwin":
        return "-macos-arm64-Release.dmg" if arm else "-macos-x64-Release.dmg"
    if os_name == "Linux":
        return None if arm else "-linux-x64-Release.tar.gz"
    return None


def _safe_asset_name(name):
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    return Path(name).name == name


def select_asset(assets, os_name=None, machine=None):
    """Pick this platform's asset/artifact dict from a list, or None."""
    suffix = _asset_suffix(os_name, machine)
    if not suffix or not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name") or ""
        if _safe_asset_name(name) and name.endswith(suffix):
            return asset
    return None


def asset_digest(asset):
    """The asset's published SHA-256 (GitHub API ``digest`` field,
    ``"sha256:<hex>"``), or None when absent/malformed."""
    if not isinstance(asset, dict):
        return None
    digest = asset.get("digest")
    if not isinstance(digest, str):
        return None
    digest = digest.strip().lower()
    if digest.startswith("sha256:"):
        digest = digest[len("sha256:"):]
    if len(digest) == 64 and all(c in _HEX_DIGITS for c in digest):
        return digest
    return None


def unsupported_reason(os_name=None, machine=None):
    """Why automatic install is unavailable on this platform."""
    import platform as _platform

    os_name = vpmu_setup._norm_os(os_name)
    machine = (machine or _platform.machine() or "").lower()
    if os_name == "Linux" and machine in ("arm64", "aarch64"):
        return (
            "The VPX project publishes Linux ARM builds only for "
            "Raspberry Pi and RK3588 devices, so there is no build "
            "VPX Manager can install on this system."
        )
    return (
        "VPX Manager installs VPX Standalone on macOS and Linux; "
        "use the official releases page for this system."
    )


# ── Update state file ───────────────────────────────────────────────


def _support_dir(overrides):
    return setup._support_dir(overrides)


def _state_path(support):
    return Path(support) / STATE_FILENAME


def _read_state(support):
    try:
        data = json.loads(_state_path(support).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support, state):
    support = Path(support)
    support.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support), prefix=".vpx_standalone_update.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp_name, _state_path(support))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _record_state(support, state):
    """Best-effort state write: a state failure never fails a check."""
    try:
        _write_state(support, state)
    except Exception as e:
        logger.warning(f"vpx standalone update: could not write state: {e}")


def _headline_release(stable, beta):
    """The release track's headline: newest of stable/beta, with a
    stable winning an exact version tie."""
    available = [s for s in (stable, beta) if s]
    if not available:
        return None
    return max(
        available,
        key=lambda s: (
            _summary_key(s) or (),
            1 if s["channel"] == "stable" else 0,
        ),
    )


def _mirror_last_known(support, stable, beta, nightly):
    """Mirror the per-track latest-known builds into the install
    record (best effort; re-reads immediately before writing so a
    concurrent install's record is not clobbered with stale data).
    """
    try:
        record = setup._read_state(support)
        if not record.get("install_path") and not record.get("app_path"):
            return  # No install record to mirror into yet.
        headline = _headline_release(stable, beta)
        record["last_known"] = {
            "release": (
                {
                    "tag": headline["tag"],
                    "version": headline["version"],
                    "build": headline["build"],
                    "channel": headline["channel"],
                }
                if headline
                else None
            ),
            "nightly": (
                {
                    "run_id": nightly["run_id"],
                    "head_sha": nightly["head_sha"],
                    "run_date": nightly["created_at"],
                    "version": nightly["version"],
                    "build": nightly["build"],
                }
                if nightly
                else None
            ),
        }
        setup._write_state(support, record)
    except Exception as e:
        logger.warning(f"vpx standalone: last_known mirror failed: {e}")


def active_track(record, detected_exists):
    """Which track the installed build belongs to.

    ``"release"`` / ``"nightly"`` / None (nothing installed, or a
    user-supplied build whose track is unknown). New records
    carry ``track`` directly; older provenance (``source``) maps
    onto it.
    """
    if not detected_exists:
        return None
    record = record or {}
    if record.get("track") in ("release", "nightly"):
        return record["track"]
    return {"release": "release", "actions": "nightly"}.get(
        record.get("source")
    )


def _track_for(detected, release_summaries=(), release_builds=None):
    """Resolve the active track for a detected install.

    The install record wins when it names a track. Otherwise the
    probed binary build decides (adopted installs have no
    record): a build matching a known release is a release-track
    install (7267 is Beta 1, 7328 is Beta 2), and any other
    known build is a nightly — release builds are exactly the
    ones that got tagged. ``release_summaries`` are the headline
    stable/beta summaries; ``release_builds`` is the full
    build -> {"tag", "channel"} map of every fetched release at
    or above the floor. Returns ``(track, matched_or_None)``
    where matched carries at least the release ``tag``.
    """
    track = active_track(detected.get("record"), detected.get("exists"))
    if track:
        return track, None
    probed = detected.get("probed")
    if not detected.get("exists") or not probed or not probed.get("build"):
        return None, None
    for summary in release_summaries:
        if summary and summary.get("build") == probed["build"]:
            return "release", summary
    builds = release_builds or {}
    # Keys are ints fresh from the fetch, strings after a JSON
    # round-trip through the cached check state.
    known = builds.get(probed["build"]) or builds.get(str(probed["build"]))
    if known:
        return "release", known
    return "nightly", None


# ── Fetching ────────────────────────────────────────────────────────


def _validate_host(url, hosts):
    parts = urllib.parse.urlparse(str(url))
    if parts.scheme != "https" or parts.hostname not in hosts:
        raise ValueError(f"refusing to fetch unexpected URL: {url!r}")
    return str(url)


def _fetch(url, cap, opener=None, timeout=FETCH_TIMEOUT):
    """Fetch ``url`` returning at most ``cap`` bytes (else raise).

    Same opener seam as the sibling updaters: a callable
    ``opener(url, timeout)`` returning bytes or a file-like object.
    Without an opener, urllib is used and the final URL after
    redirects is re-validated before reading.
    """
    _validate_host(url, {GITHUB_API_HOST, GITHUB_HOST})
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
            url,
            headers={
                "User-Agent": "VPX-Manager VPX Standalone update check",
                "Accept": "application/vnd.github+json",
            },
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


def _download_to_file(url, dest, cap, opener=None, progress=None,
                      hosts=_DOWNLOAD_HOSTS, first_hosts=None):
    """Stream ``url`` to ``dest`` (at most ``cap`` bytes).

    Returns the byte count. ``progress(downloaded, total_or_0)``
    is called as data arrives when given. With an opener, the
    whole payload comes back at once (the test seam).
    """
    _validate_host(url, first_hosts or hosts)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    if opener is not None:
        result = opener(url, DOWNLOAD_TIMEOUT)
        if hasattr(result, "read"):
            geturl = getattr(result, "geturl", None)
            if callable(geturl):
                _validate_host(geturl(), hosts)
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
        if progress:
            progress(len(data), len(data))
        return len(data)

    request = urllib.request.Request(
        url, headers={"User-Agent": "VPX-Manager VPX Standalone update"}
    )
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
        _validate_host(response.geturl(), hosts)
        total = 0
        length = response.headers.get("Content-Length") if response.headers else None
        try:
            total = int(length) if length else 0
        except (TypeError, ValueError):
            total = 0
        with open(dest, "wb") as fh:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > cap:
                    raise ValueError(f"download of {url} exceeds {cap} byte cap")
                fh.write(chunk)
                if progress:
                    progress(downloaded, total)
    return downloaded


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ── Release + Actions discovery ─────────────────────────────────────


def _summary_key(summary):
    """A comparable version key from a summary's version+build."""
    if not summary or not summary.get("version"):
        return None
    parsed = setup.parse_tag(summary["version"])
    if parsed is None:
        return None
    parsed["build"] = summary.get("build")
    return setup.version_key(parsed)


def _release_summary(release, overrides):
    """The state-file/public summary of one release object."""
    tag = release.get("tag_name") or ""
    parsed = setup.parse_tag(tag)
    asset = select_asset(
        release.get("assets") or [],
        os_name=overrides.get("os_name"),
        machine=overrides.get("machine"),
    )
    return {
        "tag": tag,
        "name": release.get("name") or tag,
        "version": parsed["version"] if parsed else None,
        "build": parsed["build"] if parsed else None,
        "display": setup.display_version(parsed),
        "channel": "beta" if release.get("prerelease") else "stable",
        "release_url": release.get("html_url") or RELEASES_PAGE_URL,
        "published_at": release.get("published_at"),
        "asset_name": (asset or {}).get("name"),
        "asset_url": (asset or {}).get("browser_download_url"),
        "asset_size": (asset or {}).get("size"),
        "asset_digest": asset_digest(asset),
        "asset_supported": asset is not None,
    }


def _fetch_releases(opener=None, **overrides):
    """(stable, beta, build_map) for the releases at/above the floor.

    Either summary may be None. ``build_map`` maps every fetched
    release's build number to ``{"tag", "channel"}`` — it is how
    an adopted install's probed build is recognized as a release
    (7267 = Beta 1, 7328 = Beta 2). Releases below the floor are
    never offered (the floor is on the *version*, so a future
    10.9+ stable and any 10.9+ beta both qualify).
    """
    raw = _fetch(RELEASES_API_URL, MAX_API_BYTES, opener=opener)
    releases = json.loads(raw.decode("utf-8"))
    if not isinstance(releases, list):
        raise ValueError("releases response is not a list")
    floor_key = (setup.MIN_RELEASE_VERSION, 0)
    stable = beta = None
    build_map = {}
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        parsed = setup.parse_tag(release.get("tag_name"))
        if parsed is None or setup.version_key(parsed) < floor_key:
            continue
        summary = _release_summary(release, overrides)
        if parsed["build"] is not None:
            build_map[parsed["build"]] = {
                "tag": summary["tag"],
                "channel": summary["channel"],
            }
        if release.get("prerelease"):
            if beta is None:
                beta = summary
        elif stable is None:
            stable = summary
    return stable, beta, build_map


def _run_summary(run, artifacts, overrides):
    """The summary of one Actions run + its artifacts, or None
    when the run has no usable (unexpired) artifact for this host."""
    suffix = _asset_suffix(
        overrides.get("os_name"), overrides.get("machine")
    )
    asset = None
    for candidate in artifacts or []:
        if not isinstance(candidate, dict) or candidate.get("expired"):
            continue
        name = candidate.get("name") or ""
        if suffix and _safe_asset_name(name) and name.endswith(suffix):
            asset = candidate
            break
    if asset is None:
        return None
    parsed = setup.parse_tag_in_name(asset["name"])
    sha = run.get("head_sha") or (parsed["sha"] if parsed else None)
    return {
        "run_id": run.get("id"),
        "run_number": run.get("run_number"),
        "head_sha": sha,
        "short_sha": sha[:7] if sha else None,
        "created_at": run.get("created_at"),
        "run_url": run.get("html_url")
        or RUN_PAGE_URL.format(run_id=run.get("id")),
        "version": parsed["version"] if parsed else None,
        "build": parsed["build"] if parsed else None,
        "display": setup.display_version(parsed),
        "artifact_name": asset["name"],
        "artifact_size": asset.get("size_in_bytes"),
        "artifact_digest": asset_digest(asset),
        "artifact_expires_at": asset.get("expires_at"),
    }


def _fetch_actions_latest(opener=None, **overrides):
    """The newest successful master run with a usable artifact.

    Walks the newest successful runs newest-first; a run whose
    artifacts have all expired (or that has none for this host)
    falls through to the next. Returns None when nothing usable
    is found.
    """
    raw = _fetch(RUNS_API_URL, MAX_API_BYTES, opener=opener)
    data = json.loads(raw.decode("utf-8"))
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise ValueError("workflow runs response is not a list")
    for run in runs:
        if not isinstance(run, dict) or run.get("id") is None:
            continue
        if run.get("conclusion") not in (None, "success"):
            continue
        raw_artifacts = _fetch(
            ARTIFACTS_API_URL.format(run_id=run["id"]),
            MAX_API_BYTES,
            opener=opener,
        )
        art_data = json.loads(raw_artifacts.decode("utf-8"))
        artifacts = (
            art_data.get("artifacts") if isinstance(art_data, dict) else None
        )
        summary = _run_summary(run, artifacts, overrides)
        if summary is not None:
            return summary
    return None


def _updates_disabled():
    return os.environ.get(_DISABLE_ENV, "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def check_latest(support_dir=None, now=None, opener=None, force=False,
                 **overrides):
    """Latest release (stable/beta) + nightly info, cached.

    Returns ``{"stable", "beta", "nightly", "checked", "error",
    "last_check"}``. Never raises.
    """
    overrides = dict(overrides)
    if support_dir is not None:
        overrides["support_dir"] = support_dir
    support = _support_dir(overrides)
    now = float(time.time() if now is None else now)
    state = _read_state(support)
    cached = state.get("check") if isinstance(state.get("check"), dict) else None
    last_check = state.get("last_check")
    last_check = float(last_check) if isinstance(last_check, (int, float)) else None

    if (
        not force
        and cached
        and last_check is not None
        and now - last_check < CHECK_INTERVAL_SECONDS
    ):
        return {
            "stable": cached.get("stable"),
            "beta": cached.get("beta"),
            "nightly": cached.get("nightly"),
            "release_builds": cached.get("release_builds") or {},
            "checked": False,
            "error": None,
            "last_check": last_check,
        }

    # Record the attempt up front: a failed check throttles too.
    state["last_check"] = now
    _record_state(support, state)
    result = {
        "stable": (cached or {}).get("stable"),
        "beta": (cached or {}).get("beta"),
        "nightly": (cached or {}).get("nightly"),
        "release_builds": (cached or {}).get("release_builds") or {},
        "checked": True,
        "error": None,
        "last_check": now,
    }
    try:
        stable, beta, build_map = _fetch_releases(
            opener=opener, **overrides
        )
        nightly = _fetch_actions_latest(opener=opener, **overrides)
    except Exception as e:
        logger.warning(f"vpx standalone update check failed: {e}")
        result["error"] = str(e)
        return result
    result.update(
        {
            "stable": stable,
            "beta": beta,
            "nightly": nightly,
            "release_builds": build_map,
        }
    )
    state["check"] = {
        "stable": stable,
        "beta": beta,
        "nightly": nightly,
        "release_builds": build_map,
    }
    state["last_check"] = now
    _record_state(support, state)
    _mirror_last_known(support, stable, beta, nightly)
    return result


def update_status(now=None, opener=None, force=False, **overrides):
    """Everything the Tools page VPX Standalone drawer needs.

    Never raises. Mirrors the Head Tracking status shape, with
    per-track summaries: ``release`` (the headline release, plus
    ``stable`` / ``beta`` detail) and ``nightly`` (latest
    successful master build). Each track's ``relation`` is
    computed **only against its own track**: the inactive track
    reports ``"available"`` (a switch the user can choose), never
    ``"update_available"`` (a nag).
    """
    info = {
        "state": "error",
        "platform": None,
        "install_path": None,
        "install_exists": False,
        "managed": False,
        "track": None,
        "installed_version": None,
        "installed_display": None,
        "installed_build": None,
        "installed_sha": None,
        "installed_source": None,
        "installed_channel": None,
        "installed_tag": None,
        "installed_run_id": None,
        "installed_run_date": None,
        "installed_head_sha": None,
        "plist_version": None,
        "binary_name": None,
        "separate_install": None,
        "release": None,
        "stable": None,
        "beta": None,
        "nightly": None,
        "asset_supported": False,
        "unsupported_reason": None,
        "last_check": None,
        "last_check_iso": None,
        "check_error": None,
        "backup": None,
        "remnants": False,
        "task": None,
    }
    try:
        os_name = vpmu_setup._norm_os(overrides.get("os_name"))
        info["platform"] = os_name
        support = _support_dir(overrides)
        detected = setup.detect_install(**overrides)
        info["install_exists"] = bool(detected["exists"])
        info["install_path"] = detected["path"]
        info["managed"] = bool(detected["managed"])
        info["plist_version"] = detected["plist_version"]
        info["binary_name"] = detected["binary_name"]
        record = detected["record"] or {}
        track, _matched = _track_for(detected)
        info["track"] = track
        if detected["exists"]:
            # The version comes from the software itself (the
            # binary probe inside detect_install); the record is
            # only the fallback detect already applied.
            probed = detected.get("probed") or {}
            info["installed_version"] = (
                probed.get("version")
                or record.get("version")
                or detected["version"]
            )
            info["installed_display"] = detected["version"]
            info["installed_build"] = probed.get("build") or record.get(
                "build"
            )
            info["installed_sha"] = probed.get("sha") or record.get("sha")
            info["installed_source"] = record.get("source")
            info["installed_channel"] = record.get("channel")
            info["installed_tag"] = record.get("tag")
            info["installed_run_id"] = record.get("run_id")
            info["installed_run_date"] = record.get("run_date")
            info["installed_head_sha"] = record.get("head_sha")
        info["separate_install"] = setup.separate_install_note(**overrides)
        backup = setup.latest_backup(support)
        if backup is not None:
            info["backup"] = {
                "name": backup["name"],
                "version": backup["version"],
                "created": backup["created"],
            }
        info["remnants"] = bool(
            detected["exists"] or record or backup is not None
        )
        if _asset_suffix(
            overrides.get("os_name"), overrides.get("machine")
        ) is None:
            info["unsupported_reason"] = unsupported_reason(
                os_name=overrides.get("os_name"),
                machine=overrides.get("machine"),
            )
        if _updates_disabled():
            info["state"] = "disabled"
            return info

        check = check_latest(now=now, opener=opener, force=force, **overrides)
        info["last_check"] = check["last_check"]
        if check["last_check"] is not None:
            info["last_check_iso"] = datetime.fromtimestamp(
                check["last_check"], tz=timezone.utc
            ).isoformat()
        info["check_error"] = check["error"]
        # With the release summaries in hand, an adopted install's
        # track resolves from its probed build (a build matching a
        # release is that release; anything else is a nightly).
        resolved_track, matched = _track_for(
            detected,
            (check["stable"], check["beta"]),
            check.get("release_builds"),
        )
        if resolved_track:
            track = resolved_track
            info["track"] = track
        if matched and not info["installed_tag"]:
            info["installed_tag"] = matched["tag"]
        installed_key = detected["version_key"]

        def _release_relation(summary):
            if summary is None:
                return None
            summary = dict(summary)
            if not detected["exists"]:
                summary["relation"] = "not_installed"
            elif track != "release":
                # The other track is active (or the build's track
                # is unknown): this is a switch offer, not a nag.
                summary["relation"] = "available"
            else:
                key = _summary_key(summary)
                if key is None or installed_key is None:
                    summary["relation"] = "unknown"
                elif key > installed_key:
                    summary["relation"] = "update_available"
                else:
                    summary["relation"] = "up_to_date"
            return summary

        info["stable"] = _release_relation(check["stable"])
        info["beta"] = _release_relation(check["beta"])
        headline = _headline_release(info["stable"], info["beta"])
        info["release"] = headline

        nightly = check["nightly"]
        if nightly is not None:
            nightly = dict(nightly)
            if not detected["exists"]:
                nightly["relation"] = "not_installed"
            elif track != "nightly":
                nightly["relation"] = "available"
            elif record.get("run_id") is not None and (
                record.get("run_id") == nightly.get("run_id")
            ):
                nightly["relation"] = "up_to_date"
            elif (
                _summary_key(nightly) is not None
                and installed_key is not None
            ):
                # No run record to compare (an adopted nightly):
                # the probed build against the latest run's build.
                nightly["relation"] = (
                    "update_available"
                    if _summary_key(nightly) > installed_key
                    else "up_to_date"
                )
            elif (
                record.get("run_date")
                and nightly.get("created_at")
                and nightly["created_at"] <= record["run_date"]
            ):
                nightly["relation"] = "up_to_date"
            else:
                nightly["relation"] = "update_available"
            info["nightly"] = nightly

        info["asset_supported"] = bool(
            (info["stable"] or {}).get("asset_supported")
            or (info["beta"] or {}).get("asset_supported")
            or info["nightly"] is not None
        )
        # Headline state: only the ACTIVE track can nag.
        active_relation = None
        if track == "release" and headline is not None:
            active_relation = headline.get("relation")
        elif track == "nightly" and info["nightly"] is not None:
            active_relation = info["nightly"].get("relation")
        if not detected["exists"]:
            info["state"] = "not_installed"
        elif detected["version"] is None:
            info["state"] = "unknown_version"
        elif active_relation == "update_available":
            info["state"] = "update_available"
        elif check["error"] and not (
            info["stable"] or info["beta"] or info["nightly"]
        ):
            info["state"] = "error"
        else:
            info["state"] = "up_to_date"
    except Exception as e:  # last-resort guard: never raise into callers
        logger.warning(f"vpx standalone update status failed unexpectedly: {e}")
        info["state"] = "error"
        info["check_error"] = str(e)
    try:
        task = task_registry.get_task(TASK_ID)
        if task.status != "idle":
            info["task"] = {
                "status": task.status,
                "message": task.message,
                "current": task.current,
                "total": task.total,
                "percentage": task.percentage,
                "error": task.error,
            }
    except Exception:
        pass
    return info


# ── Rollback ────────────────────────────────────────────────────────


def rollback_update(**overrides):
    """Restore the newest backup, serialized on the setup work lock."""
    with setup._work_lock:
        return _rollback_update(**overrides)


def _rollback_update(**overrides):
    """Restore the newest VPX Standalone backup (the whole build:
    app bundle on macOS, install tree on Linux) and rewrite the
    install record from the backup's metadata. Never raises for
    expected failures — the result dict carries ``error``.
    """
    result = {
        "success": False,
        "status": "error",
        "error": "",
        "version": None,
        "backup": None,
    }
    try:
        support = _support_dir(overrides)
        backup = setup.latest_backup(support)
        if backup is None:
            result["error"] = "There is no VPX Standalone backup to roll back to."
            return result
        result["backup"] = backup["name"]
        if vpmu_setup.vpx_running():
            result["status"] = "deferred"
            result["error"] = (
                "Visual Pinball X is running. Close it, then roll back."
            )
            return result
        meta = backup["meta"]
        target = Path(meta.get("install_path") or "")
        payload = backup["path"] / "install"
        if not str(target) or not payload.is_dir():
            result["error"] = (
                "The VPX Standalone backup is incomplete and cannot "
                "be restored."
            )
            return result
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        setup._move_tree(payload, target)
        os_name = vpmu_setup._norm_os(overrides.get("os_name"))
        record = {
            "version": meta.get("version"),
            "build": meta.get("build"),
            "tag": meta.get("tag"),
            "source": meta.get("source"),
            "track": meta.get("track"),
            "channel": meta.get("channel"),
            "run_id": meta.get("run_id"),
            "head_sha": meta.get("head_sha"),
            "run_date": meta.get("run_date"),
            "install_path": str(target),
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        parsed = setup.parse_tag(meta.get("tag"))
        if parsed:
            record["version_parts"] = list(parsed["parts"])
            record["sha"] = parsed["sha"]
        if os_name == "Darwin":
            record["app_path"] = str(target)
            record["plist_version"] = setup._plist_version(target)
        else:
            binary = setup._find_linux_binary(target)
            record["binary_name"] = binary.name if binary else None
        # Preserve the per-track latest-known mirror across the
        # record rewrite.
        old_record = setup._read_state(support)
        if old_record.get("last_known"):
            record["last_known"] = old_record["last_known"]
        setup._write_state(support, record)
        update_state = _read_state(support)
        update_state["last_rollback"] = {
            "version": meta.get("version"),
            "backup": backup["name"],
            "at": datetime.now(timezone.utc).isoformat(),
        }
        _record_state(support, update_state)
        result["version"] = meta.get("version")
        result["success"] = True
        result["status"] = "rolled_back"
        return result
    except Exception as e:
        logger.warning(f"vpx standalone rollback failed: {e}")
        result["error"] = f"VPX Standalone could not be rolled back: {e}"
        return result


# ── Download + install ──────────────────────────────────────────────


def nightly_artifact_url(run_id, artifact_name):
    """The nightly.link one-click download URL for one artifact.

    The nightly link service serves GitHub Actions artifact
    downloads without a login. The artifact comes back as a zip
    wrapping the single standalone file (the workflow uploads
    unarchived), which the setup service's payload staging
    unwraps.
    """
    return (
        f"https://{NIGHTLY_HOST}/vpinball/vpinball/actions/runs/"
        f"{run_id}/{artifact_name}.zip"
    )


class _ActionsDownloadFailed(Exception):
    """The nightly.link download did not produce a usable zip."""


def _download_actions_artifact(run, dest, opener=None, progress=None):
    """THE Actions download seam: fetch one run artifact via the
    nightly link service into ``dest`` and return the inner
    payload path.

    Raises _ActionsDownloadFailed with a plain, user-facing
    message on any failure (service down, throttled, 404, bad
    zip, size/digest mismatch) — the caller surfaces it and
    points at the drop-in route instead. The inner file is
    verified against the artifacts API's size and SHA-256 digest
    whenever GitHub published them.
    """
    artifact_name = run.get("artifact_name")
    if not run.get("run_id") or not artifact_name:
        raise _ActionsDownloadFailed(
            "No nightly build is available to download right now."
        )
    url = nightly_artifact_url(run["run_id"], artifact_name)
    zip_path = Path(dest) / "actions-artifact.zip"
    try:
        _download_to_file(
            url,
            zip_path,
            MAX_PACKAGE_BYTES,
            opener=opener,
            progress=progress,
            hosts=_NIGHTLY_HOSTS,
            first_hosts={NIGHTLY_HOST},
        )
    except Exception as e:
        raise _ActionsDownloadFailed(
            "The one-click download via nightly.link failed "
            f"({e}). nightly.link is a free third-party service "
            "and is sometimes unavailable — download the artifact "
            "from the run page on GitHub instead and drop the zip "
            "into this tool."
        )
    unpack_dir = Path(dest) / "actions-unzipped"
    try:
        setup._extract_zip(zip_path, unpack_dir)
    except Exception as e:
        raise _ActionsDownloadFailed(
            f"The downloaded nightly package could not be read: {e}. "
            "Download the artifact from the run page on GitHub "
            "instead and drop the zip into this tool."
        )
    payloads = [
        p for p in unpack_dir.rglob("*")
        if p.is_file() and p.name == artifact_name
    ]
    if not payloads:
        payloads = [
            p for p in unpack_dir.rglob("*")
            if p.is_file()
            and (
                p.name.lower().endswith(".dmg")
                or p.name.lower().endswith(".tar.gz")
            )
        ]
    if len(payloads) != 1:
        raise _ActionsDownloadFailed(
            "The downloaded nightly package did not contain the "
            "expected build file. Download the artifact from the "
            "run page on GitHub instead and drop the zip into "
            "this tool."
        )
    payload = payloads[0]
    expected_size = run.get("artifact_size")
    if expected_size and payload.stat().st_size != int(expected_size):
        raise _ActionsDownloadFailed(
            "The downloaded nightly build does not match the size "
            "GitHub published for it, so nothing was installed. "
            "Download the artifact from the run page on GitHub "
            "instead and drop the zip into this tool."
        )
    expected_digest = run.get("artifact_digest")
    if expected_digest and _sha256_file(payload) != expected_digest:
        raise _ActionsDownloadFailed(
            "The downloaded nightly build does not match the "
            "checksum GitHub published for it, so nothing was "
            "installed. Download the artifact from the run page on "
            "GitHub instead and drop the zip into this tool."
        )
    return payload


def perform_install(track="release", channel=None, opener=None,
                    progress=None, **overrides):
    """Download + install from one track, holding the setup work
    lock for the whole run so a Remove cannot interleave with it."""
    with setup._work_lock:
        return _perform_install(
            track=track, channel=channel, opener=opener,
            progress=progress, **overrides
        )


def _perform_install(track="release", channel=None, opener=None,
                     progress=None, **overrides):
    """Download, verify and install a VPX Standalone build.

    ``track`` is ``"release"`` (with ``channel`` ``"stable"`` /
    ``"beta"``; default: the release track's headline) or
    ``"nightly"`` (the latest successful master build, downloaded
    via the nightly link service). Installing from the track the
    user is not on is a switch. ``progress(current, total,
    message)`` is called at each stage when given. Never raises
    for expected failures — the result dict carries ``status``:
    installed / current / deferred / unsupported /
    checksum_failed / actions_download_failed / install_failed /
    error.
    """
    result = {
        "success": False,
        "status": "error",
        "error": "",
        "from_version": None,
        "to_version": None,
        "asset_name": None,
        "backup": None,
        "run_url": None,
    }

    def _progress(current, total, message):
        if progress:
            try:
                progress(current, total, message)
            except Exception:
                pass

    try:
        support = _support_dir(overrides)
        detected = setup.detect_install(**overrides)
        result["from_version"] = detected["version"]
        installed_key = detected["version_key"]
        current_track, _matched = _track_for(detected)
        if (
            detected.get("probed")
            and active_track(detected["record"], detected["exists"]) is None
        ):
            # Adopted install: the probe alone cannot tell a
            # release build from a nightly build, so disambiguate
            # against the known releases (best effort — a failed
            # fetch leaves the probe-only answer).
            try:
                _stable, _beta, _builds = _fetch_releases(
                    opener=opener, **overrides
                )
                resolved, _matched = _track_for(
                    detected, (_stable, _beta), _builds
                )
                if resolved:
                    current_track = resolved
            except Exception:
                pass

        if vpmu_setup.vpx_running():
            result["status"] = "deferred"
            result["error"] = (
                "Visual Pinball X is running. Close it, then try "
                "again — VPX files are never replaced while VPX "
                "is open."
            )
            return result

        download_dir = Path(support) / DOWNLOAD_DIR_NAME
        download_dir.mkdir(parents=True, exist_ok=True)
        install_result = None

        if track == "nightly":
            run = _fetch_actions_latest(opener=opener, **overrides)
            if run is None:
                result["status"] = "unsupported"
                result["error"] = (
                    unsupported_reason(
                        os_name=overrides.get("os_name"),
                        machine=overrides.get("machine"),
                    )
                    if _asset_suffix(
                        overrides.get("os_name"), overrides.get("machine")
                    ) is None
                    else "No recent successful nightly build with "
                    "an unexpired build for this system was found."
                )
                return result
            result["run_url"] = run["run_url"]
            result["to_version"] = run["display"]
            result["asset_name"] = run["artifact_name"]
            record = detected["record"] or {}
            probed = detected.get("probed") or {}
            if (
                current_track == "nightly"
                and detected["exists"]
                and (
                    (
                        record.get("run_id") is not None
                        and record.get("run_id") == run["run_id"]
                    )
                    or (
                        probed.get("build") is not None
                        and probed.get("build") == run.get("build")
                    )
                )
            ):
                result["status"] = "current"
                result["error"] = "This nightly build is already installed."
                return result
            _progress(0, int(run.get("artifact_size") or 0),
                      "Downloading the nightly build…")
            work = Path(tempfile.mkdtemp(dir=str(download_dir)))
            try:
                payload = _download_actions_artifact(
                    run,
                    work,
                    opener=opener,
                    progress=lambda done, total: _progress(
                        done, total, "Downloading the nightly build…"
                    ),
                )
                parsed = setup.parse_tag_in_name(run["artifact_name"])
                record = {
                    "source": "actions",
                    "track": "nightly",
                    "channel": None,
                    "tag": (
                        f"v{parsed['version']}-{parsed['build']}-{parsed['sha']}"
                        if parsed
                        else None
                    ),
                    "run_id": run["run_id"],
                    "run_number": run.get("run_number"),
                    "head_sha": run.get("head_sha"),
                    "run_date": run.get("created_at"),
                    "asset_name": run["artifact_name"],
                }
                _progress(0, 0, "Installing VPX Standalone…")
                install_result = setup.install_artifact(
                    payload, record, **overrides
                )
            except _ActionsDownloadFailed as e:
                result["status"] = "actions_download_failed"
                result["error"] = str(e)
                return result
            finally:
                shutil.rmtree(work, ignore_errors=True)
        else:
            # Fresh release info (the install press always re-checks).
            stable, beta, build_map = _fetch_releases(
                opener=opener, **overrides
            )
            state = _read_state(support)
            cached_nightly = (state.get("check") or {}).get("nightly")
            state["check"] = {
                "stable": stable,
                "beta": beta,
                "nightly": cached_nightly,
                "release_builds": build_map,
            }
            state["last_check"] = time.time()
            _record_state(support, state)

            candidates = {"stable": stable, "beta": beta}
            if channel in candidates and candidates[channel] is not None:
                summary = candidates[channel]
            else:
                summary = _headline_release(stable, beta)
            if summary is None:
                result["status"] = "error"
                result["error"] = "No VPX 10.9 or newer release was found."
                return result
            result["to_version"] = summary["display"]
            result["asset_name"] = summary["asset_name"]
            candidate_key = _summary_key(summary)
            if (
                current_track == "release"
                and candidate_key is not None
                and installed_key is not None
                and candidate_key <= installed_key
            ):
                result["status"] = "current"
                result["error"] = (
                    "VPX Standalone is already up to date on the "
                    "release track."
                )
                return result
            if not summary["asset_supported"] or not summary["asset_url"]:
                result["status"] = "unsupported"
                result["error"] = unsupported_reason(
                    os_name=overrides.get("os_name"),
                    machine=overrides.get("machine"),
                )
                return result
            expected = summary["asset_digest"]
            if not expected:
                result["status"] = "error"
                result["error"] = (
                    "The release does not publish a SHA-256 digest "
                    f"for {summary['asset_name']}, so the download "
                    "cannot be verified. Nothing was installed."
                )
                return result
            package_path = download_dir / Path(summary["asset_name"]).name
            if package_path.resolve().parent != download_dir.resolve():
                result["status"] = "error"
                result["error"] = "Refusing unsafe release asset filename."
                return result
            try:
                _progress(0, int(summary.get("asset_size") or 0),
                          "Downloading VPX Standalone…")
                _download_to_file(
                    summary["asset_url"],
                    package_path,
                    MAX_PACKAGE_BYTES,
                    opener=opener,
                    progress=lambda done, total: _progress(
                        done, total, "Downloading VPX Standalone…"
                    ),
                )
                _progress(0, 0, "Verifying download…")
                if summary["asset_size"] and (
                    package_path.stat().st_size != int(summary["asset_size"])
                ):
                    result["status"] = "checksum_failed"
                    result["error"] = (
                        "The downloaded package does not match the "
                        "release size, so nothing was installed."
                    )
                    return result
                if _sha256_file(package_path) != expected:
                    result["status"] = "checksum_failed"
                    result["error"] = (
                        "The downloaded package does not match the "
                        "release checksum, so nothing was installed."
                    )
                    return result
                if vpmu_setup.vpx_running():
                    result["status"] = "deferred"
                    result["error"] = (
                        "Visual Pinball X is running. Close it, "
                        "then try again — VPX files are never "
                        "replaced while VPX is open."
                    )
                    return result
                _progress(0, 0, "Installing VPX Standalone…")
                record = {
                    "source": "release",
                    "track": "release",
                    "channel": summary["channel"],
                    "tag": summary["tag"],
                    "asset_name": summary["asset_name"],
                }
                install_result = setup.install_artifact(
                    package_path, record, **overrides
                )
            finally:
                try:
                    package_path.unlink()
                except (OSError, UnboundLocalError):
                    pass

        if install_result is None or not install_result.get("success"):
            result["status"] = "install_failed"
            result["error"] = (
                (install_result or {}).get("error")
                or "VPX Standalone could not be installed."
            )
            return result
        result["backup"] = install_result.get("backup")
        result["to_version"] = (
            install_result.get("version") or result["to_version"]
        )
        update_state = _read_state(support)
        update_state["last_install"] = {
            "track": track,
            "channel": channel,
            "version": result["to_version"],
            "from_version": result["from_version"],
            "backup": result["backup"],
            "at": datetime.now(timezone.utc).isoformat(),
        }
        _record_state(support, update_state)
        result["success"] = True
        result["status"] = "installed"
        return result
    except Exception as e:
        logger.warning(f"vpx standalone install failed: {e}")
        result["status"] = "error"
        result["error"] = f"VPX Standalone could not be installed: {e}"
        return result


def install_supplied(file_path, claimed=None, **overrides):
    """Install a user-supplied package (the drop-in route).

    Accepts an Actions artifact zip downloaded from GitHub, a
    release .dmg/.tar.gz, or a zip wrapping one of those. The
    payload is layout-validated for this host by the setup
    service; version/run info is taken from the artifact filename
    when it carries the project's tag scheme, else from the
    drawer's claim (``claimed``: run_id / head_sha / run_date —
    a claimed run makes it a nightly-track install), else
    recorded as a user-supplied build of unknown track. Runs
    synchronously under the work lock (the route mirrors VPMU's
    drop-in endpoint). Never raises for expected failures — the
    result dict carries ``error``.
    """
    result = {
        "success": False,
        "error": "",
        "version": None,
        "identified": None,
        "install_path": None,
        "backup": None,
    }
    try:
        file_path = Path(file_path)
        if not file_path.is_file():
            result["error"] = "The uploaded file was not found."
            return result
        parsed = setup.parse_tag_in_name(file_path.name)
        claimed = claimed or {}
        record = {
            "source": "user",
            "track": None,
            "channel": None,
            "asset_name": file_path.name,
        }
        if parsed:
            record["tag"] = (
                f"v{parsed['version']}-{parsed['build']}-{parsed['sha']}"
            )
        if claimed.get("run_id"):
            record["source"] = "actions"
            record["track"] = "nightly"
            record["run_id"] = claimed.get("run_id")
            record["head_sha"] = (
                parsed["sha"] if parsed else claimed.get("head_sha")
            )
            record["run_date"] = claimed.get("run_date")
        install_result = setup.install_artifact(
            file_path, record, **overrides
        )
        result["identified"] = (
            setup.display_version(parsed) if parsed else None
        )
        if not install_result.get("success"):
            result["error"] = (
                install_result.get("error")
                or "VPX Standalone could not be installed."
            )
            return result
        result["success"] = True
        result["version"] = install_result.get("version")
        result["install_path"] = install_result.get("install_path")
        result["backup"] = install_result.get("backup")
        return result
    except Exception as e:
        logger.warning(f"vpx standalone drop-in install failed: {e}")
        result["error"] = f"VPX Standalone could not be installed: {e}"
        return result


# ── Background runner (task_registry progress) ─────────────────────

_run_lock = threading.Lock()
_run_thread = None


def start_install(track="release", channel=None, **overrides):
    """Start perform_install on a daemon thread, unless one is running.

    Progress lands in the shared task registry under TASK_ID.
    Returns True when a run was started.
    """
    global _run_thread
    try:
        with _run_lock:
            if _run_thread is not None and _run_thread.is_alive():
                return False
            thread = threading.Thread(
                target=_run_install,
                args=(track, channel, overrides),
                name="vpx-standalone-update",
                daemon=True,
            )
            task_registry.start_task(
                TASK_ID, message="Checking for the latest VPX Standalone…"
            )
            # Assign before start() so a concurrent reader (the
            # Remove path) never sees a stale _run_thread.
            _run_thread = thread
            try:
                thread.start()
            except Exception as e:
                _run_thread = None
                task_registry.fail_task(
                    TASK_ID, f"VPX Standalone install could not start: {e}"
                )
                raise
            return True
    except Exception as e:
        logger.warning(f"vpx standalone update: could not start thread: {e}")
        return False


def _run_install(track, channel, overrides):
    def _cb(current, total, message):
        task = task_registry.get_task(TASK_ID)
        task.total = total or 0
        task.current = current or 0
        if message:
            task.message = message

    try:
        result = perform_install(
            track=track, channel=channel, progress=_cb, **overrides
        )
    except Exception as e:  # perform_install already swallows; belt & braces
        result = {"success": False, "status": "error", "error": str(e)}
    task = task_registry.get_task(TASK_ID)
    task.extra_data = {"result": result}
    if result.get("success"):
        task_registry.complete_task(
            TASK_ID,
            message=f"VPX Standalone {result.get('to_version') or ''} installed".strip(),
            extra_data={"result": result},
        )
    elif result.get("status") == "deferred":
        task.status = "deferred"
        task.message = result.get("error") or "Close Visual Pinball X, then try again."
        task.error = None
        task.end_time = time.time()
    else:
        task_registry.fail_task(
            TASK_ID, result.get("error") or "VPX Standalone install failed."
        )
