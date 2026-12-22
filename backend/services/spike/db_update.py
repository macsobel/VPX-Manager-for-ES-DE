"""Live update check for the Spike ROM-set database (``sets_db``).

The set database is published as two files in this project's GitHub
repository: a small manifest (``sets_db.manifest.json``) carrying the
new database's version, byte size and SHA-256, and the data file
itself (``sets_db.json``).  The database version *is* a date —
``db_version``, the ``YYYY-MM-DD`` upstream snapshot date — so version
comparisons are plain date-string comparisons.

Once a day (and on demand from the Tools page) the app fetches the
manifest and compares its ``db_version`` against the database in use:

- manifest older  -> ``"current"`` (an older date is never adopted;
  there is no rollback);
- manifest newer  -> download the data file and adopt it, but only
  after its size and SHA-256 match the manifest, the loader's own
  strict validation passes, and the downloaded database's
  ``db_version`` equals the manifest's;
- manifest equal  -> a same-day republication is possible, so compare
  the manifest SHA-256 against the hash of the in-use database file
  (the downloaded copy when one is in use, else the bundled file):
  identical means ``"current"``, different means fetch, verify and
  adopt as above.  The hash is an internal detail only — the UI shows
  just the date.

Safety rules:

- Nothing here ever raises into a caller: every failure is logged and
  reported as the ``"error"`` result, and nothing is adopted.
- Downloads only ever come from ``raw.githubusercontent.com`` over
  https; the URL is validated before fetching, every redirect
  target is validated before it is followed, and the final URL
  after any redirect is re-validated before any bytes are read.
- Reads are capped (manifest 64 KiB, data 16 MiB) and the fetch
  timeout is short, so a dead or hostile network cannot stall or
  exhaust the app.
- Adoption is atomic: the verified bytes are written to a temp file
  in the support directory and ``os.replace``d onto the downloaded
  database path the loader reads.
- Checks are throttled to once per :data:`CHECK_INTERVAL_SECONDS`
  via a small state file in the support directory; the attempt time
  is recorded *before* fetching, so a dead network is not retried on
  every operation.  ``force=True`` (the Tools page "Check now"
  button) bypasses the throttle — it is the same code path the
  automatic startup check uses.
- Set ``VPX_MANAGER_DISABLE_SETS_DB_UPDATES=1`` to disable checks
  entirely (result ``"disabled"``).
"""

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from . import sets_db

logger = logging.getLogger(__name__)

__all__ = [
    "DB_BASE_URL",
    "DB_DATA_URL",
    "DB_MANIFEST_URL",
    "CHECK_INTERVAL_SECONDS",
    "FETCH_TIMEOUT",
    "MAX_DB_BYTES",
    "MAX_MANIFEST_BYTES",
    "STATE_FILENAME",
    "check_for_update",
    "maybe_check_for_update",
    "current_db_info",
    "validate_url",
]

# ── Published locations ─────────────────────────────────────────────

DB_BASE_URL = (
    "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE"
    "/main/backend/services/spike"
)
DB_DATA_URL = DB_BASE_URL + "/sets_db.json"
DB_MANIFEST_URL = DB_BASE_URL + "/sets_db.manifest.json"

_ALLOWED_HOST = "raw.githubusercontent.com"

# ── Limits / cadence ────────────────────────────────────────────────

CHECK_INTERVAL_SECONDS = 24 * 3600
FETCH_TIMEOUT = 5  # seconds, per fetch
MAX_DB_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024

STATE_FILENAME = "sets_db_update.json"

_DISABLE_ENV = "VPX_MANAGER_DISABLE_SETS_DB_UPDATES"

_HEX_DIGITS = frozenset("0123456789abcdef")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── Small helpers ───────────────────────────────────────────────────


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _field(obj, name):
    """``obj[name]`` for dicts, ``obj.name`` for objects, else None."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _valid_date_string(value):
    """True for a real calendar date in strict YYYY-MM-DD form."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _db_version_of(db):
    """The database's version date, from a SetsDatabase-like object.

    The loader exposes ``db_version`` directly; the payload's version
    dict (``db_version``, falling back to its ``generated`` snapshot
    date) is accepted as well.
    """
    version = _field(db, "db_version")
    if _valid_date_string(version):
        return version
    version_dict = _field(db, "version")
    for key in ("db_version", "generated"):
        version = _field(version_dict, key)
        if _valid_date_string(version):
            return version
    return None


def _resolve_support_dir(support_dir):
    if support_dir is not None:
        return Path(support_dir)
    return Path(sets_db.default_support_dir())


def validate_url(url):
    """Only https URLs on the publishing host may ever be fetched."""
    parts = urllib.parse.urlparse(str(url))
    if parts.scheme != "https" or parts.hostname != _ALLOWED_HOST:
        raise ValueError(f"refusing to fetch non-published URL: {url!r}")
    return str(url)


