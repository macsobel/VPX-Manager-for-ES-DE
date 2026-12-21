import logging
import re
import sys
import time
from datetime import datetime, timedelta

import httpx

from backend.core.config import VERSION

logger = logging.getLogger(__name__)

GITHUB_REPO = "macsobel/VPX-Manager-for-ES-DE"
GITHUB_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases"

# App releases ship with plain version tags such as "v88". Helper releases
# (for example "serum-concentrate-v1") can become GitHub's "latest" release
# and must never be treated as an app update.
_VERSION_TAG_RE = re.compile(r"^v(\d+)$")


def _version_from_tag(tag):
    """Return the integer version for a plain app version tag, else None."""
    if not isinstance(tag, str):
        return None
    match = _VERSION_TAG_RE.match(tag.strip())
    if not match:
        return None
    return int(match.group(1))


def _highest_version_release(releases):
    """Pick the release with the highest plain version tag, or None.

    Drafts and prereleases are skipped so the fallback matches the
    semantics of GitHub's /releases/latest endpoint.
    """
    best = None
    best_version = None
    for release in releases or []:
        if not isinstance(release, dict):
            continue
        if release.get("draft") or release.get("prerelease"):
            continue
        version = _version_from_tag(release.get("tag_name", ""))
        if version is None:
            continue
        if best_version is None or version > best_version:
            best = release
            best_version = version
    return best


class UpdateService:
    def __init__(self):
        self._cached_result = None
        self._last_check_time = None
        self._cache_duration = timedelta(hours=12)

    async def check_for_updates(self, force: bool = False):
        """
        Check GitHub for the latest release and compare with local version.
        Returns a dict with update status and details.
        Uses a 12-hour cache by default.
        """
        if sys.platform == "darwin":
            return {
                "update_available": False,
                "managed_by": "sparkle",
                "current_version": VERSION,
            }

        now = datetime.now()
        if not force and self._cached_result and self._last_check_time:
            if now - self._last_check_time < self._cache_duration:
                logger.info("Returning cached update check result")
                return self._cached_result

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(GITHUB_API_URL)
                response.raise_for_status()
                release_data = response.json()

                if _version_from_tag(release_data.get("tag_name", "")) is None:
                    # GitHub's "latest" release is not an app version (a
                    # helper release took the slot). Fall back to the full
                    # releases list and use the highest version-tagged one
                    # so a helper release can neither pose as an update nor
                    # hide a real one.
                    logger.info(
                        "Latest GitHub release is not a version release; "
                        "scanning the releases list for the highest version tag"
                    )
                    list_response = await client.get(GITHUB_RELEASES_URL)
                    list_response.raise_for_status()
                    release_data = _highest_version_release(list_response.json())
                    if release_data is None:
                        return {
                            "update_available": False,
                            "current_version": VERSION,
                        }

                latest_v = _version_from_tag(release_data.get("tag_name", ""))
                latest_tag = str(latest_v)

                # Simple integer comparison
                try:
                    current_v = int(VERSION)
                    is_newer = latest_v > current_v
                except (ValueError, TypeError):
                    # Handle "Dev Build" or mixed formats
                    is_newer = latest_tag != VERSION and VERSION != "Dev Build"

                # Platform and Architecture detection
                import platform
                system = platform.system().lower() # 'darwin' or 'linux'
                machine = platform.machine().lower() # 'x86_64', 'arm64', 'aarch64'
                
                # Map architecture to build naming conventions
                is_arm = machine in ["arm64", "aarch64"]
                
                assets = release_data.get("assets", [])
                download_url = release_data.get("html_url") # Default to release page
                
                if assets:
                    # Try to find the perfect match
                    found_match = False
                    for asset in assets:
                        asset_name = asset.get("name", "").lower()
                        
                        if system == "darwin":
                            if "macos" in asset_name:
                                if (is_arm and ("arm" in asset_name or "silicon" in asset_name)) or (not is_arm and "intel" in asset_name):
                                    download_url = asset.get("browser_download_url")
                                    found_match = True
                                    break
                        elif system == "linux":
                            if ".zip" in asset_name and "linux" in asset_name:
                                if (is_arm and "aarch64" in asset_name) or (not is_arm and "x86_64" in asset_name):
                                    download_url = asset.get("browser_download_url")
                                    found_match = True
                                    break
                    
                    # Fallback to first OS-compatible asset if arch match fails
                    if not found_match:
                        for asset in assets:
                            asset_name = asset.get("name", "").lower()
                            if system == "darwin" and "macos" in asset_name:
                                download_url = asset.get("browser_download_url")
                                break
                            elif system == "linux" and ("linux" in asset_name):
                                download_url = asset.get("browser_download_url")
                                break
                        else:
                            # Final fallback: just use the first asset
                            download_url = assets[0].get("browser_download_url")

                result = {
                    "update_available": is_newer,
                    "latest_version": latest_tag,
                    "current_version": VERSION,
                    "release_notes": release_data.get("html_url"),
                    "download_url": download_url,
                    "published_at": release_data.get("published_at"),
                    "body": release_data.get("body", ""),
                }
                
                self._cached_result = result
                self._last_check_time = now
                return result

        except httpx.HTTPStatusError as e:
            logger.error(f"GitHub API error: {e}")
            return {
                "update_available": False,
                "error": f"GitHub API error: {e.response.status_code}",
            }
        except Exception as e:
            logger.error(f"Failed to check for updates: {e}")
            return {"update_available": False, "error": str(e)}


update_service = UpdateService()
