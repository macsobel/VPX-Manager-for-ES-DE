"""Platform gating for the PinOne SDL patch routes
(backend/routers/pinone.py).

The patch rewrites and re-signs a library inside a macOS .app
bundle, so the tool only exists on macOS.  Off macOS every route
must answer 404 (the tool is cleanly absent); on macOS the routes
behave exactly as before.  The platform is mocked via
``sys.platform`` and the patch service is stubbed, so no real
bundles or devices are involved.
"""

import sys

import pytest


def _test_client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.routers import pinone as pinone_router_mod
    from backend.services import pinone_sdl_patch as svc

    monkeypatch.setattr(
        svc, "patch_status", lambda: {"status": "stubbed"}
    )
    monkeypatch.setattr(svc, "apply_patch", lambda: {"applied": True})
    monkeypatch.setattr(svc, "restore_backup", lambda: {"restored": True})

    app = FastAPI()
    app.include_router(pinone_router_mod.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("platform", ["linux", "win32", "freebsd"])
def test_pinone_routes_404_off_macos(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    client = _test_client(monkeypatch)
    assert client.get("/api/tools/pinone-sdl/status").status_code == 404
    assert client.post("/api/tools/pinone-sdl/apply").status_code == 404
    assert client.post("/api/tools/pinone-sdl/restore").status_code == 404


def test_pinone_routes_answer_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    client = _test_client(monkeypatch)
    resp = client.get("/api/tools/pinone-sdl/status")
    assert resp.status_code == 200
    assert resp.json() == {"status": "stubbed"}
    resp = client.post("/api/tools/pinone-sdl/apply")
    assert resp.status_code == 200
    assert resp.json() == {"applied": True}
    resp = client.post("/api/tools/pinone-sdl/restore")
    assert resp.status_code == 200
    assert resp.json() == {"restored": True}
