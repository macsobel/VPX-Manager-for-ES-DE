"""Tests for the Tools-page plugin system (backend/plugins).

Covers the plugin contract (manifest validation + failure-isolated
discovery), the published catalog (bundled copy, verified live check
with a fake fetcher), install-state persistence, add/remove through
the API (including that removal preserves plugin data), route
gating for removed plugins, and a per-plugin smoke check that every
migrated tool's status endpoint still answers.
"""

import hashlib
import http.client
import io
import json
import sys
import urllib.request
import urllib.response
from pathlib import Path

import pytest

from backend.plugins import catalog, registry, state

EXPECTED_ORDER = [
    "vbs-manager",
    "ini-manager",
    "puppack-manager",
    "nvram",
    "pac2vni",
    "esde-integration",
    "esde-app",
    "backglass-companion",
    "stern-spike-2",
    "headtracking",
    "vpx-standalone",
    "pinone-sdl",
]


@pytest.fixture()
def support_dir(tmp_path, monkeypatch):
    """Redirect the app support dir (and silence live checks)."""
    monkeypatch.setattr(
        "backend.core.config.APP_SUPPORT_DIR", tmp_path, raising=False
    )
    monkeypatch.setenv("VPX_MANAGER_DISABLE_PLUGIN_CATALOG_UPDATES", "1")
    monkeypatch.setenv("VPX_MANAGER_DISABLE_VPMU_UPDATES", "1")
    monkeypatch.setenv("VPX_MANAGER_DISABLE_HEADTRACKING_UPDATES", "1")
    monkeypatch.setenv("VPX_MANAGER_DISABLE_SETS_DB_UPDATES", "1")
    return tmp_path


def _write_plugin(bundled_dir, dirname, manifest):
    plugin_dir = Path(bundled_dir) / dirname
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(
        manifest if isinstance(manifest, str) else json.dumps(manifest),
        encoding="utf-8",
    )


def _manifest(plugin_id, **overrides):
    base = {
        "id": plugin_id,
        "name": plugin_id.replace("-", " ").title(),
        "description": "A test plugin.",
        "version": "1.0.0",
        "min_manager_version": "80",
        "platforms": None,
        "order": 10,
        "card": plugin_id,
        "api_prefixes": [f"/api/{plugin_id}"],
        "bundled": True,
    }
    base.update(overrides)
    return base


# ── Contract: validation + discovery ────────────────────────────────


def test_bundled_manifests_all_load_in_order():
    manifests, errors = registry.discover_bundled()
    assert errors == []
    assert sorted(manifests) == sorted(EXPECTED_ORDER)
    plugins = registry.list_plugins()
    assert [p["id"] for p in plugins] == EXPECTED_ORDER
    assert all(p["state"] == "installed" for p in plugins)
    assert all(p["installed"] for p in plugins)


@pytest.mark.parametrize(
    "bad",
    [
        ["not", "a", "dict"],
        {"name": "No Id", "version": "1.0.0"},
        {"id": "Bad Slug!", "name": "X", "version": "1.0.0"},
        {"id": "ok-id", "name": "", "version": "1.0.0"},
        {"id": "ok-id", "name": "X", "version": ""},
        {"id": "ok-id", "name": "X", "version": "1.0.0",
         "platforms": ["amiga"]},
        {"id": "ok-id", "name": "X", "version": "1.0.0", "order": "first"},
        {"id": "ok-id", "name": "X", "version": "1.0.0",
         "api_prefixes": ["https://example.com"]},
    ],
)
def test_validate_manifest_rejects_bad_documents(bad):
    with pytest.raises(ValueError):
        registry.validate_manifest(bad)


def test_bad_manifests_are_isolated(tmp_path):
    _write_plugin(tmp_path, "good-one", _manifest("good-one"))
    _write_plugin(tmp_path, "broken-json", "{not json")
    _write_plugin(tmp_path, "missing-fields", {"id": "missing-fields"})
    plugins = registry.list_plugins(bundled_dir=tmp_path)
    by_id = {p["id"]: p for p in plugins}
    assert by_id["good-one"]["state"] == "installed"
    assert by_id["broken-json"]["state"] == "error"
    assert by_id["missing-fields"]["state"] == "error"
    assert by_id["broken-json"]["error"]


def test_duplicate_plugin_id_is_an_error_not_a_crash(tmp_path):
    _write_plugin(tmp_path, "aaa", _manifest("same-id"))
    _write_plugin(tmp_path, "bbb", _manifest("same-id"))
    plugins = registry.list_plugins(bundled_dir=tmp_path)
    states = sorted(p["state"] for p in plugins)
    assert states == ["error", "installed"]


