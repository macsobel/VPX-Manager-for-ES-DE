"""Thin wrapper around Sparkle 2 (macOS auto-updates).

Top-level imports are stdlib-only so this module imports cleanly on Linux
and in test environments without PyObjC.
"""

from __future__ import annotations

import logging
import os
import pathlib
import platform
import sys

logger = logging.getLogger(__name__)

SPARKLE_VERSION = "2.11.0"

SPARKLE_FEED_URL_ARM64 = (
    "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/appcast/appcast-arm64.xml"
)
SPARKLE_FEED_URL_X86_64 = (
    "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/appcast/appcast-x86_64.xml"
)


def feed_url_for_arch(machine: str) -> str | None:
    """Return the Sparkle appcast feed URL for the given machine arch."""
    if not machine:
        return None
    arch = machine.strip().lower()
    if arch in ("arm64", "aarch64"):
        return SPARKLE_FEED_URL_ARM64
    if arch == "x86_64":
        return SPARKLE_FEED_URL_X86_64
    return None


def framework_path() -> pathlib.Path | None:
    """Locate Sparkle.framework in a frozen app bundle or dev checkout."""
    if getattr(sys, "frozen", False):
        candidate = (
            pathlib.Path(sys.executable).resolve().parent
            / ".."
            / "Frameworks"
            / "Sparkle.framework"
        ).resolve()
        return candidate if candidate.is_dir() else None

    dist_dir = os.environ.get("SPARKLE_DIST_DIR")
    if dist_dir:
        candidate = pathlib.Path(dist_dir) / "Sparkle.framework"
    else:
        repo_root = pathlib.Path(__file__).resolve().parents[2]
        candidate = repo_root / "build_staging" / f"Sparkle-{SPARKLE_VERSION}" / "Sparkle.framework"

    return candidate if candidate.exists() else None


def _macos_major_version() -> int | None:
    """Parse the major macOS version from platform.mac_ver(), or None."""
    try:
        release = platform.mac_ver()[0]
        if not release:
            return None
        return int(release.split(".", 1)[0])
    except (ValueError, IndexError, TypeError):
        return None


def _load_controller(path: pathlib.Path):
    """Load Sparkle.framework via PyObjC and start SPUStandardUpdaterController."""
    import objc  # type: ignore[import-not-found]

    objc.loadBundle("Sparkle", {}, bundle_path=str(path))
    cls = objc.lookUpClass("SPUStandardUpdaterController")
    return cls.alloc().initWithStartingUpdater_updaterDelegate_userDriverDelegate_(
        True, None, None
    )


def init_updater():
    """Initialize Sparkle's standard updater controller on macOS 12+.

    Returns the SPUStandardUpdaterController instance, or None if Sparkle is
    unsupported, unavailable, or fails to initialize. Never raises.
    """
    if sys.platform != "darwin":
        logger.debug("Sparkle updater disabled on non-darwin platform (%s)", sys.platform)
        return None

    major = _macos_major_version()
    if major is None or major < 12:
        logger.info(
            "Sparkle updater disabled: macOS 12+ required (detected: %s)", major
        )
        return None

    path = framework_path()
    if path is None:
        logger.info("Sparkle updater disabled: Sparkle.framework not found")
        return None

    try:
        controller = _load_controller(path)
        logger.info("Sparkle updater initialized from %s", path)
        return controller
    except Exception as exc:
        logger.warning("Failed to initialize Sparkle updater: %s", exc)
        return None
