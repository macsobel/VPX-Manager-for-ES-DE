"""Head Tracking setup service: readiness checks and package install.

Head Tracking (github.com/Le-Syl21/headtracking) is a VPX plugin
that gives Visual Pinball X a head-tracked 3D point of view from a
webcam or a Kinect. This service:

- checks whether the user's VPX install has the plugin in place
  (:func:`check_readiness`), and
- installs it from an official release package
  (:func:`install_package`) — the binaries are never bundled with
  VPX Manager; the placement mirrors upstream's ``docs/INSTALL.md``:
  exactly two files (``plugin.cfg`` + the platform library) in the
  per-user ``plugins/headtracking`` folder. The package's demo
  binary, README and LICENSE are *not* installed.

It also owns the ``[Plugin.HeadTracking]`` defaults in
``VPinballX.ini`` (:data:`INI_DEFAULTS`, upstream's documented
block). First install writes every missing key; updates only ever
*add* missing keys — an existing value is never overwritten, so a
user's tuned gains/inverts/backend survive updates and rollbacks.

One upstream quirk shapes version handling: the ``version`` field
in the shipped ``plugin.cfg`` is stale (it reads ``0.0.40`` in the
0.0.47–0.0.50 packages), so the version recorded here always comes
from the release the package was taken from, never from the cfg.

Pure stdlib. Every public function takes optional overrides
(``home``, ``os_name``, ``support_dir``, ``user_dir``, ``app``) so
tests can point it at synthetic trees. Path/ini/process helpers are
shared with :mod:`backend.services.vpmu_setup`.
"""

import json
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

from backend.services import vpmu_setup
from backend.services.vpmu_setup import ini_get, ini_set

logger = logging.getLogger(__name__)

PLUGIN_DIR_NAME = "headtracking"
INI_SECTION = "Plugin.HeadTracking"

# One Head Tracking file operation at a time: install, remove, the
# background update, and rollback all mutate the same plugin folder,
# kept package, and ini keys. Same protocol as vpmu_setup._work_lock:
# the update service holds this lock for a whole update; install
# takes it (waiting out a quick remove); remove takes it without
# waiting and refuses while it is held. RLock: the update path
# calls install_package on the same thread.
_work_lock = threading.RLock()

# Upstream's documented [Plugin.HeadTracking] defaults, in order
# (docs/INSTALL.md). First install writes the full block; later
# passes add only the keys that are missing.
INI_DEFAULTS = [
    ("Enable", "1"),
    ("Backend", "0"),
    ("DeviceIndex", "0"),
    ("AbsolutePlacement", "1"),
    ("Notifications", "0"),
    ("Gain", "1.0"),
    ("GainX", "1.0"),
    ("GainY", "1.0"),
    ("GainZ", "1.0"),
    ("Smoothing", "0"),
    ("SmoothingResponsiveness", "1.0"),
    ("SmoothingCatchUp", "0.01"),
    ("MedianWindow", "3"),
    ("InvertX", "0"),
    ("InvertY", "0"),
    ("InvertZ", "0"),
    ("WebcamFocalPx", "0.0"),
    ("BaselineOffsetX", "0.0"),
    ("BaselineOffsetY", "0.0"),
    ("BaselineOffsetZ", "0.0"),
]

_STATE_NAME = "headtracking-setup-state.json"
_PACKAGE_DIR_NAME = "headtracking-package"


# ── Platform / discovery ────────────────────────────────────────────


def _vpx_base(home=None, os_name=None):
    """The folder holding the versioned VPX user folders."""
    os_name = vpmu_setup._norm_os(os_name)
    if os_name == "Windows":
        if home is not None:
            return Path(home) / "AppData" / "Roaming" / "VPinballX"
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "VPinballX"
    return vpmu_setup._vpx_base(home, os_name)


def find_vpx_user_dir(home=None, os_name=None):
    """Newest "10.x" (x >= 8) VPX user folder, or None.

    Same discovery rule as :func:`vpmu_setup.find_vpx_user_dir`,
    extended to the Windows ``%AppData%`` base.
    """
    base = _vpx_base(home, os_name)
    if not base.is_dir():
        return None
    candidates = []
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        m = vpmu_setup._USER_DIR_RE.match(entry.name)
        if m and int(m.group(1)) >= 8:
            candidates.append((int(m.group(1)), entry))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0], reverse=True)
    for _minor, entry in candidates:
        if (entry / "VPinballX.ini").is_file():
            return entry
    return candidates[0][1]