def test_platform_visibility(tmp_path):
    plugins = registry.list_plugins(system="linux")
    by_id = {p["id"]: p for p in plugins}
    assert by_id["pinone-sdl"]["platform_visible"] is False
    assert by_id["headtracking"]["platform_visible"] is True
    plugins_mac = registry.list_plugins(system="darwin")
    by_id_mac = {p["id"]: p for p in plugins_mac}
    assert by_id_mac["pinone-sdl"]["platform_visible"] is True


def test_manager_compatibility():
    manifest = registry.validate_manifest(
        _manifest("future", min_manager_version="999")
    )
    assert registry.manager_compatible(manifest, "80") is False
    manifest_now = registry.validate_manifest(_manifest("now"))
    assert registry.manager_compatible(manifest_now, "80") is True
    # A dev build's version string is unparseable: cannot prove
    # incompatibility, so it is treated as compatible.
    assert registry.manager_compatible(manifest, "Dev Build") is True


# ── Install state ───────────────────────────────────────────────────


def test_state_round_trip_and_defaults(tmp_path):
    assert state.installed_overrides(tmp_path) == {}
    state.set_installed("nvram", False, support_dir=tmp_path)
    assert state.installed_overrides(tmp_path) == {"nvram": False}
    # A fresh read from disk (cache bypassed via a new process would
    # see the same; here, mtime cache returns the same map).
    on_disk = json.loads(
        (tmp_path / state.STATE_FILENAME).read_text(encoding="utf-8")
    )
    assert on_disk["plugins"]["nvram"]["installed"] is False
    state.set_installed("nvram", True, support_dir=tmp_path)
    assert state.installed_overrides(tmp_path) == {"nvram": True}


def test_corrupt_state_file_means_no_overrides(tmp_path):
    (tmp_path / state.STATE_FILENAME).write_text("{oops", encoding="utf-8")
    assert state.installed_overrides(tmp_path) == {}
    plugins = registry.list_plugins(support_dir=tmp_path)
    assert all(p["installed"] for p in plugins)


def test_list_plugins_reflects_removals(tmp_path):
    state.set_installed("nvram", False, support_dir=tmp_path)
    plugins = registry.list_plugins(support_dir=tmp_path)
    by_id = {p["id"]: p for p in plugins}
    assert by_id["nvram"]["installed"] is False
    assert by_id["nvram"]["state"] == "available"
    assert by_id["pac2vni"]["installed"] is True


# ── Catalog ─────────────────────────────────────────────────────────


def test_bundled_catalog_matches_bundled_manifests():
    info = catalog.current_catalog()
    assert info["source"] == "bundled"
    assert info["catalog_version"] == "2026-12-20"
    manifests, errors = registry.discover_bundled()
    assert errors == []
    catalog_entries = {p["id"]: p for p in info["catalog"]["plugins"]}
    assert sorted(catalog_entries) == sorted(manifests)
    for plugin_id, manifest in manifests.items():
        assert catalog_entries[plugin_id]["version"] == manifest["version"]


def _catalog_bytes(version, plugins):
    return (json.dumps({"catalog_version": version, "plugins": plugins})
            + "\n").encode("utf-8")


