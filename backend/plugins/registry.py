"""Plugin registry: manifest discovery, validation, effective list.

The plugin contract is a JSON manifest — one per plugin, at
``backend/plugins/bundled/<id>/plugin.json`` for the plugins that
ship with the app::

    {
      "id": "stern-spike-2",            // slug, unique
      "name": "Stern Spike 2",          // shown on the card / list
      "description": "...",             // shown on the card / list
      "version": "1.0.0",               // the plugin's own version
      "min_manager_version": "80",      // oldest manager that can run it
      "platforms": null,                // null = everywhere, else a
                                        // list of "darwin"/"linux"/"windows"
      "order": 80,                      // Tools-page display order
      "card": "stern-spike-2",          // frontend card key (tools.js)
      "panel": null,                    // optional detail-panel key
      "api_prefixes": ["/api/tools/vpmu", ...],  // routes this plugin owns
      "bundled": true
    }

A later phase can publish downloadable plugin packages against this
exact contract; in phase 1 every manifest describes code that ships
inside the app (see the package docstring for the honesty note).

Discovery is failure-isolated: a missing, unreadable, or invalid
manifest produces an ``"error"`` entry for that plugin directory and
never raises — one broken plugin degrades to an error card on the
Tools page and cannot take down the other plugins or app startup.

Route gating: a *removed* plugin's API prefixes stop answering
(:func:`blocked_plugin_for_path`, wired into the app by main.py as
middleware).  Only prefixes from valid bundled manifests are gated,
and only on a positive record that the plugin was removed — any
uncertainty fails open, exactly as if plugins didn't exist.
"""

import json
import logging
import platform
import re
from pathlib import Path

from . import state as plugin_state

logger = logging.getLogger(__name__)

__all__ = [
    "BUNDLED_DIR",
    "MANIFEST_FILENAME",
    "discover_bundled",
    "validate_manifest",
    "platform_key",
    "platform_visible",
    "manager_compatible",
    "list_plugins",
    "get_plugin",
    "is_installed",
    "blocked_plugin_for_path",
    "plugin_gate_middleware",
]

MANIFEST_FILENAME = "plugin.json"
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_KNOWN_PLATFORMS = frozenset({"darwin", "linux", "windows"})


# ── Manifest validation ─────────────────────────────────────────────


def _version_key(value):
    """A comparable key for a version string, or None if unparseable.

    Versions in this project are plain numbers ("80") or dotted
    numbers ("1.0.0"); compare them as integer tuples.  Anything
    else ("Dev Build") yields None, which callers treat as
    "cannot prove incompatibility" — i.e. compatible.
    """
    if value is None:
        return None
    parts = str(value).strip().split(".")
    key = []
    for part in parts:
        if not part.isdigit():
            return None
        key.append(int(part))
    return tuple(key) if key else None


def _versions_compatible(min_required, manager_version):
    req = _version_key(min_required)
    mgr = _version_key(manager_version)
    if req is None or mgr is None:
        return True
    width = max(len(req), len(mgr))
    return mgr + (0,) * (width - len(mgr)) >= req + (0,) * (width - len(req))


def validate_manifest(data, source="<manifest>"):
    """Validate one manifest document; return the normalized manifest.

    Raises ValueError with a human-readable reason on any problem.
    Normalization fills defaults so downstream code can rely on
    every key being present.
    """
    if not isinstance(data, dict):
        raise ValueError(f"{source}: manifest is not a JSON object")
    plugin_id = data.get("id")
    if not isinstance(plugin_id, str) or not _ID_RE.match(plugin_id):
        raise ValueError(f"{source}: 'id' must be a slug like 'my-plugin'")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{source}: 'name' must be a non-empty string")
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"{source}: 'version' must be a non-empty string")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"{source}: 'description' must be a string")
    min_manager = data.get("min_manager_version", "0")
    if not isinstance(min_manager, (str, int)) or isinstance(min_manager, bool):
        raise ValueError(f"{source}: 'min_manager_version' must be a string")
    platforms = data.get("platforms", None)
    if platforms is not None:
        if not isinstance(platforms, list) or not all(
            isinstance(p, str) and p.lower() in _KNOWN_PLATFORMS for p in platforms
        ):
            raise ValueError(
                f"{source}: 'platforms' must be null or a list drawn from "
                f"{sorted(_KNOWN_PLATFORMS)}"
            )
        platforms = [p.lower() for p in platforms]
    order = data.get("order", 1000)
    if not isinstance(order, int) or isinstance(order, bool):
        raise ValueError(f"{source}: 'order' must be an integer")
    card = data.get("card", plugin_id)
    if not isinstance(card, str) or not card:
        raise ValueError(f"{source}: 'card' must be a non-empty string")
    panel = data.get("panel", None)
    if panel is not None and not isinstance(panel, str):
        raise ValueError(f"{source}: 'panel' must be a string or null")
    prefixes = data.get("api_prefixes", [])
    if not isinstance(prefixes, list) or not all(
        isinstance(p, str)
        and p.startswith("/api/")
        and len(p.rstrip("/")) > len("/api")
        for p in prefixes
    ):
        raise ValueError(
            f"{source}: 'api_prefixes' must be a list of '/api/...' prefixes"
        )
    prefixes = [p.rstrip("/") for p in prefixes]
    return {
        "id": plugin_id,
        "name": name,
        "description": description,
        "version": version,
        "min_manager_version": str(min_manager),
        "platforms": platforms,
        "order": order,
        "card": card,
        "panel": panel,
        "api_prefixes": list(prefixes),
        "bundled": bool(data.get("bundled", True)),
    }