def _resolve(overrides):
    """Resolve home/os/support/user_dir/app from overrides + discovery."""
    home = overrides.get("home")
    os_name = overrides.get("os_name")
    user_dir = overrides.get("user_dir")
    if user_dir is None:
        user_dir = find_vpx_user_dir(home=home, os_name=os_name)
    else:
        user_dir = Path(user_dir)
    if "app" in overrides:
        app = Path(overrides["app"]) if overrides["app"] else None
    else:
        app = vpmu_setup.find_vpx_app(home=home, os_name=os_name)
    return {
        "home": home,
        "os_name": os_name,
        "machine": overrides.get("machine"),
        "support_dir": _support_dir(overrides),
        "user_dir": user_dir,
        "app": app,
    }


def _support_dir(overrides):
    return vpmu_setup._support_dir(overrides)


# ── State (kept package + pending ini edit) ─────────────────────────


def _state_path(support):
    return Path(support) / _STATE_NAME


def _read_state(support):
    try:
        data = json.loads(_state_path(support).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support, state):
    # Atomic write (temp file in the same directory + os.replace, the
    # pattern used by headtracking_update._write_state): this record is
    # the tool's only trusted version source, so a crash mid-write must
    # never leave it truncated — the previous state survives intact.
    support = Path(support)
    support.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support), prefix=".headtracking_setup.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(state, indent=2))
        os.replace(tmp_name, _state_path(support))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _kept_dir(support):
    return Path(support) / _PACKAGE_DIR_NAME


def _package_kept(support):
    return (_kept_dir(support) / "plugin.cfg").is_file()


# ── Plugin folders ──────────────────────────────────────────────────


def _platform_libkey(os_name=None, machine=None):
    """The plugin.cfg [libraries] key for this platform.

    Local copy of the scheme (rather than vpmu_setup.platform_libkey)
    because Head Tracking ships a Windows build and its cfg carries
    a ``windows.x64`` entry.
    """
    import platform as _platform

    os_name = vpmu_setup._norm_os(os_name)
    machine = (machine or _platform.machine() or "").lower()
    arm = machine in ("arm64", "aarch64")
    if os_name == "Darwin":
        return "macos.arm64" if arm else "macos.x64"
    if os_name == "Windows":
        return "windows.x64"
    return "linux.aarch64" if arm else "linux.x64"


def is_headtracking_plugin_dir(path, os_name=None, machine=None):
    """True when ``path`` holds the Head Tracking plugin for this
    platform: plugin.cfg [configuration] id = "headtracking" and the
    library named for this platform in [libraries] exists inside."""
    if not path:
        return False
    path = Path(path)
    cfg_path = path / "plugin.cfg"
    if not path.is_dir() or not cfg_path.is_file():
        return False
    cfg = vpmu_setup._read_ini_file(cfg_path)
    if (cfg.get("configuration", {}).get("id") or "").lower() != "headtracking":
        return False
    lib = cfg.get("libraries", {}).get(
        _platform_libkey(os_name=os_name, machine=machine)
    )
    if not lib:
        return False
    try:
        lib_path = (path / lib).resolve()
        if not lib_path.is_relative_to(path.resolve()):
            return False
    except OSError:
        return False
    return lib_path.is_file()


def plugin_target(user_dir):
    """Where the plugin lives / should live (per-user folder)."""
    if not user_dir:
        return None
    return Path(user_dir) / "plugins" / PLUGIN_DIR_NAME


def find_app_copy(app, os_name=None, machine=None):
    """A Head Tracking copy inside the VPX install itself, or None.

    VPX loads its own ``plugins`` folder before the per-user one, so
    a stale copy there silently wins (upstream's INSTALL.md warns
    about exactly this). Checked locations cover the macOS bundle
    layouts and a plain install folder.
    """
    if not app:
        return None
    app = Path(app)
    candidates = [
        app / "plugins" / PLUGIN_DIR_NAME,
        app / "Contents" / "plugins" / PLUGIN_DIR_NAME,
        app / "Contents" / "PlugIns" / PLUGIN_DIR_NAME,
        app / "Contents" / "MacOS" / "plugins" / PLUGIN_DIR_NAME,
    ]
    for cand in candidates:
        if is_headtracking_plugin_dir(cand, os_name=os_name, machine=machine):
            return cand
    return None


