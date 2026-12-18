"""Unit tests for backend.services.update_service."""

import asyncio

from backend.core.config import VERSION
from backend.services import update_service as update_service_module
from backend.services.update_service import UpdateService


def test_check_for_updates_darwin_returns_sparkle_marker_without_http(monkeypatch):
    monkeypatch.setattr(update_service_module.sys, "platform", "darwin")

    class _ForbidHttpClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("HTTP client must not be constructed on darwin")

    monkeypatch.setattr(update_service_module.httpx, "AsyncClient", _ForbidHttpClient)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result == {
        "update_available": False,
        "managed_by": "sparkle",
        "current_version": VERSION,
    }
    assert svc._cached_result is None


def test_check_for_updates_linux_fetches_github_and_picks_linux_asset(monkeypatch):
    monkeypatch.setattr(update_service_module.sys, "platform", "linux")

    linux_url = "https://github.com/macsobel/VPX-Manager-for-ES-DE/releases/download/v99/VPX_Manager_Linux_x86_64.zip"
    macos_url = "https://github.com/macsobel/VPX-Manager-for-ES-DE/releases/download/v99/VPX_Manager_macOS_Apple_Silicon.dmg"

    canned_payload = {
        "tag_name": "v99",
        "html_url": "https://github.com/macsobel/VPX-Manager-for-ES-DE/releases/tag/v99",
        "published_at": "2026-12-18T00:00:00Z",
        "body": "Test release notes",
        "assets": [
            {
                "name": "VPX_Manager_macOS_Apple_Silicon.dmg",
                "browser_download_url": macos_url,
            },
            {
                "name": "VPX_Manager_Linux_x86_64.zip",
                "browser_download_url": linux_url,
            },
        ],
    }

    class _FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return canned_payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            assert url == update_service_module.GITHUB_API_URL
            return _FakeResponse()

    monkeypatch.setattr(update_service_module.httpx, "AsyncClient", _FakeAsyncClient)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result["update_available"] is True
    assert result["latest_version"] == "99"
    assert result["current_version"] == VERSION
    assert result["download_url"] == linux_url
