"""VPMU release update check and one-click download/install.

VPMU (github.com/VPMUnleashed/vpmu) is a separate project; VPX
Manager never bundles its binaries. This service adds the update
flow Aaron approved on top of :mod:`backend.services.vpmu_setup`:

- **Check (on-visit only).** When the Tools page's VPMU card loads,
  :func:`update_status` compares the installed VPMU version against
  the latest *stable* release published on the official GitHub repo.
  There is no background polling and no startup check. Results are
  cached in a small state file for :data:`CHECK_INTERVAL_SECONDS`
  so repeat visits do not hammer the GitHub API, and every failure
  is silent (the card just shows what it knows), exactly like the
  sets-database check in :mod:`backend.services.spike.db_update`.

- **Prompt-first install.** Nothing is ever downloaded until the
  user presses the button. :func:`perform_update` then fetches the
  release asset for this platform from the official release,
  verifies it against the release's published ``SHA256SUMS.txt``,
  backs up the current plugin, and hands the verified package to
  the existing one-drop installer
  (:func:`backend.services.vpmu_setup.install_package`), which also
  refreshes the kept package copy and records the installed version.

- **Safeguards.** Plugin files are never replaced while VPX is
  running — the update defers with a clear message instead. The
  previous plugin (and the two system scripts) are copied to a
  dated backup folder in the support directory before replacement,
  and :func:`rollback_update` restores the newest backup.

Installed-version detection order: (a) the manager's own install
record (the vpmu_setup state file), (b) the ``version`` field of
the installed plugin's ``plugin.cfg`` — the marker upstream ships
in every package —, (c) unknown, in which case an available update
is offered without claiming an installed version.

Pure stdlib. Public functions take the same overrides as
:mod:`backend.services.vpmu_setup` (``home``, ``os_name``,
``support_dir``, ``user_dir``, ``app``) plus ``machine``, and an
``opener`` test seam: a callable ``opener(url, timeout)`` returning
response bytes (or a file-like object with ``read()``).
"""

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from backend.services import vpmu_setup
from backend.services.task_registry import task_registry

logger = logging.getLogger(__name__)

__all__ = [
    "RELEASES_API_URL",
    "RELEASES_PAGE_URL",
    "CHECK_INTERVAL_SECONDS",
    "STATE_FILENAME",
    "TASK_ID",
    "parse_version",
    "compare_versions",
    "platform_asset_name",
    "select_asset",
    "parse_sha256sums",
    "detect_installed",
    "check_latest",
    "update_status",
    "perform_update",
    "start_update",
    "rollback_update",
    "latest_backup",
]

# ── Published locations ─────────────────────────────────────────────

GITHUB_API_HOST = "api.github.com"
GITHUB_HOST = "github.com"
RELEASES_API_URL = (
    "https://api.github.com/repos/VPMUnleashed/vpmu/releases?per_page=10"
)
RELEASES_PAGE_URL = "https://github.com/VPMUnleashed/vpmu/releases"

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

# ── Limits / cadence ────────────────────────────────────────────────

CHECK_INTERVAL_SECONDS = 4 * 3600
FETCH_TIMEOUT = 10  # seconds, API + checksums
DOWNLOAD_TIMEOUT = 60  # seconds per read on the package download
MAX_API_BYTES = 2 * 1024 * 1024
MAX_SUMS_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 512 * 1024 * 1024

STATE_FILENAME = "vpmu_update.json"
BACKUP_DIR_NAME = "vpmu-backups"
DOWNLOAD_DIR_NAME = "vpmu-downloads"

_DISABLE_ENV = "VPX_MANAGER_DISABLE_VPMU_UPDATES"

TASK_ID = "vpmu-update"

_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)")
_HEX_DIGITS = frozenset("0123456789abcdef")


# ── Versions ────────────────────────────────────────────────────────


def parse_version(value):
    """Leading dotted-numeric version as an int tuple, or None.

    Accepts ``"1.2.10"``, ``"v1.2.10"`` and trailing junk after the
    numeric part (``"1.2.8-test"`` -> ``(1, 2, 8)``).
    """
    if not isinstance(value, str):
        return None
    m = _VERSION_RE.match(value.strip())
    if not m:
        return None
    try:
        return tuple(int(p) for p in m.group(1).split("."))
    except ValueError:
        return None


