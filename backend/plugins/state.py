"""Per-user plugin install state.

Install state lives in ``plugins_state.json`` in the app support
directory — deliberately a tiny standalone file, like the other
per-feature state files (``sets_db_update.json``,
``vpmu-setup-state.json``), so plugin add/remove never has to touch
the main app config.

Shape::

    {"version": 1,
     "plugins": {"nvram": {"installed": false, "changed_at": 1765900000.0}}}

Only *overrides* are recorded.  A bundled plugin with no entry is
installed (the phase-1 default: every tool ships pre-installed);
a catalog-only plugin with no entry is not installed.  Changing
state writes ONLY this file — a plugin's own data (kept packages,
backups, settings, its slice of the app config) is never deleted
or modified by add/remove.

Reads are cached in memory keyed by the state file's mtime, so the
route-gating check in :mod:`backend.plugins.registry` stays cheap
on every API request.  Nothing here raises into a caller: an
unreadable or corrupt state file simply means "no overrides".
"""

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "STATE_FILENAME",
    "STATE_VERSION",
    "installed_overrides",
    "set_installed",
    "resolve_support_dir",
]

STATE_FILENAME = "plugins_state.json"
STATE_VERSION = 1

_lock = threading.Lock()
_cache = {"path": None, "stat_key": None, "overrides": {}}


def _stat_key(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def resolve_support_dir(support_dir=None):
    """The support directory: the argument, else the app default."""
    if support_dir is not None:
        return Path(support_dir)
    from backend.core.config import APP_SUPPORT_DIR

    return Path(APP_SUPPORT_DIR)


def _state_path(support_dir):
    return resolve_support_dir(support_dir) / STATE_FILENAME


def _read_overrides(path):
    """The recorded ``{plugin_id: installed_bool}`` map; {} on any problem."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        plugins = data.get("plugins") if isinstance(data, dict) else None
        if not isinstance(plugins, dict):
            return {}
        overrides = {}
        for plugin_id, entry in plugins.items():
            if isinstance(entry, dict) and isinstance(entry.get("installed"), bool):
                overrides[str(plugin_id)] = entry["installed"]
        return overrides
    except Exception:
        return {}


def installed_overrides(support_dir=None):
    """The recorded install overrides, stat-cached.  Never raises."""
    path = _state_path(support_dir)
    with _lock:
        key = _stat_key(path)
        if _cache["path"] == str(path) and _cache["stat_key"] == key:
            return dict(_cache["overrides"])
        overrides = _read_overrides(path) if key is not None else {}
        _cache.update({"path": str(path), "stat_key": key, "overrides": overrides})
        return dict(overrides)


def _write_state_file(support_dir, plugins_map):
    """Atomically write the full state document (temp file + replace)."""
    support_dir = Path(support_dir)
    support_dir.mkdir(parents=True, exist_ok=True)
    payload = {"version": STATE_VERSION, "plugins": plugins_map}
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support_dir), prefix=".plugins_state.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp_name, _state_path(support_dir))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def set_installed(plugin_id, installed, support_dir=None, now=None):
    """Record an add/remove decision and return the new overrides map.

    Only the state file changes — no plugin data is touched.  Raises
    OSError if the state file cannot be written (callers in the API
    layer turn that into an error response; the in-memory cache is
    left untouched in that case).
    """
    support_dir = resolve_support_dir(support_dir)
    path = _state_path(support_dir)
    with _lock:
        existing = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("plugins"), dict):
                existing = data["plugins"]
        except Exception:
            existing = {}
        plugins_map = dict(existing)
        plugins_map[str(plugin_id)] = {
            "installed": bool(installed),
            "changed_at": float(time.time() if now is None else now),
        }
        _write_state_file(support_dir, plugins_map)
        overrides = _read_overrides(path)
        _cache.update(
            {"path": str(path), "stat_key": _stat_key(path), "overrides": overrides}
        )
        return dict(overrides)