# Internal alias (tests and callers may use either name).
_validate_url = validate_url


# ── Update state file ───────────────────────────────────────────────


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
        dir=str(support_dir), prefix=".sets_db_update.", suffix=".tmp"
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
        logger.warning(f"sets-db update: could not write state file: {e}")


# ── Fetching ────────────────────────────────────────────────────────


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects away from the publishing host before following.

    urllib follows redirects automatically, so without this handler a
    redirect could steer a fetch to an arbitrary origin and the
    request would already have been made by the time the final URL
    is re-validated.  Every redirect target goes through
    :func:`validate_url` first; a target that is not https on the
    publishing host aborts the fetch with that error instead of
    being followed.  Mirrors the plugin catalog fetch, which follows
    the same safety rules.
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
            url, headers={"User-Agent": "VPX-Manager sets-db update check"}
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


# ── Manifest validation ─────────────────────────────────────────────


def _validate_manifest(raw):
    """Parse and strictly validate manifest bytes.

    Returns ``{"db_version", "sha256", "size"}`` or raises ValueError.
    ``db_version`` may sit at the top level or inside the ``version``
    object (as its ``db_version`` or ``generated`` date).
    """
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise ValueError(f"manifest is not valid JSON: {e}") from e
    if not isinstance(manifest, dict):
        raise ValueError("manifest is not a JSON object")
    if not _is_int(manifest.get("format_version")) or manifest["format_version"] != 3:
        raise ValueError("manifest format_version is not 3")
    db_version = manifest.get("db_version")
    if not _valid_date_string(db_version):
        version = manifest.get("version")
        db_version = None
        if isinstance(version, dict):
            for key in ("db_version", "generated"):
                if _valid_date_string(version.get(key)):
                    db_version = version[key]
                    break
    if not _valid_date_string(db_version):
        raise ValueError("manifest db_version is not a YYYY-MM-DD date")
    sha256 = manifest.get("sha256")
    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(ch not in _HEX_DIGITS for ch in sha256)
    ):
        raise ValueError("manifest sha256 is not a lowercase hex digest")
    size = manifest.get("size")
    if not _is_int(size) or size < 0 or size > MAX_DB_BYTES:
        raise ValueError("manifest size is out of range")
    if manifest.get("data_file") != "sets_db.json":
        raise ValueError("manifest data_file is not sets_db.json")
    return {"db_version": db_version, "sha256": sha256, "size": size}


# ── The check ───────────────────────────────────────────────────────


