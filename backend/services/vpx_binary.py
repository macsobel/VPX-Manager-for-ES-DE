"""
Resolve the real VPX executable from the path the user picked in Settings.

The user chooses their VPX executable path themselves
(AppConfig.vpx_standalone_app_path), so the exact binary name is whatever
that path actually contains — never a name synthesized from the
vpx_use_flavor setting:

  * A path pointing directly at an executable file is used exactly as
    given.
  * A path pointing at a macOS .app bundle resolves the real executable
    inside Contents/MacOS: the bundle's Info.plist CFBundleExecutable is
    the authoritative name (it is what macOS itself launches); if the
    plist cannot be read, the actual executable file present in
    Contents/MacOS is used instead.
  * Last resort (bundle has no readable plist and no executable file in
    Contents/MacOS): the generic name "VPinballX". This only happens for
    a bundle that could not be launched by macOS either.
"""

import logging
import os
import plistlib
from pathlib import Path

from backend.core.config import config

logger = logging.getLogger(__name__)

GENERIC_BINARY_NAME = "VPinballX"


def _bundle_executable_name(app: Path) -> str:
    """The exact executable name inside a .app bundle's Contents/MacOS."""
    macos_dir = app / "Contents" / "MacOS"

    # 1. Info.plist CFBundleExecutable — the authoritative name.
    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            plist = plistlib.load(f)
        name = plist.get("CFBundleExecutable")
        if isinstance(name, str) and name:
            return name
    except Exception as e:
        logger.debug(f"Could not read Info.plist of {app}: {e}")

    # 2. The actual executable file(s) present in Contents/MacOS.
    try:
        candidates = sorted(
            p.name
            for p in macos_dir.iterdir()
            if p.is_file() and os.access(p, os.X_OK)
        )
    except Exception as e:
        logger.debug(f"Could not list {macos_dir}: {e}")
        candidates = []
    if candidates:
        if app.stem in candidates:
            return app.stem
        if GENERIC_BINARY_NAME in candidates:
            return GENERIC_BINARY_NAME
        if len(candidates) == 1:
            return candidates[0]
        return candidates[0]

    # 3. Last resort: generic name (bundle is not launchable anyway).
    logger.warning(
        f"No executable found in {macos_dir}; falling back to "
        f"'{GENERIC_BINARY_NAME}'"
    )
    return GENERIC_BINARY_NAME


def resolve_vpx_binary(app_path: str | Path | None = None) -> Path:
    """
    Resolve the VPX executable path from the configured app path.

    Defaults to the user's saved setting. A direct executable path is
    returned exactly as given (after ~ expansion); a .app bundle path
    resolves to the real executable inside the bundle.
    """
    if app_path is None:
        app_path = config.vpx_standalone_app_path
    vpx_app = Path(os.path.expanduser(str(app_path)))

    if vpx_app.suffix == ".app":
        return vpx_app / "Contents" / "MacOS" / _bundle_executable_name(vpx_app)

    return vpx_app
