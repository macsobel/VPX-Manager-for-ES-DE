"""VPMU setup service: readiness checks, one-drop install, library audit.

VPMU (github.com/VPMUnleashed/vpmu) is a VPX plugin that lets Visual
Pinball X run Stern Spike tables. This service:

- checks whether the user's VPX install is ready for VPMU
  (:func:`check_readiness`),
- installs VPMU from an official release ``.tar.gz`` the *user*
  supplies (:func:`install_package`) — VPMU binaries are never bundled
  with VPX Manager; the placement rules mirror the package's own
  ``install.sh`` (v1.2.8), and
- audits the table library for Spike gaps (:func:`audit_library`).

Differences from the official installer: it refuses to run while VPX
is running; this service instead defers only the ``VPinballX.ini``
edit (recorded as ``ini_pending`` in the state file) and applies it on
a later readiness check once VPX is closed.

Pure stdlib. Every public function takes optional overrides
(``home``, ``os_name``, ``support_dir``, ``user_dir``, ``app``) so
tests can point it at synthetic trees.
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
from datetime import datetime
from pathlib import Path

from backend.core.config import config as _app_config
from backend.services import spike_service

logger = logging.getLogger(__name__)

# One VPMU file operation at a time: install, remove, the background
# update, and rollback all mutate the same plugin folder, scripts,
# kept package, and ini keys. The update service holds this lock for
# a whole update; install takes it (waiting out a quick remove);
# remove takes it without waiting and refuses while it is held, so
# an in-flight operation can never reinstall over a removal. RLock:
# the update path calls install_package on the same thread.
_work_lock = threading.RLock()

SCRIPTS = ("spike2.vbs", "cgc.vbs")
_MIN_VERSION = (10, 8, 1)
_USER_DIR_RE = re.compile(r"^10\.(\d+)$")
_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")


# ── Small ini reader/writer (plugin.cfg and VPinballX.ini) ──────────


def _parse_ini_text(text):
    """{section_lower: {key_lower: value}} from ini text.

    Sections and keys are case-insensitive; values are trimmed of
    surrounding whitespace and quotes.
    """
    data = {}
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and "]" in line:
            section = line[1 : line.index("]")].strip().lower()
            data.setdefault(section, {})
            continue
        if section is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        data[section][key.strip().lower()] = value.strip().strip("\"'")
    return data


def _read_ini_file(path):
    try:
        return _parse_ini_text(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def ini_get(path, section, key):
    """One value from an ini file (case-insensitive), or None."""
    if not path:
        return None
    return _read_ini_file(path).get(section.lower(), {}).get(key.lower())


def ini_set(path, section, key, value, only_if_empty=False):
    """Set one ini value, preserving the rest of the file.

    Line endings and unrelated content are preserved. The file is
    written via a temp file + ``os.replace``. Returns True when the
    file changed. With ``only_if_empty``, an existing non-empty value
    is left alone.
    """
    path = Path(path)
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
    except OSError:
        text = ""
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"

    def _ending(line):
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
        return newline

    section_lower = section.lower()
    key_lower = key.lower()
    current_section = None
    section_start = None  # index just past the section header
    section_end = None  # index of the next header (or len(lines))
    key_idx = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and "]" in stripped:
            name = stripped[1 : stripped.index("]")].strip().lower()
            if current_section == section_lower and section_end is None:
                section_end = i
            current_section = name
            if name == section_lower and section_start is None:
                section_start = i + 1
            continue
        if current_section == section_lower and "=" in stripped:
            k = stripped.split("=", 1)[0].strip().lower()
            if k == key_lower and key_idx is None:
                key_idx = i
    if section_start is not None and section_end is None:
        section_end = len(lines)

    if key_idx is not None:
        existing = lines[key_idx].split("=", 1)[1].strip().strip("\"'")
        if only_if_empty and existing:
            return False
        if existing == str(value):
            return False
        lines[key_idx] = f"{key} = {value}{_ending(lines[key_idx])}"
    elif section_start is not None:
        insert_at = section_end if section_end is not None else len(lines)
        # Keep a trailing blank line at the end of the section last.
        new_line = f"{key} = {value}{newline}"
        if insert_at == len(lines) and lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] = lines[-1] + newline
        lines.insert(insert_at, new_line)
    else:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] = lines[-1] + newline
        lines.append(f"[{section}]{newline}")
        lines.append(f"{key} = {value}{newline}")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.writelines(lines)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return True


# ── Platform / discovery ────────────────────────────────────────────


def _norm_os(os_name):
    name = (os_name or platform.system() or "").strip()
    if name.lower() in ("darwin", "macos", "mac", "osx"):
        return "Darwin"
    if name.lower().startswith("linux"):
        return "Linux"
    return name


def platform_libkey(os_name=None, machine=None):
    """The plugin.cfg [libraries] key for this platform."""
    os_name = _norm_os(os_name)
    machine = (machine or platform.machine() or "").lower()
    arm = machine in ("arm64", "aarch64")
    if os_name == "Darwin":
        return "macos.arm64" if arm else "macos.x64"
    return "linux.aarch64" if arm else "linux.x64"


def _vpx_base(home=None, os_name=None):
    """The folder holding the versioned VPX user folders."""
    os_name = _norm_os(os_name)
    if os_name == "Darwin":
        home = Path(home) if home else Path.home()
        return home / "Library" / "Application Support" / "VPinballX"
    if home is not None:
        return Path(home) / ".local" / "share" / "VPinballX"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "VPinballX"


def find_vpx_user_dir(home=None, os_name=None):
    """Newest "10.x" (x >= 8) VPX user folder, or None.

    Folders containing ``VPinballX.ini`` are preferred; when none has
    an ini, the newest versioned folder still wins (the ini then
    falls back to the app folder's copy — see :func:`_find_ini`).
    """
    base = _vpx_base(home, os_name)
    if not base.is_dir():
        return None
    candidates = []
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        m = _USER_DIR_RE.match(entry.name)
        if m and int(m.group(1)) >= 8:
            candidates.append((int(m.group(1)), entry))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0], reverse=True)
    for _minor, entry in candidates:
        if (entry / "VPinballX.ini").is_file():
            return entry
    return candidates[0][1]


def find_vpx_app(home=None, os_name=None):
    """The VPinballX .app bundle (macOS), or None.

    Checks the user's configured ``vpx_standalone_app_path`` first (when
    running against the live environment rather than an isolated test
    ``home``), then falls back to ``/Applications`` and ``~/Applications``.
    """
    if _norm_os(os_name) != "Darwin":
        return None
    if home is None:
        try:
            from backend.core.config import config as _app_config

            raw = getattr(_app_config, "vpx_standalone_app_path", None)
            if raw:
                p = Path(os.path.expanduser(str(raw)))
                for cand in (p, *p.parents):
                    if cand.suffix.lower() == ".app" and cand.is_dir():
                        return cand
        except Exception:
            pass
    roots = [Path("/Applications")]
    home = Path(home) if home else Path.home()
    roots.append(home / "Applications")
    for root in roots:
        if not root.is_dir():
            continue
        apps = sorted(p for p in root.glob("VPinballX*.app") if p.is_dir())
        if apps:
            return apps[0]
    return None


def _app_ini(app):
    """VPinballX.ini in/around the app bundle, if one exists."""
    if not app:
        return None
    app = Path(app)
    for folder in (app, app / "Contents", app.parent):
        if not folder.is_dir():
            continue
        for entry in folder.iterdir():
            if entry.is_file() and entry.name.lower() == "vpinballx.ini":
                return entry
    return None


def _find_ini(user_dir, app):
    if user_dir:
        ini = Path(user_dir) / "VPinballX.ini"
        if ini.is_file():
            return ini
        app_ini = _app_ini(app)
        if app_ini is not None:
            return app_ini
        return ini
    return _app_ini(app)


def vpx_version(user_dir, app):
    """VPX version string: folder name ("10.9"), refined by the app
    bundle's Info.plist CFBundleShortVersionString when available."""
    version = None
    if user_dir:
        name = Path(user_dir).name
        if _USER_DIR_RE.match(name):
            version = name
    if app:
        plist_path = Path(app) / "Contents" / "Info.plist"
        if plist_path.is_file():
            try:
                with open(plist_path, "rb") as f:
                    plist = plistlib.load(f)
                short = plist.get("CFBundleShortVersionString")
                if short:
                    version = str(short).strip()
            except Exception:
                pass
    return version


