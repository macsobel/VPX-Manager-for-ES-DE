"""VPX Standalone setup service: install locations, detection,
artifact install, and removal for Visual Pinball X itself.

The sibling tools (Head Tracking, VPMU) manage *plugins inside* a
VPX install; this one manages the VPX standalone build itself —
the ``VPinballX_BGFX`` app on macOS and the flat standalone tree
on Linux — downloaded from the official vpinball/vpinball GitHub
releases (or supplied by the user from a GitHub Actions run; see
:mod:`backend.services.vpx_standalone_update`).

Placement, from the real artifacts (verified Dec 17, 2026):

- macOS release DMGs hold one folder containing
  ``VPinballX_BGFX.app`` (plus an Applications symlink). The app
  is copied into ``/Applications`` — or into the folder holding
  the app the user configured in Settings
  (``vpx_standalone_app_path``), when that setting resolves to a
  bundle, so the tool replaces the copy VPX is actually launched
  from.
- Linux release tarballs are a flat tree (the ``VPinballX_BGFX``
  executable, its shared libraries, ``plugins/``, ``assets/``,
  ``docs/``) extracted into a folder the manager owns:
  ``$XDG_DATA_HOME/VPXStandalone`` (default
  ``~/.local/share/VPXStandalone``).

Version truth: the version comes from the installed software
itself. Every standalone executable embeds a banner string —
``v10.9.0 Beta (Rev. 7328 (01908a0fb), macos BGFX 64bits)`` —
which :func:`probe_binary_version` reads out of the binary, for
managed and adopted installs alike. The macOS bundle's
Info.plist is *not* a version source: CFBundleShortVersionString
and CFBundleVersion are both just "10.9.0" with no build number
(Beta 1 and Beta 2 plists are identical; it is also all Finder
shows), so the plist only sanity-checks that a bundle is VPX.
The install record is the fallback when probing fails, and
still records what the tool itself installed.

Installs the manager did not make are *adopted*: a build found
at the managed location (or the configured VPX path) is treated
as installed, offered Update and Remove, and backed up (with
backup metadata synthesized from the probed version) before an
update replaces it.

Removal never touches the VPX *user* folders
(``~/Library/Application Support/VPinballX``,
``~/.local/share/VPinballX``), tables, ROMs, or the manager's own
settings — only the installed build, this tool's backups, and its
setup record.

Pure stdlib. Every public function takes optional overrides
(``home``, ``os_name``, ``machine``, ``support_dir``,
``apps_dir``, ``install_root``, ``configured_app_path``) so tests
can point it at synthetic trees. Process/ini helpers are shared
with :mod:`backend.services.vpmu_setup`.
"""

import json
import logging
import os
import platform
import plistlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from backend.core.config import config as _app_config
from backend.services import vpmu_setup

logger = logging.getLogger(__name__)

# One VPX Standalone file operation at a time: install, remove,
# the background download/install, and rollback all mutate the
# same install location, backups, and setup record. Same protocol
# as headtracking_setup._work_lock: the update path holds this
# lock for a whole install; remove takes it without waiting and
# refuses while it is held. RLock: the update path calls
# install_artifact on the same thread.
_work_lock = threading.RLock()

_STATE_NAME = "vpx-standalone-setup-state.json"
BACKUP_DIR_NAME = "vpx-standalone-backups"

# Releases older than this are never offered (Aaron, Dec 17,
# 2026: "10.8 stable is ancient. 10.9 beta should be the floor.").
MIN_RELEASE_VERSION = (10, 9, 0)

_TAG_RE = re.compile(
    r"^v?(\d+(?:\.\d+)*)(?:-(\d+)(?:-([0-9a-fA-F]+))?)?$"
)
_TAG_IN_NAME_RE = re.compile(r"(\d+(?:\.\d+)+)-(\d+)-([0-9a-fA-F]{7,})")
_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")

# The version banner embedded in every standalone executable,
# e.g. "v10.9.0 Beta (Rev. 7328 (01908a0fb), macos BGFX 64bits)"
# (verified in the real Beta 2 macOS and Linux binaries,
# Dec 17, 2026). [^\x00] keeps the match inside one string.
_BANNER_RE = re.compile(
    rb"v(\d+)\.(\d+)\.(\d+)[^\x00]{0,48}?\(Rev\.\s*(\d+)\s*"
    rb"\(([0-9a-fA-F]{7,40})\)"
)
_PROBE_CHUNK = 1024 * 1024
_PROBE_OVERLAP = 512