def _manifest_bytes(data):
    return json.dumps(
        {
            "catalog_version": json.loads(data)["catalog_version"],
            "data_file": "plugins_catalog.json",
            "format_version": 1,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    ).encode("utf-8")


def _opener_for(mapping):
    def opener(url, timeout):
        if url in mapping:
            return mapping[url]
        raise OSError(f"no such url: {url}")

    return opener


def test_catalog_check_adopts_verified_newer_catalog(tmp_path):
    data = _catalog_bytes("2027-01-01", [])
    opener = _opener_for(
        {
            catalog.CATALOG_MANIFEST_URL: _manifest_bytes(data),
            catalog.CATALOG_DATA_URL: data,
        }
    )
    result = catalog.check_for_update(
        support_dir=tmp_path, now=1_000_000.0, opener=opener, force=True
    )
    assert result == "updated"
    info = catalog.current_catalog(tmp_path)
    assert info["source"] == "downloaded"
    assert info["catalog_version"] == "2027-01-01"
    # A second, unforced check inside the interval is throttled.
    assert (
        catalog.check_for_update(
            support_dir=tmp_path, now=1_000_100.0, opener=opener
        )
        == "throttled"
    )


def test_catalog_check_rejects_bad_hash_and_older_versions(tmp_path):
    good = _catalog_bytes("2027-01-01", [])
    bad_manifest = json.loads(_manifest_bytes(good))
    bad_manifest["sha256"] = "0" * 64
    opener = _opener_for(
        {
            catalog.CATALOG_MANIFEST_URL: json.dumps(bad_manifest).encode(),
            catalog.CATALOG_DATA_URL: good,
        }
    )
    assert (
        catalog.check_for_update(
            support_dir=tmp_path, now=1_000_000.0, opener=opener, force=True
        )
        == "error"
    )
    assert catalog.current_catalog(tmp_path)["source"] == "bundled"

    older = _catalog_bytes("2020-01-01", [])
    opener = _opener_for(
        {
            catalog.CATALOG_MANIFEST_URL: _manifest_bytes(older),
            catalog.CATALOG_DATA_URL: older,
        }
    )
    assert (
        catalog.check_for_update(
            support_dir=tmp_path, now=2_000_000.0, opener=opener, force=True
        )
        == "current"
    )
    assert catalog.current_catalog(tmp_path)["source"] == "bundled"


def test_catalog_check_network_failure_is_error_not_exception(tmp_path):
    def opener(url, timeout):
        raise OSError("network down")

    assert (
        catalog.check_for_update(
            support_dir=tmp_path, now=1_000_000.0, opener=opener, force=True
        )
        == "error"
    )


def test_catalog_check_disabled_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VPX_MANAGER_DISABLE_PLUGIN_CATALOG_UPDATES", "1")
    assert catalog.check_for_update(support_dir=tmp_path, force=True) == "disabled"


# ── Catalog fetch: redirect validation ─────────────────────────────


class _StubTransport(urllib.request.BaseHandler):
    """A fake transport for the catalog fetch tests.

    Answers from a script of ``{url: (code, location, body)}`` and
    records every URL actually requested, so a test can prove a
    refused redirect was never followed.  Its low handler_order
    puts it ahead of the real HTTP handlers; the production opener
    (with the validating redirect handler) is otherwise untouched.
    """

    handler_order = 100

    def __init__(self, script):
        self.script = script
        self.requested = []

    def http_open(self, req):
        return self._answer(req)

    def https_open(self, req):
        return self._answer(req)

    def _answer(self, req):
        self.requested.append(req.full_url)
        code, location, body = self.script[req.full_url]
        headers = http.client.HTTPMessage()
        if location is not None:
            headers["Location"] = location
        resp = urllib.response.addinfourl(
            io.BytesIO(body), headers, req.full_url, code=code
        )
        resp.msg = "stub"
        return resp


def _fetch_with_transport(monkeypatch, stub):
    real_default_opener = catalog._default_opener

    def opener():
        built = real_default_opener()
        built.add_handler(stub)
        return built

    monkeypatch.setattr(catalog, "_default_opener", opener)


def test_catalog_fetch_follows_redirect_on_publishing_host(monkeypatch):
    stub = _StubTransport(
        {
            catalog.CATALOG_MANIFEST_URL: (302, catalog.CATALOG_DATA_URL, b""),
            catalog.CATALOG_DATA_URL: (200, None, b"payload"),
        }
    )
    _fetch_with_transport(monkeypatch, stub)
    assert catalog._fetch(catalog.CATALOG_MANIFEST_URL, 1024) == b"payload"
    assert stub.requested == [
        catalog.CATALOG_MANIFEST_URL,
        catalog.CATALOG_DATA_URL,
    ]


def test_catalog_fetch_refuses_redirect_to_foreign_host(monkeypatch):
    stub = _StubTransport(
        {
            catalog.CATALOG_MANIFEST_URL: (
                302,
                "https://example.com/plugins_catalog.json",
                b"",
            ),
        }
    )
    _fetch_with_transport(monkeypatch, stub)
    with pytest.raises(ValueError):
        catalog._fetch(catalog.CATALOG_MANIFEST_URL, 1024)
    # The foreign URL was never requested.
    assert stub.requested == [catalog.CATALOG_MANIFEST_URL]


def test_catalog_fetch_direct_response_needs_no_redirect(monkeypatch):
    stub = _StubTransport(
        {catalog.CATALOG_MANIFEST_URL: (200, None, b"direct")}
    )
    _fetch_with_transport(monkeypatch, stub)
    assert catalog._fetch(catalog.CATALOG_MANIFEST_URL, 1024) == b"direct"
    assert stub.requested == [catalog.CATALOG_MANIFEST_URL]


def test_catalog_redirect_handler_validates_targets():
    handler = catalog._ValidatingRedirectHandler()
    req = urllib.request.Request(catalog.CATALOG_MANIFEST_URL)
    followed = handler.redirect_request(
        req, None, 302, "Found", {}, catalog.CATALOG_DATA_URL
    )
    assert followed is not None
    assert followed.full_url == catalog.CATALOG_DATA_URL
    with pytest.raises(ValueError):
        handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "http://raw.githubusercontent.com/downgrade",
        )