def version_ok(version):
    """True when ``version`` is >= 10.8.1.

    A bare "10.9" counts (10.9 > 10.8.1); a bare "10.8" does not —
    without a patch number it cannot be shown to be >= 10.8.1
    (:func:`vpx_version` refines it from the plist when it can).
    """
    if not version:
        return False
    m = _VERSION_RE.match(str(version).strip())
    if not m:
        return False
    try:
        parts = tuple(int(p) for p in m.group(1).split("."))
    except ValueError:
        return False
    if len(parts) == 2 and parts == (10, 8):
        return False
    padded = (parts + (0, 0, 0))[:3]
    return padded >= _MIN_VERSION


def vpx_running():
    """True when a VPinballX process is running."""
    try:
        if platform.system() == "Windows":
            proc = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq VPinballX*", "/NH", "/FO", "CSV"],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return False
            return any(
                line.lstrip('"').lower().startswith("vpinballx")
                for line in proc.stdout.splitlines()
            )
        proc = subprocess.run(
            ["pgrep", "^VPinballX"], capture_output=True, text=True
        )
        return proc.returncode == 0
    except (FileNotFoundError, OSError):
        return False


# ── Plugin folders and scripts ──────────────────────────────────────


def parse_plugin_cfg(path):
    """Parsed plugin.cfg ({section: {key: value}}, lowercased)."""
    return _read_ini_file(path)


def is_vpmu_plugin_dir(path, os_name=None):
    """True when ``path`` holds the VPMU plugin for this platform:
    plugin.cfg [configuration] id = "vpmu" and the library named for
    this platform in [libraries] exists inside it."""
    if not path:
        return False
    path = Path(path)
    cfg_path = path / "plugin.cfg"
    if not path.is_dir() or not cfg_path.is_file():
        return False
    cfg = _read_ini_file(cfg_path)
    if (cfg.get("configuration", {}).get("id") or "").lower() != "vpmu":
        return False
    lib = cfg.get("libraries", {}).get(platform_libkey(os_name=os_name))
    if not lib:
        return False
    try:
        lib_path = (path / lib).resolve()
        if not lib_path.is_relative_to(path.resolve()):
            return False
    except OSError:
        return False
    return lib_path.is_file()


def _plugin_version(path):
    if not path:
        return None
    cfg = _read_ini_file(Path(path) / "plugin.cfg")
    return cfg.get("configuration", {}).get("version") or None


def find_plugin_target(user_dir, app, os_name=None):
    """Where the VPMU plugin lives / should live.

    An existing VPMU plugin folder in the app bundle's PlugIns or the
    user folder's plugins/ wins; otherwise the default
    ``<user_dir>/plugins/vpmu``.
    """
    candidates = []
    if app:
        plugins = Path(app) / "Contents" / "PlugIns"
        if plugins.is_dir():
            candidates.extend(sorted(p for p in plugins.iterdir() if p.is_dir()))
    if user_dir:
        plugins = Path(user_dir) / "plugins"
        if plugins.is_dir():
            candidates.extend(sorted(p for p in plugins.iterdir() if p.is_dir()))
    for cand in candidates:
        if is_vpmu_plugin_dir(cand, os_name=os_name):
            return cand
    if user_dir:
        return Path(user_dir) / "plugins" / "vpmu"
    if app:
        return Path(app) / "Contents" / "PlugIns" / "vpmu"
    return None


def _find_file_ci(folder, name):
    """Case-insensitive file lookup directly inside ``folder``."""
    if not folder or not Path(folder).is_dir():
        return None
    for entry in Path(folder).iterdir():
        if entry.is_file() and entry.name.lower() == name.lower():
            return entry
    return None


def script_locations(name, user_dir, app):
    """Where VPX finds the system script ``name``.

    The first existing copy among: app root, app root/user, app
    root/scripts, app root/tables, user dir, user dir/user, user
    dir/scripts (case-insensitive). Default: user dir/scripts/<name>.
    """
    folders = []
    if app:
        app = Path(app)
        folders.extend([
            app,
            app / "user",
            app / "scripts",
            app / "tables",
            app / "Contents" / "Resources" / "scripts",
            app / "Contents" / "Resources",
        ])
    if user_dir:
        user_dir = Path(user_dir)
        folders.extend([user_dir, user_dir / "user", user_dir / "scripts"])
    for folder in folders:
        found = _find_file_ci(folder, name)
        if found is not None:
            return found
    if user_dir:
        return Path(user_dir) / "scripts" / name
    if app:
        return Path(app) / "scripts" / name
    return Path(name)


def _all_plugin_dirs(user_dir, app, os_name=None):
    """Every existing VPMU plugin folder across the searched parents.

    Mirrors find_plugin_target's candidate parents (the app bundle's
    PlugIns and the user folder's plugins/), keeping folders that
    validate as VPMU or are named ``vpmu`` with a plugin.cfg inside
    (a broken copy the validator would miss). Used by Remove, which
    must not leave a second copy behind.
    """
    parents = []
    if app:
        parents.append(Path(app) / "Contents" / "PlugIns")
    if user_dir:
        parents.append(Path(user_dir) / "plugins")
    found = []
    seen = set()
    for parent in parents:
        if not parent.is_dir():
            continue
        for cand in sorted(p for p in parent.iterdir() if p.is_dir()):
            key = str(cand)
            if key in seen:
                continue
            if is_vpmu_plugin_dir(cand, os_name=os_name) or (
                cand.name.lower() == "vpmu" and (cand / "plugin.cfg").is_file()
            ):
                seen.add(key)
                found.append(cand)
    return found


def _all_script_copies(name, user_dir, app):
    """Every existing copy of the system script ``name`` across the
    folders script_locations searches (it returns only the first)."""
    folders = []
    if app:
        app = Path(app)
        folders.extend([
            app,
            app / "user",
            app / "scripts",
            app / "tables",
            app / "Contents" / "Resources" / "scripts",
            app / "Contents" / "Resources",
        ])
    if user_dir:
        user_dir = Path(user_dir)
        folders.extend([user_dir, user_dir / "user", user_dir / "scripts"])
    found = []
    seen = set()
    for folder in folders:
        hit = _find_file_ci(folder, name)
        if hit is not None and str(hit) not in seen:
            seen.add(str(hit))
            found.append(hit)
    return found