# ── Versions ────────────────────────────────────────────────────────


def parse_tag(value):
    """Parse a release tag / version string.

    ``"v10.9.0-7328-01908a0fb"`` -> ``{"version": "10.9.0",
    "parts": (10, 9, 0), "build": 7328, "sha": "01908a0fb"}``.
    A bare ``"10.9.0"`` (what the macOS plist reports) parses with
    ``build``/``sha`` None. Returns None when unparseable.
    """
    if not isinstance(value, str):
        return None
    m = _TAG_RE.match(value.strip())
    if not m:
        return None
    try:
        parts = tuple(int(p) for p in m.group(1).split("."))
    except ValueError:
        return None
    return {
        "version": ".".join(str(p) for p in parts),
        "parts": parts,
        "build": int(m.group(2)) if m.group(2) else None,
        "sha": m.group(3),
    }


def parse_tag_in_name(name):
    """The tag embedded in an artifact filename, or None.

    Release and Actions artifact names share one scheme, e.g.
    ``VPinballX-10.9.0-7363-342985cfb-macos-arm64-Release.dmg``.
    """
    if not isinstance(name, str):
        return None
    m = _TAG_IN_NAME_RE.search(name)
    if not m:
        return None
    try:
        parts = tuple(int(p) for p in m.group(1).split("."))
    except ValueError:
        return None
    return {
        "version": ".".join(str(p) for p in parts),
        "parts": parts,
        "build": int(m.group(2)),
        "sha": m.group(3),
    }


def version_key(parsed):
    """A comparable key from a parse_tag result (or raw string).

    (version parts padded to 3, build) — build numbers increase
    monotonically across the whole project, and a missing build
    (plist-only knowledge) sorts as 0, below any known build of
    the same version.
    """
    if isinstance(parsed, str):
        parsed = parse_tag(parsed)
    if not parsed:
        return None
    parts = (parsed["parts"] + (0, 0, 0))[:3]
    return (parts, parsed["build"] or 0)


def compare_versions(a, b):
    """-1/0/1 comparing two tags/version strings; None if either is bad."""
    ka, kb = version_key(a), version_key(b)
    if ka is None or kb is None:
        return None
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


def display_version(parsed):
    """``"10.9.0 (build 7328)"`` / ``"10.9.0"`` from a parsed tag."""
    if not parsed:
        return None
    if parsed.get("build"):
        return f"{parsed['version']} (build {parsed['build']})"
    return parsed["version"]


# ── State (the install record) ──────────────────────────────────────


def _support_dir(overrides):
    return vpmu_setup._support_dir(overrides)


def _state_path(support):
    return Path(support) / _STATE_NAME


def _read_state(support):
    try:
        data = json.loads(_state_path(support).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support, state):
    # Atomic write (temp file + os.replace, the headtracking
    # pattern): this record is the tool's trusted version source,
    # so a crash mid-write must never leave it truncated.
    support = Path(support)
    support.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(support), prefix=".vpx_standalone_setup.", suffix=".tmp"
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


# ── Locations ───────────────────────────────────────────────────────


def _configured_app_path(overrides):
    configured = overrides.get("configured_app_path")
    if configured is None:
        configured = getattr(_app_config, "vpx_standalone_app_path", None)
    return str(configured) if configured else ""


def _bundle_root(path):
    """The .app bundle root for a bundle path or a path inside one.

    Local copy of pinone_sdl_patch._bundle_root (that module is
    macOS-patch-specific; this one is shared by both platforms).
    """
    if not path:
        return None
    path = Path(os.path.expanduser(str(path)))
    if path.suffix == ".app":
        return path
    for parent in (path, *path.parents):
        if parent.suffix == ".app":
            return parent
    if (path / "Contents" / "Frameworks").is_dir():
        return path
    return None


def _apps_dir(overrides):
    """Where a macOS install goes: the configured bundle's folder
    when Settings names one, else /Applications."""
    if overrides.get("apps_dir"):
        return Path(overrides["apps_dir"])
    bundle = _bundle_root(_configured_app_path(overrides))
    if bundle is not None:
        return bundle.parent
    return Path("/Applications")


def linux_install_root(overrides=None):
    """The manager-owned folder a Linux install lives in."""
    overrides = overrides or {}
    if overrides.get("install_root"):
        return Path(overrides["install_root"])
    home = Path(overrides["home"]) if overrides.get("home") else Path.home()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and not overrides.get("home") else home / ".local" / "share"
    return base / "VPXStandalone"


