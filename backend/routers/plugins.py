"""Plugin list / add / remove endpoints (``/api/plugins``).

The Tools page drives everything from here:

- ``GET /api/plugins`` — the effective plugin list (bundled
  manifests + published catalog + the user's install state), in
  display order.  Opening the page triggers the throttled catalog
  check first (cached, silent on failure — see
  :mod:`backend.plugins.catalog`).
- ``POST /api/plugins/catalog/check`` — force a catalog check now.
- ``POST /api/plugins/{id}/add`` / ``POST /api/plugins/{id}/remove``
  — record an install-state change.  In phase 1 every plugin ships
  bundled with the app, so add/remove flips the recorded state (the
  card appears/disappears and the plugin's API routes start/stop
  answering).  Removing a plugin NEVER deletes its data — kept
  packages, backups and settings all stay on disk; only the state
  entry changes.  A catalog plugin that is not bundled with this
  build cannot be added yet, and the endpoint says so plainly.
"""

import logging

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, HTTPException

from backend.plugins import catalog as plugin_catalog
from backend.plugins import registry as plugin_registry
from backend.plugins import state as plugin_state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/plugins", tags=["plugins"])


def _catalog_data():
    info = plugin_catalog.current_catalog()
    return info["catalog"]


def _list_payload():
    return {
        "plugins": plugin_registry.list_plugins(catalog_data=_catalog_data()),
        "catalog": plugin_catalog.catalog_info(),
    }


@router.get("")
async def list_plugins():
    """The effective plugin list; also runs the throttled catalog check."""
    plugin_catalog.check_for_update()
    return _list_payload()


@router.get("/catalog")
async def get_catalog():
    """Catalog status only (version, source, last check)."""
    return plugin_catalog.catalog_info()


@router.post("/catalog/check")
async def check_catalog_now():
    """Force a catalog check, then return the refreshed list."""
    result = plugin_catalog.check_for_update(force=True)
    payload = _list_payload()
    payload["check_result"] = result
    return payload


def _set_installed(plugin_id, installed):
    entry = plugin_registry.get_plugin(
        plugin_id, catalog_data=_catalog_data()
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown plugin '{plugin_id}'")
    if entry["state"] == "error":
        raise HTTPException(
            status_code=400,
            detail=f"Plugin '{plugin_id}' could not be loaded: {entry['error']}",
        )
    if installed and not entry["bundled"]:
        raise HTTPException(
            status_code=400,
            detail=(
                f"'{entry['name']}' is in the plugin list but is not "
                "bundled with this version of VPX Manager, so it "
                "cannot be installed yet."
            ),
        )
    if installed and not entry["compatible"]:
        raise HTTPException(
            status_code=400,
            detail=(
                f"'{entry['name']}' needs VPX Manager "
                f"{entry['min_manager_version']} or newer."
            ),
        )
    try:
        plugin_state.set_installed(plugin_id, installed)
    except OSError as e:
        logger.warning(f"plugins: could not record state change: {e}")
        raise HTTPException(
            status_code=500, detail="Could not save the plugin state."
        )
    updated = plugin_registry.get_plugin(
        plugin_id, catalog_data=_catalog_data()
    )
    return {
        "success": True,
        "plugin": updated,
        # Removal flips state only; the plugin's files and data are
        # never touched.  Say so, so the UI can reassure the user.
        "data_preserved": True,
    }


@router.post("/{plugin_id}/add")
async def add_plugin(plugin_id: str):
    return _set_installed(plugin_id, True)


@router.post("/{plugin_id}/remove")
async def remove_plugin(plugin_id: str):
    return _set_installed(plugin_id, False)
