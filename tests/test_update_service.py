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


# --- Version guard: helper releases must never pose as app updates ---

_CURRENT = int(VERSION)
_NEWER = _CURRENT + 11
_OLDER = _CURRENT - 8


def _release_payload(tag):
    linux_url = (
        "https://github.com/macsobel/VPX-Manager-for-ES-DE"
        f"/releases/download/{tag}/VPX_Manager_Linux_x86_64.zip"
    )
    return {
        "tag_name": tag,
        "html_url": f"https://github.com/macsobel/VPX-Manager-for-ES-DE/releases/tag/{tag}",
        "published_at": "2026-12-18T00:00:00Z",
        "body": f"Release notes for {tag}",
        "assets": [
            {
                "name": "VPX_Manager_Linux_x86_64.zip",
                "browser_download_url": linux_url,
            }
        ],
    }


def _install_fake_client(monkeypatch, payloads, requested=None):
    class _FakeResponse:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            if requested is not None:
                requested.append(url)
            assert url in payloads, f"Unexpected URL requested: {url}"
            return _FakeResponse(payloads[url])

    monkeypatch.setattr(update_service_module.httpx, "AsyncClient", _FakeAsyncClient)


def test_version_guard_falls_back_to_highest_version_release(monkeypatch):
    # GitHub's "latest" is a helper release; the real app release must
    # still be found in the releases list.
    monkeypatch.setattr(update_service_module.sys, "platform", "linux")

    newer = _release_payload(f"v{_NEWER}")
    payloads = {
        update_service_module.GITHUB_API_URL: _release_payload("serum-concentrate-v1"),
        update_service_module.GITHUB_RELEASES_URL: [
            _release_payload("serum-concentrate-v1"),
            _release_payload(f"v{_OLDER}"),
            newer,
        ],
    }
    _install_fake_client(monkeypatch, payloads)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result["update_available"] is True
    assert result["latest_version"] == str(_NEWER)
    assert result["current_version"] == VERSION
    assert result["download_url"] == newer["assets"][0]["browser_download_url"]
    assert result["release_notes"] == newer["html_url"]


def test_version_guard_ignores_newer_looking_helper_tag(monkeypatch):
    # A helper tag carrying a big number is not a version. With only an
    # older real release available, no update may be reported.
    monkeypatch.setattr(update_service_module.sys, "platform", "linux")

    payloads = {
        update_service_module.GITHUB_API_URL: _release_payload("serum-concentrate-v999"),
        update_service_module.GITHUB_RELEASES_URL: [
            _release_payload("serum-concentrate-v999"),
            _release_payload(f"v{_OLDER}"),
        ],
    }
    _install_fake_client(monkeypatch, payloads)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result["update_available"] is False
    assert result["latest_version"] == str(_OLDER)
    assert result["current_version"] == VERSION


def test_version_guard_leaves_normal_latest_check_alone(monkeypatch):
    # A plain version tag from /releases/latest is used directly and the
    # releases list is never fetched.
    monkeypatch.setattr(update_service_module.sys, "platform", "linux")

    requested = []
    payloads = {
        update_service_module.GITHUB_API_URL: _release_payload(f"v{_NEWER}"),
    }
    _install_fake_client(monkeypatch, payloads, requested)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result["update_available"] is True
    assert result["latest_version"] == str(_NEWER)
    assert requested == [update_service_module.GITHUB_API_URL]


def test_version_guard_no_version_releases_reports_no_update(monkeypatch):
    # No version-tagged release anywhere: no update, and no error.
    monkeypatch.setattr(update_service_module.sys, "platform", "linux")

    payloads = {
        update_service_module.GITHUB_API_URL: _release_payload("serum-concentrate-v1"),
        update_service_module.GITHUB_RELEASES_URL: [
            _release_payload("serum-concentrate-v1"),
            _release_payload("serum-concentrate-v2"),
            _release_payload("docs-v3"),
        ],
    }
    _install_fake_client(monkeypatch, payloads)

    svc = UpdateService()
    result = asyncio.run(svc.check_for_updates(force=True))

    assert result["update_available"] is False
    assert "error" not in result
