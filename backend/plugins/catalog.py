"""Live check for the published plugin catalog.

The catalog is published as two files in this project's GitHub
repository: a small manifest (``plugins_catalog.manifest.json``)
carrying the catalog's version, byte size and SHA-256, and the data
file itself (``plugins_catalog.json``) listing every plugin in the
official list — in phase 1, exactly the bundled plugins (see
``regen_catalog.py``).  The catalog version *is* a date —
``catalog_version``, ``YYYY-MM-DD`` — so version comparisons are
plain date-string comparisons.

The Tools page triggers a check when it is opened.  The check is
throttled (a few hours, via a small state file in the support
directory) and follows the same safety rules as the Spike set
database check (:mod:`backend.services.spike.db_update`):

- Nothing here ever raises into a caller: every failure is logged
  and reported as the ``"error"`` result, and nothing is adopted.
- Downloads only ever come from ``raw.githubusercontent.com`` over
  https; the URL is validated before fetching, every redirect
  target is validated before it is followed, and the final URL
  after any redirect is re-validated before any bytes are read.
- Reads are capped (manifest 64 KiB, data 256 KiB) and the fetch
  timeout is short, so a dead or hostile network cannot stall or
  exhaust the app.
- A newer catalog is adopted only after its size and SHA-256 match
  the manifest, its structure validates, and its ``catalog_version``
  equals the manifest's.  Adoption is atomic (temp file +
  ``os.replace``) onto the downloaded-catalog path in the support
  directory; the bundled catalog remains the fallback.
- The attempt time is recorded *before* fetching, so a dead network
  is not retried on every page open.  ``force=True`` bypasses the
  throttle.
- Set ``VPX_MANAGER_DISABLE_PLUGIN_CATALOG_UPDATES=1`` to disable
  checks entirely (result ``"disabled"``).
"""

import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "CATALOG_BASE_URL",
    "CATALOG_DATA_URL",
    "CATALOG_MANIFEST_URL",
    "CHECK_INTERVAL_SECONDS",
    "FETCH_TIMEOUT",
    "STATE_FILENAME",
    "DOWNLOADED_FILENAME",
    "BUNDLED_CATALOG_PATH",
    "check_for_update",
    "current_catalog",
    "catalog_info",
    "validate_url",
    "validate_catalog",
]

# ── Published locations ─────────────────────────────────────────────

CATALOG_BASE_URL = (
    "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE"
    "/main/backend/plugins"
)
CATALOG_DATA_URL = CATALOG_BASE_URL + "/plugins_catalog.json"
CATALOG_MANIFEST_URL = CATALOG_BASE_URL + "/plugins_catalog.manifest.json"

_ALLOWED_HOST = "raw.githubusercontent.com"

# ── Limits / cadence ────────────────────────────────────────────────

CHECK_INTERVAL_SECONDS = 4 * 3600
FETCH_TIMEOUT = 5  # seconds, per fetch
MAX_CATALOG_BYTES = 256 * 1024
MAX_MANIFEST_BYTES = 64 * 1024

STATE_FILENAME = "plugins_catalog_check.json"
DOWNLOADED_FILENAME = "plugins_catalog.json"

BUNDLED_CATALOG_PATH = Path(__file__).resolve().parent / "plugins_catalog.json"

_DISABLE_ENV = "VPX_MANAGER_DISABLE_PLUGIN_CATALOG_UPDATES"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HEX_DIGITS = frozenset("0123456789abcdef")

_run_lock = threading.Lock()


# ── Small helpers ───────────────────────────────────────────────────


def _resolve_support_dir(support_dir):
    if support_dir is not None:
        return Path(support_dir)
    from backend.core.config import APP_SUPPORT_DIR

    return Path(APP_SUPPORT_DIR)


def validate_url(url):
    """Only https URLs on the publishing host may ever be fetched."""
    parts = urllib.parse.urlparse(str(url))
    if parts.scheme != "https" or parts.hostname != _ALLOWED_HOST:
        raise ValueError(f"refusing to fetch non-published URL: {url!r}")
    return str(url)


def _valid_date_string(value):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


# ── Check state file ────────────────────────────────────────────────


def _state_path(support_dir):
    return Path(support_dir) / STATE_FILENAME


def _read_state(support_dir):
    """The persisted check state; ``{}`` when absent or unreadable."""
    try:
        raw = _state_path(support_dir).read_text(encoding="utf-8")
        state = json.loads(raw)
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def _write_state(support_dir, state):
    support_dir = Path(support_dir)
    support_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support_dir), prefix=".plugins_catalog_check.", suffix=".tmp"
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