# ── State (kept package + pending ini edit) ─────────────────────────

_STATE_NAME = "vpmu-setup-state.json"
_PACKAGE_DIR_NAME = "vpmu-package"


def _support_dir(overrides):
    support = overrides.get("support_dir")
    if support:
        return Path(support)
    return Path(_app_config.support_dir)


def _state_path(support):
    return Path(support) / _STATE_NAME


def _read_state(support):
    try:
        data = json.loads(_state_path(support).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(support, state):
    support = Path(support)
    support.mkdir(parents=True, exist_ok=True)
    _state_path(support).write_text(json.dumps(state, indent=2), encoding="utf-8")


def _kept_dir(support):
    return Path(support) / _PACKAGE_DIR_NAME


def _package_kept(support):
    kept = _kept_dir(support)
    return (kept / "plugins" / "vpmu" / "plugin.cfg").is_file()


# ── File placement helpers ──────────────────────────────────────────


def _copy_atomic(src, dest):
    """Copy a file with a write-temp-then-rename-onto pattern."""
    src, dest = Path(src), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / (dest.name + ".tmp-vpmu")
    shutil.copy2(src, tmp)
    os.replace(tmp, dest)


def _backup_ini(ini_path):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(f"{ini_path}.before-vpmu-{stamp}")
    shutil.copy2(ini_path, backup)
    return backup


def _apply_ini_edit(ini_path):
    """Enable VPMU in VPinballX.ini (with a timestamped backup).

    Sets [Plugin.VPMU] Enable = 1 and copies PinMAMEPath from
    [Plugin.PinMAME] only when VPMU's own is unset. Returns True when
    the ini was (or already was fully) updated.
    """
    ini_path = Path(ini_path)
    if ini_path.is_file():
        _backup_ini(ini_path)
    ini_set(ini_path, "Plugin.VPMU", "Enable", "1")
    pinmame_path = ini_get(ini_path, "Plugin.PinMAME", "PinMAMEPath")
    if pinmame_path:
        ini_set(
            ini_path,
            "Plugin.VPMU",
            "PinMAMEPath",
            pinmame_path,
            only_if_empty=True,
        )
    return True


def _ini_enabled(ini_path):
    value = ini_get(ini_path, "Plugin.VPMU", "Enable")
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


# ── ScoreView (DMD monitor assignment & renderer priority) ──────────


def find_dmd_display(displays=None):
    """Return the cabinet profile's DMD display dict, or None.

    Prefers an exact ``role == "DMD"`` match, falling back to combined
    roles containing ``DMD`` (e.g. ``DMD_FullDMD``).
    """
    items = displays if displays is not None else getattr(_app_config, "displays", [])
    if not items:
        return None
    for d in items:
        if isinstance(d, dict) and (d.get("role") or "").strip().upper() == "DMD":
            return d
    for d in items:
        if isinstance(d, dict) and "DMD" in (d.get("role") or "").strip().upper():
            return d
    return None


def _display_name_part(value):
    """'HDMI [-255, -720]' -> 'HDMI'; a bare name passes through."""
    return (value or "").split(" [", 1)[0].strip()


def scoreview_ini_values(dmd_display):
    """Ordered [(key, value)] for ``[ScoreView]`` from a DMD display dict.

    Configures ScoreView as a floating windowed output (``ScoreViewOutput = 1``,
    ``ScoreViewFullScreen = 0``) with the DMD monitor's scaled geometry
    (matching ``apply_flexdmd_patch``).

    ``ScoreViewDisplay`` is deliberately NOT among the pairs. VPX stores
    that key as "name [x, y]" — the bracketed origin is in VPX/SDL
    coordinate space, which the macOS-space display profile cannot
    reproduce. Writing the bare profile name never matches VPX's string,
    so VPX fell back to the primary display on the next launch, and the
    bare-vs-suffixed mismatch made every later sync rewrite it again.
    VPX owns the display choice; the sync owns only the geometry.
    """
    scale_factor = float(dmd_display.get("scale_factor") or 1.0)
    width = max(1, int(round(float(dmd_display.get("width", 1280)) * scale_factor)))
    height = max(1, int(round(float(dmd_display.get("height", 720)) * scale_factor)))

    # ScoreViewWndX/Y are relative to the selected display (0..16384):
    # the window sits at the display's top-left, as VPX itself saves it.
    return [
        ("ScoreViewOutput", "1"),
        ("ScoreViewFullScreen", "0"),
        ("ScoreViewWndX", "0"),
        ("ScoreViewWndY", "0"),
        ("ScoreViewWidth", str(width)),
        ("ScoreViewHeight", str(height)),
    ]


def _scoreview_needs_update(ini_path, desired_pairs):
    for key, val in desired_pairs:
        current = ini_get(ini_path, "ScoreView", key)
        if (current or "").strip() != str(val):
            return True
    return False


def sync_scoreview_ini(displays=None, **overrides):
    """Sync ``[ScoreView]`` in ``VPinballX.ini`` from the DMD display profile.

    Geometry only: ``ScoreViewDisplay`` is VPX's own value and is never
    written (see ``scoreview_ini_values``); a name mismatch with the
    profile is reported as ``display_note`` in the result instead.
    Only edits ``VPinballX.ini`` while VPX is closed (otherwise records
    ``scoreview_pending = True`` in the setup state file so the next
    readiness check applies it once VPX exits). Creates a timestamped
    backup before modifying the ini. Never raises.
    """
    result = {
        "status": "skipped",
        "reason": "",
        "changed": False,
        "deferred": False,
        "ini_path": None,
    }
    try:
        dmd = find_dmd_display(displays)
        if dmd is None:
            result["reason"] = "no_dmd_display"
            return result

        env = _resolve(overrides)
        user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]
        if not user_dir and not app:
            result["reason"] = "vpx_not_found"
            return result
        ini_path = _find_ini(user_dir, app)
        if not ini_path:
            result["reason"] = "no_vpx_ini"
            return result
        result["ini_path"] = str(ini_path)

        desired = scoreview_ini_values(dmd)
        # Read-only check (never a write): if the ini's ScoreView
        # display is not the profile's DMD, say so in the result — the
        # fix is a one-time pick inside VPX's own settings, since only
        # VPX can write its "name [x, y]" form. See scoreview_ini_values.
        dmd_name = (dmd.get("name") or "").strip()
        if dmd_name:
            current_display = ini_get(ini_path, "ScoreView", "ScoreViewDisplay")
            if _display_name_part(current_display) != dmd_name:
                result["display_note"] = (
                    f"VPinballX.ini assigns ScoreView to "
                    f"{(current_display or '').strip() or '(unset)'}, not the "
                    f"profile DMD {dmd_name}. Left untouched; pick the "
                    f"display once in VPX settings if it should move."
                )
                logger.warning(f"VPMU ScoreView sync: {result['display_note']}")
        state = _read_state(support)
        if not _scoreview_needs_update(ini_path, desired):
            if state.get("scoreview_pending"):
                state["scoreview_pending"] = False
                _write_state(support, state)
            result["status"] = "unchanged"
            return result

        if vpx_running():
            if not state.get("scoreview_pending"):
                state["scoreview_pending"] = True
                _write_state(support, state)
            result["status"] = "deferred"
            result["deferred"] = True
            return result

        if Path(ini_path).is_file():
            _backup_ini(ini_path)
        changed = False
        for key, val in desired:
            if ini_set(ini_path, "ScoreView", key, val):
                changed = True
        if state.get("scoreview_pending"):
            state["scoreview_pending"] = False
            _write_state(support, state)
        result["status"] = "updated" if changed else "unchanged"
        result["changed"] = changed
        return result
    except Exception as e:
        logger.warning(f"VPMU ScoreView ini sync failed: {e}")
        result["status"] = "error"
        result["reason"] = str(e)
        return result