def _plist_version(app):
    """CFBundleShortVersionString of a .app bundle, or None.

    A sanity check only — the plist carries no build number, so
    it is never the installed build's identity (see the module
    docstring); it is the last-resort coarse version when neither
    the binary probe nor the install record knows anything.
    """
    if not app:
        return None
    plist_path = Path(app) / "Contents" / "Info.plist"
    if not plist_path.is_file():
        return None
    try:
        with open(plist_path, "rb") as fh:
            plist = plistlib.load(fh)
        short = plist.get("CFBundleShortVersionString")
        return str(short).strip() if short else None
    except Exception:
        return None


def probe_binary_version(binary_path, _chunk_size=_PROBE_CHUNK):
    """The version embedded in a standalone executable, or None.

    Scans the binary for its version banner
    (``v10.9.0 Beta (Rev. 7328 (01908a0fb), ...)``) and returns a
    parse_tag-shaped dict ``{"version", "parts", "build",
    "sha"}``. The scan reads bounded chunks with a small overlap
    (a banner straddling a chunk boundary is still found), so
    memory use stays flat even though the binary is ~100 MB.
    Works for the macOS bundle executable and the Linux tree's
    ``VPinballX_BGFX`` alike — both embed the same banner.
    """
    if not binary_path:
        return None
    path = Path(binary_path)
    if not path.is_file():
        return None
    try:
        with open(path, "rb") as fh:
            tail = b""
            while True:
                chunk = fh.read(_chunk_size)
                if not chunk:
                    return None
                data = tail + chunk
                m = _BANNER_RE.search(data)
                if m:
                    parts = tuple(int(m.group(i)) for i in (1, 2, 3))
                    return {
                        "version": ".".join(str(p) for p in parts),
                        "parts": parts,
                        "build": int(m.group(4)),
                        "sha": m.group(5).decode("ascii"),
                    }
                tail = data[-_PROBE_OVERLAP:]
    except OSError:
        return None


def _bundle_executable(app):
    """The executable inside a .app bundle, or None.

    Named by the bundle's CFBundleExecutable when the plist
    provides one; otherwise the first file in Contents/MacOS.
    """
    if not app:
        return None
    macos_dir = Path(app) / "Contents" / "MacOS"
    plist_path = Path(app) / "Contents" / "Info.plist"
    exe_name = None
    try:
        with open(plist_path, "rb") as fh:
            exe_name = plistlib.load(fh).get("CFBundleExecutable")
    except Exception:
        exe_name = None
    if exe_name:
        candidate = macos_dir / str(exe_name)
        if candidate.is_file():
            return candidate
    if macos_dir.is_dir():
        try:
            files = sorted(p for p in macos_dir.iterdir() if p.is_file())
        except OSError:
            return None
        if files:
            return files[0]
    return None


def _find_linux_binary(root):
    """The VPX executable at the top of an install tree, or None.

    The real tarball's binary is ``VPinballX_BGFX``; the name is
    read from the tree, never assumed — any executable file whose
    name starts with ``VPinballX`` qualifies.
    """
    if not root:
        return None
    root = Path(root)
    if not root.is_dir():
        return None
    candidates = []
    for entry in sorted(root.iterdir()):
        if (
            entry.is_file()
            and entry.name.startswith("VPinballX")
            and os.access(entry, os.X_OK)
        ):
            candidates.append(entry)
    if not candidates:
        # A freshly extracted tree may have lost its exec bits.
        for entry in sorted(root.iterdir()):
            if entry.is_file() and entry.name.startswith("VPinballX"):
                candidates.append(entry)
    return candidates[0] if candidates else None


