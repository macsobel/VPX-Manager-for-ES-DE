"""ES-DE App setup service: install locations, detection, install
and remove for the ES-DE frontend application itself.

This tool manages the ES-DE *application* (EmulationStation Desktop
Edition, https://es-de.org/) — not the VPX integration, which is the
separate ES-DE Integration tool. It mirrors the Head Tracking /
VPMU setup services (:mod:`backend.services.headtracking_setup`):

- installs land where ES-DE's own user guide puts them — macOS:
  the ``ES-DE.app`` bundle from the official .dmg drag-and-drop
  installer, placed in ``/Applications`` (or ``~/Applications``
  when /Applications is not writable); Linux: the official
  AppImage in ``~/Applications`` under its default filename
  (``ES-DE_x64.AppImage`` / ``ES-DE_aarch64.AppImage``), made
  executable;
- the manager's install record (``esde-app-setup-state.json`` in
  the support directory) is the trusted version source. On macOS
  the bundle's own ``CFBundleShortVersionString`` is read as a
  cross-check and as the version for installs the manager did not
  make; an AppImage has no reliable self-report, so there the
  record is the only source;
- Remove deletes the installed app, the update backups and the
  setup record — and never touches the user's ES-DE data tree
  (``~/ES-DE``: settings, ROMs, scraped media), which ES-DE's
  guide guarantees upgrades never touch either.

Pure stdlib. Every public function takes optional overrides
(``home``, ``os_name``, ``machine``, ``support_dir``, ``apps_dir``)
so tests can point it at synthetic trees. Path/process helpers are
shared with :mod:`backend.services.vpmu_setup`.
"""

import json
import logging
import os
import plistlib
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from backend.services import vpmu_setup

logger = logging.getLogger(__name__)

APP_BUNDLE_NAME = "ES-DE.app"

# One ES-DE file operation at a time: install, remove, the
# background update, and rollback all mutate the same installed
# app and setup record. Same protocol as
# headtracking_setup._work_lock (the update service holds this
# lock for a whole update; install takes it; remove takes it
# without waiting and refuses while it is held). RLock: the update
# path calls install_artifact on the same thread.
_work_lock = threading.RLock()

_STATE_NAME = "esde-app-setup-state.json"


# ── Platform / locations ────────────────────────────────────────────


def _resolve(overrides):
    """Resolve home/os/machine/support/apps_dir from overrides."""
    home = overrides.get("home")
    home = Path(home) if home is not None else Path.home()
    return {
        "home": home,
        "os_name": overrides.get("os_name"),
        "machine": overrides.get("machine"),
        "support_dir": vpmu_setup._support_dir(overrides),
        "apps_dir": (
            Path(overrides["apps_dir"]) if overrides.get("apps_dir") else None
        ),
    }


def _is_arm(machine):
    import platform as _platform

    return (machine or _platform.machine() or "").lower() in (
        "arm64",
        "aarch64",
    )


def appimage_filename(machine=None):
    """The official AppImage filename for this machine's arch.

    ES-DE's guide recommends keeping the default AppImage
    filenames, and its own updater relies on them.
    """
    return "ES-DE_aarch64.AppImage" if _is_arm(machine) else "ES-DE_x64.AppImage"


def install_candidates(**overrides):
    """Ordered paths where the managed ES-DE install may live.

    macOS: ``/Applications/ES-DE.app`` first, then
    ``~/Applications/ES-DE.app``. Linux: the AppImage in
    ``~/Applications``. An ``apps_dir`` override replaces the
    folder on either platform. Empty on unsupported platforms.
    """
    env = _resolve(overrides)
    os_name = vpmu_setup._norm_os(env["os_name"])
    if os_name == "Darwin":
        if env["apps_dir"] is not None:
            return [env["apps_dir"] / APP_BUNDLE_NAME]
        return [
            Path("/Applications") / APP_BUNDLE_NAME,
            env["home"] / "Applications" / APP_BUNDLE_NAME,
        ]
    if os_name == "Linux":
        folder = env["apps_dir"] or (env["home"] / "Applications")
        return [folder / appimage_filename(env["machine"])]
    return []


def primary_install_path(**overrides):
    """Where a fresh install goes.

    macOS prefers /Applications and falls back to ~/Applications
    when /Applications is not writable; Linux always uses
    ~/Applications (created on install).
    """
    env = _resolve(overrides)
    os_name = vpmu_setup._norm_os(env["os_name"])
    candidates = install_candidates(**overrides)
    if not candidates:
        return None
    if os_name == "Darwin" and env["apps_dir"] is None:
        system_apps = Path("/Applications")
        try:
            if system_apps.is_dir() and os.access(system_apps, os.W_OK):
                return candidates[0]
        except OSError:
            pass
        return candidates[-1]
    return candidates[0]