# ── VPinballX.ini defaults ──────────────────────────────────────────


def ensure_ini_defaults(ini_path):
    """Add any missing [Plugin.HeadTracking] defaults to the ini.

    Existing values are never overwritten. Returns the list of keys
    that were added (empty when the block was already complete).
    """
    ini_path = Path(ini_path)
    added = []
    for key, value in INI_DEFAULTS:
        if ini_get(ini_path, INI_SECTION, key) is None:
            if ini_set(ini_path, INI_SECTION, key, value):
                added.append(key)
    return added


def _ini_enabled(ini_path):
    value = ini_get(ini_path, INI_SECTION, "Enable")
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _apply_ini_defaults(ini_path):
    """ensure_ini_defaults with a timestamped backup first.

    Also sets Enable = 1 explicitly: an install means enabled, and
    ensure_ini_defaults never overwrites an existing key — after a
    Remove (which keeps the section with Enable = 0 so the user's
    tuning survives), a reinstall would otherwise stay disabled.
    Mirrors VPMU's ini edit, which writes Enable = 1 unconditionally.
    """
    ini_path = Path(ini_path)
    if ini_path.is_file():
        vpmu_setup._backup_ini(ini_path)
    added = ensure_ini_defaults(ini_path)
    ini_set(ini_path, INI_SECTION, "Enable", "1")
    return added


# ── Readiness ───────────────────────────────────────────────────────

_MISSING_TEXT = {
    "vpx_not_found": "Visual Pinball X was not found",
    "vpx_version": "Visual Pinball X is too old (Head Tracking needs version 10.8.1 or newer)",
    "plugin": "the Head Tracking plugin is not installed",
    "not_enabled": "Head Tracking is not enabled in VPinballX.ini",
}


def check_readiness(repair=False, **overrides):
    """Full Head Tracking readiness snapshot for the user's VPX install.

    With ``repair=True``, a deferred ini-defaults edit (recorded
    while VPX was running) is applied once VPX is closed. Repairs
    never raise.
    """
    repaired = []
    if repair:
        try:
            repaired = _repair(overrides)
        except Exception as e:  # repairs are best-effort
            logger.warning(f"Head Tracking repair failed: {e}")
            repaired = []

    env = _resolve(overrides)
    user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]
    ini_path = (
        vpmu_setup._find_ini(user_dir, app) if (user_dir or app) else None
    )
    version = (
        vpmu_setup.vpx_version(user_dir, app) if (user_dir or app) else None
    )
    v_ok = vpmu_setup.version_ok(version)
    target = plugin_target(user_dir)
    plugin_present = bool(
        target
        and is_headtracking_plugin_dir(
            target, os_name=env["os_name"], machine=env["machine"]
        )
    )
    app_copy = (
        find_app_copy(app, os_name=env["os_name"], machine=env["machine"])
        if app
        else None
    )
    enabled = _ini_enabled(ini_path) if ini_path else False
    state = _read_state(support)
    ini_pending = bool(state.get("ini_pending"))
    running = vpmu_setup.vpx_running()

    missing = []
    if not user_dir:
        missing.append("vpx_not_found")
    elif not v_ok:
        missing.append("vpx_version")
    if not plugin_present:
        missing.append("plugin")
    if not enabled:
        missing.append("not_enabled")

    ready = not missing
    if ready:
        message = ""
    else:
        parts = [_MISSING_TEXT.get(code, code) for code in missing]
        message = "Head Tracking is not ready yet: " + "; ".join(parts) + "."

    result = {
        "ready": ready,
        "user_dir": str(user_dir) if user_dir else None,
        "ini_path": str(ini_path) if ini_path else None,
        "vpx_version": version,
        "vpx_version_ok": v_ok,
        "plugin_present": plugin_present,
        "plugin_target": str(target) if target else None,
        "app_copy_present": app_copy is not None,
        "app_copy_path": str(app_copy) if app_copy else None,
        "enabled": enabled,
        "ini_pending": ini_pending,
        "vpx_running": running,
        "package_kept": _package_kept(support),
        "missing": missing,
        "message": message,
    }
    if repair:
        result["repaired"] = repaired
    return result