def detect_install(**overrides):
    """What VPX standalone build is at the managed location.

    Returns a dict: ``exists``, ``path``, ``managed`` (True when
    the manager's install record names this exact location),
    ``record`` (the install record or None), ``probed`` (the
    version parsed from the executable's embedded banner, or
    None), ``version`` (display string), ``version_key``,
    ``plist_version`` (macOS sanity check / last-resort coarse
    fallback), and ``binary_name`` (Linux).

    An install with no record is *adopted*: it is reported as
    installed, with its version probed from the binary. The
    version resolution order is probe, then the install record,
    then (macOS) the plist's coarse marketing version.
    """
    os_name = vpmu_setup._norm_os(overrides.get("os_name"))
    support = _support_dir(overrides)
    record = _read_state(support)
    result = {
        "exists": False,
        "path": None,
        "managed": False,
        "record": record or None,
        "probed": None,
        "version": None,
        "version_key": None,
        "plist_version": None,
        "binary_name": None,
    }
    if os_name == "Darwin":
        app = None
        configured = _bundle_root(_configured_app_path(overrides))
        if configured is not None and configured.is_dir():
            app = configured
        if app is None and record.get("app_path"):
            candidate = Path(record["app_path"])
            if candidate.is_dir():
                app = candidate
        if app is None:
            app = vpmu_setup.find_vpx_app(
                home=overrides.get("home"), os_name=os_name
            )
            # find_vpx_app only searches /Applications + ~/Applications;
            # honor an apps_dir override (tests, unusual setups).
            if app is None and overrides.get("apps_dir"):
                apps = sorted(
                    p for p in Path(overrides["apps_dir"]).glob("VPinballX*.app")
                    if p.is_dir()
                )
                app = apps[0] if apps else None
        if app is None:
            return result
        result["exists"] = True
        result["path"] = str(app)
        result["plist_version"] = _plist_version(app)
        result["probed"] = probe_binary_version(_bundle_executable(app))
        if record.get("app_path") and Path(record["app_path"]) == Path(app):
            result["managed"] = True
    elif os_name == "Linux":
        root = linux_install_root(overrides)
        binary = _find_linux_binary(root)
        if binary is None:
            return result
        result["exists"] = True
        result["path"] = str(root)
        result["binary_name"] = binary.name
        result["probed"] = probe_binary_version(binary)
        if record.get("install_path") and Path(record["install_path"]) == root:
            result["managed"] = True
    else:
        return result

    if result["probed"]:
        # The software itself is the version source, for managed
        # and adopted installs alike.
        result["version"] = display_version(result["probed"])
        result["version_key"] = version_key(result["probed"])
        return result
    if result["managed"] and record:
        parsed = {
            "version": record.get("version"),
            "parts": tuple(record.get("version_parts") or ()),
            "build": record.get("build"),
            "sha": record.get("sha"),
        }
        if parsed["version"] and parsed["parts"]:
            result["version"] = display_version(parsed)
            result["version_key"] = version_key(parsed)
    if result["version"] is None and result["plist_version"]:
        # Probing failed and no record knows the build: the
        # plist's coarse version is all that is known.
        result["version"] = result["plist_version"]
        result["version_key"] = version_key(result["plist_version"])
    return result


def separate_install_note(**overrides):
    """Path of a *different* VPX the user's Settings point at, or None.

    The tool manages one location; if Settings launch a VPX from
    somewhere else, ES-DE keeps using that copy — the drawer says
    so instead of silently managing a build nothing launches.
    """
    detected = detect_install(**overrides)
    os_name = vpmu_setup._norm_os(overrides.get("os_name"))
    configured_raw = _configured_app_path(overrides)
    if os_name == "Darwin":
        configured = _bundle_root(configured_raw)
        if configured is not None and configured.exists() and detected["path"] is None:
            return str(configured)
        return None
    if os_name == "Linux":
        if not configured_raw:
            return None
        configured = Path(os.path.expanduser(configured_raw))
        if not configured.is_absolute() or not configured.exists():
            return None
        root = linux_install_root(overrides)
        if configured == root or root in configured.parents:
            return None
        return str(configured)
    return None


# ── Artifact handling ───────────────────────────────────────────────


def _unsafe_name(name):
    parts = [p for p in str(name).replace("\\", "/").split("/") if p]
    return (
        os.path.isabs(str(name))
        or str(name).startswith(("/", "\\"))
        or ".." in parts
    )


def _extract_zip(zip_path, dest):
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if _unsafe_name(info.filename):
                raise ValueError("unsafe path in archive")
            if info.is_dir():
                continue
            if info.create_system == 3 and (
                (info.external_attr >> 16) & 0o170000
            ) not in (0, 0o100000):
                raise ValueError("unsupported special entry in archive")
        zf.extractall(dest)