# ── Discovery ───────────────────────────────────────────────────────


def discover_bundled(bundled_dir=None):
    """Load every bundled manifest.

    Returns ``(manifests, errors)``: ``manifests`` maps plugin id to
    its normalized manifest; ``errors`` is a list of
    ``{"id": <directory name>, "error": <reason>}`` for plugin
    directories whose manifest could not be loaded.  Never raises.
    """
    root = Path(bundled_dir) if bundled_dir is not None else BUNDLED_DIR
    manifests = {}
    errors = []
    try:
        plugin_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as e:
        logger.warning(f"plugins: cannot list bundled plugins in {root}: {e}")
        return manifests, errors
    for plugin_dir in plugin_dirs:
        manifest_path = plugin_dir / MANIFEST_FILENAME
        try:
            raw = manifest_path.read_text(encoding="utf-8")
            manifest = validate_manifest(
                json.loads(raw), source=str(manifest_path)
            )
        except Exception as e:
            logger.warning(
                f"plugins: skipping broken plugin in {plugin_dir}: {e}"
            )
            errors.append({"id": plugin_dir.name, "error": str(e)})
            continue
        if manifest["id"] in manifests:
            logger.warning(
                f"plugins: duplicate plugin id {manifest['id']!r} in "
                f"{plugin_dir}; keeping the first"
            )
            errors.append(
                {
                    "id": plugin_dir.name,
                    "error": f"duplicate plugin id {manifest['id']!r}",
                }
            )
            continue
        if manifest["id"] != plugin_dir.name:
            logger.warning(
                f"plugins: manifest id {manifest['id']!r} does not match "
                f"its directory {plugin_dir.name!r}"
            )
        manifests[manifest["id"]] = manifest
    return manifests, errors


# ── Platform / compatibility ────────────────────────────────────────


def platform_key(system=None):
    """The manifest platform key for this (or a named) OS."""
    return (system or platform.system() or "").strip().lower()


def platform_visible(manifest, system=None):
    """Whether a plugin shows on this platform at all."""
    platforms = manifest.get("platforms")
    if not platforms:
        return True
    return platform_key(system) in platforms


def manager_compatible(manifest, manager_version=None):
    """Whether this manager build may run the plugin."""
    if manager_version is None:
        from backend.core.config import VERSION

        manager_version = VERSION
    return _versions_compatible(manifest.get("min_manager_version", "0"),
                                manager_version)


# ── Effective plugin list ───────────────────────────────────────────


def _entry(manifest, *, installed, state_name, catalog_version=None):
    return {
        "id": manifest["id"],
        "name": manifest["name"],
        "description": manifest["description"],
        "version": manifest["version"],
        "min_manager_version": manifest["min_manager_version"],
        "platforms": manifest["platforms"],
        "order": manifest["order"],
        "card": manifest["card"],
        "panel": manifest["panel"],
        "api_prefixes": manifest["api_prefixes"],
        "bundled": manifest["bundled"],
        "installed": installed,
        "state": state_name,
        "error": None,
        "catalog_version": catalog_version,
    }