def _pad(parts, length=3):
    return (parts + (0,) * length)[:length]


def compare_versions(a, b):
    """-1/0/1 comparing two version strings; None if either is bad."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return None
    n = max(len(pa), len(pb), 3)
    pa, pb = _pad(pa, n), _pad(pb, n)
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def is_newer(candidate, installed):
    """True when ``candidate`` is a strictly newer version."""
    return compare_versions(candidate, installed) == 1


# ── Platform asset selection ────────────────────────────────────────


def _platform_token(os_name=None, machine=None):
    """The upstream release platform token for this machine, or None.

    Upstream publishes ``VPMU-<tag>-<token>.tar.gz`` for macOS and
    Linux. Windows packages are a .zip / setup .exe, which the
    existing .tar.gz installer cannot consume, so Windows maps to
    None (automatic install unavailable; the card keeps the manual
    paths).
    """
    os_name = vpmu_setup._norm_os(os_name)
    machine = (machine or platform.machine() or "").lower()
    arm = machine in ("arm64", "aarch64")
    if os_name == "Darwin":
        return "macos-arm64" if arm else "macos-x64"
    if os_name == "Linux":
        return "linux-aarch64" if arm else "linux-x64"
    return None


def platform_asset_name(tag, os_name=None, machine=None):
    """Expected release asset filename for this platform, or None."""
    token = _platform_token(os_name, machine)
    if not token or not tag:
        return None
    return f"VPMU-{tag}-{token}.tar.gz"


def _safe_asset_name(name):
    """True when ``name`` is a single plain filename (no path traversal)."""
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    return Path(name).name == name


def select_asset(release, os_name=None, machine=None):
    """Pick this platform's asset dict from a release, or None.

    ``release`` is a GitHub release object (dict with ``tag_name``
    and ``assets``). The exact expected filename wins; any asset
    ending in ``-<token>.tar.gz`` is accepted as a fallback.
    """
    if not isinstance(release, dict):
        return None
    token = _platform_token(os_name, machine)
    if not token:
        return None
    assets = release.get("assets") or []
    expected = platform_asset_name(release.get("tag_name"), os_name, machine)
    fallback = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name") or ""
        if not _safe_asset_name(name):
            continue
        if expected and name == expected:
            return asset
        if name.endswith(f"-{token}.tar.gz"):
            fallback = asset
    return fallback


def _sums_asset(release):
    if not isinstance(release, dict):
        return None
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and (asset.get("name") or "") == "SHA256SUMS.txt":
            return asset
    return None


def parse_sha256sums(text):
    """Parse ``SHA256SUMS.txt`` content into {filename: hex digest}."""
    result = {}
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="replace")
    for line in str(text).splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        digest, name = parts[0].lower(), parts[-1].lstrip("*")
        if len(digest) == 64 and all(c in _HEX_DIGITS for c in digest) and name:
            result[name] = digest
    return result


# ── Update state file ───────────────────────────────────────────────


def _support_dir(overrides):
    return vpmu_setup._support_dir(overrides)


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
        dir=str(support), prefix=".vpmu_update.", suffix=".tmp"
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
        logger.warning(f"vpmu update: could not write state file: {e}")


# ── Fetching ────────────────────────────────────────────────────────


def _validate_host(url, hosts):
    parts = urllib.parse.urlparse(str(url))
    if parts.scheme != "https" or parts.hostname not in hosts:
        raise ValueError(f"refusing to fetch unexpected URL: {url!r}")
    return str(url)


def _fetch(url, cap, opener=None, timeout=FETCH_TIMEOUT):
    """Fetch ``url`` returning at most ``cap`` bytes (else raise).

    Same opener seam as the sets-db updater: a callable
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
                # Asset URLs redirect to GitHub's download hosts.
                _validate_host(geturl(), _DOWNLOAD_HOSTS)
            data = result.read(cap + 1)
        else:
            data = result
    else:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "VPX-Manager VPMU update check",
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