def _extract_tarball(tar_path, dest):
    with tarfile.open(tar_path, "r:*") as tar:
        members = tar.getmembers()
        for member in members:
            if _unsafe_name(member.name):
                raise ValueError("unsafe path in archive")
            if not (member.isfile() or member.isdir()):
                raise ValueError("unsupported link or special entry in archive")
        try:
            tar.extractall(dest, members=members, filter="data")
        except TypeError:
            tar.extractall(dest, members=members)


def find_app_in_tree(root):
    """A VPinballX .app in a tree (the app itself, at the top, or
    one folder down — the release DMG's layout), or None.

    Never follows symlinks (so an Applications drop-link inside a DMG
    can never escape into /Applications) and rejects unrelated .app
    bundles that are not VPinballX.
    """
    if not root:
        return None
    root = Path(root)
    if root.is_symlink():
        return None
    if root.suffix == ".app" and root.is_dir():
        return root if _is_vpx_app_bundle(root) else None
    if not root.is_dir():
        return None
    candidates = []

    def _scan(folder, depth):
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir() and entry.suffix == ".app":
                if _is_vpx_app_bundle(entry):
                    candidates.append(entry)
            elif entry.is_dir() and depth < 2:
                _scan(entry, depth + 1)

    _scan(root, 0)
    if not candidates:
        return None
    for cand in candidates:
        if cand.name.startswith("VPinballX"):
            return cand
    return candidates[0]


def _is_vpx_app_bundle(app_path):
    """True when ``app_path`` looks like a VPinballX .app bundle."""
    p = Path(app_path)
    if p.name.startswith("VPinballX"):
        return True
    exe = _bundle_executable(p)
    return bool(exe and exe.name.startswith("VPinballX"))


def find_linux_tree(root):
    """The folder holding a standalone Linux tree (the folder
    itself or one level down), or None."""
    if not root:
        return None
    root = Path(root)
    if _find_linux_binary(root) is not None:
        return root
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            if entry.is_dir() and _find_linux_binary(entry) is not None:
                return entry
    return None


def _app_from_dmg(dmg_path, staging):
    """Mount a DMG read-only and copy the .app inside into staging.

    macOS only (hdiutil). Returns the staged .app path.
    """
    if vpmu_setup._norm_os(None) != "Darwin":
        raise RuntimeError("DMG install is only supported on macOS")
    mount = Path(tempfile.mkdtemp(prefix="vpx-dmg-"))
    try:
        proc = subprocess.run(
            [
                "hdiutil", "attach", "-nobrowse", "-readonly",
                "-mountpoint", str(mount), str(dmg_path),
            ],
            input="Y\n",
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                "macOS could not open the disk image"
                + (f": {proc.stderr.strip()}" if proc.stderr else "")
            )
        try:
            app = find_app_in_tree(mount)
            if app is None:
                raise RuntimeError(
                    "That disk image does not contain a VPinballX app."
                )
            dest = Path(staging) / app.name
            shutil.copytree(app, dest, symlinks=True)
            return dest
        finally:
            subprocess.run(
                ["hdiutil", "detach", str(mount), "-quiet"],
                capture_output=True, check=False,
            )
    finally:
        shutil.rmtree(mount, ignore_errors=True)


def _stage_payload(artifact_path, staging):
    """Turn a downloaded/supplied artifact into a staged install.

    Accepts the shapes this tool can be handed:

    - a macOS ``.dmg`` (release or Actions artifact file),
    - a Linux ``.tar.gz`` (release or Actions artifact file),
    - a ``.zip`` wrapping exactly one of those (how GitHub serves
      Actions artifact downloads — the artifacts are uploaded
      unarchived, so the download zip wraps the single file), or
      wrapping an already-extracted tree.

    Returns ``("app", app_path)`` or ``("tree", tree_path)`` with
    paths inside ``staging``. Raises ValueError with a user-facing
    message when the payload is not a VPX standalone build.
    """
    artifact_path = Path(artifact_path)
    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    name = artifact_path.name.lower()

    payload = artifact_path
    if name.endswith(".zip"):
        unpacked = staging / "unzipped"
        try:
            _extract_zip(artifact_path, unpacked)
        except (zipfile.BadZipFile, OSError, ValueError) as e:
            raise ValueError(f"That zip file could not be read: {e}")
        inner = [
            p for p in unpacked.rglob("*")
            if p.is_file() and (
                p.name.lower().endswith(".dmg")
                or p.name.lower().endswith(".tar.gz")
                or p.name.lower().endswith(".tgz")
            )
        ]
        if len(inner) == 1:
            payload = inner[0]
            name = payload.name.lower()
        else:
            app = find_app_in_tree(unpacked)
            if app is not None:
                return ("app", app)
            tree = find_linux_tree(unpacked)
            if tree is not None:
                return ("tree", tree)
            raise ValueError(
                "That zip does not contain a VPX standalone build "
                "(expected a .dmg, a .tar.gz, or the extracted build)."
            )

    if name.endswith(".dmg"):
        return ("app", _app_from_dmg(payload, staging / "dmg"))
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        extracted = staging / "extracted"
        try:
            _extract_tarball(payload, extracted)
        except (tarfile.TarError, OSError, ValueError) as e:
            raise ValueError(f"That package could not be read: {e}")
        tree = find_linux_tree(extracted)
        if tree is None:
            raise ValueError(
                "That package does not contain a VPX standalone "
                "Linux build (no VPinballX executable inside)."
            )
        return ("tree", tree)
    raise ValueError(
        "That file is not a VPX standalone package VPX Manager can "
        "install (expected a .dmg, .tar.gz, or an Actions artifact .zip)."
    )