def _repair(overrides):
    """Best-effort repairs for check_readiness(repair=True)."""
    repaired = []
    env = _resolve(overrides)
    user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]
    if not user_dir:
        return repaired
    state = _read_state(support)
    if state.get("ini_pending") and not vpmu_setup.vpx_running():
        ini_path = vpmu_setup._find_ini(user_dir, app)
        if ini_path:
            try:
                _apply_ini_defaults(ini_path)
                state["ini_pending"] = False
                _write_state(support, state)
                repaired.append("ini")
            except Exception as e:
                logger.warning(f"Head Tracking deferred ini edit failed: {e}")
    return repaired


# ── Install ─────────────────────────────────────────────────────────


def _unsafe_name(name):
    parts = [p for p in str(name).replace("\\", "/").split("/") if p]
    return (
        os.path.isabs(str(name))
        or str(name).startswith(("/", "\\"))
        or ".." in parts
    )


def _extract_package(package_path, tmp_dir):
    """Safely extract a .tar.gz/.tgz or .zip package into tmp_dir."""
    package_path = Path(package_path)
    name = package_path.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(package_path) as zf:
            for info in zf.infolist():
                if _unsafe_name(info.filename):
                    raise ValueError("unsafe path in package")
                if info.is_dir():
                    continue
                if info.create_system == 3 and (
                    (info.external_attr >> 16) & 0o170000
                ) not in (0, 0o100000):
                    raise ValueError("unsupported special entry in package")
            zf.extractall(tmp_dir)
        return
    with tarfile.open(package_path, "r:*") as tar:
        members = tar.getmembers()
        extract = []
        for member in members:
            if _unsafe_name(member.name):
                raise ValueError("unsafe path in package")
            if member.issym():
                # Upstream macOS packages (v0.0.55+) ship a root symlink
                # `headtracking-demo -> Headtracking Demo.app/...` alongside
                # the .app bundle. We only install plugin.cfg + the platform
                # library, so skip symlinks rather than creating them on disk.
                continue
            if not (member.isfile() or member.isdir()):
                raise ValueError("unsupported link or special entry in package")
            extract.append(member)
        try:
            tar.extractall(tmp_dir, members=extract, filter="data")
        except TypeError:
            tar.extractall(tmp_dir, members=extract)


def _find_package_root(extract_dir, os_name=None, machine=None):
    """The extracted dir (top level or one level down) holding a
    Head Tracking plugin.cfg for this platform."""
    extract_dir = Path(extract_dir)
    candidates = [extract_dir]
    if extract_dir.is_dir():
        candidates.extend(sorted(p for p in extract_dir.iterdir() if p.is_dir()))
    for cand in candidates:
        if is_headtracking_plugin_dir(cand, os_name=os_name, machine=machine):
            return cand
    return None


def install_package(package_path, version=None, **overrides):
    """Install Head Tracking from an official release package.

    Serialized on the module work lock (see ``_work_lock``).
    """
    with _work_lock:
        return _install_package(package_path, version=version, **overrides)