def data_dir(**overrides):
    """The user's ES-DE data tree (``~/ES-DE``).

    Informational only — installs, updates and Remove never touch
    it. ES-DE creates it on first startup; it holds settings,
    custom_systems, downloaded media and (by default) sits next to
    the user's ROMs folder.
    """
    env = _resolve(overrides)
    return env["home"] / "ES-DE"


def esde_running():
    """True when an ES-DE process is running.

    Follows the backglass monitor's verified approach: pgrep for
    the known process names, then verify via the command line that
    the match is the ES-DE executable itself — the manager's own
    name contains "ES-DE" ("VPX Manager for ES-DE"), so a bare
    substring match would flag the manager itself.
    """
    try:
        my_pid = os.getpid()
        for pattern in ("ES-DE", "es-de", "EmulationStation"):
            try:
                proc = subprocess.run(
                    ["pgrep", "-f", pattern],
                    capture_output=True,
                    text=True,
                )
            except (FileNotFoundError, OSError):
                return False
            if proc.returncode != 0:
                continue
            for line in proc.stdout.splitlines():
                try:
                    pid = int(line.strip())
                except ValueError:
                    continue
                if pid == my_pid:
                    continue
                try:
                    cmd = subprocess.run(
                        ["ps", "-p", str(pid), "-o", "command="],
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                except (FileNotFoundError, OSError):
                    continue
                if not cmd:
                    continue
                exe = cmd.split()[0].replace('"', "")
                base = Path(exe).name.lower()
                if base in ("es-de", "emulationstation") or (
                    "ES-DE.app/Contents/MacOS" in cmd
                    or base.startswith("es-de_")
                ):
                    if "VPX Manager" not in cmd and "VPinballX" not in cmd:
                        return True
        return False
    except Exception:
        return False


# ── State (the install record) ──────────────────────────────────────


def _state_path(support):
    return Path(support) / _STATE_NAME


def _read_state(support):
    try:
        data = json.loads(_state_path(support).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support, state):
    # Atomic write (temp file in the same directory + os.replace,
    # the headtracking_setup pattern): this record is the tool's
    # trusted version source, so a crash mid-write must never leave
    # it truncated.
    support = Path(support)
    support.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support), prefix=".esde_app_setup.", suffix=".tmp"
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


# ── Detection ───────────────────────────────────────────────────────


def bundle_version(app_path):
    """CFBundleShortVersionString of a macOS .app bundle, or None."""
    try:
        plist_path = Path(app_path) / "Contents" / "Info.plist"
        with open(plist_path, "rb") as fh:
            plist = plistlib.load(fh)
        version = plist.get("CFBundleShortVersionString")
        return version if isinstance(version, str) and version else None
    except Exception:
        return None


def find_installed(**overrides):
    """Locate the ES-DE install this tool manages.

    Returns ``{"path", "detected_version"}`` — the recorded install
    path wins when it still exists, then the platform candidate
    locations in order. ``detected_version`` is the macOS bundle's
    own version (AppImages report None).
    """
    env = _resolve(overrides)
    record = _read_state(env["support_dir"])
    recorded = record.get("path")
    ordered = []
    if isinstance(recorded, str) and recorded:
        ordered.append(Path(recorded))
    for cand in install_candidates(**overrides):
        if cand not in ordered:
            ordered.append(cand)
    for path in ordered:
        if path.exists():
            return {"path": path, "detected_version": bundle_version(path)}
    return {"path": None, "detected_version": None}


def check_install(**overrides):
    """Install snapshot for the ES-DE App drawer. Never raises."""
    env = _resolve(overrides)
    found = find_installed(**overrides)
    record = _read_state(env["support_dir"])
    dd = data_dir(**overrides)
    recorded_version = record.get("version")
    if not isinstance(recorded_version, str):
        recorded_version = None
    return {
        "installed": found["path"] is not None,
        "path": str(found["path"]) if found["path"] else None,
        "recorded_version": recorded_version,
        "detected_version": found["detected_version"],
        "recorded_path": record.get("path"),
        "data_dir": str(dd),
        "data_dir_exists": dd.is_dir(),
        "running": esde_running(),
        "platform": vpmu_setup._norm_os(env["os_name"]),
    }


# ── Install ─────────────────────────────────────────────────────────