def _download_to_file(url, dest, cap, opener=None, progress=None):
    """Stream ``url`` to ``dest`` (at most ``cap`` bytes).

    Returns the byte count. ``progress(downloaded, total_or_0)`` is
    called as data arrives when given. With an opener, the whole
    payload comes back at once (the test seam).
    """
    _validate_host(url, {GITHUB_HOST, GITHUB_API_HOST})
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
        if progress:
            progress(len(data), len(data))
        return len(data)

    request = urllib.request.Request(
        url, headers={"User-Agent": "VPX-Manager VPMU update"}
    )
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
        _validate_host(response.geturl(), _DOWNLOAD_HOSTS)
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
                    raise ValueError(
                        f"download of {url} exceeds {cap} byte cap"
                    )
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


# ── Installed-version detection ─────────────────────────────────────


def detect_installed(**overrides):
    """What VPMU is installed, and how the version is known.

    Returns ``{"installed", "version", "source", "readiness"}`` —
    detection order: the manager's install record, then the
    installed plugin.cfg's ``version`` marker, then unknown.
    """
    support = _support_dir(overrides)
    readiness = vpmu_setup.check_readiness(**overrides)
    result = {
        "installed": bool(readiness.get("plugin_present")),
        "version": None,
        "source": None,
        "readiness": readiness,
    }
    if not result["installed"]:
        return result
    record = vpmu_setup._read_state(support).get("version")
    if isinstance(record, str) and parse_version(record) is not None:
        result["version"] = record
        result["source"] = "record"
        return result
    plugin_version = readiness.get("plugin_version")
    if isinstance(plugin_version, str) and parse_version(plugin_version) is not None:
        result["version"] = plugin_version
        result["source"] = "plugin"
    return result


# ── The release check ───────────────────────────────────────────────