def test_catalog_only_plugin_is_listed_but_not_addable(tmp_path, support_dir):
    future = _manifest("future-tool", order=5)
    data = _catalog_bytes(
        "2026-12-21",
        [future],
    )
    (tmp_path / catalog.DOWNLOADED_FILENAME).write_bytes(data)
    plugins = registry.list_plugins(
        support_dir=tmp_path,
        catalog_data=catalog.current_catalog(tmp_path)["catalog"],
    )
    by_id = {p["id"]: p for p in plugins}
    assert by_id["future-tool"]["state"] == "available"
    assert by_id["future-tool"]["bundled"] is False


# ── API: add / remove / gating ──────────────────────────────────────


def _test_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.routers import plugins as plugins_router_mod

    app = FastAPI()
    app.middleware("http")(registry.plugin_gate_middleware)
    app.include_router(plugins_router_mod.router)

    # A stand-in for a plugin-owned route, to observe gating.
    from fastapi import APIRouter

    dummy = APIRouter()

    @dummy.get("/api/tools/nvram/list")
    async def nvram_list():
        return {"files": []}

    app.include_router(dummy)
    return TestClient(app, raise_server_exceptions=False)


def test_api_list_add_remove_cycle(support_dir):
    client = _test_client()
    resp = client.get("/api/plugins")
    assert resp.status_code == 200
    plugins = {p["id"]: p for p in resp.json()["plugins"]}
    assert sorted(plugins) == sorted(EXPECTED_ORDER)
    assert plugins["nvram"]["state"] == "installed"
    assert client.get("/api/tools/nvram/list").status_code == 200

    resp = client.post("/api/plugins/nvram/remove")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data_preserved"] is True
    assert body["plugin"]["state"] == "available"

    # Removed: the plugin's routes stop answering.
    assert client.get("/api/tools/nvram/list").status_code == 404
    plugins = {p["id"]: p for p in client.get("/api/plugins").json()["plugins"]}
    assert plugins["nvram"]["installed"] is False

    resp = client.post("/api/plugins/nvram/add")
    assert resp.status_code == 200
    assert resp.json()["plugin"]["state"] == "installed"
    assert client.get("/api/tools/nvram/list").status_code == 200


def test_api_unknown_plugin_404(support_dir):
    client = _test_client()
    assert client.post("/api/plugins/nope/remove").status_code == 404
    assert client.post("/api/plugins/nope/add").status_code == 404


def test_api_cannot_add_catalog_only_plugin(support_dir, tmp_path):
    future = _manifest("future-tool", order=5)
    data = _catalog_bytes("2026-12-21", [future])
    (tmp_path / catalog.DOWNLOADED_FILENAME).write_bytes(data)
    client = _test_client()
    resp = client.post("/api/plugins/future-tool/add")
    assert resp.status_code == 400
    assert "not" in resp.json()["detail"]


def test_remove_preserves_plugin_data(support_dir, tmp_path):
    # Sentinel data belonging to plugins: kept packages and backups
    # in the support dir, as the real tools maintain them.
    sentinels = {
        "vpmu-backups/1.2.8-20261216/vpmu.tar.gz": b"backup-bytes",
        "headtracking-package/plugin.cfg": b"[configuration]",
        "plugins_catalog.json": b"{}",  # unrelated support file
    }
    for rel, content in sentinels.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    before = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    client = _test_client()
    assert client.post("/api/plugins/stern-spike-2/remove").status_code == 200
    assert client.post("/api/plugins/headtracking/remove").status_code == 200
    after = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    # Every pre-existing file is byte-identical; the only new file is
    # the plugin state file itself.
    for rel, content in before.items():
        assert after[rel] == content
    assert set(after) - set(before) == {state.STATE_FILENAME}