def _updates_disabled():
    return os.environ.get(_DISABLE_ENV, "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _in_use_database(support_dir):
    """The SetsDatabase in use, or None when it cannot be loaded."""
    try:
        return sets_db.load_database(support_dir)
    except Exception:
        return None


def _in_use_file_sha256(support_dir, db):
    """SHA-256 of the database file actually in use.

    That is the downloaded copy when the in-use database's source is
    ``"downloaded"``, else the bundled file.  Raises on any problem.
    """
    if _field(db, "source") == "downloaded":
        path = Path(sets_db.downloaded_path(support_dir))
    else:
        bundled_path = getattr(sets_db, "bundled_path", None)
        if not callable(bundled_path):
            raise ValueError("loader does not expose the bundled path")
        path = Path(bundled_path())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _adopt(support_dir, raw):
    """Atomically place verified bytes at the downloaded-db path."""
    target = Path(sets_db.downloaded_path(support_dir))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=".sets_db.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _fetch_verify_adopt(support_dir, manifest, opener, in_use=None):
    """Download, fully verify and atomically adopt the data file.

    Returns True if adopted, or False if the downloaded payload's data
    section is identical to ``in_use`` (so the loader would ignore it).
    """
    raw = _fetch(DB_DATA_URL, MAX_DB_BYTES, opener=opener)
    if len(raw) != manifest["size"]:
        raise ValueError("downloaded database size does not match manifest")
    if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
        raise ValueError("downloaded database sha256 does not match manifest")
    parsed = sets_db.parse_database_bytes(raw, "downloaded")
    if _db_version_of(parsed) != manifest["db_version"]:
        raise ValueError("downloaded database db_version does not match manifest")
    in_use_data = _field(in_use, "data")
    if (
        in_use_data is not None
        and _field(parsed, "data") == in_use_data
    ):
        return False
    _adopt(support_dir, raw)
    return True


_run_lock = threading.Lock()


def check_for_update(support_dir=None, now=None, opener=None, force=False):
    """Check once for a newer published set database.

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
        logger.warning(f"sets-db update check failed unexpectedly: {e}")
        return "error"


def _check_for_update_locked(support_dir=None, now=None, opener=None, force=False):
    support_dir = _resolve_support_dir(support_dir)
    now = float(time.time() if now is None else now)

    state = _read_state(support_dir)
    if not force:
        last_check = state.get("last_check")
        if _is_number(last_check) and now - float(last_check) < CHECK_INTERVAL_SECONDS:
            return "throttled"

    # Record the attempt up front: a failed check throttles too.
    state["last_check"] = now
    _record_state(support_dir, state)

    try:
        manifest = _validate_manifest(
            _fetch(DB_MANIFEST_URL, MAX_MANIFEST_BYTES, opener=opener)
        )
        in_use = _in_use_database(support_dir)
        in_use_version = _db_version_of(in_use)

        if in_use_version is not None and manifest["db_version"] < in_use_version:
            # Never adopt an older date: no rollback.
            return "current"
        if in_use_version is not None and manifest["db_version"] == in_use_version:
            # Same date: only a republication (different bytes for
            # the in-use file) justifies a download.
            if _in_use_file_sha256(support_dir, in_use) == manifest["sha256"]:
                return "current"
        adopted = _fetch_verify_adopt(support_dir, manifest, opener, in_use=in_use)
        if not adopted:
            return "current"
    except Exception as e:
        logger.warning(f"sets-db update check failed: {e}")
        return "error"

    state["adopted_version"] = manifest["db_version"]
    state["last_check"] = now
    _record_state(support_dir, state)
    logger.info(
        f"sets-db update: adopted database version {manifest['db_version']}"
    )
    return "updated"


# ── Fire-and-forget startup wrapper ─────────────────────────────────

_check_lock = threading.Lock()
_check_thread = None


def maybe_check_for_update():
    """Start the daily check on a daemon thread, unless one is running.

    Returns the started thread, or None when a check is already in
    flight (or the thread could not be started).  Returns immediately.
    """
    global _check_thread
    try:
        with _check_lock:
            if _check_thread is not None and _check_thread.is_alive():
                return None
            thread = threading.Thread(
                target=_run_check,
                name="sets-db-update-check",
                daemon=True,
            )
            _check_thread = thread
            thread.start()
            return thread
    except Exception as e:
        logger.warning(f"sets-db update: could not start check thread: {e}")
        return None


def _run_check():
    try:
        check_for_update()
    except Exception as e:  # check_for_update already swallows; belt & braces
        logger.warning(f"sets-db update check thread failed: {e}")


# ── Status display ──────────────────────────────────────────────────


def current_db_info(support_dir=None):
    """Status of the set database in use, for display.  Never raises.

    Keys: ``db_version`` (the ``YYYY-MM-DD`` version date, or None),
    ``source`` (``"bundled"`` or ``"downloaded"``), ``version`` (the
    loader's version dict, or None), ``upstream_repo`` /
    ``upstream_commit`` (the source stamp), ``last_check`` /
    ``last_check_iso`` from the update state file, and
    ``waiting_sets`` (the union of the loaded database's skipped sets
    and quarantine entries, deduped by set name, each with the sources
    it came from).
    """
    info = {
        "db_version": None,
        "source": "bundled",
        "version": None,
        "upstream_repo": None,
        "upstream_commit": None,
        "last_check": None,
        "last_check_iso": None,
        "waiting_sets": [],
    }
    try:
        support_dir = _resolve_support_dir(support_dir)
        last_check = _read_state(support_dir).get("last_check")
        if _is_number(last_check):
            info["last_check"] = float(last_check)
            info["last_check_iso"] = datetime.fromtimestamp(
                float(last_check), tz=timezone.utc
            ).isoformat()
    except Exception:
        pass
    try:
        db = sets_db.load_database(support_dir)
        info["db_version"] = _db_version_of(db)
        source = _field(db, "source")
        if source in ("bundled", "downloaded"):
            info["source"] = source
        version = _field(db, "version")
        if isinstance(version, (dict, str)):
            info["version"] = version
        upstream = _field(db, "upstream")
        for key, aliases in (
            ("upstream_repo", ("upstream_repo", "repo")),
            ("upstream_commit", ("upstream_commit", "commit")),
        ):
            value = None
            for source_obj in (version, upstream, db):
                for alias in aliases:
                    value = _field(source_obj, alias)
                    if isinstance(value, str):
                        break
                if isinstance(value, str):
                    break
                value = None
            if isinstance(value, str):
                info[key] = value
        by_name = {}
        for attr, source_name in (
            ("skipped_sets", "skipped"),
            ("quarantine", "quarantine"),
        ):
            for record in _field(db, attr) or []:
                name = _field(record, "set")
                if isinstance(name, str) and name:
                    by_name.setdefault(name, set()).add(source_name)
        info["waiting_sets"] = [
            {"set": name, "sources": sorted(sources)}
            for name, sources in sorted(by_name.items())
        ]
    except Exception as e:
        logger.warning(f"sets-db status unavailable: {e}")
    return info