# ── Backups ─────────────────────────────────────────────────────────


def _backups_dir(support):
    return Path(support) / BACKUP_DIR_NAME


def latest_backup(support):
    """Newest backup summary {name, version, created, path, meta} or None."""
    try:
        base = _backups_dir(support)
        if not base.is_dir():
            return None
        candidates = []
        for entry in base.iterdir():
            meta_path = entry / "backup.json"
            if not entry.is_dir() or not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            candidates.append(
                {
                    "name": entry.name,
                    "version": meta.get("version"),
                    "created": meta.get("created"),
                    "path": entry,
                    "meta": meta,
                }
            )
        if not candidates:
            return None
        candidates.sort(
            key=lambda c: (
                c["created"] if isinstance(c["created"], str) else "",
                c["name"],
            )
        )
        return candidates[-1]
    except Exception:
        return None


def _move_tree(src, dest):
    """Move a folder, falling back to copy+delete across devices."""
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(str(src), str(dest))


def _backup_record_for(support, install_path, os_name):
    """The record a backup of ``install_path`` should be filed under.

    The install record when it knows a version; for an adopted
    install (no record, or a record without a version) the
    metadata is synthesized from the existing build's probed
    binary banner, so the backup — and a later rollback — knows
    exactly what it holds.
    """
    record = _read_state(support)
    if record.get("version"):
        return record
    if os_name == "Darwin":
        exe = _bundle_executable(install_path)
    else:
        exe = _find_linux_binary(install_path)
    probed = probe_binary_version(exe) if exe else None
    if probed:
        record = dict(record)
        record.update(
            {
                "version": probed["version"],
                "build": probed["build"],
                "sha": probed["sha"],
            }
        )
        record.setdefault("source", "adopted")
    return record