def _record_state(support_dir, state):
    """Best-effort state write: a state failure never fails a check."""
    try:
        _write_state(support_dir, state)
    except Exception as e:
        logger.warning(f"plugin catalog: could not write state file: {e}")


# ── Fetching ────────────────────────────────────────────────────────


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects away from the publishing host before following.

    urllib follows redirects automatically, so without this handler a
    redirect could steer a fetch to an arbitrary origin and the
    request would already have been made by the time the final URL
    is re-validated.  Every redirect target goes through
    :func:`validate_url` first; a target that is not https on the
    publishing host aborts the fetch with that error instead of
    being followed.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener():
    """The urllib opener used for real fetches (validating redirects)."""
    return urllib.request.build_opener(_ValidatingRedirectHandler())


def _fetch(url, cap, opener=None, timeout=FETCH_TIMEOUT):
    """Fetch ``url`` returning at most ``cap`` bytes (else raise).

    ``opener`` is the test seam: a callable ``opener(url, timeout)``
    returning the response bytes (a file-like object with ``read()``
    is also accepted).  Without an opener, urllib is used with the
    validating redirect handler, and the final URL after redirects
    is re-validated before reading.
    """
    validate_url(url)
    if opener is not None:
        result = opener(url, timeout)
        if hasattr(result, "read"):
            geturl = getattr(result, "geturl", None)
            if callable(geturl):
                validate_url(geturl())
            data = result.read(cap + 1)
        else:
            data = result
    else:
        request = urllib.request.Request(
            url, headers={"User-Agent": "VPX-Manager plugin catalog check"}
        )
        with _default_opener().open(request, timeout=timeout) as response:
            validate_url(response.geturl())
            data = response.read(cap + 1)
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError(f"fetch of {url} did not return bytes")
    data = bytes(data)
    if len(data) > cap:
        raise ValueError(f"fetch of {url} exceeds {cap} byte cap")
    return data


# ── Validation ──────────────────────────────────────────────────────


def validate_manifest(raw):
    """Parse and validate catalog-manifest bytes.

    Returns ``{"catalog_version", "sha256", "size"}`` or raises
    ValueError.
    """
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise ValueError(f"catalog manifest is not valid JSON: {e}")
    if not isinstance(doc, dict):
        raise ValueError("catalog manifest is not a JSON object")
    version = doc.get("catalog_version")
    if not _valid_date_string(version):
        raise ValueError("catalog manifest has no valid 'catalog_version'")
    sha = doc.get("sha256")
    if (
        not isinstance(sha, str)
        or len(sha) != 64
        or any(c not in _HEX_DIGITS for c in sha.lower())
    ):
        raise ValueError("catalog manifest has no valid 'sha256'")
    size = doc.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("catalog manifest has no valid 'size'")
    return {"catalog_version": version, "sha256": sha.lower(), "size": size}


def validate_catalog(raw):
    """Parse and validate catalog data bytes; return the catalog dict.

    Strict about the envelope (object with a date ``catalog_version``
    and a ``plugins`` list); individual malformed plugin entries are
    skipped by the registry when it consumes the catalog, so one bad
    entry cannot hide the rest of the list.
    """
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise ValueError(f"plugin catalog is not valid JSON: {e}")
    if not isinstance(doc, dict):
        raise ValueError("plugin catalog is not a JSON object")
    if not _valid_date_string(doc.get("catalog_version")):
        raise ValueError("plugin catalog has no valid 'catalog_version'")
    if not isinstance(doc.get("plugins"), list):
        raise ValueError("plugin catalog 'plugins' is not a list")
    return doc


# ── The in-use catalog ──────────────────────────────────────────────


def _downloaded_path(support_dir):
    return Path(support_dir) / DOWNLOADED_FILENAME


def _load_catalog_file(path):
    try:
        return validate_catalog(Path(path).read_bytes())
    except Exception:
        return None