def scoreview_panel_size(displays=None, ini_path=None, **overrides):
    """(width, height) of the cabinet's DMD panel, or None.

    Resolution order, per the monitor-aware .nix layout design:
    (1) the display profile's DMD entry, scaled exactly as
    ``scoreview_ini_values`` computes the ScoreView window;
    (2) the ``[ScoreView]`` geometry already saved in VPinballX.ini.
    None when neither exists — .nix layout writing then falls back
    to a content-sized canvas, as it always has. Never raises.
    """
    try:
        dmd = find_dmd_display(displays)
        if dmd is not None:
            scale = float(dmd.get("scale_factor") or 1.0)
            w = int(round(float(dmd.get("width") or 0) * scale))
            h = int(round(float(dmd.get("height") or 0) * scale))
            if w > 0 and h > 0:
                return (w, h)
        if ini_path is None:
            env = _resolve(overrides)
            ini_path = _find_ini(env["user_dir"], env["app"])
        if ini_path:
            w_raw = ini_get(ini_path, "ScoreView", "ScoreViewWidth")
            h_raw = ini_get(ini_path, "ScoreView", "ScoreViewHeight")
            if w_raw and h_raw:
                w, h = int(w_raw), int(h_raw)
                if w > 0 and h > 0:
                    return (w, h)
    except Exception as e:
        logger.warning(f"VPMU panel size resolution failed: {e}")
    return None


def check_scoreview_priority(ini_path):
    """Check whether Nixie can win the ``[ScoreView]`` renderer priority.

    Reads ``Priority.*`` keys under ``[ScoreView]`` in ``VPinballX.ini``.
    Higher integer priority wins (VPX's default is ``0``, range 0..100);
    only negative values (``< 0``) disable a renderer. When all
    ``Priority.*`` keys are blank/unset or ``0``, VPX allows Nixie to
    render. Never raises.
    """
    result = {"ok": True, "message": "", "priorities": {}, "blocking": []}
    if not ini_path or not Path(ini_path).is_file():
        return result
    try:
        section = _read_ini_file(ini_path).get("scoreview", {})
        priorities = {}
        for key, raw in section.items():
            if not key.startswith("priority."):
                continue
            name = key[len("priority.") :].strip()
            raw_str = (raw or "").strip()
            if not name or not raw_str:
                continue
            try:
                priorities[name] = int(raw_str)
            except ValueError:
                continue
        result["priorities"] = priorities
        if not priorities:
            return result

        nixie_val = priorities.get("nixie")
        if nixie_val is not None and nixie_val < 0:
            result["ok"] = False
            result["blocking"] = ["nixie"]
            result["message"] = (
                "VPX's DMD screen renderer (Nixie) is turned off in "
                f"VPinballX.ini (Priority.Nixie = {nixie_val}), so the Stern "
                "screen won't show on your DMD monitor. Set Priority.Nixie to "
                "0 or higher in VPinballX.ini or VPX's ScoreView settings."
            )
            return result

        nixie_effective = nixie_val if nixie_val is not None else 0
        blocking = []
        for name, val in sorted(priorities.items()):
            if name == "nixie":
                continue
            if val > nixie_effective:
                blocking.append((name, val))
        if blocking:
            names = ", ".join(
                name.upper() if len(name) <= 3 else name.title()
                for name, _val in blocking
            )
            result["ok"] = False
            result["blocking"] = [name for name, _ in blocking]
            result["message"] = (
                f"In VPX's ScoreView settings, {names} takes priority over "
                "Nixie, which can hide the Stern screen on your DMD monitor. "
                f"Raise Nixie above {names} in VPX's ScoreView settings or "
                "VPinballX.ini."
            )
        return result
    except Exception as e:
        logger.debug(f"VPMU ScoreView priority check failed: {e}")
        return result


def fix_scoreview_priority(**overrides):
    """Raise ``Priority.Nixie`` in ``[ScoreView]`` of ``VPinballX.ini`` so
    Nixie can render the Stern LCD on the DMD monitor.

    Only edits ``VPinballX.ini`` while VPX is closed (since VPX overwrites
    it on exit), and creates a timestamped backup first. Never raises.
    """
    try:
        env = _resolve(overrides)
        ini_path = (
            _find_ini(env["user_dir"], env["app"])
            if (env["user_dir"] or env["app"])
            else None
        )
        if not ini_path or not Path(ini_path).is_file():
            return {"success": False, "error": "Could not locate VPinballX.ini."}

        check = check_scoreview_priority(ini_path)
        if check["ok"]:
            return {
                "success": True,
                "changed": False,
                "ini_path": str(ini_path),
                "message": "VPinballX.ini already allows Nixie to render the DMD screen.",
            }

        if vpx_running():
            return {
                "success": False,
                "error": (
                    "Visual Pinball X is currently running. Close VPX first so "
                    "it doesn't overwrite VPinballX.ini when it exits."
                ),
            }

        priorities = check.get("priorities") or {}
        max_other = max(
            (val for name, val in priorities.items() if name != "nixie"),
            default=-1,
        )
        target = max(0, max_other + 1)

        backup = _backup_ini(ini_path)
        ini_set(ini_path, "ScoreView", "Priority.Nixie", str(target))
        logger.info(
            f"VPMU ScoreView priority fix: set Priority.Nixie = {target} "
            f"in {ini_path} (backup: {backup.name})"
        )
        return {
            "success": True,
            "changed": True,
            "value": target,
            "ini_path": str(ini_path),
            "backup": str(backup),
            "message": f"Updated Priority.Nixie to {target} in VPinballX.ini.",
        }
    except Exception as e:
        logger.warning(f"VPMU ScoreView priority fix failed: {e}")
        return {"success": False, "error": str(e)}


# ── Resolution of the install layout ────────────────────────────────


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
        app = find_vpx_app(home=home, os_name=os_name)
    return {
        "home": home,
        "os_name": os_name,
        "support_dir": _support_dir(overrides),
        "user_dir": user_dir,
        "app": app,
    }


# ── Readiness ───────────────────────────────────────────────────────

_MISSING_TEXT = {
    "vpx_not_found": "Visual Pinball X was not found",
    "vpx_version": "Visual Pinball X is too old (VPMU needs version 10.8.1 or newer)",
    "plugin": "the VPMU plugin is not installed",
    "script:spike2.vbs": "the spike2.vbs script is missing",
    "script:cgc.vbs": "the cgc.vbs script is missing",
    "not_enabled": "VPMU is not enabled in VPinballX.ini",
}