def _install_package(package_path, version=None, **overrides):
    """Install Head Tracking from an official release package.

    Places exactly ``plugin.cfg`` + the platform library into the
    per-user plugin folder, keeps a copy in the support directory,
    and writes any missing ``[Plugin.HeadTracking]`` ini defaults
    (deferred while VPX is running). ``version`` is the release
    version the package came from — the plugin.cfg's own version
    field is stale upstream and is never trusted. Never raises for
    expected failures — the result dict carries ``error``.
    """
    result = {
        "success": False,
        "error": "",
        "version": None,
        "plugin_target": None,
        "ini_updated": False,
        "ini_deferred": False,
        "ini_keys_added": [],
        "readiness": None,
    }

    def _finish():
        try:
            result["readiness"] = check_readiness(repair=False, **overrides)
        except Exception:
            result["readiness"] = None
        return result

    env = _resolve(overrides)
    user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]
    if not user_dir:
        result["error"] = (
            "Visual Pinball X was not found, so Head Tracking cannot "
            "be installed."
        )
        return _finish()

    package_path = Path(package_path)
    if not package_path.is_file():
        result["error"] = "The Head Tracking package file was not found."
        return _finish()

    tmp_dir = Path(tempfile.mkdtemp(prefix="headtracking-package-"))
    try:
        try:
            _extract_package(package_path, tmp_dir)
        except (tarfile.TarError, zipfile.BadZipFile, OSError, ValueError) as e:
            result["error"] = (
                f"That file could not be read as a Head Tracking package: {e}"
            )
            return _finish()

        root = _find_package_root(
            tmp_dir, os_name=env["os_name"], machine=env["machine"]
        )
        if root is None:
            result["error"] = (
                "That package does not look like a Head Tracking release "
                "package for this system, so nothing was installed."
            )
            return _finish()

        cfg = vpmu_setup._read_ini_file(root / "plugin.cfg")
        lib_name = cfg.get("libraries", {}).get(
            _platform_libkey(os_name=env["os_name"], machine=env["machine"])
        )
        lib_src = root / lib_name
        target = plugin_target(user_dir)
        result["plugin_target"] = str(target) if target else None

        # Exactly two files go in: plugin.cfg + the platform library.
        target.mkdir(parents=True, exist_ok=True)
        vpmu_setup._copy_atomic(root / "plugin.cfg", target / "plugin.cfg")
        vpmu_setup._copy_atomic(lib_src, target / lib_name)

        # Clear quarantine on macOS (best effort).
        if vpmu_setup._norm_os(env["os_name"]) == "Darwin":
            try:
                subprocess.run(
                    ["xattr", "-dr", "com.apple.quarantine", str(target)],
                    capture_output=True,
                    check=False,
                )
            except (FileNotFoundError, OSError):
                pass

        # Keep a copy of the two installed files in the support dir.
        kept = _kept_dir(support)
        if kept.exists():
            shutil.rmtree(kept)
        kept.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / "plugin.cfg", kept / "plugin.cfg")
        shutil.copy2(lib_src, kept / lib_name)

        # Ini defaults: defer while VPX is running, else apply now.
        ini_path = vpmu_setup._find_ini(user_dir, app)
        state = {
            "version": version,
            "plugin_target": str(target) if target else None,
            "ini_path": str(ini_path) if ini_path else None,
            "ini_pending": False,
        }
        if vpmu_setup.vpx_running():
            state["ini_pending"] = True
            result["ini_deferred"] = True
        elif ini_path:
            added = _apply_ini_defaults(ini_path)
            result["ini_keys_added"] = added
            result["ini_updated"] = True
        _write_state(support, state)

        result["version"] = version
        result["success"] = True
        return _finish()
    except Exception as e:
        logger.warning(f"Head Tracking install failed: {e}")
        result["error"] = f"Head Tracking could not be installed: {e}"
        return _finish()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── Remove ──────────────────────────────────────────────────────────


def remove_install(**overrides):
    """Remove Head Tracking, refusing while another Head Tracking
    file operation (install, background update, rollback) is in
    progress — see ``_work_lock``. The refusal carries a readiness
    snapshot so the card can render as usual."""
    if not _work_lock.acquire(blocking=False):
        result = {
            "success": False,
            "error": (
                "Another Head Tracking operation (install, update, "
                "or roll back) is in progress. Wait for it to "
                "finish, then remove Head Tracking."
            ),
            "removed": [],
            "failed": [],
            "ini_disabled": False,
            "readiness": None,
        }
        try:
            result["readiness"] = check_readiness(repair=False, **overrides)
        except Exception:
            result["readiness"] = None
        return result
    try:
        return _remove_install(**overrides)
    finally:
        _work_lock.release()