def current_catalog(support_dir=None):
    """The catalog in use: the downloaded copy when valid and not older
    than the bundled copy, else bundled.

    Returns ``{"catalog": <dict or None>, "source": "downloaded" |
    "bundled", "catalog_version": <date str or None>}``.  Never raises.
    """
    support_dir = _resolve_support_dir(support_dir)
    downloaded = _load_catalog_file(_downloaded_path(support_dir))
    bundled = _load_catalog_file(BUNDLED_CATALOG_PATH)
    if downloaded is not None and (
        bundled is None
        or downloaded["catalog_version"] >= bundled["catalog_version"]
    ):
        return {
            "catalog": downloaded,
            "source": "downloaded",
            "catalog_version": downloaded["catalog_version"],
        }
    if bundled is not None:
        return {
            "catalog": bundled,
            "source": "bundled",
            "catalog_version": bundled["catalog_version"],
        }
    return {"catalog": None, "source": "bundled", "catalog_version": None}


def catalog_info(support_dir=None):
    """Catalog status for display: version, source, last check.  Never raises."""
    support_dir = _resolve_support_dir(support_dir)
    info = current_catalog(support_dir)
    state = _read_state(support_dir)
    last = state.get("last_check")
    info["last_check"] = (
        last
        if isinstance(last, (int, float))
        and not isinstance(last, bool)
        and math.isfinite(last)
        else None
    )
    info["last_result"] = state.get("last_result")
    info["disabled"] = _updates_disabled()
    return info


# ── The check ───────────────────────────────────────────────────────


def _updates_disabled():
    return os.environ.get(_DISABLE_ENV, "").strip() in ("1", "true", "yes")


def _adopt(support_dir, raw):
    """Atomically install verified catalog bytes as the downloaded copy."""
    support_dir = Path(support_dir)
    support_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support_dir), prefix=".plugins_catalog.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_name, _downloaded_path(support_dir))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def check_for_update(support_dir=None, now=None, opener=None, force=False):
    """Check once for a newer published plugin catalog.

    Returns one of ``"disabled"``, ``"throttled"``, ``"current"``,
    ``"updated"`` or ``"error"``.  Never raises.
    """
    try:
        if _updates_disabled():
            return "disabled"
        with _run_lock:
            return _check_for_update_locked(
                support_dir=support_dir, now=now, opener=opener, force=force
            )
    except Exception as e:  # last-resort guard: never raise into callers
        logger.warning(f"plugin catalog check failed unexpectedly: {e}")
        return "error"


def _check_for_update_locked(support_dir=None, now=None, opener=None,
                             force=False):
    support_dir = _resolve_support_dir(support_dir)
    now = float(time.time() if now is None else now)
    state = _read_state(support_dir)
    last_check = state.get("last_check")
    if (
        not force
        and isinstance(last_check, (int, float))
        and not isinstance(last_check, bool)
        and math.isfinite(last_check)
        and 0 <= now - float(last_check) < CHECK_INTERVAL_SECONDS
    ):
        return "throttled"

    # Record the attempt *before* fetching, so a dead network is not
    # retried on every Tools-page open.
    state["last_check"] = now
    _record_state(support_dir, state)

    result = _fetch_verify_adopt(support_dir, opener)
    state["last_result"] = result
    _record_state(support_dir, state)
    return result


def _fetch_verify_adopt(support_dir, opener):
    try:
        manifest = validate_manifest(
            _fetch(CATALOG_MANIFEST_URL, MAX_MANIFEST_BYTES, opener=opener)
        )
        in_use = current_catalog(support_dir)
        in_use_version = in_use["catalog_version"]
        if in_use_version is not None:
            if manifest["catalog_version"] < in_use_version:
                return "current"  # an older catalog is never adopted
            if manifest["catalog_version"] == in_use_version:
                # Same-day republication is possible: compare hashes.
                downloaded = _downloaded_path(support_dir)
                in_use_path = (
                    downloaded if in_use["source"] == "downloaded"
                    else BUNDLED_CATALOG_PATH
                )
                try:
                    current_sha = hashlib.sha256(
                        Path(in_use_path).read_bytes()
                    ).hexdigest()
                except OSError:
                    current_sha = None
                if current_sha == manifest["sha256"]:
                    return "current"
        raw = _fetch(CATALOG_DATA_URL, MAX_CATALOG_BYTES, opener=opener)
        if len(raw) != manifest["size"]:
            raise ValueError("plugin catalog size does not match its manifest")
        if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
            raise ValueError("plugin catalog SHA-256 does not match its manifest")
        catalog = validate_catalog(raw)
        if catalog["catalog_version"] != manifest["catalog_version"]:
            raise ValueError(
                "plugin catalog version does not match its manifest"
            )
        _adopt(support_dir, raw)
        return "updated"
    except Exception as e:
        logger.warning(f"plugin catalog check failed: {e}")
        return "error"