def check_readiness(repair=False, **overrides):
    """Full VPMU readiness snapshot for the user's VPX install.

    With ``repair=True``, best-effort repairs run first: a deferred
    ini edit is applied once VPX is closed, and missing plugin/script
    pieces are re-placed from the kept package copy. Repairs never
    raise; what happened is recorded in the extra ``repaired`` key.
    """
    repaired = []
    if repair:
        try:
            repaired = _repair(overrides)
        except Exception as e:  # repairs are best-effort
            logger.warning(f"VPMU repair failed: {e}")
            repaired = []

    env = _resolve(overrides)
    user_dir, app, support = env["user_dir"], env["app"], env["support_dir"]
    ini_path = _find_ini(user_dir, app) if (user_dir or app) else None
    version = vpx_version(user_dir, app) if (user_dir or app) else None
    v_ok = version_ok(version)
    plugin_target = (
        find_plugin_target(user_dir, app, os_name=env["os_name"])
        if (user_dir or app)
        else None
    )
    plugin_present = bool(
        plugin_target and is_vpmu_plugin_dir(plugin_target, os_name=env["os_name"])
    )
    scripts = {}
    for name in SCRIPTS:
        loc = script_locations(name, user_dir, app) if (user_dir or app) else None
        scripts[name] = bool(loc and Path(loc).is_file())
    enabled = _ini_enabled(ini_path) if ini_path else False
    state = _read_state(support)
    ini_pending = bool(state.get("ini_pending"))
    scoreview_pending = bool(state.get("scoreview_pending"))
    scoreview_priority = check_scoreview_priority(ini_path)
    running = vpx_running()

    missing = []
    if not user_dir:
        missing.append("vpx_not_found")
    elif not v_ok:
        missing.append("vpx_version")
    if not plugin_present:
        missing.append("plugin")
    for name in SCRIPTS:
        if not scripts[name]:
            missing.append(f"script:{name}")
    if not enabled:
        missing.append("not_enabled")

    ready = not missing
    if ready:
        message = ""
    else:
        parts = [_MISSING_TEXT.get(code, code) for code in missing]
        message = "VPMU is not ready yet: " + "; ".join(parts) + "."

    result = {
        "ready": ready,
        "user_dir": str(user_dir) if user_dir else None,
        "ini_path": str(ini_path) if ini_path else None,
        "vpx_version": version,
        "vpx_version_ok": v_ok,
        "plugin_present": plugin_present,
        "plugin_version": _plugin_version(plugin_target) if plugin_present else None,
        "plugin_target": str(plugin_target) if plugin_target else None,
        "scripts": scripts,
        "enabled": enabled,
        "ini_pending": ini_pending,
        "scoreview_pending": scoreview_pending,
        "scoreview_priority": scoreview_priority,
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
    ini_path = _find_ini(user_dir, app)
    state = _read_state(support)
    running = vpx_running()
    kept = _kept_dir(support)

    # (1) Deferred ini edit, once VPX is closed.
    if state.get("ini_pending") and not running and ini_path:
        try:
            _apply_ini_edit(ini_path)
            state["ini_pending"] = False
            _write_state(support, state)
            repaired.append("ini")
        except Exception as e:
            logger.warning(f"VPMU deferred ini edit failed: {e}")

    # (2) Re-place missing plugin/scripts from the kept package.
    if _package_kept(support):
        plugin_target = find_plugin_target(user_dir, app, os_name=env["os_name"])
        placed_any = False
        if plugin_target and not is_vpmu_plugin_dir(
            plugin_target, os_name=env["os_name"]
        ):
            try:
                src_dir = kept / "plugins" / "vpmu"
                for src in sorted(src_dir.rglob("*")):
                    if src.is_file():
                        _copy_atomic(src, plugin_target / src.relative_to(src_dir))
                repaired.append("plugin")
                placed_any = True
            except Exception as e:
                logger.warning(f"VPMU plugin re-place failed: {e}")
        for name in SCRIPTS:
            loc = script_locations(name, user_dir, app)
            if not Path(loc).is_file():
                src = kept / "scripts" / name
                if src.is_file():
                    try:
                        _copy_atomic(src, loc)
                        repaired.append(f"script:{name}")
                        placed_any = True
                    except Exception as e:
                        logger.warning(f"VPMU script re-place failed: {e}")
        # Placing pieces may also require the ini enable.
        if placed_any and not running and ini_path and not _ini_enabled(ini_path):
            try:
                _apply_ini_edit(ini_path)
                if state.get("ini_pending"):
                    state["ini_pending"] = False
                    _write_state(support, state)
                repaired.append("ini")
            except Exception as e:
                logger.warning(f"VPMU ini edit during repair failed: {e}")
    # (3) Sync [ScoreView] in VPinballX.ini with the Cabinet Display
    # Profile's DMD monitor (deferred automatically if VPX is running).
    sv_res = sync_scoreview_ini(**overrides)
    if sv_res.get("changed"):
        repaired.append("scoreview")
    return repaired


# ── Install ─────────────────────────────────────────────────────────


def _find_package_root(extract_dir):
    """The extracted dir (top level or one level down) that looks
    like a VPMU package: plugins/vpmu/plugin.cfg + scripts/spike2.vbs."""
    extract_dir = Path(extract_dir)
    candidates = [extract_dir]
    if extract_dir.is_dir():
        candidates.extend(sorted(p for p in extract_dir.iterdir() if p.is_dir()))
    for cand in candidates:
        if (cand / "plugins" / "vpmu" / "plugin.cfg").is_file() and (
            cand / "scripts" / "spike2.vbs"
        ).is_file():
            return cand
    return None


def install_package(package_path, **overrides):
    """Install VPMU from a user-supplied official release .tar.gz.

    Serialized on the module work lock (see ``_work_lock``).
    """
    with _work_lock:
        return _install_package(package_path, **overrides)


def _install_package(package_path, **overrides):
    """Install VPMU from a user-supplied official release .tar.gz.

    Mirrors the package's install.sh placement rules. Never raises
    for expected failures — the result dict carries ``error``.
    """
    result = {
        "success": False,
        "error": "",
        "version": None,
        "plugin_target": None,
        "scripts_placed": [],
        "ini_updated": False,
        "ini_deferred": False,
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
            "Visual Pinball X was not found, so VPMU cannot be installed."
        )
        return _finish()

    package_path = Path(package_path)
    if not package_path.is_file():
        result["error"] = "The VPMU package file was not found."
        return _finish()

    tmp_dir = Path(tempfile.mkdtemp(prefix="vpmu-package-"))
    try:
        # Safe extraction: reject absolute paths, ".." members, and any
        # non-regular / non-directory members (symlinks, hardlinks,
        # device nodes, FIFOs).
        try:
            with tarfile.open(package_path, "r:*") as tar:
                members = tar.getmembers()
                for member in members:
                    name = member.name
                    parts = [p for p in name.replace("\\", "/").split("/") if p]
                    if (
                        os.path.isabs(name)
                        or name.startswith(("/", "\\"))
                        or ".." in parts
                    ):
                        result["error"] = (
                            "The package contains unsafe file paths, so "
                            "nothing was installed."
                        )
                        return _finish()
                    if not (member.isfile() or member.isdir()):
                        result["error"] = (
                            "The package contains unsupported link or special "
                            "entries, so nothing was installed."
                        )
                        return _finish()
                try:
                    tar.extractall(tmp_dir, members=members, filter="data")
                except TypeError:
                    tar.extractall(tmp_dir, members=members)
        except (tarfile.TarError, OSError) as e:
            result["error"] = f"That file could not be read as a VPMU package: {e}"
            return _finish()

        root = _find_package_root(tmp_dir)
        if root is None:
            result["error"] = (
                "That package does not look like a VPMU release package, "
                "so nothing was installed."
            )
            return _finish()

        plugin_src = root / "plugins" / "vpmu"
        cfg = _read_ini_file(plugin_src / "plugin.cfg")
        result["version"] = cfg.get("configuration", {}).get("version") or None
        libkey = platform_libkey(os_name=env["os_name"])
        lib_name = cfg.get("libraries", {}).get(libkey)
        lib_valid = False
        if lib_name:
            try:
                lib_path = (plugin_src / lib_name).resolve()
                lib_valid = (
                    lib_path.is_relative_to(plugin_src.resolve())
                    and lib_path.is_file()
                )
            except OSError:
                lib_valid = False
        if not lib_valid:
            result["error"] = (
                "This package is for a different system, so nothing "
                "was installed."
            )
            return _finish()

        plugin_target = find_plugin_target(user_dir, app, os_name=env["os_name"])
        result["plugin_target"] = str(plugin_target) if plugin_target else None

        # Plugin files, temp-then-rename onto each destination.
        for src in sorted(plugin_src.rglob("*")):
            if src.is_file() and not src.is_symlink():
                _copy_atomic(src, plugin_target / src.relative_to(plugin_src))

        # System scripts where VPX finds them.
        scripts_placed = []
        for name in SCRIPTS:
            src = root / "scripts" / name
            if src.is_file() and not src.is_symlink():
                _copy_atomic(src, script_locations(name, user_dir, app))
                scripts_placed.append(name)
        result["scripts_placed"] = scripts_placed

        # Clear quarantine on macOS (best effort).
        if _norm_os(env["os_name"]) == "Darwin":
            try:
                subprocess.run(
                    ["xattr", "-dr", "com.apple.quarantine", str(plugin_target)],
                    capture_output=True,
                    check=False,
                )
            except (FileNotFoundError, OSError):
                pass

        # Keep a copy of the package's plugin + scripts in the state dir.
        kept = _kept_dir(support)
        if kept.exists():
            shutil.rmtree(kept)
        kept_plugin = kept / "plugins" / "vpmu"
        kept_plugin.mkdir(parents=True, exist_ok=True)
        for src in sorted(plugin_src.rglob("*")):
            if src.is_file() and not src.is_symlink():
                dest = kept_plugin / src.relative_to(plugin_src)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        kept_scripts = kept / "scripts"
        kept_scripts.mkdir(parents=True, exist_ok=True)
        for name in SCRIPTS:
            src = root / "scripts" / name
            if src.is_file() and not src.is_symlink():
                shutil.copy2(src, kept_scripts / name)

        # Also stage the VPMU app/CLI binary from the package (if present) so
        # VPX Manager can delegate headless ROM building (`VPMU --build`) for
        # all VPMU platforms (Spike 1/2, Chicago Gaming, Pedretti). Stored
        # inside `_kept_dir(support)` so remove_install() cleans it up cleanly
        # without touching any standalone VPMU.app the user installed.
        norm_os = _norm_os(env["os_name"])
        if norm_os == "Darwin":
            src_app = root / "VPMU.app"
            if src_app.is_dir() and not src_app.is_symlink():
                dest_app = kept / "VPMU.app"
                shutil.copytree(src_app, dest_app, symlinks=False)
                cli_bin = dest_app / "Contents" / "MacOS" / "VPMU"
                if cli_bin.is_file():
                    try:
                        cli_bin.chmod(cli_bin.stat().st_mode | 0o111)
                    except OSError:
                        pass
                try:
                    subprocess.run(
                        ["xattr", "-dr", "com.apple.quarantine", str(dest_app)],
                        capture_output=True,
                        check=False,
                    )
                except (FileNotFoundError, OSError):
                    pass
        elif norm_os == "Linux":
            src_cli = root / "vpmu"
            if src_cli.is_file() and not src_cli.is_symlink():
                dest_cli = kept / "vpmu"
                shutil.copy2(src_cli, dest_cli)
                try:
                    dest_cli.chmod(dest_cli.stat().st_mode | 0o111)
                except OSError:
                    pass

        # Ini: defer while VPX is running, otherwise edit now (with backup).
        ini_path = _find_ini(user_dir, app)
        state = {
            "version": result["version"],
            "plugin_target": str(plugin_target) if plugin_target else None,
            "ini_path": str(ini_path) if ini_path else None,
            "ini_pending": False,
            "scripts": scripts_placed,
        }
        if vpx_running():
            state["ini_pending"] = True
            result["ini_deferred"] = True
        elif ini_path:
            _apply_ini_edit(ini_path)
            result["ini_updated"] = True
        _write_state(support, state)

        result["success"] = True
        return _finish()
    except Exception as e:
        logger.warning(f"VPMU install failed: {e}")
        result["error"] = f"VPMU could not be installed: {e}"
        return _finish()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── Remove ──────────────────────────────────────────────────────────


def remove_install(**overrides):
    """Remove VPMU, refusing while another VPMU file operation
    (install, background update, rollback) is in progress — see
    ``_work_lock``. The refusal carries a readiness snapshot so the
    card can render as usual."""
    if not _work_lock.acquire(blocking=False):
        result = {
            "success": False,
            "error": (
                "Another VPMU operation (install, update, or roll "
                "back) is in progress. Wait for it to finish, then "
                "remove VPMU."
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
    """Remove VPMU from the user's VPX install.

    Deletes, in an order that leaves the readiness repair nothing to
    resurrect the install from: the kept package copy, the setup
    state file, the update backups, every VPMU plugin folder (the
    app bundle's PlugIns and the user folder's plugins/ can each
    hold one), and every copy of the system scripts. Finally
    disables VPMU in VPinballX.ini (``[Plugin.VPMU] Enable = 0``,
    with a timestamped backup first) — the rest of the ini section
    (PinMAMEPath and any other keys) is kept, so a reinstall picks
    the previous setup back up. Tables, built game sets, and
    per-table .nix files are never touched.

    Refused while VPX is running (VPX would overwrite the ini change
    when it exits and may hold the plugin files open) and while a
    background VPMU update is in flight (it would reinstall over the
    removal). If the kept package or the state file cannot be
    deleted, the remove stops before touching anything else: with
    either left behind, the readiness repair would silently put the
    install back. Never raises for expected failures — the result
    dict carries ``error``; partial failures are named in ``failed``
    and flip ``success`` off, so the card reports what remains.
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

        if vpx_running():
            result["error"] = (
                "Visual Pinball X is running. Close it first — it would "
                "overwrite the settings change when it exits."
            )
            return _finish()

        try:
            from backend.services import vpmu_update

            update_thread = vpmu_update._run_thread
        except Exception:
            update_thread = None
        if update_thread is not None and update_thread.is_alive():
            result["error"] = (
                "A VPMU update is in progress. Wait for it to finish, "
                "then remove VPMU."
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
                logger.warning(f"VPMU remove: could not delete {path}: {e}")
                failed.append(label)

        def _unlink(path, label):
            path = Path(path)
            if not path.is_file():
                return
            try:
                path.unlink()
                removed.append(label)
            except OSError as e:
                logger.warning(f"VPMU remove: could not delete {path}: {e}")
                failed.append(label)

        # (1) The kept package and the state go first, and the remove
        # stops the moment one of them cannot be deleted: with
        # either left behind, the readiness repair would silently
        # resurrect the install on the next check. Each is checked
        # before the next is touched, so an aborted remove has not
        # deleted the setup record either.
        _rmtree(_kept_dir(support), "kept_package")
        if "kept_package" in failed:
            result["error"] = (
                "Remove stopped: the copy VPX Manager keeps of VPMU "
                "could not be deleted, so nothing else was removed — "
                "deleting more would let a later check silently put "
                "VPMU back. Close anything that might be using those "
                "files and try again."
            )
            return _finish()
        _unlink(_state_path(support), "state")
        if "state" in failed:
            result["error"] = (
                "Remove stopped: VPX Manager's VPMU setup record "
                "could not be deleted, so the install itself was left "
                "in place — deleting more would let a later check "
                "silently put VPMU back. Close anything that might "
                "be using that file and try again."
            )
            return _finish()

        # (2) The update backups (a leftover backup would let the
        # Roll back button reinstall VPMU after the remove).
        try:
            from backend.services import vpmu_update

            _rmtree(vpmu_update._backups_dir(support), "backups")
        except Exception as e:
            logger.warning(f"VPMU remove: backups step failed: {e}")
            failed.append("backups")

        # (3) Every plugin folder and every script copy.
        if user_dir or app:
            targets = _all_plugin_dirs(user_dir, app, os_name=env["os_name"])
            default_target = find_plugin_target(
                user_dir, app, os_name=env["os_name"]
            )
            if (
                default_target
                and Path(default_target).is_dir()
                and str(default_target)
                not in {str(p) for p in targets}
            ):
                targets.append(Path(default_target))
            for plugin_dir in targets:
                _rmtree(plugin_dir, "plugin")
            for name in SCRIPTS:
                for loc in _all_script_copies(name, user_dir, app):
                    _unlink(loc, f"script:{name}")

        # (4) Disable in the ini, keeping the rest of the section.
        # ini_disabled means this remove actually turned it off —
        # an already-disabled ini is reported as it stands.
        ini_path = _find_ini(user_dir, app) if (user_dir or app) else None
        if ini_path and Path(ini_path).is_file():
            try:
                if _ini_enabled(ini_path):
                    _backup_ini(ini_path)
                    ini_set(ini_path, "Plugin.VPMU", "Enable", "0")
                    result["ini_disabled"] = not _ini_enabled(ini_path)
                    if not result["ini_disabled"]:
                        failed.append("ini")
            except Exception as e:
                logger.warning(f"VPMU remove: ini edit failed: {e}")
                failed.append("ini")

        result["success"] = not failed
        if failed:
            result["error"] = (
                "Some parts of VPMU could not be removed: "
                + ", ".join(failed)
                + "."
            )
        return _finish()
    except Exception as e:
        logger.warning(f"VPMU remove failed: {e}")
        result["error"] = f"VPMU could not be removed: {e}"
        return _finish()


# ── Library audit ───────────────────────────────────────────────────


def _expected_display(status, required_set):
    """(expected value to report, display name) for a required set."""
    expected = status.get("expected") if isinstance(status, dict) else None
    display = None
    if isinstance(expected, dict):
        display = expected.get("image_display")
    elif isinstance(expected, str):
        display = expected
    if display is None and required_set:
        try:
            from backend.services.spike.set_builder import expected_image

            info = expected_image(required_set)
            if info:
                expected = info
                display = info.get("image_display")
        except Exception:
            pass
    return expected, display


def audit_library(tables, **overrides):
    """Audit table dicts ({"id", "name", "folder_path"}) for Spike gaps.

    A table counts as relevant when spike_service says so, or when its
    script's c_game_name is a known set in the sets database. For each
    Spike 2 table, ensures ``<table>.nix`` has the 1360x768 VPMU
    ScoreView layout (merging without overwriting user sections) and
    checks ``[ScoreView]`` ``Priority.*`` in ``VPinballX.ini``.
    """
    try:
        from backend.services.spike.set_builder import sets_index

        known_sets = {e["set"].lower() for e in sets_index() if e.get("set")}
    except Exception:
        known_sets = set()

    ini_path = None
    try:
        env = _resolve(overrides)
        ini_path = _find_ini(env["user_dir"], env["app"]) if (env["user_dir"] or env["app"]) else None
        scoreview_priority = check_scoreview_priority(ini_path)
    except Exception:
        scoreview_priority = {"ok": True, "message": "", "priorities": {}, "blocking": []}

    rows = []
    for table in tables or []:
        folder = table.get("folder_path")
        if not folder:
            continue
        folder_path = Path(folder)
        # Reconcile conversion state first (e.g. restore a stored
        # original when the converted .vpx was removed) so the status
        # snapshot below reflects the restored folder.
        conv = None
        try:
            conv = spike_service.sync_conversion_state(folder_path)
        except Exception:
            conv = None
        try:
            status = spike_service.table_spike_status(folder_path)
        except Exception as e:
            logger.warning(f"VPMU audit: status failed for {folder}: {e}")
            continue
        script = status.get("script") or {}
        c_game_name = script.get("c_game_name")
        relevant = bool(status.get("relevant"))
        extra_relevant = False
        if (
            not relevant
            and c_game_name
            and str(c_game_name).lower() in known_sets
        ):
            relevant = True
            extra_relevant = True
        if not relevant:
            continue

        if extra_relevant:
            wiring = "unsupported"
            required_set = str(c_game_name).lower()
        else:
            wiring = script.get("wiring")
            required_set = status.get("required_set")
        set_status = status.get("set_status")
        expected, display = _expected_display(status, required_set)

        set_valid = False
        present_but_invalid = False
        if set_status == "present" and required_set:
            zip_path = folder_path / "pinmame" / "roms" / f"{required_set}.zip"
            info = None
            if zip_path.is_file():
                try:
                    if status.get("system") == "spike1":
                        rec = spike_service._spike1_set_zip_info(zip_path)
                        info = rec if rec and rec.get("state") in (
                            "directory_match", "shape_only") else None
                    else:
                        info = spike_service._set_zip_info(zip_path)
                except Exception:
                    info = None
            set_valid = info is not None
            present_but_invalid = not set_valid

        gaps = []
        if present_but_invalid:
            gaps.append(
                f"The set file {required_set}.zip is damaged or incomplete."
            )
        elif set_status == "missing":
            if display:
                gaps.append(
                    f"The ROM set {required_set}.zip is missing — upload the "
                    f"Stern SD-card image {display} (or place the built set "
                    "in pinmame/roms)."
                )
            else:
                gaps.append(
                    f"The ROM set {required_set}.zip is missing from "
                    "pinmame/roms."
                )
        elif set_status == "needs_build":
            if display:
                gaps.append(
                    f"The ROM set {required_set}.zip still needs to be "
                    f"built from the Stern SD-card image {display}."
                )
            else:
                gaps.append(
                    f"The ROM set {required_set}.zip still needs to be "
                    "built from the Stern SD-card image."
                )
        if status.get("system") == "spike1":
            # Spike 1 tables are never converted for VPMU; PinMAME
            # emulates them directly.
            pass
        elif wiring == "convertible":
            gaps.append(
                "This table is not yet converted for VPMU — convert it "
                "to wire its script for the plugin."
            )
        elif wiring == "unsupported":
            gaps.append(
                "This table's script can't be converted for VPMU "
                "automatically."
            )

        # Spike 2 ScoreView layout (.nix) and renderer-priority check.
        nix_info = status.get("nix")
        if status.get("is_spike2"):
            vpx_path = spike_service._find_vpx(folder_path)
            if vpx_path is not None and (not nix_info or not nix_info.get("valid")):
                try:
                    from backend.services.spike import nix_layout

                    panel = scoreview_panel_size(ini_path=ini_path, **overrides)
                    nix_res = nix_layout.ensure_spike2_nix(vpx_path, panel=panel)
                    nix_info = nix_layout.inspect_nix(
                        vpx_path.with_suffix(".nix"), panel=panel
                    )
                    if not nix_res.get("ok") or not nix_info.get("valid"):
                        gaps.append(
                            f"Could not set up the ScoreView layout "
                            f"({vpx_path.with_suffix('.nix').name}) for the Stern LCD."
                        )
                except Exception as nix_err:
                    logger.warning(f"VPMU audit: .nix update failed for {folder}: {nix_err}")
                    gaps.append(
                        "The ScoreView layout (.nix) for the Stern LCD could not be updated."
                    )
            if not scoreview_priority.get("ok") and scoreview_priority.get("message"):
                gaps.append(scoreview_priority["message"])
        elif status.get("required_set"):
            try:
                from backend.services.spike import nix_layout, set_builder

                layout_entry = set_builder.set_entry(status["required_set"])
                layout = (layout_entry or {}).get("display_layout") or []
            except Exception:
                layout = []
            if layout:
                vpx_path = spike_service._find_vpx(folder_path)
                if vpx_path is not None and (not nix_info or not nix_info.get("valid")):
                    try:
                        panel = scoreview_panel_size(ini_path=ini_path, **overrides)
                        nix_res = nix_layout.ensure_layout_nix(
                            vpx_path, layout, panel=panel
                        )
                        nix_info = nix_layout.inspect_layout(
                            vpx_path.with_suffix(".nix"), layout, panel=panel
                        )
                        if not nix_res.get("ok") or not nix_info.get("valid"):
                            gaps.append(
                                f"Could not set up the ScoreView layout "
                                f"({vpx_path.with_suffix('.nix').name}) for this table's VPMU displays."
                            )
                    except Exception as nix_err:
                        logger.warning(f"VPMU audit: .nix update failed for {folder}: {nix_err}")
                        gaps.append(
                            "The ScoreView layout (.nix) for this table's VPMU displays could not be updated."
                        )

        spike_files = status.get("spike_files") or []
        has_set_zip = any(f.get("kind") == "set_zip" for f in spike_files)
        has_sd_image = any(f.get("kind") in ("sd_image", "spk")
                            for f in spike_files)
        nix_needs_fix = bool(
            status.get("is_spike2") and nix_info and not nix_info.get("valid")
        )
        can_auto_fix = bool(
            has_set_zip
            or has_sd_image
            or (wiring == "convertible" and set_status == "present")
            or nix_needs_fix
        )

        if conv is None:
            conv = status.get("conversion") or {
                "converted": False,
                "stored_original": None,
            }

        rows.append(
            {
                "table_id": table.get("id"),
                "name": table.get("name"),
                "wiring": wiring,
                "system": status.get("system"),
                "required_set": required_set,
                "set_status": set_status,
                "set_valid": set_valid,
                "expected": expected,
                "can_auto_fix": can_auto_fix,
                "gaps": gaps,
                "converted": bool(conv.get("converted")),
                "stored_original": conv.get("stored_original"),
                "nix": nix_info,
                "scoreview_priority": scoreview_priority if status.get("is_spike2") else None,
            }
        )

    healthy = sum(1 for r in rows if not r["gaps"])
    return {
        "tables": rows,
        "summary": {
            "relevant": len(rows),
            "healthy": healthy,
            "with_gaps": len(rows) - healthy,
        },
    }


# ── Headless VPMU CLI (`VPMU --build`) ──────────────────────────────


def find_vpmu_cli(**overrides):
    """Locate the VPMU executable for headless ROM building (`VPMU --build`).

    Checks VPX Manager's managed `_kept_dir(support)` copy first (installed
    alongside the plugin by `_install_package` and cleaned up on remove),
    then standard user/system install locations as a fallback.
    Returns a Path or None.
    """
    env = _resolve(overrides)
    support = env["support_dir"]
    norm_os = _norm_os(env["os_name"])
    kept = _kept_dir(support)

    candidates = []
    if norm_os == "Darwin":
        candidates.extend([
            kept / "VPMU.app" / "Contents" / "MacOS" / "VPMU",
            Path.home() / "Applications" / "VPMU.app" / "Contents" / "MacOS" / "VPMU",
            Path("/Applications/VPMU.app/Contents/MacOS/VPMU"),
        ])
    elif norm_os == "Linux":
        candidates.append(kept / "vpmu")
        which_vpmu = shutil.which("vpmu")
        if which_vpmu:
            candidates.append(Path(which_vpmu))

    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
        except OSError:
            continue
    return None


def build_rom_set_with_vpmu_cli(source_path, out_dir, timeout=300, **overrides):
    """Build a VPMU/PinMAME ROM set using the installed `VPMU --build` CLI.

    Supports all platforms handled by VPMU (Stern Spike 1 & 2, Chicago
    Gaming Company, and Pedretti Gaming). Returns a dict with keys:
      success, built_zips, cli_path, returncode, stdout, stderr, error.
    """
    result = {
        "success": False,
        "built_zips": [],
        "cli_path": None,
        "returncode": None,
        "stdout": "",
        "stderr": "",
        "error": "",
    }
    cli = find_vpmu_cli(**overrides)
    if cli is None:
        result["error"] = "VPMU CLI binary not found."
        return result

    result["cli_path"] = str(cli)
    source_path = Path(source_path)
    out_dir = Path(out_dir)
    if not source_path.exists():
        result["error"] = f"Source file not found: {source_path}"
        return result

    out_dir.mkdir(parents=True, exist_ok=True)
    before = {}
    for p in out_dir.glob("*.zip"):
        try:
            st = p.stat()
            before[p.name] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass

    try:
        proc = subprocess.run(
            [str(cli), "--build", str(source_path), "--out", str(out_dir)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        result["returncode"] = proc.returncode
        result["stdout"] = proc.stdout or ""
        result["stderr"] = proc.stderr or ""
    except subprocess.TimeoutExpired:
        result["error"] = f"VPMU --build timed out after {timeout}s."
        return result
    except OSError as e:
        result["error"] = f"Could not run VPMU --build: {e}"
        return result

    built = []
    for p in sorted(out_dir.glob("*.zip")):
        try:
            st = p.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if p.name not in before or before[p.name] != sig:
                built.append(p)
        except OSError:
            continue

    result["built_zips"] = [str(p) for p in built]
    if proc.returncode == 0 and built:
        result["success"] = True
    elif proc.returncode == 0:
        result["error"] = (
            (result["stderr"] or result["stdout"]).strip()
            or "VPMU --build finished without creating a ROM set."
        )
    else:
        result["error"] = (
            (result["stderr"] or result["stdout"]).strip()
            or f"VPMU --build failed with exit code {proc.returncode}."
        )
    return result