def _remove_install(**overrides):
    """Remove Head Tracking from the user's VPX install.

    Deletes, in an order that leaves the readiness repair nothing to
    act on: the kept package copy, the update backups, the setup
    state file (which also clears any deferred ini-defaults edit),
    and the per-user plugin folder. Finally disables Head Tracking
    in VPinballX.ini (``[Plugin.HeadTracking] Enable = 0``, with a
    timestamped backup first) — every other key in the section,
    including the user's own tuning, is kept, so a reinstall picks
    the previous setup back up. A copy of the plugin inside the VPX
    app itself was not placed by VPX Manager and is never touched.

    Refused while VPX is running (VPX would overwrite the ini change
    when it exits and may hold the plugin files open) and while a
    background Head Tracking update is in flight (it would reinstall
    over the removal). If the kept package or the state file cannot
    be deleted, the remove stops before touching anything else: a
    surviving state file can carry a deferred ini edit that a later
    readiness repair would apply, re-enabling the plugin. Never
    raises for expected failures — the result dict carries
    ``error``; partial failures are named in ``failed`` and flip
    ``success`` off, so the card reports what actually remains.
    """
    result = {
        "success": False,
        "error": "",
        "removed": [],
        "failed": [],
        "ini_disabled": False,
        "readiness": None,
    }

    def _finish():
        try:
            result["readiness"] = check_readiness(repair=False, **overrides)
        except Exception:
            result["readiness"] = None
        return result

    try:
        env = _resolve(overrides)
        user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]

        if vpmu_setup.vpx_running():
            result["error"] = (
                "Visual Pinball X is running. Close it first — it would "
                "overwrite the settings change when it exits."
            )
            return _finish()

        try:
            from backend.services import headtracking_update

            update_thread = headtracking_update._run_thread
        except Exception:
            update_thread = None
        if update_thread is not None and update_thread.is_alive():
            result["error"] = (
                "A Head Tracking update is in progress. Wait for it "
                "to finish, then remove Head Tracking."
            )
            return _finish()

        removed = result["removed"]
        failed = result["failed"]

        def _rmtree(path, label):
            path = Path(path)
            if not path.exists():
                return
            try:
                shutil.rmtree(path)
                removed.append(label)
            except OSError as e:
                logger.warning(
                    f"Head Tracking remove: could not delete {path}: {e}"
                )
                failed.append(label)

        def _unlink(path, label):
            path = Path(path)
            if not path.is_file():
                return
            try:
                path.unlink()
                removed.append(label)
            except OSError as e:
                logger.warning(
                    f"Head Tracking remove: could not delete {path}: {e}"
                )
                failed.append(label)

        # (1) The kept package and the state go first, and the remove
        # stops the moment one of them cannot be deleted: a
        # surviving state file can carry a deferred ini edit that a
        # later readiness repair would apply, re-enabling the
        # plugin. Each is checked before the next is touched, so an
        # aborted remove has not deleted the setup record either.
        _rmtree(_kept_dir(support), "kept_package")
        if "kept_package" in failed:
            result["error"] = (
                "Remove stopped: the copy VPX Manager keeps of Head "
                "Tracking could not be deleted, so nothing else was "
                "removed — deleting more would let a later check "
                "silently turn Head Tracking back on. Close anything "
                "that might be using those files and try again."
            )
            return _finish()
        _unlink(_state_path(support), "state")
        if "state" in failed:
            result["error"] = (
                "Remove stopped: VPX Manager's Head Tracking setup "
                "record could not be deleted, so the install itself "
                "was left in place — deleting more would let a later "
                "check silently turn Head Tracking back on. Close "
                "anything that might be using that file and try again."
            )
            return _finish()

        # (2) The update backups (a leftover backup would let the
        # Roll back button reinstall Head Tracking after the remove).
        try:
            from backend.services import headtracking_update

            _rmtree(headtracking_update._backups_dir(support), "backups")
        except Exception as e:
            logger.warning(f"Head Tracking remove: backups step failed: {e}")
            failed.append("backups")

        # (3) The per-user plugin folder (plugin.cfg + the library).
        target = plugin_target(user_dir)
        if target:
            _rmtree(target, "plugin")

        # (4) Disable in the ini, keeping the rest of the section.
        # ini_disabled means this remove actually turned it off —
        # an already-disabled ini is reported as it stands.
        ini_path = (
            vpmu_setup._find_ini(user_dir, app) if (user_dir or app) else None
        )
        if ini_path and Path(ini_path).is_file():
            try:
                if _ini_enabled(ini_path):
                    vpmu_setup._backup_ini(ini_path)
                    ini_set(ini_path, INI_SECTION, "Enable", "0")
                    result["ini_disabled"] = not _ini_enabled(ini_path)
                    if not result["ini_disabled"]:
                        failed.append("ini")
            except Exception as e:
                logger.warning(f"Head Tracking remove: ini edit failed: {e}")
                failed.append("ini")

        result["success"] = not failed
        if failed:
            result["error"] = (
                "Some parts of Head Tracking could not be removed: "
                + ", ".join(failed)
                + "."
            )
        return _finish()
    except Exception as e:
        logger.warning(f"Head Tracking remove failed: {e}")
        result["error"] = f"Head Tracking could not be removed: {e}"
        return _finish()