def _make_backup(support, install_path, record):
    """Move the current install into a dated backup folder.

    The install is *moved* (not copied): it is being replaced
    anyway, and a rename is instant even for a full VPX tree.
    Returns the backup folder Path, or None when there is nothing
    to back up.
    """
    install_path = Path(install_path)
    if not install_path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    label = (record or {}).get("version") or "unknown"
    dest = _backups_dir(support) / f"{label}-{stamp}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    _move_tree(install_path, dest / "install")
    meta = {
        "version": (record or {}).get("version"),
        "build": (record or {}).get("build"),
        "tag": (record or {}).get("tag"),
        "source": (record or {}).get("source"),
        "track": (record or {}).get("track"),
        "channel": (record or {}).get("channel"),
        "run_id": (record or {}).get("run_id"),
        "head_sha": (record or {}).get("head_sha"),
        "run_date": (record or {}).get("run_date"),
        "install_path": str(install_path),
        "created": datetime.now(timezone.utc).isoformat(),
    }
    (dest / "backup.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )
    return dest


# ── Install ─────────────────────────────────────────────────────────


def install_artifact(artifact_path, record, **overrides):
    """Install a VPX standalone artifact, serialized on the work lock."""
    with _work_lock:
        return _install_artifact(artifact_path, record, **overrides)


def _install_artifact(artifact_path, record, **overrides):
    """Install ``artifact_path`` (DMG / tarball / Actions zip).

    ``record`` carries the version provenance (source, channel,
    tag, run info) decided by the caller; it is merged into the
    install record this writes. Any existing install at the
    managed location is moved to a dated backup first; if placing
    the new build fails, the backup is moved back. VPX must not be
    running — the caller checks, and this re-checks before the
    swap. Never raises for expected failures — the result dict
    carries ``error``.
    """
    result = {
        "success": False,
        "error": "",
        "version": None,
        "install_path": None,
        "backup": None,
    }
    try:
        os_name = vpmu_setup._norm_os(overrides.get("os_name"))
        if os_name not in ("Darwin", "Linux"):
            result["error"] = (
                "VPX Standalone install is only supported on macOS "
                "and Linux."
            )
            return result
        artifact_path = Path(artifact_path)
        if not artifact_path.is_file():
            result["error"] = "The VPX package file was not found."
            return result
        if vpmu_setup.vpx_running():
            result["error"] = (
                "Visual Pinball X is running. Close it, then try "
                "again — its files are never replaced while it is open."
            )
            return result

        support = _support_dir(overrides)
        staging = Path(tempfile.mkdtemp(prefix="vpx-standalone-install-"))
        try:
            kind, staged = _stage_payload(artifact_path, staging)
            if os_name == "Darwin" and kind != "app":
                result["error"] = (
                    "That package is a Linux build, but this is a "
                    "Mac. Download the macOS build instead."
                )
                return result
            if os_name == "Linux" and kind != "tree":
                result["error"] = (
                    "That package is a macOS build, but this is a "
                    "Linux system. Download the Linux build instead."
                )
                return result

            backup = None
            if os_name == "Darwin":
                apps_dir = _apps_dir(overrides)
                apps_dir.mkdir(parents=True, exist_ok=True)
                target = apps_dir / staged.name
                backup_restore_path = target
                if target.exists():
                    backup = _make_backup(
                        support,
                        target,
                        _backup_record_for(support, target, os_name),
                    )
                else:
                    # If an existing copy was detected elsewhere (e.g.
                    # /Applications/Games/VPinballX_BGFX.app), move it into
                    # backup instead of leaving a duplicate on disk.
                    existing = detect_install(**overrides)
                    existing_raw = existing.get("path") or separate_install_note(**overrides)
                    if existing_raw:
                        existing_path = Path(existing_raw)
                        if existing_path.exists() and existing_path.resolve() != target.resolve():
                            backup = _make_backup(
                                support,
                                existing_path,
                                _backup_record_for(support, existing_path, os_name),
                            )
                            backup_restore_path = existing_path
                tmp_dest = apps_dir / (staged.name + ".tmp-vpxsa")
                if tmp_dest.exists():
                    shutil.rmtree(tmp_dest)
                try:
                    shutil.copytree(staged, tmp_dest, symlinks=True)
                    os.replace(tmp_dest, target)
                except Exception:
                    shutil.rmtree(tmp_dest, ignore_errors=True)
                    if backup is not None and not backup_restore_path.exists():
                        _move_tree(backup / "install", backup_restore_path)
                    raise
                # Clear quarantine so first launch is not blocked
                # by Gatekeeper's downloaded-file prompt (best effort).
                try:
                    subprocess.run(
                        ["xattr", "-dr", "com.apple.quarantine", str(target)],
                        capture_output=True, check=False,
                    )
                except (FileNotFoundError, OSError):
                    pass
                new_record = dict(record or {})
                new_record.update(
                    {
                        "app_path": str(target),
                        "install_path": str(target),
                        "plist_version": _plist_version(target),
                    }
                )
            else:
                root = linux_install_root(overrides)
                root.parent.mkdir(parents=True, exist_ok=True)
                if root.exists():
                    backup = _make_backup(
                        support,
                        root,
                        _backup_record_for(support, root, os_name),
                    )
                tmp_dest = root.parent / (root.name + ".tmp-vpxsa")
                if tmp_dest.exists():
                    shutil.rmtree(tmp_dest)
                try:
                    shutil.copytree(staged, tmp_dest, symlinks=True)
                    os.replace(tmp_dest, root)
                except Exception:
                    shutil.rmtree(tmp_dest, ignore_errors=True)
                    if backup is not None and not root.exists():
                        _move_tree(backup / "install", root)
                    raise
                binary = _find_linux_binary(root)
                if binary is not None and not os.access(binary, os.X_OK):
                    try:
                        binary.chmod(0o755)
                    except OSError:
                        pass
                new_record = dict(record or {})
                new_record.update(
                    {
                        "install_path": str(root),
                        "binary_name": binary.name if binary else None,
                    }
                )

            new_record["installed_at"] = datetime.now(timezone.utc).isoformat()
            parsed = parse_tag(new_record.get("tag")) or parse_tag_in_name(
                new_record.get("asset_name") or ""
            )
            if parsed:
                new_record["version"] = parsed["version"]
                new_record["version_parts"] = list(parsed["parts"])
                new_record["build"] = parsed["build"]
                new_record["sha"] = parsed["sha"]
            _write_state(support, new_record)
            result["backup"] = backup.name if backup else None
            result["install_path"] = new_record.get("install_path")
            result["version"] = display_version(parsed) if parsed else None
            result["success"] = True
            return result
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    except ValueError as e:
        result["error"] = str(e)
        return result
    except Exception as e:
        logger.warning(f"VPX Standalone install failed: {e}")
        result["error"] = f"VPX Standalone could not be installed: {e}"
        return result


# ── Remove ──────────────────────────────────────────────────────────


def remove_install(**overrides):
    """Remove the managed VPX Standalone install, refusing while
    another VPX Standalone file operation is in progress."""
    if not _work_lock.acquire(blocking=False):
        return {
            "success": False,
            "error": (
                "Another VPX Standalone operation (install, update, "
                "or roll back) is in progress. Wait for it to "
                "finish, then remove VPX Standalone."
            ),
            "removed": [],
            "failed": [],
        }
    try:
        return _remove_install(**overrides)
    finally:
        _work_lock.release()


def _remove_install(**overrides):
    """Remove the VPX build at the managed location.

    Deletes the setup record and update state first (the remove
    stops if either cannot be deleted — a surviving record would
    misreport what is installed), then the update backups, then
    the installed build itself. Refused only while VPX is
    running. A build the manager did not install is adopted, not
    refused: it is removed like a managed one (Aaron, Dec 17,
    2026). The VPX user folders, tables, ROMs, and Settings are
    never touched. Never raises for expected failures — the
    result dict carries ``error``.
    """
    result = {"success": False, "error": "", "removed": [], "failed": []}
    try:
        support = _support_dir(overrides)
        if vpmu_setup.vpx_running():
            result["error"] = (
                "Visual Pinball X is running. Close it first, then "
                "remove VPX Standalone."
            )
            return result
        try:
            from backend.services import vpx_standalone_update

            update_thread = vpx_standalone_update._run_thread
        except Exception:
            update_thread = None
        if update_thread is not None and update_thread.is_alive():
            result["error"] = (
                "A VPX Standalone download or install is in "
                "progress. Wait for it to finish, then remove."
            )
            return result

        detected = detect_install(**overrides)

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
                logger.warning(f"VPX Standalone remove: {path}: {e}")
                failed.append(label)

        def _unlink(path, label):
            path = Path(path)
            if not path.is_file():
                return
            try:
                path.unlink()
                removed.append(label)
            except OSError as e:
                logger.warning(f"VPX Standalone remove: {path}: {e}")
                failed.append(label)

        # (1) Records first, with the abort gate: if either record
        # survives, stop before deleting the install it describes.
        _unlink(_state_path(support), "state")
        if "state" in failed:
            result["error"] = (
                "Remove stopped: VPX Manager's VPX Standalone "
                "setup record could not be deleted, so the install "
                "itself was left in place. Close anything that "
                "might be using that file and try again."
            )
            return result
        try:
            from backend.services import vpx_standalone_update

            _unlink(
                support / vpx_standalone_update.STATE_FILENAME,
                "update_state",
            )
        except Exception:
            pass
        if "update_state" in failed:
            result["error"] = (
                "Remove stopped: VPX Manager's VPX Standalone "
                "update record could not be deleted, so the "
                "install itself was left in place."
            )
            return result

        # (2) Backups (a leftover backup would let Roll back
        # reinstall VPX after the remove).
        _rmtree(_backups_dir(support), "backups")

        # (3) The installed build itself.
        if detected["exists"] and detected["path"]:
            _rmtree(detected["path"], "install")

        result["success"] = not failed
        if failed:
            result["error"] = (
                "Some parts of VPX Standalone could not be "
                "removed: " + ", ".join(failed) + "."
            )
        return result
    except Exception as e:
        logger.warning(f"VPX Standalone remove failed: {e}")
        result["error"] = f"VPX Standalone could not be removed: {e}"
        return result