def _extract_app_from_dmg(dmg_path, work_dir):
    """Mount a macOS .dmg and stage the .app it contains.

    Returns the staged .app path inside ``work_dir``. Raises on
    failure. Kept as its own function so tests can substitute a
    synthetic bundle without hdiutil.
    """
    dmg_path = Path(dmg_path)
    work_dir = Path(work_dir)
    mount = work_dir / "mnt"
    mount.mkdir(parents=True, exist_ok=True)
    attached = False
    try:
        proc = subprocess.run(
            [
                "hdiutil", "attach", "-nobrowse", "-readonly",
                "-mountpoint", str(mount), str(dmg_path),
            ],
            input="Y\n",
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip()
            raise RuntimeError(
                "macOS could not open the ES-DE disk image"
                + (f": {detail}" if detail else "")
            )
        attached = True
        apps = sorted(mount.glob("*.app"))
        if not apps:
            raise ValueError("no .app bundle found in the ES-DE .dmg")
        staged = work_dir / apps[0].name
        shutil.copytree(apps[0], staged, symlinks=True)
        return staged
    finally:
        if attached:
            subprocess.run(
                ["hdiutil", "detach", str(mount)],
                capture_output=True,
                check=False,
            )


def _place_bundle(staged_app, dest):
    """Swap a staged .app bundle onto ``dest`` (copy-then-rename)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / (dest.name + ".tmp-esde")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(staged_app, tmp, symlinks=True)
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(tmp, dest)


def _clear_quarantine(path):
    """Best-effort Gatekeeper quarantine removal (macOS)."""
    try:
        subprocess.run(
            ["xattr", "-dr", "com.apple.quarantine", str(path)],
            capture_output=True,
            check=False,
        )
    except (FileNotFoundError, OSError):
        pass


def install_artifact(artifact_path, version=None, artifact_sha256=None,
                     **overrides):
    """Install a downloaded ES-DE release artifact.

    Serialized on the module work lock (see ``_work_lock``).
    """
    with _work_lock:
        return _install_artifact(
            artifact_path,
            version=version,
            artifact_sha256=artifact_sha256,
            **overrides,
        )


def _install_artifact(artifact_path, version=None, artifact_sha256=None,
                      **overrides):
    """Install a downloaded ES-DE release artifact (.dmg or AppImage).

    Places the app at the platform install location (replacing any
    previous install — the update flow backs that up first) and
    records the install in the setup state. Never raises for
    expected failures — the result dict carries ``error``.
    """
    result = {
        "success": False,
        "error": "",
        "version": None,
        "path": None,
        "install": None,
    }

    def _finish():
        try:
            result["install"] = check_install(**overrides)
        except Exception:
            result["install"] = None
        return result

    env = _resolve(overrides)
    os_name = vpmu_setup._norm_os(env["os_name"])
    artifact_path = Path(artifact_path)
    if not artifact_path.is_file():
        result["error"] = "The downloaded ES-DE file was not found."
        return _finish()
    dest = primary_install_path(**overrides)
    if dest is None:
        result["error"] = (
            "ES-DE App installs are only supported on macOS and Linux."
        )
        return _finish()

    tmp_dir = Path(tempfile.mkdtemp(prefix="esde-app-install-"))
    try:
        name = artifact_path.name.lower()
        if os_name == "Darwin":
            if not name.endswith(".dmg"):
                result["error"] = "Expected the macOS .dmg release file."
                return _finish()
            staged = _extract_app_from_dmg(artifact_path, tmp_dir)
            _place_bundle(staged, dest)
            _clear_quarantine(dest)
        elif os_name == "Linux":
            if not name.endswith(".appimage"):
                result["error"] = "Expected the Linux AppImage release file."
                return _finish()
            vpmu_setup._copy_atomic(artifact_path, dest)
            os.chmod(dest, 0o755)
        else:
            result["error"] = (
                "ES-DE App installs are only supported on macOS and Linux."
            )
            return _finish()

        # The bundle's own version wins over the caller's claim on
        # macOS; the AppImage record trusts the release version.
        recorded_version = version
        detected = bundle_version(dest)
        if detected:
            recorded_version = detected
        state = {
            "version": recorded_version,
            "path": str(dest),
            "platform": os_name,
            "machine": env["machine"],
            "artifact_name": artifact_path.name,
            "artifact_sha256": artifact_sha256,
            "artifact_size": artifact_path.stat().st_size,
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_state(env["support_dir"], state)
        result["version"] = recorded_version
        result["path"] = str(dest)
        result["success"] = True
        return _finish()
    except Exception as e:
        logger.warning(f"ES-DE install failed: {e}")
        result["error"] = f"ES-DE could not be installed: {e}"
        return _finish()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── Remove ──────────────────────────────────────────────────────────


def remove_install(**overrides):
    """Remove ES-DE, refusing while another ES-DE file operation
    (install, background update, rollback) is in progress — see
    ``_work_lock``. The refusal carries an install snapshot so the
    drawer can render as usual."""
    if not _work_lock.acquire(blocking=False):
        result = {
            "success": False,
            "error": (
                "Another ES-DE operation (install, update, or roll "
                "back) is in progress. Wait for it to finish, then "
                "remove ES-DE."
            ),
            "removed": [],
            "failed": [],
            "install": None,
        }
        try:
            result["install"] = check_install(**overrides)
        except Exception:
            result["install"] = None
        return result
    try:
        return _remove_install(**overrides)
    finally:
        _work_lock.release()


def _remove_install(**overrides):
    """Remove the ES-DE application and everything this tool added.

    Deletes, in order: the setup record, the update backups and any
    leftover downloads, then the installed app itself (the recorded
    path and any platform candidate location). The user's ES-DE
    data tree (``~/ES-DE`` — settings, ROMs, scraped media) is
    never touched, so reinstalling later picks the setup back up.

    Refused while ES-DE is running and while a background update is
    in flight. If the setup record cannot be deleted the remove
    stops before touching anything else, matching the other tools:
    a surviving record would keep reporting an install that is no
    longer there. Never raises for expected failures — the result
    dict carries ``error``; partial failures are named in
    ``failed`` and flip ``success`` off.
    """
    result = {
        "success": False,
        "error": "",
        "removed": [],
        "failed": [],
        "install": None,
    }

    def _finish():
        try:
            result["install"] = check_install(**overrides)
        except Exception:
            result["install"] = None
        return result

    try:
        env = _resolve(overrides)
        support = env["support_dir"]

        if esde_running():
            result["error"] = (
                "ES-DE is running. Close it first, then remove it."
            )
            return _finish()

        try:
            from backend.services import esde_app_update

            update_thread = esde_app_update._run_thread
        except Exception:
            update_thread = None
        if update_thread is not None and update_thread.is_alive():
            result["error"] = (
                "An ES-DE update is in progress. Wait for it to "
                "finish, then remove ES-DE."
            )
            return _finish()

        removed = result["removed"]
        failed = result["failed"]

        def _rmtree(path, label):
            path = Path(path)
            if not path.exists():
                return
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                removed.append(label)
            except OSError as e:
                logger.warning(f"ES-DE remove: could not delete {path}: {e}")
                failed.append(label)

        def _unlink(path, label):
            path = Path(path)
            if not path.is_file():
                return
            try:
                path.unlink()
                removed.append(label)
            except OSError as e:
                logger.warning(f"ES-DE remove: could not delete {path}: {e}")
                failed.append(label)

        # (1) The setup record goes first, and the remove stops if
        # it cannot be deleted (see docstring).
        _unlink(_state_path(support), "state")
        if "state" in failed:
            result["error"] = (
                "Remove stopped: VPX Manager's ES-DE setup record "
                "could not be deleted, so the app itself was left in "
                "place. Close anything that might be using that "
                "file and try again."
            )
            return _finish()

        # (2) Update backups and leftover downloads (a surviving
        # backup would let Roll back reinstall ES-DE after the
        # remove).
        try:
            from backend.services import esde_app_update

            _rmtree(esde_app_update._backups_dir(support), "backups")
            _rmtree(esde_app_update._downloads_dir(support), "downloads")
        except Exception as e:
            logger.warning(f"ES-DE remove: backups step failed: {e}")
            failed.append("backups")

        # (3) The installed app: the recorded path plus every
        # platform candidate location that exists.
        targets = []
        found = find_installed(**overrides)
        if found["path"] is not None:
            targets.append(found["path"])
        for cand in install_candidates(**overrides):
            if cand not in targets and cand.exists():
                targets.append(cand)
        for target in targets:
            _rmtree(target, "app")

        result["success"] = not failed
        if failed:
            result["error"] = (
                "Some parts of ES-DE could not be removed: "
                + ", ".join(failed)
                + "."
            )
        return _finish()
    except Exception as e:
        logger.warning(f"ES-DE remove failed: {e}")
        result["error"] = f"ES-DE could not be removed: {e}"
        return _finish()
