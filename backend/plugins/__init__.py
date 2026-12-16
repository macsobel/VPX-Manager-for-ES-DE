"""Plugin system for the VPX Manager Tools page.

Every tool on the Tools page is a *plugin*: a self-contained unit
with its own card on the page and its own corner of the backend API,
registered through a manifest (the plugin contract) instead of being
hard-wired into one big page.  This package owns the machinery:

- :mod:`backend.plugins.registry` — discovers and validates the
  bundled plugin manifests under ``backend/plugins/bundled/<id>/``,
  merges them with the published catalog and the user's install
  state into the effective plugin list, and answers route-gating
  questions ("which removed plugin owns this API path?").
- :mod:`backend.plugins.state` — the user's per-plugin install
  state (``plugins_state.json`` in the support directory).
- :mod:`backend.plugins.catalog` — the published plugin catalog
  (``plugins_catalog.json`` in this package, mirrored on the
  project's GitHub ``main`` branch), checked when the Tools page is
  opened, cached, and silent on failure — the same live-data pattern
  as the Spike set database.

Phase-1 honesty note: in this phase every plugin *ships bundled
with the app* — the frozen (PyInstaller) build cannot load new code
at runtime, and this package does not pretend otherwise.  Add/remove
therefore manages *install state*: whether the plugin's card appears
on the Tools page and whether its API routes answer (a removed
plugin's routes return 404).  Removing a plugin never deletes the
plugin's data (kept packages, backups, settings) — only its state
entry changes.  The manifest and catalog formats are designed so a
later phase can publish *downloadable* plugin packages against the
exact same contract, page, and state machinery without rework.
"""