def list_plugins(support_dir=None, bundled_dir=None, catalog_data=None,
                 system=None, manager_version=None):
    """The effective plugin list for the Tools page, in display order.

    Merges, in order of authority: bundled manifests (what can
    actually run), the published catalog (what exists — it may
    advertise plugins a future release will make downloadable), and
    the user's recorded install overrides.  Never raises.
    """
    manifests, errors = discover_bundled(bundled_dir)
    overrides = plugin_state.installed_overrides(support_dir)

    catalog_by_id = {}
    if isinstance(catalog_data, dict):
        raw_plugins = catalog_data.get("plugins")
        if isinstance(raw_plugins, list):
            for entry in raw_plugins:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    catalog_by_id[entry["id"]] = entry

    plugins = []
    for manifest in manifests.values():
        catalog_entry = catalog_by_id.get(manifest["id"])
        catalog_version = None
        if catalog_entry is not None:
            cv = catalog_entry.get("version")
            if isinstance(cv, str) and cv != manifest["version"]:
                catalog_version = cv
        installed = overrides.get(manifest["id"], True)
        entry = _entry(
            manifest,
            installed=installed,
            state_name="installed" if installed else "available",
            catalog_version=catalog_version,
        )
        entry["platform_visible"] = platform_visible(manifest, system)
        entry["compatible"] = manager_compatible(manifest, manager_version)
        plugins.append(entry)

    # Catalog-only plugins: known to exist, not bundled with this
    # build, so not installed and (in phase 1) not downloadable.
    for plugin_id, entry in catalog_by_id.items():
        if plugin_id in manifests:
            continue
        try:
            manifest = validate_manifest(entry, source="plugin catalog")
        except ValueError as e:
            logger.warning(f"plugins: skipping bad catalog entry: {e}")
            continue
        manifest["bundled"] = False
        out = _entry(manifest, installed=False, state_name="available")
        out["platform_visible"] = platform_visible(manifest, system)
        out["compatible"] = manager_compatible(manifest, manager_version)
        plugins.append(out)

    for err in errors:
        plugins.append(
            {
                "id": err["id"],
                "name": err["id"],
                "description": "",
                "version": None,
                "min_manager_version": "0",
                "platforms": None,
                "order": 10000,
                "card": err["id"],
                "panel": None,
                "api_prefixes": [],
                "bundled": True,
                "installed": False,
                "state": "error",
                "error": err["error"],
                "catalog_version": None,
                "platform_visible": True,
                "compatible": True,
            }
        )

    plugins.sort(key=lambda p: (p["order"], p["name"]))
    return plugins


def get_plugin(plugin_id, **kwargs):
    """One effective plugin entry by id, or None."""
    for entry in list_plugins(**kwargs):
        if entry["id"] == plugin_id:
            return entry
    return None


def is_installed(plugin_id, support_dir=None, bundled_dir=None):
    """Whether a plugin is installed.  Fails open (True) on any doubt,
    except for a positively recorded removal."""
    try:
        manifests, _errors = discover_bundled(bundled_dir)
        if plugin_id not in manifests:
            return False
        overrides = plugin_state.installed_overrides(support_dir)
        return overrides.get(plugin_id, True)
    except Exception:
        return True


# ── Route gating ────────────────────────────────────────────────────


def blocked_plugin_for_path(path, support_dir=None, bundled_dir=None):
    """The id of the *removed* plugin owning ``path``, else None.

    Longest-prefix match over the api_prefixes of valid bundled
    manifests.  Only a positively recorded removal blocks; unknown
    paths and unreadable state fail open.
    """
    if not path or not path.startswith("/api/"):
        return None
    try:
        manifests, _errors = discover_bundled(bundled_dir)
        overrides = plugin_state.installed_overrides(support_dir)
    except Exception:
        return None
    best = None
    for manifest in manifests.values():
        for prefix in manifest["api_prefixes"]:
            if path == prefix or path.startswith(prefix + "/"):
                if best is None or len(prefix) > len(best[0]):
                    best = (prefix, manifest["id"])
    if best is None:
        return None
    return None if overrides.get(best[1], True) else best[1]


async def plugin_gate_middleware(request, call_next):
    """Starlette middleware: 404 for a removed plugin's API routes.

    Wired into the app in main.py.  Kept here (not in main.py) so
    tests exercise the exact function the app runs.
    """
    blocked = blocked_plugin_for_path(request.url.path)
    if blocked is not None:
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=404,
            content={
                "detail": f"Not found (plugin '{blocked}' is not installed)"
            },
        )
    return await call_next(request)