def _updates_disabled():
    return os.environ.get(_DISABLE_ENV, "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _release_summary(release, overrides):
    """The state-file/public summary of one release object."""
    tag = release.get("tag_name") or ""
    asset = select_asset(
        release,
        os_name=overrides.get("os_name"),
        machine=overrides.get("machine"),
    )
    return {
        "tag": tag,
        "version": tag[1:] if tag.startswith("v") else tag,
        "release_url": release.get("html_url") or RELEASES_PAGE_URL,
        "published_at": release.get("published_at"),
        "asset_name": (asset or {}).get("name"),
        "asset_url": (asset or {}).get("browser_download_url"),
        "asset_size": (asset or {}).get("size"),
        "asset_supported": asset is not None,
    }


def _fetch_latest_release(opener=None):
    """The newest stable (non-draft, non-prerelease) release dict."""
    raw = _fetch(RELEASES_API_URL, MAX_API_BYTES, opener=opener)
    releases = json.loads(raw.decode("utf-8"))
    if not isinstance(releases, list):
        raise ValueError("releases response is not a list")
    for release in releases:
        if not isinstance(release, dict):
            continue
        if release.get("draft") or release.get("prerelease"):
            continue
        if parse_version(release.get("tag_name")) is not None:
            return release
    raise ValueError("no stable VPMU release found")


def check_latest(support_dir=None, now=None, opener=None, force=False, **overrides):
    """Latest-release info, cached for CHECK_INTERVAL_SECONDS.

    Returns ``{"latest": summary|None, "checked": bool, "error":
    str|None, "last_check": float|None}``. ``checked`` is True when
    a live fetch happened during this call. Never raises.
    """
    overrides = dict(overrides)
    if support_dir is not None:
        overrides["support_dir"] = support_dir
    support = _support_dir(overrides)
    now = float(time.time() if now is None else now)
    state = _read_state(support)
    cached = state.get("latest") if isinstance(state.get("latest"), dict) else None
    last_check = state.get("last_check")
    last_check = float(last_check) if isinstance(last_check, (int, float)) else None

    if (
        not force
        and cached
        and last_check is not None
        and now - last_check < CHECK_INTERVAL_SECONDS
    ):
        return {"latest": cached, "checked": False, "error": None,
                "last_check": last_check}

    # Record the attempt up front: a failed check throttles too.
    state["last_check"] = now
    _record_state(support, state)
    try:
        release = _fetch_latest_release(opener=opener)
        summary = _release_summary(release, overrides)
    except Exception as e:
        logger.warning(f"vpmu update check failed: {e}")
        return {"latest": cached, "checked": True, "error": str(e),
                "last_check": now}
    state["latest"] = summary
    state["last_check"] = now
    _record_state(support, state)
    return {"latest": summary, "checked": True, "error": None,
            "last_check": now}


def _state_for(installed_info, latest):
    """The card state from installed + latest knowledge."""
    if not installed_info["installed"]:
        return "not_installed"
    if latest is None:
        return "error"
    installed = installed_info["version"]
    if installed is None:
        return "unknown_version"
    if is_newer(latest["version"], installed):
        return "update_available"
    return "up_to_date"


def update_status(now=None, opener=None, force=False, **overrides):
    """Everything the Tools page VPMU card needs. Never raises.

    Keys: ``state`` (up_to_date / update_available / not_installed /
    unknown_version / error / disabled), ``installed_version``,
    ``installed_source``, ``latest_version``, ``latest_tag``,
    ``release_url``, ``asset_name``, ``asset_supported``,
    ``last_check`` / ``last_check_iso``, ``check_error``, ``ready``
    (the readiness snapshot's verdict), ``backup`` (newest rollback
    backup summary or None) and ``task`` (the update task status).
    """
    info = {
        "state": "error",
        "installed_version": None,
        "installed_source": None,
        "latest_version": None,
        "latest_tag": None,
        "release_url": RELEASES_PAGE_URL,
        "asset_name": None,
        "asset_supported": False,
        "last_check": None,
        "last_check_iso": None,
        "check_error": None,
        "ready": False,
        "backup": None,
        "remnants": False,
        "task": None,
    }
    try:
        support = _support_dir(overrides)
        installed = detect_installed(**overrides)
        info["installed_version"] = installed["version"]
        info["installed_source"] = installed["source"]
        info["ready"] = bool(installed["readiness"].get("ready"))
        backup = latest_backup(support)
        if backup is not None:
            info["backup"] = {
                "name": backup["name"],
                "version": backup["version"],
                "created": backup["created"],
            }
        readiness = installed["readiness"]
        info["remnants"] = bool(
            readiness.get("plugin_present")
            or readiness.get("package_kept")
            or readiness.get("enabled")
            or readiness.get("ini_pending")
            or any((readiness.get("scripts") or {}).values())
            or backup is not None
        )
        if _updates_disabled():
            info["state"] = "disabled"
            return info
        check = check_latest(
            now=now, opener=opener, force=force, **overrides
        )
        info["last_check"] = check["last_check"]
        if check["last_check"] is not None:
            info["last_check_iso"] = datetime.fromtimestamp(
                check["last_check"], tz=timezone.utc
            ).isoformat()
        info["check_error"] = check["error"]
        latest = check["latest"]
        if latest:
            info["latest_version"] = latest["version"]
            info["latest_tag"] = latest["tag"]
            info["release_url"] = latest["release_url"] or RELEASES_PAGE_URL
            info["asset_name"] = latest["asset_name"]
            info["asset_supported"] = bool(latest["asset_supported"])
        info["state"] = _state_for(installed, latest)
        if check["error"] and latest is None:
            info["state"] = "error"
    except Exception as e:  # last-resort guard: never raise into callers
        logger.warning(f"vpmu update status failed unexpectedly: {e}")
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


# ── Backups / rollback ──────────────────────────────────────────────


def _backups_dir(support):
    return Path(support) / BACKUP_DIR_NAME


def latest_backup(support):
    """Newest backup summary {name, version, created, path} or None."""
    try:
        base = _backups_dir(support)
        if not base.is_dir():
            return None
        candidates = []
        for entry in base.iterdir():
            meta_path = entry / "backup.json"
            if not entry.is_dir() or not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            candidates.append(
                {
                    "name": entry.name,
                    "version": meta.get("version"),
                    "created": meta.get("created"),
                    "path": entry,
                    "meta": meta,
                }
            )
        if not candidates:
            return None
        candidates.sort(
            key=lambda c: (
                c["created"] if isinstance(c["created"], str) else "",
                c["name"],
            )
        )
        return candidates[-1]
    except Exception:
        return None


def _make_backup(env, installed_version):
    """Copy the current plugin + scripts into a dated backup folder.

    Returns the backup folder Path, or None when there is no valid
    VPMU plugin to back up.
    """
    support = env["support_dir"]
    plugin_target = vpmu_setup.find_plugin_target(
        env["user_dir"], env["app"], os_name=env["os_name"]
    )
    if not plugin_target or not vpmu_setup.is_vpmu_plugin_dir(
        plugin_target, os_name=env["os_name"]
    ):
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{installed_version or 'unknown'}-{stamp}"
    dest = _backups_dir(support) / name
    if dest.exists():
        shutil.rmtree(dest)
    plugin_dest = dest / "plugin"
    shutil.copytree(plugin_target, plugin_dest)
    scripts_meta = {}
    scripts_dest = dest / "scripts"
    for script_name in vpmu_setup.SCRIPTS:
        loc = vpmu_setup.script_locations(script_name, env["user_dir"], env["app"])
        if loc and Path(loc).is_file():
            scripts_dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(loc, scripts_dest / script_name)
            scripts_meta[script_name] = str(loc)
    meta = {
        "version": installed_version,
        "created": datetime.now(timezone.utc).isoformat(),
        "plugin_target": str(plugin_target),
        "scripts": scripts_meta,
    }
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "backup.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return dest


def _refresh_kept_copy(support, plugin_dir, scripts):
    """Replace the kept package copy with the given plugin + scripts.

    Mirrors the kept-copy placement in vpmu_setup.install_package.
    ``scripts`` maps script name -> source Path.
    """
    kept = vpmu_setup._kept_dir(support)
    if kept.exists():
        shutil.rmtree(kept)
    kept_plugin = kept / "plugins" / "vpmu"
    kept_plugin.mkdir(parents=True, exist_ok=True)
    for src in sorted(Path(plugin_dir).rglob("*")):
        if src.is_file() and not src.is_symlink():
            dest = kept_plugin / src.relative_to(plugin_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    kept_scripts = kept / "scripts"
    kept_scripts.mkdir(parents=True, exist_ok=True)
    for name, src in scripts.items():
        if Path(src).is_file():
            shutil.copy2(src, kept_scripts / name)


def rollback_update(**overrides):
    """Restore the newest backup, serialized on the setup work lock."""
    with vpmu_setup._work_lock:
        return _rollback_update(**overrides)


def _rollback_update(**overrides):
    """Restore the newest plugin backup. Never raises for expected
    failures — the result dict carries ``error``."""
    result = {
        "success": False,
        "status": "error",
        "error": "",
        "version": None,
        "backup": None,
        "readiness": None,
    }
    try:
        support = _support_dir(overrides)
        backup = latest_backup(support)
        if backup is None:
            result["error"] = "There is no VPMU backup to roll back to."
            return result
        result["backup"] = backup["name"]
        if vpmu_setup.vpx_running():
            result["status"] = "deferred"
            result["error"] = (
                "Visual Pinball X is running. Close it, then roll back."
            )
            return result
        env = vpmu_setup._resolve(overrides)
        if not env["user_dir"]:
            result["error"] = "Visual Pinball X was not found."
            return result
        meta = backup["meta"]
        plugin_target = vpmu_setup.find_plugin_target(
            env["user_dir"], env["app"], os_name=env["os_name"]
        )
        if not plugin_target:
            result["error"] = "The VPMU plugin folder could not be located."
            return result
        plugin_src = backup["path"] / "plugin"
        if not plugin_src.is_dir():
            result["error"] = "The VPMU backup is incomplete and cannot be restored."
            return result
        if plugin_target.exists():
            shutil.rmtree(plugin_target)
        shutil.copytree(plugin_src, plugin_target)
        restored_scripts = {}
        for script_name, loc in (meta.get("scripts") or {}).items():
            src = backup["path"] / "scripts" / script_name
            if src.is_file():
                vpmu_setup._copy_atomic(src, Path(loc))
                restored_scripts[script_name] = Path(loc)
        _refresh_kept_copy(support, plugin_target, restored_scripts)
        # Record the restored version in the manager's install record.
        state = vpmu_setup._read_state(support)
        state["version"] = meta.get("version")
        state["plugin_target"] = str(plugin_target)
        vpmu_setup._write_state(support, state)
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
        result["readiness"] = vpmu_setup.check_readiness(**overrides)
        return result
    except Exception as e:
        logger.warning(f"vpmu rollback failed: {e}")
        result["error"] = f"VPMU could not be rolled back: {e}"
        return result


# ── Download + install ──────────────────────────────────────────────


def perform_update(opener=None, progress=None, **overrides):
    """Download/install the latest release, holding the setup work
    lock for the whole run so a Remove cannot interleave with it."""
    with vpmu_setup._work_lock:
        return _perform_update(opener=opener, progress=progress, **overrides)


def _perform_update(opener=None, progress=None, **overrides):
    """Download, verify and install the latest VPMU release.

    ``progress(current, total, message)`` is called at each stage
    when given (byte counts during the package download). Never
    raises for expected failures — the result dict carries
    ``status``: installed / current / deferred / unsupported /
    checksum_failed / install_failed / error.
    """
    result = {
        "success": False,
        "status": "error",
        "error": "",
        "from_version": None,
        "to_version": None,
        "asset_name": None,
        "backup": None,
        "readiness": None,
    }

    def _progress(current, total, message):
        if progress:
            try:
                progress(current, total, message)
            except Exception:
                pass

    try:
        support = _support_dir(overrides)
        installed = detect_installed(**overrides)
        result["from_version"] = installed["version"]
        result["readiness"] = installed["readiness"]

        # Fresh release info (the install press always re-checks).
        release = _fetch_latest_release(opener=opener)
        summary = _release_summary(release, overrides)
        state = _read_state(support)
        state["latest"] = summary
        state["last_check"] = time.time()
        _record_state(support, state)
        result["to_version"] = summary["version"]
        result["asset_name"] = summary["asset_name"]

        if installed["installed"] and installed["version"] is not None:
            if not is_newer(summary["version"], installed["version"]):
                result["status"] = "current"
                result["error"] = "VPMU is already up to date."
                return result

        if vpmu_setup.vpx_running():
            result["status"] = "deferred"
            result["error"] = (
                "Visual Pinball X is running. Close it, then try again — "
                "VPMU files are never replaced while VPX is open."
            )
            return result

        asset = select_asset(
            release,
            os_name=overrides.get("os_name"),
            machine=overrides.get("machine"),
        )
        if asset is None or not asset.get("browser_download_url"):
            result["status"] = "unsupported"
            result["error"] = (
                "There is no VPMU package for this system that VPX "
                "Manager can install automatically. Use the official "
                "releases page, or drop a package file in instead."
            )
            return result

        sums_asset_dict = _sums_asset(release)
        if sums_asset_dict is None or not sums_asset_dict.get("browser_download_url"):
            result["status"] = "error"
            result["error"] = (
                "The release does not publish a SHA256SUMS.txt, so the "
                "download cannot be verified. Nothing was installed."
            )
            return result

        _progress(0, 0, "Downloading checksums…")
        sums_raw = _fetch(
            sums_asset_dict["browser_download_url"],
            MAX_SUMS_BYTES,
            opener=opener,
        )
        sums = parse_sha256sums(sums_raw)
        expected = sums.get(asset["name"])
        if not expected:
            result["status"] = "error"
            result["error"] = (
                f"The release checksums do not list {asset['name']}, so "
                "the download cannot be verified. Nothing was installed."
            )
            return result

        download_dir = Path(support) / DOWNLOAD_DIR_NAME
        download_dir.mkdir(parents=True, exist_ok=True)
        package_path = download_dir / Path(asset["name"]).name
        if package_path.resolve().parent != download_dir.resolve():
            result["status"] = "error"
            result["error"] = "Refusing unsafe release asset filename."
            return result
        try:
            _progress(0, int(asset.get("size") or 0), "Downloading VPMU…")
            _download_to_file(
                asset["browser_download_url"],
                package_path,
                MAX_PACKAGE_BYTES,
                opener=opener,
                progress=lambda done, total: _progress(
                    done, total, "Downloading VPMU…"
                ),
            )
            _progress(0, 0, "Verifying download…")
            actual = _sha256_file(package_path)
            if actual != expected:
                result["status"] = "checksum_failed"
                result["error"] = (
                    "The downloaded package does not match the release "
                    "checksum, so nothing was installed."
                )
                return result

            # VPX may have been opened during the download: re-check.
            if vpmu_setup.vpx_running():
                result["status"] = "deferred"
                result["error"] = (
                    "Visual Pinball X is running. Close it, then try "
                    "again — VPMU files are never replaced while VPX "
                    "is open."
                )
                return result

            env = vpmu_setup._resolve(overrides)
            if installed["installed"]:
                _progress(0, 0, "Backing up the current VPMU…")
                backup = _make_backup(env, installed["version"])
                if backup is not None:
                    result["backup"] = backup.name

            _progress(0, 0, "Installing VPMU…")
            install_result = vpmu_setup.install_package(package_path, **overrides)
            result["readiness"] = install_result.get("readiness")
            if not install_result.get("success"):
                result["status"] = "install_failed"
                result["error"] = (
                    install_result.get("error")
                    or "VPMU could not be installed."
                )
                return result

            update_state = _read_state(support)
            update_state["last_install"] = {
                "version": install_result.get("version") or summary["version"],
                "from_version": installed["version"],
                "asset": asset["name"],
                "backup": result["backup"],
                "at": datetime.now(timezone.utc).isoformat(),
            }
            _record_state(support, update_state)
            result["to_version"] = (
                install_result.get("version") or summary["version"]
            )
            result["success"] = True
            result["status"] = "installed"
            return result
        finally:
            try:
                package_path.unlink()
            except OSError:
                pass
    except Exception as e:
        logger.warning(f"vpmu update failed: {e}")
        result["status"] = "error"
        result["error"] = f"VPMU could not be updated: {e}"
        return result


# ── Background runner (task_registry progress) ─────────────────────

_run_lock = threading.Lock()
_run_thread = None


def start_update(**overrides):
    """Start perform_update on a daemon thread, unless one is running.

    Progress lands in the shared task registry under TASK_ID.
    Returns True when a run was started.
    """
    global _run_thread
    try:
        with _run_lock:
            if _run_thread is not None and _run_thread.is_alive():
                return False
            thread = threading.Thread(
                target=_run_update,
                args=(overrides,),
                name="vpmu-update",
                daemon=True,
            )
            task_registry.start_task(
                TASK_ID, message="Checking for the latest VPMU…"
            )
            # Assign before start() so a concurrent reader (the
            # Remove path) never sees a stale _run_thread.
            _run_thread = thread
            try:
                thread.start()
            except Exception as e:
                _run_thread = None
                task_registry.fail_task(
                    TASK_ID, f"VPMU update could not start: {e}"
                )
                raise
            return True
    except Exception as e:
        logger.warning(f"vpmu update: could not start thread: {e}")
        return False


def _run_update(overrides):
    def _cb(current, total, message):
        task = task_registry.get_task(TASK_ID)
        task.total = total or 0
        task.current = current or 0
        if message:
            task.message = message

    try:
        result = perform_update(progress=_cb, **overrides)
    except Exception as e:  # perform_update already swallows; belt & braces
        result = {"success": False, "status": "error", "error": str(e)}
    task = task_registry.get_task(TASK_ID)
    task.extra_data = {"result": result}
    if result.get("success"):
        task_registry.complete_task(
            TASK_ID,
            message=f"VPMU {result.get('to_version') or ''} installed".strip(),
            extra_data={"result": result},
        )
    elif result.get("status") == "deferred":
        task.status = "deferred"
        task.message = result.get("error") or "Close Visual Pinball X, then try again."
        task.error = None
        task.end_time = time.time()
    else:
        task_registry.fail_task(
            TASK_ID, result.get("error") or "VPMU update failed."
        )