def test_blocked_plugin_for_path_matching(tmp_path):
    assert registry.blocked_plugin_for_path("/api/tools/vpmu/update/status") is None
    state.set_installed("stern-spike-2", False, support_dir=tmp_path)
    assert (
        registry.blocked_plugin_for_path(
            "/api/tools/vpmu/update/status", support_dir=tmp_path
        )
        == "stern-spike-2"
    )
    assert (
        registry.blocked_plugin_for_path(
            "/api/tools/sets-db/status", support_dir=tmp_path
        )
        == "stern-spike-2"
    )
    # Prefix must match on a path boundary, and unrelated routes are
    # never gated.
    assert (
        registry.blocked_plugin_for_path(
            "/api/tools/vpmuX", support_dir=tmp_path
        )
        is None
    )
    assert (
        registry.blocked_plugin_for_path("/api/tables", support_dir=tmp_path)
        is None
    )
    assert registry.blocked_plugin_for_path("/static/app.js") is None


# ── Per-plugin smoke: every migrated tool still answers ─────────────


def _full_app_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.routers import (
        backglass,
        headtracking,
        ini_manager,
        pinone,
        plugins,
        puppack,
        tools,
        vbs_manager,
        vpmu,
    )

    app = FastAPI()
    app.middleware("http")(registry.plugin_gate_middleware)
    for module in (
        tools,
        vpmu,
        pinone,
        headtracking,
        vbs_manager,
        ini_manager,
        puppack,
        backglass,
        plugins,
    ):
        app.include_router(module.router)
    return TestClient(app, raise_server_exceptions=False)


PLUGIN_STATUS_ENDPOINTS = [
    ("vbs-manager", "/api/vbs-manager/status"),
    ("ini-manager", "/api/ini-manager/status"),
    ("puppack-manager", "/api/puppacks"),
    ("nvram", "/api/tools/nvram/list"),
    ("pac2vni", "/api/tools/pac/key"),
    ("backglass-companion", "/api/backglass/settings"),
    ("stern-spike-2", "/api/tools/sets-db/status"),
    ("stern-spike-2", "/api/tools/vpmu/update/status"),
    ("headtracking", "/api/tools/headtracking/update/status"),
    ("pinone-sdl", "/api/tools/pinone-sdl/status"),
]


def test_every_plugin_status_endpoint_answers(monkeypatch):
    # The VBS status endpoint consults the downloadable VBS patch
    # database; stub it out so the smoke test never touches the
    # network (the route and its table scan still run for real).
    async def no_patches(*args, **kwargs):
        return []

    from backend.services.vbs_manager import vbs_manager as vbs_singleton

    monkeypatch.setattr(vbs_singleton, "get_patch_hashes", no_patches)
    monkeypatch.setenv("VPX_MANAGER_DISABLE_VPMU_UPDATES", "1")
    monkeypatch.setenv("VPX_MANAGER_DISABLE_HEADTRACKING_UPDATES", "1")
    monkeypatch.setenv("VPX_MANAGER_DISABLE_SETS_DB_UPDATES", "1")
    client = _full_app_client()
    for plugin_id, url in PLUGIN_STATUS_ENDPOINTS:
        resp = client.get(url)
        if plugin_id == "pinone-sdl" and sys.platform != "darwin":
            # The PinOne tool is macOS-only: its routes are gated to
            # 404 on other platforms, so absence is the right answer.
            assert resp.status_code == 404, (
                f"{plugin_id} {url} -> {resp.status_code}"
            )
            continue
        assert resp.status_code == 200, f"{plugin_id} {url} -> {resp.status_code}"
    # ES-DE integration has no GET endpoint; a 405 proves the route
    # is registered (a gated/unknown route would 404).
    assert client.get("/api/tools/esde-integration").status_code == 405


def test_removed_plugin_routes_404_in_full_app(support_dir, monkeypatch):
    # The probe route is the macOS-only PinOne tool; present as a
    # macOS host so only the plugin-removal gate decides its status.
    monkeypatch.setattr(sys, "platform", "darwin")
    client = _full_app_client()
    assert client.get("/api/tools/pinone-sdl/status").status_code == 200
    assert client.post("/api/plugins/pinone-sdl/remove").status_code == 200
    assert client.get("/api/tools/pinone-sdl/status").status_code == 404
    # Other plugins are unaffected.
    assert client.get("/api/tools/nvram/list").status_code == 200
    assert client.post("/api/plugins/pinone-sdl/add").status_code == 200
    assert client.get("/api/tools/pinone-sdl/status").status_code == 200
